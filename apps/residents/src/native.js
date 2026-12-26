/* Opcare residents' app – the store app's side (Capacitor). The residents' web app (resident.js) is the same file the
   compound's server serves; this script runs before it and gives it:
   - window.OPCARE_BASE: the compound's server, asked once on the first start ("https://opcare.compound.com");
   - window.OpcareNative: push through Firebase, the payment page in the in-app browser, receipts through the share
     sheet, and a callback when the app comes back to the front.
   Capacitor's plugins are reached through window.Capacitor.Plugins, so nothing needs bundling. */
(() => {
  "use strict";
  const KEY = "opcare-resident-server";
  const Cap = window.Capacitor || null;
  const P = (Cap && Cap.Plugins) || {};
  const get = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  const set = (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) { /* private mode */ } };
  const lang = () => get("opcare-resident-lang") || ((navigator.language || "ar").startsWith("ar") ? "ar" : "en");
  const W = {
    ar: {title: "عنوان المجمع", hint: "اكتب العنوان المطبوع في رسالة الترحيب من جمعية الملاك، مثل https://opcare.compound.com",
      go: "متابعة", bad: "هذا لا يبدو عنوانًا صحيحًا. يبدأ بـ https://", none: "لا يجيب هذا العنوان. تأكد منه، ومن اتصالك بالإنترنت."},
    en: {title: "Your compound's address", hint: "Type the address printed on your owners' association's welcome letter, like https://opcare.compound.com",
      go: "Continue", bad: "That does not look like an address. It starts with https://", none: "This address does not answer. Check it, and your connection."},
  };
  const saved = get(KEY);
  if (saved) window.OPCARE_BASE = saved;
  else window.OPCARE_HOLD = true;

  function normalise(v) {
    let s = String(v || "").trim().replace(/\s+/g, "");
    if (!s) return null;
    if (/^[a-z][a-z0-9+.-]*:\/\//i.test(s) && !/^https?:\/\//i.test(s)) return null;      // ftp://, file:// …
    if (!/^https?:\/\//i.test(s)) s = "https://" + s;
    let u;
    try { u = new URL(s); } catch (e) { return null; }
    if (u.protocol !== "https:" && !(u.protocol === "http:" && /^(localhost|127\.0\.0\.1)$/.test(u.hostname))) return null;
    return u.origin;                                   // drops "/resident/" and anything after the host
  }

  function setup() {
    const w = W[lang()];
    document.documentElement.lang = lang(); document.documentElement.dir = lang() === "ar" ? "rtl" : "ltr";
    const tabs = document.getElementById("tabs"); if (tabs) tabs.hidden = true;
    const view = document.getElementById("view");
    view.innerHTML = "";
    const logo = document.createElement("div"); logo.className = "brand-logo";
    const img = document.createElement("img"); img.src = "logo.png"; img.alt = "Opcare Smart Services"; logo.append(img);
    const f = document.createElement("form"); f.className = "card"; f.id = "r-server";
    f.innerHTML = '<h2></h2><p class="muted"></p><input name="server" type="url" inputmode="url" autocomplete="url" dir="ltr" required><button class="btn primary" type="submit"></button><p class="error" role="alert" hidden></p>';
    f.querySelector("h2").textContent = w.title; f.querySelector("p.muted").textContent = w.hint; f.querySelector("button").textContent = w.go;
    f.server.placeholder = "https://";
    f.noValidate = true;                               // checked below, with a message in the resident's language
    const fail = (m) => { const e = f.querySelector(".error"); e.textContent = m; e.hidden = false; };
    f.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const base = normalise(f.server.value);
      if (!base) { fail(w.bad); return; }
      try {
        const r = await fetch(base + "/api/health", {headers: {"Accept": "application/json"}});
        if (!r.ok) throw new Error(String(r.status));
      } catch (e) { fail(w.none); return; }
      set(KEY, base);
      location.reload();
    });
    view.append(logo, f);
  }
  if (window.OPCARE_HOLD) document.addEventListener("DOMContentLoaded", setup);

  window.OpcareNative = {
    platform: () => (Cap && Cap.getPlatform ? Cap.getPlatform() : "web"),
    reset() { set(KEY, null); set("opcare-resident-token", null); location.reload(); },
    async pushToken() {
      const PN = P.PushNotifications;
      if (!PN) throw new Error("push is not available in this build");
      const perm = await PN.requestPermissions();
      if (perm.receive !== "granted") throw new Error(lang() === "ar" ? "لم يُسمح بالإشعارات." : "Notifications were not allowed.");
      return new Promise((ok, no) => {
        const subs = [];
        const done = (fn, v) => { subs.forEach((s) => s.then((h) => h.remove())); fn(v); };
        subs.push(PN.addListener("registration", (t) => done(ok, {token: t.value, platform: Cap.getPlatform()})));
        subs.push(PN.addListener("registrationError", (e) => done(no, new Error(e.error || "registration failed"))));
        PN.register();
      });
    },
    async openPayment(url) {
      if (!P.Browser) { window.open(url, "_blank"); return; }
      await new Promise((ok) => {
        const h = P.Browser.addListener("browserFinished", () => { h.then((x) => x.remove()); ok(); });
        P.Browser.open({url, presentationStyle: "fullscreen"});
      });
    },
    async sharePdf(blob, name) {
      const data = await new Promise((ok) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1]); r.readAsDataURL(blob); });
      const f = await P.Filesystem.writeFile({path: name, data, directory: "CACHE"});
      await P.Share.share({title: name, url: f.uri});
    },
    onResume(fn) { if (P.App) P.App.addListener("resume", fn); },
  };
  // a tapped notification opens the screen it is about
  if (P.PushNotifications) {
    P.PushNotifications.addListener("pushNotificationActionPerformed", (a) => {
      const u = (a.notification && a.notification.data && a.notification.data.url) || "";
      const hash = u.includes("#") ? u.slice(u.indexOf("#")) : "#home";
      location.hash = hash;
    });
  }
})();
