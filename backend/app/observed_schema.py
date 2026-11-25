"""Gori OpenAPI 표본에서 허용된 구조만 보관한다."""

import json
import re
from datetime import UTC, datetime

from .resources import is_static_path
from .settings import origin
from .store import bump

METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
TYPES = {"object", "array", "string", "boolean", "number", "integer", "null"}
TEMPLATE = re.compile(r"\{[^/{}]+\}")


def shape(project, schema, depth=0):
    if not isinstance(schema, dict) or depth >= 5:
        return {}
    result = {}
    if isinstance(schema.get("type"), str) and schema["type"] in TYPES:
        result["type"] = schema["type"]
    if isinstance(schema.get("properties"), dict):
        result["properties"] = {
            name: shape(project, value, depth + 1)
            for name, value in list(schema["properties"].items())[:80]
            if project.key(name)
        }
        omitted = len(schema["properties"]) - len(result["properties"])
        if omitted:
            result["other_properties"] = omitted
    if "items" in schema:
        result["items"] = shape(project, schema["items"], depth + 1)
    return result


def content_shape(project, obj):
    if not isinstance(obj, dict) or not isinstance(obj.get("content"), dict):
        return {}
    return {
        media: shape(project, value.get("schema"))
        for media, value in obj["content"].items()
        if media
        in {
            "application/json",
            "application/x-www-form-urlencoded",
            "multipart/form-data",
            "text/plain",
        }
        and isinstance(value, dict)
    }


def sample(project, operation):
    params = operation.get("parameters")
    responses = operation.get("responses")
    return {
        "parameters": [
            {
                "name": obj["name"],
                "location": obj["in"],
                "shape": shape(project, obj.get("schema")),
            }
            for obj in (params[:80] if isinstance(params, list) else ())
            if isinstance(obj, dict)
            and isinstance(obj.get("name"), str)
            and project.key(obj["name"])
            and obj.get("in") in ("path", "query", "header", "cookie")
        ],
        "request": content_shape(project, operation.get("requestBody")),
        "responses": {
            status: content_shape(project, value)
            for status, value in responses.items()
            if isinstance(status, str) and re.fullmatch(r"[1-5][0-9]{2}", status)
        }
        if isinstance(responses, dict)
        else {},
    }


def update_samples(db, project, secret, export):
    if not isinstance(export, dict) or not isinstance(export.get("paths"), dict):
        return
    origins = set()
    for server in export.get("servers", []):
        try:
            org = origin(server.get("url"))
        except (ValueError, AttributeError, TypeError):
            continue
        if org in project.origins:
            origins.add(org)
    # Gori 내보내기는 한 Origin의 표본만 명확히 대조할 수 있다.
    org = next(iter(origins)) if len(origins) == 1 else None
    snapshot = {}
    for path, item in export["paths"].items() if org else ():
        if (
            not isinstance(item, dict)
            or not path.startswith("/")
            or is_static_path(path)
        ):
            continue
        template = bool(TEMPLATE.search(path))
        key = (
            "/".join(
                "{id}"
                if TEMPLATE.fullmatch(part)
                else project.path("/" + part, secret)[1:]
                for part in path.split("/")
            )
            if template
            else project.path(path, secret)
        )
        for method, operation in item.items():
            if method in METHODS and isinstance(operation, dict):
                snapshot.setdefault(
                    (org, method.upper(), key, "TEMPLATE" if template else "EXACT"),
                    json.dumps(sample(project, operation), sort_keys=True),
                )
    previous = {
        tuple(row)[:4]: json.dumps(json.loads(row["payload"]), sort_keys=True)
        for row in db.execute(
            "SELECT origin,method,path,match,payload FROM api_schema_samples WHERE gen=?",
            (project.generation,),
        )
    }
    if previous == snapshot:
        return
    db.execute("DELETE FROM api_schema_samples WHERE gen=?", (project.generation,))
    captured = datetime.now(UTC).isoformat()
    db.executemany(
        "INSERT INTO api_schema_samples VALUES(?,?,?,?,?,?,?)",
        [
            (project.generation, *key, payload, captured)
            for key, payload in snapshot.items()
        ],
    )
    bump(db, "map_revision")


def api_sample(db, project, org, path, method):
    row = db.execute(
        """SELECT s.match,s.payload,s.captured FROM api_schema_samples s
        WHERE s.gen=? AND s.origin=? AND s.method=? AND (
          (s.match='EXACT' AND s.path=?) OR (s.match='TEMPLATE' AND s.path IN (
            SELECT c.pattern FROM endpoints e JOIN route_candidates c ON c.ep=e.id
            WHERE e.origin=? AND e.method=? AND e.path=?
          ))) ORDER BY s.match LIMIT 1""",
        (project.generation, org, method, path, org, method, path),
    ).fetchone()
    return dict(row) | {"payload": json.loads(row["payload"])} if row else None
