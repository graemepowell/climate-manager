const MCP_ENDPOINT = "/mcp";
const MANIFEST_URL = "/floorplans/floorplan-manifest.json";
const SVG_NS = "http://www.w3.org/2000/svg";
const VIEW_STORAGE_KEY = "climate_manager_view_mode";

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
  snapshot: null,
  manifest: null,
  svgCache: new Map(),
  activeProvider: null,
  activeFloorId: "all",
  selectedZoneId: null,
  viewMode: localStorage.getItem(VIEW_STORAGE_KEY) || "floorplan",
  pollTimer: null,
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function norm(value) {
  return String(value ?? "").trim().toLowerCase();
}

function tempClass(tempC) {
  if (tempC === null || tempC === undefined) return "";
  if (tempC < 18) return "temp-cool";
  if (tempC <= 22) return "temp-comfort";
  return "temp-warm";
}

function tempTierStyle(tempC) {
  if (tempC === null || tempC === undefined) {
    return {
      zoneFill: null,
      badgeFill: "#0f172a",
      badgeStroke: "#475569",
      textFill: "#94a3b8",
    };
  }
  if (tempC < 15) {
    return {
      zoneFill: "#163759",
      badgeFill: "#0b192c",
      badgeStroke: "#38bdf8",
      textFill: "#7dd3fc",
    };
  }
  if (tempC < 18) {
    return {
      zoneFill: "#1b2f48",
      badgeFill: "#0d1a2b",
      badgeStroke: "#60a5fa",
      textFill: "#93c5fd",
    };
  }
  if (tempC <= 22) {
    return {
      zoneFill: "#13392d",
      badgeFill: "#09211a",
      badgeStroke: "#34d399",
      textFill: "#6ee7b7",
    };
  }
  return {
    zoneFill: "#462419",
    badgeFill: "#24110b",
    badgeStroke: "#fb923c",
    textFill: "#fdba74",
  };
}

function deviceMeta(deviceType) {
  const list = state.schema?.device_types || [];
  return list.find((d) => d.type === deviceType) || { label: deviceType, icon: "📟" };
}

function flattenDevices(snapshot) {
  const devices = [];
  for (const room of snapshot?.rooms || []) {
    for (const dev of room.devices || []) {
      devices.push(dev);
    }
  }
  return devices;
}

function matchZoneLiveData(zone, allDevices) {
  const aliasSet = new Set([norm(zone.label), ...(zone.roomAliases || []).map(norm)]);
  const idSet = new Set((zone.deviceIds || []).map(norm));

  const matched = [];
  const seen = new Set();
  for (const dev of allDevices) {
    const devId = norm(dev.id);
    const devRoom = norm(dev.room);
    if (idSet.has(devId) || aliasSet.has(devRoom)) {
      if (!seen.has(devId)) {
        seen.add(devId);
        matched.push(dev);
      }
    }
  }

  const temps = matched.map((d) => d.temperature_c).filter((t) => typeof t === "number");
  const hums = matched.map((d) => d.humidity_pct).filter((h) => typeof h === "number");
  const avgTemp = temps.length ? temps.reduce((a, b) => a + b, 0) / temps.length : null;
  const avgHum = hums.length ? hums.reduce((a, b) => a + b, 0) / hums.length : null;
  const onlineCount = matched.filter((d) => d.online).length;

  return {
    devices: matched,
    avgTemp: avgTemp !== null ? Number(avgTemp.toFixed(1)) : null,
    avgHum: avgHum !== null ? Math.round(avgHum) : null,
    onlineCount,
  };
}

function renderDeviceRows(devices, unit) {
  if (!devices.length) {
    return `<div class="muted">No live devices mapped to this room yet.</div>`;
  }
  return devices
    .map((d) => {
      const meta = deviceMeta(d.device_type);
      const tempStr =
        d.temperature_c !== null && d.temperature_c !== undefined
          ? `${d.temperature_c.toFixed(1)}°${unit}`
          : d.online === false
            ? "offline"
            : "—";
      const details = [
        meta.label,
        d.provider,
        d.humidity_pct !== null && d.humidity_pct !== undefined ? `${d.humidity_pct.toFixed(0)}% RH` : null,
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

      return `
        <article class="room-card" data-room-key="${esc(norm(room.room))}">
          <div class="room-header">
            <div class="room-name">${esc(room.room)}</div>
            <div class="room-temp ${tempClass(room.avg_temperature_c)}">${esc(avgText)}</div>
          </div>
          <div class="room-meta">${metaParts}</div>
          <div class="device-list">${renderDeviceRows(room.devices, unit)}</div>
        </article>`;
    })
    .join("");
}

function renderFloorFilters() {
  const container = document.getElementById("floor-filters");
  if (!state.manifest) {
    container.innerHTML = "";
    return;
  }
  const buttons = [
    { id: "all", title: "All Floors" },
    ...state.manifest.plans.map((p) => ({ id: p.id, title: p.title })),
  ];
  container.innerHTML = buttons
    .map(
      (b) => `
      <button
        type="button"
        class="pill ${state.activeFloorId === b.id ? "active" : ""}"
        data-floor-id="${esc(b.id)}"
      >${esc(b.title)}</button>`
    )
    .join("");

  container.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.activeFloorId = btn.dataset.floorId || "all";
      await renderFloorPlans();
    });
  });
}

