# sise-reference MCP 서버 (시세 참고 숫자)

한국 부동산 실거래가(국토교통부 신고 자료)를 조회해 "시세 참고 숫자"를 돌려주는 작은 MCP 서버입니다.
Be My Agent 빌더의 "Git 소스 빌드(Dockerfile)"로 배포해, 전세 점검 에이전트가 도구로 부릅니다.

- 전송 방식: Streamable HTTP, 경로 `/mcp`, `0.0.0.0:8000` (포트는 환경변수 `PORT`가 있으면 그 값)
- 무상태(stateless) + JSON 응답이라 컨테이너가 재시작/복제돼도 세션 문제가 없습니다.
- 핵심 원칙: 같은 입력이면 같은 출력, 실패는 예외 대신 `ok=false` + 안전한 안내.

## 파일

| 파일 | 설명 |
|---|---|
| `server.py` | 서버 본체(도구 2개, 선택 인증, `/healthz`) |
| `sigungu.py` | 시군구 코드 검색 |
| `trades.py` | 실거래가 API 호출, 해제 거래 제외, 집계 |
| `data/sigungu.csv` | 시군구 코드표(269행) |
| `requirements.txt` / `requirements-dev.txt` | 실행용 / 시험용 패키지(버전 고정) |
| `Dockerfile`, `.dockerignore`, `.gitignore` | 배포용 (`.env` 제외) |
| `tests/` | 오프라인 시험(가짜 시험 데이터) |

## 환경변수

| 이름 | 필수 | 설명 |
|---|---|---|
| `DATA_GO_KR_KEY` | 조회 도구에 필수 | 공공데이터포털 인증키. 포털의 "Encoding 키"도 "Decoding 키"도 됩니다(코드가 한 번만 인코딩되게 맞춤). 없으면 `ok=false`로 안전하게 실패. |
| `MCP_AUTH_TOKEN` | 선택 | 설정하면 `x-api-key` 또는 `Authorization: Bearer`가 같을 때만 허용. 비어 있으면 인증 없음. `/healthz`와 `/`는 항상 열림. **아래 "빌더 요구사항"의 경고를 먼저 읽으세요.** |
| `PORT` | 선택 | 기본 8000 |

키와 토큰은 코드/문서/이미지에 넣지 않습니다. 빌더에서는 **시크릿**으로 넣으세요.

