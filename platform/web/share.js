/* Opcare DAQ – one "Export" button for every report: download (PDF, Excel, Word, in English or Arabic), print, share,
   copy the link, send by e-mail.

   Reports used to carry a row of buttons each (PDF · English, PDF · عربي, Excel · English, …). A page now builds one
   menu button instead:

     OpcareShare.menu({
       id: "board-export",                                  // the button's id (the menu's is id + "-menu")
       files: [{id: "board-pack-en", format: "pdf", lang: "en", url: "/api/…&lang=en", name: "board-pack-en.pdf"},  // label: own wording
               {id: "board-pack-ar", format: "pdf", lang: "ar", url: …}],   // url may be a function, read when chosen
       print: true,                                         // print this page (the browser's own dialog); default true
       send: {id: "report-send", label: "Send by e-mail now", run: async () => …},   // optional
     })

   The menu groups the files by format, each with its languages. "Share…" appears where the device can share a file
   (phones: WhatsApp, e-mail, …): it shares the PDF in the page's language. "Copy link" copies the page's address.
   Keyboard: Enter or ↓ opens, arrows move, Esc closes and returns to the button. Labels follow the page's language. */
(() => {
  "use strict";
  const T = (s) => (window.OpcareI18n ? window.OpcareI18n.t(s) : s);
  const ar = () => window.OpcareI18n?.lang === "ar";
  const token = () => { try { return sessionStorage.getItem("opcare-token"); } catch (e) { return null; } };
  const FORMATS = {pdf: "PDF", xlsx: "Excel", docx: "Word", csv: "CSV"};
  const LANGS = {en: "English", ar: "عربي"};
  const ICON = {
    export: '<path d="M10 2.5v9M6.2 8.2 10 12l3.8-3.8M3.5 13.5v3h13v-3" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>',
    print: '<path d="M5.5 7V3h9v4M5.5 14H3.5V8h13v6h-2M6 11.5h8V17H6z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>',
    share: '<circle cx="14.5" cy="4.5" r="2.2" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="5.5" cy="10" r="2.2" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="14.5" cy="15.5" r="2.2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="m7.5 9 5-3.2M7.5 11l5 3.2" stroke="currentColor" stroke-width="1.6"/>',
    link: '<path d="M8.5 11.5a3 3 0 0 0 4.2 0l2.6-2.6a3 3 0 0 0-4.2-4.2l-.9.9M11.5 8.5a3 3 0 0 0-4.2 0l-2.6 2.6a3 3 0 0 0 4.2 4.2l.9-.9" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    send: '<path d="m3 9.5 14-6-5.5 14-2.2-6z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>',
    file: '<path d="M5 2.5h6.5L15 6v11.5H5z M11.5 2.5V6H15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
  };
  const svg = (name) => `<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true">${ICON[name]}</svg>`;
  const toast = (m, kind) => (window.toast ? window.toast(m, kind) : console.log(m));

  async function fetchFile(f) {
    const url = typeof f.url === "function" ? f.url() : f.url;
    const res = await fetch(url, {headers: {Authorization: `Bearer ${token()}`}});
    if (!res.ok) {
      let m = `HTTP ${res.status}`;
      try { m = (await res.json()).error.message; } catch (e) { /* not JSON */ }
      throw new Error(m);
    }
    const name = (typeof f.name === "function" ? f.name() : f.name) || `report.${f.format}`;
    return new File([await res.blob()], name, {type: res.headers.get("Content-Type") || "application/octet-stream"});
  }
  function save(file) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(file); a.download = file.name;
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  }
  const canShareFiles = () => {
    try { return !!(navigator.canShare && navigator.canShare({files: [new File(["x"], "x.pdf", {type: "application/pdf"})]})); } catch (e) { return false; }
  };

  function menu(o) {
    const files = o.files || [];
    const wrap = document.createElement("div");
    wrap.className = "share";
    const btn = document.createElement("button");
    btn.type = "button"; btn.className = "btn share-btn"; btn.id = o.id;
    btn.setAttribute("aria-haspopup", "menu"); btn.setAttribute("aria-expanded", "false");
    btn.innerHTML = `${svg("export")}<span>${T(o.label || "Export")}</span><span class="share-caret" aria-hidden="true">▾</span>`;
    const box = document.createElement("div");
    box.className = "share-menu"; box.id = `${o.id}-menu`; box.setAttribute("role", "menu"); box.hidden = true;
    btn.setAttribute("aria-controls", box.id);
    const item = (icon, text, run, id, extra) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "share-item"; b.setAttribute("role", "menuitem"); b.tabIndex = -1;
      if (id) b.id = id;
      if (extra) Object.entries(extra).forEach(([k, v]) => b.setAttribute(k, v));
      b.innerHTML = `${svg(icon)}<span></span>`;
      b.querySelector("span").append(...(Array.isArray(text) ? text : [text]));
      b.addEventListener("click", async () => {
        close(true);
        b.disabled = true;
        try { await run(); } catch (e) { toast(e.message || String(e), "error"); } finally { b.disabled = false; }
      });
      return b;
    };
    const heading = (text) => { const d = document.createElement("div"); d.className = "share-head"; d.textContent = T(text); return d; };
    const span = (text, attrs = {}) => { const s = document.createElement("span"); s.textContent = text; Object.entries(attrs).forEach(([k, v]) => s.setAttribute(k, v)); return s; };

    if (files.length) {
      box.append(heading("Download"));
      for (const f of files) {
        box.append(item("file", f.label ? [span(T(f.label))] : [span(FORMATS[f.format] || f.format.toUpperCase(), {translate: "no"}), span(" · ", {translate: "no"}),
          span(f.lang ? LANGS[f.lang] : T("file"), f.lang ? {translate: "no", lang: f.lang} : {})],
          async () => save(await fetchFile(f)), f.id, {"data-file": `${f.format}${f.lang ? "-" + f.lang : ""}`}));
      }
      box.append(document.createElement("hr"));
    }
    if (o.print !== false) box.append(item("print", T("Print"), () => (typeof o.print === "function" ? o.print() : window.print()), `${o.id}-print`));
    const pdfs = files.filter((f) => f.format === "pdf");
    if (pdfs.length && canShareFiles()) {
      box.append(item("share", T("Share…"), async () => {
        const f = pdfs.find((x) => x.lang === (ar() ? "ar" : "en")) || pdfs[0];
        const file = await fetchFile(f);
        try { await navigator.share({files: [file], title: file.name}); } catch (e) { if (e.name !== "AbortError") throw e; }
      }, `${o.id}-share`));
    }
    box.append(item("link", T("Copy link"), async () => {
      await navigator.clipboard.writeText(location.href);
      toast(T("Link copied."));
    }, `${o.id}-link`));
    if (o.send) box.append(item("send", T(o.send.label || "Send by e-mail now"), o.send.run, o.send.id));

    const items = () => [...box.querySelectorAll(".share-item:not([disabled])")];
    function open() {
      box.hidden = false; btn.setAttribute("aria-expanded", "true"); wrap.classList.add("open");
      const r = btn.getBoundingClientRect();                          // open upwards when there is no room below
      box.classList.toggle("up", window.innerHeight - r.bottom < Math.min(box.scrollHeight + 16, 380) && r.top > window.innerHeight - r.bottom);
      items()[0]?.focus();
      setTimeout(() => document.addEventListener("pointerdown", outside, true));
    }
    function close(refocus) {
      if (box.hidden) return;
      box.hidden = true; btn.setAttribute("aria-expanded", "false"); wrap.classList.remove("open");
      document.removeEventListener("pointerdown", outside, true);
      if (refocus) btn.focus();
    }
    const outside = (e) => { if (!wrap.contains(e.target)) close(false); };
    btn.addEventListener("click", () => (box.hidden ? open() : close(true)));
    btn.addEventListener("keydown", (e) => { if (e.key === "ArrowDown" && box.hidden) { e.preventDefault(); open(); } });
    box.addEventListener("keydown", (e) => {
      const list = items(), i = list.indexOf(document.activeElement);
      if (e.key === "Escape") { e.preventDefault(); close(true); }
      else if (e.key === "ArrowDown") { e.preventDefault(); list[(i + 1) % list.length]?.focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); list[(i - 1 + list.length) % list.length]?.focus(); }
      else if (e.key === "Home") { e.preventDefault(); list[0]?.focus(); }
      else if (e.key === "End") { e.preventDefault(); list[list.length - 1]?.focus(); }
      else if (e.key === "Tab") close(false);
    });
    wrap.append(btn, box);
    return wrap;
  }

  window.OpcareShare = {menu, fetchFile, save};
})();
