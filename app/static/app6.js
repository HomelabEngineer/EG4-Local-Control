/* EG4 Local Control — arrangeable Overview: tiles, diagram, cards and charts in one layout. */
"use strict";

const BLOCKS = {
  tile_soc: { title: "Battery SOC", tile: true },
  tile_solar: { title: "Solar PV", tile: true },
  tile_battery: { title: "Battery power", tile: true },
  tile_grid: { title: "Grid", tile: true },
  tile_load: { title: "Load", tile: true },
  tile_generator: { title: "Generator", tile: true },
  flow: { title: "Power flow diagram", size: "half" },
  devices: { title: "Devices", size: "half" },
  ports: { title: "GridBOSS smart ports", size: "half" },
  actions: { title: "Quick actions", size: "full" },
};
const SIZES = [["third", "⅓ width", 20], ["half", "½ width", 30], ["two-thirds", "⅔ width", 40], ["full", "Full width", 60]];
const SPAN = Object.fromEntries(SIZES.map(([k, , n]) => [k, n]));
const DEFAULT_LAYOUT = [
  ...["soc", "solar", "battery", "grid", "load", "generator"].map((t) => ({ type: `tile_${t}` })),
  { type: "flow", size: "half", tall: true }, { type: "devices", size: "half" }, { type: "ports", size: "half" },
  { type: "actions", size: "full" }, { type: "forecast", size: "full" }, { type: "power", hours: 24, size: "full" },
  { type: "battery", hours: 24, size: "half" }, { type: "soc", hours: 48, size: "half" },
];
const isTile = (it) => !!BLOCKS[it.type]?.tile;
const isChart = (it) => !!WIDGETS[it.type];
const itemTitle = (it) => it.title || BLOCKS[it.type]?.title || WIDGETS[it.type]?.title || it.type;
const sizeOf = (it) => it.size || (it.wide === true ? "full" : it.wide === false ? "half" : BLOCKS[it.type]?.size
  || (it.type === "forecast" || it.type === "power" ? "full" : "half"));

// ---------------------------------------------------------------- single tiles
function tileHtml(type, sys) {
  const sc = S.scales || {}, gauge = tileStyle() === "gauge", rate = socRate(sys);
  const bat = sys.battery || 0, grid = sys.grid || 0, t = sys.today || {};
  const gen = (sys.generator || 0) > 20;
  const genSub = `running${gbs()[0] ? ` · ${N(P(gbs()[0], "generator_voltage"))} V · ${N(P(gbs()[0], "generator_frequency"), 2)} Hz` : ""}`;
  const text = (label, val, cls, sub, extra = "") => `<div class="card kpi"${extra}><div class="label">${label}</div><div class="val ${cls}">${val}</div>${sub}</div>`;
  const g = (label, svg, foot, extra = "") => `<div class="card kpi gauge-tile"${extra}>${svg}<div class="label">${label}</div><div class="sub">${foot}</div></div>`;
  switch (type) {
    case "tile_soc":
      return gauge
        ? g("Battery SOC", gaugeSvg(sys.soc || 0, 100, "var(--soc)", `${N(sys.soc, 0)}%`, rate ? rate.text : ""), rate && rate.eta ? rate.eta : `↑ ${N(t.charging)} / ↓ ${N(t.discharging)} kWh`)
        : text("Battery SOC", `${N(sys.soc)}%${rate && rate.pct ? ` <span class="rate ${rate.pct > 0 ? "up" : "down"}">${rate.text}</span>` : ""}`, "c-soc",
          `<div class="bar soc" style="margin-top:8px"><i style="width:${sys.soc || 0}%"></i></div>${rate ? `<div class="sub" style="margin-top:4px">${rate.eta || rate.text}</div>` : ""}`);
    case "tile_solar":
      return gauge
        ? g("Solar PV", gaugeSvg(sys.pv, sc.pv, "var(--pv)", W(sys.pv), `of ${sc.pv_source === "estimate" ? "~" : ""}${scaleKW(sc.pv || 0)}`), `${N(t.pv, 1)} kWh today`)
        : text("Solar PV", W(sys.pv), "c-pv", `<div class="sub">${N(t.pv, 1)} kWh today</div>`);
    case "tile_battery": {
      const label = bat > 20 ? "Charging" : bat < -20 ? "Discharging" : "Battery";
      return gauge
        ? g(label, gaugeSvg(bat, sc.battery, bat < -20 ? "var(--bat-dis)" : "var(--bat)", W(Math.abs(bat)), `of ${scaleKW(sc.battery || 0)}`), `↑ ${N(t.charging)} / ↓ ${N(t.discharging)} kWh`)
        : text("Battery", W(bat), bat < -20 ? "c-bat-dis" : "c-bat", `<div class="sub">↑ ${N(t.charging)} / ↓ ${N(t.discharging)} kWh</div>`);
    }
    case "tile_grid": {
      const label = grid > 20 ? "Grid import" : grid < -20 ? "Grid export" : "Grid";
      return gauge
        ? g(label, gaugeSvg(grid, sc.grid, grid < -20 ? "var(--ok)" : "var(--grid)", W(Math.abs(grid)), `of ${scaleKW(sc.grid || 0)}`), `import ${N(t.import)} · export ${N(t.export)} kWh`)
        : text("Grid", W(grid), "c-grid", `<div class="sub">import ${N(t.import)} · export ${N(t.export)} kWh</div>`);
    }
    case "tile_load":
      return gauge
        ? g("Load", gaugeSvg(sys.load, sc.load, "var(--load)", W(sys.load), `of ${scaleKW(sc.load || 0)}`), `${N(t.usage)} kWh today`)
        : text("Load", W(sys.load), "c-load", `<div class="sub">${N(t.usage)} kWh today</div>`);
    case "tile_generator":
      if (!gen) return "";
      return gauge
        ? g("Generator", gaugeSvg(sys.generator, sc.generator || sc.grid, "var(--gen)", W(sys.generator), sc.generator ? `of ${scaleKW(sc.generator)}` : "running"), genSub, ' style="border-color:#6b3a1d"')
        : text("Generator", W(sys.generator), "c-gen", `<div class="sub">${genSub}</div>`, ' style="border-color:#6b3a1d"');
  }
  return "";
}

