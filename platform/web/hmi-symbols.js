/* Opcare DAQ – ISA-101 symbol and widget library (roadmap 2.3).

   High-performance HMI: grey equipment on a grey background, colour only for what needs attention. Running and open
   are dark, stopped and closed are light; a liquid level is a muted blue; an alarm puts its priority marker next to
   the equipment (shape, colour and number together, so it reads without colour too: 1 red square critical, 2 orange
   triangle high, 3 yellow diamond medium, 4 blue circle low; it blinks until acknowledged); a value of Bad quality is
   shown as "?" with a dashed outline, never as a stale number.

   Every entry: {cat, name, name_ar, w, h, slots, props, draw(c)} where draw returns SVG markup in a w x h box and c is
   {w, h, s: {slot: value}, q: {slot: quality}, p: props, alarm: {priority, acked} | null, label, unit: {slot: unit}}.
   The slots match daq_platform/screens.py. */
(() => {
  "use strict";
  const C = {bg: "#E3E5E8", line: "#3F4650", dark: "#4E5661", light: "#F4F5F6", mid: "#A7AEB7", liquid: "#93AECB", text: "#1F2933",
    muted: "#69727D", bad: "#8E96A0", white: "#FFFFFF"};
  const PRIO = {critical: {c: "#C8102E", n: "1", shape: "square"}, high: {c: "#E06D10", n: "2", shape: "triangle"},
    medium: {c: "#E8B800", n: "3", shape: "diamond"}, low: {c: "#2F6FDE", n: "4", shape: "circle"}};
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (ch) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[ch]);
  const isTrue = (v) => v === true || v === 1 || v === "1" || (typeof v === "string" && /^(on|open|opened|true|running|run|yes|charging|online|recording|live|forced|fire|alarm|tripped|leak)$/i.test(v)) || (typeof v === "number" && v > 0 && !Number.isNaN(v));
  const bad = (c, slot) => c.q && c.q[slot] !== undefined && c.q[slot] !== null && c.q[slot] < 64;
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : typeof v === "string" && v.trim() !== "" && !Number.isNaN(Number(v)) ? Number(v) : null);
  function fmt(v, d) {
    if (v === null || v === undefined) return "—";
    if (typeof v === "boolean") return v ? "ON" : "OFF";
    const n = num(v);
    if (n === null) return String(v);
    const dec = d ?? (Math.abs(n) >= 100 ? 0 : Math.abs(n) >= 10 ? 1 : 2);
    return n.toLocaleString("en-US", {minimumFractionDigits: dec, maximumFractionDigits: dec});
  }
  const fill = (on) => (on ? C.dark : C.light);
  const stroke = (c, fault) => (fault ? PRIO.high.c : C.line);
  const sw = (c) => Math.max(1.5, Math.min(c.w, c.h) / 30);

  function marker(prio, x, y, size, acked) {
    const p = PRIO[prio];
    if (!p) return "";
    const r = size / 2, cls = acked ? "hmi-amark" : "hmi-amark hmi-blink";
    let shape;
    if (p.shape === "square") shape = `<rect x="${x - r}" y="${y - r}" width="${size}" height="${size}" fill="${p.c}" stroke="#000" stroke-width="1"/>`;
    else if (p.shape === "triangle") shape = `<path d="M${x} ${y - r * 1.1} L${x + r * 1.15} ${y + r * 0.9} L${x - r * 1.15} ${y + r * 0.9} Z" fill="${p.c}" stroke="#000" stroke-width="1"/>`;
    else if (p.shape === "diamond") shape = `<path d="M${x} ${y - r * 1.15} L${x + r * 1.15} ${y} L${x} ${y + r * 1.15} L${x - r * 1.15} ${y} Z" fill="${p.c}" stroke="#000" stroke-width="1"/>`;
    else shape = `<circle cx="${x}" cy="${y}" r="${r}" fill="${p.c}" stroke="#000" stroke-width="1"/>`;
    return `<g class="${cls}" data-prio="${prio}">${shape}<text x="${x}" y="${y + size * 0.18}" text-anchor="middle" font-size="${size * 0.62}" font-weight="700" fill="${prio === "medium" || prio === "high" ? "#000" : "#fff"}" stroke="none">${p.n}</text></g>`;
  }
  // the alarm marker at the top-right corner of a symbol; a symbol in alarm also gets a thin outline in the priority colour
  function alarmed(c, body) {
    if (!c.alarm) return body;
    const p = PRIO[c.alarm.priority], m = Math.max(14, Math.min(26, Math.min(c.w, c.h) * 0.42));
    return `<rect x="-3" y="-3" width="${c.w + 6}" height="${c.h + 6}" fill="none" stroke="${p.c}" stroke-width="2" rx="3" class="hmi-aframe"/>` + body + marker(c.alarm.priority, c.w + 2, -2, m, c.alarm.acked);
  }
  const badMark = (c) => `<text x="${c.w / 2}" y="${c.h / 2 + 6}" text-anchor="middle" font-size="${Math.min(c.w, c.h) * 0.45}" font-weight="700" fill="${C.bad}">?</text>`;

  // ------------------------------------------------------------------ symbols
  const S = {};
  const def = (type, o) => { S[type] = {type, ...o}; };

  def("pump", {cat: "Water", name: "Pump", name_ar: "مضخة", w: 70, h: 70, slots: ["running", "fault", "speed"], draw(c) {
    const on = isTrue(c.s.running), f = isTrue(c.s.fault), r = Math.min(c.w, c.h) / 2 - sw(c);
    const cx = c.w / 2, cy = c.h / 2;
    let g = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${fill(on)}" stroke="${stroke(c, f)}" stroke-width="${sw(c)}" ${bad(c, "running") ? 'stroke-dasharray="4 3"' : ""}/>`;
    g += `<path d="M${cx} ${cy - r} L${cx + r} ${cy - r} L${cx + r} ${cy - r * 0.55}" fill="none" stroke="${stroke(c, f)}" stroke-width="${sw(c)}"/>`;
    g += `<path d="M${cx - r * 0.45} ${cy - r * 0.55} L${cx + r * 0.6} ${cy} L${cx - r * 0.45} ${cy + r * 0.55} Z" fill="${on ? C.light : C.dark}" opacity=".9"/>`;
    if (bad(c, "running")) g += badMark(c);
    return alarmed(c, g);
  }});
  def("fan", {cat: "HVAC", name: "Fan / blower", name_ar: "مروحة", w: 70, h: 70, slots: ["running", "fault", "speed"], draw(c) {
    const on = isTrue(c.s.running), f = isTrue(c.s.fault), r = Math.min(c.w, c.h) / 2 - sw(c), cx = c.w / 2, cy = c.h / 2;
    let g = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${fill(on)}" stroke="${stroke(c, f)}" stroke-width="${sw(c)}"/>`;
    for (let i = 0; i < 3; i++) { const a = i * 2.094; g += `<path d="M${cx} ${cy} Q${cx + Math.cos(a) * r * 0.9} ${cy + Math.sin(a) * r * 0.2} ${cx + Math.cos(a + 0.6) * r * 0.85} ${cy + Math.sin(a + 0.6) * r * 0.85} Z" fill="${on ? C.light : C.dark}"/>`; }
    return alarmed(c, g);
  }});
  def("compressor", {cat: "HVAC", name: "Compressor", name_ar: "ضاغط", w: 70, h: 70, slots: ["running", "fault"], draw(c) {
    const on = isTrue(c.s.running), f = isTrue(c.s.fault), r = Math.min(c.w, c.h) / 2 - sw(c), cx = c.w / 2, cy = c.h / 2;
    return alarmed(c, `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${fill(on)}" stroke="${stroke(c, f)}" stroke-width="${sw(c)}"/><path d="M${cx - r * 0.7} ${cy - r * 0.7} L${cx + r * 0.7} ${cy - r * 0.3} M${cx - r * 0.7} ${cy + r * 0.7} L${cx + r * 0.7} ${cy + r * 0.3}" stroke="${on ? C.light : C.dark}" stroke-width="${sw(c)}"/>`);
  }});
  def("motor", {cat: "Electrical", name: "Motor", name_ar: "محرك", w: 60, h: 60, slots: ["running", "fault", "speed"], draw(c) {
    const on = isTrue(c.s.running), f = isTrue(c.s.fault), r = Math.min(c.w, c.h) / 2 - sw(c);
    return alarmed(c, `<circle cx="${c.w / 2}" cy="${c.h / 2}" r="${r}" fill="${fill(on)}" stroke="${stroke(c, f)}" stroke-width="${sw(c)}"/><text x="${c.w / 2}" y="${c.h / 2 + r * 0.35}" text-anchor="middle" font-size="${r}" font-weight="700" fill="${on ? C.light : C.dark}">M</text>`);
  }});
  function bowtie(c, open, f, extra = "") {
    const w = c.w, h = c.h, m = h / 2, s = sw(c);
    return `<path d="M${s} ${s} L${w / 2} ${m} L${s} ${h - s} Z M${w - s} ${s} L${w / 2} ${m} L${w - s} ${h - s} Z" fill="${fill(open)}" stroke="${stroke(c, f)}" stroke-width="${s}" stroke-linejoin="round"/>` + extra;
  }
  def("valve", {cat: "Water", name: "Valve", name_ar: "صمام", w: 60, h: 40, slots: ["open", "closed", "position", "fault"], draw(c) {
    const pos = num(c.s.position), open = c.s.open !== undefined ? isTrue(c.s.open) : c.s.closed !== undefined ? !isTrue(c.s.closed) : pos !== null ? pos > 5 : false;
    const travel = c.s.open !== undefined && c.s.closed !== undefined && !isTrue(c.s.open) && !isTrue(c.s.closed);
    let g = bowtie(c, open, isTrue(c.s.fault));
    if (travel) g = bowtie(c, false, isTrue(c.s.fault), `<path d="M${c.w / 2 - 6} ${c.h / 2} h12" stroke="${C.dark}" stroke-width="3"/>`);
    if (pos !== null && c.p.show_position !== false) g += `<text x="${c.w / 2}" y="${-4}" text-anchor="middle" font-size="12" fill="${C.text}">${fmt(pos, 0)} %</text>`;
    return alarmed(c, g);
  }});
  def("control-valve", {cat: "Water", name: "Control valve", name_ar: "صمام تحكم", w: 60, h: 60, slots: ["position", "fault"], draw(c) {
    const pos = num(c.s.position), open = pos !== null && pos > 2, bh = c.h * 0.55, s = sw(c);
    const body = bowtie({...c, h: bh}, open, isTrue(c.s.fault)).replace(/(<path d=")/, `$1`);
    const g = `<g transform="translate(0 ${c.h - bh})">${body}</g><path d="M${c.w / 2} ${c.h - bh / 2} V${c.h * 0.22}" stroke="${C.line}" stroke-width="${s}"/>` +
      `<path d="M${c.w * 0.25} ${c.h * 0.22} A${c.w * 0.25} ${c.h * 0.2} 0 0 1 ${c.w * 0.75} ${c.h * 0.22} Z" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/>` +
      (pos !== null ? `<text x="${c.w + 4}" y="${c.h * 0.3}" font-size="12" fill="${C.text}">${fmt(pos, 0)}%</text>` : "");
    return alarmed(c, g);
  }});
  def("check-valve", {cat: "Water", name: "Check valve", name_ar: "صمام عدم رجوع", w: 50, h: 34, slots: [], draw(c) {
    const s = sw(c);
    return `<path d="M${s} ${s} L${c.w - s} ${c.h / 2} L${s} ${c.h - s} Z" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/><path d="M${c.w - s} ${s} V${c.h - s}" stroke="${C.line}" stroke-width="${s * 1.5}"/>`;
  }});
  function vessel(c, open) {
    const lv = num(c.s.level), pct = lv === null ? 0 : Math.max(0, Math.min(100, ((lv - (c.p.min ?? 0)) / ((c.p.max ?? 100) - (c.p.min ?? 0))) * 100)), s = sw(c);
    const top = open ? s : c.w * 0.12, ih = c.h - top - s, lh = ih * pct / 100, isBad = bad(c, "level");
    let g = open ? `<path d="M${s} ${s} V${c.h - s} H${c.w - s} V${s}" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/>`
      : `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" rx="${c.w * 0.12}" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/>`;
    if (!isBad && lv !== null) g += `<rect x="${s * 1.5}" y="${c.h - s - lh}" width="${c.w - 3 * s}" height="${Math.max(0, lh - s * 0.5)}" fill="${C.liquid}"/>`;
    for (const [k, y] of [["high", 0.15], ["low", 0.85]]) if (c.s[k] !== undefined && isTrue(c.s[k])) g += `<text x="${c.w + 3}" y="${c.h * y + 4}" font-size="12" font-weight="700" fill="${C.text}">${k === "high" ? "H" : "L"}</text>`;
    g += isBad ? badMark(c) : `<text x="${c.w / 2}" y="${top + 16}" text-anchor="middle" font-size="${Math.max(11, Math.min(18, c.w / 5))}" font-weight="700" fill="${C.text}" class="hmi-val">${fmt(lv, c.p.decimals ?? 0)}${esc(c.unit?.level ? " " + c.unit.level : " %")}</text>`;
    return alarmed(c, g);
  }
  def("tank", {cat: "Water", name: "Tank", name_ar: "خزان", w: 90, h: 130, slots: ["level", "high", "low"], props: {min: 0, max: 100}, draw: (c) => vessel(c, false)});
  def("basin", {cat: "Water", name: "Basin / wet well", name_ar: "حوض / بئر رطب", w: 110, h: 90, slots: ["level", "high", "low"], props: {min: 0, max: 100}, draw: (c) => vessel(c, true)});
  def("heat-exchanger", {cat: "HVAC", name: "Heat exchanger", name_ar: "مبادل حراري", w: 70, h: 70, slots: [], draw(c) {
    const r = Math.min(c.w, c.h) / 2 - sw(c), cx = c.w / 2, cy = c.h / 2;
    return `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${C.light}" stroke="${C.line}" stroke-width="${sw(c)}"/><path d="M${cx - r} ${cy} l${r * 0.4} -${r * 0.5} l${r * 0.4} ${r} l${r * 0.4} -${r} l${r * 0.4} ${r} l${r * 0.4} -${r * 0.5}" fill="none" stroke="${C.line}" stroke-width="${sw(c)}"/>`;
  }});
  def("meter", {cat: "Instruments", name: "Flow meter", name_ar: "عداد", w: 60, h: 44, slots: ["value"], draw(c) {
    const s = sw(c);
    let g = `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" rx="4" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/><text x="${c.w / 2}" y="${c.h / 2 + 5}" text-anchor="middle" font-size="${c.h * 0.32}" font-weight="700" fill="${C.text}">${esc(c.p.letters || "FT")}</text>`;
    if (c.s.value !== undefined) g += `<text x="${c.w / 2}" y="${c.h + 15}" text-anchor="middle" font-size="13" fill="${C.text}" class="hmi-val">${bad(c, "value") ? "?" : fmt(c.s.value, c.p.decimals)} ${esc(c.unit?.value || "")}</text>`;
    return alarmed(c, g);
  }});
  def("sensor", {cat: "Instruments", name: "Instrument", name_ar: "حساس", w: 50, h: 50, slots: ["value"], props: {letters: "PT"}, draw(c) {
    const r = Math.min(c.w, c.h) / 2 - sw(c);
    let g = `<circle cx="${c.w / 2}" cy="${c.h / 2}" r="${r}" fill="${C.light}" stroke="${C.line}" stroke-width="${sw(c)}"/><path d="M${c.w / 2 - r} ${c.h / 2} H${c.w / 2 + r}" stroke="${C.line}" stroke-width="1"/><text x="${c.w / 2}" y="${c.h / 2 - 3}" text-anchor="middle" font-size="${r * 0.62}" font-weight="700" fill="${C.text}">${esc(c.p.letters || "PT")}</text>`;
    if (c.s.value !== undefined) g += `<text x="${c.w / 2}" y="${c.h / 2 + r * 0.7}" text-anchor="middle" font-size="${r * 0.55}" fill="${C.text}" class="hmi-val">${bad(c, "value") ? "?" : fmt(c.s.value, c.p.decimals)}</text>`;
    return alarmed(c, g);
  }});
  // lines: pipes, busbars, fences, arrows (points in the element's box)
  function line(c, color, width, dash) {
    const pts = (c.points && c.points.length > 1 ? c.points : [[0, c.h / 2], [c.w, c.h / 2]]).map((p) => p.join(",")).join(" ");
    return `<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="${width}" stroke-linejoin="round" stroke-linecap="round"${dash ? ` stroke-dasharray="${dash}"` : ""}/>`;
  }
  def("pipe", {cat: "Water", name: "Pipe", name_ar: "أنبوب", w: 200, h: 10, line: true, slots: ["flowing"], props: {width: 6}, draw(c) {
    const flowing = c.s.flowing === undefined ? null : isTrue(c.s.flowing);
    return line(c, flowing === false ? C.mid : C.dark, c.p.width || 6);
  }});
  def("busbar", {cat: "Electrical", name: "Busbar / cable", name_ar: "قضيب توزيع / كابل", w: 300, h: 10, line: true, slots: ["live"], props: {width: 5}, draw(c) {
    const live = c.s.live === undefined ? true : isTrue(c.s.live);
    return line(c, live ? C.dark : C.mid, c.p.width || 5, live ? "" : "8 6");
  }});
  def("fence", {cat: "Security", name: "Fence zone", name_ar: "قطاع سور", w: 300, h: 12, line: true, slots: ["alarm", "tamper"], props: {width: 6}, draw(c) {
    const a = isTrue(c.s.alarm) || isTrue(c.s.tamper);
    return alarmed({...c, alarm: c.alarm}, line(c, a ? PRIO.critical.c : C.mid, c.p.width || 6, "14 6"));
  }});
  def("arrow", {cat: "General", name: "Flow arrow", name_ar: "سهم اتجاه", w: 60, h: 20, line: true, slots: [], draw(c) {
    const pts = c.points && c.points.length > 1 ? c.points : [[0, c.h / 2], [c.w, c.h / 2]], a = pts[pts.length - 2], b = pts[pts.length - 1];
    const ang = Math.atan2(b[1] - a[1], b[0] - a[0]), L = 12;
    return line(c, C.line, 3) + `<path d="M${b[0]} ${b[1]} L${b[0] - L * Math.cos(ang - 0.45)} ${b[1] - L * Math.sin(ang - 0.45)} L${b[0] - L * Math.cos(ang + 0.45)} ${b[1] - L * Math.sin(ang + 0.45)} Z" fill="${C.line}"/>`;
  }});
  def("breaker", {cat: "Electrical", name: "Circuit breaker", name_ar: "قاطع", w: 40, h: 40, slots: ["closed", "tripped"], draw(c) {
    const closed = isTrue(c.s.closed), trip = isTrue(c.s.tripped), s = sw(c);
    let g = `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" fill="${closed ? C.dark : C.light}" stroke="${trip ? PRIO.high.c : C.line}" stroke-width="${s * 1.3}"/>`;
    if (trip) g += `<text x="${c.w / 2}" y="${c.h / 2 + 5}" text-anchor="middle" font-size="${c.h * 0.4}" font-weight="700" fill="${PRIO.high.c}">T</text>`;
    if (bad(c, "closed")) g += badMark(c);
    return alarmed(c, g);
  }});
  def("transformer", {cat: "Electrical", name: "Transformer", name_ar: "محول", w: 60, h: 90, slots: ["load", "temperature", "fault"], draw(c) {
    const r = Math.min(c.w / 2, c.h / 3.2) - sw(c), cx = c.w / 2, f = isTrue(c.s.fault);
    let g = `<circle cx="${cx}" cy="${c.h / 2 - r * 0.6}" r="${r}" fill="none" stroke="${stroke(c, f)}" stroke-width="${sw(c)}"/><circle cx="${cx}" cy="${c.h / 2 + r * 0.6}" r="${r}" fill="none" stroke="${stroke(c, f)}" stroke-width="${sw(c)}"/>`;
    const lines = [];
    if (c.s.load !== undefined) lines.push(`${bad(c, "load") ? "?" : fmt(c.s.load, 0)} ${c.unit?.load || "%"}`);
    if (c.s.temperature !== undefined) lines.push(`${bad(c, "temperature") ? "?" : fmt(c.s.temperature, 0)} ${c.unit?.temperature || "°C"}`);
    lines.forEach((t, i) => { g += `<text x="${c.w + 6}" y="${c.h / 2 - 4 + i * 16}" font-size="13" fill="${C.text}" class="hmi-val">${esc(t)}</text>`; });
    return alarmed(c, g);
  }});
  def("generator", {cat: "Electrical", name: "Generator", name_ar: "مولد", w: 60, h: 60, slots: ["running", "fault", "power"], draw(c) {
    const on = isTrue(c.s.running), f = isTrue(c.s.fault), r = Math.min(c.w, c.h) / 2 - sw(c);
    let g = `<circle cx="${c.w / 2}" cy="${c.h / 2}" r="${r}" fill="${fill(on)}" stroke="${stroke(c, f)}" stroke-width="${sw(c)}"/><text x="${c.w / 2}" y="${c.h / 2 + r * 0.35}" text-anchor="middle" font-size="${r}" font-weight="700" fill="${on ? C.light : C.dark}">G</text>`;
    if (c.s.power !== undefined) g += `<text x="${c.w / 2}" y="${c.h + 15}" text-anchor="middle" font-size="13" fill="${C.text}" class="hmi-val">${fmt(c.s.power)} ${esc(c.unit?.power || "kW")}</text>`;
    return alarmed(c, g);
  }});
  def("solar", {cat: "Energy", name: "Solar array", name_ar: "ألواح شمسية", w: 90, h: 60, slots: ["power"], draw(c) {
    const s = sw(c);
    let g = `<path d="M${c.w * 0.15} ${s} H${c.w - s} L${c.w * 0.85} ${c.h * 0.72} H${s} Z" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/>`;
    for (let i = 1; i < 4; i++) g += `<path d="M${c.w * (0.15 + 0.85 * i / 4 - 0.15 * i / 4)} ${s} L${c.w * (0.85 * i / 4)} ${c.h * 0.72}" stroke="${C.mid}" stroke-width="1"/>`;
    g += `<path d="M${c.w * 0.07} ${c.h * 0.36} H${c.w * 0.92}" stroke="${C.mid}" stroke-width="1"/>`;
    if (c.s.power !== undefined) g += `<text x="${c.w / 2}" y="${c.h - 2}" text-anchor="middle" font-size="13" fill="${C.text}" class="hmi-val">${bad(c, "power") ? "?" : fmt(c.s.power)} ${esc(c.unit?.power || "kW")}</text>`;
    return alarmed(c, g);
  }});
  def("inverter", {cat: "Energy", name: "Inverter", name_ar: "عاكس", w: 60, h: 60, slots: ["power", "fault", "running"], draw(c) {
    const s = sw(c), on = c.s.running === undefined ? (num(c.s.power) ?? 0) > 0 : isTrue(c.s.running), f = isTrue(c.s.fault);
    let g = `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" fill="${fill(on)}" stroke="${stroke(c, f)}" stroke-width="${s}"/><path d="M${s} ${c.h - s} L${c.w - s} ${s}" stroke="${on ? C.light : C.line}" stroke-width="1"/>` +
      `<text x="${c.w * 0.28}" y="${c.h * 0.36}" text-anchor="middle" font-size="${c.h * 0.24}" fill="${on ? C.light : C.text}">=</text><text x="${c.w * 0.72}" y="${c.h * 0.8}" text-anchor="middle" font-size="${c.h * 0.26}" fill="${on ? C.light : C.text}">~</text>`;
    if (c.s.power !== undefined) g += `<text x="${c.w / 2}" y="${c.h + 15}" text-anchor="middle" font-size="13" fill="${C.text}" class="hmi-val">${bad(c, "power") ? "?" : fmt(c.s.power)} ${esc(c.unit?.power || "kW")}</text>`;
    return alarmed(c, g);
  }});
  def("battery", {cat: "Energy", name: "Battery", name_ar: "بطارية", w: 50, h: 80, slots: ["soc", "charging", "fault"], draw(c) {
    const soc = num(c.s.soc), s = sw(c), ih = c.h - c.h * 0.12 - 2 * s, lh = soc === null ? 0 : ih * Math.max(0, Math.min(100, soc)) / 100;
    return alarmed(c, `<rect x="${c.w * 0.35}" y="${s}" width="${c.w * 0.3}" height="${c.h * 0.08}" fill="${C.line}"/><rect x="${s}" y="${c.h * 0.1}" width="${c.w - 2 * s}" height="${c.h * 0.9 - s}" rx="3" fill="${C.light}" stroke="${stroke(c, isTrue(c.s.fault))}" stroke-width="${s}"/>` +
      `<rect x="${s * 2}" y="${c.h - s - lh}" width="${c.w - 4 * s}" height="${lh}" fill="${C.mid}"/><text x="${c.w / 2}" y="${c.h * 0.55}" text-anchor="middle" font-size="13" font-weight="700" fill="${C.text}" class="hmi-val">${soc === null ? "—" : fmt(soc, 0) + "%"}</text>`);
  }});
  def("ev-charger", {cat: "Energy", name: "EV charger", name_ar: "شاحن سيارات", w: 50, h: 70, slots: ["charging", "fault", "power"], draw(c) {
    const on = isTrue(c.s.charging), s = sw(c);
    return alarmed(c, `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" rx="5" fill="${fill(on)}" stroke="${stroke(c, isTrue(c.s.fault))}" stroke-width="${s}"/><path d="M${c.w * 0.55} ${c.h * 0.2} L${c.w * 0.35} ${c.h * 0.52} H${c.w * 0.55} L${c.w * 0.42} ${c.h * 0.82} L${c.w * 0.68} ${c.h * 0.44} H${c.w * 0.5} Z" fill="${on ? C.light : C.dark}"/>`);
  }});
  function box(c, on, f, glyph) {
    const s = sw(c);
    return `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" rx="3" fill="${fill(on)}" stroke="${stroke(c, f)}" stroke-width="${s}"/>` + glyph(on ? C.light : C.dark);
  }
  def("chiller", {cat: "HVAC", name: "Chiller", name_ar: "مبرد مياه", w: 110, h: 60, slots: ["running", "fault"], draw(c) {
    return alarmed(c, box(c, isTrue(c.s.running), isTrue(c.s.fault), (k) => `<text x="${c.w / 2}" y="${c.h / 2 + 6}" text-anchor="middle" font-size="${c.h * 0.32}" font-weight="700" fill="${k}">❄</text>`));
  }});
  def("ahu", {cat: "HVAC", name: "Air handling unit", name_ar: "وحدة مناولة هواء", w: 120, h: 60, slots: ["running", "fault"], draw(c) {
    return alarmed(c, box(c, isTrue(c.s.running), isTrue(c.s.fault), (k) => `<text x="${c.w / 2}" y="${c.h / 2 + 6}" text-anchor="middle" font-size="${c.h * 0.3}" font-weight="700" fill="${k}">AHU</text>`));
  }});
  def("cooling-tower", {cat: "HVAC", name: "Cooling tower", name_ar: "برج تبريد", w: 80, h: 90, slots: ["running", "fault"], draw(c) {
    const on = isTrue(c.s.running), s = sw(c);
    return alarmed(c, `<path d="M${c.w * 0.1} ${c.h - s} L${c.w * 0.25} ${c.h * 0.25} H${c.w * 0.75} L${c.w * 0.9} ${c.h - s} Z" fill="${fill(on)}" stroke="${stroke(c, isTrue(c.s.fault))}" stroke-width="${s}"/><ellipse cx="${c.w / 2}" cy="${c.h * 0.17}" rx="${c.w * 0.25}" ry="${c.h * 0.08}" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/>`);
  }});
  def("lift", {cat: "Building", name: "Lift", name_ar: "مصعد", w: 60, h: 80, slots: ["running", "fault", "floor"], draw(c) {
    const s = sw(c), on = isTrue(c.s.running);
    return alarmed(c, `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" fill="${C.light}" stroke="${stroke(c, isTrue(c.s.fault))}" stroke-width="${s}"/><path d="M${c.w / 2} ${s} V${c.h - s}" stroke="${C.mid}"/>` +
      `<path d="M${c.w * 0.3} ${c.h * 0.3} l${c.w * 0.2} -${c.h * 0.12} l${c.w * 0.2} ${c.h * 0.12} Z M${c.w * 0.3} ${c.h * 0.7} l${c.w * 0.2} ${c.h * 0.12} l${c.w * 0.2} -${c.h * 0.12} Z" fill="${on ? C.dark : C.mid}"/>` +
      (c.s.floor !== undefined ? `<text x="${c.w / 2}" y="${c.h / 2 + 6}" text-anchor="middle" font-size="16" font-weight="700" fill="${C.text}" class="hmi-val">${esc(fmt(c.s.floor, 0))}</text>` : ""));
  }});
  def("fire-panel", {cat: "Safety", name: "Fire alarm panel", name_ar: "لوحة إنذار حريق", w: 60, h: 60, slots: ["fire", "fault"], draw(c) {
    const fire = isTrue(c.s.fire), s = sw(c);
    return alarmed(c, `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" rx="4" fill="${fire ? PRIO.critical.c : C.light}" stroke="${stroke(c, isTrue(c.s.fault))}" stroke-width="${s}"/>` +
      `<path d="M${c.w / 2} ${c.h * 0.18} C${c.w * 0.75} ${c.h * 0.42} ${c.w * 0.72} ${c.h * 0.82} ${c.w / 2} ${c.h * 0.82} C${c.w * 0.28} ${c.h * 0.82} ${c.w * 0.25} ${c.h * 0.5} ${c.w * 0.42} ${c.h * 0.4} C${c.w * 0.45} ${c.h * 0.55} ${c.w * 0.52} ${c.h * 0.5} ${c.w / 2} ${c.h * 0.18} Z" fill="${fire ? "#fff" : C.dark}"/>`);
  }});
  def("gate", {cat: "Security", name: "Gate / barrier", name_ar: "بوابة / حاجز", w: 110, h: 50, slots: ["open", "forced", "fault"], draw(c) {
    const open = isTrue(c.s.open) || (typeof c.s.open === "string" && /open|raised|up/i.test(c.s.open)), forced = isTrue(c.s.forced) || c.s.open === "forced", s = sw(c);
    const arm = open ? `<path d="M${c.w * 0.18} ${c.h * 0.75} L${c.w * 0.18 + c.h * 0.6} ${s}" stroke="${forced ? PRIO.critical.c : C.dark}" stroke-width="${s * 2.4}" stroke-linecap="round"/>`
      : `<path d="M${c.w * 0.18} ${c.h * 0.75} H${c.w - s}" stroke="${forced ? PRIO.critical.c : C.dark}" stroke-width="${s * 2.4}" stroke-linecap="round" stroke-dasharray="10 6"/>`;
    return alarmed(c, `<rect x="${s}" y="${c.h * 0.55}" width="${c.w * 0.3}" height="${c.h * 0.45 - s}" fill="${C.light}" stroke="${stroke(c, isTrue(c.s.fault))}" stroke-width="${s}"/>` + arm +
      (forced ? `<text x="${c.w * 0.62}" y="${c.h * 0.45}" text-anchor="middle" font-size="12" font-weight="700" fill="${PRIO.critical.c}">!</text>` : ""));
  }});
  def("camera", {cat: "Security", name: "Camera", name_ar: "كاميرا", w: 56, h: 40, slots: ["online", "recording"], draw(c) {
    const on = c.s.online === undefined ? true : isTrue(c.s.online), s = sw(c);
    return alarmed(c, `<rect x="${s}" y="${c.h * 0.2}" width="${c.w * 0.68}" height="${c.h * 0.6}" rx="4" fill="${on ? C.dark : C.light}" stroke="${C.line}" stroke-width="${s}" ${on ? "" : 'stroke-dasharray="4 3"'}/><path d="M${c.w * 0.7} ${c.h * 0.4} L${c.w - s} ${c.h * 0.22} V${c.h * 0.78} L${c.w * 0.7} ${c.h * 0.6} Z" fill="${on ? C.dark : C.light}" stroke="${C.line}" stroke-width="${s}"/>` +
      (isTrue(c.s.recording) ? `<circle cx="${c.w * 0.18}" cy="${c.h * 0.38}" r="${c.h * 0.08}" fill="#fff"/>` : "") + (on ? "" : `<path d="M${s} ${s} L${c.w - s} ${c.h - s}" stroke="${C.line}" stroke-width="${s}"/>`));
  }});
  def("door", {cat: "Security", name: "Door", name_ar: "باب", w: 50, h: 60, slots: ["open", "forced"], draw(c) {
    const open = isTrue(c.s.open), forced = isTrue(c.s.forced), s = sw(c);
    return alarmed(c, `<path d="M${s} ${c.h - s} H${c.w - s}" stroke="${C.line}" stroke-width="${s}"/>` + (open
      ? `<path d="M${s} ${c.h - s} L${c.w * 0.55} ${s}" stroke="${forced ? PRIO.critical.c : C.dark}" stroke-width="${s * 2}"/><path d="M${c.w * 0.55} ${s} A${c.h - 2 * s} ${c.h - 2 * s} 0 0 1 ${c.w - s} ${c.h - s}" fill="none" stroke="${C.mid}" stroke-dasharray="3 3"/>`
      : `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" fill="${C.light}" stroke="${C.dark}" stroke-width="${s}"/>`));
  }});
  def("light", {cat: "Building", name: "Street light", name_ar: "عمود إنارة", w: 40, h: 70, slots: ["on", "fault"], draw(c) {
    const on = isTrue(c.s.on), s = sw(c);
    return alarmed(c, `<path d="M${c.w / 2} ${c.h - s} V${c.h * 0.3} H${c.w * 0.8}" fill="none" stroke="${stroke(c, isTrue(c.s.fault))}" stroke-width="${s * 1.5}"/><circle cx="${c.w * 0.8}" cy="${c.h * 0.36}" r="${c.w * 0.18}" fill="${on ? C.dark : C.light}" stroke="${C.line}" stroke-width="${s}"/>`);
  }});
  def("building", {cat: "Building", name: "Building", name_ar: "مبنى", w: 120, h: 90, slots: ["alarm"], draw(c) {
    const s = sw(c);
    let g = `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" fill="${C.light}" stroke="${C.line}" stroke-width="${s}"/>`;
    for (let y = 0.15; y < 0.8; y += 0.22) for (let x = 0.12; x < 0.85; x += 0.25) g += `<rect x="${c.w * x}" y="${c.h * y}" width="${c.w * 0.14}" height="${c.h * 0.12}" fill="${C.mid}"/>`;
    return alarmed(c, g);
  }});
  def("villa", {cat: "Building", name: "Villa", name_ar: "فيلا", w: 44, h: 40, slots: ["power", "leak", "alarm"], draw(c) {
    const s = sw(c), noPower = c.s.power !== undefined && !isTrue(c.s.power), leak = isTrue(c.s.leak);
    let g = `<path d="M${s} ${c.h * 0.45} L${c.w / 2} ${s} L${c.w - s} ${c.h * 0.45} V${c.h - s} H${s} Z" fill="${noPower ? C.light : C.mid}" stroke="${C.line}" stroke-width="${s}" ${noPower ? 'stroke-dasharray="3 2"' : ""}/>`;
    if (leak) g += `<path d="M${c.w / 2} ${c.h * 0.5} q${c.w * 0.12} ${c.h * 0.18} 0 ${c.h * 0.32} q-${c.w * 0.12} -${c.h * 0.14} 0 -${c.h * 0.32}Z" fill="${C.liquid}" stroke="${C.line}"/>`;
    return alarmed(c, g);
  }});
  def("bin", {cat: "Building", name: "Waste bin", name_ar: "حاوية نفايات", w: 40, h: 50, slots: ["fill", "fire"], draw(c) {
    const f = num(c.s.fill), s = sw(c), ih = c.h * 0.8, lh = f === null ? 0 : ih * Math.max(0, Math.min(100, f)) / 100;
    return alarmed(c, `<path d="M${c.w * 0.12} ${c.h * 0.16} L${c.w * 0.2} ${c.h - s} H${c.w * 0.8} L${c.w * 0.88} ${c.h * 0.16} Z" fill="${C.light}" stroke="${isTrue(c.s.fire) ? PRIO.critical.c : C.line}" stroke-width="${s}"/>` +
      `<rect x="${c.w * 0.22}" y="${c.h - s - lh}" width="${c.w * 0.56}" height="${lh}" fill="${C.mid}"/><path d="M${s} ${c.h * 0.12} H${c.w - s}" stroke="${C.line}" stroke-width="${s * 1.5}"/>`);
  }});

  // ------------------------------------------------------------------ widgets
  const W = {};
  const wdef = (type, o) => { W[type] = {type, widget: true, ...o}; };
  function textAt(c, s, size, weight = 400, anchor = "middle", color = C.text) {
    const x = anchor === "middle" ? c.w / 2 : anchor === "end" ? c.w - 6 : 6;
    return `<text x="${x}" y="${c.h / 2 + size * 0.35}" text-anchor="${anchor}" font-size="${size}" font-weight="${weight}" fill="${color}">${esc(s)}</text>`;
  }
  wdef("value", {cat: "Widgets", name: "Value", name_ar: "قيمة", w: 120, h: 40, slots: ["value"], props: {decimals: null, unit: ""}, draw(c) {
    const p = c.alarm ? PRIO[c.alarm.priority] : null, isBad = bad(c, "value"), s = 1.5;
    const unit = c.p.unit || c.unit?.value || "";
    let g = `<rect x="${s}" y="${s}" width="${c.w - 2 * s}" height="${c.h - 2 * s}" rx="3" fill="${p ? p.c : C.white}" stroke="${isBad ? C.bad : C.mid}" stroke-width="${s}" ${isBad ? 'stroke-dasharray="4 3"' : ""}/>`;
    const fs = Math.min(c.h * 0.5, 22), color = p && c.alarm.priority !== "medium" ? "#fff" : C.text;
    g += `<text x="${c.w - 8}" y="${c.h / 2 + fs * 0.36}" text-anchor="end" font-size="${fs}" font-weight="700" fill="${color}" class="hmi-val" direction="ltr">${isBad ? "?" : esc(fmt(c.s.value, c.p.decimals ?? undefined))}<tspan font-size="${fs * 0.62}" font-weight="400" dx="4">${esc(unit)}</tspan></text>`;
    if (c.alarm) g += marker(c.alarm.priority, 12, 12, 16, c.alarm.acked);
    return g;
  }});
  wdef("text", {cat: "Widgets", name: "Text", name_ar: "نص", w: 200, h: 30, slots: [], props: {size: 16, bold: false, align: "start"}, draw(c) {
    const a = c.p.align === "middle" ? "middle" : c.p.align === "end" ? "end" : "start", x = a === "middle" ? c.w / 2 : a === "end" ? c.w : 0;
    const anchor = c.rtl ? {start: "end", end: "start", middle: "middle"}[a] : a, xx = c.rtl ? (a === "middle" ? c.w / 2 : a === "end" ? 0 : c.w) : x;
    return `<text x="${xx}" y="${c.h / 2 + (c.p.size || 16) * 0.35}" text-anchor="${anchor}" font-size="${c.p.size || 16}" font-weight="${c.p.bold ? 700 : 400}" fill="${c.p.color || C.text}">${esc(c.label || "")}</text>`;
  }});
  wdef("bar", {cat: "Widgets", name: "Analog indicator", name_ar: "مؤشر تناظري", w: 180, h: 46, slots: ["value"], props: {min: 0, max: 100, lo: null, hi: null, lolo: null, hihi: null, decimals: null}, draw(c) {
    // ISA-101 moving analog indicator: the range, the normal band, the alarm limits, and where the value is
    const mn = Number(c.p.min ?? 0), mx = Number(c.p.max ?? 100), v = num(c.s.value), isBad = bad(c, "value");
    const X = (x) => 6 + (c.w - 12) * Math.max(0, Math.min(1, (x - mn) / ((mx - mn) || 1))), y0 = c.h * 0.22, bh = c.h * 0.34;
    let g = `<rect x="6" y="${y0}" width="${c.w - 12}" height="${bh}" fill="${C.light}" stroke="${C.mid}"/>`;
    const lo = c.p.lo ?? mn, hi = c.p.hi ?? mx;
    g += `<rect x="${X(lo)}" y="${y0}" width="${X(hi) - X(lo)}" height="${bh}" fill="${C.mid}" opacity=".45"/>`;
    for (const [k, col] of [["lolo", PRIO.critical.c], ["lo", PRIO.high.c], ["hi", PRIO.high.c], ["hihi", PRIO.critical.c]]) {
      if (c.p[k] !== null && c.p[k] !== undefined && c.p[k] !== "") g += `<path d="M${X(Number(c.p[k]))} ${y0 - 3} V${y0 + bh + 3}" stroke="${col}" stroke-width="2"/>`;
    }
    if (!isBad && v !== null) g += `<path d="M${X(v)} ${y0 + bh} l-7 ${c.h * 0.18} h14 Z" fill="${c.alarm ? PRIO[c.alarm.priority].c : C.dark}" stroke="#000" stroke-width=".6"/>`;
    const vx = c.label ? (c.rtl ? 6 : c.w - 6) : c.w / 2, va = c.label ? (c.rtl ? "start" : "end") : "middle";
    if (c.label) g += `<text x="${c.rtl ? c.w - 6 : 6}" y="${y0 - 4}" text-anchor="${c.rtl ? "end" : "start"}" font-size="12" fill="${C.muted}">${esc(c.label)}</text>`;
    g += `<text x="${vx}" y="${y0 - 4}" text-anchor="${va}" font-size="13" font-weight="700" fill="${C.text}" class="hmi-val" direction="ltr">${isBad ? "?" : esc(fmt(v, c.p.decimals ?? undefined))} ${esc(c.p.unit || c.unit?.value || "")}</text>`;
    g += `<text x="6" y="${c.h - 1}" font-size="10" fill="${C.muted}" direction="ltr">${esc(fmt(mn, 0))}</text><text x="${c.w - 6}" y="${c.h - 1}" text-anchor="end" font-size="10" fill="${C.muted}" direction="ltr">${esc(fmt(mx, 0))}</text>`;
    if (c.alarm) g += marker(c.alarm.priority, c.w - 4, 6, 14, c.alarm.acked);
    return g;
  }});
  wdef("trend", {cat: "Widgets", name: "Trend", name_ar: "منحنى", w: 360, h: 160, slots: ["value", "value2"], props: {minutes: 60, min: null, max: null}, draw(c) {
    // c.trend: {value: [[ms, v] …], value2: […]} filled in by the viewer
    const series = [c.trend?.value || [], c.trend?.value2 || []], all = series.flat().map((p) => p[1]).filter((v) => typeof v === "number");
    const pad = {l: 44, r: 8, t: 22, b: 18}, iw = c.w - pad.l - pad.r, ih = c.h - pad.t - pad.b;
    let lo = c.p.min ?? (all.length ? Math.min(...all) : 0), hi = c.p.max ?? (all.length ? Math.max(...all) : 1);
    if (hi === lo) { hi += 1; lo -= 1; }
    const now = Date.now(), t0 = now - (c.p.minutes || 60) * 60000;
    const X = (t) => pad.l + iw * (t - t0) / (now - t0), Y = (v) => pad.t + ih * (1 - (v - lo) / (hi - lo));
    let g = `<rect x="0" y="0" width="${c.w}" height="${c.h}" fill="${C.white}" stroke="${C.mid}" rx="3"/><text x="8" y="15" font-size="12" font-weight="700" fill="${C.text}">${esc(c.label || "")}</text>`;
    for (let i = 0; i <= 2; i++) { const v = lo + (hi - lo) * i / 2, y = Y(v); g += `<path d="M${pad.l} ${y} H${c.w - pad.r}" stroke="#E2E5E9"/><text x="${pad.l - 4}" y="${y + 4}" text-anchor="end" font-size="10" fill="${C.muted}" direction="ltr">${esc(fmt(v))}</text>`; }
    series.forEach((pts, i) => {
      const d = pts.filter((p) => typeof p[1] === "number" && p[0] >= t0).map((p, j) => `${j ? "L" : "M"}${X(p[0]).toFixed(1)} ${Y(p[1]).toFixed(1)}`).join(" ");
      if (d) g += `<path d="${d}" fill="none" stroke="${i ? C.muted : C.dark}" stroke-width="${i ? 1.5 : 2}" ${i ? 'stroke-dasharray="5 3"' : ""}/>`;
    });
    g += `<text x="${c.w - pad.r}" y="${c.h - 4}" text-anchor="end" font-size="10" fill="${C.muted}">${esc(c.p.minutes >= 1440 ? `${Math.round(c.p.minutes / 1440)} d` : `${c.p.minutes || 60} min`)}</text>`;
    return g;
  }});
  wdef("kpi", {cat: "Widgets", name: "KPI tile", name_ar: "مؤشر أداء", w: 200, h: 100, slots: ["value"], props: {decimals: null, unit: ""}, draw(c) {
    const isBad = bad(c, "value"), p = c.alarm ? PRIO[c.alarm.priority] : null;
    let g = `<rect x="1" y="1" width="${c.w - 2}" height="${c.h - 2}" rx="6" fill="${C.white}" stroke="${p ? p.c : C.mid}" stroke-width="${p ? 3 : 1}"/>`;
    g += `<text x="${c.rtl ? c.w - 12 : 12}" y="22" text-anchor="${c.rtl ? "end" : "start"}" font-size="13" font-weight="600" fill="${C.muted}">${esc(c.label || "")}</text>`;
    const fs = Math.min(c.h * 0.4, 40);
    g += `<text x="${c.rtl ? c.w - 12 : 12}" y="${c.h - 16}" text-anchor="${c.rtl ? "end" : "start"}" font-size="${fs}" font-weight="700" fill="${C.text}" class="hmi-val"><tspan direction="ltr" unicode-bidi="embed">${isBad ? "?" : esc(fmt(c.s.value, c.p.decimals ?? undefined))}</tspan><tspan font-size="${fs * 0.45}" font-weight="400" dx="6">${esc(c.p.unit || c.unit?.value || "")}</tspan></text>`;
    if (c.alarm) g += marker(c.alarm.priority, c.rtl ? 16 : c.w - 16, 18, 18, c.alarm.acked);
    return g;
  }});
  wdef("state", {cat: "Widgets", name: "State text", name_ar: "نص حالة", w: 140, h: 34, slots: ["value"], props: {states: [{value: "true", text: "Running", text_ar: "تعمل"}, {value: "false", text: "Stopped", text_ar: "متوقفة"}]}, draw(c) {
    const v = c.s.value, key = v === true ? "true" : v === false ? "false" : String(v), st = (c.p.states || []).find((x) => String(x.value) === key);
    const txt = bad(c, "value") ? "?" : st ? ((c.rtl && st.text_ar) || st.text) : (v === undefined || v === null ? "—" : String(v));
    const p = c.alarm ? PRIO[c.alarm.priority] : null;
    return `<rect x="1" y="1" width="${c.w - 2}" height="${c.h - 2}" rx="4" fill="${p ? p.c : st && st.strong ? C.dark : C.white}" stroke="${C.mid}"/>` + textAt(c, txt, Math.min(16, c.h * 0.48), 600, "middle", p && c.alarm.priority !== "medium" ? "#fff" : st && st.strong ? "#fff" : C.text);
  }});
  wdef("button", {cat: "Widgets", name: "Button / link", name_ar: "زر / رابط", w: 170, h: 44, slots: [], draw(c) {
    const p = c.alarm ? PRIO[c.alarm.priority] : null;
    return `<rect x="1" y="1" width="${c.w - 2}" height="${c.h - 2}" rx="6" fill="${C.white}" stroke="${p ? p.c : C.dark}" stroke-width="${p ? 3 : 1.5}" class="hmi-btn"/>` + textAt(c, c.label || "→", Math.min(16, c.h * 0.4), 600) + (c.alarm ? marker(c.alarm.priority, c.w - 4, 4, 16, c.alarm.acked) : "");
  }});
  wdef("frame", {cat: "Widgets", name: "Frame / area", name_ar: "إطار / منطقة", w: 400, h: 260, slots: [], draw(c) {
    return `<rect x="1" y="1" width="${c.w - 2}" height="${c.h - 2}" rx="6" fill="${c.p.fill || "none"}" stroke="${C.mid}" stroke-width="1.5"/>` +
      (c.label ? `<text x="${c.rtl ? c.w - 12 : 12}" y="20" text-anchor="${c.rtl ? "end" : "start"}" font-size="14" font-weight="700" fill="${C.muted}">${esc(c.label)}</text>` : "") + (c.alarm ? marker(c.alarm.priority, c.rtl ? 4 : c.w - 4, 4, 18, c.alarm.acked) : "");
  }});
  wdef("clock", {cat: "Widgets", name: "Clock", name_ar: "ساعة", w: 200, h: 50, slots: [], draw(c) {
    const d = new Date();
    return textAt(c, d.toLocaleTimeString(window.OpcareI18n?.locale, {hour: "2-digit", minute: "2-digit"}) + "  " + d.toLocaleDateString(window.OpcareI18n?.locale, {weekday: "short", day: "numeric", month: "short"}), Math.min(22, c.h * 0.45), 600);
  }});
  wdef("alarms", {cat: "Widgets", name: "Alarm list", name_ar: "قائمة الإنذارات", w: 560, h: 220, slots: [], props: {rows: 6, area: "", asset: ""}, draw(c) {
    // c.alarms: the alarms to show (filled in by the viewer), most important first
    const list = c.alarms || [], rh = 26, rows = Math.max(1, Math.min(c.p.rows || 6, Math.floor((c.h - 30) / rh)));
    let g = `<rect x="0" y="0" width="${c.w}" height="${c.h}" fill="${C.white}" stroke="${C.mid}" rx="3"/><text x="${c.rtl ? c.w - 10 : 10}" y="18" text-anchor="${c.rtl ? "end" : "start"}" font-size="13" font-weight="700" fill="${C.text}">${esc(c.label || (c.rtl ? "الإنذارات" : "Alarms"))} · ${list.length}</text>`;
    list.slice(0, rows).forEach((a, i) => {
      const y = 28 + i * rh, mx = c.rtl ? c.w - 16 : 16, tx = c.rtl ? c.w - 32 : 32;
      g += `<path d="M4 ${y + rh} H${c.w - 4}" stroke="#EEF0F2"/>` + marker(a.priority, mx, y + rh / 2, 15, a.acked) +
        `<text x="${tx}" y="${y + rh / 2 + 5}" text-anchor="${c.rtl ? "end" : "start"}" font-size="13" fill="${C.text}" font-weight="${a.acked ? 400 : 700}">${esc(((c.rtl && a.message_ar) || a.message || "").slice(0, Math.floor(c.w / 7.5)))}</text>`;
    });
    if (!list.length) g += `<text x="${c.w / 2}" y="${c.h / 2 + 6}" text-anchor="middle" font-size="13" fill="${C.muted}">${c.rtl ? "لا توجد إنذارات" : "No alarms"}</text>`;
    else if (list.length > rows) g += `<text x="${c.rtl ? 10 : c.w - 10}" y="${c.h - 6}" text-anchor="${c.rtl ? "start" : "end"}" font-size="11" fill="${C.muted}">+${list.length - rows}</text>`;
    return g;
  }});

  window.OpcareSymbols = {all: {...S, ...W}, symbols: S, widgets: W, C, PRIO, marker, fmt, esc, isTrue, num,
    cats: () => [...new Set(Object.values({...S, ...W}).map((d) => d.cat))]};
})();
