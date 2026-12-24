/* Opcare DAQ – remote support (roadmap step 8.2), Admin → Remote support.
   At a site: the link that sends the platform's health to Opcare (outbound only), bundle requests, the bundle itself.
   At Opcare: the support desk — every site's health, keys for new sites, bundles asked for and received. */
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
  async function download(path, name) {
    const res = await fetch(path, {headers: {"Authorization": `Bearer ${token()}`}});
    if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
    const url = URL.createObjectURL(await res.blob());
    const a = h("a", {href: url, download: name}); document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  async function open() {
    const root = $("view-admin");
    const [l, d, fs, fp] = await Promise.all([api("/api/support/link"), api("/api/support/sites"), api("/api/updates/feeds/stable"), api("/api/updates/feeds/preview")]);
    if (!l.ok) { root.replaceChildren(h("p", {class: "error"}, msg(l))); return; }
    root.replaceChildren(h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#admin", class: "small"}, "Administration"), h("h1", {}, "Remote support"),
      h("p", {class: "muted"}, "The site sends its health to Opcare; nothing connects into the site. Opcare's support desk sees every site."))),
      h("div", {class: "admin-grid"}, linkPanel(l.data), d.ok ? deskPanel(d.data.sites) : null, d.ok ? feedsPanel({stable: fs.ok ? fs.data : null, preview: fp.ok ? fp.data : null}) : null));
  }

  function linkPanel(s) {
    const f = h("form", {class: "p-form", id: "sup-form"},
      h("label", {class: "chk"}, h("input", {type: "checkbox", name: "enabled", id: "sup-enabled", checked: s.settings.enabled || undefined}), " ", T("Send this site's health to Opcare")),
      field("Opcare's support desk", h("input", {name: "url", id: "sup-url", value: s.settings.url, placeholder: "https://support.opcareservices.com", dir: "ltr"})),
      h("div", {class: "p-row"}, field("Site key id", h("input", {name: "key_id", id: "sup-key-id", value: s.settings.key_id, dir: "ltr"})),
        field("Site key", h("input", {name: "key", id: "sup-key", type: "password", autocomplete: "off", placeholder: s.settings.key_set ? T("(kept; type to change)") : ""}))),
      h("div", {class: "p-row"}, field("Every (seconds)", h("input", {name: "interval_s", type: "number", min: 60, max: 3600, value: s.settings.interval_s})),
        field("Support bundles", h("select", {name: "bundles", id: "sup-bundles"}, [["ask", "Ask me first"], ["auto", "Send when Opcare asks"], ["never", "Never"]].map(([k, n]) =>
          h("option", {value: k, selected: s.settings.bundles === k || undefined}, T(n)))))),
      h("div", {class: "actions"}, h("button", {type: "submit", class: "btn primary", id: "sup-save"}, "Save"),
        h("button", {type: "button", class: "btn", id: "sup-send", onclick: async () => { const x = await api("/api/support/link/send", "POST"); x.ok ? toast(T("Sent.")) : toast(msg(x), "error"); open(); }}, "Send now"),
        h("button", {type: "button", class: "btn", id: "sup-download", onclick: () => download("/api/support/link/bundle", "opcare-support-bundle.zip")}, "Download a support bundle")));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = {enabled: f.enabled.checked, url: f.url.value.trim(), key_id: f.key_id.value.trim(), interval_s: Number(f.interval_s.value), bundles: f.bundles.value};
      if (f.key.value) body.key = f.key.value;
      const x = await api("/api/support/link", "PUT", body); x.ok ? toast(T("Saved.")) : toast(msg(x), "error"); if (x.ok) open();
    });
    return h("section", {class: "panel", id: "sup-link"}, h("h2", {}, "This site's link to Opcare"),
      h("p", {id: "sup-status", class: s.ok ? "" : "muted", dir: "ltr"}, `${s.ok ? "✓ " : ""}${s.detail}`),
      s.pending ? h("div", {class: "notice", id: "sup-pending"}, h("b", {}, T("Opcare asks for a support bundle")), s.pending.note ? ` — ${s.pending.note}` : "",
        h("div", {class: "actions"}, h("button", {type: "button", class: "btn primary", id: "sup-bundle-send", onclick: async () => {
          const x = await api("/api/support/link/bundle", "POST"); x.ok ? toast(T("The bundle was sent.")) : toast(msg(x), "error"); open(); }}, "Send the bundle"))) : null,
      f, h("p", {class: "muted small"}, T("A bundle holds the health, the settings and source configurations with passwords, secrets, keys, tokens and certificates replaced by ***, the alarm rules, the last log lines and audit records. No history, no contact details.")));
  }

  function deskPanel(sites) {
    const STATE = {ok: "ok", warning: "", silent: "must", never: ""};
    const f = h("form", {class: "p-form", id: "desk-new"}, h("div", {class: "p-row"}, field("Site", h("input", {name: "name", required: true, dir: "auto"})),
      field("Customer", h("input", {name: "customer", dir: "auto"}))), h("button", {type: "submit", class: "btn"}, "Give the site a key"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/support/sites", "POST", {name: f.name.value, customer: f.customer.value});
      if (!x.ok) { toast(msg(x), "error"); return; }
      await open();
      $("desk-key")?.replaceChildren(h("b", {}, T("Key for")), ` ${x.data.name}: `, h("code", {dir: "ltr"}, `${x.data.key_id} / ${x.data.key}`), h("div", {class: "muted small"}, T(x.data.note)));
    });
    const count = (f) => sites.filter(f).length;
    const glance = sites.length ? h("p", {id: "desk-glance", class: "chips"},
      h("span", {class: "chip"}, `${sites.length} ${T("sites")}`),
      h("span", {class: "chip ok"}, `${count((s) => s.state === "ok")} ${T("ok")}`),
      count((s) => s.state === "silent") ? h("span", {class: "chip must"}, `${count((s) => s.state === "silent")} ${T("silent")}`) : null,
      count((s) => s.state === "warning") ? h("span", {class: "chip warn"}, `${count((s) => s.state === "warning")} ${T("warning")}`) : null,
      count((s) => s.behind) ? h("span", {class: "chip warn"}, `${count((s) => s.behind)} ${T("update available")}`) : null,
      count((s) => !s.key_sealed) ? h("span", {class: "chip must"}, `${count((s) => !s.key_sealed)} ${T("keys not encrypted")}`) : null) : null;
    return h("section", {class: "panel", id: "sup-desk"}, h("h2", {}, "Support desk (Opcare)"), glance,
      sites.length ? field("Why you ask for a bundle (shown to the site)", h("input", {id: "desk-note", dir: "auto"})) : null,
      sites.length ? h("table", {class: "grid", id: "desk-sites"}, h("thead", {}, h("tr", {}, ["Site", "State", "Last health", "Version", "Sources down", "Unacknowledged", "Licence", "Bundles", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, sites.map((s) => { const hl = s.last?.health || {};
          return h("tr", {"data-site": s.key_id}, h("th", {scope: "row"}, s.name, h("div", {class: "muted small", translate: "no"}, s.key_id)),
            h("td", {}, h("span", {class: `chip ${STATE[s.state]}`}, T(s.state))), h("td", {}, when(s.last?.received)),
            h("td", {translate: "no"}, hl.version || "—", s.channel ? h("div", {class: "muted small"}, T(s.channel)) : null, s.behind ? h("span", {class: "chip warn"}, T("update available")) : null),
            h("td", {translate: "no"}, (hl.sources?.down || []).join(", ") || "0"), h("td", {}, hl.alarms?.unacked ?? "—"), h("td", {}, T(hl.licence?.state || "—")),
            h("td", {}, s.bundles.map((b) => h("button", {type: "button", class: "btn small link", onclick: () => download(`/api/support/sites/${enc(s.key_id)}/bundles/${enc(b.bundle_id)}`, `support-${s.key_id}-${b.bundle_id}.zip`)}, when(b.at))),
              s.pending ? h("div", {class: "muted small"}, T("asked")) : null),
            h("td", {}, h("button", {type: "button", class: "btn small", "data-request": s.key_id, disabled: !!s.pending || undefined, onclick: async () => {
              const note = $("desk-note")?.value || ""; const x = await api(`/api/support/sites/${enc(s.key_id)}/request-bundle`, "POST", {note}); x.ok ? toast(T("Asked.")) : toast(msg(x), "error"); open(); }}, "Ask for a bundle"), " ",
              h("button", {type: "button", class: "btn small", "data-rotate": s.key_id, onclick: async () => {
                const x = await api(`/api/support/sites/${enc(s.key_id)}/rotate-key`, "POST");
                if (!x.ok) { toast(msg(x), "error"); return; }
                await open();
                $("desk-key")?.replaceChildren(h("b", {}, T("New key for")), ` ${s.name}: `, h("code", {dir: "ltr"}, `${x.data.key_id} / ${x.data.key}`), h("div", {class: "muted small"}, T(x.data.note)));
              }}, "New key"),
              s.old_key_until ? h("div", {class: "muted small"}, `${T("old key works until")} ${when(s.old_key_until)}`) : null));
        }))) : h("p", {class: "muted"}, "No site sends its health here yet."),
      h("div", {id: "desk-key", class: "notice", role: "status"}), f);
  }

  function feedsPanel(feeds) {
    const f = h("form", {class: "p-form", id: "feed-form"},
      h("div", {class: "p-row"}, field("Channel", h("select", {name: "channel", id: "feed-channel"}, h("option", {value: "stable"}, T("stable")), h("option", {value: "preview"}, T("preview")))),
        field("Signed feed file", h("input", {type: "file", name: "file", id: "feed-file", accept: ".json"}))),
      h("button", {type: "submit", class: "btn", id: "feed-publish"}, "Publish the feed"));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const file = f.file.files[0]; if (!file) { toast(T("Choose the file."), "error"); return; }
      let doc; try { doc = JSON.parse(await file.text()); } catch (err) { toast(T("Not a JSON file."), "error"); return; }
      const x = await api(`/api/updates/feeds/${f.channel.value}`, "PUT", doc);
      x.ok ? toast(`${T("Published")}: ${x.data.latest}`) : toast(msg(x), "error"); open();
    });
    return h("section", {class: "panel", id: "sup-feeds"}, h("h2", {}, "Release feeds (Opcare)"),
      h("p", {class: "muted small"}, T("Sites read these signed feeds through remote support (made with tools/release/opcare_release.py).")),
      h("table", {class: "grid", id: "feed-list"}, h("tbody", {}, ["stable", "preview"].map((ch) => { const d = feeds[ch]?.feed;
        return h("tr", {"data-channel": ch}, h("th", {scope: "row"}, T(ch)), h("td", {translate: "no"}, d ? d.versions.map((v) => v.version).join(", ") : "—"),
          h("td", {class: "small"}, d ? `${T("feed issued")} ${when(Date.parse(d.issued))} · ${feeds[ch].key_id}` : T("not published")));
      }))), f);
  }

  window.OpcareSupport = {open};
})();
