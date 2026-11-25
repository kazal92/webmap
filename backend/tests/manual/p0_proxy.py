"""WSL 로컬 P0 수동 실측. pytest 기본 실행에서 제외한다."""
import http.client
import json
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

slow_started = threading.Event()
release = threading.Event()


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data=b"", mime="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Site(QuietHandler):
    def do_GET(self):
        if self.path == "/":
            self.reply(200, b"""<button id="go">start</button><script>
go.onclick=async()=>{await fetch('/api/items');await fetch('/api/items',{method:'POST'})};
go.click()</script>""", "text/html")
        elif self.path == "/slow":
            slow_started.set()
            self.reply(200 if release.wait(30) else 504)
        else:
            self.reply(200)

    def do_POST(self):
        self.reply(201)


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run(tmp):
    site = serve(Site)
    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", 0))
        port = port_probe.getsockname()[1]
    origin = f"http://127.0.0.1:{site.server_port}"
    db = f"--db={tmp}/p0.sqlite"

    def gori(*args):
        return subprocess.check_output(["gori", "run", *args, db], text=True, timeout=8)

    def request(method, url):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=35)
        try:
            conn.request(method, url, headers={"Host": urlsplit(url).netloc})
            response = conn.getresponse()
            return response.status, response.read(), response.getheader("Content-Type", "text/plain")
        finally:
            conn.close()

    class BrowserGate(QuietHandler):
        # Chrome의 기본 백그라운드 트래픽은 Gori에 전달하지 않는다.
        def do_GET(self):
            if urlsplit(self.path).netloc != urlsplit(origin).netloc:
                return self.reply(403)
            status, body, mime = request(self.command, self.path)
            self.reply(status, body, mime)

        do_POST = do_GET

    gate = serve(BrowserGate)
    proc = subprocess.Popen(["gori", "run", "capture", db, f"--ca-dir={tmp}/ca",
                             f"--port={port}", "--listen=127.0.0.1", "--for=90s"],
                            stdout=subprocess.DEVNULL)
    browser = None
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("Gori capture 종료")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.1):
                    break
            except OSError:
                time.sleep(.1)
        gori("project", "scope", "add", "--kind=include", "--type=host", "--pattern=127.0.0.1")
        gori("project", "scope", "enable")

        def history(scoped=False):
            return json.loads(gori("history", "--format=json", *(["--in-scope"] if scoped else [])))

        def wait_for(check):
            for _ in range(80):
                rows = history()
                if check(rows):
                    return rows
                time.sleep(.15)
            raise RuntimeError(f"예상 Flow 없음: {summary(rows)}")

        def summary(rows):
            return [[r["id"], r["host"], r["method"], r["target"], r["status"], r["source"], r["state"]] for r in rows]

        browser = subprocess.Popen([
            "/opt/google/chrome/chrome", "--headless", "--disable-dev-shm-usage",
            "--no-sandbox", "--disable-background-networking", "--disable-quic",
            "--disable-component-update", "--no-first-run", f"--user-data-dir={tmp}/chrome",
            f"--proxy-server=127.0.0.1:{gate.server_port}", "--proxy-bypass-list=<-loopback>",
            origin + "/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        wait_for(lambda rs: any(r["method"] == "POST" and urlsplit(r["target"]).path == "/api/items" and r["status"] == 201 for r in rs))
        assert any(r["method"] == "GET" and urlsplit(r["target"]).path == "/api/items" and r["status"] == 200 for r in history())
        assert request("GET", origin.replace("127.0.0.1", "localhost") + "/outside")[0] == 200
        thread = threading.Thread(target=request, args=("GET", origin + "/slow"))
        thread.start()
        assert slow_started.wait(5)
        assert request("GET", origin + "/fast")[0] == 200
        before = wait_for(lambda rs: any(urlsplit(r["target"]).path == "/fast" and r["status"] == 200 for r in rs))
        release.set()
        thread.join(5)
        after = wait_for(lambda rs: any(urlsplit(r["target"]).path == "/slow" and r["status"] == 200 for r in rs))
        scoped = history(True)
        assert any(urlsplit(r["target"]).path == "/outside" for r in after)
        assert {r["id"] for r in scoped} == {r["id"] for r in after if r["host"] == "127.0.0.1"}
        print(json.dumps({"before_release": summary(before), "after_release": summary(after),
                          "in_scope_ids": [r["id"] for r in scoped]}, indent=2))
    finally:
        release.set()
        if browser is not None and browser.poll() is None:
            os.killpg(browser.pid, signal.SIGTERM)
            browser.wait(timeout=10)
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=10)
        for server in (gate, site):
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="webmap-live-") as tmp:
        run(Path(tmp))
