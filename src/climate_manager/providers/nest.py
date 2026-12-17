"""Google Nest Device Access (Smart Device Management API) provider and OAuth2 helpers."""

from __future__ import annotations

import html
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from climate_manager.config import Settings
from climate_manager.models import ClimateDevice, IntegrationStatus
from climate_manager.providers.base import ClimateProvider

NEST_REDIRECT_URI = "http://127.0.0.1:8000/auth/nest/callback"
NEST_SDM_SCOPE = "https://www.googleapis.com/auth/sdm.service"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
SDM_BASE_URL = "https://smartdevicemanagement.googleapis.com/v1"

_NEST_POLL_TTL_SECONDS = 90.0
_NEST_BACKOFF_BASE = 1.0
_NEST_BACKOFF_MAX = 60.0


def build_nest_login_url(
    project_id: str,
    client_id: str,
    redirect_uri: str = NEST_REDIRECT_URI,
) -> str:
    """Build Google Device Access OAuth2 authorization URL."""
    query = urlencode(
        {
            "redirect_uri": redirect_uri,
            "access_type": "offline",
            "prompt": "consent",
            "client_id": client_id,
            "response_type": "code",
            "scope": NEST_SDM_SCOPE,
        }
    )
    return f"https://nestservices.google.com/partnerconnections/{project_id}/auth?{query}"


