# WebMap 아키텍처

코드를 처음 읽는 사람을 위한 구조·흐름·책임 분리 참고 문서입니다. 사용 방법은 [README.md](../README.md), 작업 지침은 [AGENTS.md](../AGENTS.md)를 참고합니다.

## 개요

WebMap은 Chrome으로 캡처한 HTTP 요청·응답과 JavaScript를 프로젝트별로 로컬 저장하고, API 경로 지도·JS 근거·민감정보를 탐색·점검하는 로컬 도구입니다. 실제 점검 대상에 공격 요청을 자동 전송하지 않는 수동 점검용 근거 수집 도구입니다.

기술 스택:

- Python 3.12 이상, FastAPI, SQLite, pytest
- Node.js(Babel 파서, cytoscape 그래프)
- Chrome 확장(Manifest V3)

## 디렉토리 구조

```
WebMap/
├── start.py                     # 진입점. Python 3.12 확인 후 launcher.main() 호출
├── requirements.txt             # Python 의존성(fastapi, uvicorn, presidio, phonenumbers)
├── config.example.toml          # 서버 설정 예시
├── backend/
│   ├── app/                     # FastAPI 서버 + 분석 로직
│   ├── tests/                   # pytest 단위·통합 테스트
│   │   └── manual/              # Chrome 실제 검증 스크립트
│   ├── node_modules/            # @babel/parser, @babel/traverse, cytoscape 등
│   ├── package.json
│   └── pyproject.toml           # 패키지 메타 + pytest 설정
├── chrome-capture-extension/    # Chrome MV3 확장
│   ├── manifest.json
│   ├── worker.js                # 캡처 서비스 워커
│   └── popup.html / popup.js    # 확장 팝업 UI
└── projects/                    # 프로젝트별 SQLite 저장소
```

## 모듈별 책임

### 백엔드(`backend/app/`)

| 모듈 | 역할 |
|---|---|
| `launcher.py` | venv 준비, 설정 생성, 서버 프로세스 실행·재사용, 브라우저 열기 |
| `__main__.py` | `uvicorn.run`으로 앱 실행 |
| `main.py` | `create_app()`: 접근 제어 의존성, Host 헤더 검증, 쓰기 요청 검증 |
| `chrome_capture.py` | 핵심 API 라우터. 캡처 세션 메모리 보관, 수신·분석 스케줄링, 저장소 연동 |
| `chrome_analysis.py` | 경로·문자열·호출 근거 추출, 경로 템플릿 매칭, 소스맵 처리 |
| `chrome_store.py` | SQLite 스키마 + 저장·조회. 라우트·리뷰·스크립트·프라이버시 결과 |
| `chrome_projects.py` | 프로젝트별 디렉토리·마이그레이션·생성/삭제 |
| `js_parser.py` | Node `js-analysis.cjs`(Babel) 서브프로세스 호출 래퍼 |
| `http_privacy.py` | Presidio 기반 개인정보·민감정보 탐지 및 원문 오프셋 역매핑 |
| `betterleaks.py` | Betterleaks(비밀값 스캐너) 설치·실행·결과 위치 매핑 |
| `sensitive_hints.py` | JS 내 하드코딩 인증정보·개인키 헤더 정규식 탐지 |
| `resources.py` | 정적 자산 경로 판별(API 인벤토리 제외) |
| `settings.py` / `launcher_config.py` | 설정 경로·포트·등록 키·origin 정규화 |

### 프론트엔드

`chrome-map.html` / `chrome-map.js` / `chrome-map.css`가 단일 페이지 UI를 구성합니다. JS는 약 2,400줄로 트리·JS 트리·JS 문자열·그래프·민감정보 탭을 렌더링합니다. 그래프는 cytoscape를 사용합니다.

### Chrome 확장

- `worker.js`: Chrome Debugger API로 HTTP 요청·응답 원문을 수집해 백엔드로 전송.
- `popup.js` / `popup.html`: 로컬 서버 연결, 프로젝트 선택, 캡처 시작·일시 중지·재개·종료 UI.

