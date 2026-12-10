"""서버 껍데기 시험: 도구 목록/설명, /mcp 경로, 선택 인증, 헬스체크, 포트. 모두 오프라인."""
import json

import httpx
import pytest

import server
import trades
from fake_portal import FAKE_KEY, Portal

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


class Running:
    """메모리 안에서 서버 앱을 띄운다(실제 네트워크 포트는 열지 않는다)."""

    def __init__(self):
        self.app = server.create_app()

    async def __aenter__(self):
        inner = self.app.app
        self._life = inner.router.lifespan_context(inner)
        await self._life.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        return self.client

    async def __aexit__(self, *exc):
        await self.client.aclose()
        await self._life.__aexit__(*exc)


async def rpc(client, method, params=None, headers=None, path="/mcp", id_=1):
    body = {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}
    return await client.post(path, json=body, headers={**HEADERS, **(headers or {})})


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("DATA_GO_KR_KEY", FAKE_KEY)


async def test_lists_two_korean_tools_at_mcp_path():
    async with Running() as c:
        r = await rpc(c, "tools/list")
        assert r.status_code == 200
        tools = {t["name"]: t for t in r.json()["result"]["tools"]}
        assert set(tools) == {"find_sigungu_code", "get_recent_trades"}
        for t in tools.values():
            assert any("가" <= ch <= "힣" for ch in t["description"]), "설명은 한국어여야 함"
        props = tools["get_recent_trades"]["inputSchema"]["properties"]
        assert set(props) == {"lawd_cd", "property_type", "name", "area_min", "area_max", "months"}
        assert tools["get_recent_trades"]["inputSchema"]["required"] == ["lawd_cd", "property_type"]


async def test_tool_definitions_are_identical_across_instances():
    """빌더는 릴리스 때 도구 정의를 고정하고, 다르면 호출을 막는다 -> 매번 같아야 한다."""
    async def snapshot():
        async with Running() as c:
            return (await rpc(c, "tools/list")).json()["result"]
    assert json.dumps(await snapshot(), sort_keys=True) == json.dumps(await snapshot(), sort_keys=True)


async def test_wrong_path_is_404():
    async with Running() as c:
        assert (await rpc(c, "tools/list", path="/sse")).status_code == 404


async def test_call_find_sigungu_code_over_http():
    async with Running() as c:
        r = await rpc(c, "tools/call", {"name": "find_sigungu_code", "arguments": {"name": "서울 마포구"}})
        res = r.json()["result"]
        assert res["isError"] is False
        data = res["structuredContent"]
        assert data["candidates"][0]["lawd_cd"] == "11440"


async def test_call_get_recent_trades_over_http(monkeypatch):
    portal = Portal()
    monkeypatch.setattr(trades, "make_client", portal.client)
    async with Running() as c:
        r = await rpc(c, "tools/call", {"name": "get_recent_trades", "arguments": {
            "lawd_cd": "11440", "property_type": "apt", "name": "단지A"}})
        data = r.json()["result"]["structuredContent"]
        assert data["ok"] is True and data["count"] >= 1
        assert FAKE_KEY not in r.text


async def test_failure_over_http_is_a_normal_result_not_an_error(monkeypatch):
    monkeypatch.delenv("DATA_GO_KR_KEY")
    async with Running() as c:
        r = await rpc(c, "tools/call", {"name": "get_recent_trades", "arguments": {
            "lawd_cd": "11440", "property_type": "apt"}})
        res = r.json()["result"]
        assert res["isError"] is False
        assert res["structuredContent"]["ok"] is False
        assert res["structuredContent"]["error_code"] == "NO_KEY"
        assert "fallback" not in res["structuredContent"]


# ------------------------------------------------------------ 선택 인증

async def test_no_auth_when_token_not_set():
    async with Running() as c:
        assert (await rpc(c, "tools/list")).status_code == 200


async def test_auth_when_token_set(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token-123")
    async with Running() as c:
        assert (await rpc(c, "tools/list")).status_code == 401
        assert (await rpc(c, "tools/list", headers={"x-api-key": "wrong"})).status_code == 401
        assert (await rpc(c, "tools/list", headers={"Authorization": "Bearer wrong"})).status_code == 401
        assert (await rpc(c, "tools/list", headers={"Authorization": "Basic test-token-123"})).status_code == 401
        assert (await rpc(c, "tools/list", headers={"x-api-key": "test-token-123"})).status_code == 200
        assert (await rpc(c, "tools/list", headers={"X-API-Key": "test-token-123"})).status_code == 200
        assert (await rpc(c, "tools/list", headers={"Authorization": "Bearer test-token-123"})).status_code == 200
        assert (await rpc(c, "tools/list", headers={"Authorization": "bearer test-token-123"})).status_code == 200
        r = await rpc(c, "tools/list")
        assert "test-token-123" not in r.text


async def test_healthz_is_open_even_with_token(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token-123")
    async with Running() as c:
        r = await c.get("/healthz")
        assert r.status_code == 200 and r.text == "ok"


async def test_external_host_header_is_accepted():
    """0.0.0.0 로 열면 컨테이너 밖 호스트 이름(예: 빌더가 붙인 도메인)으로 와도 거부하지 않는다."""
    async with Running() as c:
        r = await rpc(c, "tools/list", headers={"Host": "my-sise.example.com"})
        assert r.status_code == 200


def test_port_env_priority(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    assert server.get_port() == 8000
    monkeypatch.setenv("PORT", "9123")
    assert server.get_port() == 9123
    for bad in ("abc", "0", "70000", ""):
        monkeypatch.setenv("PORT", bad)
        assert server.get_port() == 8000
