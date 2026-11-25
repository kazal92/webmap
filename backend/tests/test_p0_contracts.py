"""합성 HAR의 기대 결과와 WSL Gori 0.9.4의 저장된 실측 결과를 대조한다."""
import json
from pathlib import Path
from urllib.parse import urlsplit

FIXTURES = Path(__file__).parent / "fixtures/gori/p0"
OBSERVED = FIXTURES / "observed"


def load(name):
    return json.loads((OBSERVED / f"{name}.json").read_text())


def test_history_matches_har():
    entries = json.loads((FIXTURES / "synthetic.har").read_text())["log"]["entries"]
    rows = [json.loads(line) for line in (OBSERVED / "history.jsonl").read_text().splitlines()]
    assert [r["id"] for r in rows] == [4, 3, 2, 1]
    for row, entry in zip(reversed(rows), entries, strict=True):
        assert row["url"] == entry["request"]["url"]
        assert row["method"] == entry["request"]["method"]
        assert row["status"] == entry["response"]["status"]
        assert row["source"] == "import"
        assert row["created_at_iso"] == "2026-11-23T01:00:00.000Z"


def test_sitemap_and_export():
    root, = load("sitemap")
    assert root["origin"] == "https://p0.invalid"
    api = next(n for n in root["children"] if n["label"] == "api")
    assert set(api["children"][0]["methods"]) == {"GET", "POST"}
    spec = load("sitemap-export")
    assert spec["openapi"] == "3.0.3"
    entries = json.loads((FIXTURES / "synthetic.har").read_text())["log"]["entries"]
    for entry in entries:
        req = entry["request"]
        op = spec["paths"][urlsplit(req["url"]).path][req["method"].lower()]
        assert str(entry["response"]["status"]) in op["responses"]


def test_params_samples_are_present():
    rows = load("sitemap-params")
    assert {(r["method"], r["location"], r["name"]) for r in rows} == {
        ("GET", "query", "page"), ("POST", "json", "category")
    }
    assert all(r["samples"] for r in rows)


def test_js_reference_provenance():
    rows = load("sitemap-js")
    assert {r["path"]: r["requested"] for r in rows} == {
        "/api/items": True, "/api/preview": False
    }
    assert all(r["flow_id"] == 3 and r["line"] == 1 for r in rows)


def test_show_size_limit():
    detail = load("show")
    for side in ("request", "response"):
        body = detail[side]["body"]
        assert body["truncated"] and body["shown_size"] == 4 < body["size"]


def test_sensitive_header_masking():
    headers = load("masked-headers")
    assert headers["Authorization"] == headers["Cookie"] == "[REDACTED]"
    assert all("P0_FAKE_SECRET" not in p.read_text() for p in OBSERVED.iterdir())
