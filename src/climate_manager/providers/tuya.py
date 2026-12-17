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
    "ydkt": "ac",
    "qn": "heater",
}

_CLIMATE_CATEGORIES = set(_CATEGORY_TO_TYPE.keys())


def _apply_scale(raw: Any, scale: int | None) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    val = float(raw)
    if scale is not None:
        return round(val / (10**scale), 1)
    if abs(val) > 500:
        return round(val / 100.0, 1)
    if abs(val) > 60:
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


def _default_tuya_role(dev_type: DeviceType) -> str:
    return {
        "trv": "trv_local",
        "ac": "ac_intake",
        "heater": "trv_local",
    }.get(dev_type, "reference")


def _infer_room(device_id: str, name: str, room_map: dict[str, str], raw_room: str | None) -> str:
    if device_id in room_map:
        return room_map[device_id]
    if raw_room:
        return raw_room
    for sep in (" - ", ": "):
        if sep in name:
            return name.split(sep, 1)[0].strip()
    return "Unassigned"


def parse_tuya_scales(spec_response: dict[str, Any] | None) -> dict[str, int]:
    """Extract per-DP integer scale factors from Tuya's getdps / specification response."""
    if not isinstance(spec_response, dict):
        return {}
    result = spec_response.get("result")
    if not isinstance(result, dict):
        return {}

    scales: dict[str, int] = {}
    for section in ("status", "functions"):
        entries = result.get(section, [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            code = entry.get("code")
            values_raw = entry.get("values")
            if not code or not isinstance(values_raw, str):
                continue
            try:
                values = json.loads(values_raw)
            except json.JSONDecodeError:
                continue
            if isinstance(values, dict) and isinstance(values.get("scale"), int):
                scales[str(code)] = int(values["scale"])
    return scales


def parse_tuya_status_items(
    items: list[dict[str, Any]],
    scales: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Normalize Tuya status DP list ([{'code': ..., 'value': ...}]) into climate fields."""
    by_code = {str(item.get("code", "")): item.get("value") for item in items if "code" in item}
    dp_scales = scales or {}

    def _first_scaled(codes: tuple[str, ...], default_scale: int | None = None) -> float | None:
        for c in codes:
            if c in by_code:
                scale = dp_scales.get(c, default_scale)
                return _apply_scale(by_code[c], scale)
        return None

    temp_c = _first_scaled(_TEMP_CODES, default_scale=1)
    humidity_pct = _first_scaled(_HUMIDITY_CODES)
    target_temp_c = _first_scaled(_TARGET_CODES)
    mode = next((str(by_code[c]) for c in _MODE_CODES if c in by_code), None)
    if by_code.get("switch") is False:
        mode = "off"
    elif mode is None and "level" in by_code:
        mode = f"level {by_code['level']}"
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
    poll_ttl_seconds = 30.0

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._dp_scales_cache: dict[str, dict[str, int]] = {}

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

    def _get_device_scales(self, cloud: tinytuya.Cloud, dev_id: str) -> dict[str, int]:
        if dev_id not in self._dp_scales_cache:
            try:
                spec_resp = cloud.getdps(dev_id)
                self._dp_scales_cache[dev_id] = parse_tuya_scales(
                    spec_resp if isinstance(spec_resp, dict) else None
                )
            except Exception:  # noqa: BLE001
                self._dp_scales_cache[dev_id] = {}
        return self._dp_scales_cache[dev_id]

    @staticmethod
    def _is_climate_device(category: str, parsed: dict[str, Any] | None = None) -> bool:
        if category.lower() in _CLIMATE_CATEGORIES:
            return True
        if parsed and any(
            parsed[k] is not None for k in ("temperature_c", "humidity_pct", "target_temp_c")
        ):
            return True
        return False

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
            scales = self._get_device_scales(cloud, dev_id) if status_items else {}
            parsed = parse_tuya_status_items(
                status_items if isinstance(status_items, list) else [],
                scales=scales,
            )
            if not self._is_climate_device(category, parsed):
                continue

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
                    sensor_role=_default_tuya_role(dev_type),  # type: ignore[arg-type]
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
            if not self._is_climate_device(category):
                continue
            devices.append(
                ClimateDevice(
                    id=dev_id,
                    name=name,
                    room=_infer_room(dev_id, name, room_map, dev.get("room")),
                    provider=self.provider_id,
                    device_type=_infer_device_type(category, name),
                    sensor_role=_default_tuya_role(_infer_device_type(category, name)),  # type: ignore[arg-type]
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

    async def set_target_temp(self, device_id: str, target_c: float) -> bool:
        """Set Tuya device target temperature via Tinytuya Cloud API."""
        if not self.is_configured() or not self._settings.tuya_api_key.strip():
            return False
        try:
            cloud = self._cloud_client()
            await asyncio.to_thread(
                cloud.set_status,
                device_id,
                [{"code": "temp_set", "value": int(target_c * 10)}],
            )
            self.invalidate_cache()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def set_mode(self, device_id: str, mode: str) -> bool:
        """Set Tuya device mode via Tinytuya Cloud API."""
        if not self.is_configured() or not self._settings.tuya_api_key.strip():
            return False
        try:
            cloud = self._cloud_client()
            await asyncio.to_thread(
                cloud.set_status,
                device_id,
                [{"code": "mode", "value": mode}],
            )
            self.invalidate_cache()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def toggle_power(self, device_id: str, on: bool) -> bool:
        """Turn a Tuya device on or off via Tinytuya Cloud API."""
        if not self.is_configured() or not self._settings.tuya_api_key.strip():
            return False
        try:
            cloud = self._cloud_client()
            await asyncio.to_thread(
                cloud.set_status,
                device_id,
                [{"code": "switch", "value": on}],
            )
            self.invalidate_cache()
            return True
        except Exception:  # noqa: BLE001
            return False