## 실행

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q                       # 오프라인 시험 (인터넷, 키 필요 없음)
DATA_GO_KR_KEY=... python server.py       # http://0.0.0.0:8000/mcp
curl localhost:8000/healthz               # ok
```

Docker: `docker build -t sise . && docker run -p 8000:8000 -e DATA_GO_KR_KEY=... sise`
(이 PC에는 Docker가 없어 이미지 빌드는 시험하지 못했습니다.)

## 도구

### `find_sigungu_code(name)`
"마포구", "서울 마포구", "수원시 영통구", "성남 분당" 같은 입력에서 시군구 5자리 코드(LAWD_CD) 후보를 최대 5개 돌려줍니다.
구가 있는 시(수원시 등)는 구별 코드로 풀어 줍니다. 후보가 5개를 넘으면 `truncated=true`와 안내를 줍니다.
정렬: 점수(이름 단어 일치 > 단어 앞부분 일치 > 부분 일치) 내림차순, 같으면 코드 오름차순 → 항상 같은 순서.

### `get_recent_trades(lawd_cd, property_type, name=None, area_min=None, area_max=None, months=6)`
- `property_type`: `apt`(아파트), `villa`(연립다세대), `officetel`
- 최근 `months`개월(현재 달 포함, 1~12로 보정, 기본 6)을 조회. 한국 시간(KST) 기준.
- `name`: 단지/건물명 부분 일치(공백·대소문자 무시). `area_min`/`area_max`: 전용면적(㎡) 범위, 경계 포함.
- 해제(취소) 거래(`cdealType` 또는 `cdealDay`에 값이 있는 건)는 제외.
- 반환: `ok`, `summary`(조건 요약), `conditions`, `period`, `count`, `median_manwon`/`min_manwon`/`max_manwon`(만원, 정수),
  `recent`(최근 5건: 계약일 내림차순 → 금액 내림차순 → 나머지 값으로 완전 고정. 각 건의 건물명·동 이름은
  `source_text.building_name`/`source_text.dong`에 걸러서 분리), `note`(고정 문구).
- 중앙값은 짝수 건수일 때 가운데 두 값의 평균을 **내림**한 정수입니다.
- 0건이면 `ok=true, count=0`과 `message`("조건에 맞는 거래가 0건입니다.").
- 실패(키 없음, 네트워크 오류, 요청당 10초 타임아웃, API 오류코드, XML 해석 실패, 잘못된 입력)는
  `ok=false`, `error_code`(`INVALID_INPUT`, `NO_KEY`, `TIMEOUT`, `NETWORK_ERROR`, `PARSE_ERROR`, `UPSTREAM_ERROR`, `UNEXPECTED`),
  `error`(한국어 한 줄). 실패했을 때 무엇을 할지는 Agent 지시문이 정합니다(도구 결과에는 지시를 넣지 않음).
  여러 달 중 한 달이라도 실패하면 일부 숫자만 내보내지 않고 전체를 실패로 처리합니다.
- 구가 있는 시 코드(예: 수원시 41110)는 조회하지 않고 구 코드 목록을 안내합니다(0건으로 오해하지 않게).
- `serviceKey`는 로그/오류/응답에서 가려집니다(`httpx` 요청 로그도 꺼 둠).

## 빌더에 등록하는 순서 (문서 기준)

1. 이 폴더를 저장소 루트로 하는 Git 저장소를 준비(직접 올려야 함. 이 작업에서는 push/배포를 하지 않았습니다).
2. 빌더 MCP 서버 등록 화면에서 "Git 소스 빌드"를 고르고 Git URL, 브랜치(기본 `main`), Dockerfile 경로(기본 `Dockerfile`)를 입력. 비공개 저장소면 PAT.
3. **컨테이너 포트**: 8000(비워도 기본 8000). 8080은 쓸 수 없고, 환경변수 이름 `PORT`도 쓸 수 없습니다.
4. **시크릿**에 `DATA_GO_KR_KEY` 추가. `MCP_AUTH_TOKEN`은 아래 경고를 확인하기 전에는 넣지 마세요.
5. 서버 이름/슬러그 입력(슬러그는 변경 불가) → 릴리스 생성 → 운영자 검토 통과 → "배포하기" → "운영 중" 확인.
6. 도구 정의(이름, 설명, 입력 스키마)는 릴리스 때 고정됩니다. 도구 설명을 고치면 새 릴리스가 필요합니다.

## 빌더 문서에서 읽은 요구사항과 이 코드의 일치 여부

출처: https://docs.be-myagent.ai/provider-guide/flow/editor/mcp, `/provider-guide/releases`, `/user-guide/mcp`, `/provider-guide/flow/templates/external-mcp`

| 문서 내용 | 코드 |
|---|---|
| Streamable HTTP 필요 | 일치 |
| 컨테이너 포트 1024~65535, 8080 불가, 비우면 8000 | 기본 8000. 일치 |
| 환경변수 최대 10개/시크릿 최대 5개, 이름은 대문자·숫자·`_`, `AGENTFLOW_`·`KUBERNETES_`로 시작 금지, `PATH`·`PORT` 금지 | `DATA_GO_KR_KEY`, `MCP_AUTH_TOKEN` 모두 허용. 코드는 `PORT`가 있으면 따르지만 빌더에서는 설정할 수 없으니 컨테이너 포트 칸을 쓰세요 |
| 도구 정의는 릴리스 때 고정, 실행 중 다르면 도구 차단 | 정의가 정적. 서버 두 개를 따로 띄워도 `tools/list`가 같음을 시험으로 확인 |
| **경로**: Git 빌드 문서에는 필수 경로가 없음(외부 연결 예시만 `/mcp`) | `/mcp`로 서비스. 빌더가 다른 경로를 기대하는지는 **문서로 확인 불가** |
| **헬스체크**: 문서에 설명 없음 | `/healthz`(인증 없이 200)와 Docker `HEALTHCHECK` 제공. 빌더가 쓰는지는 불명 |
| 타임아웃/결과 크기 제한: 문서에 없음 | 요청당 10초, 결과는 작게(최근 5건) |

**경고(인증)**: 문서상 Git 빌드 양식에는 인증 헤더를 넣는 칸이 없고(헤더 칸은 "외부 MCP 연결" 전용),
사용자의 `x-api-key`는 빌더 쪽 호출용 키로 보입니다. `MCP_AUTH_TOKEN`을 켜면 빌더가 이 토큰을 모르는 채로
도구 목록/호출을 하다 401을 받을 수 있습니다. 빌더가 서버로 보내는 헤더가 무엇인지 확인되기 전에는 비워 두세요.

## 시군구 코드표 출처와 교차 확인

- 기준: **국토교통부_법정동코드, 기준일 2026-09-29**(공공데이터포털 데이터셋. 행정표준코드관리시스템 자료). 폐지 코드 제외, 시도 단위 줄 제외.
  - 열람한 사본(공공 GitHub): https://github.com/prgrms-be-devcourse/NBE11-13-final-Team02/tree/main/services/extraction/data/legal-dong-codes
    (`legal_dong_20260929.csv`, 설명서 `SOURCE.md`: 위 데이터셋을 CP949→UTF-8로만 변환했다고 기록)
  - 공공데이터포털 데이터셋 페이지 URL은 확인하지 못했습니다.
- 구형 비교본(공개 gist, 기준일 미상이며 2023년 이전으로 보임): https://gist.github.com/hansim/34246d350f61475257c7721f8549b57a
- 2026년 개편 보도(독립된 두 저장소의 설명): https://github.com/prgrms-be-devcourse/NBE11-13-final-Team02/pull/75, https://github.com/ljsoung/HomeSense/pull/41
  (화성 일반구 2026-02-01, 인천 구 재편·전남광주통합 2026-07-01)

**주의: 새 자료는 파일을 통째로 내려받지 못하고, 웹 읽기 도구로 17개 구간을 읽어 시군구 줄만 옮겨 적었습니다.**
(요약 모델을 거쳤으므로 옮겨 적은 오류가 가능합니다.) 그래서 구형 gist(전체 파일 보유)와 아래처럼 대조했고, 배포 전에 원본 파일로 한 번 더 대조하길 권합니다.

교차 확인 결과(최종 269행 vs 구형 261개):
- 양쪽에 있고 **이름까지 같은 것 196개**, 이름만 다른 것 0개.
- 구형에만 있음 65개 / 최종에만 있음 73개. 모두 알려진 개편으로 설명됨: 광주·전남→코드 12(27↔27), 강원 42→51(18↔18),
  전북 45→52(16↔16), 군위 경북→대구 27720(1↔1), 인천 구 재편(3→4), 부천 일반구 +3, 화성 일반구 +4.
- 첫 추출에서 **창원시 5개 구가 빠졌고**, 이 대조로 발견해 같은 파일에서 다시 확인해 넣었습니다(48121/48123/48125/48127/48129).
- 서울 25개 구: 두 자료가 일치하고, 시험은 코드를 직접 적어 비교(마포구 11440 등).
- 구가 있는 시 13곳(수원·성남·안양·부천·안산·고양·용인·화성·청주·천안·포항·창원·전주)은 `has_children=Y`이며 구 코드로 풀어서 안내.
- 2026년 신규 코드(인천 제물포구 28125 등)의 이름은 원본 파일 표기를 따랐고(예: 서해구), 개편 보도와 이름이 다를 수 있습니다.

## 프롬프트 주입 방어

도구 결과는 Agent(언어 모델)가 그대로 읽으므로, 바깥 글자가 지시처럼 실리지 않게 합니다(`safe_text.py`).

- 국토부 응답의 건물명·동 이름: 한글·영문·숫자와 `()-·.,&`만 남기고 40/20자로 자릅니다. 역할 표기·지시 낱말(system, assistant, ignore, 지시, 무시 등)이 있으면 빈 문자열로 바꿉니다. 결과에서는 숫자와 섞이지 않게 `recent[].source_text`로 분리합니다.
- 도구 입력(`name`, 지역 이름): 허용 글자만으로 된 짧은 값만 받고, 아니면 `error_code=INVALID_INPUT`으로 거절합니다. 거절한 입력은 결과에 다시 싣지 않습니다.
- 포털 오류: 포털이 보낸 문장은 싣지 않고 오류 번호와 미리 정한 설명만 돌려줍니다.
- 결과 문장과 도구 설명에는 사실만 적고, Agent를 향한 지시("~하세요")는 넣지 않습니다. 실패는 `ok=false`, `error_code`, `error`로만 알립니다.
- `tests/test_injection.py`가 위 경로마다 공격 문장을 넣어 확인합니다. 방어를 끄면 32개 중 27개가 실패합니다.

## 실거래가 API: 검증된 것 / 미검증

기본 주소 `https://apis.data.go.kr/1613000/<서비스>/<오퍼레이션>` (키는 `serviceKey`, 지역 `LAWD_CD`, 계약월 `DEAL_YMD`, `pageNo`, `numOfRows`)

