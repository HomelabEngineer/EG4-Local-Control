/* EG4 Local Control — single-page UI (no build step, no external dependencies). */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const W = (w) => { if (w == null || isNaN(w)) return "–"; const a = Math.abs(w); return a >= 1000 ? (w / 1000).toFixed(a >= 10000 ? 1 : 2) + " kW" : Math.round(w) + " W"; };
const N = (v, d = 1) => (v == null || v === "" || isNaN(v) ? "–" : Number(v).toFixed(d).replace(/\.0+$/, ""));
const ago = (ts) => { if (!ts) return "never"; const s = Math.round(Date.now() / 1000 - ts); return s < 60 ? s + "s ago" : s < 3600 ? Math.round(s / 60) + "m ago" : Math.round(s / 3600) + "h ago"; };

async function api(path, opts = {}) {
  const o = { headers: { "Content-Type": "application/json" }, ...opts };
  if (o.body && typeof o.body !== "string") o.body = JSON.stringify(o.body);
  const r = await fetch(path, o);
  if (r.status === 401 && path !== "/api/login") { toLogin(); throw new Error("login required"); }
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (!r.ok) throw new Error((data && (data.detail || data.error)) || r.statusText);
  return data;
}
const post = (p, b) => api(p, { method: "POST", body: b || {} });

function toast(msg, err = false) {
  const t = document.createElement("div");
  t.className = "toast" + (err ? " err" : "");
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), err ? 7000 : 3500);
}
async function run(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; } catch (e) { toast(e.message, true); throw e; }
}

function modal(title, html, onMount) {
  const bg = document.createElement("div");
  bg.className = "modal-bg";
  bg.innerHTML = `<div class="modal"><h2>${esc(title)}</h2>${html}</div>`;
  bg.addEventListener("click", (e) => { if (e.target === bg) bg.remove(); });
  document.body.appendChild(bg);
  const close = () => bg.remove();
  onMount && onMount($(".modal", bg), close);
  return close;
}
function confirmBox(title, text, okLabel = "Confirm", danger = false) {
  return new Promise((res) => {
    modal(title, `<p>${text}</p><div class="row" style="justify-content:flex-end;margin-top:16px">
      <button data-x>Cancel</button><button class="${danger ? "danger" : "primary"}" data-ok>${esc(okLabel)}</button></div>`,
      (m, close) => {
        $("[data-x]", m).onclick = () => { close(); res(false); };
        $("[data-ok]", m).onclick = () => { close(); res(true); };
      });
  });
}

// ------------------------------------------------------------------ global state & router
let S = null;
let current = null;
const settingsCache = {};

var refreshState = async function () {
  try {
    S = await api("/api/state");
    const c = $("#conn");
    const sys = S.system;
    c.className = "pill " + (sys.online === sys.total && sys.total ? "ok" : sys.online ? "warn" : "bad");
    c.textContent = `${sys.online}/${sys.total} devices online`;
    if (current && current.update) current.update();
  } catch (e) {
    $("#conn").className = "pill bad";
    $("#conn").textContent = "server unreachable";
  }
}

const devs = () => (S ? S.devices : []);
const invs = () => devs().filter((d) => d.kind === "inverter");
const gbs = () => devs().filter((d) => d.kind === "gridboss");
const dev = (id) => devs().find((d) => d.id === id);
const P = (d, k) => d?.snapshot?.props?.[k];

function route() {
  const h = location.hash.replace(/^#\/?/, "") || "overview";
  const parts = h.split("/");
  $$("#nav a").forEach((a) => a.classList.toggle("active", a.getAttribute("href") === "#/" + (parts[0] === "device" ? "devices" : parts[0])));
  const page = PAGES[parts[0]] || PAGES.overview;
  const el = $("#app");
  el.innerHTML = "";
  el.className = "";
  current = null;
  current = page(el, parts.slice(1)) || null;
}
window.addEventListener("hashchange", route);

// ------------------------------------------------------------------ widgets
function toggle(checked, attrs = "", disabled = false) {
  return `<label class="switch"><input type="checkbox" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""} ${attrs}><span></span></label>`;
}

function settingWidget(devId, e, f) {
  // f = bit field inside a "bits" entry (optional)
  if (f) {
    if (f.options) {
      const opts = Object.entries(f.options).map(([v, l]) => `<option value="${v}" ${Number(v) === f.value ? "selected" : ""}>${esc(l)}</option>`).join("");
      return `<select data-bit="${esc(f.key)}" data-dev="${devId}" ${f.writable ? "" : "disabled"}>${opts}</select>`;
    }
    if (f.width > 1) return `<input type="number" min="0" max="${(1 << f.width) - 1}" value="${f.value}" data-bitnum="${esc(f.key)}" data-dev="${devId}"><button data-bitnumset="${esc(f.key)}" data-dev="${devId}">Set</button>`;
    return toggle(f.value, `data-bit="${esc(f.key)}" data-dev="${devId}"`, !f.writable);
  }
  if (e.type === "time") {
    return `<input type="time" value="${e.value}" data-time="${e.addr}" data-dev="${devId}"><button data-timeset="${e.addr}" data-dev="${devId}">Set</button>`;
  }
  const step = e.scale > 1 ? 1 / e.scale : 1;
  return `<input type="number" step="${step}" min="${e.min ?? ""}" max="${e.max ?? ""}" value="${e.value}" data-num="${e.addr}" data-dev="${devId}" ${e.writable ? "" : "disabled"}>
    <span class="muted small">${esc(e.unit === "raw" ? "raw" : e.unit)}</span>
    ${e.writable ? `<button data-numset="${e.addr}" data-dev="${devId}">Set</button>` : `<span class="chip">read-only</span>`}`;
}

// one delegated handler for every setting widget on the page
document.addEventListener("change", async (ev) => {
  const t = ev.target;
  if (t.dataset.bit) {
    const val = t.type === "checkbox" ? t.checked : Number(t.value);
    const devIds = t.dataset.dev === "*" ? invs().map((d) => d.id) : [t.dataset.dev];
    try {
      await setOn(devIds, { type: "bit", key: t.dataset.bit, value: val });
      toast(`${t.dataset.bit} → ${val}`);
    } catch (e) { if (t.type === "checkbox") t.checked = !t.checked; }
  }
});
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("button");
  if (!t) return;
  const devIds = t.dataset.dev === "*" ? invs().map((d) => d.id) : [t.dataset.dev];
  if (t.dataset.numset) {
    const inp = $(`input[data-num="${t.dataset.numset}"][data-dev="${t.dataset.dev}"]`, t.parentElement) || $(`input[data-num="${t.dataset.numset}"][data-dev="${t.dataset.dev}"]`);
    await setOn(devIds, { type: "value", addr: Number(t.dataset.numset), value: Number(inp.value) }).then(() => toast(`Register ${t.dataset.numset} set to ${inp.value}`)).catch(() => {});
  } else if (t.dataset.timeset) {
    const inp = $(`input[data-time="${t.dataset.timeset}"][data-dev="${t.dataset.dev}"]`, t.parentElement);
    await setOn(devIds, { type: "time", addr: Number(t.dataset.timeset), value: inp.value }).then(() => toast(`Time set to ${inp.value}`)).catch(() => {});
  } else if (t.dataset.bitnumset) {
    const inp = $(`input[data-bitnum="${t.dataset.bitnumset}"]`, t.parentElement);
    await setOn(devIds, { type: "bit", key: t.dataset.bitnumset, value: Number(inp.value) }).then(() => toast("Saved")).catch(() => {});
  }
});

async function setOn(ids, body) {
  if (ids.length === 1) {
    const r = await run(() => post(`/api/devices/${ids[0]}/set`, body));
    delete settingsCache[ids[0]];
    return r;
  }
  const r = await run(() => post("/api/group", { op: "set", ids, ...body }));
  ids.forEach((i) => delete settingsCache[i]);
  const bad = Object.entries(r.results).filter(([, x]) => !x.ok);
  if (bad.length) { toast(bad.map(([i, x]) => `${dev(i)?.name || i}: ${x.error}`).join("; "), true); throw new Error("partial failure"); }
  return r;
}

async function getSettings(id, force = false) {
  if (!force && settingsCache[id] && Date.now() - settingsCache[id].t < 20000) return settingsCache[id].v;
  const v = await api(`/api/devices/${id}/settings`);
  settingsCache[id] = { t: Date.now(), v };
  return v;
}

// curated controls (EG4 portal names in parentheses)
const CURATED = {
  toggles: [
    ["FUNC_AC_CHARGE", "AC charge from grid", "Charge batteries from the grid inside the AC-charge windows / SOC rules"],
    ["FUNC_FORCED_CHG_EN", "PV charge priority", "Forced charge: PV charges the battery first inside its windows"],
    ["FUNC_FORCED_DISCHG_EN", "Forced discharge", "Discharge the battery inside the forced-discharge windows"],
    ["FUNC_SET_TO_STANDBY", "Inverter running", "Off = standby (inverter stops converting)"],
    ["FUNC_EPS_EN", "Battery backup (EPS)", "Off-grid / backup output enable"],
    ["FUNC_FEED_IN_GRID_EN", "Export to grid", "Allow feeding power to the grid"],
    ["FUNC_PV_SELL_TO_GRID_EN", "Export PV only", "Only PV (not battery) may be exported"],
    ["FUNC_RUN_WITHOUT_GRID", "Fast Zero Export", "Prevents back-feeding: fast zero-export control loop (reg 110 bit 1). Use with Export to grid OFF"],
    ["FUNC_GRID_PEAK_SHAVING", "Grid peak shaving", "Limit grid import using the battery"],
    ["FUNC_GREEN_EN", "Green mode", "Off-grid style self-consumption"],
    ["FUNC_BATTERY_BACKUP_CTRL", "Battery backup control", ""],
    ["FUNC_BAT_SHARED", "Shared battery bank", "Parallel inverters share one battery bank"],
    ["FUNC_AC_COUPLING_FUNCTION", "AC coupling", ""],
    ["FUNC_BAT_CHARGE_CONTROL", "Charge control by voltage", "Off = by SOC"],
    ["FUNC_BAT_DISCHARGE_CONTROL", "Discharge control by voltage", "Off = by SOC"],
  ],
  selects: [["BIT_AC_CHARGE_TYPE", "AC charge based on"]],
  numbers: [
    [66, "AC charge power"], [67, "AC charge stop SOC"], [160, "AC charge start SOC"], [161, "AC charge end SOC"],
    [158, "AC charge start voltage"], [159, "AC charge end voltage"],
    [74, "PV/forced charge power"], [75, "PV/forced charge SOC limit"],
    [82, "Forced discharge power"], [83, "Forced discharge stop SOC"],
    [105, "On-grid discharge cut-off SOC"], [125, "Off-grid discharge cut-off SOC"], [169, "On-grid cut-off voltage"],
    [227, "System charge SOC limit"], [228, "System charge voltage limit"],
    [101, "Battery charge current"], [102, "Battery discharge current"],
    [64, "Charge power %"], [65, "Discharge power %"],
    [206, "Peak shaving power"], [207, "Peak shaving SOC"],
  ],
};

