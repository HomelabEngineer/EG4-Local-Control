/* EG4 Local Control — automations, alerts, storm mode, MQTT/evcc and history import pages. */
"use strict";

const getCfg = () => api("/api/config");
const putCfg = (c) => api("/api/config", { method: "PUT", body: c });
const uid = () => Math.random().toString(16).slice(2, 10);
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : "–");

function formVals(root) {
  const o = {};
  $$("[data-k]", root).forEach((x) => {
    const k = x.dataset.k;
    let v = x.type === "checkbox" ? x.checked : x.type === "number" ? (x.value === "" ? null : Number(x.value)) : x.value;
    o[k] = v;
  });
  return o;
}
const fInput = (k, label, v, type = "text", extra = "") =>
  `<label class="field">${label}<input data-k="${k}" type="${type}" value="${esc(v ?? "")}" ${extra}></label>`;
const fCheck = (k, label, v) => `<label class="row small"><input type="checkbox" data-k="${k}" ${v ? "checked" : ""}> ${label}</label>`;
const fSelect = (k, label, v, opts) =>
  `<label class="field">${label}<select data-k="${k}">${opts.map(([val, l]) => `<option value="${esc(val)}" ${String(val) === String(v) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>`;

// ================================================================== AUTOMATIONS
const RULE_TEMPLATES = {
  "Grid outage alert": {
    trigger: "condition", match: "all", conditions: [{ metric: "grid_down", op: "==", value: "true" }], for_seconds: 10, cooldown_s: 60,
    actions: [{ type: "notify", level: "critical", title: "Grid outage", message: "Grid is DOWN. Battery {soc}%, load {load} W, solar {pv} W." }],
    clear_actions: [{ type: "notify", level: "info", title: "Grid restored", message: "Grid is back. Battery {soc}%." }],
  },
  "Low battery alert": {
    trigger: "condition", match: "all", conditions: [{ metric: "soc", op: "<", value: "25" }], for_seconds: 120, cooldown_s: 3600,
    actions: [{ type: "notify", level: "warning", title: "Battery low", message: "Battery at {soc}% (load {load} W, grid {grid} W)." }],
  },
  "Device offline alert": {
    trigger: "condition", match: "all", conditions: [{ metric: "devices_offline", op: ">", value: "0" }], for_seconds: 300, cooldown_s: 3600,
    actions: [{ type: "notify", level: "warning", title: "Device offline", message: "{devices_offline} device(s) not responding." }],
    clear_actions: [{ type: "notify", level: "info", title: "Devices back online", message: "All devices online again." }],
  },
  "Evening: raise discharge cut-off": {
    trigger: "schedule", schedule: { time: "21:00", days: [0, 1, 2, 3, 4, 5, 6] },
    actions: [{ type: "set", target: "all", kind: "value", addr: 105, value: 40 }],
  },
  "Morning: lower discharge cut-off": {
    trigger: "schedule", schedule: { time: "07:00", days: [0, 1, 2, 3, 4, 5, 6] },
    actions: [{ type: "set", target: "all", kind: "value", addr: 105, value: 20 }],
  },
  "Grid outage: keep 30% off-grid reserve": {
    trigger: "condition", match: "all", conditions: [{ metric: "grid_down", op: "==", value: "true" }], for_seconds: 5,
    actions: [{ type: "set", target: "all", kind: "value", addr: 125, value: 30 }, { type: "notify", level: "critical", title: "Grid outage", message: "Off-grid cut-off raised to 30%." }],
    clear_actions: [{ type: "set", target: "all", kind: "value", addr: 125, value: 15 }],
  },
  "Outage: start generator below 30%": {
    trigger: "condition", match: "all", conditions: [{ metric: "grid_down", op: "==", value: "true" }, { metric: "soc", op: "<", value: "30" }], for_seconds: 60, cooldown_s: 600,
    actions: [{ type: "action", target: "gridboss", action: "generator_start" }, { type: "notify", level: "critical", title: "Generator started", message: "Grid down and battery at {soc}% — generator start sent." }],
  },
  "Generator: stop at 85% or when grid returns": {
    trigger: "condition", match: "any", conditions: [{ metric: "soc", op: ">=", value: "85" }, { metric: "grid_down", op: "==", value: "false" }], for_seconds: 60, cooldown_s: 600,
    actions: [{ type: "action", target: "gridboss", action: "generator_stop" }],
  },
  "Hot inverter alert": {
    trigger: "condition", match: "all", conditions: [{ metric: "inverter_temp_max", op: ">", value: "75" }], for_seconds: 60, cooldown_s: 1800,
    actions: [{ type: "notify", level: "warning", title: "Inverter hot", message: "Hottest inverter at {inverter_temp_max} °C." }],
  },
};
const ACTION_TYPES = [["notify", "Send alert"], ["set", "Change a setting"], ["action", "Run a control"], ["webhook", "Call a webhook"], ["storm", "Storm mode"]];
const CONTROL_ACTIONS = [["quick_charge_start", "Quick Charge start"], ["quick_charge_stop", "Quick Charge stop"], ["boost_start", "AC Charge Boost start"], ["boost_stop", "AC Charge Boost stop"], ["quick_discharge_start", "Quick discharge start (cloud)"], ["quick_discharge_stop", "Quick discharge stop (cloud)"], ["generator_start", "Generator START (GridBOSS)"], ["generator_stop", "Generator STOP (GridBOSS)"]];

function describeRule(r) {
  const cond = r.trigger === "schedule"
    ? `at ${r.schedule?.time || "?"} ${(r.schedule?.days || []).length === 7 ? "every day" : "on " + (r.schedule?.days || []).map((d) => "MTWTFSS"[d]).join("")}`
    : (r.conditions || []).map((c) => `${c.metric} ${c.op} ${c.value}`).join(r.match === "any" ? " OR " : " AND ") + (r.for_seconds ? ` for ${r.for_seconds}s` : "");
  const acts = (r.actions || []).map((a) => a.type === "set" ? `set ${a.kind === "bit" ? a.key : "reg " + a.addr}=${a.value}` : a.type === "action" ? a.action : a.type).join(", ");
  return `<b>When</b> ${esc(cond)} <b>→</b> ${esc(acts || "nothing")}${(r.clear_actions || []).length ? ` <span class="muted">(+ ${r.clear_actions.length} on clear)</span>` : ""}`;
}

PAGES.automations = (el, [tab = "rules"]) => {
  el.innerHTML = `<div class="row between"><h1>Automations &amp; alerts</h1><div class="row" data-sim></div></div>
    <div class="tabs">${[["rules", "Rules"], ["channels", "Alert channels"], ["log", "Activity"]].map(([k, l]) => `<a href="#/automations/${k}" class="${k === tab ? "active" : ""}">${l}</a>`).join("")}</div><div data-b></div>`;
  if (S?.simulator) {
    $("[data-sim]", el).innerHTML = `<span class="muted small">Simulator:</span><button data-g="1">Cut grid</button><button data-g="0">Restore grid</button>`;
    $$("[data-g]", el).forEach((b) => (b.onclick = () => run(() => post("/api/sim/grid", { down: b.dataset.g === "1" }), "Simulated grid " + (b.dataset.g === "1" ? "outage" : "restored"))));
  }
  const body = $("[data-b]", el);
  if (tab === "channels") return channelsTab(body);
  if (tab === "log") return logTab(body);
  return rulesTab(body);
};

function rulesTab(el) {
  let meta;
  const load = async () => {
    meta = await api("/api/automations");
    draw();
  };
  const save = async () => { await run(() => api("/api/automations", { method: "PUT", body: meta.rules }), "Automations saved"); await load(); };
  const draw = () => {
    el.innerHTML = `<div class="row" style="margin-bottom:12px"><button class="primary" data-new>New rule</button>
      <select data-tpl><option value="">Add from template…</option>${Object.keys(RULE_TEMPLATES).map((k) => `<option>${esc(k)}</option>`).join("")}</select>
      <span class="muted small">Rules are checked every 5 s. Messages can use {soc}, {pv}, {grid}, {load}, {battery}, {rule}… </span></div>
      <div class="card">${meta.rules.length ? `<table>${meta.rules.map((r, i) => {
        const st = meta.state[r.id] || {};
        return `<tr><td>${toggle(r.enabled !== false, `data-en="${i}"`)}</td><td><b>${esc(r.name || "Rule")}</b> ${st.active ? '<span class="chip on">active</span>' : ""}<div class="small">${describeRule(r)}</div>${st.last_fired ? `<div class="muted small">last fired ${fmtTime(st.last_fired)}</div>` : ""}</td>
        <td style="white-space:nowrap"><button data-run="${r.id}">Run now</button> <button data-ed="${i}">Edit</button> <button class="danger" data-rm="${i}">Delete</button></td></tr>`;
      }).join("")}</table>` : `<div class="empty">No rules yet — start from a template.</div>`}</div>
      <details style="margin-top:14px"><summary>Current values available to rules</summary><div class="card kv small">${Object.entries(meta.metrics).map(([k, l]) => `<div>${esc(l)} <span class="mono muted">${k}</span></div><div>${esc(meta.values[k] ?? "–")}</div>`).join("")}</div></details>`;
    $("[data-new]", el).onclick = () => editRule(null);
    $("[data-tpl]", el).onchange = (e) => { if (e.target.value) editRule(null, { name: e.target.value, enabled: true, ...JSON.parse(JSON.stringify(RULE_TEMPLATES[e.target.value])) }); e.target.value = ""; };
    $$("[data-en]", el).forEach((x) => (x.onchange = () => { meta.rules[x.dataset.en].enabled = x.checked; save(); }));
    $$("[data-ed]", el).forEach((b) => (b.onclick = () => editRule(Number(b.dataset.ed))));
    $$("[data-rm]", el).forEach((b) => (b.onclick = async () => { if (await confirmBox("Delete rule?", esc(meta.rules[b.dataset.rm].name), "Delete", true)) { meta.rules.splice(Number(b.dataset.rm), 1); save(); } }));
    $$("[data-run]", el).forEach((b) => (b.onclick = async () => {
      if (!(await confirmBox("Run this rule's actions now?", "Its actions run once, regardless of conditions.", "Run"))) return;
      const r = await run(() => post(`/api/automations/${b.dataset.run}/run`));
      toast(r.results.map((x) => `${x.type}: ${x.ok ? "ok" : x.error}`).join(" · "), r.results.some((x) => !x.ok));
    }));
  };

  const editRule = (idx, preset) => {
    const r = JSON.parse(JSON.stringify(preset || (idx == null ? { name: "", enabled: true, trigger: "condition", match: "all", conditions: [{ metric: "soc", op: "<", value: "20" }], for_seconds: 30, cooldown_s: 300, actions: [], clear_actions: [] } : meta.rules[idx])));
    r.actions ||= []; r.clear_actions ||= []; r.conditions ||= []; r.schedule ||= { time: "12:00", days: [0, 1, 2, 3, 4, 5, 6] };
    const metricOpts = Object.entries(meta.metrics).map(([k, l]) => [k, l]);
    const tgtOpts = [["all", "All inverters"], ...meta.devices.filter((d) => d.kind === "inverter").map((d) => [d.id, d.name]),
      ...(meta.devices.some((d) => d.kind === "gridboss") ? [["gridboss", "GridBOSS (generator actions)"]] : [])];
    const numOpts = CURATED.numbers.map(([a, l]) => `<option value="${a}">${esc(l)}</option>`).join("");
    const bitOpts = CURATED.toggles.map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join("");
    const actionHtml = (a, list, i) => {
      const f = (k, l, t = "text") => `<label class="field">${l}<input data-a="${k}" type="${t}" value="${esc(a[k] ?? "")}"></label>`;
      let inner = "";
      if (a.type === "notify") inner = f("title", "Title") + `<label class="field" style="grid-column:1/-1">Message<input data-a="message" value="${esc(a.message ?? "")}"></label>` +
        `<label class="field">Level<select data-a="level">${["info", "warning", "critical"].map((x) => `<option ${a.level === x ? "selected" : ""}>${x}</option>`).join("")}</select></label>` +
        `<label class="field">Channels (none ticked = all)<div class="row">${meta.channels.map((c) => `<label class="small"><input type="checkbox" data-ch="${c.id}" ${(a.channels || []).includes(c.id) ? "checked" : ""}> ${esc(c.name || c.type)}</label>`).join("") || '<span class="muted small">no channels yet</span>'}</div></label>`;
      else if (a.type === "webhook") inner = f("url", "URL") + `<label class="field">Method<select data-a="method">${["POST", "GET", "PUT"].map((x) => `<option ${a.method === x ? "selected" : ""}>${x}</option>`).join("")}</select></label>` + `<label class="field" style="grid-column:1/-1">Body (template, optional)<input data-a="body" value="${esc(a.body ?? "")}" placeholder='{"soc": {soc}}'></label>`;
      else if (a.type === "set") inner = `<label class="field">Target<select data-a="target">${tgtOpts.map(([v, l]) => `<option value="${v}" ${a.target === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>` +
        `<label class="field">Kind<select data-a="kind">${[["value", "Number setting"], ["bit", "On/off function"], ["time", "Schedule time"]].map(([v, l]) => `<option value="${v}" ${a.kind === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>` +
        (a.kind === "bit" ? `<label class="field">Function key<input data-a="key" list="bitkeys" value="${esc(a.key ?? "")}"></label><label class="field">Value<select data-a="value"><option value="true" ${String(a.value ?? true) === "true" ? "selected" : ""}>On</option><option value="false" ${String(a.value ?? true) === "false" ? "selected" : ""}>Off</option></select></label>`
          : `<label class="field">Register<input data-a="addr" type="number" list="numregs" value="${esc(a.addr ?? "")}"></label>` + f("value", a.kind === "time" ? "Value (HH:MM)" : "Value (kW/V/%/A or raw)")) +
        `<datalist id="numregs">${numOpts}</datalist><datalist id="bitkeys">${bitOpts}</datalist>`;
      else if (a.type === "action") inner = `<label class="field">Target<select data-a="target">${tgtOpts.map(([v, l]) => `<option value="${v}" ${a.target === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>` +
        `<label class="field">Control<select data-a="action">${CONTROL_ACTIONS.map(([v, l]) => `<option value="${v}" ${a.action === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>` +
        f("minutes", "Minutes (quick charge / boost)", "number") + f("power_kw", "Boost kW", "number") + f("soc", "Boost target SOC %", "number");
      else if (a.type === "storm") inner = `<label class="field">Storm mode<select data-a="mode">${[["on", "Force ON"], ["off", "Force OFF"], ["auto", "Back to automatic"]].map(([v, l]) => `<option value="${v}" ${a.mode === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
      return `<div class="card tight" style="margin-bottom:8px" data-act="${list}:${i}"><div class="row between"><select data-atype>${ACTION_TYPES.map(([v, l]) => `<option value="${v}" ${a.type === v ? "selected" : ""}>${l}</option>`).join("")}</select><button class="danger" data-adel>Remove</button></div><div class="form" style="margin-top:8px">${inner}</div></div>`;
    };
    modal(idx == null ? "New rule" : "Edit rule", `<div data-ed></div><div class="row" style="justify-content:flex-end;margin-top:14px"><button data-x>Cancel</button><button class="primary" data-ok>Save rule</button></div>`, (m, close) => {
      const box = $("[data-ed]", m);
      const collect = () => {
        const v = formVals($("[data-top]", box));
        r.name = v.name; r.trigger = v.trigger; r.match = v.match; r.for_seconds = v.for_seconds || 0; r.cooldown_s = v.cooldown_s || 0;
        r.window = v.wstart && v.wend ? { start: v.wstart, end: v.wend } : null;
        r.schedule = { time: v.stime, days: $$("[data-day]", box).filter((x) => x.checked).map((x) => Number(x.dataset.day)) };
        r.conditions = $$("[data-cond]", box).map((row) => ({ metric: $("[data-c=metric]", row).value, op: $("[data-c=op]", row).value, value: $("[data-c=value]", row).value }));
        for (const list of ["actions", "clear_actions"]) {
          r[list] = $$(`[data-act^="${list}:"]`, box).map((card) => {
            const a = { type: $("[data-atype]", card).value };
            $$("[data-a]", card).forEach((x) => { let val = x.value; if (x.type === "number") val = val === "" ? undefined : Number(val); if (val !== undefined && val !== "") a[x.dataset.a] = val; });
            const chs = $$("[data-ch]", card).filter((x) => x.checked).map((x) => x.dataset.ch);
            if (a.type === "notify") a.channels = chs;
            if (a.type === "set" && a.kind === "bit") a.value = a.value === "true";
            if (a.type === "set" && a.kind === "value") a.value = Number(a.value);
            return a;
          });
        }
      };
      const render = () => {
        box.innerHTML = `<div data-top><div class="form">${fInput("name", "Name", r.name)}${fSelect("trigger", "Trigger", r.trigger, [["condition", "When conditions are met"], ["schedule", "At a time of day"]])}</div>
          ${r.trigger === "schedule" ? `<h3>Schedule</h3><div class="row">${fInput("stime", "Time", r.schedule.time, "time")}<div class="row">${"Mon Tue Wed Thu Fri Sat Sun".split(" ").map((d, i) => `<label class="small"><input type="checkbox" data-day="${i}" ${r.schedule.days.includes(i) ? "checked" : ""}> ${d}</label>`).join("")}</div></div>`
          : `<h3>Conditions</h3>${r.conditions.map((c, i) => `<div class="row" data-cond style="margin-bottom:6px"><select data-c="metric">${metricOpts.map(([k, l]) => `<option value="${k}" ${c.metric === k ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>
              <select data-c="op">${meta.ops.map((o) => `<option ${c.op === o ? "selected" : ""}>${esc(o)}</option>`).join("")}</select><input data-c="value" value="${esc(c.value)}" style="width:100px"><button data-cdel="${i}">✕</button></div>`).join("")}
            <button data-cadd>+ Condition</button>
            <div class="form" style="margin-top:10px">${fSelect("match", "Match", r.match, [["all", "All conditions"], ["any", "Any condition"]])}${fInput("for_seconds", "True for (seconds)", r.for_seconds, "number")}${fInput("cooldown_s", "Cooldown between firings (s)", r.cooldown_s, "number")}
            ${fInput("wstart", "Only between (start, optional)", r.window?.start || "", "time")}${fInput("wend", "…and (end)", r.window?.end || "", "time")}</div>`}</div>
          <h3>Actions</h3>${r.actions.map((a, i) => actionHtml(a, "actions", i)).join("")}<button data-aadd="actions">+ Action</button>
          ${r.trigger === "condition" ? `<h3>When the conditions clear (optional)</h3>${r.clear_actions.map((a, i) => actionHtml(a, "clear_actions", i)).join("")}<button data-aadd="clear_actions">+ Clear action</button>` : ""}`;
        $('[data-k="trigger"]', box).onchange = () => { collect(); render(); };
        $$("[data-cdel]", box).forEach((b) => (b.onclick = () => { collect(); r.conditions.splice(Number(b.dataset.cdel), 1); render(); }));
        $("[data-cadd]", box)?.addEventListener("click", () => { collect(); r.conditions.push({ metric: "soc", op: "<", value: "20" }); render(); });
        $$("[data-aadd]", box).forEach((b) => (b.onclick = () => { collect(); r[b.dataset.aadd].push({ type: "notify", level: "info", title: "{rule}", message: "" }); render(); }));
        $$("[data-act]", box).forEach((card) => {
          const [list, i] = card.dataset.act.split(":");
          $("[data-adel]", card).onclick = () => { collect(); r[list].splice(Number(i), 1); render(); };
          $("[data-atype]", card).onchange = (e) => { collect(); r[list][i] = { type: e.target.value, target: "all", kind: "value", action: "quick_charge_start", level: "info" }; render(); };
          const kind = $('[data-a="kind"]', card);
          if (kind) kind.onchange = () => { collect(); render(); };
        });
      };
      render();
      $("[data-x]", m).onclick = close;
      $("[data-ok]", m).onclick = async () => {
        collect();
        if (!r.name) { toast("Give the rule a name", true); return; }
        if (idx == null) meta.rules.push({ id: uid(), ...r }); else meta.rules[idx] = r;
        close(); await save();
      };
    });
  };
  load().catch((e) => (el.innerHTML = esc(e.message)));
  return { update: () => {} };
}

function channelsTab(el) {
  let cfg;
  const draw = () => {
    el.innerHTML = `<div class="row" style="margin-bottom:12px"><button class="primary" data-add>Add channel</button><button data-testall>Send test to all</button></div>
      <div class="card">${cfg.notify.length ? `<table>${cfg.notify.map((c, i) => `<tr><td>${toggle(c.enabled, `data-en="${i}"`)}</td><td><b>${esc(c.name || c.type)}</b><div class="muted small">${c.type} · ${esc(c.type === "webhook" ? c.url : c.type === "gotify" ? c.gotify_url : c.smtp_to)} · min level ${c.min_level}</div></td>
        <td style="white-space:nowrap"><button data-test="${c.id}">Test</button> <button data-ed="${i}">Edit</button> <button class="danger" data-rm="${i}">Delete</button></td></tr>`).join("")}</table>` : `<div class="empty">No alert channels. Add a webhook, e-mail (SMTP) or Gotify server.</div>`}</div>
      <p class="muted small">Webhook default body: <span class="mono">{"title","message","level","ts","metrics":{…}}</span>. A custom body template can use {title}, {message}, {level} — e.g. Discord: <span class="mono">{"content":"**{title}** {message}"}</span>, ntfy: POST to https://ntfy.sh/topic with body <span class="mono">{message}</span>.</p>`;
    $("[data-add]", el).onclick = () => edit(null);
    $$("[data-ed]", el).forEach((b) => (b.onclick = () => edit(Number(b.dataset.ed))));
    $$("[data-rm]", el).forEach((b) => (b.onclick = async () => { cfg.notify.splice(Number(b.dataset.rm), 1); await save(); }));
    $$("[data-en]", el).forEach((x) => (x.onchange = async () => { cfg.notify[x.dataset.en].enabled = x.checked; await save(); }));
    $$("[data-test]", el).forEach((b) => (b.onclick = () => test(b.dataset.test)));
    $("[data-testall]", el).onclick = () => test(null);
  };
  const test = async (id) => {
    const r = await run(() => post("/api/notify/test", id ? { id } : {}));
    toast(Object.entries(r.results).map(([k, v]) => `${k}: ${v}`).join(" · ") || "No enabled channels", !r.ok);
  };
  const save = async () => { await run(() => putCfg(cfg), "Saved"); cfg = await getCfg(); draw(); };
  const edit = (idx) => {
    const c = idx == null ? { id: uid(), name: "", type: "webhook", enabled: true, min_level: "info", method: "POST", headers: {}, smtp_port: 587, smtp_security: "starttls", gotify_priority: 5 } : { ...cfg.notify[idx] };
    modal(idx == null ? "Add alert channel" : "Edit alert channel", `<div data-f></div><div class="row" style="justify-content:flex-end;margin-top:14px"><button data-x>Cancel</button><button class="primary" data-ok>Save</button></div>`, (m, close) => {
      const box = $("[data-f]", m);
      const render = () => {
        const t = c.type;
        box.innerHTML = `<div class="form">${fInput("name", "Name", c.name)}${fSelect("type", "Type", t, [["webhook", "Webhook"], ["smtp", "E-mail (SMTP)"], ["gotify", "Gotify"]])}${fSelect("min_level", "Minimum level", c.min_level, [["info", "Info"], ["warning", "Warning"], ["critical", "Critical"]])}</div>
          <div class="form" style="margin-top:10px">${t === "webhook" ? fInput("url", "URL", c.url) + fSelect("method", "Method", c.method, [["POST", "POST"], ["PUT", "PUT"]]) +
            `<label class="field" style="grid-column:1/-1">Extra headers (JSON)<input data-k="headers_json" value='${esc(JSON.stringify(c.headers || {}))}'></label><label class="field" style="grid-column:1/-1">Body template (optional)<input data-k="body_template" value="${esc(c.body_template || "")}" placeholder='{"text":"{title}: {message}"}'></label>`
          : t === "smtp" ? fInput("smtp_host", "SMTP server", c.smtp_host) + fInput("smtp_port", "Port", c.smtp_port, "number") + fSelect("smtp_security", "Security", c.smtp_security, [["starttls", "STARTTLS (587)"], ["ssl", "SSL/TLS (465)"], ["none", "None"]]) +
            fInput("smtp_user", "Username", c.smtp_user) + fInput("smtp_password", "Password", c.smtp_password, "password") + fInput("smtp_from", "From", c.smtp_from) + fInput("smtp_to", "To (comma separated)", c.smtp_to)
          : fInput("gotify_url", "Gotify URL", c.gotify_url, "text", 'placeholder="https://gotify.example.com"') + fInput("gotify_token", "App token", c.gotify_token, "password") + fInput("gotify_priority", "Priority (critical adds +3)", c.gotify_priority, "number")}</div>`;
        $('[data-k="type"]', box).onchange = () => { Object.assign(c, formVals(box)); render(); };
      };
      render();
      $("[data-x]", m).onclick = close;
      $("[data-ok]", m).onclick = async () => {
        const v = formVals(box);
        if (v.headers_json !== undefined) { try { v.headers = JSON.parse(v.headers_json || "{}"); } catch { toast("Headers must be JSON", true); return; } delete v.headers_json; }
        Object.assign(c, v);
        if (idx == null) cfg.notify.push(c); else cfg.notify[idx] = c;
        close(); await save();
      };
    });
  };
  getCfg().then((c) => { cfg = c; draw(); });
}

function logTab(el) {
  const draw = async () => {
    const l = await api("/api/automations/log");
    el.innerHTML = `<div class="grid g2"><div class="card"><h2>Rule activity</h2><table>${l.rules.slice().reverse().map((x) => `<tr><td class="muted small" style="white-space:nowrap">${fmtTime(x.ts)}</td><td><b>${esc(x.rule)}</b> ${esc(x.event)}<div class="small">${x.results.map((r) => `${esc(r.type)}: ${r.ok ? "ok" : `<span style="color:var(--danger)">${esc(r.error)}</span>`}`).join(" · ")}</div></td></tr>`).join("") || "<tr><td class='muted'>Nothing yet.</td></tr>"}</table></div>
      <div class="card"><h2>Alerts sent</h2><table>${l.alerts.slice().reverse().map((x) => `<tr><td class="muted small" style="white-space:nowrap">${fmtTime(x.ts)}</td><td><span class="pill ${x.level === "critical" ? "bad" : x.level === "warning" ? "warn" : ""}">${x.level}</span> <b>${esc(x.title)}</b><div class="small">${esc(x.message)}</div><div class="muted small">${Object.entries(x.results).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join(" · ") || "no channels"}</div></td></tr>`).join("") || "<tr><td class='muted'>Nothing yet.</td></tr>"}</table></div></div>`;
  };
  draw();
  let n = 0;
  return { update: () => { if (++n % 3 === 0) draw(); } };
}

// ================================================================== STORM MODE
const capFirst = (t) => (t ? t[0].toUpperCase() + t.slice(1) : "");
PAGES.storm = (el) => {
  let data;
  const load = async () => { data = await api("/api/storm"); draw(); };
  const draw = () => {
    const st = data.state, c = data.config;
    const mode = st.manual || "auto";
    el.innerHTML = `<h1>⛈ Storm Mode</h1>
      <div class="grid g2">
        <div class="card"><div class="row between"><h2>Status</h2><span class="pill ${st.active ? "warn" : "ok"}">${st.active ? "ACTIVE" : "inactive"}</span></div>
          <div class="kv small"><div>Mode</div><div>${mode === "auto" ? "Automatic" : mode === "on" ? "Forced ON" : "Forced OFF"}</div><div>Reason</div><div>${esc(st.reason || "–")}</div>
          <div>Location</div><div>${esc(st.place || c.zip_code || "–")} ${c.lat != null ? `<span class="muted">(${c.lat}, ${c.lon})</span>` : ""}</div><div>Last weather check</div><div>${fmtTime(st.last_check)}</div>
          ${st.active_since ? `<div>Active since</div><div>${fmtTime(st.active_since)}</div>` : ""}${st.clear_after ? `<div>Ends after</div><div>${fmtTime(st.clear_after)}</div>` : ""}
          ${c.precharge ? `<div>Grid pre-charge</div><div>${st.active ? `${esc(capFirst(st.charge_note || data.charge_plan.note))}` : `<span class="muted">when active: ${esc(data.charge_plan.note)}</span>`}</div>` : ""}
          <div>Peak hours</div><div>${(c.peak_periods || []).length ? (data.peak_now ? `<b>now</b>, until ${esc(data.peak_until)}` : "not now") : '<span class="muted">none set</span>'}</div>
          ${c.solar_first !== "off" ? `<div>Solar for the battery</div><div>${data.solar_first_now ? "<b>on</b>: evcc is sent no spare solar" : `<span class="muted">${st.active ? "not now" : "when active"}${c.solar_first === "peak" ? " (peak hours only)" : ""}</span>`}</div>` : ""}</div>
          ${st.error ? `<div class="banner bad small" style="margin-top:10px">${esc(st.error)}</div>` : ""}
          <div class="row" style="margin-top:12px"><button data-m="auto" ${mode === "auto" ? "disabled" : ""}>Automatic</button><button class="danger" data-m="on">Force ON</button><button data-m="off">Force OFF</button><button data-check>Check weather now</button></div>
          <h3>Active NWS alerts for your location</h3>${(st.alerts || []).length ? `<table>${st.alerts.map((a) => `<tr><td><b>${esc(a.event)}</b> <span class="chip ${c.events.includes(a.event) ? "on" : ""}">${c.events.includes(a.event) ? "triggers" : "ignored"}</span><div class="muted small">${esc(a.headline || "")}</div></td><td class="small muted">${esc((a.onset || "").slice(0, 16).replace("T", " "))} → ${esc((a.ends || "").slice(0, 16).replace("T", " "))}</td></tr>`).join("")}</table>` : `<p class="muted small">None.</p>`}
          ${st.forecast ? `<p class="small">Forecast: ${esc(st.forecast.text)} — ${st.forecast.pct}% at ${esc(st.forecast.time.slice(11, 16))}</p>` : ""}
        </div>
        <div class="card"><h2>Settings</h2><div data-f>
          ${fCheck("enabled", "Enable automatic Storm Mode", c.enabled)}
          <div class="form" style="margin-top:10px">${fInput("zip_code", "ZIP code", c.zip_code)}${fInput("lat", "Latitude (optional override)", c.lat, "number", 'step="0.0001"')}${fInput("lon", "Longitude", c.lon, "number", 'step="0.0001"')}
          ${fInput("lookahead_hours", "Alert starts within (hours)", c.lookahead_hours, "number")}${fInput("hold_hours", "Stay active after alerts end (h)", c.hold_hours, "number", 'step="0.5"')}${fInput("check_minutes", "Check every (min)", c.check_minutes, "number")}
          ${fInput("forecast_thunder_pct", "Also trigger on thunderstorm forecast ≥ % (0 = off)", c.forecast_thunder_pct, "number")}</div>
          <h3>While active</h3><div class="form">${fInput("reserve_soc", "Keep battery reserve (on-grid cut-off SOC %)", c.reserve_soc, "number", 'min="10" max="100"')}
          ${fCheck("precharge", "Charge batteries from the grid before the storm", c.precharge)}${fInput("precharge_power_kw", "Pre-charge power per inverter (kW)", c.precharge_power_kw, "number", 'step="0.5"')}${fInput("precharge_soc", "Pre-charge target SOC %", c.precharge_soc, "number")}
          ${fCheck("notify", "Send alerts when storm mode starts / ends", c.notify)}</div>
          <h3>Peak hours (time-of-use)</h3>
          <div class="form">${fCheck("offpeak_only", "Only charge from the grid outside peak hours", c.offpeak_only)}
          ${fInput("peak_urgent_hours", "…but charge during peak if the storm is due within (hours, 0 = never)", c.peak_urgent_hours, "number", 'step="0.5" min="0"')}
          ${fSelect("solar_first", "Keep solar for the battery (evcc gets no spare solar)", c.solar_first, [["off", "Off"], ["peak", "During peak hours"], ["always", "Whenever Storm Mode is on"]])}</div>
          <div data-peaks style="margin-top:8px"></div>
          <div class="row" style="margin-top:6px"><button data-addpeak>+ Add peak period</button><span class="small muted">Your utility's peak hours, in this server's local time.</span></div>
          <h3>Storm types that trigger</h3><div class="bits">${data.events.map((e) => `<label class="small"><input type="checkbox" data-ev="${esc(e)}" ${c.events.includes(e) ? "checked" : ""}> ${esc(e)}</label>`).join("")}</div>
          <div class="row" style="margin-top:14px"><button class="primary" data-save>Save</button></div></div>
          <p class="muted small">Weather comes from the US National Weather Service (api.weather.gov, no key needed). While active, the on-grid discharge cut-off (reg 105) is raised on every inverter and, if enabled, an AC charge boost runs; both are restored when Storm Mode ends. If an evcc "hold" also raises reg 105, the higher value wins.</p>
          <p class="muted small"><b>Peak hours:</b> with off-peak charging on, the reserve is still raised right away, but the grid charge pauses during peak hours and resumes when they end (checked every 30 s). If the storm is due sooner than the hours you set, it charges anyway. <b>Keep solar for the battery</b> makes the battery fill from solar before the car: evcc is sent no export or battery charging, and while the battery can take more it's shown a small grid import (up to 1 kW), so it steps solar charging down and stops, and won't start it. evcc's own import statistics include that small amount during these times. An evcc "charge from grid" request is paused too. This ends once the battery reaches the pre-charge target.</p></div>
      </div>`;
    $$("[data-m]", el).forEach((b) => (b.onclick = async () => {
      if (b.dataset.m === "on" && !(await confirmBox("Force Storm Mode on?", `Raises the discharge cut-off to ${c.reserve_soc}%${c.precharge ? ` and charges from the grid to ${c.precharge_soc}%` : ""} on all inverters until you switch back.`, "Force ON", true))) return;
      data.state = (await run(() => post("/api/storm/manual", { mode: b.dataset.m }), "Storm mode: " + b.dataset.m)).state; draw();
    }));
    $("[data-check]", el).onclick = async () => { data.state = (await run(() => post("/api/storm/check"), "Weather checked")).state; draw(); };
    const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    let peaks = (c.peak_periods || []).map((p) => ({ ...p, days: [...p.days] }));
    const drawPeaks = () => {
      $("[data-peaks]", el).innerHTML = peaks.length ? peaks.map((p, i) => `<div class="row peak-row" style="gap:8px;flex-wrap:wrap;margin-bottom:8px">
          <span class="daypick">${DAYS.map((d, j) => `<label class="chip ${p.days.includes(j) ? "on" : ""}"><input type="checkbox" hidden data-pd="${i}" data-day="${j}" ${p.days.includes(j) ? "checked" : ""}>${d}</label>`).join("")}</span>
          <input type="time" data-ps="${i}" value="${esc(p.start)}" style="width:auto"> to <input type="time" data-pe="${i}" value="${esc(p.end)}" style="width:auto">
          <button class="danger" data-prm="${i}" title="Remove">✕</button></div>`).join("") : '<p class="small muted">No peak periods. Add one to use off-peak charging.</p>';
      $$("[data-pd]", el).forEach((x) => (x.onchange = () => {
        const p = peaks[x.dataset.pd], d = Number(x.dataset.day);
        p.days = x.checked ? [...new Set([...p.days, d])].sort() : p.days.filter((y) => y !== d);
        x.parentElement.classList.toggle("on", x.checked);
      }));
      $$("[data-ps]", el).forEach((x) => (x.onchange = () => (peaks[x.dataset.ps].start = x.value)));
      $$("[data-pe]", el).forEach((x) => (x.onchange = () => (peaks[x.dataset.pe].end = x.value)));
      $$("[data-prm]", el).forEach((x) => (x.onclick = () => { peaks.splice(Number(x.dataset.prm), 1); drawPeaks(); }));
    };
    drawPeaks();
    $("[data-addpeak]", el).onclick = () => { peaks.push({ days: [0, 1, 2, 3, 4], start: "16:00", end: "21:00" }); drawPeaks(); };
    $("[data-save]", el).onclick = async () => {
      const v = formVals($("[data-f]", el));
      v.peak_periods = peaks;
      v.events = $$("[data-ev]", el).filter((x) => x.checked).map((x) => x.dataset.ev);
      await run(() => api("/api/storm", { method: "PUT", body: v }), "Storm settings saved");
      load();
    };
  };
  load().catch((e) => (el.innerHTML = esc(e.message)));
};

// ================================================================== INTEGRATIONS (MQTT + evcc)
PAGES.integrations = (el) => {
  let cfg, info;
  const load = async () => { [cfg, info] = await Promise.all([getCfg(), api("/api/integrations")]); draw(); };
  const draw = () => {
    const mq = cfg.mqtt, ev = cfg.evcc, st = info.mqtt, pr = info.probe;
    el.innerHTML = `<h1>MQTT &amp; evcc</h1>
    <div class="grid g2">
      <div class="card"><div class="row between"><h2>MQTT</h2><span class="pill ${st.connected ? "ok" : mq.enabled ? "bad" : ""}" data-mqst>${st.connected ? "connected" : mq.enabled ? "disconnected" : "off"}</span></div>
        <div data-mq><div class="form">${fCheck("enabled", "Enable", mq.enabled)}${fInput("host", "Broker host", mq.host)}${fInput("port", "Port", mq.port, "number")}${fInput("username", "Username", mq.username)}${fInput("password", "Password", mq.password, "password")}
        ${fInput("prefix", "Topic prefix", mq.prefix)}${fCheck("tls", "TLS", mq.tls)}${fCheck("retain", "Retain values", mq.retain)}${fCheck("allow_commands", "Accept JSON commands on &lt;prefix&gt;/command", mq.allow_commands)}</div>
        ${st.error ? `<div class="banner bad small" style="margin-top:8px">${esc(st.error)}</div>` : ""}
        <p class="muted small">Topics: <span class="mono">${esc(mq.prefix)}/total/pv_power/state</span>, <span class="mono">…/total/battery_power/state</span> (+ charge), <span class="mono">…/total/grid_power/state</span> (+ import), <span class="mono">…/total/load_power/state</span>, <span class="mono">…/total/battery_state_of_charge/state</span>, plus <span class="mono">inverter_N/…</span>, <span class="mono">gridboss_N/…</span>, <span class="mono">battery_N_M/…</span> and <span class="mono">evcc/…</span>. Values are plain numbers in W, %, kWh.</p></div></div>
      <div class="card"><div class="row between"><h2>evcc excess-solar probe</h2><span class="pill ${pr.state === "probing" ? "ok" : pr.state === "backoff" || pr.state === "cooldown" ? "warn" : ""}" data-prst>${esc(pr.state)}</span></div>
        <p class="small">When the batteries are full the inverter throttles PV to what's being used, so evcc can't see the spare solar. With the probe on, this app reports a small <b>fake export</b> to evcc (grid value only) so it ramps the car up. The moment that extra load comes from the <b>grid or the battery</b>, the offset drops to 0 and evcc sees the real import, steps back down, and the probe waits for the cooldown before trying again.</p>
        <div class="kv small" data-prv></div>
        <div data-ev><div class="form" style="margin-top:10px">${fCheck("probe_enabled", "Enable probe", ev.probe_enabled)}${fInput("probe_min_soc", "Probe when SOC ≥ %", ev.probe_min_soc, "number")}${fInput("probe_offset_w", "Probe step (W)", ev.probe_offset_w, "number")}
          ${fInput("probe_min_pv_w", "Only when PV ≥ (W)", ev.probe_min_pv_w, "number")}${fInput("import_tolerance_w", "Back off at grid import > (W)", ev.import_tolerance_w, "number")}${fInput("discharge_tolerance_w", "Back off at battery discharge > (W)", ev.discharge_tolerance_w, "number")}
          ${fInput("cooldown_s", "Cooldown after back-off (s)", ev.cooldown_s, "number")}${fInput("charge_power_kw", "evcc 'charge' mode: grid power per inverter (kW)", ev.charge_power_kw, "number")}${fInput("charge_soc", "evcc 'charge' target SOC %", ev.charge_soc, "number")}</div></div>
        <p class="muted small">Tip: set the poll interval (Setup) to 5 s and evcc's <span class="mono">interval</span> to 10–15 s so back-off happens within one evcc cycle. A probe step of about 1–2 A at 240 V (240–480 W) is gentle; 600 W finds the ceiling faster. evcc battery mode now: <b data-bm>${["", "normal", "hold", "charge"][info.batterymode]}</b>.</p></div>
    </div>
    <div class="row" style="margin:14px 0"><button class="primary big" data-save>Save MQTT &amp; evcc settings</button></div>
    <div class="card"><div class="row between"><h2>evcc.yaml samples</h2><div class="tabs" style="margin:0;border:0"><a class="active" data-y="mqtt">MQTT</a><a data-y="http">HTTP (no broker)</a></div></div>
      ${info.auth_required ? `<p class="small">Your web UI has a password, so evcc needs the API token${info.token ? "" : " — <b>generate one</b>"}: <span class="mono">${esc(info.token || "(none)")}</span> <button data-tok>${info.token ? "Regenerate" : "Generate"} token</button></p>` : ""}
      <pre class="mono small" data-yaml style="white-space:pre;overflow:auto;background:var(--bg);padding:12px;border-radius:8px;border:1px solid var(--line)"></pre>
      <button data-copy>Copy</button>
      <p class="muted small">evcc conventions: grid + import / − export; battery + discharge / − charge. The <span class="mono">evcc/grid_power</span> topic includes the probe offset; <span class="mono">evcc/grid_power_real</span> doesn't. Battery mode: 1 normal · 2 hold (raises the on-grid discharge cut-off to the current SOC) · 3 charge (AC charge boost); the original settings come back when evcc returns to normal.</p></div>`;
    let which = "mqtt";
    const showYaml = () => ($("[data-yaml]", el).textContent = info.yaml[which]);
    showYaml();
    $$("[data-y]", el).forEach((a) => (a.onclick = () => { which = a.dataset.y; $$("[data-y]", el).forEach((x) => x.classList.toggle("active", x === a)); showYaml(); }));
    $("[data-copy]", el).onclick = () => navigator.clipboard?.writeText(info.yaml[which]).then(() => toast("Copied"), () => toast("Copy blocked — select the text", true));
    $("[data-tok]", el)?.addEventListener("click", async () => { await run(() => post("/api/token"), "New API token"); load(); });
    $("[data-save]", el).onclick = async () => {
      cfg.mqtt = { ...cfg.mqtt, ...formVals($("[data-mq]", el)) };
      cfg.evcc = { ...cfg.evcc, ...formVals($("[data-ev]", el)) };
      await run(() => putCfg(cfg), "Saved");
      setTimeout(load, 2500);
    };
    live();
  };
  const live = () => {
    const pr = info.probe, e = info.evcc || {};
    const box = $("[data-prv]", el);
    if (box) box.innerHTML = `<div>Probe</div><div>${esc(pr.reason || "–")}</div><div>Real grid</div><div>${W(e.grid_power_real)}</div><div>Grid reported to evcc</div><div>${W(e.grid_power)}</div><div>Offset</div><div>${W(pr.offset)}</div>`;
    const s = $("[data-prst]", el); if (s) s.textContent = pr.state;
    const m = $("[data-mqst]", el); if (m) m.textContent = info.mqtt.connected ? "connected" : cfg.mqtt.enabled ? "disconnected" : "off";
  };
  load().catch((e) => (el.innerHTML = esc(e.message)));
  return { update: async () => { try { const i = await api("/api/integrations"); info.probe = i.probe; info.evcc = i.evcc; info.mqtt = i.mqtt; live(); } catch { /* ignore */ } } };
};

// ================================================================== Solar Assistant history import (on Charts)
const _charts = PAGES.charts;
PAGES.charts = (el, p) => {
  const ret = _charts(el, p);
  const sel = $("[data-range]", el);
  sel.insertAdjacentHTML("beforeend", `<option value="2160">90 days</option><option value="8760">1 year</option>`);
  if (typeof hasRole === "function" && !hasRole("admin")) return ret;  // importing history is for admins
  const box = document.createElement("div");
  box.className = "card";
  box.style.marginTop = "14px";
  box.innerHTML = `<h2>Import history from Solar Assistant</h2>
    <p class="small muted">Brings in older power history from Solar Assistant's InfluxDB (or any InfluxDB 1.x / CSV with the same data). Solar Assistant reads the inverters only, so there is no GridBOSS data — imported grid and load are the inverter-side values. Imported samples never overwrite data this app recorded itself, and daily totals are rebuilt from them. <span data-range-info></span></p>
    <div class="grid g2">
      <div class="card tight"><b>Direct from Solar Assistant's InfluxDB</b>
        <p class="muted small">Solar Assistant's InfluxDB only listens on the Pi itself. Open it to your network for the import:</p>
        <pre class="mono small" style="white-space:pre-wrap;background:var(--bg);padding:8px;border-radius:8px">ssh &lt;user&gt;@&lt;sa-ip&gt;
sudo su
nano /etc/influxdb/influxdb.conf
#   in the [http] section set:
#   bind-address = ":8086"
systemctl restart influxdb</pre>
        <div class="banner warn small" style="margin:8px 0">When the import is done, <b>set it back</b> to <span class="mono">bind-address = "127.0.0.1:8086"</span> and run <span class="mono">systemctl restart influxdb</span> again — the database has no password.</div>
        <div class="form" data-inf>${fInput("host", "Solar Assistant IP", "")}${fInput("port", "Port", 8086, "number")}${fInput("db", "Database", "solar_assistant")}${fInput("user", "User (blank)", "")}${fInput("password", "Password (blank)", "", "password")}
        ${fInput("start", "From", new Date(Date.now() - 365 * 864e5).toISOString().slice(0, 10), "date")}${fInput("end", "To", new Date().toISOString().slice(0, 10), "date")}${fCheck("overwrite", "Overwrite daily totals for imported days", false)}</div>
        <div class="row" style="margin-top:10px"><button class="primary" data-imp>Import</button><span class="small" data-job></span></div></div>
      <div class="card tight"><b>Upload a CSV</b>
        <p class="muted small">Or export on the Solar Assistant Pi (over SSH) without opening the port — one year at 1-minute resolution:</p>
        <pre class="mono small" style="white-space:pre-wrap;background:var(--bg);padding:8px;border-radius:8px">influx -database solar_assistant -format csv -precision s -execute 'SELECT mean(*) FROM "PV power","Battery power","Grid power","Load power","Battery state of charge" WHERE time &gt; now() - 365d GROUP BY time(1m) fill(none)' &gt; sa-history.csv</pre>
        <p class="muted small">Any CSV with a time column and PV / battery / grid / load / SOC columns also works.</p>
        <div class="row"><input type="file" accept=".csv,text/csv" data-file><label class="small"><input type="checkbox" data-ow> Overwrite daily totals</label><button data-up>Upload</button></div><div class="small" data-upres></div></div>
    </div>`;
  el.appendChild(box);
  const info = async () => {
    const s = await api("/api/import/status");
    const r = s.range;
    $("[data-range-info]", box).textContent = r.samples ? `Stored now: ${r.samples.toLocaleString()} samples (${fmtTime(r.samples_from)} → ${fmtTime(r.samples_to)}), ${r.days} days of totals.` : "";
    const j = s.job;
    if (j && Object.keys(j).length) $("[data-job]", box).innerHTML = j.running ? `Importing… ${Math.round(j.progress * 100)}% (${esc(j.day)})` : j.error ? `<span style="color:var(--danger)">${esc(j.error)}</span>` : `Done: ${j.samples.toLocaleString()} samples, ${j.days} days.`;
    return j;
  };
  info();
  $("[data-imp]", box).onclick = async () => {
    const v = formVals($("[data-inf]", box));
    if (!v.host || !v.db) { toast("Enter the InfluxDB host and database", true); return; }
    await run(() => post("/api/import/influx", v), "Import started");
    const t = setInterval(async () => { const j = await info(); if (!j.running) clearInterval(t); }, 1500);
  };
  $("[data-up]", box).onclick = async () => {
    const f = $("[data-file]", box).files[0];
    if (!f) { toast("Choose a CSV file", true); return; }
    $("[data-upres]", box).textContent = `Uploading ${(f.size / 1e6).toFixed(1)} MB…`;
    try {
      const r = await fetch(`/api/import/csv?overwrite=${$("[data-ow]", box).checked}`, { method: "POST", body: f });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || r.statusText);
      $("[data-upres]", box).textContent = `Imported ${d.samples.toLocaleString()} samples (${fmtTime(d.from)} → ${fmtTime(d.to)}), ${d.days} new days.`;
      info();
    } catch (e) { $("[data-upres]", box).textContent = ""; toast(e.message, true); }
  };
  return ret;
};
