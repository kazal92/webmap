"""Read the local Chrome server settings, including existing launcher overrides."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .settings import browser_token, server_port


def options_path(config):
    return Path(config).with_suffix(".launcher.json")


def instance_key(config):
    return sha256(str(Path(config).resolve()).encode()).hexdigest()


def read_overrides(config):
    path = options_path(config)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def options(config, default_port):
    overrides = read_overrides(config)
    return {
        "port": overrides.get("port", server_port(config, default_port)),
        "browser_token": overrides.get("browser_token", browser_token(config)),
    }


def save_browser_token(config, token):
    path = options_path(config)
    overrides = read_overrides(config)
    overrides["browser_token"] = token
    handle = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            json.dump(overrides, handle, ensure_ascii=False)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
