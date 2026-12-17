"""Tests for providers, normalization, and room summaries."""

from __future__ import annotations

import base64
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from climate_manager.app import create_app
from climate_manager.config import Settings
from climate_manager.models import ClimateDevice
from climate_manager.providers import build_registry
from climate_manager.providers.base import summarize_rooms
from climate_manager.providers.ewelink import EwelinkProvider, sign_ewelink
from climate_manager.providers.nest import NestProvider
from climate_manager.providers.smart_m_air import INDOOR_TEMP_LIST, SmartMAirProvider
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


@pytest.mark.anyio
async def test_ewelink_provider_parses_trvzb_filters_bridge_and_overrides_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-at"
        assert request.headers["X-CK-Appid"] == "test-appid"
        if request.url.path == "/v2/family":
            return httpx.Response(
                200,
                json={
                    "error": 0,
                    "data": {
                        "familyList": [
                            {
                                "id": "fam-1",
                                "roomList": [
                                    {"id": "room-lounge", "name": "Lounge"},
                                    {"id": "room-study", "name": "Study"},
                                ],
                            }
                        ]
                    },
                },
            )
        if request.url.path == "/v2/device/thing":
            return httpx.Response(
                200,
                json={
                    "error": 0,
                    "data": {
                        "thingList": [
                            {
                                "itemType": 1,
                                "itemData": {
                                    "deviceid": "trv-lounge",
                                    "name": "Lounge TRVZB",
                                    "productModel": "TRVZB",
                                    "online": True,
                                    "family": {"roomid": "room-lounge"},
                                    "params": {
                                        "temperature": 205,
                                        "curTargetTemp": 210,
                                        "workMode": "2",
                                        "workState": "1",
                                        "battery": 88,
                                    },
                                },
                            },
                            {
                                "itemType": 2,
                                "itemData": {
                                    "deviceid": "trv-shared",
                                    "name": "Master TRVZB",
                                    "productModel": "TRVZB",
                                    "online": True,
                                    "family": {"roomid": "room-study"},
                                    "params": {
                                        "temperature": 192,
                                        "manTargetTemp": 195,
                                        "workMode": "0",
                                        "workState": 0,
                                        "battery": 74,
                                    },
                                },
                            },
                            {
                                "itemType": 3,
                                "itemData": {
                                    "deviceid": "trv-off",
                                    "name": "Spare TRVZB",
                                    "productModel": "TRVZB",
                                    "online": False,
                                    "params": {
                                        "temperature": 170,
                                        "autoTargetTemp": 180,
                                        "workMode": "1",
                                        "workState": "0",
                                        "battery": 60,
                                    },
                                },
                            },
                            {
                                "itemType": 1,
                                "itemData": {
                                    "deviceid": "zb-bridge",
                                    "name": "Zigbee Bridge Pro",
                                    "productModel": "ZBBridge-P",
                                    "online": True,
                                    "params": {"led": "on", "rssi": -54},
                                },
                            },
                        ]
                    },
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "climate_manager.providers.ewelink.httpx.AsyncClient",
        lambda **kwargs: real_async_client(**{"transport": transport, **kwargs}),
    )

    settings = Settings(
        _env_file=None,
        climate_providers="ewelink",
        ewelink_region="eu",
        ewelink_app_id="test-appid",
        ewelink_app_secret="test-secret",
        ewelink_access_token="test-at",
        ewelink_room_map_json='{"trv-shared": "Master Bedroom"}',
    )
    registry = build_registry(settings)
    statuses = await registry.integration_statuses()
    ewelink_status = next(s for s in statuses if s.id == "ewelink")
    assert ewelink_status.status == "connected"
    assert ewelink_status.device_count == 3

    devices = await registry.read_all()
    assert [d.id for d in devices] == ["trv-lounge", "trv-shared", "trv-off"]

    lounge, master, spare = devices
    assert lounge.room == "Lounge"
    assert lounge.device_type == "thermostat"
    assert lounge.temperature_c == 20.5
    assert lounge.target_temp_c == 21.0
    assert lounge.mode == "auto:heating"
    assert lounge.battery_pct == 88
    assert lounge.capabilities == ["temperature", "target_temperature", "mode", "battery"]

    assert master.room == "Master Bedroom"
    assert master.temperature_c == 19.2
    assert master.target_temp_c == 19.5
    assert master.mode == "manual"
    assert master.battery_pct == 74

    assert spare.room == "Unassigned"
    assert spare.online is False
    assert spare.target_temp_c == 18.0
    assert spare.mode == "off"


@pytest.mark.anyio
async def test_ewelink_provider_refreshes_token_on_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/v2/user/refresh":
            assert request.headers["Authorization"].startswith("Sign ")
            return httpx.Response(200, json={"error": 0, "data": {"at": "fresh-at", "rt": "rt-2"}})
        if request.headers.get("Authorization") == "Bearer expired-at":
            return httpx.Response(401, json={"error": 401, "msg": "expired"})
        assert request.headers.get("Authorization") == "Bearer fresh-at"
        if request.url.path == "/v2/family":
            return httpx.Response(200, json={"error": 0, "data": {"familyList": []}})
        if request.url.path == "/v2/device/thing":
            return httpx.Response(200, json={"error": 0, "data": {"thingList": []}})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "climate_manager.providers.ewelink.httpx.AsyncClient",
        lambda **kwargs: real_async_client(**{"transport": transport, **kwargs}),
    )

    settings = Settings(
        _env_file=None,
        climate_providers="ewelink",
        ewelink_app_id="app-id",
        ewelink_app_secret="app-sec",
        ewelink_access_token="expired-at",
        ewelink_refresh_token="rt-1",
    )
    provider = EwelinkProvider(settings)
    assert await provider.get_readings() == []
    assert "POST /v2/user/refresh" in calls
    assert provider._access_token == "fresh-at"
    assert provider._refresh_token == "rt-2"


