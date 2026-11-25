import json
from dataclasses import replace
from pathlib import Path

import pytest
from app.gori import Gori
from app.main import create_app
from app.settings import load
from app.store import connect
from app.sync import Sync
from fastapi.testclient import TestClient

FIX = Path(__file__).parent / "fixtures/gori/p0/observed"


class Fixture:
    def __init__(self):
        self.rows = [
            json.loads(x) for x in (FIX / "history.jsonl").read_text().splitlines()
        ]
        self.limits = []

    def history(self, limit):
        self.limits.append(limit)
        return self.rows[:limit]

    def asset_digest(self, fid):
        return "a" * 64

    def supplements(self):
        return tuple(
            json.loads((FIX / (x + ".json")).read_text())
            for x in ("sitemap-params", "sitemap-js", "sitemap", "sitemap-export")
        )


@pytest.fixture
def config(tmp_path):
    file = tmp_path / "config.toml"
    example = (Path(__file__).parents[2] / "config.example.toml").read_text()
    file.write_text(
        example.replace("/absolute/path/to/gori-project.sqlite", "source.sqlite")
        .replace('["proxy"]', '["import"]')
        + '\nsafe_names = ["api","items","page","category","app.js","preview","old","v1","2026"]'
        + "\nunmasked_paths = []\nshow_raw_paths = false\n"
    )
    (tmp_path / "source.sqlite").touch()
    return file


def test_transaction_replay_and_privacy(config):
    p = load(config)["demo"]
    fx = Fixture()
    sample = fx.rows[-1]
    fx.rows = [
        dict(sample, id=i, url="https://p0.invalid/api/items?page=SECRET_VALUE")
        for i in range(100, 0, -1)
    ]
    sync = Sync(p, fx)
    sync.run()
    fx.rows.insert(
        0,
        dict(sample, id=101, url="https://p0.invalid/api/items?category=SECRET_VALUE"),
    )
    latest = fx.rows[0]
    fx.rows.insert(0, dict(latest, id=102, status="invalid"))
    with pytest.raises(RuntimeError):
        sync.run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 100
        assert db.execute("SELECT v FROM meta WHERE k='anchor'").fetchone()[0] == "100"
    fx.rows.pop(0)
    Sync(p, fx).run()
    Sync(p, fx).run(True)
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM endpoints").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 101
        assert (
            db.execute(
                "SELECT count(*) FROM changes WHERE kind='PARAMETER_ADDED' AND detail='query.category'"
            ).fetchone()[0]
            == 1
        )
        assert "SECRET_VALUE" not in "\n".join(db.iterdump())


def test_unmasked_paths_only_expose_exact_approved_paths(config):
    initial = load(config)["demo"]
    Sync(initial, Fixture())
    config.write_text(
        config.read_text().replace(
            "unmasked_paths = []", 'unmasked_paths = ["/api/catalog/products"]'
        )
    )
    project = load(config)["demo"]
    with pytest.raises(ValueError, match="새 프로젝트 ID"):
        Sync(project, Fixture())

    config.write_text(config.read_text().replace('id = "demo"', 'id = "readable"'))
    project = load(config)["readable"]
    fixture = Fixture()
    seed = fixture.rows[-1]
    fixture.rows = [
        dict(seed, id=2, url="https://p0.invalid/api/catalog/products/PRIVATE_ID"),
        dict(
            seed, id=1, url="https://p0.invalid/api/catalog/products?page=PRIVATE_QUERY"
        ),
    ]
    Sync(project, fixture).run()
    with connect(project) as db:
        paths = [r[0] for r in db.execute("SELECT path FROM endpoints ORDER BY path")]
        assert "/api/catalog/products" in paths
        assert len(paths) == 2
        assert "PRIVATE_" not in "\n".join(db.iterdump())
        assert (
            db.execute("SELECT path FROM flow_match_keys WHERE fid=1").fetchone()[0]
            == "/api/catalog/products"
        )


