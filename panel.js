"use strict";

const BASE = location.origin;
const EL = (id) => document.getElementById(id);
const QS = (sel, ctx) => (ctx || document).querySelector(sel);
const QSA = (sel, ctx) => (ctx || document).querySelectorAll(sel);

const STATE = {
  entries: [],
  chips: {},
  connected: false,
  pollAfter: 0,
  offlineMode: false,
  replayIdx: 0,
  replayPlaying: false,
  replayTimer: null,
  replaySpeed: 1,
  imgBase: "",
  offlineFiles: {},
  offlineSnapshot: null,
  wires: {},
  zoom: 1,
  panX: 0,
  panY: 0,
  _draggingWire: null,
  _polling: false,
  _pollDirty: false,
  chipTypes: [],
  portTypes: [],
  chipRegistry: {},
  nextChipNum: 1,
  subcircuitStack: [],  // [{parentChipId, label}]
};

const DOM = {};

// ---------------------------------------------------------------------------
// Toast
// ---------------------------------------------------------------------------
let _toastTimer = null;
function showToast(msg) {
  const t = EL("toast");
  t.textContent = msg;
  t.classList.add("show");
  if (_toastTimer) clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => t.classList.remove("show"), 4000);
}

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------
function init() {
  DOM.chipLayer = EL("chip-layer");
  DOM.traceBody = EL("trace-body");
  DOM.cdot = EL("cdot");
  DOM.entryCount = EL("entry-count");
  DOM.scrubber = EL("scrubber");
  DOM.speedLabel = EL("speed-label");
  DOM.imgOverlay = EL("img-overlay");
  DOM.imgOverlayImg = EL("img-overlay-img");
  DOM.fileInput = EL("file-input");
  DOM.runPicker = EL("run-picker");
  DOM.arrows = EL("arrows");
  DOM.breadcrumb = EL("breadcrumb");

  DOM.arrows.innerHTML = '<defs><marker id="ah" markerWidth="6" markerHeight="4" refX="6" refY="2" orient="auto"><path d="M0,0 L6,2 L0,4Z"/></marker></defs>';

  EL("btn-load").addEventListener("click", () => DOM.fileInput.click());
  DOM.fileInput.addEventListener("change", onFolderSelect);
  DOM.runPicker.addEventListener("change", onRunPick);
  EL("btn-dump").addEventListener("click", dumpLog);
  EL("btn-prev").addEventListener("click", replayPrev);
  EL("btn-play").addEventListener("click", replayToggle);
  EL("btn-next").addEventListener("click", replayNext);
  EL("btn-slower").addEventListener("click", () => replaySetSpeed(STATE.replaySpeed * 0.5));
  EL("btn-faster").addEventListener("click", () => replaySetSpeed(STATE.replaySpeed * 2));
  DOM.scrubber.addEventListener("input", onScrub);
  DOM.imgOverlay.addEventListener("click", () => { DOM.imgOverlay.style.display = "none"; });

  EL("btn-add-chip").addEventListener("click", openChipDialog);
  EL("btn-run").addEventListener("click", toggleRun);
  EL("btn-save-circuit").addEventListener("click", openSaveDialog);
  EL("btn-load-circuit").addEventListener("click", () => openCircuitBrowser("circuits"));
  EL("btn-templates").addEventListener("click", () => openCircuitBrowser("templates"));

  EL("dlg-ok").addEventListener("click", createChipFromDialog);
  EL("dlg-cancel").addEventListener("click", () => { EL("chip-dialog").style.display = "none"; });
  EL("dlg-add-port").addEventListener("click", () => addPortRow(EL("dlg-ports")));

  EL("edit-ok").addEventListener("click", saveEditChip);
  EL("edit-cancel").addEventListener("click", () => { EL("edit-chip-dialog").style.display = "none"; });
  EL("edit-add-port").addEventListener("click", () => addPortRow(EL("edit-ports")));

  EL("save-ok").addEventListener("click", doSaveCircuit);
  EL("save-cancel").addEventListener("click", () => { EL("save-dialog").style.display = "none"; });
  EL("circuit-dlg-close").addEventListener("click", () => { EL("circuit-dialog").style.display = "none"; });

  initZoomPan();
  initDivider();
  fetchMeta();
  connectSSE();
}

// ---------------------------------------------------------------------------
// Metadata fetch -- registry driven
// ---------------------------------------------------------------------------
function fetchMeta() {
  fetch(BASE + "/chip_types").then(r => r.json()).then(d => {
    STATE.chipTypes = d.chip_types || [];
    STATE.portTypes = d.port_types || [];
    STATE.chipRegistry = d.chip_registry || {};
    populateTypeSelect(EL("dlg-chip-type"));
    populateTypeSelect(EL("edit-chip-type"));
  }).catch(() => {});
}

function populateTypeSelect(sel) {
  sel.innerHTML = "";
  for (const t of STATE.chipTypes) {
    const o = document.createElement("option");
    o.value = t; o.textContent = t;
    sel.appendChild(o);
  }
}

// ---------------------------------------------------------------------------
// Zoom / Pan
// ---------------------------------------------------------------------------
function applyTransform() {
  DOM.chipLayer.style.transform = "translate(" + STATE.panX + "px," + STATE.panY + "px) scale(" + STATE.zoom + ")";
}

function initZoomPan() {
  const container = DOM.chipLayer.parentElement;
  let panning = false, startMX = 0, startMY = 0, startPX = 0, startPY = 0;
  container.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = container.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const wx = (mx - STATE.panX) / STATE.zoom, wy = (my - STATE.panY) / STATE.zoom;
    STATE.zoom = Math.max(0.15, Math.min(3, STATE.zoom * (e.deltaY < 0 ? 1.1 : 0.9)));
    STATE.panX = mx - wx * STATE.zoom;
    STATE.panY = my - wy * STATE.zoom;
    applyTransform(); redrawArrows();
  }, { passive: false });
  container.addEventListener("mousedown", (e) => {
    if (e.target !== container && e.target !== DOM.chipLayer && e.target !== DOM.arrows) return;
    panning = true; startMX = e.clientX; startMY = e.clientY;
    startPX = STATE.panX; startPY = STATE.panY;
    container.style.cursor = "grabbing"; e.preventDefault();
  });
  document.addEventListener("mousemove", (e) => {
    if (!panning) return;
    STATE.panX = startPX + (e.clientX - startMX);
    STATE.panY = startPY + (e.clientY - startMY);
    applyTransform(); redrawArrows();
  });
  document.addEventListener("mouseup", () => { if (panning) { panning = false; DOM.chipLayer.parentElement.style.cursor = ""; } });
}

