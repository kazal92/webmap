"""P2 브라우저 세션과 재전송 가능한 이벤트 수신."""

import hmac
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from .store import connect

Origin = Annotated[str, StringConstraints(max_length=300)]
Label = Annotated[str, StringConstraints(max_length=80)]
Kind = Literal[
    "SESSION_START",
    "SESSION_END",
    "PAGE_VIEW",
    "CLICK",
    "SPA_NAVIGATION",
    "VIEW_CHANGE",
    "NETWORK_REQUEST",
    "NETWORK_RESPONSE",
    "JS_RESOURCE",
]


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    sequence: int = Field(ge=1, strict=True)
    kind: Kind
    at: AwareDatetime
    origin: Origin
    path: Annotated[str, StringConstraints(max_length=2048)] = "/"
    tab: int | None = Field(default=None, ge=0)
    frame: int | None = Field(default=None, ge=0)
    document: UUID | None = None
    label: Label | None = None
    suppressed: bool = False
    control: Literal["button", "link", "tab", "dialog", "tabpanel"] | None = None
    feature: Label | None = None
    role: Literal["guest", "member", "admin"] | None = None
    request_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,40}$")] | None = (
        None
    )
    redirect_step: int = Field(default=0, ge=0)
    method: (
        Literal[
            "GET",
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
            "HEAD",
            "OPTIONS",
            "CONNECT",
            "TRACE",
        ]
        | None
    ) = None
    resource: (
        Literal[
            "main_frame",
            "sub_frame",
            "script",
            "xmlhttprequest",
            "other",
            "stylesheet",
            "image",
            "font",
            "media",
            "ping",
            "websocket",
            "webtransport",
            "csp_report",
        ]
        | None
    ) = None
    query_keys: list[Label] = Field(default_factory=list, max_length=50)
    status: int | None = Field(default=None, ge=100, le=599)
    result: Literal["complete", "redirect", "error", "cache"] | None = None


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: Annotated[str, StringConstraints(max_length=64)]
    session: UUID
    events: list[Event] = Field(min_length=1, max_length=50)


def timeline_paths(db, project, paths, requests):
    if not paths or not requests:
        return {}
    options = {}
    confirmed = set()
    for row in db.execute(
        """SELECT c.request, json_type(c.payload,'$.selected')='object' AS confirmed,
            ep.origin,ep.path
        FROM correlations c
        JOIN json_each(CASE
            WHEN json_type(c.payload,'$.selected')='object'
                THEN json_array(json_extract(c.payload,'$.selected'))
            WHEN json_extract(c.payload,'$.state')='AMBIGUOUS'
                AND json_extract(c.payload,'$.truncated')=0
                THEN json_extract(c.payload,'$.candidates')
            ELSE '[]' END) AS link
        LEFT JOIN flows f ON f.fid=json_extract(link.value,'$.fid')
            AND f.source=json_extract(link.value,'$.source')
            AND f.gen=json_extract(link.value,'$.gen') AND f.gen=? AND f.missing=0
        LEFT JOIN endpoints ep ON ep.id=f.ep
            AND ep.origin=json_extract(c.payload,'$.origin')
            AND ep.method=json_extract(c.payload,'$.method')
        WHERE c.request IN (SELECT value FROM json_each(?))
            AND json_extract(link.value,'$.review') IS NOT 'REJECTED'""",
        (project.generation, json.dumps(sorted(requests))),
    ):
        options.setdefault(row["request"], set()).add(
            paths.get((row["origin"], row["path"]))
        )
        if row["confirmed"]:
            confirmed.add(row["request"])
    return {
        request_id: (next(iter(aliases)), request_id in confirmed)
        for request_id, aliases in options.items()
        if len(aliases) == 1 and None not in aliases
    }


