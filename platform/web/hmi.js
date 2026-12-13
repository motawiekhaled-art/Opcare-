/* Opcare DAQ – Screens (roadmap 2.3): the list of screens, the viewer, faceplates, the phone list and the wall display.

   #screens                      the list
   #screen-<id>                  a screen; #screen-<id>~<asset> a screen made for a template, for one asset
   #screen-edit-<id> / #screen-new   the editor (hmi-editor.js)
   #wall-<id>,<id>…~<seconds>    wall display: full screen, no menus, cycling through the screens

   The viewer draws the screen as SVG scaled to the window (PC, tablet, wall). On a phone or an upright tablet it
   shows the same screen as a list: each piece of equipment and value in reading order, with its state and alarms. Live
   values arrive on the platform's event stream and are applied in batches; only the elements whose tags changed are
   redrawn. Clicking equipment opens its faceplate: values, alarms (acknowledge there), a trend, the asset. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const L = () => window.OpcareI18n || {t: (s) => s, pick: (o, k) => o?.[k], rtl: false};
  const SYM = () => window.OpcareSymbols;
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === "class") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (k === "value") e.value = v;
      else e.setAttribute(k, v === true ? "" : v);
    });
    kids.flat(Infinity).forEach((c) => { if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const PR = {critical: 1, high: 2, medium: 3, low: 4};
  const enc = encodeURIComponent;
  const SVGNS = "http://www.w3.org/2000/svg";

  const st = {screens: null, view: null, wall: null};

  // ------------------------------------------------------------------ routing
  async function route(hash) {
    stopView();
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }
    if (hash.startsWith("#screen-edit-") || hash === "#screen-new") {
      if (!window.OpcareHMIEditor) { toast("The screen editor did not load.", "error"); return; }
      return window.OpcareHMIEditor.open($("view-screens"), hash === "#screen-new" ? null : decodeURIComponent(hash.slice(13)));
    }
    if (hash.startsWith("#wall")) return openWall(hash);
    if (hash.startsWith("#screen-")) {
      const [id, asset] = decodeURIComponent(hash.slice(8)).split("~");
      return openScreen($("view-screens"), id, asset || null);
    }
    return openList();
  }

  // ------------------------------------------------------------------ list
  async function openList() {
    const root = $("view-screens");
    const r = await api("/api/screens");
    if (!r.ok) throw new Error(msg(r));
    st.screens = r.data.screens.sort((a, b) => (a.order - b.order) || a.name.localeCompare(b.name));
    const folders = [...new Set(st.screens.map((s) => s.folder || ""))].sort();
    const name = (s) => L().pick(s, "name");
    root.replaceChildren(
      h("div", {class: "page-head"},
        h("div", {}, h("h1", {}, "Screens"), h("p", {class: "muted"}, "Plant graphics and dashboards. Grey is normal; colour means an alarm.")),
        h("div", {class: "actions"},
          st.screens.length ? h("button", {type: "button", class: "btn", id: "wall-open", onclick: () => wallDialog(root)}, "Wall display…") : null,
          can("engineer") ? h("a", {class: "btn primary", href: "#screen-new", id: "screen-new"}, "New screen") : null)),
      ...(st.screens.length ? folders.map((f) => h("section", {class: "panel screen-folder"},
        f ? h("h2", {translate: "no"}, L().pick(st.screens.find((s) => (s.folder || "") === f), "folder") || f) : null,
        h("div", {class: "screen-cards"}, st.screens.filter((s) => (s.folder || "") === f).map((s) => h("div", {class: "screen-card", "data-screen": s.screen_id},
          h("a", {class: "screen-open", href: `#screen-${enc(s.screen_id)}`}, h("b", {translate: "no"}, name(s)), s.home ? h("span", {class: "chip"}, "home") : null),
          s.template ? h("div", {class: "muted small"}, h("span", {}, "for every"), " ", h("span", {translate: "no"}, s.template)) : null,
          s.description ? h("div", {class: "small", translate: "no"}, s.description) : null,
          can("engineer") ? h("a", {class: "small", href: `#screen-edit-${enc(s.screen_id)}`, "data-edit": s.screen_id}, "Edit") : null)))))
        : [h("div", {class: "panel"}, h("p", {class: "muted"}, can("engineer") ? "No screens yet. Make the first one with New screen." : "No screens yet."))]));
  }
  function wallDialog(root) {
    const box = h("div", {class: "confirm", id: "wall-form"},
      h("h3", {}, "Wall display"),
      h("p", {class: "muted small"}, "Full screen, no menus, cycling through the screens you tick. Sign in on the wall PC with a viewer account."),
      h("div", {class: "people-pick"}, st.screens.filter((s) => !s.template).map((s) => h("label", {class: "check"}, h("input", {type: "checkbox", value: s.screen_id, checked: s.home ? true : undefined}), " ", h("span", {translate: "no"}, L().pick(s, "name"))))),
      h("label", {class: "field inline"}, h("span", {}, "Next screen every (s)"), h("input", {type: "number", id: "wall-every", min: 5, max: 3600, value: 30})),
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => box.remove()}, "Cancel"),
        h("button", {type: "button", class: "btn primary", id: "wall-go", onclick: () => {
          const ids = [...box.querySelectorAll("input[type=checkbox]:checked")].map((x) => x.value);
          if (!ids.length) { toast("Tick at least one screen.", "error"); return; }
          location.hash = `#wall-${ids.map(enc).join(",")}~${Math.max(5, Number($("wall-every").value) || 30)}`;
        }}, "Start")));
    root.querySelector(".page-head").after(box);
  }

  // ------------------------------------------------------------------ viewer
  function stopView() {
    const v = st.view;
    if (!v) return;
    window.removeEventListener("opcare:values", v.onValues);
    window.removeEventListener("opcare:alarm", v.onAlarm);
    window.removeEventListener("resize", v.onResize);
    clearInterval(v.trendTimer); clearInterval(v.clockTimer); clearTimeout(v.wallTimer);
    st.view = null;
  }
  async function loadScreen(id, asset) {
    const [s, d, a] = await Promise.all([api(`/api/screens/${enc(id)}`), api(`/api/screens/${enc(id)}/data${asset ? `?asset=${enc(asset)}` : ""}`), api("/api/alarms?limit=5000")]);
    if (!s.ok) throw new Error(msg(s));
    return {doc: s.data, data: d.ok ? d.data : {roles: {}, values: {}, assets: {}}, alarms: a.ok ? a.data.alarms : []};
  }
  // The list where a drawing would be too small to read: phones, and tablets held upright (a 1920-wide screen at
  // half size puts 14 px captions at 7 px). The List / Graphic button overrides it for the session.
  function wantList(v) {
    if (v.wall) return false;
    let pref = null;
    try { pref = sessionStorage.getItem("opcare-hmi-list"); } catch (e) { /* storage off */ }
    if (pref === "1" || pref === "0") return pref === "1";
    const w = window.innerWidth, hgt = window.innerHeight;
    return w < 900 || (w < 1200 && hgt > w);
  }
  async function openScreen(root, id, asset, opts = {}) {
    const {doc, data, alarms} = await loadScreen(id, asset);
    const v = {id, asset, doc, roles: data.roles || {}, values: data.values || {}, assets: data.assets || {}, alarms: new Map(alarms.map((a) => [a.alarm_id, a])),
      byTag: new Map(), dirty: new Set(), trends: {}, list: false, root, wall: !!opts.wall, zoom: 1};
    v.list = wantList(v);
    // which elements show which tags
    doc.elements.forEach((e) => Object.values(e.bind || {}).forEach((src) => {
      const t = src.tag || v.roles[src.role];
      if (t) { if (!v.byTag.has(t)) v.byTag.set(t, []); v.byTag.get(t).push(e.id); }
    }));
    st.view = v;
    if (!opts.wall && st.lastScreen !== `${id}~${asset || ""}`) window.scrollTo(0, 0);   // a new screen starts at its top
    st.lastScreen = `${id}~${asset || ""}`;
    render(v);
    v.onValues = (ev) => {
      let any = false;
      for (const x of ev.detail) {
        const ids = v.byTag.get(x.t);
        if (!ids) continue;
        const old = v.values[x.t];
        if (old && old.ts && x.ts < old.ts) continue;
        v.values[x.t] = {...(old || {}), v: x.v, q: x.q, ts: x.ts};
        ids.forEach((i) => v.dirty.add(i));
        for (const k of Object.keys(v.trends)) if (v.trends[k].tag === x.t && typeof x.v === "number") v.trends[k].pts.push([Date.parse(x.ts), x.v]);
        any = true;
      }
      if (any) schedule(v);
    };
    v.onAlarm = (ev) => {
      const m = ev.detail;
      if (m.normal) v.alarms.delete(m.alarm_id); else if (m.alarm) v.alarms.set(m.alarm.alarm_id, m.alarm);
      doc.elements.forEach((e) => { if (alarmFor(v, e) !== e._alarmKey || e.type === "alarms" || e.type === "button" || e.type === "frame") v.dirty.add(e.id); });
      schedule(v);
      if (v.faceplate) v.faceplate.refresh();
    };
    v.onResize = () => { const want = wantList(v); if (want !== v.list) { v.list = want; render(v); } };
    window.addEventListener("opcare:values", v.onValues);
    window.addEventListener("opcare:alarm", v.onAlarm);
    window.addEventListener("resize", v.onResize);
    loadTrends(v);
    v.trendTimer = setInterval(() => loadTrends(v), 60000);
    if (doc.elements.some((e) => e.type === "clock" || e.type === "trend")) v.clockTimer = setInterval(() => { doc.elements.forEach((e) => { if (e.type === "clock" || e.type === "trend") v.dirty.add(e.id); }); schedule(v); }, 15000);
    return v;
  }
  function schedule(v) {
    if (v.pending) return;
    v.pending = true;
    setTimeout(() => requestAnimationFrame(() => { v.pending = false; if (st.view !== v) return; flush(v); }), 250);
  }
  function flush(v) {
    if (v.list) { renderList(v); v.dirty.clear(); return; }
    v.dirty.forEach((id) => {
      const e = v.doc.elements.find((x) => x.id === id), g = v.svg?.querySelector(`[data-el="${CSS.escape(id)}"]`);
      if (e && g) g.innerHTML = inner(v, e);
    });
    v.dirty.clear();
  }

  // the state an element is drawn with
  function slotsOf(v, e) {
    const s = {}, q = {}, unit = {};
    for (const [slot, src] of Object.entries(e.bind || {})) {
      const t = src.tag || v.roles[src.role], x = t ? v.values[t] : null;
      s[slot] = x ? x.v : undefined; q[slot] = x ? x.q : (t ? 0 : undefined); unit[slot] = x?.unit;
    }
    return {s, q, unit};
  }
  function boundTags(v, e) { return Object.values(e.bind || {}).map((src) => src.tag || v.roles[src.role]).filter(Boolean); }
  function alarmsOf(v, e) {
    const tags = new Set(boundTags(v, e)), out = [];
    const asset = e.asset || (e.props?.asset) || null, areas = e.props?.area ? String(e.props.area).split("|") : null;
    const linkAsset = e.link?.asset || null;
    v.alarms.forEach((a) => {
      if (a.shelved) return;
      if (tags.has(a.tag_id) || (asset && a.asset_id && (a.asset_id === asset || a.asset_id.startsWith(asset + "."))) || (areas && areas.includes(a.area))
        || (linkAsset && a.asset_id && (a.asset_id === linkAsset || a.asset_id.startsWith(linkAsset + ".")))) out.push(a);
    });
    return out.sort((x, y) => (PR[x.priority] - PR[y.priority]) || (x.acked - y.acked));
  }
  function alarmFor(v, e) {
    const a = alarmsOf(v, e)[0];
    return a ? `${a.priority}:${a.acked}` : "";
  }
  function ctx(v, e) {
    const {s, q, unit} = slotsOf(v, e), list = alarmsOf(v, e), top = list[0];
    e._alarmKey = top ? `${top.priority}:${top.acked}` : "";
    const c = {w: e.w, h: e.h, s, q, unit, p: e.props || {}, alarm: top ? {priority: top.priority, acked: top.acked} : null, label: L().pick(e, "label"),
      points: e.points ? e.points.map(([x, y]) => [x - e.x, y - e.y]) : null, rtl: L().rtl};
    if (e.type === "alarms") {
      const areas = e.props?.area ? String(e.props.area).split("|") : null, asset = e.props?.asset || (!areas && v.doc.template ? v.asset : null);
      c.alarms = [...v.alarms.values()].filter((a) => !a.shelved && (!areas || areas.includes(a.area)) && (!asset || a.asset_id === asset || (a.asset_id || "").startsWith(asset + ".")))
        .sort((x, y) => (x.acked - y.acked) || (PR[x.priority] - PR[y.priority]) || ((y.activated || "") > (x.activated || "") ? 1 : -1));
      c.alarm = null;
    }
    if (e.type === "trend") c.trend = {value: v.trends[e.id + ":value"]?.pts, value2: v.trends[e.id + ":value2"]?.pts};
    return c;
  }
  function inner(v, e) {
    const d = SYM().all[e.type];
    if (!d) return "";
    let g;
    try { g = d.draw(ctx(v, e)); } catch (err) { g = `<rect width="${e.w}" height="${e.h}" fill="none" stroke="#C8102E" stroke-dasharray="4 2"/>`; }
    if (!d.widget && !d.line && e.label && e.props?.label_pos !== "none") {
      const above = e.props?.label_pos === "above";
      g += `<text x="${e.w / 2}" y="${above ? -8 : e.h + 16 + (["meter", "generator", "inverter"].includes(e.type) && Object.keys(e.bind || {}).length ? 16 : 0)}" text-anchor="middle" font-size="13" fill="#1F2933" class="hmi-label">${SYM().esc(L().pick(e, "label"))}</text>`;
    }
    return g;
  }
  function transform(e) {
    const d = SYM().all[e.type];
    if (d?.line) return `translate(${e.x} ${e.y})`;
    let t = `translate(${e.x} ${e.y})`;
    if (e.rot) t += ` rotate(${e.rot} ${e.w / 2} ${e.h / 2})`;
    if (e.flip) t += ` translate(${e.w} 0) scale(-1 1)`;
    return t;
  }
  function render(v) {
    const root = v.root, doc = v.doc;
    const title = L().pick(doc, "name") + (v.asset && v.assets[v.asset] ? ` · ${L().pick(v.assets[v.asset], "name")}` : "");
    const head = v.wall ? null : h("div", {class: "hmi-head"},
      h("div", {class: "hmi-title"}, h("a", {href: "#screens", class: "small"}, "Screens"), h("h1", {translate: "no", id: "hmi-title"}, title)),
      h("div", {class: "actions"},
        doc.template ? assetPicker(v) : null,
        h("button", {type: "button", class: "btn ghost", id: "hmi-view-toggle", "aria-pressed": String(v.list), onclick: () => {
          v.list = !v.list; try { sessionStorage.setItem("opcare-hmi-list", v.list ? "1" : "0"); } catch (e) { /* */ } render(v); }}, v.list ? "Graphic" : "List"),
        v.list ? null : [h("button", {type: "button", class: "btn ghost", "aria-label": "Zoom out", onclick: () => zoom(v, 1 / 1.25)}, "−"),
          h("button", {type: "button", class: "btn ghost", "aria-label": "Fit", onclick: () => zoom(v, 0)}, "Fit"),
          h("button", {type: "button", class: "btn ghost", "aria-label": "Zoom in", onclick: () => zoom(v, 1.25)}, "+")],
        can("engineer") ? h("a", {class: "btn ghost", href: `#screen-edit-${enc(v.id)}`, id: "hmi-edit"}, "Edit") : null));
    if (v.list) {
      root.replaceChildren(...[head, h("div", {class: "hmi-list", id: "hmi-list"})].filter(Boolean));
      renderList(v);
      return;
    }
    const svg = document.createElementNS(SVGNS, "svg");
    svg.setAttribute("viewBox", `0 0 ${doc.size.w} ${doc.size.h}`);
    svg.setAttribute("class", "hmi-svg");
    svg.setAttribute("id", "hmi-svg");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", title);
    svg.setAttribute("translate", "no");
    svg.style.background = doc.background || SYM().C.bg;
    let markup = "";
    for (const e of doc.elements) {
      const d = SYM().all[e.type];
      const click = e.link || Object.keys(e.bind || {}).length || e.asset ? " hmi-click" : "";
      markup += `<g data-el="${SYM().esc(e.id)}" data-type="${e.type}"${e.asset ? ` data-asset="${SYM().esc(e.asset)}"` : ""} class="hmi-el${click}" transform="${transform(e)}"${click ? ' tabindex="0"' : ""}>${inner(v, e)}</g>`;
      if (!d) continue;
    }
    svg.innerHTML = markup;
    svg.addEventListener("click", (ev) => { const g = ev.target.closest("[data-el]"); if (g) activate(v, g.dataset.el); });
    svg.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { const g = ev.target.closest("[data-el]"); if (g) { ev.preventDefault(); activate(v, g.dataset.el); } } });
    const wrap = h("div", {class: "hmi-wrap", id: "hmi-wrap"});
    wrap.append(svg);
    v.svg = svg;
    root.replaceChildren(...[head, wrap].filter(Boolean));
    zoom(v, v.zoom === 1 ? 0 : 1);
  }
  function zoom(v, f) {
    if (!v.svg) return;
    v.zoom = f === 0 ? 1 : Math.max(0.5, Math.min(6, v.zoom * f));
    v.svg.style.width = `${v.zoom * 100}%`;
  }
  function assetPicker(v) {
    const sel = h("select", {id: "hmi-asset", "aria-label": "Asset", translate: "no", onchange: (e) => { location.hash = `#screen-${enc(v.id)}~${enc(e.target.value)}`; }},
      h("option", {value: ""}, "—"));
    api("/api/assets").then((r) => {
      if (!r.ok) return;
      r.data.assets.filter((a) => a.template === v.doc.template).forEach((a) => sel.append(h("option", {value: a.asset_id, selected: a.asset_id === v.asset ? true : undefined}, a.name)));
    });
    return sel;
  }
  function activate(v, id) {
    const e = v.doc.elements.find((x) => x.id === id);
    if (!e) return;
    if (e.link) {
      if (e.link.screen) location.hash = `#screen-${enc(e.link.screen)}${e.link.asset ? "~" + enc(e.link.asset) : ""}`;
      else if (e.link.page) location.hash = `#${e.link.page}`;
      else if (e.link.asset) location.hash = `#asset-${enc(e.link.asset)}`;
      return;
    }
    if (Object.keys(e.bind || {}).length || e.asset) faceplate(v, e);
  }

  // ------------------------------------------------------------------ faceplate
  async function faceplate(v, e) {
    closeFaceplate(v);
    const d = SYM().all[e.type], asset = e.asset || v.asset, name = (asset && v.assets[asset] && L().pick(v.assets[asset], "name")) || L().pick(e, "label") || L().pick(d, "name");
    const box = h("div", {class: "faceplate", id: "faceplate", role: "dialog", "aria-modal": "false", "aria-label": name});
    const body = h("div", {class: "fp-body"});
    const trendBox = h("div", {class: "fp-trend"});
    const close = h("button", {type: "button", class: "btn ghost small", id: "fp-close", "aria-label": "Close", onclick: () => closeFaceplate(v)}, "×");
    box.append(h("div", {class: "fp-head"}, h("div", {}, h("b", {translate: "no"}, name), h("div", {class: "muted small"}, L().pick(d, "name"))), close), body, trendBox);
    let lastSig = null;
    function refresh() {
      const {s, q, unit} = slotsOf(v, e);
      const rows = Object.entries(e.bind || {}).map(([slot, src]) => {
        const t = src.tag || v.roles[src.role], x = t ? v.values[t] : null, isBad = q[slot] !== undefined && q[slot] < 64;
        return h("tr", {"data-slot": slot}, h("th", {scope: "row"}, slotText(slot)),
          h("td", {class: "num", translate: "no"}, isBad ? "?" : stateText(slot, s[slot], e.props?.decimals), unit[slot] ? h("span", {class: "unit"}, unit[slot]) : null,
            isBad ? h("div", {class: "muted small"}, L().t("Bad quality")) : null),
          h("td", {class: "muted small mono", translate: "no"}, t || "—", x?.ts ? h("div", {}, new Date(x.ts).toLocaleTimeString(L().locale)) : null),
          h("td", {}, t ? h("button", {type: "button", class: "btn ghost small", "data-trend": t, onclick: () => showTrend(t, slotText(slot))}, "Trend") : null));
      });
      const al = alarmsOf(v, e);
      // Values change every second; the alarm list only when an alarm comes, goes or is acknowledged. Rebuilding it
      // on every value would wipe a shelve form while someone is typing the reason.
      const sig = al.map((a) => `${a.alarm_id}:${a.acked}:${a.priority}`).join("|");
      const table = h("table", {class: "grid compact fp-values"}, h("tbody", {}, rows));
      if (sig === lastSig && body.firstChild) { body.firstChild.replaceWith(table); return; }
      lastSig = sig;
      body.replaceChildren(
        table,
        h("h3", {}, al.length ? `${L().t("Alarms")} · ${al.length}` : L().t("No alarms")),
        !al.length ? "" : h("ul", {class: "fp-alarms"}, al.map((a) => h("li", {"data-alarm": a.alarm_id},
          h("span", {class: `prio p-${a.priority}`}, a.priority), " ", h("span", {translate: "no"}, L().pick(a, "message")),
          h("span", {class: "muted small"}, ` · ${a.acked ? L().t("Acknowledged") : L().t("Unacknowledged")}`),
          can("operator") && !a.acked ? h("button", {type: "button", class: "btn small", "data-fp-ack": a.alarm_id, onclick: async () => {
            const r = await api("/api/alarms-ack", "POST", {ids: [a.alarm_id]});
            if (!r.ok) toast(msg(r), "error"); else toast(L().t("{n} alarm(s) acknowledged.", {n: r.data.acknowledged}));
          }}, "Ack") : null,
          can("operator") ? h("button", {type: "button", class: "btn ghost small", "data-fp-shelve": a.alarm_id, onclick: (ev) => shelveForm(ev.target, a)}, "Shelve…") : null))),
        asset ? h("p", {}, h("a", {href: `#asset-${enc(asset)}`}, "Open the asset")) : "");
    }
    async function showTrend(tag, title) {
      trendBox.replaceChildren(h("p", {class: "muted small"}, "Loading…"));
      const r = await api(`/api/history?tags=${enc(tag)}&minutes=1440&max_points=240&agg=avg`);
      const pts = (r.data?.series?.[0]?.points || []).map((p) => [Date.parse(p.t), typeof p.avg === "number" ? p.avg : p.v]).filter((p) => typeof p[1] === "number");
      const c = {w: 420, h: 170, s: {}, q: {}, p: {minutes: 1440}, label: `${title} · 24 h`, trend: {value: pts}, rtl: L().rtl};
      const svg = document.createElementNS(SVGNS, "svg");
      svg.setAttribute("viewBox", "0 0 420 170"); svg.setAttribute("class", "fp-trend-svg"); svg.setAttribute("id", "fp-trend-svg");
      svg.innerHTML = SYM().widgets.trend.draw(c);
      trendBox.replaceChildren(svg, pts.length < 2 ? h("p", {class: "muted small"}, "Not enough history yet.") : "");
    }
    refresh();
    v.faceplate = {box, refresh};
    v.root.append(box);
    close.focus();
  }
  function shelveForm(btn, a) {
    const li = btn.closest("li");
    if (li.querySelector(".fp-shelve")) return;
    const minutes = h("select", {class: "fp-shelve-min", "aria-label": "For"}, [[60, "1 hour"], [240, "4 hours"], [480, "8 hours"], [1440, "1 day"]]
      .filter(([m]) => a.priority !== "critical" || m <= 480).map(([m, t]) => h("option", {value: m}, t)));
    const reason = h("input", {class: "fp-shelve-reason", placeholder: L().t("Reason"), "aria-label": "Reason", required: true});
    const form = h("form", {class: "fp-shelve", onsubmit: async (ev) => {
      ev.preventDefault();
      const r = await api(`/api/alarms/${enc(a.alarm_id)}/shelve`, "POST", {minutes: Number(minutes.value), reason: reason.value});
      if (!r.ok) { toast(msg(r), "error"); return; }
      toast(L().t("Shelved for {n} min.", {n: minutes.value}));
    }}, minutes, reason, h("button", {type: "submit", class: "btn small", "data-fp-shelve-go": a.alarm_id}, "Shelve"));
    li.append(form);
    reason.focus();
  }
  function closeFaceplate(v) { if (v.faceplate) { v.faceplate.box.remove(); v.faceplate = null; } }
  const SLOT_TEXT = {running: "Running", fault: "Fault", speed: "Speed", open: "Open", closed: "Closed", position: "Position", level: "Level",
    high: "High level", low: "Low level", flowing: "Flowing", value: "Value", value2: "Second value", tripped: "Tripped", load: "Load", temperature: "Temperature",
    power: "Power", live: "Live", soc: "State of charge", charging: "Charging", floor: "Floor", fire: "Fire", forced: "Forced", online: "Online",
    recording: "Recording", alarm: "Alarm", tamper: "Tamper", on: "On", leak: "Leak", fill: "Fill"};
  const slotText = (s) => L().t(SLOT_TEXT[s] || s);
  function stateText(slot, v, d) {
    if (v === undefined || v === null) return "—";
    if (typeof v === "boolean") return L().t(v ? "Yes" : "No");
    if (typeof v === "string") return L().t(v);
    return SYM().fmt(v, d);
  }

  // ------------------------------------------------------------------ phone: the screen as a list
  function renderList(v) {
    const box = $("hmi-list");
    if (!box) return;
    // Static drawing (pipes, check valves, captions) says nothing in a list: keep what shows data or leads somewhere.
    const says = (e) => e.type === "frame" || e.type === "alarms" || e.type === "button" || e.asset || Object.keys(e.bind || {}).length;
    const els = v.doc.elements.filter((e) => e.type !== "text" && e.type !== "clock" && says(e))
      .sort((a, b) => (Math.round(a.y / 40) - Math.round(b.y / 40)) || a.x - b.x);    // drawing order: P-1 before P-2 in both languages
    const frames = els.filter((e) => e.type === "frame");
    const inside = (e, f) => e !== f && e.x >= f.x && e.y >= f.y && e.x + e.w <= f.x + f.w && e.y + e.h <= f.y + f.h;
    const groups = frames.map((f) => ({f, items: els.filter((e) => e.type !== "frame" && inside(e, f))}));
    const loose = els.filter((e) => e.type !== "frame" && !frames.some((f) => inside(e, f)));
    const row = (e) => {
      const d = SYM().all[e.type], {s, q, unit} = slotsOf(v, e), al = alarmsOf(v, e), top = al[0];
      const stateOf = () => { const x = s.value, k = x === true ? "true" : x === false ? "false" : String(x); const m = (e.props?.states || []).find((y) => String(y.value) === k); return m ? L().pick(m, "text") : ""; };
      const label = L().pick(e, "label") || (e.asset && v.assets[e.asset] && L().pick(v.assets[e.asset], "name")) || nearLabel(v, e) || (e.type === "state" && stateOf()) || (d?.widget && boundTags(v, e)[0]) || L().pick(d, "name");
      let status;
      if (e.type === "alarms") return h("div", {class: "hmi-row alarms-row"}, h("b", {}, label), h("ul", {class: "fp-alarms"}, ctx(v, e).alarms.slice(0, 10).map((a) => {
        // tapping an alarm opens the faceplate of what raised it, when that is on this screen (people tap the alarm first)
        const own = v.doc.elements.find((x) => x.type !== "alarms" && (a.asset_id && x.asset === a.asset_id || boundTags(v, x).includes(a.tag_id)));
        return h("li", own ? {class: "tap", role: "button", tabindex: "0", "data-alarm-el": own.id, onclick: () => activate(v, own.id)} : {},
          h("span", {class: `prio p-${a.priority}`}, a.priority), " ", h("span", {translate: "no"}, L().pick(a, "message")));
      })));
      if (e.type === "button") return h("a", {class: "hmi-row hmi-nav", href: e.link?.screen ? `#screen-${enc(e.link.screen)}${e.link.asset ? "~" + enc(e.link.asset) : ""}` : e.link?.page ? `#${e.link.page}` : "#screens"},
        h("span", {translate: "no"}, label), top ? h("span", {class: `prio p-${top.priority}`}, top.priority) : null, h("span", {"aria-hidden": "true"}, L().rtl ? "‹" : "›"));
      const parts = Object.keys(e.bind || {}).map((slot) => {
        const isBad = q[slot] !== undefined && q[slot] < 64;
        if (isBad) return `${slotText(slot)}: ${L().t("no reading")}`;
        if (e.type === "state") return label === stateOf() ? "" : stateOf() || stateText(slot, s[slot]);
        const name = slot === "open" && typeof s[slot] === "string" ? L().t("State") : slotText(slot);
        return `${name}: ${stateText(slot, s[slot], e.props?.decimals)}${unit[slot] && typeof s[slot] === "number" ? " " + unit[slot] : ""}`;
      }).filter(Boolean);
      status = parts.join(" · ") || "";
      return h("button", {type: "button", class: `hmi-row${top ? " p-" + top.priority : ""}`, "data-el": e.id, onclick: () => activate(v, e.id)},
        h("span", {class: "hmi-row-icon", "aria-hidden": "true"}, iconSvg(v, e)),
        h("span", {class: "hmi-row-text"}, h("b", {translate: "no"}, label), h("span", {class: "muted small", translate: "no"}, status)),
        top ? h("span", {class: `prio p-${top.priority}${top.acked ? "" : " hmi-blink"}`}, top.priority) : null);
    };
    // Long groups (fifty villas) go last, so the figures and links around them are not buried under a long scroll.
    const section = (g) => h("section", {class: "hmi-group"}, h("h2", {translate: "no"}, L().pick(g.f, "label") || ""), g.items.map(row));
    const used = groups.filter((g) => g.items.length), BIG = 20;
    box.replaceChildren(...used.filter((g) => g.items.length <= BIG).map(section),
      loose.length ? h("section", {class: "hmi-group"}, loose.map(row)) : "", ...used.filter((g) => g.items.length > BIG).map(section));
    if (v.faceplate) v.faceplate.refresh();
  }
  // A value box on a drawing is labelled by the caption to its left ("Visitors inside"), and in a group of figures by the
  // button above them ("Neighbourhood C"). The list has no "beside", so it borrows both.
  function nearLabel(v, e) {
    const cy = e.y + e.h / 2;
    let best = null, gap = 60;
    for (const t of v.doc.elements) {
      if (t.type !== "text" || Math.abs(t.y + t.h / 2 - cy) > Math.max(e.h, t.h) / 2 + 4) continue;
      const d = t.x + t.w <= e.x ? e.x - (t.x + t.w) : Infinity;      // a caption reads before its value: on its left
      if (d < gap) { best = t; gap = d; }
    }
    if (!best) return "";
    const head = v.doc.elements.filter((b) => b.type === "button" && b.y + b.h <= e.y && e.y - (b.y + b.h) < 160 && b.x < e.x + e.w && b.x + b.w > best.x)
      .sort((a, b) => b.y - a.y)[0];
    return head ? `${L().pick(head, "label")} · ${L().pick(best, "label")}` : L().pick(best, "label");
  }
  function iconSvg(v, e) {
    const d = SYM().all[e.type];
    const svg = document.createElementNS(SVGNS, "svg");
    const W = d?.widget ? 40 : e.w, H = d?.widget ? 40 : e.h;
    svg.setAttribute("viewBox", `-6 -6 ${W + 12} ${H + 12}`); svg.setAttribute("width", "36"); svg.setAttribute("height", "36");
    if (d && !d.widget && !d.line) { const c = ctx(v, e); c.alarm = null; svg.innerHTML = d.draw(c); }
    return svg;
  }

  // ------------------------------------------------------------------ trends
  async function loadTrends(v) {
    const els = v.doc.elements.filter((e) => e.type === "trend");
    for (const e of els) {
      for (const slot of ["value", "value2"]) {
        const src = e.bind?.[slot]; const t = src ? (src.tag || v.roles[src.role]) : null;
        if (!t) continue;
        const minutes = e.props?.minutes || 60;
        const r = await api(`/api/history?tags=${enc(t)}&minutes=${minutes}&max_points=300&agg=avg`);
        const pts = (r.data?.series?.[0]?.points || []).map((p) => [Date.parse(p.t), typeof p.avg === "number" ? p.avg : p.v]).filter((p) => typeof p[1] === "number");
        v.trends[`${e.id}:${slot}`] = {tag: t, pts};
      }
      v.dirty.add(e.id);
    }
    if (els.length) schedule(v);
  }

  // ------------------------------------------------------------------ wall display
  async function openWall(hash) {
    const m = decodeURIComponent(hash.slice(6)).split("~"), ids = m[0].split(",").filter(Boolean), every = Math.max(5, Number(m[1]) || 30) * 1000;
    const root = $("view-screens");
    let i = 0;
    const clock = h("div", {class: "wall-bar"}, h("span", {id: "wall-clock"}), h("span", {id: "wall-name", translate: "no"}),
      h("button", {type: "button", class: "btn ghost small", id: "wall-full", onclick: () => document.documentElement.requestFullscreen?.()}, "Full screen"),
      h("a", {class: "btn ghost small", href: "#screens", id: "wall-exit"}, "Exit"));
    async function show() {
      if (!location.hash.startsWith("#wall")) return;
      const holder = h("div", {class: "wall-screen"});
      try {
        const v = await openScreen(holder, ids[i % ids.length], null, {wall: true});
        root.replaceChildren(clock, holder);
        $("wall-name").textContent = L().pick(v.doc, "name");
        $("wall-clock").textContent = new Date().toLocaleTimeString(L().locale, {hour: "2-digit", minute: "2-digit"});
        if (ids.length > 1) v.wallTimer = setTimeout(() => { stopView(); i++; show(); }, every);
        else v.wallTimer = setTimeout(() => { if (st.view === v) { stopView(); show(); } }, 10 * 60000);     // reload now and then
      } catch (e) {
        root.replaceChildren(clock, h("p", {class: "muted"}, e.message));
        setTimeout(show, every);
      }
    }
    await show();
  }

  window.addEventListener("hashchange", () => { if (!/^#(screens|screen-|wall)/.test(location.hash)) stopView(); });
  // signing in without a page in mind: the home screen, when there is one
  window.addEventListener("opcare:signed-in", async () => {
    if (location.hash && location.hash !== "#") return;
    const r = await api("/api/screens");
    const home = r.ok && r.data.screens.find((s) => s.home && !s.template);
    if (home && (!location.hash || location.hash === "#")) location.hash = `#screen-${enc(home.screen_id)}`;
  });
  window.OpcareHMI = {route, openScreen, stopView, api, h, toast, can, slotText};
})();
