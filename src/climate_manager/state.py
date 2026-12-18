"""Atomic JSON-backed persistent state store for climate-manager."""

from __future__ import annotations

import os
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from climate_manager.models import NotificationTimestamp, RoomConfig

SeasonMode = Literal["winter", "summer"]
HouseMode = Literal["home", "night", "away"]
EventLevel = Literal["standard", "detailed", "debug"]


class ScheduleSettings(BaseModel):
    """Editable daily transition and off-peak tariff times."""

    night_start: str = "22:30"
    home_start: str = "07:00"
    offpeak_start: str = "23:30"
    offpeak_end: str = "05:30"


class DefaultTargets(BaseModel):
    """Editable starter setpoint targets (degrees C)."""

    home_living_c: float = 20.0
    home_bedroom_c: float = 19.0
    night_bedroom_c: float = 17.5
    night_downstairs_c: float = 15.5
    away_c: float = 14.0
    shed_office_c: float = 19.0
    shed_high_limit_c: float = 23.0


class ShedSession(BaseModel):
    """Bounded heating/cooling session state for Shed Office."""

    armed: bool = False
    expires_at: str | None = None
    target_c: float = 19.0


class EventEntry(BaseModel):
    """Single structured log entry for standard, detailed, or debug tiers."""

    id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    level: EventLevel = "standard"
    category: str
    message: str
    room: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


