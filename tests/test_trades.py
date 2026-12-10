"""get_recent_trades 오프라인 시험. 모든 데이터는 tests/fake_portal.py 의 가짜 시험 데이터다.

기준일은 2026-12-07, months=6 이면 202607~202612 를 조회한다.

손계산(해제 거래 제외 9건):
  금액 정렬: 68500, 70000, 80000, 82000, 85000, 110000, 120000, 150000, 200000
  -> 건수 9, 중앙값 85000(5번째), 최저 68500, 최고 200000
  최근 5건(계약일 내림, 같은 날은 금액 내림):
     12-05 70000 / 12-03 120000 / 12-03 80000 / 11-20 85000 / 11-15 110000
"""
import asyncio
import json
import logging
from datetime import date

import httpx
import pytest

import trades
from fake_portal import APT_ROWS, FAKE_KEY, FAKE_KEY_ENCODED, Portal, response_xml

TODAY = date(2026, 12, 7)
NOTE = "실거래가는 신고된 과거 거래 기록이며 현재 시세와 다를 수 있음. 해제된 거래가 포함될 수 있음."


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("DATA_GO_KR_KEY", FAKE_KEY)
    monkeypatch.setattr(trades, "PAGE_SIZE", 3)  # 쪽 넘기기(페이지네이션)를 일부러 여러 번 타게 함


async def call(portal=None, **kw):
    portal = portal or Portal()
    args = dict(lawd_cd="11440", property_type="apt", today=TODAY, client=portal.client())
    args.update(kw)
    return await trades.get_recent_trades(**args), portal


# ------------------------------------------------------------------ 정상 집계

async def test_aggregate_matches_hand_calculation():
    r, portal = await call()
    assert r["ok"] is True
    assert r["count"] == 9
    assert r["median_manwon"] == 85000
    assert r["min_manwon"] == 68500
    assert r["max_manwon"] == 200000
    assert [(x["contract_date"], x["amount_manwon"]) for x in r["recent"]] == [
        ("2026-12-05", 70000), ("2026-12-03", 120000), ("2026-12-03", 80000),
        ("2026-11-20", 85000), ("2026-11-15", 110000),
    ]
    assert r["period"] == {"from": "2026-07", "to": "2026-12"}
    assert r["note"] == NOTE
    assert "summary" in r and "11440" in r["summary"]
    # 정수여야 한다(쉼표 없는 숫자)
    assert all(isinstance(r[k], int) for k in ("median_manwon", "min_manwon", "max_manwon"))


async def test_queries_exactly_the_six_months_including_current():
    _, portal = await call()
    assert portal.months_requested == {"202607", "202608", "202609", "202610", "202611", "202612"}


async def test_pagination_reads_every_page():
    # 12월은 3건, 쪽 크기 3 -> 1쪽에서 끝나지만, 11월(3건 중 해제 1)~전체 합 9건은 모두 읽어야 한다.
    r, portal = await call()
    assert r["count"] == 9
    # 쪽 크기를 1로 줄이면 요청 수가 늘어도 결과는 같아야 한다
    trades.PAGE_SIZE = 1
    r2, portal2 = await call()
    assert r2 == r
    assert len(portal2.requests) > len(portal.requests)


async def test_months_clamped_to_1_and_12():
    r, portal = await call(months=99)
    assert r["conditions"]["months"] == 12 and len(portal.months_requested) == 12
    assert "202601" in portal.months_requested and "202612" in portal.months_requested
    r, portal = await call(months=0)
    assert r["conditions"]["months"] == 1 and portal.months_requested == {"202612"}
    assert r["count"] == 3  # 12월 3건


async def test_year_boundary_months():
    assert trades.month_list(date(2026, 2, 10), 4) == ["202511", "202512", "202601", "202602"]


# ------------------------------------------------------------------ 필터

async def test_name_filter_partial_match():
    # 시험단지A: 80000, 120000, 85000, 82000 (해제 99999 제외) -> 정렬 80000, 82000, 85000, 120000
    r, _ = await call(name="단지A")
    assert r["count"] == 4
    assert r["median_manwon"] == (82000 + 85000) // 2 == 83500
    assert (r["min_manwon"], r["max_manwon"]) == (80000, 120000)


async def test_name_filter_ignores_spaces_and_case():
    r, _ = await call(name=" 시험 단지 a ")
    assert r["count"] == 4


async def test_area_filter():
    # 59~60㎡: 80000, 70000, 85000, 82000, 68500 -> 정렬 68500, 70000, 80000, 82000, 85000
    r, _ = await call(area_min=59, area_max=60)
    assert (r["count"], r["median_manwon"], r["min_manwon"], r["max_manwon"]) == (5, 80000, 68500, 85000)
    # 84 이상: 120000, 110000, 200000, 150000 -> 정렬 110000, 120000, 150000, 200000 -> 중앙 135000
    r, _ = await call(area_min=84)
    assert (r["count"], r["median_manwon"]) == (4, 135000)
    # 경계값 포함(84.0 이상 84.0 이하)
    r, _ = await call(area_min=84.0, area_max=84.0)
    assert r["count"] == 1 and r["max_manwon"] == 110000


