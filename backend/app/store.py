import sqlite3
from contextlib import contextmanager

DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS endpoints(id INTEGER PRIMARY KEY,origin TEXT,method TEXT,path TEXT,
 first_seen TEXT,last_seen TEXT,UNIQUE(origin,method,path));
CREATE TABLE IF NOT EXISTS flows(gen INTEGER,source TEXT,fid INTEGER,ep INTEGER REFERENCES endpoints,
 stamp TEXT,status INTEGER,media TEXT,pending INTEGER,missing INTEGER DEFAULT 0,PRIMARY KEY(gen,source,fid));
CREATE TABLE IF NOT EXISTS parameters(ep INTEGER REFERENCES endpoints,location TEXT,name TEXT,PRIMARY KEY(ep,location,name));
CREATE TABLE IF NOT EXISTS parameter_sources(
 ep INTEGER,location TEXT,name TEXT,source TEXT NOT NULL,PRIMARY KEY(ep,location,name,source),
 FOREIGN KEY(ep,location,name) REFERENCES parameters(ep,location,name));
CREATE TABLE IF NOT EXISTS parameter_filters(
 ep INTEGER REFERENCES endpoints,location TEXT,source TEXT,PRIMARY KEY(ep,location,source));
CREATE TABLE IF NOT EXISTS refs(origin TEXT,path TEXT,asset TEXT,gen INTEGER,fid INTEGER,PRIMARY KEY(origin,path,asset,gen,fid));
CREATE TABLE IF NOT EXISTS changes(id INTEGER PRIMARY KEY,at TEXT DEFAULT CURRENT_TIMESTAMP,
 kind TEXT,subject TEXT,detail TEXT,UNIQUE(kind,subject,detail));
CREATE TABLE IF NOT EXISTS route_overrides(path TEXT,version INTEGER,label TEXT,PRIMARY KEY(path,version));
CREATE TABLE IF NOT EXISTS assets(gen INTEGER,fid INTEGER,asset TEXT,content_hash TEXT,PRIMARY KEY(gen,fid));
CREATE TABLE IF NOT EXISTS route_candidates(ep INTEGER PRIMARY KEY REFERENCES endpoints,pattern TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS current_routes AS
 SELECT e.*,coalesce((SELECT CASE WHEN substr(o.label,1,1)='/' THEN o.label END
 FROM route_overrides o WHERE o.path=e.path ORDER BY version DESC LIMIT 1),e.path) canonical
 FROM endpoints e;
CREATE VIEW IF NOT EXISTS inventory_http AS
 SELECT min(id) id,origin,method,canonical path,min(first_seen) first_seen,max(last_seen) last_seen
 FROM current_routes GROUP BY origin,method,canonical;
CREATE TABLE IF NOT EXISTS browser_sessions(id TEXT PRIMARY KEY, started TEXT NOT NULL,
 origin TEXT NOT NULL, feature TEXT, role TEXT, ended TEXT);
CREATE TABLE IF NOT EXISTS browser_events(id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES browser_sessions,
 at TEXT NOT NULL, sequence INTEGER NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, received TEXT NOT NULL,
 UNIQUE(session, sequence));
CREATE INDEX IF NOT EXISTS browser_timeline ON browser_events(session, at, sequence);
CREATE TABLE IF NOT EXISTS js_analysis_cache (
 key TEXT PRIMARY KEY, status TEXT NOT NULL, digest TEXT NOT NULL, version TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS js_analysis_flows (
 gen INTEGER, source TEXT, fid INTEGER, cache_key TEXT REFERENCES js_analysis_cache,
 status TEXT NOT NULL, map_fid INTEGER, PRIMARY KEY(gen,source,fid),
 FOREIGN KEY(gen,source,fid) REFERENCES flows(gen,source,fid));
CREATE INDEX IF NOT EXISTS flows_ep ON flows(ep);
CREATE INDEX IF NOT EXISTS flows_recent ON flows(gen,stamp DESC,fid DESC,source);
CREATE TABLE IF NOT EXISTS api_map_reviews (
 key TEXT PRIMARY KEY, state TEXT NOT NULL, evidence TEXT NOT NULL, reviewed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS api_review_notes (
 key TEXT PRIMARY KEY REFERENCES api_map_reviews(key), note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS api_schema_samples (
 gen INTEGER, origin TEXT, method TEXT, path TEXT, match TEXT, payload TEXT, captured TEXT,
 PRIMARY KEY(gen,origin,method,path,match));
CREATE TABLE IF NOT EXISTS flow_match_keys(
 gen INTEGER, source TEXT, fid INTEGER, origin TEXT NOT NULL, method TEXT NOT NULL,
 path TEXT NOT NULL, stamp_ms INTEGER NOT NULL, query_keys TEXT NOT NULL,
 PRIMARY KEY(gen,source,fid), FOREIGN KEY(gen,source,fid) REFERENCES flows(gen,source,fid));
CREATE INDEX IF NOT EXISTS flow_match_lookup ON flow_match_keys(origin,method,path,stamp_ms);
CREATE TABLE IF NOT EXISTS correlations(
 request TEXT PRIMARY KEY REFERENCES browser_events(id), session TEXT NOT NULL REFERENCES browser_sessions(id),
 payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS correlations_session ON correlations(session,request);
CREATE INDEX IF NOT EXISTS correlations_selected_flow ON correlations(
 json_extract(payload,'$.selected.gen'), json_extract(payload,'$.selected.source'), json_extract(payload,'$.selected.fid'));
CREATE TABLE IF NOT EXISTS live_correlation_state(
 session TEXT PRIMARY KEY REFERENCES browser_sessions(id), browser_revision INTEGER NOT NULL,
 capture_revision INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS correlation_reviews(
 request TEXT REFERENCES correlations(request), session TEXT NOT NULL,
 gen INTEGER, source TEXT, fid INTEGER, state TEXT NOT NULL, reviewed_at TEXT NOT NULL,
 PRIMARY KEY(request,gen,source,fid), FOREIGN KEY(gen,source,fid) REFERENCES flows(gen,source,fid));
CREATE UNIQUE INDEX IF NOT EXISTS review_unique_request ON correlation_reviews(request) WHERE state='MANUAL_VERIFIED';
CREATE UNIQUE INDEX IF NOT EXISTS review_unique_flow ON correlation_reviews(session,gen,source,fid) WHERE state='MANUAL_VERIFIED';
"""


@contextmanager
def connect(p):
    p.db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(p.db, timeout=90)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db
    finally:
        db.close()


def init(p):
    with connect(p) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(DDL)


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))


def bump(db, key):
    db.execute(
        "INSERT INTO meta VALUES(?,1) ON CONFLICT(k) DO UPDATE SET v=CAST(v AS INTEGER)+1",
        (key,),
    )


def event(db, kind, subject, detail=""):
    db.execute(
        "INSERT OR IGNORE INTO changes(kind,subject,detail) VALUES(?,?,?)",
        (kind, str(subject), str(detail)),
    )
