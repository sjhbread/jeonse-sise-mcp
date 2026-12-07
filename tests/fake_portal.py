"""가짜 시험 데이터 -- 실제 거래가 아니라 시험을 위해 손으로 만든 값이다.

공공데이터포털 실거래가 API 응답 XML(<response><header>..<body><items><item>..) 모양을 흉내 낸다.
실제 응답에서 확인한 형식(금액에 쉼표와 공백, 해제 안 된 거래는 cdealType/cdealDay가 공백)을 따른다.
"""
from __future__ import annotations

import httpx

FAKE_KEY = "FAKE-KEY+abc/123=="            # 진짜 키가 아니다
FAKE_KEY_ENCODED = "FAKE-KEY%2Babc%2F123%3D%3D"  # 포털의 'Encoding 키' 형태

# (건물명, 전용면적, 금액(만원), 년, 월, 일, 층, 해제여부)  -- 모두 가짜
APT_ROWS = [
    ("시험단지A", "59.9", 80000, 2026, 12, 3, 5, False),
    ("시험단지A", "84.9", 120000, 2026, 12, 3, 10, False),
    ("시험단지B", "59.5", 70000, 2026, 12, 5, 2, False),
    ("시험단지A", "59.9", 85000, 2026, 11, 20, 7, False),
    ("시험단지B", "84.0", 110000, 2026, 11, 15, 3, False),
    ("시험단지A", "59.9", 99999, 2026, 11, 10, 4, True),    # 해제된 거래 -> 집계에서 빠져야 함
    ("시험단지C", "114.5", 200000, 2026, 10, 30, 12, False),
    ("시험단지A", "59.9", 82000, 2026, 8, 1, 6, False),
    ("시험단지B", "59.5", 68500, 2026, 8, 31, 1, False),
    ("시험단지C", "84.9", 150000, 2026, 7, 15, 9, False),
]
# 2026-09 는 일부러 거래 없음


def _amount(v: int) -> str:
    return f" {v:,}"  # 실제 응답처럼 앞 공백 + 쉼표


def item_xml(row, tag="aptNm") -> str:
    name, area, amount, y, m, d, floor, cancelled = row
    cd = "<cdealDay>26.12.20</cdealDay><cdealType>O</cdealType>" if cancelled else \
         "<cdealDay> </cdealDay><cdealType> </cdealType>"
    return (
        f"<item><{tag}>{name}</{tag}><buildYear>2015</buildYear>{cd}"
        f"<dealAmount>{_amount(amount)}</dealAmount><dealDay>{d}</dealDay><dealMonth>{m}</dealMonth>"
        f"<dealYear>{y}</dealYear><dealingGbn>중개거래</dealingGbn><excluUseAr>{area}</excluUseAr>"
        f"<floor>{floor}</floor><jibun>1</jibun><sggCd>11440</sggCd><umdNm>시험동</umdNm></item>"
    )


def response_xml(rows, page=1, per_page=1000, tag="aptNm", code="000", msg="OK") -> str:
    chunk = rows[(page - 1) * per_page: page * per_page]
    items = "".join(item_xml(r, tag) for r in chunk)
    return (
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
        "<!-- 가짜 시험 데이터 -->"
        f"<response><header><resultCode>{code}</resultCode><resultMsg>{msg}</resultMsg></header>"
        f"<body><items>{items}</items><numOfRows>{per_page}</numOfRows><pageNo>{page}</pageNo>"
        f"<totalCount>{len(rows)}</totalCount></body></response>"
    )


def rows_for_month(rows, ym: str):
    return [r for r in rows if f"{r[3]}{r[4]:02d}" == ym]


class Portal:
    """MockTransport 핸들러. 요청을 기록하고, 달/쪽수에 맞는 가짜 XML을 돌려준다."""

    def __init__(self, rows=APT_ROWS, lawd="11440", tag="aptNm", expect_key=FAKE_KEY):
        self.rows, self.lawd, self.tag, self.expect_key = rows, lawd, tag, expect_key
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        q = request.url.params
        if q.get("serviceKey") != self.expect_key:
            return httpx.Response(200, text=(
                "<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
                "<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg>"
                "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"))
        rows = rows_for_month(self.rows, q["DEAL_YMD"]) if q["LAWD_CD"] == self.lawd else []
        return httpx.Response(200, text=response_xml(
            rows, int(q["pageNo"]), int(q["numOfRows"]), self.tag))

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))

    @property
    def months_requested(self) -> set[str]:
        return {r.url.params["DEAL_YMD"] for r in self.requests}
