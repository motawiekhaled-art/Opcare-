/* Opcare DAQ – Admin → Residents (roadmap step 9.2): the owners' association's side of the residents' app. Residents
   by villa (by hand or from a CSV), invitations by e-mail, notices to the compound, the link to the app, and fees
   (charges to villas, paid through Paymob or Fawry). */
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
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const field = (label, input, hint) => h("label", {class: "field"}, h("span", {}, label), input, hint ? h("small", {class: "muted"}, hint) : null);
  const when = (ms) => ms ? new Date(ms).toLocaleString(L().locale) : "—";
  const enc = encodeURIComponent;

  async function open() {
    const root = $("view-admin");
    const [r, n] = await Promise.all([api("/api/residents"), api("/api/resident-notices")]);
    if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, msg(r))); return; }
    const app = `${location.origin}/resident/`;
    root.replaceChildren(h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#admin", class: "small"}, "Administration"), h("h1", {}, "Residents"),
      h("p", {class: "muted"}, "Residents see their own villa's meters, leak alerts, requests, notices and visitor passes in the residents' app."),
      h("p", {}, T("The app:"), " ", h("a", {href: app, target: "_blank", rel: "noopener", dir: "ltr", id: "res-app-link"}, app)))),
      h("div", {class: "admin-grid"}, residentsPanel(r.data.residents), importPanel(), welcomePanel(r.data.residents), noticesPanel(n.ok ? n.data.notices : []),
        feesPanel(r.data.residents)));
  }

  // ------------------------------------------------------------------ fees: charges to villas, paid by Paymob or Fawry
  function feesPanel(list) {
    const sites = [...new Set(list.map((r) => r.site).filter(Boolean))];
    const st = {site: sites[0] || ""};
    const box = h("div", {id: "fees-body"});
    const site = h("input", {id: "fees-site", dir: "ltr", value: st.site, placeholder: "gc"});
    const load = async () => {
      st.site = site.value.trim();
      if (!st.site) { box.replaceChildren(h("p", {class: "muted"}, T("Type the compound's site id."))); return; }
      const [cfg, ch] = await Promise.all([api(`/api/residents/payment-settings/${enc(st.site)}`), api(`/api/residents/charges?site=${enc(st.site)}`)]);
      if (!cfg.ok) { box.replaceChildren(h("p", {class: "error"}, msg(cfg))); return; }
      const [tf, runs] = await Promise.all([api(`/api/residents/tariffs/${enc(st.site)}`), api(`/api/residents/bills?site=${enc(st.site)}`)]);
      const [rc, fs] = await Promise.all([api(`/api/residents/recurring?site=${enc(st.site)}`), api(`/api/residents/fees-settings/${enc(st.site)}`)]);
      box.replaceChildren(gatewaysForm(cfg.data), issueForm(), recurringPanel(rc.ok ? rc.data.recurring : [], fs.ok ? fs.data : {}), billsPanel(tf.ok ? tf.data : null, runs.ok ? runs.data.runs : []),
        collectionsPanel(), chargesTable(ch.ok ? ch.data : {summary: {}, charges: []}));
    };
    const gatewaysForm = (c) => {
      const pm = c.paymob || {}, fw = c.fawry || {};
      const f = h("form", {class: "p-form", id: "fees-gateways"},
        h("h3", {}, "Paymob (card and wallets)"),
        h("label", {class: "check"}, h("input", {type: "checkbox", name: "pm_on", checked: pm.enabled ? true : undefined}), " ", T("On")),
        h("div", {class: "p-row"}, field("Public key", h("input", {name: "pm_public", dir: "ltr", value: pm.public_key || "", placeholder: "egy_pk_test_…"})),
          field("Secret key (secret name)", h("input", {name: "pm_secret", dir: "ltr", value: pm.secret_key_ref || "", placeholder: "paymob-secret"})),
          field("HMAC secret (secret name)", h("input", {name: "pm_hmac", dir: "ltr", value: pm.hmac_secret_ref || "", placeholder: "paymob-hmac"})),
          field("Integration ids", h("input", {name: "pm_ids", dir: "ltr", value: (pm.integration_ids || []).join(","), placeholder: "4097558,4097559"}))),
        h("p", {class: "muted small"}, T("In the Paymob dashboard, set the transaction processed callback to:"), " ", h("code", {dir: "ltr"}, c.callbacks.paymob)),
        h("h3", {}, "Fawry (pay at Fawry)"),
        h("label", {class: "check"}, h("input", {type: "checkbox", name: "fw_on", checked: fw.enabled ? true : undefined}), " ", T("On")),
        h("div", {class: "p-row"}, field("Merchant code", h("input", {name: "fw_code", dir: "ltr", value: fw.merchant_code || ""})),
          field("Secure key (secret name)", h("input", {name: "fw_key", dir: "ltr", value: fw.secure_key_ref || "", placeholder: "fawry-secure-key"})),
          field("Environment", h("select", {name: "fw_env"}, ["staging", "production"].map((e) => h("option", {value: e, selected: (fw.environment || "staging") === e ? true : undefined}, e)))),
          field("Reference valid for (hours)", h("input", {name: "fw_hours", type: "number", min: 1, max: 720, value: fw.expiry_hours || 72}))),
        h("p", {class: "muted small"}, T("Ask Fawry to send the server notification (v2) to:"), " ", h("code", {dir: "ltr"}, c.callbacks.fawry)),
        c.live_allowed ? null : h("p", {class: "muted small", id: "fees-test-only"}, T("Test mode: this server takes test payments only (Paymob test keys, Fawry staging).")),
        h("button", {type: "submit", class: "btn"}, "Save the gateways"));
      f.addEventListener("submit", async (e) => {
        e.preventDefault();
        const x = await api(`/api/residents/payment-settings/${enc(st.site)}`, "PUT", {
          paymob: {enabled: f.pm_on.checked, public_key: f.pm_public.value.trim(), secret_key_ref: f.pm_secret.value.trim(), hmac_secret_ref: f.pm_hmac.value.trim(), integration_ids: f.pm_ids.value},
          fawry: {enabled: f.fw_on.checked, merchant_code: f.fw_code.value.trim(), secure_key_ref: f.fw_key.value.trim(), environment: f.fw_env.value, expiry_hours: Number(f.fw_hours.value)}});
        x.ok ? toast(T("Saved.")) : toast(msg(x), "error");
      });
      return f;
    };
    const issueForm = () => {
      const f = h("form", {class: "p-form", id: "fees-issue"}, h("h3", {}, "Issue a charge"),
        h("div", {class: "p-row"}, field("Title", h("input", {name: "title", required: true, placeholder: T("Service charge, January")})),
          field("Title in Arabic", h("input", {name: "title_ar", dir: "rtl"})),
          field("Amount (EGP)", h("input", {name: "amount", required: true, inputmode: "decimal", dir: "ltr", placeholder: "1500"})),
          field("Due", h("input", {name: "due", type: "date"}))),
        field("Villas", h("input", {name: "villas", dir: "ltr", placeholder: T("all, or villa ids separated by commas")})),
        h("button", {type: "submit", class: "btn"}, "Issue"));
      f.addEventListener("submit", async (e) => {
        e.preventDefault();
        const v = f.villas.value.trim();
        const x = await api("/api/residents/charges", "POST", {site: st.site, title: f.title.value, title_ar: f.title_ar.value, amount: f.amount.value, due: f.due.value || null,
          villas: !v || v.toLowerCase() === "all" ? "all" : v.split(",").map((y) => y.trim()).filter(Boolean)});
        if (!x.ok) { toast(msg(x), "error"); return; }
        toast(`${T("Issued")}: ${x.data.issued} × ${x.data.amount} EGP`); load();
      });
      return f;
    };
    // utility bills: the tariff, the month's draft from the meters, checks, issue
    const UT = [["electricity", "Electricity", "kWh"], ["water", "Water", "m³"], ["gas", "Gas", "m³"]];
    const bandsText = (b) => (b || []).map((x) => `${x.upto === null ? "*" : x.upto}:${x.price}`).join(", ");
    const billsPanel = (tf, runs) => {
      const wrap = h("div", {id: "bills"}, h("h3", {}, "Utility bills from the meters"));
      if (!tf) return wrap;
      const f = h("form", {class: "p-form", id: "bills-tariff"},
        UT.map(([k, label, unit]) => h("div", {class: "p-row", "data-utility": k},
          h("label", {class: "check"}, h("input", {type: "checkbox", name: `${k}_on`, checked: tf[k]?.enabled ? true : undefined}), " ", T(label)),
          field(`${T("Price bands")} (${unit}:EGP)`, h("input", {name: `${k}_bands`, dir: "ltr", value: bandsText(tf[k]?.bands), placeholder: "50:0.68, 100:0.78, *:1.55"})),
          field("Charged", h("select", {name: `${k}_method`}, h("option", {value: "progressive", selected: tf[k]?.method !== "whole" ? true : undefined}, T("progressively (each band at its price)")),
            h("option", {value: "whole", selected: tf[k]?.method === "whole" ? true : undefined}, T("whole (all at the band's price)")))),
          field("Fixed fee (EGP a month)", h("input", {name: `${k}_fee`, inputmode: "decimal", dir: "ltr", value: tf[k]?.fixed_fee ?? 0})))),
        h("div", {class: "p-row"}, field("Due after (days)", h("input", {name: "due_days", type: "number", min: 1, max: 60, value: tf.due_days || 15})),
          h("label", {class: "check"}, h("input", {type: "checkbox", name: "auto", checked: tf.auto_draft !== false ? true : undefined}), " ", T("Prepare the drafts on the 1st of each month"))),
        h("button", {type: "submit", class: "btn"}, "Save the tariff"));
      f.addEventListener("submit", async (e) => {
        e.preventDefault();
        const body = {due_days: Number(f.due_days.value), auto_draft: f.auto.checked};
        UT.forEach(([k]) => { body[k] = {enabled: f[`${k}_on`].checked, bands: f[`${k}_bands`].value, method: f[`${k}_method`].value, fixed_fee: f[`${k}_fee`].value || 0}; });
        const x = await api(`/api/residents/tariffs/${enc(st.site)}`, "PUT", body);
        x.ok ? toast(T("Saved.")) : toast(msg(x), "error");
      });
      const prev = new Date(); prev.setDate(1); prev.setMonth(prev.getMonth() - 1);
      const month = h("input", {id: "bills-month", type: "month", value: `${prev.getFullYear()}-${String(prev.getMonth() + 1).padStart(2, "0")}`});
      const out = h("div", {id: "bills-run"});
      const show = async (rid) => {
        const r = await api(`/api/residents/bills/${enc(rid)}`);
        if (!r.ok) { toast(msg(r), "error"); return; }
        const run = r.data;
        const edit = async (ln) => {
          const v = prompt(T("The month's use (leave empty to leave this villa out)"), ln.override ?? ln.use ?? ""); if (v === null) return;
          const note = prompt(T("Why? (a meter replaced, a reading taken by hand …)")); if (!note) return;
          const x = await api(`/api/residents/bills/${enc(rid)}/lines`, "PATCH", v.trim() === "" ? {villa: ln.villa, utility: ln.utility, exclude: true, note} : {villa: ln.villa, utility: ln.utility, use: Number(v), note});
          x.ok ? show(rid) : toast(msg(x), "error");
        };
        out.replaceChildren(h("p", {id: "bills-totals"}, `${run.month}${run.to_date ? ` (${T("to date")})` : ""} · ${T(run.state)} · ${run.totals.villas} ${T("villas")} · ${run.totals.amount} EGP · ${run.totals.flagged} ${T("to check")}`),
          h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Villa", "Utility", "Reading", "Use", "Amount", "Check", ""].map((x) => h("th", {scope: "col"}, x)))),
            h("tbody", {}, run.lines.map((ln) => h("tr", {"data-line": `${ln.villa}/${ln.utility}`, class: ln.excluded ? "muted" : ""},
              h("td", {translate: "no"}, ln.villa_name || ln.villa), h("td", {}, T(ln.utility)),
              h("td", {dir: "ltr", class: "small"}, ln.opening !== undefined ? `${ln.opening} → ${ln.closing}` : "—"),
              h("td", {dir: "ltr"}, ln.override !== null && ln.override !== undefined ? `${ln.override} ${ln.unit} ✎` : ln.use !== undefined ? `${ln.use} ${ln.unit}` : "—"),
              h("td", {dir: "ltr"}, `${(ln.amount_pt / 100).toFixed(2)}`),
              h("td", {class: "small"}, ln.flags.length && !ln.excluded && (ln.override === null || ln.override === undefined) ? h("span", {class: "error"}, ln.flags.map(T).join("; ")) : (ln.note || "")),
              h("td", {}, run.state === "draft" ? h("button", {type: "button", class: "btn small", onclick: () => edit(ln)}, "Correct") : null))))),
          run.state === "draft" ? h("div", {class: "actions"},
            h("button", {type: "button", class: "btn primary", id: "bills-issue", onclick: async () => { const x = await api(`/api/residents/bills/${enc(rid)}/issue`, "POST"); x.ok ? (toast(T("Issued")), load()) : toast(msg(x), "error"); }}, "Issue the bills"), " ",
            h("button", {type: "button", class: "btn", onclick: async () => { const x = await api(`/api/residents/bills/${enc(rid)}`, "DELETE"); x.ok ? load() : toast(msg(x), "error"); }}, "Discard the draft")) : null);
      };
      const draft = h("button", {type: "button", class: "btn", id: "bills-draft", onclick: async () => {
        const x = await api("/api/residents/bills", "POST", {site: st.site, month: month.value}); x.ok ? show(x.data.run_id) : toast(msg(x), "error"); }}, "Prepare from the meters");
      wrap.append(f, h("div", {class: "p-row"}, field("Month", month), draft),
        runs.length ? h("ul", {class: "plain", id: "bills-runs"}, runs.map((r) => h("li", {}, h("a", {href: "#residents", onclick: (e) => { e.preventDefault(); show(r.run_id); }}, `${r.month} · ${T(r.state)} · ${r.totals.amount} EGP`)))) : null, out);
      return wrap;
    };
    // recurring charges and reminders
    const recurringPanel = (list, fs) => {
      const f = h("form", {class: "p-form", id: "rc-new"},
        h("div", {class: "p-row"}, field("Title", h("input", {name: "title", required: true, placeholder: T("Service charge")})), field("Title in Arabic", h("input", {name: "title_ar", dir: "rtl"})),
          field("Amount (EGP)", h("input", {name: "amount", required: true, inputmode: "decimal", dir: "ltr"})),
          field("Issued on day", h("input", {name: "day", type: "number", min: 1, max: 28, value: 1})), field("Due after (days)", h("input", {name: "due_days", type: "number", min: 1, max: 60, value: 15}))),
        field("Villas", h("input", {name: "villas", dir: "ltr", placeholder: T("all, or villa ids separated by commas")})),
        h("button", {type: "submit", class: "btn"}, "Add the recurring charge"));
      f.addEventListener("submit", async (e) => {
        e.preventDefault();
        const v = f.villas.value.trim();
        const x = await api("/api/residents/recurring", "POST", {site: st.site, title: f.title.value, title_ar: f.title_ar.value, amount: f.amount.value, day: Number(f.day.value),
          due_days: Number(f.due_days.value), villas: !v || v.toLowerCase() === "all" ? "all" : v.split(",").map((y) => y.trim()).filter(Boolean)});
        x.ok ? (toast(T("Saved.")), load()) : toast(msg(x), "error");
      });
      const rem = h("form", {class: "p-form", id: "fees-reminders"},
        h("label", {class: "check"}, h("input", {type: "checkbox", name: "on", checked: fs.reminders !== false ? true : undefined}), " ", T("Remind residents 3 days before, on the due date and 7 days after")),
        h("label", {class: "check"}, h("input", {type: "checkbox", name: "sms", checked: fs.sms ? true : undefined}), " ", T("Also by SMS (the SMS channel must be set up)")),
        h("button", {type: "submit", class: "btn small"}, "Save"));
      rem.addEventListener("submit", async (e) => { e.preventDefault(); const x = await api(`/api/residents/fees-settings/${enc(st.site)}`, "PUT", {reminders: rem.on.checked, sms: rem.sms.checked}); x.ok ? toast(T("Saved.")) : toast(msg(x), "error"); });
      return h("div", {id: "rc"}, h("h3", {}, "Recurring charges"),
        list.length ? h("table", {class: "grid"}, h("tbody", {}, list.map((r) => h("tr", {"data-recurring": r.recurring_id, class: r.active ? "" : "muted"},
          h("td", {}, r.title), h("td", {dir: "ltr"}, `${(r.amount_pt / 100).toFixed(2)} EGP`), h("td", {}, `${T("day")} ${r.day}`), h("td", {}, r.villas === "all" ? T("all villas") : `${r.villas.length} ${T("villas")}`),
          h("td", {class: "small"}, r.last_month ? `${T("last issued")} ${r.last_month}` : ""),
          h("td", {}, h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/residents/recurring/${enc(r.recurring_id)}`, "PUT", {active: !r.active}); x.ok ? load() : toast(msg(x), "error"); }}, r.active ? "Pause" : "Resume"), " ",
            h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/residents/recurring/${enc(r.recurring_id)}`, "DELETE"); x.ok ? load() : toast(msg(x), "error"); }}, "Remove")))))) : null,
        f, h("h3", {}, "Reminders"), rem);
    };
    // collections: the accountant's view and workbook
    const collectionsPanel = () => {
      const now = new Date();
      const ym = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
      const from = h("input", {type: "month", id: "col-from", value: ym(new Date(now.getFullYear(), now.getMonth() - 11, 1))});
      const to = h("input", {type: "month", id: "col-to", value: ym(now)});
      const out = h("div", {id: "col-out"});
      const q = () => `site=${enc(st.site)}&from=${from.value}&to=${to.value}`;
      const showIt = async () => {
        const r = await api(`/api/residents/collections?${q()}`);
        if (!r.ok) { toast(msg(r), "error"); return; }
        const d = r.data;
        out.replaceChildren(h("p", {id: "col-summary"}, `${T("Issued")}: ${d.issued} · ${T("Paid")}: ${d.paid} · ${T("Collection rate")}: ${d.rate ?? "—"}% · ${T("Outstanding today")}: ${d.outstanding_total} EGP`),
          h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Month", "Issued", "Paid", "Outstanding", "Rate"].map((x) => h("th", {scope: "col"}, x)))),
            h("tbody", {}, d.months.map((m) => h("tr", {}, h("td", {}, m.month), h("td", {dir: "ltr"}, m.issued), h("td", {dir: "ltr"}, m.paid), h("td", {dir: "ltr"}, m.outstanding), h("td", {}, m.rate ?? "—"))))),
          h("p", {class: "small"}, `${T("Days past due")}: ` + Object.entries(d.aging).map(([k, v]) => `${T(k)} ${v}`).join(" · ")),
          d.owing.length ? h("p", {class: "small"}, `${T("Owing most")}: ` + d.owing.slice(0, 10).map((o) => `${o.villa_name || o.villa} ${o.amount}`).join(" · ")) : null);
      };
      const xlsx = async () => {
        const res = await fetch(`/api/residents/collections/xlsx?${q()}`, {headers: {"Authorization": `Bearer ${token()}`}});
        if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
        const url = URL.createObjectURL(await res.blob());
        const a = h("a", {href: url, download: `collections-${st.site}-${from.value}-${to.value}.xlsx`}); document.body.append(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 10000);
      };
      return h("div", {id: "col"}, h("h3", {}, "Collections"), h("div", {class: "p-row"}, field("From", from), field("To", to),
        h("button", {type: "button", class: "btn", id: "col-show", onclick: showIt}, "Show"), h("button", {type: "button", class: "btn", id: "col-xlsx", onclick: xlsx}, "Excel for the accountant")), out);
    };
    const chargesTable = (d) => h("div", {id: "fees-charges"}, h("h3", {}, "Charges"),
      h("p", {id: "fees-summary"}, `${T("Due")}: ${d.summary.due || "0.00"} EGP (${d.summary.due_count || 0}) · ${T("Paid")}: ${d.summary.paid || "0.00"} EGP (${d.summary.paid_count || 0})`),
      d.charges.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Villa", "Title", "Amount", "Due", "State", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, d.charges.slice(0, 500).map((c) => h("tr", {"data-charge": c.charge_id},
          h("td", {translate: "no"}, c.villa_name || c.villa), h("td", {}, c.title), h("td", {dir: "ltr"}, `${c.amount} EGP`), h("td", {}, c.due || "—"),
          h("td", {}, h("span", {class: `chip${c.state === "paid" ? " ok" : ""}`}, T(c.state)), c.state === "paid" ? h("div", {class: "muted small"}, `${c.paid_via} · ${c.paid_ref || ""}`) : null,
            (c.attempts || []).some((a) => a.status === "mismatch") ? h("div", {class: "error small"}, T("A payment did not match the amount: check the gateway.")) : null),
          h("td", {}, c.state === "due" ? [h("button", {type: "button", class: "btn small", onclick: async () => {
            const note = prompt(T("How was it paid? (cash, bank transfer and its reference)")); if (!note) return;
            const x = await api(`/api/residents/charges/${enc(c.charge_id)}`, "PATCH", {action: "paid", note}); x.ok ? load() : toast(msg(x), "error"); }}, "Record a payment"), " ",
            h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/residents/charges/${enc(c.charge_id)}`, "PATCH", {action: "cancel"}); x.ok ? load() : toast(msg(x), "error"); }}, "Cancel")] : null))))) : h("p", {class: "muted"}, "No charges yet."));
    setTimeout(load, 0);
    return h("section", {class: "panel", id: "res-fees"}, h("h2", {}, "Fees and payments"),
      h("p", {class: "muted small"}, T("Charges to villas, paid by residents in the app by card or wallet (Paymob) or at Fawry. A charge is marked paid only when the gateway's signed callback says so.")),
      h("div", {class: "p-row"}, field("Site id", site), h("button", {type: "button", class: "btn", id: "fees-load", onclick: load}, "Show")), box);
  }

  function residentsPanel(list) {
    const f = h("form", {class: "p-form", id: "res-new"}, h("div", {class: "p-row"},
      field("Villa (asset id)", h("input", {name: "villa", required: true, dir: "ltr", placeholder: "gc-villa-a001"})),
      field("Name", h("input", {name: "name", required: true, dir: "auto"}))),
      h("div", {class: "p-row"}, field("Phone", h("input", {name: "phone", type: "tel", dir: "ltr", placeholder: "+201001234567"})),
        field("E-mail", h("input", {name: "email", type: "email", dir: "ltr"})),
        field("Language", h("select", {name: "language"}, h("option", {value: "ar"}, "العربية"), h("option", {value: "en"}, "English")))),
      h("button", {type: "submit", class: "btn"}, "Add the resident"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/residents", "POST", {villa: f.villa.value.trim(), name: f.name.value, phone: f.phone.value, email: f.email.value, language: f.language.value});
      x.ok ? (toast(T("Saved.")), open()) : toast(msg(x), "error");
    });
    return h("section", {class: "panel", id: "res-list"}, h("h2", {}, "Residents"),
      list.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Villa", "Name", "Phone", "E-mail", "Last seen", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, list.map((r) => h("tr", {"data-resident": r.resident_id, class: r.active ? "" : "muted"},
          h("td", {translate: "no"}, r.villa_name || r.villa), h("td", {}, r.name, r.active ? null : h("span", {class: "chip"}, T("inactive"))),
          h("td", {dir: "ltr"}, r.phone || "—"), h("td", {dir: "ltr"}, r.email || "—", r.email && !r.password_set ? h("div", {class: "muted small"}, r.invited ? `${T("invited")} ${when(r.invited)}` : T("not invited yet")) : null),
          h("td", {class: "small"}, when(r.last_seen)),
          h("td", {}, r.email ? h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/residents/${enc(r.resident_id)}/invite`, "POST"); x.ok ? toast(T("Invitation sent.")) : toast(msg(x), "error"); open(); }}, "Invite") : null, " ",
            h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/residents/${enc(r.resident_id)}`, "PUT", {active: !r.active}); x.ok ? open() : toast(msg(x), "error"); }}, r.active ? "Deactivate" : "Activate")))))) : h("p", {class: "muted"}, "No resident yet."),
      f);
  }

  function welcomePanel(list) {
    // the residents' welcome letter: one page, English or Arabic, with the app's address and its QR code
    const sites = [...new Set(list.map((r) => r.site).filter(Boolean))];
    const site = h("input", {name: "site", dir: "ltr", value: sites[0] || "", placeholder: "gc", id: "res-welcome-site"});
    const contact = h("input", {name: "contact", dir: "auto", id: "res-welcome-contact", placeholder: T("Management office: phone, hours")});
    const get = async (lang) => {
      const q = new URLSearchParams({site: site.value.trim(), lang, contact: contact.value});
      const res = await fetch(`/api/residents/welcome?${q}`, {headers: {"Authorization": `Bearer ${token()}`}});
      if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
      const url = URL.createObjectURL(await res.blob());
      const a = h("a", {href: url, download: `residents-welcome-${site.value.trim() || "site"}-${lang}.pdf`}); document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    };
    return h("section", {class: "panel", id: "res-welcome-panel"}, h("h2", {}, "Welcome letter"),
      h("p", {class: "muted small"}, T("One page for the owners' association to print and hand out: the app's address with its QR code, how to sign in and install it, what it does. It uses the platform's public address when one is set (Notifications → Channels).")),
      h("div", {class: "p-row"}, field("Site id", site), field("Help line on the letter", contact)),
      h("div", {class: "actions"}, h("button", {type: "button", class: "btn", id: "res-welcome-en", onclick: () => get("en")}, "Letter (English)"),
        h("button", {type: "button", class: "btn", id: "res-welcome-ar", onclick: () => get("ar")}, "Letter (Arabic)")));
  }

  function importPanel() {
    const f = h("form", {class: "p-form", id: "res-import"}, h("input", {type: "file", name: "file", accept: ".csv,text/csv"}), h("button", {type: "submit", class: "btn"}, "Import"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const file = f.file.files[0]; if (!file) { toast(T("Choose the file."), "error"); return; }
      const x = await api("/api/residents/import", "POST", {csv: await file.text()});
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(`${T("Saved")}: ${x.data.saved}${x.data.failed.length ? ` · ${T("failed")}: ${x.data.failed.map((y) => `${y.line} (${y.why})`).join("; ").slice(0, 300)}` : ""}`, x.data.failed.length ? "error" : "ok");
      open();
    });
    return h("section", {class: "panel", id: "res-import-panel"}, h("h2", {}, "Import from a file"),
      h("p", {class: "muted small"}, T("A CSV with the columns villa,name,phone,email,language. A known phone or e-mail updates that resident.")), f);
  }

  function noticesPanel(list) {
    const f = h("form", {class: "p-form", id: "res-notice"}, h("div", {class: "p-row"}, field("Compound (site id)", h("input", {name: "site", required: true, dir: "ltr"})),
      field("Title", h("input", {name: "title", required: true})), field("Title in Arabic", h("input", {name: "title_ar", dir: "rtl"}))),
      field("Text", h("textarea", {name: "text", rows: 3})), field("Text in Arabic", h("textarea", {name: "text_ar", rows: 3, dir: "rtl"})),
      h("button", {type: "submit", class: "btn"}, "Send the notice"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/resident-notices", "POST", {site: f.site.value.trim(), title: f.title.value, title_ar: f.title_ar.value, text: f.text.value, text_ar: f.text_ar.value});
      x.ok ? (toast(T("Sent.")), open()) : toast(msg(x), "error");
    });
    return h("section", {class: "panel", id: "res-notices"}, h("h2", {}, "Notices to residents"),
      list.length ? h("table", {class: "grid"}, h("tbody", {}, list.map((n) => h("tr", {"data-notice": n.notice_id}, h("td", {translate: "no"}, n.site), h("td", {}, n.title, n.title_ar ? h("div", {dir: "rtl"}, n.title_ar) : null),
        h("td", {class: "small"}, when(n.at)), h("td", {}, h("button", {type: "button", class: "btn small", onclick: async () => { const x = await api(`/api/resident-notices/${enc(n.notice_id)}`, "DELETE"); x.ok ? open() : toast(msg(x), "error"); }}, "Remove")))))) : null,
      f);
  }

  window.OpcareResidents = {open};
})();
