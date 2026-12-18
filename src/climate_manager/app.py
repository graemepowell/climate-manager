"""FastAPI application hosting the MCP Streamable HTTP endpoint, REST API, and web UI."""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel

from climate_manager import __version__
from climate_manager.config import Settings, get_settings
from climate_manager.events import EventLogger, compute_notifications
from climate_manager.mcp_server import create_mcp_server
from climate_manager.models import ClimateDevice, IntegrationStatus
from climate_manager.providers import build_registry
from climate_manager.providers.base import ProviderRegistry, compute_zone_averages, summarize_rooms
from climate_manager.providers.ewelink import (
    EWELINK_DEFAULT_REDIRECT_URL,
    EwelinkProvider,
    build_ewelink_login_url,
    exchange_ewelink_code,
    render_token_html,
)
from climate_manager.providers.nest import (
    NEST_REDIRECT_URI,
    NestProvider,
    build_nest_login_url,
    exchange_nest_code,
    render_nest_token_html,
)
from climate_manager.state import EventLevel, HouseMode, SeasonMode, StateStore

STATIC_DIR = Path(__file__).parent / "static"


class SettingsUpdateRequest(BaseModel):
    """Partial update payload for PUT /api/settings."""

    season_mode: SeasonMode | None = None
    house_mode: HouseMode | None = None
    room_occupancy: dict[str, bool] | None = None
    room_config: dict[str, dict[str, Any]] | None = None
    schedule: dict[str, str] | None = None
    default_targets: dict[str, float] | None = None


class RoomConfigPatchRequest(BaseModel):
    """Partial update payload for PATCH /api/rooms/{room_name}/config."""

    occupied: bool | None = None
    target_home_c: float | None = None
    target_away_c: float | None = None
    target_night_c: float | None = None


class BoostRequest(BaseModel):
    """Request payload for POST /api/boost."""

    target: str = "all"
    action: Literal["start", "cancel"] = "start"
    duration_minutes: int = 60
    delta_c: float = 1.5
    cancel: bool = False


