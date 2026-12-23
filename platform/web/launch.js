/* Opcare DAQ – Gate 7: product launch (Reports → Product launch). Each criterion with its evidence; Opcare's admin
   records the release, the audit and the first paying customer's licence, and signs the gate once all pass. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === "class") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    });
    kids.flat().forEach((c) => { if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const L = () => window.OpcareI18n || {t: (s) => s, lang: "en"};
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + "."; };
  function toast(text, kind = "ok") {
    const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000);
  }
  const field = (label, input) => h("label", {class: "field"}, h("span", {}, label), input);

  async function send(root, body) {
    const r = await api("/api/gate7/evidence", "POST", body);
    if (!r.ok) { toast(msg(r), "error"); return; }
    toast(L().t("Recorded.")); render(root);
  }

  function forms(root) {
    const rel = h("form", {class: "p-form", id: "g7-release"}, h("b", {}, "The release"),
      h("div", {class: "p-row"}, field("GitHub release address", h("input", {name: "url", placeholder: "https://github.com/motawiekhaled-art/Opcare-/releases/tag/v1.0.0", required: true})),
        h("label", {class: "chk"}, h("input", {type: "checkbox", name: "sig"}), " ", L().t("Signatures checked with deploy/release_verify.py"))),
      h("button", {type: "submit", class: "btn"}, "Record"));
    rel.addEventListener("submit", (e) => { e.preventDefault(); send(root, {kind: "release", url: rel.url.value.trim(), signatures_checked: rel.sig.checked}); });
    const aud = h("form", {class: "p-form", id: "g7-audit"}, h("b", {}, "The IEC 62443 audit"),
      h("div", {class: "p-row"}, field("Status", h("select", {name: "status"}, h("option", {value: "booked"}, L().t("booked")), h("option", {value: "passed"}, L().t("passed")))),
        field("Certification body", h("input", {name: "body", required: true})), field("Date", h("input", {name: "date", type: "date", required: true})),
        field("Reference", h("input", {name: "reference"}))),
      h("button", {type: "submit", class: "btn"}, "Record"));
    aud.addEventListener("submit", (e) => { e.preventDefault(); send(root, {kind: "audit", status: aud.status.value, body: aud.body.value.trim(), date: aud.date.value, reference: aud.reference.value.trim()}); });
    const cus = h("form", {class: "p-form", id: "g7-customer"}, h("b", {}, "The first paying customer"),
      h("div", {class: "p-row"}, field("Their licence file", h("input", {name: "file", type: "file", accept: ".opcare-licence,.json", required: true})),
        field("Invoice or order reference", h("input", {name: "invoice", required: true}))),
      h("button", {type: "submit", class: "btn"}, "Record"));
    cus.addEventListener("submit", async (e) => {
      e.preventDefault();
      let lic; try { lic = JSON.parse(await cus.file.files[0].text()); } catch (err) { toast(L().t("The file is not valid JSON."), "error"); return; }
      send(root, {kind: "customer", licence: lic, invoice: cus.invoice.value.trim()});
    });
    return [rel, aud, cus];
  }

  async function render(root) {
    const r = await api("/api/gate7");
    if (!r.ok) { put(root, h("p", {class: "error"}, msg(r))); return; }
    const g = r.data;
    const sign = h("form", {class: "p-form", id: "g7-sign"}, h("b", {}, "Sign Gate 7"),
      h("div", {class: "p-row"}, field("Name", h("input", {name: "name", required: true})), field("Role", h("input", {name: "title"})), field("Comment", h("input", {name: "comment"}))),
      h("button", {type: "submit", class: "btn primary", id: "g7-sign-btn", disabled: !g.ready}, "Sign"));
    sign.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/gate7/sign", "POST", {name: sign.name.value, title: sign.title.value, comment: sign.comment.value});
      if (!x.ok) { toast(msg(x), "error"); return; }
      toast(L().t("Signed.")); render(root);
    });
    put(root,
      h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#reports", class: "small"}, "Reports"), h("h1", {}, "Product launch (Gate 7)"),
        h("p", {class: "muted"}, "Gate 7 passes when the release is out and installable, the IEC 62443 audit is booked or passed, the first paying customer's licence is issued and two partners are certified."))),
      h("section", {class: "panel"}, h("div", {class: "report-figs", id: "gate7-verdict"},
        h("div", {class: `rfig ${g.signed ? "ok" : g.ready ? "" : "bad"}`}, h("div", {class: "rfig-label"}, "Gate 7"),
          h("div", {class: "rfig-val", id: "gate7-status"}, g.signed ? L().t("Passed") : g.ready ? L().t("Ready to sign") : L().t("Not yet"))),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Version running"), h("div", {class: "rfig-val", translate: "no"}, g.version)))),
      h("section", {class: "panel"}, h("h2", {}, "Criteria"),
        h("table", {class: "grid", id: "gate7-criteria"}, h("tbody", {}, g.criteria.map((c) => h("tr", {"data-criterion": c.id, class: c.passed ? "" : "bad"},
          h("td", {}, h("span", {class: `chip ${c.passed ? "ok" : "must"}`}, c.passed ? "✓" : "✗")), h("td", {}, h("b", {}, c.name)), h("td", {translate: "no"}, c.detail)))))),
      h("section", {class: "panel"}, h("h2", {}, "Record the evidence"), forms(root)),
      h("section", {class: "panel"}, h("h2", {}, "Sign-offs"),
        g.signoffs.length ? h("ul", {}, g.signoffs.map((s) => h("li", {translate: "no"}, `${s.name}${s.title ? ", " + s.title : ""} · ${new Date(s.at).toLocaleString(L().locale)}${s.comment ? " — " + s.comment : ""}`))) : h("p", {class: "muted"}, "Not signed yet."),
        sign));
  }

  window.OpcareLaunch = {render};
})();
