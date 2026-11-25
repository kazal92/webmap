"""WSL Chrome P2 인수 시험과 직접 탐색용 로컬 환경."""

import argparse
import os
import secrets
from pathlib import Path

import uvicorn
from app.main import create_app
from fastapi import FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)

ROOT = Path(__file__).resolve().parents[3]
LOCAL = ROOT / ".p2-local"
PORT = 8766
ORIGIN = f"http://127.0.0.1:{PORT}"
PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8"><title>P2 상품 테스트</title>
<style>body{font:18px system-ui;max-width:720px;margin:4rem auto}button,input{padding:.6rem}</style>
<h1>상품 조회 시험</h1><p><a href="/browser" target="_blank">탐색 타임라인 열기</a></p>
<button id="list">목록 열기</button><button id="detail" disabled>상세 보기</button>
<button id="spa">탭 이동</button> <button id="redirect">리다이렉트 시험</button>
<iframe title="하위 화면" src="/frame"></iframe><button id="private">P2_PRIVATE_LABEL</button>
<p id="listing"></p><label>합성 입력값 <input id="sample" type="password" value="P2_PRIVATE_INPUT"></label>
<dialog id="modal" aria-label="상품 상세"><p id="description"></p><button id="close">닫기</button></dialog>
<script>
const el=id=>document.getElementById(id);
el('list').onclick=async()=>{
  document.cookie='example=P2_PRIVATE_COOKIE; Path=/';
  const r=await fetch('/api/items?page=P2_PRIVATE_QUERY', {headers:{Authorization:'Bearer P2_PRIVATE_AUTH'}});
  el('listing').textContent=(await r.json()).items[0];
  el('detail').disabled=false;
};
el('detail').onclick=async()=>{
  const chunk=await import('/detail-chunk.js');
  el('description').textContent=await chunk.detail();
  el('modal').showModal();
};
el('close').onclick=()=>el('modal').close();
el('redirect').onclick=()=>fetch('/api/redirect');
el('spa').onclick=()=>history.pushState({}, '', '/shop');
</script></html>"""


def demo(audit=False):
    LOCAL.mkdir(mode=0o700, exist_ok=True)
    keyfile = LOCAL / "pairing-key"
    if not keyfile.exists():
        fd = os.open(keyfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_urlsafe(32))
    os.environ["WEBMAP_BROWSER_TOKEN"] = keyfile.read_text().strip()
    config = LOCAL / "site-v2" / "p2.toml"
    config.parent.mkdir(exist_ok=True)
    config.write_text(f'''[[projects]]
id = "shop"
gori_db = "unused.sqlite"
origins = ["{ORIGIN}"]
safe_names = ["api","items","detail","page","id","shop","detail-chunk.js","frame","redirect"]
browser_labels = ["상품 조회","목록 열기","상세 보기","상품 상세","닫기","탭 이동","리다이렉트 시험","하위 버튼"]
''')
    dashboard = create_app(config, automatic=False)
    if audit:

        @dashboard.middleware("http")
        async def simulate_unacknowledged_commit(request: Request, call_next):
            result = await call_next(request)
            if (
                request.url.path == "/api/v1/ingest/browser/events"
                and result.status_code == 200
                and (LOCAL / "hold-ack").exists()
            ):
                return Response(status_code=503)
            return result

    site = product_site()
    site.mount("/", dashboard)
    return site


def product_site(map_demo=False):
    site = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @site.get("/shop")
    def page():
        return HTMLResponse(PAGE)

    @site.get("/api/items")
    def items():
        return {"items": ["Demo item"], "body": "P2_PRIVATE_BODY"}

    @site.get("/frame")
    def frame():
        return HTMLResponse(
            '<meta charset="utf-8"><button id="leaf">하위 버튼</button>'
        )

    @site.get("/api/redirect")
    def redirect():
        return RedirectResponse("/api/items")

    @site.post("/api/items/detail")
    def detail():
        return {"description": "Item 7 detail"}

    if map_demo:

        @site.api_route("/api/items/export", methods=["GET", "POST"])
        def export_items():
            return {"items": ["Demo item"]}

        @site.get("/api/items/latest")
        def latest_items():
            return {"items": ["Recent item"]}

        @site.get("/api/catalog/overview")
        def catalog_overview():
            return {"items": ["Sample product"]}

        @site.post("/api/catalog/{item_id}")
        def catalog_item(item_id: int):
            return {"id": item_id, "label": "Sample product"}

    @site.get("/detail-chunk.js")
    def chunk():
        return PlainTextResponse(
            "export async function detail(){return (await (await fetch('/api/items/detail?id=7',{method:'POST',body:'P2_PRIVATE_REQUEST_BODY'})).json()).description}"
            + (
                "\nexport function exportItems(){return fetch('/api/items/export',{method:'GET'})}"
                "\nconst clientSecret = 'SYNTHETIC_REVIEW_SECRET_ONLY';"
                if map_demo
                else ""
            ),
            media_type="text/javascript",
        )

    return site


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit", action="store_true")
    uvicorn.run(
        demo(parser.parse_args().audit), host="127.0.0.1", port=PORT, access_log=False
    )