// ---------------------------------------------------------------------------
// Divider
// ---------------------------------------------------------------------------
function initDivider() {
  const divider = EL("divider"), trace = EL("trace");
  let dragging = false, startX = 0, startW = 0;
  divider.addEventListener("mousedown", (e) => {
    dragging = true; startX = e.clientX; startW = trace.offsetWidth;
    divider.classList.add("dragging"); document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none"; e.preventDefault();
  });
  document.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    trace.style.width = Math.max(120, Math.min(window.innerWidth * 0.6, startW + startX - e.clientX)) + "px";
    redrawArrows();
  });
  document.addEventListener("mouseup", () => {
    if (!dragging) return; dragging = false;
    divider.classList.remove("dragging"); document.body.style.cursor = ""; document.body.style.userSelect = "";
  });
}


// ---------------------------------------------------------------------------
// SSE + polling
// ---------------------------------------------------------------------------
function connectSSE() {
  const es = new EventSource(BASE + "/events");
  es.addEventListener("connected", () => { STATE.connected = true; DOM.cdot.classList.add("live"); fetchReady(); });
  es.addEventListener("update", () => pollLogs());
  es.onerror = () => { STATE.connected = false; DOM.cdot.classList.remove("live"); };
}

function fetchReady() {
  fetch(BASE + "/ready").then(r => r.json()).then(d => {
    STATE.imgBase = BASE + "/images/";
    pollLogs();
    loadCircuitState();
  }).catch(() => {});
}

function loadCircuitState() {
  fetch(BASE + "/circuit").then(r => r.json()).then(d => {
    if (d.chips && Object.keys(d.chips).length > 0) rebuildFromCircuit(d);
  }).catch(() => {});
}

function rebuildFromCircuit(d) {
  for (const c of Object.values(STATE.chips)) c.remove();
  STATE.chips = {};
  STATE.wires = {};
  for (const [cid, cd] of Object.entries(d.chips || {})) {
    const ports = Object.values(cd.ports || {});
    buildChipElement(cid, cd.chip_type, cd.label, cd.x || 0, cd.y || 0, ports, cd.config || {}, cd.state || {}, cd);
  }
  for (const [wid, wd] of Object.entries(d.wires || {})) {
    STATE.wires[wid] = wd;
  }
  redrawArrows();
}

function pollLogs() {
  if (STATE.offlineMode) return;
  if (STATE._polling) { STATE._pollDirty = true; return; }
  STATE._polling = true;
  fetch(BASE + "/logs?after=" + STATE.pollAfter).then(r => r.json()).then(d => {
    if (d.lines && d.lines.length > 0) {
      for (const entry of d.lines) processEntry(entry);
      STATE.pollAfter = d.total || (STATE.pollAfter + d.lines.length);
    }
  }).catch(() => {}).finally(() => {
    STATE._polling = false;
    if (STATE._pollDirty) { STATE._pollDirty = false; pollLogs(); }
  });
}

// ---------------------------------------------------------------------------
// Entry processing
// ---------------------------------------------------------------------------
function processEntry(entry) {
  STATE.entries.push(entry);
  addTraceRow(entry, STATE.entries.length - 1);
  updateChipsFromEvent(entry);
  DOM.entryCount.textContent = STATE.entries.length + " entries";
  DOM.scrubber.max = Math.max(0, STATE.entries.length - 1);
  DOM.scrubber.value = STATE.entries.length - 1;
}

function fmtTs(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("en-GB", { hour12: false }) + "." + String(d.getMilliseconds()).padStart(3, "0");
}

function esc(s) {
  const d = document.createElement("div");
  d.textContent = s;
  return d.innerHTML;
}

function addTraceRow(entry, idx) {
  const row = document.createElement("div");
  row.className = "tr" + (entry.error ? " err" : "");
  row.dataset.idx = idx;
  const chipId = entry.chip_id || "";
  let html = '<span class="tr-t">' + fmtTs(entry.ts) + "</span>";
  html += '<span class="tr-e">' + esc(entry.event || "") + "</span>";
  html += '<span class="tr-a">' + esc(chipId) + "</span>";
  const f = entry.fields || {};
  let label = f.label || "";
  if (f.finish_reason) {
    const cls = f.finish_reason === "stop" ? "stop" : f.finish_reason === "length" ? "length" : "error";
    label += ' <span class="fr-badge ' + cls + '">' + esc(f.finish_reason) + "</span>";
  }
  if (f.duration) label += " " + f.duration.toFixed(1) + "s";
  if (f.tokens) label += " " + f.tokens + "tok";
  html += '<span class="tr-l">' + (label ? label : esc(entry.event || "")) + "</span>";
  const extras = [];
  if (f.vlm_reply) extras.push("REPLY: " + f.vlm_reply);
  if (extras.length) html += '<div class="tr-f">' + esc(extras.join(" | ")) + "</div>";
  row.innerHTML = html;
  row.addEventListener("click", () => highlightEntry(idx));
  DOM.traceBody.appendChild(row);
  DOM.traceBody.scrollTop = DOM.traceBody.scrollHeight;
}

function highlightEntry(idx) {
  QSA(".tr.hl", DOM.traceBody).forEach(el => el.classList.remove("hl"));
  const rows = QSA(".tr", DOM.traceBody);
  if (rows[idx]) rows[idx].classList.add("hl");
  const entry = STATE.entries[idx];
  if (entry && entry.image) showImage(entry.image);
}

