/* Opcare DAQ – live values screen. Plain JavaScript, no build step.
   Data: REST /api/* with a bearer token, live updates from /api/live (Server-Sent Events). */
(() => {
  "use strict";
  const QUALITY = {192: "Good", 216: "Good (forced)", 64: "Uncertain", 68: "Uncertain (old)", 80: "Uncertain (inaccurate)",
    84: "Uncertain (over range)", 0: "Bad", 4: "Bad (config)", 12: "Bad (device failure)", 24: "Bad (no comms)", 28: "Bad (out of service)"};
  const qClass = (q) => (q === null || q === undefined) ? "bad" : q >= 192 ? "good" : q >= 64 ? "uncertain" : "bad";
  const STATE_LABEL = {running: "Running", degraded: "Degraded", error: "Error", offline: "Offline", connecting: "Connecting",
    waiting_config: "Waiting config", starting: "Starting", stopping: "Stopped", unknown: "No status"};
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };

  let token = null;
  const tags = new Map();        // tag_id -> {meta, v, q, ts, row}
  const sources = new Map();
  let selected = null, chartData = [], es = null, received = 0, lastRateCheck = Date.now();
  let loading = false, buffered = [], liveRetry = null;   // live messages that arrive while a snapshot is loading

  // ------------------------------------------------------------------ auth
  function initToken() {
    const url = new URL(location.href);
    const fromUrl = url.searchParams.get("token");
    if (fromUrl) { try { sessionStorage.setItem("opcare-token", fromUrl); } catch (e) {} url.searchParams.delete("token"); history.replaceState(null, "", url); }
    try { token = fromUrl || sessionStorage.getItem("opcare-token"); } catch (e) { token = fromUrl; }
  }
  async function api(path, opts = {}) {
    const res = await fetch(path, {...opts, headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json", ...(opts.headers || {})}});
    if (res.status === 401) { showLogin("Your session has ended. Please sign in again."); throw new Error("unauthorized"); }
    const body = res.status === 204 ? null : await res.json();
    if (!res.ok && res.status !== 502) throw Object.assign(new Error(body?.error?.message || res.statusText), {body});
    return body;
  }
  function showLogin(message) {
    if (es) { es.close(); es = null; }
    clearTimeout(liveRetry);
    $("login").hidden = false;
    $("login-error").hidden = !message; $("login-error").textContent = message || "";
    $("login-pass").value = "";
    ($("login-user").value ? $("login-pass") : $("login-user")).focus();
    fetch("/api/health").then((r) => r.json()).then((h) => {        // demo only: show the demo user
      if (h.banner) { $("login-banner").textContent = h.banner; $("login-banner").hidden = false; }   // system use notification
      const hint = h.login_hint;
      if (hint && typeof hint === "object") {
        $("login-hint").textContent = `Demo: user ${hint.username}, password ${hint.password}`;
        $("login-hint").hidden = false;
        if (!$("login-user").value) { $("login-user").value = hint.username; $("login-pass").value = hint.password; }
      }
    }).catch(() => {});
  }
  $("login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("login-btn").disabled = true;
    try {
      const res = await fetch("/api/login", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({username: $("login-user").value.trim(), password: $("login-pass").value})});
      const body = await res.json().catch(() => null);
      if (!res.ok) { showLogin(body?.error?.message ? cap(body.error.message) + "." : "Sign-in failed."); return; }
      token = body.token;
      try { sessionStorage.setItem("opcare-token", token); } catch (e) {}
      $("login").hidden = true;
      api("/api/me").then(start).catch(() => start(body));     // /api/me also says the customer and roles (7.1)
    } catch (e) { showLogin("The platform cannot be reached."); }
    finally { $("login-btn").disabled = false; }
  });
  const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
  $("signout").addEventListener("click", async () => {      // back to the sign-in screen, without reloading the page
    try { await fetch("/api/logout", {method: "POST", headers: {"Authorization": `Bearer ${token}`}}); } catch (e) {}
    try { sessionStorage.removeItem("opcare-token"); } catch (e) {}
    if (es) { es.close(); es = null; }
    token = null; window.opcareMe = null;
    $("tab-admin").hidden = true; $("user").textContent = ""; $("view-admin").replaceChildren();
    if (location.hash && location.hash !== "#live") location.hash = "#live";
    $("login-user").value = "";
    showLogin();
  });

  // ------------------------------------------------------------------ own password
  let afterPassword = null;
  function openPassword(forced) {
    $("pw-modal").hidden = false; $("pw-error").hidden = true;
    ["pw-current", "pw-new", "pw-confirm"].forEach((id) => { $(id).value = ""; });
    $("pw-why").hidden = !forced; $("pw-cancel").hidden = forced;
    $("pw-current").focus();
  }
  $("pw-cancel").addEventListener("click", () => { $("pw-modal").hidden = true; });
  $("pw-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const fail = (t) => { $("pw-error").textContent = t; $("pw-error").hidden = false; };
    if ($("pw-new").value !== $("pw-confirm").value) return fail("The two new passwords are not the same.");
    const res = await fetch("/api/me/password", {method: "POST", headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json"},
      body: JSON.stringify({current: $("pw-current").value, new: $("pw-new").value})});
    if (res.status !== 204) { const b = await res.json().catch(() => null); return fail(cap(b?.error?.message || "The password was not changed") + "."); }
    $("pw-modal").hidden = true;
    const t = $("toast"); t.textContent = "Your password was changed."; t.dataset.kind = "ok"; t.hidden = false; setTimeout(() => { t.hidden = true; }, 4000);
    if (afterPassword) { const go = afterPassword; afterPassword = null; go(); }
  });
  $("user").addEventListener("click", () => { if (window.opcareMe?.kind === "session") openPassword(false); });

  // ------------------------------------------------------------------ sources
  function renderSource(s) {
    let card = sources.get(s.source_id)?.card;
    if (!card) { card = el("article", "source"); $("source-list").appendChild(card); }
    sources.set(s.source_id, {...s, card});
    card.replaceChildren();
    const st = s.status || {};
    const state = s.state || "unknown";
    const head = el("div", "source-head");
    const left = el("div");
    left.append(el("div", "source-name", s.name), el("div", "source-meta", `${s.type.toUpperCase()} · ${s.site} · rev ${s.revision}`));
    left.setAttribute("translate", "no");
    head.append(left, el("span", `chip st-${state}`, STATE_LABEL[state] || state));
    card.append(head);
    if (st.devices?.length) {
      const devs = el("div", "devices");
      st.devices.forEach((d) => { const x = el("span", `device ${d.state}`); x.append(el("span", "dot"), document.createTextNode(`${d.id}`)); x.title = d.error ? `${d.state}: ${d.error.message}` : d.state; devs.append(x); });
      card.append(devs);
    }
    if (st.stats) {
      const stats = el("div", "source-stats");
      [["points", st.stats.points], ["values/s", st.stats.values_per_s], ["batches", st.stats.batches_total]].forEach(([k, v]) => {
        const s2 = el("span"); s2.append(el("b", null, String(v ?? "–")), document.createTextNode(` ${k}`)); stats.append(s2); });
      card.append(stats);
    }
    if (st.last_error && state !== "running") card.append(el("div", "err-line", `${st.last_error.code}: ${st.last_error.message}`));
    const btn = el("button", "btn", "Test connection"); btn.type = "button";
    btn.addEventListener("click", () => testConnection(s.source_id, btn));
    card.append(btn);
  }
  async function loadSources() {
    const list = await api("/api/sources");
    $("source-list").replaceChildren();
    sources.clear();
    if (!list.length) $("source-list").append(el("p", "muted", "No sources configured yet."));
    list.forEach(renderSource);
  }
  async function testConnection(sid, btn) {
    btn.disabled = true; btn.textContent = "Testing…";
    const body = $("t-body"); body.replaceChildren();
    try {
      const res = await api(`/api/sources/${encodeURIComponent(sid)}/admin/test_connection`, {method: "POST", body: "{}"});
      if (!res.ok) body.append(el("p", "error", `${res.error.code}: ${res.error.message}`));
      else res.result.devices.forEach((d) => {
        const r = el("div", "result");
        r.append(el("span", null, d.id), el("span", `q ${d.ok ? "q-good" : "q-bad"}`, d.ok ? `OK · ${d.latency_ms} ms` : `${d.error?.code || "FAILED"}`));
        body.append(r);
      });
    } catch (e) { body.append(el("p", "error", e.message)); }
    $("t-title").textContent = `Test connection · ${sid}`;
    $("test-modal").hidden = false; $("t-close").focus();
    btn.disabled = false; btn.textContent = "Test connection";
  }
  $("t-close").addEventListener("click", () => { $("test-modal").hidden = true; });

  // ------------------------------------------------------------------ tags
  function fmtValue(v, dt) {
    if (v === null || v === undefined) return "—";
    if (typeof v === "boolean") return v ? "ON" : "OFF";
    if (typeof v === "number") return Number.isInteger(v) ? v.toLocaleString("en-US") : v.toLocaleString("en-US", {maximumFractionDigits: 3});
    return String(v);
  }
  const fmtTime = (iso) => iso ? new Date(iso).toLocaleTimeString("en-GB", {hour12: false}) + "." + iso.slice(20, 23) : "—";
  function fmtAge(iso) {
    if (!iso) return "—";
    const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
    return s < 60 ? `${s.toFixed(0)} s` : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h`;
  }
  function makeRow(t) {
    const tr = el("tr");
    tr.tabIndex = 0;
    const c1 = el("td"); c1.setAttribute("translate", "no"); c1.append(el("div", "tag-id", t.tag_id.replaceAll(".", ".\u200B")), el("div", "tag-src", t.source_id));  // break lines at dots
    const c2 = el("td", "num"); const c3 = el("td"); const c4 = el("td", "time"); const c5 = el("td", "num time");
    tr.append(c1, c2, c3, c4, c5);
    tr.addEventListener("click", () => select(t.tag_id));
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter") select(t.tag_id); });
    return tr;
  }
  function paintRow(t, flash) {
    const [, c2, c3, c4, c5] = t.row.children;
    c2.replaceChildren(el("span", "val", fmtValue(t.v, t.data_type)));
    if (typeof t.v === "string") c2.setAttribute("translate", "no"); else c2.removeAttribute("translate");
    if (t.unit && t.v !== null && t.v !== undefined) c2.firstChild.append(el("span", "unit", t.unit));
    const cls = qClass(t.q);
    c3.replaceChildren(el("span", `q q-${cls}`, QUALITY[t.q] ?? (t.q === null ? "No data" : `Code ${t.q}`)));
    c3.firstChild.title = `Quality code ${t.q}${t.f ? " · " + t.f.join(", ") : ""}`;
    c4.textContent = fmtTime(t.ts); c5.textContent = fmtAge(t.ts);
    if (flash) {                       // restart the highlight without forcing a layout: alternate two identical animations
      const on = t.row.classList.contains("flash") ? "flash2" : "flash";
      t.row.classList.remove("flash", "flash2"); t.row.classList.add(on);
    }
  }
  async function loadTags() {
    const list = await api("/api/tags");
    const body = $("tag-rows"); body.replaceChildren(); tags.clear();
    list.forEach((t) => { t.row = makeRow(t); tags.set(t.tag_id, t); paintRow(t, false); body.append(t.row); });
    applyFilter(); updateKpis();
  }
  function applyFilter() {
    const f = $("filter").value.trim().toLowerCase(), qf = $("quality-filter").value;
    let shown = 0;
    tags.forEach((t) => { const ok = (!f || t.tag_id.includes(f) || t.source_id.includes(f)) && (!qf || qClass(t.q) === qf); t.row.hidden = !ok; shown += ok; });
    $("no-tags").hidden = shown > 0;
  }
  $("filter").addEventListener("input", applyFilter);
  $("quality-filter").addEventListener("change", applyFilter);
  function updateKpis() {
    let good = 0, bad = 0; tags.forEach((t) => { const c = qClass(t.q); if (c === "good") good++; else if (c === "bad") bad++; });
    $("k-tags").textContent = tags.size.toLocaleString("en-US");
    $("k-good").textContent = tags.size ? `${Math.round(100 * good / tags.size)}%` : "–";
    $("k-bad").textContent = String(bad);
  }

  // ------------------------------------------------------------------ history chart
  async function select(tagId) {
    selected = tagId;
    tags.forEach((t) => t.row.classList.toggle("selected", t.tag_id === tagId));
    const t = tags.get(tagId);
    $("detail").hidden = false;
    $("d-title").textContent = tagId;
    $("d-sub").textContent = `${t.source_id} · ${t.data_type}${t.unit ? " · " + t.unit : ""}`;
    const minutes = Number($("d-range").value);
    if (minutes <= 60) chartData = await api(`/api/tags/${encodeURIComponent(tagId)}/history?minutes=${minutes}&limit=5000`);
    else {                                            // longer ranges: averages with the min-max band, from the history rollups
      const res = await api(`/api/history?tags=${encodeURIComponent(tagId)}&minutes=${minutes}&max_points=400&agg=avg,min,max`);
      chartData = (res.series?.[0]?.points || []).filter((p) => typeof p.avg === "number").map((p) => ({ts: p.t, v: p.avg, min: p.min, max: p.max, q: 192}));
      chartData.interval = res.interval;
    }
    if (selected === tagId) drawChart();
  }
  $("d-range").addEventListener("change", () => selected && select(selected));
  $("d-close").addEventListener("click", () => { selected = null; $("detail").hidden = true; tags.forEach((t) => t.row.classList.remove("selected")); });
  function drawChart() {
    const box = $("chart"); box.replaceChildren();
    const pts = chartData.filter((p) => typeof p.v === "number");
    if (pts.length < 2) { box.append(el("p", "muted", "Not enough numeric history yet.")); return; }
    const W = 800, H = 220, L = 56, R = 12, T = 12, B = 28, NS = "http://www.w3.org/2000/svg";
    const xs = pts.map((p) => Date.parse(p.ts)), ys = pts.flatMap((p) => typeof p.min === "number" ? [p.v, p.min, p.max] : [p.v]);
    let y0 = Math.min(...ys), y1 = Math.max(...ys); if (y0 === y1) { y0 -= 1; y1 += 1; }
    const pad = (y1 - y0) * 0.08; y0 -= pad; y1 += pad;
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    const X = (x) => L + (x - x0) / Math.max(1, x1 - x0) * (W - L - R), Y = (y) => T + (1 - (y - y0) / (y1 - y0)) * (H - T - B);
    const svg = document.createElementNS(NS, "svg"); svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("preserveAspectRatio", "none");
    const add = (name, attrs, text) => { const n = document.createElementNS(NS, name); Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, v)); if (text) n.textContent = text; svg.append(n); return n; };
    for (let i = 0; i <= 4; i++) {
      const yv = y0 + (y1 - y0) * i / 4, yy = Y(yv);
      add("line", {x1: L, x2: W - R, y1: yy, y2: yy, stroke: "#EEF1F4"});
      add("text", {x: L - 6, y: yy + 4, "text-anchor": "end", "font-size": 11, fill: "#555F6B"}, yv.toLocaleString("en-US", {maximumFractionDigits: 2}));
    }
    const long = x1 - x0 > 86400000;
    [x0, (x0 + x1) / 2, x1].forEach((x, i) => add("text", {x: X(x), y: H - 8, "text-anchor": ["start", "middle", "end"][i], "font-size": 11, fill: "#555F6B"},
      long ? new Date(x).toLocaleDateString("en-GB", {day: "numeric", month: "short", year: x1 - x0 > 180 * 86400000 ? "numeric" : undefined}) : new Date(x).toLocaleTimeString("en-GB", {hour12: false})));
    if (typeof pts[0].min === "number") {               // min-max band of each interval
      const band = pts.map((p, i) => `${X(xs[i]).toFixed(1)},${Y(p.max).toFixed(1)}`).concat(pts.slice().reverse().map((p, i) => `${X(xs[pts.length - 1 - i]).toFixed(1)},${Y(p.min).toFixed(1)}`));
      add("polygon", {points: band.join(" "), fill: "#0B57B8", "fill-opacity": 0.12, stroke: "none"});
    }
    add("polyline", {points: pts.map((p, i) => `${X(xs[i]).toFixed(1)},${Y(p.v).toFixed(1)}`).join(" "), fill: "none", stroke: "#0B57B8", "stroke-width": 2, "vector-effect": "non-scaling-stroke"});
    pts.forEach((p, i) => { if (p.q < 192) add("circle", {cx: X(xs[i]), cy: Y(p.v), r: 3, fill: p.q < 64 ? "#A61B1B" : "#8A4B00"}); });
    $("chart").setAttribute("aria-label", `History of ${selected}${chartData.interval ? ` (${chartData.interval} averages)` : ""}: ${pts.length} points from ${ys.length ? Math.min(...ys) : ""} to ${ys.length ? Math.max(...ys) : ""}`);
    box.append(svg);
  }

  // ------------------------------------------------------------------ events
  function addEvent(ev, top = true) {
    const li = el("li", "event");
    li.append(el("span", `sev sev-${ev.severity}`));
    const body = el("div");
    body.append(el("div", "event-msg", ev.message), el("div", "event-meta", `${fmtTime(ev.ts)} · ${ev.type} · ${ev.src}`));
    li.append(body);
    const list = $("event-list");
    if (top) list.prepend(li); else list.append(li);
    while (list.children.length > 200) list.lastChild.remove();
  }
  async function loadEvents() { $("event-list").replaceChildren(); (await api("/api/events?limit=100")).forEach((e) => addEvent(e, false)); }

  // ------------------------------------------------------------------ live stream
  function setLive(state, text) { $("live").dataset.state = state; $("live-text").textContent = text; }

  async function connectLive() {
    if (es) { es.close(); es = null; }
    clearTimeout(liveRetry);
    if (!token) return;
    // The session token never goes into a URL: a one-use, 30-second ticket opens the stream (step 5.3).
    let ticket;
    try {
      const res = await fetch("/api/live/ticket", {method: "POST", headers: {"Authorization": `Bearer ${token}`}});
      if (res.status === 401) { showLogin("Your session has ended. Please sign in again."); return; }
      if (!res.ok) throw new Error(res.statusText);
      ticket = (await res.json()).ticket;
    } catch (e) { setLive("down", "Reconnecting…"); liveRetry = setTimeout(connectLive, 3000); return; }
    es = new EventSource(`/api/live?ticket=${encodeURIComponent(ticket)}`);
    // On every (re)connect: buffer live messages, load a fresh snapshot, then replay the buffer.
    // The platform stores values before announcing them, so nothing falls between snapshot and stream.
    es.addEventListener("hello", async () => { await refresh(); setLive("live", "Live"); });
    // a ticket works once, so the browser's own reconnect cannot be used: reconnect with a new ticket
    es.onerror = () => { setLive("down", "Reconnecting…"); if (es) es.close(); es = null; liveRetry = setTimeout(connectLive, 3000); };
    es.addEventListener("bye", () => { if (es) es.close(); es = null; connectLive(); });
    es.onmessage = (m) => { const msg = JSON.parse(m.data); if (loading) buffered.push(msg); else handle(msg); };
  }
  async function refresh() {
    loading = true; buffered = [];
    try { await Promise.all([loadSources(), loadTags()]); } finally {
      loading = false; const replay = buffered; buffered = []; replay.forEach(handle);
    }
  }
  // the configuration screens announce saved/deleted sources so the live view picks up new tags
  window.addEventListener("opcare:reload", () => { if (token) refresh(); });
  // Live values are applied in batches (at most every 250 ms): a site with thousands of tags sends hundreds of
  // values a second, and painting each one as it arrives would keep the browser from drawing at all.
  const dirty = new Set();
  let flushPending = false, lastFlush = 0, chartDirty = false;
  function scheduleFlush() {
    if (flushPending) return;
    flushPending = true;
    const wait = Math.max(0, 250 - (performance.now() - lastFlush));
    setTimeout(() => requestAnimationFrame(flush), wait);
  }
  function flush() {
    flushPending = false; lastFlush = performance.now();
    const qf = $("quality-filter").value, f = $("filter").value.trim().toLowerCase();
    let flashes = 0;
    dirty.forEach((t) => {
      if (qf) { const ok = (!f || t.tag_id.includes(f) || t.source_id.includes(f)) && qClass(t.q) === qf; t.row.hidden = !ok; }
      paintRow(t, !t.row.hidden && flashes++ < 150);
    });
    dirty.clear();
    if (qf) $("no-tags").hidden = [...tags.values()].some((t) => !t.row.hidden);
    updateKpis();
    if (chartDirty) { chartDirty = false; drawChart(); }
  }
  function handle(msg) {
    {
      if (msg.type === "values") {
        received += msg.values.length;
        window.dispatchEvent(new CustomEvent("opcare:values", {detail: msg.values}));
        msg.values.forEach((v) => {
          const t = tags.get(v.t); if (!t) return;
          if (t.ts && v.ts < t.ts) return;
          Object.assign(t, {v: v.v, q: v.q, ts: v.ts, f: v.f}); dirty.add(t);
          if (v.t === selected && typeof v.v === "number" && Number($("d-range").value) <= 60) { chartData.push(v); chartDirty = true; }
        });
        if (dirty.size) scheduleFlush();
      } else if (msg.type === "status") {
        const s = sources.get(msg.source_id);
        if (!s && !loading && msg.state !== "stopping") { refresh(); return; }   // a source we have not seen yet
        if (s) renderSource({...s, state: msg.state, status: msg.status, revision: msg.status.config_revision ?? s.revision});
      } else if (msg.type === "event") {
        addEvent(msg.event);
      } else if (msg.type === "alarm") {
        window.dispatchEvent(new CustomEvent("opcare:alarm", {detail: msg}));
      } else if (msg.type === "notify") {
        window.dispatchEvent(new CustomEvent("opcare:notify", {detail: msg}));
      }
    }
  }
  setInterval(() => {
    if (document.hidden) return;
    tags.forEach((t) => { if (!t.row.hidden) { const a = fmtAge(t.ts), c = t.row.children[4]; if (c.textContent !== a) c.textContent = a; } });
    const now = Date.now(); $("k-rate").textContent = `${Math.round(received / ((now - lastRateCheck) / 1000))}/s`;
    received = 0; lastRateCheck = now;
  }, 1000);

  function showLicenceBanner(l) {                // Opcare's staff only (7.2): customers never see Opcare's licence
    const b = $("licence-banner");
    const show = l && l.banner && (l.state !== "ok" || l.development);
    b.hidden = !show;
    if (!show) return;
    b.className = `licence-banner ${l.state}`;
    b.textContent = (l.development ? "Development licence — not for customer use. " : "") + (l.state === "ok" ? "" : l.banner);
    if (window.opcareMe?.role === "admin") {
      const a = document.createElement("a"); a.href = "#admin"; a.textContent = " Licence details"; b.append(a);
    }
  }
  window.opcareLicenceRefresh = () => api("/api/me").then((me) => showLicenceBanner(me.licence)).catch(() => {});
  async function start(me) {
    window.opcareMe = me;
    const partner = !!me.tenant && me.tenant.tenant_id.startsWith("partner:");   // a partner's person (7.3): the portal, training, manuals
    const customer = !!me.tenant && !partner;      // a customer's person (7.1): their sites only, no configuration
    document.body.classList.toggle("customer", customer);
    document.body.classList.toggle("partner", partner);
    const org = customer ? ((window.OpcareI18n?.lang === "ar" && me.tenant.name_ar) || me.tenant.name) : "";
    $("user").textContent = customer ? `${me.name || me.user} · ${org}` : `${me.name || me.user} · ${me.role}`;
    $("user").title = me.kind === "session" ? "Change my password" : "Signed in with an access token";
    showLicenceBanner(me.licence);
    const tenantAdmin = customer && (me.roles || []).some((r) => r.asset === "*" && r.role === "admin");
    $("tab-admin").hidden = partner || (customer ? !tenantAdmin : me.role !== "admin");
    $("tab-partners").hidden = !partner;            // Opcare's staff reach the partners from Admin → Licence
    if (partner) {
      $("user").textContent = `${me.name || me.user} · ${me.tenant.name || me.tenant.tenant_id.slice(8)}`;
      if (!/^#(partners|training|docs)/.test(location.hash)) location.hash = "#partners";
      window.dispatchEvent(new CustomEvent("opcare:signed-in", {detail: me}));
      if (me.must_change_password) { afterPassword = () => start({...me, must_change_password: false}); openPassword(true); }
      return;                                       // no live stream: a partner's person has no sites of their own
    }
    if (customer && document.querySelector(`.tab.staff-only[href="${location.hash || "#live"}"]`)) location.hash = "#live";
    window.dispatchEvent(new CustomEvent("opcare:signed-in", {detail: me}));
    if (me.must_change_password) { afterPassword = () => start({...me, must_change_password: false}); openPassword(true); return; }
    try { await loadEvents(); } catch (e) { /* the list stays empty */ }
    connectLive();            // sources and tags load on the stream's hello, then live updates apply
  }
  // ------------------------------------------------------------------ single sign-on (7.1)
  async function ssoFromAddress() {
    const frag = new URLSearchParams(location.hash.slice(1));
    if (!frag.has("sso") && !frag.has("sso-error")) return false;
    history.replaceState(null, "", location.pathname + "#live");
    if (frag.has("sso-error")) { showLogin(cap(frag.get("sso-error")) + "."); $("sso-box").open = true; return true; }
    const res = await fetch("/api/sso/redeem", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({code: frag.get("sso")})});
    const body = await res.json().catch(() => null);
    if (!res.ok) { showLogin(cap(body?.error?.message || "Sign-in failed") + "."); return true; }
    token = body.token; try { sessionStorage.setItem("opcare-token", token); } catch (e) {}
    $("login").hidden = true;
    api("/api/me").then(start).catch(() => showLogin());
    return true;
  }
  async function ssoFind() {
    const org = $("sso-org").value.trim().toLowerCase(), box = $("sso-choices");
    box.replaceChildren(); $("sso-error").hidden = true;
    if (!org) return;
    try { localStorage.setItem("opcare-org", org); } catch (e) {}
    const r = await fetch(`/api/sso/options?tenant=${encodeURIComponent(org)}`).then((x) => x.json()).catch(() => ({providers: []}));
    if (!r.providers.length) { $("sso-error").textContent = "No sign-in is set up for this organization code."; $("sso-error").hidden = false; return; }
    r.providers.forEach((p) => {
      if (p.kind !== "ldap") {
        const b = document.createElement("a"); b.className = "btn primary"; b.href = `/api/sso/start/${encodeURIComponent(org)}/${encodeURIComponent(p.id)}`;
        b.textContent = p.name; box.append(b); return;
      }
      const f = document.createElement("div"); f.className = "sso-ldap";
      f.innerHTML = '<b></b><input class="u" autocomplete="username" autocapitalize="none" spellcheck="false"><input class="p" type="password" autocomplete="current-password"><button type="button" class="btn primary"></button>';
      f.querySelector("b").textContent = p.name;
      f.querySelector(".u").placeholder = "User name (as at work)"; f.querySelector(".p").placeholder = "Password";
      f.querySelector("button").textContent = "Sign in";
      f.querySelector("button").addEventListener("click", async () => {
        const res = await fetch("/api/sso/ldap", {method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({tenant: org, provider: p.id, username: f.querySelector(".u").value.trim(), password: f.querySelector(".p").value})});
        const body = await res.json().catch(() => null);
        if (!res.ok) { $("sso-error").textContent = cap(body?.error?.message || "Sign-in failed") + "."; $("sso-error").hidden = false; return; }
        token = body.token; try { sessionStorage.setItem("opcare-token", token); } catch (e) {}
        $("login").hidden = true; api("/api/me").then(start).catch(() => showLogin());
      });
      box.append(f);
    });
  }
  $("help-btn").addEventListener("click", () => window.OpcareDocs?.helpFor(window.opcareView === "docs" ? "live" : (window.opcareView || "live")));
  $("sso-find").addEventListener("click", ssoFind);
  $("sso-org").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); ssoFind(); } });
  try { const org = localStorage.getItem("opcare-org"); if (org) $("sso-org").value = org; } catch (e) {}

  initToken();
  ssoFromAddress().then((handled) => {
    if (handled) return;
    if (!token) showLogin(); else api("/api/me").then(start).catch(() => showLogin());
  });
})();
