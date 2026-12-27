/* Opcare DAQ – Board: the owners' association board's view of its compound, month by month: collections, budget
   against actual, utility losses, residents' requests against the service level, and the monthly board pack (PDF,
   English or Arabic). Admins of the site also set the budget, the supply meters and the service level, and record
   the association's expenses. */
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
  const L = () => window.OpcareI18n || {t: (s) => s, lang: "en"};
  const T = (s) => L().t(s);
  const ar = () => L().lang === "ar";
  const nm = (x, k = "name") => (ar() && x[`${k}_ar`]) || x[k] || "";
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  const toast = (m, kind) => { const t = $("toast"); if (!t) return; t.textContent = m; t.className = `toast ${kind || ""}`; t.hidden = false; setTimeout(() => { t.hidden = true; }, 4000); };
  const money = (v) => (v === null || v === undefined ? "—" : v < 0 ? `(${Math.abs(v).toLocaleString(undefined, {maximumFractionDigits: 0})})` : Number(v).toLocaleString(undefined, {maximumFractionDigits: 0}));
  const pct = (v) => (v === null || v === undefined ? "—" : `${v}%`);
  const ym = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  const st = {site: null, month: null};
  let shown = 0;     // the newest route() call; an older one that finishes later must not paint over it

  async function download(path, name) {
    const res = await fetch(path, {headers: {"Authorization": `Bearer ${token()}`}});
    if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
    const url = URL.createObjectURL(await res.blob());
    const a = h("a", {href: url, download: name}); document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  async function sites() {
    const r = await api("/api/assets");
    const all = (r.data?.assets || r.data || []);
    return (Array.isArray(all) ? all : []).filter((a) => !a.parent_id).map((a) => ({id: a.asset_id, name: nm(a)}));     // the compounds: the tree's roots
  }

  async function route() {
    const root = $("view-board"), mine = ++shown;
    const me = (await api("/api/me")).data || {};
    const list = await sites();
    if (mine !== shown) return;
    if (!st.site) st.site = list[0]?.id || "";
    if (!st.month) { const d = new Date(); d.setDate(1); d.setMonth(d.getMonth() - 1); st.month = ym(d); }
    const siteSel = h("select", {id: "board-site", onchange: (e) => { if (e.target.value === st.site) return; st.site = e.target.value; route(); }}, list.map((x) => h("option", {value: x.id, selected: x.id === st.site ? true : undefined}, x.name || x.id)));
    const month = h("input", {type: "month", id: "board-month", value: st.month, onchange: (e) => { if (!e.target.value || e.target.value === st.month) return; st.month = e.target.value; route(); }});
    const head = h("div", {class: "p-row"}, h("label", {class: "field"}, h("span", {}, T("Compound")), siteSel), h("label", {class: "field"}, h("span", {}, T("Month")), month),
      h("button", {type: "button", class: "btn", id: "board-pack-en", onclick: () => download(`/api/board/${encodeURIComponent(st.site)}/pack?month=${st.month}&lang=en`, `board-pack-${st.site}-${st.month}-en.pdf`)}, "Board pack (English)"),
      h("button", {type: "button", class: "btn", id: "board-pack-ar", onclick: () => download(`/api/board/${encodeURIComponent(st.site)}/pack?month=${st.month}&lang=ar`, `board-pack-${st.site}-${st.month}-ar.pdf`)}, "Board pack (Arabic)"));
    if (!st.site) { root.replaceChildren(h("h1", {}, "Board"), h("p", {class: "muted"}, "No compound on this server yet.")); return; }
    const r = await api(`/api/board/${encodeURIComponent(st.site)}?month=${st.month}`);
    if (mine !== shown) return;
    if (!r.ok) { root.replaceChildren(h("h1", {}, "Board"), head, h("p", {class: "error"}, msg(r))); return; }
    const d = r.data, c = d.collections, t = d.totals, rq = d.requests;
    const tile = (label, value, id) => h("div", {class: "kpi", id}, h("div", {class: "muted small"}, T(label)), h("div", {class: "big"}, value));
    const kpis = h("div", {class: "kpis", id: "board-kpis"},
      tile("Collected this month", pct(c.month_rate), "kpi-rate"), tile("Collected this year", pct(c.ytd_rate), "kpi-ytd"),
      tile("Owed today", `${money(Number(c.outstanding))} EGP`, "kpi-owed"), tile("Net this year", `${money(t.net_ytd)} EGP`, "kpi-net"),
      tile("Requests within service level", pct(rq.within_sla_pct), "kpi-sla"));
    const budget = h("section", {class: "panel", id: "board-budget"}, h("h2", {}, "Budget against actual (EGP)"),
      d.budget.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Category", "Budget, month", "Actual, month", "Budget, year to date", "Actual, year to date", "Better (+) / worse (−)"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, d.budget.map((b) => h("tr", {"data-cat": b.category}, h("td", {}, `${nm(b)} · ${T(b.kind === "income" ? "Income" : "Expense")}`),
          h("td", {class: "num"}, money(b.budget)), h("td", {class: "num"}, money(b.actual)), h("td", {class: "num"}, money(b.budget_ytd)), h("td", {class: "num"}, money(b.actual_ytd)),
          h("td", {class: `num ${b.variance_ytd < 0 ? "bad" : "good"}`}, money(b.variance_ytd)))),
          h("tr", {class: "total"}, h("td", {}, T("Net (income − expenses)")), h("td", {class: "num"}, money(t.income_budget - t.expense_budget)), h("td", {class: "num"}, money(t.income_actual - t.expense_actual)),
            h("td", {class: "num"}, money(t.net_budget_ytd)), h("td", {class: "num"}, money(t.net_ytd)), h("td", {class: "num"}, money(t.net_ytd - t.net_budget_ytd)))))
        : h("p", {class: "muted"}, "No budget or actuals for this year yet."));
    const aging = h("section", {class: "panel", id: "board-collections"}, h("h2", {}, "Collections"),
      h("p", {}, `${T("Issued this month")}: ${money(Number(c.month_issued))} EGP · ${T("Paid")}: ${money(Number(c.month_paid))} EGP · ${T("Owed today")}: ${money(Number(c.outstanding))} EGP (${c.owing_villas} ${T("villas")})`),
      h("p", {class: "small"}, `${T("Days past due")}: ` + Object.entries(c.aging).map(([k, v]) => `${T(k)} ${money(Number(v))}`).join(" · ")));
    const losses = h("section", {class: "panel", id: "board-losses"}, h("h2", {}, "Utility losses"),
      d.losses.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Utility", "Bought", "Billed to villas", "Difference", "Loss"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, d.losses.map((x) => h("tr", {"data-utility": x.utility}, h("td", {}, T(x.utility)), h("td", {class: "num"}, `${money(x.bought)} ${x.unit}`),
          h("td", {class: "num"}, x.billed === null ? "—" : `${money(x.billed)} ${x.unit}`), h("td", {class: "num"}, x.loss === null ? "—" : `${money(x.loss)} ${x.unit}`), h("td", {class: "num"}, pct(x.loss_pct))))))
        : h("p", {class: "muted"}, T("Set the supply meters below and enter the utility's bills under Energy; the month's utility bills to the villas must be issued.")));
    const requests = h("section", {class: "panel", id: "board-requests"}, h("h2", {}, "Residents' requests"),
      h("p", {}, `${T("Received")}: ${rq.received} · ${T("Done")}: ${rq.done} · ${T("Median time to close")}: ${rq.median_hours ?? "—"} h · ${T("Within the service level")} (${rq.sla_hours} h): ${pct(rq.within_sla_pct)} · ${T("Open past it now")}: ${rq.open_past_sla}`),
      rq.oldest_open.length ? h("ul", {class: "plain"}, rq.oldest_open.map((w) => h("li", {}, `#${w.wo_id} ${w.title} · ${w.villa} · ${w.days} ${T("days")}`))) : null);
    const canEdit = me.role === "admin" || (me.roles || []).some((x) => x.role === "admin" && (x.asset === "*" || x.asset === st.site));
    const admin = canEdit ? await adminPanels(d.year) : null;
    if (mine !== shown) return;
    root.replaceChildren(h("h1", {}, "Board"), head, kpis, budget, aging, losses, requests, admin);
  }

  const CATS = [["service", "Service charges and fees"], ["utilities", "Utility bills to villas"], ["electricity", "Electricity bought"], ["water", "Water bought"], ["gas", "Gas bought"],
    ["maintenance", "Maintenance and repairs"], ["security", "Security"], ["cleaning", "Cleaning and landscaping"], ["staff", "Staff and administration"], ["other", "Other"]];

  async function adminPanels(year) {
    const site = encodeURIComponent(st.site);
    const [s, b, ex] = await Promise.all([api(`/api/board/${site}/settings`), api(`/api/board/${site}/budget/${year}`), api(`/api/board/${site}/expenses`)]);
    const sf = h("form", {class: "p-form", id: "board-settings"},
      h("div", {class: "p-row"}, h("label", {class: "field"}, h("span", {}, T("Service level for residents' requests (hours)")), h("input", {name: "sla", type: "number", min: 1, max: 720, value: s.data?.sla_hours ?? 72})),
        ["electricity", "water", "gas"].map((u) => h("label", {class: "field"}, h("span", {}, `${T("Supply meters")}: ${T(u)}`), h("input", {name: `m_${u}`, dir: "ltr", value: (s.data?.supply_meters?.[u] || []).join(", "), placeholder: "meter ids"})))),
      h("button", {type: "submit", class: "btn"}, "Save"));
    sf.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api(`/api/board/${site}/settings`, "PUT", {sla_hours: Number(sf.sla.value), supply_meters: {electricity: sf.m_electricity.value, water: sf.m_water.value, gas: sf.m_gas.value}});
      x.ok ? (toast(T("Saved.")), route()) : toast(msg(x), "error");
    });
    const lines = b.data?.lines || {};
    const bf = h("form", {class: "p-form", id: "board-budget-form"}, h("p", {class: "muted small"}, T("Yearly amounts in EGP, spread evenly over the months (the API also takes 12 monthly amounts).")),
      h("div", {class: "p-row"}, CATS.map(([k, label]) => h("label", {class: "field"}, h("span", {}, T(label)), h("input", {name: k, inputmode: "decimal", dir: "ltr", value: Math.round((lines[k] || []).reduce((a, x) => a + x, 0)) || ""})))),
      h("button", {type: "submit", class: "btn"}, `${T("Save the budget for")} ${year}`));
    bf.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = {lines: {}};
      CATS.forEach(([k]) => { if (bf[k].value !== "") body.lines[k] = Number(bf[k].value); });
      const x = await api(`/api/board/${site}/budget/${year}`, "PUT", body);
      x.ok ? (toast(T("Saved.")), route()) : toast(msg(x), "error");
    });
    const ef = h("form", {class: "p-form", id: "board-expense"},
      h("div", {class: "p-row"}, h("label", {class: "field"}, h("span", {}, T("Category")), h("select", {name: "category"}, CATS.filter(([k]) => !["service", "utilities", "electricity", "water", "gas"].includes(k)).map(([k, label]) => h("option", {value: k}, T(label))))),
        h("label", {class: "field"}, h("span", {}, T("Date")), h("input", {name: "date", type: "date", required: true})),
        h("label", {class: "field"}, h("span", {}, T("Amount (EGP)")), h("input", {name: "amount", inputmode: "decimal", dir: "ltr", required: true})),
        h("label", {class: "field"}, h("span", {}, T("Note")), h("input", {name: "note"})), h("label", {class: "field"}, h("span", {}, T("Document")), h("input", {name: "document", dir: "ltr"}))),
      h("button", {type: "submit", class: "btn"}, "Add the expense"));
    ef.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api(`/api/board/${site}/expenses`, "POST", {category: ef.category.value, date: ef.date.value, amount: ef.amount.value, note: ef.note.value, document: ef.document.value});
      x.ok ? (toast(T("Saved.")), route()) : toast(msg(x), "error");
    });
    const rows = (ex.data?.expenses || []).slice(0, 30);
    return h("section", {class: "panel", id: "board-admin"}, h("h2", {}, "Settings, budget and expenses"), sf, h("h3", {}, "Budget"), bf, h("h3", {}, "Expenses"), ef,
      rows.length ? h("table", {class: "grid", id: "board-expenses"}, h("tbody", {}, rows.map((x) => h("tr", {"data-expense": x.expense_id}, h("td", {}, x.date), h("td", {}, T((CATS.find(([k]) => k === x.category) || [0, x.category])[1])),
        h("td", {class: "num"}, money(x.amount_pt / 100)), h("td", {}, x.note || ""), h("td", {}, x.document || ""),
        h("td", {}, h("button", {type: "button", class: "btn small", onclick: async () => { const y = await api(`/api/board/expenses/${encodeURIComponent(x.expense_id)}`, "DELETE"); y.ok ? route() : toast(msg(y), "error"); }}, "Remove")))))) : null);
  }

  window.OpcareBoard = {route};
})();
