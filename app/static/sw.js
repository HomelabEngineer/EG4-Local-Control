/* EG4 Local Control service worker: makes the app installable and loads the shell offline.
   Live data (/api/*) is never cached — it always comes from the server. */
const CACHE = "eg4l-shell-__ASSET_V__";
const SHELL = [
  "/static/style.css", "/static/app.js", "/static/app2.js", "/static/app3.js", "/static/app4.js", "/static/app5.js", "/static/app6.js", "/static/mfa.js",
  "/manifest.webmanifest", "/static/icons/icon-192.png", "/static/icons/icon-512.png",
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/") || url.pathname === "/docs" ||
      url.pathname.startsWith("/auth/") || url.pathname === "/login") return;  // sign-in redirects go straight to the network
  // network first (so updates show immediately), cache as offline fallback
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); }
        return res;
      })
      .catch(() => caches.match(e.request).then((r) => r || caches.match("/")))
  );
});
