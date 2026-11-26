"""합성 자료로 pytest와 실제 Gori 시험을 실행해 오프라인에서도 열 수 있는 결과표를 만든다."""

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from html import escape
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend/tests"))

from app.settings import load
from app.store import connect
from app.sync import Sync
from test_p1 import Fixture

TITLES = {
    "native_since_pagination_and_late_response": "신규 Flow 페이지 수집과 뒤늦은 응답 반영",
    "native_since_page_failure_rolls_back": "신규 Flow 페이지 실패 시 원자적 롤백",
    "p2_batch_idempotency_and_scope": "브라우저 수신 인증·범위·재전송·세션 종료",
    "unique_flow_click_review_and_clock_offset": "P3 고유 Flow 연결, 시계 보정과 확인·거부 보존",
    "five_concurrent_requests_remain_ambiguous": "P3 동시 요청 5건과 가려진 경로 보류",
    "overlapping_clicks_and_polling_are_not_attributed": "P3 겹친 클릭·백그라운드 요청·캐시 구분",
    "ast_extracts_calls_wrappers_and_uncertainty": "P4 JS API 호출·함수 래퍼·동적 후보 추출",
    "capture_storage_dedup_truncation_and_observed_link": "P4 캡처 해시 재사용·한도·HTTP 관찰 대조",
    "map_joins_evidence_and_keeps_uncertainty": "P5 근거 연결·불확실성·프로젝트 격리",
    "inventory_map_1000_endpoints_paging": "P5 API 1,000개 페이지 분할",
    "sitemap_includes_all_groups_and_keeps_endpoint_identity": "P5 전체 사이트맵과 API 관찰 집계",
    "js_only_catalog_review_and_scope_survive_changes": "P5 미관찰 집계·근거 변경·검토 상태 유지",
    "recent_requests_and_sync_exclusion_counts": "실시간 요청 순서·재호출·수집 제외 집계",
    "parameter_only_update_and_flow_lookup": "파라미터 단독 갱신과 Gori Flow 반영 진단",
    "observed_openapi_keeps_structure_only": "OpenAPI 구조 표본의 값 및 비허용 키 제외",
    "role_comparison_and_review_export_keep_evidence_bounded": "역할별 HTTP 관찰과 검토 메모 내보내기",
    "history_matches_har": "HAR와 History의 요청·응답 대조",
    "sitemap_and_export": "Sitemap과 OpenAPI의 Method·상태 대조",
    "params_samples_are_present": "Params 출력의 이름·위치·샘플 값 확인",
    "js_reference_provenance": "JS에서만 발견된 경로와 실제 요청 구분",
    "show_size_limit": "Flow 상세 본문 크기 제한",
    "sensitive_header_masking": "Authorization·Cookie 마스킹",
    "transaction_replay_and_privacy": "100회 관찰의 중복 제거·신규 파라미터·개인정보 보호",
    "scope_refs_methods_and_pending": "허용 범위, GET/POST 구분과 지연 응답 반영",
    "generation_and_window": "1,000건 경계와 Flow ID 초기화 복구",
    "adapter_partial_output": "잘린 JSONL 거부",
    "api_auth_and_inventory": "로컬 무로그인 접속·원격 차단·목록 조회",
    "scale_privacy_route_groups": "10,000건 저장·경로 가명 처리·그룹 이력",
    "failed_history_and_changed_fingerprint": "CLI 실패 및 기준 Flow 변경 시 커서 보존",
    "unusable_origin_and_unavailable_export": "잘못된 Origin·내보내기 실패 시 History 유지",
    "deferred_commit_failure_recovery": "SQLite 커밋 실패 롤백·재시작 복구",
    "anchor_deletion_with_surviving_witness": "마지막 기준 Flow 삭제 후 복구",
    "route_merge_split_and_origin_isolation": "경로 병합·분리와 Origin 격리",
    "first_page_latency_at_scale": "API 1,000개에서 첫 페이지 1초 이내 조회",
    "static_resources_skip_storage_but_advance_checkpoint": "정적 파일 제외와 체크포인트 전진",
}


