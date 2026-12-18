const MCP_ENDPOINT = "/mcp";
const MANIFEST_URL = "/floorplans/floorplan-manifest.json";
const SVG_NS = "http://www.w3.org/2000/svg";
const VIEW_STORAGE_KEY = "climate_manager_view_mode";

const FAVICONS = {
  alert:
    "data:image/svg+xml," +
    encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">' +
        '<path d="M8 1.5L14.8 13.8H1.2Z" fill="#ef4444" stroke="#f59e0b" stroke-width="1.2" stroke-linejoin="round"/>' +
        '<rect x="7.2" y="5.5" width="1.6" height="4.5" rx="0.8" fill="#ffffff"/>' +
        '<circle cx="8" cy="11.8" r="0.95" fill="#ffffff"/>' +
        "</svg>"
    ),
  heating:
    "data:image/svg+xml," +
    encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">' +
        '<path d="M8.6 1.2C8.6 1.2 13 4.8 13 9.2A5 5 0 1 1 3 9.2C3 6.7 4.7 4.6 5.6 3.8C5.4 5.4 6.4 6.2 7.1 5.6C7.8 5 7.4 2.8 8.6 1.2Z" fill="#e05a2b"/>' +
        '<path d="M8 7.4C9.5 8.8 10.2 10 10.2 11.3A2.2 2.2 0 1 1 5.8 11.3C5.8 10 6.8 8.7 8 7.4Z" fill="#fde047"/>' +
        "</svg>"
    ),
  cooling:
    "data:image/svg+xml," +
    encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">' +
        '<g stroke="#0ea5e9" stroke-width="1.5" stroke-linecap="round">' +
        '<line x1="8" y1="1.5" x2="8" y2="14.5"/>' +
        '<line x1="2.4" y1="4.75" x2="13.6" y2="11.25"/>' +
        '<line x1="13.6" y1="4.75" x2="2.4" y2="11.25"/>' +
        '<circle cx="8" cy="8" r="1.8" fill="#0b1120"/>' +
        "</g></svg>"
    ),
  idle:
    "data:image/svg+xml," +
    encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">' +
        '<path d="M8 1.5a2 2 0 0 0-2 2v6.1a3.2 3.2 0 1 0 4 0V3.5a2 2 0 0 0-2-2z" fill="#1e293b" stroke="#64748b" stroke-width="1.3"/>' +
        '<rect x="7.1" y="5" width="1.8" height="5.4" rx="0.9" fill="#64748b"/>' +
        '<circle cx="8" cy="11.8" r="1.9" fill="#64748b"/>' +
        "</svg>"
    ),
};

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
      body: JSON.stringify({ jsonrpc: "2.0", id, method, params }),
    });
    if (!response.ok) {
      throw new Error(`MCP HTTP ${response.status}: ${await response.text()}`);
    }
    const contentType = response.headers.get("content-type") || "";
    const payload = contentType.includes("text/event-stream")
      ? await this.#parseSse(response)
      : await response.json();
    if (payload.error) {
      throw new Error(payload.error.message || "Unknown MCP error");
    }
    return payload.result;
  }

  async #parseSse(response) {
    const lines = (await response.text()).split(/\r?\n/);
    let lastData = null;
    for (const line of lines) {
      if (line.startsWith("data:")) {
        const chunk = line.slice(5).trim();
        if (chunk) lastData = JSON.parse(chunk);
      }
    }
    if (!lastData) throw new Error("Empty SSE response from MCP server");
    return lastData;
  }

  async listTools() {
    const res = await this.request("tools/list", {});
    return res.tools || [];
  }

  async callTool(name, args = {}) {
    const res = await this.request("tools/call", { name, arguments: args });
    if (res.structuredContent !== undefined) return res.structuredContent;
    const textPart = (res.content || []).find((c) => c.type === "text");
    return textPart ? JSON.parse(textPart.text) : null;
  }
}

const mcp = new McpClient(MCP_ENDPOINT);

