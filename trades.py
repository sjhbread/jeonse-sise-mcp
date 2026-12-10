"""국토교통부 실거래가 API(공공데이터포털) 조회와 집계.

원칙
- 같은 입력 + 같은 응답이면 항상 같은 출력(정렬 기준을 끝까지 정한다).
- 실패는 예외로 던지지 않고 ok=False 로 돌려준다. 일부 달만 성공했을 때 일부 숫자를
  내보내면 오해를 부르므로, 한 달이라도 실패하면 전체를 실패로 처리한다.
- serviceKey 값은 로그, 오류 문장, 응답 어디에도 나오지 않게 가린다.
- 바깥 글자(국토부 응답의 건물명·동 이름, 포털 오류 문장, 도구 입력)는 safe_text 로 거르거나
  아예 싣지 않는다. 결과 문장은 사실만 적고 Agent에게 하는 지시는 넣지 않는다.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, unquote

import httpx

import safe_text
import sigungu

log = logging.getLogger("sise")

BASE_URL = "https://apis.data.go.kr/1613000"
REQUEST_TIMEOUT = 10.0  # 요청 한 번당 최대 대기(초)
PAGE_SIZE = 1000
MAX_PAGES_PER_MONTH = 100
MAX_PARALLEL_MONTHS = 4
KST = timezone(timedelta(hours=9))

NOTE = "실거래가는 신고된 과거 거래 기록이며 현재 시세와 다를 수 있음. 해제된 거래가 포함될 수 있음."
OK_CODES = {"000", "00"}  # 신 게이트웨이는 000, 구형 응답은 00
NAME_MAX = 40  # 건물명 검색어·표시 최대 글자 수
DONG_MAX = 20
# 포털 게이트웨이 오류 번호 -> 우리가 정한 설명(포털이 보낸 문장은 싣지 않는다)
PORTAL_CODES = {
    "1": "어플리케이션 오류", "12": "해당 오픈API 서비스 없음", "20": "서비스 접근 거부",
    "22": "서비스 요청 제한 횟수 초과", "30": "등록되지 않은 서비스키", "31": "기한 만료된 서비스키",
    "32": "등록되지 않은 IP", "99": "기타 오류",
}

# property_type -> (엔드포인트 경로, 한글 이름, 건물명 태그)
PROPERTY_TYPES: dict[str, tuple[str, str, str]] = {
    "apt": ("RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade", "아파트", "aptNm"),
    "villa": ("RTMSDataSvcRHTrade2/getRTMSDataSvcRHTrade2", "연립다세대", "mhouseNm"),
    "officetel": ("RTMSDataSvcOffiTrade/getRTMSDataSvcOffiTrade", "오피스텔", "offiNm"),
}
AREA_TAGS = ("excluUseAr", "exclUseAr")


class SiseError(Exception):
    """사용자에게 한 줄로 보여 줄 수 있는 오류. 메시지에는 키도, 바깥 글자도 들어가면 안 된다."""

    def __init__(self, message: str, code: str = "UPSTREAM_ERROR"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- 키 가리기

def normalize_key(raw: str) -> str:
    """포털의 'Encoding 키'(%가 들어 있음)와 'Decoding 키' 둘 다 받아 Decoding 형태로 통일."""
    raw = raw.strip()
    return unquote(raw) if "%" in raw else raw


def mask(text: str, key: str | None = None) -> str:
    if key is None:
        key = os.environ.get("DATA_GO_KR_KEY", "")
    text = re.sub(r"(?i)(servicekey=)[^&\s\"']+", r"\1***", text)
    if key:
        for variant in {key, normalize_key(key), quote(normalize_key(key), safe=""),
                        quote(normalize_key(key))}:
            if variant:
                text = text.replace(variant, "***")
    return text


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = mask(record.getMessage())
            record.args = ()
        except Exception:  # noqa: BLE001 - 로깅 때문에 죽지 않게
            pass
        return True


def setup_logging() -> None:
    """httpx 는 요청 URL(serviceKey 포함)을 INFO 로 찍는다. 끄고, 나머지 로그엔 가림 필터를 단다."""
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root = logging.getLogger()
    if not any(isinstance(f, _RedactFilter) for f in root.filters):
        root.addFilter(_RedactFilter())
        for h in root.handlers:
            h.addFilter(_RedactFilter())


# ---------------------------------------------------------------- 응답 해석

def _text(el: ET.Element | None) -> str:
    return (el.text or "").strip() if el is not None else ""


def parse_response(xml_text: str) -> tuple[list[dict[str, str]], int | None]:
    """(item 목록, totalCount) 를 돌려준다. 오류 응답이면 SiseError."""
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        raise SiseError("국토교통부 API 응답(XML)을 해석하지 못했습니다.", "PARSE_ERROR") from None

    # 게이트웨이(키 오류, 호출 한도 등)가 돌려주는 형식
    if root.tag == "OpenAPI_ServiceResponse":
        code = re.sub(r"\D", "", _text(root.find(".//returnReasonCode")))[:4] or "?"
        known = PORTAL_CODES.get(code)
        raise SiseError(f"공공데이터포털 오류(코드 {code}" + (f": {known})" if known else ")"))

    if root.tag != "response":
        raise SiseError("국토교통부 API 응답 형식이 예상과 다릅니다.", "PARSE_ERROR")

    code = _text(root.find("./header/resultCode"))
    if code not in OK_CODES:
        shown = re.sub(r"\D", "", code)[:4] or "없음"
        raise SiseError(f"국토교통부 API 오류코드 {shown}")

    items = []
    for item in root.findall("./body/items/item"):
        items.append({child.tag: (child.text or "").strip() for child in item})
    total_raw = _text(root.find("./body/totalCount"))
    total = int(total_raw) if total_raw.isdigit() else None
    return items, total


# ---------------------------------------------------------------- 호출

def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=False)


async def _get(client: httpx.AsyncClient, url: str, params: dict[str, Any], key: str) -> str:
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            resp = await client.get(url, params=params, timeout=REQUEST_TIMEOUT)
    except (TimeoutError, httpx.TimeoutException):
        raise SiseError(f"국토교통부 API가 {REQUEST_TIMEOUT:g}초 안에 응답하지 않았습니다.", "TIMEOUT") from None
    except httpx.HTTPError:
        raise SiseError("국토교통부 API에 연결하지 못했습니다.", "NETWORK_ERROR") from None

    if resp.status_code != 200:
        try:  # 오류 본문이 XML 이면 더 구체적인 사유를 쓴다
            parse_response(resp.text)
        except SiseError as e:
            if "해석하지 못했습니다" not in str(e) and "형식이 예상과" not in str(e):
                raise
        raise SiseError(f"국토교통부 API가 오류를 돌려줬습니다(HTTP {resp.status_code}).")
    return resp.text


async def _fetch_month(
    client: httpx.AsyncClient, ptype: str, lawd_cd: str, ym: str, key: str
) -> list[dict[str, str]]:
    url = f"{BASE_URL}/{PROPERTY_TYPES[ptype][0]}"
    collected: list[dict[str, str]] = []
    for page in range(1, MAX_PAGES_PER_MONTH + 1):
        params = {
            "serviceKey": key,
            "LAWD_CD": lawd_cd,
            "DEAL_YMD": ym,
            "pageNo": page,
            "numOfRows": PAGE_SIZE,
        }
        items, total = parse_response(await _get(client, url, params, key))
        collected.extend(items)
        if not items or total is None or len(collected) >= total:
            return collected
    raise SiseError(f"{ym} 거래가 너무 많아 끝까지 읽지 못했습니다.")


# ---------------------------------------------------------------- 집계

@dataclass(frozen=True)
class Trade:
    day: date
    amount: int  # 만원
    name: str
    dong: str
    area: float | None
    floor: int | None
    build_year: int | None


def _to_int(s: str) -> int | None:
    s = s.replace(",", "").strip()
    return int(s) if s.isdigit() else None


def to_trade(item: dict[str, str], ptype: str) -> Trade | None:
    """해제(취소) 거래면 None. 필수 값이 이상하면 SiseError."""
    if item.get("cdealType", "").strip() or item.get("cdealDay", "").strip():
        return None
    amount = _to_int(item.get("dealAmount", ""))
    y, m, d = (_to_int(item.get(k, "")) for k in ("dealYear", "dealMonth", "dealDay"))
    if amount is None or y is None or m is None or d is None:
        raise SiseError("거래 항목의 금액이나 계약일 형식이 예상과 다릅니다.", "PARSE_ERROR")
    try:
        day = date(y, m, d)
    except ValueError:
        raise SiseError("거래 항목의 계약일이 올바르지 않습니다.", "PARSE_ERROR") from None
    area = None
    for tag in AREA_TAGS:
        raw = item.get(tag, "").strip()
        if raw:
            try:
                area = float(raw)
            except ValueError:
                raise SiseError("거래 항목의 전용면적 형식이 예상과 다릅니다.", "PARSE_ERROR") from None
            break
    return Trade(
        day=day,
        amount=amount,
        name=safe_text.safe_label(item.get(PROPERTY_TYPES[ptype][2], ""), NAME_MAX),
        dong=safe_text.safe_label(item.get("umdNm", ""), DONG_MAX),
        area=area,
        floor=_to_int(item.get("floor", "")),
        build_year=_to_int(item.get("buildYear", "")),
    )


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).casefold()


def median_int(sorted_amounts: list[int]) -> int:
    n = len(sorted_amounts)
    mid = n // 2
    if n % 2:
        return sorted_amounts[mid]
    return (sorted_amounts[mid - 1] + sorted_amounts[mid]) // 2  # 짝수면 가운데 둘의 평균, 내림


def recent_sort_key(t: Trade) -> tuple:
    # 계약일 내림차순 -> 금액 내림차순 -> (완전히 같을 때도 순서가 흔들리지 않게) 나머지 값
    return (-t.day.toordinal(), -t.amount, t.name, t.dong,
            t.area if t.area is not None else -1.0, t.floor if t.floor is not None else -1)


def month_list(today: date, months: int) -> list[str]:
    """오래된 달 -> 현재 달 순서의 YYYYMM 목록(현재 달 포함)."""
    out = []
    y, m = today.year, today.month
    for _ in range(months):
        out.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


def _fmt_num(v: float) -> str:
    return f"{v:g}"


def _summary(label: str, lawd_cd: str, name: str | None, area_min: float | None,
             area_max: float | None, months: int, first: str, last: str) -> str:
    region = sigungu.by_code(lawd_cd)
    parts = [f"{region.name if region else lawd_cd}({lawd_cd}) {label}"]
    if name:
        parts.append(f"건물명에 '{name}' 포함")
    if area_min is not None or area_max is not None:
        lo = _fmt_num(area_min) if area_min is not None else ""
        hi = _fmt_num(area_max) if area_max is not None else ""
        parts.append(f"전용면적 {lo}~{hi}㎡")
    parts.append(f"최근 {months}개월({first[:4]}-{first[4:]}~{last[:4]}-{last[4:]})")
    return ", ".join(parts)


def failure(msg: str, code: str) -> dict[str, Any]:
    return {"ok": False, "error_code": code, "error": mask(msg)}


# ---------------------------------------------------------------- 진입점

async def get_recent_trades(
    lawd_cd: str,
    property_type: str,
    name: str | None = None,
    area_min: float | None = None,
    area_max: float | None = None,
    months: int = 6,
    *,
    client: httpx.AsyncClient | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    try:
        return await _run(lawd_cd, property_type, name, area_min, area_max, months, client, today)
    except SiseError as e:
        log.warning("조회 실패: %s", e)
        return failure(str(e), e.code)
    except Exception as e:  # noqa: BLE001 - 어떤 경우에도 예외를 밖으로 던지지 않는다
        log.error("예상하지 못한 오류: %s", type(e).__name__)
        return failure("예상하지 못한 오류가 발생해 조회하지 못했습니다.", "UNEXPECTED")


async def _run(lawd_cd, property_type, name, area_min, area_max, months, client, today):
    # ---- 입력 검사(키보다 먼저: 잘못된 입력은 키가 없어도 같은 답이 나가게)
    lawd_cd = str(lawd_cd).strip()
    if not re.fullmatch(r"\d{5}", lawd_cd):
        raise SiseError("lawd_cd 형식 오류: 숫자 5자리 시군구 코드만 받습니다.", "INVALID_INPUT")
    ptype = str(property_type).strip().lower()
    if ptype not in PROPERTY_TYPES:
        raise SiseError("property_type 값 오류: apt(아파트), villa(연립다세대), officetel(오피스텔)만 받습니다.",
                        "INVALID_INPUT")
    try:
        months = int(months)
    except (TypeError, ValueError):
        raise SiseError("months 값 오류: 1~12 사이 정수만 받습니다.", "INVALID_INPUT") from None
    months = max(1, min(12, months))
    if name is not None and str(name).strip():
        checked = safe_text.valid_input(name, NAME_MAX)
        if checked is None:  # 입력 글자는 결과에 다시 싣지 않는다
            raise SiseError(f"name 형식 오류: 건물명은 한글·영문·숫자 {NAME_MAX}자 이내만 받습니다.",
                            "INVALID_INPUT")
        name = checked
    else:
        name = None
    if area_min is not None and area_max is not None and area_min > area_max:
        raise SiseError("area_min이 area_max보다 큽니다.", "INVALID_INPUT")

    region = sigungu.by_code(lawd_cd)
    if region is not None and region.has_children:
        gus = ", ".join(f"{c.name.split()[-1]}={c.lawd_cd}" for c in sigungu.children_of(region))
        raise SiseError(f"{region.name}는 구 단위 코드로만 조회됩니다({gus}).", "INVALID_INPUT")

    key = normalize_key(os.environ.get("DATA_GO_KR_KEY", ""))
    if not key:
        raise SiseError("서버에 DATA_GO_KR_KEY 환경변수가 설정되지 않아 조회할 수 없습니다.", "NO_KEY")

    today = today or datetime.now(KST).date()
    yms = month_list(today, months)
    label = PROPERTY_TYPES[ptype][1]

    own = client is None
    client = client or make_client()
    try:
        sem = asyncio.Semaphore(MAX_PARALLEL_MONTHS)

        async def one(ym: str) -> list[dict[str, str]]:
            async with sem:
                return await _fetch_month(client, ptype, lawd_cd, ym, key)

        results = await asyncio.gather(*(one(ym) for ym in yms), return_exceptions=True)
    finally:
        if own:
            await client.aclose()
    for r in results:  # 앞쪽 달부터 검사해서 어떤 오류가 보고될지도 항상 같게
        if isinstance(r, BaseException):
            raise r

    trades: list[Trade] = []
    for items in results:
        for item in items:
            t = to_trade(item, ptype)
            if t is not None:
                trades.append(t)

    if name:
        needle = _norm(name)
        trades = [t for t in trades if needle in _norm(t.name)]
    if area_min is not None:
        trades = [t for t in trades if t.area is not None and t.area >= area_min]
    if area_max is not None:
        trades = [t for t in trades if t.area is not None and t.area <= area_max]

    summary = _summary(label, lawd_cd, name, area_min, area_max, months, yms[0], yms[-1])
    base: dict[str, Any] = {
        "ok": True,
        "summary": summary,
        "conditions": {
            "lawd_cd": lawd_cd,
            "property_type": ptype,
            "name": name,
            "area_min": area_min,
            "area_max": area_max,
            "months": months,
        },
        "period": {"from": f"{yms[0][:4]}-{yms[0][4:]}", "to": f"{yms[-1][:4]}-{yms[-1][4:]}"},
        "count": len(trades),
    }
    if not trades:
        base.update(
            median_manwon=None, min_manwon=None, max_manwon=None, recent=[],
            message="조건에 맞는 거래가 0건입니다.",
            note=NOTE,
        )
        return base

    amounts = sorted(t.amount for t in trades)
    recent = sorted(trades, key=recent_sort_key)[:5]
    base.update(
        median_manwon=median_int(amounts),
        min_manwon=amounts[0],
        max_manwon=amounts[-1],
        recent=[
            {
                "contract_date": t.day.isoformat(),
                "area_m2": t.area,
                "floor": t.floor,
                "build_year": t.build_year,
                "amount_manwon": t.amount,
                # 국토부 자료의 표시용 문자열(걸러서 전달, 지시처럼 보이면 빈 값)
                "source_text": {"building_name": t.name, "dong": t.dong},
            }
            for t in recent
        ],
        note=NOTE,
    )
    return base
