"""저장된 브라우저·Gori 관찰을 카드 지도에 필요한 형태로 읽는다."""

import json

from fastapi import HTTPException

from .correlation import request_key
from .path_display import shown
from .store import connect
from .url_filter import bind_target

SESSION_LIMIT = 20000
STATIC_RESOURCES = {"script", "stylesheet", "image", "font", "media"}


def response_key(event):
    if not event.get("request_id"):
        return None
    return (*request_key(event), event["origin"], event.get("method"), event["path"])


def session_cards(project, sid, paths, target=None):
    with connect(project) as db:
        db.execute("BEGIN")
        bind_target(db, project, paths, target)
        session = db.execute(
            "SELECT feature FROM browser_sessions WHERE id=?", (sid,)
        ).fetchone()
        if not session:
            raise HTTPException(404)
        rows = db.execute(
            """SELECT e.payload,c.payload correlation,f.gen,f.source,f.fid,f.stamp,f.status,
                   f.missing,f.pending,ep.path original_path,ep.canonical,i.id endpoint_id
            FROM browser_events e LEFT JOIN correlations c ON c.request=e.id AND c.session=e.session
            LEFT JOIN flows f ON f.fid=json_extract(c.payload,'$.selected.fid')
                AND f.source=json_extract(c.payload,'$.selected.source')
                AND f.gen=json_extract(c.payload,'$.selected.gen')
            LEFT JOIN current_routes ep ON ep.id=f.ep
            LEFT JOIN inventory_http i ON (i.origin,i.method,i.path)=(ep.origin,ep.method,ep.canonical)
            WHERE e.session=? AND (e.kind<>'NETWORK_REQUEST' OR webmap_target(
                json_extract(e.payload,'$.origin'),
                CASE WHEN f.gen=? AND f.missing=0 THEN ep.path ELSE json_extract(e.payload,'$.path') END))
            ORDER BY e.at,e.sequence LIMIT ?""",
            (sid, project.generation, SESSION_LIMIT + 1),
        ).fetchall()

    groups, pages, actions, pending, moves = {}, {}, {}, {}, []

    def screen(event, path=None):
        origin = event["origin"]
        identity = event["event_id"] if path and "{masked" in path else path
        key = json.dumps([origin, identity])
        if key not in groups:
            visible = shown(paths, origin, path) if path else None
            groups[key] = {
                "id": key,
                "label": (event.get("label") or session["feature"] or visible)
                if path
                else "화면 미확인",
                "path": visible,
                "origin": origin,
                "actions": [],
            }
        return groups[key]

    for row in rows[:SESSION_LIMIT]:
        e = json.loads(row["payload"])
        kind = e["kind"]
        frame = (e["origin"], e.get("tab"), e.get("frame"))
        previous = pages.get(frame)
        if kind in {"PAGE_VIEW", "SPA_NAVIGATION"}:
            group = screen(e, e["path"])
            if (
                previous
                and previous[0]["id"] != group["id"]
                and e.get("tab") is not None
                and e.get("frame") == 0
            ):
                moves.append(
                    {
                        "from": previous[0]["id"],
                        "to": group["id"],
                        "from_event": previous[2],
                        "id": e["event_id"],
                        "at": e["at"],
                    }
                )
            pages[frame] = (group, e.get("document"), e["event_id"])
            continue
        if kind not in {"CLICK", "VIEW_CHANGE", "NETWORK_REQUEST", "NETWORK_RESPONSE"}:
            continue
        if kind == "NETWORK_RESPONSE":
            if request := pending.pop(response_key(e), None):
                request["response"] = {
                    key: e.get(key) for key in ("event_id", "at", "status", "result")
                }
            continue
        if kind == "NETWORK_REQUEST" and e.get("resource") in STATIC_RESOURCES:
            continue
        group = (
            previous[0]
            if previous
            and (not previous[1] or not e.get("document") or previous[1] == e["document"])
            else screen(e)
        )
        if kind in {"CLICK", "VIEW_CHANGE"}:
            action = {
                "id": e["event_id"],
                "label": e.get("label") or ("클릭" if kind == "CLICK" else "화면 상태 변경"),
                "kind": kind,
                "at": e["at"],
                "requests": [],
            }
            group["actions"].append(action)
            actions[action["id"]] = (group, action)
            continue

        match = json.loads(row["correlation"]) if row["correlation"] else {}
        temporal = match.get("temporal") or {}
        linked = actions.get(temporal.get("event_id"))
        if linked and linked[0] is group and linked[1]["kind"] == "CLICK":
            action = linked[1]
        else:
            key = "page:" + group["id"]
            if key not in actions:
                action = {
                    "id": key,
                    "label": "화면에서 관찰한 요청",
                    "kind": "OBSERVED",
                    "requests": [],
                }
                group["actions"].append(action)
                actions[key] = (group, action)
            action = actions[key][1]

        stale = bool(row["fid"] is not None and (row["missing"] or row["gen"] != project.generation))
        endpoint_id = row["endpoint_id"] if not stale else None
        origin = e["origin"]
        path = shown(paths, origin, row["canonical"] if endpoint_id else e["path"])
        capture = None
        if row["fid"] is not None:
            capture = {
                "id": row["fid"],
                "gen": row["gen"],
                "source": row["source"],
                "at": row["stamp"],
                "status": row["status"],
                "pending": bool(row["pending"]),
                "stale": stale,
                "path": shown(paths, origin, row["original_path"]),
            }
        request = {
            "id": e["event_id"],
            "at": e["at"],
            "origin": origin,
            "method": e.get("method"),
            "path": path,
            "endpoint_id": endpoint_id,
            "state": "STALE" if stale else match.get("state", "UNPROCESSED"),
            "response": None,
            "flow": capture,
        }
        action["requests"].append(request)
        if key := response_key(e):
            pending[key] = request

    if target:
        for group in groups.values():
            group["actions"] = [action for action in group["actions"] if action["requests"]]
        groups = {gid: group for gid, group in groups.items() if group["actions"]}
        ids = {group["id"] for group in groups.values()}
        moves = [move for move in moves if move["from"] in ids and move["to"] in ids]
    return {"groups": list(groups.values()), "moves": moves, "truncated": len(rows) > SESSION_LIMIT}
