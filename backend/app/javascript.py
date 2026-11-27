"""캡처된 JS의 AST 근거를 분석하고 프로젝트 DB에 정제된 결과만 저장한다."""

import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from .gori import Gori
from .path_display import shown
from .resources import is_static_path
from .sensitive_hints import scan as sensitive_hints
from .settings import origin
from .store import bump, connect

FILE = Path(__file__).with_name("js-analysis.cjs")
VERSION = "p4-review-" + hashlib.sha256(FILE.read_bytes()).hexdigest()[:12]
JS_LIMIT = 512 * 1024
MAP_LIMIT = 1024 * 1024
SOURCE_MAP = re.compile(r"(?m)//[#@]\s*sourceMappingURL=([^\s]+)[ \t]*$")


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def checked_body(capture, limit):
    body = capture.get("response", {}).get("body", {})
    if body.get("truncated") or body.get("size", 0) > limit:
        return "TRUNCATED", None
    text = body.get("text")
    if body.get("encoding") != "text" or not isinstance(text, str):
        return "UNAVAILABLE", None
    if len(text.encode()) > limit:
        return "TRUNCATED", None
    return "OK", text


def captured_map(gori, p, url, text, source_kind):
    urls = SOURCE_MAP.findall(text)
    if not urls:
        return None, None, "NO_MAP"
    candidate = urldefrag(urljoin(url, urls[-1]))[0]
    try:
        local = origin(candidate) in p.origins
        path = urlsplit(candidate).path
    except ValueError:
        local = False
    if not local or not re.fullmatch(r"/[A-Za-z0-9_./%~-]{1,500}\.map", path):
        return None, None, "MAP_UNAVAILABLE"
    try:
        exact = [
            r
            for r in gori.sourcemap_candidates(path)
            if r.get("source") == source_kind
            and r.get("status") == 200
            and r.get("url") == candidate
        ]
        if not exact:
            return None, None, "MAP_UNAVAILABLE"
        versions = {}
        for row in exact[:5]:
            fid = row["id"]
            capture = gori.javascript_capture(fid, MAP_LIMIT)
            info = capture.get("flow", {})
            if (
                info.get("url") != candidate
                or info.get("source") != source_kind
                or info.get("id") != fid
            ):
                return None, None, "MAP_UNAVAILABLE"
            state, raw = checked_body(capture, MAP_LIMIT)
            if state != "OK":
                return None, fid, "MAP_" + state
            versions[sha(raw)] = (fid, raw)
        if len(exact) > 5 or len(versions) != 1:
            return None, None, "MAP_AMBIGUOUS"
        fid, raw = next(iter(versions.values()))
        data = json.loads(raw)
        if (
            data.get("version") != 3
            or not isinstance(data.get("mappings"), str)
            or not isinstance(data.get("sources"), list)
        ):
            return None, fid, "MAP_INVALID"
        target = data.get("file")
        if (
            target
            and target.rsplit("/", 1)[-1] != urlsplit(url).path.rsplit("/", 1)[-1]
        ):
            return None, fid, "MAP_INVALID"
        # 매핑에 소스 본문이나 원본 이름 목록(names)은 필요하지 않다.
        return (
            {k: data[k] for k in ("version", "sources", "mappings")}
            | {"names": data.get("names", [])},
            fid,
            "CAPTURED_MAP",
        )
    except (AttributeError, ValueError, TypeError, RuntimeError):
        return None, None, "MAP_INVALID"


def parser(text, source_map, *, strings=False, position=None):
    payload = {"text": text, "map": source_map, "strings": strings}
    if position is not None:
        payload["position"] = position
    try:
        result = subprocess.run(
            ["node", "--max-old-space-size=192", str(FILE)],
            input=json.dumps(payload),
            encoding="utf-8",
            capture_output=True,
            timeout=12,
            check=True,
        )
        return json.loads(result.stdout)
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"status": "ANALYZER_ERROR"}


def clean_location(row):
    result = {"line": row["line"], "column": row["column"]}
    if mapped := row.get("original"):
        # 소스 경로·쿼리 대신 매핑된 파일의 이름만 보존한다.
        filename = (
            mapped["file"]
            .split("?", 1)[0]
            .split("#", 1)[0]
            .replace("\\", "/")
            .rsplit("/", 1)[-1]
        )
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", filename):
            result["original"] = {
                "file": filename,
                "line": mapped["line"],
                "column": mapped["column"],
            }
    return result