function findField(settings, key) {
  for (const e of settings) {
    if (e.type === "bits") { const f = e.fields.find((x) => x.key === key); if (f) return [e, f]; }
    else if (e.key === key) return [e, null];
  }
  return [null, null];
}

function curatedHtml(columns) {
  // columns: [{id, name, settings}] ; id "*" = apply-to-all column
  const head = `<tr><th>Setting</th>${columns.map((c) => `<th>${esc(c.name)}</th>`).join("")}</tr>`;
  const rows = [];
  for (const [key, label, desc] of CURATED.toggles) {
    const cells = columns.map((c) => {
      if (c.id === "*") return `<td><button data-allbit="${key}" data-v="1">All on</button> <button data-allbit="${key}" data-v="0">All off</button></td>`;
      const [, f] = findField(c.settings, key);
      return `<td>${f ? settingWidget(c.id, null, f) : `<span class="muted small">n/a</span>`}</td>`;
    });
    if (columns.some((c) => c.id !== "*" && findField(c.settings, key)[1])) rows.push(`<tr><td><b>${esc(label)}</b><div class="muted small">${esc(desc)}</div></td>${cells.join("")}</tr>`);
  }
  for (const [key, label] of CURATED.selects) {
    const cells = columns.map((c) => {
      if (c.id === "*") {
        const any = columns.find((x) => x.id !== "*" && findField(x.settings, key)[1]);
        const f = any && findField(any.settings, key)[1];
        return `<td>${f ? settingWidget("*", null, f) : ""}</td>`;
      }
      const [, f] = findField(c.settings, key);
      return `<td>${f ? settingWidget(c.id, null, f) : `<span class="muted small">n/a</span>`}</td>`;
    });
    rows.push(`<tr><td><b>${esc(label)}</b></td>${cells.join("")}</tr>`);
  }
  for (const [addr, label] of CURATED.numbers) {
    let any = null;
    const cells = columns.map((c) => {
      if (c.id === "*") return null;
      const e = c.settings.find((x) => x.addr === addr && x.type === "number");
      if (e) any = e;
      return `<td>${e ? settingWidget(c.id, e) : `<span class="muted small">n/a</span>`}</td>`;
    });
    if (!any) continue;
    const allIdx = columns.findIndex((c) => c.id === "*");
    if (allIdx >= 0) cells[allIdx] = `<td>${settingWidget("*", { ...any, value: any.value })}</td>`;
    rows.push(`<tr><td><b>${esc(label)}</b><div class="muted small">reg ${addr} · ${esc(any.unit === "raw" ? "raw value" : any.unit)}</div></td>${cells.join("")}</tr>`);
  }
  return `<div style="overflow-x:auto"><table>${head}${rows.join("")}</table></div>`;
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-allbit]");
  if (!b) return;
  const val = b.dataset.v === "1";
  await setOn(invs().map((d) => d.id), { type: "bit", key: b.dataset.allbit, value: val }).then(() => toast(`${b.dataset.allbit} → ${val} on all inverters`)).catch(() => {});
  if (current?.reload) current.reload();
});

// ------------------------------------------------------------------ charge-now panel
function chargePanelHtml(scope) {
  return `
  <div class="card">
    <h2>⚡ Charge batteries from the grid now</h2>
    <p class="muted small">Applies to ${scope === "*" ? "<b>all inverters</b>" : "this inverter"}. Two ways, use whichever your firmware likes:</p>
    <div class="grid g2">
      <div class="card tight">
        <b>Quick Charge</b> <span class="chip">EG4 native</span>
        <p class="muted small">Same as the portal's Quick Charge button (holding reg 233 bit 0 + duration reg 234).</p>
        <div class="row"><label class="field">Duration (min, blank = firmware default)<input type="number" min="1" max="1440" data-qc-min placeholder="60"></label></div>
        <div class="row" style="margin-top:10px"><button class="primary" data-qc="start" data-scope="${scope}">Start Quick Charge</button><button data-qc="stop" data-scope="${scope}">Stop</button></div>
      </div>
      <div class="card tight">
        <b>AC Charge Boost</b> <span class="chip">auto-restore</span>
        <p class="muted small">Turns on AC charge with a 00:00–23:59 window at the power and SOC you pick. Your original settings are saved and restored when you stop or the timer ends (even after a restart).</p>
        <div class="row">
          <label class="field">Power (kW)<input type="number" step="0.1" min="0.5" max="15" value="10" data-b-kw></label>
          <label class="field">Target SOC %<input type="number" min="10" max="101" value="100" data-b-soc></label>
          <label class="field">Minutes (0 = until stopped)<input type="number" min="0" max="1440" value="120" data-b-min></label>
        </div>
        <div class="row" style="margin-top:10px"><button class="primary" data-boost="start" data-scope="${scope}">Start Boost</button><button data-boost="stop" data-scope="${scope}">Stop &amp; restore</button></div>
        <div class="small muted" data-boost-status></div>
      </div>
    </div>
    <details style="margin-top:10px"><summary>Quick discharge (cloud only)</summary>
      <p class="muted small">No local register is known for Quick Discharge, so this one goes through your EG4 account (Setup → Cloud). Forced discharge (Controls) works locally.</p>
      <button data-qd="start" data-scope="${scope}">Start quick discharge</button> <button data-qd="stop" data-scope="${scope}">Stop</button>
    </details>
  </div>`;
}
function boostStatus(scope) {
  const b = S?.system?.boost || {};
  const ids = scope === "*" ? Object.keys(b) : Object.keys(b).filter((i) => i === scope);
  if (!ids.length) return "No boost running.";
  return ids.map((i) => {
    const x = b[i]; const left = x.until ? Math.max(0, Math.round((x.until - Date.now() / 1000) / 60)) + " min left" : "until stopped";
    return `● ${esc(dev(i)?.name || i)}: ${x.power_kw} kW → ${x.soc}% (${left})`;
  }).join("<br>");
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-qc],button[data-boost],button[data-qd]");
  if (!b) return;
  const inner = b.closest(".card");
  const card = inner.parentElement.closest(".card") || inner;
  const scope = b.dataset.scope;
  const ids = scope === "*" ? invs().map((d) => d.id) : [scope];
  let body;
  if (b.dataset.qc) {
    const m = $("[data-qc-min]", card)?.value;
    body = b.dataset.qc === "start" ? { action: "quick_charge_start", minutes: m ? Number(m) : null } : { action: "quick_charge_stop" };
  } else if (b.dataset.boost) {
    body = b.dataset.boost === "start"
      ? { action: "boost_start", power_kw: Number($("[data-b-kw]", card).value), soc: Number($("[data-b-soc]", card).value), minutes: Number($("[data-b-min]", card).value) }
      : { action: "boost_stop" };
    if (b.dataset.boost === "start" && !(await confirmBox("Start AC charge boost?", `This writes AC-charge settings on ${ids.length} inverter(s) and charges from the grid at ${body.power_kw} kW each until ${body.soc}% SOC. Original settings are restored afterwards.`, "Start boost"))) return;
  } else {
    body = { action: b.dataset.qd === "start" ? "quick_discharge_start" : "quick_discharge_stop" };
  }
  b.disabled = true;
  try {
    const r = await run(() => post("/api/group", { op: "action", ids, ...body }));
    const bad = Object.entries(r.results).filter(([, x]) => !x.ok);
    if (bad.length) toast(bad.map(([i, x]) => `${dev(i)?.name || i}: ${x.error}`).join("; "), true);
    else toast("Done on " + ids.length + " inverter(s)");
    await refreshState();
  } catch { /* toasted */ } finally { b.disabled = false; }
});

// ------------------------------------------------------------------ OVERVIEW
function flowSvg(sys) {
  const nInv = invs().length;
  const dur = (w) => (Math.abs(w) < 20 ? 0 : Math.max(0.35, 2.4 - Math.log10(Math.abs(w)) * 0.45));
  const wire = (id, d, color, w, rev) => `<path class="wire" d="${d}"/><path class="dash ${dur(w) ? "" : "off"} ${rev ? "rev" : ""}" id="${id}" d="${d}" stroke="${color}" style="animation-duration:${dur(w) || 1}s"/>`;
  const node = (x, y, label, val, color, sub = "") => `<g class="node" transform="translate(${x},${y})"><rect x="-80" y="-34" width="160" height="68" rx="14"/>
      <text class="l" x="0" y="-12" text-anchor="middle">${label}</text><text class="v" x="0" y="10" text-anchor="middle" fill="${color}">${val}</text>
      <text class="l" x="0" y="26" text-anchor="middle" style="text-transform:none">${sub}</text></g>`;
  const grid = sys.grid, bat = sys.battery;
  const genOn = (sys.generator || 0) > 20;
  return `<svg class="flow" viewBox="0 0 900 ${genOn ? 470 : 430}">
    ${genOn ? wire("w-gen", "M 450 395 L 450 258", "var(--gen)", sys.generator, false) + node(450, 410, "Generator", W(sys.generator), "var(--gen)", "running") : ""}
    ${wire("w-pv", "M 170 70 C 300 70, 330 200, 375 205", "var(--pv)", sys.pv, false)}
    ${wire("w-bat", "M 170 370 C 300 370, 330 230, 375 225", "var(--bat)", bat, bat > 0)}
    ${wire("w-grid", "M 730 70 C 600 70, 570 200, 525 205", "var(--grid)", grid, grid < 0)}
    ${wire("w-load", "M 525 225 C 570 230, 600 370, 730 370", "var(--load)", sys.load, false)}
    ${node(90, 70, "Solar", W(sys.pv), "var(--pv)")}
    ${node(90, 370, "Battery", W(Math.abs(bat)), "var(--bat)", `${N(sys.soc)}% · ${bat > 20 ? "charging" : bat < -20 ? "discharging" : "idle"}`)}
    ${node(810, 70, "Grid", W(Math.abs(grid)), "var(--grid)", grid > 20 ? "importing" : grid < -20 ? "exporting" : "")}
    ${node(810, 370, "Home", W(sys.load), "var(--load)", sys.has_gridboss ? "via GridBOSS" : "")}
    <g class="node" transform="translate(450,215)"><rect x="-75" y="-42" width="150" height="84" rx="16" style="stroke:var(--accent)"/>
      <text class="l" x="0" y="-16" text-anchor="middle">${sys.has_gridboss ? "GridBOSS +" : ""}</text>
      <text class="v" x="0" y="6" text-anchor="middle">${nInv} × Inverter${nInv === 1 ? "" : "s"}</text>
      <text class="l" x="0" y="26" text-anchor="middle" style="text-transform:none">${sys.generator ? "Gen " + W(sys.generator) : ""}</text></g>
  </svg>`;
}

