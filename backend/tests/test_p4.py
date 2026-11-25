from types import SimpleNamespace

from app.javascript import JS_LIMIT, analyze, parser
from app.main import create_app
from app.settings import load
from app.store import connect
from app.sync import observe
from fastapi.testclient import TestClient


def test_ast_extracts_calls_wrappers_and_uncertainty():
    result = parser(
        """
import axios from "axios";
const client = axios.create({baseURL:"/api"});
function detail(id) {return client.post(`/items/${id}`);}
function open() {return detail(7);}
function pending(address, opts) { return fetch(address, opts); }
const xhr = new XMLHttpRequest(); xhr.open("PUT", "/api/items");
$.ajax({url:"/api/items",type:"PATCH"});
// /api/comment
""",
        None,
    )
    assert result["status"] == "OK"
    assert {c["library"] for c in result["calls"]} == {
        "axios",
        "fetch",
        "XMLHttpRequest",
        "jQuery.ajax",
        "comment",
    }
    entry = result["calls"][0]
    assert (entry["target"], entry["base"], entry["method"], entry["dynamic"]) == (
        "/items/{dynamic}",
        "/api",
        "POST",
        True,
    )
    fn = {f["id"]: f["name"] for f in result["functions"]}
    assert [(fn[r["from"]], fn[r["to"]]) for r in result["edges"]] == [
        ("open", "detail")
    ]
    assert parser("function (", None)["status"] == "PARSE_ERROR"


def test_capture_storage_dedup_truncation_and_observed_link(tmp_path):
    cfg = tmp_path / "p4.toml"
    cfg.write_text("""[[projects]]
id="shop"
gori_db="fixture.db"
origins=["http://127.0.0.1:8767"]
safe_names=["api","items","detail","detail.js"]
""")
    p = load(cfg)["shop"]
    app = create_app(cfg, automatic=False)
    url = "http://127.0.0.1:8767"
    stamp = "2026-11-24T01:00:00+00:00"

    def flow(fid, path, method, media):
        return {
            "id": fid,
            "source": "proxy",
            "url": url + path,
            "method": method,
            "content_type": media,
            "created_at_iso": stamp,
            "status": 200,
            "state": "complete",
        }

    captures = {}
    with connect(p) as db:
        key = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()[0]
        for fid in (1, 2, 3):
            row = flow(fid, "/detail.js", "GET", "text/javascript")
            observe(db, p, 1, row, key)
            captures[fid] = {
                "flow": row,
                "response": {
                    "body": {
                        "encoding": "text",
                        "text": "export function detail(){return fetch('/api/items/detail?id=PRIVATE_MARKER',{method:'POST'});}"
                        "\nconst clientSecret = 'FAKE_CREDENTIAL_FOR_FIXTURE';"
                        "\nlocation.assign('/api/items/detail');",
                        "size": JS_LIMIT + 1 if fid == 3 else 128,
                        "truncated": fid == 3,
                    }
                },
            }
        observe(db, p, 1, flow(4, "/api/items/detail", "POST", "application/json"), key)
    gori = SimpleNamespace(javascript_capture=lambda fid, limit: captures[fid])
    assert analyze(p, "proxy", 1, gori) == {"status": "OK", "cached": False}
    assert analyze(p, "proxy", 2, gori) == {"status": "OK", "cached": True}
    assert analyze(p, "proxy", 3, gori)["status"] == "TRUNCATED"
    with connect(p) as db:
        assert db.execute("SELECT count(*) FROM js_analysis_cache").fetchone()[0] == 1
        assert "PRIVATE_MARKER" not in "\n".join(db.iterdump())
        assert "FAKE_CREDENTIAL_FOR_FIXTURE" not in "\n".join(db.iterdump())
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000)) as c:
        assert c.get("/javascript").status_code == 200
        page = (
            c.get("/api/v1/projects/shop/javascript?offset=1").raise_for_status().json()
        )
        assert [item["fid"] for item in page] == [2, 1]
        result = c.get("/api/v1/projects/shop/javascript/proxy/1").json()
        assert result["functions"][0]["name"] == "detail"
        assert result["calls"][0]["state"] == "STATIC_REFERENCE"
        assert result["calls"][0]["observed_endpoint"]
        assert result["calls"][1]["state"] == "NAVIGATION"
        assert result["sensitive_candidates"][0]["line"] == 2
