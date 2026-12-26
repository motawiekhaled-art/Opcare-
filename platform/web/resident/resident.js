/* Opcare residents' app (roadmap step 9.2): the villa's meters, leak alerts, service requests, visitor passes, the
   owners' association's notices, and its charges, paid by card or wallet (Paymob) or at Fawry. Arabic first; English
   with the button at the top. Sign in with a phone code or with e-mail and password (after the association's
   invitation). The same file runs in the store apps (apps/residents, Capacitor): there native.js sets
   window.OPCARE_BASE to the compound's server and window.OpcareNative for push, the payment page and files. */
(() => {
  "use strict";
  if (window.OPCARE_HOLD) return;                // the store app is asking for the compound's address first
  const BASE = window.OPCARE_BASE || "";         // "" in the browser: the page comes from the compound's server
  const NATIVE = window.OpcareNative || null;
  const ASSET = NATIVE ? "" : "/resident/";
  const W = {
    ar: {home: "فيلتي", alerts: "التنبيهات", requests: "الطلبات", passes: "التصاريح", notices: "الإعلانات", signin: "تسجيل الدخول",
      phone: "رقم الهاتف المسجّل", send_code: "أرسل الرمز", code: "الرمز", enter: "دخول", or_email: "أو بالبريد الإلكتروني وكلمة المرور",
      email: "البريد الإلكتروني", password: "كلمة المرور", code_sent: "إن كان الرقم مسجّلًا لفيلا فالرمز في الطريق.", set_pw: "عيّن كلمة المرور",
      electricity: "الكهرباء", water: "المياه", gas: "الغاز", today: "اليوم", this_month: "هذا الشهر", last_month: "الشهر الماضي", last30: "آخر 30 يومًا",
      power_now: "القدرة الآن", leak_now: "مؤشر التسريب في العداد نشط", no_alerts: "لا توجد تنبيهات.", new_request: "طلب جديد",
      what: "ما المشكلة؟", details: "التفاصيل", photo: "صورة (اختياري)", send: "إرسال", no_requests: "لا توجد طلبات.",
      st_requested: "مُرسل", st_open: "قيد المعالجة", st_in_progress: "جارٍ العمل", st_done: "تم", st_cancelled: "أُلغي",
      new_pass: "تصريح زائر جديد", visitor: "اسم الزائر", plate: "رقم السيارة (اختياري)", day: "اليوم", hours: "المدة (ساعات)", make: "أنشئ التصريح",
      valid: "صالح", used: "استُخدم", expired: "انتهى", cancel: "إلغاء", show_at_gate: "اعرض هذا الرمز على البوابة", no_passes: "لا توجد تصاريح.",
      no_notices: "لا توجد إعلانات.", settings: "الإعدادات", alerts_on: "فعّل التنبيهات على هذا الهاتف", alerts_ok: "التنبيهات مفعّلة.",
      signout: "تسجيل الخروج", old_pw: "كلمة المرور الحالية", new_pw: "كلمة المرور الجديدة", saved: "تم الحفظ.", mark_read: "قرأته", sent: "تم الإرسال.", privacy: "سياسة الخصوصية",
      charges: "المدفوعات", st_due: "مستحق", st_paid: "مدفوع", due_by: "الاستحقاق", pay_card: "ادفع بالبطاقة أو المحفظة", pay_fawry: "ادفع في فوري",
      fawry_ref: "الرقم المرجعي لفوري", fawry_how: "ادفع هذا الرقم في أي منفذ فوري أو تطبيق بنك أو محفظة قبل:", receipt: "الإيصال", no_charges: "لا توجد مطالبات.",
      total_due: "إجمالي المستحق", paid_on: "دُفع في", via_paymob: "بطاقة/محفظة", via_fawry: "فوري", via_office: "مكتب الإدارة", no_gateway: "ادفع في مكتب الإدارة.",
      checking: "جارٍ التحقق من الدفع…", change_compound: "تغيير المجمع"},
    en: {home: "My villa", alerts: "Alerts", requests: "Requests", passes: "Passes", notices: "Notices", signin: "Sign in",
      phone: "Your registered phone number", send_code: "Send the code", code: "Code", enter: "Sign in", or_email: "Or with e-mail and password",
      email: "E-mail", password: "Password", code_sent: "If the number is registered for a villa, a code is on its way.", set_pw: "Set your password",
      electricity: "Electricity", water: "Water", gas: "Gas", today: "Today", this_month: "This month", last_month: "Last month", last30: "Last 30 days",
      power_now: "Power now", leak_now: "The meter's leak flag is on", no_alerts: "No alerts.", new_request: "New request",
      what: "What is wrong?", details: "Details", photo: "Photo (optional)", send: "Send", no_requests: "No requests yet.",
      st_requested: "Sent", st_open: "Being handled", st_in_progress: "Work in progress", st_done: "Done", st_cancelled: "Cancelled",
      new_pass: "New visitor pass", visitor: "Visitor's name", plate: "Car plate (optional)", day: "Day", hours: "For (hours)", make: "Make the pass",
      valid: "Valid", used: "Used", expired: "Expired", cancel: "Cancel", show_at_gate: "Show this code at the gate", no_passes: "No passes.",
      no_notices: "No notices.", settings: "Settings", alerts_on: "Turn on alerts on this phone", alerts_ok: "Alerts are on.",
      signout: "Sign out", old_pw: "Current password", new_pw: "New password", saved: "Saved.", mark_read: "Mark as read", sent: "Sent.", privacy: "Privacy policy",
      charges: "Payments", st_due: "Due", st_paid: "Paid", due_by: "Due", pay_card: "Pay by card or wallet", pay_fawry: "Pay at Fawry",
      fawry_ref: "Fawry reference number", fawry_how: "Pay this number at any Fawry outlet, bank app or wallet before:", receipt: "Receipt", no_charges: "No charges.",
      total_due: "Total due", paid_on: "Paid on", via_paymob: "card/wallet", via_fawry: "Fawry", via_office: "management office", no_gateway: "Pay at the management office.",
      checking: "Checking the payment…", change_compound: "Change compound"},
  };
  let lang = (() => { try { return localStorage.getItem("opcare-resident-lang") || "ar"; } catch (e) { return "ar"; } })();
  const t = (k) => W[lang][k] || k;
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
  const store = {get: (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } }, set: (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) { /* private mode */ } }};
  const token = () => store.get("opcare-resident-token");
  async function api(path, method = "GET", body) {
    const res = await fetch(BASE + path, {method, headers: {"Authorization": `Bearer ${token() || ""}`, "Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await res.json(); } catch (e) { data = null; }
    if (res.status === 401 && !path.includes("/login") && path !== "/api/resident/invite") { store.set("opcare-resident-token", null); route(); }
    return {status: res.status, ok: res.ok, data};
  }
  function toast(text, kind = "ok") { const x = $("toast"); x.textContent = text; x.dataset.kind = kind; x.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => { x.hidden = true; }, 5000); }
  const err = (r) => r.data?.error?.message || `HTTP ${r.status}`;
  const num = (v, d = 1) => v === null || v === undefined ? "—" : Number(v).toLocaleString(lang === "ar" ? "ar-EG" : "en-GB", {maximumFractionDigits: d});
  const when = (ms) => ms ? new Date(ms).toLocaleString(lang === "ar" ? "ar-EG" : "en-GB", {dateStyle: "medium", timeStyle: "short"}) : "—";
  const pick = (x, k) => (lang === "ar" && x[`${k}_ar`]) || x[k] || "";
  const view = () => ({replaceChildren: (...kids) => $("view").replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false))});

  function applyLang() {
    document.documentElement.lang = lang; document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
    $("lang").textContent = lang === "ar" ? "EN" : "ع";
    document.querySelectorAll("[data-t]").forEach((e) => { e.textContent = t(e.dataset.t); });
  }
  $("lang").addEventListener("click", () => { lang = lang === "ar" ? "en" : "ar"; store.set("opcare-resident-lang", lang); applyLang(); route(); });

  // ------------------------------------------------------------------ sign-in
  function signin() {
    $("tabs").hidden = true; $("title").textContent = "Opcare";
    const inv = location.hash.match(/invite=([\w-]+)/);
    if (inv) {
      const f = h("form", {class: "card"}, h("h2", {}, t("set_pw")), h("label", {}, t("password")), h("input", {name: "pw", type: "password", autocomplete: "new-password", required: true}),
        h("button", {class: "btn primary", type: "submit"}, t("enter")));
      f.addEventListener("submit", async (e) => { e.preventDefault(); const r = await api("/api/resident/invite", "POST", {token: inv[1], password: f.pw.value});
        if (!r.ok) { toast(err(r), "error"); return; } done(r.data); });
      view().replaceChildren(h("div", {class: "brand-logo"}, h("img", {src: `${ASSET}logo.png`, alt: "Opcare Smart Services"})), f); return;
    }
    const p = h("form", {class: "card", id: "r-phone"}, h("h2", {}, t("signin")), h("label", {}, t("phone")),
      h("input", {name: "phone", type: "tel", inputmode: "tel", autocomplete: "tel", dir: "ltr", required: true, placeholder: "+20…"}),
      h("button", {class: "btn primary", type: "submit"}, t("send_code")),
      h("div", {id: "r-code", hidden: true}, h("label", {}, t("code")), h("input", {name: "code", inputmode: "numeric", autocomplete: "one-time-code", dir: "ltr", maxlength: 6}),
        h("button", {class: "btn primary", type: "button", id: "r-verify"}, t("enter"))));
    p.addEventListener("submit", async (e) => { e.preventDefault(); const r = await api("/api/resident/login/code", "POST", {phone: p.phone.value});
      if (!r.ok) { toast(err(r), "error"); return; } toast(t("code_sent")); $("r-code").hidden = false; p.code.focus(); });
    const em = h("form", {class: "card", id: "r-email"}, h("h2", {}, t("or_email")), h("label", {}, t("email")), h("input", {name: "email", type: "email", autocomplete: "email", dir: "ltr", required: true}),
      h("label", {}, t("password")), h("input", {name: "password", type: "password", autocomplete: "current-password", required: true}), h("button", {class: "btn", type: "submit"}, t("enter")));
    em.addEventListener("submit", async (e) => { e.preventDefault(); const r = await api("/api/resident/login/password", "POST", {email: em.email.value, password: em.password.value});
      if (!r.ok) { toast(err(r), "error"); return; } done(r.data); });
    view().replaceChildren(h("div", {class: "brand-logo"}, h("img", {src: `${ASSET}logo.png`, alt: "Opcare Smart Services"})), p, em);
    $("r-verify").addEventListener("click", async () => { const r = await api("/api/resident/login/verify", "POST", {phone: p.phone.value, code: p.code.value});
      if (!r.ok) { toast(err(r), "error"); return; } done(r.data); });
  }
  function done(d) {
    store.set("opcare-resident-token", d.token);
    if (d.resident?.language && !store.get("opcare-resident-lang")) { lang = d.resident.language; applyLang(); }
    location.hash = "#home"; route();
  }

  // ------------------------------------------------------------------ screens
  async function home() {
    const [me, m] = await Promise.all([api("/api/resident/me"), api("/api/resident/meters")]);
    if (!me.ok) return;
    $("title").textContent = `${me.data.villa_name || me.data.villa} · ${pick(me.data, "site_name")}`;
    store.set("opcare-resident-title", JSON.stringify(me.data));
    const cards = (m.data?.meters || []).map((x) => {
      const max = Math.max(...x.days.map((d) => d.use), 0.001);
      return h("div", {class: "card", "data-meter": x.meter}, h("h2", {}, t(x.meter)),
        h("div", {class: "row"}, h("div", {}, h("div", {class: "muted"}, t("today")), h("div", {class: "big"}, num(x.today)), h("div", {class: "muted"}, x.unit)),
          h("div", {}, h("div", {class: "muted"}, t("this_month")), h("div", {class: "big"}, num(x.this_month, 0))),
          h("div", {}, h("div", {class: "muted"}, t("last_month")), h("div", {class: "big"}, num(x.last_month, 0)))),
        x.days.length ? [h("div", {class: "muted"}, t("last30")), h("div", {class: "bars", role: "img", "aria-label": t("last30")}, x.days.map((d) => h("span", {style: `height:${Math.round(100 * d.use / max)}%`, title: `${d.day}: ${num(d.use, 2)} ${x.unit}`})))] : null);
    });
    view().replaceChildren(
      m.data?.leak_flag ? h("div", {class: "card alert"}, h("b", {}, t("leak_now"))) : null,
      m.data?.power_kw !== undefined ? h("div", {class: "card"}, h("div", {class: "muted"}, t("power_now")), h("div", {class: "big"}, `${num(m.data.power_kw, 2)} kW`)) : null,
      ...cards, settings(me.data));
  }

  function settings(me) {
    const pw = h("form", {class: "card", id: "r-pw"}, h("h2", {}, me.password_set ? t("password") : t("set_pw")),
      me.password_set ? [h("label", {}, t("old_pw")), h("input", {name: "old", type: "password", autocomplete: "current-password"})] : null,
      h("label", {}, t("new_pw")), h("input", {name: "new", type: "password", autocomplete: "new-password", required: true}), h("button", {class: "btn", type: "submit"}, t("set_pw")));
    pw.addEventListener("submit", async (e) => { e.preventDefault(); const r = await api("/api/resident/password", "POST", {old: pw.old?.value, new: pw.new.value});
      if (!r.ok) { toast(err(r), "error"); return; } store.set("opcare-resident-token", r.data.token); toast(t("saved")); });
    return h("div", {}, h("div", {class: "card"}, h("h2", {}, t("settings")),
      (NATIVE || ("Notification" in window && "serviceWorker" in navigator && "PushManager" in window)) ? h("button", {class: "btn", type: "button", id: "r-alerts", onclick: enablePush}, t("alerts_on")) : null, " ",
      NATIVE ? h("button", {class: "btn", type: "button", id: "r-change-compound", onclick: () => NATIVE.reset()}, t("change_compound")) : null, " ",
      h("p", {}, h("a", {href: `${BASE || ""}/resident/privacy.html`, target: "_blank", rel: "noopener", id: "r-privacy"}, t("privacy"))),
      h("button", {class: "btn", type: "button", onclick: async () => { await api("/api/resident/logout", "POST"); store.set("opcare-resident-token", null); store.set("opcare-resident-title", null); route(); }}, t("signout"))), pw);
  }

  async function enablePush() {
    if (NATIVE) {
      try { const tok = await NATIVE.pushToken(); const r = await api("/api/resident/push/native", "POST", tok); r.ok ? toast(t("alerts_ok")) : toast(err(r), "error"); }
      catch (e) { toast(String(e.message || e), "error"); }
      return;
    }
    try {
      const reg = await navigator.serviceWorker.ready;
      if (await Notification.requestPermission() !== "granted") return;
      const k = await api("/api/resident/push/key");
      const raw = atob(k.data.public_key.replace(/-/g, "+").replace(/_/g, "/"));
      const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0))});
      const r = await api("/api/resident/push/subscribe", "POST", {subscription: sub.toJSON()});
      r.ok ? toast(t("alerts_ok")) : toast(err(r), "error");
    } catch (e) { toast(String(e.message || e), "error"); }
  }

  async function alerts() {
    const r = await api("/api/resident/alerts");
    const list = r.data?.alerts || [];
    view().replaceChildren(list.length ? list.map((a) => h("div", {class: `card alert${a.read ? " read" : ""}`, "data-alert": a.alert_id},
      h("div", {class: "muted"}, when(a.at)), h("p", {}, pick(a, "text")),
      a.read ? null : h("button", {class: "btn", type: "button", onclick: async () => { await api(`/api/resident/alerts/${a.alert_id}/read`, "POST"); alerts(); badge(); }}, t("mark_read")))) : h("p", {class: "muted"}, t("no_alerts")));
  }

  async function requests() {
    const r = await api("/api/resident/requests");
    const f = h("form", {class: "card", id: "r-new-request"}, h("h2", {}, t("new_request")), h("label", {}, t("what")), h("input", {name: "title", required: true, maxlength: 160}),
      h("label", {}, t("details")), h("textarea", {name: "text", maxlength: 2000}), h("label", {}, t("photo")), h("input", {name: "photo", type: "file", accept: "image/*", capture: "environment"}),
      h("button", {class: "btn primary", type: "submit"}, t("send")));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      let photo = null;
      const file = f.photo.files[0];
      if (file) photo = await new Promise((ok) => { const rd = new FileReader(); rd.onload = () => ok(rd.result); rd.readAsDataURL(file); });
      const x = await api("/api/resident/requests", "POST", {title: f.title.value, text: f.text.value, photo});
      if (!x.ok) { toast(err(x), "error"); return; } toast(t("sent")); requests();
    });
    const list = r.data?.requests || [];
    view().replaceChildren(f, list.length ? list.map((w) => h("div", {class: "card", "data-wo": w.wo_id}, h("b", {}, w.title), " ",
      h("span", {class: `chip ${w.state === "done" ? "ok" : w.state === "requested" ? "warn" : ""}`}, t(`st_${w.state}`)),
      h("div", {class: "muted"}, `#${w.wo_id} · ${when(w.created)}`), w.result ? h("p", {}, w.result) : null)) : h("p", {class: "muted"}, t("no_requests")));
  }

  async function passes() {
    const r = await api("/api/resident/passes");
    const today = new Date().toISOString().slice(0, 10);
    const f = h("form", {class: "card", id: "r-new-pass"}, h("h2", {}, t("new_pass")), h("label", {}, t("visitor")), h("input", {name: "visitor", required: true, maxlength: 80}),
      h("label", {}, t("plate")), h("input", {name: "plate", maxlength: 20, dir: "ltr"}),
      h("div", {class: "row"}, h("div", {}, h("label", {}, t("day")), h("input", {name: "day", type: "date", value: today, min: today})),
        h("div", {}, h("label", {}, t("hours")), h("input", {name: "hours", type: "number", min: 1, max: 24, value: 12}))),
      h("button", {class: "btn primary", type: "submit"}, t("make")));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const x = await api("/api/resident/passes", "POST", {visitor: f.visitor.value, plate: f.plate.value, day: f.day.value, hours: Number(f.hours.value)});
      if (!x.ok) { toast(err(x), "error"); return; } passes();
    });
    const now = Date.now();
    const list = r.data?.passes || [];
    const cards = await Promise.all(list.map(async (p) => {
      const state = p.used_at ? "used" : p.valid_until < now ? "expired" : "valid";
      let qr = null;
      if (state === "valid") {
        const res = await fetch(`${BASE}/api/resident/passes/${encodeURIComponent(p.code)}`, {headers: {"Authorization": `Bearer ${token()}`}});
        if (res.ok) qr = h("img", {class: "qr", alt: p.code, src: URL.createObjectURL(await res.blob())});
      }
      return h("div", {class: "card", "data-pass": p.code}, h("b", {}, p.visitor), " ", h("span", {class: `chip ${state === "valid" ? "ok" : ""}`}, t(state)),
        h("div", {class: "muted"}, `${when(p.valid_from)} → ${when(p.valid_until)}${p.plate ? " · " + p.plate : ""}`),
        state === "valid" ? [qr, h("div", {class: "code", dir: "ltr"}, p.code), h("div", {class: "muted"}, t("show_at_gate")),
          h("button", {class: "btn", type: "button", onclick: async () => { await api(`/api/resident/passes/${encodeURIComponent(p.code)}`, "DELETE"); passes(); }}, t("cancel"))] : null);
    }));
    view().replaceChildren(f, cards.length ? cards : h("p", {class: "muted"}, t("no_passes")));
  }

  const cur = () => (lang === "ar" ? "ج.م" : "EGP");
  async function charges() {
    const r = await api("/api/resident/charges");
    const list = r.data?.charges || [];
    const gws = r.data?.gateways || [];
    const due = list.filter((c) => c.state === "due");
    const total = due.reduce((s, c) => s + Number(c.amount), 0);
    const back = location.hash.includes("charges") && sessionStorage.getItem("opcare-paying");
    if (back) { sessionStorage.removeItem("opcare-paying"); toast(t("checking")); setTimeout(() => { if (location.hash.startsWith("#charges")) charges(); }, 4000); }
    const pay = async (c, gateway) => {
      const x = await api(`/api/resident/charges/${encodeURIComponent(c.charge_id)}/pay`, "POST", {gateway});
      if (!x.ok) { toast(err(x), "error"); return; }
      if (x.data.redirect) {
        sessionStorage.setItem("opcare-paying", c.charge_id);
        if (NATIVE) { await NATIVE.openPayment(x.data.redirect); charges(); return; }      // the in-app browser; back here when it closes
        location.href = x.data.redirect; return;
      }
      charges();
    };
    const receipt = async (c) => {
      const res = await fetch(`${BASE}/api/resident/charges/${encodeURIComponent(c.charge_id)}/receipt?lang=${lang}`, {headers: {"Authorization": `Bearer ${token()}`}});
      if (!res.ok) { toast(`HTTP ${res.status}`, "error"); return; }
      if (NATIVE) { await NATIVE.sharePdf(await res.blob(), `receipt-${c.charge_id}.pdf`); return; }
      const url = URL.createObjectURL(await res.blob());
      const a = h("a", {href: url, download: `receipt-${c.charge_id}.pdf`}); document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    };
    view().replaceChildren(
      due.length ? h("div", {class: "card", id: "r-total"}, h("div", {class: "muted"}, t("total_due")), h("div", {class: "big"}, `${num(total, 2)} ${cur()}`)) : null,
      list.length ? list.map((c) => h("div", {class: "card", "data-charge": c.charge_id},
        h("b", {}, pick(c, "title")), " ", h("span", {class: `chip ${c.state === "paid" ? "ok" : "warn"}`}, t(`st_${c.state}`)),
        h("div", {class: "big"}, `${num(Number(c.amount), 2)} ${cur()}`),
        (c.breakdown || []).length ? h("div", {class: "breakdown"}, c.breakdown.map((b) => h("div", {class: "row"},
          h("span", {}, lang === "ar" ? b.name_ar : b.name), h("span", {class: "muted", dir: "ltr"}, `${num(b.use, 1)} ${b.unit}`), h("span", {dir: "ltr"}, `${num(Number(b.amount), 2)}`)))) : null,
        c.state === "due" && c.due ? h("div", {class: "muted"}, `${t("due_by")}: ${c.due}`) : null,
        c.state === "paid" ? [h("div", {class: "muted"}, `${t("paid_on")} ${when(c.paid_at)} · ${t(`via_${c.paid_via}`)}`),
          h("button", {class: "btn", type: "button", "data-receipt": c.charge_id, onclick: () => receipt(c)}, t("receipt"))] : null,
        c.state === "due" && c.fawry ? h("div", {class: "fawry"}, h("div", {class: "muted"}, t("fawry_ref")), h("div", {class: "code", dir: "ltr"}, c.fawry.reference),
          h("div", {class: "muted"}, `${t("fawry_how")} ${when(c.fawry.expires)}`)) : null,
        c.state === "due" ? h("div", {class: "row"},
          gws.includes("paymob") ? h("button", {class: "btn primary", type: "button", "data-pay": "paymob", onclick: () => pay(c, "paymob")}, t("pay_card")) : null,
          gws.includes("fawry") && !c.fawry ? h("button", {class: "btn", type: "button", "data-pay": "fawry", onclick: () => pay(c, "fawry")}, t("pay_fawry")) : null,
          gws.length ? null : h("div", {class: "muted"}, t("no_gateway"))) : null)) : h("p", {class: "muted"}, t("no_charges")));
  }

  async function notices() {
    const r = await api("/api/resident/notices");
    const list = r.data?.notices || [];
    view().replaceChildren(list.length ? list.map((n) => h("div", {class: "card", "data-notice": n.notice_id}, h("h2", {}, pick(n, "title")),
      h("div", {class: "muted"}, when(n.at)), h("p", {style: "white-space:pre-line"}, pick(n, "text")))) : h("p", {class: "muted"}, t("no_notices")));
  }

  async function badge() {
    const r = await api("/api/resident/alerts");
    const n = (r.data?.alerts || []).filter((a) => !a.read).length;
    $("badge").hidden = !n; $("badge").textContent = n;
    const c = await api("/api/resident/charges");
    const d = (c.data?.charges || []).filter((x) => x.state === "due").length;
    $("badge-pay").hidden = !d; $("badge-pay").textContent = d;
  }

  async function route() {
    applyLang();
    if (!token()) { signin(); return; }
    $("tabs").hidden = false;
    try { const m = JSON.parse(store.get("opcare-resident-title") || "null"); if (m) $("title").textContent = `${m.villa_name || m.villa} · ${pick(m, "site_name")}`; } catch (e) { /* first visit */ }
    const tab = (location.hash.slice(1) || "home").split(/[?=]/)[0];
    document.querySelectorAll("#tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
    const screens = {home, alerts, requests, passes, notices, charges};
    await (screens[tab] || home)();
    badge();
  }
  window.addEventListener("hashchange", route);
  if (!NATIVE && "serviceWorker" in navigator) navigator.serviceWorker.register("/resident/sw.js", {scope: "/resident/"}).catch(() => {});
  if (NATIVE) NATIVE.onResume(() => { if (token()) route(); });
  route();
})();
