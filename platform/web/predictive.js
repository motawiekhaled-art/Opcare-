/* Opcare DAQ – Failure risk (roadmap 6.2), under the Maintenance tab: every piece of equipment rated by its condition
   and its type's failure history, why, the trend, and the work order requests a high risk raises for the planner
   (approve: it goes to the technicians; cancel: nothing is done). Plain JavaScript, no build step. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  function h(tag, attrs, ...kids) {
    const e = tag.startsWith("svg:") ? document.createElementNS(SVG, tag.slice(4)) : document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === "class") e.setAttribute("class", v);
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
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
  const T = (s) => L().t(s);
  const pick = (o, k) => (o && (L().pick(o, k) || o[k])) || "";
  const enc = (s) => encodeURIComponent(s);
  const pct = (v) => (v === null || v === undefined ? "—" : `${Math.round(100 * v)} %`);
  const riskPct = (v) => (v === null || v === undefined ? "—" : `${Math.min(99, Math.round(100 * v))} %`);   // never "certain"
  const BAND = {high: "High", medium: "Medium", low: "Low", repair: "Under repair", unknown: "Not rated"};

  async function route(root, hash) {
    if (hash.startsWith("#maintenance-risk-")) return detail(root, decodeURIComponent(hash.slice(18)));
    return list(root);
  }

  const head = (title, sub, keep) => h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#maintenance", class: "small"}, "Maintenance"), h("h1", {}, title), sub ? h("p", {class: keep ? "muted keep" : "muted"}, sub) : null));  // keep: facts, not instructions (stay visible)

  async function list(root) {
    const [r, wo] = await Promise.all([api("/api/predictive"), api("/api/work-orders?state=requested")]);
    if (!r.ok) throw new Error(msg(r));
    const d = r.data, req = (wo.data?.work_orders || []).filter((w) => w.state === "requested");
    put(root, head("Failure risk", "Every piece of equipment rated each day from its condition (its signals against how it ran when healthy) and how often its type has failed. A high risk raises a work order request for the planner."),
      h("div", {class: "report-figs", id: "pm-counts"}, ["high", "medium", "low", "repair"].map((k) => h("div", {class: `rfig ${k === "high" && d.counts.high ? "bad" : ""}`},
        h("div", {class: "rfig-label"}, T(BAND[k])), h("div", {class: "rfig-val", translate: "no", "data-band": k}, String(d.counts[k] || 0))))),
      h("div", {class: "notify-tabs"}, h("span", {class: "muted small"}, d.last_run?.at ? `${T("Rated")} ${new Date(d.last_run.at).toLocaleString(L().locale)}` : T("Not rated yet")),
        can("engineer") ? h("button", {type: "button", class: "btn small", id: "pm-run", onclick: async () => {
          const x = await api("/api/predictive/run", "POST"); if (!x.ok) { toast(msg(x), "error"); return; }
          toast(`${x.data.assets} ${T("rated")}, ${x.data.high} ${T("high")}`); list(root); }}, "Rate now") : null,
        h("a", {class: "btn small", href: "#maintenance-risk-backtest", id: "pm-bt-link"}, "Backtest")),
      req.length ? h("section", {class: "panel", id: "pm-requests"}, h("h2", {}, "Requests waiting for the planner"),
        h("table", {class: "grid compact"}, h("tbody", {}, req.map((w) => h("tr", {"data-wo": w.wo_id},
          h("th", {scope: "row", translate: "no"}, `#${w.wo_id}`), h("td", {}, w.title), h("td", {class: "small"}, w.description),
          h("td", {class: "actions-cell"}, can("engineer") ? [h("button", {type: "button", class: "btn small primary", onclick: () => decide(w.wo_id, "open", root)}, "Approve"),
            h("button", {type: "button", class: "btn small", onclick: () => decide(w.wo_id, "cancelled", root)}, "Cancel")] : h("span", {class: "muted small"}, "for a planner"))))))) : null,
      h("section", {class: "panel"}, d.assets.length ? h("table", {class: "grid compact", id: "pm-list"},
        h("thead", {}, h("tr", {}, ["Equipment", "Watched for", "Risk (30 days)", "Health", "Why", "Failures so far", "Request"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, d.assets.map((a) => h("tr", {"data-asset": a.asset_id, "data-band": a.band},
          h("th", {scope: "row"}, h("a", {href: `#maintenance-risk-${enc(a.asset_id)}`, translate: "no"}, pick(a, "name") || a.asset_id)),
          h("td", {}, T(a.profile)), h("td", {}, h("span", {class: `chip pm-${a.band}`}, T(BAND[a.band])), " ", h("span", {translate: "no"}, riskPct(a.risk))),
          h("td", {translate: "no"}, a.health ?? "—"), h("td", {class: "small"}, a.why || "—"), h("td", {translate: "no"}, a.failures),
          h("td", {translate: "no"}, a.request ? `#${a.request}` : "—"))))) : h("p", {class: "muted"}, "Nothing rated yet: equipment needs a template with a failure profile (pumps, chillers, AHUs, transformers, lifts, gates) and a few weeks of history.")));
  }

  async function decide(wo, state, root) {
    const x = await api(`/api/work-orders/${wo}`, "PATCH", {state, note: state === "open" ? "approved by the planner" : "cancelled by the planner"});
    if (!x.ok) { toast(msg(x), "error"); return; }
    toast(state === "open" ? T("Approved: the work order goes to the technicians.") : T("Request cancelled."));
    list(root);
  }

  function chart(series, label, opts = {}) {
    const W = 760, Hh = 170, P = 26;
    const vals = series.filter((v) => v !== null && v !== undefined);
    if (!vals.length) return null;
    const lo = Math.min(0, ...vals), hi = Math.max(opts.min ?? 1, ...vals), span = hi - lo || 1;
    const X = (i) => P + (W - 2 * P) * i / Math.max(1, series.length - 1), Y = (v) => Hh - P - (Hh - 2 * P) * (v - lo) / span;
    let d = "", pen = false;
    series.forEach((v, i) => { if (v === null || v === undefined) { pen = false; return; } d += `${pen ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`; pen = true; });
    const lines = (opts.marks || []).map(([v, cls]) => h("svg:line", {x1: P, x2: W - P, y1: Y(v), y2: Y(v), class: cls}));
    return h("figure", {class: "pm-chart"}, h("svg:svg", {viewBox: `0 0 ${W} ${Hh}`, width: "100%", role: "img", "aria-label": label}, lines,
      h("svg:path", {d, fill: "none", stroke: "var(--blue, #0B57B8)", "stroke-width": 2})), h("figcaption", {class: "muted small"}, label));
  }

  async function detail(root, aid) {
    if (aid === "backtest") return backtest(root);
    const r = await api(`/api/predictive/assets/${enc(aid)}`); if (!r.ok) throw new Error(msg(r));
    const a = r.data;
    put(root, head(pick(a, "name") || a.asset_id, `${T(a.profile)} · ${T("failure rate of this type")}: ${a.failure_rate} ${T("per year")} · ${a.failures} ${T("failures recorded on this asset")}`, true),
      h("section", {class: "panel", id: "pm-detail", "data-band": a.band},
        h("p", {}, h("span", {class: `chip pm-${a.band}`}, T(BAND[a.band])), " ", h("b", {translate: "no"}, riskPct(a.risk)), " ", T("risk of failure in the next 30 days"),
          a.health !== null && a.health !== undefined ? [" · ", T("health"), " ", h("b", {translate: "no"}, String(a.health))] : "",
          a.request ? [" · ", T("work order request"), " ", h("span", {translate: "no"}, `#${a.request}`)] : ""),
        a.why ? h("p", {id: "pm-why"}, a.why) : h("p", {class: "muted"}, "Every indicator is within its normal range."),
        chart(a.risk_trend, T("Risk over the last 60 days (high from 50 %)"), {min: 1, marks: [[0.5, "pm-high"], [0.2, "pm-med"]]}),
        h("h2", {}, "Indicators"),
        h("table", {class: "grid compact", id: "pm-indicators"}, h("thead", {}, h("tr", {}, ["Indicator", "Now (z)", "Severity", "Limit in", ""].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, a.indicators.map((i) => h("tr", {"data-ind": i.id},
            h("th", {scope: "row"}, T(i.label)), h("td", {translate: "no"}, i.z ?? "—"), h("td", {translate: "no"}, i.severity === null ? "—" : pct(i.severity)),
            h("td", {}, i.z !== null && i.z >= 10 ? T("past the limit") : i.days_to_limit === null ? "—" : `${Math.max(1, Math.round(i.days_to_limit))} ${T(Math.max(1, Math.round(i.days_to_limit)) === 1 ? "day" : "days")}`),
            h("td", {class: "spark"}, chart(i.trend, `${T(i.label)}: z ${T("over 60 days")} (${T("warning at 3, limit at 10")})`, {min: 4, marks: [[3, "pm-med"], [10, "pm-high"]]})))))),
        h("p", {class: "muted small"}, "z: how far the signal is from what it was when the equipment was healthy, in units of its usual day-to-day spread (at least the sensor's accuracy).")));
  }

  async function backtest(root) {
    const r = await api("/api/predictive/backtest"); if (!r.ok) throw new Error(msg(r));
    const b = r.data;
    if (!b || !b.score) return put(root, head("Failure risk: backtest"), h("section", {class: "panel"}, h("p", {class: "muted"}, "No backtest saved yet.")));
    const s = b.score;
    put(root, head("Failure risk: backtest", `${T("Target")}: ≥ ${pct(b.targets.flagged)} ${T("of failures flagged at least")} ${b.targets.lead_days} ${T("days ahead")}; ≤ ${b.targets.false_per_asset_quarter} ${T("false flag per asset per quarter")}.`, true),
      h("section", {class: "panel", id: "pm-backtest"},
        h("p", {}, h("span", {class: `chip ${b.passed ? "sat-pass" : "sat-fail"}`}, b.passed ? T("Meets target") : T("Below target")), " ",
          `${s.flagged}/${s.failures} ${T("failures flagged")} (${pct(s.flagged_share)}), ${T("median lead")} ${s.median_lead_days} ${T("days")}; ${s.false_flags} ${T("false flags")} / ${s.asset_quarters} ${T("asset-quarters")}`),
        h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Equipment", "Failures", "Flagged", "Median lead (days)", "False flags"].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, Object.entries(s.by_template).map(([t, v]) => h("tr", {}, h("th", {scope: "row", translate: "no"}, t), h("td", {}, v.failures), h("td", {}, v.flagged),
            h("td", {}, v.median_lead_days ?? "—"), h("td", {}, v.false_flags)))))));
  }

  window.OpcarePredictive = {route};
})();
