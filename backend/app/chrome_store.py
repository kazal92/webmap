"""Chrome 사이트 지도에서 복원할 메타데이터만 독립 SQLite 파일에 보관한다."""

import os
import re
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from threading import Lock
from urllib.parse import unquote, urlsplit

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
SCHEMA = """
CREATE TABLE IF NOT EXISTS chrome_sites (
    id TEXT PRIMARY KEY, origin TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL DEFAULT 0
);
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


def archive_site_id(scope):
    return sha(scope)


def archive_route_id(site, path, method):
    return sha(site + "\n" + (method or "") + "\n" + path)


def archive_route(scope, path, method):
    saved = archived_path(path)
    return {"saved_id": archive_route_id(archive_site_id(scope), saved, method), "saved_path": saved}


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
                with closing(sqlite3.connect(self.path)) as setup:
                    setup.executescript(SCHEMA)
                self._ready = True
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def observe(self, scope, row):
        path = observed_route_path(row)
        if path is None:
            return
        site = archive_site_id(scope)
        with self.database(write=True) as db:
            db.execute("INSERT OR IGNORE INTO chrome_sites(id,origin) VALUES (?,?)", (site, scope))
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

    def save_analysis(self, scope, references, routes):
        scoped = [
            row for row in references
            if row["origin"] == scope and row["path"] and row["kind"] in {"CALL", "NAVIGATION", "STRING", "DYNAMIC"}
        ]
        if not scoped:
            return
        unknown_paths = {archived_path(row["path"]) for row in routes if row["method"] is None}
        site = archive_site_id(scope)
        with self.database(write=True) as db:
            before = db.total_changes
            db.execute("INSERT OR IGNORE INTO chrome_sites(id,origin) VALUES (?,?)", (site, scope))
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