const state = {
  schema: null,
  tools: [],
  snapshot: null,
  roomConfigs: null,
  manifest: null,
  svgCache: new Map(),
  activeProvider: null,
  activeFloorId: "all",
  selectedZoneId: null,
  activeTab: "rooms",
  eventLevel: "standard",
  viewMode: localStorage.getItem(VIEW_STORAGE_KEY) || "rooms",
  lastFaviconState: null,
  pollTimer: null,
  countdownTimer: null,
  editingRoomKey: null,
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

function roomTemp(room) {
  return room?.temperature_c ?? room?.avg_temperature_c ?? null;
}

function tempClass(tempC) {
  if (tempC === null || tempC === undefined) return "";
  if (tempC < 18) return "temp-cool";
  if (tempC <= 22) return "temp-comfort";
  return "temp-warm";
}

function tempTierStyle(tempC) {
  if (tempC === null || tempC === undefined) {
    return { zoneFill: null, badgeFill: "#0f172a", badgeStroke: "#475569", textFill: "#94a3b8" };
  }
  if (tempC < 15) {
    return { zoneFill: "#163759", badgeFill: "#0b192c", badgeStroke: "#38bdf8", textFill: "#7dd3fc" };
  }
  if (tempC < 18) {
    return { zoneFill: "#1b2f48", badgeFill: "#0d1a2b", badgeStroke: "#60a5fa", textFill: "#93c5fd" };
  }
  if (tempC <= 22) {
    return { zoneFill: "#13392d", badgeFill: "#09211a", badgeStroke: "#34d399", textFill: "#6ee7b7" };
  }
  return { zoneFill: "#462419", badgeFill: "#24110b", badgeStroke: "#fb923c", textFill: "#fdba74" };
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

function computeFaviconState(snapshot) {
  const rooms = snapshot?.rooms || [];
  const integrations = snapshot?.integrations || [];
  const notifications = snapshot?.notifications || [];
  if (
    notifications.length > 0 ||
    rooms.some((r) => Boolean(r.alert)) ||
    integrations.some((i) => i.status === "error")
  ) {
    return "alert";
  }

  const devices = flattenDevices(snapshot);
  const isHeating = devices.some((d) => {
    if (!d.online || !d.mode) return false;
    const m = d.mode.toLowerCase();
    if (m.endsWith(":heating")) return true;
    if (d.device_type === "ac" && m === "heat") return true;
    if (d.device_type === "heater" && m !== "off" && m !== "standby") return true;
    return false;
  });
  if (isHeating) return "heating";

  const isCooling = devices.some((d) => {
    if (!d.online || d.device_type !== "ac" || !d.mode) return false;
    const m = d.mode.toLowerCase();
    return m === "cool" || m === "dry" || m.endsWith(":cooling");
  });
  if (isCooling) return "cooling";

  return "idle";
}

function updateFavicon(snapshot) {
  const nextState = computeFaviconState(snapshot);
  if (state.lastFaviconState === nextState) return;
  state.lastFaviconState = nextState;

  let link = document.querySelector('link[rel="icon"]');
  if (!link) {
    link = document.createElement("link");
    link.rel = "icon";
    document.head.appendChild(link);
  }
  link.type = "image/svg+xml";
  link.href = FAVICONS[nextState] || FAVICONS.idle;
}

function formatRemaining(expiresAtIso) {
  if (!expiresAtIso) return null;
  const ms = new Date(expiresAtIso).getTime() - Date.now();
  if (ms <= 0) return null;
  const totalSec = Math.ceil(ms / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function activeBoostFor(roomName) {
  const boosts = state.snapshot?.active_boosts || {};
  return boosts[roomName] || boosts.all || null;
}

function renderHeaderControls(snapshot) {
  const season = snapshot.season_mode || "winter";
  document.body.dataset.season = season;
  document.getElementById("season-winter-btn").classList.toggle("active", season === "winter");
  document.getElementById("season-summer-btn").classList.toggle("active", season === "summer");

  const houseMode = snapshot.house_mode || "home";
  document.querySelectorAll(".house-mode-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.houseMode === houseMode);
  });

  const allBoost = snapshot.active_boosts?.all;
  const rem = allBoost ? formatRemaining(allBoost.expires_at) : null;
  const boostAllBtn = document.getElementById("boost-all-btn");
  boostAllBtn.classList.toggle("active", Boolean(rem));
  boostAllBtn.textContent = rem ? `🚀 Boost All (${rem})` : "🚀 Boost All (1h)";

  const notifCount = (snapshot.notifications || []).length;
  const badge = document.getElementById("nav-notif-badge");
  badge.hidden = notifCount === 0;
  badge.textContent = String(notifCount);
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
        d.sensor_role && d.sensor_role !== "reference" ? d.sensor_role : null,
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
  const temps = snapshot.rooms.map(roomTemp).filter((t) => typeof t === "number");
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

function renderRooms(rooms, unit, notifications) {
  const grid = document.getElementById("rooms-grid");
  if (!rooms.length) {
    grid.innerHTML = `<div class="muted">No devices returned by active providers.</div>`;
    return;
  }

  const notifRooms = new Set(
    (notifications || []).map((n) => norm(n.room)).filter(Boolean)
  );

  grid.innerHTML = rooms
    .map((room) => {
      const currentTemp = roomTemp(room);
      const avgText =
        currentTemp !== null && currentTemp !== undefined
          ? `${currentTemp.toFixed(1)}°${unit}`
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

      const metaParts = [
        room.zone_group ? `Zone: ${room.zone_group}` : null,
        rangeText,
        humText,
        `${room.online_count}/${room.device_count} online`,
      ]
        .filter(Boolean)
        .map((m) => `<span>${esc(m)}</span>`)
        .join("");

      const hasAlert = Boolean(room.alert) || notifRooms.has(norm(room.room));
      const boost = activeBoostFor(room.room);
      const rem = boost ? formatRemaining(boost.expires_at) : null;
      const alertBanner = room.alert ? `<div class="badge error">⚠️ ${esc(room.alert)}</div>` : "";

      return `
        <article class="room-card ${hasAlert ? "has-alert" : ""}" data-room-key="${esc(norm(room.room))}" style="cursor: pointer;">
          <div class="room-header">
            <div class="room-title-wrap">
              <div class="room-name">${hasAlert ? "⚠️ " : ""}${esc(room.room)}</div>
            </div>
            <div class="room-right">
              <button
                type="button"
                class="boost-btn room-boost-btn ${rem ? "active" : ""}"
                data-boost-room="${esc(room.room)}"
                title="Toggle 1-hour boost"
              >${rem ? `🚀 ${rem}` : "🚀 1h"}</button>
              <div class="room-temp ${tempClass(currentTemp)}">${esc(avgText)}</div>
            </div>
          </div>
          ${alertBanner}
          <div class="room-meta">${metaParts}</div>
          <div class="device-list">${renderDeviceRows(room.devices, unit)}</div>
        </article>`;
    })
    .join("");

  grid.querySelectorAll(".room-boost-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.boostRoom;
      const active = Boolean(state.snapshot?.active_boosts?.[target]);
      toggleBoost(target, active);
    });
  });
}

function renderNotifications(notifications) {
  const list = document.getElementById("notifications-list");
  document.getElementById("notif-summary").textContent = `${notifications.length} active`;
  if (!notifications.length) {
    list.innerHTML = `<div class="muted">No active conflicts, high-limit warnings, or offline critical sensors.</div>`;
    return;
  }
  list.innerHTML = notifications
    .map(
      (n) => `
      <div class="notif-card">
        <div class="integration-top">
          <strong>⚠️ ${esc(n.title)}</strong>
          <span class="badge ${esc(n.severity)}">${esc(n.severity)}</span>
        </div>
        <div style="margin-top:6px">${esc(n.message)}</div>
        <div class="muted" style="margin-top:4px">Recommended: ${esc(n.recommendation)}</div>
      </div>`
    )
    .join("");
}

async function loadEvents() {
  const res = await fetch(`/api/events?level=${encodeURIComponent(state.eventLevel)}&limit=100`);
  if (!res.ok) throw new Error(`Events HTTP ${res.status}`);
  const data = await res.json();
  const list = document.getElementById("events-list");
  if (!data.events.length) {
    list.innerHTML = `<div class="muted">No events recorded for tier "${esc(state.eventLevel)}".</div>`;
    return;
  }
  list.innerHTML = data.events
    .map(
      (e) => `
      <div class="event-row">
        <div>
          <div><span class="badge ${e.level === "debug" ? "planned" : "connected"}">${esc(e.level)}</span> <strong>${esc(e.category)}</strong> — ${esc(e.message)}</div>
          ${e.room ? `<div class="muted">Room: ${esc(e.room)}</div>` : ""}
        </div>
        <div class="muted">${esc(new Date(e.timestamp).toLocaleString())}</div>
      </div>`
    )
    .join("");
}

function populateSettingsForm(snapshot) {
  const form = document.getElementById("settings-form");
  if (!form || !snapshot) return;
  const sched = snapshot.schedule || {};
  const targets = snapshot.default_targets || {};
  for (const [key, val] of Object.entries({ ...sched, ...targets })) {
    const input = form.elements.namedItem(key);
    if (input && document.activeElement !== input) {
      input.value = String(val);
    }
  }
}

function priorityTemperature(devices) {
  for (const role of ["reference", "ac_intake", "trv_local", "auxiliary"]) {
    const temps = devices
      .filter((d) => d.online && d.sensor_role === role && typeof d.temperature_c === "number")
      .map((d) => d.temperature_c);
    if (temps.length) {
      return Number((temps.reduce((a, b) => a + b, 0) / temps.length).toFixed(1));
    }
  }
  return null;
}

function matchZoneLiveData(zone, snapshot) {
  const aliasSet = new Set([norm(zone.label), ...(zone.roomAliases || []).map(norm)]);
  const idSet = new Set((zone.deviceIds || []).map(norm));
  const matchedSummary = (snapshot?.rooms || []).find((r) => aliasSet.has(norm(r.room)));

  const matched = [];
  const seen = new Set();
  for (const dev of flattenDevices(snapshot)) {
    const devId = norm(dev.id);
    const devRoom = norm(dev.room);
    if (idSet.has(devId) || aliasSet.has(devRoom)) {
      if (!seen.has(devId)) {
        seen.add(devId);
        matched.push(dev);
      }
    }
  }

  const summaryTemp = matchedSummary ? roomTemp(matchedSummary) : null;
  const avgTemp = summaryTemp !== null ? summaryTemp : priorityTemperature(matched);
  const hums = matched.map((d) => d.humidity_pct).filter((h) => typeof h === "number");
  const avgHum = hums.length ? Math.round(hums.reduce((a, b) => a + b, 0) / hums.length) : null;
  const onlineCount = matched.filter((d) => d.online).length;

  return { devices: matched, avgTemp, avgHum, onlineCount, alert: matchedSummary?.alert || null };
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
    if (!res.ok) throw new Error(`Failed to load ${filename}: HTTP ${res.status}`);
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
    live.alert ? `<span class="badge error">⚠️ ${esc(live.alert)}</span>` : null,
  ]
    .filter(Boolean)
    .join("");
  document.getElementById("drawer-devices").innerHTML = renderDeviceRows(live.devices, unit);

  // Room Controls section (between summary and device list)
  const controlsEl = document.getElementById("drawer-room-controls");
  const roomKey = norm(zone.label);
  const config = state.roomConfigs && state.roomConfigs[roomKey]
    ? state.roomConfigs[roomKey]
    : { occupied: true, target_home_c: 20, target_away_c: 16, target_night_c: 18 };
  if (config) {
    controlsEl.hidden = false;
    controlsEl.innerHTML = `
      <div class="room-control-group">
        <label class="room-control-label">Occupied</label>
        <input type="checkbox" ${config.occupied ? "checked" : ""} data-room-key="${esc(roomKey)}" class="drawer-occupied-chbx">
      </div>
      <div class="room-control-group">
        <label class="room-control-label">Home (°C)</label>
        <input type="number" step="0.5" min="5" max="30" value="${config.target_home_c || 20}" data-room-key="${esc(roomKey)}" class="drawer-home-input">
      </div>
      <div class="room-control-group">
        <label class="room-control-label">Away (°C)</label>
        <input type="number" step="0.5" min="5" max="30" value="${config.target_away_c || 16}" data-room-key="${esc(roomKey)}" class="drawer-away-input">
      </div>
      <div class="room-control-group">
        <label class="room-control-label">Night (°C)</label>
        <input type="number" step="0.5" min="5" max="30" value="${config.target_night_c || 18}" data-room-key="${esc(roomKey)}" class="drawer-night-input">
      </div>
    `;
    const occupiedInput = controlsEl.querySelector(".drawer-occupied-chbx");
    const homeInput = controlsEl.querySelector(".drawer-home-input");
    const awayInput = controlsEl.querySelector(".drawer-away-input");
    const nightInput = controlsEl.querySelector(".drawer-night-input");
    const onChange = async () => {
      const patch = {};
      if (occupiedInput) patch.occupied = occupiedInput.checked;
      if (homeInput) patch.target_home_c = parseFloat(homeInput.value) || 20;
      if (awayInput) patch.target_away_c = parseFloat(awayInput.value) || 16;
      if (nightInput) patch.target_night_c = parseFloat(nightInput.value) || 18;
      try {
        await patchRoomConfig(roomKey, patch);
      } catch (err) {
        console.error("Drawer room config save failed:", err);
      }
    };
    occupiedInput?.addEventListener("change", onChange);
    homeInput?.addEventListener("change", onChange);
    awayInput?.addEventListener("change", onChange);
    nightInput?.addEventListener("change", onChange);
  } else {
    controlsEl.hidden = true;
  }

  drawer.hidden = false;
  layout.classList.add("has-drawer");
}

