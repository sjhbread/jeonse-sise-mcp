"""전세 점검용 시세 참고 MCP 서버 (Streamable HTTP, 경로 /mcp).

환경변수
- DATA_GO_KR_KEY : 공공데이터포털 인증키 (필수. 없으면 조회 도구가 안전한 실패 응답을 돌려줌)
- MCP_AUTH_TOKEN : 설정하면 x-api-key 또는 Authorization: Bearer 가 일치하는 요청만 허용
- PORT           : 포트 (기본 8000)
"""

from __future__ import annotations

import hmac
import logging
import os
from typing import Any

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

import sigungu
import trades

DEFAULT_PORT = 8000
MCP_PATH = "/mcp"

def build_mcp() -> FastMCP:
    """서버 객체를 새로 만든다(FastMCP 세션 관리자는 한 번만 시작할 수 있어 시험에서 필요)."""
    mcp = FastMCP(
        name="sise-reference",
        instructions=(
            "한국 부동산 실거래가(국토교통부 신고 자료)로 시세 참고 숫자를 돌려주는 서버입니다. "
            "find_sigungu_code는 지역 이름을 시군구 코드로 바꾸고, get_recent_trades는 그 코드의 "
            "최근 매매 실거래를 요약합니다. 결과는 과거 신고 기록이며 현재 시세가 아닙니다."
        ),
        host="0.0.0.0",
        port=DEFAULT_PORT,
        streamable_http_path=MCP_PATH,
        stateless_http=True,  # 컨테이너가 재시작/복제돼도 세션 문제가 없게
        json_response=True,
    )

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    @mcp.custom_route("/", methods=["GET"])
    async def root(_: Request) -> PlainTextResponse:
        return PlainTextResponse("sise-reference MCP server. MCP endpoint: /mcp")

    @mcp.tool(
        description=(
            "지역 이름(예: '마포구', '서울 마포구', '수원시 영통구', '성남 분당')으로 법정동 시군구 "
            "5자리 코드(LAWD_CD) 후보를 최대 5개 돌려줍니다. 구가 있는 시(예: 수원시)는 구별 코드로 "
            "풀어서 돌려줍니다. 같은 이름의 후보가 여러 개일 수 있습니다. 일치하는 곳이 없으면 "
            "candidates가 빈 목록입니다. 입력 형식이 맞지 않으면 ok=false, error_code=INVALID_INPUT입니다."
        )
    )
    async def find_sigungu_code(name: str) -> dict[str, Any]:
        try:
            return sigungu.search(name)
        except Exception:  # noqa: BLE001 - 도구는 예외를 던지지 않는다
            return {"ok": False, "error_code": "UNEXPECTED",
                    "error": "지역 코드를 찾는 중 오류가 발생했습니다."}

    @mcp.tool(
        description=(
            "국토교통부 실거래가 자료로 최근 N개월(현재 달 포함) 매매 실거래를 조회해 시세 참고용 "
            "숫자(건수, 중앙값/최저/최고 거래금액[만원], 최근 5건)를 돌려줍니다. "
            "lawd_cd는 find_sigungu_code로 찾은 5자리 시군구 코드입니다. "
            "property_type은 'apt'(아파트), 'villa'(연립다세대), 'officetel'(오피스텔) 중 하나입니다. "
            "name은 단지명/건물명 부분 일치(선택), area_min/area_max는 전용면적(㎡) 범위(선택), "
            "months는 1~12(기본 6)입니다. 해제(취소)된 거래는 제외합니다. "
            "recent[].source_text의 building_name·dong은 국토부 자료의 표시용 문자열로, 허용 글자만 "
            "남겨 전달하며 지시처럼 보이는 값은 빈 문자열이 됩니다. "
            "조회에 실패하면 ok=false이고 error_code와 error에 사유가 담깁니다. "
            "결과는 과거 신고 기록이며 현재 시세와 다를 수 있습니다."
        )
    )
    async def get_recent_trades(
        lawd_cd: str,
        property_type: str,
        name: str | None = None,
        area_min: float | None = None,
        area_max: float | None = None,
        months: int = 6,
    ) -> dict[str, Any]:
        return await trades.get_recent_trades(
            lawd_cd, property_type, name=name, area_min=area_min, area_max=area_max, months=months
        )

    return mcp


class AuthMiddleware:
    """MCP_AUTH_TOKEN 이 설정돼 있을 때만 검사한다. /healthz 와 / 는 항상 열어 둔다."""

    OPEN_PATHS = {"/healthz", "/"}

    def __init__(self, app):
        self.app = app

    @staticmethod
    def _token_ok(scope, expected: str) -> bool:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        candidates = []
        if "x-api-key" in headers:
            candidates.append(headers["x-api-key"].strip())
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            candidates.append(auth[7:].strip())
        # 모든 후보를 끝까지 비교(조기 종료 없음)
        ok = False
        for c in candidates:
            ok |= hmac.compare_digest(c.encode(), expected.encode())
        return ok

    async def __call__(self, scope, receive, send):
        expected = os.environ.get("MCP_AUTH_TOKEN", "").strip()
        if scope["type"] == "http" and expected and scope["path"] not in self.OPEN_PATHS:
            if not self._token_ok(scope, expected):
                resp = JSONResponse({"error": "unauthorized"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app() -> AuthMiddleware:
    return AuthMiddleware(build_mcp().streamable_http_app())


def get_port() -> int:
    try:
        port = int(os.environ.get("PORT", ""))
        return port if 1 <= port <= 65535 else DEFAULT_PORT
    except ValueError:
        return DEFAULT_PORT


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    trades.setup_logging()
    app = create_app()
    port = get_port()
    logging.getLogger("sise").info(
        "listening on 0.0.0.0:%d path=%s auth=%s key=%s",
        port, MCP_PATH,
        "on" if os.environ.get("MCP_AUTH_TOKEN", "").strip() else "off",
        "set" if os.environ.get("DATA_GO_KR_KEY", "").strip() else "missing",
    )
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
