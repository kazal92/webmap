"""로컬 Chrome 캡처 세션의 메모리 보관 및 조회."""

import hmac
import json
import os
import re
import sqlite3
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from threading import Lock
from time import monotonic
from types import SimpleNamespace
from typing import Literal
from urllib.parse import urldefrag, urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import betterleaks
from .chrome_analysis import (
    analyze_asset, analyze_html_document, catalog, find_references, is_html_document, linked_references,
    observed_route_path, parse_asset, record_summary, request_fields, resource_type, script_key, source_map_for,
)
from .chrome_projects import DATABASE_NAME, PROJECTS_DIR, ChromeProjects
from .chrome_store import DEFAULT_PROJECT, ReviewConflict, archive_route, archive_site_id, location_file
from .betterleaks import discover as discover_secret_scanner
from .http_privacy import ENTITIES, RULE_VERSION, SECTIONS, analyze_record, analyze_secrets, fingerprint_findings
from .js_parser import parser, sha
from .launcher_config import options_path, save_browser_token
from .settings import in_capture_scope, loopback, origin

CAPTURE_PREFIX = "/api/v1/chrome/capture/"
VIEW_PREFIX = "/api/v1/chrome/sessions"
SAVED_PREFIX = "/api/v1/chrome/sites"
PROJECTS = "/api/v1/chrome/projects"
SETTINGS = "/api/v1/chrome/settings"
MAX_RECORDS = 1500
MAX_SESSION_BYTES = 128 * 1024 * 1024
MAX_UPLOAD = 8 * 1024 * 1024
SESSION_TTL = 3600
PAGE_SIZE = 80
PRIVACY_BATCH = 12
PROTECTED_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")


class Start(BaseModel):
    origin: str = Field(max_length=2048)
    project: str = Field(default=DEFAULT_PROJECT, max_length=32)
    resume: bool | Literal["auto"] = False
    resume_session: UUID | None = None
    scope_mode: Literal["origin", "subdomains"] = "origin"


class ProjectInput(BaseModel):
    name: str = Field(max_length=80)


class BrowserKeyInput(BaseModel):
    browser_token: str


class Body(BaseModel):
    state: Literal["none", "available", "unavailable", "truncated", "binary", "interrupted"]
    text: str | None = Field(default=None, max_length=4 * 1024 * 1024)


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
    reason: Literal["user", "paused", "detached", "outside_scope", "error"] = "user"
    dropped: int = Field(default=0, ge=0, le=1_000_000)


class StringQuery(BaseModel):
    query: str = Field(default="", max_length=2048)
    kind: Literal["", "URL", "TEXT"] = ""
    asset: UUID | None = None
    offset: int = Field(default=0, ge=0)
    selected: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class PrivacyScan(BaseModel):
    through: int | None = Field(default=None, ge=0, le=2**53 - 1)
    after: int | None = Field(default=None, ge=-(2**53 - 1), le=2**53 - 1)


class PrivacySearch(BaseModel):
    query: str = Field(max_length=512)
    entity: str = Field(default="", max_length=800)
    scope: Literal["", "request", "response", "script"] = ""
    offset: int = Field(default=0, ge=0, le=2**53 - 1)


class Review(BaseModel):
    state: Literal["UNREVIEWED", "NEEDS_REVIEW", "REVIEWED"]
    note: str = Field(max_length=2000)
    version: int = Field(ge=0, le=2**53 - 2)


def script_versions(rows):
    versions = {}
    for row in rows:
        if (resource_type(row) == "script" and 200 <= (row.status or 0) < 300
                and (row.wire_status != 304 or row.response_body.text)):
            versions.setdefault(urldefrag(row.url)[0], []).append(row)
    return versions


def script_at(versions, frame, at):
    return max((row for row in versions.get(urldefrag(frame.url)[0], ()) if row.at <= at),
               key=lambda row: row.at, default=None)


def resolve_initiator(frame, at, rows):
    script = script_at(script_versions(rows), frame, at)
    if script is None:
        return {"asset": None, "original": None}
    maps = {}
    for row in rows:
        if resource_type(row) == "map" and row.response_body.state == "available":
            maps.setdefault(urldefrag(row.url)[0], {})[row.response_body.text] = row
    source_map, _ = source_map_for(script, maps)
    position = {"line": frame.line, "column": frame.column}
    original = parser("", source_map, position=position).get("original") if source_map else None
    return {"asset": str(script.id), "original": original}