const PAGES = {};
PAGES.overview = (el) => {
  const draw = () => {
    if (!S) { el.innerHTML = `<div class="empty">Loading…</div>`; return; }
    const sys = S.system;
    if (!S.devices.length) {
      el.innerHTML = `<div class="card empty"><h2>No devices yet</h2><p>Add your FlexBOSS inverters and GridBOSS under <a href="#/setup">Setup</a>, or turn on the simulator there to explore.</p></div>`;
      return;
    }
    const sp = Object.entries(sys.smart_ports || {});
    el.innerHTML = `
      ${S.simulator ? `<div class="banner info">Simulator mode is on — simulated FlexBOSS21 ×2 + GridBOSS. Turn it off in Setup.</div>` : ""}
      ${Object.keys(sys.boost || {}).length ? `<div class="banner warn">AC charge boost active: ${boostStatus("*")}</div>` : ""}
      ${kpiRow(sys)}
      <div class="grid g2 ov-main">
        <div class="card ov-flow">${flowSvg(sys)}</div>
        <div class="grid ov-right">
          <div class="card">
            <h2>Devices</h2>
            <table>${S.devices.map((d) => `<tr>
              <td><span class="status-dot ${d.status}"></span></td>
              <td><a href="#/device/${d.id}">${esc(d.name)}</a><div class="muted small">${esc(d.info.model || d.kind)} · ${esc(d.serial)} · ${esc(d.transport)}</div></td>
              <td class="num">${d.kind === "inverter" ? `${W(P(d, "pv_total_power"))} PV<br><span class="muted small">${N(P(d, "battery_soc"))}% · ${W(P(d, "battery_power"))}</span>` : `${W(P(d, "grid_power"))} grid<br><span class="muted small">${W(S.system.load)} home · ${W(P(d, "ups_power"))} backup</span>`}</td>
              <td class="muted small">${d.status === "online" ? ago(d.last_ok) : esc(d.error || d.status)}</td></tr>`).join("")}</table>
          </div>
          ${sp.length ? `<div class="card"><h2>GridBOSS smart ports</h2><div class="grid g4">${sp.map(([p, w]) => {
            const mode = gbs()[0]?.snapshot?.port_modes?.[p];
            return `<div class="card tight"><div class="muted small">Port ${p} · ${["Unused", "Smart Load", "AC Couple"][mode] ?? "?"}</div><div style="font-size:18px;font-weight:650">${W(w)}</div></div>`;
          }).join("")}</div></div>` : ""}
          <div class="card"><h2>Quick actions</h2>
            <div class="row"><a class="btn" href="#/controls">⚡ Charge from grid / all controls</a><a class="btn" href="#/charts">📈 Charts</a></div>
          </div>
        </div>
      </div>`;
  };
  draw();
  return { update: draw };
};

// ------------------------------------------------------------------ CONTROLS (system-wide)
PAGES.controls = (el) => {
  const load = async () => {
    el.innerHTML = `<h1>System controls</h1>${chargePanelHtml("*")}${gbs().length ? `<div class="card" style="margin-top:14px" data-gen><h2>GridBOSS generator</h2><div class="muted small">Reading…</div></div>` : ""}<div class="card" style="margin-top:14px"><h2>All inverters</h2><div data-tbl class="muted">Reading settings from every inverter…</div></div><div class="card" style="margin-top:14px" data-rst></div>`;
    if (gbs().length) loadGenerator($("[data-gen]", el));
    restartCard($("[data-rst]", el));
    $("[data-boost-status]", el).innerHTML = boostStatus("*");
    const cols = [];
    for (const d of invs()) {
      try { const s = await getSettings(d.id, true); cols.push({ id: d.id, name: d.name, settings: s.settings }); }
      catch (e) { cols.push({ id: d.id, name: d.name + " (error)", settings: [] }); }
    }
    if (!cols.length) { $("[data-tbl]", el).innerHTML = "No inverters online."; return; }
    if (cols.length > 1) cols.push({ id: "*", name: "Apply to all", settings: [] });
    $("[data-tbl]", el).classList.remove("muted");
    $("[data-tbl]", el).innerHTML = `<p class="muted small">Values are read live from each inverter. In a parallel system set the same value on every unit (use "Apply to all"). Everything else is under each device's <b>All settings</b> tab.</p>${curatedHtml(cols)}`;
  };
  if (!S) { setTimeout(() => route(), 500); return; }
  load();
  let n = 0;
  return { update: () => { const s = $("[data-boost-status]", el); if (s) s.innerHTML = boostStatus("*"); const g = $("[data-gen]", el); if (g && ++n % 3 === 0) loadGenerator(g); }, reload: load };
};

function restartCard(box) {
  const list = devs();
  box.innerHTML = `<h2>Restart &amp; reconnect</h2>
    <p class="muted small"><b>Restart</b> reboots an inverter, the same as "Restart inverter" in the EG4 portal (reg 11 bit 7). Expect a short power interruption on its outputs while it restarts, and restart parallel units one at a time.
    <b>Reconnect</b> only drops and re-opens this app's link to a device or dongle, which fixes a stuck connection without touching the hardware. The GridBOSS and the dongles have no documented remote reboot; power-cycle them by hand if Reconnect doesn't help.</p>
    ${list.length ? `<table><thead><tr><th>Device</th><th>Kind</th><th>Status</th><th></th></tr></thead><tbody>${list.map((d) => `<tr>
      <td>${esc(d.name)}</td><td>${d.kind === "gridboss" ? "GridBOSS" : d.kind === "inverter" ? "Inverter" : esc(d.kind || "?")}</td><td>${esc(d.status || "?")}</td>
      <td style="text-align:right;white-space:nowrap">${d.kind === "inverter" ? `<button class="danger" data-reboot="${d.id}" ${d.status !== "online" ? "disabled" : ""}>Restart</button> ` : ""}<button data-recon="${d.id}">Reconnect</button></td></tr>`).join("")}</tbody></table>` : `<div class="muted">No devices configured.</div>`}`;
  $$("[data-recon]", box).forEach((b) => (b.onclick = async () => {
    b.disabled = true;
    try { await run(() => post(`/api/devices/${b.dataset.recon}/action`, { action: "reconnect" }), "Reconnecting…"); }
    catch { /* toasted */ } finally { setTimeout(() => restartCard(box), 3000); }
  }));
  $$("[data-reboot]", box).forEach((b) => (b.onclick = async () => {
    const d = devs().find((x) => x.id === b.dataset.reboot);
    const par = d?.info?.parallel_number;
    if (!(await confirmBox(`Restart ${d?.name || "inverter"}?`,
      `The inverter reboots and its outputs (including backed-up loads) may drop for a short time.${par ? " It's in a parallel system, so restart one unit at a time and let each come back first." : ""} It reconnects here on its own within a minute or two.`,
      "Restart", true))) return;
    b.disabled = true;
    const send = (force) => post(`/api/devices/${d.id}/action`, { action: "reboot", force });
    try { await run(() => send(false), "Restart sent"); }
    catch (e) {
      if (/grid is down/i.test(e.message || "") && await confirmBox("Grid is down — restart anyway?",
        "The grid is down, so the inverter is the only power source for your backed-up loads. Restarting it now will cut power to them until it's back.", "Restart anyway", true)) {
        try { await run(() => send(true), "Restart sent"); } catch { /* toasted */ }
      }
    } finally { setTimeout(() => restartCard(box), 3000); }
  }));
}

async function loadGenerator(box) {
  let list;
  try { list = await api("/api/generator"); } catch (e) { box.innerHTML = `<h2>GridBOSS generator</h2><div class="banner bad small">${esc(e.message)}</div>`; return; }
  box.innerHTML = `<h2>GridBOSS generator</h2>` + list.map((g) => {
    const running = (g.power || 0) > 20 || (g.voltage || 0) > 50;
    const remote = g.remote_ctrl;
    return `<div class="row between" style="align-items:flex-start;gap:16px">
      <div><div style="font-size:22px;font-weight:650" class="${running ? "c-gen" : "muted"}">${running ? "● Running" : "○ Not running"}</div>
        <div class="small muted">${esc(g.name)} · ${W(g.power)} (L1 ${W(g.l1)} / L2 ${W(g.l2)}) · ${N(g.voltage)} V · ${N(g.frequency, 2)} Hz</div>
        <div class="small muted">Remote start command (reg 225): <b>${remote == null ? "?" : remote ? "ON" : "off"}</b> · warm-up ${g.warmup ?? "?"} · cool-down ${g.cooldown ?? "?"} · remote auto turn-off ${g.auto_off ?? "?"} (raw)</div>
        ${g.error ? `<div class="small" style="color:var(--danger)">${esc(g.error)}</div>` : ""}</div>
      <div class="row"><button class="primary" data-genstart="${g.id}" ${g.status !== "online" ? "disabled" : ""}>Start generator</button><button class="danger" data-genstop="${g.id}" ${g.status !== "online" ? "disabled" : ""}>Stop generator</button></div></div>`;
  }).join("") + `<p class="muted small">Writes the GridBOSS remote generator control (MIDBOX_HOLD_GEN_REMOTE_CTRL, reg 225): 1 = start, 0 = stop. Your generator must be wired to the GridBOSS two-wire start contacts with remote/auto start enabled. Warm-up, cool-down and auto turn-off times are the GridBOSS's own settings (GridBOSS → Generator).</p>`;
  $$("[data-genstart],[data-genstop]", box).forEach((b) => (b.onclick = async () => {
    const start = b.dataset.genstart !== undefined;
    const id = b.dataset.genstart || b.dataset.genstop;
    if (!(await confirmBox(start ? "Start the generator?" : "Stop the generator?", start ? "This sends the remote start signal through the GridBOSS. Make sure the generator is safe to run (fuel, ventilation, nobody servicing it)." : "This clears the GridBOSS remote start signal. The generator stops after its cool-down.", start ? "Start" : "Stop", start))) return;
    b.disabled = true;
    try { await run(() => post(`/api/devices/${id}/action`, { action: start ? "generator_start" : "generator_stop" }), start ? "Generator start sent" : "Generator stop sent"); }
    catch { /* toasted */ } finally { b.disabled = false; setTimeout(() => loadGenerator(box), 1500); }
  }));
}

// ------------------------------------------------------------------ DEVICES
PAGES.devices = (el) => {
  const draw = () => {
    if (!S) return;
    el.innerHTML = `<h1>Devices</h1><div class="grid g3">${S.devices.map((d) => `
      <a class="card" href="#/device/${d.id}" style="text-decoration:none;color:inherit">
        <div class="row between"><b>${esc(d.name)}</b><span class="pill ${d.status === "online" ? "ok" : d.status === "connecting" ? "warn" : "bad"}">${d.status}</span></div>
        <div class="muted small" style="margin:6px 0">${esc(d.info.model || d.kind)} · S/N ${esc(d.serial)} · ${esc(d.transport)} ${esc(d.host)}</div>
        <div class="kv small"><div>Firmware</div><div class="mono">${esc(d.info.firmware || "–")}</div>
        ${d.kind === "inverter" ? `<div>Parallel group</div><div>${d.info.parallel_number ?? "–"} / phase ${d.info.parallel_phase ?? "–"}</div><div>PV</div><div>${W(P(d, "pv_total_power"))}</div><div>Battery</div><div>${N(P(d, "battery_soc"))}% · ${W(P(d, "battery_power"))}</div>`
          : `<div>Grid</div><div>${W(P(d, "grid_power"))}</div><div>Home load (balance)</div><div>${W(S.system.load)}</div>`}
        </div>${d.error ? `<div class="banner bad small" style="margin:8px 0 0">${esc(d.error)}</div>` : ""}
      </a>`).join("") || `<div class="card empty">No devices. Add them in <a href="#/setup">Setup</a>.</div>`}</div>`;
  };
  draw();
  return { update: draw };
};