def router(project, projects, display, token):
    api = APIRouter()

    def extension(request: Request):
        supplied = request.headers.get("x-webmap-browser-key")
        sender = request.headers.get("origin")
        if (
            supplied is None
            or not hmac.compare_digest(token.encode(), supplied.encode())
            or (
                sender is not None
                and not re.fullmatch(r"chrome-extension://[a-p]{32}", sender)
            )
        ):
            raise HTTPException(403, "브라우저 등록 키 또는 출처 오류")

    @api.get("/api/v1/browser/config", dependencies=[Depends(extension)])
    def browser_config():
        return [
            {
                "id": p.id,
                "origins": sorted(p.origins),
                "words": sorted(p.words),
                "unmasked_paths": sorted(p.unmasked_paths),
                "labels": p.browser_labels,
            }
            for p in projects.copy().values()
        ]

    @api.post("/api/v1/ingest/browser/events", dependencies=[Depends(extension)])
    async def ingest(request: Request):
        buffer = bytearray()
        async for chunk in request.stream():
            buffer.extend(chunk)
            if len(buffer) > 131072:
                raise HTTPException(413)
        try:
            batch = Batch.model_validate_json(buffer)
        except ValidationError:
            raise HTTPException(422, "브라우저 이벤트 형식 오류") from None
        item = projects.get(batch.project)
        if item is None:
            raise HTTPException(404, {"code": "browser_project_not_open", "project": batch.project})
        return await _persist(item, batch)

    @api.get("/api/v1/projects/{pid}/browser/sessions")
    def sessions(pid: str, offset: int = Query(0, ge=0)):
        with connect(project(pid)) as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM browser_sessions ORDER BY started DESC,id LIMIT 50 OFFSET ?",
                    (offset,),
                )
            ]

    @api.get("/api/v1/projects/{pid}/browser/sessions/{sid}/events")
    def timeline(pid: str, sid: UUID, offset: int = Query(0, ge=0)):
        p = project(pid)
        paths = display(pid)
        with connect(p) as db:
            if not db.execute(
                "SELECT 1 FROM browser_sessions WHERE id=?", (str(sid),)
            ).fetchone():
                raise HTTPException(404)
            rows = db.execute(
                """WITH page AS (
                    SELECT * FROM browser_events WHERE session=?
                    ORDER BY at,sequence LIMIT 200 OFFSET ?
                ) SELECT e.payload,e.received,e.kind='NETWORK_REQUEST' AND NOT EXISTS (
                    SELECT 1 FROM browser_events r
                    WHERE r.session=e.session AND r.kind='NETWORK_RESPONSE'
                    AND r.sequence>e.sequence
                    AND json_extract(r.payload,'$.request_id')=json_extract(e.payload,'$.request_id')
                    AND json_extract(r.payload,'$.redirect_step')=json_extract(e.payload,'$.redirect_step')
                    ) AS response_missing, CASE
                        WHEN e.kind='NETWORK_REQUEST' THEN e.id
                        WHEN e.kind IN ('NETWORK_RESPONSE','JS_RESOURCE') THEN (
                            SELECT r.id FROM browser_events r
                            WHERE r.session=e.session AND r.kind='NETWORK_REQUEST' AND r.sequence<e.sequence
                            AND json_extract(r.payload,'$.request_id')=json_extract(e.payload,'$.request_id')
                            AND json_extract(r.payload,'$.redirect_step')=json_extract(e.payload,'$.redirect_step')
                            AND json_extract(r.payload,'$.tab') IS json_extract(e.payload,'$.tab')
                            AND json_extract(r.payload,'$.frame') IS json_extract(e.payload,'$.frame')
                            AND json_extract(r.payload,'$.origin')=json_extract(e.payload,'$.origin')
                            AND json_extract(r.payload,'$.method')=json_extract(e.payload,'$.method')
                            AND json_extract(r.payload,'$.path')=json_extract(e.payload,'$.path')
                            ORDER BY r.sequence DESC LIMIT 1
                        ) END AS request
                    FROM page e ORDER BY e.at,e.sequence""",
                (str(sid), offset),
            ).fetchall()
            aliases = timeline_paths(db, p, paths, {r["request"] for r in rows} - {None})
            events = []
            for r in rows:
                item = dict(
                    json.loads(r["payload"]),
                    received=r["received"],
                    response_missing=bool(r["response_missing"]),
                )
                if "{masked}" in item["path"] and p.show_raw_paths:
                    item["path_status"] = "unavailable"
                    if (
                        (match := aliases.get(r["request"]))
                        and p.browser_path(match[0]) == item["path"]
                    ):
                        path, confirmed = match
                        if confirmed:
                            item.update(path=path, path_status="confirmed")
                        else:
                            item.update(path_candidate=path, path_status="candidate")
                events.append(item)
            return events

    @api.get("/browser")
    def browser_page():
        return HTMLResponse(
            Path(__file__).with_name("browser.html").read_text(encoding="utf-8")
        )

    @api.get("/browser-ui.js")
    def browser_script():
        return FileResponse(
            Path(__file__).with_name("browser-ui.js"), media_type="text/javascript"
        )

    return api


