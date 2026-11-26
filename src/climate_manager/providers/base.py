"""Provider adapter base class, registry, and room aggregation helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import defaultdict

from climate_manager.models import ClimateDevice, IntegrationStatus, RoomSummary


class ClimateProvider(ABC):
    """Abstract interface implemented by every smart-home vendor adapter."""

    provider_id: str
    display_name: str
    supported_capabilities: list[str] = ["discover", "read_temperature"]

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when required credentials or local config are present."""

    @abstractmethod
    async def status(self) -> IntegrationStatus:
        """Return integration health and configuration details."""

    @abstractmethod
    async def discover_devices(self) -> list[ClimateDevice]:
        """Discover devices and metadata (without requiring live telemetry if separate)."""

    @abstractmethod
    async def get_readings(self) -> list[ClimateDevice]:
        """Fetch live climate readings for all devices managed by this provider."""


class ProviderRegistry:
    """Holds enabled provider instances and planned roadmap providers."""

    def __init__(self, providers: list[ClimateProvider]) -> None:
        self._providers: dict[str, ClimateProvider] = {p.provider_id: p for p in providers}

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
            statuses.append(await provider.status())

        planned = [
            ("tapo", "TP-Link Tapo (LAN)"),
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

    async def discover_all(self, provider_filter: str | None = None) -> list[ClimateDevice]:
        """Discover devices across all configured providers (or a single provider)."""
        devices: list[ClimateDevice] = []
        for provider in self._select_providers(provider_filter):
            if provider.is_configured():
                devices.extend(await provider.discover_devices())
        return devices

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

        if room_filter:
            target = room_filter.strip().lower()
            devices = [d for d in devices if d.room.strip().lower() == target]
        return devices

    def _select_providers(self, provider_filter: str | None) -> list[ClimateProvider]:
        if not provider_filter:
            return self.all()
        match = self.get(provider_filter)
        return [match] if match else []


def summarize_rooms(devices: list[ClimateDevice]) -> list[RoomSummary]:
    """Group devices by room and compute live aggregate temperature/humidity metrics."""
    grouped: dict[str, list[ClimateDevice]] = defaultdict(list)
    for device in devices:
        grouped[device.room or "Unassigned"].append(device)

    summaries: list[RoomSummary] = []
    for room_name in sorted(grouped.keys(), key=str.casefold):
        room_devices = sorted(grouped[room_name], key=lambda d: d.name.casefold())
        temps = [d.temperature_c for d in room_devices if d.temperature_c is not None]
        hums = [d.humidity_pct for d in room_devices if d.humidity_pct is not None]
        providers = sorted({d.provider for d in room_devices})

        summaries.append(
            RoomSummary(
                room=room_name,
                avg_temperature_c=round(sum(temps) / len(temps), 1) if temps else None,
                min_temperature_c=round(min(temps), 1) if temps else None,
                max_temperature_c=round(max(temps), 1) if temps else None,
                avg_humidity_pct=round(sum(hums) / len(hums), 1) if hums else None,
                device_count=len(room_devices),
                online_count=sum(1 for d in room_devices if d.online),
                providers=providers,
                devices=room_devices,
            )
        )
    return summaries
