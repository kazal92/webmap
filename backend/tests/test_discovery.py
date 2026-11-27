import json
import socket

from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import server_settings
from app.launcher import prepare_config
from app.launcher_config import options
from test_p1 import Fixture


def test_discovery_connect_filter_and_restart(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text("[server]\ndiscover_gori = true\n", encoding="utf-8")
    sources = [tmp_path / name for name in ("shop.sqlite3", "other.sqlite3", "empty.sqlite3")]
    for source in sources[:2]:
        source.touch()
    projects = [
        {"id": str(i), "name": source.stem, "db_path": str(source)}
        for i, source in enumerate(sources)
    ]
    monkeypatch.setattr("app.discovery.list_projects", lambda _exe: projects.copy())

    class History(Fixture):
        def __init__(self, project):
            super().__init__()
            urls = [
                "https://shop.invalid/api/items",
                "https://shop.invalid/api-v2/items",
                "https://admin.invalid/api/settings",
                "https://shop.invalid:8443/api/items",
                "https://other.invalid/outside",
            ] if project.source == sources[0] else ["https://shop.invalid/second"]
            self.rows = [
                dict(self.rows[-1], id=index, source="proxy", url=url)
                for index, url in reversed(list(enumerate(urls, 1)))
            ]

        def supplements(self):
            return [], [], [], None

    monkeypatch.setattr("app.sync.Gori", History)
    headers = {"X-Webmap-Action": "sync"}
    allowed = ["https://shop.invalid", "https://admin.invalid", "https://shop.invalid:8443"]

    def client():
        return TestClient(
            create_app(config, automatic=False),
            base_url="http://localhost",
            client=("127.0.0.1", 8765),
        )

    with client() as c:
        listing = c.get("/api/v1/gori/projects").json()
        shop, other, empty = listing["projects"]
        assert [row["state"] for row in (shop, other, empty)] == ["scope", "scope", "empty"]
        assert c.get("/api/v1/projects").json() == []
        assert not (tmp_path / "gori-projects").exists()
        assert "db_path" not in json.dumps(listing)
        connect = "/api/v1/gori/projects/" + shop["id"] + "/open"
        root = "/api/v1/projects/" + shop["id"]
        assert c.post(connect, headers=headers, json={}).status_code == 422
        assert c.post(connect, headers=headers, json={"origins": allowed}).status_code == 200
        for _ in range(2):
            assert c.post(root + "/sync", headers=headers).status_code == 200
        assert c.get(root + "/summary").json()["observations"] == 4
        params = {"target": "https://shop.invalid/api/?q=never-stored", "limit": 1}
        expected = ["/api/items"]
        endpoints = c.get(root + "/endpoints", params=params).json()
        assert [entry["path"] for entry in endpoints] == expected
        assert [entry["path"] for entry in c.get(root + "/map/sitemap", params=params).json()["endpoints"]] == expected
        assert [entry["path"] for entry in c.get(root + "/activity", params=params).json()["requests"]] == expected
        assert {
            node["label"]
            for node in c.get(root + "/map/graph", params=params).json()["nodes"]
            if node["kind"] == "ENDPOINT"
        } == {"GET /api/items"}
        assert len(c.get(root + "/map/sitemap", params={"target": "shop.invalid"}).json()["endpoints"]) == 3
        assert len(c.get(root + "/map/sitemap").json()["endpoints"]) == 4
        assert c.get(root + "/map/sitemap", params={"target": "https://user:pass@shop.invalid/"}).status_code == 422

        second = "/api/v1/projects/" + other["id"]
        assert c.post("/api/v1/gori/projects/" + other["id"] + "/open", headers=headers,
                      json={"origins": allowed}).status_code == 200
        assert c.post(second + "/sync", headers=headers).status_code == 200
        assert [e["path"] for e in c.get(second + "/endpoints").json()] == ["/second"]

        assert c.post(connect, headers=headers, json={"origins": ["https://shop.invalid"]}).status_code == 200
        assert c.get(root + "/activity").json()["requests"] == []
        assert c.post(root + "/sync", headers=headers).status_code == 200
        assert len(c.get(root + "/activity").json()["requests"]) == 2

    with client() as c:
        assert c.get("/api/v1/gori/projects").json()["projects"][0]["state"] == "open"
        assert c.post(connect, headers=headers, json={}).status_code == 200
        assert len(c.get(root + "/activity").json()["requests"]) == 2
        projects.pop(0)
        c.get("/api/v1/gori/projects?refresh=true")
        assert c.get(root + "/activity").status_code == 404


def test_existing_project_reused_when_gori_lists_same_database(tmp_path, monkeypatch):
    source = tmp_path / "source.sqlite3"
    source.touch()
    config = tmp_path / "config.toml"
    config.write_text(
        '[server]\ndiscover_gori = true\n[[projects]]\nid="old"\ngori_db="source.sqlite3"\n'
        'origins=["https://p0.invalid"]\nsafe_names=[]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.discovery.list_projects", lambda _exe: [
        {"id": "gori-old", "name": "My capture", "db_path": str(source)}
    ])
    with TestClient(
        create_app(config, automatic=False),
        base_url="http://localhost",
        client=("127.0.0.1", 8765),
    ) as c:
        assert c.get("/api/v1/gori/projects").json()["projects"] == [
            {"id": "old", "name": "My capture", "state": "ready", "editable": False}
        ]
        assert c.get("/api/v1/projects").json() == ["old"]


