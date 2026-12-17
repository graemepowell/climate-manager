# climate-manager

An MCP-first home climate dashboard and multi-vendor integration hub.

The backend exposes **Model Context Protocol (MCP)** tools over Streamable HTTP (`/mcp`) and `stdio`, and the web frontend builds its entire room/device UI dynamically from those MCP tools — so adding a new room, device, or vendor adapter requires zero frontend code changes.

## Architecture

```text
Antigravity / Gemini ──(MCP Streamable HTTP / stdio)──┐
                                                      ▼
Web Frontend (HTML/JS) ──(MCP JSON-RPC /mcp)──► FastAPI + FastMCP Server
                                                      │
                        ┌──────────────┬──────────────┼──────────────┬──────────────┐
                        ▼              ▼              ▼              ▼              ▼
                      Mock           Tuya           Tapo         Smart M-Air      Nest
                   (built-in)      (v0.1)         (planned)       (planned)     (planned)
```

## Features (v0.1)

- **MCP Tools** (available to AI assistants and the web dashboard):
  - `list_integrations` — lists all registered vendor adapters and their connection/configuration status.
  - `discover_devices` — queries configured providers to discover rooms, devices, capabilities, and metadata.
  - `get_temperatures` — returns live room summaries and per-device readings (filterable by `room` or `provider`).
  - `get_dashboard_schema` — returns UI rendering metadata (available tools, filter facets, device types, units).
- **Dynamic Web Dashboard** at `http://127.0.0.1:8000/` built directly from MCP tool responses.
- **Tuya Integration** (`tinytuya` Cloud API + optional local `devices.json` LAN polling).
- **Mock Provider** simulating a multi-room setup out of the box so you can explore the UI and MCP tools before adding real API keys.
- **DevOps Ready**: `uv`, `ruff`, `pytest`, GitHub Actions CI, `Dockerfile`, and `compose.yaml` (ready for Windows now and Raspberry Pi later).

## Quick Start (Windows / Local)

1. Install dependencies using [`uv`](https://docs.astral.sh/uv/):
   ```powershell
   uv sync --dev
   ```
2. Copy the example environment file and configure providers:
   ```powershell
   Copy-Item .env.example .env
   ```
   Out of the box, `CLIMATE_PROVIDERS=mock,tuya` runs the simulated house while reporting `tuya` as unconfigured until you add credentials.
3. Start the server:
   ```powershell
   uv run climate-manager
   ```
4. Open **http://127.0.0.1:8000/** in your browser.

## Connecting Antigravity / Gemini via MCP

- **Streamable HTTP** (while `climate-manager` is running):
  - URL: `http://127.0.0.1:8000/mcp`
- **Stdio**:
  - Command: `uv --directory C:\dev\climate-manager run climate-manager-mcp`

## Setting Up Tuya (v0.1 Real Hardware)

1. Create a free developer account at [iot.tuya.com](https://iot.tuya.com) and create a **Cloud Project** (Smart Home).
2. Link your **Tuya Smart** or **Smart Life** mobile app account via QR code under **Devices → Link Tuya App Account**.
3. Under **Service API**, subscribe to **IoT Core** and **Authorization Token Management** (free trial / basic tier).
4. Copy these into `.env`:
   - `TUYA_API_REGION` (`eu` for Central Europe / UK, `us`, `cn`, or `in`)
   - `TUYA_API_KEY` (Access ID / Client ID from **Overview**)
   - `TUYA_API_SECRET` (Access Secret / Client Secret from **Overview**)
   - `TUYA_API_DEVICE_ID` *(optional)* — any single Device ID from the **Devices** tab if needed for user lookup
5. *(Optional)* Run `uv run python -m tinytuya wizard` to export `devices.json` for faster local LAN polling, and set `TUYA_DEVICES_FILE=devices.json`.
6. *(Optional)* Set `TUYA_ROOM_MAP_JSON` in `.env` to map device IDs to room names if your Tuya devices don't carry room labels.

## Running Tests & Linting

```powershell
uv run ruff check .
uv run pytest -v
```

## Docker (Windows or Raspberry Pi)

```bash
docker compose up --build -d
```

## Backlog

- Dynamic favicon updating automatically based on active heating status across zones (e.g., flame/warm accent when any TRV or heater is actively heating).