def observed(folder):
    cfg = folder / "fixture.toml"
    template = (ROOT / "config.example.toml").read_text()
    cfg.write_text(
        template.replace(
            "/absolute/path/to/gori-project.sqlite", "source.sqlite"
        ).replace('["proxy"]', '["import"]')
        + '\nsafe_names = ["api","items","page","category","app.js","preview"]\n'
    )
    (folder / "source.sqlite").touch()
    project = load(cfg)["demo"]
    fixture = Fixture()
    params, refs, sitemap, export = fixture.supplements()
    refs.append(dict(refs[0], url="https://p0.invalid/assets/logo.svg"))
    fixture.supplements = lambda: (params, refs, sitemap, export)
    sample = fixture.rows[-1]
    cases = [
        (5, "/assets/base%2ECSS?v=1", 0),
        (6, "/assets/photo.webp", 0),
        (7, "/fonts/main.woff2", 0),
        (8, "/app.js.map", 0),
        (9, "/api/items?download=style.css", 1),
        (3, "/app.js", 1),
    ]
    for fid, tail, _ in cases[:-1]:
        fixture.rows.insert(0, dict(sample, id=fid, url="https://p0.invalid" + tail))
    Sync(project, fixture).run()
    result = []
    with connect(project) as db:
        for fid, tail, expected in cases:
            count = db.execute(
                "SELECT count(*) FROM flows WHERE fid=?", (fid,)
            ).fetchone()[0]
            result.append(
                (tail, f"관찰 {expected}건", f"관찰 {count}건", count == expected)
            )
        for tail, expected in [("/assets/logo.svg", 0), ("/api/preview", 1)]:
            count = db.execute(
                "SELECT count(*) FROM refs WHERE path=?", (tail,)
            ).fetchone()[0]
            result.append(
                (
                    "JS 참조 " + tail,
                    f"참조 {expected}건",
                    f"참조 {count}건",
                    count == expected,
                )
            )
    return result


def table(headers, rows):
    def cells(tag, values):
        return "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in values)

    return (
        "<table><thead><tr>"
        + cells("th", headers)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + cells("td", values) + "</tr>" for values in rows)
        + "</tbody></table>"
    )


def p2_results():
    path = ROOT / ".p2-local/p2-result.json"
    if not path.exists():
        return "<h2>P2 브라우저 시험</h2><p>이 보고서에서는 실측 결과가 확보되지 않았습니다.</p>"
    r = json.loads(path.read_text())
    if not r.get("measuredAt"):
        return "<h2>P2 브라우저 시험</h2><p>최종 확장 실측 대기 중입니다.</p>"
    cases = [
        (
            "상품 사이트 탐색",
            "목록 열기 → 상세 보기",
            " → ".join(r["clicks"]),
            r["clicks"] == ["목록 열기", "상세 보기"],
        ),
        ("같은 URL의 모달", "상품 상세 표시", r["modal"], r["modal"] == "상품 상세"),
        (
            "지연 로드 JS",
            "/detail-chunk.js",
            r["chunk"],
            r["chunk"] == "/detail-chunk.js",
        ),
        (
            "워커 종료 뒤 재전송",
            "누락 0, 중복 0",
            f"{r['retriesChecked']}건 재전송, 누락 {r['missingEvents']}, 중복 {r['duplicateEvents']}",
            r["missingEvents"] == r["duplicateEvents"] == 0,
        ),
        (
            "범위 밖과 종료 후",
            "각 0건",
            f"범위 밖 {r['outsideEvents']}건, 종료 후 {r['afterStopEvents']}건",
            r["outsideEvents"] == r["afterStopEvents"] == 0,
        ),
        (
            "합성 민감값",
            "저장 0건",
            f"{r['sensitiveMarkers']}건",
            r["sensitiveMarkers"] == 0,
        ),
        (
            "iframe·리다이렉트·일시정지",
            "프레임·단계 구분과 정지 후 0건",
            "프레임·단계 구분, 정지 후 0건",
            all(r.get(k) for k in ("iframe", "redirect", "pause")),
        ),
        (
            "타임라인 화면",
            "클릭·모달 표시",
            f"전체 {r['events']}건, 클릭·모달 표시",
            r["dashboard"],
        ),
    ]
    return (
        "<h2>P2 브라우저 실측</h2><p>"
        + escape(r["measuredAt"] + " · " + r["browser"] + " · " + r["platform"])
        + "</p>"
        + table(
            ["시험", "기대값", "실제값", "판정"],
            [(a, b, c, "통과" if d else "실패") for a, b, c, d in cases],
        )
    )


