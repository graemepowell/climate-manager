"""Application settings loaded from environment variables or .env."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _parse_room_map(raw_json: str) -> dict[str, str]:
    """Parse an optional JSON mapping of device_id -> string value."""
    if not raw_json.strip():
        return {}
    try:
        data = json.loads(raw_json)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except json.JSONDecodeError:
        return {}
    return {}


class Settings(BaseSettings):
    """Runtime configuration for climate-manager."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    climate_providers: str = Field(
        default="mock,tuya",
        description="Comma-separated list of enabled provider IDs.",
    )
    climate_host: str = Field(default="127.0.0.1")
    climate_port: int = Field(default=8000)
    climate_poll_interval_seconds: int = Field(default=30)
    state_dir: str = Field(default="data")
    mcp_write_enabled: bool = Field(default=False)

    # Tuya Cloud OpenAPI / TinyTuya settings
    tuya_api_region: str = Field(default="eu")
    tuya_api_key: str = Field(default="")
    tuya_api_secret: str = Field(default="")
    tuya_api_device_id: str = Field(default="")
    tuya_devices_file: str = Field(default="")
    tuya_room_map_json: str = Field(default="")

    # eWeLink Open API v2 settings
    ewelink_region: str = Field(default="eu")
    ewelink_app_id: str | None = Field(default=None)
    ewelink_app_secret: str | None = Field(default=None)
    ewelink_access_token: str | None = Field(default=None)
    ewelink_refresh_token: str | None = Field(default=None)
    ewelink_room_map_json: str = Field(default="{}")

    # Mitsubishi Smart M-Air (WF-RAC local LAN) settings
    smart_m_air_ips: str = Field(default="")
    smart_m_air_operator_id: str = Field(default="climate-manager-01")
    smart_m_air_device_id: str = Field(default="climate-manager-host")
    smart_m_air_room_map_json: str = Field(default="{}")

    # Google Nest Device Access (SDM) settings
    nest_project_id: str | None = Field(default=None)
    nest_client_id: str | None = Field(default=None)
    nest_client_secret: str | None = Field(default=None)
    nest_refresh_token: str | None = Field(default=None)
    nest_room_map_json: str = Field(default="{}")

    # Optional device_id -> sensor_role overrides
    device_role_overrides_json: str = Field(default="{}")

    @property
    def enabled_provider_ids(self) -> list[str]:
        """Return ordered unique provider IDs from CLIMATE_PROVIDERS."""
        seen: set[str] = set()
        result: list[str] = []
        for raw in self.climate_providers.split(","):
            pid = raw.strip().lower()
            if pid and pid not in seen:
                seen.add(pid)
                result.append(pid)
        return result

    @property
    def smart_m_air_ip_list(self) -> list[str]:
        """Return ordered unique IPs from SMART_M_AIR_IPS."""
        seen: set[str] = set()
        result: list[str] = []
        for raw in self.smart_m_air_ips.split(","):
            ip = raw.strip()
            if ip and ip not in seen:
                seen.add(ip)
                result.append(ip)
        return result

    @property
    def tuya_room_map(self) -> dict[str, str]:
        """Parse optional JSON mapping of Tuya device_id -> room name."""
        return _parse_room_map(self.tuya_room_map_json)

    @property
    def ewelink_room_map(self) -> dict[str, str]:
        """Parse optional JSON mapping of eWeLink device_id -> room name."""
        return _parse_room_map(self.ewelink_room_map_json)

    @property
    def smart_m_air_room_map(self) -> dict[str, str]:
        """Parse optional JSON mapping of Smart M-Air IP or airconId -> room name."""
        return _parse_room_map(self.smart_m_air_room_map_json)

    @property
    def nest_room_map(self) -> dict[str, str]:
        """Parse optional JSON mapping of Nest device_id -> room name."""
        return _parse_room_map(self.nest_room_map_json)

    @property
    def device_role_overrides(self) -> dict[str, str]:
        """Parse optional JSON mapping of device_id -> sensor_role."""
        return _parse_room_map(self.device_role_overrides_json)

    @property
    def ewelink_base_url(self) -> str:
        """Return regional eWeLink Open API v2 base URL."""
        region = (self.ewelink_region or "eu").strip().lower()
        return f"https://{region}-apia.coolkit.cc"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
