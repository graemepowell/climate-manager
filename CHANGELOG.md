# Changelog

All notable changes to `climate-manager` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-17

### Added
- **Provider adapters**: Tuya Cloud OpenAPI + local LAN polling, eWeLink Open API v2 with OAuth2 HMAC signing, Mitsubishi Smart M-Air WF-RAC local LAN (port 51443, base64 `airconStat` decode), Google Nest SDM API with OAuth2
- **TTLCache** in `providers/base.py`: per-provider TTL caching (`smart_m_air`: 15s, `tuya`/`ewelink`: 30s, `nest`: 90s) preventing rapid UI refreshes from hammering upstream cloud APIs
- **Nest 429 backoff**: on HTTP 429, serves last-known-good readings with original timestamps and logs a `debug` event; exponential backoff with fallback to full device list discovery
- **Single-device Nest polls**: after first `enterprises/{project_id}/devices` call, subsequent polls use single-device `GET /v1/{device_name}` to reduce SDM quota usage
- **Per-device control methods**: `set_target_temp`, `set_mode`, `toggle_power` added to all provider adapters (mock, tuya, eWeLink, smart_m_air, nest)
- **Zone-based averages** in API response: `zone_averages` dict (`Downstairs`, `Upstairs`, `Outbuildings`, `Outside`) computed from resolved room `temperature_c` values, excluding `Outside` from the living-space average
- **Per-room editable metadata** (`RoomConfig`): `zone` (starter mapping: `Downstairs`/`Upstairs`/`Outbuildings`/`Outside`), `occupied` (uniform default `true` for all rooms), `can_trigger_boiler_assist`, `coupled_reference_room`, `coupled_ac_room`. Auto-populated from `_STARTER_ROOM_CONFIG` for any discovered room
- **Uniform `occupied: true` default**: every discovered room defaults to `occupied: true`; no hidden per-room exceptions
- **REST API endpoints**: `PUT /api/settings` with `room_config` payload, `POST /api/notifications/ack`, `POST /api/notifications/ack-all`
- **Notification timestamps**: each active notification gets deterministic `id` (`conflict:<zone>`, `safety:<room>:high_limit`, `offline:<device_id>`) with `first_seen`/`last_seen` ISO-8601 UTC timestamps tracked in `StateStore`; resolved notifications have tracking cleared; recurrence raises fresh unread alerts
- **Dashboard UI updates**: per-zone temperature cards in header bar (replacing single house average), `Occupied`/`Unoccupied` toggle pill on every room card, removed orphaned Emma occupancy button, dynamic favicon (`⚠️` for unread notifications, `🔥` heating/❄️ cooling/`💤` idle)
- **Policy engine** (`policy.py`): capability-driven autonomous control evaluated on each tick:
  - Season interlock (`winter`/`summer`)
  - Uniform occupancy & house mode targets (away setback to `14.0°C`, night mode zone-specific targets)
  - Daytime Nest boiler-assist (05:30–23:30, max 30 min boost, 20 min cooldown)
  - Overnight quiet heat pumps (23:30–05:30, electric heat-pump at Fan Speed 1)
  - Bounded shed virtual thermostat (±0.4°C hysteresis, auto-disarm on heater off or high-limit 23.0°C)
  - All automated actions logged at `detailed` level; skipped checks at `debug` level

### Changed
- **Removed `topo` stub** from provider registry planned list (`base.py`)
- **Dashboard `app.js` initialization**: removed orphaned event listener, zone-aware `renderStats()` replacing single house average with per-zone cards
- **Room-level control logic**: `Home`/`Away`/`Night` target temperature controls wired to `PUT /api/settings` / `state.room_config[room].occupied`; no hardcoded room names in Python control logic
- **Event system**: 3-tier logger (`standard`/`detailed`/`debug`) with persistent standard events, 7-day rolling detailed events (capped at 2000), in-memory debug ring buffer (500 entries)
- **State persistence**: `data/state.json` now stores `room_config`, `acknowledged_notifications`, `notification_timestamps` (`first_seen`/`last_seen` ISO-8601 UTC)
- **MCP tools**: `set_target_temp`, `set_mode`, `toggle_power` exposed via Streamable HTTP (`/mcp`) and stdio (`climate-manager-mcp`)

### Fixed
- **Sonoff TRVZB raw value normalization**: `70.0` when `mode == "off"` normalized to `None` in `ewelink.py`
- **Thermostat mode parsing** across all providers (`nest.py`, `ewelink.py`, `tuya.py`, `smart_m_air.py`, `mock.py`)
- **Shed high-limit safety**: zone-based check (`zone == "Outbuildings"`) rather than hardcoded room name
- **Conflict detection**: cross-room zone conflict detection (`living_space`, `loft_ducted_ac`) using zone-device grouping rather than per-room only
- **Import organization**: fixed unused imports, line-length violations, and sorted import blocks across `app.py`, `policy.py`, `state.py`, `ewelink.py`

## [0.2.0] - 2026-12-18

### Added
- **Room-level `occupied` flag** and `Home`/`Away`/`Night` target temperatures (`target_home_c`, `target_away_c`, `target_night_c`) in `data/state.json` per-room `RoomConfig`, backward compatible when loading existing state files lacking the new fields
- **`GET /api/rooms`** endpoint returning all room configs keyed by room name
- **`PATCH /api/rooms/{room_name}/config`** endpoint accepting partial updates of `occupied`, `target_home_c`, `target_away_c`, `target_night_c` with server-side `5.0`–`30.0` °C validation and clamping
- **Inline Room Controls** inside the existing Dashboard room detail panel (Occupied toggle + Home/Away/Night numeric inputs, step 0.5, min 5, max 30) placed between the summary line and device list
- **Room Occupancy & Targets table** in Settings showing one row per room (sorted alphabetically) with inline auto-save on change
- **Tests** covering room config persistence, `PATCH` endpoint partial updates, temperature bounds clamping, and empty-patch rejection

### Changed
- **Dashboard version** bumped to `0.2.0` via `pyproject.toml` and `__init__.py`

### Fixed
- **`_room_config_dict`** in `state.py` now correctly unmarshals `RoomConfig` Pydantic models to dicts before merging with defaults

## [Unreleased]

- Initial release preparation (this changelog entry)