/* Opcare DAQ – industry packs (roadmap step 8.1): Assets → Industry packs. Choose a building type, answer a few questions
   (villas, towers, floors, chillers, lifts …), preview what the pack makes, then apply it: the asset tree from built-in
   templates (bound to tags named <site>.<area>.<equipment>.<value>), alarm rules, maintenance plans, screens, reports
   and energy indicators. Applying again makes only what is missing. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === "class") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    });
    kids.flat().forEach((c) => { if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const L = () => window.OpcareI18n || {t: (s) => s, lang: "en"};
  const ar = () => L().lang === "ar";
  const pick = (o, k) => (ar() && o[`${k}_ar`]) || o[k];
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") {
    const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000);
  }
  const field = (label, input, hint) => h("label", {class: "field"}, h("span", {}, label), input, hint ? h("small", {class: "muted"}, hint) : null);
  const n = (x) => Number(x).toLocaleString(L().locale);

  const st = {pack: null, type: "compound", form: {}, preview: null, result: null, error: null, busy: false};

  function seg() {
    return h("div", {class: "seg", role: "tablist", "aria-label": "Assets view"},
      h("a", {href: "#assets", role: "tab"}, "Hierarchy"), h("a", {href: "#templates", role: "tab"}, "Templates"),
      h("a", {href: "#calcs", role: "tab"}, "Calculations"), h("a", {href: "#packs", id: "view-packs", role: "tab", class: "on", "aria-selected": "true"}, "Industry packs"),
      h("a", {href: "#tagmap", role: "tab"}, "Tag mapping"));
  }

  function defaults(type) {
    const t = st.pack.types.find((x) => x.type === type);
    const f = {site_id: "", name: "", name_ar: "", main_meter_tag: "", answers: {}};
    t.questions.forEach((q) => { f.answers[q.key] = q.default; });
    return f;
  }

  async function open() {
    if (!st.pack) {
      const r = await api("/api/industry-packs");
      if (!r.ok) { $("view-assets").replaceChildren(h("p", {class: "muted"}, msg(r))); return; }
      st.pack = r.data.packs[0];
      st.form = defaults(st.type);
    }
    render();
  }

  function body() {
    const f = st.form;
    return {site_id: f.site_id.trim().toLowerCase(), name: f.name.trim(), name_ar: f.name_ar.trim(), main_meter_tag: f.main_meter_tag.trim(), answers: f.answers};
  }

  async function run(apply) {
    st.busy = true; st.error = null; render();
    const r = await api(`/api/industry-packs/${st.pack.pack_id}/${st.type}/${apply ? "apply" : "preview"}`, "POST", body());
    st.busy = false;
    if (!r.ok) { st.error = msg(r); render(); return; }
    if (apply) { st.result = r.data; st.preview = null; toast(L().t("The pack was applied.")); } else { st.preview = r.data; st.result = null; }
    render();
  }

  function typeCards() {
    return h("div", {class: "pack-types", role: "radiogroup", "aria-label": "Building type"}, st.pack.types.map((t) =>
      h("button", {type: "button", role: "radio", class: `pack-type${t.type === st.type ? " on" : ""}`, "aria-checked": String(t.type === st.type), "data-type": t.type,
        onclick: () => { st.type = t.type; const keep = {site_id: st.form.site_id, name: st.form.name, name_ar: st.form.name_ar, main_meter_tag: st.form.main_meter_tag};
          st.form = {...defaults(t.type), ...keep}; st.preview = null; st.result = null; st.error = null; render(); }},
        h("b", {}, pick(t, "name")))));
  }

  function formPanel() {
    const t = st.pack.types.find((x) => x.type === st.type);
    const f = st.form;
    const txt = (key, attrs = {}) => h("input", {type: "text", value: f[key], oninput: (e) => { f[key] = e.target.value; st.preview = null; }, ...attrs});
    return h("form", {class: "panel", id: "pack-form", onsubmit: (e) => { e.preventDefault(); run(false); }},
      h("h2", {}, pick(st.pack, "name")), h("p", {class: "muted"}, st.pack.description),
      typeCards(),
      h("div", {class: "form-grid"},
        field("Site id", txt("site_id", {id: "pack-site", required: true, pattern: "[a-z][a-z0-9-]{0,23}", placeholder: "e.g. palm-hills"}),
              "Starts every tag name of the site: <site>.<area>.<equipment>.<value>"),
        field("Site name", txt("name", {id: "pack-name", required: true})),
        field("Name in Arabic", txt("name_ar", {id: "pack-name-ar", dir: "rtl"})),
        field("Main electricity meter tag (optional)", txt("main_meter_tag", {id: "pack-meter", placeholder: "e.g. palm-hills.power.main-meter.energy"}),
              "A kWh register; gives the monthly energy indicators")),
      h("h3", {}, "How big is it?"),
      h("div", {class: "form-grid pack-questions"}, t.questions.map((q) => field(pick(q, "label"),
        h("input", {type: "number", min: q.min, max: q.max, step: 1, value: f.answers[q.key], "data-q": q.key,
          oninput: (e) => { f.answers[q.key] = Number(e.target.value); st.preview = null; }})))),
      st.error ? h("p", {class: "error", id: "pack-error", role: "alert"}, st.error) : null,
      h("div", {class: "row-end"},
        h("button", {type: "submit", class: "btn", id: "pack-preview", disabled: st.busy}, "Preview"),
        h("button", {type: "button", class: "btn primary", id: "pack-apply", disabled: st.busy || !st.preview, onclick: () => run(true)}, "Apply the pack")));
  }

  function list(title, ids) {
    return h("div", {class: "pack-list"}, h("b", {}, `${L().t(title)} · ${n(ids.length)}`), ids.length ? h("p", {class: "muted small"}, ids.join(", ")) : null);
  }

  function previewPanel() {
    const p = st.preview, r = st.result;
    if (!p && !r) {
      return h("section", {class: "panel", id: "pack-result"}, h("h2", {}, "What the pack makes"),
        h("p", {class: "muted"}, "The asset tree from built-in templates, alarm rules, maintenance plans, screens, reports and energy indicators. Preview first; nothing is written until you apply. Applying again makes only what is missing."));
    }
    if (p) {
      return h("section", {class: "panel", id: "pack-result"}, h("h2", {}, "Preview"),
        p.exists ? h("p", {class: "muted"}, L().t("This site exists: only what is missing will be made.")) : null,
        h("p", {}, h("b", {id: "pack-count"}, `${n(p.areas)} ${L().t("areas")} · ${n(p.equipment)} ${L().t("pieces of equipment")}`)),
        h("table", {class: "grid"}, h("thead", {}, h("tr", {}, h("th", {}, "Template"), h("th", {}, "Count"))),
          h("tbody", {}, Object.entries(p.by_template).map(([k, v]) => h("tr", {}, h("td", {}, h("code", {}, k)), h("td", {}, n(v)))))),
        h("p", {class: "muted small"}, L().t("Tags named like this bind by themselves:"), " ", h("code", {}, p.example_tag || "")),
        list("Alarm rules", p.rules), list("Maintenance plans", p.plans), list("Screens", p.screens), list("Reports", p.reports), list("Energy indicators", p.enpis));
    }
    const m = r.made, k = r.kept;
    const row = (label, made, kept) => h("tr", {}, h("td", {}, label), h("td", {}, n(made)), h("td", {}, n(kept)));
    const len = (x) => (Array.isArray(x) ? x.length : x || 0);
    return h("section", {class: "panel", id: "pack-result"}, h("h2", {}, "Applied"),
      h("table", {class: "grid", id: "pack-made"}, h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", {}, "Made now"), h("th", {}, "Already there"))),
        h("tbody", {}, row(L().t("Areas"), m.areas, k.areas), row(L().t("Equipment"), m.equipment, k.equipment), row(L().t("Alarm rules"), len(m.rules), len(k.rules)),
          row(L().t("Maintenance plans"), len(m.plans), len(k.plans)), row(L().t("Screens"), len(m.screens), len(k.screens)),
          row(L().t("Reports"), len(m.reports), len(k.reports)), row(L().t("Energy indicators"), len(m.enpis), len(k.enpis)))),
      h("p", {}, `${n(m.tags_bound)} ${L().t("tags bound by their names.")}`),
      h("div", {class: "row-end"},
        h("a", {class: "btn", href: `#asset-${encodeURIComponent(r.site)}`}, "Open the site"),
        h("a", {class: "btn", href: `#screen-${encodeURIComponent(r.site)}-overview`}, "Its overview screen"),
        h("a", {class: "btn", href: `#report-${encodeURIComponent(r.site)}-daily`}, "Its daily report")));
  }

  function render() {
    const root = $("view-assets");
    root.replaceChildren(h("div", {class: "page-head"},
      h("div", {}, h("h1", {}, "Assets"), h("p", {class: "muted"}, "Industry packs: a whole kind of site set up in one step from a few answers.")),
      h("div", {class: "actions"}, seg())),
      h("div", {class: "assets-grid pack-grid"}, formPanel(), previewPanel()));
  }

  window.OpcarePacks = {open};
})();
