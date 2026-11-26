import json

from app.correlation import recompute
from app.main import create_app
from app.settings import load
from app.store import connect
from app.system_map import PAGE_SIZE, graph_data
from fastapi.testclient import TestClient
from test_p3 import browser_rows, insert_flows, setup


def test_card_map_uses_recorded_connections_and_responses(tmp_path):
    config, project = setup(tmp_path)
    app = create_app(config, automatic=False)
    request = {"path": "/api/items", "resource": "xmlhttprequest"}
    post = request | {"method": "POST", "request_id": "1"}
    listing = request | {"method": "GET", "request_id": "2"}
    again = listing | {"request_id": "3"}
    sid, events = browser_rows(
        project,
        [
            (0, "SESSION_START", {"feature": "상세 보기"}),
            (10, "PAGE_VIEW", {}),
            (15, "CLICK", {"label": "상세 보기"}),
            (21, "NETWORK_REQUEST", post),
            (26, "NETWORK_REQUEST", listing),
            (29, "NETWORK_RESPONSE", listing | {"frame": 2, "status": 500}),
            (31, "NETWORK_RESPONSE", listing | {"status": 200}),
            (41, "NETWORK_RESPONSE", post | {"status": 200}),
            (45, "NETWORK_REQUEST", request | {"path": "/shop", "method": "GET", "resource": "script"}),
            (5000, "SPA_NAVIGATION", {"path": "/api/items"}),
            (5005, "CLICK", {"path": "/api/items", "label": "상세 보기"}),
            (5010, "NETWORK_REQUEST", again),
            (5040, "NETWORK_RESPONSE", again | {"status": 200}),
            (10000, "NETWORK_REQUEST", listing | {"request_id": "7"}),
        ],
    )
    insert_flows(project, [(1, 21, "/api/items", "POST"), (2, 26, "/api/items", "GET"),
                           (3, 5010, "/api/items", "GET")])
    recompute(project, sid)
    url = f"/api/v1/projects/shop/map/sessions/{sid}/cards"
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        data = client.get(url).raise_for_status().json()
        assert [group["path"] for group in data["groups"]] == ["/shop", "/api/items"]
        assert len(data["moves"]) == 1
        move = data["moves"][0]
        assert (move["from_event"], move["id"]) == (events[1]["event_id"], events[9]["event_id"])
        first, second = data["groups"]
        click = first["actions"][0]
        assert click["id"] == events[2]["event_id"]
        assert click["kind"] == "CLICK"
        post_row, get_row = click["requests"]
        assert post_row["flow"]["id"] == 1 and post_row["response"]["status"] == 200
        assert get_row["response"]["event_id"] == events[6]["event_id"]
        assert get_row["response"]["status"] == 200
        assert get_row["endpoint_id"] == second["actions"][0]["requests"][0]["endpoint_id"]
        assert second["actions"][1]["kind"] == "OBSERVED"
        assert second["actions"][1]["requests"][0]["flow"] is None
        assert client.get("/map/cards.js").status_code == 200
        assert client.get("/map/cards.css").status_code == 200

        with connect(project) as db:
            db.execute("UPDATE flows SET missing=1 WHERE fid=2")
        old = client.get(url).raise_for_status().json()["groups"][0]["actions"][0]["requests"][1]
        assert old["endpoint_id"] is None
        assert old["state"] == "STALE" and old["flow"]["stale"]