async function loadSvgMarkup(filename) {
  if (!state.svgCache.has(filename)) {
    const res = await fetch(`/floorplans/${filename}`);
    if (!res.ok) {
      throw new Error(`Failed to load ${filename}: HTTP ${res.status}`);
    }
    state.svgCache.set(filename, await res.text());
  }
  return state.svgCache.get(filename);
}

function injectSensorBadge(anchorEl, tempC, unit) {
  anchorEl.replaceChildren();
  const tier = tempTierStyle(tempC);
  const label = tempC !== null && tempC !== undefined ? `${tempC.toFixed(1)}°${unit}` : "—";
  const width = tempC !== null && tempC !== undefined ? 64 : 36;
  const height = 22;

  const rect = document.createElementNS(SVG_NS, "rect");
  rect.setAttribute("x", String(-width / 2));
  rect.setAttribute("y", String(-height / 2));
  rect.setAttribute("width", String(width));
  rect.setAttribute("height", String(height));
  rect.setAttribute("rx", "11");
  rect.setAttribute("fill", tier.badgeFill);
  rect.setAttribute("fill-opacity", "0.9");
  rect.setAttribute("stroke", tier.badgeStroke);
  rect.setAttribute("stroke-width", "1.5");

  const text = document.createElementNS(SVG_NS, "text");
  text.setAttribute("x", "0");
  text.setAttribute("y", "0.5");
  text.setAttribute("text-anchor", "middle");
  text.setAttribute("dominant-baseline", "central");
  text.setAttribute("fill", tier.textFill);
  text.setAttribute("font-family", "Inter, system-ui, sans-serif");
  text.setAttribute("font-size", "11.5");
  text.setAttribute("font-weight", "700");
  text.textContent = label;

  anchorEl.append(rect, text);
}

function updateRoomDrawer(plan, zone, live) {
  const layout = document.querySelector(".floorplan-layout");
  const drawer = document.getElementById("room-drawer");
  if (!plan || !zone) {
    drawer.hidden = true;
    layout.classList.remove("has-drawer");
    return;
  }

  const unit = state.snapshot?.unit || "C";
  const tempText =
    live.avgTemp !== null && live.avgTemp !== undefined ? `${live.avgTemp.toFixed(1)}°${unit}` : "—";
  const humText = live.avgHum !== null && live.avgHum !== undefined ? `${live.avgHum}% RH` : null;

  document.getElementById("drawer-floor").textContent = plan.title;
  document.getElementById("drawer-title").textContent = zone.label;
  document.getElementById("drawer-summary").innerHTML = [
    `<span>Temp: <strong class="${tempClass(live.avgTemp)}">${esc(tempText)}</strong></span>`,
    humText ? `<span>Humidity: ${esc(humText)}</span>` : null,
    `<span>${esc(live.onlineCount)}/${esc(live.devices.length)} online</span>`,
  ]
    .filter(Boolean)
    .join("");
  document.getElementById("drawer-devices").innerHTML = renderDeviceRows(live.devices, unit);

  drawer.hidden = false;
  layout.classList.add("has-drawer");
}

function selectZone(zoneId, plan, zone, live) {
  state.selectedZoneId = zoneId;
  document.querySelectorAll(".floorplan-svg-wrap polygon.is-selected").forEach((el) => {
    el.classList.remove("is-selected");
  });
  const poly = document.getElementById(zoneId);
  if (poly) {
    poly.classList.add("is-selected");
  }
  updateRoomDrawer(plan, zone, live);
}

