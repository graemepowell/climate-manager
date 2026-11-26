const MCP_ENDPOINT = "/mcp";

class McpClient {
  constructor(endpoint) {
    this.endpoint = endpoint;
    this.nextId = 1;
  }

  async request(method, params = {}) {
    const id = this.nextId++;
    const response = await fetch(this.endpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id,
        method,
        params,
      }),
    });

    if (!response.ok) {
      const text = await response.text();
      throw new Error(`MCP HTTP ${response.status}: ${text}`);
    }

    const contentType = response.headers.get("content-type") || "";
    let payload;
    if (contentType.includes("text/event-stream")) {
      payload = await this.#parseSse(response);
    } else {
      payload = await response.json();
    }

    if (payload.error) {
      throw new Error(payload.error.message || "Unknown MCP error");
    }
    return payload.result;
  }

  async #parseSse(response) {
    const raw = await response.text();
    const lines = raw.split(/\r?\n/);
    let lastData = null;
    for (const line of lines) {
      if (line.startsWith("data:")) {
        const chunk = line.slice(5).trim();
        if (chunk) {
          lastData = JSON.parse(chunk);
        }
      }
    }
    if (!lastData) {
      throw new Error("Empty SSE response from MCP server");
    }
    return lastData;
  }

  async listTools() {
    const res = await this.request("tools/list", {});
    return res.tools || [];
  }

  async callTool(name, args = {}) {
    const res = await this.request("tools/call", { name, arguments: args });
    if (res.structuredContent !== undefined) {
      return res.structuredContent;
    }
    const textPart = (res.content || []).find((c) => c.type === "text");
    if (!textPart) {
      return null;
    }
    return JSON.parse(textPart.text);
  }
}

const mcp = new McpClient(MCP_ENDPOINT);

const state = {
  schema: null,
  tools: [],
  activeProvider: null,
  pollTimer: null,
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function tempClass(tempC) {
  if (tempC === null || tempC === undefined) return "";
  if (tempC < 18) return "temp-cool";
  if (tempC <= 22) return "temp-comfort";
  return "temp-warm";
}

function deviceMeta(deviceType) {
  const list = state.schema?.device_types || [];
  return list.find((d) => d.type === deviceType) || { label: deviceType, icon: "📟" };
}

function renderStats(snapshot) {
  const temps = snapshot.rooms
    .map((r) => r.avg_temperature_c)
    .filter((t) => typeof t === "number");
  const houseAvg = temps.length
    ? (temps.reduce((a, b) => a + b, 0) / temps.length).toFixed(1)
    : "—";
  const onlineCount = snapshot.rooms.reduce((sum, r) => sum + r.online_count, 0);
  const connectedCount = snapshot.integrations.filter((i) => i.status === "connected").length;

  const cards = [
    { label: "House Average", value: `${houseAvg}°${snapshot.unit}` },
    { label: "Rooms", value: snapshot.total_rooms },
    { label: "Devices Online", value: `${onlineCount} / ${snapshot.total_devices}` },
    { label: "Active Providers", value: connectedCount },
  ];

  document.getElementById("stats-bar").innerHTML = cards
    .map(
      (c) => `
      <div class="stat-card">
        <div class="stat-label">${esc(c.label)}</div>
        <div class="stat-value">${esc(c.value)}</div>
      </div>`
    )
    .join("");
}

function renderIntegrations(integrations) {
  document.getElementById("integrations-list").innerHTML = integrations
    .map(
      (i) => `
      <div class="integration-card">
        <div class="integration-top">
          <strong>${esc(i.name)}</strong>
          <span class="badge ${esc(i.status)}">${esc(i.status)}</span>
        </div>
        <div class="muted">${esc(i.message)}</div>
        <div class="muted"><code>${esc(i.id)}</code> · ${esc(i.device_count)} device(s)</div>
      </div>`
    )
    .join("");
}

function renderProviderFilters(integrations) {
  const container = document.getElementById("provider-filters");
  const connected = integrations.filter((i) => i.status === "connected");
  const buttons = [
    { id: null, label: "All Providers" },
    ...connected.map((i) => ({ id: i.id, label: i.name })),
  ];

  container.innerHTML = buttons
    .map(
      (b) => `
      <button
        type="button"
        class="pill ${state.activeProvider === b.id ? "active" : ""}"
        data-provider="${b.id === null ? "" : esc(b.id)}"
      >${esc(b.label)}</button>`
    )
    .join("");

  container.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.activeProvider = btn.dataset.provider || null;
      await refreshReadings();
    });
  });
}