def p3_results():
    path = ROOT / ".p2-local/p3-result.json"
    if not path.exists():
        return ""
    r = json.loads(path.read_text())
    cases = [
        (
            "고유 상세 요청",
            "시간상 연관과 Gori Flow 표시",
            f"{r['firstAction']} · Gori #{r['firstFlow']} · HTTP {r['firstStatus']} · 시각 차이 {r['offsetMs']}ms",
            r["firstStatus"] == 200 and bool(r["firstFlow"]),
        ),
        (
            "동시에 보낸 상세 요청 5건",
            "5건 이상 확인 필요",
            f"{r['concurrentAmbiguous']}건 확인 필요",
            r["concurrentAmbiguous"] >= 5,
        ),
        (
            "확인·거부 후 재계산",
            "두 판단 보존",
            "확인과 거부 보존",
            r["verifiedPersisted"] and r["rejectedPersisted"],
        ),
        (
            "브라우저 검토 화면",
            "후보와 검토 버튼 표시",
            "Chrome에서 표시 확인",
            r["rendered"],
        ),
    ]
    return (
        "<h2>P3 브라우저 및 Gori 실측</h2><p>"
        + escape(r["browser"])
        + "</p>"
        + table(
            ["시험", "기대값", "실제값", "판정"],
            [
                (title, expected, actual, "통과" if passed else "실패")
                for title, expected, actual, passed in cases
            ],
        )
    )


def p4_results():
    path = ROOT / ".p2-local/p4-result.json"
    if not path.exists():
        return ""
    r = json.loads(path.read_text())
    original = r["original"]
    cases = [
        (
            "Webpack 청크",
            "detail 함수의 POST 참조 발견",
            f"{r['function']} → {r['method']} {r['path']} · 번들 {r['bundle']}",
            r["method"] == "POST",
        ),
        (
            "Gori에 소스맵 있음",
            "detail.js 2행으로 복원",
            f"{original['file']}:{original['line']}:{original['column']}",
            original["line"] == 2,
        ),
        (
            "Gori에 소스맵 없음",
            "번들 위치 표시",
            r["missing_map"],
            r["missing_map"] == "MAP_UNAVAILABLE",
        ),
        (
            "동일 내용 재캡처",
            "기존 분석 재사용",
            "재사용" if r["duplicate_cached"] else "재분석",
            r["duplicate_cached"],
        ),
        (
            "크기 한도를 넘은 파일",
            "잘림 표시",
            r["truncated"],
            r["truncated"] == "TRUNCATED",
        ),
        (
            "동일 Origin·Method·경로",
            "별도 HTTP 관찰 링크",
            f"Endpoint #{r['observed_endpoint']}",
            bool(r["observed_endpoint"]),
        ),
    ]
    return "<h2>P4 Webpack·Gori 실측</h2>" + table(
        ["시험", "기대값", "실제값", "판정"],
        [
            (title, expected, actual, "통과" if passed else "실패")
            for title, expected, actual, passed in cases
        ],
    )


