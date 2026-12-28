/* Offline shell for the installed app. API responses are never cached: they hold meeting data. */
const SHELL = "falgoosh-shell-team1";
const FILES = ["/", "/index.html", "/style.css?v=khodnevis1", "/app.js?v=khodnevis1", "/Vazirmatn-Regular.woff2", "/Vazirmatn-Bold.woff2", "/icon.svg"];
self.addEventListener("install", e => e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(keys =>
  Promise.all(keys.filter(k => k !== SHELL).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok && FILES.includes(url.pathname + url.search)) caches.open(SHELL).then(c => c.put(e.request, r.clone()));
    return r;
  }).catch(() => caches.match(e.request).then(r => r || caches.match("/index.html"))));
});