function selectZone(zoneId, plan, zone, live) {
  state.selectedZoneId = zoneId;
  document.querySelectorAll(".floorplan-svg-wrap polygon.is-selected").forEach((el) => {
    el.classList.remove("is-selected");
  });
  const poly = document.getElementById(zoneId);
  if (poly) poly.classList.add("is-selected");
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
  const unit = state.snapshot.unit || "C";

  const cards = await Promise.all(
    plans.map(async (plan) => ({ plan, svgMarkup: await loadSvgMarkup(plan.svgLabeled) }))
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
      const live = matchZoneLiveData(zone, state.snapshot);
      const tier = tempTierStyle(live.avgTemp);
      const zonePoly = cardEl.querySelector(`#${zone.zoneId}`);
      const sensorAnchor = cardEl.querySelector(`#${zone.sensorId}`);

      if (zonePoly) {
        if (tier.zoneFill) zonePoly.style.fill = tier.zoneFill;
        else zonePoly.style.removeProperty("fill");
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

function setActiveTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tab);
  });
  ["rooms", "notifications", "events", "settings", "room-config"].forEach((id) => {
    document.getElementById(`tab-${id}`).hidden = id !== tab;
  });
  if (tab === "events") {
    loadEvents().catch((err) => console.error("Events load failed:", err));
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
  if (!res.ok) throw new Error(`Failed to load ${MANIFEST_URL}: HTTP ${res.status}`);
  state.manifest = await res.json();
  return state.manifest;
}