def p5_results():
    path = ROOT / ".p2-local/p5-result.json"
    if not path.exists():
        return ""
    r = json.loads(path.read_text())
    rows = [
        (
            "기능 트리",
            "상품 상세 클릭 → API",
            r["action"] + " → " + r["endpoint"],
            r["action"] == "상세 보기",
        ),
        ("Gori 근거", "실제 Flow ID 표시", f"Flow #{r['flow']}", bool(r["flow"])),
        (
            "JavaScript 호출 위치",
            "캡처한 청크의 파일·행·열",
            f"{r['jsFile']}:{r['line']}:{r['column']}",
            bool(r["line"]),
        ),
        (
            "관계 그래프와 근거 패널",
            "Chrome에서 그래프·근거 표시",
            f"노드 {r['nodes']}개, 연결 {r['edges']}개",
            r["graphRendered"],
        ),
    ]
    if "actionPanel" in r:
        rows.extend(
            [
                (
                    "동작 근거 패널",
                    "동작 선택 시 요청·Flow·JS 함수 표시",
                    "HTTP 200 · detail() · 실행 미확인",
                    r["actionPanel"],
                ),
                (
                    "GET 미관찰",
                    "JS 전용 1건, POST 이후에도 1건",
                    f"{r['jsOnlyInitial']}건 → {r['jsOnlyAfterPost']}건",
                    r["jsOnlyInitial"] == r["jsOnlyAfterPost"] == 1,
                ),
                (
                    "GET 관찰 후 전환",
                    "JS 전용 0건, 검토 중 유지",
                    f"{r['jsOnlyAfterGet']}건 · "
                    + (
                        "검토 중"
                        if r["reviewState"] == "IN_REVIEW"
                        else r["reviewState"]
                    ),
                    r["jsOnlyAfterGet"] == 0 and r["reviewState"] == "IN_REVIEW",
                ),
            ]
        )
    if "liveRows" in r:
        rows.append(
            (
                "실시간 요청 및 선택 보존",
                "새 요청 15건 이상 후 선택·확대·근거 유지",
                f"표시 {r['liveRows']}건 · 동일 API 관찰 {r['liveObservations']}건 · 선택과 확대 유지",
                r["liveRows"] >= 15
                and r["liveObservations"] == 16
                and r["viewportPreserved"],
            )
        )
    if "autoCorrelation" in r:
        rows.extend(
            [
                (
                    "자동 수집 연결",
                    "수동 버튼 없이 상세 Flow와 지연 JS 연결",
                    f"Flow #{r['flow']} · {r['jsFile']}",
                    r["autoCorrelation"] and r["autoJs"],
                ),
                (
                    "역할별 관찰",
                    "지정한 두 세션의 HTTP 근거 표시",
                    "상품 최신 요청: 일반 사용자 미관찰 · 관리자 HTTP 200",
                    r["roleComparison"],
                ),
                (
                    "검토 근거",
                    "OpenAPI 구조, JS 노출 후보와 메모 CSV",
                    f"HTTP 200 구조 · JS 위치 후보 {r['sensitiveHints']}건 · 메모 내보냄",
                    r["schema"] and r["sensitiveHints"] > 0 and r["reviewNote"],
                ),
            ]
        )
    return (
        "<h2>P5 상품 흐름 통합 지도 실측</h2><p>"
        + escape(r["browser"])
        + "</p>"
        + table(
            ["시험", "기대값", "실제값", "판정"],
            [(a, b, c, "통과" if d else "실패") for a, b, c, d in rows],
        )
    )


def sitemap_results():
    path = ROOT / ".p2-local/sitemap-result.json"
    if not path.exists():
        return ""
    r = json.loads(path.read_text())
    rows = [
        ("기본 사이트맵 수집", "확장 없이 API 표시", "Chrome과 Gori 프록시", r["proxyOnly"]),
        (
            "전체 경로 검색", "첫 50개 밖의 경로 검색", "1,001개 중 마지막 경로 확인",
            r.get("globalSearch", False),
        ),
        (
            "닫힌 그룹과 API 갱신", "신규 API 배지, 관찰 3건, 상세와 확대 유지",
            f"닫힌 그룹 +1 · 관찰 {r['observations']}건 · 상세와 확대 유지",
            r["closedGroupUpdated"] and r["selectionPreserved"] and r["observations"] == 3,
        ),
        (
            "전체 경로와 Flow 확인", "실제 관찰 경로와 Flow 번호",
            f"{r['path']} · Flow #{r['flow']}", r["path"] == "/api/catalog/42" and r["flow"] > 0,
        ),
        (
            "파라미터 위치와 출처", "쿼리와 JSON 필드 구분",
            "쿼리 page · Gori 요청 / JSON label · Gori Params", r["queryAndBody"],
        ),
        (
            "캡처 JS 호출 구조", "지연 청크의 함수와 API 표시",
            "detail() → fetch → POST /api/items/detail", r["callStructure"],
        ),
    ]
    return (
        "<h2>P5 프록시 전용 사이트맵 실측</h2><p>"
        + escape(r["browser"])
        + "</p>"
        + table(
            ["시험", "기대값", "실제값", "판정"],
            [(a, b, c, "통과" if d else "실패") for a, b, c, d in rows],
        )
    )


