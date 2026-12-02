import json
import subprocess
import sqlite3
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import chrome_capture, settings
from app.chrome_analysis import find_references, path_template_matches
from app.chrome_capture import Capture, Record
from app.chrome_projects import ChromeProjects
from app.chrome_store import ChromeStore, archive_route, archive_site_id
from app.launcher_config import options
from app.main import create_app
from app.settings import config_location, listen_host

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
SETTINGS = "/api/v1/chrome/settings"


@pytest.fixture(autouse=True)
def isolated_chrome_projects(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBMAP_CHROME_PROJECTS", str(tmp_path / "projects"))


def test_path_template_uses_whole_segments_and_fixed_parts():
    assert path_template_matches("/api/items/{dynamic}/detail", "/api/items/42/detail")
    assert path_template_matches("/v/{dynamic}-{dynamic}.json", "/v/abc-9.json")
    assert not path_template_matches("/v/{dynamic}-{dynamic}.json", "/v/abc-.json")
    assert not path_template_matches("/v/{dynamic}", "/v/one/two")
    assert not path_template_matches("/v/{dynamic}", "/v/")


def test_archived_map_keeps_exact_paths_for_js_calls_and_http(tmp_path):
    capture = Capture(uuid4(), SITE, EXTENSION["Origin"])
    source = Record(
        id=uuid4(), url=SCRIPT, document=SITE + "/shop", at=1, resource="Script",
        method="GET", status=200, request_body={"state": "none"},
        response_body={"state": "available", "text": """
            fetch('/api/items/42/report', {method:'POST'});
            fetch('/api/items/43/report', {method:'POST'});
            fetch('/api/items/42/report', {method:'POST'});
            fetch('https://example.test/api/items/44/report', {method:'POST'});
            window.localPaths = ['/api/items/45/report'];
        """},
    )
    records = [source]
    for method, path in [("GET", "/api/items/42/report"), ("POST", "/api/items/44/report")]:
        records.append(Record(
            id=uuid4(), url=SITE + path + "?view=compact", document=source.document, at=2,
            resource="Fetch", method=method, status=200, request_body={"state": "none"},
            response_body={"state": "available", "text": "{}"},
        ))
    path = tmp_path / "map.sqlite3"
    store = ChromeStore(path)
    site = archive_site_id(SITE)
    for row in records:
        store.observe(SITE, row, capture=str(capture.id))
        capture.records[row.id] = row
    snapshot = capture.snapshot()
    store.save_analysis(SITE, snapshot["references"], snapshot["routes"].values())
    store.save_scripts(site, str(capture.id), capture.scripts(), snapshot, [])

    restored = ChromeStore(path).routes(site)
    by_method = {route["method"]: route for route in restored if route["path"] == "/api/items/{id}/report"}
    assert by_method["GET"]["http_paths"] == ["/api/items/42/report"]
    assert by_method["GET"]["js_paths"] == {}
    assert by_method["POST"]["http_paths"] == ["/api/items/44/report"]
    assert by_method["POST"]["js_paths"] == {"/api/items/42/report": ["CALL"], "/api/items/43/report": ["CALL"]}
    assert by_method[None]["js_paths"]["/api/items/45/report"] == ["STRING"]


def test_template_literal_resolves_constant_base_url():
    capture = Capture(uuid4(), SITE, EXTENSION["Origin"])
    source = Record(
        id=uuid4(), url=SCRIPT, document=SITE + "/shop", at=1, resource="Script",
        method="GET", status=200, request_body={"state": "none"},
        response_body={"state": "available", "text": """
            const sm = "https://api.example.test/api";
            const joined = sm + "/concat";
            fetch(`${sm}/weather`);
            fetch(`${sm}/items/${id}/detail`);
            fetch(joined);
        """},
    )
    capture.records = {source.id: source}
    references = capture.snapshot()["references"]

    calls = {item["path"]: item for item in references if item["kind"] == "CALL"}
    assert calls["/api/weather"]["origin"] == "https://api.example.test:443"
    assert calls["/api/concat"]["origin"] == "https://api.example.test:443"

    dynamic = {item["path"] for item in references if item["kind"] == "DYNAMIC"}
    assert "/api/items/{dynamic}/detail" in dynamic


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


@pytest.mark.parametrize("reverse_order", [False, True])
def test_linked_bundle_routes_survive_restart_and_reanalysis(tmp_path, reverse_order):
    config = tmp_path / "config.toml"
    config.write_text("[server]\n")

    def web():
        return TestClient(create_app(config), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    def start(client, project=None):
        data = {"origin": SITE}
        if project:
            data["project"] = project
        return client.post(CAPTURE + "start", headers=EXTENSION, json=data).raise_for_status().json()

    def submit(client, session, path, text, *, resource="Script", method="GET"):
        row = {
            "id": str(uuid4()), "url": SITE + path, "document": SITE + "/shop", "at": 1000,
            "resource": resource, "method": method, "status": 200,
            "request_body": {"state": "none"}, "response_body": {"state": "available", "text": text},
        }
        client.post(CAPTURE + session["id"] + "/record", headers=EXTENSION, json=row).raise_for_status()
        return row["id"]

    def calls(map_data):
        return {route["path"]: route for route in map_data["routes"] if "CALL" in route["sources"]}

    source = """
        (globalThis.TURBOPACK || (globalThis.TURBOPACK = [])).push([document.currentScript, 2, e => {
          const x = e.i(1), base = "/api/user";
          window.openSignup = () => (0, x.f)("POST", base, "/signup/v3");
          window.sendMail = () => (0, x.f)("POST", base, "/signup/sendOtpMail");
          window.dynamicMail = () => (0, x.f)("POST", window.runtimeBase, "/signup/dynamic");
          window.external = () => (0, x.f)("GET", window.runtimeBase, "https://outside.invalid/api/read");
        }]);
    """
    wrapper = """
        (globalThis.TURBOPACK || (globalThis.TURBOPACK = [])).push([document.currentScript, 1, e => {
          const send = async (instance, method, url) => {
            const config = {method, url};
            return await instance(config);
          };
          const wrap = async (method, base, path) => {
            const client = axios.create({baseURL: base});
            return await send(client, method, path);
          };
          e.s(["f", 0, wrap], 1);
        }]);
    """
    full = "/api/user/signup/sendOtpMail"
    with web() as client:
        capture = start(client)
        scope = SESSIONS + "/" + capture["id"]
        roles = [("/chunks/caller.js", source), ("/chunks/wrapper.js", wrapper)]
        if reverse_order:
            roles.reverse()
        path, text = roles[0]
        first = submit(client, capture, path, text)
        assert not calls(client.get(scope + "/map").raise_for_status().json())
        path, text = roles[1]
        second = submit(client, capture, path, text)
        caller, definition = (second, first) if reverse_order else (first, second)
        live = client.get(scope + "/map").raise_for_status().json()
        assert sorted(calls(live)) == [full, "/api/user/signup/v3"]
        assert live["linked_fragments"] == ["/signup/sendOtpMail", "/signup/v3"]
        references = client.get(scope + "/scripts/" + caller + "/references").raise_for_status().json()
        mail = next(item for item in references if item.get("linked") and item["path"] == full)
        assert mail["method"] == "POST"
        assert {item["role"]: item["asset"] for item in mail["evidence"]} == {
            "base": caller, "target": caller, "setup": definition, "request": definition,
        }
        assert any(item.get("base_unknown") and item["target"] == "/signup/dynamic" and item["path"] is None
                   for item in references)
        archived = SITES + "/" + capture["site"]
        route_id = calls(client.get(archived + "/map").raise_for_status().json())[full]["id"]
        detail = archived + "/routes/" + route_id
        client.patch(detail, headers={"X-Webmap-Action": "review"},
                     json={"state": "REVIEWED", "note": "keep", "version": 0}).raise_for_status()

    with web() as restarted:
        assert calls(restarted.get(archived + "/map").raise_for_status().json())[full]["id"] == route_id
        for _ in range(2):
            result = restarted.post(archived + "/js/reanalyze", headers=ACTION, json={}).raise_for_status().json()
            assert result["resolved"] == 3
        saved_refs = restarted.get(detail + "/references").raise_for_status().json()
        assert [ref["asset"] for ref in saved_refs if ref.get("linked")] == [caller]
        assert restarted.get(detail).raise_for_status().json()["review"]["note"] == "keep"
        actual = start(restarted)
        record = submit(restarted, actual, full, "observed", resource="Fetch", method="POST")
        endpoint = SESSIONS + "/" + actual["id"] + "/records/" + record + "/references"
        refs = restarted.get(endpoint).raise_for_status().json()
        assert any(ref.get("linked") and ref["match"] == "EXACT" and ref["asset"] == caller for ref in refs)
        project = restarted.post("/api/v1/chrome/projects", headers=ACTION,
                                 json={"name": "isolated"}).raise_for_status().json()
        isolated = start(restarted, project["id"])
        submit(restarted, isolated, "/chunks/caller.js", source)
        isolated_map = SITES + "/" + isolated["site"] + "/map"
        assert not calls(restarted.get(isolated_map).raise_for_status().json())
        submit(restarted, isolated, "/chunks/wrapper.js", wrapper)
        assert full in calls(restarted.get(isolated_map).raise_for_status().json())
        submit(restarted, isolated, "/chunks/conflicting.js", wrapper)
        assert not calls(restarted.get(isolated_map).raise_for_status().json())


def test_extension_network_event_capture():
    path = Path(__file__).with_name("chrome-capture-worker.cjs")
    completed = subprocess.run(["node", "--test", str(path)], capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_chrome_only_app_keeps_saved_launcher_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("WEBMAP_BROWSER_TOKEN", raising=False)
    config = tmp_path / "config.toml"
    config.write_text('[server]\nport=8765\nbrowser_token="toml-key"\n[[projects]]\nid="old-project"\n')
    config.with_suffix(".launcher.json").write_text(json.dumps({
        "port": 47206, "browser_token": "saved-key", "gori_executable": "/missing/gori", "interval": 30,
    }))
    assert options(config, 8765) == {"port": 47206, "browser_token": "saved-key"}
    url = "http://127.0.0.1:47206"
    app = create_app(config)
    with TestClient(app, base_url=url, client=("127.0.0.1", 50000)) as client:
        home = client.get("/", follow_redirects=False)
        assert home.status_code == 307
        assert home.headers["location"] == "/chrome-map"
        page = client.get(home.headers["location"]).raise_for_status()
        assert "default-src 'self'" in page.headers["content-security-policy"]
        assert "<title>프로젝트 · WebMap</title>" in page.text
        assert "/chrome-map/cytoscape.js" in page.text
        assert client.get("/chrome-map/cytoscape.js").raise_for_status().content
        assert client.get("/api/v1/launcher/status").json()["mode"] == "chrome"
        for path in ("/start", "/map", "/browser", "/javascript", "/correlations", "/test-results",
                     "/api/v1/gori/projects", "/api/v1/projects", "/api/v1/launcher/settings"):
            assert client.get(path).status_code == 404, path
        assert client.get("/chrome-map", headers={"Host": "foreign.invalid"}).status_code == 400
        assert client.post(CAPTURE + "connect", headers=EXTENSION | {"X-Webmap-Browser-Key": "toml-key"}).status_code == 403
        assert client.post(CAPTURE + "connect", headers=EXTENSION | {"X-Webmap-Browser-Key": "saved-key"}).is_success
    with TestClient(app, base_url=url, client=("192.0.2.10", 50000)) as other:
        assert other.get("/chrome-map").status_code == 403


@pytest.mark.parametrize("legacy_file", ["config.toml", "config.launcher.json", "chrome-map.sqlite3"])
def test_windows_webmap_name_keeps_existing_settings_path(tmp_path, monkeypatch, legacy_file):
    environ = {"LOCALAPPDATA": str(tmp_path)}
    monkeypatch.setattr(settings, "os", SimpleNamespace(name="nt", environ=environ))
    current = tmp_path / "WebMap" / "config.toml"
    legacy = tmp_path / "PentestMap" / "config.toml"
    assert config_location() == (current, 8888)
    legacy.parent.mkdir()
    (legacy.parent / legacy_file).touch()
    assert config_location() == (legacy, 8888)
    current.parent.mkdir()
    current.touch()
    assert config_location() == (current, 8888)
    environ["WEBMAP_CONFIG"] = str(tmp_path / "custom.toml")
    assert config_location() == (tmp_path / "custom.toml", 8888)


def test_lan_dashboard_opens_without_key_and_keeps_origin_checks(tmp_path, monkeypatch):
    monkeypatch.delenv("WEBMAP_BROWSER_TOKEN", raising=False)
    config = tmp_path / "config.toml"
    config.write_text('[server]\nbrowser_token="local-key"\n')
    assert config_location()[1] == 8888
    assert options(config, 8888)["port"] == 8888
    assert listen_host("0.0.0.0") == "0.0.0.0"
    assert listen_host("192.0.2.10") == "192.0.2.10"
    assert listen_host("[::]") == "::"
    url = "http://192.0.2.10:8888"
    app = create_app(config, host="0.0.0.0")
    with TestClient(app, base_url=url, client=("192.0.2.20", 50000)) as web:
        assert web.get("/").url.path == "/chrome-map"
        assert web.get("/chrome-map/cytoscape.js").is_success
        assert web.get("/api/v1/chrome/projects").is_success
        assert web.get("/chrome-map", headers={"Host": "other.invalid:8888"}).status_code == 400
        assert web.post(SETTINGS, headers=ACTION | {"Origin": "http://other.invalid"},
                        json={"browser_token": "test"}).status_code == 403
        assert web.post(CAPTURE + "connect", headers=EXTENSION, json={}).status_code == 403
        assert web.get(SETTINGS).json() == {
            "host": "0.0.0.0", "port": 8888, "config_file": str(config.resolve()),
            "settings_file": str(config.resolve().with_suffix(".launcher.json")), "browser_key_set": True,
            "browser_key_override": False,
        }
        assert "browser_token" not in web.get(SETTINGS, headers={"Host": "localhost:8888"}).json()
    with TestClient(app, base_url=url, client=("127.0.0.1", 50000)) as forwarded:
        assert "browser_token" not in forwarded.get(SETTINGS).json()


def test_registration_key_settings_apply_immediately_and_survive_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("WEBMAP_BROWSER_TOKEN", raising=False)
    config = tmp_path / "config.toml"
    config.write_text('[server]\nport=8888\nbrowser_token="initial-key"\n')
    saved = config.with_suffix(".launcher.json")
    saved.write_text('{"port":47206}')

    def key_headers(key):
        return EXTENSION | {"X-Webmap-Browser-Key": key}

    kwargs = {"base_url": "http://127.0.0.1:47206", "client": ("127.0.0.1", 50000)}
    with TestClient(create_app(config), **kwargs) as web:
        current = web.get(SETTINGS)
        assert current.json()["browser_token"] == "initial-key"
        assert current.headers["cache-control"] == "no-store"
        active = web.post(CAPTURE + "start", headers=key_headers("initial-key"),
                          json={"origin": SITE}).raise_for_status().json()
        request = {"browser_token": "7"}
        assert web.post(SETTINGS, json=request).status_code == 403
        assert web.post(SETTINGS, headers=ACTION, json=request).status_code == 409
        assert json.loads(saved.read_text()) == {"port": 47206}
        web.post(CAPTURE + active["id"] + "/stop", headers=key_headers("initial-key"), json={}).raise_for_status()
        assert web.post(SETTINGS, headers=ACTION, json={"browser_token": " 7"}).status_code == 422
        reply = web.post(SETTINGS, headers=ACTION, json=request).raise_for_status().json()
        assert reply["port"] == 47206 and reply["browser_key_set"]
        assert reply["browser_token"] == "7"
        assert web.post(CAPTURE + "connect", headers=key_headers("initial-key"), json={}).status_code == 403
        assert web.post(CAPTURE + "connect", headers=key_headers("7"), json={}).is_success
        assert json.loads(saved.read_text()) == {"port": 47206, "browser_token": "7"}

    with TestClient(create_app(config), **kwargs) as restarted:
        assert restarted.post(CAPTURE + "connect", headers=key_headers("7"), json={}).is_success
        cleared = restarted.post(SETTINGS, headers=ACTION, json={"browser_token": ""}).raise_for_status().json()
        assert not cleared["browser_key_set"] and cleared["browser_token"] == ""
        assert restarted.post(CAPTURE + "connect", headers=EXTENSION, json={}).is_success
    assert options(config, 8888) == {"port": 47206, "browser_token": ""}
    monkeypatch.setenv("WEBMAP_BROWSER_TOKEN", "environment-key")
    with TestClient(create_app(config), **kwargs) as overridden:
        current = overridden.get(SETTINGS).json()
        assert current["browser_key_override"] and current["browser_token"] == "environment-key"
        assert overridden.post(SETTINGS, headers=ACTION, json={"browser_token": "7"}).status_code == 409
        assert overridden.post(CAPTURE + "connect", headers=key_headers("environment-key"), json={}).is_success


def test_local_capture_and_js_reverse_search(tmp_path):
    config = tmp_path / "capture.toml"
    config.write_text("[server]\n")
    app = create_app(config)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.get("/chrome-map").status_code == 200
        assert client.get("/chrome-map.js").status_code == 200
        assert client.post(CAPTURE + "start", json={"origin": SITE}).status_code == 403
        assert client.post(CAPTURE + "start", headers=EXTENSION,
                           json={"origin": "http://127.0.0.1:8765"}).status_code == 422
        session = client.post(CAPTURE + "start", headers=EXTENSION, json={"origin": SITE}).raise_for_status().json()
        sid = session["id"]
        base = SESSIONS + "/" + sid
        strings_url = SITES + "/" + session["site"] + "/strings"

        def record(path, method="GET", resource="Fetch", text='{"ok":true}', **fields):
            return {
                "id": str(uuid4()), "url": SITE + path, "document": SITE + "/shop", "at": 1000,
                "resource": resource, "method": method, "status": 200,
                "request_body": {"state": "none"}, "response_body": {"state": "available", "text": text},
                **fields,
            }

        def submit(row, headers=EXTENSION):
            return client.post(CAPTURE + sid + "/record", json=row, headers=headers)

        source = r"""const notes = ['🧪', '/api/items/export', '/api/items/export', '상품 목록', '\ud800'];
const escaped = "local\x20chunk";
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
        for count, item in enumerate((js, post, get, redirect, unsupported, post), 1):
            assert submit(item).raise_for_status().json() == {
                "accepted": True, "record_count": min(count, 5), "omitted": 0,
            }
        assert client.get(SESSIONS).json()[0]["record_count"] == 5

        inventory = client.get(base + "/map").raise_for_status().json()
        assert {item["id"] for item in inventory["scripts"]} == {js["id"], unsupported["id"]}
        routes = {(item["method"], item["path"]): item for item in inventory["routes"]}
        assert routes["GET", "/api/items/preview"]["sources"] == ["CALL", "STRING"]
        assert not routes["GET", "/api/items/preview"]["records"]
        assert routes[None, "/api/items/export"]["sources"] == ["STRING"]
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
        runtime_location = base + "/records/" + post["id"] + "/initiators/"
        assert client.get(runtime_location + "0").json() == {"asset": js["id"], "original": None}
        assert client.get(runtime_location + "1").status_code == 404
        wire_only = record("/wire-only", status=None, wire_status=502,
                           wire_response_headers={"X-Fixture": "headers-retained"},
                           response_body={"state": "unavailable"})
        assert submit(wire_only).is_success
        transmitted = client.get(base + "/records/" + wire_only["id"]).raise_for_status().json()
        assert transmitted["status"] is None and transmitted["wire_status"] == 502
        assert transmitted["status_phrase"] == "Bad Gateway"
        assert transmitted["wire_response_headers"] == wire_only["wire_response_headers"]
        assert client.get(base + "/map").headers["cache-control"] == "no-store"
        assert client.post(strings_url, json={}).status_code == 403
        filtered = client.post(strings_url, headers=ACTION,
                               json={"query": "/api/items/export", "kind": "URL", "asset": js["id"]})
        group = filtered.raise_for_status().json()["items"][0]
        assert group["count"] == 2 and group["value"] == "/api/items/export"
        positions = client.post(strings_url, headers=ACTION, json={"selected": group["id"]}).json()
        locations = positions["items"][0]["positions"]
        assert len(locations) == 2 and locations[0]["range"] != locations[1]["range"]

        def raw_source(position):
            left, right = position["range"]
            return source.encode("utf-16-le")[2 * left:2 * right].decode("utf-16-le")

        assert [raw_source(item) for item in locations] == ["/api/items/export"] * 2
        assert raw_source(template) == "client.get(`/items/${id}/detail?sort=asc`)"
        assert raw_source(template["callers"][0]) == "detail(id)"
        escaped = client.post(strings_url, headers=ACTION, json={"query": "local chunk"}).json()["items"][0]
        assert raw_source(escaped["positions"][0]) == r"local\x20chunk"
        repeated = js | {"id": str(uuid4())}
        assert submit(repeated).is_success
        scripts = client.get(base + "/map").json()["scripts"]
        assert next(item["asset"] for item in scripts if item["id"] == repeated["id"]) == js["id"]
        script_refs = client.get(base + "/scripts/" + js["id"] + "/references").raise_for_status().json()
        assert any(item["kind"] == "STRING" and item["path"] == "/api/items/export" for item in script_refs)
        assert sum(item["kind"] == "DYNAMIC" for item in script_refs) == 2
        assert client.get(base + "/scripts/" + post["id"] + "/references").status_code == 404

        source_map = record("/detail-chunk.js.map", text='{"version":3,"sources":["detail.ts"],"names":[],"mappings":"AAAA;AAAA;AAAA;AAAA;AAAA;AAAA;AAAA;AAAA"}')
        assert submit(source_map).is_success
        assert any(asset.get("map_status") == "CAPTURED_MAP" for asset in client.get(base + "/map").json()["assets"])
        assert next(item for item in refs(get) if item["match"] == "TEMPLATE")["original"]["file"] == "detail.ts"
        assert submit(record("/detail-chunk.js", resource="Script", at=1001)).is_success
        assert submit(record("/detail-chunk.js?v=other", resource="Script", at=999)).is_success
        original = {"file": "detail.ts", "line": 1, "column": 1}
        assert client.get(runtime_location + "0").json() == {"asset": js["id"], "original": original}
        missing = record("/missing-source", initiator=[{"url": SITE + "/missing.js", "line": 1, "column": 1}])
        assert submit(missing).is_success
        assert client.get(base + "/records/" + missing["id"] + "/initiators/0").json() == {"asset": None, "original": None}

        assert client.post(CAPTURE + sid + "/stop", headers=EXTENSION, json={"reason": "user"}).json()["state"] == "user"
        assert submit(record("/after-stop")).status_code == 409

    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as restarted:
        assert restarted.get(SESSIONS).json() == []
        assert [site["origin"] for site in restarted.get(SITES).json()] == [SITE]


def test_http_js_analysis_and_reviews_resume_after_restart(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[server]\n")
    review_action = {"X-Webmap-Action": "review"}
    base_url = "http://127.0.0.1:8765"

    def client():
        return TestClient(create_app(config), base_url=base_url, client=("127.0.0.1", 50000))

    def start(web, site):
        return web.post(CAPTURE + "start", headers=EXTENSION, json={"origin": site}).raise_for_status().json()

    def record(web, session, path, *, method="GET", status=200, resource="Fetch", text="PRIVATE_RESPONSE_12345",
               at=1000, initiator=(), item_id=None, json_body=False):
        origin = session["origin"]
        item = {
            "id": item_id or str(uuid4()), "url": origin + path, "document": origin + "/shop", "at": at,
            "resource": resource, "method": method, "status": status,
            "request_headers": {"Cookie": "session=PRIVATE_COOKIE_12345", "X-Capture-Fixture": "fixture-value"},
            "wire_request_headers": {"Authorization": "Bearer PRIVATE_WIRE_12345"},
            "request_body": {"state": "available", "text": "PRIVATE_REQUEST_12345"},
            "response_body": {"state": "available", "text": text},
            "initiator": list(initiator),
        }
        if json_body:
            media = {"Content-Type": "application/json"}
            item["wire_request_headers"].update(media)
            item["response_headers"] = media | {"Set-Cookie": "session=PRIVATE_SET_COOKIE"}
            item["request_body"]["text"] = '{"count":2,"name":"PRIVATE_PERSON","email":"private@example.com"}'
            item["response_body"]["text"] = (
                '{"items":[],"nested":{"token":"PRIVATE_TOKEN","이름":"PRIVATE_PERSON"},'
                '"debug":"PRIVATE_WIRE_12345","ok":true}'
            )
        web.post(CAPTURE + session["id"] + "/record", headers=EXTENSION, json=item).raise_for_status()
        return item

    path = "/api/items/{id}/detail"
    note = "  상세 조회 ?page=2\nCookie: SYNTHETIC_REVIEW_VALUE  "
    with client() as web:
        session = start(web, SITE)
        site = SITES + "/" + session["site"]
        chunk_file = "detail chunk.js"
        chunk_path = "/token/detail%20chunk.js?check=PRIVATE_ASSET_QUERY_12345"
        source = """
function detail(id) { return fetch(`/api/items/${id}/detail`); }
fetch('/api/items/preview?filter=demo');
const example = 'PRIVATE_JS_LITERAL_12345';
//# sourceMappingURL=detail-chunk.js.map?v=2
"""
        script = record(web, session, chunk_path, resource="Script", text=source)
        source_map = record(web, session, "/token/detail-chunk.js.map?v=2", text=json.dumps({
            "version": 3, "sources": ["src/components/detail.ts"], "names": [],
            "mappings": "AAAA;AACA;AACA;AACA;AACA",
        }))
        get = record(web, session, "/api/items/42/detail?check=PRIVATE_QUERY_12345", at=1100, json_body=True,
                     initiator=[{"url": script["url"], "line": 2, "column": 30, "function": "fixture.detail"}])
        repeat = record(web, session, chunk_path, resource="Script", text=source, at=1200)
        record(web, session, "/api/items/42/detail", method="POST", status=204)
        plain = record(web, session, "/api/token/SHORT_PRIVATE?check=PRIVATE_QUERY_12345", method="POST")
        # 지도 화면을 먼저 열지 않아도 정상 종료 시 JS 근거를 저장한다.
        web.post(CAPTURE + session["id"] + "/stop", headers=EXTENSION, json={}).raise_for_status()
        entries = {(row["method"], row["path"]): row for row in web.get(site + "/map").json()["routes"]}
        assert ("GET", "/api/items/preview") in entries
        get_route = site + "/routes/" + entries["GET", path]["id"]
        post_route = site + "/routes/" + entries["POST", path]["id"]
        assert web.patch(get_route, json={"state": "REVIEWED", "note": note, "version": 0}).status_code == 403
        review = {"state": "NEEDS_REVIEW", "note": note, "version": 0}
        assert web.patch(get_route, headers=review_action, json=review).json() == review | {"version": 1}
        assert web.patch(get_route, headers=review_action, json=review).status_code == 409
        assert web.get(post_route).json()["review"]["note"] == ""
        live = web.get(SESSIONS + "/" + session["id"] + "/records/" + get["id"]).raise_for_status().json()
        live_script = web.get(SESSIONS + "/" + session["id"] + "/records/" + script["id"]).raise_for_status().json()
        live_map = web.get(SESSIONS + "/" + session["id"] + "/records/" + source_map["id"]).raise_for_status().json()
        live_script_refs = web.get(SESSIONS + "/" + session["id"] + "/scripts/" + script["id"] + "/references").raise_for_status().json()
        live_record_url = SESSIONS + "/" + session["id"] + "/records/" + get["id"]
        saved_record_url = site + "/records/" + get["id"]
        live_refs = web.get(live_record_url + "/references").raise_for_status().json()
        assert any(row["match"] == "TEMPLATE" for row in live_refs)
        live_initiator = web.get(live_record_url + "/initiators/0").raise_for_status().json()
        assert live_initiator["original"]["file"] == "src/components/detail.ts"
        saved_record = web.get(site + "/records/" + get["id"]).raise_for_status().json()
        assert saved_record == live | {"archived": True}
        assert start(web, SITE)["id"] != session["id"]
        assert web.get(site + "/records/" + get["id"]).json() == saved_record

    with client() as restarted:
        assert restarted.get(SESSIONS).json() == []
        restored = restarted.get(get_route).json()
        assert restored["review"]["note"] == note
        assert restored["statuses"] == [{"side": "BROWSER", "code": 200}]
        assert any(item["file"] == chunk_file and item["function"] == "detail" and
                   item["original_file"] == "src/components/detail.ts" for item in restored["locations"])
        runtime = next(item for item in restored["locations"] if item["kind"] == "RUNTIME")
        assert (runtime["file"], runtime["function"]) == (chunk_file, "fixture.detail")
        assert (runtime["line"], runtime["column"], runtime["script"]["asset"]) == (2, 30, script["id"])
        js_map = restarted.get(site + "/map").json()
        assert {(row["id"], row["asset"], row["url"]) for row in js_map["scripts"]} == {
            (script["id"], script["id"], script["url"]),
            (repeat["id"], script["id"], repeat["url"]),
        }
        assert len(js_map["assets"]) == 1 and js_map["assets"][0]["status"] == "OK"
        js_url = site + "/scripts/" + script["id"]
        js = restarted.get(js_url).raise_for_status().json()
        assert {field: js[field] for field in live_script} == live_script
        assert restarted.get(site + "/records/" + script["id"]).json() == live_script | {"archived": True}
        assert restarted.get(site + "/records/" + source_map["id"]).json() == live_map | {"archived": True}
        assert not any(row["path"].endswith(".map") for row in js_map["routes"])
        assert js["references"] == live_script_refs
        archived = {"session": session["id"], "archived": True}
        assert restarted.get(saved_record_url + "/references").json() == [ref | archived for ref in live_refs]
        assert restarted.get(saved_record_url + "/initiators/0").json() == live_initiator
        call = next(item for item in js["references"] if item["kind"] == "CALL" and item["path"] == "/api/items/preview")
        assert call["line"] == 3 and source[slice(*call["range"])] == "fetch('/api/items/preview?filter=demo')"
        assert call["target"] == "/api/items/preview?filter=demo"
        assert call["url"] == script["url"] and call["original"]["file"] == "src/components/detail.ts"
        preview_route = entries["GET", "/api/items/preview"]["id"]
        assert call | archived in restarted.get(site + "/routes/" + preview_route + "/references").json()
        repeated = restarted.get(site + "/scripts/" + repeat["id"]).json()
        assert repeated["id"] == repeat["id"]
        assert repeated["references"] == js["references"]
        assert repeated["response_body"] == js["response_body"]
        assert restarted.get(site + "/records/" + get["id"]).json() == saved_record
        plain_saved = restarted.get(site + "/records/" + plain["id"]).raise_for_status().json()
        assert plain_saved["url"] == plain["url"]
        assert plain_saved["request_body"] == plain["request_body"]
        assert plain_saved["response_body"] == plain["response_body"]
        strings = restarted.post(site + "/strings", headers=ACTION, json={"query": "PRIVATE_JS_LITERAL"})
        group = strings.raise_for_status().json()["items"][0]
        assert group["count"] == 1
        occurrence = group["positions"][0]
        assert occurrence["asset"] == script["id"] and occurrence["archived"]
        assert occurrence["url"] == script["url"]
        assert source[slice(*occurrence["range"])] == "PRIVATE_JS_LITERAL_12345"
        assert restarted.get(SESSIONS + "/" + session["id"] + "/records/" + get["id"]).status_code == 404
        same = start(restarted, SITE)
        record(restarted, same, "/api/items/42/detail?check=PRIVATE_QUERY_12345", item_id=get["id"])
        record(restarted, same, "/api/items/43/detail", status=403)
        other = start(restarted, "http://localhost:4112")
        record(restarted, other, "/api/items/43/detail")
        rows = restarted.get(site + "/map").json()["routes"]
        assert sum(row["path"] == path and row["method"] == "GET" for row in rows) == 1
        retained = next(row for row in rows if (row["path"], row["method"]) == (path, "GET"))
        assert len(retained["records"]) == 2
        assert sum(row["id"] == get["id"] for row in retained["records"]) == 1
        assert next(row for row in retained["records"] if row["id"] == get["id"])["url"] == get["url"]
        assert restarted.get(site + "/records/" + get["id"]).json() == saved_record
        assert [row["code"] for row in restarted.get(get_route).json()["statuses"]] == [200, 403]
        wrong = SITES + "/" + other["site"] + "/routes/" + entries["GET", path]["id"]
        assert restarted.get(wrong).status_code == 404
        wrong_script = SITES + "/" + other["site"] + "/scripts/" + script["id"]
        assert restarted.get(wrong_script).status_code == 404
        assert restarted.get(get_route).json()["review"]["note"] == note

    with sqlite3.connect(tmp_path / "projects" / "기본 프로젝트" / "chrome-map.sqlite3") as db:
        dump = "\n".join(db.iterdump())
        assert db.execute("SELECT COUNT(*) FROM chrome_script_bodies").fetchone() == (1,)
        # Simulate the earlier archive format that saved an empty link filename and a grouped frame URL.
        message = json.loads(db.execute("SELECT message FROM chrome_records WHERE id=?", (get["id"],)).fetchone()[0])
        message["initiator"][0]["url"] = SITE + "/token/{id}"
        db.execute("UPDATE chrome_records SET message=? WHERE id=?", (json.dumps(message), get["id"]))
        db.execute("UPDATE chrome_runtime_links SET file='' WHERE script=?", (script["id"],))
    with client() as restarted:
        fallback = restarted.get(saved_record_url + "/initiators/0").raise_for_status().json()
        assert fallback == {"asset": script["id"], "original": None}
    for value in ("PRIVATE_JS_LITERAL_12345", "PRIVATE_COOKIE_12345", "PRIVATE_WIRE_12345", "private@example.com"):
        assert value in dump
    assert "/api/token/{id}" in dump


def test_http_visible_during_analysis_and_33rd_chunk_can_run_next(monkeypatch):
    session = Capture(uuid4(), SITE, EXTENSION["Origin"])
    chunks = [
        Record(id=uuid4(), url=f"{SITE}/chunk-{index}.js", document=SITE + "/",
               method="GET", at=1, resource="Script", request_body={"state": "none"},
               response_body={"state": "available", "text": str(index)})
        for index in range(33)
    ]
    request = Record(
        id=uuid4(), url=SITE + "/api/items", document=SITE + "/", method="GET", at=2,
        resource="Fetch", status=200, request_body={"state": "none"}, response_body={"state": "none"},
        initiator=[{"url": chunks[-1].url, "line": 1, "column": 1}],
    )
    session.records = {row.id: row for row in [*chunks, request]}
    started, release = Event(), Event()
    parsed = []

    def parse(text, _):
        parsed.append(text)
        if text == "0":
            started.set()
            assert release.wait(timeout=5)
        return {"status": "OK", "functions": [], "edges": [], "calls": [], "strings": [],
                "sensitive": [], "stringsLimited": False, "callsLimited": False}

    monkeypatch.setattr(chrome_capture, "parse_asset", parse)
    thread = Thread(target=session.snapshot, kwargs={"budget": 1})
    thread.start()
    try:
        assert started.wait(timeout=5)
        quick = session.current()
        assert all(asset["status"] == "PENDING" for asset in quick["assets"])
        assert any(route["path"] == "/api/items" for route in quick["routes"].values())
        session.prefer(request)
    finally:
        release.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert session.snapshot(budget=1)["pending"] == 31
    assert parsed == ["0", "32"]
    for _ in range(31):
        result = session.snapshot(budget=1)
    assert result["pending"] == 0 and len(result["assets"]) == 33
    assert all(asset["status"] == "OK" for asset in result["assets"])
    assert len(parsed) == 33


def test_existing_archive_migrates_and_same_origin_projects_are_isolated(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[server]\n")
    dbfile = tmp_path / "chrome-map.sqlite3"
    legacy = archive_route(SITE, "/api/items", "GET")["saved_id"]
    site = archive_site_id(SITE)
    with sqlite3.connect(dbfile) as db:
        db.executescript("""
            CREATE TABLE chrome_sites(id TEXT PRIMARY KEY, origin TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL);
            CREATE TABLE chrome_routes(id TEXT PRIMARY KEY, site TEXT REFERENCES chrome_sites(id),
                path TEXT, method TEXT, last_seen TEXT, UNIQUE(site,path,method));
            CREATE TABLE chrome_reviews(route TEXT PRIMARY KEY REFERENCES chrome_routes(id),
                state TEXT, note TEXT, version INTEGER);
            CREATE TABLE chrome_sources(route TEXT REFERENCES chrome_routes(id),source TEXT,
                PRIMARY KEY(route,source));
        """)
        db.execute("INSERT INTO chrome_sites VALUES (?,?,?)", (site, SITE, 1))
        db.execute("INSERT INTO chrome_routes VALUES (?,?,?,?,?)", (legacy, site, "/api/items", "GET", None))
        db.execute("INSERT INTO chrome_reviews VALUES (?,?,?,?)", (legacy, "NEEDS_REVIEW", "기존 메모", 1))
        db.execute("INSERT INTO chrome_sources VALUES (?,?)", (legacy, "HTTP"))
    initial_bytes = dbfile.read_bytes()

    def post(web, sid, path, generation="1"):
        auth = EXTENSION | {"X-Webmap-Capture-Generation": generation}
        row = {"id": str(uuid4()), "url": SITE + path, "document": SITE + "/", "method": "GET", "at": 1,
               "resource": "Fetch", "status": 200, "request_body": {"state": "none"},
               "response_body": {"state": "none"}}
        return web.post(CAPTURE + sid + "/record", headers=auth, json=row)

    projects = "/api/v1/chrome/projects"
    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as web:
        assert web.get(projects).json() == [{"id": "legacy", "name": "기존 Chrome 지도"}]
        original = SITES + "/" + site + "/routes/" + legacy
        assert web.get(original).json()["review"]["note"] == "기존 메모"
        assert dbfile.read_bytes() == initial_bytes
        assert web.get(SITES + "/" + site + "/map").is_success
        project_name = "별도 재점검 ?page=2"
        added = web.post(projects, headers=ACTION, json={"name": project_name}).raise_for_status().json()
        assert added["name"] == project_name
        opts = {"project": added["id"], "origin": SITE}
        started = web.post(CAPTURE + "start", headers=EXTENSION, json=opts).raise_for_status().json()
        sid = started["id"]
        assert post(web, sid, "/api/items").is_success
        saved = SITES + "/" + started["site"]
        separate = web.get(saved + "/map").raise_for_status().json()["routes"][0]
        assert separate["id"] != legacy
        assert web.get(saved + "/routes/" + separate["id"]).json()["review"]["note"] == ""
        assert web.post(CAPTURE + sid + "/stop", headers=EXTENSION, json={"reason": "detached"}).is_success
        assert web.post(CAPTURE + "start", headers=EXTENSION,
                        json=opts | {"project": "legacy", "resume": True}).status_code == 409
        resumed = web.post(CAPTURE + "start", headers=EXTENSION, json=opts | {"resume": True}).raise_for_status().json()
        assert resumed["id"] == sid and resumed["generation"] == 2
        assert post(web, sid, "/api/stale").status_code == 409
        assert post(web, sid, "/api/details", generation="2").is_success
        active = web.get(SESSIONS + "/" + sid + "/map").json()
        assert {route["path"] for route in active["routes"]} == {"/api/items", "/api/details"}
        header = EXTENSION | {"X-Webmap-Capture-Generation": "2"}
        assert web.post(CAPTURE + sid + "/stop", headers=header, json={"reason": "user"}).is_success
        assert web.post(CAPTURE + "start", headers=EXTENSION, json=opts | {"resume": True}).status_code == 409
    assert dbfile.read_bytes() == initial_bytes
    assert {path.parent.name for path in (tmp_path / "projects").glob("*/chrome-map.sqlite3")} == {
        "기존 Chrome 지도", "별도 재점검 _page=2"
    }
    restarted = ChromeProjects(tmp_path / "projects", dbfile)
    assert restarted.site(site).detail(site, legacy)["review"]["note"] == "기존 메모"
    assert {p["name"] for p in restarted.projects()} == {"기존 Chrome 지도", project_name}


def test_delete_project_preserves_other_project_and_does_not_restore_default(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[server]\n")
    project_api = "/api/v1/chrome/projects"
    action = {"X-Webmap-Action": "review"}
    base = "http://127.0.0.1:8765"

    def client():
        return TestClient(create_app(config), base_url=base, client=("127.0.0.1", 50000))

    def prepare(web, project, note):
        opened = web.post(CAPTURE + "start", headers=EXTENSION,
                          json={"origin": SITE, "project": project}).raise_for_status().json()
        sid = opened["id"]
        script = {
            "id": str(uuid4()), "url": SCRIPT, "document": SITE + "/", "at": 0,
            "method": "GET", "status": 200, "resource": "Script", "request_body": {"state": "none"},
            "response_body": {"state": "available", "text": "fetch('/api/items')"},
        }
        web.post(CAPTURE + sid + "/record", headers=EXTENSION, json=script).raise_for_status()
        row = {
            "id": str(uuid4()), "url": SITE + "/api/items", "document": SITE + "/", "at": 1,
            "method": "GET", "status": 200, "request_body": {"state": "none"},
            "response_body": {"state": "none"}, "initiator": [{"url": SCRIPT, "line": 1, "column": 1}],
        }
        web.post(CAPTURE + sid + "/record", headers=EXTENSION, json=row).raise_for_status()
        site = SITES + "/" + opened["site"]
        route = site + "/routes/" + web.get(site + "/map").json()["routes"][0]["id"]
        review = {"state": "NEEDS_REVIEW", "note": note, "version": 0}
        web.patch(route, headers=action, json=review).raise_for_status()
        return sid, route, site + "/scripts/" + script["id"]

    with client() as web:
        other = web.post(project_api, headers=ACTION, json={"name": "두 번째 프로젝트"}).raise_for_status().json()["id"]
        first_session, first_route, first_script = prepare(web, "legacy", "첫 프로젝트 메모")
        other_session, other_route, other_script = prepare(web, other, "두 번째 프로젝트 메모")
        legacy = project_api + "/legacy"
        assert web.delete(legacy).status_code == 403
        assert web.delete(legacy, headers=action | {"Origin": "https://foreign.invalid"}).status_code == 403
        assert web.delete(legacy, headers=action | {"Origin": base}).status_code == 409
        assert web.get(first_route).is_success
        web.post(CAPTURE + first_session + "/stop", headers=EXTENSION, json={}).raise_for_status()
        assert web.delete(legacy, headers=action | {"Origin": base}).status_code == 204
        assert web.get(first_route).status_code == 404
        assert web.get(first_script).status_code == 404
        assert web.get(other_script).json()["response_body"]["text"] == "fetch('/api/items')"
        assert web.get(SESSIONS + "/" + first_session + "/map").status_code == 404
        assert web.get(other_route).json()["review"]["note"] == "두 번째 프로젝트 메모"
        archives = ChromeProjects(tmp_path / "projects", tmp_path / "chrome-map.sqlite3")
        assert archives.project("legacy") is None
        assert len(web.get(SITES).json()) == 1
        assert web.post(CAPTURE + "start", headers=EXTENSION,
                        json={"origin": SITE, "project": "legacy"}).status_code == 404

    with client() as restarted:
        assert [item["id"] for item in restarted.get(project_api).json()] == [other]
        assert restarted.get(other_route).json()["review"]["note"] == "두 번째 프로젝트 메모"
        assert restarted.get(other_script).is_success
        assert restarted.get(SESSIONS + "/" + other_session + "/map").status_code == 404
        assert restarted.delete(project_api + "/" + other, headers=action).status_code == 204
        assert restarted.get(other_script).status_code == 404

    with client() as restarted:
        assert restarted.get(project_api).json() == []
        assert restarted.get(SITES).json() == []
        assert restarted.post(project_api, headers=ACTION, json={"name": "새 프로젝트"}).status_code == 201


def test_interrupted_migration_resumes_and_folder_names_are_portable(tmp_path, monkeypatch):
    dbfile = tmp_path / "chrome-map.sqlite3"
    old = ChromeStore(dbfile)
    project_id = uuid4().hex
    with old.database(write=True) as db:
        db.execute("INSERT INTO chrome_projects VALUES (?,?)", (project_id, "../테스트:2"))
    original = dbfile.read_bytes()
    root = tmp_path / "projects"
    store = ChromeProjects(root, dbfile)
    publish = store.publish

    def interrupt(*args):
        publish(*args)
        raise OSError("서버 종료")

    monkeypatch.setattr(store, "publish", interrupt)
    with pytest.raises(OSError, match="서버 종료"):
        store.projects()
    assert len(list(root.glob("*/chrome-map.sqlite3"))) == 1

    restarted = ChromeProjects(root, dbfile)
    assert {p["id"] for p in restarted.projects()} == {project_id, "legacy"}
    assert restarted.project(project_id).path.parent.name == "_테스트_2"
    assert dbfile.read_bytes() == original
    for name in ("CON.txt", "con.TXT"):
        created = restarted.create_project(name)
        assert restarted.project(created["id"]).path.parent.name.startswith("_")
    assert len({file.parent.name.casefold() for file in root.glob("*/chrome-map.sqlite3")}) == 4


def test_capture_connection_pause_and_automatic_resume(tmp_path):
    config = tmp_path / "capture.toml"
    config.write_text('[server]\nbrowser_token="7"\n')
    headers = EXTENSION | {"X-Webmap-Browser-Key": "7"}
    other_owner = headers | {"Origin": "chrome-extension://" + "b" * 32}
    start = {"project": "legacy", "origin": SITE, "resume": "auto"}
    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as web:
        def post(path, data=None, auth=headers):
            return web.post(CAPTURE + path, headers=auth, json=data or {})

        assert post("connect", auth=EXTENSION).status_code == 403
        assert post("connect", auth=headers | {"Origin": SITE}).status_code == 403
        assert post("connect").json() == {"projects": [{"id": "legacy", "name": "기본 프로젝트"}], "paused": []}
        assert web.get(SESSIONS).json() == []
        first = post("start", start).raise_for_status().json()
        sid = first["id"]
        row = {"id": str(uuid4()), "url": SITE + "/api/before", "document": SITE + "/", "at": 1, "method": "GET",
               "request_body": {"state": "none"}, "response_body": {"state": "none"}}
        assert post(sid + "/record", row).json()["record_count"] == 1
        assert post(sid + "/stop", {"reason": "paused", "dropped": 1}).json()["state"] == "paused"
        late = row | {"id": str(uuid4()), "url": SITE + "/api/during-pause"}
        assert post(sid + "/record", late).status_code == 409
        assert post("connect", auth=other_owner).json()["paused"] == []
        assert [item["id"] for item in post("connect").json()["paused"]] == [sid]
        assert post("start", start | {"origin": "http://localhost:4112"}).json()["id"] != sid
        resumed = post("start", start).raise_for_status().json()
        assert (resumed["id"], resumed["generation"], resumed["record_count"]) == (sid, 2, 1)
        assert post(sid + "/stop", {"reason": "user"}).status_code == 409
        generation = headers | {"X-Webmap-Capture-Generation": "2"}
        assert post(sid + "/stop", {"reason": "paused"}, generation).json()["state"] == "paused"
        ended = post(sid + "/stop", {"reason": "user"}, generation).raise_for_status().json()
        assert (ended["state"], ended["omitted"]) == ("user", 1)
        next_capture = post("start", start).raise_for_status().json()
        assert next_capture["id"] != sid and next_capture["site"] == first["site"]


def test_site_strings_merge_sessions_and_keep_file_project_site_boundaries(tmp_path):
    config = tmp_path / "capture.toml"
    config.write_text("[server]\n")
    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as web:
        def capture(origin, project="legacy"):
            opened = web.post(CAPTURE + "start", headers=EXTENSION,
                              json={"origin": origin, "project": project}).raise_for_status().json()
            file_id = str(uuid4())
            row = {"id": file_id, "url": origin + "/chunk.js", "document": origin + "/", "at": 1,
                   "method": "GET", "resource": "Script", "status": 200, "request_body": {"state": "none"},
                   "response_body": {"state": "available", "text": 'const a = "/fixture/shared";'}}
            web.post(CAPTURE + opened["id"] + "/record", headers=EXTENSION, json=row).raise_for_status()
            return opened, file_id

        other = web.post("/api/v1/chrome/projects", headers=ACTION,
                         json={"name": "별도 프로젝트"}).raise_for_status().json()["id"]
        first, first_asset = capture(SITE)
        second, second_asset = capture(SITE)
        capture(SITE, other)
        capture("http://localhost:4112")
        search = SITES + "/" + first["site"] + "/strings"
        assert web.post(search, json={}).status_code == 403
        page = web.post(search, headers=ACTION, json={"query": "/fixture/shared"}).raise_for_status().json()
        assert page["total"] == 1 and page["items"][0]["count"] == 2
        selected = {"selected": page["items"][0]["id"]}
        locations = web.post(search, headers=ACTION, json=selected).json()["items"][0]["positions"]
        assert {(row["session"], row["asset"]) for row in locations} == {
            (first["id"], first_asset), (second["id"], second_asset),
        }
        page = web.post(search, headers=ACTION, json=selected | {"asset": second_asset}).raise_for_status().json()
        assert page["total"] == 1 and page["items"][0]["positions"][0]["session"] == second["id"]


def test_subdomain_scope_captures_and_routes_cross_origin_js_and_http(tmp_path):
    config = tmp_path / "capture.toml"
    config.write_text("[server]\n")
    root_origin = "https://urbangreenfarm.co.kr"
    api_origin = "https://smartfarmagent.urbangreenfarm.co.kr"
    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as web:
        strict = web.post(CAPTURE + "start", headers=EXTENSION, json={"origin": root_origin}).raise_for_status().json()
        assert web.post(CAPTURE + strict["id"] + "/record", headers=EXTENSION, json={
            "id": str(uuid4()), "url": api_origin + "/api/weather", "document": root_origin + "/",
            "at": 1, "method": "GET", "request_body": {"state": "none"}, "response_body": {"state": "none"},
        }).status_code == 403
        web.post(CAPTURE + strict["id"] + "/stop", headers=EXTENSION, json={"reason": "user"}).raise_for_status()

        opened = web.post(CAPTURE + "start", headers=EXTENSION, json={
            "origin": root_origin, "scope_mode": "subdomains",
        }).raise_for_status().json()
        assert opened["scope_mode"] == "subdomains"
        sid = opened["id"]
        js_id = str(uuid4())
        js_text = (
            'const base = "https://smartfarmagent.urbangreenfarm.co.kr/api";'
            'fetch(`${base}/weather`);'
            'fetch(`${base}/market-options`);'
        )
        assert web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": js_id, "url": root_origin + "/assets/app.js", "document": root_origin + "/",
            "at": 1, "resource": "Script", "method": "GET", "status": 200,
            "request_body": {"state": "none"}, "response_body": {"state": "available", "text": js_text},
        }).status_code == 200
        sub_js = str(uuid4())
        sub_text = f'fetch("{api_origin}/api/from-subdomain");'
        web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": sub_js, "url": api_origin + "/assets/client.js", "document": root_origin + "/",
            "at": 1.5, "resource": "Script", "method": "GET", "status": 200,
            "request_body": {"state": "none"}, "response_body": {"state": "available", "text": sub_text},
        }).raise_for_status()
        root_live = web.get(f"{SESSIONS}/{sid}/map").raise_for_status().json()
        assert {asset["id"] for asset in root_live["assets"]} == {js_id}
        assert {script["id"] for script in root_live["scripts"]} == {js_id}
        weather = str(uuid4())
        assert web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": weather, "url": api_origin + "/api/weather", "document": root_origin + "/",
            "at": 2, "resource": "Fetch", "method": "GET", "status": 200,
            "request_body": {"state": "none"}, "response_body": {"state": "available", "text": '{"ok":true}'},
        }).status_code == 200
        repeated_weather = str(uuid4())
        web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": repeated_weather, "url": api_origin + "/api/weather", "document": root_origin + "/",
            "at": 3, "resource": "Fetch", "method": "GET", "status": 204,
            "request_body": {"state": "none"}, "response_body": {"state": "none"},
        }).raise_for_status()
        assert web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": str(uuid4()), "url": "https://other.co.kr/api/leak", "document": root_origin + "/",
            "at": 3, "resource": "Fetch", "method": "GET",
            "request_body": {"state": "none"}, "response_body": {"state": "none"},
        }).status_code == 403
        assert web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": str(uuid4()), "url": "https://outside.example.com/track", "document": root_origin + "/",
            "at": 4, "resource": "Fetch", "method": "GET",
            "request_body": {"state": "none"}, "response_body": {"state": "none"},
        }).status_code == 403
        accepted = web.get(f"{SESSIONS}/{sid}/records").raise_for_status().json()
        assert [row["id"] for row in accepted] == [repeated_weather, weather, sub_js, js_id]
        assert [(row["url"], row["status"], row["resource"]) for row in accepted[:2]] == [
            (api_origin + "/api/weather", 204, "Fetch"),
            (api_origin + "/api/weather", 200, "Fetch"),
        ]
        assert all("request_body" not in row and "response_body" not in row for row in accepted)
        web.post(CAPTURE + sid + "/stop", headers=EXTENSION, json={"reason": "user"}).raise_for_status()

        sites = {item["origin"]: item["id"] for item in web.get(SITES).raise_for_status().json()}
        assert root_origin + ":443" in sites
        assert api_origin + ":443" in sites
        api_site = sites[api_origin + ":443"]

        saved_map = web.get(f"{SITES}/{api_site}/map").raise_for_status().json()
        assert [(asset["id"], asset["status"], asset["indexed"]) for asset in saved_map["assets"]] == [
            (sub_js, "OK", True),
        ]
        routes = {route["path"]: route for route in saved_map["routes"]}
        assert "/api/weather" in routes
        assert set(routes["/api/weather"]["sources"]) == {"CALL", "HTTP"}
        assert "/api/market-options" in routes
        assert routes["/api/market-options"]["sources"] == ["CALL"]

        market_id = routes["/api/market-options"]["saved_id"]
        refs = web.get(f"{SITES}/{api_site}/routes/{market_id}/references").raise_for_status().json()
        assert len(refs) == 1 and refs[0]["asset"] == js_id
        script_body = web.get(f"{SITES}/{api_site}/scripts/{js_id}").raise_for_status().json()
        assert script_body["response_body"]["text"] == js_text
        weather_refs = web.get(f"{SITES}/{api_site}/records/{weather}/references").raise_for_status().json()
        assert any(ref["asset"] == js_id and ref["match"] == "EXACT" for ref in weather_refs)

        other = web.post("/api/v1/chrome/projects", headers=ACTION, json={"name": "격리"}).raise_for_status().json()["id"]
        other_open = web.post(CAPTURE + "start", headers=EXTENSION,
                              json={"origin": api_origin, "project": other}).raise_for_status().json()
        assert web.get(f"{SITES}/{other_open['site']}/scripts/{js_id}").status_code == 404

    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as restarted:
        site_url = f"{SITES}/{api_site}"
        script = restarted.get(f"{site_url}/scripts/{sub_js}").raise_for_status().json()
        assert script["response_body"]["text"] == sub_text
        assert any(ref["path"] == "/api/from-subdomain" and ref["kind"] == "CALL" for ref in script["references"])
        # The previous writer left the source intact but did not persist its analysis.
        for db_path in (tmp_path / "projects").glob("*/chrome-map.sqlite3"):
            with sqlite3.connect(db_path) as db:
                db.execute("UPDATE chrome_scripts SET analysis=NULL WHERE site=? AND id=?", (api_site, sub_js))
        assert restarted.get(site_url + "/map").raise_for_status().json()["assets"][0]["status"] == "INCOMPLETE"
        assert restarted.post(site_url + "/js/reanalyze", headers=ACTION, json={}).raise_for_status().json()["reanalyzed"] == 1
        restored = restarted.get(site_url + "/map").raise_for_status().json()["assets"][0]
        assert restored["status"] == "OK" and restored["indexed"]


def test_generic_base_url_wrappers_env_objects_and_route_string_preservation():
    from app.chrome_analysis import analyze_asset, parse_asset
    from types import SimpleNamespace

    filler = "\n".join(f'const label_{i} = "plain text {i}";' for i in range(8050))
    source = filler + """
        const env = { VITE_URL_API: "https://api.example.com" };
        const client = axios.create({ baseURL: `${env.VITE_URL_API}/v1` });
        const request = (opts) => new Promise((resolve) => {
            const extra = { timeout: 1000 };
            bundledClient({
                baseURL: "https://api.example.com/api",
                method: opts.method === void 0 ? "get" : opts.method,
                url: opts.url,
                ...extra,
            }).then(resolve);
        });
        function apiFetch(path, init) {
            return fetch(env.VITE_URL_API + path, init);
        }
        client.get("/users");
        client({ method: "POST", url: "/sessions" });
        request({ url: "/orders", method: "post" });
        request({ url: "/profile" });
        apiFetch("/health", { method: "HEAD" });
        const streamUrl = "https://api.example.com/cctv/cam101/";
    """
    parsed = parse_asset(source, None)
    row = SimpleNamespace(id="asset-1", url="https://app.example.com/assets/index.js")
    analyzed = analyze_asset(row, ["https://app.example.com/"], parsed)
    refs = {(r["kind"], r["method"], r["origin"], r["path"]) for r in analyzed["references"]}
    assert ("CALL", "GET", "https://api.example.com:443", "/v1/users") in refs
    assert ("CALL", "POST", "https://api.example.com:443", "/v1/sessions") in refs
    assert ("CALL", "POST", "https://api.example.com:443", "/api/orders") in refs
    assert ("CALL", "GET", "https://api.example.com:443", "/api/profile") in refs
    assert ("CALL", "HEAD", "https://api.example.com:443", "/health") in refs
    assert ("STRING", None, "https://api.example.com:443", "/cctv/cam101/") in refs


def test_destructured_fetch_and_two_stage_delegated_wrappers():
    from app.chrome_analysis import analyze_asset, parse_asset
    from types import SimpleNamespace

    source = """
        async function request({ endpoint: e, method: t }) {
            const opts = { method: t };
            return await fetch(`https://studio.example.com/api/admin${e}`, opts);
        }
        const get = (e) => request({ ...e, method: "GET" });
        const del = (e) => request({ ...e, method: "DELETE" });
        const query = (p) => "?" + p;
        get({ endpoint: "/serving/release/project" });
        get({ endpoint: "/serving/release" + query(1) });
        del({ endpoint: `/serving/release/${id}` });
        window.location.href = "/admin/signout";
    """
    parsed = parse_asset(source, None)
    row = SimpleNamespace(id="asset-2", url="https://studio.example.com/admin/_next/static/chunks/chunk.js")
    analyzed = analyze_asset(row, ["https://studio.example.com/"], parsed)
    refs = {(r["kind"], r["method"], r["origin"], r["path"]) for r in analyzed["references"]}
    assert ("CALL", "GET", "https://studio.example.com:443", "/api/admin/serving/release/project") in refs
    assert ("DYNAMIC", "GET", "https://studio.example.com:443", "/api/admin/serving/release{dynamic}") in refs
    assert ("DYNAMIC", "DELETE", "https://studio.example.com:443", "/api/admin/serving/release/{dynamic}") in refs
    assert ("NAVIGATION", None, "https://studio.example.com:443", "/admin/signout") in refs


def test_multi_hop_object_method_and_prefix_propagation():
    from app.chrome_analysis import analyze_asset, parse_asset
    from types import SimpleNamespace

    source = """
        const raw = (cfg) => fetch("https://api.any-site.com" + cfg.uri, { method: cfg.m });
        const send = (m, uri) => raw({ m, uri });
        const scoped = (m, path) => send(m, "/v2" + path);
        const api = {
            post: (uri) => scoped("POST", uri),
            get(uri) { return scoped("GET", uri); },
        };
        api.post("/orders");
        api.get("/users/me");
    """
    parsed = parse_asset(source, None)
    row = SimpleNamespace(id="asset-3", url="https://app.any-site.com/app.js")
    analyzed = analyze_asset(row, ["https://app.any-site.com/"], parsed)
    refs = {(r["kind"], r["method"], r["origin"], r["path"]) for r in analyzed["references"]}
    assert ("CALL", "POST", "https://api.any-site.com:443", "/v2/orders") in refs
    assert ("CALL", "GET", "https://api.any-site.com:443", "/v2/users/me") in refs


def test_html_document_forms_links_and_inline_scripts_are_mapped(tmp_path):
    config = tmp_path / "capture.toml"
    config.write_text("[server]\n")
    html = """<!doctype html>
<html><body>
  <form id="login" method="post" action="/api/login/process"></form>
  <form id="noop" method="post" action="#"></form>
  <a href="/dashboard">Dashboard</a>
  <a href="javascript:void(0)">Skip</a>
  <script type="application/json">{"path": "/ignored/json"}</script>
  <script>
    $.post("/api/session/check", {ok: 1});
    $.get("/api/ping");
  </script>
</body></html>"""
    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as web:
        opened = web.post(CAPTURE + "start", headers=EXTENSION, json={"origin": SITE}).raise_for_status().json()
        sid, site = opened["id"], opened["site"]
        web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": str(uuid4()), "url": SITE + "/web/login", "document": SITE + "/web/login",
            "at": 1, "resource": "Document", "media": "text/html", "method": "GET", "status": 200,
            "request_body": {"state": "none"}, "response_body": {"state": "available", "text": html},
        }).raise_for_status()
        web.post(CAPTURE + sid + "/stop", headers=EXTENSION, json={"reason": "user"}).raise_for_status()

        saved_map = web.get(f"{SITES}/{site}/map").raise_for_status().json()
        routes = {(r["method"], r["path"]): r["sources"] for r in saved_map["routes"]}
        assert "CALL" in routes["POST", "/api/login/process"]
        assert "CALL" in routes["POST", "/api/session/check"]
        assert "CALL" in routes["GET", "/api/ping"]
        assert "NAVIGATION" in routes[None, "/dashboard"]
        assert (None, "/ignored/json") not in routes
        assert ("POST", "/web/login") not in routes

        login_route_id = next(r["saved_id"] for r in saved_map["routes"] if r["path"] == "/api/login/process")
        detail = web.get(f"{SITES}/{site}/routes/{login_route_id}").raise_for_status().json()
        assert detail["locations"][0]["script"]["url"] == SITE + "/web/login"
        doc_rec = web.get(f"{SITES}/{site}/records/{detail['locations'][0]['script']['asset']}").raise_for_status().json()
        assert "/api/login/process" in doc_rec["response_body"]["text"]


def test_reanalyze_saved_js_updates_all_scripts_html_and_subdomains(tmp_path):
    config = tmp_path / "capture.toml"
    config.write_text("[server]\n")
    root_origin = "https://app.example.com"
    with TestClient(create_app(config), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as web:
        opened = web.post(CAPTURE + "start", headers=EXTENSION, json={"origin": root_origin}).raise_for_status().json()
        sid, site = opened["id"], opened["site"]
        web.post(CAPTURE + sid + "/record", headers=EXTENSION, json={
            "id": str(uuid4()), "url": root_origin + "/assets/main.js", "document": root_origin + "/",
            "at": 1, "resource": "Script", "method": "GET", "status": 200,
            "request_body": {"state": "none"},
            "response_body": {"state": "available", "text": 'const req=(e)=>fetch("https://api.example.com/v1"+e.u,{method:e.m});req({u:"/ping",m:"POST"});'},
        }).raise_for_status()
        web.post(CAPTURE + sid + "/stop", headers=EXTENSION, json={"reason": "user"}).raise_for_status()

        re = web.post(f"{SITES}/{site}/js/reanalyze", headers=ACTION).raise_for_status().json()
        assert re["reanalyzed"] >= 1
        sites = {item["origin"]: item["id"] for item in web.get(SITES).raise_for_status().json()}
        assert "https://api.example.com:443" in sites
        api_map = web.get(f"{SITES}/{sites['https://api.example.com:443']}/map").raise_for_status().json()
        assert any(r["method"] == "POST" and r["path"] == "/v1/ping" for r in api_map["routes"])


def test_vendor_and_noise_strings_filtered_while_calls_preserved():
    from app.chrome_analysis import analyze_asset, parse_asset
    from types import SimpleNamespace

    vendor_src = 'const a = "/web/cell"; const b = "/dhxeditor_"; fetch("/api/vendor-ping");'
    app_src = '''
        const ns = "http://www.w3.org/2000/svg";
        const imgs = "/resources/js/dhtmlxSuite_v51/codebase/imgs/";
        const root = "/";
        const real = "/api/logout/process";
    '''
    v_res = analyze_asset(
        SimpleNamespace(id="v1", url="https://app.example.com/js/dhtmlx_min.js"),
        ["https://app.example.com/"], parse_asset(vendor_src, None),
    )
    v_refs = {(r["kind"], r["path"]) for r in v_res["references"]}
    assert ("CALL", "/api/vendor-ping") in v_refs
    assert ("STRING", "/web/cell") not in v_refs
    assert ("STRING", "/dhxeditor_") not in v_refs

    a_res = analyze_asset(
        SimpleNamespace(id="a1", url="https://app.example.com/js/app.js"),
        ["https://app.example.com/"], parse_asset(app_src, None),
    )
    a_refs = {(r["kind"], r["path"]) for r in a_res["references"]}
    assert ("STRING", "/api/logout/process") in a_refs
    assert ("STRING", "/2000/svg") not in a_refs
    assert ("STRING", "/resources/js/dhtmlxSuite_v51/codebase/imgs/") not in a_refs
    assert ("STRING", "/") not in a_refs


def test_js_and_html_parameter_keys_extracted():
    from app.chrome_analysis import analyze_asset, analyze_html_document, parse_asset
    from types import SimpleNamespace

    js_source = """
        const payload = { userId: 1, otp: "123" };
        fetch("/api/verify", { method: "POST", body: JSON.stringify(payload) });
        const fd = new FormData();
        fd.append("avatar", fileInput);
        fd.set("note", "hi");
        fetch("/api/upload", { method: "POST", body: fd });
        axios.post("/api/items", { title: "a" }, { params: { lang: "ko" } });
        $.post("/api/jq", { token: "t" });
        $.get("/api/jq-get", { page: 1 });
        const request = (cfg) => axios({ baseURL: "https://api.example.com", method: cfg.method, url: cfg.url });
        request({ url: "/orders", method: "POST", params: { amount: 10 } });
    """
    analyzed = analyze_asset(
        SimpleNamespace(id="js1", url="https://app.example.com/app.js"),
        ["https://app.example.com/"], parse_asset(js_source, None),
    )
    by_path = {r["path"]: r["fields"] for r in analyzed["references"] if r["kind"] == "CALL"}
    assert by_path["/api/verify"] == [{"kind": "JSON 본문", "names": ["otp", "userId"], "source": "JS 호출식"}]
    assert by_path["/api/upload"] == [{"kind": "JSON 본문", "names": ["avatar", "note"], "source": "JS 호출식"}]
    assert by_path["/api/items"] == [
        {"kind": "query", "names": ["lang"], "source": "JS 호출식"},
        {"kind": "JSON 본문", "names": ["title"], "source": "JS 호출식"},
    ]
    assert by_path["/api/jq"] == [{"kind": "JSON 본문", "names": ["token"], "source": "JS 호출식"}]
    assert by_path["/api/jq-get"] == [{"kind": "query", "names": ["page"], "source": "JS 호출식"}]
    assert by_path["/orders"] == [{"kind": "JSON 본문", "names": ["amount"], "source": "JS 호출식"}]

    html = '<form method="post" action="/api/login/process"><input name="_csrf"><input name="userId"><select name="role"></select></form>'
    doc = SimpleNamespace(
        id="doc1", url="https://app.example.com/login", resource="Document", media="text/html",
        response_body=SimpleNamespace(state="available", text=html),
    )
    html_refs = analyze_html_document(doc)
    assert html_refs[0]["fields"] == [{"kind": "폼 본문", "names": ["_csrf", "role", "userId"], "source": "HTML 폼"}]
