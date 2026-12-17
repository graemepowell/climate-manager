"""3-tier event logger and active notification / conflict detector."""

from __future__ import annotations

import uuid
from collections import deque
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel

from climate_manager.models import RoomSummary
from climate_manager.state import (
    AppState,
    EventEntry,
    EventLevel,
    StateStore,
)

_SHED_ROOMS = frozenset({"office", "workshop", "shed"})


class Notification(BaseModel):
    """Active warning, conflict, or safety notification surfaced to the UI."""

    id: str
    severity: Literal["warning", "error", "info"] = "warning"
    room: str | None = None
    zone: str | None = None
    title: str
    message: str
    recommendation: str
    first_seen: str | None = None
    last_seen: str | None = None
    acknowledged: bool = False


class EventLogger:
    """3-tier logger: persistent standard & 7-day detailed, plus in-memory debug ring."""

    def __init__(self, store: StateStore, debug_maxlen: int = 500) -> None:
        self._store = store
        self._debug_buffer: deque[EventEntry] = deque(maxlen=debug_maxlen)

    def log(
        self,
        level: EventLevel,
        category: str,
        message: str,
        room: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> EventEntry:
        """Record an event in the appropriate tier."""
        entry = EventEntry(
            id=uuid.uuid4().hex[:12],
            level=level,
            category=category,
            message=message,
            room=room,
            details=details or {},
        )
        if level == "debug":
            self._debug_buffer.append(entry)
        else:
            self._store.append_event(entry)
        return entry

    def list_events(self, level: EventLevel = "standard", limit: int = 100) -> list[EventEntry]:
        """Return events filtered by tier, newest first."""
        state = self._store.get_state()
        if level == "standard":
            items = [e for e in state.events if e.level == "standard"]
        elif level == "detailed":
            items = [e for e in state.events if e.level in ("standard", "detailed")]
        else:
            items = [*state.events, *self._debug_buffer]

        items_sorted = sorted(items, key=lambda e: e.timestamp, reverse=True)
        return items_sorted[: max(1, limit)]


def _notification_id(kind: str, key: str) -> str:
    """Build a deterministic notification fingerprint."""
    return f"{kind}:{key.lower().replace(' ', '-')}"


def compute_notifications(
    rooms: list[RoomSummary],
    state: AppState,
    now_iso: str | None = None,
) -> list[Notification]:
    """Derive active climate conflicts, safety limits, and critical offline sensor alerts.

    Each notification gets a deterministic ID. Timestamps (first_seen/last_seen)
    are recorded in StateStore. Resolved notifications have their tracking cleared.
    """
    if now_iso is None:
        now_iso = datetime.now(UTC).isoformat()

    active_ids: set[str] = set()
    notifications: list[Notification] = []
    seen_zone_conflicts: set[str] = set()

    acknowledged = set(state.acknowledged_notifications)

    for room in rooms:
        room_config = state.room_config.get(room.room)
        zone = room_config.zone if room_config else None

        # 1. Heating vs cooling conflict (room or coupled zone)
        if room.alert:
            dedupe_key = room.zone_group or room.room
            if dedupe_key not in seen_zone_conflicts:
                seen_zone_conflicts.add(dedupe_key)
                nid = _notification_id("conflict", dedupe_key)
                active_ids.add(nid)
                scope = room.zone_group or room.room
                ts = state.record_notification(nid, now_iso)
                notifications.append(
                    Notification(
                        id=nid,
                        severity="warning",
                        room=room.room,
                        zone=zone,
                        title=f"Heating & cooling conflict ({scope})",
                        message=room.alert,
                        recommendation=(
                            f"Turn off radiator heating or switch AC to off/fan in {scope}."
                        ),
                        first_seen=ts.first_seen,
                        last_seen=ts.last_seen,
                        acknowledged=nid in acknowledged,
                    )
                )

        # 2. Shed high-limit safety check (zone-driven, not hardcoded room names)
        if (
            zone == "Outbuildings"
            and room.temperature_c is not None
            and room.temperature_c >= state.default_targets.shed_high_limit_c
        ):
            nid = _notification_id("safety", f"{room.room}:high_limit")
            active_ids.add(nid)
            ts = state.record_notification(nid, now_iso)
            notifications.append(
                Notification(
                    id=nid,
                    severity="warning",
                    room=room.room,
                    zone=zone,
                    title=f"Shed high-temperature limit ({room.room})",
                    message=(
                        f"{room.room} reached {room.temperature_c:.1f}°C "
                        f"(limit {state.default_targets.shed_high_limit_c:.1f}°C)."
                    ),
                    recommendation="Turn off Shed heating or vent the room.",
                    first_seen=ts.first_seen,
                    last_seen=ts.last_seen,
                    acknowledged=nid in acknowledged,
                )
            )

        # 3. Offline critical reference sensors
        for dev in room.devices:
            if not dev.online and dev.sensor_role == "reference":
                nid = _notification_id("offline", dev.id)
                active_ids.add(nid)
                ts = state.record_notification(nid, now_iso)
                notifications.append(
                    Notification(
                        id=nid,
                        severity="warning",
                        room=room.room,
                        zone=zone,
                        title=f"Offline reference sensor ({room.room})",
                        message=f"{dev.name} ({dev.provider}) is offline.",
                        recommendation="Check battery, Wi-Fi/Zigbee hub, or power connection.",
                        first_seen=ts.first_seen,
                        last_seen=ts.last_seen,
                        acknowledged=nid in acknowledged,
                    )
                )

    # Prune timestamps for notifications whose physical condition has resolved.
    tracked_ids = set(state.notification_timestamps.keys())
    for nid in tracked_ids - active_ids:
        state.clear_notification_timestamps(nid)

    return notifications