def test_scope_refs_methods_and_pending(config):
    p = load(config)["demo"]
    fx = Fixture()
    fx.rows.extend(
        [
            dict(fx.rows[0], id=70, url="https://p0.invalid:8443/out"),
            dict(fx.rows[0], id=71, url="http://p0.invalid/out"),
        ]
    )
    fx.rows[2]["status"] = None
    fx.rows[2]["state"] = "pending"
    s = Sync(p, fx)
    s.run()
    fx.rows[2].update(status=201, state="complete")
    s.run()
    fx.rows.pop(2)
    s.run(True)
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 4
        assert tuple(
            db.execute(
                "SELECT status,pending,missing FROM flows WHERE fid=2"
            ).fetchone()
        ) == (201, 0, 1)
        assert {
            r[0]
            for r in db.execute("SELECT method FROM endpoints WHERE path='/api/items'")
        } == {"GET", "POST"}
        assert (
            db.execute(
                "SELECT count(*) FROM refs WHERE path='/api/preview'"
            ).fetchone()[0]
            == 1
        )


def test_generation_and_window(config):
    p = load(config)["demo"]
    fx = Fixture()
    r = fx.rows[-1]
    fx.rows = [dict(r, id=i) for i in range(1000, 0, -1)]
    s = Sync(p, fx)
    s.run()
    assert fx.limits == [1000, 2000]
    fx.rows = [dict(r, id=i) for i in range(2200, 0, -1)]
    s.run()
    assert fx.limits[-2:] == [1000, 2000]
    fx.rows = [dict(r, id=1)]
    with pytest.raises(RuntimeError, match="generation"):
        s.run()
    Sync(replace(p, generation=2), fx).run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows WHERE fid=1").fetchone()[0] == 2


@pytest.mark.parametrize(
    "options,expected",
    [
        (b"--since=ID\n--before-id=ID", True),
        (b"--before-id=ID", False),
    ],
)
def test_history_help_detection_ignores_windows_codepage(
    monkeypatch, options, expected
):
    def help_output(args, *, timeout):
        assert args == ["gori", "run", "history", "--help"]
        assert timeout == 10
        return "History — 옵션\n".encode() + options

    monkeypatch.setattr("app.gori.subprocess.check_output", help_output)
    assert Gori(None).supports_since is expected


def test_adapter_partial_output(config, monkeypatch):
    import subprocess

    adapter = Gori(load(config)["demo"])
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, b'{"id":1}\n{', b""),
    )
    with pytest.raises(RuntimeError, match="history"):
        adapter.history(1000)


def test_api_auth_and_inventory(config, monkeypatch):
    monkeypatch.setattr("app.sync.Gori", lambda p: Fixture())
    app = create_app(config, automatic=False)
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as c:
        assert c.get("/test-results").status_code == 200
        assert c.get("/").status_code == 200
        base = "/api/v1/projects/demo"
        assert c.post(base + "/sync").status_code == 403
        assert (
            c.post(base + "/sync", headers={"X-Webmap-Action": "sync"}).status_code
            == 200
        )
        rows = c.get(base + "/endpoints").json()
        assert any(r["source"] == "JS 참조" and r["method"] == "UNKNOWN" for r in rows)
        assert c.get(base + "/summary").json() == {"endpoints": 4, "observations": 4}
        with TestClient(
            app, base_url="http://localhost", client=("192.0.2.5", 50001)
        ) as remote:
            assert remote.get("/").status_code == 403
        assert c.get("/api/v1/projects/other/summary").status_code == 404
        assert c.get(base + "/endpoints/1").json()["parameters"]


def test_scale_privacy_route_groups(config):
    p = load(config)["demo"]
    fx = Fixture()
    sample = fx.rows[-1]
    fx.rows = [
        dict(
            sample,
            id=i,
            url=f"https://p0.invalid/v1/2026/customer-{i % 1000}?page=PRIVATE",
        )
        for i in range(10000, 0, -1)
    ]
    p = replace(p, groups={"/v1/2026": "archive"})
    Sync(p, fx).run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 10000
        assert (
            db.execute(
                "SELECT count(*) FROM endpoints WHERE path LIKE '/v1/2026/%'"
            ).fetchone()[0]
            == 1000
        )
        assert not db.execute(
            "SELECT 1 FROM endpoints WHERE path LIKE '%customer-%'"
        ).fetchone()
    Sync(replace(p, groups={}), fx)
    with connect(p) as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT version,label FROM route_overrides ORDER BY version"
            )
        ] == [(1, "archive"), (2, None)]


