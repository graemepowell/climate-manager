"""Provider adapter base class, registry, and room aggregation helpers."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections import defaultdict
from typing import Any

from climate_manager.models import (
    ClimateDevice,
    IntegrationStatus,
    RoomSummary,
    SensorRole,
)

_ROLE_PRIORITY: tuple[SensorRole, ...] = ("reference", "ac_intake", "trv_local", "auxiliary")
_VALID_ROLES: set[str] = set(_ROLE_PRIORITY)

# Legacy thermal zone groups (kept for backwards compatibility in summarize_rooms).
_ZONE_GROUPS: dict[str, str] = {
    "lounge": "living_space",
    "living room": "living_space",
    "dining room": "living_space",
    "dinning room": "living_space",
    "emma room": "loft_ducted_ac",
    "e bedroom": "loft_ducted_ac",
    "study": "loft_ducted_ac",
}

_LOUNGE_NAMES = frozenset({"lounge", "living room"})
_DINING_NAMES = frozenset({"dining room", "dinning room"})


class TTLCache:
    """Simple time-to-live cache keyed by string."""

    def __init__(self, ttl_seconds: float) -> None:
        self.ttl = ttl_seconds
        self._cache: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        if key not in self._cache:
            return None
        expiry, value = self._cache[key]
        if time.monotonic() > expiry:
            del self._cache[key]
            return None
        return value

    def set(self, key: str, value: Any) -> None:
        self._cache[key] = (time.monotonic() + self.ttl, value)

    def invalidate(self, key: str) -> None:
        self._cache.pop(key, None)


class ClimateProvider(ABC):
    """Abstract interface implemented by every smart-home vendor adapter."""

    provider_id: str
    display_name: str
    supported_capabilities: list[str] = ["discover", "read_temperature"]
    poll_ttl_seconds: float = 30.0

    def __init__(self) -> None:
        self._status_cache = TTLCache(self.poll_ttl_seconds)
        self._readings_cache = TTLCache(self.poll_ttl_seconds)

    def is_configured(self) -> bool:
        """Return True when required credentials or local config are present."""
        return True

    @abstractmethod
    async def status(self) -> IntegrationStatus:
        """Return integration health and configuration details."""

    @abstractmethod
    async def discover_devices(self) -> list[ClimateDevice]:
        """Discover devices and metadata (without requiring live telemetry if separate)."""

    @abstractmethod
    async def get_readings(self) -> list[ClimateDevice]:
        """Fetch live climate readings for all devices managed by this provider."""

    @abstractmethod
    async def set_target_temp(self, device_id: str, target_c: float) -> bool:
        """Set a target temperature on a device. Returns True if accepted."""

    @abstractmethod
    async def set_mode(self, device_id: str, mode: str) -> bool:
        """Set operating mode on a device. Returns True if accepted."""

    @abstractmethod
    async def toggle_power(self, device_id: str, on: bool) -> bool:
        """Turn a device on or off. Returns True if accepted."""

    async def cached_status(self) -> IntegrationStatus:
        """Return cached status if within TTL, otherwise fetch and cache."""
        if not hasattr(self, "_status_cache"):
            self._status_cache = TTLCache(self.poll_ttl_seconds)
        cached = self._status_cache.get("status")
        if cached is not None:
            return cached
        result = await self.status()
        self._status_cache.set("status", result)
        return result

    async def cached_readings(self) -> list[ClimateDevice]:
        """Return cached readings if within TTL, otherwise fetch and cache."""
        if not hasattr(self, "_readings_cache"):
            self._readings_cache = TTLCache(self.poll_ttl_seconds)
        cached = self._readings_cache.get("readings")
        if cached is not None:
            return cached
        result = await self.get_readings()
        self._readings_cache.set("readings", result)
        return result

    def invalidate_cache(self) -> None:
        """Clear all cached provider data (call after a control action)."""
        if hasattr(self, "_status_cache"):
            self._status_cache.invalidate("status")
        if hasattr(self, "_readings_cache"):
            self._readings_cache.invalidate("readings")

class ProviderRegistry:
    """Holds enabled provider instances and planned roadmap providers."""

    def __init__(
        self,
        providers: list[ClimateProvider],
        role_overrides: dict[str, str] | None = None,
    ) -> None:
        self._providers: dict[str, ClimateProvider] = {p.provider_id: p for p in providers}
        self._role_overrides = {
            k: v for k, v in (role_overrides or {}).items() if v in _VALID_ROLES
        }

    def list_ids(self) -> list[str]:
        """Return IDs of all registered active providers."""
        return list(self._providers.keys())

    def get(self, provider_id: str) -> ClimateProvider | None:
        """Return a registered provider by ID."""
        return self._providers.get(provider_id.lower())

    def all(self) -> list[ClimateProvider]:
        """Return all registered providers."""
        return list(self._providers.values())

    async def integration_statuses(self) -> list[IntegrationStatus]:
        """Collect health statuses from active providers and planned adapters."""
        statuses: list[IntegrationStatus] = []
        for provider in self._providers.values():
            statuses.append(await provider.cached_status())

        planned = [
            ("smart_m_air", "Mitsubishi Smart M-Air (WF-RAC)"),
            ("ewelink", "eWeLink / Sonoff"),
            ("nest", "Google Nest (SDM)"),
        ]
        for pid, name in planned:
            if pid not in self._providers:
                statuses.append(
                    IntegrationStatus(
                        id=pid,
                        name=name,
                        status="planned",
                        enabled=False,
                        message="Planned adapter — not yet implemented.",
                        capabilities=["discover", "read_temperature"],
                    )
                )
        return statuses

    def _apply_role_overrides(self, devices: list[ClimateDevice]) -> list[ClimateDevice]:
        if not self._role_overrides:
            return devices
        updated: list[ClimateDevice] = []
        for dev in devices:
            override = self._role_overrides.get(dev.id)
            if override and override in _VALID_ROLES:
                updated.append(dev.model_copy(update={"sensor_role": override}))
            else:
                updated.append(dev)
        return updated

    async def discover_all(self, provider_filter: str | None = None) -> list[ClimateDevice]:
        """Discover devices across all configured providers (or a single provider)."""
        devices: list[ClimateDevice] = []
        for provider in self._select_providers(provider_filter):
            if provider.is_configured():
                devices.extend(await provider.discover_devices())
        return self._apply_role_overrides(devices)

    async def read_all(
        self,
        room_filter: str | None = None,
        provider_filter: str | None = None,
    ) -> list[ClimateDevice]:
        """Fetch live readings across all configured providers with optional filters."""
        devices: list[ClimateDevice] = []
        for provider in self._select_providers(provider_filter):
            if provider.is_configured():
                devices.extend(await provider.get_readings())

        devices = self._apply_role_overrides(devices)
        if room_filter:
            target = room_filter.strip().lower()
            devices = [d for d in devices if d.room.strip().lower() == target]
        return devices

    def _select_providers(self, provider_filter: str | None) -> list[ClimateProvider]:
        if not provider_filter:
            return self.all()
        match = self.get(provider_filter)
        return [match] if match else []


def _priority_temperature(devices: list[ClimateDevice]) -> float | None:
    """Return average temperature from the highest-priority online sensor tier."""
    for role in _ROLE_PRIORITY:
        tier_temps = [
            d.temperature_c
            for d in devices
            if d.online and d.sensor_role == role and d.temperature_c is not None
        ]
        if tier_temps:
            return round(sum(tier_temps) / len(tier_temps), 1)
    return None


def _has_online_reference(devices: list[ClimateDevice]) -> bool:
    return any(
        d.online and d.sensor_role == "reference" and d.temperature_c is not None for d in devices
    )


def _is_radiator_heating(device: ClimateDevice) -> bool:
    if not device.online or not device.mode:
        return False
    mode = device.mode.lower()
    if device.device_type in ("trv", "thermostat", "heater"):
        if mode.endswith(":heating"):
            return True
        if device.device_type == "heater" and mode not in ("off", "standby"):
            return True
    return False


def _is_ac_cooling(device: ClimateDevice) -> bool:
    if not device.online or device.device_type != "ac" or not device.mode:
        return False
    mode = device.mode.lower()
    return mode in ("cool", "dry") or mode.endswith(":cooling")


def compute_zone_averages(
    summaries: list[RoomSummary],
    room_configs: dict[str, Any] | None = None,
) -> dict[str, float | None]:
    """Compute per-zone average temperatures from resolved room temperatures."""
    zone_temps: dict[str, list[float]] = {}
    for summary in summaries:
        zone = None
        if room_configs is not None:
            rc = room_configs.get(summary.room)
            if rc is not None:
                zone = rc.zone if hasattr(rc, "zone") else rc.get("zone")
        if zone is None:
            zone = summary.zone
        if zone is None:
            continue
        if summary.temperature_c is not None:
            zone_temps.setdefault(zone, []).append(summary.temperature_c)

    return {
        zone: (round(sum(temps) / len(temps), 1) if temps else None)
        for zone, temps in sorted(zone_temps.items())
    }


def summarize_rooms(
    devices: list[ClimateDevice],
    room_configs: dict[str, Any] | None = None,
) -> list[RoomSummary]:
    """Group devices by room with role-priority temperatures, zone coupling, and alerts."""
    grouped: dict[str, list[ClimateDevice]] = defaultdict(list)
    for device in devices:
        grouped[device.room or "Unassigned"].append(device)

    summaries: list[RoomSummary] = []
    for room_name in sorted(grouped.keys(), key=str.casefold):
        room_devices = sorted(grouped[room_name], key=lambda d: d.name.casefold())
        online_temps = [
            d.temperature_c for d in room_devices if d.online and d.temperature_c is not None
        ]
        hums = [d.humidity_pct for d in room_devices if d.online and d.humidity_pct is not None]
        providers = sorted({d.provider for d in room_devices})
        priority_temp = _priority_temperature(room_devices)

        zone = None
        if room_configs is not None:
            rc = room_configs.get(room_name)
            if rc is not None:
                zone = rc.zone if hasattr(rc, "zone") else rc.get("zone")
        zone_group = _ZONE_GROUPS.get(room_name.strip().lower())

        occupied = True
        if room_configs is not None:
            rc = room_configs.get(room_name)
            if rc is not None:
                occupied = rc.occupied if hasattr(rc, "occupied") else rc.get("occupied", True)

        has_heat = any(_is_radiator_heating(d) for d in room_devices)
        has_cool = any(_is_ac_cooling(d) for d in room_devices)
        alert = (
            "Conflict: heating and AC cooling active simultaneously"
            if (has_heat and has_cool)
            else None
        )

        summaries.append(
            RoomSummary(
                room=room_name,
                zone=zone,
                zone_group=zone_group,
                temperature_c=priority_temp,
                avg_temperature_c=priority_temp,
                min_temperature_c=round(min(online_temps), 1) if online_temps else None,
                max_temperature_c=round(max(online_temps), 1) if online_temps else None,
                avg_humidity_pct=round(sum(hums) / len(hums), 1) if hums else None,
                device_count=len(room_devices),
                online_count=sum(1 for d in room_devices if d.online),
                alert=alert,
                providers=providers,
                devices=room_devices,
                occupied=occupied,
            )
        )

    # Thermal zone coupling: Dining Room inherits Lounge's reference temp if it lacks its own.
    lounge_ref_temp: float | None = None
    for summary in summaries:
        if summary.room.strip().lower() in _LOUNGE_NAMES and _has_online_reference(summary.devices):
            lounge_ref_temp = summary.temperature_c
            break

    if lounge_ref_temp is not None:
        for summary in summaries:
            if summary.room.strip().lower() in _DINING_NAMES and not _has_online_reference(
                summary.devices
            ):
                summary.temperature_c = lounge_ref_temp
                summary.avg_temperature_c = lounge_ref_temp

    # Cross-room zone conflict detection (e.g., living_space or loft_ducted_ac).
    by_zone: dict[str, list[RoomSummary]] = defaultdict(list)
    for summary in summaries:
        if summary.zone_group:
            by_zone[summary.zone_group].append(summary)

    for zone_name, zone_rooms in by_zone.items():
        zone_devices = [d for r in zone_rooms for d in r.devices]
        if any(_is_radiator_heating(d) for d in zone_devices) and any(
            _is_ac_cooling(d) for d in zone_devices
        ):
            for r in zone_rooms:
                if not r.alert:
                    r.alert = f"Conflict in {zone_name}: heating and AC cooling active"

    return summaries
