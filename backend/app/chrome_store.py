"""Chrome 사이트 지도와 캡처한 JS 소스를 로컬 SQLite에 보관한다."""

import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from itertools import batched
from threading import Lock
from urllib.parse import unquote, urlsplit

from .chrome_analysis import DYNAMIC, browser_path, observed_route_path, record_summary, request_fields, resource_type
from .http_privacy import finding_fingerprint, matched_value
from .js_parser import sha

LABEL = re.compile(r"[\w.-]{1,64}\Z")
OPAQUE = re.compile(
    r"(?i)(?:[0-9]+|[a-f0-9]{16,}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
    r"|(?:sk|rk|ghp|gho|ghu|ghs|xoxb|xoxp)[_-][\w.-]+)\Z"
)
SENSITIVE_PARENT = {
    "access-token", "activation", "api-key", "apikey", "authorization", "credential",
    "email", "invite", "otp", "password", "password-reset", "recovery", "reset-password",
    "secret", "session", "token", "verify-email",
}
FIXED_ACTION = {"check", "exchange", "refresh", "reset", "revoke", "validate", "verify"}
DEFAULT_PROJECT = "legacy"
LINKED_SOURCE = "LINKED_CALL"
SITE_COLUMNS = """(
    id TEXT PRIMARY KEY, origin TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
    project TEXT NOT NULL REFERENCES chrome_projects(id), UNIQUE(project,origin)
)"""
PRIVACY_SCHEMA = """
CREATE TABLE IF NOT EXISTS chrome_privacy_scans (
    site TEXT NOT NULL REFERENCES chrome_sites(id) ON DELETE CASCADE,
    record TEXT NOT NULL, version INTEGER NOT NULL,
    coverage TEXT NOT NULL, findings TEXT NOT NULL,
    PRIMARY KEY(site,record)
)
"""
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS chrome_projects (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS chrome_sites {SITE_COLUMNS};
CREATE TABLE IF NOT EXISTS chrome_routes (
    id TEXT PRIMARY KEY, site TEXT NOT NULL REFERENCES chrome_sites(id),
    path TEXT NOT NULL, method TEXT NOT NULL, last_seen TEXT,
    UNIQUE(site,path,method)
);
CREATE TABLE IF NOT EXISTS chrome_sources (
    route TEXT NOT NULL REFERENCES chrome_routes(id), source TEXT NOT NULL,
    PRIMARY KEY(route,source)
);
CREATE TABLE IF NOT EXISTS chrome_statuses (
    route TEXT NOT NULL REFERENCES chrome_routes(id), side TEXT NOT NULL, code INTEGER NOT NULL,
    PRIMARY KEY(route,side,code)
);
CREATE TABLE IF NOT EXISTS chrome_locations (
    route TEXT NOT NULL REFERENCES chrome_routes(id), kind TEXT NOT NULL,
    file TEXT NOT NULL, function TEXT NOT NULL, line INTEGER NOT NULL, column INTEGER NOT NULL,
    original_file TEXT NOT NULL, original_line INTEGER NOT NULL, original_column INTEGER NOT NULL,
    PRIMARY KEY(route,kind,file,function,line,column,original_file,original_line,original_column)
);
CREATE TABLE IF NOT EXISTS chrome_reviews (
    route TEXT PRIMARY KEY REFERENCES chrome_routes(id), state TEXT NOT NULL,
    note TEXT NOT NULL, version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chrome_script_bodies (
    site TEXT NOT NULL REFERENCES chrome_sites(id) ON DELETE CASCADE,
    digest TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY(site,digest)
);
CREATE TABLE IF NOT EXISTS chrome_scripts (
    id TEXT NOT NULL, site TEXT NOT NULL REFERENCES chrome_sites(id) ON DELETE CASCADE,
    capture TEXT NOT NULL, url TEXT NOT NULL, method TEXT NOT NULL, status INTEGER, wire_status INTEGER, at REAL NOT NULL,
    body_state TEXT NOT NULL, digest TEXT, asset TEXT NOT NULL, analysis TEXT, PRIMARY KEY(site,id)
);
CREATE TABLE IF NOT EXISTS chrome_runtime_links (
    route TEXT NOT NULL REFERENCES chrome_routes(id) ON DELETE CASCADE,
    file TEXT NOT NULL, line INTEGER NOT NULL, column INTEGER NOT NULL, at REAL NOT NULL,
    script TEXT NOT NULL,
    PRIMARY KEY(route,file,line,column)
);
CREATE TABLE IF NOT EXISTS chrome_records (
    site TEXT NOT NULL REFERENCES chrome_sites(id) ON DELETE CASCADE,
    id TEXT NOT NULL, capture TEXT NOT NULL,
    route TEXT REFERENCES chrome_routes(id) ON DELETE CASCADE,
    at REAL NOT NULL, summary TEXT NOT NULL, message TEXT NOT NULL,
    PRIMARY KEY(site,id)
);
CREATE INDEX IF NOT EXISTS chrome_records_route ON chrome_records(route,at DESC);
{PRIVACY_SCHEMA};
CREATE TABLE IF NOT EXISTS chrome_secret_scans (
    site TEXT NOT NULL REFERENCES chrome_sites(id) ON DELETE CASCADE,
    record TEXT NOT NULL, engine TEXT NOT NULL, state TEXT NOT NULL, findings TEXT NOT NULL,
    PRIMARY KEY(site,record)
);
CREATE TABLE IF NOT EXISTS chrome_privacy_cache (
    site TEXT NOT NULL REFERENCES chrome_sites(id) ON DELETE CASCADE,
    engine TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL,
    PRIMARY KEY(site,engine,digest)
);
CREATE VIEW IF NOT EXISTS chrome_privacy_inputs AS
    SELECT r.site, r.id, r.at, r.rowid AS cursor,
           json_extract(r.summary,'$.url') AS url, json_extract(r.message,'$.method') AS method,
           r.message, s.id IS NOT NULL AS script, s.body_state, b.source
    FROM chrome_records r
    LEFT JOIN chrome_scripts s ON s.site=r.site AND s.id=r.id
    LEFT JOIN chrome_script_bodies b ON b.site=s.site AND b.digest=s.digest
    WHERE r.route IS NOT NULL OR s.id IS NOT NULL
    UNION ALL
    SELECT s.site, s.id, s.at, -s.rowid, s.url, s.method, NULL, 1, s.body_state, b.source
    FROM chrome_scripts s
    LEFT JOIN chrome_script_bodies b ON b.site=s.site AND b.digest=s.digest
    WHERE NOT EXISTS (SELECT 1 FROM chrome_records r WHERE r.site=s.site AND r.id=s.id);
CREATE TABLE IF NOT EXISTS chrome_import (source TEXT PRIMARY KEY);
"""

PRIVACY_QUEUE = """
    FROM chrome_privacy_inputs r
    LEFT JOIN chrome_privacy_scans p ON p.site=r.site AND p.record=r.id AND p.version=:version
    LEFT JOIN chrome_secret_scans s ON s.site=r.site AND s.record=r.id
    LEFT JOIN chrome_records c ON c.site=r.site AND c.id=r.id
    LEFT JOIN chrome_routes t ON t.id=c.route
    WHERE r.site=:site AND r.cursor<=:through AND (:after IS NULL OR r.cursor>:after)
      AND (p.record IS NULL OR (:engine IS NOT NULL AND (s.engine IS NOT :engine OR s.state='error')))
"""


class ReviewConflict(Exception):
    pass


class PrivacyCache:
    def __init__(self, db, site):
        self.db = db
        self.site = site
        self.pending = {}

    def get(self, engine, digest):
        if (engine, digest) in self.pending:
            return self.pending[engine, digest]
        row = self.db.execute("SELECT result FROM chrome_privacy_cache WHERE site=? AND engine=? AND digest=?",
                              (self.site, engine, digest)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, engine, digest, result):
        self.pending[engine, digest] = result

    def save(self):
        self.db.executemany("INSERT OR IGNORE INTO chrome_privacy_cache VALUES (?,?,?,?)", [
            (self.site, engine, digest, json.dumps(result)) for (engine, digest), result in self.pending.items()
        ])


def merged_privacy_findings(privacy, secrets):
    private = json.loads(privacy) if privacy else []
    secret = json.loads(secrets) if secrets else []
    if not secret:
        return private
    keys = {(item["section"], item["start"], item["end"]) for item in secret}
    for item in private:
        key = (item["section"], item["start"], item["end"])
        if item["entity"] in {"HARDCODED_CREDENTIAL", "PRIVATE_KEY_HEADER"} and key in keys:
            continue
        secret.append(item)
    return secret


def privacy_group(row):
    path = urlsplit(row["url"]).path or "/"
    if row["script"]:
        return "script", None, path
    return "http", row["method"], row["route_path"] or path


def privacy_location(finding):
    path = tuple(finding["path"])
    if finding.get("source") and path:
        path = (path[0].casefold(),)
    return path or (finding["start"], finding["end"])


def archived_path(path):
    segments = []
    previous = ""
    for raw in path.split("/"):
        value = unquote(raw)
        if not value:
            segments.append("")
        elif (previous in SENSITIVE_PARENT and value.casefold() not in FIXED_ACTION):
            segments.append("{id}")
        elif value in {DYNAMIC, "{id}"} or OPAQUE.fullmatch(value):
            segments.append("{id}")
        elif not LABEL.fullmatch(value) or (len(value) >= 20 and any(c.isdigit() for c in value)):
            segments.append("{id}")
        else:
            segments.append(raw)
        previous = value.casefold().replace("_", "-")
    return "/".join(segments) or "/"


def archive_site_id(scope, project=DEFAULT_PROJECT):
    return sha(scope if project == DEFAULT_PROJECT else project + "\n" + scope)


def archive_route_id(site, path, method):
    return sha(site + "\n" + (method or "") + "\n" + path)


def archive_route(scope, path, method, project=DEFAULT_PROJECT):
    saved = archived_path(path)
    return {"saved_id": archive_route_id(archive_site_id(scope, project), saved, method), "saved_path": saved}


def location_file(value):
    try:
        path = unquote(urlsplit(value).path)
    except ValueError:
        return ""
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def location_row(route, kind, item):
    file = location_file(item.get("url", ""))
    original = item.get("original") or {}
    return (
        route, kind, file, item.get("function") or "", item["line"], item["column"],
        original.get("file") or "", original.get("line", 0), original.get("column", 0),
    )


def add_route(db, site, path, method, source):
    saved_path = archived_path(path)
    rid = archive_route_id(site, saved_path, method)
    db.execute("INSERT OR IGNORE INTO chrome_routes(id,site,path,method) VALUES (?,?,?,?)",
               (rid, site, saved_path, method or ""))
    db.execute("INSERT OR IGNORE INTO chrome_sources VALUES (?,?)", (rid, source))
    return rid


class ChromeStore:
    def __init__(self, path, *, seed=True, create=True):
        self.path = path
        self.seed = seed
        self.create = create
        self._ready = False
        self._init_lock = Lock()

    @contextmanager
    def database(self, *, write=False):
        with self._init_lock:
            if not self.path.is_file():
                if not write:
                    yield None
                    return
                if not self.create:
                    raise FileNotFoundError(self.path)
            if not self._ready:
                try:
                    fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
                with closing(sqlite3.connect(self.path)) as setup, setup:
                    setup.execute("PRAGMA foreign_keys=OFF")
                    setup.execute("BEGIN IMMEDIATE")
                    initialized = setup.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chrome_projects'").fetchone()
                    for statement in SCHEMA.split(";"):
                        if statement.strip():
                            setup.execute(statement)
                    legacy = not any(row[1] == "project" for row in setup.execute("PRAGMA table_info(chrome_sites)"))
                    if (self.seed and not initialized) or legacy:
                        has_sites = setup.execute("SELECT 1 FROM chrome_sites LIMIT 1").fetchone()
                        name = "기존 Chrome 지도" if has_sites else "기본 프로젝트"
                        setup.execute("INSERT OR IGNORE INTO chrome_projects VALUES (?,?)", (DEFAULT_PROJECT, name))
                    if legacy:
                        setup.execute("CREATE TABLE chrome_sites_new " + SITE_COLUMNS)
                        setup.execute("INSERT INTO chrome_sites_new SELECT id,origin,revision,? FROM chrome_sites", (DEFAULT_PROJECT,))
                        setup.execute("DROP TABLE chrome_sites")
                        setup.execute("ALTER TABLE chrome_sites_new RENAME TO chrome_sites")
                        if setup.execute("PRAGMA foreign_key_check").fetchone():
                            raise sqlite3.IntegrityError("Chrome 사이트 마이그레이션 오류")
                    if any(row[2] == "chrome_records" for row in setup.execute(
                        "PRAGMA foreign_key_list(chrome_privacy_scans)"
                    )):
                        setup.execute("ALTER TABLE chrome_privacy_scans RENAME TO chrome_privacy_record_scans")
                        setup.execute(PRIVACY_SCHEMA)
                        setup.execute("INSERT INTO chrome_privacy_scans SELECT * FROM chrome_privacy_record_scans")
                        setup.execute("DROP TABLE chrome_privacy_record_scans")
                self._ready = True
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def projects(self):
        with self.database() as db:
            if db is None:
                return [{"id": DEFAULT_PROJECT, "name": "기본 프로젝트"}]
            return [dict(row) for row in db.execute("SELECT id,name FROM chrome_projects ORDER BY name,id")]

    def delete_project(self, project):
        with self.database(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM chrome_projects WHERE id=?", (project,)).fetchone():
                return False
            sites = "SELECT id FROM chrome_sites WHERE project=?"
            routes = "SELECT id FROM chrome_routes WHERE site IN (" + sites + ")"
            for table in ("chrome_reviews", "chrome_locations", "chrome_statuses", "chrome_sources"):
                db.execute(f"DELETE FROM {table} WHERE route IN ({routes})", (project,))
            db.execute(f"DELETE FROM chrome_routes WHERE site IN ({sites})", (project,))
            db.execute("DELETE FROM chrome_sites WHERE project=?", (project,))
            db.execute("DELETE FROM chrome_projects WHERE id=?", (project,))
        return True

    def observe(self, scope, row, project=DEFAULT_PROJECT, capture=None):
        path = observed_route_path(row)
        resource = resource_type(row) if path is None and capture is not None else None
        script = resource == "script"
        if path is None and resource not in {"script", "map"}:
            return
        site = archive_site_id(scope, project)
        body = row.response_body
        source = body.text if script and body.state in {"available", "truncated"} else None
        message = row.model_dump(mode="json") if capture is not None else None
        if source is not None:
            # The same script body can be shared by several HTTP records.
            message["response_body"]["text"] = None
        with self.database(write=True) as db:
            db.execute("INSERT OR IGNORE INTO chrome_sites(id,origin,project) VALUES (?,?,?)", (site, scope, project))
            if message is not None and db.execute(
                "SELECT 1 FROM chrome_records WHERE site=? AND id=?", (site, str(row.id))
            ).fetchone():
                return False
            rid = add_route(db, site, path, row.method, "HTTP") if path is not None else None
            if message is not None:
                summary = record_summary(row) | {"session": capture, "archived": True}
                db.execute("INSERT INTO chrome_records VALUES (?,?,?,?,?,?,?)", (
                    site, str(row.id), capture, rid, row.at, json.dumps(summary),
                    json.dumps(message | {"fields": request_fields(row)}),
                ))
            if resource == "map":
                db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))
                return True
            if script:
                digest = sha(source) if source is not None else None
                if digest is not None:
                    db.execute("INSERT OR IGNORE INTO chrome_script_bodies VALUES (?,?,?)", (site, digest, source))
                script_id = str(row.id)
                changed = db.execute("""
                    INSERT OR IGNORE INTO chrome_scripts
                    (id,site,capture,url,method,status,wire_status,at,body_state,digest,asset)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, (script_id, site, capture, row.url, row.method, row.status, row.wire_status, row.at,
                      body.state, digest, script_id)).rowcount
                if changed:
                    db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))
                return True
            now = datetime.now(UTC).isoformat(timespec="milliseconds")
            db.execute("UPDATE chrome_routes SET last_seen=? WHERE id=?", (now, rid))
            db.executemany("INSERT OR IGNORE INTO chrome_statuses VALUES (?,?,?)", [
                (rid, side, code) for side, code in [("BROWSER", row.status), ("WIRE", row.wire_status)]
                if code is not None
            ])
            db.executemany("INSERT OR IGNORE INTO chrome_locations VALUES (?,?,?,?,?,?,?,?,?)", [
                location_row(rid, "RUNTIME", frame.model_dump()) for frame in row.initiator
            ])
            db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))
            return True

    def save_scripts(self, site, capture, scripts, snapshot, links):
        assets = {asset["id"]: asset for asset in snapshot["assets"]}
        references = defaultdict(list)
        for ref in snapshot["references"]:
            references[ref["asset"]].append(ref)
        sensitive = defaultdict(list)
        for item in snapshot["sensitive"]:
            sensitive[item["asset"]].append(item)
        strings = defaultdict(list)
        for group in snapshot["strings"]:
            for position in group["positions"]:
                strings[position["asset"]].append({
                    **{key: group[key] for key in ("id", "value", "kind", "dynamic")},
                    "position": position | {"session": capture, "archived": True},
                })
        with self.database(write=True) as db:
            before = db.total_changes
            for script in scripts:
                asset = assets.get(script["asset"])
                if asset is None:
                    continue
                analysis = None
                if asset["id"] == script["id"]:
                    analysis = json.dumps({
                        "status": asset["status"], "map_status": asset.get("map_status"),
                        "limited": asset.get("limited", False), "references": references[asset["id"]],
                        "sensitive": sensitive[asset["id"]],
                        "strings": strings[asset["id"]],
                    }, sort_keys=True)
                db.execute("""
                    UPDATE chrome_scripts SET asset=?,analysis=?
                    WHERE site=? AND capture=? AND id=? AND (asset<>? OR analysis IS NOT ?)
                """, (asset["id"], analysis, site, capture, script["id"], asset["id"], analysis))
            db.executemany("""
                INSERT INTO chrome_runtime_links VALUES (?,?,?,?,?,?)
                ON CONFLICT(route,file,line,column) DO UPDATE SET at=excluded.at,script=excluded.script
                WHERE excluded.at > at OR (excluded.at = at AND excluded.script <> script)
            """, links)
            if any(ref.get("linked") for ref in snapshot["references"]) or db.execute("""
                SELECT 1 FROM chrome_routes r JOIN chrome_sources s ON s.route=r.id
                WHERE r.site=? AND s.source=? LIMIT 1
            """, (site, LINKED_SOURCE)).fetchone():
                self.sync_linked_routes(db, site)
            if db.total_changes != before:
                db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))

    def bundle_captures(self, site):
        with self.database() as db:
            if db is None:
                raise FileNotFoundError(self.path)
            return [row[0] for row in db.execute("""
                SELECT DISTINCT capture FROM chrome_scripts WHERE site=? ORDER BY capture
            """, (site,))]

    def site_meta(self, site):
        with self.database() as db:
            if db is None:
                return None
            row = db.execute("SELECT origin, project FROM chrome_sites WHERE id=?", (site,)).fetchone()
            return dict(row) if row else None

    def reanalyze_inputs(self, site, capture):
        with self.database() as db:
            if db is None:
                raise FileNotFoundError(self.path)
            return db.execute("""
                SELECT s.asset, a.url, b.source, json_extract(r.message,'$.document') AS document
                FROM chrome_scripts s
                JOIN chrome_scripts a ON a.site=s.site AND a.id=s.asset
                JOIN chrome_script_bodies b ON b.site=a.site AND b.digest=a.digest
                LEFT JOIN chrome_records r ON r.site=s.site AND r.id=s.id
                WHERE s.site=? AND s.capture=? AND a.body_state='available'
                ORDER BY s.asset
            """, (site, capture)).fetchall()

    def html_records(self, site):
        with self.database() as db:
            if db is None:
                return []
            return db.execute("""
                SELECT id, capture, message, b.source
                FROM chrome_records r
                LEFT JOIN chrome_script_bodies b ON b.site=r.site AND b.digest=json_extract(r.message,'$.response_body.text')
                WHERE r.site=? AND json_extract(r.message,'$.resource')='Document'
            """, (site,)).fetchall()

    def update_script_analyses(self, site, updates):
        if not updates:
            return
        with self.database(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.total_changes
            for asset, analyzed in updates.items():
                row = db.execute("SELECT analysis FROM chrome_scripts WHERE site=? AND id=?", (site, asset)).fetchone()
                if row is None:
                    continue
                existing = json.loads(row["analysis"]) if row["analysis"] else {}
                linked = [ref for ref in existing.get("references", []) if ref.get("linked")]
                payload = {
                    "status": analyzed["status"],
                    "map_status": analyzed.get("map_status"),
                    "limited": analyzed.get("limited", False),
                    "references": analyzed.get("references", []) + linked,
                    "sensitive": analyzed.get("sensitive", []),
                    "strings": analyzed.get("strings", []),
                }
                db.execute("UPDATE chrome_scripts SET analysis=? WHERE site=? AND id=?",
                           (json.dumps(payload, sort_keys=True), site, asset))
            if db.total_changes != before:
                db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))

    def bundle_inputs(self, site, capture):
        with self.database() as db:
            if db is None:
                raise FileNotFoundError(self.path)
            return db.execute("""
                SELECT s.asset, a.url, b.source, json_extract(r.message,'$.document') AS document
                FROM chrome_scripts s
                JOIN chrome_scripts a ON a.site=s.site AND a.id=s.asset
                JOIN chrome_script_bodies b ON b.site=a.site AND b.digest=a.digest
                LEFT JOIN chrome_records r ON r.site=s.site AND r.id=s.id
                WHERE s.site=? AND s.capture=? AND a.body_state='available' AND instr(b.source,'TURBOPACK')>0
                ORDER BY s.asset
            """, (site, capture)).fetchall()

    def bundle_maps(self, site, capture):
        with self.database() as db:
            if db is None:
                raise FileNotFoundError(self.path)
            return [json.loads(row[0]) for row in db.execute("""
                SELECT message FROM chrome_records
                WHERE site IN (SELECT id FROM chrome_sites WHERE project=(SELECT project FROM chrome_sites WHERE id=?))
                  AND capture=? AND json_extract(message,'$.response_body.state')='available'
                  AND instr(lower(json_extract(message,'$.url')), '.map')>0
            """, (site, capture))]

    def save_linked_references(self, site, updates):
        if not updates:
            return 0
        count = 0
        with self.database(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.total_changes
            for asset, refs in updates.items():
                row = db.execute("SELECT analysis FROM chrome_scripts WHERE site=? AND id=?",
                                 (site, asset)).fetchone()
                if row is None:
                    continue
                analysis = json.loads(row["analysis"]) if row["analysis"] else {}
                existing = analysis.get("references", [])
                combined = [ref for ref in existing if not ref.get("linked")] + refs
                if combined != existing:
                    analysis["references"] = combined
                    db.execute("UPDATE chrome_scripts SET analysis=? WHERE site=? AND id=?",
                               (json.dumps(analysis, sort_keys=True), site, asset))
                count += sum(ref["kind"] == "CALL" and ref["path"] is not None for ref in refs)
            self.sync_linked_routes(db, site)
            if db.total_changes != before:
                db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))
        return count

    @staticmethod
    def sync_linked_routes(db, site):
        retained = set()
        for path, method in db.execute("""
            SELECT DISTINCT ref.value ->> '$.path', ref.value ->> '$.method'
            FROM chrome_scripts s JOIN chrome_sites scope ON scope.id=s.site,
                 json_each(s.analysis, '$.references') ref
            WHERE s.site=? AND ref.value ->> '$.linked'=1 AND ref.value ->> '$.kind'='CALL'
              AND ref.value ->> '$.origin'=scope.origin AND ref.value ->> '$.path' IS NOT NULL
        """, (site,)).fetchall():
            route = archive_route_id(site, archived_path(path), method)
            if route not in retained:
                if not db.execute("SELECT 1 FROM chrome_sources WHERE route=? AND source=?",
                                  (route, LINKED_SOURCE)).fetchone():
                    add_route(db, site, path, method, LINKED_SOURCE)
                retained.add(route)
        obsolete = [row[0] for row in db.execute("""
            SELECT r.id FROM chrome_routes r JOIN chrome_sources s ON s.route=r.id
            WHERE r.site=? AND s.source=?
        """, (site, LINKED_SOURCE)) if row[0] not in retained]
        db.executemany("DELETE FROM chrome_sources WHERE route=? AND source=?",
                       [(route, LINKED_SOURCE) for route in obsolete])
        db.executemany("""
            DELETE FROM chrome_routes WHERE id=?
              AND NOT EXISTS (SELECT 1 FROM chrome_sources WHERE route=chrome_routes.id)
              AND NOT EXISTS (SELECT 1 FROM chrome_reviews WHERE route=chrome_routes.id)
        """, [(route,) for route in obsolete])

    def linked_fragments(self, site):
        with self.database() as db:
            if db is None:
                return []
            return [row[0] for row in db.execute("""
                SELECT DISTINCT ref.value ->> '$.fragment'
                FROM chrome_scripts s JOIN chrome_sites scope ON scope.id=s.site,
                     json_each(s.analysis, '$.references') ref
                WHERE s.site=? AND ref.value ->> '$.origin'=scope.origin
                  AND ref.value ->> '$.fragment' IS NOT NULL ORDER BY 1
            """, (site,))]

    def scripts(self, site):
        with self.database() as db:
            rows = db.execute("""
                SELECT id,capture AS session,url,method,status,wire_status,at,body_state,asset,
                    json_extract(analysis,'$.status') AS analysis_status,
                    json_extract(analysis,'$.map_status') AS map_status,
                    json_extract(analysis,'$.limited') AS limited,
                    json_type(analysis,'$.strings') IS NOT NULL AS indexed,
                    EXISTS(SELECT 1 FROM chrome_records r WHERE r.site=s.site AND r.id=s.id) AS has_http
                FROM chrome_scripts s WHERE site=? ORDER BY at DESC,id
            """, (site,))
            scripts, assets = [], []
            for row in rows:
                script = dict(row)
                analysis_status = script.pop("analysis_status")
                map_status = script.pop("map_status")
                limited = script.pop("limited")
                indexed = script.pop("indexed")
                scripts.append(script | {"archived": True})
                if row["id"] == row["asset"]:
                    status = analysis_status or ("PENDING" if row["body_state"] == "available" else row["body_state"])
                    assets.append({
                        "id": row["id"], "session": row["session"], "url": row["url"], "archived": True,
                        "status": "INCOMPLETE" if status == "PENDING" else status,
                        "map_status": map_status, "limited": bool(limited), "indexed": bool(indexed),
                    })
            return {"scripts": scripts, "assets": assets}

    def script(self, site, script):
        with self.database() as db:
            if db is None:
                return None
            row = db.execute("""
                SELECT s.body_state, b.source, a.analysis FROM chrome_scripts s
                JOIN chrome_scripts a ON a.id=s.asset AND a.site=s.site
                LEFT JOIN chrome_script_bodies b ON b.site=s.site AND b.digest=s.digest
                JOIN chrome_sites target ON target.id=?
                JOIN chrome_sites owner ON owner.id=s.site
                WHERE s.id=? AND owner.project=target.project AND (
                    s.site=target.id
                    OR EXISTS(
                        SELECT 1 FROM json_each(a.analysis, '$.references') ref
                        WHERE ref.value ->> '$.origin'=target.origin AND ref.value ->> '$.path' IS NOT NULL
                    )
                    OR EXISTS(
                        SELECT 1 FROM chrome_runtime_links l
                        JOIN chrome_routes r ON r.id=l.route
                        WHERE l.script=s.id AND r.site=target.id
                    )
                )
                ORDER BY s.site=target.id DESC LIMIT 1
            """, (site, script)).fetchone()
            if row is None:
                return None
            result = json.loads(row["analysis"]) if row["analysis"] else {}
            return {
                "response_body": {"state": row["body_state"], "text": row["source"]},
                "references": result.get("references", []), "sensitive": result.get("sensitive", []),
            }

    def strings(self, site, asset=None):
        with self.database() as db:
            rows = db.execute("""
                SELECT json_extract(analysis,'$.strings') FROM chrome_scripts
                WHERE site=? AND (? IS NULL OR id=?) AND analysis IS NOT NULL ORDER BY at,id
            """, (site, asset, asset))
            for (strings,) in rows:
                if strings:
                    yield from json.loads(strings)

    def record(self, site, record):
        with self.database() as db:
            row = db.execute("""
                SELECT r.message, b.source
                FROM chrome_records r
                LEFT JOIN chrome_scripts s ON s.site=r.site AND s.id=r.id
                LEFT JOIN chrome_script_bodies b ON b.site=s.site AND b.digest=s.digest
                WHERE r.site=? AND r.id=?
            """, (site, record)).fetchone()
            return self.record_message(row) if row is not None else None

    def privacy_queue(self, site, version, through, limit, engine=None, after=None):
        with self.database() as db:
            if db is None:
                return through or 0, []
            if through is None:
                through = db.execute(
                    "SELECT COALESCE(MAX(rowid),0) FROM chrome_records WHERE site=?", (site,)
                ).fetchone()[0]
            rows = db.execute("""
                SELECT r.id, r.message, r.script, r.source, r.url, r.body_state, r.cursor,
                       p.record IS NULL AS needs_privacy,
                       (:engine IS NOT NULL AND (s.engine IS NOT :engine OR s.state='error')) AS needs_secrets
            """ + PRIVACY_QUEUE + " ORDER BY r.cursor LIMIT :limit", {
                "engine": engine, "version": version, "site": site, "through": through, "after": after, "limit": limit,
            }).fetchall()
        inputs = []
        for row in rows:
            inputs.append((row["id"], self.privacy_message(row), bool(row["script"]), row["cursor"],
                           bool(row["needs_privacy"]), bool(row["needs_secrets"])))
        return through, inputs

    @staticmethod
    def privacy_message(row):
        if row["message"] is not None:
            return ChromeStore.record_message(row)
        return {"url": row["url"], "request_body": {"state": "unavailable"},
                "response_body": {"state": row["body_state"], "text": row["source"]}}

    def pending_privacy_groups(self, site, version, through, engine, after):
        with self.database() as db:
            rows = db.execute("SELECT DISTINCT r.script, r.url, r.method, t.path AS route_path " + PRIVACY_QUEUE, {
                "engine": engine, "version": version, "site": site, "through": through, "after": after,
            })
            return len({privacy_group(row) for row in rows})

    @contextmanager
    def privacy_cache(self, site):
        with self.database(write=True) as db:
            cache = PrivacyCache(db, site)
            yield cache
            cache.save()

    def save_privacy(self, site, version, scans):
        with self.database(write=True) as db:
            db.executemany("""
                INSERT INTO chrome_privacy_scans(site,record,version,coverage,findings)
                SELECT site,id,?,?,? FROM chrome_privacy_inputs WHERE site=? AND id=?
                ON CONFLICT(site,record) DO UPDATE SET
                    version=excluded.version,coverage=excluded.coverage,findings=excluded.findings
                WHERE chrome_privacy_scans.version<excluded.version
            """, [(version, json.dumps(coverage), json.dumps(findings), site, record)
                  for record, coverage, findings in scans])

    def save_secrets(self, site, engine, scans):
        with self.database(write=True) as db:
            db.executemany("""
                INSERT INTO chrome_secret_scans(site,record,engine,state,findings)
                SELECT site,id,?,?,? FROM chrome_privacy_inputs WHERE site=? AND id=?
                ON CONFLICT(site,record) DO UPDATE SET
                    engine=excluded.engine, state=excluded.state,
                    findings=CASE WHEN excluded.state='error'
                                  THEN chrome_secret_scans.findings ELSE excluded.findings END
            """, [(engine, state, json.dumps(findings), site, record)
                  for record, state, findings in scans])

    def secret_coverage(self, site, engine):
        with self.database() as db:
            if db is None:
                return {}
            return dict(db.execute("""
                SELECT CASE WHEN s.record IS NULL OR (? IS NOT NULL AND s.engine<>?) THEN 'pending'
                            ELSE s.state END AS state, COUNT(*)
                FROM chrome_privacy_inputs r LEFT JOIN chrome_secret_scans s ON s.site=r.site AND s.record=r.id
                WHERE r.site=? GROUP BY 1
            """, (engine, engine, site)))

    def privacy_results(self, site, version, entities, scope, limit, offset, query=""):
        with self.database() as db:
            if db is None:
                return {}, {}, []
            pending = db.execute("""
                SELECT COUNT(*) FROM chrome_privacy_inputs r
                LEFT JOIN chrome_privacy_scans p ON p.site=r.site AND p.record=r.id AND p.version=?
                WHERE r.site=? AND p.record IS NULL
            """, (version, site)).fetchone()[0]
            counts = {"pending": pending} if pending else {}
            for section, state, count in db.execute("""
                SELECT c.key, c.value, COUNT(*) FROM chrome_privacy_scans p,
                    json_each(CASE WHEN json_valid(p.coverage) THEN p.coverage ELSE '{}' END) c
                WHERE p.site=? AND p.version=? GROUP BY c.key,c.value
            """, (site, version)):
                counts.setdefault(section, {})[state] = count
            rows = db.execute("""
                SELECT r.id AS record, p.coverage, r.url, r.method, r.at, r.script,
                       r.message IS NULL AS script_only, t.path AS route_path,
                       p.findings, s.findings AS secrets
                FROM chrome_privacy_inputs r
                LEFT JOIN chrome_privacy_scans p ON p.site=r.site AND p.record=r.id AND p.version=?
                LEFT JOIN chrome_secret_scans s ON s.site=r.site AND s.record=r.id
                LEFT JOIN chrome_records c ON c.site=r.site AND c.id=r.id
                LEFT JOIN chrome_routes t ON t.id=c.route
                WHERE r.site=? AND (json_array_length(p.findings)>0 OR json_array_length(s.findings)>0)
                ORDER BY r.at DESC,r.id
            """, (version, site))
            groups = {}
            for row in rows:
                findings = merged_privacy_findings(row["findings"], row["secrets"])
                findings = [finding for finding in findings if finding["section"].startswith(scope)]
                if not findings:
                    continue
                grouped = groups.setdefault(privacy_group(row), {})
                coverage = json.loads(row["coverage"]) if row["coverage"] else {}
                message = None
                occurrences = Counter()
                for finding in sorted(findings, key=lambda item: item["start"]):
                    fingerprint = finding.pop("fingerprint", None)
                    if fingerprint is None:
                        if message is None:
                            raw = db.execute("SELECT * FROM chrome_privacy_inputs WHERE site=? AND id=?",
                                             (site, row["record"])).fetchone()
                            message = self.privacy_message(raw)
                        fingerprint = finding_fingerprint(message, finding) or row["record"]
                    key = (finding["entity"], finding["section"], privacy_location(finding), fingerprint)
                    occurrences[key] += 1
                    entry = grouped.setdefault((*key, occurrences[key]), finding | {"evidence": []})
                    entry["evidence"].append({key: row[key] for key in ("record", "url", "method", "script_only", "at")} | {
                        key: finding[key] for key in ("start", "end", "source", "path", "line", "column", "exact", "engine", "rules")
                        if key in finding
                    } | {"partial": coverage.get(finding["section"]) == "partial"})
        items = [{"kind": kind, "method": method, "path": path, "findings": list(grouped.values())}
                 for (kind, method, path), grouped in groups.items()]
        query = query.strip().casefold()
        if query:
            self.add_privacy_matches(site, items)
        summary = Counter()
        visible = []
        for item in items:
            findings = item["findings"]
            if query and query not in f"{item['method'] or ''} {item['path']}".casefold():
                findings = [entry for entry in findings if query in (entry["matched"] or "").casefold()
                            or any(query in urlsplit(record["url"]).path.casefold() for record in entry["evidence"])]
            summary.update(entry["entity"] for entry in findings)
            findings = [entry for entry in findings if not entities or entry["entity"] in entities]
            if findings:
                visible.append(item | {"findings": findings})
        page = visible[offset:offset + limit]
        if not query:
            self.add_privacy_matches(site, page)
        return counts, dict(summary), page

    def add_privacy_matches(self, site, page):
        findings = defaultdict(list)
        for item in page:
            for finding in item["findings"]:
                finding["matched"] = None
                findings[finding["evidence"][0]["record"]].append(finding)
        if not findings:
            return
        with self.database() as db:
            if db is None:
                return
            for records in batched(findings, 128):
                parameters = ",".join("?" for _ in records)
                rows = db.execute("SELECT * FROM chrome_privacy_inputs WHERE site=? AND id IN (" + parameters + ")",
                                  (site, *records))
                for row in rows:
                    message = self.privacy_message(row)
                    for finding in findings[row["id"]]:
                        finding["matched"] = matched_value(message, finding)

    @staticmethod
    def record_message(row):
        message = json.loads(row["message"])
        if row["source"] is not None:
            message["response_body"]["text"] = row["source"]
        return message

    def source_records(self, site, record, url):
        with self.database() as db:
            rows = db.execute("""
                SELECT r.message, b.source
                FROM chrome_records r
                LEFT JOIN chrome_scripts s ON s.site=r.site AND s.id=r.id
                LEFT JOIN chrome_script_bodies b ON b.site=s.site AND b.digest=s.digest
                WHERE r.site=? AND r.route IS NULL
                    AND r.capture=(SELECT capture FROM chrome_records WHERE site=? AND id=?)
                    AND (s.id IS NULL OR substr(s.url,1,instr(s.url || '#','#')-1)=?)
            """, (site, site, record, url))
            return [self.record_message(row) for row in rows]

    def legacy_initiator(self, site, record, url, line, column):
        path = archived_path(urlsplit(url).path)
        with self.database() as db:
            rows = db.execute("""
                SELECT l.file,l.script,s.url FROM chrome_runtime_links l
                JOIN chrome_records r ON r.route=l.route AND r.at=l.at
                JOIN chrome_scripts s ON s.site=r.site AND s.capture=r.capture AND s.id=l.script
                WHERE r.site=? AND r.id=? AND l.file IN (?, '') AND l.line=? AND l.column=?
                ORDER BY l.file DESC
            """, (site, record, location_file(url), line, column))
            # Earlier archives could omit the filename from the runtime link.
            return next((row["script"] for row in rows if archived_path(urlsplit(row["url"]).path) == path), None)

    @staticmethod
    def stored_references(db, site, capture=None, *, include_project=False):
        scope_sql = (
            "site IN (SELECT id FROM chrome_sites WHERE project=(SELECT project FROM chrome_sites WHERE id=?))"
            if include_project else "site=?"
        )
        for row in db.execute(f"""
            SELECT capture, analysis FROM chrome_scripts
            WHERE {scope_sql} AND analysis IS NOT NULL AND (? IS NULL OR capture=?)
        """, (site, capture, capture)):
            for ref in json.loads(row["analysis"]).get("references", []):
                yield ref | {"session": row["capture"], "archived": True}

    def record_references(self, site, record):
        with self.database() as db:
            row = db.execute("SELECT capture FROM chrome_records WHERE site=? AND id=?", (site, record)).fetchone()
            if row is None:
                return []
            return [*self.stored_references(db, site, row["capture"], include_project=True),
                    *self.other_linked_references(db, site, row["capture"])]

    @staticmethod
    def other_linked_references(db, site, capture):
        for session, ref in db.execute("""
            SELECT s.capture, ref.value FROM chrome_scripts s, json_each(s.analysis,'$.references') ref
            WHERE s.site=? AND s.capture<>? AND ref.value ->> '$.linked'=1
        """, (site, capture)):
            yield json.loads(ref) | {"session": session, "archived": True}

    def linked_from_other_captures(self, site, capture):
        with self.database() as db:
            return list(self.other_linked_references(db, site, capture)) if db else []

    def route_references(self, site, route):
        with self.database() as db:
            row = db.execute("""
                SELECT r.path, r.method, s.origin FROM chrome_routes r
                JOIN chrome_sites s ON s.id=r.site WHERE r.site=? AND r.id=?
            """, (site, route)).fetchone()
            if row is None:
                return None
            return [
                ref for ref in self.stored_references(db, site, include_project=True)
                if ref["origin"] == row["origin"] and ref["path"] and archived_path(ref["path"]) == row["path"]
                and (ref["method"] is None or ref["method"] == row["method"])
            ]

    def save_analysis(self, scope, references, routes, project=DEFAULT_PROJECT):
        scoped = [
            row for row in references
            if not row.get("linked") and row["origin"] == scope and row["path"]
            and row["kind"] in {"CALL", "NAVIGATION", "STRING", "DYNAMIC"}
        ]
        if not scoped:
            return
        unknown_paths = {archived_path(row["path"]) for row in routes if row["method"] is None}
        site = archive_site_id(scope, project)
        with self.database(write=True) as db:
            before = db.total_changes
            db.execute("INSERT OR IGNORE INTO chrome_sites(id,origin,project) SELECT ?,?,id FROM chrome_projects WHERE id=?",
                       (site, scope, project))
            if not db.execute("SELECT 1 FROM chrome_sites WHERE id=?", (site,)).fetchone():
                return
            targets = defaultdict(set)
            for route in db.execute("SELECT id,path FROM chrome_routes WHERE site=?", (site,)):
                targets[route["path"]].add(route["id"])
            for row in sorted(scoped, key=lambda row: row["kind"] == "STRING"):
                saved = archived_path(row["path"])
                kind = "TEMPLATE" if row["kind"] == "DYNAMIC" else row["kind"]
                if kind != "STRING" or not targets[saved] or saved in unknown_paths:
                    rid = add_route(db, site, row["path"], row["method"], kind)
                    targets[saved].add(rid)
                ids = targets[saved] if kind == "STRING" else {rid}
                db.executemany("INSERT OR IGNORE INTO chrome_sources VALUES (?,?)", [(rid, kind) for rid in ids])
                db.executemany("INSERT OR IGNORE INTO chrome_locations VALUES (?,?,?,?,?,?,?,?,?)", [
                    location_row(rid, kind, row) for rid in ids
                ])
            if db.total_changes != before:
                db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))

    def sites(self):
        with self.database() as db:
            if db is None:
                return []
            return [dict(row) for row in db.execute("SELECT * FROM chrome_sites ORDER BY origin")]

    def has_site(self, site):
        if not self.path.is_file():
            return False
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT 1 FROM chrome_sites WHERE id=?", (site,)).fetchone() is not None

    def routes(self, site):
        with self.database() as db:
            scope = db.execute("SELECT origin FROM chrome_sites WHERE id=?", (site,)).fetchone() if db else None
            if scope is None:
                return None
            records = defaultdict(list)
            for record in db.execute("SELECT route,summary FROM chrome_records WHERE site=? AND route IS NOT NULL ORDER BY at DESC,id", (site,)):
                records[record["route"]].append(json.loads(record["summary"]))
            references = defaultdict(lambda: defaultdict(set))
            for path, method, kind in db.execute("""
                SELECT DISTINCT ref.value ->> '$.path', ref.value ->> '$.method', ref.value ->> '$.kind'
                FROM chrome_scripts s, json_each(s.analysis, '$.references') ref
                WHERE s.site IN (SELECT id FROM chrome_sites WHERE project=(SELECT project FROM chrome_sites WHERE id=?))
                  AND ref.value ->> '$.origin'=? AND ref.value ->> '$.path' IS NOT NULL
                  AND ref.value ->> '$.kind' IN ('CALL','NAVIGATION','STRING','DYNAMIC')
            """, (site, scope["origin"])):
                references[archive_route_id(site, archived_path(path), method)][path].add(
                    "TEMPLATE" if kind == "DYNAMIC" else kind
                )
            rows = db.execute("""
                SELECT r.id,r.path,r.method,r.last_seen,
                       EXISTS(SELECT 1 FROM chrome_reviews WHERE route=r.id) AS has_review,
                       (SELECT group_concat(DISTINCT CASE WHEN source='LINKED_CALL' THEN 'CALL' ELSE source END)
                        FROM chrome_sources WHERE route=r.id) AS sources
                FROM chrome_routes r WHERE r.site=? ORDER BY r.path,r.method
            """, (site,))
            return [dict(row) | {
                "method": row["method"] or None, "sources": sorted(row["sources"].split(",")) if row["sources"] else [],
                "records": records[row["id"]], "saved_id": row["id"], "saved_path": row["path"],
                "js_paths": {path: sorted(sources) for path, sources in references[row["id"]].items()},
                "http_paths": sorted({browser_path(urlsplit(record["url"]).path) for record in records[row["id"]]}),
            } for row in rows if row["sources"] or row["has_review"]]

    def detail(self, site, route):
        with self.database() as db:
            if db is None or not db.execute("SELECT 1 FROM chrome_routes WHERE id=? AND site=?", (route, site)).fetchone():
                return None
            review = db.execute("SELECT state,note,version FROM chrome_reviews WHERE route=?", (route,)).fetchone()
            statuses = db.execute("SELECT side,code FROM chrome_statuses WHERE route=? ORDER BY side,code", (route,))
            locations = [dict(row) for row in db.execute("""
                SELECT kind,file,function,line,column,original_file,original_line,original_column
                FROM chrome_locations WHERE route=? ORDER BY kind,file,line,column
            """, (route,))]
            scripts = {
                (row["file"], row["line"], row["column"]): {
                    "asset": row["id"], "url": row["url"], "session": row["capture"], "archived": True,
                }
                for row in db.execute("""
                    SELECT l.file,l.line,l.column,s.id,s.url,s.capture FROM chrome_runtime_links l
                    JOIN chrome_scripts s ON l.script=s.id
                     AND s.site IN (SELECT id FROM chrome_sites WHERE project=(SELECT project FROM chrome_sites WHERE id=?))
                    WHERE l.route=?
                """, (site, route))
            }
            doc_records = {}
            for row in db.execute("""
                SELECT id, capture, json_extract(message,'$.url') AS url
                FROM chrome_records
                WHERE site=? AND json_extract(message,'$.resource')='Document'
                ORDER BY at DESC, id
            """, (site,)):
                file_key = location_file(row["url"])
                if file_key not in doc_records:
                    doc_records[file_key] = {
                        "asset": row["id"], "url": row["url"], "session": row["capture"], "archived": True,
                    }
            for position in locations:
                if position["kind"] == "RUNTIME":
                    key = position["file"], position["line"], position["column"]
                    if key in scripts:
                        position["script"] = scripts[key]
                elif position["file"] in doc_records:
                    position["script"] = doc_records[position["file"]]
            return {
                "review": dict(review) if review else {"state": "UNREVIEWED", "note": "", "version": 0},
                "statuses": [dict(row) for row in statuses], "locations": locations,
            }

    def review(self, site, route, state, note, version):
        with self.database(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM chrome_routes WHERE id=? AND site=?", (route, site)).fetchone():
                return None
            current = db.execute("SELECT version FROM chrome_reviews WHERE route=?", (route,)).fetchone()
            if version != (current["version"] if current else 0):
                raise ReviewConflict
            db.execute("""
                INSERT INTO chrome_reviews VALUES (?,?,?,?)
                ON CONFLICT(route) DO UPDATE SET state=excluded.state,note=excluded.note,version=excluded.version
            """, (route, state, note, version + 1))
            db.execute("UPDATE chrome_sites SET revision=revision+1 WHERE id=?", (site,))
            return {"state": state, "note": note, "version": version + 1}
