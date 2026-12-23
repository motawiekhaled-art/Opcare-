/* Opcare DAQ – Training (roadmap 7.3): courses per track (modules that open the manuals, labs on the gated-community
   twin), the timed certification exam, results by topic, certificates with their PDF and public check.
   Staff admins also see every certificate and can revoke one. Plain JavaScript, no build step. */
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
  const L = () => window.OpcareI18n || {t: (s, v) => s.replace(/\{(\w+)\}/g, (m, k) => (v && k in v ? v[k] : m)), lang: "en"};
  const msg = (r) => { const m = r.data?.error?.message || `HTTP ${r.status}`; return m.charAt(0).toUpperCase() + m.slice(1) + "."; };
  function toast(text, kind = "ok") {
    const t = $("toast"); t.textContent = text; t.dataset.kind = kind; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, 6000);
  }
  const day = (ms) => ms ? new Date(ms).toLocaleString(L().locale, {dateStyle: "medium", timeStyle: "short"}) : "—";
  const title = (c) => (L().lang === "ar" && c.title.ar) || c.title.en;
  const docsLink = (ref) => { const [m, c] = ref.split("/"); return `#docs/${m}/${L().lang === "ar" && m === "operator" ? "ar" : "en"}/${c}`; };
  let timer = null;

  async function download(path, name) {
    const res = await fetch(path, {headers: {Authorization: `Bearer ${token()}`}});
    if (!res.ok) { toast(L().t("The file could not be downloaded."), "error"); return; }
    const url = URL.createObjectURL(await res.blob());
    const a = h("a", {href: url, download: name}); document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  // ------------------------------------------------------------------ the training page
  async function home(root) {
    const r = await api("/api/training");
    if (!r.ok) { put(root, h("p", {class: "error"}, msg(r))); return; }
    const {courses, attempts, certificates} = r.data;
    const best = (track) => certificates.find((c) => c.track === track && !c.revoked);
    put(root, 
      h("div", {class: "page-head"}, h("div", {}, h("h1", {}, "Training and certification"),
        h("p", {class: "muted"}, "Read the modules, do the labs on the gated-community twin, then take the exam. A pass of 80 % gives a certificate for two years that anyone can check."))),
      h("div", {class: "train-grid"}, courses.map((c) => {
        const cert = best(c.track);
        return h("section", {class: "panel train-card", id: `course-${c.track}`},
          h("h2", {}, title(c)), h("p", {class: "muted"}, (L().lang === "ar" && c.description_ar) || c.description),
          h("p", {class: "small"}, L().t("{n} modules · {l} labs · about {h} hours", {n: c.course.modules.length, l: c.course.labs.length, h: c.course.hours})),
          h("p", {class: "small"}, L().t("Exam: {q} questions, {m} minutes, pass at {p} %", {q: c.exam.questions, m: c.exam.minutes, p: c.exam.pass_pct})),
          cert ? h("p", {class: "chip ok"}, L().t("Certified until {d}", {d: cert.valid_until})) : null,
          h("div", {class: "actions"},
            h("a", {class: "btn", href: `#training-${c.track}`}, "Open the course"),
            h("button", {type: "button", class: "btn primary", "data-start": c.track, onclick: () => start(c.track)}, "Take the exam")));
      })),
      h("section", {class: "panel"}, h("h2", {}, `${L().t("My certificates")} · ${certificates.length}`),
        certificates.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Certificate", "Certification", "Issued", "Valid until", ""].map((x) => h("th", {}, x)))),
          h("tbody", {}, certificates.map((c) => h("tr", {"data-cert": c.cert_id},
            h("td", {translate: "no"}, c.cert_id), h("td", {}, c.title), h("td", {}, c.issued), h("td", {}, c.revoked ? h("span", {class: "chip must"}, "Revoked") : c.valid_until),
            h("td", {}, h("button", {type: "button", class: "btn small", onclick: () => download(`/api/training/certificates/${c.cert_id}/pdf`, `${c.cert_id}.pdf`)}, "PDF"), " ",
              h("a", {class: "btn ghost small", href: `/verify/${c.cert_id}`, target: "_blank", rel: "noopener"}, "Public check"))))))
          : h("p", {class: "muted"}, "No certificate yet.")),
      h("section", {class: "panel"}, h("h2", {}, `${L().t("My attempts")} · ${attempts.length}`),
        attempts.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Exam", "Started", "Result", ""].map((x) => h("th", {}, x)))),
          h("tbody", {}, attempts.map((a) => h("tr", {},
            h("td", {}, title(courses.find((c) => c.track === a.track) || {title: {en: a.track}})), h("td", {}, day(a.started_ms)),
            h("td", {}, a.state === "open" ? h("a", {href: `#training-exam-${a.attempt_id}`}, "Open: continue") :
              h("span", {class: `chip ${a.state === "passed" ? "ok" : "must"}`}, `${a.state === "passed" ? L().t("Passed") : L().t("Failed")} · ${a.score} %${a.late ? " · " + L().t("late") : ""}`)),
            h("td", {}, a.topics ? topicsLine(a.topics) : "")))))
          : h("p", {class: "muted"}, "No attempt yet.")),
      window.opcareMe?.role === "admin" && !window.opcareMe?.tenant ? h("section", {class: "panel", id: "all-certs"}, h("h2", {}, "All certificates"), h("p", {class: "muted"}, "…")) : null);
    if ($("all-certs")) allCertificates();
  }

  function topicsLine(topics) {
    return h("span", {class: "small"}, Object.entries(topics).filter(([, v]) => v.right < v.of).map(([k, v], i) =>
      [i ? " · " : "", h("a", {href: docsLink(v.read)}, `${k} ${v.right}/${v.of}`)]));
  }

  async function allCertificates() {
    const r = await api("/api/training/certificates");
    const box = $("all-certs");
    if (!r.ok || !box) return;
    const list = r.data.certificates;
    put(box, h("h2", {}, `${L().t("All certificates")} · ${list.length}`),
      list.length ? h("table", {class: "grid"}, h("thead", {}, h("tr", {}, ["Certificate", "Name", "Organisation", "Certification", "Valid until", ""].map((x) => h("th", {}, x)))),
        h("tbody", {}, list.map((c) => h("tr", {},
          h("td", {translate: "no"}, c.cert_id), h("td", {translate: "no"}, c.name), h("td", {translate: "no"}, c.organisation), h("td", {}, c.title),
          h("td", {}, c.revoked ? h("span", {class: "chip must"}, "Revoked") : c.valid_until),
          h("td", {}, c.revoked ? "" : h("button", {type: "button", class: "btn ghost small", onclick: async () => {
            const reason = prompt(L().t("Why is this certificate revoked?"));
            if (!reason) return;
            const rr = await api(`/api/training/certificates/${c.cert_id}/revoke`, "POST", {reason});
            if (!rr.ok) { toast(msg(rr), "error"); return; }
            toast(L().t("Revoked.")); allCertificates();
          }}, "Revoke…"))))))
        : h("p", {class: "muted"}, "No certificate yet."));
  }

  // ------------------------------------------------------------------ a course
  async function course(root, track) {
    const r = await api("/api/training");
    if (!r.ok) { put(root, h("p", {class: "error"}, msg(r))); return; }
    const c = r.data.courses.find((x) => x.track === track);
    if (!c) { location.hash = "#training"; return; }
    put(root, 
      h("p", {}, h("a", {href: "#training"}, "← Training")),
      h("div", {class: "page-head"}, h("div", {}, h("h1", {}, title(c)), h("p", {class: "muted"}, (L().lang === "ar" && c.description_ar) || c.description))),
      h("section", {class: "panel"}, h("h2", {}, "Modules"),
        h("ol", {class: "train-modules"}, c.course.modules.map((m) => h("li", {}, h("b", {}, m.title), " — ",
          m.chapters.map((ref, i) => [i ? " · " : "", h("a", {href: docsLink(ref)}, ref.split("/")[1].replace(/^\d+-/, "").replace(/-/g, " "))]))))),
      h("section", {class: "panel"}, h("h2", {}, "Labs on the gated-community twin"),
        c.course.labs.map((lab) => h("div", {class: "train-lab", id: `lab-${lab.id}`},
          h("h3", {}, `${lab.id} · ${lab.title}`),
          h("p", {class: "small"}, L().t("Start:"), " ", h("code", {translate: "no"}, lab.start)),
          h("ol", {}, lab.steps.map((s) => h("li", {}, s))),
          h("p", {class: "small"}, h("b", {}, L().t("Expected:")), " ", lab.expect)))),
      h("div", {class: "actions"}, h("button", {type: "button", class: "btn primary", onclick: () => start(track)}, "Take the exam")));
  }

  // ------------------------------------------------------------------ the exam
  async function start(track) {
    if (!confirm(L().t("Start the exam now? The time runs from now and the paper is submitted once."))) return;
    const r = await api(`/api/training/exams/${track}/start`, "POST");
    if (!r.ok) { toast(msg(r), "error"); return; }
    location.hash = `#training-exam-${r.data.attempt_id}`;
  }

  async function exam(root, aid) {
    const r = await api(`/api/training/attempts/${aid}`);
    if (!r.ok) { put(root, h("p", {class: "error"}, msg(r)), h("p", {}, h("a", {href: "#training"}, "← Training"))); return; }
    const p = r.data;
    const left = h("b", {id: "exam-left", "aria-live": "off"}, "");
    const form = h("form", {class: "exam", id: "exam-form", onsubmit: (e) => { e.preventDefault(); submit(aid, form, false); }},
      p.questions.map((q, i) => h("fieldset", {class: "exam-q", "data-q": q.id},
        h("legend", {translate: "no", dir: "ltr"}, `${i + 1}. ${q.q}`),
        q.options.map((o, k) => h("label", {class: "exam-opt", translate: "no", dir: "ltr"},
          h("input", {type: "radio", name: q.id, value: String(k)}), " ", o)))),
      h("div", {class: "actions"}, h("button", {type: "submit", class: "btn primary", id: "exam-submit"}, "Submit the paper")));
    put(root, 
      h("div", {class: "page-head exam-head"}, h("div", {}, h("h1", {}, "Certification exam"),
        h("p", {class: "muted"}, L().t("{n} questions. Choose one answer for each. Unanswered questions count as wrong.", {n: p.questions.length}))),
        h("p", {class: "exam-timer"}, L().t("Time left:"), " ", left)),
      form);
    clearInterval(timer);
    const tick = () => {
      const s = Math.max(0, Math.round((p.expires_ms - Date.now()) / 1000));
      left.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
      if (s <= 0) { clearInterval(timer); submit(aid, form, true); }
    };
    tick(); timer = setInterval(tick, 1000);
  }

  async function submit(aid, form, timeUp) {
    const answers = {};
    form.querySelectorAll("fieldset[data-q]").forEach((fs) => {
      const c = fs.querySelector("input:checked");
      if (c) answers[fs.dataset.q] = Number(c.value);
    });
    const open = form.querySelectorAll("fieldset[data-q]").length - Object.keys(answers).length;
    if (!timeUp && open && !confirm(L().t("{n} questions have no answer. Submit anyway?", {n: open}))) return;
    clearInterval(timer);
    const r = await api(`/api/training/attempts/${aid}/submit`, "POST", {answers});
    if (!r.ok) { toast(msg(r), "error"); return; }
    result($("view-training"), r.data);
  }

  function result(root, a) {
    put(root, 
      h("div", {class: `panel exam-result ${a.state}`, id: "exam-result"},
        h("h1", {}, a.state === "passed" ? L().t("Passed: {s} %", {s: a.score}) : L().t("Not passed: {s} %", {s: a.score})),
        a.late ? h("p", {class: "error"}, "The paper arrived after the time was up.") : null,
        a.certificate ? [h("p", {}, L().t("Certificate {id}, valid until {d}.", {id: a.certificate.cert_id, d: a.certificate.valid_until})),
          h("div", {class: "actions"}, h("button", {type: "button", class: "btn primary", onclick: () => download(`/api/training/certificates/${a.certificate.cert_id}/pdf`, `${a.certificate.cert_id}.pdf`)}, "Download the certificate"),
            h("a", {class: "btn", href: `/verify/${a.certificate.cert_id}`, target: "_blank", rel: "noopener"}, "Public check"))]
          : h("p", {class: "muted"}, "You can try again after 24 hours. Read the chapters below first."),
        h("h2", {}, "By topic"),
        h("table", {class: "grid"}, h("tbody", {}, Object.entries(a.topics || {}).map(([k, v]) => h("tr", {},
          h("td", {}, k), h("td", {}, `${v.right} / ${v.of}`), h("td", {}, v.right < v.of ? h("a", {href: docsLink(v.read)}, "Read again") : "✓"))))),
        h("p", {}, h("a", {href: "#training"}, "← Training"))));
  }

  async function route(hash) {
    const root = $("view-training");
    clearInterval(timer);
    if (hash.startsWith("#training-exam-")) return exam(root, hash.slice(15));
    if (/^#training-[a-z]+$/.test(hash)) return course(root, hash.slice(10));
    return home(root);
  }

  window.OpcareTraining = {route};
})();
