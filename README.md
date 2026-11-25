# Pentest Map 2.0

WSL에서 이미 캡처한 Gori 프로젝트를 로컬 API 인벤토리로 조회한다. 프로젝트마다 SQLite 파일이 하나씩 생긴다. Python 3.12 이상과 PATH에 등록된 Gori CLI가 필요하다. 정식 Gori 0.9.4와 `--since`를 지원하는 GitHub main 빌드에서 검증했다.

## WSL에서 실행

저장소 루트에서 아래와 같이 설치한다. 설정과 운영 DB는 WSL 사용자 전용 디렉터리에 둔다.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install './backend[test]'
install -d -m 700 ~/.local/share/webmap
cp -n config.example.toml ~/.local/share/webmap/config.toml
export WEBMAP_CONFIG=~/.local/share/webmap/config.toml
```

설정의 `gori_db`에 이미 사용 중인 Gori 프로젝트 DB의 실제 경로를 넣는다. `origins`에는 승인된 스킴·호스트·포트, `safe_names`에는 공개 가능한 고정 경로 조각과 파라미터 이름을 지정한다. 목록에 없는 경로 조각은 프로젝트별 키로 가명 처리하여 서로 다른 경로를 구분한다. 미등록 파라미터 이름은 버린다. Header·Cookie·Query 값, 본문, CLI 오류 원문은 저장하지 않는다. CLI 조회에는 Gori의 scope도 설정한다. JS 인덱스 갱신까지 원하는 경우에만 scan_js를 켠다.

```sh
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8765 --no-proxy-headers --no-access-log
```

브라우저에서 http://127.0.0.1:8765 를 열면 로그인 없이 접속한다. 기본 60초 간격으로 History를 조회하고 기본 300초마다 전체 History와 참조 자료를 재조정한다. 수동 동기화는 즉시 재조정한다. 열린 탭은 5초마다 목록을 갱신한다. 행을 선택하면 허용한 파라미터와 최근 근거를 확인할 수 있다. JS 전용 경로는 UNKNOWN으로 표시한다. React·그래프는 후속 단계로 두고 P1 화면은 FastAPI에서 직접 제공한다.

## Windows PowerShell에서 실행

Windows용 Python 3.12 이상과 `gori.exe`가 필요하다. 같은 PowerShell에서 `py -3 --version`과 `Get-Command gori`로 확인한다. 저장소 루트에서 `requirements.txt`의 실행 패키지를 설치하고, 로컬 설정을 처음 한 번 만든다.

```powershell
py -3 -m pip install -r .\requirements.txt

