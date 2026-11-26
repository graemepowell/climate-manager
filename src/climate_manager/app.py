"""FastAPI application hosting the MCP Streamable HTTP endpoint and dynamic web UI."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings

from climate_manager import __version__
from climate_manager.config import Settings, get_settings
from climate_manager.mcp_server import create_mcp_server
from climate_manager.providers import build_registry
from climate_manager.providers.base import ProviderRegistry

STATIC_DIR = Path(__file__).parent / "static"


def create_app(
    registry: ProviderRegistry | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """Create the combined FastAPI + FastMCP ASGI application."""
    cfg = settings or get_settings()
    reg = registry or build_registry(cfg)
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

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    app.router.routes.extend(mcp_app.routes)
    if STATIC_DIR.exists():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="frontend")

    return app


def main() -> None:
    """Run the Climate Manager web + MCP server via uvicorn."""
    cfg = get_settings()
    app = create_app(settings=cfg)
    uvicorn.run(app, host=cfg.climate_host, port=cfg.climate_port)
