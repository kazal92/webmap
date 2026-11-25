from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.browser import Batch, save_batch
from app.main import create_app
from app.settings import load
from app.store import connect
from app.sync import Sync, observe
from fastapi.testclient import TestClient

ORIGIN = "http://127.0.0.1:8766"
START = datetime(2026, 1, 1, tzinfo=UTC)
WRITE = {"X-Webmap-Action": "sync"}
REVIEW = {"X-Webmap-Action": "review"}


def setup(tmp_path, offset=0):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'''[[projects]]
id="shop"
gori_db="unused.sqlite"
origins=["{ORIGIN}"]
safe_names=["api","items","shop","id","page"]
browser_labels=["상세 보기"]
correlation_offset_ms={offset}
''')
    return cfg, load(cfg)["shop"]


def browser_rows(p, items):
    sid, document = str(uuid4()), str(uuid4())
    events = []
    for seq, (time, kind, props) in enumerate(items, 1):
        events.append(
            {
                "event_id": str(uuid4()),
                "sequence": seq,
                "kind": kind,
                "origin": ORIGIN,
                "path": "/shop",
                "at": (START + timedelta(milliseconds=time)).isoformat(),
                "tab": 1,
                "frame": 0,
                "document": document,
            }
            | props
        )
    save_batch(
        p, Batch.model_validate({"project": p.id, "session": sid, "events": events})
    )
    return sid, events


def insert_flows(p, items):
    with connect(p) as db:
        secret = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()[0]
        for fid, t, suffix, method in items:
            observe(
                db,
                p,
                1,
                {
                    "url": ORIGIN + suffix,
                    "method": method,
                    "source": "proxy",
                    "created_at_iso": (START + timedelta(milliseconds=t)).isoformat(),
                    "status": 200,
                    "id": fid,
                    "state": "complete",
                    "content_type": "application/json",
                },
                secret,
            )


def test_unique_flow_click_review_and_clock_offset(tmp_path):
    cfg, p = setup(tmp_path, offset=2500)
    app = create_app(cfg, automatic=False)
    req = {
        "path": "/api/items",
        "method": "GET",
        "resource": "xmlhttprequest",
        "request_id": "10",
        "query_keys": ["id"],
    }
    sid, events = browser_rows(
        p,
        [
            (0, "SESSION_START", {}),
            (50, "CLICK", {"label": "상세 보기"}),
            (120, "NETWORK_REQUEST", req),
            (160, "NETWORK_RESPONSE", req | {"status": 200}),
        ],
    )
    insert_flows(
        p,
        [
            (1, 2650, "/api/items?id=SYNTHETIC_PRIVATE", "GET"),
            (2, 2650, "/api/items?page=1", "GET"),
            (3, 2650, "/api/items?id=7", "POST"),
        ],
    )
    root = "/api/v1/projects/shop"
    compute = f"{root}/browser/sessions/{sid}/correlations"
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:

        def result():
            return (
                client.get(f"{root}/correlations", params={"session": sid})
                .raise_for_status()
                .json()[0]
            )

        assert client.get("/correlations").status_code == 200
        assert client.post(compute, headers=WRITE).status_code == 200
        r = result()
        assert r["state"] == "MATCHED" and r["selected"]["fid"] == 1
        assert r["selected"]["delta_ms"] == 30
        assert r["temporal"]["event_id"] == events[1]["event_id"]
        assert r["temporal"]["label"] == "상세 보기"
        review = root + "/correlations/" + r["request"]
        body = {"gen": 1, "source": "proxy", "fid": 1, "decision": "REJECTED"}
        assert (
            client.patch(
                review,
                headers={**REVIEW, "Origin": "http://outside.invalid"},
                json=body,
            ).status_code
            == 403
        )
        assert client.patch(review, headers=REVIEW, json=body).status_code == 200
        assert client.post(compute, headers=WRITE).status_code == 200
        assert result()["state"] == "REJECTED"
        assert (
            client.patch(
                review, headers=REVIEW, json=body | {"decision": "MANUAL_VERIFIED"}
            ).status_code
            == 200
        )
        assert result()["state"] == "MANUAL_VERIFIED"
        client.post(compute, headers=WRITE).raise_for_status()
        assert result()["state"] == "MANUAL_VERIFIED"
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM correlations").fetchone()[0] == 1
        assert "SYNTHETIC_PRIVATE" not in "\n".join(db.iterdump())