async function putSettings(patch) {
  const res = await fetch("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Settings update failed: HTTP ${res.status}`);
  await refreshReadings();
}

async function fetchRoomConfigs() {
  const res = await fetch("/api/rooms");
  if (!res.ok) throw new Error(`Room configs fetch failed: HTTP ${res.status}`);
  const data = await res.json();
  state.roomConfigs = data.rooms || {};
  return state.roomConfigs;
}

async function patchRoomConfig(roomKey, patch) {
  const roomName = roomKey.replace(/-/g, " ");
  const res = await fetch(`/api/rooms/${encodeURIComponent(roomName)}/config`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) {
    const errData = await res.json().catch(() => ({}));
    throw new Error(errData.error || `Room config update failed: HTTP ${res.status}`);
  }
  const data = await res.json();
  await fetchRoomConfigs();
  return data;
}

function showRoomConfigStatus(message) {
  const el = document.getElementById("room-config-status");
  if (el) el.textContent = message;
  const statusEl = document.getElementById("room-config-save-status");
  if (statusEl) statusEl.textContent = message;
  setTimeout(() => {
    if (el) el.textContent = "";
    if (statusEl) statusEl.textContent = "";
  }, 3000);
}

async function toggleBoost(target, currentlyActive) {
  const res = await fetch("/api/boost", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      target,
      action: currentlyActive ? "cancel" : "start",
      duration_minutes: 60,
      delta_c: 1.5,
    }),
  });
  if (!res.ok) throw new Error(`Boost update failed: HTTP ${res.status}`);
  await refreshReadings();
}

