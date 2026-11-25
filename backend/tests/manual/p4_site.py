"""실제 Webpack 산출물을 합성 HAR에 담아 Gori·P4 화면으로 검증한다."""

import argparse
import copy
import json
import os
import subprocess
import tempfile
from pathlib import Path

import uvicorn
from app.main import create_app
from app.settings import load
from app.sync import Sync
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
PORT = 8769


def import_samples(folder, samples):
    har = json.loads(
        (ROOT / "backend/tests/fixtures/gori/p0/synthetic.har").read_text()
    )
    template = har["log"]["entries"][0]
    har["log"]["entries"] = []

    for path, body, mime, method in samples:
        entry = copy.deepcopy(template)
        entry["request"].update(url="https://p0.invalid/" + path, method=method)
        response = entry["response"]
        response["headers"] = [{"name": "Content-Type", "value": mime}]
        size = len(body.encode())
        response.update(
            bodySize=size, content={"size": size, "mimeType": mime, "text": body}
        )
        har["log"]["entries"].append(entry)

    db = folder / "gori.sqlite"
    subprocess.run(
        ["gori", "run", "import", f"--db={db}", "--har=-"],
        input=json.dumps(har),
        text=True,
        timeout=20,
        check=True,
        capture_output=True,
    )
    return db


def run(folder, keep):
    subprocess.run(
        ["node", str(Path(__file__).with_name("p4_webpack.cjs")), folder],
        cwd=ROOT,
        check=True,
        timeout=30,
    )
    output = folder / "dist"
    chunk = (output / "detail-chunk.js").read_text()
    source_map = (output / "detail-chunk.js.map").read_text()
    import_samples(folder, [
        ("detail-chunk.js", chunk, "application/javascript", "GET"),
        ("detail-chunk.js.map", source_map, "application/json", "GET"),
        ("detail-chunk.js", chunk, "application/javascript", "GET"),
        ("without-map.js", chunk.replace("detail-chunk.js.map", "missing.js.map"), "application/javascript", "GET"),
        ("oversize.js", "/*" + "x" * 530000 + "*/", "application/javascript", "GET"),
        ("api/items/detail", '{"ok":true}', "application/json", "POST"),
    ])
    cfg = folder / "p4.toml"
    cfg.write_text("""[[projects]]
id="webpack-demo"
gori_db="gori.sqlite"
origins=["https://p0.invalid"]
safe_names=["api","items","detail","detail-chunk.js","without-map.js","oversize.js"]
sources=["import"]
""")
    Sync(load(cfg)["webpack-demo"]).run()
    app = create_app(cfg, automatic=False)
    base = "/api/v1/projects/webpack-demo/javascript"
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:

        def analyze(fid):
            route = f"{base}/import/{fid}"
            state = (
                client.post(route, headers={"X-Webmap-Action": "sync"})
                .raise_for_status()
                .json()
            )
            return state, client.get(route).raise_for_status().json()

        assert client.get("/javascript").status_code == 200
        first, mapped = analyze(1)
        duplicate, _ = analyze(3)
        _, unmapped = analyze(4)
        partial, _ = analyze(5)
        assert first == {"status": "OK", "cached": False}
        assert duplicate == {"status": "OK", "cached": True}
        assert partial["status"] == "TRUNCATED"
        assert mapped["map_status"] == "CAPTURED_MAP", mapped["map_status"]
        assert unmapped["map_status"] == "MAP_UNAVAILABLE"
        reference = next(c for c in mapped["calls"] if c["path"] == "/api/items/detail")
        assert (
            reference["original"]["file"] == "detail.js"
            and reference["original"]["line"] == 2
        )
        assert reference["method"] == "POST" and reference["observed_endpoint"]
        assert any(f["name"] == "detail" for f in mapped["functions"])
        assert "P4_PRIVATE_FIXTURE" not in json.dumps(mapped)
        assert all(not c.get("original") for c in unmapped["calls"])
    result = {
        "flow": 1,
        "function": "detail",
        "method": "POST",
        "path": "/api/items/detail",
        "bundle": f"{reference['line']}:{reference['column']}",
        "original": reference["original"],
        "duplicate_cached": duplicate["cached"],
        "truncated": partial["status"],
        "missing_map": unmapped["map_status"],
        "observed_endpoint": reference["observed_endpoint"],
    }
    report = ROOT / ".p2-local"
    report.mkdir(exist_ok=True)
    (report / "p4-result.json").write_text(json.dumps(result, ensure_ascii=False))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if keep:
        uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False)


