/* Opcare DAQ – Production tab (roadmap step 4.2).

   OEE of a line over a period:
   - availability, performance and quality, shift by shift;
   - the losses Pareto;
   - the stops, where operators give each one its reason.

   The shift logbook of a line or an area:
   - handover notes;
   - open issues carried over from earlier shifts until someone closes them;
   - the shift's own summary (alarms, work orders, stops, production and OEE);
   - the handover signed by whoever takes over.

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
  const num = (v, d = 0) => v === null || v === undefined ? "—" : v.toLocaleString(L().locale || undefined, {maximumFractionDigits: d});
  const pct = (v) => v === null || v === undefined ? "—" : `${num(100 * v, 1)}%`;
  const mins = (s) => num(s / 60, s < 600 ? 1 : 0);
  const time = (s) => new Date(s).toLocaleTimeString(L().locale, {hour: "2-digit", minute: "2-digit"});
  const dayTxt = (s) => new Date(`${s}T12:00:00`).toLocaleDateString(L().locale, {weekday: "short", day: "numeric", month: "short"});
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const st = {line: null, from: null, to: null};
  let OV = null;

  async function route(hash) {
    const root = $("view-production");
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }
    const ov = await api("/api/production"); if (!ov.ok) throw new Error(msg(ov)); OV = ov.data;
    if (hash.startsWith("#production-log")) {
      const q = new URLSearchParams(hash.split("?")[1] || "");
      const area = decodeURIComponent((hash.split("?")[0].slice(16)) || "") || OV.areas_all[0]?.area_id;
      return logbook(root, area, q.get("date"), q.get("shift"));
    }
    return oeePage(root);
  }

  const reasonName = (code) => { const r = OV.reasons.find((x) => x.code === code); return r ? pick(r, "name") : code === "uncoded" ? L().t("Not coded") : code; };
  function reasonSelect(stop, lineId, after) {
    return h("select", {"aria-label": L().t("Reason"), class: stop.code === "uncoded" ? "need" : "", onchange: async (e) => {
      const r = await api(`/api/production/lines/${enc(lineId)}/stops/reason`, "PUT", {start_ms: stop.start_ms, code: e.target.value});
      if (!r.ok) { toast(msg(r), "error"); return; } toast(L().t("Reason saved.")); after();
    }}, stop.code === "uncoded" ? h("option", {value: "", selected: "selected"}, L().t("— choose the reason —")) : null,
    OV.reasons.map((r) => h("option", {value: r.code, selected: r.code === stop.code ? "selected" : null}, `${r.parent ? "  · " : ""}${pick(r, "name")}${r.planned ? ` (${L().t("planned")})` : ""}`)));
  }
  function woCell(x, lineId, after) {
    if (x.work_order) return h("span", {translate: "no", "data-wo": x.work_order}, `#${x.work_order}`);
    if (!can("operator") || x.planned) return "";
    return h("button", {type: "button", class: "btn small", "data-open-wo": x.start_ms, onclick: async () => {
      const r = await api(`/api/production/lines/${enc(lineId)}/stops/work-order`, "POST", {start_ms: x.start_ms});
      if (!r.ok) { toast(msg(r), "error"); return; } toast(`${L().t("Work order")} #${r.data.wo_id}`); after();
    }}, "Open a work order");
  }
  const figs = (items) => h("div", {class: "report-figs"}, items.map(([label, val, key, cls]) => h("div", {class: `rfig ${cls || ""}`}, h("div", {class: "rfig-label"}, label), h("div", {class: "rfig-val", translate: "no", "data-fig": key}, val))));

  async function oeePage(root) {
    if (!OV.lines.length) {
      put(root, h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Production"), h("p", {class: "muted keep"}, "No production line is set up yet. An engineer defines a line: its running signal, its counters, its nameplate speed and its shifts."))),
        h("p", {}, h("a", {class: "btn", href: `#production-log-${enc(OV.areas_all[0]?.area_id || "")}`}, "Shift logbook")));
      return;
    }
    st.line = st.line && OV.lines.some((l) => l.line_id === st.line) ? st.line : OV.lines[0].line_id;
    if (!st.from) { const t = new Date(); const f = new Date(t); f.setDate(t.getDate() - 7); st.from = iso(f); st.to = iso(t); }
    const ln = OV.lines.find((l) => l.line_id === st.line);
    const [o, s] = await Promise.all([api(`/api/production/lines/${enc(st.line)}/oee?from=${st.from}&to=${st.to}`), api(`/api/production/lines/${enc(st.line)}/stops?from=${st.from}&to=${st.to}`)]);
    if (!o.ok) throw new Error(msg(o));
    const T = o.data.total || {}, redraw = () => oeePage(root);
    const maxLoss = Math.max(1, ...o.data.losses.filter((x) => !x.planned).map((x) => x.seconds));
    const shiftNames = Object.fromEntries(ln.shifts.map((x) => [x.name, pick(x, "name")]));
    const stops = (s.data?.stops || []).filter((x) => o.data.shifts.some((sh) => x.start_ms >= sh.from_ms && x.start_ms < sh.to_ms)).reverse();
    put(root, h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Production"),
      h("p", {class: "muted"}, "OEE = availability × performance × quality, shift by shift. Stops come from the line's running signal; give each stop its reason so the losses are known. Planned stops (breaks, cleaning) do not count against availability; stops shorter than the line's threshold count as a speed loss."))),
      h("div", {class: "toolbar"},
        h("select", {id: "pr-line", "aria-label": L().t("Line"), onchange: (e) => { st.line = e.target.value; redraw(); }}, OV.lines.map((l) => h("option", {value: l.line_id, selected: l.line_id === st.line ? "selected" : null}, pick(l, "name")))),
        h("label", {class: "field inline"}, h("span", {}, "From"), h("input", {type: "date", value: st.from, id: "pr-from", onchange: (e) => { st.from = e.target.value; redraw(); }})),
        h("label", {class: "field inline"}, h("span", {}, "To (not included)"), h("input", {type: "date", value: st.to, id: "pr-to", onchange: (e) => { st.to = e.target.value; redraw(); }})),
        h("a", {class: "btn", href: `#production-log-${enc(st.line)}`, id: "pr-logbook"}, "Shift logbook")),
      figs([["OEE", pct(T.oee), "oee", T.oee !== undefined && T.oee < 0.6 ? "bad" : ""], ["Availability", pct(T.availability), "availability"], ["Performance", pct(T.performance), "performance"],
        ["Quality", pct(T.quality), "quality"], [L().t("Good units"), num(T.good), "good"], [L().t("Rejects"), num(T.reject), "reject"]]),
      h("div", {class: "two-col"},
        h("section", {class: "panel"}, h("h2", {}, "Losses"), h("p", {class: "muted small"}, "Minutes lost, by reason (planned stops shown apart)."),
          h("div", {class: "pareto", id: "pr-losses"}, o.data.losses.map((x) => h("div", {class: `prow${x.planned ? " planned" : ""}`, "data-code": x.code},
            h("span", {class: "plabel"}, x.code === "micro" ? L().t("Minor stops (speed loss)") : pick(x, "reason")),
            h("span", {class: "pbar"}, h("span", {style: `width:${x.planned ? 0 : Math.round(100 * x.seconds / maxLoss)}%`})),
            h("span", {class: "pval", translate: "no"}, `${mins(x.seconds)} ${L().t("min")} · ${x.count}`))))),
        h("section", {class: "panel"}, h("h2", {}, "Stops"), can("operator") ? h("p", {class: "muted small"}, "Choose the reason of each stop.") : null,
          stops.length ? h("table", {class: "grid compact", id: "pr-stops"}, h("thead", {}, h("tr", {}, ["Started", "Minutes", "Reason", "By", "Work order"].map((x) => h("th", {scope: "col"}, x)))),
            h("tbody", {}, stops.slice(0, 200).map((x) => h("tr", {"data-start": x.start_ms, class: x.code === "uncoded" ? "uncoded" : ""},
              h("td", {translate: "no"}, `${dayTxt(x.start.slice(0, 10))} ${time(x.start)}`), h("td", {translate: "no"}, mins(x.seconds)),
              h("td", {}, can("operator") ? reasonSelect(x, st.line, redraw) : reasonName(x.code)), h("td", {translate: "no"}, x.coded_by || ""), h("td", {}, woCell(x, st.line, redraw)))))) : h("p", {class: "muted"}, "No stops."))),
      h("section", {class: "panel"}, h("h2", {}, "Shifts"), h("table", {class: "grid compact", id: "pr-shifts"},
        h("thead", {}, h("tr", {}, ["Day", "Shift", "OEE", "Availability", "Performance", "Quality", "Made", "Good units", "Downtime (min)", "Not coded", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, o.data.shifts.filter((x) => !x.future && !x.no_data).reverse().map((x) => h("tr", {"data-shift": `${x.date}|${x.name}`},
          h("td", {}, dayTxt(x.date)), h("td", {}, shiftNames[x.name] || x.name), h("td", {translate: "no"}, h("b", {}, pct(x.oee))), h("td", {translate: "no"}, pct(x.availability)),
          h("td", {translate: "no"}, pct(x.performance)), h("td", {translate: "no"}, pct(x.quality)), h("td", {translate: "no"}, num(x.total)), h("td", {translate: "no"}, num(x.good)),
          h("td", {translate: "no"}, mins(x.downtime_s)), h("td", {translate: "no", class: x.uncoded ? "warn" : ""}, String(x.uncoded)),
          h("td", {}, h("a", {href: `#production-log-${enc(st.line)}?date=${x.date}&shift=${enc(x.name)}`}, "Logbook"))))))));
  }

  async function logbook(root, area, date, shift) {
    if (!area) { put(root, h("div", {class: "panel"}, h("p", {}, "No line or area has a logbook yet."))); return; }
    const q = date && shift ? `?date=${date}&shift=${enc(shift)}` : "";
    const r = await api(`/api/logbook/${enc(area)}${q}`); if (!r.ok) throw new Error(msg(r));
    const v = r.data, sh = v.shift, a = v.area, S = v.summary, P = S.production;
    const shiftName = (n) => pick(a.shifts.find((x) => x.name === n) || {name: n}, "name");
    const here = () => logbook(root, area, sh.date, sh.name);
    const link = (x) => x ? `#production-log-${enc(area)}?date=${x.date}&shift=${enc(x.name)}` : null;
    const entry = (e, carried) => h("li", {class: `lentry${e.issue ? " issue" : ""}${e.closed ? " closed" : ""}`, "data-entry": e.entry_id},
      h("div", {class: "lmeta"}, h("b", {translate: "no"}, e.author), " · ", h("span", {translate: "no"}, time(e.created)), carried ? [" · ", h("span", {}, dayTxt(e.date)), " ", shiftName(e.shift)] : "",
        e.issue ? h("span", {class: `chip ${e.closed ? "" : "m-due"}`}, e.closed ? L().t("Closed") : L().t("Open issue")) : null),
      h("div", {class: "ltext", dir: "auto", translate: "no"}, e.text),
      e.closed ? h("div", {class: "muted small"}, L().t("Closed by"), " ", h("span", {translate: "no"}, e.closed.by), e.closed.note ? [": ", h("span", {dir: "auto", translate: "no"}, e.closed.note)] : "") : null,
      e.issue && !e.closed && can("operator") ? h("button", {type: "button", class: "btn small", onclick: async () => {
        const note = prompt(L().t("How was it settled? (optional)")); if (note === null) return;
        const x = await api(`/api/logbook-entries/${enc(e.entry_id)}/close`, "POST", {note}); if (!x.ok) { toast(msg(x), "error"); return; } here();
      }}, "Close the issue") : null);
    put(root, h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#production", class: "small"}, "Production"), h("h1", {}, "Shift logbook"),
      h("p", {class: "muted"}, "What each shift hands over: notes, open issues (they stay on every following shift until closed) and the shift's own summary. Whoever takes over signs the handover."))),
      h("div", {class: "toolbar"},
        h("select", {id: "lb-area", "aria-label": L().t("Line or area"), onchange: (e) => { location.hash = `#production-log-${enc(e.target.value)}`; }},
          OV.areas_all.map((x) => h("option", {value: x.area_id, selected: x.area_id === area ? "selected" : null}, pick(x, "name")))),
        v.previous ? h("a", {class: "btn small", href: link(v.previous), id: "lb-prev"}, "‹ Previous shift") : null,
        h("b", {id: "lb-shift"}, dayTxt(sh.date), " · ", shiftName(sh.name), " ", h("span", {class: "muted", translate: "no"}, `${time(sh.from)}–${time(sh.to)}`)),
        v.next ? h("a", {class: "btn small", href: link(v.next), id: "lb-next"}, "Next shift ›") : null),
      h("section", {class: "panel", id: "lb-summary"}, h("h2", {}, "Summary of the shift"),
        figs([...(P ? [["OEE", pct(P.oee), "oee"], [L().t("Made"), num(P.total), "total"], [L().t("Good units"), num(P.good), "good"], [L().t("Downtime (min)"), mins(P.downtime_s || 0), "downtime"],
          [L().t("Stops not coded"), String(P.uncoded ?? 0), "uncoded", P.uncoded ? "bad" : ""]] : []),
          [L().t("Alarms"), String(S.alarms), "alarms"], [L().t("Work orders opened"), String(S.work_orders_opened), "wo-opened"], [L().t("Work orders closed"), String(S.work_orders_closed), "wo-closed"]]),
        S.stops && S.stops.length ? h("table", {class: "grid compact", id: "lb-stops"}, h("tbody", {}, S.stops.map((x) => h("tr", {"data-start": x.start_ms},
          h("td", {translate: "no"}, `${time(x.start)}–${time(x.end)}`), h("td", {translate: "no"}, `${mins(x.seconds)} ${L().t("min")}`),
          h("td", {}, can("operator") ? reasonSelect(x, area, here) : reasonName(x.code)))))) : null),
      h("section", {class: "panel"}, h("h2", {}, "Open issues from earlier shifts"),
        v.carried.length ? h("ul", {class: "lentries", id: "lb-carried"}, v.carried.map((e) => entry(e, true))) : h("p", {class: "muted", id: "lb-carried-none"}, "None.")),
      h("section", {class: "panel"}, h("h2", {}, "Notes of this shift"),
        v.entries.length ? h("ul", {class: "lentries", id: "lb-entries"}, v.entries.map((e) => entry(e, false))) : h("p", {class: "muted"}, "No notes yet."),
        can("operator") ? h("form", {id: "lb-form", onsubmit: async (e) => {
          e.preventDefault(); const f = e.target;
          const x = await api("/api/logbook-entries", "POST", {area, date: sh.date, shift: sh.name, text: f.text.value, issue: f.issue.checked});
          if (!x.ok) { toast(msg(x), "error"); return; } here();
        }}, h("label", {class: "field"}, h("span", {}, "Add a note for the next shift"), h("textarea", {name: "text", rows: 3, required: true, dir: "auto", id: "lb-text"})),
          h("div", {class: "toolbar"}, h("label", {class: "check"}, h("input", {type: "checkbox", name: "issue", id: "lb-issue"}), h("span", {}, "An open issue (carried over until closed)")),
            h("button", {type: "submit", class: "btn primary", id: "lb-add"}, "Add"))) : null),
      h("section", {class: "panel", id: "lb-handover"}, h("h2", {}, "Handover"),
        v.signoff?.handover ? h("pre", {class: "lb-handover-text", dir: "auto", id: "lb-handover-signed"}, v.signoff.handover) : null,
        !v.signoff && can("operator") ? h("div", {id: "lb-draft"},
          v.draft ? [h("p", {class: "muted small"}, v.draft.edited_by ? `${L().t("Edited by")} ${v.draft.edited_by}` : `${L().t("Drafted")} (${v.draft.by === "facts" ? L().t("from the shift's facts") : v.draft.by})`,
              (v.draft.unverified || []).length ? [" · ", h("span", {class: "chip as-unverified"}, L().t("Not found in the facts:"), " ", (v.draft.unverified || []).join(", "))] : ""),
            h("textarea", {id: "lb-draft-text", rows: 10, dir: "auto"}, v.draft.text),
            h("div", {class: "toolbar"}, h("button", {type: "button", class: "btn", id: "lb-draft-save", onclick: async () => {
              const x = await api(`/api/logbook/${enc(area)}/draft`, "PUT", {date: sh.date, shift: sh.name, text: $("lb-draft-text").value}); if (!x.ok) { toast(msg(x), "error"); return; } toast(L().t("Saved.")); here();
            }}, "Save the handover text"))] : null,
          h("button", {type: "button", class: "btn", id: "lb-draft-make", onclick: async (e) => {
            e.target.disabled = true; e.target.textContent = L().t("Drafting…");
            const x = await api(`/api/logbook/${enc(area)}/draft`, "POST", {date: sh.date, shift: sh.name, lang: (window.OpcareI18n?.lang || "en") === "ar" ? "ar" : "en"});
            if (!x.ok) { toast(msg(x), "error"); e.target.disabled = false; return; } here();
          }}, v.draft ? "Draft it again" : "Draft the handover")) : null,
        v.signoff ? h("p", {id: "lb-signed"}, L().t("Taken over and signed by"), " ", h("b", {translate: "no"}, v.signoff.signed_by), " · ", h("span", {translate: "no"}, `${dayTxt(v.signoff.at.slice(0, 10))} ${time(v.signoff.at)}`))
          : can("operator") ? h("button", {type: "button", class: "btn primary", id: "lb-sign", onclick: async () => {
            if (!confirm(L().t("Sign that you have read this shift's notes and take over?"))) return;
            const x = await api(`/api/logbook/${enc(area)}/sign`, "POST", {date: sh.date, shift: sh.name}); if (!x.ok) { toast(msg(x), "error"); return; } here();
          }}, "I have read the notes and take over") : h("p", {class: "muted"}, "Not signed yet.")));
  }

  window.OpcareProduction = {route};
})();
