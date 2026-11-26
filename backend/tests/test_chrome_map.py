import subprocess
import sqlite3
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app import chrome_capture
from app.chrome_analysis import find_references, path_template_matches
from app.chrome_capture import Capture, Record
from app.main import create_app

CAPTURE = "/api/v1/chrome/capture/"
SESSIONS = "/api/v1/chrome/sessions"
SITES = "/api/v1/chrome/sites"
SITE = "http://localhost:4111"
SCRIPT = SITE + "/detail-chunk.js"
EXTENSION = {
    "Origin": "chrome-extension://" + "a" * 32,
    "X-Webmap-Browser-Key": "",
}
ACTION = {"X-Webmap-Action": "sync"}


def test_path_template_uses_whole_segments_and_fixed_parts():
    assert path_template_matches("/api/items/{dynamic}/detail", "/api/items/42/detail")
    assert path_template_matches("/v/{dynamic}-{dynamic}.json", "/v/abc-9.json")
    assert not path_template_matches("/v/{dynamic}-{dynamic}.json", "/v/abc-.json")
    assert not path_template_matches("/v/{dynamic}", "/v/one/two")
    assert not path_template_matches("/v/{dynamic}", "/v/")


def test_shared_script_reuses_ast_with_each_document_and_counts_actual_attempts(monkeypatch):
    def record(path, document, text=None, resource="Script"):
        return Record(
            id=uuid4(), url=SITE + path, document=SITE + document, at=1000, resource=resource,
            method="GET", status=200, request_body={"state": "none"},
            response_body={"state": "available" if text is not None else "unavailable", "text": text},
        )

    parse = chrome_capture.parse_asset
    parsed = []

    def count_parses(text, source_map):
        parsed.append(text)
        return parse(text, source_map)

    monkeypatch.setattr(chrome_capture, "parse_asset", count_parses)
    session = Capture(uuid4(), SITE, EXTENSION["Origin"])
    source = "fetch('./detail'); fetch('/api/상품 목록'); fetch('/api/item/%2F');"
    first = record("/shared.js", "/shop/", source)
    unavailable = [record(f"/lost-{index}.js", "/shop/") for index in range(32)]
    session.records = {item.id: item for item in [*unavailable, first]}
    assert session.snapshot()["assets"][-1]["status"] == "OK"
    assert parsed == [source]

    second = record("/shared.js", "/admin/?tab=foo", source)
    session.records[second.id] = second
    session.revision += 1
    snapshot = session.snapshot()
    assert parsed == [source]
    assert len(snapshot["assets"]) == 33
    calls = [item for item in snapshot["references"] if item["kind"] == "CALL"]
    assert {item["path"] for item in calls} == {
        "/shop/detail", "/admin/detail", "/api/%EC%83%81%ED%92%88%20%EB%AA%A9%EB%A1%9D", "/api/item/%2F",
    }
    for path in ("/admin/detail", "/api/%EC%83%81%ED%92%88%20%EB%AA%A9%EB%A1%9D", "/api/item/%2F"):
        observed = record(path, "/admin/", "{}", "Fetch")
        assert any(item["match"] == "EXACT" for item in find_references(observed, snapshot["references"]))
    separate = record("/api/item//", "/admin/", "{}", "Fetch")
    assert not find_references(separate, snapshot["references"])
    assert sum(item["value"] == "./detail" for item in snapshot["strings"]) == 1


