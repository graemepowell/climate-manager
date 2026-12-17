"""eWeLink Open API v2 provider adapter and OAuth2 signing helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import secrets
import string
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from climate_manager.config import Settings
from climate_manager.models import ClimateDevice, IntegrationStatus
from climate_manager.providers.base import ClimateProvider

EWELINK_OAUTH_URL = "https://c2ccdn.coolkit.cc/oauth/index.html"
EWELINK_DEFAULT_REDIRECT_URL = "https://127.0.0.1:8000/auth/ewelink/callback"

_WORK_MODE_MAP = {
    "0": "manual",
    "1": "off",
    "2": "auto",
}

_CLIMATE_PARAM_KEYS = (
    "temperature",
    "curTargetTemp",
    "manTargetTemp",
    "autoTargetTemp",
    "workMode",
    "workState",
)


def generate_nonce(length: int = 8) -> str:
    """Return a random alphanumeric nonce string."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def sign_ewelink(app_secret: str, payload: str) -> str:
    """Compute base64-encoded HMAC-SHA256 signature for eWeLink Open API v2."""
    digest = hmac.new(
        app_secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def build_ewelink_login_url(
    app_id: str,
    app_secret: str,
    redirect_url: str = EWELINK_DEFAULT_REDIRECT_URL,
    state: str | None = None,
) -> tuple[str, str]:
    """Build the eWeLink OAuth authorization redirect URL and Sign header."""
    seq = str(int(time.time() * 1000))
    nonce = generate_nonce(8)
    oauth_state = state or secrets.token_urlsafe(16)
    signature = sign_ewelink(app_secret, f"{app_id}_{seq}")

    query = urlencode(
        {
            "clientId": app_id,
            "redirectUrl": redirect_url,
            "grantType": "authorization_code",
            "state": oauth_state,
            "nonce": nonce,
            "seq": seq,
            "authorization": signature,
        }
    )
    return f"{EWELINK_OAUTH_URL}?{query}", f"Sign {signature}"


async def exchange_ewelink_code(
    base_url: str,
    app_id: str,
    app_secret: str,
    code: str,
    redirect_url: str = EWELINK_DEFAULT_REDIRECT_URL,
    client: httpx.AsyncClient | None = None,
) -> dict[str, str]:
    """Exchange an eWeLink OAuth authorization code for access and refresh tokens."""
    payload = {
        "code": code,
        "redirectUrl": redirect_url,
        "grantType": "authorization_code",
    }
    body_str = json.dumps(payload, separators=(",", ":"))
    headers = {
        "Content-Type": "application/json",
        "X-CK-Appid": app_id,
        "X-CK-Nonce": generate_nonce(8),
        "Authorization": f"Sign {sign_ewelink(app_secret, body_str)}",
    }

    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=15.0)
    try:
        resp = await http.post(f"{base_url}/v2/user/oauth/token", content=body_str, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    finally:
        if owns_client:
            await http.aclose()

    if isinstance(data, dict) and data.get("error", 0) not in (0, None):
        raise RuntimeError(f"eWeLink token error {data.get('error')}: {data.get('msg', '')}")

    token_data = data.get("data", data) if isinstance(data, dict) else {}
    access_token = str(token_data.get("accessToken") or token_data.get("at") or "")
    refresh_token = str(token_data.get("refreshToken") or token_data.get("rt") or "")
    if not access_token:
        raise RuntimeError("eWeLink token response did not include accessToken.")
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
    }


def render_token_html(tokens: dict[str, str], region: str) -> str:
    """Render an HTML snippet displaying obtained eWeLink tokens for .env."""
    at = html.escape(tokens.get("access_token", ""))
    rt = html.escape(tokens.get("refresh_token", ""))
    reg = html.escape(region)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>eWeLink OAuth Connected</title>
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
    <h1>eWeLink OAuth Connected</h1>
    <p>
      Tokens have been cached in memory for this running server.
      Paste these into <code>.env</code> to persist across restarts:
    </p>
    <pre>EWELINK_REGION={reg}
EWELINK_ACCESS_TOKEN={at}
EWELINK_REFRESH_TOKEN={rt}</pre>
  </div>