const LIVE_GROUPS = [
  ["Solar", /^pv\d_|^pv_total/],
  ["Battery", /^battery_|^bms_/],
  ["Grid", /^grid_|power_to_grid|power_to_user|power_from_grid/],
  ["Inverter / EPS", /^inverter_|^eps_|^rectifier|power_factor|^bus|^output|consumption|load/],
  ["Energy", /^energy_|^total_energy/],
  ["Generator", /^generator/],
  ["Temperatures", /temperature/],
  ["Status", /status|fault|warning|running|link|firmware|model|^has_|supports_|^is_/],
];
function liveGroups(props) {
  const used = new Set();
  const out = LIVE_GROUPS.map(([name, re]) => {
    const items = Object.entries(props).filter(([k, v]) => re.test(k) && !used.has(k) && v !== null && v !== "").map(([k, v]) => { used.add(k); return [k, v]; });
    return [name, items];
  });
  out.push(["Other", Object.entries(props).filter(([k, v]) => !used.has(k) && v !== null && v !== "")]);
  return out.filter(([, i]) => i.length);
}
const fmtVal = (k, v) => typeof v === "boolean" ? (v ? "yes" : "no") : typeof v === "number" ? (/power|_w$/.test(k) && !/factor|limit|percent|kw/.test(k) ? W(v) : N(v, 2)) : esc(v);

PAGES.device = (el, [id, tab = "live"]) => {
  const d0 = dev(id);
  if (!d0) { el.innerHTML = `<div class="empty">Unknown device. <a href="#/devices">Back</a></div>`; return; }
  const tabs = d0.kind === "inverter" ? ["live", "batteries", "controls", "settings", "schedules", "registers"] : ["live", "ports", "registers"];
  el.innerHTML = `<div class="row between"><h1>${esc(d0.name)} <span class="muted small">${esc(d0.info.model || d0.kind)} · ${esc(d0.serial)}</span></h1>
      <div class="row"><button data-refresh>Refresh now</button><a class="btn" href="/api/devices/${id}/backup">Backup settings</a></div></div>
    <div class="tabs">${tabs.map((t) => `<a href="#/device/${id}/${t}" class="${t === tab ? "active" : ""}">${t[0].toUpperCase() + t.slice(1)}</a>`).join("")}</div><div data-body></div>`;
  $("[data-refresh]", el).onclick = () => run(() => post(`/api/devices/${id}/action`, { action: "refresh" }), "Refreshing…");
  const body = $("[data-body]", el);
  const T = DEVICE_TABS[tab] || DEVICE_TABS.live;
  return T(body, id);
};

const DEVICE_TABS = {};
DEVICE_TABS.live = (el, id) => {
  const draw = () => {
    const d = dev(id);
    if (!d) return;
    const props = d.snapshot?.props || {};
    if (!Object.keys(props).length) { el.innerHTML = `<div class="card">${d.status}: ${esc(d.error || "waiting for first poll…")}</div>`; return; }
    el.innerHTML = `<div class="grid g3">${liveGroups(props).map(([g, items]) => `<div class="card"><h2>${g}</h2><div class="kv small">${items.map(([k, v]) => `<div>${esc(k.replace(/_/g, " "))}</div><div>${fmtVal(k, v)}</div>`).join("")}</div></div>`).join("")}</div>
      <details style="margin-top:14px"><summary>Raw snapshot JSON</summary><pre class="card mono small" style="white-space:pre-wrap">${esc(JSON.stringify(d.snapshot, null, 1))}</pre></details>`;
  };
  draw();
  return { update: draw };
};

DEVICE_TABS.batteries = (el, id) => {
  const draw = () => {
    const b = dev(id)?.snapshot?.battery;
    if (!b) { el.innerHTML = `<div class="card empty">No battery data (yet).</div>`; return; }
    const mods = b.batteries || [];
    el.innerHTML = `<div class="grid g4" style="margin-bottom:14px">
      <div class="card kpi"><div class="label">SOC / SOH</div><div class="val c-bat">${N(b.soc)}% <span class="muted small">SOH ${N(b.soh)}%</span></div></div>
      <div class="card kpi"><div class="label">Voltage / current</div><div class="val">${N(b.voltage, 2)} V</div><div class="sub">${N(b.current, 1)} A · ${esc(b.status || "")}</div></div>
      <div class="card kpi"><div class="label">Capacity</div><div class="val">${N(b.current_capacity, 0)} / ${N(b.max_capacity, 0)} Ah</div><div class="sub">${b.battery_count ?? mods.length} modules · ${b.cycle_count ?? "–"} cycles</div></div>
      <div class="card kpi"><div class="label">BMS limits</div><div class="val">${N(b.bms_charge_current_limit)} / ${N(b.bms_discharge_current_limit)} A</div><div class="sub">charge ${N(b.bms_charge_voltage_ref)} V · cut-off ${N(b.bms_discharge_cutoff)} V</div></div>
    </div>
    <div class="card" style="overflow-x:auto"><table><tr><th>#</th><th>Serial</th><th>SOC</th><th>SOH</th><th>V</th><th>A</th><th>Ah</th><th>Cycles</th><th>Cell V min/max</th><th>Cell °C min/max</th><th>FW</th></tr>
      ${mods.map((m) => `<tr><td>${m.battery_index + 1}</td><td class="mono">${esc(m.serial_number)}</td><td class="num">${N(m.soc)}%</td><td class="num">${N(m.soh)}%</td><td class="num">${N(m.voltage, 2)}</td><td class="num">${N(m.current, 1)}</td>
        <td class="num">${N(m.current_capacity, 0)}/${N(m.max_capacity, 0)}</td><td class="num">${m.cycle_count}</td><td class="num">${N(m.min_cell_voltage, 3)} / ${N(m.max_cell_voltage, 3)} <span class="muted small">Δ${N((m.max_cell_voltage - m.min_cell_voltage) * 1000, 0)} mV</span></td>
        <td class="num">${N(m.min_cell_temperature)} / ${N(m.max_cell_temperature)}</td><td class="mono">${esc(m.firmware_version)}</td></tr>`).join("")}</table></div>`;
  };
  draw();
  return { update: draw };
};

DEVICE_TABS.controls = (el, id) => {
  const load = async () => {
    el.innerHTML = chargePanelHtml(id) + `<div class="card" style="margin-top:14px"><h2>Controls</h2><div data-c class="muted">Reading…</div></div>`;
    $("[data-boost-status]", el).innerHTML = boostStatus(id);
    try {
      const s = await getSettings(id, true);
      $("[data-c]", el).classList.remove("muted");
      $("[data-c]", el).innerHTML = curatedHtml([{ id, name: "Value", settings: s.settings }]);
    } catch (e) { $("[data-c]", el).textContent = e.message; }
  };
  load();
  return { update: () => { const s = $("[data-boost-status]", el); if (s) s.innerHTML = boostStatus(id); }, reload: load };
};

const CAT_LABELS = { function: "Functions & modes", battery: "Battery", power: "Power & charging", grid: "Grid", schedule: "Schedules", generator: "Generator", system: "System", output: "Output / EPS", reactive: "Reactive power", other: "Other" };
DEVICE_TABS.settings = (el, id) => {
  const load = async (force) => {
    el.innerHTML = `<div class="muted">Reading every holding register…</div>`;
    let s;
    try { s = (await getSettings(id, force)).settings; } catch (e) { el.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`; return; }
    const cats = {};
    s.filter((e) => e.type !== "time").forEach((e) => (cats[e.category] ||= []).push(e));
    el.innerHTML = `<div class="banner info small">Every parameter pylxpweb can name (the same keys the EG4 portal uses). Values marked <b>raw</b> are written exactly as entered — the hint shows the likely meaning. Placeholder bits whose function isn't verified are read-only here; use the Registers tab if you really need them. Schedules have their own tab.</div>
      <div class="row" style="margin-bottom:12px"><input class="wide" placeholder="Filter (e.g. charge, SOC, export, 105)…" data-filter style="max-width:420px"><button data-reload>Re-read</button></div>
      ${Object.entries(cats).map(([c, list]) => `<div class="card" style="margin-bottom:14px" data-cat><h2>${CAT_LABELS[c] || c}</h2>${list.map((e) => {
        if (e.type === "bits") return `<div class="ctl" data-search="${esc((e.keys.join(" ") + " " + e.addr).toLowerCase())}" style="display:block"><div class="t">Register ${e.addr} <span class="muted small mono">0x${e.raw.toString(16).padStart(4, "0")}</span></div>
          <div class="bits">${e.fields.map((f) => `<div class="ctl"><div><div>${esc(f.label)}${f.placeholder ? ' <span class="chip">unverified</span>' : ""}</div><div class="d mono">${esc(f.key)}${f.description ? " — " + esc(f.description) : ""}</div></div>${settingWidget(id, e, f)}</div>`).join("")}</div></div>`;
        return `<div class="ctl" data-search="${esc((e.key + " " + e.label + " " + e.description + " " + e.addr).toLowerCase())}"><div><div class="t">${esc(e.label)} ${e.confirmed ? "" : '<span class="chip">raw</span>'}</div>
          <div class="d"><span class="mono">reg ${e.addr} · ${esc(e.key)}</span>${e.description ? " — " + esc(e.description) : ""}${e.hint ? ` <i>(${esc(e.hint)})</i>` : ""}</div></div><div class="row">${settingWidget(id, e)}</div></div>`;
      }).join("")}</div>`).join("")}`;
    $("[data-reload]", el).onclick = () => load(true);
    $("[data-filter]", el).oninput = (ev) => {
      const q = ev.target.value.toLowerCase();
      $$("[data-search]", el).forEach((r) => (r.style.display = !q || r.dataset.search.includes(q) ? "" : "none"));
    };
  };
  load(false);
  return { reload: () => load(true) };
};

DEVICE_TABS.schedules = (el, id) => {
  const load = async (force) => {
    el.innerHTML = `<div class="muted">Reading schedules…</div>`;
    let s;
    try { s = (await getSettings(id, force)).settings; } catch (e) { el.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`; return; }
    const fams = {};
    s.filter((e) => e.type === "time").forEach((e) => {
      const f = (fams[e.schedule] ||= { label: e.label.split(" — ")[0], wins: {} });
      (f.wins[e.window] ||= {})[e.edge] = e;
    });
    el.innerHTML = `<div class="banner info small">Each window is start → end (24 h). 00:00 → 00:00 means the window is unused. Times are written one register at a time (EG4 firmware rejects multi-register writes here). Also check that the matching function is enabled in Controls (e.g. <b>AC charge from grid</b>) and, for AC charge, that "AC charge based on" includes Time.</div>
      <div class="grid g2">${Object.entries(fams).map(([k, f]) => `<div class="card"><h2>${esc(f.label)}</h2><table><tr><th>Window</th><th>Start</th><th>End</th><th></th></tr>
        ${Object.entries(f.wins).map(([w, x]) => `<tr><td>${w}</td><td><input type="time" value="${x.start?.value}" data-s="${x.start?.addr}"></td><td><input type="time" value="${x.end?.value}" data-e="${x.end?.addr}"></td>
          <td><button data-savewin data-st="${x.start?.addr}" data-ea="${x.end?.addr}">Save</button> <button data-clearwin data-st="${x.start?.addr}" data-ea="${x.end?.addr}">Clear</button></td></tr>`).join("")}</table></div>`).join("")}</div>
      <div class="row" style="margin-top:12px"><label class="row small"><input type="checkbox" data-all> Apply to all inverters</label></div>`;
    el.onclick = async (ev) => {
      const b = ev.target.closest("button[data-savewin],button[data-clearwin]");
      if (!b) return;
      const tr = b.closest("tr");
      const sv = b.dataset.clearwin !== undefined ? "00:00" : $(`[data-s]`, tr).value;
      const evv = b.dataset.clearwin !== undefined ? "00:00" : $(`[data-e]`, tr).value;
      const ids = $("[data-all]", el).checked ? invs().map((d) => d.id) : [id];
      try {
        await setOn(ids, { type: "time", addr: Number(b.dataset.st), value: sv });
        await setOn(ids, { type: "time", addr: Number(b.dataset.ea), value: evv });
        toast(`Window saved (${sv}–${evv}) on ${ids.length} inverter(s)`);
        load(true);
      } catch { /* toasted */ }
    };
  };
  load(false);
};

