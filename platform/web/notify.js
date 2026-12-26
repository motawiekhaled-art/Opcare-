/* Opcare DAQ – Alarms › Notify (roadmap step 2.2). Who is on call now and the escalations in progress; every message
   sent with its delay and delivery status; and, for engineers, the people, on-call rotas, escalation policies and the
   channels (SMS, WhatsApp, e-mail, webhook; admins change these). Plain JavaScript, no build step. */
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
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const pick = (o, k) => (window.OpcareI18n ? window.OpcareI18n.pick(o, k) : o[k]) || o[k] || "";     // the _ar version in Arabic
  const L_ar = () => !!window.OpcareI18n?.rtl;
  const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
  const DAY_TEXT = {mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun"};
  const PRIO = ["critical", "high", "medium", "low"];
  const CH_TEXT = {whatsapp: "WhatsApp", sms: "SMS", email: "E-mail", webhook: "Webhook", push: "App", "-": "—"};
  const STATUS_TEXT = {queued: "Queued", retrying: "Retrying", sent: "Sent", delivered: "Delivered", read: "Read", grouped: "Sent in a group",
    failed: "Failed", undelivered: "Not delivered", cancelled: "Not needed (acknowledged)"};
  const KIND_TEXT = {alert: "Alarm", escalation: "Escalation", repeat: "Reminder", ack: "Acknowledged note", test: "Test"};
  const fmtTime = (iso) => iso ? new Date(iso).toLocaleString(window.OpcareI18n?.locale, {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit"}) : "";
  const hhmm = (iso) => iso ? new Date(iso).toLocaleString(window.OpcareI18n?.locale, {weekday: "short", hour: "2-digit", minute: "2-digit"}) : "";
  const field = (label, input, help) => h("label", {class: "field"}, h("span", {}, label), input, help ? h("span", {class: "muted small"}, help) : null);
  const enc = encodeURIComponent;

  const st = {sub: "oncall", root: null, sum: null, log: null, hours: 24, people: [], rotas: [], policies: [], channels: null, settings: null,
    form: null, error: null, testing: null};

  async function open(root) {
    st.root = root;
    if (!can("engineer") && !["oncall", "delivery"].includes(st.sub)) st.sub = "oncall";
    await load();
    render();
  }
  async function load() {
    if (st.sub === "oncall") { const r = await api("/api/notify"); st.sum = r.ok ? r.data : null; }
    if (st.sub === "delivery") { const r = await api(`/api/notify/log?hours=${st.hours}&limit=1000`); st.log = r.ok ? r.data : []; }
    if (["people", "rotas", "policies"].includes(st.sub) || (st.sub === "channels")) {
      const [p, r, q] = await Promise.all([api("/api/notify/people"), api("/api/notify/rotas"), api("/api/notify/policies")]);
      st.people = p.ok ? p.data.people : []; st.rotas = r.ok ? r.data.rotas : []; st.policies = q.ok ? q.data.policies : [];
    }
    if (st.sub === "channels") {
      const [c, s] = await Promise.all([api("/api/notify/channels"), api("/api/notify/settings")]);
      st.channels = c.ok ? c.data : null; st.settings = s.ok ? s.data : {};
    }
  }
  function tabs() {
    const t = (id, label) => h("button", {type: "button", id: `notify-tab-${id}`, class: `chip-tab${st.sub === id ? " on" : ""}`, "aria-pressed": String(st.sub === id),
      onclick: async () => { st.sub = id; st.form = null; st.error = null; await load(); render(); }}, label);
    return h("div", {class: "notify-tabs", role: "toolbar", "aria-label": "Notifications"}, t("oncall", "On call"), t("delivery", "Delivery"),
      can("engineer") ? [t("people", "People"), t("rotas", "Rotas"), t("policies", "Policies"), t("channels", "Channels")] : null);
  }
  function render() {
    if (!st.root) return;
    const body = {oncall: onCallView, delivery: deliveryView, people: peopleView, rotas: rotasView, policies: policiesView, channels: channelsView}[st.sub]();
    st.root.replaceChildren(tabs(), body);
  }

  // ------------------------------------------------------------------ on call, open escalations
  function onCallView() {
    const s = st.sum;
    if (!s) return h("p", {class: "muted"}, "Notifications are not available.");
    const notSet = Object.entries(s.channels).filter(([, on]) => !on).map(([c]) => CH_TEXT[c]);
    return h("section", {class: "panel", id: "notify-oncall"},
      // the set-up warnings are for those who can act on them (the staff session: operators read them as an alarm)
      notSet.length === Object.keys(s.channels).length && can("engineer") ? h("div", {class: "flood", role: "status"}, "No channel is set up yet: nobody will be told about alarms. An admin sets up SMS, WhatsApp or e-mail under Channels.") : null,
      !s.public_url && notSet.length < Object.keys(s.channels).length && can("engineer") ? h("p", {class: "muted small"}, "Messages carry no acknowledge link until an admin gives the platform's public address under Channels.") : null,
      h("h2", {}, "On call now"),
      s.on_call.length ? h("div", {class: "oncall-grid"}, s.on_call.map((r) => h("div", {class: "oncall-card", "data-rota": r.rota_id},
        h("div", {class: "akpi-label"}, h("span", {translate: "no"}, pick(r, "name")), r.override ? h("span", {class: "chip"}, "cover") : null),
        r.people.length ? h("b", {translate: "no"}, r.people.map((p) => pick(p, "name")).join(L_ar() ? "، " : ", ")) : h("b", {}, "Nobody"),
        h("span", {class: "muted small"}, r.until ? `until ${hhmm(r.until)}` : "")))) : h("p", {class: "muted"}, "No rotas yet."),
      h("h2", {}, `Escalations in progress · ${s.open.length}`),
      s.open.length ? h("div", {class: "table-wrap"}, h("table", {class: "grid", id: "notify-open"},
        h("thead", {}, h("tr", {}, ["Alarm", "Policy", "Step", "Told", "Next escalation"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, s.open.map((p) => h("tr", {"data-page": p.page_id},
          h("td", {}, h("span", {class: `prio p-${p.alarm.priority}`}, p.alarm.priority), " ", h("span", {translate: "no"}, window.OpcareI18n?.pick(p.alarm, "message") || p.alarm.message)),
          h("td", {translate: "no"}, pick(p, "policy_name")), h("td", {class: "num"}, String(p.step + 1)),
          h("td", {class: "small", translate: "no"}, p.paged.map((x) => pick(x, "name")).join(L_ar() ? "، " : ", ") || "—"),
          h("td", {class: "small"}, p.next ? hhmm(p.next) : "none (last step)")))))) : h("p", {class: "muted"}, "None: every notified alarm has been acknowledged."),
      h("p", {class: "muted small"}, `Messages sent ${s.sent} · in groups ${s.grouped} · failed ${s.failed} · waiting ${s.queued}`));
  }

  // ------------------------------------------------------------------ delivery log
  function deliveryView() {
    const rows = st.log || [];
    const sent = rows.filter((m) => ["sent", "delivered", "read"].includes(m.status) && m.latency_ms !== null);
    const slow = sent.length ? Math.max(...sent.map((m) => m.latency_ms)) : null;
    return h("section", {class: "panel"},
      h("div", {class: "alarm-filters"}, h("label", {class: "field inline"}, h("span", {}, "Last"),
        h("select", {id: "notify-hours", onchange: async (e) => { st.hours = Number(e.target.value); await load(); render(); }},
          [[1, "hour"], [24, "24 hours"], [168, "7 days"], [720, "30 days"]].map(([v, t]) => h("option", {value: v, selected: st.hours === v ? true : undefined}, t)))),
        h("span", {class: "muted small"}, `${rows.length} messages; ${rows.filter((m) => ["failed", "undelivered"].includes(m.status)).length} failed`,
          slow !== null ? `; slowest ${(slow / 1000).toFixed(1)} s from alarm to provider` : "")),
      h("div", {class: "table-wrap"}, h("table", {class: "grid", id: "notify-log"},
        h("thead", {}, h("tr", {}, ["Time", "What", "To", "Channel", "Status", "Delay", "Message"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, rows.map((m) => h("tr", {class: `nlog s-${m.status}`, "data-msg": m.id},
          h("td", {class: "small"}, fmtTime(m.ts)), h("td", {}, KIND_TEXT[m.kind] || m.kind),
          h("td", {}, m.person || "—", h("div", {class: "muted small mono"}, m.address)),
          h("td", {}, CH_TEXT[m.channel] || m.channel),
          h("td", {}, h("span", {class: `nstatus s-${m.status}`}, STATUS_TEXT[m.status] || m.status), m.attempts > 1 ? h("span", {class: "muted small"}, ` · ${m.attempts} tries`) : null,
            m.error ? h("div", {class: "muted small"}, m.error) : null),
          h("td", {class: "num"}, m.latency_ms !== null && m.latency_ms !== undefined ? `${(m.latency_ms / 1000).toFixed(1)} s` : ""),
          h("td", {class: "small", translate: "no"}, (m.text || "").slice(0, 160))))))));
  }

  // ------------------------------------------------------------------ people
  const name = (id) => st.people.find((p) => p.person_id === id)?.name || id;
  function peopleView() {
    return h("section", {class: "panel"},
      h("div", {class: "panel-head"}, h("h2", {}, `People · ${st.people.length}`),
        h("button", {type: "button", class: "btn primary", id: "person-new", onclick: () => { st.form = {mode: "add", person_id: "", name: "", phone: "", whatsapp: "", same: true, email: "", language: "en", username: "", role: "", enabled: true}; st.error = null; render(); $("person-name")?.focus(); }}, "Add person")),
      st.form ? personForm(st.form) : null,
      h("div", {class: "table-wrap"}, h("table", {class: "grid", id: "people-table"},
        h("thead", {}, h("tr", {}, ["Name", "Role", "Mobile", "WhatsApp", "E-mail", "Language", "Test", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, st.people.map((p) => h("tr", {"data-person": p.person_id, class: p.enabled ? "" : "muted"},
          h("td", {translate: "no"}, h("b", {}, p.name), h("div", {class: "muted small mono"}, p.person_id, p.username ? ` · user ${p.username}` : "")),
          h("td", {class: "small"}, p.role || ""), h("td", {class: "mono small"}, p.phone || ""), h("td", {class: "mono small"}, p.whatsapp || ""),
          h("td", {class: "small"}, p.email || ""), h("td", {}, p.language === "ar" ? "العربية" : "English"),
          h("td", {class: "actions-cell"}, ["whatsapp", "sms", "email"].filter((c) => ({whatsapp: p.whatsapp, sms: p.phone, email: p.email})[c]).map((c) =>
            h("button", {type: "button", class: "btn ghost small", "data-test": `${p.person_id}/${c}`, disabled: st.testing ? true : undefined, onclick: () => testSend(p, c)}, CH_TEXT[c]))),
          h("td", {}, h("button", {type: "button", class: "btn ghost small", "data-edit-person": p.person_id,
            onclick: () => { st.form = {mode: "edit", ...p, phone: p.phone || "", whatsapp: p.whatsapp || "", email: p.email || "", username: p.username || "", role: p.role || "", same: !!p.phone && p.whatsapp === p.phone}; st.error = null; render(); }}, "Edit"))))))));
  }
  async function testSend(p, c) {
    st.testing = `${p.person_id}/${c}`; render();
    const r = await api("/api/notify/test", "POST", {person: p.person_id, channel: c});
    st.testing = null; render();
    if (!r.ok) { toast(msg(r), "error"); return; }
    if (r.data.status === "sent") toast(`Test ${CH_TEXT[c]} to ${p.name} accepted by the provider in ${(r.data.latency_ms / 1000).toFixed(1)} s.`);
    else toast(`Test ${CH_TEXT[c]} to ${p.name} failed: ${r.data.error}`, "error");
  }
  function personForm(f) {
    const inp = (id, key, attrs = {}) => h("input", {id, value: f[key] ?? "", ...attrs, oninput: (e) => { f[key] = e.target.value; if (key === "phone" && f.same) f.whatsapp = e.target.value; }});
    return h("form", {class: "asset-form", id: "person-form", onsubmit: async (e) => {
      e.preventDefault();
      const doc = {person_id: f.person_id || slug(f.name), name: f.name, role: f.role, phone: f.phone, whatsapp: f.same ? f.phone : f.whatsapp, email: f.email,
        language: f.language, username: f.username, enabled: f.enabled, name_ar: f.name_ar || null};
      const r = f.mode === "add" ? await api("/api/notify/people", "POST", doc) : await api(`/api/notify/people/${enc(f.person_id)}`, "PUT", doc);
      if (!r.ok) { st.error = msg(r); render(); return; }
      toast(`${r.data.name} saved.`); st.form = null; await load(); render(); }},
      h("h2", {}, f.mode === "add" ? "Add person" : `Edit ${f.name}`),
      h("div", {class: "form-grid"},
        field("Name", inp("person-name", "name", {required: true, placeholder: "Omar Hassan"})),
        field("Name in Arabic", inp("person-name-ar", "name_ar", {dir: "rtl", placeholder: "عمر حسن"})),
        field("Role", inp("person-role", "role", {placeholder: "Gate guard"})),
        field("Language of messages", h("select", {id: "person-language", onchange: (e) => { f.language = e.target.value; }},
          h("option", {value: "en", selected: f.language === "en" ? true : undefined}, "English"), h("option", {value: "ar", selected: f.language === "ar" ? true : undefined}, "العربية")))),
      h("div", {class: "form-grid"},
        field("Mobile", inp("person-phone", "phone", {placeholder: "+201001234567", inputmode: "tel"}), "International format, with +20"),
        h("div", {class: "field"}, h("span", {}, "WhatsApp"),
          h("label", {class: "check"}, h("input", {type: "checkbox", id: "person-same", checked: f.same ? true : undefined, onchange: (e) => { f.same = e.target.checked; render(); }}), " Same number as mobile"),
          f.same ? null : inp("person-whatsapp", "whatsapp", {placeholder: "+201001234567", inputmode: "tel"})),
        field("E-mail", inp("person-email", "email", {type: "email", placeholder: "omar@example.com"}))),
      h("div", {class: "form-grid"},
        field("Platform user (optional)", inp("person-username", "username", {placeholder: "omar.h"}), "Acknowledgements from links are recorded as this user"),
        h("label", {class: "check"}, h("input", {type: "checkbox", id: "person-enabled", checked: f.enabled ? true : undefined, onchange: (e) => { f.enabled = e.target.checked; }}), " Receives notifications")),
      st.error ? h("div", {class: "error", role: "alert", id: "notify-error"}, st.error) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel"),
        f.mode === "edit" ? h("button", {type: "button", class: "btn danger-ghost", id: "person-delete", onclick: () => del("people", f.person_id)}, "Delete") : null,
        h("button", {type: "submit", class: "btn primary", id: "person-save"}, "Save")));
  }
  const slug = (s) => (s || "").toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || `p-${Date.now()}`;
  async function del(coll, id) {
    const r = await api(`/api/notify/${coll}/${enc(id)}`, "DELETE");
    if (!r.ok) { st.error = msg(r); render(); return; }
    toast(`${id} deleted.`); st.form = null; await load(); render();
  }
  const peoplePicker = (selected, onchange, id) => h("div", {class: "people-pick", id},
    st.people.map((p) => h("label", {class: "check"}, h("input", {type: "checkbox", value: p.person_id, checked: selected.includes(p.person_id) ? true : undefined,
      onchange: (e) => onchange(e.target.checked ? [...selected, p.person_id] : selected.filter((x) => x !== p.person_id))}), ` ${p.name}`)));

  // ------------------------------------------------------------------ rotas
  function rotasView() {
    return h("section", {class: "panel"},
      h("div", {class: "panel-head"}, h("h2", {}, `On-call rotas · ${st.rotas.length}`),
        h("button", {type: "button", class: "btn primary", id: "rota-new", disabled: st.people.length ? undefined : true,
          onclick: () => { st.form = {mode: "add", rota_id: "", name: "", rmode: "weekly", shifts: [{name: "Day", days: [...DAYS], from: "08:00", to: "20:00", people: []}],
            members: [], start: new Date().toISOString().slice(0, 10), handover: "08:00", length_days: 7, overrides: [], fallback: []}; st.error = null; render(); }}, "New rota")),
      st.people.length ? null : h("p", {class: "muted"}, "Add the people first."),
      st.form ? rotaForm(st.form) : null,
      h("div", {class: "table-wrap"}, h("table", {class: "grid", id: "rota-table"},
        h("thead", {}, h("tr", {}, ["Rota", "How", "On call now", "Until", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, st.rotas.map((r) => h("tr", {"data-rota": r.rota_id},
          h("td", {translate: "no"}, h("b", {}, r.name), h("div", {class: "muted small mono"}, r.rota_id)),
          h("td", {class: "small"}, r.mode === "weekly" ? r.shifts.map((s) => `${s.name ? s.name + ": " : ""}${s.days.length === 7 ? "every day" : s.days.map((d) => DAY_TEXT[d]).join(" ")} ${s.from}–${s.to} ${s.people.map(name).join(", ")}`).join(" · ")
            : `${r.members.map(name).join(" → ")}, ${r.length_days} day(s) each, handover ${r.handover}`),
          h("td", {}, r.on_call.map(name).join(", ") || "Nobody"), h("td", {class: "small"}, r.until ? hhmm(r.until) : ""),
          h("td", {}, h("button", {type: "button", class: "btn ghost small", "data-edit-rota": r.rota_id, onclick: () => {
            st.form = {mode: "edit", ...JSON.parse(JSON.stringify(r)), rmode: r.mode, shifts: r.shifts || [], members: r.members || [], start: r.start || new Date().toISOString().slice(0, 10),
              handover: r.handover || "08:00", length_days: r.length_days || 7}; st.error = null; render(); }}, "Edit"))))))));
  }
  function rotaForm(f) {
    const shiftRow = (s, i) => h("div", {class: "shift-row", "data-shift": i},
      h("input", {class: "shift-name", value: s.name || "", placeholder: "Day", "aria-label": "Shift name", oninput: (e) => { s.name = e.target.value; }}),
      h("div", {class: "days"}, DAYS.map((d) => h("label", {class: "check"}, h("input", {type: "checkbox", checked: s.days.includes(d) ? true : undefined,
        onchange: (e) => { s.days = e.target.checked ? [...s.days, d] : s.days.filter((x) => x !== d); }}), DAY_TEXT[d]))),
      h("input", {type: "time", value: s.from, "aria-label": "From", class: "shift-from", oninput: (e) => { s.from = e.target.value; }}),
      h("input", {type: "time", value: s.to, "aria-label": "To", class: "shift-to", oninput: (e) => { s.to = e.target.value; }}),
      peoplePicker(s.people, (v) => { s.people = v; render(); }, `shift-people-${i}`),
      h("button", {type: "button", class: "btn ghost small", onclick: () => { f.shifts.splice(i, 1); render(); }}, "Remove"));
    return h("form", {class: "asset-form", id: "rota-form", onsubmit: async (e) => {
      e.preventDefault();
      const doc = {rota_id: f.rota_id || slug(f.name), name: f.name, name_ar: f.name_ar || null, mode: f.rmode, fallback: f.fallback,
        overrides: f.overrides.filter((o) => o.from && o.to).map((o) => ({...o, from: new Date(o.from).toISOString(), to: new Date(o.to).toISOString()})),
        ...(f.rmode === "weekly" ? {shifts: f.shifts} : {members: f.members, start: f.start, handover: f.handover, length_days: Number(f.length_days)})};
      const r = f.mode === "add" ? await api("/api/notify/rotas", "POST", doc) : await api(`/api/notify/rotas/${enc(f.rota_id)}`, "PUT", doc);
      if (!r.ok) { st.error = msg(r); render(); return; }
      toast(`${r.data.name} saved.`); st.form = null; await load(); render(); }},
      h("h2", {}, f.mode === "add" ? "New rota" : `Edit ${f.name}`),
      h("div", {class: "form-grid"},
        field("Name", h("input", {id: "rota-name", required: true, value: f.name, placeholder: "Gate guards", oninput: (e) => { f.name = e.target.value; }})),
        field("Name in Arabic", h("input", {id: "rota-name-ar", dir: "rtl", value: f.name_ar || "", placeholder: "أفراد البوابات", oninput: (e) => { f.name_ar = e.target.value; }})),
        field("Kind", h("select", {id: "rota-mode", onchange: (e) => { f.rmode = e.target.value; render(); }},
          h("option", {value: "weekly", selected: f.rmode === "weekly" ? true : undefined}, "Shifts (each week)"),
          h("option", {value: "rotation", selected: f.rmode === "rotation" ? true : undefined}, "Rotation (one person, then the next)")))),
      f.rmode === "weekly" ? h("div", {}, h("h3", {}, "Shifts"), h("p", {class: "muted small"}, "A shift that ends earlier than it starts runs past midnight (20:00–08:00)."),
        f.shifts.map(shiftRow), h("button", {type: "button", class: "btn ghost", id: "shift-add", onclick: () => { f.shifts.push({name: "", days: [...DAYS], from: "20:00", to: "08:00", people: []}); render(); }}, "Add shift"))
        : h("div", {},
          h("h3", {}, "Members, in order"), peoplePicker(f.members, (v) => { f.members = v; render(); }, "rota-members"),
          h("p", {class: "muted small"}, f.members.length ? f.members.map(name).join(" → ") : ""),
          h("div", {class: "form-grid"},
            field("First handover", h("input", {type: "date", id: "rota-start", value: f.start, oninput: (e) => { f.start = e.target.value; }})),
            field("Handover time", h("input", {type: "time", id: "rota-handover", value: f.handover, oninput: (e) => { f.handover = e.target.value; }})),
            field("Days each", h("input", {type: "number", min: 1, max: 28, id: "rota-length", value: f.length_days, oninput: (e) => { f.length_days = e.target.value; }})))),
      h("h3", {}, "Cover"), h("p", {class: "muted small"}, "Someone else on call for a while (leave, sickness)."),
      f.overrides.map((o, i) => h("div", {class: "form-grid"},
        field("From", h("input", {type: "datetime-local", value: (o.from || "").slice(0, 16), oninput: (e) => { o.from = e.target.value; }})),
        field("To", h("input", {type: "datetime-local", value: (o.to || "").slice(0, 16), oninput: (e) => { o.to = e.target.value; }})),
        h("div", {class: "field"}, h("span", {}, "Who"), peoplePicker(o.people || [], (v) => { o.people = v; render(); }, `cover-${i}`)),
        h("button", {type: "button", class: "btn ghost small", onclick: () => { f.overrides.splice(i, 1); render(); }}, "Remove"))),
      h("button", {type: "button", class: "btn ghost", id: "cover-add", onclick: () => { f.overrides.push({from: "", to: "", people: [], note: ""}); render(); }}, "Add cover"),
      h("h3", {}, "When nobody is on shift"), peoplePicker(f.fallback || [], (v) => { f.fallback = v; render(); }, "rota-fallback"),
      st.error ? h("div", {class: "error", role: "alert", id: "notify-error"}, st.error) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel"),
        f.mode === "edit" ? h("button", {type: "button", class: "btn danger-ghost", id: "rota-delete", onclick: () => del("rotas", f.rota_id)}, "Delete") : null,
        h("button", {type: "submit", class: "btn primary", id: "rota-save"}, "Save rota")));
  }

  // ------------------------------------------------------------------ policies
  const targetText = (t) => t.rota ? `on call: ${st.rotas.find((r) => r.rota_id === t.rota)?.name || t.rota}` : t.person ? name(t.person) : "webhook";
  function policiesView() {
    return h("section", {class: "panel"},
      h("div", {class: "panel-head"}, h("h2", {}, `Escalation policies · ${st.policies.length}`),
        h("button", {type: "button", class: "btn primary", id: "policy-new", disabled: st.people.length ? undefined : true, onclick: () => {
          st.form = {mode: "add", policy_id: "", name: "", enabled: true, match: {priorities: ["critical", "high"], areas: [], rules: [], assets: []},
            steps: [{after_min: 0, targets: [], channels: ["whatsapp", "sms"]}], repeat_min: 0, stop_when_cleared: false, notify_ack: true}; st.error = null; render(); }}, "New policy")),
      st.form ? policyForm(st.form) : null,
      h("div", {class: "table-wrap"}, h("table", {class: "grid", id: "policy-table"},
        h("thead", {}, h("tr", {}, ["Policy", "For", "Steps", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, st.policies.map((p) => h("tr", {"data-policy": p.policy_id, class: p.enabled ? "" : "muted"},
          h("td", {translate: "no"}, h("b", {}, p.name), h("div", {class: "muted small mono"}, p.policy_id, p.enabled ? "" : " · off")),
          h("td", {class: "small"}, [p.match.priorities.length ? p.match.priorities.join(", ") : "every priority", p.match.areas.length ? `areas ${p.match.areas.join(", ")}` : "",
            p.match.rules.length ? `rules ${p.match.rules.join(", ")}` : ""].filter(Boolean).join(" · ")),
          h("td", {class: "small"}, h("ol", {class: "steps"}, p.steps.map((s) => h("li", {}, `${s.after_min ? `after ${s.after_min} min` : "at once"}: ${s.targets.map(targetText).join(", ")}${s.channels.length ? ` by ${s.channels.map((c) => CH_TEXT[c]).join(" + ")}` : ""}`)),
            p.repeat_min ? h("li", {class: "muted"}, `then every ${p.repeat_min} min until acknowledged`) : null)),
          h("td", {}, h("button", {type: "button", class: "btn ghost small", "data-edit-policy": p.policy_id, onclick: () => { st.form = {mode: "edit", ...JSON.parse(JSON.stringify(p))}; st.error = null; render(); }}, "Edit"))))))));
  }
  function policyForm(f) {
    const list = (key, placeholder, id) => h("input", {id, value: f.match[key].join(", "), placeholder, oninput: (e) => { f.match[key] = e.target.value.split(",").map((x) => x.trim()).filter(Boolean); }});
    const options = [...st.rotas.map((r) => ({key: `rota:${r.rota_id}`, text: `On call: ${r.name}`})), ...st.people.map((p) => ({key: `person:${p.person_id}`, text: p.name})), {key: "webhook:1", text: "Webhook"}];
    const tkey = (t) => t.rota ? `rota:${t.rota}` : t.person ? `person:${t.person}` : "webhook:1";
    const stepRow = (s, i) => h("div", {class: "step-row", "data-step": i},
      h("label", {class: "field"}, h("span", {}, i === 0 ? "Start after (min)" : "If not acknowledged after (min)"),
        h("input", {type: "number", min: 0, step: "any", class: "step-after", value: s.after_min, oninput: (e) => { s.after_min = Number(e.target.value); }})),
      h("div", {class: "field"}, h("span", {}, "Tell"), h("div", {class: "people-pick"}, options.map((o) => h("label", {class: "check"},
        h("input", {type: "checkbox", value: o.key, checked: s.targets.map(tkey).includes(o.key) ? true : undefined, onchange: (e) => {
          const [k, v] = o.key.split(":"); const t = k === "webhook" ? {webhook: true} : {[k]: v};
          s.targets = e.target.checked ? [...s.targets, t] : s.targets.filter((x) => tkey(x) !== o.key); }}), ` ${o.text}`)))),
      h("div", {class: "field"}, h("span", {}, "By"), h("div", {class: "days"}, ["whatsapp", "sms", "email", "push"].map((c) => h("label", {class: "check"},
        h("input", {type: "checkbox", checked: s.channels.includes(c) ? true : undefined, onchange: (e) => { s.channels = e.target.checked ? [...s.channels, c] : s.channels.filter((x) => x !== c); }}), ` ${CH_TEXT[c]}`)))),
      i > 0 ? h("button", {type: "button", class: "btn ghost small", onclick: () => { f.steps.splice(i, 1); render(); }}, "Remove") : null);
    return h("form", {class: "asset-form", id: "policy-form", onsubmit: async (e) => {
      e.preventDefault();
      const doc = {policy_id: f.policy_id || slug(f.name), name: f.name, name_ar: f.name_ar || null, enabled: f.enabled, match: f.match, steps: f.steps, repeat_min: Number(f.repeat_min || 0),
        stop_when_cleared: f.stop_when_cleared, notify_ack: f.notify_ack};
      const r = f.mode === "add" ? await api("/api/notify/policies", "POST", doc) : await api(`/api/notify/policies/${enc(f.policy_id)}`, "PUT", doc);
      if (!r.ok) { st.error = msg(r); render(); return; }
      toast(`${r.data.name} saved.`); st.form = null; await load(); render(); }},
      h("h2", {}, f.mode === "add" ? "New escalation policy" : `Edit ${f.name}`),
      h("div", {class: "form-grid"}, field("Name", h("input", {id: "policy-name", required: true, value: f.name, placeholder: "Fire and security", oninput: (e) => { f.name = e.target.value; }})),
        field("Name in Arabic", h("input", {id: "policy-name-ar", dir: "rtl", value: f.name_ar || "", placeholder: "الحريق والأمن", oninput: (e) => { f.name_ar = e.target.value; }})),
        h("label", {class: "check"}, h("input", {type: "checkbox", id: "policy-enabled", checked: f.enabled ? true : undefined, onchange: (e) => { f.enabled = e.target.checked; }}), " In service")),
      h("h3", {}, "Which alarms"),
      h("div", {class: "days", id: "policy-priorities"}, PRIO.map((p) => h("label", {class: "check"}, h("input", {type: "checkbox", value: p, checked: f.match.priorities.includes(p) ? true : undefined,
        onchange: (e) => { f.match.priorities = e.target.checked ? [...f.match.priorities, p] : f.match.priorities.filter((x) => x !== p); }}), ` ${p}`))),
      h("p", {class: "muted small"}, "None ticked: every priority."),
      h("div", {class: "form-grid"}, field("Areas (optional)", list("areas", "Pump station, Gate 1", "policy-areas")),
        field("Alarm rules (optional)", list("rules", "fire, intruder", "policy-rules")), field("Assets starting with (optional)", list("assets", "gc.zone-a.", "policy-assets"))),
      h("h3", {}, "Steps"), f.steps.map(stepRow),
      f.steps.length < 6 ? h("button", {type: "button", class: "btn ghost", id: "step-add", onclick: () => { const last = f.steps[f.steps.length - 1]; f.steps.push({after_min: (last?.after_min || 0) + 10, targets: [], channels: ["sms"]}); render(); }}, "Add escalation step") : null,
      h("div", {class: "form-grid"},
        field("Then repeat the last step every (min)", h("input", {type: "number", min: 0, id: "policy-repeat", value: f.repeat_min || 0, oninput: (e) => { f.repeat_min = e.target.value; }}), "0: do not repeat"),
        h("label", {class: "check"}, h("input", {type: "checkbox", id: "policy-notify-ack", checked: f.notify_ack ? true : undefined, onchange: (e) => { f.notify_ack = e.target.checked; }}), " Tell everyone who was notified when it is acknowledged"),
        h("label", {class: "check"}, h("input", {type: "checkbox", id: "policy-stop-cleared", checked: f.stop_when_cleared ? true : undefined, onchange: (e) => { f.stop_when_cleared = e.target.checked; }}), " Stop escalating when the alarm clears by itself")),
      st.error ? h("div", {class: "error", role: "alert", id: "notify-error"}, st.error) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel"),
        f.mode === "edit" ? h("button", {type: "button", class: "btn danger-ghost", id: "policy-delete", onclick: () => del("policies", f.policy_id)}, "Delete") : null,
        h("button", {type: "submit", class: "btn primary", id: "policy-save"}, "Save policy")));
  }

  // ------------------------------------------------------------------ channels (admins change them)
  const FIELDS = {
    "email/smtp": [["host", "Mail server", "smtp.office365.com"], ["port", "Port", "587"], ["security", "Security", "starttls|ssl|none"], ["username", "User name", "alarms@compound.com"],
      ["password_ref", "Password (secret name)", "smtp-password"], ["sender", "From address", "alarms@compound.com"], ["sender_name", "From name", "Compound alarms"]],
    "sms/twilio": [["account_sid", "Account SID", "AC…"], ["auth_token_ref", "Auth token (secret name)", "twilio-token"], ["sender", "From number or messaging service", "+1… or MG…"]],
    "sms/cequens": [["sender", "Sender name", "OpcareGdn"], ["token_ref", "API token (secret name)", "cequens-token"], ["number_format", "Number format", "international|local"], ["dlr_key_ref", "Receipt key (secret name, optional)", "sms-receipts-key"]],
    "sms/victorylink": [["username", "User name", "opcare"], ["password_ref", "Password (secret name)", "victorylink-password"], ["sender", "Sender name", "Opcare"],
      ["number_format", "Number format", "local|international"], ["dlr_key_ref", "Receipt key (secret name, optional)", "sms-receipts-key"]],
    "sms/smsmisr": [["username", "User name", "opcare"], ["password_ref", "Password (secret name)", "smsmisr-password"], ["sender", "Sender token", "b611afb9…"],
      ["environment", "Environment", "1 live | 2 test"], ["dlr_key_ref", "Receipt key (secret name, optional)", "sms-receipts-key"]],
    "sms/http": [["url", "Gateway address", "https://sms.example.com/send"], ["method", "Method", "POST|GET"], ["content_type", "Body", "json|form"], ["token_ref", "API key (secret name)", "sms-key"],
      ["body", "Body (JSON, with {to} {to_digits} {text})", '{"to": "{to}", "text": "{text}"}'], ["headers", "Headers (JSON; {secret} is the key)", '{"Authorization": "Bearer {secret}"}'],
      ["success_contains", "Answer must contain (optional)", ""]],
    "whatsapp/meta": [["phone_number_id", "Phone number ID", "1055…"], ["access_token_ref", "Access token (secret name)", "whatsapp-token"], ["template", "Approved template", "opcare_alarm"],
      ["language", "Template language", "en"], ["report_template", "Template for reports (optional)", "opcare_report"], ["app_secret_ref", "App secret (secret name, for replies)", "whatsapp-app-secret"], ["verify_token_ref", "Webhook verify token (secret name)", "whatsapp-verify"]],
    "whatsapp/twilio": [["account_sid", "Account SID", "AC…"], ["auth_token_ref", "Auth token (secret name)", "twilio-token"], ["sender", "WhatsApp sender", "+1…"], ["content_sid", "Template (Content SID)", "HX…"]],
    "webhook/webhook": [["url", "Address", "https://example.com/hooks/opcare"], ["secret_ref", "Signing key (secret name, optional)", "webhook-key"]],
    "push/webpush": [["subject", "Contact for the push services", "mailto:it@compound.com"], ["fcm_project", "Firebase project id (residents' store apps, optional)", "opcare-residents"],
      ["fcm_key_ref", "Firebase service account (secret name)", "fcm-service-account"]],
  };
  const PROVIDER_TEXT = {smtp: "SMTP mail server", twilio: "Twilio", cequens: "CEQUENS", victorylink: "Victory Link", smsmisr: "SMS Misr", http: "Another SMS gateway (HTTP)", meta: "WhatsApp Cloud API (Meta)", webhook: "Webhook", webpush: "Technician app (Web Push)"};
  function channelsView() {
    const c = st.channels;
    if (!c) return h("p", {class: "muted"}, "Not available.");
    const admin = can("admin");
    return h("section", {class: "panel", id: "notify-channels"},
      h("h2", {}, "Platform address"),
      h("form", {class: "form-grid", id: "notify-settings", onsubmit: async (e) => {
        e.preventDefault();
        const r = await api("/api/notify/settings", "PUT", {public_url: $("notify-public-url").value, group_window_s: Number($("notify-group").value)});
        if (!r.ok) { toast(msg(r), "error"); return; } toast("Saved."); await load(); render(); }},
        field("Public address", h("input", {id: "notify-public-url", value: st.settings.public_url || "", placeholder: "https://opcare.compound.com", disabled: admin ? undefined : true}),
          "For the acknowledge links in messages, and the replies from Twilio and WhatsApp"),
        field("Group messages for one person within (s)", h("input", {type: "number", min: 0, max: 300, id: "notify-group", value: st.settings.group_window_s ?? 30, disabled: admin ? undefined : true}),
          "During a flood, one message instead of many"),
        admin ? h("button", {type: "submit", class: "btn", id: "notify-settings-save"}, "Save") : null),
      c.secrets_here ? h("p", {class: "muted small"}, `Passwords and tokens are stored as secrets (Sources › Secrets), never here. Stored: ${c.secrets.join(", ") || "none yet"}.`)
        : h("p", {class: "muted small"}, "Passwords and tokens: set the environment variable OPCARE_SECRET_<NAME> on the platform server."),
      h("datalist", {id: "secret-names"}, c.secrets.map((s) => h("option", {value: s}))),
      c.channels.map((ch) => channelCard(ch, admin)));
  }
  function channelCard(ch, admin) {
    const f = st.form?.channel === ch.channel ? st.form : null;
    const cfg = f || ch;
    const provider = cfg.provider || ch.providers[0];
    const fields = FIELDS[`${ch.channel}/${provider}`] || [];
    const show = (k, v) => (typeof v === "object" && v !== null ? JSON.stringify(v) : v ?? "");
    return h("div", {class: "channel-card", "data-channel": ch.channel},
      h("div", {class: "panel-head"}, h("h3", {}, CH_TEXT[ch.channel], " ", ch.configured ? h("span", {class: `chip${ch.enabled ? "" : " must"}`}, ch.enabled ? `on · ${PROVIDER_TEXT[ch.provider]}` : "off") : h("span", {class: "chip must"}, "not set up")),
        admin && !f ? h("button", {type: "button", class: "btn ghost small", "data-edit-channel": ch.channel, onclick: () => { st.form = {channel: ch.channel, enabled: true, ...ch, provider}; st.error = null; render(); }}, ch.configured ? "Change" : "Set up") : null),
      f ? h("form", {class: "asset-form", id: `channel-form-${ch.channel}`, onsubmit: async (e) => {
        e.preventDefault();
        const doc = {provider: f.provider, enabled: f.enabled};
        for (const [k] of FIELDS[`${ch.channel}/${f.provider}`]) {
          let v = f[k];
          if ((k === "body" || k === "headers") && typeof v === "string" && v.trim()) { try { v = JSON.parse(v); } catch (err) { st.error = `${k}: not valid JSON.`; render(); return; } }
          if ((k === "port" || k === "environment") && v !== "" && v !== undefined) v = Number(v);
          if (v !== "" && v !== undefined && v !== null) doc[k] = v;
        }
        const r = await api(`/api/notify/channels/${ch.channel}`, "PUT", doc);
        if (!r.ok) { st.error = msg(r); render(); return; }
        toast(`${CH_TEXT[ch.channel]} saved. Send a test from People.`); st.form = null; await load(); render(); }},
        ch.providers.length > 1 ? field("Provider", h("select", {id: `channel-provider-${ch.channel}`, onchange: (e) => { f.provider = e.target.value; render(); }},
          ch.providers.map((p) => h("option", {value: p, selected: p === provider ? true : undefined}, PROVIDER_TEXT[p])))) : null,
        h("div", {class: "form-grid"}, fields.map(([k, label, ph]) => field(label, h("input", {name: k, value: show(k, f[k]), placeholder: ph, list: k.endsWith("_ref") ? "secret-names" : undefined,
          oninput: (e) => { f[k] = e.target.value; }})))),
        ch.channel === "whatsapp" && provider === "meta" ? h("p", {class: "muted small"}, "Register a message template with four parameters: {{1}} priority, {{2}} alarm, {{3}} time, {{4}} acknowledge link. Replies and read receipts: point the app's webhook to <public address>/api/notify/inbound/meta.") : null,
        ["cequens", "victorylink", "smsmisr"].includes(provider) ? h("p", {class: "muted small"}, "The sender name must be registered with the provider before messages are delivered. Arabic messages are sent as Unicode (70 characters a part).") : null,
        ["cequens", "victorylink", "smsmisr"].includes(provider) ? h("p", {class: "muted small"}, provider === "cequens"
          ? "Delivery receipts: store a long random receipt key (at least 16 characters) as a secret and name it here; CEQUENS is told the address with each message."
          : "Delivery receipts: store a long random receipt key (at least 16 characters) as a secret and name it here, then ask the provider to send receipts to <public address>/api/notify/inbound/sms-dlr/<the key>.") : null,
        provider === "twilio" ? h("p", {class: "muted small"}, "Replies (\"ACK\") and delivery receipts: set the number's incoming-message webhook to <public address>/api/notify/inbound/twilio.") : null,
        h("label", {class: "check"}, h("input", {type: "checkbox", checked: f.enabled ? true : undefined, onchange: (e) => { f.enabled = e.target.checked; }}), " In service"),
        st.error ? h("div", {class: "error", role: "alert", id: "notify-error"}, st.error) : null,
        h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel"),
          ch.configured ? h("button", {type: "button", class: "btn danger-ghost", onclick: async () => { const r = await api(`/api/notify/channels/${ch.channel}`, "DELETE"); if (!r.ok) { toast(msg(r), "error"); return; } st.form = null; await load(); render(); }}, "Remove") : null,
          h("button", {type: "submit", class: "btn primary", id: `channel-save-${ch.channel}`}, "Save")))
        : ch.configured ? h("p", {class: "muted small"}, fields.filter(([k]) => ch[k] !== undefined && !["body", "headers"].includes(k)).map(([k, label]) => `${label}: ${show(k, ch[k])}`).join(" · ")) : null);
  }

  window.addEventListener("opcare:notify", () => { if (st.root && st.root.isConnected && st.sub === "oncall") { clearTimeout(st.t); st.t = setTimeout(async () => { await load(); render(); }, 1500); } });
  window.OpcareNotify = {open};
})();