async function refreshReadings() {
  const qs = state.activeProvider ? `?provider=${encodeURIComponent(state.activeProvider)}` : "";
  const res = await fetch(`/api/status${qs}`);
  if (!res.ok) throw new Error(`Status HTTP ${res.status}`);
  const snapshot = await res.json();
  state.snapshot = snapshot;

  updateFavicon(snapshot);
  renderHeaderControls(snapshot);
  renderStats(snapshot);
  renderIntegrations(snapshot.integrations || []);
  renderProviderFilters(snapshot.integrations || []);
  renderRooms(snapshot.rooms || [], snapshot.unit || "C", snapshot.notifications || []);
  renderNotifications(snapshot.notifications || []);
  populateSettingsForm(snapshot);

  try {
    await fetchRoomConfigs();
    populateRoomConfigTable();
  } catch (err) {
    console.error("Room config fetch failed:", err);
  }

  if (state.viewMode === "floorplan") {
    await ensureManifest();
    await renderFloorPlans();
  }
  if (state.activeTab === "events") {
    await loadEvents();
  }

  const updated = new Date(snapshot.fetched_at).toLocaleTimeString();
  document.getElementById("last-updated").textContent = `Updated ${updated}`;
}

async function boot() {
  try {
    applyViewMode();
    setActiveTab("rooms");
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

    if (state.countdownTimer) clearInterval(state.countdownTimer);
    state.countdownTimer = setInterval(() => {
      if (!state.snapshot) return;
      if (Object.keys(state.snapshot.active_boosts || {}).length > 0) {
        renderHeaderControls(state.snapshot);
        renderRooms(
          state.snapshot.rooms || [],
          state.snapshot.unit || "C",
          state.snapshot.notifications || []
        );
      }
    }, 1000);
  } catch (err) {
    document.getElementById("last-updated").textContent = `Error: ${err.message}`;
    console.error(err);
  }
}

