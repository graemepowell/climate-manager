"""Mitsubishi Heavy Industries Smart M-Air (WF-RAC) local LAN provider."""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any

import httpx

from climate_manager.config import Settings
from climate_manager.models import ClimateDevice, IntegrationStatus
from climate_manager.providers.base import ClimateProvider

# Thermistor lookup table from blues-sechseck/pywfrac (MHI WF-RAC indoor sensor)
INDOOR_TEMP_LIST: tuple[float, ...] = (
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -30.0,
    -29.0,
    -28.0,
    -27.0,
    -26.0,
    -25.0,
    -24.0,
    -23.0,
    -22.5,
    -22.0,
    -21.0,
    -20.0,
    -19.5,
    -19.0,
    -18.0,
    -17.5,
    -17.0,
    -16.5,
    -16.0,
    -15.0,
    -14.5,
    -14.0,
    -13.5,
    -13.0,
    -12.5,
    -12.0,
    -11.5,
    -11.0,
    -10.5,
    -10.0,
    -9.5,
    -9.0,
    -8.6,
    -8.3,
    -8.0,
    -7.5,
    -7.0,
    -6.5,
    -6.0,
    -5.6,
    -5.3,
    -5.0,
    -4.5,
    -4.0,
    -3.6,
    -3.3,
    -3.0,
    -2.6,
    -2.3,
    -2.0,
    -1.6,
    -1.3,
    -1.0,
    -0.5,
    0.0,
    0.3,
    0.6,
    1.0,
    1.3,
    1.6,
    2.0,
    2.3,
    2.6,
    3.0,
    3.2,
    3.5,
    3.7,
    4.0,
    4.3,
    4.6,
    5.0,
    5.3,
    5.6,
    6.0,
    6.3,
    6.6,
    7.0,
    7.2,
    7.5,
    7.7,
    8.0,
    8.3,
    8.6,
    9.0,
    9.2,
    9.5,
    9.7,
    10.0,
    10.3,
    10.6,
    11.0,
    11.2,
    11.5,
    11.7,
    12.0,
    12.3,
    12.6,
    13.0,
    13.2,
    13.5,
    13.7,
    14.0,
    14.2,
    14.5,
    14.7,
    15.0,
    15.3,
    15.6,
    16.0,
    16.2,
    16.5,
    16.7,
    17.0,
    17.2,
    17.5,
    17.7,
    18.0,
    18.2,
    18.5,
    18.7,
    19.0,
    19.2,
    19.5,
    19.7,
    20.0,
    20.2,
    20.5,
    20.7,
    21.0,
    21.2,
    21.5,
    21.7,
    22.0,
    22.2,
    22.5,
    22.7,
    23.0,
    23.2,
    23.5,
    23.7,
    24.0,
    24.2,
    24.5,
    24.7,
    25.0,
    25.2,
    25.5,
    25.7,
    26.0,
    26.2,
    26.5,
    26.7,
    27.0,
    27.2,
    27.5,
    27.7,
    28.0,
    28.2,
    28.5,
    28.7,
    29.0,
    29.2,
    29.5,
    29.7,
    30.0,
    30.2,
    30.5,
    30.7,
    31.0,
    31.3,
    31.6,
    32.0,
    32.2,
    32.5,
    32.7,
    33.0,
    33.2,
    33.5,
    33.7,
    34.0,
    34.3,
    34.6,
    35.0,
    35.2,
    35.5,
    35.7,
    36.0,
    36.3,
    36.6,
    37.0,
    37.2,
    37.5,
    37.7,
    38.0,
    38.3,
    38.6,
    39.0,
    39.2,
    39.5,
    39.7,
    40.0,
    40.3,
    40.6,
    41.0,
    41.2,
    41.5,
    41.7,
    42.0,
    42.3,
    42.6,
    43.0,
    43.2,
    43.5,
    43.7,
    44.0,
    44.3,
    44.6,
    45.0,
    45.3,
    45.6,
    46.0,
    46.2,
    46.5,
    46.7,
    47.0,
    47.3,
    47.6,
    48.0,
    48.3,
    48.6,
    49.0,
    49.3,
    49.6,
    50.0,
    50.3,
    50.6,
    51.0,
    51.3,
    51.6,
    52.0,
)

