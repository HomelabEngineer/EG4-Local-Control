/* EG4 Local Control — overview chart widgets + solar forecast. */
"use strict";

const CSSV = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

// ---------------------------------------------------------------- time-series chart with fill, dash, hover
function tsChart(canvas, o) {
  // o: {xmin, xmax, series:[{name, pts:[[x,y]], color, fill, dash, right, width, unit}], rightMax, fmt, rightFmt, now}
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const c = canvas.getContext("2d");
  c.setTransform(dpr, 0, 0, dpr, 0, 0);
  const hasRight = o.series.some((s) => s.right);
  const pad = { l: 52, r: hasRight ? 40 : 10, t: 8, b: 24 };
  let min = 0, max = 0;
  o.series.filter((s) => !s.right).forEach((s) => s.pts.forEach(([, y]) => { if (y != null) { min = Math.min(min, y); max = Math.max(max, y); } }));
  if (max === min) max = min + 1;
  max *= 1.05; if (min < 0) min *= 1.05;
  const rmax = o.rightMax || 100;
  const X = (x) => pad.l + ((x - o.xmin) / (o.xmax - o.xmin)) * (w - pad.l - pad.r);
  const Y = (v) => pad.t + (1 - (v - min) / (max - min)) * (h - pad.t - pad.b);
  const YR = (v) => pad.t + (1 - v / rmax) * (h - pad.t - pad.b);
  const draw = (hoverX) => {
    c.clearRect(0, 0, w, h);
    c.font = "11px system-ui"; c.lineWidth = 1;
    for (let k = 0; k <= 4; k++) {
      const v = min + ((max - min) * k) / 4, y = Y(v);
      c.strokeStyle = "#273140"; c.beginPath(); c.moveTo(pad.l, y); c.lineTo(w - pad.r, y); c.stroke();
      c.fillStyle = "#8b98a8"; if (o.series.some((s) => !s.right)) c.fillText((o.fmt || N)(v), 4, y + 4);
      if (hasRight) c.fillText((o.rightFmt || ((x) => Math.round(x) + "%"))((rmax * k) / 4), w - pad.r + 5, YR((rmax * k) / 4) + 4);
    }
    if (min < 0) { c.strokeStyle = "#45536a"; c.beginPath(); c.moveTo(pad.l, Y(0)); c.lineTo(w - pad.r, Y(0)); c.stroke(); }
    const span = o.xmax - o.xmin;
    const step = span <= 7 * 3600 ? 3600 : span <= 26 * 3600 ? 3 * 3600 : span <= 50 * 3600 ? 6 * 3600 : 86400;
    const d0 = new Date(o.xmin * 1000); d0.setMinutes(0, 0, 0);
    for (let t = d0.getTime() / 1000; t <= o.xmax; t += step) {
      if (t < o.xmin) continue;
      const d = new Date(t * 1000);
      if (step === 86400 && d.getHours() !== 0) { continue; }
      const hr = d.getHours();
      const lbl = step === 86400 ? `${d.getMonth() + 1}/${d.getDate()}` : (hr === 0 ? `${d.getMonth() + 1}/${d.getDate()}` : (hr % 12 || 12) + (hr < 12 ? "am" : "pm"));
      c.fillStyle = "#8b98a8"; c.fillText(lbl, X(t) - 12, h - 6);
      c.strokeStyle = "#1e2732"; c.beginPath(); c.moveTo(X(t), pad.t); c.lineTo(X(t), h - pad.b); c.stroke();
    }
    o.series.forEach((s) => {
      const pts = s.pts.filter(([x, y]) => y != null && x >= o.xmin && x <= o.xmax);
      if (!pts.length) return;
      const yf = s.right ? YR : Y;
      if (s.fill) {
        c.beginPath(); c.moveTo(X(pts[0][0]), yf(0));
        pts.forEach(([x, y]) => c.lineTo(X(x), yf(y)));
        c.lineTo(X(pts[pts.length - 1][0]), yf(0)); c.closePath();
        c.globalAlpha = 0.22; c.fillStyle = s.color; c.fill(); c.globalAlpha = 1;
      }
      c.beginPath(); c.strokeStyle = s.color; c.lineWidth = s.width || 1.5; c.setLineDash(s.dash ? [6, 5] : []);
      pts.forEach(([x, y], i) => (i ? c.lineTo(X(x), yf(y)) : c.moveTo(X(x), yf(y))));
      c.stroke(); c.setLineDash([]);
    });
    if (o.now && o.now >= o.xmin && o.now <= o.xmax) {
      c.strokeStyle = "#ff5d5d"; c.setLineDash([3, 4]); c.beginPath(); c.moveTo(X(o.now), pad.t); c.lineTo(X(o.now), h - pad.b); c.stroke(); c.setLineDash([]);
    }
    if (hoverX != null) {
      const tx = o.xmin + ((hoverX - pad.l) / (w - pad.l - pad.r)) * (o.xmax - o.xmin);
      c.strokeStyle = "#8b98a8"; c.beginPath(); c.moveTo(hoverX, pad.t); c.lineTo(hoverX, h - pad.b); c.stroke();
      const lines = [new Date(tx * 1000).toLocaleString([], { month: "numeric", day: "numeric", hour: "numeric", minute: "2-digit" })];
      o.series.forEach((s) => {
        let best = null;
        for (const p of s.pts) if (p[1] != null && (best == null || Math.abs(p[0] - tx) < Math.abs(best[0] - tx))) best = p;
        if (best && Math.abs(best[0] - tx) < (o.xmax - o.xmin) / 40) lines.push([s.color, `${s.name}: ${s.right ? (o.rightFmt || ((x) => N(x) + "%"))(best[1]) : (o.fmt || N)(best[1])}`]);
      });
      const bw = 170, bh = 16 * lines.length + 8;
      const bx = Math.min(hoverX + 10, w - bw - 4), by = pad.t + 4;
      c.fillStyle = "rgba(13,17,23,.92)"; c.strokeStyle = "#273140"; c.fillRect(bx, by, bw, bh); c.strokeRect(bx, by, bw, bh);
      lines.forEach((l, i) => {
        if (typeof l === "string") { c.fillStyle = "#e6edf3"; c.fillText(l, bx + 8, by + 16); return; }
        c.fillStyle = l[0]; c.fillRect(bx + 8, by + 8 + i * 16, 8, 8); c.fillStyle = "#e6edf3"; c.fillText(l[1], bx + 22, by + 16 + i * 16);
      });
    }
  };
  draw(null);
  canvas.onmousemove = (e) => { const r = canvas.getBoundingClientRect(); const x = e.clientX - r.left; draw(x >= pad.l && x <= w - pad.r ? x : null); };
  canvas.onmouseleave = () => draw(null);
}

