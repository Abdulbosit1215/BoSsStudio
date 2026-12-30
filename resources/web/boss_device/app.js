/* BoSs Studio Device Plus — Production Frontend Client (All 8 Sections)
   Zero sample printers, zero fake telemetry, XSS-safe DOM escaping. */

const STATE = {
  printers: [],
  selectedId: null,
  accessFilter: "local",
  activeSection: "overview",
  settings: {},
  runtime: null,
  toolpath: null,
  tpManualLayer: null, // null = live sync
  tpPlaying: false,
  tpPlayTimer: null,
  tpOrbit: { yaw: 0.65, pitch: 0.72, zoom: 1.0, panX: 0, panY: 0 },
  dragQueueId: null,
  alerts: [],
  selectedProfile: "Standard",
};

const SECTION_TITLES = {
  overview: "Overview",
  toolpath: "Live toolpath",
  monitoring: "AI monitoring",
  queue: "Printers & queue",
  analytics: "History & costs",
  maintenance: "Maintenance",
  automation: "Automation",
  macros: "Macros & console",
};

const PROFILE_FACTORS = {
  Silent: { speed: 70, flow: 98, accelMult: 0.65 },
  Standard: { speed: 100, flow: 100, accelMult: 1.0 },
  Sport: { speed: 125, flow: 102, accelMult: 1.25 },
};

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtDur(sec) {
  if (sec == null || isNaN(sec) || sec <= 0) return "—";
  const s = Math.round(sec);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s % 60}s`;
  return `${s}s`;
}

function fmtBytes(b) {
  if (!b && b !== 0) return "—";
  if (b < 1024) return `${b} B`;
  if (b < 1048576) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / 1048576).toFixed(2)} MB`;
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), 3200);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const txt = await res.text();
  let data = {};
  try {
    data = txt ? JSON.parse(txt) : {};
  } catch {
    data = { raw: txt };
  }
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function openModal(title, html) {
  document.getElementById("modalTitle").textContent = title;
  document.getElementById("modalBody").innerHTML = html;
  document.getElementById("modalBackdrop").classList.add("open");
}

function closeModal() {
  document.getElementById("modalBackdrop").classList.remove("open");
}

function toggleSidebar() {
  document.getElementById("appShell").classList.toggle("sidebar-collapsed");
}

async function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "dark";
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  document.getElementById("themeToggleBtn").textContent = next === "dark" ? "Light mode" : "Dark mode";
  try {
    await api("/api/settings", { method: "POST", body: JSON.stringify({ theme: next }) });
  } catch {}
  drawTempChart();
  renderToolpathCanvas();
}

function setAccessFilter(mode) {
  STATE.accessFilter = mode;
  document.getElementById("modeLocal").classList.toggle("active", mode === "local");
  document.getElementById("modeLink").classList.toggle("active", mode === "link");
  document.getElementById("modeLocal").setAttribute("aria-selected", mode === "local" ? "true" : "false");
  document.getElementById("modeLink").setAttribute("aria-selected", mode === "link" ? "true" : "false");
  renderPrinterList();
}

function switchSection(sec) {
  STATE.activeSection = sec;
  document.getElementById("headerSectionTitle").textContent = SECTION_TITLES[sec] || sec;
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.classList.toggle("active", b.dataset.section === sec);
  });
  document.querySelectorAll(".section-view").forEach((v) => {
    v.classList.toggle("active", v.id === `sec-${sec}`);
  });
  if (sec === "toolpath") {
    loadLiveToolpath();
    refreshCamera("tp");
  } else if (sec === "monitoring") {
    loadAiEvents();
    loadTimelapses();
    refreshCamera("ai");
  } else if (sec === "queue") {
    loadQueue();
    loadPrinterFiles();
  } else if (sec === "analytics") {
    loadAnalytics();
  } else if (sec === "maintenance") {
    loadMaintenance();
  } else if (sec === "automation") {
    loadAutomation();
  } else if (sec === "macros") {
    loadMacros();
    loadConsole();
  }
}

function selectedPrinter() {
  return STATE.printers.find((p) => p.id === STATE.selectedId) || null;
}

function openLegacyFluidd() {
  const p = selectedPrinter();
  const payload = JSON.stringify({ type: "open_legacy_fluidd", printer_id: p ? p.id : "" });
  // Notify C++ wxWebView host if embedded to switch back to legacy Device/Fluidd view
  if (window.wx && typeof window.wx.postMessage === "function") {
    window.wx.postMessage(payload);
    return;
  }
  if (window.chrome && window.chrome.webview) {
    window.chrome.webview.postMessage(payload);
    return;
  }
  if (!p) {
    showToast("Select a printer first to open its Fluidd web interface.");
    return;
  }
  const host = p.host.startsWith("http") ? p.host : `http://${p.host}`;
  window.open(host, "_blank", "noopener,noreferrer");
}

// ==================== PRINTERS & POLLING ====================

async function loadPrintersAndState() {
  try {
    const data = await api("/api/printers");
    STATE.printers = data.printers || [];
    if (!STATE.selectedId || !STATE.printers.some((p) => p.id === STATE.selectedId)) {
      STATE.selectedId = STATE.printers.length ? STATE.printers[0].id : null;
    }
    const p = selectedPrinter();
    STATE.runtime = p ? p.runtime : null;
    renderPrinterList();
    renderHeader();
    renderOverview();
    if (STATE.activeSection === "queue") renderPrintersTable();
    if (STATE.activeSection === "toolpath" && STATE.toolpath && STATE.tpManualLayer === null) {
      syncToolpathToLive();
    }
  } catch (err) {
    document.getElementById("connFootStatus").textContent = `Backend offline: ${err.message}`;
  }
}

function selectPrinter(id) {
  if (STATE.selectedId === id) return;
  STATE.selectedId = id;
  STATE.toolpath = null;
  STATE.tpManualLayer = null;
  const p = selectedPrinter();
  STATE.runtime = p ? p.runtime : null;
  renderPrinterList();
  renderHeader();
  renderOverview();
  refreshCamera("ov");
  // Reload active section data cleanly for the newly selected printer (never carry across printers!)
  switchSection(STATE.activeSection);
}

function renderPrinterList() {
  const list = document.getElementById("printerList");
  const filtered = STATE.printers.filter((p) =>
    STATE.accessFilter === "local" ? p.access_mode === "local" : p.access_mode !== "local"
  );
  const shown = filtered.length ? filtered : STATE.printers;
  if (!shown.length) {
    list.innerHTML = `<div class="muted" style="font-size:12px;padding:6px 4px">No printers added.<br/><button class="btn sm primary" style="margin-top:6px" onclick="openPrinterModal()">+ Add printer</button></div>`;
    return;
  }
  list.innerHTML = shown
    .map((p) => {
      const rt = p.runtime || {};
      const dotCls = !rt.connected ? "muted" : rt.print_state === "printing" ? "ok" : rt.print_state === "error" ? "danger" : "ok";
      const stTxt = !rt.connected
        ? "Offline"
        : rt.print_state === "printing"
        ? `Printing · ${Math.round((rt.progress || 0) * 100)}%`
        : rt.print_state || "Ready";
      return `
        <button class="printer-card ${p.id === STATE.selectedId ? "active" : ""}" onclick="selectPrinter('${esc(p.id)}')">
          <span class="printer-card-name">${esc(p.name)}</span>
          <span class="printer-card-meta">${esc(p.host)}:${esc(p.port)}</span>
          <span class="printer-card-status"><span class="dot ${dotCls}"></span><span>${esc(stTxt)}</span></span>
        </button>`;
    })
    .join("");
}

function renderHeader() {
  const p = selectedPrinter();
  const rt = STATE.runtime;
  document.getElementById("headerPrinterName").textContent = p ? `${p.name} (${p.host}:${p.port})` : "No printer selected";
  document.getElementById("hdrFluiddBtn").disabled = !p;
  document.getElementById("btnEstop").disabled = !p;

  const pill = document.getElementById("headerConnPill");
  const foot = document.getElementById("connFootStatus");
  if (!p) {
    pill.textContent = "No printer";
    pill.className = "pill";
    foot.textContent = "No printer selected";
    return;
  }
  if (!rt || !rt.connected || rt.stale) {
    pill.textContent = rt && rt.last_error ? "Offline / Stale" : "Offline";
    pill.className = "pill danger";
    foot.textContent = `${p.name}: Offline`;
  } else {
    pill.textContent = `${rt.print_state} · ${rt.stream_latency_ms ?? "—"} ms`;
    pill.className = rt.print_state === "error" ? "pill danger" : "pill ok";
    foot.textContent = `${p.name}: Connected (${p.access_mode})`;
  }
}

