# Pentest Map 2.0

WSL에서 이미 캡처한 Gori 프로젝트를 로컬 API 인벤토리로 조회한다. 프로젝트마다 SQLite 파일이 하나씩 생긴다. Python 3.12 이상과 PATH에 등록된 Gori CLI가 필요하다. 정식 Gori 0.9.4와 `--since`를 지원하는 GitHub main 빌드에서 검증했다.

## Python으로 시작

Windows와 WSL에서 Python 3.12 이상과 Gori를 준비하고 저장소 루트에서 실행한다.

```sh
python start.py
```

이번 실행의 로컬 주소와 포트를 지정할 수 있다. 저장된 포트를 쓰려면 `--port`를 생략한다.

```sh
python start.py --host 127.0.0.1 --port 47206
```

`--host`는 `127.0.0.1`, `localhost`, `::1`을 지원한다. Chrome 확장으로 수집할 때는 확장 서버 주소를 `http://127.0.0.1:<포트>`로 지정한다.

필요한 Python 패키지를 준비하고 로컬 **범위 선택** 화면을 연다. 기본 주소는 Windows `http://127.0.0.1:8877/start`, WSL `http://127.0.0.1:8765/start`다. 브라우저 자동 열기를 사용할 수 없는 환경에서는 실행 창에 나온 주소를 연다.

매번 **Gori 프로젝트**를 고르고 기록된 사이트를 체크한 뒤 **지도 열기**를 누른다. 지도에서는 사이트별 API 요약을 먼저 본다. 사이트를 누르거나 **대상 URL**을 적용하면 세부 API를 페이지 단위로 표시한다. 다음 페이지의 경로도 검색할 수 있고, URL을 초기화하면 선택한 사이트의 요약으로 돌아온다. 지도에서 **범위 변경**을 누르면 바로 다시 선택할 수 있다. 같은 프로젝트와 범위를 선택하면 이전 지도 DB와 체크포인트를 재사용한다.

시작 화면의 **설정**에서 Gori 실행 파일 경로, 포트, 새 요청 확인 간격, Chrome 확장 등록 키를 저장한다. 이 설정은 `config.toml` 옆의 로컬 `config.launcher.json`에 저장되며 다음 실행부터 적용된다. Gori 경로를 비우면 PATH에서 찾는다. 기본 카드 지도는 Node.js 설치 없이 사용할 수 있다.

## Chrome 캡처 및 JS 문자열 보기

저장소 루트에서 `npm --prefix backend ci`로 JS 분석기를 준비하고 `python start.py`로 로컬 서버를 실행한다. 시작 화면에서 **Chrome 지도 열기**를 선택한다. 이 캡처 모드는 Gori 프로젝트 선택과 프록시 설정 없이 사용할 수 있다.

1. Chrome의 `chrome://extensions`에서 개발자 모드를 켜고 **압축해제된 확장 프로그램을 로드합니다**를 눌러 `chrome-capture-extension/` 디렉터리를 선택한다.
2. Chrome 지도에서 **프로젝트 만들기**로 점검 단위를 만든다. 캡처할 웹 탭에서 **Pentest Map Chrome 캡처**를 열고 서버 주소와 등록 키를 입력해 **연결**을 누른다. 서버에서 등록 키를 비워 둔 경우 입력란도 비워 둔다. 연결 후 표시되는 목록에서 프로젝트를 고르고 **캡처 시작**을 누른다. 새 프로젝트는 **연결**을 다시 누르면 목록에 표시된다. 이미 로드한 청크를 수집하려면 페이지를 새로고침한 다음 탐색한다.
3. **지도 열기**에서 **경로 지도**, **JS 트리**, **JS 문자열**을 사용한다. 경로 지도는 기본으로 실제 HTTP 경로를 트리와 그래프로 보여준다. **JS 참조도 보기**를 켜면 JS 호출식과 문자열에서 발견한 경로도 같은 지도에 표시된다. **JS 트리**에서 파일을 누르면 해당 파일의 요청·응답, 코드에서 발견한 경로, 분석 상태가 나온다. **JS 문자열**에서 등장 위치를 누르면 해당 JS 요청의 응답으로 이동해 선택한 원문 구간을 강조한다. 요청·응답의 **복사**는 HTTP 원문 텍스트를 복사한다.
4. **일시 중지**를 누르면 전송 중인 기록을 정리하고 새 요청 수집을 멈춘다. 같은 프로젝트·출처에서 **캡처 재개**를 누르면 같은 세션을 계속한다. 탭을 닫거나 Chrome 연결이 끊겼을 때도 **캡처 시작**이 이어서 기록한다. **종료** 후 다시 시작하면 같은 프로젝트의 지도에 새 세션을 연결한다. 다른 출처로 이동하면 캡처가 종료된다. 정지 전에 관찰한 진행 중 요청은 `캡처 종료로 본문 미완료`로 남는다.
5. 경로 상세에서 **검토 상태**와 **메모**를 적고 **메모 저장**을 누른다. 다음 실행에서도 프로젝트를 열면 해당 사이트의 경로, HTTP 상태, JS 위치와 메모가 표시된다. 같은 프로젝트에 사이트가 여러 개 있으면 사이트를 선택할 수 있다.