def test_failed_history_and_changed_fingerprint(config, monkeypatch):
    p = load(config)["demo"]
    source = Fixture()
    engine = Sync(p, source)
    engine.run()
    with connect(p) as db:
        before = dict(db.execute("SELECT k,v FROM meta"))
    with monkeypatch.context() as m:

        def fail(limit):
            raise RuntimeError("Gori history 조회 실패")

        m.setattr(source, "history", fail)
        with pytest.raises(RuntimeError):
            engine.run()
    source.rows[0]["created_at"] += 1
    with pytest.raises(RuntimeError, match="generation"):
        engine.run()
    with connect(p) as db:
        after = dict(db.execute("SELECT k,v FROM meta"))
        assert (before["anchor"], before["anchor_hash"]) == (
            after["anchor"],
            after["anchor_hash"],
        )
        assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 1


def test_unusable_origin_and_unavailable_export(config, monkeypatch):
    p = load(config)["demo"]
    fixture = Fixture()
    fixture.rows.insert(0, dict(fixture.rows[0], id=20, url="https:///broken"))
    adapter = Gori(p)

    def read(command, *args, lines=False):
        if command == "sitemap export":
            raise RuntimeError("Gori sitemap export 조회 실패")
        return []

    monkeypatch.setattr(adapter, "read", read)
    monkeypatch.setattr(fixture, "supplements", adapter.supplements)
    Sync(p, fixture).run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 4
        assert (
            "OpenAPI 조회 실패"
            in db.execute("SELECT v FROM meta WHERE k='inventory_note'").fetchone()[0]
        )


def test_deferred_commit_failure_recovery(config):
    p = load(config)["demo"]
    fixture = Fixture()
    sync = Sync(p, fixture)
    sync.run()
    with connect(p) as db:
        before = list(db.iterdump())
        # 이 제약은 커서를 기록한 뒤 실제 COMMIT 시점에만 실패한다.
        db.executescript("""
          CREATE TABLE commit_guard(ep INTEGER REFERENCES endpoints(id) DEFERRABLE INITIALLY DEFERRED);
          CREATE TRIGGER fail_final_write AFTER INSERT ON meta WHEN NEW.k='last_success'
          BEGIN INSERT INTO commit_guard VALUES(-1); END;
        """)
    fixture.rows.insert(
        0, dict(fixture.rows[0], id=5, url="https://p0.invalid/new?page=secret")
    )
    with pytest.raises(RuntimeError):
        sync.run()
    with connect(p) as db:
        assert db.execute("SELECT v FROM meta WHERE k='anchor'").fetchone()[0] == "4"
        for table in ("flows", "endpoints", "changes", "parameters"):
            prefix = f'INSERT INTO "{table}"'
            assert [s for s in db.iterdump() if s.startswith(prefix)] == [
                s for s in before if s.startswith(prefix)
            ]
        db.execute("DROP TRIGGER fail_final_write")
    Sync(p, fixture).run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows WHERE fid=5").fetchone()[0] == 1
        assert db.execute("SELECT v FROM meta WHERE k='anchor'").fetchone()[0] == "5"


def test_anchor_deletion_with_surviving_witness(config):
    p = load(config)["demo"]
    fx = Fixture()
    Sync(p, fx).run()
    fx.rows.pop(0)
    Sync(p, fx).run()
    with connect(p) as db:
        assert db.execute("SELECT missing FROM flows WHERE fid=4").fetchone()[0] == 1
        assert db.execute("SELECT v FROM meta WHERE k='anchor'").fetchone()[0] == "3"


