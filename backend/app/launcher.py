"""로컬 서버를 준비하고 프로젝트·사이트 선택 화면을 연다."""

import argparse
import json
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

from .launcher_config import instance_key, options
from .settings import config_location, listen_port, local_bind_host, server_port

ROOT = Path(__file__).resolve().parents[2]


def port_socket(host="127.0.0.1"):
    listener = socket.socket(socket.AF_INET6 if host == "::1" else socket.AF_INET)
    if os.name != "nt":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    return listener


def runtime_python():
    windows = os.name == "nt"
    venv = ROOT / (".venv-win" if windows else ".venv") / "launcher"
    local = venv / ("Scripts/python.exe" if windows else "bin/python")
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


def prepare_config(config, port, host="127.0.0.1"):
    config.parent.mkdir(parents=True, exist_ok=True)
    if config.exists():
        return server_port(config, port)
    with port_socket(host) as listener:
        try:
            listener.bind((host, port))
        except OSError:
            listener.bind((host, 0))
            port = listener.getsockname()[1]
    try:
        with config.open("x", encoding="utf-8") as handle:
            handle.write(f"[server]\nport = {port}\ndiscover_gori = true\n")
    except FileExistsError:
        pass
    return server_port(config, port)


def launch(open_browser, host="127.0.0.1", port=None):
    bind_host = local_bind_host(host)
    port = listen_port(port) if port is not None else None
    config, default = config_location()
    prepare_config(config, default, bind_host)
    setting = options(config, default)
    port = setting["port"] if port is None else port
    url_host = "[::1]" if bind_host == "::1" else host
    base = f"http://{url_host}:{port}"
    url = base + "/start"
    opener = build_opener(ProxyHandler({}))
    with port_socket(bind_host) as listener:
        try:
            listener.bind((bind_host, port))
        except OSError:
            try:
                with opener.open(base + "/api/v1/launcher/status", timeout=2) as reply:
                    same_instance = json.load(reply)["instance"] == instance_key(config)
            except (OSError, ValueError, KeyError):
                same_instance = False
            if not same_instance:
                raise ValueError(f"{base}에 연결할 수 없습니다. 포트 {port}를 사용하는 프로그램을 확인하거나 --port를 바꾸세요.") from None
            print(f"Pentest Map {url}", flush=True)
            if open_browser:
                webbrowser.open(url)
            return 0
    python = runtime_python()
    if not shutil.which(setting["gori_executable"] or "gori"):
        print("Gori를 찾지 못했습니다. 시작 화면의 설정에서 Gori 실행 파일 경로를 확인하세요.", flush=True)
    env = os.environ | {"WEBMAP_CONFIG": str(config.resolve()), "WEBMAP_SELECT_SCOPE": "1",
                        "WEBMAP_LISTEN_HOST": bind_host, "WEBMAP_LISTEN_PORT": str(port)}
    server = subprocess.Popen([str(python), "-B", "-m", "backend.app"], cwd=ROOT, env=env)
    try:
        until = monotonic() + 25
        while monotonic() < until and server.poll() is None:
            try:
                with opener.open(url, timeout=1) as reply:
                    if b'id="chooser"' in reply.read():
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
    parser.add_argument("--host", default="127.0.0.1", help="로컬 수신 주소 (127.0.0.1, localhost, ::1)")
    parser.add_argument("--port", type=int, help="이번 실행에서 사용할 포트")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        return launch(not args.no_browser, args.host, args.port)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
