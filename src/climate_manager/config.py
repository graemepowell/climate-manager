"""Application settings loaded from environment variables or .env."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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

    # Tuya Cloud OpenAPI / TinyTuya settings
    tuya_api_region: str = Field(default="eu")
    tuya_api_key: str = Field(default="")
    tuya_api_secret: str = Field(default="")
    tuya_api_device_id: str = Field(default="")
    tuya_devices_file: str = Field(default="")
    tuya_room_map_json: str = Field(default="")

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
    def tuya_room_map(self) -> dict[str, str]:
        """Parse optional JSON mapping of device_id -> room name."""
        if not self.tuya_room_map_json.strip():
            return {}
        try:
            data = json.loads(self.tuya_room_map_json)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except json.JSONDecodeError:
            return {}
        return {}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
