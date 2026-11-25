"""Gori 구조 표본과 HTTP 관찰을 허용 Origin 안에서 대조한다."""

from urllib.parse import urlsplit

from .resources import is_static_path
from .settings import origin


def comparison(db, project, secret, sitemap, export):
    observed = set(map(tuple, db.execute("SELECT origin,method,path FROM endpoints")))

    def allowed(value):
        try:
            value = origin(value)
        except (TypeError, ValueError, AttributeError):
            return None
        return value if value in project.origins else None

    trees = set()
    for root in sitemap:
        org = allowed(root.get("origin"))
        if not org:
            continue
        nodes = list(root.get("children", []))
        while nodes:
            node = nodes.pop()
            nodes.extend(node.get("children", []))
            if node.get("path"):
                raw_path = urlsplit(node["path"]).path
                if is_static_path(raw_path):
                    continue
                path = project.path(raw_path, secret)
                trees.update((org, method, path) for method in node.get("methods", []))
    message = f"Sitemap 표본 {len(trees)}개 중 HTTP 경로·Method 일치 {len(trees & observed)}개"
    if export is None:
        return message + ", OpenAPI 조회 실패"
    operations = set()
    for server in export.get("servers", []):
        org = allowed(server.get("url"))
        if org:
            for path, item in export["paths"].items():
                if is_static_path(path):
                    continue
                for method in item:
                    if method in {
                        "get",
                        "post",
                        "put",
                        "patch",
                        "delete",
                        "head",
                        "options",
                        "trace",
                    }:
                        operations.add(
                            (org, method.upper(), project.path(path, secret))
                        )
    return (
        message
        + f", OpenAPI 표본 {len(operations)}개 중 일치 {len(operations & observed)}개 (템플릿 경로는 다를 수 있음)"
    )
