"""Tuya provider adapter using TinyTuya Cloud OpenAPI and optional local LAN polling."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import tinytuya

from climate_manager.config import Settings
from climate_manager.models import ClimateDevice, DeviceType, IntegrationStatus
from climate_manager.providers.base import ClimateProvider

_TEMP_CODES = ("va_temperature", "temp_current", "current_temp", "temperature")
_HUMIDITY_CODES = ("va_humidity", "humidity_value", "humidity", "current_humidity")
_TARGET_CODES = ("temp_set", "set_temp", "target_temperature")
_MODE_CODES = ("mode", "work_state", "switch_mode")
_BATTERY_CODES = ("battery_percentage", "va_battery")

_CATEGORY_TO_TYPE: dict[str, DeviceType] = {
    "wk": "thermostat",
    "wkf": "trv",
    "wsdcg": "sensor",
    "kt": "ac",
    "qn": "heater",
}


def _scale_tuya_temp(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    val = float(raw)
    if abs(val) > 500:
        return round(val / 100.0, 1)
    if abs(val) > 60:
        return round(val / 10.0, 1)
    return round(val, 1)


def _scale_tuya_humidity(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    val = float(raw)
    if val > 100:
        return round(val / 10.0, 1)
    return round(val, 1)


def _infer_device_type(category: str | None, name: str) -> DeviceType:
    if category and category.lower() in _CATEGORY_TO_TYPE:
        return _CATEGORY_TO_TYPE[category.lower()]
    lower = name.lower()
    if "trv" in lower or "radiator" in lower or "valve" in lower:
        return "trv"
    if "thermostat" in lower:
        return "thermostat"
    if "heater" in lower:
        return "heater"
    if "ac" in lower or "aircon" in lower:
        return "ac"
    if "sensor" in lower or "temp" in lower or "th" in lower:
        return "sensor"
    return "unknown"


def _infer_room(device_id: str, name: str, room_map: dict[str, str], raw_room: str | None) -> str:
    if device_id in room_map:
        return room_map[device_id]
    if raw_room:
        return raw_room
    for sep in (" - ", ": "):
        if sep in name:
            return name.split(sep, 1)[0].strip()
    return "Unassigned"


def parse_tuya_status_items(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Normalize Tuya status DP list ([{'code': ..., 'value': ...}]) into climate fields."""
    by_code = {str(item.get("code", "")): item.get("value") for item in items if "code" in item}

    temp_c = next(
        (_scale_tuya_temp(by_code[c]) for c in _TEMP_CODES if c in by_code),
        None,
    )
    humidity_pct = next(
        (_scale_tuya_humidity(by_code[c]) for c in _HUMIDITY_CODES if c in by_code),
        None,
    )
    target_temp_c = next(
        (_scale_tuya_temp(by_code[c]) for c in _TARGET_CODES if c in by_code),
        None,
    )
    mode = next((str(by_code[c]) for c in _MODE_CODES if c in by_code), None)
    battery = next(
        (
            int(by_code[c])
            for c in _BATTERY_CODES
            if c in by_code and isinstance(by_code[c], int | float)
        ),
        None,
    )

    return {
        "temperature_c": temp_c,
        "humidity_pct": humidity_pct,
        "target_temp_c": target_temp_c,
        "mode": mode,
        "battery_pct": battery,
    }


