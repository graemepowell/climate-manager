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
            assert payload["rooms"][0]["temperature_c"] == 20.4
            assert payload["total_devices"] == 2


@pytest.mark.anyio
async def test_debug_endpoint_returns_formatted_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    buf = bytearray(45)
    buf[18] = 0
    buf[21 + 2] = 1 | 16
    buf[21 + 4] = 40
    buf[21 + 19] = 0x80
    buf[21 + 20] = 32
    buf[21 + 21] = 139  # 19.7C
    b64_stat = base64.b64encode(bytes(buf)).decode("ascii")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"result": 0, "contents": {"airconId": "ac-9999", "airconStat": b64_stat}},
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "climate_manager.providers.smart_m_air.httpx.AsyncClient",
        lambda **kwargs: real_async_client(**{"transport": transport, **kwargs}),
    )

    settings = Settings(
        _env_file=None,
        climate_providers="mock,smart_m_air",
        smart_m_air_ips="192.168.1.21",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client:
            resp = await client.get("/debug")
            assert resp.status_code == 200
            assert "\n  " in resp.text
            data = resp.json()
            assert data["active_providers"] == ["mock", "smart_m_air"]
            assert data["provider_health"]["mock"]["status"] == "ok"
            assert data["provider_health"]["smart_m_air"]["status"] == "ok"
            assert len(data["unassigned_devices"]) == 1
            assert data["unassigned_devices"][0]["id"] == "ac-9999"
            assert any(r["room"] == "Unassigned" for r in data["rooms"])


@pytest.mark.anyio
async def test_get_api_rooms_returns_room_configs() -> None:
    app = create_app(settings=Settings(_env_file=None, climate_providers="mock"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            # Trigger room discovery via /api/status so room_configs get populated
            await client.get("/api/status")
            resp = await client.get("/api/rooms")
            assert resp.status_code == 200
            data = resp.json()
            assert "rooms" in data
            assert len(data["rooms"]) > 0
            # Each room should have config with defaults
            for _room_name, config in data["rooms"].items():
                assert "occupied" in config
                assert "target_home_c" in config
                assert "target_away_c" in config
                assert "target_night_c" in config
                assert isinstance(config["occupied"], bool)
                assert isinstance(config["target_home_c"], (int, float))
                assert isinstance(config["target_away_c"], (int, float))
                assert isinstance(config["target_night_c"], (int, float))


@pytest.mark.anyio
async def test_patch_api_room_config_partial_update() -> None:
    app = create_app(settings=Settings(_env_file=None, climate_providers="mock"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            # Trigger room discovery via /api/status so room_configs get populated
            await client.get("/api/status")
            # First get rooms to find a room name
            rooms_resp = await client.get("/api/rooms")
            rooms = rooms_resp.json()["rooms"]
            assert len(rooms) > 0
            room_name = list(rooms.keys())[0]

            # Patch only occupied
            patch_resp = await client.patch(
                f"/api/rooms/{room_name}/config",
                json={"occupied": False},
            )
            assert patch_resp.status_code == 200
            patch_data = patch_resp.json()
            assert patch_data["room"] == room_name
            assert patch_data["config"]["occupied"] is False

            # Verify via GET
            get_resp = await client.get("/api/rooms")
            updated = get_resp.json()["rooms"][room_name]
            assert updated["occupied"] is False

            # Patch only target temps
            patch_resp2 = await client.patch(
                f"/api/rooms/{room_name}/config",
                json={"target_home_c": 22.5, "target_away_c": 14.0, "target_night_c": 17.0},
            )
            assert patch_resp2.status_code == 200
            patch_data2 = patch_resp2.json()
            assert patch_data2["config"]["target_home_c"] == 22.5
            assert patch_data2["config"]["target_away_c"] == 14.0
            assert patch_data2["config"]["target_night_c"] == 17.0


@pytest.mark.anyio
async def test_patch_api_room_config_validation_bounds() -> None:
    app = create_app(settings=Settings(_env_file=None, climate_providers="mock"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            await client.get("/api/status")
            rooms_resp = await client.get("/api/rooms")
            room_name = list(rooms_resp.json()["rooms"].keys())[0]

            # Below 5.0 should be clamped to 5.0
            resp = await client.patch(
                f"/api/rooms/{room_name}/config",
                json={"target_home_c": 1.0},
            )
            assert resp.status_code == 200
            assert resp.json()["config"]["target_home_c"] == 5.0

            # Above 30.0 should be clamped to 30.0
            resp = await client.patch(
                f"/api/rooms/{room_name}/config",
                json={"target_away_c": 35.0},
            )
            assert resp.status_code == 200
            assert resp.json()["config"]["target_away_c"] == 30.0

            # Empty patch should return 400
            resp = await client.patch(
                f"/api/rooms/{room_name}/config",
                json={},
            )
            assert resp.status_code == 400


@pytest.mark.anyio
async def test_patch_api_room_config_nonexistent_room() -> None:
    app = create_app(settings=Settings(_env_file=None, climate_providers="mock"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            # Auto-populates config for nonexistent room
            resp = await client.patch(
                "/api/rooms/Nonexistent Room/config",
                json={"occupied": True},
            )
            assert resp.status_code == 200
            assert resp.json()["config"]["occupied"] is True
