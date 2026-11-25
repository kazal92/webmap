"""같은 호스트, 다른 포트의 로컬 HTTPS 요청을 실제 Gori로 비교한다."""
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path

from p0_proxy import QuietHandler


class LocalSite(QuietHandler):
    def do_GET(self):
        self.reply(200, b"p0-local")


def probe(tmp):
    cert, key = tmp / "site.pem", tmp / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "1", "-subj", "/CN=localhost", "-addext",
                    "subjectAltName=DNS:localhost", "-keyout", key, "-out", cert],
                   check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    env = {**os.environ, "GORI_HOME": str(tmp / "gori")}
    db = f"--db={tmp}/test.sqlite"
    with ExitStack() as stack:
        origins = []
        for _ in range(2):
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), LocalSite))
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            origins.append(f"https://localhost:{server.server_port}")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ca = tmp / "ca"
        proc = subprocess.Popen(["gori", "run", "capture", db, f"--ca-dir={ca}",
                                 f"--port={port}", "--listen=127.0.0.1", "--for=45s",
                                 "--insecure-upstream"], env=env, stdout=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("프록시 시작 실패")
                if (ca / "root.crt.pem").exists():
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.1):
                            break
                    except OSError:
                        pass
                time.sleep(.05)
            for origin in origins:
                body = subprocess.check_output(["curl", "-qfsS", "--max-time", "6",
                        "--noproxy", "", "--proxy", f"http://127.0.0.1:{port}", "--cacert",
                        ca / "root.crt.pem", origin + "/items"], text=True)
                assert body == "p0-local"

            def cli(*args):
                return subprocess.check_output(["gori", "run", *args, db], env=env, text=True, timeout=5)

            def urls(*flags):
                rows = json.loads(cli("history", "--format=json", *flags))
                return sorted(r["url"] for r in rows if r["source"] == "proxy" and r["status"] == 200)

            expected = sorted(origin + "/items" for origin in origins)
            for _ in range(50):
                if urls() == expected:
                    break
                time.sleep(.1)
            assert urls() == expected
            rule = json.loads(cli("project", "scope", "add", "--type=host", "--pattern=localhost", "--json"))
            cli("project", "scope", "enable")
            host_urls = urls("--in-scope")
            assert host_urls == expected
            cli("project", "scope", "delete", str(rule["id"]))
            cli("project", "scope", "add", "--type=regex", "--pattern=^" + re.escape(origins[0]) + "/")
            regex_urls = urls("--in-scope")
            print(json.dumps(dict(history=expected, host_scope=host_urls, origin_regex=regex_urls,
                                  intended_origin=origins[0]), indent=2))
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=8)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="webmap-tls-") as tmp:
        probe(Path(tmp))