_RCV_MODE_MAP: dict[int, str] = {
    0: "auto",
    8: "cool",
    16: "heat",
    12: "fan",
    4: "dry",
}


def parse_wfrac_aircon_stat(aircon_stat_b64: str) -> dict[str, Any]:
    """Decode base64 contents.airconStat frame from Mitsubishi WF-RAC getAirconStat."""
    raw = base64.b64decode(aircon_stat_b64)
    if len(raw) < 22:
        raise ValueError("WF-RAC airconStat payload too short")

    signed = [b - 256 if b > 127 else b for b in raw]
    start_length = raw[18] * 4 + 21
    if len(signed) < start_length + 18:
        raise ValueError("WF-RAC airconStat header length exceeds payload size")

    content = signed[start_length : start_length + 18]
    power_on = (content[2] & 3) == 1
    op_mode = _RCV_MODE_MAP.get(content[2] & 60, "auto")
    mode = op_mode if power_on else "off"
    target_temp_c = round((content[4] & 0xFF) / 2.0, 1)

    indoor_temp_c: float | None = None
    vals = signed[start_length + 19 : -2] if len(signed) > start_length + 21 else []
    for i in range(0, len(vals) - 3, 4):
        if vals[i] == -128 and vals[i + 1] == 32:
            idx = vals[i + 2] & 0xFF
            indoor_temp_c = INDOOR_TEMP_LIST[idx]
            break

    if indoor_temp_c is None:
        fallback_idx = content[5] & 0xFF
        if 0 < fallback_idx < 0xFF:
            indoor_temp_c = INDOOR_TEMP_LIST[fallback_idx]

    return {
        "online": True,
        "power_on": power_on,
        "mode": mode,
        "target_temp_c": target_temp_c,
        "temperature_c": indoor_temp_c,
    }


