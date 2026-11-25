import os

import uvicorn

from .launcher_config import options
from .main import create_app
from .settings import config_location, server_port


def main():
    config, default_port = config_location()
    try:
        if os.environ.get("WEBMAP_SELECT_SCOPE") == "1":
            port = options(config, default_port)["port"]
        else:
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