async def exchange_nest_code(
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str = NEST_REDIRECT_URI,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Exchange a Google OAuth authorization code for access and refresh tokens."""
    form_data = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=15.0)
    try:
        resp = await http.post(GOOGLE_TOKEN_URL, data=form_data)
        resp.raise_for_status()
        data = resp.json()
    finally:
        if owns_client:
            await http.aclose()

    access_token = str(data.get("access_token") or "")
    refresh_token = str(data.get("refresh_token") or "")
    expires_in = int(data.get("expires_in") or 3600)
    if not access_token:
        raise RuntimeError("Google OAuth token response did not include access_token.")
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_in": expires_in,
    }


def render_nest_token_html(tokens: dict[str, Any]) -> str:
    """Render an HTML snippet displaying NEST_REFRESH_TOKEN ready to copy into .env."""
    rt = html.escape(str(tokens.get("refresh_token") or ""))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Google Nest OAuth Connected</title>
  <style>
    body {{
      font-family: system-ui, sans-serif;
      background: #0b1120;
      color: #f1f5f9;
      padding: 32px;
    }}
    .card {{
      max-width: 720px;
      margin: 0 auto;
      background: #111827;
      border: 1px solid #263248;
      border-radius: 12px;
      padding: 24px;
    }}
    pre {{
      background: #1e293b;
      padding: 14px;
      border-radius: 8px;
      overflow-x: auto;
      color: #7dd3fc;
    }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Google Nest OAuth Connected</h1>
    <p>
      Tokens have been cached in memory for this running server.
      Paste this into <code>.env</code> and ensure <code>nest</code> is in
      <code>CLIMATE_PROVIDERS</code>:
    </p>
    <pre>NEST_REFRESH_TOKEN={rt}</pre>
  </div>
</body>
</html>"""


class NestProvider(ClimateProvider):
    """Connects to Google Nest thermostats via the Smart Device Management (SDM) API."""

    provider_id = "nest"
    display_name = "Google Nest (SDM)"
    supported_capabilities = ["discover", "temperature", "humidity", "target_temperature", "mode"]
    poll_ttl_seconds = _NEST_POLL_TTL_SECONDS

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._refresh_token: str | None = (settings.nest_refresh_token or "").strip() or None
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0
        self._cached_device_name: str | None = None
        self._last_good_readings: list[ClimateDevice] | None = None
        self._backoff_until: float = 0.0

    def update_tokens(
        self,
        access_token: str,
        refresh_token: str | None = None,
        expires_in: int = 3600,
    ) -> None:
        """Cache Nest OAuth access and refresh tokens in memory."""
        if access_token.strip():
            self._access_token = access_token.strip()
            self._token_expires_at = time.monotonic() + max(60, expires_in)
        if refresh_token and refresh_token.strip():
            self._refresh_token = refresh_token.strip()

    def is_configured(self) -> bool:
        return bool(
            (self._settings.nest_project_id or "").strip()
            and (self._settings.nest_client_id or "").strip()
            and (self._settings.nest_client_secret or "").strip()
            and (self._refresh_token or self._access_token)
        )

    async def _refresh_access_token(self, client: httpx.AsyncClient) -> str:
        if not self._refresh_token:
            raise RuntimeError("NEST_REFRESH_TOKEN is not configured.")
        resp = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": self._settings.nest_client_id or "",
                "client_secret": self._settings.nest_client_secret or "",
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        access_token = str(data.get("access_token") or "")
        if not access_token:
            raise RuntimeError("Google refresh response missing access_token.")
        expires_in = int(data.get("expires_in") or 3600)
        self.update_tokens(access_token=access_token, expires_in=expires_in)
        return access_token

    async def _ensure_access_token(self, client: httpx.AsyncClient) -> str:
        if self._access_token and time.monotonic() < self._token_expires_at - 30:
            return self._access_token
        return await self._refresh_access_token(client)

    async def _fetch_sdm_devices(self) -> list[dict[str, Any]]:
        project_id = (self._settings.nest_project_id or "").strip()

        # If we have a cached device name, poll that single device to save SDM quota.
        if self._cached_device_name:
            url = f"{SDM_BASE_URL}/{self._cached_device_name}"
            async with httpx.AsyncClient(timeout=15.0) as client:
                for attempt in range(2):
                    token = await self._ensure_access_token(client)
                    resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
                    if resp.status_code == 429:
                        self._backoff_until = time.monotonic() + _NEST_BACKOFF_BASE
                        raise RuntimeError("Nest SDM rate-limited (429)")
                    if resp.status_code == 401 and attempt == 0 and self._refresh_token:
                        self._access_token = None
                        continue
                    resp.raise_for_status()
                    payload = resp.json()
                    return [payload] if isinstance(payload, dict) else []
        # Fall back to full device list discovery.
        url = f"{SDM_BASE_URL}/enterprises/{project_id}/devices"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for attempt in range(2):
                token = await self._ensure_access_token(client)
                resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
                if resp.status_code == 429:
                    self._backoff_until = time.monotonic() + _NEST_BACKOFF_BASE
                    raise RuntimeError("Nest SDM rate-limited (429)")
                if resp.status_code == 401 and attempt == 0 and self._refresh_token:
                    self._access_token = None
                    continue
                resp.raise_for_status()
                payload = resp.json()
                devices = payload.get("devices", []) if isinstance(payload, dict) else []
                # Cache the first thermostat's name for future single-device polls.
                if devices and isinstance(devices, list):
                    for d in devices:
                        if isinstance(d, dict) and d.get("type") == "sdm.devices.types.THERMOSTAT":
                            self._cached_device_name = str(d.get("name", ""))
                            break
                return devices if isinstance(devices, list) else []
        return []

    def _parse_device(self, raw: dict[str, Any], include_telemetry: bool) -> ClimateDevice | None:
        if raw.get("type") != "sdm.devices.types.THERMOSTAT":
            return None

        full_name = str(raw.get("name") or "")
        if not full_name:
            return None
        short_id = full_name.rsplit("/", 1)[-1]

        room_map = self._settings.nest_room_map
        parent_room = None
        for rel in raw.get("parentRelations", []) or []:
            if isinstance(rel, dict) and rel.get("displayName"):
                parent_room = str(rel["displayName"])
                break
        room = room_map.get(short_id) or room_map.get(full_name) or parent_room or "Unassigned"

        traits = raw.get("traits") if isinstance(raw.get("traits"), dict) else {}
        custom_name = str(traits.get("sdm.devices.traits.Info", {}).get("customName") or "").strip()
        name = custom_name or f"{room} Thermostat"

        temp_c: float | None = None
        humidity_pct: float | None = None
        target_temp_c: float | None = None
        mode: str | None = None

        if include_telemetry:
            raw_temp = traits.get("sdm.devices.traits.Temperature", {}).get(
                "ambientTemperatureCelsius"
            )
            if isinstance(raw_temp, int | float):
                temp_c = round(float(raw_temp), 1)

            raw_hum = traits.get("sdm.devices.traits.Humidity", {}).get("ambientHumidityPercent")
            if isinstance(raw_hum, int | float):
                humidity_pct = round(float(raw_hum), 1)

            t_mode = str(traits.get("sdm.devices.traits.ThermostatMode", {}).get("mode") or "")
            hvac_status = str(
                traits.get("sdm.devices.traits.ThermostatHvac", {}).get("status") or ""
            )
            base_mode = t_mode.lower() if t_mode else None
            hvac_lower = hvac_status.lower()
            if base_mode and base_mode != "off" and hvac_lower in ("heating", "cooling"):
                mode = f"{base_mode}:{hvac_lower}"
            else:
                mode = base_mode

            setpoint = traits.get("sdm.devices.traits.ThermostatTemperatureSetpoint", {})
            if isinstance(setpoint, dict):
                raw_target = (
                    setpoint.get("coolCelsius")
                    if base_mode == "cool"
                    else setpoint.get("heatCelsius")
                )
                if raw_target is None:
                    raw_target = setpoint.get("heatCelsius") or setpoint.get("coolCelsius")
                if isinstance(raw_target, int | float):
                    target_temp_c = round(float(raw_target), 1)

        connectivity = traits.get("sdm.devices.traits.Connectivity", {}).get("status", "ONLINE")
        online = str(connectivity).upper() != "OFFLINE"

        return ClimateDevice(
            id=short_id,
            name=name,
            room=room,
            provider=self.provider_id,
            device_type="thermostat",
            sensor_role="reference",
            online=online,
            temperature_c=temp_c,
            humidity_pct=humidity_pct,
            target_temp_c=target_temp_c,
            mode=mode,
            capabilities=["temperature", "humidity", "target_temperature", "mode"],
            source_model="Google Nest Thermostat",
        )

    async def status(self) -> IntegrationStatus:
        if not self.is_configured():
            return IntegrationStatus(
                id=self.provider_id,
                name=self.display_name,
                status="unconfigured",
                enabled=True,
                message=(
                    "Set NEST_PROJECT_ID, NEST_CLIENT_ID, NEST_CLIENT_SECRET, and "
                    "NEST_REFRESH_TOKEN in .env (or visit /auth/nest/login)."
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
                message=f"Connected ({len(devices)} thermostat(s) discovered).",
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

    async def discover_devices(self) -> list[ClimateDevice]:
        if not self.is_configured():
            return []
        raw_devices = await self._fetch_sdm_devices()
        return [
            d
            for raw in raw_devices
            if (d := self._parse_device(raw, include_telemetry=False)) is not None
        ]

    async def get_readings(self) -> list[ClimateDevice]:
        if not self.is_configured():
            return []

        # If in backoff, serve last known good readings with original timestamps.
        if time.monotonic() < self._backoff_until:
            if self._last_good_readings is not None:
                return self._last_good_readings
            return []

        try:
            raw_devices = await self._fetch_sdm_devices()
            readings = [
                d
                for raw in raw_devices
                if (d := self._parse_device(raw, include_telemetry=True)) is not None
            ]
            self._last_good_readings = readings
            self._backoff_until = 0.0
            return readings
        except RuntimeError as exc:
            if "429" in str(exc):
                backoff = min(_NEST_BACKOFF_MAX, _NEST_BACKOFF_BASE * 2)
                self._backoff_until = time.monotonic() + backoff
                if self._last_good_readings is not None:
                    return self._last_good_readings
                return []
            raise

    async def set_target_temp(self, device_id: str, target_c: float) -> bool:
        """Set Nest thermostat target temperature via SDM API."""
        if not self.is_configured():
            return False
        try:
            url = f"{SDM_BASE_URL}/{device_id}:executeCommand"
            async with httpx.AsyncClient(timeout=15.0) as client:
                token = await self._ensure_access_token(client)
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "command": "sdm.devices.commands.ThermostatTemperatureSetpoint.SetHeat",
                        "params": {"heatCelsius": target_c},
                    },
                )
                resp.raise_for_status()
            self.invalidate_cache()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def set_mode(self, device_id: str, mode: str) -> bool:
        """Set Nest thermostat mode via SDM API."""
        if not self.is_configured():
            return False
        try:
            url = f"{SDM_BASE_URL}/{device_id}:executeCommand"
            async with httpx.AsyncClient(timeout=15.0) as client:
                token = await self._ensure_access_token(client)
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "command": "sdm.devices.commands.ThermostatMode.SetMode",
                        "params": {"mode": mode.upper()},
                    },
                )
                resp.raise_for_status()
            self.invalidate_cache()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def toggle_power(self, device_id: str, on: bool) -> bool:
        """Turn Nest thermostat on/off via SDM API."""
        return await self.set_mode(device_id, "heat" if on else "off")
