/* Opcare DAQ – Assistant tab (roadmap 6.3): ask about the site in plain Arabic or English. Each answer shows the
   platform data it came from (the tools it used) and whether every number in it was found in that data; people mark
   answers right or wrong. Administrators choose the model (Claude, or an on-premise server). Plain JavaScript. */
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
  async function api(path, method = "GET", body) {
    const res = await fetch(path, {method, headers: {"Authorization": `Bearer ${token()}`, "Content-Type": "application/json"}, body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    return {status: res.status, ok: res.ok, data};
  }
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + (m.endsWith(".") ? "" : "."); };
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000); }
  const ROLES = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const can = (role) => (ROLES[window.opcareMe?.role] || 0) >= ROLES[role];
  const T = (s) => (window.OpcareI18n?.t || ((x) => x))(s);
  const TOOL = {now: "Time and shifts", find: "Equipment and tags", latest: "Latest values", history: "History", alarms_active: "Active alarms", alarm_history: "Alarm journal",
    work_orders: "Work orders", maintenance_due: "Maintenance due", insights: "Insights", failure_risk: "Failure risk", energy_usage: "Energy use", carbon: "Carbon",
    oee: "OEE", shift_logbook: "Shift logbook"};
  const EXAMPLES = ["Which alarms are active now?", "What was tank 1's lowest level yesterday?", "Which equipment is at high failure risk, and why?",
    "كم استهلكت محطة الضخ من الكهرباء هذا الأسبوع؟", "What happened on the security shift last night?"];
  const st = {conv: null, turns: []};

  async function route(hash) {
    const root = $("view-assistant");
    if (!window.opcareMe) { const r = await api("/api/me"); if (r.ok) window.opcareMe = r.data; }
    if (hash === "#assistant-settings") return settings(root);
    return chat(root);
  }

  const head = () => h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Assistant"),
    h("p", {class: "muted"}, "Ask about the site in plain words, in Arabic or English. Answers come from the platform's own data, with the sources they used; the assistant only reads and never operates anything.")),
    can("engineer") ? h("a", {class: "btn small", href: "#assistant-settings", id: "as-settings-link"}, "Settings") : null);

  function turnView(t) {
    const fb = async (v) => {
      const x = await api(`/api/assistant/conversations/${encodeURIComponent(st.conv)}/turns/${encodeURIComponent(t.id)}/feedback`, "POST", {verdict: v});
      if (!x.ok) { toast(msg(x), "error"); return; } t.feedback = x.data.feedback; render();
    };
    return h("li", {class: "as-turn", "data-id": t.id},
      h("p", {class: "as-q", dir: "auto"}, t.question),
      h("div", {class: "as-answer", dir: "auto"}, t.answer),
      h("p", {class: "as-meta small"},
        t.verified ? h("span", {class: "chip as-verified"}, T("Every number checked against the data")) :
          h("span", {class: "chip as-unverified"}, T("Not found in the data:"), " ", h("span", {translate: "no"}, (t.unverified || []).join(", "))),
        " ", h("span", {class: "as-sources muted"}, (t.tools || []).length ? [T("Sources:"), " ", [...new Set(t.tools.map((x) => T(TOOL[x.tool] || x.tool)))].join(" · ")] : T("No data used")),
        " ", h("span", {class: "muted", translate: "no"}, `${t.seconds} s`)),
      t.feedback ? h("p", {class: "small as-fb-done"}, T(t.feedback.verdict === "right" ? "Marked right" : "Marked wrong")) :
        h("p", {class: "as-fb"}, h("button", {type: "button", class: "btn small", "data-v": "right", onclick: () => fb("right")}, "Right"),
          h("button", {type: "button", class: "btn small", "data-v": "wrong", onclick: () => fb("wrong")}, "Wrong")));
  }

  let root0 = null;
  function render() {
    const list = $("as-turns");
    if (list) put(list, st.turns.map(turnView));
  }

  async function chat(root) {
    root0 = root;
    const s = can("engineer") ? await api("/api/assistant/settings") : null;
    put(root, head(),
      s && s.ok && !s.data.ready ? h("section", {class: "panel warn", id: "as-not-ready"}, h("p", {}, "No language model is set up yet. An administrator chooses Claude (with its API key in the secret named in the settings) or an on-premise server in Settings.")) : null,
      h("section", {class: "panel"},
        h("ol", {class: "as-turns", id: "as-turns"}),
        h("form", {id: "as-form", onsubmit: async (e) => {
          e.preventDefault();
          const q = $("as-q").value.trim(); if (!q) return;
          const btn = $("as-send"); btn.disabled = true; btn.textContent = T("Thinking…");
          const x = await api("/api/assistant/ask", "POST", {question: q, conversation: st.conv});
          btn.disabled = false; btn.textContent = T("Ask");
          if (!x.ok) { toast(msg(x), "error"); return; }
          st.conv = x.data.conversation; st.turns.push(x.data); $("as-q").value = ""; render();
        }},
          h("label", {class: "field"}, h("span", {}, "Your question"), h("textarea", {id: "as-q", rows: 2, dir: "auto", maxlength: 2000, required: true})),
          h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "as-send"}, "Ask"),
            h("button", {type: "button", class: "btn small", id: "as-new", onclick: () => { st.conv = null; st.turns = []; render(); }}, "New conversation"))),
        h("p", {class: "muted small"}, T("For example:"), " ", EXAMPLES.map((q) => h("button", {type: "button", class: "chip-tab", dir: "auto", onclick: () => { $("as-q").value = q; $("as-q").focus(); }}, q)))));
    render();
  }

  async function settings(root) {
    const r = await api("/api/assistant/settings"); if (!r.ok) throw new Error(msg(r));
    const s = r.data, admin = can("admin");
    put(root, head(), h("section", {class: "panel"}, h("h2", {}, "Language model"),
      h("p", {class: "muted"}, s.ready ? [T("Ready:"), " ", h("b", {translate: "no"}, s.model_name)] : T("Not ready: choose a model and give its key or server.")),
      h("form", {id: "as-settings", class: "form-grid", onsubmit: async (e) => {
        e.preventDefault(); const f = e.target;
        const fallback = f.fb_provider.value ? {provider: f.fb_provider.value, model: f.fb_model.value, base_url: f.fb_base_url.value, api_key_secret: f.fb_api_key_secret.value} : null;
        const x = await api("/api/assistant/settings", "PUT", {enabled: f.enabled.checked, provider: f.provider.value, model: f.model.value, base_url: f.base_url.value,
          api_key_secret: f.api_key_secret.value, max_steps: Number(f.max_steps.value), fallback});
        if (!x.ok) { toast(msg(x), "error"); return; } toast(T("Saved.")); settings(root);
      }},
        h("label", {class: "check"}, h("input", {type: "checkbox", name: "enabled", checked: s.enabled ? "checked" : null, disabled: !admin}), h("span", {}, "Assistant on")),
        h("label", {class: "field"}, h("span", {}, "Model"), h("select", {name: "provider", disabled: !admin},
          [["anthropic", "Claude (Anthropic API)"], ["openai", "On-premise or other server (OpenAI-compatible)"]].map(([v, l]) => h("option", {value: v, selected: s.provider === v ? "selected" : null}, T(l))))),
        h("label", {class: "field"}, h("span", {}, "Model name"), h("input", {name: "model", value: s.model, disabled: !admin, translate: "no"})),
        h("label", {class: "field"}, h("span", {}, "Server address"), h("input", {name: "base_url", value: s.base_url, disabled: !admin, translate: "no", placeholder: "https://api.anthropic.com · http://10.0.0.5:8000/v1"})),
        h("label", {class: "field"}, h("span", {}, "Secret holding the API key"), h("input", {name: "api_key_secret", value: s.api_key_secret, disabled: !admin, translate: "no"})),
        h("label", {class: "field"}, h("span", {}, "Most tool rounds per answer"), h("input", {name: "max_steps", type: "number", min: 1, max: 15, value: s.max_steps, disabled: !admin})),
        // the second model, used when the first cannot be reached: the site's own server behind the cloud, or the other way round
        h("h3", {class: "span-all"}, "Fallback model"),
        h("p", {class: "muted small span-all"}, "Used when the model above cannot be reached: for example the site's own server when the internet is down."),
        h("label", {class: "field"}, h("span", {}, "Fallback"), h("select", {name: "fb_provider", id: "as-fb-provider", disabled: !admin},
          [["", "None"], ["openai", "On-premise or other server (OpenAI-compatible)"], ["anthropic", "Claude (Anthropic API)"]].map(([v, l]) => h("option", {value: v, selected: (s.fallback?.provider || "") === v ? "selected" : null}, T(l))))),
        h("label", {class: "field"}, h("span", {}, "Model name"), h("input", {name: "fb_model", value: s.fallback?.model || "", disabled: !admin, translate: "no"})),
        h("label", {class: "field"}, h("span", {}, "Server address"), h("input", {name: "fb_base_url", value: s.fallback?.base_url || "", disabled: !admin, translate: "no", placeholder: "http://10.0.0.5:8000/v1"})),
        h("label", {class: "field"}, h("span", {}, "Secret holding the API key"), h("input", {name: "fb_api_key_secret", value: s.fallback?.api_key_secret || "", disabled: !admin, translate: "no"})),
        admin ? h("div", {class: "toolbar"}, h("button", {type: "submit", class: "btn primary", id: "as-save"}, "Save")) : h("p", {class: "muted small"}, "Only an administrator changes these.")),
      h("p", {class: "muted small"}, "The key itself is kept as a platform secret (Admin › Secrets), never in these settings. With an on-premise server nothing leaves the site."),
      h("h2", {}, "What it can read"), h("p", {class: "small"}, s.tools.map((t) => T(TOOL[t] || t)).join(" · "))));
  }

  window.OpcareAssistant = {route};
})();
