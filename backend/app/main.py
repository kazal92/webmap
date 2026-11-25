import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .browser import router as browser_router
from .correlation import router as correlation_router
from .discovery import Discovery
from .javascript import router as javascript_router
from .maintenance import maintenance_tick
from .map_inventory import endpoint_detail
from .path_display import PathDisplay, search_aliases, shown
from .settings import browser_token, load, server_settings
from .store import connect
from .sync import Sync, route_observation
from .system_map import router as system_map_router
from .url_filter import bind_target, parse_target


class ProjectScope(BaseModel):
    origins: list[str] = Field(default_factory=list, max_length=256)


def create_app(config=None, *, automatic=True):
    config = config or os.environ["WEBMAP_CONFIG"]
    token = os.environ.get("WEBMAP_BROWSER_TOKEN")
    if token is None:
        token = browser_token(config)
    discover = os.environ.get("WEBMAP_DISCOVER_GORI") == "1" or server_settings(config).get("discover_gori") is True
    projects = load(config, allow_empty=discover)
    discovery = Discovery(Path(config).resolve().parent, projects.copy())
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
        if request.method in {"POST", "PATCH"} and request.headers.get(
            "origin"
        ) not in (
            None,
            str(request.base_url).rstrip("/"),
        ):
            raise HTTPException(403)
        expected = "review" if request.method == "PATCH" else "sync"
        if (
            request.method in {"POST", "PATCH"}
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
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"]
    )

    @app.middleware("http")
    async def local_api_cache(request, call_next):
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
                    for pid in projects.keys() - discovery.configured.keys():
                        if pid not in sources or projects[pid].source != sources[pid][0] or not sources[pid][0].is_file():
                            retire(pid)
                            projects.pop(pid)
                            engines.pop(pid)
                            displays.pop(pid)
            return {"enabled": discover, "projects": discovery.listing(projects), "error": error}

    @app.post("/api/v1/gori/projects/{pid}/open")
    async def open_gori_project(pid: str, body: ProjectScope):
        async with discovery_lock:
            if not discover or pid in discovery.configured or pid not in discovery.sources:
                raise HTTPException(404, "Gori 프로젝트 목록을 새로고침하세요.")
            try:
                item, scopes = await asyncio.to_thread(discovery.prepare, pid, body.origins)
                if projects.get(pid) != item:
                    engine = await asyncio.to_thread(Sync, item)
                    await asyncio.to_thread(discovery.save, scopes)
                    retire(pid)
                    engines[pid] = engine
                    displays[pid] = PathDisplay(item, engine.gori)
                    projects[pid] = item
                    schedule(engine)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            except OSError:
                raise HTTPException(503, "로컬 프로젝트 설정을 저장할 수 없습니다.") from None
        return {"id": pid}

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
        return endpoint_detail(project(pid), eid, display(pid), target)

    @app.get(prefix + "/changes")
    def changes(pid: str, offset: int = Query(0, ge=0)):
        return rows(
            pid, "SELECT * FROM changes ORDER BY id DESC LIMIT 100 OFFSET ?", (offset,)
        )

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
    app.include_router(correlation_router(project, display))
    app.include_router(javascript_router(project, display))
    app.include_router(system_map_router(project, display))
    return app
