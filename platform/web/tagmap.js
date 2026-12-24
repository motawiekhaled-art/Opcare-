/* Opcare DAQ – tag mapping (roadmap step 8.2): Assets → Tag mapping. Import the site's own tag list (a CSV or Excel
   export of the BMS / SCADA / PLC, or the points of a configured source), check the suggested equipment and value for
   each point, and apply: "map" keeps the contractor's name and binds it, "rename" gives the point the pack's name.
   Export the suggestions as CSV, correct them in Excel and import them back. */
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
  const field = (label, input, hint) => h("label", {class: "field"}, h("span", {}, label), input, hint ? h("small", {class: "muted"}, hint) : null);
  const enc = encodeURIComponent;
  const CONF = {high: "ok", medium: "", low: "warn", none: "must"};

  function seg() {
    return h("div", {class: "seg", role: "tablist", "aria-label": "Assets view"},
      h("a", {href: "#assets", role: "tab"}, "Hierarchy"), h("a", {href: "#templates", role: "tab"}, "Templates"),
      h("a", {href: "#calcs", role: "tab"}, "Calculations"), h("a", {href: "#packs", role: "tab"}, "Industry packs"),
      h("a", {href: "#tagmap", id: "view-tagmap", role: "tab", class: "on", "aria-selected": "true"}, "Tag mapping"));
  }
  const head = (title, sub, back) => h("div", {class: "page-head"}, h("div", {}, back || null, h("h1", {}, title), h("p", {class: "muted"}, sub)), h("div", {class: "actions"}, seg()));

  async function download(path, name) {
    const res = await fetch(path, {headers: {"Authorization": `Bearer ${token()}`}});
    if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
    const url = URL.createObjectURL(await res.blob());
    const a = h("a", {href: url, download: name}); document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  async function route(hash) {
    const root = $("view-assets");
    if (hash.startsWith("#tagmap-")) return detail(root, decodeURIComponent(hash.slice(8)));
    return list(root);
  }

  async function list(root) {
    const [l, a, s] = await Promise.all([api("/api/site-kit/tag-lists"), api("/api/assets"), api("/api/sources")]);
    if (!l.ok) { root.replaceChildren(head("Tag mapping", ""), h("p", {class: "error"}, msg(l))); return; }
    const sites = (a.data?.assets || []).filter((x) => x.kind === "site");
    const form = h("form", {id: "tm-new", class: "p-form"},
      h("div", {class: "p-row"},
        field("Site", h("select", {name: "site", id: "tm-site", required: true}, sites.map((x) => h("option", {value: x.asset_id}, `${x.name} (${x.asset_id})`)))),
        field("Name of the list", h("input", {name: "name", id: "tm-name", placeholder: T("e.g. BMS point list from the contractor"), dir: "auto"}))),
      h("div", {class: "p-row"},
        field("From", h("select", {name: "from", id: "tm-from", onchange: (e) => { form.querySelector("#tm-file-row").hidden = e.target.value !== "file"; form.querySelector("#tm-src-row").hidden = e.target.value !== "source"; }},
          h("option", {value: "file"}, T("A file: CSV or Excel export")), h("option", {value: "source"}, T("The points of a source configured here"))))),
      h("div", {class: "p-row", id: "tm-file-row"}, field("File", h("input", {type: "file", name: "file", id: "tm-file", accept: ".csv,.txt,.xlsx,.json"}),
        T("The first row names the columns: Name (or Tag, Point name, Object name), Description, Units, Type, Device, Address."))),
      h("div", {class: "p-row", id: "tm-src-row", hidden: true}, field("Source", h("select", {name: "source", id: "tm-source"}, (s.data || []).map((x) => h("option", {value: x.source_id}, `${x.name || x.source_id} (${x.type})`))))),
      h("button", {type: "submit", class: "btn primary", id: "tm-import"}, "Import and suggest"));
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = {site: form.site.value, name: form.name.value};
      if (form.from.value === "source") body.source_id = form.source.value;
      else {
        const f = form.file.files[0]; if (!f) { toast(T("Choose the file."), "error"); return; }
        body.file_name = f.name;
        if (/\.xlsx$/i.test(f.name)) { body.format = "xlsx"; const b = new Uint8Array(await f.arrayBuffer()); let s2 = ""; for (let i = 0; i < b.length; i += 0x8000) s2 += String.fromCharCode(...b.subarray(i, i + 0x8000)); body.content = btoa(s2); }
        else if (/\.json$/i.test(f.name)) { body.format = "json"; body.content = await f.text(); }
        else { body.format = "csv"; body.content = await f.text(); }
      }
      const btn = form.querySelector("#tm-import"); btn.disabled = true;
      const r = await api("/api/site-kit/tag-lists", "POST", body); btn.disabled = false;
      if (!r.ok) { toast(msg(r), "error"); return; }
      location.hash = `#tagmap-${enc(r.data.list_id)}`;
    });
    root.replaceChildren(head("Tag mapping", "The site's own tag names, matched to the equipment of the asset model: map them as they are, or rename them to the pack's names."),
      h("div", {class: "pack-grid"},
        h("section", {class: "panel"}, h("h2", {}, "Import a tag list"), form),
        h("section", {class: "panel"}, h("h2", {}, "Tag lists"),
          l.data.lists.length ? h("table", {class: "grid", id: "tm-lists"}, h("thead", {}, h("tr", {}, ["List", "Site", "Rows", "Sure", "To check", "Not found", "Applied"].map((x) => h("th", {scope: "col"}, x)))),
            h("tbody", {}, l.data.lists.map((x) => h("tr", {}, h("th", {scope: "row"}, h("a", {href: `#tagmap-${enc(x.list_id)}`}, x.name)), h("td", {translate: "no"}, x.site),
              h("td", {}, x.counts.rows), h("td", {}, x.counts.high), h("td", {}, x.counts.medium + x.counts.low), h("td", {}, x.counts.none), h("td", {}, x.counts.applied)))))
            : h("p", {class: "muted"}, "No tag list yet."))));
  }

  const st = {filter: "all", picked: new Set()};

  async function detail(root, lid) {
    const r = await api(`/api/site-kit/tag-lists/${enc(lid)}`);
    if (!r.ok) { root.replaceChildren(head("Tag mapping", ""), h("p", {class: "error"}, msg(r))); return; }
    const d = r.data, c = d.counts;
    const rows = d.rows.filter((x) => st.filter === "all" || (st.filter === "todo" ? x.decision?.status !== "applied" : x.suggestion.confidence === st.filter));
    const shown = rows.slice(0, 500);
    const sel = (x) => h("select", {class: "tm-mode", "data-i": x.i, "aria-label": T("Mode")}, h("option", {value: "map"}, T("map")),
      h("option", {value: "rename", title: x.suggestion.target || undefined, selected: x.decision?.mode === "rename" || undefined, disabled: (!x.suggestion.target || !x.source_id) || undefined}, T("rename")));
    const table = h("table", {class: "grid", id: "tm-rows"}, h("thead", {}, h("tr", {}, ["", "Point", "Acquired as", "Equipment", "Value", "Sure?", "Mode", "Result"].map((x) => h("th", {scope: "col"}, x)))),
      h("tbody", {}, shown.map((x) => {
        const s = x.suggestion, dc = x.decision || {};
        return h("tr", {"data-row": x.i, class: dc.status === "applied" ? "done" : ""},
          h("td", {}, h("input", {type: "checkbox", class: "tm-pick", "data-i": x.i, "aria-label": x.name, disabled: (!s.role || !x.tag_id) || undefined,
            checked: st.picked.has(x.i) || undefined, onchange: (e) => { e.target.checked ? st.picked.add(x.i) : st.picked.delete(x.i); }})),
          h("td", {translate: "no", dir: "ltr"}, h("b", {}, x.name), x.description ? h("div", {class: "muted small"}, x.description) : null),
          h("td", {translate: "no", dir: "ltr", class: "small"}, x.tag_id || h("span", {class: "muted"}, T("not acquired yet"))),
          h("td", {translate: "no"}, dc.asset_id || s.asset_id || "—"), h("td", {translate: "no"}, dc.role || s.role || "—"),
          h("td", {}, h("span", {class: `chip ${CONF[s.confidence]}`}, T(s.confidence))),
          h("td", {}, sel(x)),
          h("td", {class: "small", translate: "no"}, dc.status === "applied" ? `✓ ${dc.tag}` : dc.status === "failed" ? h("span", {class: "error"}, dc.why) : ""));
      })));
    const flt = h("div", {class: "seg", id: "tm-filter"}, [["all", "All"], ["high", "Sure"], ["medium", "Likely"], ["low", "Check"], ["none", "Not found"], ["todo", "Not applied"]].map(([k, n]) =>
      h("a", {href: "#", class: st.filter === k ? "on" : "", onclick: (e) => { e.preventDefault(); st.filter = k; detail(root, lid); }}, n)));
    const apply = async (body) => {
      const x = await api(`/api/site-kit/tag-lists/${enc(lid)}/apply`, "POST", body);
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(`${x.data.applied} ${T("applied")}${x.data.renamed ? ` (${x.data.renamed} ${T("renamed")})` : ""}${x.data.failed.length ? ` · ${x.data.failed.length} ${T("failed")}` : ""}.`, x.data.failed.length ? "error" : "ok");
      st.picked.clear(); detail(root, lid);
    };
    const csvIn = h("input", {type: "file", id: "tm-csv", accept: ".csv", hidden: true, onchange: async (e) => { const f = e.target.files[0]; if (f) apply({csv: await f.text()}); }});
    root.replaceChildren(head(d.name, `${d.site} · ${T(d.origin)}`, h("a", {href: "#tagmap", class: "small"}, "Tag mapping")),
      h("section", {class: "panel"}, h("div", {class: "report-figs", id: "tm-counts"},
        [["Rows", c.rows, ""], ["Sure", c.high, "ok"], ["Likely", c.medium, ""], ["Check", c.low, ""], ["Not found", c.none, c.none ? "bad" : ""], ["Acquired", c.acquired, ""], ["Applied", c.applied, "ok"]]
          .map(([k, v, cl]) => h("div", {class: `rfig ${cl}`}, h("div", {class: "rfig-label"}, k), h("div", {class: "rfig-val"}, v)))),
        h("div", {class: "actions"},
          h("button", {type: "button", class: "btn primary", id: "tm-accept-high", onclick: () => apply({accept: "high", mode: "map"})}, "Apply all sure ones (map)"),
          h("button", {type: "button", class: "btn", id: "tm-apply", onclick: () => {
            const pick = [...st.picked].map((i) => { const x = d.rows.find((y) => y.i === i); const m = root.querySelector(`.tm-mode[data-i="${i}"]`)?.value || "map";
              return {i, asset_id: x.decision?.asset_id || x.suggestion.asset_id, role: x.decision?.role || x.suggestion.role, mode: m}; });
            if (!pick.length) { toast(T("Tick the rows to apply."), "error"); return; } apply({rows: pick});
          }}, "Apply the ticked rows"),
          h("button", {type: "button", class: "btn", id: "tm-export", onclick: () => download(`/api/site-kit/tag-lists/${enc(lid)}.csv`, `tag-mapping-${d.site}.csv`)}, "Export CSV"),
          h("button", {type: "button", class: "btn", id: "tm-import-csv", onclick: () => csvIn.click()}, "Import the corrected CSV"), csvIn,
          h("button", {type: "button", class: "btn danger", onclick: async () => { const x = await api(`/api/site-kit/tag-lists/${enc(lid)}`, "DELETE"); if (x.ok) location.hash = "#tagmap"; else toast(msg(x), "error"); }}, "Delete the list"))),
      h("section", {class: "panel"}, flt, rows.length > 500 ? h("p", {class: "muted small"}, `${T("Showing")} 500 / ${rows.length}`) : null, table,
        h("p", {class: "muted small"}, T("map: the tag keeps its name and is bound. rename: the source's point gets the pack's name (<tag prefix><value>) and is bound; history recorded under the old name stays under it."))));
  }

  window.OpcareTagMap = {route};
})();
