/* EG4 Local Control — users, roles, account menu, Users & single sign-on settings. */
"use strict";

const RANKS = { viewer: 0, operator: 1, admin: 2 };
const myRole = () => (AUTH && AUTH.role) || "admin";
const hasRole = (r) => (RANKS[myRole()] ?? -1) >= RANKS[r];
const ROLE_INFO = {
  viewer: "View everything, change nothing.",
  operator: "Also use controls: charging, inverter settings, generator, Storm Mode and automations.",
  admin: "Everything, including Setup, users, devices, firmware, MQTT/evcc and raw registers.",
};
const roleLabel = (r) => ({ viewer: "Viewer", operator: "Operator", admin: "Admin", none: "Refuse sign-in" }[r] || r);

function roleCard(what, need) {
  return `<div class="card lockcard"><div class="lock-ico">🔒</div><h2>${esc(what)}</h2>
    <p class="muted">Your account is a <b>${esc(roleLabel(myRole()))}</b>. This needs the <b>${esc(roleLabel(need))}</b> role — ask an admin if you need it.</p></div>`;
}

// ------------------------------------------------------------------ page gating by role
const ROLE_PAGES = { controls: ["Controls", "operator"], automations: ["Automations", "operator"], storm: ["Storm Mode", "operator"],
  integrations: ["MQTT & evcc", "admin"], firmware: ["Firmware updates", "admin"] };
for (const [name, [label, need]] of Object.entries(ROLE_PAGES)) {
  const orig = PAGES[name];
  PAGES[name] = (el, parts) => (hasRole(need) ? orig(el, parts) : ((el.innerHTML = roleCard(label, need)), null));
}
const _dtControls = DEVICE_TABS.controls;
DEVICE_TABS.controls = (el, id) => (hasRole("operator") ? _dtControls(el, id) : ((el.innerHTML = roleCard("Inverter control", "operator")), null));
for (const t of ["settings", "schedules", "ports"]) {
  const orig = DEVICE_TABS[t];
  DEVICE_TABS[t] = (el, id) => {
    const r = orig(el, id);
    if (!hasRole("operator") && isPro()) el.insertAdjacentHTML("beforebegin", `<div class="banner info small">Read-only: your account is a viewer.</div>`);
    return r;
  };
}

// Setup: admins get everything plus Users & sign-in; others get their account page
const _setup5 = PAGES.setup;
PAGES.setup = (el, parts) => {
  if (!hasRole("admin")) { accountPage(el); return null; }
  el.innerHTML = `<div data-s5></div>`;
  const r = _setup5($("[data-s5]", el), parts);
  const lic = $("[data-lic]", el);
  const box = document.createElement("div");
  box.innerHTML = `<div class="card" data-users style="margin-bottom:14px"></div><div class="card" data-sec style="margin-bottom:14px"></div><div class="card" data-sso style="margin-bottom:14px"></div>`;
  (lic || el.firstChild).after(box);
  usersCard($("[data-users]", box));
  securityCard($("[data-sec]", box));
  ssoCard($("[data-sso]", box));
  const tc = document.createElement("div");
  tc.className = "card";
  tc.style.marginTop = "14px";
  el.appendChild(tc);
  tilesCard(tc);
  el.insertAdjacentHTML("beforeend", aboutCard());
  return r;
};

// body classes so CSS can hide controls the account can't use
function applyRoleClasses() {
  document.body.classList.toggle("viewer", !hasRole("operator"));
  document.body.classList.toggle("notadmin", !hasRole("admin"));
  if (!hasRole("operator")) document.body.classList.add("free");
  for (const a of $$('#nav a[href="#/setup"], #sheet a[href="#/setup"]')) {
    a.lastChild.textContent = hasRole("admin") ? "Setup" : "Account";
  }
  for (const [page, need] of [["integrations", "admin"], ["firmware", "admin"], ["controls", "operator"],
    ["automations", "operator"], ["storm", "operator"]]) {
    $$(`#nav a[href="#/${page}"], #sheet a[href="#/${page}"], #bnav a[href="#/${page}"]`).forEach((a) => (a.hidden = !hasRole(need)));
  }
}
const _refresh5 = refreshState;
refreshState = async function () {
  await _refresh5();
  applyRoleClasses();
};