async function refreshSelectedPrinter() {
  const p = selectedPrinter();
  if (!p) return showToast("Select a printer first.");
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/refresh`, { method: "POST" });
    await loadPrintersAndState();
    refreshCamera("ov");
    showToast(`Refreshed ${p.name}`);
  } catch (e) {
    showToast(`Refresh failed: ${e.message}`);
  }
}

function openPrinterModal(edit = false) {
  const p = edit ? selectedPrinter() : null;
  if (edit && !p) return showToast("Select a printer to edit.");
  openModal(
    edit ? "Edit printer" : "Add printer",
    `
    <div class="col">
      <div class="field"><label>Printer name</label><input id="mpName" type="text" value="${esc(p ? p.name : "")}" placeholder="e.g. QIDI Q2 Combo" /></div>
      <div class="row">
        <div class="field"><label>Host / IP (LAN or Tailscale)</label><input id="mpHost" type="text" value="${esc(p ? p.host : "")}" placeholder="192.168.1.x or 100.x.y.z" /></div>
        <div class="field" style="max-width:110px"><label>Moonraker port</label><input id="mpPort" type="number" value="${esc(p ? p.port : 7125)}" /></div>
      </div>
      <div class="field"><label>Access mode</label>
        <select id="mpMode">
          <option value="local" ${p && p.access_mode === "local" ? "selected" : ""}>Local (LAN)</option>
          <option value="tailscale" ${p && p.access_mode === "tailscale" ? "selected" : ""}>Link (Tailscale / Remote)</option>
          <option value="link" ${p && p.access_mode === "link" ? "selected" : ""}>Link (Vendor / Remote)</option>
        </select>
      </div>
      <div class="field"><label>Camera snapshot URL (optional, auto-discovered if empty)</label><input id="mpCam" type="text" value="${esc(p ? p.camera_url : "")}" placeholder="http://host/webcam/?action=snapshot" /></div>
      <div class="field"><label>Moonraker API key (stored in Windows DPAPI, optional)</label><input id="mpKey" type="password" placeholder="Leave blank if none / keep existing" /></div>
      <div class="row" style="justify-content:flex-end;margin-top:8px">
        <button class="btn" onclick="closeModal()">Cancel</button>
        <button class="btn primary" onclick="savePrinter('${esc(p ? p.id : "")}')">Save printer</button>
      </div>
    </div>`
  );
}

async function savePrinter(existingId) {
  const payload = {
    id: existingId || undefined,
    name: document.getElementById("mpName").value.trim(),
    host: document.getElementById("mpHost").value.trim(),
    port: Number(document.getElementById("mpPort").value || 7125),
    access_mode: document.getElementById("mpMode").value,
    camera_url: document.getElementById("mpCam").value.trim(),
  };
  const key = document.getElementById("mpKey").value.trim();
  if (key) payload.api_key = key;
  try {
    const res = await api("/api/printers", { method: "POST", body: JSON.stringify(payload) });
    STATE.selectedId = res.printer.id;
    closeModal();
    await api(`/api/printers/${encodeURIComponent(res.printer.id)}/refresh`, { method: "POST" }).catch(() => {});
    await loadPrintersAndState();
    showToast(`Saved ${res.printer.name}`);
  } catch (e) {
    showToast(`Error: ${e.message}`);
  }
}

function confirmDeleteSelectedPrinter() {
  const p = selectedPrinter();
  if (!p) return showToast("Select a printer to remove.");
  openModal(
    "Remove printer",
    `<p>Remove <strong>${esc(p.name)}</strong> (${esc(p.host)}) and its stored credentials?</p>
     <div class="row" style="justify-content:flex-end">
       <button class="btn" onclick="closeModal()">Cancel</button>
       <button class="btn danger" onclick="deletePrinter('${esc(p.id)}')">Remove printer</button>
     </div>`
  );
}

async function deletePrinter(id) {
  await api(`/api/printers/${encodeURIComponent(id)}`, { method: "DELETE" });
  closeModal();
  if (STATE.selectedId === id) STATE.selectedId = null;
  await loadPrintersAndState();
  showToast("Printer removed");
}

async function triggerEmergencyStop() {
  const p = selectedPrinter();
  if (!p) return;
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/emergency-stop`, { method: "POST", body: "{}" });
    showToast(`EMERGENCY STOP sent to ${p.name}`);
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Emergency stop failed: ${e.message}`);
  }
}

// ==================== 1. OVERVIEW ====================

function renderOverview() {
  const rt = STATE.runtime;
  const connected = !!(rt && rt.connected && !rt.stale);

  // Camera sources
  const camSel = document.getElementById("ovCamSource");
  const sources = (rt && rt.camera_sources) || [];
  const prevSrc = camSel.value;
  camSel.innerHTML = sources.length
    ? sources.map((c) => `<option value="${esc(c.uid)}">${esc(c.name)}</option>`).join("")
    : `<option value="">No camera</option>`;
  if (prevSrc && sources.some((c) => c.uid === prevSrc)) camSel.value = prevSrc;

  document.getElementById("ovPrintState").textContent = connected ? rt.print_state : "Offline";
  document.getElementById("ovFilename").textContent = connected && rt.filename ? rt.filename : "No active job";
  document.getElementById("ovProgSource").textContent =
    connected && rt.progress_source !== "unavailable" ? `Progress: ${rt.progress_source}` : "Progress unavailable";
  const pct = connected ? Math.round((rt.progress || 0) * 100) : 0;
  document.getElementById("ovPct").textContent = `${pct}%`;
  document.getElementById("ovProgFill").style.width = `${pct}%`;
  document.getElementById("ovRemaining").textContent =
    connected && rt.remaining_s != null ? `${fmtDur(rt.remaining_s)} remaining (est.)` : "—";
  document.getElementById("ovElapsed").textContent = connected && rt.elapsed_s ? fmtDur(rt.elapsed_s) : "—";
  document.getElementById("ovEta").textContent = connected && rt.eta_iso ? new Date(rt.eta_iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + " (est.)" : "—";
  document.getElementById("ovLayer").textContent =
    connected && rt.current_layer != null
      ? `${rt.current_layer} / ${rt.total_layers ?? "?"} (${rt.layer_source})`
      : "Unavailable";
  document.getElementById("ovSpeed").textContent = connected && rt.speed_mm_s != null ? `${rt.speed_mm_s} mm/s` : "—";
  document.getElementById("ovFlow").textContent = connected && rt.volumetric_flow_mm3_s != null ? `${rt.volumetric_flow_mm3_s} mm³/s` : "—";
  document.getElementById("ovFilament").textContent = connected && rt.filament_used_mm != null ? `${(rt.filament_used_mm / 1000).toFixed(2)} m` : "—";
  document.getElementById("ovXyz").textContent =
    connected && rt.xyz && rt.xyz[0] != null ? `X ${rt.xyz[0]}  Y ${rt.xyz[1]}  Z ${rt.xyz[2]} mm` : "X —  Y —  Z —";

  const printing = connected && rt.print_state === "printing";
  const paused = connected && rt.print_state === "paused";
  const btnPR = document.getElementById("btnPauseResume");
  btnPR.textContent = paused ? "Resume" : "Pause";
  btnPR.disabled = !(printing || paused);
  document.getElementById("btnCancel").disabled = !(printing || paused);
  document.getElementById("btnLayerPause").disabled = !(printing && rt.layer_source !== "unavailable");
  document.getElementById("btnExcludeObj").disabled = !(
    (printing || paused) &&
    rt.capabilities &&
    rt.capabilities.has_exclude_object &&
    rt.objects &&
    rt.objects.length > 0
  );
  document.getElementById("btnRestoreProfile").disabled = !(connected && rt.prior_profile);

  // Sensors table
  const tbody = document.getElementById("ovSensorsBody");
  if (!connected || !rt.sensors || !rt.sensors.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No sensor telemetry available.</td></tr>`;
  } else {
    tbody.innerHTML = rt.sensors
      .map(
        (s) => `
      <tr>
        <td><strong>${esc(s.label)}</strong></td>
        <td class="mono muted">${s.power_pct != null ? `${s.power_pct}%` : "—"}</td>
        <td class="mono">${s.actual} °C</td>
        <td class="mono">
          ${
            s.controllable
              ? `<input type="number" id="tgt_${esc(s.id)}" value="${s.target ?? 0}" min="0" max="${s.max_temp || 300}" style="width:74px" />`
              : `${s.target != null ? s.target + " °C" : "—"}`
          }
        </td>
        <td>${s.controllable ? `<button class="btn sm" onclick="setHeaterTarget('${esc(s.id)}')">Set</button>` : ""}</td>
      </tr>`
      )
      .join("");
  }

  // Sync acceleration slider max to real printer limit
  const maxAcc = (rt && rt.capabilities && rt.capabilities.max_accel_limit) || 15000;
  document.getElementById("slAccel").max = String(Math.round(maxAcc));

  drawTempChart();
}

function drawTempChart() {
  const cv = document.getElementById("tempChart");
  if (!cv) return;
  const ctx = cv.getContext("2d");
  const w = cv.width, h = cv.height;
  ctx.clearRect(0, 0, w, h);
  const style = getComputedStyle(document.documentElement);
  ctx.fillStyle = style.getPropertyValue("--bg").trim() || "#151619";
  ctx.fillRect(0, 0, w, h);

  const hist = (STATE.runtime && STATE.runtime.temp_history) || [];
  // Horizontal grid
  ctx.strokeStyle = style.getPropertyValue("--border").trim() || "#36393F";
  ctx.lineWidth = 1;
  ctx.font = "11px Consolas, monospace";
  ctx.fillStyle = style.getPropertyValue("--muted").trim() || "#9CA3AF";
  [0, 100, 200, 300].forEach((val) => {
    const y = h - 18 - (val / 300) * (h - 30);
    ctx.beginPath();
    ctx.moveTo(34, y);
    ctx.lineTo(w - 8, y);
    ctx.stroke();
    ctx.fillText(String(val), 4, y + 4);
  });

  if (hist.length < 2) {
    ctx.fillText("Waiting for live thermal samples...", 48, h / 2);
    return;
  }
  const series = [
    { key: "extruder", color: "#F59E0B" },
    { key: "bed", color: "#60A5FA" },
    { key: "chamber", color: "#34D399" },
  ];
  series.forEach((sr) => {
    ctx.strokeStyle = sr.color;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    let started = false;
    hist.forEach((pt, idx) => {
      if (pt[sr.key] == null) return;
      const x = 36 + (idx / Math.max(1, hist.length - 1)) * (w - 46);
      const y = h - 18 - (Math.min(300, Math.max(0, pt[sr.key])) / 300) * (h - 30);
      if (!started) {
        ctx.moveTo(x, y);
        started = true;
      } else {
        ctx.lineTo(x, y);
      }
    });
    ctx.stroke();
  });
}

async function refreshCamera(prefix) {
  const p = selectedPrinter();
  const img = document.getElementById(`${prefix}CamImg`);
  const empty = document.getElementById(`${prefix}CamEmpty`);
  if (!img || !empty) return;
  if (!p) {
    img.style.display = "none";
    empty.style.display = "flex";
    return;
  }
  const srcSel = document.getElementById("ovCamSource");
  const src = srcSel ? srcSel.value : "";
  const url = `/api/printers/${encodeURIComponent(p.id)}/camera/snapshot?source=${encodeURIComponent(src)}&t=${Date.now()}`;
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error("No camera");
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    if (img._prevUrl) URL.revokeObjectURL(img._prevUrl);
    img._prevUrl = objUrl;
    img.src = objUrl;
    img.style.display = "block";
    empty.style.display = "none";
  } catch {
    img.style.display = "none";
    empty.style.display = "flex";
  }
}

function expandCamera(imgId) {
  const el = document.getElementById(imgId);
  if (el && el.requestFullscreen && el.style.display !== "none") {
    el.requestFullscreen().catch(() => {});
  } else {
    showToast("No active camera feed to expand.");
  }
}

async function saveSnapshot() {
  const p = selectedPrinter();
  if (!p) return showToast("Select a printer first.");
  openModal(
    "Save snapshot",
    `<div class="col">
       <div class="field"><label>Destination folder (leave blank for default snapshots folder)</label><input id="snapDest" type="text" placeholder="C:\\Users\\...\\Snapshots" /></div>
       <div class="row" style="justify-content:flex-end">
         <button class="btn" onclick="closeModal()">Cancel</button>
         <button class="btn primary" onclick="doSaveSnapshot()">Save snapshot</button>
       </div>
     </div>`
  );
}

async function doSaveSnapshot() {
  const p = selectedPrinter();
  const dest = document.getElementById("snapDest").value.trim();
  const src = document.getElementById("ovCamSource").value;
  try {
    const res = await api(`/api/printers/${encodeURIComponent(p.id)}/camera/snapshot/save`, {
      method: "POST",
      body: JSON.stringify({ dest_dir: dest || undefined, source: src || undefined }),
    });
    closeModal();
    showToast(`Saved: ${res.saved_path}`);
  } catch (e) {
    showToast(`Snapshot failed: ${e.message}`);
  }
}

async function setHeaterTarget(heaterId) {
  const p = selectedPrinter();
  if (!p) return;
  const val = Number(document.getElementById(`tgt_${heaterId}`).value);
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/control`, {
      method: "POST",
      body: JSON.stringify({ action: "set_temp", heater: heaterId, target: val }),
    });
    showToast(`Set ${heaterId} target to ${val} °C`);
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Temp command failed: ${e.message}`);
  }
}

async function pauseOrResume() {
  const p = selectedPrinter();
  const rt = STATE.runtime;
  if (!p || !rt) return;
  const action = rt.print_state === "paused" ? "resume" : "pause";
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/control`, {
      method: "POST",
      body: JSON.stringify({ action, expected_job_id: rt.job_id }),
    });
    showToast(`Sent ${action.toUpperCase()}`);
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Failed: ${e.message}`);
  }
}

function confirmCancelPrint() {
  const p = selectedPrinter();
  const rt = STATE.runtime;
  if (!p || !rt) return;
  openModal(
    "Confirm cancel print",
    `<div class="banner-warn">Cancel active print <strong>${esc(rt.filename)}</strong> on <strong>${esc(p.name)}</strong>? This cannot be undone.</div>
     <div class="row" style="justify-content:flex-end">
       <button class="btn" onclick="closeModal()">Keep printing</button>
       <button class="btn danger" onclick="doCancelPrint()">Confirm cancel</button>
     </div>`
  );
}

async function doCancelPrint() {
  const p = selectedPrinter();
  const rt = STATE.runtime;
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/control`, {
      method: "POST",
      body: JSON.stringify({ action: "cancel", expected_job_id: rt.job_id, confirmed: true }),
    });
    closeModal();
    showToast("Print cancelled");
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Cancel failed: ${e.message}`);
  }
}