@pytest.mark.anyio
async def test_ewelink_oauth_login_and_callback_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/user/oauth/token"
        assert request.headers["X-CK-Appid"] == "app-id"
        assert len(request.headers["X-CK-Nonce"]) == 8
        expected_sig = sign_ewelink("app-sec", request.content.decode("utf-8"))
        assert request.headers["Authorization"] == f"Sign {expected_sig}"
        return httpx.Response(
            200,
            json={"error": 0, "data": {"accessToken": "oauth-at", "refreshToken": "oauth-rt"}},
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "climate_manager.providers.ewelink.httpx.AsyncClient",
        lambda **kwargs: real_async_client(**{"transport": transport, **kwargs}),
    )

    settings = Settings(
        _env_file=None,
        climate_providers="ewelink",
        ewelink_region="eu",
        ewelink_app_id="app-id",
        ewelink_app_secret="app-sec",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client:
            login_resp = await client.get("/auth/ewelink/login", follow_redirects=False)
            assert login_resp.status_code == 302
            location = login_resp.headers["location"]
            parsed = urlparse(location)
            assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == (
                "https://c2ccdn.coolkit.cc/oauth/index.html"
            )
            qs = parse_qs(parsed.query)
            assert qs["clientId"] == ["app-id"]
            assert qs["redirectUrl"] == ["https://127.0.0.1:8000/auth/ewelink/callback"]
            assert qs["grantType"] == ["authorization_code"]
            assert len(qs["nonce"][0]) == 8
            expected_login_sig = sign_ewelink("app-sec", f"app-id_{qs['seq'][0]}")
            assert login_resp.headers["Authorization"] == f"Sign {expected_login_sig}"

            cb_resp = await client.get(
                "/auth/ewelink/callback",
                params={"code": "auth-code-123"},
                headers={"Accept": "application/json"},
            )
            assert cb_resp.status_code == 200
            assert cb_resp.json() == {
                "EWELINK_REGION": "eu",
                "EWELINK_ACCESS_TOKEN": "oauth-at",
                "EWELINK_REFRESH_TOKEN": "oauth-rt",
            }


def _build_wfrac_stat(
    power_on: bool,
    mode_bits: int,
    target_temp_c: float,
    indoor_temp_idx: int,
) -> str:
    """Construct a valid base64 WF-RAC airconStat payload matching pywfrac layout."""
    buf = bytearray(18 + 1 + 2 + 18 + 1 + 4 + 2)
    buf[18] = 0  # start_length = 0 * 4 + 21 = 21
    start = 21
    buf[start + 2] = (1 if power_on else 0) | mode_bits
    buf[start + 4] = int(target_temp_c * 2)
    trailer = start + 19
    buf[trailer] = 0x80  # -128 signed
    buf[trailer + 1] = 32  # indoor temp tag
    buf[trailer + 2] = indoor_temp_idx
    buf[trailer + 3] = 0
    return base64.b64encode(bytes(buf)).decode("ascii")


@pytest.mark.anyio
async def test_smart_m_air_provider_decodes_units_and_handles_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    heat_idx = INDOOR_TEMP_LIST.index(19.5)
    cool_idx = INDOOR_TEMP_LIST.index(23.0)
    off_idx = INDOOR_TEMP_LIST.index(17.0)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.port == 51443
        assert request.url.path == "/beaver/command/getAirconStat"
        host = request.url.host
        if host == "192.168.1.21":
            return httpx.Response(
                200,
                json={
                    "result": 0,
                    "contents": {
                        "airconId": "wfrac-id-1234",
                        "airconStat": _build_wfrac_stat(True, 16, 21.5, heat_idx),
                    },
                },
            )
        if host == "192.168.1.17":
            return httpx.Response(
                200,
                json={
                    "result": 0,
                    "contents": {
                        "airconId": "wfrac-id-5678",
                        "airconStat": _build_wfrac_stat(True, 8, 20.0, cool_idx),
                    },
                },
            )
        if host == "192.168.1.18":
            return httpx.Response(
                200,
                json={
                    "result": 0,
                    "contents": {
                        "airconId": "wfrac-id-90ab",
                        "airconStat": _build_wfrac_stat(False, 16, 18.0, off_idx),
                    },
                },
            )
        raise httpx.ConnectTimeout("Timed out", request=request)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "climate_manager.providers.smart_m_air.httpx.AsyncClient",
        lambda **kwargs: real_async_client(**{"transport": transport, **kwargs}),
    )

    settings = Settings(
        _env_file=None,
        climate_providers="smart_m_air",
        smart_m_air_ips="192.168.1.21,192.168.1.17,192.168.1.18,192.168.1.99",
        smart_m_air_room_map_json='{"192.168.1.21":"Lounge","wfrac-id-5678":"Study"}',
    )
    registry = build_registry(settings)
    statuses = await registry.integration_statuses()
    sma_status = next(s for s in statuses if s.id == "smart_m_air")
    assert sma_status.status == "connected"
    assert sma_status.device_count == 4

    devices = await registry.read_all()
    assert len(devices) == 4
    d21, d17, d18, d99 = devices

    assert d21.name == "Mitsubishi AC (192.168.1.21 · 1234)"
    assert d21.room == "Lounge"
    assert d21.device_type == "ac"
    assert d21.sensor_role == "ac_intake"
    assert d21.online is True
    assert d21.temperature_c == 19.5
    assert d21.target_temp_c == 21.5
    assert d21.mode == "heat"

    assert d17.room == "Study"
    assert d17.mode == "cool"
    assert d17.temperature_c == 23.0
    assert d17.target_temp_c == 20.0

    assert d18.room == "Unassigned"
    assert d18.online is True
    assert d18.mode == "off"

    assert d99.name == "Mitsubishi AC (192.168.1.99)"
    assert d99.online is False
    assert d99.temperature_c is None