// ------------------------------------------------------------------ account menu
function onAuth(a) {
  applyRoleClasses();
  const conn = $("#conn");
  if (!conn || $("#me")) return;
  if (a.bypass) {
    conn.insertAdjacentHTML("beforebegin", `<span class="pill bad" title="AUTH_DISABLED is set">sign-in bypassed</span>`);
  }
  if (!a.user && a.method !== "token") return;
  const u = a.user || { username: "API token" };
  const initial = (u.name || u.username || "?").trim().charAt(0).toUpperCase();
  conn.insertAdjacentHTML("afterend", `<button id="me" class="me-btn" title="${esc(u.name || u.username)} (${esc(roleLabel(a.role))})" aria-label="Account">${esc(initial)}</button>`);
  $("#me").onclick = () => accountMenu();
}

function accountMenu() {
  const u = AUTH.user;
  modal("Account", `<p style="margin:0 0 4px"><b>${esc(u.name || u.username)}</b> <span class="muted">(${esc(u.username)})</span></p>
    <p class="small muted" style="margin:0 0 14px">${esc(roleLabel(AUTH.role))} · signed in with ${AUTH.method === "sso" ? esc(AUTH.sso?.name || "SSO") : "a password"}</p>
    <div class="grid" style="gap:8px">
      ${AUTH.local_login ? `<button data-pw>${u.has_password ? "Change password" : "Set a password"}</button>` : ""}
      <button data-mfa>Two-factor sign-in${u.mfa && (u.mfa.totp || u.mfa.passkeys) ? " ✓" : ""}</button>
      <button data-all>Sign out on all devices</button>
      <button class="primary" data-out>Sign out</button>
    </div>`, (m, close) => {
    $("[data-pw]", m)?.addEventListener("click", () => { close(); changePassword(); });
    $("[data-mfa]", m).onclick = () => { close(); mfaManager(); };
    $("[data-out]", m).onclick = () => signOut("/api/logout");
    $("[data-all]", m).onclick = () => signOut("/api/me/logout-all");
  });
}

async function signOut(path) {
  try {
    const r = await post(path);
    location.href = r.redirect || "/login?logged_out=1";
  } catch (e) { toast(e.message, true); }
}

function changePassword() {
  const u = AUTH.user;
  modal(u.has_password ? "Change password" : "Set a password", `<div class="form">
      ${u.has_password ? `<label class="field">Current password<input type="password" autocomplete="current-password" data-cur></label>` : ""}
      <label class="field">New password (8+ characters)<input type="password" autocomplete="new-password" data-new></label>
      <label class="field">New password again<input type="password" autocomplete="new-password" data-new2></label></div>
    <p class="small muted">Other devices signed in to your account are signed out.</p>
    <div class="row" style="justify-content:flex-end"><button data-x>Cancel</button><button class="primary" data-ok>Save</button></div>`, (m, close) => {
    $("[data-x]", m).onclick = close;
    $("[data-ok]", m).onclick = async () => {
      if ($("[data-new]", m).value !== $("[data-new2]", m).value) { toast("The new passwords don't match", true); return; }
      try {
        await run(() => post("/api/me/password", { current: $("[data-cur]", m)?.value || "", new: $("[data-new]", m).value }), "Password saved");
        AUTH.user.has_password = true;
        close();
      } catch { /* toasted */ }
    };
  });
}

function accountPage(el) {
  const u = AUTH.user || { username: "—" };
  el.innerHTML = `<h1>Account</h1><div class="card" style="max-width:560px">
    <p style="margin-top:0"><b>${esc(u.name || u.username)}</b> <span class="muted">(${esc(u.username)})</span>${u.email ? `<br><span class="small muted">${esc(u.email)}</span>` : ""}</p>
    <p class="small">Role: <b>${esc(roleLabel(AUTH.role))}</b> — ${esc(ROLE_INFO[AUTH.role] || "")}</p>
    <div class="row">${AUTH.user && AUTH.local_login ? `<button data-pw>${u.has_password ? "Change password" : "Set a password"}</button>` : ""}
      ${AUTH.user ? `<button data-mfa>Two-factor sign-in</button>` : ""}
      <button data-all>Sign out on all devices</button><button class="primary" data-out>Sign out</button></div>
    <p class="small muted" style="margin-bottom:0">Setup, users, devices and firmware are for admins.</p></div>`;
  el.insertAdjacentHTML("beforeend", aboutCard());
  $("[data-pw]", el)?.addEventListener("click", changePassword);
  $("[data-mfa]", el)?.addEventListener("click", mfaManager);
  $("[data-out]", el).onclick = () => signOut("/api/logout");
  $("[data-all]", el).onclick = () => signOut("/api/me/logout-all");
}