| 항목 | 상태 | 근거 |
|---|---|---|
| 아파트 `RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade`, 요청 변수 | 검증(문서) | https://www.data.go.kr/data/15126469/openapi.do |
| `pageNo`, `numOfRows` | 검증(상세자료 API 문서+블로그 예제) | https://www.data.go.kr/en/data/15126468/openapi.do |
| 연립다세대 `RTMSDataSvcRHTrade2/getRTMSDataSvcRHTrade2` | **검증(실호출 2026-12-10)**: 포털 활용신청 상세의 End Point가 `RHTrade2`. 마포구 2026-11 `resultCode 000`, 57건. 옛 `RHTrade`는 같은 키로 `코드 30` | 공공데이터포털 활용신청 상세 |
| 연립다세대 응답 XML 형식과 태그(`mhouseNm`, `excluUseAr`, `dealAmount`, `dealYear/Month/Day`, `floor`, `buildYear`, `umdNm`, `cdealType`, `cdealDay`), 성공 `resultCode 000/OK`, `totalCount` | 검증(실제 응답 조각) | 위 블로그 |
| 아파트 응답 태그(`aptNm`, `excluUseAr`, `dealAmount` 등) | **검증(실호출 2026-12-07)**: 마포구 최근 3개월 194건, 단지명·면적·층·금액 정상 | |
| 오피스텔 주소 `RTMSDataSvcOffiTrade/getRTMSDataSvcOffiTrade` | **검증(실호출 2026-12-07)**: 마포구 최근 3개월 91건 | |
| 오피스텔 응답 태그(`offiNm` 등) | **검증(실호출 2026-12-07)**: 건물명 정상 출력 | |
| 키 오류 응답 `OpenAPI_ServiceResponse`/`returnReasonCode 30` | 부분 검증(블로그에 오류 예제) | |
| 해제 표시: `cdealType`=`O`, `cdealDay`=해제일 | 부분 검증(예제에서 `O`와 날짜 확인. `O`의 뜻은 문서로 확인 못함) | |
| 연립다세대가 `RHTrade2` 경로여야 하는지 | **해결**: `RHTrade2`가 맞음(위 줄). 2026-12-10 코드 수정 | |
| `numOfRows=1000` 허용 여부, 호출 한도 | **미검증** | |
| 2026년 신규 시군구 코드를 API가 받는지 | **미검증** | |
| `https` 직접 호출 | **검증(실호출)** | |
| 실제 키로 라이브 호출 | **함**(2026-12-07, 12-10. 아파트·오피스텔·연립다세대 3종 모두 성공) | |