def test_extension_network_event_capture():
    path = Path(__file__).with_name("chrome-capture-worker.cjs")
    completed = subprocess.run(["node", "--test", str(path)], capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_local_capture_and_js_reverse_search(tmp_path):
    config = tmp_path / "capture.toml"
    config.write_text("[server]\ndiscover_gori=true\n")
    app = create_app(config, automatic=False)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.get("/chrome-map").status_code == 200
        assert client.get("/chrome-map.js").status_code == 200
        assert client.post(CAPTURE + "start", json={"origin": SITE}).status_code == 403
        assert client.post(CAPTURE + "start", headers=EXTENSION,
                           json={"origin": "http://127.0.0.1:8765"}).status_code == 422
        sid = client.post(CAPTURE + "start", headers=EXTENSION, json={"origin": SITE}).raise_for_status().json()["id"]
        base = SESSIONS + "/" + sid

        def record(path, method="GET", resource="Fetch", text='{"ok":true}', **fields):
            return {
                "id": str(uuid4()), "url": SITE + path, "document": SITE + "/shop", "at": 1000,
                "resource": resource, "method": method, "status": 200,
                "request_body": {"state": "none"}, "response_body": {"state": "available", "text": text},
                **fields,
            }

        def submit(row, headers=EXTENSION):
            return client.post(CAPTURE + sid + "/record", json=row, headers=headers)

        source = r"""const notes = ['/api/items/export', '/api/items/export', '상품 목록', '\ud800'];
const apiKey = 'SYNTHETIC_PRIVATE_314159';
const client = axios.create({baseURL: '/api'});
function detail(id) {
  return client.get(`/items/${id}/detail?sort=asc`);
}
function wrap(id) { return detail(id); }
fetch('/api/items/42/detail', {method: 'POST', body: JSON.stringify({label:'x'})});
fetch('/api/items/preview');
fetch(runtimeAddress);
//# sourceMappingURL=detail-chunk.js.map
"""
        js = record("/detail-chunk.js", resource="Script", text=source)
        post = record("/api/items/42/detail?page=1", "POST",
                      request_body={"state": "available", "text": '{"label":"a"}'},
                      request_headers={"Content-Type": "application/json"},
                      initiator=[{"url": SCRIPT, "line": 8, "column": 1, "function": "click"},
                                 {"url": "http://localhost:4112/other.js", "line": 1, "column": 1}])
        get = record("/api/items/42/detail")
        redirect = record("/legacy", status=302, response_body={"state": "unavailable"})
        unsupported = record("/bad.js", resource="Script", text="const x = @$")
        out = record("/out", document="http://localhost:4112/")
        assert submit(out).status_code == 403
        assert submit(post, EXTENSION | {"Origin": "chrome-extension://" + "b" * 32}).status_code == 404
        for item in (js, post, get, redirect, unsupported, post):
            assert submit(item).raise_for_status().json() == {"accepted": True}
        assert client.get(SESSIONS).json()[0]["record_count"] == 5

        inventory = client.get(base + "/map").raise_for_status().json()
        routes = {(item["method"], item["path"]): item for item in inventory["routes"]}
        assert routes["GET", "/api/items/preview"]["sources"] == ["CALL", "STRING"]
        assert not routes["GET", "/api/items/preview"]["records"]
        assert routes[None, "/api/items/export"]["sources"] == ["STRING"]
        assert len(inventory["unresolved"]) == 2
        assert any(asset["status"] == "PARSE_ERROR" for asset in inventory["assets"])
        assert any(asset.get("map_status") == "MAP_UNAVAILABLE" for asset in inventory["assets"])
        assert inventory["sensitive"][0]["reason"]
        assert "SYNTHETIC_PRIVATE_314159" not in str(inventory["sensitive"])

        def refs(row):
            return client.get(base + "/records/" + row["id"] + "/references").raise_for_status().json()
        template = next(item for item in refs(get) if item["match"] == "TEMPLATE")
        assert template["function"] == "detail" and template["callers"][0]["function"] == "wrap"
        assert template["fields"] == [{"kind": "query", "names": ["sort"], "source": "JS 호출식"}]
        assert not any(item["match"] == "EXACT" for item in refs(get))
        exact = next(item for item in refs(post) if item["match"] == "EXACT")
        assert exact["fields"][0]["names"] == ["label"]
        assert not any(item["match"] == "TEMPLATE" for item in refs(post))
        detail = client.get(base + "/records/" + post["id"]).json()
        assert detail["request_body"]["text"] == '{"label":"a"}'
        assert detail["response_body"]["text"] == '{"ok":true}'
        assert detail["fields"] == [
            {"source": "HTTP 요청", "kind": "query", "names": ["page"]},
            {"source": "HTTP 요청", "kind": "JSON 본문", "names": ["label"]},
        ]
        assert detail["initiator"] == [post["initiator"][0]]
        assert client.get(base + "/map").headers["cache-control"] == "no-store"
        assert client.post(base + "/strings", json={}).status_code == 403
        filtered = client.post(base + "/strings", headers=ACTION,
                               json={"query": "/api/items/export", "kind": "URL", "asset": js["id"]})
        group = filtered.raise_for_status().json()["items"][0]
        assert group["count"] == 2 and group["value"] == "/api/items/export"
        positions = client.post(base + "/strings", headers=ACTION, json={"selected": group["id"]}).json()
        assert len(positions["items"][0]["positions"]) == 2

        source_map = record("/detail-chunk.js.map", text='{"version":3,"sources":["detail.ts"],"names":[],"mappings":"AAAA;AAAA;AAAA;AAAA;AAAA"}')
        assert submit(source_map).is_success
        assert any(asset.get("map_status") == "CAPTURED_MAP" for asset in client.get(base + "/map").json()["assets"])
        assert next(item for item in refs(get) if item["match"] == "TEMPLATE")["original"]["file"] == "detail.ts"

        assert client.post(CAPTURE + sid + "/stop", headers=EXTENSION, json={"reason": "user"}).json()["state"] == "user"
        assert submit(record("/after-stop")).status_code == 409

    with TestClient(create_app(config, automatic=False), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as restarted:
        assert restarted.get(SESSIONS).json() == []
        assert [site["origin"] for site in restarted.get(SITES).json()] == [SITE]


def test_saved_maps_resume_after_restart_without_raw_capture(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[server]\ndiscover_gori=true\n")
    review_action = {"X-Webmap-Action": "review"}
    base_url = "http://127.0.0.1:8765"

    def client():
        return TestClient(create_app(config, automatic=False), base_url=base_url, client=("127.0.0.1", 50000))

    def start(web, site):
        return web.post(CAPTURE + "start", headers=EXTENSION, json={"origin": site}).raise_for_status().json()

    def record(web, session, path, *, method="GET", status=200, resource="Fetch", text="PRIVATE_RESPONSE_12345"):
        origin = session["origin"]
        item = {
            "id": str(uuid4()), "url": origin + path, "document": origin + "/shop", "at": 1000,
            "resource": resource, "method": method, "status": status,
            "request_headers": {"Cookie": "session=PRIVATE_COOKIE_12345"},
            "wire_request_headers": {"Authorization": "Bearer PRIVATE_WIRE_12345"},
            "request_body": {"state": "available", "text": "PRIVATE_REQUEST_12345"},
            "response_body": {"state": "available", "text": text},
        }
        web.post(CAPTURE + session["id"] + "/record", headers=EXTENSION, json=item).raise_for_status()
        return item

    path = "/api/items/{id}/detail"
    note = "상세 조회 권한 확인 필요"
    with client() as web:
        session = start(web, SITE)
        site = SITES + "/" + session["site"]
        get = record(web, session, "/api/items/42/detail?check=PRIVATE_QUERY_12345")
        record(web, session, "/api/items/42/detail", method="POST", status=204)
        record(web, session, "/api/token/SHORT_PRIVATE?check=PRIVATE_QUERY_12345")
        record(web, session, "/detail-chunk.js?check=PRIVATE_ASSET_QUERY_12345", resource="Script", text="""
function detail(id) { return fetch(`/api/items/${id}/detail`); }
fetch('/api/items/preview');
const example = 'PRIVATE_JS_LITERAL_12345';
""")
        # 지도 화면을 먼저 열지 않아도 정상 종료 시 JS 근거를 저장한다.
        web.post(CAPTURE + session["id"] + "/stop", headers=EXTENSION, json={}).raise_for_status()
        entries = {(row["method"], row["path"]): row for row in web.get(site + "/map").json()["routes"]}
        assert ("GET", "/api/items/preview") in entries
        get_route = site + "/routes/" + entries["GET", path]["id"]
        post_route = site + "/routes/" + entries["POST", path]["id"]
        assert web.patch(get_route, json={"state": "REVIEWED", "note": note, "version": 0}).status_code == 403
        invalid = {"state": "REVIEWED", "note": "Cookie: PRIVATE_REVIEW_12345", "version": 0}
        assert web.patch(get_route, headers=review_action, json=invalid).status_code == 422
        review = {"state": "NEEDS_REVIEW", "note": note, "version": 0}
        assert web.patch(get_route, headers=review_action, json=review).json() == review | {"version": 1}
        assert web.patch(get_route, headers=review_action, json=review).status_code == 409
        assert web.get(post_route).json()["review"]["note"] == ""
        live = web.get(SESSIONS + "/" + session["id"] + "/records/" + get["id"]).json()
        assert live["request_body"]["text"] == "PRIVATE_REQUEST_12345"

    with client() as restarted:
        assert restarted.get(SESSIONS).json() == []
        restored = restarted.get(get_route).json()
        assert restored["review"]["note"] == note
        assert restored["statuses"] == [{"side": "BROWSER", "code": 200}]
        assert any(item["file"] == "detail-chunk.js" and item["function"] == "detail" for item in restored["locations"])
        assert restarted.get(SESSIONS + "/" + session["id"] + "/records/" + get["id"]).status_code == 404
        same = start(restarted, SITE)
        record(restarted, same, "/api/items/43/detail", status=403)
        other = start(restarted, "http://localhost:4112")
        record(restarted, other, "/api/items/43/detail")
        rows = restarted.get(site + "/map").json()["routes"]
        assert sum(row["path"] == path and row["method"] == "GET" for row in rows) == 1
        assert [row["code"] for row in restarted.get(get_route).json()["statuses"]] == [200, 403]
        wrong = SITES + "/" + other["site"] + "/routes/" + entries["GET", path]["id"]
        assert restarted.get(wrong).status_code == 404
        assert restarted.get(get_route).json()["review"]["note"] == note

    with sqlite3.connect(tmp_path / "chrome-map.sqlite3") as db:
        dump = "\n".join(db.iterdump())
    assert "PRIVATE_" not in dump and "SHORT_PRIVATE" not in dump
    assert "/api/token/{id}" in dump