def test_route_merge_split_and_origin_isolation(config):
    p = load(config)["demo"]
    p = replace(
        p, origins=p.origins | {"http://p0.invalid:80", "https://p0.invalid:8443"}
    )
    fx = Fixture()
    sample = fx.rows[-1]
    fx.rows = [
        dict(sample, id=i, url=url)
        for i, url in enumerate(
            [
                "https://p0.invalid/api/items/381",
                "https://p0.invalid/api/items/9d069e96-b6db-4c6d-8571-22a12c959d52",
                "http://p0.invalid/api/items/381",
                "https://p0.invalid:8443/api/items/381",
                "https://p0.invalid/v1/2026",
            ],
            1,
        )
    ][::-1]
    Sync(p, fx).run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM inventory_http").fetchone()[0] == 5
        members = db.execute(
            "SELECT DISTINCT path FROM endpoints JOIN route_candidates ON ep=id WHERE pattern='/api/items/{id}'"
        ).fetchall()
        assert len(members) == 2
        assert db.execute("SELECT count(*) FROM route_candidates").fetchone()[0] == 4
    Sync(replace(p, groups={r[0]: "/api/items/{id}" for r in members}), fx)
    with connect(p) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM inventory_http WHERE path='/api/items/{id}'"
            ).fetchone()[0]
            == 3
        )
    Sync(p, fx)
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM inventory_http").fetchone()[0] == 5
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 5


def test_first_page_latency_at_scale(config, monkeypatch):
    from time import perf_counter

    p = load(config)["demo"]
    fx = Fixture()
    sample = fx.rows[-1]
    fx.rows = [
        dict(sample, id=i, url=f"https://p0.invalid/api/items/{i % 1000}")
        for i in range(10000, 0, -1)
    ]
    monkeypatch.setattr("app.sync.Gori", lambda project: fx)
    Sync(p, fx).run()
    with TestClient(
        create_app(config, automatic=False),
        base_url="http://localhost",
        client=("127.0.0.1", 50000),
    ) as client:
        start = perf_counter()
        page = client.get("/api/v1/projects/demo/endpoints").raise_for_status().json()
        elapsed = perf_counter() - start
        print(f"10,000 Flow / 1,000 Endpoint: 첫 50행 {elapsed:.3f}초")
        assert len(page) == 50 and elapsed < 1


def test_static_resources_skip_storage_but_advance_checkpoint(config):
    p = load(config)["demo"]
    fx = Fixture()
    sample = fx.rows[-1]
    params, refs, sitemap, export = fx.supplements()
    refs.append(dict(refs[0], url="https://p0.invalid/assets/logo.svg"))
    fx.supplements = lambda: (params, refs, sitemap, export)
    for i, tail in enumerate(
        [
            "api/items?download=style.css",
            "assets/base%2ECSS?v=1",
            "assets/photo.webp",
            "fonts/main.woff2",
            "app.js.map",
        ],
        5,
    ):
        fx.rows.insert(0, dict(sample, id=i, url="https://p0.invalid/" + tail))
    s = Sync(p, fx)
    s.run()
    s.run(True)
    with connect(p) as db:
        assert {r[0] for r in db.execute("SELECT fid FROM flows")} == {1, 2, 3, 4, 5}
        assert db.execute("SELECT count(*) FROM endpoints").fetchone()[0] == 4
        assert {r[0] for r in db.execute("SELECT path FROM refs")} == {
            "/api/items",
            "/api/preview",
        }
        assert db.execute("SELECT v FROM meta WHERE k='anchor'").fetchone()[0] == "9"


class CursorFixture(Fixture):
    supports_since = True

    def __init__(self):
        super().__init__()
        self.cursors = []

    def history_at(self, fid):
        return next((r for r in self.rows if r["id"] == fid), None)

    def history_since(self, cursor, limit):
        self.cursors.append(cursor)
        return sorted(
            (r for r in self.rows if r["id"] > cursor), key=lambda r: r["id"]
        )[:limit]