def archived_bundle_references(project, site, live):
    updates = {}
    skipped = 0
    for capture in project.bundle_captures(site):
        if capture in live:
            skipped += 1
            continue
        scripts = {}
        for row in project.bundle_inputs(site, capture):
            asset = row["asset"]
            if asset not in scripts:
                scripts[asset] = (row["url"], set(), row["source"])
            if row["document"]:
                scripts[asset][1].add(urlsplit(row["document"])._replace(query="", fragment="").geturl())
        if not scripts:
            continue
        maps = defaultdict(dict)
        for item in project.bundle_maps(site, capture):
            if urlsplit(item["url"]).path.lower().endswith(".map"):
                body = SimpleNamespace(**item["response_body"])
                maps[item["url"]][body.text] = SimpleNamespace(response_body=body)
        assets = []
        parsed = {}
        for asset, (url, documents, source) in scripts.items():
            script = SimpleNamespace(url=url, response_body=SimpleNamespace(text=source))
            source_map, _ = source_map_for(script, maps)
            key = (sha(source), sha(str(source_map)) if source_map else None)
            if key not in parsed:
                parsed[key] = parser(source, source_map, bundle_only=True)
            result = parsed[key]
            if result["status"] == "ANALYZER_ERROR":
                skipped += 1
                break
            if bundle := result.get("bundle"):
                assets.append((asset, url, documents, bundle))
        else:
            for asset in scripts:
                updates[asset] = []
            for reference in linked_references(assets):
                updates[reference["asset"]].append(reference)
    return updates, skipped


def reanalyze_saved_site(project, site, live):
    meta = project.site_meta(site)
    if meta is None:
        return 0
    site_origin, project_id = meta["origin"], meta["project"]
    all_references = []
    parsed_cache = {}
    script_updates = {}
    reanalyzed = 0
    for capture in project.bundle_captures(site):
        if capture in live:
            continue
        scripts = {}
        for row in project.reanalyze_inputs(site, capture):
            asset = row["asset"]
            if asset not in scripts:
                scripts[asset] = (row["url"], set(), row["source"])
            if row["document"]:
                scripts[asset][1].add(urlsplit(row["document"])._replace(query="", fragment="").geturl())
        if not scripts:
            continue
        maps = defaultdict(dict)
        for item in project.bundle_maps(site, capture):
            if urlsplit(item["url"]).path.lower().endswith(".map"):
                body = SimpleNamespace(**item["response_body"])
                maps[item["url"]][body.text] = SimpleNamespace(response_body=body)
        for asset, (url, documents, source) in scripts.items():
            script = SimpleNamespace(id=asset, url=url, response_body=SimpleNamespace(text=source))
            source_map, map_state = source_map_for(script, maps)
            key = (sha(source), sha(str(source_map)) if source_map else None)
            if key not in parsed_cache:
                parsed_cache[key] = parse_asset(source, source_map)
            parsed = parsed_cache[key]
            if parsed.get("status") != "OK":
                continue
            analyzed = analyze_asset(script, documents or {site_origin}, parsed)
            analyzed["map_status"] = map_state
            script_updates[asset] = analyzed
            all_references.extend(analyzed.get("references", []))
            reanalyzed += 1
    for row in project.html_records(site):
        if row["capture"] in live:
            continue
        msg = json.loads(row["message"])
        doc = SimpleNamespace(
            id=row["id"], url=msg["url"], resource=msg.get("resource", "Document"),
            media=msg.get("media", "text/html"), response_body=SimpleNamespace(**msg["response_body"]),
        )
        html_refs = analyze_html_document(doc)
        if html_refs:
            all_references.extend(html_refs)
            reanalyzed += 1
    if script_updates:
        project.update_script_analyses(site, script_updates)
    target_origins = {site_origin}
    target_origins.update(
        ref["origin"] for ref in all_references
        if ref.get("origin") and in_capture_scope(ref["origin"], site_origin, "subdomains")
    )
    for target_origin in sorted(target_origins):
        routes = catalog([], all_references, target_origin)
        project.save_analysis(target_origin, all_references, routes, project_id)
    return reanalyzed