async def test_name_and_area_combined():
    r, _ = await call(name="시험단지A", area_min=84, area_max=85)
    assert r["count"] == 1 and r["median_manwon"] == 120000


def test_median_even_count_rounds_down():
    assert trades.median_int([1, 2]) == 1
    assert trades.median_int([10, 20, 30, 41]) == 25  # (20+30)//2


# ------------------------------------------------------------------ 순서 고정 / 해제 제외

async def test_order_is_deterministic_regardless_of_server_order():
    base, _ = await call()
    for rows in (list(reversed(APT_ROWS)), APT_ROWS[3:] + APT_ROWS[:3]):
        shuffled, _ = await call(portal=Portal(rows=rows))
        assert json.dumps(shuffled, ensure_ascii=False) == json.dumps(base, ensure_ascii=False)


async def test_same_date_sorted_by_amount_desc():
    r, _ = await call()
    same_day = [x for x in r["recent"] if x["contract_date"] == "2026-12-03"]
    assert [x["amount_manwon"] for x in same_day] == [120000, 80000]


async def test_identical_trades_have_stable_order():
    rows = [("시험단지Z", "59.0", 50000, 2026, 12, 1, 3, False)] * 2 + \
           [("시험단지Y", "59.0", 50000, 2026, 12, 1, 3, False)]
    r, _ = await call(portal=Portal(rows=rows), months=1)
    assert [x["source_text"]["building_name"] for x in r["recent"]] == ["시험단지Y", "시험단지Z", "시험단지Z"]


async def test_cancelled_trades_excluded():
    r, _ = await call()
    assert r["count"] == 9  # 10건 중 해제 1건 빠짐
    assert all(x["amount_manwon"] != 99999 for x in r["recent"])
    assert r["max_manwon"] != 99999


# ------------------------------------------------------------------ 0건

async def test_zero_results_is_ok_true_count_zero():
    r, _ = await call(name="없는단지")
    assert r["ok"] is True and r["count"] == 0
    assert r["recent"] == [] and r["median_manwon"] is None
    assert "0건" in r["message"] and r["note"] == NOTE


async def test_other_region_has_zero_trades():
    r, _ = await call(lawd_cd="11110")
    assert r["ok"] is True and r["count"] == 0


# ------------------------------------------------------------------ 다른 종류 + 엔드포인트

@pytest.mark.parametrize("ptype,tag,path", [
    ("apt", "aptNm", "/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"),
    ("villa", "mhouseNm", "/1613000/RTMSDataSvcRHTrade2/getRTMSDataSvcRHTrade2"),
    ("officetel", "offiNm", "/1613000/RTMSDataSvcOffiTrade/getRTMSDataSvcOffiTrade"),
])
async def test_property_types_use_right_endpoint_and_name_tag(ptype, tag, path):
    r, portal = await call(portal=Portal(tag=tag), property_type=ptype, name="단지A")
    assert r["ok"] and r["count"] == 4
    assert all(req.url.path == path for req in portal.requests)
    assert all(req.url.host == "apis.data.go.kr" for req in portal.requests)
    p = portal.requests[0].url.params
    assert {"serviceKey", "LAWD_CD", "DEAL_YMD", "pageNo", "numOfRows"} <= set(p.keys())


async def test_encoded_key_is_decoded_once(monkeypatch):
    """포털 'Encoding 키'를 환경변수에 넣어도 이중 인코딩 없이 같은 키로 전달돼야 한다."""
    monkeypatch.setenv("DATA_GO_KR_KEY", FAKE_KEY_ENCODED)
    r, portal = await call()
    assert r["ok"] is True and r["count"] == 9


# ------------------------------------------------------------------ 실패: 예외 대신 ok=false

def assert_safe_failure(r):
    assert r["ok"] is False
    assert "fallback" not in r  # 결과에 Agent에게 하는 지시를 넣지 않는다
    assert isinstance(r["error_code"], str) and r["error_code"]
    assert isinstance(r["error"], str) and "\n" not in r["error"] and r["error"]
    for secret in (FAKE_KEY, FAKE_KEY_ENCODED, "FAKE-KEY"):
        assert secret not in json.dumps(r, ensure_ascii=False)


async def test_missing_key(monkeypatch):
    monkeypatch.delenv("DATA_GO_KR_KEY", raising=False)
    r, portal = await call()
    assert_safe_failure(r)
    assert "DATA_GO_KR_KEY" in r["error"]
    assert portal.requests == []  # 키가 없으면 네트워크 호출 자체를 안 한다
    monkeypatch.setenv("DATA_GO_KR_KEY", "   ")
    r, _ = await call()
    assert_safe_failure(r)


async def test_wrong_key_returns_gateway_error():
    r, _ = await call(portal=Portal(expect_key="OTHER"))
    assert_safe_failure(r)
    assert "30" in r["error"] and "등록되지 않은 서비스키" in r["error"]
    assert "SERVICE_KEY_IS_NOT_REGISTERED_ERROR" not in r["error"]  # 포털 문장은 싣지 않는다