def test_map_joins_evidence_and_keeps_uncertainty(tmp_path):
    config, project = setup(tmp_path)
    with config.open("a") as stream:
        stream.write("""
[[projects]]
id="other"
gori_db="other.sqlite"
origins=["http://127.0.0.1:8766"]
safe_names=["api","items"]
""")
    app = create_app(config, automatic=False)
    req = {
        "path": "/api/items",
        "method": "GET",
        "resource": "xmlhttprequest",
        "request_id": "4",
    }
    session, records = browser_rows(
        project,
        [
            (0, "SESSION_START", {"feature": "상세 보기"}),
            (10, "PAGE_VIEW", {}),
            (20, "CLICK", {"label": "상세 보기"}),
            (50, "NETWORK_REQUEST", req),
            (75, "NETWORK_RESPONSE", req | {"status": 200}),
            (5000, "NETWORK_REQUEST", req | {"request_id": "5"}),
        ],
    )
    insert_flows(
        project, [(7, 52, "/api/items", "GET"), (8, 200, "/api/items", "POST")]
    )
    # 분석기는 기존 Flow를 출처로 갖는 정제된 근거 객체를 저장한다.
    with connect(project) as db:
        db.execute("UPDATE flows SET media='application/javascript' WHERE fid=8")
        payload = {
            "functions": [{"id": "10", "name": "detail", "line": 2, "column": 1}],
            "edges": [],
            "calls": [
                {
                    "origin": "http://127.0.0.1:8766",
                    "path": "/api/items",
                    "method": "GET",
                    "state": "STATIC_REFERENCE",
                    "function": "10",
                    "line": 3,
                    "column": 4,
                    "original": {"file": "detail.js", "line": 8, "column": 2},
                }
            ],
        }
        db.execute(
            "INSERT INTO js_analysis_cache VALUES(?,?,?,?,?)",
            ("test", "OK", "a" * 64, "ast-test", json.dumps(payload)),
        )
        db.execute(
            "INSERT INTO js_analysis_flows VALUES(?,?,?,?,?,?)",
            (1, "proxy", 8, "test", "OK", 2),
        )
    recompute(project, session)
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:
        url = "/api/v1/projects/shop/map/graph"
        data = client.get(url, params={"session": session}).raise_for_status().json()
        row = next(r for r in data["tree"] if r["action_node"])
        assert row["feature_node"] and row["page_node"] and row["action_node"]
        assert (
            next(n for n in data["nodes"] if n["id"] == row["request_node"])["facts"][
                "resource"
            ]
            == "xmlhttprequest"
        )
        endpoint_id = row["endpoint_node"].split(":")[1]
        detail = client.get(f"/api/v1/projects/shop/endpoints/{endpoint_id}").json()
        assert (
            detail["generation"] == project.generation and detail["observations"] == 1
        )
        assert client.get("/map").status_code == 200
        assert client.get("/map.js").status_code == 200
        assert client.get("/map/sitemap.js").status_code == 200
        callers = (
            client.get(
                f"/api/v1/projects/shop/map/sitemap/{endpoint_id}/calls",
                params={"session": session},
            )
            .raise_for_status()
            .json()
        )
        assert callers["javascript"][0]["function"] == "detail"
        assert callers["javascript"][0]["target"] == "/api/items"
        assert callers["browser"][0]["action"] == "상세 보기"
        assert callers["browser"][0]["fid"] == 7
        edges = {e["kind"]: e for e in data["edges"]}
        assert {
            "FEATURE_HAS_PAGE",
            "PAGE_HAS_ACTION",
            "BROWSER_REQUEST_MATCHES_GORI_FLOW",
            "FLOW_OBSERVES_ENDPOINT",
            "FUNCTION_REFERENCES_PATH",
            "CANDIDATE_MATCHES_ENDPOINT",
        } <= edges.keys()
        temporal = edges["ACTION_TEMPORALLY_ASSOCIATED_WITH_REQUEST"]
        assert temporal["evidence_ref"]["click"] == records[2]["event_id"]
        assert temporal["verification_state"] == "SUGGESTED"
        assert (
            edges["FUNCTION_REFERENCES_PATH"]["evidence_ref"]["original"]["line"] == 8
        )
        assert all(
            e["evidence_ref"] and e["first_seen"] and e["source_version"]
            for e in data["edges"]
        )
        unlinked = client.get(
            url, params={"session": session, "category": "unmatched"}
        ).json()
        assert [r["request_node"] for r in unlinked["tree"]] == [
            "BROWSER_REQUEST:" + records[-1]["event_id"]
        ]
        assert (
            client.get(
                "/api/v1/projects/other/map/graph", params={"session": session}
            ).status_code
            == 404
        )
        assert (
            client.get("/api/v1/projects/other/map/overview").json()["http_endpoints"]
            == 0
        )
        assert (
            "GET,/api/items"
            in client.get("/api/v1/projects/shop/map/inventory.csv").text
        )
        with connect(project) as db:
            db.execute("UPDATE flows SET missing=1 WHERE fid=7")
        stale = client.get(url, params={"session": session, "category": "stale"}).json()
        assert any(
            e["kind"] == "BROWSER_REQUEST_MATCHES_GORI_FLOW"
            and e["verification_state"] == "STALE"
            for e in stale["edges"]
        )


