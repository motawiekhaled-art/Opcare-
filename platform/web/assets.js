/* Opcare DAQ – Assets tab (roadmap steps 1.1 and 1.2): the ISA-95 hierarchy (enterprise > site > area > unit >
   equipment), each asset's attributes, and the tags bound to it with their live values. Engineers add, edit, move and
   bind; admins delete. Import / export as JSON or CSV for large models. The tree draws only what is expanded, so
   thousands of assets open quickly.
   Templates (step 1.2): an equipment type defined once — typed attributes and tag roles — applied to assets, with
   auto-binding of its roles to the tags under a prefix or in a source (any protocol), a conformance check per asset,
   custom templates copied from the built-in industry packs, and many assets created from a template in one go.
   Plain JavaScript, no build step. */
(() => {
  "use strict";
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
    kids.flat(Infinity).forEach((c) => { if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = res.status === 204 ? null : await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") {
    const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000);
  }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const nm = (a) => (window.OpcareI18n ? window.OpcareI18n.pick(a, "name") : a.name) || a.name;   // Arabic name in Arabic
  const KIND_TEXT = {enterprise: "Enterprise", site: "Site", area: "Area", unit: "Unit / line", equipment: "Equipment"};
  const KIND_ICON = {enterprise: "◆", site: "▣", area: "▤", unit: "▥", equipment: "●"};
  const MAX_SEARCH = 300;

  const st = {assets: [], byId: new Map(), kids: new Map(), open: new Set(), seen: new Set(), sel: null, detail: null, q: "", form: null, error: null, deleting: null,
    loadedMs: 0, timer: null, tags: null,
    view: "tree", templates: null, tplCache: new Map(), tpl: null, tform: null, terror: null, tplDeleting: false, sources: null, seq: 0, calcs: null, calc: null, cform: null, cerror: null, calcDeleting: false};
  const STATUS = {bound: ["q-good", "Bound"], missing: ["q-bad", "Missing"], optional: ["q-unc", "Not used"], wrong_type: ["q-bad", "Wrong type"],
    wrong_unit: ["q-bad", "Wrong unit"], unknown_tag: ["q-bad", "Tag not configured"], extra: ["q-unc", "Not in template"]};
  const ATTR_TYPES = ["text", "number", "bool", "choice", "date"], ROLE_TYPES = ["number", "bool", "string", "any"];
  const csvList = (v) => String(v || "").split(",").map((x) => x.trim()).filter(Boolean);

  async function loadTemplates() { const r = await api("/api/templates"); st.templates = r.ok ? r.data.templates : []; }
  async function fullTemplate(id) {
    if (!id) return null;
    if (!st.tplCache.has(id)) { const r = await api(`/api/templates/${encodeURIComponent(id)}`); if (!r.ok) return null; st.tplCache.set(id, r.data); }
    return st.tplCache.get(id);
  }
  async function ensureSources() {
    if (st.sources) return;
    const r = await api("/api/sources");
    st.sources = r.ok ? (Array.isArray(r.data) ? r.data : r.data.sources || []).map((x) => ({id: x.source_id || x.config?.source_id, name: x.name || x.config?.name || ""})).filter((x) => x.id) : [];
  }

  function index() {
    st.byId = new Map(st.assets.map((a) => [a.asset_id, a]));
    st.kids = new Map();
    for (const a of st.assets) {
      const p = a.parent_id && st.byId.has(a.parent_id) ? a.parent_id : "";
      if (!st.kids.has(p)) st.kids.set(p, []);
      st.kids.get(p).push(a);
    }
    for (const list of st.kids.values()) list.sort((x, y) => (x.sort - y.sort) || x.name.localeCompare(y.name));
  }

  async function load() {
    const t0 = performance.now();
    const r = await api("/api/assets");
    if (!r.ok) throw new Error(msg(r));
    st.assets = r.data.assets;
    index();
    st.loadedMs = Math.round(performance.now() - t0);
    const first = !st.seen.size;                          // open new enterprises (and, in small models, sites) once
    for (const a of st.assets) {
      if (!st.seen.has(a.asset_id) && (a.kind === "enterprise" || (first && a.kind === "site" && st.assets.length < 2000))) st.open.add(a.asset_id);
      st.seen.add(a.asset_id);
    }
  }

  async function open(assetId) {
    clearInterval(st.timer);
    const seq = ++st.seq;
    st.view = "tree";
    await Promise.all([load(), st.templates ? null : loadTemplates()]);
    if (seq !== st.seq) return;                         // a newer navigation took over
    st.sel = assetId && st.byId.has(assetId) ? assetId : (st.sel && st.byId.has(st.sel) ? st.sel : null);
    if (st.sel) { revealPath(st.sel); await loadDetail(); } else st.detail = null;
    if (seq !== st.seq) return;
    render();
    st.timer = setInterval(refreshValues, 5000);
  }

  async function openTemplates(tid) {
    clearInterval(st.timer);
    const seq = ++st.seq;
    st.view = "templates"; st.tform = null; st.terror = null; st.tplDeleting = false;
    await loadTemplates();
    let tpl = null;
    if (tid) { st.tplCache.delete(tid); tpl = await fullTemplate(tid); }
    if (seq !== st.seq) return;
    st.tpl = tpl;
    render();
  }

  function revealPath(id) {
    let p = st.byId.get(id)?.parent_id;
    while (p && st.byId.has(p)) { st.open.add(p); p = st.byId.get(p).parent_id; }
  }

  async function loadDetail() {
    if (!st.sel) { st.detail = null; return; }
    const [r, al] = await Promise.all([api(`/api/assets/${encodeURIComponent(st.sel)}`), api(`/api/alarms?asset=${encodeURIComponent(st.sel)}&shelved=1`)]);
    st.detail = r.ok ? r.data : null;
    if (st.detail) st.detail.alarms = al.ok ? al.data.alarms : [];
  }

  async function refreshValues() {
    if ($("view-assets").hidden) { clearInterval(st.timer); return; }
    if (!st.sel || st.form) return;
    await loadDetail();
    const box = $("a-tags");
    if (box && st.detail) box.replaceWith(tagsPanel(st.detail));
  }

  function select(id) {
    st.sel = id; st.form = null; st.error = null;
    history.replaceState(null, "", `#asset-${encodeURIComponent(id)}`);
    loadDetail().then(render);
  }

  // ------------------------------------------------------------------ layout
  function viewSwitch() {
    return h("div", {class: "seg", role: "tablist", "aria-label": "Assets view"},
      h("a", {href: st.sel ? `#asset-${encodeURIComponent(st.sel)}` : "#assets", id: "view-hier", role: "tab", class: st.view === "tree" ? "on" : "", "aria-selected": String(st.view === "tree")}, "Hierarchy"),
      h("a", {href: st.tpl ? `#template-${encodeURIComponent(st.tpl.template_id)}` : "#templates", id: "view-templates", role: "tab", class: st.view === "templates" ? "on" : "", "aria-selected": String(st.view === "templates")}, "Templates"),
      h("a", {href: st.calc ? `#calc-${encodeURIComponent(st.calc)}` : "#calcs", id: "view-calcs", role: "tab", class: st.view === "calcs" ? "on" : "", "aria-selected": String(st.view === "calcs")}, "Calculations"),
      can("engineer") ? h("a", {href: "#packs", id: "view-packs", role: "tab"}, "Industry packs") : null,      // step 8.1
      can("engineer") ? h("a", {href: "#tagmap", id: "view-tagmap", role: "tab"}, "Tag mapping") : null);      // step 8.2
  }

  function render() {
    const root = $("view-assets");
    if (st.view === "calcs") {
      root.replaceChildren(h("div", {class: "page-head"},
        h("div", {}, h("h1", {}, "Assets"), h("p", {class: "muted"}, `Calculations: tags worked out from other tags as their values arrive — efficiency, totals, alarms on conditions. Kept in history and bindable to assets like any tag. ${(st.calcs || []).length} calculation(s).`)),
        h("div", {class: "actions"}, viewSwitch(), can("engineer") ? h("button", {type: "button", class: "btn primary", id: "calc-new", onclick: () => startCalc(null)}, "New calculation") : null)),
        h("div", {class: "assets-grid"}, calcListPanel(), calcDetailPanel()));
      return;
    }
    if (st.view === "templates") {
      const n = (st.templates || []).length;
      root.replaceChildren(h("div", {class: "page-head"},
        h("div", {}, h("h1", {}, "Assets"), h("p", {class: "muted"}, `Templates: an equipment type defined once — its attributes and tag roles — and reused on every site, whatever protocol its tags come from. ${n} template(s).`)),
        h("div", {class: "actions"}, viewSwitch())), h("div", {class: "assets-grid"}, tplListPanel(), tplDetailPanel()));
      return;
    }
    const head = h("div", {class: "page-head"},
      h("div", {}, h("h1", {}, "Assets"),
        h("p", {class: "muted"}, `The plant as people know it: sites, areas, units and equipment, with the tags of each. ${st.assets.length.toLocaleString(window.OpcareI18n?.locale)} asset(s).`)),
      h("div", {class: "actions"}, viewSwitch(),
        can("engineer") ? h("button", {type: "button", class: "btn primary", id: "add-top", onclick: () => startAdd(null)}, "Add top-level asset") : null,
        h("button", {type: "button", class: "btn", id: "export", onclick: exportModel}, "Export"),
        can("engineer") ? h("label", {class: "btn", id: "import-label"}, "Import…",
          h("input", {type: "file", id: "import-file", accept: ".json,.csv,text/csv,application/json", hidden: true, onchange: importFile})) : null));
    root.replaceChildren(head, h("div", {class: "assets-grid"}, treePanel(), detailPanel()));
  }

  // ------------------------------------------------------------------ tree
  function treePanel() {
    const list = h("ul", {class: "tree", id: "asset-tree", role: "tree", "aria-label": "Asset hierarchy"});
    const q = st.q.trim().toLowerCase();
    if (q) {
      const hits = st.assets.filter((a) => a.name.toLowerCase().includes(q) || a.asset_id.includes(q) || Object.values(a.attrs || {}).some((v) => String(v).toLowerCase().includes(q)));
      hits.slice(0, MAX_SEARCH).forEach((a) => list.append(row(a, 0, true)));
      if (!hits.length) list.append(h("li", {class: "muted small"}, "No asset matches."));
      if (hits.length > MAX_SEARCH) list.append(h("li", {class: "muted small"}, `${hits.length - MAX_SEARCH} more: narrow the search.`));
    } else {
      const walk = (parent, depth) => (st.kids.get(parent) || []).forEach((a) => {
        list.append(row(a, depth, false));
        if (st.open.has(a.asset_id)) walk(a.asset_id, depth + 1);
      });
      walk("", 0);
      if (!st.assets.length) list.append(h("li", {class: "muted small empty-tree"}, can("engineer") ? "No assets yet. Add the enterprise or a site, or import a model." : "No assets yet."));
    }
    return h("section", {class: "panel tree-panel", "aria-labelledby": "h-tree"},
      h("div", {class: "panel-head"}, h("h2", {id: "h-tree"}, "Hierarchy"),
        h("span", {class: "muted small", id: "tree-ms", title: "time to load the model"}, `${st.loadedMs} ms`)),
      h("input", {type: "search", id: "asset-search", placeholder: "Find an asset, id or attribute…", value: st.q, autocomplete: "off",
        oninput: (e) => { st.q = e.target.value; const t = $("asset-tree"); if (t) t.replaceWith(treePanel().querySelector("#asset-tree")); }}),
      list);
  }

  function row(a, depth, flat) {
    const kids = st.kids.get(a.asset_id) || [];
    const isOpen = st.open.has(a.asset_id);
    const pathText = flat ? pathOf(a.asset_id).map((p) => p.name).join(" › ") : "";
    return h("li", {role: "treeitem", "aria-selected": st.sel === a.asset_id ? "true" : "false", "aria-expanded": kids.length ? String(isOpen) : undefined,
      class: `node${st.sel === a.asset_id ? " sel" : ""}`, style: `padding-left:${8 + depth * 18}px`, "data-id": a.asset_id},
      kids.length && !flat ? h("button", {type: "button", class: "twist", "aria-label": isOpen ? "Collapse" : "Expand",
        onclick: (e) => { e.stopPropagation(); if (isOpen) st.open.delete(a.asset_id); else st.open.add(a.asset_id); render(); }}, isOpen ? "▾" : "▸")
        : h("span", {class: "twist"}, ""),
      h("button", {type: "button", class: "node-btn", onclick: () => select(a.asset_id)},
        h("span", {class: `kind k-${a.kind}`, title: KIND_TEXT[a.kind]}, KIND_ICON[a.kind] || "•"), " ",
        h("span", {class: "node-name", translate: "no"}, nm(a)),
        a.tags ? h("span", {class: "muted small"}, ` · ${a.tags} tag${a.tags > 1 ? "s" : ""}`) : null,
        flat && pathText ? h("span", {class: "muted small node-path"}, ` — ${pathText}`) : null));
  }

  function pathOf(id) {
    const out = [];
    let p = st.byId.get(id)?.parent_id;
    while (p && st.byId.has(p) && out.length < 50) { out.unshift(st.byId.get(p)); p = st.byId.get(p).parent_id; }
    return out;
  }

  // ------------------------------------------------------------------ details
  function detailPanel() {
    if (st.form) return h("section", {class: "panel detail-panel"}, form());
    const d = st.detail;
    if (!d) return h("section", {class: "panel detail-panel"}, h("p", {class: "muted"}, st.assets.length ? "Choose an asset in the hierarchy." : "Start with the top of your organisation: the enterprise, or a site."));
    const crumbs = h("nav", {class: "crumbs", "aria-label": "Path"}, d.path.map((p) => [h("a", {href: `#asset-${encodeURIComponent(p.asset_id)}`, onclick: (e) => { e.preventDefault(); select(p.asset_id); }}, nm(p)), " › "]), h("b", {translate: "no"}, nm(d)));
    const ti = d.template_info, conf = d.conformance;
    const tAttrs = ti?.attributes || [];
    const attrs = [...tAttrs.map((a) => [`${a.name}${a.unit ? ` (${a.unit})` : ""}`, d.attrs?.[a.name], a.required]),
      ...Object.entries(d.attrs || {}).filter(([k]) => !tAttrs.some((a) => a.name === k)).map(([k, v]) => [k, v, false])];
    const shown = (v) => v === undefined || v === null || v === "" ? h("span", {class: "muted"}, "—") : typeof v === "boolean" ? (v ? "Yes" : "No") : String(v);
    return h("section", {class: "panel detail-panel", id: "asset-detail", "aria-labelledby": "a-name"},
      crumbs,
      h("div", {class: "detail-top"},
        h("div", {}, h("h2", {id: "a-name", translate: "no"}, nm(d)), h("div", {class: "muted small"}, `${KIND_TEXT[d.kind]} · ${d.asset_id}${d.updated ? ` · changed ${new Date(d.updated).toLocaleString(window.OpcareI18n?.locale, {dateStyle: "medium", timeStyle: "short"})} by ${d.updated_by}` : ""}`)),
        h("div", {class: "actions"},
          can("engineer") && d.allowed_children.length ? h("button", {type: "button", class: "btn primary", id: "add-child", onclick: () => startAdd(d)}, "Add child") : null,
          can("engineer") ? h("button", {type: "button", class: "btn", id: "edit-asset", onclick: () => startEdit(d)}, "Edit") : null,
          can("engineer") && ti && !ti.missing ? h("button", {type: "button", class: "btn", id: "auto-bind", onclick: () => startAuto(d)}, "Auto-bind…") : null,
          can("engineer") ? h("button", {type: "button", class: "btn", id: "bind-tags", onclick: () => startBind(d)}, "Tags…") : null,
          h("button", {type: "button", class: "btn ghost", id: "qr-stickers", title: "QR stickers for the technicians' app", onclick: async () => {
            const tok = (() => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return ""; } })();
            const res = await fetch(`/api/qr-stickers?parent=${encodeURIComponent(d.asset_id)}`, {headers: {Authorization: `Bearer ${tok}`}});
            const w = window.open("", "_blank");
            if (w) { w.document.write(await res.text()); w.document.close(); }
          }}, "QR stickers"),
          can("admin") ? h("button", {type: "button", class: "btn danger-ghost", id: "delete-asset", onclick: () => { st.deleting = d.asset_id; render(); }}, "Delete") : null)),
      st.deleting === d.asset_id ? deleteBox(d) : null,
      ti ? h("div", {class: "tpl-line", id: "a-template"}, "Template ", h("a", {href: `#template-${encodeURIComponent(ti.template_id)}`}, ti.name),
        ti.missing ? h("span", {class: "q q-bad"}, "template not found") : [h("span", {class: "muted small"}, ` · ${conf.bound} of ${conf.of} roles bound · `),
          conf.complete ? h("span", {class: "q q-good", id: "a-complete"}, "Complete") : h("span", {class: "q q-unc", id: "a-gaps"}, `${conf.problems} gap${conf.problems > 1 ? "s" : ""}`),
          conf.missing_attributes.length ? h("span", {class: "muted small"}, ` · missing: ${conf.missing_attributes.join(", ")}`) : null]) : null,
      d.description ? h("p", {}, d.description) : null,
      attrs.length ? h("table", {class: "grid attrs"}, h("tbody", {}, attrs.map(([k, v, req]) => h("tr", {}, h("th", {scope: "row"}, k, req ? h("span", {class: "req", title: "required"}, " *") : null), h("td", {}, shown(v)))))) : null,
      tagsPanel(d),
      (d.alarms || []).length ? h("div", {id: "a-alarms"}, h("h3", {}, `Alarms · ${d.alarms.length}`),
        h("ul", {class: "children"}, d.alarms.map((x) => h("li", {}, h("span", {class: `prio p-${x.priority}`}, x.priority), " ", x.message,
          h("span", {class: "muted small"}, ` · ${x.shelved ? "shelved" : {unack_active: "unacknowledged", ack_active: "acknowledged", unack_rtn: "cleared, not acknowledged"}[x.state]}`))),
          h("li", {}, h("a", {href: "#alarms"}, "All alarms")))) : null,
      h("h3", {}, `Contains · ${d.children.length}`),
      d.children.length ? h("ul", {class: "children"}, d.children.map((c) => h("li", {}, h("a", {href: `#asset-${encodeURIComponent(c.asset_id)}`,
        onclick: (e) => { e.preventDefault(); st.open.add(d.asset_id); select(c.asset_id); }}, `${KIND_ICON[c.kind]} ${c.name}`), c.tags ? h("span", {class: "muted small"}, ` · ${c.tags} tags`) : null)))
        : h("p", {class: "muted small"}, d.allowed_children.length ? `Nothing yet. It can hold: ${d.allowed_children.map((k) => KIND_TEXT[k].toLowerCase()).join(", ")}.` : "Nothing."));
  }

  function fmtV(b) {
    if (b.v === null || b.v === undefined) return "—";
    if (typeof b.v === "boolean") return b.v ? "ON" : "OFF";
    if (typeof b.v === "number") return `${Number.isInteger(b.v) ? b.v : b.v.toFixed(Math.abs(b.v) < 10 ? 3 : 2)}${b.unit ? " " + b.unit : ""}`;
    return String(b.v);
  }
  const qText = (q) => q === undefined || q === null ? ["q-unc", "no value"] : q >= 192 ? ["q-good", "Good"] : q >= 64 ? ["q-unc", "Uncertain"] : ["q-bad", "Bad"];

  function tagsPanel(d) {
    if (d.conformance) {
      const by = new Map(d.tag_bindings.map((b) => [b.role, b]));
      const line = (label, req, b, status) => { const [cls, txt] = STATUS[status]; const [qc, qt] = b ? qText(b.q) : ["", ""];
        return h("tr", {"data-role": b?.role || ""}, h("td", {}, label, req ? h("span", {class: "req", title: "required"}, " *") : null),
          h("td", {class: "mono small"}, b ? b.tag_id : h("span", {class: "muted"}, "—")), h("td", {class: "num"}, b ? fmtV(b) : ""),
          h("td", {}, b && b.known !== false ? h("span", {class: `q ${qc}`}, qt) : null), h("td", {}, h("span", {class: `q ${cls}`}, txt))); };
      const rows = [...d.conformance.roles.map((r) => line(r.label, r.required, by.get(r.role), r.status)),
        ...d.conformance.extra_roles.map((role) => line(role.replace(/_/g, " "), false, by.get(role), "extra"))];
      return h("div", {id: "a-tags"}, h("h3", {}, `Tags · ${d.conformance.bound} of ${d.conformance.of} roles bound${d.conformance.extra_roles.length ? ` · ${d.conformance.extra_roles.length} more` : ""}`),
        h("div", {class: "table-wrap plain"}, h("table", {class: "grid", id: "asset-tags"},
          h("thead", {}, h("tr", {}, ["Role", "Tag", "Value", "Quality", "Template"].map((x) => h("th", {scope: "col"}, x)))), h("tbody", {}, rows))),
        !d.tag_bindings.length && can("engineer") ? h("p", {class: "muted small"}, "Use Auto-bind… to find this asset's tags by name, in any source.") : null);
    }
    const rows = d.tag_bindings.map((b) => { const [cls, txt] = b.known ? qText(b.q) : ["q-bad", "not configured"];
      return h("tr", {}, h("td", {}, b.role.replace(/_/g, " ")), h("td", {class: "mono small"}, b.tag_id), h("td", {class: "num"}, fmtV(b)),
        h("td", {}, h("span", {class: `q ${cls}`}, txt)), h("td", {class: "muted small"}, b.ts ? new Date(b.ts).toLocaleTimeString() : "")); });
    return h("div", {id: "a-tags"}, h("h3", {}, `Tags · ${d.tag_bindings.length}`),
      rows.length ? h("div", {class: "table-wrap plain"}, h("table", {class: "grid", id: "asset-tags"},
        h("thead", {}, h("tr", {}, ["Role", "Tag", "Value", "Quality", "Device time"].map((x) => h("th", {scope: "col"}, x)))), h("tbody", {}, rows)))
        : h("p", {class: "muted small"}, can("engineer") ? "No tags bound yet: use Tags… to bind the values this asset has." : "No tags bound."));
  }

  // ------------------------------------------------------------------ add / edit
  function startAdd(parent) {
    const kinds = parent ? parent.allowed_children : ["enterprise", "site"];
    st.form = {mode: "add", parent: parent?.asset_id || null, parentName: parent?.name, kinds, kind: kinds[kinds.length > 1 && parent ? (parent.kind === "area" ? 1 : 0) : 0] || kinds[0],
      name: "", asset_id: "", description: "", attrs: [["", ""]], template: "", tpl: null, tvals: {}, prefix: "", source: ""};
    st.error = null; render(); $("f-name")?.focus();
    ensureSources();
  }
  async function startEdit(d) {
    const tpl = d.template_info && !d.template_info.missing ? await fullTemplate(d.template) : null;
    const names = new Set((tpl?.attributes || []).map((a) => a.name));
    st.form = {mode: "edit", asset_id: d.asset_id, kind: d.kind, kinds: [d.kind], name: d.name, name_ar: d.name_ar || "", description: d.description || "", parent: d.parent_id,
      attrs: [...Object.entries(d.attrs || {}).filter(([k]) => !names.has(k)).map(([k, v]) => [k, String(v)]), ["", ""]],
      template: d.template || "", tpl, tvals: Object.fromEntries(Object.entries(d.attrs || {}).filter(([k]) => names.has(k)).map(([k, v]) => [k, typeof v === "boolean" ? String(v) : String(v)]))};
    st.error = null; render(); $("f-name")?.focus();
  }
  function startBind(d) {
    st.form = {mode: "tags", asset_id: d.asset_id, name: d.name, rows: [...d.tag_bindings.map((b) => ({role: b.role, tag_id: b.tag_id})), {role: "", tag_id: ""}], q: ""};
    st.error = null; render();
    if (!st.tags) api("/api/tags?limit=20000").then((r) => { st.tags = r.ok ? r.data : []; if (st.form?.mode === "tags") render(); });
  }

  function attrInput(a, i, vals) {
    const id = `t-attr-${i}`, v = vals[a.name] ?? "", set = (e) => { vals[a.name] = e.target.value; };
    const label = `${a.name}${a.unit ? ` (${a.unit})` : ""}`;
    if (a.type === "choice") return h("select", {id, "aria-label": label, onchange: set}, h("option", {value: ""}, "—"), a.choices.map((c) => h("option", {value: c, selected: String(v) === c ? true : undefined}, c)));
    if (a.type === "bool") return h("select", {id, "aria-label": label, onchange: set}, [["", "—"], ["true", "Yes"], ["false", "No"]].map(([x, t]) => h("option", {value: x, selected: String(v) === x ? true : undefined}, t)));
    return h("input", {id, "aria-label": label, value: v, type: a.type === "date" ? "date" : a.type === "number" ? "number" : "text", step: a.type === "number" ? "any" : undefined, oninput: set});
  }

  function form() {
    const f = st.form;
    if (f.mode === "tags") return bindForm(f);
    if (f.mode === "move") return moveForm(f);
    if (f.mode === "auto") return autoForm(f);
    const field = (label, input, help) => h("label", {class: "field"}, h("span", {}, label), input, help ? h("span", {class: "muted small"}, help) : null);
    const kindSel = h("select", {id: "f-kind", disabled: f.mode === "edit" ? true : undefined, onchange: (e) => {
      f.kind = e.target.value; if (f.tpl && f.tpl.kind !== f.kind) { f.template = ""; f.tpl = null; } render(); }},
      f.kinds.map((k) => h("option", {value: k, selected: k === f.kind ? true : undefined}, KIND_TEXT[k])));
    const choices = (st.templates || []).filter((t) => t.kind === f.kind);
    const tplSel = choices.length || f.template ? h("select", {id: "f-template", onchange: async (e) => {
      f.template = e.target.value; f.tpl = await fullTemplate(f.template);
      for (const a of f.tpl?.attributes || []) if (f.tvals[a.name] === undefined && a.default !== undefined) f.tvals[a.name] = String(a.default);
      render(); }},
      h("option", {value: ""}, "— none —"), choices.map((t) => h("option", {value: t.template_id, selected: t.template_id === f.template ? true : undefined}, t.name))) : null;
    const tAttrs = f.tpl?.attributes || [];
    const typed = tAttrs.map((a, i) => h("tr", {}, h("th", {scope: "row"}, a.name, a.unit ? h("span", {class: "muted small"}, ` (${a.unit})`) : null, a.required ? h("span", {class: "req", title: "required"}, " *") : null),
      h("td", {}, attrInput(a, i, f.tvals))));
    const attrRows = f.attrs.map((pair, i) => h("tr", {},
      h("td", {}, h("input", {value: pair[0], placeholder: i === 0 && !tAttrs.length ? "e.g. Manufacturer" : "", "aria-label": `Attribute ${i + 1} name`, oninput: (e) => { pair[0] = e.target.value; if (i === f.attrs.length - 1 && e.target.value) { f.attrs.push(["", ""]); render(); focusLast(`a-name-${i}`); } }, id: `a-name-${i}`})),
      h("td", {}, h("input", {value: pair[1], placeholder: i === 0 && !tAttrs.length ? "e.g. Grundfos" : "", "aria-label": `Attribute ${i + 1} value`, oninput: (e) => { pair[1] = e.target.value; }}))));
    const sources = st.sources || [];
    return h("form", {class: "asset-form", id: "asset-form", onsubmit: save},
      h("h2", {}, f.mode === "add" ? (f.parent ? `Add to ${f.parentName}` : "Add a top-level asset") : `Edit ${f.name}`),
      h("div", {class: "form-grid"},
        field("Kind", kindSel, f.mode === "add" ? "Where it sits in the ISA-95 hierarchy." : null),
        tplSel ? field("Template", tplSel, "An equipment type: its attributes and the tags it has.") : null,
        field("Name", h("input", {id: "f-name", required: true, maxlength: 200, value: f.name, oninput: (e) => { f.name = e.target.value; }})),
        field("Name in Arabic", h("input", {id: "f-name-ar", dir: "rtl", maxlength: 200, value: f.name_ar || "", placeholder: "مضخة رفع P-1", oninput: (e) => { f.name_ar = e.target.value; }})),
        f.mode === "add" ? field("Id (optional)", h("input", {id: "f-id", maxlength: 100, value: f.asset_id, placeholder: "made from the name", oninput: (e) => { f.asset_id = e.target.value.trim().toLowerCase(); }}),
          "Lower-case letters, digits, dot, dash; it cannot change later.") : null),
      field("Description", h("textarea", {id: "f-desc", rows: 2, maxlength: 2000, oninput: (e) => { f.description = e.target.value; }}, f.description)),
      h("h3", {}, "Attributes"),
      tAttrs.length ? h("table", {class: "grid compact attrs", id: "t-attrs"}, h("tbody", {}, typed)) : h("p", {class: "muted small"}, "Nameplate and location data: manufacturer, model, serial number, rated power, commissioning date …"),
      tAttrs.length ? h("p", {class: "muted small"}, "Other attributes:") : null,
      h("table", {class: "grid compact"}, h("tbody", {}, attrRows)),
      f.mode === "add" && f.tpl ? [h("h3", {}, "Tags"),
        h("p", {class: "muted small"}, `Bind its ${f.tpl.roles.length} tag roles now: give the tag prefix of this ${KIND_TEXT[f.kind].toLowerCase()} (e.g. ps-west.p101.) or its source. Or later, with Auto-bind on the asset.`),
        h("div", {class: "form-grid"},
          field("Tag prefix", h("input", {id: "f-prefix", value: f.prefix, placeholder: "site.equipment.", oninput: (e) => { f.prefix = e.target.value.trim(); }})),
          field("or source", h("select", {id: "f-source", onchange: (e) => { f.source = e.target.value; }}, h("option", {value: ""}, "—"),
            sources.map((x) => h("option", {value: x.id, selected: x.id === f.source ? true : undefined}, `${x.name || x.id} (${x.id})`)))))] : null,
      st.error ? h("div", {class: "error", role: "alert", id: "form-error"}, st.error) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel"),
        f.mode === "edit" ? h("button", {type: "button", class: "btn", id: "move-asset", onclick: () => { st.form = {mode: "move", asset_id: f.asset_id, name: f.name, kind: f.kind, q: ""}; render(); }}, "Move…") : null,
        h("button", {type: "submit", class: "btn primary", id: "save-asset"}, f.mode === "add" ? "Add" : "Save")));
  }
  function focusLast(id) { setTimeout(() => { const e = $(id); if (e) { e.focus(); e.setSelectionRange(e.value.length, e.value.length); } }, 0); }

  async function save(ev) {
    ev.preventDefault();
    const f = st.form;
    const attrs = {};
    for (const [k, v] of f.attrs) { if (k.trim() && v.trim()) attrs[k.trim()] = /^-?\d+(\.\d+)?$/.test(v.trim()) ? Number(v.trim()) : v.trim(); }
    for (const a of f.tpl?.attributes || []) { const v = String(f.tvals[a.name] ?? "").trim(); if (v) attrs[a.name] = v; }
    const doc = {name: f.name.trim(), name_ar: (f.name_ar || "").trim() || null, description: f.description.trim(), attrs, template: f.template || null};
    const r = f.mode === "add" ? await api("/api/assets", "POST", {...doc, kind: f.kind, parent_id: f.parent, ...(f.asset_id ? {asset_id: f.asset_id} : {})})
      : await api(`/api/assets/${encodeURIComponent(f.asset_id)}`, "PUT", doc);
    if (!r.ok) { st.error = msg(r) + (r.data?.error?.details?.length > 1 ? ` (${r.data.error.details.length} problems)` : ""); render(); return; }
    let note = f.mode === "add" ? `${r.data.name} was added.` : `${r.data.name} was saved.`;
    if (f.mode === "add" && f.template && (f.prefix || f.source)) {
      const b = await api(`/api/assets/${encodeURIComponent(r.data.asset_id)}/auto-bind`, "POST", {prefix: f.prefix, source_id: f.source || undefined, apply: true});
      note += b.ok ? ` ${b.data.proposal.bindings.length} of ${f.tpl.roles.length} tag roles bound${b.data.proposal.missing_required.length ? `; not found: ${b.data.proposal.missing_required.join(", ")}` : ""}.` : ` Tags not bound: ${msg(b)}`;
    }
    toast(note);
    if (f.parent) st.open.add(f.parent);
    st.form = null; await Promise.all([load(), loadTemplates()]); st.sel = r.data.asset_id; history.replaceState(null, "", `#asset-${encodeURIComponent(st.sel)}`); revealPath(st.sel); await loadDetail(); render();
  }

  // ------------------------------------------------------------------ auto-bind (template roles -> tags, any protocol)
  async function startAuto(d) {
    const tpl = await fullTemplate(d.template);
    const bound = d.tag_bindings.map((b) => b.tag_id);
    let prefix = "";
    if (bound.length) { prefix = bound.reduce((a, b) => { let i = 0; while (i < a.length && a[i] === b[i]) i++; return a.slice(0, i); }); prefix = prefix.slice(0, prefix.lastIndexOf(".") + 1); }
    st.form = {mode: "auto", asset_id: d.asset_id, name: d.name, tpl, prefix, source: "", proposal: null, pick: {}, current: Object.fromEntries(d.tag_bindings.map((b) => [b.role, b.tag_id]))};
    st.error = null; render(); $("ab-prefix")?.focus();
    await ensureSources(); if (st.form?.mode === "auto") render();
  }
  async function findTags(f) {
    const r = await api(`/api/assets/${encodeURIComponent(f.asset_id)}/auto-bind`, "POST", {prefix: f.prefix, source_id: f.source || undefined, template_id: f.tpl.template_id});
    if (!r.ok) { st.error = msg(r); render(); return; }
    st.error = null; f.proposal = r.data.proposal;
    f.pick = {...f.current, ...Object.fromEntries(f.proposal.bindings.map((b) => [b.role, b.tag_id]))};
    render();
  }
  function autoForm(f) {
    const field = (label, input) => h("label", {class: "field"}, h("span", {}, label), input);
    const p = f.proposal;
    const byRole = new Map((p?.bindings || []).map((b) => [b.role, b]));
    const pool = p ? [...new Set([...p.bindings.map((b) => b.tag_id), ...p.unmatched_tags, ...Object.values(f.current)])].sort() : [];
    const rows = p ? f.tpl.roles.map((r) => { const b = byRole.get(r.role);
      return h("tr", {}, h("td", {}, r.label, r.required ? h("span", {class: "req", title: "required"}, " *") : null, h("div", {class: "muted small mono"}, r.role)),
        h("td", {}, h("select", {id: `ab-${r.role}`, "aria-label": r.label, onchange: (e) => { f.pick[r.role] = e.target.value; }},
          h("option", {value: ""}, "— none —"), pool.map((t) => h("option", {value: t, selected: f.pick[r.role] === t ? true : undefined}, t)))),
        h("td", {class: "muted small"}, b ? [`“${b.matched}” in the ${b.via === "name" ? "address name" : "tag id"}`, b.unit ? ` · ${b.unit}` : "",
          b.alternatives.length ? h("div", {class: "warn-text"}, `Also matches: ${b.alternatives.join(", ")}`) : null] : (r.required ? h("span", {class: "q q-bad"}, "not found") : "not found"))); }) : [];
    const sources = st.sources || [];
    return h("form", {class: "asset-form", id: "auto-form", onsubmit: (e) => { e.preventDefault(); saveAuto(f); }},
      h("h2", {}, `Auto-bind ${f.name}`),
      h("p", {class: "muted small"}, `Finds the tags of each role of ${f.tpl.name} by name — in the tag ids and in the point addresses (OPC UA browse names, JSON keys, metrics …) — and checks each tag's data type and unit.`),
      h("div", {class: "form-grid"},
        field("Tag prefix", h("input", {id: "ab-prefix", value: f.prefix, placeholder: "e.g. ps-west.p101.", oninput: (e) => { f.prefix = e.target.value.trim(); }})),
        field("or source", h("select", {id: "ab-source", onchange: (e) => { f.source = e.target.value; }}, h("option", {value: ""}, "—"),
          sources.map((x) => h("option", {value: x.id, selected: x.id === f.source ? true : undefined}, `${x.name || x.id} (${x.id})`))))),
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn", id: "ab-find", onclick: () => findTags(f)}, "Find tags")),
      p ? h("p", {class: "small", id: "ab-summary"}, `${p.bindings.length} of ${f.tpl.roles.length} roles found among ${p.candidates} tag(s)`,
        p.missing_required.length ? h("span", {class: "q q-bad"}, ` required not found: ${p.missing_required.join(", ")}`) : null,
        p.ambiguous.length ? h("span", {class: "q q-unc"}, ` check: ${p.ambiguous.join(", ")}`) : null,
        p.rejected.length ? h("span", {class: "muted"}, ` · ${p.rejected.length} name match(es) refused for type or unit`) : null,
        p.bound_elsewhere.length ? h("span", {class: "muted"}, ` · ${p.bound_elsewhere.length} tag(s) already on other assets`) : null) : null,
      p ? h("table", {class: "grid compact", id: "ab-table"}, h("thead", {}, h("tr", {}, ["Role", "Tag", "Why"].map((x) => h("th", {scope: "col"}, x)))), h("tbody", {}, rows)) : null,
      p && p.rejected.length ? h("details", {}, h("summary", {class: "small"}, "Refused matches"), h("ul", {class: "small"}, p.rejected.slice(0, 30).map((x) => h("li", {}, `${x.tag_id} → ${x.role}: ${x.reason}`)))) : null,
      st.error ? h("div", {class: "error", role: "alert", id: "form-error"}, st.error) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel"),
        p ? h("button", {type: "submit", class: "btn primary", id: "ab-save"}, "Save bindings") : null));
  }
  async function saveAuto(f) {
    const roles = new Set(f.tpl.roles.map((r) => r.role));
    const bindings = Object.entries(f.pick).filter(([role, t]) => t && roles.has(role)).map(([role, tag_id]) => ({role, tag_id}));
    const tags = bindings.map((b) => b.tag_id);
    if (new Set(tags).size !== tags.length) { st.error = "A tag is chosen for two roles."; render(); return; }
    const keep = Object.entries(f.current).filter(([role, t]) => !roles.has(role) && !tags.includes(t)).map(([role, tag_id]) => ({role, tag_id}));
    const r = await api(`/api/assets/${encodeURIComponent(f.asset_id)}/tags`, "PUT", {tags: [...keep, ...bindings]});
    if (!r.ok) { st.error = msg(r); render(); return; }
    toast(`${bindings.length} of ${f.tpl.roles.length} roles of ${f.name} bound.`);
    st.form = null; await load(); await loadDetail(); render();
  }

  // ------------------------------------------------------------------ move
  function moveForm(f) {
    const KIND_PARENTS = {enterprise: [null], site: [null, "enterprise"], area: ["site"], unit: ["area"], equipment: ["area", "unit", "equipment"]};
    const ok = KIND_PARENTS[f.kind] || [];
    const below = new Set([f.asset_id]);                       // not under itself or its own children
    let grew = true;
    while (grew) { grew = false; for (const a of st.assets) if (a.parent_id && below.has(a.parent_id) && !below.has(a.asset_id)) { below.add(a.asset_id); grew = true; } }
    const q = f.q.toLowerCase();
    const targets = st.assets.filter((a) => ok.includes(a.kind) && !below.has(a.asset_id) && (!q || a.name.toLowerCase().includes(q))).slice(0, 200);
    return h("div", {class: "asset-form", id: "move-form"}, h("h2", {}, `Move ${f.name}`),
      h("p", {class: "muted small"}, `A ${KIND_TEXT[f.kind].toLowerCase()} can go under: ${ok.map((k) => k ? KIND_TEXT[k].toLowerCase() : "the top level").join(", ")}.`),
      h("input", {type: "search", id: "move-search", placeholder: "Find the new place…", value: f.q, oninput: (e) => { f.q = e.target.value; const n = moveForm(f); $("move-form").replaceWith(n); $("move-search").focus(); }}),
      h("ul", {class: "children"}, [...(ok.includes(null) ? [h("li", {}, h("button", {type: "button", class: "linkish", onclick: () => move(f, null)}, "Top level"))] : []),
        ...targets.map((a) => h("li", {}, h("button", {type: "button", class: "linkish", "data-target": a.asset_id, onclick: () => move(f, a.asset_id)},
          `${KIND_ICON[a.kind]} ${a.name}`), h("span", {class: "muted small"}, ` — ${pathOf(a.asset_id).map((p) => p.name).join(" › ")}`)))]),
      st.error ? h("div", {class: "error", role: "alert"}, st.error) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel")));
  }
  async function move(f, parent) {
    const r = await api(`/api/assets/${encodeURIComponent(f.asset_id)}`, "PUT", {parent_id: parent});
    if (!r.ok) { st.error = msg(r); render(); return; }
    toast(`${f.name} was moved.`);
    st.form = null; await load(); revealPath(f.asset_id); await loadDetail(); render();
  }

  // ------------------------------------------------------------------ tag bindings
  function bindForm(f) {
    const used = new Set(f.rows.map((r) => r.tag_id).filter(Boolean));
    const q = f.q.toLowerCase();
    const pick = (st.tags || []).filter((t) => !used.has(t.tag_id) && (!q || t.tag_id.toLowerCase().includes(q))).slice(0, 50);
    const rows = f.rows.map((r, i) => h("tr", {},
      h("td", {}, h("input", {value: r.role, placeholder: "e.g. outlet_pressure", "aria-label": `Role ${i + 1}`, id: `b-role-${i}`, oninput: (e) => { r.role = e.target.value.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_"); e.target.value = r.role; }})),
      h("td", {class: "mono small"}, r.tag_id || h("span", {class: "muted"}, "choose a tag below")),
      h("td", {}, r.tag_id ? h("button", {type: "button", class: "btn ghost", onclick: () => { f.rows.splice(i, 1); render(); }}, "Remove") : null)));
    return h("form", {class: "asset-form", id: "bind-form", onsubmit: saveTags},
      h("h2", {}, `Tags of ${f.name}`),
      h("p", {class: "muted small"}, "A role names what the value means for this asset (running, outlet_pressure, power). A tag belongs to one asset."),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Role", "Tag", ""].map((x) => h("th", {}, x)))), h("tbody", {}, rows)),
      h("input", {type: "search", id: "tag-search", placeholder: st.tags ? `Find a tag among ${st.tags.length.toLocaleString(window.OpcareI18n?.locale)}…` : "Loading tags…", value: f.q,
        oninput: (e) => { f.q = e.target.value; const n = bindForm(f); $("bind-form").replaceWith(n); const s = $("tag-search"); s.focus(); s.setSelectionRange(s.value.length, s.value.length); }}),
      h("ul", {class: "children tag-pick"}, pick.map((t) => h("li", {}, h("button", {type: "button", class: "linkish", "data-tag": t.tag_id, onclick: () => {
        const blank = f.rows.find((r) => !r.tag_id);
        const role = t.tag_id.split(".").pop().replace(/[^a-z0-9]+/gi, "_").toLowerCase().replace(/^[^a-z]+/, "") || "value";
        if (blank) { blank.tag_id = t.tag_id; blank.role = blank.role || role; } else f.rows.push({role, tag_id: t.tag_id});
        f.rows.push({role: "", tag_id: ""}); f.q = ""; render(); }}, t.tag_id), h("span", {class: "muted small"}, ` ${t.unit || ""} · ${t.source_id}`)))),
      st.error ? h("div", {class: "error", role: "alert", id: "form-error"}, st.error) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel"),
        h("button", {type: "submit", class: "btn primary", id: "save-tags"}, "Save tags")));
  }
  async function saveTags(ev) {
    ev.preventDefault();
    const f = st.form;
    const tags = f.rows.filter((r) => r.tag_id).map((r) => ({role: r.role, tag_id: r.tag_id}));
    const r = await api(`/api/assets/${encodeURIComponent(f.asset_id)}/tags`, "PUT", {tags});
    if (!r.ok) { st.error = msg(r); render(); return; }
    toast(`${tags.length} tag(s) bound to ${f.name}.`);
    st.form = null; await load(); await loadDetail(); render();
  }

  // ------------------------------------------------------------------ delete, import, export
  const under = (id) => (st.kids.get(id) || []).reduce((s, c) => s + 1 + under(c.asset_id), 0);
  function deleteBox(d) {
    const n = under(d.asset_id);
    return h("div", {class: "confirm", role: "alertdialog", id: "delete-box"},
      h("p", {}, n ? `Delete ${d.name} and the ${n} asset(s) under it? Their tag bindings go too; the tags and their history stay.` : `Delete ${d.name}? The tags and their history stay.`),
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.deleting = null; render(); }}, "Cancel"),
        h("button", {type: "button", class: "btn danger", id: "confirm-delete", onclick: () => remove(d, n)}, n ? `Delete ${n + 1} assets` : "Delete")));
  }
  async function remove(d, n) {
    st.deleting = null;
    const r = await api(`/api/assets/${encodeURIComponent(d.asset_id)}${n ? "?recursive=1" : ""}`, "DELETE");
    if (!r.ok) { toast(msg(r), "error"); render(); return; }
    toast(`${r.data.deleted} asset(s) deleted.`);
    st.sel = d.parent_id || null; history.replaceState(null, "", st.sel ? `#asset-${encodeURIComponent(st.sel)}` : "#assets");
    await load(); await loadDetail(); render();
  }

  async function exportModel() {
    const r = await api("/api/assets-export");
    if (!r.ok) { toast(msg(r), "error"); return; }
    const csvCell = (v) => /[",\n;]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v);
    const attrKeys = [...new Set(r.data.assets.flatMap((a) => Object.keys(a.attrs || {})))];
    const lines = [["asset_id", "parent_id", "kind", "name", "description", "tags", ...attrKeys].join(",")];
    for (const a of r.data.assets) lines.push([a.asset_id, a.parent_id || "", a.kind, a.name, a.description || "", (a.tags || []).map((t) => `${t.role}=${t.tag_id}`).join("; "),
      ...attrKeys.map((k) => (a.attrs || {})[k] ?? "")].map(csvCell).join(","));
    const save = (name, text, type) => { const url = URL.createObjectURL(new Blob([text], {type})); const el = h("a", {href: url, download: name}); document.body.append(el); el.click(); el.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000); };
    save("opcare-assets.json", JSON.stringify(r.data, null, 2), "application/json");
    save("opcare-assets.csv", "﻿" + lines.join("\r\n"), "text/csv");
    toast(`${r.data.assets.length} asset(s) exported as JSON and CSV (opens in Excel).`);
  }

  async function importFile(ev) {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (!file) return;
    const text = await file.text();
    let body;
    if (/\.json$/i.test(file.name) || text.trim().startsWith("{")) {
      try { body = JSON.parse(text); } catch (e) { toast("The file is not valid JSON.", "error"); return; }
    } else body = {csv: text};
    const r = await api("/api/assets-import", "POST", body);
    if (!r.ok) {
      const det = r.data?.error?.details || [];
      toast(`${msg(r)}${det.length > 1 ? " First problems: " + det.slice(1, 4).join(" · ") : ""}`, "error");
      return;
    }
    toast(`${r.data.imported} asset(s) imported.`);
    await load(); render();
  }

  // ------------------------------------------------------------------ templates view (roadmap step 1.2)
  function tplListPanel() {
    const groups = new Map();
    for (const t of st.templates || []) { if (!groups.has(t.industry)) groups.set(t.industry, []); groups.get(t.industry).push(t); }
    return h("section", {class: "panel tree-panel", "aria-labelledby": "h-tpl"},
      h("div", {class: "panel-head"}, h("h2", {id: "h-tpl"}, "Templates")),
      h("ul", {class: "tree", id: "tpl-list"}, [...groups.entries()].map(([ind, list]) => [
        h("li", {class: "tpl-group muted small"}, ind),
        list.map((t) => h("li", {class: `node${st.tpl?.template_id === t.template_id ? " sel" : ""}`, "data-tpl": t.template_id},
          h("a", {class: "node-btn", href: `#template-${encodeURIComponent(t.template_id)}`},
            h("span", {class: "node-name"}, t.name), " ", h("span", {class: `badge ${t.builtin ? "b-builtin" : "b-custom"}`}, t.builtin ? "Built-in" : "Custom"),
            h("div", {class: "muted small"}, `${t.roles} roles · ${t.attributes} attributes${t.used_by ? ` · used by ${t.used_by}` : ""}`))))])));
  }

  function tplDetailPanel() {
    if (st.tform?.mode === "edit") return h("section", {class: "panel detail-panel"}, tplForm(st.tform));
    if (st.tform?.mode === "inst") return h("section", {class: "panel detail-panel"}, instForm(st.tform));
    const t = st.tpl;
    if (!t) return h("section", {class: "panel detail-panel"}, h("p", {class: "muted"}, "Choose a template. The built-in ones are industry packs; copy one to make it your own."));
    return h("section", {class: "panel detail-panel", id: "tpl-detail", "aria-labelledby": "tpl-name"},
      h("div", {class: "detail-top"},
        h("div", {}, h("h2", {id: "tpl-name"}, t.name), h("div", {class: "muted small"}, `${t.industry} · ${KIND_TEXT[t.kind]} · ${t.template_id} · version ${t.version}${t.builtin ? " · built-in" : ""} · used by ${t.used_by} asset(s)`)),
        h("div", {class: "actions"},
          can("engineer") ? h("button", {type: "button", class: "btn primary", id: "tpl-create", onclick: startInst}, "Create assets…") : null,
          can("engineer") ? h("button", {type: "button", class: "btn", id: "tpl-copy", onclick: () => copyTpl(t)}, "Copy to customise") : null,
          can("engineer") && !t.builtin ? h("button", {type: "button", class: "btn", id: "tpl-edit", onclick: () => startTplEdit(t)}, "Edit") : null,
          can("admin") && !t.builtin ? h("button", {type: "button", class: "btn danger-ghost", id: "tpl-delete", onclick: () => { st.tplDeleting = true; render(); }}, "Delete") : null)),
      st.tplDeleting ? h("div", {class: "confirm", role: "alertdialog"}, h("p", {}, t.used_by ? `${t.used_by} asset(s) use ${t.name}: change their template first.` : `Delete the template ${t.name}?`),
        h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.tplDeleting = false; render(); }}, "Cancel"),
          t.used_by ? null : h("button", {type: "button", class: "btn danger", id: "tpl-confirm-delete", onclick: () => deleteTpl(t)}, "Delete"))) : null,
      t.description ? h("p", {}, t.description) : null,
      h("h3", {}, `Attributes · ${t.attributes.length}`),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Name", "Type", "Unit", "Required", "Choices"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, t.attributes.map((a) => h("tr", {}, h("td", {}, a.name), h("td", {}, a.type), h("td", {}, a.unit || ""), h("td", {}, a.required ? "yes" : ""), h("td", {class: "small"}, (a.choices || []).join(", ")))))),
      h("h3", {}, `Tag roles · ${t.roles.length}`),
      h("table", {class: "grid compact", id: "tpl-roles"}, h("thead", {}, h("tr", {}, ["Role", "Type", "Units", "Required", "Found by"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, t.roles.map((r) => h("tr", {}, h("td", {}, r.label, h("div", {class: "muted small mono"}, r.role)), h("td", {}, r.data_type), h("td", {class: "small"}, (r.units || []).join(", ")),
          h("td", {}, r.required ? "yes" : ""), h("td", {class: "small muted"}, r.match.join(" · ")))))));
  }

  async function copyTpl(t) {
    const r = await api("/api/templates", "POST", {copy_of: t.template_id});
    if (!r.ok) { toast(msg(r), "error"); return; }
    toast(`${r.data.name} was created: change it as you need.`);
    st.tplCache.set(r.data.template_id, r.data);
    history.replaceState(null, "", `#template-${encodeURIComponent(r.data.template_id)}`);
    await loadTemplates(); st.tpl = r.data; startTplEdit(r.data);
  }
  async function deleteTpl(t) {
    st.tplDeleting = false;
    const r = await api(`/api/templates/${encodeURIComponent(t.template_id)}`, "DELETE");
    if (!r.ok) { toast(msg(r), "error"); render(); return; }
    toast(`${t.name} was deleted.`);
    st.tplCache.delete(t.template_id); st.tpl = null; history.replaceState(null, "", "#templates");
    await loadTemplates(); render();
  }

  function startTplEdit(t) {
    st.tform = {mode: "edit", template_id: t.template_id, name: t.name, industry: t.industry, description: t.description || "",
      attributes: t.attributes.map((a) => ({...a, choices: (a.choices || []).join(", ")})),
      roles: t.roles.map((r) => ({...r, units: (r.units || []).join(", "), match: r.match.join(", ")}))};
    st.terror = null; render(); $("te-name")?.focus();
  }
  function tplForm(f) {
    const field = (label, input) => h("label", {class: "field"}, h("span", {}, label), input);
    const sel = (id, opts, v, on) => h("select", {id, onchange: on}, opts.map((o) => h("option", {value: o, selected: o === v ? true : undefined}, o)));
    const del = (list, i) => h("button", {type: "button", class: "btn ghost small", "aria-label": "Remove", onclick: () => { list.splice(i, 1); render(); }}, "✕");
    const attrRows = f.attributes.map((a, i) => h("tr", {},
      h("td", {}, h("input", {id: `te-a-name-${i}`, value: a.name, "aria-label": "Attribute name", oninput: (e) => { a.name = e.target.value; }})),
      h("td", {}, sel(`te-a-type-${i}`, ATTR_TYPES, a.type, (e) => { a.type = e.target.value; render(); })),
      h("td", {}, h("input", {id: `te-a-unit-${i}`, value: a.unit || "", size: 6, "aria-label": "Unit", oninput: (e) => { a.unit = e.target.value; }})),
      h("td", {}, h("input", {type: "checkbox", id: `te-a-req-${i}`, checked: a.required ? true : undefined, "aria-label": "Required", onchange: (e) => { a.required = e.target.checked; }})),
      h("td", {}, a.type === "choice" ? h("input", {id: `te-a-choices-${i}`, value: a.choices, placeholder: "A, B, C", "aria-label": "Choices", oninput: (e) => { a.choices = e.target.value; }}) : null),
      h("td", {}, del(f.attributes, i))));
    const roleRows = f.roles.map((r, i) => h("tr", {},
      h("td", {}, h("input", {id: `te-r-role-${i}`, value: r.role, size: 14, "aria-label": "Role", oninput: (e) => { r.role = e.target.value.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_"); e.target.value = r.role; }})),
      h("td", {}, h("input", {id: `te-r-label-${i}`, value: r.label || "", size: 16, "aria-label": "Label", oninput: (e) => { r.label = e.target.value; }})),
      h("td", {}, sel(`te-r-type-${i}`, ROLE_TYPES, r.data_type, (e) => { r.data_type = e.target.value; })),
      h("td", {}, h("input", {id: `te-r-units-${i}`, value: r.units, size: 8, placeholder: "bar, kPa", "aria-label": "Units", oninput: (e) => { r.units = e.target.value; }})),
      h("td", {}, h("input", {type: "checkbox", id: `te-r-req-${i}`, checked: r.required ? true : undefined, "aria-label": "Required", onchange: (e) => { r.required = e.target.checked; }})),
      h("td", {}, h("input", {id: `te-r-match-${i}`, value: r.match, placeholder: "seal leak, leak", "aria-label": "Found by", oninput: (e) => { r.match = e.target.value; }})),
      h("td", {}, del(f.roles, i))));
    return h("form", {class: "asset-form", id: "tpl-form", onsubmit: saveTpl},
      h("h2", {}, `Edit ${f.name}`),
      h("div", {class: "form-grid"},
        field("Name", h("input", {id: "te-name", required: true, maxlength: 120, value: f.name, oninput: (e) => { f.name = e.target.value; }})),
        field("Industry", h("input", {id: "te-industry", maxlength: 80, value: f.industry, oninput: (e) => { f.industry = e.target.value; }}))),
      field("Description", h("textarea", {id: "te-desc", rows: 2, oninput: (e) => { f.description = e.target.value; }}, f.description)),
      h("h3", {}, "Attributes"),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Name", "Type", "Unit", "Req.", "Choices", ""].map((x) => h("th", {scope: "col"}, x)))), h("tbody", {}, attrRows)),
      h("button", {type: "button", class: "btn ghost", id: "te-add-attr", onclick: () => { f.attributes.push({name: "", type: "text", unit: "", required: false, choices: ""}); render(); }}, "+ Attribute"),
      h("h3", {}, "Tag roles"),
      h("p", {class: "muted small"}, "Found by: the words that name this value in tag ids and point addresses, most specific first. Units: those the value may have (empty: any)."),
      h("table", {class: "grid compact", id: "te-roles"}, h("thead", {}, h("tr", {}, ["Role", "Label", "Type", "Units", "Req.", "Found by", ""].map((x) => h("th", {scope: "col"}, x)))), h("tbody", {}, roleRows)),
      h("button", {type: "button", class: "btn ghost", id: "te-add-role", onclick: () => { f.roles.push({role: "", label: "", data_type: "number", units: "", required: false, match: ""}); render(); $(`te-r-role-${f.roles.length - 1}`)?.focus(); }}, "+ Role"),
      st.terror ? h("div", {class: "error", role: "alert", id: "tpl-error"}, st.terror) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.tform = null; render(); }}, "Cancel"),
        h("button", {type: "submit", class: "btn primary", id: "tpl-save"}, "Save template")));
  }
  async function saveTpl(ev) {
    ev.preventDefault();
    const f = st.tform;
    const doc = {name: f.name.trim(), industry: f.industry.trim(), description: f.description.trim(),
      attributes: f.attributes.filter((a) => a.name.trim()).map((a) => ({name: a.name.trim(), type: a.type, ...(a.unit ? {unit: a.unit.trim()} : {}), ...(a.required ? {required: true} : {}),
        ...(a.type === "choice" ? {choices: csvList(a.choices)} : {}), ...(a.default !== undefined ? {default: a.default} : {})})),
      roles: f.roles.filter((r) => r.role).map((r) => ({role: r.role, label: (r.label || "").trim(), data_type: r.data_type, ...(csvList(r.units).length ? {units: csvList(r.units)} : {}),
        ...(r.required ? {required: true} : {}), match: csvList(r.match)}))};
    const r = await api(`/api/templates/${encodeURIComponent(f.template_id)}`, "PUT", doc);
    if (!r.ok) { st.terror = msg(r) + (r.data?.error?.details?.length > 1 ? ` (${r.data.error.details.length} problems)` : ""); render(); return; }
    toast(`${r.data.name} was saved (version ${r.data.version}).`);
    st.tplCache.set(r.data.template_id, r.data); st.tpl = r.data; st.tform = null; await loadTemplates(); render();
  }

  // create many assets from a template, each auto-bound
  async function startInst() {
    const t = st.tpl;
    if (!st.assets.length) await load();
    await ensureSources();
    const KIND_PARENTS = {site: ["enterprise"], area: ["site"], unit: ["area"], equipment: ["area", "unit", "equipment"]};
    const ok = KIND_PARENTS[t.kind] || [];
    const parents = st.assets.filter((a) => ok.includes(a.kind)).map((a) => ({id: a.asset_id, label: [...pathOf(a.asset_id).map((p) => p.name), a.name].join(" › ")}))
      .sort((x, y) => x.label.localeCompare(y.label)).slice(0, 1000);
    st.tform = {mode: "inst", parents, parent: parents[0]?.id || "", rows: [{name: "", prefix: "", source: ""}], strict: false, result: null};
    st.terror = null; render(); $("inst-name-0")?.focus();
  }
  function instForm(f) {
    const t = st.tpl, sources = st.sources || [];
    const rows = f.rows.map((r, i) => h("tr", {},
      h("td", {}, h("input", {id: `inst-name-${i}`, value: r.name, placeholder: i === 0 ? "e.g. Pump P-101" : "", "aria-label": "Name", oninput: (e) => {
        r.name = e.target.value; if (i === f.rows.length - 1 && r.name) { f.rows.push({name: "", prefix: "", source: ""}); render(); focusLast(`inst-name-${i}`); } }})),
      h("td", {}, h("input", {id: `inst-prefix-${i}`, value: r.prefix, placeholder: i === 0 ? "e.g. ps-west.p101." : "", "aria-label": "Tag prefix", oninput: (e) => { r.prefix = e.target.value.trim(); }})),
      h("td", {}, h("select", {id: `inst-source-${i}`, "aria-label": "Source", onchange: (e) => { r.source = e.target.value; }}, h("option", {value: ""}, "—"),
        sources.map((x) => h("option", {value: x.id, selected: x.id === r.source ? true : undefined}, x.name || x.id))))));
    return h("form", {class: "asset-form", id: "inst-form", onsubmit: instantiate},
      h("h2", {}, `Create ${t.name} assets`),
      h("p", {class: "muted small"}, "One row per asset. Give each its tag prefix or its source: its tags are found and bound as it is created. All rows are created together, or none."),
      f.parents.length ? h("label", {class: "field"}, h("span", {}, "Under"), h("select", {id: "inst-parent", onchange: (e) => { f.parent = e.target.value; }},
        f.parents.map((x) => h("option", {value: x.id, selected: x.id === f.parent ? true : undefined}, x.label))))
        : h("p", {class: "error"}, `There is nowhere to put a ${KIND_TEXT[t.kind].toLowerCase()} yet: add the area or unit first.`),
      h("table", {class: "grid compact", id: "inst-rows"}, h("thead", {}, h("tr", {}, ["Name", "Tag prefix", "or source"].map((x) => h("th", {scope: "col"}, x)))), h("tbody", {}, rows)),
      h("label", {class: "check"}, h("input", {type: "checkbox", id: "inst-strict", checked: f.strict ? true : undefined, onchange: (e) => { f.strict = e.target.checked; }}),
        " Create only if every required role finds its tag"),
      f.result ? h("div", {class: "ok-box", id: "inst-result"}, h("p", {}, `${f.result.length} asset(s) created:`), h("ul", {}, f.result.map((c) => h("li", {},
        h("a", {href: `#asset-${encodeURIComponent(c.asset_id)}`}, c.name), ` — ${c.bound} of ${t.roles.length} roles bound`,
        c.missing_required.length ? h("span", {class: "q q-bad"}, ` missing ${c.missing_required.join(", ")}`) : null,
        c.ambiguous.length ? h("span", {class: "q q-unc"}, ` check ${c.ambiguous.join(", ")}`) : null)))) : null,
      st.terror ? h("div", {class: "error", role: "alert", id: "tpl-error"}, st.terror) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.tform = null; render(); }}, f.result ? "Close" : "Cancel"),
        f.parents.length ? h("button", {type: "submit", class: "btn primary", id: "tpl-instantiate"}, "Create") : null));
  }
  async function instantiate(ev) {
    ev.preventDefault();
    const f = st.tform, t = st.tpl;
    const items = f.rows.filter((r) => r.name.trim()).map((r) => ({name: r.name.trim(), ...(r.prefix ? {prefix: r.prefix} : {}), ...(r.source ? {source_id: r.source} : {})}));
    if (!items.length) { st.terror = "Give at least one name."; render(); return; }
    const r = await api(`/api/templates/${encodeURIComponent(t.template_id)}/instantiate`, "POST", {parent_id: f.parent, items, require_complete: f.strict});
    if (!r.ok) { st.terror = msg(r) + (r.data?.error?.details?.length > 1 ? ` (${r.data.error.details.length} problems)` : ""); render(); return; }
    st.terror = null; f.result = r.data.created; f.rows = [{name: "", prefix: "", source: ""}];
    toast(`${r.data.created.length} ${t.name} asset(s) created.`);
    await Promise.all([load(), loadTemplates()]); st.open.add(f.parent); render();
  }


  // ------------------------------------------------------------------ calculations (roadmap step 1.3)
  async function loadCalcs() { const r = await api("/api/calcs"); st.calcs = r.ok ? r.data.calcs : []; }
  async function openCalcs(tag) {
    clearInterval(st.timer);
    const seq = ++st.seq;
    st.view = "calcs"; st.cform = null; st.cerror = null; st.calcDeleting = false;
    await loadCalcs();
    if (seq !== st.seq) return;
    st.calc = tag && st.calcs.some((c) => c.tag_id === tag) ? tag : null;
    render();
    st.timer = setInterval(async () => {
      if ($("view-assets").hidden || st.view !== "calcs") { clearInterval(st.timer); return; }
      if (st.cform) return;
      await loadCalcs(); const l = $("calc-list"); if (l) { l.replaceWith(calcListPanel().querySelector("#calc-list")); const d = $("calc-detail"); if (d) d.replaceWith(calcDetailPanel()); }
    }, 5000);
  }
  const calcValue = (c) => c.v === null || c.v === undefined ? "—" : fmtV({v: c.v, unit: c.unit});
  function calcListPanel() {
    return h("section", {class: "panel tree-panel", "aria-labelledby": "h-calcs"},
      h("div", {class: "panel-head"}, h("h2", {id: "h-calcs"}, "Calculations")),
      h("ul", {class: "tree", id: "calc-list"}, (st.calcs || []).length ? st.calcs.map((c) => { const [qc, qt] = c.error ? ["q-bad", "Error"] : qText(c.q);
        return h("li", {class: `node${st.calc === c.tag_id ? " sel" : ""}`, "data-calc": c.tag_id},
          h("a", {class: "node-btn", href: `#calc-${encodeURIComponent(c.tag_id)}`}, h("span", {class: "node-name"}, c.name || c.tag_id),
            h("div", {class: "muted small mono"}, c.tag_id), h("div", {class: "small"}, h("span", {class: "num"}, calcValue(c)), " ", h("span", {class: `q ${qc}`}, qt)))); })
        : h("li", {class: "muted small empty-tree"}, can("engineer") ? "No calculations yet. Add one: hydraulic power, efficiency, a daily total …" : "No calculations yet.")));
  }
  function calcDetailPanel() {
    if (st.cform) return h("section", {class: "panel detail-panel"}, calcForm(st.cform));
    const c = (st.calcs || []).find((x) => x.tag_id === st.calc);
    if (!c) return h("section", {class: "panel detail-panel"}, h("p", {class: "muted"}, "Choose a calculation, or add one."));
    const [qc, qt] = qText(c.q);
    return h("section", {class: "panel detail-panel", id: "calc-detail", "aria-labelledby": "calc-name"},
      h("div", {class: "detail-top"},
        h("div", {}, h("h2", {id: "calc-name"}, c.name || c.tag_id), h("div", {class: "muted small"}, `${c.tag_id} · ${c.data_type}${c.unit ? ` · ${c.unit}` : ""} · site ${c.site}${c.updated ? ` · changed ${new Date(c.updated).toLocaleString(window.OpcareI18n?.locale, {dateStyle: "medium", timeStyle: "short"})} by ${c.updated_by}` : ""}`)),
        h("div", {class: "actions"},
          can("engineer") ? h("button", {type: "button", class: "btn", id: "calc-edit", onclick: () => startCalc(c)}, "Edit") : null,
          can("engineer") ? h("button", {type: "button", class: "btn", id: "calc-backfill-btn", onclick: () => { st.cform = {mode: "backfill", tag_id: c.tag_id, days: 30}; render(); }}, "Work out history…") : null,
          can("admin") ? h("button", {type: "button", class: "btn danger-ghost", id: "calc-delete", onclick: () => { st.calcDeleting = true; render(); }}, "Delete") : null)),
      st.calcDeleting ? h("div", {class: "confirm", role: "alertdialog"}, h("p", {}, `Delete the calculation ${c.tag_id}? Its history stays.`),
        h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.calcDeleting = false; render(); }}, "Cancel"),
          h("button", {type: "button", class: "btn danger", id: "calc-confirm-delete", onclick: () => deleteCalc(c)}, "Delete"))) : null,
      h("div", {class: "calc-value"}, h("span", {class: "big num", id: "calc-value"}, calcValue(c)), " ", h("span", {class: `q ${qc}`}, qt),
        c.ts ? h("span", {class: "muted small"}, ` · ${new Date(c.ts).toLocaleString(window.OpcareI18n?.locale)}`) : null),
      c.error ? h("div", {class: "error", role: "status", id: "calc-error"}, c.error.charAt(0).toUpperCase() + c.error.slice(1) + ".") : null,
      c.description ? h("p", {}, c.description) : null,
      h("h3", {}, "Expression"), h("pre", {class: "expr", id: "calc-expr-view"}, c.expression),
      h("h3", {}, `Inputs · ${c.inputs.length}`),
      h("ul", {class: "children small mono"}, c.inputs.map((t) => h("li", {}, (st.calcs || []).some((x) => x.tag_id === t) ? h("a", {href: `#calc-${encodeURIComponent(t)}`}, t) : t))));
  }

  function startCalc(c) {
    st.cform = c ? {mode: "edit", tag_id: c.tag_id, name: c.name || "", unit: c.unit || "", data_type: c.data_type, expression: c.expression, description: c.description || "", q: "", preview: null}
      : {mode: "add", tag_id: "", name: "", unit: "", data_type: "float", expression: "", description: "", q: "", preview: null, backfill: 0};
    st.cerror = null; render(); $(c ? "calc-expr" : "calc-tag")?.focus();
    if (!st.tags) api("/api/tags?limit=20000").then((r) => {
      st.tags = r.ok ? r.data : [];
      const f = st.cform, old = $("calc-form");                 // a search typed before the tags arrived: show its results now
      if (f && f.q && old) { old.replaceWith(calcForm(f)); const sEl = $("calc-tag-search"); sEl?.focus(); }
    });
  }
  function calcForm(f) {
    const field = (label, input, help) => h("label", {class: "field"}, h("span", {}, label), input, help ? h("span", {class: "muted small"}, help) : null);
    if (f.mode === "backfill") return h("form", {class: "asset-form", id: "calc-backfill-form", onsubmit: backfill},
      h("h2", {}, `Work out the history of ${f.tag_id}`),
      h("p", {class: "muted small"}, "The calculation is worked out over the stored values of its inputs (each holds its value until it changes). Values it already has are kept."),
      field("Days back", h("input", {type: "number", id: "calc-backfill-days", min: 1, max: 3650, value: f.days, oninput: (e) => { f.days = Number(e.target.value); }})),
      st.cerror ? h("div", {class: "error", role: "alert"}, st.cerror) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.cform = null; render(); }}, "Cancel"),
        h("button", {type: "submit", class: "btn primary", id: "calc-backfill-go"}, "Work out")));
    const q = f.q.toLowerCase();
    const pick = q ? (st.tags || []).filter((t) => t.tag_id.includes(q) && t.tag_id !== f.tag_id).slice(0, 30) : [];
    const insert = (tag) => {
      const ta = $("calc-expr"), at = ta ? ta.selectionStart : f.expression.length, ref = `{${tag}}`;
      f.expression = f.expression.slice(0, at) + ref + f.expression.slice(ta ? ta.selectionEnd : at); f.q = ""; render();
      const t2 = $("calc-expr"); if (t2) { t2.focus(); t2.setSelectionRange(at + ref.length, at + ref.length); }
    };
    const pv = f.preview;
    return h("form", {class: "asset-form", id: "calc-form", onsubmit: saveCalc},
      h("h2", {}, f.mode === "add" ? "New calculation" : `Edit ${f.tag_id}`),
      h("div", {class: "form-grid"},
        f.mode === "add" ? field("Tag id", h("input", {id: "calc-tag", required: true, value: f.tag_id, placeholder: "ps-west.p101.efficiency", oninput: (e) => { f.tag_id = e.target.value.trim().toLowerCase(); }}),
          "Like any tag: site.device.name") : null,
        field("Name", h("input", {id: "calc-name-in", value: f.name, maxlength: 100, placeholder: "Pump efficiency", oninput: (e) => { f.name = e.target.value; }})),
        field("Unit", h("input", {id: "calc-unit", value: f.unit, maxlength: 32, placeholder: "%", oninput: (e) => { f.unit = e.target.value; }})),
        field("Type", h("select", {id: "calc-type", onchange: (e) => { f.data_type = e.target.value; }}, [["float", "Number"], ["int", "Whole number"], ["bool", "On / off"]].map(([v, t]) => h("option", {value: v, selected: v === f.data_type ? true : undefined}, t))))),
      field("Expression", h("textarea", {id: "calc-expr", rows: 3, class: "mono", required: true, oninput: (e) => { f.expression = e.target.value; }}, f.expression),
        "Tags in braces, e.g. {ps-west.p101.flow} * {ps-west.p101.head} * 9.81 / 3600. Operators + - * / ** %, comparisons, and / or / not, a if c else b; functions abs min max round sqrt log exp clamp avg sum."),
      h("div", {class: "calc-insert"}, h("input", {type: "search", id: "calc-tag-search", placeholder: "Insert a tag: type part of its id…", value: f.q,
        oninput: (e) => { f.q = e.target.value; const n = calcForm(f); $("calc-form").replaceWith(n); const sEl = $("calc-tag-search"); sEl.focus(); sEl.setSelectionRange(sEl.value.length, sEl.value.length); }}),
        pick.length ? h("ul", {class: "children tag-pick"}, pick.map((t) => h("li", {}, h("button", {type: "button", class: "linkish", "data-tag": t.tag_id, onclick: () => insert(t.tag_id)}, t.tag_id),
          h("span", {class: "muted small"}, ` ${t.unit || ""} · ${t.source_id}`)))) : null),
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn", id: "calc-preview", onclick: () => previewCalc(f)}, "Try it")),
      pv ? h("div", {class: pv.ok ? "ok-box" : "error", id: "calc-preview-out", role: "status"},
        pv.ok ? [h("b", {}, `= ${fmtV({v: pv.v, unit: f.unit})}`), h("span", {class: "muted small"}, ` with the current values: ${pv.inputs.map((i) => `${i.tag_id} = ${fmtV({v: i.v})}`).join(", ")}`)]
          : (pv.error || "").charAt(0).toUpperCase() + (pv.error || "").slice(1) + ".") : null,
      field("Description", h("textarea", {id: "calc-desc", rows: 2, oninput: (e) => { f.description = e.target.value; }}, f.description)),
      f.mode === "add" ? field("Work out the past", h("select", {id: "calc-backfill", onchange: (e) => { f.backfill = Number(e.target.value); }},
        [[0, "No: start now"], [1, "Last day"], [7, "Last 7 days"], [30, "Last 30 days"], [365, "Last year"]].map(([v, t]) => h("option", {value: v, selected: v === f.backfill ? true : undefined}, t))),
        "From the stored history of its inputs.") : null,
      st.cerror ? h("div", {class: "error", role: "alert", id: "calc-form-error"}, st.cerror) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.cform = null; render(); }}, "Cancel"),
        h("button", {type: "submit", class: "btn primary", id: "calc-save"}, f.mode === "add" ? "Add calculation" : "Save")));
  }
  async function previewCalc(f) {
    const r = await api("/api/calcs-check", "POST", {expression: f.expression, data_type: f.data_type});
    f.preview = r.ok ? r.data : {ok: false, error: msg(r)}; render();
  }
  async function saveCalc(ev) {
    ev.preventDefault();
    const f = st.cform;
    const doc = {name: f.name.trim(), unit: f.unit.trim(), data_type: f.data_type, expression: f.expression.trim(), description: f.description.trim()};
    const r = f.mode === "add" ? await api("/api/calcs", "POST", {...doc, tag_id: f.tag_id, ...(f.backfill ? {backfill_days: f.backfill} : {})})
      : await api(`/api/calcs/${encodeURIComponent(f.tag_id)}`, "PUT", doc);
    if (!r.ok) { st.cerror = msg(r); render(); return; }
    toast(`${r.data.tag_id} was ${f.mode === "add" ? "added" : "saved"}${r.data.backfilled ? `; ${r.data.backfilled.toLocaleString(window.OpcareI18n?.locale)} past value(s) worked out` : ""}.`);
    st.cform = null; st.tags = null; await loadCalcs(); st.calc = r.data.tag_id; history.replaceState(null, "", `#calc-${encodeURIComponent(st.calc)}`); render();
  }
  async function backfill(ev) {
    ev.preventDefault();
    const f = st.cform;
    const r = await api(`/api/calcs/${encodeURIComponent(f.tag_id)}/backfill`, "POST", {days: f.days});
    if (!r.ok) { st.cerror = msg(r); render(); return; }
    toast(`${r.data.written.toLocaleString(window.OpcareI18n?.locale)} value(s) of ${f.tag_id} worked out.`);
    st.cform = null; render();
  }
  async function deleteCalc(c) {
    st.calcDeleting = false;
    const r = await api(`/api/calcs/${encodeURIComponent(c.tag_id)}`, "DELETE");
    if (!r.ok) { toast(msg(r), "error"); render(); return; }
    toast(`${c.tag_id} was deleted; its history stays.`);
    st.calc = null; history.replaceState(null, "", "#calcs"); await loadCalcs(); render();
  }

  window.OpcareAssets = {open, openTemplates, openCalcs};
})();
