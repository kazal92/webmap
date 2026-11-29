# P0 환경 검증 기록

이 기록의 명령과 자료는 [Gori 연동 검증 당시 작업본](https://github.com/kazal92/pentest-map/tree/f42a02eeecc14c8f3d6b880e169fd4dbb5c53796)을 기준으로 한다. 현재 Chrome 지도 실행은 [README](../../README.md)를 따른다.

WSL2에서 /home/kali/.local/bin/gori의 버전 출력은 **gori 0.9.4**였다. Python 3.12.8, pytest 8.4.1로 fixture를 검사했다. 이 기록의 범위는 WSL 실행 파일이다. [도움말 원문](help/)에는 최상위 도움말과 실행한 하위 명령별 옵션이 있다.

## 증거 구분

- **직접 만든 입력**은 [synthetic.har](https://github.com/kazal92/pentest-map/blob/f42a02eeecc14c8f3d6b880e169fd4dbb5c53796/backend/tests/fixtures/gori/p0/synthetic.har)다. 허용 Origin은 https://p0.invalid:443 이며 같은 경로의 GET·POST, JS 응답, 302 응답을 포함한다. [합성 화면](https://github.com/kazal92/pentest-map/blob/f42a02eeecc14c8f3d6b880e169fd4dbb5c53796/backend/tests/fixtures/site/index.html)은 해시 이동, iframe, 민감 라벨 대역, 캔버스의 수동 Chrome 관찰용이다.
- **실측 출력**은 [observed](https://github.com/kazal92/pentest-map/tree/f42a02eeecc14c8f3d6b880e169fd4dbb5c53796/backend/tests/fixtures/gori/p0/observed)에 있다. 별도 임시 프로젝트 DB에 HAR를 Gori CLI로 가져온 결과다. 운영 프로젝트나 프록시 캡처의 출력으로 일반화하지 않는다. 값이 포함된 예제 원문은 이 합성 자료에 한해 보관한다. 실제 자료는 원본을 Gori 안에 두고 저장 전에 정제한다.
- **미검증**은 실제 proxy 출처의 ID·세대 경계, 동시 유입 시 완전성, 범위 밖 데이터가 섞인 프로젝트의 격리, Chrome 배포 정책과 실제 이벤트 fixture다. P0 전체 게이트는 열려 있다. History의 1,000건 경계 실험은 [개발 계획](../../PLANS.md) 참조.

| 명령 | 실측한 옵션과 구조 | P1 설계에 미치는 영향 |
|---|---|---|
| history | --in-scope --format=jsonl. 한 줄에 한 객체, ID 내림차순 4→1, 정수 id, created_at(이 표본은 Unix 마이크로초), created_at_iso, method, url, status, headers, source=import. --since=0은 오류 | 실제 URL에는 query 값이 들어간다. 기본 헤더 마스킹만 믿고 원문을 저장할 수 없다. |
| sitemap | --format=json. Origin 객체 배열 아래 children이 재귀적으로 이어진다. 같은 경로의 GET·POST가 한 노드의 methods에 함께 나타난다. | 집계 경로와 개별 요청의 식별을 분리한다. |
| sitemap params | --format=json. 행마다 method, path, location, name, count, samples, first_flow_id, last_flow_id. query와 JSON 필드를 확인했다. --samples=0 실패 | 저장 허용 범위는 위치·이름 등 정제한 메타데이터다. |
| sitemap js | --scan --all --format=json. 한 JS 응답에서 참조 2건, requested=true/false가 각각 1건. flow_id, line, offset, source_url 제공 | 이 실험은 합성 DB의 참조 인덱스를 갱신했다. 참조만으로 Method와 실행을 확정할 수 없다. |
| sitemap export | --format=openapi. stdout에 OpenAPI 3.0.3 객체(info, servers, paths), stderr에 4 flows / 3 paths / 4 operations 요약 | 추론된 표본 스키마다. 도움말의 기본 상한은 operation당 20개 표본, 전체 5,000 Flow와 1,000 operation이다. |
| show | --max-body=4 --format=json. flow/request/response 아래 body.size, shown_size, truncated 확인 | 출력 제한 후에도 본문 일부와 헤더가 남는다. |

기본 History JSON의 민감값 실험은 같은 HAR 첫 요청에 Authorization과 Cookie를 합성 표식 P0_FAKE_SECRET으로 넣고 별도 임시 DB에서 재수행했다. 두 값 모두 [REDACTED]였고 해당 출력 행에 표식이 없었다. masked-headers.json은 그 행의 headers 객체만 추출한 실측 자료다. 다른 필드·개인정보까지 마스킹된다는 근거는 아니다.

## 재현과 테스트

저장소 루트에서 아래 명령으로 같은 합성 입력을 사용한다. DB는 매번 임시 디렉터리에 새로 만든다. 원본 Gori 프로젝트의 선택 상태에 의존하지 않는다.

```sh
db="$(mktemp -d)/p0.sqlite"
gori run import --db="$db" --har=backend/tests/fixtures/gori/p0/synthetic.har
gori run project scope add --db="$db" --kind=include --type=host --pattern=p0.invalid
gori run project scope enable --db="$db"
gori run history --db="$db" --in-scope --format=jsonl
gori run sitemap --db="$db" --in-scope --format=json
gori run sitemap params --db="$db" --in-scope --format=json
gori run sitemap js --db="$db" --in-scope --scan --all --format=json
gori run sitemap export --db="$db" --in-scope --format=openapi
gori run show 2 --db="$db" --max-body=4 --format=json
```

테스트는 저장된 fixture를 읽으므로 Gori 설치나 서버 연결이 필요 없다. Python 3.12 이상 환경에서 실행한다.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install './backend[test]'
.venv/bin/python -m pytest backend/tests
```

## 후속 실측 — WSL 실제 HTTP 프록시

Gori 0.9.4, WSL Chrome 158.0.8127.36 headless. 격리된 임시 DB·CA와 로컬 HTTP 서버로 검증했다. [재현 스크립트](https://github.com/kazal92/pentest-map/blob/f42a02eeecc14c8f3d6b880e169fd4dbb5c53796/backend/tests/manual/p0_proxy.py)는 저장소 루트에서 `python3 backend/tests/manual/p0_proxy.py`로 실행한다. 로컬 소켓 권한 및 이 경로의 Chrome이 필요하다. 테스트 페이지의 버튼은 스크립트로 클릭한다. 앞서 미검증으로 기재한 항목 중 실제 proxy 출처, 호스트 범위 제외, 기존 Flow의 응답 갱신을 이번에 확인했다.

| 클라이언트 | 요청 | 첫 조회 | 지연 응답 해제 후 |
|---|---|---|---|
| Chrome | GET /api/items, POST /api/items | #2 200, #3 201 | 동일 |
| Python HTTP | localhost의 GET /outside | #5 200 | 전체 History에만 존재. 127.0.0.1 호스트 include 적용 결과에서 제외 |
| Python HTTP | 먼저 보낸 GET /slow | #6 pending, 상태 코드 null | **같은 #6** complete, 200 |
| Python HTTP | 나중에 보낸 GET /fast | #7 complete, 200 | 동일 |

실측한 7건 모두 source=proxy였다. 호스트 필터 결과는 ID 7, 6, 4, 3, 2, 1이었다. Chrome 페이지와 favicon도 기록됐다. 이번 HTTP 프록시의 target 필드는 절대 URL이었다. HAR import 표본에서는 경로였으므로 두 표현을 구분해야 한다. 이 시험은 호스트 규칙을 검증했으며 포트·스킴 단위 Origin 격리, HTTPS, 세대 리셋 및 MV3 이벤트는 별도 항목이다.

## 후속 실측 — HTTPS와 동일 호스트의 포트 분리

WSL2의 Gori 0.9.4를 경유해 curl로 두 로컬 HTTPS 서버의 같은 경로를 조회했다. 두 서버는 서로 다른 포트에서 같은 본문을 반환했다. curl은 임시 Gori CA로 인증서를 검증했다. 이번 시험에서는 자체 서명한 로컬 서버를 사용해 Gori의 upstream 인증서 검증만 비활성화했다. 시스템 인증서 저장소는 변경하지 않았다.

| 조회 조건 | 실제 반환된 HTTPS 200 Flow |
|---|---|
| 전체 History | localhost:44008/items, localhost:44758/items |
| host include = localhost, --in-scope | 양쪽 모두 |
| host 규칙 제거 후 regex include = ^https://localhost:44008/, --in-scope | 0건 (기대한 첫 포트도 제외) |

따라서 이 버전·표본에서 호스트 규칙은 포트를 구별하지 않았고, 시도한 절대 URL 정규식으로도 한 포트를 선택할 수 없었다. 다른 정규식이나 모든 Gori 명령의 범위 판정까지 검증한 것은 아니다. P1 설계에서는 History에서 받은 scheme·host·유효 port를 앱의 허용 Origin과 대조한 후 저장한다. 재현 명령은 저장소 루트에서 `python3 backend/tests/manual/p0_https.py`이며 실행할 때마다 포트 번호가 달라진다.
