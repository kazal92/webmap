import hashlib
import hmac
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit


def origin(url):
    u = urlsplit(url)
    if u.scheme not in {"http", "https"} or not u.hostname or u.username is not None:
        raise ValueError("HTTP Origin 필요")
    host = u.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    return f"{u.scheme}://{host}:{u.port or (443 if u.scheme == 'https' else 80)}"


@dataclass(frozen=True)
class Project:
    id: str
    source: Path
    db: Path
    origins: frozenset
    words: frozenset
    sources: frozenset
    interval: int
    reconcile: int
    cap: int
    scan: bool
    generation: int
    groups: dict
    browser_labels: tuple = ()
    correlation_window_ms: int = 2000
    correlation_offset_ms: int = 0
    unmasked_paths: frozenset[str] = frozenset()
    show_raw_paths: bool = True
    gori_executable: str = "gori"

    def path(self, path, secret):
        if path in self.unmasked_paths:
            return path
        return self.masked_path(path, secret)

    def masked_path(self, path, secret):
        return (
            "/".join(
                s
                if not s or unquote(s) in self.words
                else "{masked-"
                + hmac.new(secret.encode(), s.encode(), hashlib.sha256).hexdigest()[:20]
                + "}"
                for s in path.split("/")
            )
            or "/"
        )

    def browser_path(self, path):
        if path in self.unmasked_paths:
            return path
        parts = [
            s
            if not s or (s in self.words and not any(c in s for c in "?#%\\"))
            else "{masked}"
            for s in path.split("/")
        ]
        safe = "/".join(parts) or "/"
        return safe if len(safe) <= 2048 else "/{masked}"

    def candidate(self, path, masked_path):
        parts = masked_path.split("/")
        changed = False
        for i, part in enumerate(path.split("/")):
            value = unquote(part)
            if value in self.words or re.fullmatch(r"(?:19|20)[0-9]{2}", value):
                continue
            if re.fullmatch(
                r"[0-9]+|[a-fA-F0-9]{16,}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}",
                value,
            ):
                parts[i] = "{id}"
                changed = True
        return "/".join(parts) if changed else None

    def key(self, key):
        return key if key in self.words else None


def read_config(path):
    return tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))


def config_location():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        config, port = base / "PentestMap" / "config.toml", 8877
    else:
        config, port = Path.home() / ".local" / "share" / "webmap" / "config.toml", 8765
    return Path(os.environ.get("WEBMAP_CONFIG") or config).expanduser(), port


def server_settings(path):
    server = read_config(path).get("server", {})
    if not isinstance(server, dict):
        raise TypeError("설정의 [server]는 TOML 테이블이어야 합니다.")
    return server


def server_port(path, default=8765):
    port = server_settings(path).get("port", default)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("설정의 [server] port는 1~65535 사이의 정수여야 합니다.")
    return port


def local_bind_host(value):
    if value in {"localhost", "127.0.0.1"}:
        return "127.0.0.1"
    if value in {"::1", "[::1]"}:
        return "::1"
    raise ValueError("호스트는 127.0.0.1, localhost, ::1 중 하나를 지정하세요.")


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


def load(path, *, allow_empty=False):
    file = Path(path).resolve()
    items = read_config(file).get("projects", [])
    projects = {}
    for p in items:
        pid = p["id"]
        if pid in projects or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", pid):
            raise ValueError("프로젝트 ID 오류")
        source = (file.parent / p["gori_db"]).resolve()
        dest = file.parent / "projects" / pid / "map.sqlite3"
        if dest.resolve() == source or source in (
            x.db.resolve() for x in projects.values()
        ):
            raise ValueError("DB 경로 충돌")
        for url in p["origins"]:
            u = urlsplit(url)
            if u.path not in ("", "/") or u.query or u.fragment:
                raise ValueError("origins에는 경로 제외")
        unmasked_paths = p.get("unmasked_paths", [])
        show_raw_paths = p.get("show_raw_paths", True)
        if not isinstance(show_raw_paths, bool):
            raise TypeError("show_raw_paths에는 true 또는 false를 입력하세요.")
        if not isinstance(unmasked_paths, list) or any(
            not isinstance(path, str)
            or len(path) > 2048
            or not re.fullmatch(r"/(?:[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*/?)?", path)
            or {".", ".."} & set(path.split("/"))
            for path in unmasked_paths
        ):
            raise ValueError(
                "unmasked_paths에는 공개 가능한 고정 URL 경로만 입력하세요."
            )
        projects[pid] = Project(
            pid,
            source,
            dest,
            frozenset(map(origin, p["origins"])),
            frozenset(p.get("safe_names", [])),
            frozenset(p.get("sources", ["proxy"])),
            int(p.get("interval", 60)),
            int(p.get("reconcile", 300)),
            int(p.get("max_rows", 64000)),
            bool(p.get("scan_js", False)),
            int(p.get("generation", 1)),
            p.get("route_groups", {}),
            tuple(
                sorted(
                    {
                        s
                        for s in p.get("browser_labels", [])
                        if isinstance(s, str) and 0 < len(s) <= 80
                    }
                )
            ),
            int(p.get("correlation_window_ms", 2000)),
            int(p.get("correlation_offset_ms", 0)),
            frozenset(unmasked_paths),
            show_raw_paths,
        )
        cfg = projects[pid]
        if (
            not cfg.origins
            or min(cfg.interval, cfg.reconcile, cfg.generation) < 1
            or cfg.cap < 1000
            or not 250 <= cfg.correlation_window_ms <= 10000
            or abs(cfg.correlation_offset_ms) > 60000
        ):
            raise ValueError("프로젝트 설정 범위 오류")
    if (not projects and not allow_empty) or {p.db.resolve() for p in projects.values()} & {
        p.source for p in projects.values()
    }:
        raise ValueError("프로젝트 또는 DB 경로 오류")
    return projects
