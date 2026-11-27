import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from .browser import router as browser_router
from .chrome_capture import CAPTURE_PREFIX, router as chrome_router
from .correlation import router as correlation_router
from .discovery import Discovery
from .javascript import router as javascript_router
from .launcher_config import instance_key, options, update_options
from .maintenance import maintenance_tick
from .map_inventory import endpoint_detail
from .path_display import PathDisplay, search_aliases, shown, shown_location
from .settings import browser_token, config_location, load, server_settings
from .store import connect
from .sync import Sync, digest, route_observation
from .system_map import router as system_map_router
from .url_filter import bind_target, parse_target

LOCAL_HOST_HEADER = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", re.IGNORECASE)
WRITE_METHODS = {"POST", "PATCH", "DELETE"}

class ProjectScope(BaseModel):
    origins: list[str] = Field(default_factory=list, max_length=256)

class LauncherOptions(BaseModel):
    port: int = Field(ge=1, le=65535)
    interval: int | None = Field(default=None, ge=1, le=86400)
    gori_executable: str = Field(default="", max_length=1024)
    browser_token: str | None = None


def create_app(config=None, *, automatic=True):
    config = config or os.environ["WEBMAP_CONFIG"]
    selection = os.environ.get("WEBMAP_SELECT_SCOPE") == "1"
    _, default_port = config_location()
    launch_options = options(config, default_port) if selection else {}
    token = os.environ.get("WEBMAP_BROWSER_TOKEN")
    if token is None:
        token = launch_options["browser_token"] if selection else browser_token(config)
    discover = selection or os.environ.get("WEBMAP_DISCOVER_GORI") == "1" or server_settings(config).get("discover_gori") is True
    configured = load(config, allow_empty=discover)
    projects = {} if selection else configured.copy()
    discovery = Discovery(
        Path(config).resolve().parent, configured,
        launch_options.get("gori_executable") or "gori", launch_options.get("interval"),
    )
    engines = {key: Sync(p) for key, p in projects.items()}
    displays = {
        key: PathDisplay(engine.p, engine.gori) for key, engine in engines.items()
    }

    jobs, tasks = {}, set()
    discovery_lock = asyncio.Lock()
    discovered = False

    async def worker(engine, stop, *, analysis):
        while not stop.is_set():
            try:
                if analysis:
                    await asyncio.to_thread(maintenance_tick, engine)
                else:
                    await asyncio.to_thread(engine.run)
            except RuntimeError:
                pass  # 프로젝트별 sync/status에 기록됨
            try:
                await asyncio.wait_for(stop.wait(), 2 if analysis else engine.p.interval)
            except TimeoutError:
                pass

    def retire(pid):
        if stop := jobs.pop(pid, None):
            stop.set()

    def deactivate(pid):
        retire(pid)
        projects.pop(pid, None)
        engines.pop(pid, None)
        displays.pop(pid, None)

    def schedule(engine):
        if automatic:
            stop = jobs[engine.p.id] = asyncio.Event()
            for analysis in (False, True):
                task = asyncio.create_task(worker(engine, stop, analysis=analysis))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

    @asynccontextmanager
    async def lifespan(app):
        for engine in engines.values():
            schedule(engine)
        try:
            yield
        finally:
            for stop in jobs.values():
                stop.set()
            await asyncio.gather(*tasks)

    def local_access(request: Request):
        if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(403)
        if request.url.path == "/api/v1/ingest/browser/events":
            return  # 전용 토큰과 Origin은 수신 라우터에서 검사한다.
        if request.method == "POST" and request.url.path.startswith(CAPTURE_PREFIX):
            return  # Chrome 전용 수집 라우터에서 확장 Origin과 등록 키를 검사한다.
        if request.method in WRITE_METHODS and request.headers.get(
            "origin"
        ) not in (
            None,
            str(request.base_url).rstrip("/"),
        ):
            raise HTTPException(403)
        expected = "review" if request.method in {"PATCH", "DELETE"} else "sync"
        if (
            request.method in WRITE_METHODS
            and request.headers.get("x-webmap-action") != expected
        ):
            raise HTTPException(403)

    app = FastAPI(
        lifespan=lifespan,
        dependencies=[Depends(local_access)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    @app.middleware("http")
    async def local_api_cache(request, call_next):
        if not LOCAL_HOST_HEADER.fullmatch(request.headers.get("host", "")):
            return PlainTextResponse("Invalid host header", status_code=400)
        if selection and not projects and request.url.path == "/map":
            return RedirectResponse("/start")
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def project(pid):
        item = projects.get(pid)
        if item is None:
            raise HTTPException(404)
        return item

    def rows(pid, sql, args=(), *, target=None, paths=None):
        p = project(pid)
        with connect(p) as db:
            if paths is not None:
                bind_target(db, p, paths, target)
            return [dict(r) for r in db.execute(sql, args)]

    def display(pid):
        reader = displays.get(pid)
        if reader is None:
            raise HTTPException(404)
        return reader.read()

    prefix = "/api/v1/projects/{pid}"

    @app.get("/")
    def home():
        if selection and not projects:
            return RedirectResponse("/start")
        return HTMLResponse(
            Path(__file__).with_name("index.html").read_text(encoding="utf-8")
        )

    @app.get("/test-results")
    def test_results():
        return HTMLResponse(
            Path(__file__).with_name("test-results.html").read_text(encoding="utf-8")
        )

    @app.get("/api/v1/projects")
    def listing():
        return list(projects)

    @app.get("/start")
    def start_page():
        if not selection:
            return RedirectResponse("/map")
        return FileResponse(Path(__file__).with_name("start.html"), headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/launcher/settings")
    def launcher_settings():
        if not selection:
            raise HTTPException(404)
        pending = options(config, default_port)
        return {
            "port": pending["port"], "interval": pending["interval"],
            "gori_executable": pending["gori_executable"],
            "browser_key_set": bool(pending["browser_token"]),
        }

    @app.get("/api/v1/launcher/status")
    def launcher_status():
        if not selection:
            raise HTTPException(404)
        return {"instance": instance_key(config)}

    @app.post("/api/v1/launcher/settings")
    async def save_launcher_settings(body: LauncherOptions):
        if not selection:
            raise HTTPException(404)
        values = body.model_dump()
        exe = Path(body.gori_executable) if body.gori_executable else None
        if exe and (not exe.is_absolute() or not exe.is_file()):
            raise HTTPException(422, "Gori 실행 파일의 절대 경로를 입력하세요.")
        if body.browser_token is not None and body.browser_token != body.browser_token.strip():
            raise HTTPException(422, "확장 등록 키의 앞뒤 공백을 지워 주세요.")
        if body.browser_token is None:
            values.pop("browser_token")
        async with discovery_lock:
            try:
                await asyncio.to_thread(update_options, config, values)
            except OSError:
                raise HTTPException(503, "로컬 실행 설정을 저장할 수 없습니다.") from None
        return {"saved": True}

    @app.get("/api/v1/gori/projects")
    async def gori_projects(refresh: bool = False):
        nonlocal discovered
        error = None
        async with discovery_lock:
            if discover and (refresh or not discovered):
                try:
                    sources = await asyncio.to_thread(discovery.refresh)
                except (RuntimeError, OSError) as exc:
                    error = str(exc) if isinstance(exc, RuntimeError) else "Gori 프로젝트 경로를 읽지 못했습니다."
                else:
                    discovered = True
                    discovery.sources = sources
                    discovery.site_lists.clear()
                    for pid in projects.keys() - discovery.configured.keys():
                        if pid not in sources or projects[pid].source != sources[pid][0] or not sources[pid][0].is_file():
                            deactivate(pid)
            return {
                "enabled": discover, "selection": selection,
                "projects": discovery.listing(projects, selection), "error": error,
            }

    @app.get("/api/v1/gori/projects/{pid}/sites")
    async def gori_sites(pid: str):
        async with discovery_lock:
            if not selection or (pid not in discovery.configured and pid not in discovery.sources):
                raise HTTPException(404, "Gori 프로젝트 목록을 새로고침하세요.")
            try:
                return await asyncio.to_thread(discovery.sites, pid)
            except (RuntimeError, OSError):
                raise HTTPException(503, "Gori에서 기록된 사이트를 읽을 수 없습니다.") from None

    @app.post("/api/v1/gori/projects/{pid}/open")
    async def open_gori_project(pid: str, body: ProjectScope):
        async with discovery_lock:
            available = pid in discovery.sources or (selection and pid in discovery.configured)
            if not discover or not available or (not selection and pid in discovery.configured):
                raise HTTPException(404, "Gori 프로젝트 목록을 새로고침하세요.")
            try:
                item, scopes = await asyncio.to_thread(discovery.prepare, pid, body.origins, selection)
                if projects.get(pid) != item:
                    engine = await asyncio.to_thread(Sync, item)
                    if selection:
                        for current in tuple(projects):
                            deactivate(current)
                    else:
                        await asyncio.to_thread(discovery.save, scopes)
                        retire(pid)
                    engines[pid] = engine
                    displays[pid] = PathDisplay(item, engine.gori)
                    projects[pid] = item
                    schedule(engine)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            except (RuntimeError, OSError):
                raise HTTPException(503, "Gori와 로컬 지도 DB를 연결할 수 없습니다.") from None
        return {"id": pid}

    @app.get(prefix + "/map/sites")
    def site_summary(pid: str):
        p = project(pid)
        counts = {
            row["origin"]: row["endpoints"]
            for row in rows(
                pid,
                """SELECT origin,count(*) AS endpoints FROM (
                    SELECT e.origin,e.method,e.canonical FROM current_routes e
                    JOIN flows f ON f.ep=e.id
                    WHERE f.gen=? AND f.missing=0 AND f.media NOT IN
                      ('application/javascript','text/javascript','application/ecmascript','text/ecmascript')
                    GROUP BY e.origin,e.method,e.canonical)
                    GROUP BY origin""",
                (p.generation,),
            )
        }
        return [{"origin": org, "endpoints": counts.get(org, 0)} for org in sorted(p.origins)]

    @app.get(prefix + "/summary")
    def summary(pid: str):
        return rows(
            pid,
            "SELECT (SELECT count(*) FROM inventory_http) endpoints, (SELECT count(*) FROM flows) observations",
        )[0]

    @app.get(prefix + "/endpoints")
    def endpoints(
        pid: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        q: str = "",
        target=Depends(parse_target),
    ):
        paths = display(pid)
        data = rows(
            pid,
            """SELECT * FROM (
          SELECT e.*,CASE WHEN EXISTS(SELECT 1 FROM current_routes m JOIN refs r
          ON r.origin=m.origin AND r.path=m.path WHERE m.origin=e.origin AND m.method=e.method AND m.canonical=e.path)
          THEN 'HTTP + JS 경로 참조' ELSE 'HTTP' END source FROM inventory_http e
          WHERE (? OR EXISTS (SELECT 1 FROM current_routes r WHERE (r.origin,r.method,r.canonical)=(e.origin,e.method,e.path)
                        AND webmap_target(r.origin,r.path)))
          UNION ALL
          SELECT NULL,r.origin,'UNKNOWN',r.path,min(f.stamp),max(f.stamp),'JS 참조' FROM refs r
          LEFT JOIN flows f ON f.gen=r.gen AND f.fid=r.fid WHERE NOT EXISTS
          (SELECT 1 FROM endpoints e WHERE e.origin=r.origin AND e.path=r.path)
          AND webmap_target(r.origin,r.path) GROUP BY r.origin,r.path)
          AS inventory
          WHERE instr(path,?)>0 OR EXISTS (
            SELECT 1 FROM json_each(?) a WHERE json_extract(a.value,'$[0]')=inventory.origin
            AND json_extract(a.value,'$[1]')=inventory.path
          ) ORDER BY origin,path,method LIMIT ? OFFSET ?""",
            (target is None, q, search_aliases(paths, q), limit, offset),
            target=target, paths=paths,
        )
        for row in data:
            row["path"] = shown(paths, row["origin"], row["path"])
        return data

    @app.get(prefix + "/endpoints/{eid}")
    def detail(pid: str, eid: int, target=Depends(parse_target)):
        p = project(pid)
        reader = displays.get(pid)
        if reader is None:
            raise HTTPException(404)
        return endpoint_detail(p, eid, reader.read(), target, reader.read_parameters())

    @app.get(prefix + "/changes")
    def changes(pid: str, offset: int = Query(0, ge=0)):
        changes = rows(
            pid, "SELECT * FROM changes ORDER BY id DESC LIMIT 100 OFFSET ?", (offset,)
        )
        if changes:
            paths = display(pid)
            for item in changes:
                for field in ("subject", "detail"):
                    item[field] = shown_location(paths, item[field])
        return changes

    @app.get(prefix + "/sync/status")
    def status(pid: str):
        p = project(pid)
        with connect(p) as db:
            result = dict(
                db.execute(
                    """SELECT k,v FROM meta WHERE k IN ('anchor','generation','error',
                    'last_success','inventory_note','history_mode','last_cycle','last_nonempty_cycle',
                    'capture_revision','map_revision','analysis_worker_error')"""
                )
            )
            browser_revision = db.execute(
                "SELECT coalesce(max(rowid),0) FROM browser_events"
            ).fetchone()[0]
        return result | {
            "show_raw_paths": p.show_raw_paths,
            "scope_version": digest(sorted(p.origins))[:16],
            "browser_revision": browser_revision,
            "capture_revision": int(result.get("capture_revision", 0)),
            "map_revision": int(result.get("map_revision", 0)),
            "interval_seconds": p.interval,
            "last_cycle": json.loads(result.get("last_cycle", "{}")),
            "last_nonempty_cycle": json.loads(result.get("last_nonempty_cycle", "{}")),
        }

    @app.get(prefix + "/map/locate/{fid}")
    def locate_flow(pid: str, fid: int):
        p = project(pid)
        if fid <= 0 or fid >= 2**63 - 1:
            raise HTTPException(422, "유효한 Gori Flow 번호를 입력하세요.")
        known = rows(
            pid,
            """SELECT f.ep AS endpoint_id,f.missing,f.media,i.id AS group_id
                FROM flows f JOIN current_routes e ON e.id=f.ep
                JOIN inventory_http i ON (i.origin,i.method,i.path)=(e.origin,e.method,e.canonical)
                WHERE f.gen=? AND f.fid=? ORDER BY f.missing LIMIT 1""",
            (p.generation, fid),
        )
        if known:
            item = known[0]
            return {
                "state": "missing" if item["missing"] else "observed",
                "endpoint_id": item["group_id"],
                "asset": item["media"]
                in (
                    "application/javascript",
                    "text/javascript",
                    "application/ecmascript",
                    "text/ecmascript",
                ),
            }
        if not p.source.is_file():
            return {"state": "unavailable"}
        try:
            flow = engines[pid].gori.lookup_flow(fid)
        except RuntimeError:
            return {"state": "unavailable"}
        if not flow:
            return {"state": "not_found"}
        _, _, reason = route_observation(p, flow)
        return (
            {"state": "excluded", "reason": reason}
            if reason
            else {"state": "awaiting_sync"}
        )

    @app.get(prefix + "/activity")
    def activity(pid: str, limit: int = Query(30, ge=1, le=100), target=Depends(parse_target)):
        p = project(pid)
        paths = display(pid)
        data = rows(
            pid,
            """SELECT f.source,f.fid,f.stamp,f.status,f.pending,e.id AS endpoint_id,i.id AS sitemap_id,
                e.origin,e.method,e.path,
                (SELECT count(*) FROM flows all_f WHERE all_f.ep=e.id AND all_f.gen=f.gen AND all_f.missing=0) observations,
                NOT EXISTS (SELECT 1 FROM flows earlier WHERE earlier.ep=e.id AND earlier.gen=f.gen
                  AND earlier.missing=0 AND (earlier.stamp,earlier.fid,earlier.source)<(f.stamp,f.fid,f.source)) first
            FROM flows f JOIN current_routes e ON e.id=f.ep
              JOIN inventory_http i ON (i.origin,i.method,i.path)=(e.origin,e.method,e.canonical)
            WHERE f.gen=? AND f.missing=0 AND webmap_target(e.origin,e.path)
            ORDER BY f.stamp DESC,f.fid DESC,f.source DESC LIMIT ?""",
            (p.generation, limit),
            target=target, paths=paths,
        )
        for item in data:
            item["path"] = shown(paths, item["origin"], item["path"])
        browser_revision = rows(
            pid, "SELECT coalesce(max(rowid),0) AS revision FROM browser_events"
        )[0]["revision"]
        analysis = rows(
            pid,
            "SELECT k,v FROM meta WHERE k IN ('map_revision','analysis_worker_error')",
        )
        analysis = {row["k"]: row["v"] for row in analysis}
        return {
            "requests": data,
            "sync": status(pid),
            "browser_revision": browser_revision,
            "map_revision": int(analysis.get("map_revision", 0)),
            "analysis_error": analysis.get("analysis_worker_error"),
        }

    @app.post(prefix + "/sync")
    def sync(pid: str):
        engine, reader = engines.get(pid), displays.get(pid)
        if engine is None or reader is None:
            raise HTTPException(404)
        try:
            engine.run(True)
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None
        reader.invalidate()
        return status(pid)

    @app.get(prefix + "/activity/{source}/{fid}")
    def activity_context(pid: str, source: str, fid: int):
        p = project(pid)
        matches = rows(
            pid,
            """SELECT c.request,c.session,s.feature,s.role,s.started,
                  json_extract(c.payload,'$.state') state,
                  json_extract(c.payload,'$.temporal.label') action,
                  json_extract(c.payload,'$.temporal.event_id') action_id
               FROM correlations c JOIN browser_sessions s ON s.id=c.session
               JOIN flows f ON f.gen=? AND f.source=? AND f.fid=? AND f.missing=0
               WHERE json_extract(c.payload,'$.selected.gen')=f.gen
                 AND json_extract(c.payload,'$.selected.source')=f.source
                 AND json_extract(c.payload,'$.selected.fid')=f.fid
               ORDER BY s.started DESC,c.request LIMIT 11""",
            (p.generation, source, fid),
        )
        return {"matches": matches[:10], "more": len(matches) > 10}

    app.include_router(browser_router(project, projects, display, token))
    app.include_router(chrome_router(token, config))
    app.include_router(correlation_router(project, display))
    app.include_router(javascript_router(project, display))
    app.include_router(system_map_router(project, display))
    return app
