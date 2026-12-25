// The manuals inside the product (roadmap 7.3): #docs, #docs/<manual>/<lang>/<chapter>[/<section>]. Search, both
// languages, PDF per manual. The "?" button of every page opens the chapter for it (HELP below).
(function () {
  const $ = (id) => document.getElementById(id);
  const h = (tag, attrs = {}, ...kids) => {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v); else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    return el;
  };
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  const api = async (path) => {
    const r = await fetch(path, {headers: {Authorization: `Bearer ${token()}`}});
    return {ok: r.ok, status: r.status, data: await r.json().catch(() => null)};
  };
  const lang = () => (window.OpcareI18n?.lang === "ar" ? "ar" : "en");
  // which chapter answers "what is this page?"
  const HELP = {live: "operator/02-live-values-and-screens", screens: "operator/02-live-values-and-screens", alarms: "operator/03-alarms",
    production: "operator/04-shift-logbook", maintenance: "operator/06-maintenance", insights: "operator/07-insights-and-failure-risk",
    reports: "operator/08-energy-and-reports", energy: "operator/08-energy-and-reports", assistant: "operator/09-assistant",
    sources: "admin/04-sources", editor: "admin/04-sources", assets: "admin/05-assets-and-templates", admin: "admin/08-people-customers-sso",
    control: "integrator/07-control-safely", sat: "integrator/04-commissioning-a-site", training: "integrator/09-partner-duties",
    partners: "roles/09-partner-users", portfolio: "admin/13-portfolio", drafts: "operator/11-drafts"};
  let index = null, current = null;

  async function route(hash) {
    const root = $("view-docs");
    if (!index) {
      const r = await api("/api/docs");
      if (!r.ok) { root.replaceChildren(h("p", {class: "error"}, r.data?.error?.message || "The manuals could not be loaded.")); return; }
      index = r.data.manuals;
    }
    const parts = hash.replace(/^#docs\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
    let [manual, lg, chapter, section] = parts;
    const m = index.find((x) => x.manual === manual) || index[0];
    lg = m.languages[lg] ? lg : (m.languages[lang()] ? lang() : "en");
    const chapters = m.languages[lg] || [];
    const ch = chapters.find((c) => c.id === chapter) || chapters[0];
    current = {manual: m.manual, lang: lg, chapter: ch?.id};
    root.replaceChildren(h("div", {class: "docs-layout", dir: lg === "ar" ? "rtl" : "ltr", lang: lg},
      sidebar(m, lg, ch), h("article", {class: "doc-body", id: "doc-body", "aria-live": "polite"}, h("p", {class: "muted"}, "…"))));
    if (!ch) { $("doc-body").replaceChildren(h("p", {}, "This manual has no chapters in this language yet.")); return; }
    const r = await api(`/api/docs/${m.manual}/${lg}/${ch.id}`);
    const body = $("doc-body");
    if (!r.ok) { body.replaceChildren(h("p", {class: "error"}, r.data?.error?.message || "Not found")); return; }
    body.innerHTML = r.data.html;                       // made by the platform from the manual's own files (escaped there)
    body.setAttribute("translate", "no");                // the manual is written in its language: no automatic translation
    body.querySelectorAll('a[href^="#"]').forEach((a) => {
      const target = a.getAttribute("href").slice(1);
      if (/^(operator|admin|integrator|roles)\//.test(target)) {          // a link to another chapter, written operator/03-alarms#section
        const [path, sec] = target.split("#");
        const [mm, cc] = path.split("/");
        a.setAttribute("href", `#docs/${mm}/${lg}/${cc}${sec ? "/" + sec : ""}`);
      } else {
        a.addEventListener("click", (e) => { e.preventDefault(); body.querySelector(`[id="${CSS.escape(target)}"]`)?.scrollIntoView({behavior: "smooth"}); });
      }
    });
    const nav = h("nav", {class: "doc-pager"});
    const i = chapters.indexOf(ch);
    if (i > 0) nav.append(h("a", {href: `#docs/${m.manual}/${lg}/${chapters[i - 1].id}`, class: "btn ghost"}, lg === "ar" ? "→ " + chapters[i - 1].title : "← " + chapters[i - 1].title));
    if (i < chapters.length - 1) nav.append(h("a", {href: `#docs/${m.manual}/${lg}/${chapters[i + 1].id}`, class: "btn ghost next"}, lg === "ar" ? chapters[i + 1].title + " ←" : chapters[i + 1].title + " →"));
    body.append(nav);
    if (section) setTimeout(() => body.querySelector(`[id="${CSS.escape(section)}"]`)?.scrollIntoView(), 50);
    else window.scrollTo(0, 0);
  }

  function sidebar(m, lg, ch) {
    const results = h("div", {class: "doc-results", id: "doc-results"});
    let timer = null;
    const search = h("input", {type: "search", id: "doc-search", placeholder: lg === "ar" ? "ابحث في الأدلة" : "Search the manuals", "aria-label": "Search the manuals",
      oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => find(e.target.value, lg), 250); }});
    return h("aside", {class: "doc-side"},
      h("select", {"aria-label": "Manual", id: "doc-manual", onchange: (e) => { location.hash = `#docs/${e.target.value}/${lg}`; }},
        index.map((x) => h("option", {value: x.manual, selected: x.manual === m.manual ? true : undefined}, x.titles[lg] || x.titles.en))),
      h("div", {class: "doc-langs"}, ["en", "ar"].filter((l) => m.languages[l]).map((l) =>
        h("a", {href: `#docs/${m.manual}/${l}/${ch?.id && m.languages[l].some((c) => c.id === ch.id) ? ch.id : ""}`, class: `btn ${l === lg ? "primary" : "ghost"}`, lang: l},
          l === "ar" ? "العربية" : "English"))),
      search, results,
      h("ol", {class: "doc-toc"}, (m.languages[lg] || []).map((c) => h("li", {class: c.id === ch?.id ? "active" : ""},
        h("a", {href: `#docs/${m.manual}/${lg}/${c.id}`, "aria-current": c.id === ch?.id ? "page" : undefined}, c.title),
        c.id === ch?.id && c.sections.length ? h("ul", {}, c.sections.map((s) => h("li", {}, h("a", {href: `#docs/${m.manual}/${lg}/${c.id}/${s.id}`}, s.title)))) : null))),
      h("button", {type: "button", class: "btn", id: "doc-pdf", onclick: () => pdf(m.manual, lg)}, lg === "ar" ? "تنزيل الدليل (PDF)" : "Download this manual (PDF)"));
  }

  async function find(q, lg) {
    const box = $("doc-results");
    if (!q || q.trim().length < 2) { box.replaceChildren(); return; }
    const r = await api(`/api/docs/search?lang=${lg}&q=${encodeURIComponent(q)}`);
    if (!r.ok) return;
    box.replaceChildren(r.data.hits.length ? h("ul", {}, r.data.hits.slice(0, 12).map((x) => h("li", {},
      h("a", {href: `#docs/${x.manual}/${lg}/${x.chapter}${x.section ? "/" + x.section : ""}`}, h("b", {}, x.section_title || x.chapter_title)),
      h("div", {class: "muted small"}, x.excerpt))))
      : h("p", {class: "muted small"}, lg === "ar" ? "لا نتائج." : "Nothing found."));
  }

  async function pdf(manual, lg) {
    const btn = $("doc-pdf");
    btn.disabled = true;
    try {
      const r = await fetch(`/api/docs-pdf/${manual}/${lg}`, {headers: {Authorization: `Bearer ${token()}`}});
      if (!r.ok) throw new Error((await r.json().catch(() => null))?.error?.message || "The PDF could not be made.");
      const url = URL.createObjectURL(await r.blob());
      const a = h("a", {href: url, download: `opcare-${manual}-manual-${lg}.pdf`});
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (e) { window.toast?.(e.message, "error"); } finally { btn.disabled = false; }
  }

  function helpFor(view) {
    const target = HELP[view] || "operator/01-getting-started";
    const [m, c] = target.split("/");
    location.hash = `#docs/${m}/${lang()}/${c}`;
  }
  window.OpcareDocs = {route, helpFor, HELP};
})();
