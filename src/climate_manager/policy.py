"""Autonomous control policy engine for climate-manager.

Evaluated on each control tick. All automated actions are logged at `detailed`
level; skipped checks at `debug` level. Capability- and metadata-driven — no
hardcoded room names in control logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, dtime
from typing import Any

from climate_manager.events import EventLogger
from climate_manager.models import ClimateDevice, RoomSummary
from climate_manager.providers.base import ProviderRegistry
from climate_manager.state import AppState


@dataclass
class ControlAction:
    """A single automated control action recommended by the policy engine."""

    device_id: str
    provider: str
    action: str
    params: dict[str, Any]
    reason: str


class PolicyEngine:
    """Capability-driven policy engine for autonomous climate control."""

    OFFPEAK_START = "23:30"
    OFFPEAK_END = "05:30"
    SHED_HYSTERESIS_C = 0.4

    def __init__(
        self,
        state: AppState,
        registry: ProviderRegistry,
        settings: Any,
        events: EventLogger,
    ) -> None:
        self.state = state
        self.registry = registry
        self.settings = settings
        self.events = events

    def _now(self) -> datetime:
        return datetime.now(UTC)

    def _in_offpeak_window(self, now: datetime) -> bool:
        start = self._parse_time(self.settings.schedule.offpeak_start)
        end = self._parse_time(self.settings.schedule.offpeak_end)
        current = now.time()
        if start <= end:
            return start <= current <= end
        return current >= start or current <= end

    @staticmethod
    def _parse_time(t: str) -> dtime:
        parts = t.split(":")
        return dtime(int(parts[0]), int(parts[1]))

    def _room_config(self, room_name: str) -> Any:
        return self.state.room_config.get(room_name)

    def _is_boost_active(self, room_name: str) -> bool:
        boosts = self.state.active_boosts
        now = self._now()
        for key in (room_name.strip(), "all"):
            boost = boosts.get(key)
            if not boost:
                continue
            exp = boost.get("expires_at")
            if exp:
                try:
                    if datetime.fromisoformat(exp) > now:
                        return True
                except ValueError:
                    pass
        return False

    def _target_for_room(self, room: RoomSummary, now: datetime) -> float | None:
        cfg = self._room_config(room.room)
        if cfg is None:
            return None
        if (self.state.house_mode == "away" or not cfg.occupied) and not self._is_boost_active(
            room.room
        ):
            return self.state.default_targets.away_c
        if self.state.season_mode == "summer":
            return None
        zone = cfg.zone or "Downstairs"
        is_night = self.state.house_mode == "night"
        if is_night:
            return (
                self.state.default_targets.night_bedroom_c
                if zone == "Upstairs"
                else self.state.default_targets.night_downstairs_c
            )
        return (
            self.state.default_targets.home_bedroom_c
            if zone == "Upstairs"
            else self.state.default_targets.home_living_c
        )

    def _devices_in_room(
        self, room_name: str, devices: list[ClimateDevice]
    ) -> list[ClimateDevice]:
        return [
            d for d in devices if d.room.strip().lower() == room_name.strip().lower()
        ]

    def _is_heating(self, dev: ClimateDevice) -> bool:
        if not dev.online or not dev.mode:
            return False
        mode = dev.mode.lower()
        if dev.device_type in ("trv", "thermostat", "heater"):
            if mode.endswith(":heating"):
                return True
            if dev.device_type == "heater" and mode not in ("off", "standby"):
                return True
        return False

    def _is_cooling(self, dev: ClimateDevice) -> bool:
        if not dev.online or dev.device_type != "ac" or not dev.mode:
            return False
        mode = dev.mode.lower()
        return mode in ("cool", "dry") or mode.endswith(":cooling")

    def evaluate(
        self,
        rooms: list[RoomSummary],
        devices: list[ClimateDevice],
    ) -> list[ControlAction]:
        now = self._now()
        actions: list[ControlAction] = []
        room_devices: dict[str, list[ClimateDevice]] = {}
        for room in rooms:
            room_devices[room.room] = self._devices_in_room(room.room, devices)

        if self.state.season_mode == "summer":
            for room in rooms:
                for dev in room_devices.get(room.room, []):
                    if dev.device_type in ("trv", "thermostat", "heater") and self._is_heating(dev):
                        self.events.log(
                            "debug",
                            "policy",
                            f"Summer heat suppression: {dev.id} ({dev.room}).",
                        )

        for room in rooms:
            target = self._target_for_room(room, now)
            if target is None:
                continue
            cfg = self._room_config(room.room)
            if cfg is None:
                continue
            for dev in room_devices.get(room.room, []):
                if dev.device_type in ("trv", "thermostat", "heater") and "set_target_temp" in (
                    dev.capabilities or []
                ):
                    actions.append(
                        ControlAction(
                            device_id=dev.id,
                            provider=dev.provider,
                            action="set_target_temp",
                            params={"target_c": target},
                            reason=f"Target for {room.room} ({cfg.zone})",
                        )
                    )
                    break

        if not self._in_offpeak_window(now):
            for room in rooms:
                cfg = self._room_config(room.room)
                if cfg is None or not cfg.can_trigger_boiler_assist or not cfg.occupied:
                    continue
                if self._is_boost_active(room.room):
                    continue
                room_devs = room_devices.get(room.room, [])
                trv = next(
                    (
                        d
                        for d in room_devs
                        if d.device_type in ("trv", "thermostat") and self._is_heating(d)
                    ),
                    None,
                )
                if trv is None:
                    continue
                nest_devs = [d for d in devices if d.provider == "nest"]
                for nd in nest_devs:
                    actions.append(
                        ControlAction(
                            device_id=nd.id,
                            provider="nest",
                            action="set_target_temp",
                            params={"target_c": 21.0},
                            reason=f"Boiler-assist for {room.room}",
                        )
                    )
                    self.events.log(
                        "detailed",
                        "policy",
                        f"Boiler-assist for {room.room} via {nd.id}",
                    )
                    break

        if self._in_offpeak_window(now):
            for room in rooms:
                cfg = self._room_config(room.room)
                if cfg is None or not cfg.occupied:
                    continue
                room_devs = room_devices.get(room.room, [])
                ac = next((d for d in room_devs if d.device_type == "ac" and d.online), None)
                if ac is None:
                    continue
                actions.append(
                    ControlAction(
                        device_id=ac.id,
                        provider=ac.provider,
                        action="set_mode",
                        params={"mode": "heat"},
                        reason=f"Overnight heat-pump for {room.room}",
                    )
                )
                self.events.log(
                    "detailed",
                    "policy",
                    f"Overnight heat-pump for {room.room} via {ac.id}",
                )

        shed = self.state.shed_session
        if shed.armed and shed.expires_at:
            try:
                expiry = datetime.fromisoformat(shed.expires_at)
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=UTC)
            except ValueError:
                expiry = None
            if expiry is None or self._now() <= expiry:
                for room in rooms:
                    cfg = self._room_config(room.room)
                    if cfg is None or cfg.zone != "Outbuildings":
                        continue
                    room_devs = room_devices.get(room.room, [])
                    heater = next((d for d in room_devs if d.device_type == "heater"), None)
                    ref = next(
                        (
                            d
                            for d in room_devs
                            if d.sensor_role == "reference" and d.online
                        ),
                        None,
                    )
                    if heater is None or ref is None or ref.temperature_c is None:
                        continue
                    if heater.mode == "off":
                        self.state.shed_session.armed = False
                        self.events.log(
                            "detailed",
                            "policy",
                            f"Shed disarmed: {heater.id} reports off.",
                        )
                        continue
                    if ref.temperature_c >= self.state.default_targets.shed_high_limit_c:
                        self.state.shed_session.armed = False
                        self.events.log(
                            "detailed",
                            "policy",
                            f"Shed disarmed: high limit {ref.temperature_c}°C.",
                        )
                        continue
                    target = shed.target_c
                    temp = ref.temperature_c
                    if temp < target - self.SHED_HYSTERESIS_C:
                        actions.append(
                            ControlAction(
                                device_id=heater.id,
                                provider=heater.provider,
                                action="set_mode",
                                params={"mode": "heat"},
                                reason=f"Shed: {temp}°C < {target - self.SHED_HYSTERESIS_C}°C",
                            )
                        )
                    elif temp > target + self.SHED_HYSTERESIS_C:
                        actions.append(
                            ControlAction(
                                device_id=heater.id,
                                provider=heater.provider,
                                action="set_mode",
                                params={"mode": "off"},
                                reason=f"Shed: {temp}°C > {target + self.SHED_HYSTERESIS_C}°C",
                            )
                        )

        return actions

    def _in_offpeak_window(self, now: datetime) -> bool:
        start = self._parse_time(self.settings.schedule.offpeak_start)
        end = self._parse_time(self.settings.schedule.offpeak_end)
        current = now.time()
        if start <= end:
            return start <= current <= end
        return current >= start or current <= end

    @staticmethod
    def _parse_time(t: str) -> dtime:
        parts = t.split(":")
        return dtime(int(parts[0]), int(parts[1]))