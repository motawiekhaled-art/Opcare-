/* Opcare DAQ – source configuration screens (Opcare GUI design: source type → protocol → connection → tags).
   Views: #sources (list), #new-source, #edit-<source id>. Plain JavaScript, no build step.
   Hashes are plain names (no "#/path") so the page also works where only simple fragments are kept. */
(() => {
  "use strict";

  // ------------------------------------------------------------------ constants
  const ICONS = {   // same drawings as the Opcare design canvas
    plc: "M5 4h14v16H5z M9 8h6 M9 12h6 M9 16h2 M2 8h3 M2 16h3 M19 8h3 M19 16h3",
    iot: "M11.5 13a.5.5 0 1 0 1 0 .5.5 0 1 0-1 0 M8.5 9.5a5 5 0 0 1 7 0 M5.5 6.5a9 9 0 0 1 13 0 M12 14v7 M9 21h6",
    energy: "M13 2 4 14h7l-1 8 9-12h-7z",
    bms: "M4 21V5l8-3v19 M12 9h8v12 M2 21h20 M7 8h2 M7 12h2 M7 16h2 M15 13h2 M15 17h2",
    med: "M3 12h4l2-5 3 10 2-5h7 M17 3v5 M14.5 5.5h5",
    db: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6 M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
    api: "M8 8l-5 4 5 4 M16 8l5 4-5 4 M14 4l-4 16",
    file: "M14 3H6v18h12V7z M14 3v4h4 M9 13h6 M9 17h6",
    cam: "M3 7h12v10H3z M15 10l6-3v10l-6-3 M7 11h.01",
    meter: "M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z M12 12l4-4 M7 16h10 M12 6v1 M6 12h1 M17 12h1",
    it: "M3 4h18v6H3z M3 14h18v6H3z M7 7h.01 M7 17h.01 M11 7h6 M11 17h6",
    dc: "M4 3h16v6H4z M4 15h16v6H4z M7 6h.01 M7 18h.01 M11 6h6 M11 18h6",
    transport: "M9 2h6v12H9z M12 5h.01 M12 8h.01 M12 11h.01 M12 14v8 M4 22h16",
  };
  const STATUS_LABEL = {available: "Available", specified: "In development", planned: "Planned"};
  const STATE_LABEL = {running: "Running", degraded: "Degraded", error: "Error", offline: "Offline", connecting: "Connecting",
    waiting_config: "Disabled", starting: "Starting", stopping: "Stopped", unknown: "No status"};
  const REG_ENC = ["float32", "uint16", "int16", "uint32", "int32", "float64", "uint64", "int64", "bit", "string"];
  const ENC_BY_TABLE = {holding_register: REG_ENC, input_register: REG_ENC, coil: ["bool"], discrete_input: ["bool"]};
  const TABLE_LABEL = {holding_register: "Holding register", input_register: "Input register", coil: "Coil", discrete_input: "Discrete input"};
  const dataTypeFor = (enc) => enc === "bool" || enc === "bit" ? "bool" : enc === "string" ? "string" : enc.startsWith("float") ? "float" : "int";
  const slug = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 63);
  const ID_RE = /^[a-z0-9][a-z0-9-]{0,62}$/, TAG_RE = /^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*$/;
  const STEPS = ["Source & protocol", "Connection", "Tags", "Review & save"];

  // ------------------------------------------------------------------ helpers
  const $ = (id) => document.getElementById(id);
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === "class") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (k === "value") e.value = v;
      else e.setAttribute(k, v === true ? "" : v);
    });
    kids.flat().forEach((c) => { if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  function icon(id, size = 20) {
    const NS = "http://www.w3.org/2000/svg", s = document.createElementNS(NS, "svg"), p = document.createElementNS(NS, "path");
    [["width", size], ["height", size], ["viewBox", "0 0 24 24"], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "1.8"],
      ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"]].forEach(([k, v]) => s.setAttribute(k, v));
    p.setAttribute("d", ICONS[id] || ICONS.plc); s.append(p); return s;
  }
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = res.status === 204 ? null : await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  function toast(msg, kind = "ok") {
    const t = $("toast"); t.textContent = msg; t.dataset.kind = kind; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 5000);
  }
  const reloadLive = () => window.dispatchEvent(new Event("opcare:reload"));
  const errText = (r) => r.data?.error ? `${r.data.error.message}${r.data.error.details ? ": " + [].concat(r.data.error.details).slice(0, 5).join("; ") : ""}` : `HTTP ${r.status}`;

  let catalog = null, me = null;
  async function ensureCatalog() {
    if (!catalog) { const r = await api("/api/catalog"); if (!r.ok) throw new Error(errText(r)); catalog = r.data; }
    if (!me) { const r = await api("/api/me"); me = r.ok ? r.data : {role: "viewer"}; }
    return catalog;
  }
  const can = (role) => ({viewer: 1, operator: 2, engineer: 3, admin: 4}[me?.role] || 0) >= ({viewer: 1, operator: 2, engineer: 3, admin: 4}[role]);

  // ------------------------------------------------------------------ router
  function route() {
    const hash = location.hash || "#live";
    const view = hash.startsWith("#portfolio") ? "portfolio" : hash.startsWith("#board") ? "board" : hash.startsWith("#drafts") ? "drafts" : hash.startsWith("#docs") ? "docs" : hash.startsWith("#training") ? "training" : hash.startsWith("#partners") ? "partners" : (hash === "#screens" || hash.startsWith("#screen-") || hash.startsWith("#wall")) ? "screens" : (hash === "#reports" || hash.startsWith("#report-") || hash === "#pilot-gate" || hash === "#acceptance-gate" || hash === "#launch-gate" || hash === "#phase9-gate") ? "reports" : hash.startsWith("#energy") ? "energy" : hash.startsWith("#maintenance") ? "maintenance" : hash.startsWith("#production") ? "production" : hash.startsWith("#control") ? "control" : (hash === "#sat" || hash.startsWith("#sat-") || hash.startsWith("#commissioning") || hash.startsWith("#gate8")) ? "sat" : (hash.startsWith("#insights") || hash.startsWith("#insight-")) ? "insights" : hash.startsWith("#assistant") ? "assistant" : (hash === "#alarms" || hash.startsWith("#alarms-")) ? "alarms" : hash === "#sources" ? "sources" : (hash === "#new-source" || hash.startsWith("#edit-")) ? "editor" : (hash === "#admin" || hash === "#support" || hash === "#updates" || hash === "#residents" || hash === "#logbook-areas") ? "admin"
      : (hash === "#assets" || hash.startsWith("#asset-") || hash === "#templates" || hash.startsWith("#template-") || hash === "#calcs" || hash.startsWith("#calc-") || hash === "#packs" || hash.startsWith("#tagmap")) ? "assets" : "live";
    $("view-live").hidden = view !== "live"; $("view-sources").hidden = view !== "sources"; $("view-editor").hidden = view !== "editor";
    $("view-admin").hidden = view !== "admin"; $("view-assets").hidden = view !== "assets"; $("view-alarms").hidden = view !== "alarms"; $("view-screens").hidden = view !== "screens";
    $("view-reports").hidden = view !== "reports"; $("view-energy").hidden = view !== "energy"; $("view-maintenance").hidden = view !== "maintenance"; $("view-production").hidden = view !== "production"; $("view-control").hidden = view !== "control"; $("view-sat").hidden = view !== "sat"; $("view-insights").hidden = view !== "insights"; $("view-assistant").hidden = view !== "assistant"; $("view-docs").hidden = view !== "docs"; $("view-training").hidden = view !== "training"; $("view-partners").hidden = view !== "partners"; $("view-portfolio").hidden = view !== "portfolio"; $("view-board").hidden = view !== "board"; $("view-drafts").hidden = view !== "drafts";
    document.body.classList.toggle("kiosk", hash.startsWith("#wall"));
    const tab = view === "editor" ? "sources" : view;
    [["tab-portfolio", "portfolio"], ["tab-board", "board"], ["tab-screens", "screens"], ["tab-live", "live"], ["tab-alarms", "alarms"], ["tab-reports", "reports"], ["tab-energy", "energy"], ["tab-maintenance", "maintenance"], ["tab-production", "production"], ["tab-control", "control"], ["tab-insights", "insights"], ["tab-assistant", "assistant"], ["tab-drafts", "drafts"], ["tab-sat", "sat"], ["tab-assets", "assets"], ["tab-sources", "sources"], ["tab-admin", "admin"], ["tab-training", "training"], ["tab-partners", "partners"]].forEach(([id, v]) => {
      $(id).classList.toggle("active", tab === v); $(id).setAttribute("aria-current", tab === v ? "page" : "false");
    });
    $("app-sub").textContent = {portfolio: "Portfolio", screens: "Screens", live: "Live values", alarms: "Alarms", reports: "Reports", energy: "Energy", maintenance: "Maintenance", production: "Production", control: "Control", insights: "Insights", assistant: "Assistant", drafts: "Drafts", sat: "Site acceptance", assets: "Asset model", sources: "Source configuration", editor: "Source configuration", admin: "Administration", docs: "Manuals", training: "Training", partners: "Partners"}[view];
    window.opcareView = view;
    if (view !== "screens") window.scrollTo(0, 0);        // a new page starts at its top (screens keep their place on a refresh)
    if (!token()) return;
    if (view === "portfolio") { window.OpcarePortfolio?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "board") { window.OpcareBoard?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "drafts") { window.OpcareDrafts?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "docs") { window.OpcareDocs?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "training") { window.OpcareTraining?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "partners") { window.OpcarePartners?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "screens") { window.OpcareHMI?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "reports") { window.OpcareReports?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "energy") { window.OpcareEnergy?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "maintenance") { window.OpcareMaintenance?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "production") { window.OpcareProduction?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "control") { window.OpcareControl?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "sat" && (hash.startsWith("#commissioning") || hash.startsWith("#gate8"))) { window.OpcareSiteKit?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "sat") { window.OpcareSat?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "insights") { window.OpcareInsights?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "assistant") { window.OpcareAssistant?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "alarms") { window.OpcareAlarms?.open(hash.startsWith("#alarms-") ? hash.slice(8) : "active").catch((e) => toast(e.message, "error")); return; }
    if (view === "admin" && hash === "#updates") { window.OpcareUpdates?.open().catch((e) => toast(e.message, "error")); return; }
    if (view === "admin" && hash === "#logbook-areas") { window.OpcareLogbookAreas?.open().catch((e) => toast(e.message, "error")); return; }
    if (view === "admin" && hash === "#residents") { window.OpcareResidents?.open().catch((e) => toast(e.message, "error")); return; }
    if (view === "admin" && hash === "#support") { window.OpcareSupport?.open().catch((e) => toast(e.message, "error")); return; }
    if (view === "admin") { window.OpcareAdmin?.open().catch((e) => toast(e.message, "error")); return; }
    if (view === "assets" && hash.startsWith("#tagmap")) { window.OpcareTagMap?.route(hash).catch((e) => toast(e.message, "error")); return; }
    if (view === "assets" && hash === "#packs") { window.OpcarePacks?.open().catch((e) => toast(e.message, "error")); return; }
    if (view === "assets" && (hash === "#calcs" || hash.startsWith("#calc-"))) { window.OpcareAssets?.openCalcs(hash.startsWith("#calc-") ? decodeURIComponent(hash.slice(6)) : null).catch((e) => toast(e.message, "error")); return; }
    if (view === "assets" && (hash === "#templates" || hash.startsWith("#template-"))) { window.OpcareAssets?.openTemplates(hash.startsWith("#template-") ? decodeURIComponent(hash.slice(10)) : null).catch((e) => toast(e.message, "error")); return; }
    if (view === "assets") { window.OpcareAssets?.open(hash.startsWith("#asset-") ? decodeURIComponent(hash.slice(7)) : null).catch((e) => toast(e.message, "error")); return; }
    if (view === "sources") renderList().catch((e) => toast(e.message, "error"));
    if (view === "editor") {
      const m = hash.match(/^#edit-(.+)$/);
      openEditor(m ? decodeURIComponent(m[1]) : null).catch((e) => toast(e.message, "error"));
    }
  }
  window.addEventListener("hashchange", route);

  // ------------------------------------------------------------------ sources list
  async function renderList() {
    await ensureCatalog();
    $("new-source").hidden = !can("engineer");
    const table = $("sources-table");
    const r = await api("/api/sources");
    if (!r.ok) { table.replaceChildren(h("caption", {class: "error"}, errText(r))); return; }
    const cfgs = await Promise.all(r.data.map((s) => api(`/api/sources/${encodeURIComponent(s.source_id)}`)));
    table.replaceChildren(h("thead", {}, h("tr", {}, ["Source", "Protocol", "Site", "State", "Devices", "Tags", "Revision", ""].map((c) => h("th", {scope: "col"}, c)))));
    const body = h("tbody");
    if (!r.data.length) body.append(h("tr", {}, h("td", {colspan: 8, class: "muted"}, "No sources yet. Create the first one with New source.")));
    r.data.forEach((s, i) => {
      const cfg = cfgs[i].data?.config || {};
      const proto = protoLabel(cfg) || s.type;
      const state = s.enabled ? s.state : "waiting_config";
      const actions = h("td", {class: "actions"});
      const row = h("tr", {"data-source": s.source_id},
        h("td", {}, h("div", {class: "src-name"}, s.name), h("div", {class: "src-id"}, s.source_id)),
        h("td", {}, proto), h("td", {}, s.site),
        h("td", {}, h("span", {class: `chip st-${state}`}, STATE_LABEL[state] || state)),
        h("td", {class: "num"}, (cfg.connection?.devices || cfg.connection?.senders || []).length), h("td", {class: "num"}, (cfg.points || []).length),
        h("td", {class: "num"}, s.revision, h("div", {class: "src-id"}, `by ${s.updated_by}`)), actions);
      if (can("engineer")) {
        actions.append(h("a", {class: "btn", href: `#edit-${encodeURIComponent(s.source_id)}`}, "Edit"),
          h("button", {type: "button", class: "btn", onclick: () => toggleEnabled(s.source_id)}, s.enabled ? "Disable" : "Enable"));
      }
      if (can("admin")) actions.append(h("button", {type: "button", class: "btn danger-ghost", onclick: () => confirmDelete(row, s)}, "Delete"));
      body.append(row);
    });
    table.append(body);
  }
  async function toggleEnabled(sid) {
    const r = await api(`/api/sources/${encodeURIComponent(sid)}`);
    if (!r.ok) return toast(errText(r), "error");
    const cfg = r.data.config; cfg.enabled = !cfg.enabled;
    const u = await api(`/api/sources/${encodeURIComponent(sid)}`, "PUT", cfg);
    toast(u.ok ? `${cfg.name} ${cfg.enabled ? "enabled" : "disabled"} (revision ${u.data.revision})` : errText(u), u.ok ? "ok" : "error");
    reloadLive(); renderList();
  }
  function confirmDelete(row, s) {
    const cell = row.lastChild;
    const keep = [...cell.childNodes];
    cell.replaceChildren(h("span", {class: "confirm"}, `Delete ${s.name}? Its configuration is removed and the connector stops; stored history stays.`),
      h("button", {type: "button", class: "btn danger", onclick: async () => {
        const r = await api(`/api/sources/${encodeURIComponent(s.source_id)}`, "DELETE");
        toast(r.status === 204 ? `${s.name} deleted` : errText(r), r.status === 204 ? "ok" : "error");
        reloadLive(); renderList();
      }}, "Delete"),
      h("button", {type: "button", class: "btn", onclick: () => cell.replaceChildren(...keep)}, "Cancel"));
  }

  // ------------------------------------------------------------------ editor state
  let st = null;   // {mode, step, typeId, protoIdx, cfg, sourceRunning, testResult, check, errors, secrets, browse}
  let storedSecrets = [];   // names of secrets already kept for the edge agent (values are never sent back)
  function blankConfig() {
    const demo = catalog.demo;
    return {site: demo?.site || "", source_id: "", name: "", type: null, enabled: true,
      connection: {transport: "tcp", host: "", port: 502, devices: [{id: "device-1", unit_id: 1, name: ""}]},
      acquisition: {default_scan_ms: 1000, request_timeout_ms: 1000, batch_max_values: 500, batch_max_ms: 1000, integrity_s: 900},
      points: []};
  }
  async function openEditor(sourceId) {
    await ensureCatalog();
    storedSecrets = [];
    if (catalog.secrets) { const r = await api("/api/secrets"); if (r.ok) storedSecrets = r.data.names; }
    if (!can("engineer")) { $("view-editor").replaceChildren(h("p", {class: "error"}, "Your role cannot change sources.")); return; }
    if (sourceId) {
      const r = await api(`/api/sources/${encodeURIComponent(sourceId)}`);
      if (!r.ok) { $("view-editor").replaceChildren(h("p", {class: "error"}, errText(r))); return; }
      const cfg = r.data.config;
      cfg.acquisition = {default_scan_ms: 1000, request_timeout_ms: 3000, ...(cfg.acquisition || {})};
      const fits = (p) => p.connector === cfg.type && matchesPreset(p, cfg), same = (p) => p.connector === cfg.type;
      const typeId = (catalog.types.find((t) => t.protocols.some(fits)) || catalog.types.find((t) => t.protocols.some(same)) || catalog.types[0]).id;
      const protos = catalog.types.find((t) => t.id === typeId).protocols;
      const protoIdx = protos.findIndex(fits) >= 0 ? protos.findIndex(fits) : protos.findIndex(same);
      st = {mode: "edit", step: 2, typeId, protoIdx, cfg, sourceRunning: ["running", "degraded"].includes(r.data.status?.state), errors: [], secrets: {}};
    } else {
      st = {mode: "create", step: 1, typeId: catalog.types[0].id, protoIdx: -1, cfg: blankConfig(), idEdited: false, errors: [], secrets: {}};
    }
    render();
  }
  // a preset's "profile" only chooses defaults in the screens (CAN J1939 / DBC / CANopen, IEC 61400-25): it is not a connection field
  const presetFields = (p) => Object.fromEntries(Object.entries(p.preset || {}).filter(([k]) => k !== "profile"));
  const matchesPreset = (p, cfg) => Object.entries(presetFields(p)).every(([k, v]) => cfg.connection?.[k] === v);
  const curType = () => catalog.types.find((t) => t.id === st.typeId);
  const curProto = () => st.protoIdx >= 0 ? curType().protocols[st.protoIdx] : null;

  // ------------------------------------------------------------------ editor shell
  function render() {
    const root = $("view-editor");
    const title = st.mode === "edit" ? `Edit source · ${st.cfg.name}` : "New source";
    const tracker = h("ol", {class: "steps"}, STEPS.map((label, i) => {
      const n = i + 1, reachable = n <= maxReachable();
      return h("li", {class: n === st.step ? "current" : n < st.step ? "done" : ""},
        h("button", {type: "button", disabled: !reachable || (st.mode === "edit" && n === 1),
          "aria-current": n === st.step ? "step" : null, onclick: () => go(n)}, h("span", {class: "step-n"}, n), label));
    }));
    const body = [null, step1, step2, step3, step4][st.step]();
    const footer = h("div", {class: "editor-foot"},
      h("a", {class: "btn ghost", href: "#sources"}, "Cancel"),
      h("div", {class: "spacer"}),
      st.step > (st.mode === "edit" ? 2 : 1) ? h("button", {type: "button", class: "btn", onclick: () => go(st.step - 1)}, "Back") : null,
      st.step < 4 ? h("button", {type: "button", class: "btn primary", id: "next", disabled: st.step + 1 > maxReachable(), onclick: () => go(st.step + 1)},
        `Next: ${STEPS[st.step]}`) : h("button", {type: "button", class: "btn primary", id: "save", disabled: !st.check?.ok, onclick: save},
        st.mode === "edit" ? "Save changes" : "Create source"));
    root.replaceChildren(h("div", {class: "page-head"}, h("div", {}, h("h1", {}, title),
      h("p", {class: st.mode === "edit" ? "muted keep" : "muted"}, st.mode === "edit" ? `${st.cfg.source_id} · revision ${st.cfg.revision}` : "Add a data source in four steps."))),
      tracker, h("div", {class: "panel editor-body"}, body), footer);
  }
  function maxReachable() {
    if (!curProto() || curProto().status !== "available") return 1;
    const c = st.cfg;
    const connOk = c.name && ID_RE.test(c.source_id) && ID_RE.test(c.site) && connectionComplete(c);
    if (!connOk) return 2;
    return c.points.length ? 4 : 3;
  }
  function go(n) {
    st.step = Math.min(n, maxReachable()); render();
    if (st.step === 4) runCheck();
    window.scrollTo({top: 0});
  }
  const rerenderKeepFocus = () => {
    const a = document.activeElement, id = a?.id, sel = a && "selectionStart" in a ? [a.selectionStart, a.selectionEnd] : null;
    render(); if (id && $(id)) { $(id).focus(); try { if (sel) $(id).setSelectionRange(...sel); } catch (e) { /* not a text input */ } }
  };

  // ------------------------------------------------------------------ step 1: source type and protocol
  function step1() {
    const t = curType();
    const types = h("nav", {class: "type-list", "aria-label": "Source types"}, catalog.types.map((x) =>
      h("button", {type: "button", class: `type ${x.id === st.typeId ? "on" : ""}`, "aria-pressed": String(x.id === st.typeId),
        onclick: () => { st.typeId = x.id; st.protoIdx = -1; render(); }},
        h("span", {class: "tile"}, icon(x.id)), h("span", {class: "type-text"}, h("b", {}, x.name), h("small", {}, x.short)),
        h("span", {class: "count", title: "protocols available now"}, x.available))));
    const protos = h("div", {class: "proto-grid"}, t.protocols.map((p, i) => {
      const ok = p.status === "available";
      return h("button", {type: "button", class: `proto ${i === st.protoIdx ? "on" : ""}`, disabled: !ok, "aria-pressed": String(i === st.protoIdx),
        onclick: () => choose(i)},
        h("span", {class: "proto-top"}, h("b", {}, p.name), h("span", {class: `badge b-${p.status}`}, STATUS_LABEL[p.status])),
        h("span", {class: "mono"}, p.standard), p.port ? h("small", {class: "muted"}, `Default port ${p.port}`) : null);
    }));
    return h("div", {class: "step1"}, types, h("section", {class: "type-detail"},
      h("div", {class: "type-head"}, h("span", {class: "tile big"}, icon(t.id, 28)), h("div", {}, h("h2", {}, t.name), h("p", {}, t.description))),
      h("div", {class: "chips"}, h("span", {class: "muted"}, "Interface standards:"), t.standards.map((s) => h("span", {class: "std"}, s))),
      h("h3", {}, "Standard protocols"), protos,
      h("p", {class: "muted small"}, "Available: a connector is installed. In development: specified, connector being built. Planned: on the roadmap.")));
  }
  function choose(i) {
    st.protoIdx = i;
    const p = curProto();
    if (st.cfg.type !== p.connector || (p.connector === "udp" && /syslog/i.test(p.name) !== Boolean(st.cfg.connection.syslog))) {
      st.cfg.connection = blankConnection(p);
      st.cfg.acquisition = blankAcquisition(p.connector);
      st.cfg.points = [];
      st.testResult = null;
    }
    st.cfg.type = p.connector;
    Object.assign(st.cfg.connection, presetFields(p));
    if (p.connector === "snmp") setSnmpVersion(st.cfg.connection.version);
    if (p.connector === "modbus") {
      const c = st.cfg.connection;
      if (c.transport === "rtu") { delete c.host; delete c.port; c.serial = c.serial || {device: "", baud: 9600, parity: "E", data_bits: 8, stop_bits: 1}; }
      else { delete c.serial; c.port = c.port || 502; c.host = c.host || ""; }
    }
    render();
  }

  // ------------------------------------------------------------------ step 2: connection
  function field(label, input, help) {
    return h("label", {class: "field"}, h("span", {class: "label"}, label), input, help ? h("small", {class: "muted"}, help) : null);
  }
  function inp(id, value, onChange, attrs = {}) {
    return h("input", {id, value: value ?? "", ...attrs, oninput: (e) => { onChange(attrs.type === "number" ? (e.target.value === "" ? "" : Number(e.target.value)) : e.target.value); rerenderKeepFocus(); }});
  }
  function sel(id, value, options, onChange) {
    return h("select", {id, onchange: (e) => { onChange(e.target.value); rerenderKeepFocus(); }},
      options.map(([v, l]) => { const o = h("option", {value: v}, l); if (String(v) === String(value)) o.selected = true; return o; }));
  }
  function step2() {
    const c = st.cfg, conn = c.connection, acq = c.acquisition, edit = st.mode === "edit";
    const demo = catalog.demo;
    const basics = h("fieldset", {}, h("legend", {}, "Source"), h("div", {class: "form-grid"},
      field("Name", inp("f-name", c.name, (v) => { c.name = v; if (!edit && !st.idEdited) c.source_id = slug(v); }, {required: true, placeholder: "e.g. Pump station West"})),
      field("Source ID", inp("f-sid", c.source_id, (v) => { c.source_id = v; st.idEdited = true; }, {disabled: edit, pattern: ID_RE.source, required: true}),
        edit ? "Cannot change after creation." : "Lower case letters, digits and dashes. Used in tag names and topics."),
      field("Site ID", inp("f-site", c.site, (v) => { c.site = v; }, {disabled: edit, required: true, placeholder: "e.g. ps-west"}), "The site whose edge node runs this connector.")));
    if (c.type === "udp") return h("div", {class: "step2"}, demoBoxFor("udp"), basics, ...udpConnection(), testPanel());
    if (c.type === "snmp") return h("div", {class: "step2"}, demoBoxFor("snmp"), basics, ...snmpConnection(), testPanel());
    if (c.type === "mqtt") return h("div", {class: "step2"}, demoBoxFor("mqtt"), basics, ...mqttConnection(), testPanel());
    if (c.type === "opcua") return h("div", {class: "step2"}, demoBoxFor("opcua"), basics, ...opcuaConnection(), testPanel());
    if (c.type === "dnp3") return h("div", {class: "step2"}, demoBoxFor("dnp3"), basics, ...dnp3Connection(), testPanel());
    if (c.type === "iec61850") return h("div", {class: "step2"}, demoBoxFor("iec61850"), basics, ...iecConnection(), testPanel());
    if (c.type === "iec104") return h("div", {class: "step2"}, demoBoxFor("iec104"), basics, ...iec104Connection(), testPanel());
    if (c.type === "bacnet") return h("div", {class: "step2"}, demoBoxFor("bacnet"), basics, ...bacnetConnection(), testPanel());
    if (c.type === "camera") return h("div", {class: "step2"}, demoBoxFor("camera"), basics, ...cameraConnection(), testPanel());
    if (c.type === "sql") return h("div", {class: "step2"}, demoBoxFor("sql"), basics, ...sqlConnection(), testPanel());
    if (c.type === "rest") return h("div", {class: "step2"}, demoBoxFor("rest"), basics, ...restConnection(), testPanel());
    if (c.type === "file") return h("div", {class: "step2"}, demoBoxFor("file"), basics, ...fileConnection(), testPanel());
    if (c.type === "hl7") return h("div", {class: "step2"}, demoBoxFor("hl7"), basics, ...hl7Connection(), testPanel());
    if (c.type === "astm") return h("div", {class: "step2"}, demoBoxFor("astm"), basics, ...astmConnection(), testPanel());
    if (c.type === "sdc") return h("div", {class: "step2"}, demoBoxFor("sdc"), basics, ...sdcConnection(), testPanel());
    if (c.type === "fhir") return h("div", {class: "step2"}, demoBoxFor("fhir"), basics, ...fhirConnection(), testPanel());
    if (c.type === "knx") return h("div", {class: "step2"}, demoBoxFor("knx"), basics, ...knxConnection(), testPanel());
    if (c.type === "lon") return h("div", {class: "step2"}, demoBoxFor("lon"), basics, ...lonConnection(), testPanel());
    if (c.type === "enip") return h("div", {class: "step2"}, demoBoxFor("enip"), basics, ...enipConnection(), testPanel());
    if (c.type === "profinet") return h("div", {class: "step2"}, demoBoxFor("profinet"), basics, ...profinetConnection(), testPanel());
    if (AREA_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...areaConnection(), testPanel());
    if (c.type === "coap") return h("div", {class: "step2"}, demoBoxFor("coap"), basics, ...coapConnection(), testPanel());
    if (c.type === "lwm2m") return h("div", {class: "step2"}, demoBoxFor("lwm2m"), basics, ...lwm2mConnection(), testPanel());
    if (c.type === "amqp") return h("div", {class: "step2"}, demoBoxFor("amqp"), basics, ...amqpConnection(), testPanel());
    if (METER_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...meterConnection(), testPanel());
    if (OG_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...ogConnection(), testPanel());
    if (VM_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...vmConnection(), testPanel());
    if (EN_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...(c.type === "ocpp" ? ocppConnection() : sunspecConnection()), testPanel());
    if (IT_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...(c.type === "flow" ? flowConnection() : c.type === "websocket" ? websocketConnection() : grpcConnection()), testPanel());
    if (MF_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...(c.type === "mtconnect" ? mtconnectConnection() : iolinkConnection()), testPanel());
    if (TR_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...(c.type === "datex2" ? datex2Connection() : c.type === "transit" ? transitConnection() : surveillanceConnection()), testPanel());
    if (DC_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...({redfish: redfishConnection, ipmi: ipmiConnection, prometheus: prometheusConnection, netconf: netconfConnection}[c.type])(), testPanel());
    if (VI_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...({srt: srtConnection, gigevision: gigeConnection, dicom: dicomConnection, webrtc: webrtcConnection}[c.type])(), testPanel());
    if (WL_TYPES.has(c.type)) return h("div", {class: "step2"}, demoBoxFor(c.type), basics, ...({lorawan: lorawanConnection, zigbee: zigbeeConnection, ble: bleConnection, matter: matterConnection}[c.type])(), testPanel());
    let link;
    if (c.type === "modbus") {
      const tcp = conn.transport === "tcp";
      link = h("fieldset", {}, h("legend", {}, tcp ? "Modbus TCP connection" : "Modbus RTU (RS-485) connection"), h("div", {class: "form-grid"},
        tcp ? [field("Host / IP address", inp("f-host", conn.host, (v) => { conn.host = v; }, {placeholder: "192.168.1.10"})),
          field("Port", inp("f-port", conn.port, (v) => { conn.port = v; }, {type: "number", min: 1, max: 65535}))]
          : [field("Serial port", inp("f-serial", conn.serial.device, (v) => { conn.serial.device = v; }, {placeholder: "/dev/ttyUSB0 or COM3"})),
            field("Baud rate", sel("f-baud", conn.serial.baud, [[9600, "9600"], [19200, "19200"], [38400, "38400"], [57600, "57600"], [115200, "115200"]], (v) => { conn.serial.baud = Number(v); })),
            field("Parity", sel("f-parity", conn.serial.parity, [["E", "Even"], ["N", "None"], ["O", "Odd"]], (v) => { conn.serial.parity = v; })),
            field("Stop bits", sel("f-stop", conn.serial.stop_bits, [[1, "1"], [2, "2"]], (v) => { conn.serial.stop_bits = Number(v); }))]));
    }
    const devRows = conn.devices.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-unit-${i}`, d.unit_id, (v) => { d.unit_id = v; }, {type: "number", min: 0, max: 247, "aria-label": `Device ${i + 1} unit ID`})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, conn.devices.length > 1 ? h("button", {type: "button", class: "btn ghost", "aria-label": `Remove device ${d.id}`,
        onclick: () => { conn.devices.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "Devices on this connection"),
      h("p", {class: "muted small"}, "Each Modbus device (meter, PLC, drive) answers on its own unit ID."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Unit ID", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, devRows)),
      h("button", {type: "button", class: "btn", onclick: () => { const n = conn.devices.length + 1;
        conn.devices.push({id: `device-${n}`, unit_id: Math.min(247, (Math.max(0, ...conn.devices.map((x) => Number(x.unit_id) || 0)) + 1)), name: ""}); render(); }}, "Add device"));
    const timing = h("fieldset", {}, h("legend", {}, "Polling"), h("div", {class: "form-grid"},
      field("Scan interval (ms)", inp("f-scan", acq.default_scan_ms, (v) => { acq.default_scan_ms = v; }, {type: "number", min: 100}), "How often values are read."),
      field("Response timeout (ms)", inp("f-timeout", acq.request_timeout_ms, (v) => { acq.request_timeout_ms = v; }, {type: "number", min: 100})),
      field("Registers per read", inp("f-maxregs", conn.max_registers_per_read ?? 100, (v) => { conn.max_registers_per_read = v; }, {type: "number", min: 1, max: 125}), "Lower it for devices that reject long reads.")));
    return h("div", {class: "step2"}, demoBoxFor("modbus"), basics, link, devices, timing, testPanel());
  }
  function renameDevice(oldId, newId) { st.cfg.points.forEach((p) => { if (p.address.device === oldId) p.address.device = newId; }); }
  function useDemo(d) {
    if ((d.type || "modbus") !== "modbus") return useDemoOther(d);
    const c = st.cfg;
    if (!c.name) { c.name = d.name; if (!st.idEdited) c.source_id = slug(d.name); }
    if (!c.site) c.site = catalog.demo.site;
    Object.assign(c.connection, {transport: "tcp", host: d.host, port: d.port, devices: [{id: d.device_id, unit_id: d.unit_id, name: d.name}]});
    delete c.connection.serial;
    st.demoDevice = d;
    render();
  }
  function testPanel() {
    const r = st.testResult;
    const out = !r ? null : r.busy ? h("p", {class: "muted"}, "Testing…") :
      r.error ? h("p", {class: "error"}, r.error) :
      h("ul", {class: "test-results"}, r.devices.map((d) => h("li", {}, h("span", {}, d.id),
        h("span", {class: `q ${d.ok ? "q-good" : "q-bad"}`}, d.ok ? okText(d) : `${d.error?.code || "Failed"}: ${d.error?.message || ""}`),
        st.cfg.type === "opcua" ? trustOffer(d) : null)));
    const udp = st.cfg.type === "udp";
    return h("div", {class: "test-panel"}, h("button", {type: "button", class: "btn", id: "test-btn", disabled: r?.busy, onclick: testConnection},
      icon("api", 16), udp ? " Listen for datagrams" : " Test connection"),
      h("span", {class: "muted small"}, udp ? `The edge node listens on the port for ${Math.max(3, (st.cfg.acquisition.request_timeout_ms || 5000) / 1000)} s and reports which senders were heard. Nothing is saved.`
        : "Opens a short connection from the site's edge node. Nothing is saved."), out);
  }
  function okText(d) {
    if (METER_TYPES.has(st.cfg.type)) return meterOkText(d);
    if (OG_TYPES.has(st.cfg.type)) return ogOkText(d);
    if (VM_TYPES.has(st.cfg.type)) return vmOkText(d);
    if (EN_TYPES.has(st.cfg.type)) return enOkText(d);
    if (IT_TYPES.has(st.cfg.type)) return itOkText(d);
    if (MF_TYPES.has(st.cfg.type)) return mfOkText(d);
    if (TR_TYPES.has(st.cfg.type)) return trOkText(d);
    if (DC_TYPES.has(st.cfg.type)) return dcOkText(d);
    if (VI_TYPES.has(st.cfg.type)) return viOkText(d);
    if (WL_TYPES.has(st.cfg.type)) return wlOkText(d);
    if (st.cfg.type === "coap") return `Connected · ${d.latency_ms} ms · ${d.info?.security || ""} · ${d.info?.resources ?? "?"} resource(s), ${d.info?.observable ?? 0} observable`;
    if (st.cfg.type === "lwm2m") return d.info?.lwm2m ? `Registered from ${d.info.address} · LwM2M ${d.info.lwm2m} · binding ${d.info.binding || "U"} · lifetime ${d.info.lifetime_s} s · ${d.info.security} · ${(d.info.objects || []).length} object instance(s)`
      : `Not registered yet: ${d.info?.note || "the server ports are free"}`;
    if (st.cfg.type === "amqp") return `Connected · ${d.latency_ms} ms · ${d.info?.protocol}${d.info?.tls ? " · TLS" : ""}${d.info?.product ? ` · ${d.info.product}${d.info.version ? " " + d.info.version : ""}` : ""} · ${(d.info?.sources_ok || []).length} source(s) open`;
    if (st.cfg.type === "knx") return d.info?.mode === "routing" ? `Joined ${d.info.multicast} · ${d.info.telegrams} telegram(s) from ${d.info.group_addresses} group address(es) heard`
      : `Connected · ${d.latency_ms} ms · ${d.info?.name || "KNX IP interface"} (${d.info?.individual_address || "?"}, ${d.info?.medium || "?"})${d.info?.tunnel_address ? ` · tunnel ${d.info.tunnel_address}` : ""}`;
    if (st.cfg.type === "enip") return `Connected · ${d.latency_ms} ms · ${d.info?.vendor} ${d.info?.product} rev ${d.info?.revision} · ${d.info?.route}${d.info?.controller_tags !== undefined ? ` · ${d.info.controller_tags} controller tag(s), ${d.info.programs} program(s)` : d.info?.tag_list ? ` · tag list ${d.info.tag_list}` : ""}`;
    if (st.cfg.type === "profinet") return `Answered DCP · ${d.info?.ip} · ${d.info?.vendor} ${d.info?.type_of_station}${d.info?.order_id ? ` · ${d.info.order_id}, firmware ${d.info.software_revision} · diagnosis: ${Array.isArray(d.info.diagnosis) ? d.info.diagnosis.join("; ") : d.info.diagnosis}` : ` · records ${d.info?.identification || "not read"}`}`;
    if (st.cfg.type === "s7") return `Connected · ${d.latency_ms} ms · ${d.info?.module_type || d.info?.module_name || "S7 CPU"}${d.info?.order_number ? ` (${d.info.order_number}${d.info.firmware ? ", " + d.info.firmware : ""})` : ""} · ${d.info?.route} · PDU ${d.info?.pdu_size}${d.info?.cpu_state ? ` · ${d.info.cpu_state}` : ""}`;
    if (st.cfg.type === "melsec") return `Connected · ${d.latency_ms} ms · ${d.info?.model || "MELSEC CPU"}${d.info?.model_code ? ` (code ${d.info.model_code})` : ""} · ${d.info?.frame}`;
    if (st.cfg.type === "fins") return `Connected · ${d.latency_ms} ms · ${d.info?.model || "Omron CPU"}${d.info?.version ? ` version ${d.info.version}` : ""} · ${d.info?.transport} · nodes ${d.info?.nodes}${d.info?.run_mode ? ` · ${d.info.run_mode}` : ""}`;
    if (st.cfg.type === "lon") return `Answered · ${d.latency_ms} ms · ${d.info?.node_state}${d.info?.responded_from ? ` · ${d.info.responded_from}` : ""} · model ${d.info?.model_number}${d.info?.nv0_bytes !== undefined ? ` · NV 0 has ${d.info.nv0_bytes} byte(s)` : ""}`;
    if (st.cfg.type === "hl7" || st.cfg.type === "astm") return d.info?.connected ? `Connected · ${d.latency_ms} ms · ${d.info.connected}`
      : d.info?.serial ? `Serial port ${d.info.serial} opened${d.info.messages !== undefined ? ` · ${d.info.messages} message(s)` : ""}`
      : `Port ${String(d.info?.listening || "").replace(/^tcp /, "")} free · accepts ${d.info?.sender}${d.info?.messages ? ` · ${d.info.messages} message(s) received${d.info.last_message_s_ago != null ? `, last ${d.info.last_message_s_ago} s ago` : ""}` : ""}`;
    if (st.cfg.type === "sdc") return `Connected · ${d.latency_ms} ms${d.info?.manufacturer ? ` · ${d.info.manufacturer} ${d.info.model || ""}` : ""}${d.info?.friendly_name ? ` “${d.info.friendly_name}”` : ""} · ${d.info?.metrics ?? 0} metric(s), ${d.info?.alert_conditions ?? 0} alert condition(s) · ${d.info?.address || ""}`;
    if (st.cfg.type === "fhir") return `Connected · ${d.latency_ms} ms · FHIR ${d.info?.fhir_version || "?"}${d.info?.software ? ` · ${d.info.software}` : ""}${(d.info?.searches || []).length ? ` · ${d.info.searches.join(" · ")}` : ""}`;
    if (st.cfg.type === "sql") return `Connected · ${d.latency_ms} ms · ${d.info?.version || d.info?.engine} · ${d.info?.tables ?? "?"} table(s) and view(s)${(d.info?.queries || []).length ? ` · ${d.info.queries.join(" · ")}` : ""}`;
    if (st.cfg.type === "rest") return `Connected · ${d.latency_ms} ms${d.info?.server ? ` · ${d.info.server}` : ""} · ${(d.info?.requests || []).join(" · ")}`;
    if (st.cfg.type === "file") return `Connected · ${d.latency_ms} ms${d.info?.welcome ? ` · ${d.info.welcome}` : ""}${d.info?.host_key ? ` · server key ${d.info.host_key}${d.info.host_key_pinned ? " (pinned)" : " — pin it below"}` : ""} · ${(d.info?.files || []).join(" · ")}`;
    if (st.cfg.type === "iec61850") return `Connected · ${d.latency_ms} ms · ${(d.info?.logical_devices || []).join(", ")}${d.info?.vendor ? ` · ${d.info.vendor}${d.info.software ? " " + d.info.software : ""}` : ""} · ${d.info?.report_control_blocks ?? 0} report block(s), ${d.info?.datasets ?? 0} dataset(s)`;
    if (st.cfg.type === "camera") return `Connected · ${d.latency_ms} ms${d.info?.manufacturer ? ` · ${d.info.manufacturer} ${d.info.model || ""}` : ""}${d.info?.resolution ? ` · ${d.info.resolution}` : ""}${d.info?.codec ? ` ${d.info.codec}` : ""}${d.info?.profiles ? ` · ${d.info.profiles} profile(s), ${d.info.event_topics ?? 0} event topic(s)` : ""}`;
    if (st.cfg.type === "bacnet") return `Connected · ${d.latency_ms} ms · device ${d.info?.device_instance}${d.info?.name ? ` “${d.info.name}”` : ""}${d.info?.vendor ? ` · ${d.info.vendor}${d.info.model ? " " + d.info.model : ""}` : ""} · ${d.info?.objects ?? "?"} object(s)${d.info?.via ? ` · via router, ${d.info.via}` : ""}`;
    if (st.cfg.type === "iec104") return `Connected · ${d.latency_ms} ms · ${d.info?.host}${d.info?.tls ? " · TLS" : ""} · common address ${(d.info?.common_addresses || []).join(", ")} · ${Object.entries(d.info?.objects || {}).map(([k, n]) => `${n} ${k.toLowerCase()}`).join(", ") || "no objects"}`;
    if (st.cfg.type === "dnp3") return `Connected · ${d.latency_ms} ms · outstation ${d.info?.outstation}${d.info?.tls ? " · TLS" : ""} · ${Object.entries(d.info?.points || {}).map(([k, n]) => `${n} ${k.toLowerCase()}`).join(", ") || "no points"} · IIN ${(d.info?.iin || []).join(", ")}`;
    if (st.cfg.type === "opcua") return `Connected · ${d.latency_ms} ms · ${d.info?.security} · ${d.info?.product || d.info?.server || "server"} · ${d.info?.server_state}`;
    if (st.cfg.type === "mqtt") return `Connected · MQTT ${d.info?.protocol}${d.info?.tls ? " · TLS" : ""} · ${Object.entries(d.info?.subscriptions || {}).map(([f, r]) => `${f}: ${r}`).join(", ")}`;
    if (st.cfg.type === "udp") return `Heard · ${d.info?.datagrams ?? "?"} datagram(s) from ${d.info?.from} (${d.info?.format})`;
    if (st.cfg.type === "snmp") return `Connected · ${d.latency_ms} ms${d.info?.sysName ? ` · ${d.info.sysName}` : ""}${d.info?.sysDescr ? ` · ${d.info.sysDescr.slice(0, 60)}` : ""}`;
    return `Connected · ${d.latency_ms} ms${d.info?.exception ? ` (answered with exception ${d.info.exception})` : ""}`;
  }
  async function testConnection() {
    st.testResult = {busy: true}; rerenderKeepFocus();
    const se = await storeSecrets(); if (se) { st.testResult = {error: se}; rerenderKeepFocus(); return; }
    const q = st.mode === "edit" ? `?mode=update&source_id=${encodeURIComponent(st.cfg.source_id)}` : "?mode=create";
    const r = await api(`/api/sources-test${q}`, "POST", payload());
    st.testResult = r.ok ? {devices: r.data.result.devices} : {error: r.data?.error ? `${r.data.error.code}: ${errText(r)}` : errText(r)};
    rerenderKeepFocus();
  }

  // ------------------------------------------------------------------ step 3: tags
  function step3() {
    if (st.cfg.type === "udp") return step3udp();
    if (st.cfg.type === "snmp") return step3snmp();
    if (st.cfg.type === "mqtt") return step3mqtt();
    if (st.cfg.type === "coap") return step3coap();
    if (st.cfg.type === "lwm2m") return step3lwm2m();
    if (st.cfg.type === "amqp") return step3amqp();
    if (METER_TYPES.has(st.cfg.type)) return step3meter();
    if (OG_TYPES.has(st.cfg.type)) return step3og();
    if (VM_TYPES.has(st.cfg.type)) return step3vm();
    if (EN_TYPES.has(st.cfg.type)) return step3en();
    if (IT_TYPES.has(st.cfg.type)) return step3it();
    if (MF_TYPES.has(st.cfg.type)) return step3mf();
    if (TR_TYPES.has(st.cfg.type)) return step3tr();
    if (DC_TYPES.has(st.cfg.type)) return step3dc();
    if (VI_TYPES.has(st.cfg.type)) return step3vi();
    if (WL_TYPES.has(st.cfg.type)) return step3wl();
    if (st.cfg.type === "opcua") return step3opcua();
    if (st.cfg.type === "dnp3") return step3dnp3();
    if (st.cfg.type === "iec61850") return step3iec();
    if (st.cfg.type === "iec104") return step3iec104();
    if (st.cfg.type === "bacnet") return step3bacnet();
    if (st.cfg.type === "camera") return step3camera();
    if (st.cfg.type === "sql") return step3sql();
    if (st.cfg.type === "rest") return step3rest();
    if (st.cfg.type === "file") return step3file();
    if (MED_TYPES.has(st.cfg.type)) return medStep3();
    if (st.cfg.type === "knx") return step3knx();
    if (st.cfg.type === "lon") return step3lon();
    if (st.cfg.type === "enip") return step3enip();
    if (st.cfg.type === "profinet") return step3profinet();
    if (AREA_TYPES.has(st.cfg.type)) return step3area();
    const c = st.cfg, devs = c.connection.devices.map((d) => [d.id, d.id]);
    const prefix = `${c.site || "site"}.${c.source_id || "source"}.`;
    const rows = c.points.map((p, i) => {
      const a = p.address, encs = ENC_BY_TABLE[a.table], bad = st.errors.some((e) => e.row === i);
      const extra = a.encoding === "bit" ? inp(`p-bit-${i}`, a.bit ?? 0, (v) => { a.bit = v; }, {type: "number", min: 0, max: 15, "aria-label": "Bit"})
        : a.encoding === "string" ? inp(`p-len-${i}`, a.length ?? 4, (v) => { a.length = v; }, {type: "number", min: 1, max: 125, "aria-label": "Length in registers"}) : h("span", {class: "muted"}, "—");
      return h("tr", {class: bad ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })),
        h("td", {}, sel(`p-tbl-${i}`, a.table, Object.entries(TABLE_LABEL), (v) => { a.table = v; if (!ENC_BY_TABLE[v].includes(a.encoding)) a.encoding = ENC_BY_TABLE[v][0]; syncPoint(p); })),
        h("td", {}, inp(`p-addr-${i}`, a.address, (v) => { a.address = v; }, {type: "number", min: 0, max: 65535, "aria-label": "Address"})),
        h("td", {}, sel(`p-enc-${i}`, a.encoding, encs.map((e) => [e, e]), (v) => { a.encoding = v; syncPoint(p); })),
        h("td", {}, extra),
        ...(numeric(p) ? [
          h("td", {}, inp(`p-unit-${i}`, p.unit, (v) => { if (v) p.unit = v; else delete p.unit; }, {"aria-label": "Unit", placeholder: "unit"})),
          h("td", {}, inp(`p-gain-${i}`, p.scaling?.gain ?? 1, (v) => { setScale(p, "gain", v); }, {type: "number", step: "any", "aria-label": "Scale factor"})),
          h("td", {}, inp(`p-off-${i}`, p.scaling?.offset ?? 0, (v) => { setScale(p, "offset", v); }, {type: "number", step: "any", "aria-label": "Offset"})),
          h("td", {}, inp(`p-db-${i}`, p.deadband?.value ?? "", (v) => { if (v === "" || v === 0) delete p.deadband; else p.deadband = {mode: "abs", value: v}; }, {type: "number", step: "any", min: 0, "aria-label": "Deadband", placeholder: "0"}))]
          : [h("td", {colspan: 4, class: "na"}, p.data_type === "bool" ? "On / off value: no unit or scaling" : "Text value")]),
        h("td", {class: "read-cell"}, st.mode === "edit" && st.sourceRunning ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        h("td", {}, h("button", {type: "button", class: "btn ghost", "aria-label": `Remove ${p.tag_id}`, onclick: () => { c.points.splice(i, 1); render(); }}, "✕")));
    });
    const widths = [300, 130, 160, 90, 110, 90, 90, 90, 90, 100, st.mode === "edit" && st.sourceRunning ? 110 : 10, 50];
    const table = h("div", {class: "table-wrap plain"}, h("table", {class: "grid compact tags-edit"},
      h("colgroup", {}, widths.map((w) => h("col", {style: `width:${w}px`}))),
      h("thead", {}, h("tr", {}, ["Tag ID", "Device", "Register type", "Address", "Format", "Bit / length", "Unit", "Scale ×", "Offset +", "Deadband", st.mode === "edit" && st.sourceRunning ? "Value" : "", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, rows.length ? rows : h("tr", {}, h("td", {colspan: 12, class: "muted"}, "No tags yet. Add tags one by one or paste them from Excel.")))));
    const pasteBox = st.paste ? h("div", {class: "paste"}, h("label", {for: "paste-text"}, "Paste rows from Excel or CSV. Columns: tag_id, device, table, address, encoding, unit, gain, offset, deadband, bit, length (header row optional)."),
      h("textarea", {id: "paste-text", rows: 6, placeholder: `${prefix}p-total\t${c.connection.devices[0]?.id}\tholding_register\t0\tfloat32\tkW\t1\t0\t0.5`}),
      h("div", {class: "row"}, h("button", {type: "button", class: "btn primary", onclick: importPaste}, "Import rows"),
        h("button", {type: "button", class: "btn ghost", onclick: () => { st.paste = false; render(); }}, "Close"), st.pasteMsg ? h("span", {class: "muted"}, st.pasteMsg) : null)) : null;
    const demoTags = catalog.demo?.devices?.find((d) => d.host === c.connection.host && d.port === Number(c.connection.port));
    return h("div", {class: "step3"},
      h("div", {class: "toolbar"}, h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: addTag}, "Add tag"),
        h("button", {type: "button", class: "btn", onclick: () => { st.paste = true; render(); }}, "Paste from Excel / CSV"),
        demoTags ? h("button", {type: "button", class: "btn", id: "demo-tags", onclick: () => addDemoTags(demoTags)}, "Add the demo device's tags") : null,
        h("span", {class: "muted small"}, `Address = Modbus protocol address from 0 (register 40001 → holding register 0). Tag IDs usually start with ${prefix}`)),
      pasteBox, errorList(), table);
  }
  const numeric = (p) => p.data_type === "float" || p.data_type === "int" || p.data_type === "enum";
  function syncPoint(p) {
    const a = p.address;
    p.data_type = dataTypeFor(a.encoding);
    if (a.encoding !== "bit") delete a.bit; else a.bit = a.bit ?? 0;
    if (a.encoding !== "string") delete a.length; else a.length = a.length ?? 4;
    if (p.data_type === "bool" || p.data_type === "string") { delete p.scaling; delete p.deadband; }
  }
  function setScale(p, k, v) {
    p.scaling = {gain: 1, offset: 0, ...(p.scaling || {}), [k]: v === "" ? (k === "gain" ? 1 : 0) : v};
    if (p.scaling.gain === 1 && p.scaling.offset === 0) delete p.scaling;
    if (p.scaling && p.data_type === "int" && (!Number.isInteger(p.scaling.gain) || !Number.isInteger(p.scaling.offset))) p.data_type = "float";
  }
  function addTag() {
    const c = st.cfg, last = c.points[c.points.length - 1];
    const a = last ? {...last.address, address: last.address.address + (last.address.encoding.match(/64/) ? 4 : last.address.encoding.match(/32/) ? 2 : 1)}
      : {device: c.connection.devices[0].id, table: "holding_register", address: 0, encoding: "float32"};
    delete a.bit; delete a.length;
    const p = {tag_id: `${c.site}.${c.source_id}.tag-${c.points.length + 1}`, address: a, data_type: dataTypeFor(a.encoding)};
    syncPoint(p); c.points.push(p); render();
    $(`p-tag-${c.points.length - 1}`)?.focus();
  }
  function addDemoTags(d) {
    const c = st.cfg, dev = c.connection.devices.find((x) => Number(x.unit_id) === d.unit_id)?.id || c.connection.devices[0].id;
    d.tags.forEach((t) => {
      const tag_id = `${c.site}.${c.source_id}.${t.name}`;
      if (c.points.some((p) => p.tag_id === tag_id)) return;
      const p = {tag_id, address: {device: dev, ...t.address}, data_type: t.data_type};
      if (t.unit) p.unit = t.unit; if (t.scaling) p.scaling = t.scaling;
      c.points.push(p);
    });
    render();
  }
  function importPaste() {
    const text = $("paste-text").value.trim(); if (!text) return;
    const lines = text.split(/\r?\n/).filter((l) => l.trim());
    const split = (l) => l.split(l.includes("\t") ? "\t" : l.includes(";") ? ";" : ",").map((x) => x.trim());
    let cols = ["tag_id", "device", "table", "address", "encoding", "unit", "gain", "offset", "deadband", "bit", "length"];
    if (split(lines[0])[0].toLowerCase() === "tag_id") cols = split(lines.shift()).map((x) => x.toLowerCase());
    let added = 0, skipped = 0;
    lines.forEach((l) => {
      const r = Object.fromEntries(split(l).map((v, i) => [cols[i], v]));
      const table = Object.keys(TABLE_LABEL).find((t) => t === r.table || TABLE_LABEL[t].toLowerCase() === (r.table || "").toLowerCase()) || "holding_register";
      const enc = ENC_BY_TABLE[table].includes(r.encoding) ? r.encoding : ENC_BY_TABLE[table][0];
      if (!r.tag_id || r.address === undefined || isNaN(Number(r.address))) { skipped++; return; }
      const p = {tag_id: r.tag_id.toLowerCase(), address: {device: r.device || st.cfg.connection.devices[0].id, table, address: Number(r.address), encoding: enc}, data_type: dataTypeFor(enc)};
      if (enc === "bit") p.address.bit = Number(r.bit || 0);
      if (enc === "string") p.address.length = Number(r.length || 4);
      if (r.unit) p.unit = r.unit;
      if ((r.gain && Number(r.gain) !== 1) || (r.offset && Number(r.offset) !== 0)) setScale(p, "gain", Number(r.gain || 1)), setScale(p, "offset", Number(r.offset || 0));
      if (r.deadband && Number(r.deadband) > 0) p.deadband = {mode: "abs", value: Number(r.deadband)};
      st.cfg.points.push(p); added++;
    });
    st.pasteMsg = `${added} row(s) imported${skipped ? `, ${skipped} skipped (missing tag_id or address)` : ""}.`;
    render();
  }
  async function readNow(i) {
    const p = st.cfg.points[i];
    p._read = "…"; rerenderKeepFocus();
    const r = await api(`/api/sources/${encodeURIComponent(st.cfg.source_id)}/admin/read_now`, "POST",
      {addresses: [{address: p.address, data_type: p.data_type}]});
    const v = r.ok && r.data.ok ? r.data.result.values[0] : null;
    p._read = v ? (v.q >= 192 ? String(v.v) : `Bad (${v.q})`) : (r.data?.error?.code || "Error");
    rerenderKeepFocus();
  }


  // ------------------------------------------------------------------ UDP and SNMP (spec 15.8, 15.9)
  const DATA_TYPES = [["float", "Number (decimal)"], ["int", "Whole number"], ["bool", "On / off"], ["string", "Text"], ["enum", "State number"]];
  const UDP_FORMATS = [["json", "JSON field"], ["delimited", "CSV / delimited field"], ["nmea", "NMEA 0183 sentence"], ["binary", "Binary bytes"], ["raw", "Whole line"], ["syslog", "Syslog field"]];
  const BIN_ENC = ["float32", "float64", "int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64", "bool", "bit", "string"];
  const SEVERITIES = ["emergency", "alert", "critical", "error", "warning", "notice", "info", "debug"];
  function protoLabel(cfg) {
    const c = cfg.connection || {};
    if (cfg.type === "modbus") return `Modbus ${(c.transport || "").toUpperCase()}`;
    if (cfg.type === "udp") return `${c.syslog ? "Syslog" : "UDP"} · port ${c.bind_port}`;
    if (cfg.type === "snmp") return `SNMP ${c.version === "3" ? "v3" : "v" + c.version}`;
    if (cfg.type === "bacnet") return `BACnet/IP · ${(c.devices || []).length} device(s)`;
    if (cfg.type === "camera") return `Camera · ${c.onvif ? "ONVIF" : "RTSP"} · ${c.host || "?"}`;
    if (cfg.type === "knx") return `KNX · ${c.mode === "routing" ? "routing" : c.host || "?"}`;
    if (cfg.type === "lon") return `LonWorks · ${(c.devices || []).length} device(s)`;
    if (cfg.type === "enip") return `EtherNet/IP · ${(c.devices || []).length} device(s)`;
    if (AREA_TYPES.has(cfg.type)) return `${AREA_SPEC[cfg.type].label} · ${(c.devices || []).map((d) => d.host || "?").join(", ")}`;
    if (cfg.type === "profinet") return `PROFINET · ${c.interface || "?"} · ${(c.devices || []).length} device(s)`;
    if (cfg.type === "hl7") return `HL7 v2 · ${(c.mode || "listen") === "listen" ? `port ${c.bind_port}` : c.host || "?"}`;
    if (cfg.type === "astm") return `ASTM · ${c.transport === "serial" ? c.serial?.device || "serial" : c.transport === "tcp_connect" ? c.host || "?" : `port ${c.bind_port}`}`;
    if (cfg.type === "sdc") return `SDC · ${(c.devices || []).length} device(s)`;
    if (cfg.type === "fhir") return `FHIR · ${String(c.base_url || "").replace(/^https?:\/\//, "")}`;
    if (cfg.type === "sql") return `${(SQL_ENGINES.find(([k]) => k === c.engine) || [0, "SQL"])[1]} · ${c.host || "?"} · ${c.database || "?"}`;
    if (cfg.type === "rest") return `REST · ${String(c.base_url || "").replace(/^https?:\/\//, "")}`;
    if (cfg.type === "file" && c.kind === "s3") return `Files · S3 ${c.bucket || "?"}`;
    if (cfg.type === "file") return `Files · ${c.kind === "local" ? c.root : `${(c.kind || "").toUpperCase()} ${c.host || "?"}${c.root ? ":" + c.root : ""}`}`;
    if (cfg.type === "mqtt") return `MQTT · ${String(c.broker_url || "").replace(/^mqtts?:\/\//, "")}`;
    if (cfg.type === "coap") return `CoAP · ${(c.devices || []).map((d) => d.host || "?").join(", ")}`;
    if (cfg.type === "lwm2m") return `LwM2M server · ${(c.devices || []).length} device(s)`;
    if (cfg.type === "amqp") return `AMQP ${c.version || "0-9-1"} · ${c.host || "?"}`;
    if (METER_TYPES.has(cfg.type)) return `${METER_LABEL[cfg.type]} · ${(c.devices || []).length} meter(s)`;
    if (cfg.type === "wits0") return `WITS0 · ${(c.mode || "client") === "listen" ? `port ${c.bind_port}` : c.mode === "serial" ? c.serial?.device || "serial" : `${c.host || "?"}:${c.port || "?"}`}`;
    if (cfg.type === "opcda") return `OPC Classic · ${c.server_progid || c.server_clsid || "?"} · node ${cfg.edge_id || "?"}`;
    if (cfg.type === "witsml" || cfg.type === "etp") return `${OG_LABEL[cfg.type]} · ${String(c.url || "").replace(/^(https?|wss?):\/\//, "").split("/")[0]} · ${(c.devices || []).length} log(s)`;
    if (cfg.type === "hart") return `HART · ${(c.devices || []).length} instrument(s)`;
    if (cfg.type === "can") return `CAN · ${(c.devices || []).length} device(s)`;
    if (cfg.type === "nmea2000") return `NMEA 2000 · ${c.adapter === "socketcan" ? c.interface : c.host || c.serial?.device || "?"}`;
    if (cfg.type === "ais") return `AIS · ${(c.devices || []).filter((d) => d.kind !== "receiver").length} vessel(s)`;
    if (cfg.type === "teltonika") return `Teltonika · ${(c.devices || []).length} tracker(s)`;
    if (cfg.type === "ocpp") return `OCPP proxy · ${(c.devices || []).length} charger(s)`;
    if (cfg.type === "sunspec") return `SunSpec · ${c.host || c.serial?.device || "?"} · ${(c.devices || []).length} device(s)`;
    if (cfg.type === "datex2" || cfg.type === "transit") return `${cfg.type === "datex2" ? "DATEX II" : "Transit"} · ${String((c.feeds || [])[0]?.url || "").replace(/^https?:\/\//, "").split("/")[0]} · ${(c.feeds || []).length} feed(s)`;
    if (cfg.type === "redfish" || cfg.type === "ipmi" || cfg.type === "netconf") return `${{redfish: "Redfish", ipmi: "IPMI", netconf: "NETCONF"}[cfg.type]} · ${(c.devices || []).map((d) => d.url ? d.url.replace(/^https?:\/\//, "") : d.host).slice(0, 2).join(", ")}${(c.devices || []).length > 2 ? " …" : ""}`;
    if (cfg.type === "prometheus") return `Prometheus · ${(c.targets || []).length} target(s)`;
    if (cfg.type === "srt") return `SRT · ${(c.streams || []).length} stream(s)`;
    if (cfg.type === "gigevision") return `GigE Vision · ${(c.cameras || []).map((d) => d.host).slice(0, 2).join(", ")}${(c.cameras || []).length > 2 ? " …" : ""}`;
    if (cfg.type === "dicom") return `DICOM · ${(c.nodes || []).map((d) => d.called_ae).slice(0, 2).join(", ")}${c.receiver ? `${(c.nodes || []).length ? " + " : ""}receiver` : ""}`;
    if (cfg.type === "webrtc") return `WebRTC · ${(c.endpoints || []).length} stream(s)`;
    if (cfg.type === "surveillance") return c.input === "asterix" ? `ASTERIX · udp/${c.port || 8600}` : `ADS-B · ${c.host || "?"} (${c.input})`;
    if (cfg.type === "mtconnect") return c.mode === "adapter" ? `MTConnect · adapter ${c.host || "?"}` : `MTConnect · ${String(c.url || "").replace(/^https?:\/\//, "").split("/")[0]}`;
    if (cfg.type === "iolink") return `IO-Link · ${String(c.url || "").replace(/^https?:\/\//, "").split("/")[0]} · ${(c.devices || []).length} port(s)`;
    if (cfg.type === "flow") return `Flows · UDP ${c.bind_port ?? 2055} · ${(c.devices || []).length} exporter(s)`;
    if (cfg.type === "websocket") return `WebSocket · ${String(c.url || "").replace(/^wss?:\/\//, "").split(/[/?]/)[0]}`;
    if (cfg.type === "grpc") return `${(c.mode || "gnmi") === "gnmi" ? "gNMI" : "gRPC"} · ${c.host || "?"}:${c.port || "?"}`;
    if (cfg.type === "iec61850") return `IEC 61850 · ${c.ied_name || "?"} · ${c.host || "?"}`;
    if (cfg.type === "iec104") return `IEC 104 · ${c.hosts?.[0]?.host || "?"}:${c.hosts?.[0]?.port || 2404} · CA ${(c.common_addresses || []).join(", ")}`;
    if (cfg.type === "dnp3") return `DNP3 · ${c.host || "?"}:${c.port || 20000} · outstation ${c.outstation_address}`;
    if (cfg.type === "opcua") return `OPC UA · ${String(c.endpoint_url || "").replace(/^opc\.tcp:\/\//, "")}`;
    return cfg.type;
  }
  function blankConnection(p) {
    if (p.connector === "udp") {
      const c = {bind_host: "0.0.0.0", bind_port: p.port || 5514, senders: [{id: "sender-1", host: "", name: ""}], silence_timeout_s: 60};
      if (/syslog/i.test(p.name)) c.syslog = {min_severity: "warning"};
      return c;
    }
    if (p.connector === "iec61850") return {host: "", port: p.port || 102, ied_name: "", timeout_ms: 10000};
    if (p.connector === "camera") return p.preset?.onvif ? {host: "", onvif: true, onvif_port: p.port || 80, username: "admin", rtsp_transport: "tcp"}
      : {host: "", onvif: false, rtsp_url: "", username: "admin", rtsp_transport: "tcp"};
    if (p.connector === "bacnet") return {devices: [{id: "device-1", host: "", name: ""}], apdu_timeout_ms: 3000, retries: 2};
    if (p.connector === "sql") return {engine: p.preset?.engine || "sqlserver", host: "", port: p.port || SQL_PORT[p.preset?.engine] || 1433, database: "", username: "", time_zone: "UTC", query_timeout_s: 30};
    if (p.connector === "rest") return {base_url: "https://", auth: "none", time_zone: "UTC", timeout_ms: 10000};
    if (p.connector === "knx") return p.preset?.mode === "routing" ? {mode: "routing", port: 3671, multicast_group: "224.0.23.12", interface: "0.0.0.0", individual_address: "15.15.250", reads_per_s: 5}
      : {mode: "tunnel", host: "", port: 3671, nat: true, reads_per_s: 5};
    if (p.connector === "enip") return {devices: [{id: "plc-1", host: "", kind: "logix", name: ""}], batch: true};
    if (p.connector === "s7") return {devices: [{id: "plc-1", host: "", cpu: "s7-1500", name: ""}], pdu_size: 960};
    if (p.connector === "melsec") return {devices: [{id: "plc-1", host: "", port: 5007, transport: "tcp", name: ""}]};
    if (p.connector === "fins") return {devices: [{id: "plc-1", host: "", transport: "udp", name: ""}]};
    if (p.connector === "coap") return {devices: [{id: "device-1", host: "", name: ""}]};
    if (p.connector === "lwm2m") return {bind_host: "0.0.0.0", port: 5683, dtls_port: 5684, accept_unknown: true, devices: [{id: "device-1", endpoint: "", security: "psk", name: ""}]};
    if (p.connector === "amqp") return p.preset?.version === "1.0" ? {version: "1.0", host: "", port: 5671, tls: {enabled: true}, auth: "plain", username: "", heartbeat_s: 30, prefetch: 200, sources: [{address: ""}]}
      : {version: "0-9-1", host: "", port: 5672, auth: "plain", username: "", vhost: "/", heartbeat_s: 30, prefetch: 200, sources: [{exchange: "", binding_keys: ["#"]}]};
    if (p.connector === "dlms") return {devices: [/HDLC/.test(p.name) ? {id: "meter-1", transport: "serial", serial: {device: "", baud: 9600}, name: ""} : {id: "meter-1", host: "", port: 4059, name: ""}]};
    if (p.connector === "iec62056") return {devices: [{id: "meter-1", transport: "serial", serial: {device: "", baud: 300, data_bits: 7, parity: "E"}, name: ""}]};
    if (p.connector === "mbus") return {host: "", port: 10001, devices: [{id: "meter-1", primary_address: 1, name: ""}]};
    if (p.connector === "hart") return {devices: [p.preset?.transport === "serial" ? {id: "device-1", transport: "serial", serial: {device: "", baud: 1200, parity: "O"}, polling_address: 0, name: ""} : {id: "device-1", host: "", name: ""}]};
    if (p.connector === "wits0") return {mode: "client", host: "", port: 5001};
    if (p.connector === "witsml") return {url: "https://", username: "", devices: [{id: "log-1", uid_well: "", uid_wellbore: "", uid_log: "", name: ""}]};
    if (p.connector === "etp") return {url: "wss://", username: "", devices: [{id: "log-1", uri: "", name: ""}]};
    if (p.connector === "opcda") return {server_progid: ""};
    if (p.connector === "can") return {adapter: "socketcan", interface: "can0", devices: [p.preset?.profile === "canopen" ? {id: "node-1", kind: "canopen", node_id: 1, name: ""}
      : p.preset?.profile === "dbc" ? {id: "signals", kind: "frames", name: ""} : {id: "engine", kind: "j1939", source_address: 0, name: ""}]};
    if (p.connector === "nmea2000") return {adapter: "ydraw", transport: "tcp", host: "", port: 1457};
    if (p.connector === "ais") return {mode: "client", host: "", port: 5631, devices: [{id: "receiver", kind: "receiver"}]};
    if (p.connector === "teltonika") return {bind_port: 5027, devices: [{id: "tracker-1", imei: "", name: ""}]};
    if (p.connector === "ocpp") return {bind_port: 9000, upstream: {url: ""}, devices: [{id: "charger-1", charge_point_id: "", name: ""}]};
    if (p.connector === "sunspec") return {transport: "tcp", host: "", port: 502, devices: [{id: "inverter-1", unit_id: 1, name: ""}]};
    if (p.connector === "redfish") return {devices: [{id: "server-1", url: "https://"}], tls: {}};
    if (p.connector === "ipmi") return {devices: [{id: "server-1", host: ""}]};
    if (p.connector === "prometheus") return {targets: [{id: "exporter-1", url: "http://"}]};
    if (p.connector === "netconf") return {devices: [{id: "router-1", host: ""}]};
    if (p.connector === "srt") return {streams: [{id: "stream-1", mode: "caller", host: "", port: 9000}]};
    if (p.connector === "gigevision") return {cameras: [{id: "camera-1", host: ""}]};
    if (p.connector === "dicom") return {ae_title: "OPCARE_DAQ", nodes: [{id: "pacs", host: "", port: 104, called_ae: ""}]};
    if (p.connector === "webrtc") return {endpoints: [{id: "stream-1", url: "http://"}]};
    if (p.connector === "lorawan") return p.preset?.source === "semtech_udp" ? {source: "semtech_udp", semtech_udp: {port: 1700, allowed_senders: []}, devices: [{id: "device-1", dev_addr: "", decoder: "cayenne"}]}
      : p.preset?.source === "tts" ? {source: "tts", broker_url: "mqtts://eu1.cloud.thethings.network:8883", tts: {application_id: "", tenant: "ttn"}, devices: [{id: "device-1", dev_eui: ""}]}
      : {source: "chirpstack", broker_url: "mqtt://", chirpstack: {application_ids: ["+"]}, devices: [{id: "device-1", dev_eui: ""}]};
    if (p.connector === "zigbee") return p.preset?.source === "deconz" ? {source: "deconz", deconz: {url: "http://", api_key_ref: ""}, devices: [{id: "device-1", mac: ""}]}
      : {source: "zigbee2mqtt", broker_url: "mqtt://", zigbee2mqtt: {base_topic: "zigbee2mqtt"}, devices: [{id: "device-1", friendly_name: ""}]};
    if (p.connector === "ble") return {broker_url: "mqtt://", gateways: [{id: "gateway-1", kind: "ruuvi_gateway"}], devices: [{id: "tag-1", mac: ""}]};
    if (p.connector === "matter") return {url: "ws://", devices: [{id: "node-1", node_id: 1}]};
    if (p.connector === "datex2") return {feeds: [{id: "measured", url: "https://"}]};
    if (p.connector === "transit") return {feeds: [{id: "realtime", url: "https://", ...(p.preset?.profile === "siri" ? {format: "siri"} : p.preset?.profile === "gtfs-rt" ? {format: "gtfs-rt"} : {})}]};
    if (p.connector === "surveillance") return p.preset?.input === "asterix" ? {input: "asterix", port: 8600} : {input: "beast", host: ""};
    if (p.connector === "mtconnect") return p.preset?.mode === "adapter" ? {mode: "adapter", host: "", port: 7878} : {url: "http://"};
    if (p.connector === "iolink") return {...(p.preset?.api === "iotcore" ? {api: "iotcore", url: "http://"} : {url: "http:///iolink/v1"}), devices: [{id: "sensor-1", port: 1}]};
    if (p.connector === "flow") return {bind_port: 2055, ...(p.preset?.sflow_port ? {sflow_port: p.preset.sflow_port} : {}), devices: [{id: "router-1", host: "", name: ""}]};
    if (p.connector === "websocket") return {url: "wss://", auth: "bearer", subscribe: []};
    if (p.connector === "grpc") return {mode: p.preset?.mode || "gnmi", host: "", port: p.port || (p.preset?.mode === "generic" ? 50051 : 9339), ...(p.preset?.mode === "generic" ? {} : {auth: "password", username: ""}), tls: {enabled: true}};
    if (p.connector === "wmbus") return {receiver: "imst", transport: "serial", serial: {device: "", baud: 57600}, link_mode: "T1", devices: [{id: "meter-1", meter_id: "", name: ""}]};
    if (p.connector === "profinet") return {interface: "", identify_interval_s: 30, identify_timeout_s: 2, missed_identifies: 2, rpc_timeout_ms: 2000, diagnosis_events: true,
      devices: [{id: "device-1", name_of_station: "", name: ""}]};
    if (p.connector === "lon") return {bind_port: 1628, routers: [{id: "router-1", host: "", name: ""}], domain: {id: "", subnet: 1, node: 126},
      devices: [{id: "device-1", subnet: 1, node: 1, name: ""}], response_timeout_ms: 2000, retries: 2};
    if (p.connector === "hl7") return {mode: "listen", bind_host: "0.0.0.0", bind_port: p.port || 2575, senders: [{id: "sender-1", host: "", name: ""}], time_zone: "UTC", ack: "original", silence_timeout_s: 300, privacy: {mode: "pseudonymize"}};
    if (p.connector === "astm") return {transport: "tcp_listen", bind_host: "0.0.0.0", bind_port: p.port || 5001, senders: [{id: "analyzer-1", host: "", name: ""}], framing: "e1381", encoding: "latin-1", time_zone: "UTC", privacy: {mode: "pseudonymize"}};
    if (p.connector === "sdc") return {devices: [{id: "device-1", epr: "", name: ""}], discovery_timeout_s: 3};
    if (p.connector === "fhir") return {base_url: "https://", auth: "none", time_zone: "UTC", timeout_ms: 15000, privacy: {mode: "pseudonymize"}};
    if (p.connector === "file" && p.preset?.kind === "s3") return {kind: "s3", root: "/", bucket: "", region: "us-east-1", access_key_id: "", time_zone: "UTC", timeout_ms: 15000};
    if (p.connector === "file") return {kind: p.preset?.kind || "local", root: "", ...(p.preset?.kind && p.preset.kind !== "local" ? {host: "", port: p.port, username: ""} : {}),
      ...(p.preset?.kind === "ftps" ? {tls: {enabled: true}} : {}), time_zone: "UTC", timeout_ms: 15000};
    if (p.connector === "iec104") return {hosts: [{host: "", port: p.port || 2404}], common_addresses: [1], originator_address: 0,
      k: 12, w: 8, t0_s: 30, t1_s: 15, t2_s: 10, t3_s: 20, device_time_zone: "UTC"};
    if (p.connector === "dnp3") return {host: "", port: p.port || 20000, master_address: 1, outstation_address: 10, response_timeout_ms: 5000, keep_alive_s: 60};
    if (p.connector === "opcua") return {endpoint_url: "opc.tcp://", security_policy: "Basic256Sha256", security_mode: "SignAndEncrypt",
      auth: "anonymous", trusted_server_thumbprints: [], session_timeout_ms: 60000};
    if (p.connector === "mqtt") return {broker_url: "mqtt://", protocol_version: "5", auth: "anonymous", keepalive_s: 60,
      subscriptions: [{topic_filter: "", qos: 1}]};
    if (p.connector === "snmp") return {version: p.preset?.version || "2c", port: p.port || 161, devices: [{id: "device-1", host: "", name: ""}], retries: 1, max_oids_per_request: 20};
    return {transport: "tcp", host: "", port: 502, devices: [{id: "device-1", unit_id: 1, name: ""}]};
  }
  function blankAcquisition(type) {
    const base = {batch_max_values: 500, batch_max_ms: 1000, integrity_s: 900};
    if (type === "udp") return {...base, default_scan_ms: 1000, request_timeout_ms: 5000};
    if (type === "snmp") return {...base, default_scan_ms: 10000, request_timeout_ms: 2000};
    if (type === "mqtt") return {...base, default_scan_ms: 1000, request_timeout_ms: 5000};
    if (type === "iec61850") return {...base, default_scan_ms: 1000, request_timeout_ms: 10000, reports: [], poll_unreported: true, gi_on_connect: true};
    if (type === "camera") return {...base, default_scan_ms: 60000, request_timeout_ms: 10000, stream_sample_s: 5};
    if (type === "sql") return {...base, default_scan_ms: 10000, request_timeout_ms: 30000, queries: []};
    if (type === "rest") return {...base, default_scan_ms: 60000, request_timeout_ms: 10000, requests: [{id: "data", path: "/"}]};
    if (type === "hl7" || type === "astm") return {...base, default_scan_ms: 1000, request_timeout_ms: 5000};
    if (type === "knx") return {...base, default_scan_ms: 300000, request_timeout_ms: 3000};
    if (type === "lon") return {...base, default_scan_ms: 10000, request_timeout_ms: 2000};
    if (type === "enip") return {...base, default_scan_ms: 1000, request_timeout_ms: 3000};
    if (["s7", "melsec", "fins"].includes(type)) return {...base, default_scan_ms: 1000, request_timeout_ms: 3000};
    if (type === "coap") return {...base, default_scan_ms: 10000, request_timeout_ms: 5000};
    if (type === "lwm2m") return {...base, default_scan_ms: 300000, request_timeout_ms: 10000};
    if (type === "amqp") return {...base, default_scan_ms: 1000, request_timeout_ms: 10000};
    if (type === "dlms") return {...base, default_scan_ms: 60000, request_timeout_ms: 5000};
    if (type === "iec62056" || type === "mbus") return {...base, default_scan_ms: 300000, request_timeout_ms: 5000};
    if (type === "wmbus") return {...base, default_scan_ms: 60000, request_timeout_ms: 5000};
    if (type === "hart") return {...base, default_scan_ms: 5000, request_timeout_ms: 2000};
    if (type === "wits0" || type === "etp") return {...base, default_scan_ms: 1000, request_timeout_ms: 10000};
    if (type === "witsml") return {...base, default_scan_ms: 10000, request_timeout_ms: 15000};
    if (type === "opcda") return {...base, default_scan_ms: 1000, request_timeout_ms: 10000};
    if (VM_TYPES.has(type)) return {...base, default_scan_ms: 1000, request_timeout_ms: 5000};
    if (type === "ocpp") return {...base, default_scan_ms: 1000, request_timeout_ms: 5000};
    if (type === "sunspec") return {...base, default_scan_ms: 5000, request_timeout_ms: 3000};
    if (type === "flow" || type === "grpc") return {...base, default_scan_ms: 10000, request_timeout_ms: 10000};
    if (type === "mtconnect") return {...base, default_scan_ms: 1000, request_timeout_ms: 10000};
    if (type === "datex2") return {...base, default_scan_ms: 60000, request_timeout_ms: 30000};
    if (type === "redfish" || type === "netconf") return {...base, default_scan_ms: 30000};
    if (type === "ipmi") return {...base, default_scan_ms: 10000};
    if (type === "prometheus") return {...base, default_scan_ms: 15000};
    if (type === "srt" || type === "webrtc") return {...base, default_scan_ms: 10000};
    if (type === "gigevision") return {...base, default_scan_ms: 5000};
    if (type === "dicom") return {...base, default_scan_ms: 60000};
    if (WL_TYPES.has(type)) return {...base, default_scan_ms: 10000};
    if (type === "transit") return {...base, default_scan_ms: 30000, request_timeout_ms: 20000};
    if (type === "surveillance") return {...base, default_scan_ms: 1000};
    if (type === "iolink") return {...base, default_scan_ms: 500, request_timeout_ms: 5000};
    if (type === "websocket") return {...base, default_scan_ms: 1000, request_timeout_ms: 10000};
    if (type === "profinet") return {...base, default_scan_ms: 10000, request_timeout_ms: 2000};
    if (type === "sdc") return {...base, default_scan_ms: 1000, request_timeout_ms: 5000};
    if (type === "fhir") return {...base, default_scan_ms: 60000, request_timeout_ms: 15000, searches: [{id: "vitals", params: {category: "vital-signs"}, mode: "latest"}]};
    if (type === "file") return {...base, default_scan_ms: 60000, request_timeout_ms: 15000, files: [{id: "exports", pattern: "*.csv"}]};
    if (type === "bacnet") return {...base, default_scan_ms: 10000, request_timeout_ms: 3000, cov: true, cov_lifetime_s: 300, cov_confirmed: false, read_status_flags: true};
    if (type === "iec104") return {...base, default_scan_ms: 1000, request_timeout_ms: 15000, gi_on_connect: true, gi_period_s: 900, counter_interrogation_period_s: 0};
    if (type === "dnp3") return {...base, default_scan_ms: 5000, request_timeout_ms: 5000, integrity_on_connect: true, integrity_period_s: 3600,
      class_polls: {class1_ms: 5000, class2_ms: 5000, class3_ms: 5000}, unsolicited: false};
    if (type === "opcua") return {...base, default_scan_ms: 1000, request_timeout_ms: 5000, mode: "subscribe", publishing_interval_ms: 1000};
    return {...base, default_scan_ms: 1000, request_timeout_ms: 1000};
  }
  const hasSecret = (ref, kind) => Boolean(st.secrets?.[kind]) || (ref && (storedSecrets.includes(ref) || !catalog.secrets));
  function connectionComplete(c) {
    const conn = c.connection;
    if (c.type === "udp") return conn.bind_port && conn.senders?.length && conn.senders.every((x) => x.id && x.host);
    if (c.type === "mqtt") {
      const auth = conn.auth || "anonymous";
      return /^mqtts?:\/\/[^/:]+(:\d+)?\/?$/.test(conn.broker_url || "") && conn.subscriptions?.length && conn.subscriptions.every((x) => x.topic_filter)
        && (auth !== "username" || (conn.username && hasSecret(conn.password_ref, "password")))
        && (auth !== "certificate" || (hasSecret(conn.client_cert_ref, "client-cert") && hasSecret(conn.client_key_ref, "client-key")));
    }
    if (c.type === "iec61850") {
      const tls = conn.tls || {};
      return Boolean(conn.host) && /^[A-Za-z0-9_]{1,64}$/.test(conn.ied_name || "") && Number(conn.port ?? 102) >= 1
        && (!conn.acse_auth || hasSecret(conn.acse_auth.password_ref, "password"))
        && (!tls.enabled || !(tls.client_cert_ref || st.secrets["client-cert"]) === !(tls.client_key_ref || st.secrets["client-key"]))
        && (c.acquisition.reports || []).every((r) => /^[A-Za-z0-9_]{1,64}\/[A-Za-z0-9_]+\.(BR|RP)\.[A-Za-z0-9_]+$/.test(r.rcb_ref || ""));
    }
    if (c.type === "iec104") {
      const n = (x, lo, hi) => Number.isInteger(Number(x)) && Number(x) >= lo && Number(x) <= hi;
      const tls = conn.tls || {}, hosts = conn.hosts || [];
      return hosts.length >= 1 && hosts.every((x) => x.host && n(x.port ?? 2404, 1, 65535))
        && (conn.common_addresses || []).length > 0 && conn.common_addresses.every((x) => n(x, 1, 65534))
        && Number(conn.w ?? 8) <= Number(conn.k ?? 12) && Number(conn.t2_s ?? 10) < Number(conn.t1_s ?? 15) && Number(conn.t1_s ?? 15) < Number(conn.t3_s ?? 20)
        && (!tls.enabled || !(tls.client_cert_ref || st.secrets["client-cert"]) === !(tls.client_key_ref || st.secrets["client-key"]));
    }
    if (c.type === "dnp3") {
      const n = (x, lo, hi) => Number.isInteger(Number(x)) && Number(x) >= lo && Number(x) <= hi;
      const tls = conn.tls || {};
      return Boolean(conn.host) && n(conn.port ?? 20000, 1, 65535) && n(conn.outstation_address, 0, 65519) && n(conn.master_address ?? 1, 0, 65519)
        && Number(conn.outstation_address) !== Number(conn.master_address ?? 1)
        && (!tls.enabled || !(tls.client_cert_ref || st.secrets["client-cert"]) === !(tls.client_key_ref || st.secrets["client-key"]));
    }
    if (c.type === "opcua") {
      const auth = conn.auth || "anonymous", secure = (conn.security_policy || "Basic256Sha256") !== "None";
      return /^opc\.tcp:\/\/[^/:]+(:\d+)?(\/.*)?$/.test(conn.endpoint_url || "")
        && (!secure || (conn.client_cert_ref && conn.client_key_ref))
        && (auth !== "username" || (conn.username && hasSecret(conn.password_ref, "password")))
        && (auth !== "certificate" || (hasSecret(conn.user_cert_ref, "user-cert") && hasSecret(conn.user_key_ref, "user-key")));
    }
    if (c.type === "camera") {
      return Boolean(conn.host) && (conn.onvif || /^rtsps?:\/\/./.test(conn.rtsp_url || "")) && (!conn.username || hasSecret(conn.password_ref, "password"));
    }
    if (c.type === "hl7" || c.type === "astm") {
      const tr = c.type === "hl7" ? ((conn.mode || "listen") === "listen" ? "tcp_listen" : "tcp_connect") : conn.transport || "tcp_listen";
      if (tr === "tcp_listen") return Boolean(conn.bind_port) && conn.senders?.length > 0 && conn.senders.every((x) => x.id && x.host)
        && (!conn.tls?.enabled || (hasSecret(conn.tls.client_cert_ref, "client-cert") && hasSecret(conn.tls.client_key_ref, "client-key")));
      if (tr === "tcp_connect") return Boolean(conn.host) && Boolean(conn.port);
      return Boolean(conn.serial?.device);
    }
    if (c.type === "knx") return conn.mode === "routing" ? /^2(2[4-9]|3\d)(\.\d{1,3}){3}$/.test(conn.multicast_group || "") && /^\d+\.\d+\.\d+$/.test(conn.individual_address || "") : Boolean(conn.host);
    if (c.type === "enip" || AREA_TYPES.has(c.type)) return conn.devices?.length > 0 && conn.devices.every((d) => d.id && d.host);
    if (c.type === "coap" || c.type === "lwm2m") {
      const lw = c.type === "lwm2m", psk = (d) => (d.security || (lw ? "psk" : "none")) === "psk";
      return conn.devices?.length > 0 && conn.devices.every((d) => d.id && (lw ? d.endpoint : d.host) && (!psk(d) || (d.psk_identity && hasSecret(d.psk_key_ref, `psk-${d.id}`))))
        && (!lw || conn.port !== null || conn.dtls_port !== null);
    }
    if (c.type === "amqp") {
      const v = conn.version || "0-9-1", auth = conn.auth || "plain";
      return Boolean(conn.host) && conn.sources?.length > 0 && (auth !== "plain" || (conn.username && hasSecret(conn.password_ref, "password")))
        && conn.sources.every((s) => v === "1.0" ? Boolean(s.address) : s.queue !== undefined ? Boolean(s.queue) : s.exchange !== undefined && (s.binding_keys || ["#"]).every((k) => AMQP_KEY_RE.test(k)));
    }
    if (METER_TYPES.has(c.type)) return meterComplete(c);
    if (OG_TYPES.has(c.type)) return ogComplete(c);
    if (VM_TYPES.has(c.type)) return vmComplete(c);
    if (EN_TYPES.has(c.type)) return enComplete(c);
    if (IT_TYPES.has(c.type)) return itComplete(c);
    if (MF_TYPES.has(c.type)) return mfComplete(c);
    if (TR_TYPES.has(c.type)) return trComplete(c);
    if (DC_TYPES.has(c.type)) return dcComplete(c);
    if (VI_TYPES.has(c.type)) return viComplete(c);
    if (WL_TYPES.has(c.type)) return wlComplete(c);
    if (c.type === "profinet") return /^[A-Za-z0-9_.:@-]+$/.test(conn.interface || "") && conn.devices?.length > 0 && conn.devices.every((d) => d.id && /^[a-z0-9][a-z0-9.-]*$/.test(d.name_of_station || ""));
    if (c.type === "lon") return conn.routers?.length > 0 && conn.routers.every((r) => r.host) && Number.isInteger(Number(conn.domain?.subnet)) && Number.isInteger(Number(conn.domain?.node))
      && /^([0-9a-f]{2}|[0-9a-f]{6}|[0-9a-f]{12})?$/i.test(conn.domain?.id || "") && conn.devices?.length > 0
      && conn.devices.every((d) => d.id && ((d.subnet && d.node) || /^[0-9a-f]{12}$/i.test(d.neuron_id || "")));
    if (c.type === "sdc") return conn.devices?.length > 0 && conn.devices.every((d) => d.id && (d.epr || /^https?:\/\/\S+$/.test(d.address || "")));
    if (c.type === "fhir") {
      const a = conn.auth || "none", url = /^https?:\/\/[^\s?#]+$/;
      return url.test(conn.base_url || "") && !/^https?:\/\/$/.test(conn.base_url) && (a !== "basic" || (conn.username && hasSecret(conn.password_ref, "password"))) && (a !== "bearer" || hasSecret(conn.token_ref, "token"))
        && (!["oauth2", "smart_backend"].includes(a) || (url.test(conn.token_url || "") && conn.client_id))
        && (a !== "oauth2" || hasSecret(conn.client_secret_ref, "client-secret")) && (a !== "smart_backend" || hasSecret(conn.private_key_ref, "private-key"));
    }
    if (c.type === "sql") return SQL_PORT[conn.engine] && Boolean(conn.host) && Boolean(conn.database) && Boolean(conn.username) && hasSecret(conn.password_ref, "password");
    if (c.type === "rest") {
      const a = conn.auth || "none", url = /^https?:\/\/[^\s/?#]+[^\s?#]*$/;
      return url.test(conn.base_url || "") && (a !== "basic" || (conn.username && hasSecret(conn.password_ref, "password"))) && (a !== "bearer" || hasSecret(conn.token_ref, "token"))
        && (a !== "api_key" || (conn.api_key_name && hasSecret(conn.api_key_ref, "api-key"))) && (a !== "oauth2" || (url.test(conn.token_url || "") && conn.client_id && hasSecret(conn.client_secret_ref, "client-secret")));
    }
    if (c.type === "file") {
      if (!conn.root) return false;
      if (conn.kind === "local") return true;
      if (conn.kind === "s3") return /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/.test(conn.bucket || "") && Boolean(conn.access_key_id) && hasSecret(conn.secret_access_key_ref, "s3-secret")
        && (conn.endpoint === undefined || /^https?:\/\/[^\s/]+\/?$/.test(conn.endpoint));
      return Boolean(conn.host) && Boolean(conn.username) && (conn.kind !== "sftp" ? hasSecret(conn.password_ref, "password") || conn.username === "anonymous"
        : hasSecret(conn.password_ref, "password") || hasSecret(conn.private_key_ref, "private-key"));
    }
    if (c.type === "bacnet") {
      const ok = (x, lo, hi) => x === undefined || x === "" || (Number.isInteger(Number(x)) && Number(x) >= lo && Number(x) <= hi);
      return conn.devices?.length > 0 && conn.devices.every((d) => d.id && d.host && ok(d.port, 1, 65535) && ok(d.device_instance, 0, 4194302)
        && (d.network === undefined) === (d.mac === undefined) && ok(d.network, 1, 65534) && (d.mac === undefined || /^([0-9a-fA-F]{2}){1,7}$/.test(d.mac)))
        && new Set(conn.devices.map((d) => d.id)).size === conn.devices.length;
    }
    if (c.type === "snmp") {
      if (!conn.devices?.length || !conn.devices.every((d) => d.id && d.host)) return false;
      if (conn.version !== "3") return hasSecret(conn.community_ref, "community");
      const v3 = conn.v3 || {}, lvl = v3.security_level || "authPriv";
      return Boolean(v3.username) && (lvl === "noAuthNoPriv" || hasSecret(v3.auth_password_ref, "auth")) && (lvl !== "authPriv" || hasSecret(v3.priv_password_ref, "priv"));
    }
    return conn.devices?.length && (conn.transport === "tcp" ? conn.host : conn.serial?.device);
  }
  function setSnmpVersion(v) {
    const conn = st.cfg.connection;
    conn.version = v;
    if (v === "3") { delete conn.community_ref; conn.v3 = conn.v3 || {username: "", security_level: "authPriv", auth_protocol: "SHA-256", priv_protocol: "AES"}; }
    else { delete conn.v3; }
  }
  function connectionSummary(c) {
    const conn = c.connection;
    if (c.type === "udp") return `Listening on UDP ${conn.bind_host || "0.0.0.0"}:${conn.bind_port}${conn.syslog ? ` · syslog events from ${conn.syslog.min_severity}` : ""}`;
    if (c.type === "iec61850") {
      const reps = c.acquisition.reports || [];
      return `IED ${conn.ied_name} at ${conn.host}:${conn.port || 102}${conn.tls?.enabled ? " over TLS" : ""}${conn.acse_auth ? " · password" : ""} · ${reps.length ? `${reps.length} report(s): ${reps.map((r) => r.rcb_ref.split("/").pop()).join(", ")}` : "no reports (all values polled)"}`;
    }
    if (c.type === "iec104") {
      const a = c.acquisition, hs = conn.hosts || [];
      return `${hs.map((x) => `${x.host}:${x.port || 2404}`).join(" (redundant: ") + (hs.length > 1 ? ")" : "")}${conn.tls?.enabled ? " over TLS" : ""} · common address ${conn.common_addresses.join(", ")} · `
        + `interrogation ${a.gi_on_connect === false ? "" : "on connect"}${a.gi_period_s ? ` and every ${a.gi_period_s / 60} min` : ""} · counters ${a.counter_interrogation_period_s ? `every ${a.counter_interrogation_period_s / 60} min` : "not read"} · station time ${conn.device_time_zone || "UTC"}`;
    }
    if (c.type === "dnp3") {
      const a = c.acquisition, cp = a.class_polls || {};
      return `${conn.host}:${conn.port || 20000}${conn.tls?.enabled ? " over TLS" : ""} · master ${conn.master_address ?? 1} → outstation ${conn.outstation_address} · ${a.unsolicited ? "unsolicited reports" : `class polls ${[1, 2, 3].map((k) => cp[`class${k}_ms`] ? `${k}: ${cp[`class${k}_ms`] / 1000} s` : null).filter(Boolean).join(", ") || "off"}`} · integrity ${a.integrity_period_s ? `every ${a.integrity_period_s / 60} min` : "on connect only"}`;
    }
    if (c.type === "opcua") return `${conn.endpoint_url} · ${secLabel(conn)} · sign-in ${conn.auth || "anonymous"}${(conn.trusted_server_thumbprints || []).length ? ` · trusts ${conn.trusted_server_thumbprints.length} server certificate(s)` : ""}`;
    if (c.type === "mqtt") return `${conn.broker_url} · MQTT ${conn.protocol_version === "3.1.1" ? "3.1.1" : "5.0"} · ${conn.auth || "anonymous"}`;
    if (c.type === "coap") return `CoAP · ${(conn.devices || []).some((d) => d.security === "psk") ? "UDP and DTLS 1.2 PSK" : "UDP"} · read every ${c.acquisition.default_scan_ms / 1000} s, observed resources pushed · GET only`;
    if (c.type === "lwm2m") return `LwM2M server · ${[conn.port !== null ? `CoAP UDP ${conn.port ?? 5683}` : "", conn.dtls_port !== null ? `DTLS UDP ${conn.dtls_port ?? 5684}` : ""].filter(Boolean).join(", ")} on ${conn.bind_host || "0.0.0.0"} · read every ${c.acquisition.default_scan_ms / 1000} s · Read and Observe only`;
    if (c.type === "amqp") return `AMQP ${conn.version || "0-9-1"} · ${conn.tls?.enabled ? "amqps" : "amqp"}://${conn.host}:${conn.port || (conn.tls?.enabled ? 5671 : 5672)}${conn.vhost ? ` · ${conn.version === "1.0" ? "host" : "vhost"} ${conn.vhost}` : ""} · sign-in ${conn.auth || "plain"}${conn.username ? ` (${conn.username})` : ""} · consumes only, never publishes`;
    if (METER_TYPES.has(c.type)) return meterSummary(c);
    if (OG_TYPES.has(c.type)) return ogSummary(c);
    if (VM_TYPES.has(c.type)) return vmSummary(c);
    if (EN_TYPES.has(c.type)) return enSummary(c);
    if (IT_TYPES.has(c.type)) return itSummary(c);
    if (MF_TYPES.has(c.type)) return mfSummary(c);
    if (TR_TYPES.has(c.type)) return trSummary(c);
    if (DC_TYPES.has(c.type)) return dcSummary(c);
    if (VI_TYPES.has(c.type)) return viSummary(c);
    if (WL_TYPES.has(c.type)) return wlSummary(c);
    if (c.type === "camera") {
      const a = c.acquisition;
      return `${conn.onvif ? `ONVIF ${conn.tls?.enabled ? "https" : "http"}://${conn.host}:${conn.onvif_port ?? 80}` : "RTSP"}${conn.username ? ` · user ${conn.username}` : ""}`
        + ` · stream checked every ${a.default_scan_ms / 1000} s for ${a.stream_sample_s ?? 5} s${conn.profile_token ? ` · profile ${conn.profile_token}` : ""}`;
    }
    if (c.type === "knx") return conn.mode === "routing" ? `KNX IP routing · ${conn.multicast_group}:${conn.port || 3671} on ${conn.interface || "0.0.0.0"} · reads from ${conn.individual_address} · at most ${conn.reads_per_s ?? 5} reads/s`
      : `KNX IP tunnelling · ${conn.host}:${conn.port || 3671}${conn.nat === false ? "" : " · route back (NAT)"} · at most ${conn.reads_per_s ?? 5} reads/s · group reads only`;
    if (AREA_TYPES.has(c.type)) return `${AREA_SPEC[c.type].label} · ${c.type === "s7" ? `ISO-on-TCP port 102 · PDU up to ${conn.pdu_size ?? 960}` : c.type === "melsec" ? "MC protocol 3E binary" : "FINS"} · read every ${c.acquisition.default_scan_ms / 1000} s · reads only`;
    if (c.type === "enip") return `EtherNet/IP · TCP ${[...new Set((conn.devices || []).map((d) => d.port || 44818))].join(", ")} · read every ${c.acquisition.default_scan_ms / 1000} s${conn.batch === false ? "" : " · tags batched"} · unconnected reads only`;
    if (c.type === "profinet") return `PROFINET on ${conn.interface} · DCP Identify every ${conn.identify_interval_s ?? 30} s · diagnosis read every ${c.acquisition.default_scan_ms / 1000} s${conn.diagnosis_events === false ? "" : " · diagnosis events"} · no I/O, no writes`;
    if (c.type === "lon") return `LonWorks IP-852 · UDP ${conn.bind_port ?? 1628} · routers ${(conn.routers || []).map((r) => `${r.host}:${r.port || 1628}`).join(", ")} · domain ${conn.domain?.id || "(0-length)"}, this node ${conn.domain?.subnet}/${conn.domain?.node} · NV fetch only`;
    if (c.type === "hl7") return `HL7 v2 / MLLP · ${(conn.mode || "listen") === "listen" ? `listening on TCP ${conn.bind_host || "0.0.0.0"}:${conn.bind_port}` : `connects to ${conn.host}:${conn.port}`}${conn.tls?.enabled ? " · TLS" : ""} · acknowledgements ${conn.ack === "none" ? "off" : "on"} · patient IDs ${conn.privacy?.mode || "pseudonymize"}`;
    if (c.type === "astm") return `ASTM ${conn.framing === "none" ? "records" : "E1381 / E1394"} · ${conn.transport === "serial" ? `serial ${conn.serial?.device} ${conn.serial?.baud || 9600} baud` : conn.transport === "tcp_connect" ? `connects to ${conn.host}:${conn.port}` : `listening on TCP ${conn.bind_host || "0.0.0.0"}:${conn.bind_port}`} · patient IDs ${conn.privacy?.mode || "pseudonymize"}`;
    if (c.type === "sdc") return `IEEE 11073 SDC · ${(conn.devices || []).length} device(s) · read every ${c.acquisition.default_scan_ms / 1000} s${conn.tls?.enabled ? " · mutual TLS" : ""} · Get services only`;
    if (c.type === "fhir") return `FHIR R4 · ${conn.base_url} · sign-in ${(FHIR_AUTH.find(([k]) => k === (conn.auth || "none")) || [0, conn.auth])[1].toLowerCase()} · search only · patient IDs ${conn.privacy?.mode || "pseudonymize"}`;
    if (c.type === "sql") return `${(SQL_ENGINES.find(([k]) => k === conn.engine) || [0, conn.engine])[1]} at ${conn.host}:${conn.port || SQL_PORT[conn.engine]} · ${conn.engine === "oracle" ? "service" : "database"} ${conn.database} · user ${conn.username}${conn.tls?.enabled ? " · TLS" : ""} · times in ${conn.time_zone || "UTC"} · read-only queries`;
    if (c.type === "rest") return `${conn.base_url} · sign-in ${(REST_AUTH.find(([k]) => k === (conn.auth || "none")) || [0, conn.auth])[1].toLowerCase()} · GET only`;
    if (c.type === "file" && conn.kind === "s3") return `S3 bucket ${conn.bucket}${conn.root && conn.root !== "/" ? `/${conn.root.replace(/^\//, "")}` : ""} at ${conn.endpoint || `AWS ${conn.region || "us-east-1"}`} · key ${conn.access_key_id} · signed GET only`;
    if (c.type === "file") return `${(FILE_KINDS.find(([k]) => k === conn.kind) || [0, conn.kind])[1]}${conn.host ? ` ${conn.host}${conn.port ? ":" + conn.port : ""}` : ""} · folder ${conn.root}${conn.host_key_fingerprint ? " · server key pinned" : ""} · read-only`;
    if (c.type === "bacnet") {
      const a = c.acquisition;
      return `BACnet/IP · ${a.cov ? `change-of-value subscriptions (renewed every ${Math.round((a.cov_lifetime_s || 300) * 2 / 3 / 60)} min), other values ` : ""}read every ${a.default_scan_ms / 1000} s`
        + `${a.read_status_flags === false ? "" : " · status flags as quality"} · timeout ${conn.apdu_timeout_ms ?? 3000} ms, ${conn.retries ?? 2} retries${conn.local_port ? ` · UDP port ${conn.local_port}` : ""}`;
    }
    if (c.type === "snmp") return `SNMP ${conn.version === "3" ? `v3 · user ${conn.v3?.username} · ${conn.v3?.security_level}` : "v" + conn.version + " · community"} · port ${conn.port || 161}${conn.traps ? ` · traps on UDP ${conn.traps.bind_port}` : ""}`;
    return conn.transport === "tcp" ? `${conn.host}:${conn.port}` : `${conn.serial?.device} · ${conn.serial?.baud} baud`;
  }
  function devicesSummary(c) {
    const conn = c.connection;
    if (c.type === "udp") return conn.senders.map((x) => `${x.id} (${x.host})`).join(", ");
    if (c.type === "snmp") return conn.devices.map((d) => `${d.id} (${d.host}${d.port ? ":" + d.port : ""})`).join(", ");
    if (c.type === "camera") return conn.onvif ? `ONVIF camera at ${conn.host}` : `RTSP stream ${String(conn.rtsp_url).replace(/\/\/[^@/]*@/, "//")}`;
    if (c.type === "bacnet") return conn.devices.map((d) => `${d.id} (${d.host}${d.port ? ":" + d.port : ""}${d.device_instance !== undefined ? `, device ${d.device_instance}` : ""}${d.network ? `, network ${d.network} MAC ${d.mac}` : ""})`).join(", ");
    if (c.type === "opcua") return "OPC UA server";
    if (c.type === "hl7" || c.type === "astm") return (conn.senders || []).map((x) => `${x.id} (${x.host})`).join(", ") || (conn.host ? `${conn.host}:${conn.port}` : conn.serial?.device || "");
    if (c.type === "sdc") return conn.devices.map((d) => `${d.id} (${d.epr || d.address})`).join(", ");
    if (c.type === "knx") return `${new Set(c.points.map((p) => p.address.group_address)).size} group address(es)`;
    if (c.type === "s7") return conn.devices.map((d) => `${d.id} (${d.host}, ${d.remote_tsap ? `TSAP ${d.local_tsap || "0100"} → ${d.remote_tsap}` : `rack ${d.rack ?? 0} slot ${d.slot ?? S7_SLOT[d.cpu] ?? 1}`})`).join(", ");
    if (c.type === "melsec" || c.type === "fins") return conn.devices.map((d) => `${d.id} (${d.host}:${d.port || AREA_SPEC[c.type].port} ${(d.transport || (c.type === "melsec" ? "tcp" : "udp")).toUpperCase()}${d.dest_node !== undefined ? `, node ${d.dest_node}` : ""})`).join(", ");
    if (c.type === "enip") return conn.devices.map((d) => `${d.id} (${d.host}${d.slot !== undefined ? `, slot ${d.slot}` : ""}, ${d.kind || "logix"})`).join(", ");
    if (c.type === "profinet") return conn.devices.map((d) => `${d.id} (${d.name_of_station})`).join(", ");
    if (c.type === "lon") return conn.devices.map((d) => `${d.id} (${d.neuron_id ? `neuron ${d.neuron_id}` : `${d.subnet}/${d.node}`})`).join(", ");
    if (c.type === "fhir") return (c.acquisition.searches || []).map((s) => `${s.id}: Observation?${queryText(s.params)} (${s.mode === "history" ? "every value" : "newest"})`).join(", ") || "no searches";
    if (c.type === "sql") return (c.acquisition.queries || []).map((q) => `${q.id} (${q.shape || "wide"}${q.scan_ms ? `, every ${q.scan_ms / 1000} s` : ""})`).join(", ") || "no queries";
    if (c.type === "rest") return (c.acquisition.requests || []).map((r) => `${r.id} GET ${r.path}${r.query ? "?" + queryText(r.query) : ""}`).join(", ") || "no requests";
    if (c.type === "file") return (c.acquisition.files || []).map((f) => `${f.id}: ${f.pattern} (${f.format || "csv"}, ${f.mode === "new_rows" ? "new rows" : "newest file"})`).join(", ") || "no file entries";
    if (c.type === "dnp3") return `DNP3 outstation ${c.connection.outstation_address}`;
    if (c.type === "iec61850") return `IED ${c.connection.ied_name}`;
    if (c.type === "iec104") return `IEC 104 station, common address ${c.connection.common_addresses.join(", ")}`;
    if (c.type === "mqtt") return `Subscribed to ${conn.subscriptions.map((x) => x.topic_filter).join(", ")}`;
    if (c.type === "coap") return conn.devices.map((d) => `${d.id} (${d.host}:${d.port || (d.security === "psk" ? 5684 : 5683)}${d.security === "psk" ? `, PSK ${d.psk_identity}` : ""})`).join(", ");
    if (c.type === "lwm2m") return conn.devices.map((d) => `${d.id} (${d.endpoint}${(d.security || "psk") === "psk" ? `, PSK ${d.psk_identity}` : ", no security"})`).join(", ");
    if (METER_TYPES.has(c.type)) return meterDevicesSummary(c);
    if (OG_TYPES.has(c.type)) return ogDevicesSummary(c);
    if (VM_TYPES.has(c.type)) return vmDevicesSummary(c);
    if (EN_TYPES.has(c.type)) return enDevicesSummary(c);
    if (IT_TYPES.has(c.type)) return itDevicesSummary(c);
    if (MF_TYPES.has(c.type)) return mfDevicesSummary(c);
    if (TR_TYPES.has(c.type)) return trDevicesSummary(c);
    if (DC_TYPES.has(c.type)) return dcDevicesSummary(c);
    if (VI_TYPES.has(c.type)) return viDevicesSummary(c);
    if (WL_TYPES.has(c.type)) return wlDevicesSummary(c);
    if (c.type === "amqp") return conn.sources.map((s) => s.address ? `${s.address}${s.selector ? ` [${s.selector}]` : ""}${s.browse ? " (copy)" : ""}` : s.queue ? `queue ${s.queue}` : `exchange ${s.exchange} (${(s.binding_keys || ["#"]).join(", ")})`).join(", ");
    return conn.devices.map((d) => `${d.id} (unit ${d.unit_id})`).join(", ");
  }

  // ---------------- simulated devices of the demo
  function demoBoxFor(type) {
    const conn = st.cfg.connection || {};
    const list = (catalog.demo?.devices || []).filter((d) => (d.type || "modbus") === type
      && (type !== "grpc" || (d.connection?.mode || "gnmi") === (conn.mode || "gnmi")) && (type !== "file" || (d.kind === "s3") === (conn.kind === "s3")));
    if (!list.length || st.mode === "edit") return null;
    const where = (d) => type === "udp" ? `sends to UDP port ${d.bind_port} from ${d.senders.map((x) => x.host).join(", ")}`
      : type === "snmp" ? `${d.devices.map((x) => `${x.host}:${x.port}`).join(", ")} · community "${d.community}"${d.v3 ? ` · v3 user ${d.v3.username}` : ""}`
      : type === "mqtt" ? `broker ${d.broker_url} · ${d.subscriptions.map((x) => x.topic_filter).join(", ")}`
      : type === "coap" ? `${d.devices.map((x) => `${x.host}:${x.port}${x.security === "psk" ? ` DTLS, identity ${x.psk_identity}` : " UDP"}`).join(", ")} · ${d.description}`
      : type === "lwm2m" ? `server on UDP ${d.port} / DTLS ${d.dtls_port} · ${d.devices.map((x) => x.endpoint).join(", ")} · ${d.description}`
      : type === "amqp" ? `AMQP ${d.version} ${d.host}:${d.port} · ${d.description}`
      : METER_TYPES.has(type) ? meterDemoWhere(d)
      : OG_TYPES.has(type) || VM_TYPES.has(type) || EN_TYPES.has(type) || IT_TYPES.has(type) || MF_TYPES.has(type) || TR_TYPES.has(type) || DC_TYPES.has(type) || VI_TYPES.has(type) || WL_TYPES.has(type) ? `${d.description}`
      : type === "iec61850" ? `${d.host}:${d.port} · IED ${d.ied_name} · ${d.description}`
      : type === "camera" ? `${d.onvif ? `ONVIF ${d.host}:${d.onvif_port}, user ${d.username}` : d.rtsp_url}${d.probe_address ? ` · find cameras at ${d.probe_address}` : ""} · ${d.description}`
      : type === "knx" ? `${d.mode === "routing" ? `routing ${d.multicast_group}:${d.port}` : `tunnel ${d.host}:${d.port}`} · ${d.description}`
      : AREA_TYPES.has(type) ? `${d.devices.map((x) => `${x.host}:${x.port || AREA_SPEC[type].port}${x.transport ? " " + x.transport.toUpperCase() : ""}${x.slot !== undefined ? ` slot ${x.slot}` : ""}`).join(", ")} · ${d.description}`
      : type === "enip" ? `${d.devices.map((x) => `${x.host}:${x.port || 44818}${x.slot !== undefined ? ` slot ${x.slot}` : ""} (${x.kind})`).join(", ")} · ${d.description}`
      : type === "profinet" ? `interface ${d.interface} · ${d.devices.map((x) => x.name_of_station).join(", ")} · ${d.description}`
      : type === "lon" ? `router ${d.routers.map((r) => `${r.host}:${r.port}`).join(", ")} · domain ${d.domain.id} · ${d.description}`
      : type === "hl7" ? `${d.description}${d.bind_port ? ` · sends to port ${d.bind_port} from ${d.senders.map((x) => x.host).join(", ")}` : ""}`
      : type === "astm" ? `${d.description}${d.bind_port ? ` · sends to port ${d.bind_port} from ${d.senders.map((x) => x.host).join(", ")}` : ""}`
      : type === "sdc" ? `${d.devices.map((x) => x.epr).join(", ")} · ${d.description}`
      : type === "fhir" ? `${d.base_url} · ${d.auth} · ${d.description}`
      : type === "sql" ? `${d.engine_label} ${d.host}:${d.port} · ${d.database}, user ${d.username} · ${d.description}`
      : type === "rest" ? `${d.base_url} · ${d.auth} · ${d.description}`
      : type === "file" && d.kind === "s3" ? `S3 bucket ${d.bucket} at ${d.endpoint}, key ${d.access_key_id} · ${d.description}`
      : type === "file" ? `${d.kind === "local" ? `folder ${d.root}` : `${d.kind.toUpperCase()} ${d.host}:${d.port}, user ${d.username}`} · ${d.description}`
      : type === "bacnet" ? `${d.devices.map((x) => `${x.id} ${x.host}:${x.port}${x.network ? ` (network ${x.network}, MAC ${x.mac})` : ""}`).join(", ")} · ${d.description}`
      : type === "iec104" ? `${d.host}:${d.port} · common address ${d.common_addresses.join(", ")} · ${d.description}`
      : type === "dnp3" ? `${d.host}:${d.port} · outstation ${d.outstation_address}, master ${d.master_address} · ${d.description}`
      : type === "opcua" ? `${d.endpoint_url} · ${d.security_policy}/${d.security_mode} · user "${d.username}" — test, then trust the server certificate`
      : `${d.host}:${d.port}, unit ${d.unit_id}`;
    return h("aside", {class: "demo-box"}, h("b", {}, "Demo: simulated devices you can connect to"),
      list.map((d) => h("div", {class: "demo-dev"}, h("span", {}, `${d.name} — ${where(d)}`),
        h("button", {type: "button", class: "btn", onclick: () => useDemo(d)}, "Use these settings"))));
  }
  function useDemoOther(d) {
    const c = st.cfg, conn = c.connection;
    if (!c.name) { c.name = d.name; if (!st.idEdited) c.source_id = slug(d.name); }
    if (!c.site) c.site = catalog.demo.site;
    if (d.type === "udp") {
      Object.assign(conn, {bind_host: "127.0.0.1", bind_port: d.bind_port, senders: d.senders.map((x) => ({...x}))});
    } else if (d.type === "iec61850") {
      Object.assign(conn, {host: d.host, port: d.port, ied_name: d.ied_name});
      if (d.reports) c.acquisition.reports = d.reports.map((x) => ({...x}));
      if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
    } else if (d.type === "bacnet") {
      conn.devices = d.devices.map((x) => ({...x}));
    } else if (d.type === "knx") {
      for (const k of ["host", "nat", "multicast_group", "interface", "individual_address"]) delete conn[k];
      Object.assign(conn, d.mode === "routing" ? {mode: "routing", port: d.port, multicast_group: d.multicast_group, interface: d.interface, individual_address: d.individual_address}
        : {mode: "tunnel", host: d.host, port: d.port, nat: true});
      if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
    } else if (AREA_TYPES.has(d.type)) {
      conn.devices = d.devices.map((x) => ({...x}));
      if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {device: d.devices[0].id, ...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
    } else if (d.type === "enip") {
      conn.devices = d.devices.map((x) => ({...x}));
      if (d.probe_address) st.enipProbe = d.probe_address;
    } else if (d.type === "profinet") {
      Object.assign(conn, {interface: d.interface, devices: d.devices.map((x) => ({...x})), ...(d.rpc_port ? {rpc_port: d.rpc_port} : {})});
    } else if (d.type === "lon") {
      Object.assign(conn, {bind_port: d.bind_port ?? 1628, routers: d.routers.map((r) => ({...r})), domain: {...d.domain}, devices: d.devices.map((x) => ({...x}))});
    } else if (d.type === "hl7" || d.type === "astm") {
      for (const k of ["host", "port", "serial", "tls"]) delete conn[k];
      Object.assign(conn, {...(d.type === "hl7" ? {mode: "listen"} : {transport: "tcp_listen"}), bind_host: d.bind_host || "127.0.0.1", bind_port: d.bind_port, senders: d.senders.map((x) => ({...x})), time_zone: d.time_zone || "UTC"});
    } else if (d.type === "sdc") {
      conn.devices = d.devices.map((x) => ({...x}));
      if (d.discovery_timeout_s) conn.discovery_timeout_s = d.discovery_timeout_s;
    } else if (d.type === "fhir") {
      for (const k of ["username", "password_ref", "token_ref", "token_url", "client_id", "client_secret_ref", "private_key_ref", "key_id", "scope", "tls"]) delete conn[k];
      Object.assign(conn, {base_url: d.base_url, auth: d.auth, time_zone: d.time_zone || "UTC", ...(d.connection || {})});
      Object.assign(st.secrets, d.secrets || {});
      if (d.searches) c.acquisition.searches = d.searches.map((s) => ({...s}));
    } else if (d.type === "sql") {
      Object.assign(conn, {engine: d.engine, host: d.host, port: d.port, database: d.database, username: d.username});
      st.secrets.password = d.password;
      if (d.queries && !(c.acquisition.queries || []).length) c.acquisition.queries = d.queries.map((q) => ({...q}));
    } else if (d.type === "rest") {
      for (const k of ["username", "password_ref", "token_ref", "api_key_name", "api_key_in", "api_key_ref", "token_url", "client_id", "client_secret_ref", "scope"]) delete conn[k];
      Object.assign(conn, {base_url: d.base_url, auth: d.auth, ...(d.connection || {})});
      Object.assign(st.secrets, d.secrets || {});
      if (d.requests) c.acquisition.requests = d.requests.map((r) => ({...r}));
    } else if (d.type === "file" && d.kind === "s3") {
      for (const k of ["host", "port", "username", "password_ref", "private_key_ref", "host_key_fingerprint", "tls", ...S3_FIELDS]) delete conn[k];
      Object.assign(conn, {kind: "s3", root: d.root, bucket: d.bucket, region: d.region, endpoint: d.endpoint, access_key_id: d.access_key_id, time_zone: d.time_zone || "UTC"});
      st.secrets["s3-secret"] = d.secret_access_key;
      if (d.files) c.acquisition.files = d.files.map((f) => ({...f}));
    } else if (d.type === "file") {
      for (const k of ["host", "port", "username", "password_ref", "private_key_ref", "host_key_fingerprint", "tls", ...S3_FIELDS]) delete conn[k];
      Object.assign(conn, {kind: d.kind, root: d.root, time_zone: d.time_zone || "UTC", ...(d.kind !== "local" ? {host: d.host, port: d.port, username: d.username} : {}), ...(d.kind === "ftps" ? {tls: {enabled: true, insecure_skip_verify: true}} : {})});
      if (d.password) st.secrets.password = d.password;
      if (d.files) c.acquisition.files = d.files.map((f) => ({...f}));
    } else if (d.type === "camera") {
      Object.assign(conn, {host: d.host, onvif: d.onvif, username: d.username, ...(d.onvif ? {onvif_port: d.onvif_port} : {rtsp_url: d.rtsp_url})});
      if (!d.onvif) delete conn.onvif_port;
      st.secrets.password = d.password;
      st.probeAddress = d.probe_address || st.probeAddress;
    } else if (d.type === "iec104") {
      Object.assign(conn, {hosts: [{host: d.host, port: d.port}], common_addresses: [...d.common_addresses], device_time_zone: d.device_time_zone || "UTC"});
    } else if (d.type === "dnp3") {
      Object.assign(conn, {host: d.host, port: d.port, outstation_address: d.outstation_address, master_address: d.master_address});
    } else if (d.type === "opcua") {
      Object.assign(conn, {endpoint_url: d.endpoint_url, security_policy: d.security_policy, security_mode: d.security_mode});
      if (d.username) { conn.auth = "username"; conn.username = d.username; st.secrets.password = d.password; } else { conn.auth = "anonymous"; delete conn.username; }
    } else if (d.type === "mqtt") {
      Object.assign(conn, {broker_url: d.broker_url, subscriptions: d.subscriptions.map((x) => ({...x}))});
    } else if (d.type === "coap" || d.type === "lwm2m") {
      conn.devices = d.devices.map(({psk, ...x}) => ({...x}));
      d.devices.forEach((x) => { if (x.psk) st.secrets[`psk-${x.id}`] = x.psk; });
      if (d.type === "lwm2m") Object.assign(conn, {bind_host: "127.0.0.1", port: d.port, dtls_port: d.dtls_port});
      if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {device: d.devices[0].id, ...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
    } else if (METER_TYPES.has(d.type)) {
      meterUseDemo(d);
    } else if (OG_TYPES.has(d.type)) {
      ogUseDemo(d);
    } else if (VM_TYPES.has(d.type)) {
      vmUseDemo(d);
    } else if (EN_TYPES.has(d.type)) {
      enUseDemo(d);
    } else if (IT_TYPES.has(d.type)) {
      itUseDemo(d);
    } else if (MF_TYPES.has(d.type)) {
      mfUseDemo(d);
    } else if (TR_TYPES.has(d.type) || DC_TYPES.has(d.type) || VI_TYPES.has(d.type) || WL_TYPES.has(d.type)) {
      trUseDemo(d);
    } else if (d.type === "amqp") {
      for (const k of ["tls", "vhost"]) delete conn[k];
      Object.assign(conn, {version: d.version, host: d.host, port: d.port, auth: "plain", username: d.username, sources: d.sources.map((x) => ({...x}))});
      st.secrets.password = d.password;
      if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
    } else {
      conn.port = d.devices[0].port;
      conn.devices = d.devices.map((x) => ({id: x.id, host: x.host, ...(x.port !== conn.port ? {port: x.port} : {}), name: x.name}));
      if (d.trap_port && !conn.traps) conn.traps = {bind_host: "127.0.0.1", bind_port: d.trap_port};
      if (conn.version === "3" && d.v3) {
        conn.v3 = {username: d.v3.username, security_level: "authPriv", auth_protocol: d.v3.auth_protocol, priv_protocol: "AES"};
        st.secrets.auth = d.v3.auth_password; st.secrets.priv = d.v3.priv_password; st.secrets["trap-community"] = d.community;
      } else st.secrets.community = d.community;
    }
    st.demoDevice = d;
    render();
  }

  // ---------------- passwords: kept by the edge node, referenced by name in the configuration (spec section 3)
  function secretTargets() {
    const conn = st.cfg.connection, out = [];
    if (st.cfg.type === "mqtt") {
      if (conn.auth === "username") out.push(["password", conn, "password_ref"]);
      if (String(conn.broker_url).startsWith("mqtts")) out.push(["ca-cert", conn, "ca_cert_ref"]);
      if (conn.auth === "certificate") out.push(["client-cert", conn, "client_cert_ref"], ["client-key", conn, "client_key_ref"]);
      return out;
    }
    if (st.cfg.type === "coap" || st.cfg.type === "lwm2m") {
      for (const d of conn.devices || []) if ((d.security || (st.cfg.type === "lwm2m" ? "psk" : "none")) === "psk") out.push([`psk-${d.id}`, d, "psk_key_ref"]);
      return out;
    }
    if (METER_TYPES.has(st.cfg.type)) return meterSecretTargets(conn, out);
    if (OG_TYPES.has(st.cfg.type)) return ogSecretTargets(conn, out);
    if (EN_TYPES.has(st.cfg.type)) return enSecretTargets(conn, out);
    if (IT_TYPES.has(st.cfg.type)) return itSecretTargets(conn, out);
    if (MF_TYPES.has(st.cfg.type)) return mfSecretTargets(conn, out);
    if (TR_TYPES.has(st.cfg.type)) return trSecretTargets(conn, out);
    if (DC_TYPES.has(st.cfg.type)) return dcSecretTargets(conn, out);
    if (VI_TYPES.has(st.cfg.type)) return viSecretTargets(conn, out);
    if (WL_TYPES.has(st.cfg.type)) return wlSecretTargets(conn, out);
    if (st.cfg.type === "amqp") {
      if ((conn.auth || "plain") === "plain") out.push(["password", conn, "password_ref"]);
      if (conn.tls?.enabled) out.push(["ca-cert", conn.tls, "ca_cert_ref"], ["client-cert", conn.tls, "client_cert_ref"], ["client-key", conn.tls, "client_key_ref"]);
      return out;
    }
    if (st.cfg.type === "iec61850") {
      if (conn.acse_auth) out.push(["password", conn.acse_auth, "password_ref"]);
      if (conn.tls?.enabled) out.push(["ca-cert", conn.tls, "ca_cert_ref"], ["client-cert", conn.tls, "client_cert_ref"], ["client-key", conn.tls, "client_key_ref"]);
      return out;
    }
    if (st.cfg.type === "dnp3" || st.cfg.type === "iec104") {
      if (conn.tls?.enabled) out.push(["ca-cert", conn.tls, "ca_cert_ref"], ["client-cert", conn.tls, "client_cert_ref"], ["client-key", conn.tls, "client_key_ref"]);
      return out;
    }
    if (st.cfg.type === "sql") {
      out.push(["password", conn, "password_ref"]);
      if (conn.tls?.enabled) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
      return out;
    }
    if (st.cfg.type === "rest") {
      const a = conn.auth || "none";
      if (a === "basic") out.push(["password", conn, "password_ref"]);
      if (a === "bearer") out.push(["token", conn, "token_ref"]);
      if (a === "api_key") out.push(["api-key", conn, "api_key_ref"]);
      if (a === "oauth2") out.push(["client-secret", conn, "client_secret_ref"]);
      if (conn.tls) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
      return out;
    }
    if (st.cfg.type === "file" && conn.kind === "s3") {
      out.push(["s3-secret", conn, "secret_access_key_ref"], ["s3-token", conn, "session_token_ref"]);
      if (conn.tls) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
      return out;
    }
    if (st.cfg.type === "file") {
      if (conn.kind !== "local") out.push(["password", conn, "password_ref"]);
      if (conn.kind === "sftp") out.push(["private-key", conn, "private_key_ref"]);
      if (conn.kind === "ftps" && conn.tls) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
      return out;
    }
    if (MED_TYPES.has(st.cfg.type)) {
      const t = st.cfg.type, a = conn.auth || "none";
      if (t === "fhir" && a === "basic") out.push(["password", conn, "password_ref"]);
      if (t === "fhir" && a === "bearer") out.push(["token", conn, "token_ref"]);
      if (t === "fhir" && a === "oauth2") out.push(["client-secret", conn, "client_secret_ref"]);
      if (t === "fhir" && a === "smart_backend") out.push(["private-key", conn, "private_key_ref"]);
      if (t === "fhir" && conn.tls) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
      if (t !== "fhir" && conn.tls?.enabled) out.push(["ca-cert", conn.tls, "ca_cert_ref"], ["client-cert", conn.tls, "client_cert_ref"], ["client-key", conn.tls, "client_key_ref"]);
      if (conn.privacy?.mode === "pseudonymize") out.push(["pseudonym-key", conn.privacy, "key_ref"]);
      return out;
    }
    if (st.cfg.type === "camera") {
      if (conn.username) out.push(["password", conn, "password_ref"]);
      if (conn.tls?.enabled) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
      return out;
    }
    if (st.cfg.type === "opcua") {
      if (conn.auth === "username") out.push(["password", conn, "password_ref"]);
      if (conn.auth === "certificate") out.push(["user-cert", conn, "user_cert_ref"], ["user-key", conn, "user_key_ref"]);
      return out;
    }
    if (st.cfg.type !== "snmp") return out;
    if (conn.version === "3") { out.push(["auth", conn.v3, "auth_password_ref"], ["priv", conn.v3, "priv_password_ref"]); }
    else out.push(["community", conn, "community_ref"]);
    if (conn.traps && conn.version === "3") out.push(["trap-community", conn.traps, "community_ref"]);
    return out;
  }
  async function storeSecrets() {
    const done = {};                                   // one secret may serve several objects (e.g. the passphrase of several SRT streams)
    for (const [kind, obj, key] of secretTargets()) {
      if (done[kind]) { obj[key] = done[kind]; continue; }
      const value = st.secrets[kind];
      if (!value) continue;
      if (!catalog.secrets) { return "This installation keeps passwords on the edge nodes: enter the secret's file name instead."; }
      const name = `${st.cfg.source_id || "source"}-${kind}`;
      const r = await api(`/api/secrets/${encodeURIComponent(name)}`, "PUT", {value});
      if (r.status !== 204) return `Could not store the ${kind} password: ${errText(r)}`;
      obj[key] = name;
      done[kind] = name;
      if (!storedSecrets.includes(name)) storedSecrets.push(name);
      delete st.secrets[kind];
    }
    return null;
  }
  function secretField(label, kind, obj, key, help, optional = false) {
    if (!catalog.secrets) return field(`${label} (secret file name)`, inp(`f-${kind}`, obj[key], (v) => { obj[key] = v; }, {placeholder: "file name in the edge node's secrets folder"}), help);
    const saved = obj[key] && storedSecrets.includes(obj[key]);
    return field(label, h("input", {id: `f-${kind}`, type: "password", autocomplete: "new-password", value: st.secrets[kind] || "",
      placeholder: saved ? "•••••• saved (type to replace)" : optional ? "optional" : "required",
      oninput: (e) => { st.secrets[kind] = e.target.value; rerenderKeepFocus(); }}), help);
  }

  // ---------------- step 2: UDP listener
  function udpConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    const listen = h("fieldset", {}, h("legend", {}, "Listening (the devices send to the edge node)"), h("div", {class: "form-grid"},
      field("Listen on address", inp("f-bind-host", conn.bind_host, (v) => { conn.bind_host = v; }, {placeholder: "0.0.0.0 = all"}), "0.0.0.0 listens on every network card of the edge node."),
      field("UDP port", inp("f-bind-port", conn.bind_port, (v) => { conn.bind_port = v; }, {type: "number", min: 1, max: 65535}),
        "Use 1024 or higher (e.g. 5514); the edge node can map syslog 514 to it."),
      field("Silent sender after (s)", inp("f-silence", conn.silence_timeout_s ?? 60, (v) => { conn.silence_timeout_s = v; }, {type: "number", min: 0, max: 86400}),
        "No datagram for this long → the sender's tags turn Bad (no communication). 0 = never.")));
    const rows = conn.senders.map((x, i) => h("tr", {},
      h("td", {}, inp(`s-id-${i}`, x.id, (v) => { renameDevice(x.id, v); x.id = v; }, {"aria-label": `Sender ${i + 1} ID`})),
      h("td", {}, inp(`s-host-${i}`, x.host, (v) => { x.host = v.trim(); }, {"aria-label": `Sender ${i + 1} address`, placeholder: "10.20.1.15 or 10.20.1.0/24"})),
      h("td", {}, inp(`s-name-${i}`, x.name, (v) => { x.name = v; }, {"aria-label": `Sender ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, conn.senders.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { conn.senders.splice(i, 1); render(); }}, "Remove") : null)));
    const senders = h("fieldset", {}, h("legend", {}, "Senders (devices allowed to send)"),
      h("p", {class: "muted small"}, "Datagrams from any other address are dropped. A network (CIDR) covers several devices, e.g. all switches sending syslog."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Sender ID", "IP address or network", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", onclick: () => { conn.senders.push({id: `sender-${conn.senders.length + 1}`, host: "", name: ""}); render(); }}, "Add sender"));
    const sys = conn.syslog;
    const syslog = h("fieldset", {}, h("legend", {}, "Syslog"), h("div", {class: "form-grid"},
      field("Syslog messages become events", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-syslog", checked: Boolean(sys),
        onchange: (e) => { if (e.target.checked) conn.syslog = {min_severity: "warning"}; else delete conn.syslog; render(); }}), " Yes, show them in the Events list")),
      sys ? field("From severity", sel("f-syslog-sev", sys.min_severity, SEVERITIES.map((x) => [x, x]), (v) => { sys.min_severity = v; }), "Warning and more severe is a good start.") : null));
    const timing = h("fieldset", {}, h("legend", {}, "Test"), h("div", {class: "form-grid"},
      field("Listen time for the test (ms)", inp("f-timeout", acq.request_timeout_ms, (v) => { acq.request_timeout_ms = v; }, {type: "number", min: 1000, max: 30000}))));
    return [listen, senders, syslog, timing];
  }

  // ---------------- step 2: SNMP manager
  function snmpConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, v3 = conn.v3 || {};
    const access = h("fieldset", {}, h("legend", {}, "SNMP access (read-only)"), h("div", {class: "form-grid"},
      field("Version", sel("f-snmp-ver", conn.version, [["1", "v1"], ["2c", "v2c"], ["3", "v3 (secure)"]], (v) => { setSnmpVersion(v); }),
        conn.version === "3" ? "User name and passwords; traffic is authenticated and encrypted." : "Community string; prefer v3 where the device supports it."),
      field("Port", inp("f-snmp-port", conn.port ?? 161, (v) => { conn.port = v; }, {type: "number", min: 1, max: 65535})),
      conn.version !== "3" ? secretField("Community", "community", conn, "community_ref", "The read-only community, e.g. public. Stored on the edge node, never in the configuration.") : null),
      conn.version === "3" ? h("div", {class: "form-grid"},
        field("User name", inp("f-v3-user", v3.username, (v) => { v3.username = v; })),
        field("Security level", sel("f-v3-level", v3.security_level || "authPriv", [["authPriv", "Authentication + encryption"], ["authNoPriv", "Authentication only"], ["noAuthNoPriv", "None"]], (v) => { v3.security_level = v; })),
        v3.security_level !== "noAuthNoPriv" ? field("Authentication", sel("f-v3-auth", v3.auth_protocol || "SHA-256", ["SHA-256", "SHA-512", "SHA-384", "SHA-224", "SHA", "MD5"].map((x) => [x, x]), (v) => { v3.auth_protocol = v; })) : null,
        v3.security_level !== "noAuthNoPriv" ? secretField("Authentication password", "auth", v3, "auth_password_ref", "At least 8 characters.") : null,
        v3.security_level === "authPriv" ? field("Encryption", sel("f-v3-priv", "AES", [["AES", "AES-128"]], () => { v3.priv_protocol = "AES"; })) : null,
        v3.security_level === "authPriv" ? secretField("Encryption password", "priv", v3, "priv_password_ref") : null) : null);
    const rows = conn.devices.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {"aria-label": `Device ${i + 1} address`, placeholder: "10.30.1.1 or switch-1.local"})),
      h("td", {}, inp(`d-port-${i}`, d.port ?? "", (v) => { if (v === "" || v === conn.port) delete d.port; else d.port = v; }, {type: "number", min: 1, max: 65535, "aria-label": `Device ${i + 1} port`, placeholder: String(conn.port ?? 161)})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, conn.devices.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { conn.devices.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "Devices (switches, servers, UPSs…)"),
      h("p", {class: "muted small"}, "All devices of this source share the access settings above."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "IP address or host name", "Port", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", onclick: () => { conn.devices.push({id: `device-${conn.devices.length + 1}`, host: "", name: ""}); render(); }}, "Add device"));
    const traps = conn.traps;
    const timing = h("fieldset", {}, h("legend", {}, "Polling and traps"), h("div", {class: "form-grid"},
      field("Read every (ms)", inp("f-scan", acq.default_scan_ms, (v) => { acq.default_scan_ms = v; }, {type: "number", min: 1000}), "10–60 s is usual for IT equipment."),
      field("Response timeout (ms)", inp("f-timeout", acq.request_timeout_ms, (v) => { acq.request_timeout_ms = v; }, {type: "number", min: 100})),
      field("Retries", inp("f-retries", conn.retries ?? 1, (v) => { conn.retries = v; }, {type: "number", min: 0, max: 5})),
      field("Receive traps", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-traps", checked: Boolean(traps),
        onchange: (e) => { if (e.target.checked) conn.traps = {bind_host: "0.0.0.0", bind_port: 10162}; else delete conn.traps; render(); }}), " Alarms the devices send (link down, on battery…) become events")),
      traps ? field("Trap UDP port", inp("f-trap-port", traps.bind_port, (v) => { traps.bind_port = v; }, {type: "number", min: 1, max: 65535}), "Point the devices' trap destination here (the edge node maps 162 to it).") : null,
      traps && conn.version === "3" ? secretField("Trap community (v1/v2c traps)", "trap-community", traps, "community_ref",
        "Devices often still send v1/v2c traps; leave empty to ignore them.", true) : null));
    return [access, devices, timing];
  }


  // ---------------- step 2: MQTT subscriber
  function secretArea(label, kind, obj, key, help) {
    if (!catalog.secrets) return field(`${label} (secret file name)`, inp(`f-${kind}`, obj[key], (v) => { obj[key] = v; }), help);
    const saved = obj[key] && storedSecrets.includes(obj[key]);
    return field(label, h("textarea", {id: `f-${kind}`, rows: 3, class: "mono", spellcheck: "false", value: st.secrets[kind] || "",
      placeholder: saved ? "saved (paste to replace)" : "-----BEGIN CERTIFICATE-----",
      oninput: (e) => { st.secrets[kind] = e.target.value; rerenderKeepFocus(); }}), help);
  }
  function mqttConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tls = String(conn.broker_url).startsWith("mqtts"), auth = conn.auth || "anonymous";
    const broker = h("fieldset", {}, h("legend", {}, "Broker (the client's MQTT server)"), h("div", {class: "form-grid"},
      field("Broker address", inp("f-broker", conn.broker_url, (v) => { conn.broker_url = v.trim(); }, {placeholder: "mqtts://broker.example.com:8883"}),
        "mqtt:// (port 1883) or mqtts:// with TLS (port 8883)."),
      field("MQTT version", sel("f-mqtt-ver", conn.protocol_version || "5", [["5", "5.0"], ["3.1.1", "3.1.1"]], (v) => { conn.protocol_version = v; })),
      field("Client ID", inp("f-client-id", conn.client_id, (v) => { if (v) conn.client_id = v; else delete conn.client_id; }, {placeholder: `opcare-${st.cfg.source_id || "source"}`}),
        "Leave empty for the default. Must be unique on the broker."),
      field("Sign-in", sel("f-mqtt-auth", auth, [["anonymous", "None (anonymous)"], ["username", "User name and password"], ["certificate", "Client certificate"]],
        (v) => { conn.auth = v; if (v !== "username") { delete conn.username; delete conn.password_ref; } if (v !== "certificate") { delete conn.client_cert_ref; delete conn.client_key_ref; } })),
      auth === "username" ? field("User name", inp("f-mqtt-user", conn.username, (v) => { conn.username = v; })) : null,
      auth === "username" ? secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration.") : null),
      tls ? h("div", {class: "form-grid"},
        secretArea("Broker CA certificate (PEM)", "ca-cert", conn, "ca_cert_ref", "Only if the broker uses a private CA. Empty = the system's trusted CAs."),
        auth === "certificate" ? secretArea("Client certificate (PEM)", "client-cert", conn, "client_cert_ref") : null,
        auth === "certificate" ? secretArea("Client private key (PEM)", "client-key", conn, "client_key_ref") : null,
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(conn.insecure_skip_verify),
          onchange: (e) => { if (e.target.checked) conn.insecure_skip_verify = true; else delete conn.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null);
    const rows = conn.subscriptions.map((x, i) => h("tr", {},
      h("td", {}, inp(`s-filter-${i}`, x.topic_filter, (v) => { x.topic_filter = v.trim(); }, {"aria-label": `Topic filter ${i + 1}`, placeholder: "meters/+/telemetry or spBv1.0/plant/#", class: "mono"})),
      h("td", {}, sel(`s-qos-${i}`, x.qos ?? 1, [[1, "QoS 1 (at least once)"], [0, "QoS 0 (at most once)"]], (v) => { x.qos = Number(v); })),
      h("td", {}, conn.subscriptions.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { conn.subscriptions.splice(i, 1); render(); }}, "Remove") : null)));
    const subs = h("fieldset", {}, h("legend", {}, "Subscriptions (topics to receive)"),
      h("p", {class: "muted small"}, "+ matches one level, # everything below. For Sparkplug B use spBv1.0/<group>/#. The connector only subscribes — it never publishes to the broker."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Topic filter", "Delivery", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", onclick: () => { conn.subscriptions.push({topic_filter: "", qos: 1}); render(); }}, "Add subscription"));
    const timing = h("fieldset", {}, h("legend", {}, "Connection"), h("div", {class: "form-grid"},
      field("Keep-alive (s)", inp("f-keepalive", conn.keepalive_s ?? 60, (v) => { conn.keepalive_s = v; }, {type: "number", min: 0, max: 3600})),
      field("Connect timeout (ms)", inp("f-timeout", acq.request_timeout_ms, (v) => { acq.request_timeout_ms = v; }, {type: "number", min: 500}))));
    return [broker, subs, timing];
  }

  // ---------------- step 3: MQTT tags
  const MQTT_FORMATS = [["json", "JSON field"], ["raw", "Plain value"], ["sparkplug_b", "Sparkplug B metric"]];
  function setMqttFormat(p, f) {
    const subs = st.cfg.connection.subscriptions.map((x) => x.topic_filter);
    const topic = (subs.find((x) => !x.startsWith("spBv1.0")) || "devices/1/data").replace(/\/#$/, "/value").replace(/\+/g, "1");
    const sp = (subs.find((x) => x.startsWith("spBv1.0/")) || "spBv1.0/group/#").split("/");
    p.address = f === "sparkplug_b" ? {format: f, group_id: sp[1] && sp[1] !== "#" && sp[1] !== "+" ? sp[1] : "group", edge_node_id: "node", metric: "Metric"}
      : f === "json" ? {format: f, topic, value_pointer: "/value"} : {format: f, topic};
  }
  function mqttWhere(p, i) {
    const a = p.address, set = (k, v) => { if (v === "" || v === undefined) delete a[k]; else a[k] = v; };
    if (a.format === "sparkplug_b") return [
      inp(`p-grp-${i}`, a.group_id, (v) => { a.group_id = v; }, {"aria-label": "Group", placeholder: "group", style: "width:90px"}),
      inp(`p-node-${i}`, a.edge_node_id, (v) => { a.edge_node_id = v; }, {"aria-label": "Edge node", placeholder: "edge node", style: "width:100px"}),
      inp(`p-dev-sp-${i}`, a.device_id, (v) => { set("device_id", v); }, {"aria-label": "Device", placeholder: "device (opt.)", style: "width:100px"}),
      inp(`p-metric-${i}`, a.metric, (v) => { a.metric = v; }, {"aria-label": "Metric", placeholder: "metric name"})];
    const out = [inp(`p-topic-${i}`, a.topic, (v) => { a.topic = v.trim(); }, {"aria-label": "Topic", placeholder: "meters/118/telemetry", class: "mono"})];
    if (a.format === "json") out.push(inp(`p-ptr-${i}`, a.value_pointer, (v) => { a.value_pointer = v; }, {"aria-label": "JSON pointer", placeholder: "/flow", style: "width:110px"}),
      inp(`p-tsp-${i}`, a.timestamp_pointer, (v) => { set("timestamp_pointer", v); if (v && !a.timestamp_format) a.timestamp_format = "rfc3339"; if (!v) delete a.timestamp_format; },
        {"aria-label": "Timestamp pointer", placeholder: "time /ts (opt.)", style: "width:100px"}),
      a.timestamp_pointer ? sel(`p-tsf-${i}`, a.timestamp_format || "rfc3339", [["rfc3339", "ISO text"], ["epoch_ms", "ms"], ["epoch_s", "s"]], (v) => { a.timestamp_format = v; }) : null);
    return out;
  }
  function step3mqtt() {
    const c = st.cfg;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, sel(`p-fmt-${i}`, p.address.format, MQTT_FORMATS, (v) => { setMqttFormat(p, v); })),
      h("td", {class: "where"}, h("div", {class: "inline"}, mqttWhere(p, i))),
      typeCell(p, i), ...scaleCells(p, i), removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const p = {tag_id: uniqueTag(`value-${c.points.length + 1}`), data_type: "float"}; setMqttFormat(p, "json"); c.points.push(p); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => discover({listen_s: 8})}, st.browse?.busy ? "Listening…" : "Listen & pick values"),
      h("span", {class: "muted small"}, "Listen subscribes for 8 s and lists the topics, JSON fields and Sparkplug metrics that arrive; click Add next to a value."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Format", "Topic / metric", "Type", "Unit", "Scale ×", "Offset +", "Deadband", ""], rows, [270, 150, 470, 120, 80, 80, 80, 80, 44]));
  }

  // ---------------- step 3: shared helpers
  function uniqueTag(name) {
    const c = st.cfg, base = `${c.site}.${c.source_id}.${slug(name) || "tag"}`.replace(/\.\.+/g, ".");
    let t = base, n = 2;
    while (c.points.some((p) => p.tag_id === t)) t = `${base}-${n++}`;
    return t;
  }
  function scaleCells(p, i) {
    return numeric(p) ? [
      h("td", {}, inp(`p-unit-${i}`, p.unit, (v) => { if (v) p.unit = v; else delete p.unit; }, {"aria-label": "Unit", placeholder: "unit"})),
      h("td", {}, inp(`p-gain-${i}`, p.scaling?.gain ?? 1, (v) => { setScale(p, "gain", v); }, {type: "number", step: "any", "aria-label": "Scale factor"})),
      h("td", {}, inp(`p-off-${i}`, p.scaling?.offset ?? 0, (v) => { setScale(p, "offset", v); }, {type: "number", step: "any", "aria-label": "Offset"})),
      h("td", {}, inp(`p-db-${i}`, p.deadband?.value ?? "", (v) => { if (v === "" || v === 0) delete p.deadband; else p.deadband = {mode: "abs", value: v}; }, {type: "number", step: "any", min: 0, "aria-label": "Deadband", placeholder: "0"}))]
      : [h("td", {colspan: 4, class: "na"}, p.data_type === "bool" ? "On / off value: no unit or scaling" : "Text value")];
  }
  function typeCell(p, i) {
    return h("td", {}, sel(`p-type-${i}`, p.data_type, DATA_TYPES, (v) => { p.data_type = v; if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } }));
  }
  function removeCell(c, p, i) {
    return h("td", {}, h("button", {type: "button", class: "btn ghost", "aria-label": `Remove ${p.tag_id}`, onclick: () => { c.points.splice(i, 1); render(); }}, "✕"));
  }
  function tagTable(head, rows, widths) {
    return h("div", {class: "table-wrap plain"}, h("table", {class: "grid compact tags-edit"},
      h("colgroup", {}, widths.map((w) => h("col", {style: `width:${w}px`}))),
      h("thead", {}, h("tr", {}, head.map((x) => h("th", {}, x)))),
      h("tbody", {}, rows.length ? rows : h("tr", {}, h("td", {colspan: head.length, class: "muted"}, "No tags yet. Add tags, use a template or discover them from the device.")))));
  }
  async function discover(args) {
    st.browse = {busy: true, items: st.browse?.items || []}; rerenderKeepFocus();
    const se = await storeSecrets(); if (se) { st.browse = {error: se}; rerenderKeepFocus(); return; }
    const q = st.mode === "edit" ? `?mode=update&source_id=${encodeURIComponent(st.cfg.source_id)}` : "?mode=create";
    const {append, ...rest} = args;
    const r = await api(`/api/sources-browse${q}`, "POST", {config: payload(), ...rest});
    const keep = append ? (st.browse.items || []) : [];
    st.browse = r.ok && r.data?.ok ? {items: keep.concat(r.data.result.items), next: r.data.result.next_path, note: r.data.result.note}
      : {error: r.data?.error ? `${r.data.error.code}: ${r.data.error.message || errText(r)}` : errText(r), items: keep};
    rerenderKeepFocus();
  }
  function addFromBrowse(item, redraw = true) {
    const a = item.address || {};
    const where = st.cfg.type === "mqtt" ? (a.format === "sparkplug_b" ? `${a.edge_node_id}${a.device_id ? "-" + a.device_id : ""}` : a.topic) : "";
    const base = (where ? `${where}-` : "") + (st.cfg.type === "mqtt" && a.format === "raw" ? "" : item.name.replace(/^\//, "")).replace(/[/.+#|]/g, "-");
    const p = {tag_id: uniqueTag(st.cfg.type === "snmp" ? `${item.address.device}-${base}` : base), address: {...item.address},
      data_type: item.data_type === "int" ? "int" : item.data_type || "float"};
    if (st.cfg.type === "snmp" && item.info?.type?.startsWith("Counter")) { p.address.transform = "rate"; p.data_type = "float"; }
    if (st.cfg.type === "snmp" && item.info?.profile) {                   // NTCIP: names, units and scale from the standard
      const nm = item.name.replace(/ \([^)]*\)$/, "").replace(/: /g, "-").replace(/[.: ]+/g, "-").toLowerCase();
      p.tag_id = uniqueTag(`${a.device}-${nm}`.replace(/-0$/, ""));
      if (item.info.unit) p.unit = item.info.unit;
      if (item.info.scale) { p.scaling = {gain: item.info.scale, offset: 0}; p.data_type = "float"; }
      if (item.data_type === "bool") p.data_type = "bool";
    }
    if (p.data_type === "int" && st.cfg.type === "udp") p.data_type = "float";
    if (st.cfg.type === "iec61850") {
      p.tag_id = uniqueTag(a.object_ref.split("/").pop().replace(/\.(mag|cVal|stVal|general|actSt|actCtVal|f|i)(?=\.|$)/g, "").replace(/\./g, "-"));
    }
    if (st.cfg.type === "camera") {
      p.tag_id = uniqueTag(a.metric === "onvif_event" ? a.topic.split("/").slice(-2).join("-").replace(/^tns1:/, "") : a.metric.replace("_", "-"));
      p.data_type = item.data_type;
    }
    if (["sql", "rest", "file"].includes(st.cfg.type)) addRecordFromBrowse(item, p);
    if (MED_TYPES.has(st.cfg.type)) addMedicalFromBrowse(item, p);
    if (st.cfg.type === "knx") {
      p.tag_id = uniqueTag(`ga-${a.group_address.replace(/\//g, "-")}`);
      p.data_type = knxType(a.dpt);
      if (KNX_UNITS[a.dpt]) p.unit = KNX_UNITS[a.dpt];
    }
    if (st.cfg.type === "enip") {
      if (item.device_entry) addPlcDeviceFromBrowse(item, p);
      p.tag_id = uniqueTag(`${p.address.device}-${(a.tag || a.pccc || item.name).replace(/^Program:/, "").replace(/[.:/\[\], ]+/g, "-").replace(/-+$/, "")}`);
      p.data_type = item.data_type || "float";
    }
    if (AREA_TYPES.has(st.cfg.type)) {
      p.tag_id = uniqueTag(`${a.device}-${item.name.replace(/[.:/ ]+/g, "-")}`);
      p.data_type = item.data_type || "int";
    }
    if (st.cfg.type === "profinet") {
      if (item.device_entry) addPlcDeviceFromBrowse(item, p);
      p.tag_id = uniqueTag(`${p.address.device}-${a.value.replace(/_/g, "-")}`);
      p.data_type = item.data_type || pnDataType(a.value);
    }
    if (st.cfg.type === "lon") {
      p.tag_id = uniqueTag(`${a.device}-nv${a.index}`);
      p.data_type = item.data_type || "int";
    }
    if (st.cfg.type === "bacnet") {
      p.tag_id = uniqueTag(`${a.device}-${item.name}`);
      p.data_type = item.data_type || "float";
      if (item.info?.unit) p.unit = item.info.unit;
    }
    if (st.cfg.type === "iec104") {
      p.tag_id = uniqueTag(`${(IEC104_FAM[a.type] || "io").toLowerCase()}-${a.ca}-${a.ioa}`);
    }
    if (st.cfg.type === "dnp3") {
      p.tag_id = uniqueTag(`${({binary_input: "bi", double_bit_binary_input: "dbi", binary_output_status: "bo", counter: "cnt", frozen_counter: "fcnt", analog_input: "ai", analog_output_status: "ao"})[a.group]}-${a.index}`);
      if (item.data_type === "int" && a.group.startsWith("analog")) p.data_type = "float";
    }
    if (st.cfg.type === "coap") p.tag_id = uniqueTag(`${a.device}-${a.path.replace(/^\//, "")}`);
    if (st.cfg.type === "lwm2m") {
      p.tag_id = uniqueTag(`${a.device}-${(item.name.split("·")[1] || a.path).trim()}`);
      p.data_type = item.data_type || "float";
    }
    if (METER_TYPES.has(st.cfg.type)) addMeterFromBrowse(item, p);
    if (OG_TYPES.has(st.cfg.type)) addOgFromBrowse(item, p);
    if (VM_TYPES.has(st.cfg.type)) addVmFromBrowse(item, p);
    if (EN_TYPES.has(st.cfg.type)) addEnFromBrowse(item, p);
    if (IT_TYPES.has(st.cfg.type)) addItFromBrowse(item, p);
    if (MF_TYPES.has(st.cfg.type)) addMfFromBrowse(item, p);
    if (TR_TYPES.has(st.cfg.type)) addTrFromBrowse(item, p);
    if (DC_TYPES.has(st.cfg.type)) addDcFromBrowse(item, p);
    if (VI_TYPES.has(st.cfg.type)) addViFromBrowse(item, p);
    if (WL_TYPES.has(st.cfg.type)) addWlFromBrowse(item, p);
    if (st.cfg.type === "amqp") {
      p.tag_id = uniqueTag(`${a.routing_key || a.source || "message"}${a.value_pointer ? "-" + a.value_pointer.replace(/^\//, "") : ""}`);
      p.data_type = item.data_type === "int" ? "float" : item.data_type || "float";
    }
    if (st.cfg.type === "opcua") {
      p.tag_id = uniqueTag(item.info?.profile ? `${(st.uaPath || []).at(-1)?.name || "machine"}-${item.name.split("/").slice(-1)[0]}`
        : [...(st.uaPath || []).map((x) => x.name), item.name].join("-"));
      if (!item.data_type) p.data_type = item.info?.sample !== undefined && isNaN(Number(item.info.sample)) ? "string" : "float";
    }
    st.cfg.points.push(p); if (redraw) render();
  }

  // ---------------- step 2 and 3: IEC 61850 MMS client (spec 15.4)
  const NAV_TYPES = new Set(["opcua", "iec61850", "bacnet", "camera", "sql", "rest", "file", "hl7", "astm", "sdc", "fhir", "knx", "lon", "enip", "profinet", "s7", "melsec", "fins", "coap", "lwm2m", "dlms", "iec62056", "mbus", "wmbus", "hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"]);
  const IEC_FCS = [["MX", "MX · measurands"], ["ST", "ST · status"], ["CF", "CF · configuration"], ["DC", "DC · description"], ["EX", "EX · extended"]];
  const IEC_TRG = [["dchg", "data change"], ["qchg", "quality change"], ["dupd", "data update"], ["integrity", "integrity"], ["gi", "general interrogation"]];
  function iecConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tls = conn.tls || {};
    const num = (id, val, set, attrs) => inp(id, val, (v) => set(v === "" ? undefined : Number(v)), {type: "number", ...attrs});
    const ied = h("fieldset", {}, h("legend", {}, "IED (relay, bay controller or gateway)"), h("div", {class: "form-grid"},
      field("IP address or host", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.20.3.21"})),
      field("TCP port", num("f-port", conn.port ?? 102, (v) => { conn.port = v; }, {min: 1, max: 65535}), "MMS uses 102 (3782 with TLS on some IEDs)."),
      field("IED name", inp("f-ied", conn.ied_name, (v) => { conn.ied_name = v.trim(); }, {placeholder: "FDR21", class: "mono"}),
        "As in the IED's SCL file; logical devices are this name + instance, e.g. FDR21LD0."),
      field("Timeout (ms)", num("f-iec-timeout", conn.timeout_ms ?? 10000, (v) => { conn.timeout_ms = v; }, {min: 1000}))),
      field("Password (ACSE)", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-acse", checked: Boolean(conn.acse_auth),
        onchange: (e) => { if (e.target.checked) conn.acse_auth = {}; else delete conn.acse_auth; render(); }}), " The IED asks for an association password")),
      conn.acse_auth ? h("div", {class: "form-grid"}, secretField("Association password", "password", conn.acse_auth, "password_ref", "Stored on the edge node, never in the configuration.")) : null,
      field("Secure MMS (TLS, IEC 62351-4)", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-iec-tls", checked: Boolean(tls.enabled),
        onchange: (e) => { if (e.target.checked) conn.tls = {enabled: true}; else delete conn.tls; render(); }}), " The IED listens with TLS")),
      tls.enabled ? h("div", {class: "form-grid"},
        secretArea("CA certificate (PEM)", "ca-cert", conn.tls, "ca_cert_ref", "The CA that signed the IED's certificate. Empty = the system's trusted CAs."),
        secretArea("Client certificate (PEM, optional)", "client-cert", conn.tls, "client_cert_ref"),
        secretArea("Client private key (PEM, optional)", "client-key", conn.tls, "client_key_ref"),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(tls.insecure_skip_verify),
          onchange: (e) => { if (e.target.checked) conn.tls.insecure_skip_verify = true; else delete conn.tls.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null);
    const reps = acq.reports || (acq.reports = []);
    const rows = reps.map((r, i) => h("tr", {},
      h("td", {}, inp(`r-ref-${i}`, r.rcb_ref, (v) => { r.rcb_ref = v.trim(); r.buffered = /\.BR\./.test(r.rcb_ref); }, {"aria-label": "Report control block", placeholder: "FDR21LD0/LLN0.BR.brcbEV01", class: "mono"})),
      h("td", {class: "small"}, /\.BR\./.test(r.rcb_ref || "") ? "buffered" : "unbuffered"),
      h("td", {}, h("div", {class: "inline"}, IEC_TRG.map(([k, label]) => h("label", {class: "check small", title: label}, h("input", {type: "checkbox",
        checked: (r.trigger_options || ["dchg", "qchg", "gi"]).includes(k), onchange: (e) => {
          const t = new Set(r.trigger_options || ["dchg", "qchg", "gi"]); if (e.target.checked) t.add(k); else t.delete(k); r.trigger_options = [...t]; render(); }}), ` ${k}`)))),
      h("td", {}, num(`r-intg-${i}`, r.integrity_period_ms ?? "", (v) => { if (v) r.integrity_period_ms = v; else delete r.integrity_period_ms; }, {min: 0, placeholder: "IED value", "aria-label": "Integrity period (ms)"})),
      h("td", {}, h("button", {type: "button", class: "btn ghost", onclick: () => { reps.splice(i, 1); render(); }}, "Remove"))));
    const reports = h("fieldset", {}, h("legend", {}, "Reports (the IED sends changes)"),
      h("p", {class: "muted small"}, "Use the report control blocks and datasets already configured in the IED — the connector never creates or changes datasets. "
        + "Easiest: on the next step, browse LLN0 and click ‘Use this report’. Values outside every report are read periodically."),
      reps.length ? h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Report control block", "Kind", "Triggers", "Integrity (ms)", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows))
        : h("p", {class: "muted small"}, "No reports yet: every value will be polled."),
      h("button", {type: "button", class: "btn", onclick: () => { reps.push({rcb_ref: `${conn.ied_name || "IED"}LD0/LLN0.BR.`, buffered: true, trigger_options: ["dchg", "qchg", "gi"]}); render(); }}, "Add report"),
      h("div", {class: "form-grid"},
        field("Read other values every (ms)", num("f-scan", acq.default_scan_ms ?? 1000, (v) => { acq.default_scan_ms = v; }, {min: 100})),
        field("On connect", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-gi", checked: acq.gi_on_connect !== false,
          onchange: (e) => { acq.gi_on_connect = e.target.checked; }}), " General interrogation (all report values at once)"))),
      h("p", {class: "muted small"}, "Read-only: the connector reads values and sets up the reports. It never operates, changes settings or setting groups, "
        + "or touches datasets; the only writes it may send are to report control block attributes (IEC 61850-7-2 reporting)."));
    return [ied, reports];
  }
  function step3iec() {
    const c = st.cfg, canRead = st.mode === "edit" && st.sourceRunning;
    const REF_RE = /^[A-Za-z0-9_]{1,64}\/[A-Za-z0-9_]+(\.[A-Za-z0-9_\[\]]+)+$/;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, inp(`p-ref-${i}`, p.address.object_ref, (v) => { p.address.object_ref = v.trim(); }, {"aria-label": "Object reference", placeholder: "FDR21LD0/MMXU1.TotW.mag.f",
        class: REF_RE.test(p.address.object_ref || "") ? "mono" : "mono invalid"})),
      h("td", {}, sel(`p-fc-${i}`, p.address.fc, IEC_FCS, (v) => { p.address.fc = v; })),
      typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {object_ref: `${c.connection.ied_name || "IED"}LD0/`, fc: "MX"}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse IED"),
      h("span", {class: "muted small"}, "Browse: logical device → logical node → data object; click Add next to a value. LLN0 lists the IED's report control blocks: ‘Use this report’ "
        + "makes the IED send those values on change. Quality and time stamps come with every value."));
    const reps = (c.acquisition.reports || []).map((r) => r.rcb_ref.split("/").pop()).join(", ");
    return h("div", {class: "step3"}, tools, reps ? h("p", {class: "small"}, h("b", {}, "Reports in use: "), reps) : null, browsePanel(), errorList(),
      tagTable(["Tag ID", "Object reference", "FC", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [250, 360, 150, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: IP camera, ONVIF / RTSP (spec 15.7)
  const CAMERA_METRICS = [["online", "Online"], ["fps", "Frames per second"], ["bitrate_kbps", "Bitrate (kbit/s)"], ["resolution", "Resolution"],
    ["codec", "Codec"], ["onvif_event", "ONVIF event"]];
  const cameraDataType = (m) => ({online: "bool", fps: "float", bitrate_kbps: "float", resolution: "string", codec: "string", onvif_event: "bool"})[m];
  function cameraConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tls = conn.tls || {};
    const num = (id, val, set, attrs) => inp(id, val ?? "", (v) => set(v === "" ? undefined : Number(v)), {type: "number", ...attrs});
    const cam = h("fieldset", {}, h("legend", {}, "Camera"), h("div", {class: "form-grid"},
      field("How to reach it", sel("f-cam-mode", conn.onvif ? "onvif" : "rtsp", [["onvif", "ONVIF (recommended)"], ["rtsp", "RTSP stream URL only"]], (v) => {
        conn.onvif = v === "onvif";
        if (conn.onvif) { conn.onvif_port = conn.onvif_port ?? 80; delete conn.rtsp_url; } else { conn.rtsp_url = conn.rtsp_url || `rtsp://${conn.host || ""}:554/`; delete conn.profile_token; }
        st.cfg.points = st.cfg.points.filter((p) => conn.onvif || p.address.metric !== "onvif_event"); render(); }),
        conn.onvif ? "Reads the camera's details, finds its stream and receives its events (motion, tampering, inputs…)." : "For cameras without ONVIF: only the stream is checked."),
      field("IP address or host", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.70.1.31"})),
      conn.onvif ? field("ONVIF port", num("f-onvif-port", conn.onvif_port ?? 80, (v) => { conn.onvif_port = v; }, {min: 1, max: 65535}), "Usually 80 (443 with https).") : null,
      conn.onvif ? null : field("RTSP URL", inp("f-rtsp-url", conn.rtsp_url, (v) => { conn.rtsp_url = v.trim(); }, {placeholder: "rtsp://10.70.1.31:554/Streaming/Channels/101", class: "mono"}),
        "From the camera's manual or web page. Do not put the password in the URL — enter it below."),
      field("User name", inp("f-cam-user", conn.username, (v) => { if (v) conn.username = v; else { delete conn.username; delete conn.password_ref; } }, {placeholder: "a read-only (viewer) user"}),
        "Use a camera account with viewer rights only."),
      conn.username ? secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration.") : null,
      conn.onvif ? field("Media profile", inp("f-profile", conn.profile_token, (v) => { if (v) conn.profile_token = v.trim(); else delete conn.profile_token; }, {placeholder: "first H.264 / H.265 profile"}),
        "Leave empty for the main stream; Test connection shows the profile used.") : null,
      conn.onvif ? field("Secure ONVIF (https)", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-cam-tls", checked: Boolean(tls.enabled),
        onchange: (e) => { if (e.target.checked) { conn.tls = {enabled: true}; if ((conn.onvif_port ?? 80) === 80) conn.onvif_port = 443; } else { delete conn.tls; if (conn.onvif_port === 443) conn.onvif_port = 80; } render(); }}), " The camera answers ONVIF over TLS")) : null),
      tls.enabled ? h("div", {class: "form-grid"}, secretArea("CA certificate (PEM)", "ca-cert", conn.tls, "ca_cert_ref", "Only for a private CA. Empty = the system's trusted CAs.")) : null);
    const timing = h("fieldset", {}, h("legend", {}, "Stream checks"), h("div", {class: "form-grid"},
      field("Check the stream every (ms)", num("f-scan", acq.default_scan_ms, (v) => { acq.default_scan_ms = v; }, {min: 10000}), "60 s is usual."),
      field("Play it for (s)", num("f-sample", acq.stream_sample_s ?? 5, (v) => { acq.stream_sample_s = v; }, {min: 1, max: 60}),
        "The stream is played this long to measure frames per second and bitrate, then closed — little bandwidth."),
      field("Answer timeout (ms)", num("f-timeout", acq.request_timeout_ms, (v) => { acq.request_timeout_ms = v; }, {min: 1000}))),
      h("p", {class: "muted small"}, "Read-only: the connector never changes camera settings, never moves a PTZ camera, never switches its relays, never reboots it, "
        + "and does not record, store or analyse video."));
    return [cam, timing];
  }
  function step3camera() {
    const c = st.cfg, onv = c.connection.onvif, canRead = st.mode === "edit" && st.sourceRunning;
    const metrics = onv ? CAMERA_METRICS : CAMERA_METRICS.filter(([m]) => m !== "onvif_event");
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, sel(`p-metric-${i}`, p.address.metric, metrics, (v) => { p.address.metric = v; p.data_type = cameraDataType(v);
        if (v === "onvif_event") p.address.topic = p.address.topic || "tns1:VideoSource/MotionAlarm"; else delete p.address.topic; render(); })),
      h("td", {}, p.address.metric === "onvif_event" ? inp(`p-topic-${i}`, p.address.topic, (v) => { p.address.topic = v.trim(); }, {class: "mono", "aria-label": "Event topic", placeholder: "tns1:VideoSource/MotionAlarm"}) : h("span", {class: "muted small"}, "—")),
      typeCell(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const have = new Set(c.points.map((p) => p.address.metric));
    const tools = h("div", {class: "toolbar wrap"},
      h("button", {type: "button", class: "btn primary", id: "add-health", disabled: ["online", "fps", "bitrate_kbps", "resolution", "codec"].every((m) => have.has(m)), onclick: () => {
        ["online", "fps", "bitrate_kbps", "resolution", "codec"].filter((m) => !have.has(m)).forEach((m) => c.points.push({tag_id: uniqueTag(m.replace("_", "-")), address: {metric: m}, data_type: cameraDataType(m)})); render(); }},
        "Add stream health tags"),
      h("button", {type: "button", class: "btn", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(onv ? "motion" : "online"), address: onv ? {metric: "onvif_event", topic: "tns1:VideoSource/MotionAlarm"} : {metric: "online"}, data_type: "bool"}); render(); }}, "Add tag"),
      onv ? h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = [{path: `${c.connection.host}:${c.connection.onvif_port ?? 80}`, name: c.connection.host}]; discover({path: `${c.connection.host}:${c.connection.onvif_port ?? 80}`}); }},
        st.browse?.busy ? "Reading…" : "Read this camera's events") : null,
      h("span", {class: "sep"}, "Find cameras:"), inp("probe-address", st.probeAddress || "", (v) => { st.probeAddress = v.trim(); }, {placeholder: "probe address (optional)", style: "width:170px", "aria-label": "Probe address"}),
      h("button", {type: "button", class: "btn", id: "find-cameras", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({listen_s: 4, ...(st.probeAddress ? {address: st.probeAddress} : {})}); }}, "Find ONVIF cameras"));
    return h("div", {class: "step3"}, tools,
      h("p", {class: "muted small"}, "Stream health: online, frames per second, bitrate, resolution and codec, checked at the interval of step 2. ONVIF events (motion, tampering, inputs, analytics rules) arrive as they happen. "
        + "Find cameras lists the ONVIF cameras on this network (another camera is a separate source)."),
      browsePanel(), errorList(),
      tagTable(["Tag ID", "Value", "Event topic", "Type", canRead ? "Value" : "", ""], rows, [280, 190, 380, 120, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: BACnet/IP client (spec 15.10)
  const BACNET_OBJECTS = [["analog-input", "Analog input (AI)"], ["analog-output", "Analog output (AO)"], ["analog-value", "Analog value (AV)"],
    ["binary-input", "Binary input (BI)"], ["binary-output", "Binary output (BO)"], ["binary-value", "Binary value (BV)"],
    ["multi-state-input", "Multi-state input (MI)"], ["multi-state-output", "Multi-state output (MO)"], ["multi-state-value", "Multi-state value (MV)"],
    ["accumulator", "Accumulator"], ["pulse-converter", "Pulse converter"], ["integer-value", "Integer value"], ["positive-integer-value", "Positive integer value"],
    ["large-analog-value", "Large analog value"], ["characterstring-value", "Text value"], ["loop", "Loop (PID)"], ["device", "Device"]];
  const BACNET_PROPS = ["present-value", "units", "object-name", "description", "status-flags", "out-of-service", "event-state", "reliability",
    "cov-increment", "relinquish-default", "system-status", "vendor-name", "model-name", "firmware-revision"].map((x) => [x, x]);
  const bacnetDataType = (t) => /^binary/.test(t) ? "bool" : /^multi-state/.test(t) ? "string" : t === "characterstring-value" ? "string"
    : /integer|accumulator/.test(t) ? "int" : "float";
  function bacnetConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    const num = (id, val, set, attrs) => inp(id, val ?? "", (v) => set(v === "" ? undefined : Number(v)), {type: "number", ...attrs});
    const rows = conn.devices.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {"aria-label": `Device ${i + 1} address`, placeholder: "10.60.1.21"})),
      h("td", {}, num(`d-port-${i}`, d.port, (v) => { if (v === undefined || v === 47808) delete d.port; else d.port = v; }, {min: 1, max: 65535, "aria-label": `Device ${i + 1} UDP port`, placeholder: "47808"})),
      h("td", {}, num(`d-inst-${i}`, d.device_instance, (v) => { if (v === undefined) delete d.device_instance; else d.device_instance = v; }, {min: 0, max: 4194302, "aria-label": `Device ${i + 1} instance`, placeholder: "auto"})),
      h("td", {}, num(`d-net-${i}`, d.network, (v) => { if (v === undefined) { delete d.network; delete d.mac; } else { d.network = v; d.mac = d.mac || ""; } }, {min: 1, max: 65534, "aria-label": `Device ${i + 1} network number`, placeholder: "—"})),
      h("td", {}, inp(`d-mac-${i}`, d.mac ?? "", (v) => { v = v.trim().replace(/^0x/i, ""); if (!v && d.network === undefined) delete d.mac; else d.mac = /^\d{1,3}$/.test(v) ? Number(v).toString(16).padStart(2, "0") : v; },
        {"aria-label": `Device ${i + 1} MAC`, placeholder: d.network ? "e.g. 12" : "—", disabled: d.network === undefined, class: "mono"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, conn.devices.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { conn.devices.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "BACnet devices (controllers, plant, meters)"),
      h("p", {class: "muted small"}, "Device instance: leave empty to ask the device for it (not every device answers; then enter it from the device's label or the BMS). "
        + "MS/TP devices behind a BACnet router: enter the router's IP address, the MS/TP network number and the device's MAC address in hex (station 12 = 0c; typing 12 converts it)."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "IP address or host", "UDP port", "Device instance", "Network (router)", "MAC (hex)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { const last = conn.devices[conn.devices.length - 1];
        conn.devices.push({id: `device-${conn.devices.length + 1}`, host: last?.network ? last.host : "", ...(last?.network ? {network: last.network, mac: ""} : {}), name: ""}); render(); }}, "Add device"));
    const timing = h("fieldset", {}, h("legend", {}, "How values are collected"), h("div", {class: "form-grid"},
      field("Change of value (COV)", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-cov", checked: Boolean(acq.cov),
        onchange: (e) => { acq.cov = e.target.checked; render(); }}), " Devices send changes themselves (values that do not support it are read instead)")),
      acq.cov ? field("Renew subscriptions after (s)", num("f-cov-life", acq.cov_lifetime_s ?? 300, (v) => { acq.cov_lifetime_s = v; }, {min: 60, max: 86400}),
        "Subscription lifetime; renewed at two thirds. Devices drop subscriptions when they restart.") : null,
      acq.cov ? field("Confirmed notifications", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-cov-conf", checked: Boolean(acq.cov_confirmed),
        onchange: (e) => { acq.cov_confirmed = e.target.checked; }}), " The device repeats a change until we acknowledge it")) : null,
      field(acq.cov ? "Read the other values every (ms)" : "Read every (ms)", num("f-scan", acq.default_scan_ms, (v) => { acq.default_scan_ms = v; }, {min: 1000}), "10–60 s is usual for buildings."),
      field("Status flags", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-sf", checked: acq.read_status_flags !== false,
        onchange: (e) => { acq.read_status_flags = e.target.checked; }}), " Fault, out of service and overridden become the value's quality")),
      field("Answer timeout (ms)", num("f-apdu-timeout", conn.apdu_timeout_ms ?? 3000, (v) => { conn.apdu_timeout_ms = v; }, {min: 100, max: 60000}), "Per attempt. MS/TP devices behind routers can need 5000."),
      field("Retries", num("f-retries", conn.retries ?? 2, (v) => { conn.retries = v; }, {min: 0, max: 5})),
      field("Local UDP port", num("f-local-port", conn.local_port ?? 0, (v) => { if (!v) delete conn.local_port; else conn.local_port = v; }, {min: 0, max: 65535}),
        "0 = any free port (normal). 47808 only for devices that always answer to port 47808.")),
      h("p", {class: "muted small"}, "Read-only: the connector only reads properties and subscribes to changes. It never writes values or priorities, never commands, "
        + "and never restarts, time-syncs or disables a device."));
    return [devices, timing];
  }
  function step3bacnet() {
    const c = st.cfg, devs = c.connection.devices.map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, sel(`p-dev-${i}`, p.address.device, devs, (v) => { p.address.device = v; })),
      h("td", {}, sel(`p-obj-${i}`, p.address.object_type, BACNET_OBJECTS, (v) => { p.address.object_type = v; p.data_type = bacnetDataType(v);
        if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } })),
      h("td", {}, inp(`p-inst-${i}`, p.address.instance, (v) => { p.address.instance = v === "" ? undefined : Number(v); }, {type: "number", min: 0, max: 4194303, "aria-label": "Instance"})),
      h("td", {}, sel(`p-prop-${i}`, p.address.property || "present-value", BACNET_PROPS, (v) => { if (v === "present-value") delete p.address.property; else p.address.property = v; })),
      typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const last = c.points[c.points.length - 1];
        const a = last ? {...last.address, instance: Number(last.address.instance) + 1} : {device: devs[0]?.[0], object_type: "analog-input", instance: 1};
        c.points.push({tag_id: uniqueTag(`point-${c.points.length + 1}`), address: a, data_type: bacnetDataType(a.object_type)}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse devices"),
      h("span", {class: "muted small"}, "Browse lists each device's objects with their names, units and current values; open a device and add values one by one or all at once."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "Object type", "Instance", "Property", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [250, 110, 190, 90, 150, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: records — SQL databases, REST APIs, files (spec 15.11-15.13)
  const SQL_ENGINES = [["sqlserver", "Microsoft SQL Server"], ["postgresql", "PostgreSQL / TimescaleDB"], ["mysql", "MySQL / MariaDB"], ["oracle", "Oracle Database"]];
  const SQL_PORT = {sqlserver: 1433, postgresql: 5432, mysql: 3306, oracle: 1521};
  const SQL_SHAPES = [["wide", "One row: a column per tag"], ["narrow", "Tag / value rows (a key per tag)"], ["history", "New rows since last time (:since)"]];
  const RECORD_ID = /^[a-z0-9][a-z0-9_-]{0,62}$/;
  const zoneSel = (id, value, set) => {
    const zones = IEC104_ZONES.includes(value || "UTC") ? IEC104_ZONES : [value, ...IEC104_ZONES];
    return sel(id, value || "UTC", zones.map((z) => [z, z]), set);
  };
  const recordId = (base, list) => { let id = slug(base).slice(0, 50) || "item", n = 2; const b = id; while (list.some((x) => x.id === id)) id = `${b}-${n++}`; return id; };
  const optNum = (id, val, set, attrs) => inp(id, val ?? "", (v) => set(v === "" ? undefined : Number(v)), {type: "number", ...attrs});
  const setOpt = (obj, k, v) => { if (v === "" || v === undefined || v === null) delete obj[k]; else obj[k] = v; };
  const tlsCheck = (conn, label) => field(label, h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-rec-tls", checked: Boolean(conn.tls?.enabled),
    onchange: (e) => { if (e.target.checked) conn.tls = {enabled: true}; else delete conn.tls; render(); }}), " Encrypt the connection (TLS)"));
  const tlsDetails = (conn) => conn.tls?.enabled ? h("div", {class: "form-grid"},
    secretArea("CA certificate (PEM)", "ca-cert", conn.tls, "ca_cert_ref", "Only for a private CA. Empty = the system's trusted CAs."),
    field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(conn.tls.insecure_skip_verify),
      onchange: (e) => { if (e.target.checked) conn.tls.insecure_skip_verify = true; else delete conn.tls.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null;

  function sqlConnection() {
    const conn = st.cfg.connection;
    const db = h("fieldset", {}, h("legend", {}, "Database server"), h("div", {class: "form-grid"},
      field("Database", sel("f-engine", conn.engine, SQL_ENGINES, (v) => { if (Number(conn.port) === SQL_PORT[conn.engine] || !conn.port) conn.port = SQL_PORT[v]; conn.engine = v; render(); })),
      field("Server (host or IP)", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.20.0.15 or historian.plant.local"})),
      field("Port", optNum("f-port", conn.port, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535, placeholder: String(SQL_PORT[conn.engine] || "")})),
      field(conn.engine === "oracle" ? "Service name" : "Database name", inp("f-database", conn.database, (v) => { conn.database = v.trim(); }, {placeholder: conn.engine === "oracle" ? "e.g. PLANTPDB" : "e.g. PlantHistory"})),
      field("User name", inp("f-db-user", conn.username, (v) => { conn.username = v.trim(); }, {placeholder: "opcare_reader", autocomplete: "off"}),
        conn.engine === "sqlserver" ? "A login with db_datareader (or SELECT on the views you need) only." : "An account with SELECT rights only."),
      secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration."),
      field("Time zone of stored times", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; }), "For time columns stored without a zone (datetime, timestamp)."),
      field("Query timeout (s)", optNum("f-qtimeout", conn.query_timeout_s ?? 30, (v) => { conn.query_timeout_s = v; }, {min: 1, max: 600})),
      tlsCheck(conn, "Encryption")), tlsDetails(conn),
      h("p", {class: "muted small"}, "Read-only: every query must be a single SELECT; it runs in a read-only transaction"
        + (conn.engine === "sqlserver" ? " (SQL Server: the read-only login protects it)" : "") + " and is always rolled back. The connector never inserts, updates, deletes or changes the database."));
    return [db];
  }
  function queryEditor() {
    const acq = st.cfg.acquisition, qs = acq.queries || (acq.queries = []);
    const cards = qs.map((q, i) => h("fieldset", {class: "record-card"}, h("legend", {}, `Query ${q.id || i + 1}`), h("div", {class: "form-grid"},
      field("Query ID", inp(`q-id-${i}`, q.id, (v) => { const old = q.id; q.id = v.trim(); st.cfg.points.forEach((p) => { if (p.address.query === old) p.address.query = q.id; }); },
        {class: RECORD_ID.test(q.id || "") ? "mono" : "mono invalid", placeholder: "tank-farm"})),
      field("Result shape", sel(`q-shape-${i}`, q.shape || "wide", SQL_SHAPES, (v) => { q.shape = v; render(); })),
      field("Read every (s)", optNum(`q-scan-${i}`, q.scan_ms ? q.scan_ms / 1000 : "", (v) => { setOpt(q, "scan_ms", v ? Math.round(v * 1000) : undefined); }, {min: 1, placeholder: String((acq.default_scan_ms || 10000) / 1000)})),
      q.shape === "narrow" || q.shape === "history" ? field("Key column (tag name)", inp(`q-key-${i}`, q.key_column, (v) => { setOpt(q, "key_column", v.trim()); }, {placeholder: q.shape === "narrow" ? "required, e.g. TagName" : "optional"})) : null,
      q.shape !== "wide" ? field("Value column", inp(`q-val-${i}`, q.value_column, (v) => { setOpt(q, "value_column", v.trim()); }, {placeholder: "e.g. Value"})) : null,
      field("Time column", inp(`q-time-${i}`, q.time_column, (v) => { setOpt(q, "time_column", v.trim()); }, {placeholder: q.shape === "history" ? "required, e.g. EventTime" : "optional"})),
      q.shape !== "history" ? field("Quality column", inp(`q-qual-${i}`, q.quality_column, (v) => { setOpt(q, "quality_column", v.trim()); }, {placeholder: "optional (192 / good …)"})) : null,
      q.shape === "history" ? field("First run reads back (h)", optNum(`q-back-${i}`, (q.history_backfill_s ?? 3600) / 3600, (v) => { q.history_backfill_s = Math.round((v ?? 1) * 3600); }, {min: 0, max: 720, step: "any"})) : null),
      field("SQL (one SELECT)", h("textarea", {id: `q-sql-${i}`, rows: 3, class: "mono", spellcheck: "false", value: q.sql || "",
        placeholder: q.shape === "history" ? "SELECT EventTime, TagName, Value FROM dbo.AlarmLog WHERE EventTime > :since ORDER BY EventTime" : "SELECT TOP 1 * FROM dbo.TankFarm ORDER BY UpdatedAt DESC",
        oninput: (e) => { q.sql = e.target.value; rerenderKeepFocus(); }}), q.shape === "history" ? "Use :since where the newest time already read goes, e.g. WHERE ts > :since." : null),
      h("button", {type: "button", class: "btn ghost", onclick: () => { qs.splice(i, 1); render(); }}, "Remove query")));
    return h("div", {class: "records"}, cards,
      h("button", {type: "button", class: "btn", id: "add-query", onclick: () => { qs.push({id: recordId(`query-${qs.length + 1}`, qs), sql: "", shape: "wide"}); render(); }}, "Add query"));
  }
  function step3sql() {
    const c = st.cfg, qs = c.acquisition.queries || [], canRead = st.mode === "edit" && st.sourceRunning;
    const qids = qs.map((q) => [q.id, q.id]);
    const rows = c.points.map((p, i) => { const q = qs.find((x) => x.id === p.address.query) || {};
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-q-${i}`, p.address.query, qids, (v) => { p.address.query = v; })),
        h("td", {}, inp(`p-col-${i}`, p.address.column, (v) => { setOpt(p.address, "column", v.trim()); }, {"aria-label": "Column", placeholder: q.value_column || "column", class: "mono"})),
        h("td", {}, q.shape === "wide" && !q.key_column ? h("span", {class: "muted"}, "—") : inp(`p-key-${i}`, p.address.key, (v) => { setOpt(p.address, "key", v); }, {"aria-label": "Key", placeholder: q.shape === "narrow" ? "tag name" : "all rows", class: "mono"})),
        typeCell(p, i), ...scaleCells(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", disabled: !qs.length, onclick: () => {
        c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {query: qs[0].id, ...(qs[0].shape === "narrow" ? {key: ""} : {column: ""})}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse tables"),
      h("span", {class: "muted small"}, "Browse lists the schemas, tables and columns with a sample; adding a column also adds a query for its table."));
    return h("div", {class: "step3"}, h("h3", {}, "Queries"), queryEditor(), h("h3", {}, "Tags"), tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Query", "Column", "Key", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [250, 120, 150, 140, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  const REST_AUTH = [["none", "None"], ["basic", "User name and password (Basic)"], ["bearer", "Token (Bearer)"], ["api_key", "API key"], ["oauth2", "OAuth 2.0 client credentials"]];
  function restConnection() {
    const conn = st.cfg.connection, auth = conn.auth || "none";
    const api = h("fieldset", {}, h("legend", {}, "Web API"), h("div", {class: "form-grid"},
      field("Base URL", inp("f-base-url", conn.base_url, (v) => { conn.base_url = v.trim(); }, {placeholder: "https://portal.example.com/api", class: "mono"}),
        "Everything before the request paths; no ?query here."),
      field("Sign-in", sel("f-rest-auth", auth, REST_AUTH, (v) => { conn.auth = v; for (const k of ["username", "password_ref", "token_ref", "api_key_name", "api_key_in", "api_key_ref", "token_url", "client_id", "client_secret_ref", "scope"]) delete conn[k];
        if (v === "api_key") { conn.api_key_name = "X-API-Key"; conn.api_key_in = "header"; } render(); })),
      auth === "basic" ? field("User name", inp("f-rest-user", conn.username, (v) => { conn.username = v; })) : null,
      auth === "basic" ? secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration.") : null,
      auth === "bearer" ? secretField("Access token", "token", conn, "token_ref", "A long-lived API token from the system's settings.") : null,
      auth === "api_key" ? field("Key name", inp("f-key-name", conn.api_key_name, (v) => { conn.api_key_name = v.trim(); }, {class: "mono"})) : null,
      auth === "api_key" ? field("Sent as", sel("f-key-in", conn.api_key_in || "header", [["header", "Request header"], ["query", "URL parameter"]], (v) => { conn.api_key_in = v; })) : null,
      auth === "api_key" ? secretField("API key", "api-key", conn, "api_key_ref") : null,
      auth === "oauth2" ? field("Token URL", inp("f-token-url", conn.token_url, (v) => { conn.token_url = v.trim(); }, {placeholder: "https://login.example.com/oauth/token", class: "mono"})) : null,
      auth === "oauth2" ? field("Client ID", inp("f-client-id", conn.client_id, (v) => { conn.client_id = v.trim(); })) : null,
      auth === "oauth2" ? secretField("Client secret", "client-secret", conn, "client_secret_ref") : null,
      auth === "oauth2" ? field("Scope", inp("f-scope", conn.scope, (v) => { setOpt(conn, "scope", v.trim()); }, {placeholder: "optional"})) : null,
      field("Time zone of times without one", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; })),
      field("Timeout (ms)", optNum("f-rest-timeout", conn.timeout_ms ?? 10000, (v) => { conn.timeout_ms = v; }, {min: 100, max: 120000}))),
      /^https:/.test(conn.base_url || "") ? h("div", {class: "form-grid"}, secretArea("CA certificate (PEM)", "ca-cert", conn.tls || (conn.tls = {}), "ca_cert_ref", "Only for a private CA."),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(conn.tls?.insecure_skip_verify),
          onchange: (e) => { conn.tls = conn.tls || {}; if (e.target.checked) conn.tls.insecure_skip_verify = true; else delete conn.tls.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null,
      h("p", {class: "muted small"}, "Read-only: the connector only sends GET requests (and, for OAuth, the token request). It never posts, changes or deletes anything in the API."));
    return [api];
  }
  const queryText = (q) => Object.entries(q || {}).map(([k, v]) => `${k}=${v}`).join("&");
  const parseQuery = (s) => Object.fromEntries(String(s || "").split("&").filter((x) => x.includes("=")).map((x) => { const i = x.indexOf("="); return [x.slice(0, i).trim(), x.slice(i + 1).trim()]; }));
  function requestEditor() {
    const acq = st.cfg.acquisition, rs = acq.requests || (acq.requests = []);
    const rows = rs.map((r, i) => h("tr", {},
      h("td", {}, inp(`r-id-${i}`, r.id, (v) => { const old = r.id; r.id = v.trim(); st.cfg.points.forEach((p) => { if (p.address.request === old) p.address.request = r.id; }); }, {class: RECORD_ID.test(r.id || "") ? "mono" : "mono invalid", "aria-label": "Request ID"})),
      h("td", {}, inp(`r-path-${i}`, r.path, (v) => { r.path = v.trim(); }, {class: "mono", placeholder: "/v1/plants/1/realtime", "aria-label": "Path"})),
      h("td", {}, inp(`r-query-${i}`, queryText(r.query), (v) => { const q = parseQuery(v); if (Object.keys(q).length) r.query = q; else delete r.query; }, {class: "mono", placeholder: "site=1&limit=10", "aria-label": "URL parameters"})),
      h("td", {}, sel(`r-fmt-${i}`, r.format || "json", [["json", "JSON"], ["csv", "CSV"]], (v) => { r.format = v; render(); })),
      h("td", {}, r.format === "csv" ? sel(`r-dec-${i}`, r.decimal || ".", [[".", "1.5"], [",", "1,5"]], (v) => { if (v === ".") delete r.decimal; else r.decimal = v; }) : h("span", {class: "muted"}, "—")),
      h("td", {}, optNum(`r-scan-${i}`, r.scan_ms ? r.scan_ms / 1000 : "", (v) => { setOpt(r, "scan_ms", v ? Math.round(v * 1000) : undefined); }, {min: 1, placeholder: String((acq.default_scan_ms || 60000) / 1000), "aria-label": "Every (s)"})),
      h("td", {}, h("button", {type: "button", class: "btn ghost", onclick: () => { rs.splice(i, 1); render(); }}, "Remove"))));
    return h("div", {}, h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Request ID", "Path", "URL parameters", "Answer", "Decimal", "Every (s)", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-request", onclick: () => { rs.push({id: recordId(`request-${rs.length + 1}`, rs), path: "/"}); render(); }}, "Add request"));
  }
  function step3rest() {
    const c = st.cfg, rs = c.acquisition.requests || [], canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, sel(`p-req-${i}`, p.address.request, rs.map((r) => [r.id, r.id]), (v) => { p.address.request = v; })),
      h("td", {}, inp(`p-ptr-${i}`, p.address.pointer, (v) => { p.address.pointer = v.trim(); }, {"aria-label": "JSON pointer", placeholder: "/data/power_kw", class: "mono"})),
      h("td", {}, inp(`p-tptr-${i}`, p.address.time_pointer, (v) => { setOpt(p.address, "time_pointer", v.trim()); }, {"aria-label": "Time pointer", placeholder: "optional", class: "mono"})),
      typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar wrap"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", disabled: !rs.length, onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {request: rs[0].id, pointer: "/"}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy || !rs.length, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse answers"),
      h("span", {class: "sep"}, "Try a path:"), inp("try-path", st.tryPath || "", (v) => { st.tryPath = v.trim(); }, {placeholder: "/v1/alarms?limit=5", class: "mono", style: "width:220px", "aria-label": "Path to try"}),
      h("button", {type: "button", class: "btn", id: "try-path-btn", disabled: st.browse?.busy || !st.tryPath, onclick: () => { st.uaPath = []; discover({address: st.tryPath}); }}, "Fetch"));
    return h("div", {class: "step3"}, h("h3", {}, "Requests"), requestEditor(), h("h3", {}, "Tags"), tools,
      h("p", {class: "muted small"}, "Pointers pick one value from the answer: /tanks/0/level is the first tank; /tanks/[id=T1]/level finds the tank whose id is T1 even if the order changes. For CSV answers: /[tag=FIC101]/value."),
      browsePanel(), errorList(),
      tagTable(["Tag ID", "Request", "Value pointer", "Time pointer", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [240, 110, 230, 150, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  const FILE_KINDS = [["local", "Folder on the edge node (local or mounted share)"], ["sftp", "SFTP server"], ["ftps", "FTPS server (FTP with TLS)"], ["ftp", "FTP server (unencrypted)"], ["s3", "S3 object storage (AWS S3, MinIO, Ceph, Wasabi, R2 …)"]];
  function fileConnection() {
    const conn = st.cfg.connection, kind = conn.kind || "local", remote = kind !== "local" && kind !== "s3";
    if (kind === "s3") return s3Connection();
    const where = h("fieldset", {}, h("legend", {}, "Where the files are"), h("div", {class: "form-grid"},
      field("Source", sel("f-kind", kind, FILE_KINDS, (v) => { conn.kind = v; if (v === "s3") { s3Reset(conn); render(); return; } if (v === "local") { for (const k of ["host", "port", "username", "password_ref", "private_key_ref", "host_key_fingerprint", "tls"]) delete conn[k]; }
        else if (!conn.port || [21, 22].includes(Number(conn.port))) conn.port = v === "sftp" ? 22 : 21;
        if (v === "ftps") conn.tls = {enabled: true, ...(conn.tls || {})}; else if (v !== "local") delete conn.tls; render(); })),
      field(remote ? "Folder on the server" : "Folder", inp("f-root", conn.root, (v) => { conn.root = v.trim(); }, {placeholder: remote ? "/exports" : "/exports (mounted read-only into the connector)", class: "mono"}),
        remote ? "File patterns are relative to this folder." : "Mount the share read-only into the connector's container."),
      remote ? field("Server (host or IP)", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.20.0.40"})) : null,
      remote ? field("Port", optNum("f-port", conn.port, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535})) : null,
      remote ? field("User name", inp("f-file-user", conn.username, (v) => { conn.username = v.trim(); }, {placeholder: kind === "sftp" ? "opcare" : "opcare or anonymous", autocomplete: "off"})) : null,
      remote ? secretField("Password", "password", conn, "password_ref", kind === "sftp" ? "Or use a private key below." : "Stored on the edge node, never in the configuration.", kind === "sftp") : null,
      kind === "sftp" ? secretArea("Private key (OpenSSH, optional)", "private-key", conn, "private_key_ref", "Instead of a password: the key whose public half is on the server.") : null,
      kind === "sftp" ? field("Server key fingerprint", inp("f-hostkey", conn.host_key_fingerprint, (v) => { setOpt(conn, "host_key_fingerprint", v.trim()); }, {placeholder: "SHA256:… (shown by Test connection)", class: "mono"}),
        "Pin it so a different server is refused.") : null,
      field("Time zone of times without one", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; }))), kind === "ftps" ? tlsDetails(conn) : null,
      h("p", {class: "muted small"}, "Read-only: the connector lists and reads files. It never writes, renames, moves or deletes a file, so the exporting system keeps its folder as it is."));
    return [where];
  }
  const S3_FIELDS = ["bucket", "region", "endpoint", "path_style", "access_key_id", "secret_access_key_ref", "session_token_ref"];
  function s3Reset(conn) {
    for (const k of ["host", "port", "username", "password_ref", "private_key_ref", "host_key_fingerprint", "tls"]) delete conn[k];
    Object.assign(conn, {kind: "s3", bucket: conn.bucket || "", region: conn.region || "us-east-1", access_key_id: conn.access_key_id || "", root: conn.root || "/"});
  }
  function s3Connection() {
    const conn = st.cfg.connection, custom = conn.endpoint !== undefined;
    const where = h("fieldset", {}, h("legend", {}, "Where the files are — S3 object storage"), h("div", {class: "form-grid"},
      field("Source", sel("f-kind", "s3", FILE_KINDS, (v) => { conn.kind = v; for (const k of S3_FIELDS) delete conn[k]; if (v !== "local") conn.port = v === "sftp" ? 22 : 21; if (v === "ftps") conn.tls = {enabled: true}; render(); })),
      field("Service", sel("f-s3-svc", custom ? "custom" : "aws", [["aws", "Amazon S3"], ["custom", "S3-compatible (MinIO, Ceph, Wasabi, Cloudflare R2, GCS …)"]], (v) => {
        if (v === "aws") { delete conn.endpoint; delete conn.path_style; } else conn.endpoint = conn.endpoint || "https://"; render(); })),
      custom ? field("Endpoint URL", inp("f-s3-endpoint", conn.endpoint, (v) => { conn.endpoint = v.trim(); }, {class: /^https?:\/\/[^\s/]+\/?$/.test(conn.endpoint || "") ? "mono" : "mono invalid", placeholder: "https://minio.plant.local:9000"})) : null,
      field("Bucket", inp("f-s3-bucket", conn.bucket, (v) => { conn.bucket = v.trim(); }, {class: /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/.test(conn.bucket || "") ? "mono" : "mono invalid", placeholder: "plant-exports"})),
      field("Region", inp("f-s3-region", conn.region, (v) => { conn.region = v.trim() || "us-east-1"; }, {class: "mono", placeholder: "eu-central-1"}), custom ? "Most S3-compatible services accept us-east-1." : null),
      field("Key prefix (folder)", inp("f-root", conn.root, (v) => { conn.root = v.trim() || "/"; }, {class: "mono", placeholder: "lims/plant-1 (or / for the whole bucket)"}), "File patterns are relative to this prefix."),
      custom ? field("Addressing", sel("f-s3-style", conn.path_style === false ? "virtual" : "path", [["path", "Path style (endpoint/bucket/key)"], ["virtual", "Virtual-hosted (bucket.endpoint/key)"]], (v) => { if (v === "path") delete conn.path_style; else conn.path_style = false; })) : null,
      field("Access key ID", inp("f-s3-key", conn.access_key_id, (v) => { conn.access_key_id = v.trim(); }, {class: "mono", autocomplete: "off", placeholder: "AKIA…"})),
      secretField("Secret access key", "s3-secret", conn, "secret_access_key_ref", "Stored on the edge node, never in the configuration. A key that may only list and read this prefix is enough."),
      secretField("Session token (optional)", "s3-token", conn, "session_token_ref", "Only for temporary credentials (STS).", true),
      field("Time zone of times without one", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; }))),
      custom && /^https:/.test(conn.endpoint || "") ? secretArea("CA certificate (PEM, optional)", "ca-cert", conn.tls || (conn.tls = {}), "ca_cert_ref", "Only for a private CA. Empty = the system's trusted CAs.") : null,
      h("p", {class: "muted small"}, "Read-only: requests are signed GETs only — list objects and read them (Signature Version 4). Nothing is uploaded, copied, tagged or deleted."));
    return [where];
  }
  function fileEditor() {
    const acq = st.cfg.acquisition, fs = acq.files || (acq.files = []);
    const cards = fs.map((f, i) => { const fmt = f.format || "csv";
      return h("fieldset", {class: "record-card"}, h("legend", {}, `Files ${f.id || i + 1}`), h("div", {class: "form-grid"},
        field("File entry ID", inp(`fl-id-${i}`, f.id, (v) => { const old = f.id; f.id = v.trim(); st.cfg.points.forEach((p) => { if (p.address.file === old) p.address.file = f.id; }); }, {class: RECORD_ID.test(f.id || "") ? "mono" : "mono invalid"})),
        field("File name pattern", inp(`fl-pat-${i}`, f.pattern, (v) => { f.pattern = v.trim(); }, {placeholder: "lims/results_*.csv", class: "mono"}), "* and ? in the file name only."),
        field("Format", sel(`fl-fmt-${i}`, fmt, [["csv", "CSV"], ["json", "JSON"], ["jsonl", "JSON Lines"]], (v) => { f.format = v; if (v === "json") f.mode = "latest"; render(); })),
        field("Read", sel(`fl-mode-${i}`, f.mode || "latest", fmt === "json" ? [["latest", "The newest file"]] : [["latest", "The newest file (each change)"], ["new_rows", "New rows of growing logs"]], (v) => { f.mode = v; render(); })),
        fmt === "csv" ? field("Separator", sel(`fl-del-${i}`, f.delimiter || ",", [[",", ", comma"], [";", "; semicolon"], ["\t", "tab"], ["|", "| pipe"], [" ", "space"]], (v) => { if (v === ",") delete f.delimiter; else f.delimiter = v; })) : null,
        fmt === "csv" ? field("Decimal", sel(`fl-dec-${i}`, f.decimal || ".", [[".", "1.5"], [",", "1,5"]], (v) => { if (v === ".") delete f.decimal; else f.decimal = v; })) : null,
        fmt === "csv" ? field("Lines before the header", optNum(`fl-skip-${i}`, f.skip_rows ?? 0, (v) => { setOpt(f, "skip_rows", v || undefined); }, {min: 0, max: 100})) : null,
        fmt === "csv" ? field("Header line", h("label", {class: "check"}, h("input", {type: "checkbox", id: `fl-hdr-${i}`, checked: f.header !== false,
          onchange: (e) => { if (e.target.checked) { delete f.header; delete f.columns; } else { f.header = false; f.columns = f.columns || ["col1", "col2"]; } render(); }}), " The first line names the columns")) : null,
        fmt === "csv" && f.header === false ? field("Column names", inp(`fl-cols-${i}`, (f.columns || []).join(", "), (v) => { f.columns = v.split(",").map((x) => x.trim()).filter(Boolean); }, {class: "mono"})) : null,
        field("Encoding", sel(`fl-enc-${i}`, f.encoding || "utf-8", [["utf-8", "UTF-8"], ["utf-8-sig", "UTF-8 with BOM (Excel)"], ["cp1252", "Windows-1252"], ["latin-1", "Latin-1"], ["utf-16", "UTF-16"]], (v) => { if (v === "utf-8") delete f.encoding; else f.encoding = v; })),
        fmt !== "json" ? field("Key column (tag name)", inp(`fl-key-${i}`, f.key_column, (v) => { setOpt(f, "key_column", v.trim()); }, {placeholder: "optional, e.g. parameter"})) : null,
        fmt !== "json" ? field("Value column", inp(`fl-val-${i}`, f.value_column, (v) => { setOpt(f, "value_column", v.trim()); }, {placeholder: "optional, e.g. result"})) : null,
        field(fmt === "json" ? "Time pointer" : "Time column", inp(`fl-time-${i}`, f.time_column, (v) => { setOpt(f, "time_column", v.trim()); }, {placeholder: fmt === "json" ? "/time (optional)" : "optional: else the file's time"})),
        f.time_column && fmt !== "json" ? field("Time format", inp(`fl-tfmt-${i}`, f.time_format, (v) => { setOpt(f, "time_format", v); }, {placeholder: "ISO or %d.%m.%Y %H:%M:%S", class: "mono"})) : null,
        field("Check every (s)", optNum(`fl-scan-${i}`, f.scan_ms ? f.scan_ms / 1000 : "", (v) => { setOpt(f, "scan_ms", v ? Math.round(v * 1000) : undefined); }, {min: 1, placeholder: String((acq.default_scan_ms || 60000) / 1000)}))),
        h("button", {type: "button", class: "btn ghost", onclick: () => { fs.splice(i, 1); render(); }}, "Remove")); });
    return h("div", {class: "records"}, cards,
      h("button", {type: "button", class: "btn", id: "add-file", onclick: () => { fs.push({id: recordId(`files-${fs.length + 1}`, fs), pattern: "*.csv"}); render(); }}, "Add file entry"));
  }
  function step3file() {
    const c = st.cfg, fs = c.acquisition.files || [], canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => { const f = fs.find((x) => x.id === p.address.file) || {}, json = f.format === "json";
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-file-${i}`, p.address.file, fs.map((x) => [x.id, x.id]), (v) => { p.address.file = v; render(); })),
        h("td", {}, json ? inp(`p-ptr-${i}`, p.address.pointer, (v) => { p.address.pointer = v.trim(); delete p.address.column; }, {"aria-label": "JSON pointer", placeholder: "/obs/[name=temp]/value", class: "mono"})
          : inp(`p-col-${i}`, p.address.column, (v) => { setOpt(p.address, "column", v.trim()); }, {"aria-label": "Column", placeholder: f.value_column || "column", class: "mono"})),
        h("td", {}, json || !f.key_column ? h("span", {class: "muted"}, "—") : inp(`p-key-${i}`, p.address.key, (v) => { setOpt(p.address, "key", v); }, {"aria-label": "Key", placeholder: f.mode === "new_rows" ? "all rows" : "last row", class: "mono"})),
        typeCell(p, i), ...scaleCells(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const tools = h("div", {class: "toolbar wrap"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", disabled: !fs.length, onclick: () => { const f = fs[0];
        c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {file: f.id, ...(f.format === "json" ? {pointer: "/"} : {column: ""})}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy || !fs.length, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse files"),
      h("span", {class: "sep"}, "Find files:"), inp("find-files", st.findFiles || "", (v) => { st.findFiles = v.trim(); }, {placeholder: "exports/*.csv", class: "mono", style: "width:180px", "aria-label": "File pattern to find"}),
      h("button", {type: "button", class: "btn", id: "find-files-btn", disabled: st.browse?.busy || !st.findFiles, onclick: () => { st.uaPath = []; discover({address: st.findFiles}); }}, "List"));
    return h("div", {class: "step3"}, h("h3", {}, "Files"), fileEditor(), h("h3", {}, "Tags"), tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "File entry", "Column / pointer", "Key", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [240, 120, 200, 130, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }
  function addRecordFromBrowse(item, p) {
    const acq = st.cfg.acquisition;
    if (item.query) {                                    // sql: a ready query for the column's table
      const qs = acq.queries || (acq.queries = []);
      let q = qs.find((x) => x.sql === item.query.sql);
      if (!q) { q = {...item.query, id: qs.some((x) => x.id === item.query.id) ? recordId(item.query.id, qs) : item.query.id}; qs.push(q); }
      p.address.query = q.id;
      p.tag_id = uniqueTag(`${q.id}-${item.name}`);
    }
    if (item.request) {                                  // rest: the path that was tried becomes a request
      const rs = acq.requests || (acq.requests = []);
      let r = rs.find((x) => x.path === item.request.path && JSON.stringify(x.query || {}) === JSON.stringify(item.request.query || {}));
      if (!r) { r = {...item.request, id: rs.some((x) => x.id === item.request.id) ? recordId(item.request.id, rs) : item.request.id}; rs.push(r); }
      p.address.request = r.id;
    }
    if (st.cfg.type === "rest" || (st.cfg.type === "file" && p.address.pointer)) {
      const parts = String(p.address.pointer || "").split("/").filter(Boolean).map((x) => x.replace(/^\[[^=]+=(.*)\]$/, "$1"));
      p.tag_id = uniqueTag(`${p.address.request || p.address.file}-${parts.slice(-2).join("-")}`);
    }
    if (st.cfg.type === "file" && p.address.column) p.tag_id = uniqueTag(`${p.address.file}-${p.address.column}`);
    p.data_type = item.data_type || "float";
  }
  function useFilePattern(item) {
    const fs = st.cfg.acquisition.files || (st.cfg.acquisition.files = []);
    if (!fs.some((x) => x.pattern === item.file.pattern)) fs.push({...item.file, id: fs.some((x) => x.id === item.file.id) ? recordId(item.file.id, fs) : item.file.id});
    st.browse = null; render();
  }

  // ---------------- step 2 and 3: medical — HL7 v2, ASTM / LIS2-A2, IEEE 11073 SDC, FHIR R4 (spec 14a, 15.14-15.17)
  const MED_TYPES = new Set(["hl7", "astm", "sdc", "fhir"]);
  const PRIVACY_MODES = [["pseudonymize", "Pseudonymise (recommended)"], ["drop", "Drop them"], ["keep", "Keep them (hospital network only)"]];
  const HL7_FIELDS = [["value", "Value (OBX-5)"], ["abnormal_flags", "Abnormal flags (OBX-8)"], ["status", "Result status (OBX-11)"], ["alarm", "Alarm (ORU^R40)"]];
  const ASTM_FIELDS = [["value", "Result value"], ["abnormal_flag", "Abnormal flag (H, L, …)"], ["status", "Result status"], ["units", "Units"]];
  const SDC_FIELDS = [["value", "Metric value"], ["validity", "Measurement validity"], ["presence", "Alert presence"]];
  const FHIR_FIELDS = [["value", "Value"], ["status", "Status"], ["interpretation", "Interpretation (H, L, A …)"]];
  const FHIR_AUTH = [["none", "None"], ["basic", "User name and password (Basic)"], ["bearer", "Token (Bearer)"], ["oauth2", "OAuth 2.0 client credentials"],
    ["smart_backend", "SMART Backend Services (signed JWT)"]];
  const MED_ENC = [["utf-8", "UTF-8"], ["latin-1", "Latin-1 (ISO 8859-1)"], ["cp1252", "Windows-1252"], ["ascii", "ASCII"]];
  const medFieldType = (type, f) => f === "alarm" || f === "presence" ? "bool" : f && f !== "value" ? "string" : "float";
  function privacyFieldset(conn) {
    const pv = conn.privacy || (conn.privacy = {mode: "pseudonymize"}), mode = pv.mode || "pseudonymize";
    return h("fieldset", {}, h("legend", {}, "Patient data"), h("div", {class: "form-grid"},
      field("Patient identifiers", sel("f-privacy", mode, PRIVACY_MODES, (v) => { pv.mode = v; if (v !== "pseudonymize") delete pv.key_ref; render(); })),
      mode === "pseudonymize" ? secretField("Pseudonym key", "pseudonym-key", pv, "key_ref",
        "Optional. Empty: the edge node creates a key and keeps it. Give every source of one hospital the same key so a patient keeps the same pseudonym.", true) : null),
      h("p", {class: "muted small"}, mode === "keep" ? "Patient IDs are published as received. Names, birth dates and addresses still never leave the connector."
        : mode === "drop" ? "No patient reference is published: values carry only the location, device and code."
        : "Patient IDs become p-… pseudonyms (HMAC-SHA256 with the key). Names, birth dates and addresses never leave the connector."));
  }
  function sendersFieldset(conn, legend, help) {
    const ss = conn.senders || (conn.senders = [{id: "sender-1", host: "", name: ""}]);
    const rows = ss.map((x, i) => h("tr", {},
      h("td", {}, inp(`s-id-${i}`, x.id, (v) => { st.cfg.points.forEach((p) => { if (p.address.sender === x.id) p.address.sender = v; }); x.id = v; }, {"aria-label": `Sender ${i + 1} ID`})),
      h("td", {}, inp(`s-host-${i}`, x.host, (v) => { x.host = v.trim(); }, {"aria-label": `Sender ${i + 1} address`, placeholder: "10.30.0.21 or 10.30.0.0/24"})),
      h("td", {}, inp(`s-name-${i}`, x.name, (v) => { x.name = v; }, {"aria-label": `Sender ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ss.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ss.splice(i, 1); render(); }}, "Remove") : null)));
    return h("fieldset", {}, h("legend", {}, legend), h("p", {class: "muted small"}, help),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Sender ID", "IP address or network", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-sender", onclick: () => { ss.push({id: `sender-${ss.length + 1}`, host: "", name: ""}); render(); }}, "Add sender"));
  }
  const listenFields = (conn, port) => [
    field("Listen on address", inp("f-bind-host", conn.bind_host ?? "0.0.0.0", (v) => { conn.bind_host = v.trim() || "0.0.0.0"; }, {placeholder: "0.0.0.0 = all"})),
    field("TCP port", optNum("f-bind-port", conn.bind_port, (v) => { setOpt(conn, "bind_port", v); }, {min: 1, max: 65535, placeholder: String(port)}))];
  const connectFields = (conn, what) => [
    field(`${what} (host or IP)`, inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.30.0.21"})),
    field("TCP port", optNum("f-port", conn.port, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535}))];
  function medTls(conn, server) {
    const t = conn.tls;
    return h("div", {}, h("div", {class: "form-grid"}, field("Encryption", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-med-tls", checked: Boolean(t?.enabled),
      onchange: (e) => { if (e.target.checked) conn.tls = {enabled: true}; else delete conn.tls; render(); }}), server ? " TLS (the senders connect with TLS)" : " TLS"))),
      t?.enabled ? h("div", {class: "form-grid"},
        secretArea(server ? "Edge node certificate (PEM)" : "Client certificate (PEM)", "client-cert", t, "client_cert_ref", server ? "Required: the senders check it." : "For servers that ask for one (mutual TLS)."),
        secretArea(server ? "Edge node private key (PEM)" : "Client private key (PEM)", "client-key", t, "client_key_ref"),
        secretArea(server ? "CA of the senders' certificates (PEM)" : "CA certificate (PEM)", "ca-cert", t, "ca_cert_ref", server ? "Optional: then each sender must show a certificate from this CA." : "Only for a private CA."),
        !server ? field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(t.insecure_skip_verify),
          onchange: (e) => { if (e.target.checked) t.insecure_skip_verify = true; else delete t.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)")) : null) : null);
  }

  function hl7Connection() {
    const conn = st.cfg.connection, listen = (conn.mode || "listen") === "listen";
    const link = h("fieldset", {}, h("legend", {}, "Gateway link (MLLP)"), h("div", {class: "form-grid"},
      field("Who connects", sel("f-hl7-mode", conn.mode || "listen", [["listen", "The gateway sends to the edge node (listen)"], ["connect", "The edge node connects to the gateway"]], (v) => {
        conn.mode = v; if (v === "listen") { delete conn.host; delete conn.port; conn.bind_port = conn.bind_port || 2575; conn.senders = conn.senders || [{id: "sender-1", host: "", name: ""}]; }
        else { delete conn.bind_port; delete conn.bind_host; delete conn.senders; conn.host = conn.host || ""; } render(); })),
      ...(listen ? listenFields(conn, 2575) : connectFields(conn, "Gateway"))), medTls(conn, listen));
    const msgs = h("fieldset", {}, h("legend", {}, "Messages"), h("div", {class: "form-grid"},
      field("Character set", sel("f-enc", conn.encoding || "utf-8", MED_ENC, (v) => { conn.encoding = v; }), "Used when MSH-18 does not name one."),
      field("Time zone of times without one", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; })),
      field("Acknowledgements", sel("f-ack", conn.ack || "original", [["original", "Answer each message (MSA AA / AE)"], ["none", "None (the gateway expects no answer)"]], (v) => { conn.ack = v; })),
      field("Silent sender after (s)", optNum("f-silence", conn.silence_timeout_s ?? 300, (v) => { conn.silence_timeout_s = v ?? 300; }, {min: 0, max: 86400}), "No message for this long → its values turn Bad. 0 = never."),
      field("Largest message (kB)", optNum("f-maxkb", conn.max_message_kb ?? 1024, (v) => { conn.max_message_kb = v ?? 1024; }, {min: 1, max: 16384}))),
      h("p", {class: "muted small"}, "Read-only: observations (ORU^R01, IHE PCD-01) and alarms (ORU^R40, PCD-04) are received. The only messages sent are the HL7 acknowledgements; no orders, queries or ADT."));
    return [link, ...(listen ? [sendersFieldset(conn, "Senders (gateways allowed to connect)", "Connections from any other address are refused.")] : []), msgs, privacyFieldset(conn)];
  }
  function astmConnection() {
    const conn = st.cfg.connection, tr = conn.transport || "tcp_listen";
    const ser = conn.serial || {};
    const link = h("fieldset", {}, h("legend", {}, "Analyzer link"), h("div", {class: "form-grid"},
      field("Connection", sel("f-astm-transport", tr, [["tcp_listen", "TCP: the analyzer connects to the edge node"], ["tcp_connect", "TCP: the edge node connects to the analyzer"], ["serial", "RS-232 serial line"]], (v) => {
        conn.transport = v; for (const k of ["bind_host", "bind_port", "senders", "host", "port", "serial"]) delete conn[k];
        if (v === "tcp_listen") Object.assign(conn, {bind_port: 5001, senders: [{id: "analyzer-1", host: "", name: ""}]});
        if (v === "tcp_connect") Object.assign(conn, {host: "", port: 5001});
        if (v === "serial") { conn.serial = {device: "", baud: 9600, parity: "N", data_bits: 8, stop_bits: 1}; conn.framing = "e1381"; } render(); })),
      ...(tr === "tcp_listen" ? listenFields(conn, 5001) : tr === "tcp_connect" ? connectFields(conn, "Analyzer") : [
        field("Serial port", inp("f-serial", ser.device, (v) => { ser.device = v.trim(); }, {placeholder: "/dev/ttyUSB0 or COM3"})),
        field("Baud rate", sel("f-baud", ser.baud ?? 9600, [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200].map((b) => [b, String(b)]), (v) => { ser.baud = Number(v); })),
        field("Parity", sel("f-parity", ser.parity || "N", [["N", "None"], ["E", "Even"], ["O", "Odd"]], (v) => { ser.parity = v; })),
        field("Data bits", sel("f-databits", ser.data_bits ?? 8, [[8, "8"], [7, "7"]], (v) => { ser.data_bits = Number(v); })),
        field("Stop bits", sel("f-stop", ser.stop_bits ?? 1, [[1, "1"], [2, "2"]], (v) => { ser.stop_bits = Number(v); }))]),
      field("Framing", sel("f-framing", conn.framing || "e1381", [["e1381", "ASTM E1381 / LIS1-A (ENQ, frames, checksums)"], ["none", "Records only (no E1381 framing, TCP)"]], (v) => { conn.framing = v; })),
      field("Character set", sel("f-enc", conn.encoding || "latin-1", [["latin-1", "Latin-1 (ISO 8859-1)"], ["utf-8", "UTF-8"], ["cp1252", "Windows-1252"], ["ascii", "ASCII"]], (v) => { conn.encoding = v; })),
      field("Time zone of the analyzer", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; }), "ASTM times carry no zone."),
      field("Silent analyzer after (s)", optNum("f-silence", conn.silence_timeout_s ?? 0, (v) => { conn.silence_timeout_s = v ?? 0; }, {min: 0, max: 86400}), "0 = never (analyzers are often quiet between runs).")),
      h("p", {class: "muted small"}, "Read-only: results (R records) are received. The connector only answers the link (ACK / NAK); it never sends orders, host queries or worklists."));
    return [link, ...(tr === "tcp_listen" ? [sendersFieldset(conn, "Senders (analyzers allowed to connect)", "Connections from any other address are refused.")] : []), privacyFieldset(conn)];
  }
  function sdcConnection() {
    const conn = st.cfg.connection, ds = conn.devices || (conn.devices = [{id: "device-1", epr: "", name: ""}]);
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-epr-${i}`, d.epr, (v) => { setOpt(d, "epr", v.trim()); }, {"aria-label": `Device ${i + 1} endpoint reference`, placeholder: "urn:uuid:…", class: "mono"})),
      h("td", {}, inp(`d-addr-${i}`, d.address, (v) => { setOpt(d, "address", v.trim()); }, {"aria-label": `Device ${i + 1} address`, placeholder: "optional: https://10.30.2.40:6464/…", class: "mono"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "SDC devices (monitors, ventilators, pumps)"),
      h("p", {class: "muted small"}, "Give each device's endpoint reference (EPR, found by WS-Discovery on the network) or its fixed address. Browse in the next step lists the devices that answer discovery."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Endpoint reference (EPR)", "Address", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `device-${ds.length + 1}`, epr: "", name: ""}); render(); }}, "Add device"));
    const acq = st.cfg.acquisition;
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms, (v) => { acq.default_scan_ms = v ?? 1000; }, {min: 100}), "GetMdState for all tags of a device in one request."),
      field("Discovery wait (s)", optNum("f-disc", conn.discovery_timeout_s ?? 3, (v) => { conn.discovery_timeout_s = v ?? 3; }, {min: 1, max: 30}))), medTls(conn, false),
      h("p", {class: "muted small"}, "SDC devices normally require mutual TLS: enter the certificate and key the hospital's SDC CA issued for the edge node. "
        + "Read-only: only discovery, GetMdib and GetMdState; no set, activate or alert changes. Patient and location contexts are never read."));
    return [devices, timing];
  }
  function fhirConnection() {
    const conn = st.cfg.connection, auth = conn.auth || "none";
    const AUTH_KEYS = ["username", "password_ref", "token_ref", "token_url", "client_id", "client_secret_ref", "private_key_ref", "key_id", "scope"];
    const srv = h("fieldset", {}, h("legend", {}, "FHIR server"), h("div", {class: "form-grid"},
      field("Base URL", inp("f-base-url", conn.base_url, (v) => { conn.base_url = v.trim().replace(/\/+$/, ""); }, {placeholder: "https://fhir.hospital.example/r4", class: "mono"}), "The address before /Observation and /metadata."),
      field("Sign-in", sel("f-fhir-auth", auth, FHIR_AUTH, (v) => { conn.auth = v; for (const k of AUTH_KEYS) delete conn[k]; if (v === "smart_backend") conn.scope = "system/Observation.rs"; render(); })),
      auth === "basic" ? field("User name", inp("f-fhir-user", conn.username, (v) => { conn.username = v; })) : null,
      auth === "basic" ? secretField("Password", "password", conn, "password_ref") : null,
      auth === "bearer" ? secretField("Access token", "token", conn, "token_ref") : null,
      ["oauth2", "smart_backend"].includes(auth) ? field("Token URL", inp("f-token-url", conn.token_url, (v) => { conn.token_url = v.trim(); }, {placeholder: "https://auth.hospital.example/token", class: "mono"})) : null,
      ["oauth2", "smart_backend"].includes(auth) ? field("Client ID", inp("f-client-id", conn.client_id, (v) => { conn.client_id = v.trim(); })) : null,
      auth === "oauth2" ? secretField("Client secret", "client-secret", conn, "client_secret_ref") : null,
      auth === "smart_backend" ? secretArea("Private key (PEM, RSA or EC P-384)", "private-key", conn, "private_key_ref", "Register its public key (JWKS) with the EHR for this client.") : null,
      auth === "smart_backend" ? field("Key ID (kid)", inp("f-kid", conn.key_id, (v) => { setOpt(conn, "key_id", v.trim()); }, {placeholder: "optional"})) : null,
      ["oauth2", "smart_backend"].includes(auth) ? field("Scope", inp("f-scope", conn.scope, (v) => { setOpt(conn, "scope", v.trim()); }, {placeholder: "system/Observation.rs", class: "mono"})) : null,
      field("Time zone of dates without one", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; })),
      field("Timeout (ms)", optNum("f-fhir-timeout", conn.timeout_ms ?? 15000, (v) => { conn.timeout_ms = v ?? 15000; }, {min: 100, max: 120000}))),
      /^https:/.test(conn.base_url || "") ? h("div", {class: "form-grid"}, secretArea("CA certificate (PEM)", "ca-cert", conn.tls || (conn.tls = {}), "ca_cert_ref", "Only for a private CA."),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(conn.tls?.insecure_skip_verify),
          onchange: (e) => { conn.tls = conn.tls || {}; if (e.target.checked) conn.tls.insecure_skip_verify = true; else delete conn.tls.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null,
      h("p", {class: "muted small"}, "Read-only: the connector only searches (GET) and requests its token. It never creates, changes or deletes a resource."));
    return [srv, privacyFieldset(conn)];
  }
  function searchEditor() {
    const acq = st.cfg.acquisition, ss = acq.searches || (acq.searches = []);
    const rows = ss.map((s, i) => h("tr", {},
      h("td", {}, inp(`fs-id-${i}`, s.id, (v) => { const old = s.id; s.id = v.trim(); st.cfg.points.forEach((p) => { if (p.address.search === old) p.address.search = s.id; }); }, {class: RECORD_ID.test(s.id || "") ? "mono" : "mono invalid", "aria-label": "Search ID"})),
      h("td", {}, inp(`fs-params-${i}`, queryText(s.params), (v) => { const q = parseQuery(v); if (Object.keys(q).length) s.params = q; else delete s.params; }, {class: "mono", placeholder: "category=vital-signs&device=Device/monitor-1", "aria-label": "Search parameters"})),
      h("td", {}, sel(`fs-mode-${i}`, s.mode || "latest", [["latest", "Newest value"], ["history", "Every new value"]], (v) => { s.mode = v; if (v !== "history") delete s.history_backfill_s; render(); })),
      h("td", {}, optNum(`fs-scan-${i}`, s.scan_ms ? s.scan_ms / 1000 : "", (v) => { setOpt(s, "scan_ms", v ? Math.round(v * 1000) : undefined); }, {min: 1, placeholder: String((acq.default_scan_ms || 60000) / 1000), "aria-label": "Every (s)"})),
      h("td", {}, optNum(`fs-pages-${i}`, s.max_pages ?? 5, (v) => { s.max_pages = v ?? 5; }, {min: 1, max: 50, "aria-label": "Pages"})),
      h("td", {}, s.mode === "history" ? optNum(`fs-back-${i}`, (s.history_backfill_s ?? 3600) / 3600, (v) => { s.history_backfill_s = Math.round((v ?? 1) * 3600); }, {min: 0, max: 720, step: "any", "aria-label": "First run reads back (h)"}) : h("span", {class: "muted"}, "—")),
      h("td", {}, h("button", {type: "button", class: "btn ghost", onclick: () => { ss.splice(i, 1); render(); }}, "Remove"))));
    return h("div", {}, h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Search ID", "Observation search parameters", "Read", "Every (s)", "Pages", "Back (h)", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-search", onclick: () => { ss.push({id: recordId(`search-${ss.length + 1}`, ss), params: {category: "vital-signs"}}); render(); }}, "Add search"),
      h("p", {class: "muted small"}, "Each search reads Observations, e.g. category=vital-signs&device=Device/ward3-monitor or code=http://loinc.org|2339-0&patient=Patient/123. "
        + "The connector adds _sort, _count and _lastUpdated itself."));
  }
  function medStep3() {
    const c = st.cfg, t = c.type, conn = c.connection, canRead = st.mode === "edit" && st.sourceRunning;
    const pushed = t === "hl7" || t === "astm";
    const senders = [["", "any"], ...((conn.senders || []).map((x) => [x.id, x.id]))];
    const fields = t === "hl7" ? HL7_FIELDS : t === "astm" ? ASTM_FIELDS : t === "sdc" ? SDC_FIELDS : FHIR_FIELDS;
    const searches = (c.acquisition.searches || []).map((s) => [s.id, s.id]);
    const txt = (id, p, k, ph, attrs = {}) => h("td", {}, inp(id, p.address[k], (v) => { setOpt(p.address, k, v.trim()); }, {"aria-label": k, placeholder: ph, class: "mono", ...attrs}));
    const fieldCell = (p, i) => h("td", {}, sel(`p-field-${i}`, p.address.field || "value", fields, (v) => { if (v === "value") delete p.address.field; else p.address.field = v;
      p.data_type = medFieldType(t, v); if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } render(); }));
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...(t === "hl7" ? [txt(`p-code-${i}`, p, "code", "147842 (MDC) or LOINC"), txt(`p-loc-${i}`, p, "location", "ICU^^Bed 12"), txt(`p-dev-${i}`, p, "device", "optional"),
        h("td", {}, sel(`p-sender-${i}`, p.address.sender || "", senders, (v) => { setOpt(p.address, "sender", v); }))]
        : t === "astm" ? [txt(`p-test-${i}`, p, "test", "GLU"), txt(`p-ins-${i}`, p, "instrument", "optional"),
          h("td", {}, sel(`p-sender-${i}`, p.address.sender || "", senders, (v) => { setOpt(p.address, "sender", v); }))]
        : t === "sdc" ? [h("td", {}, sel(`p-dev-${i}`, p.address.device, (conn.devices || []).map((d) => [d.id, d.id]), (v) => { p.address.device = v; })), txt(`p-handle-${i}`, p, "handle", "descriptor handle")]
        : [h("td", {}, sel(`p-search-${i}`, p.address.search, searches, (v) => { p.address.search = v; })), txt(`p-code-${i}`, p, "code", "http://loinc.org|8867-4"),
          txt(`p-comp-${i}`, p, "component", "optional (BP: 8480-6)"), txt(`p-dev-${i}`, p, "device", "optional")]),
      fieldCell(p, i), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const blank = () => t === "hl7" ? {code: ""} : t === "astm" ? {test: ""} : t === "sdc" ? {device: (conn.devices || [])[0]?.id, handle: ""} : {search: searches[0]?.[0], code: ""};
    const browseOk = !pushed || canRead;
    const tools = h("div", {class: "toolbar wrap"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", disabled: t === "fhir" && !searches.length, onclick: () => {
        c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: blank(), data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy || !browseOk || (t === "fhir" && !searches.length), onclick: () => { st.uaPath = []; discover(pushed ? {listen_s: 5} : {}); }},
        st.browse?.busy ? "Reading…" : t === "sdc" ? "Browse devices" : t === "fhir" ? "Browse searches" : "Browse received values"),
      t === "fhir" ? [h("span", {class: "sep"}, "Try a search:"), inp("try-search", st.trySearch || "", (v) => { st.trySearch = v.trim(); }, {placeholder: "Observation?category=vital-signs", class: "mono", style: "width:260px", "aria-label": "Search to try"}),
        h("button", {type: "button", class: "btn", id: "try-search-btn", disabled: st.browse?.busy || !st.trySearch, onclick: () => { st.uaPath = []; discover({address: st.trySearch}); }}, "Run")] : null,
      h("span", {class: "muted small"}, pushed && !canRead ? "The gateway or analyzer sends its data: save and start the source, then Browse lists what has arrived (codes, locations, last values)."
        : t === "hl7" ? "Codes are MDC (IEEE 11073-10101) or LOINC. Location is PV1-3: unit^room^bed." : t === "astm" ? "Test codes as the analyzer sends them (R record, universal test ID)."
        : t === "sdc" ? "Browse finds the devices (WS-Discovery) and lists their metrics and alert conditions from the MDIB." : "Browse runs a search and lists every code, component and device with its last value."));
    const head = t === "hl7" ? ["Tag ID", "Code", "Location", "Device", "Sender"] : t === "astm" ? ["Tag ID", "Test", "Instrument", "Sender"]
      : t === "sdc" ? ["Tag ID", "Device", "Handle"] : ["Tag ID", "Search", "Code", "Component", "Device"];
    const widths = t === "hl7" ? [230, 130, 130, 110, 100] : t === "astm" ? [230, 110, 120, 100] : t === "sdc" ? [240, 120, 180] : [220, 110, 190, 150, 140];
    return h("div", {class: "step3"}, t === "fhir" ? [h("h3", {}, "Searches"), searchEditor(), h("h3", {}, "Tags")] : null, tools, browsePanel(), errorList(),
      tagTable([...head, "Field", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [...widths, 160, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }
  function addMedicalFromBrowse(item, p) {
    const a = item.address || {}, inf = item.info || {}, conn = st.cfg.connection;
    if (item.device_entry && !(conn.devices || []).some((d) => d.epr && d.epr === item.device_entry.epr)) {   // sdc: a device found by discovery
      const ds = conn.devices || (conn.devices = []);
      const blankOnly = ds.length === 1 && !ds[0].epr && !ds[0].address;
      const e = {...item.device_entry, id: ds.some((d) => d.id === item.device_entry.id) && !blankOnly ? recordId(item.device_entry.id, ds) : item.device_entry.id};
      if (blankOnly) ds.splice(0, 1, e); else ds.push(e);
      p.address.device = e.id;
    } else if (item.device_entry) p.address.device = conn.devices.find((d) => d.epr === item.device_entry.epr).id;
    if (item.search_entry) {                                                                                // fhir: the search that was tried
      const ss = st.cfg.acquisition.searches || (st.cfg.acquisition.searches = []);
      let s = ss.find((x) => JSON.stringify(x.params || {}) === JSON.stringify(item.search_entry.params || {}));
      if (!s) { s = {...item.search_entry, id: ss.some((x) => x.id === item.search_entry.id) ? recordId(item.search_entry.id, ss) : item.search_entry.id}; ss.push(s); }
      p.address.search = s.id;
    }
    const where = st.cfg.type === "hl7" ? (a.location || a.device || "").split("^").filter(Boolean).join("-") : st.cfg.type === "sdc" ? p.address.device
      : st.cfg.type === "astm" ? a.instrument || "" : "";
    p.tag_id = uniqueTag(`${where ? where + "-" : ""}${item.name.split(" › ").pop()}`);
    p.data_type = item.data_type || "float";
    if (inf.unit && numeric(p)) p.unit = inf.unit;
  }

  // ---------------- step 2 and 3: buildings — KNX IP and LonWorks over IP (spec 15.18, 15.19)
  const KNX_DPTS = [["1.001", "1.001 switch (on/off)"], ["1.002", "1.002 boolean"], ["1.005", "1.005 alarm"], ["1.009", "1.009 open/close"],
    ["1.018", "1.018 occupancy"], ["1.019", "1.019 window/door"], ["3.007", "3.007 dimming step"], ["5.001", "5.001 percent 0..100"],
    ["5.003", "5.003 angle"], ["5.010", "5.010 counter 0..255"], ["6.010", "6.010 counter −128..127"], ["7.001", "7.001 pulses 0..65535"],
    ["7.012", "7.012 current (mA)"], ["7.013", "7.013 brightness (lux)"], ["8.001", "8.001 pulses ±"], ["9.001", "9.001 temperature (°C)"],
    ["9.002", "9.002 temperature difference (K)"], ["9.004", "9.004 lux"], ["9.005", "9.005 wind speed (m/s)"], ["9.006", "9.006 pressure (Pa)"],
    ["9.007", "9.007 humidity (%)"], ["9.008", "9.008 air quality (ppm)"], ["9.020", "9.020 voltage (mV)"], ["9.024", "9.024 power (kW)"],
    ["10.001", "10.001 time of day"], ["11.001", "11.001 date"], ["12.001", "12.001 counter (unsigned)"], ["13.001", "13.001 counter (signed)"],
    ["13.010", "13.010 active energy (Wh)"], ["13.013", "13.013 active energy (kWh)"], ["14.019", "14.019 current (A)"], ["14.027", "14.027 voltage (V)"],
    ["14.033", "14.033 frequency (Hz)"], ["14.056", "14.056 power (W)"], ["14.068", "14.068 temperature (°C)"], ["16.001", "16.001 text (14 characters)"],
    ["17.001", "17.001 scene number"], ["19.001", "19.001 date and time"], ["20.102", "20.102 HVAC mode"], ["232.600", "232.600 RGB colour"]];
  const KNX_UNITS = {"5.001": "%", "5.003": "°", "7.012": "mA", "7.013": "lx", "9.001": "°C", "9.002": "K", "9.004": "lx", "9.005": "m/s", "9.006": "Pa",
    "9.007": "%", "9.008": "ppm", "9.020": "mV", "9.024": "kW", "13.010": "Wh", "13.013": "kWh", "14.019": "A", "14.027": "V", "14.033": "Hz", "14.056": "W", "14.068": "°C"};
  const KNX_READ = [["start", "At start"], ["poll", "At start and every scan"], ["never", "Never (telegrams only)"]];
  const GA_RE = /^([0-9]|[12][0-9]|3[01])\/[0-7]\/([0-9]{1,2}|1[0-9]{2}|2[0-4][0-9]|25[0-5])$/;
  const knxDpt = (s) => { const m = String(s || "").trim().match(/^(?:DPS?T-)?(\d{1,3})(?:[.-](\d{1,5}))?$/i); return m ? (m[2] !== undefined ? `${Number(m[1])}.${String(Number(m[2])).padStart(3, "0")}` : String(Number(m[1]))) : null; };
  const knxType = (dpt) => { const main = Number(String(dpt).split(".")[0]); return main === 1 ? "bool" : [4, 10, 11, 16, 19, 232, 251].includes(main) ? "string"
    : [5, 9, 14].includes(main) ? "float" : main === 20 ? "enum" : "int"; };
  function knxConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, routing = conn.mode === "routing";
    const link = h("fieldset", {}, h("legend", {}, "KNX IP"), h("div", {class: "form-grid"},
      field("Connection", sel("f-knx-mode", conn.mode || "tunnel", [["tunnel", "Tunnelling to a KNX IP interface or router"], ["routing", "Routing (KNX IP multicast)"]], (v) => {
        conn.mode = v; if (v === "routing") { delete conn.host; delete conn.nat; conn.port = 3671; conn.multicast_group = conn.multicast_group || "224.0.23.12"; conn.interface = conn.interface || "0.0.0.0"; conn.individual_address = conn.individual_address || "15.15.250"; }
        else { delete conn.multicast_group; delete conn.interface; delete conn.individual_address; conn.host = conn.host || ""; } render(); })),
      ...(routing ? [
        field("Multicast group", inp("f-mcast", conn.multicast_group, (v) => { conn.multicast_group = v.trim(); }, {class: "mono"})),
        field("UDP port", optNum("f-port", conn.port ?? 3671, (v) => { conn.port = v ?? 3671; }, {min: 1, max: 65535})),
        field("Edge node network card (IPv4)", inp("f-iface", conn.interface, (v) => { conn.interface = v.trim() || "0.0.0.0"; }, {placeholder: "0.0.0.0 = default"}), "The address on the KNX IP network."),
        field("Individual address for reads", inp("f-ia", conn.individual_address, (v) => { conn.individual_address = v.trim(); }, {class: "mono", placeholder: "15.15.250"}), "An address no device on the line uses.")] : [
        field("KNX IP interface (host or IP)", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.40.3.20"})),
        field("UDP port", optNum("f-port", conn.port ?? 3671, (v) => { conn.port = v ?? 3671; }, {min: 1, max: 65535})),
        field("Network address translation", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-nat", checked: conn.nat !== false,
          onchange: (e) => { conn.nat = e.target.checked; }}), " The interface answers to where requests come from (recommended)"))]),
      field("Group reads per second (at most)", optNum("f-rate", conn.reads_per_s ?? 5, (v) => { conn.reads_per_s = v ?? 5; }, {min: 0.1, max: 50, step: "any"}), "Keeps the bus load low."),
      field("Read again every (s)", optNum("f-scan", (acq.default_scan_ms ?? 60000) / 1000, (v) => { acq.default_scan_ms = Math.round((v ?? 60) * 1000); }, {min: 1}), "Only for tags set to read every scan."),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 3000, (v) => { acq.request_timeout_ms = v ?? 3000; }, {min: 100, max: 60000}))),
      h("p", {class: "muted small"}, routing ? "Routing hears every telegram on the KNX IP network. The edge node must be on that network: multicast does not pass routers."
        : "A KNX IP interface has only a few tunnels (often 1 to 8). This source uses one while it runs; Test connection uses another for a moment."),
      h("p", {class: "muted small"}, "Read-only: the connector only sends group reads. It never switches, dims or writes a group value, and never programs a device."));
    return [link];
  }
  function parseEtsExport(text) {
    const out = [], seen = new Set();
    const add = (ga, name, dpt) => { ga = String(ga || "").trim(); if (!GA_RE.test(ga) || seen.has(ga)) return; seen.add(ga); out.push({ga, name: String(name || "").trim(), dpt: knxDpt(String(dpt || "").split(/[ ,;]/)[0])}); };
    if (/^\s*</.test(text)) {                                                      // ETS XML export
      const doc = new DOMParser().parseFromString(text, "application/xml");
      doc.querySelectorAll("GroupAddress").forEach((g) => add(g.getAttribute("Address"), g.getAttribute("Name"), g.getAttribute("DPTs") || g.getAttribute("DatapointType")));
      return out;
    }
    const lines = text.split(/\r?\n/).filter((l) => l.trim());
    if (!lines.length) return out;
    const delim = [";", "\t", ","].map((d) => [d, (lines[0].match(new RegExp(d === "\t" ? "\t" : `\\${d}`, "g")) || []).length]).sort((a, b) => b[1] - a[1])[0][0];
    const cells = (l) => { const r = []; let cur = "", q = false; for (const ch of l) { if (ch === '"') q = !q; else if (ch === delim && !q) { r.push(cur); cur = ""; } else cur += ch; } r.push(cur); return r.map((x) => x.trim()); };
    const head = cells(lines[0]).map((x) => x.toLowerCase());
    let ai = head.findIndex((x) => x === "address" || x === "adresse"), ni = head.findIndex((x) => /group name|name|sub/.test(x)), di = head.findIndex((x) => /datapoint|dpt/.test(x));
    const body = ai >= 0 ? lines.slice(1) : lines;
    if (ai < 0) { const first = cells(lines[0]); ai = first.findIndex((x) => GA_RE.test(x)); ni = ai === 0 ? 1 : 0; di = first.findIndex((x) => /DPS?T-/i.test(x)); }
    body.forEach((l) => { const c = cells(l); add(c[ai], ni >= 0 ? c[ni] : "", di >= 0 ? c[di] : ""); });
    return out;
  }
  function etsImport() {
    const imp = st.etsImport;
    if (!imp) return null;
    const rows = imp.items || [];
    const withDpt = rows.filter((r) => r.dpt), have = new Set(st.cfg.points.map((p) => p.address.group_address));
    const todo = withDpt.filter((r) => !have.has(r.ga));
    return h("div", {class: "browse"}, h("div", {class: "row"}, h("b", {}, "Import ETS group addresses"),
      h("button", {type: "button", class: "btn ghost", onclick: () => { st.etsImport = null; render(); }}, "Close")),
      h("p", {class: "muted small"}, "In ETS: Group Addresses → right-click the top → Export Group Addresses (CSV or XML). Choose the file, or paste its content."),
      h("input", {type: "file", id: "ets-file", accept: ".csv,.xml,.txt", onchange: async (e) => { const f = e.target.files[0]; if (!f) return;
        const buf = await f.arrayBuffer(); let txt = new TextDecoder("utf-8").decode(buf); if (txt.includes("\ufffd")) txt = new TextDecoder("windows-1252").decode(buf);
        st.etsImport = {items: parseEtsExport(txt)}; render(); }}),
      h("textarea", {id: "ets-paste", rows: 4, class: "mono", placeholder: '"Group name";"Address";"Central";"Unfiltered";"Description";"DatapointType"\n"Room 101 temperature";"1/1/1";"";"";"";"DPST-9-1"',
        oninput: (e) => { st.etsImport = {items: parseEtsExport(e.target.value), text: e.target.value}; rerenderKeepFocus(); }, value: imp.text || ""}),
      h("p", {class: "small"}, rows.length ? `${rows.length} group address(es) found, ${withDpt.length} with a datapoint type, ${todo.length} not yet tags.`
        + (rows.length > withDpt.length ? " Addresses without a datapoint type are skipped: set the type in ETS, or add them by hand." : "") : "No group addresses found yet."),
      todo.length ? h("button", {type: "button", class: "btn primary", id: "ets-add", onclick: () => {
        todo.forEach((r) => { const dt = knxType(r.dpt); st.cfg.points.push({tag_id: uniqueTag(r.name || r.ga.replace(/\//g, "-")), address: {group_address: r.ga, dpt: r.dpt},
          data_type: dt, ...(KNX_UNITS[r.dpt] ? {unit: KNX_UNITS[r.dpt]} : {})}); });
        st.etsImport = null; render(); }}, `Add ${todo.length} tag(s)`) : null);
  }
  function step3knx() {
    const c = st.cfg, canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, inp(`p-ga-${i}`, p.address.group_address, (v) => { p.address.group_address = v.trim(); }, {"aria-label": "Group address", placeholder: "1/1/1",
        class: GA_RE.test(String(p.address.group_address || "")) ? "mono" : "mono invalid"})),
      h("td", {}, sel(`p-dpt-${i}`, p.address.dpt, KNX_DPTS.some(([k]) => k === p.address.dpt) ? KNX_DPTS : [[p.address.dpt, p.address.dpt], ...KNX_DPTS], (v) => {
        p.address.dpt = v; p.data_type = knxType(v); if (KNX_UNITS[v]) p.unit = KNX_UNITS[v]; if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } render(); })),
      h("td", {}, sel(`p-read-${i}`, p.address.read || "start", KNX_READ, (v) => { if (v === "start") delete p.address.read; else p.address.read = v; })),
      typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar wrap"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => {
        c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {group_address: "", dpt: "9.001"}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "ets-open", onclick: () => { st.etsImport = {items: []}; render(); }}, "Import ETS group addresses"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({listen_s: 10}); }}, st.browse?.busy ? "Listening…" : "Listen on the bus"),
      h("span", {class: "muted small"}, "Listening shows the group addresses that send telegrams within 10 s, with their value and likely datapoint types."));
    return h("div", {class: "step3"}, tools, etsImport(), browsePanel(), errorList(),
      tagTable(["Tag ID", "Group address", "Datapoint type", "Read", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [230, 120, 230, 170, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  const LON_TYPES = [["SNVT_temp_p", "SNVT_temp_p · temperature 0.01 °C"], ["SNVT_temp", "SNVT_temp · temperature 0.1 °C"], ["SNVT_temp_f", "SNVT_temp_f · temperature (float)"],
    ["SNVT_switch", "SNVT_switch · level % and state"], ["SNVT_lev_percent", "SNVT_lev_percent · percent 0.005 %"], ["SNVT_lev_cont", "SNVT_lev_cont · level 0.5 %"],
    ["SNVT_lev_disc", "SNVT_lev_disc · discrete level"], ["SNVT_hvac_mode", "SNVT_hvac_mode · HVAC mode"], ["SNVT_occupancy", "SNVT_occupancy · occupancy"],
    ["SNVT_amp", "SNVT_amp · current 0.1 A"], ["SNVT_amp_f", "SNVT_amp_f · current (float)"], ["SNVT_volt", "SNVT_volt · voltage 0.1 V"], ["SNVT_volt_f", "SNVT_volt_f · voltage (float)"],
    ["SNVT_power", "SNVT_power · power 0.1 W"], ["SNVT_power_f", "SNVT_power_f · power (float)"], ["SNVT_power_kilo", "SNVT_power_kilo · power 0.1 kW"],
    ["SNVT_elec_kwh", "SNVT_elec_kwh · energy kWh"], ["SNVT_elec_kwh_l", "SNVT_elec_kwh_l · energy 0.1 kWh"], ["SNVT_elec_whr_f", "SNVT_elec_whr_f · energy Wh (float)"],
    ["SNVT_freq_hz", "SNVT_freq_hz · frequency 0.1 Hz"], ["SNVT_press_p", "SNVT_press_p · pressure Pa"], ["SNVT_press_f", "SNVT_press_f · pressure (float)"],
    ["SNVT_flow", "SNVT_flow · flow l/s"], ["SNVT_flow_f", "SNVT_flow_f · flow (float)"], ["SNVT_lux", "SNVT_lux · illuminance"], ["SNVT_ppm", "SNVT_ppm · concentration"],
    ["SNVT_rpm", "SNVT_rpm · speed"], ["SNVT_count", "SNVT_count · counter"], ["SNVT_count_f", "SNVT_count_f · counter (float)"], ["SNVT_state", "SNVT_state · 16 bits"],
    ["SNVT_time_stamp", "SNVT_time_stamp · date and time"], ["raw:u8", "raw · 1 byte unsigned"], ["raw:s8", "raw · 1 byte signed"], ["raw:u16", "raw · 2 bytes unsigned"],
    ["raw:s16", "raw · 2 bytes signed"], ["raw:u32", "raw · 4 bytes unsigned"], ["raw:s32", "raw · 4 bytes signed"], ["raw:f32", "raw · 4-byte float"], ["raw:hex", "raw · bytes as hex"]];
  const LON_UNITS = {SNVT_temp_p: "°C", SNVT_temp: "°C", SNVT_temp_f: "°C", SNVT_switch: "%", SNVT_lev_percent: "%", SNVT_lev_cont: "%", SNVT_amp: "A", SNVT_amp_f: "A",
    SNVT_volt: "V", SNVT_volt_f: "V", SNVT_power: "W", SNVT_power_f: "W", SNVT_power_kilo: "kW", SNVT_elec_kwh: "kWh", SNVT_elec_kwh_l: "kWh", SNVT_elec_whr_f: "Wh",
    SNVT_freq_hz: "Hz", SNVT_press_p: "Pa", SNVT_press_f: "Pa", SNVT_flow: "l/s", SNVT_flow_f: "l/s", SNVT_lux: "lx", SNVT_ppm: "ppm", SNVT_rpm: "rpm"};
  const LON_FIELDS = {SNVT_switch: [["", "value (%)"], ["state", "state"], ["on", "on/off"]], SNVT_state: [["", "bits"], ...Array.from({length: 16}, (_, k) => [`bit${k}`, `bit ${k}`])]};
  const lonDataType = (t, f) => f === "on" || /^bit\d/.test(f || "") ? "bool" : t === "SNVT_time_stamp" || t === "raw:hex" ? "string"
    : ["SNVT_hvac_mode", "SNVT_occupancy", "SNVT_lev_disc"].includes(t) ? "enum" : /^raw:[us]\d|SNVT_count$|SNVT_elec_kwh$|SNVT_state/.test(t) || f === "state" ? "int" : "float";
  function lonConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, dom = conn.domain || (conn.domain = {id: "", subnet: 1, node: 126});
    const rs = conn.routers || (conn.routers = [{id: "router-1", host: "", name: ""}]), ds = conn.devices || (conn.devices = [{id: "device-1", subnet: 1, node: 1, name: ""}]);
    const routerRows = rs.map((x, i) => h("tr", {},
      h("td", {}, inp(`r-host-${i}`, x.host, (v) => { x.host = v.trim(); }, {"aria-label": `Router ${i + 1} address`, placeholder: "10.40.5.10"})),
      h("td", {}, optNum(`r-port-${i}`, x.port ?? 1628, (v) => { if (!v || v === 1628) delete x.port; else x.port = v; }, {min: 1, max: 65535, "aria-label": `Router ${i + 1} port`})),
      h("td", {}, inp(`r-name-${i}`, x.name, (v) => { x.name = v; }, {"aria-label": `Router ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, rs.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { rs.splice(i, 1); render(); }}, "Remove") : null)));
    const channel = h("fieldset", {}, h("legend", {}, "IP-852 channel"),
      h("p", {class: "muted small"}, "Add this edge node's IP address and UDP port to the channel in its configuration server (i.LON, SmartServer, L-IP …), then list the routers it talks to."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Router or device (IP)", "UDP port", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, routerRows)),
      h("button", {type: "button", class: "btn", id: "add-router", onclick: () => { rs.push({id: `router-${rs.length + 1}`, host: "", name: ""}); render(); }}, "Add router"),
      h("div", {class: "form-grid"},
        field("This node's UDP port", optNum("f-bind-port", conn.bind_port ?? 1628, (v) => { conn.bind_port = v ?? 1628; }, {min: 0, max: 65535}), "The port registered in the channel (1628)."),
        field("Domain ID (hex)", inp("f-domain", dom.id, (v) => { dom.id = v.trim().toLowerCase(); }, {class: /^([0-9a-f]{2}|[0-9a-f]{6}|[0-9a-f]{12})?$/i.test(dom.id || "") ? "mono" : "mono invalid", placeholder: "e.g. 4f (empty = 0-length)"}), "From the network database (LonMaker, NL220, IzoT CT)."),
        field("This node's subnet", optNum("f-subnet", dom.subnet, (v) => { dom.subnet = v; }, {min: 1, max: 255})),
        field("This node's node number", optNum("f-node", dom.node, (v) => { dom.node = v; }, {min: 1, max: 127}), "An address no device in the domain uses."),
        field("Answer timeout (ms)", optNum("f-timeout", conn.response_timeout_ms ?? 2000, (v) => { conn.response_timeout_ms = v ?? 2000; }, {min: 100, max: 30000})),
        field("Repeats", optNum("f-retries", conn.retries ?? 2, (v) => { conn.retries = v ?? 2; }, {min: 0, max: 5})),
        field("Read every (s)", optNum("f-scan", (acq.default_scan_ms ?? 10000) / 1000, (v) => { acq.default_scan_ms = Math.round((v ?? 10) * 1000); }, {min: 1}))));
    const devRows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, optNum(`d-subnet-${i}`, d.subnet, (v) => { setOpt(d, "subnet", v); }, {min: 1, max: 255, "aria-label": `Device ${i + 1} subnet`})),
      h("td", {}, optNum(`d-node-${i}`, d.node, (v) => { setOpt(d, "node", v); }, {min: 1, max: 127, "aria-label": `Device ${i + 1} node`})),
      h("td", {}, inp(`d-nid-${i}`, d.neuron_id, (v) => { setOpt(d, "neuron_id", v.trim().toLowerCase()); }, {"aria-label": `Device ${i + 1} Neuron ID`, placeholder: "optional, 12 hex digits", class: "mono"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "LonWorks devices"),
      h("p", {class: "muted small"}, "Subnet and node from the network database; or the Neuron ID (on the device label) to address it without them."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Subnet", "Node", "Neuron ID", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, devRows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { const last = ds[ds.length - 1];
        ds.push({id: `device-${ds.length + 1}`, subnet: last?.subnet || 1, node: Math.min(127, (last?.node || 0) + 1), name: ""}); render(); }}, "Add device"),
      h("p", {class: "muted small"}, "Read-only: the connector only fetches network variables and asks a node's status. It never updates a variable, binds, commissions or winks a node."));
    return [channel, devices];
  }
  function step3lon() {
    const c = st.cfg, devs = (c.connection.devices || []).map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => { const a = p.address, fields = LON_FIELDS[a.type];
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })),
        h("td", {}, optNum(`p-index-${i}`, a.index, (v) => { a.index = v; }, {min: 0, max: 4095, "aria-label": "NV index"})),
        h("td", {}, sel(`p-type-snvt-${i}`, a.type, LON_TYPES, (v) => { a.type = v; delete a.field; p.data_type = lonDataType(v); if (LON_UNITS[v]) p.unit = LON_UNITS[v]; else delete p.unit;
          if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } render(); })),
        h("td", {}, fields ? sel(`p-field-${i}`, a.field || "", fields, (v) => { setOpt(a, "field", v); p.data_type = lonDataType(a.type, v); render(); }) : h("span", {class: "muted"}, "—")),
        typeCell(p, i), ...scaleCells(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const last = c.points[c.points.length - 1];
        c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: last ? {...last.address, index: Number(last.address.index) + 1} : {device: devs[0]?.[0], index: 0, type: "SNVT_temp_p"},
          data_type: last ? last.data_type : "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse devices"),
      h("span", {class: "muted small"}, "Browse fetches each device's network variables by index and shows the SNVTs that fit their size; choose the type from the device's documentation."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "NV index", "SNVT / type", "Field", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [220, 110, 80, 250, 110, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: EtherNet/IP (spec 15.20) and PROFINET (spec 15.21)
  const ENIP_KINDS = [["logix", "Logix controller (tags)"], ["pccc", "MicroLogix / SLC / PLC-5 (data files)"], ["cip", "Other CIP device (attributes)"]];
  const CIP_TYPES = ["BOOL", "SINT", "INT", "DINT", "LINT", "USINT", "UINT", "UDINT", "ULINT", "REAL", "LREAL", "BYTE", "WORD", "DWORD", "LWORD", "SHORT_STRING", "STRING"].map((x) => [x, x]);
  const ENIP_TAG_RE = /^(Program:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*(\[[0-9, ]+\])?(\.([A-Za-z_][A-Za-z0-9_]*(\[[0-9, ]+\])?|[0-9]{1,2}))*$/;
  const PCCC_RE = /^(ST|[NFBTCSOILR])[0-9]{0,3}:[0-9]{1,3}(\.(PRE|ACC|LEN|POS))?(\/[0-9]{1,2})?$/i;
  const cipDataType = (t) => ["REAL", "LREAL"].includes(t) ? "float" : t === "BOOL" ? "bool" : /STRING/.test(t) ? "string" : "int";
  function enipConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "plc-1", host: "", kind: "logix", name: ""}]);
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {"aria-label": `Device ${i + 1} address`, placeholder: "10.20.1.10"})),
      h("td", {}, sel(`d-kind-${i}`, d.kind || "logix", ENIP_KINDS, (v) => { d.kind = v; if (v !== "logix") delete d.slot; render(); })),
      h("td", {}, (d.kind || "logix") === "logix" ? optNum(`d-slot-${i}`, d.slot, (v) => { setOpt(d, "slot", v); }, {min: 0, max: 31, placeholder: "none", "aria-label": `Device ${i + 1} slot`}) : h("span", {class: "muted"}, "—")),
      h("td", {}, optNum(`d-port-${i}`, d.port ?? 44818, (v) => { if (!v || v === 44818) delete d.port; else d.port = v; }, {min: 1, max: 65535, "aria-label": `Device ${i + 1} port`})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "Controllers and devices"),
      h("p", {class: "muted small"}, "ControlLogix: the address of the Ethernet module (1756-EN2T …) and the controller's slot in the chassis. CompactLogix, Micro800, MicroLogix and devices: their own address, no slot."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "IP address", "Kind", "Slot", "TCP port", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `plc-${ds.length + 1}`, host: "", kind: "logix", name: ""}); render(); }}, "Add device"));
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 1000, (v) => { acq.default_scan_ms = v ?? 1000; }, {min: 100})),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 3000, (v) => { acq.request_timeout_ms = v ?? 3000; }, {min: 100, max: 60000})),
      field("Several tags per request", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-batch", checked: conn.batch !== false,
        onchange: (e) => { conn.batch = e.target.checked; }}), " Multiple Service Packet (Logix; recommended)"))),
      h("p", {class: "muted small"}, "Read-only: the connector only reads tags, data files and attributes, with unconnected messages. It never writes a tag, changes the controller's mode or uses one of its CIP connections."));
    return [devices, timing];
  }
  function enipAddrText(a) {
    if (a.tag !== undefined) return a.tag;
    if (a.pccc !== undefined) return a.pccc;
    return a.class !== undefined ? `${a.class}/${a.instance ?? 1}/${a.attribute ?? 1}` : "";
  }
  function setEnipAddr(a, kind, v) {
    for (const k of ["tag", "pccc", "class", "instance", "attribute"]) delete a[k];
    v = v.trim();
    if (kind === "pccc") a.pccc = v.toUpperCase();
    else if (kind === "cip") { const [c, i, t] = v.split(/[\s/,]+/).map((x) => Number(x.startsWith("0x") ? parseInt(x, 16) : x)); a.class = c; a.instance = i ?? 1; a.attribute = t ?? 1; if (!a.cip_type) a.cip_type = "UINT"; }
    else a.tag = v;
  }
  function enipAddrOk(a, kind) {
    if (kind === "pccc") return PCCC_RE.test(a.pccc || "");
    if (kind === "cip") return [a.class, a.instance, a.attribute].every((x) => Number.isInteger(x) && x >= 0) && a.class >= 1 && a.attribute >= 1;
    return ENIP_TAG_RE.test(a.tag || "");
  }
  function step3enip() {
    const c = st.cfg, ds = c.connection.devices || [], devs = ds.map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const kindOf = (id) => (ds.find((d) => d.id === id)?.kind) || "logix";
    const rows = c.points.map((p, i) => { const a = p.address, kind = kindOf(a.device);
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { const t = enipAddrText(a); a.device = v; setEnipAddr(a, kindOf(v), t); if (kindOf(v) !== "cip") { delete a.cip_type; delete a.offset; delete a.bit; } render(); })),
        h("td", {}, inp(`p-addr-${i}`, enipAddrText(a), (v) => { setEnipAddr(a, kind, v); }, {"aria-label": kind === "logix" ? "Tag name" : kind === "pccc" ? "Data file address" : "Class / instance / attribute",
          placeholder: kind === "logix" ? "Tank_Level or Program:Main.Step" : kind === "pccc" ? "N7:0, F8:3, B3:0/5, T4:0.ACC" : "class/instance/attribute, e.g. 1/1/5",
          class: enipAddrOk(a, kind) ? "mono" : "mono invalid"})),
        h("td", {}, kind === "cip" ? sel(`p-ciptype-${i}`, a.cip_type || "UINT", CIP_TYPES, (v) => { a.cip_type = v; p.data_type = cipDataType(v); render(); }) : h("span", {class: "muted"}, "as stored")),
        typeCell(p, i), ...scaleCells(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const probe = st.enipProbe ?? "broadcast";
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const last = c.points[c.points.length - 1], dev = last?.address.device || devs[0]?.[0];
        c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {device: dev, ...(kindOf(dev) === "pccc" ? {pccc: "N7:0"} : kindOf(dev) === "cip" ? {class: 1, instance: 1, attribute: 1, cip_type: "UINT"} : {tag: ""})},
          data_type: kindOf(dev) === "logix" ? "float" : "int"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse tags"),
      h("span", {class: "small"}, " Find devices at ", inp("f-probe", probe, (v) => { st.enipProbe = v.trim(); }, {class: "mono", style: "width:150px", "aria-label": "List Identity address", placeholder: "broadcast or 10.20.1.255"})),
      h("button", {type: "button", class: "btn", id: "find-devices", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({address: st.enipProbe || "broadcast"}); }}, "Find devices"),
      h("span", {class: "muted small"}, "Browse lists a Logix controller's tags, programs and structures, the data files of a MicroLogix / SLC, or a device's identity."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "Tag / file / attribute", "CIP type", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [220, 100, 260, 120, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }
  const PN_VALUES = [["online", "Online (answers DCP)", "bool"], ["ip_address", "IP address", "string"], ["mac_address", "MAC address", "string"], ["vendor", "Vendor", "string"],
    ["vendor_id", "Vendor ID", "int"], ["device_id", "Device ID", "int"], ["type_of_station", "Type of station", "string"], ["name_of_station", "NameOfStation", "string"], ["device_role", "Role", "string"],
    ["order_id", "Order number (I&M0)", "string"], ["serial_number", "Serial number (I&M0)", "string"], ["hardware_revision", "Hardware revision (I&M0)", "int"],
    ["software_revision", "Firmware revision (I&M0)", "string"], ["revision_counter", "Revision counter (I&M0)", "int"], ["profile_id", "Profile ID (I&M0)", "int"],
    ["diagnosis_count", "Diagnosis entries", "int"], ["diagnosis_active", "Fault present", "bool"], ["maintenance_required", "Maintenance required", "bool"], ["diagnosis_text", "Diagnosis text", "string"]];
  const PN_SLOT_VALUES = new Set(["order_id", "serial_number", "hardware_revision", "software_revision", "revision_counter", "profile_id", "diagnosis_count", "diagnosis_active", "maintenance_required", "diagnosis_text"]);
  const PN_STANDARD = ["online", "order_id", "software_revision", "diagnosis_active", "maintenance_required", "diagnosis_text"];
  const pnDataType = (v) => (PN_VALUES.find((x) => x[0] === v) || [0, 0, "string"])[2];
  function profinetConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "device-1", name_of_station: "", name: ""}]);
    const net = h("fieldset", {}, h("legend", {}, "PROFINET network"), h("div", {class: "form-grid"},
      field("Edge node interface", inp("f-iface", conn.interface, (v) => { conn.interface = v.trim(); }, {class: "mono", placeholder: "eth1"}), "The network card on the PROFINET segment (Linux name)."),
      field("Look for devices every (s)", optNum("f-ident", conn.identify_interval_s ?? 30, (v) => { conn.identify_interval_s = v ?? 30; }, {min: 5, max: 3600}), "DCP Identify All."),
      field("Wait for answers (s)", optNum("f-ident-to", conn.identify_timeout_s ?? 2, (v) => { conn.identify_timeout_s = v ?? 2; }, {min: 0.5, max: 10, step: "any"})),
      field("Offline after missed rounds", optNum("f-missed", conn.missed_identifies ?? 2, (v) => { conn.missed_identifies = v ?? 2; }, {min: 1, max: 10})),
      field("Read diagnosis every (s)", optNum("f-scan", (acq.default_scan_ms ?? 10000) / 1000, (v) => { acq.default_scan_ms = Math.round((v ?? 10) * 1000); }, {min: 1})),
      field("Record read timeout (ms)", optNum("f-rpc-to", conn.rpc_timeout_ms ?? 2000, (v) => { conn.rpc_timeout_ms = v ?? 2000; }, {min: 100, max: 30000})),
      field("Diagnosis events", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-diag-ev", checked: conn.diagnosis_events !== false,
        onchange: (e) => { conn.diagnosis_events = e.target.checked; }}), " Raise an event when a diagnosis appears or goes"))),
      h("p", {class: "muted small"}, "The connector needs raw Ethernet on this interface: the edge agent runs it on the host network with only the NET_RAW capability."));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-nos-${i}`, d.name_of_station, (v) => { d.name_of_station = v.trim().toLowerCase(); }, {"aria-label": `Device ${i + 1} NameOfStation`, placeholder: "et200sp-tank1",
        class: /^[a-z0-9][a-z0-9.-]*$/.test(d.name_of_station || "") ? "mono" : "mono invalid"})),
      h("td", {}, inp(`d-ip-${i}`, d.ip, (v) => { setOpt(d, "ip", v.trim()); }, {"aria-label": `Device ${i + 1} IP`, placeholder: "from DCP"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "PROFINET devices"),
      h("p", {class: "muted small"}, "Each device by its NameOfStation, as in the PLC project (TIA Portal, STEP 7, Studio 5000 …). Browse on the next step lists every device that answers."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "NameOfStation", "IP address", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `device-${ds.length + 1}`, name_of_station: "", name: ""}); render(); }}, "Add device"),
      h("p", {class: "muted small"}, "Read-only: the connector only identifies devices and reads their identification and diagnosis records. It never renames a device, sets its IP address, makes it blink or joins the I/O exchange."));
    return [net, devices];
  }
  function step3profinet() {
    const c = st.cfg, devs = (c.connection.devices || []).map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => { const a = p.address, slotted = PN_SLOT_VALUES.has(a.value);
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })),
        h("td", {}, sel(`p-value-${i}`, a.value, PN_VALUES.map(([k, n]) => [k, n]), (v) => { a.value = v; p.data_type = pnDataType(v); if (!PN_SLOT_VALUES.has(v)) { delete a.slot; delete a.subslot; } if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } render(); })),
        h("td", {}, slotted ? optNum(`p-slot-${i}`, a.slot, (v) => { setOpt(a, "slot", v); }, {min: 0, max: 32767, placeholder: "all", "aria-label": "Slot"}) : h("span", {class: "muted"}, "—")),
        h("td", {}, slotted ? optNum(`p-subslot-${i}`, a.subslot, (v) => { setOpt(a, "subslot", v); }, {min: 1, max: 40959, placeholder: "all", "aria-label": "Subslot"}) : h("span", {class: "muted"}, "—")),
        typeCell(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const have = new Set(c.points.map((p) => JSON.stringify(p.address)));
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-standard", onclick: () => {
        for (const [d] of devs) for (const v of PN_STANDARD) { const a = {device: d, value: v};
          if (!have.has(JSON.stringify(a))) c.points.push({tag_id: uniqueTag(`${d}-${v.replace(/_/g, "-")}`), address: a, data_type: pnDataType(v)}); }
        render(); }}, "Add the usual values for every device"),
      h("button", {type: "button", class: "btn", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {device: devs[0]?.[0], value: "online"}, data_type: "bool"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Looking…" : "Browse devices"),
      h("span", {class: "muted small"}, "Process values are not read here: they stay with the PLC (read them with EtherNet/IP, Modbus or OPC UA)."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "Value", "Slot", "Subslot", "Type", canRead ? "Value" : "", ""], rows, [240, 120, 230, 80, 80, 120, canRead ? 100 : 10, 44]));
  }
  // ---------------- step 2 and 3: CoAP client and LwM2M server (spec 15.25, 15.26)
  const COAP_ACCEPT = [["", "device decides"], ["text", "text/plain"], ["json", "JSON"], ["cbor", "CBOR"], ["senml+json", "SenML JSON"], ["senml+cbor", "SenML CBOR"], ["octets", "octets (hex)"]];
  const COAP_PATH_RE = /^\/[^\s#]*$/;
  const LWM2M_PATH_RE = /^\/?[0-9]{1,5}\/[0-9]{1,5}\/[0-9]{1,5}(\/[0-9]{1,5})?$/;
  function pskCells(d, i, lwm2m) {
    const psk = (d.security || (lwm2m ? "psk" : "none")) === "psk";
    return [h("td", {}, sel(`d-sec-${i}`, d.security || (lwm2m ? "psk" : "none"), [["none", lwm2m ? "None (CoAP)" : "None (UDP)"], ["psk", "DTLS PSK"]], (v) => {
        d.security = v; if (v !== "psk") { delete d.psk_identity; delete d.psk_key_ref; } else if (!lwm2m && (!d.port || d.port === 5683)) delete d.port; render(); })),
      h("td", {}, psk ? inp(`d-ident-${i}`, d.psk_identity, (v) => { setOpt(d, "psk_identity", v.trim()); }, {"aria-label": `Device ${i + 1} PSK identity`, placeholder: "identity"}) : h("span", {class: "muted"}, "—")),
      h("td", {}, psk ? secretField("", `psk-${d.id}`, d, "psk_key_ref") : h("span", {class: "muted"}, "—"))];
  }
  function coapConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "device-1", host: "", name: ""}]);
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {"aria-label": `Device ${i + 1} address`, placeholder: "10.50.1.20 or fd00::20"})),
      h("td", {}, optNum(`d-port-${i}`, d.port, (v) => { setOpt(d, "port", v); }, {min: 1, max: 65535, "aria-label": `Device ${i + 1} port`, placeholder: d.security === "psk" ? "5684" : "5683"})),
      ...pskCells(d, i, false),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "CoAP devices and gateways"),
      h("p", {class: "muted small"}, "UDP port 5683, or 5684 with DTLS 1.2 and a pre-shared key (identity and key from the device's provisioning; the key in hex or as text)."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "IP address or host name", "Port", "Security", "PSK identity", "PSK key", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `device-${ds.length + 1}`, host: "", name: ""}); render(); }}, "Add device"));
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 10000, (v) => { acq.default_scan_ms = v ?? 10000; }, {min: 1000}), "For resources that are not observed."),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 5000, (v) => { acq.request_timeout_ms = v ?? 5000; }, {min: 500, max: 120000}))),
      h("p", {class: "muted small"}, "Read-only: the connector only sends GET (with Observe for pushed values). It never sends POST, PUT or DELETE."));
    return [devices, timing];
  }
  function step3coap() {
    const c = st.cfg, devs = (c.connection.devices || []).map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => { const a = p.address;
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })),
        h("td", {}, inp(`p-addr-${i}`, a.path, (v) => { a.path = v.trim(); }, {"aria-label": "Resource path", placeholder: "/sensors/temp", class: COAP_PATH_RE.test(a.path || "") ? "mono" : "mono invalid"})),
        h("td", {}, sel(`p-accept-${i}`, a.accept ?? "", COAP_ACCEPT, (v) => { setOpt(a, "accept", v); })),
        h("td", {}, inp(`p-ptr-${i}`, a.pointer, (v) => { setOpt(a, "pointer", v); }, {"aria-label": "Pointer", placeholder: "/battery or SenML name", class: "mono"})),
        h("td", {}, h("input", {type: "checkbox", id: `p-obs-${i}`, "aria-label": "Observe", style: "width:auto", checked: Boolean(a.observe), onchange: (e) => { setOpt(a, "observe", e.target.checked || undefined); }})),
        typeCell(p, i), ...scaleCells(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {device: c.points.at(-1)?.address.device || devs[0]?.[0], path: "/"}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse resources"),
      h("span", {class: "muted small"}, "Browse reads each device's /.well-known/core and a sample of every resource. Observe = the device pushes changes; otherwise it is read every scan."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "Resource", "Format", "Pointer", "Observe", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [210, 100, 190, 120, 130, 64, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function lwm2mConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "device-1", endpoint: "", security: "psk", name: ""}]);
    const listen = h("fieldset", {}, h("legend", {}, "LwM2M server (the devices register with the edge node)"), h("div", {class: "form-grid"},
      field("Listen on address", inp("f-bind-host", conn.bind_host, (v) => { setOpt(conn, "bind_host", v.trim()); }, {placeholder: "0.0.0.0 = all"})),
      field("CoAP port (UDP)", optNum("f-port", conn.port === null ? "" : conn.port ?? 5683, (v) => { conn.port = v ?? null; }, {min: 1024, max: 65535}), "Empty = off. Usually 5683."),
      field("CoAP over DTLS port (UDP)", optNum("f-dtls-port", conn.dtls_port === null ? "" : conn.dtls_port ?? 5684, (v) => { conn.dtls_port = v ?? null; }, {min: 1024, max: 65535}), "Empty = off. Usually 5684."),
      field("Unknown devices", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-unknown", checked: conn.accept_unknown !== false,
        onchange: (e) => { conn.accept_unknown = e.target.checked; }}), " List devices that try to register (they are refused until added)"))));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-ep-${i}`, d.endpoint, (v) => { d.endpoint = v.trim(); }, {"aria-label": `Device ${i + 1} endpoint name`, placeholder: "urn:imei:356938035643809", class: "mono"})),
      ...pskCells(d, i, true),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "Devices (endpoint names)"),
      h("p", {class: "muted small"}, "Provision each device with this edge node's address (coaps://…:5684), its endpoint name and its PSK. Over DTLS a device may only register with its own identity."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Endpoint name", "Security", "PSK identity", "PSK key", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `device-${ds.length + 1}`, endpoint: "", security: "psk", name: ""}); render(); }}, "Add device"));
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 300000, (v) => { acq.default_scan_ms = v ?? 300000; }, {min: 1000}), "For resources that are not observed. Sleeping (queue mode) devices are read when they wake."),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 10000, (v) => { acq.request_timeout_ms = v ?? 10000; }, {min: 1000, max: 120000}))),
      h("p", {class: "muted small"}, "Read-only: the server answers registrations and sends Read and Observe. It never writes, executes, creates or deletes, and offers no firmware update."));
    return [listen, devices, timing];
  }
  function step3lwm2m() {
    const c = st.cfg, devs = (c.connection.devices || []).map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => { const a = p.address;
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })),
        h("td", {}, inp(`p-addr-${i}`, a.path, (v) => { a.path = v.trim(); }, {"aria-label": "Object / instance / resource", placeholder: "/3303/0/5700", class: LWM2M_PATH_RE.test(a.path || "") ? "mono" : "mono invalid"})),
        h("td", {}, h("input", {type: "checkbox", id: `p-obs-${i}`, "aria-label": "Observe", style: "width:auto", checked: a.observe !== false, onchange: (e) => { if (e.target.checked) delete a.observe; else a.observe = false; }})),
        typeCell(p, i), ...scaleCells(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {device: c.points.at(-1)?.address.device || devs[0]?.[0], path: "/3303/0/5700"}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse devices"),
      h("span", {class: "muted small"}, st.mode === "edit" ? "Browse lists registered devices, their objects (OMA and IPSO names) and resource values, and devices that tried to register."
        : "Devices register with the running source: save it, then browse their objects. Common paths: /3303/0/5700 temperature, /3/0/9 battery, /4/0/2 signal strength."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "Object / instance / resource", "Observe", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [230, 120, 220, 70, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: AMQP consumer (spec 15.27)
  const AMQP_KEY_RE = /^(\*|#|[^.*#]+)(\.(\*|#|[^.*#]+))*$/;
  const amqpSourceName = (s) => s.address ?? s.queue ?? s.exchange ?? "";
  function setAmqpVersion(v) {
    const conn = st.cfg.connection;
    conn.version = v;
    conn.sources = v === "1.0" ? [{address: ""}] : [{exchange: "", binding_keys: ["#"]}];
    if (v === "1.0" && (conn.port === 5672 || !conn.port)) conn.port = conn.tls?.enabled ? 5671 : 5672;
    st.cfg.points.forEach((p) => delete p.address.source);
    render();
  }
  function amqpConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, v = conn.version || "0-9-1", auth = conn.auth || "plain", tls = Boolean(conn.tls?.enabled);
    const broker = h("fieldset", {}, h("legend", {}, "Broker (the client's AMQP server)"), h("div", {class: "form-grid"},
      field("Protocol", sel("f-amqp-ver", v, [["0-9-1", "AMQP 0-9-1 (RabbitMQ)"], ["1.0", "AMQP 1.0 (Event Hubs, Service Bus, Artemis, RabbitMQ 4)"]], setAmqpVersion)),
      field("Host", inp("f-host", conn.host, (x) => { conn.host = x.trim(); }, {placeholder: v === "1.0" ? "namespace.servicebus.windows.net" : "mq.plant.local"})),
      field("Port", optNum("f-port", conn.port, (x) => { setOpt(conn, "port", x); }, {min: 1, max: 65535, placeholder: tls ? "5671" : "5672"})),
      field("TLS", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-tls", checked: tls,
        onchange: (e) => { if (e.target.checked) { conn.tls = {enabled: true}; if (!conn.port || conn.port === 5672) conn.port = 5671; } else { delete conn.tls; if (conn.port === 5671) conn.port = 5672; } render(); }}), " amqps (required by Event Hubs and Service Bus)")),
      field("Sign-in", sel("f-amqp-auth", auth, [["plain", v === "1.0" ? "User name and password / SAS key" : "User name and password"], ["anonymous", "None (anonymous)"], ["external", "Client certificate (TLS)"]],
        (x) => { conn.auth = x; if (x !== "plain") { delete conn.username; delete conn.password_ref; } })),
      auth === "plain" ? field(v === "1.0" ? "User name (SAS key name)" : "User name", inp("f-amqp-user", conn.username, (x) => { conn.username = x; })) : null,
      auth === "plain" ? secretField(v === "1.0" ? "Password (SAS key)" : "Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration.") : null,
      field(v === "1.0" ? "Host name for Open" : "Virtual host", inp("f-vhost", conn.vhost, (x) => { setOpt(conn, "vhost", x); }, {placeholder: v === "1.0" ? "the host" : "/"}))),
      tls ? h("div", {class: "form-grid"},
        secretArea("Broker CA certificate (PEM)", "ca-cert", conn.tls, "ca_cert_ref", "Only for a private CA. Empty = the system's trusted CAs."),
        auth === "external" ? secretArea("Client certificate (PEM)", "client-cert", conn.tls, "client_cert_ref") : null,
        auth === "external" ? secretArea("Client private key (PEM)", "client-key", conn.tls, "client_key_ref") : null) : null);
    const rows = conn.sources.map((s, i) => v === "1.0" ? h("tr", {},
        h("td", {}, inp(`s-addr-${i}`, s.address, (x) => { s.address = x.trim(); }, {"aria-label": `Source ${i + 1} address`, placeholder: "meters or hub/ConsumerGroups/opcare/Partitions/0", class: "mono"})),
        h("td", {}, inp(`s-sel-${i}`, s.selector, (x) => { setOpt(s, "selector", x); }, {"aria-label": `Source ${i + 1} selector`, placeholder: "optional filter", class: "mono"})),
        h("td", {}, h("label", {class: "check"}, h("input", {type: "checkbox", id: `s-browse-${i}`, checked: Boolean(s.browse), onchange: (e) => { setOpt(s, "browse", e.target.checked || undefined); }}), " copy")),
        h("td", {}, conn.sources.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { conn.sources.splice(i, 1); render(); }}, "Remove") : null))
      : h("tr", {},
        h("td", {}, sel(`s-kind-${i}`, s.queue !== undefined ? "queue" : "exchange", [["exchange", "Exchange (own copy)"], ["queue", "Existing queue"]], (x) => {
          const name = amqpSourceName(s); for (const k of ["exchange", "queue", "binding_keys"]) delete s[k]; if (x === "queue") s.queue = name; else { s.exchange = name; s.binding_keys = ["#"]; } render(); })),
        h("td", {}, inp(`s-name-${i}`, amqpSourceName(s), (x) => { if (s.queue !== undefined) s.queue = x.trim(); else s.exchange = x.trim(); }, {"aria-label": `Source ${i + 1} name`, placeholder: s.queue !== undefined ? "queue name" : "exchange name", class: "mono"})),
        h("td", {}, s.queue !== undefined ? h("span", {class: "muted small"}, "messages are taken from the queue") :
          inp(`s-keys-${i}`, (s.binding_keys || ["#"]).join(", "), (x) => { s.binding_keys = x.split(",").map((k) => k.trim()).filter(Boolean); }, {"aria-label": `Source ${i + 1} binding keys`, placeholder: "line1.#, *.meter", class: "mono"})),
        h("td", {}, conn.sources.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { conn.sources.splice(i, 1); render(); }}, "Remove") : null)));
    const sources = h("fieldset", {}, h("legend", {}, "Sources (where messages come from)"),
      h("p", {class: "muted small"}, v === "1.0" ? "A queue, topic subscription or Event Hubs partition (one source per partition, with a consumer group of its own). Copy = read without removing, where the broker allows it."
        : "An exchange gives the connector its own temporary queue (a copy of the messages; other consumers are not affected). An existing queue is consumed: its messages are taken away from other consumers. The connector never publishes."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, (v === "1.0" ? ["Address", "Selector", "Browse", ""] : ["Kind", "Name", "Binding keys", ""]).map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-source", onclick: () => { conn.sources.push(v === "1.0" ? {address: ""} : {exchange: "", binding_keys: ["#"]}); render(); }}, "Add source"));
    const timing = h("fieldset", {}, h("legend", {}, "Connection"), h("div", {class: "form-grid"},
      field(v === "1.0" ? "Idle time-out (s)" : "Heartbeat (s)", optNum("f-heartbeat", conn.heartbeat_s ?? 30, (x) => { conn.heartbeat_s = x ?? 30; }, {min: 0, max: 3600})),
      field(v === "1.0" ? "Link credit" : "Prefetch", optNum("f-prefetch", conn.prefetch ?? 200, (x) => { conn.prefetch = x ?? 200; }, {min: 1, max: 65535})),
      field("Connect timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 10000, (x) => { acq.request_timeout_ms = x ?? 10000; }, {min: 500}))));
    return [broker, sources, timing];
  }
  const headersText = (hd) => Object.entries(hd || {}).map(([k, x]) => `${k}=${x}`).join(", ");
  function parseHeaders(text) {
    const out = {};
    for (const part of text.split(",")) { const [k, ...r] = part.split("="); if (k.trim() && r.length) out[k.trim()] = r.join("=").trim(); }
    return out;
  }
  function step3amqp() {
    const c = st.cfg, srcs = [["", "any source"], ...c.connection.sources.map(amqpSourceName).filter(Boolean).map((n) => [n, n])];
    const rows = c.points.map((p, i) => { const a = p.address, set = (k, x) => setOpt(a, k, x);
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-fmt-${i}`, a.format, [["json", "JSON field"], ["raw", "Plain value"]], (v) => { a.format = v; if (v === "raw") { delete a.value_pointer; delete a.timestamp_pointer; delete a.timestamp_format; } else a.value_pointer = a.value_pointer || "/value"; render(); })),
        h("td", {class: "where"}, h("div", {class: "inline", style: "flex-wrap:wrap;row-gap:4px"},
          h("span", {style: "width:150px;flex:none"}, sel(`p-src-${i}`, a.source || "", srcs, (v) => { set("source", v); })),
          inp(`p-key-${i}`, a.routing_key, (v) => { set("routing_key", v.trim()); }, {"aria-label": "Routing key", placeholder: "routing key, e.g. line1.*.status", style: "width:220px;flex:none", class: !a.routing_key || AMQP_KEY_RE.test(a.routing_key) ? "mono" : "mono invalid"}),
          inp(`p-hdr-${i}`, headersText(a.headers), (v) => { const hd = parseHeaders(v); if (Object.keys(hd).length) a.headers = hd; else delete a.headers; }, {"aria-label": "Headers", placeholder: "header=value (opt.)", style: "width:150px;flex:none"}),
          a.format === "json" ? inp(`p-ptr-${i}`, a.value_pointer, (v) => { a.value_pointer = v; }, {"aria-label": "JSON pointer", placeholder: "/value", style: "width:110px;flex:none"}) : null,
          a.format === "json" ? inp(`p-tsp-${i}`, a.timestamp_pointer, (v) => { set("timestamp_pointer", v); if (v && !a.timestamp_format) a.timestamp_format = "rfc3339"; if (!v) delete a.timestamp_format; },
            {"aria-label": "Timestamp pointer", placeholder: "time /ts (opt.)", style: "width:110px;flex:none"}) : null,
          a.timestamp_pointer ? h("span", {style: "width:110px;flex:none"}, sel(`p-tsf-${i}`, a.timestamp_format || "rfc3339", [["rfc3339", "ISO text"], ["epoch_ms", "ms"], ["epoch_s", "s"]], (v) => { a.timestamp_format = v; })) : null)),
        typeCell(p, i), ...scaleCells(p, i), removeCell(c, p, i)); });
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {format: "json", value_pointer: "/value"}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => discover({listen_s: 8})}, st.browse?.busy ? "Listening…" : "Listen & pick values"),
      h("span", {class: "muted small"}, "Listen reads the exchanges (through a temporary queue) for 8 s and lists routing keys and JSON fields; queues are not consumed for this. A tag takes the messages that match all its selectors."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Format", "Source / routing key / headers / fields", "Type", "Unit", "Scale ×", "Offset +", "Deadband", ""], rows, [200, 120, 540, 110, 64, 64, 64, 64, 44]));
  }

  // ---------------- step 2 and 3: utility metering — DLMS/COSEM, IEC 62056-21, wired and wireless M-Bus (spec 15.28–15.31)
  const METER_TYPES = new Set(["dlms", "iec62056", "mbus", "wmbus"]);
  const METER_LABEL = {dlms: "DLMS/COSEM", iec62056: "IEC 62056-21", mbus: "M-Bus", wmbus: "Wireless M-Bus"};
  const OBIS_RE = /^\s*\d{1,3}[-.]\d{1,3}[:.]\d{1,3}\.\d{1,3}\.\d{1,3}([.*]\d{1,3})?\s*$/;
  const IEC_CODE_RE = /^[0-9A-Za-z.:*&\-]{1,32}$/;
  const HEX32_RE = /^[0-9a-fA-F]{32}$/;
  const DLMS_CLASSES = [[3, "3 Register"], [4, "4 Extended register"], [5, "5 Demand register"], [1, "1 Data"], [8, "8 Clock"], [7, "7 Profile (load profile)"]];
  const DLMS_CLIENTS = [[16, "16 · public client"], [32, "32 · meter reader"], [1, "1 · management"], [48, "48 · other"]];
  const DLMS_AUTH = [["none", "None (public)"], ["low", "Low (password)"], ["high_gmac", "High (HLS-GMAC, AES-128)"]];
  const MBUS_QUANTITIES = ["energy", "volume", "power", "volume_flow", "flow_temperature", "return_temperature", "temperature_difference", "external_temperature",
    "mass", "mass_flow", "pressure", "voltage", "current", "hca_units", "on_time", "operating_time", "remaining_battery_days", "error_flags", "fabrication_no", "date", "datetime"];
  const MBUS_UNITS = {energy: "kWh", volume: "m³", power: "kW", volume_flow: "m³/h", flow_temperature: "°C", return_temperature: "°C", external_temperature: "°C",
    temperature_difference: "K", mass: "kg", mass_flow: "kg/h", pressure: "bar", voltage: "V", current: "A", on_time: "s", operating_time: "s", remaining_battery_days: "d"};
  const mbusDataType = (q) => ["fabrication_no", "date", "datetime"].includes(q) ? "string" : ["error_flags", "remaining_battery_days", "hca_units"].includes(q) ? "int" : "float";
  const BAUDS = [300, 600, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200];
  // one line: a TCP gateway (host, port) or a serial port on the edge node (device, baud, framing)
  function lineFields(o, id, defaults) {
    const serial = o.transport === "serial", s = o.serial || {};
    const setTransport = (v) => {
      if (v === "serial") { o.transport = "serial"; delete o.host; delete o.port; o.serial = {device: "", baud: defaults.baud, ...(defaults.data_bits ? {data_bits: defaults.data_bits} : {}), ...(defaults.parity ? {parity: defaults.parity} : {})}; }
      else { delete o.transport; delete o.serial; o.host = ""; if (defaults.port) o.port = defaults.port; }
      render(); };
    return [
      field("Line", sel(`${id}-tr`, serial ? "serial" : "tcp", [["tcp", defaults.tcpLabel || "TCP (Ethernet or serial-to-Ethernet gateway)"], ["serial", defaults.serialLabel || "Serial port on the edge node"]], setTransport)),
      ...(serial ? [
        field("Serial port", inp(`${id}-dev`, s.device, (v) => { s.device = v.trim(); }, {placeholder: "/dev/ttyUSB0 or COM3", class: "mono"}), "The port must be mapped into the connector's container."),
        field("Baud rate", sel(`${id}-baud`, s.baud ?? defaults.baud, BAUDS.map((b) => [b, String(b)]), (v) => { s.baud = Number(v); })),
        field("Framing", sel(`${id}-frame`, `${s.data_bits ?? 8}${s.parity ?? "N"}${s.stop_bits ?? 1}`, [["8N1", "8N1"], ["8E1", "8E1"], ["7E1", "7E1"], ["8O1", "8O1"], ["8N2", "8N2"]],
          (v) => { s.data_bits = Number(v[0]); s.parity = v[1]; s.stop_bits = Number(v[2]); if (s.stop_bits === 1) delete s.stop_bits; if (s.data_bits === 8) delete s.data_bits; }))]
      : [field("Host / IP address", inp(`${id}-host`, o.host, (v) => { o.host = v.trim(); }, {placeholder: defaults.hostHint || "10.20.4.31"})),
        field("Port", optNum(`${id}-port`, o.port, (v) => { setOpt(o, "port", v); }, {min: 1, max: 65535, placeholder: defaults.port ? String(defaults.port) : "required"}))])];
  }
  const lineText = (o, dflt) => o.transport === "serial" ? `${o.serial?.device || "?"} ${o.serial?.baud || dflt} baud` : `${o.host || "?"}:${o.port || "?"}`;
  const lineOk = (o) => o.transport === "serial" ? Boolean(o.serial?.device) : Boolean(o.host) && Number(o.port) >= 1;

  function meterConnection() {
    const t = st.cfg.type;
    if (t === "dlms") return dlmsConnection();
    if (t === "iec62056") return iec62056Connection();
    if (t === "mbus") return mbusConnection();
    return wmbusConnection();
  }
  function removeDeviceButton(ds, i) {
    return ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove meter") : null;
  }
  function dlmsConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "meter-1", host: "", port: 4059, name: ""}]);
    const cards = ds.map((d, i) => {
      const hdlc = (d.framing || (d.transport === "serial" ? "hdlc" : "wrapper")) === "hdlc", auth = d.auth || "none";
      return h("fieldset", {class: "meter-card"}, h("legend", {}, `Meter ${i + 1}${d.name ? ` · ${d.name}` : ""}`), h("div", {class: "form-grid"},
        field("Meter ID", inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; })),
        field("Name", inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {placeholder: "e.g. Feeder 3 meter"})),
        ...lineFields(d, `d-${i}`, {port: 4059, baud: 9600, tcpLabel: "TCP (meter modem, Ethernet or gateway)", serialLabel: "Serial port (RS-485 or optical probe)"}),
        field("Framing", sel(`d-frame-${i}`, hdlc ? "hdlc" : "wrapper", [["wrapper", "TCP wrapper (IEC 62056-47)"], ["hdlc", "HDLC (IEC 62056-46)"]], (v) => {
          if (v === (d.transport === "serial" ? "hdlc" : "wrapper")) delete d.framing; else d.framing = v; render(); }), d.transport === "serial" ? "Serial lines always use HDLC." : "HDLC over TCP is for meters behind a transparent gateway."),
        hdlc ? field("HDLC server address", h("span", {class: "inline"},
          optNum(`d-slog-${i}`, d.server_logical, (v) => { setOpt(d, "server_logical", v); }, {min: 0, max: 16383, placeholder: "logical 1", "aria-label": "Logical address", style: "width:110px"}),
          optNum(`d-sphy-${i}`, d.server_physical, (v) => { setOpt(d, "server_physical", v); }, {min: 0, max: 16383, placeholder: "physical (bus)", "aria-label": "Physical address", style: "width:130px"})),
          "Physical address: the meter's address on an RS-485 bus (often from its serial number).") : null,
        field("Client (association)", sel(`d-sap-${i}`, d.client_sap ?? 16, DLMS_CLIENTS.concat(DLMS_CLIENTS.some(([k]) => k === (d.client_sap ?? 16)) ? [] : [[d.client_sap, String(d.client_sap)]]), (v) => {
          const n = Number(v); if (n === 16) delete d.client_sap; else d.client_sap = n; if (n === 16 && !d.auth) d.auth = "none"; render(); }), "The meter's security setup decides which client may read what."),
        field("Security", sel(`d-auth-${i}`, auth, DLMS_AUTH, (v) => {
          for (const k of ["password_ref", "system_title", "encryption_key_ref", "authentication_key_ref", "invocation_counter_obis"]) delete d[k];
          if (v === "none") delete d.auth; else d.auth = v;
          if (v === "high_gmac") { d.system_title = "4F50434152450001"; d.invocation_counter_obis = "0.0.43.1.1.255"; if ((d.client_sap ?? 16) === 16) d.client_sap = 1; }
          if (v === "low" && (d.client_sap ?? 16) === 16) d.client_sap = 32;
          render(); })),
        auth === "low" ? secretField("Password (LLS)", `pw-${d.id}`, d, "password_ref", "Stored on the edge node, never in the configuration.") : null,
        auth === "high_gmac" ? field("Client system title (16 hex)", inp(`d-st-${i}`, d.system_title, (v) => { d.system_title = v.trim().toUpperCase(); }, {class: /^[0-9A-Fa-f]{16}$/.test(d.system_title || "") ? "mono" : "mono invalid", placeholder: "4F50434152450001"}),
          "Ours: 3 letters of the manufacturer code and 5 bytes. The meter's own system title is learnt during the association.") : null,
        auth === "high_gmac" ? secretField("Encryption key (EK, 32 hex)", `ek-${d.id}`, d, "encryption_key_ref", "The global unicast encryption key of this client.") : null,
        auth === "high_gmac" ? secretField("Authentication key (AK, 32 hex)", `ak-${d.id}`, d, "authentication_key_ref") : null,
        auth === "high_gmac" ? field("Invocation counter object", inp(`d-ic-${i}`, d.invocation_counter_obis, (v) => { setOpt(d, "invocation_counter_obis", v.trim()); }, {class: "mono", placeholder: "0.0.43.1.1.255"}),
          "Read with the public client before each association. Empty: continue from the edge node's own counter.") : null,
        field("Meter time zone", inp(`d-tz-${i}`, d.time_zone, (v) => { setOpt(d, "time_zone", v.trim()); }, {placeholder: "e.g. Africa/Cairo"}), "For meter times sent without a deviation."),
        field("Load profile back-fill (h)", optNum(`d-bf-${i}`, d.profile_backfill_h, (v) => { setOpt(d, "profile_backfill_h", v); }, {min: 1, max: 2160, placeholder: "48"}),
          "How far back the first profile read goes, and the longest outage it fills.")),
        removeDeviceButton(ds, i));
    });
    const add = h("button", {type: "button", class: "btn", id: "add-device", style: "margin-bottom:16px", onclick: () => { ds.push({id: `meter-${ds.length + 1}`, host: "", port: 4059, name: ""}); render(); }}, "Add meter");
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 60000, (v) => { acq.default_scan_ms = v ?? 60000; }, {min: 1000}), "Registers and the clock; profiles are read from where the last read stopped."),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 5000, (v) => { acq.request_timeout_ms = v ?? 5000; }, {min: 500, max: 120000}))),
      h("p", {class: "muted small"}, "Read-only: the connector only associates, reads (GET) and releases. With HLS-GMAC it answers the meter's challenge once per association; it never sets values, runs methods, changes the clock or the disconnector."));
    return [...cards, add, timing];
  }
  function iec62056Connection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "meter-1", transport: "serial", serial: {device: "", baud: 300, data_bits: 7, parity: "E"}, name: ""}]);
    const cards = ds.map((d, i) => h("fieldset", {class: "meter-card"}, h("legend", {}, `Meter ${i + 1}${d.name ? ` · ${d.name}` : ""}`), h("div", {class: "form-grid"},
      field("Meter ID", inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; })),
      field("Name", inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {placeholder: "e.g. Incomer"})),
      ...lineFields(d, `d-${i}`, {baud: 300, data_bits: 7, parity: "E", serialLabel: "Optical probe or serial port", tcpLabel: "TCP (transparent serial gateway)"}),
      field("Device address", inp(`d-addr-${i}`, d.address, (v) => { setOpt(d, "address", v.trim()); }, {class: "mono", placeholder: ds.length > 1 ? "required on a shared line" : "empty = any meter"}),
        "Sent in the sign-on /?address! — usually the meter's serial number."),
      field("Mode", sel(`d-mode-${i}`, d.mode || "C", [["C", "C (switch to a faster speed)"], ["A", "A (stay at 300 baud)"]], (v) => { if (v === "C") delete d.mode; else d.mode = v; })),
      field("Fastest speed", sel(`d-max-${i}`, d.max_baud ?? 19200, [300, 600, 1200, 2400, 4800, 9600, 19200].map((b) => [b, `${b} baud`]), (v) => { if (Number(v) === 19200) delete d.max_baud; else d.max_baud = Number(v); }))),
      removeDeviceButton(ds, i)));
    const add = h("button", {type: "button", class: "btn", id: "add-device", style: "margin-bottom:16px", onclick: () => { const last = ds.at(-1) || {};
      ds.push({id: `meter-${ds.length + 1}`, ...(last.transport === "serial" ? {transport: "serial", serial: {...last.serial}} : {host: last.host || "", port: last.port}), address: "", name: ""}); render(); }}, "Add meter on the same line");
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 300000, (v) => { acq.default_scan_ms = v ?? 300000; }, {min: 1000}), "A full readout takes several seconds to minutes at low speed."),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 5000, (v) => { acq.request_timeout_ms = v ?? 5000; }, {min: 500, max: 120000}))),
      h("p", {class: "muted small"}, "Read-only: the connector signs on and asks for the data readout (option 0). It never enters programming mode, sends passwords or writes."));
    return [...cards, add, timing];
  }
  function mbusConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "meter-1", primary_address: 1, name: ""}]);
    const line = h("fieldset", {}, h("legend", {}, "M-Bus line (level converter or gateway)"), h("div", {class: "form-grid"},
      ...lineFields(conn, "f-line", {baud: 2400, parity: "E", tcpLabel: "TCP (M-Bus-to-Ethernet gateway)", serialLabel: "Serial port (level converter)"}),
      field("Answer timeout (ms)", optNum("f-answer", conn.answer_timeout_ms, (v) => { setOpt(conn, "answer_timeout_ms", v); }, {min: 100, max: 10000, placeholder: "1000"})),
      field("Retries", optNum("f-retries", conn.retries, (v) => { setOpt(conn, "retries", v); }, {min: 0, max: 5, placeholder: "2"}))));
    const rows = ds.map((d, i) => { const sec = d.secondary_address !== undefined;
      return h("tr", {},
        h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Meter ${i + 1} ID`})),
        h("td", {}, sel(`d-how-${i}`, sec ? "secondary" : "primary", [["primary", "Primary (1–250)"], ["secondary", "Secondary (meter number)"]], (v) => {
          if (v === "secondary") { delete d.primary_address; d.secondary_address = ""; } else { delete d.secondary_address; d.primary_address = 1; } render(); })),
        h("td", {}, sec ? inp(`d-sec-${i}`, d.secondary_address, (v) => { d.secondary_address = v.trim(); }, {"aria-label": `Meter ${i + 1} number`, placeholder: "8 digits", class: /^\d{8}$/.test(d.secondary_address || "") ? "mono" : "mono invalid"})
          : optNum(`d-pri-${i}`, d.primary_address, (v) => { d.primary_address = v; }, {min: 0, max: 250, "aria-label": `Meter ${i + 1} primary address`})),
        h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Meter ${i + 1} name`, placeholder: "optional"})),
        h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)); });
    const meters = h("fieldset", {}, h("legend", {}, "Meters on this line"),
      h("p", {class: "muted small"}, "Address meters by primary address, or by their 8-digit number (secondary addressing) when several share an address. In step 3 Browse can search the bus for meters."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Meter ID", "Addressing", "Address / number", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `meter-${ds.length + 1}`, primary_address: Math.min(250, Math.max(0, ...ds.map((x) => x.primary_address || 0)) + 1), name: ""}); render(); }}, "Add meter"));
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 300000, (v) => { acq.default_scan_ms = v ?? 300000; }, {min: 1000}), "Battery-powered meters limit how often they may be read; 15 minutes is common.")),
      h("p", {class: "muted small"}, "Read-only: the connector resets the link, selects meters and asks for their data (REQ_UD2). It never sends application resets, data writes or address and speed changes."));
    return [line, meters, timing];
  }
  function wmbusConnection() {
    const conn = st.cfg.connection, ds = conn.devices || (conn.devices = [{id: "meter-1", meter_id: "", name: ""}]);
    const recv = conn.receiver || "imst";
    const receiver = h("fieldset", {}, h("legend", {}, "Radio receiver"), h("div", {class: "form-grid"},
      field("Receiver", sel("f-receiver", recv, [["imst", "IMST iM871A / iU891A stick"], ["amber", "Amber AMB8465 / Metering stick"], ["raw", "Gateway sending hex telegrams (one per line)"]], (v) => {
        conn.receiver = v; if (conn.serial) conn.serial.baud = v === "imst" ? 57600 : 9600; if (v === "raw") delete conn.configure_receiver; render(); })),
      ...lineFields(conn, "f-line", {baud: recv === "imst" ? 57600 : 9600, tcpLabel: "TCP (stick shared over the network, or the gateway)", serialLabel: "USB stick on the edge node"}),
      recv !== "raw" ? field("Link mode", sel("f-mode", conn.link_mode || "T1", [["T1", "T1 (most water and heat meters)"], ["C1", "C1"], ["C1+T1", "C1 and T1"], ["S1", "S1 (stationary)"]], (v) => { conn.link_mode = v; })) : null,
      recv !== "raw" ? field("Set the link mode", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-configure", checked: conn.configure_receiver !== false,
        onchange: (e) => { if (e.target.checked) delete conn.configure_receiver; else conn.configure_receiver = false; }}), " Configure the stick when the connector starts")) : null));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Meter ${i + 1} ID`})),
      h("td", {}, inp(`d-mid-${i}`, d.meter_id, (v) => { d.meter_id = v.trim(); }, {"aria-label": `Meter ${i + 1} number`, placeholder: "8 digits", class: /^\d{8}$/.test(d.meter_id || "") ? "mono" : "mono invalid"})),
      h("td", {}, d.key_ref !== undefined || st.secrets[`key-${d.id}`] !== undefined ? secretField("", `key-${d.id}`, d, "key_ref", null, true)
        : h("button", {type: "button", class: "btn ghost", onclick: () => { st.secrets[`key-${d.id}`] = ""; render(); }}, "Add key")),
      h("td", {}, optNum(`d-sil-${i}`, d.silence_s, (v) => { setOpt(d, "silence_s", v); }, {min: 30, max: 604800, placeholder: "900", "aria-label": `Meter ${i + 1} silence`})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Meter ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const meters = h("fieldset", {}, h("legend", {}, "Meters"),
      h("p", {class: "muted small"}, "The meter number is printed on the meter (8 digits). Encrypted meters need their AES-128 key (32 hex digits) from the meter supplier's key file. Meters heard but not listed here are shown in step 3 and are never stored."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Meter ID", "Meter number", "AES key", "Silent after (s)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `meter-${ds.length + 1}`, meter_id: "", name: ""}); render(); }}, "Add meter"),
      h("p", {class: "muted small"}, "Receive only: the connector sets its own stick's link mode and never transmits to meters."));
    return [receiver, meters];
  }
  function meterComplete(c) {
    const conn = c.connection, ds = conn.devices || [];
    if (!ds.length || !ds.every((d) => d.id)) return false;
    if (c.type === "dlms") return ds.every((d) => lineOk({...d, port: d.port ?? 4059}) && ((d.auth || "none") !== "low" || hasSecret(d.password_ref, `pw-${d.id}`))
      && ((d.auth || "none") !== "high_gmac" || (/^[0-9A-Fa-f]{16}$/.test(d.system_title || "") && hasSecret(d.encryption_key_ref, `ek-${d.id}`) && hasSecret(d.authentication_key_ref, `ak-${d.id}`))));
    if (c.type === "iec62056") return ds.every((d) => lineOk(d)) && (ds.length === 1 || ds.every((d) => d.address));
    if (c.type === "mbus") return lineOk(conn) && ds.every((d) => d.secondary_address !== undefined ? /^\d{8}$/.test(d.secondary_address) : Number.isInteger(Number(d.primary_address)));
    return lineOk(conn) && ds.every((d) => /^\d{8}$/.test(d.meter_id || "") && (!st.secrets[`key-${d.id}`] || HEX32_RE.test(st.secrets[`key-${d.id}`])));
  }
  function meterSummary(c) {
    const conn = c.connection, a = c.acquisition;
    if (c.type === "dlms") return `DLMS/COSEM · ${[...new Set((conn.devices || []).map((d) => `${d.transport === "serial" ? "HDLC serial" : (d.framing || "wrapper") === "hdlc" ? "HDLC over TCP" : "TCP wrapper"}`))].join(", ")} · read every ${a.default_scan_ms / 1000} s, load profiles back-filled · GET only`;
    if (c.type === "iec62056") return `IEC 62056-21 readout · ${[...new Set((conn.devices || []).map((d) => lineText(d, 300)))].join(", ")} · every ${a.default_scan_ms / 1000} s · readout only (option 0)`;
    if (c.type === "mbus") return `M-Bus · ${lineText(conn, 2400)} · read every ${a.default_scan_ms / 1000} s · REQ_UD2 only`;
    return `Wireless M-Bus · ${({imst: "IMST", amber: "Amber", raw: "gateway"})[conn.receiver || "imst"]} receiver ${lineText(conn, 57600)}${conn.receiver === "raw" ? "" : ` · mode ${conn.link_mode || "T1"}`} · receive only`;
  }
  function meterDevicesSummary(c) {
    const ds = c.connection.devices || [];
    if (c.type === "dlms") return ds.map((d) => `${d.id} (${lineText({...d, port: d.port ?? 4059}, 9600)}, client ${d.client_sap ?? 16}, ${({none: "no security", low: "password", high_gmac: "HLS-GMAC"})[d.auth || "none"]})`).join(", ");
    if (c.type === "iec62056") return ds.map((d) => `${d.id}${d.address ? ` (address ${d.address})` : ""}`).join(", ");
    if (c.type === "mbus") return ds.map((d) => `${d.id} (${d.secondary_address !== undefined ? `number ${d.secondary_address}` : `address ${d.primary_address}`})`).join(", ");
    return ds.map((d) => `${d.id} (${d.meter_id}${d.key_ref ? ", encrypted" : ""})`).join(", ");
  }
  function meterOkText(d) {
    const i = d.info || {}, t = st.cfg.type;
    if (t === "dlms") return `Associated · ${d.latency_ms} ms · ${i.security}${i.serial_number ? ` · meter ${i.serial_number}` : ""}${i.logical_device_name ? ` · ${i.logical_device_name}` : ""}`
      + `${i.objects !== undefined ? ` · ${i.objects} object(s)` : ""}${i.clock_offset_s !== undefined ? ` · clock ${i.clock_offset_s >= 0 ? "+" : ""}${i.clock_offset_s} s` : ""} · PDU ${i.max_pdu}`;
    if (t === "iec62056") return `Read out · ${(d.latency_ms / 1000).toFixed(1)} s · ${i.manufacturer || ""} ${i.identification || ""}${i.meter_number ? ` · meter ${i.meter_number}` : ""} · ${i.lines} line(s) · up to ${i.max_baud} baud`;
    if (t === "mbus") return `Answered · ${d.latency_ms} ms · ${i.manufacturer} ${i.medium} meter ${i.meter_id} · ${i.records} record(s) in ${i.telegrams} telegram(s)`;
    return `Heard · ${i.manufacturer} ${i.medium} · ${i.security_mode ? `decrypted (mode ${i.security_mode})` : "not encrypted"} · ${i.records} record(s)${i.rssi_dbm !== undefined && i.rssi_dbm !== null ? ` · ${i.rssi_dbm} dBm` : ""} · ${i.heard_meters} meter(s) heard in all`;
  }
  function meterSecretTargets(conn, out) {
    for (const d of conn.devices || []) {
      if (st.cfg.type === "dlms" && d.auth === "low") out.push([`pw-${d.id}`, d, "password_ref"]);
      if (st.cfg.type === "dlms" && d.auth === "high_gmac") out.push([`ek-${d.id}`, d, "encryption_key_ref"], [`ak-${d.id}`, d, "authentication_key_ref"]);
      if (st.cfg.type === "wmbus") out.push([`key-${d.id}`, d, "key_ref"]);
    }
    return out;
  }
  function meterUseDemo(d) {
    const c = st.cfg, conn = c.connection;
    for (const k of Object.keys(conn)) delete conn[k];
    Object.assign(conn, JSON.parse(JSON.stringify(d.connection)));
    Object.assign(st.secrets, d.secrets || {});
    if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {device: conn.devices[0].id, ...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
  }
  const meterDemoWhere = (d) => `${d.description}`;
  function meterWhereCell(p, i, devs) {
    const a = p.address, t = st.cfg.type;
    const dev = sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; });
    if (t === "dlms") {
      const cls = a.class_id ?? 3;
      return [h("td", {}, dev),
        h("td", {}, inp(`p-obis-${i}`, a.obis, (v) => { a.obis = v.trim(); }, {"aria-label": "OBIS code", placeholder: "1.0.1.8.0.255", class: OBIS_RE.test(a.obis || "") ? "mono" : "mono invalid"})),
        h("td", {}, sel(`p-cls-${i}`, cls, DLMS_CLASSES, (v) => { const n = Number(v); if (n === 3) delete a.class_id; else a.class_id = n;
          if (n !== 7) { delete a.column; delete a.column_attribute; } else a.column = a.column || "1.0.1.8.0.255";
          if (n === 8) p.data_type = "string"; render(); })),
        h("td", {}, cls === 7 ? inp(`p-col-${i}`, a.column, (v) => { a.column = v.trim(); }, {"aria-label": "Profile column", placeholder: "column OBIS", class: OBIS_RE.test(a.column || "") ? "mono" : "mono invalid"})
          : optNum(`p-attr-${i}`, a.attribute, (v) => { setOpt(a, "attribute", v === 2 ? undefined : v); }, {min: 1, max: 127, placeholder: "2 (value)", "aria-label": "Attribute"}))];
    }
    if (t === "iec62056") return [h("td", {}, dev),
      h("td", {}, inp(`p-code-${i}`, a.code, (v) => { a.code = v.trim(); }, {"aria-label": "Code", placeholder: "1.8.0", class: IEC_CODE_RE.test(a.code || "") ? "mono" : "mono invalid"})),
      h("td", {}, optNum(`p-vi-${i}`, a.value_index, (v) => { setOpt(a, "value_index", v || undefined); }, {min: 0, max: 15, placeholder: "0", "aria-label": "Value index"}))];
    const byRecord = a.record !== undefined;
    return [h("td", {}, dev),
      h("td", {class: "where"}, h("div", {class: "inline"},
        sel(`p-q-${i}`, byRecord ? "#" : a.quantity, [...MBUS_QUANTITIES.concat(MBUS_QUANTITIES.includes(a.quantity) || byRecord || !a.quantity ? [] : [a.quantity]).map((q) => [q, q.replace(/_/g, " ")]), ["#", "record by position"]], (v) => {
          for (const k of ["quantity", "record", "storage", "tariff", "subunit", "function"]) delete a[k];
          if (v === "#") a.record = 0; else { a.quantity = v; p.data_type = mbusDataType(v); if (MBUS_UNITS[v]) p.unit = MBUS_UNITS[v]; else delete p.unit; } render(); }),
        byRecord ? optNum(`p-rec-${i}`, a.record, (v) => { a.record = v ?? 0; }, {min: 0, max: 255, "aria-label": "Record position", style: "width:70px"}) : null)),
      h("td", {class: "where"}, byRecord ? h("span", {class: "muted"}, "—") : h("div", {class: "inline"},
        optNum(`p-sto-${i}`, a.storage, (v) => { setOpt(a, "storage", v || undefined); }, {min: 0, max: 1023, placeholder: "storage 0", "aria-label": "Storage", style: "width:84px;flex:none"}),
        optNum(`p-tar-${i}`, a.tariff, (v) => { setOpt(a, "tariff", v || undefined); }, {min: 0, max: 63, placeholder: "tariff 0", "aria-label": "Tariff", style: "width:76px;flex:none"}),
        h("span", {style: "width:96px;flex:none"}, sel(`p-fn-${i}`, a.function || "instantaneous", [["instantaneous", "value"], ["maximum", "max"], ["minimum", "min"], ["error", "error"]], (v) => { setOpt(a, "function", v === "instantaneous" ? undefined : v); }))))];
  }
  function step3meter() {
    const c = st.cfg, t = c.type, devs = (c.connection.devices || []).map((d) => [d.id, d.name ? `${d.id} · ${d.name}` : d.id]);
    const canRead = st.mode === "edit" && st.sourceRunning && t !== "wmbus";
    const head = t === "dlms" ? ["Meter", "OBIS code", "Class", "Attribute / column"] : t === "iec62056" ? ["Meter", "Code", "Value #"] : ["Meter", "Quantity", "Storage · tariff · function"];
    const widths = t === "dlms" ? [120, 160, 170, 150] : t === "iec62056" ? [140, 160, 80] : [130, 210, 290];
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...meterWhereCell(p, i, devs), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const blank = () => t === "dlms" ? {obis: "1.0.1.8.0.255"} : t === "iec62056" ? {code: "1.8.0"} : {quantity: "energy"};
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const a = {device: c.points.at(-1)?.address.device || devs[0]?.[0], ...blank()};
        const p = {tag_id: uniqueTag(`value-${c.points.length + 1}`), address: a, data_type: "float"}; if (a.quantity) p.unit = "kWh"; c.points.push(p); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover(t === "wmbus" ? {listen_s: 10} : {}); }},
        st.browse?.busy ? (t === "wmbus" ? "Listening…" : "Reading…") : t === "wmbus" ? "Listen for meters" : "Browse meters"),
      h("span", {class: "muted small"}, t === "dlms" ? "Browse reads a meter's object list with OBIS names and sample values; open a load profile (class 7) to pick its columns. Common codes: 1.0.1.8.0.255 energy import, 1.0.32.7.0.255 voltage L1, 1.0.99.1.0.255 load profile."
        : t === "iec62056" ? "Browse makes one readout and lists every code with its value and unit. Common codes: 1.8.0 energy import, 1.6.0 maximum demand (value # 1 = its time), C.1.0 meter number."
        : t === "mbus" ? "Browse reads each meter's records by meaning (quantity, storage = historic value, tariff), and can search the bus for meters to add."
        : "Listen hears the meters around the receiver for 10 s: configured meters show their records, others can be added."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", ...head, "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [220, ...widths, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addMeterFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const what = t === "dlms" ? (a.column || a.obis) : t === "iec62056" ? `${a.code}${a.value_index ? "-" + a.value_index : ""}` : item.name;
    p.tag_id = uniqueTag(`${a.device}-${String(what).replace(/[.:*/ ]+/g, "-")}`);
    p.data_type = item.data_type || "float";
    if (item.info?.unit && numeric(p)) p.unit = item.info.unit;
  }
  const meterDeviceKey = (d) => st.cfg.type === "wmbus" ? d.meter_id : d.secondary_address !== undefined ? `s${d.secondary_address}` : `p${d.primary_address}`;

  function addPlcDeviceFromBrowse(item, p) {
    const conn = st.cfg.connection, ds = conn.devices || (conn.devices = []), e = item.device_entry;
    const same = (d) => MF_TYPES.has(st.cfg.type) ? mfDeviceKey(d) === mfDeviceKey(e) : IT_TYPES.has(st.cfg.type) ? itDeviceKey(d) === itDeviceKey(e) : EN_TYPES.has(st.cfg.type) ? enDeviceKey(d) === enDeviceKey(e) : VM_TYPES.has(st.cfg.type) ? vmDeviceKey(d) === vmDeviceKey(e) : OG_TYPES.has(st.cfg.type) ? ogDeviceKey(d) === ogDeviceKey(e) : METER_TYPES.has(st.cfg.type) ? meterDeviceKey(d) === meterDeviceKey(e) : st.cfg.type === "enip" ? d.host === e.host : st.cfg.type === "lwm2m" ? d.endpoint === e.endpoint : d.name_of_station === e.name_of_station;
    let d = ds.find(same);
    if (!d) {
      const blankOnly = ds.length === 1 && (MF_TYPES.has(st.cfg.type) ? !st.cfg.points.length && !ds[0].iodd_ref && !st.secrets["iodd-0"] && ds[0].id === "sensor-1" : IT_TYPES.has(st.cfg.type) ? !st.cfg.points.length && !ds[0].host : EN_TYPES.has(st.cfg.type) ? !st.cfg.points.length && st.cfg.type === "ocpp" && !ds[0].charge_point_id : VM_TYPES.has(st.cfg.type) ? !st.cfg.points.length && (st.cfg.type === "ais" ? !ds[0].mmsi && ds[0].kind !== "receiver" : st.cfg.type === "teltonika" ? !ds[0].imei : false) : OG_TYPES.has(st.cfg.type) ? !st.cfg.points.length && !(ds[0].host || ds[0].uid_log || ds[0].uri || ds[0].unique_id || ds[0].serial?.device) : METER_TYPES.has(st.cfg.type) ? st.cfg.type === "wmbus" ? !ds[0].meter_id : !st.cfg.points.length && ds[0].id === "meter-1" : !(ds[0].host || ds[0].name_of_station));
      d = {...e, id: ds.some((x) => x.id === e.id) && !blankOnly ? recordId(e.id, ds) : e.id};
      if (blankOnly) { renameDevice(ds[0].id, d.id); ds.splice(0, 1, d); } else ds.push(d);
    }
    if (p) p.address.device = d.id;
    return d;
  }

  // ---------------- step 2 and 3: oil & gas / process — HART, WITS0, WITSML, ETP 1.2, OPC Classic (spec 15.32–15.36)
  const OG_TYPES = new Set(["hart", "wits0", "witsml", "etp", "opcda"]);
  const OG_LABEL = {hart: "HART", wits0: "WITS0", witsml: "WITSML", etp: "ETP 1.2", opcda: "OPC Classic"};
  const HART_VARS = [["pv", "PV (primary variable)"], ["sv", "SV (secondary)"], ["tv", "TV (tertiary)"], ["qv", "QV (quaternary)"], ["loop_current", "Loop current (mA)"],
    ["percent_range", "Percent of range"], ["device_variable", "Device variable (code)"], ["device_status", "Field device status"]];
  const HEX10_RE = /^[0-9A-Fa-f]{10}$/, WITS_RE = /^[0-9]{4}$/, EDGE_RE = /^[a-z0-9][a-z0-9-]{0,62}$/;
  const PROGID_RE = /^[A-Za-z][A-Za-z0-9_.\-]{0,127}$/;
  const WITS_NAMES = {"0108": ["Bit depth", "m"], "0110": ["Hole depth", "m"], "0112": ["Block position", "m"], "0113": ["Rate of penetration", "m/h"], "0114": ["Hookload", "kN"],
    "0116": ["Weight on bit", "kN"], "0118": ["Rotary torque", "kN.m"], "0120": ["Rotary speed", "rpm"], "0121": ["Standpipe pressure", "kPa"], "0123": ["Pump 1 strokes", "spm"],
    "0124": ["Pump 2 strokes", "spm"], "0126": ["Total pit volume", "m³"], "0130": ["Flow out", "%"], "0140": ["Total gas", "%"]};
  const hartKind = (d) => d.via ? "sub" : d.transport === "serial" ? "serial" : "hartip";
  function ogConnection() {
    const t = st.cfg.type;
    if (t === "hart") return hartConnection();
    if (t === "wits0") return witsConnection();
    if (t === "witsml") return witsmlConnection();
    if (t === "etp") return etpConnection();
    return opcdaConnection();
  }
  function hartConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "device-1", host: "", name: ""}]);
    const gateways = ds.filter((d) => hartKind(d) === "hartip" && d.id).map((d) => [d.id, d.name ? `${d.id} · ${d.name}` : d.id]);
    const cards = ds.map((d, i) => {
      const kind = hartKind(d);
      const setKind = (v) => {
        for (const k of ["transport", "host", "port", "protocol", "serial", "polling_address", "rts_control", "via", "unique_id", "card", "channel"]) delete d[k];
        if (v === "hartip") d.host = "";
        if (v === "serial") { d.transport = "serial"; d.serial = {device: "", baud: 1200, parity: "O"}; d.polling_address = 0; }
        if (v === "sub") { d.via = gateways.find(([g]) => g !== d.id)?.[0] || ""; d.unique_id = ""; }
        render(); };
      return h("fieldset", {class: "meter-card"}, h("legend", {}, `Instrument ${i + 1}${d.name ? ` · ${d.name}` : ""}`), h("div", {class: "form-grid"},
        field("Device ID", inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; })),
        field("Name", inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {placeholder: "e.g. PT-101 wellhead pressure"})),
        field("Reached by", sel(`d-kind-${i}`, kind, [["hartip", "HART-IP (Ethernet instrument, gateway or multiplexer)"], ["sub", "Behind a gateway / multiplexer"], ["serial", "HART modem on a serial port (FSK)"]], setKind)),
        ...(kind === "hartip" ? [
          field("Host / IP address", inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {placeholder: "10.40.2.21"})),
          field("Port", optNum(`d-port-${i}`, d.port, (v) => { setOpt(d, "port", v); }, {min: 1, max: 65535, placeholder: "5094"})),
          field("Transport", sel(`d-proto-${i}`, d.protocol || "udp", [["udp", "UDP"], ["tcp", "TCP"]], (v) => { if (v === "udp") delete d.protocol; else d.protocol = v; }))]
          : kind === "sub" ? [
            field("Gateway / multiplexer", sel(`d-via-${i}`, d.via, gateways.filter(([g]) => g !== d.id).concat(gateways.some(([g]) => g === d.via) || !d.via ? [] : [[d.via, d.via]]), (v) => { d.via = v; })),
            field("Unique address (10 hex)", inp(`d-uid-${i}`, d.unique_id, (v) => { d.unique_id = v.trim().toUpperCase(); }, {class: HEX10_RE.test(d.unique_id || "") ? "mono" : "mono invalid", placeholder: "21A000A101"}),
              "From step 3: Browse lists the instruments behind each gateway with their addresses."),
            field("I/O card · channel", h("span", {class: "inline"},
              optNum(`d-card-${i}`, d.card, (v) => { setOpt(d, "card", v); }, {min: 0, max: 255, placeholder: "card", "aria-label": "Card", style: "width:90px"}),
              optNum(`d-ch-${i}`, d.channel, (v) => { setOpt(d, "channel", v); }, {min: 0, max: 255, placeholder: "channel", "aria-label": "Channel", style: "width:100px"})),
              "Only for I/O systems that route by card and channel (command 77).")]
          : [field("Serial port", inp(`d-dev-${i}`, d.serial?.device, (v) => { d.serial = {...(d.serial || {}), device: v.trim()}; }, {placeholder: "/dev/ttyUSB0 or COM3", class: "mono"}), "1200 baud, 8 data bits, odd parity."),
            field("Polling address", optNum(`d-poll-${i}`, d.polling_address ?? 0, (v) => { d.polling_address = v ?? 0; }, {min: 0, max: 63}), "0 for a single instrument; 1–15 on a multidrop loop."),
            field("RTS control", h("label", {class: "check"}, h("input", {type: "checkbox", id: `d-rts-${i}`, checked: Boolean(d.rts_control),
              onchange: (e) => { if (e.target.checked) d.rts_control = true; else delete d.rts_control; }}), " The modem needs RTS raised to transmit (half-duplex RS-232 modems)"))])),
        ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove instrument") : null);
    });
    const add = h("button", {type: "button", class: "btn", id: "add-device", style: "margin-bottom:16px", onclick: () => { const last = ds.at(-1) || {};
      ds.push({id: `device-${ds.length + 1}`, name: "", ...(hartKind(last) === "serial" ? {transport: "serial", serial: {...last.serial}, polling_address: (last.polling_address || 0) + 1} : {host: ""})}); render(); }}, "Add instrument");
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 5000, (v) => { acq.default_scan_ms = v ?? 5000; }, {min: 500}), "A HART FSK loop answers about 2–3 requests per second; share it between the instruments on it."),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 2000, (v) => { acq.request_timeout_ms = v ?? 2000; }, {min: 300, max: 30000}))),
      h("p", {class: "muted small"}, "Read-only: the connector is a HART primary master that only sends read commands (0, 1, 2, 3, 9, 13, 20, 48, 74, 84, and 77 carrying those). It never writes, re-ranges, trims, fixes the loop current or resets an instrument."));
    return [...cards, add, timing];
  }
  function witsConnection() {
    const conn = st.cfg.connection, mode = conn.mode || "client";
    const setMode = (v) => { for (const k of ["host", "port", "bind_address", "bind_port", "allowed_senders", "serial"]) delete conn[k];
      conn.mode = v; if (v === "listen") { conn.bind_port = 5001; conn.allowed_senders = []; } if (v === "serial") conn.serial = {device: "", baud: 9600}; if (v === "client") { conn.host = ""; conn.port = 5001; } render(); };
    const feed = h("fieldset", {}, h("legend", {}, "The rig's WITS feed"), h("div", {class: "form-grid"},
      field("Connection", sel("f-mode", mode, [["client", "Connect to the EDR's TCP port"], ["listen", "The EDR connects to the edge node"], ["serial", "Serial line (RS-232 or serial gateway)"]], setMode)),
      ...(mode === "client" ? [field("Host / IP address", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.50.1.15"})),
        field("Port", optNum("f-port", conn.port, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535, placeholder: "required"}))]
        : mode === "listen" ? [field("Listen on port", optNum("f-bind-port", conn.bind_port, (v) => { setOpt(conn, "bind_port", v); }, {min: 1024, max: 65535}), "Set this port as the EDR's WITS destination."),
          field("Accept the feed from", inp("f-senders", (conn.allowed_senders || []).join(", "), (v) => { conn.allowed_senders = v.split(/[ ,;]+/).map((x) => x.trim()).filter(Boolean); },
            {placeholder: "EDR IP address(es), comma separated", class: (conn.allowed_senders || []).length ? "mono" : "mono invalid"}), "Connections from any other address are closed at once.")]
        : [field("Serial port", inp("f-serial", conn.serial?.device, (v) => { conn.serial = {...(conn.serial || {}), device: v.trim()}; }, {placeholder: "/dev/ttyUSB0 or COM3", class: "mono"})),
          field("Baud rate", sel("f-baud", conn.serial?.baud ?? 9600, BAUDS.map((b) => [b, String(b)]), (v) => { conn.serial = {...(conn.serial || {}), baud: Number(v)}; }))]),
      field("Heartbeat every (s)", optNum("f-hb", conn.heartbeat_s, (v) => { setOpt(conn, "heartbeat_s", v || undefined); }, {min: 0, max: 3600, placeholder: "off"}), "Only for EDRs that stop sending without one (an empty WITS block, no data)."),
      field("No data after (s)", optNum("f-silence", conn.silence_s, (v) => { setOpt(conn, "silence_s", v); }, {min: 5, max: 86400, placeholder: "60"}), "The feed is marked unreachable; a TCP client reconnects."),
      field("Time stamps", sel("f-time", conn.use_block_time ? "block" : "rx", [["rx", "Time of reception"], ["block", "The block's own date and time (items 0105 / 0106)"]], (v) => { if (v === "block") conn.use_block_time = true; else { delete conn.use_block_time; delete conn.time_zone; } render(); })),
      conn.use_block_time ? field("Rig time zone", inp("f-tz", conn.time_zone, (v) => { setOpt(conn, "time_zone", v.trim()); }, {placeholder: "e.g. Africa/Cairo"})) : null),
      h("p", {class: "muted small"}, "Receive only: the connector never sends data to the rig. The optional heartbeat is an empty block that carries nothing."));
    return [feed];
  }
  function witsmlConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "log-1", uid_well: "", uid_wellbore: "", uid_log: "", name: ""}]);
    const server = h("fieldset", {}, h("legend", {}, "WITSML store"), h("div", {class: "form-grid"},
      field("Store URL", inp("f-url", conn.url, (v) => { conn.url = v.trim(); }, {placeholder: "https://witsml.example.com/witsml/store", class: /^https?:\/\//.test(conn.url || "") ? "mono" : "mono invalid"})),
      field("Version", sel("f-ver", conn.version || "1.4.1.1", [["1.4.1.1", "WITSML 1.4.1.1"], ["1.3.1.1", "WITSML 1.3.1.1"]], (v) => { if (v === "1.4.1.1") delete conn.version; else conn.version = v; })),
      field("User name", inp("f-user", conn.username, (v) => { setOpt(conn, "username", v.trim()); }, {placeholder: "read-only account"})),
      secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration."),
      field("Certificate", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-verify", checked: conn.verify_tls !== false,
        onchange: (e) => { if (e.target.checked) delete conn.verify_tls; else conn.verify_tls = false; }}), " Check the store's TLS certificate"))));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Log ${i + 1} ID`})),
      h("td", {}, inp(`d-well-${i}`, d.uid_well, (v) => { d.uid_well = v.trim(); }, {"aria-label": `Log ${i + 1} well uid`, class: "mono", placeholder: "well uid"})),
      h("td", {}, inp(`d-wb-${i}`, d.uid_wellbore, (v) => { d.uid_wellbore = v.trim(); }, {"aria-label": `Log ${i + 1} wellbore uid`, class: "mono", placeholder: "wellbore uid"})),
      h("td", {}, inp(`d-log-${i}`, d.uid_log, (v) => { d.uid_log = v.trim(); }, {"aria-label": `Log ${i + 1} log uid`, class: "mono", placeholder: "log uid"})),
      h("td", {}, optNum(`d-bf-${i}`, d.backfill_h, (v) => { setOpt(d, "backfill_h", v); }, {min: 0, max: 720, placeholder: "24", "aria-label": `Log ${i + 1} back-fill hours`})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Log ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const logs = h("fieldset", {}, h("legend", {}, "Logs"),
      h("p", {class: "muted small"}, "Each log is read by its uids. In step 3 Browse walks the store's wells and wellbores and adds logs for you. Time logs are back-filled after an outage, up to the hours given."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Log ID", "Well", "Wellbore", "Log", "Back-fill (h)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { const last = ds.at(-1) || {}; ds.push({id: `log-${ds.length + 1}`, uid_well: last.uid_well || "", uid_wellbore: last.uid_wellbore || "", uid_log: "", name: ""}); render(); }}, "Add log"));
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 10000, (v) => { acq.default_scan_ms = v ?? 10000; }, {min: 1000}), "Each read asks only for the rows after the last one received."),
      field("Rows per request", optNum("f-rows", conn.max_rows, (v) => { setOpt(conn, "max_rows", v); }, {min: 10, max: 100000, placeholder: "10000"}))),
      h("p", {class: "muted small"}, "Read-only: WMLS_GetVersion, WMLS_GetCap and WMLS_GetFromStore only. Nothing is added to, updated in or deleted from the store."));
    return [server, logs, timing];
  }
  function etpConnection() {
    const conn = st.cfg.connection, ds = conn.devices || (conn.devices = [{id: "log-1", uri: "", name: ""}]), auth = conn.auth || "basic";
    const server = h("fieldset", {}, h("legend", {}, "ETP 1.2 store"), h("div", {class: "form-grid"},
      field("WebSocket URL", inp("f-url", conn.url, (v) => { conn.url = v.trim(); }, {placeholder: "wss://etp.example.com/etp", class: /^wss?:\/\//.test(conn.url || "") ? "mono" : "mono invalid"})),
      field("Sign-in", sel("f-auth", auth, [["basic", "User name and password"], ["bearer", "Access token (bearer)"], ["none", "None"]], (v) => {
        for (const k of ["username", "password_ref", "token_ref"]) delete conn[k]; if (v === "basic") delete conn.auth; else conn.auth = v; render(); })),
      auth === "basic" ? field("User name", inp("f-user", conn.username, (v) => { setOpt(conn, "username", v.trim()); })) : null,
      auth === "basic" ? secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration.") : null,
      auth === "bearer" ? secretField("Access token", "token", conn, "token_ref", "e.g. an OSDU access token; stored on the edge node.") : null,
      field("Dataspace", inp("f-ds", conn.dataspace_uri, (v) => { setOpt(conn, "dataspace_uri", v.trim()); }, {class: "mono", placeholder: "eml:/// (default dataspace)"}), "Where Browse looks for logs."),
      field("Certificate", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-verify", checked: conn.verify_tls !== false,
        onchange: (e) => { if (e.target.checked) delete conn.verify_tls; else conn.verify_tls = false; }}), " Check the store's TLS certificate"))));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Log ${i + 1} ID`})),
      h("td", {}, inp(`d-uri-${i}`, d.uri, (v) => { d.uri = v.trim(); }, {"aria-label": `Log ${i + 1} URI`, class: /^eml:\/\/\//.test(d.uri || "") ? "mono" : "mono invalid", placeholder: "eml:///witsml20.Log(uuid)"})),
      h("td", {}, optNum(`d-bf-${i}`, d.backfill_h, (v) => { setOpt(d, "backfill_h", v); }, {min: 0, max: 720, placeholder: "24", "aria-label": `Log ${i + 1} back-fill hours`})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Log ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const logs = h("fieldset", {}, h("legend", {}, "Logs and channel sets"),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Log ID", "Data object URI", "Back-fill (h)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `log-${ds.length + 1}`, uri: "", name: ""}); render(); }}, "Add log"),
      h("p", {class: "muted small"}, "Channels are streamed as the store sends them; after an outage the connector subscribes from the last index it published. Read-only: Discovery and ChannelSubscribe only, never Store or ChannelDataLoad."));
    return [server, logs];
  }
  function opcdaConnection() {
    const c = st.cfg, conn = c.connection, acq = c.acquisition;
    const bridge = h("fieldset", {}, h("legend", {}, "OPC Classic bridge (Windows)"), h("div", {class: "form-grid"},
      field("Runs on edge node", inp("f-edge", c.edge_id, (v) => { setOpt(c, "edge_id", v.trim().toLowerCase()); }, {class: EDGE_RE.test(c.edge_id || "") ? "mono" : "mono invalid", placeholder: "e.g. opc-host-01"}),
        "The edge id of the Opcare bridge installed on the OPC server's computer (bridges/opc-classic/install-bridge.ps1). OPC DA and HDA use COM/DCOM, which only works on Windows.")));
    const da = h("fieldset", {}, h("legend", {}, "OPC DA server"), h("div", {class: "form-grid"},
      field("Server ProgID", inp("f-progid", conn.server_progid, (v) => { setOpt(conn, "server_progid", v.trim()); }, {class: PROGID_RE.test(conn.server_progid || "") || conn.server_clsid ? "mono" : "mono invalid", placeholder: "e.g. Kepware.KEPServerEX.V6"})),
      field("Server computer", inp("f-host", conn.host, (v) => { setOpt(conn, "host", v.trim()); }, {placeholder: "empty = the bridge's own computer"}), "Another computer is reached over DCOM: its permissions must allow the bridge's account."),
      field("Read from", sel("f-source", conn.read_source || "cache", [["cache", "Server cache (normal)"], ["device", "Device (slower: the server asks the PLC)"]], (v) => { if (v === "cache") delete conn.read_source; else conn.read_source = v; })),
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 1000, (v) => { acq.default_scan_ms = v ?? 1000; }, {min: 100}))));
    const hda = h("fieldset", {}, h("legend", {}, "OPC HDA historian (optional)"), h("div", {class: "form-grid"},
      field("HDA server ProgID", inp("f-hda", conn.hda_progid, (v) => { setOpt(conn, "hda_progid", v.trim()); }, {class: "mono", placeholder: "empty = no history"}), "Points with source HDA are read from it with ReadRaw."),
      conn.hda_progid ? field("History back-fill (h)", optNum("f-hda-bf", conn.hda_backfill_h, (v) => { setOpt(conn, "hda_backfill_h", v); }, {min: 0, max: 720, placeholder: "24"}), "How far back the first read goes, and the longest outage it fills.") : null,
      conn.hda_progid ? field("Read history every (ms)", optNum("f-hda-scan", conn.hda_scan_ms, (v) => { setOpt(conn, "hda_scan_ms", v); }, {min: 1000, placeholder: "60000"})) : null),
      h("p", {class: "muted small"}, "Read-only: groups, items, synchronous reads, browsing and status; HDA ReadRaw. The connector has no Write call at all, and never inserts, replaces or deletes history."));
    return [bridge, da, hda];
  }
  function ogComplete(c) {
    const conn = c.connection, ds = conn.devices || [];
    if (c.type === "hart") return ds.length > 0 && ds.every((d) => d.id && (hartKind(d) === "hartip" ? Boolean(d.host) : hartKind(d) === "sub" ? Boolean(d.via) && HEX10_RE.test(d.unique_id || "") : Boolean(d.serial?.device)));
    if (c.type === "wits0") { const m = conn.mode || "client"; return m === "client" ? Boolean(conn.host) && Number(conn.port) >= 1 : m === "listen" ? Number(conn.bind_port) >= 1 && (conn.allowed_senders || []).length > 0 : Boolean(conn.serial?.device); }
    if (c.type === "witsml") return /^https?:\/\//.test(conn.url || "") && Boolean(conn.username) && hasSecret(conn.password_ref, "password") && ds.length > 0 && ds.every((d) => d.id && d.uid_well && d.uid_wellbore && d.uid_log);
    if (c.type === "etp") { const a = conn.auth || "basic";
      return /^wss?:\/\//.test(conn.url || "") && (a !== "basic" || (conn.username && hasSecret(conn.password_ref, "password"))) && (a !== "bearer" || hasSecret(conn.token_ref, "token"))
        && ds.length > 0 && ds.every((d) => d.id && /^eml:\/\/\//.test(d.uri || "")); }
    return EDGE_RE.test(c.edge_id || "") && (PROGID_RE.test(conn.server_progid || "") || Boolean(conn.server_clsid));
  }
  function ogSummary(c) {
    const conn = c.connection, a = c.acquisition;
    if (c.type === "hart") { const ds = conn.devices || [], n = (k) => ds.filter((d) => hartKind(d) === k).length;
      return `HART · ${[n("hartip") ? `${n("hartip")} HART-IP endpoint(s)` : "", n("sub") ? `${n("sub")} behind gateways` : "", n("serial") ? `${n("serial")} on FSK modems` : ""].filter(Boolean).join(", ")} · read every ${a.default_scan_ms / 1000} s · read commands only`; }
    if (c.type === "wits0") { const m = conn.mode || "client";
      return `WITS0 · ${m === "client" ? `connects to ${conn.host}:${conn.port}` : m === "listen" ? `listens on TCP ${conn.bind_port} for ${(conn.allowed_senders || []).join(", ")}` : `serial ${conn.serial?.device} ${conn.serial?.baud || 9600} baud`}${conn.heartbeat_s ? ` · heartbeat ${conn.heartbeat_s} s` : ""} · receive only`; }
    if (c.type === "witsml") return `WITSML ${conn.version || "1.4.1.1"} · ${conn.url} · user ${conn.username} · read every ${a.default_scan_ms / 1000} s, back-filled · GetFromStore only`;
    if (c.type === "etp") return `ETP 1.2 · ${conn.url} · ${({basic: `user ${conn.username}`, bearer: "access token", none: "no sign-in"})[conn.auth || "basic"]} · streamed, back-filled · read-only`;
    return `OPC Classic on edge node ${c.edge_id} · DA ${conn.server_progid || conn.server_clsid}${conn.host ? ` on ${conn.host}` : ""}${conn.hda_progid ? ` · HDA ${conn.hda_progid}` : ""} · read every ${a.default_scan_ms / 1000} s · no writes`;
  }
  function ogDevicesSummary(c) {
    const ds = c.connection.devices || [];
    if (c.type === "hart") return ds.map((d) => `${d.id} (${hartKind(d) === "hartip" ? `${d.host}:${d.port || 5094} ${(d.protocol || "udp").toUpperCase()}` : hartKind(d) === "sub" ? `via ${d.via}, ${d.unique_id}` : `${d.serial?.device} address ${d.polling_address ?? 0}`})`).join(", ");
    if (c.type === "witsml") return ds.map((d) => `${d.id} (${d.uid_well} / ${d.uid_wellbore} / ${d.uid_log})`).join(", ");
    if (c.type === "etp") return ds.map((d) => `${d.id} (${d.uri})`).join(", ");
    if (c.type === "wits0") return "The rig feed";
    return `OPC DA${c.connection.hda_progid ? " and HDA" : ""} through the bridge on ${c.edge_id}`;
  }
  function ogOkText(d) {
    const i = d.info || {}, t = st.cfg.type;
    if (t === "hart") return `Answered · ${d.latency_ms} ms · ${i.long_tag || i.tag || ""} · ${i.manufacturer || ""} · HART ${i.hart_revision}${i.pv !== undefined && i.pv !== null ? ` · PV ${Number(i.pv).toFixed(2)} ${i.pv_unit || ""}` : ""}${i.loop_current_ma !== undefined ? ` · ${Number(i.loop_current_ma).toFixed(2)} mA` : ""}`;
    if (t === "wits0") return `Receiving · ${i.blocks} block(s), ${i.items} item(s) in ${(d.latency_ms / 1000).toFixed(1)} s${i.sample?.["0101"] ? ` · well ${i.sample["0101"]}` : ""}${i.peer ? ` · from ${i.peer}` : ""}`;
    if (t === "witsml") return `Read · ${d.latency_ms} ms · ${i.server || ""} · ${i.log} (${i.index_type}, ${i.curves} curves) · ${i.well} / ${i.wellbore}${i.growing ? " · growing" : ""}`;
    if (t === "etp") return `Session open · ${d.latency_ms} ms · ${i.server || ""} ${i.server_version || ""} · ${i.channels} channel(s), ${i.active} active · ${(i.index_kinds || []).join(", ")}`;
    return d.id === "hda" ? `Historian ${i.state} · ${i.vendor || ""} · OPC HDA ${i.version}` : `Server ${i.state} · ${i.vendor || ""} ${i.version || ""} · update ${i.revised_update_ms} ms${(i.items_rejected || []).length ? ` · rejected: ${i.items_rejected.join("; ")}` : ""}`;
  }
  function ogSecretTargets(conn, out) {
    if (st.cfg.type === "witsml") out.push(["password", conn, "password_ref"]);
    if (st.cfg.type === "etp" && (conn.auth || "basic") === "basic") out.push(["password", conn, "password_ref"]);
    if (st.cfg.type === "etp" && conn.auth === "bearer") out.push(["token", conn, "token_ref"]);
    return out;
  }
  function ogUseDemo(d) {
    const c = st.cfg, conn = c.connection;
    for (const k of Object.keys(conn)) delete conn[k];
    Object.assign(conn, JSON.parse(JSON.stringify(d.connection)));
    Object.assign(st.secrets, d.secrets || {});
    if (d.edge_id) c.edge_id = d.edge_id;
    if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {...(conn.devices ? {device: conn.devices[0].id} : {}), ...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
  }
  function ogWhereCell(p, i, devs) {
    const a = p.address, t = st.cfg.type;
    if (t === "hart") {
      const v = a.variable || "pv";
      return [h("td", {}, sel(`p-dev-${i}`, a.device, devs, (x) => { a.device = x; })),
        h("td", {}, sel(`p-var-${i}`, v, HART_VARS, (x) => { if (x === "pv") delete a.variable; else a.variable = x; if (x !== "device_variable") delete a.code; else a.code = a.code ?? 0;
          p.data_type = x === "device_status" ? "int" : "float"; if (x === "loop_current") p.unit = "mA"; if (x === "percent_range") p.unit = "%"; render(); })),
        h("td", {}, v === "device_variable" ? optNum(`p-code-${i}`, a.code, (x) => { a.code = x ?? 0; }, {min: 0, max: 255, "aria-label": "Device variable code"}) : h("span", {class: "muted"}, "—"))];
    }
    if (t === "wits0") return [h("td", {}, inp(`p-item-${i}`, a.item, (x) => { a.item = x.trim(); }, {"aria-label": "Item code", placeholder: "0108", class: WITS_RE.test(a.item || "") ? "mono" : "mono invalid"})),
      h("td", {class: "muted small"}, WITS_NAMES[a.item]?.[0] || (WITS_RE.test(a.item || "") ? `record ${a.item.slice(0, 2)} item ${a.item.slice(2)}` : ""))];
    if (t === "witsml" || t === "etp") return [h("td", {}, sel(`p-dev-${i}`, a.device, devs, (x) => { a.device = x; })),
      h("td", {}, inp(`p-mn-${i}`, a.mnemonic, (x) => { a.mnemonic = x.trim(); }, {"aria-label": "Mnemonic", placeholder: t === "witsml" ? "HKLD or @index" : "HKLD", class: a.mnemonic ? "mono" : "mono invalid"}))];
    const src = a.source || "da";
    return [h("td", {}, inp(`p-item-${i}`, a.item_id, (x) => { a.item_id = x.trim(); }, {"aria-label": "Item ID", placeholder: "Channel1.Device1.Tag1", class: a.item_id ? "mono" : "mono invalid"})),
      h("td", {}, sel(`p-src-${i}`, src, [["da", "DA (live)"], ["hda", "HDA (history)"]], (x) => { if (x === "da") delete a.source; else a.source = x; })),
      h("td", {}, inp(`p-ap-${i}`, a.access_path, (x) => { setOpt(a, "access_path", x.trim()); }, {"aria-label": "Access path", placeholder: "optional"}))];
  }
  function step3og() {
    const c = st.cfg, t = c.type, devs = (c.connection.devices || []).map((d) => [d.id, d.name ? `${d.id} · ${d.name}` : d.id]);
    const canRead = st.mode === "edit" && st.sourceRunning && (t === "hart" || t === "witsml" || t === "opcda");
    const head = t === "hart" ? ["Instrument", "Variable", "Code"] : t === "wits0" ? ["Item", "Meaning"] : t === "opcda" ? ["Item ID", "Source", "Access path"] : [t === "etp" ? "Log" : "Log", "Mnemonic"];
    const widths = t === "hart" ? [150, 190, 80] : t === "wits0" ? [100, 220] : t === "opcda" ? [300, 130, 120] : [160, 170];
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...ogWhereCell(p, i, devs), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const blank = () => t === "hart" ? {device: c.points.at(-1)?.address.device || devs[0]?.[0]} : t === "wits0" ? {item: "0108"} : t === "opcda" ? {item_id: ""}
      : {device: c.points.at(-1)?.address.device || devs[0]?.[0], mnemonic: ""};
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: blank(), data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover(t === "wits0" ? {listen_s: 8} : {}); }},
        st.browse?.busy ? (t === "wits0" ? "Listening…" : "Reading…") : t === "wits0" ? "Listen & pick items" : t === "hart" ? "Browse instruments" : t === "opcda" ? "Browse the server" : "Browse the store"),
      h("span", {class: "muted small"}, t === "hart" ? "Browse reads each instrument's variables with units and samples, lists the instruments behind a gateway or multiplexer, and searches a modem's loop (polling addresses 0–15)."
        : t === "wits0" ? "Listen reads the feed for 8 s and lists the items it carries with their WITS names and units (record 1: time-based drilling data)."
        : t === "witsml" ? "Browse walks wells → wellbores → logs (add a log with one click), then a log's curves with units. @index is the log's index (time or depth)."
        : t === "etp" ? "Browse lists the logs in the dataspace (add one with one click), then a log's channels with units and index kind."
        : "Browse walks the OPC DA address space (and the HDA historian's, when set) and lists items with type, access rights and a sample."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", ...head, "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [220, ...widths, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addOgFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const what = t === "hart" ? `${a.device}-${a.variable === "device_variable" ? `dv${a.code}` : a.variable || "pv"}` : t === "wits0" ? (WITS_NAMES[a.item]?.[0] || `item-${a.item}`)
      : t === "opcda" ? `${a.source === "hda" ? "hist-" : ""}${a.item_id.split(/[./\\]/).slice(-2).join("-")}` : `${a.device}-${a.mnemonic === "@index" ? "index" : a.mnemonic}`;
    p.tag_id = uniqueTag(String(what).toLowerCase().replace(/[.:*/ _]+/g, "-"));
    p.data_type = item.data_type || "float";
    if (item.info?.unit && numeric(p) && !/^(YYMMDD|HHMMSS)$/.test(item.info.unit)) p.unit = item.info.unit;
  }
  const ogDeviceKey = (d) => st.cfg.type === "hart" ? (d.unique_id || `${d.serial?.device}#${d.polling_address ?? 0}`).toUpperCase()
    : st.cfg.type === "witsml" ? `${d.uid_well}/${d.uid_wellbore}/${d.uid_log}` : d.uri;
  const ogFoundText = (inf) => st.cfg.type === "hart" ? ` · ${[inf.manufacturer, inf.hart_revision ? `HART ${inf.hart_revision}` : "", inf.card !== undefined ? `card ${inf.card} channel ${inf.channel}` : "",
      inf.polling_address !== undefined ? `polling address ${inf.polling_address}` : "", inf.unique_id].filter(Boolean).join(" · ")}`
    : st.cfg.type === "witsml" ? ` · ${inf.index_type}${inf.growing ? ", growing" : ""} · ${inf.curves} curves · ${inf.start} → ${inf.end}`
    : ` · ${inf.active ? "active" : "inactive"} · ${inf.uri}`;

  // ---------------- step 2 and 3: energy transition — OCPP read-only proxy, SunSpec (spec 15.41, 15.42)
  const EN_TYPES = new Set(["ocpp", "sunspec"]);
  const OCPP_FIELDS = [["status", "Status", "string"], ["error_code", "Error code (1.6)", "string"], ["charging", "Charging", "bool"], ["transaction_id", "Transaction ID", "string"],
    ["session_energy", "Session energy (Wh)", "float"], ["session_duration", "Session duration (s)", "float"]];
  const OCPP_STATION = [["online", "Connected", "bool"], ["vendor", "Vendor", "string"], ["model", "Model", "string"], ["serial", "Serial number", "string"],
    ["firmware", "Firmware", "string"], ["boot_reason", "Boot reason (2.0.1)", "string"]];
  const OCPP_MEAS = ["Energy.Active.Import.Register", "Energy.Active.Export.Register", "Power.Active.Import", "Power.Active.Export", "Power.Offered", "Current.Import",
    "Current.Offered", "Voltage", "Frequency", "SoC", "Temperature", "Power.Factor", "Energy.Reactive.Import.Register", "Power.Reactive.Import"];
  const OCPP_PHASES = ["", "L1", "L2", "L3", "N", "L1-N", "L2-N", "L3-N", "L1-L2", "L2-L3", "L3-L1"];
  const OCPP_LOCATIONS = ["", "Outlet", "Inlet", "Body", "Cable", "EV", "Upstream"];
  const MEAS_UNIT = {"Energy": "Wh", "Power": "W", "Current": "A", "Voltage": "V", "Frequency": "Hz", "SoC": "%", "Temperature": "°C"};
  const SUNSPEC_COMMON = [[1, "Common", ["Mn", "Md", "SN", "Vr"]], [101, "Inverter, single phase", ["W", "WH", "A", "PhVphA", "Hz", "St", "DCW", "TmpCab"]],
    [102, "Inverter, split phase", ["W", "WH", "A", "PhVphA", "PhVphB", "Hz", "St", "DCW"]], [103, "Inverter, three phase", ["W", "WH", "A", "AphA", "AphB", "AphC", "PhVphA", "PhVphB", "PhVphC", "Hz", "VA", "VAr", "PF", "DCA", "DCV", "DCW", "TmpCab", "TmpSnk", "St", "Evt1"]],
    [120, "Nameplate", ["WRtg", "VARtg", "ARtg", "WHRtg"]], [124, "Storage", ["ChaState", "ChaSt", "WChaMax", "InBatV"]], [160, "MPPT inputs", ["module[1].DCW", "module[1].DCV", "module[1].DCA", "module[1].DCWH", "module[2].DCW", "module[2].DCV", "module[2].DCA"]],
    [203, "Meter, three phase wye", ["W", "WphA", "WphB", "WphC", "A", "PhV", "Hz", "PF", "TotWhImp", "TotWhExp"]], [802, "Battery", ["SoC", "SoH", "W", "V", "A", "State", "ChaSt", "CellVMax", "CellVMin", "NCyc"]]];
  const SUNSPEC_TEXT = new Set(["Mn", "Md", "SN", "Vr", "Opt"]);
  function ocppConnection() {
    const conn = st.cfg.connection, up = conn.upstream || (conn.upstream = {url: ""}), ds = conn.devices || (conn.devices = [{id: "charger-1", charge_point_id: "", name: ""}]);
    const tls = Boolean(conn.server_tls);
    const listen = h("fieldset", {}, h("legend", {}, "Chargers connect here (instead of their central system)"), h("div", {class: "form-grid"},
      field("Listen on TCP port", optNum("f-bind-port", conn.bind_port ?? 9000, (v) => { setOpt(conn, "bind_port", v); }, {min: 1024, max: 65535})),
      field("Path prefix", inp("f-prefix", conn.path_prefix, (v) => { if (v.trim()) conn.path_prefix = v.trim(); else delete conn.path_prefix; }, {class: "mono", placeholder: "e.g. /ocpp (optional)"}),
        `Set each charger's central system URL to ${tls ? "wss" : "ws"}://<edge node>:${conn.bind_port ?? 9000}${conn.path_prefix ? "/" + conn.path_prefix.replace(/^\/|\/$/g, "") : ""}/ — the charger adds its own ID.`),
      field("TLS on this port (wss)", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-server-tls", checked: tls,
        onchange: (e) => { if (e.target.checked) conn.server_tls = {cert_ref: "", key_ref: ""}; else delete conn.server_tls; render(); }}), " Chargers connect with wss:// (security profile 2 or 3)")),
      tls ? secretArea("Server certificate (PEM)", "server-cert", conn.server_tls, "cert_ref", "The certificate the chargers see; its CA must be in the chargers' trust store.") : null,
      tls ? secretArea("Server private key (PEM)", "server-key", conn.server_tls, "key_ref") : null,
      field("Accept connections from", inp("f-nets", (conn.allowed_networks || []).join(", "), (v) => { const n = v.split(/[ ,;]+/).filter(Boolean); if (n.length) conn.allowed_networks = n; else delete conn.allowed_networks; },
        {class: "mono", placeholder: "any (e.g. the chargers' VLAN 10.20.0.0/16)"}))));
    const csms = h("fieldset", {}, h("legend", {}, "Central system (CSMS) — every message is forwarded to it unchanged"), h("div", {class: "form-grid"},
      field("CSMS URL", inp("f-upstream", up.url, (v) => { up.url = v.trim(); }, {class: /^wss?:\/\/[^\s/]+/.test(up.url || "") ? "mono" : "mono invalid", placeholder: "wss://csms.example.com/ocpp"}),
        "The URL the chargers used before, without their ID: the proxy adds it."),
      field("Charger credentials", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-fwd-auth", checked: up.forward_authorization !== false,
        onchange: (e) => { if (e.target.checked) delete up.forward_authorization; else up.forward_authorization = false; }}), " Pass each charger's Basic-auth password on to the CSMS (security profiles 1 and 2)")),
      /^wss:/.test(up.url || "") ? secretArea("CSMS CA certificate (PEM)", "ca-cert", up.tls || (up.tls = {}), "ca_cert_ref", "Only for a private CA. Empty = the system's trusted CAs.") : null,
      field("Chargers that are not listed", sel("f-unknown", conn.unknown_chargers || "forward", [["forward", "Forward them (the CSMS decides), don't record"], ["refuse", "Refuse them"]], (v) => { if (v === "forward") delete conn.unknown_chargers; else conn.unknown_chargers = v; }))),
      h("p", {class: "muted small"}, "Read-only: the proxy never sends or answers an OCPP message itself. If the CSMS cannot be reached, chargers are refused and keep their data, as when their CSMS is down. ID tags are never recorded."));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Charger ${i + 1} ID`})),
      h("td", {}, inp(`d-cp-${i}`, d.charge_point_id, (v) => { d.charge_point_id = v.trim(); }, {"aria-label": `Charger ${i + 1} charge point id`, placeholder: "as configured in the charger", class: d.charge_point_id && !d.charge_point_id.includes("/") ? "mono" : "mono invalid"})),
      h("td", {}, optNum(`d-sil-${i}`, d.silence_s, (v) => { setOpt(d, "silence_s", v); }, {min: 2, max: 604800, placeholder: "900", "aria-label": "Silent after"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Charger ${i + 1} name`, placeholder: "e.g. Car park AC 1"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const chargers = h("fieldset", {}, h("legend", {}, "Chargers"),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Charge point ID", "Silent after (s)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `charger-${ds.length + 1}`, charge_point_id: "", name: ""}); render(); }}, "Add charger"),
      h("p", {class: "muted small"}, "Chargers that connect but are not listed appear in Browse in step 3, to be added with one click."));
    return [listen, csms, chargers];
  }
  function sunspecConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "inverter-1", unit_id: 1, name: ""}]), tr = conn.transport || "tcp";
    const link = h("fieldset", {}, h("legend", {}, "Modbus link"), h("div", {class: "form-grid"},
      field("Transport", sel("f-transport", tr, [["tcp", "Modbus TCP"], ["rtu", "Modbus RTU (RS-485 on the edge node)"]], (v) => { conn.transport = v; if (v === "rtu") { delete conn.host; delete conn.port; conn.serial = {device: "", baud: 9600, parity: "N"}; } else { delete conn.serial; conn.host = ""; conn.port = 502; } render(); })),
      ...(tr === "tcp" ? [field("Host / IP address", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.40.4.10"})),
          field("Port", optNum("f-port", conn.port ?? 502, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535}))]
        : [field("Serial port", inp("f-serial", conn.serial?.device, (v) => { conn.serial = {...(conn.serial || {}), device: v.trim()}; }, {class: "mono", placeholder: "/dev/ttyUSB0"})),
          field("Baud rate", sel("f-baud", conn.serial?.baud || 9600, [9600, 19200, 38400, 57600, 115200].map((b) => [b, String(b)]), (v) => { conn.serial.baud = Number(v); })),
          field("Parity", sel("f-parity", conn.serial?.parity || "N", [["N", "None"], ["E", "Even"], ["O", "Odd"]], (v) => { conn.serial.parity = v; }))]),
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 5000, (v) => { acq.default_scan_ms = v ?? 5000; }, {min: 500})),
      field("Timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 3000, (v) => { acq.request_timeout_ms = v ?? 3000; }, {min: 100, max: 30000}))));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, optNum(`d-unit-${i}`, d.unit_id, (v) => { setOpt(d, "unit_id", v); }, {min: 0, max: 247, "aria-label": "Unit ID"})),
      h("td", {}, sel(`d-base-${i}`, d.base_address ?? "", [["", "find it (40000, 0, 50000)"], [40000, "40000"], [0, "0"], [50000, "50000"]], (v) => { if (v === "") delete d.base_address; else d.base_address = Number(v); })),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "e.g. Inverter 4.1"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, "SunSpec devices"),
      h("p", {class: "muted small"}, "Each device's SunSpec map is found by itself; Browse in step 3 lists its models and points. Read-only: Modbus function code 3 only, control models are only read."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Unit ID", "SunSpec base address", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `device-${ds.length + 1}`, unit_id: ds.length + 1, name: ""}); render(); }}, "Add device"));
    return [link, devices];
  }
  function enComplete(c) {
    const conn = c.connection, ds = conn.devices || [];
    if (c.type === "ocpp") return /^wss?:\/\/[^\s/?#]+/.test(conn.upstream?.url || "") && ds.length > 0 && ds.every((d) => d.id && d.charge_point_id && !d.charge_point_id.includes("/"))
      && (!conn.server_tls || (hasSecret(conn.server_tls.cert_ref, "server-cert") && hasSecret(conn.server_tls.key_ref, "server-key")));
    return ((conn.transport || "tcp") === "tcp" ? Boolean(conn.host) : Boolean(conn.serial?.device)) && ds.length > 0 && ds.every((d) => d.id && d.unit_id !== undefined);
  }
  function enSecretTargets(conn, out) {
    if (st.cfg.type === "ocpp") {
      if (conn.server_tls) out.push(["server-cert", conn.server_tls, "cert_ref"], ["server-key", conn.server_tls, "key_ref"]);
      if (conn.upstream?.tls) out.push(["ca-cert", conn.upstream.tls, "ca_cert_ref"]);
    }
    return out;
  }
  function enSummary(c) {
    const conn = c.connection;
    if (c.type === "ocpp") return `OCPP proxy · chargers connect to ${conn.server_tls ? "wss" : "ws"}://<edge>:${conn.bind_port ?? 9000}${conn.path_prefix ? "/" + conn.path_prefix.replace(/^\/|\/$/g, "") : ""}/<id> · forwarded to ${conn.upstream?.url} · nothing of its own is sent`;
    return `SunSpec · ${(conn.transport || "tcp") === "tcp" ? `${conn.host}:${conn.port ?? 502}` : conn.serial?.device} · read every ${(c.acquisition.default_scan_ms || 5000) / 1000} s · function code 3 only`;
  }
  function enDevicesSummary(c) {
    const ds = c.connection.devices || [];
    return c.type === "ocpp" ? ds.map((d) => `${d.id} (${d.charge_point_id})`).join(", ") : ds.map((d) => `${d.id} (unit ${d.unit_id})`).join(", ");
  }
  function enOkText(d) {
    const i = d.info || {};
    if (st.cfg.type === "ocpp") return `Connected through the proxy · OCPP ${i.ocpp} · ${[i.vendor, i.model].filter(Boolean).join(" ")}${i.firmware ? ` · firmware ${i.firmware}` : ""} · ${i.connectors} connector(s)${i.status ? ` · ${i.status}` : ""} · ${i.measurands} measurand(s)`;
    return `SunSpec map at ${i.base_address} · ${[i.manufacturer, i.model].filter(Boolean).join(" ")}${i.serial ? ` · SN ${i.serial}` : ""} · models ${i.models}${i.missing_models ? ` · missing: ${i.missing_models}` : ""}`;
  }
  function enUseDemo(d) {
    const c = st.cfg, conn = c.connection;
    for (const k of Object.keys(conn)) delete conn[k];
    Object.assign(conn, JSON.parse(JSON.stringify(d.connection)));
    Object.assign(st.secrets, d.secrets || {});
    if (d.acquisition) Object.assign(c.acquisition, d.acquisition);
    if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
  }
  function enWhereCell(p, i, devs) {
    const a = p.address, ds = st.cfg.connection.devices || [];
    const devSel = sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; render(); });
    if (st.cfg.type === "ocpp") {
      const kind = "measurand" in a ? "m" : OCPP_STATION.some(([f]) => f === a.field) ? "s" : "f";
      return [h("td", {}, devSel), h("td", {class: "where"}, h("div", {class: "inline"},
        kind !== "s" ? optNum(`p-conn-${i}`, a.connector ?? 1, (v) => { setOpt(a, "connector", v); }, {min: 0, max: 64, "aria-label": "Connector / EVSE", style: "width:64px;flex:none", title: "Connector (1.6) or EVSE (2.0.1); 0 = the station"}) : null,
        sel(`p-what-${i}`, kind === "m" ? `m:${a.measurand}` : `f:${a.field}`, [...OCPP_STATION.map(([f, l]) => [`f:${f}`, `Charger · ${l}`]), ...OCPP_FIELDS.map(([f, l]) => [`f:${f}`, l]),
          ...OCPP_MEAS.map((m) => [`m:${m}`, m])], (v) => {
          for (const k of ["field", "measurand", "phase", "location"]) delete a[k];
          if (v.startsWith("m:")) { a.measurand = v.slice(2); a.connector = a.connector ?? 1; p.data_type = "float"; const u = MEAS_UNIT[a.measurand.split(".")[0]]; if (u) p.unit = u; else delete p.unit; }
          else { a.field = v.slice(2); const def = [...OCPP_STATION, ...OCPP_FIELDS].find(([f]) => f === a.field); p.data_type = def[2]; if (OCPP_STATION.some(([f]) => f === a.field)) delete a.connector; else a.connector = a.connector ?? 1;
            if (a.field === "session_energy") p.unit = "Wh"; else if (a.field === "session_duration") p.unit = "s"; else delete p.unit; }
          render(); }),
        kind === "m" ? [sel(`p-phase-${i}`, a.phase || "", OCPP_PHASES.map((x) => [x, x || "total"]), (v) => { setOpt(a, "phase", v || undefined); }),
          sel(`p-loc-${i}`, a.location || "", OCPP_LOCATIONS.map((x) => [x, x || "Outlet (default)"]), (v) => { setOpt(a, "location", v && v !== "Outlet" ? v : undefined); })] : null))];
    }
    const model = SUNSPEC_COMMON.find(([m]) => m === a.model);
    return [h("td", {}, devSel), h("td", {class: "where"}, h("div", {class: "inline"},
      sel(`p-model-${i}`, a.model, SUNSPEC_COMMON.map(([m, l]) => [m, `${m} · ${l}`]).concat(model ? [] : [[a.model, `${a.model} · model`]]), (v) => { a.model = Number(v); const md = SUNSPEC_COMMON.find(([m]) => m === a.model); a.point = md ? md[2][0] : "ID"; p.data_type = SUNSPEC_TEXT.has(a.point) ? "string" : "float"; render(); }),
      inp(`p-point-${i}`, a.point, (v) => { a.point = v.trim(); }, {"aria-label": "Point", class: /^([A-Za-z0-9_]+(\[[0-9]+\])?\.)*[A-Za-z0-9_]+$/.test(a.point || "") ? "mono" : "mono invalid", list: `pts-${a.model}`, style: "width:150px;flex:none"}),
      model ? h("datalist", {id: `pts-${a.model}`}, model[2].map((x) => h("option", {value: x}))) : null,
      optNum(`p-inst-${i}`, a.instance, (v) => { setOpt(a, "instance", v && v > 1 ? v : undefined); }, {min: 1, max: 32, placeholder: "1st", "aria-label": "Instance", style: "width:60px;flex:none", title: "Instance (when the device has the model more than once)"})))];
  }
  function enBlankPoint() {
    const c = st.cfg, ds = c.connection.devices || [], last = c.points.at(-1)?.address, d = ds.find((x) => x.id === last?.device) || ds[0];
    if (c.type === "ocpp") return {address: {device: d?.id, connector: 1, measurand: "Energy.Active.Import.Register"}, data_type: "float", unit: "Wh"};
    return {address: {device: d?.id, model: 103, point: "W"}, data_type: "float", unit: "W"};
  }
  function step3en() {
    const c = st.cfg, t = c.type, devs = (c.connection.devices || []).map((d) => [d.id, d.name ? `${d.id} · ${d.name}` : d.id]);
    const canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...enWhereCell(p, i, devs), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...enBlankPoint()}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : t === "ocpp" ? "Browse chargers" : "Browse devices"),
      h("span", {class: "muted small"}, t === "ocpp" ? "Browse lists the chargers that connected through the proxy (and unknown ones to add), then each charger's status fields and every measurand, phase and location it has sent, with samples."
        : "Browse lists each device's SunSpec models (found on the device), then every point with its unit and a sample; points that are not implemented are marked."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", t === "ocpp" ? "Connector · value · phase · location" : "Model · point · instance", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows,
        [210, 150, t === "ocpp" ? 470 : 380, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addEnFromBrowse(item, p) {
    const a = p.address;
    p.tag_id = uniqueTag((st.cfg.type === "ocpp" ? `${a.device}-${a.connector !== undefined ? `${a.connector}-` : ""}${a.field || a.measurand}${a.phase ? `-${a.phase}` : ""}${a.location ? `-${a.location}` : ""}`
      : `${a.device}-${a.model}-${a.point}${a.instance ? `-${a.instance}` : ""}`).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/-+$/, ""));
    p.data_type = item.data_type || "float";
    if (item.info?.unit && numeric(p)) p.unit = item.info.unit;
  }
  const enDeviceKey = (d) => st.cfg.type === "ocpp" ? d.charge_point_id : String(d.unit_id);
  const enFoundText = (inf) => ` · ${inf.vendor || inf.model ? `${[inf.vendor, inf.model].filter(Boolean).join(" ")} · ` : ""}from ${inf.peer || "?"} (${inf.count || 1}×) · not recorded until added`;

  // ---------------- step 2 and 3: transport & infrastructure — DATEX II, GTFS Realtime / SIRI, ADS-B / ASTERIX (spec 15.48–15.50)
  const TR_TYPES = new Set(["datex2", "transit", "surveillance"]);
  const URL_OK = (u) => /^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(u || "");
  const TRANSIT_FIELDS = {vehicle: ["delay", "lat", "lon", "speed", "bearing", "status", "stop", "route", "trip", "occupancy", "label", "age"],
    trip: ["delay", "status", "vehicle", "route", "arrival", "departure"], route: ["vehicles", "mean_delay", "max_delay", "alerts", "canceled_trips"],
    stop: ["next_arrival", "next_route", "next_trip", "arrivals_next_hour"]};
  const AIR_FIELDS = ["altitude", "lat", "lon", "ground_speed", "track", "vertical_rate", "squawk", "emergency", "callsign", "geo_altitude", "heading",
    "on_ground", "category", "distance", "age", "messages"];
  const AIR_UNITS = {altitude: "ft", geo_altitude: "ft", ground_speed: "kt", track: "°", heading: "°", vertical_rate: "ft/min", distance: "km", age: "s"};
  const TR_UNITS = {delay: "s", mean_delay: "s", max_delay: "s", next_arrival: "s", speed: "m/s", age: "s", bearing: "°"};
  function httpAuthFields(conn, kinds) {
    const a = conn.auth || "none";
    const opts = [["none", "None (open data)"], ["basic", "User name and password"], ["bearer", "Bearer token"], ["header", "API key in a header"], ["query", "API key in the URL"]]
      .filter(([k]) => kinds.includes(k));
    return [field("Sign-in", sel("f-auth", a, opts, (v) => { for (const k of ["username", "password_ref", "token_ref", "header_name", "header_value_ref", "query_name", "query_value_ref"]) delete conn[k];
        if (v === "none") delete conn.auth; else conn.auth = v; if (v === "header") conn.header_name = "X-Api-Key"; if (v === "query") conn.query_name = "api_key"; render(); })),
      a === "basic" ? field("User name", inp("f-user", conn.username, (v) => { conn.username = v.trim(); }, {autocomplete: "off"})) : null,
      a === "basic" ? secretField("Password", "password", conn, "password_ref") : null,
      a === "bearer" ? secretField("Token", "token", conn, "token_ref") : null,
      a === "header" ? field("Header name", inp("f-hname", conn.header_name, (v) => { conn.header_name = v.trim(); }, {class: "mono"})) : null,
      a === "header" ? secretField("API key", "api-key", conn, "header_value_ref") : null,
      a === "query" ? field("Parameter name", inp("f-qname", conn.query_name, (v) => { conn.query_name = v.trim(); }, {class: "mono"})) : null,
      a === "query" ? secretField("API key", "api-key", conn, "query_value_ref") : null];
  }
  function feedTable(conn, withFormat) {
    const fs = conn.feeds || (conn.feeds = [{id: "feed-1", url: "https://"}]);
    const rows = fs.map((f, i) => h("tr", {},
      h("td", {}, inp(`fd-id-${i}`, f.id, (v) => { renameDevice(f.id, v); f.id = v.trim(); }, {"aria-label": `Feed ${i + 1} ID`, class: /^[a-z0-9][a-z0-9_-]{0,62}$/.test(f.id || "") ? "" : "invalid"})),
      h("td", {}, inp(`fd-url-${i}`, f.url, (v) => { f.url = v.trim(); }, {"aria-label": "URL", class: URL_OK(f.url) ? "mono" : "mono invalid", placeholder: "https://…"})),
      withFormat ? h("td", {}, h("div", {class: "inline"},
        sel(`fd-fmt-${i}`, f.siri_request ? `siri-${f.siri_request.type}` : f.format || "auto", [["auto", "Auto (by content)"], ["gtfs-rt", "GTFS Realtime"], ["siri", "SIRI by GET"],
          ["siri-vm", "SIRI request: VM"], ["siri-et", "SIRI request: ET"], ["siri-sm", "SIRI request: SM"], ["siri-sx", "SIRI request: SX"]], (v) => {
            delete f.siri_request; delete f.format;
            if (v.startsWith("siri-")) { f.format = "siri"; f.siri_request = {type: v.slice(5), requestor: "opcare"}; } else if (v !== "auto") f.format = v; render(); }),
        f.siri_request?.type === "sm" ? inp(`fd-stop-${i}`, f.siri_request.stop, (v) => { f.siri_request.stop = v.trim(); }, {placeholder: "stop ref", style: "width:110px;flex:none", class: f.siri_request.stop ? "" : "invalid"}) : null)) : null,
      h("td", {}, fs.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { fs.splice(i, 1); render(); }}, "Remove") : null)));
    return [h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Feed ID", "URL", ...(withFormat ? ["Format"] : []), ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-feed", onclick: () => { fs.push({id: `feed-${fs.length + 1}`, url: "https://"}); render(); }}, "Add feed")];
  }
  function datex2Connection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    return [h("fieldset", {}, h("legend", {}, "DATEX II feeds (a national access point or traffic centre)"), ...feedTable(conn, false),
        h("p", {class: "muted small"}, "One URL per publication: measured data, the measurement site table (names the sites), travel times, situations, VMS. v2.x and v3 are recognised; gzip is fine.")),
      h("fieldset", {}, h("legend", {}, "Access"), h("div", {class: "form-grid"}, ...httpAuthFields(conn, ["none", "basic", "bearer", "header"]),
        field("Poll every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 60000) / 1000), (v) => { acq.default_scan_ms = (v ?? 60) * 1000; }, {min: 1}), "Most publishers update once a minute."),
        field("Language of texts", inp("f-lang", conn.lang, (v) => { setOpt(conn, "lang", v.trim().toLowerCase() || undefined); }, {placeholder: "en", style: "width:80px"})),
        (conn.feeds || []).some((f) => /^https:/.test(f.url || "")) ? secretArea("Client certificate (PEM, if the access point asks for one)", "client-cert", conn.tls || (conn.tls = {}), "client_cert_ref") : null,
        conn.tls?.client_cert_ref || st.secrets["client-cert"] ? secretArea("Client key (PEM)", "client-key", conn.tls, "client_key_ref") : null),
        h("p", {class: "muted small"}, "Read-only: HTTP GET only, conditional (an unchanged publication answers 304). Situations become events when they start, change or end."))];
  }
  function transitConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    return [h("fieldset", {}, h("legend", {}, "Real-time feeds (GTFS Realtime or SIRI)"), ...feedTable(conn, true),
        h("p", {class: "muted small"}, "GTFS Realtime: one feed or three (vehicle positions, trip updates, alerts). SIRI: an endpoint per service, by GET (SIRI Lite) or by ServiceRequest.")),
      h("fieldset", {}, h("legend", {}, "Access"), h("div", {class: "form-grid"}, ...httpAuthFields(conn, ["none", "basic", "bearer", "header", "query"]),
        field("Poll every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 30000) / 1000), (v) => { acq.default_scan_ms = (v ?? 30) * 1000; }, {min: 1}), "Operators update every 15-30 s; some limit the request rate."),
        field("Language of alerts", inp("f-lang", conn.lang, (v) => { setOpt(conn, "lang", v.trim().toLowerCase() || undefined); }, {placeholder: "en", style: "width:80px"}))),
        h("p", {class: "muted small"}, "Read-only: GET, and for SIRI request/response a ServiceRequest — never a subscription. Service alerts become events."))];
  }
  function surveillanceConnection() {
    const conn = st.cfg.connection, udp = conn.input === "asterix";
    const ll = (obj, key, label) => h("div", {class: "inline"},
      inp(`f-${key}-lat`, obj[key]?.lat ?? "", (v) => { const n = parseFloat(v); if (isNaN(n)) delete obj[key]; else obj[key] = {...(obj[key] || {lon: 0}), lat: n}; }, {placeholder: "lat", "aria-label": `${label} latitude`, style: "width:110px"}),
      inp(`f-${key}-lon`, obj[key]?.lon ?? "", (v) => { const n = parseFloat(v); if (isNaN(n)) return; obj[key] = {...(obj[key] || {lat: 0}), lon: n}; }, {placeholder: "lon", "aria-label": `${label} longitude`, style: "width:110px"}));
    return [h("fieldset", {}, h("legend", {}, udp ? "ASTERIX over UDP (from a surveillance data distribution system)" : "ADS-B / Mode S receiver"), h("div", {class: "form-grid"},
      field("Data", sel("f-input", conn.input || "beast", [["beast", "Beast binary (TCP 30005)"], ["avr", "AVR raw (TCP 30002)"], ["sbs", "SBS-1 BaseStation (TCP 30003)"], ["asterix", "ASTERIX CAT021 / 048 / 062 (UDP)"]],
        (v) => { conn.input = v; delete conn.port; if (v === "asterix") { delete conn.host; conn.port = 8600; } else if (!conn.host) conn.host = ""; render(); })),
      ...(udp ? [field("UDP port", optNum("f-port", conn.port ?? 8600, (v) => { conn.port = v ?? 8600; }, {min: 1, max: 65535})),
          field("Multicast group (optional)", inp("f-mcast", conn.multicast_group, (v) => { setOpt(conn, "multicast_group", v.trim() || undefined); }, {placeholder: "239.1.2.3", class: "mono"})),
          field("Accept only from (optional)", inp("f-senders", (conn.senders || []).join(", "), (v) => { const l = v.split(/[ ,]+/).filter(Boolean); if (l.length) conn.senders = l; else delete conn.senders; }, {placeholder: "10.40.0.5", class: "mono"})),
          field("Radar position (CAT048 plots)", ll(conn, "radar", "Radar"), "To place radar plots (range and bearing) on the map.")]
        : [field("Receiver host", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.30.1.20", class: conn.host ? "" : "invalid"})),
          field("Port", optNum("f-port", conn.port ?? {beast: 30005, avr: 30002, sbs: 30003}[conn.input || "beast"], (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535}))]),
      field("Receiver position", ll(conn, "receiver", "Receiver"), "Enables single-message positions and distances; positions beyond the range are rejected."),
      field("Range (km)", optNum("f-range", conn.max_range_km ?? 500, (v) => { setOpt(conn, "max_range_km", v === 500 ? undefined : v); }, {min: 10, max: 2000})),
      field("Forget aircraft after (s)", optNum("f-age", conn.max_age_s ?? 60, (v) => { setOpt(conn, "max_age_s", v === 60 ? undefined : v); }, {min: 5})),
      field("Watch list (optional)", inp("f-watch", (conn.watch || []).join(", "), (v) => { const l = v.split(/[ ,]+/).filter(Boolean).map((x) => x.toUpperCase()); if (l.length) conn.watch = l; else delete conn.watch; },
        {placeholder: "MSR*, 4CA2B1", class: "mono"}), "Addresses or callsigns (* and ?): an event when one comes into or goes out of view.")),
      h("p", {class: "muted small"}, "Passive: the connector only receives — nothing is sent to the receiver, the network or the radio channel. Emergencies (7500, 7600, 7700) become critical events."))];
  }
  function trComplete(c) {
    const conn = c.connection, a = conn.auth || "none";
    if (c.type === "surveillance") return conn.input === "asterix" ? Boolean(conn.port) : Boolean(conn.host);
    const auth = (a !== "basic" || (conn.username && hasSecret(conn.password_ref, "password"))) && (a !== "bearer" || hasSecret(conn.token_ref, "token"))
      && (a !== "header" || (conn.header_name && hasSecret(conn.header_value_ref, "api-key"))) && (a !== "query" || (conn.query_name && hasSecret(conn.query_value_ref, "api-key")));
    return auth && (conn.feeds || []).length > 0 && conn.feeds.every((f) => /^[a-z0-9][a-z0-9_-]{0,62}$/.test(f.id || "") && URL_OK(f.url) && (f.siri_request?.type !== "sm" || f.siri_request.stop));
  }
  function trSecretTargets(conn, out) {
    const a = conn.auth || "none";
    if (a === "basic") out.push(["password", conn, "password_ref"]);
    if (a === "bearer") out.push(["token", conn, "token_ref"]);
    if (a === "header") out.push(["api-key", conn, "header_value_ref"]);
    if (a === "query") out.push(["api-key", conn, "query_value_ref"]);
    if (conn.tls) { out.push(["client-cert", conn.tls, "client_cert_ref"]); out.push(["client-key", conn.tls, "client_key_ref"]); }
    return out;
  }
  function trSummary(c) {
    const conn = c.connection, n = (conn.feeds || []).length;
    if (c.type === "datex2") return `DATEX II · ${n} feed(s) · every ${(c.acquisition.default_scan_ms || 60000) / 1000} s · GET only`;
    if (c.type === "transit") return `Transit · ${n} feed(s) (${[...new Set((conn.feeds || []).map((f) => f.siri_request ? `SIRI ${f.siri_request.type.toUpperCase()}` : f.format || "auto"))].join(", ")}) · every ${(c.acquisition.default_scan_ms || 30000) / 1000} s`;
    return conn.input === "asterix" ? `ASTERIX on udp/${conn.port || 8600}${conn.multicast_group ? ` (${conn.multicast_group})` : ""} · receive only`
      : `ADS-B receiver ${conn.host}:${conn.port || {beast: 30005, avr: 30002, sbs: 30003}[conn.input]} (${conn.input}) · receive only`;
  }
  function trDevicesSummary(c) {
    return c.type === "surveillance" ? "receiver" : (c.connection.feeds || []).map((f) => f.id).join(", ");
  }
  function trOkText(d) {
    const i = d.info || {}, t = st.cfg.type;
    if (t === "datex2") return `OK · ${i.publication} (DATEX II ${i.datex}) · ${i.creator || ""} · ${i.sites !== undefined ? `${i.sites} sites, ${i.values} values, ${i.errors} in error` : i.situations !== undefined ? `${i.situations} situations, ${i.active_records} active` : i.signs !== undefined ? `${i.signs} signs` : `${i.measurement_sites} measurement sites`}${i.points_found ? ` · ${i.points_found} tag(s) found` : ""}`;
    if (t === "transit") return `OK · ${i.format} · ${i.vehicles} vehicles, ${i.trips} trips, ${i.alerts} active alerts${i.age_s !== null && i.age_s !== undefined ? ` · ${i.age_s} s old` : ""}${i.points_found ? ` · ${i.points_found} tag(s) found` : ""}`;
    return i.records !== undefined ? `OK · ${i.records} ASTERIX records · ${i.aircraft} aircraft${i.sources ? ` (${i.sources})` : ""}`
      : `OK · ${i.messages} messages · ${i.aircraft} aircraft, ${i.with_position} with a position${i.crc_errors !== undefined ? ` · ${i.crc_errors} CRC errors` : ""}`;
  }
  function trUseDemo(d) { enUseDemo(d); }
  function trWhereCell(p, i) {
    const a = p.address, t = st.cfg.type, feeds = (st.cfg.connection.feeds || []).map((f) => [f.id, f.id]);
    const feedSel = () => sel(`p-feed-${i}`, a.feed || feeds[0]?.[0], feeds, (v) => { if (v === feeds[0]?.[0]) delete a.feed; else a.feed = v; });
    if (t === "datex2") {
      const kind = a.situation ? "situation" : a.vms_unit !== undefined ? "vms" : "site";
      return [h("td", {}, feedSel()), h("td", {class: "where"}, h("div", {class: "inline"},
        sel(`p-kind-${i}`, kind, [["site", "Site / location"], ["situation", "Situations"], ["vms", "Message sign"]], (v) => {
          for (const k of ["site", "index", "quantity", "aggregate", "situation", "record_type", "vms_unit", "vms", "field"]) delete a[k];
          if (v === "site") Object.assign(a, {site: "", quantity: "flow"}); else if (v === "situation") { a.situation = "active"; p.data_type = "int"; } else { a.vms_unit = ""; a.field = "text"; p.data_type = "string"; } render(); }),
        ...(kind === "site" ? [inp(`p-site-${i}`, a.site, (v) => { a.site = v.trim(); }, {placeholder: "site / location id", class: a.site ? "mono" : "mono invalid", "aria-label": "Site"}),
            inp(`p-q-${i}`, a.quantity, (v) => { setOpt(a, "quantity", v.trim() || undefined); }, {placeholder: "flow, speed, occupancy…", style: "width:120px;flex:none", "aria-label": "Quantity"}),
            optNum(`p-idx-${i}`, a.index, (v) => { setOpt(a, "index", v); }, {placeholder: "index", min: 0, style: "width:70px;flex:none", "aria-label": "Index", title: "one lane / vehicle class (empty: all of the site's values combined)"})]
          : kind === "situation" ? [sel(`p-sit-${i}`, a.situation, [["active", "active records"], ["count", "all records"], ["max_severity", "highest severity (0-4)"]], (v) => { a.situation = v; }),
            inp(`p-rt-${i}`, a.record_type, (v) => { setOpt(a, "record_type", v.trim() || undefined); }, {placeholder: "any type (Accident, MaintenanceWorks…)", "aria-label": "Record type"})]
          : [inp(`p-vms-${i}`, a.vms_unit, (v) => { a.vms_unit = v.trim(); }, {placeholder: "VMS unit id", class: a.vms_unit ? "mono" : "mono invalid", "aria-label": "VMS unit"}),
            sel(`p-vf-${i}`, a.field || "text", [["text", "text"], ["working", "working"]], (v) => { a.field = v; p.data_type = v === "text" ? "string" : "bool"; render(); })])))];
    }
    if (t === "transit") {
      const kind = ["vehicle", "trip", "route", "stop"].find((k) => a[k] !== undefined) || (a.alerts ? "alerts" : "summary");
      return [h("td", {}, feedSel()), h("td", {class: "where"}, h("div", {class: "inline"},
        sel(`p-kind-${i}`, kind, [["vehicle", "Vehicle"], ["trip", "Trip"], ["route", "Route"], ["stop", "Stop"], ["alerts", "Alerts"], ["summary", "Feed"]], (v) => {
          for (const k of ["vehicle", "trip", "route", "stop", "alerts", "summary", "field", "at_stop"]) delete a[k];
          if (v === "alerts") a.alerts = "active"; else if (v === "summary") a.summary = "vehicles"; else { a[v] = ""; a.field = TRANSIT_FIELDS[v][0]; }
          p.data_type = "float"; render(); }),
        ...(kind in TRANSIT_FIELDS ? [inp(`p-id-${i}`, a[kind], (v) => { a[kind] = v.trim(); }, {placeholder: `${kind} id`, class: a[kind] ? "mono" : "mono invalid", "aria-label": `${kind} id`}),
            kind === "trip" ? inp(`p-stop-${i}`, a.stop, (v) => { setOpt(a, "stop", v.trim() || undefined); }, {placeholder: "at stop (opt.)", style: "width:110px;flex:none"}) : null,
            kind === "stop" ? inp(`p-route-${i}`, a.route, (v) => { setOpt(a, "route", v.trim() || undefined); }, {placeholder: "route (opt.)", style: "width:100px;flex:none"}) : null,
            sel(`p-f-${i}`, a.field, TRANSIT_FIELDS[kind].map((f) => [f, f.replace(/_/g, " ")]), (v) => { a.field = v; if (TR_UNITS[v]) p.unit = TR_UNITS[v]; p.data_type = ["status", "stop", "route", "trip", "occupancy", "label", "vehicle", "next_route", "next_trip"].includes(v) ? "string" : "float"; render(); })]
          : kind === "alerts" ? [sel(`p-al-${i}`, a.alerts, [["active", "active"], ["count", "all"]], (v) => { a.alerts = v; }),
            inp(`p-alr-${i}`, a.route, (v) => { setOpt(a, "route", v.trim() || undefined); }, {placeholder: "route (opt.)", style: "width:100px;flex:none"})]
          : [sel(`p-sum-${i}`, a.summary, [["vehicles", "vehicles"], ["trips", "trips"], ["alerts", "alerts"], ["entities", "entities"], ["age", "age (s)"]], (v) => { a.summary = v; })])))];
    }
    const kind = a.aircraft !== undefined ? "aircraft" : a.callsign !== undefined ? "callsign" : a.track !== undefined ? "track" : "summary";
    return [h("td", {class: "where"}, h("div", {class: "inline"},
      sel(`p-kind-${i}`, kind, [["aircraft", "Aircraft (address)"], ["callsign", "Flight (callsign)"], ["track", "System track"], ["summary", "Receiver"]], (v) => {
        for (const k of ["aircraft", "callsign", "track", "summary", "field"]) delete a[k];
        if (v === "summary") a.summary = "aircraft"; else { a[v] = ""; a.field = "altitude"; p.unit = "ft"; } p.data_type = "float"; render(); }),
      ...(kind === "summary" ? [sel(`p-sum-${i}`, a.summary, [["aircraft", "aircraft in view"], ["positions", "with a position"], ["messages_per_s", "messages / s"], ["max_range_km", "range (km)"], ["emergencies", "emergencies"], ["messages", "messages"]], (v) => { a.summary = v; })]
        : [inp(`p-id-${i}`, a[kind], (v) => { a[kind] = kind === "track" ? v.trim() : v.trim().toUpperCase(); }, {placeholder: kind === "aircraft" ? "4CA2B1" : kind === "callsign" ? "MSR777" : "25/100/4003",
            class: (kind === "aircraft" ? /^[0-9A-Fa-f]{6}$/ : kind === "callsign" ? /^[A-Za-z0-9]{1,8}$/ : /^\d{1,3}\/\d{1,3}\/\d{1,5}$/).test(a[kind] || "") ? "mono" : "mono invalid", "aria-label": kind}),
          sel(`p-f-${i}`, a.field, AIR_FIELDS.map((f) => [f, f.replace(/_/g, " ")]), (v) => { a.field = v; if (AIR_UNITS[v]) p.unit = AIR_UNITS[v]; else delete p.unit;
            p.data_type = ["squawk", "emergency", "callsign", "category"].includes(v) ? "string" : v === "on_ground" ? "bool" : "float"; render(); })])))];
  }
  function trBlankPoint() {
    const c = st.cfg, t = c.type;
    if (t === "datex2") return {address: {site: "", quantity: "flow"}, data_type: "float", unit: "veh/h"};
    if (t === "transit") return {address: {route: "", field: "mean_delay"}, data_type: "float", unit: "s"};
    return {address: {aircraft: "", field: "altitude"}, data_type: "float", unit: "ft"};
  }
  function step3tr() {
    const c = st.cfg, t = c.type, canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...trWhereCell(p, i), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const help = t === "datex2" ? "Browse reads the feeds: sites (named from a site table among the feeds) with flow, speed, occupancy and travel times per lane, situation counters and signs."
      : t === "transit" ? "Browse reads the feeds: routes (vehicles in service, delays), vehicles, stops (next arrival) and trips."
      : "Browse lists the aircraft in view now and the receiver's counters. Follow an aircraft by its address (stays the same) or its callsign (one flight).";
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...trBlankPoint()}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }},
        st.browse?.busy ? "Reading…" : t === "surveillance" ? "Aircraft in view" : "Browse feeds"),
      h("span", {class: "muted small"}, help));
    const head = t === "surveillance" ? ["Tag ID", "Aircraft · value"] : ["Tag ID", "Feed", t === "datex2" ? "Site · quantity · index" : "Vehicle / trip / route / stop · value"];
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable([...head, "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows,
        [...(t === "surveillance" ? [220, 600] : [200, 110, 500]), 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addTrFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const base = t === "surveillance" ? (a.summary ? `receiver-${a.summary}` : `${a.aircraft || a.callsign || a.track}-${a.field}`)
      : t === "transit" ? [a.feed, a.vehicle || a.trip || a.route || a.stop, a.alerts ? `alerts-${a.alerts}` : null, a.summary ? `feed-${a.summary}` : null, a.field].filter(Boolean).join("-")
      : [a.feed, a.site, a.vms_unit, a.situation ? `situations-${a.situation}` : null, a.record_type, a.quantity, a.index !== undefined ? `i${a.index}` : null, a.field].filter(Boolean).join("-");
    p.tag_id = uniqueTag(base.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "value");
    p.data_type = item.data_type || "float";
    if (item.info?.unit) p.unit = item.info.unit;
  }

  // ---------------- step 2 and 3: data centres & telecom — Redfish, IPMI, Prometheus / OpenMetrics, NETCONF (spec 15.51–15.54)
  const DC_TYPES = new Set(["redfish", "ipmi", "prometheus", "netconf"]);
  const PROM_NAME = /^[a-zA-Z_:][a-zA-Z0-9_:]*$/;
  const NC_PATH = /^\/[A-Za-z_][A-Za-z0-9_.-]*:[A-Za-z_]\S*$/;
  const RF_SUMMARY = [["system_health", "system health"], ["rollup_health", "health (rollup)"], ["chassis_health", "chassis health"], ["power_state", "power state"],
    ["power_watts", "power draw (W)"], ["power_capacity_watts", "power capacity (W)"], ["model", "model"], ["serial", "serial number"], ["bios_version", "BIOS version"],
    ["firmware_version", "BMC firmware"], ["manager_health", "BMC health"], ["log_entries", "log entries"]];
  const IPMI_CHASSIS = ["power_on", "power_overload", "power_interlock", "power_fault", "power_control_fault", "restore_policy", "last_power_event", "intrusion",
    "front_panel_lockout", "drive_fault", "cooling_fault"];
  const IPMI_SUMMARY = [["power_watts", "DCMI power (W)"], ["sel_entries", "SEL entries"], ["sel_free_bytes", "SEL free bytes"], ["sdr_records", "SDR records"],
    ["firmware", "firmware"], ["manufacturer_id", "manufacturer id"], ["product_id", "product id"]];
  const dcDevKey = (t) => t === "prometheus" ? "targets" : "devices";
  function dcCredentials(conn, kinds) {
    return [field("User name", inp("f-user", conn.username, (v) => { setOpt(conn, "username", v.trim() || undefined); }, {autocomplete: "off", placeholder: "a read-only account"})),
      ...(kinds.includes("key") && conn.private_key_ref !== undefined && !conn.password_ref
        ? [secretArea("Private key (OpenSSH or PEM)", "ssh-key", conn, "private_key_ref")]
        : [secretField("Password", "password", conn, "password_ref")]),
      kinds.includes("key") ? field("Sign in with", sel("f-sshauth", conn.private_key_ref !== undefined && !conn.password_ref ? "key" : "password", [["password", "Password"], ["key", "SSH key"]],
        (v) => { delete conn.password_ref; delete conn.private_key_ref; if (v === "key") conn.private_key_ref = ""; render(); })) : null];
  }
  function dcDeviceTable(conn, t) {
    const key = dcDevKey(t), ds = conn[key] || (conn[key] = [t === "prometheus" ? {id: "exporter-1", url: "http://"} : t === "redfish" ? {id: "server-1", url: "https://"} : {id: t === "ipmi" ? "server-1" : "router-1", host: ""}]);
    const cols = t === "prometheus" ? ["Target ID", "Metrics URL", "Name", ""] : t === "redfish" ? ["Device ID", "BMC URL", "Name", ""]
      : t === "ipmi" ? ["Device ID", "BMC address", "Port", "Name", ""] : ["Device ID", "Host", "Port", "Name", "Host key (SHA256, optional)", ""];
    const idRe = t === "prometheus" ? /^[a-z0-9][a-z0-9_-]{0,62}$/ : /^[a-z0-9][a-z0-9-]{0,62}$/;
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v.trim(); }, {"aria-label": `Device ${i + 1} ID`, class: idRe.test(d.id || "") ? "" : "invalid"})),
      ...(t === "prometheus" || t === "redfish"
        ? [h("td", {}, inp(`d-url-${i}`, d.url, (v) => { d.url = v.trim(); }, {"aria-label": "URL", class: (t === "redfish" ? /^https?:\/\/[^\s/?#]+\/?$/.test(d.url || "") : URL_OK(d.url)) ? "mono" : "mono invalid",
            placeholder: t === "redfish" ? "https://10.40.7.11" : "http://10.40.8.7:9100/metrics"}))]
        : [h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {"aria-label": "Host", class: d.host ? "mono" : "mono invalid", placeholder: "10.40.1.7"})),
          h("td", {}, optNum(`d-port-${i}`, d.port, (v) => { setOpt(d, "port", v); }, {min: 1, max: 65535, placeholder: t === "ipmi" ? "623" : "830", style: "width:80px"}))]),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { setOpt(d, "name", v || undefined); }, {"aria-label": "Name", placeholder: "optional"})),
      t === "netconf" ? h("td", {}, inp(`d-hk-${i}`, d.host_key_fingerprint, (v) => { setOpt(d, "host_key_fingerprint", v.trim() || undefined); },
        {class: !d.host_key_fingerprint || /^SHA256:[A-Za-z0-9+/]{43}=?$/.test(d.host_key_fingerprint) ? "mono" : "mono invalid", placeholder: "SHA256:… (pin it)"})) : null,
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    return [h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, cols.map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => {
        const n = ds.length + 1;
        ds.push(t === "prometheus" ? {id: `exporter-${n}`, url: "http://"} : t === "redfish" ? {id: `server-${n}`, url: "https://"} : {id: `${t === "ipmi" ? "server" : "router"}-${n}`, host: ""}); render(); }},
        t === "prometheus" ? "Add target" : "Add device")];
  }
  function redfishConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tls = conn.tls || (conn.tls = {});
    return [h("fieldset", {}, h("legend", {}, "Server management controllers (BMCs)"), ...dcDeviceTable(conn, "redfish"),
        h("p", {class: "muted small"}, "One source can read a whole row of servers. The BMC's Redfish service: iDRAC, iLO, XClarity, OpenBMC and others.")),
      h("fieldset", {}, h("legend", {}, "Access"), h("div", {class: "form-grid"}, ...dcCredentials(conn, []),
        field("Authentication", sel("f-auth", conn.auth || "session", [["session", "Redfish session (recommended)"], ["basic", "Basic, on every request"]], (v) => { if (v === "session") delete conn.auth; else conn.auth = v; })),
        field("Read every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 30000) / 1000), (v) => { acq.default_scan_ms = (v ?? 30) * 1000; }, {min: 5})),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(tls.insecure_skip_verify),
          onchange: (e) => { setOpt(tls, "insecure_skip_verify", e.target.checked || undefined); render(); }}), " accept the BMCs' self-signed certificates"),
          "Better: give the CA that signed the BMC certificates below."),
        tls.insecure_skip_verify ? null : secretArea("BMC CA certificate (PEM, optional)", "ca-cert", tls, "ca_cert_ref"),
        field("Events", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-logs", checked: conn.log_events !== false,
          onchange: (e) => { setOpt(conn, "log_events", e.target.checked ? undefined : false); }}), " new log (SEL) entries and health changes become events"))),
        h("p", {class: "muted small"}, "Read-only: GET only, plus the Redfish session login and logout. No power actions, no settings."))];
  }
  function ipmiConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    return [h("fieldset", {}, h("legend", {}, "BMCs (IPMI 2.0 over LAN, UDP 623)"), ...dcDeviceTable(conn, "ipmi")),
      h("fieldset", {}, h("legend", {}, "Access"), h("div", {class: "form-grid"}, ...dcCredentials(conn, []),
        field("Privilege", sel("f-priv", conn.privilege || "user", [["user", "User (enough to read sensors)"], ["operator", "Operator"]], (v) => { if (v === "user") delete conn.privilege; else conn.privilege = v; })),
        field("Cipher suite", sel("f-suite", conn.cipher_suite ?? "", [["", "17 (SHA-256), else 3 (SHA-1)"], [17, "17 only"], [3, "3 only"]], (v) => { if (v === "") delete conn.cipher_suite; else conn.cipher_suite = Number(v); })),
        secretField("BMC key KG (optional)", "kg", conn, "kg_ref", "Only if the BMC has a key set besides the password.", true),
        field("Read every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 10000) / 1000), (v) => { acq.default_scan_ms = (v ?? 10) * 1000; }, {min: 1})),
        field("Events", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-sel", checked: conn.sel_events !== false,
          onchange: (e) => { setOpt(conn, "sel_events", e.target.checked ? undefined : false); }}), " new SEL entries become events"))),
        h("p", {class: "muted small"}, "Read-only: only Get and Reserve commands — never chassis control, Set or Clear SEL."))];
  }
  function prometheusConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    return [h("fieldset", {}, h("legend", {}, "Exporters (metrics endpoints)"), ...dcDeviceTable(conn, "prometheus"),
        h("p", {class: "muted small"}, "node_exporter, SNMP / Redfish / IPMI / UPS exporters, DCIM and cooling systems, or a Prometheus server's /federate. Text 0.0.4 and OpenMetrics.")),
      h("fieldset", {}, h("legend", {}, "Access"), h("div", {class: "form-grid"}, ...httpAuthFields(conn, ["none", "basic", "bearer", "header"]),
        field("Scrape every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 15000) / 1000), (v) => { acq.default_scan_ms = (v ?? 15) * 1000; }, {min: 1}))),
        h("p", {class: "muted small"}, "Read-only: HTTP GET of the metrics path only."))];
  }
  function netconfConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    return [h("fieldset", {}, h("legend", {}, "Devices (NETCONF over SSH, port 830)"), ...dcDeviceTable(conn, "netconf"),
        h("p", {class: "muted small"}, "Routers, switches, optical and telecom equipment with YANG models (IETF, OpenConfig, vendor). The host key shown by Test can be pinned.")),
      h("fieldset", {}, h("legend", {}, "Access"), h("div", {class: "form-grid"}, ...dcCredentials(conn, ["key"]),
        field("Read every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 30000) / 1000), (v) => { acq.default_scan_ms = (v ?? 30) * 1000; }, {min: 1})),
        field("Notifications", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-notif", checked: Boolean(conn.notifications),
          onchange: (e) => { setOpt(conn, "notifications", e.target.checked || undefined); }}), " subscribe (RFC 5277): notifications become events"))),
        h("p", {class: "muted small"}, "Read-only: get, get-config and the subscription — never edit-config, commit or lock."))];
  }
  function dcComplete(c) {
    const conn = c.connection, t = c.type, ds = conn[dcDevKey(t)] || [];
    if (!ds.length) return false;
    if (t === "prometheus") {
      const a = conn.auth || "none";
      return ds.every((d) => /^[a-z0-9][a-z0-9_-]{0,62}$/.test(d.id || "") && URL_OK(d.url)) && (a !== "basic" || (conn.username && hasSecret(conn.password_ref, "password")))
        && (a !== "bearer" || hasSecret(conn.token_ref, "token")) && (a !== "header" || (conn.header_name && hasSecret(conn.header_value_ref, "api-key")));
    }
    const cred = conn.username && (hasSecret(conn.password_ref, "password") || (t === "netconf" && hasSecret(conn.private_key_ref, "ssh-key")));
    return cred && ds.every((d) => /^[a-z0-9][a-z0-9-]{0,62}$/.test(d.id || "") && (t === "redfish" ? /^https?:\/\/[^\s/?#]+\/?$/.test(d.url || "") : Boolean(d.host)));
  }
  function dcSecretTargets(conn, out) {
    const t = st.cfg.type;
    if (t === "prometheus") return trSecretTargets(conn, out);
    if (conn.private_key_ref !== undefined && !conn.password_ref) out.push(["ssh-key", conn, "private_key_ref"]);
    else out.push(["password", conn, "password_ref"]);
    if (t === "ipmi" && (conn.kg_ref || st.secrets.kg)) out.push(["kg", conn, "kg_ref"]);
    if (t === "redfish" && conn.tls && !conn.tls.insecure_skip_verify && (conn.tls.ca_cert_ref || st.secrets["ca-cert"])) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
    return out;
  }
  function dcSummary(c) {
    const conn = c.connection, t = c.type, n = (conn[dcDevKey(t)] || []).length, every = `every ${(c.acquisition.default_scan_ms || {redfish: 30000, ipmi: 10000, prometheus: 15000, netconf: 30000}[t]) / 1000} s`;
    if (t === "redfish") return `Redfish · ${n} BMC(s) · ${conn.auth === "basic" ? "basic auth" : "sessions"} · ${every} · GET only`;
    if (t === "ipmi") return `IPMI 2.0 · ${n} BMC(s) · ${conn.privilege || "user"} privilege · ${every} · read commands only`;
    if (t === "prometheus") return `Prometheus · ${n} target(s) · scrape ${every} · GET only`;
    return `NETCONF · ${n} device(s) · ${every}${conn.notifications ? " · notifications" : ""} · get / get-config only`;
  }
  function dcDevicesSummary(c) {
    return (c.connection[dcDevKey(c.type)] || []).map((d) => d.id).join(", ");
  }
  function dcOkText(d) {
    const i = d.info || {}, t = st.cfg.type, pf = i.points_found ? ` · ${i.points_found} tag(s) found` : "";
    if (t === "redfish") return `OK · Redfish ${i.redfish}${i.vendor ? ` · ${i.vendor}` : ""}${i.model ? ` · ${i.model}` : ""} · ${i.sensors} sensors · power ${i.power_state || "?"} · health ${i.health || "?"}${pf}`;
    if (t === "ipmi") return `OK · IPMI ${i.ipmi} · firmware ${i.firmware} · cipher suite ${i.cipher_suite} · ${i.sdr_records} SDRs · power ${i.power}${pf}`;
    if (t === "prometheus") return `OK · ${i.format} · ${i.families} families, ${i.series} series (${i.size_kb} KB)${pf}`;
    return `OK · NETCONF ${i.netconf} · session ${i.session_id} · ${i.modules} modules${i.notifications ? " · notifications" : ""} · host key ${i.host_key}${pf}`;
  }
  function dcWhereCell(p, i) {
    const a = p.address, t = st.cfg.type, conn = st.cfg.connection, ds = (conn[dcDevKey(t)] || []).map((d) => [d.id, d.id]);
    if (t === "prometheus") {
      const tSel = sel(`p-target-${i}`, a.target || ds[0]?.[0], ds, (v) => { if (v === ds[0]?.[0]) delete a.target; else a.target = v; });
      const isSum = a.summary !== undefined;
      const labels = Object.entries(a.labels || {}).map(([k, v]) => `${k}=${v}`).join(", ");
      return [h("td", {}, tSel), h("td", {class: "where"}, h("div", {class: "inline"},
        sel(`p-kind-${i}`, isSum ? "summary" : "metric", [["metric", "Metric"], ["summary", "Scrape"]], (v) => {
          for (const k of ["metric", "labels", "aggregate", "rate", "quantile", "summary"]) delete a[k];
          if (v === "summary") { a.summary = "up"; p.data_type = "int"; } else a.metric = ""; render(); }),
        ...(isSum ? [sel(`p-sum-${i}`, a.summary, [["up", "up"], ["series", "series"], ["families", "families"], ["bytes", "bytes"], ["scrape_duration_s", "duration (s)"], ["age_s", "age (s)"]], (v) => { a.summary = v; })]
          : [inp(`p-metric-${i}`, a.metric, (v) => { a.metric = v.trim(); }, {placeholder: "metric name", class: PROM_NAME.test(a.metric || "") ? "mono" : "mono invalid", "aria-label": "Metric"}),
            inp(`p-labels-${i}`, labels, (v) => { const o = {}; v.split(",").map((x) => x.trim()).filter(Boolean).forEach((x) => { const [k, ...r] = x.split("="); if (k && r.length) o[k.trim()] = r.join("=").trim().replace(/^"|"$/g, ""); });
              if (Object.keys(o).length) a.labels = o; else delete a.labels; }, {placeholder: "label=value, …", class: "mono", style: "width:170px;flex:none", "aria-label": "Labels"}),
            sel(`p-agg-${i}`, a.aggregate || "", [["", "one series"], ["sum", "sum"], ["mean", "mean"], ["min", "min"], ["max", "max"], ["count", "count"]], (v) => { setOpt(a, "aggregate", v || undefined); }),
            h("label", {class: "check small", title: "per-second rate of a counter"}, h("input", {type: "checkbox", checked: Boolean(a.rate), onchange: (e) => { setOpt(a, "rate", e.target.checked || undefined); if (e.target.checked) delete a.quantile; render(); }}), " rate"),
            a.rate ? null : optNum(`p-q-${i}`, a.quantile, (v) => { setOpt(a, "quantile", v); }, {placeholder: "quantile", min: 0.001, max: 1, step: 0.01, style: "width:80px;flex:none", title: "0.5, 0.9, 0.99 … (histograms and summaries)"})])))];
    }
    const dSel = sel(`p-dev-${i}`, a.device, ds, (v) => { a.device = v; });
    if (t === "netconf") {
      return [h("td", {}, dSel), h("td", {class: "where"}, h("div", {class: "inline"},
        inp(`p-path-${i}`, a.path, (v) => { a.path = v.trim(); }, {placeholder: "/ietf-interfaces:interfaces/interface[name='ge-0/0/0']/statistics/in-octets", class: NC_PATH.test(a.path || "") ? "mono" : "mono invalid", "aria-label": "YANG path"}),
        sel(`p-ds-${i}`, a.datastore || "operational", [["operational", "state (get)"], ["running", "running config"]], (v) => { if (v === "operational") delete a.datastore; else a.datastore = v; }),
        sel(`p-agg-${i}`, a.aggregate || "", [["", "one node"], ["sum", "sum"], ["mean", "mean"], ["min", "min"], ["max", "max"], ["count", "count"]], (v) => { setOpt(a, "aggregate", v || undefined); if (v === "count") delete a.rate; render(); }),
        a.aggregate === "count" ? null : h("label", {class: "check small", title: "per-second rate of a counter"}, h("input", {type: "checkbox", checked: Boolean(a.rate), onchange: (e) => { setOpt(a, "rate", e.target.checked || undefined); }}), " rate")))];
    }
    const kind = a.sensor !== undefined ? "sensor" : a.sensor_number !== undefined ? "number" : a.summary !== undefined ? "summary" : a.chassis !== undefined ? "chassis" : "resource";
    const kinds = t === "redfish" ? [["sensor", "Sensor"], ["summary", "System / BMC"], ["resource", "Any property"]] : [["sensor", "Sensor"], ["number", "Sensor number"], ["chassis", "Chassis"], ["summary", "BMC"]];
    const setKind = (v) => {
      for (const k of ["sensor", "sensor_number", "field", "summary", "chassis", "resource", "pointer", "system"]) delete a[k];
      if (v === "sensor") { a.sensor = ""; p.data_type = "float"; } else if (v === "number") { a.sensor_number = 1; p.data_type = "float"; }
      else if (v === "summary") { a.summary = t === "redfish" ? "rollup_health" : "power_watts"; p.data_type = t === "redfish" ? "string" : "float"; }
      else if (v === "chassis") { a.chassis = "power_on"; p.data_type = "bool"; } else { a.resource = "/redfish/v1/Systems/"; a.pointer = "/PowerState"; p.data_type = "string"; }
      render();
    };
    const fields = t === "redfish" ? [["reading", "reading"], ["health", "health"], ["state", "state"], ["upper_warning", "upper warning"], ["upper_critical", "upper critical"],
      ["lower_warning", "lower warning"], ["lower_critical", "lower critical"]] : [["reading", "reading"], ["state", "threshold state"], ["status", "status 0-3"]];
    const fieldSel = sel(`p-f-${i}`, a.field || "reading", fields, (v) => { if (v === "reading") delete a.field; else a.field = v; p.data_type = ["health", "state"].includes(v) ? "string" : v === "status" ? "int" : "float"; render(); });
    return [h("td", {}, dSel), h("td", {class: "where"}, h("div", {class: "inline"}, sel(`p-kind-${i}`, kind, kinds, setKind),
      ...(kind === "sensor" ? [inp(`p-sensor-${i}`, a.sensor, (v) => { a.sensor = v; }, {placeholder: t === "redfish" ? "CPU1 Temp" : "SDR name, e.g. Fan3", class: a.sensor ? "" : "invalid", "aria-label": "Sensor"}), fieldSel]
        : kind === "number" ? [optNum(`p-num-${i}`, a.sensor_number, (v) => { a.sensor_number = v ?? 0; }, {min: 0, max: 255, style: "width:80px;flex:none", "aria-label": "Sensor number"}), fieldSel]
        : kind === "chassis" ? [sel(`p-ch-${i}`, a.chassis, IPMI_CHASSIS.map((k) => [k, k.replace(/_/g, " ")]), (v) => { a.chassis = v; p.data_type = ["restore_policy"].includes(v) ? "string" : v === "last_power_event" ? "int" : "bool"; render(); })]
        : kind === "summary" ? [sel(`p-sum-${i}`, a.summary, t === "redfish" ? RF_SUMMARY : IPMI_SUMMARY, (v) => { a.summary = v; p.data_type = /watts|entries|bytes|records|_id$/.test(v) ? "float" : "string"; render(); })]
        : [inp(`p-res-${i}`, a.resource, (v) => { a.resource = v.trim(); }, {class: /^\/redfish\/v1(\/\S*)?$/.test(a.resource || "") ? "mono" : "mono invalid", "aria-label": "Resource"}),
          inp(`p-ptr-${i}`, a.pointer, (v) => { a.pointer = v.trim(); }, {class: "mono", style: "width:150px;flex:none", placeholder: "/Status/Health", "aria-label": "JSON pointer"})])))];
  }
  function dcBlankPoint() {
    const t = st.cfg.type, ds = st.cfg.connection[dcDevKey(t)] || [];
    if (t === "prometheus") return {address: {metric: ""}, data_type: "float"};
    if (t === "netconf") return {address: {device: ds[0]?.id || "", path: ""}, data_type: "float"};
    return {address: {device: ds[0]?.id || "", sensor: ""}, data_type: "float"};
  }
  function step3dc() {
    const c = st.cfg, t = c.type, canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...dcWhereCell(p, i), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const help = {redfish: "Browse lists each BMC's summaries and chassis, then the chassis' sensors (temperatures, fans, voltages, power supplies) with their health.",
      ipmi: "Browse reads the BMC's SDR repository: sensors with readings and thresholds, chassis status and the DCMI power reading.",
      prometheus: "Browse scrapes the exporter: metric families, then series by label — counters also as rates, histograms as p50 / p90 / p99.",
      netconf: "Browse reads the device's data: modules, then containers, list entries by key and leaves — counters also as rates."}[t];
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...dcBlankPoint()}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse"),
      h("span", {class: "muted small"}, help));
    const where = {redfish: "Sensor / summary", ipmi: "Sensor / chassis", prometheus: "Metric · labels · aggregate", netconf: "YANG path · datastore"}[t];
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", t === "prometheus" ? "Target" : "Device", where, "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows,
        [200, 110, t === "netconf" || t === "prometheus" ? 620 : 480, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addDcFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const base = t === "prometheus" ? [a.target, a.metric || (a.summary ? `scrape-${a.summary}` : ""), ...Object.values(a.labels || {}), a.rate ? "rate" : null, a.quantile ? `p${Math.round(a.quantile * 100)}` : null]
      : t === "netconf" ? [a.device, ...String(a.path || "").split("/").slice(-3).map((x) => x.replace(/^[^:]*:/, "").replace(/\[[^=]*='?([^'\]]*)'?\]/g, "-$1")), a.rate ? "rate" : null]
      : [a.device, a.sensor ?? (a.sensor_number !== undefined ? `sensor-${a.sensor_number}` : null), a.summary, a.chassis ? `chassis-${a.chassis}` : null, a.field && a.field !== "reading" ? a.field : null];
    p.tag_id = uniqueTag(base.filter(Boolean).join("-").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80) || "value");
    p.data_type = item.data_type || "float";
    const unit = item.info?.unit;
    if (unit) p.unit = unit;
    if (t === "netconf" && a.rate && !p.unit && /octets/.test(a.path || "")) p.unit = "B/s";
  }

  // ---------------- step 2 and 3: video & imaging — SRT, GigE Vision, DICOM, WebRTC / WHEP (spec 15.55–15.58)
  const VI_TYPES = new Set(["srt", "gigevision", "dicom", "webrtc"]);
  const VI_KEY = {srt: "streams", gigevision: "cameras", dicom: "nodes", webrtc: "endpoints"};
  const VI_ADDR = {srt: "stream", gigevision: "camera", dicom: "node", webrtc: "endpoint"};
  const VI_ID = /^[a-z0-9][a-z0-9-]{0,62}$/;
  const AE_OK = (s) => /^[ -[\]-~]{0,15}[!-[\]-~]$/.test(s || "");
  const SRT_METRICS = [["online", "online"], ["bitrate_kbps", "bitrate (kbit/s)"], ["loss_pct", "packet loss (%)"], ["packets_lost", "packets lost"],
    ["packets_dropped", "packets dropped"], ["packets_retransmitted", "packets retransmitted"], ["packets_received", "packets received"], ["rtt_ms", "round trip (ms)"],
    ["latency_ms", "latency (ms)"], ["codec", "video codec"], ["resolution", "resolution"], ["width", "width"], ["height", "height"], ["fps", "frames / s"],
    ["audio_codec", "audio codec"], ["programs", "programmes"], ["cc_errors", "TS continuity errors"], ["encrypted", "encrypted"], ["peer_version", "peer SRT version"],
    ["stream_id", "stream id"], ["uptime_s", "connected for (s)"]];
  const GIGE_INFO = [["online", "online"], ["control", "control (free / controlled / exclusive)"], ["controller_ip", "controlling application"], ["serial", "serial number"],
    ["model", "model"], ["manufacturer", "manufacturer"], ["device_version", "firmware"], ["user_name", "user name"], ["mac", "MAC"], ["ip", "IP address"],
    ["spec_version", "GigE Vision version"], ["heartbeat_timeout_ms", "heartbeat timeout (ms)"], ["stream_destination", "stream destination"],
    ["stream_packet_size", "stream packet size"], ["xml_url", "GenICam file"]];
  const GIGE_STREAM = [["streaming", "streaming"], ["fps", "frames / s"], ["frames", "frames"], ["frames_incomplete", "incomplete frames"], ["frames_skipped", "skipped frames"],
    ["packets_lost", "packets lost"], ["bandwidth_mbps", "bandwidth (Mbit/s)"], ["width", "width"], ["height", "height"], ["pixel_format", "pixel format"], ["payload_type", "payload type"]];
  const DICOM_RX = [["images", "images"], ["studies", "studies"], ["series", "series"], ["images_today", "images today"], ["studies_today", "studies today"],
    ["bytes", "bytes"], ["images_per_min", "images / min"], ["last_age_s", "seconds since the last image"], ["associations", "associations"], ["rejected", "refused callers"]];
  const DICOM_MATCH = ["Modality", "ModalitiesInStudy", "StudyDate", "StudyTime", "SeriesDate", "StationName", "InstitutionName", "StudyDescription", "SeriesDescription",
    "BodyPartExamined", "ScheduledStationAETitle", "ScheduledProcedureStepStartDate", "ScheduledProcedureStepStartTime", "ScheduledProcedureStepStatus",
    "ScheduledStationName", "ScheduledProcedureStepDescription"];
  const WEBRTC_METRICS = [["online", "online"], ["receiving", "receiving media"], ["resolution", "resolution"], ["video_codec", "video codec"], ["video_fps", "frames / s"],
    ["video_bitrate_kbps", "video bitrate (kbit/s)"], ["video_loss_pct", "video loss (%)"], ["video_packets_lost", "video packets lost"], ["video_jitter_ms", "video jitter (ms)"],
    ["video_freezes", "video freezes"], ["video_width", "width"], ["video_height", "height"], ["audio_codec", "audio codec"], ["audio_bitrate_kbps", "audio bitrate (kbit/s)"],
    ["audio_loss_pct", "audio loss (%)"], ["audio_packets_lost", "audio packets lost"], ["audio_jitter_ms", "audio jitter (ms)"], ["connect_ms", "time to first media (ms)"],
    ["ice_ms", "time to ICE (ms)"], ["dtls_ms", "time to DTLS (ms)"], ["uptime_s", "session open for (s)"]];
  const VI_STRING = new Set(["codec", "resolution", "audio_codec", "peer_version", "stream_id", "video_codec", "pixel_format", "payload_type", "control", "controller_ip",
    "serial", "model", "manufacturer", "device_version", "user_name", "mac", "ip", "spec_version", "stream_destination", "xml_url"]);
  const VI_BOOL = new Set(["online", "encrypted", "streaming", "receiving"]);
  const VI_INT = new Set(["packets_lost", "packets_dropped", "packets_retransmitted", "packets_received", "latency_ms", "width", "height", "programs", "cc_errors",
    "frames", "frames_incomplete", "frames_skipped", "heartbeat_timeout_ms", "stream_packet_size", "video_packets_lost", "audio_packets_lost", "video_freezes",
    "video_width", "video_height", "images", "studies", "series", "images_today", "studies_today", "associations", "rejected", "bytes"]);
  const viType = (m) => VI_BOOL.has(m) ? "bool" : VI_STRING.has(m) ? "string" : VI_INT.has(m) ? "int" : "float";
  function viRename(oldId, newId) { const k = VI_ADDR[st.cfg.type]; st.cfg.points.forEach((p) => { if (p.address[k] === oldId) p.address[k] = newId.trim(); }); }
  function viNew(t, n) {
    if (t === "srt") return {id: `stream-${n}`, mode: "caller", host: "", port: 9000};
    if (t === "gigevision") return {id: `camera-${n}`, host: ""};
    if (t === "dicom") return {id: `node-${n}`, host: "", port: 104, called_ae: ""};
    return {id: `stream-${n}`, url: "http://"};
  }
  function viTable(t) {
    const conn = st.cfg.connection, key = VI_KEY[t], ds = conn[key] || (conn[key] = t === "dicom" ? [] : [viNew(t, 1)]);
    const head = {srt: ["Stream ID", "Mode", "Encoder / sender", "Port", "Stream id (optional)", "Latency (ms)", "Encrypted", "Monitor", ""],
      gigevision: ["Camera ID", "Address", "Name", "Stream group (optional)", "Stream port", ""],
      dicom: ["Node ID", "Address", "Port", "Called AE title", "Name", "TLS", ""],
      webrtc: ["Stream ID", "WHEP endpoint URL", "Name", "Video", "Audio", "Monitor", ""]}[t];
    const rows = ds.map((d, i) => {
      const idCell = h("td", {}, inp(`d-id-${i}`, d.id, (v) => { viRename(d.id, v); d.id = v.trim(); }, {"aria-label": `ID ${i + 1}`, class: VI_ID.test(d.id || "") ? "" : "invalid"}));
      const rm = h("td", {}, ds.length > (t === "dicom" ? 0 : 1) ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null);
      const chk = (id, on, set, label) => h("label", {class: "check small"}, h("input", {type: "checkbox", id, checked: on, onchange: (e) => { set(e.target.checked); render(); }}), label || "");
      if (t === "srt") {
        const lis = d.mode === "listener";
        return h("tr", {}, idCell,
          h("td", {}, sel(`d-mode-${i}`, d.mode || "caller", [["caller", "call the encoder"], ["listener", "the sender calls us"]], (v) => {
            d.mode = v; if (v === "listener") { delete d.host; d.allowed_senders = d.allowed_senders || []; d.monitor = "continuous"; } else { delete d.allowed_senders; d.host = d.host || ""; } render(); })),
          h("td", {}, lis ? inp(`d-senders-${i}`, (d.allowed_senders || []).join(", "), (v) => { d.allowed_senders = v.split(",").map((x) => x.trim()).filter(Boolean); },
              {class: (d.allowed_senders || []).length ? "mono" : "mono invalid", placeholder: "allowed senders: 10.20.1.15, 196.218.0.0/16", "aria-label": "Allowed senders"})
            : inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {class: d.host ? "mono" : "mono invalid", placeholder: "10.20.1.15", "aria-label": "Host"})),
          h("td", {}, optNum(`d-port-${i}`, d.port, (v) => { setOpt(d, "port", v); }, {min: 1, max: 65535, placeholder: "9000", style: "width:80px"})),
          h("td", {}, inp(`d-sid-${i}`, d.stream_id, (v) => { setOpt(d, "stream_id", v || undefined); }, {class: "mono", placeholder: "#!::r=live/feed1"})),
          h("td", {}, optNum(`d-lat-${i}`, d.latency_ms, (v) => { setOpt(d, "latency_ms", v); }, {min: 20, max: 8000, placeholder: "120", style: "width:80px"})),
          h("td", {}, chk(`d-enc-${i}`, d.passphrase_ref !== undefined, (on) => { if (on) d.passphrase_ref = d.passphrase_ref || ""; else { delete d.passphrase_ref; delete d.key_length; } })),
          h("td", {}, lis ? h("span", {class: "muted small"}, "continuous") : sel(`d-mon-${i}`, d.monitor || "continuous", [["continuous", "continuous"], ["sample", "sample"]], (v) => { if (v === "continuous") delete d.monitor; else d.monitor = v; })),
          rm);
      }
      if (t === "gigevision") {
        const s = d.stream || {};
        return h("tr", {}, idCell,
          h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {class: d.host ? "mono" : "mono invalid", placeholder: "192.168.50.11", "aria-label": "Address"})),
          h("td", {}, inp(`d-name-${i}`, d.name, (v) => { setOpt(d, "name", v || undefined); }, {placeholder: "optional"})),
          h("td", {}, inp(`d-grp-${i}`, s.group, (v) => { v = v.trim(); if (v) d.stream = {...(d.stream || {}), group: v}; else delete d.stream; },
            {class: !s.group || /^2(2[4-9]|3[0-9])(\.\d{1,3}){3}$/.test(s.group) ? "mono" : "mono invalid", placeholder: "239.192.50.11"})),
          h("td", {}, d.stream ? optNum(`d-sport-${i}`, s.port, (v) => { d.stream.port = v; }, {min: 1024, max: 65535, style: "width:90px", class: s.port ? "" : "invalid"}) : null),
          rm);
      }
      if (t === "dicom") {
        return h("tr", {}, idCell,
          h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {class: d.host ? "mono" : "mono invalid", placeholder: "10.30.0.20", "aria-label": "Address"})),
          h("td", {}, optNum(`d-port-${i}`, d.port, (v) => { setOpt(d, "port", v); }, {min: 1, max: 65535, placeholder: "104", style: "width:80px"})),
          h("td", {}, inp(`d-ae-${i}`, d.called_ae, (v) => { d.called_ae = v.trim(); }, {class: AE_OK(d.called_ae) ? "mono" : "mono invalid", placeholder: "PACS_MAIN", maxlength: 16})),
          h("td", {}, inp(`d-name-${i}`, d.name, (v) => { setOpt(d, "name", v || undefined); }, {placeholder: "optional"})),
          h("td", {}, chk(`d-tls-${i}`, Boolean(d.tls?.enabled), (on) => { if (on) d.tls = {enabled: true}; else delete d.tls; })),
          rm);
      }
      return h("tr", {}, idCell,
        h("td", {}, inp(`d-url-${i}`, d.url, (v) => { d.url = v.trim(); }, {class: URL_OK(d.url) ? "mono" : "mono invalid", placeholder: "https://media.example/cam1/whep", "aria-label": "URL"})),
        h("td", {}, inp(`d-name-${i}`, d.name, (v) => { setOpt(d, "name", v || undefined); }, {placeholder: "optional"})),
        h("td", {}, chk(`d-v-${i}`, d.video !== false, (on) => { setOpt(d, "video", on ? undefined : false); })),
        h("td", {}, chk(`d-a-${i}`, d.audio !== false, (on) => { setOpt(d, "audio", on ? undefined : false); })),
        h("td", {}, sel(`d-mon-${i}`, d.monitor || "continuous", [["continuous", "continuous"], ["sample", "sample"]], (v) => { if (v === "continuous") delete d.monitor; else d.monitor = v; })),
        rm);
    });
    return [h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, head.map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push(viNew(t, ds.length + 1)); render(); }},
        {srt: "Add stream", gigevision: "Add camera", dicom: "Add node", webrtc: "Add stream"}[t])];
  }
  function srtConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, enc = (conn.streams || []).some((s) => s.passphrase_ref !== undefined);
    return [h("fieldset", {}, h("legend", {}, "SRT streams"), ...viTable("srt"),
        h("p", {class: "muted small"}, "Call the encoder's or gateway's SRT listener, or let a sender call the edge node (only from the addresses you allow). One source watches many streams.")),
      h("fieldset", {}, h("legend", {}, "Measuring"), h("div", {class: "form-grid"},
        enc ? secretField("Passphrase (encrypted streams)", "srt-passphrase", {passphrase_ref: (conn.streams || []).find((s) => s.passphrase_ref)?.passphrase_ref}, "passphrase_ref", "10 to 79 characters, as set on the encoder.") : null,
        enc ? field("Key length", sel("f-keylen", (conn.streams || []).find((s) => s.passphrase_ref !== undefined)?.key_length || 16, [[16, "AES-128"], [24, "AES-192"], [32, "AES-256"]],
          (v) => { (conn.streams || []).forEach((s) => { if (s.passphrase_ref !== undefined) { if (Number(v) === 16) delete s.key_length; else s.key_length = Number(v); } }); })) : null,
        field("Report every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 10000) / 1000), (v) => { acq.default_scan_ms = (v ?? 10) * 1000; }, {min: 1})),
        field("Sample length (s)", optNum("f-sample", acq.sample_s, (v) => { setOpt(acq, "sample_s", v); }, {min: 1, max: 60, placeholder: "5"}), "For 'sample' streams: connect, measure, disconnect.")),
        h("p", {class: "muted small"}, "Receive only: the connector answers as an SRT receiver (ACK, NAK, keepalive) and never sends media. Nothing is decoded."))];
  }
  function gigeConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    return [h("fieldset", {}, h("legend", {}, "GigE Vision cameras"), ...viTable("gigevision"),
        h("p", {class: "muted small"}, "Monitor access beside the vision application. Give the multicast group and port the application streams to, to measure frame rate and losses.")),
      h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
        field("Read every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 5000) / 1000), (v) => { acq.default_scan_ms = (v ?? 5) * 1000; }, {min: 1})),
        field("Answer timeout (ms)", optNum("f-timeout", conn.timeout_ms, (v) => { setOpt(conn, "timeout_ms", v); }, {min: 100, max: 10000, placeholder: "1000"}))),
        h("p", {class: "muted small"}, "Read-only: discovery, READREG and READMEM. It never takes control, writes a feature or starts acquisition."))];
  }
  function dicomConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, rx = conn.receiver;
    const callers = (rx?.allowed_callers || []).map((c) => c.ae_title ? `${c.host} ${c.ae_title}` : c.host).join(", ");
    return [h("fieldset", {}, h("legend", {}, "PACS, RIS and modalities to query"), ...viTable("dicom"),
        h("div", {class: "form-grid"},
          field("Our AE title", inp("f-ae", conn.ae_title ?? "OPCARE_DAQ", (v) => { conn.ae_title = v.trim(); }, {class: AE_OK(conn.ae_title ?? "OPCARE_DAQ") ? "mono" : "mono invalid", maxlength: 16}),
            "Register it on the PACS / RIS as a query-only client."),
          field("Time zone for 'today'", inp("f-tz", conn.time_zone, (v) => { setOpt(conn, "time_zone", v.trim() || undefined); }, {placeholder: "Africa/Cairo"})),
          field("Query every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 60000) / 1000), (v) => { acq.default_scan_ms = (v ?? 60) * 1000; }, {min: 10})))),
      h("fieldset", {}, h("legend", {}, "Storage receiver (optional)"), h("div", {class: "form-grid"},
        field("Receive copies", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-rx", checked: Boolean(rx),
          onchange: (e) => { if (e.target.checked) conn.receiver = {port: 11112, ae_title: "OPCARE_RX", allowed_callers: []}; else delete conn.receiver; render(); }}),
          " modalities or a router send the edge node a copy; it is counted and discarded")),
        rx ? field("Port", optNum("f-rx-port", rx.port, (v) => { setOpt(rx, "port", v); }, {min: 1, max: 65535, placeholder: "11112"}), "The edge node maps DICOM's 104 to it.") : null,
        rx ? field("Receiver AE title", inp("f-rx-ae", rx.ae_title, (v) => { rx.ae_title = v.trim(); }, {class: AE_OK(rx.ae_title) ? "mono" : "mono invalid", maxlength: 16})) : null,
        rx ? field("Allowed callers", inp("f-rx-callers", callers, (v) => { rx.allowed_callers = v.split(",").map((x) => x.trim()).filter(Boolean).map((x) => { const [host, ae] = x.split(/\s+/); return ae ? {host, ae_title: ae} : {host}; }); },
          {class: (rx.allowed_callers || []).length ? "mono" : "mono invalid", placeholder: "10.30.10.0/24, 10.30.0.30 ROUTER"}), "Address or network, optionally followed by the calling AE title.") : null),
        h("p", {class: "muted small"}, "Patient privacy: only counts and ages are published; no query asks for or matches on a patient, and received objects are not stored. Read-only: C-ECHO and C-FIND."))];
  }
  function webrtcConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tok = (conn.endpoints || []).some((e) => e.token_ref !== undefined);
    return [h("fieldset", {}, h("legend", {}, "WHEP endpoints (live streams)"), ...viTable("webrtc"),
        h("p", {class: "muted small"}, "MediaMTX, Janus, Wowza, OvenMediaEngine, Cloudflare Stream, camera gateways … The connector joins as a viewer.")),
      h("fieldset", {}, h("legend", {}, "Access and measuring"), h("div", {class: "form-grid"},
        field("Bearer token", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-tok", checked: tok,
          onchange: (e) => { (conn.endpoints || []).forEach((x) => { if (e.target.checked) x.token_ref = x.token_ref || ""; else delete x.token_ref; }); render(); }}), " the endpoints need a token")),
        tok ? secretField("Token", "token", {token_ref: (conn.endpoints || []).find((x) => x.token_ref)?.token_ref}, "token_ref") : null,
        field("Report every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 10000) / 1000), (v) => { acq.default_scan_ms = (v ?? 10) * 1000; }, {min: 1})),
        field("Sample length (s)", optNum("f-sample", acq.sample_s, (v) => { setOpt(acq, "sample_s", v); }, {min: 1, max: 60, placeholder: "5"}), "For 'sample' streams: open a session, measure, close.")),
        h("p", {class: "muted small"}, "Receive only: one POST of the offer and one DELETE of the session; on the media path only ICE checks and the DTLS handshake — no RTP or RTCP is sent."))];
  }
  function viComplete(c) {
    const conn = c.connection, t = c.type, ds = conn[VI_KEY[t]] || [];
    if (t === "dicom") {
      const rx = conn.receiver;
      return (ds.length > 0 || rx) && AE_OK(conn.ae_title ?? "OPCARE_DAQ") && ds.every((d) => VI_ID.test(d.id || "") && d.id !== "receiver" && d.host && AE_OK(d.called_ae))
        && (!rx || (AE_OK(rx.ae_title) && (rx.allowed_callers || []).length > 0));
    }
    if (!ds.length || !ds.every((d) => VI_ID.test(d.id || ""))) return false;
    if (t === "srt") return ds.every((d) => (d.mode === "listener" ? (d.allowed_senders || []).length > 0 && d.port : Boolean(d.host)))
      && (!ds.some((d) => d.passphrase_ref !== undefined) || hasSecret(ds.find((d) => d.passphrase_ref !== undefined).passphrase_ref, "srt-passphrase"));
    if (t === "gigevision") return ds.every((d) => d.host && (!d.stream || (d.stream.group && d.stream.port)));
    return ds.every((d) => URL_OK(d.url) && (d.video !== false || d.audio !== false))
      && (!ds.some((d) => d.token_ref !== undefined) || hasSecret(ds.find((d) => d.token_ref !== undefined).token_ref, "token"));
  }
  function viSecretTargets(conn, out) {
    const t = st.cfg.type, share = (list, key) => {           // a stream added later uses the secret the others already have
      const ref = list.find((x) => x[key])?.[key];
      if (ref) list.forEach((x) => { if (x[key] === "") x[key] = ref; });
    };
    if (t === "srt") { share((conn.streams || []).filter((s) => s.passphrase_ref !== undefined), "passphrase_ref");
      (conn.streams || []).forEach((s) => { if (s.passphrase_ref !== undefined) out.push(["srt-passphrase", s, "passphrase_ref"]); }); }
    if (t === "webrtc") { share((conn.endpoints || []).filter((e) => e.token_ref !== undefined), "token_ref");
      (conn.endpoints || []).forEach((e) => { if (e.token_ref !== undefined) out.push(["token", e, "token_ref"]); }); }
    return out;
  }
  function viSummary(c) {
    const conn = c.connection, t = c.type, ds = conn[VI_KEY[t]] || [], every = `every ${(c.acquisition.default_scan_ms || {srt: 10000, gigevision: 5000, dicom: 60000, webrtc: 10000}[t]) / 1000} s`;
    if (t === "srt") return `SRT · ${ds.filter((d) => d.mode !== "listener").length} called, ${ds.filter((d) => d.mode === "listener").length} listening · ${ds.filter((d) => d.passphrase_ref !== undefined).length} encrypted · ${every} · receive only`;
    if (t === "gigevision") return `GigE Vision · ${ds.length} camera(s), ${ds.filter((d) => d.stream).length} stream(s) watched · ${every} · monitor access`;
    if (t === "dicom") return `DICOM · AE ${conn.ae_title || "OPCARE_DAQ"} · ${ds.length} node(s)${conn.receiver ? ` · receiver on ${conn.receiver.port || 11112} (${conn.receiver.ae_title})` : ""} · ${every} · C-ECHO / C-FIND only, no patient data`;
    return `WebRTC (WHEP) · ${ds.length} stream(s) · ${every} · receive only`;
  }
  function viDevicesSummary(c) {
    const ids = (c.connection[VI_KEY[c.type]] || []).map((d) => d.id);
    return (c.type === "dicom" && c.connection.receiver ? [...ids, "receiver"] : ids).join(", ");
  }
  function viOkText(d) {
    const i = d.info || {}, t = st.cfg.type;
    if (t === "srt") return `OK · ${i.codec || "no video"}${i.resolution ? ` ${i.resolution}` : ""}${i.fps ? ` @ ${i.fps} fps` : ""} · ${i.bitrate_kbps ?? "?"} kbit/s · RTT ${i.rtt_ms ?? "?"} ms · SRT ${i.peer_version || "?"}${i.encrypted ? " · encrypted" : ""}`;
    if (t === "gigevision") return `OK · ${i.manufacturer || ""} ${i.model || ""} · serial ${i.serial || "?"} · ${i.control || "?"} · ${i.features ?? "?"} GenICam features${i.features_found ? ` · ${i.features_found} found` : ""}`;
    if (t === "dicom") return i.port ? `Receiver listening on ${i.port} (${i.ae_title}) · ${i.objects} object(s) received`
      : `OK · C-ECHO ${i.echo_ms} ms · ${i.services || ""}${i.studies_today !== undefined ? ` · ${i.studies_today} studies today` : ""}${i.worklist_today !== undefined ? ` · ${i.worklist_today} worklist entries` : ""}`;
    return `OK · ${i.server || "WHEP"} · ${i.video_codec || "no video"}${i.resolution ? ` ${i.resolution}` : ""}${i.video_fps ? ` @ ${i.video_fps} fps` : ""}${i.audio_codec ? ` · ${i.audio_codec}` : ""} · first media ${i.first_media_ms ?? "?"} ms`;
  }
  function viWhereCell(p, i) {
    const a = p.address, t = st.cfg.type, k = VI_ADDR[t], ds = (st.cfg.connection[VI_KEY[t]] || []).map((d) => [d.id, d.id]);
    const metricSel = (opts, key = "metric") => sel(`p-m-${i}`, a[key], opts, (v) => { a[key] = v; p.data_type = viType(v); render(); });
    if (t === "srt" || t === "webrtc") return [h("td", {}, sel(`p-dev-${i}`, a[k], ds, (v) => { a[k] = v; })), h("td", {class: "where"}, metricSel(t === "srt" ? SRT_METRICS : WEBRTC_METRICS))];
    if (t === "gigevision") {
      const kind = "feature" in a ? "feature" : "info" in a ? "info" : "stream" in a ? "stream" : "register";
      return [h("td", {}, sel(`p-dev-${i}`, a.camera, ds, (v) => { a.camera = v; })), h("td", {class: "where"}, h("div", {class: "inline"},
        sel(`p-kind-${i}`, kind, [["feature", "GenICam feature"], ["info", "Camera"], ["stream", "Image stream"], ["register", "Register"]], (v) => {
          for (const x of ["feature", "info", "stream", "register"]) delete a[x];
          if (v === "feature") { a.feature = ""; p.data_type = "float"; } else if (v === "info") { a.info = "online"; p.data_type = "bool"; }
          else if (v === "stream") { a.stream = "fps"; p.data_type = "float"; } else { a.register = 2560; p.data_type = "int"; } render(); }),
        kind === "feature" ? inp(`p-feat-${i}`, a.feature, (v) => { a.feature = v.trim(); }, {class: /^[A-Za-z_][A-Za-z0-9_]*$/.test(a.feature || "") ? "mono" : "mono invalid", placeholder: "DeviceTemperature", "aria-label": "Feature"})
          : kind === "info" ? metricSel(GIGE_INFO, "info") : kind === "stream" ? metricSel(GIGE_STREAM, "stream")
          : inp(`p-reg-${i}`, `0x${Number(a.register || 0).toString(16).toUpperCase()}`, (v) => { const n = parseInt(v, 16); if (!isNaN(n)) a.register = n; }, {class: "mono", style: "width:110px;flex:none", "aria-label": "Register"})))];
    }
    const nodes = ds, kind = "receiver" in a ? "receiver" : "query" in a ? "query" : "metric";
    const devCell = kind === "receiver" ? h("td", {}, h("span", {class: "muted"}, "receiver")) : h("td", {}, sel(`p-dev-${i}`, a.node, nodes, (v) => { a.node = v; }));
    const q = a.query || {}, match = Object.entries(q.match || {}).map(([x, y]) => `${x}=${y}`).join("; ");
    return [devCell, h("td", {class: "where"}, h("div", {class: "inline"},
      sel(`p-kind-${i}`, kind, [["metric", "Node health"], ["query", "Count (C-FIND)"], ...(st.cfg.connection.receiver ? [["receiver", "Receiver"]] : [])], (v) => {
        for (const x of ["node", "metric", "query", "result", "receiver", "modality", "calling_ae", "station"]) delete a[x];
        if (v === "metric") { a.node = nodes[0]?.[0] || ""; a.metric = "online"; p.data_type = "bool"; }
        else if (v === "query") { a.node = nodes[0]?.[0] || ""; a.query = {model: "study", match: {StudyDate: "today"}}; p.data_type = "int"; }
        else { a.receiver = "images_today"; p.data_type = "int"; } render(); }),
      ...(kind === "metric" ? [metricSel([["online", "online (C-ECHO)"], ["echo_ms", "C-ECHO round trip (ms)"]])]
        : kind === "query" ? [sel(`p-model-${i}`, q.model || "study", [["study", "studies"], ["patient", "studies (patient root)"], ["worklist", "worklist entries"]], (v) => { a.query = {...q, model: v}; if (v === "worklist") delete a.query.level; render(); }),
          inp(`p-match-${i}`, match, (v) => { const o = {}; v.split(";").map((x) => x.trim()).filter(Boolean).forEach((x) => { const [mk, ...r] = x.split("="); if (mk && r.length) o[mk.trim()] = r.join("=").trim(); }); a.query = {...q, match: o}; },
            {class: Object.keys(q.match || {}).every((mk) => DICOM_MATCH.includes(mk)) ? "mono" : "mono invalid", placeholder: "StudyDate=today; ModalitiesInStudy=CT", "aria-label": "Match"}),
          sel(`p-res-${i}`, a.result || "count", [["count", "count"], ["instances", "images"], ["newest_age_min", "minutes since newest"]], (v) => { if (v === "count") delete a.result; else a.result = v; p.data_type = v === "newest_age_min" ? "float" : "int"; })]
        : [metricSel(DICOM_RX, "receiver"), inp(`p-mod-${i}`, a.modality, (v) => { setOpt(a, "modality", v.trim().toUpperCase() || undefined); }, {placeholder: "modality", style: "width:90px;flex:none"}),
          inp(`p-cae-${i}`, a.calling_ae, (v) => { setOpt(a, "calling_ae", v.trim() || undefined); }, {placeholder: "sender AE", style: "width:120px;flex:none"})])))];
  }
  function viBlankPoint() {
    const t = st.cfg.type, k = VI_ADDR[t], ds = st.cfg.connection[VI_KEY[t]] || [];
    if (t === "gigevision") return {address: {camera: ds[0]?.id || "", feature: ""}, data_type: "float"};
    if (t === "dicom") return ds.length ? {address: {node: ds[0].id, metric: "online"}, data_type: "bool"} : {address: {receiver: "images_today"}, data_type: "int"};
    return {address: {[k]: ds[0]?.id || "", metric: "online"}, data_type: "bool"};
  }
  function step3vi() {
    const c = st.cfg, t = c.type, canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...viWhereCell(p, i), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const help = {srt: "Browse connects to each stream and lists its measurements with current values.",
      gigevision: "Browse lists the cameras that answer discovery, then a camera's GenICam categories and features with their values, its bootstrap information and the image stream.",
      dicom: "Browse echoes each node and offers today's study counts (in total and per modality found) and worklist entries; the receiver lists the senders seen.",
      webrtc: "Browse opens a short viewer session and lists the measurements with current values."}[t];
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...viBlankPoint()}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse"),
      h("span", {class: "muted small"}, help));
    const head = {srt: "Stream", gigevision: "Camera", dicom: "Node", webrtc: "Stream"}[t];
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", head, t === "dicom" ? "Health · count · receiver" : t === "gigevision" ? "Feature · camera · stream" : "Measurement", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows,
        [200, 110, t === "dicom" ? 620 : t === "gigevision" ? 460 : 300, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addViFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const q = a.query ? [a.query.model === "worklist" ? "worklist" : "studies", ...Object.values(a.query.match || {}), a.result && a.result !== "count" ? a.result : null] : [];
    const base = t === "dicom" ? (a.receiver ? ["rx", a.receiver, a.modality, a.calling_ae, a.station] : [a.node, a.metric, ...q])
      : t === "gigevision" ? [a.camera, a.feature || a.info || a.stream || (a.register !== undefined ? `reg-${a.register.toString(16)}` : null)]
      : [a[VI_ADDR[t]], a.metric];
    p.tag_id = uniqueTag(base.filter(Boolean).join("-").replace(/([a-z])([A-Z])/g, "$1-$2").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80) || "value");
    p.data_type = item.data_type || "float";
    if (item.info?.unit) p.unit = item.info.unit;
  }

  // ---------------- step 2 and 3: wireless IoT — LoRaWAN, Zigbee, Bluetooth LE, Matter / Thread (spec 15.59–15.62)
  const WL_TYPES = new Set(["lorawan", "zigbee", "ble", "matter"]);
  const WL_ID = /^[a-z0-9][a-z0-9-]{0,62}$/;
  const HEX16_OK = (s) => /^[0-9A-Fa-f]{16}$/.test(s || "");
  const HEX8_OK = (s) => /^[0-9A-Fa-f]{8}$/.test(s || "");
  const MAC_OK = (s) => /^([0-9A-Fa-f]{2}[:-]?){5}[0-9A-Fa-f]{2}$/.test(s || "");
  const MAC64_OK = (s) => /^([0-9A-Fa-f]{2}:){7}[0-9A-Fa-f]{2}$/.test(s || "");
  const BROKER_OK = (s) => /^mqtts?:\/\/[^\s/]+(:[0-9]+)?\/?$/.test(s || "");
  const LORA_DEV_METRICS = [["online", "online"], ["last_seen_s", "seconds since last uplink"], ["rssi", "RSSI (dBm)"], ["snr", "SNR (dB)"], ["sf", "spreading factor"],
    ["frames_lost", "lost uplinks"], ["loss_pct", "uplink loss (%)"], ["uplinks", "uplinks"], ["joins", "joins"], ["gateways", "gateways heard"], ["fcnt", "frame counter"],
    ["frequency_mhz", "frequency (MHz)"], ["battery", "battery (ChirpStack status)"], ["margin", "link margin (dB)"], ["airtime_ms", "airtime (ms, TTS)"],
    ["fport", "FPort"], ["confirmed", "confirmed uplink"], ["adr", "ADR"], ["mic_ok", "MIC checked (packet forwarder)"]];
  const LORA_GW_METRICS = [["online", "online"], ["last_seen_s", "seconds since last packet"], ["uplinks", "uplinks"], ["rx_packets", "packets received"], ["rx_ok", "packets with good CRC"],
    ["rx_forwarded", "packets forwarded"], ["ack_pct", "acknowledged (%)"], ["latitude", "latitude"], ["longitude", "longitude"]];
  const ZB_DEV_METRICS = [["online", "online"], ["last_seen_s", "seconds since last seen"], ["linkquality", "link quality (LQI)"], ["battery", "battery (%)"], ["messages", "messages"],
    ["model", "model"], ["vendor", "vendor"], ["power_source", "power source"], ["interview_ok", "interview completed"], ["supported", "supported"]];
  const ZB_NET_METRICS = [["bridge_online", "bridge online"], ["devices", "devices"], ["devices_offline", "devices offline"], ["permit_join", "open for joining"],
    ["channel", "channel"], ["pan_id", "PAN id"], ["version", "software version"]];
  const BLE_DEV_METRICS = [["online", "online"], ["last_seen_s", "seconds since last heard"], ["rssi", "RSSI (dBm)"], ["gateway", "nearest gateway"], ["gateways", "gateways hearing it"],
    ["distance_m", "estimated distance (m)"], ["tx_power", "TX power at 1 m"], ["adverts", "advertisements"], ["format", "format"], ["decode_errors", "decode errors"]];
  const BLE_GW_METRICS = [["online", "online"], ["last_seen_s", "seconds since last message"], ["adverts", "advertisements"], ["devices", "devices heard"]];
  const MATTER_MEAS = [["temperature", "temperature (°C)"], ["humidity", "humidity (%)"], ["pressure", "pressure (hPa)"], ["illuminance", "illuminance (lx)"], ["occupancy", "occupancy"],
    ["contact", "contact (closed)"], ["on_off", "on / off"], ["power", "active power (W)"], ["energy", "energy (kWh)"], ["voltage", "voltage (V)"], ["current", "current (A)"],
    ["battery", "battery (%)"], ["battery_voltage", "battery voltage (V)"], ["co2", "CO₂ (ppm)"], ["pm25", "PM2.5 (µg/m³)"], ["pm10", "PM10 (µg/m³)"], ["tvoc", "TVOC"],
    ["flow", "flow (m³/h)"], ["thermostat_temperature", "thermostat temperature (°C)"], ["heating_setpoint", "heating setpoint (°C)"], ["cooling_setpoint", "cooling setpoint (°C)"],
    ["cover_position", "cover position (%)"], ["lock_state", "lock state"], ["air_quality", "air quality"], ["level", "level"], ["rssi", "Wi-Fi RSSI (dBm)"]];
  const MATTER_NODE = [["online", "online"], ["vendor", "vendor"], ["product", "product"], ["software_version", "software version"], ["serial_number", "serial number"],
    ["last_update_s", "seconds since last update"], ["updates", "updates"], ["is_bridge", "is a bridge"]];
  const MATTER_SERVER = [["online", "Matter Server online"], ["nodes", "nodes"], ["nodes_offline", "nodes unavailable"], ["sdk_version", "SDK version"], ["schema_version", "schema version"],
    ["thread_credentials_set", "Thread credentials set"]];
  const THREAD_M = [["online", "border router online"], ["state", "Thread role"], ["routers", "routers"], ["partition_id", "partition id"], ["leader_router_id", "leader router id"],
    ["network_name", "network name"], ["ext_pan_id", "extended PAN id"], ["rloc16", "RLOC16"]];
  const WL_STRING = new Set(["model", "vendor", "power_source", "version", "gateway", "format", "product", "software_version", "serial_number", "sdk_version", "state",
    "network_name", "ext_pan_id", "lock_state", "air_quality"]);
  const WL_BOOL = new Set(["online", "confirmed", "adr", "mic_ok", "interview_ok", "supported", "bridge_online", "permit_join", "is_bridge", "thread_credentials_set", "occupancy", "contact", "on_off"]);
  const WL_INT = new Set(["uplinks", "joins", "sf", "gateways", "fcnt", "frames_lost", "fport", "rx_packets", "rx_ok", "rx_forwarded", "messages", "linkquality", "devices",
    "devices_offline", "channel", "pan_id", "adverts", "decode_errors", "tx_power", "updates", "nodes", "nodes_offline", "schema_version", "routers", "partition_id", "leader_router_id", "rloc16"]);
  const wlType = (m) => WL_BOOL.has(m) ? "bool" : WL_STRING.has(m) ? "string" : WL_INT.has(m) ? "int" : "float";
  const WL_DEFAULT_TOPIC = {ruuvi_gateway: "ruuvi/#", theengs: "home/+/BTtoMQTT/#", raw_json: ""};
  function wlRename(oldId, newId) { st.cfg.points.forEach((p) => { if (p.address.device === oldId) p.address.device = newId.trim(); }); }
  function wlNew(t, n) {
    const src = st.cfg.connection.source;
    if (t === "lorawan") return src === "semtech_udp" ? {id: `device-${n}`, dev_addr: "", decoder: "cayenne"} : {id: `device-${n}`, dev_eui: ""};
    if (t === "zigbee") return src === "deconz" ? {id: `device-${n}`, mac: ""} : {id: `device-${n}`, friendly_name: ""};
    if (t === "ble") return {id: `tag-${n}`, mac: ""};
    return {id: `node-${n}`, node_id: n};
  }
  function wlBrokerFields(conn, label) {
    const auth = conn.username !== undefined || conn.password_ref !== undefined;
    return [field(label, inp("f-broker", conn.broker_url, (v) => { conn.broker_url = v.trim(); render(); }, {class: BROKER_OK(conn.broker_url) ? "mono" : "mono invalid", placeholder: "mqtt://10.40.0.5:1883"}),
        "mqtts:// for TLS (usually port 8883)."),
      field("Sign-in", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-auth", checked: auth,
        onchange: (e) => { if (e.target.checked) { conn.username = conn.username || ""; conn.password_ref = conn.password_ref || ""; } else { delete conn.username; delete conn.password_ref; } render(); }}), " the broker needs a user name and password")),
      auth ? field("User name", inp("f-user", conn.username, (v) => { conn.username = v.trim(); }, {autocomplete: "off"})) : null,
      auth ? secretField(st.cfg.connection.source === "tts" ? "API key" : "Password", "password", conn, "password_ref") : null,
      /^mqtts:/.test(conn.broker_url || "") ? secretArea("CA certificate (PEM, optional)", "ca-cert", conn.tls || (conn.tls = {}), "ca_cert_ref", "Only for a private CA.") : null];
  }
  function wlTable(t) {
    const conn = st.cfg.connection, ds = conn.devices || (conn.devices = [wlNew(t, 1)]), src = conn.source;
    const head = t === "lorawan" ? (src === "semtech_udp" ? ["Device ID", "DevAddr", "Name", "Decoder", "Session keys", ""] : ["Device ID", "DevEUI", "Name", "Decoder", ""])
      : t === "zigbee" ? (src === "deconz" ? ["Device ID", "MAC (uniqueid start)", "Name", ""] : ["Device ID", "Friendly name", "or IEEE address", "Name", ""])
      : t === "ble" ? ["Device ID", "Identified by", "MAC / beacon", "Name", "Decoder", "Encrypted (BTHome)", ""] : ["Device ID", "Node id", "Endpoint (bridged)", "Name", ""];
    const rows = ds.map((d, i) => {
      const idCell = h("td", {}, inp(`d-id-${i}`, d.id, (v) => { wlRename(d.id, v); d.id = v.trim(); }, {"aria-label": `ID ${i + 1}`, class: WL_ID.test(d.id || "") ? "" : "invalid"}));
      const nameCell = h("td", {}, inp(`d-name-${i}`, d.name, (v) => { setOpt(d, "name", v || undefined); }, {placeholder: "optional"}));
      const rm = h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null);
      if (t === "lorawan") {
        const udp = src === "semtech_udp";
        const dec = sel(`d-dec-${i}`, d.decoder || (udp ? "none" : "network"), [...(udp ? [] : [["network", "network server's codec"]]), ["cayenne", "Cayenne LPP"], ["layout", "byte layout"], ["none", "radio only"]],
          (v) => { if (v === (udp ? "none" : "network")) delete d.decoder; else d.decoder = v; if (v === "layout") d.layout = d.layout || [{name: "value", offset: 0, type: "u16"}]; else delete d.layout; render(); });
        return h("tr", {}, idCell,
          h("td", {}, udp ? inp(`d-addr-${i}`, d.dev_addr, (v) => { d.dev_addr = v.trim(); }, {class: HEX8_OK(d.dev_addr) ? "mono" : "mono invalid", placeholder: "26011F01", maxlength: 8})
            : inp(`d-eui-${i}`, d.dev_eui, (v) => { d.dev_eui = v.trim(); }, {class: HEX16_OK(d.dev_eui) ? "mono" : "mono invalid", placeholder: "70B3D57ED0050A01", maxlength: 16})),
          nameCell, h("td", {}, dec),
          udp ? h("td", {}, h("label", {class: "check small"}, h("input", {type: "checkbox", id: `d-keys-${i}`, checked: d.app_s_key_ref !== undefined,
            onchange: (e) => { if (e.target.checked) { d.app_s_key_ref = d.app_s_key_ref || ""; d.nwk_s_key_ref = d.nwk_s_key_ref || ""; } else { delete d.app_s_key_ref; delete d.nwk_s_key_ref; } render(); }}), "AppSKey / NwkSKey")) : null,
          rm);
      }
      if (t === "zigbee") {
        if (src === "deconz") return h("tr", {}, idCell,
          h("td", {}, inp(`d-mac-${i}`, d.mac, (v) => { d.mac = v.trim().toLowerCase(); }, {class: MAC64_OK(d.mac) ? "mono" : "mono invalid", placeholder: "00:15:8d:00:01:a2:b3:c4"})), nameCell, rm);
        return h("tr", {}, idCell,
          h("td", {}, inp(`d-fn-${i}`, d.friendly_name, (v) => { setOpt(d, "friendly_name", v.trim() || undefined); }, {class: d.friendly_name || d.ieee_address ? "" : "invalid", placeholder: "cold-room/climate"})),
          h("td", {}, inp(`d-ieee-${i}`, d.ieee_address, (v) => { setOpt(d, "ieee_address", v.trim() || undefined); }, {class: !d.ieee_address || /^0x[0-9A-Fa-f]{16}$/.test(d.ieee_address) ? "mono" : "mono invalid", placeholder: "0x00158d0001a2b3c4"})),
          nameCell, rm);
      }
      if (t === "ble") {
        const by = d.ibeacon ? "ibeacon" : d.eddystone ? "eddystone" : "mac";
        const ident = by === "ibeacon" ? h("div", {class: "inline"},
            inp(`d-uuid-${i}`, d.ibeacon.uuid, (v) => { d.ibeacon.uuid = v.trim(); }, {class: /^[0-9A-Fa-f-]{32,36}$/.test(d.ibeacon.uuid || "") ? "mono" : "mono invalid", placeholder: "UUID"}),
            optNum(`d-major-${i}`, d.ibeacon.major, (v) => { setOpt(d.ibeacon, "major", v); }, {min: 0, max: 65535, placeholder: "major", style: "width:80px;flex:none"}),
            optNum(`d-minor-${i}`, d.ibeacon.minor, (v) => { setOpt(d.ibeacon, "minor", v); }, {min: 0, max: 65535, placeholder: "minor", style: "width:80px;flex:none"}))
          : by === "eddystone" ? inp(`d-ns-${i}`, d.eddystone.namespace, (v) => { d.eddystone.namespace = v.trim(); }, {class: /^[0-9A-Fa-f]{20}$/.test(d.eddystone.namespace || "") ? "mono" : "mono invalid", placeholder: "namespace (20 hex)"})
          : inp(`d-mac-${i}`, d.mac, (v) => { d.mac = v.trim(); }, {class: MAC_OK(d.mac) ? "mono" : "mono invalid", placeholder: "A4:C1:38:11:22:33"});
        return h("tr", {}, idCell,
          h("td", {}, sel(`d-by-${i}`, by, [["mac", "MAC address"], ["ibeacon", "iBeacon id"], ["eddystone", "Eddystone UID"]], (v) => {
            delete d.mac; delete d.ibeacon; delete d.eddystone; delete d.bindkey_ref;
            if (v === "mac") d.mac = ""; else if (v === "ibeacon") d.ibeacon = {uuid: ""}; else d.eddystone = {namespace: ""}; render(); })),
          h("td", {}, ident), nameCell,
          h("td", {}, sel(`d-dec-${i}`, d.decoder || "auto", [["auto", "automatic"], ["bthome", "BTHome"], ["ruuvi", "Ruuvi"], ["ibeacon", "iBeacon"], ["eddystone", "Eddystone"]],
            (v) => { if (v === "auto") delete d.decoder; else d.decoder = v; })),
          h("td", {}, by === "mac" ? h("label", {class: "check small"}, h("input", {type: "checkbox", id: `d-enc-${i}`, checked: d.bindkey_ref !== undefined,
            onchange: (e) => { if (e.target.checked) d.bindkey_ref = d.bindkey_ref || ""; else delete d.bindkey_ref; render(); }}), "bindkey") : null),
          rm);
      }
      return h("tr", {}, idCell,
        h("td", {}, optNum(`d-node-${i}`, d.node_id, (v) => { d.node_id = v; }, {min: 1, style: "width:100px", class: d.node_id ? "" : "invalid"})),
        h("td", {}, optNum(`d-ep-${i}`, d.endpoint, (v) => { setOpt(d, "endpoint", v); }, {min: 0, max: 65534, placeholder: "—", style: "width:90px"})),
        nameCell, rm);
    });
    const keyFields = t === "lorawan" ? ds.filter((d) => d.app_s_key_ref !== undefined).flatMap((d) => [
        secretField(`AppSKey of ${d.id || "?"}`, `appskey-${d.id}`, d, "app_s_key_ref", "32 hex characters: decrypts the payload."),
        secretField(`NwkSKey of ${d.id || "?"}`, `nwkskey-${d.id}`, d, "nwk_s_key_ref", "32 hex characters: checks the MIC.")])
      : t === "ble" ? ds.filter((d) => d.bindkey_ref !== undefined).map((d) => secretField(`BTHome bindkey of ${d.id || "?"}`, `bindkey-${d.id}`, d, "bindkey_ref", "32 hex characters, from the device's app or firmware.")) : [];
    const layouts = t === "lorawan" ? ds.filter((d) => d.decoder === "layout").map((d) => field(`Byte layout of ${d.id}`,
      inp(`d-layout-${d.id}`, (d.layout || []).map((f) => `${f.name}:${f.offset}:${f.type || "u8"}${f.scale && f.scale !== 1 ? `*${f.scale}` : ""}${f.endian === "little" ? ":le" : ""}`).join(", "),
        (v) => { d.layout = v.split(",").map((x) => x.trim()).filter(Boolean).map((x) => { const [nm, off, ty0, ...r] = x.split(":"); const [ty, sc] = (ty0 || "u8").split("*");
          const f = {name: nm, offset: Number(off) || 0, type: ty || "u8"}; if (sc) f.scale = Number(sc); if (r.includes("le")) f.endian = "little"; return f; }); },
        {class: "mono", placeholder: "level_cm:0:u16*0.1, temp:2:s16*0.01:le"}), "name:offset:type[*scale][:le], separated by commas.")) : [];
    return [h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, head.filter((x) => x !== null).map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push(wlNew(t, ds.length + 1)); render(); }},
        {lorawan: "Add device", zigbee: "Add device", ble: "Add tag", matter: "Add node"}[t]),
      keyFields.length || layouts.length ? h("div", {class: "form-grid"}, ...keyFields, ...layouts) : null];
  }
  function lorawanConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, src = conn.source || "chirpstack";
    const setSrc = (v) => {
      const keep = {devices: (conn.devices || []).map((d) => ({id: d.id, ...(d.name ? {name: d.name} : {})}))};
      for (const k of Object.keys(conn)) delete conn[k];
      Object.assign(conn, {source: v}, v === "semtech_udp" ? {semtech_udp: {port: 1700, allowed_senders: []}} : v === "tts" ? {broker_url: "mqtts://eu1.cloud.thethings.network:8883", tts: {application_id: "", tenant: "ttn"}}
        : {broker_url: "mqtt://", chirpstack: {application_ids: ["+"]}}, keep);
      conn.devices.forEach((d) => { if (v === "semtech_udp") { d.dev_addr = ""; d.decoder = "cayenne"; } else d.dev_eui = ""; });
      render();
    };
    const u = conn.semtech_udp || {};
    const ns = h("fieldset", {}, h("legend", {}, "Where the uplinks come from"), h("div", {class: "form-grid"},
      field("Source", sel("f-src", src, [["chirpstack", "ChirpStack v4 (MQTT integration)"], ["tts", "The Things Stack (MQTT integration)"], ["semtech_udp", "Gateways (Semtech UDP packet forwarder)"]], setSrc)),
      ...(src === "semtech_udp" ? [
        field("UDP port", optNum("f-port", u.port, (v) => { setOpt(u, "port", v); }, {min: 1024, max: 65535, placeholder: "1700"}), "Point the gateways' packet forwarder here (server_address = the edge node)."),
        field("Allowed gateways (addresses)", inp("f-senders", (u.allowed_senders || []).join(", "), (v) => { u.allowed_senders = v.split(",").map((x) => x.trim()).filter(Boolean); },
          {class: (u.allowed_senders || []).length ? "mono" : "mono invalid", placeholder: "10.40.1.0/24, 10.40.2.7"}), "Packets from any other address are dropped unanswered.")]
        : [...wlBrokerFields(conn, src === "tts" ? "TTS MQTT server" : "ChirpStack's MQTT broker"),
          src === "tts" ? field("Application id", inp("f-app", conn.tts?.application_id, (v) => { conn.tts.application_id = v.trim(); }, {class: /^[a-z0-9](-?[a-z0-9]){1,35}$/.test(conn.tts?.application_id || "") ? "mono" : "mono invalid", placeholder: "cold-chain-sensors"})) : null,
          src === "tts" ? field("Tenant", inp("f-tenant", conn.tts?.tenant ?? "ttn", (v) => { conn.tts.tenant = v.trim() || "ttn"; }, {class: "mono"}), "ttn on The Things Network; your tenant id on The Things Industries.") : null,
          src === "chirpstack" ? field("Application ids", inp("f-apps", (conn.chirpstack?.application_ids || []).join(", "), (v) => { conn.chirpstack = {application_ids: v.split(",").map((x) => x.trim()).filter(Boolean)}; },
            {class: "mono", placeholder: "+ (all) or the application UUIDs"}), "The integration must publish JSON.") : null])));
    return [ns, h("fieldset", {}, h("legend", {}, "LoRaWAN devices"), ...wlTable("lorawan"),
        h("p", {class: "muted small"}, src === "semtech_udp" ? "With the session keys the connector checks each frame's MIC and decrypts the payload; without them it reports radio values only."
          : "Values come from the network server's payload codec, or from the Cayenne LPP / byte layout decoders here.")),
      h("fieldset", {}, h("legend", {}, "Health"), h("div", {class: "form-grid"},
        field("Offline after (s)", optNum("f-off", acq.offline_after_s, (v) => { setOpt(acq, "offline_after_s", v); }, {min: 60, placeholder: "3600"}), "A device silent this long is reported offline."),
        field("Report every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 10000) / 1000), (v) => { acq.default_scan_ms = (v ?? 10) * 1000; }, {min: 1}))),
        h("p", {class: "muted small"}, "Listen only: no downlink is ever sent (the MQTT client never publishes; the packet forwarder only gets PUSH_ACK / PULL_ACK)."))];
  }
  function zigbeeConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, src = conn.source || "zigbee2mqtt", dz = conn.deconz || {};
    const setSrc = (v) => {
      const keep = (conn.devices || []).map((d) => ({id: d.id, ...(d.name ? {name: d.name} : {}), ...(v === "deconz" ? {mac: ""} : {friendly_name: ""})}));
      for (const k of Object.keys(conn)) delete conn[k];
      Object.assign(conn, {source: v}, v === "deconz" ? {deconz: {url: "http://", api_key_ref: ""}} : {broker_url: "mqtt://", zigbee2mqtt: {base_topic: "zigbee2mqtt"}}, {devices: keep});
      render();
    };
    return [h("fieldset", {}, h("legend", {}, "Zigbee coordinator software"), h("div", {class: "form-grid"},
        field("Read through", sel("f-src", src, [["zigbee2mqtt", "Zigbee2MQTT (its MQTT broker)"], ["deconz", "deCONZ / Phoscon (REST API)"]], setSrc)),
        ...(src === "deconz" ? [
          field("Gateway URL", inp("f-url", dz.url, (v) => { conn.deconz.url = v.trim(); }, {class: URL_OK(dz.url) ? "mono" : "mono invalid", placeholder: "http://10.40.0.6"})),
          secretField("API key", "api-key", conn.deconz, "api_key_ref", "Create one in Phoscon (Gateway → Advanced → Authenticate app), then paste it here."),
          field("Poll every (s)", optNum("f-poll", dz.poll_s, (v) => { setOpt(conn.deconz, "poll_s", v); }, {min: 5, placeholder: "60"}), "Changes arrive in between on the gateway's WebSocket.")]
          : [...wlBrokerFields(conn, "Zigbee2MQTT's MQTT broker"),
            field("Base topic", inp("f-base", conn.zigbee2mqtt?.base_topic ?? "zigbee2mqtt", (v) => { conn.zigbee2mqtt = {base_topic: v.trim() || "zigbee2mqtt"}; }, {class: "mono"}))]))),
      h("fieldset", {}, h("legend", {}, "Zigbee devices"), ...wlTable("zigbee"),
        h("p", {class: "muted small"}, src === "deconz" ? "A device is every deCONZ resource whose uniqueid starts with its MAC (temperature, humidity and pressure of one sensor together)."
          : "Use Browse after saving the connection to pick devices and their properties from Zigbee2MQTT's device list.")),
      h("fieldset", {}, h("legend", {}, "Health"), h("div", {class: "form-grid"},
        field("Offline after (s)", optNum("f-off", acq.offline_after_s, (v) => { setOpt(acq, "offline_after_s", v); }, {min: 60, placeholder: "availability"}), "Empty: Zigbee2MQTT's availability (or deCONZ reachable) decides."),
        field("Report every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 10000) / 1000), (v) => { acq.default_scan_ms = (v ?? 10) * 1000; }, {min: 1}))),
        h("p", {class: "muted small"}, "Read-only: nothing is published to Zigbee2MQTT (no /set, no permit join) and deCONZ is only read (GET)."))];
  }
  function bleConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, gws = conn.gateways || (conn.gateways = [{id: "gateway-1", kind: "ruuvi_gateway"}]);
    const rows = gws.map((g, i) => h("tr", {},
      h("td", {}, inp(`g-id-${i}`, g.id, (v) => { st.cfg.points.forEach((p) => { if (p.address.gateway === g.id) p.address.gateway = v.trim(); }); g.id = v.trim(); }, {class: WL_ID.test(g.id || "") ? "" : "invalid"})),
      h("td", {}, sel(`g-kind-${i}`, g.kind, [["ruuvi_gateway", "Ruuvi Gateway"], ["theengs", "OpenMQTTGateway / Theengs"], ["raw_json", "ESPHome, Shelly or other (raw JSON)"]],
        (v) => { g.kind = v; delete g.topic; if (v === "raw_json") g.topic = "ble/#"; render(); })),
      h("td", {}, inp(`g-topic-${i}`, g.topic, (v) => { setOpt(g, "topic", v.trim() || undefined); }, {class: g.kind !== "raw_json" || g.topic ? "mono" : "mono invalid", placeholder: WL_DEFAULT_TOPIC[g.kind] || "ble/#"})),
      h("td", {}, inp(`g-mac-${i}`, g.mac, (v) => { setOpt(g, "mac", v.trim() || undefined); }, {class: !g.mac || MAC_OK(g.mac) ? "mono" : "mono invalid", placeholder: "gateway MAC (optional)"})),
      h("td", {}, gws.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { gws.splice(i, 1); render(); }}, "Remove") : null)));
    return [h("fieldset", {}, h("legend", {}, "Gateways (all publishing to one MQTT broker)"), h("div", {class: "form-grid"}, ...wlBrokerFields(conn, "MQTT broker")),
        h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Gateway ID", "Kind", "Topic", "MAC", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
        h("button", {type: "button", class: "btn", id: "add-gateway", onclick: () => { gws.push({id: `gateway-${gws.length + 1}`, kind: "theengs"}); render(); }}, "Add gateway"),
        h("p", {class: "muted small"}, "Theengs / OpenMQTTGateway must publish raw advertisement data (pubadvdata / publish_advdata). Raw JSON: {\"mac\", \"rssi\", \"data\": hex}.")),
      h("fieldset", {}, h("legend", {}, "Sensors and beacons"), ...wlTable("ble"),
        h("p", {class: "muted small"}, "BTHome v2 (also encrypted), RuuviTag, iBeacon and Eddystone are decoded by the connector. Browse lists what the gateways hear.")),
      h("fieldset", {}, h("legend", {}, "Presence and signal"), h("div", {class: "form-grid"},
        field("Offline after (s)", optNum("f-off", acq.offline_after_s, (v) => { setOpt(acq, "offline_after_s", v); }, {min: 10, placeholder: "300"})),
        field("Signal window (s)", optNum("f-win", acq.rssi_window_s, (v) => { setOpt(acq, "rssi_window_s", v); }, {min: 1, placeholder: "30"}), "Nearest gateway and RSSI: the strongest over this window."),
        field("Report every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 10000) / 1000), (v) => { acq.default_scan_ms = (v ?? 10) * 1000; }, {min: 1}))),
        h("p", {class: "muted small"}, "Listen only: nothing is published to the gateways and no BLE device is ever connected to."))];
  }
  function matterConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tok = conn.token_ref !== undefined, ot = conn.otbr;
    return [h("fieldset", {}, h("legend", {}, "Matter controller (python-matter-server)"), h("div", {class: "form-grid"},
        field("WebSocket URL", inp("f-url", conn.url, (v) => { conn.url = v.trim(); }, {class: /^wss?:\/\/[^\s/]+(\/\S*)?$/.test(conn.url || "") ? "mono" : "mono invalid", placeholder: "ws://10.40.0.9:5580/ws"}),
          "The Matter Server add-on / container; Home Assistant's runs on port 5580."),
        field("Bearer token", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-tok", checked: tok, onchange: (e) => { if (e.target.checked) conn.token_ref = ""; else delete conn.token_ref; render(); }}), " behind a proxy that needs one")),
        tok ? secretField("Token", "token", conn, "token_ref") : null)),
      h("fieldset", {}, h("legend", {}, "Matter nodes"), ...wlTable("matter"),
        h("p", {class: "muted small"}, "Node ids are the fabric's (Browse lists every node on the controller). Give a bridged device its endpoint.")),
      h("fieldset", {}, h("legend", {}, "Thread border router (optional)"), h("div", {class: "form-grid"},
        field("Watch the Thread mesh", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-otbr", checked: Boolean(ot), onchange: (e) => { if (e.target.checked) conn.otbr = {url: "http://"}; else delete conn.otbr; render(); }}), " OpenThread Border Router REST API")),
        ot ? field("OTBR REST URL", inp("f-otbr-url", ot.url, (v) => { ot.url = v.trim(); }, {class: URL_OK(ot.url) ? "mono" : "mono invalid", placeholder: "http://10.40.0.9:8081"})) : null,
        field("Report every (s)", optNum("f-scan", Math.round((acq.default_scan_ms ?? 10000) / 1000), (v) => { acq.default_scan_ms = (v ?? 10) * 1000; }, {min: 1}))),
        h("p", {class: "muted small"}, "Read-only: start_listening / get_nodes only — no device command, attribute write or commissioning; the border router is only read (GET)."))];
  }
  function wlComplete(c) {
    const conn = c.connection, t = c.type, ds = conn.devices || [];
    if (!ds.every((d) => WL_ID.test(d.id || ""))) return false;
    const brokerOk = () => BROKER_OK(conn.broker_url) && (conn.password_ref === undefined || hasSecret(conn.password_ref, "password"));
    if (t === "lorawan") {
      if (conn.source === "semtech_udp") return (conn.semtech_udp?.allowed_senders || []).length > 0 && ds.length > 0 && ds.every((d) => HEX8_OK(d.dev_addr)
        && (d.app_s_key_ref === undefined || (hasSecret(d.app_s_key_ref, `appskey-${d.id}`) && hasSecret(d.nwk_s_key_ref, `nwkskey-${d.id}`)))
        && (d.decoder !== "layout" || (d.layout || []).length > 0) && ((d.decoder || "none") === "none" || d.app_s_key_ref !== undefined));
      return brokerOk() && ds.length > 0 && ds.every((d) => HEX16_OK(d.dev_eui) && (d.decoder !== "layout" || (d.layout || []).length > 0))
        && (conn.source !== "tts" || /^[a-z0-9](-?[a-z0-9]){1,35}$/.test(conn.tts?.application_id || ""));
    }
    if (t === "zigbee") {
      if (conn.source === "deconz") return URL_OK(conn.deconz?.url) && hasSecret(conn.deconz?.api_key_ref, "api-key") && ds.every((d) => MAC64_OK(d.mac));
      return brokerOk() && ds.every((d) => d.friendly_name || /^0x[0-9A-Fa-f]{16}$/.test(d.ieee_address || ""));
    }
    if (t === "ble") return brokerOk() && (conn.gateways || []).length > 0 && conn.gateways.every((g) => WL_ID.test(g.id || "") && (g.kind !== "raw_json" || g.topic))
      && ds.every((d) => (d.mac ? MAC_OK(d.mac) : d.ibeacon ? /^[0-9A-Fa-f-]{32,36}$/.test(d.ibeacon.uuid || "") : /^[0-9A-Fa-f]{20}$/.test(d.eddystone?.namespace || ""))
        && (d.bindkey_ref === undefined || hasSecret(d.bindkey_ref, `bindkey-${d.id}`)));
    return /^wss?:\/\/[^\s/]+(\/\S*)?$/.test(conn.url || "") && ds.every((d) => d.node_id >= 1) && (!conn.otbr || URL_OK(conn.otbr.url))
      && (conn.token_ref === undefined || hasSecret(conn.token_ref, "token"));
  }
  function wlSecretTargets(conn, out) {
    const t = st.cfg.type;
    if (conn.password_ref !== undefined) out.push(["password", conn, "password_ref"]);
    if (conn.tls && (conn.tls.ca_cert_ref || st.secrets["ca-cert"])) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
    if (t === "lorawan") (conn.devices || []).forEach((d) => { if (d.app_s_key_ref !== undefined) { out.push([`appskey-${d.id}`, d, "app_s_key_ref"]); out.push([`nwkskey-${d.id}`, d, "nwk_s_key_ref"]); } });
    if (t === "zigbee" && conn.deconz) out.push(["api-key", conn.deconz, "api_key_ref"]);
    if (t === "ble") (conn.devices || []).forEach((d) => { if (d.bindkey_ref !== undefined) out.push([`bindkey-${d.id}`, d, "bindkey_ref"]); });
    if (t === "matter" && conn.token_ref !== undefined) out.push(["token", conn, "token_ref"]);
    return out;
  }
  function wlSummary(c) {
    const conn = c.connection, t = c.type, n = (conn.devices || []).length;
    if (t === "lorawan") return `LoRaWAN · ${{chirpstack: "ChirpStack", tts: "The Things Stack", semtech_udp: `gateways on UDP ${conn.semtech_udp?.port || 1700}`}[conn.source]} · ${n} device(s) · listen only, no downlink`;
    if (t === "zigbee") return `Zigbee · ${conn.source === "deconz" ? `deCONZ ${conn.deconz?.url || ""}` : `Zigbee2MQTT on ${conn.broker_url}`} · ${n} device(s) · read-only`;
    if (t === "ble") return `Bluetooth LE · ${(conn.gateways || []).length} gateway(s) · ${n} sensor(s) / beacon(s) · ${(conn.devices || []).filter((d) => d.bindkey_ref !== undefined).length} encrypted · listen only`;
    return `Matter · ${conn.url} · ${n} node(s)${conn.otbr ? " · Thread border router" : ""} · read-only`;
  }
  function wlDevicesSummary(c) {
    const pts = c.points || [], extra = [];
    if (pts.some((p) => p.address.gateway)) extra.push(...new Set(pts.filter((p) => p.address.gateway).map((p) => `gateway-${p.address.gateway}`)));
    if (pts.some((p) => p.address.network)) extra.push("network");
    if (pts.some((p) => p.address.server)) extra.push("server");
    if (pts.some((p) => p.address.thread)) extra.push("thread");
    return [...(c.connection.devices || []).map((d) => d.id), ...extra].join(", ");
  }
  function wlOkText(d) {
    const i = d.info || {}, t = st.cfg.type;
    if (t === "lorawan") return i.port ? `Listening on UDP ${i.port} · gateways ${(i.gateways || []).join(", ") || "none yet"}`
      : `OK · broker ${i.server || ""} · ${i.uplinks_heard ?? 0} uplink(s) from ${i.devices_heard ?? 0} device(s) in ${i.listen_s || 3} s (${i.configured_heard ?? 0} configured)`;
    if (t === "zigbee") return i.bridge_state ? `OK · Zigbee2MQTT ${i.bridge_state} · ${i.devices} device(s)` : `OK · ${i.name || "deCONZ"} ${i.version || ""} · channel ${i.channel ?? "?"} · ${i.sensors} sensors, ${i.lights} lights`;
    if (t === "ble") return `OK · subscribed to ${i.topics} · ${i.messages_heard ?? 0} message(s) heard`;
    return d.id === "thread-border-router" ? `OK · Thread ${i.state || "?"} · ${i.network_name || ""} · ${i.routers ?? "?"} routers`
      : `OK · Matter Server ${i.sdk_version || ""} · ${i.nodes ?? 0} node(s), ${i.nodes_available ?? 0} available`;
  }
  function wlWhereCell(p, i) {
    const a = p.address, t = st.cfg.type, conn = st.cfg.connection, ds = (conn.devices || []).map((d) => [d.id, d.id]);
    const metricSel = (opts, key) => sel(`p-m-${i}`, a[key], opts, (v) => { a[key] = v; p.data_type = wlType(v); render(); });
    const valueKey = {lorawan: "field", zigbee: "property", ble: "field", matter: "measurement"}[t];
    const scopes = [["device", "Device value"], ["metric", "Device health"],
      ...(t === "lorawan" && conn.source === "semtech_udp" ? [["gateway", "Gateway"]] : []), ...(t === "ble" ? [["gateway", "Gateway"]] : []),
      ...(t === "zigbee" ? [["network", "Network"]] : []), ...(t === "matter" ? [["path", "Raw attribute"], ["server", "Matter Server"], ...(conn.otbr ? [["thread", "Thread"]] : [])] : [])];
    const scope = a.gateway !== undefined ? "gateway" : a.network !== undefined ? "network" : a.server !== undefined ? "server" : a.thread !== undefined ? "thread"
      : a.path !== undefined ? "path" : a.metric !== undefined ? "metric" : "device";
    const setScope = (v) => {
      for (const k of Object.keys(a)) delete a[k];
      if (v === "device") { a.device = ds[0]?.[0] || ""; a[valueKey] = t === "matter" ? "temperature" : ""; p.data_type = "float"; }
      else if (v === "metric") { a.device = ds[0]?.[0] || ""; a.metric = "online"; p.data_type = "bool"; }
      else if (v === "path") { a.device = ds[0]?.[0] || ""; a.path = "1/1026/0"; p.data_type = "float"; }
      else if (v === "gateway") { a.gateway = t === "ble" ? (conn.gateways || [])[0]?.id || "" : ""; a.metric = "online"; p.data_type = "bool"; }
      else { a[v] = v === "network" ? "bridge_online" : "online"; p.data_type = "bool"; }
      render();
    };
    const devCell = ["device", "metric", "path"].includes(scope) ? h("td", {}, sel(`p-dev-${i}`, a.device, ds, (v) => { a.device = v; }))
      : scope === "gateway" ? h("td", {}, t === "ble" ? sel(`p-gw-${i}`, a.gateway, (conn.gateways || []).map((g) => [g.id, g.id]), (v) => { a.gateway = v; })
        : inp(`p-gw-${i}`, a.gateway, (v) => { a.gateway = v.trim(); }, {class: HEX16_OK(a.gateway) ? "mono" : "mono invalid", placeholder: "gateway EUI"}))
      : h("td", {}, h("span", {class: "muted"}, {network: "network", server: "server", thread: "border router"}[scope]));
    let what;
    if (scope === "device") what = t === "matter" ? [sel(`p-meas-${i}`, a.measurement, MATTER_MEAS, (v) => { a.measurement = v; p.data_type = wlType(v); render(); }),
        optNum(`p-ep-${i}`, a.endpoint, (v) => { setOpt(a, "endpoint", v); }, {min: 0, placeholder: "endpoint", style: "width:90px;flex:none"})]
      : [inp(`p-f-${i}`, a[valueKey], (v) => { a[valueKey] = v.trim(); }, {class: a[valueKey] ? "mono" : "mono invalid",
        placeholder: {lorawan: "temperatureSensor.1 / temperature_1", zigbee: "temperature, contact, color.x", ble: "temperature, humidity, door"}[t], "aria-label": "Value"})];
    else if (scope === "metric") what = [metricSel({lorawan: LORA_DEV_METRICS, zigbee: ZB_DEV_METRICS, ble: BLE_DEV_METRICS, matter: MATTER_NODE}[t], "metric")];
    else if (scope === "gateway") what = [metricSel(t === "ble" ? BLE_GW_METRICS : LORA_GW_METRICS, "metric")];
    else if (scope === "path") what = [inp(`p-path-${i}`, a.path, (v) => { a.path = v.trim(); }, {class: /^\d{1,5}\/\d{1,10}\/\d{1,10}$/.test(a.path || "") ? "mono" : "mono invalid", placeholder: "endpoint/cluster/attribute"})];
    else what = [metricSel(scope === "network" ? ZB_NET_METRICS : scope === "server" ? MATTER_SERVER : THREAD_M, scope)];
    return [devCell, h("td", {class: "where"}, h("div", {class: "inline"}, sel(`p-scope-${i}`, scope, scopes, setScope), ...what))];
  }
  function wlBlankPoint() {
    const t = st.cfg.type, d = (st.cfg.connection.devices || [])[0]?.id || "";
    if (t === "matter") return {address: {device: d, measurement: "temperature"}, data_type: "float", unit: "°C"};
    return {address: {device: d, metric: "online"}, data_type: "bool"};
  }
  function step3wl() {
    const c = st.cfg, t = c.type, canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...wlWhereCell(p, i), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const help = {lorawan: "Browse lists the devices with the fields of their last uplink, the gateways, and devices heard that are not configured yet.",
      zigbee: "Browse lists each device's exposed properties (with units), the network, and devices on the coordinator that are not configured yet.",
      ble: "Browse lists each sensor's decoded values, the gateways, and every device the gateways hear (strongest first).",
      matter: "Browse lists each node's measurements per endpoint, the server and border router, and nodes on the fabric that are not configured yet."}[t];
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...wlBlankPoint()}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse"),
      h("span", {class: "muted small"}, help));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "Value", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows,
        [200, 130, 420, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addWlFromBrowse(item, p) {
    const a = p.address;
    const base = [a.device, a.field || a.property || a.measurement || a.metric || (a.path ? a.path.replace(/\//g, "-") : null), a.endpoint !== undefined ? `ep${a.endpoint}` : null,
      a.gateway ? `gw-${a.gateway}` : null, a.network || a.server || a.thread];
    p.tag_id = uniqueTag(base.filter((x) => x !== null && x !== undefined && x !== "").join("-").replace(/([a-z])([A-Z])/g, "$1-$2").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80) || "value");
    p.data_type = item.data_type || "float";
    if (item.info?.unit) p.unit = item.info.unit;
  }
  const wlDeviceKey = (d) => JSON.stringify([(d.dev_eui || d.dev_addr || d.ieee_address || d.mac || "").toLowerCase().replace(/[^0-9a-fx]/g, ""),
    d.ibeacon ? `${(d.ibeacon.uuid || "").toLowerCase().replace(/-/g, "")}/${d.ibeacon.major}/${d.ibeacon.minor}` : "", d.eddystone?.namespace || "", d.node_id || "", d.ieee_address ? "" : d.friendly_name || ""]);
  function addWlDevice(e) {
    const conn = st.cfg.connection, ds = conn.devices || (conn.devices = []);
    if (ds.some((d) => wlDeviceKey(d) === wlDeviceKey(e))) return;
    const blank = ds.length === 1 && !st.cfg.points.length && !(ds[0].dev_eui || ds[0].dev_addr || ds[0].friendly_name || ds[0].ieee_address || ds[0].mac || ds[0].ibeacon?.uuid || ds[0].eddystone?.namespace)
      && !(st.cfg.type === "matter" && ds[0].id !== "node-1");
    const d = {...e, id: ds.some((x) => x.id === e.id) && !blank ? recordId(e.id, ds) : e.id};
    if (st.cfg.type === "lorawan" && conn.source === "semtech_udp" && !d.decoder) d.decoder = "none";
    if (blank) { renameDevice(ds[0].id, d.id); ds.splice(0, 1, d); } else ds.push(d);
  }
  function wlFoundRow(it) {
    const ds = st.cfg.connection.devices || [], e = it.device_entry, known = ds.some((d) => wlDeviceKey(d) === wlDeviceKey(e));
    const inf = Object.entries(it.info || {}).filter(([, v]) => v !== null && v !== "" && typeof v !== "object").slice(0, 6).map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`).join(" · ");
    return h("tr", {class: "group"}, h("td", {colspan: 3}, h("b", {}, it.name), h("span", {class: "muted small"}, inf ? ` · ${inf}` : "")),
      h("td", {}, h("button", {type: "button", class: "btn", disabled: known, "data-add-device": e.id, onclick: () => { addWlDevice(e); render(); }}, known ? "Added" : "Add device")));
  }

  // ---------------- step 2 and 3: discrete manufacturing — MTConnect, IO-Link (spec 15.46–15.47)
  const MF_TYPES = new Set(["mtconnect", "iolink"]);
  const MTC_SERIES = [["last", "last sample"], ["mean", "mean"], ["min", "min"], ["max", "max"]];
  function mtconnectConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, adapter = conn.mode === "adapter", a = conn.auth || "none";
    const mode = field("Read from", sel("f-mode", adapter ? "adapter" : "agent", [["agent", "An MTConnect agent (REST, port 5000)"], ["adapter", "An SHDR adapter directly (TCP 7878)"]],
      (v) => { for (const k of ["url", "device", "streaming", "interval_ms", "heartbeat_ms", "count", "auth", "username", "password_ref", "token_ref", "tls", "host", "port"]) delete conn[k];
        if (v === "adapter") Object.assign(conn, {mode: "adapter", host: "", port: 7878}); else { delete conn.mode; conn.url = "http://"; } st.cfg.points = []; render(); }));
    const box = adapter ? h("div", {class: "form-grid"}, mode,
      field("Adapter host", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.20.3.15"})),
      field("Port", optNum("f-port", conn.port ?? 7878, (v) => { setOpt(conn, "port", v ?? 7878); }, {min: 1, max: 65535})),
      field("Heartbeat (ms)", optNum("f-hb", conn.heartbeat_ms ?? 10000, (v) => { setOpt(conn, "heartbeat_ms", v === 10000 ? undefined : v); }, {min: 100}), "The adapter's PONG can set a shorter one."))
      : h("div", {class: "form-grid"}, mode,
        field("Agent URL", inp("f-url", conn.url, (v) => { conn.url = v.trim(); }, {class: /^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(conn.url || "") ? "mono" : "mono invalid", placeholder: "http://10.20.3.10:5000/"})),
        field("Only this device (optional)", inp("f-device", conn.device, (v) => { setOpt(conn, "device", v.trim() || undefined); }, {placeholder: "device name or UUID"}), "Empty = all devices of the agent."),
        field("Read with", sel("f-streaming", conn.streaming === false ? "poll" : "stream", [["stream", "A sample stream (long poll, every change)"], ["poll", "Sample requests, every scan"]],
          (v) => { if (v === "stream") delete conn.streaming; else conn.streaming = false; render(); })),
        conn.streaming === false ? field("Every (ms)", optNum("f-scan", acq.default_scan_ms ?? 1000, (v) => { acq.default_scan_ms = v ?? 1000; }, {min: 100}))
          : field("Stream interval (ms)", optNum("f-interval", conn.interval_ms ?? 1000, (v) => { setOpt(conn, "interval_ms", v === 1000 ? undefined : v); }, {min: 0})),
        field("Heartbeat (ms)", optNum("f-hb", conn.heartbeat_ms ?? 10000, (v) => { setOpt(conn, "heartbeat_ms", v === 10000 ? undefined : v); }, {min: 100})),
        field("Sign-in", sel("f-auth", a, [["none", "None (usual for agents)"], ["basic", "User name and password"], ["bearer", "Bearer token"]], (v) => { for (const k of ["username", "password_ref", "token_ref"]) delete conn[k]; if (v === "none") delete conn.auth; else conn.auth = v; render(); })),
        a === "basic" ? field("User name", inp("f-user", conn.username, (v) => { conn.username = v.trim(); }, {autocomplete: "off"})) : null,
        a === "basic" ? secretField("Password", "password", conn, "password_ref") : null,
        a === "bearer" ? secretField("Token", "token", conn, "token_ref") : null,
        /^https:/.test(conn.url || "") ? secretArea("CA certificate (PEM, optional)", "ca-cert", conn.tls || (conn.tls = {}), "ca_cert_ref", "Only for a private CA.") : null);
    return [h("fieldset", {}, h("legend", {}, adapter ? "SHDR adapter (when there is no agent)" : "MTConnect agent (cppagent, MTConnect.NET or the machine's own)"), box,
      h("p", {class: "muted small"}, adapter ? "Read-only: the adapter is only sent * PING." : "Read-only: GET probe, current and sample only. Time stamps are the agent's; every change is kept, and an agent restart or buffer overrun is reported."))];
  }
  function iolinkConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "sensor-1", port: 1}]), json = (conn.api || "json") === "json";
    const master = h("fieldset", {}, h("legend", {}, "IO-Link master"), h("div", {class: "form-grid"},
      field("Interface", sel("f-api", json ? "json" : "iotcore", [["json", "IO-Link JSON REST API (IO-Link Community)"], ["iotcore", "ifm IoT Core (AL13xx, AL19xx …)"]],
        (v) => { conn.api = v; if (v === "json") delete conn.api; conn.url = v === "json" ? "http:///iolink/v1" : "http://"; render(); })),
      field("Master URL", inp("f-url", conn.url, (v) => { conn.url = v.trim(); }, {class: /^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(conn.url || "") ? "mono" : "mono invalid",
        placeholder: json ? "http://192.168.1.250/iolink/v1" : "http://192.168.1.250/"}), json ? "Ends with the API's base path, iolink/v1 or iolink/v2." : "The master's address; requests go to its root."),
      field("Sign-in", sel("f-auth", conn.auth || "none", [["none", "None"], ["basic", "User name and password"]], (v) => { delete conn.username; delete conn.password_ref; if (v === "none") delete conn.auth; else conn.auth = v; render(); })),
      conn.auth === "basic" ? field("User name", inp("f-user", conn.username, (v) => { conn.username = v.trim(); }, {autocomplete: "off"})) : null,
      conn.auth === "basic" ? secretField("Password", "password", conn, "password_ref") : null,
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 500, (v) => { acq.default_scan_ms = v ?? 500; }, {min: 100}))),
      h("p", {class: "muted small"}, json ? "Read-only: GET requests only (process data in, parameters, port status)." : "Read-only: the read services getdata, getdatamulti, gettree and iolreadacyclic only."));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, optNum(`d-port-${i}`, d.port, (v) => { d.port = v ?? 1; }, {min: 1, max: 64, "aria-label": "Port"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { setOpt(d, "name", v || undefined); }, {"aria-label": "Name", placeholder: "e.g. Tank 1 level sensor"})),
      h("td", {}, h("input", {type: "file", id: `d-iodd-${i}`, accept: ".xml", "aria-label": "IODD file", onchange: async (e) => { const f = e.target.files[0]; if (f) { st.secrets[`iodd-${i}`] = await f.text(); render(); } }}),
        h("span", {class: "muted small"}, st.secrets[`iodd-${i}`] ? ` ${Math.round(st.secrets[`iodd-${i}`].length / 1024)} kB ready` : d.iodd_ref ? " IODD saved" : " no IODD: decode by bit offset")),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devs = h("fieldset", {}, h("legend", {}, "Ports (one device each)"),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Port", "Name", "IODD (device description, from ioddfinder.io-link.com)", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `sensor-${ds.length + 1}`, port: Math.min(64, ds.length + 1)}); render(); }}, "Add port"));
    return [master, devs];
  }
  function mfComplete(c) {
    const conn = c.connection, a = conn.auth || "none";
    const auth = (a !== "basic" || (conn.username && hasSecret(conn.password_ref, "password"))) && (a !== "bearer" || hasSecret(conn.token_ref, "token"));
    if (c.type === "mtconnect") return conn.mode === "adapter" ? Boolean(conn.host) : /^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(conn.url || "") && auth;
    return /^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(conn.url || "") && auth && (conn.devices || []).length > 0 && conn.devices.every((d) => d.id && d.port);
  }
  function mfSecretTargets(conn, out) {
    const a = conn.auth || "none";
    if (a === "basic") out.push(["password", conn, "password_ref"]);
    if (a === "bearer") out.push(["token", conn, "token_ref"]);
    if (conn.tls) out.push(["ca-cert", conn.tls, "ca_cert_ref"]);
    (conn.devices || []).forEach((d, i) => { if (st.cfg.type === "iolink") out.push([`iodd-${i}`, d, "iodd_ref"]); });
    return out;
  }
  function mfSummary(c) {
    const conn = c.connection;
    if (c.type === "mtconnect") return conn.mode === "adapter" ? `MTConnect SHDR adapter ${conn.host}:${conn.port ?? 7878} · only * PING is sent`
      : `MTConnect agent ${conn.url}${conn.device ? ` · device ${conn.device}` : ""} · ${conn.streaming === false ? `sample every ${(c.acquisition.default_scan_ms || 1000) / 1000} s` : "sample stream"} · GET only`;
    return `IO-Link master ${conn.url} · ${(conn.api || "json") === "json" ? "JSON REST API" : "ifm IoT Core"} · ${(conn.devices || []).length} port(s), ${(conn.devices || []).filter((d) => d.iodd_ref).length} with an IODD · read-only`;
  }
  function mfDevicesSummary(c) {
    if (c.type === "iolink") return (c.connection.devices || []).map((d) => `${d.id} (port ${d.port}${d.iodd_ref ? ", IODD" : ""})`).join(", ");
    return c.connection.mode === "adapter" ? "adapter" : [...new Set(c.points.map((p) => p.address.device))].join(", ") || "agent";
  }
  function mfOkText(d) {
    const i = d.info || {};
    if (st.cfg.type === "mtconnect") return i.pong !== undefined ? `Connected · ${i.lines} line(s) · ${i.pong ? "PONG" : "no PONG"} · keys: ${i.keys} · ${i.points_found} tag(s) found`
      : `Connected · ${d.latency_ms} ms · MTConnect ${i.version} · devices: ${i.devices} · ${i.data_items} data item(s) · availability ${i.availability} · buffer ${i.buffer} · ${i.points_found} tag(s) found`;
    return `Online · ${i.master} (${i.api}) · port ${i.port}${i.device ? ` · ${i.device}` : ""}${i.ids ? ` · ${i.ids}` : ""} · ${i.pd_bytes} byte(s) ${i.pd}${i.iodd ? ` · IODD: ${i.iodd}` : ""}${i.decoded ? ` · ${i.decoded}` : ""}`;
  }
  function mfUseDemo(d) { enUseDemo(d); }
  function mfWhereCell(p, i, devs) {
    const a = p.address, t = st.cfg.type;
    if (t === "mtconnect" && st.cfg.connection.mode === "adapter") return [h("td", {class: "where"}, h("div", {class: "inline"},
      inp(`p-key-${i}`, a.key, (v) => { a.key = v.trim(); }, {placeholder: "SHDR key, e.g. Xact", class: a.key ? "mono" : "mono invalid", "aria-label": "Key"}),
      sel(`p-kind-${i}`, a.kind || "value", [["value", "value"], ["condition", "condition"], ["message", "message"], ["time_series", "time series"], ["data_set", "data set"], ["table", "table"]],
        (v) => { if (v === "value") delete a.kind; else a.kind = v; render(); }),
      ["data_set", "table"].includes(a.kind) ? inp(`p-entry-${i}`, a.entry, (v) => { setOpt(a, "entry", v.trim() || undefined); }, {placeholder: "entry key", style: "width:100px;flex:none"}) : null,
      a.kind === "time_series" ? sel(`p-series-${i}`, a.series || "last", MTC_SERIES, (v) => { if (v === "last") delete a.series; else a.series = v; }) : null,
      a.kind === "condition" ? sel(`p-field-${i}`, a.field || "level", [["level", "level"], ["message", "message"], ["native_code", "native code"], ["active", "active count"]], (v) => { if (v === "level") delete a.field; else a.field = v; }) : null))];
    if (t === "mtconnect") return [h("td", {class: "where"}, h("div", {class: "inline"},
      inp(`p-dev-${i}`, a.device, (v) => { a.device = v.trim(); }, {placeholder: "device", class: a.device ? "" : "invalid", style: "width:130px;flex:none", "aria-label": "Device"}),
      inp(`p-item-${i}`, a.data_item, (v) => { a.data_item = v.trim(); }, {placeholder: "data item id or name", class: a.data_item ? "mono" : "mono invalid", "aria-label": "Data item"}),
      inp(`p-entry-${i}`, a.entry, (v) => { setOpt(a, "entry", v.trim() || undefined); }, {placeholder: "entry (data sets)", style: "width:110px;flex:none", "aria-label": "Entry"}),
      sel(`p-field-${i}`, a.field || "value", [["value", "value / level"], ["message", "condition message"], ["native_code", "native code"], ["active", "active conditions"]], (v) => { if (v === "value") delete a.field; else a.field = v; })))];
    const kind = a.status ? "status" : a.index !== undefined ? "param" : a.bit_offset !== undefined ? "raw" : "item";
    return [h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })), h("td", {class: "where"}, h("div", {class: "inline"},
      sel(`p-src-${i}`, kind, [["item", "Process data (IODD name)"], ["raw", "Process data (bits)"], ["param", "Parameter (index)"], ["status", "Port status"]], (v) => {
        for (const k of ["item", "bit_offset", "bit_length", "type", "gradient", "offset", "index", "subindex", "status"]) delete a[k];
        if (v === "item") a.item = ""; else if (v === "raw") Object.assign(a, {bit_offset: 0, bit_length: 16, type: "uint"}); else if (v === "param") a.index = 16; else { a.status = true; p.data_type = "string"; }
        render(); }),
      kind === "item" ? inp(`p-item-${i}`, a.item, (v) => { a.item = v; }, {placeholder: "e.g. Distance", class: a.item ? "" : "invalid", "aria-label": "IODD item"}) : null,
      ...(kind === "raw" ? [optNum(`p-off-${i}`, a.bit_offset, (v) => { a.bit_offset = v ?? 0; }, {min: 0, style: "width:70px;flex:none", title: "bit offset (0 = LSB of the last byte)", "aria-label": "Bit offset"}),
        optNum(`p-len-${i}`, a.bit_length, (v) => { setOpt(a, "bit_length", v); }, {min: 1, style: "width:70px;flex:none", "aria-label": "Bits"}),
        sel(`p-type-${i}`, a.type, [["uint", "unsigned"], ["int", "signed"], ["float32", "float32"], ["bool", "bool"], ["string", "string"], ["octets", "octets (hex)"]], (v) => { a.type = v; }),
        inp(`p-grad-${i}`, a.gradient ?? "", (v) => { const n = parseFloat(v); if (isNaN(n)) delete a.gradient; else a.gradient = n; }, {placeholder: "× gradient", style: "width:80px;flex:none", "aria-label": "Gradient"})] : []),
      ...(kind === "param" ? [optNum(`p-idx-${i}`, a.index, (v) => { a.index = v ?? 0; }, {min: 0, max: 65535, style: "width:80px;flex:none", "aria-label": "Index"}),
        optNum(`p-sub-${i}`, a.subindex, (v) => { setOpt(a, "subindex", v || undefined); }, {min: 0, max: 255, placeholder: "sub", style: "width:60px;flex:none", "aria-label": "Subindex"})] : [])))];
  }
  function mfBlankPoint() {
    const c = st.cfg, last = c.points.at(-1)?.address;
    if (c.type === "mtconnect") return c.connection.mode === "adapter" ? {address: {key: ""}, data_type: "float"} : {address: {device: last?.device || c.connection.device || "", data_item: ""}, data_type: "float"};
    return {address: {device: last?.device || c.connection.devices?.[0]?.id, item: ""}, data_type: "float"};
  }
  function step3mf() {
    const c = st.cfg, t = c.type, devs = (c.connection.devices || []).map((d) => [d.id, d.name ? `${d.id} · ${d.name}` : `${d.id} (port ${d.port})`]);
    const canRead = st.mode === "edit" && st.sourceRunning, adapter = t === "mtconnect" && c.connection.mode === "adapter";
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...mfWhereCell(p, i, devs), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const help = t === "iolink" ? "Browse lists the master's ports (and devices not configured yet), then per device its process data — named from the IODD, or byte by byte — its standard parameters and the port status."
      : adapter ? "Browse listens a few seconds and lists the keys the adapter sends, with samples and their kind."
      : "Browse reads the agent's probe: devices, their components (Controller, Axes, Systems …) and data items with units and current values.";
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...mfBlankPoint()}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover(adapter ? {listen_s: 4} : {}); }},
        st.browse?.busy ? "Reading…" : t === "iolink" ? "Browse ports" : adapter ? "Listen and browse" : "Browse devices"),
      h("span", {class: "muted small"}, help));
    const head = t === "iolink" ? ["Tag ID", "Device", "Value"] : ["Tag ID", adapter ? "Key · kind" : "Device · data item · entry · field"];
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable([...head, "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows,
        [...(t === "iolink" ? [200, 150, 470] : [210, 610]), 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addMfFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const base = t === "iolink" ? `${a.device}-${a.item || (a.status ? "status" : a.index !== undefined ? `param-${a.index}` : `bits-${a.bit_offset}`)}`
      : a.key ? a.key : `${a.device}-${item.name}`;
    p.tag_id = uniqueTag(base.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "value");
    p.data_type = item.data_type || "float";
    if (item.info?.unit && numeric(p)) p.unit = String(item.info.unit).replace("REVOLUTION/MINUTE", "rpm").replace("MILLIMETER", "mm").replace("CELSIUS", "°C").replace("PERCENT", "%").replace("WATT", "W");
  }
  const mfDeviceKey = (d) => `port-${d.port}`;
  const mfFoundText = (inf) => ` · port ${inf.port} · ${inf.status} · not read until added`;

  // ---------------- step 2 and 3: IT, network and cloud — flow collector, WebSocket APIs, gRPC / gNMI (spec 15.43–15.45)
  const IT_TYPES = new Set(["flow", "websocket", "grpc"]);
  const FLOW_METRICS = [["bits_per_s", "Traffic (bit/s)", "bit/s"], ["bytes_per_s", "Traffic (B/s)", "B/s"], ["packets_per_s", "Packets per second", "1/s"], ["flows_per_s", "Flows per second", "1/s"],
    ["conversations", "Conversations", ""], ["top_sources", "Top sources (text)", ""], ["top_destinations", "Top destinations (text)", ""], ["top_conversations", "Top conversations (text)", ""], ["top_ports", "Top ports (text)", ""]];
  const FLOW_COUNTERS = [["in_bps", "In (bit/s)", "bit/s"], ["out_bps", "Out (bit/s)", "bit/s"], ["in_utilization", "In utilisation (%)", "%"], ["out_utilization", "Out utilisation (%)", "%"],
    ["in_pps", "In packets/s", "1/s"], ["out_pps", "Out packets/s", "1/s"], ["in_errors", "In errors/s", "1/s"], ["out_errors", "Out errors/s", "1/s"], ["in_discards", "In discards/s", "1/s"],
    ["out_discards", "Out discards/s", "1/s"], ["status", "Status (up / down)", ""], ["speed", "Speed (bit/s)", "bit/s"]];
  const WS_AUTH = [["none", "None"], ["bearer", "Bearer token"], ["api_key", "API key"], ["basic", "User name and password"]];
  const GRPC_AUTH = [["none", "None"], ["password", "User name and password (gNMI metadata)"], ["bearer", "Bearer token"]];
  const GRPC_READ_RE = /^\/?[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*\/(Get|List|Read|Query|Search|Watch|Subscribe|Stream|Fetch|Describe|Lookup|Find|Count|Check|Monitor)([A-Z0-9_][A-Za-z0-9_]*)?$/;
  const GNMI_PATH_RE = /^([A-Za-z][A-Za-z0-9_-]*:)?\/\S*$/;
  const PTR_RE = /^(\/[^/]*)*$/;
  const metaText = (m) => Object.entries(m || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
  const metaParse = (t) => Object.fromEntries(t.split(/\n/).map((l) => l.split(/:(.*)/s).map((x) => x.trim())).filter(([k, v]) => k && v !== undefined));
  function tlsBlock(conn, label) {
    const tls = conn.tls || {};
    return [field(label, h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-tls", checked: Boolean(tls.enabled),
        onchange: (e) => { if (e.target.checked) conn.tls = {enabled: true}; else delete conn.tls; render(); }}), " TLS")),
      tls.enabled ? h("div", {class: "form-grid"},
        secretArea("CA certificate (PEM, optional)", "ca-cert", conn.tls, "ca_cert_ref", "Only for a private CA. Empty = the system's trusted CAs."),
        secretArea("Client certificate (PEM, optional)", "client-cert", conn.tls, "client_cert_ref"),
        secretArea("Client private key (PEM, optional)", "client-key", conn.tls, "client_key_ref"),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(tls.insecure_skip_verify),
          onchange: (e) => { if (e.target.checked) conn.tls.insecure_skip_verify = true; else delete conn.tls.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null];
  }
  function flowConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "router-1", host: "", name: ""}]);
    const listen = h("fieldset", {}, h("legend", {}, "Collector — exporters send to the edge node"), h("div", {class: "form-grid"},
      field("NetFlow / IPFIX UDP port", optNum("f-bind-port", conn.bind_port ?? 2055, (v) => { setOpt(conn, "bind_port", v); }, {min: 1024, max: 65535}), "Point each exporter's flow destination at <edge node>:this port."),
      field("sFlow", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-sflow", checked: conn.sflow_port !== undefined,
        onchange: (e) => { if (e.target.checked) conn.sflow_port = 6343; else delete conn.sflow_port; render(); }}), " Also receive sFlow")),
      conn.sflow_port !== undefined ? field("sFlow UDP port", optNum("f-sflow-port", conn.sflow_port, (v) => { setOpt(conn, "sflow_port", v ?? 6343); }, {min: 1024, max: 65535})) : null,
      field("Average over (s)", optNum("f-window", conn.window_s ?? 60, (v) => { setOpt(conn, "window_s", v === 60 ? undefined : v); }, {min: 10, max: 3600})),
      field("Publish every (ms)", optNum("f-scan", acq.default_scan_ms ?? 10000, (v) => { acq.default_scan_ms = v ?? 10000; }, {min: 1000}))),
      h("p", {class: "muted small"}, "Read-only: the collector only receives. Datagrams from addresses that are not listed are dropped; they appear in Browse to be added."));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Exporter ${i + 1} ID`})),
      h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {"aria-label": "Address", placeholder: "10.0.0.1 or 10.30.0.0/24", class: d.host ? "mono" : "mono invalid"})),
      h("td", {}, inp(`d-src-${i}`, d.source_id ?? "", (v) => { if (v.trim() === "") delete d.source_id; else d.source_id = /^\d+$/.test(v.trim()) ? Number(v) : v.trim(); }, {"aria-label": "Source ID", placeholder: "any", class: "mono"})),
      h("td", {}, optNum(`d-samp-${i}`, d.sampling_rate, (v) => { setOpt(d, "sampling_rate", v); }, {min: 1, max: 1000000, placeholder: "announced", "aria-label": "Sampling 1:N"})),
      h("td", {}, optNum(`d-sil-${i}`, d.silence_s, (v) => { setOpt(d, "silence_s", v); }, {min: 5, max: 86400, placeholder: "120", "aria-label": "Silent after"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Exporter ${i + 1} name`, placeholder: "e.g. Core router"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const exporters = h("fieldset", {}, h("legend", {}, "Exporters (routers, switches, firewalls)"),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Address or subnet", "Source ID / domain", "Sampling 1:N", "Silent after (s)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `exporter-${ds.length + 1}`, host: "", name: ""}); render(); }}, "Add exporter"));
    return [listen, exporters];
  }
  function websocketConnection() {
    const conn = st.cfg.connection, a = conn.auth || "none", subs = conn.subscribe || [];
    const server = h("fieldset", {}, h("legend", {}, "WebSocket API"), h("div", {class: "form-grid"},
      field("URL", inp("f-url", conn.url, (v) => { conn.url = v.trim(); }, {class: /^wss?:\/\/[^\s/?#]+(\/\S*)?$/.test(conn.url || "") ? "mono" : "mono invalid", placeholder: "wss://platform.example.com/v1/stream"})),
      field("Sign-in", sel("f-auth", a, WS_AUTH, (v) => { for (const k of ["username", "password_ref", "token_ref", "api_key_name", "api_key_ref", "api_key_in"]) delete conn[k]; if (v === "none") delete conn.auth; else conn.auth = v; if (v === "api_key") conn.api_key_name = "apikey"; render(); })),
      a === "basic" ? field("User name", inp("f-user", conn.username, (v) => { conn.username = v.trim(); }, {autocomplete: "off"})) : null,
      a === "basic" ? secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration.") : null,
      a === "bearer" ? secretField("Token", "token", conn, "token_ref", "Sent as Authorization: Bearer …; ${token} in a subscribe message is replaced by it.") : null,
      a === "api_key" ? field("Key name", inp("f-key-name", conn.api_key_name, (v) => { conn.api_key_name = v.trim(); }, {class: "mono"})) : null,
      a === "api_key" ? field("Send the key in", sel("f-key-in", conn.api_key_in || "header", [["header", "A header"], ["query", "The URL query"]], (v) => { if (v === "header") delete conn.api_key_in; else conn.api_key_in = v; })) : null,
      a === "api_key" ? secretField("API key", "api-key", conn, "api_key_ref", "${api_key} in a subscribe message is replaced by it.") : null,
      field("Subprotocol (optional)", inp("f-subproto", conn.subprotocol, (v) => { setOpt(conn, "subprotocol", v.trim() || undefined); }, {class: "mono", placeholder: "e.g. graphql-transport-ws"})),
      field("Extra headers (optional)", h("textarea", {id: "f-headers", rows: 2, class: "mono", placeholder: "X-Site: plant-1", oninput: (e) => { const m = metaParse(e.target.value); if (Object.keys(m).length) conn.headers = m; else delete conn.headers; }}, metaText(conn.headers))),
      field("Ping every (s)", optNum("f-ping", conn.ping_s ?? 30, (v) => { setOpt(conn, "ping_s", v === 30 ? undefined : v); }, {min: 0, max: 3600})),
      field("Silent after (s)", optNum("f-silence", conn.silence_s ?? 60, (v) => { setOpt(conn, "silence_s", v === 60 ? undefined : v); }, {min: 5, max: 86400})),
      field("Arrays", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-split", checked: conn.split_arrays !== false,
        onchange: (e) => { if (e.target.checked) delete conn.split_arrays; else conn.split_arrays = false; }}), " A message that is a JSON array holds several messages")),
      field("Time zone of times without one", zoneSel("f-tz", conn.time_zone, (v) => { conn.time_zone = v; }))),
      /^wss:/.test(conn.url || "") ? secretArea("CA certificate (PEM, optional)", "ca-cert", conn.tls || (conn.tls = {}), "ca_cert_ref", "Only for a private CA. Empty = the system's trusted CAs.") : null);
    const sub = h("fieldset", {}, h("legend", {}, "Subscribe messages (sent once after each connection)"),
      ...subs.map((m, i) => h("div", {class: "row"}, h("textarea", {id: `f-sub-${i}`, rows: 2, class: "mono", style: "flex:1", oninput: (e) => { subs[i] = e.target.value; }}, m),
        h("button", {type: "button", class: "btn ghost", onclick: () => { subs.splice(i, 1); if (!subs.length) delete conn.subscribe; render(); }}, "Remove"))),
      subs.length < 10 ? h("button", {type: "button", class: "btn", id: "add-sub", onclick: () => { (conn.subscribe = subs).push('{"action": "subscribe", "channels": ["plant"]}'); render(); }}, "Add subscribe message") : null,
      h("p", {class: "muted small"}, "Fixed text: only ${token}, ${api_key} and ${password} are filled in from the stored secrets. Read-only: nothing else is ever sent, and received messages are never answered."));
    return [server, sub];
  }
  function grpcConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, gnmi = (conn.mode || "gnmi") === "gnmi", a = conn.auth || "none";
    const server = h("fieldset", {}, h("legend", {}, gnmi ? "gNMI target (switch, router, firewall …)" : "gRPC service (with server reflection)"), h("div", {class: "form-grid"},
      field("Mode", sel("f-mode", gnmi ? "gnmi" : "generic", [["gnmi", "gNMI streaming telemetry"], ["generic", "Any gRPC service with server reflection"]], (v) => { conn.mode = v; for (const k of ["encoding", "gnmi_method", "target", "updates_only", "data_type"]) delete conn[k]; render(); })),
      field("Host / IP address", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: gnmi ? "10.0.10.11" : "mes.plant.local"})),
      field("Port", optNum("f-port", conn.port, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535}), gnmi ? "gNMI: 9339 (IANA), 6030 (Arista), 57400 (Nokia, Cisco), 32767 (Juniper)." : null),
      ...tlsBlock(conn, "Encryption"),
      field("Sign-in", sel("f-auth", a, GRPC_AUTH, (v) => { for (const k of ["username", "password_ref", "token_ref"]) delete conn[k]; if (v === "none") delete conn.auth; else conn.auth = v; render(); })),
      a === "password" ? field("User name", inp("f-user", conn.username, (v) => { conn.username = v.trim(); }, {autocomplete: "off"})) : null,
      a === "password" ? secretField("Password", "password", conn, "password_ref", "Stored on the edge node; give a read-only account.") : null,
      a === "bearer" ? secretField("Token", "token", conn, "token_ref", "Sent as authorization: Bearer ….") : null,
      field("Extra metadata (optional)", h("textarea", {id: "f-meta", rows: 2, class: "mono", placeholder: "x-tenant: plant-1", oninput: (e) => { const m = metaParse(e.target.value); if (Object.keys(m).length) conn.metadata = m; else delete conn.metadata; }}, metaText(conn.metadata))),
      gnmi ? field("Encoding", sel("f-enc", conn.encoding || "JSON_IETF", [["JSON_IETF", "JSON_IETF"], ["JSON", "JSON"], ["PROTO", "PROTO (typed values)"], ["ASCII", "ASCII"]], (v) => { if (v === "JSON_IETF") delete conn.encoding; else conn.encoding = v; })) : null,
      gnmi ? field("Read with", sel("f-gmethod", conn.gnmi_method || "subscribe", [["subscribe", "Subscribe (streaming telemetry)"], ["get", "Get, every scan (targets without streaming)"]], (v) => { if (v === "subscribe") delete conn.gnmi_method; else conn.gnmi_method = v; render(); })) : null,
      gnmi ? field("Target name (optional)", inp("f-target", conn.target, (v) => { setOpt(conn, "target", v.trim() || undefined); }, {class: "mono", placeholder: "for gNMI proxies / collectors"})) : null,
      field(gnmi ? "Default sample interval (ms)" : "Call unary methods every (ms)", optNum("f-scan", acq.default_scan_ms ?? 10000, (v) => { acq.default_scan_ms = v ?? 10000; }, {min: 100})),
      field("Silent after (s)", optNum("f-silence", conn.silence_s ?? 0, (v) => { setOpt(conn, "silence_s", v ? v : undefined); }, {min: 0, max: 86400}), "0 = never (ON_CHANGE paths may stay quiet for long)."),
      field("Call timeout (ms)", optNum("f-timeout", conn.call_timeout_ms ?? 10000, (v) => { setOpt(conn, "call_timeout_ms", v === 10000 ? undefined : v); }, {min: 500, max: 120000}))),
      h("p", {class: "muted small"}, gnmi ? "Read-only: only Capabilities, Get and Subscribe are called; gNMI Set does not exist in the connector."
        : "Read-only: a method is called only when its name starts with a read verb (Get, List, Read, Query, Search, Watch, Stream …) and the server describes it as unary or server-streaming. Writes, client-streaming and bidirectional methods are refused."));
    return [server];
  }
  function itComplete(c) {
    const conn = c.connection, sec = (o, k, n) => hasSecret(o[k], n);
    if (c.type === "flow") return (conn.devices || []).length > 0 && conn.devices.every((d) => d.id && d.host);
    if (c.type === "websocket") { const a = conn.auth || "none";
      return /^wss?:\/\/[^\s/?#]+(\/\S*)?$/.test(conn.url || "") && (a !== "basic" || (conn.username && sec(conn, "password_ref", "password"))) && (a !== "bearer" || sec(conn, "token_ref", "token"))
        && (a !== "api_key" || (conn.api_key_name && sec(conn, "api_key_ref", "api-key"))); }
    const a = conn.auth || "none";
    return Boolean(conn.host) && Boolean(conn.port) && (a !== "password" || (conn.username && sec(conn, "password_ref", "password"))) && (a !== "bearer" || sec(conn, "token_ref", "token"));
  }
  function itSecretTargets(conn, out) {
    const a = conn.auth || "none";
    if (a === "basic" || a === "password") out.push(["password", conn, "password_ref"]);
    if (a === "bearer") out.push(["token", conn, "token_ref"]);
    if (a === "api_key") out.push(["api-key", conn, "api_key_ref"]);
    if (conn.tls) out.push(["ca-cert", conn.tls, "ca_cert_ref"], ["client-cert", conn.tls, "client_cert_ref"], ["client-key", conn.tls, "client_key_ref"]);
    return out;
  }
  function itSummary(c) {
    const conn = c.connection;
    if (c.type === "flow") return `Flow collector · NetFlow / IPFIX on UDP ${conn.bind_port ?? 2055}${conn.sflow_port !== undefined ? `, sFlow on UDP ${conn.sflow_port}` : ""} · averages over ${conn.window_s ?? 60} s, published every ${(c.acquisition.default_scan_ms || 10000) / 1000} s · receives only`;
    if (c.type === "websocket") return `WebSocket · ${String(conn.url || "").replace(/\?.*$/, "")} · sign-in ${(WS_AUTH.find(([k]) => k === (conn.auth || "none")) || [0, ""])[1].toLowerCase()} · ${(conn.subscribe || []).length} subscribe message(s), then receives only`;
    const gnmi = (conn.mode || "gnmi") === "gnmi";
    return `${gnmi ? "gNMI" : "gRPC (reflection)"} · ${conn.host}:${conn.port}${conn.tls?.enabled ? " · TLS" : " · cleartext HTTP/2"} · sign-in ${(GRPC_AUTH.find(([k]) => k === (conn.auth || "none")) || [0, ""])[1].toLowerCase()}`
      + (gnmi ? ` · ${conn.gnmi_method === "get" ? `Get every ${(c.acquisition.default_scan_ms || 10000) / 1000} s` : "Subscribe"} · ${conn.encoding || "JSON_IETF"} · never Set` : " · read methods only");
  }
  function itDevicesSummary(c) {
    if (c.type === "flow") return (c.connection.devices || []).map((d) => `${d.id} (${d.host}${d.source_id !== undefined ? `, source ${d.source_id}` : ""})`).join(", ");
    if (c.type === "grpc" && c.connection.mode === "generic") return [...new Set(c.points.map((p) => p.address.method))].join(", ") || "server";
    return "server";
  }
  function itOkText(d) {
    const i = d.info || {};
    if (st.cfg.type === "flow") return `Heard · ${i.formats} · ${i.datagrams} datagram(s) · ${i.conversations} conversation(s) · ${Math.round((i.bits_per_s || 0) / 1000)} kbit/s${(i.interfaces || []).length ? ` · sFlow interfaces ${i.interfaces.join(", ")}` : ""}`;
    if (st.cfg.type === "websocket") return `Connected · ${d.latency_ms} ms · ${i.messages} message(s)${i.subprotocol ? ` · subprotocol ${i.subprotocol}` : ""} · kinds: ${i.kinds || "—"} · ${i.points_found} tag(s) found`;
    if (i.gnmi_version !== undefined) return `Connected · ${d.latency_ms} ms · gNMI ${i.gnmi_version || "?"} · ${i.models} model(s) · encodings ${i.encodings}${i.paths_found ? ` · paths found ${i.paths_found}` : ""}${i.tls ? " · TLS" : ""}`;
    return `Connected · ${d.latency_ms} ms · reflection ${i.reflection} · services: ${i.services}${i.methods_ok ? ` · methods ${i.methods_ok}` : ""}${i.refused ? ` · refused: ${i.refused}` : ""}`;
  }
  function itUseDemo(d) { enUseDemo(d); }
  function itWhereCell(p, i, devs) {
    const a = p.address, t = st.cfg.type;
    if (t === "flow") {
      const iface = a.interface !== undefined, f = a.filter || {};
      const setF = (k, v) => { const nf = {...(a.filter || {})}; if (v === undefined || v === "") delete nf[k]; else nf[k] = v; if (Object.keys(nf).length) a.filter = nf; else delete a.filter; };
      return [h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })), h("td", {class: "where"}, h("div", {class: "inline"},
        sel(`p-kind-${i}`, iface ? "if" : "m", [["m", "Traffic"], ["if", "sFlow interface"]], (v) => { for (const k of ["metric", "filter", "top_n", "interface", "counter"]) delete a[k];
          if (v === "if") { a.interface = 1; a.counter = "in_bps"; p.unit = "bit/s"; } else { a.metric = "bits_per_s"; p.unit = "bit/s"; } p.data_type = "float"; render(); }),
        ...(iface ? [optNum(`p-if-${i}`, a.interface, (v) => { a.interface = v ?? 1; }, {min: 0, "aria-label": "ifIndex", style: "width:70px;flex:none", title: "Interface index (ifIndex)"}),
            sel(`p-ctr-${i}`, a.counter, FLOW_COUNTERS.map(([k, l]) => [k, l]), (v) => { a.counter = v; const u = FLOW_COUNTERS.find(([k]) => k === v)[2]; if (u) p.unit = u; else delete p.unit; p.data_type = v === "status" ? "string" : "float"; render(); })]
          : [sel(`p-metric-${i}`, a.metric, FLOW_METRICS.map(([k, l]) => [k, l]), (v) => { a.metric = v; const u = FLOW_METRICS.find(([k]) => k === v)[2]; if (u) p.unit = u; else delete p.unit; p.data_type = v.startsWith("top_") ? "string" : "float"; render(); }),
            inp(`p-proto-${i}`, f.protocol ?? "", (v) => { setF("protocol", /^\d+$/.test(v.trim()) ? Number(v) : v.trim().toLowerCase()); }, {placeholder: "protocol", style: "width:80px;flex:none", "aria-label": "Protocol"}),
            inp(`p-fhost-${i}`, f.host ?? "", (v) => { setF("host", v.trim()); }, {placeholder: "host / subnet", style: "width:130px;flex:none", class: "mono", "aria-label": "Host or subnet"}),
            optNum(`p-fport-${i}`, f.port, (v) => { setF("port", v); }, {min: 0, max: 65535, placeholder: "port", style: "width:70px;flex:none", "aria-label": "Port"})])))];
    }
    if (t === "websocket") {
      const m = (a.match || [])[0];
      return [h("td", {class: "where"}, h("div", {class: "inline"},
        inp(`p-match-${i}`, m ? `${m.pointer} = ${m.equals}` : "", (v) => { const x = v.split("="); if (x.length > 1 && x[0].trim()) a.match = [{pointer: x[0].trim(), equals: x.slice(1).join("=").trim()}]; else delete a.match; },
          {placeholder: "/type = telemetry", class: "mono", style: "width:170px;flex:none", "aria-label": "Message filter"}),
        inp(`p-ptr-${i}`, a.pointer, (v) => { a.pointer = v.trim(); }, {placeholder: "/values/flow", class: PTR_RE.test(a.pointer || "") ? "mono" : "mono invalid", "aria-label": "Value pointer"}),
        inp(`p-tptr-${i}`, a.time_pointer, (v) => { setOpt(a, "time_pointer", v.trim() || undefined); }, {placeholder: "time pointer", class: "mono", style: "width:110px;flex:none", "aria-label": "Time pointer"})))];
    }
    if ((st.cfg.connection.mode || "gnmi") === "gnmi") {
      return [h("td", {class: "where"}, h("div", {class: "inline"},
        inp(`p-path-${i}`, a.path, (v) => { a.path = v.trim(); }, {placeholder: "/interfaces/interface[name=Ethernet1]/state/counters/in-octets", class: GNMI_PATH_RE.test(a.path || "") ? "mono" : "mono invalid", "aria-label": "gNMI path"}),
        sel(`p-gmode-${i}`, a.mode || "sample", [["sample", "sample"], ["on_change", "on change"], ["target_defined", "target defined"]], (v) => { if (v === "sample") delete a.mode; else { a.mode = v; delete a.sample_interval_ms; } render(); }),
        (a.mode || "sample") === "sample" ? optNum(`p-int-${i}`, a.sample_interval_ms, (v) => { setOpt(a, "sample_interval_ms", v); }, {min: 100, placeholder: "ms", style: "width:80px;flex:none", "aria-label": "Sample interval (ms)"}) : null,
        h("label", {class: "check small", title: "Publish the per-second change of a counter"}, h("input", {type: "checkbox", id: `p-rate-${i}`, checked: Boolean(a.rate),
          onchange: (e) => { if (e.target.checked) { a.rate = true; p.data_type = "float"; } else { delete a.rate; delete a.rate_factor; } render(); }}), " rate"),
        a.rate ? sel(`p-rf-${i}`, a.rate_factor ?? 1, [[1, "/s"], [8, "×8 (octets → bit/s)"]], (v) => { if (Number(v) === 1) delete a.rate_factor; else a.rate_factor = Number(v); p.unit = Number(v) === 8 ? "bit/s" : p.unit; }) : null))];
    }
    let req = "";
    try { req = a.request ? JSON.stringify(a.request) : ""; } catch (e) { req = ""; }
    return [h("td", {class: "where"}, h("div", {class: "inline"},
      inp(`p-method-${i}`, a.method, (v) => { a.method = v.trim(); }, {placeholder: "package.Service/GetThing", class: GRPC_READ_RE.test(a.method || "") ? "mono" : "mono invalid", "aria-label": "Method",
        title: "A read method: its name starts with Get, List, Read, Query, Search, Watch, Stream …"}),
      inp(`p-req-${i}`, req, (v) => { const t = v.trim(); if (!t) { delete a.request; return; } try { const o = JSON.parse(t); if (o && typeof o === "object" && !Array.isArray(o)) a.request = o; } catch (e) { /* keep typing */ } },
        {placeholder: '{"id": "TK-1"}', class: "mono", style: "width:150px;flex:none", "aria-label": "Request (JSON)"}),
      inp(`p-ptr-${i}`, a.pointer, (v) => { a.pointer = v.trim(); }, {placeholder: "/level_m", class: PTR_RE.test(a.pointer || "") ? "mono" : "mono invalid", style: "width:170px;flex:none", "aria-label": "Value pointer"})))];
  }
  function itBlankPoint() {
    const c = st.cfg, last = c.points.at(-1)?.address;
    if (c.type === "flow") { const ds = c.connection.devices || []; return {address: {device: last?.device || ds[0]?.id, metric: "bits_per_s"}, data_type: "float", unit: "bit/s"}; }
    if (c.type === "websocket") return {address: {pointer: "/", ...(last?.match ? {match: last.match.map((m) => ({...m}))} : {})}, data_type: "float"};
    if ((c.connection.mode || "gnmi") === "gnmi") return {address: {path: "/"}, data_type: "float"};
    return {address: {method: last?.method || "", ...(last?.request ? {request: {...last.request}} : {}), pointer: "/"}, data_type: "float"};
  }
  function step3it() {
    const c = st.cfg, t = c.type, gnmi = t === "grpc" && (c.connection.mode || "gnmi") === "gnmi", devs = (c.connection.devices || []).map((d) => [d.id, d.name ? `${d.id} · ${d.name}` : d.id]);
    const canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...itWhereCell(p, i, devs), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const help = t === "flow" ? "Browse lists the exporters that sent (and unknown ones to add), then per exporter its traffic metrics, the busiest services and the sFlow interfaces, with samples."
      : t === "websocket" ? "Browse listens a few seconds and groups the messages by kind (type, event, channel …); open a kind to add its values with the filter that selects it."
      : gnmi ? "Browse walks the target's tree with gNMI Get (containers, list entries, leaves with samples); counters are suggested as rates."
      : "Browse lists the services the server describes, their methods (read methods only can be opened) and, for a method, the values of its answer.";
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...itBlankPoint()}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover(t === "websocket" ? {listen_s: 5} : {}); }}, st.browse?.busy ? "Reading…" : t === "flow" ? "Browse exporters" : t === "websocket" ? "Listen and browse" : gnmi ? "Browse paths" : "Browse services"),
      h("span", {class: "muted small"}, help));
    const where = t === "flow" ? "Measure" : t === "websocket" ? "Message filter · value pointer · time pointer" : gnmi ? "Path · mode · interval · rate" : "Method · request · value pointer";
    const head = t === "flow" ? ["Tag ID", "Exporter", where] : ["Tag ID", where];
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable([...head, "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows,
        [...(t === "flow" ? [200, 140, 520] : [210, 620]), 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addItFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const base = t === "flow" ? `${a.device}-${a.metric || `if${a.interface}-${a.counter}`}${a.filter ? "-" + Object.values(a.filter).join("-") : ""}`
      : t === "websocket" ? `${(a.match || [])[0]?.equals || "msg"}-${a.pointer}`
      : a.path ? a.path.split("/").slice(-3).join("-") : `${(a.method || "").split("/").pop()}-${a.pointer}`;
    p.tag_id = uniqueTag(base.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "value");
    p.data_type = item.data_type || "float";
    if (a.rate && a.path && /octets$/.test(a.path)) { a.rate_factor = 8; p.unit = "bit/s"; }
    if (item.info?.unit && numeric(p)) p.unit = item.info.unit;
  }
  const itDeviceKey = (d) => `${d.host}|${d.source_id ?? ""}`;
  const itFoundText = (inf) => ` · ${inf.kind || "?"}${inf.source_id !== undefined ? ` · source ${inf.source_id}` : ""} · ${inf.count || 1} datagram(s) · not recorded until added`;

  // ---------------- step 2 and 3: vehicles, marine and fleet — CAN (J1939, DBC, CANopen), NMEA 2000, AIS, Teltonika (spec 15.37–15.40)
  const VM_TYPES = new Set(["can", "nmea2000", "ais", "teltonika"]);
  const VM_LABEL = {can: "CAN", nmea2000: "NMEA 2000", ais: "AIS", teltonika: "Teltonika"};
  const J1939_SPNS = [[190, "Engine speed", "rpm"], [110, "Engine coolant temperature", "°C"], [100, "Engine oil pressure", "kPa"], [175, "Engine oil temperature", "°C"],
    [92, "Engine load at current speed", "%"], [513, "Actual engine torque", "%"], [91, "Accelerator pedal position", "%"], [183, "Engine fuel rate", "L/h"],
    [247, "Engine total hours (on request)", "h"], [250, "Engine total fuel used (on request)", "L"], [84, "Wheel-based vehicle speed", "km/h"],
    [96, "Fuel level 1", "%"], [168, "Battery potential", "V"], [167, "Charging system voltage", "V"], [102, "Intake manifold pressure (boost)", "kPa"],
    [105, "Intake manifold temperature", "°C"], [173, "Exhaust gas temperature", "°C"], [108, "Barometric pressure", "kPa"], [171, "Ambient air temperature", "°C"],
    [94, "Fuel delivery pressure", "kPa"], [98, "Engine oil level", "%"], [111, "Coolant level", "%"], [245, "Total vehicle distance (on request)", "km"],
    [1761, "DEF tank level", "%"], [2440, "Generator voltage L-L", "V"], [2441, "Generator voltage L-N", "V"], [2436, "Generator frequency", "Hz"],
    [2448, "Generator current", "A"], [2452, "Generator real power", "W"], [2456, "Generator apparent power", "VA"]];
  const DM1_FIELDS = [["active_count", "DM1 · number of active faults", "int"], ["dtcs", "DM1 · active faults (SPN/FMI)", "string"], ["lamp_mil", "DM1 · malfunction lamp", "bool"],
    ["lamp_red", "DM1 · red stop lamp", "bool"], ["lamp_amber", "DM1 · amber warning lamp", "bool"], ["lamp_protect", "DM1 · protect lamp", "bool"]];
  const ON_REQUEST = [[65253, "65253 HOURS · engine hours"], [65257, "65257 LFC · fuel consumption"], [65248, "65248 VD · vehicle distance"], [65259, "65259 CI · component identification"]];
  const CO_KINDS = ["u8", "i8", "u16", "i16", "u32", "i32", "f32", "string"];
  const N2K_PGNS = {127488: ["Engine, rapid", ["speed", "boost_pressure", "tilt_trim"], true], 127489: ["Engine, dynamic", ["oil_pressure", "oil_temperature", "temperature",
      "alternator_potential", "fuel_rate", "total_hours", "coolant_pressure", "fuel_pressure", "load", "torque"], true],
    127505: ["Fluid level", ["level", "capacity", "fluid_type"], true], 127508: ["Battery status", ["voltage", "current", "temperature"], true],
    129025: ["Position, rapid", ["latitude", "longitude"], false], 129026: ["COG and SOG", ["cog", "sog"], false],
    129029: ["GNSS position", ["latitude", "longitude", "altitude", "satellites", "hdop", "pdop", "method"], false], 127250: ["Heading", ["heading", "deviation", "variation"], false],
    127257: ["Attitude", ["yaw", "pitch", "roll"], false], 127245: ["Rudder", ["position", "angle_order"], true], 128259: ["Speed", ["speed_water", "speed_ground"], false],
    128267: ["Water depth", ["depth", "offset"], false], 130306: ["Wind", ["wind_speed", "wind_angle", "reference"], false],
    130310: ["Environment", ["water_temperature", "air_temperature", "pressure"], false], 130312: ["Temperature", ["temperature", "set_temperature", "source"], true],
    130314: ["Pressure", ["pressure"], true], 130316: ["Temperature, extended", ["temperature", "set_temperature"], true]};
  const N2K_TEXT = new Set(["fluid_type", "method", "reference", "source"]);
  const FLUIDS = ["fuel", "fresh water", "waste water", "live well", "oil", "black water", "fuel (gasoline)"];
  const AIS_VESSEL_FIELDS = [["latitude", "Latitude"], ["longitude", "Longitude"], ["sog", "Speed over ground (kn)"], ["cog", "Course over ground"], ["heading", "Heading"],
    ["nav_status", "Navigational status"], ["name", "Name"], ["callsign", "Call sign"], ["imo", "IMO number"], ["ship_type", "Ship type"], ["destination", "Destination"],
    ["eta", "ETA"], ["draught", "Draught (m)"], ["length", "Length (m)"], ["beam", "Beam (m)"], ["rot", "Rate of turn"]];
  const AIS_RX_FIELDS = [["vessels", "Vessels in range (10 min)"], ["messages_per_min", "Messages per minute"], ["bad_sentences", "Sentences with a bad checksum"]];
  const AIS_TEXT = new Set(["nav_status", "name", "callsign", "ship_type", "destination", "eta"]);
  const TEL_GPS = [["latitude", "Latitude"], ["longitude", "Longitude"], ["speed", "GPS speed (km/h)"], ["angle", "Heading"], ["altitude", "Altitude"], ["satellites", "Satellites"]];
  const TEL_IO = [[239, "Ignition"], [240, "Movement"], [66, "External voltage (V)"], [67, "Battery voltage (V)"], [16, "Total odometer (km)"], [24, "Speed (km/h)"],
    [89, "Fuel level CAN (%)"], [84, "Fuel level CAN (L)"], [85, "Engine RPM (CAN)"], [110, "Fuel rate CAN (L/h)"], [83, "Fuel consumed CAN (L)"], [87, "Total mileage CAN (km)"],
    [72, "Dallas temperature 1 (°C)"], [73, "Dallas temperature 2 (°C)"], [21, "GSM signal"], [1, "Digital input 1"], [9, "Analog input 1 (V)"], [113, "Battery level (%)"],
    [236, "Alarm (SOS)"], [255, "Overspeeding"], [247, "Crash detection"], [249, "Jamming"]];
  const vmText = (t, a) => t === "can" ? a.dm1 === "dtcs" || a.field === "state" || a.data_kind === "string"
    : t === "nmea2000" ? N2K_TEXT.has(a.field) : t === "ais" ? AIS_TEXT.has(a.field) : false;
  const canKind = (d) => d?.kind || "j1939";
  const hex = (n, w) => (Number(n) || 0).toString(16).toUpperCase().padStart(w, "0");
  // a CAN-bus adapter: SocketCAN interface, SLCAN (serial or TCP), CAN-to-Ethernet (TCP or UDP), YDWG RAW, Actisense
  function adapterFields(conn, kinds, defaults) {
    const ad = conn.adapter || defaults.adapter, tr = conn.transport || (ad === "actisense" ? "serial" : "tcp");
    const label = {socketcan: "SocketCAN interface on the edge node", slcan: "SLCAN adapter (CANable, CANUSB …)", canet: "CAN-to-Ethernet gateway (USR-CANET, ZLG, Waveshare)",
      ydraw: "Yacht Devices YDWG / YDEN (RAW)", actisense: "Actisense NGT-1 / NGX"};
    const setAd = (v) => { for (const k of ["interface", "host", "port", "local_port", "serial", "transport", "bitrate"]) delete conn[k];
      conn.adapter = v; if (v === "socketcan") conn.interface = "can0"; else if (v === "actisense") { conn.transport = "serial"; conn.serial = {device: "", baud: 115200}; }
      else { conn.transport = "tcp"; conn.host = ""; conn.port = defaults.port?.[v] || 4001; } render(); };
    const trOpts = ad === "slcan" || ad === "actisense" ? [["serial", "Serial port on the edge node"], ["tcp", "TCP (serial server)"]] : [["tcp", "TCP"], ["udp", "UDP (the gateway sends to the edge node)"]];
    return [field("Adapter", sel("f-adapter", ad, kinds.map((k) => [k, label[k]]), setAd)),
      ...(ad === "socketcan" ? [field("CAN interface", inp("f-iface", conn.interface, (v) => { conn.interface = v.trim(); }, {class: "mono", placeholder: "can0"}),
          "The container needs the edge node's network (or the interface moved into it).")]
        : [field("Connection", sel("f-tr", tr, trOpts, (v) => { conn.transport = v; if (v === "serial") { delete conn.host; delete conn.port; delete conn.local_port; conn.serial = {device: "", baud: ad === "actisense" ? 115200 : 115200}; }
            else { delete conn.serial; conn.host = conn.host || ""; conn.port = conn.port || defaults.port?.[ad] || 4001; if (v === "udp") conn.local_port = conn.port; else delete conn.local_port; } render(); })),
          ...(tr === "serial" ? [field("Serial port", inp("f-serial", conn.serial?.device, (v) => { conn.serial = {...(conn.serial || {}), device: v.trim()}; }, {class: "mono", placeholder: "/dev/ttyUSB0 or COM3"}))]
            : [field(tr === "udp" ? "Gateway IP address" : "Host / IP address", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.70.1.20"}),
                tr === "udp" ? "Datagrams from any other address are dropped." : null),
              field(tr === "udp" ? "Gateway's UDP port" : "Port", optNum("f-port", conn.port, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535})),
              tr === "udp" ? field("Listen on UDP port", optNum("f-local", conn.local_port, (v) => { setOpt(conn, "local_port", v); }, {min: 1024, max: 65535}), "Where the gateway sends its frames.") : null]),
          ad === "slcan" ? field("Bit rate", sel("f-bitrate", conn.bitrate || 250000, [125000, 250000, 500000, 1000000].map((b) => [b, `${b / 1000} kbit/s`]), (v) => { conn.bitrate = Number(v); })) : null])];
  }
  function vmConnection() {
    const t = st.cfg.type;
    if (t === "can") return canConnection();
    if (t === "nmea2000") return n2kConnection();
    if (t === "ais") return aisConnection();
    return telConnection();
  }
  function canConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, ds = conn.devices || (conn.devices = [{id: "engine", kind: "j1939", source_address: 0, name: ""}]);
    const bus = h("fieldset", {}, h("legend", {}, "CAN bus"), h("div", {class: "form-grid"}, ...adapterFields(conn, ["socketcan", "canet", "slcan", "ydraw"], {adapter: "socketcan", port: {canet: 4001, slcan: 4002, ydraw: 1457}})));
    const rows = ds.map((d, i) => { const k = canKind(d);
      return h("tr", {},
        h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
        h("td", {}, sel(`d-kind-${i}`, k, [["j1939", "J1939 ECU"], ["canopen", "CANopen node"], ["frames", "CAN signals (DBC)"]], (v) => {
          delete d.source_address; delete d.node_id; d.kind = v; if (v === "canopen") d.node_id = 1; render(); })),
        h("td", {}, k === "j1939" ? optNum(`d-sa-${i}`, d.source_address, (v) => { setOpt(d, "source_address", v); }, {min: 0, max: 253, placeholder: "any", "aria-label": "Source address"})
          : k === "canopen" ? optNum(`d-node-${i}`, d.node_id, (v) => { setOpt(d, "node_id", v); }, {min: 1, max: 127, "aria-label": "Node ID", class: d.node_id ? "" : "invalid"}) : h("span", {class: "muted"}, "—")),
        h("td", {}, optNum(`d-sil-${i}`, d.silence_s, (v) => { setOpt(d, "silence_s", v); }, {min: 1, max: 86400, placeholder: "10", "aria-label": "Silent after"})),
        h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "e.g. Genset 1 engine"})),
        h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)); });
    const devices = h("fieldset", {}, h("legend", {}, "Devices on the bus"),
      h("p", {class: "muted small"}, "A J1939 ECU by its source address (0 = engine, 3 = transmission, 23 = instrument cluster …); a CANopen node by its node ID; DBC signals belong to a 'CAN signals' device. Browse in step 3 lists what is on the bus."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Kind", "Address / node", "Silent after (s)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `device-${ds.length + 1}`, kind: "j1939", name: ""}); render(); }}, "Add device"));
    const reqs = conn.request_pgns || [];
    const requests = h("fieldset", {}, h("legend", {}, "J1939 values sent only on request"),
      h("p", {class: "muted small"}, "Engine hours, total fuel and distance are usually sent only when asked. Each request is one read-only Request PGN (59904) frame; without requests the bus is opened listen-only."),
      reqs.length ? h("table", {class: "grid compact"}, h("tbody", {}, reqs.map((r, i) => h("tr", {},
        h("td", {}, sel(`r-pgn-${i}`, r.pgn, ON_REQUEST.concat(ON_REQUEST.some(([p]) => p === r.pgn) ? [] : [[r.pgn, String(r.pgn)]]), (v) => { r.pgn = Number(v); })),
        h("td", {}, sel(`r-dev-${i}`, r.device || "", [["", "global (every ECU)"], ...ds.filter((d) => canKind(d) === "j1939").map((d) => [d.id, d.id])], (v) => { setOpt(r, "device", v || undefined); })),
        h("td", {}, optNum(`r-int-${i}`, r.interval_s, (v) => { setOpt(r, "interval_s", v); }, {min: 1, max: 86400, placeholder: "every 60 s", "aria-label": "Interval"})),
        h("td", {}, h("button", {type: "button", class: "btn ghost", onclick: () => { reqs.splice(i, 1); if (!reqs.length) delete conn.request_pgns; render(); }}, "Remove")))))) : null,
      h("button", {type: "button", class: "btn", id: "add-request", onclick: () => { (conn.request_pgns = reqs).push({pgn: 65253, device: ds.find((d) => canKind(d) === "j1939")?.id, interval_s: 60}); render(); }}, "Request a PGN"));
    const timing = h("fieldset", {}, h("legend", {}, "Publishing"), h("div", {class: "form-grid"},
      field("Publish every (ms)", optNum("f-scan", acq.default_scan_ms ?? 1000, (v) => { acq.default_scan_ms = v ?? 1000; }, {min: 100}), "The newest value of each point, with its frame's time."),
      field("Stale after (s)", optNum("f-stale", conn.stale_s, (v) => { setOpt(conn, "stale_s", v); }, {min: 1, max: 3600, placeholder: "10"}), "A value whose frame stops coming is marked uncertain.")),
      h("p", {class: "muted small"}, "Read-only: the connector listens. It only sends J1939 requests (with one address claim) and CANopen SDO upload requests when configured; never NMT, SYNC, SDO writes, RPDOs or J1939 commands."));
    return [bus, devices, requests, timing];
  }
  function n2kConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition;
    const gw = h("fieldset", {}, h("legend", {}, "NMEA 2000 gateway"), h("div", {class: "form-grid"},
      ...adapterFields(conn, ["ydraw", "actisense", "canet", "slcan", "socketcan"], {adapter: "ydraw", port: {ydraw: 1457, canet: 4001, slcan: 4002, actisense: 50001}}),
      field("Device information", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-requests", checked: Boolean(conn.allow_requests),
        onchange: (e) => { if (e.target.checked) conn.allow_requests = true; else delete conn.allow_requests; }}), " Ask devices for their name and product information when browsing (ISO request)")),
      field("Publish every (ms)", optNum("f-scan", acq.default_scan_ms ?? 1000, (v) => { acq.default_scan_ms = v ?? 1000; }, {min: 100}))),
      h("p", {class: "muted small"}, "Read-only: the connector listens to the network. An Actisense gateway is set to pass every PGN; nothing else is sent unless device information is asked for."));
    return [gw];
  }
  function aisConnection() {
    const conn = st.cfg.connection, mode = conn.mode || "client", ds = conn.devices || (conn.devices = [{id: "receiver", kind: "receiver"}]);
    const setMode = (v) => { for (const k of ["host", "port", "bind_port", "allowed_senders", "serial"]) delete conn[k]; conn.mode = v;
      if (v === "udp") { conn.bind_port = 10110; conn.allowed_senders = []; } else if (v === "serial") conn.serial = {device: "", baud: 38400}; else { conn.host = ""; conn.port = 5631; } render(); };
    const feed = h("fieldset", {}, h("legend", {}, "AIS receiver"), h("div", {class: "form-grid"},
      field("Connection", sel("f-mode", mode, [["client", "Connect to the receiver's TCP port"], ["udp", "The receiver sends UDP to the edge node"], ["serial", "Serial port (38400 baud)"]], setMode)),
      ...(mode === "client" ? [field("Host / IP address", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.80.0.5"})),
          field("Port", optNum("f-port", conn.port, (v) => { setOpt(conn, "port", v); }, {min: 1, max: 65535}))]
        : mode === "udp" ? [field("Listen on UDP port", optNum("f-bind-port", conn.bind_port, (v) => { setOpt(conn, "bind_port", v); }, {min: 1024, max: 65535})),
          field("Accept datagrams from", inp("f-senders", (conn.allowed_senders || []).join(", "), (v) => { conn.allowed_senders = v.split(/[ ,;]+/).filter(Boolean); },
            {placeholder: "receiver IP address(es)", class: (conn.allowed_senders || []).length ? "mono" : "mono invalid"}))]
        : [field("Serial port", inp("f-serial", conn.serial?.device, (v) => { conn.serial = {...(conn.serial || {}), device: v.trim()}; }, {class: "mono", placeholder: "/dev/ttyUSB0"}))])));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, sel(`d-kind-${i}`, d.kind || "vessel", [["vessel", "Vessel"], ["receiver", "The receiver itself"]], (v) => { if (v === "receiver") { d.kind = v; delete d.mmsi; } else { delete d.kind; d.mmsi = undefined; } render(); })),
      h("td", {}, (d.kind || "vessel") === "vessel" ? optNum(`d-mmsi-${i}`, d.mmsi, (v) => { setOpt(d, "mmsi", v); }, {min: 1, max: 999999999, placeholder: "9 digits", "aria-label": "MMSI", class: d.mmsi ? "mono" : "mono invalid"}) : h("span", {class: "muted"}, "—")),
      h("td", {}, optNum(`d-sil-${i}`, d.silence_s, (v) => { setOpt(d, "silence_s", v); }, {min: 5, max: 604800, placeholder: (d.kind || "vessel") === "vessel" ? "600" : "60", "aria-label": "Silent after"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const vessels = h("fieldset", {}, h("legend", {}, "Vessels to follow"),
      h("p", {class: "muted small"}, "Vessels by MMSI (9 digits). In step 3 Browse lists every vessel, station and buoy heard, and adds them with one click. Receive only: nothing is sent to the receiver."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Device ID", "Kind", "MMSI", "Silent after (s)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `vessel-${ds.length + 1}`, mmsi: undefined, name: ""}); render(); }}, "Add vessel"));
    return [feed, vessels];
  }
  function telConnection() {
    const conn = st.cfg.connection, ds = conn.devices || (conn.devices = [{id: "tracker-1", imei: "", name: ""}]);
    const srv = h("fieldset", {}, h("legend", {}, "Tracker server (the trackers connect to the edge node)"), h("div", {class: "form-grid"},
      field("Listen on TCP port", optNum("f-bind-port", conn.bind_port ?? 5027, (v) => { setOpt(conn, "bind_port", v); }, {min: 1024, max: 65535}),
        "Set the edge node's public address and this port as the server in the Teltonika Configurator (GPRS → Server settings, TCP, Codec 8 or 8E)."),
      field("Accept connections from", inp("f-nets", (conn.allowed_networks || []).join(", "), (v) => { const n = v.split(/[ ,;]+/).filter(Boolean); if (n.length) conn.allowed_networks = n; else delete conn.allowed_networks; },
        {class: "mono", placeholder: "any (e.g. the APN's 10.64.0.0/10)"}), "Trackers are identified by IMEI; unknown IMEIs are refused.")));
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Tracker ${i + 1} ID`})),
      h("td", {}, inp(`d-imei-${i}`, d.imei, (v) => { d.imei = v.trim(); }, {"aria-label": `Tracker ${i + 1} IMEI`, placeholder: "15 digits", class: /^\d{15}$/.test(d.imei || "") ? "mono" : "mono invalid"})),
      h("td", {}, optNum(`d-sil-${i}`, d.silence_s, (v) => { setOpt(d, "silence_s", v); }, {min: 2, max: 604800, placeholder: "900", "aria-label": "Silent after"})),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Tracker ${i + 1} name`, placeholder: "e.g. Truck 07"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const trackers = h("fieldset", {}, h("legend", {}, "Trackers"),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Tracker ID", "IMEI", "Silent after (s)", "Name", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `tracker-${ds.length + 1}`, imei: "", name: ""}); render(); }}, "Add tracker"),
      h("p", {class: "muted small"}, "Read-only: the connector only answers what the protocol requires (accept or refuse the IMEI, count the records received); it never sends commands to trackers."));
    return [srv, trackers];
  }
  function vmComplete(c) {
    const conn = c.connection, ds = conn.devices || [], ad = conn.adapter;
    const adapterOk = () => ad === "socketcan" ? /^[A-Za-z0-9_.:-]{1,15}$/.test(conn.interface || "") : (conn.transport || (ad === "actisense" ? "serial" : "tcp")) === "serial" ? Boolean(conn.serial?.device)
      : Boolean(conn.host) && Number(conn.port) >= 1 && (conn.transport !== "udp" || Number(conn.local_port) >= 1);
    if (c.type === "can") return adapterOk() && ds.length > 0 && ds.every((d) => d.id && (canKind(d) !== "canopen" || Number(d.node_id) >= 1));
    if (c.type === "nmea2000") return adapterOk();
    if (c.type === "ais") { const m = conn.mode || "client";
      return (m === "client" ? Boolean(conn.host) && Number(conn.port) >= 1 : m === "udp" ? Number(conn.bind_port) >= 1 && (conn.allowed_senders || []).length > 0 : Boolean(conn.serial?.device))
        && ds.length > 0 && ds.every((d) => d.id && (d.kind === "receiver" || Number(d.mmsi) >= 1)); }
    return Number(conn.bind_port ?? 5027) >= 1024 && ds.length > 0 && ds.every((d) => d.id && /^\d{15}$/.test(d.imei || ""));
  }
  const adapterText = (conn) => conn.adapter === "socketcan" ? `SocketCAN ${conn.interface}` : `${({slcan: "SLCAN", canet: "CAN-to-Ethernet", ydraw: "YDWG RAW", actisense: "Actisense"})[conn.adapter] || conn.adapter} `
    + ((conn.transport || (conn.adapter === "actisense" ? "serial" : "tcp")) === "serial" ? conn.serial?.device : `${conn.transport === "udp" ? "UDP " : ""}${conn.host}:${conn.port}`);
  function vmSummary(c) {
    const conn = c.connection;
    if (c.type === "can") return `CAN · ${adapterText(conn)} · ${(conn.request_pgns || []).length ? `${conn.request_pgns.length} J1939 request(s)` : "listen-only"} · publish every ${c.acquisition.default_scan_ms / 1000} s`;
    if (c.type === "nmea2000") return `NMEA 2000 · ${adapterText(conn)} · listen only${conn.allow_requests ? " (device information on request)" : ""}`;
    if (c.type === "ais") return `AIS · ${(conn.mode || "client") === "client" ? `${conn.host}:${conn.port}` : conn.mode === "udp" ? `UDP ${conn.bind_port} from ${(conn.allowed_senders || []).join(", ")}` : conn.serial?.device} · receive only`;
    return `Teltonika · trackers connect to TCP ${conn.bind_port ?? 5027}${conn.allowed_networks ? ` from ${conn.allowed_networks.join(", ")}` : ""} · records acknowledged, no commands`;
  }
  function vmDevicesSummary(c) {
    const ds = c.connection.devices || [];
    if (c.type === "can") return ds.map((d) => `${d.id} (${canKind(d) === "j1939" ? `J1939 ${d.source_address ?? "any source"}` : canKind(d) === "canopen" ? `CANopen node ${d.node_id}` : "DBC signals"})`).join(", ");
    if (c.type === "nmea2000") return "The NMEA 2000 network";
    if (c.type === "ais") return ds.map((d) => d.kind === "receiver" ? `${d.id} (receiver)` : `${d.id} (MMSI ${d.mmsi})`).join(", ");
    return ds.map((d) => `${d.id} (IMEI ${d.imei})`).join(", ");
  }
  function vmOkText(d) {
    const i = d.info || {}, t = st.cfg.type;
    if (t === "can") return i.pgns !== undefined ? `Heard · ${i.pgns} PGN(s): ${(i.known || []).join(", ")}${i.active_dtcs ? ` · ${i.active_dtcs} active fault(s)` : ""}`
      : i.state !== undefined || i.tpdos ? `Node ${i.state || "heard"}${(i.tpdos || []).length ? ` · TPDO ${i.tpdos.join(", ")}` : ""}${i.name ? ` · ${i.name}` : ""}${i.vendor_id ? ` · vendor ${i.vendor_id}` : ""}`
      : `Bus active · ${i.frames} frame(s) · ${i.identifiers_heard ?? 0} of ${i.identifiers_configured ?? 0} configured identifier(s) heard`;
    if (t === "nmea2000") return `Listening · ${i.messages} message(s) from ${i.devices} device(s) · ${i.pgns} PGN(s)${(i.not_heard || []).length ? ` · not heard: ${i.not_heard.join(", ")}` : ""}`;
    if (t === "ais") return d.id && i.sentences !== undefined ? `Receiving · ${i.sentences} sentence(s), ${i.vessels} vessel(s)${i.bad_checksum ? ` · ${i.bad_checksum} bad` : ""}`
      : `Heard · ${i.name || "unnamed"} · ${i.class || ""} ${i.ship_type || ""} · ${i.latitude?.toFixed?.(4)}, ${i.longitude?.toFixed?.(4)}${i.sog !== undefined ? ` · ${i.sog} kn` : ""}${i.destination ? ` → ${i.destination}` : ""}`;
    return `Reported · ${i.last_record} · ${i.latitude?.toFixed?.(5)}, ${i.longitude?.toFixed?.(5)} · ${i.speed} km/h · ${i.satellites} satellites · ${i.io_elements} IO element(s)`;
  }
  function vmUseDemo(d) {
    const c = st.cfg, conn = c.connection;
    for (const k of Object.keys(conn)) delete conn[k];
    Object.assign(conn, JSON.parse(JSON.stringify(d.connection)));
    Object.assign(st.secrets, d.secrets || {});
    if (d.tags && !c.points.length) d.tags.forEach((x) => c.points.push({tag_id: uniqueTag(x.name), address: {...(conn.devices && !("pgn" in x.address) ? {device: conn.devices[0].id} : {}), ...x.address}, data_type: x.data_type, ...(x.unit ? {unit: x.unit} : {})}));
  }
  function vmWhereCell(p, i, devs) {
    const a = p.address, t = st.cfg.type, ds = st.cfg.connection.devices || [];
    const devSel = sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; vmResetAddress(p, ds.find((x) => x.id === v)); render(); });
    if (t === "can") {
      const d = ds.find((x) => x.id === a.device), k = canKind(d);
      if (k === "j1939") {
        const what = "dm1" in a ? `dm1:${a.dm1}` : "spn" in a ? `spn:${a.spn}` : "custom";
        return [h("td", {}, devSel), h("td", {class: "where"}, h("div", {class: "inline"},
          sel(`p-what-${i}`, what, [...J1939_SPNS.map(([n, label, u]) => [`spn:${n}`, `SPN ${n} · ${label}`]), ...DM1_FIELDS.map(([f, label]) => [`dm1:${f}`, label]),
            ...(what.startsWith("spn:") && !J1939_SPNS.some(([n]) => `spn:${n}` === what) ? [[what, what.replace(":", " ")]] : []), ["custom", "Other parameter (PGN, bits)"]], (v) => {
            for (const k2 of ["spn", "dm1", "pgn", "start_bit", "length", "factor", "offset", "signed"]) delete a[k2];
            if (v.startsWith("spn:")) { a.spn = Number(v.slice(4)); const s = J1939_SPNS.find(([n]) => n === a.spn); p.data_type = "float"; if (s?.[2]) p.unit = s[2]; else delete p.unit; }
            else if (v.startsWith("dm1:")) { a.dm1 = v.slice(4); p.data_type = DM1_FIELDS.find(([f]) => f === a.dm1)[2]; delete p.unit; }
            else Object.assign(a, {pgn: 65280, start_bit: 0, length: 8, factor: 1, offset: 0});
            render(); }),
          what === "custom" ? [optNum(`p-pgn-${i}`, a.pgn, (v) => { a.pgn = v; }, {min: 0, max: 262143, "aria-label": "PGN", style: "width:84px;flex:none", placeholder: "PGN"}),
            optNum(`p-sb-${i}`, a.start_bit, (v) => { a.start_bit = v ?? 0; }, {min: 0, "aria-label": "Start bit", style: "width:64px;flex:none", placeholder: "bit"}),
            optNum(`p-len-${i}`, a.length, (v) => { a.length = v ?? 8; }, {min: 1, max: 64, "aria-label": "Length", style: "width:56px;flex:none", placeholder: "len"}),
            inp(`p-fac-${i}`, a.factor ?? 1, (v) => { a.factor = Number(v); }, {type: "number", step: "any", "aria-label": "Factor", style: "width:70px;flex:none"}),
            inp(`p-off-${i}`, a.offset ?? 0, (v) => { a.offset = Number(v); }, {type: "number", step: "any", "aria-label": "Offset", style: "width:70px;flex:none"})] : null))];
      }
      if (k === "canopen") {
        const what = "pdo" in a ? "pdo" : "index" in a ? "sdo" : "state";
        return [h("td", {}, devSel), h("td", {class: "where"}, h("div", {class: "inline"},
          sel(`p-co-${i}`, what, [["pdo", "TPDO signal"], ["sdo", "Object (SDO read)"], ["state", "Node state"]], (v) => {
            for (const k2 of ["pdo", "start_bit", "length", "signed", "float", "index", "subindex", "data_kind", "field"]) delete a[k2];
            if (v === "pdo") Object.assign(a, {pdo: 1, start_bit: 0, length: 16, signed: true}); else if (v === "sdo") Object.assign(a, {index: 0x1008, subindex: 0, data_kind: "string"}); else a.field = "state";
            p.data_type = v === "pdo" ? "int" : "string"; render(); }),
          what === "pdo" ? [sel(`p-pdo-${i}`, a.pdo, [1, 2, 3, 4].map((n) => [n, `TPDO${n}`]), (v) => { a.pdo = Number(v); }),
            optNum(`p-sb-${i}`, a.start_bit, (v) => { a.start_bit = v ?? 0; }, {min: 0, max: 63, "aria-label": "Start bit", style: "width:64px;flex:none"}),
            optNum(`p-len-${i}`, a.length, (v) => { a.length = v ?? 16; }, {min: 1, max: 64, "aria-label": "Length", style: "width:56px;flex:none"})]
            : what === "sdo" ? [inp(`p-idx-${i}`, hex(a.index, 4), (v) => { a.index = parseInt(v, 16) || 0; }, {"aria-label": "Index (hex)", class: "mono", style: "width:70px;flex:none"}),
              optNum(`p-sub-${i}`, a.subindex, (v) => { a.subindex = v ?? 0; }, {min: 0, max: 255, "aria-label": "Sub-index", style: "width:56px;flex:none"}),
              sel(`p-kind-${i}`, a.data_kind || "u16", CO_KINDS.map((x) => [x, x]), (v) => { a.data_kind = v; p.data_type = v === "string" ? "string" : v === "f32" ? "float" : "int"; render(); })] : null))];
      }
      return [h("td", {}, devSel), h("td", {class: "where"}, h("div", {class: "inline"},
        inp(`p-cid-${i}`, hex(a.can_id, a.extended ? 8 : 3), (v) => { a.can_id = parseInt(v, 16) || 0; }, {"aria-label": "CAN identifier (hex)", class: "mono", style: "width:96px;flex:none"}),
        sel(`p-ext-${i}`, a.extended ? "1" : "0", [["0", "11-bit"], ["1", "29-bit"]], (v) => { a.extended = v === "1"; render(); }),
        optNum(`p-sb-${i}`, a.start_bit, (v) => { a.start_bit = v ?? 0; }, {min: 0, max: 63, "aria-label": "Start bit", style: "width:56px;flex:none"}),
        optNum(`p-len-${i}`, a.length, (v) => { a.length = v ?? 8; }, {min: 1, max: 64, "aria-label": "Length", style: "width:52px;flex:none"}),
        sel(`p-bo-${i}`, a.byte_order || "little_endian", [["little_endian", "Intel"], ["big_endian", "Motorola"]], (v) => { a.byte_order = v; }),
        inp(`p-fac-${i}`, a.factor ?? 1, (v) => { a.factor = Number(v); }, {type: "number", step: "any", "aria-label": "Factor", style: "width:64px;flex:none"})))];
    }
    if (t === "nmea2000") {
      const pg = N2K_PGNS[a.pgn];
      return [h("td", {}, sel(`p-pgn-${i}`, a.pgn, Object.entries(N2K_PGNS).map(([n, [label]]) => [Number(n), `${n} · ${label}`]).concat(pg ? [] : [[a.pgn, String(a.pgn)]]), (v) => {
          a.pgn = Number(v); a.field = N2K_PGNS[a.pgn][1][0]; if (!N2K_PGNS[a.pgn][2]) delete a.instance; else a.instance = a.instance ?? 0; if (a.pgn !== 127505) delete a.match;
          p.data_type = N2K_TEXT.has(a.field) ? "string" : "float"; render(); })),
        h("td", {class: "where"}, h("div", {class: "inline"},
          sel(`p-field-${i}`, a.field, (pg ? pg[1] : [a.field]).map((f) => [f, f.replace(/_/g, " ")]), (v) => { a.field = v; p.data_type = N2K_TEXT.has(v) ? "string" : "float"; render(); }),
          pg?.[2] ? optNum(`p-inst-${i}`, a.instance, (v) => { setOpt(a, "instance", v); }, {min: 0, max: 255, placeholder: "instance", "aria-label": "Instance", style: "width:80px;flex:none"}) : null,
          a.pgn === 127505 ? sel(`p-fluid-${i}`, a.match?.fluid_type || "", [["", "any fluid"], ...FLUIDS.map((f) => [f, f])], (v) => { if (v) a.match = {fluid_type: v}; else delete a.match; }) : null))];
    }
    if (t === "ais") {
      const d = ds.find((x) => x.id === a.device), fields = d?.kind === "receiver" ? AIS_RX_FIELDS : AIS_VESSEL_FIELDS;
      return [h("td", {}, devSel), h("td", {}, sel(`p-field-${i}`, a.field, fields, (v) => { a.field = v; p.data_type = AIS_TEXT.has(v) ? "string" : d?.kind === "receiver" || v === "imo" ? "int" : "float"; render(); }))];
    }
    const gps = "field" in a;
    return [h("td", {}, devSel), h("td", {class: "where"}, h("div", {class: "inline"},
      sel(`p-tel-${i}`, gps ? `f:${a.field}` : TEL_IO.some(([n]) => n === a.io) ? `io:${a.io}` : "io:other", [...TEL_GPS.map(([f, l]) => [`f:${f}`, l]), ...TEL_IO.map(([n, l]) => [`io:${n}`, `IO ${n} · ${l}`]), ["io:other", "Other IO element"]], (v) => {
        delete a.field; delete a.io; if (v.startsWith("f:")) a.field = v.slice(2); else a.io = v === "io:other" ? 0 : Number(v.slice(3));
        p.data_type = [239, 240, 1, 236, 247, 249].includes(a.io) ? "bool" : "float"; render(); }),
      !gps && !TEL_IO.some(([n]) => n === a.io) ? optNum(`p-io-${i}`, a.io, (v) => { a.io = v ?? 0; }, {min: 0, max: 65535, "aria-label": "IO id", style: "width:80px;flex:none"}) : null))];
  }
  function vmResetAddress(p, d) {
    const a = p.address, t = st.cfg.type;
    if (t === "can") { const dev = a.device; for (const k of Object.keys(a)) delete a[k]; a.device = dev;
      if (canKind(d) === "j1939") { a.spn = 190; p.data_type = "float"; p.unit = "rpm"; } else if (canKind(d) === "canopen") { Object.assign(a, {pdo: 1, start_bit: 0, length: 16, signed: true}); p.data_type = "int"; delete p.unit; }
      else { Object.assign(a, {can_id: 0x100, extended: false, start_bit: 0, length: 8, byte_order: "little_endian", factor: 1, offset: 0}); p.data_type = "float"; delete p.unit; } }
    if (t === "ais") { a.field = d?.kind === "receiver" ? "vessels" : "latitude"; p.data_type = d?.kind === "receiver" ? "int" : "float"; }
  }
  function vmBlankPoint() {
    const c = st.cfg, t = c.type, ds = c.connection.devices || [], last = c.points.at(-1)?.address;
    if (t === "nmea2000") return {address: {pgn: 129025, field: "latitude"}, data_type: "float"};
    const d = ds.find((x) => x.id === last?.device) || ds[0], p = {address: {device: d?.id}, data_type: "float"};
    if (t === "can") vmResetAddress(p, d);
    else if (t === "ais") vmResetAddress(p, d);
    else p.address.field = "latitude";
    return p;
  }
  function step3vm() {
    const c = st.cfg, t = c.type, devs = (c.connection.devices || []).map((d) => [d.id, d.name ? `${d.id} · ${d.name}` : d.id]);
    const canRead = st.mode === "edit" && st.sourceRunning;
    const head = t === "nmea2000" ? ["PGN", "Field · instance"] : t === "can" ? ["Device", "Parameter / signal / object"] : t === "ais" ? ["Device", "Field"] : ["Tracker", "GPS field or IO element"];
    const widths = t === "nmea2000" ? [230, 300] : t === "can" ? [150, 470] : [170, 260];
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      ...vmWhereCell(p, i, devs), typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const dbcInput = t === "can" ? h("input", {type: "file", id: "dbc-file", accept: ".dbc,text/plain", style: "display:none", onchange: async (e) => {
      const f = e.target.files?.[0]; if (!f) return; const text = await f.text(); st.uaPath = [{path: "dbc", name: `DBC ${f.name}`}]; discover({path: "dbc", dbc: text}); }}) : null;
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const p = vmBlankPoint(); c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), ...p}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover(t === "ais" ? {listen_s: 10} : {}); }},
        st.browse?.busy ? "Listening…" : t === "can" ? "Browse the bus" : t === "nmea2000" ? "Browse the network" : t === "ais" ? "Listen for vessels" : "Browse trackers"),
      t === "can" ? [dbcInput, h("button", {type: "button", class: "btn", id: "import-dbc", onclick: () => document.getElementById("dbc-file").click()}, "Import a DBC file"),
        st.demoDevice?.dbc ? h("button", {type: "button", class: "btn ghost", id: "demo-dbc", onclick: () => { st.uaPath = [{path: "dbc", name: "DBC of the demo body controller"}]; discover({path: "dbc", dbc: st.demoDevice.dbc}); }}, "Use the demo's DBC file") : null] : null,
      h("span", {class: "muted small"}, t === "can" ? "Browse lists the J1939 ECUs and CANopen nodes on the bus, each ECU's parameters with samples, and a CANopen node's identity and TPDO mapping (read by SDO). A DBC file turns into signals you add with one click."
        : t === "nmea2000" ? "Browse lists the PGNs on the network by instance (engine 0 / 1, tank, battery) with their fields and samples, and the devices on the network."
        : t === "ais" ? "Listen hears the vessels, stations and buoys around the receiver for 10 s; add one as a device with one click, then pick its fields."
        : "Browse shows each tracker's last record: GPS fields and every IO element it sends, with names, units and samples. Trackers report every 1–5 minutes."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", ...head, "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [210, ...widths, 110, 70, 70, 70, 70, canRead ? 90 : 10, 44]));
  }
  function addVmFromBrowse(item, p) {
    const a = p.address, t = st.cfg.type;
    const what = t === "can" ? `${a.device}-${a.spn ? `spn${a.spn}` : a.dm1 ? a.dm1 : a.pdo ? `tpdo${a.pdo}-${a.start_bit}` : a.index !== undefined ? `obj-${hex(a.index, 4)}-${a.subindex ?? 0}` : a.field || item.name}`
      : t === "nmea2000" ? `${a.pgn}${a.instance !== undefined ? `-${a.instance}` : ""}-${a.field}` : t === "ais" ? `${a.device}-${a.field}` : `${a.device}-${a.field || `io${a.io}`}`;
    p.tag_id = uniqueTag((t === "can" && item.path?.startsWith("dbc/") ? item.name : what).toLowerCase().replace(/[.:*/ _]+/g, "-"));
    p.data_type = item.data_type || (vmText(t, a) ? "string" : "float");
    if (item.info?.unit && numeric(p)) p.unit = item.info.unit;
  }
  const vmDeviceKey = (d) => st.cfg.type === "can" ? (canKind(d) === "canopen" ? `n${d.node_id}` : `s${d.source_address}`) : st.cfg.type === "ais" ? String(d.mmsi) : d.imei;
  const vmFoundText = (inf) => st.cfg.type === "can" ? ` · ${inf.messages || inf.state || ""}${inf.pgns ? ` · ${inf.pgns} PGN(s)` : ""}`
    : st.cfg.type === "ais" ? ` · ${[inf.class, inf.ship_type, inf.nav_status, inf.destination ? `→ ${inf.destination}` : "", inf.latitude !== undefined ? `${Number(inf.latitude).toFixed(4)}, ${Number(inf.longitude).toFixed(4)}` : ""].filter(Boolean).join(" · ")}`
    : ` · tried to connect from ${inf.peer || "?"} (${inf.count || 1}×) · refused until added`;

  // ---------------- step 2 and 3: native PLC protocols — Siemens S7, Mitsubishi MELSEC, Omron FINS (spec 15.22–15.24)
  const AREA_TYPES = new Set(["s7", "melsec", "fins"]);
  const AREA_SPEC = {
    s7: {label: "Siemens S7", port: 102, re: /^\s*(DB\d{1,5}\.DB[XBWD]\d{1,5}(\.[0-7])?|[IEQAM][BWD]?\d{1,5}(\.[0-7])?|[TCZ]\d{1,5})\s*$/i,
      types: ["", "BOOL", "BYTE", "USINT", "SINT", "CHAR", "WORD", "UINT", "INT", "S5TIME", "DATE", "DWORD", "UDINT", "DINT", "REAL", "TIME", "TOD", "LWORD", "ULINT", "LINT", "LREAL", "STRING"],
      status: "cpu_state", statusLabel: "CPU operating mode", example: "DB1.DBD0, DB1.DBX4.3, MW10, I0.0, T5",
      hint: "Absolute addresses from the program (TIA Portal / STEP 7). S7-1200 / S7-1500: PUT/GET allowed and data blocks without optimized block access.",
      readOnly: "Read-only: the connector only reads (Read Var, SZL). It never writes a variable, stops or starts the CPU, or loads blocks."},
    melsec: {label: "MELSEC", port: 5007, re: /^\s*(STS|STC|STN|SM|SD|SB|SW|TS|TC|TN|CS|CC|CN|DX|DY|ZR|X|Y|M|L|F|V|B|D|W|R|Z)[0-9A-F]{1,7}(\.[0-9A-F])?\s*$/i,
      types: ["", "BOOL", "WORD", "INT", "UINT", "BCD", "DINT", "UDINT", "REAL", "LREAL", "STRING"], example: "D100, D100.F, M10, X1F, W1A0, ZR0, TN5",
      hint: "Devices as in GX Works. X, Y, B, W and ZR numbers are hexadecimal. Two-word values (DINT, REAL) start at the lower device.",
      readOnly: "Read-only: the connector only uses Batch Read and Read CPU Model. It never writes a device or changes RUN / STOP."},
    fins: {label: "Omron FINS", port: 9600, re: /^\s*(DM|D|CIO|WR|W|HR|H|AR|A|E[0-9A-F]{1,2}_)\d{1,5}(\.\d{1,2})?\s*$/i,
      types: ["", "BOOL", "WORD", "INT", "UINT", "BCD", "DINT", "UDINT", "UDINT_BCD", "REAL", "LREAL", "STRING"],
      status: "run_mode", statusLabel: "Operating mode", example: "D100, CIO0.05, W5, H20.1, A262, E0_100",
      hint: "Addresses as in CX-Programmer / Sysmac Studio. Two-word values are lowest word first.",
      readOnly: "Read-only: the connector only uses Memory Area Read and Controller Data / Status Read. It never writes memory or changes the operating mode."}};
  const S7_CPUS = [["s7-300", "S7-300"], ["s7-400", "S7-400"], ["s7-1200", "S7-1200"], ["s7-1500", "S7-1500"], ["et200", "ET 200 CPU"], ["logo", "LOGO!"], ["s7-200", "S7-200 SMART"]];
  const S7_SLOT = {"s7-300": 2, "s7-400": 3, "et200": 2};
  const areaDataType = (t) => ["REAL", "LREAL", "S5TIME"].includes(t) ? "float" : t === "BOOL" ? "bool" : ["STRING", "CHAR"].includes(t) ? "string" : "int";
  function areaDefaultType(type, address) {
    const a = String(address || "").trim().toUpperCase();
    if (type === "s7") return /\.[0-7]$/.test(a) ? "BOOL" : /^DB\d+\.DBD|^[IEQAM]D/.test(a) ? "DINT" : /^DB\d+\.DBW|^[IEQAM]W/.test(a) ? "INT" : /^T/.test(a) ? "S5TIME" : /^[CZ]\d/.test(a) ? "WORD" : "BYTE";
    if (type === "melsec") return /\./.test(a) || /^(STS|STC|SM|SB|TS|TC|CS|CC|DX|DY|X|Y|M|L|F|V|B)[0-9A-F]+$/.test(a) ? "BOOL" : "INT";   // bit devices and word bits
    return /\.\d{1,2}$/.test(a) ? "BOOL" : "INT";
  }
  function areaConnection() {
    const c = st.cfg, t = c.type, spec = AREA_SPEC[t], conn = c.connection, acq = c.acquisition;
    const ds = conn.devices || (conn.devices = [{id: "plc-1", host: "", name: ""}]);
    const head = t === "s7" ? ["Device ID", "IP address", "CPU", "Rack", "Slot", "Connection", "TSAPs (LOGO!, S7-200)", "Name", ""]
      : t === "melsec" ? ["Device ID", "IP address", "Port", "Transport", "Name", ""] : ["Device ID", "IP address", "Port", "Transport", "PLC node", "Name", ""];
    const rows = ds.map((d, i) => h("tr", {},
      h("td", {}, inp(`d-id-${i}`, d.id, (v) => { renameDevice(d.id, v); d.id = v; }, {"aria-label": `Device ${i + 1} ID`})),
      h("td", {}, inp(`d-host-${i}`, d.host, (v) => { d.host = v.trim(); }, {"aria-label": `Device ${i + 1} address`, placeholder: "10.20.2.10"})),
      ...(t === "s7" ? [
        h("td", {}, sel(`d-cpu-${i}`, d.cpu || "", [["", "—"], ...S7_CPUS], (v) => { setOpt(d, "cpu", v); render(); })),
        h("td", {}, optNum(`d-rack-${i}`, d.rack ?? 0, (v) => { if (!v) delete d.rack; else d.rack = v; }, {min: 0, max: 7, "aria-label": `Device ${i + 1} rack`})),
        h("td", {}, optNum(`d-slot-${i}`, d.slot, (v) => { setOpt(d, "slot", v); }, {min: 0, max: 31, placeholder: String(S7_SLOT[d.cpu] ?? 1), "aria-label": `Device ${i + 1} slot`})),
        h("td", {}, sel(`d-ct-${i}`, d.connection_type || "pg", [["pg", "PG"], ["op", "OP"], ["basic", "S7 basic"]], (v) => { if (v === "pg") delete d.connection_type; else d.connection_type = v; })),
        h("td", {}, ["logo", "s7-200"].includes(d.cpu) || d.remote_tsap ? h("span", {class: "tsaps"},
          inp(`d-ltsap-${i}`, d.local_tsap, (v) => { setOpt(d, "local_tsap", v.trim()); }, {class: "mono", style: "width:60px", placeholder: "0100", "aria-label": "Local TSAP"}), " → ",
          inp(`d-rtsap-${i}`, d.remote_tsap, (v) => { setOpt(d, "remote_tsap", v.trim()); }, {class: "mono", style: "width:60px", placeholder: "0200", "aria-label": "Remote TSAP"}))
          : h("span", {class: "muted small"}, "from rack / slot"))] : [
        h("td", {}, optNum(`d-port-${i}`, d.port ?? spec.port, (v) => { if (!v || v === spec.port) delete d.port; else d.port = v; }, {min: 1, max: 65535, "aria-label": `Device ${i + 1} port`})),
        h("td", {}, sel(`d-tr-${i}`, d.transport || (t === "melsec" ? "tcp" : "udp"), [["tcp", "TCP"], ["udp", "UDP"]], (v) => { d.transport = v; })),
        ...(t === "fins" ? [h("td", {}, optNum(`d-node-${i}`, d.dest_node, (v) => { setOpt(d, "dest_node", v); }, {min: 0, max: 254, placeholder: "auto", "aria-label": `Device ${i + 1} FINS node`}))] : [])]),
      h("td", {}, inp(`d-name-${i}`, d.name, (v) => { d.name = v; }, {"aria-label": `Device ${i + 1} name`, placeholder: "optional"})),
      h("td", {}, ds.length > 1 ? h("button", {type: "button", class: "btn ghost", onclick: () => { ds.splice(i, 1); render(); }}, "Remove") : null)));
    const devices = h("fieldset", {}, h("legend", {}, `${spec.label} CPUs`),
      h("p", {class: "muted small"}, t === "s7" ? "S7-300: rack 0 slot 2. S7-1200 / S7-1500: rack 0 slot 1. LOGO! and S7-200 SMART: TSAPs as in their connection settings (e.g. 0100 → 0200)."
        : t === "melsec" ? "The MC protocol port opened in the CPU's Ethernet settings (GX Works: binary code, TCP or UDP)." : "FINS port 9600. PLC node: the PLC's FINS node number (blank: the last number of its IP address over UDP, the one it reports over TCP)."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, head.map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("button", {type: "button", class: "btn", id: "add-device", onclick: () => { ds.push({id: `plc-${ds.length + 1}`, host: "", name: ""}); render(); }}, "Add CPU"));
    const timing = h("fieldset", {}, h("legend", {}, "Reading"), h("div", {class: "form-grid"},
      field("Read every (ms)", optNum("f-scan", acq.default_scan_ms ?? 1000, (v) => { acq.default_scan_ms = v ?? 1000; }, {min: 100})),
      field("Answer timeout (ms)", optNum("f-timeout", acq.request_timeout_ms ?? 3000, (v) => { acq.request_timeout_ms = v ?? 3000; }, {min: 100, max: 60000})),
      t === "s7" ? field("PDU size asked for", optNum("f-pdu", conn.pdu_size ?? 960, (v) => { conn.pdu_size = v ?? 960; }, {min: 240, max: 960}), "The CPU answers with its own (240 for most S7-300).") : null),
      h("p", {class: "muted small"}, "Addresses close together are read in one request, so hundreds of tags cost only a few requests per scan."),
      h("p", {class: "muted small"}, spec.readOnly));
    return [devices, timing];
  }
  function areaPaste(text) {
    const c = st.cfg, dev = c.connection.devices?.[0]?.id, spec = AREA_SPEC[c.type];
    let n = 0, bad = 0;
    for (const line of text.split(/\r?\n/)) {
      const cells = line.split(/\t|;|,/).map((x) => x.trim().replace(/^"|"$/g, ""));
      if (cells.length < 2 || /^(name|symbol|tag)/i.test(cells[0])) continue;
      const [name, address, type] = cells;
      if (!spec.re.test(address)) { bad++; continue; }
      const sm = String(type || "").toUpperCase().match(/^(W?STRING)\s*\[(\d+)\]$/);          // TIA Portal: String[16]
      const tt = sm ? "STRING" : String(type || "").toUpperCase(), t = spec.types.includes(tt) && tt ? tt : areaDefaultType(c.type, address);
      c.points.push({tag_id: uniqueTag(name), address: {device: dev, address: address.toUpperCase(), ...(t !== areaDefaultType(c.type, address) || c.type === "s7" ? {type: t} : {}),
        ...(sm ? {length: Number(sm[2])} : {})}, data_type: areaDataType(t)});
      n++;
    }
    st.pasteNote = `${n} tag(s) added${bad ? `, ${bad} line(s) without a valid address skipped` : ""}`;
    st.paste = false; render();
  }
  function step3area() {
    const c = st.cfg, t = c.type, spec = AREA_SPEC[t], devs = (c.connection.devices || []).map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const typeOpts = [...spec.types.map((x) => [x, x || "default"]), ...(spec.status ? [["@status", spec.statusLabel]] : [])];
    const rows = c.points.map((p, i) => { const a = p.address, isStatus = Boolean(a.status), ty = a.type || "";
      return h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
        h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
        h("td", {}, sel(`p-dev-${i}`, a.device, devs, (v) => { a.device = v; })),
        h("td", {}, isStatus ? h("span", {class: "muted"}, spec.statusLabel) : inp(`p-addr-${i}`, a.address, (v) => { a.address = v.trim().toUpperCase(); },
          {"aria-label": "Address", placeholder: spec.example.split(",")[0], class: spec.re.test(a.address || "") ? "mono" : "mono invalid"})),
        h("td", {}, sel(`p-ptype-${i}`, isStatus ? "@status" : ty, typeOpts, (v) => {
          if (v === "@status") { for (const k of ["address", "type", "length"]) delete a[k]; a.status = spec.status; p.data_type = "string"; }
          else { delete a.status; if (!a.address) a.address = ""; setOpt(a, "type", v); if (v !== "STRING") delete a.length; p.data_type = areaDataType(v || areaDefaultType(t, a.address)); }
          if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } render(); })),
        h("td", {}, ty === "STRING" ? optNum(`p-len-${i}`, a.length, (v) => { setOpt(a, "length", v); }, {min: 1, max: 254, placeholder: t === "s7" ? "254" : "32", "aria-label": "Length"}) : h("span", {class: "muted"}, "—")),
        typeCell(p, i), ...scaleCells(p, i),
        h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
        removeCell(c, p, i)); });
    const pasteBox = st.paste ? h("div", {class: "paste"}, h("label", {for: "paste-text"}, `Paste rows from Excel or a tag export (${t === "s7" ? "TIA Portal / STEP 7 symbols" : t === "melsec" ? "GX Works device comments" : "CX-Programmer / Sysmac Studio symbols"}). Columns: name, address, type.`),
      h("textarea", {id: "paste-text", rows: 6, class: "mono", placeholder: `Tank level\t${spec.example.split(",")[0]}\t${t === "s7" ? "REAL" : "REAL"}`}),
      h("div", {class: "row"}, h("button", {type: "button", class: "btn primary", id: "paste-add", onclick: () => areaPaste(document.getElementById("paste-text").value)}, "Add these tags"),
        h("button", {type: "button", class: "btn ghost", onclick: () => { st.paste = false; render(); }}, "Cancel"))) : null;
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const last = c.points[c.points.length - 1];
        c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: last && !last.address.status ? {...last.address, address: ""} : {device: devs[0]?.[0], address: ""}, data_type: last ? last.data_type : "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "paste-open", onclick: () => { st.paste = true; render(); }}, "Paste tag list"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse memory"),
      h("span", {class: "muted small"}, st.pasteNote || spec.hint));
    return h("div", {class: "step3"}, tools, pasteBox, browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "Address", "PLC type", "Length", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [220, 100, 160, 130, 70, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: IEC 60870-5-104 master (spec 15.5)
  const IEC104_TYPES = [["", "Any (as sent)"], ["M_SP_NA_1", "Single point (M_SP)"], ["M_DP_NA_1", "Double point (M_DP)"],
    ["M_ST_NA_1", "Step position (M_ST)"], ["M_BO_NA_1", "Bitstring 32 (M_BO)"], ["M_ME_NA_1", "Normalised value (M_ME_NA)"],
    ["M_ME_NB_1", "Scaled value (M_ME_NB)"], ["M_ME_NC_1", "Short float (M_ME_NC)"], ["M_IT_NA_1", "Integrated total (M_IT)"]];
  const IEC104_FAM = {M_SP_NA_1: "SP", M_SP_TB_1: "SP", M_DP_NA_1: "DP", M_DP_TB_1: "DP", M_ST_NA_1: "ST", M_ST_TB_1: "ST",
    M_BO_NA_1: "BO", M_BO_TB_1: "BO", M_ME_NA_1: "NA", M_ME_TD_1: "NA", M_ME_ND_1: "NA", M_ME_NB_1: "NB", M_ME_TE_1: "NB",
    M_ME_NC_1: "NC", M_ME_TF_1: "NC", M_IT_NA_1: "IT", M_IT_TB_1: "IT"};
  const iec104DataType = (type) => ({SP: "bool", DP: "enum", ST: "int", BO: "int", IT: "int"})[IEC104_FAM[type]] || "float";
  const IEC104_ZONES = ["UTC", "Africa/Cairo", "Asia/Riyadh", "Asia/Dubai", "Asia/Kuwait", "Asia/Qatar", "Africa/Casablanca", "Africa/Lagos",
    "Europe/London", "Europe/Berlin", "Europe/Istanbul", "Asia/Kolkata", "Asia/Shanghai"];
  function iec104Connection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tls = conn.tls || {};
    conn.hosts = conn.hosts?.length ? conn.hosts : [{host: "", port: 2404}];
    const num = (id, val, set, attrs) => inp(id, val, (v) => set(v === "" ? undefined : Number(v)), {type: "number", ...attrs});
    const [h1, h2] = conn.hosts;
    const zones = IEC104_ZONES.includes(conn.device_time_zone || "UTC") ? IEC104_ZONES : [conn.device_time_zone, ...IEC104_ZONES];
    const station = h("fieldset", {}, h("legend", {}, "Station (RTU, gateway or substation computer)"), h("div", {class: "form-grid"},
      field("IP address or host", inp("f-host", h1.host, (v) => { h1.host = v.trim(); }, {placeholder: "10.20.1.50"})),
      field("TCP port", num("f-port", h1.port ?? 2404, (v) => { h1.port = v; }, {min: 1, max: 65535}), "IEC 104 normally uses 2404."),
      field("Common address(es)", inp("f-cas", (conn.common_addresses || []).join(", "), (v) => {
        conn.common_addresses = v.split(/[\s,;]+/).filter(Boolean).map(Number); }, {placeholder: "1"}),
        "The station's ASDU address (CASDU), 1–65534. Several, separated by commas, for a gateway with several stations."),
      field("Originator address", num("f-oa", conn.originator_address ?? 0, (v) => { conn.originator_address = v ?? 0; }, {min: 0, max: 255}),
        "Usually 0. Some stations expect the address of their master."),
      field("Station clock time zone", sel("f-tz", conn.device_time_zone || "UTC", zones.map((z) => [z, z]), (v) => { conn.device_time_zone = v; }),
        "Time tags (CP56Time2a) carry the station's local time; most grid stations run on UTC.")),
      field("Redundant link", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-redundant", checked: Boolean(h2),
        onchange: (e) => { if (e.target.checked) conn.hosts.push({host: "", port: 2404}); else conn.hosts.splice(1); render(); }}),
        " A second address of the same station, used only when the first does not answer")),
      h2 ? h("div", {class: "form-grid"},
        field("Second IP address or host", inp("f-host2", h2.host, (v) => { h2.host = v.trim(); }, {placeholder: "10.20.2.50"})),
        field("Second TCP port", num("f-port2", h2.port ?? 2404, (v) => { h2.port = v; }, {min: 1, max: 65535}))) : null,
      field("Secure IEC 104 (TLS, IEC 62351-3)", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-104-tls", checked: Boolean(tls.enabled),
        onchange: (e) => { if (e.target.checked) conn.tls = {enabled: true}; else delete conn.tls; render(); }}), " The station or its gateway listens with TLS")),
      tls.enabled ? h("div", {class: "form-grid"},
        secretArea("CA certificate (PEM)", "ca-cert", conn.tls, "ca_cert_ref", "The CA that signed the station's certificate. Empty = the system's trusted CAs."),
        secretArea("Client certificate (PEM, optional)", "client-cert", conn.tls, "client_cert_ref", "If the station asks for a client certificate."),
        secretArea("Client private key (PEM, optional)", "client-key", conn.tls, "client_key_ref"),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(tls.insecure_skip_verify),
          onchange: (e) => { if (e.target.checked) conn.tls.insecure_skip_verify = true; else delete conn.tls.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null);
    const link = h("fieldset", {}, h("legend", {}, "Link parameters"), h("details", {}, h("summary", {}, "k, w and timers t0–t3 (the IEC 104 defaults suit most stations)"), h("div", {class: "form-grid"},
      field("k (max. unconfirmed frames sent)", num("f-k", conn.k ?? 12, (v) => { conn.k = v; }, {min: 1, max: 32767})),
      field("w (acknowledge after frames received)", num("f-w", conn.w ?? 8, (v) => { conn.w = v; }, {min: 1, max: 32767}), "At most k; IEC 60870-5-104 recommends 2/3 of k."),
      field("t0 connect timeout (s)", num("f-t0", conn.t0_s ?? 30, (v) => { conn.t0_s = v; }, {min: 1, max: 255})),
      field("t1 acknowledgement timeout (s)", num("f-t1", conn.t1_s ?? 15, (v) => { conn.t1_s = v; }, {min: 1, max: 255})),
      field("t2 acknowledge within (s)", num("f-t2", conn.t2_s ?? 10, (v) => { conn.t2_s = v; }, {min: 1, max: 255}), "Must be less than t1."),
      field("t3 link test after idle (s)", num("f-t3", conn.t3_s ?? 20, (v) => { conn.t3_s = v; }, {min: 1, max: 172800}), "Must be more than t1."))));
    const timing = h("fieldset", {}, h("legend", {}, "How values are collected"), h("div", {class: "form-grid"},
      field("Interrogate on connect", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-gi-connect", checked: acq.gi_on_connect !== false,
        onchange: (e) => { acq.gi_on_connect = e.target.checked; }}), " General interrogation after connecting (all current values)")),
      field("General interrogation every (s)", num("f-gi-period", acq.gi_period_s ?? 900, (v) => { acq.gi_period_s = v ?? 0; }, {min: 0, max: 86400}),
        "Changes come spontaneously in between. 0 = only after connecting and when the station restarts."),
      field("Read counters every (s)", num("f-ci-period", acq.counter_interrogation_period_s ?? 0, (v) => { acq.counter_interrogation_period_s = v ?? 0; }, {min: 0, max: 86400}),
        "Counter interrogation for energy and pulse counters (integrated totals). 0 = off.")),
      h("p", {class: "muted small"}, "Read-only: the connector only interrogates and reads. It never sends commands or set-points, never freezes or resets counters "
        + "and never sets the station's clock."));
    return [station, link, timing];
  }
  function step3iec104() {
    const c = st.cfg, canRead = st.mode === "edit" && st.sourceRunning, cas = c.connection.common_addresses || [1];
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, cas.length > 1 ? sel(`p-ca-${i}`, String(p.address.ca), cas.map((x) => [String(x), String(x)]), (v) => { p.address.ca = Number(v); })
        : inp(`p-ca-${i}`, p.address.ca, (v) => { p.address.ca = v === "" ? undefined : Number(v); }, {type: "number", min: 1, max: 65534, "aria-label": "Common address"})),
      h("td", {}, inp(`p-ioa-${i}`, p.address.ioa, (v) => { p.address.ioa = v === "" ? undefined : Number(v); }, {type: "number", min: 1, max: 16777215, "aria-label": "Information object address"})),
      h("td", {}, sel(`p-asdu-${i}`, p.address.type || "", IEC104_TYPES, (v) => { if (v) { p.address.type = v; p.data_type = iec104DataType(v); } else delete p.address.type;
        if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } })),
      typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const last = c.points[c.points.length - 1];
        const a = last ? {...last.address, ioa: Number(last.address.ioa) + 1} : {ca: cas[0], ioa: 1};
        c.points.push({tag_id: uniqueTag(`point-${c.points.length + 1}`), address: a, data_type: a.type ? iec104DataType(a.type) : "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => discover({})}, st.browse?.busy ? "Reading…" : "Read objects from station"),
      h("span", {class: "muted small"}, "Runs a general and a counter interrogation once and lists every information object the station returns, with its current value; "
        + "click Add, or Add all for a type. Use the station's signal list to name the tags."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "CA", "IOA", "ASDU type", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [250, 90, 110, 210, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: DNP3 master (spec 15.6)
  const DNP3_KINDS = [["analog_input", "Analog input (g30)"], ["binary_input", "Binary input (g1)"], ["double_bit_binary_input", "Double-bit input (g3)"],
    ["counter", "Counter (g20)"], ["frozen_counter", "Frozen counter (g21)"], ["binary_output_status", "Binary output status (g10)"],
    ["analog_output_status", "Analog output status (g40)"]];
  const dnp3Type = (kind) => kind === "binary_input" || kind === "binary_output_status" ? "bool" : kind === "double_bit_binary_input" ? "enum"
    : kind === "counter" || kind === "frozen_counter" ? "int" : "float";
  function dnp3Connection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, tls = conn.tls || {}, cp = acq.class_polls || (acq.class_polls = {});
    const num = (id, val, set, attrs) => inp(id, val, (v) => set(v === "" ? undefined : Number(v)), {type: "number", ...attrs});
    const out = h("fieldset", {}, h("legend", {}, "Outstation (RTU, relay or gateway)"), h("div", {class: "form-grid"},
      field("IP address or host", inp("f-host", conn.host, (v) => { conn.host = v.trim(); }, {placeholder: "10.20.1.40"})),
      field("TCP port", num("f-port", conn.port ?? 20000, (v) => { conn.port = v; }, {min: 1, max: 65535}), "DNP3 normally uses 20000."),
      field("Outstation address", num("f-os-addr", conn.outstation_address, (v) => { conn.outstation_address = v; }, {min: 0, max: 65519}), "The device's DNP3 link address (often 10 or 1024)."),
      field("Master address", num("f-m-addr", conn.master_address ?? 1, (v) => { conn.master_address = v; }, {min: 0, max: 65519}),
        "The address the outstation expects its master to have. Must differ from the outstation's."),
      field("Response timeout (ms)", num("f-dnp-timeout", conn.response_timeout_ms ?? 5000, (v) => { conn.response_timeout_ms = v; }, {min: 100})),
      field("Link check after idle (s)", num("f-keepalive", conn.keep_alive_s ?? 60, (v) => { conn.keep_alive_s = v; }, {min: 0, max: 3600}), "0 = off.")),
      field("Secure DNP3 (TLS, IEC 62351-3)", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-dnp-tls", checked: Boolean(tls.enabled),
        onchange: (e) => { if (e.target.checked) conn.tls = {enabled: true}; else delete conn.tls; render(); }}), " The outstation or its gateway listens with TLS")),
      tls.enabled ? h("div", {class: "form-grid"},
        secretArea("CA certificate (PEM)", "ca-cert", conn.tls, "ca_cert_ref", "The CA that signed the outstation's certificate. Empty = the system's trusted CAs."),
        secretArea("Client certificate (PEM, optional)", "client-cert", conn.tls, "client_cert_ref", "If the outstation asks for a client certificate."),
        secretArea("Client private key (PEM, optional)", "client-key", conn.tls, "client_key_ref"),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(tls.insecure_skip_verify),
          onchange: (e) => { if (e.target.checked) conn.tls.insecure_skip_verify = true; else delete conn.tls.insecure_skip_verify; render(); }}), " Skip (testing only — not safe)"))) : null);
    const timing = h("fieldset", {}, h("legend", {}, "How values are collected"), h("div", {class: "form-grid"},
      field("Changes", sel("f-unsol", acq.unsolicited ? "1" : "0", [["0", "Poll for changes (class 1, 2, 3)"], ["1", "Outstation reports changes itself (unsolicited)"]],
        (v) => { acq.unsolicited = v === "1"; })),
      ...[1, 2, 3].map((k) => field(`Class ${k} poll (ms)`, num(`f-class${k}`, cp[`class${k}_ms`] ?? 5000, (v) => { cp[`class${k}_ms`] = v ?? 0; }, {min: 0}),
        k === 1 ? "Usually alarms and breaker states. 0 = off." : k === 2 ? "Usually measurements. 0 = off." : "Usually counters. 0 = off.")),
      field("Full read every (s)", num("f-integrity", acq.integrity_period_s ?? 3600, (v) => { acq.integrity_period_s = v ?? 0; }, {min: 0, max: 86400}),
        "Integrity poll of all points; also done after connecting and after the outstation restarts. 0 = only then.")),
      h("p", {class: "muted small"}, "Read-only: the connector reads data and confirms receipt. It never operates, freezes, restarts or sets the time of the outstation; "
        + "the only write it may send clears the outstation's ‘restarted’ flag (IEEE 1815 IIN1.7)."));
    return [out, timing];
  }
  function step3dnp3() {
    const c = st.cfg, canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, sel(`p-group-${i}`, p.address.group, DNP3_KINDS, (v) => { p.address.group = v; p.data_type = dnp3Type(v); if (!numeric(p)) { delete p.scaling; delete p.deadband; delete p.unit; } })),
      h("td", {}, inp(`p-index-${i}`, p.address.index, (v) => { p.address.index = v === "" ? undefined : Number(v); }, {type: "number", min: 0, max: 65535, "aria-label": "Point index"})),
      typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const last = c.points[c.points.length - 1];
        const g = last?.address.group || "analog_input", idx = last ? Number(last.address.index) + 1 : 0;
        c.points.push({tag_id: uniqueTag(`point-${c.points.length + 1}`), address: {group: g, index: idx}, data_type: dnp3Type(g)}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => discover({})}, st.browse?.busy ? "Reading…" : "Read points from outstation"),
      h("span", {class: "muted small"}, "Reads the outstation's class 0 data once and lists every point it has, with its current value; click Add, or Add all for a point type. "
        + "Use the device's DNP3 point list to name the tags."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Point type", "Index", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [280, 220, 90, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }

  // ---------------- step 2 and 3: OPC UA client (spec 15.2)
  const UA_SECURITY = [["None|None", "None — no security (trusted networks only)"], ["Basic256Sha256|SignAndEncrypt", "Basic256Sha256 · sign and encrypt"],
    ["Basic256Sha256|Sign", "Basic256Sha256 · sign only"], ["Aes128_Sha256_RsaOaep|SignAndEncrypt", "Aes128_Sha256_RsaOaep · sign and encrypt"],
    ["Aes256_Sha256_RsaPss|SignAndEncrypt", "Aes256_Sha256_RsaPss · sign and encrypt (strongest)"]];
  const secLabel = (conn) => (conn.security_policy || "Basic256Sha256") === "None" ? "no security" : `${conn.security_policy || "Basic256Sha256"} · ${conn.security_mode || "SignAndEncrypt"}`;
  const NODE_RE = /^(ns=\d+|nsu=[^;]+);[isgb]=.+$|^i=\d+$/;
  async function ensureUaCert(regenerate = false) {
    const conn = st.cfg.connection;
    if (!catalog.secrets || st.uaCert?.busy) return;
    if (st.uaCert?.data && !regenerate) return;
    st.uaCert = {busy: true};
    const r = await api("/api/opcua-certificate", "POST", {name: "opcua-client", regenerate});
    st.uaCert = r.ok ? {data: r.data} : {error: errText(r)};
    if (r.ok) { conn.client_cert_ref = r.data.cert_ref; conn.client_key_ref = r.data.key_ref; [r.data.cert_ref, r.data.key_ref].forEach((n) => { if (!storedSecrets.includes(n)) storedSecrets.push(n); }); }
    rerenderKeepFocus();
  }
  function downloadCert(pem, der) {
    const name = "opcare-daq-opcua-client";
    let blob;
    if (der) { const b64 = pem.replace(/-----[^-]+-----/g, "").replace(/\s+/g, ""); blob = new Blob([Uint8Array.from(atob(b64), (ch) => ch.charCodeAt(0))], {type: "application/pkix-cert"}); }
    else blob = new Blob([pem], {type: "application/x-pem-file"});
    const a = h("a", {href: URL.createObjectURL(blob), download: `${name}.${der ? "der" : "pem"}`}); document.body.append(a); a.click(); a.remove();
  }
  function trustOffer(d) {
    const conn = st.cfg.connection, tp = d.info?.server_thumbprint, trusted = conn.trusted_server_thumbprints || [];
    if (!tp || d.ok || trusted.includes(tp)) return null;
    const c = d.info.server_certificate || {};
    return h("div", {class: "trust"}, h("b", {}, "The server presented this certificate:"),
      h("dl", {class: "summary small"}, h("dt", {}, "Subject"), h("dd", {class: "mono"}, c.subject || "?"), h("dt", {}, "Application"), h("dd", {class: "mono"}, c.application_uri || "?"),
        h("dt", {}, "Valid until"), h("dd", {}, c.not_after || "?"), h("dt", {}, "SHA-1 thumbprint"), h("dd", {class: "mono"}, tp.match(/.{2}/g).join(":"))),
      h("p", {class: "muted small"}, "Compare the thumbprint with the one shown on the server (its certificate settings) before trusting it."),
      h("button", {type: "button", class: "btn primary", id: "trust-btn", onclick: () => { conn.trusted_server_thumbprints = [...trusted, tp]; testConnection(); }}, "Trust this server and test again"));
  }
  function opcuaConnection() {
    const conn = st.cfg.connection, acq = st.cfg.acquisition, auth = conn.auth || "anonymous";
    const secure = (conn.security_policy || "Basic256Sha256") !== "None";
    const ownCert = !conn.client_cert_ref || conn.client_cert_ref === "opcua-client.cert.pem";
    if (secure && catalog.secrets && !st.uaCert && ownCert) setTimeout(() => ensureUaCert(), 0);
    const server = h("fieldset", {}, h("legend", {}, "OPC UA server"), h("div", {class: "form-grid"},
      field("Endpoint URL", inp("f-endpoint", conn.endpoint_url, (v) => { conn.endpoint_url = v.trim(); }, {placeholder: "opc.tcp://192.168.1.20:4840", class: "mono"}),
        "Shown in the server's settings (Kepware, Ignition, S7-1500, FactoryTalk Linx Gateway, 800xA, DeltaV …)."),
      field("Security", sel("f-ua-sec", `${conn.security_policy || "Basic256Sha256"}|${conn.security_mode || "SignAndEncrypt"}`, UA_SECURITY, (v) => {
        const [pol, mode] = v.split("|"); conn.security_policy = pol; conn.security_mode = mode;
        if (pol === "None") { delete conn.client_cert_ref; delete conn.client_key_ref; } }), "Must match an endpoint the server offers. Test connection lists them."),
      field("Sign-in", sel("f-ua-auth", auth, [["anonymous", "Anonymous"], ["username", "User name and password"], ["certificate", "User certificate"]],
        (v) => { conn.auth = v; if (v !== "username") { delete conn.username; delete conn.password_ref; } if (v !== "certificate") { delete conn.user_cert_ref; delete conn.user_key_ref; } })),
      auth === "username" ? field("User name", inp("f-ua-user", conn.username, (v) => { conn.username = v; })) : null,
      auth === "username" ? secretField("Password", "password", conn, "password_ref", "Stored on the edge node, never in the configuration. Sent encrypted to the server.") : null),
      auth === "certificate" ? h("div", {class: "form-grid"}, secretArea("User certificate (PEM)", "user-cert", conn, "user_cert_ref"),
        secretArea("User private key (PEM)", "user-key", conn, "user_key_ref")) : null);
    let certs = null;
    if (secure) {
      const c = st.uaCert, trusted = conn.trusted_server_thumbprints || (conn.trusted_server_thumbprints = []);
      const mine = !catalog.secrets ? h("div", {class: "form-grid"},
          field("Client certificate (secret file name)", inp("f-ua-cert", conn.client_cert_ref, (v) => { conn.client_cert_ref = v; })),
          field("Client private key (secret file name)", inp("f-ua-key", conn.client_key_ref, (v) => { conn.client_key_ref = v; })))
        : !c && !ownCert ? h("div", {class: "cert-box"}, h("p", {}, "Client certificate files: ", h("span", {class: "mono"}, `${conn.client_cert_ref}, ${conn.client_key_ref}`)),
            h("button", {type: "button", class: "btn", onclick: () => ensureUaCert()}, "Use the Opcare client certificate instead"))
        : c?.busy || !c ? h("p", {class: "muted"}, "Preparing the Opcare client certificate…")
        : c.error ? h("p", {class: "error"}, c.error)
        : h("div", {class: "cert-box"}, h("p", {}, h("b", {}, "Opcare client certificate "), h("span", {class: "mono small"}, c.data.application_uri), " · valid until ", c.data.not_after),
            h("p", {class: "mono small"}, `Thumbprint ${c.data.thumbprint.match(/.{2}/g).join(":")}`),
            h("p", {class: "muted small"}, "The server must trust this certificate: download it and add it to the server's trusted clients (many servers also list rejected clients — approve Opcare DAQ there)."),
            h("div", {class: "row"}, h("button", {type: "button", class: "btn", id: "cert-der", onclick: () => downloadCert(c.data.certificate_pem, true)}, "Download certificate (.der)"),
              h("button", {type: "button", class: "btn ghost", onclick: () => downloadCert(c.data.certificate_pem, false)}, ".pem")));
      const rows = trusted.map((tp, i) => h("tr", {}, h("td", {class: "mono small"}, tp.match(/.{2}/g)?.join(":") || tp),
        h("td", {}, h("button", {type: "button", class: "btn ghost", onclick: () => { trusted.splice(i, 1); render(); }}, "Remove"))));
      certs = h("fieldset", {}, h("legend", {}, "Certificates"), mine,
        h("h4", {}, "Trusted server certificates"),
        rows.length ? h("table", {class: "grid compact"}, h("tbody", {}, rows)) : h("p", {class: "muted small"}, "None yet. Click Test connection: the server's certificate is shown and you can trust it."),
        h("div", {class: "trust-add"}, field("Or paste a server thumbprint (SHA-1)", inp("f-ua-tp", st.uaTp || "", (v) => { st.uaTp = v; }, {placeholder: "AB:CD:…", class: "mono"})),
          h("button", {type: "button", class: "btn", onclick: () => { const t = (st.uaTp || "").replace(/[^0-9a-f]/gi, "").toUpperCase(); if (t.length === 40 && !trusted.includes(t)) trusted.push(t); st.uaTp = ""; render(); }}, "Add")),
        field("Certificate check", h("label", {class: "check"}, h("input", {type: "checkbox", id: "f-insecure", checked: Boolean(conn.insecure_skip_verify),
          onchange: (e) => { if (e.target.checked) conn.insecure_skip_verify = true; else delete conn.insecure_skip_verify; render(); }}), " Accept any server certificate (testing only — not safe)")));
    }
    const mode = acq.mode || "subscribe";
    const timing = h("fieldset", {}, h("legend", {}, "Acquisition"), h("div", {class: "form-grid"},
      field("Mode", sel("f-ua-mode", mode, [["subscribe", "Subscribe — the server reports changes (recommended)"], ["poll", "Poll — read at a fixed interval"]], (v) => { acq.mode = v; })),
      mode === "subscribe" ? field("Publishing interval (ms)", inp("f-ua-pub", acq.publishing_interval_ms ?? 1000, (v) => { acq.publishing_interval_ms = v; }, {type: "number", min: 50}),
        "How often the server sends changes.") : field("Scan interval (ms)", inp("f-scan", acq.default_scan_ms, (v) => { acq.default_scan_ms = v; }, {type: "number", min: 50})),
      field("Request timeout (ms)", inp("f-timeout", acq.request_timeout_ms, (v) => { acq.request_timeout_ms = v; }, {type: "number", min: 500})),
      field("Session timeout (ms)", inp("f-ua-session", conn.session_timeout_ms ?? 60000, (v) => { conn.session_timeout_ms = v; }, {type: "number", min: 10000}))));
    return [server, certs, timing];
  }
  function browseInto(it) {
    st.uaPath = [...(st.uaPath || []), {path: it.path, name: it.name}];
    discover({path: it.path});
  }
  function step3opcua() {
    const c = st.cfg, canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, inp(`p-node-${i}`, p.address.node_id, (v) => { p.address.node_id = v.trim(); }, {"aria-label": "Node ID", placeholder: "ns=2;s=Line1.Temp", class: NODE_RE.test(p.address.node_id || "") ? "mono" : "mono invalid"})),
      h("td", {class: "center"}, h("input", {type: "checkbox", id: `p-hist-${i}`, checked: Boolean(p.address.history), "aria-label": "Back-fill from history",
        title: "After every connection, read the values the server historized while the connector was away (HistoryRead)", onchange: (e) => { if (e.target.checked) p.address.history = true; else delete p.address.history; render(); }})),
      typeCell(p, i), ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const pasteBox = st.paste ? h("div", {class: "paste"}, h("label", {for: "paste-text"}, "Paste rows from Excel or a CSV tag export. Columns: tag_id, node_id, data_type, unit (header row optional)."),
      h("textarea", {id: "paste-text", rows: 6, placeholder: `${c.site}.${c.source_id}.boiler-temp\tns=2;s=Boiler1.Temperature\tfloat\tdegC`}),
      h("div", {class: "row"}, h("button", {type: "button", class: "btn primary", onclick: importUaPaste}, "Import rows"),
        h("button", {type: "button", class: "btn ghost", onclick: () => { st.paste = false; render(); }}, "Close"), st.pasteMsg ? h("span", {class: "muted"}, st.pasteMsg) : null)) : null;
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {node_id: ""}, data_type: "float"}); render(); }}, "Add tag"),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => { st.uaPath = []; discover({}); }}, st.browse?.busy ? "Reading…" : "Browse server"),
      h("button", {type: "button", class: "btn", id: "find-machines", disabled: st.browse?.busy, title: "Machines that follow EUROMAP 77/83, umati, PackML, Weihenstephan or OPC 40001, with their key values",
        onclick: () => { const prof = curProto()?.preset?.profile; st.uaPath = prof ? [{path: "profiles:", name: "Machines"}, {path: `profile:${prof}`, name: curProto().name}] : [{path: "profiles:", name: "Machines"}];
          discover({path: prof ? `profile:${prof}` : "profiles:"}); }}, "Find machines"),
      h("button", {type: "button", class: "btn", onclick: () => { st.paste = true; render(); }}, "Paste from Excel / CSV"),
      h("span", {class: "muted small"}, "Browse walks the server's address space: open folders and click Add next to a value. Node IDs are saved with the namespace URI (nsu=), which survives server restarts."));
    const acq = c.acquisition, hist = c.points.some((p) => p.address.history);
    const history = hist ? h("div", {class: "toolbar"}, h("span", {class: "muted small"}, "History back-fill (OPC UA Historical Access, raw values):"),
      field("First time, go back (hours)", optNum("f-hist-back", Math.round((acq.history_backfill_s ?? 3600) / 3600), (v) => { if (!v || v === 1) delete acq.history_backfill_s; else acq.history_backfill_s = Math.min(v, 720) * 3600; }, {min: 1, max: 720})),
      field("At most, values per tag", optNum("f-hist-max", acq.history_max_values ?? 1000, (v) => { if (!v || v === 1000) delete acq.history_max_values; else acq.history_max_values = Math.max(10, v); }, {min: 10, max: 100000})),
      h("span", {class: "muted small"}, "After a connection loss only the gap is read. Values keep the server's time stamps.")) : null;
    return h("div", {class: "step3"}, tools, pasteBox, history, browsePanel(), errorList(),
      tagTable(["Tag ID", "Node ID", "History", "Type", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [260, 360, 64, 120, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }
  function importUaPaste() {
    const text = $("paste-text").value.trim(); if (!text) return;
    const lines = text.split(/\r?\n/).filter((l) => l.trim());
    const split = (l) => l.split(l.includes("\t") ? "\t" : ",").map((x) => x.trim());
    let cols = ["tag_id", "node_id", "data_type", "unit"];
    if (split(lines[0])[0].toLowerCase() === "tag_id") cols = split(lines.shift()).map((x) => x.toLowerCase());
    let added = 0, skipped = 0;
    lines.forEach((l) => {
      const r = Object.fromEntries(split(l).map((v, i) => [cols[i], v]));
      if (!r.node_id || !NODE_RE.test(r.node_id)) { skipped++; return; }
      const p = {tag_id: r.tag_id ? r.tag_id.toLowerCase() : uniqueTag(r.node_id.split(/[;=.]/).pop()), address: {node_id: r.node_id},
        data_type: DATA_TYPES.some(([t]) => t === r.data_type) ? r.data_type : "float"};
      if (r.unit && numeric(p)) p.unit = r.unit;
      st.cfg.points.push(p); added++;
    });
    st.pasteMsg = `${added} row(s) imported${skipped ? `, ${skipped} skipped (missing or invalid node_id)` : ""}.`;
    render();
  }

  // ---------------- step 3: UDP tags
  function udpWhere(p, i) {
    const a = p.address, f = a.format;
    const set = (k, v) => { if (v === "" || v === null) delete a[k]; else a[k] = v; };
    if (f === "json") return [inp(`p-ptr-${i}`, a.value_pointer, (v) => { a.value_pointer = v; }, {"aria-label": "JSON pointer", placeholder: "/wind/speed"}),
      inp(`p-match-${i}`, a.match_pointer ? `${a.match_pointer}=${a.match_value ?? ""}` : "", (v) => { const [k, ...r] = v.split("="); if (!v) { delete a.match_pointer; delete a.match_value; } else { a.match_pointer = k; a.match_value = r.join("="); } },
        {"aria-label": "Only documents where", placeholder: "only if /id=ws-1 (optional)"})];
    if (f === "delimited") return [inp(`p-field-${i}`, a.field, (v) => { a.field = v; }, {type: "number", min: 0, "aria-label": "Field number from 0"}),
      sel(`p-delim-${i}`, a.delimiter || ",", [[",", "comma"], [";", "semicolon"], ["\t", "tab"], [" ", "space"]], (v) => { a.delimiter = v; })];
    if (f === "nmea") return [inp(`p-sent-${i}`, a.sentence, (v) => { a.sentence = v.toUpperCase(); }, {"aria-label": "Sentence", placeholder: "RMC", size: 5}),
      inp(`p-field-${i}`, a.field, (v) => { a.field = v; }, {type: "number", min: 1, "aria-label": "Field number from 1"}),
      h("label", {class: "check small"}, h("input", {type: "checkbox", checked: Boolean(a.coordinate), onchange: (e) => { set("coordinate", e.target.checked || ""); if (e.target.checked) p.data_type = "float"; render(); }}), " lat/long")];
    if (f === "binary") return [inp(`p-off-b-${i}`, a.offset, (v) => { a.offset = v; }, {type: "number", min: 0, "aria-label": "Byte offset"}),
      sel(`p-benc-${i}`, a.encoding, BIN_ENC.map((x) => [x, x]), (v) => { a.encoding = v; if (v === "bit") a.bit = a.bit ?? 0; else delete a.bit; if (v === "string") a.length = a.length ?? 8; else delete a.length;
        p.data_type = v === "bool" || v === "bit" ? "bool" : v === "string" ? "string" : v.startsWith("float") ? "float" : "int"; }),
      sel(`p-bord-${i}`, a.byte_order || "big", [["big", "big-endian"], ["little", "little-endian"]], (v) => { a.byte_order = v; }),
      a.encoding === "bit" ? inp(`p-bit-${i}`, a.bit, (v) => { a.bit = v; }, {type: "number", min: 0, max: 7, "aria-label": "Bit"}) : null];
    if (f === "syslog") return [sel(`p-sfield-${i}`, a.field, ["severity", "facility", "message", "app_name", "hostname"].map((x) => [x, x]), (v) => { a.field = v; p.data_type = v === "severity" || v === "facility" ? "int" : "string"; }),
      inp(`p-smatch-${i}`, a.match, (v) => { set("match", v); }, {"aria-label": "Only messages matching", placeholder: "only if message matches (regex, optional)"})];
    return [inp(`p-prefix-${i}`, a.prefix, (v) => { set("prefix", v); }, {"aria-label": "Line starts with", placeholder: "line starts with (optional)"})];
  }
  function setUdpFormat(p, f) {
    const dev = p.address.device;
    p.address = {device: dev, format: f, ...({json: {value_pointer: "/value"}, delimited: {field: 0, delimiter: ","}, nmea: {sentence: "RMC", field: 7},
      binary: {offset: 0, encoding: "float32"}, syslog: {field: "severity"}, raw: {}})[f]};
    p.data_type = f === "syslog" ? "int" : "float";
  }
  function step3udp() {
    const c = st.cfg, devs = c.connection.senders.map((x) => [x.id, x.id]);
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, sel(`p-dev-${i}`, p.address.device, devs, (v) => { p.address.device = v; })),
      h("td", {}, sel(`p-fmt-${i}`, p.address.format, UDP_FORMATS, (v) => { setUdpFormat(p, v); })),
      h("td", {class: "where"}, h("div", {class: "inline"}, udpWhere(p, i))),
      typeCell(p, i), ...scaleCells(p, i), removeCell(c, p, i)));
    const tpl = catalog.templates?.udp || [];
    st.tplSel = st.tplSel || tpl[0]?.id;
    const tools = h("div", {class: "toolbar"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { const p = {tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {device: c.connection.senders[0].id}, data_type: "float"}; setUdpFormat(p, "json"); c.points.push(p); render(); }}, "Add tag"),
      tpl.length ? [sel("tpl-sel", st.tplSel, tpl.map((t) => [t.id, t.name]), (v) => { st.tplSel = v; }),
        h("button", {type: "button", class: "btn", id: "tpl-add", onclick: () => addTemplate(tpl.find((t) => t.id === st.tplSel), c.connection.senders[0].id)}, "Add template tags")] : null,
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => discover({listen_s: 8, depth: 2})}, st.browse?.busy ? "Listening…" : "Listen & pick values"),
      h("span", {class: "muted small"}, "Listen shows what the devices are sending right now; click Add next to a value."));
    return h("div", {class: "step3"}, tools, browsePanel(), errorList(),
      tagTable(["Tag ID", "Sender", "Format", "Where in the telegram", "Type", "Unit", "Scale ×", "Offset +", "Deadband", ""], rows, [280, 110, 150, 330, 120, 80, 80, 80, 80, 44]));
  }

  // ---------------- step 3: SNMP tags
  function step3snmp() {
    const c = st.cfg, devs = c.connection.devices.map((d) => [d.id, d.id]), canRead = st.mode === "edit" && st.sourceRunning;
    const rows = c.points.map((p, i) => h("tr", {class: st.errors.some((e) => e.row === i) ? "row-error" : ""},
      h("td", {}, inp(`p-tag-${i}`, p.tag_id, (v) => { p.tag_id = v.toLowerCase(); }, {"aria-label": "Tag ID", class: TAG_RE.test(p.tag_id) ? "" : "invalid"})),
      h("td", {}, sel(`p-dev-${i}`, p.address.device, devs, (v) => { p.address.device = v; })),
      h("td", {}, h("div", {class: "inline"}, inp(`p-oid-${i}`, p.address.oid, (v) => { p.address.oid = v.trim(); }, {"aria-label": "OID", placeholder: "1.3.6.1.2.1.1.3.0", class: /^\.?[0-2](\.\d+)+$/.test(p.address.oid || "") ? "mono" : "mono invalid"}),
        p.address.bit !== undefined ? optNum(`p-bit-${i}`, p.address.bit, (v) => { setOpt(p.address, "bit", v); }, {min: 0, max: 63, title: "bit of the value (0 = least significant)", "aria-label": "Bit", style: "width:56px;flex:none"}) : null,
        ["multi", "message_id"].includes(p.address.transform) ? h("span", {class: "badge", title: p.address.transform === "multi" ? "MULTI markup turned into the sign's text" : "message memory and number"}, p.address.transform === "multi" ? "MULTI→text" : "message id") : null)),
      typeCell(p, i),
      h("td", {}, h("label", {class: "check small"}, h("input", {type: "checkbox", "aria-label": "Per second", checked: p.address.transform === "rate",
        onchange: (e) => { if (e.target.checked) { p.address.transform = "rate"; p.data_type = "float"; } else delete p.address.transform; render(); }}), " per s")),
      ...scaleCells(p, i),
      h("td", {class: "read-cell"}, canRead ? h("button", {type: "button", class: "btn ghost", onclick: () => readNow(i)}, p._read ?? "Read") : null),
      removeCell(c, p, i)));
    const tpl = catalog.templates?.snmp || [];
    st.tplSel = tpl.some((t) => t.id === st.tplSel) ? st.tplSel : tpl[0]?.id;
    const cur = tpl.find((t) => t.id === st.tplSel);
    st.tplDev = devs.some(([d]) => d === st.tplDev) ? st.tplDev : devs[0]?.[0];
    st.walkRoot = st.walkRoot || "1.3.6.1.2.1";
    const tools = h("div", {class: "toolbar wrap"},
      h("button", {type: "button", class: "btn primary", id: "add-tag", onclick: () => { c.points.push({tag_id: uniqueTag(`value-${c.points.length + 1}`), address: {device: c.connection.devices[0].id, oid: ""}, data_type: "int"}); render(); }}, "Add tag"),
      h("span", {class: "sep"}, "Template:"), sel("tpl-sel", st.tplSel, tpl.map((t) => [t.id, t.name]), (v) => { st.tplSel = v; }),
      sel("tpl-dev", st.tplDev, devs, (v) => { st.tplDev = v; }),
      cur?.instance ? inp("tpl-n", st.tplN ?? 1, (v) => { st.tplN = v; }, {type: "number", min: 0, "aria-label": cur.instance, title: cur.instance, style: "width:80px"}) : null,
      h("button", {type: "button", class: "btn", id: "tpl-add", onclick: () => addTemplate(cur, st.tplDev, st.tplN ?? 1)}, "Add"),
      h("span", {class: "sep"}, "Browse:"), inp("walk-root", st.walkRoot, (v) => { st.walkRoot = v.trim(); }, {"aria-label": "Subtree OID", style: "width:150px", class: "mono"}),
      h("button", {type: "button", class: "btn", id: "discover", disabled: st.browse?.busy, onclick: () => discover({path: `${st.tplDev}/${st.walkRoot}`, max_items: 200})}, st.browse?.busy ? "Reading…" : "Browse device"),
      h("button", {type: "button", class: "btn", id: "ntcip-browse", disabled: st.browse?.busy, title: "Traffic signal controllers, message signs, road weather stations and detectors (NTCIP 1201-1209)",
        onclick: () => { const prof = curProto()?.preset?.profile; st.uaPath = prof ? [{path: `${st.tplDev}/ntcip:`, name: "NTCIP"}, {path: `${st.tplDev}/ntcip:${prof}`, name: prof.toUpperCase()}] : [{path: `${st.tplDev}/ntcip:`, name: "NTCIP"}];
          discover({path: prof ? `${st.tplDev}/ntcip:${prof}` : `${st.tplDev}/ntcip:`, max_items: 600}); }}, "NTCIP objects"));
    return h("div", {class: "step3"}, tools,
      h("p", {class: "muted small"}, "Templates add the usual values of standard MIBs (port status and traffic, UPS battery, server CPU) and of NTCIP traffic devices. Browse lists what the device really offers; NTCIP objects lists a traffic device's named objects with units and scale, and one entry per phase, channel or detector bit. Click Add. ‘per s’ turns a counter into a rate, e.g. traffic in Mbit/s (scale 0.000008)."),
      browsePanel(), errorList(),
      tagTable(["Tag ID", "Device", "OID", "Type", "Rate", "Unit", "Scale ×", "Offset +", "Deadband", canRead ? "Value" : "", ""], rows, [260, 110, 230, 120, 70, 80, 80, 80, 80, canRead ? 100 : 10, 44]));
  }
  function addTemplate(t, device, n) {
    if (!t || !device) return;
    t.tags.forEach((x) => {
      const name = x.name.replace("{n}", n), tag_id = uniqueTag(st.cfg.type === "snmp" ? `${device}.${name}` : name);
      const address = JSON.parse(JSON.stringify(x.address).replaceAll("{n}", String(n)));
      const p = {tag_id, address: {device, ...address}, data_type: x.data_type};
      if (x.unit) p.unit = x.unit; if (x.scaling) p.scaling = {...x.scaling};
      st.cfg.points.push(p);
    });
    render();
  }
  function browsePanel() {
    const b = st.browse;
    if (!b) return null;
    const close = h("button", {type: "button", class: "btn ghost", onclick: () => { st.browse = null; render(); }}, "Close");
    if (b.error) return h("div", {class: "browse"}, h("p", {class: "error"}, b.error), close);
    const items = b.items || [];
    const have = new Set(st.cfg.points.map((p) => JSON.stringify(p.address)));
    const rows = items.slice(0, 400).map((it) => {
      if (it.kind === "report") {
        const inUse = (st.cfg.acquisition.reports || []).some((r) => r.rcb_ref === it.report.rcb_ref);
        const inf = it.info || {};
        return h("tr", {class: "group"}, h("td", {colspan: 3}, h("b", {}, `⇄ ${it.name}`),
          h("span", {class: "muted small"}, ` · ${inf.buffered ? "buffered" : "unbuffered"} report · dataset ${String(inf.dataset || "?").split("$").pop()}`
            + `${inf.members ? ` (${inf.members.length} value group(s))` : ""}${inf.enabled && !inUse ? " · in use by another client" : ""}`),
          inf.members ? h("div", {class: "mono small sample"}, inf.members.map((m) => m.split("/").pop()).join(", ")) : null),
          h("td", {}, h("button", {type: "button", class: "btn", disabled: inUse, "data-use-report": it.report.rcb_ref, onclick: () => {
            (st.cfg.acquisition.reports = st.cfg.acquisition.reports || []).push({...it.report, trigger_options: ["dchg", "qchg", "gi"]}); render(); }},
          inUse ? "In use" : "Use this report")));
      }
      if (it.file) {                                                                         // file: files that match a pattern
        const used = (st.cfg.acquisition.files || []).some((f) => f.pattern === it.file.pattern);
        return h("tr", {class: "group"}, h("td", {class: "mono"}, it.path), h("td", {}, `${(it.info.size / 1024).toFixed(1)} kB`), h("td", {class: "small"}, it.info.modified),
          h("td", {}, it === items[0] ? h("button", {type: "button", class: "btn", disabled: used, id: "use-pattern", onclick: () => useFilePattern(it)}, used ? "In use" : `Use ${it.file.pattern}`) : null));
      }
      if (it.device_entry && WL_TYPES.has(st.cfg.type)) return wlFoundRow(it);             // wireless: a device heard but not configured
      if (it.device_entry && it.kind === "folder") {                                          // enip / profinet: a device found on the network
        const ds = st.cfg.connection.devices || [], e = it.device_entry, inf = it.info || {};
        const known = ds.some((d) => MF_TYPES.has(st.cfg.type) ? mfDeviceKey(d) === mfDeviceKey(e) : IT_TYPES.has(st.cfg.type) ? itDeviceKey(d) === itDeviceKey(e) : EN_TYPES.has(st.cfg.type) ? enDeviceKey(d) === enDeviceKey(e) : VM_TYPES.has(st.cfg.type) ? vmDeviceKey(d) === vmDeviceKey(e) : OG_TYPES.has(st.cfg.type) ? ogDeviceKey(d) === ogDeviceKey(e) : METER_TYPES.has(st.cfg.type) ? meterDeviceKey(d) === meterDeviceKey(e) : st.cfg.type === "enip" ? d.host === e.host : st.cfg.type === "lwm2m" ? d.endpoint === e.endpoint : d.name_of_station === e.name_of_station);
        return h("tr", {class: "group"}, h("td", {colspan: 3}, it.has_children ? h("button", {type: "button", class: "linkish", onclick: () => browseInto(it)}, h("b", {}, `📁 ${it.name}`)) : h("b", {}, it.name),
          h("span", {class: "muted small"}, MF_TYPES.has(st.cfg.type) ? mfFoundText(inf) : IT_TYPES.has(st.cfg.type) ? itFoundText(inf) : EN_TYPES.has(st.cfg.type) ? enFoundText(inf) : VM_TYPES.has(st.cfg.type) ? vmFoundText(inf) : OG_TYPES.has(st.cfg.type) ? ogFoundText(inf) : METER_TYPES.has(st.cfg.type) ? ` · ${st.cfg.type === "wmbus" ? `heard ${inf.count ?? 1}×${inf.rssi_dbm != null ? `, ${inf.rssi_dbm} dBm` : ""} · ${inf.encrypted ? `encrypted (mode ${inf.security_mode}): needs its key` : "not encrypted"}` : `found${inf.primary_address !== undefined ? ` at address ${inf.primary_address}` : ""}${inf.secondary_address ? ` as ${inf.secondary_address}` : ""}`}`
            : st.cfg.type === "lwm2m" ? ` · tried to register from ${inf.peer} · LwM2M ${inf.version}, binding ${inf.binding} · refused until added` : ` · found · ${[inf.host || inf.ip, inf.vendor, inf.device_type || inf.type_of_station, inf.revision ? `rev ${inf.revision}` : "", inf.mac].filter(Boolean).join(" · ")}`)),
          h("td", {}, h("button", {type: "button", class: "btn", disabled: known, "data-add-device": e.id, onclick: () => { addPlcDeviceFromBrowse(it); render(); }}, known ? "Added" : "Add device")));
      }
      if (st.cfg.type === "profinet" && it.kind === "folder" && !it.has_children) {           // a device without a NameOfStation
        const inf = it.info || {};
        return h("tr", {class: "group"}, h("td", {colspan: 4}, h("b", {}, it.name), h("span", {class: "muted small"}, ` · ${[inf.vendor, inf.type_of_station, inf.device_id].filter(Boolean).join(" · ")} · no NameOfStation yet: its controller names it`)));
      }
      if (NAV_TYPES.has(st.cfg.type) && it.kind !== "variable" && !it.has_children) {        // information only (camera profiles)
        const inf = it.info || {};
        return h("tr", {class: "group"}, h("td", {colspan: 4}, h("b", {}, it.name), h("span", {class: "muted small"},
          ` · ${[inf.encoding, inf.resolution, inf.fps_limit ? `${inf.fps_limit} fps max` : "", inf.bitrate_limit_kbps ? `${inf.bitrate_limit_kbps} kbit/s max` : "", inf.used ? "used for the stream checks" : "", inf.error || ""].filter(Boolean).join(" · ")}`),
          inf.stream_uri ? h("div", {class: "mono small sample"}, inf.stream_uri) : null));
      }
      if (NAV_TYPES.has(st.cfg.type) && it.kind !== "variable") {
        return h("tr", {class: "group"}, h("td", {colspan: 3}, h("button", {type: "button", class: "linkish", onclick: () => browseInto(it)},
          h("b", {}, `${it.kind === "folder" ? "📁" : "▸"} ${it.name}`)), h("span", {class: "muted small"}, ` · ${it.info?.description ? `${it.info.description}${it.info.standard ? ` (${it.info.standard})` : ""}` : it.kind}`)),
          h("td", {}, h("button", {type: "button", class: "btn ghost", onclick: () => browseInto(it)}, "Open")));
      }
      if (METER_TYPES.has(st.cfg.type) && it.kind === "variable" && !it.address) {                // DLMS objects that hold no readable value
        return h("tr", {}, h("td", {class: "mono"}, it.name), h("td", {}, it.info?.class || ""), h("td", {class: "muted small"}, it.info?.access || "not a value"), h("td", {}));
      }
      if ((st.cfg.type === "dnp3" || st.cfg.type === "iec104") && it.kind === "object") {
        const inGroup = (x) => st.cfg.type === "dnp3" ? x.address.group === it.path : `${x.address.ca}/${IEC104_FAM[x.address.type]}` === it.path;
        const todo = items.filter((x) => x.kind === "variable" && inGroup(x) && !have.has(JSON.stringify(x.address)));
        return h("tr", {class: "group"}, h("td", {colspan: 3}, h("b", {}, it.name), h("span", {class: "muted small"}, ` · ${it.info?.sample || ""}`)),
          h("td", {}, todo.length ? h("button", {type: "button", class: "btn", "data-add-group": it.path, onclick: () => { todo.forEach((x) => addFromBrowse(x, false)); render(); }}, `Add all ${todo.length}`) : null));
      }
      if (it.kind === "object" && it.address) {
        const added = have.has(JSON.stringify(it.address));
        return h("tr", {class: "group"}, h("td", {class: "mono"}, it.name), h("td", {}, it.data_type || ""), h("td", {class: "mono small"}, it.info?.sample ?? ""),
          h("td", {}, h("button", {type: "button", class: "btn", disabled: added, onclick: () => addFromBrowse(it)}, added ? "Added" : "Add")));
      }
      if (it.kind === "object" && st.cfg.type !== "udp") {
        return h("tr", {class: "group"}, h("td", {colspan: 4}, h("b", {class: "mono"}, it.name), ` · ${it.info?.format} · ${it.info?.messages} message(s)`,
          h("div", {class: "mono small sample"}, it.info?.sample || "")));
      }
      if (it.kind === "object") {
        const senderKnown = it.info?.device;
        return h("tr", {class: "group"}, h("td", {colspan: 3}, h("b", {}, it.name), ` · ${it.info?.format} · ${it.info?.datagrams} datagram(s)`, h("div", {class: "mono small sample"}, it.info?.sample || "")),
          h("td", {}, senderKnown ? null : h("button", {type: "button", class: "btn", onclick: () => { st.cfg.connection.senders.push({id: `sender-${st.cfg.connection.senders.length + 1}`, host: it.path, name: ""}); discover({listen_s: 4, depth: 2}); }}, "Allow sender")));
      }
      const added = have.has(JSON.stringify(it.address));
      const sampleText = `${it.info?.sample ?? ""}${it.info?.unit ? " " + it.info.unit : ""}${it.info?.flags ? ` (${it.info.flags})` : ""}`;
      return h("tr", {}, h("td", {class: st.cfg.type === "bacnet" ? "" : "mono"}, it.name, it.info?.description ? h("div", {class: "muted small"}, it.info.description) : null),
        h("td", {}, st.cfg.type === "bacnet" ? `${it.info?.type} ${it.address?.instance}` : it.info?.type || it.info?.data_type || it.data_type), h("td", {class: "mono small"}, sampleText),
        h("td", {}, it.address?.device === "?" ? h("span", {class: "muted small"}, "allow the sender first") :
          h("button", {type: "button", class: "btn", disabled: added, onclick: () => addFromBrowse(it)}, added ? "Added" : "Add")));
    });
    const root = st.cfg.type === "iec61850" ? "IED" : st.cfg.type === "bacnet" ? "Devices" : st.cfg.type === "camera" ? "Cameras found"
      : st.cfg.type === "knx" ? "Group addresses heard" : st.cfg.type === "lon" || st.cfg.type === "enip" || st.cfg.type === "profinet" || st.cfg.type === "coap" || st.cfg.type === "lwm2m" || AREA_TYPES.has(st.cfg.type) ? "Devices" : METER_TYPES.has(st.cfg.type) ? "Meters"
      : st.cfg.type === "ocpp" ? "Chargers" : st.cfg.type === "sunspec" ? "SunSpec devices" : st.cfg.type === "flow" ? "Exporters" : st.cfg.type === "websocket" ? "Message kinds" : st.cfg.type === "iolink" ? "Ports" : ["datex2", "transit"].includes(st.cfg.type) ? "Feeds" : st.cfg.type === "prometheus" ? "Targets" : st.cfg.type === "srt" || st.cfg.type === "webrtc" ? "Streams" : st.cfg.type === "gigevision" ? "Cameras" : st.cfg.type === "dicom" ? "Nodes" : st.cfg.type === "surveillance" ? "Receiver" : st.cfg.type === "mtconnect" ? (st.cfg.connection.mode === "adapter" ? "Adapter keys" : "Devices")
      : st.cfg.type === "grpc" ? ((st.cfg.connection.mode || "gnmi") === "gnmi" ? "Target" : "Services") : st.cfg.type === "can" ? "CAN bus" : st.cfg.type === "nmea2000" ? "Network" : st.cfg.type === "ais" ? "Vessels" : st.cfg.type === "teltonika" ? "Trackers"
      : st.cfg.type === "hart" ? "Instruments" : st.cfg.type === "witsml" || st.cfg.type === "etp" ? "Store" : st.cfg.type === "opcda" ? "OPC servers" : st.cfg.type === "wits0" ? "Items heard"
      : st.cfg.type === "hl7" ? "Senders and locations" : st.cfg.type === "astm" ? "Analyzers" : st.cfg.type === "sdc" ? "Devices" : st.cfg.type === "fhir" ? "Searches"
      : st.cfg.type === "sql" ? "Database" : st.cfg.type === "rest" ? "Requests" : st.cfg.type === "file" ? "File entries" : "Objects";
    const crumbs = NAV_TYPES.has(st.cfg.type) ? h("div", {class: "crumbs small"}, (st.uaPath || []).length ? [
      h("button", {type: "button", class: "linkish", onclick: () => { st.uaPath = []; discover({}); }}, root),
      ...st.uaPath.flatMap((x, i) => [" / ", h("button", {type: "button", class: "linkish", onclick: () => { st.uaPath = st.uaPath.slice(0, i + 1); discover({path: x.path}); }}, x.name)])] : root,
      items.some((i) => i.kind === "variable" && i.address && !have.has(JSON.stringify(i.address))) ? h("button", {type: "button", class: "btn", id: "add-all", onclick: () => {
        items.filter((i) => i.kind === "variable" && i.address && !have.has(JSON.stringify(i.address))).forEach((i) => addFromBrowse(i, false)); render(); }}, "Add all values here") : null) : null;
    return h("div", {class: "browse"}, crumbs, b.note ? h("p", {class: "muted small browse-note"}, b.note) : null, h("div", {class: "row"}, h("b", {}, b.busy ? "Reading…" : NAV_TYPES.has(st.cfg.type) && !items.some((i) => i.kind === "variable") ? `${items.length} item(s)` : `${items.filter((i) => i.kind === "variable").length} value(s) found`),
      b.next ? h("button", {type: "button", class: "btn", onclick: () => discover({path: b.next, max_items: 200, append: true})}, "More") : null, close),
      items.length ? h("div", {class: "table-wrap plain browse-list"}, h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Value", "Type", "Sample", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)))
        : b.busy ? null : h("p", {class: "muted"}, st.cfg.type === "dnp3" ? "The outstation reported no points in its class 0 data." : st.cfg.type === "iec104" ? "The station returned no information objects to interrogation." : st.cfg.type === "bacnet" ? "This device lists no objects with values." : st.cfg.type === "knx" ? "No group telegram in 10 s. Most devices send on change: switch something, or import the ETS group addresses." : st.cfg.type === "lon" ? "This device answers no network variable fetch (check the domain, subnet and node)." : AREA_TYPES.has(st.cfg.type) ? "Nothing readable here." : st.cfg.type === "ocpp" ? "Nothing yet: chargers appear once they connect through the proxy (they reconnect every few minutes after their URL is changed)." : st.cfg.type === "sunspec" ? "No SunSpec model here." : st.cfg.type === "flow" ? "No datagram from this exporter yet. Check its flow export destination (this edge node and port) and the firewall." : st.cfg.type === "websocket" ? "No message in 5 s. Check the subscribe messages: many APIs send nothing until they are right." : st.cfg.type === "grpc" ? "Nothing here." : st.cfg.type === "can" ? "Nothing heard here. Check the bit rate (250 kbit/s for J1939) and the bus termination." : st.cfg.type === "nmea2000" ? "No message on the network. Check the gateway's network connection and its power from the backbone." : st.cfg.type === "ais" ? "No vessel heard in 10 s." : st.cfg.type === "teltonika" ? "No record from this tracker yet." : st.cfg.type === "wits0" ? "No WITS block in 8 s. Check that the EDR sends (and to this edge node's port in listen mode)." : st.cfg.type === "hart" ? "No instrument answered here." : st.cfg.type === "witsml" || st.cfg.type === "etp" ? "Nothing here (check the account's rights)." : st.cfg.type === "opcda" ? "This branch has no items." : st.cfg.type === "wmbus" ? "No meter heard. Check the link mode (T1 or C1) and that meters transmit near the receiver; many send only every few minutes." : METER_TYPES.has(st.cfg.type) ? "The meter returned nothing readable here." : st.cfg.type === "enip" ? "Nothing here. A device found by List Identity is added with its button; tags can also be typed by name." : st.cfg.type === "profinet" ? "No PROFINET device answered on this interface. Check the cable or switch port, and that the edge node is on the PROFINET segment." : st.cfg.type === "hl7" ? "Nothing has arrived yet. Check the gateway's destination (this edge node and port) and that its address is an allowed sender." : st.cfg.type === "astm" ? "No results have arrived yet. Run a sample or ask the analyzer to resend results." : st.cfg.type === "sdc" ? "No device answered. Multicast discovery may be blocked: enter the device's address instead." : st.cfg.type === "fhir" ? "The search returned no Observations with values." : st.cfg.type === "sql" ? "No tables or columns here (check the account's rights)." : st.cfg.type === "rest" ? "The answer holds no values." : st.cfg.type === "file" ? "No file matches." : st.cfg.type === "camera" ? "No ONVIF camera answered. Multicast may be blocked on this network: enter the camera's address under Probe address, or add the tags by hand." : st.cfg.type === "iec61850" ? "Nothing here." : st.cfg.type === "opcua" ? "This node has no child objects or variables." : st.cfg.type === "udp" ? "Nothing arrived. Check the device's destination address and port, and the edge node's firewall." : "Nothing found under this OID."));
  }

  // ------------------------------------------------------------------ step 4: review and save
  function payload() {
    const c = JSON.parse(JSON.stringify(st.cfg));
    c.points = c.points.map((p) => { delete p._read; return p; });
    delete c.spec; delete c.revision;
    return c;
  }
  function errorList() {
    if (!st.errors.length) return null;
    return h("div", {class: "errors", role: "alert"}, h("b", {}, "Please fix:"), h("ul", {}, st.errors.slice(0, 12).map((e) =>
      h("li", {}, e.text, e.step && e.step !== st.step ? [" ", h("button", {type: "button", class: "linkish", onclick: () => go(e.step)}, `Go to ${STEPS[e.step - 1]}`)] : null))));
  }
  function mapErrors(details) {
    return [].concat(details || []).map((d) => {
      const m = String(d).match(/^points\/(\d+)\//);
      if (m) return {row: Number(m[1]), step: 3, text: `Tag ${Number(m[1]) + 1} (${st.cfg.points[Number(m[1])]?.tag_id}): ${String(d).replace(/^points\/\d+\//, "")}`};
      if (/^acquisition\/(queries|requests|files)\b/.test(String(d)) || /^[a-z0-9-]+(\.[a-z0-9-]+)+: /.test(String(d))) return {step: 3, text: String(d)};   // records: edited with the tags
      return {step: String(d).startsWith("connection") || String(d).startsWith("acquisition") || String(d).startsWith("(root)") ? 2 : null, text: String(d)};
    });
  }
  async function runCheck() {
    st.check = {busy: true}; render();
    const se = await storeSecrets(); if (se) { st.errors = [{text: se, step: 2}]; st.check = {ok: false}; render(); return; }
    const q = st.mode === "edit" ? `?mode=update&source_id=${encodeURIComponent(st.cfg.source_id)}` : "?mode=create";
    const r = await api(`/api/sources-check${q}`, "POST", payload());
    st.errors = r.ok ? [] : mapErrors(r.data?.error?.details || [r.data?.error?.message || `HTTP ${r.status}`]);
    st.check = r.ok ? {ok: true, doc: r.data.config} : {ok: false};
    if (!r.ok && r.data?.error?.code !== "CFG_INVALID") st.errors = [{text: errText(r)}];
    render();
  }
  function step4() {
    const c = st.cfg, p = curProto();
    const summary = h("dl", {class: "summary"},
      h("dt", {}, "Source"), h("dd", {}, `${c.name} (${c.source_id}) at site ${c.site}`),
      h("dt", {}, "Protocol"), h("dd", {}, p ? `${p.name} · ${p.standard}` : c.type),
      h("dt", {}, "Connection"), h("dd", {}, connectionSummary(c)),
      h("dt", {}, c.type === "udp" ? "Senders" : c.type === "flow" ? "Exporters" : c.type === "iolink" ? "Ports" : ["datex2", "transit"].includes(c.type) ? "Feeds" : c.type === "prometheus" ? "Targets" : c.type === "srt" || c.type === "webrtc" ? "Streams" : c.type === "gigevision" ? "Cameras" : c.type === "dicom" ? "Nodes" : c.type === "grpc" && c.connection.mode === "generic" ? "Methods" : c.type === "sql" ? "Queries" : c.type === "rest" ? "Requests" : c.type === "file" ? "Files" : "Devices"), h("dd", {}, devicesSummary(c)),
      h("dt", {}, "Tags"), h("dd", {}, c.type === "udp" ? `${c.points.length} tag(s), updated whenever a datagram arrives`
        : c.type === "iec61850" ? `${c.points.length} tag(s): ${(c.acquisition.reports || []).length ? "values in the reports' datasets are sent by the IED on change (general interrogation on connect)" : "no reports"}${c.acquisition.poll_unreported === false ? "" : `, the others read every ${c.acquisition.default_scan_ms} ms`}`
        : c.type === "camera" ? `${c.points.length} tag(s): stream checked every ${c.acquisition.default_scan_ms / 1000} s (played ${c.acquisition.stream_sample_s ?? 5} s, then closed)${c.points.some((p) => p.address.metric === "onvif_event") ? "; ONVIF events as they happen, with the camera's time" : ""}`
        : c.type === "sql" ? `${c.points.length} tag(s) from ${(c.acquisition.queries || []).length} query(ies)${(c.acquisition.queries || []).some((q) => q.shape === "history") ? "; history queries publish every new row with its own time" : ""}`
        : c.type === "rest" ? `${c.points.length} tag(s) from ${(c.acquisition.requests || []).length} request(s), each fetched every ${(c.acquisition.default_scan_ms || 60000) / 1000} s unless set per request`
        : c.type === "file" ? `${c.points.length} tag(s) from ${(c.acquisition.files || []).length} file entry(ies)${(c.acquisition.files || []).some((f) => f.mode === "new_rows") ? "; logs publish every new row once, in order" : ""}`
        : c.type === "bacnet" ? `${c.points.length} tag(s)${c.acquisition.cov ? ": changes sent by the devices (change of value), the rest" : ":"} read every ${c.acquisition.default_scan_ms / 1000} s with ReadPropertyMultiple`
        : c.type === "iec104" ? `${c.points.length} tag(s): general interrogation on connect${c.acquisition.gi_period_s ? ` and every ${c.acquisition.gi_period_s / 60} min` : ""}, changes sent spontaneously by the station with its time tags${c.acquisition.counter_interrogation_period_s ? `, counters read every ${c.acquisition.counter_interrogation_period_s / 60} min` : ""}`
        : c.type === "dnp3" ? `${c.points.length} tag(s): full read on connect${c.acquisition.integrity_period_s ? ` and every ${c.acquisition.integrity_period_s / 60} min` : ""}, changes ${c.acquisition.unsolicited ? "reported by the outstation" : "fetched by class polls"} with the outstation's time stamps`
        : c.type === "opcua" && (c.acquisition.mode || "subscribe") === "subscribe" ? `${c.points.length} tag(s), reported on change (server checks every ${c.acquisition.publishing_interval_ms || 1000} ms)`
        : `${c.points.length} tag(s), read every ${c.acquisition.default_scan_ms} ms`),
      h("dt", {}, "Revision"), h("dd", {}, st.check?.doc ? `${st.check.doc.revision}${st.mode === "edit" ? " (the connector applies it within seconds)" : ""}` : "—"));
    const status = st.check?.busy ? h("p", {class: "muted"}, "Checking the configuration…") :
      st.check?.ok ? h("p", {class: "ok-line"}, "✓ Configuration is valid and ready to save.") : errorList();
    return h("div", {class: "step4"}, status, summary,
      h("details", {}, h("summary", {}, "Show the configuration document sent to the connector"), h("pre", {class: "json"}, JSON.stringify(st.check?.doc || payload(), null, 2))));
  }
  async function save() {
    const btn = $("save"); btn.disabled = true; btn.textContent = "Saving…";
    const r = st.mode === "edit" ? await api(`/api/sources/${encodeURIComponent(st.cfg.source_id)}`, "PUT", payload())
      : await api("/api/sources", "POST", payload());
    if (!r.ok) { st.errors = mapErrors(r.data?.error?.details || [errText(r)]); st.check = {ok: false}; render(); return; }
    toast(`${r.data.name} saved as revision ${r.data.revision}. ${st.mode === "edit" ? "The connector applies it now." : "The connector is starting at the site."}`);
    reloadLive();
    const filter = $("filter"); if (filter) { filter.value = r.data.source_id; filter.dispatchEvent(new Event("input")); }
    location.hash = "#live";
  }

  // ------------------------------------------------------------------ start
  window.addEventListener("load", () => { route(); });
  // after signing in, app.js stores the token; render the current configuration view then
  const obs = new MutationObserver(() => { if (!$("login").hidden) return; me = null; if (location.hash && location.hash !== "#live") route(); });
  obs.observe($("login"), {attributes: true, attributeFilter: ["hidden"]});
})();