function selectProfilePreset(name) {
  STATE.selectedProfile = name;
  document.querySelectorAll("[data-profile]").forEach((b) => b.classList.toggle("active-seg", b.dataset.profile === name));
  const f = PROFILE_FACTORS[name];
  if (f) {
    const baseAcc = (STATE.runtime && STATE.runtime.max_accel) || 3000;
    const lim = (STATE.runtime && STATE.runtime.capabilities && STATE.runtime.capabilities.max_accel_limit) || 15000;
    document.getElementById("slSpeed").value = f.speed;
    document.getElementById("slFlow").value = f.flow;
    document.getElementById("slAccel").value = Math.min(lim, Math.round(baseAcc * f.accelMult));
    onProfileSlider();
  }
}

function onProfileSlider() {
  document.getElementById("valSpeed").textContent = `${document.getElementById("slSpeed").value}%`;
  document.getElementById("valFlow").textContent = `${document.getElementById("slFlow").value}%`;
  document.getElementById("valAccel").textContent = `${document.getElementById("slAccel").value} mm/s²`;
}

async function previewProfile() {
  const p = selectedPrinter();
  if (!p) return;
  try {
    const res = await api(`/api/printers/${encodeURIComponent(p.id)}/profile`, {
      method: "POST",
      body: JSON.stringify({
        mode: "preview",
        name: STATE.selectedProfile,
        speed_factor_pct: Number(document.getElementById("slSpeed").value),
        flow_factor_pct: Number(document.getElementById("slFlow").value),
        max_accel: Number(document.getElementById("slAccel").value),
      }),
    });
    const box = document.getElementById("profilePreviewBox");
    box.style.display = "block";
    box.textContent = `Preview commands (clamped to printer limits): ${res.commands.join("  |  ")}`;
  } catch (e) {
    showToast(`Preview failed: ${e.message}`);
  }
}

async function applyProfile() {
  const p = selectedPrinter();
  if (!p) return;
  try {
    const res = await api(`/api/printers/${encodeURIComponent(p.id)}/profile`, {
      method: "POST",
      body: JSON.stringify({
        mode: "apply",
        name: STATE.selectedProfile,
        speed_factor_pct: Number(document.getElementById("slSpeed").value),
        flow_factor_pct: Number(document.getElementById("slFlow").value),
        max_accel: Number(document.getElementById("slAccel").value),
      }),
    });
    showToast(`Applied ${STATE.selectedProfile}: ${res.commands.join(", ")}`);
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Apply failed: ${e.message}`);
  }
}

async function restorePriorProfile() {
  const p = selectedPrinter();
  if (!p) return;
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/profile`, { method: "POST", body: JSON.stringify({ mode: "restore" }) });
    showToast("Restored prior speed/flow/accel settings");
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Restore failed: ${e.message}`);
  }
}

function openToolSettingsModal() {
  const rt = STATE.runtime;
  const pa = rt && rt.pressure_advance != null ? rt.pressure_advance : 0.04;
  const st = rt && rt.smooth_time != null ? rt.smooth_time : 0.04;
  const fans = (rt && rt.fans) || [{ id: "fan", label: "Part cooling", speed_pct: 0 }];
  openModal(
    "Tool settings — Motion, Z-offset, Fans & PA",
    `<div class="col">
       <div class="row">
         <button class="btn" onclick="sendControl({action:'home',axes:'XYZ'})">Home All</button>
         <button class="btn" onclick="sendControl({action:'home',axes:'XY'})">Home XY</button>
         <button class="btn" onclick="sendControl({action:'home',axes:'Z'})">Home Z</button>
       </div>
       <div class="row">
         <button class="btn sm" onclick="sendControl({action:'jog',axis:'X',distance_mm:-10})">X -10</button>
         <button class="btn sm" onclick="sendControl({action:'jog',axis:'X',distance_mm:10})">X +10</button>
         <button class="btn sm" onclick="sendControl({action:'jog',axis:'Y',distance_mm:-10})">Y -10</button>
         <button class="btn sm" onclick="sendControl({action:'jog',axis:'Y',distance_mm:10})">Y +10</button>
         <button class="btn sm" onclick="sendControl({action:'jog',axis:'Z',distance_mm:-1})">Z -1</button>
         <button class="btn sm" onclick="sendControl({action:'jog',axis:'Z',distance_mm:1})">Z +1</button>
       </div>
       <div class="row">
         <button class="btn sm" onclick="sendControl({action:'extrude',distance_mm:10,feedrate:300})">Extrude 10 mm</button>
         <button class="btn sm" onclick="sendControl({action:'extrude',distance_mm:-10,feedrate:300})">Retract 10 mm</button>
         <button class="btn sm" onclick="sendControl({action:'z_offset',delta_mm:-0.02})">Z-Offset -0.02</button>
         <button class="btn sm" onclick="sendControl({action:'z_offset',delta_mm:0.02})">Z-Offset +0.02</button>
       </div>
       <div class="nav-divider"></div>
       ${fans
         .map(
           (f) => `<div class="row-between"><span>${esc(f.label)}</span><div class="row"><input type="number" id="fan_${esc(f.id)}" value="${f.speed_pct}" min="0" max="100" style="width:74px" /><button class="btn sm" onclick="sendControl({action:'set_fan',fan:'${esc(f.id)}',speed_pct:Number(document.getElementById('fan_${esc(f.id)}').value)})">Set %</button></div></div>`
         )
         .join("")}
       <div class="nav-divider"></div>
       <div class="row">
         <div class="field"><label>Pressure advance</label><input id="inPA" type="number" step="0.005" value="${pa}" /></div>
         <div class="field"><label>Smooth time (s)</label><input id="inST" type="number" step="0.005" value="${st}" /></div>
         <button class="btn primary" style="align-self:flex-end" onclick="sendControl({action:'pressure_advance',advance:Number(document.getElementById('inPA').value),smooth_time:Number(document.getElementById('inST').value)})">Apply PA</button>
       </div>
     </div>`
  );
}

async function sendControl(payload) {
  const p = selectedPrinter();
  if (!p) return;
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/control`, { method: "POST", body: JSON.stringify(payload) });
    showToast(`Command '${payload.action}' acknowledged`);
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Blocked / failed: ${e.message}`);
  }
}

async function openLayerPauseModal() {
  const p = selectedPrinter();
  const rt = STATE.runtime;
  if (!p || !rt) return;
  const existing = await api(`/api/printers/${encodeURIComponent(p.id)}/layer-pauses`);
  const listHtml = (existing.items || [])
    .map(
      (lp) =>
        `<div class="row-between"><span>Layer <strong>${lp.target_layer}</strong> (${esc(lp.status)})</span><button class="btn sm danger" onclick="deleteLayerPause('${esc(lp.id)}')">Remove</button></div>`
    )
    .join("") || `<div class="muted">No scheduled layer pauses.</div>`;
  openModal(
    "Schedule pause at future layer",
    `<div class="col">
       <div class="card-sub">Bound to active job: <strong>${esc(rt.filename || "none")}</strong> (current layer: ${rt.current_layer ?? "unavailable"})</div>
       <div class="row">
         <div class="field"><label>Target layer</label><input id="lpTarget" type="number" min="${(rt.current_layer || 1) + 1}" value="${(rt.current_layer || 1) + 5}" /></div>
         <button class="btn primary" style="align-self:flex-end" onclick="saveLayerPause()">Arm once-only pause</button>
       </div>
       <div class="nav-divider"></div>
       ${listHtml}
     </div>`
  );
}

async function saveLayerPause() {
  const p = selectedPrinter();
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/layer-pauses`, {
      method: "POST",
      body: JSON.stringify({ target_layer: Number(document.getElementById("lpTarget").value) }),
    });
    showToast("Layer pause armed");
    openLayerPauseModal();
  } catch (e) {
    showToast(`Failed: ${e.message}`);
  }
}

async function deleteLayerPause(id) {
  await api(`/api/layer-pauses/${encodeURIComponent(id)}`, { method: "DELETE" });
  showToast("Layer pause removed");
  openLayerPauseModal();
}

function openExcludeObjectModal(preselect = "") {
  const p = selectedPrinter();
  const rt = STATE.runtime;
  if (!p || !rt || !rt.objects || !rt.objects.length) return showToast("No identifiable objects on active job.");
  const opts = rt.objects
    .map((o) => {
      const done = (rt.excluded_objects || []).includes(o.name);
      return `<option value="${esc(o.name)}" ${o.name === preselect ? "selected" : ""} ${done ? "disabled" : ""}>${esc(o.name)}${done ? " (already excluded)" : ""}</option>`;
    })
    .join("");
  openModal(
    "Confirm exclude object",
    `<div class="col">
       <div class="banner-warn">Excluding a part permanently skips all remaining extrusion moves for that object on <strong>${esc(p.name)}</strong>.</div>
       <div class="field"><label>Object to exclude</label><select id="exObjSel">${opts}</select></div>
       <div class="row" style="justify-content:flex-end">
         <button class="btn" onclick="closeModal()">Cancel</button>
         <button class="btn danger" onclick="doExcludeObject()">Confirm exclude</button>
       </div>
     </div>`
  );
}

