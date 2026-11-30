import hashlib
import io
import json
import os
import sqlite3
import tarfile
import zipfile
from collections import Counter
from pathlib import Path
from uuid import uuid4

import phonenumbers
import pytest
from fastapi.testclient import TestClient

from app import betterleaks, chrome_capture, http_privacy
from app.chrome_store import ChromeStore, archive_site_id
from app.http_privacy import EMAIL, PHONE, RULE_VERSION, analyze_record, analyze_response, analyze_secrets, analyzer, matched_value
from app.js_parser import sha
from app.main import create_app


def example_phone(kind, form):
    return phonenumbers.format_number(phonenumbers.example_number_for_type("KR", kind), form)


def test_json_offsets_distinguish_equal_values_and_decode_escapes():
    text = r'{"🧪":[{"email":"\ud83e\uddea buyer\u0040example.test"},{"value":"buyer@example.test"}]}'
    coverage, findings = analyze_response({"state": "available", "text": text}, "application/json")
    assert coverage == "complete"
    assert [(hit["path"], hit["entity"], hit["priority"], text[hit["start"]:hit["end"]])
            for hit in findings] == [
        (("🧪", 0, "email"), EMAIL, "high", r"buyer\u0040example.test"),
        (("🧪", 1, "value"), EMAIL, "normal", "buyer@example.test"),
    ]


@pytest.mark.parametrize("kind,form", [
    (phonenumbers.PhoneNumberType.MOBILE, phonenumbers.PhoneNumberFormat.NATIONAL),
    (phonenumbers.PhoneNumberType.MOBILE, phonenumbers.PhoneNumberFormat.INTERNATIONAL),
    (phonenumbers.PhoneNumberType.MOBILE, phonenumbers.PhoneNumberFormat.E164),
    (phonenumbers.PhoneNumberType.FIXED_LINE, phonenumbers.PhoneNumberFormat.NATIONAL),
])
def test_korean_phone_formats_with_no_field_name(kind, form):
    value = example_phone(kind, form)
    text = f'{{"value":"문의 {value}입니다"}}'
    _, findings = analyze_response({"state": "available", "text": text})
    assert [(hit["entity"], text[hit["start"]:hit["end"]]) for hit in findings] == [(PHONE, value)]


def test_does_not_call_presidio_default_online_email_validator(monkeypatch):
    import tldextract

    def fail_online(*args, **kwargs):
        pytest.fail("tried to use the public suffix lookup")

    monkeypatch.setattr(tldextract, "extract", fail_online)
    _, findings = analyze_response({"state": "available", "text": "Buyer+notice@internal.example"})
    assert [hit["entity"] for hit in findings] == [EMAIL]


def test_context_is_used_for_priority_and_invalid_values_are_excluded():
    phone = example_phone(phonenumbers.PhoneNumberType.MOBILE, phonenumbers.PhoneNumberFormat.NATIONAL)
    text = (
        f'{{"orderId":"{phone}","전화번호":"{phone}",'
        '"email":null,"mobile":"050-123","badEmail":"a..b@example.test",'
        '"foreignPhone":"+1 650-253-0000","id":20261129161720}'
    )
    coverage, findings = analyze_response({"state": "available", "text": text})
    assert coverage == "complete"
    assert [(hit["path"], hit["entity"], hit["priority"]) for hit in findings] == [
        (("orderId",), PHONE, "low"), (("전화번호",), PHONE, "high"),
    ]


@pytest.mark.parametrize("state,raw,coverage,count", [
    ("truncated", '{"contact":"buyer@example.test","name":', "partial", 1),
    ("available", '{"contact":"buyer@example.test",', "text_fallback", 1),
    ("available", "문의 buyer@example.test", "complete", 1),
    ("available", None, "unavailable", 0),
    ("truncated", None, "unavailable", 0),
    ("binary", None, "binary", 0),
    ("interrupted", None, "interrupted", 0),
    ("none", None, "none", 0),
])
def test_scan_coverage(state, raw, coverage, count):
    media = "application/json" if raw and raw.startswith("{") else "text/plain"
    status, findings = analyze_response({"state": state, "text": raw}, media)
    assert status == coverage
    assert len(findings) == count


