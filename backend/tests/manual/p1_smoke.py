"""실제 Gori + 예약 수집 + 인증된 ASGI 화면/API + 재시작 검증."""

import json
import subprocess
import tempfile
import time
from pathlib import Path

from app.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]


def verify(folder):
    source = folder / "source.sqlite"
    config = folder / "config.toml"
    cfg = (ROOT / "config.example.toml").read_text()
    config.write_text(
        cfg.replace("/absolute/path/to/gori-project.sqlite", str(source))
        .replace('["proxy"]', '["import"]')
        .replace("scan_js = false", "scan_js = true")
    )
    for args in [
        [
            "import",
            "--har=" + str(ROOT / "backend/tests/fixtures/gori/p0/synthetic.har"),
        ],
        ["project", "scope", "add", "--type=host", "--pattern=p0.invalid"],
        ["project", "scope", "enable"],
    ]:
        subprocess.run(
            ["gori", "run", *args, f"--db={source}"], check=True, capture_output=True
        )
    previous = None
    for cycle in range(2):
        with TestClient(
            create_app(config), base_url="http://localhost", client=("127.0.0.1", 50000)
        ) as c:
            base = "/api/v1/projects/demo"
            for _ in range(100):
                state = c.get(base + "/sync/status").json()
                if state.get("error"):
                    raise AssertionError(state)
                if state.get("last_success"):
                    break
                time.sleep(0.05)
            assert c.get("/").status_code == 200
            assert (
                c.post(base + "/sync", headers={"X-Webmap-Action": "sync"}).status_code
                == 200
            )
            counts = c.get(base + "/summary").json()
            rows = c.get(base + "/endpoints").json()
            changes = c.get(base + "/changes").json()
            assert counts == {"endpoints": 4, "observations": 4}
            assert any(
                r["path"] == "/api/preview" and r["method"] == "UNKNOWN" for r in rows
            )
            if cycle:
                assert previous == changes
            previous = changes
            print(
                json.dumps(
                    {
                        "cycle": cycle + 1,
                        **counts,
                        "inventory_rows": len(rows),
                        "changes": len(changes),
                    }
                )
            )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="webmap-p1-") as tmp:
        verify(Path(tmp))