</body>
</html>"""


def _scale_ewelink_temp(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        try:
            val = float(raw.strip())
        except ValueError:
            return None
    elif isinstance(raw, int | float):
        val = float(raw)
    else:
        return None

    if abs(val) > 80:
        return round(val / 10.0, 1)
    return round(val, 1)


def _parse_int(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        return int(raw)
    if isinstance(raw, str):
        try:
            return int(float(raw.strip()))
        except ValueError:
            return None
    return None


def _parse_trv_mode(params: dict[str, Any]) -> str | None:
    work_mode = params.get("workMode")
    base_mode = _WORK_MODE_MAP.get(str(work_mode)) if work_mode is not None else None
    is_heating = str(params.get("workState", "")) == "1"

    if base_mode and is_heating:
        return f"{base_mode}:heating"
    if base_mode:
        return base_mode
    if is_heating:
        return "heating"
    return None


def _is_climate_thing(item_data: dict[str, Any]) -> bool:
    params = item_data.get("params")
    if isinstance(params, dict) and any(k in params for k in _CLIMATE_PARAM_KEYS):
        return True

    model_info = " ".join(str(item_data.get(k, "") or "") for k in ("productModel", "name")).lower()
    if "bridge" in model_info or "gateway" in model_info:
        return False
    return "trv" in model_info


class EwelinkProvider(ClimateProvider):
    """Connects to Sonoff / eWeLink devices via eWeLink Open API v2."""

    provider_id = "ewelink"
    display_name = "eWeLink / Sonoff"
    supported_capabilities = ["discover", "read_temperature", "target_temperature", "mode"]
    poll_ttl_seconds = 30.0

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._access_token: str | None = (settings.ewelink_access_token or "").strip() or None
        self._refresh_token: str | None = (settings.ewelink_refresh_token or "").strip() or None

    def update_tokens(self, access_token: str, refresh_token: str | None = None) -> None:
        """Update cached OAuth tokens in memory."""
        if access_token.strip():
            self._access_token = access_token.strip()
        if refresh_token is not None and refresh_token.strip():
            self._refresh_token = refresh_token.strip()

    def is_configured(self) -> bool:
        return bool((self._settings.ewelink_app_id or "").strip() and self._access_token)

    async def _refresh_access_token(self, client: httpx.AsyncClient) -> bool:
        app_id = (self._settings.ewelink_app_id or "").strip()
        app_secret = (self._settings.ewelink_app_secret or "").strip()
        if not (app_id and app_secret and self._refresh_token):
            return False

        body_str = json.dumps({"rt": self._refresh_token}, separators=(",", ":"))
        headers = {
            "Content-Type": "application/json",
            "X-CK-Appid": app_id,
            "X-CK-Nonce": generate_nonce(8),
            "Authorization": f"Sign {sign_ewelink(app_secret, body_str)}",
        }
        resp = await client.post(
            f"{self._settings.ewelink_base_url}/v2/user/refresh",
            content=body_str,
            headers=headers,
        )
        if resp.status_code != 200:
            return False
        data = resp.json()
        if not isinstance(data, dict) or data.get("error", 0) not in (0, None):
            return False

        token_data = data.get("data", {})
        new_at = str(token_data.get("at") or token_data.get("accessToken") or "")
        new_rt = str(token_data.get("rt") or token_data.get("refreshToken") or "")
        if not new_at:
            return False
        self.update_tokens(new_at, new_rt or None)
        return True

    async def _get_v2(self, client: httpx.AsyncClient, path: str) -> dict[str, Any]:
        app_id = (self._settings.ewelink_app_id or "").strip()
        base_url = self._settings.ewelink_base_url

        for attempt in range(2):
            headers = {
                "Authorization": f"Bearer {self._access_token}",
                "X-CK-Appid": app_id,
            }
            resp = await client.get(f"{base_url}{path}", headers=headers)
            if resp.status_code == 401 and attempt == 0:
                if await self._refresh_access_token(client):
                    continue
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("error") in (401, 402) and attempt == 0:
                if await self._refresh_access_token(client):
                    continue
            if isinstance(payload, dict) and payload.get("error", 0) not in (0, None):
                raise RuntimeError(
                    f"eWeLink API error {payload.get('error')}: {payload.get('msg', '')}"
                )
            return payload if isinstance(payload, dict) else {}

        raise RuntimeError("eWeLink API authentication failed after token refresh.")

    async def _fetch_family_rooms(self, client: httpx.AsyncClient) -> dict[str, str]:
        payload = await self._get_v2(client, "/v2/family")
        data = payload.get("data", {})
        family_list = data.get("familyList", []) if isinstance(data, dict) else []

        rooms: dict[str, str] = {}
        for family in family_list:
            if not isinstance(family, dict):
                continue
            for room in family.get("roomList", []) or []:
                if not isinstance(room, dict):
                    continue
                room_id = room.get("id") or room.get("roomid") or room.get("roomId")
                room_name = room.get("name")
                if room_id and room_name:
                    rooms[str(room_id)] = str(room_name)
        return rooms

    async def _fetch_devices(self, include_telemetry: bool = True) -> list[ClimateDevice]:
        if not self.is_configured():
            return []

        async with httpx.AsyncClient(timeout=15.0) as client:
            room_names = await self._fetch_family_rooms(client)
            thing_payload = await self._get_v2(client, "/v2/device/thing")

        data = thing_payload.get("data", {})
        thing_list = data.get("thingList", []) if isinstance(data, dict) else []
        room_map = self._settings.ewelink_room_map

        devices: list[ClimateDevice] = []
        for entry in thing_list:
            if not isinstance(entry, dict):
                continue
            item_type = entry.get("itemType")
            if item_type not in (1, 2, 3, "1", "2", "3"):
                continue

            item_data = entry.get("itemData")
            if not isinstance(item_data, dict):
                continue
            if not _is_climate_thing(item_data):
                continue

            dev_id = str(item_data.get("deviceid") or item_data.get("id") or "")
            if not dev_id:
                continue

            name = str(item_data.get("name") or dev_id)
            family_info = (
                item_data.get("family") if isinstance(item_data.get("family"), dict) else {}
            )
            raw_room_id = (
                family_info.get("roomid")
                or family_info.get("roomId")
                or item_data.get("roomid")
                or item_data.get("roomId")
                or entry.get("roomId")
            )
            room = (
                room_map.get(dev_id)
                or (room_names.get(str(raw_room_id)) if raw_room_id else None)
                or "Unassigned"
            )

            params = item_data.get("params") if isinstance(item_data.get("params"), dict) else {}
            temp_c = _scale_ewelink_temp(params.get("temperature")) if include_telemetry else None
            raw_target = next(
                (
                    params[k]
                    for k in ("curTargetTemp", "manTargetTemp", "autoTargetTemp")
                    if k in params and params[k] is not None
                ),
                None,
            )
            mode = _parse_trv_mode(params) if include_telemetry else None
            target_temp_c = (
                None
                if mode == "off" or not include_telemetry
                else _scale_ewelink_temp(raw_target)
            )
            battery_pct = _parse_int(params.get("battery")) if include_telemetry else None

            devices.append(
                ClimateDevice(
                    id=dev_id,
                    name=name,
                    room=room,
                    provider=self.provider_id,
                    device_type="thermostat",
                    sensor_role="trv_local",
                    online=bool(item_data.get("online", True)),
                    temperature_c=temp_c,
                    target_temp_c=target_temp_c,
                    mode=mode,
                    battery_pct=battery_pct,
                    capabilities=["temperature", "target_temperature", "mode", "battery"],
                    source_model=str(item_data.get("productModel") or "Sonoff TRVZB"),
                )
            )
        return devices

    async def status(self) -> IntegrationStatus:
        if not self.is_configured():
            return IntegrationStatus(
                id=self.provider_id,
                name=self.display_name,
                status="unconfigured",
                enabled=True,
                message=(
                    "Set EWELINK_APP_ID and EWELINK_ACCESS_TOKEN in .env "
                    "(or visit /auth/ewelink/login) to enable eWeLink."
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

    async def discover_devices(self) -> list[ClimateDevice]:
        return await self._fetch_devices(include_telemetry=False)

    async def get_readings(self) -> list[ClimateDevice]:
        return await self._fetch_devices(include_telemetry=True)

    async def set_target_temp(self, device_id: str, target_c: float) -> bool:
        """Set eWeLink TRV target temperature via Open API v2."""
        if not self.is_configured():
            return False
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                app_id = (self._settings.ewelink_app_id or "").strip()
                body_str = json.dumps(
                    {"params": {"manTargetTemp": target_c}}, separators=(",", ":")
                )
                headers = {
                    "Content-Type": "application/json",
                    "X-CK-Appid": app_id,
                    "X-CK-Nonce": generate_nonce(8),
                    "Authorization": f"Bearer {self._access_token}",
                }
                resp = await client.post(
                    f"{self._settings.ewelink_base_url}/v2/device/{device_id}/command",
                    content=body_str,
                    headers=headers,
                )
                resp.raise_for_status()
            self.invalidate_cache()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def set_mode(self, device_id: str, mode: str) -> bool:
        """Set eWeLink TRV mode via Open API v2."""
        if not self.is_configured():
            return False
        try:
            mode_map = {"off": "0", "manual": "0", "auto": "2"}
            work_mode = mode_map.get(mode.lower(), "2")
            async with httpx.AsyncClient(timeout=15.0) as client:
                app_id = (self._settings.ewelink_app_id or "").strip()
                body_str = json.dumps(
                    {"params": {"workMode": work_mode}}, separators=(",", ":")
                )
                headers = {
                    "Content-Type": "application/json",
                    "X-CK-Appid": app_id,
                    "X-CK-Nonce": generate_nonce(8),
                    "Authorization": f"Bearer {self._access_token}",
                }
                resp = await client.post(
                    f"{self._settings.ewelink_base_url}/v2/device/{device_id}/command",
                    content=body_str,
                    headers=headers,
                )
                resp.raise_for_status()
            self.invalidate_cache()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def toggle_power(self, device_id: str, on: bool) -> bool:
        """Turn eWeLink device on/off via Open API v2."""
        return await self.set_mode(device_id, "auto" if on else "off")
