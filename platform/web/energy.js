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
    return h("div", {class: "notify-tabs", role: "tablist"}, [["#energy", "Use and cost"], ["#energy-performance", "Performance and savings"], ["#energy-carbon", "Carbon and ESG"], ["#energy-bills", "Utility bills"], ["#energy-meters", "Meters"], ["#energy-tariffs", "Tariffs"]].map(([href, text]) =>
      h("a", {href, class: `chip-tab${cur === href ? " on" : ""}`, role: "tab", "aria-selected": cur === href ? "true" : "false"}, text)));
  }
  function head(cur, intro) {
    return [h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Energy"), h("p", {class: "muted"}, intro))), nav(cur)];
  }

  async function route(hash) {
    const root = $("view-energy");
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }    // the role decides what is offered
    if (hash === "#energy-bills") return bills(root);
    if (hash === "#energy-performance") return performance(root);
    if (hash === "#energy-carbon") return carbonPage(root);
    if (hash.startsWith("#energy-ghg-source-")) return ghgSourceForm(root, decodeURIComponent(hash.slice(19)));
    if (hash.startsWith("#energy-baseline-")) return baselineForm(root, decodeURIComponent(hash.slice(17)));
    if (hash.startsWith("#energy-enpi-")) return enpiForm(root, decodeURIComponent(hash.slice(13)));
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


  // ------------------------------------------------------------------ performance: EnPIs, baselines, savings (roadmap 3.2)
  const KIND_TEXT = {meter: "Meter", counter: "Counter increase", integral: "Rate × hours", hours: "Hours on", avg: "Average", cdd: "Cooling degree days",
    hdd: "Heating degree days", days: "Days", constant: "Constant", asset_count: "Number of assets"};
  const localToday = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
  async function performance(root) {
    await load(true);
    const ov = await api("/api/energy/performance");
    if (!ov.ok) throw new Error(msg(ov));
    const P = ov.data;
    if (!st.perf) {
      const b0 = P.baselines[0];
      st.perf = {from: b0 ? b0.to : localToday(), to: localToday(), interval: "day", baseline: b0?.baseline_id || null};
    }
    const q = st.perf;
    const ev = P.enpis.length && q.to > q.from ? await api(`/api/energy/enpis/values?from=${q.from}&to=${q.to}&interval=${q.interval === "day" && daysBetween(q.from, q.to) > 62 ? "month" : q.interval}`) : null;
    const period = h("form", {class: "panel report-period", id: "perf-period", onsubmit: (e) => { e.preventDefault(); performance(root); }},
      h("label", {class: "field"}, h("span", {}, "Reporting period from"), h("input", {type: "date", id: "perf-from", value: q.from, onchange: (e) => { q.from = e.target.value; }})),
      h("label", {class: "field"}, h("span", {}, "to (not included)"), h("input", {type: "date", id: "perf-to", value: q.to, onchange: (e) => { q.to = e.target.value; }})),
      h("label", {class: "field"}, h("span", {}, "Interval"), h("select", {onchange: (e) => { q.interval = e.target.value; }},
        h("option", {value: "day", selected: q.interval === "day" ? "selected" : null}, L().t("day")), h("option", {value: "month", selected: q.interval === "month" ? "selected" : null}, L().t("month")))),
      h("button", {type: "submit", class: "btn primary", id: "perf-show"}, "Show"));
    const enpiTable = ev && ev.ok ? h("div", {class: "table-wrap"}, h("table", {class: "grid compact", id: "enpi-table"},
      h("thead", {}, h("tr", {}, ["Indicator", "Unit", "Base period", "Reporting period", "Change", ""].map((x) => h("th", {scope: "col"}, x)))),
      h("tbody", {}, ev.data.enpis.map((e) => {
        const good = e.change_pct === null ? null : (e.lower_is_better ? e.change_pct < 0 : e.change_pct > 0);
        return h("tr", {"data-enpi": e.enpi_id}, h("th", {scope: "row"}, pick(e, "name"), e.target_pct ? h("div", {class: "muted small"}, h("span", {}, "target"), " ", h("span", {translate: "no"}, `${e.lower_is_better ? "−" : "+"}${e.target_pct} %`)) : ""),
          h("td", {translate: "no"}, e.unit), h("td", {class: "num", translate: "no"}, num(e.base_value, e.decimals)), h("td", {class: "num", translate: "no"}, num(e.value, e.decimals)),
          h("td", {class: `num ${good === null ? "" : good ? "good" : "bad"}`, translate: "no"}, pct(e.change_pct)),
          h("td", {class: "actions-cell"}, can("engineer") ? h("a", {class: "btn small", href: `#energy-enpi-${enc(e.enpi_id)}`}, "Edit") : null));
      })))) : h("p", {class: "muted"}, P.enpis.length ? "Pick a reporting period." : "No indicators yet.");
    const sel = P.baselines.find((b) => b.baseline_id === q.baseline) || P.baselines[0];
    let savingsPanel = null;
    if (sel && q.to > q.from) {
      const r = await api(`/api/energy/baselines/${enc(sel.baseline_id)}/savings?from=${q.from}&to=${q.to}`);
      savingsPanel = r.ok ? savingsView(sel, r.data) : h("p", {class: "err-line"}, msg(r));
    }
    put(root, head("#energy-performance", "Energy performance indicators (ISO 50001) against their base period, and the savings of energy measures: a baseline model of the energy on what drives it (weather, water pumped, dark hours…), fitted on the days before the measure, gives what would have been used; less what was metered is the saving."),
      period,
      h("section", {class: "panel"}, h("div", {class: "toolbar"}, h("h2", {}, "Indicators (EnPIs)"), can("engineer") ? h("a", {class: "btn", href: "#energy-enpi-", id: "enpi-new", onclick: () => { st.form = null; }}, "New indicator") : null), enpiTable,
        h("p", {class: "muted small"}, "The change compares the reporting period with the base period as they are, without correcting for the weather; the savings below are corrected.")),
      h("section", {class: "panel"}, h("div", {class: "toolbar"}, h("h2", {}, "Baselines and savings"), can("engineer") ? h("a", {class: "btn", href: "#energy-baseline-", id: "baseline-new", onclick: () => { st.form = null; }}, "New baseline") : null),
        P.baselines.length ? h("div", {class: "notify-tabs", id: "baseline-pick"}, P.baselines.map((b) => h("button", {type: "button", class: `chip-tab${sel && b.baseline_id === sel.baseline_id ? " on" : ""}`, "data-baseline": b.baseline_id,
          onclick: () => { q.baseline = b.baseline_id; performance(root); }}, pick(b, "name")))) : h("p", {class: "muted"}, "No baselines yet."),
        savingsPanel));
  }
  function daysBetween(a, b) { return Math.round((new Date(b) - new Date(a)) / 86400000); }
  function savingsView(b, sv) {
    const m = b.model, names = b.variables.map((v) => pick(v, "name"));
    const eq = h("p", {class: "small eq", dir: "ltr", id: "model-eq"}, h("span", {translate: "no"}, `E = ${num(m.beta[0], 2)}`),
      b.variables.map((v, i) => [h("span", {translate: "no"}, ` ${m.beta[i + 1] < 0 ? "−" : "+"} ${num(Math.abs(m.beta[i + 1]), 4)} × `), h("bdi", {translate: "no"}, pick(v, "name"))]));
    const unc = sv.uncertainty;
    const figs = h("div", {class: "report-figs", id: "savings-figs"},
      h("div", {class: `rfig ${m.valid ? "ok" : "bad"}`}, h("div", {class: "rfig-label"}, "Model"), h("div", {class: "rfig-val", id: "model-valid"}, m.valid ? "Valid" : "Not valid"),
        h("div", {class: "muted small", translate: "no"}, `\u2066R² ${num(m.r2, 3)} · CV(RMSE) ${num(m.cv_rmse, 1)} % · n ${m.n}\u2069`)),
      h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Adjusted baseline"), h("div", {class: "rfig-val", translate: "no"}, num(sv.predicted, 0)), h("div", {class: "muted small"}, h("span", {}, "metered"), " ", h("span", {translate: "no"}, num(sv.actual, 0)))),
      h("div", {class: `rfig ${sv.savings > 0 ? "ok" : ""}`}, h("div", {class: "rfig-label"}, "Savings"), h("div", {class: "rfig-val", id: "savings-total", translate: "no"}, num(sv.savings, 0)),
        h("div", {class: "muted small", translate: "no"}, `\u2066${pct(sv.savings_pct)}${unc ? ` ± ${num(unc.absolute, 0)} (90 %)` : ""}\u2069`)));
    const notes = [...m.reasons.map((x) => h("li", {class: "err-line"}, x)), ...(m.warnings || []).map((x) => h("li", {class: "muted"}, x)),
      sv.outside ? h("li", {class: "warn-text"}, h("span", {translate: "no"}, String(sv.outside)), " ", h("span", {}, "interval(s) with a variable outside the baseline's range: the model is used beyond what it was fitted on.")) : null].filter(Boolean);
    return h("div", {id: "savings", "data-baseline": b.baseline_id},
      eq,
      h("p", {class: "muted small"}, h("span", {}, "Baseline period"), " ", h("span", {translate: "no"}, `${day(b.from)} → ${day(b.to)}`), " · ", h("span", {}, "balance point"), " ",
        h("span", {translate: "no"}, m.cdd_base !== null && m.cdd_base !== undefined ? `${m.cdd_base} °C` : "—"), b.notes ? [" · ", h("span", {translate: "no"}, b.notes)] : ""),
      figs, notes.length ? h("ul", {class: "small"}, notes) : null,
      cumChart(sv),
      h("div", {class: "toolbar"},
        h("button", {type: "button", class: "btn", id: "workbook", onclick: async () => {
          const res = await fetch(`/api/energy/baselines/${enc(b.baseline_id)}/workbook?from=${sv.from}&to=${sv.to}`, {headers: {"Authorization": `Bearer ${token()}`}});
          if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
          const a = h("a", {href: URL.createObjectURL(await res.blob()), download: `savings-${b.baseline_id}-${sv.from}-${sv.to}.xlsx`}); document.body.append(a); a.click(); a.remove();
        }}, "Engineer's workbook (Excel)"),
        can("engineer") ? h("a", {class: "btn", href: `#energy-baseline-${enc(b.baseline_id)}`}, "Edit the baseline") : null),
      h("details", {}, h("summary", {}, "Interval by interval"), h("div", {class: "table-wrap"}, h("table", {class: "grid compact", id: "savings-table"},
        h("thead", {}, h("tr", {}, [L().t("From"), ...names, L().t("Adjusted baseline"), L().t("Metered"), L().t("Savings"), L().t("Cumulative")].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, sv.intervals.map((r) => h("tr", {class: r.outside && r.outside.length ? "warn" : ""}, h("td", {translate: "no"}, day(r.from)),
          (r.x || []).map((x) => h("td", {class: "num", translate: "no"}, num(x))), h("td", {class: "num", translate: "no"}, num(r.predicted)),
          h("td", {class: "num", translate: "no"}, num(r.energy)), h("td", {class: "num", translate: "no"}, num(r.savings)), h("td", {class: "num", translate: "no"}, num(r.cumulative)))))))));
  }
  function cumChart(sv) {
    const pts = sv.intervals.filter((r) => r.predicted !== null && r.predicted !== undefined);
    const W = 720, H = 200, P = 40, ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "chart"); svg.setAttribute("id", "savings-chart"); svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", `${L().t("Cumulative savings")}: ${num(sv.savings, 0)}`);
    if (!pts.length) return svg;
    const vals = pts.map((r) => r.cumulative), lo = Math.min(0, ...vals), hi = Math.max(0, ...vals), span = hi - lo || 1;
    const x = (i) => P + (W - 2 * P) * (pts.length === 1 ? 0.5 : i / (pts.length - 1)), y = (v) => H - P - (H - 2 * P) * (v - lo) / span;
    const el = (t, a) => { const e = document.createElementNS(ns, t); Object.entries(a).forEach(([k, v]) => e.setAttribute(k, v)); svg.append(e); return e; };
    el("line", {x1: P, x2: W - P, y1: y(0), y2: y(0), stroke: "#C5CED8"});
    el("polyline", {points: vals.map((v, i) => `${x(i)},${y(v)}`).join(" "), fill: "none", stroke: "#1E8449", "stroke-width": 2.5});
    const lab = el("text", {x: W - P, y: y(vals[vals.length - 1]) - 6, "text-anchor": "end", "font-size": 12, fill: "#1D2939"}); lab.textContent = num(vals[vals.length - 1], 0);
    return svg;
  }
  function sourceRows(list, redraw, opts = {}) {
    const d = st.data;
    return h("div", {class: "src-rows"}, list.map((x, i) => h("div", {class: "toolbar small", "data-src": i},
      h("select", {"aria-label": L().t("Source"), onchange: (e) => { Object.keys(x).forEach((k) => delete x[k]); x.kind = e.target.value; redraw(); }},
        Object.keys(KIND_TEXT).map((k) => h("option", {value: k, selected: x.kind === k ? "selected" : null}, KIND_TEXT[k]))),
      x.kind === "meter" ? h("select", {"aria-label": L().t("Meter"), onchange: (e) => { x.meter = e.target.value; }}, h("option", {value: ""}, "—"),
        d.meters.map((m) => h("option", {value: m.meter_id, selected: x.meter === m.meter_id ? "selected" : null}, pick(m, "name")))) : null,
      ["counter", "integral", "hours", "avg", "cdd", "hdd"].includes(x.kind) ? h("input", {class: "mono", placeholder: "tag", value: x.tag || "", "aria-label": L().t("Tag"), oninput: (e) => { x.tag = e.target.value; }}) : null,
      ["counter", "integral"].includes(x.kind) ? [h("span", {}, "×"), h("input", {type: "number", step: "any", value: x.factor ?? 1, style: "width:6em", "aria-label": L().t("Factor"), oninput: (e) => { x.factor = Number(e.target.value); }})] : null,
      ["cdd", "hdd"].includes(x.kind) ? [h("span", {}, "base °C"), h("input", {value: x.base ?? (opts.auto ? "auto" : 18), style: "width:5em", "aria-label": L().t("Base"), oninput: (e) => { x.base = e.target.value === "auto" ? "auto" : Number(e.target.value); }})] : null,
      x.kind === "constant" ? h("input", {type: "number", step: "any", value: x.value ?? "", style: "width:8em", "aria-label": L().t("Value"), oninput: (e) => { x.value = Number(e.target.value); }}) : null,
      x.kind === "asset_count" ? [h("input", {value: x.template || "", placeholder: "template", style: "width:9em", "aria-label": L().t("Template"), oninput: (e) => { x.template = e.target.value; }}),
        h("input", {value: x.attr || "", placeholder: "attribute", style: "width:9em", "aria-label": L().t("Attribute"), oninput: (e) => { x.attr = e.target.value; x.equals = true; }})] : null,
      opts.single ? null : h("button", {type: "button", class: "btn small", onclick: () => { list.splice(i, 1); redraw(); }}, "Remove"))),
      opts.single ? null : h("button", {type: "button", class: "btn small", onclick: () => { list.push({kind: "meter"}); redraw(); }}, "Add"));
  }
  async function baselineForm(root, bid) {
    if (!can("engineer")) { put(root, h("div", {class: "panel"}, h("p", {}, "Only engineers define baselines."))); return; }
    await load();
    if (!st.form || st.form._kind !== "baseline" || st.form._id !== bid) {
      const ov = await api("/api/energy/performance");
      const b = (ov.data?.baselines || []).find((x) => x.baseline_id === bid);
      st.form = b ? {...JSON.parse(JSON.stringify(b)), _kind: "baseline", _id: bid}
        : {_kind: "baseline", _id: bid, baseline_id: "", name: "", interval: "day", energy: [{kind: "meter"}], variables: [], from: "", to: ""};
    }
    const f = st.form, redraw = () => baselineForm(root, bid);
    const txt = (label, key, attrs = {}) => h("label", {class: "field"}, h("span", {}, label), h("input", {...attrs, id: `bl-${key}`, value: f[key] ?? "", oninput: (e) => { f[key] = e.target.value; }}));
    put(root, head("#energy-performance", bid ? `${L().t("Baseline")} ${bid}` : L().t("New baseline")),
      h("form", {class: "panel", id: "baseline-form", onsubmit: async (e) => {
        e.preventDefault();
        const body = {...f}; ["_kind", "_id", "model", "updated", "updated_by"].forEach((k) => delete body[k]);
        const x = await api(`/api/energy/baselines/${enc(bid || body.baseline_id)}`, "PUT", body);
        if (!x.ok) { toast(msg(x), "error"); return; }
        toast(L().t("Baseline fitted and saved.")); st.form = null; st.perf = null; location.hash = "#energy-performance";
      }},
        h("div", {class: "form-grid"}, bid ? null : txt("Baseline id", "baseline_id", {required: true, class: "mono"}), txt("Name", "name", {required: true}), txt("Name in Arabic", "name_ar", {dir: "rtl"}),
          txt("Baseline period from", "from", {type: "date", required: true}), txt("to (not included)", "to", {type: "date", required: true}),
          h("label", {class: "field"}, h("span", {}, "Interval"), h("select", {id: "bl-interval", onchange: (e) => { f.interval = e.target.value; }},
            h("option", {value: "day", selected: f.interval === "day" ? "selected" : null}, L().t("day")), h("option", {value: "month", selected: f.interval === "month" ? "selected" : null}, L().t("month"))))),
        h("h3", {}, "Energy"), sourceRows(f.energy, redraw),
        h("h3", {}, "Relevant variables"),
        h("p", {class: "muted small"}, "What drives the energy: degree days from the outdoor temperature (base \u201cauto\u201d finds the balance point), water pumped, dark hours, occupancy… At most six."),
        f.variables.map((v, i) => h("div", {class: "panel", "data-var": i}, h("div", {class: "toolbar small"},
          h("input", {value: v.name || "", placeholder: L().t("Name"), "aria-label": L().t("Variable name"), oninput: (e) => { v.name = e.target.value; }}),
          h("input", {value: v.unit || "", placeholder: L().t("Unit"), style: "width:6em", "aria-label": L().t("Unit"), oninput: (e) => { v.unit = e.target.value; }}),
          h("button", {type: "button", class: "btn small", onclick: () => { f.variables.splice(i, 1); redraw(); }}, "Remove")),
          sourceRows([v.source], redraw, {single: true, auto: true}))),
        h("button", {type: "button", class: "btn small", id: "bl-add-var", onclick: () => { f.variables.push({name: "", source: {kind: "cdd", tag: "", base: "auto"}}); redraw(); }}, "Add a variable"),
        h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "baseline-save"}, "Fit and save"), h("a", {class: "btn", href: "#energy-performance", onclick: () => { st.form = null; }}, "Cancel"),
          bid ? h("button", {type: "button", class: "btn danger", onclick: async () => {
            if (!confirm(L().t("Delete this baseline?"))) return;
            const x = await api(`/api/energy/baselines/${enc(bid)}`, "DELETE"); if (!x.ok) { toast(msg(x), "error"); return; }
            st.form = null; st.perf = null; location.hash = "#energy-performance";
          }}, "Delete") : null)));
  }
  async function enpiForm(root, eid) {
    if (!can("engineer")) { put(root, h("div", {class: "panel"}, h("p", {}, "Only engineers define indicators."))); return; }
    await load();
    if (!st.form || st.form._kind !== "enpi" || st.form._id !== eid) {
      const ov = await api("/api/energy/performance");
      const e = (ov.data?.enpis || []).find((x) => x.enpi_id === eid);
      st.form = e ? {...JSON.parse(JSON.stringify(e)), _kind: "enpi", _id: eid, per: e.per || [], base: e.base || {from: "", to: ""}}
        : {_kind: "enpi", _id: eid, enpi_id: "", name: "", unit: "", numerator: [{kind: "meter"}], denominator: [{kind: "constant", value: 1}], per: [], scale: 1, decimals: 2, lower_is_better: true, base: {from: "", to: ""}};
    }
    const f = st.form, redraw = () => enpiForm(root, eid);
    const txt = (label, key, attrs = {}) => h("label", {class: "field"}, h("span", {}, label), h("input", {...attrs, id: `enpi-${key}`, value: f[key] ?? "", oninput: (e) => { f[key] = attrs.type === "number" ? Number(e.target.value) : e.target.value; }}));
    put(root, head("#energy-performance", eid ? `${L().t("Indicator")} ${eid}` : L().t("New indicator")),
      h("form", {class: "panel", id: "enpi-form", onsubmit: async (e) => {
        e.preventDefault();
        const body = {...f}; ["_kind", "_id", "updated", "updated_by"].forEach((k) => delete body[k]);
        if (!body.base?.from || !body.base?.to) body.base = null;
        if (body.target_pct === "" || body.target_pct === undefined) body.target_pct = null;
        const x = await api(`/api/energy/enpis/${enc(eid || body.enpi_id)}`, "PUT", body);
        if (!x.ok) { toast(msg(x), "error"); return; }
        toast(L().t("Indicator saved.")); st.form = null; location.hash = "#energy-performance";
      }},
        h("div", {class: "form-grid"}, eid ? null : txt("Indicator id", "enpi_id", {required: true, class: "mono"}), txt("Name", "name", {required: true}), txt("Name in Arabic", "name_ar", {dir: "rtl"}),
          txt("Unit", "unit"), txt("Scale (100 for %)", "scale", {type: "number", step: "any"}), txt("Decimals", "decimals", {type: "number", min: 0, max: 6}),
          txt("Improvement target (%)", "target_pct", {type: "number", step: "any", min: 0}),
          h("label", {class: "field check"}, h("input", {type: "checkbox", checked: f.lower_is_better, onchange: (e) => { f.lower_is_better = e.target.checked; }}), h("span", {}, "Lower is better")),
          h("label", {class: "field"}, h("span", {}, "Base period from"), h("input", {type: "date", value: f.base.from, oninput: (e) => { f.base.from = e.target.value; }})),
          h("label", {class: "field"}, h("span", {}, "to (not included)"), h("input", {type: "date", value: f.base.to, oninput: (e) => { f.base.to = e.target.value; }}))),
        h("h3", {}, "Numerator (added)"), sourceRows(f.numerator, redraw),
        h("h3", {}, "Denominator (added)"), sourceRows(f.denominator, redraw),
        h("h3", {}, "Denominator multiplied by"), sourceRows(f.per, redraw),
        h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "enpi-save"}, "Save"), h("a", {class: "btn", href: "#energy-performance", onclick: () => { st.form = null; }}, "Cancel"),
          eid ? h("button", {type: "button", class: "btn danger", onclick: async () => {
            if (!confirm(L().t("Delete this indicator?"))) return;
            const x = await api(`/api/energy/enpis/${enc(eid)}`, "DELETE"); if (!x.ok) { toast(msg(x), "error"); return; }
            st.form = null; location.hash = "#energy-performance";
          }}, "Delete") : null)));
  }

  // ------------------------------------------------------------------ carbon and ESG (roadmap 3.3)
  const SCOPE_TEXT = {1: "Scope 1", 2: "Scope 2", 3: "Scope 3 (residents)"};
  const CAT_TEXT = {stationary: "Fuel burnt on site", mobile: "Vehicles", fugitive: "Refrigerant leaks", electricity: "Electricity", gas: "Natural gas", other: "Other"};
  const QUALITY_TEXT = {metered: "metered", receipts: "receipts", estimated: "estimated"};
  let co2Shown = 0;   // the newest carbonPage() call; an older one that finishes later must not paint over it
  async function carbonPage(root) {
    const mine = ++co2Shown;
    await load(true);
    const ov = await api("/api/energy/carbon");
    if (!ov.ok) throw new Error(msg(ov));
    const C = ov.data;
    if (!st.co2) { const t = localToday(); st.co2 = {from: `${t.slice(0, 4)}-01-01`, to: t}; }
    const q = st.co2;
    const inv = q.to > q.from && C.sources.length ? await api(`/api/energy/carbon/inventory?from=${q.from}&to=${q.to}&interval=month`) : null;
    if (inv && !inv.ok) throw new Error(msg(inv));
    const I = inv?.data;
    if (mine !== co2Shown) return;
    const period = h("form", {class: "panel report-period", id: "co2-period", onsubmit: (e) => { e.preventDefault(); carbonPage(root); }},
      h("label", {class: "field"}, h("span", {}, "From"), h("input", {type: "date", id: "co2-from", value: q.from, onchange: (e) => { q.from = e.target.value; }})),
      h("label", {class: "field"}, h("span", {}, "to (not included)"), h("input", {type: "date", id: "co2-to", value: q.to, onchange: (e) => { q.to = e.target.value; }})),
      h("button", {type: "submit", class: "btn primary"}, "Show"),
      I ? h("button", {type: "button", class: "btn", id: "co2-worksheet", onclick: async () => {
        const res = await fetch(`/api/energy/carbon/worksheet?from=${q.from}&to=${q.to}`, {headers: {"Authorization": `Bearer ${token()}`}});
        if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
        const a = h("a", {href: URL.createObjectURL(await res.blob()), download: `ghg-inventory-${q.from}-${q.to}.xlsx`}); document.body.append(a); a.click(); a.remove();
      }}, "GHG worksheet (Excel)") : null);
    const t = I?.totals;
    const cards = t ? h("div", {class: "report-figs", id: "co2-totals"},
      [["Scope 1", t.scope1, "co2-s1"], ["Scope 2, location-based", t.scope2_location, "co2-s2l"], ["Scope 2, market-based", t.scope2_market, "co2-s2m"],
        ["Scopes 1 + 2", t.scope12, "co2-s12"], ["Scope 3 (residents)", t.scope3, "co2-s3"]].map(([k, v, id]) =>
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, k), h("div", {class: "rfig-val", id, translate: "no"}, num(v, 1)), h("div", {class: "muted small"}, "t CO₂e"))),
      I.intensity && t.intensity !== null ? h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, pick(I.intensity, "label")), h("div", {class: "rfig-val", translate: "no"}, num(t.intensity, 3)),
        h("div", {class: "muted small"}, "Scopes 1 + 2")) : null) : null;
    const memo = I && I.memo.length ? h("ul", {class: "small", id: "co2-memo"}, I.memo.map((m) => h("li", {}, h("span", {}, "Memo (not subtracted)"), ": ", h("bdi", {translate: "no"}, pick(m, "label")), " ",
      h("span", {translate: "no"}, num(m.co2e_t)), " ", h("span", {}, "t CO₂e")))) : null;
    const table = I ? h("div", {class: "table-wrap"}, h("table", {class: "grid compact", id: "co2-sources"},
      h("thead", {}, h("tr", {}, ["Scope", "Source", "Activity", "Data", "t CO₂e", ""].map((x) => h("th", {scope: "col"}, x)))),
      h("tbody", {}, I.sources.map((x) => {
        const detail = h("tr", {class: "detail", hidden: true}, h("td", {colspan: 6}));
        return [h("tr", {"data-source": x.source_id}, h("td", {}, x.kyoto === false ? L().t("Memo: not a Kyoto gas") : L().t(SCOPE_TEXT[x.scope])), h("th", {scope: "row"}, pick(x, "name"), h("div", {class: "muted small"}, L().t(CAT_TEXT[x.category]))),
          h("td", {class: "num", translate: "no"}, `${num(x.activity)} ${x.unit || ""}`), h("td", {}, L().t(QUALITY_TEXT[x.quality])),
          h("td", {class: "num", translate: "no"}, num(x.co2e_t, 3), x.scope === 2 ? h("div", {class: "muted small"}, h("span", {}, "market"), " ", h("span", {translate: "no"}, num(x.market_co2e_t, 3))) : ""),
          h("td", {class: "actions-cell"}, h("button", {type: "button", class: "btn small", "data-audit": x.source_id, onclick: async () => {
            if (!detail.hidden) { detail.hidden = true; return; }
            const r = await api(`/api/energy/carbon/audit/${enc(x.source_id)}?from=${q.from}&to=${q.to}`);
            if (!r.ok) { toast(msg(r), "error"); return; }
            detail.firstChild.replaceChildren(auditView(r.data)); detail.hidden = false;
          }}, "Audit trail"), can("engineer") ? h("a", {class: "btn small", href: `#energy-ghg-source-${enc(x.source_id)}`}, "Edit") : null)), detail];
      })))) : h("p", {class: "muted"}, C.sources.length ? "Pick a period." : "No emission sources yet.");
    const entrySources = C.sources.filter((x) => x.activity.kind === "entries");
    const e = st.co2e || (st.co2e = {source_id: entrySources[0]?.source_id || "", date: localToday(), quantity: "", document: "", notes: ""});
    const entryForm = can("operator") && entrySources.length ? h("form", {class: "panel", id: "co2-entry", onsubmit: async (ev) => {
      ev.preventDefault();
      const x = await api("/api/energy/carbon/entries", "POST", {...e, quantity: Number(e.quantity)});
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(L().t("Entry saved.")); st.co2e = null; carbonPage(root);
    }}, h("h2", {}, "Type in fuel or refrigerant"),
      h("p", {class: "muted small"}, "From the receipt or the job sheet: litres of fuel bought for the generator or the vehicles, kilograms of refrigerant charged into a unit (a top-up means it leaked)."),
      h("div", {class: "form-grid"},
        h("label", {class: "field"}, h("span", {}, "Source"), h("select", {id: "co2-entry-source", onchange: (ev) => { e.source_id = ev.target.value; }},
          entrySources.map((x) => h("option", {value: x.source_id, selected: x.source_id === e.source_id ? "selected" : null}, pick(x, "name"))))),
        h("label", {class: "field"}, h("span", {}, "Date"), h("input", {type: "date", id: "co2-entry-date", value: e.date, oninput: (ev) => { e.date = ev.target.value; }})),
        h("label", {class: "field"}, h("span", {}, "Quantity (L or kg)"), h("input", {type: "number", step: "any", min: 0, id: "co2-entry-qty", required: true, value: e.quantity, oninput: (ev) => { e.quantity = ev.target.value; }})),
        h("label", {class: "field"}, h("span", {}, "Receipt or job number"), h("input", {id: "co2-entry-doc", value: e.document, oninput: (ev) => { e.document = ev.target.value; }}))),
      h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "co2-entry-save"}, "Save")),
      h("details", {}, h("summary", {}, "Entries"), h("table", {class: "grid compact", id: "co2-entries"}, h("tbody", {}, C.entries.slice(0, 60).map((x) => h("tr", {"data-entry": x.entry_id},
        h("td", {translate: "no"}, day(x.date)), h("td", {}, pick(C.sources.find((y) => y.source_id === x.source_id), "name")), h("td", {class: "num", translate: "no"}, num(x.quantity)),
        h("td", {translate: "no"}, x.document || ""), h("td", {translate: "no"}, x.entered_by),
        h("td", {}, h("button", {type: "button", class: "btn small", onclick: async () => {
          if (!confirm(L().t("Delete this entry?"))) return;
          const r = await api(`/api/energy/carbon/entries/${enc(x.entry_id)}`, "DELETE"); if (!r.ok) { toast(msg(r), "error"); return; } carbonPage(root);
        }}, "Delete")))))))) : null;
    const factors = h("section", {class: "panel", id: "co2-factors"}, h("h2", {}, "Emission factors"),
      h("p", {class: "muted small"}, h("span", {}, "Each factor keeps its versions: a month uses the version in force on its first day, so past months do not change. Global warming potentials:"), " ",
        h("b", {translate: "no"}, `IPCC ${C.settings.gwp}`)),
      h("div", {class: "table-wrap"}, h("table", {class: "grid compact"}, h("thead", {}, h("tr", {}, ["Factor", "From", "Per unit", "Source", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, C.factors.map((f) => h("tr", {"data-factor": `${f.factor_id}@${f.valid_from}`}, h("th", {scope: "row"}, pick(f, "name"), h("div", {class: "muted small mono", translate: "no"}, f.factor_id)),
          h("td", {translate: "no"}, f.valid_from), h("td", {class: "mono small", translate: "no"}, factorText(f)), h("td", {class: "small", translate: "no"}, f.source),
          h("td", {}, can("engineer") ? h("button", {type: "button", class: "btn small", onclick: () => factorDialog(root, {...f, valid_from: localToday()})}, "New version") : null)))))),
      can("engineer") ? h("details", {}, h("summary", {}, "Presets"), h("table", {class: "grid compact", id: "co2-presets"}, h("tbody", {}, C.presets.map((f) => h("tr", {},
        h("td", {}, pick(f, "name")), h("td", {class: "mono small", translate: "no"}, factorText(f)), h("td", {class: "small", translate: "no"}, f.source),
        h("td", {}, h("button", {type: "button", class: "btn small", onclick: () => factorDialog(root, {...f})}, "Use"))))))) : null);
    put(root, head("#energy-carbon", "Greenhouse-gas emissions by the GHG Protocol: Scope 1 (fuel burnt on site, vehicles, refrigerant leaks), Scope 2 (purchased electricity, location-based and market-based) and, apart, the residents' own use. Every figure goes back to its meter readings or receipts and its emission factor."),
      period, I ? h("section", {class: "panel"}, cards, memo,
        C.settings.target ? h("p", {class: "small", id: "co2-target"}, h("span", {}, "Target"), ": ", h("span", {translate: "no"}, `−${C.settings.target.reduction_pct} % (${C.settings.target.base_year} → ${C.settings.target.year})`),
          " ", h("span", {}, "of Scopes 1 + 2")) : null, I.complete ? null : h("p", {class: "warn-text small"}, "Some data is missing for the period."), co2Chart(I)) : null,
      h("section", {class: "panel"}, h("div", {class: "toolbar"}, h("h2", {}, "Sources"), can("engineer") ? h("a", {class: "btn", href: "#energy-ghg-source-", id: "co2-source-new", onclick: () => { st.form = null; }}, "New source") : null), table),
      entryForm, factors);
  }
  function factorText(f) {
    if (f.refrigerant) return `${f.refrigerant}: GWP × kg`;
    if (f.co2e !== undefined && f.co2e !== null) return `${num(f.co2e, 4)} kg CO₂e/${f.unit}`;
    return `${num(f.co2, 4)} kg CO₂ · ${f.ch4} kg CH₄ · ${f.n2o} kg N₂O /${f.unit}`;
  }
  function factorDialog(root, f) {
    const box = h("form", {class: "panel", id: "factor-form", onsubmit: async (e) => {
      e.preventDefault();
      const body = {...f}; ["updated", "updated_by"].forEach((k) => delete body[k]);
      const x = await api("/api/energy/carbon/factors", "PUT", body);
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(L().t("Factor saved.")); carbonPage(root);
    }}, h("h3", {}, "Emission factor"),
      h("div", {class: "form-grid"}, [["Factor id", "factor_id"], ["Valid from", "valid_from", "date"], ["Name", "name"], ["Unit", "unit"],
        ...(f.refrigerant ? [] : f.co2e !== undefined && f.co2e !== null ? [["kg CO₂e per unit", "co2e", "number"]] : [["kg CO₂ per unit", "co2", "number"], ["kg CH₄ per unit", "ch4", "number"], ["kg N₂O per unit", "n2o", "number"]]),
        ["Source", "source"]].map(([label, key, type]) => h("label", {class: "field"}, h("span", {}, label),
          h("input", {type: type || "text", step: type === "number" ? "any" : null, id: `factor-${key}`, value: f[key] ?? "", oninput: (e) => { f[key] = type === "number" ? Number(e.target.value) : e.target.value; }})))),
      h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "factor-save"}, "Save"), h("button", {type: "button", class: "btn", onclick: () => carbonPage(root)}, "Cancel")));
    const sec = $("co2-factors"); sec.prepend(box); box.scrollIntoView({block: "center"});
  }
  function auditView(a) {
    const f = a.factor;
    return h("div", {class: "small", id: `audit-${a.source.source_id}`},
      h("p", {class: "eq", dir: "ltr", translate: "no"}, a.formula),
      h("p", {}, h("b", {}, L().t("Factor")), ": ", h("span", {translate: "no"}, `${f.factor_id} @ ${f.valid_from} — ${factorText(f)} — ${f.source}`), f.derivation ? h("span", {translate: "no"}, ` (${f.derivation})`) : ""),
      h("p", {}, h("b", {}, "GWP"), ": ", h("span", {translate: "no"}, `IPCC ${a.gwp}: CH₄ ${a.gwp_values.CH4}, N₂O ${a.gwp_values.N2O}`)),
      a.entries ? h("table", {class: "grid compact"}, h("tbody", {}, a.entries.map((e) => h("tr", {}, h("td", {translate: "no"}, e.date), h("td", {class: "num", translate: "no"}, num(e.quantity)),
        h("td", {translate: "no"}, e.document || ""), h("td", {translate: "no"}, `${e.entered_by} · ${e.entered.slice(0, 16).replace("T", " ")}`))))) : null,
      a.days ? h("details", {}, h("summary", {}, "Day by day"), h("table", {class: "grid compact"}, h("tbody", {}, a.days.map((d) => h("tr", {}, h("td", {translate: "no"}, d.date), h("td", {class: "num", translate: "no"}, num(d.activity))))))) : null,
      a.changes.length ? h("details", {}, h("summary", {}, "Changes"), h("table", {class: "grid compact"}, h("tbody", {}, a.changes.map((c) => h("tr", {}, h("td", {translate: "no"}, c.ts.slice(0, 16).replace("T", " ")),
        h("td", {translate: "no"}, c.user), h("td", {translate: "no"}, c.action), h("td", {class: "mono", translate: "no"}, c.detail))))))  : null);
  }
  function co2Chart(I) {
    const iv = I.intervals, W = 720, H = 220, P = 36, ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "chart"); svg.setAttribute("id", "co2-chart"); svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", iv.map((x) => `${x.from.slice(0, 7)} ${num(x.scope12, 1)}`).join(", "));
    const max = Math.max(1, ...iv.map((x) => x.scope1 + x.scope2_location)), bw = (W - 2 * P) / Math.max(iv.length, 1);
    const el = (t, a, txt) => { const e = document.createElementNS(ns, t); Object.entries(a).forEach(([k, v]) => e.setAttribute(k, v)); if (txt !== undefined) e.textContent = txt; svg.append(e); return e; };
    el("line", {x1: P, x2: W - P, y1: H - P, y2: H - P, stroke: "#C5CED8"});
    iv.forEach((x, i) => {
      const bwid = Math.min(bw * 0.6, 56), h2 = (H - 2 * P) * x.scope2_location / max, h1 = (H - 2 * P) * x.scope1 / max, xx = P + i * bw + (bw - bwid) / 2;
      el("rect", {x: xx, y: H - P - h2, width: bwid, height: h2, fill: "#1F5FA8"});
      el("rect", {x: xx, y: H - P - h2 - h1, width: bwid, height: h1, fill: "#E67E22"});
      el("text", {x: xx + bwid / 2, y: H - P + 14, "text-anchor": "middle", "font-size": 11, fill: "#5B6B7F"}, monthName(x.from.slice(0, 7)));
    });
    const wrap = h("div", {}, svg, h("p", {class: "small muted"}, h("span", {style: "color:#E67E22"}, "■"), " ", h("span", {}, "Scope 1"), "   ", h("span", {style: "color:#1F5FA8"}, "■"), " ", h("span", {}, "Scope 2, location-based")));
    return wrap;
  }
  async function ghgSourceForm(root, sid) {
    if (!can("engineer")) { put(root, h("div", {class: "panel"}, h("p", {}, "Only engineers define emission sources."))); return; }
    await load();
    const ov = (await api("/api/energy/carbon")).data;
    if (!st.form || st.form._kind !== "ghg" || st.form._id !== sid) {
      const x = ov.sources.find((y) => y.source_id === sid);
      st.form = x ? {...JSON.parse(JSON.stringify(x)), _kind: "ghg", _id: sid} : {_kind: "ghg", _id: sid, source_id: "", name: "", scope: 1, category: "stationary", activity: {kind: "entries"}, factor_id: "", market_factor_id: null, quality: "receipts"};
    }
    const f = st.form, redraw = () => ghgSourceForm(root, sid);
    const ids = [...new Set(ov.factors.map((x) => x.factor_id))];
    const sel = (label, key, opts, conv = (v) => v) => h("label", {class: "field"}, h("span", {}, label), h("select", {id: `ghg-${key}`, onchange: (e) => { f[key] = e.target.value === "" ? null : conv(e.target.value); redraw(); }},
      opts.map(([v, t]) => h("option", {value: v, selected: String(f[key] ?? "") === String(v) ? "selected" : null}, t))));
    const entries = f.activity.kind === "entries";
    put(root, head("#energy-carbon", sid ? `${L().t("Emission source")} ${sid}` : L().t("New emission source")),
      h("form", {class: "panel", id: "ghg-form", onsubmit: async (e) => {
        e.preventDefault();
        const body = {...f}; ["_kind", "_id", "updated", "updated_by"].forEach((k) => delete body[k]);
        const x = await api(`/api/energy/carbon/sources/${enc(sid || body.source_id)}`, "PUT", body);
        if (!x.ok) { toast(msg(x), "error"); return; }
        toast(L().t("Source saved.")); st.form = null; location.hash = "#energy-carbon";
      }},
        h("div", {class: "form-grid"},
          sid ? null : h("label", {class: "field"}, h("span", {}, "Source id"), h("input", {id: "ghg-source_id", class: "mono", required: true, value: f.source_id, oninput: (e) => { f.source_id = e.target.value; }})),
          h("label", {class: "field"}, h("span", {}, "Name"), h("input", {id: "ghg-name", required: true, value: f.name, oninput: (e) => { f.name = e.target.value; }})),
          h("label", {class: "field"}, h("span", {}, "Name in Arabic"), h("input", {id: "ghg-name_ar", dir: "rtl", value: f.name_ar || "", oninput: (e) => { f.name_ar = e.target.value; }})),
          sel("Scope", "scope", [[1, L().t("Scope 1")], [2, L().t("Scope 2")], [3, L().t("Scope 3 (residents)")]], Number),
          sel("Category", "category", Object.entries(CAT_TEXT).map(([k, v]) => [k, L().t(v)])),
          sel("Data", "quality", Object.entries(QUALITY_TEXT).map(([k, v]) => [k, L().t(v)])),
          sel("Emission factor", "factor_id", [["", "—"], ...ids.map((i) => [i, pick(ov.factors.find((x) => x.factor_id === i), "name")])]),
          f.scope === 2 ? sel("Market-based factor (none: the location factor)", "market_factor_id", [["", "—"], ...ids.map((i) => [i, pick(ov.factors.find((x) => x.factor_id === i), "name")])]) : null,
          h("label", {class: "field check"}, h("input", {type: "checkbox", id: "ghg-entries", checked: entries, onchange: (e) => { f.activity = e.target.checked ? {kind: "entries"} : {kind: "meter"}; redraw(); }}),
            h("span", {}, "Typed in (receipts, job sheets)"))),
        entries ? null : [h("h3", {}, "Activity"), sourceRows([f.activity], redraw, {single: true})],
        h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "ghg-save"}, "Save"), h("a", {class: "btn", href: "#energy-carbon", onclick: () => { st.form = null; }}, "Cancel"),
          sid ? h("button", {type: "button", class: "btn danger", onclick: async () => {
            if (!confirm(L().t("Delete this source?"))) return;
            const x = await api(`/api/energy/carbon/sources/${enc(sid)}`, "DELETE"); if (!x.ok) { toast(msg(x), "error"); return; }
            st.form = null; location.hash = "#energy-carbon";
          }}, "Delete") : null)));
  }

  window.OpcareEnergy = {route};
})();
