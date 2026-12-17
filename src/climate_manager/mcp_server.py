"""FastMCP server exposing climate discovery, readings, dashboard schema, and control tools."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from climate_manager import __version__
from climate_manager.config import Settings, get_settings
from climate_manager.models import (
    ClimateDevice,
    ClimateSnapshot,
    DashboardSchema,
    DeviceTypeMeta,
    IntegrationStatus,
)
from climate_manager.providers import build_registry
from climate_manager.providers.base import ProviderRegistry, summarize_rooms


def create_mcp_server(
    registry: ProviderRegistry | None = None,
    settings: Settings | None = None,
) -> MCPServer:
    """Build and configure the MCP server with all climate tools."""
    cfg = settings or get_settings()
    reg = registry or build_registry(cfg)

    mcp = MCPServer("climate-manager", version=__version__)

    @mcp.tool()
    async def list_integrations() -> list[IntegrationStatus]:
        """List all climate provider integrations and their current connection status."""
        return await reg.integration_statuses()

    @mcp.tool()
    async def discover_devices(provider: str | None = None) -> list[ClimateDevice]:
        """Interrogate active integrations to discover rooms, devices, and capabilities."""
        return await reg.discover_all(provider_filter=provider)

    @mcp.tool()
    async def get_temperatures(
        room: str | None = None,
        provider: str | None = None,
    ) -> ClimateSnapshot:
        """Fetch live room-grouped temperatures and per-device readings."""
        devices = await reg.read_all(room_filter=room, provider_filter=provider)
        rooms = summarize_rooms(devices)
        integrations = await reg.integration_statuses()
        return ClimateSnapshot(
            total_rooms=len(rooms),
            total_devices=len(devices),
            rooms=rooms,
            integrations=integrations,
        )

    @mcp.tool()
    async def get_dashboard_schema() -> DashboardSchema:
        """Return metadata describing available MCP tools and UI rendering rules."""
        return DashboardSchema(
            app_name="Climate Manager",
            version=__version__,
            poll_interval_seconds=cfg.climate_poll_interval_seconds,
            tools={
                "integrations": "list_integrations",
                "discover": "discover_devices",
                "readings": "get_temperatures",
            },
            device_types=[
                DeviceTypeMeta(type="thermostat", label="Thermostat", icon="🎛️"),
                DeviceTypeMeta(type="trv", label="Radiator Valve", icon="🔥"),
                DeviceTypeMeta(type="ac", label="Air Con", icon="❄️"),
                DeviceTypeMeta(type="heater", label="Heater", icon="♨️"),
                DeviceTypeMeta(type="sensor", label="Sensor", icon="🌡️"),
                DeviceTypeMeta(type="unknown", label="Device", icon="📟"),
            ],
            available_providers=reg.list_ids(),
        )

    @mcp.tool()
    async def set_target_temp(device_id: str, provider: str, target_c: float) -> bool:
        """Set a target temperature on a device via its provider."""
        provider_instance = reg.get(provider)
        if provider_instance is None:
            return False
        return await provider_instance.set_target_temp(device_id, target_c)

    @mcp.tool()
    async def set_mode(device_id: str, provider: str, mode: str) -> bool:
        """Set the operating mode on a device via its provider."""
        provider_instance = reg.get(provider)
        if provider_instance is None:
            return False
        return await provider_instance.set_mode(device_id, mode)

    @mcp.tool()
    async def toggle_power(device_id: str, provider: str, on: bool) -> bool:
        """Turn a device on or off via its provider."""
        provider_instance = reg.get(provider)
        if provider_instance is None:
            return False
        return await provider_instance.toggle_power(device_id, on)

    return mcp


def run_stdio() -> None:
    """Entrypoint for running the MCP server over stdio (e.g., Antigravity / Claude Desktop)."""
    server = create_mcp_server()
    server.run(transport="stdio")