def test_inventory_map_1000_endpoints_paging(tmp_path):
    config, project = setup(tmp_path)
    create_app(config, automatic=False)
    insert_flows(project, [(i, i, f"/api/items/{i}", "GET") for i in range(1, 1001)])
    visited = set()
    for offset in range(0, 1000, PAGE_SIZE):
        data = graph_data(project, offset=offset)
        ids = {n["id"] for n in data["nodes"] if n["kind"] == "ENDPOINT"}
        assert len(ids) <= PAGE_SIZE and not (visited & ids)
        visited |= ids
    assert len(visited) == 1000 and not data["more"]
    focused = graph_data(project, focus=1000)
    assert [
        {n["id"] for n in focused["nodes"] if n["kind"] == "ENDPOINT"},
        focused["more"],
    ] == [
        {"ENDPOINT:1000"},
        False,
    ]


def test_lazy_sitemap_has_global_branches_and_pins_deep_search(tmp_path):
    config, _ = setup(tmp_path)
    items = [(i, i, f"/api/items/{i:04}", "GET") for i in range(1, 1001)]
    history = [(1001, 1001, "/warehouse/history/old", "GET"),
               (1002, 1002, "/warehouse/history/new", "GET")]
    with config.open("a") as stream:
        stream.write("unmasked_paths=" + json.dumps([row[2] for row in items + history]) + "\n")
    project = load(config)["shop"]
    app = create_app(config, automatic=False)
    insert_flows(project, items + history[:1])
    base = "/api/v1/projects/shop/map/sitemap/tree"
    params = {"target": "http://127.0.0.1:8766"}
    headers = {"X-Webmap-Action": "sync"}
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        def tree(**body):
            return client.post(base, params=params, headers=headers, json=body).raise_for_status().json()

        initial = tree()
        groups = {g["path"]: g for g in initial["groups"]}
        assert initial["total"] == 1001
        assert {"/api", "/warehouse", "/api/items", "/warehouse/history"} <= groups.keys()
        assert len(initial["endpoints"]) < 50
        complete = tree(all_paths=True)
        assert len(complete["endpoints"]) == 1001
        assert all(g["remaining"] == 0 for g in complete["groups"])
        branch = groups["/api/items"]["key"]
        opened = tree(branches={branch: 16})
        assert len(opened["endpoints"]) == 16
        results = tree(q="/api/items/1000")["results"]
        assert [item["path"] for item in results] == ["/api/items/1000"]
        selected = tree(selected=results[0]["id"])
        assert [item["path"] for item in selected["endpoints"]] == ["/api/items/1000"]
        assert any(g["path"] == "/warehouse" for g in selected["groups"])
        insert_flows(project, [(1002, 1002, "/warehouse/history/new", "GET"),
                               (1003, 1003, "/api/items/0001", "GET")])
        refreshed = {g["path"]: g for g in tree()["groups"]}
        assert refreshed["/warehouse"]["latest"] > groups["/warehouse"]["latest"]
        assert refreshed["/api"]["latest"] == groups["/api"]["latest"]
        restricted = client.post(base, headers=headers, json={"all_paths": True}, params={
            "target": params["target"] + "/warehouse",
        }).raise_for_status().json()
        assert restricted["total"] == 2
        assert all(not g["path"].startswith("/api") for g in restricted["groups"])


