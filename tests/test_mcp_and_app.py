"""Integration tests for FastAPI routes and MCP Streamable HTTP tools."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from climate_manager.app import create_app
from climate_manager.config import Settings


def _parse_mcp_response(resp: httpx.Response) -> dict[str, Any]:
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                data = line[5:].strip()
                if data:
                    return json.loads(data)
        raise AssertionError(f"No data line in SSE response: {resp.text}")
    return resp.json()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_health_and_static_frontend() -> None:
    app = create_app(settings=Settings(_env_file=None, climate_providers="mock"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            index = await client.get("/")
            assert index.status_code == 200
            assert "Climate Manager" in index.text

            manifest = await client.get("/floorplans/floorplan-manifest.json")
            assert manifest.status_code == 200
            plans = manifest.json()["plans"]
            assert len(plans) == 4
            for plan in plans:
                svg = await client.get(f"/floorplans/{plan['svgLabeled']}")
                assert svg.status_code == 200
                assert "<svg" in svg.text


@pytest.mark.anyio
async def test_mcp_tools_list_and_call() -> None:
    app = create_app(settings=Settings(_env_file=None, climate_providers="mock,tuya"))
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            list_resp = await client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                follow_redirects=True,
            )
            assert list_resp.status_code == 200
            tools = _parse_mcp_response(list_resp)["result"]["tools"]
            tool_names = {t["name"] for t in tools}
            assert {
                "list_integrations",
                "discover_devices",
                "get_temperatures",
                "get_dashboard_schema",
            }.issubset(tool_names)

            temp_resp = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "get_temperatures", "arguments": {"room": "Office"}},
                },
                follow_redirects=True,
            )
            assert temp_resp.status_code == 200
            result = _parse_mcp_response(temp_resp)["result"]
            payload = result.get("structuredContent") or json.loads(result["content"][0]["text"])
            assert payload["total_rooms"] == 1
            assert payload["rooms"][0]["room"] == "Office"
            assert payload["total_devices"] == 2
