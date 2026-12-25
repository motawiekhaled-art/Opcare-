/* Opcare DAQ – Admin → Residents (roadmap step 9.2): the owners' association's side of the residents' app. Residents
   by villa (by hand or from a CSV), invitations by e-mail, notices to the compound, and the link to the app. */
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
      h("div", {class: "admin-grid"}, residentsPanel(r.data.residents), importPanel(), welcomePanel(r.data.residents), noticesPanel(n.ok ? n.data.notices : [])));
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