def safe_target(project, secret, asset_url, row):
    target = row.get("target")
    if not target or len(target) > 2048:
        return None, None, "DYNAMIC_UNRESOLVED"
    base = row.get("base")
    try:
        if base:
            if "{dynamic}" in base or not base.startswith(("http://", "https://", "/")):
                return None, None, "DYNAMIC_UNRESOLVED"
            absolute = (
                target
                if target.startswith(("http://", "https://", "//"))
                else urljoin(asset_url, base.rstrip("/") + "/" + target.lstrip("/"))
            )
        else:
            if not target.startswith(("http://", "https://", "/")):
                return None, None, "DYNAMIC_UNRESOLVED"
            absolute = urljoin(asset_url, target)
        parsed = urlsplit(absolute)
        org = origin(absolute)
        if org not in project.origins or not parsed.path.startswith("/"):
            return None, None, "OUT_OF_SCOPE"
    except ValueError:
        return None, None, "DYNAMIC_UNRESOLVED"
    dynamic = row["dynamic"] or "{dynamic}" in parsed.path
    if is_static_path(parsed.path):
        return None, None, "STATIC_RESOURCE"
    if dynamic:
        parts = [
            (
                "{dynamic}"
                if "{dynamic}" in token
                else project.path("/" + token, secret)[1:]
            )
            for token in parsed.path.split("/")
        ]
        return org, "/".join(parts), "DYNAMIC_UNRESOLVED"
    kind = {"comment": "COMMENT_ONLY", "navigation": "NAVIGATION"}.get(
        row["library"], "STATIC_REFERENCE"
    )
    return org, project.path(parsed.path, secret), kind


def sanitize(project, secret, url, output, map_status):
    calls = []
    for row in output.get("calls", []):
        org, path, status = safe_target(project, secret, url, row)
        calls.append(
            {
                "origin": org,
                "path": path,
                "state": status,
                "library": row["library"],
                "function": row["function"],
                "method": row["method"],
                **clean_location(row),
            }
        )
    functions = []
    for row in output.get("functions", []):
        function = (
            row["name"]
            if re.fullmatch(r"[A-Za-z_$][\w$]{0,79}", row["name"], re.ASCII)
            else "(anonymous)"
        )
        functions.append({"id": row["id"], "name": function, **clean_location(row)})
    edges = [
        {"from": row["from"], "to": row["to"], **clean_location(row)}
        for row in output.get("edges", [])
    ]
    return {
        "functions": functions,
        "edges": edges,
        "hints": [
            {"kind": h["kind"], "function": h.get("function"), **clean_location(h)}
            for h in output.get("hints", [])
        ],
        "calls": calls,
        "map_status": map_status,
    }


def asset_query():
    return """SELECT f.gen,f.source,f.fid,f.stamp,e.origin,e.path, a.status,
        a.map_fid,c.digest,c.version,a.cache_key
        FROM flows f JOIN endpoints e ON e.id=f.ep
        LEFT JOIN js_analysis_flows a USING(gen,source,fid)
        LEFT JOIN js_analysis_cache c ON c.key=a.cache_key
        WHERE f.gen=? AND f.missing=0 AND f.pending=0
        AND (f.media IN ('text/javascript','application/javascript') OR f.media IN ('application/ecmascript','text/ecmascript'))"""


