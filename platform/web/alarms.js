/* Opcare DAQ – Alarms tab (roadmap step 2.1, ISA-18.2). Active alarms (most important first), acknowledge, shelve with
   a reason, comment; the journal; the rules (on one tag, or on a role of a template so they cover every asset of it);
   the alarm-management figures. The header badge counts unacknowledged alarms on every screen. Live changes arrive on
   the platform's event stream and are applied in batches, so a flood of alarms does not freeze the page.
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
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const PRIO = ["critical", "high", "medium", "low"];
  const PRIO_TEXT = {critical: "Critical", high: "High", medium: "Medium", low: "Low"};
  const STATE_TEXT = {unack_active: "Unacknowledged", ack_active: "Acknowledged", unack_rtn: "Cleared, not acknowledged"};
  const COND_TEXT = {high: "above", high_high: "very high, above", low: "below", low_low: "very low, below", equals: "equals", not_equals: "is not", bad_quality: "quality is Bad"};
  const enc = (id) => encodeURIComponent(id);
  const fmtTime = (iso) => iso ? new Date(iso).toLocaleString(window.OpcareI18n?.locale, {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit"}) : "";
  const fmtVal = (a) => a.value === null || a.value === undefined ? "" : typeof a.value === "boolean" ? (a.value ? "ON" : "OFF")
    : typeof a.value === "number" ? `${Math.abs(a.value) < 10 ? +a.value.toFixed(3) : +a.value.toFixed(1)}${a.unit ? " " + a.unit : ""}` : String(a.value);

  const st = {view: "active", alarms: new Map(), summary: null, filter: {q: "", priority: "", area: "", shelved: false}, form: null, error: null,
    pending: [], flushTimer: null, rules: null, history: null, hours: 24, kpis: null, templates: null, rform: null, rerror: null};

  // an area's name in the interface language (alarms carry area_ar since roadmap 2.4)
  function areaText(area) {
    const a = [...st.alarms.values()].find((x) => x.area === area);
    return (window.OpcareI18n && a) ? window.OpcareI18n.pick(a, "area") : area;
  }
  // ------------------------------------------------------------------ badge (every screen)
  function badge() {
    const b = $("alarm-badge"), s = st.summary;
    if (!b || !s) return;
    const unacked = s.unacked || 0, crit = (s.by_priority?.critical?.unacked || 0) + (s.by_priority?.high?.unacked || 0);
    b.hidden = unacked === 0;
    b.textContent = unacked > 999 ? "999+" : String(unacked);
    b.className = `alarm-badge${crit ? " hot" : ""}`;
    b.title = `${unacked} unacknowledged alarm(s)${s.flood ? " — alarm flood" : ""}`;
  }
  async function loadSummary() {
    const r = await api("/api/alarms-summary");
    if (!r.ok) return;
    st.summary = r.data; badge();
    if (!$("view-alarms").hidden) summaryBar();
  }
  window.addEventListener("opcare:signed-in", () => { loadSummary(); clearInterval(st.sumTimer); st.sumTimer = setInterval(loadSummary, 15000); });

  // live changes: queued, applied at most twice a second
  window.addEventListener("opcare:alarm", (e) => {
    st.pending.push(e.detail);
    if (!st.flushTimer) st.flushTimer = setTimeout(flush, 500);
  });
  function flush() {
    st.flushTimer = null;
    const batch = st.pending; st.pending = [];
    for (const m of batch) {
      if (m.normal) st.alarms.delete(m.alarm_id);
      else if (m.alarm) st.alarms.set(m.alarm.alarm_id, m.alarm);
    }
    if (batch.length) { clearTimeout(st.sumSoon); st.sumSoon = setTimeout(loadSummary, 300); }
    if (!$("view-alarms").hidden && st.view === "active" && !st.form) { const t = $("alarm-table"); if (t) t.replaceWith(table()); summaryBar(); }
  }

  // ------------------------------------------------------------------ open / layout
  async function open(view) {
    st.view = ["active", "history", "rules", "figures", "notify"].includes(view) ? view : "active";
    st.form = null; st.rform = null; st.error = null; st.rerror = null;
    if (st.view === "active") await loadAlarms();
    if (st.view === "history") await loadHistory();
    if (st.view === "rules") await loadRules();
    if (st.view === "figures") { const r = await api(`/api/alarm-kpis?hours=${st.hours}`); st.kpis = r.ok ? r.data : null; }
    render();
  }
  async function loadAlarms() {
    const r = await api(`/api/alarms?limit=5000${st.filter.shelved ? "&shelved=1" : ""}`);
    if (!r.ok) throw new Error(msg(r));
    st.alarms = new Map(r.data.alarms.map((a) => [a.alarm_id, a])); st.summary = r.data.summary; badge();
  }
  function seg() {
    const t = (id, label) => h("a", {href: id === "active" ? "#alarms" : `#alarms-${id}`, id: `alarms-view-${id}`, role: "tab", class: st.view === id ? "on" : "", "aria-selected": String(st.view === id)}, label);
    return h("div", {class: "seg", role: "tablist", "aria-label": "Alarms view"}, t("active", "Active"), t("history", "History"),
      ...(document.body.classList.contains("customer") ? [] : [t("rules", "Rules"), t("figures", "Figures"), t("notify", "Notify")]));
  }
  function render() {
    const root = $("view-alarms");
    const body = st.view === "active" ? activeView() : st.view === "history" ? historyView() : st.view === "rules" ? rulesView()
      : st.view === "notify" ? h("div", {id: "notify-root"}) : figuresView();
    root.replaceChildren(h("div", {class: "page-head"},
      h("div", {}, h("h1", {}, "Alarms"), h("p", {class: "muted"}, "What needs attention now, most important first. Acknowledge what you have seen; shelve (with a reason) what is known and being handled.")),
      h("div", {class: "actions"}, seg())), h("div", {id: "alarm-summary"}), body);
    summaryBar();
    if (st.view === "notify" && window.OpcareNotify) window.OpcareNotify.open($("notify-root"));
  }
  function summaryBar() {
    const box = $("alarm-summary"), s = st.summary;
    if (!box || !s) return;
    box.replaceChildren(h("div", {class: "alarm-kpis"},
      PRIO.map((p) => h("div", {class: `akpi p-${p}`}, h("span", {class: "akpi-label"}, PRIO_TEXT[p]), h("b", {}, String(s.by_priority?.[p]?.active || 0)),
        h("span", {class: "muted small"}, `${s.by_priority?.[p]?.unacked || 0} unacknowledged`))),
      h("div", {class: "akpi"}, h("span", {class: "akpi-label"}, "Last 10 min"), h("b", {}, String(s.rate_10min)), h("span", {class: "muted small"}, "new alarms")),
      h("div", {class: "akpi"}, h("span", {class: "akpi-label"}, "Shelved"), h("b", {}, String(s.shelved)), h("span", {class: "muted small"}, "hidden for now"))),
      s.flood ? h("div", {class: "flood", role: "alert", id: "alarm-flood"}, `Alarm flood: ${s.rate_10min} new alarms in the last 10 minutes (more than 10). Deal with the critical and high ones first; the rest are listed below them.`) : "");
  }

  // ------------------------------------------------------------------ active alarms
  function shown() {
    const f = st.filter, q = f.q.toLowerCase();
    return [...st.alarms.values()].filter((a) => (f.shelved || !a.shelved) && (!f.priority || a.priority === f.priority) && (!f.area || a.area === f.area)
      && (!q || (a.message || "").toLowerCase().includes(q) || a.tag_id.includes(q) || (a.asset_name || "").toLowerCase().includes(q)))
      .sort((x, y) => (x.priority_rank - y.priority_rank) || (x.acked - y.acked) || ((y.activated || "") > (x.activated || "") ? 1 : -1));
  }
  function activeView() {
    const areas = [...new Set([...st.alarms.values()].map((a) => a.area).filter(Boolean))].sort();
    return h("section", {class: "panel"},
      h("div", {class: "alarm-filters"},
        h("input", {type: "search", id: "alarm-search", placeholder: "Find an alarm, asset or tag…", value: st.filter.q, oninput: (e) => { st.filter.q = e.target.value; refreshTable(); }}),
        h("select", {id: "alarm-priority", "aria-label": "Priority", onchange: (e) => { st.filter.priority = e.target.value; refreshTable(); }},
          h("option", {value: ""}, "All priorities"), PRIO.map((p) => h("option", {value: p, selected: st.filter.priority === p ? true : undefined}, PRIO_TEXT[p]))),
        h("select", {id: "alarm-area", "aria-label": "Area", onchange: (e) => { st.filter.area = e.target.value; refreshTable(); }},
          h("option", {value: ""}, "All areas"), areas.map((a) => h("option", {value: a, translate: "no", selected: st.filter.area === a ? true : undefined}, areaText(a)))),
        h("label", {class: "check"}, h("input", {type: "checkbox", id: "alarm-shelved", checked: st.filter.shelved ? true : undefined,
          onchange: async (e) => { st.filter.shelved = e.target.checked; await loadAlarms(); refreshTable(); }}), " Show shelved"),
        can("operator") ? h("button", {type: "button", class: "btn", id: "ack-shown", onclick: ackShown}, "Acknowledge all shown") : null),
      st.form ? formBox() : null,
      table());
  }
  function refreshTable() { const t = $("alarm-table"); if (t) t.replaceWith(table()); }
  function table() {
    const list = shown(), max = 1000;
    const rows = list.slice(0, max).map((a) => h("tr", {class: `arow p-${a.priority} s-${a.state}${a.shelved ? " shelved" : ""}`, "data-alarm": a.alarm_id},
      h("td", {}, h("span", {class: `prio p-${a.priority}`}, PRIO_TEXT[a.priority])),
      h("td", {}, h("span", {class: `astate s-${a.state}`}, a.shelved ? "Shelved" : STATE_TEXT[a.state]), a.chattering ? h("span", {class: "chip must", title: "3 or more times in the last minute"}, "chattering") : null),
      h("td", {class: "small"}, fmtTime(a.activated)),
      h("td", {}, h("div", {translate: "no"}, window.OpcareI18n ? window.OpcareI18n.pick(a, "message") : a.message), h("div", {class: "muted small mono", translate: "no"}, a.tag_id, a.area ? ` · ${areaText(a.area)}` : "", a.count > 1 ? ` · ${a.count}×` : "",
        a.shelved ? ` · shelved by ${a.shelved_by} until ${fmtTime(a.shelved_until)}: ${a.shelve_reason}` : "", a.acked_by ? ` · ack ${a.acked_by}` : "")),
      h("td", {class: "num"}, fmtVal(a)),
      h("td", {class: "actions-cell"},
        can("operator") && !a.acked ? h("button", {type: "button", class: "btn small", "data-ack": a.alarm_id, onclick: () => ack([a.alarm_id])}, "Ack") : null,
        can("operator") ? h("button", {type: "button", class: "btn ghost small", "data-shelve": a.alarm_id, onclick: () => { st.form = a.shelved ? {mode: "unshelve", a} : {mode: "shelve", a, minutes: 60, reason: ""}; st.error = null; render(); }}, a.shelved ? "Unshelve…" : "Shelve…") : null,
        can("operator") ? h("button", {type: "button", class: "btn ghost small", "data-comment": a.alarm_id, onclick: () => { st.form = {mode: "comment", a, text: ""}; st.error = null; render(); }}, "Comment…") : null,
        a.asset_id ? h("a", {class: "small", href: `#asset-${enc(a.asset_id)}`}, "Asset") : null)));
    return h("div", {class: "table-wrap", id: "alarm-table"},
      h("table", {class: "grid alarms"}, h("thead", {}, h("tr", {}, ["Priority", "State", "Since", "Alarm", "Value", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {id: "alarm-rows"}, rows.length ? rows : h("tr", {}, h("td", {colspan: 6, class: "muted empty-alarms"}, st.alarms.size ? "No alarm matches the filters." : "No alarms. Everything is normal.")))),
      list.length > max ? h("p", {class: "muted small"}, `${list.length - max} more: narrow the filters.`) : null);
  }
  async function ack(ids) {
    const r = await api("/api/alarms-ack", "POST", {ids});
    if (!r.ok) { toast(msg(r), "error"); return; }
    toast(`${r.data.acknowledged} alarm(s) acknowledged.`);
  }
  async function ackShown() {
    const ids = shown().filter((a) => !a.acked).map((a) => a.alarm_id);
    if (!ids.length) { toast("Nothing to acknowledge."); return; }
    await ack(ids);
  }
  function formBox() {
    const f = st.form, a = f.a;
    const head = h("p", {}, h("b", {translate: "no"}, window.OpcareI18n?.pick(a, "message") || a.message), h("span", {class: "muted small", translate: "no"}, ` · ${a.tag_id}`));
    const err = st.error ? h("div", {class: "error", role: "alert", id: "alarm-form-error"}, st.error) : null;
    const cancel = h("button", {type: "button", class: "btn ghost", onclick: () => { st.form = null; render(); }}, "Cancel");
    if (f.mode === "shelve") return h("form", {class: "confirm", id: "shelve-form", onsubmit: async (e) => { e.preventDefault();
      const r = await api(`/api/alarms/${enc(a.alarm_id)}/shelve`, "POST", {minutes: Number(f.minutes), reason: f.reason});
      if (!r.ok) { st.error = msg(r); render(); return; } toast(`Shelved for ${f.minutes} min.`); st.form = null; render(); }},
      h("h3", {}, "Shelve this alarm"), head,
      h("div", {class: "form-grid"},
        h("label", {class: "field"}, h("span", {}, "For"), h("select", {id: "shelve-minutes", onchange: (e) => { f.minutes = e.target.value; }},
          [[15, "15 minutes"], [60, "1 hour"], [240, "4 hours"], [480, "8 hours"], [1440, "1 day"], [10080, "7 days"]].map(([m, t]) => h("option", {value: m, selected: Number(f.minutes) === m ? true : undefined}, t)))),
        h("label", {class: "field"}, h("span", {}, "Reason"), h("input", {id: "shelve-reason", required: true, value: f.reason, placeholder: "e.g. sensor replaced tomorrow; guard posted", oninput: (e) => { f.reason = e.target.value; }}))),
      err, h("div", {class: "row-end"}, cancel, h("button", {type: "submit", class: "btn primary", id: "shelve-go"}, "Shelve")));
    if (f.mode === "unshelve") return h("div", {class: "confirm", id: "unshelve-form"}, h("h3", {}, "Unshelve this alarm"), head,
      h("p", {class: "small"}, `Shelved by ${a.shelved_by}: ${a.shelve_reason}`), err,
      h("div", {class: "row-end"}, cancel, h("button", {type: "button", class: "btn primary", id: "unshelve-go", onclick: async () => {
        const r = await api(`/api/alarms/${enc(a.alarm_id)}/unshelve`, "POST", {}); if (!r.ok) { st.error = msg(r); render(); return; }
        toast("Unshelved."); st.form = null; await loadAlarms(); render(); }}, "Unshelve")));
    return h("form", {class: "confirm", id: "comment-form", onsubmit: async (e) => { e.preventDefault();
      const r = await api(`/api/alarms/${enc(a.alarm_id)}/comment`, "POST", {text: f.text});
      if (!r.ok) { st.error = msg(r); render(); return; } toast("Comment added to the journal."); st.form = null; render(); }},
      h("h3", {}, "Comment"), head, h("textarea", {id: "comment-text", rows: 2, required: true, oninput: (e) => { f.text = e.target.value; }}, f.text), err,
      h("div", {class: "row-end"}, cancel, h("button", {type: "submit", class: "btn primary", id: "comment-go"}, "Add comment")));
  }

  // ------------------------------------------------------------------ history
  async function loadHistory() { const r = await api(`/api/alarm-history?hours=${st.hours}&limit=1000`); st.history = r.ok ? r.data : []; }
  function historyView() {
    const EV = {active: "Active", cleared: "Cleared", ack: "Acknowledged", shelved: "Shelved", unshelved: "Unshelved", comment: "Comment"};
    return h("section", {class: "panel"},
      h("div", {class: "alarm-filters"}, h("label", {class: "field inline"}, h("span", {}, "Last"),
        h("select", {id: "history-hours", onchange: async (e) => { st.hours = Number(e.target.value); await loadHistory(); render(); }},
          [[1, "hour"], [24, "24 hours"], [168, "7 days"], [720, "30 days"]].map(([v, t]) => h("option", {value: v, selected: st.hours === v ? true : undefined}, t)))),
        h("span", {class: "muted small"}, `${st.history.length} entries${st.history.length >= 1000 ? " (the newest 1,000)" : ""}`)),
      h("div", {class: "table-wrap"}, h("table", {class: "grid", id: "alarm-history"},
        h("thead", {}, h("tr", {}, ["Time", "Event", "Priority", "Alarm", "Value", "Who", "Comment"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, st.history.map((e) => h("tr", {}, h("td", {class: "small"}, fmtTime(e.ts)), h("td", {}, EV[e.event] || e.event),
          h("td", {}, h("span", {class: `prio p-${e.priority}`}, PRIO_TEXT[e.priority] || e.priority)), h("td", {translate: "no"}, e.message, h("div", {class: "muted small mono"}, e.tag_id)),
          h("td", {class: "num"}, e.value === null || e.value === undefined ? "" : String(e.value)), h("td", {}, e.user || ""), h("td", {class: "small"}, e.comment || "")))))));
  }

  // ------------------------------------------------------------------ rules
  async function loadRules() {
    const [r, t] = await Promise.all([api("/api/alarm-rules"), st.templates ? null : api("/api/templates")]);
    st.rules = r.ok ? r.data.rules : [];
    if (t && t.ok) st.templates = t.data.templates;
  }
  const condText = (c) => c ? `${COND_TEXT[c.type] || c.type}${c.limit !== undefined && c.limit !== null ? " " + c.limit : ""}${c.value !== undefined && c.value !== null && c.type !== "bad_quality" ? " " + JSON.stringify(c.value) : ""}${c.deadband ? ` (deadband ${c.deadband})` : ""}` : "";
  function rulesView() {
    return h("section", {class: "panel"},
      h("div", {class: "panel-head"}, h("h2", {}, `Rules · ${st.rules.length}`),
        can("engineer") ? h("button", {type: "button", class: "btn primary", id: "rule-new", onclick: () => startRule(null)}, "New rule") : null),
      st.rform ? ruleForm(st.rform) : null,
      h("div", {class: "table-wrap"}, h("table", {class: "grid", id: "rule-table"},
        h("thead", {}, h("tr", {}, ["Rule", "Watches", "Condition", "Priority", "Delays", "Tags", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, st.rules.map((r) => h("tr", {"data-rule": r.rule_id, class: r.enabled ? "" : "muted"},
          h("td", {}, h("b", {translate: "no"}, window.OpcareI18n?.pick(r, "name") || r.name), h("div", {class: "muted small mono"}, h("span", {translate: "no"}, r.rule_id), r.enabled ? "" : " · out of service")),
          h("td", {class: "small"}, r.target.tag ? h("span", {class: "mono"}, r.target.tag) : `every ${(st.templates || []).find((t) => t.template_id === r.target.template)?.name || r.target.template} › ${r.target.role}`),
          h("td", {class: "small"}, condText(r.condition)), h("td", {}, h("span", {class: `prio p-${r.priority}`}, PRIO_TEXT[r.priority])),
          h("td", {class: "small"}, r.on_delay_s || r.off_delay_s ? `${r.on_delay_s || 0} s / ${r.off_delay_s || 0} s` : ""), h("td", {class: "num"}, String(r.tags)),
          h("td", {}, can("engineer") ? h("button", {type: "button", class: "btn ghost small", "data-edit-rule": r.rule_id, onclick: () => startRule(r)}, "Edit") : null)))))));
  }
  function startRule(r) {
    st.rform = r ? {mode: "edit", ...JSON.parse(JSON.stringify(r)), kind: r.target.tag ? "tag" : "template"}
      : {mode: "add", rule_id: "", name: "", kind: "template", target: {template: "", role: ""}, condition: {type: "equals", value: true}, priority: "medium", on_delay_s: 0, off_delay_s: 0, message: "", enabled: true};
    st.rerror = null; render(); $(r ? "rule-name" : "rule-id")?.focus();
  }
  function ruleForm(f) {
    const field = (label, input, help) => h("label", {class: "field"}, h("span", {}, label), input, help ? h("span", {class: "muted small"}, help) : null);
    const tpl = (st.templates || []).find((t) => t.template_id === f.target.template);
    const roles = f.roles?.[f.target.template];
    if (f.kind === "template" && f.target.template && !roles) {
      api(`/api/templates/${enc(f.target.template)}`).then((r) => { if (r.ok && st.rform === f) { f.roles = {...(f.roles || {}), [f.target.template]: r.data.roles}; render(); } });
    }
    const c = f.condition;
    const numeric = ["high", "high_high", "low", "low_low"].includes(c.type);
    return h("form", {class: "asset-form", id: "rule-form", onsubmit: saveRule},
      h("h2", {}, f.mode === "add" ? "New alarm rule" : `Edit ${f.rule_id}`),
      h("div", {class: "form-grid"},
        f.mode === "add" ? field("Rule id", h("input", {id: "rule-id", required: true, value: f.rule_id, placeholder: "pump-trip", oninput: (e) => { f.rule_id = e.target.value.trim().toLowerCase(); }})) : null,
        field("Name", h("input", {id: "rule-name", value: f.name, placeholder: "Pump tripped", oninput: (e) => { f.name = e.target.value; }})),
        field("Watches", h("select", {id: "rule-kind", onchange: (e) => { f.kind = e.target.value; f.target = f.kind === "tag" ? {tag: ""} : {template: "", role: ""}; render(); }},
          h("option", {value: "template", selected: f.kind === "template" ? true : undefined}, "A role on every asset of a template"), h("option", {value: "tag", selected: f.kind === "tag" ? true : undefined}, "One tag")))),
      f.kind === "tag" ? field("Tag", h("input", {id: "rule-tag", value: f.target.tag || "", placeholder: "site.device.tag", oninput: (e) => { f.target = {tag: e.target.value.trim()}; }}))
        : h("div", {class: "form-grid"},
          field("Template", h("select", {id: "rule-template", onchange: (e) => { f.target = {template: e.target.value, role: ""}; render(); }}, h("option", {value: ""}, "—"),
            (st.templates || []).map((t) => h("option", {value: t.template_id, selected: t.template_id === f.target.template ? true : undefined}, `${t.name} (${t.used_by})`)))),
          field("Role", h("select", {id: "rule-role", onchange: (e) => { f.target.role = e.target.value; }}, h("option", {value: ""}, tpl ? "—" : "choose a template"),
            (roles || []).map((r) => h("option", {value: r.role, selected: r.role === f.target.role ? true : undefined}, `${r.label} (${r.data_type})`))))),
      h("div", {class: "form-grid"},
        field("Condition", h("select", {id: "rule-cond", onchange: (e) => { f.condition = {type: e.target.value, ...(["equals", "not_equals"].includes(e.target.value) ? {value: true} : {}), ...(["high", "high_high", "low", "low_low"].includes(e.target.value) ? {limit: 0, deadband: 0} : {})}; render(); }},
          Object.entries(COND_TEXT).map(([k, t]) => h("option", {value: k, selected: c.type === k ? true : undefined}, t)))),
        numeric ? field("Limit", h("input", {type: "number", step: "any", id: "rule-limit", value: c.limit ?? "", oninput: (e) => { c.limit = e.target.value === "" ? null : Number(e.target.value); }})) : null,
        numeric ? field("Deadband", h("input", {type: "number", step: "any", min: 0, id: "rule-deadband", value: c.deadband ?? 0, oninput: (e) => { c.deadband = Number(e.target.value || 0); }}), "How far back past the limit before it clears") : null,
        ["equals", "not_equals"].includes(c.type) ? field("Value", h("input", {id: "rule-value", value: JSON.stringify(c.value), placeholder: 'true, false, 3 or "forced"',
          oninput: (e) => { try { c.value = JSON.parse(e.target.value); } catch (err) { c.value = e.target.value; } }})) : null,
        field("Priority", h("select", {id: "rule-priority", onchange: (e) => { f.priority = e.target.value; }}, PRIO.map((p) => h("option", {value: p, selected: f.priority === p ? true : undefined}, PRIO_TEXT[p]))))),
      h("div", {class: "form-grid"},
        field("On delay (s)", h("input", {type: "number", min: 0, max: 3600, id: "rule-on-delay", value: f.on_delay_s || 0, oninput: (e) => { f.on_delay_s = Number(e.target.value || 0); }}), "Must hold this long before it alarms"),
        field("Off delay (s)", h("input", {type: "number", min: 0, max: 3600, id: "rule-off-delay", value: f.off_delay_s || 0, oninput: (e) => { f.off_delay_s = Number(e.target.value || 0); }})),
        field("Message", h("input", {id: "rule-message", value: f.message || "", placeholder: "{asset}: level {value} {unit} below {limit}", oninput: (e) => { f.message = e.target.value; }}), "Optional; {asset} {value} {unit} {limit} {tag}")),
      h("label", {class: "check"}, h("input", {type: "checkbox", id: "rule-enabled", checked: f.enabled ? true : undefined, onchange: (e) => { f.enabled = e.target.checked; }}), " In service"),
      st.rerror ? h("div", {class: "error", role: "alert", id: "rule-error"}, st.rerror) : null,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => { st.rform = null; render(); }}, "Cancel"),
        f.mode === "edit" ? h("button", {type: "button", class: "btn danger-ghost", id: "rule-delete", onclick: deleteRule}, "Delete") : null,
        h("button", {type: "submit", class: "btn primary", id: "rule-save"}, "Save rule")));
  }
  async function saveRule(ev) {
    ev.preventDefault();
    const f = st.rform;
    const doc = {rule_id: f.rule_id, name: f.name, target: f.target, condition: f.condition, priority: f.priority, on_delay_s: f.on_delay_s || 0,
      off_delay_s: f.off_delay_s || 0, message: f.message, enabled: f.enabled};
    const r = f.mode === "add" ? await api("/api/alarm-rules", "POST", doc) : await api(`/api/alarm-rules/${enc(f.rule_id)}`, "PUT", doc);
    if (!r.ok) { st.rerror = msg(r); render(); return; }
    toast(`${r.data.name} saved: it watches ${r.data.tags} tag(s).`);
    st.rform = null; await loadRules(); render();
  }
  async function deleteRule() {
    const f = st.rform;
    const r = await api(`/api/alarm-rules/${enc(f.rule_id)}`, "DELETE");
    if (!r.ok) { st.rerror = msg(r); render(); return; }
    toast(`${f.rule_id} deleted.`); st.rform = null; await loadRules(); render();
  }

  // ------------------------------------------------------------------ figures (ISA-18.2 section 16)
  function figuresView() {
    const k = st.kpis;
    if (!k) return h("p", {class: "muted"}, "No figures yet.");
    const card = (label, value, note, bad) => h("div", {class: `akpi${bad ? " bad" : ""}`}, h("span", {class: "akpi-label"}, label), h("b", {}, String(value)), h("span", {class: "muted small"}, note));
    return h("section", {class: "panel", id: "alarm-figures"},
      h("div", {class: "alarm-filters"}, h("label", {class: "field inline"}, h("span", {}, "Over the last"),
        h("select", {id: "kpi-hours", onchange: async (e) => { st.hours = Number(e.target.value); const r = await api(`/api/alarm-kpis?hours=${st.hours}`); st.kpis = r.ok ? r.data : null; render(); }},
          [[1, "hour"], [24, "24 hours"], [168, "7 days"], [720, "30 days"]].map(([v, t]) => h("option", {value: v, selected: st.hours === v ? true : undefined}, t))))),
      h("div", {class: "alarm-kpis"},
        card("Alarms", k.activations, `${k.per_hour} per hour`),
        card("Per 10 minutes", k.per_10min_avg, `average; peak ${k.per_10min_max} (target ≤ 1)`, k.per_10min_avg > 2),
        card("Time in flood", `${k.flood_pct} %`, "of 10-minute periods with more than 10 (target < 1 %)", k.flood_pct >= 1),
        card("Chattering", k.chattering.length, "alarms 3+ times in a minute", k.chattering.length > 0),
        card("Standing", k.standing.length, "active for more than 24 h", k.standing.length > 0),
        card("Shelved", k.shelved.length, "now")),
      h("p", {class: "small"}, "Priority mix: ", PRIO.map((p) => `${PRIO_TEXT[p]} ${k.priority_mix_pct[p] ?? 0} %`).join(" · "), h("span", {class: "muted"}, " (aim for about 5 / 15 / 80 % from high to low)")),
      h("h3", {}, "Most frequent alarms"),
      h("table", {class: "grid compact", id: "kpi-top"}, h("thead", {}, h("tr", {}, ["Alarm", "Times"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, k.top.map((t) => h("tr", {}, h("td", {translate: "no"}, t.message || t.alarm_id), h("td", {class: "num"}, String(t.count)))))),
      h("h3", {}, "Most frequent rules"),
      h("table", {class: "grid compact"}, h("tbody", {}, k.top_rules.map((t) => h("tr", {}, h("td", {translate: "no"}, t.name), h("td", {class: "num"}, String(t.count)))))));
  }

  window.OpcareAlarms = {open, badge, loadSummary};
})();