function showImage(filename) {
  if (!filename) return;
  if (STATE.offlineMode) {
    const blob = STATE.offlineFiles[filename];
    if (!blob) return;
    DOM.imgOverlayImg.src = URL.createObjectURL(blob);
  } else {
    DOM.imgOverlayImg.src = STATE.imgBase + filename;
  }
  DOM.imgOverlay.style.display = "flex";
}

function updateChipsFromEvent(entry) {
  const ev = entry.event || "";
  const f = entry.fields || {};
  const chipId = entry.chip_id || f.chip_id || "";

  if (ev === "chip_created" && chipId) {
    if (!STATE.chips[chipId]) {
      buildChipElement(chipId, f.chip_type || "model", f.label || chipId, f.x || 0, f.y || 0, [], {}, {}, {});
    }
    return;
  }
  if (ev === "chip_deleted" && chipId && STATE.chips[chipId]) {
    STATE.chips[chipId].remove();
    delete STATE.chips[chipId];
    const dead = Object.keys(STATE.wires).filter(wid => {
      const w = STATE.wires[wid]; return w.source_chip === chipId || w.target_chip === chipId;
    });
    for (const wid of dead) delete STATE.wires[wid];
    redrawArrows();
    return;
  }
  if (ev === "chip_moved" && chipId && STATE.chips[chipId]) {
    const el = STATE.chips[chipId];
    el.style.left = (f.x || 0) + "px";
    el.style.top = (f.y || 0) + "px";
    redrawArrows();
    return;
  }
  if (ev === "wire_created" && f.wire_id) {
    STATE.wires[f.wire_id] = {
      id: f.wire_id, source_chip: f.source_chip, source_port: f.source_port,
      target_chip: f.target_chip, target_port: f.target_port, wire_type: f.wire_type || "text",
    };
    redrawArrows();
    return;
  }
  if (ev === "wire_deleted" && f.wire_id) {
    delete STATE.wires[f.wire_id];
    redrawArrows();
    return;
  }
  if (ev === "circuit_loaded") {
    loadCircuitState();
    return;
  }
  if (ev === "chip_updated" || ev === "port_added" || ev === "port_removed" || ev === "port_updated") {
    loadCircuitState();
    return;
  }
  if (ev === "route_result") {
    const btn = EL("btn-run");
    btn.textContent = "RUN"; btn.classList.remove("running");
    return;
  }
  if (ev === "run_stopped") {
    const btn = EL("btn-run");
    btn.textContent = "RUN"; btn.classList.remove("running");
    return;
  }
  if (ev === "overlay_forward" && f.annotate_id) {
    handleAnnotate(entry);
    return;
  }
  if (ev === "overlay_result" && entry.image && chipId) {
    const chip = STATE.chips[chipId];
    if (chip) {
      setChipImage(chip, "output", entry.image);
      setChipState(chip, entry.error ? "err" : "done");
    }
    return;
  }

  if (!chipId) return;
  const chip = STATE.chips[chipId];
  if (!chip) return;

  if (ev === "model_forward") {
    setChipState(chip, "active");
  } else if (ev === "model_response") {
    setPaneText(chip, "reply", f.vlm_reply || "");
    setChipState(chip, entry.error ? "err" : "done");
  } else if (ev === "device_result" && entry.image) {
    setChipImage(chip, "output", entry.image);
    setChipState(chip, entry.error ? "err" : "done");
  } else if (ev === "model_error") {
    setChipState(chip, "err");
    setPaneText(chip, "reply", "ERROR: " + (f.error_text || f.error_body || ""));
  } else if (ev === "chip_started") {
    setChipState(chip, "active");
  } else if (ev === "chip_output") {
    const reply = f.reply || f.vlm_reply || "";
    if (reply) setPaneText(chip, "reply", reply);
    setChipState(chip, entry.error ? "err" : "done");
    glowWires(chipId);
  } else if (ev === "chip_stopped") {
    if (entry.error) setChipState(chip, "err");
  }
}