## 핵심 데이터 흐름

1. **캡처**: 확장이 `POST /api/v1/chrome/capture/{sid}/record`로 요청·응답 원문을 전송. 같은 출처 범위만 허용.
2. **세션 저장**: `Capture` dataclass가 메모리에 보관하고, `ChromeStore.observe()`가 즉시 SQLite에 라우트·기록·스크립트 원문을 저장.
3. **분석**: `Capture.snapshot()`이 백그라운드에서 JS를 Babel로 파싱해 경로·문자열·호출식·민감 후보를 추출하고, `archive()`로 영구 저장.
4. **탐색**: `/chrome-map` SPA가 저장·세션 데이터를 API로 조회해 화면에 표시.

주요 API 접두사:

- `CAPTURE_PREFIX = /api/v1/chrome/capture/` — 확장 전용 캡처
- `VIEW_PREFIX = /api/v1/chrome/sessions` — 라이브 세션 조회
- `SAVED_PREFIX = /api/v1/chrome/sites` — 저장된 사이트 조회
- `PROJECTS = /api/v1/chrome/projects`
- `SETTINGS = /api/v1/chrome/settings`

## 저장 구조(SQLite)

- 프로젝트별 `projects/<이름>/chrome-map.sqlite3`, 상태 DB `.chrome-projects.sqlite3`.
- 경로는 동적 세그먼트를 `{id}`·`{dynamic}`으로 정규화(`archived_path`)하고 SHA-256으로 ID 생성.

주요 테이블:

| 테이블 | 용도 |
|---|---|
| `chrome_projects` | 프로젝트 목록 |
| `chrome_sites` | 프로젝트별 캡처 대상 origin |
| `chrome_routes` | 정규화된 경로·메서드 |
| `chrome_records` | HTTP 요청·응답 원문 기록 |
| `chrome_scripts` / `chrome_script_bodies` | JS 스크립트 메타데이터·본문 |
| `chrome_reviews` | 경로별 검토 상태·메모 |
| `chrome_locations` | JS 근거 소스 위치 |
| `chrome_runtime_links` | 요청의 런타임 실행 위치 |
| `chrome_privacy_scans` / `chrome_secret_scans` / `chrome_privacy_cache` | 민감정보 분석 결과·캐시 |

## 보안 모델

- 쓰기 요청은 `x-webmap-action` 헤더(origin 검증) 확인.
- 캡처는 Chrome 확장 출처(`chrome-extension://[a-p]{32}`)와 등록 키(`browser_token`, HMAC 비교) 검증.
- Host 헤더 검증, 루프백/비-LAN 접근 제한, 등록 키 변경 시 진행 중 캡처 차단.
- 상한: 세션 300건, 32 MiB, 요청 본문 128 KiB, 응답 512 KiB.

## 민감정보 분석

- **Presidio**(`http_privacy.py`): 이메일·한국 전화번호·카드·주민/외국인등록번호·운전면허·여권·사업자등록번호·IP/MAC·URL·UUID·날짜·IBAN·암호화폐·의료면허. 네트워크 호출 없이 오프라인 검증.
- **Betterleaks**(`betterleaks.py`): 공식 릴리스(체크섬 검증) 설치, API 키·토큰 등 비밀값 후보 탐지.
- 결과는 원문의 정확한 오프셋·줄·컬럼으로 역매핑하고 프로젝트 DB에 캐시해 재사용.

## 테스트

- `backend/tests/test_chrome_map.py`: 캡처·저장·경로 템플릿·리뷰·마이그레이션 등.
- `backend/tests/test_http_privacy.py`: Presidio·Betterleaks·오프셋 매핑.
- `backend/tests/manual/`: Chrome 실제 검증(`chrome_map_site.py` + `chrome_map_browser.cjs`).

실행:

```sh
python -m pytest backend
```
