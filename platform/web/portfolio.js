/* Opcare DAQ – Portfolio (roadmap step 9.1): every compound in one view, local ones and those that link in from
   their own servers; benchmarks, one alarm queue, the monthly portfolio report; for admins the links out, the
   members linking in, the monthly report's people and the rollout of a new compound. */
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
  const ar = () => L().lang === "ar";
  const nm = (x, k = "name") => (ar() && x[`${k}_ar`]) || x[k] || "";
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const field = (label, input, hint) => h("label", {class: "field"}, h("span", {}, label), input, hint ? h("small", {class: "muted"}, hint) : null);
  const when = (ms) => ms ? new Date(ms).toLocaleString(L().locale) : "—";
  const enc = encodeURIComponent;
  const fmt = (v) => v === null || v === undefined ? "—" : typeof v === "number" ? (Number.isInteger(v) ? v.toLocaleString(L().locale) : v.toLocaleString(L().locale, {maximumFractionDigits: 1})) : String(v);
  async function download(path, name) {
    const res = await fetch(path, {headers: {"Authorization": `Bearer ${token()}`}});
    if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
    const url = URL.createObjectURL(await res.blob());
    const a = h("a", {href: url, download: name}); document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  async function route() {
    const root = $("view-portfolio");
    const v = await api("/api/portfolio");
    if (!v.ok) { root.replaceChildren(h("p", {class: "error"}, msg(v))); return; }
    const me = (await api("/api/me")).data || {};
    const staffAdmin = me.role === "admin" && !me.tenant;
    const month = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1);
    const mo = `${month.getFullYear()}-${String(month.getMonth() + 1).padStart(2, "0")}`;
    const parts = [h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Portfolio"),
        h("p", {class: "muted"}, "Every compound in one view: the ones this server runs and the ones that link in from their own servers.")),
        h("div", {class: "actions"},
          h("button", {type: "button", class: "btn", id: "pf-pdf-en", onclick: () => download(`/api/portfolio/month?month=${mo}&format=pdf&lang=en`, `portfolio-${mo}-en.pdf`)}, `${T("Monthly report")} ${mo} (EN)`),
          h("button", {type: "button", class: "btn", id: "pf-pdf-ar", onclick: () => download(`/api/portfolio/month?month=${mo}&format=pdf&lang=ar`, `portfolio-${mo}-ar.pdf`)}, `${T("Monthly report")} ${mo} (ع)`))),
      sitesPanel(v.data), alarmsPanel(v.data)];
    if (staffAdmin) {
      const [ms, ls, rs] = await Promise.all([api("/api/portfolio/members"), api("/api/portfolio/links"), api("/api/portfolio/reports")]);
      parts.push(h("div", {class: "admin-grid"}, ls.ok ? linksPanel(ls.data.links) : null, ms.ok ? membersPanel(ms.data.members) : null,
        rs.ok ? reportsPanel(rs.data.reports) : null, rolloutPanel(v.data.sites.filter((s) => s.where === "local"))));
    }
    root.replaceChildren(...parts);
  }

  function sitesPanel(d) {
    const b = d.benchmarks;
    const mark = (k, key) => b[k]?.best === key ? h("span", {class: "chip ok", title: T("best")}, "▲") : b[k]?.worst === key ? h("span", {class: "chip must", title: T("worst")}, "▼") : null;
    return h("section", {class: "panel", id: "pf-sites"}, h("h2", {}, "Compounds"),
      d.sites.length ? h("div", {class: "scroll-x"}, h("table", {class: "grid", id: "pf-table"},
        h("thead", {}, h("tr", {}, [T("Compound"), T("Where"), ...d.kpis.map((k) => `${ar() ? k.label_ar : k.label}${k.unit ? ` (${k.unit})` : ""}`), T("Villas"), T("Gate 8")].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, d.sites.map((s) => h("tr", {"data-site": s.key, class: s.stale ? "stale" : ""},
          h("th", {scope: "row"}, nm(s), s.member ? h("div", {class: "muted small"}, s.member) : null),
          h("td", {}, s.where === "local" ? T("this server") : h("span", {}, T("linked"), s.stale ? h("span", {class: "chip warn"}, s.never ? T("never reported") : T("not reporting")) : null,
            s.url ? h("div", {}, h("a", {href: s.url, target: "_blank", rel: "noopener", class: "small"}, T("open"))) : null)),
          d.kpis.map((k) => h("td", {class: "num"}, fmt(s.kpis[k.key]), k.key === "energy_per_unit" && s.kpis.energy_unit ? h("span", {class: "muted small"}, ` ${s.kpis.energy_unit}`) : null, " ", mark(k.key, s.key))),
          h("td", {class: "num"}, fmt(s.kpis.villas)), h("td", {}, s.kpis.gate8 ? T(s.kpis.gate8) : "—")))))) : h("p", {class: "muted"}, "No compound yet."),
      h("p", {class: "muted small"}, T("Last 30 days. ▲ best, ▼ worst of the compounds shown.")));
  }

  function alarmsPanel(d) {
    return h("section", {class: "panel", id: "pf-alarms"}, h("h2", {}, "High and critical alarms, every compound"),
      d.alarms.length ? h("table", {class: "grid", id: "pf-alarm-list"}, h("tbody", {}, d.alarms.map((a) => h("tr", {"data-alarm": a.alarm_id},
        h("td", {}, h("span", {class: `chip prio-${a.priority}`}, T(a.priority))), h("td", {}, nm(a, "site_name")),
        h("td", {}, nm(a, "message") || nm(a), a.asset_name ? h("div", {class: "muted small"}, nm(a, "asset_name")) : null),
        h("td", {class: "small"}, a.activated ? String(a.activated).slice(0, 16).replace("T", " ") : ""), h("td", {}, a.acked ? T("acknowledged") : h("b", {}, T("not acknowledged"))),
        h("td", {}, a.open ? h("a", {href: a.open, target: a.where === "remote" ? "_blank" : null, rel: "noopener", class: "btn small"}, "Open") : null))))) : h("p", {class: "muted"}, "No high or critical alarm in any compound."));
  }

  function linksPanel(links) {
    const f = h("form", {class: "p-form", id: "pf-link-form"}, h("div", {class: "p-row"},
      field("Portfolio server", h("input", {name: "url", placeholder: "https://portfolio.example.com", dir: "ltr", required: true})),
      field("Member id", h("input", {name: "key_id", dir: "ltr", required: true})), field("Key", h("input", {name: "key", type: "password", autocomplete: "off", required: true}))),
      h("button", {type: "submit", class: "btn"}, "Add the link"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/portfolio/links", "PUT", {url: f.url.value.trim(), key_id: f.key_id.value.trim(), key: f.key.value});
      x.ok ? toast(T("Saved.")) : toast(msg(x), "error"); if (x.ok) route();
    });
    return h("section", {class: "panel", id: "pf-links"}, h("h2", {}, "This server's links out"),
      h("p", {class: "muted small"}, T("This server sends its compounds' figures and alarms to these portfolio servers every 5 minutes (outbound HTTPS; nothing connects in).")),
      links.length ? h("table", {class: "grid"}, h("tbody", {}, links.map((l) => h("tr", {"data-link": l.link_id},
        h("td", {dir: "ltr"}, l.url, h("div", {class: "muted small"}, l.key_id)), h("td", {}, l.last_at ? `${l.last_ok ? "✓" : "✗"} ${when(l.last_at)}` : "—", l.last_error ? h("div", {class: "error small"}, l.last_error) : null),
        h("td", {}, h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/portfolio/links/send?link=${enc(l.link_id)}`, "POST"); x.ok ? toast(T("Sent.")) : toast(msg(x), "error"); route(); }}, "Send now"), " ",
          h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/portfolio/links/${enc(l.link_id)}`, "DELETE"); x.ok ? route() : toast(msg(x), "error"); }}, "Remove")))))) : null, f);
  }

  function membersPanel(members) {
    const f = h("form", {class: "p-form", id: "pf-member-form"}, h("div", {class: "p-row"}, field("Compound", h("input", {name: "name", required: true, dir: "auto"})),
      field("Tenants (ids, comma-separated)", h("input", {name: "tenants", dir: "ltr"}))), h("button", {type: "submit", class: "btn"}, "Give the compound a key"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/portfolio/members", "POST", {name: f.name.value, tenants: f.tenants.value.split(",").map((t) => t.trim()).filter(Boolean)});
      if (!x.ok) { toast(msg(x), "error"); return; }
      await route();
      $("pf-new-key")?.replaceChildren(h("b", {}, T("Key for")), ` ${x.data.name}: `, h("code", {dir: "ltr"}, `${x.data.member_id} / ${x.data.key}`), h("div", {class: "muted small"}, T(x.data.note)));
    });
    return h("section", {class: "panel", id: "pf-members"}, h("h2", {}, "Compounds linking in"),
      members.length ? h("table", {class: "grid"}, h("tbody", {}, members.map((m) => h("tr", {"data-member": m.member_id},
        h("th", {scope: "row"}, m.name, h("div", {class: "muted small", translate: "no"}, m.member_id)), h("td", {}, m.stale ? h("span", {class: "chip warn"}, T("not reporting")) : h("span", {class: "chip ok"}, T("reporting"))),
        h("td", {class: "small"}, when(m.last_received), m.version ? ` · ${m.version}` : ""), h("td", {translate: "no"}, (m.tenants || []).join(", ") || "—"),
        h("td", {}, h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/portfolio/members/${enc(m.member_id)}`, "DELETE"); x.ok ? route() : toast(msg(x), "error"); }}, "Remove")))))) : null,
      h("div", {id: "pf-new-key", class: "notice", role: "status"}), f);
  }

  function reportsPanel(reports) {
    const f = h("form", {class: "p-form", id: "pf-reports-form"},
      h("textarea", {name: "json", rows: 4, dir: "ltr"}, JSON.stringify(reports.map(({report_id, name, tenant, people}) => ({report_id, name, tenant, people})), null, 1)),
      h("button", {type: "submit", class: "btn"}, "Save"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      let doc; try { doc = JSON.parse(f.json.value || "[]"); } catch (err) { toast(T("Not valid JSON."), "error"); return; }
      const x = await api("/api/portfolio/reports", "PUT", {reports: doc}); x.ok ? toast(T("Saved.")) : toast(msg(x), "error");
    });
    return h("section", {class: "panel", id: "pf-reports"}, h("h2", {}, "Monthly portfolio report"),
      h("p", {class: "muted small"}, T("Sent on the 2nd of each month, by e-mail, in each person's language: [{\"name\", \"tenant\" (or null for all), \"people\": [person ids from Notifications]}].")), f);
  }

  function rolloutPanel(local) {
    const f = h("form", {class: "p-form", id: "pf-rollout"}, h("div", {class: "p-row"},
      field("Like the compound", h("select", {name: "from"}, local.map((s) => h("option", {value: s.site}, `${nm(s)} (${s.site})`)))),
      field("New site id", h("input", {name: "site_id", required: true, dir: "ltr", placeholder: "c2"})), field("Name", h("input", {name: "name", required: true, dir: "auto"}))),
      field("Changes (JSON answers, e.g. {\"villas_per_neighbourhood\": 60})", h("input", {name: "answers", dir: "ltr"})),
      h("div", {class: "actions"}, h("button", {type: "button", class: "btn", onclick: () => go(true)}, "Preview"), h("button", {type: "submit", class: "btn primary"}, "Set it up")),
      h("div", {id: "pf-rollout-out", class: "notice", role: "status"}));
    async function go(preview) {
      let answers = {}; try { answers = f.answers.value ? JSON.parse(f.answers.value) : {}; } catch (err) { toast(T("Not valid JSON."), "error"); return; }
      const x = await api(`/api/portfolio/rollout${preview ? "?preview=1" : ""}`, "POST", {from_site: f.from.value, site_id: f.site_id.value.trim(), name: f.name.value, answers});
      if (!x.ok) { toast(msg(x), "error"); return; }
      $("pf-rollout-out").textContent = preview ? `${T("Would make")}: ${JSON.stringify(x.data.counts || x.data.summary || {}).slice(0, 300)}` : `${T("Made")}: ${x.data.made?.equipment ?? "?"} ${T("equipment")}`;
      if (!preview) route();
    }
    f.addEventListener("submit", (e) => { e.preventDefault(); go(false); });
    return h("section", {class: "panel", id: "pf-rollout-panel"}, h("h2", {}, "Roll out a new compound"),
      h("p", {class: "muted small"}, T("The industry pack with an existing compound's answers, changed where the new one differs. For another server: GET /api/portfolio/rollout/<site> gives the template to apply there.")),
      local.length ? f : h("p", {class: "muted"}, "No compound set up from an industry pack on this server yet."));
  }

  window.OpcarePortfolio = {route};
})();