// ---------------------------------------------------------------- widgets
const WIDGETS = {
  forecast: { title: "PV today — forecast", hours: false },
  power: { title: "Overview", hours: true },
  battery: { title: "Battery power", hours: true },
  soc: { title: "Battery state of charge", hours: true },
  pv: { title: "Solar PV", hours: true },
  grid: { title: "Grid power", hours: true },
  load: { title: "Load", hours: true },
  daily: { title: "Daily energy", hours: false, days: true },
};
const RANGES = [[6, "6 h"], [12, "12 h"], [24, "24 h"], [48, "48 h"], [72, "3 days"], [168, "7 days"], [720, "30 days"]];
const histCache = {};
const isWide = (w) => w.wide ?? (w.type === "forecast" || w.type === "power");
async function hist(hours) {
  const c = histCache[hours];
  if (c && Date.now() - c.t < 50000) return c.v;
  const v = await api(`/api/history?hours=${hours}`);
  histCache[hours] = { t: Date.now(), v };
  return v;
}
const kW = (v) => W(v);

async function renderWidget(box, wdg) {
  const body = $("[data-wb]", box);
  const now = Date.now() / 1000;
  if (wdg.type === "forecast") return renderForecast(body);
  if (wdg.type === "daily") {
    const d = await api(`/api/daily?days=${wdg.days || 14}`);
    body.innerHTML = `<div class="legend"><span><i style="background:var(--pv)"></i>Solar</span><span><i style="background:var(--grid)"></i>Import</span><span><i style="background:#2d6fb3"></i>Export</span><span><i style="background:var(--load)"></i>Usage</span></div><canvas class="chart" style="height:220px"></canvas>`;
    if (d.length) barChart($("canvas", body), d.map((x) => x.day), [{ values: d.map((x) => x.pv), color: CSSV("--pv") }, { values: d.map((x) => x.import), color: CSSV("--grid") }, { values: d.map((x) => x.export), color: "#2d6fb3" }, { values: d.map((x) => x.usage), color: CSSV("--load") }]);
    return;
  }
  const hours = wdg.hours || 24;
  const r = (await hist(hours)).rows;
  const col = (i) => r.map((x) => [x[0], x[i]]);
  const defs = {
    power: [{ name: "Load", pts: col(4), color: CSSV("--load"), fill: true }, { name: "Grid", pts: col(3), color: "#ff5d6c", fill: true }, { name: "Solar PV", pts: col(1), color: CSSV("--pv"), fill: true }],
    battery: [{ name: "Battery (+charge)", pts: col(2), color: CSSV("--bat"), fill: true }],
    soc: [{ name: "SOC", pts: col(5), color: CSSV("--bat"), fill: true, right: true, width: 2 }],
    pv: [{ name: "Solar PV", pts: col(1), color: CSSV("--pv"), fill: true }],
    grid: [{ name: "Grid (+import)", pts: col(3), color: CSSV("--grid"), fill: true }],
    load: [{ name: "Load", pts: col(4), color: CSSV("--load"), fill: true }],
  }[wdg.type] || [];
  body.innerHTML = `<div class="legend">${defs.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("")}</div><canvas class="chart" style="height:${wdg.type === "soc" ? 180 : 230}px"></canvas>`;
  if (!r.length) { body.innerHTML = `<div class="empty">No history yet.</div>`; return; }
  tsChart($("canvas", body), { xmin: now - hours * 3600, xmax: now, series: defs, fmt: kW, rightMax: 100, now: null });
}