async function renderFloorPlans() {
  if (!state.manifest || !state.snapshot) return;

  renderFloorFilters();
  const grid = document.getElementById("floorplan-grid");
  const plans =
    state.activeFloorId === "all"
      ? state.manifest.plans
      : state.manifest.plans.filter((p) => p.id === state.activeFloorId);

  grid.classList.toggle("single-floor", plans.length === 1);

  const allDevices = flattenDevices(state.snapshot);
  const unit = state.snapshot.unit || "C";

  const cards = await Promise.all(
    plans.map(async (plan) => {
      const svgMarkup = await loadSvgMarkup(plan.svgLabeled);
      return { plan, svgMarkup };
    })
  );

  grid.innerHTML = cards
    .map(
      ({ plan, svgMarkup }) => `
      <article class="floorplan-card" data-plan-id="${esc(plan.id)}">
        <div class="floorplan-card-header">
          <div class="floorplan-card-title">${esc(plan.title)}</div>
          <span class="muted">${esc(plan.zones.length)} zone(s)</span>
        </div>
        <div class="floorplan-svg-wrap">${svgMarkup}</div>
      </article>`
    )
    .join("");

  let selectedTarget = null;
  for (const { plan } of cards) {
    const cardEl = grid.querySelector(`[data-plan-id="${plan.id}"]`);
    for (const zone of plan.zones) {
      const live = matchZoneLiveData(zone, allDevices);
      const tier = tempTierStyle(live.avgTemp);

      const zonePoly = cardEl.querySelector(`#${zone.zoneId}`);
      const sensorAnchor = cardEl.querySelector(`#${zone.sensorId}`);

      if (zonePoly) {
        if (tier.zoneFill) {
          zonePoly.style.fill = tier.zoneFill;
        } else {
          zonePoly.style.removeProperty("fill");
        }
        if (state.selectedZoneId === zone.zoneId) {
          zonePoly.classList.add("is-selected");
          selectedTarget = { plan, zone, live };
        }
        zonePoly.addEventListener("click", () => selectZone(zone.zoneId, plan, zone, live));
      }

      if (sensorAnchor) {
        injectSensorBadge(sensorAnchor, live.avgTemp, unit);
        sensorAnchor.addEventListener("click", () => selectZone(zone.zoneId, plan, zone, live));
      }
    }
  }

  if (selectedTarget) {
    updateRoomDrawer(selectedTarget.plan, selectedTarget.zone, selectedTarget.live);
  } else if (state.selectedZoneId) {
    updateRoomDrawer(null, null, null);
  }
}

function applyViewMode() {
  const isFloorplan = state.viewMode === "floorplan";
  document.getElementById("rooms-panel").hidden = isFloorplan;
  document.getElementById("floorplan-panel").hidden = !isFloorplan;
  document.getElementById("view-rooms-btn").classList.toggle("active", !isFloorplan);
  document.getElementById("view-floorplan-btn").classList.toggle("active", isFloorplan);
}

function setViewMode(mode) {
  state.viewMode = mode;
  localStorage.setItem(VIEW_STORAGE_KEY, mode);
  applyViewMode();
  if (mode === "floorplan") {
    renderFloorPlans().catch((err) => console.error("Floor plan render failed:", err));
  }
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

async function ensureManifest() {
  if (state.manifest) return state.manifest;
  const res = await fetch(MANIFEST_URL);
  if (!res.ok) {
    throw new Error(`Failed to load ${MANIFEST_URL}: HTTP ${res.status}`);
  }
  state.manifest = await res.json();
  return state.manifest;
}

async function refreshReadings() {
  const readingsTool = state.schema?.tools?.readings || "get_temperatures";
  const args = state.activeProvider ? { provider: state.activeProvider } : {};
  const snapshot = await mcp.callTool(readingsTool, args);
  state.snapshot = snapshot;

  renderStats(snapshot);
  renderIntegrations(snapshot.integrations || []);
  renderProviderFilters(snapshot.integrations || []);
  renderRooms(snapshot.rooms || [], snapshot.unit || "C");

  if (state.viewMode === "floorplan") {
    await ensureManifest();
    await renderFloorPlans();
  }

  const updated = new Date(snapshot.fetched_at).toLocaleTimeString();
  document.getElementById("last-updated").textContent = `Updated ${updated} via MCP`;
}

async function boot() {
  try {
    applyViewMode();
    const [tools, schema] = await Promise.all([
      mcp.listTools(),
      mcp.callTool("get_dashboard_schema", {}),
      ensureManifest(),
    ]);
    state.tools = tools;
    state.schema = schema;
    renderInspector();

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

document.getElementById("view-rooms-btn").addEventListener("click", () => setViewMode("rooms"));
document.getElementById("view-floorplan-btn").addEventListener("click", () => setViewMode("floorplan"));
document.getElementById("drawer-close-btn").addEventListener("click", () => {
  state.selectedZoneId = null;
  document.querySelectorAll(".floorplan-svg-wrap polygon.is-selected").forEach((el) => {
    el.classList.remove("is-selected");
  });
  updateRoomDrawer(null, null, null);
});
document.getElementById("refresh-btn").addEventListener("click", () => {
  refreshReadings().catch((err) => {
    document.getElementById("last-updated").textContent = `MCP error: ${err.message}`;
  });
});

boot();