// ---------------------------------------------------------------------------
// Chip building -- registry-driven config schema
// ---------------------------------------------------------------------------
function buildChipElement(id, chipType, label, x, y, ports, config, state, rawData) {
  const chip = document.createElement("div");
  chip.className = "chip";
  chip.dataset.chipId = id;
  chip.dataset.chipType = chipType;
  chip.style.position = "absolute";
  chip.style.left = x + "px";
  chip.style.top = y + "px";

  const typeBadge = chipType.substring(0, 3).toUpperCase();
  const hasChildren = rawData && rawData.children && Object.keys(rawData.children).length > 0;

  let html = '<div class="chip-head">' +
    '<span class="chip-icon">' + esc(typeBadge) + '</span>' +
    '<span class="chip-name">' + esc(label) + '</span>' +
    '<span class="chip-ts"></span>' +
    '<button class="chip-edit-btn" title="edit chip">e</button>' +
    (hasChildren ? '<button class="chip-enter-btn" title="enter subcircuit">&gt;</button>' : '') +
    '<button class="chip-del-btn" title="delete chip">x</button>' +
    '</div><div class="chip-body">';

  if (chipType === "model" || chipType === "capture" || chipType === "annotate") {
    html += '<div class="chip-imgs">' +
      '<div class="chip-img-slot" data-slot="input"><span class="tag">IN</span><span class="ph">--</span><img alt=""/></div>' +
      '<div class="chip-img-slot" data-slot="output"><span class="tag">OUT</span><span class="ph">--</span><img alt=""/></div>' +
      '</div>';
  }

  // Config fields from registry
  const schema = (STATE.chipRegistry[chipType] || {}).config_schema || [];
  for (const f of schema) {
    const val = config[f.key] != null ? config[f.key] : f.default;
    html += '<div class="chip-pane-label">' + esc(f.label) + '</div>';
    if (f.type === "textarea") {
      html += '<div class="chip-pane cfg"><textarea data-cfg="' + esc(f.key) + '">' + esc(String(val != null ? val : "")) + '</textarea></div>';
    } else if (f.type === "number") {
      html += '<div class="chip-pane cfg"><input type="number" data-cfg="' + esc(f.key) + '" value="' + esc(String(val != null ? val : "")) + '"' +
        (f.min != null ? ' min="' + f.min + '"' : '') + (f.max != null ? ' max="' + f.max + '"' : '') +
        (f.step != null ? ' step="' + f.step + '"' : '') + '/></div>';
    } else {
      html += '<div class="chip-pane cfg"><input type="text" data-cfg="' + esc(f.key) + '" value="' + esc(String(val != null ? val : "")) + '"/></div>';
    }
  }
  html += '<div class="chip-pane-label">REPLY</div><div class="chip-pane reply"><span class="ph">--</span></div>';

  html += '<div class="chip-ports">';
  const inPorts = (ports || []).filter(p => p.direction === "in");
  const outPorts = (ports || []).filter(p => p.direction === "out");
  for (const p of inPorts) {
    html += '<div class="port-row port-in" data-port-id="' + esc(p.id) + '" data-port-type="' + esc(p.port_type) + '">' +
      '<span class="port-dot in"></span><span class="port-label">' + esc(p.label || p.id) + '</span>' +
      '<span class="port-type-badge">' + esc(p.port_type) + '</span></div>';
  }
  for (const p of outPorts) {
    html += '<div class="port-row port-out" data-port-id="' + esc(p.id) + '" data-port-type="' + esc(p.port_type) + '">' +
      '<span class="port-label">' + esc(p.label || p.id) + '</span>' +
      '<span class="port-type-badge">' + esc(p.port_type) + '</span><span class="port-dot out"></span></div>';
  }
  html += '</div></div>';
  chip.innerHTML = html;

  // Delete
  QS(".chip-del-btn", chip).addEventListener("click", (e) => {
    e.stopPropagation();
    rpc("/circuit/op", { op: "chip_delete", chip_id: id }).then(() => {
      chip.remove();
      delete STATE.chips[id];
      const dead = Object.keys(STATE.wires).filter(wid => {
        const w = STATE.wires[wid]; return w.source_chip === id || w.target_chip === id;
      });
      for (const wid of dead) delete STATE.wires[wid];
      redrawArrows();
    });
  });

  // Edit
  QS(".chip-edit-btn", chip).addEventListener("click", (e) => {
    e.stopPropagation();
    openEditChipDialog(id);
  });

  // Enter subcircuit
  const enterBtn = QS(".chip-enter-btn", chip);
  if (enterBtn) {
    enterBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      enterSubcircuit(id, label);
    });
  }

  // Image slots
  chip.querySelectorAll(".chip-img-slot").forEach(slot => {
    slot.addEventListener("click", (e) => {
      e.stopPropagation();
      const img = slot.querySelector("img");
      if (img && img.src && img.style.display !== "none") {
        DOM.imgOverlayImg.src = img.src;
        DOM.imgOverlay.style.display = "flex";
      }
    });
  });

  setupPortWiring(chip, id);
  setupChipControls(chip, id);
  makeDraggable(chip, id);

  DOM.chipLayer.appendChild(chip);
  STATE.chips[id] = chip;
  return chip;
}

// ---------------------------------------------------------------------------
// Port wiring
// ---------------------------------------------------------------------------
function setupPortWiring(chip, chipId) {
  chip.querySelectorAll(".port-dot.out").forEach(dot => {
    dot.addEventListener("mousedown", (e) => {
      e.stopPropagation(); e.preventDefault();
      const portRow = dot.closest(".port-row");
      const sourcePort = portRow.dataset.portId;
      const portType = portRow.dataset.portType;
      const tmp = document.createElementNS("http://www.w3.org/2000/svg", "path");
      tmp.setAttribute("class", "wire-temp");
      DOM.arrows.appendChild(tmp);
      STATE._draggingWire = { from: chipId, sourcePort, portType, path: tmp };

      const onMove = (ev) => {
        const cr = DOM.chipLayer.getBoundingClientRect();
        const mx = (ev.clientX - cr.left - STATE.panX) / STATE.zoom;
        const my = (ev.clientY - cr.top - STATE.panY) / STATE.zoom;
        const from = getPortCenter(chip, sourcePort, "out");
        const dx = (mx - from.x) * 0.4;
        tmp.setAttribute("d", "M" + from.x + "," + from.y + " C" + (from.x + dx) + "," + from.y + " " + (mx - dx) + "," + my + " " + mx + "," + my);
      };
      const onUp = (ev) => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        tmp.remove(); STATE._draggingWire = null;
        const target = document.elementFromPoint(ev.clientX, ev.clientY);
        if (target && target.classList.contains("port-dot") && target.classList.contains("in")) {
          const targetRow = target.closest(".port-row");
          const targetChipEl = target.closest(".chip");
          const toId = targetChipEl ? targetChipEl.dataset.chipId : "";
          const targetPort = targetRow ? targetRow.dataset.portId : "";
          const targetType = targetRow ? targetRow.dataset.portType : "";
          if (toId && toId !== chipId) {
            if (portType !== targetType) {
              showToast("Type mismatch: " + portType + " -> " + targetType);
              return;
            }
            rpc("/circuit/op", {
              op: "wire_create", source_chip: chipId, source_port: sourcePort,
              target_chip: toId, target_port: targetPort, wire_type: portType,
            }).then(r => {
              if (r.error) {
                showToast(r.error);
              } else if (r.wire_id) {
                STATE.wires[r.wire_id] = {
                  id: r.wire_id, source_chip: chipId, source_port: sourcePort,
                  target_chip: toId, target_port: targetPort, wire_type: portType,
                };
                redrawArrows();
              }
            });
          }
        }
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
  });
}

function setupChipControls(chip, id) {
  chip.querySelectorAll("[data-cfg]").forEach(el => {
    el.addEventListener("change", () => {
      const cfg = {};
      chip.querySelectorAll("[data-cfg]").forEach(e => {
        cfg[e.dataset.cfg] = e.type === "number" ? parseFloat(e.value) : e.value;
      });
      rpc("/circuit/op", { op: "chip_update", chip_id: id, config: cfg });
    });
  });
}

function makeDraggable(chip, chipId) {
  const head = QS(".chip-head", chip);
  let dragging = false, ox = 0, oy = 0;
  head.addEventListener("mousedown", (e) => {
    if (e.target.tagName === "BUTTON") return;
    dragging = true; ox = e.clientX - chip.offsetLeft; oy = e.clientY - chip.offsetTop;
    chip.style.zIndex = 100; e.preventDefault();
  });
  document.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    chip.style.left = (e.clientX - ox) + "px";
    chip.style.top = (e.clientY - oy) + "px";
    redrawArrows();
  });
  document.addEventListener("mouseup", () => {
    if (!dragging) return; dragging = false; chip.style.zIndex = 2;
    if (chipId) rpc("/circuit/op", { op: "chip_move", chip_id: chipId, x: chip.offsetLeft, y: chip.offsetTop });
  });
}


