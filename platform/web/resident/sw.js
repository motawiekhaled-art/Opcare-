/* Opcare residents' app – service worker (roadmap step 9.2). The app's own files are kept on the phone so it opens
   without signal; leak alerts and notices arrive by Web Push and open the app where they belong. */
const SHELL = "opcare-resident-v2";   // v2: the Opcare logo and icon
const FILES = ["/resident/", "/resident/resident.js", "/resident/resident.css", "/resident/manifest.webmanifest", "/resident/icon-192.png", "/resident/logo.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== SHELL && k.startsWith("opcare-resident")).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (url.origin !== location.origin || e.request.method !== "GET" || !url.pathname.startsWith("/resident")) return;
  e.respondWith(fetch(e.request).then((r) => { const c = r.clone(); caches.open(SHELL).then((x) => x.put(e.request, c)); return r; })
    .catch(() => caches.match(e.request, {ignoreSearch: true}).then((r) => r || caches.match("/resident/"))));
});
self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data ? e.data.json() : {}; } catch (err) { m = {title: "Opcare", body: e.data ? e.data.text() : ""}; }
  e.waitUntil(self.registration.showNotification(m.title || "Opcare", {body: m.body || "", tag: m.tag, data: {url: m.url || "/resident/#home"},
    icon: "/resident/icon-192.png", badge: "/resident/icon-192.png"}));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/resident/#home";
  e.waitUntil(self.clients.matchAll({type: "window"}).then((cs) => {
    const c = cs.find((x) => x.url.includes("/resident/"));
    return c ? c.navigate(url).then((w) => w && w.focus()) : self.clients.openWindow(url);
  }));
});