def analyze(p, source, fid, gori=None):
    gori = gori or Gori(p)
    with connect(p) as db:
        asset = db.execute(
            asset_query() + " AND f.source=? AND f.fid=?", (p.generation, source, fid)
        ).fetchone()
        if not asset:
            raise HTTPException(404, "현재 프로젝트에서 확보한 JavaScript가 아닙니다.")
        secret = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()[0]
        fingerprint = p.source.stat() if p.source.exists() else None
        previous = db.execute("SELECT v FROM meta WHERE k='file'").fetchone()
        if previous and (
            not fingerprint
            or previous[0] != f"{fingerprint.st_dev}:{fingerprint.st_ino}"
        ):
            raise HTTPException(409, "Gori 원본 교체를 먼저 확인하세요.")
        state, key, map_fid, cached = "UNAVAILABLE", None, None, False
        try:
            capture = gori.javascript_capture(fid, JS_LIMIT)
        except RuntimeError:
            capture = {}
        if capture:
            info = capture.get("flow", {})
            url = info.get("url", "")
            try:
                same = (
                    info.get("id") == fid
                    and info.get("source") == source
                    and origin(url) == asset["origin"]
                    and p.path(urlsplit(url).path, secret) == asset["path"]
                    and datetime.fromisoformat(info["created_at_iso"]).astimezone(UTC)
                    == datetime.fromisoformat(asset["stamp"])
                )
            except (ValueError, TypeError, KeyError):
                same = False
            if not same:
                raise HTTPException(
                    409, "캡처가 기존 Flow와 일치하지 않습니다. 먼저 동기화하세요."
                )
            state, text = checked_body(capture, JS_LIMIT)
            if state == "OK":
                source_map, map_fid, map_state = captured_map(
                    gori, p, url, text, source
                )
                content = sha(text)
                key = sha(
                    json.dumps(
                        [
                            VERSION,
                            content,
                            asset["origin"],
                            asset["path"],
                            map_state,
                            source_map,
                        ],
                        sort_keys=True,
                    )
                )
                existing = db.execute(
                    "SELECT status FROM js_analysis_cache WHERE key=?", (key,)
                ).fetchone()
                if existing:
                    state, cached = existing[0], True
                else:
                    output = parser(text, source_map)
                    state = output["status"]
                    payload = sanitize(p, secret, url, output, map_state)
                    payload["sensitive_candidates"] = sensitive_hints(text)
                    if state == "ANALYZER_ERROR":
                        key = None  # 설치·시간 초과 등은 다음 시도에서 복구 가능
                    else:
                        db.execute(
                            "INSERT OR IGNORE INTO js_analysis_cache VALUES(?,?,?,?,?)",
                            (
                                key,
                                state,
                                content,
                                VERSION,
                                json.dumps(payload, ensure_ascii=False),
                            ),
                        )
        written = db.execute(
            """INSERT INTO js_analysis_flows VALUES(?,?,?,?,?,?)
          ON CONFLICT(gen,source,fid) DO UPDATE SET cache_key=excluded.cache_key,
          status=excluded.status,map_fid=excluded.map_fid
          WHERE js_analysis_flows.cache_key IS NOT excluded.cache_key
             OR js_analysis_flows.status<>excluded.status
             OR js_analysis_flows.map_fid IS NOT excluded.map_fid""",
            (p.generation, source, fid, key, state, map_fid),
        )
        if written.rowcount:
            bump(db, "map_revision")
    return {"status": state, "cached": cached}


def router(project, display):
    api = APIRouter()
    prefix = "/api/v1/projects/{pid}/javascript"

    @api.get("/javascript")
    def page():
        return FileResponse(Path(__file__).with_name("javascript.html"))

    @api.get("/javascript.js")
    def script():
        return FileResponse(
            Path(__file__).with_name("javascript.js"), media_type="text/javascript"
        )

    @api.get(prefix)
    def assets(pid: str, offset: int = Query(0, ge=0)):
        p = project(pid)
        paths = display(pid)
        with connect(p) as db:
            return [
                dict(r, path=shown(paths, r["origin"], r["path"]))
                for r in db.execute(
                    asset_query() + " ORDER BY f.fid DESC LIMIT 100 OFFSET ?",
                    (p.generation, offset),
                )
            ]

    @api.post(prefix + "/{source}/{fid}")
    def run(pid: str, source: str, fid: int):
        return analyze(project(pid), source, fid)

    @api.get(prefix + "/{source}/{fid}")
    def details(pid: str, source: str, fid: int):
        p = project(pid)
        paths = display(pid)
        with connect(p) as db:
            asset = db.execute(
                asset_query() + " AND f.source=? AND f.fid=?",
                (p.generation, source, fid),
            ).fetchone()
            if not asset:
                raise HTTPException(404)
            data = dict(asset, path=shown(paths, asset["origin"], asset["path"]))
            payload = db.execute(
                "SELECT payload FROM js_analysis_cache WHERE key=?",
                (asset["cache_key"],),
            ).fetchone()
            if not payload:
                return data
            data.update(json.loads(payload[0]))
            for row in data["calls"]:
                row["observed_endpoint"] = None
                if (
                    row["state"] == "STATIC_REFERENCE"
                    and row["method"]
                    and row["origin"] in p.origins
                ):
                    endpoint = db.execute(
                        """SELECT id FROM endpoints e WHERE origin=? AND method=? AND path=?
                       AND EXISTS(SELECT 1 FROM flows f WHERE f.ep=e.id AND f.gen=? AND f.missing=0)""",
                        (row["origin"], row["method"], row["path"], p.generation),
                    ).fetchone()
                    if endpoint:
                        row["observed_endpoint"] = endpoint[0]
                row["path"] = shown(paths, row["origin"], row["path"])
            return data

    return api
