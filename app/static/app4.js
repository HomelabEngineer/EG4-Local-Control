/* EG4 Local Control — supporter license: lock screens, read-only mode, license card. */
"use strict";

const isPro = () => !!(S && S.license && S.license.pro);
const LOCKED_PAGES = { controls: "Controls", automations: "Automations & alerts", storm: "Storm Mode", integrations: "MQTT & evcc", firmware: "Firmware updates" };

function lockCard(what) {
  const l = (S && S.license) || {};
  return `<div class="card lockcard">
    <div class="lock-ico">🔒</div>
    <h2>${esc(what)} is a supporter feature</h2>
    <p class="muted">Monitoring is free: the overview, power diagram, charts, solar forecast, device and battery data. A <b>supporter license</b> unlocks everything that controls your system:</p>
    <ul class="small" style="text-align:left;display:inline-block;margin:0 0 12px">
      <li>Grid charging (Quick Charge and Boost) and every inverter setting, schedule and register</li>
      <li>GridBOSS smart ports and generator start/stop</li>
      <li>Automations and alerts (webhook, e-mail, Gotify) and Storm Mode</li>
      <li>MQTT, evcc (including the excess-solar probe) and firmware updates</li>
    </ul>
    ${l.error && l.error !== "no license key" ? `<div class="banner bad small">${esc(l.error)}</div>` : ""}
    ${l.github?.configured ? `<p class="small">Sponsor <b>$${l.github.min_monthly}/month</b> (unlocked while you sponsor) or <b>$${l.github.lifetime} one-time</b> (unlocked for good), then sign in with GitHub under Setup.</p>` : ""}
    <div class="row" style="justify-content:center">
      ${l.sponsor_url ? `<a class="btn primary" href="${esc(l.sponsor_url)}" target="_blank" rel="noopener">♥ Sponsor on GitHub</a>` : ""}
      ${l.claim_url ? `<a class="btn" href="${esc(l.claim_url)}" target="_blank" rel="noopener">Get my key</a>` : ""}
      <a class="btn" href="#/setup">${l.github?.configured ? "Sign in with GitHub / enter key" : "Enter a license key"}</a>
    </div></div>`;
}

for (const [name, label] of Object.entries(LOCKED_PAGES)) {
  const orig = PAGES[name];
  PAGES[name] = (el, parts) => {
    if (!isPro()) { el.innerHTML = lockCard(label); return null; }
    return orig(el, parts);
  };
}

// device tabs: controls locked, settings/schedules/registers/ports read-only
const _devTab = { controls: DEVICE_TABS.controls, settings: DEVICE_TABS.settings, schedules: DEVICE_TABS.schedules, registers: DEVICE_TABS.registers, ports: DEVICE_TABS.ports };
DEVICE_TABS.controls = (el, id) => (isPro() ? _devTab.controls(el, id) : ((el.innerHTML = lockCard("Inverter control")), null));
for (const t of ["settings", "schedules", "registers", "ports"]) {
  DEVICE_TABS[t] = (el, id) => {
    const r = _devTab[t](el, id);
    if (!isPro()) el.insertAdjacentHTML("beforebegin", `<div class="banner info small">Read-only. Changing settings needs a supporter license — <a href="#/setup">add a key</a>${S?.license?.sponsor_url ? ` or <a href="${esc(S.license.sponsor_url)}" target="_blank" rel="noopener">sponsor</a>` : ""}.</div>`);
    return r;
  };
}

// keep <body class="free"> in sync so every write control is disabled/hidden by CSS
const _refresh = refreshState;
refreshState = async function () {
  const was = isPro();
  await _refresh();
  document.body.classList.toggle("free", !isPro());
  if (S && was !== isPro() && current) route();
};

