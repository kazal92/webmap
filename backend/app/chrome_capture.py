"""로컬 Chrome 캡처 세션의 메모리 보관 및 조회."""

import hmac
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .chrome_analysis import (
    analyze_asset, catalog, find_references, parse_asset, request_fields, resource_type,
    source_map_for,
)
from .chrome_store import ChromeStore, ReviewConflict, archive_route, archive_site_id
from .javascript import sha
from .settings import origin

CAPTURE_PREFIX = "/api/v1/chrome/capture/"
VIEW_PREFIX = "/api/v1/chrome/sessions"
SAVED_PREFIX = "/api/v1/chrome/sites"
MAX_RECORDS = 300
MAX_SESSION_BYTES = 32 * 1024 * 1024
MAX_UPLOAD = 4 * 1024 * 1024
MAX_ASSETS = 32
SESSION_TTL = 3600
PAGE_SIZE = 80
PROTECTED_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")


class Start(BaseModel):
    origin: str = Field(max_length=2048)


class Body(BaseModel):
    state: Literal["none", "available", "unavailable", "truncated", "binary", "interrupted"]
    text: str | None = Field(default=None, max_length=512 * 1024)


class Frame(BaseModel):
    url: str = Field(max_length=4096)
    function: str = Field(default="", max_length=256)
    line: int = Field(ge=1, le=10_000_000)
    column: int = Field(ge=1, le=10_000_000)


class Record(BaseModel):
    id: UUID
    url: str = Field(max_length=4096)
    document: str = Field(max_length=4096)
    method: str = Field(pattern=r"^[A-Z!#$%&'*+.^_`|~0-9-]{1,32}$")
    at: float = Field(allow_inf_nan=False)
    resource: str = Field(default="Other", max_length=40)
    media: str = Field(default="", max_length=256)
    status: int | None = Field(default=None, ge=100, le=999)
    wire_status: int | None = Field(default=None, ge=100, le=999)
    failed: bool = False
    cached: bool = False
    interrupted: bool = False
    request_headers: dict[str, str] = Field(default_factory=dict, max_length=200)
    response_headers: dict[str, str] = Field(default_factory=dict, max_length=200)
    wire_request_headers: dict[str, str] | None = Field(default=None, max_length=200)
    wire_response_headers: dict[str, str] | None = Field(default=None, max_length=200)
    request_body: Body
    response_body: Body
    initiator: list[Frame] = Field(default_factory=list, max_length=16)


class Stop(BaseModel):
    reason: Literal["user", "detached", "outside_scope", "error"] = "user"
    dropped: int = Field(default=0, ge=0, le=1_000_000)


class StringQuery(BaseModel):
    query: str = Field(default="", max_length=2048)
    kind: Literal["", "URL", "TEXT"] = ""
    asset: UUID | None = None
    offset: int = Field(default=0, ge=0)
    selected: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Review(BaseModel):
    state: Literal["UNREVIEWED", "NEEDS_REVIEW", "REVIEWED"]
    note: str = Field(max_length=2000)
    version: int = Field(ge=0, le=2**53 - 2)


