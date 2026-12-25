/* Opcare DAQ – Gate 9: Phase 9 done (Reports → Phase 9 done). The day's criteria judged from the platform's records, the
   load run and the security review (evidence the server checked), the report in English and Arabic, and the sign-off. */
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
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const field = (label, input) => h("label", {class: "field"}, h("span", {}, T(label)), input);
  let day = "";

  async function download(lang) {
    const q = new URLSearchParams({lang}); if (day) q.set("date", day);
    const res = await fetch(`/api/gate9/report?${q}`, {headers: {"Authorization": `Bearer ${token()}`}});
    if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
    const url = URL.createObjectURL(await res.blob());
    const a = h("a", {href: url, download: `gate9-${day || "last-24h"}-${lang}.pdf`}); document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  async function render(root) {
    const r = await api(`/api/gate9${day ? `?date=${day}` : ""}`);
    if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, msg(r))); return; }
    const g = r.data;
    const pick = h("input", {type: "date", id: "g9-day", value: day});
    pick.addEventListener("change", () => { day = pick.value; render(root); });
    const sign = h("form", {class: "p-form", id: "g9-sign"}, h("b", {}, T("Sign Gate 9")),
      h("div", {class: "p-row"}, field("Name", h("input", {name: "name", required: true})), field("Role", h("input", {name: "title"})), field("Comment", h("input", {name: "comment"}))),
      h("button", {type: "submit", class: "btn primary", id: "g9-sign-btn", disabled: !g.ready}, T("Sign")));
    sign.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api(`/api/gate9/sign${day ? `?date=${day}` : ""}`, "POST", {name: sign.name.value, title: sign.title.value, comment: sign.comment.value});
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(T("Signed.")); render(root);
    });
    const verdict = g.signed ? T("Passed") : g.ready ? T("Ready to sign") : T("Not yet");
    root.replaceChildren(
      h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#reports", class: "small"}, T("Reports")), h("h1", {}, T("Phase 9 done (Gate 9)")),
        h("p", {class: "muted"}, T("Gate 9 passes on a day when the stored keys are sealed, the portfolio is kept up, residents are served and every AI draft is under a person's control, with 300 residents using the app at once and the security review of the new surfaces passed."))),
        h("div", {class: "actions"}, field("The day", pick),
          h("button", {type: "button", class: "btn", id: "g9-pdf-en", onclick: () => download("en")}, T("Report (English)")),
          h("button", {type: "button", class: "btn", id: "g9-pdf-ar", onclick: () => download("ar")}, T("Report (Arabic)")))),
      h("section", {class: "panel"}, h("div", {class: "report-figs", id: "gate9-verdict"},
        h("div", {class: `rfig ${g.signed ? "ok" : g.ready ? "" : "bad"}`}, h("div", {class: "rfig-label"}, "Gate 9"), h("div", {class: "rfig-val", id: "gate9-status"}, verdict)),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, T("The day judged")), h("div", {class: "rfig-val rfig-window", translate: "no"}, `${g.window.from} – ${g.window.to}`)),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, T("Version running")), h("div", {class: "rfig-val", translate: "no"}, g.version)))),
      h("section", {class: "panel"}, h("h2", {}, T("Criteria")),
        h("table", {class: "grid", id: "gate9-criteria"}, h("tbody", {}, g.criteria.map((c) => h("tr", {"data-criterion": c.id, class: c.passed ? "" : "bad"},
          h("td", {}, h("span", {class: `chip ${c.passed ? "ok" : "must"}`}, c.passed ? "✓" : "✗")), h("td", {translate: "no"}, c.step),
          h("td", {}, h("b", {}, ar() ? c.name_ar : c.name)), h("td", {translate: "no", dir: ar() && c.detail_ar ? "rtl" : "ltr"}, ar() && c.detail_ar ? c.detail_ar : c.detail)))))),
      h("section", {class: "panel"}, h("h2", {}, T("Evidence")),
        h("p", {class: "muted"}, T("The load run and the security review are recorded by their tools (an admin's account):")),
        h("pre", {class: "code", translate: "no"},
          "python tools/loadtest/residents_load.py --url <platform> --admin-password-file <file> --setup --gate9\n" +
          "python security/pentest/run.py --url <platform> --password-file <file> --phase9 --gate9"),
        h("p", {class: "muted small"}, T("Run both on a staging copy or the twin: they add throwaway residents and delete them at the end."))),
      h("section", {class: "panel"}, h("h2", {}, T("Sign-offs")),
        g.signoffs.length ? h("ul", {}, g.signoffs.map((s) => h("li", {translate: "no"}, `${s.name}${s.title ? ", " + s.title : ""} · ${new Date(s.at).toLocaleString(L().locale)}${s.comment ? " — " + s.comment : ""}`)))
          : h("p", {class: "muted"}, T("Not signed yet.")),
        sign));
  }

  window.OpcareGate9 = {render};
})();