async def test_timeout_from_transport():
    def boom(request):
        raise httpx.ReadTimeout("slow", request=request)
    client = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    r, _ = await call(client=client)
    assert_safe_failure(r)
    assert "10초" in r["error"]


async def test_timeout_really_enforced(monkeypatch):
    monkeypatch.setattr(trades, "REQUEST_TIMEOUT", 0.05)

    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200, text="<response/>")
    client = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    started = asyncio.get_running_loop().time()
    r, _ = await call(client=client, months=1)
    assert asyncio.get_running_loop().time() - started < 0.9
    assert_safe_failure(r)
    assert "응답하지 않았" in r["error"]


async def test_network_error():
    def down(request):
        raise httpx.ConnectError(f"cannot connect {request.url}", request=request)  # 메시지에 URL(키 포함)이 들어감
    r, _ = await call(client=httpx.AsyncClient(transport=httpx.MockTransport(down)))
    assert_safe_failure(r)
    assert "연결하지 못했습니다" in r["error"]


async def test_api_error_code_in_header():
    def err(request):
        return httpx.Response(200, text=response_xml([], code="99", msg=f"테스트 오류 {FAKE_KEY}"))
    r, _ = await call(client=httpx.AsyncClient(transport=httpx.MockTransport(err)))
    assert_safe_failure(r)  # 오류 메시지에 키가 섞여 와도 가려져야 한다
    assert "99" in r["error"] and "테스트 오류" not in r["error"]  # 포털 문장은 싣지 않는다


async def test_http_error_status():
    def e500(request):
        return httpx.Response(500, text="Internal Server Error")
    r, _ = await call(client=httpx.AsyncClient(transport=httpx.MockTransport(e500)))
    assert_safe_failure(r)
    assert "HTTP 500" in r["error"]


async def test_http_error_with_xml_body_uses_reason():
    def e401(request):
        return httpx.Response(401, text=(
            "<OpenAPI_ServiceResponse><cmmMsgHeader><returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR"
            "</returnAuthMsg><returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"))
    r, _ = await call(client=httpx.AsyncClient(transport=httpx.MockTransport(e401)))
    assert_safe_failure(r)
    assert "22" in r["error"]


@pytest.mark.parametrize("body", ["<response><header>", "not xml at all", "", "<html><body>점검 중</body></html>"])
async def test_malformed_xml(body):
    def bad(request):
        return httpx.Response(200, text=body)
    r, _ = await call(client=httpx.AsyncClient(transport=httpx.MockTransport(bad)))
    assert_safe_failure(r)


async def test_item_with_broken_amount_fails_instead_of_guessing():
    xml = response_xml([("시험단지A", "59.9", 1, 2026, 12, 3, 5, False)]).replace(" 1<", "abc<")
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=xml)))
    r, _ = await call(client=client, months=1)
    assert_safe_failure(r)


async def test_one_failed_month_fails_everything():
    portal = Portal()

    def flaky(request):
        if request.url.params["DEAL_YMD"] == "202610":
            return httpx.Response(500, text="boom")
        return portal(request)
    r, _ = await call(client=httpx.AsyncClient(transport=httpx.MockTransport(flaky)))
    assert_safe_failure(r)  # 일부 달만으로 숫자를 만들어 내지 않는다


# ------------------------------------------------------------------ 입력 검사

@pytest.mark.parametrize("kw,needle", [
    (dict(lawd_cd="1144"), "5자리"),
    (dict(lawd_cd="abcde"), "5자리"),
    (dict(lawd_cd=""), "5자리"),
    (dict(property_type="house"), "property_type"),
    (dict(area_min=100, area_max=50), "area_min"),
    (dict(months="abc"), "months"),
])
async def test_bad_input_returns_failure(kw, needle):
    r, portal = await call(**kw)
    assert_safe_failure(r)
    assert needle in r["error"]
    assert portal.requests == []


async def test_city_code_with_districts_is_rejected_with_guidance():
    r, portal = await call(lawd_cd="41110")  # 수원시(구가 있는 시)
    assert_safe_failure(r)
    assert "41117" in r["error"] and "영통구" in r["error"]
    assert portal.requests == []


# ------------------------------------------------------------------ 키가 새지 않음

async def test_key_never_in_logs_even_with_real_httpx_logging(caplog):
    trades.setup_logging()
    caplog.set_level(logging.DEBUG)
    portal = Portal()
    await call(portal=portal)                       # 성공
    await call(portal=Portal(expect_key="OTHER"))   # 실패
    for variant in (FAKE_KEY, FAKE_KEY_ENCODED, "FAKE-KEY"):
        assert variant not in caplog.text


def test_mask_helper():
    assert FAKE_KEY not in trades.mask(f"GET /x?serviceKey={FAKE_KEY_ENCODED}&a=1 and {FAKE_KEY}", FAKE_KEY)
    assert "serviceKey=***" in trades.mask("serviceKey=SECRET&x=1", "")


async def test_unexpected_exception_does_not_escape(monkeypatch):
    def explode(*a, **k):
        raise RuntimeError(f"내부 오류 {FAKE_KEY}")
    monkeypatch.setattr(trades, "to_trade", explode)
    r, _ = await call()
    assert_safe_failure(r)