async function doExcludeObject() {
  const p = selectedPrinter();
  const rt = STATE.runtime;
  const objName = document.getElementById("exObjSel").value;
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/control`, {
      method: "POST",
      body: JSON.stringify({ action: "exclude_object", object_name: objName, expected_job_id: rt.job_id, confirmed: true }),
    });
    closeModal();
    showToast(`Excluded object: ${objName}`);
    await loadPrintersAndState();
    renderToolpathObjects();
  } catch (e) {
    showToast(`Exclude failed: ${e.message}`);
  }
}

// ==================== 2. LIVE TOOLPATH (3D CANVAS) ====================

async function loadLiveToolpath() {
  const p = selectedPrinter();
  if (!p) return;
  try {
    const res = await api(`/api/printers/${encodeURIComponent(p.id)}/toolpath`);
    STATE.toolpath = res;
    document.getElementById("tpSyncBadge").textContent = res.sync_precision || "unavailable";
    document.getElementById("tpLatencyBadge").textContent = `${res.stream_latency_ms ?? "—"} ms`;
    if (!res.available) {
      document.getElementById("tpReason").textContent = res.reason || "Toolpath unavailable.";
      renderToolpathCanvas();
      renderToolpathObjects();
      return;
    }
    const lc = Math.max(1, res.toolpath.layer_count || 1);
    const sl = document.getElementById("tpLayerSlider");
    sl.min = "1";
    sl.max = String(lc);
    if (STATE.tpManualLayer === null) {
      sl.value = String((res.active_layer_idx || 0) + 1);
    }
    document.getElementById("tpReason").textContent =
      `Verified SHA-256 ${res.toolpath.sha256.slice(0, 12)} · ${res.toolpath.total_moves} moves · Drag to orbit, Shift+drag to pan, Scroll to zoom.`;
    updateToolpathLabels();
    renderToolpathCanvas();
    renderToolpathObjects();
  } catch (e) {
    document.getElementById("tpReason").textContent = `Toolpath error: ${e.message}`;
  }
}

function syncToolpathToLive() {
  if (!STATE.toolpath || !STATE.toolpath.available) return;
  const rt = STATE.runtime;
  if (rt && rt.current_layer != null) {
    const maxL = STATE.toolpath.toolpath.layer_count;
    const idx = Math.max(0, Math.min(maxL - 1, rt.current_layer - 1));
    STATE.toolpath.active_layer_idx = idx;
    STATE.toolpath.file_position = rt.file_position || 0;
    STATE.toolpath.nozzle_xyz = rt.xyz;
    STATE.toolpath.excluded_objects = rt.excluded_objects || [];
    document.getElementById("tpLayerSlider").value = String(idx + 1);
  }
  updateToolpathLabels();
  renderToolpathCanvas();
}

function onToolpathScrub(val) {
  STATE.tpManualLayer = Math.max(0, Number(val) - 1);
  updateToolpathLabels();
  renderToolpathCanvas();
}

function stepToolpathLayer(delta) {
  if (!STATE.toolpath || !STATE.toolpath.available) return;
  const maxL = STATE.toolpath.toolpath.layer_count;
  const cur = STATE.tpManualLayer !== null ? STATE.tpManualLayer : STATE.toolpath.active_layer_idx || 0;
  const next = Math.max(0, Math.min(maxL - 1, cur + delta));
  STATE.tpManualLayer = next;
  document.getElementById("tpLayerSlider").value = String(next + 1);
  updateToolpathLabels();
  renderToolpathCanvas();
}

function returnToLiveSync() {
  STATE.tpManualLayer = null;
  if (STATE.tpPlaying) toggleToolpathPlay();
  syncToolpathToLive();
}

function toggleToolpathPlay() {
  STATE.tpPlaying = !STATE.tpPlaying;
  document.getElementById("tpPlayBtn").textContent = STATE.tpPlaying ? "Stop" : "Play";
  if (STATE.tpPlaying) {
    STATE.tpPlayTimer = setInterval(() => {
      if (!STATE.toolpath || !STATE.toolpath.available) return;
      const maxL = STATE.toolpath.toolpath.layer_count;
      const cur = STATE.tpManualLayer !== null ? STATE.tpManualLayer : 0;
      const next = (cur + 1) % maxL;
      STATE.tpManualLayer = next;
      document.getElementById("tpLayerSlider").value = String(next + 1);
      updateToolpathLabels();
      renderToolpathCanvas();
    }, 350);
  } else {
    clearInterval(STATE.tpPlayTimer);
  }
}

function updateToolpathLabels() {
  if (!STATE.toolpath || !STATE.toolpath.available) {
    document.getElementById("tpLayerLabel").textContent = "Layer — of —";
    document.getElementById("tpSectionHeight").textContent = "— mm";
    return;
  }
  const tp = STATE.toolpath.toolpath;
  const idx = STATE.tpManualLayer !== null ? STATE.tpManualLayer : STATE.toolpath.active_layer_idx || 0;
  const ly = tp.layers[idx];
  const tag = STATE.tpManualLayer !== null ? " (Manual inspection)" : " (Live sync)";
  document.getElementById("tpLayerLabel").textContent = `Layer ${idx + 1} of ${tp.layer_count}${tag}`;
  document.getElementById("tpSectionHeight").textContent = ly ? `${ly.z.toFixed(2)} mm` : "— mm";
}

function renderToolpathObjects() {
  const box = document.getElementById("tpObjectsList");
  const rt = STATE.runtime;
  const hasCap = !!(rt && rt.capabilities && rt.capabilities.has_exclude_object);
  document.getElementById("tpObjCap").textContent = hasCap ? "exclude_object supported" : "exclude_object unavailable";
  const objs = (rt && rt.objects && rt.objects.length ? rt.objects.map((o) => o.name) : (STATE.toolpath && STATE.toolpath.available ? STATE.toolpath.toolpath.objects : []));
  if (!objs.length) {
    box.innerHTML = `<div class="muted">No identifiable objects reported.</div>`;
    return;
  }
  const excl = (rt && rt.excluded_objects) || [];
  box.innerHTML = objs
    .map((name) => {
      const isEx = excl.includes(name);
      return `<div class="row-between" style="padding:4px 0;border-bottom:1px solid var(--border)">
        <span>${esc(name)} ${isEx ? '<span class="pill danger">Excluded</span>' : ""}</span>
        <button class="btn sm" ${!hasCap || isEx ? "disabled" : ""} onclick="openExcludeObjectModal('${esc(name)}')">Exclude</button>
      </div>`;
    })
    .join("");
}

function renderToolpathCanvas() {
  const cv = document.getElementById("tpCanvas");
  if (!cv) return;
  const ctx = cv.getContext("2d");
  const W = cv.width, H = cv.height;
  const style = getComputedStyle(document.documentElement);
  ctx.fillStyle = style.getPropertyValue("--viewport").trim() || "#24272C";
  ctx.fillRect(0, 0, W, H);

  if (!STATE.toolpath || !STATE.toolpath.available) {
    ctx.fillStyle = style.getPropertyValue("--muted").trim() || "#9CA3AF";
    ctx.font = "13px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(STATE.toolpath ? STATE.toolpath.reason : "No active G-code toolpath loaded.", W / 2, H / 2);
    return;
  }

  const tp = STATE.toolpath.toolpath;
  const b = tp.bounds;
  const cx = (b.min_x + b.max_x) / 2;
  const cy = (b.min_y + b.max_y) / 2;
  const cz = (b.min_z + b.max_z) / 2;
  const span = Math.max(40, b.max_x - b.min_x, b.max_y - b.min_y, b.max_z - b.min_z);
  const scale = (Math.min(W, H) * 0.62 / span) * STATE.tpOrbit.zoom;
  const cosY = Math.cos(STATE.tpOrbit.yaw), sinY = Math.sin(STATE.tpOrbit.yaw);
  const cosP = Math.cos(STATE.tpOrbit.pitch), sinP = Math.sin(STATE.tpOrbit.pitch);

  function proj(x, y, z) {
    const dx = x - cx, dy = y - cy, dz = z - cz;
    const rx = dx * cosY - dy * sinY;
    const ry = dx * sinY + dy * cosY;
    const rz = ry * sinP + dz * cosP;
    const sx = W / 2 + STATE.tpOrbit.panX + rx * scale;
    const sy = H / 2 + STATE.tpOrbit.panY - rz * scale;
    return [sx, sy];
  }

  // Draw build bed grid reference
  ctx.strokeStyle = "rgba(156,163,175,0.14)";
  ctx.lineWidth = 1;
  const gMinX = Math.floor(b.min_x / 20) * 20 - 20;
  const gMaxX = Math.ceil(b.max_x / 20) * 20 + 20;
  const gMinY = Math.floor(b.min_y / 20) * 20 - 20;
  const gMaxY = Math.ceil(b.max_y / 20) * 20 + 20;
  for (let gx = gMinX; gx <= gMaxX; gx += 20) {
    const [x0, y0] = proj(gx, gMinY, 0);
    const [x1, y1] = proj(gx, gMaxY, 0);
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
  }
  for (let gy = gMinY; gy <= gMaxY; gy += 20) {
    const [x0, y0] = proj(gMinX, gy, 0);
    const [x1, y1] = proj(gMaxX, gy, 0);
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
  }

  const viewIdx = STATE.tpManualLayer !== null ? STATE.tpManualLayer : STATE.toolpath.active_layer_idx || 0;
  const liveIdx = STATE.toolpath.active_layer_idx || 0;
  const filePos = STATE.toolpath.file_position || 0;
  const excludedSet = new Set(STATE.toolpath.excluded_objects || []);

  // Render layers up to viewIdx (and faded remaining layers above)
  for (let li = 0; li < tp.layers.length; li++) {
    const ly = tp.layers[li];
    const isCurrent = li === viewIdx;
    const isFuture = li > viewIdx;
    ctx.lineWidth = isCurrent ? 1.8 : 1.0;

    for (let si = 0; si < ly.segments.length; si++) {
      const [x0, y0, x1, y1, kind, objIdx, segByte] = ly.segments[si];
      if (kind === 0) continue; // skip travel moves for clarity
      const objName = objIdx >= 0 ? tp.objects[objIdx] : "";
      const isExcluded = objName && excludedSet.has(objName);
      if (isExcluded) {
        ctx.strokeStyle = "rgba(239, 68, 68, 0.35)";
      } else if (isFuture) {
        ctx.strokeStyle = "rgba(156, 163, 175, 0.14)";
      } else if (isCurrent) {
        const doneMove = STATE.tpManualLayer === null && filePos > 0 ? segByte <= filePos : true;
        ctx.strokeStyle = doneMove ? "#F59E0B" : "rgba(209, 213, 219, 0.45)";
      } else if (li <= liveIdx) {
        ctx.strokeStyle = "rgba(52, 211, 153, 0.48)";
      } else {
        ctx.strokeStyle = "rgba(156, 163, 175, 0.25)";
      }
      const [sx0, sy0] = proj(x0, y0, ly.z);
      const [sx1, sy1] = proj(x1, y1, ly.z);
      ctx.beginPath();
      ctx.moveTo(sx0, sy0);
      ctx.lineTo(sx1, sy1);
      ctx.stroke();
    }
  }

  // Draw live nozzle marker
  const nz = STATE.toolpath.nozzle_xyz;
  if (nz && nz[0] != null && nz[1] != null && nz[2] != null) {
    const [nx, ny] = proj(nz[0], nz[1], nz[2]);
    ctx.fillStyle = "#F59E0B";
    ctx.beginPath();
    ctx.arc(nx, ny, 4.5, 0, Math.PI * 2);
    ctx.fill();
  }
}

function initToolpathInteraction() {
  const cv = document.getElementById("tpCanvas");
  if (!cv) return;
  let dragging = false, lx = 0, ly = 0;
  cv.addEventListener("mousedown", (e) => { dragging = true; lx = e.clientX; ly = e.clientY; });
  window.addEventListener("mouseup", () => { dragging = false; });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const dx = e.clientX - lx, dy = e.clientY - ly;
    lx = e.clientX; ly = e.clientY;
    if (e.shiftKey || e.buttons === 2) {
      STATE.tpOrbit.panX += dx;
      STATE.tpOrbit.panY += dy;
    } else {
      STATE.tpOrbit.yaw += dx * 0.01;
      STATE.tpOrbit.pitch = Math.max(0.1, Math.min(1.5, STATE.tpOrbit.pitch + dy * 0.01));
    }
    renderToolpathCanvas();
  });
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    STATE.tpOrbit.zoom = Math.max(0.3, Math.min(4.0, STATE.tpOrbit.zoom * (e.deltaY > 0 ? 0.92 : 1.08)));
    renderToolpathCanvas();
  }, { passive: false });
}

// ==================== 3. AI MONITORING & TIMELAPSE ====================

async function loadSettings() {
  const s = await api("/api/settings");
  STATE.settings = s;
  document.documentElement.setAttribute("data-theme", s.theme || "dark");
  document.getElementById("themeToggleBtn").textContent = (s.theme || "dark") === "dark" ? "Light mode" : "Dark mode";
  document.getElementById("setAiEnabled").checked = !!s.ai_enabled;
  document.getElementById("setAiAutoPause").checked = !!s.ai_auto_pause;
  document.getElementById("setAiConfirmPause").checked = s.ai_confirm_before_pause !== false;
  document.getElementById("setTlEnabled").checked = !!s.timelapse_enabled;
  document.getElementById("setAiSens").value = s.ai_sensitivity ?? 0.65;
  document.getElementById("setAiThresh").value = s.ai_confidence_threshold ?? 0.72;
  document.getElementById("setAiPersist").value = s.ai_persistence_frames ?? 3;
  document.getElementById("setAiCooldown").value = s.ai_cooldown_s ?? 180;
  document.getElementById("setTlMode").value = s.timelapse_mode || "layer";
  document.getElementById("setTlInterval").value = s.timelapse_interval_s ?? 15;
  document.getElementById("setTlDir").value = s.timelapse_dir || "";
  document.getElementById("setCurrency").value = s.currency || "USD";
  document.getElementById("setKwhRate").value = s.kwh_rate ?? 0.15;
  document.getElementById("setWatts").value = s.estimated_printer_watts ?? 180;

  document.getElementById("navAiBadge").textContent = s.ai_enabled ? "On" : "Off";
  document.getElementById("ovCamBadge").textContent = s.ai_enabled ? "AI monitoring active (local)" : "AI monitoring off";
  document.getElementById("ovTimelapseBtn").textContent = `Timelapse: ${s.timelapse_enabled ? "On" : "Off"}`;
  document.getElementById("ovAiSummary").textContent = s.ai_enabled ? "Active (local CV) >" : "Disabled (alert-only default) >";
}

async function saveAiSettings() {
  const payload = {
    ai_enabled: document.getElementById("setAiEnabled").checked,
    ai_auto_pause: document.getElementById("setAiAutoPause").checked,
    ai_confirm_before_pause: document.getElementById("setAiConfirmPause").checked,
    timelapse_enabled: document.getElementById("setTlEnabled").checked,
    ai_sensitivity: Number(document.getElementById("setAiSens").value),
    ai_confidence_threshold: Number(document.getElementById("setAiThresh").value),
    ai_persistence_frames: Number(document.getElementById("setAiPersist").value),
    ai_cooldown_s: Number(document.getElementById("setAiCooldown").value),
    timelapse_mode: document.getElementById("setTlMode").value,
    timelapse_interval_s: Number(document.getElementById("setTlInterval").value),
    timelapse_dir: document.getElementById("setTlDir").value.trim(),
  };
  await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
  await loadSettings();
  showToast("AI & timelapse settings saved");
}

async function toggleTimelapse() {
  document.getElementById("setTlEnabled").checked = !document.getElementById("setTlEnabled").checked;
  await saveAiSettings();
}

async function runAiOfflineTest() {
  try {
    const res = await api("/api/ai/offline-test", { method: "POST", body: "{}" });
    const box = document.getElementById("aiTestResult");
    box.style.display = "block";
    const c = res.cases || {};
    box.textContent = `Offline self-test ${res.ok ? "PASSED" : "FAILED"} (hardware side effects: ${res.hardware_side_effects}) | missing_feed=${c.missing_feed?.status} | normal=${c.labeled_normal?.label} (${c.labeled_normal?.confidence}) | spaghetti=${c.labeled_spaghetti?.label} (${c.labeled_spaghetti?.confidence})`;
  } catch (e) {
    showToast(`Test failed: ${e.message}`);
  }
}

async function runAiLiveCheck() {
  const p = selectedPrinter();
  if (!p) return showToast("Select a printer first.");
  try {
    const res = await api(`/api/printers/${encodeURIComponent(p.id)}/ai/check`, { method: "POST", body: "{}" });
    document.getElementById("aiStatusBadge").textContent = `${res.label} (${Math.round((res.confidence || 0) * 100)}%)`;
    showToast(`Frame check: ${res.label} (${res.status})`);
    await loadAiEvents();
  } catch (e) {
    showToast(`Check failed: ${e.message}`);
  }
}

async function loadAiEvents() {
  const p = selectedPrinter();
  const tbody = document.getElementById("aiEventsBody");
  if (!p) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">Select a printer.</td></tr>`;
    return;
  }
  const data = await api(`/api/printers/${encodeURIComponent(p.id)}/ai/events`);
  const evs = data.events || [];
  STATE.alerts = evs.filter((e) => !e.acknowledged);
  document.getElementById("alertsCount").textContent = String(STATE.alerts.length);
  if (!evs.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No monitoring events recorded.</td></tr>`;
    return;
  }
  tbody.innerHTML = evs
    .map(
      (e) => `<tr>
      <td class="mono">${esc(e.timestamp.replace("T", " ").slice(0, 19))}</td>
      <td>${esc(e.label)}</td>
      <td class="mono">${Math.round(e.confidence * 100)}%</td>
      <td>${esc(e.action_taken)}</td>
      <td>${e.acknowledged ? '<span class="muted">Ack</span>' : `<button class="btn sm" onclick="ackAiEvent('${esc(e.id)}')">Dismiss</button>`}</td>
    </tr>`
    )
    .join("");
}

async function ackAiEvent(id) {
  await api(`/api/ai/events/${encodeURIComponent(id)}/ack`, { method: "POST", body: JSON.stringify({ action_taken: "dismissed" }) });
  await loadAiEvents();
}

async function loadTimelapses() {
  try {
    const data = await api("/api/timelapses");
    const d = data.disk || {};
    document.getElementById("aiDiskInfo").textContent = `Timelapse folder: ${d.path || "—"} (${d.free_mb ?? "—"} MB free · ${d.ok ? "OK" : "LOW DISK"})`;
    const el = document.getElementById("timelapseList");
    const items = data.items || [];
    if (!items.length) {
      el.innerHTML = `<div class="muted">No captured timelapses yet.</div>`;
      return;
    }
    el.innerHTML = items
      .map(
        (t) => `<div class="row-between" style="padding:6px 0;border-bottom:1px solid var(--border)">
        <div><strong>${esc(t.name)}</strong><div class="card-sub">${t.kind === "session" ? `${t.frame_count} frames` : fmtBytes(t.size_bytes)}</div></div>
        ${t.kind === "session" ? `<button class="btn sm" onclick="encodeTimelapse('${esc(t.name)}')">Encode</button>` : `<span class="pill ok">Exported</span>`}
      </div>`
      )
      .join("");
  } catch {}
}

async function encodeTimelapse(slug) {
  try {
    const res = await api("/api/timelapses/encode", { method: "POST", body: JSON.stringify({ job_slug: slug }) });
    showToast(`Encoded ${res.format.toUpperCase()}: ${res.path}`);
    await loadTimelapses();
  } catch (e) {
    showToast(`Encode failed: ${e.message}`);
  }
}

// ==================== 4. PRINTERS & QUEUE ====================

function renderPrintersTable() {
  const tbody = document.getElementById("printersTableBody");
  if (!STATE.printers.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted">No printers configured yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = STATE.printers
    .map((p) => {
      const rt = p.runtime || {};
      const caps = rt.capabilities || {};
      const capTags = [
        caps.has_camera ? "Cam" : null,
        caps.has_exclude_object ? "ExclObj" : null,
        caps.has_power_control ? "Power" : null,
        caps.has_history_api ? "Hist" : null,
      ].filter(Boolean).join(", ") || "Basic";
      return `<tr>
        <td><strong>${esc(p.name)}</strong></td>
        <td class="mono">${esc(p.host)}:${esc(p.port)}</td>
        <td><span class="pill ${rt.connected ? "ok" : "danger"}">${esc(rt.connected ? rt.print_state : "Offline")}</span></td>
        <td>${esc(rt.filename || "—")}</td>
        <td class="mono">${rt.connected && rt.progress ? Math.round(rt.progress * 100) + "%" : "—"}</td>
        <td class="muted">${esc(capTags)}</td>
        <td><button class="btn sm" onclick="selectPrinter('${esc(p.id)}');switchSection('overview')">Open</button></td>
      </tr>`;
    })
    .join("");
}

async function discoverTailscalePrinters() {
  try {
    const res = await api("/api/printers/discover-tailscale", { method: "POST", body: "{}" });
    const list = res.discovered || [];
    if (!list.length) return showToast("No Tailscale Moonraker printers discovered on this device.");
    showToast(`Found ${list.length} Tailscale printer(s)`);
    openModal(
      "Discovered Tailscale printers",
      list
        .map(
          (d) => `<div class="row-between" style="padding:6px 0;border-bottom:1px solid var(--border)">
          <span><strong>${esc(d.hostname || d.name || "QIDI Printer")}</strong> (${esc(d.ip)})</span>
          <button class="btn sm primary" onclick="quickAddTailscale('${esc(d.hostname || "QIDI Q2")}','${esc(d.ip)}')">Add</button>
        </div>`
        )
        .join("")
    );
  } catch (e) {
    showToast(`Discovery failed: ${e.message}`);
  }
}

async function quickAddTailscale(name, ip) {
  await api("/api/printers", { method: "POST", body: JSON.stringify({ name, host: ip, port: 7125, access_mode: "tailscale" }) });
  closeModal();
  await loadPrintersAndState();
  showToast(`Added ${name} (${ip})`);
}

async function loadQueue() {
  const p = selectedPrinter();
  const data = await api(p ? `/api/queue?printer_id=${encodeURIComponent(p.id)}` : "/api/queue");
  const items = data.items || [];
  document.getElementById("navQueueBadge").textContent = String(items.length);
  document.getElementById("ovQueueSummary").textContent = items.length ? `${items[0].filename} (${items[0].status}) >` : "Queue empty >";
  renderPrintersTable();

  const tbody = document.getElementById("queueTableBody");
  if (!items.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted">Queue is empty.</td></tr>`;
    return;
  }
  tbody.innerHTML = items
    .map(
      (q, idx) => `<tr draggable="true" ondragstart="STATE.dragQueueId='${esc(q.id)}'" ondragover="event.preventDefault()" ondrop="dropQueueRow('${esc(q.id)}')">
      <td><strong>${esc(q.filename)}</strong><div class="card-sub">${esc(q.last_error || "")}</div></td>
      <td class="mono">${esc(q.material || "—")} · ${q.nozzle_mm}mm</td>
      <td><span class="pill ${q.status === "dispatched" ? "ok" : q.status === "expired" || q.status === "offline_blocked" ? "danger" : ""}">${esc(q.status)}</span></td>
      <td class="mono">${esc(q.schedule_type === "local_scheduled" ? `${q.scheduled_at_iso} (${q.timezone})` : q.schedule_type)}</td>
      <td>
        <label style="font-size:11px;display:block"><input type="checkbox" ${q.bed_clear_confirmed ? "checked" : ""} onchange="updateQueueConfirm('${esc(q.id)}','bed_clear_confirmed',this.checked)" /> Bed clear</label>
        <label style="font-size:11px;display:block"><input type="checkbox" ${q.readiness_confirmed ? "checked" : ""} onchange="updateQueueConfirm('${esc(q.id)}','readiness_confirmed',this.checked)" /> Ready</label>
      </td>
      <td>
        <button class="btn sm" ${idx === 0 ? "disabled" : ""} onclick="moveQueueItem('${esc(q.id)}',-1)" title="Move up">↑</button>
        <button class="btn sm" ${idx === items.length - 1 ? "disabled" : ""} onclick="moveQueueItem('${esc(q.id)}',1)" title="Move down">↓</button>
      </td>
      <td>
        <div class="row" style="gap:4px">
          <button class="btn sm primary" onclick="dispatchQueueItem('${esc(q.id)}')">Start</button>
          <button class="btn sm" onclick="toggleHoldQueue('${esc(q.id)}','${esc(q.status)}')">${q.status === "held" ? "Unhold" : "Hold"}</button>
          <button class="btn sm danger" onclick="deleteQueueItem('${esc(q.id)}')">Remove</button>
        </div>
      </td>
    </tr>`
    )
    .join("");
}