def test_native_since_pagination_and_late_response(config):
    p = load(config)["demo"]
    fx = CursorFixture()
    sync = Sync(p, fx)
    sync.run()
    sample = fx.rows[-1]
    fx.rows = [
        dict(
            sample,
            id=fid,
            state="pending" if fid == 1005 else "complete",
            status=None if fid == 1005 else 200,
        )
        for fid in range(1006, 4, -1)
    ] + fx.rows
    sync.run()
    assert fx.cursors == [0, 4, 1004]
    assert not fx.limits
    pending = next(r for r in fx.rows if r["id"] == 1005)
    pending.update(status=200, state="complete")
    sync.run()
    assert fx.limits == [1000, 2000]
    sync.run()
    assert fx.cursors[-1] == 1006
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 1006
        assert tuple(
            db.execute("SELECT status,pending FROM flows WHERE fid=1005").fetchone()
        ) == (200, 0)
        assert db.execute("SELECT v FROM meta WHERE k='anchor'").fetchone()[0] == "1006"


def test_native_since_page_failure_rolls_back(config, monkeypatch):
    p = load(config)["demo"]
    fx = CursorFixture()
    sync = Sync(p, fx)
    sync.run()
    sample = fx.rows[-1]
    fetch = fx.history_since
    fx.rows = [dict(sample, id=i) for i in range(1006, 4, -1)] + fx.rows

    def bad_page(cursor, limit):
        if cursor == 1004:
            return [dict(sample, id=cursor)]
        return fetch(cursor, limit)

    with monkeypatch.context() as patch:
        patch.setattr(fx, "history_since", bad_page)
        with pytest.raises(RuntimeError):
            sync.run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 4
        assert db.execute("SELECT v FROM meta WHERE k='anchor'").fetchone()[0] == "4"
    sync.run()
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM flows").fetchone()[0] == 1006


def test_project_raw_path_display_switch_keeps_masked_storage(config, monkeypatch):
    path = "/api/orders/12345"
    source = "https://p0.invalid"
    fixture = Fixture()
    fixture.rows = [
        dict(fixture.rows[-1], id=1, url=source + path + "?page=SECRET_VALUE")
    ]
    fixture.javascript_references = lambda: [
        {"url": source + "/api/draft/next?key=SECRET_VALUE"}
    ]
    monkeypatch.setattr("app.sync.Gori", lambda p: fixture)
    p = load(config)["demo"]
    Sync(p, fixture).run()
    url = "/api/v1/projects/demo"
    options = {"base_url": "http://localhost", "client": ("127.0.0.1", 50000)}

    with TestClient(create_app(config, automatic=False), **options) as client:
        masked = client.get(url + "/endpoints").raise_for_status().json()[0]
        assert masked["path"] != path
    base_config = config.read_text()
    config.write_text(
        base_config.replace("show_raw_paths = false", "show_raw_paths = true")
    )
    with TestClient(create_app(config, automatic=False), **options) as client:
        response = client.get(url + "/endpoints", params={"q": "orders"})
        row = response.raise_for_status().json()[0]
        assert row["path"] == path and row["id"] == masked["id"]
        assert (
            "SECRET_VALUE" not in response.text
            and response.headers["cache-control"] == "no-store"
        )
        assert (
            client.get(url + "/endpoints/1").raise_for_status().json()["path"] == path
        )
        graph = (
            client.get(url + "/map/graph", params={"q": "orders"})
            .raise_for_status()
            .json()
        )
        assert any(
            n["kind"] == "ENDPOINT" and n["label"].endswith(path)
            for n in graph["nodes"]
        )
        assert path not in client.get(url + "/map/inventory.csv").text
    config.write_text(base_config)
    with TestClient(create_app(config, automatic=False), **options) as client:
        assert client.get(url + "/endpoints").raise_for_status().json()[0] == masked
    with connect(p) as db:
        dump = "\n".join(db.iterdump())
        assert path not in dump and "SECRET_VALUE" not in dump