// ------------------------------------------------------------------ Setup → Users
function usersCard(box) {
  const draw = async () => {
    if (AUTH.first_run) {
      box.innerHTML = `<h2>Users &amp; sign-in</h2>
        <div class="banner warn small">No accounts yet, so anyone who can reach this page has full control. Create an admin account to require sign-in.</div>
        <div class="form" style="max-width:420px">
          <label class="field">Admin username<input data-un value="admin" autocapitalize="none" autocomplete="username"></label>
          <label class="field">Password (8+ characters)<input type="password" data-p1 autocomplete="new-password"></label>
          <label class="field">Password again<input type="password" data-p2 autocomplete="new-password"></label></div>
        <div class="row" style="margin-top:10px"><button class="primary" data-first>Create admin &amp; require sign-in</button></div>`;
      $("[data-first]", box).onclick = async () => {
        if ($("[data-p1]", box).value !== $("[data-p2]", box).value) { toast("The passwords don't match", true); return; }
        try {
          await run(() => post("/api/users", { username: $("[data-un]", box).value.trim(), password: $("[data-p1]", box).value }), "Admin created — sign-in is now required");
          setTimeout(() => location.reload(), 700);
        } catch { /* toasted */ }
      };
      return;
    }
    let d;
    try { d = await api("/api/users"); } catch (e) { box.innerHTML = `<h2>Users</h2><div class="muted">${esc(e.message)}</div>`; return; }
    const me = AUTH.user?.id;
    box.innerHTML = `<div class="row between"><h2 style="margin:0">Users</h2><button class="primary" data-add>Add user</button></div>
      <p class="small muted">${Object.entries(ROLE_INFO).map(([r, t]) => `<b>${roleLabel(r)}:</b> ${esc(t)}`).join("<br>")}</p>
      <div style="overflow-x:auto"><table><thead><tr><th>User</th><th>Role</th><th>Sign-in</th><th>Two-factor</th><th>Last sign-in</th><th></th></tr></thead><tbody>
      ${d.users.map((u) => `<tr${u.disabled ? ' style="opacity:.5"' : ""}>
        <td><b>${esc(u.username)}</b>${u.id === me ? ' <span class="pill">you</span>' : ""}${u.disabled ? ' <span class="pill bad">disabled</span>' : ""}<div class="small muted">${[u.name !== u.username ? u.name : "", u.email].filter(Boolean).map(esc).join(" · ")}</div></td>
        <td>${esc(roleLabel(u.role))}</td>
        <td class="small">${[u.has_password ? "password" : "", u.sso ? esc(AUTH.sso?.name || "SSO") : ""].filter(Boolean).join(" + ") || '<span class="muted">none</span>'}</td>
        <td class="small">${mfaLabel(u)}</td>
        <td class="small muted">${u.last_login ? new Date(u.last_login * 1000).toLocaleString() : "never"}</td>
        <td style="text-align:right;white-space:nowrap"><button data-edit="${u.id}">Edit</button></td></tr>`).join("")}
      </tbody></table></div>`;
    $("[data-add]", box).onclick = () => editUser(null);
    $$("[data-edit]", box).forEach((b) => (b.onclick = () => editUser(d.users.find((u) => u.id === b.dataset.edit))));
  };
  const editUser = (u) => {
    const isNew = !u, self = u && u.id === AUTH.user?.id;
    u = u || { username: "", name: "", email: "", role: "viewer", disabled: false, has_password: false, sso: false };
    modal(isNew ? "Add user" : `Edit ${u.username}`, `<div class="form">
        <label class="field">Username<input data-un value="${esc(u.username)}" autocapitalize="none"></label>
        <label class="field">Display name<input data-nm value="${esc(u.name || "")}"></label>
        <label class="field">E-mail<input type="email" data-em value="${esc(u.email || "")}"></label>
        <label class="field">Role<select data-rl ${self ? "disabled" : ""}>${["viewer", "operator", "admin"].map((r) => `<option value="${r}" ${r === u.role ? "selected" : ""}>${roleLabel(r)}</option>`).join("")}</select></label>
        <label class="field">${isNew ? "Password (leave blank for single sign-on only)" : u.has_password ? "New password (blank = keep)" : "Set a password (blank = none)"}<input type="password" autocomplete="new-password" data-pw></label>
        <label class="row small"><input type="checkbox" data-mreq ${u.mfa?.required ? "checked" : ""}> Require two-factor sign-in for this user</label>
        ${isNew ? "" : `<label class="row small"><input type="checkbox" data-dis ${u.disabled ? "checked" : ""} ${self ? "disabled" : ""}> Disabled (can't sign in)</label>`}
      </div>
      ${isNew ? "" : `<div class="row small" style="margin-top:8px">
        ${u.sso ? `<button data-unlink>Unlink ${esc(AUTH.sso?.name || "SSO")}</button>` : ""}
        ${u.has_password && u.sso ? `<button data-clearpw>Remove password</button>` : ""}
        ${u.mfa && (u.mfa.totp || u.mfa.passkeys) ? `<button data-mreset>Reset two-factor</button>` : ""}
        <button data-kick>Sign out everywhere</button>
        ${self ? "" : `<button class="danger" data-del>Delete</button>`}</div>`}
      <div class="row" style="justify-content:flex-end;margin-top:14px"><button data-x>Cancel</button><button class="primary" data-ok>${isNew ? "Add" : "Save"}</button></div>`, (m, close) => {
      $("[data-x]", m).onclick = close;
      const after = () => { close(); draw(); };
      $("[data-ok]", m).onclick = async () => {
        const body = { username: $("[data-un]", m).value.trim(), name: $("[data-nm]", m).value.trim(), email: $("[data-em]", m).value.trim() };
        if (!self) body.role = $("[data-rl]", m).value;
        if ($("[data-pw]", m).value) body.password = $("[data-pw]", m).value;
        if (!isNew && !self) body.disabled = $("[data-dis]", m).checked;
        body.mfa_required = $("[data-mreq]", m).checked;
        try {
          await run(() => (isNew ? post("/api/users", body) : api(`/api/users/${u.id}`, { method: "PUT", body })), isNew ? "User added" : "Saved");
          after();
        } catch { /* toasted */ }
      };
      $("[data-unlink]", m)?.addEventListener("click", async () => { await run(() => api(`/api/users/${u.id}`, { method: "PUT", body: { unlink_sso: true } }), "Unlinked"); after(); });
      $("[data-clearpw]", m)?.addEventListener("click", async () => { await run(() => api(`/api/users/${u.id}`, { method: "PUT", body: { clear_password: true } }), "Password removed"); after(); });
      $("[data-mreset]", m)?.addEventListener("click", async () => {
        if (!(await confirmBox(`Reset two-factor for ${u.username}?`, "Removes their authenticator app, passkeys and recovery codes, and signs them out. Use this when someone lost their phone. If two-factor is required, they set it up again at their next sign-in.", "Reset", true))) return;
        await run(() => post(`/api/users/${u.id}/mfa/reset`), "Two-factor reset");
        after();
      });
      $("[data-kick]", m)?.addEventListener("click", async () => {
        await run(() => post(`/api/users/${u.id}/logout`), "Signed out everywhere");
        if (self) location.href = "/login?logged_out=1"; else after();
      });
      $("[data-del]", m)?.addEventListener("click", async () => {
        if (!(await confirmBox(`Delete ${u.username}?`, "They're signed out right away. This can't be undone.", "Delete", true))) return;
        try { await run(() => api(`/api/users/${u.id}`, { method: "DELETE" }), "User deleted"); after(); } catch { /* toasted */ }
      });
    });
  };
  draw();
}

// ------------------------------------------------------------------ Setup → Single sign-on
function ssoCard(box) {
  if (AUTH.first_run) { box.remove(); return; }
  const draw = (d) => {
    const a = d.settings, o = a.oidc;
    const groups = (l) => esc((l || []).join(", "));
    box.innerHTML = `<div class="row between"><h2 style="margin:0">Single sign-on (OpenID Connect)</h2>${toggle(o.enabled, "data-on")}</div>
      <p class="small muted">Sign in with Authentik, Keycloak, Authelia, Pocket ID, Zitadel, Entra ID, Google or any other OpenID Connect provider.
      In the provider, create an OAuth2/OpenID application (confidential client) with this redirect URI:</p>
      <div class="row"><code class="mono small" style="word-break:break-all" data-ru>${esc(d.redirect_uri)}</code><button data-copy>Copy</button></div>
      <div class="grid g2" style="margin-top:12px">
        <div class="stack">
          <label class="field">Button label (Sign in with …)<input data-k="name" value="${esc(o.name)}"></label>
          <label class="field">Issuer URL<input data-k="issuer" placeholder="https://auth.example.com/application/o/eg4-local/" value="${esc(o.issuer)}"></label>
          <label class="field">Client ID<input data-k="client_id" value="${esc(o.client_id)}"></label>
          <label class="field">Client secret<input type="password" data-k="client_secret" value="${esc(o.client_secret)}" autocomplete="off"></label>
          <label class="field">Scopes<input data-k="scopes" value="${esc(o.scopes)}"></label>
          <label class="field">Public URL of this app (only if the redirect URI above is wrong)<input data-k="base_url" placeholder="https://eg4.example.com" value="${esc(o.base_url)}"></label>
        </div>
        <div class="stack">
          <label class="field">Role for people not in a group below<select data-k="default_role">${["viewer", "operator", "admin", "none"].map((r) => `<option value="${r}" ${r === o.default_role ? "selected" : ""}>${roleLabel(r)}</option>`).join("")}</select></label>
          <label class="field">Admin groups (comma-separated)<input data-g="admin_groups" placeholder="eg4-admins" value="${groups(o.admin_groups)}"></label>
          <label class="field">Operator groups<input data-g="operator_groups" placeholder="eg4-operators" value="${groups(o.operator_groups)}"></label>
          <label class="field">Viewer groups<input data-g="viewer_groups" placeholder="eg4-viewers" value="${groups(o.viewer_groups)}"></label>
          <label class="field">Groups claim<input data-k="groups_claim" value="${esc(o.groups_claim)}"></label>
        </div>
      </div>
      <div class="checks" style="margin-top:12px">
        <label><input type="checkbox" data-b="auto_create" ${o.auto_create ? "checked" : ""}> Create users on first sign-in</label>
        <label><input type="checkbox" data-b="sync_role" ${o.sync_role ? "checked" : ""}> Update roles from groups at every sign-in</label>
        <label><input type="checkbox" data-b="link_by_email" ${o.link_by_email ? "checked" : ""}> Link to an existing user with the same verified e-mail</label>
        <label><input type="checkbox" data-b="auto_redirect" ${o.auto_redirect ? "checked" : ""}> Skip the login page and go straight to ${esc(o.name || "SSO")}</label>
        <label><input type="checkbox" data-b="single_logout" ${o.single_logout ? "checked" : ""}> Signing out here also signs out of ${esc(o.name || "the provider")}</label>
      </div>
      <p class="small muted">With "go straight to ${esc(o.name || "SSO")}" on, open <code>/login?local=1</code> to reach the password form. Locked out? Set <code>AUTH_DISABLED=1</code> on the container, or run <code>docker exec -it eg4-local python -m app.auth reset-password admin</code>.</p>
      <div class="row" style="margin-top:10px"><button data-test>Test connection</button><button class="primary" data-save>Save sign-in settings</button><span class="small muted" data-res></span></div>`;
    $("[data-copy]", box).onclick = () => navigator.clipboard?.writeText(d.redirect_uri).then(() => toast("Redirect URI copied"));
    $("[data-test]", box).onclick = async () => {
      const res = $("[data-res]", box);
      res.textContent = "Checking…";
      try {
        const r = await post("/api/auth/oidc/test", { issuer: $('[data-k="issuer"]', box).value.trim() });
        res.innerHTML = `<span class="c-bat">✓ Found ${esc(r.issuer)}</span>${r.warnings.length ? `<br><span style="color:var(--warn)">${r.warnings.map(esc).join("<br>")}</span>` : ""}`;
      } catch (e) { res.innerHTML = `<span style="color:var(--danger)">${esc(e.message)}</span>`; }
    };
    $("[data-save]", box).onclick = async () => {
      const oidc = { enabled: $("[data-on]", box).checked };
      $$("[data-k]", box).forEach((i) => (oidc[i.dataset.k] = i.value.trim()));
      $$("[data-b]", box).forEach((i) => (oidc[i.dataset.b] = i.checked));
      $$("[data-g]", box).forEach((i) => (oidc[i.dataset.g] = i.value));
      const body = { oidc };
      try {
        const r = await run(() => api("/api/auth/settings", { method: "PUT", body }), "Sign-in settings saved");
        draw(r);
        AUTH = await fetch("/api/auth", { cache: "no-store" }).then((x) => x.json());
      } catch { /* toasted */ }
    };
  };
  api("/api/auth/settings").then(draw).catch((e) => (box.innerHTML = `<div class="muted">${esc(e.message)}</div>`));
}

// ------------------------------------------------------------------ two-factor
function mfaLabel(u) {
  const m = u.mfa || {};
  const parts = [m.totp ? "app" : "", m.passkeys ? `${m.passkeys} passkey${m.passkeys > 1 ? "s" : ""}` : ""].filter(Boolean);
  return parts.length ? `<span class="c-bat">✓</span> ${parts.join(" + ")}` : m.required ? `<span style="color:var(--warn)">required, not set up</span>` : `<span class="muted">off</span>`;
}

function mfaManager() {
  modal("Two-factor sign-in", `<div data-mf><p class="muted small">Loading…</p></div>`, (m, close) => {
    const box = $("[data-mf]", m);
    const draw = async () => {
      let d;
      try { d = await api("/api/me/mfa"); } catch (e) { box.innerHTML = `<p>${esc(e.message)}</p>`; return; }
      AUTH.user.mfa = { totp: d.totp, passkeys: d.passkeys, recovery_left: d.recovery_left, required: d.required };
      const pkOk = MFA.supported() && !d.passkey_problem;
      box.innerHTML = `
        ${d.required ? `<div class="banner info small">Two-factor sign-in is required for your account.</div>` : `<p class="small muted" style="margin-top:0">Ask for a second step when you sign in with your password. ${AUTH.method === "sso" ? "Single sign-on uses your provider's own two-factor settings." : ""}</p>`}
        <div class="card tight" style="margin-bottom:10px"><div class="row between"><div><b>📱 Authenticator app</b><div class="small muted">${d.totp ? "On" : "Google Authenticator, Microsoft Authenticator, Authy, 1Password…"}</div></div>
          ${d.totp ? `<button class="danger" data-trm>Remove</button>` : `<button class="primary" data-tadd>Set up</button>`}</div><div data-tbox></div></div>
        <div class="card tight" style="margin-bottom:10px"><div class="row between"><div><b>🔑 Passkeys</b><div class="small muted">${pkOk ? "Face ID, Touch ID, Windows Hello, your phone or a security key. Also lets you sign in without a password." : esc(d.passkey_problem || "This browser can't use passkeys.")}</div></div>
          <button data-padd ${pkOk ? "" : "disabled"}>Add passkey</button></div>
          ${d.passkey_list.length ? `<table style="margin-top:8px">${d.passkey_list.map((p) => `<tr><td><b>${esc(p.name)}</b><div class="small muted">Added ${new Date(p.created * 1000).toLocaleDateString()} · ${p.last_used ? "last used " + new Date(p.last_used * 1000).toLocaleDateString() : "not used yet"}</div></td>
            <td style="text-align:right;white-space:nowrap"><button data-pren="${esc(p.id)}">Rename</button> <button class="danger" data-prm="${esc(p.id)}">Remove</button></td></tr>`).join("")}</table>` : ""}</div>
        ${d.totp || d.passkeys ? `<div class="card tight"><div class="row between"><div><b>Recovery codes</b><div class="small muted">${d.recovery_left} of 10 left. Each one signs you in once if you lose your phone or passkeys.</div></div>
          <button data-rnew>New codes</button></div><div data-rbox></div></div>` : ""}
        <div class="row" style="justify-content:flex-end;margin-top:12px"><button data-x>Close</button></div>`;
      $("[data-x]", box).onclick = close;
      const showCodes = async (codes, target) => { if (codes) { await MFA.recoveryView(target, codes); } draw(); };
      $("[data-tadd]", box)?.addEventListener("click", async (ev) => {
        ev.target.hidden = true;
        const tb = $("[data-tbox]", box);
        tb.style.marginTop = "12px";
        try { const r = await MFA.totpSetup(tb); toast("Authenticator app turned on"); await showCodes(r.recovery_codes, tb); } catch (e) { if (e.message !== "cancelled") toast(e.message, true); draw(); }
      });
      $("[data-trm]", box)?.addEventListener("click", async () => {
        if (!(await confirmBox("Remove authenticator app?", "You won't be asked for codes from it any more.", "Remove", true))) return mfaManager();
        try { await run(() => api("/api/me/mfa/totp", { method: "DELETE" }), "Authenticator app removed"); } catch { /* toasted */ }
        mfaManager();
      });
      $("[data-padd]", box)?.addEventListener("click", async () => {
        try {
          const r = await MFA.addPasskey(MFA.passkeyName());
          toast("Passkey added");
          if (r.recovery_codes) { const rb = document.createElement("div"); box.innerHTML = ""; box.appendChild(rb); await MFA.recoveryView(rb, r.recovery_codes); }
          draw();
        } catch (e) { toast(e.message, true); }
      });
      $$("[data-pren]", box).forEach((b) => (b.onclick = async () => {
        const p = d.passkey_list.find((x) => x.id === b.dataset.pren);
        const name = prompt("Passkey name", p.name);
        if (name == null) return;
        await run(() => api(`/api/me/mfa/passkey/${encodeURIComponent(p.id)}`, { method: "PUT", body: { name } }), "Renamed");
        draw();
      }));
      $$("[data-prm]", box).forEach((b) => (b.onclick = async () => {
        try { await run(() => api(`/api/me/mfa/passkey/${encodeURIComponent(b.dataset.prm)}`, { method: "DELETE" }), "Passkey removed"); } catch { /* toasted */ }
        draw();
      }));
      $("[data-rnew]", box)?.addEventListener("click", async () => {
        try { const r = await post("/api/me/mfa/recovery"); await showCodes(r.recovery_codes, $("[data-rbox]", box)); } catch (e) { toast(e.message, true); }
      });
    };
    draw();
  });
}

// ------------------------------------------------------------------ Setup → Sign-in security
function securityCard(box) {
  if (AUTH.first_run) { box.remove(); return; }
  const draw = (d) => {
    const a = d.settings;
    box.innerHTML = `<h2>Sign-in security</h2>
      <div class="grid g2">
        <div class="stack">
          <label class="field">Require two-factor for password sign-in<select data-pol>
            <option value="off" ${a.mfa_policy === "off" ? "selected" : ""}>No (each user can still turn it on)</option>
            <option value="admins" ${a.mfa_policy === "admins" ? "selected" : ""}>Admins only</option>
            <option value="all" ${a.mfa_policy === "all" ? "selected" : ""}>Everyone</option></select></label>
          <label class="row small"><input type="checkbox" data-msso ${a.mfa_sso ? "checked" : ""}> Also ask single sign-on users for two-factor here</label>
          <p class="small muted" style="margin:0">Leave that off if your provider (for example Authentik) already asks for two-factor. You can also require it per user under Users → Edit.</p>
        </div>
        <div class="stack">
          <label class="row small"><input type="checkbox" data-local ${a.local_login ? "checked" : ""}> Allow username + password (and passkey) sign-in</label>
          <label class="field">Stay signed in for (days)<input type="number" min="1" max="365" data-days value="${a.session_days}"></label>
          <label class="field">API token role (evcc, scripts)<select data-tok>${["viewer", "operator", "admin"].map((r) => `<option value="${r}" ${r === a.api_token_role ? "selected" : ""}>${roleLabel(r)}</option>`).join("")}</select></label>
          <p class="small muted" style="margin:0">evcc needs Operator to switch the battery mode. API tokens skip two-factor.</p>
        </div>
      </div>
      <p class="small muted">Users who must use two-factor and haven't set it up are walked through it at their next sign-in. Lost phone? Use Users → Edit → Reset two-factor, or <code>docker exec -it eg4-local python -m app.auth reset-mfa &lt;user&gt;</code>.</p>
      <div class="row"><button class="primary" data-save>Save</button></div>`;
    $("[data-save]", box).onclick = async () => {
      const body = { mfa_policy: $("[data-pol]", box).value, mfa_sso: $("[data-msso]", box).checked, local_login: $("[data-local]", box).checked,
        session_days: Number($("[data-days]", box).value) || 30, api_token_role: $("[data-tok]", box).value };
      try {
        draw(await run(() => api("/api/auth/settings", { method: "PUT", body }), "Sign-in security saved"));
        AUTH = await fetch("/api/auth", { cache: "no-store" }).then((x) => x.json());
      } catch { /* toasted */ }
    };
  };
  api("/api/auth/settings").then(draw).catch((e) => (box.innerHTML = `<div class="muted">${esc(e.message)}</div>`));
}

// ------------------------------------------------------------------ Setup → Overview tiles
function tilesCard(box) {
  const sc = S?.scales || {};
  box.innerHTML = `<h2>Overview tiles</h2>
    <p class="small muted" style="margin-top:0">The tiles at the top of the Overview show plain numbers or arc gauges. This is the default for everyone; each device can choose its own under Overview → Customize. Gauges are scaled to your equipment:</p>
    <div class="grid g2">
      <div class="stack">
        <label class="field">Default style<select data-st><option value="text" ${sc.style !== "gauge" ? "selected" : ""}>Text</option><option value="gauge" ${sc.style === "gauge" ? "selected" : ""}>Text with arc gauges</option></select></label>
        <div class="row" style="gap:10px;align-items:flex-end">
          <label class="field" style="flex:1">Grid service size (A)<input type="number" min="30" max="2000" step="10" data-amps value="${sc.grid_amps || 200}"></label>
          <label class="field" style="flex:1">Voltage<select data-volts>${[240, 208, 120, 230, 400, 480].map((v) => `<option ${v === (sc.grid_volts || 240) ? "selected" : ""}>${v}</option>`).join("")}</select></label>
        </div>
        <p class="small muted" style="margin:0" data-gkw></p>
        <div class="row" style="gap:10px;align-items:flex-end">
          <label class="field" style="flex:1">Battery size (kWh)<input type="number" min="0" step="0.1" data-kwh value="${sc.battery_kwh_source === "setting" ? sc.battery_kwh : ""}" placeholder="${sc.battery_kwh_bms ? `${sc.battery_kwh_bms} (from BMS)` : "not known"}"></label>

        </div>
        <p class="small muted" style="margin:0">Used for the %/hour rate and time left on the Battery SOC tile. Leave it empty to use the BMS value (amp-hours × 51.2 V). If your inverters share one battery bank, check it isn't counted twice.</p>
        <label class="field">Generator size (kW, optional)<input type="number" min="0" step="0.5" data-gen value="${S?.scales?.generator ? S.scales.generator / 1000 : ""}" placeholder="not set"></label>
      </div>
      <div class="stack small">
        <div><b>Solar:</b> ${sc.pv_source === "forecast" ? `${scaleKW(sc.pv)} from the array sizes in the solar forecast.` : `about ${scaleKW(sc.pv || 0)} (estimated). Enter your array sizes under Charts → Solar forecast settings for an exact scale.`}</div>
        <div><b>Battery:</b> ${scaleKW(sc.battery || 0)}, from the inverters' BMS current limits.</div>
        <div><b>Battery size:</b> ${sc.battery_kwh ? `${N(sc.battery_kwh, 1)} kWh (${sc.battery_kwh_source === "setting" ? "entered here" : "from the BMS"})` : "unknown"}.</div>
        <div><b>Charge and discharge limits</b> (read from your inverters, used for "full in" and "time left"):
          ${sc.soc_limits && sc.soc_limits.ongrid_cutoff != null ? `stops discharging at <b>${sc.soc_limits.ongrid_cutoff}%</b> on grid${sc.soc_limits.offgrid_cutoff != null ? ` and <b>${sc.soc_limits.offgrid_cutoff}%</b> off grid` : ""}, charges to <b>${sc.battery_full}%</b>.` : `not read yet (inverters offline); using ${sc.battery_reserve}% until they are.`}
          Change them under Controls or a device's Settings.</div>
        <div><b>Grid and home load:</b> your grid service size.</div>
      </div>
    </div>
    <div class="row" style="margin-top:10px"><button class="primary" data-save>Save</button></div>`;
  const kwLine = () => { $("[data-gkw]", box).textContent = `= ${N(($("[data-amps]", box).value * $("[data-volts]", box).value) / 1000, 1)} kW (200 A at 240 V = 48 kW)`; };
  $("[data-amps]", box).oninput = kwLine;
  $("[data-volts]", box).onchange = kwLine;
  kwLine();
  $("[data-save]", box).onclick = async () => {
    try {
      S.scales = await run(() => api("/api/tiles", { method: "PUT", body: { style: $("[data-st]", box).value,
        grid_amps: Number($("[data-amps]", box).value) || 200, grid_volts: Number($("[data-volts]", box).value) || 240,
        generator_kw: Number($("[data-gen]", box).value) || 0, battery_kwh: Number($("[data-kwh]", box).value) || 0 } }), "Saved");
    } catch { /* toasted */ }
  };
}

// ------------------------------------------------------------------ About (version)
function aboutCard() {
  const v = (AUTH && AUTH.version) || "?";
  return `<div class="card about" style="margin-top:14px;max-width:none"><div class="row between" style="flex-wrap:wrap;gap:10px">
    <div><h2 style="margin:0">About</h2><div class="small muted" style="margin-top:4px">EG4 Local Control <b class="mono" data-version>v${esc(v)}</b></div></div>
    <div class="row small" style="gap:14px;flex-wrap:wrap">
      <a href="https://github.com/HomelabEngineer/EG4-Local-Control/blob/main/CHANGELOG.md" target="_blank" rel="noopener">What's new</a>
      <a href="https://github.com/HomelabEngineer/EG4-Local-Control" target="_blank" rel="noopener">Project on GitHub</a>
      <a href="https://github.com/HomelabEngineer/EG4-Local-Control/issues" target="_blank" rel="noopener">Report a problem</a>
      <a href="https://github.com/sponsors/HomelabEngineer" target="_blank" rel="noopener">Sponsor</a></div></div></div>`;
}
