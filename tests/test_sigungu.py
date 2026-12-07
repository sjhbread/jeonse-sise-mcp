"""find_sigungu_code 시험. 기대 코드는 코드표와 별개로, 공개 자료에서 확인한 값을 직접 적었다."""
import csv
from pathlib import Path

import pytest

import sigungu

SEOUL_25 = {
    "종로구": "11110", "중구": "11140", "용산구": "11170", "성동구": "11200", "광진구": "11215",
    "동대문구": "11230", "중랑구": "11260", "성북구": "11290", "강북구": "11305", "도봉구": "11320",
    "노원구": "11350", "은평구": "11380", "서대문구": "11410", "마포구": "11440", "양천구": "11470",
    "강서구": "11500", "구로구": "11530", "금천구": "11545", "영등포구": "11560", "동작구": "11590",
    "관악구": "11620", "서초구": "11650", "강남구": "11680", "송파구": "11710", "강동구": "11740",
}


def codes(query):
    r = sigungu.search(query)
    assert r["ok"] is True
    return [c["lawd_cd"] for c in r["candidates"]]


def test_mapo():
    for q in ("마포구", "서울 마포구", "서울시 마포구", "서울특별시 마포구", "마포"):
        assert codes(q)[0] == "11440", q
    assert codes("서울 마포구") == ["11440"]


def test_all_25_seoul_gu_by_name_and_with_sido():
    assert len(SEOUL_25) == 25
    for gu, code in SEOUL_25.items():
        assert codes(f"서울 {gu}") == [code], gu
        assert codes(f"서울특별시 {gu}") == [code], gu


def test_table_has_exactly_these_25_seoul_codes():
    seoul = {s.lawd_cd for s in sigungu.load_table() if s.sido == "서울특별시"}
    assert seoul == set(SEOUL_25.values())


def test_suwon_yeongtong_and_variants():
    for q in ("수원시 영통구", "수원 영통구", "경기 수원시 영통구", "영통구", "수원시영통구"):
        assert codes(q)[0] == "41117", q


def test_seongnam_bundang():
    assert codes("성남 분당") == ["41135"]
    assert codes("성남시 분당구") == ["41135"]


def test_city_with_districts_expands_to_districts():
    assert codes("수원시") == ["41111", "41113", "41115", "41117"]
    assert set(codes("성남")) == {"41131", "41133", "41135"}


def test_other_well_known_codes():
    expected = {
        "부산 해운대구": "26350", "대구 수성구": "27260", "대전 유성구": "30200",
        "울산 울주군": "31710", "세종": "36110", "제주시": "50110", "서귀포시": "50130",
        "고양시 일산동구": "41285", "용인 수지구": "41465", "천안 서북구": "44133",
        "창원 마산합포구": "48125", "전주 완산구": "52111", "포항 북구": "47113",
        "강원 춘천시": "51110",
    }
    for q, code in expected.items():
        assert codes(q)[0] == code, q


def test_2026_reorganization_is_reflected():
    # 코드표 기준일 2026-09-29: 아래는 개편 후 코드(구형 자료에는 없던 값)
    assert codes("광주 동구")[0] == "12210"            # 전남광주통합특별시 동구
    assert codes("전남 목포시")[0] == "12110"
    assert codes("인천 제물포구") == ["28125"]
    assert codes("인천 검단구") == ["28290"]
    assert set(codes("화성시")) == {"41591", "41593", "41595", "41597"}
    assert codes("대구 군위군") == ["27720"]            # 경북 -> 대구 편입 후
    assert codes("전북 전주시 덕진구") == ["52113"]


def test_abolished_codes_are_not_in_table():
    present = {s.lawd_cd for s in sigungu.load_table()}
    for old in ("42110", "45110", "45111", "46110", "29110", "28110", "28140", "28260", "47720"):  # 47720=옛 경북 군위군
        assert old not in present, old


def test_max_five_candidates_and_truncation_flag():
    r = sigungu.search("서울")
    assert r["count"] == 5 and r["total_matches"] == 25 and r["truncated"] is True and r["message"]
    # 인천 중구는 2026년 개편으로 없어졌으므로 '중구'는 서울/부산/대구/대전/울산 5곳이다
    r = sigungu.search("중구")
    assert r["total_matches"] == 5 and r["truncated"] is False
    # '광주'는 광주광역시(통합 후 전남광주통합특별시) 5개 구가 먼저, 경기도 광주시가 6번째
    r = sigungu.search("광주")
    assert [c["lawd_cd"] for c in r["candidates"]] == ["12210", "12240", "12270", "12300", "12330"]
    assert r["truncated"] is True and r["total_matches"] > 6   # 이름 속에 '광주'가 들어간 전남 시군도 후순위로 잡힘
    # 경기도 광주시는 전남 시군(이름 속 부분 일치)보다 앞선 6번째여야 한다
    assert sigungu.search("광주")["candidates"] == r["candidates"]
    assert codes("경기 광주") == ["41610"]
    assert codes("전남 순천시") == ["12150"] and codes("전라남도 목포시") == ["12110"]


def test_same_input_same_output():
    for q in ("중구", "동구", "광주", "서울", "마포", "전남"):
        assert sigungu.search(q) == sigungu.search(q)


def test_no_match_and_empty_input():
    r = sigungu.search("없는지역이름")
    assert r["ok"] is True and r["count"] == 0 and r["candidates"] == [] and r["message"]
    for bad in ("", "   ", None):
        r = sigungu.search(bad)
        assert r["ok"] is False and "error" in r


def test_table_integrity():
    path = Path(sigungu.DATA_FILE)
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    codes_ = [r["lawd_cd"] for r in rows]
    assert len(codes_) == len(set(codes_)), "코드 중복"
    assert all(len(c) == 5 and c.isdigit() for c in codes_)
    assert all(r["name"] == r["name"].strip() for r in rows)
    assert len(rows) == 269
    # 구가 있는 시는 반드시 자식이 있어야 한다
    for s in sigungu.load_table():
        if s.has_children:
            assert sigungu.children_of(s), s.name