DEVICE_TABS.registers = (el, id) => {
  el.innerHTML = `<div class="banner warn small"><b>Raw register access.</b> Reads are harmless. Writes go straight to the device with no validation — a wrong value can stop the inverter, disable backup or violate your interconnection agreement. Make a <a href="/api/devices/${id}/backup">settings backup</a> first.</div>
    <div class="row card tight" style="margin-bottom:12px">
      <select data-space><option value="holding">Holding (settings)</option><option value="input">Input (live, read-only)</option></select>
      <label class="field">Start<input type="number" value="0" min="0" data-start></label>
      <label class="field">Count<input type="number" value="80" min="1" max="200" data-count></label>
      <button class="primary" data-read>Read</button>
      <label class="row small"><input type="checkbox" data-arm> Enable writes</label>
    </div><div data-out></div>`;
  const read = async () => {
    const space = $("[data-space]", el).value;
    const r = await run(() => api(`/api/devices/${id}/registers?space=${space}&start=${$("[data-start]", el).value}&count=${$("[data-count]", el).value}`));
    $("[data-out]", el).innerHTML = `<div class="card" style="overflow-x:auto"><table class="reg-table"><tr><th>Addr</th><th>Dec</th><th>Hex</th><th>Binary</th><th>Lo/Hi byte</th><th>Name(s)</th>${space === "holding" ? "<th>Write</th>" : ""}</tr>
      ${r.values.map((x) => `<tr><td>${x.addr}</td><td>${x.value}</td><td>0x${x.value.toString(16).padStart(4, "0")}</td><td>${x.value.toString(2).padStart(16, "0").replace(/(.{4})/g, "$1 ")}</td><td>${x.value & 255} / ${x.value >> 8}</td>
        <td class="small" style="font-family:inherit">${esc(x.names.slice(0, 4).join(", "))}${x.names.length > 4 ? ` +${x.names.length - 4}` : ""}</td>
        ${space === "holding" ? `<td><input type="number" min="0" max="65535" value="${x.value}" data-rv="${x.addr}"><button data-rw="${x.addr}">Write</button></td>` : ""}</tr>`).join("")}</table></div>`;
  };
  $("[data-read]", el).onclick = read;
  el.addEventListener("click", async (ev) => {
    const b = ev.target.closest("button[data-rw]");
    if (!b) return;
    if (!$("[data-arm]", el).checked) { toast("Tick 'Enable writes' first", true); return; }
    const a = b.dataset.rw, v = Number($(`[data-rv="${a}"]`, el).value);
    if (!(await confirmBox("Write raw register?", `Write <b>${v}</b> (0x${v.toString(16)}) to holding register <b>${a}</b> on ${esc(dev(id)?.name)}?`, "Write", true))) return;
    const r = await run(() => post(`/api/devices/${id}/registers`, { addr: Number(a), value: v, confirm: true }));
    toast(`Register ${a} read back as ${r.readback[a]}`);
    delete settingsCache[id];
  });
  read();
};

// GridBOSS ports (used in device tab + GridBOSS page)
function gbLiveHtml(d) {
  const p = d.snapshot?.props || {};
  const kv = (l, v) => `<div>${l}</div><div>${v}</div>`;
  return `<div class="grid g4">
    <div class="card kpi"><div class="label">Grid</div><div class="val c-grid">${W(p.grid_power)}</div><div class="sub">L1 ${W(p.grid_l1_power)} · L2 ${W(p.grid_l2_power)}</div></div>
    <div class="card kpi"><div class="label">Load port (CT)</div><div class="val c-load">${W(p.load_power)}</div><div class="sub">L1 ${W(p.load_l1_power)} · L2 ${W(p.load_l2_power)}</div></div>
    <div class="card kpi"><div class="label">UPS / backup</div><div class="val">${W(p.ups_power)}</div><div class="sub">${N(p.ups_voltage)} V</div></div>
    <div class="card kpi"><div class="label">Generator</div><div class="val c-gen">${W(p.generator_power)}</div><div class="sub">${N(p.generator_voltage)} V · ${N(p.generator_frequency, 2)} Hz</div></div>
  </div>
  <div class="card" style="margin-top:14px"><div class="kv small">${kv("Grid voltage", `${N(p.grid_voltage)} V (L1 ${N(p.grid_l1_voltage)} / L2 ${N(p.grid_l2_voltage)})`)}${kv("Grid frequency", N(p.grid_frequency, 2) + " Hz")}${kv("Grid current L1/L2", `${N(p.grid_l1_current)} / ${N(p.grid_l2_current)} A`)}${kv("Off-grid", p.is_off_grid ? "yes" : "no")}${kv("Load today", N(p.e_load_today) + " kWh")}${kv("Grid import / export today", `${N(p.e_to_user_today)} / ${N(p.e_to_grid_today)} kWh`)}</div></div>`;
}
async function gbPortsHtml(id, force) {
  const s = await getSettings(id, force);
  const d = dev(id);
  const gl = { smart_load: "Smart Load", shedding: "Power shedding", ac_couple: "AC Couple" };
  return `<div class="banner info small">Smart-port settings are read and written over the local link (register layout verified on live GridBOSS units by the eg4_web_monitor project). Changing a port to <b>Unused</b> can also clear its Smart Load enable flag.</div>
  <div class="grid g2">${s.ports.map((pt) => {
    const groups = {};
    pt.fields.forEach((f) => (groups[f.group] ||= []).push(f));
    const pw = P(d, `smart_load${pt.port}_power`);
    return `<div class="card port m${pt.mode}"><div class="row between"><h2>Port ${pt.port}</h2><span class="muted">${W(pw)}</span></div>
      <div class="row"><label class="field">Mode<select data-gbmode="${pt.port}" data-gb="${id}">${Object.entries(s.modes).map(([v, l]) => `<option value="${v}" ${Number(v) === pt.mode ? "selected" : ""}>${l}</option>`).join("")}</select></label></div>
      ${Object.entries(groups).map(([g, fs]) => `<details ${(g === "smart_load" && pt.mode === 1) || (g === "ac_couple" && pt.mode === 2) ? "open" : ""}><summary>${gl[g] || g}</summary>${fs.map((f) => `<div class="ctl"><div>${esc(f.label)} <span class="muted small mono">r${f.register}</span></div><div class="row">${
        f.kind === "flag" ? toggle(f.value, `data-gbkey="${f.key}" data-gb="${id}"`) :
        f.kind === "bit" ? `<select data-gbkey="${f.key}" data-gb="${id}"><option value="1" ${f.value ? "selected" : ""}>SOC / Volt</option><option value="0" ${!f.value ? "selected" : ""}>Time</option></select>` :
        f.kind === "time" ? `<input type="time" value="${f.value}" data-gbin="${f.key}"><button data-gbset="${f.key}" data-gb="${id}">Set</button>` :
        `<input type="number" step="${f.kind === "word" ? 0.1 : 1}" value="${f.value}" data-gbin="${f.key}"><span class="muted small">${f.unit}</span><button data-gbset="${f.key}" data-gb="${id}">Set</button>`
      }</div></div>`).join("")}</details>`).join("")}</div>`;
  }).join("")}</div>
  <div class="card" style="margin-top:14px"><h2>Generator (raw values)</h2><p class="muted small">Names come from the EG4 cloud; local scaling is not verified, so values are raw. Remote generator start (225) is read-only on purpose.</p>
  <table>${s.generator.map((g) => `<tr><td>${esc(g.label)}</td><td class="mono">r${g.register}</td><td>${g.writable ? `<input type="number" value="${g.raw ?? ""}" data-gbin="GEN_${g.register}"><button data-gbset="GEN_${g.register}" data-gb="${id}">Set</button>` : g.raw}</td></tr>`).join("")}</table></div>`;
}
document.addEventListener("change", async (ev) => {
  const t = ev.target;
  const id = t.dataset.gb;
  if (!id) return;
  let key, value;
  if (t.dataset.gbmode) {
    key = "PORT_MODE_" + t.dataset.gbmode; value = Number(t.value);
    if (value === 0 && !(await confirmBox("Set port to Unused?", "This can clear the port's separate Smart Load enable flag. Continue?", "Set Unused", true))) return;
  } else if (t.dataset.gbkey) {
    key = t.dataset.gbkey; value = t.type === "checkbox" ? t.checked : Number(t.value);
  } else return;
  try { await run(() => post(`/api/devices/${id}/set`, { key, value }), "GridBOSS updated"); delete settingsCache[id]; } catch { if (t.type === "checkbox") t.checked = !t.checked; }
});
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-gbset]");
  if (!b) return;
  const inp = $(`[data-gbin="${b.dataset.gbset}"]`, b.parentElement);
  const value = inp.type === "time" ? inp.value : Number(inp.value);
  await run(() => post(`/api/devices/${b.dataset.gb}/set`, { key: b.dataset.gbset, value }), "GridBOSS updated").catch(() => {});
  delete settingsCache[b.dataset.gb];
});

