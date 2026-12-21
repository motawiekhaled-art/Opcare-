/* Opcare DAQ – Maintenance tab (roadmap step 4.1). The due list: every maintenance plan on every asset it applies to,
   with its triggers (run hours, starts, usage, calendar, condition and its trend) and how far each has got; the work
   orders the plans opened; recording a service done; and (engineers) the plans themselves. Plain JavaScript, no build
   step. */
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
      else if (k === "checked") e.checked = !!v;
      else e.setAttribute(k, v === true ? "" : v);
    });
    kids.flat(Infinity).forEach((c) => { if (c !== null && c !== undefined && c !== false && c !== "") e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const put = (root, ...kids) => { root.replaceChildren(); kids.flat(Infinity).forEach((k) => { if (k) root.append(k); }); };
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"}, body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const L = () => window.OpcareI18n || {t: (s) => s, pick: (o, k) => o?.[k], locale: undefined};
  const pick = (o, k) => (o && (L().pick(o, k) || o[k])) || "";
  const enc = (s) => encodeURIComponent(s);
  const num = (v, d) => v === null || v === undefined ? "—" : v.toLocaleString(L().locale || undefined, {maximumFractionDigits: d ?? (Math.abs(v) >= 100 ? 0 : 1)});
  const day = (s) => s ? new Date(s).toLocaleDateString(L().locale, {day: "numeric", month: "short", year: "numeric"}) : "—";
  const STATUS_TEXT = {overdue: "Overdue", due: "Due", soon: "Soon", ok: "OK", unbound: "Not measured"};
  const KIND_TEXT = {run_hours: "Run hours", starts: "Starts", usage: "Usage", calendar: "Calendar", condition: "Condition"};
  const st = {filter: "attention", form: null};

  async function route(hash) {
    const root = $("view-maintenance");
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }
    if (hash.startsWith("#maintenance-plan-")) return planForm(root, decodeURIComponent(hash.slice(18)));
    if (hash.startsWith("#maintenance-gate")) return gate4(root);
    if (hash.startsWith("#maintenance-risk")) return window.OpcarePredictive.route(root, hash);
    return dueList(root);
  }

  function bar(t) {
    if (t.pct === null || t.pct === undefined) return null;
    const w = Math.min(100, t.pct);
    return h("div", {class: `mbar ${t.status}`, title: `${num(t.pct)} %`}, h("span", {style: `width:${w}%`}));
  }
  function triggerText(t) {
    if (t.status === "unbound") return h("span", {class: "muted"}, L().t("no tag bound to"), " ", h("span", {translate: "no"}, t.role));
    if (t.kind === "condition") {
      return [h("span", {translate: "no"}, `${num(t.value, 2)} ${t.unit || ""} ${t.op} ${t.limit}`),
        t.reason === "limit" ? [" · ", h("b", {}, "limit crossed")] : t.days_to_limit !== undefined && t.days_to_limit !== null ? [" · ", h("span", {}, "limit in"), " ", h("span", {translate: "no"}, num(t.days_to_limit, 1)), " ", h("span", {}, "days"),
          t.projected ? [" (", h("span", {translate: "no"}, day(t.projected)), ")"] : ""] : ""];
    }
    return [h("span", {translate: "no"}, `${num(t.used)} / ${num(t.every)} ${t.unit === "starts" ? "" : t.unit || ""}`), t.unit === "starts" ? [" ", h("span", {}, "starts")] : "",
      t.next_due ? [" · ", h("span", {}, "due"), " ", h("span", {translate: "no"}, day(t.next_due))] : ""];
  }
  async function dueList(root) {
    const [d, ov] = await Promise.all([api("/api/maintenance/due"), api("/api/maintenance")]);
    if (!d.ok) throw new Error(msg(d));
    const rows = d.data.due.filter((r) => st.filter === "all" || ["overdue", "due", "soon"].includes(r.status));
    const counts = {}; d.data.due.forEach((r) => { counts[r.status] = (counts[r.status] || 0) + 1; });
    put(root, h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Maintenance"),
      h("p", {class: "muted"}, "Maintenance plans on the equipment: run hours, starts, usage, the calendar and the equipment's condition. When a plan comes due a work order opens by itself and goes to the technicians' app; closing it starts the next interval."))),
      h("div", {class: "report-figs", id: "mnt-counts"}, ["overdue", "due", "soon", "ok"].map((k) => h("div", {class: `rfig ${k === "overdue" || k === "due" ? (counts[k] ? "bad" : "") : ""}`},
        h("div", {class: "rfig-label"}, STATUS_TEXT[k]), h("div", {class: "rfig-val", translate: "no", "data-count": k}, String(counts[k] || 0))))),
      h("div", {class: "notify-tabs"}, [["attention", "Needs attention"], ["all", "Everything"]].map(([k, t]) => h("button", {type: "button", class: `chip-tab${st.filter === k ? " on" : ""}`,
        onclick: () => { st.filter = k; dueList(root); }}, t)), can("engineer") ? h("button", {type: "button", class: "btn small", id: "mnt-check", onclick: async () => {
          const r = await api("/api/maintenance/check", "POST"); if (!r.ok) { toast(msg(r), "error"); return; }
          toast(`${r.data.opened.length} ${L().t("work order(s) opened")}`); dueList(root); }}, "Check now") : null,
        h("a", {class: "btn small", href: "#maintenance-risk", id: "mnt-risk-link"}, "Failure risk"),
        h("a", {class: "btn small", href: "#maintenance-gate", id: "mnt-gate-link"}, "Monthly scorecard (Gate 4)")),
      h("section", {class: "panel"}, rows.length ? h("table", {class: "grid compact", id: "mnt-due"},
        h("thead", {}, h("tr", {}, ["Equipment", "Plan", "Status", "Triggers", "Last done", "Work order", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, rows.map((r) => h("tr", {"data-plan": r.plan_id, "data-asset": r.asset_id, class: `mrow ${r.status}`},
          h("th", {scope: "row"}, h("a", {href: `#asset-${enc(r.asset_id)}`, translate: "no"}, pick(r, "asset"))), h("td", {translate: "no"}, pick(r, "plan")),
          h("td", {}, h("span", {class: `chip m-${r.status}`, "data-status": r.status}, STATUS_TEXT[r.status])),
          h("td", {}, r.triggers.map((t) => h("div", {class: "mtrig", "data-kind": t.kind}, h("b", {}, L().t(KIND_TEXT[t.kind])), " ", triggerText(t), bar(t)))),
          h("td", {translate: "no"}, day(r.last_done)), h("td", {translate: "no"}, r.work_order ? `#${r.work_order}` : "—"),
          h("td", {class: "actions-cell"}, can("operator") ? h("button", {type: "button", class: "btn small", onclick: async () => {
            if (!confirm(L().t("Record this service as done today?"))) return;
            const x = await api(`/api/maintenance/plans/${enc(r.plan_id)}/assets/${enc(r.asset_id)}/done`, "POST", {note: "recorded from the due list"});
            if (!x.ok) { toast(msg(x), "error"); return; } dueList(root);
          }}, "Done today") : null))))) : h("p", {class: "muted"}, "Nothing needs attention.")),
      h("section", {class: "panel"}, h("div", {class: "toolbar"}, h("h2", {}, "Plans"), can("engineer") ? h("a", {class: "btn", href: "#maintenance-plan-", id: "mnt-new", onclick: () => { st.form = null; }}, "New plan") : null),
        h("table", {class: "grid compact", id: "mnt-plans"}, h("tbody", {}, (ov.data?.plans || []).map((p) => h("tr", {"data-plan": p.plan_id},
          h("th", {scope: "row"}, can("engineer") ? h("a", {href: `#maintenance-plan-${enc(p.plan_id)}`}, pick(p, "name")) : pick(p, "name")),
          h("td", {translate: "no"}, p.applies_to.template ? `${L().t("template")}: ${p.applies_to.template}` : p.applies_to.assets.join(", ")),
          h("td", {}, p.triggers.map((t) => L().t(KIND_TEXT[t.kind])).join(" · "))))))));
  }

  async function planForm(root, pid) {
    if (!can("engineer")) { put(root, h("div", {class: "panel"}, h("p", {}, "Only engineers define maintenance plans."))); return; }
    if (!st.form || st.form._id !== pid) {
      const ov = await api("/api/maintenance");
      const p = (ov.data?.plans || []).find((x) => x.plan_id === pid);
      st.form = p ? {...JSON.parse(JSON.stringify(p)), _id: pid} : {_id: pid, plan_id: "", name: "", applies_to: {template: ""}, task: {title: "", priority: "medium", checklist: []},
        triggers: [{kind: "run_hours", role: "running", every: 2000}], auto_work_order: true, soon_pct: 90};
    }
    const f = st.form, redraw = () => planForm(root, pid);
    const inp = (label, obj, key, attrs = {}) => h("label", {class: "field"}, h("span", {}, label), h("input", {...attrs, value: obj[key] ?? "", oninput: (e) => { obj[key] = attrs.type === "number" ? Number(e.target.value) : e.target.value; }}));
    const trig = (t, i) => h("div", {class: "panel", "data-trigger": i}, h("div", {class: "toolbar small"},
      h("select", {"aria-label": L().t("Trigger"), onchange: (e) => { f.triggers[i] = {kind: e.target.value}; redraw(); }}, Object.entries(KIND_TEXT).map(([k, v]) => h("option", {value: k, selected: t.kind === k ? "selected" : null}, L().t(v)))),
      t.kind !== "calendar" ? inp("Role", t, "role", {class: "mono"}) : null,
      ["run_hours", "starts", "usage"].includes(t.kind) ? inp("Every", t, "every", {type: "number", step: "any", min: 0}) : null,
      t.kind === "usage" ? [inp("Unit", t, "unit"), h("label", {class: "check"}, h("input", {type: "checkbox", checked: !!t.rate, onchange: (e) => { t.rate = e.target.checked; }}), h("span", {}, "a rate (integrate over time)"))] : null,
      t.kind === "calendar" ? inp("Every (days)", t, "every_days", {type: "number", min: 1}) : null,
      t.kind === "condition" ? [h("select", {"aria-label": L().t("Operator"), onchange: (e) => { t.op = e.target.value; }}, h("option", {value: ">", selected: t.op !== "<" ? "selected" : null}, ">"), h("option", {value: "<", selected: t.op === "<" ? "selected" : null}, "<")),
        inp("Limit", t, "limit", {type: "number", step: "any"}), inp("Over the last (h)", t, "window_hours", {type: "number", step: "any"}),
        inp("Trend over (days, 0: none)", t, "trend_days", {type: "number", min: 0}), inp("Warn when the limit is this many days away", t, "lead_days", {type: "number", min: 0})] : null,
      h("button", {type: "button", class: "btn small", onclick: () => { f.triggers.splice(i, 1); redraw(); }}, "Remove")));
    put(root, h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#maintenance", class: "small"}, "Maintenance"), h("h1", {}, pid ? pick(f, "name") || pid : L().t("New plan")))),
      h("form", {class: "panel", id: "mnt-form", onsubmit: async (e) => {
        e.preventDefault();
        const body = {...f}; ["_id", "updated", "updated_by"].forEach((k) => delete body[k]);
        if (!body.applies_to.template) delete body.applies_to.template;
        const x = await api(`/api/maintenance/plans/${enc(pid || body.plan_id)}`, "PUT", body);
        if (!x.ok) { toast(msg(x), "error"); return; }
        toast(L().t("Plan saved.")); st.form = null; location.hash = "#maintenance";
      }},
        h("div", {class: "form-grid"}, pid ? null : inp("Plan id", f, "plan_id", {required: true, class: "mono", id: "mnt-id"}), inp("Name", f, "name", {required: true, id: "mnt-name"}),
          inp("Name in Arabic", f, "name_ar", {dir: "rtl"}), inp("Applies to every asset of the template", f.applies_to, "template", {class: "mono", id: "mnt-template"}),
          inp("Work order title", f.task, "title", {required: true, id: "mnt-task"}), inp("Work order title in Arabic", f.task, "title_ar", {dir: "rtl"}),
          inp("Assign to", f.task, "assignee"), inp("Warn at (% of the interval)", f, "soon_pct", {type: "number", min: 1, max: 100})),
        h("label", {class: "field"}, h("span", {}, "Checklist (one line each)"), h("textarea", {rows: 4, oninput: (e) => { f.task.checklist = e.target.value.split("\n").map((x) => x.trim()).filter(Boolean); }}, (f.task.checklist || []).join("\n"))),
        h("h3", {}, "Triggers (the first one reached makes the plan due)"), f.triggers.map(trig),
        h("button", {type: "button", class: "btn small", id: "mnt-add-trigger", onclick: () => { f.triggers.push({kind: "calendar", every_days: 30}); redraw(); }}, "Add a trigger"),
        h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "mnt-save"}, "Save"), h("a", {class: "btn", href: "#maintenance", onclick: () => { st.form = null; }}, "Cancel"),
          pid ? h("button", {type: "button", class: "btn danger", onclick: async () => {
            if (!confirm(L().t("Delete this plan?"))) return;
            const x = await api(`/api/maintenance/plans/${enc(pid)}`, "DELETE"); if (!x.ok) { toast(msg(x), "error"); return; } st.form = null; location.hash = "#maintenance";
          }}, "Delete") : null)));
  }


  // ------------------------------------------------------------------ Gate 4: the month's scorecard
  const g4 = {from: null, to: null, asset: ""};
  const CHECK_TEXT = {period: "A whole month", pm_compliance: "Planned maintenance done on time", breakdown_coverage: "Every breakdown has a work order",
    closed_in_platform: "Work orders closed in the platform", mttr_mtbf: "MTTR / MTBF worked out", report_accepted: "Monthly report accepted by the maintenance manager"};
  async function gate4(root) {
    const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    if (!g4.from) { const t = new Date(); const f = new Date(t); f.setDate(t.getDate() - 30); g4.from = iso(f); g4.to = iso(t); }
    const q = `from=${g4.from}&to=${g4.to}${g4.asset ? `&asset=${enc(g4.asset)}` : ""}`;
    const r = await api(`/api/maintenance/gate4?${q}`); if (!r.ok) throw new Error(msg(r));
    const g = r.data, pm = g.pm, wo = g.work_orders, rl = g.reliability, redraw = () => gate4(root);
    const pc = (v) => v === null || v === undefined ? "—" : `${num(100 * v, 1)}%`;
    const val = (c) => c.check === "report_accepted" ? (c.value || "—") : c.check === "period" ? `${num(c.value, 0)} ${L().t("days")}` : c.check === "mttr_mtbf" ?
      (rl.mttr_min !== null ? `${num(rl.mttr_min, 1)} ${L().t("min")} · ${num(rl.mtbf_h, 1)} ${L().t("h")}` : `${num(rl.wo_mttr_h, 1)} ${L().t("h")}`) : pc(c.value);
    const tgt = (c) => c.target === null || c.target === undefined ? "" : c.check === "period" ? `≥ ${c.target}` : `≥ ${num(100 * c.target, 0)}%`;
    const ST = {on_time: "On time", late: "Late", overdue: "Overdue", missed: "Missed"};
    put(root, h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#maintenance", class: "small"}, "Maintenance"), h("h1", {}, "Monthly maintenance scorecard"),
      h("p", {class: "muted"}, "Gate 4: the plant runs its maintenance from the platform for a month. Planned maintenance is done on time, every breakdown and every job has a work order opened and closed here, MTTR and MTBF come from the breakdowns, and the maintenance manager accepts the monthly report."))),
      h("div", {class: "toolbar"},
        h("label", {class: "field inline"}, h("span", {}, "From"), h("input", {type: "date", value: g4.from, id: "g4-from", onchange: (e) => { g4.from = e.target.value; redraw(); }})),
        h("label", {class: "field inline"}, h("span", {}, "To (not included)"), h("input", {type: "date", value: g4.to, id: "g4-to", onchange: (e) => { g4.to = e.target.value; redraw(); }})),
        h("label", {class: "field inline"}, h("span", {}, "Plant (asset id, optional)"), h("input", {value: g4.asset, id: "g4-asset", class: "mono", size: 10, onchange: (e) => { g4.asset = e.target.value.trim(); redraw(); }}))),
      h("section", {class: `panel gate-verdict ${g.passed ? "pass" : "fail"}`, id: "g4-verdict"},
        h("h2", {}, g.passed ? L().t("Gate 4 passed") : L().t("Gate 4 not passed yet")),
        h("table", {class: "grid compact", id: "g4-checks"}, h("tbody", {}, g.checks.map((c) => h("tr", {"data-check": c.check, class: c.passed ? "ok" : "bad"},
          h("td", {}, h("span", {class: `chip ${c.passed ? "m-ok" : "m-overdue"}`}, c.passed ? L().t("Pass") : L().t("Not yet"))), h("th", {scope: "row"}, CHECK_TEXT[c.check]),
          h("td", {translate: "no"}, val(c)), h("td", {class: "muted", translate: "no", dir: "ltr"}, tgt(c))))))),
      h("div", {class: "report-figs"}, [["Planned maintenance done on time", pc(pm.compliance), `${pm.on_time} / ${pm.due}`, "pm"], ["Work orders opened", num(wo.opened, 0), `${wo.preventive} ${L().t("planned")} · ${wo.corrective} ${L().t("corrective")}`, "opened"],
        ["Breakdowns", num(rl.breakdowns, 0), `${rl.covered} ${L().t("with a work order")}`, "breakdowns"], ["Downtime from breakdowns (min)", num(rl.downtime_min, 0), null, "downtime"],
        ["MTTR (min)", num(rl.mttr_min, 1), null, "mttr"], ["MTBF (h)", num(rl.mtbf_h, 1), null, "mtbf"]].map(([k, v, sub, key]) =>
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, k), h("div", {class: "rfig-val", translate: "no", "data-fig": key}, v), sub ? h("div", {class: "muted small", translate: "no"}, sub) : null))),
      rl.missing.length ? h("section", {class: "panel", id: "g4-missing"}, h("h2", {}, "Breakdowns without a work order"), h("table", {class: "grid compact"}, h("tbody", {}, rl.missing.map((x) => h("tr", {},
        h("td", {translate: "no"}, pick(x, "line")), h("td", {translate: "no"}, `${day(x.start)} ${x.start.slice(11, 16)}`), h("td", {translate: "no"}, `${num(x.seconds / 60, 0)} ${L().t("min")}`),
        h("td", {}, pick(x, "reason"))))))) : null,
      rl.lines.length ? h("section", {class: "panel"}, h("h2", {}, "Lines"), h("table", {class: "grid compact", id: "g4-lines"},
        h("thead", {}, h("tr", {}, ["Line", "Breakdowns", "Downtime (min)", "MTTR (min)", "MTBF (h)", "OEE"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, rl.lines.map((x) => h("tr", {}, h("th", {scope: "row", translate: "no"}, pick(x, "name")), h("td", {translate: "no"}, String(x.breakdowns)),
          h("td", {translate: "no"}, num(x.downtime_min, 0)), h("td", {translate: "no"}, num(x.mttr_min, 1)), h("td", {translate: "no"}, num(x.mtbf_h, 1)), h("td", {translate: "no"}, pc(x.oee))))))) : null,
      rl.assets.length ? h("section", {class: "panel"}, h("h2", {}, "Corrective work orders by equipment"), h("table", {class: "grid compact", id: "g4-assets"},
        h("thead", {}, h("tr", {}, ["Equipment", "Work orders", "Mean time to close (h)", "MTBF (h)"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, rl.assets.map((x) => h("tr", {}, h("th", {scope: "row", translate: "no"}, pick(x, "name")), h("td", {translate: "no"}, String(x.work_orders)),
          h("td", {translate: "no"}, num(x.mttr_h, 1)), h("td", {translate: "no"}, num(x.mtbf_h, 0))))))) : null,
      h("section", {class: "panel"}, h("h2", {}, "Planned maintenance due in the period"), pm.rows.length ? h("table", {class: "grid compact", id: "g4-pm"},
        h("thead", {}, h("tr", {}, ["Work order", "Equipment", "Due", "Done", "Status", "By"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, pm.rows.map((x) => h("tr", {"data-status": x.status}, h("td", {translate: "no"}, `#${x.wo_id} ${pick(x, "title")}`), h("td", {translate: "no"}, pick(x, "asset_name")),
          h("td", {translate: "no"}, day(x.due)), h("td", {translate: "no"}, day(x.done)), h("td", {}, h("span", {class: `chip m-${x.status === "on_time" ? "ok" : x.status === "late" ? "soon" : "overdue"}`}, ST[x.status])),
          h("td", {translate: "no"}, x.by || ""))))) : h("p", {class: "muted"}, "Nothing due in this period.")));
  }

  window.OpcareMaintenance = {route};
})();
