/* Opcare DAQ – Assets tab (roadmap step 1.1): the ISA-95 hierarchy (enterprise > site > area > unit > equipment), each
   asset's attributes, and the tags bound to it with their live values. Engineers add, edit, move and bind; admins
   delete. Import / export as JSON or CSV for large models. The tree draws only what is expanded, so thousands of
   assets open quickly. Plain JavaScript, no build step. */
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
  const KIND_TEXT = {enterprise: "Enterprise", site: "Site", area: "Area", unit: "Unit / line", equipment: "Equipment"};
  const KIND_ICON = {enterprise: "◆", site: "▣", area: "▤", unit: "▥", equipment: "●"};
  const MAX_SEARCH = 300;

  const st = {assets: [], byId: new Map(), kids: new Map(), open: new Set(), seen: new Set(), sel: null, detail: null, q: "", form: null, error: null, deleting: null,
    loadedMs: 0, timer: null, tags: null};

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
    await load();
    st.sel = assetId && st.byId.has(assetId) ? assetId : (st.sel && st.byId.has(st.sel) ? st.sel : null);
    if (st.sel) { revealPath(st.sel); await loadDetail(); } else st.detail = null;
    render();
    st.timer = setInterval(refreshValues, 5000);
  }

  function revealPath(id) {
    let p = st.byId.get(id)?.parent_id;
    while (p && st.byId.has(p)) { st.open.add(p); p = st.byId.get(p).parent_id; }
  }

  async function loadDetail() {
    if (!st.sel) { st.detail = null; return; }
    const r = await api(`/api/assets/${encodeURIComponent(st.sel)}`);
    st.detail = r.ok ? r.data : null;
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
  function render() {
    const root = $("view-assets");
    const head = h("div", {class: "page-head"},
      h("div", {}, h("h1", {}, "Assets"),
        h("p", {class: "muted"}, `The plant as people know it: sites, areas, units and equipment, with the tags of each. ${st.assets.length.toLocaleString()} asset(s).`)),
      h("div", {class: "actions"},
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
        h("span", {class: "node-name"}, a.name),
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
    const crumbs = h("nav", {class: "crumbs", "aria-label": "Path"}, d.path.map((p) => [h("a", {href: `#asset-${encodeURIComponent(p.asset_id)}`, onclick: (e) => { e.preventDefault(); select(p.asset_id); }}, p.name), " › "]), h("b", {}, d.name));
    const attrs = Object.entries(d.attrs || {});
    return h("section", {class: "panel detail-panel", id: "asset-detail", "aria-labelledby": "a-name"},
      crumbs,
      h("div", {class: "detail-top"},
        h("div", {}, h("h2", {id: "a-name"}, d.name), h("div", {class: "muted small"}, `${KIND_TEXT[d.kind]} · ${d.asset_id}${d.updated ? ` · changed ${new Date(d.updated).toLocaleString([], {dateStyle: "medium", timeStyle: "short"})} by ${d.updated_by}` : ""}`)),
        h("div", {class: "actions"},
          can("engineer") && d.allowed_children.length ? h("button", {type: "button", class: "btn primary", id: "add-child", onclick: () => startAdd(d)}, "Add child") : null,
          can("engineer") ? h("button", {type: "button", class: "btn", id: "edit-asset", onclick: () => startEdit(d)}, "Edit") : null,
          can("engineer") ? h("button", {type: "button", class: "btn", id: "bind-tags", onclick: () => startBind(d)}, "Tags…") : null,
          can("admin") ? h("button", {type: "button", class: "btn danger-ghost", id: "delete-asset", onclick: () => { st.deleting = d.asset_id; render(); }}, "Delete") : null)),
      st.deleting === d.asset_id ? deleteBox(d) : null,
      d.description ? h("p", {}, d.description) : null,
      attrs.length ? h("table", {class: "grid attrs"}, h("tbody", {}, attrs.map(([k, v]) => h("tr", {}, h("th", {scope: "row"}, k), h("td", {}, String(v)))))) : null,
      tagsPanel(d),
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
      name: "", asset_id: "", description: "", attrs: [["", ""]]};
    st.error = null; render(); $("f-name")?.focus();
  }
  function startEdit(d) {
    st.form = {mode: "edit", asset_id: d.asset_id, kind: d.kind, kinds: [d.kind], name: d.name, description: d.description || "", parent: d.parent_id,
      attrs: [...Object.entries(d.attrs || {}).map(([k, v]) => [k, String(v)]), ["", ""]]};
    st.error = null; render(); $("f-name")?.focus();
  }
  function startBind(d) {
    st.form = {mode: "tags", asset_id: d.asset_id, name: d.name, rows: [...d.tag_bindings.map((b) => ({role: b.role, tag_id: b.tag_id})), {role: "", tag_id: ""}], q: ""};
    st.error = null; render();
    if (!st.tags) api("/api/tags?limit=20000").then((r) => { st.tags = r.ok ? r.data : []; if (st.form?.mode === "tags") render(); });
  }

  function form() {
    const f = st.form;
    if (f.mode === "tags") return bindForm(f);
    if (f.mode === "move") return moveForm(f);
    const field = (label, input, help) => h("label", {class: "field"}, h("span", {}, label), input, help ? h("span", {class: "muted small"}, help) : null);
    const kindSel = h("select", {id: "f-kind", disabled: f.mode === "edit" ? true : undefined, onchange: (e) => { f.kind = e.target.value; }},
      f.kinds.map((k) => h("option", {value: k, selected: k === f.kind ? true : undefined}, KIND_TEXT[k])));
    const attrRows = f.attrs.map((pair, i) => h("tr", {},
      h("td", {}, h("input", {value: pair[0], placeholder: i === 0 ? "e.g. Manufacturer" : "", "aria-label": `Attribute ${i + 1} name`, oninput: (e) => { pair[0] = e.target.value; if (i === f.attrs.length - 1 && e.target.value) { f.attrs.push(["", ""]); render(); focusLast(`a-name-${i}`); } }, id: `a-name-${i}`})),
      h("td", {}, h("input", {value: pair[1], placeholder: i === 0 ? "e.g. Grundfos" : "", "aria-label": `Attribute ${i + 1} value`, oninput: (e) => { pair[1] = e.target.value; }}))));
    return h("form", {class: "asset-form", id: "asset-form", onsubmit: save},
      h("h2", {}, f.mode === "add" ? (f.parent ? `Add to ${f.parentName}` : "Add a top-level asset") : `Edit ${f.name}`),
      h("div", {class: "form-grid"},
        field("Kind", kindSel, f.mode === "add" ? "Where it sits in the ISA-95 hierarchy." : null),
        field("Name", h("input", {id: "f-name", required: true, maxlength: 200, value: f.name, oninput: (e) => { f.name = e.target.value; }})),
        f.mode === "add" ? field("Id (optional)", h("input", {id: "f-id", maxlength: 100, value: f.asset_id, placeholder: "made from the name", oninput: (e) => { f.asset_id = e.target.value.trim().toLowerCase(); }}),
          "Lower-case letters, digits, dot, dash; it cannot change later.") : null),
      field("Description", h("textarea", {id: "f-desc", rows: 2, maxlength: 2000, oninput: (e) => { f.description = e.target.value; }}, f.description)),
      h("h3", {}, "Attributes"), h("p", {class: "muted small"}, "Nameplate and location data: manufacturer, model, serial number, rated power, commissioning date …"),
      h("table", {class: "grid compact"}, h("tbody", {}, attrRows)),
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
    const doc = {name: f.name.trim(), description: f.description.trim(), attrs};
    const r = f.mode === "add" ? await api("/api/assets", "POST", {...doc, kind: f.kind, parent_id: f.parent, ...(f.asset_id ? {asset_id: f.asset_id} : {})})
      : await api(`/api/assets/${encodeURIComponent(f.asset_id)}`, "PUT", doc);
    if (!r.ok) { st.error = msg(r) + (r.data?.error?.details?.length > 1 ? ` (${r.data.error.details.length} problems)` : ""); render(); return; }
    toast(f.mode === "add" ? `${r.data.name} was added.` : `${r.data.name} was saved.`);
    if (f.parent) st.open.add(f.parent);
    st.form = null; await load(); st.sel = r.data.asset_id; history.replaceState(null, "", `#asset-${encodeURIComponent(st.sel)}`); revealPath(st.sel); await loadDetail(); render();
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
      h("input", {type: "search", id: "tag-search", placeholder: st.tags ? `Find a tag among ${st.tags.length.toLocaleString()}…` : "Loading tags…", value: f.q,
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

  window.OpcareAssets = {open};
})();
