/* Opcare DAQ – interface language (roadmap 2.3): English or Arabic (right to left).

   The screens are written in English. In Arabic, this file translates what the browser shows: every text, placeholder,
   title and aria-label whose English is in the dictionary (i18n-ar.js), exactly, or by a pattern for texts with numbers
   in them ("3 unacknowledged"). It watches the page, so whatever a screen draws later is translated too. Data is never
   translated: tag ids, alarm messages, names and anything inside an element marked translate="no".

   Bilingual data (screen labels, alarm messages, asset names with an Arabic version) is picked with OpcareI18n.pick().
   Load this first, in <head>, so the direction is right before anything is drawn. */
(() => {
  "use strict";
  let lang = "en";
  try { lang = localStorage.getItem("opcare-lang") || ""; } catch (e) { lang = ""; }
  const q = new URLSearchParams(location.search).get("lang");
  if (q === "ar" || q === "en") lang = q;
  if (lang !== "ar" && lang !== "en") lang = (navigator.language || "").toLowerCase().startsWith("ar") ? "ar" : "en";
  document.documentElement.lang = lang;
  document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";

  const exact = new Map();
  const patterns = [];
  const SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA", "CODE", "PRE"]);
  const ATTRS = ["placeholder", "title", "aria-label"];
  const LATIN = /[A-Za-z]/;

  function lookup(s) {
    const k = s.trim();
    if (!k || !LATIN.test(k)) return null;
    let v = exact.get(k);
    if (v === undefined) {
      for (const [re, rep] of patterns) {
        if (re.test(k)) { v = k.replace(re, (...m) => rep.replace(/\$(\d)/g, (_, i) => exact.get(m[Number(i)]) ?? m[Number(i)] ?? "")); break; }
      }
    }
    return v === undefined ? null : s.replace(k, v);
  }
  function t(s, vars) {
    let out = lang === "ar" ? (lookup(s) ?? s) : s;
    if (vars) out = out.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? vars[k] : m));
    return out;
  }
  const skipped = (el) => el.closest && el.closest("[translate='no'], .notr");
  function translateNode(n) {
    if (n.nodeType === 3) {
      const p = n.parentElement;
      if (!p || SKIP.has(p.tagName) || skipped(p)) return;
      const r = lookup(n.nodeValue);
      if (r !== null && r !== n.nodeValue) n.nodeValue = r;
      return;
    }
    if (n.nodeType !== 1 || SKIP.has(n.tagName) || skipped(n)) return;
    for (const a of ATTRS) {
      const v = n.getAttribute(a);
      if (v) { const r = lookup(v); if (r !== null && r !== v) n.setAttribute(a, r); }
    }
    if (n.tagName === "INPUT" && (n.type === "submit" || n.type === "button") && n.value) { const r = lookup(n.value); if (r !== null) n.value = r; }
    for (let c = n.firstChild; c; c = c.nextSibling) translateNode(c);
  }
  function start() {
    if (lang !== "ar") return;
    translateNode(document.body);
    document.title = t(document.title);
    new MutationObserver((muts) => {
      for (const m of muts) {
        if (m.type === "characterData") translateNode(m.target);
        else if (m.type === "attributes") translateNode(m.target);
        else m.addedNodes.forEach(translateNode);
      }
    }).observe(document.body, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS});
  }

  window.OpcareI18n = {
    get lang() { return lang; },
    get rtl() { return lang === "ar"; },
    locale: lang === "ar" ? "ar-EG-u-nu-latn" : undefined,           // Arabic month and day names, Latin digits
    t,
    /** words: {"English": "عربي"}; pats: [["^(\\d+) alarms$", "$1 إنذارات"]] ($n: the n-th group, itself translated when it is a known word) */
    add(code, words, pats) {
      if (code !== "ar") return;
      Object.entries(words || {}).forEach(([k, v]) => exact.set(k, v));
      (pats || []).forEach(([re, rep]) => patterns.push([new RegExp(re), rep]));
    },
    /** bilingual data: obj[key + "_ar"] in Arabic when there is one */
    pick(obj, key) { return (lang === "ar" && obj && obj[key + "_ar"]) || (obj ? obj[key] : ""); },
    set(code) {
      try { localStorage.setItem("opcare-lang", code); } catch (e) { /* private mode: for this page only */ }
      const u = new URL(location.href);
      if (u.searchParams.has("lang")) { u.searchParams.delete("lang"); location.replace(u.toString()); } else location.reload();
    },
    translate: translateNode,
  };
  window.t = t;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