@pytest.mark.anyio
async def test_smart_m_air_empty_ips_reports_planned() -> None:
    provider = SmartMAirProvider(Settings(_env_file=None, climate_providers="smart_m_air"))
    status = await provider.status()
    assert status.status == "planned"
    assert status.enabled is False


@pytest.mark.anyio
async def test_nest_provider_and_oauth_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com" and request.url.path == "/token":
            body = request.content.decode("utf-8")
            if "grant_type=authorization_code" in body:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "nest-at-1",
                        "refresh_token": "nest-rt-1",
                        "expires_in": 3600,
                    },
                )
            return httpx.Response(
                200,
                json={"access_token": "nest-at-refreshed", "expires_in": 3600},
            )
        if request.url.host == "smartdevicemanagement.googleapis.com":
            assert request.headers["Authorization"] == "Bearer nest-at-refreshed"
            return httpx.Response(
                200,
                json={
                    "devices": [
                        {
                            "name": "enterprises/proj-1/devices/nest-hall-1",
                            "type": "sdm.devices.types.THERMOSTAT",
                            "parentRelations": [{"displayName": "Hallway"}],
                            "traits": {
                                "sdm.devices.traits.Info": {"customName": "Hall Nest"},
                                "sdm.devices.traits.Temperature": {
                                    "ambientTemperatureCelsius": 19.6
                                },
                                "sdm.devices.traits.Humidity": {"ambientHumidityPercent": 47},
                                "sdm.devices.traits.ThermostatMode": {"mode": "HEAT"},
                                "sdm.devices.traits.ThermostatHvac": {"status": "HEATING"},
                                "sdm.devices.traits.ThermostatTemperatureSetpoint": {
                                    "heatCelsius": 20.5
                                },
                            },
                        },
                        {
                            "name": "enterprises/proj-1/devices/nest-cam-1",
                            "type": "sdm.devices.types.CAMERA",
                            "traits": {},
                        },
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "climate_manager.providers.nest.httpx.AsyncClient",
        lambda **kwargs: real_async_client(**{"transport": transport, **kwargs}),
    )

    settings = Settings(
        _env_file=None,
        climate_providers="nest",
        nest_project_id="proj-1",
        nest_client_id="client-1",
        nest_client_secret="secret-1",
        nest_refresh_token="rt-initial",
        nest_room_map_json='{"nest-hall-1":"Hall"}',
    )
    provider = NestProvider(settings)
    devices = await provider.get_readings()
    assert len(devices) == 1
    nest = devices[0]
    assert nest.id == "nest-hall-1"
    assert nest.name == "Hall Nest"
    assert nest.room == "Hall"
    assert nest.sensor_role == "reference"
    assert nest.temperature_c == 19.6
    assert nest.humidity_pct == 47.0
    assert nest.target_temp_c == 20.5
    assert nest.mode == "heat:heating"

    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as client:
            login_resp = await client.get("/auth/nest/login", follow_redirects=False)
            assert login_resp.status_code == 302
            parsed = urlparse(login_resp.headers["location"])
            assert parsed.netloc == "nestservices.google.com"
            qs = parse_qs(parsed.query)
            assert qs["client_id"] == ["client-1"]
            assert qs["scope"] == ["https://www.googleapis.com/auth/sdm.service"]

            cb_resp = await client.get(
                "/auth/nest/callback",
                params={"code": "google-code-1"},
                headers={"Accept": "application/json"},
            )
            assert cb_resp.status_code == 200
            assert cb_resp.json() == {"NEST_REFRESH_TOKEN": "nest-rt-1"}


def test_sensor_role_priority_zone_coupling_and_conflict_detection() -> None:
    devices = [
        ClimateDevice(
            id="lounge-ref",
            name="Lounge Sensor",
            room="Lounge",
            provider="tuya",
            device_type="sensor",
            sensor_role="reference",
            temperature_c=20.2,
        ),
        ClimateDevice(
            id="lounge-trv",
            name="Lounge TRV",
            room="Lounge",
            provider="ewelink",
            device_type="thermostat",
            sensor_role="trv_local",
            temperature_c=24.8,
            mode="auto:heating",
        ),
        ClimateDevice(
            id="dining-trv",
            name="Dining TRV",
            room="Dining Room",
            provider="ewelink",
            device_type="thermostat",
            sensor_role="trv_local",
            temperature_c=23.5,
            mode="manual",
        ),
        ClimateDevice(
            id="emma-ref",
            name="Emma Sensor",
            room="Emma room",
            provider="tuya",
            device_type="sensor",
            sensor_role="reference",
            temperature_c=19.4,
        ),
        ClimateDevice(
            id="emma-ac",
            name="Emma Loft AC",
            room="Emma room",
            provider="smart_m_air",
            device_type="ac",
            sensor_role="auxiliary",
            temperature_c=26.0,
            mode="cool",
        ),
        ClimateDevice(
            id="emma-trv",
            name="Emma TRV",
            room="Emma room",
            provider="ewelink",
            device_type="thermostat",
            sensor_role="trv_local",
            temperature_c=22.0,
            mode="auto:heating",
        ),
        ClimateDevice(
            id="study-ac",
            name="Study AC",
            room="Study",
            provider="smart_m_air",
            device_type="ac",
            sensor_role="ac_intake",
            temperature_c=21.1,
            mode="off",
        ),
    ]

    rooms = {r.room: r for r in summarize_rooms(devices)}

    assert rooms["Lounge"].zone_group == "living_space"
    assert rooms["Lounge"].temperature_c == 20.2
    assert rooms["Lounge"].alert is None

    assert rooms["Dining Room"].zone_group == "living_space"
    assert rooms["Dining Room"].temperature_c == 20.2  # Inherited from Lounge reference

    assert rooms["Emma room"].zone_group == "loft_ducted_ac"
    assert rooms["Emma room"].temperature_c == 19.4  # Reference beats auxiliary AC & trv_local
    assert rooms["Emma room"].alert is not None

    assert rooms["Study"].zone_group == "loft_ducted_ac"
    assert rooms["Study"].alert is not None  # Cross-room zone conflict in loft_ducted_ac


@pytest.mark.anyio
async def test_device_role_overrides_applied_in_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": 0,
                "contents": {
                    "airconId": "loft-ac-1",
                    "airconStat": _build_wfrac_stat(True, 16, 20.0, INDOOR_TEMP_LIST.index(25.0)),
                },
            },
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "climate_manager.providers.smart_m_air.httpx.AsyncClient",
        lambda **kwargs: real_async_client(**{"transport": transport, **kwargs}),
    )

    settings = Settings(
        _env_file=None,
        climate_providers="smart_m_air",
        smart_m_air_ips="192.168.1.18",
        smart_m_air_room_map_json='{"192.168.1.18":"Emma room"}',
        device_role_overrides_json='{"192.168.1.18":"auxiliary"}',
    )
    devices = await build_registry(settings).read_all()
    assert len(devices) == 1
    assert devices[0].sensor_role == "auxiliary"
