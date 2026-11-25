"""실제 로컬 사이트 → Gori → P1 인수 시험. --serve는 확인용 사이트를 유지한다."""

import argparse
import http.client
import json
import signal
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from p0_proxy import QuietHandler, serve
from app.main import create_app

PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8"><title>상품 조회 시험</title>
<link rel="stylesheet" href="/style.css"><link rel="icon" href="data:,">
<h1>상품 조회 시험</h1><button id="list">목록 열기</button>
<button id="detail" disabled>상세 보기</button><p id="result"></p>
<script>
const list=document.querySelector('#list'), detail=document.querySelector('#detail'), result=document.querySelector('#result');
list.onclick=async()=>{const r=await (await fetch('/api/items?page=1')).json(); result.textContent=r.items[0];detail.disabled=false};
detail.onclick=async()=>{const r=await (await fetch('/api/items/detail?id=7')).json();result.textContent=r.description};
if(location.search==='?auto=1')list.onclick().then(()=>detail.click());
</script></html>"""


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Shop(QuietHandler):
    def do_GET(self):
        routes = {
            "/": ("text/html; charset=utf-8", PAGE),
            "/style.css": ("text/css", "body{font:20px system-ui;margin:3rem}"),
            "/api/items": ("application/json", '{"items":["Demo item"]}'),
            "/api/items/detail": (
                "application/json",
                '{"description":"Item 7 detail"}',
            ),
        }
        data = routes.get(urlsplit(self.path).path)
        self.reply(200, data[1].encode(), data[0]) if data else self.reply(404)


def run(tmp, keep):
    with ExitStack() as stack:

        def start(handler):
            s = serve(handler)
            stack.callback(s.server_close)
            stack.callback(s.shutdown)
            return s

        shop = start(Shop)
        origin = f"http://127.0.0.1:{shop.server_port}"
        proxy_port = port()
        db = f"--db={tmp}/gori.sqlite"
        proxy = subprocess.Popen(
            [
                "gori",
                "run",
                "capture",
                db,
                f"--ca-dir={tmp}/ca",
                "--listen=127.0.0.1",
                f"--port={proxy_port}",
            ],
            stdout=subprocess.DEVNULL,
        )

        def stop():
            if proxy.poll() is None:
                proxy.send_signal(signal.SIGINT)
                proxy.wait(timeout=8)

        stack.callback(stop)
        for _ in range(100):
            if proxy.poll() is not None:
                raise RuntimeError("Gori 종료")
            try:
                with socket.create_connection(("127.0.0.1", proxy_port), 0.2):
                    break
            except OSError:
                time.sleep(0.1)

        def cli(*args):
            return subprocess.check_output(
                ["gori", "run", *args, db], text=True, timeout=8
            )

        cli("project", "scope", "add", "--type=host", "--pattern=127.0.0.1")
        cli("project", "scope", "enable")

        class Gateway(QuietHandler):
            def do_GET(self):
                # 전달 대상과 경로를 고정해 브라우저가 프록시 설정 없이 시험할 수 있다.
                if self.path not in {
                    "/",
                    "/?auto=1",
                    "/style.css",
                    "/api/items?page=1",
                    "/api/items/detail?id=7",
                }:
                    return self.reply(404)
                c = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=8)
                try:
                    c.request(
                        "GET",
                        origin + self.path,
                        headers={"Host": urlsplit(origin).netloc},
                    )
                    r = c.getresponse()
                    self.reply(
                        r.status, r.read(), r.getheader("Content-Type", "text/plain")
                    )
                finally:
                    c.close()

        gateway = start(Gateway)
        site = f"http://127.0.0.1:{gateway.server_port}"
        config = tmp / "config.toml"
        config.write_text(
            f'[[projects]]\nid="shop"\ngori_db="{tmp}/gori.sqlite"\norigins=["{origin}"]\nsafe_names=["api","items","detail","page","id"]\ninterval=1\n'
        )
        apiport = port()
        app = uvicorn.Server(
            uvicorn.Config(
                create_app(config), host="127.0.0.1", port=apiport, access_log=False
            )
        )
        worker = threading.Thread(target=app.run, daemon=True)
        worker.start()

        def end():
            app.should_exit = True
            worker.join(10)

        stack.callback(end)

        def api(path):
            c = http.client.HTTPConnection("127.0.0.1", apiport, timeout=5)
            try:
                c.request("GET", "/api/v1/projects/shop/" + path)
                r = c.getresponse()
                assert r.status == 200
                return json.loads(r.read())
            finally:
                c.close()

        for cycle in (1, 2):
            browser = subprocess.run(
                [
                    "/opt/google/chrome/chrome",
                    "--headless",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-background-networking",
                    "--proxy-server=http://127.0.0.1:1",
                    "--proxy-bypass-list=127.0.0.1",
                    f"--user-data-dir={tmp}/chrome{cycle}",
                    "--virtual-time-budget=3000",
                    "--dump-dom",
                    site + "/?auto=1",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            assert '<p id="result">Item 7 detail</p>' in browser.stdout
            history = json.loads(cli("history", "--in-scope", "--format=json"))

            def path(r):
                return urlsplit(r["url"]).path

            raw = {
                (r["id"], r["method"], path(r), r["status"])
                for r in history
                if path(r).startswith("/api/") and r["source"] == "proxy"
            }
            assert (
                len(raw) == cycle * 2
                and sum(path(r) == "/style.css" for r in history) == cycle
            )
            for _ in range(60):
                rows = api("endpoints")
                ids = [r for r in rows if r["path"].startswith("/api/")]
                seen = set()
                keys = set()
                for row in ids:
                    detail = api(f"endpoints/{row['id']}")
                    seen.update(
                        (r["fid"], row["method"], row["path"], r["status"])
                        for r in detail["recent_evidence"]
                    )
                    keys.update(p["name"] for p in detail["parameters"])
                if seen == raw:
                    break
                time.sleep(0.2)
            assert seen == raw and len(ids) == 2 and keys == {"page", "id"}
            assert all("style.css" not in r["path"] for r in rows)
            assert api("summary")["observations"] == 3 * cycle
            changes = api("changes")
            if cycle == 1:
                first_changes = changes
            else:
                assert changes == first_changes
            print(
                f"{cycle}회: API {len(ids)}개, API 관찰 {len(seen)}건, CSS 원본 {cycle}건 / P1 0건, 변경 {len(changes)}건",
                flush=True,
            )
        print(
            f"시험 사이트 {site}/   시험 대시보드 http://127.0.0.1:{apiport}/",
            flush=True,
        )
        if keep:
            threading.Event().wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    with tempfile.TemporaryDirectory(prefix="webmap-shop-") as directory:
        run(Path(directory), parser.parse_args().serve)
