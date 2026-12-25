/* Opcare DAQ – Admin → Updates (roadmap step 8.3): the version this installation runs, its channel (stable or
   preview), the signed releases available to it, offline update files found on the server, Install (the host's
   updater does it, with a backup and a roll back), and what happened to earlier updates. */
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
  const when = (v) => v ? new Date(typeof v === "number" ? v : v).toLocaleString(L().locale) : "—";
  const STATUS = {requested: "Waiting for the updater", done: "Installed", rolled_back: "Rolled back", rollback_failed: "Rolled back, database to restore by hand",
    refused: "Refused by the updater", failed: "Failed"};
  let confirmFor = null;

  async function open() {
    const root = $("view-admin");
    const r = await api("/api/updates");
    if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, msg(r))); return; }
    const s = r.data;
    const summary = (e) => (L().lang === "ar" && e.summary_ar) ? e.summary_ar : e.summary;
    const install = async (body, label) => {
      if (confirmFor !== label) { confirmFor = label; open(); return; }
      confirmFor = null;
      const x = await api("/api/updates/install", "POST", body);
      x.ok ? toast(T("The updater installs it within a minute; the platform restarts.")) : toast(msg(x), "error");
      open();
    };
    const confirmBox = (label, body) => confirmFor === label ? h("div", {class: "notice", id: "upd-confirm"},
      T("The platform will be backed up, stopped for a few minutes and started on the new version. If it does not come up, the updater goes back to this version and the backup."), " ",
      h("button", {type: "button", class: "btn primary", id: "upd-confirm-btn", onclick: () => install(body, label)}, "Install now"), " ",
      h("button", {type: "button", class: "btn", onclick: () => { confirmFor = null; open(); }}, "Cancel")) : null;
    const f = h("form", {class: "p-form", id: "upd-form"},
      h("div", {class: "p-row"},
        field("Channel", h("select", {name: "channel", id: "upd-channel", disabled: s.server_channel ? true : undefined},
          [["stable", "Stable (customers)"], ["preview", "Preview (pilot sites and partners)"]].map(([k, n]) =>
          h("option", {value: k, selected: s.settings.channel === k || undefined}, T(n)))),
          s.server_channel ? T("Set on the server: OPCARE_UPDATE_CHANNEL in deploy/.env (admin manual, chapter 10).") : null),
        field("Feed address", h("input", {name: "feed_url", id: "upd-url", value: s.settings.feed_url, dir: "ltr", placeholder: s.feed_url || "https://…"}),
          T("Empty: Opcare's support desk, when remote support is on."))),
      h("label", {class: "chk"}, h("input", {type: "checkbox", name: "auto_check", checked: s.settings.auto_check || undefined}), " ", T("Check every 6 hours")),
      h("div", {class: "actions"}, h("button", {type: "submit", class: "btn"}, "Save"),
        h("button", {type: "button", class: "btn", id: "upd-check", onclick: async () => { const x = await api("/api/updates/check", "POST"); x.ok ? toast(x.data.error ? x.data.error : T("Checked.")) : toast(msg(x), "error"); open(); }}, "Check now")));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/updates", "PUT", {channel: f.channel.value, feed_url: f.feed_url.value.trim(), auto_check: f.auto_check.checked});
      x.ok ? toast(T("Saved.")) : toast(msg(x), "error"); open();
    });
    const running = s.request && (!s.result || s.result.request_id !== s.request.request_id);
    root.replaceChildren(
      h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#admin", class: "small"}, "Administration"), h("h1", {}, "Updates"),
        h("p", {class: "muted"}, "Opcare's signed releases for this installation: check, read what changes, install."))),
      h("section", {class: "panel"}, h("div", {class: "report-figs"},
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "This installation"), h("div", {class: "rfig-val", id: "upd-current", translate: "no"}, s.current)),
        h("div", {class: `rfig ${s.available.length ? "bad" : "ok"}`}, h("div", {class: "rfig-label"}, "Updates"), h("div", {class: "rfig-val", id: "upd-count"}, s.available.length)),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Fixes until"), h("div", {class: "rfig-val"}, s.supported_until || "—")),
        h("div", {class: "rfig"}, h("div", {class: "rfig-label"}, "Last check"), h("div", {class: "rfig-val small"}, when(s.checked_at)))),
        s.error ? h("p", {class: "error", id: "upd-error"}, s.error) : null,
        s.development_feed ? h("p", {class: "notice"}, T("This feed is signed with Opcare's development key: for tests and demonstrations only.")) : null,
        running ? h("p", {class: "notice", id: "upd-running"}, `${T("Waiting for the updater")}: ${s.request.version} (${s.request.requested_by})`) : null,
        s.one_click ? null : h("p", {class: "muted small", id: "upd-no-updater"}, T("One-click install needs the host's updater (sudo python3 deploy/updater.py install). On Kubernetes use helm upgrade; on Windows Server run the new bundle's install.ps1."))),
      h("section", {class: "panel"}, h("h2", {}, "Available"),
        s.available.length ? h("table", {class: "grid", id: "upd-available"}, h("tbody", {}, s.available.map((e) => h("tr", {"data-version": e.version},
          h("th", {scope: "row", translate: "no"}, e.version, e.preview ? h("span", {class: "chip"}, T("preview")) : null, e.security ? h("span", {class: "chip must"}, T("security")) : null),
          h("td", {}, summary(e) || "", e.notes_url ? h("div", {}, h("a", {href: e.notes_url, target: "_blank", rel: "noopener"}, T("Release notes"))) : null),
          h("td", {class: "small"}, `${T("published")} ${when(e.published)}`),
          h("td", {}, s.one_click && s.source === "offline" ? h("span", {class: "muted small"}, T("Ask Opcare for the offline update file")) : s.one_click ? [h("button", {type: "button", class: "btn primary", "data-install": e.version, disabled: running || undefined, onclick: () => install({version: e.version}, e.version)}, "Install"),
            confirmBox(e.version, {version: e.version})] : null))))) : h("p", {class: "muted", id: "upd-none"}, s.checked_at ? T("This installation is up to date.") : T("Not checked yet."))),
      h("section", {class: "panel"}, h("h2", {}, "Offline update files"),
        h("p", {class: "muted small"}, T("For a server without internet: copy opcare-update-<version>.tar into deploy/updates/incoming on the server.")),
        s.offline.length ? h("table", {class: "grid", id: "upd-offline"}, h("tbody", {}, s.offline.map((o) => h("tr", {"data-file": o.file},
          h("th", {scope: "row", translate: "no"}, o.file), h("td", {}, o.ok ? `✓ ${o.version}${o.security ? " · " + T("security") : ""}` : h("span", {class: "error"}, o.error)),
          h("td", {}, o.ok && o.upgrade && s.one_click ? [h("button", {type: "button", class: "btn", "data-install-file": o.file, disabled: running || undefined, onclick: () => install({file: o.file}, o.file)}, "Install"),
            confirmBox(o.file, {file: o.file})] : null))))) : h("p", {class: "muted"}, "None found.")),
      h("section", {class: "panel"}, h("h2", {}, "Settings"), f),
      h("section", {class: "panel"}, h("h2", {}, "Earlier updates"),
        s.history.length ? h("table", {class: "grid", id: "upd-history"}, h("tbody", {}, s.history.slice().reverse().map((x) => h("tr", {},
          h("td", {translate: "no"}, `${x.from} → ${x.version}`), h("td", {}, h("span", {class: `chip ${x.status === "done" ? "ok" : x.status === "requested" ? "" : "must"}`}, T(STATUS[x.status] || x.status))),
          h("td", {class: "small"}, `${x.by} · ${when(x.at)}`), h("td", {class: "small", dir: "ltr"}, x.detail || ""))))) : h("p", {class: "muted"}, "None yet.")));
  }

  window.OpcareUpdates = {open};
})();
