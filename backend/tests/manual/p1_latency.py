"""WSL 기본 60초 주기에서 실제 Gori에 추가된 두 기록의 반영 지연 측정."""

import subprocess
import tempfile
import time
from pathlib import Path

from app.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]


def measure(directory):
    db = directory / "source.sqlite"
    config = directory / "config.toml"
    config.write_text(
        (ROOT / "config.example.toml")
        .read_text()
        .replace("/absolute/path/to/gori-project.sqlite", str(db))
        .replace('["proxy"]', '["import"]')
        .replace('"category"', '"category","first","second","initial"')
    )

    def add(path):
        subprocess.run(
            ["gori", "run", "import", f"--db={db}", "--urls=-"],
            input=f"https://p0.invalid/{path}\n",
            text=True,
            check=True,
            capture_output=True,
        )

    add("initial")
    with TestClient(
        create_app(config), base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as client:

        def paths():
            return {
                r["path"]
                for r in client.get("/api/v1/projects/demo/endpoints")
                .raise_for_status()
                .json()
            }

        def wait(predicate, seconds):
            start = time.monotonic()
            while not predicate():
                if time.monotonic() - start > seconds:
                    raise TimeoutError("예약 수집 지연")
                time.sleep(0.25)

        wait(lambda: "/initial" in paths(), 15)
        added = {}
        for path in ("first", "second"):
            add(path)
            added[path] = time.monotonic()
            time.sleep(2)
        wait(lambda: {"/first", "/second"} <= paths(), 85)
        delays = [round(time.monotonic() - t, 2) for t in added.values()]
        print(
            "60초 주기 새 Flow 반영 지연(초)", delays, "평균", round(sum(delays) / 2, 2)
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="webmap-p1-latency-") as tmp:
        measure(Path(tmp))