def run_next(folder, dependencies):
    modules = Path(dependencies).resolve() / "node_modules"
    (folder / "node_modules").symlink_to(modules, target_is_directory=True)
    (folder / "package.json").write_text('{"name":"webmap-next-test","private":true}')
    (folder / "next.config.mjs").write_text("export default { experimental: { cpus: 2 } };")
    app = folder / "app"
    app.mkdir()
    (app / "layout.js").write_text("export default function Root({children}) { return <html><body>{children}</body></html>; }")
    (app / "page.js").write_text("""'use client';
export default function Fixtures() {
  return <main>
    <button onClick={() => fetch('/api/fixture/direct')}>Direct</button>
    <button onClick={() => import('./transport').then(transport => transport.load('/api/fixture/wrapped'))}>Wrapper</button>
    <button onClick={() => fetch('/api/fixture/preview')}>Preview</button>
  </main>;
}
""")
    (app / "transport.js").write_text("""export function load(path) {
  return fetch(path, {headers:{'X-Fixture-Client':'NEXT_WRAPPER_FIXTURE'}});
}
""")
    route = app / "api" / "fixture" / "[name]"
    route.mkdir(parents=True)
    (route / "route.js").write_text("export function GET() { return Response.json({ok:true}); }")
    subprocess.run(
        ["node", str(modules / "next/dist/bin/next"), "build", "--webpack"],
        cwd=folder, env={**os.environ,"NEXT_TELEMETRY_DISABLED":"1"}, check=True, timeout=180,
    )
    source = folder / ".next"
    samples = []
    for chunk in sorted((source / "static/chunks").rglob("*.js")):
        text = chunk.read_text()
        if "/api/fixture/" in text or "NEXT_WRAPPER_FIXTURE" in text:
            samples.append(("_next/" + chunk.relative_to(source).as_posix(), text, "application/javascript", "GET"))
    assert len(samples) >= 2
    assert any("NEXT_WRAPPER_FIXTURE" in text and "/api/fixture/" not in text for _, text, _, _ in samples)
    assert all(text.count("\n") < 10 for _, text, _, _ in samples)
    config = folder / "next.toml"
    config.write_text("""[[projects]]
id="next-fixture"
gori_db="gori.sqlite"
origins=["https://p0.invalid"]
safe_names=["api","fixture","direct","preview","wrapped"]
sources=["import"]
""")
    import_samples(folder, samples + [
        ("api/fixture/direct", '{"ok":true}', "application/json", "GET"),
        ("api/fixture/wrapped", '{"ok":true}', "application/json", "GET"),
    ])
    Sync(load(config)["next-fixture"]).run()
    base = "/api/v1/projects/next-fixture"
    webapp = create_app(config, automatic=False)
    headers = {"X-Webmap-Action": "sync"}
    calls = []
    with TestClient(webapp, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        for fid in range(1, len(samples)+1):
            url = f"{base}/javascript/import/{fid}"
            assert client.post(url, headers=headers).raise_for_status().json()["status"] == "OK"
            calls.extend(client.get(url).raise_for_status().json()["calls"])
        mapped = client.post(base + "/map/sitemap/tree", headers=headers,
                             json={"javascript": True, "q": "/api/fixture/"}).raise_for_status().json()
    routes = {row["path"]: row for row in mapped["results"]}
    direct = any(row["path"] == "/api/fixture/direct" and row["observed_endpoint"] for row in calls)
    preview = bool(routes["/api/fixture/preview"]["reference_key"])
    wrapper_http = routes["/api/fixture/wrapped"]["observations"] > 0
    wrapper_static = any(row["path"] == "/api/fixture/wrapped" for row in calls)
    unresolved = any(row["state"] == "DYNAMIC_UNRESOLVED" for row in calls)
    assert direct and preview and wrapper_http and (wrapper_static or unresolved)
    result = {
        "chunks": len(samples), "direct": direct, "jsOnly": preview, "wrapperHttp": wrapper_http,
        "wrapperStatic": wrapper_static, "dynamicUnresolved": unresolved,
    }
    report = ROOT / ".p2-local"
    report.mkdir(exist_ok=True)
    (report / "nextjs-result.json").write_text(json.dumps(result, ensure_ascii=False))
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    opts = argparse.ArgumentParser()
    opts.add_argument("--serve", action="store_true")
    opts.add_argument("--next-deps", type=Path, help="Next.js 시험용 임시 npm 프로젝트")
    args = opts.parse_args()
    with tempfile.TemporaryDirectory(prefix="webmap-p4-") as directory:
        if args.next_deps:
            run_next(Path(directory), args.next_deps)
        else:
            run(Path(directory), args.serve)