function openAddQueueModal(prefillFile = "") {
  const p = selectedPrinter();
  if (!p) return showToast("Add and select a printer first.");
  openModal(
    "Add job to print queue",
    `<div class="col">
       <div class="field"><label>G-code filename on printer</label><input id="aqFile" type="text" value="${esc(prefillFile)}" placeholder="part.gcode" /></div>
       <div class="row">
         <div class="field"><label>Material</label><input id="aqMat" type="text" placeholder="PLA / PETG / ABS" /></div>
         <div class="field"><label>Nozzle (mm)</label><input id="aqNoz" type="number" step="0.1" value="0.4" /></div>
       </div>
       <div class="row">
         <div class="field"><label>Schedule mode</label>
           <select id="aqSchedType"><option value="immediate">Immediate (manual confirmation)</option><option value="local_scheduled">Local schedule (app must stay open)</option></select>
         </div>
         <div class="field"><label>Scheduled date/time (optional)</label><input id="aqSchedAt" type="datetime-local" /></div>
       </div>
       <div class="row" style="justify-content:flex-end;margin-top:8px">
         <button class="btn" onclick="closeModal()">Cancel</button>
         <button class="btn primary" onclick="saveQueueItem()">Add to queue</button>
       </div>
     </div>`
  );
}

async function saveQueueItem() {
  const p = selectedPrinter();
  const schedAtRaw = document.getElementById("aqSchedAt").value;
  const schedIso = schedAtRaw ? new Date(schedAtRaw).toISOString() : "";
  await api("/api/queue", {
    method: "POST",
    body: JSON.stringify({
      printer_id: p.id,
      filename: document.getElementById("aqFile").value.trim(),
      material: document.getElementById("aqMat").value.trim(),
      nozzle_mm: Number(document.getElementById("aqNoz").value || 0.4),
      schedule_type: document.getElementById("aqSchedType").value,
      scheduled_at_iso: schedIso,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    }),
  });
  closeModal();
  await loadQueue();
  showToast("Added to queue (awaiting bed-clear & readiness confirmation)");
}

