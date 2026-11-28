import os

import uvicorn

from .launcher_config import options
from .main import create_app
from .settings import config_location, listen_host, listen_port


def main():
    config, default_port = config_location()
    try:
        host = listen_host(os.environ.get("WEBMAP_LISTEN_HOST", "127.0.0.1"))
        explicit_port = os.environ.get("WEBMAP_LISTEN_PORT")
        if explicit_port is not None:
            port = listen_port(explicit_port)
        else:
            port = options(config, default_port)["port"]
        app = create_app(config, host=host, port=port)
    except FileNotFoundError as error:
        if error.filename != str(config):
            raise
        raise SystemExit(
            f"설정 파일을 찾을 수 없습니다. python start.py로 실행하세요.\n{config}"
        ) from None
    except (TypeError, ValueError) as error:
        raise SystemExit(str(error)) from None
    uvicorn.run(app, host=host, port=port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