// ---------------------------------------------------------------------------
// RPC helper
// ---------------------------------------------------------------------------
function rpc(path, body) {
  return fetch(BASE + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then(r => r.json()).catch(() => ({}));
}

// ---------------------------------------------------------------------------
// Chip state display
// ---------------------------------------------------------------------------
function setChipState(chip, cls) {
  chip.classList.remove("active", "done", "err");
  chip.classList.add(cls);
  const tsEl = QS(".chip-ts", chip);
  if (tsEl) tsEl.textContent = new Date().toLocaleTimeString("en-GB", { hour12: false });
  chip.animate([{transform:"scale(1.03)"},{transform:"scale(1)"}],{duration:300,easing:"ease-out"});
}

function setPaneText(chip, cls, text) {
  if (cls === "sys" || cls === "usr") {
    const key = cls === "sys" ? "system_prompt" : "user_message";
    const el = QS('[data-cfg="' + key + '"]', chip);
    if (el) el.value = text || "";
    return;
  }
  const pane = QS(".chip-pane." + cls, chip);
  if (!pane) return;
  const ta = QS("textarea", pane);
  if (ta) { ta.value = text || ""; }
  else if (text) { pane.textContent = text; }
  else { pane.innerHTML = '<span class="ph">--</span>'; }
}

function setChipImage(chip, slot, filename) {
  const el = QS('.chip-img-slot[data-slot="' + slot + '"] img', chip);
  if (!el) return;
  if (STATE.offlineMode) {
    const blob = STATE.offlineFiles[filename];
    if (!blob) return;
    el.src = URL.createObjectURL(blob);
  } else {
    el.src = STATE.imgBase + filename;
  }
  el.style.display = "block";
  const ph = QS('.chip-img-slot[data-slot="' + slot + '"] .ph', chip);
  if (ph) ph.style.display = "none";
}

function glowWires(sourceId) {
  for (const [wid, w] of Object.entries(STATE.wires)) {
    if (w.source_chip !== sourceId) continue;
    const wirePath = QS('path[data-wire="' + wid + '"]', DOM.arrows);
    if (wirePath) { wirePath.classList.add("wire-glow"); setTimeout(() => wirePath.classList.remove("wire-glow"), 1500); }
  }
}

// ---------------------------------------------------------------------------
// Annotate handler
// ---------------------------------------------------------------------------
function handleAnnotate(entry) {
  const f = entry.fields || {};
  const aid = f.annotate_id;
  const imgFile = entry.image;
  let overlays = [];
  try { overlays = JSON.parse(f.annotate_overlays || "[]"); } catch (_) {}
  const img = new Image();
  img.onload = () => {
    const c = document.createElement("canvas");
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    const ctx = c.getContext("2d");
    ctx.drawImage(img, 0, 0);
    for (const ov of overlays) {
      const t = ov.type || "";
      ctx.strokeStyle = ov.color || "rgba(0,255,200,0.95)";
      ctx.fillStyle = ov.fill || "transparent";
      ctx.lineWidth = ov.stroke_width || 2;
      ctx.font = ov.font || "14px monospace";
      if (t === "grid") {
        const cols = ov.cols || 8, rows = ov.rows || 8;
        const cw = c.width / cols, rh = c.height / rows;
        for (let i = 1; i < cols; i++) { ctx.beginPath(); ctx.moveTo(i * cw, 0); ctx.lineTo(i * cw, c.height); ctx.stroke(); }
        for (let i = 1; i < rows; i++) { ctx.beginPath(); ctx.moveTo(0, i * rh); ctx.lineTo(c.width, i * rh); ctx.stroke(); }
      } else if (t === "rect") {
        ctx.strokeRect(ov.x || 0, ov.y || 0, ov.w || 50, ov.h || 50);
      } else if (t === "circle") {
        ctx.beginPath(); ctx.arc(ov.cx || 0, ov.cy || 0, ov.r || 20, 0, Math.PI * 2); ctx.stroke();
      } else if (t === "line") {
        ctx.beginPath(); ctx.moveTo(ov.x1 || 0, ov.y1 || 0); ctx.lineTo(ov.x2 || 0, ov.y2 || 0); ctx.stroke();
      } else if (t === "text") {
        ctx.fillStyle = ov.color || "#fff";
        ctx.fillText(ov.text || "", ov.x || 0, ov.y || 0);
      } else if (t === "polygon") {
        const pts = ov.points || [];
        if (pts.length > 1) {
          ctx.beginPath(); ctx.moveTo(pts[0][0], pts[0][1]);
          for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
          ctx.closePath(); ctx.stroke();
        }
      } else if (t === "arrow") {
        const x1 = ov.x1 || 0, y1 = ov.y1 || 0, x2 = ov.x2 || 0, y2 = ov.y2 || 0;
        const headLen = ov.head_length || 10;
        const angle = Math.atan2(y2 - y1, x2 - x1);
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(x2, y2);
        ctx.lineTo(x2 - headLen * Math.cos(angle - Math.PI / 6), y2 - headLen * Math.sin(angle - Math.PI / 6));
        ctx.moveTo(x2, y2);
        ctx.lineTo(x2 - headLen * Math.cos(angle + Math.PI / 6), y2 - headLen * Math.sin(angle + Math.PI / 6));
        ctx.stroke();
      }
    }
    const b64 = c.toDataURL("image/png").split(",")[1];
    rpc("/circuit/annotate_result", { annotate_id: aid, image_b64: b64 });
  };
  img.onerror = () => { rpc("/circuit/annotate_result", { annotate_id: aid, image_b64: "" }); };
  img.src = STATE.imgBase + imgFile;
}

// ---------------------------------------------------------------------------
// Arrows
// ---------------------------------------------------------------------------
function getPortCenter(chipEl, portId, direction) {
  const dot = chipEl.querySelector('.port-row[data-port-id="' + portId + '"] .port-dot.' + direction);
  if (dot) {
    let x = dot.offsetWidth / 2, y = dot.offsetHeight / 2;
    for (let el = dot; el && el !== DOM.chipLayer; el = el.offsetParent) {
      x += el.offsetLeft; y += el.offsetTop;
    }
    return { x, y };
  }
  const x = direction === "out" ? chipEl.offsetLeft + chipEl.offsetWidth : chipEl.offsetLeft;
  const y = chipEl.offsetTop + chipEl.offsetHeight / 2;
  return { x, y };
}

function redrawArrows() {
  QSA("path:not(.wire-temp)", DOM.arrows).forEach(p => { if (!p.closest("defs")) p.remove(); });
  const sw = DOM.chipLayer.scrollWidth, sh = DOM.chipLayer.scrollHeight;
  DOM.arrows.setAttribute("width", sw); DOM.arrows.setAttribute("height", sh);
  DOM.arrows.style.width = sw + "px"; DOM.arrows.style.height = sh + "px";
  for (const [wid, w] of Object.entries(STATE.wires)) {
    const fc = STATE.chips[w.source_chip], tc = STATE.chips[w.target_chip];
    if (!fc || !tc) continue;
    const from = getPortCenter(fc, w.source_port, "out");
    const to = getPortCenter(tc, w.target_port, "in");
    const dx = (to.x - from.x) * 0.4;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M" + from.x + "," + from.y + " C" + (from.x + dx) + "," + from.y + " " + (to.x - dx) + "," + to.y + " " + to.x + "," + to.y);
    path.setAttribute("data-wire", wid);
    path.setAttribute("marker-end", "url(#ah)");
    const typeColor = { text: "var(--cyan)", image: "var(--violet)", overlay: "var(--orange)", json: "var(--green)" }[w.wire_type] || "var(--muted)";
    path.style.stroke = typeColor;
    path.addEventListener("click", () => {
      rpc("/circuit/op", { op: "wire_delete", wire_id: wid }).then(() => { delete STATE.wires[wid]; redrawArrows(); });
    });
    DOM.arrows.appendChild(path);
  }
}


// ---------------------------------------------------------------------------
// Dialogs: create chip, edit chip, save, circuit browser
// ---------------------------------------------------------------------------
function addPortRow(container, dir, type, label, portId) {
  const row = document.createElement("div");
  row.className = "port-edit-row";
  if (portId) row.dataset.portId = portId;
  const dirVal = typeof dir === "string" ? dir : "in";
  const typeVal = typeof type === "string" ? type : "text";
  const labelVal = typeof label === "string" ? label : "";
  let html = '<select class="pe-dir"><option value="in"' + (dirVal === "in" ? " selected" : "") + '>IN</option><option value="out"' + (dirVal === "out" ? " selected" : "") + '>OUT</option></select>';
  html += '<select class="pe-type">';
  for (const t of STATE.portTypes) html += '<option value="' + t + '"' + (t === typeVal ? " selected" : "") + '>' + t + '</option>';
  html += '</select>';
  html += '<input type="text" class="pe-label" value="' + esc(labelVal) + '" placeholder="label"/>';
  html += '<button class="tbtn pe-del">x</button>';
  row.innerHTML = html;
  row.querySelector(".pe-del").addEventListener("click", () => row.remove());
  container.appendChild(row);
}

function openChipDialog() {
  EL("dlg-chip-label").value = "chip-" + STATE.nextChipNum;
  EL("dlg-ports").innerHTML = "";
  addPortRow(EL("dlg-ports"), "in", "text", "input");
  addPortRow(EL("dlg-ports"), "out", "text", "output");
  EL("chip-dialog").style.display = "flex";
}

function createChipFromDialog() {
  const label = EL("dlg-chip-label").value.trim() || ("chip-" + STATE.nextChipNum);
  const chipType = EL("dlg-chip-type").value;
  const portRows = QSA(".port-edit-row", EL("dlg-ports"));
  const ports = [];
  portRows.forEach(row => {
    const dir = QS(".pe-dir", row).value;
    const ptype = QS(".pe-type", row).value;
    const plabel = QS(".pe-label", row).value.trim();
    const pid = (plabel || dir + "-" + ptype + "-" + ports.length).replace(/\s+/g, "_");
    ports.push({ id: pid, direction: dir, port_type: ptype, label: plabel || pid });
  });
  const chipId = label.replace(/\s+/g, "_").toLowerCase() + "_" + Date.now().toString(36);
  const vp = DOM.chipLayer.parentElement.getBoundingClientRect();
  const x = Math.round((-STATE.panX + vp.width / 2) / STATE.zoom - 100);
  const y = Math.round((-STATE.panY + vp.height / 3) / STATE.zoom);

  rpc("/circuit/op", { op: "chip_create", chip_id: chipId, chip_type: chipType, label: label, x: x, y: y, ports: ports, config: {} }).then(r => {
    if (r.error) { showToast(r.error); return; }
    if (r.chip_id) {
      buildChipElement(chipId, chipType, label, x, y, ports.map(p => ({ ...p, chip_id: chipId })), {}, {}, {});
      STATE.nextChipNum++;
    }
  });
  EL("chip-dialog").style.display = "none";
}

// ---------------------------------------------------------------------------
// Edit chip dialog -- full port editing
// ---------------------------------------------------------------------------
let _editingChipId = "";

function openEditChipDialog(chipId) {
  _editingChipId = chipId;
  // Fetch current state from server
  fetch(BASE + "/circuit").then(r => r.json()).then(d => {
    const cd = (d.chips || {})[chipId];
    if (!cd) { showToast("chip not found"); return; }
    EL("edit-chip-label").value = cd.label || "";
    EL("edit-chip-type").value = cd.chip_type || "model";
    const container = EL("edit-ports");
    container.innerHTML = "";
    for (const [pid, p] of Object.entries(cd.ports || {})) {
      addPortRow(container, p.direction, p.port_type, p.label || pid, pid);
    }
    EL("edit-chip-dialog").style.display = "flex";
  }).catch(() => showToast("failed to load chip data"));
}

function saveEditChip() {
  const chipId = _editingChipId;
  if (!chipId) return;
  const label = EL("edit-chip-label").value.trim();
  const chipType = EL("edit-chip-type").value;

  // Collect port rows
  const portRows = QSA(".port-edit-row", EL("edit-ports"));
  const newPorts = [];
  portRows.forEach(row => {
    const dir = QS(".pe-dir", row).value;
    const ptype = QS(".pe-type", row).value;
    const plabel = QS(".pe-label", row).value.trim();
    const existingId = row.dataset.portId || "";
    const pid = existingId || (plabel || dir + "-" + ptype + "-" + newPorts.length).replace(/\s+/g, "_");
    newPorts.push({ id: pid, direction: dir, port_type: ptype, label: plabel || pid, existing: !!existingId });
  });

  // Update chip metadata
  const ops = [rpc("/circuit/op", { op: "chip_update", chip_id: chipId, label: label, chip_type: chipType })];

  // Fetch current ports to diff
  fetch(BASE + "/circuit").then(r => r.json()).then(d => {
    const cd = (d.chips || {})[chipId];
    if (!cd) return;
    const currentPorts = cd.ports || {};
    const newPortIds = new Set(newPorts.map(p => p.id));

    // Remove ports that are gone
    const removals = [];
    for (const pid of Object.keys(currentPorts)) {
      if (!newPortIds.has(pid)) {
        removals.push(rpc("/circuit/op", { op: "port_remove", chip_id: chipId, port_id: pid }));
      }
    }

    // Add or update ports
    const updates = [];
    for (const p of newPorts) {
      if (currentPorts[p.id]) {
        // Update existing
        updates.push(rpc("/circuit/op", {
          op: "port_update", chip_id: chipId, port_id: p.id,
          direction: p.direction, port_type: p.port_type, label: p.label,
        }));
      } else {
        // Add new
        updates.push(rpc("/circuit/op", {
          op: "port_add", chip_id: chipId, port_id: p.id,
          direction: p.direction, port_type: p.port_type, label: p.label,
        }));
      }
    }

    Promise.all([...removals, ...updates]).then(() => {
      // Reload the chip visually
      loadCircuitState();
      EL("edit-chip-dialog").style.display = "none";
    });
  });
}

// ---------------------------------------------------------------------------
// Subcircuit navigation
// ---------------------------------------------------------------------------
function enterSubcircuit(parentChipId, parentLabel) {
  STATE.subcircuitStack.push({ parentChipId, label: parentLabel });
  updateBreadcrumb();
  // Fetch parent chip's children and child_wires, rebuild canvas
  fetch(BASE + "/circuit").then(r => r.json()).then(d => {
    const parent = (d.chips || {})[parentChipId];
    if (!parent || !parent.children) { showToast("no subcircuit data"); return; }
    for (const c of Object.values(STATE.chips)) c.remove();
    STATE.chips = {};
    STATE.wires = {};
    for (const [cid, cd] of Object.entries(parent.children)) {
      const ports = Object.values(cd.ports || {});
      buildChipElement(cid, cd.chip_type, cd.label, cd.x || 0, cd.y || 0, ports, cd.config || {}, cd.state || {}, cd);
    }
    for (const [wid, wd] of Object.entries(parent.child_wires || {})) {
      STATE.wires[wid] = wd;
    }
    redrawArrows();
  });
}

function exitToLevel(level) {
  STATE.subcircuitStack.length = level;
  updateBreadcrumb();
  loadCircuitState();
}

function updateBreadcrumb() {
  if (!STATE.subcircuitStack.length) {
    DOM.breadcrumb.innerHTML = "";
    return;
  }
  let html = '<span onclick="exitToLevel(0)">ROOT</span>';
  for (let i = 0; i < STATE.subcircuitStack.length; i++) {
    html += ' &gt; <span onclick="exitToLevel(' + (i + 1) + ')">' + esc(STATE.subcircuitStack[i].label) + '</span>';
  }
  DOM.breadcrumb.innerHTML = html;
}
// Expose for inline onclick
window.exitToLevel = exitToLevel;

// ---------------------------------------------------------------------------
// Save / Load / Templates
// ---------------------------------------------------------------------------
function toggleRun() {
  const btn = EL("btn-run");
  if (btn.classList.contains("running")) {
    rpc("/circuit/stop", {}).then(() => { btn.textContent = "RUN"; btn.classList.remove("running"); });
  } else {
    rpc("/circuit/run", {}).then(r => {
      if (r.error) showToast(r.error);
      else if (r.ok) { btn.textContent = "STOP"; btn.classList.add("running"); }
    });
  }
}

function openSaveDialog() {
  EL("save-name").value = "my-circuit";
  EL("save-dialog").style.display = "flex";
}

function doSaveCircuit() {
  const name = EL("save-name").value.trim();
  if (!name) return;
  rpc("/circuit/save", { name: name }).then(r => {
    if (r.ok) EL("save-dialog").style.display = "none";
    else if (r.error) showToast(r.error);
  });
}

function openCircuitBrowser(source) {
  const url = source === "templates" ? "/templates" : "/circuits";
  const title = source === "templates" ? "Templates" : "Saved Circuits";
  EL("circuit-dlg-title").textContent = title;
  fetch(BASE + url).then(r => r.json()).then(d => {
    const list = EL("circuit-list");
    const items = d.circuits || d.templates || [];
    if (!items.length) { list.innerHTML = '<div style="color:var(--muted);padding:8px">none found</div>'; }
    else {
      list.innerHTML = "";
      for (const item of items) {
        const row = document.createElement("div");
        row.className = "circuit-row";
        row.textContent = item.name || item.file;
        row.addEventListener("click", () => {
          rpc("/circuit/load", { file: item.file, source: source }).then(r => {
            if (r.chips) { rebuildFromCircuit(r); EL("circuit-dialog").style.display = "none"; }
          });
        });
        list.appendChild(row);
      }
    }
    EL("circuit-dialog").style.display = "flex";
  }).catch(() => {});
}

// ---------------------------------------------------------------------------
// Offline replay -- loads circuit snapshot
// ---------------------------------------------------------------------------
function dumpLog() {
  const text = STATE.entries.map(e => JSON.stringify(e)).join("\n") + "\n";
  const blob = new Blob([text], { type: "application/x-ndjson" });
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
  a.download = "log.jsonl"; a.click();
}

function onFolderSelect(e) {
  const files = Array.from(e.target.files);
  if (!files.length) return;
  const runs = {};
  for (const f of files) {
    const parts = f.webkitRelativePath.split("/");
    if (f.name === "log.jsonl") { const k = parts.slice(0, -1).join("/"); runs[k] = runs[k] || {}; runs[k].log = f; }
    if (f.name === "circuit_snapshot.json") { const k = parts.slice(0, -1).join("/"); runs[k] = runs[k] || {}; runs[k].snapshot = f; }
    if (parts.includes("images") && f.name.endsWith(".png")) { const idx = parts.indexOf("images"); const k = parts.slice(0, idx).join("/"); runs[k] = runs[k] || {}; runs[k].images = runs[k].images || {}; runs[k].images[f.name] = f; }
  }
  const keys = Object.keys(runs).filter(k => runs[k].log).sort();
  if (!keys.length) { DOM.entryCount.textContent = "no log.jsonl found"; return; }
  STATE._offlineRuns = runs;
  if (keys.length === 1) { DOM.runPicker.style.display = "none"; loadRun(keys[0]); return; }
  DOM.runPicker.innerHTML = "";
  for (const k of keys) { const o = document.createElement("option"); o.value = k; o.textContent = k.split("/").pop() || k; DOM.runPicker.appendChild(o); }
  DOM.runPicker.style.display = "";
  loadRun(keys[keys.length - 1]);
  DOM.runPicker.value = keys[keys.length - 1];
}

function onRunPick() { const k = DOM.runPicker.value; if (k) loadRun(k); }

function loadRun(runKey) {
  const run = STATE._offlineRuns[runKey];
  if (!run || !run.log) return;
  STATE.offlineMode = true; STATE.entries = []; STATE.wires = {};
  STATE.pollAfter = 0; STATE.offlineFiles = run.images || {};
  STATE.offlineSnapshot = null;
  DOM.traceBody.innerHTML = "";
  for (const c of Object.values(STATE.chips)) c.remove();
  STATE.chips = {};
  DOM.cdot.classList.remove("live"); DOM.entryCount.textContent = "loading...";

  // Load snapshot first if available, then log
  const loadLog = () => {
    const reader = new FileReader();
    reader.onload = () => {
      const lines = reader.result.split("\n").filter(l => l.trim());
      STATE.replayIdx = 0; DOM.scrubber.max = Math.max(0, lines.length - 1); DOM.scrubber.value = 0;
      for (const line of lines) { try { processEntry(JSON.parse(line)); } catch (_) {} }
      DOM.entryCount.textContent = STATE.entries.length + " entries (" + (runKey.split("/").pop() || runKey) + ")";
    };
    reader.readAsText(run.log);
  };

  if (run.snapshot) {
    const snapReader = new FileReader();
    snapReader.onload = () => {
      try {
        const snapData = JSON.parse(snapReader.result);
        STATE.offlineSnapshot = snapData;
        rebuildFromCircuit(snapData);
      } catch (_) {}
      loadLog();
    };
    snapReader.readAsText(run.snapshot);
  } else {
    loadLog();
  }
}

// ---------------------------------------------------------------------------
// Replay controls
// ---------------------------------------------------------------------------
function onScrub() { highlightEntry(parseInt(DOM.scrubber.value, 10)); }

function replayToggle() {
  STATE.replayPlaying = !STATE.replayPlaying;
  EL("btn-play").textContent = STATE.replayPlaying ? "||" : ">";
  if (STATE.replayPlaying) replayTick();
  else if (STATE.replayTimer) { clearTimeout(STATE.replayTimer); STATE.replayTimer = null; }
}

function replayTick() {
  if (!STATE.replayPlaying || STATE.replayIdx >= STATE.entries.length - 1) {
    STATE.replayPlaying = false; EL("btn-play").textContent = ">"; return;
  }
  STATE.replayIdx++; DOM.scrubber.value = STATE.replayIdx; highlightEntry(STATE.replayIdx);
  STATE.replayTimer = setTimeout(replayTick, Math.max(50, 500 / STATE.replaySpeed));
}

function replayPrev() { if (STATE.replayIdx > 0) { STATE.replayIdx--; DOM.scrubber.value = STATE.replayIdx; highlightEntry(STATE.replayIdx); } }
function replayNext() { if (STATE.replayIdx < STATE.entries.length - 1) { STATE.replayIdx++; DOM.scrubber.value = STATE.replayIdx; highlightEntry(STATE.replayIdx); } }
function replaySetSpeed(s) { STATE.replaySpeed = Math.max(0.25, Math.min(16, s)); DOM.speedLabel.textContent = STATE.replaySpeed + "x"; }

document.addEventListener("DOMContentLoaded", init);
