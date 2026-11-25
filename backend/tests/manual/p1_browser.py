"""합성 Gori DB와 임시 localhost 웹 서버에서 브라우저 자동 갱신 확인."""

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]

with tempfile.TemporaryDirectory(prefix="webmap-ui-") as tmp, socket.socket() as sock:
    folder = Path(tmp)
    source = folder / "gori.sqlite"
    subprocess.run(
        ["gori", "run", "import", f"--db={source}", "--urls=-"],
        input="https://p0.invalid/first\n",
        text=True,
        check=True,
        capture_output=True,
    )
    config = folder / "config.toml"
    config.write_text(
        (ROOT / "config.example.toml")
        .read_text()
        .replace("/absolute/path/to/gori-project.sqlite", str(source))
        .replace('["proxy"]', '["import"]')
        .replace("interval = 60", "interval = 1")
        .replace('"category"', '"category","first","second"')
    )
    env = dict(
        os.environ,
        WEBMAP_CONFIG=str(config),
    )
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--fd",
            str(sock.fileno()),
            "--no-access-log",
        ],
        env=env,
        pass_fds=(sock.fileno(),),
    )
    try:
        with httpx.Client(trust_env=False) as client:
            for _ in range(50):
                try:
                    if client.get(url).status_code == 200:
                        break
                except httpx.ConnectError:
                    time.sleep(0.1)
        subprocess.run(
            ["node", str(Path(__file__).with_suffix(".cjs")), url, tmp, str(source)],
            env=env,
            timeout=35,
            check=True,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=10)