async function updateQueueConfirm(id, field, val) {
  await api(`/api/queue/${encodeURIComponent(id)}/update`, {
    method: "POST",
    body: JSON.stringify({ [field]: val ? 1 : 0 }),
  });
  await loadQueue();
}

async function toggleHoldQueue(id, curStatus) {
  const next = curStatus === "held" ? "ready_for_confirmation" : "held";
  await api(`/api/queue/${encodeURIComponent(id)}/update`, { method: "POST", body: JSON.stringify({ status: next }) });
  await loadQueue();
}

async function deleteQueueItem(id) {
  await api(`/api/queue/${encodeURIComponent(id)}`, { method: "DELETE" });
  await loadQueue();
}

async function moveQueueItem(id, delta) {
  const p = selectedPrinter();
  if (!p) return;
  const data = await api(`/api/queue?printer_id=${encodeURIComponent(p.id)}`);
  const ids = (data.items || []).map((i) => i.id);
  const idx = ids.indexOf(id);
  const target = idx + delta;
  if (idx < 0 || target < 0 || target >= ids.length) return;
  [ids[idx], ids[target]] = [ids[target], ids[idx]];
  await api("/api/queue/reorder", { method: "POST", body: JSON.stringify({ printer_id: p.id, ordered_ids: ids }) });
  await loadQueue();
}

async function dropQueueRow(targetId) {
  const srcId = STATE.dragQueueId;
  STATE.dragQueueId = null;
  if (!srcId || srcId === targetId) return;
  const p = selectedPrinter();
  if (!p) return;
  const data = await api(`/api/queue?printer_id=${encodeURIComponent(p.id)}`);
  const ids = (data.items || []).map((i) => i.id);
  const from = ids.indexOf(srcId), to = ids.indexOf(targetId);
  if (from < 0 || to < 0) return;
  ids.splice(to, 0, ids.splice(from, 1)[0]);
  await api("/api/queue/reorder", { method: "POST", body: JSON.stringify({ printer_id: p.id, ordered_ids: ids }) });
  await loadQueue();
}

async function dispatchQueueItem(id) {
  try {
    const check = await api(`/api/queue/${encodeURIComponent(id)}/validate`, { method: "POST", body: "{}" });
    if (!check.ok) {
      showToast(`Dispatch blocked: ${check.errors.join(" ")}`);
      return;
    }
    await api(`/api/queue/${encodeURIComponent(id)}/dispatch`, { method: "POST", body: "{}" });
    showToast("Queued job dispatched to printer");
    await loadQueue();
    await loadPrintersAndState();
  } catch (e) {
    showToast(`Dispatch failed: ${e.message}`);
  }
}

async function loadPrinterFiles() {
  const p = selectedPrinter();
  const tbody = document.getElementById("storageTableBody");
  if (!p) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted">Select a printer to browse storage.</td></tr>`;
    return;
  }
  try {
    const data = await api(`/api/printers/${encodeURIComponent(p.id)}/files`);
    const files = data.files || [];
    if (!files.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="muted">No .gcode files found in printer storage.</td></tr>`;
      return;
    }
    tbody.innerHTML = files
      .map(
        (f) => `<tr>
        <td><strong>${esc(f.path)}</strong></td>
        <td class="mono">${fmtBytes(f.size)}</td>
        <td class="mono muted">${f.modified ? new Date(f.modified * 1000).toLocaleString() : "—"}</td>
        <td>
          <div class="row" style="gap:4px">
            <button class="btn sm" onclick="openAddQueueModal('${esc(f.path)}')">Queue</button>
            <a class="btn sm" href="/api/printers/${encodeURIComponent(p.id)}/files/download?filename=${encodeURIComponent(f.path)}" download>Download</a>
            <button class="btn sm danger" onclick="confirmDeleteFile('${esc(f.path)}')">Delete</button>
          </div>
        </td>
      </tr>`
      )
      .join("");
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted">Storage unavailable: ${esc(e.message)}</td></tr>`;
  }
}

async function uploadSelectedFile(input) {
  const p = selectedPrinter();
  const file = input.files && input.files[0];
  input.value = "";
  if (!p || !file) return;
  const buf = await file.arrayBuffer();
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/files/upload`, {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content_base64: btoa(bin) }),
    });
    showToast(`Uploaded ${file.name}`);
    await loadPrinterFiles();
  } catch (e) {
    showToast(`Upload failed: ${e.message}`);
  }
}

function confirmDeleteFile(filename) {
  const p = selectedPrinter();
  openModal(
    "Confirm file deletion",
    `<div class="banner-warn">Delete <strong>${esc(filename)}</strong> from <strong>${esc(p.name)}</strong> storage?</div>
     <div class="row" style="justify-content:flex-end">
       <button class="btn" onclick="closeModal()">Cancel</button>
       <button class="btn danger" onclick="doDeleteFile('${esc(filename)}')">Confirm delete</button>
     </div>`
  );
}

async function doDeleteFile(filename) {
  const p = selectedPrinter();
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/files?filename=${encodeURIComponent(filename)}&confirmed=1`, { method: "DELETE" });
    closeModal();
    showToast(`Deleted ${filename}`);
    await loadPrinterFiles();
  } catch (e) {
    showToast(`Delete failed: ${e.message}`);
  }
}

// ==================== 5. HISTORY & COSTS ====================

async function loadAnalytics() {
  const days = document.getElementById("anDays").value;
  const scope = document.getElementById("anScope").value;
  const p = selectedPrinter();
  const qs = `days=${days}` + (scope === "selected" && p ? `&printer_id=${encodeURIComponent(p.id)}` : "");
  const data = await api(`/api/history/summary?${qs}`);

  document.getElementById("anSuccess").textContent = data.success_rate_pct != null ? `${data.success_rate_pct}%` : "—";
  document.getElementById("anSuccessDenom").textContent = `${data.completed} completed / ${data.completed + data.failed} decided`;
  document.getElementById("anTime").textContent = fmtDur(data.total_duration_s);
  document.getElementById("anEnergy").textContent = data.total_energy_kwh != null ? `${data.total_energy_kwh} kWh` : "Unavailable";
  document.getElementById("anCost").textContent = data.total_cost != null ? `${data.currency} ${data.total_cost.toFixed(2)}` : "—";
  document.getElementById("anFil").textContent = data.total_filament_g != null ? `${(data.total_filament_g / 1000).toFixed(2)} kg` : "—";
  document.getElementById("anJobCount").textContent = `${data.job_count} jobs`;

  drawEnergyChart(data.daily_energy || []);

  // Spools
  const spEl = document.getElementById("spoolsList");
  const spools = data.spools || [];
  spEl.innerHTML = spools.length
    ? spools
        .map(
          (s) => `<div class="row-between" style="padding:6px 0;border-bottom:1px solid var(--border)">
          <div><strong>${esc(s.name)}</strong> (${esc(s.material)}) ${s.low_warning ? '<span class="pill warn">Low spool</span>' : ""}
            <div class="card-sub mono">${Math.round(s.remaining_weight_g)} g / ${Math.round(s.initial_weight_g)} g · ${esc(s.currency)} ${s.cost_per_kg}/kg</div>
          </div>
          <div class="row" style="gap:4px">
            <button class="btn sm" onclick='openSpoolModal(${JSON.stringify(s)})'>Edit</button>
            <button class="btn sm danger" onclick="deleteSpool('${esc(s.id)}')">Del</button>
          </div>
        </div>`
        )
        .join("")
    : `<div class="muted">No spools tracked yet.</div>`;

  // History table
  const tbody = document.getElementById("historyTableBody");
  const jobs = data.jobs || [];
  tbody.innerHTML = jobs.length
    ? jobs
        .map(
          (j) => `<tr>
          <td><strong>${esc(j.filename)}</strong><div class="card-sub mono">${esc((j.started_at || "").slice(0, 16).replace("T", " "))}</div></td>
          <td><span class="pill ${j.result === "completed" ? "ok" : j.result === "failed" ? "danger" : ""}">${esc(j.result)}</span></td>
          <td class="mono">${fmtDur(j.duration_s)}</td>
          <td class="mono">${j.filament_used_g != null ? `${j.filament_used_g} g (${j.filament_source})` : "Unknown"}</td>
          <td class="mono">${j.energy_kwh != null ? `${j.energy_kwh} kWh (${j.energy_source})` : "Unavailable"}</td>
          <td class="mono">${j.cost_total != null ? `${j.currency} ${Number(j.cost_total).toFixed(2)}` : "—"}</td>
          <td><button class="btn sm" onclick='showJobDetail(${JSON.stringify(j)})'>Details</button></td>
        </tr>`
        )
        .join("")
    : `<tr><td colspan="7" class="muted">No print history recorded yet.</td></tr>`;
}

function drawEnergyChart(days) {
  const cv = document.getElementById("energyChart");
  if (!cv) return;
  const ctx = cv.getContext("2d");
  const W = cv.width, H = cv.height;
  const style = getComputedStyle(document.documentElement);
  ctx.fillStyle = style.getPropertyValue("--bg").trim() || "#151619";
  ctx.fillRect(0, 0, W, H);
  if (!days.length) return;
  const maxV = Math.max(0.5, ...days.map((d) => d.kwh || 0));
  const barW = Math.floor((W - 40) / days.length) - 12;
  ctx.font = "11px Consolas, monospace";
  ctx.textAlign = "center";
  days.forEach((d, i) => {
    const x = 24 + i * (barW + 12);
    const bh = Math.round(((d.kwh || 0) / maxV) * (H - 46));
    const y = H - 24 - bh;
    ctx.fillStyle = style.getPropertyValue("--primary").trim() || "#D1D5DB";
    ctx.fillRect(x, y, barW, Math.max(2, bh));
    ctx.fillStyle = style.getPropertyValue("--muted").trim() || "#9CA3AF";
    ctx.fillText(d.date.slice(5), x + barW / 2, H - 8);
    ctx.fillText(String(d.kwh), x + barW / 2, Math.max(12, y - 4));
  });
}

function showJobDetail(j) {
  openModal(
    `Job details — ${j.filename}`,
    `<pre class="console-box" style="height:260px">${esc(JSON.stringify(j, null, 2))}</pre>`
  );
}

async function syncMoonrakerHistory() {
  const p = selectedPrinter();
  if (!p) return showToast("Select a printer first.");
  try {
    const res = await api(`/api/printers/${encodeURIComponent(p.id)}/history/sync`, { method: "POST", body: "{}" });
    showToast(`Synced ${res.synced} jobs (deduplicated)`);
    await loadAnalytics();
  } catch (e) {
    showToast(`Sync failed: ${e.message}`);
  }
}

async function saveCostSettings() {
  await api("/api/settings", {
    method: "POST",
    body: JSON.stringify({
      currency: document.getElementById("setCurrency").value.trim() || "USD",
      kwh_rate: Number(document.getElementById("setKwhRate").value || 0.15),
      estimated_printer_watts: Number(document.getElementById("setWatts").value || 180),
    }),
  });
  await loadAnalytics();
  showToast("Tariff & power estimate updated");
}

