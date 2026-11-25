"""로컬 상품 사이트 → 실제 Chrome 확장/Gori → P3 대조 시험."""

import argparse
import http.client
import json
import os
import shutil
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
from app.main import create_app
from p0_proxy import QuietHandler, serve
from p2_site import product_site

ROOT = Path(__file__).resolve().parents[3]
SITE, UI, DEBUG = 8767, 8768, 9231


def wait_port(p):
    for _ in range(80):
        try:
            with socket.create_connection(("127.0.0.1", p), 0.2):
                return
        except OSError:
            time.sleep(0.15)
    raise RuntimeError(f"로컬 포트 시작 실패: {p}")


def available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(tmp, chrome, keep, map_demo=False, sitemap_demo=False):
    site_port, ui_port, debug_port = (
        (8771, 8770, 9232) if map_demo or sitemap_demo else (SITE, UI, DEBUG)
    )
    origin = f"http://127.0.0.1:{site_port}"
    dashboard = f"http://127.0.0.1:{ui_port}"
    with ExitStack() as stack:

        def start(*args, **kwargs):
            proc = subprocess.Popen(args, **kwargs)

            def stop():
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.terminate()

            stack.callback(stop)
            return proc

        def uv(app, port):
            server = uvicorn.Server(
                uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False)
            )
            worker = threading.Thread(target=server.run, daemon=True)
            worker.start()

            def stop():
                server.should_exit = True
                worker.join(8)

            stack.callback(stop)
            wait_port(port)

        uv(product_site(map_demo or sitemap_demo), site_port)
        source = tmp / "gori.sqlite"
        proxy_port = available_port()
        start(
            "gori",
            "run",
            "capture",
            f"--db={source}",
            f"--ca-dir={tmp}/ca",
            "--listen=127.0.0.1",
            f"--port={proxy_port}",
            stdout=subprocess.DEVNULL,
        )
        wait_port(proxy_port)
        subprocess.run(
            [
                "gori",
                "run",
                "project",
                "scope",
                "add",
                f"--db={source}",
                "--type=host",
                "--pattern=127.0.0.1",
            ],
            check=True,
            capture_output=True,
        )

        class Gateway(QuietHandler):
            def forward(self):
                # 고정된 로컬 시험 Origin만 Gori로 전달한다.
                u = urlsplit(self.path)
                if f"{u.scheme}://{u.netloc}" != origin:
                    return self.reply(403)
                length = int(self.headers.get("Content-Length", 0))
                if length > 4096:
                    return self.reply(413)
                conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=8)
                try:
                    conn.request(
                        self.command,
                        self.path,
                        self.rfile.read(length),
                        {
                            "Host": u.netloc,
                            "Content-Type": self.headers.get(
                                "Content-Type", "text/plain"
                            ),
                        },
                    )
                    result = conn.getresponse()
                    self.send_response(result.status)
                    for k, v in result.getheaders():
                        if k.lower() in {"content-type", "location"}:
                            self.send_header(k, v)
                    data = result.read()
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    conn.close()

            do_GET = do_POST = forward

        gate = serve(Gateway)
        stack.callback(gate.server_close)
        stack.callback(gate.shutdown)
        config = tmp / "p3.toml"
        config.write_text(f'''[[projects]]
id="shop"
gori_db="{source}"
origins=["{origin}"]
safe_names=["api","items","detail","page","id","shop","detail-chunk.js","frame","redirect","export","latest","catalog","overview","label"]
browser_labels=["상품 조회","목록 열기","상세 보기","상품 상세","닫기","탭 이동"]
interval=1
reconcile=2
''')
        os.environ["WEBMAP_BROWSER_TOKEN"] = __import__("secrets").token_urlsafe(32)
        uv(create_app(config), ui_port)
        chromium = start(
            chrome,
            "--headless",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-background-networking",
            "--no-first-run",
            f"--remote-debugging-port={debug_port}",
            f"--proxy-server=http://127.0.0.1:{gate.server_port}",
            f"--proxy-bypass-list=<-loopback>;127.0.0.1:{ui_port}",
            f"--user-data-dir={tmp}/chrome",
            *([] if sitemap_demo else [f"--load-extension={ROOT}/browser-extension"]),
            origin + "/shop",
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        wait_port(debug_port)
        if chromium.poll() is not None:
            raise RuntimeError("Chrome 시작 실패")
        stage = "sitemap" if sitemap_demo else "p5" if map_demo else "p3"
        logs = subprocess.check_output(
            ["node", str(Path(__file__).with_suffix(".cjs"))],
            text=True,
            env={
                **os.environ,
                "WEBMAP_DEMO_SITE": origin,
                "WEBMAP_DEMO_UI": dashboard,
                "WEBMAP_DEMO_DEBUG": f"http://127.0.0.1:{debug_port}",
                "WEBMAP_DEMO_STAGE": stage.upper(),
            },
            timeout=90,
        )
        data = json.loads(logs)
        (ROOT / ".p2-local").mkdir(exist_ok=True)
        (ROOT / ".p2-local" / f"{stage}-result.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2)
        )
        print(logs, flush=True)
        screen = "/map" if map_demo or sitemap_demo else "/correlations"
        print(f"시험 사이트 {origin}/shop · 대시보드 {dashboard}{screen}", flush=True)
        if keep:
            threading.Event().wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--chrome",
        default=shutil.which("chrome")
        or "/tmp/webmap-p2-cft-linux/chrome-linux64/chrome",
    )
    parser.add_argument("--serve", action="store_true")
    stage = parser.add_mutually_exclusive_group()
    stage.add_argument("--p5", action="store_true")
    stage.add_argument("--sitemap", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(
        prefix="webmap-sitemap-"
        if args.sitemap
        else "webmap-p5-"
        if args.p5
        else "webmap-p3-"
    ) as folder:
        run(Path(folder), args.chrome, args.serve, args.p5, args.sitemap)
