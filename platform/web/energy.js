/* Opcare DAQ – Energy tab (roadmap step 3.1). What each meter used and cost, month by month; utility bills typed in
   from the paper bill and checked against the platform's own figures (±2 %); meters on assets and virtual meters
   (sums and differences: losses, common services, water not billed); tariffs: Egyptian presets with their source and
   date, time of use, demand charges, net metering for solar, and any tariff of the customer's own. Plain JavaScript,
   no build step. */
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
  const num = (v, d) => {
    if (v === null || v === undefined) return "—";
    const dec = d ?? (Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 10 ? 1 : 2);
    return v.toLocaleString(L().locale || undefined, {minimumFractionDigits: dec, maximumFractionDigits: dec});
  };
  const money = (v) => v === null || v === undefined ? "—" : `${num(v, 2)}`;
  // a signed percentage reads the same in both languages: a left-to-right island
  const pct = (v) => v === null || v === undefined ? "—" : `\u2066${v > 0 ? "+" : ""}${num(v, 2).replace(/[\u061C\u200E\u200F]/g, "")} %\u2069`;
  const UTIL_TEXT = {electricity: "Electricity", water: "Water", gas: "Gas"};
  const STATUS_TEXT = {pass: "Within tolerance", fail: "Outside tolerance", estimated: "Estimated reading – not counted", no_data: "No history for the period"};
  const monthName = (k) => new Date(k + "-15T12:00:00").toLocaleDateString(L().locale, {month: "short", year: "2-digit"});
  const day = (s) => new Date(s + "T12:00:00").toLocaleDateString(L().locale, {day: "numeric", month: "short", year: "numeric"});
  const st = {data: null, monthly: null, util: "electricity", chart: null, form: null};

  async function load(force) {
    if (!st.data || force) {
      const r = await api("/api/energy");
      if (!r.ok) throw new Error(msg(r));
      st.data = r.data;
    }
    return st.data;
  }
  function nav(cur) {
    return h("div", {class: "notify-tabs", role: "tablist"}, [["#energy", "Use and cost"], ["#energy-bills", "Utility bills"], ["#energy-meters", "Meters"], ["#energy-tariffs", "Tariffs"]].map(([href, text]) =>
      h("a", {href, class: `chip-tab${cur === href ? " on" : ""}`, role: "tab", "aria-selected": cur === href ? "true" : "false"}, text)));
  }
  function head(cur, intro) {
    return [h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Energy"), h("p", {class: "muted"}, intro))), nav(cur)];
  }

  async function route(hash) {
    const root = $("view-energy");
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }    // the role decides what is offered
    if (hash === "#energy-bills") return bills(root);
    if (hash === "#energy-meters") return metersPage(root);
    if (hash.startsWith("#energy-meter-")) return meterForm(root, decodeURIComponent(hash.slice(14)));
    if (hash === "#energy-tariffs") return tariffsPage(root);
    if (hash.startsWith("#energy-tariff-")) return tariffForm(root, decodeURIComponent(hash.slice(15)));
    return overview(root);
  }

  // ------------------------------------------------------------------ use and cost, month by month
  async function overview(root) {
    const d = await load(true);
    const r = await api("/api/energy/monthly?months=12");
    if (!r.ok) throw new Error(msg(r));
    st.monthly = r.data;
    const months = r.data.months;
    const rows = r.data.meters.filter((m) => m.utility === st.util);
    const utilTabs = h("div", {class: "seg", role: "group"}, Object.keys(d.utilities).map((u) =>
      h("button", {type: "button", class: `btn${st.util === u ? " primary" : ""}`, "data-util": u, onclick: () => { st.util = u; st.chart = null; overview(root); }}, UTIL_TEXT[u])));
    const sel = rows.find((m) => m.meter_id === st.chart) || rows[0];
    const table = h("div", {class: "table-wrap"}, h("table", {class: "grid compact", id: "energy-months"},
      h("thead", {}, h("tr", {}, h("th", {scope: "col"}, "Meter"), months.map((m) => h("th", {scope: "col", class: "num", translate: "no"}, monthName(m.month), m.partial ? "*" : "")))),
      h("tbody", {}, rows.length ? rows.map((m) => h("tr", {"data-meter": m.meter_id, class: sel && sel.meter_id === m.meter_id ? "on" : "", style: "cursor:pointer",
        onclick: () => { st.chart = m.meter_id; overview(root); }},
        h("th", {scope: "row"}, pick(m, "name"), h("div", {class: "muted small"}, m.kind === "virtual" ? L().t("virtual meter") : "", m.tariff_id ? "" : (m.kind === "virtual" ? "" : L().t("no tariff")))),
        m.values.map((v) => h("td", {class: "num", translate: "no"}, num(v.quantity), v.cost !== null && v.cost !== undefined ? h("div", {class: "muted small"}, money(v.cost)) : ""))))
        : h("tr", {}, h("td", {colspan: months.length + 1, class: "muted"}, "No meters for this utility yet.")))));
    const unit = sel ? sel.unit : "";
    put(root, head("#energy", "What each meter used and what it cost, month by month (the current month so far, marked *). Costs follow each meter's tariff; amounts in EGP."),
      h("section", {class: "panel"}, h("div", {class: "panel-head"}, utilTabs, h("span", {class: "muted small"}, h("span", {}, "Quantities in"), " ", h("span", {translate: "no"}, unit), " · ", h("span", {}, "cost in EGP under each figure"))),
        table),
      sel ? h("section", {class: "panel"}, h("h2", {}, pick(sel, "name")), chart(sel, months)) : null);
  }
  function chart(m, months) {
    const W = 720, H = 220, P = 36, vals = m.values.map((v) => v.quantity || 0), max = Math.max(1, ...vals);
    const bw = (W - 2 * P) / vals.length;
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "chart"); svg.setAttribute("role", "img"); svg.setAttribute("id", "energy-chart");
    svg.setAttribute("aria-label", `${pick(m, "name")}: ${vals.map((v, i) => `${months[i].month} ${Math.round(v)}`).join(", ")}`);
    const el = (t, a, txt) => { const e = document.createElementNS(ns, t); Object.entries(a).forEach(([k, v]) => e.setAttribute(k, v)); if (txt !== undefined) e.textContent = txt; svg.append(e); return e; };
    el("line", {x1: P, x2: W - P, y1: H - P, y2: H - P, stroke: "#C5CED8"});
    vals.forEach((v, i) => {
      const bh = (H - 2 * P) * v / max, x = P + i * bw + bw * 0.15;
      const bar = el("rect", {x, y: H - P - bh, width: bw * 0.7, height: Math.max(bh, 0), rx: 2, fill: months[i].partial ? "#9DB8D9" : "#1F5FA8"});
      const tt = document.createElementNS(ns, "title"); tt.textContent = `${monthName(months[i].month)}: ${num(v)} ${m.unit}`; bar.append(tt);
      el("text", {x: x + bw * 0.35, y: H - P + 14, "text-anchor": "middle", "font-size": 11, fill: "#5B6B7F"}, monthName(months[i].month));
      if (i === vals.indexOf(max)) el("text", {x: x + bw * 0.35, y: H - P - bh - 4, "text-anchor": "middle", "font-size": 11, fill: "#1D2939"}, num(v));
    });
    return svg;
  }

  // ------------------------------------------------------------------ utility bills and the check against them
  async function bills(root) {
    const d = await load(true);
    const r = await api("/api/energy/reconcile");
    if (!r.ok) throw new Error(msg(r));
    const rec = r.data;
    const billable = d.meters.filter((m) => m.kind === "register");
    const f = st.form?._kind === "bill" ? st.form : (st.form = {_kind: "bill", meter_id: billable[0]?.meter_id || "", from: "", to: "", quantity: "", export: "", amount: "", estimated: false, number: "", reading_from: "", reading_to: "", notes: ""});
    const mOf = (id) => d.meters.find((m) => m.meter_id === id);
    const field = (label, key, attrs = {}) => h("label", {class: "field"}, h("span", {}, label), h("input", {...attrs, id: `bill-${key}`, value: f[key], oninput: (e) => { f[key] = attrs.type === "checkbox" ? e.target.checked : e.target.value; }}));
    const form = can("operator") ? h("form", {class: "panel", id: "bill-form", onsubmit: async (e) => {
      e.preventDefault();
      const body = {meter_id: f.meter_id, from: f.from, to: f.to, quantity: f.quantity === "" ? null : Number(f.quantity), amount: f.amount === "" ? null : Number(f.amount),
        export: f.export === "" ? null : Number(f.export), estimated: f.estimated, number: f.number || null, notes: f.notes || null,
        reading_from: f.reading_from === "" ? null : Number(f.reading_from), reading_to: f.reading_to === "" ? null : Number(f.reading_to)};
      const x = await api("/api/energy/bills", "POST", body);
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(L().t("Bill saved.")); st.form = null; bills(root);
    }},
      h("h2", {}, "Type in a bill"),
      h("p", {class: "muted small"}, "From the paper bill: the two reading dates, the quantity billed and the amount. The platform compares the quantity with its own meter, and the amount with the tariff."),
      h("div", {class: "form-grid"},
        h("label", {class: "field"}, h("span", {}, "Meter"), h("select", {id: "bill-meter", onchange: (e) => { f.meter_id = e.target.value; bills(root); }},
          billable.map((m) => h("option", {value: m.meter_id, selected: m.meter_id === f.meter_id ? "selected" : null}, `${pick(m, "name")}${m.account ? ` · ${m.account}` : ""}`)))),
        field("Previous reading date", "from", {type: "date", required: true}), field("This reading date", "to", {type: "date", required: true}),
        field([h("span", {}, "Quantity billed"), " (", h("span", {translate: "no"}, mOf(f.meter_id)?.utility === "electricity" ? "kWh" : "m³"), ")"], "quantity", {type: "number", step: "any", min: 0, required: true}),
        mOf(f.meter_id)?.export_tag ? field("Exported (kWh)", "export", {type: "number", step: "any", min: 0}) : null,
        field("Amount (EGP)", "amount", {type: "number", step: "any", min: 0}),
        field("Previous reading", "reading_from", {type: "number", step: "any", min: 0}), field("This reading", "reading_to", {type: "number", step: "any", min: 0}),
        field("Bill number", "number", {maxlength: 60}),
        h("label", {class: "field check"}, h("input", {type: "checkbox", id: "bill-estimated", checked: f.estimated, onchange: (e) => { f.estimated = e.target.checked; }}), h("span", {}, "Estimated reading (the meter was not read)"))),
      h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "bill-save"}, "Save the bill"))) : null;
    const status = rec.counted ? (rec.verdict ? ["All within tolerance", "ok"] : ["Some outside tolerance", "bad"]) : ["No bills to check yet", ""];
    const verdict = h("div", {class: "report-figs", id: "energy-verdict"},
      h("div", {class: `rfig ${status[1]}`}, h("div", {class: "rfig-label"}, "Bills checked"), h("div", {class: "rfig-val", id: "energy-status"}, status[0]),
        h("div", {class: "muted small"}, h("span", {translate: "no"}, `\u2066${rec.passed} / ${rec.counted}\u2069`), " ", h("span", {}, "within"), " ", h("span", {translate: "no"}, `±${rec.tolerance} %`))),
      h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Bills"), h("div", {class: "rfig-val", translate: "no"}, String(rec.bills.length)),
        h("div", {class: "muted small"}, h("span", {translate: "no"}, String(rec.bills.filter((b) => b.estimated).length)), " ", h("span", {}, "on estimated readings"))));
    const rows = rec.bills.slice().reverse().map((b) => {
      const detail = h("tr", {class: "detail", hidden: true}, h("td", {colspan: 9}, b.cost ? costLines(b.cost) : h("span", {class: "muted"}, "No tariff or no amount: only the quantity is checked.")));
      return [h("tr", {"data-bill": b.bill_id, class: b.status === "fail" ? "bad" : ""},
        h("th", {scope: "row"}, pick(b, "meter"), h("div", {class: "muted small"}, b.source === "twin" ? L().t("made by the twin") : L().t("typed in"))),
        h("td", {translate: "no"}, day(b.from), " → ", day(b.to)),
        h("td", {class: "num", translate: "no"}, num(b.billed), " ", b.unit, b.billed_export ? h("div", {class: "muted small"}, `↑ ${num(b.billed_export)} kWh`) : ""),
        h("td", {class: "num", translate: "no"}, num(b.measured), " ", b.unit, b.measured_export !== null && b.billed_export ? h("div", {class: "muted small"}, `↑ ${num(b.measured_export)} kWh`) : ""),
        h("td", {class: "num", translate: "no"}, pct(b.quantity_diff), b.billed_export ? h("div", {class: "muted small"}, pct(b.export_diff)) : ""),
        h("td", {class: "num", translate: "no"}, money(b.amount)),
        h("td", {class: "num", translate: "no"}, money(b.tariff_amount), b.amount_diff !== null ? h("div", {class: "muted small"}, pct(b.amount_diff)) : ""),
        h("td", {}, h("span", {class: `chip ${b.status === "pass" ? "ok" : b.status === "fail" ? "bad" : ""}`, "data-status": b.status}, STATUS_TEXT[b.status])),
        h("td", {class: "actions-cell"}, h("button", {type: "button", class: "btn small", onclick: () => { detail.hidden = !detail.hidden; }}, "Details"),
          can("operator") ? h("button", {type: "button", class: "btn small", onclick: async () => {
            if (!confirm(L().t("Delete this bill?"))) return;
            const x = await api(`/api/energy/bills/${enc(b.bill_id)}`, "DELETE");
            if (!x.ok) { toast(msg(x), "error"); return; } bills(root);
          }}, "Delete") : null)), detail];
    });
    put(root, head("#energy-bills", "Each bill against the platform: the quantity between the two reading dates from the meter's history, and the bill's amount from the tariff. Within the tolerance both, the bill agrees."),
      h("section", {class: "panel"}, verdict,
        h("div", {class: "table-wrap"}, h("table", {class: "grid compact", id: "bill-table"},
          h("thead", {}, h("tr", {}, ["Meter", "Period", "Billed", "Measured", "Difference", "Amount (EGP)", "By the tariff", "Check", ""].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, rows.length ? rows : h("tr", {}, h("td", {colspan: 9, class: "muted"}, "No bills yet."))))),
        can("engineer") ? h("form", {class: "toolbar", onsubmit: async (e) => {
          e.preventDefault();
          const x = await api("/api/energy/settings", "PUT", {tolerance: Number($("energy-tol").value)});
          if (!x.ok) { toast(msg(x), "error"); return; } toast(L().t("Saved.")); bills(root);
        }}, h("label", {class: "field"}, h("span", {}, "Tolerance (%)"), h("input", {type: "number", id: "energy-tol", min: 0.1, max: 20, step: 0.1, value: rec.tolerance, style: "width:6em"})),
          h("button", {type: "submit", class: "btn"}, "Save")) : null),
      form);
  }
  function costLines(c) {
    return h("table", {class: "grid compact cost-lines"}, h("tbody", {},
      c.lines.map((x) => h("tr", {}, h("td", {}, pick(x, "label")), h("td", {class: "num", translate: "no"}, x.qty !== null ? `${num(x.qty)} ${x.unit}` : ""),
        h("td", {class: "num", translate: "no"}, x.price !== null ? `× ${num(x.price, 2)}` : ""), h("td", {class: "num", translate: "no"}, money(x.amount)))),
      h("tr", {}, h("th", {scope: "row"}, "Total"), h("td", {}), h("td", {class: "muted small"}, c.class > 1 || c.lines.length > 2 ? `${L().t("class")} ${c.class}` : ""), h("th", {class: "num", translate: "no"}, money(c.total)))));
  }

  // ------------------------------------------------------------------ meters
  async function metersPage(root) {
    const d = await load(true);
    const tname = (id) => pick(d.tariffs.find((t) => t.tariff_id === id), "name") || "—";
    put(root, head("#energy-meters", "A meter is a counter tag on an asset (kWh, m³), or a virtual meter: a sum or difference of other meters, e.g. intake minus the transformers (losses), or the water inlet minus every villa's meter (water not billed)."),
      h("section", {class: "panel"}, can("engineer") ? h("div", {class: "toolbar"}, h("a", {class: "btn primary", href: "#energy-meter-", id: "meter-new"}, "New meter")) : null,
        h("div", {class: "table-wrap"}, h("table", {class: "grid compact", id: "meter-table"},
          h("thead", {}, h("tr", {}, ["Meter", "Utility", "Measured by", "Tariff", "Account"].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, d.meters.map((m) => h("tr", {"data-meter": m.meter_id},
            h("th", {scope: "row"}, can("engineer") ? h("a", {href: `#energy-meter-${enc(m.meter_id)}`}, pick(m, "name")) : pick(m, "name")),
            h("td", {}, UTIL_TEXT[m.utility]),
            h("td", {translate: "no", class: "mono small"}, m.kind === "virtual" ? m.terms.map((t, i) => `${i ? (t.factor < 0 ? " − " : " + ") : (t.factor < 0 ? "−" : "")}${Math.abs(t.factor) !== 1 ? Math.abs(t.factor) + "×" : ""}${t.meter || t.tags}`).join("")
              : `${m.tag}${m.factor !== 1 ? ` × ${m.factor}` : ""}${m.export_tag ? ` · ↑ ${m.export_tag}` : ""}`),
            h("td", {}, m.tariff_id ? tname(m.tariff_id) : "—"), h("td", {translate: "no"}, m.account || "—"))))))));
  }
  async function meterForm(root, mid) {
    if (!can("engineer")) { put(root, h("div", {class: "panel"}, h("p", {}, "Only engineers define meters."))); return; }
    const d = await load();
    if (!st.form || st.form._kind !== "meter" || st.form._id !== mid) {
      const m = d.meters.find((x) => x.meter_id === mid);
      st.form = m ? {...JSON.parse(JSON.stringify(m)), _kind: "meter", _id: mid} : {_kind: "meter", _id: mid, meter_id: "", name: "", name_ar: "", utility: "electricity", kind: "register", tag: "", factor: 1, terms: [{meter: "", factor: 1}]};
      if (!st.form.terms) st.form.terms = [{meter: "", factor: 1}];
    }
    const f = st.form, redraw = () => meterForm(root, mid);
    const inp = (label, key, attrs = {}) => h("label", {class: "field"}, h("span", {}, label), h("input", {...attrs, id: `meter-${key}`, value: f[key] ?? "", oninput: (e) => { f[key] = e.target.value; }}));
    const terms = f.kind === "virtual" ? h("div", {class: "panel", id: "meter-terms"}, h("h3", {}, "Made of"),
      h("p", {class: "muted small"}, "Each line is a meter or a tag pattern (* stands for any part, e.g. gc.zone-*.*.water-m3 for every villa), times a factor: 1 adds it, −1 takes it away."),
      f.terms.map((t, i) => h("div", {class: "toolbar"},
        h("select", {"aria-label": L().t("Meter"), onchange: (e) => { t.meter = e.target.value || undefined; if (t.meter) delete t.tags; redraw(); }},
          h("option", {value: ""}, L().t("tag pattern…")), d.meters.filter((m) => m.meter_id !== f.meter_id && m.utility === f.utility).map((m) => h("option", {value: m.meter_id, selected: t.meter === m.meter_id ? "selected" : null}, pick(m, "name")))),
        t.meter ? null : h("input", {class: "mono", placeholder: "gc.zone-*.*.water-m3", value: t.tags || "", "aria-label": L().t("Tag pattern"), oninput: (e) => { t.tags = e.target.value; }}),
        h("input", {type: "number", step: "any", value: t.factor ?? 1, style: "width:6em", "aria-label": L().t("Factor"), oninput: (e) => { t.factor = Number(e.target.value); }}),
        h("button", {type: "button", class: "btn small", onclick: () => { f.terms.splice(i, 1); redraw(); }}, "Remove"))),
      h("button", {type: "button", class: "btn small", onclick: () => { f.terms.push({meter: "", factor: 1}); redraw(); }}, "Add a line")) : null;
    put(root, head("#energy-meters", mid ? `${L().t("Meter")} ${mid}` : L().t("New meter")),
      h("form", {class: "panel", id: "meter-form", onsubmit: async (e) => {
        e.preventDefault();
        const body = {...f}; delete body._kind; delete body._id;
        if (body.kind === "virtual") { body.terms = f.terms.map((t) => t.meter ? {meter: t.meter, factor: t.factor ?? 1} : {tags: t.tags, factor: t.factor ?? 1}); ["tag", "export_tag", "demand_tag", "factor"].forEach((k) => delete body[k]); }
        else { delete body.terms; body.factor = Number(body.factor || 1); }
        ["export_tag", "demand_tag", "tariff_id", "asset_id", "account", "name_ar"].forEach((k) => { if (body[k] === "") body[k] = null; });
        const id = mid || body.meter_id;
        const x = await api(`/api/energy/meters/${enc(id)}`, "PUT", body);
        if (!x.ok) { toast(msg(x), "error"); return; }
        toast(L().t("Meter saved.")); st.form = null; location.hash = "#energy-meters";
      }},
        h("div", {class: "form-grid"},
          mid ? null : inp("Meter id", "meter_id", {required: true, pattern: "[a-z0-9][a-z0-9._\\-]*", class: "mono"}),
          inp("Name", "name", {required: true}), inp("Name in Arabic", "name_ar", {dir: "rtl"}),
          h("label", {class: "field"}, h("span", {}, "Utility"), h("select", {id: "meter-utility", onchange: (e) => { f.utility = e.target.value; f.tariff_id = null; redraw(); }},
            Object.keys(d.utilities).map((u) => h("option", {value: u, selected: f.utility === u ? "selected" : null}, UTIL_TEXT[u])))),
          h("label", {class: "field"}, h("span", {}, "Kind"), h("select", {id: "meter-kind", onchange: (e) => { f.kind = e.target.value; redraw(); }},
            h("option", {value: "register", selected: f.kind === "register" ? "selected" : null}, L().t("Counter tag")), h("option", {value: "virtual", selected: f.kind === "virtual" ? "selected" : null}, L().t("Virtual meter")))),
          f.kind === "register" ? [inp("Counter tag (only goes up)", "tag", {required: true, class: "mono"}), inp("Factor (CT ratio, Wh → kWh …)", "factor", {type: "number", step: "any"}),
            f.utility === "electricity" ? [inp("Export counter (two-way meter)", "export_tag", {class: "mono"}), inp("Demand tag (kW)", "demand_tag", {class: "mono"})] : null] : null,
          h("label", {class: "field"}, h("span", {}, "Tariff"), h("select", {id: "meter-tariff", onchange: (e) => { f.tariff_id = e.target.value || null; }},
            h("option", {value: ""}, "—"), d.tariffs.filter((t) => t.utility === f.utility).map((t) => h("option", {value: t.tariff_id, selected: f.tariff_id === t.tariff_id ? "selected" : null}, pick(t, "name"))))),
          inp("Asset", "asset_id", {class: "mono"}), inp("Utility account number", "account")),
        terms,
        h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "meter-save"}, "Save"), h("a", {class: "btn", href: "#energy-meters", onclick: () => { st.form = null; }}, "Cancel"),
          mid ? h("button", {type: "button", class: "btn danger", onclick: async () => {
            if (!confirm(L().t("Delete this meter?"))) return;
            const x = await api(`/api/energy/meters/${enc(mid)}`, "DELETE");
            if (!x.ok) { toast(msg(x), "error"); return; } st.form = null; location.hash = "#energy-meters";
          }}, "Delete") : null)));
  }

  // ------------------------------------------------------------------ tariffs
  async function tariffsPage(root) {
    const d = await load(true);
    const card = (t, preset) => h("div", {class: "panel report-card", "data-tariff": t.tariff_id},
      h("h3", {}, pick(t, "name")), h("div", {class: "muted small"}, UTIL_TEXT[t.utility], t.effective ? ` · ${L().t("from")} ${day(t.effective)}` : ""),
      t.source ? h("p", {class: "small"}, h("b", {}, L().t("Source:")), " ", h("span", {translate: "no"}, pick(t, "source"))) : null,
      h("p", {class: "small mono", translate: "no"}, summary(t)),
      h("div", {class: "toolbar"}, preset ? (can("engineer") ? h("button", {type: "button", class: "btn small", onclick: () => {
        st.form = {...JSON.parse(JSON.stringify(t)), _kind: "tariff", _id: "", tariff_id: `${t.tariff_id}-site`}; location.hash = "#energy-tariff-";
      }}, "Use a copy") : null) : can("engineer") ? h("a", {class: "btn small", href: `#energy-tariff-${enc(t.tariff_id)}`}, "Edit") : null));
    put(root, head("#energy-tariffs", "What a unit costs. The presets are published Egyptian rates with their source and date: use a copy and check it against a real bill. Any other tariff (a contract price, time of use, a demand charge, net metering for solar) can be defined too."),
      h("section", {class: "panel"}, h("div", {class: "toolbar"}, h("h2", {}, "The site's tariffs"), can("engineer") ? h("a", {class: "btn primary", href: "#energy-tariff-", id: "tariff-new", onclick: () => { st.form = null; }}, "New tariff") : null),
        h("div", {class: "report-cards", id: "tariff-list"}, d.tariffs.length ? d.tariffs.map((t) => card(t, false)) : h("p", {class: "muted"}, "No tariffs yet: use a copy of a preset below."))),
      h("section", {class: "panel"}, h("h2", {}, "Presets"), h("div", {class: "report-cards", id: "preset-list"}, d.presets.map((t) => card(t, true)))));
  }
  function summary(t) {
    const cl = t.classes.map((c) => `${c.up_to === null ? "∞" : "≤" + c.up_to}: ${c.blocks.map((b) => `${b.up_to === null ? "" : "≤" + b.up_to + "@"}${b.price}`).join(" ")}${c.fixed ? ` +${c.fixed}` : ""}`);
    const extra = [t.tou ? `TOU ${t.tou.periods.map((p) => `${p.from}–${p.to}@${p.price}`).join(", ")} else ${t.tou.default_price}` : "", t.export ? `export: ${t.export.mode}` : "",
      t.demand ? `demand ${t.demand.price}/kW` : "", ...(t.surcharges || []).map((s) => `${s.name} ${s.percent}%`)].filter(Boolean);
    return [cl.length > 3 ? cl.slice(0, 3).join(" | ") + " …" : cl.join(" | "), ...extra].join(" · ");
  }
  async function tariffForm(root, tid) {
    if (!can("engineer")) { put(root, h("div", {class: "panel"}, h("p", {}, "Only engineers define tariffs."))); return; }
    const d = await load();
    if (!st.form || st.form._kind !== "tariff" || st.form._id !== tid) {
      const t = d.tariffs.find((x) => x.tariff_id === tid);
      st.form = t ? {...JSON.parse(JSON.stringify(t)), _kind: "tariff", _id: tid}
        : {_kind: "tariff", _id: tid, tariff_id: "", name: "", utility: "electricity", currency: "EGP", source: "", classes: [{up_to: null, blocks: [{up_to: null, price: 0}], fixed: 0}], fixed: 0, fees: [], surcharges: []};
    }
    const f = st.form, redraw = () => tariffForm(root, tid);
    const numIn = (obj, key, label, attrs = {}) => h("input", {type: "number", step: "any", min: 0, value: obj[key] ?? "", style: "width:7em", "aria-label": L().t(label), ...attrs,
      oninput: (e) => { obj[key] = e.target.value === "" ? null : Number(e.target.value); }});
    const txt = (label, key, attrs = {}) => h("label", {class: "field"}, h("span", {}, label), h("input", {...attrs, id: `tariff-${key}`, value: f[key] ?? "", oninput: (e) => { f[key] = e.target.value; }}));
    const classes = h("div", {id: "tariff-classes"}, h("h3", {}, "Classes and blocks"),
      h("p", {class: "muted small"}, "The month's total picks the class (the first whose limit it does not pass; the last has no limit). Inside a class the blocks are charged one after the other, each up to its limit, counted from zero. A flat price is one class with one block."),
      f.classes.map((c, i) => h("div", {class: "panel", "data-class": i + 1},
        h("div", {class: "toolbar"}, h("b", {}, `${L().t("Class")} ${i + 1}`), h("span", {}, "up to"), i === f.classes.length - 1 ? h("span", {class: "muted"}, "no limit") : numIn(c, "up_to", "Class limit"),
          h("span", {}, "monthly charge"), numIn(c, "fixed", "Monthly charge"),
          f.classes.length > 1 ? h("button", {type: "button", class: "btn small", onclick: () => { f.classes.splice(i, 1); f.classes[f.classes.length - 1].up_to = null; redraw(); }}, "Remove the class") : null),
        c.blocks.map((b, j) => h("div", {class: "toolbar small"}, h("span", {}, `${L().t("Block")} ${j + 1}:`), h("span", {}, "up to"),
          j === c.blocks.length - 1 ? h("span", {class: "muted"}, "the rest") : numIn(b, "up_to", "Block limit"), h("span", {}, "price per unit"), numIn(b, "price", "Price"),
          c.blocks.length > 1 ? h("button", {type: "button", class: "btn small", onclick: () => { c.blocks.splice(j, 1); c.blocks[c.blocks.length - 1].up_to = null; redraw(); }}, "Remove") : null)),
        h("button", {type: "button", class: "btn small", onclick: () => { const last = c.blocks[c.blocks.length - 1]; last.up_to = last.up_to ?? 0; c.blocks.push({up_to: null, price: last.price}); redraw(); }}, "Add a block"))),
      h("button", {type: "button", class: "btn small", id: "tariff-add-class", onclick: () => { const last = f.classes[f.classes.length - 1]; last.up_to = last.up_to ?? 0; f.classes.push({up_to: null, blocks: [{up_to: null, price: 0}], fixed: 0}); redraw(); }}, "Add a class"));
    const tou = h("div", {class: "panel", id: "tariff-tou"}, h("label", {class: "field check"}, h("input", {type: "checkbox", checked: !!f.tou, onchange: (e) => {
      f.tou = e.target.checked ? {periods: [{name: "Peak", name_ar: "ذروة", from: "17:00", to: "22:00", price: 0}], default_name: "Off-peak", default_price: 0} : null; redraw(); }}), h("span", {}, "Time of use: each hour at its period's price (instead of the blocks)")),
      f.tou ? [f.tou.periods.map((p, i) => h("div", {class: "toolbar small"},
        h("input", {value: p.name, style: "width:8em", "aria-label": L().t("Period name"), oninput: (e) => { p.name = e.target.value; }}),
        h("input", {type: "time", value: p.from, "aria-label": L().t("From"), oninput: (e) => { p.from = e.target.value; }}), h("span", {}, "to"),
        h("input", {type: "time", value: p.to, "aria-label": L().t("To"), oninput: (e) => { p.to = e.target.value; }}),
        h("span", {}, "price"), numIn(p, "price", "Price"),
        h("button", {type: "button", class: "btn small", onclick: () => { f.tou.periods.splice(i, 1); if (!f.tou.periods.length) f.tou = null; redraw(); }}, "Remove"))),
      h("div", {class: "toolbar small"}, h("span", {}, "Other hours"), numIn(f.tou, "default_price", "Price"),
        h("button", {type: "button", class: "btn small", onclick: () => { f.tou.periods.push({name: "Shoulder", from: "08:00", to: "17:00", price: 0}); redraw(); }}, "Add a period"))] : null);
    const extras = h("div", {class: "panel form-grid", id: "tariff-extras"},
      f.utility === "electricity" ? h("label", {class: "field"}, h("span", {}, "Solar export"), h("select", {id: "tariff-export", onchange: (e) => {
        f.export = e.target.value === "net" ? {mode: "net"} : e.target.value === "price" ? {mode: "price", price: f.export?.price || 0} : null; redraw(); }},
        h("option", {value: ""}, L().t("not allowed")), h("option", {value: "net", selected: f.export?.mode === "net" ? "selected" : null}, L().t("net metering (offsets import)")),
        h("option", {value: "price", selected: f.export?.mode === "price" ? "selected" : null}, L().t("paid per kWh exported")))) : null,
      f.export?.mode === "price" ? h("label", {class: "field"}, h("span", {}, "Export price per kWh"), numIn(f.export, "price", "Export price")) : null,
      f.utility === "electricity" ? h("label", {class: "field"}, h("span", {}, "Demand charge per kW"), numIn(f.demand || (f.demand = {price: null, min_kw: 0}), "price", "Demand charge")) : null,
      h("label", {class: "field"}, h("span", {}, "Monthly fee"), numIn(f, "fixed", "Monthly fee")),
      h("div", {class: "field"}, h("span", {}, "Surcharges (% of the energy charge, e.g. sewage, or of the subtotal, e.g. VAT)"),
        (f.surcharges || []).map((s, i) => h("div", {class: "toolbar small"}, h("input", {value: s.name, style: "width:9em", "aria-label": L().t("Name"), oninput: (e) => { s.name = e.target.value; }}),
          numIn(s, "percent", "Percent"), h("span", {}, "%"), h("select", {onchange: (e) => { s.of = e.target.value; }}, h("option", {value: "energy", selected: s.of === "energy" ? "selected" : null}, L().t("of the energy charge")),
            h("option", {value: "subtotal", selected: s.of === "subtotal" ? "selected" : null}, L().t("of the subtotal"))),
          h("button", {type: "button", class: "btn small", onclick: () => { f.surcharges.splice(i, 1); redraw(); }}, "Remove"))),
        h("button", {type: "button", class: "btn small", onclick: () => { (f.surcharges = f.surcharges || []).push({name: "", percent: 0, of: "energy"}); redraw(); }}, "Add a surcharge")));
    const out = h("div", {id: "tariff-try-out"});
    const body = () => { const b = {...f}; delete b._kind; delete b._id; if (b.demand && (b.demand.price === null || b.demand.price === undefined)) b.demand = null; if (!b.effective) b.effective = null;
      (b.surcharges || []).forEach((s) => { s.of = s.of || "energy"; }); return b; };
    const trial = h("form", {class: "panel", id: "tariff-try", onsubmit: async (e) => {
      e.preventDefault();
      const x = await api("/api/energy/cost", "POST", {tariff: {...body(), tariff_id: body().tariff_id || "trial"}, quantity: Number($("try-q").value), export: Number($("try-e")?.value || 0), days: 30});
      if (!x.ok) { out.replaceChildren(h("p", {class: "err-line"}, msg(x))); return; }
      out.replaceChildren(costLines(x.data));
    }}, h("h3", {}, "Try it"), h("div", {class: "toolbar"}, h("label", {class: "field"}, h("span", {}, "A month's quantity"), h("input", {type: "number", id: "try-q", min: 0, step: "any", value: 500, style: "width:8em"})),
      f.export ? h("label", {class: "field"}, h("span", {}, "Exported"), h("input", {type: "number", id: "try-e", min: 0, step: "any", value: 0, style: "width:8em"})) : null,
      h("button", {type: "submit", class: "btn"}, "Work out the bill")), out);
    put(root, head("#energy-tariffs", tid ? `${L().t("Tariff")} ${tid}` : L().t("New tariff")),
      h("form", {class: "panel", id: "tariff-form", onsubmit: async (e) => {
        e.preventDefault();
        const b = body(), id = tid || b.tariff_id;
        const x = await api(`/api/energy/tariffs/${enc(id)}`, "PUT", b);
        if (!x.ok) { toast(msg(x), "error"); return; }
        toast(L().t("Tariff saved.")); st.form = null; location.hash = "#energy-tariffs";
      }},
        h("div", {class: "form-grid"}, tid ? null : txt("Tariff id", "tariff_id", {required: true, class: "mono", pattern: "[a-z0-9][a-z0-9._\\-]*"}),
          txt("Name", "name", {required: true}), txt("Name in Arabic", "name_ar", {dir: "rtl"}),
          h("label", {class: "field"}, h("span", {}, "Utility"), h("select", {id: "tariff-utility", onchange: (e) => { f.utility = e.target.value; if (f.utility !== "electricity") { f.export = null; f.demand = null; } redraw(); }},
            Object.keys(d.utilities).map((u) => h("option", {value: u, selected: f.utility === u ? "selected" : null}, UTIL_TEXT[u])))),
          txt("In force from", "effective", {type: "date"}), txt("Source (where the prices come from)", "source")),
        classes, tou, extras,
        h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "tariff-save"}, "Save"), h("a", {class: "btn", href: "#energy-tariffs", onclick: () => { st.form = null; }}, "Cancel"),
          tid ? h("button", {type: "button", class: "btn danger", onclick: async () => {
            if (!confirm(L().t("Delete this tariff?"))) return;
            const x = await api(`/api/energy/tariffs/${enc(tid)}`, "DELETE");
            if (!x.ok) { toast(msg(x), "error"); return; } st.form = null; location.hash = "#energy-tariffs";
          }}, "Delete") : null)),
      trial);
  }

  window.OpcareEnergy = {route};
})();