def create_app(
    registry: ProviderRegistry | None = None,
    settings: Settings | None = None,
    state_store: StateStore | None = None,
) -> FastAPI:
    """Create the combined FastAPI + FastMCP ASGI application."""
    cfg = settings or get_settings()
    reg = registry or build_registry(cfg)
    store = state_store or StateStore(cfg.state_dir)
    events = EventLogger(store)
    mcp = create_mcp_server(registry=reg, settings=cfg)
    security = (
        None
        if cfg.climate_host in {"127.0.0.1", "localhost"}
        else TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=security,
        host=cfg.climate_host,
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(mcp.session_manager.run())
            yield

    app = FastAPI(
        title="Climate Manager",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.events = events

    async def _collect_live_state(provider_filter: str | None = None) -> dict[str, Any]:
        started = time.perf_counter()
        provider_health: dict[str, dict[str, Any]] = {}
        integrations: list[IntegrationStatus] = []
        all_devices: list[ClimateDevice] = []

        for provider in reg.all():
            pid = provider.provider_id
            if provider_filter and pid != provider_filter.strip().lower():
                continue
            p_start = time.perf_counter()
            try:
                st = await provider.cached_status()
                devices: list[ClimateDevice] = []
                if provider.is_configured():
                    devices = reg._apply_role_overrides(await provider.cached_readings())
                all_devices.extend(devices)
                device_count = len(devices) or st.device_count
                integrations.append(st.model_copy(update={"device_count": device_count}))
                provider_health[pid] = {
                    "status": "ok" if st.status == "connected" else st.status,
                    "message": st.message,
                    "device_count": device_count,
                }
                poll_ms = (time.perf_counter() - p_start) * 1000
                events.log(
                    "debug",
                    "poll",
                    f"Polled {pid}: {len(devices)} device(s) in {poll_ms:.0f}ms",
                    details={"provider": pid, "status": st.status, "devices": len(devices)},
                )
            except Exception as exc:  # noqa: BLE001
                integrations.append(
                    IntegrationStatus(
                        id=pid,
                        name=provider.display_name,
                        status="error",
                        enabled=True,
                        message=str(exc),
                        capabilities=provider.supported_capabilities,
                        device_count=0,
                    )
                )
                provider_health[pid] = {
                    "status": "error",
                    "message": str(exc),
                    "device_count": 0,
                }
                events.log(
                    "debug",
                    "poll_error",
                    f"Poll failed for {pid}: {exc}",
                    details={"provider": pid},
                )

        if not provider_filter:
            active_ids = {p.provider_id for p in reg.all()}
            for planned in await reg.integration_statuses():
                if planned.id not in active_ids:
                    integrations.append(planned)

        app_state = store.get_state()
        room_configs = {r: app_state.room_config.get(r) for r in app_state.room_config}
        rooms = summarize_rooms(all_devices, room_configs=room_configs)
        zone_averages = compute_zone_averages(rooms, room_configs=room_configs)
        now_iso = datetime.now(UTC).isoformat()
        notifications = compute_notifications(rooms, app_state, now_iso=now_iso)
        total_ms = (time.perf_counter() - started) * 1000
        total_rooms = len(rooms)
        total_devices = len(all_devices)
        poll_cycle_ms = (
            f"Completed poll cycle ({total_rooms} rooms, {total_devices} devices) "
            f"in {total_ms:.0f}ms"
        )
        events.log("debug", "poll_cycle", poll_cycle_ms)

        return {
            "fetched_at": datetime.now(UTC).isoformat(),
            "unit": "C",
            "total_rooms": total_rooms,
            "total_devices": total_devices,
            "rooms": rooms,
            "zone_averages": zone_averages,
            "integrations": integrations,
            "provider_health": provider_health,
            "all_devices": all_devices,
            "state": app_state,
            "notifications": notifications,
        }

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/state")
    async def get_api_state() -> dict[str, Any]:
        st = store.get_state()
        data = st.model_dump(mode="json")
        data.pop("events", None)
        return data

    @app.put("/api/settings")
    async def update_api_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
        before = store.get_state()
        updates = payload.model_dump(exclude_none=True)
        after = store.update_settings(updates)

        if payload.room_config:
            for room_name, cfg in payload.room_config.items():
                store.update_room_config(room_name, cfg)
                events.log(
                    "standard",
                    "room_config",
                    f"Room config updated for {room_name}: {cfg}.",
                    room=room_name,
                )

        if payload.season_mode and payload.season_mode != before.season_mode:
            events.log(
                "standard",
                "season",
                f"Season mode switched from {before.season_mode} to {after.season_mode}.",
            )
        if payload.house_mode and payload.house_mode != before.house_mode:
            events.log(
                "standard",
                "house_mode",
                f"House mode changed from {before.house_mode} to {after.house_mode}.",
            )
        if payload.room_occupancy:
            for room_name, occupied in payload.room_occupancy.items():
                prev = before.room_occupancy.get(room_name)
                if prev != occupied:
                    label = "Home" if occupied else "Away"
                    events.log(
                        "standard",
                        "occupancy",
                        f"{room_name} occupancy set to {label}.",
                        room=room_name,
                    )
        if payload.schedule is not None or payload.default_targets is not None:
            events.log("standard", "settings", "Schedule / target settings updated.")

        data = after.model_dump(mode="json")
        data.pop("events", None)
        return data

    @app.post("/api/boost")
    async def post_api_boost(payload: BoostRequest) -> dict[str, Any]:
        is_cancel = payload.cancel or payload.action == "cancel"
        after = store.set_boost(
            target=payload.target,
            duration_minutes=payload.duration_minutes,
            delta_c=payload.delta_c,
            cancel=is_cancel,
        )
        scope = "all rooms" if payload.target.strip().lower() == "all" else payload.target
        if is_cancel:
            events.log(
                "standard",
                "boost",
                f"1-hour boost cancelled for {scope}.",
                room=None if scope == "all rooms" else payload.target,
            )
        else:
            events.log(
                "standard",
                "boost",
                f"1-hour boost (+{payload.delta_c:.1f}°C) started for {scope}.",
                room=None if scope == "all rooms" else payload.target,
                details={"duration_minutes": payload.duration_minutes, "delta_c": payload.delta_c},
            )
        data = after.model_dump(mode="json")
        data.pop("events", None)
        return data

    class AckRequest(BaseModel):
        id: str

    @app.post("/api/notifications/ack")
    async def post_api_notification_ack(payload: AckRequest) -> dict[str, str]:
        store.acknowledge_notification(payload.id)
        return {"status": "acknowledged", "id": payload.id}

    @app.post("/api/notifications/ack-all")
    async def post_api_notification_ack_all() -> dict[str, str]:
        store.acknowledge_all_notifications()
        return {"status": "all_acknowledged"}

    class ControlRequest(BaseModel):
        device_id: str
        provider: str

    class SetTargetTempRequest(ControlRequest):
        target_c: float

    class SetModeRequest(ControlRequest):
        mode: str

    class TogglePowerRequest(ControlRequest):
        on: bool

    @app.post("/api/control/set-target-temp")
    async def post_api_control_set_target_temp(payload: SetTargetTempRequest) -> dict[str, Any]:
        provider = reg.get(payload.provider)
        if provider is None:
            return {"error": f"Provider {payload.provider} not found"}, 404
        success = await provider.set_target_temp(payload.device_id, payload.target_c)
        if success:
            provider.invalidate_cache()
        return {"success": success}

    @app.post("/api/control/set-mode")
    async def post_api_control_set_mode(payload: SetModeRequest) -> dict[str, Any]:
        provider = reg.get(payload.provider)
        if provider is None:
            return {"error": f"Provider {payload.provider} not found"}, 404
        success = await provider.set_mode(payload.device_id, payload.mode)
        if success:
            provider.invalidate_cache()
        return {"success": success}

    @app.post("/api/control/toggle-power")
    async def post_api_control_toggle_power(payload: TogglePowerRequest) -> dict[str, Any]:
        provider = reg.get(payload.provider)
        if provider is None:
            return {"error": f"Provider {payload.provider} not found"}, 404
        success = await provider.toggle_power(payload.device_id, payload.on)
        if success:
            provider.invalidate_cache()
        return {"success": success}

    @app.get("/api/events")
    async def get_api_events(
        level: EventLevel = "standard",
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        items = events.list_events(level=level, limit=limit)
        return {
            "level": level,
            "count": len(items),
            "events": [e.model_dump(mode="json") for e in items],
        }

    @app.get("/api/notifications")
    async def get_api_notifications() -> dict[str, Any]:
        live = await _collect_live_state()
        notes = [n.model_dump(mode="json") for n in live["notifications"]]
        return {"count": len(notes), "notifications": notes}

    @app.get("/api/rooms")
    async def get_api_rooms() -> dict[str, Any]:
        """Return all room configs keyed by room name."""
        st = store.get_state()
        configs: dict[str, Any] = {}
        for room_name in st.room_config:
            rc = st.room_config[room_name]
            configs[room_name] = rc.model_dump(mode="json")
        return {"rooms": configs}

    @app.patch("/api/rooms/{room_name}/config")
    async def patch_api_room_config(
        room_name: str, payload: RoomConfigPatchRequest
    ) -> Any:
        """Partially update a room's config (occupied, target temps)."""
        updates = payload.model_dump(exclude_none=True)
        if not updates:
            return JSONResponse(
                status_code=400, content={"error": "No fields to update"}
            )
        try:
            rc = store.update_room_config(room_name, updates)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
        events.log(
            "standard",
            "room_config",
            f"Room config updated for {room_name}: {updates}.",
            room=room_name,
        )
        return {
            "room": room_name,
            "config": rc.model_dump(mode="json"),
        }

    @app.get("/api/status")
    async def get_api_status(provider: str | None = None) -> dict[str, Any]:
        live = await _collect_live_state(provider_filter=provider)
        app_state = live["state"]
        return {
            "fetched_at": live["fetched_at"],
            "unit": live["unit"],
            "total_rooms": live["total_rooms"],
            "total_devices": live["total_devices"],
            "rooms": [r.model_dump(mode="json") for r in live["rooms"]],
            "zone_averages": live.get("zone_averages", {}),
            "integrations": [i.model_dump(mode="json") for i in live["integrations"]],
            "season_mode": app_state.season_mode,
            "house_mode": app_state.house_mode,
            "room_occupancy": app_state.room_occupancy,
            "active_boosts": app_state.active_boosts,
            "schedule": app_state.schedule.model_dump(mode="json"),
            "default_targets": app_state.default_targets.model_dump(mode="json"),
            "notifications": [n.model_dump(mode="json") for n in live["notifications"]],
        }

    @app.get("/debug")
    async def debug_snapshot() -> Response:
        live = await _collect_live_state()
        app_state = live["state"]
        all_devices: list[ClimateDevice] = live["all_devices"]
        unassigned = [
            d.model_dump(mode="json")
            for d in all_devices
            if (d.room or "Unassigned").strip().lower() == "unassigned"
        ]
        payload = {
            "active_providers": cfg.enabled_provider_ids,
            "provider_health": live["provider_health"],
            "season_mode": app_state.season_mode,
            "house_mode": app_state.house_mode,
            "active_boosts": app_state.active_boosts,
            "notifications": [n.model_dump(mode="json") for n in live["notifications"]],
            "rooms": [r.model_dump(mode="json") for r in live["rooms"]],
            "unassigned_devices": unassigned,
        }
        return Response(
            content=json.dumps(payload, indent=2),
            media_type="application/json",
        )

    @app.get("/auth/ewelink/login")
    async def ewelink_login(redirect_url: str = EWELINK_DEFAULT_REDIRECT_URL):
        app_id = (cfg.ewelink_app_id or "").strip()
        app_secret = (cfg.ewelink_app_secret or "").strip()
        if not (app_id and app_secret):
            return JSONResponse(
                status_code=400,
                content={"error": "Set EWELINK_APP_ID and EWELINK_APP_SECRET in .env first."},
            )
        login_url, auth_header = build_ewelink_login_url(
            app_id=app_id,
            app_secret=app_secret,
            redirect_url=redirect_url,
        )
        return RedirectResponse(
            url=login_url,
            status_code=302,
            headers={"Authorization": auth_header},
        )

    @app.get("/auth/ewelink/callback")
    async def ewelink_callback(
        request: Request,
        code: str | None = None,
        region: str | None = None,
        error: str | None = None,
        redirect_url: str = EWELINK_DEFAULT_REDIRECT_URL,
    ):
        if error or not code:
            return JSONResponse(
                status_code=400,
                content={"error": error or "Missing authorization code (?code=...)"},
            )
        app_id = (cfg.ewelink_app_id or "").strip()
        app_secret = (cfg.ewelink_app_secret or "").strip()
        if not (app_id and app_secret):
            return JSONResponse(
                status_code=400,
                content={"error": "Set EWELINK_APP_ID and EWELINK_APP_SECRET in .env first."},
            )

        active_region = (region or cfg.ewelink_region or "eu").strip().lower()
        base_url = f"https://{active_region}-apia.coolkit.cc"
        try:
            tokens = await exchange_ewelink_code(
                base_url=base_url,
                app_id=app_id,
                app_secret=app_secret,
                code=code,
                redirect_url=redirect_url,
            )
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=502, content={"error": str(exc)})

        provider = reg.get("ewelink")
        if isinstance(provider, EwelinkProvider):
            provider.update_tokens(
                access_token=tokens["access_token"],
                refresh_token=tokens.get("refresh_token"),
            )

        accept = request.headers.get("accept", "")
        if "application/json" in accept and "text/html" not in accept:
            return JSONResponse(
                content={
                    "EWELINK_REGION": active_region,
                    "EWELINK_ACCESS_TOKEN": tokens["access_token"],
                    "EWELINK_REFRESH_TOKEN": tokens.get("refresh_token", ""),
                }
            )
        return HTMLResponse(content=render_token_html(tokens, active_region))

    @app.get("/auth/nest/login")
    async def nest_login(redirect_uri: str = NEST_REDIRECT_URI):
        project_id = (cfg.nest_project_id or "").strip()
        client_id = (cfg.nest_client_id or "").strip()
        if not (project_id and client_id):
            return JSONResponse(
                status_code=400,
                content={"error": "Set NEST_PROJECT_ID and NEST_CLIENT_ID in .env first."},
            )
        return RedirectResponse(
            url=build_nest_login_url(
                project_id=project_id,
                client_id=client_id,
                redirect_uri=redirect_uri,
            ),
            status_code=302,
        )

    @app.get("/auth/nest/callback")
    async def nest_callback(
        request: Request,
        code: str | None = None,
        error: str | None = None,
        redirect_uri: str = NEST_REDIRECT_URI,
    ):
        if error or not code:
            return JSONResponse(
                status_code=400,
                content={"error": error or "Missing authorization code (?code=...)"},
            )
        client_id = (cfg.nest_client_id or "").strip()
        client_secret = (cfg.nest_client_secret or "").strip()
        if not (client_id and client_secret):
            return JSONResponse(
                status_code=400,
                content={"error": "Set NEST_CLIENT_ID and NEST_CLIENT_SECRET in .env first."},
            )

        try:
            tokens = await exchange_nest_code(
                client_id=client_id,
                client_secret=client_secret,
                code=code,
                redirect_uri=redirect_uri,
            )
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=502, content={"error": str(exc)})

        provider = reg.get("nest")
        if isinstance(provider, NestProvider):
            provider.update_tokens(
                access_token=tokens["access_token"],
                refresh_token=tokens.get("refresh_token"),
                expires_in=int(tokens.get("expires_in") or 3600),
            )

        accept = request.headers.get("accept", "")
        if "application/json" in accept and "text/html" not in accept:
            return JSONResponse(content={"NEST_REFRESH_TOKEN": tokens.get("refresh_token", "")})
        return HTMLResponse(content=render_nest_token_html(tokens))

    app.router.routes.extend(mcp_app.routes)
    if STATIC_DIR.exists():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="frontend")

    return app


def main() -> None:
    """Run the Climate Manager web + MCP server via uvicorn."""
    cfg = get_settings()
    app = create_app(settings=cfg)
    uvicorn.run(app, host=cfg.climate_host, port=cfg.climate_port)
