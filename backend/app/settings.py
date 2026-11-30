import os
import socket
import tomllib
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_PORT = 8888
TWO_PART_PUBLIC_SUFFIXES = frozenset({
    "co.kr", "or.kr", "ne.kr", "re.kr", "pe.kr", "go.kr", "ac.kr", "hs.kr", "ms.kr", "es.kr", "sc.kr", "kg.kr",
    "seoul.kr", "busan.kr", "daegu.kr", "incheon.kr", "gwangju.kr", "daejeon.kr", "ulsan.kr", "gyeonggi.kr",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "ad.jp", "ed.jp", "go.jp", "gr.jp", "lg.jp",
    "co.uk", "org.uk", "me.uk", "ac.uk", "gov.uk", "ltd.uk", "plc.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
    "com.tw", "org.tw", "net.tw", "com.hk", "org.hk", "net.hk",
    "com.br", "net.br", "org.br", "co.nz", "net.nz", "org.nz",
    "co.in", "net.in", "org.in", "com.sg", "co.id", "co.th", "com.vn", "com.my", "com.ph", "com.tr", "co.za",
})


def site_domain(hostname):
    host = (hostname or "").strip(".").lower()
    if not host or "." not in host:
        return None
    if host.startswith("[") and host.endswith("]"):
        return None
    try:
        ip_address(host)
        return None
    except ValueError:
        pass
    parts = host.split(".")
    if any(not part for part in parts) or len(parts) < 2:
        return None
    tail = ".".join(parts[-2:])
    if tail in TWO_PART_PUBLIC_SUFFIXES:
        return ".".join(parts[-3:]) if len(parts) >= 3 else None
    return tail


def in_capture_scope(target_origin, scope, scope_mode="origin"):
    if target_origin == scope:
        return True
    if scope_mode != "subdomains":
        return False
    target = urlsplit(target_origin)
    base = urlsplit(scope)
    if target.scheme != base.scheme:
        return False
    base_domain = site_domain(base.hostname)
    return bool(base_domain and site_domain(target.hostname) == base_domain)


def loopback(address):
    try:
        return ip_address(address).is_loopback
    except ValueError:
        return False


def origin(url):
    u = urlsplit(url)
    if u.scheme not in {"http", "https"} or not u.hostname or u.username is not None:
        raise ValueError("HTTP Origin 필요")
    host = u.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    return f"{u.scheme}://{host}:{u.port or (443 if u.scheme == 'https' else 80)}"


def read_config(path):
    return tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))


def config_location():
    if override := os.environ.get("WEBMAP_CONFIG"):
        return Path(override).expanduser(), DEFAULT_PORT
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local").expanduser()
        config = base / "WebMap" / "config.toml"
        legacy = base / "PentestMap" / config.name
        legacy_files = (legacy, legacy.with_suffix(".launcher.json"), legacy.with_name("chrome-map.sqlite3"))
        if not config.is_file() and any(path.is_file() for path in legacy_files):
            config = legacy
    else:
        config = Path.home() / ".local" / "share" / "webmap" / "config.toml"
    return config, DEFAULT_PORT


def server_settings(path):
    server = read_config(path).get("server", {})
    if not isinstance(server, dict):
        raise TypeError("설정의 [server]는 TOML 테이블이어야 합니다.")
    return server


def server_port(path, default=DEFAULT_PORT):
    port = server_settings(path).get("port", default)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("설정의 [server] port는 1~65535 사이의 정수여야 합니다.")
    return port


def listen_host(value):
    if value.lower() == "localhost":
        return "127.0.0.1"
    host = value[1:-1] if value.startswith("[") and value.endswith("]") else value
    try:
        return str(ip_address(host))
    except ValueError:
        try:
            if not host or any(char.isspace() or char in "/?#@[]:%\\" for char in host):
                raise ValueError
            return socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)[0][4][0]
        except (ValueError, OSError):
            raise ValueError("수신할 IP 주소 또는 호스트 이름을 확인하세요.") from None


def listen_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("포트는 1~65535 사이의 정수입니다.")
    return port


def browser_token(path):
    token = server_settings(path).get("browser_token")
    if token is None:
        return ""
    if not isinstance(token, str) or token != token.strip():
        raise ValueError(
            "설정의 [server] browser_token은 앞뒤 공백 없는 문자열이어야 합니다."
        )
    return token