document.getElementById("season-winter-btn").addEventListener("click", () => {
  putSettings({ season_mode: "winter" }).catch((err) => console.error(err));
});
document.getElementById("season-summer-btn").addEventListener("click", () => {
  putSettings({ season_mode: "summer" }).catch((err) => console.error(err));
});
document.querySelectorAll(".house-mode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    putSettings({ house_mode: btn.dataset.houseMode }).catch((err) => console.error(err));
  });
});
document.getElementById("boost-all-btn").addEventListener("click", () => {
  const active = Boolean(state.snapshot?.active_boosts?.all);
  toggleBoost("all", active).catch((err) => console.error(err));
});
document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
});
document.querySelectorAll("#event-level-filters button").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.eventLevel = btn.dataset.level;
    document.querySelectorAll("#event-level-filters button").forEach((b) => {
      b.classList.toggle("active", b.dataset.level === state.eventLevel);
    });
    loadEvents().catch((err) => console.error(err));
  });
});
document.getElementById("settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const statusEl = document.getElementById("settings-save-status");
  try {
    await putSettings({
      schedule: {
        home_start: String(fd.get("home_start")),
        night_start: String(fd.get("night_start")),
        offpeak_start: String(fd.get("offpeak_start")),
        offpeak_end: String(fd.get("offpeak_end")),
      },
      default_targets: {
        home_living_c: Number(fd.get("home_living_c")),
        home_bedroom_c: Number(fd.get("home_bedroom_c")),
        night_bedroom_c: Number(fd.get("night_bedroom_c")),
        night_downstairs_c: Number(fd.get("night_downstairs_c")),
        away_c: Number(fd.get("away_c")),
        shed_office_c: Number(fd.get("shed_office_c")),
        shed_high_limit_c: Number(fd.get("shed_high_limit_c")),
      },
    });
    statusEl.textContent = "Saved.";
    setTimeout(() => {
      statusEl.textContent = "";
    }, 3000);
  } catch (err) {
    statusEl.textContent = `Save failed: ${err.message}`;
  }
});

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
    document.getElementById("last-updated").textContent = `Error: ${err.message}`;
  });
});

