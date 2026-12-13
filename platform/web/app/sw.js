/* Opcare technician app – service worker (roadmap 2.4).
   The app's own files are kept on the phone, so it opens without signal; the last answers of the server (my alarms, work
   orders, rounds, asset cards) are shown when there is none, until new ones come. Alarm alerts arrive here by Web Push
   and are shown as notifications; tapping one opens the app on the alarms. */
const SHELL = "opcare-app-v1";
const FILES = ["/app/", "/app/app.js", "/app/app.css", "/app/manifest.webmanifest", "/app/icon.svg", "/app/icon-192.png"];
const API = "opcare-app-api-v1";
const CACHE_API = /^\/api\/(my\/alarms|work-orders(\/\d+)?|rounds(\/[^/]+)?|assets\/[^/]+\/card|assets)$/;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => ![SHELL, API].includes(k)).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (url.origin !== location.origin || e.request.method !== "GET") return;
  if (url.pathname.startsWith("/app")) {                           // the app: from the network when possible, else the copy
    e.respondWith(fetch(e.request).then((r) => { const c = r.clone(); caches.open(SHELL).then((x) => x.put(e.request, c)); return r; })
      .catch(() => caches.match(e.request, {ignoreSearch: true}).then((r) => r || caches.match("/app/"))));
    return;
  }
  if (CACHE_API.test(url.pathname)) {
    e.respondWith(fetch(e.request).then((r) => {
      if (r.ok) { const c = r.clone(); caches.open(API).then((x) => x.put(e.request.url, c)); }
      return r;
    }).catch(async () => {
      const r = await (await caches.open(API)).match(e.request.url);
      if (!r) throw new Error("offline");
      const h = new Headers(r.headers); h.set("X-From-Cache", "1");
      return new Response(await r.blob(), {status: 200, headers: h});
    }));
  }
});
self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data ? e.data.json() : {}; } catch (err) { m = {title: "Opcare", body: e.data ? e.data.text() : ""}; }
  const urgent = m.priority === "critical" || m.priority === "high";
  e.waitUntil(self.registration.showNotification(m.title || "Opcare", {
    body: m.body || "", tag: m.tag || undefined, renotify: true, requireInteraction: urgent, dir: "auto",
    icon: "/app/icon-192.png", badge: "/app/icon-192.png", data: {url: m.url || "/app/#alarms"}, vibrate: urgent ? [300, 120, 300, 120, 300] : [200],
  }).then(() => self.clients.matchAll({type: "window"})).then((cs) => cs.forEach((c) => c.postMessage({type: "push"}))));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/app/#alarms";
  e.waitUntil(self.clients.matchAll({type: "window", includeUncontrolled: true}).then((cs) => {
    const c = cs.find((x) => x.url.includes("/app"));
    if (c) { c.navigate(url).catch(() => {}); return c.focus(); }
    return self.clients.openWindow(url);
  }));
});
