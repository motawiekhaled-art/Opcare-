/* Opcare DAQ – Reports tab (roadmap step 2.4). Shift, daily and monthly reports: pick a period and read the report,
   download it as PDF or Excel in Arabic or English, send it now, look back at the reports already made and sent, and
   (engineers) define reports: figures from tags, tables over the assets of a template, alarms, work orders and meter
   rounds, and who receives them by e-mail and WhatsApp. Plain JavaScript, no build step. */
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
    kids.flat(Infinity).forEach((c) => { if (c !== null && c !== undefined && c !== false && c !== "") e.append(c instanceof Node ? c : String(c)); });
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
  const L = () => window.OpcareI18n || {t: (s) => s, pick: (o, k) => o?.[k], rtl: false, locale: undefined};
  const pick = (o, k) => (o && (L().pick(o, k) || o[k])) || "";
  const enc = (s) => encodeURIComponent(s);
  const PERIOD_TEXT = {shift: "Shift report", day: "Daily report", month: "Monthly report"};
  const AGG_TEXT = {avg: "Average", min: "Lowest", max: "Highest", first: "First", last: "Last", delta: "Increase of a counter (meter)", energy: "Rate × hours (kW → kWh)",
    hours: "Running hours (on/off)", starts: "Starts (on/off)"};
  const SECTION_TEXT = {figures: "Figures", table: "Table of assets", alarms: "Alarms", workorders: "Work orders", readings: "Meter rounds", pilot: "Uptime and use", carbon: "Greenhouse gases", maintenance: "Maintenance scorecard"};
  const KIND_TEXT = {down: "platform not running", no_data: "no data arriving", sources: "sources disconnected"};
  // a percentage reads "99.64 %" in both languages: a left-to-right island (LRI…PDI), without the Arabic locale's direction marks
  const pct = (v) => v === null || v === undefined ? "—" : `\u2066${v.toLocaleString(L().locale || undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2}).replace(/[\u061C\u200E\u200F]/g, "")} %\u2069`;
  const PRIO = ["critical", "high", "medium", "low"];
  const fmt = (v, d) => {
    if (v === null || v === undefined) return "—";
    if (typeof v !== "number") return String(v);
    const dec = d ?? (Number.isInteger(v) ? 0 : 2);
    return v.toLocaleString(L().locale || undefined, {minimumFractionDigits: dec, maximumFractionDigits: dec});
  };
  const yesterday = () => { const d = new Date(Date.now() - 86400000); return d.toISOString().slice(0, 10); };
  const today = () => new Date().toISOString().slice(0, 10);
  const lastMonth = () => { const d = new Date(); d.setDate(0); return d.toISOString().slice(0, 7); };

  const st = {reports: [], timezone: "", report: null, period: {}, doc: null, runs: [], form: null, error: null, refs: null};

  async function route(hash) {
    const root = $("view-reports");
    if (!root) return;
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }    // the role decides what is offered
    if (hash === "#pilot-gate") return gate(root);
    if (hash === "#acceptance-gate") return acceptanceGate(root);
    if (hash === "#launch-gate") return window.OpcareLaunch?.render(root);
    if (hash === "#phase9-gate") return window.OpcareGate9?.render(root);
    if (hash === "#report-new") return edit(root, null);
    let m = hash.match(/^#report-edit-(.+)$/);
    if (m) return edit(root, decodeURIComponent(m[1]));
    m = hash.match(/^#report-run-(.+)$/);
    if (m) return showRun(root, decodeURIComponent(m[1]));
    m = hash.match(/^#report-(.+)$/);
    if (m) return open(root, decodeURIComponent(m[1]));
    return list(root);
  }

  // ------------------------------------------------------------------ the list
  async function list(root) {
    const r = await api("/api/reports");
    if (!r.ok) throw new Error(msg(r));
    st.reports = r.data.reports;
    st.timezone = r.data.timezone;
    const runs = (await api("/api/report-runs")).data?.runs || [];
    put(root, 
      h("div", {class: "page-head"},
        h("div", {}, h("h1", {}, "Reports"), h("p", {class: "muted"}, "Shift, daily and monthly reports from history, alarms and field work. Open one to read it, download it or send it.")),
        h("div", {class: "actions"}, can("engineer") ? h("a", {class: "btn primary", href: "#report-new", id: "report-new"}, "New report") : null)),
      h("div", {class: "report-cards"}, h("a", {class: "panel report-card gate-card", href: "#pilot-gate", id: "pilot-gate-card"},
        h("b", {}, "Pilot monitoring (Gate 2)"), h("div", {class: "muted small"}, "Uptime and daily use, measured by the platform itself")),
        h("a", {class: "panel report-card gate-card", href: "#acceptance-gate", id: "acceptance-gate-card"},
          h("b", {}, "Report acceptance (Gate 3)"), h("div", {class: "muted small"}, "The customer accepts each monthly energy and carbon report")),
        can("admin") && !window.opcareMe?.tenant ? h("a", {class: "panel report-card gate-card", href: "#launch-gate", id: "launch-gate-card"},
          h("b", {}, "Product launch (Gate 7)"), h("div", {class: "muted small"}, "Release, IEC 62443 audit, first paying customer, certified partners")) : null,
        can("admin") && !window.opcareMe?.tenant ? h("a", {class: "panel report-card gate-card", href: "#phase9-gate", id: "phase9-gate-card"},
          h("b", {}, "Phase 9 done (Gate 9)"), h("div", {class: "muted small"}, "A day of operation, 300 residents at once, the security review of the new surfaces")) : null),
      st.reports.length ? h("div", {class: "report-cards"}, st.reports.map((x) => h("div", {class: "panel report-card", "data-report": x.report_id},
        h("a", {class: "report-open", href: `#report-${enc(x.report_id)}`}, h("b", {translate: "no"}, pick(x, "name"))),
        h("div", {class: "muted small"}, PERIOD_TEXT[x.period], x.enabled && (x.delivery.people.length || x.delivery.rotas.length) ? [" · ", sendText(x)] : [" · ", h("span", {}, "made on request")]),
        x.last_run ? h("div", {class: "small"}, h("span", {}, "Last made"), " ", h("span", {translate: "no"}, new Date(x.last_run.created).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})),
          h("span", {class: "muted"}, ` · ${x.last_run.delivery.filter((d) => d.status === "queued").length} `), h("span", {class: "muted"}, "message(s)")) : null,
        can("engineer") ? h("a", {class: "small", href: `#report-edit-${enc(x.report_id)}`}, "Edit") : null)))
        : h("div", {class: "panel"}, h("p", {class: "muted"}, can("engineer") ? "No reports yet. Define the first one with New report." : "No reports yet.")),
      runs.length ? h("section", {class: "panel"}, h("h2", {}, "Reports made"), runsTable(runs.slice(0, 30))) : null);
  }
  function sendText(x) {
    if (x.period === "shift") return h("span", {}, "sent 15 minutes after each shift");
    if (x.period === "day") return h("span", {}, h("span", {}, "sent every day at"), " ", h("span", {translate: "no"}, x.send_at));
    return h("span", {}, h("span", {}, "sent on the 1st at"), " ", h("span", {translate: "no"}, x.send_at));
  }
  function runsTable(runs) {
    const name = (rid) => pick(st.reports.find((x) => x.report_id === rid) || {name: rid}, "name");
    return h("table", {class: "grid compact", id: "report-runs"},
      h("thead", {}, h("tr", {}, ["Report", "Period from", "Made", "How", "Messages"].map((x) => h("th", {scope: "col"}, x)))),
      h("tbody", {}, runs.map((x) => h("tr", {"data-run": x.run_id},
        h("td", {}, h("a", {href: `#report-run-${enc(x.run_id)}`, translate: "no"}, name(x.report_id))),
        h("td", {translate: "no"}, new Date(x.from).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})),
        h("td", {translate: "no"}, new Date(x.created).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})),
        h("td", {}, x.trigger === "schedule" ? "on schedule" : "by hand"),
        h("td", {class: "num"}, String(x.delivery.filter((d) => d.status === "queued").length))))));
  }

  // ------------------------------------------------------------------ one report: a period, the report, files, send
  async function open(root, rid) {
    const r = await api(`/api/reports/${enc(rid)}`);
    if (!r.ok) throw new Error(msg(r));
    st.report = r.data;
    if (st.period.rid !== rid) st.period = {rid, day: st.report.period === "day" ? yesterday() : today(), shift: 0, month: lastMonth()};
    const p = st.period, rep = st.report;
    const q = () => rep.period === "month" ? `month=${p.month}` : rep.period === "shift" ? `day=${p.day}&shift=${p.shift}` : `day=${p.day}`;
    const picker = h("form", {class: "report-period", id: "report-period", onsubmit: async (e) => { e.preventDefault(); await show(); }},
      rep.period === "month"
        ? h("label", {class: "field"}, h("span", {}, "Month"), h("input", {type: "month", id: "report-month", value: p.month, onchange: (e) => { p.month = e.target.value; }}))
        : h("label", {class: "field"}, h("span", {}, rep.period === "shift" ? "Shift starting on" : "Day"), h("input", {type: "date", id: "report-day", value: p.day, onchange: (e) => { p.day = e.target.value; }})),
      rep.period === "shift" ? h("label", {class: "field"}, h("span", {}, "Shift"), h("select", {id: "report-shift", onchange: (e) => { p.shift = Number(e.target.value); }},
        rep.shifts.map((sh, i) => h("option", {value: i, selected: i === p.shift ? true : undefined, translate: "no"}, `${pick(sh, "name")} ${sh.from}–${sh.to}`)))) : null,
      h("button", {type: "submit", class: "btn primary", id: "report-show"}, "Show"));
    const files = h("div", {class: "actions report-files"},
      ["pdf", "xlsx"].map((fmtx) => ["ar", "en"].map((lang) => h("button", {type: "button", class: "btn ghost small", "data-file": `${fmtx}-${lang}`,
        onclick: () => download(`/api/reports/${enc(rid)}/file?format=${fmtx}&lang=${lang}&${q()}`, `${rid}-${(p.day || p.month)}.${fmtx}`)},
        fileLabel(fmtx, lang)))),
      can("engineer") && (rep.delivery.people.length || rep.delivery.rotas.length) ? h("button", {type: "button", class: "btn", id: "report-send", onclick: async () => {
        const body = rep.period === "month" ? {month: p.month} : {day: p.day, shift: p.shift};
        const s = await api(`/api/reports/${enc(rid)}/send`, "POST", body);
        if (!s.ok) { toast(msg(s), "error"); return; }
        const n = s.data.delivery.filter((d) => d.status === "queued").length;
        toast(L().t("Sent to {n} address(es).", {n}));
      }}, "Send now") : null);
    const out = h("div", {id: "report-doc"}, h("p", {class: "muted"}, "Loading…"));
    put(root, 
      h("div", {class: "page-head"},
        h("div", {}, h("a", {href: "#reports", class: "small"}, "Reports"), h("h1", {translate: "no"}, pick(rep, "name")),
          h("p", {class: "muted keep"}, PERIOD_TEXT[rep.period], " · ", h("span", {}, "times in"), " ", h("span", {translate: "no"}, st.timezone))),
        can("engineer") ? h("div", {class: "actions"}, h("a", {class: "btn ghost", href: `#report-edit-${enc(rid)}`}, "Edit")) : null),
      h("div", {class: "panel report-toolbar"}, picker, files), out);
    async function show() {
      put(out, h("p", {class: "muted"}, "Loading…"));
      const d = await api(`/api/reports/${enc(rid)}/view?${q()}`);
      if (!d.ok) { put(out, h("div", {class: "error", role: "alert"}, msg(d))); return; }
      st.doc = d.data;
      put(out, render(d.data));
    }
    await show();
  }
  const fileLabel = (f, lang) => [f === "pdf" ? h("span", {translate: "no"}, "PDF") : h("span", {}, "Excel"), h("span", {translate: "no"}, " · "),
    h("span", {translate: "no", lang}, lang === "ar" ? "عربي" : "English")];
  async function download(url, name) {
    const res = await fetch(url, {headers: {"Authorization": `Bearer ${token()}`}});
    if (!res.ok) { let m = `HTTP ${res.status}`; try { m = (await res.json()).error.message; } catch (e) { /* */ } toast(m, "error"); return; }
    const blob = await res.blob();
    const a = h("a", {href: URL.createObjectURL(blob), download: name});
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  }
  async function showRun(root, run) {
    const r = await api(`/api/report-runs/${enc(run)}`);
    if (!r.ok) throw new Error(msg(r));
    const d = r.data.doc;
    put(root, 
      h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#reports", class: "small"}, "Reports"), h("h1", {translate: "no"}, pick(d, "name")),
        h("p", {class: "muted keep"}, h("span", {}, "Made"), " ", h("span", {translate: "no"}, new Date(r.data.created).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})),
          " · ", r.data.trigger === "schedule" ? "on schedule" : "by hand")),
        h("div", {class: "actions"}, ["pdf", "xlsx"].map((f) => ["ar", "en"].map((lang) => h("button", {type: "button", class: "btn ghost small",
          onclick: () => download(`/api/report-runs/${enc(run)}/file?format=${f}&lang=${lang}`, `${d.report_id}-${d.period.from.slice(0, 10)}.${f}`)},
          fileLabel(f, lang)))))),
      render(d),
      can("engineer") ? await askAcceptance(run) : null,
      r.data.delivery.length ? h("section", {class: "panel"}, h("h2", {}, "Sent to"), h("ul", {class: "plain"}, r.data.delivery.map((x) =>
        h("li", {}, h("span", {translate: "no"}, x.person_id), ` · ${x.channel} · `, x.status === "queued" ? "sent" : h("span", {class: "muted"}, x.reason || x.status))))) : null);
  }

  // ------------------------------------------------------------------ the report itself (HTML, in the page's language)
  const clean = (kids) => kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false && k !== "");
  const add = (el, ...kids) => el.append(...clean(kids));          // Element.append(null) would show the word "null"
  const put = (el, ...kids) => el.replaceChildren(...clean(kids));
  function render(d) {
    const box = h("article", {class: "report-doc", "data-report-doc": d.report_id});
    add(box, h("header", {class: "report-head"}, h("h2", {translate: "no"}, pick(d.period, "label")),
      h("div", {class: "muted small"}, h("span", {translate: "no"}, pick(d, "site")))));
    for (const s of d.sections) {
      const sec = h("section", {class: "panel report-sec", "data-sec": s.type}, h("h3", {translate: "no"}, pick(s, "title") || L().t(SECTION_TEXT[s.type])));
      if (s.type === "figures") {
        add(sec, h("div", {class: "report-figs"}, s.items.map((it) => h("div", {class: "rfig", "data-tag": it.tag},
          h("div", {class: "rfig-label", translate: "no"}, pick(it, "label")),
          h("div", {class: "rfig-val", translate: "no"}, it.value === null ? h("span", {class: "muted"}, L().t("no data")) : [fmt(it.value, it.decimals), it.unit ? h("small", {}, ` ${it.unit}`) : null])))));
      } else if (s.type === "table") {
        add(sec, h("div", {class: "table-wrap"}, h("table", {class: "grid compact report-table"},
          h("thead", {}, h("tr", {}, h("th", {scope: "col"}, "Asset"), s.columns.map((c) => h("th", {scope: "col", class: "num", translate: "no"}, pick(c, "label"), c.unit ? ` (${c.unit})` : "")))),
          h("tbody", {}, s.rows.map((r) => h("tr", {"data-asset": r.asset_id}, h("td", {translate: "no"}, pick(r, "name")),
            r.values.map((v, k) => h("td", {class: "num", translate: "no"}, fmt(v, s.columns[k].decimals)))))),
          s.total && s.total.some((v) => v !== null) ? h("tfoot", {}, h("tr", {}, h("th", {scope: "row"}, s.count > s.rows.length ? L().t("Total of all {n}", {n: s.count}) : L().t("Total")),
            s.total.map((v, k) => h("td", {class: "num", translate: "no"}, v === null ? "" : fmt(v, s.columns[k].decimals))))) : null)));
        if (!s.rows.length) add(sec, h("p", {class: "muted"}, "Nothing in this period."));
      } else if (s.type === "alarms") {
        add(sec, h("div", {class: "report-figs"}, [...PRIO, "all"].map((p) => h("div", {class: `rfig${p !== "all" ? " p-" + p : ""}`},
          h("div", {class: "rfig-label"}, {critical: "Critical", high: "High", medium: "Medium", low: "Low", all: "All"}[p]),
          h("div", {class: "rfig-val"}, String(p === "all" ? s.total : s.by_priority[p] || 0))))),
          h("p", {class: "small"}, h("span", {}, "Average time to acknowledge"), ": ", h("b", {translate: "no"}, s.mean_ack_min === null ? "—" : fmt(s.mean_ack_min, 1)), " ",
            s.mean_ack_min === null ? null : h("span", {}, "minutes"), " · ", h("span", {}, "Still active at the end"), ": ", h("b", {}, String(s.standing))),
          s.top.length ? h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, h("th", {scope: "col"}, "Most frequent"), h("th", {scope: "col", class: "num"}, "Times"))),
            h("tbody", {}, s.top.map((a) => h("tr", {}, h("td", {}, h("span", {class: `prio p-${a.priority}`}, a.priority), " ", h("span", {translate: "no"}, pick(a, "message"))),
              h("td", {class: "num"}, String(a.count)))))) : null);
      } else if (s.type === "workorders") {
        add(sec, h("div", {class: "report-figs"}, [["Opened", s.opened], ["Closed", s.closed], ["Open at the end", s.open_at_end]].map(([k, v]) =>
          h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, k), h("div", {class: "rfig-val"}, String(v))))),
          s.items.length ? h("table", {class: "grid compact"}, h("tbody", {}, s.items.map((w) => h("tr", {},
            h("td", {translate: "no"}, `#${w.wo_id} ${w.title}`), h("td", {translate: "no"}, pick(w, "asset_name")), h("td", {}, {open: "Open", in_progress: "In progress", done: "Done", cancelled: "Cancelled"}[w.state]),
            h("td", {translate: "no"}, w.assignee || ""))))) : null);
      } else if (s.type === "pilot") {
        add(sec, h("div", {class: "report-figs"},
          h("div", {class: `rfig ${s.uptime !== null && s.uptime >= s.target ? "ok" : "bad"}`}, h("div", {class: "rfig-label"}, "Uptime"), h("div", {class: "rfig-val", translate: "no"}, pct(s.uptime)),
            h("div", {class: "muted small"}, h("span", {}, "target"), " ", h("span", {translate: "no"}, `${s.target} %`))),
          h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Platform running"), h("div", {class: "rfig-val", translate: "no"}, pct(s.platform_up))),
          h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Down or without data"), h("div", {class: "rfig-val", translate: "no"}, String(s.downtime_minutes), " ", h("small", {}, L().t("minutes")))),
          h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Days used"), h("div", {class: "rfig-val", translate: "no"}, String(s.days_used)))),
          h("p", {class: "small"}, h("span", {}, "People who used it"), ": ", h("span", {translate: "no"}, s.people.join(", ") || "—")),
          outagesTable(s.outages));
      } else if (s.type === "maintenance") {
        const pm = s.pm, wo = s.work_orders || {}, rl = s.reliability || {};
        const pc = (v) => v === null || v === undefined ? "—" : `${fmt(100 * v, 1)}%`;
        add(sec, !pm ? h("p", {class: "muted"}, "Nothing in this period.") : [
          h("div", {class: "report-figs", "data-maint": "figs"}, [["Planned maintenance done on time", pc(pm.compliance), `${pm.on_time} / ${pm.due}`],
            ["Work orders closed in the platform", pc(wo.closed_in_platform), `${wo.done} / ${wo.opened}`],
            ["Breakdowns with a work order", rl.breakdowns ? `${rl.covered} / ${rl.breakdowns}` : "—", null],
            ["MTTR (min)", fmt(rl.mttr_min, 1), null], ["MTBF (h)", fmt(rl.mtbf_h, 1), null], ["Downtime from breakdowns (min)", fmt(rl.downtime_min, 0), null]]
            .map(([k, v, sub]) => h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, k), h("div", {class: "rfig-val", translate: "no"}, v), sub ? h("div", {class: "muted small", translate: "no"}, sub) : null))),
          (s.pm_late || []).length ? h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Job", "Asset", "Due", "Status"].map((x) => h("th", {scope: "col"}, x)))),
            h("tbody", {}, s.pm_late.map((r) => h("tr", {}, h("td", {translate: "no"}, `#${r.wo_id} ${pick(r, "title")}`), h("td", {translate: "no"}, pick(r, "asset_name")),
              h("td", {translate: "no"}, r.due.slice(0, 10)), h("td", {}, L().t({late: "Late", overdue: "Overdue", missed: "Missed"}[r.status] || r.status)))))) : null]);
      } else if (s.type === "carbon") {
        const tt = s.totals;
        add(sec, !tt ? h("p", {class: "muted"}, "Nothing in this period.") : [
          h("div", {class: "report-figs", "data-carbon": "totals"}, [["Scope 1", tt.scope1], ["Scope 2, location-based", tt.scope2_location], ["Scope 2, market-based", tt.scope2_market],
            ["Scope 3 (residents)", tt.scope3]].map(([k, v]) => h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, k), h("div", {class: "rfig-val", translate: "no"}, fmt(v, 2)),
              h("div", {class: "muted small"}, "t CO₂e")))),
          s.sources.length ? h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Source", "Activity", "t CO₂e"].map((x) => h("th", {scope: "col"}, x)))),
            h("tbody", {}, s.sources.slice(0, 10).map((x) => h("tr", {}, h("td", {translate: "no"}, pick(x, "name")), h("td", {class: "num", translate: "no"}, `${fmt(x.activity, 0)} ${x.unit || ""}`),
              h("td", {class: "num", translate: "no"}, fmt(x.co2e_t, 2)))))) : null,
          (s.memo || []).map((m) => h("p", {class: "small"}, h("span", {}, "Memo (not subtracted)"), ": ", h("span", {translate: "no"}, `${pick(m, "label")} ${fmt(m.co2e_t, 2)} t CO₂e`)))]);
      } else if (s.type === "readings") {
        add(sec, s.items.length ? h("table", {class: "grid compact"},
          h("thead", {}, h("tr", {}, ["Asset", "Reading", "Value", "When", "By"].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, s.items.map((x) => h("tr", {}, h("td", {translate: "no"}, pick(x, "asset_name")), h("td", {translate: "no"}, pick(x, "label")),
            h("td", {class: "num", translate: "no"}, `${fmt(x.value)} ${x.unit || ""}`), h("td", {translate: "no"}, x.time_label), h("td", {translate: "no"}, x.by))))) : h("p", {class: "muted"}, "Nothing in this period."));
      }
      add(box, sec);
    }
    return box;
  }

  function outagesTable(list) {
    if (!list.length) return h("p", {class: "muted small"}, "No outages.");
    return h("table", {class: "grid compact", id: "outages"}, h("thead", {}, h("tr", {}, ["From", "Minutes", "What went wrong"].map((x) => h("th", {scope: "col"}, x)))),
      h("tbody", {}, list.map((o) => h("tr", {"data-outage": o.kind}, h("td", {translate: "no"}, o.local || o.start), h("td", {class: "num"}, String(o.minutes)),
        h("td", {}, KIND_TEXT[o.kind])))));
  }

  // ------------------------------------------------------------------ Gate 2: the pilot's uptime and daily use
  async function gate(root) {
    const r = await api("/api/pilot");
    if (!r.ok) throw new Error(msg(r));
    const g = r.data, v = g.verdict, s = g.settings;
    const set = {start: s.start || "", days: s.days, target: s.target, source_share: s.source_share};
    const settings = can("admin") ? h("form", {class: "panel report-period", id: "pilot-settings", onsubmit: async (e) => {
      e.preventDefault();
      const x = await api("/api/pilot", "PUT", {...set, start: set.start || null});
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(L().t("Saved.")); gate(root);
    }},
      h("label", {class: "field"}, h("span", {}, "First day of the pilot"), h("input", {type: "date", id: "pilot-start", value: set.start, onchange: (e) => { set.start = e.target.value; }})),
      h("label", {class: "field"}, h("span", {}, "Days"), h("input", {type: "number", min: 1, max: 366, value: set.days, style: "width:6em", onchange: (e) => { set.days = Number(e.target.value); }})),
      h("label", {class: "field"}, h("span", {}, "Uptime target (%)"), h("input", {type: "number", min: 50, max: 100, step: 0.1, value: set.target, style: "width:6em", onchange: (e) => { set.target = Number(e.target.value); }})),
      h("label", {class: "field"}, h("span", {}, "Sources that must be connected (%)"), h("input", {type: "number", min: 0, max: 100, value: set.source_share, style: "width:6em", onchange: (e) => { set.source_share = Number(e.target.value); }})),
      h("button", {type: "submit", class: "btn primary"}, "Save")) : null;
    const head = h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#reports", class: "small"}, "Reports"), h("h1", {}, "Pilot monitoring (Gate 2)"),
      h("p", {class: "muted"}, "Gate 2: a 30-day pilot at a customer, uptime of at least 99.5 % and the platform used every day. Measured here, minute by minute: a minute is good when the platform runs, values arrive and enough sources are connected.")));
    if (!g.started) { put(root, head, settings, h("div", {class: "panel"}, h("p", {class: "muted"}, "Nothing measured yet: the first minute is recorded a minute after the platform starts."))); return; }
    const status = v.passed ? ["Passed", "ok"] : !v.complete ? (v.on_track ? ["On track", "ok"] : ["Behind", "bad"]) : ["Not passed", "bad"];
    put(root, head, settings,
      h("section", {class: "panel"},
        h("div", {class: "report-figs", id: "gate-verdict"},
          h("div", {class: `rfig ${status[1]}`}, h("div", {class: "rfig-label"}, "Gate 2"), h("div", {class: "rfig-val", id: "gate-status"}, status[0]),
            h("div", {class: "muted small"}, h("span", {translate: "no"}, `\u2066${v.days_measured} / ${v.days_total}\u2069`), " ", h("span", {}, "days measured"))),
          h("div", {class: `rfig ${v.uptime_ok ? "ok" : "bad"}`}, h("div", {class: "rfig-label"}, "Uptime"), h("div", {class: "rfig-val", id: "gate-uptime", translate: "no"}, pct(v.uptime)),
            h("div", {class: "muted small"}, h("span", {}, "target"), " ", h("span", {translate: "no"}, `${v.target} %`))),
          h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Down or without data"), h("div", {class: "rfig-val", translate: "no"}, String(v.downtime_minutes), " ", h("small", {}, L().t("minutes"))),
            h("div", {class: "muted small"}, h("span", {}, "allowed in the pilot"), " ", h("span", {translate: "no"}, String(v.allowed_downtime_minutes)), " ", h("span", {}, "minutes"))),
          h("div", {class: `rfig ${v.used_daily ? "ok" : "bad"}`}, h("div", {class: "rfig-label"}, "Used every day"), h("div", {class: "rfig-val", id: "gate-used", translate: "no"}, `\u2066${v.days_used} / ${v.days_measured}\u2069`))),
        h("p", {class: "muted small"}, h("span", {}, "From"), " ", h("span", {translate: "no"}, new Date(g.from).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})), " ",
          h("span", {}, "to"), " ", h("span", {translate: "no"}, new Date(g.to).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})))),
      h("section", {class: "panel"}, h("h2", {}, "Day by day"), h("div", {class: "table-wrap"}, h("table", {class: "grid compact", id: "gate-days"},
        h("thead", {}, h("tr", {}, ["Day", "Uptime", "Platform running", "People", "Changes made"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, g.days.filter((d) => !d.future).map((d) => h("tr", {"data-day": d.day, class: d.uptime !== null && d.uptime < v.target ? "bad" : ""},
          h("td", {translate: "no"}, new Date(d.day + "T12:00:00").toLocaleDateString(L().locale, {weekday: "short", day: "numeric", month: "short"})),
          h("td", {class: "num", translate: "no"}, pct(d.uptime)), h("td", {class: "num", translate: "no"}, pct(d.platform_up)),
          h("td", {translate: "no"}, d.people.length ? d.people.join(", ") : h("span", {class: "muted"}, "—")),
          h("td", {class: "num"}, String(d.actions)))))))),
      h("section", {class: "panel"}, h("h2", {}, "Outages (2 minutes or more)"), outagesTable(g.outages.slice().reverse())));
  }

  // ------------------------------------------------------------------ define a report (engineers)
  async function refs() {
    if (st.refs) return st.refs;
    const [tpl, people, rotas, tags] = await Promise.all([api("/api/templates"), api("/api/notify/people"), api("/api/notify/rotas"), api("/api/tags?limit=20000")]);
    st.refs = {templates: tpl.data?.templates || [], people: people.data?.people || people.data || [], rotas: rotas.data?.rotas || rotas.data || [],
      tags: (tags.data?.tags || tags.data || []).map((t) => t.tag_id), roles: {}};
    return st.refs;
  }
  async function rolesOf(tid) {
    const R = await refs();
    if (!R.roles[tid]) { const r = await api(`/api/templates/${enc(tid)}`); R.roles[tid] = (r.data?.roles || []).map((x) => x.role); }
    return R.roles[tid];
  }
  async function edit(root, rid) {
    if (!can("engineer")) { put(root, h("div", {class: "panel"}, h("p", {}, "Only engineers define reports."))); return; }
    const R = await refs();
    if (!st.form || st.form._rid !== rid) {
      if (rid) {
        const r = await api(`/api/reports/${enc(rid)}`);
        if (!r.ok) throw new Error(msg(r));
        st.form = {...JSON.parse(JSON.stringify(r.data)), _rid: rid, _mode: "edit"};
      } else {
        st.form = {_rid: null, _mode: "add", report_id: "", name: "", name_ar: "", period: "day", send_at: "07:00", enabled: true,
          shifts: [{name: "Morning", name_ar: "الصباحية", from: "06:00", to: "14:00"}, {name: "Evening", name_ar: "المسائية", from: "14:00", to: "22:00"}, {name: "Night", name_ar: "الليلية", from: "22:00", to: "06:00"}],
          sections: [{type: "figures", title: "Key figures", title_ar: "الأرقام الرئيسية", items: []}, {type: "alarms", title: "Alarms", title_ar: "الإنذارات"}],
          delivery: {people: [], rotas: [], channels: ["email"], formats: ["pdf"]}};
      }
      st.error = null;
    }
    for (const s of st.form.sections) if (s.type === "table" && s.template) await rolesOf(s.template);
    renderForm(root);
  }
  function renderForm(root) {
    const f = st.form, R = st.refs;
    const field = (label, input) => h("label", {class: "field"}, h("span", {}, label), input);
    const inp = (obj, key, attrs = {}) => h("input", {value: obj[key] ?? "", ...attrs, oninput: (e) => { obj[key] = attrs.type === "number" ? (e.target.value === "" ? null : Number(e.target.value)) : e.target.value; }});
    const redraw = () => renderForm(root);
    const tagList = h("datalist", {id: "report-tags"}, R.tags.slice(0, 5000).map((t) => h("option", {value: t})));
    const sectionBox = (s, i) => {
      const head = h("div", {class: "rsec-head"}, h("b", {}, L().t(SECTION_TEXT[s.type])),
        h("div", {class: "actions"},
          i > 0 ? h("button", {type: "button", class: "btn ghost small", "aria-label": "Move up", onclick: () => { f.sections.splice(i - 1, 0, f.sections.splice(i, 1)[0]); redraw(); }}, "↑") : null,
          h("button", {type: "button", class: "btn ghost small", onclick: () => { f.sections.splice(i, 1); redraw(); }}, "Remove")));
      const titles = h("div", {class: "form-grid"}, field("Title", inp(s, "title")), field("Title in Arabic", inp(s, "title_ar", {dir: "rtl"})));
      let body = null;
      if (s.type === "figures") {
        body = h("div", {}, h("table", {class: "grid compact rsec-items"},
          h("thead", {}, h("tr", {}, ["Label", "Label in Arabic", "Tag", "How", "Unit", "Decimals", ""].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, s.items.map((it, j) => h("tr", {},
            h("td", {}, inp(it, "label", {"aria-label": "Label"})), h("td", {}, inp(it, "label_ar", {dir: "rtl", "aria-label": "Label in Arabic"})),
            h("td", {}, inp(it, "tag", {list: "report-tags", "aria-label": "Tag", class: "mono"})),
            h("td", {}, h("select", {"aria-label": "How", onchange: (e) => { it.agg = e.target.value; }}, Object.keys(AGG_TEXT).map((a) => h("option", {value: a, selected: it.agg === a ? true : undefined}, AGG_TEXT[a])))),
            h("td", {}, inp(it, "unit", {size: 6, "aria-label": "Unit"})), h("td", {}, inp(it, "decimals", {type: "number", min: 0, max: 4, style: "width:4.5em", "aria-label": "Decimals"})),
            h("td", {}, h("button", {type: "button", class: "btn ghost small", onclick: () => { s.items.splice(j, 1); redraw(); }}, "×")))))),
          h("button", {type: "button", class: "btn ghost small", "data-add-figure": i, onclick: () => { s.items.push({label: "", label_ar: "", tag: "", agg: "avg", unit: "", decimals: null}); redraw(); }}, "Add a figure"));
      } else if (s.type === "table") {
        const roles = R.roles[s.template] || [];
        body = h("div", {},
          h("div", {class: "form-grid"},
            field("Rows: every asset of the template", h("select", {onchange: async (e) => { s.template = e.target.value; await rolesOf(s.template); redraw(); }},
              h("option", {value: ""}, "— choose —"), R.templates.map((t) => h("option", {value: t.template_id, selected: s.template === t.template_id ? true : undefined}, `${t.name} (${t.used_by})`)))),
            field("Only under (asset id, optional)", inp(s, "parent", {class: "mono"})),
            field("Sort by column (0 = by name)", inp(s, "sort", {type: "number", min: 0, max: 8})),
            field("Show the first (optional)", inp(s, "top", {type: "number", min: 1, max: 1000}))),
          h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Column", "In Arabic", "Role", "How", "Unit", "Decimals", ""].map((x) => h("th", {scope: "col"}, x)))),
            h("tbody", {}, (s.columns || []).map((c, j) => h("tr", {},
              h("td", {}, inp(c, "label")), h("td", {}, inp(c, "label_ar", {dir: "rtl"})),
              h("td", {}, h("select", {onchange: (e) => { c.role = e.target.value; }}, h("option", {value: ""}, "—"), roles.map((x) => h("option", {value: x, selected: c.role === x ? true : undefined}, x)))),
              h("td", {}, h("select", {onchange: (e) => { c.agg = e.target.value; }}, Object.keys(AGG_TEXT).map((a) => h("option", {value: a, selected: c.agg === a ? true : undefined}, AGG_TEXT[a])))),
              h("td", {}, inp(c, "unit", {size: 6})), h("td", {}, inp(c, "decimals", {type: "number", min: 0, max: 4, style: "width:4.5em"})),
              h("td", {}, h("button", {type: "button", class: "btn ghost small", onclick: () => { s.columns.splice(j, 1); redraw(); }}, "×")))))),
          h("button", {type: "button", class: "btn ghost small", onclick: () => { (s.columns = s.columns || []).push({label: "", label_ar: "", role: "", agg: "delta", unit: "", decimals: null}); redraw(); }}, "Add a column"));
      }
      if (s.type === "maintenance") body = h("div", {class: "form-grid"}, field("Only under (asset id, optional)", inp(s, "asset", {class: "mono"})));
      return h("div", {class: "rsec", "data-section": i}, head, titles, body);
    };
    const checks = (list, sel, key, text) => h("div", {class: "people-pick"}, list.map((x) => h("label", {class: "check"},
      h("input", {type: "checkbox", checked: sel.includes(x[key]) ? true : undefined, onchange: (e) => { const a = sel.filter((v) => v !== x[key]); if (e.target.checked) a.push(x[key]); sel.splice(0, sel.length, ...a); }}),
      " ", h("span", {translate: "no"}, text(x)))));
    put(root, 
      h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#reports", class: "small"}, "Reports"), h("h1", {}, f._mode === "add" ? "New report" : L().t("Edit {name}", {name: f.name})))),
      tagList,
      h("form", {class: "panel asset-form", id: "report-form", onsubmit: async (e) => {
        e.preventDefault();
        const doc = JSON.parse(JSON.stringify(f));
        delete doc._rid; delete doc._mode;
        const r = f._mode === "add" ? await api("/api/reports", "POST", doc) : await api(`/api/reports/${enc(f._rid)}`, "PUT", doc);
        if (!r.ok) { st.error = r.data?.error?.details?.length > 1 ? r.data.error.details.join(" · ") : msg(r); redraw(); return; }
        toast(L().t("{name} saved.", {name: r.data.name})); st.form = null; location.hash = `#report-${enc(r.data.report_id)}`;
      }},
        h("div", {class: "form-grid"},
          f._mode === "add" ? field("Id (letters, digits, dashes)", inp(f, "report_id", {required: true, pattern: "[a-z0-9][a-z0-9-]*", class: "mono", id: "rf-id"})) : null,
          field("Name", inp(f, "name", {required: true, id: "rf-name"})), field("Name in Arabic", inp(f, "name_ar", {dir: "rtl", id: "rf-name-ar"})),
          field("Period", h("select", {id: "rf-period", onchange: (e) => { f.period = e.target.value; redraw(); }}, Object.keys(PERIOD_TEXT).map((p) => h("option", {value: p, selected: f.period === p ? true : undefined}, PERIOD_TEXT[p])))),
          f.period !== "shift" ? field(f.period === "day" ? "Send the day's report at (next morning)" : "Send on the 1st at", inp(f, "send_at", {type: "time", id: "rf-send-at"})) : null),
        f.period === "shift" ? h("fieldset", {}, h("legend", {}, "Shifts (on the hour)"), f.shifts.map((sh, i) => h("div", {class: "form-grid"},
          field("Name", inp(sh, "name")), field("In Arabic", inp(sh, "name_ar", {dir: "rtl"})), field("From", inp(sh, "from", {type: "time", step: 3600})), field("To", inp(sh, "to", {type: "time", step: 3600})),
          h("button", {type: "button", class: "btn ghost small", onclick: () => { f.shifts.splice(i, 1); redraw(); }}, "Remove"))),
          f.shifts.length < 6 ? h("button", {type: "button", class: "btn ghost small", onclick: () => { f.shifts.push({name: "", name_ar: "", from: "08:00", to: "20:00"}); redraw(); }}, "Add a shift") : null) : null,
        h("h2", {}, "What it shows"),
        f.sections.map(sectionBox),
        h("div", {class: "actions"}, Object.keys(SECTION_TEXT).map((t) => h("button", {type: "button", class: "btn ghost small", "data-add-section": t, onclick: () => {
          f.sections.push(t === "figures" ? {type: t, title: "", title_ar: "", items: []} : t === "table" ? {type: t, title: "", title_ar: "", template: "", columns: [], sort: 1, desc: true} : {type: t, title: "", title_ar: ""});
          redraw(); }}, h("span", {}, "Add"), " ", L().t(SECTION_TEXT[t]).toLowerCase()))),
        h("h2", {}, "Who receives it"),
        h("label", {class: "check"}, h("input", {type: "checkbox", checked: f.enabled ? true : undefined, onchange: (e) => { f.enabled = e.target.checked; }}), " Send on schedule"),
        h("div", {class: "form-grid"},
          h("div", {class: "field"}, h("span", {}, "People"), checks(R.people, f.delivery.people, "person_id", (p) => pick(p, "name"))),
          h("div", {class: "field"}, h("span", {}, "Whoever is on call in"), checks(R.rotas, f.delivery.rotas, "rota_id", (r) => pick(r, "name"))),
          h("div", {class: "field"}, h("span", {}, "By"), checks([{k: "email", t: "E-mail (with the files)"}, {k: "whatsapp", t: "WhatsApp (a summary and a link)"}], f.delivery.channels, "k", (x) => L().t(x.t))),
          h("div", {class: "field"}, h("span", {}, "Files"), checks([{k: "pdf", t: "PDF"}, {k: "xlsx", t: "Excel"}], f.delivery.formats, "k", (x) => x.t))),
        h("p", {class: "muted small"}, "Each person gets the report in his own language (Arabic or English, as set under Alarms › Who is told)."),
        h("h2", {}, "Who accepts it"),
        h("div", {class: "field", id: "rf-acceptance"}, h("span", {}, "Each report sent asks these people to accept it (a link to read it and accept it or ask for corrections)"),
          checks(R.people, (f.acceptance = f.acceptance || {people: [], due_days: 10}).people, "person_id", (p) => pick(p, "name"))),
        st.error ? h("div", {class: "error", role: "alert", id: "report-error"}, st.error) : null,
        h("div", {class: "row-end"},
          h("a", {class: "btn ghost", href: f._rid ? `#report-${enc(f._rid)}` : "#reports", onclick: () => { st.form = null; }}, "Cancel"),
          f._mode === "edit" ? h("button", {type: "button", class: "btn danger-ghost", id: "report-delete", onclick: async () => {
            if (!window.confirm(L().t("Delete {name}?", {name: f.name}))) return;
            const r = await api(`/api/reports/${enc(f._rid)}`, "DELETE");
            if (!r.ok) { toast(msg(r), "error"); return; }
            st.form = null; location.hash = "#reports";
          }}, "Delete") : null,
          h("button", {type: "submit", class: "btn primary", id: "report-save"}, "Save report"))));
  }


  // ------------------------------------------------------------------ Gate 3: the customer accepts the report
  const ACC_TEXT = {pending: "Waiting", accepted: "Accepted", rejected: "Corrections requested"};
  async function askAcceptance(run) {
    const ppl = (await api("/api/notify/people")).data;
    const people = ppl?.people || ppl || [];
    const chosen = new Set();
    const out = h("div", {id: "acceptance-links"});
    return h("section", {class: "panel", id: "ask-acceptance"}, h("h2", {}, "Ask for acceptance"),
      h("p", {class: "muted small"}, "Each person gets a link by e-mail or WhatsApp to read this report and accept it, or ask for corrections with a comment. The links are shown here once, to pass on by hand if needed."),
      h("div", {class: "people-pick"}, people.map((p) => h("label", {class: "check"}, h("input", {type: "checkbox", value: p.person_id, onchange: (e) => { e.target.checked ? chosen.add(p.person_id) : chosen.delete(p.person_id); }}),
        h("span", {translate: "no"}, pick(p, "name"))))),
      h("div", {class: "toolbar"}, h("button", {type: "button", class: "btn primary", id: "acceptance-send", onclick: async () => {
        const r = await api(`/api/report-runs/${enc(run)}/acceptance`, "POST", {people: [...chosen]});
        if (!r.ok) { toast(msg(r), "error"); return; }
        out.replaceChildren(h("ul", {class: "plain"}, r.data.links.map((l) => h("li", {}, h("span", {translate: "no"}, l.name), ": ",
          h("a", {href: l.path, target: "_blank", rel: "noopener", class: "mono small", translate: "no"}, location.origin + l.path)))));
        toast(L().t("Sent for acceptance."));
      }}, "Send for acceptance")), out);
  }
  async function acceptanceGate(root) {
    const r = await api("/api/acceptance");
    if (!r.ok) throw new Error(msg(r));
    const g = r.data.gate;
    put(root, h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#reports", class: "small"}, "Reports"), h("h1", {}, "Report acceptance (Gate 3)"),
      h("p", {class: "muted"}, "Gate 3: a customer accepts its monthly energy and carbon report. A report is sent for acceptance from the report made (or every month, when its definition names who accepts it); each person answers from a link, and the answers are kept here."))),
      h("section", {class: "panel"}, h("div", {class: "report-figs", id: "gate3-verdict"},
        h("div", {class: `rfig ${g.passed ? "ok" : "bad"}`}, h("div", {class: "rfig-label"}, "Gate 3"), h("div", {class: "rfig-val", id: "gate3-status"}, g.passed ? "Passed" : "Not yet"),
          g.first_accepted ? h("div", {class: "muted small"}, h("span", {translate: "no"}, `${pick(g.first_accepted, "name")} · ${pick(g.first_accepted, "period")}`)) : null),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Monthly energy and carbon reports sent"), h("div", {class: "rfig-val", translate: "no"}, String(g.requests))),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Corrections requested"), h("div", {class: "rfig-val", translate: "no"}, String(g.rejected))))),
      h("section", {class: "panel"}, h("h2", {}, "Requests"), r.data.requests.length ? h("table", {class: "grid compact", id: "acceptance-table"},
        h("thead", {}, h("tr", {}, ["Report", "Period", "Sent", "Person", "Answer", "Comment"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, r.data.requests.map((q) => q.people.map((p, i) => h("tr", {"data-request": q.request_id, "data-person": p.person_id, class: p.status === "rejected" ? "bad" : ""},
          i === 0 ? h("td", {rowspan: q.people.length}, h("a", {href: `#report-run-${enc(q.run_id)}`, translate: "no"}, pick(q, "name"))) : null,
          i === 0 ? h("td", {rowspan: q.people.length, translate: "no"}, pick(q, "period")) : null,
          i === 0 ? h("td", {rowspan: q.people.length, translate: "no"}, new Date(q.created).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})) : null,
          h("td", {translate: "no"}, p.name), h("td", {"data-status": p.status}, ACC_TEXT[p.status], p.at ? h("div", {class: "muted small", translate: "no"}, new Date(p.at).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"})) : null),
          h("td", {translate: "no"}, p.comment || "")))))) : h("p", {class: "muted"}, "Nothing sent for acceptance yet.")));
  }

  window.OpcareReports = {route, render};
})();