@pytest.mark.parametrize("kind,positive,negative", [
    ("CREDIT_CARD", 4111111111111111, 4111111111111112),
    ("KR_RRN", "010203-3999999", "019903-3999999"),
    ("KR_FRN", "010203-5999999", "019903-5999999"),
    ("KR_DRIVER_LICENSE", "11-23-456789-01", "00-23-456789-01"),
    ("KR_PASSPORT", "M123A4567", "A123A4567"),
])
def test_predefined_recognizers_detect_synthetic_values_and_reject_near_matches(kind, positive, negative):
    raw = json.dumps({"values": [positive, negative]}, ensure_ascii=False)
    _, findings = analyze_response({"state": "available", "text": raw})
    assert [(finding["path"], raw[finding["start"]:finding["end"]])
            for finding in findings if finding["entity"] == kind] == [(("values", 0), str(positive))]


def test_registry_enables_global_and_korean_formats():
    engine = analyzer().analyzer_engine
    assert set(engine.get_supported_entities("en")) == {
        EMAIL, PHONE, "CREDIT_CARD", "IP_ADDRESS", "MAC_ADDRESS", "URL", "UUID",
        "DATE_TIME", "IBAN_CODE", "CRYPTO", "MEDICAL_LICENSE",
    }
    assert set(engine.get_supported_entities("ko")) == {
        "KR_RRN", "KR_FRN", "KR_DRIVER_LICENSE", "KR_PASSPORT", "KR_BRN",
    }


@pytest.mark.parametrize("kind,positive,negative", [
    ("IP_ADDRESS", "10.0.0.5", "999.999.999.999"),
    ("IP_ADDRESS", "2001:db8::1", "2001:db8::99999"),
    ("MAC_ADDRESS", "00:1A:2B:3C:4D:5E", "GG:GG:GG:GG:GG:GG"),
    ("URL", "https://example.com/index", "https://"),
    ("UUID", "550e8400-e29b-41d4-a716-446655440000", "00000000-0000-0000-0000-000000000000"),
    ("DATE_TIME", "2026-11-30", "2026-99-99"),
    ("IBAN_CODE", "GB82 WEST 1234 5698 7654 32", "GB82 WEST 1234 5698 7654 33"),
    ("CRYPTO", "1BoatSLRHtKNngkdXEeobR76b53LETtpyT", "1BoatSLRHtKNngkdXEeobR76b53LETtpyX"),
    ("MEDICAL_LICENSE", "AB1234563", "AB1234564"),
    ("KR_BRN", "123-45-67891", "123-45-67892"),
])
def test_extended_types_scan_ordinary_fields(kind, positive, negative):
    raw = json.dumps({"backendValue": positive, "decoy": negative})
    coverage, findings = analyze_response({"state": "available", "text": raw})
    assert coverage == "complete"
    assert [(hit["path"], raw[hit["start"]:hit["end"]]) for hit in findings if hit["entity"] == kind] == [
        (("backendValue",), positive),
    ]


