import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from app.main import create_app
from fastapi.testclient import TestClient

KEY = "local-fixture-token-for-p2-only-001"
ORIGIN = "https://p0.invalid:443"
INGEST = "/api/v1/ingest/browser/events"


def test_p2_batch_idempotency_and_scope(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text(
        '[[projects]]\nid="demo"\ngori_db="unused.db"\n'
        'origins=["https://p0.invalid"]\nsafe_names=["api","id"]\n'
        'browser_labels=["상세 보기"]\n'
        'unmasked_paths=["/api/catalog/products"]\n'
    )
    monkeypatch.setenv("WEBMAP_BROWSER_TOKEN", KEY)
    app = create_app(p, automatic=False)
    session = str(uuid4())
    started = datetime.now(UTC)

    def event(seq, kind, **fields):
        return dict(
            event_id=str(uuid4()),
            sequence=seq,
            kind=kind,
            at=(started + timedelta(seconds=seq)).isoformat(),
            origin=ORIGIN,
            **fields,
        )

    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    ) as client:
        headers = {
            "Origin": "chrome-extension://" + "a" * 32,
            "X-Webmap-Browser-Key": KEY,
        }
        root = "/api/v1/projects/demo/browser/sessions"

        def send(*events, **options):
            return client.post(
                INGEST,
                json={"project": "demo", "session": session, "events": events},
                headers=options.get("headers", headers),
            )

        start, click, end = (
            event(1, "SESSION_START"),
            event(2, "CLICK", label="상세 보기"),
            event(4, "SESSION_END"),
        )
        assert send(start, headers={}).status_code == 403
        assert (
            send(start, headers={**headers, "Origin": "https://p0.invalid"}).status_code
            == 403
        )
        assert client.get("/api/v1/browser/config", headers=headers).json()[0][
            "unmasked_paths"
        ] == ["/api/catalog/products"]
        bad = dict(click, path="/api?id=private")
        assert send(start, bad).status_code == 422
        assert (
            send(start, dict(click, path="/api/catalog/products/private")).status_code
            == 422
        )
        assert client.get(root).json() == []
        assert (
            send(start, dict(click, origin="https://outside.invalid:443")).status_code
            == 422
        )
        assert send(start, dict(click, authorization="p0-private")).status_code == 422
        assert send(start, click).json()["ack"] == [
            start["event_id"],
            click["event_id"],
        ]
        assert send(start, click).status_code == 200
        assert send(dict(click, label=None)).status_code == 409
        assert (
            send(
                event(
                    3,
                    "NETWORK_REQUEST",
                    request_id="1",
                    method="GET",
                    path="/api/catalog/products",
                )
            ).status_code
            == 200
        )
        assert send(end).status_code == 200
        assert send(end).status_code == 200
        assert send(event(5, "PAGE_VIEW")).status_code == 409
        assert client.get("/browser").status_code == 200
        events = client.get(f"{root}/{session}/events").json()
        assert [row["kind"] for row in events] == [
            "SESSION_START",
            "CLICK",
            "NETWORK_REQUEST",
            "SESSION_END",
        ]
        assert all(row["received"] for row in events)
        assert events[2]["path"] == "/api/catalog/products"
        assert [row["kind"] for row in events if row["response_missing"]] == [
            "NETWORK_REQUEST"
        ]


def test_server_config_browser_token_and_environment_override(tmp_path, monkeypatch):
    monkeypatch.delenv("WEBMAP_BROWSER_TOKEN", raising=False)
    config = tmp_path / "config.toml"
    config.write_text(
        f'[server]\nbrowser_token = "{KEY}"\n'
        '[[projects]]\nid="demo"\ngori_db="unused.db"\n'
        'origins=["https://p0.invalid"]\nsafe_names=["api"]\n'
    )
    options = {"base_url": "http://127.0.0.1", "client": ("127.0.0.1", 50000)}
    url = "/api/v1/browser/config"
    origin = "chrome-extension://" + "a" * 32
    headers = {"X-Webmap-Browser-Key": KEY, "Origin": origin}
    with TestClient(create_app(config, automatic=False), **options) as client:
        assert client.get(url).status_code == 403
        assert client.get(url, headers=headers).status_code == 200
        assert KEY not in client.get(url, headers=headers).text
        assert KEY not in client.get("/api/v1/projects/demo/map/settings").text

    override = KEY + "-override"
    monkeypatch.setenv("WEBMAP_BROWSER_TOKEN", override)
    with TestClient(create_app(config, automatic=False), **options) as client:
        assert client.get(url, headers=headers).status_code == 403
        assert (
            client.get(
                url, headers=headers | {"X-Webmap-Browser-Key": override}
            ).status_code
            == 200
        )


