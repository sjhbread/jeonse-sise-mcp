"""시군구(법정동 앞 5자리, LAWD_CD) 코드표 검색.

코드표는 data/sigungu.csv 에 들어 있다(출처와 교차 확인 결과는 README 참고).
같은 입력이면 항상 같은 순서의 결과를 돌려주도록, 점수 -> 코드 순으로 정렬한다.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import safe_text

DATA_FILE = Path(__file__).resolve().parent / "data" / "sigungu.csv"
MAX_CANDIDATES = 5

# 사용자가 줄여 쓰는 시도 이름. (시도 정식 이름 -> 별칭)
SIDO_ALIASES: dict[str, tuple[str, ...]] = {
    "서울특별시": ("서울", "서울시"),
    "부산광역시": ("부산", "부산시"),
    "대구광역시": ("대구", "대구시"),
    "인천광역시": ("인천", "인천시"),
    "대전광역시": ("대전", "대전시"),
    "울산광역시": ("울산", "울산시"),
    "세종특별자치시": ("세종", "세종시"),
    "경기도": ("경기",),
    "충청북도": ("충북",),
    "충청남도": ("충남",),
    "경상북도": ("경북",),
    "경상남도": ("경남",),
    "제주특별자치도": ("제주", "제주도"),
    "강원특별자치도": ("강원", "강원도"),
    "전북특별자치도": ("전북", "전라북도"),
    # 2026년 광주광역시 + 전라남도 통합. 별칭은 _words() 에서 코드별로 나눠 붙인다.
    "전남광주통합특별시": ("전남광주", "전남광주통합"),
}
# 통합 전 광주광역시였던 5개 구. 나머지 시군은 옛 전라남도였다.
GWANGJU_GU = {"12210", "12240", "12270", "12300", "12330"}

QUERY_MAX = 30
NOTE = "LAWD_CD는 법정동코드 앞 5자리(시군구)입니다. 같은 이름의 후보가 여러 개일 수 있습니다."
NO_MATCH_HINT = (
    "일치하는 시군구가 없습니다. 검색어는 '서울 마포구', '수원시 영통구'처럼 시도+시군구 형태를 받습니다. "
    "2026년 행정구역 개편으로 이름이 바뀐 곳(인천 중구/동구/서구, 광주·전남 통합, 화성·부천 일반구 등)은 "
    "새 이름으로만 검색됩니다."
)


@dataclass(frozen=True)
class Sigungu:
    lawd_cd: str
    name: str
    sido: str
    has_children: bool


@lru_cache(maxsize=1)
def load_table() -> tuple[Sigungu, ...]:
    with DATA_FILE.open(encoding="utf-8", newline="") as f:
        rows = [
            Sigungu(r["lawd_cd"], r["name"], r["sido"], r["has_children"] == "Y")
            for r in csv.DictReader(f)
        ]
    return tuple(sorted(rows, key=lambda s: s.lawd_cd))


def by_code(lawd_cd: str) -> Sigungu | None:
    for s in load_table():
        if s.lawd_cd == lawd_cd:
            return s
    return None


def children_of(parent: Sigungu) -> list[Sigungu]:
    prefix = parent.name + " "
    return [s for s in load_table() if s.name.startswith(prefix)]


def _words(s: Sigungu) -> list[str]:
    words = s.name.split()
    words.extend(SIDO_ALIASES.get(s.sido, ()))
    if s.sido == "전남광주통합특별시":
        words.extend(("광주", "광주광역시") if s.lawd_cd in GWANGJU_GU else ("전남", "전라남도"))
    return words


def _score(tokens: list[str], s: Sigungu) -> int | None:
    """모든 토큰이 이름(또는 시도 별칭)에 들어 있어야 한다. 아니면 None."""
    words = _words(s)
    hay = " ".join(words)
    total = 0
    for tok in tokens:
        if tok not in hay:
            return None
        if tok in words:
            total += 3
        elif any(w.startswith(tok) for w in words):
            total += 2
        else:
            total += 1
    return total


def search(query: str) -> dict[str, Any]:
    if not str(query or "").strip():
        return {
            "ok": False,
            "error_code": "INVALID_INPUT",
            "error": "지역 이름이 비어 있습니다. 예: '마포구', '수원시 영통구'",
        }
    checked = safe_text.valid_input(query, QUERY_MAX)
    if checked is None:  # 입력 글자는 결과에 다시 싣지 않는다
        return {
            "ok": False,
            "error_code": "INVALID_INPUT",
            "error": f"지역 이름 형식 오류: 한글·영문·숫자 {QUERY_MAX}자 이내만 받습니다.",
        }
    query = checked

    tokens = query.split()
    nospace = "".join(tokens)
    table = load_table()

    scored: dict[str, tuple[int, Sigungu]] = {}
    for s in table:
        score = _score(tokens, s)
        if score is None:
            # 띄어쓰기 없이 붙여 쓴 입력("수원시영통구")도 허용
            hay = "".join(_words(s))
            if nospace in hay:
                score = 1
        if score is not None:
            scored[s.lawd_cd] = (score, s)

    # 구가 있는 시(수원시 등)는 그 자체로 조회가 안 되므로 구 목록으로 바꿔 준다.
    final: dict[str, tuple[int, Sigungu]] = {}
    for code, (score, s) in scored.items():
        if s.has_children:
            for child in children_of(s):
                if child.lawd_cd not in final or final[child.lawd_cd][0] < score:
                    final[child.lawd_cd] = (score, child)
        elif code not in final or final[code][0] < score:
            final[code] = (score, s)

    ranked = sorted(final.values(), key=lambda x: (-x[0], x[1].lawd_cd))
    total = len(ranked)
    picked = ranked[:MAX_CANDIDATES]

    result: dict[str, Any] = {
        "ok": True,
        "query": query,
        "count": len(picked),
        "total_matches": total,
        "truncated": total > len(picked),
        "candidates": [{"lawd_cd": s.lawd_cd, "name": s.name} for _, s in picked],
        "note": NOTE,
    }
    if total == 0:
        result["message"] = NO_MATCH_HINT
    elif total > len(picked):
        result["message"] = (
            f"일치하는 곳이 {total}곳이라 상위 {len(picked)}곳만 보여 줍니다. "
            "시도 이름이 함께 있으면 후보가 줄어듭니다."
        )
    return result