class TuyaProvider(ClimateProvider):
    """Connects to Tuya devices via Tuya Cloud OpenAPI and optional local devices.json."""

    provider_id = "tuya"
    display_name = "Tuya / Smart Life"
    supported_capabilities = ["discover", "read_temperature", "read_humidity"]

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def is_configured(self) -> bool:
        has_cloud = all(
            [
                self._settings.tuya_api_key.strip(),
                self._settings.tuya_api_secret.strip(),
            ]
        )
        has_local_file = bool(
            self._settings.tuya_devices_file.strip()
            and Path(self._settings.tuya_devices_file).exists()
        )
        return has_cloud or has_local_file

    def _cloud_client(self) -> tinytuya.Cloud:
        return tinytuya.Cloud(
            apiRegion=self._settings.tuya_api_region or "eu",
            apiKey=self._settings.tuya_api_key,
            apiSecret=self._settings.tuya_api_secret,
            apiDeviceID=self._settings.tuya_api_device_id.strip() or None,
        )

    def _load_local_devices(self) -> list[dict[str, Any]]:
        path_str = self._settings.tuya_devices_file.strip()
        if not path_str:
            return []
        path = Path(path_str)
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    async def status(self) -> IntegrationStatus:
        if not self.is_configured():
            return IntegrationStatus(
                id=self.provider_id,
                name=self.display_name,
                status="unconfigured",
                enabled=True,
                message=(
                    "Set TUYA_API_KEY and TUYA_API_SECRET "
                    "(or TUYA_DEVICES_FILE) in .env to enable Tuya."
                ),
                capabilities=self.supported_capabilities,
                device_count=0,
            )

        try:
            devices = await self.discover_devices()
            return IntegrationStatus(
                id=self.provider_id,
                name=self.display_name,
                status="connected",
                enabled=True,
                message=f"Connected ({len(devices)} device(s) discovered).",
                capabilities=self.supported_capabilities,
                device_count=len(devices),
            )
        except Exception as exc:  # noqa: BLE001
            return IntegrationStatus(
                id=self.provider_id,
                name=self.display_name,
                status="error",
                enabled=True,
                message=str(exc),
                capabilities=self.supported_capabilities,
                device_count=0,
            )

    def _discover_sync(self) -> list[dict[str, Any]]:
        if self._settings.tuya_api_key.strip():
            cloud = self._cloud_client()
            raw = cloud.getdevices(verbose=True)
            if isinstance(raw, dict):
                if raw.get("Error") or raw.get("success") is False:
                    raise RuntimeError(str(raw.get("Error") or raw.get("msg") or raw))
                result = raw.get("result", [])
                if isinstance(result, list):
                    return result
            if isinstance(raw, list):
                return raw
            return []
        return self._load_local_devices()

    def _fetch_cloud_readings_sync(self) -> list[ClimateDevice]:
        cloud = self._cloud_client()
        raw_devices = self._discover_sync()
        room_map = self._settings.tuya_room_map
        results: list[ClimateDevice] = []

        for dev in raw_devices:
            dev_id = str(dev.get("id", ""))
            if not dev_id:
                continue
            name = str(dev.get("name", dev_id))
            category = str(dev.get("category", ""))
            online = bool(dev.get("online", True))
            room = _infer_room(dev_id, name, room_map, dev.get("room"))
            dev_type = _infer_device_type(category, name)

            status_resp = cloud.getstatus(dev_id)
            status_items = (
                status_resp.get("result", [])
                if isinstance(status_resp, dict) and status_resp.get("success")
                else []
            )
            parsed = parse_tuya_status_items(status_items if isinstance(status_items, list) else [])

            caps = ["read_temperature"]
            if parsed["humidity_pct"] is not None:
                caps.append("read_humidity")
            if parsed["target_temp_c"] is not None:
                caps.append("set_target_temp")

            results.append(
                ClimateDevice(
                    id=dev_id,
                    name=name,
                    room=room,
                    provider=self.provider_id,
                    device_type=dev_type,
                    online=online,
                    temperature_c=parsed["temperature_c"],
                    humidity_pct=parsed["humidity_pct"],
                    target_temp_c=parsed["target_temp_c"],
                    mode=parsed["mode"],
                    battery_pct=parsed["battery_pct"],
                    capabilities=caps,
                    source_model=str(dev.get("product_name", "") or category),
                )
            )
        return results

    async def discover_devices(self) -> list[ClimateDevice]:
        if not self.is_configured():
            return []
        raw_devices = await asyncio.to_thread(self._discover_sync)
        room_map = self._settings.tuya_room_map
        devices: list[ClimateDevice] = []
        for dev in raw_devices:
            dev_id = str(dev.get("id", ""))
            if not dev_id:
                continue
            name = str(dev.get("name", dev_id))
            category = str(dev.get("category", ""))
            devices.append(
                ClimateDevice(
                    id=dev_id,
                    name=name,
                    room=_infer_room(dev_id, name, room_map, dev.get("room")),
                    provider=self.provider_id,
                    device_type=_infer_device_type(category, name),
                    online=bool(dev.get("online", True)),
                    capabilities=["read_temperature"],
                    source_model=str(dev.get("product_name", "") or category),
                )
            )
        return devices

    async def get_readings(self) -> list[ClimateDevice]:
        if not self.is_configured():
            return []
        if self._settings.tuya_api_key.strip():
            return await asyncio.to_thread(self._fetch_cloud_readings_sync)
        return await self.discover_devices()
