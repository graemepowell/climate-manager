"""Built-in mock provider simulating a 10-room multi-vendor home setup."""

from __future__ import annotations

from climate_manager.models import ClimateDevice, IntegrationStatus
from climate_manager.providers.base import ClimateProvider

_MOCK_DEVICES: list[dict[str, object]] = [
    {
        "id": "mock-hall-nest",
        "name": "Hallway Thermostat",
        "room": "Hallway",
        "device_type": "thermostat",
        "temperature_c": 19.8,
        "humidity_pct": 48.0,
        "target_temp_c": 20.0,
        "mode": "heat",
        "source_model": "Mock Nest Learning Thermostat",
        "capabilities": ["read_temperature", "read_humidity", "set_target_temp"],
    },
    {
        "id": "mock-living-ac",
        "name": "Living Room AC",
        "room": "Living Room",
        "device_type": "ac",
        "temperature_c": 21.4,
        "humidity_pct": 45.0,
        "target_temp_c": 21.0,
        "mode": "auto",
        "source_model": "Mock Smart M-Air WF-RAC",
        "capabilities": ["read_temperature", "set_target_temp", "set_mode"],
    },
    {
        "id": "mock-living-trv",
        "name": "Living Room Radiator",
        "room": "Living Room",
        "device_type": "trv",
        "temperature_c": 20.9,
        "target_temp_c": 21.0,
        "mode": "auto",
        "battery_pct": 88,
        "source_model": "Mock Tuya TRV",
        "capabilities": ["read_temperature", "set_target_temp"],
    },
    {
        "id": "mock-kitchen-sensor",
        "name": "Kitchen Temp Sensor",
        "room": "Kitchen",
        "device_type": "sensor",
        "temperature_c": 22.1,
        "humidity_pct": 53.0,
        "battery_pct": 92,
        "source_model": "Mock Tapo T310",
        "capabilities": ["read_temperature", "read_humidity"],
    },
    {
        "id": "mock-office-trv",
        "name": "Office Radiator",
        "room": "Office",
        "device_type": "trv",
        "temperature_c": 20.4,
        "target_temp_c": 20.5,
        "mode": "manual",
        "battery_pct": 76,
        "source_model": "Mock Tuya TRV",
        "capabilities": ["read_temperature", "set_target_temp"],
    },
    {
        "id": "mock-office-heater",
        "name": "Office Smart Heater",
        "room": "Office",
        "device_type": "heater",
        "temperature_c": 20.6,
        "target_temp_c": 21.0,
        "mode": "standby",
        "source_model": "Mock eWeLink Switch + Sensor",
        "capabilities": ["read_temperature", "toggle_power"],
    },
    {
        "id": "mock-bedroom-trv",
        "name": "Main Bedroom Radiator",
        "room": "Main Bedroom",
        "device_type": "trv",
        "temperature_c": 18.6,
        "target_temp_c": 18.5,
        "mode": "eco",
        "battery_pct": 81,
        "source_model": "Mock Tuya TRV",
        "capabilities": ["read_temperature", "set_target_temp"],
    },
    {
        "id": "mock-bedroom-ac",
        "name": "Main Bedroom AC",
        "room": "Main Bedroom",
        "device_type": "ac",
        "temperature_c": 18.9,
        "target_temp_c": 19.0,
        "mode": "off",
        "source_model": "Mock Smart M-Air WF-RAC",
        "capabilities": ["read_temperature", "set_target_temp", "set_mode"],
    },
    {
        "id": "mock-guest-sensor",
        "name": "Guest Room Sensor",
        "room": "Guest Room",
        "device_type": "sensor",
        "temperature_c": 17.4,
        "humidity_pct": 51.0,
        "battery_pct": 65,
        "source_model": "Mock Tapo T315",
        "capabilities": ["read_temperature", "read_humidity"],
    },
    {
        "id": "mock-bathroom-sensor",
        "name": "Bathroom Sensor",
        "room": "Bathroom",
        "device_type": "sensor",
        "temperature_c": 21.8,
        "humidity_pct": 67.0,
        "battery_pct": 79,
        "source_model": "Mock eWeLink SNZB-02",
        "capabilities": ["read_temperature", "read_humidity"],
    },
    {
        "id": "mock-conservatory-sensor",
        "name": "Conservatory Sensor",
        "room": "Conservatory",
        "device_type": "sensor",
        "temperature_c": 15.2,
        "humidity_pct": 58.0,
        "battery_pct": 95,
        "source_model": "Mock Tuya Zigbee Sensor",
        "capabilities": ["read_temperature", "read_humidity"],
    },
    {
        "id": "mock-loft-sensor",
        "name": "Loft Sensor",
        "room": "Loft",
        "device_type": "sensor",
        "temperature_c": 14.1,
        "humidity_pct": 49.0,
        "battery_pct": 54,
        "source_model": "Mock Tapo T310",
        "capabilities": ["read_temperature", "read_humidity"],
    },
    {
        "id": "mock-garage-sensor",
        "name": "Workshop Sensor",
        "room": "Workshop",
        "device_type": "sensor",
        "temperature_c": 12.6,
        "humidity_pct": 62.0,
        "battery_pct": 90,
        "source_model": "Mock eWeLink TH16",
        "capabilities": ["read_temperature", "read_humidity"],
    },
]


class MockProvider(ClimateProvider):
    """Simulates multi-room devices for local development and UI testing."""

    provider_id = "mock"
    display_name = "Simulated House (Mock)"
    supported_capabilities = ["discover", "read_temperature", "read_humidity"]

    def is_configured(self) -> bool:
        return True

    async def status(self) -> IntegrationStatus:
        return IntegrationStatus(
            id=self.provider_id,
            name=self.display_name,
            status="connected",
            enabled=True,
            message="Simulated multi-room climate devices active.",
            capabilities=self.supported_capabilities,
            device_count=len(_MOCK_DEVICES),
        )

    async def discover_devices(self) -> list[ClimateDevice]:
        return [
            ClimateDevice(
                id=str(item["id"]),
                name=str(item["name"]),
                room=str(item["room"]),
                provider=self.provider_id,
                device_type=item["device_type"],  # type: ignore[arg-type]
                sensor_role=_default_mock_role(str(item["device_type"])),
                online=True,
                capabilities=list(item.get("capabilities", [])),  # type: ignore[arg-type]
                source_model=str(item.get("source_model", "")),
            )
            for item in _MOCK_DEVICES
        ]

    async def get_readings(self) -> list[ClimateDevice]:
        return [
            ClimateDevice(
                provider=self.provider_id,
                sensor_role=_default_mock_role(str(item["device_type"])),
                online=True,
                **item,  # type: ignore[arg-type]
            )
            for item in _MOCK_DEVICES
        ]

    async def set_target_temp(self, device_id: str, target_c: float) -> bool:
        """Mock: accept target temp set for any device."""
        return True

    async def set_mode(self, device_id: str, mode: str) -> bool:
        """Mock: accept mode set for any device."""
        return True

    async def toggle_power(self, device_id: str, on: bool) -> bool:
        """Mock: accept power toggle for any device."""
        return True


def _default_mock_role(device_type: str) -> str:
    return {
        "trv": "trv_local",
        "ac": "ac_intake",
        "heater": "auxiliary",
    }.get(device_type, "reference")