function renderRooms(rooms, unit) {
  const grid = document.getElementById("rooms-grid");
  if (!rooms.length) {
    grid.innerHTML = `<div class="muted">No devices returned by active providers.</div>`;
    return;
  }

  grid.innerHTML = rooms
    .map((room) => {
      const avgText =
        room.avg_temperature_c !== null && room.avg_temperature_c !== undefined
          ? `${room.avg_temperature_c.toFixed(1)}°${unit}`
          : "—";

      const rangeText =
        room.min_temperature_c !== null &&
        room.max_temperature_c !== null &&
        room.min_temperature_c !== room.max_temperature_c
          ? `Range ${room.min_temperature_c.toFixed(1)}–${room.max_temperature_c.toFixed(1)}°${unit}`
          : null;

      const humText =
        room.avg_humidity_pct !== null && room.avg_humidity_pct !== undefined
          ? `Humidity ${room.avg_humidity_pct.toFixed(0)}%`
          : null;

      const metaParts = [rangeText, humText, `${room.online_count}/${room.device_count} online`]
        .filter(Boolean)
        .map((m) => `<span>${esc(m)}</span>`)
        .join("");

      const deviceRows = room.devices
        .map((d) => {
          const meta = deviceMeta(d.device_type);
          const tempStr =
            d.temperature_c !== null && d.temperature_c !== undefined
              ? `${d.temperature_c.toFixed(1)}°${unit}`
              : "—";
          const details = [
            meta.label,
            d.provider,
            d.mode ? `mode: ${d.mode}` : null,
            d.target_temp_c !== null && d.target_temp_c !== undefined
              ? `target: ${d.target_temp_c.toFixed(1)}°${unit}`
              : null,
            d.battery_pct !== null && d.battery_pct !== undefined ? `bat: ${d.battery_pct}%` : null,
          ]
            .filter(Boolean)
            .join(" · ");

          return `
            <div class="device-row">
              <div>
                <div class="device-title">${esc(meta.icon)} ${esc(d.name)}</div>
                <div class="device-sub">${esc(details)}</div>
              </div>
              <div class="device-reading ${tempClass(d.temperature_c)}">${esc(tempStr)}</div>
            </div>`;
        })
        .join("");

      return `
        <article class="room-card">
          <div class="room-header">
            <div class="room-name">${esc(room.room)}</div>
            <div class="room-temp ${tempClass(room.avg_temperature_c)}">${esc(avgText)}</div>
          </div>
          <div class="room-meta">${metaParts}</div>
          <div class="device-list">${deviceRows}</div>
        </article>`;
    })
    .join("");
}

function renderInspector() {
  document.getElementById("mcp-tools-count").textContent = `${state.tools.length} tool(s) loaded`;
  document.getElementById("mcp-inspector-body").innerHTML = state.tools
    .map(
      (t) => `
      <div class="tool-box">
        <div><code>${esc(t.name)}</code></div>
        <div class="muted">${esc(t.description || "")}</div>
      </div>`
    )
    .join("");
}

async function refreshReadings() {
  const readingsTool = state.schema?.tools?.readings || "get_temperatures";
  const args = state.activeProvider ? { provider: state.activeProvider } : {};
  const snapshot = await mcp.callTool(readingsTool, args);

  renderStats(snapshot);
  renderIntegrations(snapshot.integrations || []);
  renderProviderFilters(snapshot.integrations || []);
  renderRooms(snapshot.rooms || [], snapshot.unit || "C");

  const updated = new Date(snapshot.fetched_at).toLocaleTimeString();
  document.getElementById("last-updated").textContent = `Updated ${updated} via MCP`;
}

async function boot() {
  try {
    state.tools = await mcp.listTools();
    renderInspector();

    state.schema = await mcp.callTool("get_dashboard_schema", {});
    document.getElementById("app-title").textContent =
      `${state.schema.app_name} v${state.schema.version}`;

    await refreshReadings();

    const intervalMs = Math.max(5, state.schema.poll_interval_seconds || 30) * 1000;
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(() => {
      refreshReadings().catch((err) => console.error("Poll failed:", err));
    }, intervalMs);
  } catch (err) {
    document.getElementById("last-updated").textContent = `MCP error: ${err.message}`;
    console.error(err);
  }
}

document.getElementById("refresh-btn").addEventListener("click", () => {
  refreshReadings().catch((err) => {
    document.getElementById("last-updated").textContent = `MCP error: ${err.message}`;
  });
});

boot();
