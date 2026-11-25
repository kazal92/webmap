"""실제 Webpack 산출물을 합성 HAR에 담아 Gori·P4 화면으로 검증한다."""

import argparse
import copy
import json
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
    har = json.loads(
        (ROOT / "backend/tests/fixtures/gori/p0/synthetic.har").read_text()
    )
    template = har["log"]["entries"][0]
    har["log"]["entries"] = []

    def capture(path, body, mime, method="GET"):
        entry = copy.deepcopy(template)
        entry["request"].update(url="https://p0.invalid/" + path, method=method)
        response = entry["response"]
        response["headers"] = [{"name": "Content-Type", "value": mime}]
        size = len(body.encode())
        response.update(
            bodySize=size, content={"size": size, "mimeType": mime, "text": body}
        )
        har["log"]["entries"].append(entry)

    capture("detail-chunk.js", chunk, "application/javascript")
    capture("detail-chunk.js.map", source_map, "application/json")
    capture("detail-chunk.js", chunk, "application/javascript")
    capture(
        "without-map.js",
        chunk.replace("detail-chunk.js.map", "missing.js.map"),
        "application/javascript",
    )
    capture("oversize.js", "/*" + "x" * 530000 + "*/", "application/javascript")
    capture("api/items/detail", '{"ok":true}', "application/json", "POST")
    db = folder / "gori.sqlite"
    subprocess.run(
        ["gori", "run", "import", f"--db={db}", "--har=-"],
        input=json.dumps(har),
        text=True,
        timeout=20,
        check=True,
        capture_output=True,
    )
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


if __name__ == "__main__":
    opts = argparse.ArgumentParser()
    opts.add_argument("--serve", action="store_true")
    with tempfile.TemporaryDirectory(prefix="webmap-p4-") as directory:
        run(Path(directory), opts.parse_args().serve)