def test_default_display_uses_gori_paths_and_parameter_names(config, monkeypatch):
    config.write_text("\n".join(
        line for line in config.read_text().splitlines()
        if not line.startswith(("safe_names", "show_raw_paths", "unmasked_paths"))
    ))
    p = load(config)["demo"]
    fixture = Fixture()
    sample = fixture.rows[-1]
    origin = "https://p0.invalid"
    path = "/api/items/42"
    asset = "/detail-chunk.js"
    fixture.rows = [
        dict(sample, id=3, url=origin + "/older.js", content_type="application/javascript"),
        dict(sample, id=2, url=origin + asset, content_type="application/javascript"),
        dict(sample, id=1, url=origin + path + "?page=PRIVATE_QUERY_VALUE"),
    ]
    fixture.supplements = lambda: ([], [], [], None)
    common = dict(
        scheme="https", host="p0.invalid", port=443, path=path, method=sample["method"],
        location="query", first_flow_id=1, last_flow_id=1, samples=["PRIVATE_SAMPLE_VALUE"],
    )
    fixture.parameter_metadata = lambda: [
        dict(common, name="page"),
        dict(common, location="headers", name="Content-Type"),
        dict(common, location="cookies", name="session_id"),
        dict(common, name="outside", host="outside.invalid"),
        dict(common, name="unobserved", first_flow_id=999, last_flow_id=999),
    ]
    monkeypatch.setattr("app.sync.Gori", lambda _: fixture)
    Sync(p, fixture).run()
    fixture.rows.pop(0)  # 옛 JS 관찰은 지도에 남아 있지만 Gori 원문은 없다.
    root = "/api/v1/projects/demo"
    with TestClient(
        create_app(config, automatic=False), base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:
        row, = client.get(root + "/endpoints", params={"q": path}).raise_for_status().json()
        detail = client.get(root + "/endpoints/" + str(row["id"])).raise_for_status()
        assert detail.json()["path"] == path
        assert {(r["location"], r["name"]) for r in detail.json()["parameters"]} == {
            ("query", "page"), ("headers", "Content-Type"), ("cookies", "session_id")
        }
        assert "PRIVATE_" not in detail.text and "{masked" not in detail.text
        changes = client.get(root + "/changes").raise_for_status()
        subjects = {r["subject"] for r in changes.json() if r["kind"] == "JS_ASSET_NEW_VERSION"}
        assert subjects == {"https://p0.invalid:443" + asset, "경로 미확인"}
        assert "{masked" not in changes.text

    with connect(p) as db:
        dump = "\n".join(db.iterdump())
        assert "PRIVATE_" not in dump
        assert "Content-Type" not in dump and "session_id" not in dump and path not in dump
        assert "{masked-" in dump


def test_recent_requests_and_sync_exclusion_counts(config, monkeypatch):
    fx = Fixture()
    sample = fx.rows[-1]
    fx.rows = [
        dict(sample, id=4, url="https://outside.invalid/api/items"),
        dict(sample, id=3, url="https://p0.invalid/assets/base.css"),
        dict(sample, id=2, url="https://p0.invalid/api/items"),
        dict(sample, id=1, url="https://p0.invalid/api/items"),
    ]
    monkeypatch.setattr("app.sync.Gori", lambda _: fx)
    base = "/api/v1/projects/demo"
    with TestClient(
        create_app(config, automatic=False),
        base_url="http://localhost",
        client=("127.0.0.1", 50000),
    ) as client:
        client.post(
            base + "/sync", headers={"X-Webmap-Action": "sync"}
        ).raise_for_status()
        activity = client.get(base + "/activity").raise_for_status().json()
        assert activity["sync"]["anchor"] == "4"
        assert activity["sync"]["last_cycle"] == {
            "new": 1,
            "repeat": 1,
            "static": 1,
            "out_of_scope": 1,
        }
        requests = activity["requests"]
        assert [r["fid"] for r in requests] == [2, 1]
        assert [r["first"] for r in requests] == [0, 1]
        assert all(r["observations"] == 2 for r in requests)


def test_observed_openapi_keeps_structure_only(config):
    from app.observed_schema import api_sample, update_samples

    p = load(config)["demo"]
    Sync(p, Fixture())
    document = {
        "servers": [{"url": "https://p0.invalid"}],
        "paths": {
            "/api/items": {
                "post": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "page": {
                                                "type": "integer",
                                                "example": "EXAMPLE_PRIVATE",
                                            },
                                            "SENSITIVE_PROPERTY_NAME": {
                                                "type": "string"
                                            },
                                        },
                                        "description": "EXAMPLE_PRIVATE",
                                    }
                                }
                            }
                        }
                    },
                }
            }
        },
    }
    with connect(p) as db:
        secret = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()[0]
        update_samples(db, p, secret, document)
        saved = api_sample(db, p, "https://p0.invalid:443", "/api/items", "POST")
        schema = saved["payload"]["responses"]["200"]["application/json"]
        assert schema == {
            "type": "object",
            "properties": {"page": {"type": "integer"}},
            "other_properties": 1,
        }
        assert "EXAMPLE_PRIVATE" not in "\n".join(db.iterdump())
        assert "SENSITIVE_PROPERTY_NAME" not in "\n".join(db.iterdump())