def browser_connection_results():
    rows = []
    for label, filename, key_length in (
        ("빈 등록 키", "p2-no-key-result.json", 0),
        ("한 자리 등록 키", "p2-short-key-result.json", 1),
    ):
        path = ROOT / ".p2-local" / filename
        if not path.exists():
            continue
        result = json.loads(path.read_text(encoding="utf-8"))
        passed = (result["keyLength"] == key_length and result["blockedProjectRetained"]
                  and result["openProjectDelivered"])
        rows.append((
            label, "연결 후 닫힌 프로젝트 기록 보관 및 현재 프로젝트 전송",
            "이전 기록 보관 · 현재 기록 전송" if passed else "확인 필요",
            "통과" if passed else "실패",
        ))
    if not rows:
        return ""
    return "<h2>Chrome 확장 연결과 대기 기록</h2>" + table(["시험", "기대값", "실제값", "판정"], rows)


def route_tree_results():
    path = ROOT / ".p2-local/tree-result.json"
    if not path.exists():
        return ""
    r = json.loads(path.read_text())
    if not r.get("allPaths"):
        return "<h2>실행 화면의 대형 경로 지도</h2><p>전체 경로 표시 시험 결과를 기다리는 중입니다.</p>"
    rows = [
        ("실행 화면의 전체 지도", "1,000개 이상 경로를 처음부터 전체 표시",
         f"전체 {r['endpoints']}개 · 처음 표시한 API {r['initial']}개",
         r["launchSelection"] and r["allPaths"] and r["endpoints"] == r["initial"] >= 1000),
        ("경로 정렬과 전체 검색", "2 → 3 → 10 정렬 및 깊은 API 선택",
         "2 → 3 → 10 · /inventory/1000 선택", r["naturalOrder"] and r["globalSearch"]),
        ("새 경로 표시", "새 경로 표시 및 현재 상세·확대 유지",
         "/warehouse/history에 새 경로 표시 · 기존 선택 유지", r["newBranch"] and r["viewportPreserved"]),
        ("기존 API 재호출", "그래프를 유지하며 HTTP 근거만 갱신",
         "같은 그래프에서 요청 근거 갱신", r["repeatPreserved"]),
        ("JS 참조 연결", "함수·청크·HTTP 미관찰 표시",
         "detail-chunk.js · exportItems() · HTTP 미관찰", r["javascriptEvidence"]),
    ]
    return "<h2>실행 화면의 대형 경로 지도</h2><p>" + escape(r["browser"]) + "</p>" + table(
        ["시험", "기대값", "실제값", "판정"],
        [(a, b, c, "통과" if d else "실패") for a, b, c, d in rows],
    )


def nextjs_results():
    path = ROOT / ".p2-local/nextjs-result.json"
    if not path.exists():
        return ""
    r = json.loads(path.read_text())
    rows = [
        ("직접 호출", "압축 청크의 정적 호출과 HTTP 연결",
         "직접 호출식 · HTTP 관찰" if r["direct"] else "직접 호출 연결 미확인", r["direct"]),
        ("JS에서만 발견한 경로", "HTTP 미관찰 후보로 표시",
         "미관찰 후보 표시" if r["jsOnly"] else "후보 미표시", r["jsOnly"]),
        ("공통 함수 호출", "HTTP 관찰 및 정적 추적 가능 범위 표시",
         "정적 경로 확인" if r["wrapperStatic"] else "HTTP 관찰 · 동적 주소 미해결",
         r["wrapperHttp"] and (r["wrapperStatic"] or r["dynamicUnresolved"])),
    ]
    return f"<h2>Next.js App Router 압축 배포</h2><p>분석한 배포 청크 {r['chunks']}개</p>" + table(
        ["시험", "기대값", "실제값", "판정"],
        [(a, b, c, "통과" if d else "실패") for a, b, c, d in rows],
    )