@dataclass
class Capture:
    id: UUID
    scope: str
    owner: str
    touched: float = field(default_factory=monotonic)
    state: str = "active"
    revision: int = 0
    omitted: int = 0
    size: int = 0
    lock: Lock = field(default_factory=Lock)
    analysis_lock: Lock = field(default_factory=Lock)
    archive_lock: Lock = field(default_factory=Lock)
    records: dict = field(default_factory=dict)
    parsed: dict = field(default_factory=dict)
    resolved: dict = field(default_factory=dict)
    analysis: tuple = (-1, None)
    archive_revision: int = -1
    archive_error: bool = False

    def summary(self):
        return {
            "id": str(self.id), "origin": self.scope, "state": self.state,
            "revision": self.revision, "record_count": len(self.records), "omitted": self.omitted,
            "site": archive_site_id(self.scope), "archive_error": self.archive_error,
        }

    def snapshot(self):
        with self.analysis_lock:
            with self.lock:
                revision = self.revision
                if self.analysis[0] == revision:
                    return self.analysis[1]
                rows = list(self.records.values())

            maps = {}
            scripts = {}
            for row in rows:
                url = row.url
                body = row.response_body
                if resource_type(row) == "map" and body.state == "available":
                    maps.setdefault(url, {})[body.text] = row
                elif resource_type(row) == "script":
                    key = (url, body.state, body.text)
                    _, documents = scripts.setdefault(key, (row, set()))
                    documents.add(urlsplit(row.document)._replace(query="", fragment="").geturl())

            assets, references, sensitive, strings = [], [], [], {}
            current_cache = {}
            current_resolved = {}
            for row, documents in scripts.values():
                body = row.response_body
                asset = {"id": str(row.id), "url": row.url, "status": body.state}
                if body.state == "available" and body.text is not None:
                    source_map, map_state = source_map_for(row, maps)
                    map_version = sha(str(source_map)) if source_map else None
                    key = (sha(body.text), map_version)
                    if key not in current_cache and len(current_cache) >= MAX_ASSETS:
                        asset["status"] = "ANALYSIS_LIMIT"
                    else:
                        if key not in current_cache:
                            current_cache[key] = self.parsed[key] if key in self.parsed else parse_asset(body.text, source_map)
                        context = (row.id, key, frozenset(documents))
                        if context not in self.resolved:
                            result = analyze_asset(row, documents, current_cache[key])
                        else:
                            result = self.resolved[context]
                        current_resolved[context] = result
                        asset.update(status=result["status"], map_status=map_state,
                                     limited=result.get("limited", False))
                        references.extend(result.get("references", []))
                        sensitive.extend(result.get("sensitive", []))
                        for item in result.get("strings", []):
                            value = item["value"]
                            group = strings.get(value)
                            if group is None:
                                group = strings[value] = {
                                    "id": sha(value), "value": value, "kind": item["kind"],
                                    "dynamic": item["dynamic"], "positions": [],
                                }
                            group["positions"].append(item["position"])
                assets.append(asset)
            self.parsed = current_cache
            self.resolved = current_resolved
            routes = catalog(rows, references, self.scope)
            routes_by_id = {}
            for entry in routes:
                entry["id"] = sha((entry["method"] or "") + "\n" + entry["path"])
                entry.update(archive_route(self.scope, entry["path"], entry["method"]))
                routes_by_id[entry["id"]] = entry
            snapshot = {
                "assets": assets, "references": references, "sensitive": sensitive,
                "strings": sorted(strings.values(), key=lambda item: item["value"].casefold()),
                "routes": routes_by_id, "revision": revision,
            }
            self.analysis = revision, snapshot
            return snapshot


async def payload(request, model, limit):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(413, "캡처 데이터 한도를 초과했습니다.")
    try:
        return model.model_validate_json(body), len(body)
    except ValidationError:
        raise HTTPException(422, "Chrome 캡처 형식이 올바르지 않습니다.") from None


