/* Opcare DAQ – Insights tab (roadmap 6.1): anomaly detection and forecasting.

   - Insights: what the models found (out of pattern, stuck, drifting, leaks, losses, a tank, bearing or bin heading
     for its limit), why, a picture of the signal, confirm or dismiss with a note.
   - Forecasts: tomorrow's hourly demand of each energy meter, and how yesterday's forecast did.
   - Backtest: the scores each model reached on history, and which one runs per use case.
   - Settings (admin): which insights also raise an alarm, and at which priority.

   Plain JavaScript, no build step. */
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
      else if (k === "value") e.value = v;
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
  const T = (s) => (window.OpcareI18n?.t || ((x) => x))(s);
  const enc = (s) => encodeURIComponent(s);
  const pct = (v) => (v === null || v === undefined ? "—" : `${(100 * v).toFixed(1)} %`);
  // in the viewer's local time (the site's, on the site)
  const pad = (n) => String(n).padStart(2, "0");
  const when = (iso) => { if (!iso) return "—"; const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const hhmm = (iso) => (iso ? when(iso).slice(11) : "—");
  const USE = {pattern: "Abnormal values", water: "Water leaks and losses", limits: "Equipment and tanks", energy: "Energy forecast"};
  const KIND = {out_of_pattern: "Out of its usual pattern", stuck: "Reading stuck", drift: "Drifting", area_change: "Area changed its pattern", leak: "Water leak",
    network_loss: "Network losses", tank_low_soon: "Tank will run low", bearing_limit_soon: "Bearing will overheat", bin_full_soon: "Bin will be full"};
  const short = (t) => (t || "").split(".").slice(1).join(".") || t;

  async function route(hash) {
    const root = $("view-insights");
    if (hash.startsWith("#insight-")) return detail(root, decodeURIComponent(hash.slice(9)));
    if (hash === "#insights-forecasts") return forecasts(root);
    if (hash === "#insights-backtest") return backtest(root);
    if (hash === "#insights-settings") return settings(root);
    if (hash.startsWith("#insights-benefit")) return benefit(root, hash.split("=")[1]);
    return list(root, hash.startsWith("#insights-all") ? "all" : "open");
  }

  const sub = (active) => h("nav", {class: "subtabs", "aria-label": "Insights"}, [["#insights", "Open insights", "open"], ["#insights-all", "All", "all"], ["#insights-forecasts", "Forecasts", "forecasts"],
    ["#insights-backtest", "Backtest", "backtest"], ["#insights-benefit", "Benefit", "benefit"], can("engineer") ? ["#insights-settings", "Settings", "settings"] : null].filter(Boolean)
    .map(([href, label, k]) => h("a", {href, class: `subtab${k === active ? " active" : ""}`, "aria-current": k === active ? "page" : undefined}, label)));

  function head(active) {
    return [h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Insights"),
      h("p", {class: "muted"}, "What the models see in the history: values out of their usual pattern, leaks, equipment heading for its limit, tomorrow's demand."))), sub(active)];
  }

  async function list(root, state) {
    const r = await api(`/api/insights?state=${state}`); if (!r.ok) throw new Error(msg(r));
    const d = r.data;
    put(root, head(state),
      h("section", {class: "panel kpis", id: "insights-kpis"},
        h("div", {class: "kpi"}, h("span", {class: "muted small"}, "Open"), h("strong", {}, d.open)),
        h("div", {class: "kpi"}, h("span", {class: "muted small"}, "Judged by people"), h("strong", {}, d.judged)),
        h("div", {class: "kpi"}, h("span", {class: "muted small"}, "Confirmed share (live precision)"), h("strong", {}, pct(d.live_precision))),
        h("div", {class: "kpi"}, h("span", {class: "muted small"}, "Last run"), h("strong", {}, d.last_run?.at ? when(d.last_run.at) : "—")),
        can("engineer") ? h("button", {type: "button", id: "insights-run", onclick: async () => {
          const x = await api("/api/analytics/run", "POST", {}); if (!x.ok) return toast(msg(x), "error");
          toast(`${T("Run done")}: ${x.data.episodes_now} ${T("going on now")}, ${x.data.forecasts} ${T("forecasts")}.`); route(location.hash || "#insights");
        }}, "Run now") : null),
      h("section", {class: "panel"}, d.insights.length ? h("table", {class: "grid", id: "insights-list"},
        h("thead", {}, h("tr", {}, ["Insight", "Where", "Since", "Last seen", "State", "Verdict", "Why"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, d.insights.map((i) => h("tr", {"data-id": i.id, "data-kind": i.kind},
          h("th", {scope: "row"}, h("a", {href: `#insight-${enc(i.id)}`}, T(KIND[i.kind] || i.kind)), h("div", {class: "muted small"}, T(USE[i.use_case] || i.use_case))),
          h("td", {translate: "no"}, short(i.target)), h("td", {}, when(i.first)), h("td", {}, when(i.last)),
          h("td", {}, h("span", {class: `chip ins-${i.state}`}, T(i.state === "open" ? "Open" : "Ended"))),
          h("td", {}, i.verdict ? h("span", {class: `chip ins-${i.verdict}`}, T(i.verdict === "confirmed" ? "Confirmed" : "Dismissed")) : "—"),
          h("td", {class: "small"}, i.why))))) : h("p", {class: "muted"}, state === "open" ? "Nothing unusual right now." : "No insights yet.")));
  }

  function spark(series) {
    const W = 760, Hh = 180, P = 28;
    const vals = series.values.flat().filter((v) => v !== null && !Number.isNaN(v));
    if (!vals.length) return h("p", {class: "muted"}, "No history to show.");
    const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
    const t0 = series.times[0], t1 = series.times[series.times.length - 1] || t0 + 1;
    const X = (t) => P + (W - 2 * P) * (t - t0) / (t1 - t0 || 1), Y = (v) => Hh - P - (Hh - 2 * P) * (v - lo) / span;
    const colors = ["var(--accent, #2563eb)", "#d97706", "#059669", "#7c3aed"];
    const band = series.from_ms ? h("svg:rect", {x: X(series.from_ms), y: P / 2, width: Math.max(3, X(series.to_ms || series.from_ms) - X(series.from_ms) + 3), height: Hh - P, fill: "rgba(220,38,38,.12)"}) : null;
    const lines = series.values.map((row, k) => {
      let d = ""; let pen = false;
      row.forEach((v, j) => { if (v === null || Number.isNaN(v)) { pen = false; return; } d += `${pen ? "L" : "M"}${X(series.times[j]).toFixed(1)},${Y(v).toFixed(1)}`; pen = true; });
      return h("svg:path", {d, fill: "none", stroke: colors[k % 4], "stroke-width": 1.6});
    });
    return h("figure", {class: "ins-chart"}, h("svg:svg", {viewBox: `0 0 ${W} ${Hh}`, role: "img", "aria-label": T("The signal around the insight"), width: "100%"},
      band, h("svg:text", {x: 4, y: P - 6, "font-size": 9, fill: "currentColor"}, hi.toPrecision(4)), h("svg:text", {x: 4, y: Hh - 6, "font-size": 9, fill: "currentColor"}, lo.toPrecision(4)), lines),
      h("figcaption", {class: "muted small"}, series.tags.map((t, k) => h("span", {style: `color:${colors[k % 4]}`, translate: "no"}, `■ ${short(t)} `)), T("Shaded: the insight.")));
  }

  async function detail(root, id) {
    const r = await api(`/api/insights/${enc(id)}`); if (!r.ok) throw new Error(msg(r));
    const i = r.data;
    const fb = async (verdict) => {
      const note = $("ins-note").value;
      const x = await api(`/api/insights/${enc(id)}/feedback`, "POST", {verdict, note}); if (!x.ok) return toast(msg(x), "error");
      toast(verdict === "confirmed" ? T("Confirmed.") : T("Dismissed: the model is now less sensitive there.")); detail(root, id);
    };
    put(root, head(""), h("section", {class: "panel", id: "insight-detail", "data-id": i.id},
      h("p", {}, h("a", {href: "#insights"}, "← Insights")),
      h("h2", {}, T(KIND[i.kind] || i.kind), " · ", h("span", {translate: "no"}, short(i.target))),
      h("p", {class: "muted"}, `${T(USE[i.use_case] || i.use_case)} · ${T("model")}: ${i.model} · ${T("since")} ${when(i.first)} · ${T("last seen")} ${when(i.last)} · `, T(i.state === "open" ? "Open" : "Ended"),
        i.alarm ? h("span", {}, " · ", h("a", {href: "#alarms"}, T("raised an alarm"))) : null),
      h("p", {id: "insight-why"}, i.why),
      i.members?.length ? h("p", {class: "small"}, T("Signals:"), " ", h("span", {translate: "no"}, i.members.map(short).join(", "))) : null,
      i.series ? spark(i.series) : null,
      h("h3", {}, "Verdict"),
      i.verdict ? h("p", {}, h("span", {class: `chip ins-${i.verdict}`}, T(i.verdict === "confirmed" ? "Confirmed" : "Dismissed"))) : h("p", {class: "muted small"}, "Confirm if it is real; dismiss (say why) if it is not: the model then becomes less sensitive for this signal."),
      can("operator") ? h("div", {class: "form-grid"}, h("label", {}, T("Note"), h("input", {id: "ins-note", maxlength: 500, placeholder: T("what was found on site")})),
        h("div", {class: "row"}, h("button", {type: "button", id: "ins-confirm", onclick: () => fb("confirmed")}, "Confirm"), h("button", {type: "button", id: "ins-dismiss", class: "secondary", onclick: () => fb("dismissed")}, "Dismiss"))) : null,
      i.notes?.length ? h("ul", {class: "small", id: "ins-notes"}, i.notes.map((n) => h("li", {}, `${when(n.at)} · ${n.by} · ${T(n.verdict === "confirmed" ? "Confirmed" : "Dismissed")}${n.note ? ` — ${n.note}` : ""}`))) : null));
  }

  async function forecasts(root) {
    const r = await api("/api/forecasts"); if (!r.ok) throw new Error(msg(r));
    const fs = r.data.forecasts;
    put(root, head("forecasts"), fs.length ? fs.map((f) => h("section", {class: "panel ins-forecast", "data-target": f.target},
      h("h2", {translate: "no"}, short(f.target)),
      h("p", {class: "muted"}, `${T("Day")} ${f.hours?.length ? when(f.hours[0].ts).slice(0, 10) : f.day} · ${T("model")}: ${f.model} · ${T("energy")} ${f.energy_kwh ?? "—"} kWh · ${T("peak")} ${f.peak_kw ?? "—"} kW ${T("at")} ${hhmm(f.peak_at)}`,
        f.previous ? ` · ${T("yesterday's forecast was off by")} ${f.previous.error_pct ?? "—"} %` : ""),
      spark({tags: [f.target], times: f.hours.map((x) => x.ts_ms), values: [f.hours.map((x) => x.kw)]}))) :
      h("section", {class: "panel"}, h("p", {class: "muted"}, "No forecast yet: one is made after the first run, for each energy meter in the settings.")));
  }

  async function backtest(root) {
    const r = await api("/api/analytics/backtest"); if (!r.ok) throw new Error(msg(r));
    const b = r.data;
    if (!b || !b.use_cases) return put(root, head("backtest"), h("section", {class: "panel"}, h("p", {class: "muted"}, "No backtest saved yet. Run it on the history (pilots/gated-community/analytics_backtest.py on the twin) and post its result.")));
    const rows = [];
    Object.entries(b.use_cases).forEach(([uc, v]) => Object.entries(v.candidates).forEach(([m, c]) => rows.push(h("tr", {"data-uc": uc, "data-model": m},
      h("th", {scope: "row"}, T(USE[uc] || uc)), h("td", {}, m), uc === "energy" ? [h("td", {colspan: 3}, `${T("day-ahead error")} ${pct(c.mape_day)}`)] :
        [h("td", {}, pct(c.precision)), h("td", {}, pct(c.recall)), h("td", {}, `${c.found}/${c.events}`)], h("td", {}, v.chosen === m ? "✓" : ""),
      h("td", {}, b.verdict?.[uc] === undefined || v.chosen !== m ? "" : h("span", {class: `chip ${b.verdict[uc] ? "sat-pass" : "sat-fail"}`}, b.verdict[uc] ? T("Meets target") : T("Below target")))))));
    put(root, head("backtest"), h("section", {class: "panel", id: "ins-backtest"},
      h("p", {}, `${T("Targets")}: ${T("precision")} ≥ ${pct(b.targets?.precision)}, ${T("recall")} ≥ ${pct(b.targets?.recall)}, ${T("day-ahead error")} ≤ ${pct(b.targets?.mape)}. `,
        `${b.history?.days ?? "?"} ${T("days")}${b.history?.held_out ? ` (${T("held out")})` : ""} · ${T("saved")} ${when(b.saved)} ${T("by")} ${b.saved_by}`),
      h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Use case", "Model", "Precision", "Recall", "Events found", "Runs", "Target"].map((x) => h("th", {scope: "col"}, x)))), h("tbody", {}, rows))));
  }

  async function settings(root) {
    const r = await api("/api/analytics/settings"); if (!r.ok) throw new Error(msg(r));
    const s = r.data;
    const KINDS = {pattern: ["out_of_pattern", "stuck", "drift", "area_change"], water: ["leak", "network_loss"], limits: ["tank_low_soon", "bearing_limit_soon", "bin_full_soon"]};
    const promo = (p) => h("tr", {class: "promo"},
      h("td", {}, h("select", {name: "kind"}, Object.entries(KINDS).flatMap(([uc, ks]) => ks.map((k) => h("option", {value: `${uc}|${k}`, selected: p && p.use_case === uc && p.kind === k}, `${T(USE[uc])}: ${T(KIND[k])}`))))),
      h("td", {}, h("input", {name: "min_score", type: "number", step: "0.5", min: 0, value: p?.min_score ?? 0, "aria-label": T("Lowest score")})),
      h("td", {}, h("select", {name: "priority", "aria-label": T("Priority")}, ["critical", "high", "medium", "low"].map((x) => h("option", {value: x, selected: (p?.priority || "medium") === x}, T(x))))),
      h("td", {}, h("button", {type: "button", class: "secondary", onclick: (e) => e.target.closest("tr").remove()}, "Remove")));
    const tbody = h("tbody", {id: "promo-rows"}, (s.promote || []).map(promo));
    put(root, head("settings"), h("section", {class: "panel", id: "ins-settings"},
      h("p", {class: "muted"}, `${T("Models running")}: ${Object.entries(s.models || {}).map(([k, v]) => `${T(USE[k] || k)} ${v}`).join(" · ")}`,
        s.ml_available ? "" : ` · ${T("machine learning not installed")}`, s.last_run?.at ? ` · ${T("last run")} ${when(s.last_run.at)} (${s.last_run.seconds} s)` : ""),
      h("h2", {}, "Raise an alarm for"), h("p", {class: "muted small"}, "An insight of these kinds also raises an alarm (with its notifications) while it lasts."),
      h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Insight", "Lowest score", "Priority", ""].map((x) => h("th", {scope: "col"}, x)))), tbody),
      can("admin") ? h("div", {class: "row"}, h("button", {type: "button", class: "secondary", id: "promo-add", onclick: () => tbody.append(promo(null))}, "Add"),
        h("button", {type: "button", id: "promo-save", onclick: async () => {
          const promote = [...tbody.querySelectorAll("tr")].map((tr) => { const [uc, kind] = tr.querySelector("[name=kind]").value.split("|");
            return {use_case: uc, kind, min_score: Number(tr.querySelector("[name=min_score]").value) || 0, priority: tr.querySelector("[name=priority]").value}; });
          const x = await api("/api/analytics/settings", "PUT", {promote}); if (!x.ok) return toast(msg(x), "error"); toast(T("Saved."));
        }}, "Save")) : h("p", {class: "muted small"}, "Only an administrator changes these.")));
  }

  async function benefit(root, month) {
    const [r, g] = await Promise.all([api(`/api/benefit${month ? `?month=${enc(month)}` : ""}`), api("/api/gate6")]);
    if (!r.ok) throw new Error(msg(r));
    const b = r.data, w = b.water, a = b.assistant, gate = g.data;
    const n = (v, u = "") => (v === null || v === undefined ? "—" : `${Number(v).toLocaleString()}${u}`);
    const fig = (label, value, id) => h("div", {class: "kpi", id}, h("span", {class: "muted small"}, label), h("strong", {translate: "no"}, value));
    const prev = (() => { const [y, m] = b.month.split("-").map(Number); const d = new Date(y, m - 2, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; })();
    const next = (() => { const [y, m] = b.month.split("-").map(Number); const d = new Date(y, m, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; })();
    put(root, head("benefit"),
      h("section", {class: "panel", id: "bn-month"},
        h("div", {class: "row"}, h("a", {href: `#insights-benefit=${prev}`, class: "btn small"}, "‹"), h("h2", {translate: "no"}, b.month), h("a", {href: `#insights-benefit=${next}`, class: "btn small"}, "›"),
          h("a", {class: "btn small", id: "bn-pdf", href: "#", onclick: async (e) => {
            e.preventDefault();
            const res = await fetch(`/api/benefit/report.pdf?month=${enc(b.month)}`, {headers: {"Authorization": `Bearer ${token()}`}});
            if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
            const url = URL.createObjectURL(await res.blob()); const x = document.createElement("a"); x.href = url; x.download = `benefit-${b.month}.pdf`; x.click(); setTimeout(() => URL.revokeObjectURL(url), 5000);
          }}, "Monthly report (PDF)")),
        h("h3", {}, "Water: villa leaks found by the leak model"),
        h("div", {class: "kpis"}, fig(T("Leaks found"), n(w.leaks_found), "bn-leaks"), fig(T("Fixed"), n(w.fixed)), fig(T("Water saved"), n(w.saved_m3, " m³"), "bn-saved"),
          fig(T("Money saved"), w.saved_money === null ? "—" : `${n(w.saved_money)} ${w.currency}`), fig(T("Median time to find"), n(w.median_found_hours, " h"))),
        h("p", {class: "muted small"}, T("Saved: the leak's night flow × the time between its repair and when the monthly bill would have shown it.")),
        h("h3", {}, "Operations assistant"),
        h("div", {class: "kpis"}, fig(T("Questions"), n(a.questions), "bn-questions"), fig(T("Marked right"), a.right_share === null ? "—" : `${Math.round(100 * a.right_share)} %`),
          fig(T("Median answer"), n(a.median_answer_seconds, " s")), fig(T("Hours saved"), n(a.hours_saved)), fig(T("Handovers drafted"), n(a.handovers_drafted)))),
      h("section", {class: "panel", id: "bn-gate"}, h("h2", {}, "Gate 6: one model in live use with a measured benefit"),
        h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Check", "Target", "Result", ""].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, gate.checks.map((c) => h("tr", {"data-check": c.id}, h("th", {scope: "row"}, T(c.what)), h("td", {translate: "no"}, c.target),
            h("td", {translate: "no"}, c.value || T("not measured yet")), h("td", {}, c.passed === null ? "—" : h("span", {class: `chip ${c.passed ? "sat-pass" : "sat-fail"}`}, T(c.passed ? "Pass" : "Fail"))))))),
        h("p", {}, h("b", {}, T(gate.passed ? "Passed on the twin" : "Not passed yet")), " · ", T(gate.rule),
          gate.ab?.saved ? ` · ${T("A/B saved")} ${new Date(gate.ab.saved).toLocaleString()}` : ` · ${T("No A/B result saved yet")}`),
        gate.signatures.length ? h("ul", {id: "bn-signatures"}, gate.signatures.map((x) => h("li", {}, `${x.name} (${x.title}) · ${new Date(x.at).toLocaleString()}${x.comment ? ` — ${x.comment}` : ""}`))) : null,
        can("engineer") && gate.ab ? h("form", {id: "bn-sign", class: "form-grid", onsubmit: async (e) => {
          e.preventDefault(); const f = e.target;
          const x = await api("/api/gate6/sign", "POST", {name: f.name.value, title: f.title.value, comment: f.comment.value});
          if (!x.ok) { toast(msg(x), "error"); return; } toast(T("Signed.")); benefit(root, month);
        }}, h("label", {}, T("Name"), h("input", {name: "name", required: true})), h("label", {}, T("Title"), h("input", {name: "title", required: true, placeholder: T("e.g. Operations manager")})),
          h("label", {}, T("Comment"), h("input", {name: "comment"})), h("button", {type: "submit", id: "bn-sign-btn"}, "Sign the Gate 6 record")) : null));
  }

  window.OpcareInsights = {route};
})();