function initRoomConfigModal() {
  const modal = document.getElementById("room-config-modal");
  const modalClose = modal.querySelector(".modal-close");
  const modalSave = modal.querySelector(".modal-save");
  const modalCancel = modal.querySelector(".modal-cancel");
  const roomCards = document.querySelectorAll(".room-card");

  // Default room config values
  const defaultConfig = {
    occupied: true,
    target_home_c: 20,
    target_away_c: 16,
    target_night_c: 18,
  };

  // Open modal on room card click
  roomCards.forEach((card) => {
    card.addEventListener("click", (e) => {
      // Don't open if clicking on interactive elements inside
      const target = e.target;
      const interactiveTags = ["BUTTON", "INPUT", "SELECT", "TEXTAREA"];
      if (interactiveTags.includes(target.tagName)) return;

      const roomKey = card.getAttribute("data-room-key");
      state.editingRoomKey = roomKey;
      const roomName = roomKey.replace(/-/g, " ");
      // Get config from state.roomConfigs if available, otherwise use defaults
      const roomConfig = state.roomConfigs && state.roomConfigs[roomKey]
        ? state.roomConfigs[roomKey]
        : defaultConfig;

      // Set modal content
      document.getElementById("modal-room-name").textContent = roomName;
      document.getElementById("modal-occupied").checked = roomConfig.occupied !== false;
      document.getElementById("modal-home").value = roomConfig.target_home_c || 20;
      document.getElementById("modal-away").value = roomConfig.target_away_c || 16;
      document.getElementById("modal-night").value = roomConfig.target_night_c || 18;

      // Show modal
      modal.hidden = false;
      document.body.style.overflow = "hidden";
    });
  });

  // Close modal functions
  const closeModal = () => {
    modal.hidden = true;
    document.body.style.overflow = "";
  };

  modalClose.addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });
  modalCancel.addEventListener("click", closeModal);

  // Save room config
  modalSave.addEventListener("click", async () => {
    const roomKey = state.editingRoomKey;
    if (!roomKey) return;

    const patch = {
      occupied: document.getElementById("modal-occupied").checked,
      target_home_c: parseFloat(document.getElementById("modal-home").value) || 20,
      target_away_c: parseFloat(document.getElementById("modal-away").value) || 16,
      target_night_c: parseFloat(document.getElementById("modal-night").value) || 18,
    };

    try {
      await patchRoomConfig(roomKey, patch);
      closeModal();
    } catch (err) {
      alert("Error saving room config: " + err.message);
    }
  });
}

// Populate room config table from roomConfigs
function populateRoomConfigTable() {
  const tableBody = document.getElementById("room-config-table-body");
  if (!tableBody || !state.roomConfigs) return;

  // Sort rooms alphabetically
  const roomNames = Object.keys(state.roomConfigs).sort();
  tableBody.innerHTML = roomNames.map((roomKey) => {
    const config = state.roomConfigs[roomKey];
    return `
      <tr>
        <td>${roomKey.replace(/-/g, " ")}</td>
        <td><input type="checkbox" ${config.occupied ? "checked" : ""} data-room-key="${roomKey}" class="room-occupied-chbx"></td>
        <td><input type="number" step="0.5" min="5" max="30" value="${config.target_home_c || 20}" data-room-key="${roomKey}" class="room-home-input"></td>
        <td><input type="number" step="0.5" min="5" max="30" value="${config.target_away_c || 16}" data-room-key="${roomKey}" class="room-away-input"></td>
        <td><input type="number" step="0.5" min="5" max="30" value="${config.target_night_c || 18}" data-room-key="${roomKey}" class="room-night-input"></td>
      </tr>
    `;
  }).join("");

  // Wire up change handlers for each row
  roomNames.forEach((roomKey) => {
    const row = tableBody.querySelector(`tr:has([data-room-key="${roomKey}"])`);
    if (!row) return;
    const occupiedInput = row.querySelector(".room-occupied-chbx");
    const homeInput = row.querySelector(".room-home-input");
    const awayInput = row.querySelector(".room-away-input");
    const nightInput = row.querySelector(".room-night-input");
    const onChange = async () => {
      const patch = {};
      if (occupiedInput) patch.occupied = occupiedInput.checked;
      if (homeInput) patch.target_home_c = parseFloat(homeInput.value) || 20;
      if (awayInput) patch.target_away_c = parseFloat(awayInput.value) || 16;
      if (nightInput) patch.target_night_c = parseFloat(nightInput.value) || 18;
      try {
        await patchRoomConfig(roomKey, patch);
        showRoomConfigStatus(`Saved ${roomKey.replace(/-/g, " ")}.`);
      } catch (err) {
        showRoomConfigStatus(`Save failed for ${roomKey.replace(/-/g, " ")}: ${err.message}`);
      }
    };
    occupiedInput?.addEventListener("change", onChange);
    homeInput?.addEventListener("change", onChange);
    awayInput?.addEventListener("change", onChange);
    nightInput?.addEventListener("change", onChange);
  });
}

boot();
