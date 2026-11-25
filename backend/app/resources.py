"""API 인벤토리에서 제외할 정적 자산을 URL 경로로 판별한다."""

from urllib.parse import unquote

STATIC_SUFFIXES = (
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".svg",
    ".ico",
    ".bmp",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".mp3",
    ".wav",
    ".ogg",
    ".mp4",
    ".webm",
    ".map",
)


def is_static_path(path: str) -> bool:
    return unquote(path).lower().endswith(STATIC_SUFFIXES)
