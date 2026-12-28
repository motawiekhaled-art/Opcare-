/* Opcare DAQ – Drafts (roadmap step 9.3, AI operations): drafts made from the site's data, by rules and, when a model is
   set up, rewritten by it; a person reads each, may edit it, and approves or rejects it. Approving acknowledges a
   burst's alarms, writes the handover to the logbook or opens a work order. Nothing is written to equipment. */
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
  const when = (iso) => iso ? new Date(iso).toLocaleString(L().locale) : "—";
  const KIND = {triage: "Alarm burst", handover: "Shift handover", work_order: "Work order", schedule: "Energy and pump schedule"};
  const STATE = {draft: "To approve", approved: "Approved", rejected: "Rejected"};
  let filter = "draft";

  async function route() {
    const root = $("view-drafts");
    const [r, me, prod] = await Promise.all([api(`/api/aiops/drafts${filter === "all" ? "" : `?status=${filter}`}`), api("/api/me"), api("/api/production")]);
    if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, msg(r))); return; }
    const role = me.data?.role || "viewer";
    const rank = {viewer: 1, operator: 2, engineer: 3, admin: 4}[role] || 1;
    const areas = (prod.ok && prod.data?.areas_all) || [];
    const s = r.data.settings;
    const area = h("select", {id: "dr-area"}, h("option", {value: ""}, T("No logbook area")), areas.map((a) => h("option", {value: a.area_id}, (ar() && a.name_ar) || a.name)));
    async function make(kind, extra = {}) {
      const x = await api("/api/aiops/drafts", "POST", {kind, ...extra});
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(T("Draft made: read it and approve or reject it."));
      filter = "draft"; await route();
    }
    const head = h("div", {class: "page-head"}, h("div", {}, h("h1", {}, T("Drafts")),
        h("p", {class: "muted"}, T("Drafts made from the site's data. Nothing is done until a person approves; nothing is written to equipment.")),
        h("p", {class: "muted keep", id: "dr-model"}, s.model_ready ? `${T("Rewritten by")} ${s.model}${s.polish ? "" : ` (${T("off")})`}` : T("No language model: the drafts are written by rules."))),
      rank >= 2 ? h("div", {class: "actions"},
        h("button", {type: "button", class: "btn", id: "dr-triage", onclick: () => make("triage")}, T("Triage the alarm burst")),
        area,
        h("button", {type: "button", class: "btn", id: "dr-handover", onclick: () => make("handover", {area: area.value || null})}, T("Draft the shift handover")),
        rank >= 3 ? h("button", {type: "button", class: "btn", id: "dr-schedule", onclick: () => make("schedule")}, T("Suggest an energy and pump schedule")) : null) : null);
    const tabs = h("div", {class: "chips", role: "tablist"}, ["draft", "approved", "rejected", "all"].map((k) =>
      h("button", {type: "button", class: `chip-tab${filter === k ? " on" : ""}`, "data-filter": k, onclick: async () => { filter = k; await route(); }}, T(STATE[k] || "All"))));
    const list = r.data.drafts.length ? r.data.drafts.map((d) => card(d, rank, areas)) : [h("p", {class: "muted", id: "dr-none"}, T("No drafts here."))];
    const parts = [head, tabs, h("div", {class: "drafts", id: "dr-list"}, list)];
    if (rank >= 4) parts.push(settingsPanel(s));
    root.replaceChildren(...parts);
  }

  function card(d, rank, areas) {
    const text = h("textarea", {class: "draft-text", rows: Math.min(18, (ar() ? d.text_ar : d.text).split("\n").length + 1), dir: ar() ? "rtl" : "ltr",
      readonly: d.status !== "draft" || rank < 2 ? true : undefined}, ar() ? d.text_ar : d.text);
    const acts = [];
    if (d.status === "draft" && rank >= 2) {
      const ack = d.kind === "triage" ? h("input", {type: "checkbox", id: `ack-${d.draft_id}`, checked: true}) : null;
      const who = d.kind === "work_order" || d.kind === "schedule" ? h("input", {type: "text", placeholder: T("Assign to (user)"), class: "dr-assignee"}) : null;
      const can = d.kind !== "schedule" || rank >= 3;
      acts.push(ack ? h("label", {class: "inline"}, ack, " ", T("Acknowledge the burst's alarms")) : null, who,
        h("button", {type: "button", class: "btn primary", "data-approve": d.draft_id, disabled: can ? undefined : true, title: can ? undefined : T("An engineer approves schedules"), onclick: async () => {
          const body = {};
          if (ack) body.ack = ack.checked;
          if (who && who.value.trim()) body.assignee = who.value.trim();
          const orig = ar() ? d.text_ar : d.text;
          if (text.value.trim() && text.value !== orig) {
            const e = await api(`/api/aiops/drafts/${d.draft_id}`, "PATCH", ar() ? {text_ar: text.value} : {text: text.value});
            if (!e.ok) { toast(msg(e), "error"); return; }
          }
          const x = await api(`/api/aiops/drafts/${d.draft_id}/approve`, "POST", body);
          if (!x.ok) { toast(msg(x), "error"); return; }
          toast(done(x.data)); await route();
        }}, T("Approve")),
        h("button", {type: "button", class: "btn", "data-reject": d.draft_id, onclick: async () => {
          const reason = prompt(T("Why is it rejected? (optional)")) || "";
          const x = await api(`/api/aiops/drafts/${d.draft_id}/reject`, "POST", {reason});
          if (!x.ok) { toast(msg(x), "error"); return; }
          await route();
        }}, T("Reject")));
    }
    const meta = [T(KIND[d.kind]), when(d.created), d.created_by === "ai-operations" ? T("made by itself") : d.created_by,
      d.model ? `${T("rewritten by")} ${d.model}` : T("rule text"), d.decided_by ? `${T(STATE[d.status])}: ${d.decided_by}, ${when(d.decided)}` : null].filter(Boolean).join(" · ");
    return h("article", {class: `card draft draft-${d.status}`, "data-draft": d.draft_id, "data-kind": d.kind},
      h("h3", {}, (ar() && d.title_ar) || d.title), h("p", {class: "muted small"}, meta),
      d.model_note ? h("p", {class: "muted small warn"}, d.model_note) : null,
      text, d.result ? h("p", {class: "small"}, done(d)) : null, acts.length ? h("div", {class: "actions"}, acts) : null);
  }

  function done(d) {
    const r = d.result || {};
    if (d.status === "rejected") return `${T("Rejected")}${r.reason ? `: ${r.reason}` : ""}`;
    if (r.work_order) return `${T("Work order opened")} #${r.work_order}`;
    if (r.logbook) return `${T("Written to the logbook of")} ${r.area}`;
    if (r.acknowledged !== undefined) return `${T("Approved")}; ${r.acknowledged} ${T("alarms acknowledged")}`;
    return T("Approved");
  }

  function settingsPanel(s) {
    const polish = h("input", {type: "checkbox", id: "dr-polish", checked: s.polish ? true : undefined});
    const auto = h("input", {type: "checkbox", id: "dr-auto", checked: s.auto ? true : undefined});
    return h("section", {class: "card"}, h("h2", {}, T("Settings")),
      h("label", {class: "inline block"}, auto, " ", T("Make drafts by themselves (alarm bursts; high alarms standing 30 minutes)")),
      h("label", {class: "inline block"}, polish, " ", T("Let the language model rewrite the drafts (its numbers are checked against the facts)")),
      h("p", {class: "muted small"}, T("The model and its fallback (the cloud, or the site's own server) are set in the assistant's settings.")),
      h("button", {type: "button", class: "btn", id: "dr-save", onclick: async () => {
        const x = await api("/api/aiops/settings", "PUT", {polish: polish.checked, auto: auto.checked});
        toast(x.ok ? T("Saved.") : msg(x), x.ok ? "ok" : "error");
      }}, T("Save")));
  }

  window.OpcareDrafts = {route};
})();