async function renderForecast(body) {
  const f = await api("/api/forecast");
  if (!f.enabled && !f.curve) {
    body.innerHTML = `<div class="empty">Solar forecast is off. <button data-solar-cfg>Set up arrays &amp; location</button></div>`;
    $("[data-solar-cfg]", body).onclick = solarSettings;
    return;
  }
  if (!f.curve) { body.innerHTML = `<div class="empty">${esc(f.error || "Fetching forecast…")} <button data-solar-cfg>Settings</button></div>`; $("[data-solar-cfg]", body).onclick = solarSettings; return; }
  const gen = f.today_generated || 0, rem = f.today_remaining || 0;
  const tot = Math.max(gen + rem, 0.1);
  const midnight = new Date(); midnight.setHours(0, 0, 0, 0);
  const t0 = midnight.getTime() / 1000;
  const today = f.curve.filter((p) => p.ts < t0 + 86400);
  const daylight = today.filter((p) => p.kw > 0.02);
  const xmin = daylight.length ? daylight[0].ts - 3600 : t0 + 6 * 3600;
  const xmax = daylight.length ? daylight[daylight.length - 1].ts + 3600 : t0 + 19 * 3600;
  const sky = (s) => (/thunder/.test(s) ? "⛈" : /snow/.test(s) ? "🌨" : /rain|shower|drizzle/.test(s) ? "🌧" : /overcast|fog/.test(s) ? "☁️" : /partly/.test(s) ? "⛅" : /mostly/.test(s) ? "🌤" : "☀️");
  const icons = [];
  for (const p of daylight) if (!icons.length || icons[icons.length - 1].sky !== p.sky) icons.push(p);
  body.innerHTML = `
    <div class="row between" style="align-items:flex-end;margin-bottom:6px">
      <div class="small muted">${f.yesterday_actual != null ? `<b style="color:var(--text)">${N(f.yesterday_actual)} kWh</b>` : "–"}<br>Yesterday</div>
      <div style="flex:1;margin:0 14px">
        <div class="row between small"><span><b>${N(gen)} kWh</b> generated</span><span><b>${N(rem)} kWh</b> remaining</span></div>
        <div style="height:14px;background:#222b36;border-radius:4px;overflow:hidden;margin-top:4px"><div style="height:100%;width:${Math.min(100, (gen / tot) * 100)}%;background:linear-gradient(90deg,#d8b744,var(--pv))"></div></div>
      </div>
      <div class="small muted" style="text-align:right"><b style="color:var(--text)">${N(f.tomorrow_predicted)} kWh</b><br>Tomorrow</div>
    </div>
    <div style="position:relative;height:22px;margin-left:52px;margin-right:40px">${icons.map((p) => `<span title="${esc(p.sky)}" style="position:absolute;left:${((p.ts - xmin) / (xmax - xmin)) * 100}%;transform:translateX(-50%)">${sky(p.sky)}</span>`).join("")}</div>
    <canvas class="chart" style="height:200px"></canvas>
    <div class="row between small muted" style="margin-top:4px"><div class="legend"><span><i style="background:var(--pv)"></i>Generated</span><span><i style="background:var(--pv);opacity:.5"></i>Predicted (dashed)</span><span><i style="background:#ff5d5d"></i>Now</span><span><i style="background:#cfd8e3"></i>Cloud cover</span></div>
      <span>Forecast ${N(f.today_predicted)} kWh today · peak ${N(f.peak_kw_today, 1)} kW${f.calibration && f.calibration !== 1 ? ` · calibrated ×${f.calibration} (${f.calibration_days} days)` : ""} <a href="javascript:void 0" data-solar-cfg>⚙</a></span></div>
    ${f.error ? `<div class="banner bad small">${esc(f.error)}</div>` : ""}`;
  $("[data-solar-cfg]", body).onclick = solarSettings;
  tsChart($("canvas", body), {
    xmin, xmax, now: Date.now() / 1000, fmt: (v) => N(v, 1) + " kW", rightMax: 100,
    series: [
      { name: "Predicted", pts: today.map((p) => [p.ts, p.kw]), color: CSSV("--pv"), dash: true, width: 1.5 },
      { name: "Generated", pts: (f.actual || []).map(([t, pv]) => [t, pv == null ? null : pv / 1000]), color: CSSV("--pv"), fill: true, width: 1.8 },
      { name: "Cloud cover", pts: today.map((p) => [p.ts, p.cloud]), color: "#cfd8e3", right: true, width: 1 },
    ],
  });
}

