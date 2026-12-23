/* RouteX — Frontend Application Controller
 * Connects every page to the Flask REST API (DynamoDB/SNS in AWS mode,
 * persistent JSON + simulated SNS in Local Demo mode).
 */

(() => {
  "use strict";

  const PAGE = document.body.dataset.page || "overview";

  const state = {
    routes: [],
    buses: [],
    alerts: [],
    selectedRouteFilter: "ALL",
    selectedMapBusId: null,
    selectedMapStopId: null,
    autoLiveTimer: null,
    isSimulating: false,
  };

  const STATUS_COLOR = {
    ON_TIME: "#059669",
    DELAYED: "#d97706",
    BREAKDOWN: "#dc2626",
    MAINTENANCE: "#64748b",
    OFFLINE: "#94a3b8",
  };

  /* ------------------------------------------------------------------ */
  /* Utilities                                                          */
  /* ------------------------------------------------------------------ */
  function escapeHtml(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function badgeClass(value) {
    const k = String(value || "").toLowerCase().replace(/[^a-z0-9_]/g, "-");
    return `badge badge-${k}`;
  }

  function formatLabel(value) {
    return String(value || "").replace(/_/g, " ");
  }

  function formatTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function formatDateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  async function api(path, options = {}) {
    const opts = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const res = await fetch(path, opts);
    let json = {};
    try {
      json = await res.json();
    } catch (_) {
      json = { ok: false, error: `Server returned HTTP ${res.status}` };
    }
    if (!res.ok || json.ok === false) {
      throw new Error(json.error || `Request failed (${res.status})`);
    }
    return json;
  }

  function toast(message, type = "info") {
    const host = document.getElementById("toastContainer");
    if (!host) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    host.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(8px)";
      el.style.transition = "all 0.2s ease";
      setTimeout(() => el.remove(), 220);
    }, 3600);
  }

  function openModal(title, htmlContent) {
    document.getElementById("modalTitle").textContent = title;
    document.getElementById("modalBody").innerHTML = htmlContent;
    document.getElementById("modalBackdrop").classList.add("open");
  }

  function closeModal() {
    document.getElementById("modalBackdrop").classList.remove("open");
  }

  function svgEl(tag, attrs = {}) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) {
      el.setAttribute(k, String(v));
    }
    return el;
  }

  /* ------------------------------------------------------------------ */
  /* Shared Chrome                                                      */
  /* ------------------------------------------------------------------ */
  function initShell() {
    // Mobile sidebar toggle
    const sidebar = document.getElementById("sidebar");
    const overlay = document.getElementById("sidebarOverlay");
    const menuBtn = document.getElementById("menuBtn");
    if (menuBtn) {
      menuBtn.addEventListener("click", () => {
        sidebar.classList.toggle("open");
        overlay.classList.toggle("open");
      });
    }
    if (overlay) {
      overlay.addEventListener("click", () => {
        sidebar.classList.remove("open");
        overlay.classList.remove("open");
      });
    }

    // Modal close handlers
    const closeBtn = document.getElementById("modalCloseBtn");
    const backdrop = document.getElementById("modalBackdrop");
    if (closeBtn) closeBtn.addEventListener("click", closeModal);
    if (backdrop) {
      backdrop.addEventListener("click", (e) => {
        if (e.target === backdrop) closeModal();
      });
    }

    // Live clock
    const clock = document.getElementById("liveClock");
    const tickClock = () => {
      if (clock) clock.textContent = new Date().toLocaleTimeString();
    };
    tickClock();
    setInterval(tickClock, 1000);

    // Fetch active alert count for sidebar badge
    refreshNavAlertBadge();
  }

  async function refreshNavAlertBadge() {
    try {
      const res = await api("/api/alerts?status=ACTIVE");
      const badge = document.getElementById("navAlertBadge");
      if (!badge) return;
      const count = res.data.length;
      badge.textContent = String(count);
      badge.classList.toggle("show", count > 0);
    } catch (_) {
      /* ignore silent badge error */
    }
  }

  function populateRouteSelect(selectEl, routes, includeAll = false, allLabel = "All Routes") {
    if (!selectEl) return;
    const prev = selectEl.value;
    let html = includeAll ? `<option value="ALL">${escapeHtml(allLabel)}</option>` : "";
    for (const r of routes) {
      html += `<option value="${escapeHtml(r.route_id)}">Route ${escapeHtml(r.code)} — ${escapeHtml(r.name)}</option>`;
    }
    selectEl.innerHTML = html;
    if (prev && [...selectEl.options].some((o) => o.value === prev)) {
      selectEl.value = prev;
    }
  }

  /* ------------------------------------------------------------------ */
  /* Live Simulation Helper                                             */
  /* ------------------------------------------------------------------ */
  async function runSimulationTick(onDone) {
    if (state.isSimulating) return;
    state.isSimulating = true;
    try {
      const res = await api("/api/buses/simulate", { method: "POST" });
      if (typeof onDone === "function") await onDone(res);
    } catch (err) {
      toast(`Simulation error: ${err.message}`, "error");
    } finally {
      state.isSimulating = false;
    }
  }

  function toggleAutoLive(btnEl, onTick) {
    if (state.autoLiveTimer) {
      clearInterval(state.autoLiveTimer);
      state.autoLiveTimer = null;
      btnEl.classList.remove("running");
      btnEl.textContent = "Start Auto-Track";
      toast("Auto-tracking paused.", "info");
    } else {
      btnEl.classList.add("running");
      btnEl.textContent = "Auto-Tracking Live";
      runSimulationTick(onTick);
      state.autoLiveTimer = setInterval(() => runSimulationTick(onTick), 3500);
      toast("Live fleet auto-tracking enabled (every 3.5s).", "success");
    }
  }

  /* ------------------------------------------------------------------ */
  /* PAGE: OVERVIEW & INTERACTIVE TRANSIT MAP                           */
  /* ------------------------------------------------------------------ */
  async function loadOverview() {
    try {
      const { data } = await api("/api/dashboard");
      state.routes = data.routes || [];
      state.buses = data.buses || [];
      state.alerts = data.alerts || [];

      const k = data.kpis;
      document.getElementById("kpiBusesInService").textContent = `${k.buses_in_service}/${k.total_buses}`;
      document.getElementById("kpiBusesMeta").textContent = `${k.buses_on_time} on time · ${k.buses_delayed} delayed · ${k.buses_breakdown} down`;

      document.getElementById("kpiOnTimeRate").textContent = `${k.on_time_rate}%`;
      document.getElementById("kpiDelayMeta").textContent = `Avg delay: ${k.avg_delay_mins} min`;

      document.getElementById("kpiActiveAlerts").textContent = String(k.active_alerts);
      document.getElementById("kpiAlertsMeta").textContent = `${data.all_alerts_count} total logged alerts`;

      document.getElementById("kpiSubscribers").textContent = String(k.active_subscriptions);
      document.getElementById("kpiNotifMeta").textContent = `SNS events logged: ${k.total_notifications}`;

      const badge = document.getElementById("navAlertBadge");
      if (badge) {
        badge.textContent = String(k.active_alerts);
        badge.classList.toggle("show", k.active_alerts > 0);
      }

      document.getElementById("mapUpdatedText").textContent =
        `Last synced ${formatTime(data.system.timestamp)} · Click any bus or stop for live details`;

      renderMapRouteFilters();
      renderTransitMap();
      renderOverviewAlerts(data.alerts || []);
      renderOverviewNotifications(data.recent_notifications || []);

      if (state.selectedMapBusId) {
        const b = state.buses.find((x) => x.bus_id === state.selectedMapBusId);
        if (b) showBusInspector(b);
      } else if (state.selectedMapStopId) {
        showStopInspector(state.selectedMapStopId);
      }
    } catch (err) {
      toast(`Failed to load dashboard: ${err.message}`, "error");
    }
  }

  function renderMapRouteFilters() {
    const bar = document.getElementById("mapRouteFilters");
    if (!bar) return;
    let html = `<button type="button" class="chip ${state.selectedRouteFilter === "ALL" ? "active" : ""}" data-route="ALL">All Lines (${state.routes.length})</button>`;
    for (const r of state.routes) {
      const active = state.selectedRouteFilter === r.route_id ? "active" : "";
      html += `<button type="button" class="chip ${active}" data-route="${escapeHtml(r.route_id)}">
        <span class="chip-dot" style="background:${escapeHtml(r.color)}"></span>${escapeHtml(r.code)} ${escapeHtml(r.name)}
      </button>`;
    }
    bar.innerHTML = html;
    bar.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.selectedRouteFilter = chip.dataset.route;
        renderMapRouteFilters();
        renderTransitMap();
      });
    });
  }

  function renderTransitMap() {
    const routesLayer = document.getElementById("mapRoutesLayer");
    const stopsLayer = document.getElementById("mapStopsLayer");
    const busesLayer = document.getElementById("mapBusesLayer");
    if (!routesLayer || !stopsLayer || !busesLayer) return;

    routesLayer.innerHTML = "";
    stopsLayer.innerHTML = "";
    busesLayer.innerHTML = "";

    const filter = state.selectedRouteFilter;
    const stopMap = new Map();

    // Draw route lines
    for (const route of state.routes) {
      const stops = route.stops || [];
      if (stops.length < 2) continue;
      const pts = stops.map((s) => `${s.x},${s.y}`).join(" ");
      const isDimmed = filter !== "ALL" && filter !== route.route_id;

      // White halo for crisp intersections
      routesLayer.appendChild(
        svgEl("polyline", {
          points: pts,
          fill: "none",
          stroke: "#ffffff",
          "stroke-width": isDimmed ? 5 : 9,
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          opacity: isDimmed ? 0.25 : 0.9,
        })
      );

      const line = svgEl("polyline", {
        points: pts,
        class: `route-line ${isDimmed ? "dimmed" : ""}`,
        stroke: route.color || "#0284c7",
        "stroke-width": filter === route.route_id ? 6.5 : 4.8,
      });
      line.addEventListener("click", () => {
        state.selectedRouteFilter = state.selectedRouteFilter === route.route_id ? "ALL" : route.route_id;
        renderMapRouteFilters();
        renderTransitMap();
      });
      routesLayer.appendChild(line);

      // Register stops for shared transfer detection
      for (const s of route.stops_with_eta || stops) {
        const key = s.stop_id || s.name;
        if (!stopMap.has(key)) {
          stopMap.set(key, {
            stop_id: key,
            name: s.name,
            x: s.x,
            y: s.y,
            landmark: s.landmark || "",
            lines: [],
          });
        }
        stopMap.get(key).lines.push({
          route_id: route.route_id,
          code: route.code,
          name: route.name,
          color: route.color,
          eta_mins: s.eta_mins,
          approaching_bus: s.approaching_bus,
          eta_status: s.eta_status,
        });
      }
    }

    // Draw stop nodes
    const tooltip = document.getElementById("mapTooltip");
    const mapWrap = document.getElementById("mapWrap");

    const showTip = (evt, html) => {
      if (!tooltip || !mapWrap) return;
      tooltip.innerHTML = html;
      const rect = mapWrap.getBoundingClientRect();
      let left = evt.clientX - rect.left + 14;
      let top = evt.clientY - rect.top - 10;
      if (left + 230 > rect.width) left = evt.clientX - rect.left - 235;
      if (top < 8) top = 12;
      tooltip.style.left = `${left}px`;
      tooltip.style.top = `${top}px`;
      tooltip.classList.add("show");
    };
    const hideTip = () => tooltip && tooltip.classList.remove("show");

    for (const stop of stopMap.values()) {
      const servesFilter = filter === "ALL" || stop.lines.some((l) => l.route_id === filter);
      const isHub = stop.lines.length >= 2;
      const g = svgEl("g", {
        class: "stop-node",
        opacity: servesFilter ? 1 : 0.22,
      });
      g.appendChild(
        svgEl("circle", {
          cx: stop.x,
          cy: stop.y,
          r: isHub ? 7.5 : 5.2,
          fill: "#ffffff",
          stroke: isHub ? "#0f172a" : stop.lines[0]?.color || "#0284c7",
          "stroke-width": isHub ? 3 : 2.4,
        })
      );
      if (isHub) {
        g.appendChild(
          svgEl("circle", {
            cx: stop.x,
            cy: stop.y,
            r: 2.3,
            fill: "#0f172a",
          })
        );
      }

      const labelY = stop.y > 470 ? stop.y + 18 : stop.y - 11;
      const label = svgEl("text", {
        x: stop.x,
        y: labelY,
        "text-anchor": "middle",
        class: "stop-label",
      });
      label.textContent = stop.name;
      g.appendChild(label);

      g.addEventListener("mousemove", (e) => {
        const linesHtml = stop.lines
          .map(
            (l) =>
              `<div style="display:flex;justify-content:space-between;gap:10px;">
                <span><strong style="color:${escapeHtml(l.color)}">●</strong> ${escapeHtml(l.code)}</span>
                <span class="mono">${l.eta_mins != null ? `${l.eta_mins} min` : "—"}</span>
              </div>`
          )
          .join("");
        showTip(e, `<strong>${escapeHtml(stop.name)}</strong>${stop.landmark ? `<div style="color:#94a3b8;font-size:0.72rem">${escapeHtml(stop.landmark)}</div>` : ""}<div style="margin-top:5px;">${linesHtml}</div>`);
      });
      g.addEventListener("mouseleave", hideTip);
      g.addEventListener("click", () => {
        state.selectedMapBusId = null;
        state.selectedMapStopId = stop.stop_id;
        showStopInspector(stop.stop_id, stop);
      });

      stopsLayer.appendChild(g);
    }

    // Draw live bus markers
    for (const bus of state.buses) {
      if (filter !== "ALL" && bus.route_id !== filter) continue;
      if (bus.status === "OFFLINE") continue;
      const statusColor = STATUS_COLOR[bus.status] || "#059669";
      const isSelected = state.selectedMapBusId === bus.bus_id;

      const g = svgEl("g", {
        class: "bus-marker",
        transform: `translate(${bus.x}, ${bus.y})`,
      });

      if (bus.status === "DELAYED" || bus.status === "BREAKDOWN") {
        g.appendChild(
          svgEl("circle", {
            cx: 0,
            cy: 0,
            r: 14,
            fill: statusColor,
            class: "bus-pulse",
            opacity: 0.45,
          })
        );
      }

      if (isSelected) {
        g.appendChild(
          svgEl("circle", {
            cx: 0,
            cy: 0,
            r: 19,
            fill: "none",
            stroke: "#0f172a",
            "stroke-width": 2.5,
            "stroke-dasharray": "4 3",
          })
        );
      }

      // Pill body
      g.appendChild(
        svgEl("rect", {
          x: -20,
          y: -11,
          width: 40,
          height: 22,
          rx: 11,
          fill: statusColor,
          stroke: "#ffffff",
          "stroke-width": 2.4,
        })
      );

      const txt = svgEl("text", {
        x: 0,
        y: 3.5,
        "text-anchor": "middle",
        fill: "#ffffff",
        "font-size": "9.5",
        "font-weight": "800",
        "font-family": "ui-monospace, monospace",
      });
      txt.textContent = bus.route_code || bus.fleet_number;
      g.appendChild(txt);

      g.addEventListener("mousemove", (e) => {
        showTip(
          e,
          `<strong>${escapeHtml(bus.fleet_number)}</strong> · Route ${escapeHtml(bus.route_code)}<br>
           Status: <strong>${escapeHtml(formatLabel(bus.status))}</strong><br>
           Next: ${escapeHtml(bus.next_stop_name)} (${bus.next_stop_eta_mins ?? "—"} min)<br>
           Speed: ${escapeHtml(bus.speed_kmh)} km/h · Load: ${escapeHtml(bus.occupancy)}`
        );
      });
      g.addEventListener("mouseleave", hideTip);
      g.addEventListener("click", () => {
        state.selectedMapStopId = null;
        state.selectedMapBusId = bus.bus_id;
        showBusInspector(bus);
        renderTransitMap();
      });

      busesLayer.appendChild(g);
    }
  }

  function showBusInspector(bus) {
    const panel = document.getElementById("mapInspector");
    const badge = document.getElementById("inspectorBadge");
    if (!panel || !badge) return;
    badge.className = badgeClass(bus.status);
    badge.textContent = formatLabel(bus.status);
    panel.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
        <div>
          <div style="font-size:1.05rem;font-weight:800;">${escapeHtml(bus.fleet_number)}</div>
          <div class="small muted">${escapeHtml(bus.plate_number)} · Driver: ${escapeHtml(bus.driver_name)}</div>
        </div>
        <span class="route-badge" style="background:${escapeHtml(bus.route_color)}">${escapeHtml(bus.route_code)}</span>
      </div>
      <div class="bus-detail-box" style="margin-top:8px;">
        <div class="small" style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span class="muted">Next Stop</span><strong>${escapeHtml(bus.next_stop_name)}</strong>
        </div>
        <div class="small" style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span class="muted">Live ETA</span><strong class="mono">${bus.next_stop_eta_mins != null ? `${bus.next_stop_eta_mins} min` : "—"}</strong>
        </div>
        <div class="small" style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span class="muted">Direction</span><strong>${escapeHtml(bus.direction)}</strong>
        </div>
        <div class="small" style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span class="muted">Speed / Delay</span><strong class="mono">${escapeHtml(bus.speed_kmh)} km/h · +${escapeHtml(bus.delay_mins)}m</strong>
        </div>
        <div class="small" style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span class="muted">Occupancy</span><span class="${badgeClass(bus.occupancy)}">${escapeHtml(bus.occupancy)}</span>
        </div>
        <div class="small" style="display:flex;justify-content:space-between;">
          <span class="muted">GPS Coords</span><span class="mono">${escapeHtml(bus.lat)}, ${escapeHtml(bus.lng)}</span>
        </div>
      </div>
      <div style="display:flex;gap:8px;margin-top:10px;">
        <a href="/fleet" class="btn btn-outline btn-sm" style="flex:1;">Open in Fleet</a>
        <a href="/routes" class="btn btn-soft btn-sm" style="flex:1;">Route Timetable</a>
      </div>
    `;
  }

  function showStopInspector(stopId, cachedStop = null) {
    const panel = document.getElementById("mapInspector");
    const badge = document.getElementById("inspectorBadge");
    if (!panel || !badge) return;

    let stop = cachedStop;
    if (!stop) {
      const lines = [];
      let meta = null;
      for (const r of state.routes) {
        for (const s of r.stops_with_eta || r.stops || []) {
          if ((s.stop_id || s.name) === stopId) {
            meta = s;
            lines.push({
              route_id: r.route_id,
              code: r.code,
              name: r.name,
              color: r.color,
              eta_mins: s.eta_mins,
              approaching_bus: s.approaching_bus,
              eta_status: s.eta_status,
            });
          }
        }
      }
      if (!meta) return;
      stop = { name: meta.name, landmark: meta.landmark || "", lines };
    }

    badge.className = "badge badge-info";
    badge.textContent = stop.lines.length >= 2 ? "Transfer Hub" : "Bus Stop";

    const rows = stop.lines
      .map(
        (l) => `
        <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 0;border-bottom:1px dashed var(--border);">
          <div style="display:flex;align-items:center;gap:8px;">
            <span class="route-badge" style="background:${escapeHtml(l.color)}">${escapeHtml(l.code)}</span>
            <div>
              <div style="font-size:0.83rem;font-weight:700;">${escapeHtml(l.name)}</div>
              <div class="small muted">${l.approaching_bus ? `Bus ${escapeHtml(l.approaching_bus)}` : "Scheduled headway"}</div>
            </div>
          </div>
          <div style="text-align:right;">
            <div class="mono" style="font-weight:800;font-size:0.9rem;">${l.eta_mins != null ? `${l.eta_mins} min` : "—"}</div>
            <span class="${badgeClass(l.eta_status)}">${escapeHtml(formatLabel(l.eta_status || "SCHEDULED"))}</span>
          </div>
        </div>`
      )
      .join("");

    panel.innerHTML = `
      <div style="font-size:1.05rem;font-weight:800;">${escapeHtml(stop.name)}</div>
      <div class="small muted" style="margin-bottom:10px;">${escapeHtml(stop.landmark || "Metro City Transit Stop")}</div>
      ${rows}
      <div style="margin-top:10px;">
        <a href="/subscriptions" class="btn btn-primary btn-sm" style="width:100%;">Subscribe to Alerts</a>
      </div>
    `;
  }

  function renderOverviewAlerts(alerts) {
    const el = document.getElementById("overviewAlertsList");
    if (!el) return;
    if (!alerts.length) {
      el.innerHTML = `<div class="empty-state">All Metro City bus lines are operating normally.</div>`;
      return;
    }
    el.innerHTML = alerts
      .slice(0, 4)
      .map(
        (a) => `
        <div class="alert-item ${escapeHtml(a.severity)}">
          <div class="alert-head">
            <span class="${badgeClass(a.severity)}">${escapeHtml(a.severity)}</span>
            <span class="small muted mono">${escapeHtml(formatTime(a.created_at))}</span>
          </div>
          <div class="alert-title">${escapeHtml(a.title)}</div>
          <div class="alert-msg" style="margin-bottom:0;">${escapeHtml(a.message)}</div>
        </div>`
      )
      .join("");
  }

  function renderOverviewNotifications(notifs) {
    const el = document.getElementById("overviewNotifList");
    if (!el) return;
    if (!notifs.length) {
      el.innerHTML = `<div class="empty-state">No SNS notifications dispatched yet.</div>`;
      return;
    }
    el.innerHTML = notifs
      .slice(0, 4)
      .map(
        (n) => `
        <div style="border:1px solid var(--border);border-radius:9px;padding:9px 11px;font-size:0.8rem;">
          <div style="display:flex;justify-content:space-between;gap:6px;margin-bottom:3px;">
            <span class="${badgeClass(n.status)}">${escapeHtml(formatLabel(n.status))}</span>
            <span class="small muted mono">${escapeHtml(n.channel)}</span>
          </div>
          <div style="font-weight:700;">${escapeHtml(n.subject)}</div>
          <div class="small muted mono">${escapeHtml(n.recipient)} · ${escapeHtml(n.sns_message_id || "—")}</div>
        </div>`
      )
      .join("");
  }

  function initOverviewPage() {
    loadOverview();
    document.getElementById("btnRefreshOverview")?.addEventListener("click", loadOverview);
    document.getElementById("btnSimulateTick")?.addEventListener("click", async () => {
      await runSimulationTick(loadOverview);
      toast("Advanced all active buses along their routes.", "success");
    });
    const autoBtn = document.getElementById("btnAutoLive");
    if (autoBtn) {
      autoBtn.addEventListener("click", () => toggleAutoLive(autoBtn, loadOverview));
    }
  }

  /* ------------------------------------------------------------------ */
  /* PAGE: ROUTES & LIVE STOP TIMETABLES                                */
  /* ------------------------------------------------------------------ */
  async function loadRoutesPage() {
    const q = document.getElementById("routeSearch")?.value.trim() || "";
    const status = document.getElementById("routeStatusFilter")?.value || "";
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (status) params.set("status", status);

    const grid = document.getElementById("routesGrid");
    try {
      const { data } = await api(`/api/routes?${params.toString()}`);
      if (!data.length) {
        grid.innerHTML = `<div class="card" style="grid-column:1/-1;"><div class="card-body empty-state">No matching bus routes found.</div></div>`;
        return;
      }
      grid.innerHTML = data
        .map((r) => {
          const stops = r.stops_with_eta || r.stops || [];
          const stopItems = stops
            .map(
              (s) => `
              <li>
                <div>
                  <strong>${escapeHtml(s.name)}</strong>
                  ${s.landmark ? `<div class="small muted">${escapeHtml(s.landmark)}</div>` : ""}
                </div>
                <div style="text-align:right;white-space:nowrap;">
                  <span class="mono" style="font-weight:800;">${s.eta_mins != null ? `${s.eta_mins} min` : "—"}</span>
                  <div><span class="${badgeClass(s.eta_status || "SCHEDULED")}" style="font-size:0.65rem;">${escapeHtml(formatLabel(s.eta_status || "SCHEDULED"))}</span></div>
                </div>
              </li>`
            )
            .join("");

          return `
          <article class="route-card" style="--line-color:${escapeHtml(r.color)}">
            <div class="route-card-stripe" style="background:${escapeHtml(r.color)}"></div>
            <div class="route-card-body">
              <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;">
                <div style="display:flex;align-items:center;gap:10px;">
                  <span class="route-badge" style="background:${escapeHtml(r.color)};font-size:0.95rem;padding:5px 11px;">${escapeHtml(r.code)}</span>
                  <div>
                    <div style="font-weight:800;font-size:1rem;">${escapeHtml(r.name)}</div>
                    <div class="small muted">${escapeHtml(r.origin)} ↔ ${escapeHtml(r.destination)}</div>
                  </div>
                </div>
                <span class="${badgeClass(r.status)}">${escapeHtml(r.status)}</span>
              </div>

              <div style="display:flex;flex-wrap:wrap;gap:8px 14px;margin-top:12px;font-size:0.78rem;color:var(--text-muted);background:var(--surface-subtle);padding:8px 11px;border-radius:9px;">
                <span>Every <strong class="mono">${escapeHtml(r.frequency_mins)}m</strong></span>
                <span>Fare <strong class="mono">$${Number(r.fare || 0).toFixed(2)}</strong></span>
                <span><strong class="mono">${escapeHtml(r.active_bus_count)}/${escapeHtml(r.bus_count)}</strong> buses live</span>
                <span>${escapeHtml(r.operating_hours)}</span>
                ${r.active_alert_count > 0 ? `<span class="badge badge-delay">${r.active_alert_count} alert(s)</span>` : ""}
              </div>

              <ul class="stop-timeline">${stopItems}</ul>

              <div style="display:flex;gap:8px;margin-top:14px;">
                <a href="/subscriptions" class="btn btn-soft btn-sm" style="flex:1;">Subscribe to Line ${escapeHtml(r.code)}</a>
                <a href="/alerts" class="btn btn-outline btn-sm">Alerts</a>
              </div>
            </div>
          </article>`;
        })
        .join("");
    } catch (err) {
      grid.innerHTML = `<div class="card"><div class="card-body empty-state">${escapeHtml(err.message)}</div></div>`;
    }
  }

  function initRoutesPage() {
    loadRoutesPage();
    let timer;
    document.getElementById("routeSearch")?.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(loadRoutesPage, 220);
    });
    document.getElementById("routeStatusFilter")?.addEventListener("change", loadRoutesPage);
    document.getElementById("btnRefreshRoutes")?.addEventListener("click", loadRoutesPage);
  }

  /* ------------------------------------------------------------------ */
  /* PAGE: FLEET TRACKER                                                */
  /* ------------------------------------------------------------------ */
  async function loadFleetPage() {
    try {
      const [routesRes, busesRes] = await Promise.all([
        api("/api/routes"),
        api(
          `/api/buses?route_id=${encodeURIComponent(document.getElementById("fleetRouteFilter")?.value || "")}&status=${encodeURIComponent(document.getElementById("fleetStatusFilter")?.value || "")}`
        ),
      ]);
      state.routes = routesRes.data;
      state.buses = busesRes.data;
      populateRouteSelect(document.getElementById("fleetRouteFilter"), state.routes, true, "All Routes");

      document.getElementById("fleetCountBadge").textContent = `${state.buses.length} vehicles`;
      const tbody = document.getElementById("fleetTableBody");
      if (!state.buses.length) {
        tbody.innerHTML = `<tr><td colspan="9" class="empty-state">No buses match the selected filters.</td></tr>`;
        return;
      }

      tbody.innerHTML = state.buses
        .map((b) => {
          const fuel = Number(b.fuel_or_battery_pct ?? 80);
          const fuelColor = fuel < 25 ? "#dc2626" : fuel < 50 ? "#d97706" : "#059669";
          return `
          <tr>
            <td>
              <strong class="mono">${escapeHtml(b.fleet_number)}</strong>
              <div class="small muted mono">${escapeHtml(b.plate_number)}</div>
            </td>
            <td>
              <span class="route-badge" style="background:${escapeHtml(b.route_color)}">${escapeHtml(b.route_code)}</span>
              <div class="small muted">${escapeHtml(b.route_name)}</div>
            </td>
            <td>${escapeHtml(b.driver_name)}</td>
            <td><span class="${badgeClass(b.status)}">${escapeHtml(formatLabel(b.status))}</span></td>
            <td>
              <div style="font-size:0.82rem;font-weight:600;">${escapeHtml(b.current_stop_name)} → ${escapeHtml(b.next_stop_name)}</div>
              <div class="small muted mono">${escapeHtml(b.direction)} · ETA ${b.next_stop_eta_mins ?? "—"}m</div>
            </td>
            <td class="mono">${escapeHtml(b.speed_kmh)} km/h<div class="small muted">+${escapeHtml(b.delay_mins)}m delay</div></td>
            <td><span class="${badgeClass(b.occupancy)}">${escapeHtml(b.occupancy)}</span></td>
            <td>
              <span class="meter"><span style="width:${fuel}%;background:${fuelColor};"></span></span>
              <span class="small mono" style="margin-left:4px;">${fuel}%</span>
            </td>
            <td>
              <button type="button" class="btn btn-outline btn-sm" data-edit-bus="${escapeHtml(b.bus_id)}">Update</button>
            </td>
          </tr>`;
        })
        .join("");

      tbody.querySelectorAll("[data-edit-bus]").forEach((btn) => {
        btn.addEventListener("click", () => openBusUpdateModal(btn.dataset.editBus));
      });
    } catch (err) {
      toast(`Failed to load fleet: ${err.message}`, "error");
    }
  }

  function openBusUpdateModal(busId) {
    const bus = state.buses.find((b) => b.bus_id === busId);
    if (!bus) return;
    openModal(
      `Update Telemetry — ${bus.fleet_number}`,
      `<form id="modalBusEditForm" class="form-grid">
        <div class="form-group">
          <label for="mbStatus">Bus Status</label>
          <select id="mbStatus">
            ${["ON_TIME", "DELAYED", "BREAKDOWN", "MAINTENANCE", "OFFLINE"]
              .map((s) => `<option value="${s}" ${bus.status === s ? "selected" : ""}>${formatLabel(s)}</option>`)
              .join("")}
          </select>
        </div>
        <div class="form-group">
          <label for="mbOccupancy">Occupancy</label>
          <select id="mbOccupancy">
            ${["LOW", "MODERATE", "HIGH", "FULL"]
              .map((o) => `<option value="${o}" ${bus.occupancy === o ? "selected" : ""}>${o}</option>`)
              .join("")}
          </select>
        </div>
        <div class="form-group">
          <label for="mbDelay">Delay (mins)</label>
          <input type="number" id="mbDelay" min="0" max="180" value="${escapeHtml(bus.delay_mins)}">
        </div>
        <div class="form-group">
          <label for="mbSpeed">Speed (km/h)</label>
          <input type="number" id="mbSpeed" min="0" max="110" value="${escapeHtml(bus.speed_kmh)}">
        </div>
        <div class="form-group full">
          <label for="mbDirection">Direction</label>
          <select id="mbDirection">
            <option value="OUTBOUND" ${bus.direction === "OUTBOUND" ? "selected" : ""}>OUTBOUND</option>
            <option value="INBOUND" ${bus.direction === "INBOUND" ? "selected" : ""}>INBOUND</option>
          </select>
        </div>
        <div class="form-group full" style="background:var(--warning-soft);padding:10px 12px;border-radius:9px;font-size:0.78rem;color:#92400e;">
          Tip: Setting status to <strong>BREAKDOWN</strong> or <strong>DELAYED</strong> (&ge;10 min) automatically creates a Service Alert and triggers an SNS notification.
        </div>
        <div class="form-group full" style="flex-direction:row;justify-content:flex-end;gap:8px;">
          <button type="button" class="btn btn-outline" id="mbCancel">Cancel</button>
          <button type="submit" class="btn btn-primary">Save Update</button>
        </div>
      </form>`
    );

    document.getElementById("mbCancel")?.addEventListener("click", closeModal);
    document.getElementById("modalBusEditForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api(`/api/buses/${encodeURIComponent(busId)}`, {
          method: "PUT",
          body: JSON.stringify({
            status: document.getElementById("mbStatus").value,
            occupancy: document.getElementById("mbOccupancy").value,
            delay_mins: Number(document.getElementById("mbDelay").value),
            speed_kmh: Number(document.getElementById("mbSpeed").value),
            direction: document.getElementById("mbDirection").value,
          }),
        });
        closeModal();
        if (res.auto_alert) {
          toast(`Bus updated & auto-alert broadcast (${res.notifications_sent} SNS target(s))!`, "warning");
        } else {
          toast(res.message || "Bus telemetry updated.", "success");
        }
        await loadFleetPage();
        await refreshNavAlertBadge();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  function initFleetPage() {
    loadFleetPage();
    document.getElementById("fleetRouteFilter")?.addEventListener("change", loadFleetPage);
    document.getElementById("fleetStatusFilter")?.addEventListener("change", loadFleetPage);
    document.getElementById("btnFleetRefresh")?.addEventListener("click", loadFleetPage);
    document.getElementById("btnFleetSimStep")?.addEventListener("click", async () => {
      await runSimulationTick(loadFleetPage);
      toast("Fleet telemetry advanced.", "success");
    });
    const autoBtn = document.getElementById("btnFleetAutoLive");
    if (autoBtn) {
      autoBtn.addEventListener("click", () => toggleAutoLive(autoBtn, loadFleetPage));
    }
  }

  /* ------------------------------------------------------------------ */
  /* PAGE: SERVICE ALERTS & INCIDENT REPORTING                          */
  /* ------------------------------------------------------------------ */
  async function loadAlertsPage() {
    const status = document.getElementById("alertStatusFilter")?.value || "";
    const sev = document.getElementById("alertSeverityFilter")?.value || "";
    const routeId = document.getElementById("alertRouteFilter")?.value || "";
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    if (sev) params.set("severity", sev);
    if (routeId && routeId !== "ALL") params.set("route_id", routeId);

    try {
      const [routesRes, alertsRes] = await Promise.all([
        api("/api/routes"),
        api(`/api/alerts?${params.toString()}`),
      ]);
      state.routes = routesRes.data;
      populateRouteSelect(document.getElementById("alertRouteFilter"), state.routes, true, "All Routes");
      populateRouteSelect(document.getElementById("incRoute"), state.routes, false);

      const alerts = alertsRes.data;
      document.getElementById("alertsCountBadge").textContent = `${alerts.length} alerts`;
      const feed = document.getElementById("alertsFeed");
      if (!alerts.length) {
        feed.innerHTML = `<div class="empty-state">No service alerts match your current filters.</div>`;
        return;
      }

      feed.innerHTML = alerts
        .map(
          (a) => `
          <div class="alert-item ${escapeHtml(a.status === "RESOLVED" ? "RESOLVED" : a.severity)}">
            <div class="alert-head">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span class="route-badge" style="background:${escapeHtml(a.route_color)}">${escapeHtml(a.route_code)}</span>
                <span class="${badgeClass(a.severity)}">${escapeHtml(a.severity)}</span>
                <span class="${badgeClass(a.status)}">${escapeHtml(a.status)}</span>
              </div>
              <span class="small muted mono">${escapeHtml(formatDateTime(a.created_at))}</span>
            </div>
            <div class="alert-title">${escapeHtml(a.title)}</div>
            <div class="alert-msg">${escapeHtml(a.message)}</div>
            <div class="alert-meta">
              <span><strong>By:</strong> ${escapeHtml(a.reported_by || "Dispatch")}</span>
              ${a.eta_impact_mins ? `<span><strong>ETA Impact:</strong> +${escapeHtml(a.eta_impact_mins)}m</span>` : ""}
              ${(a.affected_stops || []).length ? `<span><strong>Stops:</strong> ${escapeHtml(a.affected_stops.join(", "))}</span>` : ""}
            </div>
            <div style="display:flex;gap:8px;margin-top:10px;">
              ${a.status === "ACTIVE" ? `<button type="button" class="btn btn-success btn-sm" data-resolve-alert="${escapeHtml(a.alert_id)}">Resolve &amp; Notify</button>` : ""}
              <button type="button" class="btn btn-outline btn-sm" data-delete-alert="${escapeHtml(a.alert_id)}">Delete</button>
            </div>
          </div>`
        )
        .join("");

      feed.querySelectorAll("[data-resolve-alert]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await api(`/api/alerts/${encodeURIComponent(btn.dataset.resolveAlert)}/resolve`, { method: "POST" });
            toast(res.message || "Alert resolved.", "success");
            await loadAlertsPage();
            await refreshNavAlertBadge();
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });

      feed.querySelectorAll("[data-delete-alert]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api(`/api/alerts/${encodeURIComponent(btn.dataset.deleteAlert)}`, { method: "DELETE" });
            toast("Alert deleted.", "info");
            await loadAlertsPage();
            await refreshNavAlertBadge();
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });
    } catch (err) {
      toast(`Failed to load alerts: ${err.message}`, "error");
    }
  }

  function initAlertsPage() {
    loadAlertsPage();
    ["alertStatusFilter", "alertSeverityFilter", "alertRouteFilter"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", loadAlertsPage);
    });
    document.getElementById("btnRefreshAlerts")?.addEventListener("click", loadAlertsPage);

    document.getElementById("incidentReportForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/incidents/report", {
          method: "POST",
          body: JSON.stringify({
            route_id: document.getElementById("incRoute").value,
            category: document.getElementById("incCategory").value,
            stop_name: document.getElementById("incStop").value.trim(),
            reporter_name: document.getElementById("incReporter").value.trim(),
            description: document.getElementById("incDesc").value.trim(),
          }),
        });
        toast(`${res.message} (${res.notifications_sent} notification(s))`, "success");
        e.target.reset();
        await loadAlertsPage();
        await refreshNavAlertBadge();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* PAGE: SUBSCRIPTIONS & SNS AUDIT LOG                                */
  /* ------------------------------------------------------------------ */
  async function loadSubscriptionsPage() {
    try {
      const [routesRes, subsRes, notifRes] = await Promise.all([
        api("/api/routes"),
        api("/api/subscriptions"),
        api("/api/notifications?limit=100"),
      ]);
      state.routes = routesRes.data;
      populateRouteSelect(document.getElementById("subRoute"), state.routes, true, "All City Routes");

      const subs = subsRes.data;
      document.getElementById("subsCountBadge").textContent = `${subs.length} subscribers`;
      const sBody = document.getElementById("subscriptionsTableBody");
      if (!subs.length) {
        sBody.innerHTML = `<tr><td colspan="6" class="empty-state">No subscribers yet. Create one using the form.</td></tr>`;
      } else {
        sBody.innerHTML = subs
          .map(
            (s) => `
            <tr>
              <td><strong>${escapeHtml(s.subscriber_name)}</strong></td>
              <td><span class="route-badge" style="background:${escapeHtml(s.route_color)}">${escapeHtml(s.route_code)}</span></td>
              <td>
                <div class="small" style="font-weight:700;">${escapeHtml(s.channel)}</div>
                <div class="small muted mono">${escapeHtml(s.contact)}</div>
              </td>
              <td><span class="${badgeClass(s.min_severity)}">${escapeHtml(s.min_severity)}+</span></td>
              <td><span class="${badgeClass(s.active ? "ACTIVE" : "PAUSED")}">${s.active ? "ACTIVE" : "PAUSED"}</span></td>
              <td>
                <div style="display:flex;gap:6px;">
                  <button type="button" class="btn btn-outline btn-sm" data-toggle-sub="${escapeHtml(s.subscription_id)}" data-next-active="${s.active ? "false" : "true"}">${s.active ? "Pause" : "Resume"}</button>
                  <button type="button" class="btn btn-danger btn-sm" data-delete-sub="${escapeHtml(s.subscription_id)}">Remove</button>
                </div>
              </td>
            </tr>`
          )
          .join("");

        sBody.querySelectorAll("[data-toggle-sub]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            try {
              await api(`/api/subscriptions/${encodeURIComponent(btn.dataset.toggleSub)}`, {
                method: "PUT",
                body: JSON.stringify({ active: btn.dataset.nextActive === "true" }),
              });
              toast("Subscription updated.", "success");
              loadSubscriptionsPage();
            } catch (err) {
              toast(err.message, "error");
            }
          });
        });

        sBody.querySelectorAll("[data-delete-sub]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            try {
              await api(`/api/subscriptions/${encodeURIComponent(btn.dataset.deleteSub)}`, { method: "DELETE" });
              toast("Subscription removed.", "info");
              loadSubscriptionsPage();
            } catch (err) {
              toast(err.message, "error");
            }
          });
        });
      }

      const notifs = notifRes.data;
      const nBody = document.getElementById("notificationsTableBody");
      if (!notifs.length) {
        nBody.innerHTML = `<tr><td colspan="8" class="empty-state">No SNS notification events logged yet.</td></tr>`;
      } else {
        nBody.innerHTML = notifs
          .map(
            (n) => `
            <tr>
              <td class="mono small">${escapeHtml(formatDateTime(n.sent_at))}</td>
              <td><span class="small" style="font-weight:700;">${escapeHtml(formatLabel(n.event_type))}</span></td>
              <td class="mono small">${escapeHtml(n.route_id)}</td>
              <td class="mono small">${escapeHtml(n.channel)}</td>
              <td class="mono small">${escapeHtml(n.recipient)}</td>
              <td style="max-width:260px;">${escapeHtml(n.subject)}</td>
              <td><span class="${badgeClass(n.status)}">${escapeHtml(formatLabel(n.status))}</span></td>
              <td class="mono small">${escapeHtml(n.sns_message_id || "—")}</td>
            </tr>`
          )
          .join("");
      }
    } catch (err) {
      toast(`Failed to load subscriptions: ${err.message}`, "error");
    }
  }

  function initSubscriptionsPage() {
    loadSubscriptionsPage();
    document.getElementById("btnRefreshNotifications")?.addEventListener("click", loadSubscriptionsPage);
    const ch = document.getElementById("subChannel");
    const lbl = document.getElementById("subContactLabel");
    const inp = document.getElementById("subContact");
    if (ch && lbl && inp) {
      ch.addEventListener("change", () => {
        if (ch.value === "SMS") {
          lbl.textContent = "Mobile Phone Number";
          inp.placeholder = "+1-555-0142";
        } else {
          lbl.textContent = "Email Address";
          inp.placeholder = "name@example.com";
        }
      });
    }

    document.getElementById("subscriptionForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/subscriptions", {
          method: "POST",
          body: JSON.stringify({
            subscriber_name: document.getElementById("subName").value.trim(),
            route_id: document.getElementById("subRoute").value,
            channel: document.getElementById("subChannel").value,
            min_severity: document.getElementById("subMinSev").value,
            contact: document.getElementById("subContact").value.trim(),
          }),
        });
        toast(res.message || "Subscription created.", "success");
        e.target.reset();
        await loadSubscriptionsPage();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* PAGE: ADMIN / DISPATCH CONSOLE                                     */
  /* ------------------------------------------------------------------ */
  async function loadAdminData() {
    try {
      const [routesRes, busesRes, sysRes] = await Promise.all([
        api("/api/routes"),
        api("/api/buses"),
        api("/api/system/status"),
      ]);
      state.routes = routesRes.data;
      state.buses = busesRes.data;

      populateRouteSelect(document.getElementById("bsRoute"), state.routes, false);
      populateRouteSelect(document.getElementById("alRoute"), state.routes, true, "All City Routes (Network-Wide)");

      // Routes table
      document.getElementById("adminRoutesCount").textContent = `${state.routes.length} routes`;
      const rtBody = document.getElementById("adminRoutesTableBody");
      rtBody.innerHTML = state.routes.length
        ? state.routes
            .map(
              (r) => `
              <tr>
                <td><span class="route-badge" style="background:${escapeHtml(r.color)}">${escapeHtml(r.code)}</span></td>
                <td><strong>${escapeHtml(r.name)}</strong><div class="small muted">${escapeHtml(r.origin)} ↔ ${escapeHtml(r.destination)}</div></td>
                <td class="mono">${(r.stops || []).length}</td>
                <td class="mono">${escapeHtml(r.frequency_mins)}m</td>
                <td><span class="${badgeClass(r.status)}">${escapeHtml(r.status)}</span></td>
                <td>
                  <div style="display:flex;gap:6px;">
                    <button type="button" class="btn btn-outline btn-sm" data-edit-route="${escapeHtml(r.route_id)}">Edit</button>
                    <button type="button" class="btn btn-danger btn-sm" data-delete-route="${escapeHtml(r.route_id)}">Delete</button>
                  </div>
                </td>
              </tr>`
            )
            .join("")
        : `<tr><td colspan="6" class="empty-state">No routes configured.</td></tr>`;

      rtBody.querySelectorAll("[data-edit-route]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const r = state.routes.find((x) => x.route_id === btn.dataset.editRoute);
          if (!r) return;
          document.getElementById("rtEditId").value = r.route_id;
          document.getElementById("rtCode").value = r.code;
          document.getElementById("rtColor").value = r.color || "#0284c7";
          document.getElementById("rtName").value = r.name;
          document.getElementById("rtFreq").value = r.frequency_mins;
          document.getElementById("rtFare").value = r.fare;
          document.getElementById("rtStatus").value = r.status;
          document.getElementById("rtHours").value = r.operating_hours || "";
          document.getElementById("rtStops").value = (r.stops || []).map((s) => s.name).join(", ");
          document.getElementById("routeFormTitle").textContent = `Edit Route ${r.code}`;
          document.getElementById("rtSubmitBtn").textContent = "Update Route";
          document.getElementById("rtCancelEditBtn").style.display = "inline-flex";
        });
      });

      rtBody.querySelectorAll("[data-delete-route]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api(`/api/routes/${encodeURIComponent(btn.dataset.deleteRoute)}`, { method: "DELETE" });
            toast("Route deleted.", "info");
            loadAdminData();
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });

      // Buses table
      document.getElementById("adminBusesCount").textContent = `${state.buses.length} buses`;
      const bsBody = document.getElementById("adminBusesTableBody");
      bsBody.innerHTML = state.buses.length
        ? state.buses
            .map(
              (b) => `
              <tr>
                <td><strong class="mono">${escapeHtml(b.fleet_number)}</strong><div class="small muted mono">${escapeHtml(b.plate_number)}</div></td>
                <td><span class="route-badge" style="background:${escapeHtml(b.route_color)}">${escapeHtml(b.route_code)}</span></td>
                <td>${escapeHtml(b.driver_name)}</td>
                <td><span class="${badgeClass(b.status)}">${escapeHtml(formatLabel(b.status))}</span></td>
                <td>
                  <button type="button" class="btn btn-danger btn-sm" data-delete-bus="${escapeHtml(b.bus_id)}">Remove</button>
                </td>
              </tr>`
            )
            .join("")
        : `<tr><td colspan="5" class="empty-state">No buses deployed.</td></tr>`;

      bsBody.querySelectorAll("[data-delete-bus]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api(`/api/buses/${encodeURIComponent(btn.dataset.deleteBus)}`, { method: "DELETE" });
            toast("Bus removed from fleet.", "info");
            loadAdminData();
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });

      // AWS Diagnostics
      renderSystemStatus(sysRes.data);
    } catch (err) {
      toast(`Failed to load console data: ${err.message}`, "error");
    }
  }

  function renderSystemStatus(info) {
    const grid = document.getElementById("awsStatusGrid");
    const resetBtn = document.getElementById("btnResetDemoData");
    if (resetBtn) {
      resetBtn.style.display = info.mode === "demo" ? "inline-flex" : "none";
    }
    if (!grid) return;

    const counts = info.counts || {};
    const cards = [
      ["Runtime Mode", info.mode_label],
      ["Mode Reason", info.mode_reason],
      ["AWS Region", info.aws_region],
      ["Boto3 SDK", info.boto3_available ? "Installed & Ready" : "Missing"],
      ["DynamoDB Tables Ready", info.aws_tables_ready ? "Connected" : "Demo JSON Active"],
      ["SNS Topic ARN", info.sns_topic_arn || "Simulated Locally (set SNS_TOPIC_ARN on EC2)"],
      ["Routes Table", info.tables?.routes],
      ["Buses Table", info.tables?.buses],
      ["Alerts Table", info.tables?.alerts],
      ["Subscriptions Table", info.tables?.subscriptions],
      ["Notifications Table", info.tables?.notifications],
      [
        "Record Counts",
        `Routes: ${counts.routes ?? 0} · Buses: ${counts.buses ?? 0} · Active Alerts: ${counts.alerts_active ?? 0} · Subs: ${counts.subscriptions ?? 0}`,
      ],
    ];
    if (info.last_error) {
      cards.push(["Last AWS Check Note", info.last_error]);
    }
    grid.innerHTML = cards
      .map(
        ([k, v]) => `
        <div class="kv-box">
          <div class="kv-key">${escapeHtml(k)}</div>
          <div class="kv-val mono" style="font-size:0.82rem;font-weight:650;">${escapeHtml(v)}</div>
        </div>`
      )
      .join("");
  }

  function resetRouteForm() {
    document.getElementById("adminRouteForm")?.reset();
    document.getElementById("rtEditId").value = "";
    document.getElementById("rtColor").value = "#0284c7";
    document.getElementById("routeFormTitle").textContent = "Create New Bus Route";
    document.getElementById("rtSubmitBtn").textContent = "Create Route";
    document.getElementById("rtCancelEditBtn").style.display = "none";
  }

  function initAdminPage() {
    // Tabs
    document.querySelectorAll("#adminTabs .tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#adminTabs .tab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(btn.dataset.tab)?.classList.add("active");
      });
    });

    loadAdminData();

    document.getElementById("rtCancelEditBtn")?.addEventListener("click", resetRouteForm);

    document.getElementById("adminRouteForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const editId = document.getElementById("rtEditId").value;
      const payload = {
        code: document.getElementById("rtCode").value.trim(),
        color: document.getElementById("rtColor").value,
        name: document.getElementById("rtName").value.trim(),
        frequency_mins: Number(document.getElementById("rtFreq").value),
        fare: Number(document.getElementById("rtFare").value),
        status: document.getElementById("rtStatus").value,
        operating_hours: document.getElementById("rtHours").value.trim(),
        stops: document.getElementById("rtStops").value.trim(),
      };
      try {
        const res = await api(editId ? `/api/routes/${encodeURIComponent(editId)}` : "/api/routes", {
          method: editId ? "PUT" : "POST",
          body: JSON.stringify(payload),
        });
        toast(res.message || "Route saved.", "success");
        resetRouteForm();
        loadAdminData();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    document.getElementById("adminBusForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/buses", {
          method: "POST",
          body: JSON.stringify({
            fleet_number: document.getElementById("bsFleet").value.trim(),
            plate_number: document.getElementById("bsPlate").value.trim(),
            route_id: document.getElementById("bsRoute").value,
            driver_name: document.getElementById("bsDriver").value.trim(),
            status: document.getElementById("bsStatus").value,
            occupancy: document.getElementById("bsOccupancy").value,
            capacity: Number(document.getElementById("bsCapacity").value),
            fuel_or_battery_pct: Number(document.getElementById("bsFuel").value),
          }),
        });
        toast(res.message || "Bus deployed.", "success");
        e.target.reset();
        loadAdminData();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    document.getElementById("adminAlertForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/alerts", {
          method: "POST",
          body: JSON.stringify({
            route_id: document.getElementById("alRoute").value,
            severity: document.getElementById("alSeverity").value,
            title: document.getElementById("alTitle").value.trim(),
            message: document.getElementById("alMessage").value.trim(),
            eta_impact_mins: Number(document.getElementById("alEtaImpact").value || 0),
            affected_stops: document.getElementById("alStops").value.trim(),
          }),
        });
        toast(res.message || "Alert broadcast successfully.", "success");
        e.target.reset();
        refreshNavAlertBadge();
        loadAdminData();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    document.getElementById("btnRefreshSystemStatus")?.addEventListener("click", loadAdminData);
    document.getElementById("btnResetDemoData")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/demo/reset", { method: "POST" });
        toast(res.message || "Demo data reset.", "success");
        loadAdminData();
        refreshNavAlertBadge();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Bootstrap                                                          */
  /* ------------------------------------------------------------------ */
  document.addEventListener("DOMContentLoaded", () => {
    initShell();
    switch (PAGE) {
      case "overview":
        initOverviewPage();
        break;
      case "routes":
        initRoutesPage();
        break;
      case "fleet":
        initFleetPage();
        break;
      case "alerts":
        initAlertsPage();
        break;
      case "subscriptions":
        initSubscriptionsPage();
        break;
      case "admin":
        initAdminPage();
        break;
      default:
        initOverviewPage();
    }
  });
})();
