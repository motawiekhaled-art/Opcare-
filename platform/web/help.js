/* Opcare DAQ – instructions behind a button, on every page.

   Each page opens with a title and a paragraph that explains how to use it. That paragraph is instructions: useful the
   first time, in the way after that. This file folds it away and puts an "Instructions" button (ⓘ) beside the title;
   the button opens and closes the explanation in a panel under the title. What it does:
   - works on every module without changes to them: it finds the explanatory paragraphs in a page's `.page-head`
     (the paragraphs under the title) whenever a page is drawn or redrawn;
   - a paragraph that reports state rather than explains (a report's period, the revision being edited, "no line
     set up yet") carries class "keep" and stays visible;
   - closed by default; each module's open or closed state is remembered in this browser (its tabs share it);
   - any other block can use it too: give it data-help="<key>", class help-title on what the button follows and
     class help-text on what folds away (the demo page's notice does this);
   - the button names itself in the page's language and says whether the panel is open (aria-expanded). */
(() => {
  "use strict";
  const T = (s) => (window.OpcareI18n ? window.OpcareI18n.t(s) : s);
  const KEY = "opcare-help-open";
  const store = {
    get() { try { return new Set(JSON.parse(localStorage.getItem(KEY) || "[]")); } catch (e) { return new Set(); } },
    set(s) { try { localStorage.setItem(KEY, JSON.stringify([...s])); } catch (e) { /* private mode: not remembered */ } },
  };
  let n = 0;
  const ICON = '<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true"><circle cx="10" cy="10" r="8.2" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="10" cy="6.2" r="1.1" fill="currentColor"/><path d="M10 9v5.6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>';

  /** Fold `texts` into a panel that a button after `title` opens; `where` receives the panel. */
  function fold(root, title, texts, key, where) {
    root.dataset.helpDone = "1";
    if (!title || !texts.length) return;
    const panel = document.createElement("div");
    panel.className = "ins-panel";
    panel.id = `ins-panel-${++n}`;
    texts.forEach((t) => panel.append(t));
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ins-btn";
    btn.setAttribute("aria-controls", panel.id);
    btn.innerHTML = ICON + '<span class="ins-label"></span>';
    const show = (open) => {
      panel.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      btn.classList.toggle("on", open);
      btn.querySelector(".ins-label").textContent = T(open ? "Hide instructions" : "Instructions");
    };
    btn.addEventListener("click", () => {
      const open = panel.hidden;
      show(open);
      const s = store.get();
      open ? s.add(key) : s.delete(key);
      store.set(s);
    });
    show(store.get().has(key));
    title.after(btn);
    where(panel);
  }

  // remembered per module (the view a page is drawn in), so a module's tabs share one setting
  const pageKey = (el) => { const v = el.closest("main"); return v && v.id ? v.id : (location.hash.split("?")[0].slice(1) || "live"); };

  function scan() {
    for (const head of document.querySelectorAll(".page-head:not([data-help-done])")) {
      const first = head.firstElementChild;
      const box = first && first.tagName === "DIV" && !first.classList.contains("actions") ? first : head;
      const title = box.querySelector(":scope > h1");
      const texts = [...box.querySelectorAll(":scope > p:not(.keep)")].filter((p) => p.textContent.trim());
      fold(head, title, texts, pageKey(head), (panel) => head.append(panel));
    }
    for (const el of document.querySelectorAll("[data-help]:not([data-help-done])")) {
      const texts = [...el.querySelectorAll(".help-text")];
      fold(el, el.querySelector(".help-title"), texts, "x-" + el.dataset.help, (panel) => el.append(panel));
    }
  }

  let queued = false;
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; scan(); }); } };
  new MutationObserver(later).observe(document.body, {childList: true, subtree: true});
  scan();
  window.OpcareHelp = {scan};
})();