function solarSettings() {
  api("/api/forecast").then((f) => {
    const c = f.config;
    const arrRow = (a, i) => `<tr data-arr><td><input data-x="name" value="${esc(a.name)}" style="width:110px"></td><td><input type="number" step="0.1" data-x="kwp" value="${a.kwp}" style="width:80px"></td>
      <td><input type="number" data-x="tilt" value="${a.tilt}" style="width:70px"></td><td><input type="number" data-x="azimuth" value="${a.azimuth}" style="width:80px"></td><td><button data-rm="${i}">✕</button></td></tr>`;
    modal("Solar forecast", `
      <label class="row small"><input type="checkbox" data-en ${c.enabled ? "checked" : ""}> Enable forecast</label>
      <div class="form" style="margin-top:10px">
        <label class="field">ZIP code (blank = Storm Mode ZIP)<input data-zip value="${esc(c.zip_code)}"></label>
        <label class="field">Latitude (optional)<input type="number" step="0.0001" data-lat value="${c.lat ?? ""}"></label>
        <label class="field">Longitude (optional)<input type="number" step="0.0001" data-lon value="${c.lon ?? ""}"></label>
      </div>
      <h3>Arrays</h3><p class="muted small">Size is DC kW (panel watts × count ÷ 1000). Tilt: 0 = flat, 90 = vertical. Azimuth: compass direction the panels face (90 east, 180 south, 270 west). Add a row for each roof face or ground mount.</p>
      <table><tr><th>Name</th><th>kW DC</th><th>Tilt °</th><th>Azimuth °</th><th></th></tr><tbody data-arrs>${c.arrays.map(arrRow).join("")}</tbody></table>
      <button data-add style="margin-top:6px">+ Array</button>
      <div class="form" style="margin-top:12px">
        <label class="field">Performance ratio (losses)<input type="number" step="0.01" min="0.5" max="1" data-pr value="${c.performance_ratio}"></label>
        <label class="field">Clip to AC/PV limit kW (0 = none)<input type="number" step="0.1" data-lim value="${c.ac_limit_kw}"></label>
        <label class="row small"><input type="checkbox" data-cal ${c.auto_calibrate ? "checked" : ""}> Auto-calibrate from my production history</label>
      </div>
      <p class="muted small">Weather: Open-Meteo hourly irradiance on each array's plane (free, no key), refreshed every 30 min. Calibration learns from the best recent days, so curtailed full-battery days don't drag the forecast down.</p>
      <div class="row" style="justify-content:flex-end;margin-top:12px"><button data-x>Cancel</button><button class="primary" data-ok>Save</button></div>`, (m, close) => {
      const tb = $("[data-arrs]", m);
      const rows = () => $$("[data-arr]", tb).map((r) => ({ name: $('[data-x="name"]', r).value, kwp: Number($('[data-x="kwp"]', r).value), tilt: Number($('[data-x="tilt"]', r).value), azimuth: Number($('[data-x="azimuth"]', r).value) }));
      const bindRm = () => $$("[data-rm]", tb).forEach((b) => (b.onclick = () => { b.closest("tr").remove(); }));
      bindRm();
      $("[data-add]", m).onclick = () => { tb.insertAdjacentHTML("beforeend", arrRow({ name: `Array ${rows().length + 1}`, kwp: 0, tilt: 25, azimuth: 180 }, rows().length)); bindRm(); };
      $("[data-x]", m).onclick = close;
      $("[data-ok]", m).onclick = async () => {
        const num = (s) => ($(s, m).value === "" ? null : Number($(s, m).value));
        const body = { enabled: $("[data-en]", m).checked, zip_code: $("[data-zip]", m).value.trim(), lat: num("[data-lat]"), lon: num("[data-lon]"), arrays: rows(), performance_ratio: num("[data-pr]") || 0.82, ac_limit_kw: num("[data-lim]") || 0, auto_calibrate: $("[data-cal]", m).checked };
        await run(() => api("/api/solar", { method: "PUT", body }), "Solar forecast saved");
        close();
        const r = await api("/api/forecast/refresh", { method: "POST" }).catch((e) => ({ error: e.message }));
        if (r.error) toast("Forecast: " + r.error, true);
        if (current?.refreshWidgets) current.refreshWidgets();
      };
    });
  });
}