def test_request_query_headers_and_js_map_exact_original_positions():
    url = "http://localhost/api?email=%ED%95%9C%40example.test&email=other%40example.test#ignored%40example.test"
    request_text = r'{"replyTo":"team\u0040example.test"}'
    script_text = "const note='🧪';\nconst apiKey = 'SYNTHETIC_PRIVATE_314159';\n// js@example.test"
    message = {
        "url": url,
        "request_headers": {"X-Contact": "req@example.test"},
        "wire_request_headers": {"x-contact": "req@example.test", "X-Alt": "wire@example.test"},
        "response_headers": {"X-Owner": "res@example.test"},
        "request_body": {"state": "available", "text": request_text},
        "response_body": {"state": "available", "text": script_text},
    }
    coverage, findings = analyze_record(message, script=True)
    assert coverage == {"request_body": "complete", "script": "complete"}
    arrays = {"request_query": url, "request_body": request_text, "script": script_text}
    values = []
    for hit in findings:
        raw = message[hit["source"]][hit["path"][0]] if "source" in hit else arrays[hit["section"]]
        value = raw[hit["start"]:hit["end"]]
        assert matched_value(message, hit) == value
        values.append((hit["section"], value))
    assert values == [
        ("request_query", "%ED%95%9C%40example.test"),
        ("request_query", "other%40example.test"),
        ("request_headers", "req@example.test"),
        ("request_headers", "wire@example.test"),
        ("response_headers", "res@example.test"),
        ("request_body", r"team\u0040example.test"),
        ("script", "js@example.test"),
        ("script", "SYNTHETIC_PRIVATE_314159"),
    ]
    credential = findings[-1]
    assert (credential["line"], credential["column"]) == (2, 17)


