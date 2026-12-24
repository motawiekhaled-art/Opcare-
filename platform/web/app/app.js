/* Opcare technician app (roadmap 2.4): an installable web app for the phone.
     my alarms     acknowledge, put aside for a while with a reason, add a note, open a work order
     work orders   start, notes, photos (shrunk on the phone before sending), close with what was done
     scan          the QR sticker on a pump or a meter opens its card: live values, alarms, open work orders; at the
                   gate, a visitor's pass (QR or code) is checked and used once (residents' app, step 9.2)
     rounds        meter readings typed in; kept on the phone when there is no signal and sent when it comes back
   Arabic by default; the language button switches. Alerts arrive by Web Push once turned on (service worker sw.js).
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
  const clean = (kids) => kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false && k !== "");
  const add = (el, ...kids) => el.append(...clean(kids));          // Element.append(null) would show the word "null"
  const put = (el, ...kids) => el.replaceChildren(...clean(kids));
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* storage full or off */ } },
  };
  let lang = store.get("opcare-lang", null) || ((navigator.language || "ar").toLowerCase().startsWith("en") ? "en" : "ar");
  const AR = () => lang === "ar";
  const T = (en, ar) => (AR() ? ar : en);
  const pick = (o, k) => (o && ((AR() && o[k + "_ar"]) || o[k])) || "";
  const LOCALE = () => (AR() ? "ar-EG-u-nu-latn" : "en-GB");
  const time = (iso) => iso ? new Date(iso).toLocaleString(LOCALE(), {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
  const PRIO = {critical: ["Critical", "حرج"], high: ["High", "عالي"], medium: ["Medium", "متوسط"], low: ["Low", "منخفض"]};
  const STATE = {open: ["Open", "مفتوح"], in_progress: ["In progress", "قيد التنفيذ"], done: ["Done", "منتهٍ"], cancelled: ["Cancelled", "ملغى"]};
  const TABS = {alarms: ["My alarms", "إنذاراتي"], wo: ["Work orders", "أوامر العمل"], scan: ["Scan", "مسح"], rounds: ["Readings", "القراءات"]};
  const enc = encodeURIComponent;

  // ------------------------------------------------------------------ server calls; a queue for when there is no signal
  const token = () => store.get("opcare-app-token", null);
  async function api(path, method = "GET", body, raw) {
    let res;
    try {
      res = await fetch(path, {method, headers: {Authorization: `Bearer ${token()}`, ...(raw ? {"Content-Type": raw.type} : {"Content-Type": "application/json"})},
        body: raw ? raw.data : body === undefined ? undefined : JSON.stringify(body)});
    } catch (e) {
      return {status: 0, ok: false, offline: true, data: null};
    }
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    if (res.status === 401) { store.set("opcare-app-token", null); route(); }
    return {status: res.status, ok: res.ok, data, cached: res.headers.get("X-From-Cache") === "1"};
  }
  const msg = (r) => r.offline ? T("No connection. Saved on the phone; it will be sent when the signal comes back.", "لا يوجد اتصال. حُفظ على الهاتف وسيُرسل عند عودة الإشارة.")
    : (r.data?.error?.message || `HTTP ${r.status}`);
  function toast(text, kind = "ok") { const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 5000); }
  const outbox = () => store.get("opcare-app-outbox", []);
  function queue(item) { const q = outbox(); q.push({...item, at: Date.now()}); store.set("opcare-app-outbox", q); net(); }
  let flushing = false;
  async function flush() {
    if (flushing || !token()) return;
    flushing = true;
    try {
      let q = outbox();
      while (q.length) {
        const it = q[0];
        const r = await api(it.path, it.method, it.body);
        if (r.offline) break;
        q = outbox().slice(1);
        store.set("opcare-app-outbox", q);
        if (r.ok && r.data?.confirm_needed) {                 // a reading questioned by the server: ask again, on the round's page
          store.set(`opcare-app-confirm-${it.round}`, {readings: it.body.readings, warnings: r.data.warnings});
          toast(T("Some readings need a second look.", "بعض القراءات تحتاج مراجعة."), "error");
        } else if (!r.ok) toast(msg(r), "error");
        else if (it.done) toast(it.done);
      }
    } finally { flushing = false; net(); }
  }
  function net() {
    const n = outbox().length, el = $("net");
    el.hidden = navigator.onLine && n === 0;
    el.textContent = !navigator.onLine ? T("Offline", "بدون اتصال") + (n ? ` · ${n}` : "") : T(`${n} waiting`, `${n} في الانتظار`);
  }
  window.addEventListener("online", () => { net(); flush(); });
  window.addEventListener("offline", net);

  // ------------------------------------------------------------------ shell
  function shell(title) {
    document.documentElement.lang = lang; document.documentElement.dir = AR() ? "rtl" : "ltr";
    $("title").textContent = title;
    $("lang").textContent = AR() ? "EN" : "ع";
    $("lang").title = AR() ? "English" : "العربية";
    document.querySelectorAll("[data-t]").forEach((e) => { e.textContent = T(...TABS[e.dataset.t]); });
    const tab = (location.hash.slice(1).split("/")[0] || "alarms").replace(/^(asset)$/, "scan").replace(/^round$/, "rounds");
    document.querySelectorAll(".tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
    $("tabs").hidden = !token();
  }
  $("lang").addEventListener("click", () => { lang = AR() ? "en" : "ar"; store.set("opcare-lang", lang); route(); });
  window.addEventListener("hashchange", () => route());
  let timer = null;
  async function route() {
    clearInterval(timer); timer = null;
    stopCamera();
    const view = $("view");
    if (!token()) return login(view);
    const [page, arg] = location.hash.slice(1).split("/").map(decodeURIComponent);
    try {
      if (page === "wo" && arg) return await workOrder(view, Number(arg));
      if (page === "wo") return await workOrders(view);
      if (page === "scan") return await scan(view);
      if (page === "asset" && arg) return await assetCard(view, arg);
      if (page === "rounds") return await rounds(view);
      if (page === "round" && arg) return await round(view, arg);
      return await alarms(view);
    } catch (e) {
      put(view, h("div", {class: "card"}, String(e.message || e)));
    }
  }

  // ------------------------------------------------------------------ sign in
  function login(view) {
    shell("Opcare");
    const f = {u: "", p: ""};
    put(view, h("form", {class: "card login", id: "login", onsubmit: async (e) => {
      e.preventDefault();
      const res = await fetch("/api/login", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({username: f.u.trim(), password: f.p})}).catch(() => null);
      const data = res ? await res.json().catch(() => null) : null;
      if (!res || !res.ok) { toast(data?.error?.message || T("Cannot reach the server.", "تعذر الوصول إلى الخادم."), "error"); return; }
      store.set("opcare-app-token", data.token);
      store.set("opcare-app-me", {username: data.username, name: data.name, role: data.role});
      location.hash = "#alarms"; route(); flush();
    }},
      h("h1", {}, T("Sign in", "تسجيل الدخول")),
      h("label", {class: "f"}, h("span", {}, T("User name", "اسم المستخدم")), h("input", {id: "u", autocomplete: "username", required: true, oninput: (e) => { f.u = e.target.value; }})),
      h("label", {class: "f"}, h("span", {}, T("Password", "كلمة المرور")), h("input", {id: "p", type: "password", autocomplete: "current-password", required: true, oninput: (e) => { f.p = e.target.value; }})),
      h("button", {type: "submit", class: "btn primary block", id: "login-go"}, T("Sign in", "دخول"))));
  }
  const me = () => store.get("opcare-app-me", {});
  const canAct = () => ["operator", "engineer", "admin"].includes(me().role);

  // ------------------------------------------------------------------ my alarms
  let showAll = false;
  async function alarms(view) {
    shell(T("My alarms", "إنذاراتي"));
    const r = await api(`/api/my/alarms${showAll ? "?all=1" : ""}`);
    if (!r.ok && !r.data) { put(view, h("div", {class: "card"}, msg(r))); return; }
    const list = r.data.alarms;
    const unacked = list.filter((a) => !a.acked).length;
    $("badge").hidden = !unacked; $("badge").textContent = String(unacked);
    put(view, 
      h("div", {class: "seg"}, h("button", {type: "button", class: showAll ? "" : "on", onclick: () => { showAll = false; route(); }}, T("Mine", "الخاصة بي")),
        h("button", {type: "button", class: showAll ? "on" : "", id: "show-all", onclick: () => { showAll = true; route(); }}, T("All", "الكل"))),
      !r.data.mine && !showAll ? h("p", {class: "muted small"}, T("You are not in an on-call rota yet: ask the administrator to link your user to your name under Who is told.",
        "لست في جدول مناوبة بعد: اطلب من المسؤول ربط اسم المستخدم باسمك.")) : null,
      pushOffer(),
      list.length ? list.map(alarmCard) : h("div", {class: "empty", id: "no-alarms"}, T("No alarms. All is well.", "لا توجد إنذارات. كل شيء على ما يرام.")));
    timer = setInterval(() => { if (!document.hidden && !document.querySelector("form.inline")) alarms(view); }, 15000);
  }
  function alarmCard(a) {
    const box = h("div", {class: `card p-${a.priority}${a.acked ? " acked" : ""}`, "data-alarm": a.alarm_id});
    const actions = h("div", {class: "row"});
    const form = h("div");
    if (canAct()) {
      if (!a.acked) add(actions, h("button", {type: "button", class: "btn primary", "data-ack": a.alarm_id, onclick: async () => {
        const r = await api("/api/alarms-ack", "POST", {ids: [a.alarm_id]});
        if (r.offline) { queue({method: "POST", path: "/api/alarms-ack", body: {ids: [a.alarm_id]}, done: T("Acknowledged.", "تم الإقرار.")}); toast(msg(r)); return; }
        if (!r.ok) { toast(msg(r), "error"); return; }
        toast(T("Acknowledged.", "تم الإقرار.")); route();
      }}, T("Acknowledge", "إقرار")));
      add(actions, h("button", {type: "button", class: "btn", "data-shelve": a.alarm_id, onclick: () => {
        const f = {minutes: 60, reason: ""};
        put(form, h("form", {class: "inline", onsubmit: async (e) => {
          e.preventDefault();
          const r = await api(`/api/alarms/${enc(a.alarm_id)}/shelve`, "POST", f);
          if (!r.ok) { toast(msg(r), "error"); return; }
          toast(T("Put aside.", "تم التأجيل.")); route();
        }},
          h("label", {class: "f"}, h("span", {}, T("For", "لمدة")), h("select", {onchange: (e) => { f.minutes = Number(e.target.value); }},
            [[60, "1 hour", "ساعة"], [240, "4 hours", "4 ساعات"], [480, "8 hours", "8 ساعات"]].map(([m, en, ar]) => h("option", {value: m}, T(en, ar))))),
          h("label", {class: "f"}, h("span", {}, T("Reason", "السبب")), h("input", {required: true, class: "shelve-reason", placeholder: T("e.g. technician on the way", "مثال: الفني في الطريق"),
            oninput: (e) => { f.reason = e.target.value; }})),
          h("div", {class: "row end"}, h("button", {type: "button", class: "btn", onclick: () => put(form, )}, T("Cancel", "إلغاء")),
            h("button", {type: "submit", class: "btn primary", "data-shelve-go": a.alarm_id}, T("Put aside", "تأجيل")))));
        form.querySelector("input").focus();
      }}, T("Put aside…", "تأجيل…")));
      add(actions, a.work_order ? h("a", {class: "btn", href: `#wo/${a.work_order}`}, `${T("Work order", "أمر العمل")} #${a.work_order}`)
        : h("button", {type: "button", class: "btn", "data-new-wo": a.alarm_id, onclick: async () => {
          const r = await api("/api/work-orders", "POST", {alarm_id: a.alarm_id, lang});
          if (r.status === 409 && r.data?.error?.details?.[0]) { location.hash = `#wo/${r.data.error.details[0]}`; return; }
          if (!r.ok) { toast(msg(r), "error"); return; }
          location.hash = `#wo/${r.data.wo_id}`;
        }}, T("Work order", "أمر عمل")));
    }
    add(box, 
      h("div", {class: "row"}, h("span", {class: `chip p-${a.priority}`}, T(...PRIO[a.priority])), h("span", {class: "muted small"}, time(a.activated)),
        !a.active ? h("span", {class: "chip"}, T("Cleared", "زال")) : null, a.acked ? h("span", {class: "chip"}, T("Acknowledged", "تم الإقرار")) : null),
      h("div", {class: "card-title", translate: "no"}, pick(a, "message")),
      a.asset_id ? h("a", {class: "small", href: `#asset/${enc(a.asset_id)}`, translate: "no"}, pick(a, "asset_name") || a.asset_id) : null,
      actions, form);
    return box;
  }

  // ------------------------------------------------------------------ alerts on this phone (Web Push)
  function pushOffer() {
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) return null;
    if (Notification.permission === "granted" && store.get("opcare-app-push", false)) return null;
    if (Notification.permission === "denied") return h("p", {class: "muted small"}, T("Alerts are blocked for this app in the phone's settings.", "التنبيهات محظورة لهذا التطبيق في إعدادات الهاتف."));
    return h("div", {class: "card"}, h("div", {}, T("Get alarms on this phone even when the app is closed.", "استقبل الإنذارات على هذا الهاتف حتى والتطبيق مغلق.")),
      h("button", {type: "button", class: "btn primary block", id: "push-on", onclick: async (e) => {
        e.target.disabled = true;
        try {
          if (await Notification.requestPermission() !== "granted") throw new Error(T("Permission not given.", "لم يُسمح بالتنبيهات."));
          const key = (await api("/api/push/key")).data;
          const reg = await navigator.serviceWorker.ready;
          const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: b64ToBytes(key.public_key)});
          const r = await api("/api/push/subscribe", "POST", {subscription: sub.toJSON(), device: navigator.userAgent.slice(0, 120)});
          if (!r.ok) throw new Error(msg(r));
          store.set("opcare-app-push", true);
          toast(T("Alerts are on for this phone.", "تم تفعيل التنبيهات على هذا الهاتف."));
          route();
        } catch (err) { toast(String(err.message || err), "error"); e.target.disabled = false; }
      }}, T("Turn on alerts", "تفعيل التنبيهات")));
  }
  function b64ToBytes(s) {
    const b = atob((s + "===".slice((s.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(b, (c) => c.charCodeAt(0));
  }

  // ------------------------------------------------------------------ work orders
  let woFilter = "open";
  async function workOrders(view) {
    shell(T("Work orders", "أوامر العمل"));
    const q = woFilter === "mine" ? `state=open&mine=${enc(me().username || "")}` : woFilter === "open" ? "state=open" : "";
    const r = await api(`/api/work-orders?${q}`);
    if (!r.ok && !r.data) { put(view, h("div", {class: "card"}, msg(r))); return; }
    put(view, 
      h("div", {class: "seg"}, [["mine", "Mine", "الخاصة بي"], ["open", "Open", "المفتوحة"], ["all", "All", "الكل"]].map(([k, en, ar]) =>
        h("button", {type: "button", class: woFilter === k ? "on" : "", onclick: () => { woFilter = k; route(); }}, T(en, ar)))),
      canAct() ? h("button", {type: "button", class: "btn block", id: "wo-new", onclick: () => newWorkOrder(view, null)}, T("New work order", "أمر عمل جديد")) : null,
      h("div", {style: "height:8px"}),
      r.data.work_orders.length ? r.data.work_orders.map((w) => h("div", {class: `card p-${w.priority}`, "data-wo": w.wo_id},
        h("a", {class: "stretch", href: `#wo/${w.wo_id}`},
          h("div", {class: "row"}, h("b", {}, `#${w.wo_id}`), h("span", {class: `chip st-${w.state}`}, T(...STATE[w.state])), h("span", {class: "muted small"}, time(w.updated))),
          h("div", {class: "card-title", translate: "no"}, w.title),
          h("div", {class: "muted small", translate: "no"}, [pick(w, "asset_name"), w.assignee].filter(Boolean).join(" · ")))))
        : h("div", {class: "empty"}, T("No work orders.", "لا توجد أوامر عمل.")));
  }
  function newWorkOrder(view, asset) {
    shell(T("New work order", "أمر عمل جديد"));
    const f = {title: "", asset_id: asset?.asset_id || "", priority: "medium", description: ""};
    put(view, h("form", {class: "card", id: "wo-form", onsubmit: async (e) => {
      e.preventDefault();
      const r = await api("/api/work-orders", "POST", {...f, asset_id: f.asset_id || null});
      if (!r.ok) { toast(msg(r), "error"); return; }
      location.hash = `#wo/${r.data.wo_id}`;
    }},
      asset ? h("p", {translate: "no"}, h("b", {}, pick(asset, "name"))) : h("label", {class: "f"}, h("span", {}, T("Asset id (optional, or scan its sticker)", "رقم الأصل (اختياري، أو امسح الملصق)")),
        h("input", {class: "code", oninput: (e) => { f.asset_id = e.target.value.trim(); }})),
      h("label", {class: "f"}, h("span", {}, T("What is to be done", "المطلوب")), h("input", {required: true, id: "wo-title", oninput: (e) => { f.title = e.target.value; }})),
      h("label", {class: "f"}, h("span", {}, T("Priority", "الأولوية")), h("select", {onchange: (e) => { f.priority = e.target.value; }},
        Object.keys(PRIO).map((p) => h("option", {value: p, selected: p === "medium" ? true : undefined}, T(...PRIO[p]))))),
      h("label", {class: "f"}, h("span", {}, T("Details", "التفاصيل")), h("textarea", {oninput: (e) => { f.description = e.target.value; }})),
      h("div", {class: "row end"}, h("button", {type: "button", class: "btn", onclick: () => history.back()}, T("Cancel", "إلغاء")),
        h("button", {type: "submit", class: "btn primary", id: "wo-create"}, T("Create", "إنشاء")))));
  }
  async function workOrder(view, id) {
    const r = await api(`/api/work-orders/${id}`);
    if (!r.ok) { put(view, h("div", {class: "card"}, msg(r))); return; }
    const w = r.data;
    shell(`${T("Work order", "أمر العمل")} #${w.wo_id}`);
    const patch = async (body, ok) => {
      const x = await api(`/api/work-orders/${w.wo_id}`, "PATCH", body);
      if (x.offline) { queue({method: "PATCH", path: `/api/work-orders/${w.wo_id}`, body, done: ok}); toast(msg(x)); return false; }
      if (!x.ok) { toast(msg(x), "error"); return false; }
      if (ok) toast(ok);
      route(); return true;
    };
    const f = {note: "", result: w.result || ""};
    const photos = h("div", {class: "photos", id: "wo-photos"});
    for (const pid of w.photos || []) photos.append(photoImg(pid));
    const LOG = {created: ["Opened", "فُتح"], note: ["Note", "ملاحظة"], state: ["State", "الحالة"], photo: ["Photo", "صورة"], assigned: ["Assigned to", "أُسند إلى"]};
    put(view, 
      h("div", {class: `card p-${w.priority}`},
        h("div", {class: "row"}, h("span", {class: `chip st-${w.state}`, id: "wo-state"}, T(...STATE[w.state])), h("span", {class: `chip p-${w.priority}`}, T(...PRIO[w.priority]))),
        h("div", {class: "card-title", translate: "no"}, w.title),
        w.asset_id ? h("a", {href: `#asset/${enc(w.asset_id)}`, translate: "no"}, pick(w, "asset_name") || w.asset_id) : null,
        w.description ? h("p", {translate: "no"}, w.description) : null,
        h("div", {class: "muted small", translate: "no"}, `${T("Assigned to", "مُسند إلى")} ${w.assignee || "—"} · ${time(w.created)}`)),
      canAct() ? h("div", {class: "row"},
        w.state === "open" ? h("button", {type: "button", class: "btn primary", id: "wo-start", onclick: () => patch({state: "in_progress", assignee: me().username}, T("Started.", "بدأ العمل."))}, T("Start", "بدء العمل")) : null,
        w.state !== "done" && w.state !== "cancelled" && w.assignee !== me().username ? h("button", {type: "button", class: "btn", onclick: () => patch({assignee: me().username}, T("It is yours.", "أُسند إليك."))}, T("Take it", "استلام")) : null,
        ["done", "cancelled"].includes(w.state) ? h("button", {type: "button", class: "btn", onclick: () => patch({state: "open"}, T("Reopened.", "أُعيد فتحه."))}, T("Reopen", "إعادة فتح")) : null) : null,
      canAct() && !["done", "cancelled"].includes(w.state) ? h("div", {class: "card"},
        h("label", {class: "f"}, h("span", {}, T("Add a note", "أضف ملاحظة")), h("textarea", {id: "wo-note", oninput: (e) => { f.note = e.target.value; }})),
        h("div", {class: "row end"}, h("button", {type: "button", class: "btn", id: "wo-note-add", onclick: () => f.note.trim() && patch({note: f.note}, T("Note added.", "أُضيفت الملاحظة."))}, T("Add note", "إضافة"))),
        h("label", {class: "btn block", style: "display:flex;align-items:center;justify-content:center"}, T("Add a photo", "إضافة صورة"),
          h("input", {type: "file", accept: "image/*", capture: "environment", id: "wo-photo", style: "display:none", onchange: async (e) => {
            const file = e.target.files[0];
            if (!file) return;
            toast(T("Sending the photo…", "جارٍ إرسال الصورة…"));
            const blob = await shrink(file);
            const x = await api(`/api/work-orders/${w.wo_id}/photos`, "POST", undefined, {data: blob, type: blob.type});
            if (!x.ok) { toast(msg(x), "error"); return; }
            toast(T("Photo added.", "أُضيفت الصورة.")); route();
          }})),
        h("label", {class: "f"}, h("span", {}, T("What was done", "ما تم عمله")), h("textarea", {id: "wo-result", value: f.result, oninput: (e) => { f.result = e.target.value; }})),
        h("div", {class: "row end"},
          h("button", {type: "button", class: "btn warn", onclick: () => patch({state: "cancelled", note: f.note || undefined}, T("Cancelled.", "أُلغي."))}, T("Cancel job", "إلغاء الأمر")),
          h("button", {type: "button", class: "btn primary", id: "wo-done", onclick: () => {
            if (!f.result.trim()) { toast(T("Say what was done first.", "اكتب ما تم عمله أولًا."), "error"); return; }
            patch({state: "done", result: f.result}, T("Work order closed.", "أُغلق أمر العمل."));
          }}, T("Done", "تم")))) : (w.result ? h("div", {class: "card"}, h("b", {}, T("What was done", "ما تم عمله")), h("p", {translate: "no"}, w.result)) : null),
      (w.photos || []).length ? h("div", {class: "card"}, h("b", {}, T("Photos", "الصور")), photos) : null,
      h("div", {class: "card"}, h("b", {}, T("History", "السجل")), h("ul", {class: "log"}, w.log.slice().reverse().map((x) => h("li", {},
        h("span", {class: "muted small"}, `${time(x.ts)} · ${x.by} · ${T(...(LOG[x.kind] || [x.kind, x.kind]))}`), " ",
        h("span", {translate: "no"}, x.kind === "state" ? T(...(STATE[x.text] || [x.text, x.text])) : x.text || ""))))));
  }
  function photoImg(pid) {
    const img = h("img", {alt: T("Photo", "صورة"), loading: "lazy"});
    fetch(`/api/photos/${enc(pid)}`, {headers: {Authorization: `Bearer ${token()}`}}).then((r) => r.ok ? r.blob() : null)
      .then((b) => { if (b) { img.src = URL.createObjectURL(b); img.onclick = () => window.open(img.src); } }).catch(() => {});
    return img;
  }
  async function shrink(file, max = 1600) {
    // phones take 4,000-pixel photos of 5 MB; 1,600 pixels is plenty to show a broken part, and sends in seconds on 3G
    try {
      const bmp = await createImageBitmap(file);
      const s = Math.min(1, max / Math.max(bmp.width, bmp.height));
      const c = document.createElement("canvas");
      c.width = Math.round(bmp.width * s); c.height = Math.round(bmp.height * s);
      c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
      return await new Promise((ok) => c.toBlob((b) => ok(b || file), "image/jpeg", 0.82));
    } catch (e) { return file; }
  }

  // ------------------------------------------------------------------ scan a QR sticker; the asset card
  let stream = null, scanning = false;
  function stopCamera() { scanning = false; if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; } }
  async function scan(view) {
    shell(T("Scan a sticker", "مسح الملصق"));
    const box = h("div", {class: "scan"});
    const search = {q: ""};
    const results = h("div");
    const passOut = h("div", {id: "pass-result"});
    async function checkPass(code) {
      const r = await api("/api/gate/passes/check", "POST", {code});
      if (!r.ok) { put(passOut, h("div", {class: "card"}, msg(r))); return; }
      const p = r.data;
      const why = {"already used": T("Already used", "استُخدم من قبل"), "unknown pass": T("Unknown pass", "تصريح غير معروف"),
        "not valid at this time": T("Not valid at this time", "غير صالح في هذا الوقت"), "cancelled by the resident": T("Cancelled by the resident", "ألغاه الساكن")}[p.why] || p.why;
      put(passOut, h("div", {class: `card ${p.valid ? "ok" : "bad"}`, "data-pass-valid": String(p.valid)},
        h("h2", {}, p.valid ? T("Let the visitor in", "اسمح بدخول الزائر") : T("Do not let in", "لا تسمح بالدخول")), p.valid ? null : h("p", {}, why),
        p.visitor ? h("p", {}, h("b", {}, p.visitor), p.plate ? ` · ${p.plate}` : "") : null,
        p.villa_name ? h("p", {class: "muted"}, `${T("To", "إلى")} ${p.villa_name} · ${T("pass from", "تصريح من")} ${p.by || ""}`) : null));
    }
    const PASS = /\b([A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4})\b/;
    put(view, box, passOut,
      h("form", {class: "card", id: "pass-check", onsubmit: (e) => { e.preventDefault(); const v = e.target.querySelector("input").value.trim(); if (v) checkPass(v); }},
        h("label", {class: "f"}, h("span", {}, T("Visitor pass code", "رمز تصريح الزائر")), h("input", {id: "pass-code", autocapitalize: "characters", dir: "ltr", placeholder: "XXXX-XXXX-XXXX"})),
        h("button", {type: "submit", class: "btn block"}, T("Check the pass", "تحقق من التصريح"))),
      h("form", {class: "card", id: "asset-search", onsubmit: async (e) => {
        e.preventDefault();
        const q = search.q.trim().toLowerCase();
        if (!q) return;
        const r = await api("/api/assets");
        const all = (r.data?.assets || []).filter((a) => a.asset_id.includes(q) || a.name.toLowerCase().includes(q) || (a.name_ar || "").includes(search.q.trim())).slice(0, 30);
        put(results, ...(all.length ? all.map((a) => h("a", {class: "card stretch", href: `#asset/${enc(a.asset_id)}`, "data-asset": a.asset_id},
          h("div", {class: "card-title", translate: "no"}, pick(a, "name")), h("div", {class: "code muted"}, a.asset_id))) : [h("p", {class: "muted"}, T("Nothing found.", "لا توجد نتائج."))]));
      }},
        h("label", {class: "f"}, h("span", {}, T("Or find it by name or number", "أو ابحث بالاسم أو الرقم")), h("input", {id: "asset-q", type: "search", oninput: (e) => { search.q = e.target.value; }})),
        h("button", {type: "submit", class: "btn block"}, T("Find", "بحث"))),
      results);
    if (!("BarcodeDetector" in window) || !navigator.mediaDevices?.getUserMedia) {
      add(box, h("p", {class: "muted small"}, T("This phone's browser cannot read QR codes here: use the phone's camera app on the sticker, or search below.",
        "متصفح هذا الهاتف لا يقرأ رموز QR هنا: استخدم تطبيق الكاميرا على الملصق، أو ابحث بالأسفل.")));
      return;
    }
    const video = h("video", {playsinline: true, muted: true, autoplay: true});
    add(box, video);
    try {
      stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: "environment"}});
      video.srcObject = stream;
      const det = new window.BarcodeDetector({formats: ["qr_code"]});
      scanning = true;
      const loop = async () => {
        if (!scanning) return;
        try {
          const codes = await det.detect(video);
          const hit = codes.map((c) => c.rawValue.match(/#asset\/([^/?#]+)/)).find(Boolean);
          if (hit) { stopCamera(); location.hash = `#asset/${hit[1]}`; return; }
          const pass = codes.map((c) => String(c.rawValue).toUpperCase().match(PASS)).find(Boolean);
          if (pass) { stopCamera(); checkPass(pass[1]); return; }
        } catch (e) { /* frame not ready */ }
        setTimeout(loop, 250);
      };
      loop();
    } catch (e) {
      put(box, h("p", {class: "muted small"}, T("The camera is not available.", "الكاميرا غير متاحة.")));
    }
  }
  async function assetCard(view, aid) {
    const r = await api(`/api/assets/${enc(aid)}/card`);
    if (!r.ok) { put(view, h("div", {class: "card"}, msg(r))); return; }
    const a = r.data;
    shell(pick(a, "name"));
    const fmtv = (x) => x.v === null || x.v === undefined ? "—" : typeof x.v === "boolean" ? T(x.v ? "Yes" : "No", x.v ? "نعم" : "لا")
      : typeof x.v === "number" ? `${Math.abs(x.v) >= 100 ? x.v.toFixed(0) : +x.v.toFixed(2)}${x.unit ? " " + x.unit : ""}` : String(x.v);
    put(view, 
      h("div", {class: "card", "data-asset-card": a.asset_id},
        h("div", {class: "muted small", translate: "no"}, a.path.map((p) => pick(p, "name")).join(" › ")),
        h("h1", {translate: "no"}, pick(a, "name")), h("div", {class: "code muted"}, a.asset_id)),
      a.alarms.length ? h("div", {}, h("h2", {}, T("Alarms", "الإنذارات")), a.alarms.map(alarmCard)) : null,
      a.values.length ? h("div", {class: "card"}, h("b", {}, T("Now", "الآن")), h("div", {class: "vals", id: "asset-values"}, a.values.map((x) => [
        h("span", {class: "small", translate: "no"}, x.role.replace(/_/g, " ")), h("span", {class: `v${x.q !== undefined && x.q < 192 ? " muted" : ""}`, translate: "no"}, fmtv(x))]))) : null,
      a.work_orders.length ? h("div", {class: "card"}, h("b", {}, T("Open work orders", "أوامر عمل مفتوحة")), a.work_orders.map((w) =>
        h("div", {}, h("a", {href: `#wo/${w.wo_id}`, translate: "no"}, `#${w.wo_id} ${w.title}`), " ", h("span", {class: `chip st-${w.state}`}, T(...STATE[w.state]))))) : null,
      canAct() ? h("button", {type: "button", class: "btn primary block", id: "asset-new-wo", onclick: () => newWorkOrder(view, a)}, T("New work order for this", "أمر عمل لهذا الأصل")) : null,
      Object.keys(a.attrs).length ? h("div", {class: "card"}, h("b", {}, T("Details", "البيانات")), h("div", {class: "vals"}, Object.entries(a.attrs).map(([k, v]) => [
        h("span", {class: "small", translate: "no"}, k), h("span", {class: "v", translate: "no"}, String(v))]))) : null,
      a.children.length ? h("div", {class: "card"}, h("b", {}, T("Inside", "يتضمن")), a.children.map((c) =>
        h("div", {}, h("a", {href: `#asset/${enc(c.asset_id)}`, translate: "no"}, pick(c, "name"))))) : null);
    timer = setInterval(async () => {
      if (document.hidden) return;
      const x = await api(`/api/assets/${enc(aid)}/card`);
      const vals = $("asset-values");
      if (x.ok && vals) put(vals, ...x.data.values.flatMap((v) => [h("span", {class: "small", translate: "no"}, v.role.replace(/_/g, " ")),
        h("span", {class: "v", translate: "no"}, fmtv(v))]));
    }, 10000);
  }

  // ------------------------------------------------------------------ meter rounds
  async function rounds(view) {
    shell(T("Readings", "القراءات"));
    const r = await api("/api/rounds");
    if (!r.ok && !r.data) { put(view, h("div", {class: "card"}, msg(r))); return; }
    put(view, r.data.rounds.length ? r.data.rounds.map((x) => h("a", {class: "card stretch", href: `#round/${enc(x.round_id)}`, "data-round": x.round_id},
      h("div", {class: "card-title", translate: "no"}, pick(x, "name")), h("div", {class: "muted small"}, `${x.points.length} ${T("readings", "قراءة")}`)))
      : h("div", {class: "empty"}, T("No meter rounds defined yet.", "لا توجد جولات قراءة بعد.")));
  }
  async function round(view, rid) {
    const r = await api(`/api/rounds/${enc(rid)}`);
    if (!r.ok) { put(view, h("div", {class: "card"}, msg(r))); return; }
    const rd = r.data;
    shell(pick(rd, "name"));
    const draft = store.get(`opcare-app-round-${rid}`, {});
    const pending = store.get(`opcare-app-confirm-${rid}`, null);
    const save = () => store.set(`opcare-app-round-${rid}`, draft);
    const warn = h("div");
    const send = async (confirm, readings) => {
      const body = {confirm, readings};
      const x = await api(`/api/rounds/${enc(rid)}/readings`, "POST", body);
      if (x.offline) {
        queue({method: "POST", path: `/api/rounds/${enc(rid)}/readings`, body, round: rid, done: T("Readings sent.", "أُرسلت القراءات.")});
        store.set(`opcare-app-round-${rid}`, {}); toast(msg(x)); route(); return;
      }
      if (!x.ok) { toast(msg(x), "error"); return; }
      if (x.data.confirm_needed) {
        store.set(`opcare-app-confirm-${rid}`, {readings, warnings: x.data.warnings});
        route(); return;
      }
      store.set(`opcare-app-round-${rid}`, {}); store.set(`opcare-app-confirm-${rid}`, null);
      toast(T(`${x.data.saved} reading(s) saved.`, `حُفظت ${x.data.saved} قراءة.`)); route();
    };
    if (pending) add(warn, h("div", {class: "warnbox", id: "round-warnings"},
      h("b", {}, T("Please check these again:", "من فضلك راجع هذه القراءات:")), h("ul", {}, pending.warnings.map((w) => h("li", {translate: "no"}, w.text))),
      h("div", {class: "row end"}, h("button", {type: "button", class: "btn", onclick: () => { store.set(`opcare-app-confirm-${rid}`, null); route(); }}, T("Correct them", "تصحيح")),
        h("button", {type: "button", class: "btn primary", id: "round-confirm", onclick: () => send(true, pending.readings)}, T("They are right, save", "صحيحة، احفظ")))));
    put(view, warn,
      h("form", {id: "round-form", onsubmit: (e) => {
        e.preventDefault();
        const readings = rd.points.filter((p) => (draft[p.tag_id]?.value ?? "") !== "").map((p) => ({tag_id: p.tag_id, value: draft[p.tag_id].value, note: draft[p.tag_id].note || undefined,
          ts: new Date(draft[p.tag_id].at || Date.now()).toISOString(), client_id: `${p.tag_id}@${draft[p.tag_id].at || Date.now()}@${me().username || ""}`}));
        if (!readings.length) { toast(T("Nothing typed in.", "لم تُدخل أي قراءة."), "error"); return; }
        send(false, readings);
      }},
        rd.points.map((p) => h("div", {class: "card", "data-point": p.tag_id},
          h("div", {class: "card-title", translate: "no"}, pick(p, "label")),
          p.asset_id ? h("div", {class: "muted small", translate: "no"}, pick(p, "asset_name") || p.asset_id) : null,
          h("div", {class: "muted small"}, T("Last", "آخر قراءة"), ": ", h("span", {class: "code"}, p.last ? `${p.last.v} ${p.unit || ""}` : "—"), p.last?.ts ? ` · ${time(p.last.ts)}` : ""),
          h("label", {class: "f"}, h("span", {}, `${T("Reading", "القراءة")}${p.unit ? ` (${p.unit})` : ""}`),
            h("input", {inputmode: "decimal", autocomplete: "off", value: draft[p.tag_id]?.value ?? "", "data-reading": p.tag_id,
              oninput: (e) => { draft[p.tag_id] = {...(draft[p.tag_id] || {}), value: e.target.value, at: Date.now()}; save(); }})),
          h("input", {placeholder: T("Note (optional)", "ملاحظة (اختياري)"), value: draft[p.tag_id]?.note ?? "",
            oninput: (e) => { draft[p.tag_id] = {...(draft[p.tag_id] || {}), note: e.target.value}; save(); }}))),
        h("button", {type: "submit", class: "btn primary block", id: "round-send"}, T("Save readings", "حفظ القراءات")),
        h("p", {class: "muted small"}, T("What you type is kept on the phone until it is sent.", "ما تكتبه يبقى محفوظًا على الهاتف حتى يُرسل."))));
  }

  // ------------------------------------------------------------------ start
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/app/sw.js", {scope: "/app/"}).catch(() => {});
    navigator.serviceWorker.addEventListener("message", (e) => { if (e.data?.type === "push") route(); });
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { flush(); } });
  net();
  route();
  flush();
  window.OpcareApp = {flush, outbox, route};
})();
