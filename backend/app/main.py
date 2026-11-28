"""Serve the local Chrome project map."""

import os
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from .chrome_capture import CAPTURE_PREFIX, router as chrome_router
from .launcher_config import instance_key, options
from .settings import config_location, loopback

WRITE_METHODS = {"POST", "PATCH", "DELETE"}


def writable_request(request: Request):
    if request.method == "POST" and request.url.path.startswith(CAPTURE_PREFIX):
        return  # The Chrome router checks the extension origin and registration key.
    if request.method not in WRITE_METHODS:
        return
    if request.headers.get("origin") not in (None, str(request.base_url).rstrip("/")):
        raise HTTPException(403)
    expected = "review" if request.method in {"PATCH", "DELETE"} else "sync"
    if request.headers.get("x-webmap-action") != expected:
        raise HTTPException(403)


def valid_host_header(value, allow_lan):
    try:
        host = urlsplit("//" + value)
        if host.netloc != value or host.username is not None or host.port == 0:
            return False
        if host.hostname == "localhost":
            return True
        address = ip_address(host.hostname)
        return allow_lan or address.is_loopback
    except ValueError:
        return False


def create_app(config=None, *, host="127.0.0.1", port=None):
    default_config, default_port = config_location()
    config = Path(config or default_config).resolve()
    settings = options(config, default_port)
    port = settings["port"] if port is None else port
    override = os.environ.get("WEBMAP_BROWSER_TOKEN")
    token = settings["browser_token"] if override is None else override
    allow_lan = not loopback(host)

    def access(request: Request):
        capture = request.url.path.startswith(CAPTURE_PREFIX)
        if not request.client or ((capture or not allow_lan) and not loopback(request.client.host)):
            raise HTTPException(403)
        writable_request(request)

    app = FastAPI(dependencies=[Depends(access)], docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_api_cache(request, call_next):
        if not valid_host_header(request.headers.get("host", ""), allow_lan):
            return PlainTextResponse("Invalid host header", status_code=400)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def home():
        return RedirectResponse("/chrome-map")

    @app.get("/api/v1/launcher/status")
    def launcher_status():
        return {"instance": instance_key(config), "mode": "chrome", "host": host}

    app.include_router(chrome_router(token, config, host=host, port=port, token_override=override is not None))
    return app