// Setup → License card (first on the page)
const _setup = PAGES.setup;
PAGES.setup = (el, parts) => {
  el.innerHTML = `<div data-lic></div><div data-setup></div>`;
  const r = _setup($("[data-setup]", el), parts);
  const box = $("[data-lic]", el);
  box.className = "card";
  box.style.marginBottom = "14px";
  const ghHtml = (lic) => {
    const g = lic.github || {};
    if (!g.configured) return `<div class="card tight" style="margin-top:10px"><b>Sign in with GitHub</b> isn't set up in this build yet.
      <div class="muted small">Add the GitHub OAuth App's Client ID (with Device Flow enabled) as <code>GITHUB_CLIENT_ID</code> in docker-compose, or in <code>DEFAULT_CLIENT_ID</code> in app/github_sponsor.py, then restart the container.</div></div>`;
    if (g.signed_in && g.needs_signin) {
      const until = g.kind === "lifetime" ? "" : g.valid && g.last_ok ? new Date((g.last_ok + g.grace_days * 86400) * 1000).toLocaleDateString() : "";
      return `<div class="card tight" style="margin-top:10px"><div class="row between"><div><b>GitHub:</b> @${esc(g.login || "?")} — <span style="color:var(--warn)">sign in again</span>
        <div class="muted small">GitHub no longer accepts the saved sign-in, so your sponsorship can't be re-checked.
        ${g.kind === "lifetime" ? "Your lifetime unlock stays active." : until ? `Features stay unlocked until ${esc(until)}.` : ""}</div></div>
        <div class="row"><button class="primary" data-ghin>Sign in again</button><button class="danger" data-ghout>Sign out</button></div></div></div>`;
    }
    if (g.signed_in) {
      return `<div class="card tight" style="margin-top:10px"><div class="row between"><div><b>GitHub:</b> @${esc(g.login || "?")} — ${g.valid ? `<span class="c-bat">${esc(g.detail || "supporter")}</span>` : `<span style="color:var(--danger)">${esc(g.detail || "not a qualifying sponsor")}</span>`}
        <div class="muted small">${g.kind === "lifetime" ? "Lifetime unlock." : `Checked ${g.checked ? new Date(g.checked * 1000).toLocaleString() : "never"}; re-checked twice a day.`}</div></div>
        <div class="row"><button data-ghre>Check again</button><button class="danger" data-ghout>Sign out</button></div></div></div>`;
    }
    return `<div class="card tight" style="margin-top:10px"><b>Sponsor on GitHub, then sign in</b>
      <p class="small muted">$${g.min_monthly}/month or more unlocks everything while you sponsor; a one-time $${g.lifetime} sponsorship unlocks it for good. Signing in only reads your public profile and your own sponsorships.</p>
      <div class="row"><button class="primary" data-ghin>Sign in with GitHub</button>${lic.sponsor_url ? `<a class="btn" href="${esc(lic.sponsor_url)}" target="_blank" rel="noopener">♥ Sponsor @${esc(g.sponsorable)}</a>` : ""}</div></div>`;
  };
  const signIn = async () => {
    const d = await run(() => post("/api/license/github/start"));
    let stop = false, interval = (d.interval || 5) * 1000;
    const close = modal("Sign in with GitHub", `<p>Open <a href="${esc(d.verification_uri)}" target="_blank" rel="noopener">${esc(d.verification_uri)}</a> on any device and enter this code:</p>
      <div style="font:700 34px ui-monospace,monospace;letter-spacing:4px;text-align:center;margin:16px 0" data-code>${esc(d.user_code)}</div>
      <div class="row" style="justify-content:center"><button data-copy>Copy code</button><a class="btn primary" href="${esc(d.verification_uri)}" target="_blank" rel="noopener">Open GitHub</a></div>
      <p class="muted small" data-st style="text-align:center;margin-top:14px">Waiting for you to approve…</p>
      <div class="row" style="justify-content:flex-end"><button data-x>Cancel</button></div>`, (m, cl) => {
      $("[data-copy]", m).onclick = () => navigator.clipboard?.writeText(d.user_code).then(() => toast("Code copied"));
      $("[data-x]", m).onclick = () => { stop = true; cl(); };
    });
    const t0 = Date.now();
    while (!stop && Date.now() - t0 < (d.expires_in || 900) * 1000) {
      await new Promise((r) => setTimeout(r, interval));
      if (stop) return;
      try {
        const r = await post("/api/license/github/poll", { device_code: d.device_code });
        if (r.slow_down) interval += 5000;
        if (r.done) {
          close();
          toast(r.pro ? `Signed in as @${r.github.login} — all features unlocked ♥` : `Signed in as @${r.github.login}: ${r.github.detail}`, !r.pro);
          draw(r); refreshState(); return;
        }
      } catch (e) { close(); toast(e.message, true); return; }
    }
    if (!stop) { close(); toast("The code expired — try again", true); }
  };
  const draw = (lic) => {
    box.innerHTML = `<div class="row between"><h2>Supporter license</h2><span class="pill ${lic.pro ? "ok" : ""}">${lic.pro ? "✓ active" : "free (monitoring only)"}</span></div>
      ${lic.pro && lic.valid ? `<p class="small">Licensed to <b>${esc(lic.login || "supporter")}</b>${lic.expires ? ` · valid until ${new Date(lic.expires * 1000).toLocaleDateString()}` : " · no expiry"}. Thank you for supporting the project! ♥</p>
        <button class="danger" data-lrm>Remove key</button>`
      : lic.pro ? `<p class="small">Unlocked through your GitHub sponsorship. Thank you! ♥</p><details class="small"><summary>Use a license key instead</summary><div class="row"><input class="wide mono" style="max-width:560px" placeholder="EG4L1.…" data-lkey><button data-lset>Activate</button></div></details>`
      : `<p class="small muted">Monitoring is free. Sponsoring on GitHub gets you a key that unlocks controls, settings, automations, alerts, Storm Mode, MQTT, evcc and firmware tools.${lic.error && lic.error !== "no license key" ? ` <span style="color:var(--danger)">${esc(lic.error)}</span>` : ""}</p>
        <div class="row"><input class="wide mono" style="max-width:560px" placeholder="EG4L1.…" data-lkey><button class="primary" data-lset>Activate</button>
        ${lic.sponsor_url ? `<a class="btn" href="${esc(lic.sponsor_url)}" target="_blank" rel="noopener">♥ Sponsor</a>` : ""}${lic.claim_url ? `<a class="btn" href="${esc(lic.claim_url)}" target="_blank" rel="noopener">Get my key</a>` : ""}</div>`}`;
    box.insertAdjacentHTML("beforeend", ghHtml(lic));
    $("[data-ghin]", box)?.addEventListener("click", () => signIn().catch(() => {}));
    $("[data-ghre]", box)?.addEventListener("click", async () => { draw(await run(() => post("/api/license/github/recheck"), "Checked with GitHub")); refreshState(); });
    $("[data-ghout]", box)?.addEventListener("click", async () => { draw(await run(() => api("/api/license/github", { method: "DELETE" }), "Signed out of GitHub")); refreshState(); });
    $("[data-lset]", box)?.addEventListener("click", async () => {
      const key = $("[data-lkey]", box).value.trim();
      if (!key) return;
      const res = await run(() => api("/api/license", { method: "PUT", body: { key } }), "License activated — all features unlocked");
      draw(res); refreshState();
    });
    $("[data-lrm]", box)?.addEventListener("click", async () => {
      if (!(await confirmBox("Remove license key?", "Controls, automations, Storm Mode, MQTT and evcc will be locked again. Automations and MQTT stop immediately; Storm Mode restores your normal settings.", "Remove", true))) return;
      await run(() => api("/api/license", { method: "DELETE" }), "License removed");
      api("/api/license").then(draw); refreshState();
    });
  };
  api("/api/license").then(draw);
  return r;
};