function openSpoolModal(existing = null) {
  const p = selectedPrinter();
  openModal(
    existing ? "Edit spool / manual correction" : "Add filament spool",
    `<div class="col">
       <div class="field"><label>Spool name</label><input id="spName" type="text" value="${esc(existing ? existing.name : "")}" placeholder="e.g. PLA-CF Black" /></div>
       <div class="row">
         <div class="field"><label>Material</label><input id="spMat" type="text" value="${esc(existing ? existing.material : "PLA")}" /></div>
         <div class="field"><label>Cost per kg</label><input id="spCost" type="number" step="0.5" value="${existing ? existing.cost_per_kg : 22}" /></div>
       </div>
       <div class="row">
         <div class="field"><label>Initial weight (g)</label><input id="spInit" type="number" value="${existing ? existing.initial_weight_g : 1000}" /></div>
         <div class="field"><label>Remaining weight (g)</label><input id="spRem" type="number" value="${existing ? existing.remaining_weight_g : 1000}" /></div>
         <div class="field"><label>Low warning (g)</label><input id="spLow" type="number" value="${existing ? existing.low_threshold_g : 150}" /></div>
       </div>
       <div class="row" style="justify-content:flex-end;margin-top:8px">
         <button class="btn" onclick="closeModal()">Cancel</button>
         <button class="btn primary" onclick="saveSpool('${esc(existing ? existing.id : "")}','${esc(p ? p.id : "")}')">Save spool</button>
       </div>
     </div>`
  );
}

async function saveSpool(id, printerId) {
  await api("/api/spools", {
    method: "POST",
    body: JSON.stringify({
      id: id || undefined,
      name: document.getElementById("spName").value.trim(),
      material: document.getElementById("spMat").value.trim(),
      cost_per_kg: Number(document.getElementById("spCost").value || 22),
      initial_weight_g: Number(document.getElementById("spInit").value || 1000),
      remaining_weight_g: Number(document.getElementById("spRem").value || 1000),
      low_threshold_g: Number(document.getElementById("spLow").value || 150),
      printer_id: printerId,
    }),
  });
  closeModal();
  await loadAnalytics();
  showToast("Spool saved");
}

async function deleteSpool(id) {
  await api(`/api/spools/${encodeURIComponent(id)}`, { method: "DELETE" });
  await loadAnalytics();
}

// ==================== 6. MAINTENANCE ====================

async function loadMaintenance() {
  const p = selectedPrinter();
  if (!p) return;
  const data = await api(`/api/printers/${encodeURIComponent(p.id)}/maintenance`);
  const comps = data.components || [];
  const logs = data.logs || [];
  const dueCount = comps.filter((c) => c.due).length;
  const maxLife = comps.length ? Math.max(...comps.map((c) => Number(c.lifetime_hours || 0))) : 0;

  document.getElementById("mtPrinterHrs").textContent = `${maxLife.toFixed(1)} h`;
  document.getElementById("mtCompCount").textContent = String(comps.length);
  document.getElementById("mtDueCount").textContent = String(dueCount);
  document.getElementById("mtLogCount").textContent = String(logs.length);
  document.getElementById("navMaintBadge").textContent = String(dueCount);

  const el = document.getElementById("maintComponentsList");
  el.innerHTML = comps.length
    ? comps
        .map(
          (c) => `<div style="padding:8px 0;border-bottom:1px solid var(--border)">
          <div class="row-between">
            <div>
              <strong>${esc(c.name)}</strong> <span class="pill">${esc(c.category)}</span> <span class="pill">${esc(c.hours_source)}</span>
              ${c.due ? '<span class="pill warn">Due</span>' : ""}
              ${c.snoozed ? '<span class="pill">Snoozed</span>' : ""}
              <div class="card-sub mono">${Number(c.hours_used).toFixed(1)} h / ${Number(c.interval_hours).toFixed(0)} h interval · Lifetime: ${Number(c.lifetime_hours).toFixed(1)} h</div>
            </div>
            <div class="row" style="gap:4px">
              <button class="btn sm" onclick="logMaintenance('${esc(c.id)}','inspection',false)">Log check</button>
              <button class="btn sm" onclick="snoozeMaintenance('${esc(c.id)}')">Snooze 7d</button>
              <button class="btn sm danger" onclick="confirmResetMaint('${esc(c.id)}','${esc(c.name)}')">Reset counter</button>
            </div>
          </div>
          <div class="prog-bar" style="margin:6px 0 0"><div class="prog-fill" style="width:${Math.min(100, c.usage_pct)}%;background:${c.due ? "var(--warn)" : "var(--primary)"}"></div></div>
        </div>`
        )
        .join("")
    : `<div class="muted">No maintenance components tracked yet. Add your nozzle, extruder, belts, or rails with your preferred service intervals.</div>`;

  const lb = document.getElementById("maintLogsBody");
  lb.innerHTML = logs.length
    ? logs
        .map(
          (l) => `<tr><td class="mono">${esc(l.created_at.slice(0, 16).replace("T", " "))}</td><td>${esc(l.action)}</td><td class="mono">${Number(l.hours_at_service).toFixed(1)} h</td><td>${esc(l.notes)}</td></tr>`
        )
        .join("")
    : `<tr><td colspan="4" class="muted">No service records yet.</td></tr>`;
}

function openMaintenanceModal() {
  const p = selectedPrinter();
  if (!p) return showToast("Select a printer first.");
  openModal(
    "Add maintenance component",
    `<div class="col">
       <div class="field"><label>Component name</label><input id="mtName" type="text" placeholder="e.g. Hardened 0.4mm Nozzle" /></div>
       <div class="row">
         <div class="field"><label>Category</label>
           <select id="mtCat"><option value="nozzle">Nozzle</option><option value="extruder">Extruder</option><option value="belts">Belts</option><option value="rails">Rails</option><option value="custom">Custom</option></select>
         </div>
         <div class="field"><label>Service interval (hours)</label><input id="mtInt" type="number" min="1" value="300" /></div>
         <div class="field"><label>Initial hours</label><input id="mtInit" type="number" min="0" step="0.5" value="0" /></div>
       </div>
       <div class="row" style="justify-content:flex-end;margin-top:8px">
         <button class="btn" onclick="closeModal()">Cancel</button>
         <button class="btn primary" onclick="saveMaintenanceComp()">Add component</button>
       </div>
     </div>`
  );
}

async function saveMaintenanceComp() {
  const p = selectedPrinter();
  await api(`/api/printers/${encodeURIComponent(p.id)}/maintenance`, {
    method: "POST",
    body: JSON.stringify({
      name: document.getElementById("mtName").value.trim(),
      category: document.getElementById("mtCat").value,
      interval_hours: Number(document.getElementById("mtInt").value || 300),
      hours_used: Number(document.getElementById("mtInit").value || 0),
    }),
  });
  closeModal();
  await loadMaintenance();
}

async function logMaintenance(compId, action, reset) {
  await api(`/api/maintenance/${encodeURIComponent(compId)}/log`, {
    method: "POST",
    body: JSON.stringify({ action, reset_counter: reset, confirmed: reset, notes: "Logged from Device Plus" }),
  });
  showToast(reset ? "Counter reset (lifetime hours preserved)" : "Inspection logged");
  await loadMaintenance();
}

function confirmResetMaint(compId, name) {
  openModal(
    "Confirm counter reset",
    `<p>Reset service counter for <strong>${esc(name)}</strong> to 0.0 h? Lifetime hours will be preserved.</p>
     <div class="row" style="justify-content:flex-end">
       <button class="btn" onclick="closeModal()">Cancel</button>
       <button class="btn danger" onclick="closeModal();logMaintenance('${esc(compId)}','replacement',true)">Confirm reset</button>
     </div>`
  );
}

async function snoozeMaintenance(compId) {
  const p = selectedPrinter();
  const data = await api(`/api/printers/${encodeURIComponent(p.id)}/maintenance`);
  const c = (data.components || []).find((x) => x.id === compId);
  if (!c) return;
  const until = new Date(Date.now() + 7 * 86400000).toISOString();
  await api(`/api/printers/${encodeURIComponent(p.id)}/maintenance`, {
    method: "POST",
    body: JSON.stringify({ id: compId, name: c.name, snoozed_until_iso: until }),
  });
  showToast("Reminder snoozed for 7 days");
  await loadMaintenance();
}

// ==================== 7. AUTOMATION ====================

async function loadAutomation() {
  const p = selectedPrinter();
  if (!p) return;
  const data = await api(`/api/printers/${encodeURIComponent(p.id)}/automation`);
  const c = data.config || {};
  const cr = data.credentials || {};
  document.getElementById("autoTgEnabled").checked = !!c.telegram_enabled;
  document.getElementById("autoTgChat").value = c.telegram_chat_id || "";
  document.getElementById("autoTgState").textContent = cr.has_telegram_token ? "Token stored securely (DPAPI)" : "No token stored";
  document.getElementById("autoDcEnabled").checked = !!c.discord_enabled;
  document.getElementById("autoDcState").textContent = cr.has_discord_webhook ? "Webhook stored securely (DPAPI)" : "No webhook stored";
  document.getElementById("autoEvtComplete").checked = !!c.notify_print_complete;
  document.getElementById("autoEvtFailure").checked = !!c.notify_print_failure;
  document.getElementById("autoEvtSnap").checked = !!c.notify_include_snapshot;
  document.getElementById("autoEvtMaint").checked = !!c.notify_maintenance;
  document.getElementById("autoEvtWeekly").checked = !!c.notify_weekly_report;
  document.getElementById("autoCoolEnabled").checked = !!c.post_print_cooling_enabled;
  document.getElementById("autoShutEnabled").checked = !!c.post_print_shutdown_enabled;
  document.getElementById("autoPowerDev").value = c.shutdown_power_device || "";
  document.getElementById("autoSafeExt").value = c.shutdown_safe_extruder_c ?? 50;
  document.getElementById("autoSafeBed").value = c.shutdown_safe_bed_c ?? 45;
  document.getElementById("autoCountdown").value = c.shutdown_countdown_s ?? 60;

  const il = data.shutdown_interlocks || {};
  const cd = data.shutdown_countdown;
  const box = document.getElementById("shutdownInterlockBox");
  box.className = il.allowed ? "banner-info" : "banner-warn";
  box.textContent = cd
    ? `Shutdown countdown active (${cd.remaining_s}s remaining on '${cd.power_device}') — Click Cancel to abort.`
    : il.allowed
    ? `All shutdown interlocks satisfied (device: ${il.power_device}).`
    : `Shutdown blocked: ${(il.reasons || []).join(" · ")}`;

  const db = document.getElementById("deliveriesBody");
  const deliv = data.deliveries || [];
  db.innerHTML = deliv.length
    ? deliv
        .map(
          (d) => `<tr><td class="mono">${esc(d.created_at.slice(0, 16).replace("T", " "))}</td><td>${esc(d.channel)}</td><td><span class="pill ${d.status === "sent" ? "ok" : "danger"}">${esc(d.status)}</span></td><td class="mono">${d.attempts}</td><td class="muted">${esc(d.last_error)}</td></tr>`
        )
        .join("")
    : `<tr><td colspan="5" class="muted">No deliveries yet.</td></tr>`;
}

async function saveAutomation(includeSecrets = false) {
  const p = selectedPrinter();
  if (!p) return;
  const payload = {
    telegram_enabled: document.getElementById("autoTgEnabled").checked,
    telegram_chat_id: document.getElementById("autoTgChat").value.trim(),
    discord_enabled: document.getElementById("autoDcEnabled").checked,
    notify_print_complete: document.getElementById("autoEvtComplete").checked,
    notify_print_failure: document.getElementById("autoEvtFailure").checked,
    notify_include_snapshot: document.getElementById("autoEvtSnap").checked,
    notify_maintenance: document.getElementById("autoEvtMaint").checked,
    notify_weekly_report: document.getElementById("autoEvtWeekly").checked,
    post_print_cooling_enabled: document.getElementById("autoCoolEnabled").checked,
    post_print_shutdown_enabled: document.getElementById("autoShutEnabled").checked,
    shutdown_power_device: document.getElementById("autoPowerDev").value.trim(),
    shutdown_safe_extruder_c: Number(document.getElementById("autoSafeExt").value || 50),
    shutdown_safe_bed_c: Number(document.getElementById("autoSafeBed").value || 45),
    shutdown_countdown_s: Number(document.getElementById("autoCountdown").value || 60),
  };
  if (includeSecrets) {
    const tk = document.getElementById("autoTgToken").value.trim();
    const wh = document.getElementById("autoDcWebhook").value.trim();
    if (tk) payload.telegram_token = tk;
    if (wh) payload.discord_webhook = wh;
    document.getElementById("autoTgToken").value = "";
    document.getElementById("autoDcWebhook").value = "";
  }
  await api(`/api/printers/${encodeURIComponent(p.id)}/automation`, { method: "POST", body: JSON.stringify(payload) });
  await loadAutomation();
  showToast("Automation settings saved");
}

