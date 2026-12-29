/* Opcare DAQ – the side menu: a tree of the platform's pages, grouped by job.

   It sits on the left in English and on the right in Arabic: the page is right to left in Arabic and the menu uses
   logical CSS properties, so nothing here depends on the language. What it does:
   - groups open and close; each person's closed groups and the narrow (icons only) mode are remembered in this browser;
   - the search box filters the tree by what it shows (Arabic text in Arabic);
   - a page or sub-page a person may not open is hidden, as the top tabs were (customers, partners, roles);
   - on a phone it is a drawer that the menu button opens.
   The router (config.js) still marks the active page on the `tab-*` links; this file marks the active sub-page. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const nav = $("sidenav");
  if (!nav) return;
  const RANK = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  let role = "";
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode: not remembered */ } },
  };
  const groups = () => [...nav.querySelectorAll(".sn-group")];
  const shown = (el) => !!el && getComputedStyle(el).display !== "none" && !el.hidden;

  // ------------------------------------------------------------------ open and closed groups
  function setOpen(g, open, remember) {
    g.classList.toggle("closed", !open);
    g.querySelector(".sn-head").setAttribute("aria-expanded", String(open));
    if (remember) {
      const closed = new Set(store.get("opcare-nav-closed", []));
      open ? closed.delete(g.dataset.group) : closed.add(g.dataset.group);
      store.set("opcare-nav-closed", [...closed]);
    }
  }
  const closedAtStart = new Set(store.get("opcare-nav-closed", []));
  groups().forEach((g) => {
    setOpen(g, !closedAtStart.has(g.dataset.group), false);
    g.querySelector(".sn-head").addEventListener("click", () => {
      if (document.body.classList.contains("nav-mini")) { setMini(false); setOpen(g, true, true); return; }
      setOpen(g, g.classList.contains("closed"), true);
    });
  });

  // ------------------------------------------------------------------ narrow mode (icons only)
  function setMini(on) {
    document.body.classList.toggle("nav-mini", on);
    const b = $("nav-mini");
    const label = on ? "Expand the menu" : "Collapse the menu";
    b.setAttribute("aria-label", window.OpcareI18n ? window.OpcareI18n.t(label) : label);
    b.title = b.getAttribute("aria-label");
    store.set("opcare-nav-mini", on);
  }
  $("nav-mini").addEventListener("click", () => setMini(!document.body.classList.contains("nav-mini")));
  if (store.get("opcare-nav-mini", false)) setMini(true);

  // ------------------------------------------------------------------ who may see what
  function permit() {
    nav.querySelectorAll(".sn-link[data-role]").forEach((a) => {
      a.parentElement.hidden = (RANK[role] || 0) < (RANK[a.dataset.role] || 0);
    });
    nav.querySelectorAll(".sn-items > li").forEach((li) => {
      const tab = li.querySelector(":scope > .tab");
      li.classList.toggle("sn-off", !shown(tab));
    });
    groups().forEach((g) => {
      const any = [...g.querySelectorAll(".sn-items > li")].some((li) => !li.classList.contains("sn-off"));
      g.hidden = !any;
    });
    filter();
  }
  window.addEventListener("opcare:signed-in", (e) => { role = (e.detail && e.detail.role) || ""; permit(); });
  // the shell shows and hides tabs (Admin, Partners) and switches customer / partner classes: follow it
  new MutationObserver(() => permit()).observe(document.body, {attributes: true, attributeFilter: ["class"]});
  nav.querySelectorAll(".tab").forEach((t) => new MutationObserver(() => permit()).observe(t, {attributes: true, attributeFilter: ["hidden"]}));

  // ------------------------------------------------------------------ search
  function filter() {
    const q = ($("nav-search").value || "").trim().toLowerCase();
    let hits = 0;
    groups().forEach((g) => {
      if (g.hidden) return;
      let inGroup = 0;
      g.querySelectorAll(".sn-items > li").forEach((li) => {
        if (li.classList.contains("sn-off")) return;
        const tab = li.querySelector(":scope > .tab");
        const subs = [...li.querySelectorAll(".sn-sub > li")].filter((s) => !s.hidden || s.classList.contains("sn-miss"));
        if (!q) {
          li.classList.remove("sn-miss"); subs.forEach((s) => s.classList.remove("sn-miss"));
          inGroup++; return;
        }
        const self = tab.textContent.toLowerCase().includes(q) || g.querySelector(".sn-label").textContent.toLowerCase().includes(q);
        let subHits = 0;
        subs.forEach((s) => { const m = self || s.textContent.toLowerCase().includes(q); s.classList.toggle("sn-miss", !m); if (m) subHits++; });
        const m = self || subHits > 0;
        li.classList.toggle("sn-miss", !m);
        if (m) inGroup++;
      });
      g.classList.toggle("sn-miss", !!q && inGroup === 0);
      g.classList.toggle("searching", !!q);
      hits += inGroup;
    });
    $("nav-empty").hidden = !q || hits > 0;
  }
  $("nav-search").addEventListener("input", filter);
  $("nav-search").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.target.value = ""; filter(); }
    if (e.key === "Enter") {
      const q = e.target.value.trim().toLowerCase();
      const links = [...nav.querySelectorAll(".sn-items a")].filter((a) => a.offsetParent && !a.closest(".sn-miss"));
      const first = links.find((a) => a.textContent.toLowerCase().includes(q)) || links[0];   // the page whose own name matches
      if (first) { location.hash = first.getAttribute("href"); e.target.value = ""; filter(); closeDrawer(); }
    }
  });

  // ------------------------------------------------------------------ the page you are on
  function mark() {
    const hash = location.hash || "#live";
    nav.querySelectorAll(".sn-link").forEach((a) => {
      const href = a.getAttribute("href");
      const on = hash === href || hash.startsWith(href + "-");
      a.classList.toggle("active", on);
      a.setAttribute("aria-current", on ? "page" : "false");
    });
    const active = nav.querySelector(".tab.active, .sn-link.active");
    const g = active && active.closest(".sn-group");
    if (g && g.classList.contains("closed")) setOpen(g, true, false);   // the open page's group shows, without changing the saved choice
  }
  window.addEventListener("hashchange", () => setTimeout(mark, 0));
  setTimeout(mark, 0);

  // ------------------------------------------------------------------ phone drawer
  const narrow = () => window.matchMedia("(max-width: 900px)").matches;
  function openDrawer() { document.body.classList.add("nav-open"); $("nav-backdrop").hidden = false; $("nav-toggle").setAttribute("aria-expanded", "true"); $("nav-search").focus(); }
  function closeDrawer() { document.body.classList.remove("nav-open"); $("nav-backdrop").hidden = true; $("nav-toggle").setAttribute("aria-expanded", "false"); }
  $("nav-toggle").addEventListener("click", () => document.body.classList.contains("nav-open") ? closeDrawer() : openDrawer());
  $("nav-backdrop").addEventListener("click", closeDrawer);
  nav.addEventListener("click", (e) => { if (e.target.closest("a") && narrow()) closeDrawer(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && document.body.classList.contains("nav-open")) closeDrawer(); });

  // ------------------------------------------------------------------ where the menu starts (below the header)
  function place() {
    const top = document.querySelector("header.top");
    const banner = $("licence-banner");
    const h = (top ? top.offsetHeight : 0) + (banner && !banner.hidden ? banner.offsetHeight : 0);
    document.documentElement.style.setProperty("--nav-top", Math.max(0, h - window.scrollY) + "px");
  }
  window.addEventListener("resize", place);
  window.addEventListener("scroll", place, {passive: true});
  new MutationObserver(place).observe($("licence-banner") || document.body, {attributes: true, attributeFilter: ["hidden"]});
  // no menu before sign-in: while the sign-in screen shows, the menu (and the phone's menu button) are hidden, so
  // the page shows only the sign-in card and does not list the modules to someone who has not signed in
  const login = $("login");
  const signedOut = () => {
    const out = !!login && !login.hidden;
    document.body.classList.toggle("signed-out", out);
    if (out && document.body.classList.contains("nav-open")) closeDrawer();
  };
  if (login) new MutationObserver(signedOut).observe(login, {attributes: true, attributeFilter: ["hidden"]});
  signedOut();
  place();
  permit();
})();