# Starter per-room metadata: zone assignments and control flags.
_STARTER_ROOM_CONFIG: dict[str, dict[str, Any]] = {
    "Lounge": {
        "zone": "Downstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Dining Room": {
        "zone": "Downstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": "Lounge",
        "coupled_ac_room": None,
    },
    "Kitchen": {
        "zone": "Downstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "G bedroom": {
        "zone": "Downstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Master Bedroom": {
        "zone": "Upstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Jamie room": {
        "zone": "Upstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Emma room": {
        "zone": "Upstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Study": {
        "zone": "Upstairs",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": "Emma room",
    },
    "Landing": {
        "zone": "Upstairs",
        "occupied": True,
        "can_trigger_boiler_assist": False,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Office": {
        "zone": "Outbuildings",
        "occupied": True,
        "can_trigger_boiler_assist": True,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Workshop": {
        "zone": "Outbuildings",
        "occupied": True,
        "can_trigger_boiler_assist": False,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
    "Garden": {
        "zone": "Outside",
        "occupied": True,
        "can_trigger_boiler_assist": False,
        "coupled_reference_room": None,
        "coupled_ac_room": None,
    },
}


def _default_room_config() -> RoomConfig:
    """Return a RoomConfig with uniform defaults (occupied=True for every room)."""
    return RoomConfig()


class AppState(BaseModel):
    """Root persisted state stored in {state_dir}/state.json."""

    season_mode: SeasonMode = "winter"
    house_mode: HouseMode = "home"
    room_config: dict[str, RoomConfig] = Field(default_factory=dict)
    room_occupancy: dict[str, bool] = Field(default_factory=lambda: {"Emma room": False})
    schedule: ScheduleSettings = Field(default_factory=ScheduleSettings)
    default_targets: DefaultTargets = Field(default_factory=DefaultTargets)
    active_boosts: dict[str, dict[str, Any]] = Field(default_factory=dict)
    manual_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)
    shed_session: ShedSession = Field(default_factory=ShedSession)
    events: list[EventEntry] = Field(default_factory=list)
    acknowledged_notifications: list[str] = Field(default_factory=list)
    notification_timestamps: dict[str, NotificationTimestamp] = Field(
        default_factory=dict
    )


class StateStore:
    """Thread-safe persistent JSON store using atomic file replacement."""

    def __init__(self, state_dir: str | Path = "data") -> None:
        self._dir = Path(state_dir)
        self._path = self._dir / "state.json"
        self._lock = threading.RLock()
        self._state = self._load_or_init()

    @property
    def path(self) -> Path:
        """Return path to the persisted JSON file."""
        return self._path

    def _load_or_init(self) -> AppState:
        self._dir.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            state = AppState()
            self._write_atomic(state)
            return state
        try:
            raw = self._path.read_text(encoding="utf-8")
            return AppState.model_validate_json(raw)
        except Exception:  # noqa: BLE001
            state = AppState()
            self._write_atomic(state)
            return state

    def _prune_state(self, state: AppState) -> None:
        now = datetime.now(UTC)

        # Prune expired boosts
        active: dict[str, dict[str, Any]] = {}
        for key, boost in state.active_boosts.items():
            exp_raw = boost.get("expires_at")
            if isinstance(exp_raw, str):
                try:
                    exp_dt = datetime.fromisoformat(exp_raw)
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=UTC)
                    if exp_dt <= now:
                        continue
                except ValueError:
                    pass
            active[key] = boost
        state.active_boosts = active

        # Retain detailed events for 7 days rolling; cap standard events safely
        cutoff = now - timedelta(days=7)
        kept_events: list[EventEntry] = []
        for entry in state.events:
            ts = entry.timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            if entry.level == "detailed" and ts < cutoff:
                continue
            kept_events.append(entry)
        state.events = kept_events[-2000:]

    def _write_atomic(self, state: AppState) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        self._prune_state(state)
        payload = state.model_dump_json(indent=2)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._dir,
                prefix=".state-",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp_path = tmp.name
            os.replace(tmp_path, self._path)
            tmp_path = None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def get_state(self) -> AppState:
        """Return a deep copy of current state with expired boosts pruned."""
        with self._lock:
            before = dict(self._state.active_boosts)
            self._prune_state(self._state)
            if self._state.active_boosts != before:
                self._write_atomic(self._state)
            return self._state.model_copy(deep=True)

    def update_settings(self, updates: dict[str, Any]) -> AppState:
        """Apply validated partial settings updates and persist atomically."""
        with self._lock:
            state = self._state.model_copy(deep=True)
            if "season_mode" in updates and updates["season_mode"] is not None:
                state.season_mode = updates["season_mode"]
            if "house_mode" in updates and updates["house_mode"] is not None:
                state.house_mode = updates["house_mode"]
                state.manual_overrides.clear()
            if "room_occupancy" in updates and isinstance(updates["room_occupancy"], dict):
                merged = dict(state.room_occupancy)
                for k, v in updates["room_occupancy"].items():
                    merged[str(k)] = bool(v)
                state.room_occupancy = merged
            if "schedule" in updates and isinstance(updates["schedule"], dict):
                sched = state.schedule.model_dump()
                sched.update(updates["schedule"])
                state.schedule = ScheduleSettings.model_validate(sched)
            if "default_targets" in updates and isinstance(updates["default_targets"], dict):
                targets = state.default_targets.model_dump()
                targets.update(updates["default_targets"])
                state.default_targets = DefaultTargets.model_validate(targets)
            if "shed_session" in updates and isinstance(updates["shed_session"], dict):
                sess = state.shed_session.model_dump()
                sess.update(updates["shed_session"])
                state.shed_session = ShedSession.model_validate(sess)

            self._write_atomic(state)
            self._state = state
            return state.model_copy(deep=True)

    def set_boost(
        self,
        target: str,
        duration_minutes: int = 60,
        delta_c: float = 1.5,
        previous_target: float | None = None,
        cancel: bool = False,
    ) -> AppState:
        """Start or cancel a time-bounded boost for a room or 'all'."""
        with self._lock:
            state = self._state.model_copy(deep=True)
            key = target.strip() or "all"
            if cancel:
                state.active_boosts.pop(key, None)
            else:
                expires_at = datetime.now(UTC) + timedelta(minutes=max(1, duration_minutes))
                state.active_boosts[key] = {
                    "expires_at": expires_at.isoformat(),
                    "delta_c": delta_c,
                    "previous_target": previous_target,
                }
            self._write_atomic(state)
            self._state = state
            return state.model_copy(deep=True)

    def append_event(self, entry: EventEntry) -> None:
        """Persist a standard or detailed event entry."""
        with self._lock:
            self._state.events.append(entry)
            self._write_atomic(self._state)

    def _room_config_dict(self, room_name: str) -> dict[str, Any]:
        """Return the raw dict for a room's config, merging stored with defaults."""
        stored_rc = self._state.room_config.get(room_name)
        stored = stored_rc.model_dump() if stored_rc is not None else {}
        # Start with defaults, then overlay stored values (so stored values take priority)
        defaults: dict[str, Any] = {
            "zone": "Downstairs",
            "occupied": True,
            "target_home_c": 20.0,
            "target_away_c": 16.0,
            "target_night_c": 18.0,
            "can_trigger_boiler_assist": True,
        }
        result: dict[str, Any] = {}
        for key in defaults:
            result[key] = stored.get(key, defaults[key])
        # Preserve any extra stored keys not in defaults
        for key in stored:
            if key not in result:
                result[key] = stored[key]
        return result

    def ensure_room_config(self, room_name: str) -> RoomConfig:
        """Ensure a room has config, auto-populating from starter or uniform defaults."""
        with self._lock:
            if room_name not in self._state.room_config:
                starter = _STARTER_ROOM_CONFIG.get(room_name, {})
                self._state.room_config[room_name] = RoomConfig(**starter)
                self._write_atomic(self._state)
            # Merge stored values with defaults so missing target temps are filled in
            d = self._room_config_dict(room_name)
            self._state.room_config[room_name] = RoomConfig(**d)
            self._write_atomic(self._state)
            return self._state.room_config[room_name]

    def get_room_config(self, room_name: str) -> RoomConfig:
        """Return config for a room, auto-populating if missing."""
        with self._lock:
            if room_name not in self._state.room_config:
                starter = _STARTER_ROOM_CONFIG.get(room_name, {})
                self._state.room_config[room_name] = RoomConfig(**starter)
            return self._state.room_config[room_name]

    def update_room_config(self, room_name: str, updates: dict[str, Any]) -> RoomConfig:
        """Apply partial updates to a room's config and persist."""
        with self._lock:
            self.ensure_room_config(room_name)
            current = self._state.room_config[room_name].model_dump()
            # Only allow specific keys
            allowed_keys = {
                "occupied",
                "target_home_c",
                "target_away_c",
                "target_night_c",
                "zone",
                "can_trigger_boiler_assist",
                "coupled_reference_room",
                "coupled_ac_room",
            }
            filtered = {k: v for k, v in updates.items() if k in allowed_keys}
            current.update(filtered)
            # Validate target temperatures are within bounds
            for field in ("target_home_c", "target_away_c", "target_night_c"):
                if field in current:
                    val = current[field]
                    if isinstance(val, (int, float)) and (val < 5.0 or val > 30.0):
                        # Clamp to valid range
                        current[field] = max(5.0, min(30.0, val))
            self._state.room_config[room_name] = RoomConfig(**current)
            self._write_atomic(self._state)
            return self._state.room_config[room_name]

    def record_notification(
        self, notification_id: str, now_iso: str
    ) -> NotificationTimestamp:
        """Record (or refresh) timestamps for an active notification."""
        with self._lock:
            existing = self._state.notification_timestamps.get(notification_id)
            if existing is None:
                self._state.notification_timestamps[notification_id] = (
                    NotificationTimestamp(first_seen=now_iso, last_seen=now_iso)
                )
            else:
                existing.last_seen = now_iso
                self._state.notification_timestamps[notification_id] = existing
            self._write_atomic(self._state)
            return self._state.notification_timestamps[notification_id]

    def clear_notification_timestamps(self, notification_id: str) -> None:
        """Remove timestamp tracking for a resolved notification."""
        with self._lock:
            self._state.notification_timestamps.pop(notification_id, None)
            self._state.acknowledged_notifications = [
                n for n in self._state.acknowledged_notifications if n != notification_id
            ]
            self._write_atomic(self._state)

    def acknowledge_notification(self, notification_id: str) -> None:
        """Mark a notification as acknowledged (read)."""
        with self._lock:
            if notification_id not in self._state.acknowledged_notifications:
                self._state.acknowledged_notifications.append(notification_id)
            self._write_atomic(self._state)

    def acknowledge_all_notifications(self) -> None:
        """Mark all currently tracked notifications as acknowledged."""
        with self._lock:
            for nid in self._state.notification_timestamps:
                if nid not in self._state.acknowledged_notifications:
                    self._state.acknowledged_notifications.append(nid)
            self._write_atomic(self._state)
