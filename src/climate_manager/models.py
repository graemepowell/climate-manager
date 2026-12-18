"""Normalized data models shared across providers, MCP tools, and the UI."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

DeviceType = Literal["sensor", "trv", "ac", "thermostat", "heater", "unknown"]
SensorRole = Literal["reference", "ac_intake", "trv_local", "auxiliary"]
IntegrationState = Literal["connected", "unconfigured", "error", "planned"]


class IntegrationStatus(BaseModel):
    """Health and configuration state for a smart-home provider adapter."""

    id: str
    name: str
    status: IntegrationState
    enabled: bool = True
    message: str = ""
    capabilities: list[str] = Field(default_factory=list)
    device_count: int = 0


class ClimateDevice(BaseModel):
    """Normalized climate device reading across any vendor integration."""

    id: str
    name: str
    room: str = "Unassigned"
    provider: str
    device_type: DeviceType = "unknown"
    sensor_role: SensorRole = "reference"
    online: bool = True
    temperature_c: float | None = None
    humidity_pct: float | None = None
    target_temp_c: float | None = None
    mode: str | None = None
    battery_pct: int | None = None
    capabilities: list[str] = Field(default_factory=list)
    source_model: str | None = None
    last_updated: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RoomSummary(BaseModel):
    """Aggregated live climate state for a single room."""

    room: str
    zone: str | None = None
    zone_group: str | None = None
    temperature_c: float | None = None
    avg_temperature_c: float | None = None
    min_temperature_c: float | None = None
    max_temperature_c: float | None = None
    avg_humidity_pct: float | None = None
    device_count: int = 0
    online_count: int = 0
    alert: str | None = None
    providers: list[str] = Field(default_factory=list)
    devices: list[ClimateDevice] = Field(default_factory=list)
    occupied: bool = True


class ClimateSnapshot(BaseModel):
    """Full live climate snapshot returned by get_temperatures."""

    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    unit: Literal["C"] = "C"
    total_rooms: int = 0
    total_devices: int = 0
    rooms: list[RoomSummary] = Field(default_factory=list)
    integrations: list[IntegrationStatus] = Field(default_factory=list)
    zone_averages: dict[str, float | None] = Field(default_factory=dict)


class DeviceTypeMeta(BaseModel):
    """Display metadata for a normalized device type."""

    type: DeviceType
    label: str
    icon: str


class DashboardSchema(BaseModel):
    """Tool-driven metadata allowing the frontend to render itself dynamically."""

    app_name: str = "Climate Manager"
    version: str = "0.1.0"
    unit: Literal["C"] = "C"
    poll_interval_seconds: int = 30
    tools: dict[str, str] = Field(default_factory=dict)
    device_types: list[DeviceTypeMeta] = Field(default_factory=list)
    available_providers: list[str] = Field(default_factory=list)


class RoomConfig(BaseModel):
    """Editable per-room metadata driving control behaviour."""

    zone: str = "Downstairs"
    occupied: bool = True
    target_home_c: float = 20.0
    target_away_c: float = 16.0
    target_night_c: float = 18.0
    can_trigger_boiler_assist: bool = True
    coupled_reference_room: str | None = None
    coupled_ac_room: str | None = None


class NotificationTimestamp(BaseModel):
    """First/last-seen timestamps for an active notification."""

    first_seen: str
    last_seen: str
