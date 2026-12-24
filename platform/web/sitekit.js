/* Opcare DAQ – the pilot site kit (roadmap step 8.2) in Site acceptance: Commissioning (the go-live readiness check:
   automatic checks, manual items signed by the engineer, alarm rules tested, Go live) and Gate 8 (a real compound live
   on the pack for 30 days: criteria, week by week, signed by Opcare's admin with the customer's name). */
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
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const enc = encodeURIComponent;
  const day = (ms) => new Date(ms).toLocaleDateString(L().locale);
  const field = (label, input) => h("label", {class: "field"}, h("span", {}, label), input);
  const mark = (ok) => h("span", {class: `chip ${ok ? "ok" : "must"}`}, ok ? "✓" : "✗");

  function seg(on, site) {
    return h("div", {class: "seg", role: "tablist", "aria-label": "Site acceptance view"},
      h("a", {href: "#sat", role: "tab", class: on === "sat" ? "on" : ""}, "Site acceptance test"),
      h("a", {href: site ? `#commissioning-${enc(site)}` : "#commissioning", role: "tab", id: "view-commissioning", class: on === "cm" ? "on" : ""}, "Commissioning"),
      h("a", {href: site ? `#gate8-${enc(site)}` : "#gate8", role: "tab", id: "view-gate8", class: on === "g8" ? "on" : ""}, "Gate 8"));
  }
  window.OpcareSiteKitSeg = seg;

  async function sites() {
    const a = await api("/api/assets");
    return (a.data?.assets || []).filter((x) => x.kind === "site");
  }

  async function route(hash) {
    const root = $("view-sat");
    const m = hash.match(/^#(commissioning|gate8)(?:-(.+))?$/);
    const kind = m[1];
    let site = m[2] ? decodeURIComponent(m[2]) : null;
    const all = await sites();
    if (!site) site = all[0]?.asset_id;
    const pick = h("select", {id: "sk-site", "aria-label": T("Site"), onchange: (e) => { location.hash = `#${kind}-${enc(e.target.value)}`; }},
      all.map((x) => h("option", {value: x.asset_id, selected: x.asset_id === site || undefined}, `${x.name} (${x.asset_id})`)));
    if (!site) { root.replaceChildren(h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Commissioning")), h("div", {class: "actions"}, seg("cm"))), h("p", {class: "muted"}, "No site in the asset model yet: apply an industry pack first (Assets → Industry packs).")); return; }
    return kind === "commissioning" ? commissioning(root, site, pick) : gate8(root, site, pick);
  }

  async function commissioning(root, site, pick) {
    const r = await api(`/api/site-kit/commissioning/${enc(site)}`);
    if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, msg(r))); return; }
    const c = r.data;
    const post = async (body) => { const x = await api(`/api/site-kit/commissioning/${enc(site)}/mark`, "POST", body); if (!x.ok) toast(msg(x), "error"); commissioning(root, site, pick); };
    const tested = new Set(Object.keys(c.tested || {}));
    const untested = (c.checks.find((x) => x.id === "alarms")?.items) || [];
    const live = h("form", {class: "p-form", id: "cm-live-form"}, h("b", {}, "Go live"),
      c.went_live ? h("p", {id: "cm-went-live"}, `${T("Went live on")} ${day(c.went_live.at)} · ${c.went_live.by}${c.went_live.exceptions ? ` · ${T("agreed exceptions")}: ${c.went_live.exceptions}` : ""}`)
        : [h("p", {class: "muted small"}, c.ready ? T("Every check passes: the site can go live. Gate 8's 30 days start today.") : T("Not every check passes. You can still go live with the exceptions agreed with the customer.")),
          c.ready ? null : field("Agreed exceptions", h("textarea", {name: "exceptions", id: "cm-exceptions", rows: 2, dir: "auto"})),
          h("button", {type: "submit", class: "btn primary", id: "cm-go-live", disabled: !can("admin") || undefined}, "Go live")]);
    live.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api(`/api/site-kit/commissioning/${enc(site)}/go-live`, "POST", {exceptions: live.exceptions?.value || ""});
      if (!x.ok) { toast(msg(x), "error"); return; } toast(T("The site is live. Gate 8 has started.")); commissioning(root, site, pick);
    });
    root.replaceChildren(
      h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Commissioning"),
        h("p", {class: "muted"}, "Is the site ready to go live? The platform checks what it can; the engineer signs the rest.")), h("div", {class: "actions"}, pick, seg("cm", site))),
      h("section", {class: "panel"}, h("div", {class: "report-figs"},
        h("div", {class: `rfig ${c.went_live ? "ok" : c.ready ? "" : "bad"}`}, h("div", {class: "rfig-label"}, "Status"),
          h("div", {class: "rfig-val", id: "cm-status"}, c.went_live ? T("Live") : c.ready ? T("Ready to go live") : T("Not ready"))),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Open items"), h("div", {class: "rfig-val"}, c.blockers.length)))),
      h("section", {class: "panel"}, h("h2", {}, "Checked by the platform"),
        h("table", {class: "grid", id: "cm-checks"}, h("tbody", {}, c.checks.map((x) => h("tr", {"data-check": x.id, class: x.passed ? "" : "bad"},
          h("td", {}, mark(x.passed)), h("td", {}, h("b", {}, T(x.name)), x.blocker ? null : h("span", {class: "muted small"}, ` (${T("advice")})`)),
          h("td", {translate: "no", dir: "ltr"}, x.detail, x.items.length ? h("details", {}, h("summary", {}, T("Which")), h("ul", {class: "small"}, x.items.map((i) => h("li", {}, i)))) : null)))))),
      h("section", {class: "panel"}, h("h2", {}, "Signed by the engineer"),
        h("table", {class: "grid", id: "cm-manual"}, h("tbody", {}, c.manual.map((m) => h("tr", {"data-item": m.id},
          h("td", {}, mark(m.done)), h("td", {}, T(m.name)), h("td", {class: "small"}, m.done ? `${m.by} · ${day(m.at)}${m.note ? " — " + m.note : ""}` : ""),
          h("td", {}, can("engineer") ? h("button", {type: "button", class: "btn small", id: `cm-item-${m.id}`, onclick: () => post({item: m.id, done: !m.done})}, m.done ? "Undo" : "Done") : null)))))),
      h("section", {class: "panel"}, h("h2", {}, "Alarm rules"),
        h("p", {class: "muted small"}, T("A rule counts as tested once one of its alarms was raised at the site, or when you mark it tested after a test on the device.")),
        h("table", {class: "grid", id: "cm-rules"}, h("tbody", {}, c.rules.map((rid) => {
          const ok = !untested.includes(rid);
          return h("tr", {"data-rule": rid}, h("td", {}, mark(ok)), h("td", {translate: "no"}, rid),
            h("td", {class: "small"}, tested.has(rid) ? `${T("marked tested by")} ${c.tested[rid].by}` : ok ? T("raised at the site") : ""),
            h("td", {}, can("engineer") && (!ok || tested.has(rid)) ? h("button", {type: "button", class: "btn small", "data-test-rule": rid, onclick: () => post({rule: rid, tested: !tested.has(rid)})}, tested.has(rid) ? "Undo" : "Mark tested") : null));
        })))),
      h("section", {class: "panel"}, live));
  }

  async function gate8(root, site, pick) {
    const r = await api(`/api/site-kit/gate8/${enc(site)}`);
    if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, msg(r))); return; }
    const g = r.data;
    const STATUS = {not_live: "Not live yet", on_track: "On track", at_risk: "At risk", ready: "Ready to sign", passed: "Passed"};
    const sign = h("form", {class: "p-form", id: "g8-sign"}, h("b", {}, "Sign Gate 8"),
      h("div", {class: "p-row"}, field("Name (Opcare)", h("input", {name: "name", required: true})), field("The customer's representative who accepts", h("input", {name: "customer", required: true, dir: "auto"})),
        field("Comment", h("input", {name: "comment", dir: "auto"}))),
      h("button", {type: "submit", class: "btn primary", id: "g8-sign-btn", disabled: (!g.ready || !can("admin")) || undefined}, "Sign"));
    sign.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api(`/api/site-kit/gate8/${enc(site)}/sign`, "POST", {name: sign.name.value, customer: sign.customer.value, comment: sign.comment.value});
      if (!x.ok) { toast(msg(x), "error"); return; } toast(T("Signed.")); gate8(root, site, pick);
    });
    const num = (v, u = "") => v === null || v === undefined ? "—" : `${Number(v).toLocaleString(L().locale)}${u}`;
    root.replaceChildren(...[
      h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Gate 8: live on the pack for 30 days"),
        h("p", {class: "muted"}, "Gate 8 passes when a real compound has run on the industry pack for 30 days: up, used every day, its data complete, its alarms acted on and its maintenance done in the platform.")),
        h("div", {class: "actions"}, pick, seg("g8", site))),
      h("section", {class: "panel"}, h("div", {class: "report-figs"},
        h("div", {class: `rfig ${g.status === "passed" || g.status === "ready" ? "ok" : g.status === "at_risk" ? "bad" : ""}`}, h("div", {class: "rfig-label"}, "Gate 8"),
          h("div", {class: "rfig-val", id: "g8-status", "data-status": g.status}, T(STATUS[g.status]))),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Live since"), h("div", {class: "rfig-val"}, g.went_live ? day(g.went_live.at) : "—")))),
      g.criteria.length ? h("section", {class: "panel"}, h("h2", {}, "Criteria"),
        h("table", {class: "grid", id: "g8-criteria"}, h("tbody", {}, g.criteria.map((c) => h("tr", {"data-criterion": c.id, class: c.passed ? "" : c.on_track === false ? "bad" : ""},
          h("td", {}, mark(c.passed)), h("td", {}, h("b", {}, T(c.name))), h("td", {translate: "no", dir: "ltr"}, c.detail)))))) :
        h("section", {class: "panel"}, h("p", {class: "muted"}, "The site has not gone live: finish Commissioning first."), h("a", {href: `#commissioning-${enc(site)}`, class: "btn"}, "Commissioning")),
      g.weeks.length ? h("section", {class: "panel"}, h("h2", {}, "Week by week"),
        h("table", {class: "grid", id: "g8-weeks"}, h("thead", {}, h("tr", {}, ["Week", "Days", "Uptime", "Days used", "Data", "High alarms", "In 30 min", "Work orders closed"].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, g.weeks.map((w) => h("tr", {}, h("th", {scope: "row"}, w.week), h("td", {}, `${w.from} → ${w.to}`), h("td", {}, num(w.uptime, " %")), h("td", {}, w.days_used),
            h("td", {}, num(w.data, " %")), h("td", {}, w.alarms), h("td", {}, num(w.alarms_in_time, " %")), h("td", {}, w.work_orders)))))) : null,
      h("section", {class: "panel"}, h("h2", {}, "Sign-offs"),
        g.signoffs.length ? h("ul", {id: "g8-signoffs"}, g.signoffs.map((s) => h("li", {}, `${s.name} · ${T("accepted by")} ${s.customer} · ${new Date(s.at).toLocaleString(L().locale)}${s.comment ? " — " + s.comment : ""}`))) : h("p", {class: "muted"}, "Not signed yet."),
        sign)].filter(Boolean));
  }

  window.OpcareSiteKit = {route};
})();
