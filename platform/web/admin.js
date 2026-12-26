/* Opcare DAQ – Admin tab: users (add, role, reset password, disable, delete) and the audit log.
   Only admins see the tab; the API enforces the same rule. Plain JavaScript, no build step. */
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
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = res.status === 204 ? null : await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + "."; };
  function toast(text, kind = "ok") {
    const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 5000);
  }
  const fmt = (iso) => iso ? new Date(iso).toLocaleString(window.OpcareI18n?.locale, {dateStyle: "medium", timeStyle: "short"}) : "never";
  const ROLE_ORDER = ["viewer", "operator", "engineer", "admin"];
  const CUSTOMER_ROLES = {viewer: "Sees live values, alarms and history of the equipment",       // what a role means for a customer's person (7.1)
    operator: "Viewer + acknowledges alarms, writes the logbook and opens work orders", engineer: "Operator + approves maintenance requests",
    admin: "Engineer + manages the organization's people (on all its sites)"};
  const ACTION_TEXT = {login: "Signed in", logout: "Signed out", login_failed: "Failed sign-in", change_password: "Changed own password",
    create_user: "Added user", update_user: "Changed user", reset_password: "Reset password", delete_user: "Deleted user",
    create_source: "Added source", update_source: "Changed source", delete_source: "Deleted source", store_secret: "Stored device password",
    "assets.save": "Changed assets", "templates.create": "Added template", "templates.update": "Changed template", "templates.delete": "Deleted template",
    "calcs.create": "Added calculation", "calcs.update": "Changed calculation", "calcs.delete": "Deleted calculation", "calcs.backfill": "Calculated history",
    "history.settings": "Changed history retention", "tenant.save": "Changed customer", "tenant.delete": "Deleted customer",
    "user.access": "Changed roles on equipment", "sso.login": "Signed in (single sign-on)", "sso.provisioned": "Account made at first sign-on",
    "sso.refused": "Single sign-on refused", "licence.install": "Installed a licence", "licence.state": "Licence state changed"};

  function generatePassword() {
    const abc = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz", dig = "23456789", all = abc + dig;
    const r = new Uint32Array(14); crypto.getRandomValues(r);
    const chars = [...r].map((x) => all[x % all.length]);
    chars[3] = dig[r[3] % dig.length]; chars[9] = dig[r[9] % dig.length]; chars[0] = abc[r[0] % abc.length];
    return chars.join("");
  }

  let state = {users: [], roles: {}, adding: false, resetting: null, deleting: null, formError: null, audit: [], history: null, historyError: null,
    tenants: [], tenantList: [], sites: [], roots: [], assets: [], editingRoles: null, roleDraft: [], newTenant: "", newRoles: [{asset: "*", role: "viewer"}],
    editingTenant: null, tenantError: null};
  const customer = () => !!me().tenant;
  const me = () => window.opcareMe || {};

  async function open() {
    const root = $("view-admin");
    if (me().role && me().role !== "admin") { root.replaceChildren(h("p", {class: "error"}, "Only administrators can manage users.")); return; }
    const staff = !customer();
    const [u, a, hs, t, as, lic] = await Promise.all([api("/api/users"), staff ? api("/api/audit") : null, staff ? api("/api/history-settings") : null,
      staff ? api("/api/tenants") : null, api("/api/assets"), staff ? api("/api/licence") : null]);
    state.licence = lic?.ok ? lic.data : null;
    if (!u.ok) { root.replaceChildren(h("p", {class: "error"}, msg(u))); return; }
    state.users = u.data.users; state.roles = u.data.roles; state.audit = a?.ok ? a.data : []; state.history = hs?.ok ? hs.data : null;
    state.tenantList = u.data.tenants || [];
    if (t?.ok) { state.tenants = t.data.tenants; state.sites = t.data.sites; state.roots = t.data.roots; }
    state.assets = as.ok ? as.data.assets.filter((x) => !x.context) : [];
    render();
  }

  function render() {
    const root = $("view-admin");
    root.replaceChildren(
      h("div", {class: "page-head"}, h("div", {}, h("h1", {}, customer() ? `People of ${(window.OpcareI18n?.lang === "ar" && me().tenant.name_ar) || me().tenant.name}` : "Administration"),
        h("p", {class: "muted"}, customer() ? "Who in your organization can sign in, and what each person may see and do on which equipment."
          : "Who can sign in to the platform, what each person may do, and what was changed.")),
        h("div", {class: "actions"}, h("a", {href: "#residents", class: "btn", id: "admin-residents"}, "Residents"),
          customer() ? null : h("a", {href: "#support", class: "btn", id: "admin-support"}, "Remote support"),
          customer() ? null : h("a", {href: "#updates", class: "btn", id: "admin-updates"}, "Updates"),
          customer() ? null : h("a", {href: "#logbook-areas", class: "btn", id: "admin-logbook-areas"}, "Logbook areas"))),
      h("div", {class: "admin-grid"}, state.licence ? licencePanel() : null, usersPanel(), customer() ? null : tenantsPanel(), customer() ? null : auditPanel(),
        state.history ? historyPanel() : null));
  }

  // ------------------------------------------------------------------ users
  function usersPanel() {
    const active = state.users.filter((u) => u.active).length;
    return h("section", {class: "panel", "aria-labelledby": "h-users"},
      h("div", {class: "panel-head"}, h("h2", {id: "h-users"}, `Users · ${state.users.length} (${active} active)`),
        state.adding ? null : h("button", {type: "button", class: "btn primary", id: "add-user", onclick: () => { state.adding = true; state.formError = null; render(); $("u-name")?.focus(); }}, "Add user")),
      state.adding ? addForm() : null,
      h("div", {class: "table-wrap plain"}, h("table", {class: "grid users", id: "users-table"},
        h("thead", {}, h("tr", {}, ["User", "Role", "Customer and roles on equipment", "Status", "Last sign-in", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, state.users.map(userRow)))),
      h("div", {class: "roles"}, ROLE_ORDER.map((r) => h("div", {}, h("b", {}, customer() ? roleName(r) : r), " — ", customer() ? T(CUSTOMER_ROLES[r]) : (state.roles[r] || "")))));
  }

  function addForm() {
    const pw = state.newPassword = state.newPassword || generatePassword();
    const d = state.userDraft || {};
    return h("form", {class: "user-form", id: "user-form", onsubmit: createUser},
      h("label", {}, "Full name", h("input", {id: "u-name", required: true, placeholder: "e.g. Ahmed Hassan", maxlength: 100, value: d.name})),
      h("label", {}, "User name (to sign in)", h("input", {id: "u-user", required: true, pattern: "[a-z0-9][a-z0-9._\\-]{1,31}", placeholder: "e.g. ahmed.hassan",
        autocapitalize: "none", spellcheck: "false", title: "2-32 lower case letters, digits, dot, dash or underscore", value: d.user})),
      h("label", {}, "E-mail (optional)", h("input", {id: "u-email", type: "email", maxlength: 200, value: d.email})),
      customer() ? null : h("label", {}, "Customer", h("select", {id: "u-tenant", onchange: (e) => { keepDraft(); state.newTenant = e.target.value; render(); }},
        h("option", {value: ""}, "Opcare staff (all sites)"), state.tenantList.map((t) => h("option", {value: t.tenant_id, selected: state.newTenant === t.tenant_id ? true : undefined}, t.name)))),
      (customer() || state.newTenant) ? h("div", {style: "grid-column: 1 / -1"}, h("span", {class: "muted small"}, "Roles on equipment (a role holds for everything under it)"),
        roleRows(state.newRoles, customer() ? me().tenant.tenant_id : state.newTenant))
        : h("label", {}, "Role", h("select", {id: "u-role"}, ROLE_ORDER.map((r) => { const o = h("option", {value: r}, r[0].toUpperCase() + r.slice(1)); if (r === "viewer") o.selected = true; return o; }))),
      h("label", {}, "Temporary password", h("input", {id: "u-pass", required: true, minlength: 10, value: pw, autocomplete: "off"})),
      h("label", {}, " ", h("button", {type: "button", class: "btn", onclick: () => { state.newPassword = generatePassword(); $("u-pass").value = state.newPassword; }}, "New random password")),
      h("p", {class: "muted small", style: "grid-column: 1 / -1; margin: 0"},
        "Give the user name and temporary password to the person. They must choose their own password the first time they sign in."),
      state.formError ? h("p", {class: "error", role: "alert", style: "grid-column: 1 / -1; margin: 0"}, state.formError) : null,
      h("div", {class: "actions", style: "grid-column: 1 / -1"},
        h("button", {type: "submit", class: "btn primary", id: "u-create"}, "Create user"),
        h("button", {type: "button", class: "btn ghost", onclick: () => { state.adding = false; state.newPassword = null; state.userDraft = null; render(); }}, "Cancel")));
  }

  function keepDraft() {                         // a re-render (choosing the customer, adding a role) keeps what was typed
    state.userDraft = {name: $("u-name")?.value, user: $("u-user")?.value, email: $("u-email")?.value};
    if ($("u-pass")) state.newPassword = $("u-pass").value;
  }

  async function createUser(ev) {
    ev.preventDefault();
    const tenant = customer() ? me().tenant.tenant_id : state.newTenant;
    const body = {name: $("u-name").value.trim(), username: $("u-user").value.trim().toLowerCase(), email: $("u-email").value.trim() || undefined,
      role: tenant ? "viewer" : $("u-role").value, password: $("u-pass").value, must_change_password: true,
      ...(tenant ? {tenant, roles: state.newRoles} : {})};
    const r = await api("/api/users", "POST", body);
    if (!r.ok) { state.formError = msg(r); render(); return; }
    state.adding = false; state.newPassword = null; state.formError = null; state.newRoles = [{asset: "*", role: "viewer"}]; state.newTenant = ""; state.userDraft = null;
    toast(`${r.data.name} (${r.data.username}) can now sign in${r.data.tenant ? "" : ` as ${r.data.role}`}.`);
    await open();
  }

  function userRow(u) {
    const self = u.username === me().user;
    const status = [h("span", {class: `chip ${u.active ? "on" : "off"}`}, u.active ? "Active" : "Disabled")];
    if (u.must_change_password && u.active) status.push(" ", h("span", {class: "chip must", title: "Has a temporary password"}, "New password due"));
    const role = h("select", {"aria-label": `Role of ${u.username}`, disabled: self, onchange: (e) => update(u, {role: e.target.value})},
      ROLE_ORDER.map((r) => { const o = h("option", {value: r}, r[0].toUpperCase() + r.slice(1)); if (r === u.role) o.selected = true; return o; }));
    let actions;
    if (state.resetting === u.username) {
      const pw = state.resetPassword = state.resetPassword || generatePassword();
      actions = [h("input", {id: "reset-pass", value: pw, "aria-label": "New temporary password", style: "width:150px", class: "mono"}), " ",
        h("button", {type: "button", class: "btn primary", onclick: () => resetPassword(u)}, "Set password"), " ",
        h("button", {type: "button", class: "btn ghost", onclick: () => { state.resetting = null; state.resetPassword = null; render(); }}, "Cancel")];
    } else if (state.deleting === u.username) {
      actions = [h("span", {class: "confirm"}, `Delete ${u.username}? This cannot be undone. `),
        h("button", {type: "button", class: "btn danger", onclick: () => remove(u)}, "Delete"), " ",
        h("button", {type: "button", class: "btn ghost", onclick: () => { state.deleting = null; render(); }}, "Cancel")];
    } else {
      actions = [h("button", {type: "button", class: "btn", onclick: () => { state.resetting = u.username; state.resetPassword = null; render(); }}, "Reset password"), " ",
        self ? null : h("button", {type: "button", class: "btn", onclick: () => update(u, {active: !u.active})}, u.active ? "Disable" : "Enable"), " ",
        self ? null : h("button", {type: "button", class: "btn danger-ghost", onclick: () => { state.deleting = u.username; render(); }}, "Delete")];
    }
    return h("tr", {"data-user": u.username},
      h("td", {class: "who"}, h("b", {}, u.name, self ? h("span", {class: "you"}, "you") : null), h("small", {}, u.username + (u.email ? ` · ${u.email}` : ""))),
      h("td", {}, u.tenant ? h("span", {class: "muted small", title: "Follows the roles on equipment"}, roleName(u.role)) : role), h("td", {}, accessCell(u)), h("td", {}, status),
      h("td", {}, fmt(u.last_login)), h("td", {class: "actions"}, actions));
  }

  async function update(u, change) {
    const r = await api(`/api/users/${encodeURIComponent(u.username)}`, "PUT", {name: u.name, email: u.email, role: u.role, active: u.active, ...change});
    if (!r.ok) { toast(msg(r), "error"); await open(); return; }
    toast(change.role ? `${u.username} is now ${change.role}.` : `${u.username} ${change.active ? "can sign in again" : "is disabled and signed out"}.`);
    await open();
  }

  async function resetPassword(u) {
    const password = $("reset-pass").value;
    const r = await api(`/api/users/${encodeURIComponent(u.username)}/password`, "POST", {password});
    if (!r.ok) { toast(msg(r), "error"); return; }
    state.resetting = null; state.resetPassword = null;
    toast(u.username === me().user ? "Your password was changed." : `New temporary password for ${u.username}: ${password} — they choose their own at next sign-in.`);
    await open();
  }

  async function remove(u) {
    const r = await api(`/api/users/${encodeURIComponent(u.username)}`, "DELETE");
    state.deleting = null;
    if (r.status !== 204) { toast(msg(r), "error"); await open(); return; }
    toast(`${u.username} was deleted.`);
    await open();
  }

  // ------------------------------------------------------------------ customers and roles on equipment (roadmap 7.1)
  const ROLE_AR = {viewer: "مشاهد", operator: "مشغّل", engineer: "مهندس", admin: "مسؤول"};
  const roleName = (r) => window.OpcareI18n?.lang === "ar" ? ROLE_AR[r] : r[0].toUpperCase() + r.slice(1);
  const T = (x) => window.OpcareI18n?.t ? window.OpcareI18n.t(x) : x;
  function tenantAssets(tid) {
    if (customer()) return state.assets;
    const t = state.tenants.find((x) => x.tenant_id === tid);
    const roots = new Set(t?.roots || []), parent = new Map(state.assets.map((a) => [a.asset_id, a.parent_id]));
    const rootOf = (id) => { let x = id, n = 0; while (parent.get(x) && n++ < 50) x = parent.get(x); return x; };
    return state.assets.filter((a) => roots.has(rootOf(a.asset_id)));
  }
  function assetLabel(id) {
    if (id === "*") return T("All of the organization's sites");
    const a = state.assets.find((x) => x.asset_id === id);
    return a ? (window.OpcareI18n?.lang === "ar" && a.name_ar ? a.name_ar : a.name) : id;
  }
  function roleRows(rows, tid) {
    const assets = tenantAssets(tid), depth = new Map();
    const byId = new Map(assets.map((a) => [a.asset_id, a]));
    const d = (a) => { let n = 0, x = a; while (x && byId.get(x.parent_id) && n < 10) { n++; x = byId.get(x.parent_id); } return n; };
    assets.forEach((a) => depth.set(a.asset_id, d(a)));
    return h("div", {class: "role-rows"}, rows.map((r, i) => h("div", {class: "role-row"},
      h("select", {"aria-label": "Equipment", onchange: (e) => { r.asset = e.target.value; }},
        h("option", {value: "*", selected: r.asset === "*" ? true : undefined}, "All of the organization's sites"),
        assets.map((a) => h("option", {value: a.asset_id, selected: r.asset === a.asset_id ? true : undefined}, "\u00a0\u00a0".repeat(depth.get(a.asset_id)) + assetLabel(a.asset_id)))),
      h("select", {"aria-label": "Role", onchange: (e) => { r.role = e.target.value; }}, ROLE_ORDER.map((x) => h("option", {value: x, selected: r.role === x ? true : undefined}, roleName(x)))),
      rows.length > 1 ? h("button", {type: "button", class: "btn ghost", "aria-label": "Remove this role", onclick: () => { if ($("u-name")) keepDraft(); rows.splice(i, 1); render(); }}, "Remove") : null)),
      h("button", {type: "button", class: "btn", onclick: () => { if ($("u-name")) keepDraft(); rows.push({asset: "*", role: "viewer"}); render(); }}, "Add a role"));
  }
  function accessCell(u) {
    if (!u.tenant) return h("span", {class: "muted"}, "Opcare staff");
    const tname = (state.tenantList.find((t) => t.tenant_id === u.tenant) || {}).name || u.tenant;
    if (state.editingRoles === u.username) {
      return h("div", {}, roleRows(state.roleDraft, u.tenant), h("div", {class: "actions", style: "margin-top:6px"},
        h("button", {type: "button", class: "btn primary", onclick: () => saveRoles(u)}, "Save roles"), " ",
        h("button", {type: "button", class: "btn ghost", onclick: () => { state.editingRoles = null; render(); }}, "Cancel")));
    }
    const sso = u.source && u.source !== "local";
    return h("div", {}, customer() ? null : h("b", {}, tname),
      h("div", {}, (u.roles || []).map((r) => h("span", {class: "chip"}, `${roleName(r.role)} · ${assetLabel(r.asset)}`))),
      sso ? h("span", {class: "muted small", title: "The roles follow the person's groups at each sign-in"}, `Single sign-on (${u.source.split(":")[0].toUpperCase()})`)
        : h("button", {type: "button", class: "btn ghost", onclick: () => { state.editingRoles = u.username; state.roleDraft = (u.roles || []).map((r) => ({...r})); render(); }}, "Edit roles"));
  }
  async function saveRoles(u) {
    const r = await api(`/api/users/${encodeURIComponent(u.username)}/access`, "PUT", {tenant: u.tenant, roles: state.roleDraft});
    if (!r.ok) { toast(msg(r), "error"); return; }
    state.editingRoles = null;
    toast(`${u.username}: roles saved. They apply from the person's next sign-in.`);
    await open();
  }

  // -- customers (Opcare's admins)
  const blankProvider = (kind) => ({id: kind === "oidc" ? "sso" : kind, kind, name: "", enabled: true, mapping: [{group: "", asset: "*", role: "viewer"}]});
  const PROVIDER_FIELDS = {
    oidc: [["issuer", "Issuer (https://…)"], ["client_id", "Client id"], ["client_secret", "Client secret", "password"], ["groups_claim", "Groups claim (default groups)"],
      ["username_claim", "User name claim (default preferred_username)"]],
    saml: [["idp_sso_url", "IdP sign-in address"], ["idp_entity_id", "IdP entity id"], ["groups_attribute", "Groups attribute (default groups)"],
      ["idp_cert", "IdP signing certificate (PEM)", "textarea"]],
    ldap: [["url", "Server (ldaps://host:636)"], ["bind_dn", "Service account DN"], ["bind_password", "Service account password", "password"], ["user_base", "People base DN"],
      ["user_filter", "Filter, e.g. (sAMAccountName={username})"], ["groups_attribute", "Groups attribute (default memberOf)"]]};
  function tenantsPanel() {
    const e = state.editingTenant;
    return h("section", {class: "panel", "aria-labelledby": "h-tenants"},
      h("div", {class: "panel-head"}, h("h2", {id: "h-tenants"}, `Customers · ${state.tenants.length}`),
        e ? null : h("button", {type: "button", class: "btn primary", id: "add-tenant", onclick: () => {
          state.editingTenant = {isNew: true, tenant_id: "", name: "", name_ar: "", sites: [], roots: [], sso: []}; state.tenantError = null; render(); }}, "Add customer")),
      h("p", {class: "muted small"}, "Each customer sees only its own sites and equipment. Configuration (sources, rules, screens, reports) stays with Opcare's staff."),
      e ? tenantForm(e) : null,
      state.tenants.length ? state.tenants.map((t) => h("div", {class: "tenant-card", "data-tenant": t.tenant_id},
        h("h3", {}, t.name, t.name_ar ? h("span", {class: "muted", lang: "ar"}, ` · ${t.name_ar}`) : null),
        h("p", {class: "muted small"}, `Code ${t.tenant_id} · sites ${t.sites.join(", ") || "none"} · asset trees ${t.roots.map(assetLabel).join(", ") || "none"} · ${t.users} people`),
        h("p", {class: "small"}, t.sso.length ? t.sso.map((p) => h("span", {class: "chip"}, `${p.kind.toUpperCase()} · ${p.name || p.id}${p.enabled ? "" : " (off)"}`)) : h("span", {class: "muted"}, "Platform passwords only")),
        h("button", {type: "button", class: "btn", onclick: () => { state.editingTenant = JSON.parse(JSON.stringify(t)); state.tenantError = null; render(); }}, "Edit")))
        : h("p", {class: "muted"}, "No customers yet: every account is Opcare staff and sees everything."));
  }
  function tenantForm(t) {
    const check = (list, value, label) => h("label", {class: "inline"}, h("input", {type: "checkbox", checked: list.includes(value) ? true : undefined,
      onchange: (ev) => { const i = list.indexOf(value); if (ev.target.checked && i < 0) list.push(value); if (!ev.target.checked && i >= 0) list.splice(i, 1); }}), " ", label);
    return h("form", {class: "user-form", id: "tenant-form", onsubmit: saveTenant},
      h("label", {}, "Code (sign-in and links)", h("input", {id: "t-id", value: t.tenant_id, required: true, pattern: "[a-z0-9][a-z0-9\\-]{1,39}", disabled: t.isNew ? undefined : true,
        oninput: (ev) => { t.tenant_id = ev.target.value.trim().toLowerCase(); }})),
      h("label", {}, "Name", h("input", {value: t.name, required: true, oninput: (ev) => { t.name = ev.target.value; }})),
      h("label", {}, "Name in Arabic", h("input", {value: t.name_ar || "", lang: "ar", dir: "rtl", oninput: (ev) => { t.name_ar = ev.target.value; }})),
      h("div", {style: "grid-column: 1 / -1"}, h("b", {}, "Sites (their sources and tags)"), h("div", {}, state.sites.map((x) => check(t.sites, x, x)))),
      h("div", {style: "grid-column: 1 / -1"}, h("b", {}, "Asset trees"), h("div", {}, state.roots.map((x) => check(t.roots, x.asset_id, x.name)))),
      h("div", {style: "grid-column: 1 / -1"}, h("b", {}, "Single sign-on"),
        t.sso.map((p, i) => providerForm(t, p, i)),
        h("div", {class: "actions"}, ["oidc", "saml", "ldap"].map((k) => h("button", {type: "button", class: "btn", onclick: () => { t.sso.push(blankProvider(k)); render(); }},
          {oidc: "Add OpenID Connect", saml: "Add SAML 2.0", ldap: "Add LDAP / Active Directory"}[k])))),
      state.tenantError ? h("p", {class: "error", role: "alert", style: "grid-column: 1 / -1"}, state.tenantError) : null,
      h("div", {class: "actions", style: "grid-column: 1 / -1"}, h("button", {type: "submit", class: "btn primary", id: "t-save"}, "Save customer"),
        h("button", {type: "button", class: "btn ghost", onclick: () => { state.editingTenant = null; render(); }}, "Cancel")));
  }
  function providerForm(t, p, i) {
    const field = ([k, label, type]) => h("label", {class: type === "textarea" ? "wide" : ""}, label,
      type === "textarea" ? h("textarea", {oninput: (ev) => { p[k] = ev.target.value; }}, p[k] || "")
        : h("input", {type: type || "text", value: type === "password" ? "" : (p[k] || ""), placeholder: type === "password" && p.has_secret ? "stored: leave empty to keep" : undefined,
          autocomplete: "off", oninput: (ev) => { p[k] = ev.target.value; }}));
    const mapText = (p.mapping || []).map((m) => `${m.group}, ${m.asset}, ${m.role}`).join("\n");
    return h("div", {class: "sso-provider"},
      h("b", {class: "wide"}, {oidc: "OpenID Connect", saml: "SAML 2.0", ldap: "LDAP / Active Directory"}[p.kind]),
      h("label", {}, "Id", h("input", {value: p.id, oninput: (ev) => { p.id = ev.target.value.trim().toLowerCase(); }})),
      h("label", {}, "Button text", h("input", {value: p.name || "", oninput: (ev) => { p.name = ev.target.value; }})),
      PROVIDER_FIELDS[p.kind].map(field),
      p.kind === "ldap" ? h("label", {class: "inline"}, h("input", {type: "checkbox", checked: p.start_tls ? true : undefined, onchange: (ev) => { p.start_tls = ev.target.checked; }}), " StartTLS (with ldap://)") : null,
      h("label", {class: "wide"}, "Groups to roles: one per line, group, asset id or *, role",
        h("textarea", {oninput: (ev) => { p.mapping = ev.target.value.split("\n").map((l) => l.split(",").map((x) => x.trim())).filter((x) => x[0])
          .map(([group, asset, role]) => ({group, asset: asset || "*", role: role || "viewer"})); }}, mapText)),
      h("div", {class: "actions wide"},
        h("label", {class: "inline"}, h("input", {type: "checkbox", checked: p.enabled ? true : undefined, onchange: (ev) => { p.enabled = ev.target.checked; }}), " Enabled"),
        h("button", {type: "button", class: "btn danger-ghost", onclick: () => { t.sso.splice(i, 1); render(); }}, "Remove")));
  }
  async function saveTenant(ev) {
    ev.preventDefault();
    const t = state.editingTenant;
    const r = await api(`/api/tenants/${encodeURIComponent(t.tenant_id)}`, "PUT", {name: t.name, name_ar: t.name_ar, sites: t.sites, roots: t.roots,
      sso: t.sso.map(({has_secret, ...p}) => p)});
    if (!r.ok) { state.tenantError = msg(r); render(); return; }
    state.editingTenant = null; state.tenantError = null;
    toast(`${r.data.name} saved.`);
    await open();
  }

  // ------------------------------------------------------------------ audit log
  function auditPanel() {
    const rows = state.audit.slice(0, 100).map((a) => h("tr", {},
      h("td", {}, fmt(a.ts)), h("td", {}, a.user), h("td", {}, ACTION_TEXT[a.action] || a.action), h("td", {}, a.target), h("td", {class: "muted"}, a.detail || "")));
    return h("section", {class: "panel", "aria-labelledby": "h-audit"},
      h("div", {class: "panel-head"}, h("h2", {id: "h-audit"}, "Audit log"),
        h("span", {class: "muted small"}, "Sign-ins, user changes and configuration changes. Passwords are never recorded.")),
      h("div", {class: "table-wrap"}, h("table", {class: "grid audit", id: "audit-table"},
        h("thead", {}, h("tr", {}, ["When", "Who", "What", "On", "Details"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, rows.length ? rows : h("tr", {}, h("td", {colspan: 5, class: "muted"}, "Nothing recorded yet."))))));
  }

  // ------------------------------------------------------------------ history retention (roadmap 1.3)
  // ------------------------------------------------------------------ licence (roadmap 7.2)
  const STATE_TEXT = {ok: "Licensed", warning: "Attention", grace: "Beyond the licence: grace period", restricted: "Restricted"};
  const TIER_TEXT = {"1k": "1,000 tags", "5k": "5,000 tags", "20k": "20,000 tags", "100k": "100,000 tags", unlimited: "unlimited tags"};
  function licencePanel() {
    const L = state.licence, lic = L.licence;
    const day = (ms) => ms ? new Date(ms).toISOString().slice(0, 10) : "—";
    return h("section", {class: "panel licence-panel", "aria-labelledby": "h-licence", "data-state": L.state},
      h("div", {class: "panel-head"}, h("h2", {id: "h-licence"}, "Licence"),
        h("a", {class: "btn ghost small", href: "#partners", id: "to-partners"}, "Partners and licence requests"),
        h("span", {class: `licence-state ${L.state}`, id: "licence-state"}, L.evaluation ? "Evaluation" : STATE_TEXT[L.state])),
      L.development ? h("p", {class: "error"}, "Development licence — not for customer use.") : null,
      h("dl", {class: "licence-facts"},
        h("dt", {}, "Customer"), h("dd", {}, lic.customer),
        h("dt", {}, "Licence"), h("dd", {}, lic.licence_id),
        h("dt", {}, "Validity"), h("dd", {}, `${lic.valid_from} to ${lic.valid_until}`, L.days_to_end >= 0 ? h("span", {class: "muted"}, ` · ${L.days_to_end} days left`) : null),
        h("dt", {}, "This installation"), h("dd", {}, h("code", {id: "installation-id"}, L.installation_id)),
        L.renewal.url ? [h("dt", {}, "Online renewal"), h("dd", {}, L.renewal.error ? h("span", {class: "error"}, L.renewal.error)
          : L.renewal.last_ok ? `last checked ${day(L.renewal.last_ok)}: ${L.renewal.last_result || "ok"}` : "not checked yet")] : null),
      L.problems.length ? h("ul", {class: "licence-problems"}, L.problems.map((p) => h("li", {},
        p.text, ". ", h("b", {}, p.days_left > 0 ? `${p.days_left} days of grace left` : "Grace over: new sources and unlicensed add-ons are locked")))) : null,
      L.notes.length ? h("ul", {class: "licence-notes"}, L.notes.map((n) => h("li", {}, n))) : null,
      h("table", {class: "users"}, h("caption", {class: "sr-only"}, "Sites and their tag tiers"),
        h("thead", {}, h("tr", {}, ["Site", "Tags", "Tier", "Use of the tier"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, L.sites.length ? L.sites.map((r) => h("tr", {"data-site": r.site},
          h("td", {}, r.site), h("td", {}, r.tags.toLocaleString("en")), h("td", {}, r.tier ? TIER_TEXT[r.tier] : h("span", {class: "error"}, "not licensed")),
          h("td", {}, r.share == null ? (r.tier ? "—" : "") : h("div", {class: "usebar", title: `${Math.round(r.share * 100)} %`},
            h("span", {style: `width:${Math.min(100, Math.round(r.share * 100))}%`, class: r.share > 1 ? "over" : r.share >= 0.9 ? "near" : ""}),
            h("b", {}, `${Math.round(r.share * 100)} %`)))))
          : h("tr", {}, h("td", {colspan: 4, class: "muted"}, "No sources yet.")))),
      h("p", {class: "small"}, h("b", {}, "Add-ons: "), Object.entries(L.add_ons).map(([k, a]) => h("span", {class: `chip ${a.licensed ? "" : "off"}`, "data-addon": k},
        `${a.name}${a.licensed ? "" : " · not licensed"}`))),
      h("div", {class: "actions"},
        h("label", {class: "btn primary"}, "Install a licence file", h("input", {type: "file", id: "licence-file", accept: ".opcare-licence,.json", hidden: true, onchange: installLicence})),
        L.renewal.url ? h("button", {type: "button", class: "btn", id: "licence-renew", onclick: renewLicence}, "Check for a renewal now") : null),
      h("p", {class: "muted small"}, "Data collection, viewing, alarms and control never stop because of the licence. Beyond it, everything works for the grace period; "
        + "then new sources lock until a licence covers the installation. Give Opcare the installation id above to have a licence bound to this installation."));
  }
  async function installLicence(ev) {
    const f = ev.target.files[0];
    if (!f) return;
    let doc;
    try { doc = JSON.parse(await f.text()); } catch (e) { toast("This is not an Opcare licence file.", "error"); return; }
    const r = await api("/api/licence", "PUT", doc);
    if (!r.ok) { toast(msg(r), "error"); return; }
    toast(`Licence ${r.data.licence.licence_id} installed for ${r.data.licence.customer}, until ${r.data.licence.valid_until}.`);
    window.opcareLicenceRefresh?.();
    await open();
  }
  async function renewLicence() {
    const r = await api("/api/licence/renew", "POST");
    if (!r.ok) { toast(msg(r), "error"); await open(); return; }
    const res = r.data.renewal.last_result || "checked";
    toast(res[0].toUpperCase() + res.slice(1) + ".");
    await open();
  }

  function historyPanel() {
    const hs = state.history;
    const field = (id, label, help) => h("label", {class: "field"}, h("span", {}, label),
      h("input", {type: "number", id, min: 0, max: 36500, step: 1, value: hs[id.slice(3)], "aria-describedby": `${id}-help`}),
      h("span", {class: "muted small", id: `${id}-help`}, help));
    return h("section", {class: "panel", "aria-labelledby": "h-history"},
      h("div", {class: "panel-head"}, h("h2", {id: "h-history"}, "History retention"),
        h("span", {class: "muted small"}, `How long history is kept, in days (0: keep everything). Days are counted in ${hs.timezone}.${hs.timescale ? " Raw values are removed by TimescaleDB, a day at a time." : ""}`)),
      h("form", {id: "history-form", onsubmit: saveHistory},
        h("div", {class: "form-grid"},
          field("hs-raw_days", "Raw values", "Every stored value: trends and exports at full detail."),
          field("hs-hourly_days", "Hourly summaries", "Average, min, max, first, last per hour: trends over months."),
          field("hs-daily_days", "Daily summaries", "Per local day: trends over years, daily and monthly reports.")),
        h("div", {class: "row-end"}, h("button", {type: "submit", class: "btn primary", id: "save-history"}, "Save retention"))),
      state.historyError ? h("div", {class: "error", role: "alert", id: "history-error"}, state.historyError) : null);
  }
  async function saveHistory(ev) {
    ev.preventDefault();
    const doc = {};
    for (const k of ["raw_days", "hourly_days", "daily_days"]) doc[k] = Number($(`hs-${k}`).value || 0);
    const r = await api("/api/history-settings", "PUT", doc);
    if (!r.ok) { state.historyError = msg(r); render(); return; }
    state.historyError = null; state.history = r.data;
    const gone = Object.values(r.data.deleted || {}).reduce((a, b) => a + b, 0);
    toast(`History retention saved${gone ? `; ${gone.toLocaleString(window.OpcareI18n?.locale)} old row(s) removed` : ""}.`);
    render();
  }

  window.OpcareAdmin = {open};
})();