경로 지도의 **그래프**는 화면 폭을 넓게 사용한다. 박스를 드래그하면 연결선이 따라가고, 빈 공간을 드래그하면 지도 전체가 이동한다. 옮긴 박스 위치는 브라우저에 프로젝트·사이트별로 기억한다. 경로 박스를 누르면 상세창이 열리며, 제목줄을 드래그해 옮기고 오른쪽 아래 손잡이를 드래그해 크기를 바꿀 수 있다. 상세창의 위치와 크기는 같은 브라우저에 기억한다. **전체 맞춤**으로 모든 노드를 한 화면에 맞추고 **배치 초기화**로 자동 배치를 복원한다. **전체화면**은 화면 상단의 버튼 또는 Esc로 닫을 수 있다.

프로젝트를 선택하고 **프로젝트 삭제**를 누르면 확인 후 해당 프로젝트의 지도, 메모와 세션을 삭제한다. 해당 프로젝트에서 캡처 중이면 먼저 종료한다. 보관 중인 캡처의 JS 원문은 **JS 트리**와 **JS 문자열**에 표시된다. 저장된 JS 위치는 **경로 지도**의 경로 상세에서 확인할 수 있다.

대시보드 주소는 실행 화면에 나온 `http://127.0.0.1:<포트>/chrome-map`이다. 원문은 서버의 세션 메모리에서 조회한다. 서버 재시작이나 마지막 기록 이후 한 시간이 지나면 원문 세션이 만료된다. 세션당 최대 300개 요청 또는 전송량 32 MiB, 요청 본문 128 KiB와 응답 본문 512 KiB를 처리한다. 확보한 JS는 순차 분석하며, 선택한 HTTP 기록의 Chrome 실행 위치에 해당하는 대기 파일을 우선 분석한다. 소스맵은 해당 세션에서 Chrome이 받은 경우에 사용한다.

사이트 지도와 검토 메모는 설정 파일 옆 `chrome-map.sqlite3`에서 프로젝트별로 관리한다. 기존 DB의 지도와 메모는 **기존 Chrome 지도** 프로젝트에서 이어서 본다. HTTP 경로와 상태는 요청을 접수할 때 저장하고, JS 위치는 순차 분석 결과가 나올 때 추가한다. 숫자 ID, UUID, 토큰으로 판별된 경로 세그먼트는 저장본에서 `{id}`로 묶인다. 헤더·쿠키·쿼리 값·본문·JS 원문은 세션에서 조회한다.

요청 상세의 **실제 전송 헤더**는 Chrome의 전송 이벤트에서 대응하는 요청 단계의 헤더를 확보한 경우에 표시한다. 확보하지 못했으면 **전송 헤더 미확보 · Chrome 관찰 헤더**로 표시한다. 캐시 재검증에서는 전송 상태와 브라우저가 애플리케이션에 제공한 상태를 함께 보여준다.

WSL의 격리된 Chrome과 로컬 Next.js 프로덕션 사이트로 수용 시험을 반복할 수 있다. `--next-deps`에는 Next.js, React, React DOM을 설치한 시험용 npm 프로젝트를 지정한다.

```sh
.venv/bin/python backend/tests/manual/chrome_map_site.py --next-deps /path/to/next-fixture --chrome /path/to/chrome
```

## WSL에서 수동 실행