def test_sitemap_includes_all_groups_and_keeps_endpoint_identity(tmp_path):
    config, project = setup(tmp_path)
    with config.open("a") as stream:
        stream.write('\n[projects.route_groups]\n"/api/items"="상품 목록"\n')
    app = create_app(config, automatic=False)
    insert_flows(project, [(i, i, f"/api/items/{i}", "GET") for i in range(1, 1001)])
    insert_flows(
        project, [(1001, 1001, "/api/items", "GET"), (1002, 1002, "/api/items", "POST")]
    )
    url = "/api/v1/projects/shop/map/sitemap"
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:
        before = client.get(url).raise_for_status().json()["endpoints"]
        assert len(before) == 1002
        base = {row["method"]: row for row in before if row["path"] == "/api/items"}
        assert set(base) == {"GET", "POST"} and base["GET"]["label"] == "상품 목록"
        insert_flows(
            project,
            [
                (1003, 1003, "/api/items", "GET"),
                (1004, 1004, "/shop/items", "GET"),
                (1005, 1005, "/shop/chunk.js", "GET"),
            ],
        )
        with connect(project) as db:
            db.execute("UPDATE flows SET media='text/javascript' WHERE fid=1005")
        after = client.get(url).raise_for_status().json()["endpoints"]
        assert len(after) == 1003 and any(row["path"] == "/shop/items" for row in after)
        repeated = next(
            row
            for row in after
            if row["path"] == "/api/items" and row["method"] == "GET"
        )
        assert repeated["id"] == base["GET"]["id"] and repeated["observations"] == 2


def test_js_only_catalog_review_and_scope_survive_changes(tmp_path):
    config, project = setup(tmp_path)
    with config.open("a") as stream:
        stream.write("""
[[projects]]
id="other"
gori_db="other.sqlite"
origins=["http://127.0.0.1:8766"]
safe_names=["api","items","shop"]
""")
    app = create_app(config, automatic=False)
    insert_flows(project, [(7, 1, "/shop", "GET"), (8, 2, "/api/items", "POST")])
    session, _ = browser_rows(project, [(0, "SESSION_START", {})])
    origin = "http://127.0.0.1:8766"
    call = {
        "origin": origin,
        "path": "/api/items",
        "method": "GET",
        "state": "STATIC_REFERENCE",
        "function": "1",
        "line": 3,
        "column": 4,
        "library": "fetch",
    }
    payload = {
        "functions": [{"id": "1", "name": "exportItems"}],
        "edges": [],
        "calls": [
            call,
            call | {"method": None, "path": "/api/comment", "state": "COMMENT_ONLY"},
            call | {"path": None, "state": "DYNAMIC_UNRESOLVED"},
        ],
    }
    with connect(project) as db:
        db.execute("UPDATE flows SET media='application/javascript' WHERE fid=7")
        db.execute(
            "INSERT INTO js_analysis_cache VALUES(?,?,?,?,?)",
            ("a", "OK", "1" * 64, "test", json.dumps(payload)),
        )
        db.execute(
            "INSERT INTO js_analysis_flows VALUES(?,?,?,?,?,?)",
            (1, "proxy", 7, "a", "OK", None),
        )
        db.execute(
            "INSERT INTO refs VALUES(?,?,?,?,?)",
            (origin, "/api/items", origin + "/shop", 1, 7),
        )
    base = "/api/v1/projects/shop/map"
    options = {"base_url": "http://localhost", "client": ("127.0.0.1", 50000)}
    with TestClient(app, **options) as client:
        graph = (
            client.get(
                base + "/graph", params={"category": "js-only", "session": session}
            )
            .raise_for_status()
            .json()
        )
        choices = [n for n in graph["nodes"] if n["kind"] == "PATH_CANDIDATE"]
        stats = (
            client.get(base + "/overview", params={"session": session})
            .raise_for_status()
            .json()
        )
        assert stats["js_only"] == len(choices) == 1
        assert stats["scope"]["gaps"][0]["kind"] == "DYNAMIC_UNRESOLVED"
        url = base + "/references/" + choices[0]["facts"]["review_key"]
        detail = client.get(url, params={"session": session}).raise_for_status().json()
        assert not detail["session_observed"] and not detail["last_seen"]
        tree = client.post(base + "/sitemap/tree", headers={"X-Webmap-Action": "sync"},
                           json={"javascript": True, "q": "/api/items"}).raise_for_status().json()
        assert {(row["method"], bool(row.get("reference_key"))) for row in tree["results"]} == {
            ("POST", False), ("GET", True),
        }
        assert client.get(url, params={"target": origin + "/other"}).status_code == 404
        assert {e["kind"] for e in detail["evidence"]} == {
            "STATIC_REFERENCE",
            "GORI_REFERENCE",
        }
        assert client.get(url.replace("/shop/", "/other/")).status_code == 404
        assert client.patch(url, json={"state": "IN_REVIEW"}).status_code == 403
        client.patch(
            url, json={"state": "IN_REVIEW"}, headers={"X-Webmap-Action": "review"}
        ).raise_for_status()
    insert_flows(project, [(9, 4, "/api/items", "GET"), (10, 5, "/shop", "GET")])
    with connect(project) as db:
        db.execute("UPDATE flows SET media='application/javascript' WHERE fid=10")
        replacement = payload | {"calls": [call | {"line": 9}]}
        db.execute(
            "INSERT INTO js_analysis_cache VALUES(?,?,?,?,?)",
            ("b", "OK", "2" * 64, "test", json.dumps(replacement)),
        )
        db.execute(
            "INSERT INTO js_analysis_flows VALUES(?,?,?,?,?,?)",
            (1, "proxy", 10, "b", "OK", None),
        )
    with TestClient(create_app(config, automatic=False), **options) as client:
        detail = client.get(url, params={"session": session}).raise_for_status().json()
        assert (
            detail["review"] == "IN_REVIEW"
            and detail["last_seen"]
            and not detail["session_observed"]
        )
        assert (
            detail["evidence_changed"] and detail["previous_evidence"][0]["line"] == 3
        )
        assert detail["evidence"][0]["line"] == 9
        assert client.get(base + "/overview").raise_for_status().json()["js_only"] == 0
        selected = next(row["id"] for row in tree["results"] if row["method"] == "GET")
        promoted = client.post(base + "/sitemap/tree", headers={"X-Webmap-Action": "sync"},
                               json={"javascript": True, "selected": selected}).raise_for_status().json()
        assert isinstance(promoted["selected"], int)
        assert any(row["id"] == promoted["selected"] and row["method"] == "GET"
                   and row["observations"] for row in promoted["endpoints"])
        with connect(project) as db:
            db.execute("INSERT INTO refs VALUES(?,?,?,?,?)", (origin, "/api/shop", origin + "/shop", 1, 10))
        hint = client.post(base + "/sitemap/tree", headers={"X-Webmap-Action": "sync"},
                           json={"javascript": True, "q": "/api/shop"}).raise_for_status().json()
        assert len(hint["results"]) == 1 and hint["results"][0]["method"] == "?"