def test_five_concurrent_requests_remain_ambiguous(tmp_path):
    _, p = setup(tmp_path)
    Sync(p)
    from app.correlation import recompute

    req = {"path": "/api/items", "method": "GET", "resource": "xmlhttprequest"}
    sid, _ = browser_rows(
        p,
        [(0, "SESSION_START", {}), (30, "CLICK", {"label": "상세 보기"})]
        + [(100 + i, "NETWORK_REQUEST", req | {"request_id": str(i)}) for i in range(5)]
        + [
            (
                200,
                "NETWORK_REQUEST",
                req | {"request_id": "88", "path": "/api/{masked}"},
            )
        ],
    )
    insert_flows(
        p,
        [(i + 1, 100 + i, "/api/items", "GET") for i in range(5)]
        + [(11, 200, "/api/hidden", "GET")],
    )
    assert recompute(p, sid) == {"requests": 6}
    with connect(p) as db:
        import json

        rows = [
            json.loads(r[0]) for r in db.execute("SELECT payload FROM correlations")
        ]
    assert all(r["state"] == "AMBIGUOUS" and r["temporal"] is None for r in rows)
    assert sorted(len(r["candidates"]) for r in rows) == [1, 5, 5, 5, 5, 5]


def test_overlapping_clicks_and_polling_are_not_attributed(tmp_path):
    import json
    from dataclasses import replace

    from app.correlation import recompute

    _, p = setup(tmp_path)
    other = "http://127.0.0.1:8770"
    p = replace(p, origins=p.origins | {other})
    Sync(p)
    request = {
        "path": "/api/items",
        "method": "GET",
        "resource": "xmlhttprequest",
        "request_id": "1",
    }
    sid, _ = browser_rows(
        p,
        [
            (0, "SESSION_START", {}),
            (20, "CLICK", {"label": "상세 보기"}),
            (25, "CLICK", {"label": "상세 보기"}),
            (30, "NETWORK_REQUEST", request),
            (50, "NETWORK_RESPONSE", request | {"status": 200, "result": "complete"}),
            (4000, "NETWORK_REQUEST", request | {"request_id": "2"}),
            (8000, "NETWORK_REQUEST", request | {"request_id": "3"}),
            (
                8050,
                "NETWORK_RESPONSE",
                request | {"request_id": "3", "result": "cache", "status": 200},
            ),
        ],
    )
    insert_flows(
        p,
        [
            (1, 30, "/api/items", "GET"),
            (2, 4000, "/api/items", "GET"),
            (3, 8000, "/api/items", "GET"),
        ],
    )
    with connect(p) as db:
        secret = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()[0]
        observe(
            db,
            p,
            1,
            {
                "url": other + "/api/items",
                "method": "GET",
                "source": "proxy",
                "created_at_iso": (START + timedelta(milliseconds=30)).isoformat(),
                "status": 200,
                "id": 4,
                "state": "complete",
            },
            secret,
        )
    recompute(p, sid)
    with connect(p) as db:
        rows = sorted(
            (json.loads(r[0]) for r in db.execute("SELECT payload FROM correlations")),
            key=lambda r: r["at"],
        )
    assert [r["state"] for r in rows] == ["MATCHED", "MATCHED", "UNMATCHED"]
    assert [r["selected"]["fid"] for r in rows if r["selected"]] == [1, 2]
    assert all(r["temporal"] is None for r in rows)
