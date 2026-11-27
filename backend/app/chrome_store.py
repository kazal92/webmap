"""Chrome 사이트 지도에서 복원할 메타데이터만 독립 SQLite 파일에 보관한다."""

import os
import re
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from threading import Lock
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from .chrome_analysis import DYNAMIC, observed_route_path
from .javascript import sha
from .sensitive_hints import PRIVATE_KEY, redact_note

LABEL = re.compile(r"[\w.-]{1,64}\Z")
IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]{0,63}\Z")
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
MEMO_SECRET_FIELD = re.compile(
    r"""(?i)\b(?:authorization|set-cookie|cookie|password|api[_-]?key|(?:access[_-]?)?token|client[_-]?secret)["']?\s*[:=]\s*\S"""
)
MEMO_QUERY = re.compile(r"[?&][\w%-]+=[^\s]+")
DEFAULT_PROJECT = "legacy"
SITE_COLUMNS = """(
    id TEXT PRIMARY KEY, origin TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
    project TEXT NOT NULL REFERENCES chrome_projects(id), UNIQUE(project,origin)
)"""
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
"""


class ReviewConflict(Exception):
    pass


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


def clean_note(note):
    if (redact_note(note) != note or PRIVATE_KEY.search(note) or MEMO_SECRET_FIELD.search(note)
            or MEMO_QUERY.search(note)):
        raise ValueError("메모에서 인증정보나 쿼리 값을 지운 뒤 저장하세요.")
    return note.strip()


def location_file(value):
    try:
        clean = unquote(urlsplit(value).path).replace("\\", "/").rsplit("/", 1)[-1]
    except ValueError:
        return ""
    if LABEL.fullmatch(clean) and clean not in {".", ".."} and not OPAQUE.fullmatch(clean.rsplit(".", 1)[0]):
        return clean
    return ""


def location_row(route, kind, item):
    file = location_file(item.get("url", ""))
    function = item.get("function") or ""
    original = item.get("original") or {}
    original_file = location_file(original.get("file", ""))
    return (
        route, kind, file, function if IDENTIFIER.fullmatch(function) and not OPAQUE.fullmatch(function) else "",
        item["line"], item["column"], original_file,
        original.get("line", 0) if original_file else 0,
        original.get("column", 0) if original_file else 0,
    )


def add_route(db, site, path, method, source):
    saved_path = archived_path(path)
    rid = archive_route_id(site, saved_path, method)
    db.execute("INSERT OR IGNORE INTO chrome_routes(id,site,path,method) VALUES (?,?,?,?)",
               (rid, site, saved_path, method or ""))
    db.execute("INSERT OR IGNORE INTO chrome_sources VALUES (?,?)", (rid, source))
    return rid


class ChromeStore:
    def __init__(self, path):
        self.path = path
        self._ready = False
        self._init_lock = Lock()

    @contextmanager
    def database(self, *, write=False):
        with self._init_lock:
            if not write and not self.path.is_file():
                yield None
                return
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
                    if not initialized or legacy:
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

    def create_project(self, name):
        name = clean_note(name)
        if not name:
            raise ValueError("프로젝트 이름을 입력하세요.")
        pid = uuid4().hex
        with self.database(write=True) as db:
            changed = db.execute("INSERT OR IGNORE INTO chrome_projects VALUES (?,?)", (pid, name)).rowcount
            if not changed:
                raise ValueError("같은 이름의 프로젝트가 있습니다.")
        return {"id": pid, "name": name}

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

    def observe(self, scope, row, project=DEFAULT_PROJECT):
        path = observed_route_path(row)
        if path is None:
            return
        site = archive_site_id(scope, project)
        with self.database(write=True) as db:
            db.execute("INSERT OR IGNORE INTO chrome_sites(id,origin,project) VALUES (?,?,?)", (site, scope, project))
            rid = add_route(db, site, path, row.method, "HTTP")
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

    def save_analysis(self, scope, references, routes, project=DEFAULT_PROJECT):
        scoped = [
            row for row in references
            if row["origin"] == scope and row["path"] and row["kind"] in {"CALL", "NAVIGATION", "STRING", "DYNAMIC"}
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

    def routes(self, site):
        with self.database() as db:
            if db is None or not db.execute("SELECT 1 FROM chrome_sites WHERE id=?", (site,)).fetchone():
                return None
            rows = db.execute("""
                SELECT r.id,r.path,r.method,r.last_seen,
                       (SELECT group_concat(source) FROM chrome_sources WHERE route=r.id) AS sources
                FROM chrome_routes r WHERE r.site=? ORDER BY r.path,r.method
            """, (site,))
            return [dict(row) | {
                "method": row["method"] or None, "sources": sorted(row["sources"].split(",")),
                "records": [], "saved_id": row["id"], "saved_path": row["path"],
            } for row in rows]

    def detail(self, site, route):
        with self.database() as db:
            if db is None or not db.execute("SELECT 1 FROM chrome_routes WHERE id=? AND site=?", (route, site)).fetchone():
                return None
            review = db.execute("SELECT state,note,version FROM chrome_reviews WHERE route=?", (route,)).fetchone()
            statuses = db.execute("SELECT side,code FROM chrome_statuses WHERE route=? ORDER BY side,code", (route,))
            locations = db.execute("""
                SELECT kind,file,function,line,column,original_file,original_line,original_column
                FROM chrome_locations WHERE route=? ORDER BY kind,file,line,column
            """, (route,))
            return {
                "review": dict(review) if review else {"state": "UNREVIEWED", "note": "", "version": 0},
                "statuses": [dict(row) for row in statuses], "locations": [dict(row) for row in locations],
            }

    def review(self, site, route, state, note, version):
        note = clean_note(note)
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