def test_role_comparison_and_review_export_keep_evidence_bounded(tmp_path):
    config, project = setup(tmp_path)
    app = create_app(config, automatic=False)
    request = {
        "path": "/api/items",
        "method": "GET",
        "request_id": "1",
        "resource": "xmlhttprequest",
    }
    member, _ = browser_rows(
        project,
        [
            (0, "SESSION_START", {"role": "member"}),
            (4, "NETWORK_REQUEST", request),
            (9, "NETWORK_RESPONSE", request | {"status": 403}),
        ],
    )
    admin, _ = browser_rows(
        project,
        [
            (100, "SESSION_START", {"role": "admin"}),
            (104, "NETWORK_REQUEST", request),
            (109, "NETWORK_RESPONSE", request | {"status": 200}),
        ],
    )
    insert_flows(project, [(7, 104, "/api/items", "GET")])
    from app.map_references import reference_key

    key = reference_key("http://127.0.0.1:8766", "/api/items", "GET")
    base = "/api/v1/projects/shop/map"
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:
        comparison = (
            client.get(base + "/roles", params={"left": member, "right": admin})
            .raise_for_status()
            .json()
        )
        assert comparison["observations"][0]["left"] == {"403": 1}
        assert comparison["observations"][0]["right"] == {"200": 1}
        result = (
            client.patch(
                base + "/references/" + key,
                headers={"X-Webmap-Action": "review"},
                json={
                    "state": "IN_REVIEW",
                    "note": "비교 완료; token=NOT_A_REAL_VALUE; https://example.test/path?q=FIXTURE_VALUE",
                },
            )
            .raise_for_status()
            .json()
        )
        assert "NOT_A_REAL_VALUE" not in result["note"]
        assert "FIXTURE_VALUE" not in result["note"]
        report = client.get(base + "/review.csv").raise_for_status().text
        assert (
            "/api/items" in report and "IN_REVIEW" in report and "비교 완료" in report
        )
        assert "NOT_A_REAL_VALUE" not in report and "FIXTURE_VALUE" not in report