class SmartMAirProvider(ClimateProvider):
    """Reads Mitsubishi Heavy Industries WF-RAC air conditioners over local LAN (port 51443)."""

    provider_id = "smart_m_air"
    display_name = "Mitsubishi Smart M-Air (WF-RAC)"
    supported_capabilities = ["discover", "temperature", "target_temperature", "mode"]
    poll_ttl_seconds = 15.0

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def is_configured(self) -> bool:
        return bool(self._settings.smart_m_air_ip_list)

    def _offline_device(self, ip: str) -> ClimateDevice:
        room = self._settings.smart_m_air_room_map.get(ip, "Unassigned")
        return ClimateDevice(
            id=ip,
            name=f"Mitsubishi AC ({ip})",
            room=room,
            provider=self.provider_id,
            device_type="ac",
            sensor_role="ac_intake",
            online=False,
            capabilities=["temperature", "target_temperature", "mode"],
            source_model="WF-RAC",
        )

    async def _post_get_aircon_stat(self, ip: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=3.0) as client:
            try:
                resp = await client.post(
                    f"http://{ip}:51443/beaver/command/getAirconStat",
                    json=payload,
                )
                resp.raise_for_status()
                return resp.json()
            except httpx.RemoteProtocolError:
                async with httpx.AsyncClient(timeout=3.0, verify=False) as tls_client:  # noqa: S501
                    resp = await tls_client.post(
                        f"https://{ip}:51443/beaver/command/getAirconStat",
                        json=payload,
                    )
                    resp.raise_for_status()
                    return resp.json()

    async def _query_unit(self, ip: str) -> ClimateDevice:
        payload = {
            "apiVer": "1.0",
            "command": "getAirconStat",
            "deviceId": self._settings.smart_m_air_device_id,
            "operatorId": self._settings.smart_m_air_operator_id,
            "timestamp": int(time.time()),
        }
        try:
            body = await self._post_get_aircon_stat(ip, payload)
            contents = body.get("contents") if isinstance(body, dict) else None
            if not isinstance(contents, dict) or not contents.get("airconStat"):
                return self._offline_device(ip)

            parsed = parse_wfrac_aircon_stat(str(contents["airconStat"]))
            aircon_id = str(contents.get("airconId") or "").strip()
            room_map = self._settings.smart_m_air_room_map
            room = room_map.get(ip) or (room_map.get(aircon_id) if aircon_id else None)
            name = (
                f"Mitsubishi AC ({ip} · {aircon_id[-4:]})" if aircon_id else f"Mitsubishi AC ({ip})"
            )
            dev_id = aircon_id or ip
            override_role = self._settings.device_role_overrides.get(
                ip
            ) or self._settings.device_role_overrides.get(dev_id)
            sensor_role = (
                override_role
                if override_role in ("reference", "ac_intake", "trv_local", "auxiliary")
                else "ac_intake"
            )
            return ClimateDevice(
                id=dev_id,
                name=name,
                room=room or "Unassigned",
                provider=self.provider_id,
                device_type="ac",
                sensor_role=sensor_role,  # type: ignore[arg-type]
                online=True,
                temperature_c=parsed["temperature_c"],
                target_temp_c=parsed["target_temp_c"],
                mode=parsed["mode"],
                capabilities=["temperature", "target_temperature", "mode"],
                source_model="WF-RAC",
            )
        except Exception:  # noqa: BLE001
            return self._offline_device(ip)

    async def status(self) -> IntegrationStatus:
        ips = self._settings.smart_m_air_ip_list
        if not ips:
            return IntegrationStatus(
                id=self.provider_id,
                name=self.display_name,
                status="planned",
                enabled=False,
                message="Set SMART_M_AIR_IPS in .env to enable local WF-RAC polling.",
                capabilities=self.supported_capabilities,
                device_count=0,
            )

        devices = await self.get_readings()
        online_count = sum(1 for d in devices if d.online)
        return IntegrationStatus(
            id=self.provider_id,
            name=self.display_name,
            status="connected",
            enabled=True,
            message=f"Configured {len(devices)} unit(s) ({online_count} online).",
            capabilities=self.supported_capabilities,
            device_count=len(devices),
        )

    async def discover_devices(self) -> list[ClimateDevice]:
        return await self.get_readings()

    async def get_readings(self) -> list[ClimateDevice]:
        ips = self._settings.smart_m_air_ip_list
        if not ips:
            return []
        return list(await asyncio.gather(*(self._query_unit(ip) for ip in ips)))

    async def _post_set_aircon_stat(self, ip: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=3.0) as client:
            try:
                resp = await client.post(
                    f"http://{ip}:51443/beaver/command/setAirconStat",
                    json=payload,
                )
                resp.raise_for_status()
                return resp.json()
            except httpx.RemoteProtocolError:
                async with httpx.AsyncClient(timeout=3.0, verify=False) as tls_client:
                    resp = await tls_client.post(
                        f"https://{ip}:51443/beaver/command/setAirconStat",
                        json=payload,
                    )
                    resp.raise_for_status()
                    return resp.json()

    async def set_target_temp(self, device_id: str, target_c: float) -> bool:
        """Set WF-RAC AC target temperature via LAN setAirconStat."""
        ips = self._settings.smart_m_air_ip_list
        for ip in ips:
            try:
                payload = {
                    "apiVer": "1.0",
                    "command": "setAirconStat",
                    "deviceId": self._settings.smart_m_air_device_id,
                    "operatorId": self._settings.smart_m_air_operator_id,
                    "timestamp": int(time.time()),
                    "params": {"temp": int(target_c * 2)},
                }
                await self._post_set_aircon_stat(ip, payload)
                self.invalidate_cache()
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def set_mode(self, device_id: str, mode: str) -> bool:
        """Set WF-RAC AC mode via LAN setAirconStat."""
        mode_bits = {"auto": 0, "cool": 8, "heat": 16, "fan": 12, "dry": 4, "off": 0}
        bits = mode_bits.get(mode.lower(), 0)
        ips = self._settings.smart_m_air_ip_list
        for ip in ips:
            try:
                payload = {
                    "apiVer": "1.0",
                    "command": "setAirconStat",
                    "deviceId": self._settings.smart_m_air_device_id,
                    "operatorId": self._settings.smart_m_air_operator_id,
                    "timestamp": int(time.time()),
                    "params": {"mode": bits},
                }
                await self._post_set_aircon_stat(ip, payload)
                self.invalidate_cache()
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def toggle_power(self, device_id: str, on: bool) -> bool:
        """Turn WF-RAC AC on/off via LAN setAirconStat."""
        return await self.set_mode(device_id, "heat" if on else "off")