def test_analysis_gaps_use_available_original_file_path(config, monkeypatch):
    config.write_text(
        config.read_text().replace("show_raw_paths = false", "show_raw_paths = true")
    )
    fixture = Fixture()
    source = "https://p0.invalid"
    visible = "/assets/build/product-detail.chunk.js"
    unavailable = "/assets/build/older.chunk.js"
    template = fixture.rows[-1] | {"content_type": "application/javascript"}
    fixture.rows = [
        dict(template, id=2, url=source + visible + "?key=SYNTHETIC_PRIVATE"),
        dict(template, id=1, url=source + unavailable),
    ]
    monkeypatch.setattr("app.sync.Gori", lambda _: fixture)
    app = create_app(config, automatic=False)
    project = load(config)["demo"]
    Sync(project, fixture).run()
    fixture.rows.pop()
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:
        response = client.get("/api/v1/projects/demo/map/overview").raise_for_status()
        gaps = {gap["flow"]: gap for gap in response.json()["scope"]["gaps"]}
        assert gaps[2]["kind"] == "UNANALYZED"
        assert gaps[2]["file"] == visible
        assert gaps[1]["raw_file_unavailable"]
        assert "SYNTHETIC_PRIVATE" not in response.text
    with connect(project) as db:
        assert visible not in "\n".join(db.iterdump())


def test_parameter_only_update_and_flow_lookup(config, monkeypatch):
    fixture = Fixture()
    params, refs, trees, schema = fixture.supplements()
    fixture.supplements = lambda: (params, refs, trees, schema)
    excluded = dict(
        fixture.rows[-1], id=101, url="https://other.invalid/SECRET_EXCLUDED"
    )
    pending = dict(fixture.rows[-1], id=102)
    fixture.lookup_flow = lambda fid: {101: excluded, 102: pending}.get(fid)
    monkeypatch.setattr("app.sync.Gori", lambda _: fixture)
    app = create_app(config, automatic=False)
    base = "/api/v1/projects/demo"
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:

        def sync():
            return (
                client.post(base + "/sync", headers={"X-Webmap-Action": "sync"})
                .raise_for_status()
                .json()
            )

        before = sync()
        observations = (
            client.get(base + "/activity").raise_for_status().json()["requests"]
        )
        assert client.get(base + "/map/locate/101").json() == {
            "state": "excluded",
            "reason": "out_of_scope",
        }
        assert "SECRET_EXCLUDED" not in client.get(base + "/map/locate/101").text
        assert client.get(base + "/map/locate/102").json() == {"state": "awaiting_sync"}
        located = client.get(base + "/map/locate/2").json()
        assert located["state"] == "observed"

        param = dict(params[1], name="old", first_flow_id=105, last_flow_id=2)
        params += [param, dict(param, name="PRIVATE_PARAMETER_NAME")]
        after = sync()
        assert after["capture_revision"] == before["capture_revision"]
        assert after["map_revision"] > before["map_revision"]
        assert client.get(base + "/activity").json()["requests"] == observations
        detail = client.get(
            base + "/endpoints/" + str(located["endpoint_id"])
        ).raise_for_status()
        assert {
            "location": "json",
            "name": "old",
            "sources": ["GORI_PARAMS"],
        } in detail.json()["parameters"]
        assert detail.json()["parameter_filters"] == [
            {"location": "json", "source": "GORI_PARAMS"}
        ]
        assert "PRIVATE_PARAMETER_NAME" not in detail.text
        assert sync()["map_revision"] == after["map_revision"]
