/* Opcare DAQ – Site acceptance tab (roadmap Gate 5): the SAT.

   - Make a SAT from the site's configuration; download it as the protocol (PDF) before the test.
   - On site: record field readings against the platform's own values, open and close the link-loss and power-cut
     windows, tick the hardening checklist, pass or n/a the witnessed tests, let the platform evaluate its records.
   - Punch list (A blocks acceptance, B by an agreed date, C observation).
   - Issue: the platform certifies the PDF; Opcare and the client e-sign it; upload the signed PDF; Gate 5 verdict.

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
      else e.setAttribute(k, v === true ? "" : v);
    });
    kids.flat(Infinity).forEach((c) => { if (c !== null && c !== undefined && c !== false && c !== "") e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const put = (root, ...kids) => { root.replaceChildren(); kids.flat(Infinity).forEach((k) => { if (k) root.append(k); }); };
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body, raw) {
    const headers = {"Authorization": `Bearer ${token()}`, "Content-Type": raw ? "application/pdf" : "application/json"};
    const res = await fetch(path, {method, headers, body: raw || (body === undefined ? undefined : JSON.stringify(body))});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const T = (s) => (window.OpcareI18n?.t || ((x) => x))(s);
  const enc = (s) => encodeURIComponent(s);
  const RES = {pass: "Pass", fail: "Fail", na: "N/A", pending: "Pending"};
  const chip = (r) => h("span", {class: `chip sat-${r}`, "data-result": r}, T(RES[r] || r));
  const SECTIONS = {A: "Data acquisition: points against field readings", B: "Alarms, notifications and reports", C: "Resilience and performance", D: "Security and control"};

  async function route(hash) {
    const root = $("view-sat");
    if (hash.startsWith("#sat-")) return detail(root, decodeURIComponent(hash.slice(5)));
    return list(root);
  }

  async function list(root) {
    const r = await api("/api/sat"); if (!r.ok) throw new Error(msg(r));
    put(root, h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Site acceptance"),
      h("p", {class: "muted"}, "Gate 5: the site acceptance test, run with the client's witness, issued as a PDF the platform certifies, e-signed by Opcare and the client.")),
      window.OpcareSiteKitSeg && can("engineer") ? h("div", {class: "actions"}, window.OpcareSiteKitSeg("sat")) : null),
      h("section", {class: "panel"}, h("table", {class: "grid", id: "sat-list"}, h("thead", {}, h("tr", {}, ["SAT", "Site", "Client", "Status", "Revision", "Tests", "Open punch items"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, r.data.map((d) => h("tr", {}, h("th", {scope: "row"}, h("a", {href: `#sat-${enc(d.sat_id)}`}, d.title)), h("td", {translate: "no"}, d.site), h("td", {}, d.client),
          h("td", {}, T(d.status)), h("td", {}, d.revision), h("td", {}, `${d.results.pass} ${T("pass")} · ${d.results.fail} ${T("fail")} · ${d.results.na} n/a · ${d.results.pending} ${T("pending")} / ${d.tests}`),
          h("td", {}, d.punch_open)))))),
      can("engineer") ? h("section", {class: "panel"}, h("h2", {}, "New SAT"), h("p", {class: "muted small"}, "The tests are made from what is configured now: sources and a sample of their points, alarm rules, reports, control points."),
        h("form", {id: "sat-new", class: "form-grid", onsubmit: async (e) => {
          e.preventDefault(); const f = e.target;
          const x = await api("/api/sat", "POST", {title: f.title.value, client: f.client.value, location: f.location.value, sat_id: f.sat_id.value || undefined});
          if (!x.ok) { toast(msg(x), "error"); return; } location.hash = `#sat-${enc(x.data.sat_id)}`;
        }}, h("label", {class: "field"}, h("span", {}, "Title"), h("input", {name: "title", required: true, dir: "auto", placeholder: "Opcare Gardens – site acceptance test"})),
          h("label", {class: "field"}, h("span", {}, "Client"), h("input", {name: "client", dir: "auto"})),
          h("label", {class: "field"}, h("span", {}, "Location"), h("input", {name: "location", dir: "auto"})),
          h("label", {class: "field"}, h("span", {}, "SAT id (optional)"), h("input", {name: "sat_id", class: "mono", pattern: "[a-z0-9-]{3,40}"})),
          h("button", {type: "submit", class: "btn primary"}, "Make the SAT"))) : null);
  }

  async function detail(root, sid) {
    const r = await api(`/api/sat/${enc(sid)}`); if (!r.ok) throw new Error(msg(r));
    const d = r.data, testing = d.status === "testing", redraw = () => detail(root, sid);
    const act = async (path, method = "POST", body) => { const x = await api(`/api/sat/${enc(sid)}${path}`, method, body); if (!x.ok) toast(msg(x), "error"); else redraw(); return x; };
    const g = d.status === "signed" || d.status === "issued" ? (await api(`/api/sat/${enc(sid)}/gate`)).data : null;
    const pdfName = {draft: "Download the protocol (PDF)", testing: "Download progress (PDF)", issued: "Download for signature (PDF)", signed: "Download the signed SAT (PDF)"}[d.status];
    const head = h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#sat", class: "small"}, "Site acceptance"), h("h1", {}, d.title),
      h("p", {class: "muted keep"}, `${d.site} · ${d.client || ""} · ${T("revision")} ${d.revision} · `, h("strong", {id: "sat-status"}, T(d.status)), d.started ? ` · ${T("started")} ${d.started.slice(0, 16).replace("T", " ")}` : "")),
      h("div", {class: "actions"},
        h("button", {class: "btn", id: "sat-pdf", onclick: async () => {
          const res = await fetch(`/api/sat/${enc(sid)}/pdf`, {headers: {"Authorization": `Bearer ${token()}`}}); if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
          const a = h("a", {href: URL.createObjectURL(await res.blob()), download: `${sid}.pdf`}); document.body.append(a); a.click(); a.remove();
        }}, pdfName),
        d.status === "draft" && can("engineer") ? h("button", {class: "btn primary", id: "sat-start", onclick: () => act("/start")}, "Start the test") : null,
        testing && can("engineer") ? h("button", {class: "btn", id: "sat-evaluate", onclick: () => act("/evaluate")}, "Evaluate from the platform's records") : null,
        testing && can("admin") ? h("button", {class: "btn primary", id: "sat-issue", onclick: () => act("/issue")}, "Issue for signature") : null,
        d.status === "issued" && can("admin") ? h("button", {class: "btn", onclick: () => { const why = prompt(T("Why is the SAT reopened?")); if (why) act("/reopen", "POST", {reason: why}); }}, "Reopen as a new revision") : null,
        d.status === "issued" && can("admin") ? h("label", {class: "btn primary"}, T("Upload the signed PDF"), h("input", {type: "file", accept: "application/pdf", id: "sat-upload", hidden: true, onchange: async (e) => {
          const f = e.target.files[0]; if (!f) return;
          const x = await api(`/api/sat/${enc(sid)}/signed`, "POST", undefined, await f.arrayBuffer());
          if (!x.ok) toast(msg(x), "error"); else { toast(T("Signatures accepted: the SAT is signed.")); redraw(); }
        }})) : null));
    const gate = g ? h("section", {class: "panel", id: "sat-gate"}, h("h2", {}, g.passed ? "Gate 5 passed" : "Gate 5 not passed yet"),
      h("ul", {class: "checks"}, g.checks.map((c) => h("li", {"data-ok": c.ok ? "1" : "0"}, c.ok ? "✓ " : "✗ ", h("strong", {}, T(c.check)), ` — ${c.detail}`))),
      d.signature_check ? h("p", {class: "muted small"}, `${T("Signatures checked")} ${d.signature_check.checked.slice(0, 16).replace("T", " ")}: `,
        (d.signature_check.signatures || []).map((s) => `${s.field} ${s.signer} (${s.intact && s.valid ? T("valid") : T("not valid")}${s.trusted ? ", " + T("trusted") : ""})`).join("; "),
        d.signature_check.problems?.length ? ` · ${d.signature_check.problems.join("; ")}` : "") : null) : null;
    const sg = d.signatories;
    const signers = ["draft", "testing"].includes(d.status) && can("engineer") ? h("section", {class: "panel"}, h("h2", {}, "Signatories"),
      h("form", {class: "form-grid", id: "sat-signers", onsubmit: (e) => { e.preventDefault(); const f = e.target;
        act("", "PUT", {signatories: {opcare: {name: f.on.value, title: f.ot.value, company: f.oc.value}, client: {name: f.cn.value, title: f.ct.value, company: f.cc.value}}}); }},
      ...[["on", "Opcare: name", sg.opcare.name], ["ot", "Opcare: position", sg.opcare.title], ["oc", "Opcare: company", sg.opcare.company],
        ["cn", "Client: name", sg.client.name], ["ct", "Client: position", sg.client.title], ["cc", "Client: company", sg.client.company]]
        .map(([n, l, v]) => h("label", {class: "field"}, h("span", {}, l), h("input", {name: n, value: v, dir: "auto"}))),
      h("button", {type: "submit", class: "btn"}, "Save"))) : null;
    const sections = Object.entries(SECTIONS).map(([sec, name]) => h("section", {class: "panel", id: `sat-sec-${sec}`}, h("h2", {}, `${sec}  ${T(name)}`),
      d.tests.filter((t) => t.section === sec).map((t) => test(t, testing, act))));
    const punch = h("section", {class: "panel", id: "sat-punch"}, h("h2", {}, "Punch list"),
      h("p", {class: "muted small"}, "A blocks acceptance · B must be fixed by the agreed date · C observation. A failed test needs an item."),
      d.punch.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Item", "Test", "Cat.", "Description", "Owner", "Due", "Status", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, d.punch.map((p) => h("tr", {}, h("th", {scope: "row"}, p.id), h("td", {}, p.test_id || "—"), h("td", {}, p.category), h("td", {dir: "auto"}, p.text),
          h("td", {}, p.owner || "—"), h("td", {}, p.due || "—"), h("td", {}, T(p.status)),
          h("td", {}, testing && p.status === "open" ? h("button", {class: "btn small", onclick: () => { const n = prompt(T("How was it closed?")); if (n !== null) act(`/punch/${p.id}`, "PUT", {status: "closed", note: n}); }}, "Close") : null))))) : h("p", {}, "No punch items."),
      testing && can("engineer") ? h("form", {class: "form-grid", id: "sat-punch-form", onsubmit: (e) => { e.preventDefault(); const f = e.target;
        act("/punch", "POST", {test_id: f.test.value || null, category: f.cat.value, text: f.text.value, owner: f.owner.value, due: f.due.value || null}); }},
      h("label", {class: "field"}, h("span", {}, "Test"), h("select", {name: "test"}, h("option", {value: ""}, "—"), d.tests.map((t) => h("option", {value: t.id}, `${t.id} ${t.title}`)))),
      h("label", {class: "field"}, h("span", {}, "Category"), h("select", {name: "cat"}, ["A", "B", "C"].map((c) => h("option", {value: c}, c)))),
      h("label", {class: "field"}, h("span", {}, "Description"), h("input", {name: "text", required: true, dir: "auto"})),
      h("label", {class: "field"}, h("span", {}, "Owner"), h("input", {name: "owner", dir: "auto"})),
      h("label", {class: "field"}, h("span", {}, "Due (B)"), h("input", {name: "due", type: "date"})),
      h("button", {type: "submit", class: "btn"}, "Add")) : null);
    put(root, head, gate, signers, sections, punch);
  }

  function test(t, testing, act) {
    const edit = testing && can("engineer");
    const body = [];
    if (t.points) {
      body.push(h("table", {class: "grid sat-points"}, h("thead", {}, h("tr", {}, ["Tag", "Unit", "Platform", "Q", "Field reading", "Note", "Result"].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, t.points.map((p) => h("tr", {"data-tag": p.tag_id}, h("th", {scope: "row", translate: "no", class: "mono"}, p.tag_id), h("td", {}, p.unit || ""),
          h("td", {class: "num"}, p.v === null ? "—" : String(p.v)), h("td", {}, p.q ?? "—"),
          h("td", {}, edit ? h("input", {class: "sat-field", "data-tag": p.tag_id, value: p.field ?? "", size: 8, "aria-label": `${T("Field reading")} ${p.tag_id}`}) : (p.field ?? "")),
          h("td", {class: "small"}, p.note || ""), h("td", {}, chip(p.result)))))),
      edit ? h("button", {class: "btn small", onclick: (e) => {
        const inputs = [...e.target.closest(".sat-test").querySelectorAll(".sat-field")].filter((i) => i.value.trim() !== "");
        if (!inputs.length) { toast(T("Enter at least one field reading."), "error"); return; }
        act(`/tests/${t.id}`, "POST", {points: inputs.map((i) => ({tag_id: i.dataset.tag, field: i.value.trim()}))});
      }}, "Record the readings (the platform takes its values now)") : null);
    }
    if (t.checklist) {
      body.push(h("ul", {class: "sat-checklist"}, t.checklist.map((c, i) => h("li", {}, edit ? h("select", {"aria-label": c.item, onchange: (e) => {
        const v = e.target.value; const note = v === "na" ? prompt(T("Reason for n/a")) : "";
        act(`/tests/${t.id}`, "POST", {checklist: [{index: i, done: v === "yes" ? true : v === "no" ? false : "na", note: note || ""}]});
      }}, h("option", {value: ""}, "—"), [["yes", "Done"], ["no", "Not done"], ["na", "N/A"]].map(([v, l]) => h("option", {value: v, selected: (c.done === true && v === "yes") || (c.done === false && v === "no") || (c.done === "na" && v === "na")}, T(l))))
        : `${{true: "✓", false: "✗", na: "n/a", null: "—"}[c.done]} `, ` ${c.item}`, c.note ? h("span", {class: "muted small"}, ` (${c.note})`) : null))));
    }
    if (t.kind === "window") {
      const w = t.window || {};
      body.push(h("p", {class: "small"}, `${T("Window")}: ${w.from ? w.from.slice(11, 19) : "—"} → ${w.to ? w.to.slice(11, 19) : "—"}`),
        edit && (!w.from || w.to) ? h("button", {class: "btn small", onclick: () => act(`/tests/${t.id}`, "POST", {window: "open"})}, "Open the window (outage starts)") : null,
        edit && w.from && !w.to ? h("button", {class: "btn small primary", onclick: () => act(`/tests/${t.id}`, "POST", {window: "close"})}, "Close the window (restored)") : null);
    }
    if (t.attachment) body.push(h("p", {class: "small"}, `${t.attachment.name}: ${t.attachment.results.length} ${T("checks")} · ${t.attachment.at.slice(0, 16).replace("T", " ")}`));
    if (edit && ["manual", "report", "alarm", "control"].includes(t.kind)) {
      body.push(h("button", {class: "btn small", onclick: () => act(`/tests/${t.id}`, "POST", {result: "pass", witness: prompt(T("Witness (client)")) || ""})}, "Pass (witnessed)"),
        h("button", {class: "btn small", onclick: () => act(`/tests/${t.id}`, "POST", {result: "fail"})}, "Fail"));
    }
    if (edit) body.push(h("button", {class: "btn small", onclick: () => { const why = prompt(T("Reason for n/a")); if (why) act(`/tests/${t.id}`, "POST", {result: "na", remarks: why}); }}, "N/A"));
    return h("div", {class: "sat-test", id: `sat-${t.id}`, "data-result": t.result},
      h("div", {class: "sat-test-head"}, h("strong", {}, `${t.id}  ${t.title}`), " ", chip(t.result)),
      h("p", {class: "muted small"}, h("strong", {}, T("Criterion")), `: ${t.criteria}`), t.measured ? h("p", {class: "small"}, h("strong", {}, T("Measured")), `: ${t.measured}`) : null,
      t.remarks ? h("p", {class: "small"}, `${T("Remarks")}: ${t.remarks}`) : null, body);
  }

  window.OpcareSat = {route};
})();
