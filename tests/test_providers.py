"""Tests for providers, normalization, and room summaries."""

from __future__ import annotations

from typing import Any

import pytest

from climate_manager.config import Settings
from climate_manager.providers import build_registry
from climate_manager.providers.base import summarize_rooms
from climate_manager.providers.tuya import (
    TuyaProvider,
    parse_tuya_scales,
    parse_tuya_status_items,
)


def test_parse_tuya_status_items_scales_values() -> None:
    parsed = parse_tuya_status_items(
        [
            {"code": "va_temperature", "value": 215},
            {"code": "va_humidity", "value": 48},
            {"code": "temp_set", "value": 200},
            {"code": "mode", "value": "auto"},
            {"code": "battery_percentage", "value": 85},
        ]
    )
    assert parsed["temperature_c"] == 21.5
    assert parsed["humidity_pct"] == 48.0
    assert parsed["target_temp_c"] == 20.0
    assert parsed["mode"] == "auto"
    assert parsed["battery_pct"] == 85


def test_parse_tuya_status_items_handles_hundredths() -> None:
    parsed = parse_tuya_status_items(
        [{"code": "temp_current", "value": 1946}], scales={"temp_current": 2}
    )
    assert parsed["temperature_c"] == 19.5


def test_parse_tuya_status_items_low_temp_uses_scale_one() -> None:
    parsed = parse_tuya_status_items([{"code": "va_temperature", "value": 54}])
    assert parsed["temperature_c"] == 5.4


def test_parse_tuya_scales_extracts_spec_scales() -> None:
    scales = parse_tuya_scales(
        {
            "success": True,
            "result": {
                "status": [
                    {"code": "va_temperature", "values": '{"unit":"℃","scale":1}'},
                    {"code": "temp_set", "values": '{"unit":"℃","scale":0}'},
                ]
            },
        }
    )
    assert scales == {"va_temperature": 1, "temp_set": 0}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_mock_provider_discover_and_summarize() -> None:
    settings = Settings(_env_file=None, climate_providers="mock")
    registry = build_registry(settings)

    devices = await registry.read_all()
    rooms = summarize_rooms(devices)

    assert len(devices) >= 10
    assert len(rooms) >= 8
    living = next(r for r in rooms if r.room == "Living Room")
    assert living.device_count == 2
    assert living.avg_temperature_c is not None


@pytest.mark.anyio
async def test_tuya_provider_unconfigured_status() -> None:
    settings = Settings(
        _env_file=None,
        climate_providers="tuya",
        tuya_api_key="",
        tuya_api_secret="",
        tuya_devices_file="",
    )
    provider = TuyaProvider(settings)
    status = await provider.status()
    assert status.status == "unconfigured"
    assert await provider.discover_devices() == []


@pytest.mark.anyio
async def test_tuya_provider_with_mocked_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeCloud:
        def __init__(self, **_: Any) -> None:
            pass

        def getdevices(self, verbose: bool = False) -> dict[str, Any]:
            assert verbose is True
            return {
                "success": True,
                "result": [
                    {
                        "id": "dev-1",
                        "name": "Office - Radiator",
                        "category": "wkf",
                        "product_name": "Smart TRV",
                        "online": True,
                    }
                ],
            }

        def getdps(self, device_id: str) -> dict[str, Any]:
            assert device_id == "dev-1"
            return {
                "success": True,
                "result": {
                    "status": [
                        {"code": "temp_current", "values": '{"scale": 1}'},
                        {"code": "temp_set", "values": '{"scale": 1}'},
                    ]
                },
            }

        def getstatus(self, device_id: str) -> dict[str, Any]:
            assert device_id == "dev-1"
            return {
                "success": True,
                "result": [
                    {"code": "temp_current", "value": 205},
                    {"code": "temp_set", "value": 210},
                    {"code": "mode", "value": "manual"},
                ],
            }

    monkeypatch.setattr("climate_manager.providers.tuya.tinytuya.Cloud", FakeCloud)
    settings = Settings(
        _env_file=None,
        climate_providers="tuya",
        tuya_api_key="key",
        tuya_api_secret="secret",
    )
    provider = TuyaProvider(settings)
    devices = await provider.get_readings()

    assert len(devices) == 1
    dev = devices[0]
    assert dev.room == "Office"
    assert dev.device_type == "trv"
    assert dev.temperature_c == 20.5
    assert dev.target_temp_c == 21.0
    assert dev.mode == "manual"