DEVICE_TABS.ports = (el, id) => {
  el.innerHTML = `<div class="muted">Reading GridBOSS settings…</div>`;
  gbPortsHtml(id, true).then((h) => (el.innerHTML = h)).catch((e) => (el.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`));
};
const _gbLiveTab = DEVICE_TABS.live;
DEVICE_TABS.live = (el, id) => {
  if (dev(id)?.kind !== "gridboss") return _gbLiveTab(el, id);
  const draw = () => { const d = dev(id); if (d) el.innerHTML = gbLiveHtml(d) + `<div data-gen></div>`; };
  draw();
  return { update: draw };
};

PAGES.gridboss = (el) => {
  const list = gbs();
  if (!list.length) { el.innerHTML = `<h1>GridBOSS</h1><div class="card empty">No GridBOSS configured. Add it in <a href="#/setup">Setup</a> (it has its own dongle / RS485 port; device kind "auto" detects it).</div>`; return; }
  el.innerHTML = list.map((d) => `<h1>${esc(d.name)}</h1><div data-live="${d.id}"></div><h3>Smart ports</h3><div data-ports="${d.id}" class="muted">Reading…</div>`).join("");
  list.forEach((d) => gbPortsHtml(d.id, true).then((h) => ($(`[data-ports="${d.id}"]`, el).innerHTML = h)).catch((e) => ($(`[data-ports="${d.id}"]`, el).innerHTML = esc(e.message))));
  const draw = () => list.forEach((d) => { const x = dev(d.id); const t = $(`[data-live="${d.id}"]`, el); if (x && t) t.innerHTML = gbLiveHtml(x); });
  draw();
  return { update: draw };
};

// ------------------------------------------------------------------ CHARTS
function lineChart(canvas, xs, series, opts = {}) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const c = canvas.getContext("2d");
  c.scale(dpr, dpr);
  const pad = { l: 58, r: opts.right ? 44 : 12, t: 10, b: 26 };
  const left = series.filter((s) => !s.right), right = series.filter((s) => s.right);
  let min = 0, max = 0;
  left.forEach((s) => s.values.forEach((v) => { if (v != null) { min = Math.min(min, v); max = Math.max(max, v); } }));
  if (max === min) max = min + 1;
  const X = (i) => pad.l + (xs.length < 2 ? 0 : (i / (xs.length - 1)) * (w - pad.l - pad.r));
  const Y = (v) => pad.t + (1 - (v - min) / (max - min)) * (h - pad.t - pad.b);
  const YR = (v) => pad.t + (1 - v / 100) * (h - pad.t - pad.b);
  c.font = "11px system-ui"; c.fillStyle = "#8b98a8"; c.strokeStyle = "#273140"; c.lineWidth = 1;
  for (let k = 0; k <= 4; k++) {
    const v = min + ((max - min) * k) / 4, y = Y(v);
    c.beginPath(); c.moveTo(pad.l, y); c.lineTo(w - pad.r, y); c.stroke();
    c.fillText(opts.fmt ? opts.fmt(v) : N(v), 4, y + 4);
    if (right.length) c.fillText(Math.round(25 * k) + "%", w - pad.r + 6, YR(25 * k) + 4);
  }
  if (min < 0) { c.strokeStyle = "#45536a"; c.beginPath(); c.moveTo(pad.l, Y(0)); c.lineTo(w - pad.r, Y(0)); c.stroke(); }
  const ticks = Math.min(8, xs.length);
  for (let k = 0; k < ticks; k++) {
    const i = Math.round((k / Math.max(1, ticks - 1)) * (xs.length - 1));
    const d = new Date(xs[i] * 1000);
    const lbl = opts.days ? xs[i] : (opts.long ? `${d.getMonth() + 1}/${d.getDate()} ` : "") + d.toTimeString().slice(0, 5);
    c.fillText(lbl, X(i) - 16, h - 8);
  }
  series.forEach((s) => {
    c.strokeStyle = s.color; c.lineWidth = s.width || 1.6; c.beginPath();
    let started = false;
    s.values.forEach((v, i) => { if (v == null) return; const y = s.right ? YR(v) : Y(v); if (!started) { c.moveTo(X(i), y); started = true; } else c.lineTo(X(i), y); });
    c.stroke();
  });
}
function barChart(canvas, labels, series) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const c = canvas.getContext("2d"); c.scale(dpr, dpr);
  const pad = { l: 44, r: 8, t: 10, b: 26 };
  const max = Math.max(1, ...series.flatMap((s) => s.values));
  const gw = (w - pad.l - pad.r) / Math.max(1, labels.length), bw = Math.max(2, (gw * 0.8) / series.length);
  c.font = "11px system-ui"; c.fillStyle = "#8b98a8"; c.strokeStyle = "#273140";
  for (let k = 0; k <= 4; k++) { const y = pad.t + (1 - k / 4) * (h - pad.t - pad.b); c.beginPath(); c.moveTo(pad.l, y); c.lineTo(w - pad.r, y); c.stroke(); c.fillText(N((max * k) / 4), 4, y + 4); }
  labels.forEach((l, i) => {
    series.forEach((s, j) => { const v = s.values[i] || 0, bh = (v / max) * (h - pad.t - pad.b); c.fillStyle = s.color; c.fillRect(pad.l + i * gw + gw * 0.1 + j * bw, h - pad.b - bh, bw - 1, bh); });
    if (labels.length < 16 || i % Math.ceil(labels.length / 12) === 0) { c.fillStyle = "#8b98a8"; c.fillText(l.slice(5), pad.l + i * gw + 2, h - 8); }
  });
}
PAGES.charts = (el) => {
  el.innerHTML = `<div class="row between"><h1>Charts</h1><select data-range><option value="6">6 hours</option><option value="24" selected>24 hours</option><option value="72">3 days</option><option value="168">7 days</option><option value="720">30 days</option></select></div>
    <div class="card"><div class="legend"><span><i style="background:var(--pv)"></i>Solar</span><span><i style="background:var(--bat)"></i>Battery (+charge)</span><span><i style="background:var(--grid)"></i>Grid (+import)</span><span><i style="background:var(--load)"></i>Load</span><span><i style="background:#fff"></i>SOC % (right)</span></div><canvas class="chart" data-c1></canvas></div>
    <div class="card" style="margin-top:14px"><h2>Daily energy (kWh)</h2><div class="legend"><span><i style="background:var(--pv)"></i>Solar</span><span><i style="background:var(--grid)"></i>Import</span><span><i style="background:#2d6fb3"></i>Export</span><span><i style="background:var(--load)"></i>Usage</span></div><canvas class="chart" data-c2></canvas></div>
    <p class="muted small">History is recorded by this container every poll and kept for the number of days set in Setup. It starts when the container starts — no cloud backfill.</p>`;
  const draw = async () => {
    const hours = Number($("[data-range]", el).value);
    const h = await api(`/api/history?hours=${hours}`);
    const r = h.rows;
    const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
    const c1 = $("[data-c1]", el);
    if (!r.length) { if (c1) c1.replaceWith(Object.assign(document.createElement("div"), { className: "empty", textContent: "No history yet — give it a few minutes, then reload this page." })); }
    else if (c1) lineChart($("[data-c1]", el), r.map((x) => x[0]), [
      { values: r.map((x) => x[1]), color: css("--pv") }, { values: r.map((x) => x[2]), color: css("--bat") },
      { values: r.map((x) => x[3]), color: css("--grid") }, { values: r.map((x) => x[4]), color: css("--load") },
      { values: r.map((x) => x[5]), color: "#ffffff", right: true, width: 1 },
    ], { fmt: (v) => W(v), right: true, long: hours > 24 });
    const d = await api(`/api/daily?days=30`);
    if (d.length) barChart($("[data-c2]", el), d.map((x) => x.day), [
      { values: d.map((x) => x.pv), color: css("--pv") }, { values: d.map((x) => x.import), color: css("--grid") },
      { values: d.map((x) => x.export), color: "#2d6fb3" }, { values: d.map((x) => x.usage), color: css("--load") }]);
  };
  $("[data-range]", el).onchange = draw;
  draw().catch((e) => toast(e.message, true));
  let n = 0;
  return { update: () => { if (++n % 10 === 0) draw().catch(() => {}); } };
};

// ------------------------------------------------------------------ FIRMWARE
PAGES.firmware = (el) => {
  const cloudOn = S?.cloud?.enabled;
  el.innerHTML = `<h1>Firmware</h1>
    <div class="banner warn"><b>Why firmware needs the EG4 cloud:</b> EG4 does not publish firmware files. The images live on EG4's servers and are pushed through the dongle, so inverter and GridBOSS updates are requested here but delivered by EG4 (exactly what the portal's Remote Update page does). Everything else in this app is local. During an update: keep grid/PV/battery connected, don't power-cycle, and expect the inverter to restart.</div>
    ${cloudOn ? "" : `<div class="banner bad">EG4 cloud account not configured — add it in <a href="#/setup">Setup → Cloud</a> to check and run updates.</div>`}
    <div class="card"><div class="row between"><h2>Inverters &amp; GridBOSS</h2><button class="primary" data-check ${cloudOn ? "" : "disabled"}>Check for updates</button></div><div data-fw class="muted small">Local firmware codes: ${devs().map((d) => `${esc(d.name)} <span class="mono">${esc(d.info.firmware || "?")}</span>`).join(" · ") || "–"}</div></div>
    <div class="card" style="margin-top:14px"><div class="row between"><h2>Update progress</h2><button data-status ${cloudOn ? "" : "disabled"}>Refresh</button></div><div data-prog class="muted small">–</div></div>
    <div class="card" style="margin-top:14px"><h2>WiFi / Ethernet dongles</h2>
      <p class="small">Dongle firmware is not exposed by any EG4 API — EG4 updates it from the <b>EG4 Monitor mobile app → Dongle Connect</b> (over the dongle's own Wi-Fi/Bluetooth), or the dongle's local connect page on V3+ firmware. Note: dongle firmware <b>V3.x</b> encrypts the local port (label <b>E-WiFi ENC</b>). This container still talks to those dongles — it negotiates the TLS-PSK channel automatically (Python 3.13 + pylxpweb ≥ 0.10). If a dongle refuses local connections, use a Modbus RS485-to-Ethernet adapter instead (Setup).</p>
      <button data-dongles ${cloudOn ? "" : "disabled"}>List dongles from EG4 account</button><div data-dl class="small" style="margin-top:8px"></div></div>`;
  const ver = (n) => (n == null ? "–" : Number(n).toString(16).toUpperCase().padStart(2, "0"));
  $("[data-check]", el).onclick = async () => {
    $("[data-fw]", el).textContent = "Asking EG4…";
    const list = await run(() => api("/api/firmware"));
    $("[data-fw]", el).innerHTML = `<table><tr><th>Device</th><th>Local code</th><th>Installed (app/param)</th><th>Available</th><th>Status</th><th></th></tr>${list.map((x) => {
      const d = x.check?.details || {};
      const avail = (d.lastV1 && d.lastV1 > d.v1) || (d.lastV2 && d.lastV2 > d.v2);
      const elig = x.eligibility?.msg ?? x.eligibility_error ?? "";
      return `<tr><td>${esc(x.name || x.serial)}<div class="muted small mono">${esc(x.serial)}</div></td><td class="mono">${esc(x.local_firmware || "")}</td>
        <td class="mono">${esc(d.fwCodeBeforeUpload || "")} ${ver(d.v1)}/${ver(d.v2)}</td>
        <td class="mono">${avail ? `${ver(d.lastV1)}/${ver(d.lastV2)}<div class="small">${esc(d.lastV1FileName || "")} ${esc(d.lastV2FileName || "")}</div>` : x.check ? "up to date" : esc(x.error || x.check_error || "")}</td>
        <td class="small">${esc(typeof elig === "string" ? elig : JSON.stringify(elig))}</td>
        <td>${avail ? `<button class="primary" data-up="${esc(x.serial)}">Update…</button>` : ""}</td></tr>`;
    }).join("")}</table>`;
  };
  el.addEventListener("click", async (ev) => {
    const b = ev.target.closest("button[data-up]");
    if (!b) return;
    const sn = b.dataset.up;
    modal("Start firmware update", `<p>This asks the EG4 cloud to push new firmware to <b class="mono">${esc(sn)}</b>. The inverter will restart. Multi-step updates (e.g. app then parameter firmware) need another Start after each step completes — same as the portal.</p>
      <label class="row small"><input type="checkbox" data-fast> Try fast mode</label>
      <label class="field" style="margin-top:10px">Type the serial number to confirm<input data-sn class="wide"></label>
      <div class="row" style="justify-content:flex-end;margin-top:14px"><button data-x>Cancel</button><button class="danger" data-go>Start update</button></div>`, (m, close) => {
      $("[data-x]", m).onclick = close;
      $("[data-go]", m).onclick = async () => {
        if ($("[data-sn]", m).value.trim() !== sn) { toast("Serial doesn't match", true); return; }
        await run(() => post(`/api/firmware/${sn}/start`, { confirm: true, fast: $("[data-fast]", m).checked }), "Update requested — watch progress below");
        close();
      };
    });
  });
  const prog = async () => {
    const s = await api("/api/firmware/status");
    const infos = s.deviceInfos || [];
    $("[data-prog]", el).innerHTML = infos.length ? `<table><tr><th>Serial</th><th>Firmware</th><th>Status</th><th>Progress</th><th>Started</th></tr>${infos.map((i) => `<tr><td class="mono">${esc(i.inverterSn)}</td><td class="mono">${esc(i.firmware)}</td><td>${esc(i.updateStatus)}</td><td>${esc(i.updateRate)}</td><td>${esc(i.startTime)}</td></tr>`).join("")}</table>` : "No update in progress.";
  };
  $("[data-status]", el).onclick = () => prog().catch((e) => toast(e.message, true));
  $("[data-dongles]", el).onclick = async () => {
    const l = await run(() => api("/api/cloud/dongles"));
    $("[data-dl]", el).innerHTML = `<table><tr><th>Dongle</th><th>Type</th><th>Online</th><th>Last update</th></tr>${l.map((x) => `<tr><td class="mono">${esc(x.datalogSn)}</td><td>${esc(x.datalogTypeText)}</td><td>${x.lost ? "offline" : "online"}</td><td>${esc(x.lastUpdateTime)}</td></tr>`).join("")}</table>`;
  };
  let n = 0;
  if (cloudOn) prog().catch(() => {});
  return { update: () => { if (cloudOn && ++n % 5 === 0) prog().catch(() => {}); } };
};

// ------------------------------------------------------------------ SETUP
PAGES.setup = (el) => {
  let cfg;
  const draw = () => {
    el.innerHTML = `<h1>Setup</h1>
    <div class="card"><div class="row between"><h2>Devices</h2><div class="row"><button data-scan>Scan network…</button><button class="primary" data-add>Add device</button></div></div>
      <p class="muted small">Add every FlexBOSS inverter and the GridBOSS. Each has its own dongle (or RS485 port). Kind "auto" reads register 19 to tell them apart. Devices that share a parallel group are linked automatically from registers 107/108.</p>
      <table><tr><th>Name</th><th>Link</th><th>Serial</th><th>Kind</th><th>Enabled</th><th></th></tr>${cfg.devices.map((d, i) => `<tr><td>${esc(d.name)}</td><td>${esc(d.transport)} ${esc(d.host || d.serial_port)}${d.port ? ":" + d.port : ""}${d.transport !== "dongle" ? " unit " + d.unit_id : ""}</td><td class="mono">${esc(d.serial)}${d.dongle_serial ? `<div class="muted small">dongle ${esc(d.dongle_serial)}</div>` : ""}</td><td>${d.kind}</td><td>${d.enabled ? "yes" : "no"}</td>
        <td><button data-edit="${i}">Edit</button> <button class="danger" data-del="${i}">Remove</button></td></tr>`).join("") || `<tr><td colspan="6" class="muted">None yet.</td></tr>`}</table></div>
    <div class="grid g2" style="margin-top:14px">
      <div class="card pro-card"><h2>EG4 cloud (optional)</h2><p class="muted small">Only used for firmware updates, the dongle list and Quick Discharge. All monitoring and control is local. Credentials are stored in /data/config.json inside your volume.</p>
        <div class="form"><label class="row small"><input type="checkbox" data-c-en ${cfg.cloud.enabled ? "checked" : ""}> Enable</label>
        <label class="field">Username<input data-c-user value="${esc(cfg.cloud.username)}"></label>
        <label class="field">Password<input type="password" data-c-pass value="${esc(cfg.cloud.password)}"></label>
        <label class="field">Server<select data-c-url>${["https://monitor.eg4electronics.com", "https://us.luxpowertek.com", "https://na.luxpowertek.com", "https://eu.luxpowertek.com"].map((u) => `<option ${u === cfg.cloud.base_url ? "selected" : ""}>${u}</option>`).join("")}</select></label></div>
        <div class="row" style="margin-top:10px"><button data-c-test>Test login</button><span data-c-res class="small muted"></span></div></div>
      <div class="card"><h2>General</h2><div class="form">
        <label class="field">Poll interval (s)<input type="number" min="3" max="300" data-poll value="${cfg.poll_interval}"></label>
        <label class="field">History days<input type="number" min="1" max="3650" data-hist value="${cfg.history_days}"></label>
        <label class="row small"><input type="checkbox" data-sim ${cfg.simulator ? "checked" : ""}> Simulator (2× FlexBOSS21 + GridBOSS)</label>
        <label class="field">Layout on <b>this device</b> (not saved to server)<select data-layout>
          <option value="auto">Automatic (by screen width)</option><option value="mobile">Always phone layout</option><option value="desktop">Always desktop layout</option></select></label>
        <label class="field">Phone layout width (CSS px, 320–760)<input type="number" min="320" max="760" data-vw placeholder="600"></label></div>
        <p class="muted small">Only one program may talk to a dongle at a time. Disconnect any other monitoring software from a dongle before adding it here (or give that software a separate RS485 link), otherwise replies get mixed up.</p></div>
    </div>
    <div class="row" style="margin-top:14px"><button class="primary big" data-save>Save &amp; apply</button><span class="muted small">Saving restarts all device connections.</span></div>`;
    const lay = $("[data-layout]", el), vwI = $("[data-vw]", el);
    try { lay.value = localStorage.getItem("eg4l.view") || "auto"; vwI.value = localStorage.getItem("eg4l.vw") || ""; } catch { /* ignore */ }
    const applyLayout = () => {
      try {
        if (lay.value === "auto") localStorage.removeItem("eg4l.view"); else localStorage.setItem("eg4l.view", lay.value);
        if (vwI.value) localStorage.setItem("eg4l.vw", vwI.value); else localStorage.removeItem("eg4l.vw");
      } catch { /* ignore */ }
      location.replace("/" + location.hash);
    };
    lay.onchange = applyLayout; vwI.onchange = applyLayout;
    $("[data-add]", el).onclick = () => editDevice(null);
    $$("[data-edit]", el).forEach((b) => (b.onclick = () => editDevice(Number(b.dataset.edit))));
    $$("[data-del]", el).forEach((b) => (b.onclick = async () => { if (await confirmBox("Remove device?", esc(cfg.devices[b.dataset.del].name), "Remove", true)) { cfg.devices.splice(Number(b.dataset.del), 1); draw(); } }));
    $("[data-save]", el).onclick = save;
    $("[data-scan]", el).onclick = scan;
    $("[data-c-test]", el).onclick = async () => { await save(); const r = await api("/api/cloud/test"); $("[data-c-res]", el).textContent = r.ok ? `OK — ${r.plants?.length ?? 0} station(s)` : r.error; };
  };
  const collect = () => {
    cfg.cloud = { enabled: $("[data-c-en]", el).checked, username: $("[data-c-user]", el).value.trim(), password: $("[data-c-pass]", el).value, base_url: $("[data-c-url]", el).value };
    cfg.poll_interval = Number($("[data-poll]", el).value);
    cfg.history_days = Number($("[data-hist]", el).value);
    cfg.simulator = $("[data-sim]", el).checked;
  };
  const save = async () => { collect(); await run(() => api("/api/config", { method: "PUT", body: cfg }), "Saved — reconnecting devices"); setTimeout(refreshState, 1500); };
  const editDevice = (idx) => {
    const d = idx == null ? { name: "", kind: "auto", transport: "dongle", host: "", port: null, unit_id: 1, serial: "", dongle_serial: "", serial_port: "", baudrate: 19200, enabled: true } : { ...cfg.devices[idx] };
    modal(idx == null ? "Add device" : "Edit device", `
      <div class="form">
        <label class="field">Name<input data-f="name" value="${esc(d.name)}" placeholder="FlexBOSS 1"></label>
        <label class="field">Kind<select data-f="kind">${["auto", "inverter", "gridboss"].map((k) => `<option ${k === d.kind ? "selected" : ""}>${k}</option>`).join("")}</select></label>
        <label class="field">Connection<select data-f="transport">
          <option value="dongle" ${d.transport === "dongle" ? "selected" : ""}>EG4 WiFi/Ethernet dongle (TCP 8000)</option>
          <option value="modbus" ${d.transport === "modbus" ? "selected" : ""}>Modbus TCP (RS485-Ethernet adapter)</option>
          <option value="serial" ${d.transport === "serial" ? "selected" : ""}>USB-RS485 serial</option></select></label>
        <label class="field">Device serial (10 digits)<input data-f="serial" value="${esc(d.serial)}"></label>
        <label class="field" data-t="dongle modbus">Host / IP<input data-f="host" value="${esc(d.host)}"></label>
        <label class="field" data-t="dongle modbus">Port (blank = default)<input type="number" data-f="port" value="${d.port ?? ""}"></label>
        <label class="field" data-t="dongle">Dongle serial (BA…/BC…/DJ…)<input data-f="dongle_serial" value="${esc(d.dongle_serial)}"></label>
        <label class="field" data-t="modbus serial">Modbus unit id<input type="number" data-f="unit_id" value="${d.unit_id}"></label>
        <label class="field" data-t="serial">Serial port<input data-f="serial_port" value="${esc(d.serial_port)}" placeholder="/dev/ttyUSB0"></label>
        <label class="field" data-t="serial">Baud<input type="number" data-f="baudrate" value="${d.baudrate}"></label>
        <label class="row small"><input type="checkbox" data-f="enabled" ${d.enabled ? "checked" : ""}> Enabled</label>
      </div>
      <p class="muted small" data-help></p>
      <div class="row between" style="margin-top:12px"><div class="row"><button data-test>Test connection</button><span data-tres class="small"></span></div>
      <div class="row"><button data-x>Cancel</button><button class="primary" data-ok>OK</button></div></div>`, (m, close) => {
      const tr = $('[data-f="transport"]', m);
      const vis = () => {
        $$("[data-t]", m).forEach((x) => (x.style.display = x.dataset.t.includes(tr.value) ? "" : "none"));
        $("[data-help]", m).innerHTML = {
          dongle: "Uses the stock dongle's local port 8000. Serials are on the dongle/inverter labels and in the EG4 portal. Encrypted (E-WiFi ENC, V3.x) dongles are handled automatically with TLS-PSK.",
          modbus: "Wire an RS485-to-Ethernet adapter (e.g. Waveshare, 19200 8N1, Modbus TCP server mode) to the inverter's RS485/INV port. Default port 502, unit 1.",
          serial: "Map the adapter into the container (docker-compose 'devices:'). 19200 baud 8N1.",
        }[tr.value];
      };
      tr.onchange = vis; vis();
      const read = () => {
        const o = { ...d };
        $$("[data-f]", m).forEach((x) => { const k = x.dataset.f; o[k] = x.type === "checkbox" ? x.checked : x.type === "number" ? (x.value === "" ? null : Number(x.value)) : x.value.trim(); });
        o.unit_id = o.unit_id || 1; o.baudrate = o.baudrate || 19200;
        return o;
      };
      $("[data-x]", m).onclick = close;
      $("[data-test]", m).onclick = async () => {
        $("[data-tres]", m).textContent = "Connecting…";
        const r = await api("/api/test-device", { method: "POST", body: read() });
        $("[data-tres]", m).innerHTML = r.ok ? `<span class="c-bat">OK: ${esc(r.info.model_family)} (type ${r.info.device_type_code}), parallel ${r.info.parallel_number ?? "-"}/${r.info.parallel_phase ?? "-"}</span>` : `<span style="color:var(--danger)">${esc(r.error)}</span>`;
      };
      $("[data-ok]", m).onclick = () => { const o = read(); if (idx == null) cfg.devices.push(o); else cfg.devices[idx] = o; close(); collect(); draw(); toast("Remember to Save & apply"); };
    });
  };
  const scan = () => {
    modal("Scan local network", `<p class="muted small">Looks for open Modbus (502) and dongle (8000) ports. Modbus devices are identified directly; dongles show as candidates (you'll still need their serials).</p>
      <div class="row"><input data-range value="192.168.1.0/24" class="wide" style="max-width:260px"><button class="primary" data-go>Scan</button></div><div data-res class="small" style="margin-top:10px"></div>`, (m) => {
      $("[data-go]", m).onclick = async () => {
        $("[data-res]", m).textContent = "Scanning… (can take a minute)";
        const r = await run(() => post("/api/scan", { range: $("[data-range]", m).value }));
        $("[data-res]", m).innerHTML = r.length ? `<table>${r.map((x) => `<tr><td class="mono">${esc(x.ip)}:${x.port}</td><td>${esc(x.label)}</td><td class="mono">${esc(x.serial || "")}</td></tr>`).join("")}</table>` : "Nothing found.";
      };
    });
  };
  api("/api/config").then((c) => { cfg = c; draw(); }).catch((e) => (el.innerHTML = esc(e.message)));
};

// ------------------------------------------------------------------ LOG
PAGES.log = (el) => {
  const draw = async () => {
    const ev = await api("/api/events");
    el.innerHTML = `<h1>Log</h1><div class="card"><table>${ev.slice().reverse().map((e) => `<tr><td class="muted small" style="white-space:nowrap">${new Date(e.ts * 1000).toLocaleString()}</td><td><span class="pill ${e.level === "INFO" ? "" : e.level === "WARNING" ? "warn" : "bad"}">${e.level}</span></td><td class="small">${esc(e.msg)}</td></tr>`).join("") || "<tr><td>No events.</td></tr>"}</table></div>`;
  };
  draw();
  let n = 0;
  return { update: () => { if (++n % 3 === 0) draw(); } };
};

// ------------------------------------------------------------------ overview top tiles (text or gauges)
function tileStyle() {
  let v = null;
  try { v = localStorage.getItem("eg4l.tiles"); } catch { /* private mode */ }
  return v === "text" || v === "gauge" ? v : (S?.scales?.style || "text");
}
const scaleKW = (w) => (w >= 1000 ? `${N(w / 1000, w % 1000 ? 1 : 0)} kW` : `${Math.round(w)} W`);

function gaugeSvg(value, max, color, text, sub) {
  const frac = Math.max(0, Math.min(1, max ? Math.abs(value) / max : 0));
  const cx = 60, cy = 58, r = 46, a0 = 210, sweep = 240;
  const pt = (a) => [cx + r * Math.cos((a * Math.PI) / 180), cy - r * Math.sin((a * Math.PI) / 180)].map((v) => v.toFixed(2)).join(" ");
  const arc = (f) => `M ${pt(a0)} A ${r} ${r} 0 ${sweep * f > 180 ? 1 : 0} 1 ${pt(a0 - sweep * f)}`;
  return `<svg class="gauge" viewBox="0 0 120 96" role="img" aria-label="${esc(text)}">
    <path d="${arc(1)}" class="g-track"/>
    ${frac > 0.003 ? `<path d="${arc(frac)}" style="stroke:${color}" class="g-val"/>` : ""}
    <text x="60" y="62" class="g-num">${esc(text)}</text>
    <text x="60" y="78" class="g-sub">${esc(sub)}</text></svg>`;
}

// battery charge/discharge rate in %/hour and time to full (or to the reserve level)
function socRate(sys) {
  const sc = S.scales || {}, kwh = sc.battery_kwh, bat = sys.battery || 0, soc = sys.soc;
  if (!kwh || soc == null) return null;
  if (Math.abs(bat) < 20) return { pct: 0, text: "idle", eta: "" };
  const pct = (bat / (kwh * 1000)) * 100;
  const target = pct > 0 ? 100 : sc.battery_reserve ?? 20;
  const left = pct > 0 ? 100 - soc : soc - target;
  const h = left > 0 ? left / Math.abs(pct) : 0;
  const dur = h >= 48 ? `${Math.round(h / 24)} days` : h >= 1 ? `${Math.floor(h)}h ${String(Math.round((h % 1) * 60)).padStart(2, "0")}m` : `${Math.max(1, Math.round(h * 60))} min`;
  return { pct, text: `${pct > 0 ? "+" : "−"}${N(Math.abs(pct), Math.abs(pct) < 10 ? 1 : 0)}%/h`,
    eta: left <= 0 ? (pct > 0 ? "full" : `at ${target}%`) : pct > 0 ? `full in ${dur}` : `${target}% in ${dur}` };
}

function kpiRow(sys) {
  const sc = S.scales || {};
  const gen = (sys.generator || 0) > 20;
  const rate = socRate(sys);
  const genSub = `running${gbs()[0] ? ` · ${N(P(gbs()[0], "generator_voltage"))} V · ${N(P(gbs()[0], "generator_frequency"), 2)} Hz` : ""}`;
  if (tileStyle() !== "gauge") {
    return `<div class="grid g4 ov-kpi" style="margin-bottom:14px">
        <div class="card kpi"><div class="label">Battery SOC</div><div class="val c-bat">${N(sys.soc)}%${rate && rate.pct ? ` <span class="rate ${rate.pct > 0 ? "up" : "down"}">${rate.text}</span>` : ""}</div><div class="bar" style="margin-top:8px"><i style="width:${sys.soc || 0}%"></i></div>${rate ? `<div class="sub" style="margin-top:4px">${rate.eta || rate.text}</div>` : ""}</div>
        <div class="card kpi"><div class="label">Solar</div><div class="val c-pv">${W(sys.pv)}</div><div class="sub">${N(sys.today.pv, 1)} kWh today</div></div>
        <div class="card kpi"><div class="label">Battery</div><div class="val c-bat">${W(sys.battery)}</div><div class="sub">↑ ${N(sys.today.charging)} / ↓ ${N(sys.today.discharging)} kWh</div></div>
        <div class="card kpi"><div class="label">Grid</div><div class="val c-grid">${W(sys.grid)}</div><div class="sub">import ${N(sys.today.import)} · export ${N(sys.today.export)} kWh</div></div>
        <div class="card kpi"><div class="label">Home load</div><div class="val c-load">${W(sys.load)}</div><div class="sub">${N(sys.today.usage)} kWh today</div></div>
        ${gen ? `<div class="card kpi" style="border-color:#6b3a1d"><div class="label">Generator</div><div class="val c-gen">${W(sys.generator)}</div><div class="sub">${genSub}</div></div>` : ""}
      </div>`;
  }
  const bat = sys.battery || 0, grid = sys.grid || 0;
  const tile = (label, svg, foot, extra = "") => `<div class="card kpi gauge-tile"${extra}>${svg}<div class="label">${label}</div><div class="sub">${foot}</div></div>`;
  return `<div class="grid ov-kpi gauges" style="margin-bottom:14px">
      ${tile("Battery SOC", gaugeSvg(sys.soc || 0, 100, "var(--bat)", `${N(sys.soc, 0)}%`, rate ? rate.text : ""), rate && rate.eta ? rate.eta : `↑ ${N(sys.today.charging)} / ↓ ${N(sys.today.discharging)} kWh`)}
      ${tile("Solar", gaugeSvg(sys.pv, sc.pv, "var(--pv)", W(sys.pv), `of ${sc.pv_source === "estimate" ? "~" : ""}${scaleKW(sc.pv || 0)}`), `${N(sys.today.pv, 1)} kWh today`)}
      ${tile(bat > 20 ? "Charging" : bat < -20 ? "Discharging" : "Battery", gaugeSvg(bat, sc.battery, "var(--bat)", W(Math.abs(bat)), `of ${scaleKW(sc.battery || 0)}`), "battery power")}
      ${tile(grid > 20 ? "Grid import" : grid < -20 ? "Grid export" : "Grid", gaugeSvg(grid, sc.grid, grid < -20 ? "var(--ok)" : "var(--grid)", W(Math.abs(grid)), `of ${scaleKW(sc.grid || 0)}`), `import ${N(sys.today.import)} · export ${N(sys.today.export)} kWh`)}
      ${tile("Home load", gaugeSvg(sys.load, sc.load, "var(--load)", W(sys.load), `of ${scaleKW(sc.load || 0)}`), `${N(sys.today.usage)} kWh today`)}
      ${gen ? tile("Generator", gaugeSvg(sys.generator, sc.generator || sc.grid, "var(--gen)", W(sys.generator), sc.generator ? `of ${scaleKW(sc.generator)}` : "running"), genSub, ' style="border-color:#6b3a1d"') : ""}
    </div>`;
}

// ------------------------------------------------------------------ login & boot
let AUTH = null;
function toLogin() {
  location.replace("/login?next=" + encodeURIComponent(location.pathname + location.search + location.hash));
}
async function boot() {
  AUTH = await fetch("/api/auth", { cache: "no-store" }).then((r) => r.json());
  if (AUTH.required && !AUTH.ok) { toLogin(); return; }
  if (typeof onAuth === "function") onAuth(AUTH);
  await refreshState();
  route();
  if (!window._polling) { window._polling = setInterval(refreshState, 3000); }
}
window.addEventListener("load", () => boot());
