"""수집된 로컬 기록에 한해 지도 근거를 갱신한다."""

import sqlite3

from fastapi import HTTPException

from .correlation import recompute
from .javascript import VERSION, analyze, asset_query
from .store import bump, connect, put


def run_pending(engine):
    p = engine.p
    with connect(p) as db:
        revision = db.execute(
            "SELECT v FROM meta WHERE k='capture_revision'"
        ).fetchone()
        capture = int(revision[0]) if revision else 0
        sessions = db.execute(
            """WITH recent AS (
                SELECT id,ended FROM browser_sessions ORDER BY ended IS NOT NULL,started DESC LIMIT 12
            ), versions AS (
                SELECT recent.id, max(e.rowid) AS browser_revision
                FROM recent JOIN browser_events e ON e.session=recent.id
                GROUP BY recent.id
            )
            SELECT v.* FROM versions v LEFT JOIN live_correlation_state s ON s.session=v.id
            WHERE s.browser_revision IS NOT v.browser_revision OR s.capture_revision IS NOT ?
            ORDER BY v.browser_revision DESC LIMIT 2""",
            (capture,),
        ).fetchall()
        assets = db.execute(
            "SELECT source,fid FROM ("
            + asset_query()
            + ") WHERE status IS NULL OR (status IN ('OK','PARSE_ERROR') AND version<>?) ORDER BY stamp DESC,fid DESC LIMIT 1",
            (p.generation, VERSION),
        ).fetchall()
    for session in sessions:
        status = "OK"
        try:
            recompute(p, session["id"])
        except HTTPException as error:
            if error.status_code != 413:
                raise
            status = "LIMIT"
        with connect(p) as db:
            db.execute(
                """INSERT INTO live_correlation_state VALUES(?,?,?,?)
                ON CONFLICT(session) DO UPDATE SET browser_revision=excluded.browser_revision,
                  capture_revision=excluded.capture_revision,status=excluded.status""",
                (session["id"], session["browser_revision"], capture, status),
            )
    for asset in assets:
        try:
            analyze(p, asset["source"], asset["fid"], engine.gori)
        except HTTPException as error:
            if error.status_code == 404:
                continue
            if error.status_code != 409:
                raise
            with connect(p) as db:
                db.execute(
                    "INSERT OR IGNORE INTO js_analysis_flows VALUES(?,?,?,?,?,?)",
                    (
                        p.generation,
                        asset["source"],
                        asset["fid"],
                        None,
                        "SOURCE_CHANGED",
                        None,
                    ),
                )
                bump(db, "map_revision")


def maintenance_tick(engine):
    try:
        run_pending(engine)
    except (sqlite3.Error, OSError, RuntimeError, HTTPException):
        with connect(engine.p) as db:
            put(
                db,
                "analysis_worker_error",
                "연결 또는 JS 근거를 갱신하지 못했습니다. 다시 시도합니다.",
            )
    else:
        with connect(engine.p) as db:
            db.execute("DELETE FROM meta WHERE k='analysis_worker_error'")
