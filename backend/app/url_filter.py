"""지도에서 조회할 HTTP 주소 범위를 해석한다."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException, Query

from .settings import origin


def http_parts(value):
    if any(ch.isspace() or ord(ch) < 32 for ch in value) or "\\" in value:
        raise ValueError
    parts = urlsplit(value)
    if not parts.hostname or parts.username is not None or parts.port == 0:
        raise ValueError
    return parts


def approved_origin(value):
    parts = http_parts(value.strip())
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError
    return origin(parts.geturl())


@dataclass(frozen=True)
class Target:
    origin: str | None
    host: str
    prefix: str

    def includes_origin(self, org):
        return bool(org) and (org == self.origin if self.origin else urlsplit(org).hostname == self.host)


def parse_target(target: str = Query("", max_length=2048)):
    value = target.strip()
    if not value:
        return None
    try:
        full = "://" in value
        parts = http_parts(value if full else "//" + value)
        if not full and (parts.port is not None or parts.path not in ("", "/")):
            raise ValueError
        return Target(origin(value) if full else None, parts.hostname, parts.path.rstrip("/"))
    except ValueError:
        raise HTTPException(422, "호스트 또는 http://·https://로 시작하는 주소를 입력하세요.") from None


def bind_target(db, project, paths, target):
    """페이지 분할 전 실제 관찰 경로와 승인된 표시 경로를 비교한다."""
    prefixes = ()
    if target and target.prefix:
        data = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()
        masked = project.masked_path(target.prefix, data[0]) if data else target.prefix
        prefixes = tuple({target.prefix, masked})

    def matches(org, path):
        if target is None:
            return True
        if not target.includes_origin(org):
            return False
        if not prefixes:
            return True
        visible = paths.get((org, path), path) or ""
        return any(
            value == prefix or value.startswith(prefix + "/")
            for value in (path or "", visible) for prefix in prefixes
        )

    db.create_function("webmap_target", 2, matches, deterministic=True)
    return matches
