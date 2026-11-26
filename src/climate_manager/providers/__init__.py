"""Provider registry construction from application settings."""

from __future__ import annotations

from climate_manager.config import Settings, get_settings
from climate_manager.providers.base import ClimateProvider, ProviderRegistry
from climate_manager.providers.mock import MockProvider
from climate_manager.providers.tuya import TuyaProvider


def build_registry(settings: Settings | None = None) -> ProviderRegistry:
    """Instantiate enabled providers in configuration order."""
    cfg = settings or get_settings()
    available: dict[str, ClimateProvider] = {
        "mock": MockProvider(),
        "tuya": TuyaProvider(cfg),
    }
    selected = [available[pid] for pid in cfg.enabled_provider_ids if pid in available]
    return ProviderRegistry(selected)
