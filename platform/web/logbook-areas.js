/* Opcare DAQ – Admin → Logbook areas: the areas of the shift logbook (control room, gates and security, workshop …)
   and their shifts, set by an engineer. The handover drafts, the logbook and Gate 9 follow these shifts. */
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
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const L = () => window.OpcareI18n || {t: (s) => s, lang: "en"};
  const T = (s) => L().t(s);
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  // days of the week as the platform counts them (0 = Monday), shown Saturday first as a compound's week runs
  const DAYS = [[5, "Sat"], [6, "Sun"], [0, "Mon"], [1, "Tue"], [2, "Wed"], [3, "Thu"], [4, "Fri"]];
  const ALL = [0, 1, 2, 3, 4, 5, 6];
  const PRESETS = {
    "3x8": [{name: "Morning", name_ar: "الصباحية", from: "08:00", to: "16:00", days: ALL}, {name: "Evening", name_ar: "المسائية", from: "16:00", to: "00:00", days: ALL},
      {name: "Night", name_ar: "الليلية", from: "00:00", to: "08:00", days: ALL}],
    "2x12": [{name: "Day", name_ar: "النهارية", from: "07:00", to: "19:00", days: ALL}, {name: "Night", name_ar: "الليلية", from: "19:00", to: "07:00", days: ALL}],
    "office": [{name: "Day", name_ar: "النهارية", from: "08:00", to: "17:00", days: [5, 6, 0, 1, 2]}],
  };
  let areas = [];
  let assets = [];
  const slug = (s) => (s || "").toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);

  async function open() {
    const root = $("view-admin");
    const [r, a] = await Promise.all([api("/api/production/settings"), api("/api/assets")]);
    if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, msg(r))); return; }
    areas = JSON.parse(JSON.stringify(r.data.areas || []));
    const list = a.ok ? (Array.isArray(a.data) ? a.data : a.data.assets || []) : [];
    const roots = new Set(list.filter((x) => !x.parent_id).map((x) => x.asset_id));
    assets = list.filter((x) => !x.parent_id || roots.has(x.parent_id)).slice(0, 300);      // the sites and their areas
    render();
  }

  function shiftRow(area, s, i) {
    const days = h("div", {class: "days"}, DAYS.map(([d, label]) => h("label", {class: "check small"},
      h("input", {type: "checkbox", checked: s.days.includes(d) ? true : undefined, onchange: (e) => {
        s.days = e.target.checked ? [...new Set([...s.days, d])].sort() : s.days.filter((x) => x !== d);
      }}), h("span", {}, T(label)))));
    return h("tr", {"data-shift": i},
      h("td", {}, h("input", {value: s.name, "aria-label": T("Shift name"), oninput: (e) => { s.name = e.target.value; }})),
      h("td", {}, h("input", {value: s.name_ar || "", dir: "rtl", "aria-label": T("Name in Arabic"), oninput: (e) => { s.name_ar = e.target.value; }})),
      h("td", {}, h("input", {type: "time", value: s.from, "aria-label": T("From"), oninput: (e) => { s.from = e.target.value; }})),
      h("td", {}, h("input", {type: "time", value: s.to, "aria-label": T("To"), oninput: (e) => { s.to = e.target.value; }})),
      h("td", {}, days),
      h("td", {}, h("button", {type: "button", class: "btn small", title: T("Remove the shift"), onclick: () => { area.shifts.splice(i, 1); render(); }}, "✕")));
  }

  function areaPanel(a, idx) {
    const preset = h("select", {"aria-label": T("Shift pattern"), onchange: (e) => { if (PRESETS[e.target.value]) { a.shifts = JSON.parse(JSON.stringify(PRESETS[e.target.value])); render(); } }},
      h("option", {value: ""}, T("Fill from a pattern…")), h("option", {value: "3x8"}, T("Three 8-hour shifts")), h("option", {value: "2x12"}, T("Two 12-hour shifts")),
      h("option", {value: "office"}, T("Day shift, Saturday to Wednesday")));
    return h("section", {class: "panel", "data-area": a.area_id || `new-${idx}`},
      h("div", {class: "p-row"},
        h("label", {class: "field"}, h("span", {}, T("Name")), h("input", {value: a.name, required: true, class: "la-name", oninput: (e) => { a.name = e.target.value; if (a._new) a.area_id = slug(a.name); }})),
        h("label", {class: "field"}, h("span", {}, T("Name in Arabic")), h("input", {value: a.name_ar || "", dir: "rtl", class: "la-name-ar", oninput: (e) => { a.name_ar = e.target.value; }})),
        h("label", {class: "field"}, h("span", {}, T("Area id")), h("input", {value: a.area_id, dir: "ltr", class: "la-id", disabled: a._new ? undefined : true, oninput: (e) => { a.area_id = e.target.value; }})),
        h("label", {class: "field"}, h("span", {}, T("Equipment shown with it")), h("select", {class: "la-asset", onchange: (e) => { a.asset_id = e.target.value || null; }},
          h("option", {value: ""}, "—"), assets.map((x) => h("option", {value: x.asset_id, selected: x.asset_id === a.asset_id ? true : undefined}, x.name || x.asset_id))))),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Shift", "Name in Arabic", "From", "To", "Days", ""].map((x) => h("th", {scope: "col"}, T(x))))),
        h("tbody", {}, a.shifts.map((s, i) => shiftRow(a, s, i)))),
      h("div", {class: "actions"},
        h("button", {type: "button", class: "btn small", disabled: a.shifts.length >= 6 ? true : undefined, onclick: () => { a.shifts.push({name: "", name_ar: "", from: "08:00", to: "16:00", days: [...ALL]}); render(); }}, T("Add a shift")),
        preset,
        h("button", {type: "button", class: "btn small", onclick: () => { if (confirmRemove(a)) { areas.splice(idx, 1); render(); } }}, T("Remove the area"))));
  }

  function confirmRemove(a) {
    // no browser dialog: a second press within 5 s removes it
    if (a._arm && Date.now() - a._arm < 5000) return true;
    a._arm = Date.now();
    toast(T("Press Remove the area again to remove it. Its logbook entries stay."));
    return false;
  }

  function render() {
    const root = $("view-admin");
    root.replaceChildren(
      h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#admin", class: "small"}, T("Administration")), h("h1", {}, T("Logbook areas")),
        h("p", {class: "muted"}, T("Each area keeps its own shift logbook: the control room, the gates, the workshop. Its shifts set when a handover is due, which shift an entry belongs to, and the handover drafts."))),
        h("div", {class: "actions"},
          h("button", {type: "button", class: "btn", id: "la-add", disabled: areas.length >= 20 ? true : undefined, onclick: () => {
            areas.push({_new: true, area_id: "", name: "", name_ar: "", asset_id: null, shifts: JSON.parse(JSON.stringify(PRESETS["2x12"]))}); render();
          }}, T("Add an area")),
          h("button", {type: "button", class: "btn primary", id: "la-save", onclick: save}, T("Save")))),
      areas.length ? h("div", {id: "la-areas"}, areas.map(areaPanel)) : h("p", {class: "muted", id: "la-none"}, T("No logbook area yet. Add the control room first.")));
  }

  async function save() {
    for (const a of areas) {
      if (!a.name.trim()) { toast(T("Every area needs a name."), "error"); return; }
      if (!a.area_id) a.area_id = slug(a.name) || `area-${areas.indexOf(a) + 1}`;
      if (!a.shifts.length) { toast(`${a.name}: ${T("at least one shift.")}`, "error"); return; }
      if (a.shifts.some((s) => !s.days.length)) { toast(`${a.name}: ${T("each shift needs at least one day.")}`, "error"); return; }
    }
    const body = {areas: areas.map((a) => ({area_id: a.area_id, name: a.name.trim(), name_ar: (a.name_ar || "").trim() || null, asset_id: a.asset_id || null,
      shifts: a.shifts.map((s) => ({name: s.name.trim(), name_ar: (s.name_ar || "").trim() || null, from: s.from, to: s.to, days: s.days}))}))};
    const x = await api("/api/production/settings", "PUT", body);
    if (!x.ok) { toast(msg(x), "error"); return; }
    toast(T("Saved."));
    await open();
  }

  window.OpcareLogbookAreas = {open};
})();