def router(token, config):
    api = APIRouter()
    store = ChromeStore(Path(config).resolve().with_name("chrome-map.sqlite3"))
    sessions = {}
    sessions_lock = Lock()
    assets_dir = Path(__file__).parent

    def analyzed(session):
        snapshot = session.snapshot()
        with session.archive_lock:
            revision = snapshot["revision"]
            if revision > session.archive_revision:
                try:
                    store.save_analysis(session.scope, snapshot["references"], snapshot["routes"].values())
                except (OSError, sqlite3.Error):
                    session.archive_error = True
                else:
                    session.archive_error = False
                    session.archive_revision = revision
        return snapshot

    def store_call(action, *args):
        try:
            return action(*args)
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "Chrome 지도 저장소를 열 수 없습니다.") from None

    def accept(session, row, size):
        with session.lock:
            if row.id in session.records:
                return {"accepted": True}
            if session.state != "active":
                raise HTTPException(409, "종료된 Chrome 캡처입니다.")
            if len(session.records) >= MAX_RECORDS or session.size + size > MAX_SESSION_BYTES:
                session.omitted += 1
                session.touched = monotonic()
                return {"accepted": False}
            store_call(store.observe, session.scope, row)
            session.records[row.id] = row
            session.size += size
            session.revision += 1
            session.touched = monotonic()
        return {"accepted": True}

    def close_capture(session, item):
        with session.lock:
            if session.state == "active":
                session.state = item.reason
                session.omitted += item.dropped
                session.touched = monotonic()
            return session.summary()

    def extension(request: Request):
        sender = request.headers.get("origin", "")
        supplied = request.headers.get("x-webmap-browser-key")
        if (not PROTECTED_ORIGIN.fullmatch(sender) or supplied is None
                or not hmac.compare_digest(supplied.encode(), token.encode())):
            raise HTTPException(403, "Chrome 확장 출처 또는 등록 키를 확인하세요.")
        return sender

    def prune():
        stale = [key for key, session in sessions.items() if monotonic() - session.touched > SESSION_TTL]
        for key in stale:
            del sessions[key]

    def existing(sid, owner=None):
        with sessions_lock:
            prune()
            session = sessions.get(sid)
        if session is None or (owner is not None and session.owner != owner):
            raise HTTPException(404, "Chrome 캡처 세션이 없거나 만료됐습니다.")
        return session

    def record_for(session, rid):
        with session.lock:
            row = session.records.get(rid)
        if row is None:
            raise HTTPException(404, "이 세션에 요청 기록이 없습니다.")
        return row

    @api.get("/chrome-map")
    def page():
        return FileResponse(assets_dir / "chrome-map.html", headers={
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        })

    @api.get("/chrome-map.js")
    def script():
        return FileResponse(assets_dir / "chrome-map.js", media_type="text/javascript")

    @api.get("/chrome-map.css")
    def styles():
        return FileResponse(assets_dir / "chrome-map.css", media_type="text/css")

    @api.post(CAPTURE_PREFIX + "start")
    async def start(request: Request, owner: str = Depends(extension)):
        item, _ = await payload(request, Start, 4096)
        try:
            parsed = urlsplit(item.origin)
            scope = origin(item.origin)
            if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
                raise ValueError
            if parsed.hostname in {"127.0.0.1", "localhost", "::1"} and (
                parsed.port or (80 if parsed.scheme == "http" else 443)
            ) == request.url.port:
                raise ValueError
        except ValueError:
            raise HTTPException(422, "수집할 HTTP 사이트의 출처를 확인하세요.") from None
        session = Capture(uuid4(), scope, owner)
        with sessions_lock:
            prune()
            if len(sessions) >= 4:
                stopped = [s for s in sessions.values() if s.state != "active"]
                if not stopped:
                    raise HTTPException(409, "진행 중인 Chrome 세션을 종료하세요.")
                del sessions[min(stopped, key=lambda s: s.touched).id]
            sessions[session.id] = session
        return session.summary()

    @api.post(CAPTURE_PREFIX + "{sid}/record")
    async def receive(sid: UUID, request: Request, owner: str = Depends(extension)):
        session = existing(sid, owner)
        row, size = await payload(request, Record, MAX_UPLOAD)
        try:
            in_scope = origin(row.url) == origin(row.document) == session.scope
        except ValueError:
            in_scope = False
        if not in_scope:
            raise HTTPException(403, "수집 범위 밖 요청입니다.")
        # 실행 위치는 동일 출처 스크립트만 보관한다.
        frames = []
        for frame in row.initiator:
            try:
                if origin(frame.url) == session.scope:
                    frames.append(frame)
            except ValueError:
                continue
        row.initiator = frames
        return await run_in_threadpool(accept, session, row, size)

    @api.post(CAPTURE_PREFIX + "{sid}/stop")
    async def stop(sid: UUID, request: Request, background: BackgroundTasks, owner: str = Depends(extension)):
        session = existing(sid, owner)
        item, _ = await payload(request, Stop, 4096)
        summary = await run_in_threadpool(close_capture, session, item)
        background.add_task(analyzed, session)
        return summary

    @api.get(VIEW_PREFIX)
    def listing():
        with sessions_lock:
            prune()
            current = list(sessions.values())
        summaries = []
        for session in reversed(current):
            with session.lock:
                summaries.append(session.summary())
        return summaries

    @api.get(VIEW_PREFIX + "/{sid}/map")
    def map_view(sid: UUID):
        session = existing(sid)
        analysis = analyzed(session)
        return {
            "routes": list(analysis["routes"].values()), "assets": analysis["assets"],
            "sensitive": analysis["sensitive"],
            "unresolved": [entry for entry in analysis["references"] if entry["kind"] == "DYNAMIC"],
        }

    @api.get(VIEW_PREFIX + "/{sid}/records/{rid}")
    def detail(sid: UUID, rid: UUID):
        row = record_for(existing(sid), rid)
        return row.model_dump(mode="json") | {"fields": request_fields(row)}

    @api.get(VIEW_PREFIX + "/{sid}/records/{rid}/references")
    def request_refs(sid: UUID, rid: UUID):
        session = existing(sid)
        row = record_for(session, rid)
        return find_references(row, analyzed(session)["references"])

    @api.get(VIEW_PREFIX + "/{sid}/routes/{route_id}/references")
    def route_refs(sid: UUID, route_id: str):
        session = existing(sid)
        analysis = analyzed(session)
        route = analysis["routes"].get(route_id)
        if route is None:
            raise HTTPException(404)
        return [entry for entry in analysis["references"]
                if entry["origin"] == session.scope and entry["path"] == route["path"]
                and (entry["method"] is None or entry["method"] == route["method"])]

    @api.post(VIEW_PREFIX + "/{sid}/strings")
    def string_list(sid: UUID, search: StringQuery):
        groups = analyzed(existing(sid))["strings"]
        found = []
        total = 0
        for group in groups:
            if search.selected and search.selected != group["id"]:
                continue
            if search.kind and search.kind != group["kind"]:
                continue
            if search.query.casefold() not in group["value"].casefold():
                continue
            positions = group["positions"]
            if search.asset:
                positions = [p for p in positions if p["asset"] == str(search.asset)]
            if not positions:
                continue
            if search.selected:
                return {"total": len(positions), "items": [
                    {**group, "positions": positions[search.offset:search.offset + PAGE_SIZE]}
                ]}
            if search.offset <= total < search.offset + PAGE_SIZE:
                found.append({**group, "positions": positions[:1], "count": len(positions)})
            total += 1
        return {"total": total, "items": found}

    @api.get(SAVED_PREFIX)
    def saved_sites():
        return store_call(store.sites)

    @api.get(SAVED_PREFIX + "/{site}/map")
    def saved_map(site: str):
        routes = store_call(store.routes, site)
        if routes is None:
            raise HTTPException(404)
        return {"routes": routes, "assets": [], "sensitive": [], "unresolved": []}

    @api.get(SAVED_PREFIX + "/{site}/routes/{route}")
    def saved_detail(site: str, route: str):
        detail = store_call(store.detail, site, route)
        if detail is None:
            raise HTTPException(404)
        return detail

    @api.patch(SAVED_PREFIX + "/{site}/routes/{route}")
    def save_review(site: str, route: str, review: Review):
        try:
            result = store_call(store.review, site, route, review.state, review.note, review.version)
        except ReviewConflict:
            raise HTTPException(409, "다른 화면에서 메모가 갱신됐습니다. 초안을 복사한 뒤 경로를 다시 여세요.") from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        if result is None:
            raise HTTPException(404)
        return result

    return api
