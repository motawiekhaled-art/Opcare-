/* Opcare DAQ – Control tab (roadmap step 5.2): the command service.

   - Points you may operate, with their live value: command them with a value and a reason.
   - Commands waiting for a second person: approve (with a note) or reject (with a reason); cancel your own.
   - The record of every command, with the interlocks as found, who asked, who approved and the result.
   - Control grants (administrators): who may command and who may approve, over which sites, sources or assets.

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
      else if (k === "checked") e.checked = !!v;
      else e.setAttribute(k, v === true ? "" : v);
    });
    kids.flat(Infinity).forEach((c) => { if (c !== null && c !== undefined && c !== false && c !== "") e.append(c instanceof Node ? c : String(c)); });
    return e;
  }
  const put = (root, ...kids) => { root.replaceChildren(); kids.flat(Infinity).forEach((k) => { if (k) root.append(k); }); };
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"}, body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const L = () => window.OpcareI18n || {t: (s) => s, pick: (o, k) => o?.[k], locale: undefined};
  const pick = (o, k) => (o && (L().pick(o, k) || o[k])) || "";
  const enc = (s) => encodeURIComponent(s);
  const num = (v, d = 0) => v === null || v === undefined ? "—" : v.toLocaleString(L().locale || undefined, {maximumFractionDigits: d});
  const pct = (v) => v === null || v === undefined ? "—" : `${num(100 * v, 1)}%`;
  const mins = (s) => num(s / 60, s < 600 ? 1 : 0);
  const time = (s) => new Date(s).toLocaleTimeString(L().locale, {hour: "2-digit", minute: "2-digit"});
  const dayTxt = (s) => new Date(`${s}T12:00:00`).toLocaleDateString(L().locale, {weekday: "short", day: "numeric", month: "short"});
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const stateTxt = {pending_approval: "Waiting for approval", executed: "Executed", failed: "Failed", refused: "Refused", rejected: "Rejected", cancelled: "Cancelled", expired: "Expired"};
  const chip = (s) => h("span", {class: `chip cmd-${s}`, "data-state": s}, L().t(stateTxt[s] || s));
  const when = (s) => s ? new Date(s).toLocaleString(L().locale, {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"}) : "";
  const showV = (v) => v === true ? L().t("On") : v === false ? L().t("Off") : v === null || v === undefined ? "—" : Array.isArray(v) ? JSON.stringify(v) : String(v);

  async function route(hash) {
    const root = $("view-control");
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }
    if (hash.startsWith("#control-grants")) return grants(root);
    return main(root);
  }

  function valueInput(p) {
    if (p.data_type === "bool") return h("select", {name: "value", class: "cmd-value"}, h("option", {value: "true"}, L().t("On")), h("option", {value: "false"}, L().t("Off")));
    if (p.values) return h("select", {name: "value", class: "cmd-value"}, p.values.map((v) => h("option", {value: JSON.stringify(v)}, showV(v))));
    return h("input", {name: "value", class: "cmd-value", type: p.data_type === "string" ? "text" : "number", step: "any", min: p.min ?? undefined, max: p.max ?? undefined, required: true});
  }
  const readValue = (p, el) => p.data_type === "bool" ? el.value === "true" : p.values ? JSON.parse(el.value) : p.data_type === "string" ? el.value : Number(el.value);

  function interlockList(list) {
    if (!list || !list.length) return null;
    return h("ul", {class: "interlocks"}, list.map((i) => h("li", {class: i.ok ? "ok" : "bad"}, h("span", {class: "il-mark"}, i.ok ? "✓" : "✗"), " ",
      i.auto ? h("span", {}, L().t(i.kind === "alarm" ? "No active alarm on" : "No lock-out on"), " ", h("span", {translate: "no"}, pick(i, "asset") || L().t("the site")))
        : h("span", {translate: "no", dir: "auto"}, i.text || i.kind),
      i.found !== null && i.found !== undefined ? [" — ", h("span", {translate: "no"}, showV(i.found))] : "")));
  }

  function result(r) {
    const d = r.data || {};
    if (r.status === 200 && d.state === "executed") return toast(`${L().t("Executed")}. ${L().t("Read back")}: ${showV(d.readback)}`);
    if (r.status === 202) return toast(L().t("Sent for approval: a second person must approve it within 10 minutes."));
    toast(msg(r), "error");
  }

  async function main(root) {
    const [pts, pend, hist] = await Promise.all([api("/api/commands/points"), api("/api/commands?state=pending"), api("/api/commands")]);
    if (!pts.ok) throw new Error(msg(pts));
    const redraw = () => main(root);
    const mine = pts.data.points.filter((p) => p.can_command || p.can_approve);
    const pending = pend.data.commands;
    const form = (p) => h("form", {class: "cmd-form", "data-tag": p.tag_id, onsubmit: async (e) => {
      e.preventDefault(); const f = e.target;
      const r = await api("/api/commands", "POST", {source_id: p.source_id, tag_id: p.tag_id, value: readValue(p, f.value), reason: f.reason.value});
      result(r); redraw();
    }}, valueInput(p), h("input", {name: "reason", class: "cmd-reason", placeholder: L().t("Reason (required)"), minlength: 3, required: true, dir: "auto"}),
      h("button", {type: "submit", class: `btn ${p.critical ? "danger" : "primary"}`}, p.critical ? "Request" : "Send"));
    put(root, h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Control"),
      h("p", {class: "muted"}, "Operate equipment from the platform. Every command needs a reason and passes its interlocks; critical points also need a second person's approval. Every command is recorded."),
      can("admin") ? h("a", {href: "#control-grants", class: "btn small", id: "cmd-grants-link"}, "Control grants") : null)),
      !pts.data.grant ? h("p", {class: "panel muted", id: "cmd-no-grant"}, "You have no control grant. An administrator can grant you control of chosen sites, sources or equipment.") : null,
      pending.length ? h("section", {class: "panel", id: "cmd-pending"}, h("h2", {}, "Waiting for approval"),
        pending.map((c) => h("div", {class: "cmd-card", "data-command": c.command_id},
          h("div", {}, h("b", {translate: "no"}, c.label || c.tag_id), ": ", h("b", {translate: "no"}, showV(c.value)), " · ", h("span", {translate: "no"}, c.requested_by), " · ",
            h("span", {class: "muted"}, `${L().t("until")} ${when(c.expires)}`)),
          h("div", {class: "muted", dir: "auto", translate: "no"}, c.reason), interlockList(c.interlocks),
          h("div", {class: "toolbar"},
            c.can_approve ? [h("button", {class: "btn primary", "data-approve": c.command_id, onclick: async () => {
              const note = prompt(L().t("Note for the record (optional)")); if (note === null) return;
              result(await api(`/api/commands/${c.command_id}/approve`, "POST", {note})); redraw();
            }}, "Approve and send"), h("button", {class: "btn", "data-reject": c.command_id, onclick: async () => {
              const note = prompt(L().t("Why is it rejected?")); if (!note) return;
              const r = await api(`/api/commands/${c.command_id}/reject`, "POST", {note}); if (!r.ok) toast(msg(r), "error"); redraw();
            }}, "Reject")] : null,
            c.can_cancel ? h("button", {class: "btn", "data-cancel": c.command_id, onclick: async () => {
              const r = await api(`/api/commands/${c.command_id}/cancel`, "POST", {}); if (!r.ok) toast(msg(r), "error"); redraw();
            }}, "Cancel") : null)))) : null,
      h("section", {class: "panel"}, h("h2", {}, "Points you may operate"),
        mine.length ? h("table", {class: "grid", id: "cmd-points"}, h("thead", {}, h("tr", {}, ["Point", "Equipment", "Now", "", "Command"].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, mine.map((p) => h("tr", {"data-tag": p.tag_id},
            h("th", {scope: "row", translate: "no"}, p.label), h("td", {translate: "no"}, pick(p, "asset_name")),
            h("td", {translate: "no", class: p.q !== null && p.q < 192 ? "bad" : ""}, `${showV(p.value)}${p.unit ? " " + p.unit : ""}`),
            h("td", {}, p.critical ? h("span", {class: "chip m-overdue"}, L().t("Critical: two people")) : null,
              p.interlocks ? h("span", {class: "chip"}, `${p.interlocks} ${L().t("interlocks")}`) : null),
            h("td", {}, p.can_command ? form(p) : h("span", {class: "muted"}, L().t("Approve only"))))))) : h("p", {class: "muted"}, "No point to operate.")),
      h("section", {class: "panel"}, h("h2", {}, "Record of commands"),
        h("table", {class: "grid compact", id: "cmd-history"}, h("thead", {}, h("tr", {}, ["When", "Point", "Value", "Asked by", "Reason", "Approved by", "Result"].map((x) => h("th", {scope: "col"}, x)))),
          h("tbody", {}, hist.data.commands.slice(0, 100).map((c) => h("tr", {"data-command": c.command_id, title: (c.error || {}).message || ""},
            h("td", {translate: "no"}, when(c.requested_at)), h("td", {translate: "no"}, c.label || c.tag_id), h("td", {translate: "no"}, showV(c.value)),
            h("td", {translate: "no"}, c.requested_by), h("td", {translate: "no", dir: "auto"}, c.reason), h("td", {translate: "no"}, (c.approval || c.rejection || {}).by || ""),
            h("td", {}, chip(c.state), c.state === "refused" || c.state === "failed" ? h("div", {class: "small muted", translate: "no"}, (c.error || {}).message) : null,
              c.state === "executed" && c.result ? h("div", {class: "small muted"}, `${L().t("Read back")}: `, h("span", {translate: "no"}, showV(c.result.readback))) : null)))))));
  }

  async function grants(root) {
    const r = await api("/api/control-grants"); if (!r.ok) throw new Error(msg(r));
    const redraw = () => grants(root);
    const list = (s) => s.split(",").map((x) => x.trim()).filter(Boolean);
    put(root, h("div", {class: "page-head"}, h("div", {}, h("a", {href: "#control", class: "small"}, "Control"), h("h1", {}, "Control grants"),
      h("p", {class: "muted"}, "Nobody may command or approve until granted here, administrators included. A person never approves their own command."))),
      h("section", {class: "panel"}, h("table", {class: "grid", id: "grants"}, h("thead", {}, h("tr", {}, ["Person", "Command", "Approve", "Sites", "Sources", "Equipment", "Granted by", ""].map((x) => h("th", {scope: "col"}, x)))),
        h("tbody", {}, r.data.grants.map((g) => h("tr", {"data-user": g.user}, h("th", {scope: "row", translate: "no"}, g.user), h("td", {}, g.command ? "✓" : ""), h("td", {}, g.approve ? "✓" : ""),
          h("td", {translate: "no"}, g.scope.sites.join(", ")), h("td", {translate: "no"}, g.scope.sources.join(", ")), h("td", {translate: "no"}, g.scope.assets.join(", ")),
          h("td", {translate: "no"}, g.granted_by), h("td", {}, h("button", {class: "btn small", onclick: async () => {
            if (!confirm(L().t("Revoke this grant?"))) return; const x = await api(`/api/control-grants/${enc(g.user)}`, "DELETE"); if (!x.ok) toast(msg(x), "error"); redraw();
          }}, "Revoke"))))))),
      h("section", {class: "panel"}, h("h2", {}, "Grant control"), h("form", {id: "grant-form", class: "form-grid", onsubmit: async (e) => {
        e.preventDefault(); const f = e.target;
        const x = await api(`/api/control-grants/${enc(f.user.value.trim())}`, "PUT", {command: f.command.checked, approve: f.approve.checked, note: f.note.value,
          scope: {sites: list(f.sites.value), sources: list(f.sources.value), assets: list(f.assets.value)}});
        if (!x.ok) { toast(msg(x), "error"); return; } redraw();
      }}, h("label", {class: "field"}, h("span", {}, "Person (user name)"), h("input", {name: "user", required: true, class: "mono"})),
        h("label", {class: "check"}, h("input", {type: "checkbox", name: "command"}), h("span", {}, "May command")),
        h("label", {class: "check"}, h("input", {type: "checkbox", name: "approve"}), h("span", {}, "May approve")),
        h("label", {class: "field"}, h("span", {}, "Sites (ids, comma-separated)"), h("input", {name: "sites", class: "mono"})),
        h("label", {class: "field"}, h("span", {}, "Sources (ids)"), h("input", {name: "sources", class: "mono"})),
        h("label", {class: "field"}, h("span", {}, "Equipment (asset ids, with everything under them)"), h("input", {name: "assets", class: "mono"})),
        h("label", {class: "field"}, h("span", {}, "Note"), h("input", {name: "note", dir: "auto"})),
        h("button", {type: "submit", class: "btn primary"}, "Save the grant"))));
  }

  window.OpcareControl = {route};
})();