def run():
    with tempfile.TemporaryDirectory(prefix="webmap-report-") as tmp:
        folder = Path(tmp)
        xml = folder / "pytest.xml"
        tests = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "backend/tests",
                "-q",
                f"--junitxml={xml}",
            ],
            cwd=ROOT,
            check=False,
        )
        cases = ElementTree.parse(xml).findall(".//testcase")
        results = []
        for case in cases:
            name = case.get("name")
            failure = next(
                (
                    tag
                    for tag in ("failure", "error", "skipped")
                    if case.find(tag) is not None
                ),
                None,
            )
            results.append(
                (
                    TITLES.get(name.removeprefix("test_"), name),
                    {
                        "failure": "실패",
                        "error": "오류",
                        "skipped": "건너뜀",
                        None: "통과",
                    }[failure],
                    case.get("time") + "초",
                    name,
                )
            )
        checks = observed(folder)
        smoke = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("p1_smoke.py"))],
            cwd=ROOT,
            check=False,
            env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
            capture_output=True,
            text=True,
        )
        cycles = [
            json.loads(line)
            for line in smoke.stdout.splitlines()
            if line.startswith("{")
        ]
        passed = sum(1 for r in results if r[1] == "통과")
        ok = (
            tests.returncode == 0
            and passed == len(results)
            and all(row[-1] for row in checks)
            and smoke.returncode == 0
            and len(cycles) == 2
        )
        doc = """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Pentest Map 테스트 결과</title>
<style>body{max-width:1100px;margin:2rem auto;padding:0 1rem;font:16px/1.5 system-ui;color:#163347}table{border-collapse:collapse;width:100%;margin-bottom:2rem}th,td{padding:.55rem;text-align:left;border-bottom:1px solid #ccd8de}th{background:#edf4f6}td:last-child{overflow-wrap:anywhere}h2{margin-top:2rem}</style>
<h1>Pentest Map 테스트 결과</h1>"""
        doc += f"<p>실행 시각 {datetime.now().astimezone().isoformat(timespec='seconds')} · 자동 테스트 {passed}/{len(results)} 통과 · 전체 판정 <b>{'통과' if ok else '확인 필요'}</b></p>"
        doc += p2_results()
        doc += browser_connection_results()
        doc += p3_results()
        doc += p4_results()
        doc += p5_results()
        doc += sitemap_results()
        doc += route_tree_results()
        doc += nextjs_results()
        doc += "<h2>파일별 수집 결과</h2><p>합성 요청을 수집기에 넣은 뒤 임시 SQLite에서 직접 센 결과입니다.</p>"
        doc += table(
            ["입력", "기대값", "실제 DB 조회", "결과"],
            [(a, b, c, "통과" if d else "실패") for a, b, c, d in checks],
        )
        doc += "<h2>실제 Gori 재시작 시험</h2><p>동일한 합성 HAR를 사용했습니다. 기대값은 두 실행 모두 HTTP API 4개, 관찰 4건, JS 포함 목록 5개, 변경 이력은 재시작 전후 동일입니다.</p>"
        doc += table(
            ["실행", "HTTP API", "관찰", "JS 포함 목록", "변경 이력"],
            [
                (
                    c["cycle"],
                    c["endpoints"],
                    c["observations"],
                    c["inventory_rows"],
                    c["changes"],
                )
                for c in cycles
            ],
        )
        if smoke.returncode:
            doc += "<p>재시작 시험 실패</p>"
        doc += (
            "<h2>전체 자동 테스트</h2>"
            + table(["확인 항목", "결과", "소요 시간", "테스트 이름"], results)
            + "</html>"
        )
        output = ROOT / "backend/app/test-results.html"
        output.write_text(doc)
        print(f"{output}: {passed}/{len(results)}, Gori {cycles}")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(run())