## 시험

`python -m pytest -q` — 가짜 시험 데이터(`tests/fake_portal.py`, 실제 거래 아님)로 오프라인 검증:
손계산 일치 집계, 건물명/면적 필터, 정렬 고정(서버 순서를 뒤섞어도 동일), 해제 거래 제외, 0건, 쪽 넘기기,
키 없음, 타임아웃(실제로 10초 대기를 줄여 강제 중단까지), 연결 오류, HTTP 오류, API 오류코드, 잘못된 XML, 깨진 금액,
한 달 실패 시 전체 실패, 키가 응답/로그에 안 나옴, 입력 검사, 서울 25개 구 전체, 수원시 영통구 등,
`/mcp` 경로, 도구 목록·한국어 설명, 선택 인증(x-api-key/Bearer/없음), `/healthz`, 외부 Host 헤더, 포트 선택.

## 남은 위험

- 실제 API 호출로 3종(아파트·오피스텔·연립다세대) 주소와 태그를 확인했습니다. 연립다세대는 `RHTrade2` 주소로 고쳤습니다(2026-12-10).
- 코드표의 2026 신규/변경 항목은 요약 도구로 옮겨 적었습니다. 원본 파일 대조가 필요합니다.
- 시험은 Python 3.14에서 돌렸고(이 PC에 3.12 없음), 이미지는 3.12-slim입니다. 패키지 고정 버전의 3.12 설치는 확인하지 못했습니다.
- `mcp` SDK는 2.x에서 `FastMCP`가 `MCPServer`로 바뀌어 `1.30.0`으로 고정했습니다.
- 빌더가 `/mcp` 경로, 헬스체크, 인증 헤더를 어떻게 다루는지는 문서에 없습니다(위 경고).
- 해제 거래 필드가 비어 오는 경우(해제됐지만 필드 누락)는 걸러낼 수 없습니다. `note`가 그 한계를 알립니다.
- 실거래가는 신고 시차가 있어 최근 달 거래가 적을 수 있습니다.
