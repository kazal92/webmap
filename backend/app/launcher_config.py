"""Python 실행 화면에서 관리하는 로컬 설정."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .settings import browser_token, server_port


def options_path(config):
    return Path(config).with_suffix(".launcher.json")


def instance_key(config):
    return sha256(str(Path(config).resolve()).encode()).hexdigest()


def options(config, default_port):
    path = options_path(config)
    try:
        overrides = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        overrides = {}
    return {
        "port": overrides.get("port", server_port(config, default_port)),
        "gori_executable": overrides.get("gori_executable", ""),
        "interval": overrides.get("interval"),
        "browser_token": overrides.get("browser_token", browser_token(config)),
    }


def update_options(config, values):
    path = options_path(config)
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        current = {}
    current.update(values)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        json.dump(current, handle, ensure_ascii=False)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