@dataclass
class Capture:
    id: UUID
    scope: str
    owner: str
    project: str = DEFAULT_PROJECT
    scope_mode: Literal["origin", "subdomains"] = "origin"
    touched: float = field(default_factory=monotonic)
    state: str = "active"
    revision: int = 0
    generation: int = 1
    omitted: int = 0
    size: int = 0
    lock: Lock = field(default_factory=Lock)
    analysis_lock: Lock = field(default_factory=Lock)
    archive_lock: Lock = field(default_factory=Lock)
    records: dict = field(default_factory=dict)
    parsed: dict = field(default_factory=dict)
    html_parsed: dict = field(default_factory=dict)
    resolved: dict = field(default_factory=dict)
    linked: dict = field(default_factory=dict)
    analysis: tuple = (-1, None)
    archive_revision: int = -1
    archive_error: bool = False
    scheduled: bool = False
    deleted: bool = False
    priority: set = field(default_factory=set)
    analysis_version: int = 0

    def allows(self, candidate_origin):
        return in_capture_scope(candidate_origin, self.scope, self.scope_mode)

    def summary(self):
        return {
            "id": str(self.id), "origin": self.scope, "scope_mode": self.scope_mode, "state": self.state,
            "revision": self.revision, "record_count": len(self.records), "omitted": self.omitted,
            "site": archive_site_id(self.scope, self.project), "project": self.project,
            "archive_error": self.archive_error, "analysis_version": self.analysis_version,
            "analyzing": self.scheduled,
            "generation": self.generation,
        }

    def route_index(self, rows, references, scope=None):
        target_scope = scope or self.scope
        scoped_rows = [row for row in rows if origin(row.url) == target_scope]
        indexed = {}
        for entry in catalog(scoped_rows, references, target_scope):
            entry["id"] = sha((entry["method"] or "") + "\n" + entry["path"])
            entry.update(archive_route(target_scope, entry["path"], entry["method"], self.project))
            indexed[entry["id"]] = entry
        return indexed

    def prefer(self, row):
        with self.lock:
            self.priority.update(frame.url for frame in row.initiator)

    def current(self):
        with self.lock:
            rows = list(self.records.values())
            result = self.analysis[1]
            revision = self.revision
            version = self.analysis_version
        if result is not None and result["revision"] == revision:
            return result
        latest = result or {"assets": [], "references": [], "sensitive": [], "strings": []}
        assets = {asset["id"]: asset for asset in latest["assets"]}
        seen = set()
        current_assets = []
        for row in rows:
            if resource_type(row) != "script":
                continue
            body = row.response_body
            key = script_key(row)
            if key in seen:
                continue
            seen.add(key)
            current_assets.append(assets.get(str(row.id), {
                "id": str(row.id), "url": row.url,
                "status": "PENDING" if body.state == "available" else body.state,
            }))
        return latest | {"assets": current_assets, "routes": self.route_index(rows, latest["references"]),
                         "revision": revision, "version": version}

    def scripts(self):
        with self.lock:
            rows = tuple(self.records.values())
        representatives = {}
        scripts = []
        for row in rows:
            if resource_type(row) == "script":
                asset = representatives.setdefault(script_key(row), str(row.id))
                scripts.append({**record_summary(row), "asset": asset, "method": row.method})
        return scripts

    def runtime_links(self):
        with self.lock:
            rows = tuple(self.records.values())
        versions = script_versions(rows)
        links = []
        for row in rows:
            if not row.initiator:
                continue
            path = observed_route_path(row)
            if path is None:
                continue
            route = archive_route(origin(row.url), path, row.method, self.project)["saved_id"]
            for frame in row.initiator:
                script = script_at(versions, frame, row.at)
                if script and script.response_body.text and script.response_body.state in {"available", "truncated"}:
                    links.append((route, location_file(frame.url), frame.line, frame.column, row.at, str(script.id)))
        return links

    def snapshot(self, *, budget=None):
        with self.analysis_lock:
            with self.lock:
                revision = self.revision
                if self.analysis[0] == revision and not self.analysis[1]["pending"]:
                    return self.analysis[1]
                rows = list(self.records.values())
                priority = frozenset(self.priority)
                old_strings = self.analysis[1]["strings"] if self.analysis[1] else []

            maps = {}
            scripts = {}
            for row in rows:
                url = row.url
                body = row.response_body
                if resource_type(row) == "map" and body.state == "available":
                    maps.setdefault(url, {})[body.text] = row
                elif resource_type(row) == "script":
                    key = script_key(row)
                    _, documents = scripts.setdefault(key, (row, set()))
                    documents.add(urlsplit(row.document)._replace(query="", fragment="").geturl())

            assets, references, sensitive, strings = [], [], [], {}
            current_cache = {}
            current_resolved = {}
            bundle_assets = []
            new, pending = 0, 0
            ordered = sorted(scripts.values(), key=lambda item: item[0].url not in priority)
            for row, documents in ordered:
                body = row.response_body
                asset = {"id": str(row.id), "url": row.url, "status": body.state}
                if body.state == "available" and body.text is not None:
                    source_map, map_state = source_map_for(row, maps)
                    map_version = sha(str(source_map)) if source_map else None
                    key = (sha(body.text), map_version)
                    if key not in current_cache and key not in self.parsed and budget is not None and new >= budget:
                        asset["status"] = "PENDING"
                        pending += 1
                    else:
                        if key not in current_cache:
                            if key in self.parsed:
                                current_cache[key] = self.parsed[key]
                            else:
                                new += 1
                                current_cache[key] = parse_asset(body.text, source_map)
                        bundle = current_cache[key].get("bundle")
                        if bundle and (bundle["exports"] or bundle["calls"]):
                            bundle_assets.append((str(row.id), row.url, documents, bundle))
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
            current_html = {}
            for row in rows:
                if not is_html_document(row):
                    continue
                html_key = (row.id, sha(row.response_body.text))
                if html_key in self.html_parsed:
                    html_refs = self.html_parsed[html_key]
                elif budget is not None and new >= budget:
                    pending += 1
                    continue
                else:
                    new += 1
                    html_refs = analyze_html_document(row)
                current_html[html_key] = html_refs
                references.extend(html_refs)
            self.html_parsed = current_html
            references.extend(linked_references(bundle_assets, self.linked))
            existing_strings = [strings.pop(item["value"]) for item in old_strings if item["value"] in strings]
            snapshot = {
                "assets": assets, "references": references, "sensitive": sensitive,
                "strings": existing_strings + sorted(strings.values(), key=lambda item: item["value"].casefold()),
                "routes": self.route_index(rows, references), "revision": revision, "pending": pending,
            }
            with self.lock:
                self.analysis_version += 1
                snapshot["version"] = self.analysis_version
                self.analysis = revision, snapshot
            return snapshot


