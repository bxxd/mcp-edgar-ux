"""Tests for stateless Streamable HTTP transport in server_http."""

import asyncio
from typing import Any

import httpx
import pytest

from mcp_edgar_ux.server_http import create_app

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}

INIT_BODY: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}

LIST_TOOLS_BODY: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/list",
    "params": {},
}


@pytest.mark.asyncio
async def test_ping_and_stateless_mcp_requests() -> None:
    """Both initialize and stateless tools/list succeed independently."""
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            ping = await client.get("/ping")
            assert ping.status_code == 200
            assert ping.json() == {"status": "ok"}

            init = await client.post("/mcp/", headers=MCP_HEADERS, json=INIT_BODY)
            assert init.status_code == 200
            init_data = init.json()
            assert init_data["id"] == 1
            assert init_data["result"]["serverInfo"]["name"] == "edgar-ux-mcp"

            # Stateless: tools/list must succeed without a prior initialize on the same session
            tools = await client.post("/mcp/", headers=MCP_HEADERS, json=LIST_TOOLS_BODY)
            assert tools.status_code == 200
            tools_data = tools.json()
            assert tools_data["id"] == 1
            names = {t["name"] for t in tools_data["result"]["tools"]}
            assert {"fetch_filing", "search_filing", "read", "grep"}.issubset(names)


@pytest.mark.asyncio
async def test_concurrent_same_request_id_does_not_hang() -> None:
    """Concurrent POST /mcp/ requests sharing JSON-RPC id=1 do not collide or hang."""
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bodies = [INIT_BODY if i % 2 == 0 else LIST_TOOLS_BODY for i in range(10)]
            responses = await asyncio.wait_for(
                asyncio.gather(
                    *(client.post("/mcp/", headers=MCP_HEADERS, json=body) for body in bodies)
                ),
                timeout=5.0,
            )
            for i, resp in enumerate(responses):
                assert resp.status_code == 200
                data = resp.json()
                assert data["id"] == 1
                if i % 2 == 0:
                    assert data["result"]["serverInfo"]["name"] == "edgar-ux-mcp"
                else:
                    assert "tools" in data["result"]


@pytest.mark.asyncio
async def test_bad_request_does_not_wedge_transport() -> None:
    """A malformed /mcp/ request returns 400 and leaves subsequent calls healthy."""
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bad = await client.post("/mcp/", headers=MCP_HEADERS, content=b"{not-json")
            assert bad.status_code == 400

            good = await client.post("/mcp/", headers=MCP_HEADERS, json=INIT_BODY)
            assert good.status_code == 200
            assert good.json()["result"]["serverInfo"]["name"] == "edgar-ux-mcp"
