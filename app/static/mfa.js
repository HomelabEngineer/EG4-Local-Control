/* EG4 Local Control — two-factor helpers shared by the login page and the app.
   Exposes one global: MFA. No dependencies. */
"use strict";

const MFA = (() => {
  const h = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const q = (sel, el) => el.querySelector(sel);

  async function req(method, path, body) {
    const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
    let d = null;
    try { d = await r.json(); } catch { /* empty */ }
    if (!r.ok) { const e = new Error((d && d.detail) || r.statusText); e.status = r.status; throw e; }
    return d || {};
  }

  // ---- WebAuthn JSON <-> ArrayBuffer
  const b64uToBuf = (s) => {
    const b = atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4));
    const a = new Uint8Array(b.length);
    for (let i = 0; i < b.length; i++) a[i] = b.charCodeAt(i);
    return a.buffer;
  };
  const bufToB64u = (buf) => {
    const a = new Uint8Array(buf);
    let s = "";
    for (let i = 0; i < a.length; i++) s += String.fromCharCode(a[i]);
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  };
  const supported = () => !!(window.PublicKeyCredential && window.isSecureContext && navigator.credentials);

  function creationOptions(o) {
    return { ...o, challenge: b64uToBuf(o.challenge), user: { ...o.user, id: b64uToBuf(o.user.id) },
      excludeCredentials: (o.excludeCredentials || []).map((c) => ({ ...c, id: b64uToBuf(c.id) })) };
  }
  function requestOptions(o) {
    const r = { ...o, challenge: b64uToBuf(o.challenge) };
    if (o.allowCredentials) r.allowCredentials = o.allowCredentials.map((c) => ({ ...c, id: b64uToBuf(c.id) }));
    return r;
  }
  function credJSON(c) {
    const r = c.response;
    const out = { id: c.id, rawId: bufToB64u(c.rawId), type: c.type, clientExtensionResults: c.getClientExtensionResults ? c.getClientExtensionResults() : {},
      authenticatorAttachment: c.authenticatorAttachment || undefined, response: { clientDataJSON: bufToB64u(r.clientDataJSON) } };
    if (r.attestationObject) {
      out.response.attestationObject = bufToB64u(r.attestationObject);
      if (r.getTransports) out.response.transports = r.getTransports();
    }
    if (r.authenticatorData) {
      out.response.authenticatorData = bufToB64u(r.authenticatorData);
      out.response.signature = bufToB64u(r.signature);
      if (r.userHandle) out.response.userHandle = bufToB64u(r.userHandle);
    }
    return out;
  }
  const friendly = (e) => (e && e.name === "NotAllowedError" ? new Error("Cancelled, or the passkey request timed out.")
    : e && e.name === "InvalidStateError" ? new Error("This passkey is already registered.") : e);

  async function addPasskey(name) {
    const opts = await req("POST", "/api/me/mfa/passkey/options");
    let cred;
    try { cred = await navigator.credentials.create({ publicKey: creationOptions(opts) }); } catch (e) { throw friendly(e); }
    return req("POST", "/api/me/mfa/passkey/verify", { credential: credJSON(cred), name });
  }
  async function getPasskey(optionsPath, verifyPath) {
    const opts = await req("POST", optionsPath);
    let cred;
    try { cred = await navigator.credentials.get({ publicKey: requestOptions(opts) }); } catch (e) { throw friendly(e); }
    return req("POST", verifyPath, { credential: credJSON(cred) });
  }
  const passkeyName = () => {
    const ua = navigator.userAgent;
    const os = /iPhone|iPad/.test(ua) ? "iPhone/iPad" : /Android/.test(ua) ? "Android" : /Mac/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "Device";
    const br = /Edg\//.test(ua) ? "Edge" : /Firefox/.test(ua) ? "Firefox" : /Chrome/.test(ua) ? "Chrome" : /Safari/.test(ua) ? "Safari" : "";
    return br ? `${os} · ${br}` : os;
  };

  // ---- authenticator app setup: QR, manual key, confirm code. Resolves with the server reply.
  function totpSetup(box) {
    return new Promise((resolve, reject) => {
      box.innerHTML = `<p class="muted small">Starting…</p>`;
      req("POST", "/api/me/mfa/totp/start").then((d) => {
        box.innerHTML = `
          <p class="small" style="margin-top:0">Scan this with Google Authenticator, Microsoft Authenticator, Authy, 1Password, Bitwarden or any authenticator app.</p>
          <div style="text-align:center"><img src="${d.qr}" alt="QR code for your authenticator app" width="200" height="200" style="border-radius:10px;background:#fff;padding:6px"></div>
          <details class="small" style="margin:10px 0"><summary>Can't scan? Enter the key by hand</summary>
            <p class="small muted" style="margin:8px 0 4px">Account: <b>${h(d.account)}</b> · Issuer: ${h(d.issuer)} · Time-based, 6 digits</p>
            <div class="row"><code class="mono" style="font-size:15px;letter-spacing:1px;word-break:break-all" data-key>${h(d.secret)}</code><button type="button" data-copy>Copy</button></div>
          </details>
          <label class="field">Enter the 6-digit code from the app
            <input data-code inputmode="numeric" autocomplete="one-time-code" maxlength="7" placeholder="123 456" style="font-size:20px;letter-spacing:3px;text-align:center"></label>
          <div class="row" style="justify-content:flex-end;margin-top:10px"><button type="button" data-cancel>Cancel</button><button type="button" class="primary" data-ok>Turn on</button></div>
          <div class="small" data-err style="color:var(--danger);margin-top:6px"></div>`;
        const code = q("[data-code]", box);
        setTimeout(() => code.focus(), 50);
        q("[data-copy]", box).onclick = () => navigator.clipboard && navigator.clipboard.writeText(d.secret.replace(/\s/g, ""));
        q("[data-cancel]", box).onclick = () => reject(new Error("cancelled"));
        const go = async () => {
          q("[data-ok]", box).disabled = true;
          try { resolve(await req("POST", "/api/me/mfa/totp/confirm", { code: code.value })); } catch (e) {
            q("[data-err]", box).textContent = e.message; code.select();
          } finally { q("[data-ok]", box).disabled = false; }
        };
        q("[data-ok]", box).onclick = go;
        code.onkeydown = (e) => { if (e.key === "Enter") go(); };
        code.oninput = () => { if (code.value.replace(/\D/g, "").length === 6) go(); };
      }).catch(reject);
    });
  }

  // ---- show recovery codes once
  function recoveryView(box, codes, doneLabel = "Done") {
    return new Promise((resolve) => {
      const text = `EG4 Local Control recovery codes\n${location.host}\n\n${codes.join("\n")}\n\nEach code works once.\n`;
      box.innerHTML = `<p class="small" style="margin-top:0"><b>Save these recovery codes.</b> Each one signs you in once if you lose your phone or passkey. They won't be shown again.</p>
        <div class="mono" style="display:grid;grid-template-columns:1fr 1fr;gap:6px 18px;background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px;font-size:15px;text-align:center">${codes.map((c) => `<span>${h(c)}</span>`).join("")}</div>
        <div class="row" style="margin-top:10px"><button type="button" data-copy>Copy</button><button type="button" data-dl>Download .txt</button></div>
        <label class="row small" style="margin-top:12px"><input type="checkbox" data-saved> I've saved them somewhere safe</label>
        <div class="row" style="justify-content:flex-end;margin-top:10px"><button type="button" class="primary" data-ok disabled>${h(doneLabel)}</button></div>`;
      q("[data-copy]", box).onclick = () => navigator.clipboard && navigator.clipboard.writeText(codes.join("\n"));
      q("[data-dl]", box).onclick = () => {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
        a.download = "eg4-local-recovery-codes.txt";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      };
      q("[data-saved]", box).onchange = (e) => { q("[data-ok]", box).disabled = !e.target.checked; };
      q("[data-ok]", box).onclick = () => resolve();
    });
  }

  return { req, supported, addPasskey, getPasskey, passkeyName, totpSetup, recoveryView, esc: h };
})();