async def payload(request, model, limit):
    body = bytearray()
    try:
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                raise HTTPException(413, "캡처 데이터 한도를 초과했습니다.")
    except ClientDisconnect:
        raise HTTPException(499, "클라이언트 연결이 종료되었습니다.") from None
    try:
        return model.model_validate_json(body), len(body)
    except ValidationError:
        raise HTTPException(422, "Chrome 캡처 형식이 올바르지 않습니다.") from None


def router(token, config, *, host, port, token_override=False):
    api = APIRouter()
    root = Path(os.environ["WEBMAP_CHROME_PROJECTS"]).resolve() if "WEBMAP_CHROME_PROJECTS" in os.environ else PROJECTS_DIR
    store = ChromeProjects(root, Path(config).resolve().with_name(DATABASE_NAME))
    sessions = {}
    sessions_lock = Lock()
    analysis_gate = Lock()
    privacy_gate = Lock()
    installation_gate = Lock()
    managed_scanner = betterleaks.managed_executable(config)
    assets_dir = Path(__file__).parent

    def archive(session, snapshot):
        with session.archive_lock:
            if session.deleted:
                return
            revision = snapshot["version"]
            if revision > session.archive_revision:
                try:
                    project = store.project(session.project)
                    if project is None:
                        return
                    with session.lock:
                        rows = list(session.records.values())
                    target_origins = {session.scope}
                    target_origins.update(origin(row.url) for row in rows)
                    target_origins.update(
                        ref["origin"] for ref in snapshot["references"]
                        if ref.get("origin") and session.allows(ref["origin"])
                    )
                    for target_origin in sorted(target_origins):
                        origin_routes = session.route_index(rows, snapshot["references"], scope=target_origin)
                        project.save_analysis(target_origin, snapshot["references"], origin_routes.values(), session.project)
                    scripts_by_origin = defaultdict(list)
                    for script in session.scripts():
                        scripts_by_origin[origin(script["url"])].append(script)
                    links = session.runtime_links()
                    for script_origin, scripts in scripts_by_origin.items():
                        project.save_scripts(archive_site_id(script_origin, session.project), str(session.id),
                                             scripts, snapshot, links)
                        links = []
                except (OSError, sqlite3.Error):
                    session.archive_error = True
                else:
                    session.archive_error = False
                    session.archive_revision = revision

    def drain(session):
        try:
            while True:
                with session.lock:
                    if session.deleted:
                        session.scheduled = False
                        return
                with analysis_gate:
                    snapshot = session.snapshot(budget=1)
                    archive(session, snapshot)
                with session.lock:
                    if not snapshot["pending"] and session.revision == snapshot["revision"]:
                        session.scheduled = False
                        return
        except Exception:
            with session.lock:
                session.scheduled = False
                session.archive_error = True
            raise

    def schedule(session, background):
        with session.lock:
            if session.scheduled or session.deleted:
                return
            session.scheduled = True
        background.add_task(drain, session)

    def store_call(action, *args):
        try:
            return action(*args)
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "Chrome 지도 저장소를 열 수 없습니다.") from None

    def check_generation(session, generation):
        if generation != str(session.generation):
            raise HTTPException(409, "이전 Chrome 수집 연결의 기록입니다.")

    def accept(session, row, size, generation, key):
        with session.lock:
            check_key(key)
            check_generation(session, generation)
            if row.id in session.records:
                return {"accepted": True, "record_count": len(session.records), "omitted": session.omitted}
            if session.state != "active":
                raise HTTPException(409, "종료된 Chrome 캡처입니다.")
            if len(session.records) >= MAX_RECORDS or session.size + size > MAX_SESSION_BYTES:
                session.omitted += 1
                session.touched = monotonic()
                return {"accepted": False, "record_count": len(session.records), "omitted": session.omitted}
            project = store_call(store.project, session.project)
            if project is None:
                raise HTTPException(404, "Chrome 프로젝트를 찾을 수 없습니다.")
            target_origin = origin(row.url)
            stored = store_call(project.observe, target_origin, row, session.project, str(session.id))
            if stored is not False:
                session.records[row.id] = row
                session.size += size
                session.revision += 1
            session.touched = monotonic()
            return {"accepted": True, "record_count": len(session.records), "omitted": session.omitted}

    def close_capture(session, item, generation, key):
        with session.lock:
            check_key(key)
            check_generation(session, generation)
            if session.state == "active":
                session.state = item.reason
                session.omitted += item.dropped
                session.touched = monotonic()
            elif session.state == "paused" and item.reason == "user":
                session.state = "user"
                session.touched = monotonic()
            return session.summary()

    def check_key(supplied):
        if supplied is None or not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(403, "Chrome 확장 출처 또는 등록 키를 확인하세요.")

    def extension(request: Request):
        sender = request.headers.get("origin", "")
        if not PROTECTED_ORIGIN.fullmatch(sender):
            raise HTTPException(403, "Chrome 확장 출처 또는 등록 키를 확인하세요.")
        check_key(request.headers.get("x-webmap-browser-key"))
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
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        })

    @api.get("/chrome-map.js")
    def script():
        return FileResponse(assets_dir / "chrome-map.js", media_type="text/javascript")

    @api.get("/chrome-map.css")
    def styles():
        return FileResponse(assets_dir / "chrome-map.css", media_type="text/css")

    def node_module_asset(suffix):
        candidates = [assets_dir.parent / "node_modules" / suffix, Path.cwd() / "backend/node_modules" / suffix]
        if modules := os.environ.get("WEBMAP_NODE_MODULES"):
            candidates.insert(0, Path(modules) / suffix)
        for path in candidates:
            if path.is_file():
                return path
        raise HTTPException(404, "npm --prefix backend ci")

    @api.get("/chrome-map/cytoscape.js")
    def graph_library():
        return FileResponse(node_module_asset("cytoscape/dist/cytoscape.min.js"), media_type="text/javascript")

    @api.get("/chrome-map/prism.js")
    def syntax_library():
        prism = node_module_asset("prismjs/prism.js").read_bytes()
        json_grammar = node_module_asset("prismjs/components/prism-json.min.js").read_bytes()
        return Response(prism + b"\n;\n" + json_grammar, media_type="text/javascript")

    @api.get(PROJECTS)
    def projects():
        return store_call(store.projects)

    @api.get(SETTINGS)
    def settings(request: Request):
        current_key = token
        result = {
            "host": host, "port": port, "config_file": str(config), "settings_file": str(options_path(config)),
            "browser_key_set": bool(current_key), "browser_key_override": token_override,
        }
        hostname = request.url.hostname
        if request.client and loopback(request.client.host) and (hostname == "localhost" or loopback(hostname)):
            result["browser_token"] = current_key
        return result

    @api.post(SETTINGS)
    def change_key(body: BrowserKeyInput, request: Request):
        nonlocal token
        new_key = body.browser_token
        if token_override:
            raise HTTPException(409, "WEBMAP_BROWSER_TOKEN으로 등록 키를 지정한 상태입니다.")
        if new_key != new_key.strip() or any(not char.isprintable() or ord(char) > 255 for char in new_key):
            raise HTTPException(422, "등록 키는 앞뒤 공백 없이 HTTP 헤더에 사용할 수 있는 문자로 입력하세요.")
        with sessions_lock:
            prune()
            for session in sessions.values():
                with session.lock:
                    if session.state == "active":
                        raise HTTPException(409, "Chrome 확장에서 진행 중인 캡처를 종료한 뒤 등록 키를 변경하세요.")
            try:
                save_browser_token(config, new_key)
            except (OSError, ValueError, TypeError):
                raise HTTPException(503, "설정 파일에 등록 키를 저장할 수 없습니다.") from None
            token = new_key
            return settings(request)

    @api.post(PROJECTS, status_code=201)
    def create_project(project: ProjectInput):
        try:
            return store_call(store.create_project, project.name)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @api.delete(PROJECTS + "/{project}", status_code=204)
    def delete_project(project: str):
        with sessions_lock, ExitStack() as archive_writers:
            prune()
            linked = [session for session in sessions.values() if session.project == project]
            for session in linked:
                with session.lock:
                    if session.state == "active":
                        raise HTTPException(409, "프로젝트의 캡처를 종료한 뒤 삭제하세요.")
                archive_writers.enter_context(session.archive_lock)
            if not store_call(store.delete_project, project):
                raise HTTPException(404, "Chrome 프로젝트를 찾을 수 없습니다.")
            for session in linked:
                with session.lock:
                    session.deleted = True
                del sessions[session.id]
        return Response(status_code=204)

    @api.post(CAPTURE_PREFIX + "connect")
    def connect(request: Request, owner: str = Depends(extension)):
        with sessions_lock:
            check_key(request.headers.get("x-webmap-browser-key"))
            prune()
            projects = store_call(store.projects)
            paused = []
            for session in reversed(sessions.values()):
                with session.lock:
                    if session.owner == owner and session.state == "paused":
                        paused.append(session.summary())
        return {"projects": projects, "paused": paused}

    @api.post(CAPTURE_PREFIX + "start")
    async def start(request: Request, owner: str = Depends(extension)):
        item, _ = await payload(request, Start, 4096)
        try:
            parsed = urlsplit(item.origin)
            scope = origin(item.origin)
            if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
                raise ValueError
            if parsed.hostname in {"127.0.0.1", "localhost", "::1", host, request.url.hostname} and (
                parsed.port or (80 if parsed.scheme == "http" else 443)
            ) == request.url.port:
                raise ValueError
        except ValueError:
            raise HTTPException(422, "수집할 HTTP 사이트의 출처를 확인하세요.") from None
        return await run_in_threadpool(open_capture, item, scope, owner, request.headers.get("x-webmap-browser-key"))

    def open_capture(item, scope, owner, key):
        with sessions_lock:
            check_key(key)
            prune()
            if item.project not in {project["id"] for project in store_call(store.projects)}:
                raise HTTPException(404, "Chrome 지도에서 프로젝트를 확인하세요.")
            if item.resume:
                for session in reversed(sessions.values()):
                    if (session.project, session.scope, session.owner, session.scope_mode) != (
                        item.project, scope, owner, item.scope_mode
                    ):
                        continue
                    with session.lock:
                        if session.state in {"detached", "paused"} or (session.state == "active" and session.id == item.resume_session):
                            session.state = "active"
                            session.generation += 1
                            session.touched = monotonic()
                            return session.summary()
                if item.resume is True:
                    raise HTTPException(409, "이 프로젝트와 사이트에서 재개할 캡처가 없습니다. 새 캡처를 시작하세요.")
            if len(sessions) >= 4:
                stopped = [s for s in sessions.values() if s.state != "active"]
                if not stopped:
                    raise HTTPException(409, "진행 중인 Chrome 세션을 종료하세요.")
                del sessions[min(stopped, key=lambda s: s.touched).id]
            session = Capture(uuid4(), scope, owner, item.project, scope_mode=item.scope_mode)
            sessions[session.id] = session
        return session.summary()

    @api.post(CAPTURE_PREFIX + "{sid}/record")
    async def receive(sid: UUID, request: Request, background: BackgroundTasks, owner: str = Depends(extension)):
        session = existing(sid, owner)
        row, size = await payload(request, Record, MAX_UPLOAD)
        try:
            in_scope = session.allows(origin(row.url)) and session.allows(origin(row.document))
        except ValueError:
            in_scope = False
        if not in_scope:
            raise HTTPException(403, "수집 범위 밖 요청입니다.")
        # 실행 위치는 허용 범위 내 스크립트만 보관한다.
        frames = []
        for frame in row.initiator:
            try:
                if session.allows(origin(frame.url)):
                    frames.append(frame)
            except ValueError:
                continue
        row.initiator = frames
        generation = request.headers.get("x-webmap-capture-generation", "1")
        accepted = await run_in_threadpool(accept, session, row, size, generation,
                                           request.headers.get("x-webmap-browser-key"))
        if accepted["accepted"] and (row.initiator or resource_type(row) in {"map", "script"} or is_html_document(row)):
            schedule(session, background)
        return accepted

    @api.post(CAPTURE_PREFIX + "{sid}/stop")
    async def stop(sid: UUID, request: Request, background: BackgroundTasks, owner: str = Depends(extension)):
        session = existing(sid, owner)
        item, _ = await payload(request, Stop, 4096)
        generation = request.headers.get("x-webmap-capture-generation", "1")
        summary = await run_in_threadpool(close_capture, session, item, generation,
                                          request.headers.get("x-webmap-browser-key"))
        schedule(session, background)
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
        analysis = session.current()
        assets = [asset for asset in analysis["assets"] if origin(asset["url"]) == session.scope]
        asset_ids = {asset["id"] for asset in assets}
        return {
            "routes": list(analysis["routes"].values()), "assets": assets,
            "scripts": [script for script in session.scripts() if origin(script["url"]) == session.scope],
            "sensitive": [item for item in analysis["sensitive"] if item["asset"] in asset_ids],
            "linked_fragments": sorted({ref["fragment"] for ref in analysis["references"]
                                        if ref.get("fragment") and ref["origin"] == session.scope}),
        }

    @api.get(VIEW_PREFIX + "/{sid}/records/{rid}")
    def detail(sid: UUID, rid: UUID):
        row = record_for(existing(sid), rid)
        return with_status_phrase(row.model_dump(mode="json") | {"fields": request_fields(row)})

    @api.get(VIEW_PREFIX + "/{sid}/records")
    def capture_records(sid: UUID):
        session = existing(sid)
        with session.lock:
            rows = list(reversed(session.records.values()))
        rows.sort(key=lambda row: row.at, reverse=True)
        return [record_summary(row) | {"method": row.method, "resource": row.resource} for row in rows]

    def with_status_phrase(row):
        try:
            phrase = HTTPStatus(row["status"] or row["wire_status"]).phrase
        except ValueError:
            phrase = ""
        return row | {"status_phrase": phrase}

    @api.get(VIEW_PREFIX + "/{sid}/records/{rid}/references")
    def request_refs(sid: UUID, rid: UUID):
        session = existing(sid)
        row = record_for(session, rid)
        session.prefer(row)
        references = session.current()["references"]
        project = store_call(store.project, session.project)
        if project is not None:
            archived = store_call(project.linked_from_other_captures,
                                  archive_site_id(session.scope, session.project), str(session.id))
            references = [*references, *archived]
        return find_references(row, references)

    @api.get(VIEW_PREFIX + "/{sid}/records/{rid}/initiators/{index}")
    def initiator_source(sid: UUID, rid: UUID, index: int):
        session = existing(sid)
        request = record_for(session, rid)
        if not 0 <= index < len(request.initiator):
            raise HTTPException(404)
        frame = request.initiator[index]
        with session.lock:
            rows = tuple(session.records.values())
        return resolve_initiator(frame, request.at, rows)

    @api.get(VIEW_PREFIX + "/{sid}/scripts/{rid}/references")
    def script_refs(sid: UUID, rid: UUID):
        session = existing(sid)
        if resource_type(record_for(session, rid)) != "script":
            raise HTTPException(404)
        analysis = session.current()
        return [entry for entry in analysis["references"] if entry["asset"] == str(rid)]

    @api.get(VIEW_PREFIX + "/{sid}/routes/{route_id}/references")
    def route_refs(sid: UUID, route_id: str):
        session = existing(sid)
        analysis = session.current()
        route = analysis["routes"].get(route_id)
        if route is None:
            raise HTTPException(404)
        return [entry for entry in analysis["references"]
                if entry["origin"] == session.scope and entry["path"] == route["path"]
                and (entry["method"] is None or entry["method"] == route["method"])]

    def string_page(groups, search):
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

    @api.post(SAVED_PREFIX + "/{site}/strings")
    def site_strings(site: str, search: StringQuery):
        project = store_call(store.site, site)
        with sessions_lock:
            prune()
            linked = [session for session in sessions.values()
                      if archive_site_id(session.scope, session.project) == site]
        groups = {}
        seen = set()

        def merge(group, position):
            if search.selected and group["id"] != search.selected:
                return
            if search.asset and position["asset"] != str(search.asset):
                return
            if search.query.casefold() not in group["value"].casefold():
                return
            key = (group["id"], position["asset"], position["line"], position["column"])
            if key not in seen:
                seen.add(key)
                groups.setdefault(group["id"], {
                    **{field: group[field] for field in ("id", "value", "kind", "dynamic")}, "positions": []
                })["positions"].append(position)

        for session in linked:
            for group in session.current()["strings"]:
                for position in group["positions"]:
                    if origin(position["url"]) == session.scope:
                        merge(group, {**position, "session": str(session.id)})
        if project is not None:
            archived = store_call(list, project.strings(site, str(search.asset) if search.asset else None))
            for entry in archived:
                merge(entry, entry["position"])
        return string_page(groups.values(), search)

    @api.get(SAVED_PREFIX)
    def saved_sites():
        return store_call(store.sites)

    @api.get(SAVED_PREFIX + "/{site}/map")
    def saved_map(site: str):
        project = project_for_site(site)
        routes = store_call(project.routes, site)
        if routes is None:
            raise HTTPException(404)
        return {"routes": routes, "linked_fragments": store_call(project.linked_fragments, site),
                **store_call(project.scripts, site)}

    @api.post(SAVED_PREFIX + "/{site}/js/reanalyze")
    def reanalyze_saved_js(site: str):
        project = project_for_site(site)
        meta = store_call(project.site_meta, site)
        if meta is None:
            raise HTTPException(404)
        with sessions_lock:
            live = {str(session.id) for session in sessions.values()
                    if session.project == meta["project"] and session.allows(meta["origin"])
                    and (session.state in {"active", "paused"} or session.scheduled)}
        with analysis_gate:
            reanalyzed = store_call(reanalyze_saved_site, project, site, live)
            updates, skipped = store_call(archived_bundle_references, project, site, live)
            count = store_call(project.save_linked_references, site, updates)
        return {"resolved": count, "skipped": skipped, "reanalyzed": reanalyzed}

    def project_for_site(site):
        project = store_call(store.site, site)
        if project is None:
            raise HTTPException(404)
        return project

    def read_saved_record(site, record):
        project = project_for_site(site)
        saved = store_call(project.record, site, str(record))
        if saved is None:
            raise HTTPException(404)
        return project, saved

    @api.get(SAVED_PREFIX + "/{site}/records/{record}")
    def saved_record(site: str, record: UUID):
        _, saved = read_saved_record(site, record)
        return with_status_phrase(saved) | {"archived": True}

    @api.post(SAVED_PREFIX + "/{site}/privacy")
    def scan_privacy(site: str, scan: PrivacyScan):
        project = project_for_site(site)
        with privacy_gate:
            _, scanner = discover_secret_scanner(managed_scanner)
            engine = scanner.key if scanner else None
            through, queue = store_call(project.privacy_queue, site, RULE_VERSION, scan.through, PRIVACY_BATCH + 1,
                                        engine, scan.after)
            processed = queue[:PRIVACY_BATCH]
            more = len(queue) > PRIVACY_BATCH
            after = processed[-1][3] if processed else scan.after
            before = store_call(project.pending_privacy_groups, site, RULE_VERSION, through, engine, scan.after) if processed else 0
            if processed:
                store_call(analyze_privacy_batch, project, site, scanner, processed)
            remaining = store_call(project.pending_privacy_groups, site, RULE_VERSION, through, engine, after) if more else 0
        return {"through": through, "after": after, "processed": len(processed), "more": more,
                "groups_before": before, "groups_remaining": remaining}

    def analyze_privacy_batch(project, site, scanner, batch):
        privacy, secrets = [], []
        with project.privacy_cache(site) as cache:
            for record, message, script, _, needs_privacy, needs_secrets in batch:
                if needs_privacy:
                    try:
                        coverage, findings = analyze_record(message, script=script, cache=cache)
                    except (ValueError, TimeoutError):
                        coverage, findings = {"analysis_error": "error"}, []
                    privacy.append((record, coverage, fingerprint_findings(message, findings)))
                if needs_secrets:
                    state, findings = analyze_secrets(scanner, message, script=script, cache=cache)
                    secrets.append((record, state, fingerprint_findings(message, findings)))
        if privacy:
            project.save_privacy(site, RULE_VERSION, privacy)
        if secrets:
            project.save_secrets(site, scanner.key, secrets)

    @api.post(SETTINGS + "/betterleaks")
    def install_secret_scanner(request: Request):
        if not request.client or not loopback(request.client.host):
            raise HTTPException(403, "WebMap 서버에서 Betterleaks를 설치하세요.")
        with installation_gate:
            status, scanner = discover_secret_scanner(managed_scanner)
            if status != "ready":
                try:
                    betterleaks.install(managed_scanner)
                except ValueError as error:
                    raise HTTPException(503, str(error)) from None
                except OSError:
                    raise HTTPException(503, "Betterleaks를 다운로드하거나 저장하지 못했습니다. 다시 시도하세요.") from None
                status, scanner = discover_secret_scanner(managed_scanner)
            if scanner is None:
                raise HTTPException(503, "설치한 Betterleaks를 열 수 없습니다.")
        return {"status": status, "version": scanner.version}

    @api.get(SAVED_PREFIX + "/{site}/privacy")
    def saved_privacy(request: Request, site: str, entity: str = Query(default="", max_length=800),
                      scope: Literal["", "request", "response", "script"] = "",
                      offset: int = Query(default=0, ge=0, le=2**53 - 1)):
        return privacy_page(request, site, entity, scope, offset)

    @api.post(SAVED_PREFIX + "/{site}/privacy/search")
    def search_privacy(request: Request, site: str, search: PrivacySearch):
        return privacy_page(request, site, search.entity, search.scope, search.offset, search.query)

    def privacy_page(request, site, entity, scope, offset, query=""):
        entities = set(entity.split(",")) if entity else set()
        if entities.difference(ENTITIES):
            raise HTTPException(422, "지원하는 탐지 유형을 선택하세요.")
        project = project_for_site(site)
        availability, scanner = discover_secret_scanner(managed_scanner)
        counts, summary, items = store_call(project.privacy_results, site, RULE_VERSION, entities, scope, PAGE_SIZE + 1, offset, query)
        secret_counts = store_call(project.secret_coverage, site, scanner.key if scanner else None)
        return {"coverage": counts, "summary": summary, "items": items[:PAGE_SIZE], "more": len(items) > PAGE_SIZE,
                "entities": ENTITIES, "sections": SECTIONS, "betterleaks": {
                    "status": availability, "version": scanner.version if scanner else None, "coverage": secret_counts,
                    "installable": bool(request.client and loopback(request.client.host) and betterleaks.installation_asset()),
                }}

    @api.get(SAVED_PREFIX + "/{site}/records/{record}/references")
    def saved_request_refs(site: str, record: UUID):
        project, saved = read_saved_record(site, record)
        return find_references(Record.model_validate(saved), store_call(project.record_references, site, str(record)))

    @api.get(SAVED_PREFIX + "/{site}/records/{record}/initiators/{index}")
    def saved_initiator_source(site: str, record: UUID, index: int):
        project, saved = read_saved_record(site, record)
        row = Record.model_validate(saved)
        if not 0 <= index < len(row.initiator):
            raise HTTPException(404)
        frame = row.initiator[index]
        captured = store_call(project.source_records, site, str(record), urldefrag(frame.url)[0])
        source = resolve_initiator(frame, row.at, [Record.model_validate(item) for item in captured])
        if source["asset"] is None:
            source["asset"] = store_call(project.legacy_initiator, site, str(record), frame.url, frame.line, frame.column)
        return source

    @api.get(SAVED_PREFIX + "/{site}/routes/{route}/references")
    def saved_route_refs(site: str, route: str):
        references = store_call(project_for_site(site).route_references, site, route)
        if references is None:
            raise HTTPException(404)
        return references

    @api.get(SAVED_PREFIX + "/{site}/scripts/{script}")
    def saved_script(site: str, script: UUID):
        project = project_for_site(site)
        saved = store_call(project.script, site, str(script))
        if saved is None:
            raise HTTPException(404)
        record = store_call(project.record, site, str(script))
        return saved | with_status_phrase(record) | {"archived": True} if record else saved

    @api.get(SAVED_PREFIX + "/{site}/routes/{route}")
    def saved_detail(site: str, route: str):
        detail = store_call(project_for_site(site).detail, site, route)
        if detail is None:
            raise HTTPException(404)
        return detail

    @api.patch(SAVED_PREFIX + "/{site}/routes/{route}")
    def save_review(site: str, route: str, review: Review):
        try:
            result = store_call(project_for_site(site).review, site, route, review.state, review.note, review.version)
        except ReviewConflict:
            raise HTTPException(409, "다른 화면에서 메모가 갱신됐습니다. 초안을 복사한 뒤 경로를 다시 여세요.") from None
        if result is None:
            raise HTTPException(404)
        return result

    return api