async def _persist(project, batch):
    from starlette.concurrency import run_in_threadpool

    return await run_in_threadpool(save_batch, project, batch)


def save_batch(project, batch):
    sid = str(batch.session)
    ack = []
    received = datetime.now(UTC).isoformat(timespec="milliseconds")
    with connect(project) as db:
        db.execute("BEGIN IMMEDIATE")
        session = db.execute(
            "SELECT * FROM browser_sessions WHERE id=?", (sid,)
        ).fetchone()
        current = db.execute(
            "SELECT coalesce(max(sequence),0) FROM browser_events WHERE session=?",
            (sid,),
        ).fetchone()[0]
        for event in batch.events:
            sanitized = event.model_dump(mode="json")
            at = event.at.astimezone(UTC).isoformat(timespec="milliseconds")
            sanitized.update(at=at, query_keys=sorted(set(event.query_keys)))
            payload = json.dumps(sanitized, ensure_ascii=False, sort_keys=True)
            eid = str(event.event_id)
            previous = db.execute(
                "SELECT session,payload FROM browser_events WHERE id=?", (eid,)
            ).fetchone()
            if previous:
                if tuple(previous) != (sid, payload):
                    raise HTTPException(409, "이벤트 ID 충돌")
                ack.append(eid)
                continue
            if (
                event.origin not in project.origins
                or not event.path.startswith("/")
                or (
                    event.path not in project.unmasked_paths
                    and any(
                        s
                        and s != "{masked}"
                        and (s not in project.words or any(c in s for c in "?#%\\"))
                        for s in event.path.split("/")
                    )
                )
                or not set(event.query_keys) <= project.words
                or any(
                    x is not None and x not in project.browser_labels
                    for x in (event.label, event.feature)
                )
            ):
                raise HTTPException(422, "수집 범위 또는 정제 정책 위반")
            if event.sequence != current + 1:
                raise HTTPException(409, "이벤트 순번 불일치")
            if event.kind == "SESSION_START" and session is None:
                db.execute(
                    "INSERT INTO browser_sessions VALUES(?,?,?,?,?,NULL)",
                    (sid, at, event.origin, event.feature, event.role),
                )
                session = db.execute(
                    "SELECT * FROM browser_sessions WHERE id=?", (sid,)
                ).fetchone()
            elif (
                session is None
                or session["ended"]
                or session["origin"] != event.origin
                or event.kind == "SESSION_START"
            ):
                raise HTTPException(409, "탐색 세션 상태 또는 Origin 불일치")
            if event.kind == "SESSION_END":
                db.execute("UPDATE browser_sessions SET ended=? WHERE id=?", (at, sid))
                session = db.execute(
                    "SELECT * FROM browser_sessions WHERE id=?", (sid,)
                ).fetchone()
            db.execute(
                "INSERT INTO browser_events VALUES(?,?,?,?,?,?,?)",
                (eid, sid, at, event.sequence, event.kind, payload, received),
            )
            ack.append(eid)
            current += 1
    return {"ack": ack}