$configDir = Join-Path $env:LOCALAPPDATA 'PentestMap'
New-Item -ItemType Directory -Force -Path $configDir | Out-Null
$configFile = Join-Path $configDir 'config.toml'
if (-not (Test-Path $configFile)) {
    Copy-Item .\config.windows.example.toml $configFile
}
notepad.exe $configFile
```

`gori_db`에 Windows Gori가 실제로 사용하는 프로젝트 DB의 전체 경로를, `origins`에 탐색할 사이트의 Origin을 적고 저장한다. 대시보드 포트를 바꾸려면 같은 파일 맨 위의 `[server]`에서 `port = 8877`을 수정한다. 기존 설정 파일에 `[server]`가 없으면 맨 위에 추가할 수 있다. 앱 DB는 `%LOCALAPPDATA%\PentestMap\projects` 아래에 생긴다. 설정 파일은 UTF-8로 저장한다.

```powershell
py -3 -m backend.app
```

같은 PC에서 [API 인벤토리](http://127.0.0.1:8877/) 또는 [시스템 지도](http://127.0.0.1:8877/map)를 연다. Gori 프록시 포트는 Gori에서 관리한다. JS 분석·관계 그래프를 쓰려면 Windows에 Node.js를 설치하고 저장소 루트에서 `npm.cmd --prefix backend ci`를 실행한다. Chrome 확장을 연결할 때는 아래 P2 안내에 따라 로컬 설정에 등록 키를 넣는다.

## 동기화와 복구

대시보드의 URL 경로는 프로젝트 범위와 출처에 맞는 Gori History의 최근 `max_rows`건과 Gori JS 참조에서 읽은 원문을 기본으로 표시한다. 원본을 찾을 수 없는 경로와 Gori에 연결되지 않은 브라우저 이벤트는 저장된 값으로 표시한다. CSV는 저장된 경로로 내보낸다. 기존 설정에 `show_raw_paths = false`를 지정한 프로젝트는 그 값을 따른다.

- Gori 도움말에 `--since`와 `--before-id`가 있으면 기준 Flow를 확인하고 `--since`로 신규 기록만 1,000건씩 가져온다. 구버전은 마지막 성공 Flow를 찾을 때까지 조회 한도를 늘린다. 전체 재조정과 미완료 Flow 재검사는 원본 전체를 읽으므로 `max_rows`는 원본 건수보다 크게 설정한다. 완전성을 확인할 수 없으면 상태 화면에 오류가 남고 체크포인트를 유지한다.
- 같은 프로젝트의 수동·자동 수집은 직렬로 처리한다. 관찰·변경 이력·커서를 함께 커밋한다. 실패 시 다음 실행이 이전 커서에서 시작한다. 삭제 확인은 완전 조회에서만 수행한다.
- 원본 파일 교체나 Flow ID 리셋이 의심되면 동기화를 멈춘다. 관리자가 같은 프로젝트의 새 세대임을 확인한 뒤 generation을 올리고 재시작한다. 범위·허용 이름·원본 경로를 바꾸면 새 프로젝트 ID를 사용한다. 이전 프로젝트 자료는 그대로 유지된다.
- 기본 수집 출처는 proxy다. 합성 HAR 재현에만 import를 추가한다. Sitemap/OpenAPI 건수는 Gori scope에 대한 참고 지표이며, 각 경로의 실제 호출 근거는 History다. 참조 재조정 실패도 상태 화면에서 확인한다.

## 검증

```sh
.venv/bin/python -m pytest backend/tests -q
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p1_smoke.py
```

첫 명령은 Gori 대신 fixture를 사용한다. 두 번째 명령은 임시 프로젝트를 만들고 설치된 Gori를 통해 합성 HAR를 읽어 예약 동기화·목록·재시작을 확인한다. 웹 대상에는 접속하지 않는다.

완료된 JS 응답은 최대 64 KiB로 제한해서 조회한다. 전체 텍스트를 확인한 경우만 해시를 보관하고, 본문을 읽을 수 없거나 잘린 경우에는 버전 미상으로 남긴다. 상세 화면의 members에는 관찰 경로와 숫자·UUID·긴 16진수에서 도출한 경로 후보가 표시된다. 후보만으로 병합하지 않는다. 같은 경로로 묶을 때는 설정의 route_groups에서 각 정제 경로를 동일한 슬래시 시작 경로(예: /api/items/{id})에 매핑하고 앱을 재시작한다. 목록과 상세는 동일 Origin·Method 안에서 병합되며 근거는 개별 경로에 남는다. 설정을 제거하고 재시작하면 다시 분리되고 변경 버전은 DB에 남는다. 슬래시로 시작하지 않는 기존 레이블은 표시용으로 유지한다.

실제 브라우저 자동 갱신과 기본 주기의 반영 지연은 각각 아래 스크립트로 재현한다. 임시 Gori 프로젝트만 사용한다. 브라우저 시험에는 WSL Chrome과 Node가 필요하다.

```sh
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p1_browser.py
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p1_latency.py
```

P1 수집기는 URL 경로의 마지막 확장자를 확인해 CSS, 이미지, 웹폰트, 오디오·동영상, 소스맵(.map)을 신규 저장 대상에서 제외한다. 쿼리 문자열과 응답 형식만으로는 제외하지 않으므로 이미지 등을 반환하는 확장자 없는 API도 수집한다. JS 파일은 API 참조 분석을 위해 유지한다. 필터 적용 전에 저장한 근거와 Gori의 원본 History는 보존한다.

## P2 브라우저 타임라인

대시보드의 [탐색 타임라인](http://127.0.0.1:8765/browser)은 프로젝트별 페이지·클릭·요청·응답·화면 변화·JS 로드를 시간순으로 보여준다. 응답이 도착하지 않은 요청은 ‘응답 미관찰’로 표시한다. 버튼이나 모달의 이름을 보이게 하려면 프로젝트 설정에 표시 가능한 이름만 추가한다.

```toml
browser_labels = ["상품 조회", "목록 열기", "상세 보기", "상품 상세"]
```

로컬 `config.toml`의 기존 `[server]`에 `browser_token = "생성한 등록 키"`를 넣고 서버를 재시작한다. 등록 키는 `python -c "import secrets; print(secrets.token_urlsafe(32))"`로 한 번 생성한다. `WEBMAP_BROWSER_TOKEN` 환경변수를 이미 지정했다면 그 값이 우선한다. Chrome의 확장 관리 화면에서 개발자 모드를 켜고 `browser-extension/` 디렉터리를 압축 해제된 확장으로 로드한다. 대상 탭을 열고 확장에서 등록 키와 루프백 서버 주소를 입력해 연결한 뒤 프로젝트·Origin을 선택하고 **탐색 시작**을 누른다. 탐색은 선택한 한 탭과 허용 Origin을 대상으로 한다. 전송 실패 시 대기열을 보존하고 재시도하며, 대기열이 가득 차면 탐색을 일시정지한다.

기존 Gori 프로젝트와 분리된 상품 시험 서버는 아래 명령으로 실행한다. 기본 주소는 [상품 사이트](http://127.0.0.1:8766/shop), [타임라인](http://127.0.0.1:8766/browser), [테스트 결과](http://127.0.0.1:8766/test-results)다. 시험 전용 등록 키는 `.p2-local/pairing-key`에서 확인해 주소를 `http://127.0.0.1:8766`으로 등록한다.