def test_capture_migration_for_js_without_http(tmp_path):
    path = tmp_path / "project.sqlite3"
    chrome = ChromeStore(path)
    origin = "http://localhost:4111"
    site = archive_site_id(origin)
    asset = str(uuid4())
    content = r'void "legacy@example.test";'
    with chrome.database(write=True) as db:
        db.execute("INSERT INTO chrome_sites(id,origin,project) VALUES (?,?,?)", (site, origin, "legacy"))
        db.execute("INSERT INTO chrome_script_bodies VALUES (?,?,?)", (site, sha(content), content))
        db.execute("INSERT INTO chrome_scripts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (asset, site, "old", origin + "/old.js", "GET", 200, 200, 5, "available", sha(content), asset, None))
        db.execute("DROP TABLE chrome_privacy_scans")
        db.execute("""CREATE TABLE chrome_privacy_scans (
            site TEXT, record TEXT, version INTEGER, coverage TEXT, findings TEXT, PRIMARY KEY(site,record),
            FOREIGN KEY(site,record) REFERENCES chrome_records(site,id) ON DELETE CASCADE
        )""")
    migrated = ChromeStore(path)
    through, entries = migrated.privacy_queue(site, RULE_VERSION, None, 10)
    assert through == 0 and len(entries) == 1
    record, message, script, cursor, needs_privacy, needs_secrets = entries[0]
    assert record == asset and script and cursor < 0 and needs_privacy and not needs_secrets
    coverage, findings = analyze_record(message, script=script)
    migrated.save_privacy(site, RULE_VERSION, [(record, coverage, findings)])
    _, summary, result = migrated.privacy_results(site, RULE_VERSION, {EMAIL}, "script", 10, 0)
    assert summary == {EMAIL: 1}
    finding = result[0]["findings"][0]
    assert finding["evidence"][0]["script_only"] and finding["line"] == 1
    assert finding["matched"] == "legacy@example.test"
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_saved_scan_is_incremental_scoped_and_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBMAP_CHROME_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.delenv("WEBMAP_BROWSER_TOKEN", raising=False)
    monkeypatch.setattr(chrome_capture, "discover_secret_scanner", lambda *_: ("missing", None))
    config = tmp_path / "config.toml"
    config.write_text("[server]\n", encoding="utf-8")
    site = "http://localhost:4111"
    origin = {"Origin": "chrome-extension://" + "a" * 32, "X-Webmap-Browser-Key": ""}
    action = {"X-Webmap-Action": "sync"}
    api = "/api/v1/chrome"

    def client():
        return TestClient(create_app(config), base_url="http://127.0.0.1:8888", client=("127.0.0.1", 51000))

    def start(web, **params):
        return web.post(api + "/capture/start", json={"origin": site, **params},
                        headers=origin).raise_for_status().json()

    def store(web, session, text=None, state="available", at=0):
        item = {
            "id": str(uuid4()), "url": site + "/api/order", "document": site + "/orders", "at": at,
            "method": "GET", "resource": "Fetch", "status": 200, "media": "application/json",
            "request_body": {"state": "none"},
            "response_body": {"state": state, "text": text},
        }
        web.post(api + "/capture/" + session["id"] + "/record", json=item,
                 headers=origin).raise_for_status()
        return item["id"]

    with client() as web:
        session = start(web)
        base = api + "/sites/" + session["site"]
        url = base + "/privacy"
        valid = '{"buyer":{"email":"buyer@example.test"}}'
        found = store(web, session, valid, at=1)
        store(web, session, state="unavailable", at=2)
        for _ in range(11):
            store(web, session, '{}')
        project = web.post(api + "/projects", headers=action, json={"name": "별도"}).raise_for_status().json()
        other_session = start(web, project=project["id"])
        other = api + "/sites/" + other_session["site"] + "/privacy"
        store(web, other_session, '{"email":"other@example.test"}')

        pending = web.get(url).json()
        assert pending["coverage"] == {"pending": 13} and not pending["items"]
        assert pending["betterleaks"]["status"] == "missing"
        assert web.post(url, json={}).status_code == 403
        scan = web.post(url, json={}, headers=action).raise_for_status().json()
        assert (scan["processed"], scan["more"]) == (12, True)
        partial = store(web, session, '{"mail":"partial@example.test"', state="truncated", at=3)
        assert web.post(url, json={"through": scan["through"]}, headers=action).json()["processed"] == 1
        response = web.get(url).raise_for_status()
        assert response.headers["Cache-Control"] == "no-store"
        data = response.json()
        assert data["coverage"] == {"request_body": {"none": 13}, "pending": 1,
                                    "response_body": {"complete": 12, "unavailable": 1}}
        assert data["summary"] == {EMAIL: 1}
        assert [hit["evidence"][0]["record"] for hit in data["items"][0]["findings"]] == [found]
        assert data["items"][0]["method"] == "GET"
        assert data["items"][0]["findings"][0]["matched"] == "buyer@example.test"
        assert data["items"][0]["findings"][0]["evidence"][0]["engine"].startswith("Presidio ")
        assert valid not in str(data)
        assert web.get(base + "/records/" + found).json()["response_body"]["text"] == valid
        assert web.get(other).json()["coverage"] == {"pending": 1}

    with client() as web:
        assert web.get(url).json() == data
        assert web.post(url, json={}, headers=action).json()["processed"] == 1
        assert web.post(url, json={}, headers=action).json()["processed"] == 0
        assert web.get(url, params={"entity": PHONE}).json()["items"] == []
        result = web.get(url, params={"entity": EMAIL}).json()
        assert len(result["items"]) == 1
        assert [hit["evidence"][0]["record"] for hit in result["items"][0]["findings"]] == [partial, found]
        assert result["coverage"] == {"request_body": {"none": 14},
                                      "response_body": {"complete": 12, "partial": 1, "unavailable": 1}}
        assert web.get(url, params={"scope": "request"}).json()["items"] == []

    def advance(engine):
        monkeypatch.setattr(chrome_capture, "discover_secret_scanner", lambda *_: ("ready", engine))

    advance(betterleaks.Scanner("unused", "1.10.1"))
    monkeypatch.setattr(chrome_capture, "analyze_secrets", lambda *args, **kwargs: ("error", []))
    with client() as web:
        scan = web.post(url, json={}, headers=action).raise_for_status().json()
        rest = web.post(url, json={"through": scan["through"], "after": scan["after"]},
                        headers=action).raise_for_status().json()
        assert scan["more"] and rest["processed"] == 2 and not rest["more"]
        assert web.get(url).json()["betterleaks"]["coverage"] == {"error": 14}

    monkeypatch.setattr(chrome_capture, "analyze_secrets", lambda *args, **kwargs: ("complete", []))
    with client() as web:
        scan = web.post(url, json={}, headers=action).raise_for_status().json()
        web.post(url, json={"through": scan["through"], "after": scan["after"]},
                 headers=action).raise_for_status()
        assert web.get(url).json()["betterleaks"]["coverage"] == {"complete": 14}
        assert web.post(url, json={}, headers=action).json()["processed"] == 0


def test_privacy_groups_reuse_identical_inputs_and_preserve_occurrences(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBMAP_CHROME_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setenv("WEBMAP_BROWSER_TOKEN", "")
    scanner = betterleaks.Scanner("fixture", "1.10.1")
    monkeypatch.setattr(chrome_capture, "discover_secret_scanner", lambda *_: ("ready", scanner))
    body_scans, secret_scans = [], []
    scan_body = http_privacy.scan_body

    def count_body(body, media, section):
        if body.get("text"):
            body_scans.append((section, body["text"]))
        return scan_body(body, media, section)

    def count_secrets(_scanner, texts):
        secret_scans.extend(texts)
        return "complete", []

    monkeypatch.setattr(http_privacy, "scan_body", count_body)
    monkeypatch.setattr(betterleaks, "scan", count_secrets)
    config = tmp_path / "config.toml"
    config.write_text("[server]\n")
    site = "http://localhost:4111"
    capture = "/api/v1/chrome/capture/"
    headers = {"Origin": "chrome-extension://" + "a" * 32, "X-Webmap-Browser-Key": ""}
    action = {"X-Webmap-Action": "sync"}
    same = '{"user":{"email":"buyer@example.test","copy":"buyer@example.test"},"ip":"10.0.0.5"}'
    changed = '{"user":{"email":"other@example.test"}}'
    script = 'const reader = "script@example.test";'

    def client():
        return TestClient(create_app(config), base_url="http://127.0.0.1:8888", client=("127.0.0.1", 51000))

    def start(web):
        return web.post(capture + "start", json={"origin": site}, headers=headers).raise_for_status().json()

    def upload(web, session, path, content, at, *, is_script=False):
        row = {"id": str(uuid4()), "url": site + path, "document": site + "/", "at": at,
               "method": "GET", "resource": "Script" if is_script else "Fetch", "status": 200,
               "media": "application/javascript" if is_script else "application/json",
               "response_headers": {"X-Request-Number": str(at)}, "request_body": {"state": "none"},
               "response_body": {"state": "available", "text": content}}
        web.post(capture + session["id"] + "/record", headers=headers, json=row).raise_for_status()
        return row

    def analyze(web, url):
        cursor = {}
        progress = []
        while True:
            result = web.post(url, headers=action, json=cursor).raise_for_status().json()
            progress.append((result["groups_before"], result["groups_remaining"]))
            if not result["more"]:
                return progress
            cursor = {key: result[key] for key in ("through", "after")}

    with client() as web:
        session = start(web)
        base = "/api/v1/chrome/sites/" + session["site"]
        url = base + "/privacy"
        duplicates = [upload(web, session, "/api/items/42", same, index) for index in range(13)]
        upload(web, session, "/api/items/43", changed, 14)
        upload(web, session, "/app.js?v=1", script, 15, is_script=True)
        upload(web, session, "/app.js?v=2", script, 16, is_script=True)
        assert analyze(web, url) == [(2, 2), (2, 0)]
        assert Counter(body_scans) == {("response_body", same): 1, ("response_body", changed): 1, ("script", script): 1}
        assert all(secret_scans.count(content) == 1 for content in (same, changed, script))
        results = web.get(url, params={"entity": EMAIL + ",IP_ADDRESS"}).raise_for_status().json()
        assert results["summary"] == {EMAIL: 4, "IP_ADDRESS": 1}
        js, http = results["items"]
        assert (js["path"], http["path"], http["method"]) == ("/app.js", "/api/items/{id}", "GET")
        assert len(js["findings"][0]["evidence"]) == 2
        assert len(http["findings"]) == 4
        email = next(hit for hit in http["findings"] if len(hit["evidence"]) == 13 and hit["path"][-1] == "email")
        assert email["matched"] == "buyer@example.test" and js["findings"][0]["matched"] == "script@example.test"
        assert {item["record"] for item in email["evidence"]} == {row["id"] for row in duplicates}
        for item in email["evidence"]:
            original = web.get(base + "/records/" + item["record"]).raise_for_status().json()
            assert original["response_body"]["text"][item["start"]:item["end"]] == "buyer@example.test"
        filtered = web.get(url, params={"entity": "IP_ADDRESS", "scope": "response"}).raise_for_status().json()
        assert filtered["summary"] == {EMAIL: 3, "IP_ADDRESS": 1}
        assert [hit["entity"] for hit in filtered["items"][0]["findings"]] == ["IP_ADDRESS"]
        matched = web.post(url + "/search", headers=action, json={"query": " BUYER@EXAMPLE.TEST "}).raise_for_status().json()
        assert matched["summary"] == {EMAIL: 2}
        assert all(hit["matched"] == "buyer@example.test" for hit in matched["items"][0]["findings"])
        concrete = web.post(url + "/search", headers=action, json={"query": "/items/43"}).raise_for_status().json()
        assert [hit["matched"] for hit in concrete["items"][0]["findings"]] == ["other@example.test"]
        exhausted = web.post(url + "/search", headers=action, json={"query": "/items/43", "offset": 1}).raise_for_status().json()
        assert exhausted["summary"] == {EMAIL: 1} and exhausted["items"] == []

    with client() as web:
        upload(web, start(web), "/api/items/42", same, 18)
        assert analyze(web, url) == [(1, 0)]
        assert len(body_scans) == 3
        assert secret_scans.count(same) == 1
        assert web.get(url).json()["summary"] == results["summary"]


@pytest.mark.parametrize(("suffix", "name"), [("linux_x64.tar.gz", "betterleaks"), ("windows_x64.zip", "betterleaks.exe")])
def test_install_betterleaks_checks_hash_and_uses_managed_path(tmp_path, monkeypatch, suffix, name):
    monkeypatch.delenv("WEBMAP_BROWSER_TOKEN", raising=False)
    monkeypatch.setattr(betterleaks.shutil, "which", lambda _: None)
    config = tmp_path / "config.toml"
    config.write_text("[server]\n")
    destination = betterleaks.managed_executable(config).with_name(name)
    monkeypatch.setattr(betterleaks, "managed_executable", lambda _: destination)
    buffer = io.BytesIO()
    program = b"synthetic executable"
    if suffix.endswith(".zip"):
        with zipfile.ZipFile(buffer, "w") as package:
            package.writestr(name, program)
    else:
        with tarfile.open(fileobj=buffer, mode="w:gz") as package:
            member = tarfile.TarInfo(name)
            member.size = len(program)
            package.addfile(member, io.BytesIO(program))
    def identify(path, _mtime, _size):
        assert Path(path).read_bytes() == program
        return betterleaks.Scanner(path, "1.10.1")
    monkeypatch.setattr(betterleaks, "identify", identify)
    payload = buffer.getvalue()
    valid_hash = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(betterleaks, "installation_asset", lambda: (suffix, valid_hash))
    downloads = []

    def download(url, timeout):
        downloads.append(url)
        return io.BytesIO(b"invalid" if len(downloads) == 1 else payload)

    monkeypatch.setattr(betterleaks, "urlopen", download)
    monkeypatch.setenv("WEBMAP_CHROME_PROJECTS", str(tmp_path / "projects"))
    app = create_app(config, host="0.0.0.0")
    url = "/api/v1/chrome/settings/betterleaks"
    action = {"X-Webmap-Action": "sync"}
    with TestClient(app, base_url="http://127.0.0.1:8888", client=("127.0.0.1", 51000)) as web:
        assert web.post(url).status_code == 403
        assert web.post(url, headers=action).status_code == 503
        assert not destination.exists()
        expected = {"status": "ready", "version": "1.10.1"}
        assert web.post(url, headers=action).raise_for_status().json() == expected
        assert web.post(url, headers=action).raise_for_status().json() == expected
    with TestClient(app, base_url="http://127.0.0.1:8888", client=("192.0.2.10", 51000)) as web:
        assert web.post(url, headers=action).status_code == 403
    assert downloads == [f"{betterleaks.RELEASE}/betterleaks_1.10.1_{suffix}"] * 2
    status, installed = betterleaks.discover(destination)
    assert status == "ready" and installed.path == str(destination)


def test_betterleaks_maps_query_and_merges_rules(monkeypatch):
    def report(scanner, data):
        assert scanner.version == "1.10.1"
        assert data == b'api_key: "fake-value"'
        return [
            {"RuleID": rule, "StartLine": 1, "EndLine": 1, "StartColumn": 1,
             "EndColumn": len(data), "Match": data.decode(), "Secret": "fake-value"}
            for rule in ("test-a", "test-b")
        ]

    monkeypatch.setattr(betterleaks, "read_report", report)
    url = "http://localhost/path?api_key=%66ake-value"
    coverage, findings = analyze_secrets(betterleaks.Scanner("unused", "1.10.1"), {
        "url": url, "request_body": {"state": "none"}, "response_body": {"state": "none"},
    })
    assert coverage == "complete" and len(findings) == 1
    hit = findings[0]
    assert hit["rules"] == ["test-a", "test-b"] and hit["exact"]
    assert url[hit["start"]:hit["end"]] == "%66ake-value"


@pytest.mark.parametrize("padding", [0, 17500])
def test_betterleaks_binary_maps_repeated_secrets_on_unicode_line(monkeypatch, padding):
    executable = os.environ.get("WEBMAP_TEST_BETTERLEAKS")
    if not executable:
        pytest.skip("Set WEBMAP_TEST_BETTERLEAKS to exercise the real CLI")
    monkeypatch.setenv("PATH", os.pathsep.join((os.path.dirname(executable), os.environ.get("PATH", ""))))
    status, scanner = betterleaks.discover()
    assert status == "ready"
    sample = "Qw7Qz1eT45jX8fM6vK9nB2rU5cP3pJ1L"
    text = ('const title="한글🧪";' + 'x=configuration.defaultValue;' * padding
            + 'const x={apiKey:"' + sample + '",backupToken:"' + sample
            + '"};const demo={apiKey:"YOUR_API_KEY_HERE",env:"production"};')
    coverage, findings = analyze_secrets(scanner, {
        "url": "http://localhost/script.js", "request_body": {"state": "none"},
        "response_body": {"state": "available", "text": text},
    }, script=True)
    assert coverage == "complete"
    assert len(findings) == 2
    assert [hit["start"] for hit in findings] == [text.index(sample), text.rindex(sample)]
    assert all(hit["exact"] and text[hit["start"]:hit["end"]] == sample for hit in findings)
    assert all(hit["entity"] == betterleaks.ENTITY and hit["section"] == "script" for hit in findings)
    assert sample not in json.dumps(findings)


def test_url_detection_keeps_complete_urls_in_scripts():
    text = 'x=configuration.defaultValue;window.f=x.configProperty;let u="https://example.com/test";'
    _, findings = analyze_response({"state": "available", "text": text}, section="script")
    assert [text[hit["start"]:hit["end"]] for hit in findings if hit["entity"] == "URL"] == [
        "https://example.com/test",
    ]