@pytest.mark.parametrize("key", ["", "7"])
def test_optional_browser_key_and_waiting_project(tmp_path, monkeypatch, key):
    monkeypatch.delenv("WEBMAP_BROWSER_TOKEN", raising=False)
    monkeypatch.setenv("WEBMAP_SELECT_SCOPE", "1")
    monkeypatch.setattr("app.discovery.Discovery.sites", lambda self, pid: {"origins": [ORIGIN]})
    config = tmp_path / "config.toml"
    config.write_text(
        f'[server]\nbrowser_token="{key}"\n[[projects]]\nid="demo"\ngori_db="fixture.db"\n'
        'origins=["https://p0.invalid"]\n'
    )
    headers = {"X-Webmap-Browser-Key": key, "Origin": "chrome-extension://" + "a" * 32}
    event = {"event_id": str(uuid4()), "sequence": 1, "kind": "SESSION_START",
             "at": datetime.now(UTC).isoformat(), "origin": ORIGIN}
    body = {"project": "demo", "session": str(uuid4()), "events": [event]}
    with TestClient(create_app(config, automatic=False), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/v1/browser/config", headers=headers).json() == []
        assert client.post(INGEST, json=body).status_code == 403
        assert client.post(INGEST, headers=headers | {"Origin": "https://p0.invalid"}, json=body).status_code == 403
        assert client.post(INGEST, headers=headers | {"X-Webmap-Browser-Key": key + "x"}, json=body).status_code == 403
        missing = client.post(INGEST, headers=headers, json=body)
        assert missing.status_code == 404
        assert missing.json()["detail"] == {"code": "browser_project_not_open", "project": "demo"}
        assert client.post("/api/v1/gori/projects/demo/open", headers={"X-Webmap-Action": "sync"},
                           json={"origins": [ORIGIN]}).status_code == 200
        for _ in range(2):
            assert client.post(INGEST, headers=headers, json=body).raise_for_status().json()["ack"] == [event["event_id"]]
        stored = client.get(f"/api/v1/projects/demo/browser/sessions/{body['session']}/events").raise_for_status().json()
        assert len(stored) == 1


def test_worker_keeps_closed_project_pending_and_sends_open_project():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js 필요")
    worker = Path(__file__).resolve().parents[2] / "browser-extension" / "worker.js"
    checks = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const server = "http://127.0.0.1:8877";
const state = {
  capture: {queue: ["old", "current"].map(project => ({
    project, server, session: project, event: {event_id: project + "-event"},
  })), active:null, error:""},
  connection:{server,key:""},
};
const seen = [];
let oldOpen = false;
const storage = {
  get: async keys => Object.fromEntries([keys].flat().map(key => [key,state[key]])),
  set: async update => Object.assign(state,update),
};
const context = vm.createContext({
  chrome:{storage:{local:storage}}, AbortSignal,
  fetch: async (url,options) => {
    assert.equal(url,server+"/api/v1/ingest/browser/events");
    assert.equal(options.headers["X-Webmap-Browser-Key"],"");
    const batch=JSON.parse(options.body);
    seen.push(batch.project);
    if(batch.project==="old"&&!oldOpen) return {ok:false,status:404,json:async()=>({
      detail:{code:"browser_project_not_open",project:"old"},
    })};
    return {ok:true,status:200,json:async()=>({ack:batch.events.map(event=>event.event_id)})};
  },
});
const source = fs.readFileSync(process.argv[1],"utf8").split("function record(")[0];
(async()=>{
  await vm.runInContext(source+"\nflush()",context);
  assert.deepEqual(seen,["old","current"]);
  assert.equal(state.capture.queue.length,1);
  assert.equal(state.capture.queue[0].project,"old");
  assert.match(state.capture.error,/old 다시 열기/);
  oldOpen=true;
  await vm.runInContext("flush()",context);
  assert.deepEqual(seen,["old","current","old"]);
  assert.equal(state.capture.queue.length,0);
  assert.equal(state.capture.error,"");
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    subprocess.run([node, "-e", checks, str(worker)], check=True, timeout=10)