```sh
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p2_site.py
```

브라우저 수용 시험을 반복하려면 서버에 `--audit`를 붙이고 WSL Chrome for Testing을 임시 프로필, `--load-extension=<browser-extension 절대 경로>`, `--remote-debugging-port=9230`으로 시작한다. 개발자 도구 포트는 루프백에서만 사용한다. `WEBMAP_TEST_EXTENSION_ID`에 확장 ID를 전달하여 `node backend/tests/manual/p2_chrome.cjs`를 실행한다. 보고서는 시험 직후 `python backend/tests/manual/p1_report.py`로 갱신한다.

## P3 요청 연결 검토

[요청 연결 검토](http://127.0.0.1:8765/correlations)에서 프로젝트와 세션을 선택하고 **연결 갱신**을 누른다. 브라우저 요청과 Gori proxy Flow를 Method·정확한 Origin·정제 경로·허용 쿼리 키 이름·시간으로 비교한다. 시각 편차가 확인된 프로젝트는 `correlation_window_ms`(기본 2,000)와 `correlation_offset_ms`(기본 0, 브라우저 시각에 더하는 값)를 조정한다. 비교에 필요한 Flow별 자료는 다음 P1 수집이나 전체 재조정에서 생성되므로 기존 프로젝트는 먼저 **지금 동기화**를 실행한다.

자동 연결은 후보가 유일하고 다른 브라우저 요청이 그 후보를 공유하지 않을 때만 허용한다. 값이 가려진 경로는 수동 검토가 필요하다. 시간상 연관에는 별도 표시가 붙는다. 사용자 확인·거부는 재계산 후에도 유지되며, 확인한 원본을 더 이상 찾을 수 없으면 이전 판단을 표시한다.

실제 Gori와 확장을 사용하는 재현 시험은 WSL의 Chrome for Testing 경로를 지정해 실행한다. `--serve`를 추가하면 결과를 [검토 화면](http://127.0.0.1:8768/correlations)에서 계속 볼 수 있다. 이 시험은 기존 프로젝트와 분리된 임시 Gori DB와 지도 DB를 사용한다.

```sh
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p3_site.py --chrome /path/to/chrome --serve
.venv/bin/python backend/tests/manual/p1_report.py
```

## P4 JavaScript 분석

[JavaScript 분석](http://127.0.0.1:8765/javascript)에서 프로젝트와 수집된 JS 파일을 고른 뒤 **분석**을 누른다. Gori에 저장된 본문을 로컬 Node AST 분석기가 읽는다. Node.js와 Babel 파서·순회 도구, 소스맵 해석 모듈이 필요하다. 배포판에 모듈이 없으면 저장소 루트에서 `npm --prefix backend install`로 설치한다.

JS 응답은 최대 512 KiB, 이미 Gori에 기록된 소스맵은 최대 1 MiB까지 읽는다. 동일 버전은 분석기와 소스맵 상태까지 같은 경우 기존 결과를 다시 사용한다. 원본 본문과 쿼리 값은 지도 DB에 쓰지 않는다. 옛 파일은 P1에서 동기화해야 목록에 등장한다.

결과에는 함수와 호출식의 번들 위치, 확보한 소스맵의 원본 위치, 정적 참조와 동적 미확인 여부가 표시된다. 호환하는 HTTP 관찰이 있는 경우에만 기존 Endpoint 번호를 함께 나타낸다. 함수 호출 관계는 같은 파일에서 AST가 식별할 수 있는 범위에 한정된다. JSX 이벤트와 모듈 로드는 발견 위치를 표시한다. 실행 시 조립되는 주소, 난독화된 코드의 런타임 호출, 모든 프레임워크 라우터의 해석은 미확인으로 남을 수 있다.

실제 Webpack으로 생성한 지연 청크와 합성 HTTP 관찰은 아래 명령으로 별도 Gori 시험 DB에 가져온다. `--serve`를 붙이면 [시험 화면](http://127.0.0.1:8769/javascript)에서 결과를 볼 수 있다.

```sh
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p4_site.py --serve
.venv/bin/python backend/tests/manual/p1_report.py
```

## P5 시스템 지도

브라우저 확장에서 탐색을 시작하면 열린 지도에 브라우저 이벤트와 Gori Flow의 자동 연결 결과가 반영된다. 최근 HTTP 요청을 누르면 연결된 탐색 세션·동작을 오른쪽에서 확인할 수 있다. JS 분석은 이미 캡처된 파일을 대상으로 백그라운드에서 진행되며, 페이지의 **탐색·JS 분석 범위**에서 대기·완료·실패를 확인한다. **JavaScript 분석**에서 분석기를 설치한 뒤 실패한 파일을 다시 시도할 수 있다.

**역할별 관찰 비교**에서는 확장에서 역할을 명시한 같은 Origin의 두 세션을 골라 Method·경로·응답 상태를 비교한다. 요청이 없었던 세션은 미관찰로 표시한다. API 상세의 OpenAPI는 Gori 캡처에서 만든 구조 표본이며 허용한 필드 이름과 타입을 보여준다. JS 노출 후보는 파일 위치와 유형으로 표시한다. API 상세에서 검토 상태와 메모를 저장한 뒤 **검토 목록 내보내기**로 Flow·JS 위치와 메모를 CSV로 받을 수 있다.


지도를 열어 두면 **최근 요청**이 최신순으로 갱신된다. 목록에 표시되는 시간은 Gori에서 수집한 시각 기준이며, 새 관찰이 반영되는 속도는 프로젝트 설정의 `interval`에 따라 달라진다. 상단에서 최근 동기화, 마지막으로 읽은 Gori Flow, 수집·제외 건수를 확인할 수 있다. 최근 요청은 프로젝트 전체, 기능 그래프는 선택한 세션 기준이다. 열린 API 근거와 그래프 확대 위치는 자동 갱신 중에 유지된다.

저장소 루트에서 `npm --prefix backend ci`를 실행하고 대시보드의 **시스템 지도**(`/map`)를 연다. 프로젝트와 탐색 세션을 선택하면 기본 **기능 흐름**에서 기능 → 화면 → UI 동작 → API를 볼 수 있다. 각 API 상자에서 현재 세대의 HTTP 관찰 건수, 최근 Gori Flow, JS 위치와 파라미터를 확인한다. 요청 단위 연결이나 정적 파일 다운로드를 보려면 **상세 근거 그래프**로 전환한다. 클릭과 요청의 시간상 연관은 점선으로 표시한다.

세션을 선택하지 않으면 API 중심으로 탐색한다. 경로 검색과 표시 범위 필터, 페이지 이동, CSV 내보내기를 사용할 수 있다. 그래프는 요청 또는 API를 페이지당 최대 12개씩 표시하고 JS 분석 버전은 최근 40개 범위에서 연결한다. 프로젝트 설정은 지도에서 조회하고 기존 TOML에서 수정한다.

트리의 **동작 근거 보기**나 그래프의 동작을 누르면 관련 요청, Gori Flow·HTTP 상태, 캡처된 JS의 함수·호출 위치를 함께 확인한다. **JS 참조만**은 프로젝트의 현재 Gori 관찰과 대조하며, **전체 JS 참조**에서는 이미 관찰된 경로와 주석도 확인할 수 있다. 근거 패널에 세션별 요청 관찰과 프로젝트 HTTP 관찰이 표시되고, API 검토 상태를 저장할 수 있다. **탐색·JS 분석 범위**에서 캡처 현황과 분석 공백을 확인한다.

WSL에서 아래 명령을 실행하면 기존 프로젝트와 분리된 로컬 상품 사이트를 Chrome 확장과 Gori로 캡처하고 시험용 지도를 유지한다. 필요하면 `--chrome /path/to/chrome`을 추가한다. [시험 지도](http://127.0.0.1:8770/map)에서 프로젝트 `shop`과 저장된 세션을 선택하고 **상세 보기**를 펼친다. [테스트 결과](http://127.0.0.1:8770/test-results)는 아래 두 번째 명령으로 갱신한다.

```sh
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p3_site.py --p5 --serve
.venv/bin/python backend/tests/manual/p1_report.py
```