def test_launcher_creates_config_and_preserves_existing_settings(tmp_path):
    config = tmp_path / "Pentest Map 설정" / "config.toml"
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        busy = occupied.getsockname()[1]
        port = prepare_config(config, busy)
    assert port != busy
    assert server_settings(config) == {"port": port, "discover_gori": True}

    existing = '[server]\nport = 8888\n# 로컬 설정\n'
    config.write_text(existing, encoding="utf-8-sig")
    original = config.read_bytes()
    assert prepare_config(config, 8877) == 8888
    assert config.read_bytes() == original


def test_python_start_requires_scope_each_run_and_reuses_matching_cache(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text("[server]\nport = 8877\n", encoding="utf-8")
    source = tmp_path / "source.sqlite"
    source.touch()
    monkeypatch.setenv("WEBMAP_SELECT_SCOPE", "1")
    monkeypatch.setattr("app.discovery.list_projects", lambda _exe: [
        {"id": "capture", "name": "Shop", "db_path": str(source)}
    ])
    shop, admin = "https://shop.invalid:443", "https://admin.invalid:443"
    def project_metadata(_source, command, *args, **_kwargs):
        if command == "project scope":
            return {"enabled": False, "rules": []}
        assert command == "sitemap" and "--in-scope" not in args
        return [{"origin": shop, "endpoints": 2}, {"origin": admin, "endpoints": 1}]

    monkeypatch.setattr("app.discovery.read_project", project_metadata)

    class History(Fixture):
        def __init__(self, project):
            super().__init__()
            self.rows = [
                dict(self.rows[-1], id=i, source="proxy", url=url)
                for i, url in reversed(list(enumerate(
                    (shop + "/api/items", shop + "/other", admin + "/audit"), 1
                )))
            ]

        def supplements(self):
            return [], [], [], None

    monkeypatch.setattr("app.sync.Gori", History)
    headers = {"X-Webmap-Action": "sync"}

    def client():
        return TestClient(
            create_app(config, automatic=False), base_url="http://localhost",
            client=("127.0.0.1", 8877),
        )

    with client() as c:
        assert c.get("/map", follow_redirects=False).headers["location"] == "/start"
        assert 'id="chooser"' in c.get("/start").text
        item, = c.get("/api/v1/gori/projects").json()["projects"]
        root = "/api/v1/projects/" + item["id"]
        setup = "/api/v1/gori/projects/" + item["id"]
        assert c.get(root + "/map/sites").status_code == 404
        assert c.get(setup + "/sites").json()["origins"] == [admin, shop]
        for invalid in ([], ["https://unlisted.invalid"]):
            assert c.post(setup + "/open", headers=headers, json={"origins": invalid}).status_code == 422
        assert c.post(setup + "/open", headers=headers, json={"origins": [shop, admin]}).status_code == 200
        assert c.post(root + "/sync", headers=headers).status_code == 200
        assert c.get(root + "/map/sites").json() == [
            {"origin": admin, "endpoints": 1}, {"origin": shop, "endpoints": 2},
        ]
        seen = []
        for offset in range(2):
            page = c.get(root + "/map/sitemap", params={"target": shop, "limit": 1, "offset": offset}).json()
            assert len(page["endpoints"]) == 1
            seen.append(page["endpoints"][0]["path"])
            assert page["more"] is (offset == 0)
        assert sorted(seen) == ["/api/items", "/other"]
        assert c.get(root + "/map/sitemap", params={"target": shop, "limit": 1, "q": "other"}).json()["endpoints"][0]["path"] == "/other"
        both_scope = c.get(root + "/sync/status").json()["scope_version"]
        assert c.post(setup + "/open", headers=headers, json={"origins": [shop]}).status_code == 200
        assert c.post(root + "/sync", headers=headers).status_code == 200
        assert c.get(root + "/sync/status").json()["scope_version"] != both_scope
        assert c.get(root + "/map/sitemap", params={"target": admin}).json()["endpoints"] == []
        assert {r["origin"] for r in c.get(root + "/activity").json()["requests"]} == {shop}

    with client() as c:
        assert c.get("/api/v1/projects").json() == []
        assert c.get("/api/v1/gori/projects").json()["projects"][0]["state"] == "scope"
        assert c.post(setup + "/open", headers=headers, json={"origins": [admin, shop]}).status_code == 200
        assert c.get(root + "/summary").json()["observations"] == 3
        assert c.post(root + "/sync", headers=headers).status_code == 200
        assert c.get(root + "/summary").json()["observations"] == 3


def test_launcher_options_persist_without_exposing_browser_key(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    prepare_config(config, 8877)
    original = config.read_text(encoding="utf-8")
    monkeypatch.setenv("WEBMAP_SELECT_SCOPE", "1")
    with TestClient(
        create_app(config, automatic=False), base_url="http://localhost",
        client=("127.0.0.1", 8877),
    ) as c:
        key = "example-local-extension-key-for-testing"
        path = "/api/v1/launcher/settings"
        headers = {"X-Webmap-Action": "sync"}
        payload = {"port": 8850, "interval": 45, "browser_token": key}
        assert c.post(path, headers=headers, json=payload).json() == {"saved": True}
        data = c.get(path).json()
        assert data["browser_key_set"] is True
        assert key not in json.dumps(data)
        assert c.post(path, headers=headers, json={"port": 8851, "interval": 60}).status_code == 200
        assert options(config, 8877)["browser_token"] == key
        assert options(config, 8877)["port"] == 8851
        assert c.post(path, headers=headers, json={"port": 8851, "browser_token": "7"}).status_code == 200
        assert options(config, 8877)["browser_token"] == "7"
        assert c.post(path, headers=headers, json={"port": 8851, "browser_token": ""}).status_code == 200
        assert options(config, 8877)["browser_token"] == ""
        assert c.get(path).json()["browser_key_set"] is False
        assert config.read_text(encoding="utf-8") == original


def test_launcher_loopback_hosts_and_override_options(tmp_path, monkeypatch):
    from app import launcher
    from app.settings import listen_port, local_bind_host

    assert local_bind_host("localhost") == "127.0.0.1"
    assert local_bind_host("::1") == "::1"
    assert listen_port("47206") == 47206
    config = tmp_path / "config.toml"
    config.write_text("[server]\ndiscover_gori=true\n")
    with TestClient(create_app(config, automatic=False), base_url="http://127.0.0.1:47206",
                    client=("::1", 50000)) as client:
        assert client.get("/chrome-map", headers={"Host": "[::1]:47206"}).status_code == 200
        assert client.get("/chrome-map", headers={"Host": "[::1]evil.invalid:47206"}).status_code == 400
    with TestClient(create_app(config, automatic=False), base_url="http://127.0.0.1:47206",
                    client=("192.0.2.1", 50000)) as client:
        assert client.get("/chrome-map").status_code == 403

    observed = []
    monkeypatch.setattr(launcher, "launch", lambda *args: observed.append(args) or 0)
    monkeypatch.setattr("sys.argv", ["start.py", "--host", "::1", "--port", "47206", "--no-browser"])
    assert launcher.main() == 0
    assert observed == [(False, "::1", 47206)]