// ---------------------------------------------------------------- overview = original top + widgets
const _overview = PAGES.overview;
PAGES.overview = (el) => {
  el.classList.add("ov");
  el.innerHTML = `<div data-top></div><div class="row between ov-charts-h" style="margin:18px 0 10px"><h2 style="margin:0">Charts</h2><button data-cust>Customize</button></div><div data-wg class="grid g2 ov-charts"></div>`;
  const top = _overview($("[data-top]", el));
  let layout = [], editing = false;
  const wg = $("[data-wg]", el);
  const save = () => api("/api/dashboard", { method: "PUT", body: layout }).catch((e) => toast(e.message, true));
  const drawAll = () => {
    wg.innerHTML = layout.map((w, i) => {
      const meta = WIDGETS[w.type] || { title: w.type };
      const wide = isWide(w);
      return `<div class="card" data-w="${i}" style="${wide ? "grid-column:1/-1" : ""}"><div class="row between" style="margin-bottom:6px"><h2 style="margin:0">${esc(w.title || meta.title)}</h2>
        <div class="row">${meta.hours ? `<select data-h="${i}">${RANGES.map(([h, l]) => `<option value="${h}" ${h === (w.hours || 24) ? "selected" : ""}>${l}</option>`).join("")}</select>` : ""}
        ${meta.days ? `<select data-d="${i}">${[7, 14, 30, 60, 90].map((d) => `<option value="${d}" ${d === (w.days || 14) ? "selected" : ""}>${d} days</option>`).join("")}</select>` : ""}
        ${editing ? `<button data-up="${i}">↑</button><button data-dn="${i}">↓</button><button data-wide="${i}">${wide ? "Half" : "Full"} width</button><button class="danger" data-rm="${i}">Remove</button>` : ""}</div></div><div data-wb class="muted small">Loading…</div></div>`;
    }).join("") + (editing ? `<div class="card" style="grid-column:1/-1"><div class="row"><b>Add chart:</b><select data-new>${Object.entries(WIDGETS).map(([k, v]) => `<option value="${k}">${v.title}</option>`).join("")}</select><button class="primary" data-addw>Add</button><button data-reset>Reset to default</button></div></div>` : "");
    $$("[data-w]", wg).forEach((box) => renderWidget(box, layout[box.dataset.w]).catch((e) => ($("[data-wb]", box).textContent = e.message)));
    $$("[data-h]", wg).forEach((s) => (s.onchange = () => { layout[s.dataset.h].hours = Number(s.value); save(); drawAll(); }));
    $$("[data-d]", wg).forEach((s) => (s.onchange = () => { layout[s.dataset.d].days = Number(s.value); save(); drawAll(); }));
    $$("[data-up]", wg).forEach((b) => (b.onclick = () => { const i = Number(b.dataset.up); if (i > 0) { [layout[i - 1], layout[i]] = [layout[i], layout[i - 1]]; save(); drawAll(); } }));
    $$("[data-dn]", wg).forEach((b) => (b.onclick = () => { const i = Number(b.dataset.dn); if (i < layout.length - 1) { [layout[i + 1], layout[i]] = [layout[i], layout[i + 1]]; save(); drawAll(); } }));
    $$("[data-wide]", wg).forEach((b) => (b.onclick = () => { const w = layout[b.dataset.wide]; w.wide = !isWide(w); save(); drawAll(); }));
    $$("[data-rm]", wg).forEach((b) => (b.onclick = () => { layout.splice(Number(b.dataset.rm), 1); save(); drawAll(); }));
    $("[data-addw]", wg)?.addEventListener("click", () => { const t = $("[data-new]", wg).value; layout.push({ type: t, hours: 24 }); save(); drawAll(); });
    $("[data-reset]", wg)?.addEventListener("click", async () => { layout = [{ type: "forecast" }, { type: "power", hours: 24 }, { type: "battery", hours: 24 }, { type: "soc", hours: 48 }]; await save(); drawAll(); });
  };
  const tilesBar = () => {
    $("[data-tilebar]", el)?.remove();
    if (!editing) return;
    let mine = "";
    try { mine = localStorage.getItem("eg4l.tiles") || ""; } catch { /* private mode */ }
    const def = (S?.scales?.style || "text") === "gauge" ? "gauges" : "text";
    $("[data-top]", el).insertAdjacentHTML("beforebegin", `<div class="card tight row" data-tilebar style="margin-bottom:12px;gap:10px;flex-wrap:wrap">
      <b>Top tiles on this device:</b>
      <select data-tsel><option value="" ${!mine ? "selected" : ""}>Default (${def})</option><option value="text" ${mine === "text" ? "selected" : ""}>Text</option><option value="gauge" ${mine === "gauge" ? "selected" : ""}>Text with arc gauges</option></select>
      <span class="small muted">Scales and the default are under Setup → Overview tiles.</span></div>`);
    $("[data-tsel]", el).onchange = (e) => {
      try { e.target.value ? localStorage.setItem("eg4l.tiles", e.target.value) : localStorage.removeItem("eg4l.tiles"); } catch { /* private mode */ }
      top?.update?.();
      tilesBar();
    };
  };
  $("[data-cust]", el).onclick = () => { editing = !editing; $("[data-cust]", el).textContent = editing ? "Done" : "Customize"; drawAll(); tilesBar(); };
  api("/api/dashboard").then((l) => { layout = l; drawAll(); });
  let n = 0;
  return {
    update: () => { top?.update?.(); if (++n % 20 === 0 && !editing) $$("[data-w]", wg).forEach((box) => renderWidget(box, layout[box.dataset.w]).catch(() => {})); },
    refreshWidgets: drawAll,
  };
};