// ---------------------------------------------------------------- panels
function blockHtml(type, sys) {
  if (BLOCKS[type]?.tile) return tileHtml(type, sys);
  if (type === "flow") return `<div class="card ov-flow">${flowSvg(sys)}</div>`;
  if (type === "devices") {
    return `<div class="card"><h2>Devices</h2><table>${S.devices.map((d) => `<tr>
      <td><span class="status-dot ${d.status}"></span></td>
      <td><a href="#/device/${d.id}">${esc(d.name)}</a><div class="muted small">${esc(d.info.model || d.kind)} · ${esc(d.serial)} · ${esc(d.transport)}</div></td>
      <td class="num">${d.kind === "inverter" ? `${W(P(d, "pv_total_power"))} PV<br><span class="muted small">${N(P(d, "battery_soc"))}% · ${W(P(d, "battery_power"))}</span>` : `${W(P(d, "grid_power"))} grid<br><span class="muted small">${W(sys.load)} load · ${W(P(d, "ups_power"))} backup</span>`}</td>
      <td class="muted small">${d.status === "online" ? ago(d.last_ok) : esc(d.error || d.status)}</td></tr>`).join("")}</table></div>`;
  }
  if (type === "ports") {
    const sp = Object.entries(sys.smart_ports || {});
    if (!sp.length) return "";
    return `<div class="card"><h2>GridBOSS smart ports</h2><div class="grid g4">${sp.map(([p, w]) => {
      const mode = gbs()[0]?.snapshot?.port_modes?.[p];
      return `<div class="card tight"><div class="muted small">Port ${p} · ${["Unused", "Smart Load", "AC Couple"][mode] ?? "?"}</div><div style="font-size:18px;font-weight:650">${W(w)}</div></div>`;
    }).join("")}</div></div>`;
  }
  if (type === "actions") {
    return `<div class="card"><h2>Quick actions</h2><div class="row"><a class="btn" href="#/controls">⚡ Charge from grid / all controls</a><a class="btn" href="#/charts">📈 Charts</a></div></div>`;
  }
  return "";
}

// A device can keep its own layout (phone, wall tablet); otherwise everyone shares the saved one.
const LOCAL_LAYOUT = "eg4l.layout";
function localLayout() {
  try { const v = JSON.parse(localStorage.getItem(LOCAL_LAYOUT) || "null"); return Array.isArray(v) && v.length ? v : null; } catch { return null; }
}

