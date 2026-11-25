"""Windows에서 로컬 지도 서버를 준비하고 지도 화면을 연다."""

import argparse
import os
import shutil
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .settings import config_location, server_port

ROOT = Path(__file__).resolve().parents[2]


def runtime_python():
    venv = ROOT / ".venv-win" / "launcher"
    local = venv / "Scripts" / "python.exe"
    check = (
        "import sys, fastapi, uvicorn, pydantic; "
        "assert sys.version_info >= (3, 12) and hasattr(pydantic.BaseModel, 'model_validate_json')"
    )
    for executable in (local, Path(sys.executable)):
        if executable.is_file() and subprocess.run(
            [str(executable), "-c", check], capture_output=True, timeout=15
        ).returncode == 0:
            return executable
    if not local.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    print("Pentest Map 실행 패키지를 준비합니다.", flush=True)
    subprocess.run(
        [str(local), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
        check=True,
    )
    return local


def prepare_config(config, port):
    config.parent.mkdir(parents=True, exist_ok=True)
    if config.exists():
        return server_port(config, port)
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
    try:
        with config.open("x", encoding="utf-8") as handle:
            handle.write(f"[server]\nport = {port}\ndiscover_gori = true\n")
    except FileExistsError:
        pass
    return server_port(config, port)


def launch(open_browser):
    config, default = config_location()
    port = prepare_config(config, default)
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            raise ValueError(f"포트 {port}에 연결할 수 없습니다. 실행 중인 서버 또는 [server] port를 확인하세요.") from None
    python = runtime_python()
    if not shutil.which("gori"):
        print("Gori를 찾지 못했습니다. gori.exe 설치와 PATH를 확인한 뒤 지도에서 목록을 새로고침하세요.", flush=True)
    env = os.environ | {"WEBMAP_CONFIG": str(config.resolve()), "WEBMAP_DISCOVER_GORI": "1"}
    server = subprocess.Popen([str(python), "-B", "-m", "backend.app"], cwd=ROOT, env=env)
    url = f"http://127.0.0.1:{port}/map"
    opener = build_opener(ProxyHandler({}))
    try:
        until = monotonic() + 25
        while monotonic() < until and server.poll() is None:
            try:
                with opener.open(url, timeout=1) as reply:
                    if b'id="project"' in reply.read():
                        print(f"Pentest Map {url}", flush=True)
                        if open_browser:
                            webbrowser.open(url)
                        return server.wait()
            except (URLError, TimeoutError):
                pass
            sleep(0.2)
        raise ValueError(f"지도 서버 시작에 실패했습니다. 위 메시지와 설정 파일을 확인하세요.\n{config}")
    except KeyboardInterrupt:
        try:
            return server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return 0
    finally:
        if server.poll() is None:
            server.terminate()
            server.wait()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        return launch(not args.no_browser)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