저장소 루트에서 아래와 같이 설치한다. 설정과 운영 DB는 WSL 사용자 전용 디렉터리에 둔다.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install './backend[test]'
install -d -m 700 ~/.local/share/webmap
cp -n config.example.toml ~/.local/share/webmap/config.toml
export WEBMAP_CONFIG=~/.local/share/webmap/config.toml
```

설정의 `gori_db`에 이미 사용 중인 Gori 프로젝트 DB의 실제 경로를 넣는다. `origins`에는 승인된 스킴·호스트·포트를 지정한다. 기본 지도 화면은 Gori에서 확인 가능한 경로와 파라미터 이름을 표시한다. Header·Cookie·Query 값, 본문, CLI 오류 원문은 저장하지 않는다. CLI 조회에는 Gori의 scope도 설정한다. JS 인덱스 갱신까지 원하는 경우에만 scan_js를 켠다.

```sh
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8765 --no-proxy-headers --no-access-log
```

브라우저에서 http://127.0.0.1:8765 를 열면 로그인 없이 접속한다. 기본 60초 간격으로 History를 조회하고 기본 300초마다 전체 History와 참조 자료를 재조정한다. 수동 동기화는 즉시 재조정한다. 열린 탭은 5초마다 목록을 갱신한다. 행을 선택하면 허용한 파라미터와 최근 근거를 확인할 수 있다. JS 전용 경로는 UNKNOWN으로 표시한다. React·그래프는 후속 단계로 두고 P1 화면은 FastAPI에서 직접 제공한다.

## Windows PowerShell에서 수동 실행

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

같은 PC에서 [API 인벤토리](http://127.0.0.1:8877/) 또는 [시스템 지도](http://127.0.0.1:8877/map)를 연다. Gori 프록시 포트는 Gori에서 관리한다. JS 분석·상세 관계 그래프를 쓰려면 Windows에 Node.js를 설치하고 저장소 루트에서 `npm.cmd --prefix backend ci`를 실행한다. Chrome 확장은 아래 P2 안내에 따라 로컬 서버에 연결한다.

## 동기화와 복구

대시보드와 변경 이력의 URL 경로는 프로젝트 범위와 출처에 맞는 Gori History의 최근 `max_rows`건과 Gori JS 참조에서 읽은 원문을 기본으로 표시한다. 원본을 찾을 수 없는 경로는 **경로 미확인**으로 표시한다. CSV는 저장된 경로로 내보낸다. 기존 프로젝트의 경로와 관찰 기록을 연결하기 위해 과거 설정도 읽을 수 있다.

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

타임라인에서 Gori와 연결된 요청·응답·JS 로드는 같은 원본 경로를 표시한다. 연결 후보가 여러 Flow에 걸쳐 있어도 모두 같은 원본 경로가 확인되면 `Gori 경로 후보`로 표시한다. 경로를 찾지 못한 경우 `원본 경로 미확보`가 표시된다.

```toml
browser_labels = ["상품 조회", "목록 열기", "상세 보기", "상품 상세"]
```

등록 키는 선택 사항이다. 키가 설정되어 있으면 확장에도 같은 값을 입력하고, 키 없이 쓰려면 확장에서 빈칸으로 연결한다. 시작 화면의 **설정 → 저장한 등록 키 비우기**를 선택해 저장한 뒤 서버를 재시작하면 기존 키를 비울 수 있다. 수동 설정은 로컬 `config.toml`의 `[server]`에 `browser_token`을 지정한다. `WEBMAP_BROWSER_TOKEN` 환경변수를 지정했다면 그 값이 우선한다.

Chrome의 확장 관리 화면에서 개발자 모드를 켜고 `browser-extension/` 디렉터리를 압축 해제된 확장으로 로드한다. 대시보드에서 Gori 프로젝트와 사이트를 먼저 열고, 확장에 같은 로컬 서버 주소를 입력하여 연결한다. 대상 탭에서 프로젝트·Origin을 선택하고 **탐색 시작**을 누른다. 탐색은 선택한 한 탭과 허용 Origin을 대상으로 한다. 닫힌 프로젝트의 기록은 대기열에 보관하고 열린 프로젝트의 기록을 계속 전송한다. 닫힌 프로젝트와 같은 사이트 범위를 다시 열면 보관된 기록도 재시도한다.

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

대시보드의 **시스템 지도**(`/map`)에서 Gori 프로젝트를 선택한다. 기본 **카드 지도**의 **Gori만 연결** 보기에는 Origin과 경로 그룹별로 관찰 API가 모인다. 같은 API를 재호출하면 관찰 건수가 올라간다. 새 API에는 **신규** 표시를 붙이고, 동기화 중에 열린 상세와 배율을 유지한다. 반영 주기는 프로젝트의 `interval`을 따른다.

**지도 검색**으로 이름, 메서드, 경로를 찾으면 일치하는 카드가 강조된다. 화면에 펼친 범위 밖의 경로도 검색에 포함된다. 많은 항목은 **더 보기**로 펼친다. **전체화면** 버튼은 지도와 근거 패널을 함께 확대한다. 상단의 **전체화면 닫기** 또는 Esc로 돌아온다. 기존 **경로 그래프**와 **상세 근거 그래프**를 사용하려면 저장소 루트에서 `npm --prefix backend ci`로 그래프 라이브러리를 설치한다.

`python start.py`로 사이트를 선택한 뒤 **경로 그래프**를 열면 선택 범위의 하위 경로까지 모두 표시된다. 같은 가지는 경로순으로, 번호가 포함된 경로는 숫자순으로 배치된다. **그래프 맞춤**으로 전체 구조를 보거나 **지도 검색**에서 원하는 경로를 선택한다. 새 API가 생기면 해당 가지에 **새 경로**가 표시된다. **JS 참조 표시**를 켜면 캡처한 JS에서 발견된 미관찰 경로도 같은 그래프에 표시된다.

API를 클릭하면 오른쪽 **API 상세와 근거**에서 요청 경로, HTTP 상태와 Gori Flow, 확인한 파라미터의 위치·이름·출처를 볼 수 있다. **호출 구조**에 캡처된 JS 파일·함수·호출 위치를 표시한다. Gori에서 실제로 관찰한 요청, 코드에 있는 호출식, 확장에서 수집한 동작 연결은 각각의 근거 상태를 보여준다. Gori의 OpenAPI 구조 표본은 같은 상세에서 열 수 있다.

상단에서 마지막 동기화와 지도 반영 시각을 확인한다. **최근 요청**을 펼치면 프로젝트의 최신 Flow를 열 수 있다. Gori에 보이는 요청이 지도에 없으면 **Gori Flow 확인**에 번호를 입력한다. 저장됨, 동기화 대기, 범위·출처·정적 파일 등으로 제외, 원본 부재 또는 조회 실패 상태를 표시한다.

**확장 탐색**에서 수집한 세션을 고르면 화면 아래 카드에 동작과 관찰 API를 함께 표시한다. 실선은 관찰된 화면 이동이며, 점선은 동작과 요청의 시간상 연관이다. 화살표를 누르면 오른쪽에서 기록된 시각, 브라우저 이벤트 ID와 Gori Flow를 확인한다. **상세 근거 그래프**에서는 요청·Flow·JS·파라미터 관계를 볼 수 있다. **탐색·JS 분석 범위**에서 분석 대기·완료·실패를 확인한다. **JS 참조만**과 **전체 JS 참조**는 캡처한 파일의 호출 근거를 탐색할 때 사용한다.

**역할별 관찰 비교**에서 확장으로 역할을 기록한 같은 Origin의 두 세션을 비교한다. API 상세의 검토 상태와 메모는 **검토 목록 내보내기**에서 Flow·JS 위치와 함께 CSV로 내려받을 수 있다.

WSL에서 아래 명령을 실행하면 격리된 로컬 상품 사이트를 Chrome과 Gori로 수집하고 [시험 지도](http://127.0.0.1:8770/map)를 열어 둔다. Chrome 경로를 지정하려면 `--chrome /path/to/chrome`을 추가한다. 확장 탐색 세션을 시험하려면 `--sitemap`을 `--p5`로 바꾼다. 두 번째 명령은 다른 터미널에서 실행하며 [테스트 결과](http://127.0.0.1:8770/test-results)를 갱신한다.

```sh
PYTHONPATH=backend .venv/bin/python backend/tests/manual/p3_site.py --sitemap --serve
.venv/bin/python backend/tests/manual/p1_report.py
```

시작 화면부터 1,000개 이상 API의 가지 조회, 검색, 신규 경로, JS 근거까지 검증하려면 `--sitemap` 대신 `--tree`를 사용한다.
