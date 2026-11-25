import os
from pathlib import Path

import uvicorn

from .main import create_app
from .settings import server_port


def main():
    if os.name == "nt":
        local = Path(
            os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        )
        default_config = local / "PentestMap" / "config.toml"
        default_port = 8877
    else:
        default_config = Path.home() / ".local" / "share" / "webmap" / "config.toml"
        default_port = 8765
    config = Path(os.environ.get("WEBMAP_CONFIG") or default_config).expanduser()
    try:
        port = server_port(config, default_port)
        app = create_app(config)
    except FileNotFoundError as error:
        if error.filename != str(config):
            raise
        raise SystemExit(
            f"설정 파일을 찾을 수 없습니다. README에 따라 준비하세요.\n{config}"
        ) from None
    except (TypeError, ValueError) as error:
        raise SystemExit(str(error)) from None
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
