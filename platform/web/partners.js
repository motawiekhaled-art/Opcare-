/* Opcare DAQ – Partner portal (roadmap 7.3).
   A partner's people: their customers with usage, the customers' people (add, change roles, disable), licence requests
   and the issued files, their team's certificates.
   Opcare's staff admins: partners (add, tier, customers, people) and the licence requests to issue or refuse.
   The API enforces every rule; this page only shows what it is given. Plain JavaScript, no build step. */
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
    kids.flat().forEach((c) => { if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const L = () => window.OpcareI18n || {t: (s, v) => s.replace(/\{(\w+)\}/g, (m, k) => (v && k in v ? v[k] : m)), lang: "en"};
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + "."; };
  function toast(text, kind = "ok") {
    const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000);
  }
  const TIERS = ["registered", "certified", "premier"];
  const LIC_TIERS = ["1k", "5k", "20k", "100k", "unlimited"];
  const ADD_ONS = ["analytics", "predictive", "assistant", "sso", "multisite"];
  const field = (label, input) => h("label", {class: "field"}, h("span", {}, label), input);
  const val = (form, name) => form.querySelector(`[name="${name}"]`)?.value.trim() || "";
  const isPartner = () => (window.opcareMe?.tenant?.tenant_id || "").startsWith("partner:");

  function saveJson(obj, name) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 1)], {type: "application/json"}));
    const a = h("a", {href: url, download: name}); document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  // ------------------------------------------------------------------ a partner's portal
  async function portal(root, pid) {
    const r = await api("/api/partner" + (pid ? `?partner=${encodeURIComponent(pid)}` : ""));
    if (!r.ok) { put(root, h("p", {class: "error"}, msg(r))); return; }
    const d = r.data;
    const admin = isPartner() ? window.opcareMe?.role === "admin" : false;
    const canRequest = isPartner() && ["admin", "engineer"].includes(window.opcareMe?.role);
    put(root, 
      pid ? h("p", {}, h("a", {href: "#partners"}, "← Partners")) : null,
      h("div", {class: "page-head"}, h("div", {}, h("h1", {translate: "no"}, d.partner.name),
        h("p", {class: "muted keep"}, L().t("Partner tier: {t}", {t: L().t(d.partner.tier)}), d.partner.country ? ` · ${d.partner.country}` : ""))),
      h("section", {class: "panel", id: "p-customers"}, h("h2", {}, `${L().t("Customers")} · ${d.customers.length}`),
        d.customers.length ? d.customers.map((c) => customerCard(c, admin)) : h("p", {class: "muted"}, "Opcare has not given you a customer yet.")),
      h("section", {class: "panel", id: "p-requests"}, h("h2", {}, `${L().t("Licence requests")} · ${d.licence_requests.length}`),
        canRequest && d.customers.length ? requestForm(d.customers) : null,
        d.licence_requests.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Request", "Customer", "Sites", "Add-ons", "Months", "State", ""].map((x) => h("th", {}, x)))),
          h("tbody", {}, d.licence_requests.map((q) => h("tr", {"data-req": q.request_id},
            h("td", {translate: "no"}, q.request_id), h("td", {translate: "no"}, q.tenant), h("td", {translate: "no"}, q.sites.map((s) => `${s.site} ${s.tier}`).join(", ")),
            h("td", {}, q.add_ons.join(", ") || "—"), h("td", {}, String(q.months)),
            h("td", {}, h("span", {class: `chip ${q.state === "issued" ? "ok" : q.state === "refused" ? "must" : ""}`}, L().t(q.state)), q.reason ? h("span", {class: "small muted"}, ` ${q.reason}`) : null,
              q.development ? h("span", {class: "chip must", title: "Signed with the development key"}, "development") : null),
            h("td", {}, q.has_file && isPartner() ? h("button", {type: "button", class: "btn small", onclick: async () => {
              const rr = await api(`/api/partner/licence-requests/${q.request_id}/file`);
              if (!rr.ok) { toast(msg(rr), "error"); return; }
              saveJson(rr.data, `${q.request_id}.opcare-licence`);
            }}, "Download the licence") : null)))))
          : h("p", {class: "muted"}, "No request yet.")),
      h("section", {class: "panel", id: "p-team"}, h("h2", {}, `${L().t("Team")} · ${d.team.length}`),
        h("p", {translate: "no"}, d.team.join(", ") || "—"),
        admin ? personForm("Add a team member", async (body) => api("/api/partner/people", "POST", {...body, partner_role: body.role}), true) : null,
        h("h3", {}, `${L().t("Certificates of the team")} · ${d.certificates.length}`),
        d.certificates.length ? h("table", {class: "grid"}, h("tbody", {}, d.certificates.map((c) => h("tr", {},
          h("td", {translate: "no"}, c.cert_id), h("td", {translate: "no"}, c.name), h("td", {}, c.title),
          h("td", {}, c.revoked ? h("span", {class: "chip must"}, "Revoked") : c.valid_until),
          h("td", {}, h("a", {class: "btn ghost small", href: `/verify/${c.cert_id}`, target: "_blank", rel: "noopener"}, "Public check"))))))
          : h("p", {class: "muted"}, "No certificate yet: the exams are under Training.")));
  }

  function customerCard(c, admin) {
    const box = h("div", {class: "p-customer", "data-customer": c.tenant_id},
      h("h3", {translate: "no"}, (L().lang === "ar" && c.name_ar) || c.name),
      h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Site", "Tags", "Sources", "Connected"].map((x) => h("th", {}, x)))),
        h("tbody", {}, c.sites.map((s) => h("tr", {}, h("td", {translate: "no"}, s.site), h("td", {}, String(s.tags)), h("td", {}, String(s.sources)),
          h("td", {}, h("span", {class: `chip ${s.connected === s.sources ? "ok" : "must"}`}, `${s.connected} / ${s.sources}`)))))),
      h("h4", {}, `${L().t("People")} · ${c.people.length}`),
      h("table", {class: "grid compact"}, h("tbody", {}, c.people.map((p) => h("tr", {},
        h("td", {translate: "no"}, p.username), h("td", {translate: "no"}, p.roles.map((x) => `${x.role} @ ${x.asset}`).join(", ")),
        h("td", {}, admin ? h("button", {type: "button", class: "btn ghost small", onclick: async () => {
          if (!confirm(L().t("Disable {u}? Their sessions end at once.", {u: p.username}))) return;
          const rr = await api(`/api/partner/customers/${c.tenant_id}/people/${encodeURIComponent(p.username)}`, "PUT", {active: false});
          if (!rr.ok) { toast(msg(rr), "error"); return; }
          toast(L().t("Disabled."));
        }}, "Disable") : null))))),
      admin ? personForm("Add a person for this customer", async (body) => api(`/api/partner/customers/${c.tenant_id}/people`, "POST",
        {...body, roles: [{asset: body.asset || "*", role: body.role}]}), false, c.roots) : null);
    return box;
  }

  function personForm(label, send, team, roots) {
    const roles = team ? ["engineer", "admin"] : ["viewer", "operator", "engineer", "admin"];
    const f = h("form", {class: "p-form", autocomplete: "off"},
      h("b", {}, label),
      h("div", {class: "p-row"},
        field("User name", h("input", {name: "username", required: true, pattern: "[a-z0-9._-]{2,32}"})),
        field("Full name", h("input", {name: "name", required: true})),
        field("First password", h("input", {name: "password", type: "password", required: true, minlength: "10", autocomplete: "new-password"})),
        field("Role", h("select", {name: "role"}, roles.map((r) => h("option", {value: r}, r)))),
        team ? null : field("Sites", h("select", {name: "asset"}, h("option", {value: "*"}, "All its sites"), (roots || []).map((r) => h("option", {value: r}, r))))),
      h("button", {type: "submit", class: "btn"}, "Add"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = {username: val(f, "username"), name: val(f, "name"), password: f.querySelector('[name="password"]').value, role: val(f, "role"),
                    asset: val(f, "asset"), must_change_password: true};
      const r = await send(body);
      if (!r.ok) { toast(msg(r), "error"); return; }
      toast(L().t("Added {u}. They choose their own password at the first sign-in.", {u: body.username}));
      route(location.hash);
    });
    return f;
  }

  function requestForm(customers) {
    const f = h("form", {class: "p-form", id: "lr-form"},
      h("b", {}, "Ask Opcare for a licence"),
      h("div", {class: "p-row"},
        field("Customer", h("select", {name: "tenant"}, customers.map((c) => h("option", {value: c.tenant_id}, c.name)))),
        field("Months", h("input", {name: "months", type: "number", min: "1", max: "60", value: "12"})),
        field("Installation id (optional)", h("input", {name: "installation_id"}))),
      h("div", {class: "p-row", id: "lr-sites"}),
      h("div", {class: "p-row"}, ADD_ONS.map((a) => h("label", {class: "chk"}, h("input", {type: "checkbox", name: "addon", value: a}), " ", L().t(a)))),
      field("Note", h("input", {name: "note"})),
      h("button", {type: "submit", class: "btn primary"}, "Send the request"));
    const sites = () => {
      const c = customers.find((x) => x.tenant_id === val(f, "tenant"));
      f.querySelector("#lr-sites").replaceChildren(...(c?.sites || []).map((s) => field(L().t("Tier for {s}", {s: s.site}),
        h("select", {"data-site": s.site}, h("option", {value: ""}, "—"), LIC_TIERS.map((t) => h("option", {value: t, selected: t === "5k"}, t))))));
    };
    f.querySelector('[name="tenant"]').addEventListener("change", sites);
    sites();
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = {tenant: val(f, "tenant"), months: Number(val(f, "months")), installation_id: val(f, "installation_id") || null, note: val(f, "note"),
        sites: [...f.querySelectorAll("[data-site]")].filter((s) => s.value).map((s) => ({site: s.dataset.site, tier: s.value})),
        add_ons: [...f.querySelectorAll('[name="addon"]:checked')].map((x) => x.value)};
      const r = await api("/api/partner/licence-requests", "POST", body);
      if (!r.ok) { toast(msg(r), "error"); return; }
      toast(L().t("Request {id} sent to Opcare.", {id: r.data.request_id}));
      route(location.hash);
    });
    return f;
  }

  // ------------------------------------------------------------------ Opcare's staff: partners and requests
  async function staff(root) {
    const [p, q, t] = await Promise.all([api("/api/partners"), api("/api/licence-requests"), api("/api/tenants")]);
    if (!p.ok) { put(root, h("p", {class: "error"}, msg(p))); return; }
    const tenants = t.ok ? (t.data.tenants || t.data || []) : [];
    put(root, 
      h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Partners"),
        h("p", {class: "muted"}, "System integrators who sell, install and support the platform. Each owns some customers; their people see only those."))),
      h("section", {class: "panel", id: "partners-list"}, h("h2", {}, `${L().t("Partners")} · ${p.data.partners.length}`),
        p.data.partners.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Partner", "Tier", "Customers", "Team", ""].map((x) => h("th", {}, x)))),
          h("tbody", {}, p.data.partners.map((x) => h("tr", {"data-partner": x.partner_id},
            h("td", {translate: "no"}, x.name), h("td", {}, L().t(x.tier)), h("td", {translate: "no"}, x.customers.map((c) => c.name).join(", ") || "—"),
            h("td", {translate: "no"}, x.team.join(", ") || "—"),
            h("td", {}, h("a", {class: "btn small", href: `#partners-${x.partner_id}`}, "Portal"), " ",
              h("button", {type: "button", class: "btn ghost small", onclick: () => editPartner(x, tenants)}, "Edit"))))))
          : h("p", {class: "muted"}, "No partner yet."),
        h("div", {class: "actions"}, h("button", {type: "button", class: "btn primary", id: "partner-add", onclick: () => editPartner(null, tenants)}, "Add partner")),
        h("div", {id: "partner-form"})),
      h("section", {class: "panel", id: "lr-staff"}, h("h2", {}, `${L().t("Licence requests")} · ${q.ok ? q.data.requests.length : 0}`),
        h("p", {class: "muted small"}, "Make the licence offline with tools/licensing/opcare_licence.py and the production key, then attach the file here. The platform checks its signature before the partner can download it."),
        q.ok && q.data.requests.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Request", "Partner", "Customer", "Sites", "Add-ons", "Months", "State", ""].map((x) => h("th", {}, x)))),
          h("tbody", {}, q.data.requests.map((r) => h("tr", {"data-req": r.request_id},
            h("td", {translate: "no"}, r.request_id), h("td", {translate: "no"}, r.partner_id), h("td", {translate: "no"}, r.tenant),
            h("td", {translate: "no"}, r.sites.map((s) => `${s.site} ${s.tier}`).join(", ")), h("td", {}, r.add_ons.join(", ") || "—"), h("td", {}, String(r.months)),
            h("td", {}, h("span", {class: `chip ${r.state === "issued" ? "ok" : r.state === "refused" ? "must" : ""}`}, L().t(r.state))),
            h("td", {}, r.state === "requested" ? [
              h("label", {class: "btn small"}, "Issue with file…", h("input", {type: "file", hidden: true, accept: ".opcare-licence,.json", onchange: async (e) => {
                let lic;
                try { lic = JSON.parse(await e.target.files[0].text()); } catch (err) { toast(L().t("The file is not valid JSON."), "error"); return; }
                const rr = await api(`/api/licence-requests/${r.request_id}/decide`, "POST", {action: "issue", licence: lic});
                if (!rr.ok) { toast(msg(rr), "error"); return; }
                toast(L().t("Issued.")); route(location.hash);
              }})), " ",
              h("button", {type: "button", class: "btn ghost small", onclick: async () => {
                const reason = prompt(L().t("Why is the request refused?"));
                if (!reason) return;
                const rr = await api(`/api/licence-requests/${r.request_id}/decide`, "POST", {action: "refuse", reason});
                if (!rr.ok) { toast(msg(rr), "error"); return; }
                toast(L().t("Refused.")); route(location.hash);
              }}, "Refuse…")] : null)))))
          : h("p", {class: "muted"}, "No request yet.")));
  }

  function editPartner(x, tenants) {
    const owned = new Set(x?.tenants || []);
    const f = h("form", {class: "p-form", id: "partner-edit"},
      h("b", {}, x ? L().t("Edit {n}", {n: x.name}) : L().t("Add partner")),
      h("div", {class: "p-row"},
        field("Partner id", h("input", {name: "pid", value: x?.partner_id || "", required: true, pattern: "[a-z0-9][a-z0-9-]{1,39}", disabled: !!x})),
        field("Name", h("input", {name: "name", value: x?.name || "", required: true})),
        field("Tier", h("select", {name: "tier"}, TIERS.map((t) => h("option", {value: t, selected: (x?.tier || "registered") === t}, L().t(t))))),
        field("Country", h("input", {name: "country", value: x?.country || ""})),
        field("Contact e-mail", h("input", {name: "contact_email", type: "email", value: x?.contact_email || ""}))),
      h("div", {class: "p-row"}, h("span", {}, L().t("Customers:")), tenants.map((t) => h("label", {class: "chk"},
        h("input", {type: "checkbox", name: "tenant", value: t.tenant_id, checked: owned.has(t.tenant_id)}), " ", h("span", {translate: "no"}, t.name)))),
      h("div", {class: "actions"}, h("button", {type: "submit", class: "btn primary"}, "Save")));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const pid = x?.partner_id || val(f, "pid");
      const r = await api(`/api/partners/${pid}`, "PUT", {name: val(f, "name"), tier: val(f, "tier"), country: val(f, "country"), contact_email: val(f, "contact_email"),
        tenants: [...f.querySelectorAll('[name="tenant"]:checked')].map((c) => c.value)});
      if (!r.ok) { toast(msg(r), "error"); return; }
      toast(L().t("Saved.")); route(location.hash);
    });
    const people = x ? personForm(L().t("Add a person to {n}", {n: x.name}), (body) => api(`/api/partners/${x.partner_id}/people`, "POST", {...body, partner_role: body.role}), true) : null;
    put($("partner-form"), f, people);
    f.scrollIntoView({behavior: "smooth", block: "start"});
  }

  async function route(hash) {
    const root = $("view-partners");
    if (isPartner()) return portal(root, null);
    if (hash.startsWith("#partners-")) return portal(root, hash.slice(10));
    return staff(root);
  }

  window.OpcarePartners = {route};
})();
