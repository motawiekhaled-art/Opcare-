/* Opcare DAQ – screen editor (roadmap 2.3). For engineers.

   Left: the symbol and widget palette (drag onto the canvas, or click to place in the middle). Centre: the screen,
   drawn as the operators will see it, with today's values. Right: what is selected (position, size, labels in English
   and Arabic, the tag or template role behind each part, a link) or, with nothing selected, the screen itself.

   Mouse: click to select, Shift+click to add, drag on empty canvas to select an area, drag to move (10 px grid unless
   Alt is held), corner handles to resize. Pipes, cables and fences: pick the tool, click the points, double-click (or
   Enter) to finish; drag a point to move it. Keys: arrows nudge (Shift: 10 px), Delete, Ctrl+Z / Ctrl+Y, Ctrl+C / Ctrl+V,
   Ctrl+D duplicate, Ctrl+S save, Escape. Saving keeps a version; Versions brings an older one back. */
(() => {
  "use strict";
  const H = () => window.OpcareHMI;
  const SYM = () => window.OpcareSymbols;
  const L = () => window.OpcareI18n || {t: (s) => s, pick: (o, k) => o?.[k], rtl: false};
  const $ = (id) => document.getElementById(id);
  const SVGNS = "http://www.w3.org/2000/svg";
  const GRID = 10;
  const enc = encodeURIComponent;

  let ed = null;

  async function open(root, id) {
    const {api, h, toast, can} = H();
    if (!can("engineer")) { root.replaceChildren(h("p", {class: "muted"}, "Only engineers can edit screens.")); return; }
    let doc = {screen_id: "", name: "", name_ar: "", folder: "", size: {w: 1920, h: 1080}, elements: [], template: null, home: false, version: null};
    if (id) {
      const r = await api(`/api/screens/${enc(id)}`);
      if (!r.ok) throw new Error(r.data?.error?.message || `HTTP ${r.status}`);
      doc = r.data;
    }
    const [scr, tpl] = await Promise.all([api("/api/screens"), api("/api/templates")]);
    ed = {root, doc: JSON.parse(JSON.stringify(doc)), isNew: !id, sel: new Set(), undo: [], redo: [], clip: null, zoom: 0, grid: true, tool: null, draft: null,
      values: {}, roles: {}, previewAsset: null, screens: scr.ok ? scr.data.screens : [], templates: tpl.ok ? (tpl.data.templates || tpl.data) : [], dirty: false, warnings: []};
    await loadValues();
    await loadTemplateRoles();
    layout();
  }
  async function loadTemplateRoles() {
    ed.tplRoles = null;
    if (!ed.doc.template) return;
    const r = await H().api(`/api/templates/${enc(ed.doc.template)}`);
    ed.tplRoles = r.ok ? r.data.roles : [];
  }

  // ------------------------------------------------------------------ data for drawing with real values
  async function loadValues() {
    const tags = [...new Set(ed.doc.elements.flatMap((e) => Object.values(e.bind || {}).map((s) => s.tag)).filter(Boolean))];
    ed.values = {};
    if (tags.length) { const r = await H().api(`/api/values?tags=${tags.map(enc).join(",")}`); if (r.ok) ed.values = r.data; }
    if (ed.doc.template && ed.previewAsset && ed.doc.screen_id && !ed.isNew) {
      const r = await H().api(`/api/screens/${enc(ed.doc.screen_id)}/data?asset=${enc(ed.previewAsset)}`);
      if (r.ok) { ed.roles = r.data.roles; Object.assign(ed.values, r.data.values); }
    }
  }

  // ------------------------------------------------------------------ layout
  function layout() {
    const {h} = H();
    ed.root.replaceChildren(
      h("div", {class: "hmi-head"},
        h("div", {class: "hmi-title"}, h("a", {href: "#screens", class: "small"}, "Screens"), h("h1", {id: "ed-title", translate: "no"}, ed.doc.name || L().t("New screen"))),
        h("div", {class: "actions"}, h("span", {class: "hmi-status", id: "ed-status"}), h("button", {type: "button", class: "btn primary", id: "ed-save", onclick: save}, "Save"),
          !ed.isNew ? h("a", {class: "btn ghost", id: "ed-view", href: `#screen-${enc(ed.doc.screen_id)}`}, "View") : null)),
      toolbar(),
      h("div", {class: "hmi-editor"},
        h("aside", {class: "hmi-palette", id: "ed-palette", "aria-label": "Symbols and widgets"}),
        h("div", {class: "hmi-canvas-wrap", id: "ed-wrap"}),
        h("aside", {class: "hmi-props", id: "ed-props", "aria-label": "Properties"})));
    palette(); canvas(); props(); status();
    document.removeEventListener("keydown", onKey);
    document.addEventListener("keydown", onKey);
  }
  function toolbar() {
    const {h} = H();
    const b = (id, label, fn, title) => h("button", {type: "button", class: "btn ghost small", id: `ed-${id}`, title: title || label, onclick: fn}, label);
    return h("div", {class: "hmi-toolbar", role: "toolbar", "aria-label": "Editor"},
      b("undo", "Undo", undo, "Undo (Ctrl+Z)"), b("redo", "Redo", redo, "Redo (Ctrl+Y)"), h("span", {class: "sep"}),
      b("copy", "Copy", copy), b("paste", "Paste", paste), b("dup", "Duplicate", duplicate), b("delete", "Delete", del), h("span", {class: "sep"}),
      b("front", "To front", () => order(1)), b("back", "To back", () => order(-1)), h("span", {class: "sep"}),
      b("al-l", "Align left", () => align("l")), b("al-c", "Centres", () => align("c")), b("al-r", "Align right", () => align("r")),
      b("al-t", "Align top", () => align("t")), b("al-m", "Middles", () => align("m")), b("al-b", "Align bottom", () => align("b")),
      b("dist-h", "Space across", () => distribute("x")), b("dist-v", "Space down", () => distribute("y")), h("span", {class: "sep"}),
      b("pipe", "Draw pipe", () => startLine("pipe")), b("busbar", "Draw cable", () => startLine("busbar")), b("fence", "Draw fence", () => startLine("fence")),
      h("span", {class: "sep"}), b("grid", "Grid", () => { ed.grid = !ed.grid; canvas(); }), b("zoom-out", "−", () => setZoom(ed.zoomF / 1.25), "Zoom out"),
      b("zoom-fit", "Fit", () => setZoom(0)), b("zoom-in", "+", () => setZoom(ed.zoomF * 1.25), "Zoom in"), h("span", {class: "sep"}),
      b("from-asset", "From an asset…", fromAsset), !ed.isNew ? b("versions", "Versions…", versions) : null);
  }

  // ------------------------------------------------------------------ palette
  function palette() {
    const {h} = H();
    const box = $("ed-palette"), all = SYM().all;
    const search = h("input", {type: "search", id: "pal-search", placeholder: L().t("Find a symbol…"), oninput: () => draw(search.value)});
    function draw(q) {
      const ql = (q || "").toLowerCase();
      const items = Object.values(all).filter((d) => !ql || d.name.toLowerCase().includes(ql) || (d.name_ar || "").includes(q) || d.type.includes(ql));
      box.replaceChildren(search, ...SYM().cats().flatMap((cat) => {
        const list = items.filter((d) => d.cat === cat);
        return list.length ? [h("h3", {}, cat), h("div", {class: "pal-grid"}, list.map((d) => {
          const it = h("button", {type: "button", class: "pal-item", draggable: "true", "data-type": d.type, title: L().pick(d, "name"),
            onclick: () => add(d.type), ondragstart: (ev) => ev.dataTransfer.setData("text/x-opcare-symbol", d.type)});
          const svg = document.createElementNS(SVGNS, "svg");
          const w = d.w, hh = d.h;
          svg.setAttribute("viewBox", `-4 -4 ${w + 8} ${hh + 8}`);
          try { svg.innerHTML = d.draw(sample(d, w, hh)); } catch (e) { /* drawn later */ }
          it.append(svg, h("span", {}, L().pick(d, "name")));
          return it;
        }))] : [];
      }));
      search.focus();
    }
    draw("");
  }
  function sample(d, w, hh) {
    const s = {};
    (d.slots || []).forEach((k) => { s[k] = ["level", "fill", "soc", "position", "load"].includes(k) ? 60 : ["fault", "tripped", "forced", "fire", "leak", "alarm", "tamper"].includes(k) ? false
      : ["value", "value2", "speed", "temperature", "power", "floor"].includes(k) ? ({temperature: 65, power: 120, floor: 3, speed: 50}[k] ?? 42.5) : true; });
    return {w, h: hh, s, q: {}, p: {...(d.props || {})}, alarm: null, label: L().pick(d, "name"), unit: {}, rtl: L().rtl, alarms: [], trend: {value: []}};
  }

  // ------------------------------------------------------------------ canvas
  function setZoom(f) { ed.zoom = f; canvas(); }
  function canvas() {
    const wrap = $("ed-wrap"), doc = ed.doc;
    const svg = document.createElementNS(SVGNS, "svg");
    svg.setAttribute("viewBox", `0 0 ${doc.size.w} ${doc.size.h}`);
    svg.setAttribute("class", "hmi-canvas"); svg.setAttribute("id", "ed-canvas"); svg.setAttribute("translate", "no");
    const fit = Math.max(0.2, Math.min((wrap.clientWidth - 8) / doc.size.w, 1.5));
    ed.zoomF = ed.zoom || fit;
    svg.setAttribute("width", doc.size.w * ed.zoomF); svg.setAttribute("height", doc.size.h * ed.zoomF);
    let m = `<rect width="${doc.size.w}" height="${doc.size.h}" fill="${doc.background || SYM().C.bg}"/>`;
    if (ed.grid) {
      for (let x = 50; x < doc.size.w; x += 50) m += `<path class="grid-line" d="M${x} 0V${doc.size.h}"/>`;
      for (let y = 50; y < doc.size.h; y += 50) m += `<path class="grid-line" d="M0 ${y}H${doc.size.w}"/>`;
    }
    for (const e of doc.elements) m += `<g data-el="${SYM().esc(e.id)}" transform="${transform(e)}" style="cursor:move">${inner(e)}</g>`;
    m += selection();
    if (ed.draft) m += `<polyline points="${ed.draft.points.map((p) => p.join(",")).join(" ")}" fill="none" stroke="#2F6FDE" stroke-width="4" stroke-dasharray="6 4"/>`;
    svg.innerHTML = m;
    wrap.replaceChildren(svg);
    svg.addEventListener("pointerdown", onDown);
    svg.addEventListener("dblclick", onDbl);
    svg.addEventListener("dragover", (ev) => ev.preventDefault());
    svg.addEventListener("drop", (ev) => { ev.preventDefault(); const t = ev.dataTransfer.getData("text/x-opcare-symbol"); if (t) { const p = pt(ev); add(t, p.x, p.y); } });
    ed.svg = svg;
  }
  function transform(e) {
    if (SYM().all[e.type]?.line) return `translate(${e.x} ${e.y})`;
    let t = `translate(${e.x} ${e.y})`;
    if (e.rot) t += ` rotate(${e.rot} ${e.w / 2} ${e.h / 2})`;
    if (e.flip) t += ` translate(${e.w} 0) scale(-1 1)`;
    return t;
  }
  function inner(e) {
    const d = SYM().all[e.type];
    if (!d) return "";
    const s = {}, q = {}, unit = {};
    for (const [slot, src] of Object.entries(e.bind || {})) {
      const t = src.tag || ed.roles[src.role], x = t ? ed.values[t] : null;
      if (x) { s[slot] = x.v; q[slot] = x.q; unit[slot] = x.unit; } else if (!t || !src.tag) s[slot] = sample(d, 1, 1).s[slot];
    }
    const c = {w: e.w, h: e.h, s, q, unit, p: e.props || {}, alarm: null, label: L().pick(e, "label"), rtl: L().rtl,
      points: e.points ? e.points.map(([x, y]) => [x - e.x, y - e.y]) : null, alarms: [], trend: {value: []}};
    let g;
    try { g = d.draw(c); } catch (err) { g = `<rect width="${e.w}" height="${e.h}" fill="none" stroke="#C8102E"/>`; }
    if (!d.widget && !d.line && e.label && e.props?.label_pos !== "none") g += `<text x="${e.w / 2}" y="${e.props?.label_pos === "above" ? -8 : e.h + 16}" text-anchor="middle" font-size="13" fill="#1F2933">${SYM().esc(L().pick(e, "label"))}</text>`;
    // a transparent box over the element: an easy target for the mouse
    if (!d.line) g += `<rect width="${e.w}" height="${e.h}" fill="transparent"/>`;
    return g;
  }
  function selection() {
    let m = "";
    for (const id of ed.sel) {
      const e = byId(id); if (!e) continue;
      m += `<rect class="sel-box" x="${e.x - 3}" y="${e.y - 3}" width="${e.w + 6}" height="${e.h + 6}"/>`;
      if (ed.sel.size === 1) {
        if (e.points) e.points.forEach((p, i) => { m += `<rect class="handle pt" data-pt="${i}" x="${p[0] - 5}" y="${p[1] - 5}" width="10" height="10"/>`; });
        else for (const [k, x, y] of [["nw", e.x, e.y], ["ne", e.x + e.w, e.y], ["sw", e.x, e.y + e.h], ["se", e.x + e.w, e.y + e.h]]) m += `<rect class="handle" data-h="${k}" x="${x - 6}" y="${y - 6}" width="12" height="12"/>`;
      }
    }
    return m;
  }
  const byId = (id) => ed.doc.elements.find((e) => e.id === id);
  function pt(ev) {
    const p = ed.svg.createSVGPoint(); p.x = ev.clientX; p.y = ev.clientY;
    const r = p.matrixTransform(ed.svg.getScreenCTM().inverse());
    return {x: r.x, y: r.y};
  }
  const snap = (v, ev) => (ed.grid && !ev?.altKey ? Math.round(v / GRID) * GRID : Math.round(v));

  // ------------------------------------------------------------------ mouse
  function onDown(ev) {
    const p = pt(ev);
    if (ed.tool) {                                  // drawing a line: each click is a point; a second click on the same spot finishes it
      const q = [snap(p.x, ev), snap(p.y, ev)], last = ed.draft.points[ed.draft.points.length - 1], now = Date.now();
      if (last && Math.abs(last[0] - q[0]) <= GRID && Math.abs(last[1] - q[1]) <= GRID && now - (ed.draft.at || 0) < 400) { finishLine(); return; }
      ed.draft.points.push(q); ed.draft.at = now;
      canvas(); return;
    }
    const handle = ev.target.closest("[data-h]"), point = ev.target.closest("[data-pt]"), g = ev.target.closest("[data-el]");
    if (handle || point) { drag(ev, p, {resize: handle?.dataset.h, point: point ? Number(point.dataset.pt) : null}); return; }
    if (g) {
      const id = g.dataset.el;
      if (ev.shiftKey) { ed.sel.has(id) ? ed.sel.delete(id) : ed.sel.add(id); }
      else if (!ed.sel.has(id)) { ed.sel = new Set([id]); }
      canvas(); props();
      drag(ev, p, {move: true});
      return;
    }
    // empty canvas: select an area
    if (!ev.shiftKey) ed.sel.clear();
    const start = p;
    const rub = document.createElementNS(SVGNS, "rect"); rub.setAttribute("class", "rubber"); ed.svg.append(rub);
    const move = (e2) => {
      const q = pt(e2), x = Math.min(start.x, q.x), y = Math.min(start.y, q.y);
      rub.setAttribute("x", x); rub.setAttribute("y", y); rub.setAttribute("width", Math.abs(q.x - start.x)); rub.setAttribute("height", Math.abs(q.y - start.y));
    };
    const up = (e2) => {
      window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
      const q = pt(e2), x0 = Math.min(start.x, q.x), y0 = Math.min(start.y, q.y), x1 = Math.max(start.x, q.x), y1 = Math.max(start.y, q.y);
      if (x1 - x0 > 4 || y1 - y0 > 4) ed.doc.elements.forEach((e) => { if (e.x >= x0 && e.y >= y0 && e.x + e.w <= x1 && e.y + e.h <= y1) ed.sel.add(e.id); });
      canvas(); props();
    };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  }
  function drag(ev, start, how) {
    const before = JSON.stringify(ed.doc.elements);
    const orig = new Map([...ed.sel].map((id) => [id, JSON.parse(JSON.stringify(byId(id)))]));
    let moved = false;
    const move = (e2) => {
      const q = pt(e2), dx = q.x - start.x, dy = q.y - start.y;
      if (!moved && Math.abs(dx) < 2 && Math.abs(dy) < 2) return;
      moved = true;
      for (const [id, o] of orig) {
        const e = byId(id);
        if (how.move) {
          const nx = snap(o.x + dx, e2), ny = snap(o.y + dy, e2);
          if (o.points) e.points = o.points.map(([x, y]) => [x + nx - o.x, y + ny - o.y]);
          e.x = nx; e.y = ny;
        } else if (how.point !== null && how.point !== undefined) {
          e.points[how.point] = [snap(o.points[how.point][0] + dx, e2), snap(o.points[how.point][1] + dy, e2)];
          fitLine(e);
        } else if (how.resize) {
          let {x, y, w, h} = o;
          if (how.resize.includes("e")) w = Math.max(10, snap(o.w + dx, e2));
          if (how.resize.includes("s")) h = Math.max(10, snap(o.h + dy, e2));
          if (how.resize.includes("w")) { const nx = snap(o.x + dx, e2); w = Math.max(10, o.w + o.x - nx); x = o.x + o.w - w; }
          if (how.resize.includes("n")) { const ny = snap(o.y + dy, e2); h = Math.max(10, o.h + o.y - ny); y = o.y + o.h - h; }
          if (e2.shiftKey && SYM().all[e.type] && !SYM().all[e.type].widget) { const r = o.w / o.h; if (w / h > r) w = Math.round(h * r); else h = Math.round(w / r); }
          Object.assign(e, {x, y, w, h});
        }
      }
      canvas();
    };
    const up = () => {
      window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
      if (moved) { pushUndo(before); props(); }
    };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  }
  function fitLine(e) {
    const xs = e.points.map((p) => p[0]), ys = e.points.map((p) => p[1]);
    e.x = Math.min(...xs); e.y = Math.min(...ys); e.w = Math.max(1, Math.max(...xs) - e.x); e.h = Math.max(1, Math.max(...ys) - e.y);
  }
  function startLine(type) {
    ed.tool = type; ed.draft = {type, points: []}; ed.sel.clear();
    status(L().t("Click the points; double-click or Enter to finish, Escape to cancel."));
    canvas(); props();
  }
  function finishLine() {
    const d = ed.draft;
    ed.tool = null; ed.draft = null;
    if (d && d.points.length >= 2) {
      const before = JSON.stringify(ed.doc.elements);
      const pts = d.points.filter((p, i, a) => i === 0 || p[0] !== a[i - 1][0] || p[1] !== a[i - 1][1]);
      const e = {id: newId(d.type), type: d.type, points: pts, x: 0, y: 0, w: 1, h: 1, props: {...(SYM().all[d.type].props || {})}};
      fitLine(e);
      ed.doc.elements.push(e); ed.sel = new Set([e.id]); pushUndo(before);
    }
    status(); canvas(); props();
  }
  function onDbl() { if (ed.tool) finishLine(); }

  // ------------------------------------------------------------------ editing
  function newId(type) { let i = 1; while (byId(`${type}-${i}`)) i++; return `${type}-${i}`; }
  function add(type, x, y) {
    const d = SYM().all[type];
    if (d.line) { startLine(type); return; }
    const before = JSON.stringify(ed.doc.elements);
    const cx = x ?? ed.doc.size.w / 2, cy = y ?? ed.doc.size.h / 2;
    const e = {id: newId(type), type, x: snap(cx - d.w / 2), y: snap(cy - d.h / 2), w: d.w, h: d.h};
    if (d.props) e.props = JSON.parse(JSON.stringify(d.props));
    if (type === "text" || type === "button" || type === "frame" || type === "kpi") e.label = L().pick(d, "name");
    ed.doc.elements.push(e); ed.sel = new Set([e.id]);
    pushUndo(before); canvas(); props();
  }
  function pushUndo(before) {
    ed.undo.push(before); if (ed.undo.length > 100) ed.undo.shift();
    ed.redo = []; ed.dirty = true; status();
  }
  function undo() { if (!ed.undo.length) return; ed.redo.push(JSON.stringify(ed.doc.elements)); ed.doc.elements = JSON.parse(ed.undo.pop()); ed.sel = new Set([...ed.sel].filter(byId)); ed.dirty = true; canvas(); props(); status(); }
  function redo() { if (!ed.redo.length) return; ed.undo.push(JSON.stringify(ed.doc.elements)); ed.doc.elements = JSON.parse(ed.redo.pop()); ed.sel = new Set([...ed.sel].filter(byId)); ed.dirty = true; canvas(); props(); status(); }
  function copy() { ed.clip = [...ed.sel].map(byId).filter(Boolean).map((e) => JSON.parse(JSON.stringify(e))); status(L().t("{n} copied", {n: ed.clip.length})); }
  function paste(offset = 20) {
    if (!ed.clip?.length) return;
    const before = JSON.stringify(ed.doc.elements);
    ed.sel = new Set();
    for (const o of ed.clip) {
      const e = {...JSON.parse(JSON.stringify(o)), id: newId(o.type), x: o.x + offset, y: o.y + offset};
      if (e.points) e.points = e.points.map(([x, y]) => [x + offset, y + offset]);
      ed.doc.elements.push(e); ed.sel.add(e.id);
    }
    ed.clip = ed.clip.map((o) => ({...o, x: o.x + offset, y: o.y + offset, points: o.points?.map(([x, y]) => [x + offset, y + offset])}));
    pushUndo(before); canvas(); props();
  }
  function duplicate() { copy(); paste(); }
  function del() {
    if (!ed.sel.size) return;
    const before = JSON.stringify(ed.doc.elements);
    ed.doc.elements = ed.doc.elements.filter((e) => !ed.sel.has(e.id)); ed.sel.clear();
    pushUndo(before); canvas(); props();
  }
  function order(dir) {
    if (!ed.sel.size) return;
    const before = JSON.stringify(ed.doc.elements);
    const picked = ed.doc.elements.filter((e) => ed.sel.has(e.id)), rest = ed.doc.elements.filter((e) => !ed.sel.has(e.id));
    ed.doc.elements = dir > 0 ? [...rest, ...picked] : [...picked, ...rest];
    pushUndo(before); canvas();
  }
  function align(how) {
    const els = [...ed.sel].map(byId).filter(Boolean);
    if (els.length < 2) { status(L().t("Select two or more to align.")); return; }
    const before = JSON.stringify(ed.doc.elements);
    const x0 = Math.min(...els.map((e) => e.x)), x1 = Math.max(...els.map((e) => e.x + e.w)), y0 = Math.min(...els.map((e) => e.y)), y1 = Math.max(...els.map((e) => e.y + e.h));
    for (const e of els) {
      const ox = e.x, oy = e.y;
      if (how === "l") e.x = x0; if (how === "r") e.x = x1 - e.w; if (how === "c") e.x = Math.round((x0 + x1) / 2 - e.w / 2);
      if (how === "t") e.y = y0; if (how === "b") e.y = y1 - e.h; if (how === "m") e.y = Math.round((y0 + y1) / 2 - e.h / 2);
      if (e.points) e.points = e.points.map(([x, y]) => [x + e.x - ox, y + e.y - oy]);
    }
    pushUndo(before); canvas(); props();
  }
  function distribute(axis) {
    const els = [...ed.sel].map(byId).filter(Boolean).sort((a, b) => a[axis] - b[axis]);
    if (els.length < 3) { status(L().t("Select three or more to space evenly.")); return; }
    const before = JSON.stringify(ed.doc.elements), size = axis === "x" ? "w" : "h";
    const total = els.reduce((s, e) => s + e[size], 0), span = els[els.length - 1][axis] + els[els.length - 1][size] - els[0][axis], gap = (span - total) / (els.length - 1);
    let pos = els[0][axis];
    for (const e of els) { const o = e[axis]; e[axis] = Math.round(pos); if (e.points) e.points = e.points.map((p) => axis === "x" ? [p[0] + e.x - o, p[1]] : [p[0], p[1] + e.y - o]); pos += e[size] + gap; }
    pushUndo(before); canvas(); props();
  }
  function onKey(ev) {
    if (!ed || !document.body.contains(ed.root) || ed.root.hidden || !location.hash.startsWith("#screen-")) return;
    const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
    const mod = ev.ctrlKey || ev.metaKey;
    if (mod && ev.key.toLowerCase() === "s") { ev.preventDefault(); save(); return; }
    if (typing) return;
    if (ed.tool && ev.key === "Enter") { finishLine(); return; }
    if (ev.key === "Escape") { if (ed.tool) { ed.tool = null; ed.draft = null; status(); } ed.sel.clear(); canvas(); props(); return; }
    if (mod && ev.key.toLowerCase() === "z") { ev.preventDefault(); ev.shiftKey ? redo() : undo(); return; }
    if (mod && ev.key.toLowerCase() === "y") { ev.preventDefault(); redo(); return; }
    if (mod && ev.key.toLowerCase() === "c") { copy(); return; }
    if (mod && ev.key.toLowerCase() === "v") { paste(); return; }
    if (mod && ev.key.toLowerCase() === "d") { ev.preventDefault(); duplicate(); return; }
    if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); del(); return; }
    const arrows = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    if (arrows[ev.key] && ed.sel.size) {
      ev.preventDefault();
      const [dx, dy] = arrows[ev.key].map((v) => v * (ev.shiftKey ? 10 : 1)), before = JSON.stringify(ed.doc.elements);
      ed.sel.forEach((id) => { const e = byId(id); e.x += dx; e.y += dy; if (e.points) e.points = e.points.map(([x, y]) => [x + dx, y + dy]); });
      pushUndo(before); canvas(); props();
    }
  }

  // ------------------------------------------------------------------ properties
  function field(label, input, help) { const {h} = H(); return h("label", {class: "field"}, h("span", {}, label), input, help ? h("span", {class: "muted small"}, help) : null); }
  function props() {
    const {h} = H();
    const box = $("ed-props");
    const els = [...ed.sel].map(byId).filter(Boolean);
    if (!els.length) { box.replaceChildren(...screenProps().filter(Boolean)); return; }
    if (els.length > 1) { box.replaceChildren(h("h3", {}, L().t("{n} selected", {n: els.length})), h("p", {class: "muted small"}, "Align, space, copy or delete them with the toolbar.")); return; }
    const e = els[0], d = SYM().all[e.type];
    const set = (fn) => { const before = JSON.stringify(ed.doc.elements); fn(); pushUndo(before); canvas(); };
    const num = (k) => h("input", {type: "number", value: e[k], "aria-label": k, onchange: (ev) => set(() => { const nv = Number(ev.target.value), o = e[k]; e[k] = nv; if (e.points && (k === "x" || k === "y")) e.points = e.points.map((p) => k === "x" ? [p[0] + nv - o, p[1]] : [p[0], p[1] + nv - o]); })});
    const out = [h("h3", {}, L().pick(d, "name"), " ", h("span", {class: "muted small mono", translate: "no"}, e.id)),
      field("Label", h("input", {id: "p-label", value: e.label || "", onchange: (ev) => set(() => { e.label = ev.target.value || undefined; })})),
      field("Label in Arabic", h("input", {id: "p-label-ar", dir: "rtl", value: e.label_ar || "", onchange: (ev) => set(() => { e.label_ar = ev.target.value || undefined; })})),
      d.line ? null : h("div", {class: "field"}, h("span", {}, "Position and size"), h("div", {class: "xy"}, num("x"), num("y"), num("w"), num("h"))),
      d.line || d.widget ? null : h("div", {class: "form-grid"},
        field("Turn", h("select", {id: "p-rot", onchange: (ev) => set(() => { e.rot = Number(ev.target.value) || undefined; })}, [0, 90, 180, 270].map((r) => h("option", {value: r, selected: (e.rot || 0) === r ? true : undefined}, `${r}°`)))),
        h("label", {class: "check"}, h("input", {type: "checkbox", id: "p-flip", checked: e.flip ? true : undefined, onchange: (ev) => set(() => { e.flip = ev.target.checked || undefined; })}), " Mirror"),
        field("Label", h("select", {id: "p-label-pos", onchange: (ev) => set(() => { e.props = {...(e.props || {}), label_pos: ev.target.value}; })},
          [["below", "Below"], ["above", "Above"], ["none", "Hidden"]].map(([v, t]) => h("option", {value: v, selected: (e.props?.label_pos || "below") === v ? true : undefined}, t)))))];
    // bindings
    if ((d.slots || []).length) {
      out.push(h("h3", {}, "Shows"), h("p", {class: "muted small"}, ed.doc.template ? "A tag, or a role of the template (filled in for each asset)." : "The tag behind each part."));
      for (const slot of d.slots) out.push(bindRow(e, slot, set));
    }
    // type-specific settings
    const extra = Object.keys(d.props || {}).filter((k) => k !== "states");
    if (extra.length) out.push(h("h3", {}, "Settings"), ...extra.map((k) => field(k.replace(/_/g, " "), h("input", {name: `prop-${k}`, value: e.props?.[k] ?? "", onchange: (ev) => set(() => {
      const raw = ev.target.value, v = raw === "" ? null : (!Number.isNaN(Number(raw)) ? Number(raw) : raw === "true" ? true : raw === "false" ? false : raw);
      e.props = {...(e.props || {}), [k]: v};
    })}))));
    if (e.type === "state") out.push(field("States (one per line: value = English = Arabic)", h("textarea", {id: "p-states", rows: 4, onchange: (ev) => set(() => {
      e.props = {...(e.props || {}), states: ev.target.value.split("\n").map((l) => l.split("=").map((x) => x.trim())).filter((x) => x[0] !== "").map(([value, text, text_ar]) => ({value, text: text || value, text_ar: text_ar || undefined}))};
    })}, (e.props?.states || []).map((x) => `${x.value} = ${x.text}${x.text_ar ? " = " + x.text_ar : ""}`).join("\n"))));
    if (e.type === "alarms" || e.type === "frame" || e.type === "button") out.push(field("Alarms of area (optional)", h("input", {id: "p-area", value: e.props?.area || "", onchange: (ev) => set(() => { e.props = {...(e.props || {}), area: ev.target.value || undefined}; })}), "Shows the most important alarm of that area"));
    // what it stands for, and where a click goes
    out.push(h("h3", {}, "Asset and link"),
      field("Asset (faceplate, alarms)", h("input", {id: "p-asset", value: e.asset || "", placeholder: "gc.ps1.p1", onchange: (ev) => set(() => { e.asset = ev.target.value.trim() || undefined; })})),
      field("A click opens", h("select", {id: "p-link", onchange: (ev) => set(() => {
        const v = ev.target.value;
        e.link = !v ? undefined : v.startsWith("page:") ? {page: v.slice(5)} : {screen: v.slice(7), asset: e.link?.asset};
        props();
      })}, h("option", {value: ""}, "its faceplate"),
        ed.screens.filter((s) => s.screen_id !== ed.doc.screen_id).map((s) => h("option", {value: `screen:${s.screen_id}`, selected: e.link?.screen === s.screen_id ? true : undefined}, `${L().t("Screen")}: ${L().pick(s, "name")}`)),
        [["alarms", "Alarms"], ["alarms-notify", "Who is on call"], ["live", "Live values"]].map(([p, t]) => h("option", {value: `page:${p}`, selected: e.link?.page === p ? true : undefined}, `${L().t("Page")}: ${L().t(t)}`)))),
      e.link?.screen && ed.screens.find((s) => s.screen_id === e.link.screen)?.template ? field("For the asset", h("input", {id: "p-link-asset", value: e.link.asset || "", onchange: (ev) => set(() => { e.link.asset = ev.target.value.trim() || undefined; })})) : null);
    box.replaceChildren(...out.filter(Boolean));
  }
  function bindRow(e, slot, set) {
    const {h, api} = H();
    const src = e.bind?.[slot] || {};
    const tpl = ed.doc.template ? {roles: ed.tplRoles || []} : null;
    const listId = `tags-${slot}`;
    const input = h("input", {name: `bind-${slot}`, list: listId, value: src.tag || "", placeholder: "site.device.tag", translate: "no",
      oninput: async (ev) => {
        const q = ev.target.value.trim();
        if (q.length < 2) return;
        const r = await api(`/api/tags?q=${enc(q)}&limit=30`);
        if (r.ok) $(listId)?.replaceChildren(...r.data.map((t) => h("option", {value: t.tag_id}, `${t.tag_id}${t.unit ? " (" + t.unit + ")" : ""}`)));
      },
      onchange: (ev) => set(async () => { const v = ev.target.value.trim(); bindSet(e, slot, v ? {tag: v} : null); await loadValues(); canvas(); })});
    const role = tpl ? h("select", {name: `role-${slot}`, onchange: (ev) => set(() => { bindSet(e, slot, ev.target.value ? {role: ev.target.value} : null); })},
      h("option", {value: ""}, "— role —"), (tpl.roles || []).map((r) => h("option", {value: r.role, selected: src.role === r.role ? true : undefined}, r.label || r.role))) : null;
    return h("div", {class: "bind-row"}, h("span", {}, H().slotText(slot)), h("div", {}, role && !src.tag ? role : input, role ? h("datalist", {id: listId}) : h("datalist", {id: listId})));
  }
  function bindSet(e, slot, v) {
    e.bind = {...(e.bind || {})};
    if (v) e.bind[slot] = v; else delete e.bind[slot];
    if (!Object.keys(e.bind).length) delete e.bind;
  }
  function screenProps() {
    const {h} = H();
    const d = ed.doc;
    const set = (fn) => { fn(); ed.dirty = true; status(); };
    return [h("h3", {}, "Screen"),
      ed.isNew ? field("Screen id", h("input", {id: "s-id", value: d.screen_id, placeholder: "pump-station", onchange: (ev) => set(() => { d.screen_id = ev.target.value.trim().toLowerCase(); })}), "Lower-case letters, digits and dashes") : null,
      field("Name", h("input", {id: "s-name", value: d.name || "", required: true, onchange: (ev) => set(() => { d.name = ev.target.value; $("ed-title").textContent = d.name; })})),
      field("Name in Arabic", h("input", {id: "s-name-ar", dir: "rtl", value: d.name_ar || "", onchange: (ev) => set(() => { d.name_ar = ev.target.value || null; })})),
      field("Folder", h("input", {id: "s-folder", value: d.folder || "", placeholder: "Water", onchange: (ev) => set(() => { d.folder = ev.target.value || null; })})),
      field("Folder in Arabic", h("input", {id: "s-folder-ar", dir: "rtl", value: d.folder_ar || "", placeholder: "المياه", onchange: (ev) => set(() => { d.folder_ar = ev.target.value || null; })})),
      h("div", {class: "field"}, h("span", {}, "Size (px)"), h("div", {class: "xy"},
        h("input", {type: "number", id: "s-w", value: d.size.w, onchange: (ev) => set(() => { d.size.w = Number(ev.target.value); canvas(); })}),
        h("input", {type: "number", id: "s-h", value: d.size.h, onchange: (ev) => set(() => { d.size.h = Number(ev.target.value); canvas(); })}))),
      field("For every asset of a template (optional)", h("select", {id: "s-template", onchange: (ev) => set(async () => { d.template = ev.target.value || null; await loadTemplateRoles(); props(); })},
        h("option", {value: ""}, "— a screen of its own —"), ed.templates.map((t) => h("option", {value: t.template_id, selected: d.template === t.template_id ? true : undefined}, t.name))),
        "Then parts can show a role (\"flow\"), and the screen works for each asset of it"),
      d.template && !ed.isNew ? field("Show the values of", h("input", {id: "s-preview-asset", value: ed.previewAsset || "", placeholder: "asset id", onchange: async (ev) => { ed.previewAsset = ev.target.value.trim() || null; await loadValues(); canvas(); }})) : null,
      h("label", {class: "check"}, h("input", {type: "checkbox", id: "s-home", checked: d.home ? true : undefined, onchange: (ev) => set(() => { d.home = ev.target.checked; })}), " Home screen (opens first)"),
      ed.warnings.length ? h("div", {class: "muted small", id: "ed-warnings"}, h("b", {}, "Not shown yet: "), ed.warnings.join("; ")) : null,
      !ed.isNew ? h("p", {}, h("button", {type: "button", class: "btn danger-ghost small", id: "ed-delete-screen", onclick: removeScreen}, "Delete this screen")) : null];
  }
  function status(text) {
    const el = $("ed-status");
    if (el) el.textContent = text || (ed.dirty ? L().t("Not saved") : ed.doc.version ? L().t("Saved · version {v}", {v: ed.doc.version}) : "");
  }

  // ------------------------------------------------------------------ save, versions, delete
  async function save() {
    const {api, toast} = H();
    const d = ed.doc;
    const body = {...d, base_version: ed.isNew ? undefined : d.version};
    const r = ed.isNew ? await api("/api/screens", "POST", body) : await api(`/api/screens/${enc(d.screen_id)}`, "PUT", body);
    if (!r.ok) { toast(r.data?.error?.message ? r.data.error.message.charAt(0).toUpperCase() + r.data.error.message.slice(1) + "." : `HTTP ${r.status}`, "error"); return false; }
    ed.warnings = r.data.warnings || [];
    ed.doc = {...ed.doc, version: r.data.version};
    ed.dirty = false;
    toast(L().t("Saved (version {v}).", {v: r.data.version}) + (ed.warnings.length ? " " + L().t("{n} part(s) not shown yet.", {n: ed.warnings.length}) : ""));
    if (ed.isNew) { ed.isNew = false; location.hash = `#screen-edit-${enc(d.screen_id)}`; return true; }
    layout();
    return true;
  }
  async function versions() {
    const {api, h, toast} = H();
    const r = await api(`/api/screens/${enc(ed.doc.screen_id)}/versions`);
    if (!r.ok) return;
    const box = h("div", {class: "confirm", id: "ed-versions"}, h("h3", {}, "Versions"),
      h("table", {class: "grid compact"}, h("tbody", {}, r.data.versions.map((x) => h("tr", {},
        h("td", {}, `v${x.version}`), h("td", {class: "small"}, new Date(x.saved).toLocaleString(L().locale)), h("td", {class: "small", translate: "no"}, x.saved_by),
        h("td", {class: "small"}, L().t("{n} elements", {n: x.elements})),
        h("td", {}, x.version === ed.doc.version ? h("span", {class: "muted small"}, "current") : h("button", {type: "button", class: "btn ghost small", "data-restore": x.version, onclick: async () => {
          const rr = await api(`/api/screens/${enc(ed.doc.screen_id)}/restore`, "POST", {version: x.version});
          if (!rr.ok) { toast(rr.data?.error?.message || "Failed", "error"); return; }
          toast(L().t("Version {a} brought back as version {b}.", {a: x.version, b: rr.data.version}));
          await open(ed.root, ed.doc.screen_id);
        }}, "Bring back")))))),
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => box.remove()}, "Close")));
    $("ed-props").prepend(box);
  }
  async function removeScreen() {
    const {api, toast} = H();
    if (!ed.confirmDelete) { ed.confirmDelete = true; toast(L().t("Press Delete this screen again to delete it."), "error"); return; }
    const r = await api(`/api/screens/${enc(ed.doc.screen_id)}`, "DELETE");
    if (!r.ok) { toast(r.data?.error?.message || "Failed", "error"); return; }
    toast(L().t("Screen deleted.")); location.hash = "#screens";
  }

  // ------------------------------------------------------------------ a first screen from an asset
  async function fromAsset() {
    const {api, h, toast} = H();
    const r = await api("/api/assets");
    if (!r.ok) return;
    const sel = h("select", {id: "fa-asset", translate: "no"}, r.data.assets.filter((a) => a.kind === "equipment" || a.template).map((a) => h("option", {value: a.asset_id}, `${a.name} (${a.asset_id})`)));
    const box = h("div", {class: "confirm", id: "ed-from-asset"}, h("h3", {}, "Add the values of an asset"),
      h("p", {class: "muted small"}, "A frame with a value for each of its tags; arrange them afterwards."), sel,
      h("div", {class: "row-end"}, h("button", {type: "button", class: "btn ghost", onclick: () => box.remove()}, "Cancel"),
        h("button", {type: "button", class: "btn primary", id: "fa-go", onclick: async () => {
          const a = await api(`/api/assets/${enc(sel.value)}`);
          if (!a.ok) { toast(a.data?.error?.message || "Failed", "error"); return; }
          const tags = (a.data.tag_bindings || []).filter((t) => t.tag_id);
          const before = JSON.stringify(ed.doc.elements), x0 = 40, y0 = 40 + Math.max(0, ...ed.doc.elements.map((e) => e.y + e.h)) % (ed.doc.size.h - 300);
          const cols = 3, cw = 300, rh = 54, rows = Math.ceil(tags.length / cols);
          ed.doc.elements.push({id: newId("frame"), type: "frame", x: x0, y: y0, w: cols * cw + 20, h: rows * rh + 40, label: a.data.name, asset: a.data.asset_id});
          tags.forEach((t, i) => {
            const isBool = t.data_type === "bool", x = x0 + 10 + (i % cols) * cw, y = y0 + 34 + Math.floor(i / cols) * rh;
            ed.doc.elements.push({id: newId("text"), type: "text", x, y, w: 140, h: 40, label: t.label || t.role || t.tag_id, props: {size: 13}});
            ed.doc.elements.push({id: newId(isBool ? "state" : "value"), type: isBool ? "state" : "value", x: x + 145, y, w: 140, h: 40, bind: {value: {tag: t.tag_id}}, asset: a.data.asset_id,
              props: isBool ? {states: [{value: "true", text: "On", text_ar: "تشغيل"}, {value: "false", text: "Off", text_ar: "إيقاف"}]} : {}});
          });
          pushUndo(before); box.remove(); await loadValues(); canvas(); props();
          toast(L().t("{n} values added.", {n: tags.length}));
        }}, "Add")));
    $("ed-props").prepend(box);
  }

  window.OpcareHMIEditor = {open};
})();