function sendOptInTestNotification() {
  const p = selectedPrinter();
  if (!p) return;
  openModal(
    "Confirm opt-in test notification",
    `<p>Send a live test notification to the enabled Telegram/Discord channel(s) configured for <strong>${esc(p.name)}</strong>?</p>
     <div class="row" style="justify-content:flex-end">
       <button class="btn" onclick="closeModal()">Cancel</button>
       <button class="btn primary" onclick="doSendTestNotif()">Send test alert</button>
     </div>`
  );
}

async function doSendTestNotif() {
  const p = selectedPrinter();
  try {
    const res = await api(`/api/printers/${encodeURIComponent(p.id)}/automation/test-notification`, {
      method: "POST",
      body: JSON.stringify({ explicit_consent: true }),
    });
    closeModal();
    showToast(`Test result: ${JSON.stringify(res.results)}`);
    await loadAutomation();
  } catch (e) {
    showToast(`Test failed: ${e.message}`);
  }
}

async function startShutdownCountdown() {
  const p = selectedPrinter();
  if (!p) return;
  const res = await api(`/api/printers/${encodeURIComponent(p.id)}/automation/shutdown/countdown`, { method: "POST", body: "{}" });
  showToast(res.started ? "Shutdown countdown started" : "Shutdown refused by interlocks");
  await loadAutomation();
}

async function cancelShutdownCountdown() {
  const p = selectedPrinter();
  if (!p) return;
  await api(`/api/printers/${encodeURIComponent(p.id)}/automation/shutdown/cancel`, { method: "POST", body: "{}" });
  showToast("Shutdown countdown cancelled");
  await loadAutomation();
}

// ==================== 8. MACROS & CONSOLE ====================

async function loadMacros() {
  const p = selectedPrinter();
  if (!p) return;
  const data = await api(`/api/printers/${encodeURIComponent(p.id)}/macros`);
  const disc = data.discovered || [];
  const custom = data.custom || [];
  document.getElementById("discoveredMacrosLine").textContent = disc.length
    ? `Discovered Klipper macros (${disc.length}): ${disc.slice(0, 20).join(", ")}${disc.length > 20 ? "…" : ""}`
    : "Discovered Klipper macros: none (connect printer to discover)";

  const row = document.getElementById("macroButtonsRow");
  row.innerHTML = custom.length
    ? custom
        .map(
          (m) => `<button class="btn" onclick='previewAndRunMacro(${JSON.stringify(m)})'>${m.favorite ? "★ " : ""}${esc(m.name)}</button>`
        )
        .join("")
    : `<span class="muted">Add custom buttons mapped to your printer's Klipper macros.</span>`;

  const tb = document.getElementById("macrosConfigBody");
  tb.innerHTML = custom.length
    ? custom
        .map(
          (m) => `<tr>
          <td><strong>${esc(m.name)}</strong></td>
          <td class="mono">${esc(m.gcode_template)}</td>
          <td>${m.requires_confirm ? "Yes" : "No"}</td>
          <td>
            <button class="btn sm" onclick='openMacroModal(${JSON.stringify(m)})'>Edit</button>
            <button class="btn sm danger" onclick="deleteMacro('${esc(m.id)}')">Remove</button>
          </td>
        </tr>`
        )
        .join("")
    : `<tr><td colspan="4" class="muted">No custom macro buttons configured.</td></tr>`;
}

function openMacroModal(existing = null) {
  const p = selectedPrinter();
  if (!p) return showToast("Select a printer first.");
  openModal(
    existing ? "Edit macro button" : "Add macro button",
    `<div class="col">
       <div class="field"><label>Button name</label><input id="mcName" type="text" value="${esc(existing ? existing.name : "")}" placeholder="e.g. Clean nozzle" /></div>
       <div class="field"><label>Klipper G-code template (optional {PARAM} placeholders)</label><input id="mcTpl" type="text" value="${esc(existing ? existing.gcode_template : "")}" placeholder="e.g. CLEAN_NOZZLE TEMP={TEMP}" /></div>
       <div class="row">
         <label><input type="checkbox" id="mcFav" ${existing && existing.favorite ? "checked" : ""} /> Favorite</label>
         <label><input type="checkbox" id="mcConf" ${!existing || existing.requires_confirm ? "checked" : ""} /> Require confirmation</label>
       </div>
       <div class="row" style="justify-content:flex-end;margin-top:8px">
         <button class="btn" onclick="closeModal()">Cancel</button>
         <button class="btn primary" onclick="saveMacro('${esc(existing ? existing.id : "")}')">Save button</button>
       </div>
     </div>`
  );
}

async function saveMacro(id) {
  const p = selectedPrinter();
  await api(`/api/printers/${encodeURIComponent(p.id)}/macros`, {
    method: "POST",
    body: JSON.stringify({
      id: id || undefined,
      name: document.getElementById("mcName").value.trim(),
      gcode_template: document.getElementById("mcTpl").value.trim(),
      favorite: document.getElementById("mcFav").checked,
      requires_confirm: document.getElementById("mcConf").checked,
    }),
  });
  closeModal();
  await loadMacros();
}

async function deleteMacro(id) {
  await api(`/api/macros/${encodeURIComponent(id)}`, { method: "DELETE" });
  await loadMacros();
}

function previewAndRunMacro(m) {
  const p = selectedPrinter();
  const placeholders = [...new Set((m.gcode_template.match(/\{([A-Za-z0-9_]+)\}/g) || []).map((s) => s.slice(1, -1)))];
  const fieldsHtml = placeholders
    .map((k) => `<div class="field"><label>${esc(k)}</label><input id="mp_${esc(k)}" type="text" /></div>`)
    .join("");
  openModal(
    `Execute macro — ${m.name}`,
    `<div class="col">
       <div class="card-sub">Target printer: <strong>${esc(p.name)}</strong></div>
       <pre class="console-box" style="height:64px">${esc(m.gcode_template)}</pre>
       ${fieldsHtml}
       <div class="row" style="justify-content:flex-end;margin-top:8px">
         <button class="btn" onclick="closeModal()">Cancel</button>
         <button class="btn primary" onclick='doExecuteMacro(${JSON.stringify(m)},${JSON.stringify(placeholders)})'>Confirm &amp; execute</button>
       </div>
     </div>`
  );
}

async function doExecuteMacro(m, placeholders) {
  const p = selectedPrinter();
  const params = {};
  placeholders.forEach((k) => (params[k] = document.getElementById(`mp_${k}`).value));
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/macros/execute`, {
      method: "POST",
      body: JSON.stringify({ gcode_template: m.gcode_template, params, requires_confirm: m.requires_confirm, confirmed: true }),
    });
    closeModal();
    showToast(`Executed ${m.name}`);
    await loadConsole();
  } catch (e) {
    showToast(`Macro failed: ${e.message}`);
  }
}

async function loadConsole() {
  const p = selectedPrinter();
  const box = document.getElementById("consoleBox");
  if (!p) {
    box.textContent = "Select a printer to view console output.";
    return;
  }
  const filt = document.getElementById("consoleFilter").value.trim();
  const data = await api(`/api/printers/${encodeURIComponent(p.id)}/console?filter=${encodeURIComponent(filt)}`);
  const lines = data.lines || [];
  box.innerHTML = lines.length
    ? lines
        .map((ln) => `<div class="console-line ${esc(ln.dir)}">[${esc(ln.ts.slice(11, 19))}] ${esc(ln.text)}</div>`)
        .join("")
    : `<div class="muted">No console output yet.</div>`;
  box.scrollTop = box.scrollHeight;
}

async function sendConsoleCommand() {
  const p = selectedPrinter();
  const inp = document.getElementById("consoleInput");
  const cmd = inp.value.trim();
  if (!p || !cmd) return;
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/console/send`, {
      method: "POST",
      body: JSON.stringify({ command: cmd, confirmed: false }),
    });
    inp.value = "";
    await loadConsole();
  } catch (e) {
    if (String(e.message).includes("confirmation")) {
      openModal(
        "Confirm consequential G-code command",
        `<div class="banner-warn">Send <code>${esc(cmd)}</code> to <strong>${esc(p.name)}</strong>?</div>
         <div class="row" style="justify-content:flex-end">
           <button class="btn" onclick="closeModal()">Cancel</button>
           <button class="btn danger" onclick="confirmConsoleSend('${esc(cmd)}')">Confirm send</button>
         </div>`
      );
    } else {
      showToast(`Command blocked: ${e.message}`);
    }
  }
}

async function confirmConsoleSend(cmd) {
  const p = selectedPrinter();
  try {
    await api(`/api/printers/${encodeURIComponent(p.id)}/console/send`, {
      method: "POST",
      body: JSON.stringify({ command: cmd, confirmed: true }),
    });
    closeModal();
    document.getElementById("consoleInput").value = "";
    await loadConsole();
  } catch (e) {
    showToast(`Failed: ${e.message}`);
  }
}

async function clearConsole() {
  const p = selectedPrinter();
  if (!p) return;
  await api(`/api/printers/${encodeURIComponent(p.id)}/console/clear`, { method: "POST", body: "{}" });
  await loadConsole();
}

function copyConsole() {
  const txt = document.getElementById("consoleBox").innerText;
  navigator.clipboard?.writeText(txt).then(() => showToast("Console copied")).catch(() => showToast("Copy failed"));
}

function exportConsole() {
  const p = selectedPrinter();
  if (!p) return;
  window.open(`/api/printers/${encodeURIComponent(p.id)}/console?export=1`, "_blank");
}

function openAlertsModal() {
  const items = STATE.alerts || [];
  openModal(
    "Active alerts",
    items.length
      ? items
          .map(
            (a) => `<div class="row-between" style="padding:6px 0;border-bottom:1px solid var(--border)">
            <div><strong>${esc(a.label)}</strong> (${Math.round(a.confidence * 100)}%)<div class="card-sub">${esc(a.timestamp)}</div></div>
            <button class="btn sm" onclick="ackAiEvent('${esc(a.id)}');closeModal()">Dismiss</button>
          </div>`
          )
          .join("")
      : `<div class="muted">No unacknowledged alerts.</div>`
  );
}

// ==================== BOOTSTRAP ====================
(async function init() {
  initToolpathInteraction();
  await loadSettings().catch(() => {});
  const qp = new URLSearchParams(window.location.search);
  const reqTheme = qp.get("theme");
  if (reqTheme === "light" || reqTheme === "dark") {
    document.documentElement.setAttribute("data-theme", reqTheme);
    const tb = document.getElementById("themeToggleBtn");
    if (tb) tb.textContent = reqTheme === "dark" ? "Light mode" : "Dark mode";
  }
  await loadPrintersAndState();
  await loadQueue().catch(() => {});
  const reqSec = qp.get("section");
  if (reqSec && SECTION_TITLES[reqSec]) {
    switchSection(reqSec);
  }
  if (STATE.selectedId) {
    refreshCamera("ov");
    loadAiEvents().catch(() => {});
  }
  setInterval(() => {
    loadPrintersAndState();
    if (STATE.activeSection === "macros") loadConsole().catch(() => {});
  }, 3000);
})();