// ---------------------------------------------------------------- the page
PAGES.overview = (el) => {
  el.classList.add("ov");
  el.innerHTML = `<div data-banners></div>
    <div class="dash-head"><span data-tilebar></span><button data-cust class="small-btn">Customize layout</button></div>
    <div class="dash" data-dash></div>`;
  const dash = $("[data-dash]", el);
  let layout = [], editing = false, ready = false, n = 0, wasEmpty = false;
  let own = !!localLayout();  // this device has its own layout
  const save = () => {
    if (own) {
      try { localStorage.setItem(LOCAL_LAYOUT, JSON.stringify(layout)); } catch { toast("This browser can't store a layout", true); }
      return Promise.resolve();
    }
    return api("/api/dashboard", { method: "PUT", body: layout }).catch((e) => toast(e.message, true));
  };

  const empty = () => {
    if (!S) { dash.innerHTML = `<div class="empty" style="grid-column:1/-1">Loading…</div>`; return true; }
    if (!S.devices.length) {
      dash.innerHTML = `<div class="card empty" style="grid-column:1/-1"><h2>No devices yet</h2><p>Add your FlexBOSS inverters and GridBOSS under <a href="#/setup">Setup</a>, or turn on the simulator there to explore.</p></div>`;
      return true;
    }
    return false;
  };

  const banners = () => {
    const sys = S?.system || {};
    $("[data-banners]", el).innerHTML = `${S?.simulator ? `<div class="banner info">Simulator mode is on — simulated FlexBOSS21 ×2 + GridBOSS. Turn it off in Setup.</div>` : ""}
      ${Object.keys(sys.boost || {}).length ? `<div class="banner warn">AC charge boost active: ${boostStatus("*")}</div>` : ""}`;
  };

  // Tiles that sit next to each other share the row evenly (up to 6 per row).
  const placeTiles = () => {
    const shells = $$(".dash-item", dash);
    let run = [];
    const flush = () => {
      const per = Math.min(Math.max(run.length, 1), 6);
      run.forEach((s) => s.style.setProperty("--span", String(Math.floor(60 / per))));
      run = [];
    };
    for (const s of shells) {
      if (s.classList.contains("is-tile") && !s.hidden) run.push(s);
      else if (!s.hidden) flush();
    }
    flush();
  };

  const live = () => {
    if (!ready) return;
    if (empty()) { wasEmpty = true; return; }
    if (wasEmpty) { wasEmpty = false; build(); return; }  // devices just appeared
    banners();
    const sys = S.system;
    $$(".dash-item[data-live]", dash).forEach((shell) => {
      const it = layout[shell.dataset.i];
      const html = blockHtml(it.type, sys);
      const body = $(".dash-body", shell);
      if (!html && editing) {
        body.innerHTML = `<div class="card kpi muted small dash-ghost">${esc(itemTitle(it))}<br>${it.type === "tile_generator" ? "shows while the generator runs" : "nothing to show right now"}</div>`;
        shell.hidden = false;
      } else {
        body.innerHTML = html;
        shell.hidden = !html;
      }
    });
    placeTiles();
  };

  const drawCharts = () => $$(".dash-item[data-chart]", dash).forEach((shell) =>
    renderWidget(shell, layout[shell.dataset.i]).catch((e) => { const b = $("[data-wb]", shell); if (b) b.textContent = e.message; }));

  const tools = (it, i) => `<div class="dash-tools">
      <span class="dash-grip" title="Drag to move">⠿</span><b class="small">${esc(itemTitle(it))}</b>
      <span class="dash-tools-r">
        <button data-mv="${i}" data-d="-1" title="Move earlier">↑</button><button data-mv="${i}" data-d="1" title="Move later">↓</button>
        <select data-pos="${i}" title="Move to position">${layout.map((_, j) => `<option value="${j}" ${j === i ? "selected" : ""}>#${j + 1}</option>`).join("")}</select>
        ${isTile(it) ? "" : `<select data-sz="${i}">${SIZES.map(([k, l]) => `<option value="${k}" ${k === sizeOf(it) ? "selected" : ""}>${l}</option>`).join("")}</select>
        <label class="small dash-tall"><input type="checkbox" data-tall="${i}" ${it.tall ? "checked" : ""}> Tall</label>`}
        <button class="danger" data-rm="${i}" title="Remove">✕</button></span></div>`;

  const build = () => {
    if (empty()) { wasEmpty = true; return; }
    wasEmpty = false;
    dash.classList.toggle("editing", editing);
    dash.innerHTML = layout.map((it, i) => {
      const chart = isChart(it), meta = WIDGETS[it.type];
      const span = isTile(it) ? 10 : SPAN[sizeOf(it)] || 30;
      const head = chart ? `<div class="card"><div class="row between" style="margin-bottom:6px"><h2 style="margin:0">${esc(itemTitle(it))}</h2>
          <div class="row">${meta.hours ? `<select data-h="${i}">${RANGES.map(([h, l]) => `<option value="${h}" ${h === (it.hours || 24) ? "selected" : ""}>${l}</option>`).join("")}</select>` : ""}
          ${meta.days ? `<select data-dd="${i}">${[7, 14, 30, 60, 90].map((d) => `<option value="${d}" ${d === (it.days || 14) ? "selected" : ""}>${d} days</option>`).join("")}</select>` : ""}</div></div>
          <div data-wb class="muted small">Loading…</div></div>` : "";
      return `<div class="dash-item ${isTile(it) ? "is-tile" : ""} ${it.tall && !isTile(it) ? "is-tall" : ""}" data-i="${i}" ${chart ? "data-chart" : "data-live"}
          style="--span:${span}" ${editing ? 'draggable="true"' : ""}>${editing ? tools(it, i) : ""}<div class="dash-body">${head}</div></div>`;
    }).join("") + (editing ? addPanel() : "");
    live();
    drawCharts();
    wire();
  };

  const addPanel = () => {
    const have = new Set(layout.map((it) => it.type));
    const blocks = Object.entries(BLOCKS).filter(([k]) => !have.has(k));
    return `<div class="card dash-add" style="grid-column:1/-1"><div class="row" style="flex-wrap:wrap;gap:8px">
      <b>Add to the Overview:</b><select data-new>
        ${blocks.length ? `<optgroup label="Tiles and panels">${blocks.map(([k, v]) => `<option value="${k}">${esc(v.title)}${v.tile ? " tile" : ""}</option>`).join("")}</optgroup>` : ""}
        <optgroup label="Charts">${Object.entries(WIDGETS).map(([k, v]) => `<option value="${k}">${esc(v.title)}</option>`).join("")}</optgroup></select>
      <button class="primary" data-addw>Add</button><button data-reset>Reset to default</button>
      <span class="small muted">Drag items by ⠿, or use ↑ ↓ and the position number.</span></div></div>`;
  };

  const move = (from, to) => {
    to = Math.max(0, Math.min(layout.length - 1, to));
    if (from === to) return;
    const [it] = layout.splice(from, 1);
    layout.splice(to, 0, it);
    save();
    build();
  };

  const wire = () => {
    $$("[data-h]", dash).forEach((s) => (s.onchange = () => { layout[s.dataset.h].hours = Number(s.value); save(); drawCharts(); }));
    $$("[data-dd]", dash).forEach((s) => (s.onchange = () => { layout[s.dataset.dd].days = Number(s.value); save(); drawCharts(); }));
    if (!editing) return;
    $$("[data-mv]", dash).forEach((b) => (b.onclick = () => move(Number(b.dataset.mv), Number(b.dataset.mv) + Number(b.dataset.d))));
    $$("[data-pos]", dash).forEach((s) => (s.onchange = () => move(Number(s.dataset.pos), Number(s.value))));
    $$("[data-sz]", dash).forEach((s) => (s.onchange = () => { const it = layout[s.dataset.sz]; it.size = s.value; delete it.wide; save(); build(); }));
    $$("[data-tall]", dash).forEach((c) => (c.onchange = () => { layout[c.dataset.tall].tall = c.checked; save(); build(); }));
    $$("[data-rm]", dash).forEach((b) => (b.onclick = () => { layout.splice(Number(b.dataset.rm), 1); save(); build(); }));
    $("[data-addw]", dash)?.addEventListener("click", () => {
      const t = $("[data-new]", dash).value;
      layout.push(BLOCKS[t] ? { type: t, ...(BLOCKS[t].size ? { size: BLOCKS[t].size } : {}) } : { type: t, hours: 24, size: t === "forecast" || t === "power" ? "full" : "half" });
      save(); build();
    });
    $("[data-reset]", dash)?.addEventListener("click", async () => {
      if (!(await confirmBox("Reset the Overview layout?", "Puts every tile, panel and chart back in the standard order and sizes.", "Reset"))) return;
      layout = DEFAULT_LAYOUT.map((x) => ({ ...x }));
      save(); build();
    });
    // drag and drop (mouse); touch screens use the arrows and position menu
    let from = null;
    $$(".dash-item", dash).forEach((shell) => {
      shell.addEventListener("dragstart", (e) => { from = Number(shell.dataset.i); shell.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(from)); });
      shell.addEventListener("dragend", () => { shell.classList.remove("dragging"); $$(".drop-before,.drop-after", dash).forEach((x) => x.classList.remove("drop-before", "drop-after")); });
      shell.addEventListener("dragover", (e) => {
        if (from === null) return;
        e.preventDefault();
        const r = shell.getBoundingClientRect();
        const after = isTile(layout[shell.dataset.i]) || r.height < 140 ? e.clientX > r.left + r.width / 2 : e.clientY > r.top + r.height / 2;
        $$(".drop-before,.drop-after", dash).forEach((x) => x.classList.remove("drop-before", "drop-after"));
        shell.classList.add(after ? "drop-after" : "drop-before");
      });
      shell.addEventListener("drop", (e) => {
        e.preventDefault();
        if (from === null) return;
        const to = Number(shell.dataset.i), after = shell.classList.contains("drop-after");
        let dest = to + (after ? 1 : 0);
        if (from < dest) dest -= 1;
        const f = from;
        from = null;
        move(f, dest);
      });
    });
  };

  const tileBar = () => {
    const box = $("[data-tilebar]", el);
    if (!editing) { box.innerHTML = ""; return; }
    let mine = "";
    try { mine = localStorage.getItem("eg4l.tiles") || ""; } catch { /* private mode */ }
    const def = (S?.scales?.style || "text") === "gauge" ? "gauges" : "text";
    const canShare = typeof hasRole !== "function" || hasRole("operator");
    box.innerHTML = `<span class="small">Layout:</span> <select data-lsel>
        <option value="shared" ${!own ? "selected" : ""} ${canShare ? "" : "disabled"}>Shared with everyone</option>
        <option value="own" ${own ? "selected" : ""}>Just this device</option></select>
      <span class="small" style="margin-left:8px">Tiles on this device:</span> <select data-tsel><option value="" ${!mine ? "selected" : ""}>Default (${def})</option>
      <option value="text" ${mine === "text" ? "selected" : ""}>Text</option><option value="gauge" ${mine === "gauge" ? "selected" : ""}>Text with arc gauges</option></select>`;
    $("[data-lsel]", box).onchange = async (e) => {
      if (e.target.value === "own") {  // start from what's on screen now
        own = true;
        save();
        toast("This device now keeps its own layout");
      } else {
        own = false;
        try { localStorage.removeItem(LOCAL_LAYOUT); } catch { /* private mode */ }
        layout = await api("/api/dashboard");
        toast("Using the shared layout");
      }
      build();
    };
    $("[data-tsel]", box).onchange = (e) => {
      try { e.target.value ? localStorage.setItem("eg4l.tiles", e.target.value) : localStorage.removeItem("eg4l.tiles"); } catch { /* private mode */ }
      live();
    };
  };

  $("[data-cust]", el).onclick = () => {
    editing = !editing;
    if (editing && !own && typeof hasRole === "function" && !hasRole("operator")) {
      own = true;  // viewers can't change the shared layout, but can arrange their own screen
      save();
    }
    $("[data-cust]", el).textContent = editing ? "Done" : "Customize layout";
    $("[data-cust]", el).classList.toggle("primary", editing);
    tileBar();
    build();
  };

  (own ? Promise.resolve(localLayout()) : api("/api/dashboard"))
    .then((l) => { layout = l; ready = true; build(); })
    .catch((e) => { dash.innerHTML = `<div class="empty">${esc(e.message)}</div>`; });
  if (S) banners();
  return {
    update: () => {
      if (!ready) return;
      if (editing) { banners(); return; }  // don't redraw under the user's pointer while arranging
      live();
      if (++n % 20 === 0) drawCharts();
    },
    refreshWidgets: build,
  };
};
