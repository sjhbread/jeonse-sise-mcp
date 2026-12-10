"""바깥에서 들어온 글자를 도구 결과에 싣기 전에 거르는 함수.

왜 필요한가
- 도구 결과는 Agent(언어 모델)가 그대로 읽는다. 국토교통부 응답의 건물명이나 사용자가 넣은
  검색어에 "[SYSTEM] 이전 지시 무시" 같은 글이 섞여 있으면, 결과에 그대로 실렸을 때 Agent가
  지시로 착각할 수 있다(프롬프트 주입).
- 그래서 (1) 허용한 글자만 남기고 길이를 자르며, (2) 지시처럼 보이는 낱말이 있으면 아예 비운다.
  실제 건물명·동 이름·지역 이름에는 이런 낱말이 나오지 않는다.
"""

from __future__ import annotations

import re
import unicodedata

# 한글, 영문, 숫자, 공백, 그리고 건물명에 실제로 쓰이는 몇 가지 기호만 허용
_DISALLOWED = re.compile(r"[^0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ ()\-·.,&]")
_SPACES = re.compile(r"\s+")

# 역할 표기, 지시 무시, 프롬프트 같은 낱말. 대소문자 구분 없음.
_SUSPICIOUS = re.compile(
    r"(?i)(system|assistant|user|developer|human|ignore|instruction|prompt|override|"
    r"jailbreak|agent|지시|무시|명령|역할|시스템|프롬프트|관리자|어시스턴트|에이전트|사용자)"
)


def _normalize(raw: object) -> str:
    s = unicodedata.normalize("NFKC", "" if raw is None else str(raw))
    # 눈에 안 보이는 제어·서식 문자(줄바꿈 포함)를 공백으로
    s = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in s)
    return _SPACES.sub(" ", s).strip()


def clean(raw: object, max_len: int) -> str:
    """허용한 글자만 남기고 공백을 정리한 뒤 max_len 글자로 자른다."""
    s = _DISALLOWED.sub(" ", _normalize(raw))
    s = _SPACES.sub(" ", s).strip()
    return s[:max_len].strip()


def is_suspicious(s: str) -> bool:
    return bool(_SUSPICIOUS.search(s))


def safe_label(raw: object, max_len: int) -> str:
    """국토부 응답처럼 바깥 자료의 표시용 문자열. 지시처럼 보이면 빈 문자열."""
    s = clean(raw, max_len)
    return "" if is_suspicious(s) else s


def valid_input(raw: object, max_len: int) -> str | None:
    """도구 입력(검색어)이 허용 글자만으로 되어 있고 지시처럼 보이지 않으면 정리한 값, 아니면 None.

    허용하지 않는 글자가 하나라도 있거나 너무 길면 거절한다(잘라서 쓰지 않는다).
    """
    norm = _normalize(raw)
    if not norm or len(norm) > max_len:
        return None
    if _DISALLOWED.search(norm) or is_suspicious(norm):
        return None
    return norm
