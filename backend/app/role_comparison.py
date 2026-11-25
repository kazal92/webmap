"""사용자가 표시한 세션의 HTTP 관찰을 비교한다."""

import json
from collections import Counter

from fastapi import HTTPException

from .correlation import request_key
from .path_display import shown
from .store import connect

IGNORED_RESOURCES = {"script", "stylesheet", "image", "font", "media"}
EVENT_LIMIT = 20000


def session_observations(db, p, sid):
    session = db.execute(
        "SELECT id,role,origin,feature,started,ended FROM browser_sessions WHERE id=?",
        (sid,),
    ).fetchone()
    if not session:
        raise HTTPException(404, "탐색 세션을 찾을 수 없습니다.")
    if not session["role"]:
        raise HTTPException(422, "역할을 지정한 탐색 세션을 선택하세요.")
    rows = db.execute(
        """SELECT e.payload, ep.path AS linked_path
           FROM browser_events e LEFT JOIN correlations c ON c.request=e.id
           LEFT JOIN flows f ON f.fid=json_extract(c.payload,'$.selected.fid')
             AND f.source=json_extract(c.payload,'$.selected.source')
             AND f.gen=json_extract(c.payload,'$.selected.gen') AND f.gen=? AND f.missing=0
           LEFT JOIN endpoints ep ON ep.id=f.ep
           WHERE e.session=? AND e.kind IN ('NETWORK_REQUEST','NETWORK_RESPONSE')
           ORDER BY e.sequence LIMIT ?""",
        (p.generation, sid, EVENT_LIMIT + 1),
    ).fetchall()
    truncated = len(rows) > EVENT_LIMIT
    items = [
        (json.loads(row["payload"]), row["linked_path"]) for row in rows[:EVENT_LIMIT]
    ]
    responses = {
        request_key(e): e["status"]
        for e, _ in items
        if e["kind"] == "NETWORK_RESPONSE" and e["request_id"]
    }
    api = {}
    unresolved = 0
    for event, linked in items:
        if event["kind"] != "NETWORK_REQUEST" or event["resource"] in IGNORED_RESOURCES:
            continue
        path = linked or event["path"]
        if not event["method"] or "{masked}" in path:
            unresolved += 1
            continue
        key = event["origin"], event["method"], path
        counts = api.setdefault(key, Counter())
        status = responses.get(request_key(event)) if event["request_id"] else None
        counts[str(status) if status is not None else "unknown"] += 1
    return dict(session, truncated=truncated, unresolved=unresolved), api


def compare_roles(p, left, right, offset, paths, limit=100):
    if left == right:
        raise HTTPException(422, "두 개의 다른 세션을 선택하세요.")
    with connect(p) as db:
        db.execute("BEGIN")
        lhs, left_api = session_observations(db, p, left)
        rhs, right_api = session_observations(db, p, right)
    if lhs["origin"] != rhs["origin"]:
        raise HTTPException(422, "같은 Origin에서 탐색한 세션을 선택하세요.")
    keys = sorted(left_api.keys() | right_api.keys())
    return {
        "left": lhs,
        "right": rhs,
        "observations": [
            {
                "origin": org,
                "method": method,
                "path": shown(paths, org, path),
                "left": dict(left_api.get((org, method, path), {})),
                "right": dict(right_api.get((org, method, path), {})),
            }
            for org, method, path in keys[offset : offset + limit]
        ],
        "total": len(keys),
        "more": offset + limit < len(keys),
    }
