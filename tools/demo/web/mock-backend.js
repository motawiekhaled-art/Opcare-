/* Opcare DAQ – in-browser stand-in for the platform server, used only by the hosted web demo.
   It answers the same /api/* requests and live stream as daq_platform (see platform/README.md) and
   simulates the demo devices of tools/demo/run_demo.py, so the real screens (app.js, config.js) run
   unchanged in a static page. Data lives in memory and resets when the page reloads.
   window.__DEMO_CATALOG__ (source types/protocols) is embedded by build_web_demo.py from catalog.py. */
(() => {
  "use strict";
  const TOKEN = "opcare-demo";
  try { sessionStorage.removeItem("opcare-token"); } catch (e) { /* the demo always starts at the sign-in screen */ }

  // ------------------------------------------------------------------ helpers
  const iso = (ms) => new Date(ms).toISOString();
  const now = () => Date.now();
  const rnd = (a, b) => a + Math.random() * (b - a);
  const r = (x, d = 3) => Number(x.toFixed(d));
  const ID_RE = /^[a-z0-9][a-z0-9-]{0,62}$/, TAG_RE = /^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*$/;
  let ulidN = 0;
  const ulid = () => (Date.now().toString(32).toUpperCase().padStart(10, "0") + (ulidN++).toString(32).toUpperCase().padStart(16, "0")).slice(0, 26);
  const t0 = now();

  // ------------------------------------------------------------------ simulated devices
  // Substation MCC-01 (always configured) — same shapes as run_demo.drive_simulator
  function mccValue(tag, ms) {
    const t = (ms - t0) / 1000 + 600, n = (a) => rnd(-a, a);
    const p = 420 + 60 * Math.sin(t / 40) + n(4), v = 231 + 1.5 * Math.sin(t / 25) + n(0.3), i = p * 1000 / (3 * v * 0.95);
    const p2 = 180 + 25 * Math.sin(t / 30 + 1);
    const map = {
      "incomer.p-total": r(p, 2), "incomer.q-total": r(0.32 * p + n(2), 2), "incomer.voltage-l1": r(v, 1), "incomer.current-l1": r(i, 1),
      "incomer.frequency": r(50 + n(0.03), 2), "incomer.pf": r(0.95 + n(0.005), 3), "incomer.energy-import": Math.round(1250000 + (ms - t0) / 1000 * p / 3600),
      "incomer.overcurrent-alarm": i > 700, "incomer.breaker-closed": true, "feeder-2.p-total": r(p2, 2),
      "feeder-2.current-l1": r(p2 * 1000 / (3 * v * 0.93), 1), "tr1.oil-temp": r(62 + 4 * Math.sin(t / 120), 1), "tr1.winding-temp": r(71 + 5 * Math.sin(t / 110), 1),
    };
    return map[tag.split(".").slice(-2).join(".")];
  }
  const feeder2Down = (ms) => { const ph = ((ms - t0) / 1000 + 50) % 90; return ph >= 60 && ph < 80; };

  // Pump Station West (offered on the New source screen) — registers like run_demo.drive_pump_station
  const PUMP = {host: "127.0.0.1", port: 5020, unit: 1};
  function pumpRegister(table, address, ms) {
    const t = (ms - t0) / 1000, p2 = Math.floor(t / 120) % 2 === 1;
    const regs = {
      "holding_register:0": (p2 ? 310 : 165) + 12 * Math.sin(t / 15) + rnd(-2, 2),
      "holding_register:2": 4.2 + (p2 ? 0.6 : 0) + rnd(-0.05, 0.05),
      "holding_register:4": Math.round((6.5 - 0.8 * Math.sin(t / 300)) * 100),
      "holding_register:5": Math.round((24 + Math.sin(t / 200)) * 10),
      "holding_register:10": 18240 + Math.floor(t / 100),
      "coil:0": 1, "coil:1": p2 ? 1 : 0,
    };
    return regs[`${table}:${address}`];
  }
  const isPump = (conn) => conn.transport === "tcp" && String(conn.host).trim() === PUMP.host && Number(conn.port) === PUMP.port;

  // ------------------------------------------------------------------ state
  const sources = new Map();      // source_id -> {config, status, updated_by, updated_ms}
  const latest = new Map();       // tag_id -> {v, q, ts, rx, f}
  const history = new Map();      // tag_id -> [{ts, v, q}]
  const events = [];              // newest first
  const audit = [];
  const tagOwner = new Map();     // tag_id -> source_id

  function record(t, v, q, ms, f) {
    const val = {t, v, q, ts: iso(ms), rx: iso(ms)};
    if (f) val.f = f;
    latest.set(t, val);
    const h = history.get(t) || [];
    h.push({ts: val.ts, v: typeof v === "boolean" ? (v ? 1 : 0) : v, q});
    if (h.length > 4000) h.splice(0, h.length - 4000);
    history.set(t, h);
    if (calcDeps.has(t)) setTimeout(() => runCalcs([t]), 0);      // calculated tags follow their inputs
    if (alarmsReady && alarmIndex().has(t)) alarmCheck(t, val, ms);
    return val;
  }

  // ------------------------------------------------------------------ calculated tags (as daq_platform/calcs.py)
  const calcs = new Map(), calcDeps = new Map(), calcErr = new Map(), calcLast = new Map();
  let alarmsReady = false;          // set once the alarm engine below is initialised
  const C_FUNCS = {abs: Math.abs, min: Math.min, max: Math.max, round: (x, n = 0) => Math.round(x * 10 ** n) / 10 ** n, floor: Math.floor, ceil: Math.ceil,
    sqrt: (x) => { if (x < 0) throw new Error("math domain error"); return Math.sqrt(x); }, exp: Math.exp, log: (x) => { if (x <= 0) throw new Error("math domain error"); return Math.log(x); },
    log10: (x) => { if (x <= 0) throw new Error("math domain error"); return Math.log10(x); }, sin: Math.sin, cos: Math.cos, tan: Math.tan,
    clamp: (x, lo, hi) => Math.max(lo, Math.min(hi, x)), avg: (...a) => a.reduce((s, x) => s + x, 0) / a.length, sum: (...a) => a.reduce((s, x) => s + x, 0)};
  const C_CONSTS = {pi: Math.PI, e: Math.E, true: 1, false: 0};
  function compileExpr(text) {
    const src = String(text || "").trim();
    if (!src) throw new Error("the expression is empty");
    if (src.length > 2000) throw new Error("the expression is longer than 2000 characters");
    const toks = [], inputs = [];
    const re = /\s*(?:(\{[^{}]*\})|(\d+\.?\d*(?:e[+-]?\d+)?|\.\d+)|([A-Za-z_][A-Za-z0-9_]*)|(\*\*|\/\/|==|!=|<=|>=|[-+*\/%<>(),]))/gy;
    let m, pos = 0;
    while (pos < src.length) {
      re.lastIndex = pos; m = re.exec(src);
      if (!m) { if (/^\s+$/.test(src.slice(pos))) break; if (src[pos] === "{" || src.slice(pos).includes("{")) throw new Error("a tag reference is not closed: write tags as {site.device.tag}"); throw new Error(`not a valid expression at '${src.slice(pos, pos + 10)}'`); }
      pos = re.lastIndex;
      if (m[1]) { const tag = m[1].slice(1, -1).trim(); if (!/^(?=.{1,200}$)[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*$/.test(tag)) throw new Error(`{${tag}} is not a tag id`); if (!inputs.includes(tag)) inputs.push(tag); toks.push({k: "tag", v: tag}); }
      else if (m[2]) toks.push({k: "num", v: Number(m[2])});
      else if (m[3]) toks.push({k: ["and", "or", "not", "if", "else"].includes(m[3]) ? "op" : "id", v: m[3]});
      else toks.push({k: "op", v: m[4]});
    }
    let i = 0;
    const peek = (v) => toks[i] && toks[i].k === "op" && toks[i].v === v, take = (v) => { if (!peek(v)) throw new Error(`not a valid expression: expected '${v}'`); i++; };
    const node = (f) => f;
    function ternary() { const a = orE(); if (peek("if")) { i++; const c = orE(); take("else"); const b = ternary(); return node((env) => c(env) ? a(env) : b(env)); } return a; }
    function orE() { let a = andE(); while (peek("or")) { i++; const l = a, r = andE(); a = (env) => l(env) || r(env); } return a; }
    function andE() { let a = notE(); while (peek("and")) { i++; const l = a, r = notE(); a = (env) => l(env) && r(env); } return a; }
    function notE() { if (peek("not")) { i++; const a = notE(); return (env) => (a(env) ? 0 : 1); } return cmp(); }
    function cmp() {
      const first = add(), parts = [];
      while (toks[i] && toks[i].k === "op" && ["==", "!=", "<", "<=", ">", ">="].includes(toks[i].v)) { const op = toks[i++].v; parts.push([op, add()]); }
      if (!parts.length) return first;
      return (env) => { let l = first(env); for (const [op, f] of parts) { const r = f(env); const ok = op === "==" ? l === r : op === "!=" ? l !== r : op === "<" ? l < r : op === "<=" ? l <= r : op === ">" ? l > r : l >= r; if (!ok) return 0; l = r; } return 1; };
    }
    function add() { let a = mul(); while (peek("+") || peek("-")) { const op = toks[i++].v, l = a, r = mul(); a = op === "+" ? (env) => l(env) + r(env) : (env) => l(env) - r(env); } return a; }
    function mul() { let a = unary(); while (peek("*") || peek("/") || peek("//") || peek("%")) { const op = toks[i++].v, l = a, r = unary();
      a = (env) => { const x = l(env), y = r(env); if (op === "*") return x * y; if (y === 0) throw new Error("division by zero"); return op === "/" ? x / y : op === "//" ? Math.floor(x / y) : x - y * Math.floor(x / y); }; } return a; }
    function unary() { if (peek("-")) { i++; const a = unary(); return (env) => -a(env); } if (peek("+")) { i++; return unary(); } return power(); }
    function power() { const a = atom(); if (peek("**")) { i++; const b = unary(); return (env) => a(env) ** b(env); } return a; }
    function atom() {
      const t = toks[i++];
      if (!t) throw new Error("not a valid expression: it ends too early");
      if (t.k === "num") return () => t.v;
      if (t.k === "tag") return (env) => env[t.v];
      if (t.k === "op" && t.v === "(") { const a = ternary(); take(")"); return a; }
      if (t.k === "id") {
        if (peek("(")) { if (!(t.v in C_FUNCS)) throw new Error(`unknown function; use one of ${Object.keys(C_FUNCS).sort().join(", ")}`); i++; const args = [];
          if (!peek(")")) { do { args.push(ternary()); } while (peek(",") && ++i); } take(")"); const f = C_FUNCS[t.v]; return (env) => f(...args.map((g) => g(env))); }
        if (t.v in C_CONSTS) return () => C_CONSTS[t.v];
        if (t.v in C_FUNCS) throw new Error(`'${t.v}' is a function: call it, e.g. ${t.v}(...)`);
        throw new Error(`'${t.v}' is unknown: write tags in braces, e.g. {site.device.tag}`);
      }
      throw new Error(`not a valid expression near '${t.v}'`);
    }
    const root = ternary();
    if (i < toks.length) throw new Error(`not a valid expression near '${toks[i].v}'`);
    return {inputs, run: (env) => root(env)};
  }
  function calcCompute(c, get) {
    const got = c.expr.inputs.map((t) => get(t));
    if (got.some((g) => !g)) return null;
    const q = Math.min(...got.map((g) => g.q)), ts = Math.max(...got.map((g) => Date.parse(g.ts)));
    if (q < 64) return {v: null, q, ts, err: "an input is Bad"};
    try {
      const env = {}; c.expr.inputs.forEach((t, k) => { const v = got[k].v; if (typeof v !== "number" && typeof v !== "boolean") throw new Error("an input is not a number"); env[t] = Number(v); });
      let r = c.expr.run(env);
      if (typeof r !== "number" || !isFinite(r)) throw new Error("the result is not a finite number");
      r = c.doc.data_type === "bool" ? Boolean(r) : c.doc.data_type === "int" ? Math.round(r) : r;
      return {v: r, q, ts, err: null};
    } catch (e) { return {v: null, q: 0, ts, err: e.message}; }
  }
  function calcOrder() {
    const out = [], state = new Map();
    const visit = (t, path) => { if (state.get(t) === 2) return; if (state.get(t) === 1) throw new Error(`a loop: ${[...path, t].join(" → ")}`);
      state.set(t, 1); calcs.get(t).expr.inputs.forEach((x) => { if (calcs.has(x)) visit(x, [...path, t]); }); state.set(t, 2); out.push(t); };
    [...calcs.keys()].sort().forEach((t) => visit(t, []));
    return out;
  }
  function rebuildDeps() { calcDeps.clear(); calcs.forEach((c, t) => c.expr.inputs.forEach((x) => { if (!calcDeps.has(x)) calcDeps.set(x, []); calcDeps.get(x).push(t); })); }
  function runCalcs(changed, only) {
    const todo = new Set(only ? [only] : []), stack = [...changed, ...(only ? [only] : [])];
    while (stack.length) (calcDeps.get(stack.pop()) || []).forEach((c) => { if (!todo.has(c)) { todo.add(c); stack.push(c); } });
    for (const t of calcOrder()) {
      if (!todo.has(t)) continue;
      const c = calcs.get(t), r = calcCompute(c, (x) => latest.get(x));
      if (!r) continue;
      let ts = r.ts; const last = calcLast.get(t) || 0; if (ts <= last) ts = last + 1; calcLast.set(t, ts);
      if (r.err) calcErr.set(t, r.err); else calcErr.delete(t);
      const val = {t, v: r.v, q: r.q, ts: iso(ts), rx: iso(now())};
      latest.set(t, val);
      const h = history.get(t) || []; h.push({ts: val.ts, v: typeof r.v === "boolean" ? (r.v ? 1 : 0) : r.v, q: r.q}); if (h.length > 4000) h.splice(0, h.length - 4000); history.set(t, h);
      push({type: "values", values: [val]});
      if (alarmsReady && alarmIndex().has(t)) alarmCheck(t, val, ts);
    }
  }
  function event(src, type, severity, message, extra = {}) {
    const e = {spec: "1.0", id: ulid(), src, type, severity, ts: iso(now()), message, ...extra};
    events.unshift(e); if (events.length > 300) events.pop();
    push({type: "event", event: e});
  }
  function scale(p, raw) {
    if (raw === undefined || raw === null) return raw;
    if (p.data_type === "bool") return Boolean(raw);
    if (p.data_type === "string") return String(raw);
    let v = raw;
    if (p.scaling) v = Number((raw * (p.scaling.gain ?? 1) + (p.scaling.offset ?? 0)).toPrecision(12));
    if (p.data_type === "int" && Number.isInteger(v)) return v;
    return p.data_type === "enum" ? Math.round(v) : v;
  }

  // ------------------------------------------------------------------ live stream (EventSource stand-in)
  const streams = new Set();
  function push(msg) { streams.forEach((s) => s._message(msg)); }
  class DemoEventSource {
    constructor(url) {
      this.url = url; this.readyState = 0; this.onmessage = null; this.onerror = null; this._l = {};
      streams.add(this);
      setTimeout(() => { this.readyState = 1; (this._l.hello || []).forEach((f) => f({data: "{}"})); }, 60);
    }
    addEventListener(type, fn) { (this._l[type] = this._l[type] || []).push(fn); }
    removeEventListener(type, fn) { this._l[type] = (this._l[type] || []).filter((f) => f !== fn); }
    close() { this.readyState = 2; streams.delete(this); }
    _message(msg) {
      const ev = {data: JSON.stringify(msg)};
      if (this.onmessage) this.onmessage(ev);
      (this._l.message || []).forEach((f) => f(ev));
    }
  }
  window.EventSource = DemoEventSource;


  // ------------------------------------------------------------------ UDP station and SNMP agents (spec 15.8, 15.9)
  // Same devices as run_demo.py: a GNSS + weather station pushing NMEA 0183, JSON and syslog to UDP port 5514,
  // and two SNMP agents (switch on 161, UPS on 1161; community "public", v3 user opcare-ro).
  const STATION = {host: "127.0.0.1", port: 5514};
  const SNMP_V3 = {username: "opcare-ro", auth_protocol: "SHA-256", auth_password: "opcare-auth-2026", priv_password: "opcare-priv-2026"};
  const AGENTS = {161: "switch", 1161: "ups", 16100: "asc", 16101: "dms", 16102: "ess", 16103: "tss"};
  const NTCIP_KINDS = ["asc", "dms", "ess", "tss"];
  const TRAP_PORT = 10162;
  const secrets = new Map();
  const nmeaLine = (body) => { let c = 0; for (const ch of body) c ^= ch.charCodeAt(0); return `$${body}*${c.toString(16).toUpperCase().padStart(2, "0")}`; };
  const pad = (n, w = 2) => String(n).padStart(w, "0");
  function stationFrame(ms) {
    const t = (ms - t0) / 1000, d = new Date(ms);
    const utc = `${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}.00`;
    const lat = (2959.81 + 0.05 * Math.sin(t / 60)).toFixed(4), lon = (3115.42 + 0.05 * Math.cos(t / 60)).toFixed(4).padStart(9, "0");
    const knots = Math.max(0, 4 + 3 * Math.sin(t / 20)).toFixed(1);
    const date = `${pad(d.getUTCDate())}${pad(d.getUTCMonth() + 1)}${String(d.getUTCFullYear()).slice(2)}`;
    const nmea = [nmeaLine(`GPRMC,${utc},A,${lat},N,${lon},E,${knots},${((t * 3) % 360).toFixed(1)},${date},,,A`),
      nmeaLine(`GPGGA,${utc},${lat},N,${lon},E,1,${9 + Math.floor(t / 30) % 3},0.9,${(38 + Math.sin(t / 50)).toFixed(1)},M,15.0,M,,`)];
    const doc = {id: "ws-1", ts: Math.floor(ms / 1000) * 1000, temp: r(27 + 3 * Math.sin(t / 300), 2), humidity: r(40 + 10 * Math.sin(t / 200), 1),
      wind: {speed: r(Math.max(0, 5 + 2 * Math.sin(t / 15)), 2), dir: Math.round((200 + 40 * Math.sin(t / 90) + 360) % 360)}};
    const n = Math.floor(t / 30);
    const sys = `<12>${d.toUTCString().slice(8, 11)} ${pad(d.getUTCDate())} ${utc.slice(0, 2)}:${utc.slice(2, 4)}:${utc.slice(4, 6)} fw-1 kernel: blocked port scan from 10.9.8.${n % 200}`;
    return {lines: [...nmea, JSON.stringify(doc)], doc, syslog: sys, syslogNew: Math.floor(t) % 30 === 15};
  }
  function ipMatch(host, ip) {
    if (!host) return false;
    const [net, bits] = String(host).trim().split("/");
    if (bits === undefined) return net === ip;
    const toN = (x) => x.split(".").reduce((a, b) => (a << 8) + Number(b), 0) >>> 0;
    const mask = Number(bits) === 0 ? 0 : (~0 << (32 - Number(bits))) >>> 0;
    return /^\d+\.\d+\.\d+\.\d+$/.test(net) && ((toN(net) & mask) >>> 0) === ((toN(ip) & mask) >>> 0);
  }
  const stationHeard = (cfg, sender) => Number(cfg.connection.bind_port) === STATION.port && ipMatch(sender.host, STATION.host);
  function jsonPointer(doc, ptr) {
    let cur = doc;
    for (const raw of String(ptr).split("/").slice(1)) {
      const k = raw.replace(/~1/g, "/").replace(/~0/g, "~");
      if (cur === null || typeof cur !== "object" || !(k in cur)) throw new Error("missing");
      cur = cur[k];
    }
    return cur;
  }
  function parseNmea(line) {
    if (!/^[$!]/.test(line)) return null;
    const [body] = line.slice(1).split("*"), parts = body.split(","), a = parts[0];
    return [a.startsWith("P") ? a : a.slice(2), parts.slice(1)];
  }
  function parseSyslog(line) {
    const m = line.match(/^<(\d{1,3})>(?:([A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d) (\S+) )?(?:([^:\[\s]+)(?:\[\d+\])?: )?(.*)$/);
    if (!m) return null;
    const pri = Number(m[1]);
    return {severity: pri % 8, facility: Math.floor(pri / 8), hostname: m[3] || null, app_name: m[4] || null, message: m[5]};
  }
  function coerce(v, dt) {
    if (v === undefined || v === null || v === "") return undefined;
    if (dt === "string") return typeof v === "string" ? v : JSON.stringify(v);
    if (dt === "bool") { const x = String(v).toLowerCase(); return ["1", "true", "on", "a", "up"].includes(x) ? true : ["0", "false", "off", "v", "down"].includes(x) ? false : NaN; }
    const n = Number(v);
    return Number.isFinite(n) ? n : NaN;
  }
  function udpValue(p, ms) {
    const a = p.address, f = stationFrame(ms);
    let raw;
    try {
      if (a.format === "json") {
        if (a.match_pointer && String(jsonPointer(f.doc, a.match_pointer)) !== a.match_value) return null;
        raw = jsonPointer(f.doc, a.value_pointer);
      } else if (a.format === "nmea") {
        const got = f.lines.map(parseNmea).find((x) => x && x[0] === a.sentence);
        if (!got) return null;
        const fld = got[1][a.field - 1];
        if (fld === undefined || fld === "") return {v: null, q: 0, f: ["PARSE_ERROR"]};
        if (a.coordinate) { const v = Number(fld), deg = Math.floor(v / 100); raw = r((deg + (v - deg * 100) / 60) * (/[SW]/.test(got[1][a.field]) ? -1 : 1), 7); }
        else raw = fld;
      } else if (a.format === "syslog") {
        const m = parseSyslog(f.syslog);
        if (!m || (a.match && !new RegExp(a.match).test(m.message))) return null;
        raw = m[a.field];
      } else if (a.format === "raw") {
        const line = f.lines.find((l) => !a.prefix || l.startsWith(a.prefix));
        if (!line) return null;
        raw = line.slice((a.prefix || "").length);
      } else return null;                                  // delimited / binary: this station does not send them
    } catch (e) { return {v: null, q: 0, f: ["PARSE_ERROR"]}; }
    const v = coerce(raw, p.data_type);
    if (v === undefined || Number.isNaN(v)) return {v: null, q: 0, f: ["PARSE_ERROR"]};
    return {v: typeof v === "boolean" || typeof v === "string" ? v : scale(p, v), q: 192};
  }


  // ---- MQTT broker with smart water meters (JSON) and a Sparkplug B solar edge node (as run_demo.py)
  const BROKER = "mqtt://127.0.0.1:18830";
  const METERS = [101, 102, 103, 104];
  const brokerOk = (cfg) => String(cfg.connection.broker_url || "").replace(/\/$/, "") === BROKER && (cfg.connection.auth || "anonymous") === "anonymous";
  const mqttTopicMatch = (f, t) => { const fp = f.split("/"), tp = t.split("/");
    for (let i = 0; i < fp.length; i++) { if (fp[i] === "#") return true; if (i >= tp.length || (fp[i] !== "+" && fp[i] !== tp[i])) return false; }
    return fp.length === tp.length; };
  function meterDoc(m, ms) {
    const t = (ms - t0) / 1000, flow = Math.max(0, (6 + m % 7) * (1 + 0.4 * Math.sin(t / 45 + m)));
    return {id: m, ts: Math.floor(ms / 2000) * 2000, flow: r(flow, 2), total: r(15000 + m * 37 + t * flow / 3600, 3),
      pressure: r(3.1 + 0.2 * Math.sin(t / 60 + m), 2), battery: 92 - m % 5, valve: "open"};
  }
  const inv3Down = (ms) => { const ph = ((ms - t0) / 1000) % 120; return ph >= 100; };
  function solarMetrics(ms) {
    const t = (ms - t0) / 1000, sun = Math.max(0, Math.sin(t / 600)) * 0.3 + 0.7;
    const inv = [1, 2, 3].map((i) => (i === 3 && inv3Down(ms)) ? 0 : r(280 * sun * (1 + 0.03 * Math.sin(t / 30 + i)), 2));
    const node = {"Plant/Power": ["Float", r(inv.reduce((a, b) => a + b, 0), 2)], "Plant/Energy": ["Double", r(18420 + t * 0.23, 3)],
      "Plant/Irradiance": ["Float", r(950 * sun, 1)]};
    const devs = {};
    [1, 2, 3].forEach((i) => { devs[`inv-${i}`] = {Power: ["Float", inv[i - 1]], Temperature: ["Float", r(38 + i + 6 * sun, 1)], Running: ["Boolean", true], Faults: ["Int32", 0]}; });
    return {node, devs};
  }
  // ---- IEC 61850 feeder relay, IED FDR21 (as run_demo.py feeder_relay, model tools/simulators/scl/feeder_relay.icd)
  const IED = {host: "127.0.0.1", port: 10102, name: "FDR21", ld: "FDR21LD0"};
  const relayPh = (ms) => ((ms - t0) / 1000) % 240;
  const relayTripped = (ms) => relayPh(ms) >= 151 && relayPh(ms) < 166;
  const relayLoad = (ms) => relayTripped(ms) ? 0 : 1 + 0.1 * Math.sin((ms - t0) / 80000);
  const DB = (v) => ({db: v});                                  // Dbpos marker
  // LN -> DO -> [[attribute path, fc, kind, value fn]]
  const IEC_TREE = {
    LLN0: {Beh: [["stVal", "ST", "int", () => 1]], Health: [["stVal", "ST", "int", () => 1]],
      NamPlt: [["vendor", "DC", "string", () => "Opcare"], ["swRev", "DC", "string", () => "1.0"], ["d", "DC", "string", () => "Feeder 21 protection relay"]]},
    LPHD1: {PhyHealth: [["stVal", "ST", "int", () => 1]]},
    MMXU1: {Beh: [["stVal", "ST", "int", () => 1]],
      TotW: [["mag.f", "MX", "float", (ms) => r(3.2 * relayLoad(ms) + rnd(-0.01, 0.01), 3)], ["d", "DC", "string", () => "Feeder active power (MW)"]],
      TotVAr: [["mag.f", "MX", "float", (ms) => r(0.9 * relayLoad(ms) + rnd(-0.01, 0.01), 3)], ["d", "DC", "string", () => ""]],
      Hz: [["mag.f", "MX", "float", () => r(50 + rnd(-0.02, 0.02), 3)], ["d", "DC", "string", () => ""]],
      A: ["phsA", "phsB", "phsC"].map((ph, i) => [`${ph}.cVal.mag.f`, "MX", "float", (ms) => r([182, 179.6, 184.1][i] * relayLoad(ms) + rnd(-0.5, 0.5), 1)]),
      PhV: ["phsA", "phsB", "phsC"].map((ph) => [`${ph}.cVal.mag.f`, "MX", "float", () => r(6.35 + rnd(-0.02, 0.02), 3)])},
    XCBR1: {Beh: [["stVal", "ST", "int", () => 1]], Pos: [["stVal", "ST", "enum", (ms) => DB(relayTripped(ms) ? 1 : 2)], ["ctlModel", "CF", "int", () => 0]],
      OpCnt: [["stVal", "ST", "int", (ms) => 842 + 2 * Math.floor((ms - t0) / 240000) + (relayPh(ms) >= 151 ? 1 : 0) + (relayPh(ms) >= 166 ? 1 : 0)]]},
    PTOC1: {Beh: [["stVal", "ST", "int", () => 1]], Str: [["general", "ST", "bool", (ms) => relayPh(ms) >= 150 && relayPh(ms) < 152]],
      Op: [["general", "ST", "bool", (ms) => relayPh(ms) >= 151 && relayPh(ms) < 152]]},
  };
  const IEC_REPORTS = [
    {name: "brcbEV", fc: "BR", buffered: true, dataset: "Events", members: ["XCBR1.ST.Pos", "PTOC1.ST.Op", "PTOC1.ST.Str"]},
    {name: "urcbMX", fc: "RP", buffered: false, dataset: "Measurands", members: ["MMXU1.MX.TotW", "MMXU1.MX.TotVAr", "MMXU1.MX.Hz"]}];
  const IEC_KIND = {float: "floating-point(32)", int: "integer(32)", bool: "boolean", string: "visible-string(255)", enum: "bit-string(2)"};
  // ---- IEC 61400-25 wind turbine WTG07 (as run_demo.py WindTurbine, model tools/simulators/scl/wind_turbine.icd)
  const WTG = {host: "127.0.0.1", port: 10103, name: "WTG07", ld: "WTG07WTG"};
  const wtgWind = (ms) => { const t = (ms - t0) / 1000; return Math.max(0, 9.5 + 2.2 * Math.sin(t / 40) + 1.1 * Math.sin(t / 7.3) + rnd(-0.4, 0.4)); };
  const wtgFault = (ms) => ((ms - t0) / 1000) % 600 >= 480 && ((ms - t0) / 1000) % 600 < 510;            // a fault for 30 s every 10 min
  const wtgPower = (ms) => { const v = wtgWind(ms); return wtgFault(ms) || v < 3 || v >= 25 ? 0 : v >= 12.5 ? 3600 : 3600 * ((v - 3) / 9.5) ** 3; };
  const MV = (fn, d = "") => [["mag.f", "MX", "float", fn], ["d", "DC", "string", () => d]];
  const STV = (fn) => [["actSt", "ST", "int", fn], ["oldSt", "ST", "int", () => 4]];
  const CTE = (fn) => [["actCtVal", "ST", "int", fn], ["oldCtVal", "ST", "int", fn]];
  const WTG_TREE = {
    LLN0: {Beh: [["stVal", "ST", "int", () => 1]], Health: [["stVal", "ST", "int", () => 1]],
      NamPlt: [["vendor", "DC", "string", () => "Opcare"], ["swRev", "DC", "string", () => "2.4"], ["d", "DC", "string", () => "Wind turbine WTG07, 3.6 MW"]]},
    LPHD1: {PhyHealth: [["stVal", "ST", "int", () => 1]]},
    WTUR1: {TotWh: CTE((ms) => 18204331000 + Math.floor((ms - t0) / 1000) * 45000), OpTmh: CTE((ms) => 61204 + Math.floor((ms - t0) / 60000)),
      StrCnt: CTE((ms) => 3412 + Math.floor((ms - t0) / 600000)), TurSt: STV((ms) => wtgFault(ms) ? 7 : wtgWind(ms) >= 3 ? 4 : 2),
      W: MV((ms) => r(wtgPower(ms), 1), "Active power (kW)"), VAr: MV((ms) => r(wtgPower(ms) * 0.05, 1)), DmdW: MV(() => 3600)},
    WROT1: {RotSt: STV((ms) => wtgFault(ms) ? 1 : 4), RotSpd: MV((ms) => r(wtgFault(ms) ? 0 : Math.min(14, 5 + 0.8 * wtgWind(ms)), 2), "Rotor speed (rpm)"),
      PtAngValBl1: MV((ms) => r(wtgFault(ms) ? 90 : Math.max(0, 2.2 * (wtgWind(ms) - 12.5)), 2)), PtAngValBl2: MV((ms) => r(wtgFault(ms) ? 90 : Math.max(0, 2.2 * (wtgWind(ms) - 12.5)) + 0.1, 2)),
      PtAngValBl3: MV((ms) => r(wtgFault(ms) ? 90 : Math.max(0, 2.2 * (wtgWind(ms) - 12.5)) + 0.15, 2))},
    WTRM1: {TrmTmpShfBrg1: MV((ms) => r(41 + wtgPower(ms) / 300, 1)), GbxOilTmp: MV((ms) => r(52 + wtgPower(ms) / 250, 1)), GbxOilLev: MV(() => 87)},
    WGEN1: {GnSt: STV((ms) => wtgFault(ms) ? 1 : 4), GnSpd: MV((ms) => r(wtgFault(ms) ? 0 : Math.min(14, 5 + 0.8 * wtgWind(ms)) * 107.5, 1)), W: MV((ms) => r(wtgPower(ms) * 1.02, 1)),
      GnTmpSta: MV((ms) => r(62 + wtgPower(ms) / 120, 1)), GnTmpRtr: MV((ms) => r(55 + wtgPower(ms) / 150, 1))},
    WCNV1: {CnvSt: STV((ms) => wtgFault(ms) ? 1 : 4), CnvTmp: MV((ms) => r(38 + wtgPower(ms) / 200, 1)), Hz: MV(() => r(50 + rnd(-0.02, 0.02), 3))},
    WNAC1: {WdSpd: MV((ms) => r(wtgWind(ms), 2), "Wind speed (m/s)"), WdDir: MV(() => r(rnd(-4, 4), 1)), Dir: MV(() => r(312 + rnd(-3, 3), 1)), ExTmp: MV(() => 18.5),
      IntlTmp: MV((ms) => r(27 + wtgPower(ms) / 400, 1))},
    WYAW1: {YwSt: STV(() => 1), YwAng: MV(() => r(312 + rnd(-3, 3), 1)), CabTwstCnt: CTE(() => 2)},
    WMET1: {MetAlt1Hor: MV((ms) => r(wtgWind(ms) * 1.04, 2)), HorWdDir: MV(() => r(310 + rnd(-3, 3), 1)), EnvTmp: MV(() => 18.2), EnvPres: MV(() => 1011.6), EnvHum: MV(() => 64)},
    WALM1: {AlmSt: STV((ms) => wtgFault(ms) ? 1 : 0), AlmCnt: CTE((ms) => 57 + Math.floor((ms - t0) / 600000))},
  };
  const WTG_REPORTS = [
    {name: "brcbOp", fc: "BR", buffered: true, dataset: "Operation", members: ["WTUR1.ST.TurSt", "WTUR1.ST.TotWh", "WGEN1.ST.GnSt", "WALM1.ST.AlmSt"]},
    {name: "urcbMX", fc: "RP", buffered: false, dataset: "Measurements", members: ["WTUR1.MX.W", "WNAC1.MX.WdSpd", "WROT1.MX.RotSpd", "WGEN1.MX.GnSpd"]}];
  const IEDS = [{...IED, tree: IEC_TREE, reports: IEC_REPORTS, what: "relay"}, {...WTG, tree: WTG_TREE, reports: WTG_REPORTS, what: "wind turbine"}];
  const LN_DESC = {WTUR: "Wind turbine general information", WROT: "Wind turbine rotor", WTRM: "Wind turbine transmission (drive train)", WGEN: "Wind turbine generator",
    WCNV: "Wind turbine converter", WNAC: "Wind turbine nacelle", WYAW: "Wind turbine yawing", WMET: "Wind power plant meteorological information",
    WALM: "Wind turbine alarm information", MMXU: "Measurement (three-phase)", XCBR: "Circuit breaker", PTOC: "Time overcurrent protection",
    LLN0: "Logical node zero", LPHD: "Physical device information"};
  const DO_DESC = {TotWh: "Total active energy production (counter)", OpTmh: "Operating time (hours counter)", StrCnt: "Number of starts (counter)",
    TurSt: "Turbine operating state", W: "Active power", VAr: "Reactive power", DmdW: "Demanded active power", RotSt: "Rotor state", RotSpd: "Rotor speed",
    PtAngValBl1: "Pitch angle, blade 1", PtAngValBl2: "Pitch angle, blade 2", PtAngValBl3: "Pitch angle, blade 3", GbxOilTmp: "Gearbox oil temperature",
    GnSpd: "Generator speed", GnSt: "Generator state", WdSpd: "Wind speed at the nacelle", WdDir: "Wind direction relative to the nacelle", AlmSt: "Alarm state",
    AlmCnt: "Number of alarms (counter)", MetAlt1Hor: "Horizontal wind speed (met mast)", EnvTmp: "Ambient temperature", TotW: "Total active power", Pos: "Position"};
  const CDC_MEANING = {actSt: "state (STV)", oldSt: "previous state (STV)", actCtVal: "counter value (CTE)", oldCtVal: "previous counter value (CTE)"};
  const lnInfo = (ln) => { const m = /^(.*?)([A-Z]{4})([0-9]*)$/.exec(ln); const c = ln.endsWith("LLN0") ? "LLN0" : m?.[2];
    return c ? {class: c, ...(LN_DESC[c] ? {description: LN_DESC[c], standard: c.startsWith("W") ? "IEC 61400-25-2" : "IEC 61850-7-4"} : {})} : {}; };
  const iedOf = (cfg) => IEDS.find((x) => x.host === cfg.connection.host && Number(cfg.connection.port ?? 102) === x.port);
  function iecAccess(cfg) {
    const c = cfg.connection, ied = iedOf(cfg);
    if (!ied) return {error: {code: "CONN_TIMEOUT", message: `no answer from ${c.host}:${c.port ?? 102} (in this demo: the relay ${IED.host}:${IED.port}, the wind turbine ${WTG.host}:${WTG.port})`}};
    if (c.tls?.enabled) return {error: {code: "TLS_FAILED", message: `TLS handshake with ${c.host}:${c.port} failed: the demo ${ied.what} does not use TLS`}};
    if (c.ied_name && !ied.ld.startsWith(c.ied_name)) return {error: {code: "ADDR_INVALID", message: `this server is not IED '${c.ied_name}': its logical devices are ${ied.ld}`}};
    return {ied};
  }
  function iecLeaf(objectRef, fc, ied) {
    const m = String(objectRef || "").match(/^([A-Za-z0-9_]+)\/([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)\.(.+)$/);
    if (!m || !ied || m[1] !== ied.ld) return null;
    return (ied.tree[m[2]]?.[m[3]] || []).find(([path, f]) => path === m[4] && f === fc) || null;
  }
  function iecValue(cfg, p, ms) {
    const leaf = iecLeaf(p.address.object_ref, p.address.fc, iedOf(cfg));
    if (!leaf) return {v: null, q: 4, f: ["NOT_IN_IED"]};
    let v = leaf[3](ms);
    if (v && typeof v === "object" && "db" in v) v = p.data_type === "string" ? ["intermediate", "off", "on", "bad-state"][v.db] : v.db;
    const dt = p.data_type;
    if (dt === "bool") return typeof v === "boolean" ? {v, q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "string") return {v: String(v), q: 192};
    if (typeof v === "string") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "int" || dt === "enum") return {v: Math.round(Number(v)), q: 192};
    return {v: scale(p, Number(v)), q: 192};
  }
  function iecBrowse(path, cfg) {
    const ms = now(), ied = iedOf(cfg) || IEDS[0], LD = ied.ld, TREE = ied.tree;
    if (!path) return {items: [{path: LD, name: LD, kind: "folder", has_children: true, info: {node: "logical device"}}]};
    if (path === LD) return {items: Object.keys(TREE).map((ln) => ({path: `${LD}/${ln}`, name: ln, kind: "object", has_children: true, info: {node: "logical node", ...lnInfo(ln)}}))};
    const [, rest] = path.split("/"), [ln, d0] = rest.split(".");
    if (!d0) {
      const items = Object.entries(TREE[ln] || {}).map(([d, leaves]) => ({path: `${LD}/${ln}.${d}`, name: d, kind: "object", has_children: true,
        info: {node: "data object", fc: [...new Set(leaves.map((x) => x[1]))].join("/"), ...(DO_DESC[d] ? {description: DO_DESC[d]} : {})}}));
      if (ln === "LLN0") ied.reports.forEach((rp) => items.push({path: `${LD}/LLN0.${rp.fc}.${rp.name}`, name: rp.name, kind: "report", has_children: false,
        info: {node: "report control block", buffered: rp.buffered, dataset: `${LD}/LLN0$${rp.dataset}`, enabled: false, rpt_id: `${LD}/LLN0.${rp.name}`,
          members: rp.members.map((m) => `${LD}/${m}`)}, report: {rcb_ref: `${LD}/LLN0.${rp.fc}.${rp.name}`, buffered: rp.buffered}}));
      return {items};
    }
    return {items: (TREE[ln]?.[d0] || []).map(([apath, fc, kind, fn]) => { let v = fn(ms); if (v && typeof v === "object") v = ["intermediate", "off", "on", "bad-state"][v.db];
      const ref = `${LD}/${ln}.${d0}.${apath}`;
      return {path: `${ref}#${fc}`, name: apath, kind: "variable", has_children: false, address: {object_ref: ref, fc}, data_type: kind,
        info: {fc, type: IEC_KIND[kind], sample: String(v), quality: 192, ...(CDC_MEANING[apath] ? {meaning: CDC_MEANING[apath]} : {})}}; })};
  }

  // ---- DNP3 feeder RTU, outstation 10 (as run_demo.py feeder_rtu)
  const RTU = {host: "127.0.0.1", port: 20010, outstation: 10, master: 1};
  const feederTripped = (ms) => { const ph = ((ms - t0) / 1000) % 180; return ph >= 100 && ph < 120; };
  const RTU_POINTS = {
    analog_input: [182.0, 179.5, 184.2, 11.02, 11.05, 10.98, 3.21, 0.94, 0.96, 50.0].map((base, i) => (ms) => {
      const trip = feederTripped(ms), load = trip ? 0 : 1 + 0.12 * Math.sin((ms - t0) / 90000);
      if (i < 3) return r(base * load + rnd(-0.8, 0.8), 1);
      if (i < 6) return r(base + rnd(-0.03, 0.03) + (trip ? 0.12 : 0), 3);
      if (i === 8) return trip ? 0 : r(base + rnd(-0.005, 0.005), 3);
      if (i === 9) return r(base + rnd(-0.03, 0.03), 3);
      return r(base * load + rnd(-0.02, 0.02), 3);
    }),
    binary_input: [(ms) => feederTripped(ms), (ms) => feederTripped(ms), () => false, () => false],
    double_bit_binary_input: [(ms) => feederTripped(ms) ? 1 : 2, () => 2],
    counter: [(ms) => 8412650 + Math.floor((ms - t0) / 1000 * 0.9), (ms) => 1284 + 2 * Math.floor((ms - t0) / 180000) + (feederTripped(ms) ? 1 : 0)],
  };
  const DNP_LABEL = {binary_input: "Binary input", double_bit_binary_input: "Double-bit input", counter: "Counter", analog_input: "Analog input"};
  const DNP_VAR = {binary_input: "g1v2", double_bit_binary_input: "g3v2", counter: "g20v1", analog_input: "g30v5"};
  const DNP_TYPE = {binary_input: "bool", double_bit_binary_input: "enum", counter: "int", analog_input: "float"};
  function dnpAccess(cfg) {
    const c = cfg.connection;
    if (c.host !== RTU.host || Number(c.port ?? 20000) !== RTU.port) return {error: {code: "CONN_TIMEOUT", message: `no answer from ${c.host}:${c.port ?? 20000} (in this demo the RTU is ${RTU.host}:${RTU.port})`}};
    if (c.tls?.enabled) return {error: {code: "TLS_FAILED", message: `TLS handshake with ${c.host}:${c.port} failed: the demo RTU does not use TLS`}};
    if (Number(c.outstation_address) !== RTU.outstation || Number(c.master_address ?? 1) !== RTU.master)
      return {error: {code: "CONN_TIMEOUT", message: `no response from outstation ${c.outstation_address} within ${c.response_timeout_ms ?? 5000} ms (the demo RTU is outstation ${RTU.outstation} and expects master ${RTU.master})`}};
    return {};
  }
  function dnpValue(cfg, p, ms) {
    const fn = RTU_POINTS[p.address.group]?.[p.address.index];
    if (!fn) return {v: null, q: 4, f: ["NOT_IN_OUTSTATION"]};
    const raw = fn(ms), dt = p.data_type;
    if (dt === "bool") return typeof raw === "boolean" ? {v: raw, q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "string") return {v: p.address.group === "double_bit_binary_input" ? ["intermediate", "off", "on", "indeterminate"][raw] : String(raw), q: 192};
    if (dt === "int" || dt === "enum") return {v: Math.round(Number(raw)), q: 192};
    return typeof raw === "boolean" ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: scale(p, Number(raw)), q: 192};
  }
  function dnpBrowse(path) {
    const ms = now(), items = [];
    Object.entries(RTU_POINTS).forEach(([kind, fns]) => {
      if (path && path.split("/")[0] !== kind) return;
      items.push({path: kind, name: `${DNP_LABEL[kind]}s`, kind: "object", has_children: true, info: {count: fns.length, sample: `${fns.length} point(s), ${DNP_VAR[kind]}`}});
      fns.forEach((fn, i) => { const v = fn(ms);
        items.push({path: `${kind}/${i}`, name: `${DNP_LABEL[kind]} ${i}`, kind: "variable", has_children: false, address: {group: kind, index: i}, data_type: DNP_TYPE[kind],
          info: {variation: DNP_VAR[kind], sample: kind === "double_bit_binary_input" ? ["intermediate", "off", "on", "indeterminate"][v] : typeof v === "boolean" ? (v ? "on" : "off") : String(v), quality: 192, flags: "ONLINE"}}); });
    });
    return {items};
  }

  // ---- IP cameras (as run_demo.py demo_cameras): Gate 1 (ONVIF + events) and Loading bay (RTSP only)
  const CAM = {host: "127.0.0.1", user: "viewer", password: "viewer", discovery: "127.0.0.1:13702",
    gate: {port: 18080, rtsp: "rtsp://127.0.0.1:18554/stream1", res: "1920x1080", fps: 25, kbps: 2048, name: "Gate 1 camera"},
    bay: {rtsp: "rtsp://127.0.0.1:18555/bay", res: "1280x720", fps: 15, kbps: 1024, name: "Loading bay camera"}};
  const CAM_TOPICS = ["tns1:VideoSource/MotionAlarm", "tns1:RuleEngine/CellMotionDetector/Motion",
    "tns1:VideoSource/ImageTooBlurry/ImagingService", "tns1:Device/Trigger/DigitalInput"];
  const camT = (ms) => (ms - t0) / 1000;
  const camEvent = (topic, ms) => {
    const t = camT(ms);
    if (/MotionAlarm|CellMotion/.test(topic)) return {v: t % 90 < 12, since: t0 + (Math.floor(t / 90) * 90 + (t % 90 < 12 ? 0 : 12)) * 1000};
    if (/DigitalInput/.test(topic)) return {v: t % 240 > 210, since: t0 + (Math.floor(t / 240) * 240 + (t % 240 > 210 ? 210 : 0)) * 1000};
    return {v: false, since: t0};
  };
  function camWhich(cfg) {
    const c = cfg.connection;
    const user = c.username, pw = c.password_ref ? secrets.get(c.password_ref) : undefined;
    if (c.onvif) {
      if (c.host !== CAM.host || Number(c.onvif_port ?? 80) !== CAM.gate.port) return {error: {code: "CONN_TIMEOUT", message: `no answer from ${c.host}:${c.onvif_port ?? 80} within 10 s (in this demo the ONVIF camera is ${CAM.host}:${CAM.gate.port})`}};
      if (c.tls?.enabled) return {error: {code: "TLS_FAILED", message: `TLS with ${c.host}:${c.onvif_port} failed: the demo camera answers plain http`}};
      if (user !== CAM.user || pw !== CAM.password) return {error: {code: "AUTH_FAILED", message: "the camera refused the user name or password (GetCapabilities: Sender not Authorized)"}, auth: true};
      if (c.profile_token && !["main", "sub"].includes(c.profile_token)) return {error: {code: "ADDR_INVALID", message: `the camera has no media profile '${c.profile_token}' (it has main, sub)`}};
      return {cam: c.profile_token === "sub" ? {...CAM.gate, res: "640x360", fps: 15, kbps: 512} : CAM.gate, onvif: true};
    }
    const url = String(c.rtsp_url || "").replace(/\/\/[^@/]*@/, "//");
    const cam = [CAM.gate, CAM.bay].find((x) => x.rtsp === url);
    if (!cam) return {error: {code: "CONN_REFUSED", message: `cannot connect to RTSP ${url.split("/")[2] || "?"}: Connection refused (in this demo the streams are ${CAM.gate.rtsp} and ${CAM.bay.rtsp})`}};
    if (user !== CAM.user || pw !== CAM.password) return {error: {code: "AUTH_FAILED", message: "the camera refused the RTSP user name or password (DESCRIBE)"}, auth: true};
    return {cam, onvif: false};
  }
  const bayDown = (ms) => camT(ms) % 480 > 440;
  function camValue(cfg, p, ms) {
    const w = camWhich(cfg), a = p.address || {}, dt = p.data_type;
    if (w.auth) return {v: null, q: 0, f: ["AUTH"]};
    const down = w.error || (w.cam === CAM.bay && bayDown(ms));
    if (a.metric === "onvif_event") {
      if (!w.onvif) return {v: null, q: 4, f: ["NO_EVENTS"]};
      const e = camEvent(a.topic || "", ms);
      return {v: dt === "string" ? String(e.v) : dt === "int" ? Number(e.v) : e.v, q: 192, ts: new Date(e.since).toISOString()};
    }
    if (a.metric === "online") return {v: dt === "string" ? String(!down) : dt === "int" ? Number(!down) : !down, q: 192};
    if (down) return {v: null, q: 24};
    const v = {fps: r(w.cam.fps + rnd(-0.05, 0.05), 2), bitrate_kbps: r(w.cam.kbps * rnd(0.97, 1.03), 1), resolution: w.cam.res, codec: "H.264"}[a.metric];
    return {v: dt === "int" ? Math.round(v) : v, q: 192};
  }
  function camBrowse(cfg, args) {
    const path = args.path || "", ms = now();
    if (!path) {
      const addr = args.address ? String(args.address).trim() : "";
      if (addr && addr !== CAM.discovery && addr !== CAM.host) return {items: []};
      return {items: [{path: `${CAM.host}:${CAM.gate.port}`, name: `${CAM.gate.name} (${CAM.host})`, kind: "folder", has_children: true,
        info: {host: CAM.host, onvif_port: CAM.gate.port, manufacturer: "Opcare", model: "SIM-CAM 4K", xaddr: `http://${CAM.host}:${CAM.gate.port}/onvif/device_service`}}]};
    }
    const [host, port] = path.split(":");
    const w = camWhich({...cfg, connection: {...cfg.connection, host, onvif: true, onvif_port: Number(port || 80)}});
    if (w.error) return {error: w.error};
    const metric = (m, name, dt, sample) => ({path: `${path}/${m}`, name, kind: "variable", has_children: false, address: {metric: m}, data_type: dt,
      info: {type: "stream health", sample: String(sample)}});
    return {items: [metric("online", "Online", "bool", "true"), metric("fps", "Frames per second", "float", w.cam.fps),
      metric("bitrate_kbps", "Bitrate (kbit/s)", "float", w.cam.kbps), metric("resolution", "Resolution", "string", w.cam.res), metric("codec", "Codec", "string", "H.264"),
      ...[["main", "MainStream", "1920x1080", 25, 2048, CAM.gate.rtsp], ["sub", "SubStream", "640x360", 15, 512, "rtsp://127.0.0.1:18554/stream2"]].map(([tok, name, res, fps, br, uri]) => ({
        path: `${path}/profile/${tok}`, name: `Profile ${name} (${tok})`, kind: "object", has_children: false,
        info: {encoding: "H264", resolution: res, fps_limit: fps, bitrate_limit_kbps: br, stream_uri: uri, used: (cfg.connection.profile_token || "main") === tok}})),
      ...CAM_TOPICS.map((t) => ({path: `${path}/event/${t}`, name: t.split(":")[1], kind: "variable", has_children: false, address: {metric: "onvif_event", topic: t},
        data_type: "bool", info: {type: "ONVIF event", sample: String(camEvent(t, ms).v)}}))]};
  }

  // ---- BACnet building (as run_demo.py building_bms): AHU-1 on BACnet/IP, router to MS/TP network 5 with two VAVs
  const BMS = {host: "127.0.0.1", port: 47808, network: 5};
  const bmsLoad = (ms) => 0.5 + 0.5 * Math.sin((ms - t0) / 600000 * 2 * Math.PI);
  const bmsT = (ms) => (ms - t0) / 1000;
  const NOFLAGS = [false, false, false, false];
  const BMS_DEVICES = {
    1001: {name: "AHU-1 controller", model: "Opcare demo AHU controller", objects: {
      "analog-input:1": ["Supply air temperature", "°C", (ms) => r(14 + rnd(-0.3, 0.3) + 0.8 * (1 - bmsLoad(ms)), 1), "AHU-1 supply air"],
      "analog-input:2": ["Return air temperature", "°C", (ms) => r(23 + 1.5 * bmsLoad(ms) + rnd(-0.1, 0.1), 1)],
      "analog-input:3": ["Outside air temperature", "°C", (ms) => r(29 + 6 * bmsLoad(ms) + rnd(-0.1, 0.1), 1)],
      "analog-value:1": ["Supply air setpoint", "°C", () => 14.0],
      "analog-output:1": ["Chilled water valve", "%", (ms) => Math.round(25 + 55 * bmsLoad(ms))],
      "analog-output:2": ["Supply fan speed", "%", (ms) => bmsT(ms) % 540 > 500 ? 100 : Math.round(60 + 30 * bmsLoad(ms)), null,
        (ms) => [false, false, bmsT(ms) % 540 > 500, false]],
      "binary-input:1": ["Supply fan status", null, () => 1, null, null, ["Running", "Stopped"]],
      "binary-input:2": ["Filter dirty alarm", null, (ms) => bmsT(ms) % 420 > 360 ? 1 : 0, null, (ms) => [bmsT(ms) % 420 > 360, false, false, false], ["Dirty", "Clean"]],
      "multi-state-value:1": ["Operating mode", null, () => 2, null, null, null, ["Off", "Occupied", "Unoccupied", "Night purge"]],
      "analog-value:10": ["Chiller plant power", "kW", (ms) => Math.round(120 + 140 * bmsLoad(ms) + rnd(-2, 2)), "Chillers 1+2"]}},
  };
  [[12, 3012, 23.4], [13, 3013, 22.9]].forEach(([mac, inst, base]) => {
    BMS_DEVICES[inst] = {name: `VAV 3-${mac}`, model: "Opcare demo VAV controller", network: BMS.network, mac: mac.toString(16).padStart(2, "0"), objects: {
      "analog-input:0": ["Zone temperature", "°C", (ms) => r(base + 0.8 * bmsLoad(ms) + rnd(-0.1, 0.1), 1)],
      "analog-value:0": ["Zone setpoint", "°C", () => 23.0],
      "analog-output:0": ["Damper position", "%", (ms) => Math.round(30 + 50 * bmsLoad(ms))],
      "analog-input:1": ["Airflow", "l/s", (ms) => Math.round(200 + 250 * bmsLoad(ms))]}};
  });
  const BAC_PV_TYPES = {binary: ["bool", "int", "enum", "string"], multi: ["int", "enum", "string", "float"], analog: ["float", "int", "string"], text: ["string"]};
  const bacKind = (t) => /^binary/.test(t) ? "binary" : /^multi-state/.test(t) ? "multi" : t === "characterstring-value" ? "text" : "analog";
  const BAC_TYPES = ["analog-input", "analog-output", "analog-value", "binary-input", "binary-output", "binary-value", "multi-state-input", "multi-state-output",
    "multi-state-value", "accumulator", "pulse-converter", "integer-value", "positive-integer-value", "large-analog-value", "characterstring-value", "loop", "device"];
  function bmsDevice(d) {     // configured device -> simulated device, or an error
    if (d.host !== BMS.host || Number(d.port ?? 47808) !== BMS.port) return {error: {code: "CONN_TIMEOUT", message: `no answer from BACnet device ${d.host}:${d.port ?? 47808} within 3000 ms (3 attempt(s)) (in this demo the building is ${BMS.host}:${BMS.port})`}};
    const inst = d.network !== undefined ? Object.keys(BMS_DEVICES).find((k) => BMS_DEVICES[k].network === Number(d.network) && BMS_DEVICES[k].mac === String(d.mac || "").toLowerCase()) : "1001";
    if (!inst) return {error: {code: "CONN_TIMEOUT", message: `no answer from BACnet device ${d.host}:${d.port ?? 47808} network ${d.network} MAC ${d.mac} (the demo router has MAC 0c and 0d on network 5)`}};
    if (d.device_instance !== undefined && Number(d.device_instance) !== Number(inst)) return {error: {code: "ADDR_INVALID", message: `device ${d.id} answered object:unknown-object (it is device ${inst})`}};
    return {inst: Number(inst), dev: BMS_DEVICES[inst]};
  }
  function bmsValue(cfg, p, ms) {
    const a = p.address || {}, d = (cfg.connection.devices || []).find((x) => x.id === a.device);
    const found = d ? bmsDevice(d) : {error: true};
    if (found.error) return {v: null, q: 24};
    const o = found.dev.objects[`${a.object_type}:${a.instance}`];
    if (!o) return {v: null, q: 4, f: ["UNKNOWN_OBJECT"]};
    const prop = a.property || "present-value", [name, unit, fn, desc, flagsFn, texts, states] = o;
    if (prop === "object-name") return {v: name, q: 192};
    if (prop === "description") return desc ? {v: desc, q: 192} : {v: null, q: 4, f: ["UNKNOWN_PROPERTY"]};
    if (prop === "units") return unit ? {v: {"°C": 62, "%": 98, "kW": 48, "l/s": 87}[unit], q: 192} : {v: null, q: 4, f: ["UNKNOWN_PROPERTY"]};
    if (prop === "status-flags") return {v: (flagsFn ? flagsFn(ms) : NOFLAGS).map((x) => (x ? "1" : "0")).join(""), q: 192};
    if (prop === "out-of-service") return {v: p.data_type === "string" ? "False" : false, q: 192};
    if (prop !== "present-value") return {v: null, q: 4, f: ["UNKNOWN_PROPERTY"]};
    const raw = fn(ms), sf = flagsFn ? flagsFn(ms) : NOFLAGS;
    const f = ["IN_ALARM", "FAULT", "OVERRIDDEN", "OUT_OF_SERVICE"].filter((_, i) => sf[i]);
    const q = sf[1] ? 12 : sf[3] ? 64 : sf[2] ? 216 : 192;
    const dt = p.data_type, kind = bacKind(a.object_type);
    let v;
    if (dt === "string") v = kind === "binary" ? (texts ? texts[raw ? 0 : 1] : raw ? "active" : "inactive") : kind === "multi" && states ? states[raw - 1] : String(raw);
    else if (dt === "bool") v = kind === "analog" ? null : Boolean(raw);
    else if (dt === "int" || dt === "enum") v = Math.round(raw);
    else v = kind === "binary" ? null : scale(p, Number(raw));
    if (v === null) return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    return {v: q === 12 ? null : v, q, f: f.length ? f : undefined};
  }
  function bmsInfo(found) {
    return {device_instance: found.inst, name: found.dev.name, vendor: "Opcare Smart Services", model: found.dev.model, firmware: "1.0",
      protocol_revision: 22, max_apdu: found.dev.network ? 480 : 1476, segmentation: "both", objects: Object.keys(found.dev.objects).length + 1,
      ...(found.dev.network ? {via: `network ${found.dev.network}, MAC ${found.dev.mac}`} : {})};
  }
  function bmsBrowse(cfg, path) {
    const devs = cfg.connection.devices || [], ms = now();
    if (!path) return {items: devs.map((d) => { const f = bmsDevice(d);
      return f.error ? {path: d.id, name: d.id, kind: "folder", has_children: false, info: {error: f.error.message}}
        : {path: d.id, name: `${d.id} · ${f.dev.name}`, kind: "folder", has_children: true, info: bmsInfo(f)}; })};
    const d = devs.find((x) => x.id === path.split(">")[0]);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
    const f = bmsDevice(d);
    if (f.error) return {error: f.error};
    return {items: Object.entries(f.dev.objects).map(([key, [name, unit, fn, desc, flagsFn]]) => {
      const [type, inst] = key.split(":"), sf = flagsFn ? flagsFn(ms) : NOFLAGS;
      const flags = ["IN_ALARM", "FAULT", "OVERRIDDEN", "OUT_OF_SERVICE"].filter((_, i) => sf[i]);
      const kind = bacKind(type);
      return {path: `${d.id}/${key}`, name, kind: "variable", has_children: false, address: {device: d.id, object_type: type, instance: Number(inst)},
        data_type: kind === "binary" ? "bool" : kind === "multi" ? "string" : "float",
        info: {type, sample: String(fn(ms)), quality: sf[1] ? 12 : sf[3] ? 64 : sf[2] ? 216 : 192, ...(unit ? {unit} : {}), ...(desc ? {description: desc} : {}),
          ...(flags.length ? {flags: flags.join(", ")} : {})}}; })};
  }

  // ---- IEC 104 substation gateway, common address 1 (as run_demo.py substation_gateway)
  const GW = {host: "127.0.0.1", port: 12404, ca: 1};
  const gwPh = (ms) => ((ms - t0) / 1000) % 300;
  const gwTripped = (ms) => gwPh(ms) >= 200 && gwPh(ms) < 220;
  const gwLoad = (ms) => gwTripped(ms) ? 0 : 1 + 0.1 * Math.sin((ms - t0) / 120000);
  const gwTap = (ms) => 9 + Math.floor((ms - t0) / 120000) % 3 - 1;
  const GW_OBJECTS = {   // ioa -> [type, value fn]
    1001: ["M_ME_NC_1", (ms) => r(66.1 + (gwTap(ms) - 9) * 0.6 + rnd(-0.05, 0.05), 2)],
    1002: ["M_ME_NC_1", (ms) => r(66.3 + (gwTap(ms) - 9) * 0.6 + rnd(-0.05, 0.05), 2)],
    1003: ["M_ME_NC_1", (ms) => r(65.9 + (gwTap(ms) - 9) * 0.6 + rnd(-0.05, 0.05), 2)],
    1011: ["M_ME_NC_1", (ms) => r(18.4 * gwLoad(ms) + rnd(-0.05, 0.05), 2)],
    1012: ["M_ME_NC_1", (ms) => r(5.6 * gwLoad(ms) + rnd(-0.02, 0.02), 2)],
    1013: ["M_ME_NC_1", () => r(50 + rnd(-0.02, 0.02), 3)],
    1021: ["M_ME_NB_1", (ms) => Math.round(612 + 30 * Math.sin((ms - t0) / 600000))],
    2001: ["M_DP_NA_1", (ms) => gwTripped(ms) ? 1 : 2], 2002: ["M_DP_NA_1", () => 2],
    2101: ["M_SP_NA_1", () => false], 2102: ["M_SP_NA_1", (ms) => gwTripped(ms)], 2103: ["M_SP_NA_1", () => false],
    2201: ["M_ST_NA_1", gwTap],
    3001: ["M_IT_NA_1", (ms) => 1284400 + Math.floor((ms - t0) / 1000 * 18.4 / 3.6)],
  };
  const GW_FAM = {M_SP_NA_1: "SP", M_DP_NA_1: "DP", M_ST_NA_1: "ST", M_BO_NA_1: "BO", M_ME_NA_1: "NA", M_ME_NB_1: "NB", M_ME_NC_1: "NC", M_IT_NA_1: "IT",
    M_SP_TB_1: "SP", M_DP_TB_1: "DP", M_ST_TB_1: "ST", M_BO_TB_1: "BO", M_ME_TD_1: "NA", M_ME_ND_1: "NA", M_ME_TE_1: "NB", M_ME_TF_1: "NC", M_IT_TB_1: "IT"};
  const GW_LABEL = {SP: "Single point", DP: "Double point", ST: "Step position", BO: "Bitstring 32", NA: "Normalised value", NB: "Scaled value", NC: "Short float", IT: "Integrated total"};
  const GW_DT = {SP: ["bool", "int", "string"], DP: ["enum", "int", "string"], ST: ["int", "float", "string"], BO: ["int", "string"], NA: ["float", "string"],
    NB: ["int", "float", "string"], NC: ["float", "int", "string"], IT: ["int", "float", "string"]};
  const GW_DEFAULT = {SP: "bool", DP: "enum", ST: "int", BO: "int", NA: "float", NB: "float", NC: "float", IT: "int"};
  function gwAccess(cfg) {
    const c = cfg.connection, hs = c.hosts || [];
    const h = hs.find((x) => x.host === GW.host && Number(x.port ?? 2404) === GW.port);
    if (!h) return {error: {code: "CONN_TIMEOUT", message: `no answer from ${hs.map((x) => `${x.host}:${x.port ?? 2404}`).join(" or ")} within t0 = ${c.t0_s ?? 30} s (in this demo the gateway is ${GW.host}:${GW.port})`}};
    if (c.tls?.enabled) return {error: {code: "TLS_FAILED", message: `TLS handshake with ${h.host}:${h.port} failed: the demo gateway does not use TLS`}};
    const unknown = (c.common_addresses || []).filter((x) => Number(x) !== GW.ca);
    if (unknown.length) return {error: {code: "ADDR_INVALID", message: `the station does not know common address(es) ${unknown.join(", ")} (the demo gateway is common address ${GW.ca})`}, host: h};
    return {host: h};
  }
  function gwValue(cfg, p, ms) {
    const a = p.address || {}, o = Number(a.ca) === GW.ca ? GW_OBJECTS[a.ioa] : null;
    if (!o) return {v: null, q: 4, f: [Number(a.ca) === GW.ca ? "NOT_IN_STATION" : "UNKNOWN_CA"]};
    const fam = GW_FAM[o[0]];
    if (a.type && GW_FAM[a.type] !== fam) return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    const raw = o[1](ms), dt = p.data_type;
    const f = fam === "IT" ? ["SEQ:0"] : undefined;
    if (dt === "string") return {v: fam === "DP" ? ["intermediate", "off", "on", "indeterminate"][raw] : fam === "SP" ? (raw ? "on" : "off") : String(raw), q: 192};
    if (!GW_DT[fam].includes(dt)) return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "bool") return {v: Boolean(raw), q: 192};
    if (dt === "int" || dt === "enum") return {v: Math.round(Number(raw)), q: 192, f};
    return {v: scale(p, Number(raw)), q: 192, f};
  }
  function gwBrowse(path) {
    const ms = now(), [ca, famOnly] = String(path || "").split("/").filter(Boolean), items = [];
    if (ca && Number(ca) !== GW.ca) return {items: [{path: ca, name: `CA ${ca} · unknown to the station`, kind: "object", has_children: false, info: {error: "the station rejected interrogation"}}]};
    Object.keys(GW_LABEL).forEach((fam) => {
      if (famOnly && fam !== famOnly) return;
      const objs = Object.entries(GW_OBJECTS).filter(([, o]) => GW_FAM[o[0]] === fam);
      if (!objs.length) return;
      const type = objs[0][1][0];
      items.push({path: `${GW.ca}/${fam}`, name: `CA ${GW.ca} · ${GW_LABEL[fam]}s`, kind: "object", has_children: true,
        info: {count: objs.length, type, sample: `${objs.length} object(s), IOA ${objs[0][0]}…${objs[objs.length - 1][0]}`}});
      objs.forEach(([ioa, [t, fn]]) => { const v = fn(ms);
        items.push({path: `${GW.ca}/${ioa}`, name: `IOA ${ioa}`, kind: "variable", has_children: false, address: {ca: GW.ca, ioa: Number(ioa), type: t},
          data_type: GW_DEFAULT[fam], info: {type: t, sample: fam === "DP" ? ["intermediate", "off", "on", "indeterminate"][v] : typeof v === "boolean" ? (v ? "on" : "off") : String(v),
            quality: 192, ...(fam === "IT" ? {flags: "SEQ:0"} : {})}}); });
    });
    return {items};
  }

  // ---- OPC UA server of a bottling line PLC (as run_demo.py bottling_line_server)
  const UA = {url: "opc.tcp://127.0.0.1:48410/line1", ns: "urn:opcare:demo:bottling-line", user: "operator", password: "OpcUa@2026",
    thumb: "5C1A9E0D7B3F2A64C8E1D09B7F4A2E6C3D8B1F07", offered: ["None|None", "Basic256Sha256|SignAndEncrypt", "Aes256_Sha256_RsaPss|SignAndEncrypt"],
    cert: {subject: "O=Opcare Smart Services,CN=Opcare OPC UA test server", issuer: "O=Opcare Smart Services,CN=Opcare OPC UA test server",
      not_after: "2036-11-24", application_uri: "urn:opcare:sim:server"}};
  const lineRunning = (ms) => ((ms - t0) / 1000) % 300 > 20;
  const uaSpeed = (ms) => lineRunning(ms) ? r(18000 + 600 * Math.sin((ms - t0) / 50000) + rnd(-80, 80), 1) : 0;
  const UA_TREE = {
    "Line1/Filler": [["Speed", "Line1.Filler.Speed", "Double", uaSpeed], ["Running", "Line1.Filler.Running", "Boolean", lineRunning],
      ["BottleCount", "Line1.Filler.BottleCount", "Int32", (ms) => 1250400 + Math.floor((ms - t0) / 1000 * 5)],
      ["Mode", "Line1.Filler.Mode", "String", (ms) => lineRunning(ms) ? "AUTO" : "STOPPED"]],
    "Line1/Capper": [["Torque", "Line1.Capper.Torque", "Double", (ms) => lineRunning(ms) ? r(2.35 + rnd(-0.05, 0.05), 3) : 0],
      ["RejectCount", "Line1.Capper.RejectCount", "Int32", (ms) => 312 + Math.floor((ms - t0) / 12000)]],
    "Line1/ShrinkOven": [["Temperature", "Line1.Oven.Temperature", "Double", (ms) => r(182 + 2.5 * Math.sin((ms - t0) / 70000) + rnd(-0.3, 0.3), 2)],
      ["Setpoint", "Line1.Oven.Setpoint", "Double", () => 185.0]],
    "Line1/Energy": [["ActivePower", "Line1.Energy.ActivePower", "Double", (ms) => lineRunning(ms) ? r(96 + 6 * Math.sin((ms - t0) / 40000) + rnd(-1, 1), 2) : 18.5],
      ["TotalEnergy", "Line1.Energy.TotalEnergy", "Double", (ms) => r(412903.6 + (ms - t0) / 1000 * 0.026, 2)]],
  };
  const UA_NODES = Object.fromEntries(Object.values(UA_TREE).flat().map(([name, ident, type, fn]) => [ident, {name, type, fn}]));
  // ---- machine hall OPC UA server with companion-specification machines (as run_demo.py and tools/simulators/opcua_machines.py)
  const HALL = {url: "opc.tcp://127.0.0.1:48420/hall", ns: "urn:opcare:sim:machines"};
  const ht = (ms) => (ms - t0) / 1000, cyc = (ms) => Math.floor(ht(ms) / 2);
  const HALL_MACHINES = {
    "IMM-07": {type: "IMM_MES_InterfaceType", std: "IMM_MES_InterfaceType", profiles: ["euromap77", "machinery"], vars: {
      "MachineInformation/Manufacturer": ["String", () => "Opcare Plastics"], "MachineInformation/Model": ["String", () => "OPI-250"],
      "MachineInformation/SerialNumber": ["String", () => "IMM-07-2026-0042"], "MachineStatus/MachineMode": ["Int32", () => 2],
      "MachineMESStatus/ProductionControl/ProductionStatus": ["Int32", () => 1], "Jobs/ActiveJob/JobName": ["String", () => "JOB-4711"],
      "Jobs/ActiveJob/ProductName": ["String", () => "Cap 28mm blue"], "Jobs/ActiveJob/NominalParts": ["Int32", () => 20000],
      "Jobs/ActiveJobValues/JobStatus": ["Int32", () => 2], "Jobs/ActiveJobValues/JobCycleCounter": ["Int32", cyc],
      "Jobs/ActiveJobValues/JobPartsCounter": ["Int32", (ms) => cyc(ms) * 4], "Jobs/ActiveJobValues/JobGoodPartsCounter": ["Int32", (ms) => cyc(ms) * 4 - Math.floor(cyc(ms) / 25)],
      "Jobs/ActiveJobValues/JobBadPartsCounter": ["Int32", (ms) => Math.floor(cyc(ms) / 25)], "Jobs/ActiveJobValues/LastCycleTime": ["Double", (ms) => r(12.4 + 0.3 * Math.sin(ht(ms)), 2)]}},
    "DMU-50": {type: "DMU50Type", std: "MachineToolType", profiles: ["machine_tool", "machinery"], vars: {
      "Identification/Manufacturer": ["String", () => "Opcare Machine Tools"], "Identification/SerialNumber": ["String", () => "DMU50-118"], "Identification/Model": ["String", () => "DMU 50"],
      "Monitoring/MachineTool/OperationMode": ["Int32", () => 2], "Monitoring/MachineTool/PowerOnDuration": ["Int32", (ms) => 17520 + Math.floor(ht(ms))],
      "Monitoring/MachineTool/FeedOverride": ["Double", () => 100.0], "Monitoring/Stacklight/StacklightMode": ["Int32", () => 0],
      "Production/ActiveProgram/Name": ["String", () => "O4711-HOUSING"], "Production/ActiveProgram/NumberInList": ["Int32", () => 0],
      "Production/ActiveProgram/State/CurrentState": ["String", () => "Running"], "Production/Statistics/PartsProducedInLifetime": ["Int32", (ms) => 81234 + Math.floor(ht(ms) / 30)]}},
    "Filler-1": {type: "PackMLBaseObjectType", std: "PackMLBaseObjectType", profiles: ["packml", "machinery"], vars: {
      "Status/UnitModeCurrent": ["Int32", () => 1], "Status/CurMachSpeed": ["Double", (ms) => r(580 + 15 * Math.sin(ht(ms) / 3), 1)], "Status/MachSpeed": ["Double", () => 600.0],
      "Status/EquipmentBlocked": ["Boolean", () => false], "Status/EquipmentStarved": ["Boolean", () => false], "BaseStateMachine/CurrentState": ["String", () => "Execute"],
      "Admin/ProdProcessedCount": ["Int32", (ms) => Math.floor(ht(ms) * 10)], "Admin/ProdDefectiveCount": ["Int32", (ms) => Math.floor(ht(ms) / 7)], "Admin/MachDesignSpeed": ["Double", () => 720.0]}},
    "Labeller-3": {type: "WSMachineType", std: "WSMachineType", profiles: ["weihenstephan", "machinery"], vars: {
      "OperatingStates/WS_Cur_State": ["Int32", () => 128], "OperatingModes/WS_Cur_Mode": ["Int32", () => 2], "Programs/WS_Cur_Prog": ["Int32", () => 5],
      "Counters/WS_Tot_Bottles": ["Int32", (ms) => Math.floor(ht(ms) * 8)], "Counters/WS_Good_Bottles": ["Int32", (ms) => Math.floor(ht(ms) * 8) - Math.floor(ht(ms) / 9)],
      "MeasuredValues/WS_Label_Reel_Remaining": ["Double", (ms) => r(Math.max(0, 100 - ht(ms) / 6), 1)]}}};
  const HALL_PROFILES = [["machine_tool", "umati machine tools (OPC 40501)"], ["euromap77", "EUROMAP 77 / 83 injection moulding (OPC 40077 / 40083)"],
    ["packml", "PackML packaging machines (OPC 30050)"], ["weihenstephan", "Weihenstephan Standards (OPC 40600)"], ["machinery", "OPC UA Machinery (OPC 40001)"]];
  const hallVar = (nodeId) => { const m = String(nodeId || "").match(/^nsu=([^;]+);s=([^/]+)\/(.+)$/); return m && m[1] === HALL.ns ? HALL_MACHINES[m[2]]?.vars[m[3]] : null; };
  const isHall = (cfg) => String(cfg.connection?.endpoint_url || "").replace(/\/$/, "") === HALL.url;
  function hallBrowse(path) {
    const ms = now();
    if (!path || path === "i=85") return {items: [{path: "profiles:", name: "Machines by companion specification", kind: "folder", has_children: true},
      {path: "i=2253", name: "Server", kind: "object", has_children: true, info: {node_class: "Object"}},
      {path: `nsu=http://opcfoundation.org/UA/Machinery/;i=1001`, name: "Machines", kind: "folder", has_children: true, info: {node_class: "Object"}}]};
    if (path === "i=2253") return {items: [{path: "i=2255", name: "NamespaceArray", kind: "variable", has_children: false, address: {node_id: "i=2255"}, data_type: "string",
      info: {node_class: "Variable", data_type: "String", sample: JSON.stringify(["http://opcfoundation.org/UA/", HALL.ns])}}]};
    const of = (prof) => Object.entries(HALL_MACHINES).filter(([, m]) => m.profiles.includes(prof));
    if (path === "profiles:") return {items: HALL_PROFILES.map(([n, title]) => ({path: `profile:${n}`, name: `${title} — ${of(n).length} machine(s)`, kind: "folder", has_children: of(n).length > 0,
      info: {machines: of(n).map(([k]) => k).join(", ")}}))};
    if (path.endsWith(";i=1001")) return {items: Object.keys(HALL_MACHINES).map((k) => ({path: `nsu=${HALL.ns};s=${k}`, name: k, kind: "folder", has_children: true, info: {node_class: "Object"}}))};
    const [prof, machine] = path.startsWith("profile:") ? path.slice(8).split("|") : [null, path.match(/;s=(.+)$/)?.[1]];
    if (prof && !HALL_PROFILES.some(([n]) => n === prof)) return {error: {code: "ADDR_INVALID", message: `unknown profile '${prof}'`}};
    if (prof && !machine) return {items: of(prof).map(([k, m]) => ({path: `profile:${prof}|nsu=${HALL.ns};s=${k}`, name: k, kind: "folder", has_children: true,
      info: {type: m.type, standard_type: prof === "machinery" ? "Machine" : m.std, path: `Objects/Machines/${k}`, node_id: `nsu=${HALL.ns};s=${k}`}}))};
    const mname = String(machine).replace(/^.*;s=/, ""), m = HALL_MACHINES[mname];
    if (!m) return {items: []};
    return {items: Object.entries(m.vars).map(([vp, [type, fn]]) => ({path: `nsu=${HALL.ns};s=${mname}/${vp}`, name: vp, kind: "variable", has_children: false,
      address: {node_id: `nsu=${HALL.ns};s=${mname}/${vp}`}, data_type: UA_KIND[type], info: prof ? {profile: prof, key: true, sample: String(fn(ms))} : {node_class: "Variable", data_type: type, sample: String(fn(ms))}}))};
  }
  const UA_KIND = {Double: "float", Boolean: "bool", Int32: "int", String: "string"};
  function uaAccess(cfg) {
    const c = cfg.connection, sec = `${c.security_policy || "Basic256Sha256"}|${c.security_mode || "SignAndEncrypt"}`;
    if (isHall(cfg)) return sec !== "None|None" ? {error: {code: "TLS_FAILED", message: "the server offers no endpoint " + sec.replace("|", "/") + "; it offers None/None"}, endpoints: true}
      : (c.auth || "anonymous") !== "anonymous" ? {error: {code: "AUTH_FAILED", message: "ActivateSession: Bad_IdentityTokenInvalid (this demo server accepts anonymous sign-in only)"}} : {};
    if (String(c.endpoint_url || "").replace(/\/$/, "") !== UA.url) return {error: {code: "CONN_REFUSED", message: `cannot connect to ${c.endpoint_url} (in this demo the server is ${UA.url})`}};
    if (!UA.offered.includes(sec)) return {error: {code: "TLS_FAILED", message: `the server offers no endpoint ${sec.replace("|", "/")}; it offers ${UA.offered.map((x) => x.replace("|", "/")).join(", ")}`}, endpoints: true};
    if (!sec.startsWith("None") && !c.insecure_skip_verify && !(c.trusted_server_thumbprints || []).includes(UA.thumb))
      return {error: {code: "TLS_FAILED", message: `the server certificate (thumbprint ${UA.thumb}) is not trusted yet: compare the thumbprint with the one on the server, then trust it`}, endpoints: true, cert: true};
    if ((c.auth || "anonymous") !== "username") return {error: {code: "AUTH_FAILED", message: "ActivateSession: Bad_IdentityTokenInvalid (this demo server accepts user name sign-in only)"}};
    if (c.username !== UA.user || secrets.get(c.password_ref) !== UA.password) return {error: {code: "AUTH_FAILED", message: "ActivateSession: Bad_UserAccessDenied"}};
    return {};
  }
  const uaIdent = (nodeId) => { const m = String(nodeId || "").match(/^(?:nsu=([^;]+)|ns=(\d+));s=(.+)$/); return m && (m[1] === UA.ns || m[2] === "2") ? m[3] : null; };
  function uaValue(cfg, p, ms) {
    if (isHall(cfg)) { const hv = hallVar(p.address.node_id); if (!hv) return {v: null, q: 4, f: ["Bad_NodeIdUnknown"]};
      const raw = hv[1](ms); return p.data_type === "string" ? {v: String(raw), q: 192} : typeof raw === "string" ? {v: null, q: 4, f: ["TYPE_MISMATCH"]}
        : p.data_type === "bool" ? {v: Boolean(raw), q: 192} : {v: scale(p, Number(raw)), q: 192}; }
    const n = UA_NODES[uaIdent(p.address.node_id)];
    if (!n) return {v: null, q: 4, f: ["Bad_NodeIdUnknown"]};
    const raw = n.fn(ms), dt = p.data_type;
    if (dt === "string") return {v: String(raw), q: 192};
    if (typeof raw === "string") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "bool") return {v: Boolean(raw), q: 192};
    if (dt === "int" || dt === "enum") return Number.isInteger(Number(raw)) ? {v: Number(raw), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    return {v: scale(p, Number(raw)), q: 192};
  }
  function uaBrowse(path, cfg) {
    if (cfg && isHall(cfg)) return hallBrowse(path);
    const ms = now(), at = (path || "").match(/;s=(.+)$/)?.[1] || "";
    if (path === "profiles:") return {items: HALL_PROFILES.map(([n, title]) => ({path: `profile:${n}`, name: `${title} — 0 machine(s)`, kind: "folder", has_children: false, info: {machines: ""}}))};
    if (String(path).startsWith("profile:")) return {items: []};
    if (!path || path === "i=85") return {items: [{path: "profiles:", name: "Machines by companion specification", kind: "folder", has_children: true},
      {path: "i=2253", name: "Server", kind: "object", has_children: true, info: {node_class: "Object"}},
      {path: `nsu=${UA.ns};s=Line1`, name: "Line1", kind: "folder", has_children: true, info: {node_class: "Object"}}]};
    if (path === "i=2253") return {items: [{path: "i=2255", name: "NamespaceArray", kind: "variable", has_children: false, address: {node_id: "i=2255"}, data_type: "string",
      info: {node_class: "Variable", data_type: "String", sample: JSON.stringify(["http://opcfoundation.org/UA/", UA.ns])}}]};
    if (at === "Line1") return {items: Object.keys(UA_TREE).map((k) => ({path: `nsu=${UA.ns};s=${k}`, name: k.split("/")[1], kind: "folder", has_children: true, info: {node_class: "Object"}}))};
    return {items: (UA_TREE[at] || []).map(([name, ident, type, fn]) => ({path: `nsu=${UA.ns};s=${ident}`, name, kind: "variable", has_children: false,
      address: {node_id: `nsu=${UA.ns};s=${ident}`}, data_type: UA_KIND[type], info: {node_class: "Variable", data_type: type, sample: String(fn(ms))}}))};
  }
  function mqttCovered(cfg, topic) { return cfg.connection.subscriptions.some((x) => mqttTopicMatch(x.topic_filter, topic)); }
  function mqttValue(cfg, p, ms) {
    const a = p.address;
    if (a.format === "sparkplug_b") {
      if (a.group_id !== "solar" || a.edge_node_id !== "gw1" || !mqttCovered(cfg, `spBv1.0/solar/NDATA/gw1${a.device_id ? "/" + a.device_id : ""}`)) return null;
      if (a.device_id === "inv-3" && inv3Down(ms)) return {v: null, q: 24, f: ["DEATH"]};
      const sm = solarMetrics(ms), m = a.device_id ? sm.devs[a.device_id]?.[a.metric] : sm.node[a.metric];
      if (!m) return null;
      const v = coerce(m[1], p.data_type);
      return Number.isNaN(v) || v === undefined ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: typeof v === "number" ? scale(p, v) : v, q: 192};
    }
    const mm = METERS.find((m) => mqttTopicMatch(a.topic, `meters/${m}/telemetry`));
    if (!mm || !mqttCovered(cfg, `meters/${mm}/telemetry`)) return null;
    const doc = meterDoc(mm, ms);
    let raw;
    try { raw = a.format === "json" ? jsonPointer(doc, a.value_pointer || "") : JSON.stringify(doc); } catch (e) { return {v: null, q: 0, f: ["PARSE_ERROR"]}; }
    const v = coerce(raw, p.data_type);
    return v === undefined || Number.isNaN(v) ? {v: null, q: 0, f: ["PARSE_ERROR"]} : {v: typeof v === "number" ? scale(p, v) : v, q: 192};
  }
  function mqttListen(cfg) {
    const ms = now(), items = [];
    const filters = cfg.connection.subscriptions.map((x) => x.topic_filter);
    const covered = (t) => filters.some((f) => mqttTopicMatch(f, t));
    METERS.forEach((m) => {
      const topic = `meters/${m}/telemetry`;
      if (!covered(topic)) return;
      const doc = meterDoc(m, ms);
      items.push({path: topic, name: topic, kind: "object", has_children: true, info: {messages: 4, format: "json", retained: false, sample: JSON.stringify(doc)}});
      Object.entries(doc).forEach(([k, v]) => items.push({path: `${topic}|/${k}`, name: `/${k}`, kind: "variable", has_children: false,
        data_type: typeof v === "string" ? "string" : Number.isInteger(v) ? "int" : "float", address: {topic, format: "json", value_pointer: `/${k}`}, info: {sample: String(v)}}));
    });
    const sm = solarMetrics(ms);
    const sp = (dev, metrics) => {
      const key = `spBv1.0/solar/gw1${dev ? "/" + dev : ""}`;
      if (!covered(`spBv1.0/solar/NDATA/gw1${dev ? "/" + dev : ""}`)) return;
      items.push({path: key, name: key, kind: "object", has_children: true, info: {messages: 4, format: "sparkplug_b", retained: false,
        sample: `Sparkplug B solar / gw1${dev ? " / " + dev : ""}: ${Object.keys(metrics).length} metric(s)`}});
      Object.entries(metrics).sort().forEach(([name, [type, v]]) => items.push({path: `${key}|${name}`, name, kind: "variable", has_children: false,
        data_type: type === "Boolean" ? "bool" : type.startsWith("Int") ? "int" : "float",
        address: {format: "sparkplug_b", group_id: "solar", edge_node_id: "gw1", ...(dev ? {device_id: dev} : {}), metric: name}, info: {sample: String(v), type}}));
    };
    sp(null, sm.node);
    ["inv-1", "inv-2", "inv-3"].forEach((d) => { if (!(d === "inv-3" && inv3Down(ms))) sp(d, sm.devs[d]); });
    return {items};
  }

  // ---- SNMP agents
  const T = {INT: "INTEGER", STR: "OCTET STRING", OID: "OBJECT IDENTIFIER", TT: "TimeTicks", C32: "Counter32", C64: "Counter64", G32: "Gauge32"};
  function mib(kind, ms) {
    if (NTCIP_KINDS.includes(kind)) {
      const m = ntcipMib(kind, ms), name = {asc: "int-12", dms: "vms-7", ess: "rwis-3", tss: "det-21"}[kind];
      m["1.3.6.1.2.1.1.1.0"] = [T.STR, {asc: "Opcare ATC-2070 signal controller (NTCIP 1202)", dms: "Opcare VMS-3L message sign (NTCIP 1203)", ess: "Opcare ESS-400 road weather station (NTCIP 1204)", tss: "Opcare RD-4 radar detector (NTCIP 1209)"}[kind]];
      m["1.3.6.1.2.1.1.2.0"] = [T.OID, "1.3.6.1.4.1.1206.4.2"]; m["1.3.6.1.2.1.1.3.0"] = [T.TT, Math.floor((ms - t0) / 10) + 3456000];
      m["1.3.6.1.2.1.1.5.0"] = [T.STR, name]; m["1.3.6.1.2.1.1.6.0"] = [T.STR, "Main St corridor"];
      return m;
    }
    const t = (ms - t0) / 1000, m = {};
    const set = (oid, type, v) => { m[oid] = [type, v]; };
    const ports = kind === "switch" ? 8 : 1;
    set("1.3.6.1.2.1.1.1.0", T.STR, kind === "switch" ? "Opcare demo switch, 8 x 1 GbE" : "Opcare demo UPS 10 kVA");
    set("1.3.6.1.2.1.1.2.0", T.OID, "1.3.6.1.4.1.99999.1");
    set("1.3.6.1.2.1.1.3.0", T.TT, Math.floor(t * 100) + 8640000);
    set("1.3.6.1.2.1.1.5.0", T.STR, kind === "switch" ? "server-room-sw" : "ups-1");
    set("1.3.6.1.2.1.1.6.0", T.STR, "Server room");
    set("1.3.6.1.2.1.2.1.0", T.INT, ports);
    for (let i = 1; i <= ports; i++) {
      const rate = 125000 * ((i * 7) % 10 + 1), up = !(kind === "switch" && i === 4 && Math.floor(t / 45) % 2 === 1);
      set(`1.3.6.1.2.1.2.2.1.1.${i}`, T.INT, i);
      set(`1.3.6.1.2.1.2.2.1.2.${i}`, T.STR, `GigabitEthernet1/0/${i}`);
      set(`1.3.6.1.2.1.2.2.1.5.${i}`, T.G32, 1000000000);
      set(`1.3.6.1.2.1.2.2.1.7.${i}`, T.INT, 1);
      set(`1.3.6.1.2.1.2.2.1.8.${i}`, T.INT, up ? 1 : 2);
      set(`1.3.6.1.2.1.2.2.1.10.${i}`, T.C32, Math.floor(t * rate) % 4294967296);
      set(`1.3.6.1.2.1.2.2.1.14.${i}`, T.C32, Math.floor(t / (20 * i)));
      set(`1.3.6.1.2.1.2.2.1.16.${i}`, T.C32, Math.floor(t * rate * 0.6) % 4294967296);
      set(`1.3.6.1.2.1.31.1.1.1.1.${i}`, T.STR, `Gi1/0/${i}`);
      set(`1.3.6.1.2.1.31.1.1.1.6.${i}`, T.C64, Math.floor(t * rate));
      set(`1.3.6.1.2.1.31.1.1.1.10.${i}`, T.C64, Math.floor(t * rate * 0.6));
      set(`1.3.6.1.2.1.31.1.1.1.15.${i}`, T.G32, 1000);
    }
    if (kind === "ups") {
      set("1.3.6.1.2.1.33.1.1.1.0", T.STR, "Opcare Demo UPS");
      set("1.3.6.1.2.1.33.1.2.1.0", T.INT, 2);
      set("1.3.6.1.2.1.33.1.2.3.0", T.INT, 42);
      set("1.3.6.1.2.1.33.1.2.4.0", T.INT, 100 - Math.floor(t / 60) % 5);
      set("1.3.6.1.2.1.33.1.2.7.0", T.INT, 24 + Math.floor(t / 30) % 3);
      set("1.3.6.1.2.1.33.1.3.3.1.3.1", T.INT, 230);
      set("1.3.6.1.2.1.33.1.4.1.0", T.INT, 3);
      set("1.3.6.1.2.1.33.1.4.4.1.5.1", T.INT, 35 + Math.round(5 * Math.abs(((t / 20) % 2) - 1)));
    }
    return m;
  }
  const oidKey = (o) => o.split(".").map((x) => x.padStart(10, "0")).join(".");
  const NAMES = {"1.3.6.1.2.1.1.1": "sysDescr", "1.3.6.1.2.1.1.2": "sysObjectID", "1.3.6.1.2.1.1.3": "sysUpTime", "1.3.6.1.2.1.1.5": "sysName",
    "1.3.6.1.2.1.1.6": "sysLocation", "1.3.6.1.2.1.2.1": "ifNumber", "1.3.6.1.2.1.2.2.1.1": "ifIndex", "1.3.6.1.2.1.2.2.1.2": "ifDescr",
    "1.3.6.1.2.1.2.2.1.5": "ifSpeed", "1.3.6.1.2.1.2.2.1.7": "ifAdminStatus", "1.3.6.1.2.1.2.2.1.8": "ifOperStatus", "1.3.6.1.2.1.2.2.1.10": "ifInOctets",
    "1.3.6.1.2.1.2.2.1.14": "ifInErrors", "1.3.6.1.2.1.2.2.1.16": "ifOutOctets", "1.3.6.1.2.1.31.1.1.1.1": "ifName", "1.3.6.1.2.1.31.1.1.1.6": "ifHCInOctets",
    "1.3.6.1.2.1.31.1.1.1.10": "ifHCOutOctets", "1.3.6.1.2.1.31.1.1.1.15": "ifHighSpeed", "1.3.6.1.2.1.33.1.1.1": "upsIdentManufacturer",
    "1.3.6.1.2.1.33.1.2.1": "upsBatteryStatus", "1.3.6.1.2.1.33.1.2.3": "upsEstimatedMinutesRemaining", "1.3.6.1.2.1.33.1.2.4": "upsEstimatedChargeRemaining",
    "1.3.6.1.2.1.33.1.2.7": "upsBatteryTemperature", "1.3.6.1.2.1.33.1.3.3.1.3": "upsInputVoltage", "1.3.6.1.2.1.33.1.4.1": "upsOutputSource",
    "1.3.6.1.2.1.33.1.4.4.1.5": "upsOutputPercentLoad"};
  function nameOf(oid) {
    const parts = oid.split(".");
    for (let n = parts.length; n > 5; n--) { const b = parts.slice(0, n).join("."); if (NAMES[b]) return NAMES[b] + (n < parts.length ? "." + parts.slice(n).join(".") : ""); }
    return oid;
  }
  // ---- NTCIP field devices on the corridor (as tools/simulators/ntcip_devices.py): names, units and codes from window.__NTCIP__
  const NT = window.__NTCIP__ || {};
  const NTDEV = "1.3.6.1.4.1.1206.4.2";
  const NTKEYS = Object.keys(NT).sort((a, b) => b.split(".").length - a.split(".").length || b.localeCompare(a));
  function ntLookup(oid) {
    if (!String(oid).startsWith(NTDEV + ".")) return null;
    const rel = oid.slice(NTDEV.length + 1);
    for (const k of NTKEYS) if (rel === k || rel.startsWith(k + ".")) return {o: NT[k], inst: rel.slice(k.length + 1)};
    return null;
  }
  const ntMissing = (o, v) => Array.isArray(o[4]) ? o[4].includes(v) : Boolean(o[4]) && v >= o[4].lo && v <= o[4].hi;
  const NT_PROFILES = {ntcip1202: ["Traffic signal controller (NTCIP 1202)", "1"], ntcip1203: ["Dynamic message sign (NTCIP 1203)", "3"],
    ntcip1204: ["Environmental sensor station / road weather (NTCIP 1204)", "5"], ntcip1209: ["Transportation sensor system / detector (NTCIP 1209)", "4"],
    ntcip1201: ["Global objects (NTCIP 1201: modules, time, events)", "6"]};
  const NT_BITS = {unitAlarmStatus1: ["cycleFault", "coordFault", "coordFail", "cycleFail", "mmuFlash", "localFlash", "localFree", "coordActive"],
    shortAlarmStatus: ["preempt", "tfFlash", "localCycleZero", "localOverride", "coordinationAlarm", "detectorFault", "nonCriticalAlarm", "criticalAlarm"],
    shortErrorStatus: ["other", "communications", "power", "attachedDevice", "lamp", "pixel", "photocell", "message", "controller", "temperatureWarning"]};
  const NT_GROUPS = {phaseStatusGroup: "phase", channelStatusGroup: "channel", overlapStatusGroup: "overlap", vehicleDetectorStatusGroup: "detector"};
  const NT_MULTI = "[jl3]ACCIDENT AHEAD[nl]LEFT LANE CLOSED[np][jl3]USE EXIT 14[nl]EXPECT DELAYS";
  const multiText = (m) => m.replace(/\[\[/g, "\u0000").replace(/\]\]/g, "\u0001").replace(/\[(np)[0-9]*\]/gi, " || ").replace(/\[(nl)[0-9]*\]/gi, " / ").replace(/\[[^\]]*\]/g, "")
    .replace(/\u0000/g, "[").replace(/\u0001/g, "]").replace(/\s+/g, " ").replace(/^[\s/|]+|[\s/|]+$/g, "");
  function ntPhases(t) {          // dual ring: (1+5 8 s) (2+6 25 s) (3+7 8 s) (4+8 20 s), 4 s yellow, 2 s red
    const cyc = [[1, 5, 8], [2, 6, 25], [3, 7, 8], [4, 8, 20]], len = cyc.reduce((s, c) => s + c[2] + 6, 0), x = ((t % len) + len) % len;
    let at = 0, st = {};
    for (let i = 0; i < cyc.length; i++) {
      const [a, b, g] = cyc[i];
      if (x < at + g + 6) { const c = x < at + g ? "green" : x < at + g + 4 ? "yellow" : "red"; st = {[a]: c, [b]: c, next: cyc[(i + 1) % 4], sec: Math.floor(x)}; break; }
      at += g + 6;
    }
    const mask = (col) => [1, 2, 3, 4, 5, 6, 7, 8].reduce((m, p) => m | ((st[p] || "red") === col ? 1 << (p - 1) : 0), 0);
    return {red: mask("red"), yellow: mask("yellow"), green: mask("green"), next: (1 << (st.next[0] - 1)) | (1 << (st.next[1] - 1)), sec: st.sec};
  }
  function ntcipMib(kind, ms) {
    const t = (ms - t0) / 1000, m = {}, set = (rel, type, v) => { m[`${NTDEV}.${rel}`] = [type, v]; };
    const glob = (make, model, ver) => { set("6.1.2.0", T.INT, 2); [[1, model, 2], [2, model + " firmware", 3]].forEach(([row, md, ty]) => {
      set(`6.1.3.1.1.${row}`, T.INT, row); set(`6.1.3.1.3.${row}`, T.STR, make); set(`6.1.3.1.4.${row}`, T.STR, md); set(`6.1.3.1.5.${row}`, T.STR, row === 1 ? ver : "4.2.1"); set(`6.1.3.1.6.${row}`, T.INT, ty); });
      set("6.3.1.0", T.C32, Math.floor(ms / 1000)); set("6.3.6.0", T.C32, Math.floor(ms / 1000) + 7200); };
    if (kind === "asc") {
      glob("Opcare Traffic", "ATC-2070 sim", "1202v03");
      const ph = ntPhases(t);
      set("1.1.1.0", T.INT, 8); set("1.1.3.0", T.INT, 1);
      for (let p = 1; p <= 8; p++) { set(`1.1.2.1.1.${p}`, T.INT, p); set(`1.1.2.1.4.${p}`, T.INT, 5); set(`1.1.2.1.6.${p}`, T.INT, [8, 25, 8, 20][(p - 1) % 4]); set(`1.1.2.1.8.${p}`, T.INT, 40); set(`1.1.2.1.9.${p}`, T.INT, 20); }
      set("1.1.4.1.1.1", T.INT, 1); set("1.1.4.1.2.1", T.INT, ph.red); set("1.1.4.1.3.1", T.INT, ph.yellow); set("1.1.4.1.4.1", T.INT, ph.green);
      set("1.1.4.1.7.1", T.INT, ph.green & 0b10101010); set("1.1.4.1.8.1", T.INT, Math.floor(t) % 3 ? 0b00110000 : 0); set("1.1.4.1.10.1", T.INT, ph.green | ph.yellow); set("1.1.4.1.11.1", T.INT, ph.next);
      set("1.2.1.0", T.INT, 4); set("1.2.3.0", T.INT, 1); set("1.2.4.1.1.1", T.INT, 1); set("1.2.4.1.2.1", T.INT, ph.green & 0x0F); set("1.2.4.1.3.1", T.INT, 0b1000);
      set("1.2.5.1.0", T.INT, Math.floor(t / 60) % 256); set("1.2.5.2.0", T.INT, 60); set("1.2.5.3.0", T.INT, 4);
      for (let d = 1; d <= 4; d++) { set(`1.2.5.4.1.1.${d}`, T.INT, 10 + 3 * d + Math.trunc(4 * Math.sin(t / 30 + d))); set(`1.2.5.4.1.2.${d}`, T.INT, d === 4 ? 211 : 30 + 4 * d); }
      set("1.3.5.0", T.INT, 2); set("1.3.6.0", T.INT, 2); set("1.3.7.0", T.INT, 0); set("1.3.8.0", T.INT, 0b10000000); set("1.3.9.0", T.INT, 0b00100000);
      set("1.4.10.0", T.INT, 3); set("1.4.11.0", T.INT, 2); set("1.4.12.0", T.INT, ph.sec); set("1.4.13.0", T.INT, ph.sec);
      set("1.6.1.0", T.INT, 2); [1, 2].forEach((n) => { set(`1.6.2.1.1.${n}`, T.INT, n); set(`1.6.2.1.16.${n}`, T.INT, 2); });
      set("1.7.1.0", T.INT, 2); set("1.8.1.0", T.INT, 8); set("1.8.3.0", T.INT, 1); set("1.8.4.1.1.1", T.INT, 1);
      set("1.8.4.1.2.1", T.INT, ph.red); set("1.8.4.1.3.1", T.INT, ph.yellow); set("1.8.4.1.4.1", T.INT, ph.green);
    } else if (kind === "dms") {
      glob("Opcare Signs", "VMS-3L full matrix", "1203v03");
      set("3.1.2.0", T.INT, 6); set("3.1.3.0", T.INT, 1800); set("3.1.4.0", T.INT, 7200); set("3.5.2.0", T.INT, 12);
      [[3, 7], [5, 1]].forEach(([mem, num]) => { set(`3.5.8.1.1.${mem}.${num}`, T.INT, mem); set(`3.5.8.1.3.${mem}.${num}`, T.STR, NT_MULTI); set(`3.5.8.1.9.${mem}.${num}`, T.INT, 4); });
      set("3.6.5.0", T.STR, "\u0003\u0000\u0007\u005a\u003c"); set("3.6.7.0", T.INT, 8); set("3.7.4.0", T.INT, 16); set("3.7.5.0", T.INT, 12 + Math.floor(t / 120) % 4);
      set("3.9.6.0", T.INT, 0); set("3.9.7.1.0", T.INT, 16); set("3.9.7.36.1.3.1", T.INT, 31 + Math.trunc(3 * Math.sin(t / 90)));
    } else if (kind === "ess") {
      glob("Opcare RWIS", "ESS-400", "1204v04");
      set("5.2.1.1.0", T.INT, 2); set("5.2.2.1.0", T.INT, 30044420); set("5.2.2.2.0", T.INT, 31235712); set("5.2.15.1.0", T.INT, 0); set("5.2.15.2.0", T.INT, 96);
      set("5.1.7.4.0", T.INT, 10132 + Math.trunc(20 * Math.sin(t / 600))); set("5.1.11.1.0", T.INT, (300 + Math.trunc(20 * Math.sin(t / 50))) % 360);
      set("5.1.11.2.0", T.INT, 42 + Math.trunc(10 * Math.sin(t / 40))); set("5.1.11.41.0", T.INT, 85 + Math.trunc(15 * Math.sin(t / 33)));
      set("5.2.5.1.0", T.INT, 2); [[1, 38], [2, 41]].forEach(([i, b]) => { set(`5.2.5.2.1.1.${i}`, T.INT, i); set(`5.2.5.2.1.3.${i}`, T.INT, b + Math.trunc(25 * Math.sin(t / 300))); });
      set("5.2.5.4.0", T.INT, 12 + Math.trunc(5 * Math.sin(t / 300))); set("5.1.13.3.0", T.INT, 78 + Math.trunc(8 * Math.sin(t / 200)));
      set("5.2.6.5.0", T.INT, 2); set("5.2.6.6.0", T.INT, 3); set("5.1.13.19.0", T.INT, 0); set("5.2.8.1.0", T.INT, 25000 + Math.trunc(9000 * Math.sin(t / 120)));
      set("5.2.9.1.0", T.INT, 2);
      [1, 2].forEach((i) => { set(`5.2.9.2.1.1.${i}`, T.INT, i); set(`5.2.9.2.1.7.${i}`, T.INT, i === 1 && Math.sin(t / 300) < -0.3 ? 12 : 3);
        set(`5.2.9.2.1.8.${i}`, T.INT, i === 1 ? 20 + Math.trunc(40 * Math.sin(t / 300)) : 1001); set(`5.2.9.2.1.13.${i}`, T.INT, -25); set(`5.2.9.2.1.14.${i}`, T.INT, 2); });
      set("5.2.12.9.0", T.INT, 35 + Math.trunc(10 * Math.sin(t / 100)));
    } else {
      glob("Opcare Detection", "RD-4 radar", "1209v02");
      set("4.1.2.0", T.INT, 2); set("4.1.4.0", T.INT, 4); set("4.1.7.0", T.INT, 1);
      for (let z = 1; z <= 4; z++) {
        const ok = z < 4;
        set(`4.1.5.1.1.${z}`, T.INT, z); set(`4.1.5.1.14.${z}`, T.INT, ok ? 2 : 4); set(`4.3.1.1.1.${z}`, T.C32, Math.floor(t / 30) * 30);
        set(`4.3.1.1.2.${z}`, T.INT, ok ? 18 + 2 * z + Math.trunc(5 * Math.sin(t / 60 + z)) : 65535); set(`4.3.1.1.3.${z}`, T.INT, ok ? 80 + 15 * z : 65535);
        set(`4.3.1.1.4.${z}`, T.INT, ok ? 850 + 40 * z + Math.trunc(60 * Math.sin(t / 45)) : 65535); set(`4.3.1.1.5.${z}`, T.INT, ok ? 2 : 4);
      }
    }
    return m;
  }
  function ntGroupMember(name, inst, bit) {
    for (const [pre, what] of Object.entries(NT_GROUPS)) {
      if (name.startsWith(pre) && /^\d+$/.test(inst)) {
        let st = name.slice(pre.length).replace(/(?!^)([A-Z])/g, " $1").toLowerCase().replace(/^phase /, "");
        if (st.endsWith("s")) st = st.slice(0, -1);
        return `${what} ${(Number(inst) - 1) * 8 + bit + 1} ${st}`;
      }
    }
    return null;
  }
  function ntBrowse(dev, sub, m) {
    if (!sub) return {items: Object.entries(NT_PROFILES).map(([k, [title, arc]]) => { const ok = Object.keys(m).some((o) => o.startsWith(`${NTDEV}.${arc}.`));
      return {path: `${dev}/ntcip:${k}`, name: title + (ok ? "" : " — not on this device"), kind: "folder", has_children: ok, info: {root: `${NTDEV}.${arc}`, supported: ok}}; })};
    if (!NT_PROFILES[sub]) return {error: {code: "ADDR_INVALID", message: `unknown NTCIP profile '${sub}'`}};
    const arc = NT_PROFILES[sub][1], items = [];
    Object.keys(m).filter((o) => o.startsWith(`${NTDEV}.${arc}.`)).sort((a, b) => oidKey(a).localeCompare(oidKey(b))).forEach((oid) => {
      const hit = ntLookup(oid);
      if (!hit) return;
      const [name, , unit, scale, , en] = hit.o, [type, raw] = m[oid], numeric = typeof raw === "number";
      const full = name + (hit.inst ? `.${hit.inst}` : ""), addr = {device: dev, oid}, info = {type, profile: hit.o[1], ...(unit ? {unit} : {}), ...(scale !== 1 ? {scale} : {})};
      let dt = "string", sample;
      if (name === "dmsMessageMultiString") { addr.transform = "multi"; sample = multiText(String(raw)); }
      else if (name === "dmsMsgTableSource") { addr.transform = "message_id"; sample = "changeable 7"; }
      else if (numeric && ntMissing(hit.o, raw)) { dt = scale !== 1 ? "float" : "int"; sample = "missing / error"; }
      else if (numeric && en) { sample = en[raw] || String(raw); }
      else if (numeric) { dt = scale !== 1 ? "float" : "int"; sample = String(Math.round(raw * scale * 1e6) / 1e6); }
      else sample = String(raw);
      const bits = NT_BITS[name];
      if (bits && numeric) info.bits = bits.map((b, i) => (raw >> i) & 1 ? `${i} ${b}` : null).filter(Boolean).join(", ") || "none set";
      items.push({path: `${dev}/${oid}`, name: full + (unit ? ` (${unit})` : ""), kind: "variable", has_children: false, data_type: dt, address: addr, info: {...info, sample}});
      if (numeric) {
        for (let b = 0; b < 8; b++) { const lbl = ntGroupMember(name, hit.inst, b); if (lbl) items.push({path: `${dev}/${oid}#${b}`, name: lbl, kind: "variable", has_children: false, data_type: "bool", address: {device: dev, oid, bit: b}, info: {profile: hit.o[1], of: full, sample: (raw >> b) & 1 ? "true" : "false"}}); }
        (bits || []).forEach((b, i) => items.push({path: `${dev}/${oid}#${i}`, name: `${full}: ${b}`, kind: "variable", has_children: false, data_type: "bool", address: {device: dev, oid, bit: i}, info: {profile: hit.o[1], of: full, sample: (raw >> i) & 1 ? "true" : "false"}}));
      }
    });
    return {items};
  }
  function snmpAccess(cfg, dev) {
    const conn = cfg.connection, port = Number(dev.port || conn.port || 161), kind = AGENTS[port];
    if (String(dev.host).trim() !== "127.0.0.1" || !kind) return {error: {code: "CONN_TIMEOUT", message: `no response from ${dev.host}:${port} (in this demo the switch answers on 127.0.0.1:161, the UPS on 127.0.0.1:1161 and the corridor's NTCIP devices on 127.0.0.1:16100-16103)`}};
    if (conn.version === "3") {
      const v3 = conn.v3 || {};
      if (v3.username !== SNMP_V3.username) return {error: {code: "AUTH_FAILED", message: "SNMPv3: usmStatsUnknownUserNames"}};
      if (v3.security_level !== "noAuthNoPriv" && secrets.get(v3.auth_password_ref) !== SNMP_V3.auth_password) return {error: {code: "AUTH_FAILED", message: "SNMPv3: usmStatsWrongDigests"}};
      if (v3.security_level === "authPriv" && secrets.get(v3.priv_password_ref) !== SNMP_V3.priv_password) return {error: {code: "AUTH_FAILED", message: "SNMPv3: usmStatsDecryptionErrors"}};
      if (v3.security_level !== "authPriv") return {error: {code: "AUTH_FAILED", message: "SNMPv3: usmStatsUnsupportedSecLevels"}};
    } else if (secrets.get(conn.community_ref) !== "public") {
      return {error: {code: "CONN_TIMEOUT", message: `no response from ${dev.host}:${port} — check the community (agents ignore a wrong one)`}};
    }
    return {kind};
  }
  function snmpConvert(p, entry, s, ms) {
    if (!entry) return {v: null, q: 4, f: ["noSuchInstance"]};
    const [type, val] = entry, dt = p.data_type, nt = ntLookup(String(p.address.oid).replace(/^\./, ""));
    if (p.address.transform === "multi" || p.address.transform === "message_id") {
      if (type !== T.STR) return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
      return {v: p.address.transform === "multi" ? multiText(val) : `${{1: "other", 2: "permanent", 3: "changeable", 4: "volatile", 5: "currentBuffer", 6: "schedule", 7: "blank"}[val.charCodeAt(0)] || val.charCodeAt(0)} ${val.charCodeAt(1) * 256 + val.charCodeAt(2)}`, q: 192};
    }
    if (nt && typeof val === "number" && ntMissing(nt.o, val)) return {v: null, q: 0, f: ["NOT_AVAILABLE"]};
    if (p.address.bit !== undefined) return typeof val === "number" ? {v: dt === "bool" ? Boolean((val >> p.address.bit) & 1) : (val >> p.address.bit) & 1, q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (nt && nt.o[5] && dt === "string" && typeof val === "number") return {v: nt.o[5][val] || String(val), q: 192};
    if (p.address.transform === "rate") {
      if (![T.C32, T.C64, T.G32, T.INT, T.TT].includes(type)) return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
      const prev = s && s.rates[p.tag_id];
      if (s) s.rates[p.tag_id] = {v: val, t: ms};
      if (!prev || ms <= prev.t) return null;
      let d = val - prev.v; if (d < 0) d += type === T.C32 ? 4294967296 : NaN;
      if (!Number.isFinite(d)) return null;
      return {v: scale(p, d / ((ms - prev.t) / 1000)), q: 192};
    }
    if (type === T.STR || type === T.OID) {
      if (dt === "string") return {v: val, q: 192};
      const n = Number(val);
      return dt !== "bool" && Number.isFinite(n) && String(val).trim() !== "" ? {v: scale(p, n), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    }
    if (dt === "bool") return {v: val === 1, q: 192};
    if (dt === "string") return {v: String(val), q: 192};
    return {v: scale(p, val), q: 192};
  }
  const devOfPoint = (cfg, p) => OG_TYPES.includes(cfg.type) ? ogDevOf(cfg, p) : IOT_TYPES.includes(cfg.type) ? iotDevOf(cfg, p) : cfg.type === "knx" ? "bus" : PLC_TYPES.includes(cfg.type) || AREA_TYPES.includes(cfg.type) ? p.address.device : cfg.type === "lon" ? p.address.device : MED_TYPES.includes(cfg.type) ? medDevOf(cfg, p) : cfg.type === "mqtt" ? "broker" : cfg.type === "opcua" ? "server" : cfg.type === "dnp3" ? "outstation" : cfg.type === "iec61850" ? "ied" : cfg.type === "iec104" ? "station" : cfg.type === "camera" ? "camera" : RECORD_TYPES.includes(cfg.type) ? recordDevice[cfg.type] : p.address.device;
  const devicesOf = (cfg) => OG_TYPES.includes(cfg.type) ? ogDevices(cfg) : IOT_TYPES.includes(cfg.type) ? iotDevices(cfg) : cfg.type === "knx" ? [{id: "bus"}] : PLC_TYPES.includes(cfg.type) || AREA_TYPES.includes(cfg.type) ? cfg.connection.devices : cfg.type === "lon" ? cfg.connection.devices : MED_TYPES.includes(cfg.type) ? medDevices(cfg) : cfg.type === "udp" ? cfg.connection.senders : cfg.type === "mqtt" ? [{id: "broker"}] : cfg.type === "opcua" ? [{id: "server"}] : cfg.type === "dnp3" ? [{id: "outstation"}] : cfg.type === "iec61850" ? [{id: "ied"}] : cfg.type === "iec104" ? [{id: "station"}] : cfg.type === "camera" ? [{id: "camera"}] : RECORD_TYPES.includes(cfg.type) ? [{id: recordDevice[cfg.type]}] : cfg.connection.devices;
  function walk(cfg, path, maxItems) {
    const [devId, rest = "1.3.6.1.2.1"] = String(path || "").split(/\/(.*)/s);
    const dev = cfg.connection.devices.find((d) => d.id === (devId || cfg.connection.devices[0].id));
    if (!dev) return {error: {code: "ADDR_INVALID", message: `unknown device '${devId}'`}};
    const acc = snmpAccess(cfg, dev);
    if (acc.error) return {error: acc.error};
    if (rest.startsWith("ntcip:")) { const b = ntBrowse(dev.id, rest.slice(6), mib(acc.kind, now())); return b.error ? b : {result: b}; }
    const [root, after] = rest.split(">");
    const m = mib(acc.kind, now());
    const keys = Object.keys(m).filter((o) => (o + ".").startsWith(root.replace(/\.$/, "") + ".")).sort((a, b) => oidKey(a).localeCompare(oidKey(b)));
    const start = after ? keys.findIndex((o) => oidKey(o) > oidKey(after)) : 0;
    const page = start < 0 ? [] : keys.slice(start, start + maxItems);
    const items = page.map((o) => ({path: `${dev.id}/${o}`, name: nameOf(o), kind: "variable", has_children: false,
      data_type: [T.STR, T.OID].includes(m[o][0]) ? "string" : "int", address: {device: dev.id, oid: o}, info: {type: m[o][0], sample: String(m[o][1]).slice(0, 120)}}));
    if (NTCIP_KINDS.includes(acc.kind) && !after && rest === "1.3.6.1.2.1") items.unshift({path: `${dev.id}/ntcip:`, name: "NTCIP objects (named, with units)", kind: "folder", has_children: true});
    const result = {items};
    if (start >= 0 && start + maxItems < keys.length) result.next_path = `${dev.id}/${root}>${page[page.length - 1]}`;
    return {result};
  }
  function listen(cfg, depth) {
    const f = stationFrame(now()), conn = cfg.connection;
    if (Number(conn.bind_port) !== STATION.port) return {items: []};
    const sender = conn.senders.find((x) => ipMatch(x.host, STATION.host));
    const dev = sender ? sender.id : "?";
    const items = [{path: STATION.host, name: STATION.host + (sender ? "" : " (not a configured sender)"), kind: "object", has_children: true,
      info: {device: sender ? sender.id : null, datagrams: 3 + Math.floor((now() - t0) / 1000) % 40, format: "json, nmea, syslog", sample: f.lines[2]}}];
    if (depth < 2) return {items};
    const v = (name, sample, address, data_type) => items.push({path: `${STATION.host}/${name}`, name, kind: "variable", has_children: false, data_type,
      address: {device: dev, ...address}, info: {sample: String(sample).slice(0, 80)}});
    const leaves = (o, ptr) => Object.entries(o).forEach(([k, x]) => (x && typeof x === "object") ? leaves(x, `${ptr}/${k}`) : v(`${ptr}/${k}`, x, {format: "json", value_pointer: `${ptr}/${k}`},
      typeof x === "string" ? "string" : Number.isInteger(x) ? "int" : "float"));
    leaves(f.doc, "");
    f.lines.map(parseNmea).filter(Boolean).forEach(([sent, fields]) => fields.slice(0, 30).forEach((x, i) => x !== "" &&
      v(`${sent}.${i + 1}`, x, {format: "nmea", sentence: sent, field: i + 1}, Number.isFinite(Number(x)) ? "float" : "string")));
    const sl = parseSyslog(f.syslog);
    ["severity", "facility", "message", "app_name", "hostname"].forEach((k) => v(k, sl[k], {format: "syslog", field: k}, k === "severity" || k === "facility" ? "int" : "string"));
    return {items};
  }
  // ---- record sources (as run_demo.py): plant historian on SQL Server, tank farm portal (REST), lab and logger exports
  const REC = {
    sql: {engine: "sqlserver", host: "127.0.0.1", port: 1433, database: "PlantHistory", user: "opcare_reader", password: "Reader@2026"},
    rest: {base: "http://127.0.0.1:18088", key: "opcare-demo-key"},
    files: {root: "/srv/exports", sftp: {host: "127.0.0.1", port: 2222, user: "opcare", password: "Sftp@2026", root: "/exports",
      fingerprint: "SHA256:Zr0pW9cKq2m8nB1xT5vY7dE3fH6jL4aS0uG2iO9pQwM"},
      s3: {endpoint: "https://minio.plant.local:9000", bucket: "plant-exports", region: "eu-central-1", key: "OPCAREKEY", secret: "opcare-secret"}},
  };
  const recT = (ms) => (ms - t0) / 1000;
  const cairo = (ms) => { const d = new Date(ms + 2 * 3600e3), p = (n) => String(n).padStart(2, "0");      // the LIMS writes Cairo time (UTC+2)
    return `${p(d.getUTCDate())}.${p(d.getUTCMonth() + 1)}.${d.getUTCFullYear()} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())}`; };
  const comma = (x, d = 2) => x.toFixed(d).replace(".", ",");
  // the portal's documents
  function plantDoc(ms) {
    const k = recT(ms), running = Math.floor(k / 240) % 2 === 0, stamp = iso(Math.floor(ms / 5000) * 5000);
    return {site: "Cairo plant", tanks: [{id: "T1", level_m: r(3.2 + 0.6 * Math.sin(k / 120), 3), temp_c: r(21.5 + Math.sin(k / 300), 2), updated: stamp},
      {id: "T2", level_m: r(1.8 + 0.4 * Math.cos(k / 150), 3), temp_c: 22.0, updated: stamp}],
      pumps: {P101: {running: true, speed_rpm: 1480}, P102: {running, speed_rpm: running ? 1450 : 0}},
      meter: {energy_kwh: r(125034.5 + k * 0.012, 2), power_kw: r(42 + 6 * Math.sin(k / 60), 2), ts: Math.floor(ms / 5000) * 5000}, note: null};
  }
  const portalTags = (ms) => { const k = recT(ms), stamp = iso(Math.floor(ms / 5000) * 5000);
    return [{tag: "FIC101.PV", value: comma(42.5 + 3 * Math.sin(k / 90)), quality: "good", ts: stamp}, {tag: "TIC102.PV", value: comma(81.25 + Math.sin(k / 200)), quality: "good", ts: stamp},
      {tag: "PIC103.PV", value: comma(6.1 + 0.2 * Math.cos(k / 70)), quality: Math.floor(k / 300) % 3 === 2 ? "bad" : "good", ts: stamp}]; };
  const portalAlarms = (ms) => { const n = 1 + Math.floor(recT(ms) / 180);
    return Array.from({length: Math.min(n, 20)}, (_, i) => ({id: n - i, ts: iso(t0 + (n - i - 1) * 180e3), tag: i % 2 ? "PIC103" : "TIC102", text: i % 2 ? "Low pressure" : "High temperature", priority: 2 + (i % 2)})).reverse(); };
  // the historian's tables
  const SQL_TABLES = {
    "dbo.TankFarm": [["UpdatedAt", "datetime2"], ["T101_Level", "float"], ["T102_Level", "float"], ["T101_Temp", "decimal"], ["Pump1_Running", "bit"], ["Note", "nvarchar"]],
    "dbo.LiveValues": [["TagName", "nvarchar"], ["Value", "float"], ["Quality", "int"], ["SampleTime", "datetime2"]],
    "dbo.AlarmLog": [["EventTime", "datetime2"], ["TagName", "nvarchar"], ["Value", "float"], ["Message", "nvarchar"]],
    "lims.Results": [["SampleId", "nvarchar"], ["Parameter", "nvarchar"], ["Result", "decimal"], ["Unit", "nvarchar"], ["SampledAt", "datetime2"]],
  };
  function sqlRows(table, ms) {
    const k = recT(ms), stamp = iso(Math.floor(ms / 10000) * 10000), d = plantDoc(ms);
    if (table === "dbo.TankFarm") return [{UpdatedAt: stamp, T101_Level: d.tanks[0].level_m, T102_Level: d.tanks[1].level_m, T101_Temp: d.tanks[0].temp_c, Pump1_Running: true, Note: null}];
    if (table === "dbo.LiveValues") return portalTags(ms).map((x) => ({TagName: x.tag, Value: Number(x.value.replace(",", ".")), Quality: x.quality === "good" ? 192 : 0, SampleTime: x.ts}));
    if (table === "dbo.AlarmLog") return portalAlarms(ms).map((a) => ({EventTime: a.ts, TagName: `${a.tag}.PV`, Value: a.tag === "TIC102" ? r(88 + (a.id % 4), 1) : r(4.2 - (a.id % 3) * 0.1, 1), Message: a.text}));
    const n = 1 + Math.floor(k / 300), at = iso(t0 + (n - 1) * 300e3);
    return [["pH", 7.1 + 0.05 * (n % 7), "-"], ["turbidity", 0.6 + 0.07 * (n % 5), "NTU"], ["chlorine", 0.45 + 0.03 * (n % 4), "mg/l"]].map(([p, v, u]) => ({SampleId: `S-${n}`, Parameter: p, Result: r(v, 2), Unit: u, SampledAt: at}));
  }
  // the exports folder (local share or SFTP): newest lab file every 5 min, logger rows every 10 s, weather JSON
  function exportFiles(ms) {
    const k = recT(ms), n = 1 + Math.floor(k / 300), out = [];
    for (let i = Math.max(1, n - 3); i <= n; i++) {
      const at = t0 + (i - 1) * 300e3, name = new Date(at + 2 * 3600e3).toISOString().replace(/[-:]/g, "").replace("T", "_").slice(0, 15);
      const rows = [["pH", 7.1 + 0.05 * (i % 7), "-"], ["turbidity", 0.6 + 0.07 * (i % 5), "NTU"], ["chlorine", 0.45 + 0.03 * (i % 4), "mg/l"]]
        .map(([p, v, u]) => ({sample: `S-${i}`, parameter: p, result: comma(v), unit: u, time: cairo(at)}));
      out.push({path: `lims/results_${name}.csv`, mtime: at, size: 120 + rows.length * 38, rows, header: ["sample", "parameter", "result", "unit", "time"], skip: 2});
    }
    const lines = Math.min(400, 1 + Math.floor(k / 10)), logRows = [];
    for (let i = Math.max(0, lines - 40); i < lines; i++) { const t = t0 + i * 10e3, kk = i * 10;
      logRows.push({ts: iso(t), tag: "FIC101", value: (40 + 4 * Math.sin(kk / 50)).toFixed(2)}, {ts: iso(t), tag: "LIT201", value: (62 + 10 * Math.cos(kk / 400)).toFixed(1)}); }
    out.push({path: "logger/plc.log", mtime: t0 + (lines - 1) * 10e3, size: 14 + lines * 70, rows: logRows, header: ["ts", "tag", "value"], skip: 0});
    const wt = Math.floor(ms / 60000) * 60000, wk = recT(wt);
    out.push({path: "weather.json", mtime: wt, size: 260, doc: {station: "WS-1 roof", time: iso(wt), obs: [{name: "temp", value: r(24 + 5 * Math.sin(wk / 900), 1), unit: "degC"},
      {name: "humidity", value: r(45 + 10 * Math.cos(wk / 700), 1), unit: "%"}, {name: "wind", value: r(3 + 2 * Math.abs(Math.sin(wk / 300)), 1), unit: "m/s"}]}});
    return out;
  }
  // RFC 6901 pointers with [key=value] filters, as opcare_connector_sdk.records
  function pointerGet(doc, ptr) {
    let cur = doc;
    for (const raw of String(ptr || "").split("/").slice(1)) {
      const seg = raw.replace(/~1/g, "/").replace(/~0/g, "~"), m = /^\[(.+)\]$/.exec(seg);
      if (m && Array.isArray(cur)) { const conds = m[1].split(",").map((c) => c.split("=").map((x) => x.trim()));
        cur = cur.find((x) => x && typeof x === "object" && conds.every(([kk, v]) => String(x[kk]) === v)); }
      else if (Array.isArray(cur)) { const i = Number(seg); cur = Number.isInteger(i) ? cur[i < 0 ? cur.length + i : i] : undefined; }
      else cur = cur && typeof cur === "object" && Object.prototype.hasOwnProperty.call(cur, seg) ? cur[seg] : undefined;
      if (cur === undefined) return undefined;
    }
    return cur;
  }
  function leavesOf(doc, max = 400) {
    const out = [], hint = ["id", "name", "tag", "key", "code"];
    const walk = (x, p) => { if (out.length >= max) return;
      if (Array.isArray(x)) x.slice(0, 200).forEach((v, i) => { const kk = hint.find((h) => v && typeof v === "object" && ["string", "number"].includes(typeof v[h]) && x.filter((y) => y?.[h] === v[h]).length === 1);
        walk(v, `${p}/${kk ? `[${kk}=${v[kk]}]` : i}`); });
      else if (x && typeof x === "object") Object.entries(x).forEach(([kk, v]) => walk(v, `${p}/${kk.replace(/~/g, "~0").replace(/\//g, "~1")}`));
      else out.push([p || "/", x]); };
    walk(doc, "");
    return out;
  }
  const guessType = (v) => typeof v === "boolean" ? "bool" : Number.isInteger(v) ? "int" : typeof v === "number" ? "float"
    : v !== null && v !== "" && Number.isFinite(Number(String(v).replace(",", "."))) ? "float" : "string";
  const colOf = (row, name) => { if (!row || !name) return [false]; const kk = Object.keys(row).find((x) => x.toLowerCase() === String(name).toLowerCase()); return kk === undefined ? [false] : [true, row[kk]]; };
  function coerceRec(raw, p, decimal = ".") {
    if (raw === null || raw === undefined || raw === "") return {v: null, q: 0, f: ["NULL"]};
    const dt = p.data_type;
    if (dt === "string") return {v: typeof raw === "object" ? JSON.stringify(raw) : typeof raw === "boolean" ? String(raw) : String(raw), q: 192};
    if (typeof raw === "object") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "bool") { const s = String(raw).trim().toLowerCase();
      if (raw === true || raw === 1 || ["1", "true", "on", "yes", "running"].includes(s)) return {v: true, q: 192};
      if (raw === false || raw === 0 || ["0", "false", "off", "no", "stopped"].includes(s)) return {v: false, q: 192};
      return {v: null, q: 4, f: ["TYPE_MISMATCH"]}; }
    const n = typeof raw === "number" ? raw : Number(decimal === "," ? String(raw).replace(/\./g, "").replace(",", ".") : String(raw));
    if (!Number.isFinite(n) || (dt === "int" && !Number.isInteger(n))) return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    return {v: scale(p, n), q: 192};
  }
  // read-only SQL check, as connectors/sql/sql_connector/sqlcheck.py
  const SQL_FORBIDDEN = new Set(["INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT", "INTO", "OUTFILE", "DUMPFILE", "DROP", "ALTER", "CREATE", "TRUNCATE", "GRANT", "REVOKE",
    "EXEC", "EXECUTE", "CALL", "WAITFOR", "OPENROWSET", "OPENQUERY", "OPENDATASOURCE", "SHUTDOWN", "KILL", "NEXTVAL", "SETVAL", "PG_SLEEP", "SLEEP", "BENCHMARK", "LOAD_FILE", "DBLINK", "GET_LOCK"]);
  function sqlProblem(sql) {
    const body = String(sql || "").replace(/--[^\n]*/g, " ").replace(/\/\*[\s\S]*?\*\//g, " ").replace(/'(?:[^']|'')*'/g, "''").replace(/"[^"]*"|\[[^\]]*\]|`[^`]*`/g, " IDENT ").trim().replace(/;+\s*$/, "");
    if (body.includes(";")) return "only one statement is allowed (remove the ';')";
    const words = body.match(/[A-Za-z_][A-Za-z0-9_$#@]*/g) || [];
    if (!words.length || !["SELECT", "WITH"].includes(words[0].toUpperCase())) return `only SELECT queries are allowed (this starts with ${words[0]?.toUpperCase() || "nothing"})`;
    const lock = /\bFOR\s+(NO\s+KEY\s+)?UPDATE\b|\bFOR\s+(KEY\s+)?SHARE\b|\bLOCK\s+IN\s+SHARE\s+MODE\b/i.exec(body);
    if (lock) return `'${lock[0].toUpperCase().replace(/\s+/g, " ")}' locks rows: not allowed`;
    const bad = words.find((w) => SQL_FORBIDDEN.has(w.toUpperCase()) || /^(XP_|SP_|DBMS_|UTL_)/i.test(w));
    return bad ? `'${bad}' is not allowed in a read-only query (quote it if it is a column name)` : null;
  }
  function sqlAccess(cfg) {
    const c = cfg.connection, pw = c.password_ref ? secrets.get(c.password_ref) : undefined, port = Number(c.port || ({sqlserver: 1433, postgresql: 5432, mysql: 3306, oracle: 1521})[c.engine]);
    if (c.host !== REC.sql.host || port !== REC.sql.port) return {error: {code: "CONN_TIMEOUT", message: `no answer from ${c.host}:${port} within ${c.login_timeout_s ?? 15} s (in this demo the historian is SQL Server at ${REC.sql.host}:${REC.sql.port})`}};
    if (c.engine !== "sqlserver") return {error: {code: "CONN_REFUSED", message: `cannot use the database connection: the server at ${c.host}:${port} speaks Microsoft SQL Server (TDS), not ${c.engine}`}};
    if (c.username !== REC.sql.user || pw !== REC.sql.password) return {error: {code: "AUTH_FAILED", message: `the database refused the user name or password: Login failed for user '${c.username}'. (18456)`}, auth: true};
    if (c.database !== REC.sql.database) return {error: {code: "AUTH_FAILED", message: `the database refused the user name or password: Cannot open database "${c.database}" requested by the login. (4060)`}, auth: true};
    return {};
  }
  function sqlRun(q, ms) {
    const why = sqlProblem(q.sql);
    if (why) return {error: `refused: ${why}`};
    const m = /\bFROM\s+((?:\[?\w+\]?\.)?\[?\w+\]?)/i.exec(q.sql), name = m ? m[1].replace(/[[\]]/g, "") : "";
    const table = Object.keys(SQL_TABLES).find((t) => t.toLowerCase() === name.toLowerCase() || t.split(".")[1].toLowerCase() === name.toLowerCase());
    if (!table) return {error: `Invalid object name '${name || "?"}'. (208)`};
    const cols = SQL_TABLES[table].map(([n]) => n), list = /^\s*(?:WITH[\s\S]*?\)\s*)?SELECT\s+(?:TOP\s+\d+\s+)?([\s\S]*?)\s+FROM\s/i.exec(q.sql)?.[1] || "*";
    let pick = cols;
    if (list.trim() !== "*") {
      pick = list.split(",").map((x) => x.trim().split(/\s+/).pop().replace(/[[\]"`]/g, ""));
      const unknown = pick.find((x) => !cols.some((c) => c.toLowerCase() === x.toLowerCase()));
      if (unknown) return {error: `Invalid column name '${unknown}'. (207)`};
    }
    let rows = sqlRows(table, ms).map((row) => Object.fromEntries(pick.map((x) => { const c = cols.find((cc) => cc.toLowerCase() === x.toLowerCase()); return [c, row[c]]; })));
    if (q.shape === "history" && q.time_column) {
      const since = ms - (q.history_backfill_s ?? 3600) * 1000;
      rows = rows.filter((row) => Date.parse(colOf(row, q.time_column)[1]) > since).sort((a, b) => Date.parse(colOf(a, q.time_column)[1]) - Date.parse(colOf(b, q.time_column)[1]));
    }
    return {rows};
  }
  function sqlValue(cfg, p, ms) {
    const acc = sqlAccess(cfg);
    if (acc.error) return {v: null, q: acc.auth ? 0 : 24};
    const q = (cfg.acquisition?.queries || []).find((x) => x.id === p.address?.query);
    if (!q) return {v: null, q: 4, f: ["NOT_FOUND"]};
    const res = sqlRun(q, ms);
    if (res.error) return {v: null, q: 4, f: ["QUERY_ERROR"]};
    const key = p.address.key, kc = q.key_column;
    const row = key && kc ? [...res.rows].reverse().find((x) => String(colOf(x, kc)[1]).trim() === String(key)) : q.shape === "history" ? res.rows[res.rows.length - 1] : res.rows[0];
    if (!row) return {v: null, q: 4, f: ["NOT_FOUND"]};
    const [ok, raw] = colOf(row, p.address.column || q.value_column);
    if (!ok) return {v: null, q: 4, f: ["NO_COLUMN"]};
    if (q.quality_column) { const [hasQ, qv] = colOf(row, q.quality_column); if (hasQ && (qv === 0 || String(qv).toLowerCase() === "bad")) return {v: null, q: 0}; }
    return coerceRec(raw, p);
  }
  function sqlBrowse(cfg, path) {
    const acc = sqlAccess(cfg);
    if (acc.error) return {error: acc.error};
    const tables = Object.keys(SQL_TABLES);
    if (!path) return {items: [...new Set(tables.map((t) => t.split(".")[0]))].map((sc) => ({path: sc, name: sc, kind: "folder", has_children: true, info: {tables: tables.filter((t) => t.startsWith(sc + ".")).length}}))};
    const [sc, tb] = path.split("/");
    if (!tb) return {items: tables.filter((t) => t.startsWith(sc + ".")).map((t) => ({path: `${sc}/${t.split(".")[1]}`, name: t.split(".")[1], kind: "object", has_children: true, info: {type: "table"}}))};
    const t = `${sc}.${tb}`;
    if (!SQL_TABLES[t]) return {error: {code: "ADDR_INVALID", message: `no table ${sc}.${tb}`}};
    const timeCol = SQL_TABLES[t].find(([, ty]) => /time|date/.test(ty))?.[0], qid = tb.toLowerCase().replace(/[^a-z0-9]+/g, "-");
    const query = {id: qid, sql: `SELECT TOP 1 * FROM [${sc}].[${tb}]${timeCol ? ` ORDER BY [${timeCol}] DESC` : ""}`, shape: "wide", ...(timeCol ? {time_column: timeCol} : {})};
    const sample = sqlRows(t, now())[0] || {};
    return {items: SQL_TABLES[t].map(([cn, ty]) => ({path: `${path}/${cn}`, name: cn, kind: "variable", has_children: false, address: {query: qid, column: cn},
      data_type: /float|decimal|numeric|real/.test(ty) ? "float" : /int/.test(ty) ? "int" : ty === "bit" ? "bool" : "string", query,
      info: {type: ty, sample: sample[cn] === null || sample[cn] === undefined ? "" : String(sample[cn]).slice(0, 60), ...(cn === timeCol ? {time_column: true} : {})}}))};
  }
  function restAccess(cfg) {
    const c = cfg.connection, base = String(c.base_url || "").replace(/\/+$/, ""), auth = c.auth || "none";
    if (base !== REC.rest.base) return {error: {code: "CONN_REFUSED", message: `${base.replace(/^https?:\/\//, "").split("/")[0] || "?"}: connection refused (in this demo the portal is ${REC.rest.base})`}};
    const key = auth === "api_key" && c.api_key_in !== "query" && String(c.api_key_name || "").toLowerCase() === "x-api-key" ? secrets.get(c.api_key_ref) : undefined;
    if (key !== REC.rest.key) return {error: {code: "AUTH_FAILED", message: `HTTP 401 from ${base}: check the credentials (the demo portal wants an API key in the X-API-Key header)`}, auth: true};
    return {};
  }
  function restAnswer(r0, ms) {
    const path = String(r0.path || "/").split("?")[0], q = r0.query || {};
    if (path === "/api/v1/plant") return {status: 200, doc: plantDoc(ms), size: 520};
    if (path === "/api/v1/tags.csv") return {status: 200, doc: portalTags(ms), size: 190, csv: true};
    if (path === "/api/v1/alarms") return {status: 200, doc: portalAlarms(ms).slice(-Number(q.limit || 100)), size: 90 * Math.min(20, Number(q.limit || 100))};
    if (path === "/" || path === "") return {status: 200, doc: {name: "Plant API", version: "1.0"}, size: 36};
    return {status: 404, doc: {error: "not found"}, size: 21};
  }
  function restValue(cfg, p, ms) {
    const acc = restAccess(cfg);
    if (acc.error) return {v: null, q: 24};
    const r0 = (cfg.acquisition?.requests || []).find((x) => x.id === p.address?.request);
    if (!r0) return {v: null, q: 4, f: ["NOT_FOUND"]};
    const ans = restAnswer(r0, ms);
    if (ans.status !== 200) return {v: null, q: 4, f: [`HTTP_${ans.status}`]};
    if (Boolean(ans.csv) !== (r0.format === "csv")) return {v: null, q: 12, f: ["PARSE_ERROR"]};
    const raw = pointerGet(ans.doc, p.address.pointer);
    return raw === undefined ? {v: null, q: 4, f: ["NOT_FOUND"]} : coerceRec(raw, p, r0.decimal || ".");
  }
  function restBrowse(cfg, args) {
    const acc = restAccess(cfg);
    if (acc.error) return {error: acc.error};
    const reqs = cfg.acquisition?.requests || [];
    if (!args.path && !args.address) return {items: reqs.map((x) => ({path: x.id, name: x.id, kind: "folder", has_children: true, info: {path: x.path, format: x.format || "json"}}))};
    let r0 = reqs.find((x) => x.id === args.path), suggested = null;
    if (args.address) {
      const [pth, qs] = String(args.address).split("?"), id = (pth.split("/").filter(Boolean).pop() || "request").toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 50);
      r0 = suggested = {id, path: pth.startsWith("/") ? pth : "/" + pth, format: /\.csv$/i.test(pth) ? "csv" : "json", ...(qs ? {query: Object.fromEntries(new URLSearchParams(qs))} : {})};
    }
    if (!r0) return {error: {code: "ADDR_INVALID", message: `no request '${args.path}'`}};
    const ans = restAnswer(r0, now());
    if (ans.status !== 200) return {error: {code: "ADDR_INVALID", message: `HTTP ${ans.status} for ${r0.path}`}};
    return {items: leavesOf(ans.doc).map(([ptr, v]) => ({path: `${r0.id}${ptr}`, name: ptr.replace(/^\//, "") || "/", kind: "variable", has_children: false,
      address: {request: r0.id, pointer: ptr}, data_type: guessType(v), info: {sample: v === null ? "" : String(v).slice(0, 60)}, ...(suggested ? {request: suggested} : {})}))};
  }
  function fileAccess(cfg) {
    const c = cfg.connection, kind = c.kind || "local";
    if (kind === "local") return String(c.root || "").replace(/\/+$/, "") === REC.files.root ? {} : {error: {code: "CONN_REFUSED", message: `folder ${c.root} does not exist or is not mounted (in this demo the exports are in ${REC.files.root}, or on SFTP ${REC.files.sftp.host}:${REC.files.sftp.port})`}};
    if (kind === "s3") { const b = REC.files.s3;
      if (String(c.endpoint || "").replace(/\/$/, "") !== b.endpoint) return {error: {code: "CONN_TIMEOUT", message: `${c.endpoint || `s3.${c.region || "us-east-1"}.amazonaws.com`}: no answer (in this demo the bucket is on ${b.endpoint})`}};
      if (c.bucket !== b.bucket) return {error: {code: "POINT_NOT_FOUND", message: `S3 404 NoSuchBucket: ${c.bucket} (the bucket here is ${b.bucket})`}};
      if (c.access_key_id !== b.key || secrets.get(c.secret_access_key_ref) !== b.secret) return {error: {code: "AUTH_FAILED", message: `S3 403 ${c.access_key_id !== b.key ? "InvalidAccessKeyId" : "SignatureDoesNotMatch"}: access denied`}, auth: true};
      return {}; }
    const s = REC.files.sftp;
    if (kind !== "sftp" || c.host !== s.host || Number(c.port || 22) !== s.port) return {error: {code: "CONN_TIMEOUT", message: `no answer from ${c.host}:${c.port || (kind === "sftp" ? 22 : 21)} (in this demo the exports are on SFTP ${s.host}:${s.port})`}};
    if (c.host_key_fingerprint && c.host_key_fingerprint.replace(/=$/, "") !== s.fingerprint) return {error: {code: "TLS_FAILED", message: `SSH host key ${s.fingerprint} does not match the pinned ${c.host_key_fingerprint}`}};
    if (c.username !== s.user || secrets.get(c.password_ref) !== s.password) return {error: {code: "AUTH_FAILED", message: `SFTP login refused for ${c.username}`}, auth: true};
    if (String(c.root || "").replace(/\/+$/, "") !== s.root) return {error: {code: "CONN_CLOSED", message: `no such folder ${c.root} on the server (the exports are in ${s.root})`}};
    return {};
  }
  const globRe = (pat) => new RegExp("^" + pat.replace(/[.+^${}()|\\]/g, "\\$&").replace(/\*/g, "[^/]*").replace(/\?/g, "[^/]") + "$");
  const filesFor = (pattern, ms) => exportFiles(ms).filter((f) => globRe(String(pattern || "").replace(/^\/+/, "")).test(f.path));
  function fileValue(cfg, p, ms) {
    const acc = fileAccess(cfg);
    if (acc.error) return {v: null, q: acc.auth ? 0 : 24};
    const f = (cfg.acquisition?.files || []).find((x) => x.id === p.address?.file);
    if (!f) return {v: null, q: 4, f: ["NOT_FOUND"]};
    const found = filesFor(f.pattern, ms).sort((a, b) => a.mtime - b.mtime), file = found[found.length - 1];
    if (!file) return {v: null, q: 4, f: ["NO_FILE"]};
    if ((f.format || "csv") === "json") {
      if (!file.doc) return {v: null, q: 12, f: ["PARSE_ERROR"]};
      const raw = pointerGet(file.doc, p.address.pointer);
      return raw === undefined ? {v: null, q: 4, f: ["NOT_FOUND"]} : coerceRec(raw, p, f.decimal || ".");
    }
    if (!file.rows) return {v: null, q: 12, f: ["PARSE_ERROR"]};
    if ((f.skip_rows || 0) !== file.skip && f.header !== false) return {v: null, q: 4, f: ["NO_COLUMN"]};      // the header line was not found
    const key = p.address.key, row = key && f.key_column ? [...file.rows].reverse().find((x) => String(colOf(x, f.key_column)[1]) === String(key)) : file.rows[file.rows.length - 1];
    if (!row) return {v: null, q: 4, f: ["NOT_FOUND"]};
    const [ok, raw] = colOf(row, p.address.column || f.value_column);
    return ok ? coerceRec(raw, p, f.decimal || ".") : {v: null, q: 4, f: ["NO_COLUMN"]};
  }
  function fileBrowse(cfg, args) {
    const acc = fileAccess(cfg);
    if (acc.error) return {error: acc.error};
    const fs = cfg.acquisition?.files || [], ms = now();
    if (args.address) {
      const low = String(args.address).toLowerCase(), fmt = /\.jsonl$|\.ndjson$/.test(low) ? "jsonl" : /\.json$/.test(low) ? "json" : "csv";
      const id = (String(args.address).split("/").pop().replace(/\*/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "file").slice(0, 50);
      return {items: filesFor(args.address, ms).sort((a, b) => b.mtime - a.mtime).map((x) => ({path: x.path, name: x.path.split("/").pop(), kind: "object", has_children: false,
        file: {id, pattern: args.address, format: fmt}, info: {size: x.size, modified: iso(x.mtime)}}))};
    }
    if (!args.path) return {items: fs.map((x) => ({path: x.id, name: x.id, kind: "folder", has_children: true, info: {pattern: x.pattern, format: x.format || "csv", mode: x.mode || "latest"}}))};
    const f = fs.find((x) => x.id === args.path);
    if (!f) return {error: {code: "ADDR_INVALID", message: `no file entry '${args.path}'`}};
    const found = filesFor(f.pattern, ms).sort((a, b) => a.mtime - b.mtime), file = found[found.length - 1];
    if (!file) return {error: {code: "ADDR_INVALID", message: `no file matches ${f.pattern}`}};
    if (file.doc) return {items: leavesOf(file.doc).map(([ptr, v]) => ({path: `${f.id}${ptr}`, name: ptr.replace(/^\//, ""), kind: "variable", has_children: false,
      address: {file: f.id, pointer: ptr}, data_type: guessType(v), info: {sample: String(v).slice(0, 60), file: file.path}}))};
    const last = file.rows[file.rows.length - 1];
    return {items: file.header.map((cn) => ({path: `${f.id}/${cn}`, name: cn, kind: "variable", has_children: false, address: {file: f.id, column: cn},
      data_type: guessType(last[cn]), info: {sample: String(last[cn] ?? ""), file: file.path, rows: file.rows.length, ...(cn === f.time_column ? {time_column: true} : {})}}))};
  }
  async function recordsTest(cfg) {
    const ms = now();
    if (cfg.type === "sql") {
      await sleep(rnd(300, 600));
      const acc = sqlAccess(cfg);
      if (acc.error) { await sleep(acc.error.code === "CONN_TIMEOUT" ? 900 : 100); return {devices: [{id: "database", ok: false, latency_ms: acc.error.code === "CONN_TIMEOUT" ? 15000 : r(rnd(20, 40), 1), error: acc.error}]}; }
      const queries = (cfg.acquisition?.queries || []).map((q) => { const x = sqlRun(q, ms); return x.error ? `${q.id}: ${x.error.startsWith("refused") ? x.error.replace(/^refused: (.*)$/, "refused ($1)") : `error (${x.error})`}` : `${q.id}: ${Math.min(5, x.rows.length)} row(s)`; });
      const bad = queries.filter((x) => /: (error|refused)/.test(x));
      return {devices: [{id: "database", ok: !bad.length, latency_ms: r(rnd(25, 60), 1), info: {engine: "Microsoft SQL Server", version: "Microsoft SQL Server 2022 (RTM-CU14) 16.0.4135.4 (X64)",
        database: cfg.connection.database, user: cfg.connection.username, tables: Object.keys(SQL_TABLES).length, read_only_transactions: false, ...(queries.length ? {queries} : {})},
        ...(bad.length ? {error: {code: "CFG_INVALID", message: bad.join("; ")}} : {})}]};
    }
    if (cfg.type === "rest") {
      await sleep(rnd(200, 500));
      const acc = restAccess(cfg);
      if (acc.error) return {devices: [{id: "api", ok: false, latency_ms: r(rnd(5, 30), 1), error: acc.error}]};
      const reqs = (cfg.acquisition?.requests || []).length ? cfg.acquisition.requests : [{id: "base", path: "/"}];
      const lines = reqs.map((x) => { const a = restAnswer(x, ms); return `${x.id}: HTTP ${a.status}, ${a.size >= 1024 ? (a.size / 1024).toFixed(1) + " kB" : a.size + " B"}, ${Math.round(rnd(8, 30))} ms${a.status === 200 ? "" : " (error)"}`; });
      const bad = lines.filter((x) => x.includes("(error)"));
      return {devices: [{id: "api", ok: !bad.length, latency_ms: r(rnd(20, 60), 1), info: {base_url: cfg.connection.base_url, auth: cfg.connection.auth, requests: lines, server: "PlantAPI-Sim/1.0"},
        ...(bad.length ? {error: {code: "CFG_INVALID", message: bad.join("; ")}} : {})}]};
    }
    await sleep(rnd(200, 500));
    const acc = fileAccess(cfg), c = cfg.connection;
    if (acc.error) return {devices: [{id: "files", ok: false, latency_ms: r(rnd(5, 40), 1), error: acc.error}]};
    const lines = (cfg.acquisition?.files || []).map((f) => { const found = filesFor(f.pattern, ms).sort((a, b) => b.mtime - a.mtime);
      return found.length ? `${f.id}: ${found.length} file(s), newest ${found[0].path} (${(found[0].size / 1024).toFixed(1)} kB, ${iso(found[0].mtime)})` : `${f.id}: no file matches ${f.pattern} (error)`; });
    const bad = lines.filter((x) => x.includes("(error)"));
    return {devices: [{id: "files", ok: !bad.length, latency_ms: r(rnd(3, 30), 1), info: {kind: c.kind || "local", root: c.root, ...(c.kind === "sftp" ? {host: c.host, host_key: REC.files.sftp.fingerprint,
      host_key_pinned: Boolean(c.host_key_fingerprint)} : {}), files: lines}, ...(bad.length ? {error: {code: "CFG_INVALID", message: bad.join("; ")}} : {})}]};
  }
  function validateRecords(cfg, e) {
    const c = cfg.connection || {}, acq = cfg.acquisition || {}, idOk = (x) => /^[a-z0-9][a-z0-9_-]{0,62}$/.test(x || "");
    const zoneOk = (z) => { try { new Intl.DateTimeFormat("en", {timeZone: z || "UTC"}); return true; } catch (x) { return false; } };
    if (!zoneOk(c.time_zone)) e.push(`connection/time_zone: '${c.time_zone}' is not an IANA time zone`);
    const list = cfg.type === "sql" ? acq.queries || [] : cfg.type === "rest" ? acq.requests || [] : acq.files || [];
    const what = cfg.type === "sql" ? "queries" : cfg.type === "rest" ? "requests" : "files", ids = new Set();
    if (!list.length) e.push(`acquisition/${what}: at least one is needed`);
    list.forEach((x, i) => { if (!idOk(x.id)) e.push(`acquisition/${what}/${i}/id: '${x.id}' does not match the ID pattern`); if (ids.has(x.id)) e.push(`acquisition/${what}: the id '${x.id}' is used twice`); ids.add(x.id); });
    if (cfg.type === "sql") {
      ["host", "database", "username", "password_ref"].forEach((k) => { if (!c[k]) e.push(`connection: '${k}' is a required property`); });
      list.forEach((q) => { const why = sqlProblem(q.sql);
        if (why) { e.push(`acquisition/queries/${q.id}: ${why}`); return; }
        if (q.shape === "narrow" && !q.key_column) e.push(`acquisition/queries/${q.id}: a narrow query needs key_column`);
        if (q.shape === "history" && !q.time_column) e.push(`acquisition/queries/${q.id}: a history query needs time_column`);
        if (q.shape === "history" && !/(^|[^:\w]):since\b/.test(String(q.sql).replace(/'(?:[^']|'')*'/g, "''"))) e.push(`acquisition/queries/${q.id}: a history query needs :since in its WHERE clause (e.g. WHERE ts > :since)`); });
    }
    if (cfg.type === "rest") {
      if (!/^https?:\/\/[^\s?#]+$/.test(c.base_url || "")) e.push("connection/base_url: must be http(s)://host[:port][/prefix], without ?query");
      ({basic: ["username", "password_ref"], bearer: ["token_ref"], api_key: ["api_key_name", "api_key_ref"], oauth2: ["token_url", "client_id", "client_secret_ref"]}[c.auth || "none"] || [])
        .forEach((k) => { if (!c[k]) e.push(`connection/${k}: needed for ${c.auth} authentication`); });
      list.forEach((x, i) => { if (!/^(\/[^\s]*)?$/.test(x.path || "")) e.push(`acquisition/requests/${i}/path: must start with /`); });
    }
    if (cfg.type === "file") {
      if (!c.root) e.push("connection: 'root' is a required property");
      if (c.kind && !["local", "s3"].includes(c.kind) && !c.host) e.push("connection: 'host' is a required property");
      if (c.kind === "s3") ["bucket", "access_key_id", "secret_access_key_ref"].forEach((k) => { if (!c[k]) e.push(`connection: '${k}' is a required property`); });
      if (c.kind === "sftp" && !(c.password_ref || c.private_key_ref)) e.push("connection: SFTP needs password_ref or private_key_ref");
      list.forEach((f) => {
        if (/[*?[]/.test(String(f.pattern || "").split("/").slice(0, -1).join("/"))) e.push(`acquisition/files/${f.id}: pattern '${f.pattern}': wildcards are allowed in the file name only`);
        if ((f.format || "csv") === "json" && f.mode === "new_rows") e.push(`acquisition/files/${f.id}: new_rows works with csv and jsonl files (one record per line)`);
        if ((f.format || "csv") === "csv" && f.header === false && !(f.columns || []).length) e.push(`acquisition/files/${f.id}: a CSV without a header line needs columns`); });
    }
    const byId = Object.fromEntries(list.map((x) => [x.id, x])), key = cfg.type === "sql" ? "query" : cfg.type === "rest" ? "request" : "file";
    (cfg.points || []).forEach((p, i) => {
      const a = p.address || {}, x = byId[a[key]];
      if (!x) { e.push(`${p.tag_id}: unknown ${key} '${a[key]}'`); return; }
      if (cfg.type === "sql" && x.shape === "narrow" && !a.key) e.push(`${p.tag_id}: query '${x.id}' reads rows by ${x.key_column}: set the point's key`);
      if (cfg.type === "sql" && !a.column && !x.value_column) e.push(`${p.tag_id}: set the point's column (or the query's value_column)`);
      if (cfg.type === "rest" && !/^(\/.*)?$/.test(a.pointer ?? "x")) e.push(`points/${i}/address/pointer: must start with /`);
      if (cfg.type === "file" && (x.format || "csv") === "json" && a.pointer === undefined) e.push(`${p.tag_id}: a JSON file needs the point's pointer`);
      if (cfg.type === "file" && (x.format || "csv") !== "json" && !a.column && !x.value_column) e.push(`${p.tag_id}: set the point's column (or the file's value_column)`);
      if (cfg.type === "file" && a.key && !x.key_column) e.push(`${p.tag_id}: the point has a key, so file '${x.id}' needs key_column`);
    });
  }
  const RECORD_TYPES = ["sql", "rest", "file"];
  const recordDevice = {sql: "database", rest: "api", file: "files"};
  const recordAccess = (cfg) => cfg.type === "sql" ? sqlAccess(cfg) : cfg.type === "rest" ? restAccess(cfg) : fileAccess(cfg);

  // ------------------------------------------------------------------ medical: ICU gateway (HL7 v2), chemistry analyzer (ASTM), SDC monitor, FHIR server
  const MED_TYPES = ["hl7", "astm", "sdc", "fhir"];
  const MEDSIM = {hl7: {host: "127.0.0.1", port: 12575}, astm: {host: "127.0.0.1", port: 15001},
    sdc: {epr: "urn:uuid:5b1a3c8e-8f8d-4b3b-9a3e-2e4d8b6f0c11", xaddr: "http://127.0.0.1:16464/5b1a3c8e-8f8d-4b3b-9a3e-2e4d8b6f0c11"},
    fhir: {base: "http://127.0.0.1:18089", token: "tok-fhir"}};
  const BEDS = [{loc: "ICU^^Bed 1", dev: "MONGW-1", pseud: "p-4c1d8a9e27b3f605"}, {loc: "ICU^^Bed 2", dev: "MONGW-2", pseud: "p-91e0b7c4d25a6f38"}];
  // MDC code, name, unit, base, amplitude, low, high, LOINC
  const MDC_VITALS = [["147842", "MDC_ECG_HEART_RATE", "/min", 78, 6, 50, 120, "8867-4", "Heart rate"], ["150456", "MDC_PULS_OXIM_SAT_O2", "%", 97, 1.5, 90, 101, "59408-5", "Oxygen saturation (SpO2)"],
    ["149530", "MDC_PULS_OXIM_PULS_RATE", "/min", 78, 6, 50, 120, null], ["151562", "MDC_RESP_RATE", "/min", 16, 2, 8, 30, "9279-1", "Respiratory rate"],
    ["150021", "MDC_PRESS_BLD_NONINV_SYS", "mm[Hg]", 122, 8, 90, 160, null], ["150022", "MDC_PRESS_BLD_NONINV_DIA", "mm[Hg]", 78, 5, 50, 100, null],
    ["150344", "MDC_TEMP", "Cel", 36.9, 0.3, 35.5, 38.0, "8310-5", "Body temperature"]];
  const LAB_TESTS = [["GLU", "mmol/L", 5.4, 3.9, 6.1], ["CREA", "umol/L", 82, 59, 104], ["ALT", "U/L", 28, 0, 41], ["K", "mmol/L", 4.2, 3.5, 5.1], ["NA", "mmol/L", 140, 136, 145]];
  const tachy = (bed, ms) => bed === 1 && ((ms - t0) / 1000) % 360 > 320;                     // bed 2 goes tachycardic for 40 s every 6 min
  function vital(bed, code, ms) {
    const x = MDC_VITALS.find((v) => v[0] === code);
    if (!x) return undefined;
    const t = Math.floor(ms / 5000) * 5;                                                      // the gateway sends every 5 s
    let v = x[3] + x[4] * Math.sin(t / (20 + 7 * bed) + bed);
    if ((code === "147842" || code === "149530") && tachy(bed, ms)) v = 128 + 4 * Math.sin(t);
    return r(v, 1);
  }
  const vitalFlag = (code, v) => { const x = MDC_VITALS.find((y) => y[0] === code); return v > x[6] ? "H" : v < x[5] ? "L" : ""; };
  function labResult(test, ms) {
    const x = LAB_TESTS.find((y) => y[0] === test.toUpperCase());
    if (!x) return undefined;
    const n = Math.floor((ms - t0) / 30000);                                                  // one sample every 30 s
    const v = r(x[2] * (1 + 0.12 * Math.sin(n * 1.7 + x[2])), x[2] > 50 ? 0 : 2);
    return {v, flag: v > x[4] ? "H" : v < x[3] ? "L" : "N", unit: x[1], n};
  }
  const pushedListen = (cfg) => cfg.type === "hl7" ? (cfg.connection.mode || "listen") === "listen" : (cfg.connection.transport || "tcp_listen") === "tcp_listen";
  function medAccess(cfg, dev) {
    const c = cfg.connection, t = cfg.type;
    if (t === "hl7" || t === "astm") {
      const sim = MEDSIM[t], what = t === "hl7" ? "the ICU gateway" : "the analyzer";
      if (!pushedListen(cfg)) return {error: {code: "CONN_REFUSED", message: `${c.host || c.serial?.device || "?"}: refused (in this demo ${what} connects to the edge node: listen on port ${sim.port})`}};
      if (Number(c.bind_port) !== sim.port) return {error: {code: "CONN_TIMEOUT", message: `nothing received on port ${c.bind_port} (in this demo ${what} sends to port ${sim.port})`}};
      if (dev && !ipMatch(dev.host, sim.host)) return {error: {code: "CONN_TIMEOUT", message: `no connection from sender ${dev.id} (${dev.host}); ${what} connects from ${sim.host}`}};
      if (!dev && !(c.senders || []).some((x) => ipMatch(x.host, sim.host))) return {error: {code: "CONN_TIMEOUT", message: `${what} (${sim.host}) is not an allowed sender`}};
      return {};
    }
    if (t === "sdc") {
      const d = dev || (c.devices || [])[0] || {};
      if (d.epr === MEDSIM.sdc.epr || d.address === MEDSIM.sdc.xaddr) return {};
      return {error: {code: "CONN_TIMEOUT", message: d.epr ? `no device answered WS-Discovery for ${d.epr} (Browse lists the devices found)` : `${d.address}: no answer`}};
    }
    const base = String(c.base_url || "").replace(/\/+$/, "");
    if (base !== MEDSIM.fhir.base) return {error: {code: "CONN_REFUSED", message: `${base.replace(/^https?:\/\//, "").split("/")[0] || "?"}: connection refused (in this demo the FHIR server is ${MEDSIM.fhir.base})`}};
    if ((c.auth || "none") !== "bearer" || secrets.get(c.token_ref) !== MEDSIM.fhir.token) return {error: {code: "AUTH_FAILED", message: "HTTP 401 from the FHIR server: check the credentials and scopes (the demo server wants the bearer token tok-fhir)"}, auth: true};
    return {};
  }
  const medDevices = (cfg) => cfg.type === "sdc" ? cfg.connection.devices : (cfg.type === "hl7" || cfg.type === "astm") && pushedListen(cfg) ? cfg.connection.senders
    : [{id: cfg.type === "hl7" ? "gateway" : cfg.type === "astm" ? "analyzer" : "server", host: "x"}];
  const medDevOf = (cfg, p) => cfg.type === "sdc" ? p.address.device : cfg.type === "fhir" ? "server"
    : pushedListen(cfg) ? (p.address.sender || (cfg.connection.senders.find((x) => ipMatch(x.host, MEDSIM[cfg.type].host)) || cfg.connection.senders[0])?.id) : cfg.type === "hl7" ? "gateway" : "analyzer";
  const codeOf = (s) => String(s || "").split("|").pop();
  function fhirObs(dev, ms) {                                                                 // the newest Observations of a monitor (a new set every 30 s)
    const t = Math.floor(ms / 30000) * 30000, bed = dev - 1, out = [];
    MDC_VITALS.filter((x) => x[7]).forEach((x) => out.push({code: `http://loinc.org|${x[7]}`, name: x[8], v: vital(bed, x[0], t), unit: x[2], ts: iso(t), status: "final"}));
    const sys = vital(bed, "150021", t), dia = vital(bed, "150022", t);
    out.push({code: "http://loinc.org|85354-9", panel: "Blood pressure panel", component: "http://loinc.org|8480-6", name: "Systolic blood pressure", v: Math.round(sys), unit: "mm[Hg]", ts: iso(t), status: "final", interp: sys > 125 ? "H" : "N"});
    out.push({code: "http://loinc.org|85354-9", panel: "Blood pressure panel", component: "http://loinc.org|8462-4", name: "Diastolic blood pressure", v: Math.round(dia), unit: "mm[Hg]", ts: iso(t), status: "final", interp: "N"});
    return out;
  }
  function fhirSearch(params, ms) {
    const devs = params?.device ? [Number(String(params.device).match(/monitor-(\d)$/)?.[1] || 0)].filter((d) => d === 1 || d === 2) : [1, 2];
    if (params?.category && params.category !== "vital-signs") return [];
    return devs.flatMap((d) => fhirObs(d, ms).map((o) => ({...o, device: `Device/monitor-${d}`, patient: BEDS[d - 1].pseud})))
      .filter((o) => !params?.code || codeOf(o.code) === codeOf(params.code) || codeOf(o.component) === codeOf(params.code));
  }
  const SDC_MDIB = [["hr", "Heart rate", "/min", "NumericMetric", "147842"], ["spo2", "SpO2", "%", "NumericMetric", "150456"], ["pulse", "Pulse rate", "/min", "NumericMetric", "149530"],
    ["nibp.sys", "NIBP systolic", "mm[Hg]", "NumericMetric", "150021"], ["nibp.dia", "NIBP diastolic", "mm[Hg]", "NumericMetric", "150022"], ["rhythm", "ECG rhythm", "", "StringMetric", ""],
    ["ac.hr.hi", "Heart rate high", "", "LimitAlertCondition", ""], ["ac.spo2.lo", "SpO2 low", "", "LimitAlertCondition", ""]];
  function sdcState(handle, ms) {
    const x = SDC_MDIB.find((y) => y[0] === handle);
    if (!x) return undefined;
    if (x[4]) return {value: vital(0, x[4], ms), validity: "Vld"};
    if (handle === "rhythm") return {value: tachy(0, ms + 180000) ? "Sinus tachycardia" : "Sinus rhythm", validity: "Vld"};
    const hr = vital(0, "147842", ms), spo2 = vital(0, "150456", ms);
    return {presence: handle === "ac.hr.hi" ? hr > 120 : spo2 < 90};
  }
  function medValue(cfg, p, ms) {
    const a = p.address || {}, f = a.field || "value";
    if (cfg.type === "hl7") {
      const bed = a.location ? BEDS.findIndex((b) => b.loc.toLowerCase() === String(a.location).toLowerCase()) : a.device ? BEDS.findIndex((b) => b.dev === a.device) : 0;
      const v = bed < 0 ? undefined : vital(bed, String(a.code).split("^")[0], ms);
      if (v === undefined) return {v: null, q: 64, f: ["NOT_RECEIVED"]};
      if (f === "alarm") { const on = vitalFlag(a.code, v) !== ""; return {v: p.data_type === "bool" ? on : on ? `${MDC_VITALS.find((x) => x[0] === a.code)[1].split("_").pop()} ${vitalFlag(a.code, v) === "H" ? "HIGH" : "LOW"} ${v}` : "", q: 192}; }
      if (f === "abnormal_flags") return {v: vitalFlag(a.code, v), q: 192};
      if (f === "status") return {v: "R", q: 192};
      return coerce(v, p.data_type) === null ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: p.data_type === "string" ? String(v) : v, q: 192, ...(vitalFlag(a.code, v) ? {f: [vitalFlag(a.code, v)]} : {})};
    }
    if (cfg.type === "astm") {
      const x = labResult(String(a.test || ""), ms);
      if (!x) return {v: null, q: 64, f: ["NOT_RECEIVED"]};
      if (f === "abnormal_flag") return {v: x.flag, q: 192};
      if (f === "status") return {v: "F", q: 192};
      if (f === "units") return {v: x.unit, q: 192};
      return {v: p.data_type === "string" ? String(x.v) : x.v, q: 192, ...(x.flag !== "N" ? {f: [x.flag]} : {})};
    }
    if (cfg.type === "sdc") {
      const s0 = sdcState(a.handle, ms);
      if (!s0) return {v: null, q: 4, f: ["UNKNOWN_HANDLE"]};
      if (f === "presence") return s0.presence === undefined ? {v: null, q: 4, f: ["NOT_AN_ALERT"]} : {v: s0.presence, q: 192};
      if (f === "validity") return {v: s0.validity || "", q: 192};
      return s0.value === undefined ? {v: null, q: 4, f: ["NO_VALUE"]} : {v: s0.value, q: 192};
    }
    const s0 = (cfg.acquisition?.searches || []).find((x) => x.id === a.search);
    if (!s0) return {v: null, q: 4, f: ["NOT_FOUND"]};
    const o = fhirSearch(s0.params, ms).find((x) => codeOf(x.code) === codeOf(a.code) && (a.component ? codeOf(x.component) === codeOf(a.component) : !x.component)
      && (!a.device || x.device === a.device));
    if (!o) return {v: null, q: 64, f: ["NOT_FOUND"]};
    if (f === "status") return {v: o.status, q: 192};
    if (f === "interpretation") return {v: o.interp || "N", q: 192};
    return {v: o.v, q: 192, ...(o.interp === "H" ? {f: ["H"]} : {})};
  }
  function medBrowse(cfg, args) {
    const t = cfg.type, path = String(args.path || ""), ms = now();
    if (t === "hl7" || t === "astm") {
      const acc = medAccess(cfg);
      if (acc.error) return {error: acc.error};
      const snd = cfg.connection.senders.find((x) => ipMatch(x.host, MEDSIM[t].host));
      if (t === "hl7") {
        if (!path) return {items: BEDS.map((b) => ({path: `${snd.id}/${b.loc}`, name: b.loc, kind: "folder", has_children: true, info: {sender: snd.id, parameters: MDC_VITALS.length}}))};
        const bed = BEDS.findIndex((b) => path === `${snd.id}/${b.loc}`);
        if (bed < 0) return {items: []};
        const items = MDC_VITALS.map((x) => ({path: `${path}/${x[0]}/1.1.1`, name: x[1], kind: "variable", has_children: false, address: {code: x[0], sender: snd.id, location: BEDS[bed].loc},
          data_type: "float", info: {code: x[0], system: "MDC", unit: x[2], sample: String(vital(bed, x[0], ms)), ts: iso(Math.floor(ms / 5000) * 5000), patient: BEDS[bed].pseud}}));
        if (bed === 1) items.push({path: `${path}/147842/alarm`, name: "MDC_ECG_HEART_RATE (alarm)", kind: "variable", has_children: false,
          address: {code: "147842", sender: snd.id, location: BEDS[bed].loc, field: "alarm"}, data_type: "bool", info: {code: "147842", unit: "", sample: tachy(1, ms) ? "HEART_RATE HIGH" : "", patient: BEDS[bed].pseud}});
        return {items: items.sort((x, y) => x.name.localeCompare(y.name))};
      }
      if (!path) return {items: [{path: `${snd.id}/cobas-c311`, name: "cobas-c311", kind: "folder", has_children: true, info: {sender: snd.id, tests: LAB_TESTS.length}}]};
      return {items: LAB_TESTS.map(([code]) => { const x = labResult(code, ms);
        return {path: `${path}/${code}`, name: code, kind: "variable", has_children: false, address: {test: code, sender: snd.id, instrument: "cobas-c311"}, data_type: "float",
          info: {unit: x.unit, sample: String(x.v), flags: x.flag !== "N" ? x.flag : "", count: x.n + 1}}; })};
    }
    if (t === "sdc") {
      const devs = cfg.connection.devices || [];
      if (!path) {
        const items = devs.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {epr: d.epr || "", address: d.address || ""}}));
        if (!devs.some((d) => d.epr === MEDSIM.sdc.epr)) items.push({path: `new:${MEDSIM.sdc.epr}`, name: MEDSIM.sdc.epr, kind: "folder", has_children: true,
          info: {found: true, address: MEDSIM.sdc.xaddr, scopes: ["sdc.ctxt.loc:/sdc.ctxt.loc.detail/CAIRO%2F%2FICU%2F%2F%2FBed%201"]},
          device_entry: {id: "dev-5b1a3c8e", epr: MEDSIM.sdc.epr, address: MEDSIM.sdc.xaddr}});
        return {items};
      }
      const fresh = path.startsWith("new:"), d = fresh ? {id: "dev-5b1a3c8e", epr: path.slice(4)} : devs.find((x) => x.id === path);
      if (!d) return {error: {code: "ADDR_INVALID", message: `no device '${path}'`}};
      const acc = medAccess(cfg, d);
      if (acc.error) return {error: acc.error};
      return {items: SDC_MDIB.map(([h0, name, unit, kind, code]) => { const s0 = sdcState(h0, ms), alert = kind.includes("Alert");
        return {path: `${path}/${h0}`, name, kind: "variable", has_children: false, address: {device: d.id, handle: h0, ...(alert ? {field: "presence"} : {})},
          data_type: alert ? "bool" : kind === "StringMetric" ? "string" : "float",
          info: {where: alert ? "Monitor › Alerts" : "Monitor › Vitals", code, unit, kind: kind, sample: String(alert ? s0.presence : s0.value), validity: s0.validity || ""},
          ...(fresh ? {device_entry: {id: "dev-5b1a3c8e", epr: MEDSIM.sdc.epr, address: MEDSIM.sdc.xaddr}} : {})}; })};
    }
    const acc = medAccess(cfg);
    if (acc.error) return {error: acc.error};
    const ss = cfg.acquisition?.searches || [];
    if (!path && !args.address) return {items: ss.map((s0) => ({path: s0.id, name: s0.id, kind: "folder", has_children: true, info: {resource: "Observation", params: s0.params || {}, mode: s0.mode || "latest"}}))};
    let s0 = ss.find((x) => x.id === path), suggested = null;
    if (args.address) {
      const [res, qs] = String(args.address).replace(/^\//, "").split("?");
      if (res !== "Observation") return {error: {code: "ADDR_INVALID", message: "only Observation searches are read"}};
      const params = Object.fromEntries(new URLSearchParams(qs || ""));
      const id = (Object.values(params).join("-").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "observations").slice(0, 40);
      s0 = suggested = {id, resource: "Observation", params};
    }
    if (!s0) return {error: {code: "ADDR_INVALID", message: `no search '${path}'`}};
    return {items: fhirSearch(s0.params, ms).map((o) => ({path: `${s0.id}/${o.device}/${o.code}/${o.component || ""}`, name: o.panel ? `${o.panel} › ${o.name}` : o.name, kind: "variable", has_children: false,
      address: {search: s0.id, code: o.code, ...(o.component ? {component: o.component} : {}), device: o.device}, data_type: "float",
      info: {code: o.code, component: o.component || "", device: o.device, unit: o.unit, sample: String(o.v), ts: o.ts, status: o.status, patient: o.patient}, ...(suggested ? {search_entry: suggested} : {})}))};
  }
  async function medTest(cfg) {
    await sleep(rnd(200, 500));
    const t = cfg.type, c = cfg.connection;
    if (t === "hl7" || t === "astm") {
      if (!pushedListen(cfg)) { const e = medAccess(cfg).error; return {devices: [{id: t === "hl7" ? "gateway" : "analyzer", ok: false, latency_ms: r(rnd(2, 8), 1), error: e}]}; }
      return {devices: c.senders.map((x) => ({id: x.id, ok: true, latency_ms: r(rnd(1, 4), 1), info: {listening: `tcp ${c.bind_host || "0.0.0.0"}:${c.bind_port}`, sender: x.host, messages: 0}}))};
    }
    if (t === "sdc") return {devices: c.devices.map((d) => { const e = medAccess(cfg, d).error;
      return e ? {id: d.id, ok: false, latency_ms: r(rnd(2900, 3100), 1), error: e} : {id: d.id, ok: true, latency_ms: r(rnd(40, 90), 1),
        info: {epr: MEDSIM.sdc.epr, address: MEDSIM.sdc.xaddr, friendly_name: "ICU Bed 1 monitor", manufacturer: "Opcare", model: "SIM-SDC Monitor", number: "1",
          metrics: SDC_MDIB.filter((x) => x[3].includes("Metric")).length, alert_conditions: 2, services: ["GetService"]}}; })};
    const e = medAccess(cfg).error;
    if (e) return {devices: [{id: "server", ok: false, latency_ms: r(rnd(5, 30), 1), error: e}]};
    const lines = (cfg.acquisition?.searches || []).map((s0) => `${s0.id}: ${fhirSearch(s0.params, now()).length} resource(s) on the first page`);
    return {devices: [{id: "server", ok: true, latency_ms: r(rnd(30, 80), 1), info: {fhir_version: "4.0.1", software: "Opcare FHIR simulator 1.0", searches: lines}}]};
  }
  function validateMedical(cfg, e) {
    const c = cfg.connection || {}, t = cfg.type;
    if ((t === "hl7" || t === "astm") && pushedListen(cfg)) {
      if (!(Number.isInteger(c.bind_port) && c.bind_port >= 1 && c.bind_port <= 65535)) e.push("connection/bind_port: must be a whole number from 1 to 65535");
      if (c.tls?.enabled && !c.tls.client_cert_ref) e.push("connection/tls: a listener needs the node certificate (client_cert_ref and client_key_ref)");
    } else if (t === "hl7" && (!c.host || !c.port)) e.push("connection: 'host' and 'port' are required in connect mode");
    else if (t === "astm" && c.transport === "tcp_connect" && (!c.host || !c.port)) e.push("connection: 'host' and 'port' are required");
    else if (t === "astm" && c.transport === "serial" && !c.serial?.device) e.push("connection/serial: 'device' is a required property");
    if (t === "sdc") (c.devices || []).forEach((d, i) => { if (!d.epr && !d.address) e.push(`connection/devices/${i}: give 'epr' or 'address'`); });
    if (t === "fhir") {
      if (!/^https?:\/\/[^\s?#]+$/.test(c.base_url || "")) e.push("connection/base_url: must be http(s)://host/path without ?query");
      const ids = new Set((cfg.acquisition?.searches || []).map((s0) => s0.id));
      if (!ids.size) e.push("acquisition/searches: at least one search is required");
      (cfg.points || []).forEach((p, i) => { if (!ids.has(p.address?.search)) e.push(`points/${i}/address/search: no search '${p.address?.search}'`); if (!p.address?.code) e.push(`points/${i}/address: 'code' is a required property`); });
    }
    const keyOf = {hl7: "code", astm: "test", sdc: "handle"}[t];
    if (keyOf) (cfg.points || []).forEach((p, i) => { if (!p.address?.[keyOf]) e.push(`points/${i}/address: '${keyOf}' is a required property`); });
    if (t === "sdc") (cfg.points || []).forEach((p, i) => { if (!(c.devices || []).some((d) => d.id === p.address?.device)) e.push(`points/${i}/address/device: unknown device '${p.address?.device}'`); });
    if (t === "hl7" || t === "astm") (cfg.points || []).forEach((p, i) => { if (p.address?.sender && !(c.senders || []).some((x) => x.id === p.address.sender)) e.push(`points/${i}/address/sender: unknown sender '${p.address.sender}'`); });
  }
  function medNotifications(sid, cfg, s, ms) {
    if (cfg.type !== "hl7" && cfg.type !== "sdc") return;
    if (medAccess(cfg).error) return;
    const on = cfg.type === "hl7" ? tachy(1, ms) : vital(0, "147842", ms) > 120;
    if (s.medAlarm !== undefined && on !== s.medAlarm) {
      const where = cfg.type === "hl7" ? "ICU^^Bed 2" : "ICU Bed 1 monitor", hr = cfg.type === "hl7" ? vital(1, "147842", ms) : vital(0, "147842", ms);
      event(sid, cfg.type === "hl7" ? "medical.alarm" : "medical.alert", on ? "high" : "info", on ? `${where}: HEART_RATE HIGH ${hr}` : `${where}: heart rate alarm ended`,
        {device: cfg.type === "hl7" ? medDevOf(cfg, {address: {}}) : (cfg.connection.devices.find((d) => !medAccess(cfg, d).error) || {}).id,
          attrs: cfg.type === "hl7" ? {code: "147842", location: "ICU^^Bed 2", priority: "PH", patient: BEDS[1].pseud} : {handle: "ac.hr.hi", priority: "Hi"}});
    }
    s.medAlarm = on;
  }

  // ------------------------------------------------------------------ buildings: KNX IP router (floor 3) and LON/IP router (building B)
  const BLD_TYPES = ["knx", "lon"];
  const KNXSIM = {host: "127.0.0.1", port: 13671, name: "Floor 3 KNX IP router", mcast: "224.0.23.12"};
  const kt = (ms) => (ms - t0) / 1000;
  // group address -> [name, dpt, value(ms), answers reads, source]
  const KNX_OBJ = {
    "1/1/1": ["Room 101 temperature", "9.001", (ms) => r(21.5 + 1.5 * Math.sin(kt(ms) / 120), 2), true, "1.1.11"],
    "1/1/2": ["Room 101 set point", "9.001", () => 22.0, true, "1.1.11"],
    "1/1/3": ["Room 101 HVAC mode", "20.102", (ms) => (Math.floor(kt(ms) / 240) % 2 === 0 ? 1 : 3), true, "1.1.11"],
    "1/1/4": ["Room 101 CO2", "9.008", (ms) => Math.round(650 + 150 * Math.sin(kt(ms) / 200)), true, "1.1.11"],
    "0/0/1": ["Office lights", "1.001", (ms) => Math.floor(kt(ms) / 20) % 2 === 0, true, "1.1.21"],
    "0/0/2": ["Office dimmer", "5.001", (ms) => 40 + 20 * (Math.floor(kt(ms) / 30) % 3), true, "1.1.21"],
    "2/1/1": ["Blinds position", "5.001", (ms) => (Math.floor(kt(ms) / 60) % 2 === 0 ? 0 : 74.9), true, "1.1.31"],
    "2/2/1": ["Window contact", "1.019", (ms) => Math.floor(kt(ms) / 45) % 4 === 3, true, "1.1.31"],
    "3/0/1": ["Floor energy", "13.013", (ms) => 128400 + Math.floor(kt(ms) / 6), true, "1.1.41"],
    "3/0/2": ["Floor power", "14.056", (ms) => r(4200 + 600 * Math.sin(kt(ms) / 90), 1), true, "1.1.41"],
    "4/0/1": ["Outdoor brightness", "9.004", (ms) => Math.round(18000 + 4000 * Math.sin(kt(ms) / 300)), true, "1.1.51"],
    "4/0/2": ["Wind speed", "9.005", (ms) => r(3.2 + 1.5 * Math.abs(Math.sin(kt(ms) / 50)), 1), false, "1.1.51"],
    "5/0/1": ["Floor name", "16.001", () => "Floor 3 East", true, "1.1.1"]};
  const DPT_SIZE = {1: "bit", 2: "bit", 3: "bit", 4: 1, 5: 1, 6: 1, 7: 2, 8: 2, 9: 2, 10: 3, 11: 3, 12: 4, 13: 4, 14: 4, 16: 14, 17: 1, 18: 1, 19: 8, 20: 1, 29: 8, 232: 3, 251: 6};
  const dptMain = (d) => Number(String(d || "").replace(/^DPS?T-/i, "").split(/[.-]/)[0]);
  const gaNorm = (g) => { const s = String(g ?? "").trim(); if (/^\d+$/.test(s)) { const n = Number(s); return `${n >> 11}/${(n >> 8) & 7}/${n & 255}`; }
    const p = s.split("/").map(Number); return p.length === 2 ? `${p[0]}/${p[1] >> 8}/${p[1] & 255}` : s; };
  function knxAccess(cfg) {
    const c = cfg.connection;
    if (c.mode === "routing") return (c.multicast_group || "224.0.23.12") === KNXSIM.mcast && Number(c.port || 3671) === 3671 ? {}
      : {error: {code: "CONN_TIMEOUT", message: `no telegrams on ${c.multicast_group}:${c.port || 3671} (in this demo the KNX IP routers use ${KNXSIM.mcast}:3671)`}};
    if (c.host !== KNXSIM.host || Number(c.port || 3671) !== KNXSIM.port) return {error: {code: "CONN_TIMEOUT", message: `${c.host}:${c.port || 3671}: no DESCRIPTION_RESPONSE (is this a KNX IP interface or router? In this demo it is ${KNXSIM.host}:${KNXSIM.port})`}};
    return {};
  }
  function knxDecodeFor(obj, dpt, ms) {
    const want = DPT_SIZE[dptMain(dpt)], have = DPT_SIZE[dptMain(obj[1])];
    if (want === undefined) return {v: null, q: 4, f: ["DPT_MISMATCH"]};
    if (want !== have) return {v: null, q: 4, f: ["DPT_MISMATCH"]};
    const v = obj[2](ms);
    if (dptMain(dpt) !== dptMain(obj[1])) return {v: typeof v === "number" ? v : 0, q: 192};     // same size, other type: a different reading
    return {v, q: 192};
  }
  function knxValue(cfg, p, ms) {
    const obj = KNX_OBJ[gaNorm(p.address?.group_address)];
    if (!obj) return {v: null, q: 0, f: ["NO_RESPONSE"]};
    const x = knxDecodeFor(obj, p.address.dpt, ms);
    if (x.q !== 192) return x;
    const dt = p.data_type, v = x.v;
    if (dt === "string") return {v: typeof v === "boolean" ? (v ? "on" : "off") : String(v), q: 192};
    if (dt === "bool") return typeof v === "boolean" ? {v, q: 192} : (v === 0 || v === 1) ? {v: Boolean(v), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (typeof v === "string") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "int" || dt === "enum") return Number.isInteger(Number(v)) ? {v: Number(v), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    return {v: Number(v), q: 192};
  }
  const knxGuess = (dpt, v) => { const m = dptMain(dpt); return m === 1 ? "1.001" : m === 5 ? "5.001" : m === 20 ? "5.001" : m === 9 ? "9.001" : m === 13 ? "13.001" : m === 14 ? "14.000" : m === 16 ? "16.001" : dpt; };
  function knxBrowse(cfg) {
    const ms = now();
    return {items: Object.entries(KNX_OBJ).map(([ga, o]) => {
      const g = knxGuess(o[1]), v = o[2](ms), dt = typeof v === "boolean" ? "bool" : typeof v === "string" ? "string" : [13, 12].includes(dptMain(g)) ? "int" : "float";
      const alt = dptMain(o[1]) === 9 ? ` · 7.001 = ${Math.round(v * 3)}` : dptMain(o[1]) === 14 ? " · 13.001 = 1166213530" : dptMain(o[1]) === 13 ? " · 14.000 = 0.0" : dptMain(o[1]) === 5 ? ` · 5.010 = ${Math.round(v * 2.55)}` : "";
      return {path: ga, name: ga, kind: "variable", has_children: false, address: {group_address: ga, dpt: g}, data_type: dt,
        info: {sample: String(v), source: o[4], telegram: "write", count: 1 + Math.floor(kt(ms) / 10), description: `from ${o[4]} · ${g} = ${v}${alt}`, ...(KNX_UNITS_MOCK[g] ? {unit: KNX_UNITS_MOCK[g]} : {})}};
    })};
  }
  const KNX_UNITS_MOCK = {"9.001": "°C", "5.001": "%", "14.000": ""};

  const LONSIM = {host: "127.0.0.1", port: 11628, domain: "4f"};
  const s16b = (v) => { const b = new DataView(new ArrayBuffer(2)); b.setInt16(0, Math.round(v)); return new Uint8Array(b.buffer); };
  const u16b = (v) => { const b = new DataView(new ArrayBuffer(2)); b.setUint16(0, Math.round(v)); return new Uint8Array(b.buffer); };
  const s32b = (v) => { const b = new DataView(new ArrayBuffer(4)); b.setInt32(0, Math.round(v)); return new Uint8Array(b.buffer); };
  const LON_NODES = [
    {id: "ahu-1", name: "AHU-1 controller", subnet: 1, node: 10, neuron: "0400aa000101", model: 24, nvs: [
      (ms) => s16b((16.5 + 1.2 * Math.sin(kt(ms) / 90)) * 100), (ms) => s16b((23 + 0.6 * Math.sin(kt(ms) / 150)) * 100),
      (ms) => Uint8Array.of(2 * (60 + 20 * (Math.floor(kt(ms) / 120) % 2)), 1), (ms) => Uint8Array.of(Math.floor(kt(ms) / 300) % 2 === 0 ? 3 : 1),
      (ms) => Uint8Array.of(Math.floor(kt(ms) / 200) % 3 ? 0 : 1), (ms) => s16b((35 + 15 * Math.sin(kt(ms) / 60)) / 0.005)]},
    {id: "meter-1", name: "Main meter", subnet: 1, node: 20, neuron: "0400aa000202", model: 32, nvs: [
      (ms) => u16b((48 + 6 * Math.sin(kt(ms) / 45)) * 10), (ms) => s32b((982400 + kt(ms) / 60) * 10), (ms) => s16b((230.4 + 1.5 * Math.sin(kt(ms) / 30)) * 10),
      () => u16b(500), (ms) => s16b((69.5 + 8 * Math.sin(kt(ms) / 45)) * 10)]},
    {id: "light-3-12", name: "Office light 3.12", subnet: 2, node: 5, neuron: "04a1b2c3d4e5", model: 49, nvs: [
      (ms) => Uint8Array.of(Math.floor(kt(ms) / 40) % 2 === 0 ? 200 : 0, Math.floor(kt(ms) / 40) % 2 === 0 ? 1 : 0),
      (ms) => u16b(420 + 80 * Math.sin(kt(ms) / 120)), (ms) => Uint8Array.of(Math.floor(kt(ms) / 40) % 2)]}];
  const dv = (b) => new DataView(b.buffer, b.byteOffset, b.byteLength);
  const sc16 = (k, inv) => (b) => { const x = dv(b).getInt16(0); if (inv !== undefined && x === inv) throw new Error("invalid"); return r(x * k, 6); };
  const uc16 = (k, off = 0) => (b) => r(dv(b).getUint16(0) * k + off, 6);
  const f32 = (b) => r(dv(b).getFloat32(0), 6);
  const SNVT_JS = {SNVT_temp_p: [2, sc16(0.01, 0x7FFF)], SNVT_temp: [2, uc16(0.1, -274)], SNVT_temp_f: [4, f32],
    SNVT_switch: [2, (b) => { const st = dv(b).getInt8(1); if (st === -1) throw new Error("invalid"); return {value: r(b[0] * 0.5, 1), state: st, on: Boolean(st)}; }],
    SNVT_lev_percent: [2, sc16(0.005, 0x7FFF)], SNVT_lev_cont: [1, (b) => r(b[0] * 0.5, 1)], SNVT_lev_disc: [1, (b) => b[0]], SNVT_hvac_mode: [1, (b) => b[0]],
    SNVT_occupancy: [1, (b) => dv(b).getInt8(0)], SNVT_amp: [2, sc16(0.1)], SNVT_amp_f: [4, f32], SNVT_volt: [2, sc16(0.1)], SNVT_volt_f: [4, f32],
    SNVT_power: [2, uc16(0.1)], SNVT_power_f: [4, f32], SNVT_power_kilo: [2, uc16(0.1)], SNVT_elec_kwh: [2, uc16(1)],
    SNVT_elec_kwh_l: [4, (b) => { const x = dv(b).getInt32(0); if (x === 0x7FFFFFFF) throw new Error("invalid"); return r(x * 0.1, 1); }], SNVT_elec_whr_f: [4, f32],
    SNVT_freq_hz: [2, uc16(0.1)], SNVT_press_p: [2, sc16(1)], SNVT_press_f: [4, f32], SNVT_flow: [2, uc16(1)], SNVT_flow_f: [4, f32], SNVT_lux: [2, uc16(1)],
    SNVT_ppm: [2, uc16(1)], SNVT_rpm: [2, uc16(1)], SNVT_count: [2, uc16(1)], SNVT_count_f: [4, f32],
    SNVT_state: [2, (b) => { const bits = dv(b).getUint16(0); const o = {bits}; for (let i = 0; i < 16; i++) o[`bit${i}`] = Boolean(bits & (0x8000 >> i)); return o; }],
    SNVT_time_stamp: [7, (b) => `${dv(b).getUint16(0)}-${String(b[2]).padStart(2, "0")}-${String(b[3]).padStart(2, "0")}T${String(b[4]).padStart(2, "0")}:${String(b[5]).padStart(2, "0")}:${String(b[6]).padStart(2, "0")}`],
    "raw:u8": [1, (b) => b[0]], "raw:s8": [1, (b) => dv(b).getInt8(0)], "raw:u16": [2, (b) => dv(b).getUint16(0)], "raw:s16": [2, (b) => dv(b).getInt16(0)],
    "raw:u32": [4, (b) => dv(b).getUint32(0)], "raw:s32": [4, (b) => dv(b).getInt32(0)], "raw:f32": [4, f32], "raw:hex": [0, (b) => Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("")]};
  const lonFieldDefault = {SNVT_switch: "value", SNVT_state: "bits"};
  function lonNode(d) { return LON_NODES.find((n) => (d.neuron_id && n.neuron === String(d.neuron_id).toLowerCase()) || (!d.neuron_id && n.subnet === Number(d.subnet) && n.node === Number(d.node))); }
  function lonAccess(cfg, dev) {
    const c = cfg.connection;
    if (!(c.routers || []).some((x) => x.host === LONSIM.host && Number(x.port || 1628) === LONSIM.port))
      return {error: {code: "CONN_TIMEOUT", message: `no response from the channel (in this demo the LON/IP router is ${LONSIM.host}:${LONSIM.port})`}};
    if (String(c.domain?.id || "").toLowerCase() !== LONSIM.domain) return {error: {code: "CONN_TIMEOUT", message: `${dev ? (dev.neuron_id ? `neuron ${dev.neuron_id}` : `subnet ${dev.subnet} node ${dev.node}`) : "the devices"}: no response after ${(c.retries ?? 2) + 1} attempt(s) (in this demo the domain is ${LONSIM.domain})`}};
    if (dev && !lonNode(dev)) return {error: {code: "CONN_TIMEOUT", message: `${dev.neuron_id ? `neuron ${dev.neuron_id}` : `subnet ${dev.subnet} node ${dev.node}`}: no response after ${(c.retries ?? 2) + 1} attempt(s)`}};
    return {};
  }
  function lonDecode(type, bytes, field) {
    const t = SNVT_JS[type];
    if (!t) return {v: null, q: 4, f: ["TYPE_SIZE"]};
    if (t[0] && t[0] !== bytes.length) return {v: null, q: 4, f: ["TYPE_SIZE"]};
    try { let v = t[1](bytes); if (v && typeof v === "object") v = v[field || lonFieldDefault[type]]; return {v, q: 192}; } catch (e) { return {v: null, q: 0, f: ["INVALID"]}; }
  }
  function lonValue(cfg, p, ms) {
    const d = (cfg.connection.devices || []).find((x) => x.id === p.address?.device), n = d && lonNode(d);
    if (!n) return {v: null, q: 24};
    const fn = n.nvs[Number(p.address.index)];
    if (!fn) return {v: null, q: 4, f: ["NV_NOT_FOUND"]};
    const x = lonDecode(p.address.type, fn(ms), p.address.field);
    if (x.q !== 192) return x;
    const dt = p.data_type, v = x.v;
    if (dt === "string") return {v: String(v), q: 192};
    if (dt === "bool") return typeof v === "boolean" ? {v, q: 192} : (v === 0 || v === 1) ? {v: Boolean(v), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (typeof v === "string") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "int" || dt === "enum") return Number.isInteger(Number(v)) ? {v: Number(v), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    return {v: Number(v), q: 192};
  }
  function lonBrowse(cfg, args) {
    const acc = lonAccess(cfg);
    if (acc.error) return {error: acc.error};
    const devs = cfg.connection.devices || [], path = String(args.path || ""), ms = now();
    if (!path) return {items: devs.map((d) => { const n = lonNode(d);
      return {path: d.id, name: d.name || d.id, kind: "folder", has_children: Boolean(n), info: {address: d.neuron_id ? `neuron ${d.neuron_id}` : `subnet ${d.subnet} node ${d.node}`,
        ...(n ? {node_state: "configured, online", model_number: n.model} : {error: "no response after 3 attempt(s)"})}}; })};
    const d = devs.find((x) => x.id === path.split(">")[0]), n = d && lonNode(d);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
    if (!n) return {error: {code: "CONN_TIMEOUT", message: `${d.id}: no response`}};
    return {items: n.nvs.map((fn, i) => { const b = fn(ms), typ = {1: "raw:u8", 2: "raw:s16", 4: "raw:s32"}[b.length] || "raw:hex", raw = lonDecode(typ, b).v;
      const fits = ["SNVT_temp_p", "SNVT_switch", "SNVT_lev_percent", "SNVT_power", "SNVT_count", "SNVT_temp_f", "SNVT_elec_kwh_l", "SNVT_hvac_mode", "SNVT_occupancy"]
        .filter((t) => SNVT_JS[t][0] === b.length).map((t) => [t, lonDecode(t, b)]).filter(([, x]) => x.q === 192).map(([t, x]) => `${t} = ${x.v}`);
      return {path: `${d.id}/${i}`, name: `NV ${i}`, kind: "variable", has_children: false, address: {device: d.id, index: i, type: typ}, data_type: typ === "raw:hex" ? "string" : "int",
        info: {bytes: b.length, raw: Array.from(b, (x) => x.toString(16).padStart(2, "0")).join(""), sample: String(raw), type: `${b.length} byte(s)`,
          description: fits.slice(0, 4).join(" · ") || "no SNVT of this size in the list: use raw", candidates: fits}}; })};
  }
  async function bldTest(cfg) {
    await sleep(rnd(200, 500));
    if (cfg.type === "knx") {
      const e = knxAccess(cfg).error;
      if (e) { await sleep(800); return {devices: [{id: "bus", ok: false, latency_ms: 3000, error: e}]}; }
      if (cfg.connection.mode === "routing") return {devices: [{id: "bus", ok: true, latency_ms: 3001, info: {mode: "routing", multicast: `${KNXSIM.mcast}:3671`, telegrams: 9, group_addresses: 7, secure_frames: 0}}]};
      return {devices: [{id: "bus", ok: true, latency_ms: r(rnd(2, 9), 1), info: {mode: "tunnelling", medium: "KNX IP", programming_mode: false, individual_address: "1.1.0",
        serial: "00fa12345678", multicast: KNXSIM.mcast, mac: "02:00:c0:a8:01:05", name: KNXSIM.name, services: {core: 2, "device management": 2, tunnelling: 2, routing: 2}, tunnel_address: "1.1.251"}}]};
    }
    return {devices: (cfg.connection.devices || []).map((d) => { const e = lonAccess(cfg, d).error, n = lonNode(d);
      return e ? {id: d.id, ok: false, latency_ms: r(((cfg.connection.response_timeout_ms ?? 2000) * ((cfg.connection.retries ?? 2) + 1)), 1), error: e}
        : {id: d.id, ok: true, latency_ms: r(rnd(3, 12), 1), info: {node_state: "configured, online", online: true, reset_cause: "power-up reset", version: 16, error_log: 0,
          model_number: n.model, transmission_errors: 0, transaction_timeouts: 2, receive_transaction_full: 0, lost_messages: 0, missed_messages: 1,
          responded_from: `subnet ${n.subnet} node ${n.node}`, nv0_bytes: n.nvs[0](now()).length}}; })};
  }
  function validateBuilding(cfg, e) {
    const c = cfg.connection || {};
    if (cfg.type === "knx") {
      if ((c.mode || "tunnel") === "tunnel" && !c.host) e.push("connection: 'host' is required for tunnelling (the KNX IP interface)");
      (cfg.points || []).forEach((p, i) => {
        if (!/^([0-9]|[12][0-9]|3[01])\/[0-7]\/([0-9]{1,2}|1[0-9]{2}|2[0-4][0-9]|25[0-5])$/.test(gaNorm(p.address?.group_address))) e.push(`points/${i}/address/group_address: '${p.address?.group_address}' is not a group address (main/middle/sub, e.g. 1/2/3)`);
        if (!DPT_SIZE[dptMain(p.address?.dpt)]) e.push(`${p.tag_id}: datapoint type ${p.address?.dpt} is not supported`);
        else if ([4, 10, 11, 16, 19, 232, 251].includes(dptMain(p.address.dpt)) && p.data_type !== "string") e.push(`${p.tag_id}: DPT ${p.address.dpt} is text: use data type 'string'`);
      });
    }
    if (cfg.type === "lon") {
      const ids = new Set((c.devices || []).map((d) => d.id));
      if (!/^([0-9a-fA-F]{2}|[0-9a-fA-F]{6}|[0-9a-fA-F]{12})?$/.test(c.domain?.id || "")) e.push("connection/domain/id: a domain ID has 0, 1, 3 or 6 bytes (hex)");
      (c.devices || []).forEach((d, i) => { if (!(d.subnet && d.node) && !/^[0-9a-fA-F]{12}$/.test(d.neuron_id || "")) e.push(`connection/devices/${i}: give subnet and node, or the Neuron ID`);
        if (!d.neuron_id && Number(d.subnet) === Number(c.domain?.subnet) && Number(d.node) === Number(c.domain?.node)) e.push(`connection/devices: ${d.id} has the edge node's own address (subnet ${d.subnet} node ${d.node})`); });
      (cfg.points || []).forEach((p, i) => {
        if (!ids.has(p.address?.device)) e.push(`${p.tag_id}: unknown device '${p.address?.device}'`);
        if (!SNVT_JS[p.address?.type]) e.push(`${p.tag_id}: type ${p.address?.type} is not supported (use a SNVT listed in the documentation or raw:...)`);
        if (!Number.isInteger(Number(p.address?.index))) e.push(`points/${i}/address/index: must be a whole number from 0 to 4095`);
        if ((p.address?.type === "SNVT_time_stamp" || p.address?.type === "raw:hex") && p.data_type !== "string") e.push(`${p.tag_id}: ${p.address.type} is text: use data type 'string'`);
      });
    }
  }

  // ------------------------------------------------------------------ PLCs: EtherNet/IP (ControlLogix, SLC 5/05, PowerFlex) and PROFINET devices
  const PLC_TYPES = ["enip", "profinet"];
  const pt = (ms) => (ms - t0) / 1000;
  const ENIPSIM = {
    clx: {host: "10.20.1.10", port: 44818, slot: 0, kind: "logix", vendor: "Rockwell Automation", product: "1756-L83E/B LOGIX5583E", device_type: "Programmable Logic Controller", revision: "33.11", serial: 0x60a1b2c3, product_code: 166},
    slc: {host: "10.20.1.20", port: 44818, kind: "pccc", vendor: "Rockwell Automation", product: "1747-L551/C SLC 5/05", device_type: "Programmable Logic Controller", revision: "3.30", serial: 0x0041f2e7, product_code: 90},
    vfd: {host: "10.20.1.31", port: 44818, kind: "cip", vendor: "Rockwell Automation", product: "PowerFlex 525 2P 480V 5HP", device_type: "AC Drive", revision: "6.1", serial: 0xc05a1177, product_code: 9},
    m850: {host: "10.20.1.40", port: 44818, kind: "logix", vendor: "Rockwell Automation", product: "2080-LC50-24QWB Micro850", device_type: "Programmable Logic Controller", revision: "21.11", serial: 0x8850aa01, product_code: 197}};
  const ENIP_UDT = {Speed: "REAL", Hours: "DINT", Running: "BOOL", Fault: "BOOL"};
  function clxTags(ms) {
    const t = pt(ms), pump = (k) => ({Speed: r(1450 + 10 * k + 15 * Math.sin(t / 20 + k), 1), Hours: 9000 + k + Math.floor(t / 3600), Running: k !== 2, Fault: k === 2});
    return {
      Tank_Level: ["REAL", r(62.5 + 7.5 * Math.sin(t / 60), 3)], Line_Pressure: ["REAL", r(4.2 + 0.3 * Math.sin(t / 25), 3)],
      Batch_Count: ["DINT", 1200 + Math.floor(t / 10)], Status_Word: ["DINT", 0b10100101], Motor_Running: ["BOOL", Math.floor(t / 30) % 2 === 0],
      Temps: ["REAL", Array.from({length: 10}, (_, k) => r(20 + k + Math.sin(t / 40 + k), 2))], Product_Name: ["STRING", "Crude blend A"],
      Pump1: ["PUMP_UDT", {...pump(0), Speed: r(1480 + 15 * Math.sin(t / 20), 1), Hours: 18234 + Math.floor(t / 3600), Running: true, Fault: false}],
      Pumps: ["PUMP_UDT", [0, 1, 2].map(pump)],
      "Program:MainProgram": ["program", {Step: ["DINT", Math.floor(t / 15) % 8], Flow_Rate: ["REAL", r(118 + 6 * Math.sin(t / 35), 2)], Valve_Open: ["BOOL", true]}]};
  }
  function m850Tags(ms) {
    const t = pt(ms);
    return {Level_Pct: ["REAL", r(48 + 12 * Math.sin(t / 80), 2)], Pump_Run: ["BOOL", Math.floor(t / 45) % 2 === 0], Cycle_Count: ["DINT", 5400 + Math.floor(t / 20)]};
  }
  function slcFiles(ms) {
    const t = pt(ms);
    return {N7: [Math.floor(t / 5) % 32768, 12, 340, 7 + Math.floor(t / 60) % 3, 0], F8: [r(38.5 + 2 * Math.sin(t / 50), 2), r(152.4 + 5 * Math.sin(t / 70), 2), 0.75],
      B3: [Math.floor(t / 30) % 2 ? 0b100101 : 0b000101, 0], T4: [{ACC: Math.floor(t * 10) % 3000, PRE: 3000}], C5: [{ACC: 1440 + Math.floor(t / 30), PRE: 9999}],
      S2: [0, 0x1e], L9: [86400 + Math.floor(t)], ST10: ["WELL-07 GAS"], O0: [0b0101], I1: [0b1100]};
  }
  const simOf = (d) => Object.values(ENIPSIM).find((x) => x.host === String(d?.host || "").trim() && Number(d.port || 44818) === x.port);
  function enipAccess(cfg, d) {
    const x = simOf(d);
    if (!x) return {error: {code: "CONN_TIMEOUT", message: `${d.host}:${d.port || 44818}: no answer to RegisterSession (in this demo: ControlLogix ${ENIPSIM.clx.host} slot 0, SLC ${ENIPSIM.slc.host}, PowerFlex ${ENIPSIM.vfd.host}, Micro850 ${ENIPSIM.m850.host})`}};
    if (x === ENIPSIM.clx && d.slot !== undefined && d.slot !== null && Number(d.slot) !== 0) return {error: {code: "CONN_REFUSED", message: `no module in slot ${d.slot} answers (path destination unknown); the controller is in slot 0`}};
    return {sim: x};
  }
  function enipTagValue(x, tag, ms) {
    const tags = x === ENIPSIM.clx ? clxTags(ms) : m850Tags(ms);
    const m = String(tag || "").match(/^(Program:[A-Za-z_]\w*\.)?([A-Za-z_]\w*)(?:\[(\d+)\])?((?:\.[A-Za-z_]\w*)?)((?:\.\d{1,2})?)$/);
    if (!m) return {f: ["NOT_FOUND"]};
    let entry = m[1] ? (tags[m[1].slice(0, -1)]?.[1] || {})[m[2]] : tags[m[2]];
    if (!entry) return {f: ["NOT_FOUND"]};
    let [type, v] = entry;
    if (m[3] !== undefined) { if (!Array.isArray(v) || Number(m[3]) >= v.length) return {f: ["NOT_FOUND"]}; v = v[Number(m[3])]; }
    else if (Array.isArray(v)) return {f: ["STRUCTURE"]};
    if (type === "PUMP_UDT") { const mem = m[4].slice(1); if (!mem) return {f: ["STRUCTURE"]}; if (!(mem in ENIP_UDT)) return {f: ["NOT_FOUND"]}; type = ENIP_UDT[mem]; v = v[mem]; }
    else if (m[4]) return {f: ["NOT_FOUND"]};
    if (m[5]) { if (!["DINT", "INT", "SINT"].includes(type)) return {f: ["TYPE_MISMATCH"]}; return {type: "BOOL", v: Boolean((v >> Number(m[5].slice(1))) & 1)}; }
    return {type, v};
  }
  function pcccValue(addr, ms) {
    const m = String(addr || "").toUpperCase().match(/^(ST|[NFBTCSOILR])(\d*):(\d+)(?:\.(ACC|PRE|LEN|POS))?(?:\/(\d+))?$/);
    if (!m) return {f: ["NOT_FOUND"]};
    const file = m[1] + (m[2] || {O: "0", I: "1", S: "2"}[m[1]] || ""), el = slcFiles(ms)[file]?.[Number(m[3])];
    if (el === undefined) return {f: ["NOT_FOUND"]};
    let v = typeof el === "object" ? el[m[4] || "ACC"] : el;
    if (m[5] !== undefined) return {type: "BOOL", v: Boolean((v >> Number(m[5])) & 1)};
    return {type: m[1] === "F" ? "REAL" : m[1] === "ST" ? "STRING" : m[1] === "L" ? "DINT" : "INT", v};
  }
  function cipAttr(x, a, ms) {
    const t = pt(ms);
    if (Number(a.class) === 1 && Number(a.instance) === 1) {
      const id = {1: 1, 2: x.kind === "cip" ? 2 : 14, 3: x.product_code, 4: Number(x.revision.split(".")[0]) | (Number(x.revision.split(".")[1]) << 8), 5: 0x0060, 6: x.serial, 7: x.product};
      if (!(Number(a.attribute) in id)) return {f: ["NOT_FOUND"]};
      return {v: id[Number(a.attribute)], type: Number(a.attribute) === 7 ? "SHORT_STRING" : "UDINT"};
    }
    if (x === ENIPSIM.vfd && Number(a.class) === 0x0F && Number(a.attribute) === 1) {
      const par = {1: Math.round(5000 + 200 * Math.sin(t / 30)), 3: Math.round(410 + 40 * Math.sin(t / 30)), 7: 4600, 14: 0x0101};
      return Number(a.instance) in par ? {v: par[Number(a.instance)], type: "UINT"} : {f: ["NOT_FOUND"]};
    }
    return {f: ["NOT_FOUND"]};
  }
  const PN_SIM = [
    {name: "et200sp-tank1", mac: "28:63:36:5a:10:01", ip: "192.168.0.11", vendor: "Siemens", vendor_id: 0x002A, device_id: 0x0313, type: "ET200SP", role: "IO device",
      order: "6ES7155-6AU01-0BN0", serial: "S C-K6PN12345", hw: 3, sw: "V4.2.1", diag: (ms) => (pt(ms) % 180 >= 120 ? [{slot: 2, subslot: 1, text: "slot 2.1 channel 3: line break", m: "fault"}] : [])},
    {name: "g120-pump1", mac: "28:63:36:5a:20:02", ip: "192.168.0.21", vendor: "Siemens", vendor_id: 0x002A, device_id: 0x0505, type: "SINAMICS G120", role: "IO device",
      order: "6SL3246-0BA22-1FA0", serial: "XA-J81234567", hw: 1, sw: "V4.7.13", diag: () => [{slot: 1, subslot: 1, text: "slot 1.1: threshold warning", m: "maintenance required"}]},
    {name: "cpx-valves-2", mac: "00:0e:f0:3c:22:17", ip: "192.168.0.31", vendor: "Festo", vendor_id: 0x0115, device_id: 0x0010, type: "CPX-FB33", role: "IO device",
      order: "548755", serial: "O209A1234", hw: 2, sw: "V2.0.3", diag: () => []},
    {name: "", mac: "02:00:5e:00:00:07", ip: "0.0.0.0", vendor: "rt-labs", vendor_id: 0x0263, device_id: 0x0001, type: "DEVICE", role: "IO device", order: "", serial: "", hw: 0, sw: "V0.0.0", diag: () => []}];
  const PNSIM = {iface: "eth1"};
  const pnDev = (nos) => PN_SIM.find((x) => x.name && x.name === String(nos || "").toLowerCase());
  function pnAccess(cfg, d) {
    if ((cfg.connection.interface || "") !== PNSIM.iface) return {error: {code: "CONN_TIMEOUT", message: `no PROFINET device answered DCP Identify on ${cfg.connection.interface || "?"} (in this demo the PROFINET interface is ${PNSIM.iface})`}};
    if (d && !pnDev(d.name_of_station)) return {error: {code: "CONN_TIMEOUT", message: `'${d.name_of_station}' does not answer DCP Identify on ${PNSIM.iface} (devices that answered: ${PN_SIM.filter((x) => x.name).map((x) => x.name).join(", ")}; 1 without a name)`}};
    return {};
  }
  function pnRaw(x, a, ms) {
    const ds = x.diag(ms).filter((g) => (a.slot === undefined || g.slot === Number(a.slot)) && (a.subslot === undefined || g.subslot === Number(a.subslot)));
    return {online: true, name_of_station: x.name, ip_address: x.ip, mac_address: x.mac, vendor_id: x.vendor_id, device_id: x.device_id, vendor: x.vendor,
      type_of_station: x.type, device_role: x.role, order_id: x.order, serial_number: x.serial, hardware_revision: x.hw, software_revision: x.sw, revision_counter: 3,
      profile_id: 0xF600, diagnosis_count: ds.length, diagnosis_active: ds.some((g) => g.m === "fault"), maintenance_required: ds.some((g) => g.m !== "fault"),
      diagnosis_text: ds.map((g) => g.text).join("; ")}[a.value];
  }
  function plcConvert(dt, v, type) {
    if (v === undefined) return {v: null, q: 4, f: ["NOT_FOUND"]};
    if (dt === "string") return {v: typeof v === "boolean" ? String(v) : String(v), q: 192};
    if (typeof v === "string") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "bool") return typeof v === "boolean" ? {v, q: 192} : (v === 0 || v === 1) ? {v: Boolean(v), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    if (dt === "int" || dt === "enum") return Number.isInteger(Number(v)) ? {v: Number(v), q: 192} : type === "REAL" ? {v: Math.round(v), q: 192} : {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    return {v: Number(v), q: 192};
  }
  function plcValue(cfg, p, ms) {
    const a = p.address || {};
    if (cfg.type === "profinet") {
      const d = (cfg.connection.devices || []).find((x) => x.id === a.device), x = d && pnDev(d.name_of_station);
      if (a.value === "online") return {v: Boolean(x) && !pnAccess(cfg).error, q: 192};
      if (!x) return {v: null, q: 24};
      return plcConvert(p.data_type, pnRaw(x, a, ms));
    }
    const d = (cfg.connection.devices || []).find((x) => x.id === a.device), x = d && enipAccess(cfg, d).sim;
    if (!x) return {v: null, q: 24};
    const kind = d.kind || "logix";
    const got = kind === "pccc" ? (x === ENIPSIM.slc ? pcccValue(a.pccc, ms) : {f: ["NOT_SUPPORTED"]}) : kind === "cip" ? cipAttr(x, a, ms)
      : x.kind === "logix" ? enipTagValue(x, a.tag, ms) : {f: ["NOT_SUPPORTED"]};
    if (got.f) return {v: null, q: 4, f: got.f};
    return plcConvert(p.data_type, got.v, got.type);
  }
  function plcReachable(cfg, d) {
    if (cfg.type === "profinet") return true;                         // offline devices are values ('online' false), not a lost connection
    return !enipAccess(cfg, d).error;
  }
  const dtOf = (t) => t === "BOOL" ? "bool" : ["REAL", "LREAL"].includes(t) ? "float" : /STRING/.test(t) ? "string" : "int";
  function enipBrowse(cfg, args) {
    const ds = cfg.connection.devices || [], path = String(args.path || ""), ms = now();
    if (!path) {
      const items = ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {host: d.host, kind: d.kind || "logix", ...(d.slot !== undefined ? {slot: d.slot} : {})}}));
      if (args.address) {
        const known = new Set(ds.map((d) => d.host)), target = String(args.address);
        const answer = /^(broadcast|<broadcast>|10\.20\.1\.255|255\.255\.255\.255)$/.test(target) ? Object.values(ENIPSIM) : Object.values(ENIPSIM).filter((x) => x.host === target);
        for (const x of answer.filter((y) => !known.has(y.host))) {
          const id = `${x.kind === "cip" ? "dev" : "plc"}-${x.host.replace(/\./g, "-")}`;
          items.push({path: `new:${x.host}`, name: x.product, kind: "folder", has_children: false, info: {host: x.host, vendor: x.vendor, device_type: x.device_type, revision: x.revision, serial: x.serial, found: true},
            device_entry: {id, host: x.host, kind: x.kind, name: x.product}});
        }
      }
      return {items};
    }
    const [devId, ...restParts] = path.split("/"), rest = restParts.join("/"), d = ds.find((x) => x.id === devId);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${devId}'`}};
    const acc = enipAccess(cfg, d);
    if (acc.error) return {error: acc.error};
    const x = acc.sim, kind = d.kind || "logix", leaf = (full, name, type, v) => ({path: `${devId}/${full}`, name, kind: "variable", has_children: false,
      address: {device: devId, tag: full}, data_type: dtOf(type), info: {type, sample: String(v)}});
    if (kind === "pccc") {
      if (x !== ENIPSIM.slc) return {error: {code: "NOT_SUPPORTED", message: `${d.host} does not answer PCCC (it is a ${x.product}: use kind 'logix' or 'cip')`}};
      const probes = ["N7:0", "N7:1", "N7:2", "N7:3", "F8:0", "F8:1", "B3:0", "T4:0.ACC", "T4:0.PRE", "C5:0.ACC", "S:1", "I:0", "O:0", "N10:0", "N11:0", "F12:0", "L9:0", "ST9:0", "ST10:0"];
      return {items: probes.map((a) => [a, pcccValue(a, ms)]).filter(([, v]) => !v.f).map(([a, v]) => ({path: `${devId}/${a}`, name: a, kind: "variable", has_children: false,
        address: {device: devId, pccc: a}, data_type: dtOf(v.type), info: {type: v.type, sample: String(v.v)}})),
        note: "SLC / MicroLogix files that answer at element 0; add any other address (N7:25, B3:4/7 …) by hand"};
    }
    if (kind === "cip") {
      const attrs = [[1, "Vendor ID", "UINT"], [2, "Device type", "UINT"], [3, "Product code", "UINT"], [5, "Status", "WORD"], [6, "Serial number", "UDINT"], [7, "Product name", "SHORT_STRING"]];
      return {items: attrs.map(([at, name, t]) => ({path: `${devId}/1/1/${at}`, name: `Identity › ${name}`, kind: "variable", has_children: false,
        address: {device: devId, class: 1, instance: 1, attribute: at, cip_type: t}, data_type: t.includes("STRING") ? "string" : "int", info: {type: t, sample: String(cipAttr(x, {class: 1, instance: 1, attribute: at}, ms).v)}})),
        note: "Other objects (drive parameters class 0x0F, assemblies class 0x04 …): add class / instance / attribute from the device's EDS or manual"};
    }
    if (x.kind !== "logix") return {error: {code: "NOT_SUPPORTED", message: `${d.host} has no Logix tag list (it is a ${x.product}: use kind '${x.kind}')`}};
    const tags = x === ENIPSIM.clx ? clxTags(ms) : m850Tags(ms), items = [];
    const addTag = (full, name, type, v) => {
      if (Array.isArray(v)) items.push({path: `${devId}/${full}[]`, name: `${name}[${v.length}]`, kind: "folder", has_children: true, info: {type: `${type}[${v.length}]`}});
      else if (type === "PUMP_UDT") items.push({path: `${devId}/${full}`, name, kind: "folder", has_children: true, info: {type}});
      else items.push(leaf(full, name, type, v));
    };
    if (!rest || (rest.startsWith("Program:") && !rest.includes("."))) {
      const scope = rest ? tags[rest]?.[1] || {} : tags;
      for (const [name, [type, v]] of Object.entries(scope)) {
        if (type === "program") { items.push({path: `${devId}/${name}`, name, kind: "folder", has_children: true, info: {type: "program"}}); continue; }
        addTag(rest ? `${rest}.${name}` : name, name, type, v);
      }
      return {items};
    }
    if (rest.endsWith("[]")) {
      const base = rest.slice(0, -2), [type, arr] = tags[base] || [];
      if (!Array.isArray(arr)) return {error: {code: "ADDR_INVALID", message: `'${base}' is not an array`}};
      arr.forEach((v, i) => type === "PUMP_UDT" ? items.push({path: `${devId}/${base}[${i}]`, name: `${base}[${i}]`, kind: "folder", has_children: true, info: {type}}) : items.push(leaf(`${base}[${i}]`, `${base}[${i}]`, type, v)));
      return {items};
    }
    const got = enipTagValue(x, `${rest}.Speed`, ms);
    if (got.f) return {error: {code: "ADDR_INVALID", message: `'${rest}' is not a structure`}};
    for (const [mem, t] of Object.entries(ENIP_UDT)) items.push(leaf(`${rest}.${mem}`, mem, t, enipTagValue(x, `${rest}.${mem}`, ms).v));
    return {items};
  }
  function pnBrowse(cfg, args) {
    const acc = pnAccess(cfg);
    if (acc.error) return {error: acc.error};
    const ds = cfg.connection.devices || [], path = String(args.path || ""), ms = now();
    if (!path) {
      const known = new Set(ds.map((d) => String(d.name_of_station).toLowerCase()));
      const items = ds.map((d) => { const x = pnDev(d.name_of_station);
        return {path: d.id, name: d.name || d.name_of_station, kind: "folder", has_children: true, info: {name_of_station: d.name_of_station, online: Boolean(x), ...(x ? {ip: x.ip, vendor: x.vendor, type_of_station: x.type} : {})}}; });
      for (const x of PN_SIM.filter((y) => !known.has(y.name))) {
        items.push({path: `new:${x.name || x.mac}`, name: x.name || `(no name) ${x.mac}`, kind: "folder", has_children: Boolean(x.name),
          info: {ip: x.ip, mac: x.mac, vendor: x.vendor, device_id: `0x${x.device_id.toString(16).padStart(4, "0")}`, type_of_station: x.type, role: x.role, found: true},
          ...(x.name ? {device_entry: {id: x.name, name_of_station: x.name, name: x.type}} : {})});
      }
      return {items};
    }
    const isNew = path.startsWith("new:"), d = isNew ? {id: path.slice(4), name_of_station: path.slice(4)} : ds.find((y) => y.id === path), x = d && pnDev(d.name_of_station);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
    if (!x) return {error: {code: "CONN_TIMEOUT", message: `'${d.name_of_station}' does not answer DCP Identify`}};
    const VALS = ["online", "name_of_station", "ip_address", "mac_address", "vendor_id", "device_id", "vendor", "type_of_station", "device_role", "order_id", "serial_number",
      "hardware_revision", "software_revision", "revision_counter", "profile_id", "diagnosis_count", "diagnosis_active", "maintenance_required", "diagnosis_text"];
    const DCP = new Set(VALS.slice(0, 9)), IM = new Set(VALS.slice(9, 15)), BOOLS = new Set(["online", "diagnosis_active", "maintenance_required"]), INTS = new Set(["vendor_id", "device_id", "hardware_revision", "revision_counter", "profile_id", "diagnosis_count"]);
    return {items: VALS.map((v) => ({path: `${path}/${v}`, name: v.replace(/_/g, " "), kind: "variable", has_children: false, address: {device: d.id, value: v},
      data_type: BOOLS.has(v) ? "bool" : INTS.has(v) ? "int" : "string", info: {sample: String(pnRaw(x, {value: v}, ms)), source: DCP.has(v) ? "DCP" : IM.has(v) ? "I&M0" : "diagnosis"},
      ...(isNew ? {device_entry: {id: d.id, name_of_station: d.name_of_station}} : {})}))};
  }
  async function plcTest(cfg) {
    await sleep(rnd(300, 700));
    const ms = now();
    if (cfg.type === "profinet") {
      if (pnAccess(cfg).error) await sleep(1200);
      return {devices: (cfg.connection.devices || []).map((d) => { const e = pnAccess(cfg, d).error, x = pnDev(d.name_of_station);
        return e ? {id: d.id, ok: false, latency_ms: r((cfg.connection.identify_timeout_s ?? 2) * 1000, 1), error: e}
          : {id: d.id, ok: true, latency_ms: r(rnd(1200, 2000), 1), info: {ip: x.ip, mac: x.mac, vendor: x.vendor, device_id: `0x${x.device_id.toString(16).padStart(4, "0")}`,
            type_of_station: x.type, role: x.role, order_id: x.order, serial_number: x.serial, software_revision: x.sw, diagnosis: x.diag(ms).map((g) => g.text).length ? x.diag(ms).map((g) => g.text) : "none"}}; })};
    }
    return {devices: (cfg.connection.devices || []).map((d) => { const a = enipAccess(cfg, d), x = a.sim;
      if (a.error) return {id: d.id, ok: false, latency_ms: a.error.code === "CONN_TIMEOUT" ? (cfg.acquisition?.request_timeout_ms ?? 3000) : r(rnd(3, 8), 1), error: a.error};
      const info = {product: x.product, vendor: x.vendor, device_type: x.device_type, revision: x.revision, serial: x.serial, product_code: x.product_code,
        route: d.slot !== undefined && d.slot !== null ? `backplane slot ${d.slot}` : "direct"};
      if ((d.kind || "logix") === "logix") {
        if (x.kind === "logix") { const tags = x === ENIPSIM.clx ? clxTags(ms) : m850Tags(ms);
          Object.assign(info, {controller_tags: Object.values(tags).filter(([t]) => t !== "program").length, programs: Object.values(tags).filter(([t]) => t === "program").length}); }
        else info.tag_list = "not available (service not supported: 0x08)";
      }
      return {id: d.id, ok: true, latency_ms: r(rnd(2, 9), 1), info}; })};
  }
  function validatePlc(cfg, e) {
    const c = cfg.connection || {}, ids = new Set((c.devices || []).map((d) => d.id));
    if (cfg.type === "enip") {
      (c.devices || []).forEach((d, i) => { if (!d.host) e.push(`connection/devices/${i}: 'host' is a required property`); if (d.slot !== undefined && (d.kind || "logix") !== "logix") e.push(`connection/devices/${i}: a slot is only for Logix controllers in a chassis`); });
      (cfg.points || []).forEach((p, i) => { const a = p.address || {}, d = (c.devices || []).find((x) => x.id === a.device), kind = d?.kind || "logix";
        if (!d) { e.push(`${p.tag_id}: unknown device '${a.device}'`); return; }
        if (kind === "logix" && !/^(Program:[A-Za-z_]\w*\.)?[A-Za-z_]\w*(\[[0-9, ]+\])?(\.([A-Za-z_]\w*(\[[0-9, ]+\])?|[0-9]{1,2}))*$/.test(a.tag || "")) e.push(`points/${i}/address/tag: '${a.tag || ""}' is not a Logix tag name`);
        if (kind === "pccc" && !/^(ST|[NFBTCSOILR])[0-9]{0,3}:[0-9]{1,3}(\.(PRE|ACC|LEN|POS))?(\/[0-9]{1,2})?$/i.test(a.pccc || "")) e.push(`points/${i}/address/pccc: '${a.pccc || ""}' is not a data-file address (N7:0, F8:3, B3:0/5, T4:0.ACC)`);
        if (kind === "cip" && !(Number.isInteger(a.class) && Number.isInteger(a.instance) && Number.isInteger(a.attribute))) e.push(`points/${i}/address: a CIP device needs class, instance and attribute`); });
    }
    if (cfg.type === "profinet") {
      if (!/^[A-Za-z0-9_.:@-]+$/.test(c.interface || "")) e.push("connection/interface: the network interface on the PROFINET segment is required (e.g. eth1)");
      (c.devices || []).forEach((d, i) => { if (!/^[a-z0-9][a-z0-9.-]*$/.test(d.name_of_station || "")) e.push(`connection/devices/${i}/name_of_station: '${d.name_of_station || ""}' is not a NameOfStation (lower case letters, digits, dots and dashes)`); });
      (cfg.points || []).forEach((p) => { if (!ids.has(p.address?.device)) e.push(`${p.tag_id}: unknown device '${p.address?.device}'`); });
    }
  }
  function plcNotifications(sid, cfg, s, ms) {
    if (cfg.type !== "profinet" || cfg.connection.diagnosis_events === false || pnAccess(cfg).error) return;
    s.pnDiag = s.pnDiag || {};
    for (const d of cfg.connection.devices || []) {
      const x = pnDev(d.name_of_station);
      if (!x) continue;
      const now_ = new Set(x.diag(ms).map((g) => g.text)), was = s.pnDiag[d.id];
      if (was) {
        for (const g of x.diag(ms)) if (!was.has(g.text)) event(sid, "profinet.diagnosis", g.m === "fault" ? "high" : "low", `${x.name} ${g.text} appears${g.m === "fault" ? "" : ` (${g.m})`}`, {device: d.id, attrs: {slot: g.slot, subslot: g.subslot, maintenance: g.m, appears: true}});
        for (const t of was) if (!now_.has(t)) event(sid, "profinet.diagnosis", "info", `${x.name} ${t} is gone`, {device: d.id, attrs: {appears: false}});
      } else for (const g of x.diag(ms)) event(sid, "profinet.diagnosis", g.m === "fault" ? "high" : "low", `${x.name} ${g.text} appears${g.m === "fault" ? "" : ` (${g.m})`}`, {device: d.id, attrs: {slot: g.slot, subslot: g.subslot, maintenance: g.m, appears: true}});
      s.pnDiag[d.id] = now_;
    }
  }

  // ------------------------------------------------------------------ native PLCs: Siemens S7, Mitsubishi MELSEC, Omron FINS
  const AREA_TYPES = ["s7", "melsec", "fins"];
  const AREASIM = {s7: {host: "10.20.2.10", port: 102, slot: 2, label: "S7-300 CPU 315-2 PN/DP"}, melsec: {host: "10.30.1.10", port: 5007, label: "Q03UDVCPU"},
    fins: {host: "10.40.1.10", port: 9600, label: "CJ2M-CPU33"}};
  const at = (ms) => (ms - t0) / 1000;
  const bytesOf = (n) => new DataView(new ArrayBuffer(n));
  function s7Mem(ms) {
    const t = at(ms), db1 = bytesOf(40), db2 = bytesOf(12), m = bytesOf(40), name = "Crude blend A";
    db1.setFloat32(0, 62.5 + 7.5 * Math.sin(t / 60)); db1.setFloat32(4, 4.2 + 0.3 * Math.sin(t / 25)); db1.setFloat32(8, 118 + 6 * Math.sin(t / 35));
    db1.setInt32(12, 1200 + Math.floor(t / 10)); db1.setInt16(16, Math.round(1480 + 15 * Math.sin(t / 20)));
    db1.setUint8(18, 0b0011 | ((t % 120) > 90 ? 0b1000 : 0)); db1.setUint8(20, 16); db1.setUint8(21, name.length);
    [...name].forEach((ch, k) => db1.setUint8(22 + k, ch.charCodeAt(0)));
    db2.setFloat64(0, 182340.5 + t / 36); db2.setUint32(8, 86400 + Math.floor(t));
    m.setUint16(10, 4321); m.setUint8(20, Math.floor(t) % 2); m.setFloat32(30, 31.5 + 2 * Math.sin(t / 300));
    const i = bytesOf(4); i.setUint8(0, Math.floor(t / 30) % 2 ? 0b0101 : 0b0001); i.setUint8(2, 0x12); i.setUint8(3, 0x34);
    const q = bytesOf(2); q.setUint8(0, 0b0011); q.setUint8(1, 0x80);
    return {"DB1": db1, "DB2": db2, "M": m, "I": i, "Q": q};
  }
  const S7_SIZE = {BOOL: 1, BYTE: 1, USINT: 1, SINT: 1, CHAR: 1, WORD: 2, UINT: 2, INT: 2, S5TIME: 2, DATE: 2, DWORD: 4, UDINT: 4, DINT: 4, REAL: 4, TIME: 4, TOD: 4, LWORD: 8, ULINT: 8, LINT: 8, LREAL: 8};
  function s7Parse(a) {
    const m = String(a.address || "").trim().toUpperCase().match(/^(?:DB(\d{1,5})\.DB([XBWD])(\d{1,5})(?:\.([0-7]))?|([IEQAM])([BWD]?)(\d{1,5})(?:\.([0-7]))?|([TCZ])(\d{1,5}))$/);
    if (!m) return null;
    if (m[1]) return {area: `DB${Number(m[1])}`, byte: Number(m[3]), bit: m[4] !== undefined ? Number(m[4]) : null, size: m[2]};
    if (m[5]) return {area: {E: "I", A: "Q"}[m[5]] || m[5], byte: Number(m[7]), bit: m[8] !== undefined ? Number(m[8]) : null, size: m[6] || "X"};
    return {area: m[9] === "T" ? "T" : "C", byte: Number(m[10]), bit: null, size: "W"};
  }
  function s7Read(a, ms) {
    const ad = s7Parse(a);
    if (!ad) return {f: ["ADDR_INVALID"]};
    if (ad.area === "T") return ad.byte === 5 ? {v: 25} : {v: 0};
    if (ad.area === "C") return ad.byte === 3 ? {v: 17} : {v: 0};
    if (ad.area === "DB3") return {f: ["ACCESS_DENIED"]};
    const blk = s7Mem(ms)[ad.area];
    if (!blk) return {f: ["NOT_FOUND"]};
    const t = (a.type || {X: "BOOL", B: "BYTE", W: "INT", D: "DINT"}[ad.size]).toUpperCase(), n = t === "STRING" ? 2 + (a.length || 254) : S7_SIZE[t];   // a STRING takes its declared size
    if (ad.byte + n > blk.byteLength) return {f: ["OUT_OF_RANGE"]};
    if (t === "BOOL") return {v: Boolean(blk.getUint8(ad.byte) >> ad.bit & 1)};
    if (t === "STRING") { const cur = blk.getUint8(ad.byte + 1); let s = ""; for (let k = 0; k < cur && ad.byte + 2 + k < blk.byteLength; k++) s += String.fromCharCode(blk.getUint8(ad.byte + 2 + k)); return {v: s}; }
    const o = ad.byte;
    const v = {BYTE: () => blk.getUint8(o), USINT: () => blk.getUint8(o), SINT: () => blk.getInt8(o), CHAR: () => String.fromCharCode(blk.getUint8(o)), WORD: () => blk.getUint16(o),
      UINT: () => blk.getUint16(o), INT: () => blk.getInt16(o), DATE: () => blk.getUint16(o), DWORD: () => blk.getUint32(o), UDINT: () => blk.getUint32(o),
      DINT: () => blk.getInt32(o), TIME: () => blk.getInt32(o), TOD: () => blk.getUint32(o), REAL: () => r(blk.getFloat32(o), 4), LREAL: () => r(blk.getFloat64(o), 4),
      LWORD: () => Number(blk.getBigUint64(o)), ULINT: () => Number(blk.getBigUint64(o)), LINT: () => Number(blk.getBigInt64(o)), S5TIME: () => 0}[t];
    return v ? {v: v()} : {f: ["NOT_SUPPORTED"]};
  }
  const MC_HEX = new Set(["X", "Y", "B", "W", "SB", "SW", "DX", "DY", "ZR"]);
  const MC_BIT = new Set(["SM", "X", "Y", "M", "L", "F", "V", "B", "TS", "TC", "STS", "STC", "CS", "CC", "SB", "DX", "DY"]);
  const MC_SIZE = {D: 12288, R: 12288, ZR: 65536, M: 8192, X: 8192, Y: 8192, W: 8192, B: 8192, TN: 1024, CN: 1024, SD: 2048, SM: 2048};
  function mcWords(dev, ms) {
    const t = at(ms);
    if (dev === "D") {
      const f = bytesOf(4); f.setFloat32(0, 62.5 + 7.5 * Math.sin(t / 60), true);
      const c = bytesOf(4); c.setInt32(0, 1200 + Math.floor(t / 10), true);
      const out = {100: f.getUint16(0, true), 101: f.getUint16(2, true), 102: Math.round(1480 + 15 * Math.sin(t / 20)), 104: c.getUint16(0, true), 105: c.getUint16(2, true), 120: 0x1234};
      const name = "LINE 3 PRESS".padEnd(16, "\0"); for (let k = 0; k < 8; k++) out[110 + k] = name.charCodeAt(2 * k) | name.charCodeAt(2 * k + 1) << 8;
      return out;
    }
    return {M: {0: 1, 1: (t % 90) > 45 ? 1 : 0, 10: 0, 11: 1, 12: 0, 13: 1, 14: 0, 15: 1}, X: {0x1A: 1, 0: Math.floor(t / 30) % 2}, Y: {0: 1, 3: 1}, W: {0x1A0: 0x1234},
      R: {0: 777}, TN: {5: 42}, CN: {3: 17}, SD: {203: 0, 200: 0}, SM: {400: 1}}[dev] || {};
  }
  function mcRead(a, ms) {
    const m = String(a.address || "").trim().toUpperCase().match(/^(STS|STC|STN|SM|SD|SB|SW|TS|TC|TN|CS|CC|CN|DX|DY|ZR|X|Y|M|L|F|V|B|D|W|R|Z)([0-9A-F]{1,7})(?:\.([0-9A-F]))?$/);
    if (!m) return {f: ["ADDR_INVALID"]};
    const dev = m[1], n = parseInt(m[2], MC_HEX.has(dev) ? 16 : 10), bit = m[3] !== undefined ? parseInt(m[3], 16) : null;
    if (!(dev in MC_SIZE)) return {f: ["NOT_SUPPORTED"]};
    const t = (a.type || (MC_BIT.has(dev) || bit !== null ? "BOOL" : "INT")).toUpperCase(), words = {DINT: 2, UDINT: 2, REAL: 2, LREAL: 4, STRING: Math.ceil((a.length || 32) / 2)}[t] || 1;
    if (n + (MC_BIT.has(dev) ? 1 : words) > MC_SIZE[dev]) return {f: ["OUT_OF_RANGE"]};
    const w = mcWords(dev, ms), word = (k) => w[k] || 0;
    if (MC_BIT.has(dev)) return {v: Boolean(word(n))};
    if (bit !== null) return {v: Boolean(word(n) >> bit & 1)};
    const dv = bytesOf(words * 2); for (let k = 0; k < words; k++) dv.setUint16(2 * k, word(n + k), true);
    if (t === "STRING") { let s = ""; for (let k = 0; k < words * 2; k++) { const c = dv.getUint8(k); if (!c) break; s += String.fromCharCode(c); } return {v: s.trimEnd()}; }
    if (t === "BCD") return {v: Number(word(n).toString(16))};
    return {v: {WORD: () => dv.getUint16(0, true), UINT: () => dv.getUint16(0, true), INT: () => dv.getInt16(0, true), DINT: () => dv.getInt32(0, true),
      UDINT: () => dv.getUint32(0, true), REAL: () => r(dv.getFloat32(0, true), 4), LREAL: () => r(dv.getFloat64(0, true), 4)}[t]()};
  }
  const FINS_SIZE = {D: 32768, CIO: 6144, W: 512, H: 1536, A: 960, E0: 32768};
  function finsWords(area, ms) {
    const t = at(ms);
    if (area === "D") {
      const f = bytesOf(4); f.setFloat32(0, 62.5 + 7.5 * Math.sin(t / 60));
      const c = bytesOf(4); c.setInt32(0, 48000 + Math.floor(t * 2));
      const out = {100: f.getUint16(2), 101: f.getUint16(0), 102: Math.round(420 + 10 * Math.sin(t / 20)), 104: c.getUint16(2), 105: c.getUint16(0), 120: 0x4321};
      const name = "FILLER 2".padEnd(16, "\0"); for (let k = 0; k < 8; k++) out[110 + k] = name.charCodeAt(2 * k) << 8 | name.charCodeAt(2 * k + 1);
      return out;
    }
    return {CIO: {0: 0x0001 | (Math.floor(t / 30) % 2 ? 0x0020 : 0), 100: 0x00FF}, W: {10: 55}, H: {20: 0x8001}, A: {262: 35, 264: 12}, E0: {0: 2468}}[area] || {};
  }
  function finsRead(a, ms) {
    const m = String(a.address || "").trim().toUpperCase().match(/^(DM|D|CIO|WR|W|HR|H|AR|A|E([0-9A-F]{1,2})_)(\d{1,5})(?:\.(\d{1,2}))?$/);
    if (!m) return {f: ["ADDR_INVALID"]};
    const area = {DM: "D", D: "D", CIO: "CIO", WR: "W", W: "W", HR: "H", H: "H", AR: "A", A: "A"}[m[1]] || `E${parseInt(m[2], 16).toString(16).toUpperCase()}`;
    const n = Number(m[3]), bit = m[4] !== undefined ? Number(m[4]) : null;
    if (!(area in FINS_SIZE)) return {f: ["NOT_SUPPORTED"]};
    const t = (a.type || (bit !== null ? "BOOL" : "INT")).toUpperCase(), words = {DINT: 2, UDINT: 2, UDINT_BCD: 2, REAL: 2, LREAL: 4, STRING: Math.ceil((a.length || 32) / 2)}[t] || 1;
    if (n + words > FINS_SIZE[area]) return {f: ["OUT_OF_RANGE"]};
    const w = finsWords(area, ms), word = (k) => w[k] || 0;
    if (t === "BOOL") return {v: Boolean(word(n) >> bit & 1)};
    if (t === "STRING") { let s = ""; for (let k = 0; k < words; k++) for (const c of [word(n + k) >> 8, word(n + k) & 0xFF]) { if (!c) return {v: s.trimEnd()}; s += String.fromCharCode(c); } return {v: s.trimEnd()}; }
    if (t === "BCD") return {v: Number(word(n).toString(16))};
    if (t === "UDINT_BCD") return {v: Number(word(n).toString(16)) + 10000 * Number(word(n + 1).toString(16))};
    const dv = bytesOf(words * 2); for (let k = 0; k < words; k++) dv.setUint16(2 * (words - 1 - k), word(n + k));      // lowest word first
    return {v: {WORD: () => word(n), UINT: () => word(n), INT: () => (word(n) << 16) >> 16, DINT: () => dv.getInt32(0), UDINT: () => dv.getUint32(0),
      REAL: () => r(dv.getFloat32(0), 4), LREAL: () => r(dv.getFloat64(0), 4)}[t]()};
  }
  function areaSim(cfg, d) {
    const x = AREASIM[cfg.type], port = Number(d?.port || x.port);
    if (!d || String(d.host || "").trim() !== x.host || port !== x.port)
      return {error: {code: "CONN_TIMEOUT", message: `${d?.host || "?"}:${port}: no answer (in this demo the ${x.label} is ${x.host}:${x.port})`}};
    if (cfg.type === "s7" && !d.remote_tsap && Number(d.slot ?? {"s7-300": 2, "s7-400": 3, "et200": 2}[d.cpu] ?? 1) !== x.slot)
      return {error: {code: "CONN_REFUSED", message: `${x.host}: the CPU refused the ISO connection (TSAP 01${(Number(d.rack || 0) * 32 + Number(d.slot ?? 1)).toString(16).padStart(2, "0").toUpperCase()}: check rack and slot, or the connection type) — this CPU is in rack 0 slot 2`}};
    return {};
  }
  function areaValue(cfg, p, ms) {
    const a = p.address || {}, d = (cfg.connection.devices || []).find((x) => x.id === a.device);
    if (!d || areaSim(cfg, d).error) return {v: null, q: 24};
    if (a.status) return {v: a.status === "cpu_state" ? "RUN" : "RUN", q: 192};
    const got = cfg.type === "s7" ? s7Read(a, ms) : cfg.type === "melsec" ? mcRead(a, ms) : finsRead(a, ms);
    if (got.f) return {v: null, q: 4, f: got.f};
    return plcConvert(p.data_type, got.v);
  }
  async function areaTest(cfg) {
    await sleep(rnd(200, 500));
    return {devices: (cfg.connection.devices || []).map((d) => { const e = areaSim(cfg, d).error;
      if (e) return {id: d.id, ok: false, latency_ms: e.code === "CONN_TIMEOUT" ? (cfg.acquisition?.request_timeout_ms ?? 3000) : r(rnd(2, 6), 1), error: e};
      const info = cfg.type === "s7" ? {pdu_size: Math.min(cfg.connection.pdu_size || 960, 480), tsap: "0100 → 0102", order_number: "6ES7 315-2EH14-0AB0", firmware: "V3.3.14",
          as_name: "S7-300 station", module_name: "CPU 315-2 PN/DP", plant_id: "TANK FARM WEST", serial_number: "S C-X4U421302009", module_type: "CPU 315-2 PN/DP", cpu_state: "RUN",
          route: `rack ${d.rack || 0} slot ${d.slot ?? 2}`}
        : cfg.type === "melsec" ? {frame: `3E binary over ${(d.transport || "tcp").toUpperCase()}`, route: "network 0, station 255, module I/O 0x03FF", model: "Q03UDVCPU", model_code: "0366"}
        : {transport: `FINS/${(d.transport || "udp").toUpperCase()}`, nodes: `0.${d.transport === "tcp" ? 34 : 7} → 0.${d.dest_node ?? 10}.0`, model: "CJ2M-CPU33", version: "02.10", run_mode: "RUN"};
      return {id: d.id, ok: true, latency_ms: r(rnd(2, 9), 1), info}; })};
  }
  function areaBrowse(cfg, args) {
    const ds = cfg.connection.devices || [], path = String(args.path || ""), ms = now(), t = cfg.type;
    if (!path) return {items: ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {host: d.host}}))};
    const [devId, rest] = [path.split("/")[0], path.split("/").slice(1).join("/")], d = ds.find((x) => x.id === devId);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${devId}'`}};
    const e = areaSim(cfg, d).error;
    if (e) return {error: e};
    const probe = (cands) => cands.map(([name, addr, dt, desc]) => [name, addr, dt, desc, areaValue(cfg, {address: {device: devId, ...addr}, data_type: dt}, ms)])
      .filter((x) => x[4].q === 192).map(([name, addr, dt, desc, v]) => ({path: `${devId}/${name}`, name, kind: "variable", has_children: false, address: {device: devId, ...addr}, data_type: dt,
        info: {sample: String(v.v), ...(desc ? {description: desc} : {})}}));
    if (t === "s7") {
      if (!rest) return {items: [...probe([["CPU operating mode", {status: "cpu_state"}, "string", "RUN / STOP …"]]),
        ...[1, 2, 3].map((n) => ({path: `${devId}/DB${n}`, name: `DB${n}`, kind: "folder", has_children: true, info: {type: "data block"}})),
        ...[["M", "Markers (M)"], ["I", "Inputs (I)"], ["Q", "Outputs (Q)"]].map(([k, n]) => ({path: `${devId}/${k}`, name: n, kind: "folder", has_children: true, info: {type: "memory area"}}))]};
      if (rest === "DB3") return {error: {code: "ADDR_INVALID", message: "DB3 cannot be read (missing, or optimized block access: switch it off in TIA Portal)"}};
      if (/^DB[12]$/.test(rest)) { const size = rest === "DB1" ? 40 : 12;
        return {items: probe(Array.from({length: size / 2}, (_, k) => [`${rest}.DBW${2 * k}`, {address: `${rest}.DBW${2 * k}`, type: "INT"}, "int", ""])), info: {size_bytes: size},
          note: `${rest} has ${size} bytes. Shown as INT words; set the type (REAL, DINT, BOOL …) from the DB's layout in TIA Portal / STEP 7`}; }
      const [kind, step, n] = rest === "M" ? ["MW", 2, 20] : [`${rest}B`, 1, rest === "I" ? 4 : 2];
      return {items: probe(Array.from({length: n}, (_, k) => [`${kind}${k * step}`, {address: `${kind}${k * step}`, ...(rest === "M" ? {type: "INT"} : {})}, "int", ""]))};
    }
    if (t === "melsec") {
      const kinds = [["D", "data registers"], ["M", "internal relays"], ["X", "inputs"], ["Y", "outputs"], ["W", "link registers"], ["B", "link relays"], ["R", "file registers"],
        ["TN", "timer current values"], ["CN", "counter current values"], ["SD", "special registers"], ["SM", "special relays"]];
      if (!rest) return {items: kinds.map(([k, n]) => ({path: `${devId}/${k}`, name: `${k} · ${n}`, kind: "folder", has_children: true, info: {type: MC_BIT.has(k) ? "bit device" : "word device"}})),
        note: "Shows the first points of each device type; add any other device (D2000, M1500, ZR…) by hand"};
      const bit = MC_BIT.has(rest), fmt = (k) => MC_HEX.has(rest) ? `${rest}${k.toString(16).toUpperCase()}` : `${rest}${k}`;
      const special = {SD: [[200, "RUN / STOP switch (0 RUN, 1 STOP)"], [203, "operating status (0 RUN, 2 STOP, 3 PAUSE)"]], SM: [[400, "always ON"], [412, "1 s clock"]]}[rest];
      const list = special ? special : Array.from({length: ["W", "R", "TN", "CN"].includes(rest) ? 16 : 32}, (_, k) => [k, ""]);
      return {items: probe(list.map(([k, desc]) => [fmt(k), {address: fmt(k), ...(bit ? {} : {type: "INT"})}, bit ? "bool" : "int", desc]))};
    }
    if (!rest) return {items: [...probe([["Operating mode", {status: "run_mode"}, "string", "PROGRAM / MONITOR / RUN"]]),
      ...[["D", "data memory (DM)"], ["CIO", "core I/O"], ["W", "work area"], ["H", "holding area"], ["A", "auxiliary area"], ["E0", "extended data memory bank 0"]]
        .map(([k, n]) => ({path: `${devId}/${k}`, name: `${k} · ${n}`, kind: "folder", has_children: true, info: {type: "memory area"}}))]};
    const pre = rest === "E0" ? "E0_" : rest;
    const list = rest === "A" ? [[262, "maximum cycle time (0.1 ms)"], [264, "present cycle time (0.1 ms)"]] : Array.from({length: rest === "D" ? 32 : 16}, (_, k) => [k, ""]);
    return {items: probe(list.map(([k, desc]) => [`${pre}${k}`, {address: `${pre}${k}`}, "int", desc])),
      note: "Shown as INT words; set DINT / REAL (two words, lowest first), BCD, STRING or a bit (D100.03) from the program's symbols"};
  }
  function validateArea(cfg, e) {
    const ids = new Set((cfg.connection.devices || []).map((d) => d.id));
    (cfg.connection.devices || []).forEach((d, i) => { if (!d.host) e.push(`connection/devices/${i}: 'host' is a required property`); });
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (!ids.has(a.device)) { e.push(`${p.tag_id}: unknown device '${a.device}'`); return; }
      if (a.status) { if (p.data_type !== "string") e.push(`${p.tag_id}: ${a.status} is text: use data type 'string'`); return; }
      const ok = cfg.type === "s7" ? s7Parse(a) : (cfg.type === "melsec" ? mcRead : finsRead)(a, now()).f?.[0] !== "ADDR_INVALID";
      if (!ok) e.push(`points/${i}/address/address: '${a.address || ""}' is not ${cfg.type === "s7" ? "an S7 address (e.g. DB1.DBD0, MW10, I0.0)" : cfg.type === "melsec" ? "a MELSEC device (e.g. D100, M10, X1F)" : "a FINS address (e.g. D100, CIO0.05)"}`);
      if ((a.type === "STRING" || a.type === "CHAR") && p.data_type !== "string") e.push(`${p.tag_id}: ${a.type} is text: use data type 'string'`); });
  }

  // ------------------------------------------------------------------ IoT messaging: CoAP gateway, LwM2M devices, AMQP broker
  const IOT_TYPES = ["coap", "lwm2m", "amqp"];
  const COAPSIM = {host: "10.50.1.20", port: 5683, dtls_port: 5684, identity: "pump-room-gw", key: "6f70636172652d707368617265642d6b"};
  const LWSIM = {port: 5683, dtls_port: 5684, devices: {"urn:imei:356938035643809": {identity: "wm-004117", key: "6f70636172652d6c776d326d2d6b6579", kind: "meter"},
    "urn:dev:tracker-07": {kind: "tracker"}}};
  const MQSIM = {host: "10.60.1.5", port: 5672, user: "daq", password: "daq-demo", exchanges: ["plant"], queues: ["meters"]};
  const keyOk = (ref, want) => { const v = String(secrets.get(ref) || "").trim(); return v.toLowerCase() === want || v === hexText(want); };
  const hexText = (hex) => hex.match(/../g).map((x) => String.fromCharCode(parseInt(x, 16))).join("");
  function coapResources(ms) {
    const t = at(ms);
    return {
      "/sensors/temp": {rt: "temperature", obs: true, ct: "text/plain", v: r(21.5 + 1.8 * Math.sin(t / 50), 2)},
      "/sensors/hum": {rt: "humidity", ct: "text/plain", v: r(47 + 5 * Math.sin(t / 80), 1)},
      "/meter/energy": {rt: "energy", obs: true, ct: "application/senml+json", senml: [{bn: "urn:dev:pump-room/", n: "power", u: "W", v: r(2350 + 180 * Math.sin(t / 30), 1)},
        {n: "voltage", u: "V", v: r(229.5 + 2 * Math.sin(t / 45), 1)}, {n: "energy", u: "Wh", v: r(1830400 + t * 0.65, 1)}, {n: "relay", vb: true}]},
      "/status": {rt: "status", ct: "application/json", v: {state: "ok", uptime: 86400 + Math.floor(t), battery: 87}},
      "/cbor": {ct: "application/cbor", v: {t: r(21.5 + 1.8 * Math.sin(t / 50), 2), on: true}},
      "/info/name": {ct: "text/plain", v: "Pump room gateway"},
      "/log": {ct: "application/json", sz: 3584, v: Array.from({length: 110}, (_, k) => ({k, msg: `event ${String(k).padStart(4, "0")}`}))},
      "/secret": {code: "4.01 Unauthorized"}};
  }
  function coapAccess(d) {
    const psk = d?.security === "psk", port = Number(d?.port || (psk ? 5684 : 5683));
    if (!d || String(d.host || "").trim() !== COAPSIM.host || port !== (psk ? COAPSIM.dtls_port : COAPSIM.port))
      return {error: {code: "CONN_TIMEOUT", message: `${d?.host || "?"}:${port}: no answer after 4 retransmissions (in this demo the gateway is ${COAPSIM.host}, UDP ${COAPSIM.port} or DTLS ${COAPSIM.dtls_port})`}};
    if (psk && (d.psk_identity !== COAPSIM.identity || !keyOk(d.psk_key_ref, COAPSIM.key)))
      return {error: {code: "AUTH_FAILED", message: `${d.host}:${port}: DTLS handshake failed: no answer to Finished (wrong pre-shared key or identity)`}};
    return {};
  }
  function coapRead(a, ms) {
    const res = coapResources(ms)[String(a.path || "").split("?")[0]];
    if (!res) return {f: ["NOT_FOUND"]};
    if (res.code) return {f: ["ACCESS_DENIED"]};
    const fmt = {text: "text/plain", json: "application/json", cbor: "application/cbor", "senml+json": "application/senml+json", "senml+cbor": "application/senml+cbor"}[a.accept];
    if (a.accept && fmt !== res.ct && !(res.senml && fmt === "application/senml+cbor") && !(fmt === "application/json" && res.ct === "application/cbor")) return {f: ["NOT_ACCEPTABLE"]};
    if (res.senml) {
      const base = res.senml[0].bn || "", rec = res.senml.find((x) => !a.pointer || x.n === a.pointer || base + x.n === a.pointer);
      return rec ? {v: rec.v ?? rec.vb ?? rec.vs} : {f: ["DECODE_ERROR"]};
    }
    if (a.pointer) { try { return {v: jsonPointer(res.v, a.pointer.startsWith("/") ? a.pointer : `/${a.pointer}`)}; } catch (e) { return {f: ["DECODE_ERROR"]}; } }
    return {v: typeof res.v === "object" ? JSON.stringify(res.v) : res.v};
  }
  const LW_OBJ = {1: "LwM2M Server", 3: "Device", 4: "Connectivity Monitoring", 6: "Location", 3200: "Digital Input", 3303: "Temperature", 3304: "Humidity", 3331: "Energy"};
  const LW_RES = {"3/0": "Manufacturer", "3/1": "Model Number", "3/2": "Serial Number", "3/3": "Firmware Version", "3/9": "Battery Level", "3/10": "Memory Free", "3/13": "Current Time",
    "3/17": "Device Type", "4/0": "Network Bearer", "4/2": "Radio Signal Strength", "4/3": "Link Quality", "4/8": "Cell ID", "6/0": "Latitude", "6/1": "Longitude", "6/6": "Speed",
    5700: "Sensor Value", 5701: "Sensor Units", 5601: "Min Measured Value", 5602: "Max Measured Value", 5500: "Digital Input State", 5501: "Digital Input Counter", 5805: "Cumulative active power"};
  function lwObjects(kind, ms) {
    const t = at(ms), dev = {0: "Opcare Labs", 1: kind === "meter" ? "LW-NB100" : "TR-LTE2", 2: kind === "meter" ? "WM-2026-004117" : "TR-2026-000007", 3: "1.4.2",
      9: Math.max(0, 98 - Math.floor(t / 600)), 10: 412, 13: Math.floor(ms / 1000), 17: kind === "meter" ? "Water meter" : "Asset tracker"};
    const conn = {0: kind === "meter" ? 7 : 6, 2: -87 + Math.round(3 * Math.sin(t / 40)), 3: 22, 8: 40117};
    const loc = kind === "meter" ? {0: 30.0444, 1: 31.2357, 6: 0} : {0: r(30.05 + 0.02 * Math.sin(t / 300), 5), 1: r(31.24 + 0.03 * Math.cos(t / 300), 5), 6: r(42 + 8 * Math.sin(t / 60), 1)};
    const out = {"3/0": dev, "4/0": conn, "6/0": loc};
    if (kind === "meter") Object.assign(out, {"3303/0": {5700: r(18.5 + 1.2 * Math.sin(t / 70), 2), 5701: "Cel", 5601: 16.9, 5602: 20.4}, "3303/1": {5700: r(24.1 + 0.8 * Math.sin(t / 90), 2), 5701: "Cel"},
      "3304/0": {5700: r(61 + 4 * Math.sin(t / 120), 1), 5701: "%RH"}, "3200/0": {5500: Math.floor(t / 45) % 2 === 0, 5501: 120 + Math.floor(t / 45)}, "3331/0": {5805: r(48211.4 + t * 0.004, 3), 5701: "Wh"}});
    return out;
  }
  const lwDev = (cfg, d) => { const sim = LWSIM.devices[d?.endpoint];
    if (!sim) return {error: {code: "CONN_CLOSED", message: `${d?.endpoint || "?"} has not registered yet (in this demo urn:imei:356938035643809 and urn:dev:tracker-07 register)`}};
    const c = cfg.connection, psk = (d.security || "psk") === "psk", port = psk ? c.dtls_port : c.port;
    if (port === null || Number(port ?? (psk ? 5684 : 5683)) !== (psk ? LWSIM.dtls_port : LWSIM.port)) return {error: {code: "CONN_CLOSED", message: `${d.endpoint} has not registered yet: it is provisioned with ${psk ? "coaps" : "coap"}://<edge node>:${psk ? LWSIM.dtls_port : LWSIM.port}`}};
    if (psk !== Boolean(sim.identity)) return {error: {code: "CONN_CLOSED", message: `${d.endpoint} registers ${sim.identity ? "over DTLS" : "without security"}: set security to ${sim.identity ? "psk" : "none"}`}};
    if (psk && (d.psk_identity !== sim.identity || !keyOk(d.psk_key_ref, sim.key))) return {error: {code: "CONN_CLOSED", message: `${d.endpoint}: DTLS handshakes fail (identity or key do not match the device's)`}};
    return {sim};
  };
  function lwRead(cfg, a, ms) {
    const d = (cfg.connection.devices || []).find((x) => x.id === a.device), acc = lwDev(cfg, d);
    if (acc.error) return {f: ["NOT_REGISTERED"]};
    const [o, i, res] = String(a.path || "").replace(/^\//, "").split("/");
    const inst = lwObjects(acc.sim.kind, ms)[`${o}/${i}`];
    if (!inst) return {f: ["NOT_FOUND"]};
    return res in inst ? {v: inst[res]} : {f: ["NOT_FOUND"]};
  }
  const AMQP_STREAMS = (ms) => { const t = at(ms);
    return [{ex: "plant", key: "line1.filler.status", headers: {}, doc: {speed: r(118 + 6 * Math.sin(t / 60), 1), running: Math.floor(t / 120) % 5 !== 4, bottles: Math.floor(t * 2), ts: iso(ms)}},
      {ex: "plant", key: "utilities.chiller.meter", headers: {meter: "chiller-1"}, doc: {kw: r(84 + 9 * Math.sin(t / 90), 1), kwh: r(152000 + t * 0.024, 1)}},
      {ex: "plant", key: "utilities.boiler.temp", headers: {}, raw: (78 + 2 * Math.sin(t / 45)).toFixed(1)},
      {queue: "meters", key: "meters", headers: {meter: "bldg-b"}, doc: {meter: "bldg-b", kwh: r(48000 + t * 0.011, 2), pf: 0.94}}]; };
  const amqpKeyMatch = (pat, key) => { const p = pat.split("."), k = key.split(".");
    const m = (i, j) => i === p.length ? j === k.length : p[i] === "#" ? [...Array(k.length - j + 1).keys()].some((x) => m(i + 1, j + x)) : j < k.length && (p[i] === "*" || p[i] === k[j]) && m(i + 1, j + 1);
    return m(0, 0); };
  function amqpAccess(cfg) {
    const c = cfg.connection, tls = Boolean(c.tls?.enabled), port = Number(c.port || (tls ? 5671 : 5672));
    if (String(c.host || "").trim() !== MQSIM.host || port !== MQSIM.port) return {error: {code: "CONN_TIMEOUT", message: `${c.host || "?"}:${port}: no answer (in this demo the broker is ${MQSIM.host}:${MQSIM.port}, AMQP 0-9-1 and 1.0)`}};
    if (tls) return {error: {code: "TLS_FAILED", message: `${c.host}:${port}: the broker does not speak TLS on this port`}};
    if ((c.auth || "plain") !== "plain" || c.username !== MQSIM.user || secrets.get(c.password_ref) !== MQSIM.password)
      return {error: {code: "AUTH_FAILED", message: (c.version || "0-9-1") === "1.0" ? `${c.host}: SASL authentication failed (user name or key)` : `${c.host}: access refused: ACCESS_REFUSED - Login was refused using authentication mechanism PLAIN`}};
    if ((c.version || "0-9-1") === "0-9-1" && (c.vhost || "/") !== "/") return {error: {code: "OP_FORBIDDEN", message: `${c.host}: not allowed: NOT_ALLOWED - vhost ${c.vhost} not found`}};
    const bad = (c.sources || []).find((s) => s.address !== undefined ? !MQSIM.queues.includes(String(s.address).replace(/^\/queues\//, "")) : s.queue !== undefined ? !MQSIM.queues.includes(s.queue) : !MQSIM.exchanges.includes(s.exchange));
    if (bad) return {error: {code: "ADDR_INVALID", message: bad.address !== undefined ? `${c.host}: link '${bad.address}' detached: amqp:not-found: no queue '${bad.address}'` : `${c.host}: not found (queue or exchange): NOT_FOUND - no ${bad.queue !== undefined ? "queue" : "exchange"} '${bad.queue ?? bad.exchange}' in vhost '/'`}};
    return {};
  }
  function amqpDelivered(cfg, ms) {     // the messages this source receives, with the source they come through
    const out = [];
    for (const m of AMQP_STREAMS(ms)) for (const s of cfg.connection.sources || []) {
      const name = s.address ?? s.queue ?? s.exchange;
      if (m.queue && String(name).replace(/^\/queues\//, "") === m.queue && s.exchange === undefined) out.push({...m, source: name});
      if (m.ex && s.exchange === m.ex && (s.binding_keys || ["#"]).some((k) => amqpKeyMatch(k, m.key))) out.push({...m, source: name});
    }
    return out;
  }
  function amqpValue(cfg, p, ms) {
    const a = p.address, m = amqpDelivered(cfg, ms).find((x) => (!a.source || a.source === x.source) && (!a.routing_key || amqpKeyMatch(a.routing_key, x.key))
      && Object.entries(a.headers || {}).every(([k, v]) => String(x.headers[k]) === String(v)));
    if (!m) return null;
    let raw;
    if (a.format === "json") { if (!m.doc) return {v: null, q: 0, f: ["PARSE_ERROR"]}; try { raw = jsonPointer(m.doc, a.value_pointer || ""); } catch (e) { return {v: null, q: 0, f: ["PARSE_ERROR"]}; } }
    else raw = m.raw ?? JSON.stringify(m.doc);
    const v = coerce(raw, p.data_type);
    return v === undefined || Number.isNaN(v) ? {v: null, q: 0, f: ["PARSE_ERROR"]} : {v: typeof v === "number" ? scale(p, v) : v, q: 192};
  }
  const iotDevOf = (cfg, p) => cfg.type === "amqp" ? "broker" : p.address.device;
  const iotDevices = (cfg) => cfg.type === "amqp" ? [{id: "broker"}] : cfg.connection.devices || [];
  function iotReachable(cfg, d) {
    if (cfg.type === "amqp") return !amqpAccess(cfg).error;
    if (cfg.type === "coap") return !coapAccess(d).error;
    return !lwDev(cfg, d).error;
  }
  const iotError = (cfg, d) => cfg.type === "amqp" ? amqpAccess(cfg).error : cfg.type === "coap" ? coapAccess(d).error : lwDev(cfg, d).error;
  function iotValue(cfg, p, ms) {
    if (cfg.type === "amqp") return amqpValue(cfg, p, ms);
    const got = cfg.type === "coap" ? coapRead(p.address, ms) : lwRead(cfg, p.address, ms);
    if (got.f) return {v: null, q: got.f[0] === "NOT_REGISTERED" ? 24 : 4, f: got.f};
    const v = coerce(got.v, p.data_type);
    return v === undefined || Number.isNaN(v) ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: typeof v === "number" ? scale(p, v) : v, q: 192};
  }
  async function iotTest(cfg) {
    await sleep(rnd(200, 600));
    if (cfg.type === "amqp") {
      const e = amqpAccess(cfg).error;
      return {devices: [e ? {id: "broker", ok: false, latency_ms: r(rnd(2, 8), 1), error: e} : {id: "broker", ok: true, latency_ms: r(rnd(2, 8), 1),
        info: {product: "RabbitMQ", version: "4.1.3", protocol: `AMQP ${cfg.connection.version || "0-9-1"}`, tls: false, sources_ok: (cfg.connection.sources || []).map((s) => s.address ?? s.queue ?? s.exchange), sources_failed: {}}}]};
    }
    if (cfg.type === "coap") return {devices: (cfg.connection.devices || []).map((d) => { const e = coapAccess(d).error;
      return e ? {id: d.id, ok: false, latency_ms: e.code === "CONN_TIMEOUT" ? 45000 : r(rnd(20, 60), 1), error: e}
        : {id: d.id, ok: true, latency_ms: r(rnd(3, 12), 1), info: {security: d.security === "psk" ? `DTLS 1.2 PSK (TLS_PSK_WITH_AES_128_CCM_8), identity ${d.psk_identity}` : "none (UDP)", resources: 8, observable: 2}}; })};
    return {devices: (cfg.connection.devices || []).map((d) => { const psk = (d.security || "psk") === "psk", port = psk ? cfg.connection.dtls_port ?? 5684 : cfg.connection.port ?? 5683;
      return {id: d.id, ok: true, latency_ms: 0, info: {endpoint: d.endpoint, registered: false, note: `the server port is free; save the source and point the device at ${psk ? "coaps" : "coap"}://<edge node>:${port}`}}; })};
  }
  function iotBrowse(cfg, args) {
    const path = String(args.path || ""), ms = now();
    if (cfg.type === "amqp") {
      const e = amqpAccess(cfg).error;
      if (e) return {error: e};
      const safe = (cfg.connection.sources || []).filter((s) => s.exchange !== undefined || s.browse), skipped = (cfg.connection.sources || []).filter((s) => !safe.includes(s)).map((s) => s.address ?? s.queue);
      const items = [];
      for (const m of amqpDelivered({connection: {sources: safe}}, ms)) {
        const base = {routing_key: m.key, source: m.source};
        if (m.raw !== undefined) { items.push({path: m.key, name: m.key, kind: "object", has_children: false, address: {...base, format: "raw"}, data_type: "float", info: {messages: 4, format: "raw", sample: m.raw, headers: m.headers}}); continue; }
        items.push({path: m.key, name: m.key, kind: "object", has_children: true, info: {messages: 4, format: "json", sample: JSON.stringify(m.doc), headers: m.headers}});
        for (const [ptr, v] of leavesOf(m.doc)) items.push({path: `${m.key}|${ptr}`, name: ptr, kind: "variable", has_children: false, data_type: guessType(v),
          address: {...base, format: "json", value_pointer: ptr}, info: {sample: String(v)}});
      }
      return {items, ...(skipped.length ? {note: `Not browsed, so as not to take messages from their consumers: ${skipped.join(", ")}. Their topics appear here once the source is running.`} : {})};
    }
    const ds = cfg.connection.devices || [];
    if (cfg.type === "coap") {
      if (!path) return {items: ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {host: d.host, security: d.security || "none"}}))};
      const d = ds.find((x) => x.id === path), e = coapAccess(d).error;
      if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
      if (e) return {error: e};
      return {items: Object.entries(coapResources(ms)).map(([href, x]) => { const got = coapRead({path: href}, ms);
        const v = x.code ? x.code : x.senml ? x.senml[0].v : typeof x.v === "object" ? JSON.stringify(x.v) : x.v;
        return {path: `${path}${href}`, name: href, kind: "variable", has_children: false, address: {device: path, path: href, ...(x.obs ? {observe: true} : {})},
          ...(got.f ? {} : {data_type: typeof got.v === "boolean" ? "bool" : typeof got.v === "number" ? "float" : "string"}),
          info: {...(x.rt ? {rt: x.rt} : {}), format: x.ct, sample: String(v).slice(0, 80)}}; })};
    }
    if (!path) {
      const items = ds.map((d) => { const acc = lwDev(cfg, d); return {path: d.id, name: d.name || d.endpoint, kind: "folder", has_children: !acc.error,
        info: {endpoint: d.endpoint, registered: !acc.error, ...(acc.error ? {} : {lwm2m: acc.sim.kind === "meter" ? "1.1" : "1.0", binding: "U"})}}; });
      for (const ep of Object.keys(LWSIM.devices)) if (!ds.some((d) => d.endpoint === ep) && cfg.connection.accept_unknown !== false)
        items.push({path: `new:${ep}`, name: ep, kind: "folder", has_children: false, info: {endpoint: ep, peer: "10.120.4.17:56830", version: ep.includes("imei") ? "1.1" : "1.0", binding: "U", found: true},
          device_entry: {id: ep.replace(/:/g, "-").slice(0, 64), endpoint: ep, security: LWSIM.devices[ep].identity ? "psk" : "none"}});
      return {items, ...(sources.has(cfg.source_id) ? {} : {note: "devices register with the running source: save it first"})};
    }
    const [devId, ...rest] = path.split("/"), d = ds.find((x) => x.id === devId), acc = lwDev(cfg, d);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${devId}'`}};
    if (acc.error) return {error: acc.error};
    const objs = lwObjects(acc.sim.kind, ms);
    if (!rest.length) return {items: Object.keys(objs).map((k) => ({path: `${devId}/${k}`, name: `/${k} · ${LW_OBJ[k.split("/")[0]] || "Object " + k.split("/")[0]}`, kind: "folder", has_children: true, info: {object: Number(k.split("/")[0])}}))};
    const inst = objs[rest.join("/")];
    if (!inst) return {error: {code: "ADDR_INVALID", message: `/${rest.join("/")}: 4.04 Not Found`}};
    return {items: Object.entries(inst).map(([res, v]) => ({path: `${devId}/${rest.join("/")}/${res}`, name: `/${rest.join("/")}/${res} · ${LW_RES[`${rest[0]}/${res}`] || LW_RES[res] || "Resource " + res}`,
      kind: "variable", has_children: false, address: {device: devId, path: `/${rest.join("/")}/${res}`}, data_type: typeof v === "boolean" ? "bool" : typeof v === "number" ? (Number.isInteger(v) ? "int" : "float") : "string", info: {sample: String(v)}}))};
  }
  function validateIot(cfg, e) {
    const c = cfg.connection || {};
    if (cfg.type === "amqp") {
      const v = c.version || "0-9-1", names = new Set((c.sources || []).map((s) => s.address ?? s.queue ?? s.exchange));
      if (!c.host) e.push("connection: 'host' is a required property");
      if ((c.auth || "plain") === "plain" && !(c.username && c.password_ref)) e.push("auth 'plain' needs username and password_ref");
      if (!(c.sources || []).length) e.push("connection/sources: at least one is required");
      (c.sources || []).forEach((s, i) => { if (v === "1.0" ? !s.address : (s.exchange === undefined) === !s.queue) e.push(`sources[${i}]: ${v === "1.0" ? "AMQP 1.0 needs an address" : "AMQP 0-9-1 needs either exchange (own temporary queue) or queue (existing queue)"}`); });
      (cfg.points || []).forEach((p, i) => { const a = p.address || {};
        if (!["json", "raw"].includes(a.format)) e.push(`points/${i}/address/format: must be 'json' or 'raw'`);
        if (a.source && !names.has(a.source)) e.push(`${p.tag_id}: source '${a.source}' is not one of the connection's sources`); });
      return;
    }
    const ids = new Set((c.devices || []).map((d) => d.id));
    (c.devices || []).forEach((d, i) => {
      if (cfg.type === "coap" ? !d.host : !d.endpoint) e.push(`connection/devices/${i}: '${cfg.type === "coap" ? "host" : "endpoint"}' is a required property`);
      if ((d.security || (cfg.type === "lwm2m" ? "psk" : "none")) === "psk" && !(d.psk_identity && d.psk_key_ref)) e.push(`connection/devices/${i}: DTLS with PSK needs psk_identity and psk_key_ref`); });
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (!ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if (cfg.type === "coap" && !/^\/[^\s#]*$/.test(a.path || "")) e.push(`points/${i}/address/path: '${a.path || ""}' must start with '/'`);
      if (cfg.type === "lwm2m" && !/^\/?[0-9]{1,5}\/[0-9]{1,5}\/[0-9]{1,5}(\/[0-9]{1,5})?$/.test(a.path || "")) e.push(`points/${i}/address/path: '${a.path || ""}' is not object/instance/resource, e.g. /3303/0/5700`); });
  }

  // ------------------------------------------------------------------ utility metering: DLMS meter, IEC 62056-21 meters, wired and wireless M-Bus
  const METER_TYPES = ["dlms", "iec62056", "mbus", "wmbus"];
  const DLMSSIM = {wrapper: {host: "10.30.4.31", port: 4059}, hdlc: {host: "10.30.4.40", port: 4060, physical: 17}, password: "12345678",
    ek: "000102030405060708090a0b0c0d0e0f", ak: "d0d1d2d3d4d5d6d7d8d9dadbdcdddedf", serial: "OPC2026000417"};
  const IECSIM = {host: "10.30.5.10", port: 7001, meters: {"418": "OPC5EM-C4 418", "4711": "OPC5EM-C4 4711"}};
  const MBUSSIM = {host: "10.30.6.12", port: 10001};
  const WMSIM = {host: "10.30.7.5", port: 9000, device: "/dev/ttyUSB0", water: "51728910e66d83f851728910e66d83f8", elec: "000102030405060708090a0b0c0d0e0f"};
  const hexKeyOk = (ref, want) => String(secrets.get(ref) || "").trim().toLowerCase() === want;
  function dlmsObjects(ms) {
    const t = at(ms), e = 1834210 + t * 0.75;
    return [["0.0.1.0.0.255", 8, "Clock", new Date(ms).toISOString().slice(0, 19) + "Z", "", "string"],
      ["0.0.96.1.0.255", 1, "Meter serial number", DLMSSIM.serial, "", "string"], ["0.0.42.0.0.255", 1, "Logical device name", "OPC2026000417MTR", "", "string"],
      ["1.0.0.2.0.255", 1, "Active firmware identifier", "1.4.2", "", "string"],
      ["1.0.1.8.0.255", 3, "Active energy import (+A)", r(e, 1), "Wh", "float"], ["1.0.2.8.0.255", 3, "Active energy export (−A)", r(e * 0.08, 1), "Wh", "float"],
      ["1.0.1.7.0.255", 3, "Active power import (+P)", r(2350 + 180 * Math.sin(t / 30), 1), "W", "float"],
      ["1.0.32.7.0.255", 3, "Voltage L1", r(230.4 + 1.5 * Math.sin(t / 40), 1), "V", "float"], ["1.0.52.7.0.255", 3, "Voltage L2", r(229.8 + 1.5 * Math.sin(t / 43), 1), "V", "float"],
      ["1.0.72.7.0.255", 3, "Voltage L3", r(231.1 + 1.5 * Math.sin(t / 47), 1), "V", "float"], ["1.0.31.7.0.255", 3, "Current L1", r(10.2 + Math.sin(t / 30), 2), "A", "float"],
      ["1.0.51.7.0.255", 3, "Current L2", r(9.8 + Math.sin(t / 33), 2), "A", "float"], ["1.0.14.7.0.255", 3, "Supply frequency", r(50 + 0.02 * Math.sin(t / 20), 2), "Hz", "float"],
      ["1.0.13.7.0.255", 3, "Power factor", r(0.96 + 0.01 * Math.sin(t / 60), 3), "", "float"], ["1.0.1.6.0.255", 4, "Maximum demand +A", 4.12, "kW", "float"],
      ["1.0.99.1.0.255", 7, "Load profile 1 (15 min)", null, "", ""], ["0.0.40.0.0.255", 15, "Current association", null, "", ""]];
  }
  function dlmsAccess(d) {
    const hdlc = (d?.framing || (d?.transport === "serial" ? "hdlc" : "wrapper")) === "hdlc", sim = hdlc ? DLMSSIM.hdlc : DLMSSIM.wrapper;
    if (!d || d.transport === "serial") return {error: {code: "CONN_TIMEOUT", message: `${d?.serial?.device || "serial port"}: no answer to SNRM (in this demo the meters are on TCP: wrapper ${DLMSSIM.wrapper.host}:4059, HDLC gateway ${DLMSSIM.hdlc.host}:4060)`}};
    if (String(d.host || "").trim() !== sim.host || Number(d.port ?? 4059) !== sim.port)
      return {error: {code: "CONN_TIMEOUT", message: `${d.host || "?"}:${d.port ?? 4059}: no answer (in this demo: TCP wrapper ${DLMSSIM.wrapper.host}:4059, HDLC ${DLMSSIM.hdlc.host}:4060)`}};
    if (hdlc && d.server_physical !== undefined && Number(d.server_physical) !== DLMSSIM.hdlc.physical) return {error: {code: "CONN_TIMEOUT", message: `no UA to SNRM from physical address ${d.server_physical} (the meter on this bus is 17)`}};
    const auth = d.auth || "none";
    if (auth === "low" && String(secrets.get(d.password_ref) || "") !== DLMSSIM.password) return {error: {code: "AUTH_FAILED", message: "association refused: authentication failure (wrong password)"}};
    if (auth === "high_gmac" && !(hexKeyOk(d.encryption_key_ref, DLMSSIM.ek) && hexKeyOk(d.authentication_key_ref, DLMSSIM.ak))) return {error: {code: "AUTH_FAILED", message: "the meter's answer to the HLS challenge does not verify: wrong encryption or authentication key"}};
    return {auth};
  }
  function dlmsRead(cfg, a, ms) {
    const d = (cfg.connection.devices || []).find((x) => x.id === a.device), acc = dlmsAccess(d);
    if (acc.error) return {f: ["CONN"]};
    const want = String(a.obis || "").trim().replace(/^(\d+)-(\d+):/, "$1.$2.").replace(/\*/, ".");
    const norm = want.split(".").length === 5 ? `${want}.255` : want;
    const o = dlmsObjects(ms).find((x) => x[0] === norm);
    if (!o) return {f: ["NOT_FOUND"]};
    if (o[1] === 7) return a.column === "1.0.1.8.0.255" ? {v: dlmsObjects(Math.floor(ms / 900000) * 900000)[4][3]} : {f: ["NOT_FOUND"]};
    if (acc.auth === "none" && o[1] !== 8 && o[1] !== 1) return {f: ["ACCESS_DENIED"]};
    if (Number(a.attribute || 2) === 3) return a.element === 1 ? {v: {Wh: 30, W: 27, V: 35, A: 33, Hz: 44, kW: 27}[o[4]] ?? 255} : {v: o[4] === "Wh" || o[4] === "W" || o[4] === "kW" ? 0 : -1};
    return {v: o[3]};
  }
  function iecAccess62056(d) {
    if (!d || d.transport === "serial" || String(d.host || "").trim() !== IECSIM.host || Number(d.port) !== IECSIM.port)
      return {error: {code: "TIMEOUT", message: `no identification after /?${d?.address || ""}! (in this demo the gateway is ${IECSIM.host}:${IECSIM.port})`}};
    if (d.address && !IECSIM.meters[d.address]) return {error: {code: "TIMEOUT", message: `no meter answers to address ${d.address} (meters 418 and 4711 are on this line)`}};
    return {meter: d.address || "418"};
  }
  function iecReadout(meter, ms) {
    const t = at(ms), k = meter === "418" ? 1 : 0.4;
    return [["F.F", "00000000"], ["C.1.0", meter === "418" ? "50418031" : "50471107"], ["0.0.0", meter], ["1.8.0", r(43117.234 * k + t * 0.0008 * k, 3).toFixed(3), "kWh"],
      ["1.8.1", r(31002.11 * k, 2).toFixed(2), "kWh"], ["1.8.2", r(12115.12 * k, 2).toFixed(2), "kWh"], ["2.8.0", r(812.5 * k, 1).toFixed(1), "kWh"],
      ["1.6.0", r(2.345 * k + 0.2 * Math.sin(t / 300), 3).toFixed(3), "kW", "26-12-01 10:15"], ["32.7.0", r(230.2 + Math.sin(t / 40), 1).toFixed(1), "V"],
      ["C.7.0", "0004"], ["0.9.1", new Date(ms).toISOString().slice(11, 19)], ["0.9.2", new Date(ms).toISOString().slice(2, 10)]];
  }
  const iecFind = (lines, code) => { const short = (c) => String(c).replace(/^\d+-\d+:/, "").replace(/\*\d+$/, "");
    return lines.find((x) => x[0] === code) || lines.find((x) => short(x[0]) === short(code)); };
  const MBUS_METERS = (ms) => { const t = at(ms);
    return [{pri: 1, id: "11111111", man: "OPC", medium: "electricity", recs: [["energy", 0, 0, r(48211.4 + t * 0.004, 1), "kWh"], ["energy", 0, 1, r(30120.2, 1), "kWh"], ["energy", 0, 2, r(18091.2, 1), "kWh"],
      ["power", 0, 0, r(2.41 + 0.2 * Math.sin(t / 50), 3), "kW"], ["voltage", 0, 0, r(230.6 + Math.sin(t / 40), 1), "V"], ["current", 0, 0, r(10.4 + Math.sin(t / 30), 2), "A"]]},
      {pri: 2, id: "22222222", man: "OPC", medium: "heat", recs: [["energy", 0, 0, r(152340 + t * 0.02, 0), "kWh"], ["volume", 0, 0, r(5821.33 + t * 0.0002, 2), "m³"],
        ["power", 0, 0, r(84.2 + 9 * Math.sin(t / 90), 1), "kW"], ["volume_flow", 0, 0, r(3.42 + 0.3 * Math.sin(t / 70), 2), "m³/h"],
        ["flow_temperature", 0, 0, r(70.4 + 2 * Math.sin(t / 120), 2), "°C"], ["return_temperature", 0, 0, r(45.1 + Math.sin(t / 110), 2), "°C"],
        ["temperature_difference", 0, 0, r(25.3 + Math.sin(t / 100), 2), "K"], ["energy", 1, 0, 149210, "kWh"], ["fabrication_no", 0, 0, "22222222", ""]]},
      {pri: null, id: "33333333", man: "OPC", medium: "water", recs: [["volume", 0, 0, r(1234.567 + t * 0.00003, 3), "m³"], ["volume", 1, 0, 1229.5, "m³"], ["volume_flow", 0, 0, r(0.42 + 0.1 * Math.sin(t / 40), 3), "m³/h"]]},
      {pri: 5, id: "44444444", man: "ELS", medium: "gas", recs: [["remaining_battery_days", 0, 0, 2911, "d"], ["volume", 0, 0, r(8812.04 + t * 0.00005, 2), "m³"]]}]; };
  const mbusLineOk = (c) => c.transport !== "serial" && String(c.host || "").trim() === MBUSSIM.host && Number(c.port) === MBUSSIM.port;
  const mbusFind = (d, ms) => MBUS_METERS(ms).find((m) => d.secondary_address !== undefined ? m.id === d.secondary_address : m.pri === Number(d.primary_address));
  const WM_METERS = (ms) => { const t = at(ms);
    return [{id: "12345678", man: "OPC", medium: "water", mode: 5, key: WMSIM.water, rssi: -74, recs: [["volume", 0, 0, r(1043.211 + t * 0.00002, 3), "m³"], ["volume", 1, 0, r(1038.2, 3), "m³"], ["remaining_battery_days", 0, 0, 2911, "d"]]},
      {id: "23456789", man: "OPC", medium: "heat", mode: 0, rssi: -81, recs: [["energy", 0, 0, r(48120 + t * 0.01, 0), "kWh"], ["flow_temperature", 0, 0, r(68.2 + Math.sin(t / 90), 2), "°C"], ["fabrication_no", 0, 0, "23456789", ""]]},
      {id: "34567890", man: "OPC", medium: "electricity", mode: 7, key: WMSIM.elec, rssi: -69, recs: [["energy", 0, 0, r(9120.5 + t * 0.001, 1), "kWh"], ["power", 0, 0, r(2.1 + 0.3 * Math.sin(t / 40), 3), "kW"], ["voltage", 0, 0, r(231 + Math.sin(t / 50), 1), "V"], ["current", 0, 0, r(9.1 + Math.sin(t / 30), 2), "A"]]},
      {id: "99999999", man: "KAM", medium: "water", mode: 5, key: "ffeeddccbbaa99887766554433221100", rssi: -92, recs: []}]; };
  function wmReceiverOk(c) {
    const recv = c.receiver || "imst";
    if (c.transport === "serial") return recv !== "raw" && c.serial?.device === WMSIM.device ? {} : {error: {code: "CONN_REFUSED", message: `cannot open ${c.serial?.device || "?"} (in this demo an IMST or Amber stick is on ${WMSIM.device}, a raw gateway on ${WMSIM.host}:${WMSIM.port})`}};
    return String(c.host || "").trim() === WMSIM.host && Number(c.port) === WMSIM.port ? (recv === "raw" ? {} : {error: {code: "TIMEOUT", message: `the ${recv} receiver did not confirm the link mode: ${WMSIM.host}:${WMSIM.port} forwards raw telegrams — choose "Gateway sending hex telegrams"`}})
      : {error: {code: "CONN_REFUSED", message: `${c.host || "?"}:${c.port || "?"}: connection refused (in this demo the gateway is ${WMSIM.host}:${WMSIM.port})`}};
  }
  function wmMeter(cfg, d, ms) {
    const m = WM_METERS(ms).find((x) => x.id === d?.meter_id);
    if (!m) return {error: {code: "TIMEOUT", message: `meter ${d?.meter_id || "?"} not heard (in this demo 12345678, 23456789, 34567890 and 99999999 transmit)`}};
    if (m.mode && !d.key_ref) return {error: {code: "AUTH_FAILED", message: `key: meter ${m.id} sends encrypted telegrams (mode ${m.mode}): add its AES key`}};
    if (m.mode && !hexKeyOk(d.key_ref, m.key)) return {error: {code: "AUTH_FAILED", message: m.mode === 7 ? "authentication code (AFL MAC) does not match: wrong key" : "key: the decrypted telegram does not start with 2F 2F: wrong key"}};
    return {m};
  }
  const recMatch = (recs, a) => a.record !== undefined ? recs[Number(a.record)] : recs.find((x) => x[0] === a.quantity && x[1] === Number(a.storage || 0) && x[2] === Number(a.tariff || 0));
  function meterAccess(cfg, d) {
    if (cfg.type === "dlms") return dlmsAccess(d);
    if (cfg.type === "iec62056") return iecAccess62056(d);
    if (cfg.type === "mbus") return !mbusLineOk(cfg.connection) ? {error: {code: "CONN_REFUSED", message: `${lineTextMock(cfg.connection)}: no answer (in this demo the M-Bus gateway is ${MBUSSIM.host}:${MBUSSIM.port})`}}
      : mbusFind(d, now()) ? {} : {error: {code: "CONN_TIMEOUT", message: `no answer from ${d.secondary_address !== undefined ? `meter ${d.secondary_address}` : `address ${d.primary_address}`}`}};
    const rx = wmReceiverOk(cfg.connection);
    return rx.error ? rx : wmMeter(cfg, d, now());
  }
  const lineTextMock = (c) => c.transport === "serial" ? c.serial?.device || "serial port" : `${c.host || "?"}:${c.port || "?"}`;
  function meterValue(cfg, p, ms) {
    const a = p.address, d = (cfg.connection.devices || []).find((x) => x.id === a.device);
    let got;
    if (cfg.type === "dlms") got = dlmsRead(cfg, a, ms);
    else if (cfg.type === "iec62056") { const acc = iecAccess62056(d), line = acc.error ? null : iecFind(iecReadout(acc.meter, ms), a.code);
      got = acc.error ? {f: ["CONN"]} : !line ? {f: ["NOT_FOUND"]} : {v: line[a.value_index ? 3 : 1] ?? null}; }
    else { const m = cfg.type === "mbus" ? mbusFind(d, ms) : wmMeter(cfg, d, ms).m, rec = m ? recMatch(m.recs, a) : null;
      got = !m ? {f: ["CONN"]} : !rec ? {f: ["NOT_FOUND"]} : {v: rec[3]}; }
    if (got.f) return got.f[0] === "CONN" ? null : {v: null, q: 4, f: got.f};
    const v = coerce(got.v, p.data_type);
    return v === undefined || Number.isNaN(v) ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: typeof v === "number" ? scale(p, v) : v, q: 192};
  }
  async function meterTest(cfg) {
    const c = cfg.connection, ms = now();
    await sleep(cfg.type === "wmbus" ? 1600 : cfg.type === "iec62056" ? rnd(900, 1600) : rnd(250, 700));
    return {devices: (c.devices || []).map((d) => {
      const acc = meterAccess(cfg, d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: acc.error.code.includes("TIMEOUT") ? 5000 : r(rnd(5, 30), 1), error: acc.error, ...(cfg.type === "wmbus" ? {info: {heard_meters: 4}} : {})};
      if (cfg.type === "dlms") return {id: d.id, ok: true, latency_ms: r(rnd(60, 180), 1), info: {security: {none: "none (public client)", low: "low-level (password)", high_gmac: "high-level HLS-GMAC, AES-GCM-128"}[acc.auth],
        client_sap: d.client_sap ?? 16, max_pdu: 512, conformance: ["get", "selective-access", "block-transfer-with-get", "multiple-references"], ...(acc.auth === "high_gmac" ? {system_title: "4F50434D45544552"} : {}),
        ...(acc.auth === "none" ? {} : {serial_number: DLMSSIM.serial, logical_device_name: "OPC2026000417MTR", firmware: "1.4.2"}), meter_time: iso(ms).slice(0, 19) + "Z", clock_offset_s: 2, objects: dlmsObjects(ms).length}};
      if (cfg.type === "iec62056") return {id: d.id, ok: true, latency_ms: r(rnd(2500, 4200), 1), info: {manufacturer: "OPC", identification: IECSIM.meters[acc.meter], mode: d.mode || "C", max_baud: 9600, lines: iecReadout(acc.meter, ms).length, meter_number: acc.meter === "418" ? "50418031" : "50471107"}};
      if (cfg.type === "mbus") { const m = mbusFind(d, ms); return {id: d.id, ok: true, latency_ms: r(rnd(150, 400), 1), info: {meter_id: m.id, manufacturer: m.man, medium: m.medium, version: 1, telegrams: m.id === "22222222" ? 2 : 1, records: m.recs.length}}; }
      return {id: d.id, ok: true, latency_ms: 8000, info: {manufacturer: acc.m.man, medium: acc.m.medium, security_mode: acc.m.mode, records: acc.m.recs.length, rssi_dbm: (c.receiver || "imst") === "raw" ? null : acc.m.rssi, heard_meters: 4}};
    })};
  }
  function recItems(dev, recs) {
    return recs.map((x, k) => ({path: `${dev}/${k}`, name: `${x[0]}${x[1] ? `/storage${x[1]}` : ""}${x[2] ? `/tariff${x[2]}` : ""}`.replace(/_/g, " "), kind: "variable", has_children: false,
      data_type: typeof x[3] === "string" ? "string" : Number.isInteger(x[3]) && ["d", ""].includes(x[4]) ? "int" : "float",
      address: {device: dev, quantity: x[0], ...(x[1] ? {storage: x[1]} : {}), ...(x[2] ? {tariff: x[2]} : {})}, info: {record: k, sample: String(x[3]), ...(x[4] ? {unit: x[4]} : {})}}));
  }
  function meterBrowse(cfg, args) {
    const c = cfg.connection, ds = c.devices || [], path = String(args.path || ""), ms = now();
    if (cfg.type === "wmbus") {
      const rx = wmReceiverOk(c);
      if (rx.error) return {error: rx.error};
      if (!path) {
        const items = ds.map((d) => { const m = WM_METERS(ms).find((x) => x.id === d.meter_id), acc = wmMeter(cfg, d, ms);
          return {path: d.id, name: d.name || d.id, kind: "folder", has_children: Boolean(m), info: {meter_id: d.meter_id, heard: Boolean(m), ...(m ? {manufacturer: m.man, medium: m.medium, rssi_dbm: m.rssi} : {}), ...(acc.error && m ? {error: acc.error.message} : {})}}; });
        for (const m of WM_METERS(ms)) if (!ds.some((d) => d.meter_id === m.id))
          items.push({path: `heard:${m.id}`, name: `${m.man} ${m.medium} ${m.id}`, kind: "folder", has_children: false, info: {found: true, rssi_dbm: m.rssi, count: 3, encrypted: Boolean(m.mode), security_mode: m.mode},
            device_entry: {id: `m-${m.id}`, meter_id: m.id, name: `${m.medium[0].toUpperCase()}${m.medium.slice(1)} meter ${m.id}`}});
        return {items};
      }
      const d = ds.find((x) => x.id === path), acc = wmMeter(cfg, d, ms);
      if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
      return acc.error ? {error: acc.error} : {items: recItems(path, acc.m.recs)};
    }
    if (!path) {
      const items = ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {}}));
      if (cfg.type === "mbus") items.push({path: "scan:primary", name: "Search the bus by primary address (1-250, about a minute)", kind: "folder", has_children: true},
        {path: "scan:secondary", name: "Search the bus by secondary address (meter number)", kind: "folder", has_children: true});
      return {items};
    }
    if (path.startsWith("scan:")) {
      if (!mbusLineOk(c)) return {error: meterAccess(cfg, {primary_address: 1}).error};
      const sec = path === "scan:secondary";
      return {items: MBUS_METERS(ms).filter((m) => sec || m.pri !== null).map((m) => { const e = sec ? {id: `m-${m.id}`, secondary_address: m.id, name: `${m.man} ${m.medium} ${m.id}`} : {id: `m-${m.id}`, primary_address: m.pri, name: `${m.man} ${m.medium} ${m.id}`};
        return {path: `${path}/${e.id}`, name: e.name, kind: "folder", has_children: false, info: {found: true, meter_id: m.id, manufacturer: m.man, medium: m.medium, ...(sec ? {secondary_address: m.id} : {primary_address: m.pri})}, device_entry: e}; })};
    }
    const [dev, ...rest] = path.split("/"), d = ds.find((x) => x.id === dev);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${dev}'`}};
    const acc = meterAccess(cfg, d);
    if (acc.error) return {error: acc.error};
    if (cfg.type === "mbus") return {items: recItems(dev, mbusFind(d, ms).recs)};
    if (cfg.type === "iec62056") return {items: iecReadout(acc.meter, ms).flatMap((x) => [{path: `${dev}/${x[0]}/0`, name: x[3] ? `${x[0]} (1 of 2)` : x[0], kind: "variable", has_children: false,
      data_type: /^-?\d+\.\d+$/.test(x[1]) ? "float" : "string", address: {device: dev, code: x[0]}, info: {sample: x[1], ...(x[2] ? {unit: x[2]} : {})}},
      ...(x[3] ? [{path: `${dev}/${x[0]}/1`, name: `${x[0]} (2 of 2)`, kind: "variable", has_children: false, data_type: "string", address: {device: dev, code: x[0], value_index: 1}, info: {sample: x[3]}}] : [])])};
    if (rest.length) return {items: [["0.0.1.0.0.255", 8, "Clock"], ["0.0.96.10.1.255", 1, "Status"], ["1.0.1.8.0.255", 3, "Active energy import (+A)", "Wh"], ["1.0.2.8.0.255", 3, "Active energy export (−A)", "Wh"]].map(([o, cls, n, u]) => ({
      path: `${path}/${o}`, name: `${o} · ${n}`, kind: "variable", has_children: false, info: {class: `${cls}`, capture_period_s: 900, ...(u ? {unit: u} : {})},
      ...(cls === 8 ? {} : {address: {device: dev, obis: rest.join("/"), class_id: 7, column: o}, data_type: "float"})}))};
    return {items: dlmsObjects(ms).map(([o, cls, n, v, u, dt]) => cls === 7 ? {path: `${dev}/${o}`, name: `${o} · ${n}`, kind: "folder", has_children: true, info: {class: "7 Profile generic"}}
      : cls === 15 ? {path: `${dev}/${o}`, name: `${o} · ${n}`, kind: "variable", has_children: false, info: {class: "15 Association LN", access: "not a value"}}
      : {path: `${dev}/${o}`, name: `${o} · ${n}`, kind: "variable", has_children: false, data_type: dt, address: {device: dev, obis: o, ...(cls === 3 ? {} : {class_id: cls})},
        info: {class: `${cls}`, ...(acc.auth === "none" && cls === 3 ? {access: "read-write-denied"} : {sample: String(v)}), ...(u ? {unit: u} : {})}})};
  }
  function validateMeter(cfg, e) {
    const c = cfg.connection || {}, ds = c.devices || [], ids = new Set(ds.map((d) => d.id));
    ds.forEach((d, i) => {
      if (cfg.type === "dlms" || cfg.type === "iec62056") { if (d.transport === "serial" ? !d.serial?.device : !d.host) e.push(`connection/devices/${i}: '${d.transport === "serial" ? "serial" : "host"}' is a required property`); }
      if (cfg.type === "iec62056" && d.transport !== "serial" && !d.port) e.push(`connection/devices/${i}: 'port' is a required property`);
      if (cfg.type === "dlms" && d.auth === "low" && !d.password_ref) e.push(`connection/devices/${i}: 'password_ref' is a required property`);
      if (cfg.type === "dlms" && d.auth === "high_gmac") ["system_title", "encryption_key_ref", "authentication_key_ref"].forEach((k) => { if (!d[k]) e.push(`connection/devices/${i}: '${k}' is a required property`); });
      if (cfg.type === "mbus" && (d.primary_address === undefined) === (d.secondary_address === undefined)) e.push(`${d.id}: give either primary_address or secondary_address`);
      if (cfg.type === "wmbus" && !/^\d{8}$/.test(d.meter_id || "")) e.push(`connection/devices/${i}/meter_id: '${d.meter_id || ""}' does not match '^[0-9]{8}$'`);
    });
    if ((cfg.type === "mbus" || cfg.type === "wmbus") && (c.transport === "serial" ? !c.serial?.device : !c.host)) e.push(`connection: '${c.transport === "serial" ? "serial" : "host"}' is a required property`);
    if (cfg.type === "iec62056" && ds.length > 1 && ds.some((d) => !d.address)) e.push("connection/devices: several meters share a line: each needs its device address");
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (!ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if (cfg.type === "dlms" && !/^\s*\d{1,3}[-.]\d{1,3}[:.]\d{1,3}\.\d{1,3}\.\d{1,3}([.*]\d{1,3})?\s*$/.test(a.obis || "")) e.push(`points/${i}/address/obis: '${a.obis || ""}' is not an OBIS code A.B.C.D.E.F`);
      if (cfg.type === "dlms" && a.class_id === 7 && !a.column) e.push(`${p.tag_id}: a load profile point needs the column (the OBIS code of the captured value)`);
      if (cfg.type === "iec62056" && !/^[0-9A-Za-z.:*&\-]{1,32}$/.test(a.code || "")) e.push(`points/${i}/address/code: '${a.code || ""}' is not a data line code such as 1.8.0`);
      if ((cfg.type === "mbus" || cfg.type === "wmbus") && (a.record === undefined) === !a.quantity) e.push(`${p.tag_id}: give either record (position) or quantity`); });
  }

  // ------------------------------------------------------------------ oil & gas / process: HART instruments, the rig (WITS0, WITSML, ETP), OPC Classic via the bridge
  const OG_TYPES = ["hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"];
  const RIG = {user: "opcare", password: "rig-data", wits: {host: "10.50.1.15", port: 5001}, witsml: "https://witsml.rig7.example.com/witsml/store", etp: "wss://etp.rig7.example.com/etp",
    well: "w-zohr-7", wellbore: "wb-zohr-7-st0", timeLog: "eml:///witsml20.Log(6f1c2a40-0b7e-4c1e-9a52-2f6c0d1e7a01)", depthLog: "eml:///witsml20.Log(6f1c2a40-0b7e-4c1e-9a52-2f6c0d1e7a02)"};
  const RIG_CH = [["BITDEP", "m", "Bit depth", "0108"], ["HOLEDEP", "m", "Hole depth", "0110"], ["BLKPOS", "m", "Block position", "0112"], ["ROP", "m/h", "Rate of penetration", "0113"],
    ["HKLD", "kN", "Hookload", "0114"], ["WOB", "kN", "Weight on bit", "0116"], ["TORQUE", "kN.m", "Rotary torque", "0118"], ["RPM", "rpm", "Rotary speed", "0120"],
    ["SPP", "kPa", "Standpipe pressure", "0121"], ["SPM1", "1/min", "Pump 1 stroke rate", "0123"], ["TVA", "m3", "Active tank volume", "0126"], ["FLOWIN", "L/min", "Flow in", "0130"],
    ["MWIN", "kg/m3", "Mud density in", "0132"], ["GASA", "%", "Total gas", "0140"]];
  const RIG_T0 = Date.UTC(2026, 11, 1) / 1000;
  function rigModel(ms) {
    const e = ms / 1000 - RIG_T0, cycle = e % 1800, drilling = cycle < 1620;
    const hole = 3000 + Math.floor(e / 1800) * 1620 * 18 / 3600 + Math.min(cycle, 1620) * (18 / 3600);
    return {BITDEP: r(drilling ? hole : hole - 0.5, 2), HOLEDEP: r(hole, 2), BLKPOS: r(drilling ? 28 - (cycle / 1620) * 27 : 28, 2),
      ROP: r(drilling ? 18 + 4 * Math.sin(e / 600) + 2 * Math.sin(e / 97) : 0, 2), HKLD: r(drilling ? 1180 - 95 * Math.sin(e / 300) : 1450, 1),
      WOB: r(drilling ? 95 + 12 * Math.sin(e / 300) : 0, 1), TORQUE: r(drilling ? 18.5 + 2 * Math.sin(e / 45) : 0, 2), RPM: r(drilling ? 120 + 5 * Math.sin(e / 33) : 0, 1),
      SPP: r(drilling ? 21500 + 400 * Math.sin(e / 120) : 300, 0), SPM1: drilling ? 95 : 0, TVA: r(82.4 + 0.6 * Math.sin(e / 900), 2),
      FLOWIN: r(drilling ? 2850 + 40 * Math.sin(e / 200) : 0, 0), MWIN: r(1210 + 2 * Math.sin(e / 1800), 1), GASA: r(Math.max(0, 0.8 + 0.6 * Math.sin(e / 400) + (cycle > 900 && cycle < 960 ? 1.5 : 0)), 2)};
  }
  function witsItems(ms) {
    const m = rigModel(ms), d = new Date(ms), p2 = (x) => String(x).padStart(2, "0");
    const out = {"0101": "ZOHR-7", "0105": `${p2(d.getUTCFullYear() % 100)}${p2(d.getUTCMonth() + 1)}${p2(d.getUTCDate())}`, "0106": `${p2(d.getUTCHours())}${p2(d.getUTCMinutes())}${p2(d.getUTCSeconds())}`};
    RIG_CH.forEach(([mn, , , w]) => { out[w] = m[mn].toFixed(2); });
    return out;
  }
  const WITS_NAMES_MOCK = {"0101": ["Well identifier"], "0105": ["Date", "YYMMDD"], "0106": ["Time", "HHMMSS"], ...Object.fromEntries(RIG_CH.map(([, u, n, w]) => [w, [n, u]]))};
  // HART: a HART-IP multiplexer with three instruments behind it, an H2S detector on HART-IP, and a FSK loop with two transmitters
  const HARTSIM = {mux: {host: "10.40.2.21", port: 5094}, gas: {host: "10.40.2.22", port: 5094}, serial: "/dev/ttyUSB0",
    subs: [{uid: "21A000A101", tag: "PT-101", long: "PT-101 Wellhead pressure", card: 1, channel: 0, units: ["kPa", "°C", "°C", "%"], pv: (t) => 5400 + 120 * Math.sin(t / 50), lo: 0, hi: 10000},
           {uid: "21A100A102", tag: "TT-102", long: "TT-102 Separator temperature", card: 1, channel: 1, units: ["°C", "°C"], pv: (t) => 64 + 1.5 * Math.sin(t / 80), lo: 0, hi: 150},
           {uid: "21A200A103", tag: "FT-103", long: "FT-103 Export oil Coriolis", card: 1, channel: 2, units: ["kg/h", "kg/m3", "°C", "t"], pv: (t) => 41250 + 900 * Math.sin(t / 40), lo: 0, hi: 80000}],
    gasDev: {uid: "21B000B001", tag: "AT-201", long: "AT-201 H2S gas detector", units: ["ppm", "°C"], pv: (t) => Math.max(0, 1.2 + 0.8 * Math.sin(t / 70)), lo: 0, hi: 50},
    loop: {1: {uid: "21C000C001", tag: "LT-301", long: "LT-301 Crude tank level", rev: 6, units: ["m", "m3"], pv: (t) => 6.3 + 0.4 * Math.sin(t / 300), lo: 0, hi: 12},
           2: {uid: "21C100C002", tag: "PT-302", long: "PT-302 Pump discharge", rev: 5, units: ["bar"], pv: (t) => 18.2 + 0.6 * Math.sin(t / 45), lo: 0, hi: 40}}};
  function hartInstrument(cfg, d) {
    const ds = cfg.connection.devices || [];
    if (!d) return {error: {code: "ADDR_INVALID", message: "unknown instrument"}};
    if (d.via) {
      const gw = ds.find((x) => x.id === d.via), g = gw && hartInstrument(cfg, gw);
      if (!gw) return {error: {code: "CFG_INVALID", message: `${d.id}: gateway '${d.via}' is not configured`}};
      if (g.error) return g;
      if (g.inst !== "mux") return {error: {code: "TIMEOUT", message: `${d.via} is not a multiplexer: it lists no sub-devices`}};
      const s = HARTSIM.subs.find((x) => x.uid === String(d.unique_id || "").toUpperCase());
      return s ? {inst: s, rev: 7} : {error: {code: "TIMEOUT", message: `no instrument ${d.unique_id} behind ${d.via} (browse lists PT-101, TT-102, FT-103)`}};
    }
    if (d.transport === "serial") {
      if ((d.serial?.device || "") !== HARTSIM.serial) return {error: {code: "CONN_REFUSED", message: `${d.serial?.device || "serial port"}: no such port (in this demo the HART modem is ${HARTSIM.serial})`}};
      const s = HARTSIM.loop[d.polling_address ?? 0];
      return s ? {inst: s, rev: s.rev} : {error: {code: "TIMEOUT", message: `no answer at polling address ${d.polling_address ?? 0} (instruments at 1 and 2)`}};
    }
    if (d.host === HARTSIM.mux.host && Number(d.port || 5094) === 5094) return {inst: "mux", rev: 7};
    if (d.host === HARTSIM.gas.host && Number(d.port || 5094) === 5094) return {inst: HARTSIM.gasDev, rev: 7};
    return {error: {code: "CONN_TIMEOUT", message: `${d.host || "?"}:${d.port || 5094}: no HART-IP session (in this demo: multiplexer ${HARTSIM.mux.host}, detector ${HARTSIM.gas.host})`}};
  }
  function hartVars(s, ms) {
    if (s === "mux") return {pv: 100, units: ["%"], current: 20, pct: 100};
    const t = ms / 1000, pv = s.pv(t), pct = (pv - s.lo) / (s.hi - s.lo) * 100;
    return {pv: r(pv, 3), sv: s.units[1] ? r(38 + 2 * Math.sin(t / 90), 2) : undefined, tv: s.units[2] ? r(31 + Math.sin(t / 120), 2) : undefined, qv: s.units[3] ? r(1250 + t / 3600 * 41.25 % 1e5, 1) : undefined,
      units: s.units, current: r(4 + 16 * pct / 100, 3), pct: r(pct, 3)};
  }
  function opcAccess(cfg, which) {
    const c = cfg.connection || {};
    if (cfg.edge_id !== OPCSIM.edge) return {error: {code: "TIMEOUT", message: `no answer from edge node '${cfg.edge_id || "?"}': is its OPC Classic bridge installed and running? (in this demo: ${OPCSIM.edge})`}};
    if (which === "hda") return (c.hda_progid || "") === OPCSIM.hda ? {} : {error: {code: "CONN_REFUSED", message: `cannot start ${c.hda_progid}: class not registered (in this demo: ${OPCSIM.hda})`}};
    return (c.server_progid || "") === OPCSIM.da ? {} : {error: {code: "CONN_REFUSED", message: `cannot start ${c.server_progid || c.server_clsid}: class not registered (in this demo: ${OPCSIM.da})`}};
  }
  const OPCSIM = {edge: "opc-host-01", da: "Opcare.Sim.DA.1", hda: "Opcare.Sim.HDA.1"};
  function opcValues(ms) {
    const t = ms / 1000;
    return {"Plant.Separator.PT101.PV": [r(42.5 + 1.2 * Math.sin(t / 40), 3), "bar"], "Plant.Separator.LT102.PV": [r(55 + 4 * Math.sin(t / 90), 2), "%"],
      "Plant.Separator.TT103.PV": [r(68.4 + 0.8 * Math.sin(t / 60), 2), "°C"], "Plant.Compressor.K201.Speed": [r(9450 + 60 * Math.sin(t / 25), 1), "rpm"],
      "Plant.Compressor.K201.Running": [true], "Plant.Compressor.K201.Alarm": [Math.floor(t / 300) % 7 === 0], "Plant.Export.FT301.Total": [r(1.25e6 + (t % 1e6) * 0.9, 1), "m³"],
      "Simulation.Random.Real8": [r(50 + 30 * Math.sin(t / 7), 4)]};
  }
  const storeAuth = (c, url) => (c.url || "").replace(/\/$/, "") !== url ? {error: {code: "CONN_REFUSED", message: `${c.url || "?"}: no such server (in this demo: ${url})`}}
    : (c.auth || "basic") === "basic" && (c.username !== RIG.user || String(secrets.get(c.password_ref) || "") !== RIG.password) ? {error: {code: "AUTH_FAILED", message: `HTTP 401: user ${c.username || "?"} was refused (in this demo: ${RIG.user} / ${RIG.password})`}}
    : (c.auth === "bearer" || c.auth === "none") ? {error: {code: "AUTH_FAILED", message: "the store asks for a user name and password"}} : {};
  function ogAccess(cfg, d) {
    if (MF_TYPES.includes(cfg.type)) return mfAccess(cfg, d);
    if (DC_TYPES.includes(cfg.type)) return dcAccess(cfg, d);
    if (VI_TYPES.includes(cfg.type)) return viAccess(cfg, d);
    if (WL_TYPES.includes(cfg.type)) return wlAccess(cfg, d);
    if (TR_TYPES.includes(cfg.type)) return trAccess(cfg, d);
    if (IT_TYPES.includes(cfg.type)) return itAccess(cfg, d);
    if (VM_TYPES.includes(cfg.type)) return vmAccess(cfg, d);
    if (EN_TYPES.includes(cfg.type)) return enAccess(cfg, d);
    const c = cfg.connection || {};
    if (cfg.type === "hart") return hartInstrument(cfg, d);
    if (cfg.type === "wits0") {
      const m = c.mode || "client";
      if (m === "serial") return {error: {code: "CONN_REFUSED", message: `${c.serial?.device || "serial port"}: no such port (in this demo the EDR is on TCP ${RIG.wits.host}:${RIG.wits.port})`}};
      if (m === "listen") return (c.allowed_senders || []).includes(RIG.wits.host) ? {} : {error: {code: "TIMEOUT", message: `the rig did not connect (the EDR ${RIG.wits.host} sends to port ${c.bind_port}; add it to the accepted addresses)`}};
      return c.host === RIG.wits.host && Number(c.port) === RIG.wits.port ? {} : {error: {code: "CONN_REFUSED", message: `${c.host || "?"}:${c.port || "?"}: connection refused (in this demo: ${RIG.wits.host}:${RIG.wits.port})`}};
    }
    if (cfg.type === "witsml") {
      const a = storeAuth(c, RIG.witsml);
      if (a.error) return a;
      if (!d) return {};
      return d.uid_well === RIG.well && d.uid_wellbore === RIG.wellbore && ["log-time", "log-depth"].includes(d.uid_log) ? {log: d.uid_log}
        : {error: {code: "POINT_NOT_FOUND", message: `-433 the object does not exist: log ${d.uid_log} in ${d.uid_well} / ${d.uid_wellbore}`}};
    }
    if (cfg.type === "etp") {
      const a = storeAuth(c, RIG.etp);
      if (a.error) return a;
      if (!d) return {};
      return d.uri === RIG.timeLog || d.uri === RIG.depthLog ? {log: d.uri === RIG.timeLog ? "time" : "depth"} : {error: {code: "POINT_NOT_FOUND", message: `ENOT_FOUND: ${d.uri}`}};
    }
    return opcAccess(cfg, d?.id);
  }
  function ogValue(cfg, p, ms) {
    if (MF_TYPES.includes(cfg.type)) return mfValue(cfg, p, ms);
    if (DC_TYPES.includes(cfg.type)) return dcValue(cfg, p, ms);
    if (VI_TYPES.includes(cfg.type)) return viValue(cfg, p, ms);
    if (WL_TYPES.includes(cfg.type)) return wlValue(cfg, p, ms);
    if (TR_TYPES.includes(cfg.type)) return trValue(cfg, p, ms);
    if (IT_TYPES.includes(cfg.type)) return itValue(cfg, p, ms);
    if (VM_TYPES.includes(cfg.type)) return vmValue(cfg, p, ms);
    if (EN_TYPES.includes(cfg.type)) return enValue(cfg, p, ms);
    const a = p.address || {}, c = cfg.connection;
    if (cfg.type === "hart") {
      const d = (c.devices || []).find((x) => x.id === a.device), acc = hartInstrument(cfg, d);
      if (acc.error) return {v: null, q: 24};
      const v = hartVars(acc.inst, ms), w = a.variable || "pv";
      if (w === "device_status") return {v: 0, q: 192};
      if (w === "loop_current") return {v: scale(p, v.current), q: 192};
      if (w === "percent_range") return {v: scale(p, v.pct), q: 192};
      if (w === "device_variable") { if (acc.rev < 6) return {v: null, q: 4, f: ["OP_UNSUPPORTED"]}; const x = [v.pv, v.sv, v.tv, v.qv][a.code ?? 0]; return x === undefined ? {v: null, q: 4, f: ["NOT_FOUND"]} : {v: scale(p, x), q: 192}; }
      const x = v[w];
      return x === undefined ? {v: null, q: 4, f: ["NOT_FOUND"]} : {v: scale(p, x), q: 192};
    }
    if (cfg.type === "wits0") { const x = witsItems(ms)[a.item]; return x === undefined ? null : {v: p.data_type === "string" ? x : scale(p, Number(x)), q: 192}; }
    if (cfg.type === "witsml" || cfg.type === "etp") {
      const d = (c.devices || []).find((x) => x.id === a.device), acc = ogAccess(cfg, d);
      if (acc.error) return {v: null, q: 4, f: ["POINT_NOT_FOUND"]};
      if (a.mnemonic === "@index") return {v: acc.log === "log-depth" || acc.log === "depth" ? String(rigModel(ms).HOLEDEP) : iso(Math.floor(ms / 5000) * 5000), q: 192};
      const m = rigModel(Math.floor(ms / 5000) * 5000), x = m[a.mnemonic];
      const depthOk = ["ROP", "WOB", "RPM", "GASA", "TORQUE"].includes(a.mnemonic);
      return x === undefined || ((acc.log === "log-depth" || acc.log === "depth") && !depthOk) ? {v: null, q: 4, f: ["NOT_FOUND"]} : {v: scale(p, x), q: 192};
    }
    const vals = opcValues(a.source === "hda" ? Math.floor(ms / 10000) * 10000 : ms), x = vals[a.item_id];
    if (a.item_id === "Plant.Export.FT301.Status") return {v: null, q: 4, f: ["ACCESS_DENIED"]};
    if (!x) return {v: null, q: 4, f: ["NOT_FOUND"]};
    return {v: typeof x[0] === "boolean" ? (p.data_type === "bool" ? x[0] : x[0] ? 1 : 0) : scale(p, x[0]), q: 192};
  }
  const ogDevices = (cfg) => WL_TYPES.includes(cfg.type) ? wlDevices(cfg) : VI_TYPES.includes(cfg.type) ? viDevices(cfg) : DC_TYPES.includes(cfg.type) ? dcDevices(cfg) : TR_TYPES.includes(cfg.type) ? trDevices(cfg) : MF_TYPES.includes(cfg.type) ? mfDevices(cfg) : IT_TYPES.includes(cfg.type) ? (cfg.type === "flow" ? cfg.connection.devices || [] : [{id: "server"}]) : EN_TYPES.includes(cfg.type) ? cfg.connection.devices || [] : VM_TYPES.includes(cfg.type) ? vmDevices(cfg) : cfg.type === "wits0" ? [{id: "feed"}] : cfg.type === "opcda" ? [{id: "da"}, ...(cfg.connection?.hda_progid ? [{id: "hda"}] : [])] : cfg.connection.devices || [];
  const ogDevOf = (cfg, p) => WL_TYPES.includes(cfg.type) ? wlDevOf(cfg, p) : VI_TYPES.includes(cfg.type) ? viDevOf(cfg, p) : DC_TYPES.includes(cfg.type) ? dcDevOf(cfg, p) : TR_TYPES.includes(cfg.type) ? trDevOf(cfg, p) : MF_TYPES.includes(cfg.type) ? mfDevOf(cfg, p) : IT_TYPES.includes(cfg.type) ? (cfg.type === "flow" ? p.address?.device : "server") : EN_TYPES.includes(cfg.type) ? p.address?.device : VM_TYPES.includes(cfg.type) ? vmDevOf(cfg, p) : cfg.type === "wits0" ? "feed" : cfg.type === "opcda" ? (p.address?.source === "hda" ? "hda" : "da") : p.address.device;
  async function ogTest(cfg) {
    if (MF_TYPES.includes(cfg.type)) return mfTest(cfg);
    if (DC_TYPES.includes(cfg.type)) return dcTest(cfg);
    if (VI_TYPES.includes(cfg.type)) return viTest(cfg);
    if (WL_TYPES.includes(cfg.type)) return wlTest(cfg);
    if (TR_TYPES.includes(cfg.type)) return trTest(cfg);
    if (IT_TYPES.includes(cfg.type)) return itTest(cfg);
    if (VM_TYPES.includes(cfg.type)) return vmTest(cfg);
    if (EN_TYPES.includes(cfg.type)) return enTest(cfg);
    const c = cfg.connection, ms = now();
    await sleep(cfg.type === "wits0" ? 2600 : cfg.type === "opcda" ? rnd(500, 900) : rnd(250, 700));
    return {devices: ogDevices(cfg).map((d) => {
      const acc = ogAccess(cfg, d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: /TIMEOUT/.test(acc.error.code) ? 5000 : r(rnd(3, 30), 1), error: acc.error};
      if (cfg.type === "hart") { const s = acc.inst === "mux" ? {uid: "21AF00AF01", tag: "MUX-1", long: "MUX-1 Wellpad HART multiplexer"} : acc.inst, v = hartVars(acc.inst, ms);
        return {id: d.id, ok: true, latency_ms: r(d.transport === "serial" ? rnd(280, 420) : rnd(2, 9), 1), info: {manufacturer: "Opcare (simulated)", unique_id: s.uid, tag: s.tag, long_tag: s.long,
          hart_revision: acc.rev, config_counter: 3, io_system: acc.inst === "mux", pv: v.pv, pv_unit: v.units[0], loop_current_ma: v.current, status: []}}; }
      if (cfg.type === "wits0") return {id: d.id, ok: true, latency_ms: 2600, info: {blocks: 2, items: 17, records: ["01"], bad_lines: 0, sample: witsItems(ms), ...(c.mode === "listen" ? {peer: RIG.wits.host} : {})}};
      if (cfg.type === "witsml") return {id: d.id, ok: true, latency_ms: r(rnd(40, 120), 1), info: {server: "Opcare simulated rig store", vendor: "Opcare Smart Services", versions: "1.4.1.1,1.3.1.1",
        log: acc.log === "log-time" ? "Surface time log 5 s" : "Depth log 0.5 m", well: "ZOHR-7", wellbore: "ZOHR-7 ST0", index_type: acc.log === "log-time" ? "date time" : "measured depth",
        index_curve: acc.log === "log-time" ? "TIME" : "DEPTH", curves: acc.log === "log-time" ? 15 : 5, growing: true}};
      if (cfg.type === "etp") return {id: d.id, ok: true, latency_ms: r(rnd(30, 90), 1), info: {server: "Opcare simulated ETP store", server_version: "1.2.0", protocols: [3, 21],
        channels: acc.log === "time" ? 14 : 4, active: acc.log === "time" ? 14 : 4, index_kinds: [acc.log === "time" ? "DateTime" : "MeasuredDepth"]}};
      return d.id === "hda" ? {id: "hda", ok: true, latency_ms: r(rnd(5, 20), 1), info: {state: "up", version: "1.20.0", max_return_values: 500, vendor: "Opcare simulated OPC HDA server", status: "OK", server: OPCSIM.hda}}
        : {id: "da", ok: true, latency_ms: r(rnd(5, 20), 1), info: {state: "running", vendor: "Opcare simulated OPC DA server", version: "3.0.1", groups: 1, revised_update_ms: Math.max(100, cfg.acquisition?.default_scan_ms || 1000), server: OPCSIM.da,
          items_checked: (cfg.points || []).filter((p) => p.address?.source !== "hda").length, items_rejected: (cfg.points || []).filter((p) => p.address?.source !== "hda" && !opcValues(ms)[p.address?.item_id]).map((p) => `${p.address.item_id}: unknown item id`)}};
    })};
  }
  function ogBrowse(cfg, args) {
    if (MF_TYPES.includes(cfg.type)) return mfBrowse(cfg, args);
    if (DC_TYPES.includes(cfg.type)) return dcBrowse(cfg, args);
    if (VI_TYPES.includes(cfg.type)) return viBrowse(cfg, args);
    if (WL_TYPES.includes(cfg.type)) return wlBrowse(cfg, args);
    if (TR_TYPES.includes(cfg.type)) return trBrowse(cfg, args);
    if (IT_TYPES.includes(cfg.type)) return itBrowse(cfg, args);
    if (VM_TYPES.includes(cfg.type)) return vmBrowse(cfg, args);
    if (EN_TYPES.includes(cfg.type)) return enBrowse(cfg, args);
    const c = cfg.connection || {}, ds = c.devices || [], path = String(args.path || ""), ms = now();
    if (cfg.type === "hart") {
      if (!path) return {items: [...ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {}})),
        ...ds.filter((d) => !d.via && !d.transport && hartInstrument(cfg, d).inst === "mux").map((d) => ({path: `subdevices:${d.id}`, name: `Instruments behind ${d.name || d.id} (gateway / multiplexer)`, kind: "folder", has_children: true})),
        ...ds.filter((d) => d.transport === "serial").slice(0, 1).map((d) => ({path: `scan:${d.id}`, name: `Search the loop of ${d.name || d.id} (polling addresses 0-15)`, kind: "folder", has_children: true}))]};
      if (path.startsWith("subdevices:")) {
        const gw = ds.find((d) => d.id === path.slice(11)), acc = hartInstrument(cfg, gw);
        if (acc.error) return {error: acc.error};
        return {items: HARTSIM.subs.map((s) => ({path: `${path}/${s.uid}`, name: s.long, kind: "folder", has_children: false,
          device_entry: {id: s.tag.toLowerCase(), name: s.long, via: gw.id, unique_id: s.uid, card: s.card, channel: s.channel},
          info: {found: true, card: s.card, channel: s.channel, unique_id: s.uid, manufacturer: "Opcare (simulated)", hart_revision: 7}}))};
      }
      if (path.startsWith("scan:")) {
        const d = ds.find((x) => x.id === path.slice(5));
        if ((d?.serial?.device || "") !== HARTSIM.serial) return {error: hartInstrument(cfg, d).error};
        return {items: Object.entries(HARTSIM.loop).map(([pa, s]) => ({path: `${path}/${pa}`, name: `${s.tag} at polling address ${pa}`, kind: "folder", has_children: false,
          device_entry: {id: s.tag.toLowerCase(), name: s.long, transport: "serial", serial: {...d.serial}, polling_address: Number(pa), unique_id: s.uid},
          info: {found: true, manufacturer: "Opcare (simulated)", hart_revision: s.rev, polling_address: Number(pa), unique_id: s.uid}}))};
      }
      const d = ds.find((x) => x.id === path), acc = hartInstrument(cfg, d);
      if (acc.error) return {error: acc.error};
      const v = hartVars(acc.inst, ms), u = v.units;
      const names = [["pv", "PV (primary variable)", v.pv, u[0]], ["sv", "SV (secondary variable)", v.sv, u[1]], ["tv", "TV (tertiary variable)", v.tv, u[2]], ["qv", "QV (quaternary variable)", v.qv, u[3]],
        ["loop_current", "Loop current", v.current, "mA"], ["percent_range", "Percent of range", v.pct, "%"]].filter((x) => x[2] !== undefined);
      return {items: [...names.map(([k, n, x, unit]) => ({path: `${path}/${k}`, name: n, kind: "variable", has_children: false, data_type: "float", address: {device: path, variable: k}, info: {unit, sample: x, quality: 192}})),
        ...(acc.rev >= 6 ? names.slice(0, 4).map(([, , x, unit], i) => ({path: `${path}/dv${i}`, name: `Device variable ${i}`, kind: "variable", has_children: false, data_type: "float",
          address: {device: path, variable: "device_variable", code: i}, info: {unit, sample: x, quality: 192}})) : []),
        {path: `${path}/device_status`, name: "Field device status (byte)", kind: "variable", has_children: false, data_type: "int", address: {device: path, variable: "device_status"}, info: {sample: 0}}]};
    }
    const acc = ogAccess(cfg, null);
    if (acc.error) return {error: acc.error};
    if (cfg.type === "wits0") return {items: Object.entries(witsItems(ms)).map(([k, x]) => ({path: k, name: `${k} · ${WITS_NAMES_MOCK[k]?.[0] || "item"}`, kind: "variable", has_children: false,
      data_type: k === "0101" ? "string" : "float", address: {item: k}, info: {sample: x, record: k.slice(0, 2), ...(WITS_NAMES_MOCK[k]?.[1] ? {unit: WITS_NAMES_MOCK[k][1]} : {})}}))};
    if (cfg.type === "witsml") {
      if (!path) return {items: [...ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {uid_log: d.uid_log}})),
        {path: `well:${RIG.well}`, name: "Well ZOHR-7", kind: "folder", has_children: true, info: {field: "Zohr", operator: "Opcare demo operator", status: "drilling"}}]};
      if (path.startsWith("well:")) return {items: [{path: `wellbore:${RIG.well}/${RIG.wellbore}`, name: "Wellbore ZOHR-7 ST0", kind: "folder", has_children: true, info: {status: "drilling", active: "true"}}]};
      if (path.startsWith("wellbore:")) return {items: [["log-time", "Surface time log 5 s", "date time", 15], ["log-depth", "Depth log 0.5 m", "measured depth", 5]].map(([uid, n, it, k]) => ({
        path: `${path}/${uid}`, name: `${n} (${it}, ${k} curves)`, kind: "folder", has_children: false, device_entry: {id: n.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/-+$/, ""), name: n, uid_well: RIG.well, uid_wellbore: RIG.wellbore, uid_log: uid},
        info: {found: true, index_type: it, start: it === "date time" ? iso(ms - 48 * 3600e3) : "3000.0", end: it === "date time" ? iso(Math.floor(ms / 5000) * 5000) : String(rigModel(ms).HOLEDEP), curves: k, growing: true}}))};
      const d = ds.find((x) => x.id === path), da = ogAccess(cfg, d);
      if (da.error) return {error: da.error};
      const m = rigModel(ms), chans = da.log === "log-time" ? RIG_CH : RIG_CH.filter(([mn]) => ["ROP", "WOB", "RPM", "GASA", "TORQUE"].includes(mn));
      return {items: [{path: `${path}/${da.log === "log-time" ? "TIME" : "DEPTH"}`, name: `${da.log === "log-time" ? "TIME" : "DEPTH"} (index)`, kind: "variable", has_children: false, data_type: "string",
        address: {device: path, mnemonic: "@index"}, info: {description: "Index", sample: da.log === "log-time" ? iso(Math.floor(ms / 5000) * 5000) : String(m.HOLEDEP)}},
        ...chans.map(([mn, u, desc]) => ({path: `${path}/${mn}`, name: mn, kind: "variable", has_children: false, data_type: "float", address: {device: path, mnemonic: mn}, info: {description: desc, unit: u, sample: String(m[mn])}}))]};
    }
    if (cfg.type === "etp") {
      if (!path) return {items: [...ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {uri: d.uri}})),
        ...[[RIG.timeLog, "Surface time log"], [RIG.depthLog, "Depth log 0.5 m"]].map(([u, n]) => ({path: `resource:${u}`, name: n, kind: "folder", has_children: false,
          device_entry: {id: n.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/-+$/, ""), name: n, uri: u}, info: {found: true, uri: u, active: true, last_changed: iso(ms)}}))]};
      const d = ds.find((x) => x.id === path), da = ogAccess(cfg, d);
      if (da.error) return {error: da.error};
      const chans = da.log === "time" ? RIG_CH : RIG_CH.filter(([mn]) => ["ROP", "WOB", "RPM", "GASA"].includes(mn));
      return {items: chans.map(([mn, u, desc]) => ({path: `${path}/${mn}`, name: mn, kind: "variable", has_children: false, data_type: "float", address: {device: path, mnemonic: mn},
        info: {unit: u, index: da.log === "time" ? "DateTime" : "MeasuredDepth", status: "Active", description: desc}}))};
    }
    // OPC Classic: da / hda address spaces of the simulated servers
    if (!path) return {items: [{path: "da", name: `OPC DA server ${c.server_progid}`, kind: "folder", has_children: true}, ...(c.hda_progid ? [{path: "hda", name: `OPC HDA historian ${c.hda_progid}`, kind: "folder", has_children: true}] : [])]};
    const [root, ...rest] = path.split("/");
    if (root === "hda" && opcAccess(cfg, "hda").error) return {error: opcAccess(cfg, "hda").error};
    const vals = opcValues(ms), ids = Object.keys(vals).concat(root === "da" ? ["Plant.Export.FT301.Status"] : []), pre = rest.join(".");
    const under = ids.filter((i) => !pre || i.startsWith(pre + ".")).map((i) => (pre ? i.slice(pre.length + 1) : i).split("."));
    const branches = [...new Set(under.filter((x) => x.length > 1).map((x) => x[0]))].sort();
    const leaves = under.filter((x) => x.length === 1).map((x) => x[0]).sort();
    return {items: [...branches.map((b) => ({path: `${path}/${b}`, name: b, kind: "folder", has_children: true})),
      ...leaves.map((l) => { const id = pre ? `${pre}.${l}` : l, x = vals[id];
        return {path: `${path}/${l}`, name: l, kind: "variable", has_children: false, data_type: x ? (typeof x[0] === "boolean" ? "bool" : "float") : "string",
          address: {item_id: id, ...(root === "hda" ? {source: "hda"} : {})}, info: x ? {sample: String(x[0]), quality: 192, ...(x[1] ? {unit: x[1]} : {})} : {access: "write only"}}; })]};
  }
  function validateOg(cfg, e) {
    if (MF_TYPES.includes(cfg.type)) return validateMf(cfg, e);
    if (DC_TYPES.includes(cfg.type)) return validateDc(cfg, e);
    if (VI_TYPES.includes(cfg.type)) return validateVi(cfg, e);
    if (WL_TYPES.includes(cfg.type)) return validateWl(cfg, e);
    if (TR_TYPES.includes(cfg.type)) return validateTr(cfg, e);
    if (IT_TYPES.includes(cfg.type)) return validateIt(cfg, e);
    if (VM_TYPES.includes(cfg.type)) return validateVm(cfg, e);
    if (EN_TYPES.includes(cfg.type)) return validateEn(cfg, e);
    const c = cfg.connection || {}, ds = c.devices || [], ids = new Set(ds.map((d) => d.id));
    if (cfg.type === "hart") ds.forEach((d, i) => {
      if (d.via && !/^[0-9A-Fa-f]{10}$/.test(d.unique_id || "")) e.push(`connection/devices/${i}: 'unique_id' is a required property (10 hex digits)`);
      if (!d.via && d.transport === "serial" && !d.serial?.device) e.push(`connection/devices/${i}: 'serial' is a required property`);
      if (!d.via && d.transport !== "serial" && !d.host) e.push(`connection/devices/${i}: 'host' is a required property`);
      if (d.via && !ids.has(d.via)) e.push(`connection/devices/${i}/via: no device '${d.via}'`); });
    if (cfg.type === "wits0") { const m = c.mode || "client";
      if (m === "client" && !(c.host && c.port)) e.push("connection: a TCP client needs host and port");
      if (m === "listen" && !(c.allowed_senders || []).length) e.push("connection: listening for the EDR needs allowed_senders (the EDR's IP addresses)");
      if (m === "serial" && !c.serial?.device) e.push("connection: 'serial' is a required property"); }
    if (cfg.type === "witsml" || cfg.type === "etp") {
      if (!(cfg.type === "witsml" ? /^https?:\/\//.test(c.url || "") : /^wss?:\/\//.test(c.url || ""))) e.push(`connection/url: '${c.url || ""}' is not a ${cfg.type === "witsml" ? "http(s)" : "ws(s)"} URL`);
      if ((c.auth || "basic") === "basic" && !(c.username && c.password_ref)) e.push("connection: 'username' and 'password_ref' are required");
      ds.forEach((d, i) => { if (cfg.type === "witsml" ? !(d.uid_well && d.uid_wellbore && d.uid_log) : !/^eml:\/\/\//.test(d.uri || "")) e.push(`connection/devices/${i}: ${cfg.type === "witsml" ? "uid_well, uid_wellbore and uid_log are required" : "'uri' must start with eml:///"}`); });
    }
    if (cfg.type === "opcda") {
      if (!/^[a-z0-9][a-z0-9-]{0,62}$/.test(cfg.edge_id || "")) e.push(`edge_id: '${cfg.edge_id || ""}': OPC Classic runs in a Windows bridge; name its edge node`);
      if (!c.server_progid && !c.server_clsid) e.push("connection: 'server_progid' is a required property");
    }
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (["hart", "witsml", "etp"].includes(cfg.type) && !ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if (cfg.type === "wits0" && !/^[0-9]{4}$/.test(a.item || "")) e.push(`points/${i}/address/item: '${a.item || ""}' is not a four-digit WITS item code`);
      if ((cfg.type === "witsml" || cfg.type === "etp") && !a.mnemonic) e.push(`points/${i}/address: 'mnemonic' is a required property`);
      if (cfg.type === "opcda" && !a.item_id) e.push(`points/${i}/address: 'item_id' is a required property`);
      if (cfg.type === "opcda" && a.source === "hda" && !c.hda_progid) e.push(`${p.tag_id}: a history point needs the HDA server (hda_progid)`); });
  }

  // ------------------------------------------------------------------ energy transition: EV chargers behind the OCPP proxy, SunSpec solar + battery
  // (same devices as run_demo.py; the wind turbine is the IEC 61850 demo WTG07 above)
  const EN_TYPES = ["ocpp", "sunspec"];
  const CSMS = {url: "wss://csms.example-emobility.com/ocpp", port: 9000, prefix: "/ocpp"};
  const CHARGERS = {"CP-AC-1": {v: "1.6", vendor: "Opcare", model: "AC22-Sim", serial: "SN-CP-AC-1", firmware: "1.4.2", conns: 2, kw: 11, cycle: 600, on: [60, 420], peer: "10.20.3.11"},
    "CP-DC-1": {v: "2.0.1", vendor: "Opcare", model: "DC50-Sim", serial: "SN-CP-DC-1", firmware: "2.0.7", conns: 1, kw: 50, cycle: 450, on: [30, 330], peer: "10.20.3.12"}};
  const CP_VISITOR = {"CP-VISITOR-9": {vendor: "OtherBrand", model: "AC7", peer: "10.20.3.40"}};
  function chargerAt(cp, conn, ms) {
    const c = CHARGERS[cp], t = (ms - t0) / 1000, ph = t % c.cycle, n = Math.floor(t / c.cycle), act = conn === 1 && ph >= c.on[0] && ph < c.on[1];
    const done = Math.min(Math.max(ph - c.on[0], 0), c.on[1] - c.on[0]);
    const base = 152340 + 1000 * conn + n * c.kw * 1000 * (c.on[1] - c.on[0]) / 3600 * 20;
    const sess = conn === 1 ? c.kw * 1000 * done / 3600 * 20 : 0;
    const p = act ? c.kw * 1000 * (0.97 + 0.03 * Math.sin(t / 7)) : 0;
    const status = c.v === "1.6" ? (act ? "Charging" : conn === 1 && ph >= c.on[1] && ph < c.on[1] + 15 ? "Finishing" : "Available") : (act ? "Occupied" : "Available");
    return {act, status, energy: r(base + sess, 1), power: r(p, 1), amps: r(p / 690, 2), volts: (k) => r(229.8 + 1.2 * Math.sin(t / 11 + k), 1),
      soc: act ? Math.min(100, 40 + Math.floor(done / 6)) : null, temp: 34.5, session: conn === 1 && (act || n > 0 || ph >= c.on[1]) ? r(sess || c.kw * 1000 * (c.on[1] - c.on[0]) / 3600 * 20, 1) : null,
      dur: conn === 1 && (act || n > 0 || ph >= c.on[1]) ? Math.round(act ? done : c.on[1] - c.on[0]) : null, tx: conn === 1 && (act || n > 0 || ph >= c.on[1]) ? (c.v === "1.6" ? String(1001 + 2 * n + (act || ph >= c.on[1] ? 0 : -2)) : `TX-${cp}-${n}`) : null};
  }
  function ocppMeas(cp, conn, ms) {
    const s = chargerAt(cp, conn, ms), out = [["Energy.Active.Import.Register", null, "Outlet", s.energy, "Wh"], ["Power.Active.Import", null, "Outlet", s.power, "W"]];
    ["L1", "L2", "L3"].forEach((ph) => out.push(["Current.Import", ph, "Outlet", s.amps, "A"]));
    ["L1-N", "L2-N", "L3-N"].forEach((ph, k) => out.push(["Voltage", ph, "Outlet", s.volts(k), "V"]));
    if (CHARGERS[cp].v === "1.6") out.push(["Temperature", null, "Body", s.temp, "°C"]);
    if (s.soc !== null) out.push(["SoC", null, "EV", s.soc, "%"]);
    return out;
  }
  function ocppField(cp, conn, f, ms) {
    const c = CHARGERS[cp];
    if (["vendor", "model", "serial", "firmware"].includes(f)) return c[f];
    if (f === "boot_reason") return c.v === "1.6" ? null : "PowerUp";
    if (f === "online") return true;
    const s = chargerAt(cp, conn, ms);
    return {status: s.status, error_code: c.v === "1.6" ? "NoError" : null, charging: s.act, transaction_id: s.tx, session_energy: s.session, session_duration: s.dur}[f];
  }
  const SUNSIM = {host: "10.40.4.10", port: 502};
  const sunNow = (ms) => Math.max(0, Math.sin(Math.PI * ((((ms - t0) / 1000 + 900) % 1800) / 1800 * 1.4 - 0.2)));
  const SUN_UNITS = {
    1: {models: [1, 103, 120, 160], ident: ["Opcare Solar", "SPV-50K", "INV-0001", "3.2.1"]},
    2: {models: [1, 802, 124, 203], ident: ["Opcare Solar", "SBS-20", "BAT-0042", "3.2.1"]},
    3: {models: [1, 103], base: 0, ident: ["Opcare Solar", "SPV-10K", "INV-0003", "3.2.1"]}};
  const SUN_NAMES = {1: "Common", 103: "Inverter (Three Phase)", 120: "Nameplate", 160: "Multiple MPPT Inverter Extension Model", 802: "Battery Base Model", 124: "Basic Storage Controls", 203: "WYE Connect Three Phase (abcn) Meter"};
  const pvW = (ms, unit) => Math.round((unit === 3 ? 9600 : 48000) * sunNow(ms) * (0.98 + 0.02 * Math.sin(ms / 5000)));
  const battW = (ms) => Math.round(Math.max(-15000, Math.min(15000, (pvW(ms, 1) - 22000 - 3000 * Math.sin(ms / 30000)) * 0.5)));
  const battSoc = (ms) => r(Math.max(5, Math.min(98, 62 + 18 * Math.sin((ms - t0) / 900000))), 1);
  // model -> [point, label, unit, data type, value(ms, unit)]
  const SUN_POINTS = {
    1: [["Mn", "Manufacturer", "", "string", (ms, u) => SUN_UNITS[u].ident[0]], ["Md", "Model", "", "string", (ms, u) => SUN_UNITS[u].ident[1]],
      ["SN", "Serial Number", "", "string", (ms, u) => SUN_UNITS[u].ident[2]], ["Vr", "Version", "", "string", (ms, u) => SUN_UNITS[u].ident[3]], ["DA", "Device Address", "", "int", () => 1]],
    103: [["A", "Amps", "A", "float", (ms, u) => r(pvW(ms, u) / 693, 2)], ["AphA", "Amps PhaseA", "A", "float", (ms, u) => r(pvW(ms, u) / 693 / 3, 2)],
      ["AphB", "Amps PhaseB", "A", "float", (ms, u) => r(pvW(ms, u) / 693 / 3, 2)], ["AphC", "Amps PhaseC", "A", "float", (ms, u) => r(pvW(ms, u) / 693 / 3, 2)],
      ["PhVphA", "Phase Voltage AN", "V", "float", () => 231.1], ["PhVphB", "Phase Voltage BN", "V", "float", () => 230.8], ["PhVphC", "Phase Voltage CN", "V", "float", () => 231.2],
      ["W", "Watts", "W", "float", (ms, u) => Math.round(pvW(ms, u) / 10) * 10], ["Hz", "Hz", "Hz", "float", () => 50.01], ["VA", "VA", "VA", "float", (ms, u) => Math.round(pvW(ms, u) / 10) * 10],
      ["VAr", "VAr", "var", "float", () => 0], ["PF", "PF", "%", "float", (ms, u) => pvW(ms, u) ? 100 : 0],
      ["WH", "WattHours", "Wh", "float", (ms, u) => Math.round(48210500 + (ms - t0) / 1000 * 48000 * 0.6 * 60 / 3600 / (u === 3 ? 5 : 1))],
      ["DCA", "DC Amps", "A", "float", (ms, u) => r(pvW(ms, u) / 650, 1)], ["DCV", "DC Voltage", "V", "float", () => 650], ["DCW", "DC Watts", "W", "float", (ms, u) => Math.round(pvW(ms, u) / 10) * 10 + 60],
      ["TmpCab", "Cabinet Temperature", "°C", "float", (ms) => r(28.5 + 15 * sunNow(ms), 1)], ["TmpSnk", "Heat Sink Temperature", "°C", "float", () => null],
      ["St", "Operating State", "", "string", (ms, u) => pvW(ms, u) ? "MPPT" : "SLEEPING"], ["Evt1", "Event1", "", "int", () => 0]],
    120: [["DERTyp", "DER Type", "", "string", () => "PV"], ["WRtg", "WRtg", "W", "float", () => 50000], ["VARtg", "VARtg", "VA", "float", () => 50000], ["ARtg", "ARtg", "A", "float", () => 75]],
    160: [["N", "Number of Modules", "", "int", () => 2], ...[1, 2].flatMap((i) => [[`module[${i}].IDStr`, "Input ID String", "", "string", () => `String ${i}`],
      [`module[${i}].DCA`, "DC Current", "A", "float", (ms) => r(pvW(ms, 1) * (i === 1 ? 0.52 : 0.48) / 650, 2)], [`module[${i}].DCV`, "DC Voltage", "V", "float", () => 648 + 2 * i],
      [`module[${i}].DCW`, "DC Power", "W", "float", (ms) => Math.round(pvW(ms, 1) * (i === 1 ? 0.52 : 0.48))],
      [`module[${i}].DCWH`, "Lifetime Energy", "Wh", "float", (ms) => Math.round((48210500 + (ms - t0) / 1000 * 480) * (i === 1 ? 0.52 : 0.48))],
      [`module[${i}].DCSt`, "Operating State", "", "string", (ms) => pvW(ms, 1) ? "MPPT" : "SLEEPING"], [`module[${i}].DCEvt`, "Module Events", "", "string", () => ""]])],
    802: [["AHRtg", "Nameplate Charge Capacity", "Ah", "float", () => 400], ["WHRtg", "Nameplate Energy Capacity", "Wh", "float", () => 200000],
      ["SoC", "State of Charge", "%", "float", (ms) => battSoc(ms)], ["SoH", "State of Health", "%", "float", () => 97], ["NCyc", "Cycle Count", "", "int", () => 412],
      ["ChaSt", "Charge Status", "", "string", (ms) => battW(ms) > 0 ? "CHARGING" : battW(ms) < 0 ? "DISCHARGING" : "HOLDING"],
      ["State", "Battery State", "", "string", (ms) => battW(ms) ? "CONNECTED" : "STANDBY"], ["V", "External Battery Voltage", "V", "float", () => 768],
      ["A", "Total DC Current", "A", "float", (ms) => r(battW(ms) / 768, 1)], ["W", "Total Power", "W", "float", (ms) => battW(ms)],
      ["CellVMax", "Max Cell Voltage", "V", "float", () => 3.351], ["CellVMin", "Min Cell Voltage", "V", "float", () => 3.298]],
    124: [["WChaMax", "WChaMax", "W", "float", () => 15000], ["ChaState", "ChaState", "%", "float", (ms) => battSoc(ms)],
      ["ChaSt", "ChaSt", "", "string", (ms) => battW(ms) > 0 ? "CHARGING" : "DISCHARGING"], ["InBatV", "InBatV", "V", "float", () => null]],
    203: [["W", "Watts", "W", "float", (ms) => Math.round(22000 - pvW(ms, 1) + battW(ms))], ["A", "Amps", "A", "float", (ms) => r(Math.abs(22000 - pvW(ms, 1) + battW(ms)) / 693, 1)],
      ["PhV", "Voltage LN", "V", "float", () => 231], ["Hz", "Hz", "Hz", "float", () => 50], ["TotWhImp", "Total Watt-hours Imported", "Wh", "float", (ms) => Math.round(1204300 + (ms - t0) / 1000 * 3)],
      ["TotWhExp", "Total Watt-hours Exported", "Wh", "float", (ms) => Math.round(3998100 + (ms - t0) / 1000 * 4)]]};
  function enAccess(cfg, d) {
    const c = cfg.connection || {};
    if (cfg.type === "ocpp") {
      if ((c.upstream?.url || "").replace(/\/$/, "") !== CSMS.url) return {error: {code: "CONN_REFUSED", message: `central system ${c.upstream?.url || "?"}: connection refused (in this demo: ${CSMS.url})`}};
      if (Number(c.bind_port ?? 9000) !== CSMS.port) return {error: {code: "TIMEOUT", message: `no charger connected to port ${c.bind_port} (in this demo the chargers use ${CSMS.port})`}};
      if (!d) return {};
      return CHARGERS[d.charge_point_id] ? {cp: d.charge_point_id} : {error: {code: "TIMEOUT", message: `charger ${d.charge_point_id || "?"} has not connected (connected: ${Object.keys(CHARGERS).join(", ")}; also seen: CP-VISITOR-9)`}};
    }
    if ((c.transport || "tcp") !== "tcp") return {error: {code: "CONN_REFUSED", message: `${c.serial?.device || "serial port"}: no such port (in this demo: Modbus TCP ${SUNSIM.host}:${SUNSIM.port})`}};
    if (c.host !== SUNSIM.host || Number(c.port ?? 502) !== SUNSIM.port) return {error: {code: "CONN_REFUSED", message: `${c.host || "?"}:${c.port ?? 502} refused the connection (in this demo: ${SUNSIM.host}:${SUNSIM.port})`}};
    if (!d) return {};
    const u = SUN_UNITS[d.unit_id];
    if (!u) return {error: {code: "CONN_TIMEOUT", message: `unit ${d.unit_id}: no response within 3000 ms (units here: 1, 2, 3)`}};
    if (d.base_address !== undefined && d.base_address !== (u.base ?? 40000)) return {error: {code: "POINT_NOT_FOUND", message: `unit ${d.unit_id}: no SunSpec map ('SunS' not found at ${d.base_address})`}};
    return {unit: d.unit_id};
  }
  function enValue(cfg, p, ms) {
    const a = p.address || {}, d = (cfg.connection.devices || []).find((x) => x.id === a.device), acc = enAccess(cfg, d);
    if (acc.error) return {v: null, q: 24};
    let x;
    if (cfg.type === "ocpp") {
      const conn = "field" in a && ["online", "vendor", "model", "serial", "firmware", "boot_reason"].includes(a.field) ? 0 : a.connector ?? 1;
      if (conn > CHARGERS[acc.cp].conns) return {v: null, q: 24, f: ["NOT_REPORTED"]};
      if ("field" in a) x = ocppField(acc.cp, conn, a.field, ms);
      else { const m = ocppMeas(acc.cp, conn, ms).find(([mm, ph, loc]) => mm === a.measurand && (ph || null) === (a.phase || null) && loc === (a.location || "Outlet")); x = m ? m[3] : null; }
      if (x === null || x === undefined) return {v: null, q: 64, f: ["NOT_REPORTED"]};
    } else {
      if (!SUN_UNITS[acc.unit].models.includes(a.model) || (a.instance || 1) > 1) return {v: null, q: 4, f: ["MODEL_NOT_FOUND"]};
      const pt = (SUN_POINTS[a.model] || []).find(([n]) => n === a.point);
      if (!pt) return {v: null, q: 4, f: ["POINT_NOT_FOUND"]};
      x = pt[4](ms, acc.unit);
      if (x === null) return {v: null, q: 4, f: ["NOT_IMPLEMENTED"]};
    }
    if (p.data_type === "string") return {v: String(x), q: 192};
    if (p.data_type === "bool") return {v: Boolean(x), q: 192};
    if (typeof x === "string") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    const v = scale(p, Number(x) * (a.factor ?? 1) + (a.offset ?? 0));
    return {v: p.data_type === "int" ? Math.round(v) : v, q: 192};
  }
  async function enTest(cfg) {
    const ms = now();
    await sleep(cfg.type === "ocpp" ? 2200 : rnd(400, 900));
    const top = enAccess(cfg, null);
    return {devices: (cfg.connection.devices || []).map((d) => {
      const acc = top.error ? top : enAccess(cfg, d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: /TIMEOUT/.test(acc.error.code) ? 3000 : r(rnd(3, 30), 1), error: acc.error};
      if (cfg.type === "ocpp") { const c = CHARGERS[acc.cp];
        return {id: d.id, ok: true, latency_ms: r(rnd(800, 2200), 1), info: {charge_point_id: acc.cp, ocpp: c.v, vendor: c.vendor, model: c.model, firmware: c.firmware, connected: true, connectors: c.conns,
          status: Array.from({length: c.conns}, (_, k) => `${k + 1}: ${chargerAt(acc.cp, k + 1, ms).status}`).join(", "), messages: 40 + Math.floor((ms - t0) / 5000), measurands: c.v === "1.6" ? 6 : 5}}; }
      const u = SUN_UNITS[acc.unit], missing = [...new Set((cfg.points || []).filter((p) => p.address?.device === d.id && !u.models.includes(p.address.model)).map((p) => p.address.model))];
      return {id: d.id, ok: true, latency_ms: r(rnd(20, 60), 1), info: {base_address: u.base ?? 40000, models: u.models.map((m) => `${m} ${SUN_NAMES[m]}`).join(", "),
        manufacturer: u.ident[0], model: u.ident[1], serial: u.ident[2], version: u.ident[3], ...(missing.length ? {missing_models: missing.join(", ")} : {})}};
    })};
  }
  function enBrowse(cfg, args) {
    const c = cfg.connection || {}, ds = c.devices || [], path = String(args.path || ""), ms = now();
    const top = enAccess(cfg, null);
    if (top.error) return {error: top.error};
    if (cfg.type === "ocpp") {
      if (!path) {
        const known = new Set(ds.map((d) => d.charge_point_id));
        return {items: [...ds.map((d) => { const ch = CHARGERS[d.charge_point_id];
            return {path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {charge_point_id: d.charge_point_id, connected: Boolean(ch), ...(ch ? {ocpp: ch.v, vendor: ch.vendor, model: ch.model, firmware: ch.firmware, connectors: ch.conns} : {})}}; }),
          ...Object.entries({...CHARGERS, ...CP_VISITOR}).filter(([cp]) => !known.has(cp)).map(([cp, ch]) => ({path: `unknown:${cp}`, name: `Charger ${cp} (forwarded, not recorded: not configured)`, kind: "folder", has_children: false,
            info: {found: true, peer: ch.peer, count: 1 + Math.floor((ms - t0) / 300000) % 9, vendor: ch.vendor, model: ch.model}, device_entry: {id: cp.toLowerCase(), name: `Charger ${cp}`, charge_point_id: cp}}))]};
      }
      const d = ds.find((x) => x.id === path), acc = enAccess(cfg, d);
      if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
      if (acc.error) return {items: [], note: "This charger has not connected through the proxy yet: measurands appear once it sends meter values."};
      const ch = CHARGERS[acc.cp], items = [];
      [["online", "Connected", "bool"], ["vendor", "Vendor", "string"], ["model", "Model", "string"], ["serial", "Serial number", "string"], ["firmware", "Firmware", "string"],
        ...(ch.v === "1.6" ? [] : [["boot_reason", "Last boot reason (2.0.1)", "string"]])].forEach(([f, n, dt]) => items.push({path: `${path}/${f}`, name: `Charger · ${n}`, kind: "variable",
        has_children: false, data_type: dt, address: {device: path, field: f}, info: {sample: ocppField(acc.cp, 0, f, ms)}}));
      for (let k = 1; k <= ch.conns; k++) {
        const label = `${ch.v === "1.6" ? "Connector" : "EVSE"} ${k}`;
        [["status", "Status", "string"], ...(ch.v === "1.6" ? [["error_code", "Error code", "string"]] : []), ["charging", "Charging", "bool"], ["transaction_id", "Transaction ID", "string"],
          ["session_energy", "Energy of the current / last session", "float", "Wh"], ["session_duration", "Duration of the current / last session", "float", "s"]].forEach(([f, n, dt, u]) => {
          const x = ocppField(acc.cp, k, f, ms);
          items.push({path: `${path}/${k}/${f}`, name: `${label} · ${n}`, kind: "variable", has_children: false, data_type: dt, address: {device: path, connector: k, field: f},
            info: {...(u ? {unit: u} : {}), ...(x !== null && x !== undefined ? {sample: x} : {})}}); });
        ocppMeas(acc.cp, k, ms).forEach(([m, ph, loc, x, u]) => items.push({path: `${path}/${k}/${m}/${ph || ""}/${loc}`, name: `${label} · ${m}${ph ? ` · ${ph}` : ""}${loc !== "Outlet" ? ` · ${loc}` : ""}`,
          kind: "variable", has_children: false, data_type: "float", address: {device: path, connector: k, measurand: m, ...(ph ? {phase: ph} : {}), ...(loc !== "Outlet" ? {location: loc} : {})},
          info: {unit: u, sample: x, time: iso(ms)}}));
      }
      return {items};
    }
    if (!path) return {items: ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {unit_id: d.unit_id}}))};
    const [devId, rest] = path.split("/"), d = ds.find((x) => x.id === devId), acc = enAccess(cfg, d);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${devId}'`}};
    if (acc.error) return {error: acc.error};
    const u = SUN_UNITS[acc.unit];
    if (!rest) { let a = (u.base ?? 40000) + 2;
      return {items: u.models.map((m) => { const len = {1: 66, 103: 50, 120: 26, 160: 68, 802: 62, 124: 24, 203: 105}[m], it = {path: `${devId}/${m}.1`, name: `Model ${m} · ${SUN_NAMES[m]}`, kind: "folder",
        has_children: true, info: {model: m, instance: 1, address: a, length: len}}; a += 2 + len; return it; })}; }
    const m = Number(rest.split(".")[0]);
    return {items: (SUN_POINTS[m] || []).map(([n, label, unit, dt, fn]) => { const x = fn(ms, acc.unit);
      return {path: `${devId}/${m}.1/${n}`, name: `${n} · ${label}`, kind: "variable", has_children: false, data_type: dt, address: {device: devId, model: m, point: n},
        info: {...(unit ? {unit} : {}), ...(x === null ? {not_implemented: true} : {sample: x})}}; })};
  }
  function validateEn(cfg, e) {
    const c = cfg.connection || {}, ds = c.devices || [], ids = new Set(ds.map((d) => d.id));
    if (cfg.type === "ocpp") {
      if (!/^wss?:\/\/[^\s/?#]+/.test(c.upstream?.url || "")) e.push(`connection/upstream/url: '${c.upstream?.url || ""}' is not a ws:// or wss:// URL`);
      ds.forEach((d, i) => { if (!d.charge_point_id || d.charge_point_id.includes("/")) e.push(`connection/devices/${i}/charge_point_id: '${d.charge_point_id || ""}' is not a charge point id`); });
    } else {
      if ((c.transport || "tcp") === "tcp" && !c.host) e.push("connection: 'host' is a required property");
      if (c.transport === "rtu" && !c.serial?.device) e.push("connection: 'serial' is a required property");
    }
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (!ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if (cfg.type === "ocpp" && ("field" in a) === ("measurand" in a)) e.push(`points/${i}/address: give either field or measurand`);
      if (cfg.type === "sunspec" && !(a.model && a.point)) e.push(`points/${i}/address: 'model' and 'point' are required`); });
  }

  // ------------------------------------------------------------------ IT, network & cloud: flow exporters, a WebSocket feed, a gNMI switch and a gRPC MES service (same as run_demo.py)
  const IT_TYPES = ["flow", "websocket", "grpc"];
  const FLOWSIM = {port: 2055, sflow: 6343, router: {host: "10.0.0.1", domain: 7}, switches: {host: "10.30.0.2", agent: "10.10.0.2"}, stranger: {host: "10.0.0.254", domain: 99}};
  const WSSIM = {url: "wss://platform.example-plant.com/v1/stream", token: "feed-2026"};
  const GNMISIM = {host: "10.0.10.11", port: 6030, user: "opcare-ro", password: "Gnmi@2026"};
  const MESSIM = {host: "mes.plant.local", port: 50051, token: "mes-2026", svc: "opcare.plant.v1.PlantService"};
  const CONV = [["10.20.1.15", "10.21.0.10", "tcp", 51520, 502, 180e3], ["10.20.1.22", "10.21.0.40", "tcp", 49152, 4840, 420e3], ["10.0.5.31", "172.16.4.8", "tcp", 55002, 443, 28e6],
    ["10.0.5.44", "8.8.8.8", "udp", 53122, 53, 60e3], ["10.20.2.9", "10.0.0.50", "udp", 2055, 2055, 120e3], ["10.0.7.12", "172.16.4.9", "tcp", 61000, 445, 9e6]];
  const flowT = (ms) => (ms - t0) / 1000;
  function flowConvs(ms, dev) {
    const t = flowT(ms), k = dev === "switches" ? 0.6 : 1;
    return CONV.map(([src, dst, proto, sp, dp, bps], i) => ({src, dst, proto, sport: sp, dport: dp, bps: bps * k * (1 + 0.25 * Math.sin(t / 60 + i))}));
  }
  const inNet = (ip, net) => { if (!net) return true; if (!net.includes("/")) return ip === net; const [b, l] = net.split("/"), n = (x) => x.split(".").reduce((a, o) => a * 256 + Number(o), 0), m = 2 ** 32 - 2 ** (32 - Number(l));
    return Math.floor(n(ip) / 2 ** (32 - Number(l))) === Math.floor(n(b) / 2 ** (32 - Number(l))) && m > 0; };
  function flowPick(c, f) {
    return c.filter((x) => (!f.protocol || f.protocol === x.proto || Number(f.protocol) === ({tcp: 6, udp: 17}[x.proto])) && (!f.port || f.port === x.sport || f.port === x.dport)
      && (!f.src_port || f.src_port === x.sport) && (!f.dst_port || f.dst_port === x.dport) && inNet(x.src, f.src) && inNet(x.dst, f.dst) && (!f.host || inNet(x.src, f.host) || inNet(x.dst, f.host)));
  }
  const fmtRate = (b) => b >= 1e6 ? `${r(b / 1e6, 1)} Mbit/s` : `${r(b / 1e3, 1)} kbit/s`;
  function flowDevice(cfg, d) {
    if (!d) return null;
    const host = String(d.host || ""), sid = d.source_id;
    if (inNet(FLOWSIM.router.host, host) && (sid === undefined || Number(sid) === FLOWSIM.router.domain)) return "router";
    if (inNet(FLOWSIM.switches.host, host) && (sid === undefined || sid === FLOWSIM.switches.agent)) return "switches";
    return null;
  }
  const grpcTree = (ms) => { const t = flowT(ms);
    return {interfaces: {interface: [1, 2, 3, 4].map((i) => ({name: `Ethernet${i}`, state: {"admin-status": "UP", "oper-status": i === 4 && Math.floor(t / 120) % 2 ? "DOWN" : "UP",
      counters: {"in-octets": Math.round(1e6 * i + 1e6 * i * t), "out-octets": Math.round(5e5 * i * (1 + t)), "in-pkts": Math.round(1250 * i * (1 + t)), "in-errors": 3 * (i - 1), "in-discards": i - 1}}}))},
      system: {state: {hostname: "opcare-leaf-1"}, cpus: {cpu: [{index: 0, state: {total: {instant: r(17 + 5 * Math.sin(t / 5), 1)}}}]}, memory: {state: {physical: 8589934592, used: 3221225472}}},
      components: {component: [{name: "PSU1", state: {temperature: {instant: r(41.5 + Math.sin(t / 7), 1)}, "oper-status": "ACTIVE"}}, {name: "Chassis", state: {temperature: {instant: r(36 + Math.sin(t / 9), 1)}, "oper-status": "ACTIVE"}}]}}; };
  function gnmiLeaves(doc, base = "") {
    const out = [];
    const walk = (x, p) => { if (Array.isArray(x)) x.forEach((e) => { const k = ["name", "index", "id"].find((h) => h in e); walk(Object.fromEntries(Object.entries(e)), `${p}[${k}=${e[k]}]`); });
      else if (x && typeof x === "object") Object.entries(x).forEach(([k, v]) => walk(v, `${p}/${k}`)); else out.push([p, x]); };
    walk(doc, base);
    return out;
  }
  const canonPath = (p) => String(p || "").replace(/^[A-Za-z][A-Za-z0-9_-]*:(?=\/)/, "").replace(/\/+$/, "") || "/";
  const tankAt = (id, ms) => { const i = Number(String(id).split("-")[1]), t = flowT(ms); if (!(i >= 1 && i <= 3)) return null; const level = r(4 + 2 * Math.sin(t / 20 + i), 3);
    return {id, level_m: level, temperature_c: r(21 + i + Math.sin(t / 30), 2), status: ["FILLING", "DRAINING", "IDLE"][(i + Math.floor(t / 30)) % 3], updated: iso(ms), alarms: level > 5.8 ? ["HIGH_LEVEL"] : [],
      pumps: [{name: `P-${i}01`, running: true, speed_rpm: 1450}, {name: `P-${i}02`, running: false, speed_rpm: 0}], analog: {ph: 7.2, turbidity_ntu: r(1.5 + 0.1 * i, 2)}, cycles: String(1000 * i + Math.floor(t))}; };
  const MES_METHODS = [["GetTank", "unary", "TankRequest", "Tank"], ["ListTanks", "unary", "ListTanksRequest", "ListTanksResponse"], ["StreamReadings", "server-streaming", "StreamRequest", "Reading"],
    ["SetSetpoint", "unary", "SetpointRequest", "SetpointReply"], ["UploadLog", "client-streaming", "LogChunk", "UploadReply"], ["WatchCommands", "bidirectional", "Reading", "Reading"]];
  const READ_VERB = /^(Get|List|Read|Query|Search|Watch|Subscribe|Stream|Fetch|Describe|Lookup|Find|Count|Check|Monitor)([A-Z0-9_]|$)/;
  function mesCall(method, req, ms) {
    const [svc, name] = String(method || "").replace(/^\//, "").split("/");
    if (svc !== MESSIM.svc) return {error: {code: "OP_UNSUPPORTED", message: `gRPC UNIMPLEMENTED: unknown service ${svc}`}};
    const m = MES_METHODS.find(([n]) => n === name);
    if (!m) return {error: {code: "POINT_NOT_FOUND", message: `${method}: the service has no such method`}};
    if (!READ_VERB.test(name)) return {error: {code: "OP_FORBIDDEN", message: `${method}: not a read method (spec 12 rule 10)`}};
    if (m[1] === "client-streaming" || m[1] === "bidirectional") return {error: {code: "OP_FORBIDDEN", message: `${method}: client-streaming and bidirectional methods are refused (spec 12 rule 10)`}};
    if (name === "GetTank") { const tk = tankAt(req?.id, ms); return tk ? {doc: tk} : {error: {code: "POINT_NOT_FOUND", message: `gRPC NOT_FOUND: no tank ${req?.id || "''"}`}}; }
    if (name === "ListTanks") return {doc: {tanks: ["TK-1", "TK-2", "TK-3"].map((x) => tankAt(x, ms))}};
    const tk = tankAt(req?.tank_id || "TK-1", ms);
    return tk ? {doc: {tank_id: tk.id, level_m: tk.level_m, time: iso(ms)}} : {error: {code: "POINT_NOT_FOUND", message: `gRPC NOT_FOUND: no tank ${req?.tank_id}`}};
  }
  const wsMessages = (ms) => { const t = flowT(ms);
    return [{type: "telemetry", site: "plant-1", ts: iso(ms), values: {flow: r(412 + 6 * Math.sin(t / 9), 1), pressure: r(6.21 + 0.05 * Math.sin(t / 13), 2), pump_running: true, mode: "auto"}},
      {type: "batch", items: [{tag: "TT-101", v: r(72.4 + Math.sin(t / 20), 1)}, {tag: "FT-102", v: r(18.9 + 0.4 * Math.sin(t / 15), 1)}]},
      {type: "weather", station: "roof", time: Math.floor(ms / 1000), data: {temp_c: r(24.1 + 3 * Math.sin(t / 600), 1), wind_ms: r(3.2 + Math.abs(Math.sin(t / 200)), 1)}},
      {type: "heartbeat"}]; };
  function itAccess(cfg, d) {
    const c = cfg.connection || {};
    if (cfg.type === "flow") {
      if (Number(c.bind_port ?? 2055) !== FLOWSIM.port) return {error: {code: "TIMEOUT", message: `nothing on UDP ${c.bind_port} (in this demo the exporters send to ${FLOWSIM.port}, sFlow to ${FLOWSIM.sflow})`}};
      if (!d) return {};
      const which = flowDevice(cfg, d);
      if (!which) return {error: {code: "TIMEOUT", message: `nothing from ${d.host}${d.source_id !== undefined ? ` (source ${d.source_id})` : ""} (others that sent: ${FLOWSIM.router.host} (ipfix, source ${FLOWSIM.router.domain}), ${FLOWSIM.switches.host} (sflow5, source ${FLOWSIM.switches.agent}), ${FLOWSIM.stranger.host} (netflow9, source ${FLOWSIM.stranger.domain}))`}};
      if (which === "switches" && c.sflow_port === undefined) return {error: {code: "TIMEOUT", message: `nothing from ${d.host}: it sends sFlow to UDP ${FLOWSIM.sflow} (turn on "Also receive sFlow")`}};
      return {dev: which};
    }
    if (cfg.type === "websocket") {
      if (String(c.url || "").replace(/\?.*$/, "") !== WSSIM.url) return {error: {code: "CONN_REFUSED", message: `${c.url || "?"}: connection refused (in this demo: ${WSSIM.url})`}};
      const tok = c.auth === "bearer" ? secrets.get(c.token_ref) : c.auth === "api_key" ? secrets.get(c.api_key_ref) : null;
      const inMsg = (c.subscribe || []).some((m) => m.includes(WSSIM.token) || (m.includes("${token}") && secrets.get(c.token_ref) === WSSIM.token));
      if (tok !== WSSIM.token && !inMsg) return {error: {code: "AUTH_FAILED", message: "the server refused the WebSocket upgrade: HTTP 401"}};
      if (!(c.subscribe || []).some((m) => /subscribe/.test(m))) return {error: {code: "TIMEOUT", message: "connected, but no message in 10 s (check the subscribe messages)"}, quiet: true};
      return {};
    }
    const gnmi = (c.mode || "gnmi") === "gnmi", sim = gnmi ? GNMISIM : MESSIM;
    if (c.host !== sim.host || Number(c.port) !== sim.port) return {error: {code: "CONN_REFUSED", message: `${c.host || "?"}:${c.port || "?"}: connection refused (in this demo: ${gnmi ? `gNMI ${GNMISIM.host}:${GNMISIM.port}` : `gRPC ${MESSIM.host}:${MESSIM.port}`})`}};
    if (c.tls?.enabled) return {error: {code: "PROTOCOL_ERROR", message: `${c.host}:${c.port}: the server does not speak TLS (this demo's ${gnmi ? "target" : "service"} is cleartext HTTP/2: turn off TLS)`}};
    if (gnmi && (c.auth !== "password" || c.username !== GNMISIM.user || secrets.get(c.password_ref) !== GNMISIM.password)) return {error: {code: "AUTH_FAILED", message: `gRPC UNAUTHENTICATED (in this demo: ${GNMISIM.user} / ${GNMISIM.password})`}};
    if (!gnmi && (c.auth !== "bearer" || secrets.get(c.token_ref) !== MESSIM.token)) return {error: {code: "AUTH_FAILED", message: `gRPC UNAUTHENTICATED (in this demo: bearer token ${MESSIM.token})`}};
    return {};
  }
  function itValue(cfg, p, ms) {
    const a = p.address || {}, c = cfg.connection || {};
    if (cfg.type === "flow") {
      const d = (c.devices || []).find((x) => x.id === a.device), acc = itAccess(cfg, d);
      if (acc.error) return {v: null, q: 24};
      const convs = flowConvs(ms, acc.dev);
      let x;
      if (a.interface !== undefined) {
        if (acc.dev !== "switches" || !(a.interface >= 1 && a.interface <= 4)) return {v: null, q: 64, f: ["NO_DATA"]};
        const bps = convs.reduce((s, y) => s + y.bps, 0) / a.interface;
        x = {in_bps: bps, out_bps: bps * 0.4, in_pps: bps / 6400, out_pps: bps / 16000, in_utilization: bps / 1e9 * 100, out_utilization: bps * 0.4 / 1e9 * 100, in_errors: 0, out_errors: 0,
          in_discards: a.interface === 3 ? 0.2 : 0, out_discards: 0, status: "up", speed: 1e9}[a.counter];
      } else {
        const sel = flowPick(convs, a.filter || {}), tot = sel.reduce((s, y) => s + y.bps, 0), n = a.top_n || c.top_n || 5;
        const top = (key) => Object.entries(sel.reduce((m, y) => ({...m, [key(y)]: (m[key(y)] || 0) + y.bps}), {})).sort((u, w) => w[1] - u[1]).slice(0, n).map(([k, v]) => `${k}=${fmtRate(v)}`).join("; ");
        x = {bits_per_s: tot, bytes_per_s: tot / 8, packets_per_s: tot / 6400, flows_per_s: sel.length / 10, conversations: sel.length, top_sources: top((y) => y.src), top_destinations: top((y) => y.dst),
          top_conversations: top((y) => `${y.src}:${y.sport}>${y.dst}:${y.dport}/${y.proto}`), top_ports: top((y) => `${y.proto}/${Math.min(y.sport, y.dport)}`)}[a.metric];
      }
      if (x === undefined) return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
      return p.data_type === "string" ? {v: String(x), q: 192} : typeof x === "string" ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: scale(p, r(x, 3)), q: 192};
    }
    const acc = itAccess(cfg, null);
    if (acc.error) return {v: null, q: 24};
    let doc;
    if (cfg.type === "websocket") {
      doc = wsMessages(ms).find((m) => (a.match || []).every((cd) => String(pointerGet(m, cd.pointer)) === String(cd.equals)) && pointerGet(m, a.pointer) !== undefined);
      if (!doc) return {v: null, q: 64, f: ["NOT_RECEIVED"]};
    } else if ((c.mode || "gnmi") === "gnmi") {
      const want = canonPath(a.path), leaves = new Map(gnmiLeaves(grpcTree(ms)));
      if (!leaves.has(want)) return {v: null, q: 4, f: ["PATH_NOT_FOUND"]};
      let x = leaves.get(want);
      if (a.rate) { const dt = 5, x0 = new Map(gnmiLeaves(grpcTree(ms - dt * 1000))).get(want); x = (x - x0) / dt * (a.rate_factor || 1); }
      return p.data_type === "string" ? {v: String(x), q: 192} : typeof x === "string" ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: scale(p, r(x, 3)), q: 192};
    } else {
      const res = mesCall(a.method, a.request, ms);
      if (res.error) return {v: null, q: 4, f: [res.error.code === "OP_FORBIDDEN" ? "METHOD_REFUSED" : res.error.code === "POINT_NOT_FOUND" ? "GRPC_NOT_FOUND" : "METHOD_NOT_FOUND"]};
      doc = res.doc;
    }
    const x = a.pointer ? pointerGet(doc, a.pointer) : doc;
    if (x === undefined) return {v: null, q: 4, f: ["POINTER_NOT_FOUND"]};
    if (p.data_type === "string") return {v: typeof x === "object" ? JSON.stringify(x) : String(x), q: 192};
    if (p.data_type === "bool") return {v: Boolean(x), q: 192};
    if (Number.isNaN(Number(x)) || typeof x === "object") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    return {v: scale(p, Number(x)), q: 192};
  }
  async function itTest(cfg) {
    const c = cfg.connection || {}, ms = now();
    await sleep(cfg.type === "flow" ? 1800 : cfg.type === "websocket" ? 1500 : rnd(200, 500));
    if (cfg.type === "flow") return {devices: (c.devices || []).map((d) => { const acc = itAccess(cfg, d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: 10000, error: acc.error};
      const cv = flowConvs(ms, acc.dev);
      return {id: d.id, ok: true, latency_ms: r(rnd(900, 1800), 1), info: {formats: acc.dev === "router" ? "ipfix (12)" : "sflow5 (12)", datagrams: 12 + Math.floor((ms - t0) / 5000),
        conversations: cv.length, bits_per_s: Math.round(cv.reduce((s, y) => s + y.bps, 0)), sampling: acc.dev === "router" ? 4 : 128, interfaces: acc.dev === "switches" ? [1, 2, 3, 4] : [],
        top_conversations: cv.sort((u, w) => w.bps - u.bps).slice(0, 3).map((y) => `${y.src}:${y.sport}>${y.dst}:${y.dport}/${y.proto} ${fmtRate(y.bps)}`)}}; })};
    const acc = itAccess(cfg, null);
    if (acc.error) return {devices: [{id: "server", ok: false, latency_ms: acc.quiet ? 10000 : r(rnd(3, 30), 1), error: acc.error}]};
    if (cfg.type === "websocket") {
      const msgs = wsMessages(ms), found = (cfg.points || []).filter((p) => msgs.some((m) => (p.address?.match || []).every((cd) => String(pointerGet(m, cd.pointer)) === String(cd.equals)) && pointerGet(m, p.address?.pointer) !== undefined)).length;
      return {devices: [{id: "server", ok: true, latency_ms: r(rnd(800, 1500), 1), info: {url: WSSIM.url, messages: 16, kinds: "type=telemetry, type=batch, type=weather, type=heartbeat", subscribe_messages: (c.subscribe || []).length,
        points_found: `${found} of ${(cfg.points || []).length}`}}]};
    }
    if ((c.mode || "gnmi") === "gnmi") { const leaves = new Map(gnmiLeaves(grpcTree(ms))), paths = [...new Set((cfg.points || []).map((p) => canonPath(p.address?.path)))];
      return {devices: [{id: "server", ok: true, latency_ms: r(rnd(20, 60), 1), info: {target: `${c.host}:${c.port}`, tls: false, gnmi_version: "0.10.0", encodings: "JSON, JSON_IETF, PROTO", models: 3,
        ...(paths.length ? {paths_found: `${paths.filter((x) => leaves.has(x)).length} of ${paths.length}`} : {})}}]}; }
    const methods = [...new Set((cfg.points || []).map((p) => p.address?.method).filter(Boolean))], bad = methods.map((m) => mesCall(m, {id: "TK-1"}, ms).error).filter((e) => e && e.code !== "POINT_NOT_FOUND" || e && /no such method/.test(e.message));
    return {devices: [{id: "server", ok: true, latency_ms: r(rnd(20, 60), 1), info: {target: `${c.host}:${c.port}`, tls: false, reflection: "v1", services: MESSIM.svc, methods_ok: `${methods.length - bad.length} of ${methods.length}`,
      ...(bad.length ? {refused: bad.map((e) => e.message).join("; ")} : {})}}]};
  }
  function itBrowse(cfg, args) {
    const c = cfg.connection || {}, path = String(args.path || ""), ms = now();
    if (cfg.type === "flow") {
      const ds = c.devices || [], top = itAccess(cfg, null);
      if (top.error) return {error: top.error};
      if (!path) { const known = (h, sid) => ds.some((d) => inNet(h, d.host || "") && (d.source_id === undefined || String(d.source_id) === String(sid)));
        return {items: [...ds.map((d) => { const acc = itAccess(cfg, d); return {path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {host: d.host, heard: !acc.error}}; }),
          ...[[FLOWSIM.router, "ipfix", FLOWSIM.router.domain], [FLOWSIM.switches, "sflow5", FLOWSIM.switches.agent], [FLOWSIM.stranger, "netflow9", FLOWSIM.stranger.domain]].filter(([x, , sid]) => !known(x.host, sid))
            .map(([x, kind, sid]) => ({path: `unknown:${x.host}|${sid}`, name: `Exporter ${x.host} · source ${sid} (not configured)`, kind: "folder", has_children: false,
              info: {found: true, host: x.host, kind, source_id: sid, count: 3 + Math.floor((ms - t0) / 10000)}, device_entry: {id: `exporter-${x.host.replace(/\./g, "-")}-${String(sid).replace(/\./g, "-")}`, name: `Exporter ${x.host}`, host: x.host, source_id: sid}}))]}; }
      const d = ds.find((x) => x.id === path), acc = itAccess(cfg, d);
      if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
      if (acc.error) return {items: [], note: acc.error.message};
      const metric = (m, n, unit, dt = "float") => { const v = itValue(cfg, {address: {device: path, metric: m}, data_type: dt}, ms).v;
        return {path: `${path}/${m}`, name: n, kind: "variable", has_children: false, data_type: dt, address: {device: path, metric: m}, info: {...(unit ? {unit} : {}), sample: v}}; };
      const items = [metric("bytes_per_s", "Traffic (bytes/s)", "B/s"), metric("bits_per_s", "Traffic (bits/s)", "bit/s"), metric("packets_per_s", "Packets per second", "1/s"), metric("flows_per_s", "Flows per second", "1/s"),
        metric("conversations", "Conversations", ""), metric("top_sources", "Top sources", "", "string"), metric("top_destinations", "Top destinations", "", "string"), metric("top_ports", "Top ports", "", "string")];
      flowConvs(ms, acc.dev).forEach((y) => { const port = Math.min(y.sport, y.dport); if (!items.some((i) => i.path === `${path}/service/${y.proto}/${port}`))
        items.push({path: `${path}/service/${y.proto}/${port}`, name: `Traffic of ${y.proto}/${port}`, kind: "variable", has_children: false, data_type: "float", address: {device: path, metric: "bits_per_s", filter: {protocol: y.proto, port}}, info: {unit: "bit/s", sample: Math.round(y.bps)}}); });
      if (acc.dev === "switches") [1, 2, 3, 4].forEach((ifx) => [["in_bps", "In bit/s", "bit/s"], ["out_bps", "Out bit/s", "bit/s"], ["in_utilization", "In utilisation", "%"], ["status", "Status", ""]].forEach(([cn, n, u]) =>
        items.push({path: `${path}/if${ifx}/${cn}`, name: `Interface ${ifx} · ${n}`, kind: "variable", has_children: false, data_type: cn === "status" ? "string" : "float", address: {device: path, interface: ifx, counter: cn},
          info: {...(u ? {unit: u} : {}), sample: itValue(cfg, {address: {device: path, interface: ifx, counter: cn}, data_type: cn === "status" ? "string" : "float"}, ms).v}})));
      return {items};
    }
    const acc = itAccess(cfg, null);
    if (acc.error) return {error: acc.error};
    if (cfg.type === "websocket") {
      const msgs = wsMessages(ms);
      if (!path) return {items: msgs.map((m) => ({path: `kind:/type=${m.type}`, name: `Messages with type = ${m.type}`, kind: "folder", has_children: true, info: {keys: leavesOf(m).length}}))};
      const kind = path.split("=")[1], m = msgs.find((x) => x.type === kind);
      if (!m) return {error: {code: "ADDR_INVALID", message: `no message of kind '${path.slice(5)}' in the last few seconds`}};
      return {items: leavesOf(m).filter(([ptr]) => ptr !== "/type").map(([ptr, v]) => ({path: `${path}${ptr}`, name: ptr, kind: "variable", has_children: false, data_type: typeof v === "boolean" ? "bool" : typeof v === "number" ? "float" : "string",
        address: {pointer: ptr, match: [{pointer: "/type", equals: kind}]}, info: {sample: v}}))};
    }
    if ((c.mode || "gnmi") === "gnmi") {
      const root = canonPath(path || "/") === "/" ? "" : canonPath(path), lv = gnmiLeaves(grpcTree(ms)).filter(([p]) => p === root || p.startsWith(root + "/") || p.startsWith(root + "["));
      if (!lv.length) return {error: {code: "POINT_NOT_FOUND", message: `gRPC NOT_FOUND: path ${path} not found`}};
      const kids = new Map();
      for (const [p, v] of lv) {
        const rest = p.slice(root.length), keyed = rest.startsWith("["), seg = keyed ? rest.slice(0, rest.indexOf("]") + 1) : rest.slice(1).split("/")[0], child = keyed ? root + seg : `${root}/${seg}`;
        const leaf = child === p;
        if (!kids.has(child)) kids.set(child, leaf ? {path: child, name: seg, kind: "variable", has_children: false, data_type: typeof v === "number" ? "float" : "string",
          address: {path: child, ...(/(octets|pkts|errors|discards)$/.test(seg) ? {rate: true} : {})}, info: {sample: v}}
          : {path: child, name: keyed ? root.split("/").pop() + seg : seg, kind: "folder", has_children: true});
      }
      return {items: [...kids.values()]};
    }
    if (!path) return {items: [{path: `svc:${MESSIM.svc}`, name: MESSIM.svc, kind: "folder", has_children: true}]};
    if (path.startsWith("svc:")) return {items: MES_METHODS.map(([n, kind, i, o]) => { const ok = READ_VERB.test(n) && !/client|bidi/.test(kind);
      return {path: `method:${MESSIM.svc}/${n}`, name: n, kind: ok ? "folder" : "object", has_children: ok, info: {call: kind, request: `opcare.plant.v1.${i}`, response: `opcare.plant.v1.${o}`, read_only: ok,
        ...(ok ? {} : {refused: "not a read method (spec 12 rule 10)"})}}; })};
    const method = path.slice(7), req = args.request || (method.endsWith("/GetTank") ? {id: "TK-1"} : method.endsWith("/StreamReadings") ? {tank_id: "TK-1"} : {}), res = mesCall(method, req, ms);
    if (res.error) return {error: res.error};
    return {items: leavesOf(res.doc).map(([ptr, v]) => ({path: `${path}${ptr}`, name: ptr, kind: "variable", has_children: false, data_type: typeof v === "boolean" ? "bool" : typeof v === "number" ? "float" : "string",
      address: {method, ...(Object.keys(req).length ? {request: req} : {}), pointer: ptr}, info: {sample: v}}))};
  }
  function validateIt(cfg, e) {
    const c = cfg.connection || {}, ids = new Set((c.devices || []).map((d) => d.id));
    if (cfg.type === "flow") (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (!ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if ((a.metric === undefined) === (a.interface === undefined)) e.push(`points/${i}/address: give a metric, or an interface and a counter`); });
    if (cfg.type === "websocket") {
      if (!/^wss?:\/\/[^\s/?#]+(\/\S*)?$/.test(c.url || "")) e.push(`connection/url: '${c.url || ""}' is not a ws:// or wss:// URL`);
      (cfg.points || []).forEach((p, i) => { if (!/^(\/[^/]*)*$/.test(p.address?.pointer ?? "x")) e.push(`points/${i}/address/pointer: '${p.address?.pointer}' is not a JSON pointer`); });
    }
    if (cfg.type === "grpc") (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if ((c.mode || "gnmi") === "gnmi" && !/^([A-Za-z][A-Za-z0-9_-]*:)?\//.test(a.path || "")) e.push(`points/${i}/address: gnmi mode needs a path that starts with /`);
      if (c.mode === "generic" && !/^\/?[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*\/(Get|List|Read|Query|Search|Watch|Subscribe|Stream|Fetch|Describe|Lookup|Find|Count|Check|Monitor)([A-Z0-9_][A-Za-z0-9_]*)?$/.test(a.method || ""))
        e.push(`points/${i}/address/method: '${a.method || ""}' is not a read method (spec 12 rule 10)`); });
  }

  // ------------------------------------------------------------------ discrete manufacturing: an MTConnect agent (VMC and lathe), an SHDR adapter and an ifm IO-Link master
  // with three sensors (same devices as run_demo.py, tools/simulators/mtconnect_agent.py and iolink_master.py)
  const MF_TYPES = ["mtconnect", "iolink"];
  const MTCSIM = {url: "http://10.20.3.10:5000/", adapter: {host: "10.20.3.15", port: 7878}};
  const IOLSIM = {host: "192.168.1.250", user: "opcare", password: "IoLink@2026"};
  const MTC_ITEMS = {"VMC-3Axis": [
      ["avail", "avail", "EVENT", "AVAILABILITY", "", "", ""], ["estop", "estop", "EVENT", "EMERGENCY_STOP", "", "", "Controller"], ["mode", "mode", "EVENT", "CONTROLLER_MODE", "", "", "Controller"],
      ["system", "system", "CONDITION", "SYSTEM", "", "", "Controller"], ["execution", "execution", "EVENT", "EXECUTION", "", "", "Controller/Path"], ["program", "program", "EVENT", "PROGRAM", "", "", "Controller/Path"],
      ["part_count", "PartCount", "EVENT", "PART_COUNT", "ALL", "", "Controller/Path"], ["path_feedrate", "Fact", "SAMPLE", "PATH_FEEDRATE", "ACTUAL", "MILLIMETER/SECOND", "Controller/Path"],
      ["macros", "macros", "EVENT", "VARIABLE", "", "", "Controller/Path", "DATA_SET"], ["Xact", "Xact", "SAMPLE", "POSITION", "ACTUAL", "MILLIMETER", "Axes/X"], ["Xload", "Xload", "SAMPLE", "LOAD", "", "PERCENT", "Axes/X"],
      ["Yact", "Yact", "SAMPLE", "POSITION", "ACTUAL", "MILLIMETER", "Axes/Y"], ["Zact", "Zact", "SAMPLE", "POSITION", "ACTUAL", "MILLIMETER", "Axes/Z"], ["servo_z", "servo_z", "CONDITION", "ACTUATOR", "", "", "Axes/Z"],
      ["Srpm", "Srpm", "SAMPLE", "ROTARY_VELOCITY", "ACTUAL", "REVOLUTION/MINUTE", "Axes/C"], ["Sload", "Sload", "SAMPLE", "LOAD", "", "PERCENT", "Axes/C"],
      ["Stemp", "Stemp", "SAMPLE", "TEMPERATURE", "", "CELSIUS", "Axes/C"], ["Stemp_cond", "Stemp_cond", "CONDITION", "TEMPERATURE", "", "", "Axes/C"], ["power", "power", "SAMPLE", "WATTAGE", "", "WATT", "Systems/Electric"]],
    "Lathe-2": [["l_avail", "avail", "EVENT", "AVAILABILITY", "", "", ""], ["l_execution", "execution", "EVENT", "EXECUTION", "", "", "Controller/Path"],
      ["l_part_count", "PartCount", "EVENT", "PART_COUNT", "ALL", "", "Controller/Path"], ["l_Srpm", "Srpm", "SAMPLE", "ROTARY_VELOCITY", "ACTUAL", "REVOLUTION/MINUTE", "Axes/C"]]};
  const MTC_UUID = {"VMC-3Axis": "opcare-vmc-01", "Lathe-2": "opcare-lathe-02"};
  function mtcValues(ms) {
    const t = (ms - t0) / 1000, cy = t % 30, ex = cy < 22 ? "ACTIVE" : cy < 28 ? "READY" : "STOPPED", hot = t % 40 > 30;
    return {avail: "AVAILABLE", estop: "ARMED", mode: "AUTOMATIC", system: ["NORMAL", "", ""], execution: ex, program: "O1234-BRACKET", part_count: String(Math.floor(t / 6)),
      path_feedrate: (ex === "ACTIVE" ? 25 + 5 * Math.sin(t) : 0).toFixed(2), macros: {"#500": "12.5", "#501": String(Math.floor(t / 6) % 7), TOOL: "T12"},
      Xact: (100 * Math.sin(t / 3)).toFixed(3), Xload: (30 + 10 * Math.sin(t)).toFixed(1), Yact: (60 * Math.cos(t / 3)).toFixed(3), Zact: (-20 - 5 * Math.sin(t / 2)).toFixed(3), servo_z: ["NORMAL", "", ""],
      Srpm: (ex === "ACTIVE" ? 8000 + 200 * Math.sin(t / 4) : 0).toFixed(0), Sload: (42 + 8 * Math.sin(t / 2)).toFixed(1), Stemp: ((hot ? 71 : 46) + Math.sin(t / 5)).toFixed(1),
      Stemp_cond: hot ? ["WARNING", "OVERTEMP", "Spindle temperature high"] : ["NORMAL", "", ""], power: (ex === "ACTIVE" ? 11500 + 800 * Math.sin(t) : 1200).toFixed(0),
      l_avail: "AVAILABLE", l_execution: "READY", l_part_count: String(400 + Math.floor(t / 20)), l_Srpm: "0"};
  }
  const IOL_PORTS = {1: {deviceid: 101, product: "OP-DT35", name: "Distance sensor OP-DT35", serial: "DT35-000417", tag: "TANK-1 LEVEL",
      items: [["Distance", 16, 16, "uint", "mm"], ["Signal level", 8, 8, "uint", "%"], ["OUT1", 0, 1, "bool"], ["OUT2", 1, 1, "bool"]]},
    2: {deviceid: 102, product: "OP-TT20", name: "Temperature sensor OP-TT20", serial: "TT20-118802", tag: "OVEN ZONE 2",
      items: [["Temperature", 16, 16, "int", "°C", 0.1], ["Device status", 8, 8, "uint"], ["OUT1", 0, 1, "bool"]]},
    3: {deviceid: 103, product: "OP-PT10", name: "Pressure sensor OP-PT10", serial: "PT10-552310", tag: "AIR SUPPLY", items: [["Pressure", 0, 32, "float32", "bar"]]}};
  function iolPd(port, ms) {
    const t = (ms - t0) / 1000, b = new DataView(new ArrayBuffer(4));
    if (port === 1) { const d = Math.round(520 + 180 * Math.sin(t / 8)); b.setUint16(0, d); b.setUint8(2, 87); b.setUint8(3, (d < 600 ? 1 : 0) | (d < 400 ? 2 : 0)); }
    if (port === 2) { const x = 21.5 + 3 * Math.sin(t / 20); b.setInt16(0, Math.round(x * 10)); b.setUint8(2, x > 24 ? 1 : 0); b.setUint8(3, x > 23 ? 1 : 0); }
    if (port === 3) b.setFloat32(0, 6.2 + 0.3 * Math.sin(t / 5));
    return b;
  }
  function iolBits(dv, off, len, type) {     // bit offsets as in IODDs: 0 = least significant bit of the last byte
    const n = dv.byteLength * 8;
    if (off + len > n) return undefined;
    if (type === "float32" && len === 32 && off % 8 === 0) return dv.getFloat32(dv.byteLength - 4 - off / 8);
    let v = 0;
    for (let i = len - 1; i >= 0; i--) { const bit = off + i, byte = dv.byteLength - 1 - Math.floor(bit / 8); v = v * 2 + ((dv.getUint8(byte) >> (bit % 8)) & 1); }
    if (type === "int" && v >= 2 ** (len - 1)) v -= 2 ** len;
    return type === "bool" ? v === 1 : v;
  }
  const ioddDevice = (ref) => { const m = String(secrets.get(ref) || "").match(/<DeviceIdentity[^>]*deviceId="(\d+)"/); return m ? Number(m[1]) : null; };
  function mfAccess(cfg, d) {
    const c = cfg.connection || {};
    if (cfg.type === "mtconnect") {
      if (c.mode === "adapter") return c.host === MTCSIM.adapter.host && Number(c.port ?? 7878) === MTCSIM.adapter.port ? {}
        : {error: {code: "CONN_REFUSED", message: `${c.host || "?"}:${c.port ?? 7878}: connection refused (in this demo the lathe's SHDR adapter is ${MTCSIM.adapter.host}:${MTCSIM.adapter.port})`}};
      if (String(c.url || "").replace(/\/?$/, "/") !== MTCSIM.url) return {error: {code: "CONN_REFUSED", message: `${c.url || "?"}: connection refused (in this demo the agent is ${MTCSIM.url})`}};
      if (c.device && !MTC_ITEMS[c.device] && !Object.values(MTC_UUID).includes(c.device)) return {error: {code: "POINT_NOT_FOUND", message: `MTConnectError NO_DEVICE: Could not find the device '${c.device}'`}};
      return {};
    }
    const u = String(c.url || "").replace(/\/$/, ""), json = (c.api || "json") === "json";
    if (!u.startsWith(`http://${IOLSIM.host}`)) return {error: {code: "CONN_REFUSED", message: `${c.url || "?"}: connection refused (in this demo the IO-Link master is http://${IOLSIM.host}/)`}};
    if (json && !/\/iolink\/v[12]$/.test(u)) return {error: {code: "PROTOCOL_ERROR", message: `HTTP 404 from ${c.url}: the JSON API is at http://${IOLSIM.host}/iolink/v1`}};
    if (!json && u !== `http://${IOLSIM.host}`) return {error: {code: "PROTOCOL_ERROR", message: `HTTP 404 from ${c.url}: IoT Core services are at the master's root, http://${IOLSIM.host}/`}};
    if (c.auth !== "basic" || c.username !== IOLSIM.user || secrets.get(c.password_ref) !== IOLSIM.password) return {error: {code: "AUTH_FAILED", message: `HTTP 401 (in this demo: user ${IOLSIM.user} / ${IOLSIM.password})`}};
    if (!d) return {};
    const port = IOL_PORTS[d.port];
    if (!port) return {error: {code: "CONN_CLOSED", message: `port ${d.port} is ${d.port >= 1 && d.port <= 4 ? "NOT_AVAILABLE (no device plugged in)" : "not on this master (it has 4 ports)"}`}, offline: true};
    if (d.iodd_ref) { const id = ioddDevice(d.iodd_ref);
      if (id === null) return {error: {code: "CFG_INVALID", message: `${d.id}: the IODD could not be read`}};
      if (id !== port.deviceid) return {error: {code: "CFG_INVALID", message: `${d.id}: port ${d.port} holds device id ${port.deviceid} (${port.product}), the IODD describes device id ${id}`}}; }
    return {port, iodd: Boolean(d.iodd_ref)};
  }
  function mfValue(cfg, p, ms) {
    const a = p.address || {}, c = cfg.connection || {};
    if (cfg.type === "mtconnect") {
      if (mfAccess(cfg).error) return {v: null, q: 24};
      const vals = mtcValues(ms);
      let id;
      if (c.mode === "adapter") id = a.key;
      else { const dev = Object.keys(MTC_ITEMS).find((k) => k === a.device || MTC_UUID[k] === a.device), it = dev && MTC_ITEMS[dev].find((x) => x[0] === a.data_item || x[1] === a.data_item); id = it?.[0]; }
      let x = vals[id];
      if (x === undefined) return {v: null, q: 4, f: ["POINT_NOT_FOUND"]};
      if (Array.isArray(x)) { const f = a.field || "level"; x = f === "message" ? x[2] : f === "native_code" ? x[1] : f === "active" ? (x[0] === "NORMAL" ? 0 : 1) : x[0];
        if (p.data_type !== "string" && (a.field || "level") === "level") x = {NORMAL: 0, WARNING: 1, FAULT: 2}[x]; }
      else if (typeof x === "object") { if (!a.entry || !(a.entry in x)) return {v: null, q: 4, f: ["ENTRY_NOT_FOUND"]}; x = x[a.entry]; }
      if (x === "UNAVAILABLE") return {v: null, q: 0, f: ["NOT_AVAILABLE"]};
      if (p.data_type === "string") return {v: String(x), q: 192};
      if (p.data_type === "bool") return {v: Boolean(Number(x)), q: 192};
      const n = Number(x);
      return Number.isNaN(n) ? {v: null, q: 4, f: ["TYPE_MISMATCH"]} : {v: p.data_type === "int" ? Math.round(n) : scale(p, n), q: 192};
    }
    const d = (c.devices || []).find((x) => x.id === a.device), acc = mfAccess(cfg, d);
    if (acc.error) return {v: null, q: acc.offline ? 24 : 4, f: acc.offline ? [] : [acc.error.code]};
    if (a.status) return {v: "DEVICE_ONLINE", q: 192};
    if (a.index !== undefined) { const v = {16: "Opcare Smart Services", 17: "Opcare simulated sensors", 18: acc.port.name, 19: acc.port.product, 21: acc.port.serial, 22: "HW 2", 23: "FW 1.4.0", 24: acc.port.tag}[a.index];
      return v === undefined ? {v: null, q: 4, f: ["PARAMETER_NOT_READ"]} : {v: p.data_type === "string" ? v : null, q: p.data_type === "string" ? 192 : 4, ...(p.data_type === "string" ? {} : {f: ["TYPE_MISMATCH"]})}; }
    const dv = iolPd(d.port, ms);
    let x;
    if (a.item !== undefined) {
      if (!acc.iodd) return {v: null, q: 4, f: ["ITEM_NOT_FOUND"]};
      const it = acc.port.items.find((y) => y[0].toLowerCase() === String(a.item).toLowerCase());
      if (!it) return {v: null, q: 4, f: ["ITEM_NOT_FOUND"]};
      x = iolBits(dv, it[1], it[2], it[3]);
      if (typeof x === "number" && it[5]) x = r(x * it[5], 3);
    } else {
      x = iolBits(dv, a.bit_offset ?? 0, a.bit_length ?? 8, a.type || "uint");
      if (x === undefined) return {v: null, q: 4, f: ["PD_TOO_SHORT"]};
      if (typeof x === "number") x = r(x * (a.gradient ?? 1) + (a.offset ?? 0), 4);
    }
    if (p.data_type === "string") return {v: String(x), q: 192};
    if (p.data_type === "bool") return {v: Boolean(x), q: 192};
    return {v: p.data_type === "int" ? Math.round(Number(x)) : scale(p, Number(x)), q: 192};
  }
  const mfDevices = (cfg) => cfg.type === "iolink" ? cfg.connection.devices || [] : [{id: cfg.connection?.mode === "adapter" ? "adapter" : "agent"}];
  const mfDevOf = (cfg, p) => cfg.type === "iolink" ? p.address?.device : cfg.connection?.mode === "adapter" ? "adapter" : "agent";
  async function mfTest(cfg) {
    const c = cfg.connection || {}, ms = now();
    await sleep(rnd(300, 700));
    if (cfg.type === "mtconnect") {
      const acc = mfAccess(cfg), dev = mfDevices(cfg)[0].id;
      if (acc.error) return {devices: [{id: dev, ok: false, latency_ms: r(rnd(3, 30), 1), error: acc.error}]};
      const vals = mtcValues(ms), pts = cfg.points || [], found = pts.filter((p) => mfValue(cfg, p, ms).q !== 4).length;
      if (c.mode === "adapter") return {devices: [{id: dev, ok: true, latency_ms: r(rnd(2, 8), 1), info: {lines: 14, pong: true, keys: Object.keys(vals).filter((k) => !k.startsWith("l_")).length, points_found: `${found} of ${pts.length}`}}]};
      const devs = c.device ? [Object.keys(MTC_ITEMS).find((k) => k === c.device || MTC_UUID[k] === c.device)] : Object.keys(MTC_ITEMS);
      return {devices: [{id: dev, ok: true, latency_ms: r(rnd(8, 25), 1), info: {version: "2.2.0.0", devices: devs.join(", "), data_items: devs.reduce((s, k) => s + MTC_ITEMS[k].length, 0),
        availability: "AVAILABLE", buffer: 2048, points_found: `${found} of ${pts.length}`}}]};
    }
    return {devices: (c.devices || []).map((d) => { const acc = mfAccess(cfg, d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: r(rnd(5, 20), 1), error: acc.error};
      const pd = iolPd(d.port, ms), hex = [...new Uint8Array(pd.buffer)].map((b) => b.toString(16).padStart(2, "0")).join(" ");
      const decoded = acc.iodd ? acc.port.items.map((it) => { let x = iolBits(pd, it[1], it[2], it[3]); if (typeof x === "number" && it[5]) x = r(x * it[5], 3); if (typeof x === "number" && it[3] === "float32") x = r(x, 3); return `${it[0]} ${x}${it[4] ? " " + it[4] : ""}`; }).join(", ") : null;
      return {id: d.id, ok: true, latency_ms: r(rnd(5, 20), 1), info: {master: "ifm AL1350 (simulated)", api: (c.api || "json") === "json" ? "JSON REST v1" : "IoT Core", port: d.port, device: acc.port.product,
        ids: `vendor 1999, device ${acc.port.deviceid}`, pd_bytes: 4, pd: hex, ...(acc.iodd ? {iodd: `${acc.port.name} (matches)`, decoded} : {})}}; })};
  }
  function mfBrowse(cfg, args) {
    const c = cfg.connection || {}, path = String(args.path || ""), ms = now(), top = mfAccess(cfg);
    if (top.error) return {error: top.error};
    if (cfg.type === "mtconnect") {
      const vals = mtcValues(ms);
      const kindOf = (v) => Array.isArray(v) ? "condition" : typeof v === "object" ? "data_set" : "value";
      if (c.mode === "adapter") return {items: Object.entries(vals).filter(([k]) => !k.startsWith("l_")).map(([k, v]) => { const kind = kindOf(v);
        return {path: k, name: k, kind: "variable", has_children: false, data_type: kind === "condition" || Number.isNaN(Number(v)) ? "string" : "float",
          address: {key: k, ...(kind !== "value" ? {kind} : {})}, info: {sample: kind === "condition" ? v[0] : kind === "data_set" ? JSON.stringify(v) : v, ...(kind !== "value" ? {kind} : {})}}; })};
      const devs = Object.keys(MTC_ITEMS).filter((k) => !c.device || k === c.device || MTC_UUID[k] === c.device);
      if (!path) return {items: devs.map((k) => ({path: k, name: k, kind: "folder", has_children: true, info: {uuid: MTC_UUID[k], kind: "Device", data_items: MTC_ITEMS[k].length, description: `Simulated ${k}`}}))};
      const [dev, ...rest] = path.split("/"), comp = rest.join("/"), items = MTC_ITEMS[dev];
      if (!items) return {error: {code: "ADDR_INVALID", message: `unknown device '${dev}'`}};
      const here = items.filter((x) => x[6] === comp), subs = [...new Set(items.filter((x) => x[6].startsWith(comp ? comp + "/" : "") && x[6] !== comp).map((x) => x[6].slice(comp ? comp.length + 1 : 0).split("/")[0]))];
      return {items: [...subs.filter(Boolean).map((sname) => ({path: `${path}/${sname}`, name: sname, kind: "folder", has_children: true})),
        ...here.map((x) => { const v = vals[x[0]], kind = kindOf(v), num = x[2] === "SAMPLE" || x[3] === "PART_COUNT";
          return {path: `${path}#${x[0]}`, name: x[1], kind: "variable", has_children: false, data_type: kind === "condition" || !num ? "string" : x[3] === "PART_COUNT" ? "int" : "float",
            address: {device: dev, data_item: x[0]}, info: {category: x[2], type: x[3] + (x[4] ? `:${x[4]}` : ""), ...(x[5] ? {unit: x[5]} : {}), sample: kind === "condition" ? v[0] : kind === "data_set" ? JSON.stringify(v) : v}}; })]};
    }
    const ds = c.devices || [];
    if (!path) return {items: [1, 2, 3, 4].map((n) => { const d = ds.find((x) => Number(x.port) === n), prt = IOL_PORTS[n];
      if (d) return {path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {port: n, status: prt ? "DEVICE_ONLINE" : "NOT_AVAILABLE", ...(prt ? {device: prt.product} : {})}};
      if (prt) return {path: `port:${n}`, name: `Port ${n} · ${prt.product} (not configured)`, kind: "folder", has_children: false, info: {found: true, port: n, status: "DEVICE_ONLINE", vendor_id: 1999, device_id: prt.deviceid, product: prt.product},
        device_entry: {id: prt.product.toLowerCase(), port: n, name: prt.name}};
      return {path: `port:${n}`, name: `Port ${n} · NOT_AVAILABLE`, kind: "object", has_children: false, info: {port: n, status: "NOT_AVAILABLE"}}; })};
    const d = ds.find((x) => x.id === path);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
    const acc = mfAccess(cfg, d);
    if (acc.error) return {items: [], note: acc.error.message};
    const pd = iolPd(d.port, ms), items = [{path: `${path}/status`, name: "Port status", kind: "variable", has_children: false, data_type: "string", address: {device: path, status: true}, info: {sample: "DEVICE_ONLINE"}}];
    if (acc.iodd) acc.port.items.forEach((it, i) => { let x = iolBits(pd, it[1], it[2], it[3]); if (typeof x === "number" && it[5]) x = r(x * it[5], 3); if (it[3] === "float32") x = r(x, 3);
      items.push({path: `${path}/pd/${i + 1}`, name: it[0], kind: "variable", has_children: false, data_type: it[3] === "bool" ? "bool" : "float", address: {device: path, item: it[0]},
        info: {...(it[4] ? {unit: it[4]} : {}), bits: `${it[1]}+${it[2]}`, sample: x}}); });
    else [0, 1, 2, 3].forEach((k) => items.push({path: `${path}/byte/${k}`, name: `Process data byte ${k} (bits ${(3 - k) * 8}+8)`, kind: "variable", has_children: false, data_type: "float",
      address: {device: path, bit_offset: (3 - k) * 8, bit_length: 8, type: "uint"}, info: {sample: pd.getUint8(k)}}));
    [[16, "Vendor name", "Opcare Smart Services"], [18, "Product name", acc.port.name], [19, "Product ID", acc.port.product], [21, "Serial number", acc.port.serial], [23, "Firmware revision", "FW 1.4.0"], [24, "Application-specific tag", acc.port.tag]]
      .forEach(([idx, n, v]) => items.push({path: `${path}/param/${idx}`, name: `${n} (index ${idx})`, kind: "variable", has_children: false, data_type: "string", address: {device: path, index: idx}, info: {sample: v}}));
    return {items};
  }
  function validateMf(cfg, e) {
    const c = cfg.connection || {};
    if (cfg.type === "mtconnect") {
      if (c.mode === "adapter" ? !c.host : !/^https?:\/\/[^\s/?#]+(\/[^\s?#]*)?$/.test(c.url || "")) e.push(c.mode === "adapter" ? "connection: 'host' is a required property" : `connection/url: '${c.url || ""}' is not an http(s) URL`);
      (cfg.points || []).forEach((p, i) => { const a = p.address || {};
        if (c.mode === "adapter" ? !a.key : !(a.device && a.data_item)) e.push(`points/${i}/address: ${c.mode === "adapter" ? "'key' is required" : "'device' and 'data_item' are required"}`); });
      return;
    }
    if (!/^https?:\/\/[^\s/?#]+(\/[^\s?#]*)?$/.test(c.url || "")) e.push(`connection/url: '${c.url || ""}' is not an http(s) URL`);
    const ids = new Set((c.devices || []).map((d) => d.id)), ports = (c.devices || []).map((d) => `${d.master ?? 1}/${d.port}`);
    if (new Set(ports).size !== ports.length) e.push("connection/devices: two devices on the same port");
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (!ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if ([a.item !== undefined, a.bit_offset !== undefined, a.index !== undefined, a.status === true].filter(Boolean).length !== 1) e.push(`points/${i}/address: give one of item, bit_offset, index or status`); });
  }

  // ------------------------------------------------------------------ transport & infrastructure: a DATEX II traffic centre, a bus operator's GTFS Realtime and SIRI feeds and
  // aircraft around Cairo airport (ADS-B receiver and ASTERIX), as tools/simulators/traffic_centre.py, transit_operator.py and aircraft_sim.py
  const TR_TYPES = ["datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf"];
  const TRSIM = {tmc: "http://10.60.1.10:8090", bus: "https://rt.citybus.example", key: "bus-2026", adsb: {host: "10.62.0.30", ports: {beast: 30005, avr: 30002, sbs: 30003}}, asterix: 8600,
    airport: [30.1219, 31.4056], radar: [30.11, 31.39]};
  const TMC_SITES = [["RR-N-0101", "Ring Road North km 1.0 (clockwise)", 3], ["RR-N-0145", "Ring Road North km 4.5 (clockwise)", 3],
    ["RR-E-0210", "Ring Road East km 21.0 (anticlockwise)", 2], ["AX-0007", "Airport axis km 0.7", 2]];
  const TMC_ROUTES = [["TT-RR-N", "Ring Road North: Mehwar to Airport", 9.8], ["TT-RR-E", "Ring Road East: Airport to Maadi", 21.5]];
  const TMC_FEEDS = {"/v2/measured.xml": ["measured", "2.3"], "/v2/measured.xml.gz": ["measured", "2.3"], "/v3/measured.xml": ["measured", "3.3"], "/v2/sites.xml": ["sites", "2.3"],
    "/v2/traveltimes.xml": ["traveltimes", "2.3"], "/v2/situations.xml": ["situations", "2.3"], "/v3/situations.xml": ["situations", "3.3"], "/v2/vms.xml": ["vms", "2.3"]};
  const TMC_PUB = {measured: "MeasuredDataPublication", sites: "MeasurementSiteTablePublication", traveltimes: "ElaboratedDataPublication", situations: "SituationPublication", vms: "VmsPublication"};
  function tmcLane(site, lane, ms) {
    const m = Math.floor(ms / 60000), peak = 0.6 + 0.4 * Math.sin(m / 30 + site);
    const flow = Math.trunc(1200 * peak * (1.15 - 0.15 * lane) + 20 * ((m + lane) % 3)), speed = r(Math.max(18, 98 - 55 * peak + 3 * lane + 2 * Math.sin(m + site)), 1);
    return {flow, speed, occupancy: r(Math.min(95, flow / speed / 1.8), 1)};
  }
  const tmcAccident = (ms) => (ms - t0) % 600000 < 300000;         // an accident for 5 min of every 10
  const tmcSituations = (ms) => [...(tmcAccident(ms) ? [["SIT-ACC-1", "Accident", 3, "Collision on Ring Road North, left lane blocked"]] : []),
    ["SIT-RW-7", "MaintenanceWorks", 2, "Resurfacing on the Airport axis, one lane closed at night"], ["SIT-AT-3", "AbnormalTraffic", 1, "Slow traffic towards the airport"]];
  const BUS_ROUTES = {R10: ["10 Maadi - Downtown", [["S101", "Maadi Station"], ["S102", "Degla Square"], ["S103", "Corniche Maadi"], ["S104", "Old Cairo"], ["S105", "Tahrir"]]],
    R22: ["22 Nasr City - Airport", [["S201", "Rabaa"], ["S202", "City Stars"], ["S203", "Heliopolis"], ["S204", "Airport T3"]]],
    R35: ["35 Ring Road Express", [["S301", "Mehwar"], ["S302", "Mounib"], ["S303", "Maadi Ring"], ["S304", "Nasr City Ring"]]]};
  const BUS_FEEDS = {"/gtfs-rt/all.pb": ["gtfs-rt", "all"], "/gtfs-rt/vehicle-positions.pb": ["gtfs-rt", "vehicles"], "/gtfs-rt/trip-updates.pb": ["gtfs-rt", "trips"], "/gtfs-rt/alerts.pb": ["gtfs-rt", "alerts"],
    "/siri/vm.xml": ["siri", "vm"], "/siri/et.xml": ["siri", "et"], "/siri/sx.xml": ["siri", "sx"], "/siri/sm.xml": ["siri", "sm"], "/siri/service": ["siri", "request"]};
  function busNet(ms) {
    const t = (ms - t0) / 1000, out = [];
    for (const [rid, [, stops]] of Object.entries(BUS_ROUTES)) for (let k = 0; k < 2; k++) {
      const run = stops.length - 1, x = ((t / 240) + k * run / 2) % run, i = Math.floor(x), f = x - i, at = f < 0.08;
      const delay = Math.trunc({R10: 90, R22: 240, R35: 30}[rid] + 60 * Math.sin(t / 300 + k) + 30 * k);
      out.push({id: `BUS-${rid.slice(1)}${k + 1}`, route: rid, trip: `T-${rid}-${String(k + 1).padStart(2, "0")}`, delay, status: at ? "STOPPED_AT" : "IN_TRANSIT_TO", stop: at ? stops[i][0] : stops[i + 1][0],
        speed: at ? 0 : r(8 + 3 * Math.sin(t / 37), 1), bearing: r((90 + 60 * k + 40 * i) % 360, 1), lat: r(30.0 + 0.02 * i + 0.01 * f, 6), lon: r(31.25 + 0.03 * i, 6),
        occupancy: rid === "R22" ? "STANDING_ROOM_ONLY" : "MANY_SEATS_AVAILABLE", label: rid.slice(1),
        calls: stops.slice(i + 1).map(([s], j) => [s, Math.round(ms / 1000 + (j + 1 - f) * 240)])});
    }
    return out;
  }
  const busAlerts = (ms) => (ms - t0) < 3600e3 ? [{id: "alert-detour-22", route: "R22", stops: ["S202"], text: "Route 22 detour: City Stars stop closed, use Rabaa"}] : [];
  const AIR_FLEET = [["010203", "MSR777", "departure", 120, 12, 6000, 280, 2200, "2101"], ["4CA2B1", "RYR4KA", "arrival", 300, 70, 14000, 320, -1600, "4401"],
    ["06A1C7", "QTR1302", "arrival", 70, 45, 9000, 260, -1200, "3320"], ["896143", "UAE923", "cruise", 210, 90, 37000, 470, 0, "6602"], ["01020A", "MSR92", "hold", 20, 30, 8000, 230, 0, "7700"]];
  function geoDest([la, lo], brg, km) {
    const d = km / 6371.0088, b = brg * Math.PI / 180, la1 = la * Math.PI / 180, lo1 = lo * Math.PI / 180;
    const la2 = Math.asin(Math.sin(la1) * Math.cos(d) + Math.cos(la1) * Math.sin(d) * Math.cos(b));
    return [la2 * 180 / Math.PI, (lo1 + Math.atan2(Math.sin(b) * Math.sin(d) * Math.cos(la1), Math.cos(d) - Math.sin(la1) * Math.sin(la2))) * 180 / Math.PI];
  }
  function geoKm([a, b], [c, d]) { const R = Math.PI / 180, x = Math.sin((c - a) * R / 2) ** 2 + Math.cos(a * R) * Math.cos(c * R) * Math.sin((d - b) * R / 2) ** 2; return 2 * 6371.0088 * Math.asin(Math.sqrt(x)); }
  function airSky(ms) {
    const t = ((ms - t0) / 1000) % 1200;                                     // the traffic repeats every 20 min
    return AIR_FLEET.map(([icao, callsign, kind, brg, dist, alt0, spd, climb, squawk]) => {
      const km = spd * 1.852 * t / 3600; let p, trk;
      if (kind === "hold") { const ang = (brg + t * 2) % 360; p = geoDest(geoDest(TRSIM.airport, brg, dist), ang, 5); trk = (ang + 90) % 360; }
      else if (kind === "departure") { p = geoDest(TRSIM.airport, brg, dist + km); trk = brg; }
      else if (kind === "arrival") { p = geoDest(TRSIM.airport, brg, Math.max(5, dist - km)); trk = (brg + 180) % 360; }
      else { p = geoDest(geoDest(TRSIM.airport, brg, dist), (brg + 90) % 360, km); trk = (brg + 90) % 360; }
      const alt = Math.floor(Math.max(1500, Math.min(41000, alt0 + climb * t / 60)) / 25) * 25;
      return {icao, callsign, lat: r(p[0], 6), lon: r(p[1], 6), altitude: alt, geo_altitude: alt + 175, ground_speed: spd, track: r(trk, 1), heading: r(trk, 1), vertical_rate: alt > 1500 && alt < 41000 ? climb : 0,
        squawk, emergency: squawk === "7700" ? "general" : "none", on_ground: false, category: "A3", age: r(rnd(0.2, 1.5), 1), messages: Math.floor(t * 6)};
    });
  }
  const feedPath = (u, base) => { const s = String(u || ""); return s.startsWith(base) ? s.slice(base.length).replace(/\?.*$/, "") : null; };
  function trFeed(cfg, f) {
    const c = cfg.connection || {};
    if (cfg.type === "datex2") {
      const p = feedPath(f.url, TRSIM.tmc);
      if (p === null) return {error: {code: "CONN_REFUSED", message: `${f.url || "?"}: connection refused (in this demo the traffic centre is ${TRSIM.tmc}/v2/measured.xml.gz and others)`}};
      if (!TMC_FEEDS[p]) return {error: {code: "PROTOCOL_ERROR", message: `HTTP 404 from ${f.url} (publications: ${Object.keys(TMC_FEEDS).join(", ")})`}};
      return {kind: TMC_FEEDS[p][0], version: TMC_FEEDS[p][1]};
    }
    const p = feedPath(f.url, TRSIM.bus);
    if (p === null) return {error: {code: "CONN_REFUSED", message: `${f.url || "?"}: connection refused (in this demo the operator is ${TRSIM.bus}/gtfs-rt/all.pb, /siri/vm.xml, …)`}};
    if (!BUS_FEEDS[p]) return {error: {code: "PROTOCOL_ERROR", message: `HTTP 404 from ${f.url}`}};
    if (c.auth !== "header" || String(c.header_name || "").toLowerCase() !== "x-api-key" || secrets.get(c.header_value_ref) !== TRSIM.key)
      return {error: {code: "AUTH_FAILED", message: `HTTP 401 (in this demo: API key in the header x-api-key, value ${TRSIM.key})`}};
    const [fmt, what] = BUS_FEEDS[p];
    if (what === "request" && !f.siri_request) return {error: {code: "PROTOCOL_ERROR", message: `HTTP 405 from ${f.url}: the SIRI service endpoint takes a ServiceRequest (choose "SIRI request")`}};
    if (what !== "request" && f.siri_request) return {error: {code: "PROTOCOL_ERROR", message: `HTTP 405 from ${f.url}: only GET here (the ServiceRequest endpoint is ${TRSIM.bus}/siri/service)`}};
    if (f.format && f.format !== fmt) return {error: {code: "PROTOCOL_ERROR", message: `${f.id}: the content is ${fmt === "siri" ? "SIRI XML" : "GTFS Realtime protobuf"}, the feed is set to ${f.format}`}};
    return {fmt, what: what === "request" ? f.siri_request.type : what};
  }
  function trAccess(cfg, d) {
    const c = cfg.connection || {};
    if (cfg.type === "surveillance") {
      if (c.input === "asterix") return Number(c.port ?? 8600) === TRSIM.asterix ? {} : {error: {code: "TIMEOUT", message: `no ASTERIX datagram on udp/${c.port} (in this demo the SDDS sends to udp/${TRSIM.asterix})`}};
      const port = Number(c.port ?? TRSIM.adsb.ports[c.input || "beast"]);
      if (c.host !== TRSIM.adsb.host) return {error: {code: "CONN_REFUSED", message: `${c.host || "?"}:${port}: connection refused (in this demo the receiver is ${TRSIM.adsb.host})`}};
      return port === TRSIM.adsb.ports[c.input || "beast"] ? {} : {error: {code: "CONN_REFUSED", message: `${c.host}:${port}: connection refused (${c.input || "beast"} is on port ${TRSIM.adsb.ports[c.input || "beast"]})`}};
    }
    const f = d ? (c.feeds || []).find((x) => x.id === d.id) : (c.feeds || [])[0];
    return f ? trFeed(cfg, f) : {error: {code: "CFG_INVALID", message: "no feeds"}};
  }
  const trDevices = (cfg) => cfg.type === "surveillance" ? [{id: "receiver"}] : (cfg.connection.feeds || []).map((f) => ({id: f.id}));
  function trDevOf(cfg, p) {
    if (cfg.type === "surveillance") return "receiver";
    const fs = cfg.connection.feeds || [];
    if (p.address?.feed) return p.address.feed;
    if (cfg.type === "datex2") { const a = p.address || {}, want = a.situation ? "situations" : a.vms_unit !== undefined ? "vms" : TMC_ROUTES.some((x) => x[0] === a.site) ? "traveltimes" : "measured";
      return (fs.find((f) => trFeed(cfg, f).kind === want) || fs[0])?.id; }
    return fs[0]?.id;
  }
  const typed = (p, x) => x === null || x === undefined ? {v: null, q: 4, f: ["NOT_AVAILABLE"]} : p.data_type === "string" ? {v: String(x), q: 192}
    : p.data_type === "bool" ? {v: Boolean(x), q: 192} : typeof x === "string" && Number.isNaN(Number(x)) ? {v: null, q: 4, f: ["TYPE_MISMATCH"]}
    : {v: p.data_type === "int" ? Math.round(Number(x)) : scale(p, Number(x)), q: 192};
  function trValue(cfg, p, ms) {
    const a = p.address || {}, c = cfg.connection || {};
    if (cfg.type === "surveillance") {
      if (trAccess(cfg).error) return {v: null, q: 24};
      const sky = airSky(ms), rx = c.receiver ? [c.receiver.lat, c.receiver.lon] : null;
      if (a.summary) return typed(p, {aircraft: sky.length, positions: sky.length, messages_per_s: r(rnd(55, 70), 1), messages: Math.floor((ms - t0) / 1000 * 62),
        max_range_km: rx ? r(Math.max(...sky.map((s) => geoKm(rx, [s.lat, s.lon]))), 1) : null, emergencies: sky.filter((s) => s.emergency !== "none").length}[a.summary]);
      const s = a.aircraft !== undefined ? sky.find((x) => x.icao === String(a.aircraft).toUpperCase()) : a.callsign !== undefined ? sky.find((x) => x.callsign === String(a.callsign).toUpperCase())
        : c.input === "asterix" ? sky[Number(String(a.track).split("/").pop()) - 4001] : null;
      if (!s) return {v: null, q: 0, f: ["NOT_IN_VIEW"]};
      if (a.field === "distance") return rx ? typed(p, r(geoKm(rx, [s.lat, s.lon]), 2)) : {v: null, q: 4, f: ["NO_RECEIVER_POSITION"]};
      return typed(p, s[a.field]);
    }
    const f = (c.feeds || []).find((x) => x.id === trDevOf(cfg, p)), acc = f ? trFeed(cfg, f) : {error: {}};
    if (acc.error) return {v: null, q: 24};
    if (cfg.type === "datex2") {
      if (a.situation) { if (acc.kind !== "situations") return {v: null, q: 4, f: ["NO_SITUATIONS"]};
        const l = tmcSituations(ms).filter((x) => !a.record_type || x[1] === a.record_type);
        return typed(p, a.situation === "max_severity" ? Math.max(0, ...l.map((x) => x[2])) : l.length); }
      if (a.vms_unit !== undefined) { if (a.vms_unit !== "VMS-RR-N-01") return {v: null, q: 4, f: ["SITE_NOT_FOUND"]};
        return typed(p, a.field === "working" ? true : tmcAccident(ms) ? "ACCIDENT 2 KM AHEAD / LEFT LANE CLOSED" : "AIRPORT 18 MIN / MAADI 25 MIN"); }
      const rt = TMC_ROUTES.find((x) => x[0] === a.site);
      if (rt) { const m = Math.floor(ms / 60000); return typed(p, Math.trunc(rt[2] / Math.max(20, 85 - 40 * (0.6 + 0.4 * Math.sin(m / 30))) * 3600)); }
      const si = TMC_SITES.findIndex((x) => x[0] === a.site);
      if (si < 0 || acc.kind !== "measured") return {v: null, q: 4, f: ["SITE_NOT_FOUND"]};
      const q = a.quantity || "flow", key = q === "concentration" ? "occupancy" : q;
      if (!["flow", "speed", "occupancy"].includes(key)) return {v: null, q: 4, f: ["QUANTITY_NOT_FOUND"]};
      const lanes = Array.from({length: TMC_SITES[si][2]}, (_, i) => i + 1), err = (l) => a.site === "AX-0007" && l === 2;
      if (a.index !== undefined) { const l = Math.floor((a.index - 1) / 3) + 1; if (!lanes.includes(l)) return {v: null, q: 4, f: ["INDEX_NOT_FOUND"]};
        return err(l) ? {v: null, q: 0, f: ["DATA_ERROR"]} : typed(p, tmcLane(si, l, ms)[key]); }
      const ok = lanes.filter((l) => !err(l)).map((l) => tmcLane(si, l, ms)[key]);
      const agg = a.aggregate || (key === "flow" ? "sum" : "mean"), x = agg === "sum" ? ok.reduce((s, v) => s + v, 0) : agg === "max" ? Math.max(...ok) : agg === "min" ? Math.min(...ok) : ok.reduce((s, v) => s + v, 0) / ok.length;
      const out = typed(p, r(x, 2));
      return ok.length < lanes.length ? {...out, q: 64, f: ["PARTIAL"]} : out;
    }
    const net = busNet(ms);
    if (a.summary) return typed(p, {vehicles: net.length, trips: net.length + 1, alerts: busAlerts(ms).length, entities: 2 * net.length + 1 + busAlerts(ms).length, age: 5}[a.summary]);
    if (a.alerts) return typed(p, busAlerts(ms).filter((x) => (!a.route || x.route === a.route) && (!a.at_stop || x.stops.includes(a.at_stop))).length);
    if (a.vehicle !== undefined) { const v = net.find((x) => x.id === a.vehicle); if (!v) return {v: null, q: 0, f: ["NOT_IN_FEED"]};
      return typed(p, a.field === "age" ? 5 : v[a.field]); }
    if (a.trip !== undefined) { if (a.trip === "T-R35-03") return typed(p, a.field === "status" ? "CANCELED" : null);
      const v = net.find((x) => x.trip === a.trip); if (!v) return {v: null, q: 0, f: ["NOT_IN_FEED"]};
      const call = a.stop ? v.calls.find((x) => x[0] === a.stop) : v.calls[0];
      return typed(p, {delay: v.delay, status: "SCHEDULED", vehicle: v.id, route: v.route, arrival: call?.[1], departure: call ? call[1] + 20 : null}[a.field]); }
    if (a.route !== undefined && a.stop === undefined) { const vs = net.filter((x) => x.route === a.route);
      return typed(p, {vehicles: vs.length, mean_delay: vs.length ? r(vs.reduce((s, v) => s + v.delay, 0) / vs.length, 1) : null, max_delay: vs.length ? Math.max(...vs.map((v) => v.delay)) : null,
        alerts: busAlerts(ms).filter((x) => x.route === a.route).length, canceled_trips: a.route === "R35" ? 1 : 0}[a.field]); }
    if (a.stop !== undefined) { const now_s = ms / 1000, arr = net.filter((v) => !a.route || v.route === a.route).flatMap((v) => v.calls.filter((x) => x[0] === a.stop).map((x) => [x[1], v])).sort((x, y) => x[0] - y[0]);
      if (!arr.length) return a.field === "arrivals_next_hour" ? typed(p, 0) : {v: null, q: 64, f: ["NO_ARRIVAL"]};
      return typed(p, {next_arrival: Math.max(0, Math.round(arr[0][0] - now_s)), next_route: arr[0][1].route, next_trip: arr[0][1].trip, arrivals_next_hour: arr.filter((x) => x[0] - now_s <= 3600).length}[a.field]); }
    return {v: null, q: 4, f: ["ADDR_INVALID"]};
  }
  async function trTest(cfg) {
    const c = cfg.connection || {}, ms = now(), pts = cfg.points || [];
    const found = (dev) => { const mine = pts.filter((p) => trDevOf(cfg, p) === dev); return mine.length ? `${mine.filter((p) => trValue(cfg, p, ms).q !== 4).length} of ${mine.length}` : undefined; };
    if (cfg.type === "surveillance") {
      await sleep(Math.min(2000, (c.test_listen_s || 5) * 1000));
      const acc = trAccess(cfg), sky = airSky(ms);
      if (acc.error) return {devices: [{id: "receiver", ok: false, latency_ms: 2000, error: acc.error}]};
      return {devices: [{id: "receiver", ok: true, latency_ms: r(rnd(1, 4), 1), info: c.input === "asterix" ? {records: 3 * sky.length * 2, aircraft: sky.length, sources: "SAC 25 SIC 10 (CAT048), SDPS (CAT062), CAT021 ground station", points_found: found("receiver")}
        : {messages: 120 + Math.floor(rnd(0, 20)), aircraft: sky.length, with_position: sky.length, crc_errors: 0, format: c.input || "beast", points_found: found("receiver")}}]};
    }
    await sleep(rnd(300, 800));
    return {devices: (c.feeds || []).map((f) => { const acc = trFeed(cfg, f);
      if (acc.error) return {id: f.id, ok: false, latency_ms: r(rnd(5, 40), 1), error: acc.error};
      if (cfg.type === "datex2") { const sit = tmcSituations(ms);
        return {id: f.id, ok: true, latency_ms: r(rnd(30, 90), 1), info: {publication: TMC_PUB[acc.kind], datex: acc.version, creator: "eg OPCARE-TMC", http: "200 OK",
          ...(acc.kind === "measured" ? {sites: TMC_SITES.length, values: 10, errors: 1} : acc.kind === "traveltimes" ? {sites: TMC_ROUTES.length, values: 2, errors: 0}
            : acc.kind === "situations" ? {situations: sit.length, active_records: sit.length} : acc.kind === "vms" ? {signs: 1} : {measurement_sites: TMC_SITES.length}), points_found: found(f.id)}}; }
      const net = busNet(ms), what = acc.what;
      return {id: f.id, ok: true, latency_ms: r(rnd(40, 120), 1), info: {format: acc.fmt === "gtfs-rt" ? "GTFS Realtime" : `SIRI ${what.toUpperCase()}`, vehicles: ["all", "vehicles", "vm"].includes(what) ? net.length : 0,
        trips: ["all", "trips", "et", "sm"].includes(what) ? net.length : 0, alerts: ["all", "alerts", "sx"].includes(what) ? busAlerts(ms).length : 0, age_s: 5, points_found: found(f.id)}}; })};
  }
  function trBrowse(cfg, args) {
    const c = cfg.connection || {}, path = String(args.path || ""), ms = now();
    if (cfg.type === "surveillance") {
      const acc = trAccess(cfg);
      if (acc.error) return {error: acc.error};
      const sky = airSky(ms), asx = c.input === "asterix";
      if (!path) return {note: "Aircraft come and go: follow one by its address (stays the same) or its callsign (changes per flight).", items: [
        ...["aircraft", "positions", "messages", "messages_per_s", "max_range_km", "emergencies"].map((k) => ({path: `#summary-${k}`, name: `Receiver: ${k.replace(/_/g, " ")}`, kind: "variable", has_children: false,
          data_type: k === "messages_per_s" || k === "max_range_km" ? "float" : "int", address: {summary: k}, info: {sample: String(trValue(cfg, {address: {summary: k}, data_type: "float"}, ms).v)}})),
        ...sky.map((s, i) => ({path: asx ? `track:25/100/${4001 + i}` : `aircraft:${s.icao}`,
        name: `${s.callsign} · ${asx ? `25/100/${4001 + i}` : s.icao} · ${s.altitude} ft${s.squawk === "7700" ? " · 7700" : ""}`, kind: "folder", has_children: true,
        info: {icao: s.icao, callsign: s.callsign, squawk: s.squawk, altitude: s.altitude, lat: s.lat, lon: s.lon, ...(asx ? {track: `25/100/${4001 + i}`} : {})}}))]};
      const [kind, id] = path.split(":"), s = kind === "track" ? sky[Number(id.split("/").pop()) - 4001] : sky.find((x) => x.icao === id);
      if (!s) return {error: {code: "POINT_NOT_FOUND", message: `${id} is not in view`}};
      return {items: ["altitude", "lat", "lon", "ground_speed", "track", "vertical_rate", "squawk", "emergency", "callsign", ...(c.receiver ? ["distance"] : [])].map((fd) => ({
        path: `${path}/${fd}`, name: fd.replace(/_/g, " "), kind: "variable", has_children: false, data_type: ["squawk", "emergency", "callsign"].includes(fd) ? "string" : "float",
        address: {[kind === "track" ? "track" : "aircraft"]: id, field: fd}, info: {...({altitude: {unit: "ft"}, ground_speed: {unit: "kt"}, track: {unit: "°"}, vertical_rate: {unit: "ft/min"}, distance: {unit: "km"}}[fd] || {}),
          sample: fd === "distance" ? r(geoKm([c.receiver.lat, c.receiver.lon], [s.lat, s.lon]), 1) : s[fd]}}))};
    }
    const fs = c.feeds || [];
    if (!path) return {items: fs.map((f) => { const acc = trFeed(cfg, f);
      return {path: f.id, name: `${f.id}${acc.error ? ` — ${acc.error.message}` : cfg.type === "datex2" ? ` · ${TMC_PUB[acc.kind]} (DATEX II ${acc.version})` : ` · ${acc.fmt === "gtfs-rt" ? "GTFS Realtime" : "SIRI " + acc.what.toUpperCase()}`}`,
        kind: "folder", has_children: !acc.error}; })};
    const [fid, ...rest] = path.split("/"), f = fs.find((x) => x.id === fid), acc = f ? trFeed(cfg, f) : {error: {code: "ADDR_INVALID", message: `unknown feed '${fid}'`}};
    if (acc.error) return {error: acc.error};
    const v = (pth, name, address, dt, unit, sample) => ({path: `${fid}/${pth}`, name, kind: "variable", has_children: false, data_type: dt, address: {feed: fid, ...address}, info: {...(unit ? {unit} : {}), sample}});
    if (cfg.type === "datex2") {
      if (acc.kind === "measured") {
        if (!rest.length) return {items: TMC_SITES.map(([sid, n, lanes]) => ({path: `${fid}/${sid}`, name: `${sid} · ${fs.some((x) => trFeed(cfg, x).kind === "sites") ? n : "(add the site table feed for names)"}`, kind: "folder", has_children: true, info: {lanes}}))};
        const sid = rest[0], si = TMC_SITES.findIndex((x) => x[0] === sid), lanes = TMC_SITES[si][2], U = {flow: "veh/h", speed: "km/h", occupancy: "%"};
        return {items: [...["flow", "speed", "occupancy"].map((q) => v(`${sid}#${q}`, `${q} · all ${lanes} index(es) (${q === "flow" ? "sum" : "mean"})`, {site: sid, quantity: q}, "float", U[q], trValue(cfg, {address: {feed: fid, site: sid, quantity: q}, data_type: "float"}, ms).v)),
          ...Array.from({length: lanes}, (_, l) => ["flow", "speed", "occupancy"].map((q, k) => { const idx = l * 3 + k + 1, x = trValue(cfg, {address: {feed: fid, site: sid, index: idx, quantity: q}, data_type: "float"}, ms);
            return v(`${sid}#${q}.${idx}`, `${q} · index ${idx} · lane${l + 1} · ${["trafficFlow", "trafficSpeed", "trafficConcentration"][k]} · anyVehicle`, {site: sid, quantity: q, index: idx}, "float", U[q], x.q ? x.v : "data error"); })).flat()]};
      }
      if (acc.kind === "traveltimes") return {items: TMC_ROUTES.map(([rid, n]) => v(rid, `${rid} · ${n}`, {site: rid, quantity: "travel_time"}, "float", "s", trValue(cfg, {address: {site: rid}, data_type: "float"}, ms).v))};
      if (acc.kind === "situations") return {items: [v("active", "Active situation records", {situation: "active"}, "int", null, tmcSituations(ms).length), v("max", "Highest severity (0-4)", {situation: "max_severity"}, "int", null, Math.max(...tmcSituations(ms).map((x) => x[2]))),
        ...["Accident", "MaintenanceWorks", "AbnormalTraffic"].map((rt) => v(`active-${rt}`, `Active ${rt} records`, {situation: "active", record_type: rt}, "int", null, tmcSituations(ms).filter((x) => x[1] === rt).length))]};
      if (acc.kind === "vms") return {items: [v("VMS-RR-N-01/text", "VMS-RR-N-01 text", {vms_unit: "VMS-RR-N-01", field: "text"}, "string", null, trValue(cfg, {address: {vms_unit: "VMS-RR-N-01", field: "text"}, data_type: "string"}, ms).v),
        v("VMS-RR-N-01/working", "VMS-RR-N-01 working", {vms_unit: "VMS-RR-N-01", field: "working"}, "bool", null, true)]};
      return {items: TMC_SITES.map(([sid, n, lanes]) => ({path: `${fid}/${sid}`, name: `${sid} · ${n} · ${lanes} lanes`, kind: "object", has_children: false}))};
    }
    const net = busNet(ms), what = acc.what;
    if (!rest.length) return {items: [
      ...(["all", "vehicles", "vm", "trips", "et"].includes(what) ? [{path: `${fid}/routes`, name: "Routes (3)", kind: "folder", has_children: true}] : []),
      ...(["all", "vehicles", "vm"].includes(what) ? [{path: `${fid}/vehicles`, name: `Vehicles (${net.length})`, kind: "folder", has_children: true}] : []),
      ...(["all", "trips", "et", "sm"].includes(what) ? [{path: `${fid}/stops`, name: "Stops", kind: "folder", has_children: true}] : []),
      v("alerts", "Active service alerts", {alerts: "active"}, "int", null, busAlerts(ms).length), v("vehicles-n", "Vehicles in the feed", {summary: "vehicles"}, "int", null, net.length)]};
    const sec = rest[0];
    if (sec === "routes" && !rest[1]) return {items: Object.entries(BUS_ROUTES).map(([rid, [n]]) => ({path: `${fid}/routes/${rid}`, name: rid, kind: "folder", has_children: true, info: {name: n}}))};
    if (sec === "routes") return {items: Object.entries(BUS_ROUTES).filter(([rid]) => rid === rest[1]).flatMap(([rid, [n]]) => ["vehicles", "mean_delay", "max_delay", "alerts", "canceled_trips"].map((fd) =>
      v(`routes/${rid}#${fd}`, fd.replace(/_/g, " "), {route: rid, field: fd}, fd.endsWith("delay") ? "float" : "int", fd.endsWith("delay") ? "s" : null, trValue(cfg, {address: {feed: fid, route: rid, field: fd}, data_type: "float"}, ms).v)))};
    if (sec === "vehicles") return {items: net.flatMap((b) => [["delay", "s"], ["status"], ["stop"], ["speed", "m/s"], ["lat"], ["lon"], ["occupancy"]].map(([fd, u]) =>
      v(`vehicles/${b.id}/${fd}`, `${b.id} (route ${b.route}) · ${fd}`, {vehicle: b.id, field: fd}, ["status", "stop", "occupancy"].includes(fd) ? "string" : "float", u, b[fd])))};
    if (sec === "stops") return {items: Object.values(BUS_ROUTES).flatMap(([, stops]) => stops).filter(([sid]) => what !== "sm" || sid === f.siri_request?.stop).flatMap(([sid, n]) => [["next_arrival", "s"], ["next_route"], ["arrivals_next_hour"]].map(([fd, u]) =>
      v(`stops/${sid}/${fd}`, `${n} (${sid}) · ${fd.replace(/_/g, " ")}`, {stop: sid, field: fd}, fd === "next_route" ? "string" : "int", u, trValue(cfg, {address: {feed: fid, stop: sid, field: fd}, data_type: fd === "next_route" ? "string" : "int"}, ms).v)))};
    return {error: {code: "ADDR_INVALID", message: `unknown path '${path}'`}};
  }
  function validateTr(cfg, e) {
    const c = cfg.connection || {};
    if (cfg.type === "surveillance") {
      if (c.input !== "asterix" && !c.host) e.push("connection: 'host' is a required property (the receiver)");
      (cfg.points || []).forEach((p, i) => { const a = p.address || {}, keys = ["aircraft", "callsign", "track", "summary"].filter((k) => a[k] !== undefined);
        if (keys.length !== 1) e.push(`points/${i}/address: give one of aircraft, callsign, track or summary`);
        else if (keys[0] !== "summary" && !a.field) e.push(`points/${i}/address: 'field' is a required property`);
        else if (a.aircraft !== undefined && !/^[0-9A-Fa-f]{6}$/.test(a.aircraft)) e.push(`points/${i}/address/aircraft: '${a.aircraft}' is not a 24-bit address (6 hex digits)`); });
      return;
    }
    const fs = c.feeds || [], ids = new Set(fs.map((f) => f.id));
    if (!fs.length) e.push("connection/feeds: at least one feed is required");
    fs.forEach((f, i) => { if (!/^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(f.url || "")) e.push(`connection/feeds/${i}/url: '${f.url || ""}' is not an http(s) URL`);
      if (f.siri_request?.type === "sm" && !f.siri_request.stop) e.push(`connection/feeds/${i}/siri_request: a StopMonitoring request needs 'stop'`); });
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (a.feed && !ids.has(a.feed)) e.push(`points/${i}/address/feed: no feed '${a.feed}'`);
      if (cfg.type === "datex2") { const n = [a.site !== undefined, a.situation !== undefined, a.vms_unit !== undefined].filter(Boolean).length;
        if (n !== 1) e.push(`points/${i}/address: give one of site, situation or vms_unit`);
        if (a.site !== undefined && a.quantity === undefined && a.index === undefined) e.push(`points/${i}/address: a site needs 'quantity' or 'index'`); }
      else { const n = ["vehicle", "trip", "route", "stop", "alerts", "summary"].filter((k) => a[k] !== undefined && !(k === "route" && (a.stop !== undefined || a.alerts)) && !(k === "stop" && a.trip !== undefined)).length;
        if (n !== 1) e.push(`points/${i}/address: give one of vehicle, trip, route, stop, alerts or summary`); } });
  }

  // ------------------------------------------------------------------ data centres & telecom: row C server BMCs (Redfish), a storage head (IPMI), the row B
  // exporter (Prometheus: node, UPS, cooling, PDU) and edge router 07 (NETCONF), as tools/simulators/redfish_bmc.py, ipmi_bmc.py, metrics_exporter.py and netconf_device.py
  const DC_TYPES = ["redfish", "ipmi", "prometheus", "netconf"];
  const DCSIM = {bmcs: {"https://10.40.7.11": "legacy", "https://10.40.7.12": "sensors"}, rf: ["root", "calvin"], ipmi: {host: "10.40.9.21", port: 623, user: "admin", password: "Ipmi@2026"},
    prom: "http://10.40.8.7:9100/metrics", nc: {host: "10.40.1.7", port: 830, user: "netconf", password: "Netconf@2026", fp: "SHA256:Op7c4reSimuLatedEdgeR0uter07HostKeyFingerpr"}};
  const dct = (ms) => (ms - t0) / 1000;
  function rfSensors(style, ms) {
    const t = dct(ms), fail = t % 900 > 300 && style === "legacy";
    const temps = [["CPU1 Temp", "CPU1Temp", r(52 + 6 * Math.sin(t / 30), 1), 95], ["CPU2 Temp", "CPU2Temp", r(49 + 5 * Math.sin(t / 33), 1), 95],
      ["System Board Inlet Temp", "InletTemp", r(23.5 + 0.8 * Math.sin(t / 90), 1), 42], ["System Board Exhaust Temp", "ExhaustTemp", r(38 + 2 * Math.sin(t / 40), 1), 75]];
    const fans = [0, 1, 2, 3].map((i) => [`Fan ${i + 1}`, `Fan${i + 1}`, i === 2 && fail ? 1800 : 7440 + Math.round(150 * Math.sin(t / 5 + i)), i === 2 && fail ? "Warning" : "OK"]);
    const out = [...temps.map(([n, id, v, c]) => ({name: style === "legacy" ? n : id, label: n, id, v, unit: "°C", health: "OK", crit: c, type: "Temperature"})),
      ...fans.map(([n, id, v, hh]) => ({name: style === "legacy" ? n : id, label: n, id, v, unit: "rpm", health: hh, type: "Fan"}))];
    if (style === "legacy") out.push({name: "PS1 Status", id: "0", v: r(212 + 15 * Math.sin(t / 20), 1), unit: "W", health: "OK", type: "Power"}, {name: "PS1 Voltage 12V", id: "0", v: r(12.08 + 0.03 * Math.sin(t / 9), 2), unit: "V", health: "OK", type: "Voltage"});
    else out.push({name: "TotalPower", label: "Total Power", id: "TotalPower", v: Math.round(420 + 30 * Math.sin(t / 20)), unit: "W", health: "OK", type: "Power"});
    return {sensors: out, fail, power: Math.round(420 + 30 * Math.sin(t / 20))};
  }
  function ipmiSensors(ms) {
    const t = dct(ms), fail = t % 900 > 420;
    return [["CPU1 Temp", "°C", Math.trunc(52 + 6 * Math.sin(t / 30)), {upper_non_critical: 85, upper_critical: 95, upper_non_recoverable: 100}],
      ["Inlet Temp", "°C", Math.trunc(23 + Math.sin(t / 90)), {upper_non_critical: 38, upper_critical: 42}],
      ["Fan1", "RPM", (124 + Math.trunc(3 * Math.sin(t / 5))) * 60, {lower_non_critical: 2400, lower_critical: 1500}],
      ["Fan2", "RPM", (122 + Math.trunc(3 * Math.sin(t / 5 + 1))) * 60, {lower_non_critical: 2400, lower_critical: 1500}],
      ["Fan3", "RPM", fail ? 1200 : (120 + Math.trunc(3 * Math.sin(t / 5 + 2))) * 60, {lower_non_critical: 2400, lower_critical: 1500}, fail ? "lower_critical" : "ok"],
      ["PSU1 Power", "W", Math.trunc(53 + 4 * Math.sin(t / 20)) * 4, {upper_non_critical: 760, upper_critical: 800}],
      ["12V", "V", r(Math.trunc(201 + Math.sin(t / 9)) * 0.06, 2), {lower_critical: 11.1, lower_non_critical: 11.4, upper_non_critical: 12.6, upper_critical: 12.9}],
      ["Intrusion", null, 0, null], ["PS1 Status", null, 1, null]].map(([name, unit, v, th, state]) => ({name, unit, v, th, state: th ? state || "ok" : null}));
  }
  function promSeries(ms) {
    const t = dct(ms), s = [];
    const add = (fam, type, name, labels, v, help) => s.push({fam, type, name, labels, v, help});
    for (const c of [0, 1]) for (const [m, b] of [["idle", 0.7], ["user", 0.2], ["system", 0.08], ["iowait", 0.02]]) add("node_cpu_seconds", "counter", "node_cpu_seconds_total", {cpu: String(c), mode: m}, r(b * (t + 5000) * (1 + 0.1 * c), 2), "Seconds the CPUs spent in each mode.");
    add("node_load1", "gauge", "node_load1", {}, r(1.8 + 0.6 * Math.sin(t / 20), 2), "1m load average.");
    add("node_memory_available_bytes", "gauge", "node_memory_available_bytes", {}, Math.round(41231686041 + 2e9 * Math.sin(t / 60)), "Available memory in bytes.");
    add("ups_battery_charge_percent", "gauge", "ups_battery_charge_percent", {ups: "ups-a"}, 100, "Battery charge.");
    add("ups_load_percent", "gauge", "ups_load_percent", {ups: "ups-a"}, r(41 + 3 * Math.sin(t / 30), 1), "Output load.");
    add("ups_battery_runtime_seconds", "gauge", "ups_battery_runtime_seconds", {ups: "ups-a"}, 1860, "Estimated runtime on battery.");
    for (const [u, a, b] of [["crah-1", 18.5, 27], ["crah-2", 18.9, 28.1]]) { add("crah_supply_air_temperature_celsius", "gauge", "crah_supply_air_temperature_celsius", {unit: u, row: "B"}, r(a + 0.4 * Math.sin(t / 40), 2), "Supply air temperature.");
      add("crah_return_air_temperature_celsius", "gauge", "crah_return_air_temperature_celsius", {unit: u, row: "B"}, r(b + 0.8 * Math.sin(t / 45), 2), "Return air temperature."); }
    for (let o = 1; o <= 8; o++) add("pdu_outlet_power_watts", "gauge", "pdu_outlet_power_watts", {pdu: "pdu-b07-a", outlet: String(o)}, r(120 + 35 * o + 10 * Math.sin(t / 25 + o), 1), "Active power per outlet.");
    add("pdu_energy_kilowatthours", "counter", "pdu_energy_kilowatthours_total", {pdu: "pdu-b07-a"}, r(18234.5 + 0.0018 * t, 3), "Energy delivered by the PDU.");
    return s;
  }
  function ncTree(ms) {
    const t = dct(ms), flap = t % 240 > 236;
    const ifs = [["ge-0/0/0", "Uplink to core-1", 180e6], ["ge-0/0/1", "Uplink to core-2", 95e6], ["ge-0/0/2", "Customer A", 12e6], ["ge-0/0/3", "Customer B (spare)", 0]];
    return {"ietf-interfaces": {interfaces: {interface: ifs.map(([name, d, rate], i) => ({name, description: d, enabled: i === 3 ? "false" : "true", "admin-status": i === 3 ? "down" : "up",
        "oper-status": i === 3 || (i === 2 && flap) ? "down" : "up", "if-index": String(500 + i), speed: String(i < 2 ? 1e10 : 1e9),
        statistics: {"in-octets": String(Math.round(1e12 * (i + 1) + rate * t)), "out-octets": String(Math.round(7e11 * (i + 1) + rate * 0.6 * t)), "in-errors": String(i === 2 ? Math.trunc(t / 600) : 0)}}))}},
      "ietf-system": {system: {hostname: "edge-rtr-07", location: "Cairo DC1, row C, rack 07"}, "system-state": {platform: {"os-name": "OpcareOS", "os-release": "24.4R1"}, clock: {"current-datetime": iso(ms)}}},
      "opcare-optics": {optics: {transceiver: [0, 1, 2].map((i) => ({port: `ge-0/0/${i}`, "rx-power-dbm": (-3.1 - 0.7 * i + 0.1 * Math.sin(t / 30 + i)).toFixed(2), "tx-power-dbm": (-1.9 - 0.2 * i).toFixed(2), "temperature-celsius": (38.5 + 2 * i).toFixed(1)}))}}};
  }
  function ncSelect(ms, path) {
    const m = String(path || "").match(/^\/([A-Za-z_][\w.-]*):(.*)$/);
    if (!m) return {error: "ADDR_INVALID"};
    const tree = ncTree(ms)[m[1]];
    if (!tree) return {error: "UNKNOWN_MODULE"};
    let cur = [tree];
    for (const step of m[2].split(/\/(?![^[]*\])/)) {
      const sm = step.replace(/^[\w.-]+:/, "").match(/^([\w.-]+)((?:\[[^\]]+\])*)$/);
      if (!sm) return {error: "ADDR_INVALID"};
      const preds = [...sm[2].matchAll(/\[\s*([\w.-]+)\s*=\s*['"]([^'"]*)['"]\s*\]/g)].map((x) => [x[1], x[2]]);
      cur = cur.flatMap((n) => { const v = n?.[sm[1]]; return v === undefined ? [] : Array.isArray(v) ? v : [v]; }).filter((n) => preds.every(([k, val]) => n && n[k] === val));
      if (!cur.length) return {nodes: []};
    }
    return {nodes: cur};
  }
  function dcAccess(cfg, d) {
    const c = cfg.connection || {}, t = cfg.type;
    if (t === "prometheus") {
      const tg = d ? (c.targets || []).find((x) => x.id === d.id) : (c.targets || [])[0];
      if (!tg) return {error: {code: "CFG_INVALID", message: "no targets"}};
      if (String(tg.url).replace(/\/$/, "") !== DCSIM.prom) return {error: {code: "CONN_REFUSED", message: `${tg.url}: connection refused (in this demo the row B exporter is ${DCSIM.prom})`}};
      return {};
    }
    const dev = d ? (c.devices || []).find((x) => x.id === d.id) : (c.devices || [])[0];
    if (!dev) return {error: {code: "CFG_INVALID", message: "no devices"}};
    const pw = secrets.get(dev.password_ref || c.password_ref), user = dev.username || c.username;
    if (t === "redfish") {
      const style = DCSIM.bmcs[String(dev.url).replace(/\/$/, "")];
      if (!style) return {error: {code: "CONN_REFUSED", message: `${dev.url}: connection refused (in this demo the BMCs are https://10.40.7.11 and https://10.40.7.12)`}};
      if (!c.tls?.insecure_skip_verify && !c.tls?.ca_cert_ref) return {error: {code: "TLS_FAILED", message: `${dev.url}: certificate verify failed: self-signed certificate (tick "accept the BMCs' self-signed certificates")`}};
      if (user !== DCSIM.rf[0] || pw !== DCSIM.rf[1]) return {error: {code: "AUTH_FAILED", message: `${dev.id}: session login refused (HTTP 401) — in this demo: root / calvin`}};
      return {style};
    }
    if (t === "ipmi") {
      if (dev.host !== DCSIM.ipmi.host || Number(dev.port ?? 623) !== 623) return {error: {code: "CONN_TIMEOUT", message: `no answer from ${dev.host}:${dev.port ?? 623} (UDP) — in this demo the storage head's BMC is ${DCSIM.ipmi.host}`}};
      if (user !== DCSIM.ipmi.user) return {error: {code: "AUTH_FAILED", message: "RAKP 2: status 0x0d (unknown user name or not allowed)"}};
      if (pw !== DCSIM.ipmi.password) return {error: {code: "AUTH_FAILED", message: "RAKP 2: wrong password (key exchange authentication code mismatch)"}};
      return {};
    }
    if (dev.host !== DCSIM.nc.host || Number(dev.port ?? 830) !== 830) return {error: {code: "CONN_REFUSED", message: `${dev.host}:${dev.port ?? 830} refused the connection (in this demo the router is ${DCSIM.nc.host}:830)`}};
    if (dev.host_key_fingerprint && dev.host_key_fingerprint !== DCSIM.nc.fp) return {error: {code: "TLS_FAILED", message: `SSH host key ${DCSIM.nc.fp} does not match the pinned ${dev.host_key_fingerprint}`}};
    if (user !== DCSIM.nc.user || pw !== DCSIM.nc.password) return {error: {code: "AUTH_FAILED", message: `${dev.id}: SSH login refused for ${user || "?"} (in this demo: netconf / Netconf@2026)`}};
    return {};
  }
  const dcDevices = (cfg) => (cfg.connection[cfg.type === "prometheus" ? "targets" : "devices"] || []).map((d) => ({id: d.id}));
  const dcDevOf = (cfg, p) => cfg.type === "prometheus" ? p.address?.target || (cfg.connection.targets || [])[0]?.id : p.address?.device;
  const HEALTH_N = {OK: 0, Warning: 1, Critical: 2};
  function dcValue(cfg, p, ms) {
    const a = p.address || {}, t = cfg.type, dev = {id: dcDevOf(cfg, p)}, acc = dcAccess(cfg, dev);
    if (acc.error) return {v: null, q: 24};
    const typedH = (x) => p.data_type === "string" ? {v: String(x), q: 192} : p.data_type === "bool" ? {v: x === "OK", q: 192} : {v: HEALTH_N[x] ?? x, q: 192};
    if (t === "redfish") {
      const rf = rfSensors(acc.style, ms);
      if (a.summary) { const m = {system_health: "OK", rollup_health: rf.fail ? "Warning" : "OK", chassis_health: rf.fail ? "Warning" : "OK", power_state: "On", power_watts: rf.power, power_capacity_watts: acc.style === "legacy" ? 1100 : null,
        model: "OPC R740 (simulated)", serial: acc.style === "legacy" ? "OPC7R4007" : "OPC7R4008", bios_version: "2.19.1", firmware_version: "7.10.30.00", manager_health: "OK", log_entries: rf.fail ? 3 : 2}[a.summary];
        if (m === null || m === undefined) return {v: null, q: 0, f: ["NOT_REPORTED"]};
        return /health/.test(a.summary) ? typedH(m) : typed(p, m); }
      if (a.resource) return a.pointer === "/BiosVersion" ? typed(p, "2.19.1") : a.pointer === "/PowerState" ? typed(p, "On") : {v: null, q: 4, f: ["POINTER_NOT_FOUND"]};
      const s = rf.sensors.find((x) => [x.name, x.id, x.label].filter(Boolean).map((y) => y.toLowerCase()).includes(String(a.sensor).toLowerCase()));
      if (!s) return {v: null, q: 4, f: ["SENSOR_NOT_FOUND"]};
      const f = a.field || "reading";
      if (f === "health") return typedH(s.health);
      if (f === "state") return typed(p, "Enabled");
      if (f !== "reading") return s.crit && f === "upper_critical" ? typed(p, s.crit) : {v: null, q: 4, f: ["NOT_REPORTED"]};
      const out = typed(p, s.v);
      return s.health === "OK" ? out : {...out, q: 64, f: [`HEALTH_${s.health.toUpperCase()}`]};
    }
    if (t === "ipmi") {
      if (a.chassis) return a.chassis === "restore_policy" ? typed(p, p.data_type === "string" ? "always-on" : 2) : typed(p, a.chassis === "power_on");
      if (a.summary) return typed(p, {power_watts: Math.round(212 + 15 * Math.sin(dct(ms) / 20)), sel_entries: dct(ms) % 900 > 420 ? 2 : 1, sel_free_bytes: 8176, sdr_records: 9, firmware: "2.47", manufacturer_id: 0, product_id: 4660}[a.summary]);
      const all = ipmiSensors(ms), s = a.sensor !== undefined ? all.find((x) => x.name.toLowerCase() === String(a.sensor).toLowerCase()) : all[{1: 0, 2: 1, 48: 2, 49: 3, 50: 4, 64: 5, 65: 6, 80: 7, 81: 8}[a.sensor_number]];
      if (!s) return {v: null, q: 4, f: ["SENSOR_NOT_FOUND"]};
      const f = a.field || "reading";
      if (f === "state") return typed(p, p.data_type === "string" ? s.state || "ok" : s.state === "ok" || !s.state ? 0 : 2);
      if (f === "status") return typed(p, s.state === "ok" || !s.state ? 0 : 2);
      const out = typed(p, s.v);
      return s.state && s.state !== "ok" ? {...out, q: 64, f: [s.state.toUpperCase()]} : out;
    }
    if (t === "prometheus") {
      const series = promSeries(ms);
      if (a.summary) return typed(p, {up: 1, series: series.length, families: new Set(series.map((x) => x.fam)).size, bytes: 4821, scrape_duration_s: 0.004, age_s: 1}[a.summary]);
      const match = series.filter((x) => (x.name === a.metric || (x.fam === a.metric && x.type === "counter")) && Object.entries(a.labels || {}).every(([k, v]) => x.labels[k] === v));
      if (!match.length) return {v: null, q: 4, f: ["SERIES_NOT_FOUND"]};
      if (match.length > 1 && !a.aggregate) return {v: null, q: 4, f: [`AMBIGUOUS_${match.length}_SERIES`]};
      const vals = match.map((x) => x.v), agg = a.aggregate || "first";
      let x = agg === "count" ? vals.length : agg === "sum" ? vals.reduce((s, y) => s + y, 0) : agg === "mean" ? vals.reduce((s, y) => s + y, 0) / vals.length : agg === "min" ? Math.min(...vals) : agg === "max" ? Math.max(...vals) : vals[0];
      if (a.rate) x = r(match.reduce((s, y) => s + ({idle: 0.7, user: 0.2, system: 0.08, iowait: 0.02}[y.labels.mode] || 0) * (1 + 0.1 * Number(y.labels.cpu || 0)), 0) || 0.5, 4);
      return typed(p, r(x, 4));
    }
    const sel_ = ncSelect(ms, a.path);
    if (sel_.error) return {v: null, q: 4, f: [sel_.error]};
    if (!sel_.nodes.length) return {v: null, q: 4, f: ["NODE_NOT_FOUND"]};
    if (a.aggregate === "count") return typed(p, sel_.nodes.length);
    if (sel_.nodes.some((n) => typeof n === "object")) return {v: null, q: 4, f: ["NOT_A_LEAF"]};
    if (sel_.nodes.length > 1 && !a.aggregate) return {v: null, q: 4, f: [`AMBIGUOUS_${sel_.nodes.length}_NODES`]};
    if (a.rate) { const m = String(a.path).match(/interface\[name='ge-0\/0\/(\d)'\]\/statistics\/(in|out)-octets/); return typed(p, m ? [180e6, 95e6, 12e6, 0][m[1]] * (m[2] === "out" ? 0.6 : 1) : 0); }
    const nums = sel_.nodes.map(Number);
    const x = !a.aggregate || a.aggregate === "first" ? sel_.nodes[0] : {sum: nums.reduce((s, y) => s + y, 0), mean: nums.reduce((s, y) => s + y, 0) / nums.length, min: Math.min(...nums), max: Math.max(...nums)}[a.aggregate];
    if (p.data_type === "bool") return {v: ["true", "up", "enabled"].includes(String(x)), q: 192};
    return typed(p, x);
  }
  async function dcTest(cfg) {
    const t = cfg.type, ms = now(), pts = cfg.points || [];
    await sleep(t === "ipmi" ? rnd(300, 600) : rnd(400, 900));
    return {devices: dcDevices(cfg).map((d) => {
      const acc = dcAccess(cfg, d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: acc.error.code === "CONN_TIMEOUT" ? 2000 : r(rnd(3, 40), 1), error: acc.error};
      const mine = pts.filter((p) => dcDevOf(cfg, p) === d.id), pf = mine.length ? {points_found: `${mine.filter((p) => dcValue(cfg, p, ms).q !== 4).length} of ${mine.length}`} : {};
      if (t === "redfish") { const rf = rfSensors(acc.style, ms);
        return {id: d.id, ok: true, latency_ms: r(rnd(60, 160), 1), info: {redfish: "1.17.0", vendor: "Opcare (simulated)", product: "Opcare BMC simulator", systems: 1, chassis: 1,
          sensors: rf.sensors.length, model: "OPC R740 (simulated)", serial: acc.style === "legacy" ? "OPC7R4007" : "OPC7R4008", power_state: "On", health: rf.fail ? "Warning" : "OK", auth: cfg.connection.auth || "session", logs: 1, ...pf}}; }
      if (t === "ipmi") return {id: d.id, ok: true, latency_ms: r(rnd(8, 30), 1), info: {ipmi: "2.0", firmware: "2.47", manufacturer_id: 0, product_id: 4660, cipher_suite: cfg.connection.cipher_suite || 17,
        privilege: cfg.connection.privilege || "user", sdr_records: 9, sensors: 9, power: "on", sel_entries: dct(ms) % 900 > 420 ? 2 : 1, ...pf}};
      if (t === "prometheus") return {id: d.id, ok: true, latency_ms: r(rnd(5, 25), 1), info: {format: "OpenMetrics 1.0", families: new Set(promSeries(ms).map((x) => x.fam)).size, series: promSeries(ms).length, size_kb: 4.7, types: "gauge, counter", ...pf}};
      return {id: d.id, ok: true, latency_ms: r(rnd(80, 200), 1), info: {session_id: 1 + Math.floor(rnd(1, 90)), netconf: "1.1", modules: 5, notifications: true, host_key: DCSIM.nc.fp, capabilities: 9, ...pf}};
    })};
  }
  function dcBrowse(cfg, args) {
    const t = cfg.type, path = String(args.path || ""), ms = now(), c = cfg.connection;
    if (!path) return {items: dcDevices(cfg).map((d) => ({path: d.id, name: d.id, kind: "folder", has_children: true}))};
    const did = path.split(/[/|]/)[0], acc = dcAccess(cfg, {id: did});
    if (acc.error) return {error: acc.error};
    const v = (pth, name, address, dt, info) => ({path: pth, name, kind: "variable", has_children: false, data_type: dt, address, info});
    if (t === "redfish") {
      const rf = rfSensors(acc.style, ms);
      if (path === did) return {items: [...[["system_health", "System health"], ["rollup_health", "Health (rollup)"], ["power_state", "Power state"], ["model", "Model"], ["serial", "Serial number"], ["bios_version", "BIOS version"], ["firmware_version", "BMC firmware"]]
          .map(([k, n]) => v(`${did}#${k}`, n, {device: did, summary: k}, "string", {sample: dcValue(cfg, {address: {device: did, summary: k}, data_type: "string"}, ms).v})),
        {path: `${did}/System.Embedded.1`, name: "Chassis System.Embedded.1 · Computer System Chassis", kind: "folder", has_children: true, info: {type: "RackMount", health: rf.fail ? "Warning" : "OK"}}]};
      return {items: rf.sensors.flatMap((s) => [v(`${path}#${s.id}`, `${s.name} (${s.unit})`, {device: did, sensor: s.name}, "float", {sample: s.v, health: s.health, unit: s.unit, from: acc.style === "legacy" ? (s.type === "Power" || s.type === "Voltage" ? "Power" : "Thermal") : "Sensors"}),
        v(`${path}#${s.id}:health`, `${s.name} health`, {device: did, sensor: s.name, field: "health"}, "string", {sample: s.health})])};
    }
    if (t === "ipmi") return {items: [...ipmiSensors(ms).flatMap((s, i) => [v(`${did}/${i + 1}`, s.unit ? `${s.name} (${s.unit})` : s.name, {device: did, sensor: s.name}, s.unit ? "float" : "int",
        {sample: s.v, ...(s.unit ? {unit: s.unit} : {}), ...(s.th || {})}), ...(s.th ? [v(`${did}/${i + 1}#state`, `${s.name} state`, {device: did, sensor: s.name, field: "state"}, "string", {sample: s.state})] : [])]),
      ...["power_on", "intrusion", "power_fault", "cooling_fault", "drive_fault"].map((k) => v(`${did}#chassis-${k}`, `Chassis: ${k.replace(/_/g, " ")}`, {device: did, chassis: k}, "bool", {sample: k === "power_on"})),
      v(`${did}#power`, "DCMI power reading (W)", {device: did, summary: "power_watts"}, "float", {sample: Math.round(212 + 15 * Math.sin(dct(ms) / 20)), unit: "W"})]};
    if (t === "prometheus") {
      const series = promSeries(ms), ta = did === (c.targets || [])[0]?.id ? {} : {target: did};
      if (path === did) { const fams = [...new Set(series.map((x) => x.fam))].sort();
        return {items: [...fams.map((f) => { const ss = series.filter((x) => x.fam === f); return {path: `${did}/${f}`, name: `${f} · ${ss[0].type}${ss.length > 1 ? ` · ${ss.length} series` : ""}`, kind: "folder", has_children: true, info: {help: ss[0].help, type: ss[0].type}}; }),
          v(`${did}#summary-up`, "Scrape: up", {...ta, summary: "up"}, "int", {sample: "1"})]}; }
      const fam = path.slice(did.length + 1), lab = (l) => Object.keys(l).length ? "{" + Object.entries(l).map(([k, x]) => `${k}="${x}"`).join(", ") + "}" : "";
      return {items: series.filter((x) => x.fam === fam).flatMap((x, i) => [...(x.type === "counter" ? [v(`${path}#rate${i}`, `rate(${x.name}) ${lab(x.labels)} /s`.replace("  ", " "), {...ta, metric: x.name, ...(Object.keys(x.labels).length ? {labels: x.labels} : {}), rate: true}, "float", {counter: true})] : []),
        v(`${path}#${i}`, `${x.name} ${lab(x.labels)}`.trim(), {...ta, metric: x.name, ...(Object.keys(x.labels).length ? {labels: x.labels} : {})}, "float", {sample: String(x.v), type: x.type})])};
    }
    const sub = path.includes("|") ? path.split("|")[1] : "";
    const tree = ncTree(ms);
    if (!sub) return {items: Object.keys(tree).map((m) => ({path: `${did}|/${m}`, name: m, kind: "folder", has_children: true, info: {top_nodes: Object.keys(tree[m]).join(", ")}})), note: "5 modules advertised; those with data are listed"};
    let node, base;
    if (/^\/[\w.-]+$/.test(sub)) { node = tree[sub.slice(1)]; base = ""; }
    else { const s = ncSelect(ms, sub); if (!s.nodes?.length) return {error: {code: "ADDR_INVALID", message: `${sub} selects nothing`}}; node = s.nodes[0]; base = sub; }
    const mod = sub.match(/^\/([\w.-]+)/)[1], items = [];
    for (const [k, x] of Object.entries(node)) {
      const step = base ? k : `${mod}:${k}`;
      if (Array.isArray(x)) x.forEach((e) => { const key = "name" in e ? "name" : Object.keys(e)[0]; items.push({path: `${did}|${base}/${step}[${key}='${e[key]}']`, name: `${k} ${e[key]}`, kind: "folder", has_children: true}); });
      else if (typeof x === "object") items.push({path: `${did}|${base}/${step}`, name: k, kind: "folder", has_children: true});
      else { const num = /^-?\d+(\.\d+)?$/.test(x), addr = {device: did, path: `${base}/${step}`};
        items.push(v(`${did}|${base}/${step}`, k, addr, num ? "float" : "string", {sample: x}));
        if (num && /octets|pkts|errors/.test(k)) items.push(v(`${did}|${base}/${step}#rate`, `${k} (rate /s)`, {...addr, rate: true}, "float", {counter: true})); }
    }
    return {items};
  }
  function validateDc(cfg, e) {
    const c = cfg.connection || {}, t = cfg.type, key = t === "prometheus" ? "targets" : "devices", ds = c[key] || [], ids = new Set(ds.map((d) => d.id));
    if (!ds.length) e.push(`connection/${key}: at least one is required`);
    if (t !== "prometheus") ds.forEach((d, i) => { if (!((d.username || c.username) && (d.password_ref || c.password_ref || d.private_key_ref || c.private_key_ref))) e.push(`connection/devices/${i}: needs username and password_ref (its own or the connection's)`);
      if (t === "redfish" && !/^https?:\/\/[^\s/?#]+\/?$/.test(d.url || "")) e.push(`connection/devices/${i}/url: '${d.url || ""}' is not a BMC URL (https://host)`);
      if (t !== "redfish" && !d.host) e.push(`connection/devices/${i}: 'host' is a required property`); });
    else ds.forEach((d, i) => { if (!/^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(d.url || "")) e.push(`connection/targets/${i}/url: '${d.url || ""}' is not an http(s) URL`); });
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (t === "prometheus") { if (a.target && !ids.has(a.target)) e.push(`points/${i}/address/target: no target '${a.target}'`);
        if (a.summary === undefined && !/^[a-zA-Z_:][a-zA-Z0-9_:]*$/.test(a.metric || "")) e.push(`points/${i}/address/metric: '${a.metric || ""}' is not a metric name`);
        if (a.rate && a.quantile !== undefined) e.push(`points/${i}/address: rate and quantile cannot be combined`); return; }
      if (!ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if (t === "netconf" && !/^\/[A-Za-z_][A-Za-z0-9_.-]*:[A-Za-z_]\S*$/.test(a.path || "")) e.push(`points/${i}/address/path: '${a.path || ""}' needs a module name on its first node, e.g. /ietf-interfaces:interfaces/…`);
      if (t === "redfish" && [a.sensor, a.summary, a.resource].filter((x) => x !== undefined).length !== 1) e.push(`points/${i}/address: give one of sensor, summary or resource`);
      if (t === "ipmi" && [a.sensor, a.sensor_number, a.chassis, a.summary].filter((x) => x !== undefined).length !== 1) e.push(`points/${i}/address: give one of sensor, sensor_number, chassis or summary`); });
  }

  // ------------------------------------------------------------------ video & imaging: studio A's SRT encoder and the OB van pushing to the edge node, the line 3 machine
  // vision cameras (GigE Vision), the radiology PACS / RIS and its storage receiver (DICOM) and the port's gate camera streams (WebRTC / WHEP), as
  // tools/simulators/srt_source.py, gige_camera.py, dicom_node.py and whep_server.py
  const VI_TYPES = ["srt", "gigevision", "dicom", "webrtc"];
  const VISIM = {srt: {host: "10.20.1.15", port: 9000, pass: "Studio-A-2026", obPort: 9001, obFrom: "196.218.40.7"},
    gige: {"192.168.50.11": {model: "OV-GE1300", serial: "OV21A0042", user: "line3-top", group: "239.192.50.11", w: 1280, h: 1024, fps: 30, fmt: "Mono8"},
      "192.168.50.12": {model: "OV-GE500C", serial: "OV21A0057", user: "line3-side", group: "239.192.50.12", w: 2448, h: 2048, fps: 12, fmt: "BayerRG8"}},
    pacs: {host: "10.30.0.20", port: 104, ae: "PACS_MAIN"}, ris: {host: "10.30.0.25", port: 104, ae: "RIS_MWL"},
    whep: {"https://media.port.example/gate1/whep": {w: 1920, h: 1080, fps: 25, kbps: 2500, codec: "H264"}, "https://media.port.example/quay3/whep": {w: 1280, h: 720, fps: 15, kbps: 900, codec: "VP8"}},
    token: "whep-2026"};
  const vit = (ms) => (ms - t0) / 1000;
  const viDevices = (cfg) => {
    const c = cfg.connection, k = {srt: "streams", gigevision: "cameras", dicom: "nodes", webrtc: "endpoints"}[cfg.type];
    return [...(c[k] || []).map((d) => ({id: d.id})), ...(cfg.type === "dicom" && c.receiver ? [{id: "receiver"}] : [])];
  };
  const viDevOf = (cfg, p) => cfg.type === "dicom" ? ("receiver" in (p.address || {}) ? "receiver" : p.address?.node) : p.address?.[{srt: "stream", gigevision: "camera", webrtc: "endpoint"}[cfg.type]];
  function viFind(cfg, id) {
    const c = cfg.connection, k = {srt: "streams", gigevision: "cameras", dicom: "nodes", webrtc: "endpoints"}[cfg.type];
    return (c[k] || []).find((d) => d.id === id) || (id === "receiver" ? {id} : null);
  }
  function viAccess(cfg, d) {
    const t = cfg.type, dev = viFind(cfg, d.id) || d, c = cfg.connection, ms = now();
    if (t === "srt") {
      if (dev.mode === "listener") {
        if (Number(dev.port) !== VISIM.srt.obPort) return {error: {code: "CONN_TIMEOUT", message: `nobody calls udp/${dev.port} (in this demo the OB van calls the edge node on ${VISIM.srt.obPort})`}};
        if (!(dev.allowed_senders || []).some((n) => n === VISIM.srt.obFrom || (n.includes("/") && VISIM.srt.obFrom.startsWith(n.split("/")[0].split(".").slice(0, Number(n.split("/")[1]) / 8).join("."))))) return {error: {code: "CONN_TIMEOUT", message: `handshakes from ${VISIM.srt.obFrom} are dropped: not in the allowed senders`}};
        if (vit(ms) % 600 > 540) return {error: {code: "CONN_CLOSED", message: "the OB van stopped sending (it comes back within a minute)"}};
        return {ob: true};
      }
      if (dev.host !== VISIM.srt.host || Number(dev.port ?? 9000) !== VISIM.srt.port) return {error: {code: "CONN_TIMEOUT", message: `no SRT handshake answer from ${dev.host}:${dev.port ?? 9000} (in this demo studio A's encoder is ${VISIM.srt.host}:9000)`}};
      if (dev.passphrase_ref === undefined) return {error: {code: "AUTH_FAILED", message: "the peer rejected the connection: encryption required (no passphrase given)"}};
      if (secrets.get(dev.passphrase_ref) !== VISIM.srt.pass) return {error: {code: "AUTH_FAILED", message: "the peer rejected the connection: bad passphrase"}};
      return {ob: false};
    }
    if (t === "gigevision") {
      const cam = VISIM.gige[dev.host];
      if (!cam) return {error: {code: "CONN_TIMEOUT", message: `no GVCP answer from ${dev.host}:3956 (in this demo the cameras are 192.168.50.11 and .12)`}};
      return {cam};
    }
    if (t === "dicom") {
      if (d.id === "receiver") return c.receiver ? {} : {error: {code: "CONN_REFUSED", message: "no receiver"}};
      const node = [VISIM.pacs, VISIM.ris].find((n) => n.host === dev.host && Number(dev.port ?? 104) === n.port);
      if (!node) return {error: {code: "CONN_REFUSED", message: `${dev.host}:${dev.port ?? 104} refused the connection (in this demo: PACS ${VISIM.pacs.host}, RIS ${VISIM.ris.host})`}};
      if (dev.called_ae !== node.ae) return {error: {code: "AUTH_FAILED", message: `association rejected (permanent): called AE title not recognised (it is ${node.ae})`}};
      return {node};
    }
    const s = VISIM.whep[String(dev.url || "").replace(/\/$/, "")];
    if (!s) return {error: {code: String(dev.url || "").startsWith("https://media.port.example/") ? "POINT_NOT_FOUND" : "CONN_REFUSED",
      message: String(dev.url || "").startsWith("https://media.port.example/") ? "the WHEP endpoint has no such stream (HTTP 404)" : `cannot connect to ${dev.url} (in this demo: https://media.port.example/gate1/whep and /quay3/whep)`}};
    if (dev.token_ref === undefined || secrets.get(dev.token_ref) !== VISIM.token) return {error: {code: "AUTH_FAILED", message: "the WHEP endpoint refused the session (HTTP 401) — the token is whep-2026"}};
    return {s};
  }
  function srtStats(ob, ms) {
    const t = vit(ms), loss = ob ? 0.6 + 0.5 * Math.sin(t / 40) : 0.02;
    return {online: true, bitrate_kbps: r((ob ? 4800 : 8000) + 300 * Math.sin(t / 15), 1), packets_received: Math.round(t * (ob ? 450 : 750)), packets_lost: Math.round(t * (ob ? 3 : 0.1)),
      packets_dropped: ob ? Math.round(t / 90) : 0, packets_retransmitted: Math.round(t * (ob ? 2.9 : 0.1)), loss_pct: r(Math.max(0, loss), 3), rtt_ms: r(ob ? 62 + 8 * Math.sin(t / 7) : 1.8 + 0.3 * Math.sin(t / 5), 2),
      latency_ms: ob ? 500 : 200, codec: ob ? "H.265" : "H.264", resolution: "1920x1080", width: 1920, height: 1080, fps: ob ? 50 : 25, audio_codec: "AAC", programs: 1,
      cc_errors: ob ? Math.round(t / 120) : 0, encrypted: !ob, peer_version: ob ? "1.5.2" : "1.5.3", stream_id: ob ? "#!::r=live/ob-van" : "none", uptime_s: r(t % 600, 1)};
  }
  function gigeVals(cam, a, ms) {
    const t = vit(ms), ctl = t % 300 < 280;
    const feats = {DeviceTemperature: r(41.5 + 2 * Math.sin(t / 30), 1), DeviceStatusOverTemperature: 0, DeviceVendorName: "Opcare Vision", DeviceModelName: cam.model, DeviceID: cam.serial,
      DeviceUserID: cam.user, Width: cam.w, Height: cam.h, PixelFormat: cam.fmt, PayloadSize: cam.w * cam.h * (cam.fmt === "RGB8" ? 3 : 1), AcquisitionMode: "Continuous",
      AcquisitionStatus: ctl, AcquisitionFrameRate: cam.fps, ExposureTime: 8000, Gain: 3.5, TriggerMode: "Off", FrameCounter: Math.round(t * cam.fps), LineStatus0: false, LineStatus1: true,
      GevSCPSPacketSize: 8164, GevHeartbeatTimeout: 3000, GevTimestampTickFrequency: 1e9, GevCCP: ctl ? "ControlAccess" : "OpenAccess"};
    const info = {online: true, manufacturer: "Opcare Vision", model: cam.model, device_version: "1.2.0", serial: cam.serial, user_name: cam.user, mac: "00:0c:df:04:21:2a", spec_version: "2.1",
      control: ctl ? "controlled" : "free", controller_ip: ctl ? "192.168.50.2" : "", heartbeat_timeout_ms: 3000, stream_destination: ctl ? `${cam.group}:50011` : "", stream_packet_size: 8164,
      xml_url: "Local:opcare_OV-GE1300.zip;100000;8e5", ip: "192.168.50.11"};
    const streaming = ctl, stream = {streaming, fps: streaming ? r(cam.fps - 0.05 + 0.1 * Math.random(), 2) : 0, frames: Math.round(t * cam.fps), frames_incomplete: Math.round(t / 70),
      frames_skipped: Math.round(t / 400), packets_lost: Math.round(t / 25), bandwidth_mbps: streaming ? r(cam.w * cam.h * cam.fps * 8 / 1e6 * 1.01, 1) : 0, width: cam.w, height: cam.h,
      pixel_format: cam.fmt, payload_type: "image"};
    return {feats, info, stream};
  }
  function dicomVals(ms) {
    const t = vit(ms), day = Math.floor(t / 86400), hourOfDay = new Date(ms).getHours();
    const per = {CT: 6 + Math.floor(t / 600) % 4, MR: 4 + Math.floor(t / 1200) % 2, CR: 9 + Math.floor(t / 300) % 5, US: 3};
    return {per, studies: Object.values(per).reduce((s, x) => s + x, 0), newest: r((t % 600) / 60 + 2, 1), worklist: {CT01: 5, CT02: 3, MR01: 4, US01: 2}, day, hourOfDay,
      rx: {CT: Math.round(t * 1.6), MR: Math.round(t * 0.9), CR: Math.round(t * 0.2)}};
  }
  function viValue(cfg, p, ms) {
    const a = p.address || {}, t = cfg.type, dev = {id: viDevOf(cfg, p)}, acc = viAccess(cfg, dev);
    if (acc.error) {
      if (["online", "receiving"].includes(a.metric) || a.info === "online") return acc.error.code === "AUTH_FAILED" ? {v: null, q: 0, f: ["AUTH"]} : typed(p, false);
      return {v: null, q: acc.error.code === "AUTH_FAILED" ? 0 : 24, ...(acc.error.code === "AUTH_FAILED" ? {f: ["AUTH"]} : {})};
    }
    if (t === "srt") return typed(p, srtStats(acc.ob, ms)[a.metric]);
    if (t === "gigevision") {
      const g = gigeVals(acc.cam, a, ms);
      if ("feature" in a) { const v = g.feats[a.feature]; return v === undefined ? {v: null, q: 4, f: ["NODE_NOT_FOUND"]} : typed(p, typeof v === "string" && p.data_type === "int" && a.feature === "PixelFormat" ? 0x01080001 : v); }
      if ("info" in a) return typed(p, g.info[a.info]);
      if ("stream" in a) { const s = viFind(cfg, dev.id); return s?.stream ? typed(p, g.stream[a.stream]) : {v: null, q: 4, f: ["NO_STREAM"]}; }
      return typed(p, {2560: g.info.control === "free" ? 0 : 2, 3332: 8164, 2360: 3000}[a.register] ?? 0);
    }
    if (t === "dicom") {
      const d = dicomVals(ms);
      if ("receiver" in a) {
        const k = a.receiver, mods = a.modality ? [a.modality] : Object.keys(d.rx), imgs = mods.reduce((s, m) => s + (d.rx[m] || 0), 0);
        return typed(p, {images: imgs, images_today: imgs, studies: Math.round(imgs / 180), studies_today: Math.round(imgs / 180), series: Math.round(imgs / 60), bytes: imgs * 524288,
          images_per_min: r(mods.reduce((s, m) => s + ({CT: 96, MR: 54, CR: 12}[m] || 0), 0) * (0.8 + 0.4 * Math.random()), 1), last_age_s: r(rnd(0, 4), 1), associations: Math.round(vit(ms) / 20), rejected: 1}[k]);
      }
      if (a.metric) return typed(p, a.metric === "online" ? true : r(rnd(3, 9), 2));
      const q = a.query || {}, m = q.match || {};
      if (acc.node.ae === "RIS_MWL" && (q.model || "study") !== "worklist") return {v: null, q: 4, f: ["NOT_SUPPORTED"]};
      if (acc.node.ae === "PACS_MAIN" && q.model === "worklist") return {v: null, q: 4, f: ["NOT_SUPPORTED"]};
      if (q.model === "worklist") {
        const st = m.ScheduledStationAETitle, mod = m.Modality;
        const n = st ? d.worklist[st] || 0 : mod ? Object.entries(d.worklist).filter(([s]) => s.startsWith(mod)).reduce((s, [, x]) => s + x, 0) : Object.values(d.worklist).reduce((s, x) => s + x, 0);
        return typed(p, a.result === "newest_age_min" ? r(rnd(-120, 30), 1) : n);
      }
      const mod = m.ModalitiesInStudy || m.Modality, n = mod ? d.per[mod] || 0 : d.studies;
      if (m.StudyDate && !["today", "yesterday", "last_7_days", "this_month"].includes(m.StudyDate) && !/^\d{8}(-\d{8})?$/.test(m.StudyDate)) return {v: null, q: 4, f: ["QUERY_FAILED"]};
      const scale = {yesterday: 0.9, last_7_days: 6.2, this_month: 18}[m.StudyDate] || 1;
      if (a.result === "newest_age_min") return typed(p, d.newest);
      if (a.result === "instances") return typed(p, Math.round(n * scale * 160));
      return typed(p, Math.round(n * scale));
    }
    const s = acc.s, tt = vit(ms), dev2 = viFind(cfg, dev.id), loss = 0.4 + 0.3 * Math.sin(tt / 50);
    const m = {online: true, receiving: true, resolution: `${s.w}x${s.h}`, video_codec: s.codec, video_width: s.w, video_height: s.h, video_fps: r(s.fps - 0.1 + 0.2 * Math.random(), 2),
      video_bitrate_kbps: r(s.kbps + 120 * Math.sin(tt / 9), 1), video_packets_lost: Math.round(tt * 1.3), video_loss_pct: r(loss, 3), video_jitter_ms: r(2.5 + Math.random(), 3),
      video_freezes: Math.floor(tt / 900), audio_codec: "opus", audio_bitrate_kbps: r(31 + Math.random(), 1), audio_packets_lost: Math.round(tt * 0.2), audio_loss_pct: r(loss / 2, 3),
      audio_jitter_ms: r(1.5 + Math.random(), 3), connect_ms: 182, ice_ms: 41, dtls_ms: 97, uptime_s: r(tt, 1)};
    if (dev2?.audio === false && /^audio_/.test(a.metric)) return {v: null, q: 64, f: ["NO_AUDIO"]};
    return typed(p, m[a.metric]);
  }
  async function viTest(cfg) {
    const t = cfg.type, ms = now();
    await sleep(t === "dicom" ? rnd(300, 700) : t === "gigevision" ? rnd(200, 500) : rnd(1200, 2500));
    return {devices: viDevices(cfg).map((d) => {
      const acc = viAccess(cfg, d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: acc.error.code === "CONN_TIMEOUT" ? 5000 : r(rnd(5, 60), 1), error: acc.error};
      if (t === "srt") { const s = srtStats(acc.ob, ms);
        return {id: d.id, ok: true, latency_ms: r(rnd(3000, 3100), 1), info: {bitrate_kbps: s.bitrate_kbps, rtt_ms: s.rtt_ms, latency_ms: s.latency_ms, codec: s.codec, resolution: s.resolution, fps: s.fps,
          audio_codec: s.audio_codec, encrypted: s.encrypted, peer_version: s.peer_version, stream_id: s.stream_id, streams: `${s.codec} (PID 256), AAC (PID 257)`, loss_pct: s.loss_pct}}; }
      if (t === "gigevision") { const g = gigeVals(acc.cam, {}, ms), feats = (cfg.points || []).filter((p) => p.address.camera === d.id && "feature" in p.address);
        return {id: d.id, ok: true, latency_ms: r(rnd(40, 120), 1), info: {manufacturer: g.info.manufacturer, model: g.info.model, serial: g.info.serial, device_version: g.info.device_version, user_name: g.info.user_name,
          mac: g.info.mac, spec_version: "2.1", control: g.info.control, ...(g.info.controller_ip ? {controller_ip: g.info.controller_ip} : {}), stream_destination: g.info.stream_destination,
          genicam: `Opcare Vision ${g.info.model} 1.2.0 (schema 1.1)`, features: 41, xml_url: g.info.xml_url, ...(feats.length ? {features_found: `${feats.filter((p) => g.feats[p.address.feature] !== undefined).length} of ${feats.length}`} : {})}}; }
      if (t === "dicom") {
        if (d.id === "receiver") return {id: d.id, ok: true, info: {port: cfg.connection.receiver.port || 11112, ae_title: cfg.connection.receiver.ae_title, associations: Math.round(vit(ms) / 20), objects: dicomVals(ms).rx.CT + dicomVals(ms).rx.MR + dicomVals(ms).rx.CR, rejected: 1}};
        const dv = dicomVals(ms), pacs = acc.node.ae === "PACS_MAIN";
        return {id: d.id, ok: true, latency_ms: r(rnd(20, 80), 1), info: {echo_ms: r(rnd(3, 9), 2), services: pacs ? "Verification, Study Root Query (FIND), Patient Root Query (FIND)" : "Verification, Modality Worklist (FIND)",
          implementation: pacs ? "OPCARE_PACS_SIM" : "OPCARE_RIS_SIM", max_pdu: 32768, ...(pacs ? {studies_today: dv.studies} : {worklist_today: Object.values(dv.worklist).reduce((s, x) => s + x, 0)})}};
      }
      const s = acc.s;
      return {id: d.id, ok: true, latency_ms: r(rnd(3200, 3400), 1), info: {server: "opcare-whep-sim", srtp_profile: "SRTP_AES128_CM_HMAC_SHA1_80", answer_ms: 38, ice_ms: 41, dtls_ms: 97, first_media_ms: 182,
        video_codec: s.codec, video_fps: s.fps, video_bitrate_kbps: s.kbps, audio_codec: "opus", resolution: `${s.w}x${s.h}`}};
    })};
  }
  function viBrowse(cfg, args) {
    const t = cfg.type, path = String(args.path || ""), ms = now(), c = cfg.connection;
    const v = (pth, name, address, dt, info) => ({path: pth, name, kind: "variable", has_children: false, data_type: dt, address, info});
    const smp = (x) => x === null || x === undefined ? "" : String(x).toLowerCase() === String(x) || typeof x !== "boolean" ? String(x) : String(x);
    if (!path) {
      const items = viDevices(cfg).map((d) => ({path: d.id, name: d.id, kind: "folder", has_children: true}));
      if (t === "gigevision") Object.entries(VISIM.gige).filter(([h]) => !(c.cameras || []).some((x) => x.host === h)).forEach(([h, cam]) => items.push({path: `discovered/${h}`,
        name: `Opcare Vision ${cam.model} (${h}, not configured)`, kind: "object", has_children: false, info: {manufacturer: "Opcare Vision", model: cam.model, serial: cam.serial, user_name: cam.user},
        device_entry: {id: cam.user, host: h, name: `Opcare Vision ${cam.model}`}}));
      return {items};
    }
    const did = path.split("/")[0], acc = viAccess(cfg, {id: did});
    if (acc.error) return {error: acc.error};
    if (t === "srt") { const s = srtStats(acc.ob, ms); return {items: Object.keys(s).map((k) => v(`${did}/${k}`, k, {stream: did, metric: k}, typeof s[k] === "boolean" ? "bool" : typeof s[k] === "string" ? "string" : Number.isInteger(s[k]) ? "int" : "float", {sample: smp(s[k])}))}; }
    if (t === "webrtc") { const items = ["online", "receiving", "resolution", "video_codec", "video_fps", "video_bitrate_kbps", "video_loss_pct", "video_jitter_ms", "video_freezes", "audio_codec", "audio_bitrate_kbps", "audio_loss_pct", "connect_ms"];
      return {items: items.map((k) => { const x = viValue(cfg, {address: {endpoint: did, metric: k}, data_type: "string"}, ms); return v(`${did}/${k}`, k, {endpoint: did, metric: k}, ["online", "receiving"].includes(k) ? "bool" : /codec|resolution/.test(k) ? "string" : /freezes/.test(k) ? "int" : "float", {sample: x.v ?? ""}); })}; }
    if (t === "dicom") {
      if (did === "receiver") return {items: [...["images", "studies", "images_today", "studies_today", "images_per_min", "last_age_s", "rejected"].map((k) => v(`receiver/${k}`, k, {receiver: k}, /per_min|age/.test(k) ? "float" : "int", {sample: String(viValue(cfg, {address: {receiver: k}, data_type: "float"}, ms).v)})),
        ...[["CT", "CT01", "CT01"], ["MR", "MR_SCANNER", "MR01"], ["CR", "ROUTER", "CR02"]].map(([m, ae, s]) => v(`receiver/${ae}/${m}`, `${m} from ${ae} (${s})`, {receiver: "images_today", calling_ae: ae, modality: m, station: s}, "int", {images: dicomVals(ms).rx[m]}))]};
      const dv = dicomVals(ms), dev = viFind(cfg, did), items = [v(`${did}/online`, "Online (C-ECHO)", {node: did, metric: "online"}, "bool", {}), v(`${did}/echo_ms`, "C-ECHO round trip (ms)", {node: did, metric: "echo_ms"}, "float", {})];
      if (acc.node.ae === "PACS_MAIN") {
        items.push(v(`${did}/studies_today`, "Studies today", {node: did, query: {model: "study", match: {StudyDate: "today"}}, result: "count"}, "int", {sample: String(dv.studies)}),
          v(`${did}/last_study_age`, "Minutes since the newest study today", {node: did, query: {model: "study", match: {StudyDate: "today"}}, result: "newest_age_min"}, "float", {sample: String(dv.newest)}),
          ...Object.entries(dv.per).map(([m, n]) => v(`${did}/studies_today/${m}`, `${m} studies today`, {node: did, query: {model: "study", match: {StudyDate: "today", ModalitiesInStudy: m}}, result: "count"}, "int", {sample: String(n)})));
      } else items.push(v(`${did}/worklist_today`, "Worklist entries today", {node: did, query: {model: "worklist", match: {ScheduledProcedureStepStartDate: "today"}}, result: "count"}, "int", {sample: String(Object.values(dv.worklist).reduce((s, x) => s + x, 0))}));
      void dev;
      return {items};
    }
    const g = gigeVals(acc.cam, {}, ms), sub = path.slice(did.length + 1), cam = viFind(cfg, did);
    if (!sub) return {items: [{path: `${did}/_info`, name: "Camera (bootstrap registers)", kind: "folder", has_children: true}, ...(cam?.stream ? [{path: `${did}/_stream`, name: "Image stream", kind: "folder", has_children: true}] : []),
      ...["DeviceControl", "ImageFormatControl", "AcquisitionControl", "AnalogControl", "DigitalIOControl", "TransportLayerControl"].map((n) => ({path: `${did}/${n}`, name: n, kind: "folder", has_children: true}))]};
    if (sub === "_info") return {items: Object.entries(g.info).map(([k, x]) => v(`${did}/_info/${k}`, k, {camera: did, info: k}, k === "online" ? "bool" : /_ms$|packet_size/.test(k) ? "int" : "string", {sample: String(x)}))};
    if (sub === "_stream") return {items: Object.entries(g.stream).map(([k, x]) => v(`${did}/_stream/${k}`, k, {camera: did, stream: k}, typeof x === "boolean" ? "bool" : typeof x === "string" ? "string" : Number.isInteger(x) && !/fps|mbps/.test(k) ? "int" : "float", {sample: String(x)}))};
    const cats = {DeviceControl: [["DeviceVendorName", "Vendor Name"], ["DeviceModelName"], ["DeviceID", "Serial number"], ["DeviceUserID"], ["DeviceTemperature", "Device temperature", "C"], ["DeviceStatusOverTemperature"]],
      ImageFormatControl: [["Width"], ["Height"], ["PixelFormat", "Pixel format"], ["PayloadSize"]], AcquisitionControl: [["AcquisitionMode"], ["AcquisitionStatus"], ["AcquisitionFrameRate", null, "Hz"], ["ExposureTime", null, "us"], ["TriggerMode"], ["FrameCounter"]],
      AnalogControl: [["Gain", null, "dB"]], DigitalIOControl: [["LineStatus0"], ["LineStatus1"]], TransportLayerControl: [["GevSCPSPacketSize"], ["GevHeartbeatTimeout"], ["GevTimestampTickFrequency"], ["GevCCP"]]}[sub] || [];
    return {items: cats.map(([f, n, unit]) => { const x = g.feats[f]; return v(`${did}/${sub}/${f}`, n || f, {camera: did, feature: f}, typeof x === "boolean" ? "bool" : typeof x === "string" ? "string" : Number.isInteger(x) ? "int" : "float",
      {sample: String(x).toLowerCase() === "true" || String(x) === "false" ? String(x) : String(x), ...(unit ? {unit} : {})}); })};
  }
  function validateVi(cfg, e) {
    const c = cfg.connection || {}, t = cfg.type, key = {srt: "streams", gigevision: "cameras", dicom: "nodes", webrtc: "endpoints"}[t], ds = c[key] || [], ids = new Set(ds.map((d) => d.id));
    if (!ds.length && !(t === "dicom" && c.receiver)) e.push(`connection/${key}: at least one is required`);
    if (t === "srt") ds.forEach((d, i) => { if (d.mode === "listener" && !(d.allowed_senders || []).length) e.push(`connection/streams/${i}: a listener needs allowed_senders (spec 2 rule 4)`);
      if (d.mode !== "listener" && !d.host) e.push(`connection/streams/${i}: 'host' is a required property`); });
    if (t === "webrtc") ds.forEach((d, i) => { if (!/^https?:\/\/[^\s/?#]+(\/\S*)?$/.test(d.url || "")) e.push(`connection/endpoints/${i}/url: '${d.url || ""}' is not an http(s) URL`); });
    if (t === "dicom") { ds.forEach((d, i) => { if (!/^[ -[\]-~]{0,15}[!-[\]-~]$/.test(d.called_ae || "")) e.push(`connection/nodes/${i}/called_ae: '${d.called_ae || ""}' is not an AE title (1–16 characters)`); });
      if (c.receiver && !(c.receiver.allowed_callers || []).length) e.push("connection/receiver/allowed_callers: at least one caller is required"); }
    (cfg.points || []).forEach((p, i) => { const a = p.address || {}, k = {srt: "stream", gigevision: "camera", webrtc: "endpoint", dicom: "node"}[t];
      if (t === "dicom" && "receiver" in a) { if (!c.receiver) e.push(`${p.tag_id}: receiver metrics need connection.receiver`); return; }
      if (!ids.has(a[k])) e.push(`${p.tag_id}: unknown ${k} '${a[k]}'`);
      if (t === "dicom" && a.query) { const bad = Object.keys(a.query.match || {}).filter((x) => !DICOM_MATCH_KEYS.includes(x)); if (bad.length) e.push(`${p.tag_id}: cannot match on ${bad.join(", ")} (spec 14a: no patient or person keys)`); }
      if (t === "gigevision" && ["feature", "info", "stream", "register"].filter((x) => x in a).length !== 1) e.push(`points/${i}/address: give one of feature, info, stream or register`); });
  }
  const DICOM_MATCH_KEYS = ["Modality", "ModalitiesInStudy", "StudyDate", "StudyTime", "SeriesDate", "StationName", "InstitutionName", "StudyDescription", "SeriesDescription", "BodyPartExamined",
    "ScheduledStationAETitle", "ScheduledProcedureStepStartDate", "ScheduledProcedureStepStartTime", "ScheduledProcedureStepStatus", "ScheduledStationName", "ScheduledProcedureStepDescription"];

  // ------------------------------------------------------------------ wireless IoT: the Ain Sokhna farm's LoRaWAN sensors (ChirpStack on 10.40.0.5 and two packet-forwarder
  // gateways), its cold store's Zigbee network (Zigbee2MQTT and a Phoscon gateway), BLE tags heard by a Ruuvi Gateway and a Theengs gateway, and the office's
  // Matter fabric with a Thread border router — as tools/simulators/lorawan_network.py, zigbee_network.py, ble_network.py and matter_fabric.py
  const WL_TYPES = ["lorawan", "zigbee", "ble", "matter"];
  const WLSIM = {broker: "mqtt://10.40.0.5:1883", tts: "mqtts://eu1.cloud.thethings.network:8883", ttsApp: "cold-chain-sensors", ttsKey: "NNSXS.OPCARE.DEMO",
    udpPort: 1700, gwNet: "10.40.1.", gateways: {"0016c001ff10a235": {lat: 29.5951, lon: 32.3182}, "0016c001ff10a236": {lat: 29.6012, lon: 32.3241}},
    lora: {"70b3d57ed0050a01": {addr: "26011f01", name: "Cold room 1 (Milesight EM300-TH)", base: 4, rssi: -95, snr: 6.5, sf: 9, kind: "th"},
      "70b3d57ed0050a02": {addr: "26011f02", name: "Water tank 2 (Dragino LDDS75)", base: 28, rssi: -112, snr: -4.5, sf: 11, kind: "level"},
      "70b3d57ed0050a03": {addr: "26011f03", name: "Greenhouse soil (Decentlab DL-SMTP)", base: 24, rssi: -104, snr: 1.5, sf: 10, kind: "soil"}},
    z2m: {"cold-room/climate": {ieee: "0x00158d0001a2b3c4", model: "WSDCGQ11LM", vendor: "Aqara", power: "Battery", props: [["temperature", "°C"], ["humidity", "%"], ["pressure", "hPa"], ["battery", "%"], ["voltage", "mV"]]},
      "cold-room/door": {ieee: "0x00158d0001d4e5f6", model: "MCCGQ11LM", vendor: "Aqara", power: "Battery", props: [["contact", null, "binary"], ["battery", "%"], ["voltage", "mV"]]},
      "compressor-plug": {ieee: "0xa4c138aabbccdd01", model: "TS011F_plug_1", vendor: "Tuya", power: "Mains (single phase)", props: [["state", null, "binary", true], ["power", "W"], ["current", "A"], ["voltage", "V"], ["energy", "kWh"]]},
      "aisle-light": {ieee: "0x0017880104e45501", model: "9290022166", vendor: "Philips", power: "Mains (single phase)", props: [["state", null, "binary", true], ["brightness", null, "numeric", true], ["color.x"], ["color.y"]]}},
    deconz: {url: "http://10.40.0.6", key: "0A1B2C3D4E"},
    ble: {"a4:c1:38:11:22:33": {name: "ATC_112233", fmt: "bthome"}, "3c:2e:f5:aa:bb:cc": {name: "SBDW-002C", fmt: "bthome", enc: "231d39c1d7cc1ab1aee224cd096db932"},
      "cb:b8:33:4c:88:4f": {name: "Ruuvi 884F", fmt: "ruuvi"}, "5e:11:22:33:44:55": {name: "Pallet 7", fmt: "ibeacon", uuid: "e2c56db5-dffb-48d2-b060-d0f5a71096e0", major: 100, minor: 7},
      "e7:00:11:22:33:44": {name: "Eddystone beacon", fmt: "eddystone", ns: "edd1ebeac04e5defa017", inst: "0badc0ffee01"}},
    bleGw: {ruuvi_gateway: "c8:25:2d:8e:9c:2c", theengs: "theengsgateway", raw_json: "esphome-proxy-1"},
    matter: {url: "ws://10.40.0.9:5580/ws", otbr: "http://10.40.0.9:8081"}};
  const MATTER_NODES = {11: {vendor: "Eve Systems", product: "Eve Weather", sw: "3.2.1", serial: "EVW-0001", eps: {1: ["temperature", "humidity", "pressure"]}, battery: 84},
    12: {vendor: "Eve Systems", product: "Eve Energy", sw: "3.5.0", serial: "EVE-0002", eps: {1: ["on_off", "power", "voltage", "current", "energy"]}},
    13: {vendor: "Aqara", product: "Door and Window Sensor P2", sw: "1.0.1", serial: "AQ-0003", eps: {1: ["contact"]}, battery: 100},
    14: {vendor: "Signify", product: "Hue Bridge", sw: "1.66.1", serial: "HUE-0004", bridge: true, eps: {3: ["temperature"], 4: ["temperature"]}, labels: {3: "Freezer 1", 4: "Freezer 2"}}};
  const wlt = (ms) => (ms - t0) / 1000;
  const hexn = (s) => String(s || "").toLowerCase().replace(/[^0-9a-f]/g, "");
  const wlInNet = (list, ip) => (list || []).some((n) => n === ip || (n.includes("/") && ip.startsWith(n.split("/")[0].split(".").slice(0, Math.floor(Number(n.split("/")[1]) / 8)).join(".") + ".")));
  function wlDevices(cfg) {
    const pts = cfg.points || [], out = (cfg.connection.devices || []).map((d) => ({id: d.id}));
    new Set(pts.filter((p) => p.address?.gateway).map((p) => `gateway-${p.address.gateway}`)).forEach((id) => out.push({id}));
    for (const k of ["network", "server", "thread"]) if (pts.some((p) => p.address?.[k] !== undefined)) out.push({id: k});
    if (!out.length) out.push({id: cfg.type === "matter" ? "server" : "network"});
    return out;
  }
  const wlDevOf = (cfg, p) => { const a = p.address || {}; return a.device || (a.gateway ? `gateway-${a.gateway}` : a.network !== undefined ? "network" : a.server !== undefined ? "server" : "thread"); };
  function wlSource(cfg) {
    const c = cfg.connection || {}, t = cfg.type;
    if (t === "lorawan") {
      if (c.source === "semtech_udp") {
        if (Number(c.semtech_udp?.port || 1700) !== WLSIM.udpPort) return {error: {code: "CONN_TIMEOUT", message: `no gateway sends to udp/${c.semtech_udp?.port} (in this demo the gateways send to ${WLSIM.udpPort})`}};
        if (!wlInNet(c.semtech_udp?.allowed_senders, `${WLSIM.gwNet}7`)) return {error: {code: "CONN_TIMEOUT", message: `packets from the gateways (${WLSIM.gwNet}0/24) are dropped: add them to the allowed senders`}};
        return {};
      }
      if (c.source === "tts") {
        if ((c.broker_url || "").replace(/\/$/, "") !== WLSIM.tts) return {error: {code: "CONN_REFUSED", message: `${c.broker_url}: no such server (in this demo: ${WLSIM.tts})`}};
        if (c.tts?.application_id !== WLSIM.ttsApp) return {error: {code: "AUTH_FAILED", message: `application '${c.tts?.application_id}' not found or the API key has no rights (demo: ${WLSIM.ttsApp})`}};
        return {};
      }
    }
    if (t === "zigbee" && c.source === "deconz") {
      if ((c.deconz?.url || "").replace(/\/$/, "") !== WLSIM.deconz.url) return {error: {code: "CONN_REFUSED", message: `${c.deconz?.url}: no gateway answers (in this demo: ${WLSIM.deconz.url})`}};
      return {};
    }
    if (t === "matter") return (c.url || "").replace(/\/$/, "") === WLSIM.matter.url ? {} : {error: {code: "CONN_REFUSED", message: `${c.url}: no Matter Server (in this demo: ${WLSIM.matter.url})`}};
    return (c.broker_url || "").replace(/\/$/, "") === WLSIM.broker ? {} : {error: {code: "CONN_REFUSED", message: `${c.broker_url}: connection refused (in this demo the site broker is ${WLSIM.broker})`}};
  }
  function wlDev(cfg, id) {
    const c = cfg.connection, t = cfg.type, d = (c.devices || []).find((x) => x.id === id);
    if (!d) return null;
    if (t === "lorawan") { const k = c.source === "semtech_udp" ? Object.keys(WLSIM.lora).find((e) => WLSIM.lora[e].addr === hexn(d.dev_addr)) : hexn(d.dev_eui); return WLSIM.lora[k] ? {d, k, s: WLSIM.lora[k]} : {d}; }
    if (t === "zigbee") {
      const name = c.source === "deconz" ? Object.keys(WLSIM.z2m).find((n) => hexn(WLSIM.z2m[n].ieee).slice(-16) === hexn(d.mac)) : d.friendly_name && WLSIM.z2m[d.friendly_name] ? d.friendly_name
        : Object.keys(WLSIM.z2m).find((n) => hexn(WLSIM.z2m[n].ieee) === hexn(d.ieee_address));
      return name ? {d, k: name, s: WLSIM.z2m[name]} : {d};
    }
    if (t === "ble") {
      const mac = d.mac ? hexn(d.mac).replace(/(..)(?!$)/g, "$1:") : d.ibeacon ? Object.keys(WLSIM.ble).find((m) => WLSIM.ble[m].uuid === String(d.ibeacon.uuid).toLowerCase() && (d.ibeacon.major === undefined || d.ibeacon.major === WLSIM.ble[m].major))
        : Object.keys(WLSIM.ble).find((m) => WLSIM.ble[m].ns === String(d.eddystone?.namespace).toLowerCase());
      return WLSIM.ble[mac] ? {d, k: mac, s: WLSIM.ble[mac]} : {d};
    }
    const n = MATTER_NODES[d.node_id];
    return n ? {d, k: d.node_id, s: n} : {d};
  }
  function wlAccess(cfg, d) {
    const src = wlSource(cfg);
    if (src.error) return src;
    if (["network", "server", "thread"].includes(d.id) || String(d.id).startsWith("gateway-")) {
      if (d.id === "thread" && (cfg.connection.otbr?.url || "").replace(/\/$/, "") !== WLSIM.matter.otbr) return {error: {code: "CONN_REFUSED", message: `${cfg.connection.otbr?.url}: no border router (demo: ${WLSIM.matter.otbr})`}};
      return {special: d.id};
    }
    const x = wlDev(cfg, d.id);
    if (!x) return {error: {code: "CFG_INVALID", message: `no device '${d.id}'`}};
    if (!x.s) return {error: {code: "CONN_TIMEOUT", message: cfg.type === "matter" ? `node ${x.d.node_id} is not on this fabric (nodes 11–14 are)` : "not heard: check the identifier (Browse lists what is heard)"}};
    return x;
  }
  function loraVals(x, cfg, ms) {
    const s = x.s, tt = wlt(ms), temp = r(s.base + 1.5 * Math.sin(tt / 60), 1), hum = Math.round(45 + 10 * Math.sin(tt / 90)), lvl = r(132 - 8 * Math.sin(tt / 900), 1);
    const dec = x.d.decoder || (cfg.connection.source === "semtech_udp" ? "none" : "network"), fields = {};
    if (dec === "network") Object.assign(fields, s.kind === "level" ? {"distance": lvl * 10, "battery": 3.61, "temperatureSensor.1": temp} : s.kind === "soil" ? {"soil_moisture": r(31 + 3 * Math.sin(tt / 600), 1), "soil_temperature": temp, "battery_voltage": 3.02}
      : {"temperatureSensor.1": temp, "humiditySensor.2": hum, "analogInput.3": 3.6});
    if (dec === "cayenne" && (cfg.connection.source !== "semtech_udp" || x.d.app_s_key_ref !== undefined)) Object.assign(fields, {temperature_1: temp, humidity_2: hum, analog_in_3: 3.6});
    if (dec === "layout" && (cfg.connection.source !== "semtech_udp" || x.d.app_s_key_ref !== undefined)) (x.d.layout || []).forEach((f, i) => { fields[f.name] = r([lvl, temp, 0][i % 3] * 1, 2); });
    const ups = Math.floor(tt / 60) + 12, lost = Math.floor(ups / 37);
    const m = {online: true, last_seen_s: r(tt % 60, 1), uplinks: ups, joins: 1, rssi: s.rssi + Math.round(2 * Math.sin(tt / 30)), snr: s.snr, sf: s.sf, frequency_mhz: [868.1, 868.3, 868.5][ups % 3],
      gateways: s.rssi > -100 ? 2 : 1, fcnt: ups + lost + 3410, frames_lost: lost, loss_pct: r(100 * lost / (ups + lost), 3), fport: 2, confirmed: false, adr: true,
      ...(cfg.connection.source === "chirpstack" ? {battery: s.kind === "level" ? 92 : 87, margin: s.sf > 10 ? 3 : 11} : {}), ...(cfg.connection.source === "tts" ? {airtime_ms: {9: 185.344, 10: 329.728, 11: 659.456}[s.sf]} : {}),
      ...(cfg.connection.source === "semtech_udp" ? {mic_ok: x.d.nwk_s_key_ref !== undefined ? true : null} : {})};
    return {fields, m};
  }
  function zbVals(x, ms) {
    const tt = wlt(ms), n = x.k, st = {"cold-room/climate": {temperature: r(3.5 + 0.8 * Math.sin(tt / 50), 2), humidity: r(82 + 3 * Math.sin(tt / 70), 2), pressure: 1012.4, battery: 91, voltage: 3005, linkquality: 116},
      "cold-room/door": {contact: Math.floor(tt / 45) % 7 !== 3, battery: 100, voltage: 3065, linkquality: 87},
      "compressor-plug": {state: "ON", power: r(745 + 30 * Math.sin(tt / 15), 1), current: 3.4, voltage: 229.6, energy: r(1532.17 + tt * 0.745 / 3600, 2), linkquality: 160},
      "aisle-light": {state: "ON", brightness: 200, color: {x: 0.4573, y: 0.41}, linkquality: 140}}[n];
    return st;
  }
  function wlValue(cfg, p, ms) {
    const a = p.address || {}, t = cfg.type, dev = {id: wlDevOf(cfg, p)}, acc = wlAccess(cfg, dev), c = cfg.connection, tt = wlt(ms);
    if (acc.error) {
      if (a.metric === "online" || a.server === "online" || a.thread === "online") return acc.error.code === "AUTH_FAILED" ? {v: null, q: 0, f: ["AUTH"]} : typed(p, false);
      return {v: null, q: acc.error.code === "AUTH_FAILED" ? 0 : acc.error.code === "CFG_INVALID" ? 4 : 24, ...(acc.error.code === "AUTH_FAILED" ? {f: ["AUTH"]} : {})};
    }
    if (acc.special) {
      if (acc.special.startsWith("gateway-")) {
        const g = a.gateway;
        if (t === "lorawan") { const gw = WLSIM.gateways[hexn(g)]; if (!gw) return {v: null, q: 64, f: ["NOT_SEEN_YET"]};
          return typed(p, {online: true, last_seen_s: r(tt % 10, 1), uplinks: Math.floor(tt / 20) + 40, rx_packets: Math.floor(tt / 18) + 52, rx_ok: Math.floor(tt / 19) + 49, rx_forwarded: Math.floor(tt / 19) + 49,
            ack_pct: 100, latitude: gw.lat, longitude: gw.lon}[a.metric]); }
        const kinds = (c.gateways || []).filter((x) => x.id === g).map((x) => x.kind);
        return typed(p, {online: kinds.length > 0, last_seen_s: r(tt % 3, 1), adverts: Math.floor(tt * 2.4) + 310, devices: kinds[0] === "ruuvi_gateway" ? 4 : 3}[a.metric]);
      }
      if (acc.special === "network") return typed(p, c.source === "deconz" ? {bridge_online: true, devices: 4, devices_offline: 0, permit_join: false, channel: 15, pan_id: 6754, version: "2.28.1"}[a.network]
        : {bridge_online: true, devices: 4, devices_offline: 0, permit_join: false, channel: 15, pan_id: 6754, version: "2.1.3"}[a.network]);
      if (acc.special === "server") return typed(p, {online: true, nodes: 4, nodes_offline: 0, sdk_version: "2025.7.0", schema_version: 11, thread_credentials_set: true}[a.server]);
      return typed(p, {online: true, state: "leader", routers: 3, partition_id: 1985229328, leader_router_id: 22, network_name: "Opcare-Plant", ext_pan_id: "dead00beef00cafe", rloc16: 22528}[a.thread]);
    }
    if (t === "lorawan") { const v = loraVals(acc, cfg, ms); if (a.metric) return typed(p, v.m[a.metric]);
      return v.fields[a.field] === undefined ? {v: null, q: 64, f: ["NOT_IN_UPLINK"]} : typed(p, v.fields[a.field]); }
    if (t === "zigbee") {
      const st = zbVals(acc, ms), s = acc.s;
      if (a.metric) return typed(p, {online: true, last_seen_s: r(tt % 30, 1), messages: Math.floor(tt / 30) + 20, linkquality: st.linkquality, battery: st.battery ?? null, interview_ok: true, supported: true,
        model: s.model, vendor: s.vendor, power_source: s.power}[a.metric]);
      let v = a.property.split(".").reduce((o, k) => (o && typeof o === "object" ? o[k] : undefined), st);
      if (c.source === "deconz") v = {open: st.contact === undefined ? undefined : !st.contact, on: st.state === "ON", bri: st.brightness, consumption: st.energy ? Math.round(st.energy * 1000) : undefined}[a.property] ?? v;
      if (v === undefined) return {v: null, q: 4, f: ["NOT_EXPOSED"]};
      if (p.data_type === "bool" && typeof v === "string") v = v === "ON";
      if (a.property === "contact" && p.data_type === "bool") v = !v;                    // Zigbee2MQTT's expose: contact true = value_off
      return typed(p, v);
    }
    if (t === "ble") {
      const s = acc.s, near = s.fmt === "ibeacon" || s.name.startsWith("ATC") ? "theengsgateway" : WLSIM.bleGw.ruuvi_gateway, rssi = -60 - Math.round(8 + 6 * Math.sin(tt / 40));
      const m = {online: true, last_seen_s: r(tt % 2, 1), rssi, gateway: near === WLSIM.bleGw.ruuvi_gateway ? ((c.gateways || []).find((g) => g.kind === "ruuvi_gateway")?.id || near) : near,
        gateways: 2, adverts: Math.floor(tt) + 150, tx_power: s.fmt === "ibeacon" ? -59 : s.fmt === "ruuvi" ? 4 : null, distance_m: s.fmt === "ibeacon" ? r(10 ** ((-59 - rssi) / 20), 2) : null, format: s.fmt, decode_errors: 0};
      if (a.metric) return typed(p, m[a.metric]);
      if (s.enc && acc.d.bindkey_ref === undefined) return {v: null, q: 64, f: ["NOT_IN_ADVERT"]};
      const f = {bthome: s.enc ? {battery: 97, door: Math.floor(tt / 40) % 6 === 3, packet_id: Math.floor(tt) % 256} : {battery: 88, temperature: r(4 + 0.6 * Math.sin(tt / 40), 2), humidity: r(78 + 4 * Math.sin(tt / 60), 2), packet_id: Math.floor(tt) % 256},
        ruuvi: {temperature: r(21 + 0.5 * Math.sin(tt / 50), 3), humidity: 41.5, pressure: 1009.87, acceleration_x: 0.012, acceleration_y: -0.008, acceleration_z: 1.002, battery_voltage: 2.995, tx_power: 4,
          movement_counter: 3 + Math.floor(tt / 300), measurement_sequence: Math.floor(tt) % 65535, mac: "cb:b8:33:4c:88:4f", data_format: 5},
        ibeacon: {uuid: s.uuid, major: s.major, minor: s.minor, tx_power: -59}, eddystone: {frame: "tlm", namespace: s.ns, instance: s.inst, battery_voltage: 3.01, temperature: 19.5, adv_count: Math.floor(tt) + 2000, uptime_s: r(tt + 3600, 1)}}[s.fmt];
      return f[a.field] === undefined ? {v: null, q: 64, f: ["NOT_IN_ADVERT"]} : typed(p, f[a.field]);
    }
    const n = acc.s, ep = a.endpoint ?? acc.d.endpoint;
    if (a.metric) return typed(p, {online: true, vendor: ep && n.bridge ? "Philips" : n.vendor, product: ep && n.bridge ? "Hue motion sensor" : n.product, software_version: ep && n.bridge ? "2.53" : n.sw,
      serial_number: n.serial, last_update_s: r(tt % 15, 1), updates: Math.floor(tt / 15) + 10, is_bridge: Boolean(n.bridge)}[a.metric]);
    if (a.path) return typed(p, {"0/40/1": n.vendor, "0/40/3": n.product, "0/40/10": n.sw, "1/1026/0": 2150, "1/1026/1": -4000, "1/1029/0": 4520, "1/6/0": true, "1/144/8": 745000}[a.path] ?? null);
    const eps = Object.entries(n.eps).filter(([e, ms2]) => ms2.includes(a.measurement) && (ep === undefined || Number(e) === Number(ep)));
    if (!eps.length && !(a.measurement === "battery" && n.battery)) return {v: null, q: 4, f: ["NO_SUCH_ATTRIBUTE"]};
    const e = Number(eps[0]?.[0]);
    return typed(p, {temperature: n.bridge ? r((e === 3 ? -18.2 : -19.6) + 0.3 * Math.sin(tt / 80), 2) : r(21.5 + 1.2 * Math.sin(tt / 60), 2), humidity: r(45.2 + 3 * Math.sin(tt / 90), 2), pressure: 1012,
      on_off: true, power: r(745 + 30 * Math.sin(tt / 15), 3), voltage: 229.6, current: 3.4, energy: r(1532.17 + tt * 0.745 / 3600, 3), contact: Math.floor(tt / 45) % 7 !== 3, battery: n.battery}[a.measurement]);
  }
  async function wlTest(cfg) {
    const t = cfg.type, c = cfg.connection, ms = now();
    await sleep(t === "matter" ? rnd(300, 700) : rnd(1500, 3000));
    const src = wlSource(cfg);
    if (t === "matter") {
      const out = [src.error ? {id: "matter-server", ok: false, latency_ms: r(rnd(5, 40), 1), error: src.error}
        : {id: "matter-server", ok: true, latency_ms: r(rnd(40, 90), 1), info: {sdk_version: "2025.7.0", schema_version: 11, fabric_id: 1, nodes: 4, nodes_available: 4}}];
      if (c.otbr) { const a = wlAccess(cfg, {id: "thread"});
        out.push(a.error ? {id: "thread-border-router", ok: false, latency_ms: 5, error: a.error} : {id: "thread-border-router", ok: true, latency_ms: r(rnd(8, 30), 1), info: {online: true, state: "leader", routers: 3, network_name: "Opcare-Plant", ext_pan_id: "dead00beef00cafe"}}); }
      return {devices: out};
    }
    if (src.error) return {devices: [{id: t === "lorawan" && c.source === "semtech_udp" ? "packet-forwarder" : t === "zigbee" ? c.source || "zigbee2mqtt" : t === "ble" ? "broker" : "network-server", ok: false, latency_ms: r(rnd(5, 60), 1), error: src.error}]};
    if (t === "lorawan") {
      if (c.source === "semtech_udp") return {devices: [{id: "packet-forwarder", ok: true, latency_ms: 1.2, info: {port: c.semtech_udp?.port || 1700, gateways: Object.keys(WLSIM.gateways), push_data: Math.floor(wlt(ms) / 5) + 30}}]};
      const known = new Set((c.devices || []).map((d) => hexn(d.dev_eui)));
      return {devices: [{id: "network-server", ok: true, latency_ms: r(rnd(3000, 3100), 1), info: {server: c.source === "tts" ? "The Things Stack" : "Mosquitto 2.0", topics: c.source === "tts" ? `v3/${c.tts?.application_id}@${c.tts?.tenant || "ttn"}/devices/+/up, …` : "application/+/device/+/event/up, …",
        uplinks_heard: 5, devices_heard: 4, configured_heard: Object.keys(WLSIM.lora).filter((k) => known.has(k)).length, listen_s: 3}}]};
    }
    if (t === "zigbee") return {devices: [c.source === "deconz" ? {id: "deconz", ok: true, latency_ms: r(rnd(20, 60), 1), info: {name: "Phoscon-GW", version: "2.28.1", channel: 15, sensors: 7, lights: 2, websocket_port: 443}}
      : {id: "zigbee2mqtt", ok: true, latency_ms: r(rnd(2000, 2100), 1), info: {server: "Mosquitto 2.0", bridge_state: "online", devices: 4}}]};
    return {devices: [{id: "broker", ok: true, latency_ms: r(rnd(3000, 3100), 1), info: {server: "Mosquitto 2.0", topics: (c.gateways || []).map((g) => g.topic || {ruuvi_gateway: "ruuvi/#", theengs: "home/+/BTtoMQTT/#"}[g.kind] || "").join(", "), messages_heard: 41}}]};
  }
  function wlBrowse(cfg, args) {
    const t = cfg.type, c = cfg.connection, path = String(args.path || ""), ms = now();
    const src = wlSource(cfg);
    if (src.error) return {error: src.error};
    const v = (pth, name, address, dt, info) => ({path: pth, name, kind: "variable", has_children: false, data_type: dt, address, info});
    const smp = (p) => { const x = wlValue(cfg, p, ms); return x.v === null || x.v === undefined ? "" : String(x.v); };
    const dtOf = (x) => typeof x === "boolean" ? "bool" : typeof x === "string" ? "string" : "float";
    if (!path) {
      const items = (c.devices || []).map((d) => ({path: d.id, name: d.name || (t === "lorawan" ? `${d.id} (${d.dev_eui || d.dev_addr || "?"})` : t === "zigbee" ? d.friendly_name || d.id : d.id), kind: "folder", has_children: true}));
      if (t === "zigbee") items.push({path: "network", name: "Network (coordinator)", kind: "folder", has_children: true});
      if (t === "matter") { items.push({path: "server", name: "Matter Server", kind: "folder", has_children: true}); if (c.otbr) items.push({path: "thread", name: "Thread border router", kind: "folder", has_children: true}); }
      if (t === "lorawan" && c.source === "semtech_udp") Object.keys(WLSIM.gateways).forEach((g) => items.push({path: `gateway/${g}`, name: `Gateway ${g}`, kind: "folder", has_children: true}));
      if (t === "ble") (c.gateways || []).forEach((g) => items.push({path: `gateway/${g.id}`, name: `Gateway ${g.id}`, kind: "folder", has_children: true}));
      const have = new Set((c.devices || []).map((d) => hexn(d.dev_eui || d.dev_addr || d.ieee_address || d.mac || d.friendly_name || d.ibeacon?.uuid || d.eddystone?.namespace || d.node_id)));
      const slug = (s) => String(s).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
      if (t === "lorawan") { Object.entries(WLSIM.lora).filter(([e, s]) => !have.has(e) && !have.has(s.addr)).forEach(([e, s]) => items.push({path: `heard/${e}`, name: `${s.name} (${e}, not configured)`, kind: "object", has_children: false,
          info: {dev_eui: e, rssi: s.rssi, profile: s.kind}, device_entry: c.source === "semtech_udp" ? {id: slug(s.name.split(" (")[0]), dev_addr: s.addr} : {id: slug(s.name.split(" (")[0]), dev_eui: e}}));
        items.push({path: "heard/a840410000000001", name: "LHT65 (a840410000000001, not configured)", kind: "object", has_children: false, info: {dev_eui: "a840410000000001", profile: "Dragino LHT65"},
          device_entry: {id: "lht65", dev_eui: "a840410000000001"}}); }
      if (t === "zigbee") Object.entries(WLSIM.z2m).filter(([n, s]) => !have.has(hexn(n)) && !have.has(hexn(s.ieee)) && !have.has(hexn(s.ieee).slice(-16))).forEach(([n, s]) => items.push({path: `available/${s.ieee}`,
        name: `${n} (${s.vendor} ${s.model}, not configured)`, kind: "object", has_children: false, info: {model: s.model, vendor: s.vendor, power_source: s.power},
        device_entry: c.source === "deconz" ? {id: slug(n), mac: hexn(s.ieee).slice(-16).replace(/(..)(?!$)/g, "$1:")} : {id: slug(n), ieee_address: s.ieee}}));
      if (t === "ble") Object.entries(WLSIM.ble).filter(([m, s]) => !have.has(hexn(m)) && !(s.uuid && have.has(hexn(s.uuid))) && !(s.ns && have.has(s.ns))).forEach(([m, s]) => items.push({path: `heard/${m}`,
        name: `${s.name} (${s.fmt}, not configured)`, kind: "object", has_children: false, info: {mac: m, format: s.fmt, rssi: -70},
        device_entry: s.fmt === "ibeacon" ? {id: slug(s.name), ibeacon: {uuid: s.uuid, major: s.major, minor: s.minor}} : s.fmt === "eddystone" ? {id: slug(s.name), eddystone: {namespace: s.ns, instance: s.inst}} : {id: slug(s.name), mac: m}}));
      if (t === "matter") Object.entries(MATTER_NODES).filter(([id]) => !have.has(String(id))).forEach(([id, n]) => items.push({path: `node/${id}`, name: `${n.product} (node ${id}, ${n.vendor}, not configured)`, kind: "object",
        has_children: false, info: {available: true, bridge: Boolean(n.bridge)}, device_entry: {id: slug(n.product), node_id: Number(id)}}));
      return {items};
    }
    if (path === "network") return {items: [["bridge_online", "bool"], ["devices", "int"], ["devices_offline", "int"], ["permit_join", "bool"], ["channel", "int"], ["pan_id", "int"], ["version", "string"]]
      .map(([k, dt]) => v(`network/${k}`, k, {network: k}, dt, {sample: smp({address: {network: k}, data_type: dt})}))};
    if (path === "server" || path === "thread") return {items: (path === "server" ? [["online", "bool"], ["nodes", "int"], ["nodes_offline", "int"], ["sdk_version", "string"], ["schema_version", "int"]]
      : [["online", "bool"], ["state", "string"], ["routers", "int"], ["partition_id", "int"], ["leader_router_id", "int"], ["network_name", "string"], ["ext_pan_id", "string"]])
      .map(([k, dt]) => v(`${path}/${k}`, k, {[path]: k}, dt, {sample: smp({address: {[path]: k}, data_type: dt})}))};
    if (path.startsWith("gateway/")) {
      const g = path.slice(8), ms2 = t === "ble" ? ["online", "last_seen_s", "adverts", "devices"] : ["online", "last_seen_s", "uplinks", "rx_packets", "rx_ok", "rx_forwarded", "ack_pct", "latitude", "longitude"];
      return {items: ms2.map((k) => { const dt = k === "online" ? "bool" : /pct|latitude|longitude|last_seen/.test(k) ? "float" : "int"; return v(`${path}/${k}`, k, {gateway: g, metric: k}, dt, {sample: smp({address: {gateway: g, metric: k}, data_type: dt})}); })};
    }
    const acc = wlAccess(cfg, {id: path});
    if (acc.error) return {error: acc.error};
    const items = [];
    if (t === "lorawan") { const lv = loraVals(acc, cfg, ms);
      Object.entries(lv.fields).forEach(([k, x]) => items.push(v(`${path}/field/${k}`, k, {device: path, field: k}, dtOf(x), {sample: String(x), from: "payload"})));
      Object.entries(lv.m).filter(([, x]) => x !== null && x !== undefined).forEach(([k, x]) => items.push(v(`${path}/${k}`, k, {device: path, metric: k}, typeof x === "boolean" ? "bool" : Number.isInteger(x) && !/rssi|snr|loss|last_seen/.test(k) ? "int" : "float", {sample: String(x), from: "radio"}))); }
    if (t === "zigbee") { const st = zbVals(acc, ms);
      acc.s.props.forEach(([k, unit, kind, set]) => { const x = k.split(".").reduce((o, q) => (o && typeof o === "object" ? o[q] : undefined), st), label = k.includes(".") ? k : k.charAt(0).toUpperCase() + k.slice(1);
        items.push(v(`${path}/${k}`, label, {device: path, property: k}, kind === "binary" ? "bool" : "float", {sample: x === undefined ? "" : String(x), ...(unit ? {unit} : {}), access: set ? "read, settable" : "read"})); });
      ["online", "last_seen_s", "linkquality", "battery", "model", "vendor", "power_source"].forEach((k) => { const dt = ["model", "vendor", "power_source"].includes(k) ? "string" : k === "online" ? "bool" : k === "last_seen_s" ? "float" : "int";
        items.push(v(`${path}/metric/${k}`, k, {device: path, metric: k}, dt, {sample: smp({address: {device: path, metric: k}, data_type: dt})})); }); }
    if (t === "ble") {
      const s = acc.s, fields = {bthome: s.enc ? ["battery", "door", "packet_id"] : ["battery", "temperature", "humidity", "packet_id"], ruuvi: ["temperature", "humidity", "pressure", "acceleration_x", "acceleration_y", "acceleration_z", "battery_voltage", "movement_counter", "measurement_sequence"],
        ibeacon: ["uuid", "major", "minor", "tx_power"], eddystone: ["namespace", "instance", "temperature", "battery_voltage", "adv_count", "uptime_s"]}[s.fmt];
      if (!(s.enc && acc.d.bindkey_ref === undefined)) fields.forEach((k) => { const dt = k === "door" ? "bool" : ["uuid", "namespace", "instance"].includes(k) ? "string" : "float";
        items.push(v(`${path}/field/${k}`, k, {device: path, field: k}, dt, {sample: smp({address: {device: path, field: k}, data_type: dt}), from: s.fmt})); });
      ["online", "last_seen_s", "rssi", "gateway", "gateways", "distance_m", "adverts"].forEach((k) => { const dt = k === "online" ? "bool" : k === "gateway" ? "string" : ["gateways", "adverts"].includes(k) ? "int" : "float";
        const x = smp({address: {device: path, metric: k}, data_type: dt}); if (x !== "") items.push(v(`${path}/${k}`, k, {device: path, metric: k}, dt, {sample: x})); });
    }
    if (t === "matter") {
      const n = acc.s, units = {temperature: "°C", humidity: "%", pressure: "hPa", power: "W", voltage: "V", current: "A", energy: "kWh", battery: "%"};
      Object.entries(n.eps).filter(([e]) => acc.d.endpoint === undefined || Number(e) === acc.d.endpoint).forEach(([e, list]) => list.forEach((k) => { const many = Object.values(n.eps).flat().filter((x) => x === k).length > 1;
        const addr = {device: path, measurement: k, ...(many ? {endpoint: Number(e)} : {})}, dt = ["on_off", "contact"].includes(k) ? "bool" : "float";
        items.push(v(`${path}/${k}/${e}`, `${k}${many ? ` (endpoint ${e})` : ""}`, addr, dt, {sample: smp({address: addr, data_type: dt}), ...(units[k] ? {unit: units[k]} : {})})); }));
      if (n.battery) items.push(v(`${path}/battery/0`, "battery", {device: path, measurement: "battery"}, "float", {sample: String(n.battery), unit: "%"}));
      ["online", "vendor", "product", "software_version", "last_update_s"].forEach((k) => { const dt = k === "online" ? "bool" : k === "last_update_s" ? "float" : "string";
        items.push(v(`${path}/metric/${k}`, k, {device: path, metric: k}, dt, {sample: smp({address: {device: path, metric: k}, data_type: dt})})); });
    }
    return {items};
  }
  function validateWl(cfg, e) {
    const c = cfg.connection || {}, t = cfg.type, ds = c.devices || [], ids = new Set(ds.map((d) => d.id));
    if (t === "lorawan") {
      if (c.source === "semtech_udp" && !(c.semtech_udp?.allowed_senders || []).length) e.push("connection/semtech_udp: allowed_senders is required (spec 2 rule 4)");
      if (c.source !== "semtech_udp" && !c.broker_url) e.push("connection: broker_url is required for ChirpStack and The Things Stack");
      ds.forEach((d, i) => { if (c.source === "semtech_udp" ? !/^[0-9A-Fa-f]{8}$/.test(d.dev_addr || "") : !/^[0-9A-Fa-f]{16}$/.test(d.dev_eui || "")) e.push(`connection/devices/${i}: ${c.source === "semtech_udp" ? "dev_addr (8 hex)" : "dev_eui (16 hex)"} is required`);
        if (c.source === "semtech_udp" && d.decoder && d.decoder !== "none" && d.app_s_key_ref === undefined) e.push(`connection/devices/${d.id}: decoding uplinks from a gateway needs app_s_key_ref`); });
    }
    if (t === "zigbee") ds.forEach((d, i) => { if (c.source === "deconz" ? !d.mac : !(d.friendly_name || d.ieee_address)) e.push(`connection/devices/${i}: ${c.source === "deconz" ? "mac" : "friendly_name or ieee_address"} is required`); });
    if (t === "ble") { if (!(c.gateways || []).length) e.push("connection/gateways: at least one gateway is required");
      ds.forEach((d) => { if (["mac", "ibeacon", "eddystone"].filter((k) => d[k]).length !== 1) e.push(`connection/devices/${d.id}: give exactly one of mac, ibeacon or eddystone`); }); }
    if (t === "matter") { const seen = new Set(); ds.forEach((d) => { const k = `${d.node_id}/${d.endpoint ?? ""}`; if (seen.has(k)) e.push("connection/devices: a node_id is given twice (give each bridged device its endpoint)"); seen.add(k); }); }
    (cfg.points || []).forEach((p) => { const a = p.address || {};
      if (a.device !== undefined && !ids.has(a.device)) e.push(`${p.tag_id}: no device '${a.device}' in the connection`);
      if (a.thread !== undefined && !c.otbr) e.push(`${p.tag_id}: Thread values need connection.otbr (the border router's REST API)`);
      if (t === "lorawan" && a.gateway !== undefined && c.source !== "semtech_udp") e.push(`${p.tag_id}: gateway metrics come from a packet forwarder (source semtech_udp)`); });
  }

  // ------------------------------------------------------------------ vehicles, marine & fleet: a genset CAN bus (J1939, CANopen, DBC signals), a supply vessel's NMEA 2000
  // network, an AIS receiver at Port Said and two Teltonika trackers in Cairo (same devices as run_demo.py)
  const VM_TYPES = ["can", "nmea2000", "ais", "teltonika"];
  const VMSIM = {canet: {host: "10.70.1.20", port: 4001}, ydwg: {host: "10.80.0.10", port: 1457}, ais: {host: "10.80.0.5", port: 5631}, tel: 5027,
    trackers: {"356307042441013": {name: "Truck 07", codec: "8E", route: [[30.0131, 31.2089], [30.0444, 31.2357], [30.0626, 31.2497], [30.0870, 31.3241], [30.1219, 31.4061], [30.0566, 31.4913], [29.9668, 31.2502]]},
      "356307042441021": {name: "Van 12", codec: "8", route: [[29.9602, 31.2569], [29.9792, 31.2804], [30.0071, 31.3155], [30.0298, 31.4002], [30.0500, 31.4700]]}},
    stranger: "356307042449999"};
  const vt = (ms) => ms / 1000;
  const J1939_MOCK = {190: ["Engine speed", "rpm", "61444 EEC1", (t) => r(1500 + 6 * Math.sin(t / 7) + rnd(-1, 1), 3)], 92: ["Engine percent load at current speed", "%", "61443 EEC2", (t) => Math.round(63 + 6 * Math.sin(t / 40))],
    513: ["Actual engine percent torque", "%", "61444 EEC1", (t) => Math.round(61 + 6 * Math.sin(t / 40))], 91: ["Accelerator pedal position 1", "%", "61443 EEC2", (t) => r(48 + 4 * Math.sin(t / 40), 1)],
    110: ["Engine coolant temperature", "°C", "65262 ET1", (t) => Math.round(84 + 2 * Math.sin(t / 300))], 175: ["Engine oil temperature 1", "°C", "65262 ET1", (t) => r(96 + 1.5 * Math.sin(t / 300), 2)],
    100: ["Engine oil pressure", "kPa", "65263 EFL/P1", (t) => 420 + 4 * Math.round(2 * Math.sin(t / 60))], 94: ["Engine fuel delivery pressure", "kPa", "65263 EFL/P1", () => 352],
    183: ["Engine fuel rate", "L/h", "65266 LFE", (t) => r(62 + 5 * Math.sin(t / 40), 2)], 96: ["Fuel level 1", "%", "65276 DD", (t) => r(71 - (t % 86400) / 8640, 1)],
    168: ["Battery potential / power input 1", "V", "65271 VEP1", (t) => r(27.6 + 0.1 * Math.sin(t / 90), 2)], 102: ["Intake manifold 1 pressure", "kPa", "65270 IC1", (t) => Math.round(180 + 10 * Math.sin(t / 40))],
    105: ["Intake manifold 1 temperature", "°C", "65270 IC1", () => 48], 108: ["Barometric pressure", "kPa", "65269 AMB", () => 101], 171: ["Ambient air temperature", "°C", "65269 AMB", (t) => r(31 + 2 * Math.sin(t / 3600), 2)],
    2436: ["Generator average AC frequency", "Hz", "65030 GAAC", (t) => r(50 + 0.02 * Math.sin(t / 5), 3)], 2440: ["Generator average line-line AC RMS voltage", "V", "65030 GAAC", (t) => Math.round(400 + 2 * Math.sin(t / 9))],
    2441: ["Generator average line-neutral AC RMS voltage", "V", "65030 GAAC", (t) => Math.round(231 + Math.sin(t / 9))], 2448: ["Generator average AC RMS current", "A", "65030 GAAC", (t) => Math.round(260 + 25 * Math.sin(t / 40))],
    2452: ["Generator total real power", "W", "65029 GTACP", (t) => Math.round(180000 + 17000 * Math.sin(t / 40))], 2456: ["Generator total apparent power", "VA", "65029 GTACP", (t) => Math.round(196000 + 18000 * Math.sin(t / 40))],
    247: ["Engine total hours of operation", "h", "65253 HOURS", (t) => r(12450.35 + (t - 1764547200) / 3600, 2), 65253], 250: ["Engine total fuel used", "L", "65257 LFC", (t) => r(812345.5 + (t - 1764547200) * 62 / 3600, 1), 65257]};
  const DM1_MOCK = {active_count: 2, dtcs: "SPN 3216 FMI 4 ×1; SPN 111 FMI 18 ×3", lamp_mil: false, lamp_red: false, lamp_amber: true, lamp_protect: false};
  const CO_OD = {"1000.0": ["Device type", "u32", "0x000F0191"], "1001.0": ["Error register", "u8", 0], "1008.0": ["Manufacturer device name", "string", "Opcare IO-8 simulated node"],
    "1009.0": ["Manufacturer hardware version", "string", "HW 2.1"], "100A.0": ["Manufacturer software version", "string", "FW 4.3.7"], "1017.0": ["Producer heartbeat time", "u16", 1000],
    "1018.1": ["Identity · vendor ID", "u32", "0x000004F1"], "1018.2": ["Identity · product code", "u32", "0x00010008"], "1018.3": ["Identity · revision", "u32", "0x00020001"], "1018.4": ["Identity · serial number", "u32", 26120531],
    "2001.0": ["Pump run hours", "u32", (t) => Math.floor(48211 + (t - 1764547200) / 3600)], "2002.0": ["Pump starts", "u32", (t) => 9120 + Math.floor((t - 1764547200) / 1800)], "2100.0": ["Panel temperature ×10", "i16", (t) => Math.round(345 + 15 * Math.sin(t / 600))]};
  const CO_TPDO = [[1, 0, 16, "Analog input 1 (0x6401:1)", (t) => Math.round(12000 + 800 * Math.sin(t / 30))], [1, 16, 16, "Analog input 2 (0x6401:2)", (t) => Math.round(4100 + 200 * Math.sin(t / 50))],
    [1, 32, 16, "Digital inputs (0x6000:1)", (t) => (Math.floor(t / 20) % 2 ? 0x05 : 0x04)], [2, 0, 32, "Pump run hours (0x2001)", (t) => Math.floor(48211 + (t - 1764547200) / 3600)], [2, 32, 32, "Pump starts (0x2002)", (t) => 9120 + Math.floor((t - 1764547200) / 1800)]];
  const BODY = {1000: {BatterySoc: (t) => r(76 + 4 * Math.sin(t / 900), 1), VehicleSpeed: () => 0, CabinTemp: (t) => Math.round(24 + Math.sin(t / 600)), DoorOpen: (t) => (Math.floor(t / 120) % 5 === 0 ? 1 : 0), Odometer: () => 48211.7},
    [0x18FF50E5]: {Page: (t) => 1 + Math.floor(t) % 2, PumpPressure: (t) => r(182 + 6 * Math.sin(t / 30), 1), OilTemp: (t) => Math.round(58 + 3 * Math.sin(t / 400)), ValveCurrent: (t) => Math.round(820 + 40 * Math.sin(t / 25))}};
  const BODY_SIG = {"1000:0": "BatterySoc", "1000:15": "VehicleSpeed", "1000:24": "CabinTemp", "1000:32": "DoorOpen", "1000:47": "Odometer", [`${0x18FF50E5}:8:1`]: "PumpPressure", [`${0x18FF50E5}:24:1`]: "OilTemp", [`${0x18FF50E5}:8:2`]: "ValveCurrent"};
  function dbcParse(text) {
    const out = [], cm = {};
    let msg = null;
    for (const m of text.matchAll(/^CM_ SG_ (\d+) (\w+) "([^"]*)"/gm)) cm[`${m[1]}/${m[2]}`] = m[3];
    for (const line of text.split(/\r?\n/)) {
      let m = /^BO_ (\d+) (\w+)\s*:/.exec(line);
      if (m) { msg = {id: Number(m[1]), name: m[2]}; continue; }
      m = /^\s+SG_ (\w+)\s*(M|m\d+)?\s*:\s*(\d+)\|(\d+)@([01])([+-])\s*\(([^,]+),([^)]+)\)\s*\[[^\]]*\]\s*"([^"]*)"/.exec(line);
      if (!m || !msg) continue;
      const ext = msg.id >= 0x80000000, id = ext ? msg.id - 0x80000000 : msg.id;
      out.push({msg, name: m[1], mux: m[2], start: Number(m[3]), len: Number(m[4]), bo: m[5] === "1" ? "little_endian" : "big_endian", signed: m[6] === "-", factor: Number(m[7]), offset: Number(m[8]), unit: m[9], id, ext, comment: cm[`${msg.id}/${m[1]}`]});
    }
    const muxer = (s) => out.find((x) => x.msg === s.msg && x.mux === "M");
    return out.filter((s) => s.mux !== "M").map((s) => ({...s, muxer: s.mux ? muxer(s) : null, muxValue: s.mux ? Number(s.mux.slice(1)) : undefined}));
  }
  const N2K_MOCK = {126992: ["System time", 3, {date: (ms) => iso(ms).slice(0, 10), time: (ms) => iso(ms).slice(11, 19)}],
    127250: ["Vessel heading", 40, {heading: (t) => r(236 + 2 * Math.sin(t / 60), 1), deviation: () => 0, variation: () => 4.6}],
    127257: ["Attitude", 40, {yaw: (t) => r(236 + 2 * Math.sin(t / 60), 1), pitch: (t) => r(1.2 * Math.sin(t / 4), 1), roll: (t) => r(3.5 * Math.sin(t / 6), 1)}],
    127488: ["Engine parameters, rapid update", 10, {speed: (t, i) => r(1650 + (i ? -12 : 8) + 10 * Math.sin(t / 9 + i), 2), boost_pressure: (t, i) => 180 + 2 * i, tilt_trim: () => 0}, [0, 1]],
    127489: ["Engine parameters, dynamic", 10, {oil_pressure: (t, i) => 418 + 6 * i, oil_temperature: (t, i) => r(96.45 - i, 2), temperature: (t, i) => r(83.4 + i, 1), alternator_potential: () => 28.2,
      fuel_rate: (t, i) => r(62.5 + 3 * Math.sin(t / 40) - i, 1), total_hours: (t, i) => r(8135.5 + i * 7.25 + (t - 1764547200) / 3600, 3), coolant_pressure: () => 120, fuel_pressure: () => 350, load: (t) => Math.round(68 + 5 * Math.sin(t / 40)), torque: (t) => Math.round(64 + 5 * Math.sin(t / 40))}, [0, 1]],
    127505: ["Fluid level", 21, {level: (t, i) => [r(82 - (t % 86400) / 4320, 2), r(64.5 - (t % 86400) / 2880, 2), 31.0][i], capacity: (t, i) => [12000, 45000, 6000][i], fluid_type: (t, i) => ["fresh water", "fuel", "waste water"][i]}, [0, 1, 2]],
    127508: ["Battery status", 30, {voltage: (t, i) => r((i ? 13.4 : 26.8) + 0.1 * Math.sin(t / 90), 2), current: (t, i) => r((i ? 2.1 : -14.5) + Math.sin(t / 20), 1), temperature: () => 29.5}, [0, 1]],
    128259: ["Speed", 40, {speed_water: (t) => r(5.8 + 0.3 * Math.sin(t / 30), 2), speed_ground: (t) => r(6.1 + 0.3 * Math.sin(t / 30), 2)}],
    128267: ["Water depth", 40, {depth: (t) => r(18.4 + 1.6 * Math.sin(t / 120), 2), offset: () => -0.8}],
    129025: ["Position, rapid update", 3, {latitude: (t) => r(31.2650 + 0.004 * Math.sin(t / 900), 7), longitude: (t) => r(32.3190 + 0.006 * Math.cos(t / 900), 7)}],
    129026: ["COG & SOG, rapid update", 3, {cog: (t) => r(236 + 3 * Math.sin(t / 60), 1), sog: (t) => r(6.1 + 0.3 * Math.sin(t / 30), 2)}],
    129029: ["GNSS position data", 3, {latitude: (t) => r(31.2650 + 0.004 * Math.sin(t / 900), 7), longitude: (t) => r(32.3190 + 0.006 * Math.cos(t / 900), 7), altitude: () => 12.4, satellites: () => 11, hdop: () => 0.8, pdop: () => 1.4, method: () => "GNSS fix"}],
    130306: ["Wind data", 40, {wind_speed: (t) => r(7.2 + 1.5 * Math.sin(t / 25), 2), wind_angle: (t) => r(318 + 8 * Math.sin(t / 40), 1), reference: () => "apparent"}],
    130310: ["Environmental parameters", 40, {water_temperature: () => 21.6, air_temperature: (t) => r(24 + Math.sin(t / 3600), 1), pressure: () => 1013.2}],
    130312: ["Temperature", 21, {temperature: (t, i) => [r(4.2 + 0.3 * Math.sin(t / 300), 1), r(-18.5 + 0.4 * Math.sin(t / 300), 1)][i], set_temperature: (t, i) => [4, -18][i], source: (t, i) => ["refrigeration", "freezer"][i]}, [0, 1]]};
  const N2K_UNITS = {speed: "rpm", boost_pressure: "kPa", oil_pressure: "kPa", oil_temperature: "°C", temperature: "°C", alternator_potential: "V", fuel_rate: "L/h", total_hours: "h", coolant_pressure: "kPa", fuel_pressure: "kPa",
    load: "%", torque: "%", level: "%", capacity: "L", voltage: "V", current: "A", heading: "°", deviation: "°", variation: "°", yaw: "°", pitch: "°", roll: "°", speed_water: "kn", speed_ground: "kn", depth: "m", offset: "m",
    latitude: "°", longitude: "°", cog: "°", sog: "kn", altitude: "m", wind_speed: "m/s", wind_angle: "°", water_temperature: "°C", air_temperature: "°C", pressure: "hPa", set_temperature: "°C"};
  const N2K_DEVS = {3: ["Opcare GNSS-20 (sim)", "navigation"], 10: ["Opcare twin engine gateway (sim)", "propulsion"], 21: ["Opcare tank sensor (sim)", "instrumentation / general systems"],
    30: ["Opcare battery monitor (sim)", "electrical generation"], 40: ["Opcare multisensor (sim)", "external environment"]};
  const AIS_SHIPS = [{mmsi: 622123456, name: "OPCARE PIONEER", cls: "A", type: "tanker", status: "under way using engine", lat: 31.3150, lon: 32.2725, sog: 11.5, cog: 236.3, hdg: 236, dest: "PORT SAID EAST", cs: "SUFG2", imo: 9876543, draught: 9.8, len: 180, beam: 30, eta: "12-07 14:30"},
    {mmsi: 636091234, name: "NILE STAR", cls: "A", type: "cargo", status: "under way using engine", lat: 31.3524, lon: 32.2744, sog: 13.2, cog: 182.0, hdg: 181, dest: "EGPSE", cs: "D5AB7", imo: 9654321, draught: 11.2, len: 229, beam: 32, eta: "12-06 22:00"},
    {mmsi: 538007788, name: "ATLAS SPIRIT", cls: "A", type: "tanker", status: "moored", lat: 31.3254, lon: 32.2715, sog: 0, cog: 0, hdg: 90, dest: "SUEZ CANAL N", cs: "V7XY9", imo: 9512345, draught: 14.1, len: 250, beam: 44, eta: "12-08 06:00"},
    {mmsi: 622001122, name: "MARINER 7", cls: "A", type: "tug", status: "under way using engine", lat: 31.3145, lon: 32.2935, sog: 7.1, cog: 300.0, hdg: 298, dest: "PORT SAID", cs: "SUMR7", imo: 9400123, draught: 4.5, len: 32, beam: 11, eta: "12-06 18:00"},
    {mmsi: 622999001, name: "SEA BREEZE", cls: "B", type: "pleasure craft", lat: 31.3454, lon: 32.2613, sog: 6.1, cog: 45.0, hdg: 44, cs: "SU1234", len: 14, beam: 4},
    {mmsi: 992626012, name: "PSE BUOY 12", cls: "aid to navigation", lat: 31.2710, lon: 32.3200},
    {mmsi: 2622001, cls: "base station", lat: 31.2589, lon: 32.3049}];
  function aisShip(s, ms) {
    const t = vt(ms) % 3600, k = s.sog ? (s.sog * 1852 / 3600) * t / 111320 : 0, rad = (s.cog || 0) * Math.PI / 180;
    return {...s, lat: r(s.lat + k * Math.cos(rad) * 0.05, 6), lon: r(s.lon + k * Math.sin(rad) * 0.05 / Math.cos(s.lat * Math.PI / 180), 6)};
  }
  const AIS_FIELDS_MOCK = [["latitude", "Latitude", "float", "°", (s) => s.lat], ["longitude", "Longitude", "float", "°", (s) => s.lon], ["sog", "Speed over ground", "float", "kn", (s) => s.sog],
    ["cog", "Course over ground", "float", "°", (s) => s.cog], ["heading", "True heading", "int", "°", (s) => s.hdg], ["rot", "Rate of turn", "float", "°/min", (s) => (s.cls === "A" ? 0 : undefined)],
    ["nav_status", "Navigational status", "string", "", (s) => s.status], ["name", "Name", "string", "", (s) => s.name], ["callsign", "Call sign", "string", "", (s) => s.cs], ["imo", "IMO number", "int", "", (s) => s.imo],
    ["ship_type", "Ship type", "string", "", (s) => s.type], ["destination", "Destination", "string", "", (s) => s.dest], ["eta", "ETA (month-day hour:minute UTC)", "string", "", (s) => s.eta],
    ["draught", "Draught", "float", "m", (s) => s.draught], ["length", "Length", "float", "m", (s) => s.len], ["beam", "Beam", "float", "m", (s) => s.beam], ["class", "AIS class", "string", "", (s) => s.cls]];
  const TEL_IO_MOCK = {239: ["Ignition", "", "bool"], 240: ["Movement", "", "bool"], 21: ["GSM signal", "", "int"], 69: ["GNSS status", "", "int"], 66: ["External voltage", "V", "float"], 67: ["Battery voltage", "V", "float"],
    68: ["Battery current", "A", "float"], 16: ["Total odometer", "km", "float"], 24: ["Speed", "km/h", "int"], 72: ["Dallas temperature 1", "°C", "float"], 89: ["Fuel level (CAN)", "%", "int"], 85: ["Engine RPM (CAN)", "rpm", "int"],
    110: ["Fuel rate (CAN)", "L/h", "float"], 83: ["Fuel consumed (CAN)", "L", "float"], 113: ["Battery level", "%", "int"]};
  function telRecord(imei, ms) {
    const tr = VMSIM.trackers[imei], period = 60e3, ts = Math.floor(ms / period) * period, t = ts / 1000, route = tr.route, leg = (t / 240) % (route.length - 1), i = Math.floor(leg), f = leg - i;
    const [a, b] = [route[i], route[i + 1]], moving = Math.floor(t / 1800) % 4 !== 3, speed = moving ? Math.round(48 + 18 * Math.sin(t / 300)) : 0;
    const ang = Math.round((Math.atan2(b[1] - a[1], b[0] - a[0]) * 180 / Math.PI + 360) % 360), truck = tr.codec === "8E";
    return {ts, gps: {latitude: r(a[0] + (b[0] - a[0]) * f, 7), longitude: r(a[1] + (b[1] - a[1]) * f, 7), altitude: 74, angle: ang, satellites: 13, speed},
      io: {239: moving ? 1 : 0, 240: speed > 0 ? 1 : 0, 21: 4, 69: 1, 66: r(truck ? 28.1 : 14.2, 3), 67: 4.05, 68: 0, 16: r((truck ? 187430 : 64210) + (t - 1764547200) / 90, 1), 24: speed,
        ...(truck ? {72: r(4.5 + 0.5 * Math.sin(t / 900), 1), 89: Math.round(62 - (t % 86400) / 2880), 85: moving ? Math.round(1350 + 200 * Math.sin(t / 300)) : 600, 110: r(moving ? 21.5 : 2.1, 1), 83: r(122400 + (t - 1764547200) / 200, 1)} : {113: 100})}};
  }
  function vmAccess(cfg, d) {
    const c = cfg.connection || {};
    const at = (want, label) => {
      if (c.adapter === "socketcan") return {error: {code: "CONN_REFUSED", message: `SocketCAN interface ${c.interface || "?"}: no such device on this edge node (in this demo the bus is behind ${label} ${want.host}:${want.port})`}};
      if ((c.transport || (c.adapter === "actisense" ? "serial" : "tcp")) === "serial") return {error: {code: "CONN_REFUSED", message: `${c.serial?.device || "serial port"}: no such port (in this demo: ${label} ${want.host}:${want.port})`}};
      if (c.host !== want.host || Number(c.port) !== want.port) return {error: {code: c.transport === "udp" ? "TIMEOUT" : "CONN_REFUSED", message: `${c.host || "?"}:${c.port || "?"}: ${c.transport === "udp" ? "no datagram in 3 s" : "connection refused"} (in this demo: ${label} ${want.host}:${want.port})`}};
      return {};
    };
    if (cfg.type === "can") {
      const e = c.adapter !== "canet" && c.adapter !== "slcan" && c.adapter !== "ydraw" && c.adapter !== "socketcan" ? {} : c.adapter === "canet" || c.adapter === "socketcan" ? at(VMSIM.canet, "the CAN-to-Ethernet gateway")
        : {error: {code: "PROTOCOL_ERROR", message: `the device at ${c.host || "?"}:${c.port || "?"} does not answer as ${c.adapter === "slcan" ? "an SLCAN adapter" : "a YDWG"} (in this demo: CAN-to-Ethernet gateway ${VMSIM.canet.host}:${VMSIM.canet.port})`}};
      if (e.error || !d) return e;
      const k = d.kind || "j1939";
      if (k === "j1939" && d.source_address !== undefined && ![0, 23, 229].includes(Number(d.source_address))) return {error: {code: "TIMEOUT", message: `nothing heard from source address ${d.source_address} in 3 s (heard: 0, 23, 229)`}};
      if (k === "canopen" && Number(d.node_id) !== 5) return {error: {code: "TIMEOUT", message: `no heartbeat from node ${d.node_id} in 3 s (heard: node 5)`}};
      return {kind: k, sa: d.source_address === undefined ? 0 : Number(d.source_address)};
    }
    if (cfg.type === "nmea2000") return c.adapter === "ydraw" ? at(VMSIM.ydwg, "the YDWG-02") : {error: {code: c.adapter === "socketcan" ? "CONN_REFUSED" : "PROTOCOL_ERROR",
      message: c.adapter === "socketcan" ? `SocketCAN interface ${c.interface || "?"}: no such device (in this demo: YDWG-02 RAW ${VMSIM.ydwg.host}:${VMSIM.ydwg.port})` : `no ${c.adapter} gateway answers there (in this demo: YDWG-02 RAW ${VMSIM.ydwg.host}:${VMSIM.ydwg.port})`}};
    if (cfg.type === "ais") {
      const m = c.mode || "client";
      if (m === "serial") return {error: {code: "CONN_REFUSED", message: `${c.serial?.device || "serial port"}: no such port (in this demo the receiver is on TCP ${VMSIM.ais.host}:${VMSIM.ais.port})`}};
      if (m === "udp") return (c.allowed_senders || []).includes(VMSIM.ais.host) ? {} : {error: {code: "TIMEOUT", message: `no AIS sentence in 10 s (the receiver ${VMSIM.ais.host} sends to UDP ${c.bind_port}; add it to the accepted addresses)`}};
      if (c.host !== VMSIM.ais.host || Number(c.port) !== VMSIM.ais.port) return {error: {code: "CONN_REFUSED", message: `${c.host || "?"}:${c.port || "?"}: connection refused (in this demo: ${VMSIM.ais.host}:${VMSIM.ais.port})`}};
      if (!d || d.kind === "receiver") return {};
      const s = AIS_SHIPS.find((x) => x.mmsi === Number(d.mmsi));
      return s ? {ship: s} : {error: {code: "TIMEOUT", message: `MMSI ${d.mmsi} not heard in 10 s (${AIS_SHIPS.length} other stations heard)`}};
    }
    if (Number(c.bind_port ?? 5027) !== VMSIM.tel) return {error: {code: "TIMEOUT", message: `no tracker connected to port ${c.bind_port} in 5 s (in this demo the trackers send to ${VMSIM.tel})`}};
    if (!d) return {};
    return VMSIM.trackers[d.imei] ? {imei: d.imei} : {error: {code: "TIMEOUT", message: `IMEI ${d.imei || "?"} has not connected (connected: ${Object.keys(VMSIM.trackers).join(", ")})`}};
  }
  const vmDevices = (cfg) => cfg.type === "nmea2000" ? [{id: "network"}] : cfg.connection.devices || [];
  const vmDevOf = (cfg, p) => cfg.type === "nmea2000" ? "network" : p.address?.device;
  function n2kVal(a, ms) {
    const pg = N2K_MOCK[a.pgn];
    if (!pg || !(a.field in pg[2])) return undefined;
    let inst = pg[3] ? (a.instance ?? pg[3][0]) : 0;
    if (a.match?.fluid_type) inst = pg[3].find((i) => pg[2].fluid_type(0, i) === a.match.fluid_type) ?? -1;
    if (pg[3] && !pg[3].includes(inst)) return undefined;
    if (a.source !== undefined && Number(a.source) !== pg[1]) return undefined;
    return pg[2][a.field](a.pgn === 126992 ? ms : vt(ms), inst);
  }
  function canSignal(a, t) {
    const sig = BODY_SIG[`${a.can_id}:${a.start_bit}${a.mux_value !== undefined ? `:${a.mux_value}` : ""}`], m = BODY[a.can_id];
    if (!m || !sig) return undefined;
    if (a.mux_value !== undefined && m.Page(t) !== a.mux_value) return m[sig](t - 1);
    return m[sig](t);
  }
  function vmValue(cfg, p, ms) {
    const a = p.address || {}, t = vt(ms), c = cfg.connection, ds = c.devices || [];
    const d = ds.find((x) => x.id === a.device), acc = vmAccess(cfg, cfg.type === "nmea2000" ? null : d);
    if (acc.error) return {v: null, q: 8, f: ["NOT_HEARD"]};
    let x;
    if (cfg.type === "can") {
      if (acc.kind === "j1939") {
        if ("dm1" in a) x = acc.sa === 0 ? DM1_MOCK[a.dm1] : a.dm1 === "active_count" ? 0 : a.dm1 === "dtcs" ? "" : false;
        else if ("spn" in a) { const s = J1939_MOCK[a.spn]; x = acc.sa === 0 && s && (!s[4] || (c.request_pgns || []).some((q) => q.pgn === s[4])) ? s[3](t) : acc.sa === 23 && a.spn === 96 ? J1939_MOCK[96][3](t) : undefined; }
        else x = undefined;
      } else if (acc.kind === "canopen") {
        if (a.field === "state") x = "operational";
        else if ("pdo" in a) { const m = CO_TPDO.find(([n, sb]) => n === a.pdo && sb === a.start_bit); x = m ? m[4](t) : undefined; }
        else { const o = CO_OD[`${hex4(a.index)}.${a.subindex ?? 0}`]; x = o ? (typeof o[2] === "function" ? o[2](t) : typeof o[2] === "string" && o[2].startsWith("0x") ? parseInt(o[2], 16) : o[2]) : undefined;
          if (o === undefined) return {v: null, q: 4, f: ["NOT_FOUND"]}; }
      } else x = canSignal(a, t);
    } else if (cfg.type === "nmea2000") x = n2kVal(a, ms);
    else if (cfg.type === "ais") {
      if (d?.kind === "receiver") x = {vessels: AIS_SHIPS.length, messages_per_min: Math.round(214 + 12 * Math.sin(t / 60)), bad_sentences: 0}[a.field];
      else { const s = aisShip(acc.ship, ms); x = AIS_FIELDS_MOCK.find(([f]) => f === a.field)?.[4](s); }
    } else {
      const rec = telRecord(acc.imei, ms);
      x = "field" in a ? rec.gps[a.field] : rec.io[a.io];
      if (x !== undefined && "io" in a) x = TEL_IO_MOCK[a.io]?.[2] === "bool" ? Boolean(x) : x;
    }
    if (x === undefined || x === null) return {v: null, q: 8, f: [cfg.type === "teltonika" ? "NOT_REPORTED" : "NOT_HEARD"]};
    if (p.data_type === "string") return {v: String(x), q: 192};
    if (p.data_type === "bool") return {v: Boolean(x), q: 192};
    if (typeof x === "string") return {v: null, q: 4, f: ["TYPE_MISMATCH"]};
    const v = scale(p, Number(x));
    return {v: p.data_type === "int" ? Math.round(v) : v, q: 192};
  }
  const hex4 = (n) => (Number(n) || 0).toString(16).toUpperCase().padStart(4, "0");
  async function vmTest(cfg) {
    const c = cfg.connection, ms = now(), t = vt(ms);
    await sleep(cfg.type === "ais" ? 3000 : cfg.type === "teltonika" ? 1800 : rnd(1200, 1800));
    return {devices: vmDevices(cfg).map((d) => {
      const acc = vmAccess(cfg, cfg.type === "nmea2000" ? null : d);
      if (acc.error) return {id: d.id, ok: false, latency_ms: /TIMEOUT/.test(acc.error.code) ? 3000 : r(rnd(3, 30), 1), error: acc.error};
      if (cfg.type === "can") {
        if (acc.kind === "j1939") return {id: d.id, ok: true, latency_ms: 3001.2, info: acc.sa === 0 ? {pgns: 11, known: ["EEC2", "EEC1", "GTACP", "GAAC", "DM1", "ET1", "EFL/P1", "LFE", "AMB", "IC1", "VEP1"], active_dtcs: 2, lamps: "amber"}
          : {pgns: 1, known: acc.sa === 23 ? ["DD"] : [], active_dtcs: 0}};
        if (acc.kind === "canopen") return {id: d.id, ok: true, latency_ms: 1004.3, info: {state: "operational", tpdos: ["0x185", "0x285"], name: "Opcare IO-8 simulated node", vendor_id: "0x000004F1", product_code: "0x00010008"}};
        const ids = new Set((cfg.points || []).filter((p) => p.address?.device === d.id).map((p) => p.address.can_id));
        return {id: d.id, ok: true, latency_ms: 3000.8, info: {frames: Math.round(rnd(1180, 1240)), identifiers_configured: ids.size, identifiers_heard: [...ids].filter((i) => BODY[i]).length}};
      }
      if (cfg.type === "nmea2000") { const want = [...new Set((cfg.points || []).map((p) => p.address?.pgn))];
        return {id: "network", ok: true, latency_ms: 4001.7, info: {messages: Math.round(rnd(300, 330)), devices: 5, pgns: Object.keys(N2K_MOCK).length + 2, known: Object.values(N2K_MOCK).slice(0, 6).map((x) => x[0]),
          not_heard: want.filter((p) => p && !N2K_MOCK[p]).map(String)}}; }
      if (cfg.type === "ais") { if (d.kind === "receiver") return {id: d.id, ok: true, latency_ms: 10001.8, info: {sentences: Math.round(rnd(240, 260)), messages: 221, vessels: AIS_SHIPS.length, bad_checksum: 0, peer: VMSIM.ais.host}};
        const s = aisShip(acc.ship, ms);
        return {id: d.id, ok: true, latency_ms: r(rnd(800, 6000), 1), info: {name: s.name, class: s.cls, ship_type: s.type, latitude: s.lat, longitude: s.lon, ...(s.sog !== undefined ? {sog: s.sog} : {}), ...(s.dest ? {destination: s.dest} : {})}}; }
      const rec = telRecord(acc.imei, ms);
      return {id: d.id, ok: true, latency_ms: 1800, info: {last_record: iso(rec.ts), latitude: rec.gps.latitude, longitude: rec.gps.longitude, speed: rec.gps.speed, satellites: rec.gps.satellites,
        io_elements: Object.keys(rec.io).length, codec: VMSIM.trackers[acc.imei].codec, peer: acc.imei.endsWith("13") ? "10.64.12.7" : "10.64.20.31"}};
    })};
  }
  function vmBrowse(cfg, args) {
    const c = cfg.connection || {}, ds = c.devices || [], path = String(args.path || ""), ms = now(), t = vt(ms);
    const top = vmAccess(cfg, null);
    if (top.error && !(cfg.type === "can" && path === "dbc")) return {error: top.error};
    if (cfg.type === "can") {
      if (!path) return {items: [...ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {kind: d.kind || "j1939", ...(d.source_address !== undefined ? {source_address: d.source_address} : {}), ...(d.node_id ? {node_id: d.node_id} : {})}})),
        {path: "heard", name: "Everything heard on the bus (J1939 sources, CANopen nodes, identifiers)", kind: "folder", has_children: true}]};
      if (path === "heard") return {items: [
        {path: "heard/sa0", name: "J1939 source address 0 (0x00)", kind: "folder", has_children: false, info: {found: true, known: true, pgns: 11, messages: "EEC2, EEC1, GTACP, GAAC, DM1, ET1, EFL/P1, LFE, AMB, IC1"}, device_entry: {id: "ecu-0", name: "ECU at source address 0", kind: "j1939", source_address: 0}},
        {path: "heard/sa23", name: "J1939 source address 23 (0x17)", kind: "folder", has_children: false, info: {found: true, known: false, pgns: 1, messages: "DD"}, device_entry: {id: "ecu-23", name: "ECU at source address 23", kind: "j1939", source_address: 23}},
        {path: "heard/sa229", name: "J1939 source address 229 (0xE5)", kind: "folder", has_children: false, info: {found: true, known: false, pgns: 1, messages: "proprietary B 0xFF50"}, device_entry: {id: "ecu-229", name: "ECU at source address 229", kind: "j1939", source_address: 229}},
        {path: "heard/node5", name: "CANopen node 5 (operational)", kind: "folder", has_children: false, info: {found: true, known: true, state: "operational"}, device_entry: {id: "node-5", name: "CANopen node 5", kind: "canopen", node_id: 5}},
        {path: "heard/std", name: "1 other 11-bit identifier(s): 0x3E8", kind: "object", has_children: false, info: {frames: Math.round(rnd(38, 42))}}]};
      if (path === "dbc") {
        const sigs = dbcParse(String(args.dbc || ""));
        if (!sigs.length) return {error: {code: "CFG_INVALID", message: "no BO_ / SG_ definitions found: is this a DBC file?"}};
        const dev = ds.find((d) => d.kind === "frames")?.id || "signals";
        return {note: `${new Set(sigs.map((s) => s.msg.id)).size} message(s), ${sigs.length} signal(s)${ds.some((d) => d.kind === "frames") ? "" : " · add a 'CAN signals (DBC)' device for them in step 2"}`,
          items: sigs.map((s) => { const a = {device: dev, can_id: s.id, extended: s.ext, start_bit: s.start, length: s.len, byte_order: s.bo, signed: s.signed, factor: s.factor, offset: s.offset,
            ...(s.muxer ? {mux_start_bit: s.muxer.start, mux_length: s.muxer.len, mux_value: s.muxValue} : {})}, x = canSignal(a, t);
          return {path: `dbc/${s.msg.name}/${s.name}`, name: `${s.msg.name}.${s.name}`, kind: "variable", has_children: false, data_type: s.len === 1 ? "bool" : "float", address: a,
            info: {message: `0x${s.id.toString(16).toUpperCase()}${s.ext ? " (29-bit)" : ""}`, ...(s.unit ? {unit: s.unit === "degC" ? "°C" : s.unit} : {}), ...(s.comment ? {comment: s.comment} : {}),
              ...(s.muxer ? {multiplexed: `${s.muxer.name} = ${s.muxValue}`} : {}), ...(x !== undefined ? {sample: x} : {heard: false})}}; })};
      }
      const d = ds.find((x) => x.id === path), acc = vmAccess(cfg, d);
      if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
      if (acc.error) return {error: acc.error};
      if (acc.kind === "j1939") {
        if (acc.sa !== 0) return {items: acc.sa === 23 ? [{path: `${path}/spn96`, name: "SPN 96 · Fuel level 1", kind: "variable", has_children: false, data_type: "float", address: {device: path, spn: 96}, info: {unit: "%", sample: J1939_MOCK[96][3](t), pgn: "65276 DD"}}] : []};
        return {items: [...Object.entries(J1939_MOCK).map(([n, [name, unit, pgn, f, req]]) => ({path: `${path}/spn${n}`, name: `SPN ${n} · ${name}`, kind: "variable", has_children: false, data_type: "float",
          address: {device: path, spn: Number(n)}, info: {unit, pgn, ...(req && !(c.request_pgns || []).some((q) => q.pgn === req) ? {on_request: `add a request for PGN ${req}`} : {sample: f(t)})}})),
          ...Object.entries(DM1_MOCK).map(([k, v]) => ({path: `${path}/dm1/${k}`, name: `DM1 · ${k.replace(/_/g, " ")}`, kind: "variable", has_children: false, data_type: typeof v === "boolean" ? "bool" : typeof v === "number" ? "int" : "string",
            address: {device: path, dm1: k}, info: {sample: v, pgn: "65226 DM1"}}))]};
      }
      if (acc.kind === "canopen") return {items: [{path: `${path}/state`, name: "Node state (heartbeat)", kind: "variable", has_children: false, data_type: "string", address: {device: path, field: "state"}, info: {sample: "operational"}},
        ...CO_TPDO.map(([n, sb, len, name, f]) => ({path: `${path}/tpdo${n}/${sb}`, name: `TPDO${n} bits ${sb}-${sb + len - 1} · ${name}`, kind: "variable", has_children: false, data_type: "int",
          address: {device: path, pdo: n, start_bit: sb, length: len, signed: false}, info: {sample: f(t), cob_id: `0x${(n * 0x100 + 0x80 + 5).toString(16).toUpperCase()}`}})),
        ...Object.entries(CO_OD).map(([k, [name, kind, v]]) => { const [ix, sub] = k.split(".");
          return {path: `${path}/${k}`, name: `0x${ix}:${sub} · ${name}`, kind: "variable", has_children: false, data_type: kind === "string" ? "string" : "int",
            address: {device: path, index: parseInt(ix, 16), subindex: Number(sub), data_kind: kind}, info: {sample: typeof v === "function" ? v(t) : v, sdo: true}}; })]};
      return {items: Object.entries(BODY_SIG).filter(([k]) => (cfg.points || []).some((p) => p.address?.device === path && `${p.address.can_id}` === k.split(":")[0])).length ? [] : [],
        note: "Signals of a 'CAN signals' device come from a DBC file: use Import a DBC file, or add them by identifier and bits."};
    }
    if (cfg.type === "nmea2000") {
      if (!path) return {items: [{path: "pgns", name: "Data on the network (PGNs and their fields)", kind: "folder", has_children: true}, {path: "devices", name: "Devices on the network", kind: "folder", has_children: true}]};
      if (path === "devices") return {items: Object.entries(N2K_DEVS).map(([a, [n, cls]]) => ({path: `devices/${a}`, name: `${n} (address ${a})`, kind: "object", has_children: false,
        info: c.allow_requests ? {manufacturer: "Opcare (simulated)", class: cls, unique_number: 10000 + Number(a), software: "3.1.4", serial: `OPC-${String(a).padStart(3, "0")}-2026`,
          pgns: Object.entries(N2K_MOCK).filter(([, x]) => x[1] === Number(a)).map(([p]) => p).join(", ")} : {note: "name and product information need 'Ask devices for their name' in step 2"}}))};
      if (path === "pgns") return {items: Object.entries(N2K_MOCK).flatMap(([p, [name, src, f, inst]]) => (inst || [null]).map((i) => ({path: `pgn:${p}${i === null ? "" : `:${i}`}`,
        name: `${p} · ${name}${i === null ? "" : ` · instance ${i}`}${p === "127505" ? ` (${f.fluid_type(0, i)})` : ""}`, kind: "folder", has_children: true, info: {source: src}})))};
      const m = /^pgn:(\d+)(?::(\d+))?$/.exec(path);
      const pg = m && N2K_MOCK[m[1]];
      if (!pg) return {error: {code: "ADDR_INVALID", message: `nothing heard at ${path}`}};
      const inst = m[2] === undefined ? undefined : Number(m[2]);
      return {items: Object.keys(pg[2]).map((f) => { const a = {pgn: Number(m[1]), ...(inst !== undefined ? {instance: inst} : {}), field: f}, x = n2kVal(a, ms);
        return {path: `${path}/${f}`, name: f.replace(/_/g, " ").replace(/^./, (s) => s.toUpperCase()), kind: "variable", has_children: false, data_type: typeof x === "string" ? "string" : "float", address: a,
          info: {...(N2K_UNITS[f] ? {unit: N2K_UNITS[f]} : {}), sample: x}}; })};
    }
    if (cfg.type === "ais") {
      if (!path) {
        const known = new Set(ds.map((d) => Number(d.mmsi)));
        return {items: [...ds.map((d) => { const s = AIS_SHIPS.find((x) => x.mmsi === Number(d.mmsi)), sh = s && aisShip(s, ms);
            return {path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: d.kind === "receiver" ? {kind: "receiver"} : {kind: "vessel", mmsi: d.mmsi, ...(sh ? {name: sh.name, class: sh.cls, ship_type: sh.type, latitude: sh.lat, longitude: sh.lon, sog: sh.sog, destination: sh.dest} : {heard: false})}}; }),
          ...AIS_SHIPS.filter((s) => !known.has(s.mmsi)).map((s0) => { const s = aisShip(s0, ms);
            return {path: `heard:${s.mmsi}`, name: `${s.name || "unnamed"} · MMSI ${s.mmsi}`, kind: "folder", has_children: false,
              info: {found: true, ...(s.name ? {name: s.name} : {}), class: s.cls, ...(s.type ? {ship_type: s.type} : {}), ...(s.status ? {nav_status: s.status} : {}), latitude: s.lat, longitude: s.lon, ...(s.sog !== undefined ? {sog: s.sog} : {}), ...(s.dest ? {destination: s.dest} : {})},
              device_entry: {id: `mmsi-${s.mmsi}`, name: s.name || `MMSI ${s.mmsi}`, kind: "vessel", mmsi: s.mmsi}}; })]};
      }
      const d = ds.find((x) => x.id === path), acc = vmAccess(cfg, d);
      if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
      if (acc.error) return {error: acc.error};
      if (d.kind === "receiver") return {items: [["vessels", "Vessels in range (10 min)", AIS_SHIPS.length], ["messages_per_min", "Messages per minute", Math.round(214 + 12 * Math.sin(t / 60))], ["bad_sentences", "Sentences with a bad checksum", 0]]
        .map(([f, n, x]) => ({path: `${path}/${f}`, name: n, kind: "variable", has_children: false, data_type: "int", address: {device: path, field: f}, info: {sample: x}}))};
      const s = aisShip(acc.ship, ms);
      return {items: AIS_FIELDS_MOCK.map(([f, n, dt, u, g]) => ({path: `${path}/${f}`, name: n, kind: "variable", has_children: false, data_type: dt, address: {device: path, field: f}, info: {...(u ? {unit: u} : {}), ...(g(s) !== undefined ? {sample: g(s)} : {})}}))};
    }
    if (!path) {
      const known = new Set(ds.map((d) => d.imei));
      return {items: [...ds.map((d) => ({path: d.id, name: d.name || d.id, kind: "folder", has_children: true, info: {imei: d.imei, connected: Boolean(VMSIM.trackers[d.imei]), ...(VMSIM.trackers[d.imei] ? {last_record: iso(telRecord(d.imei, ms).ts)} : {})}})),
        ...[...Object.keys(VMSIM.trackers), VMSIM.stranger].filter((i) => !known.has(i)).map((imei) => ({path: `refused:${imei}`, name: `Tracker ${imei} (refused: not configured)`, kind: "folder", has_children: false,
          info: {found: true, peer: imei === VMSIM.stranger ? "10.64.33.90" : "10.64.20.31", count: Math.round(t / 60) % 9 + 1}, device_entry: {id: `tracker-${imei.slice(-6)}`, name: `Tracker ${imei}`, imei}}))]};
    }
    const d = ds.find((x) => x.id === path), acc = vmAccess(cfg, d);
    if (!d) return {error: {code: "ADDR_INVALID", message: `unknown device '${path}'`}};
    if (acc.error) return {error: acc.error};
    const rec = telRecord(acc.imei, ms);
    return {items: [...[["latitude", "Latitude", "float", "°"], ["longitude", "Longitude", "float", "°"], ["altitude", "Altitude", "int", "m"], ["angle", "Heading", "int", "°"], ["satellites", "Satellites", "int", ""], ["speed", "GPS speed", "int", "km/h"]]
      .map(([f, n, dt, u]) => ({path: `${path}/${f}`, name: n, kind: "variable", has_children: false, data_type: dt, address: {device: path, field: f}, info: {...(u ? {unit: u} : {}), sample: rec.gps[f], record: iso(rec.ts)}})),
      ...Object.entries(rec.io).map(([k, x]) => { const [n, u, dt] = TEL_IO_MOCK[k] || [`IO ${k}`, "", "float"];
        return {path: `${path}/io${k}`, name: `IO ${k} · ${n}`, kind: "variable", has_children: false, data_type: dt, address: {device: path, io: Number(k)}, info: {...(u ? {unit: u} : {}), sample: dt === "bool" ? Boolean(x) : x, record: iso(rec.ts)}}; })]};
  }
  function validateVm(cfg, e) {
    const c = cfg.connection || {}, ds = c.devices || [], ids = new Set(ds.map((d) => d.id));
    if (cfg.type === "can" || cfg.type === "nmea2000") {
      if (c.adapter === "socketcan" && !c.interface) e.push("connection: 'interface' is a required property");
      else if (c.adapter !== "socketcan" && (c.transport || (c.adapter === "actisense" ? "serial" : "tcp")) === "serial" && !c.serial?.device) e.push("connection: 'serial' is a required property");
      else if (c.adapter !== "socketcan" && (c.transport || "tcp") !== "serial" && !(c.host && c.port)) e.push("connection: host and port are required");
    }
    if (cfg.type === "can") ds.forEach((d, i) => { if (d.kind === "canopen" && !(d.node_id >= 1 && d.node_id <= 127)) e.push(`connection/devices/${i}/node_id: 1 to 127`); });
    if (cfg.type === "ais") { const m = c.mode || "client";
      if (m === "udp" && !(c.allowed_senders || []).length) e.push("connection: listening for UDP needs allowed_senders (the receiver's IP addresses)");
      ds.forEach((d, i) => { if (d.kind !== "receiver" && !(d.mmsi >= 1 && d.mmsi <= 999999999)) e.push(`connection/devices/${i}: 'mmsi' is a required property (up to 9 digits)`); }); }
    if (cfg.type === "teltonika") ds.forEach((d, i) => { if (!/^\d{15}$/.test(d.imei || "")) e.push(`connection/devices/${i}/imei: '${d.imei || ""}' is not 15 digits`); });
    (cfg.points || []).forEach((p, i) => { const a = p.address || {};
      if (cfg.type !== "nmea2000" && !ids.has(a.device)) e.push(`${p.tag_id}: unknown device '${a.device}'`);
      if (cfg.type === "nmea2000" && !a.pgn) e.push(`points/${i}/address: 'pgn' is a required property`);
      if (cfg.type === "teltonika" && ("field" in a) === ("io" in a)) e.push(`points/${i}/address: give either field or io`);
      if (cfg.type === "can") { const d = ds.find((x) => x.id === a.device), k = d?.kind || "j1939";
        if (d && k === "j1939" && !("spn" in a || "dm1" in a || "pgn" in a)) e.push(`points/${i}/address: a J1939 point needs spn, dm1 or pgn + bits`);
        if (d && k === "frames" && a.can_id === undefined) e.push(`points/${i}/address: 'can_id' is a required property`); } });
  }

  function validateOther(cfg) {
    const e = [], c = cfg.connection || {};
    if (!cfg.name) e.push("name: 'name' is a required property");
    if (!ID_RE.test(cfg.source_id || "")) e.push(`source_id: '${cfg.source_id || ""}' does not match the ID pattern (lower case letters, digits, dashes)`);
    if (!ID_RE.test(cfg.site || "")) e.push(`site: '${cfg.site || ""}' does not match the ID pattern (lower case letters, digits, dashes)`);
    const devs = (cfg.type === "udp" ? c.senders : cfg.type === "mqtt" ? [{id: "broker", host: "x"}] : cfg.type === "opcua" ? [{id: "server", host: "x"}] : cfg.type === "dnp3" ? [{id: "outstation", host: "x"}] : cfg.type === "iec61850" ? [{id: "ied", host: "x"}] : cfg.type === "iec104" ? [{id: "station", host: "x"}] : cfg.type === "camera" ? [{id: "camera", host: "x"}] : RECORD_TYPES.includes(cfg.type) ? [{id: recordDevice[cfg.type], host: "x"}] : cfg.type === "knx" ? [{id: "bus", host: "x"}] : cfg.type === "amqp" ? [{id: "broker", host: "x"}] : cfg.type === "lwm2m" || METER_TYPES.includes(cfg.type) ? (c.devices || []).map((d) => ({...d, host: "x"}))
      : OG_TYPES.includes(cfg.type) ? ogDevices(cfg).map((d) => ({...d, host: "x"}))
      : cfg.type === "lon" || cfg.type === "profinet" ? (c.devices || []).map((d) => ({...d, host: "x"})) : MED_TYPES.includes(cfg.type) ? medDevices(cfg).map((d) => ({...d, host: d.host || "x"})) : c.devices) || [],
      what = cfg.type === "udp" || ((cfg.type === "hl7" || cfg.type === "astm") && pushedListen(cfg)) ? "senders" : "devices";
    if (RECORD_TYPES.includes(cfg.type)) validateRecords(cfg, e);
    if (MED_TYPES.includes(cfg.type)) validateMedical(cfg, e);
    if (BLD_TYPES.includes(cfg.type)) validateBuilding(cfg, e);
    if (PLC_TYPES.includes(cfg.type)) validatePlc(cfg, e);
    if (AREA_TYPES.includes(cfg.type)) validateArea(cfg, e);
    if (IOT_TYPES.includes(cfg.type)) validateIot(cfg, e);
    if (METER_TYPES.includes(cfg.type)) validateMeter(cfg, e);
    if (OG_TYPES.includes(cfg.type)) validateOg(cfg, e);
    if (!devs.length) e.push(`connection/${what}: at least one is required`);
    if (cfg.type === "mqtt") {
      if (!/^mqtts?:\/\/[^/:]+(:\d+)?\/?$/.test(c.broker_url || "")) e.push("connection/broker_url: must be mqtt://host[:port] or mqtts://host[:port]");
      if (!(c.subscriptions || []).length || c.subscriptions.some((x) => !x.topic_filter)) e.push("connection/subscriptions: at least one topic filter is required");
      (cfg.points || []).forEach((p, i) => {
        const a = p.address || {};
        if (a.format === "sparkplug_b") { if (!a.group_id || !a.edge_node_id || !a.metric) e.push(`points/${i}/address: Sparkplug needs group, edge node and metric`); }
        else if (!a.topic) e.push(`points/${i}/address: 'topic' is a required property`);
        else if (!mqttCovered(cfg, a.topic.replace(/[+#]/g, "x"))) e.push(`points/${i}/address/topic: '${a.topic}' is not covered by any subscription`);
      });
    }
    if (cfg.type === "iec61850") {
      if (!c.host) e.push("connection: 'host' is a required property");
      if (!/^[A-Za-z0-9_]{1,64}$/.test(c.ied_name || "")) e.push("connection: 'ied_name' is a required property");
      (cfg.acquisition?.reports || []).forEach((rp, i) => { if (!/^[A-Za-z0-9_]{1,64}\/[A-Za-z0-9_]+\.(BR|RP)\.[A-Za-z0-9_]+$/.test(rp.rcb_ref || "")) e.push(`acquisition/reports/${i}/rcb_ref: '${rp.rcb_ref}' is not a report control block reference`); });
      (cfg.points || []).forEach((p, i) => {
        if (!/^[A-Za-z0-9_]{1,64}\/[A-Za-z0-9_]+(\.[A-Za-z0-9_\[\]]+)+$/.test(p.address?.object_ref || "")) e.push(`points/${i}/address/object_ref: '${p.address?.object_ref || ""}' is not an IEC 61850 reference LD/LN.DO[.DA]`);
        if (!["MX", "ST", "CF", "DC", "EX"].includes(p.address?.fc)) e.push(`points/${i}/address/fc: must be MX, ST, CF, DC or EX`);
      });
    }
    if (cfg.type === "camera") {
      if (!c.host) e.push("connection: 'host' is a required property");
      if (c.onvif === false && !/^rtsps?:\/\//.test(c.rtsp_url || "")) e.push("connection: 'rtsp_url' is required without ONVIF (rtsp://…)");
      if (c.rtsp_transport === "udp") e.push("connection/rtsp_transport: 'udp' is not supported by camera connector 1.0 (use 'tcp')");
      if (c.username && !c.password_ref) e.push("connection: a user name needs password_ref");
      const types = {online: ["bool", "int", "string"], fps: ["float", "int"], bitrate_kbps: ["float", "int"], resolution: ["string"], codec: ["string"], onvif_event: ["bool", "int", "string"]};
      (cfg.points || []).forEach((p, i) => {
        const m = p.address?.metric;
        if (!types[m]) { e.push(`points/${i}/address/metric: '${m}' is not one of online, fps, bitrate_kbps, resolution, codec, onvif_event`); return; }
        if (!types[m].includes(p.data_type)) e.push(`${p.tag_id}: '${m}' cannot be '${p.data_type}' (use ${types[m].join(" or ")})`);
        if (m === "onvif_event" && !p.address.topic) e.push(`points/${i}/address: 'topic' is a required property`);
        if (m === "onvif_event" && !c.onvif) e.push(`${p.tag_id}: ONVIF events need connection.onvif = true`);
      });
    }
    if (cfg.type === "bacnet") {
      const ids = new Set(), seen = new Map();
      (c.devices || []).forEach((d, i) => {
        if (!d.host) e.push(`connection/devices/${i}: 'host' is a required property`);
        if (ids.has(d.id)) e.push(`connection/devices: device id '${d.id}' is used twice`);
        ids.add(d.id);
        if ((d.network === undefined) !== (d.mac === undefined)) e.push(`connection/devices/${i}: 'network' and 'mac' go together (a device behind a BACnet router)`);
        if (d.mac !== undefined && !/^([0-9a-fA-F]{2}){1,7}$/.test(d.mac)) e.push(`connection/devices/${i}/mac: '${d.mac}' is not 1–7 octets in hex (e.g. 0c)`);
      });
      (cfg.points || []).forEach((p, i) => {
        const a = p.address || {};
        if (!BAC_TYPES.includes(a.object_type)) e.push(`points/${i}/address/object_type: '${a.object_type}' is not a BACnet object type`);
        if (!(Number.isInteger(a.instance) && a.instance >= 0 && a.instance <= 4194303)) e.push(`points/${i}/address/instance: must be a whole number from 0 to 4194303`);
        if ((a.property || "present-value") === "present-value" && BAC_TYPES.includes(a.object_type) && !BAC_PV_TYPES[bacKind(a.object_type)].includes(p.data_type))
          e.push(`${p.tag_id}: the present-value of a ${a.object_type} cannot be '${p.data_type}' (use ${BAC_PV_TYPES[bacKind(a.object_type)].join(" or ")})`);
        const k = JSON.stringify([a.device, a.object_type, a.instance, a.property || "present-value", a.index, p.data_type]);
        if (seen.has(k)) e.push(`${p.tag_id}: the same property and data type is already tag ${seen.get(k)}`); seen.set(k, p.tag_id);
      });
    }
    if (cfg.type === "iec104") {
      const hs = c.hosts || [], cas = (c.common_addresses || []).map(Number);
      if (!hs.length || hs.length > 2 || hs.some((x) => !x.host)) e.push("connection/hosts: one or two hosts, each with 'host'");
      if (!cas.length || cas.some((x) => !(Number.isInteger(x) && x >= 1 && x <= 65534))) e.push("connection/common_addresses: one or more whole numbers from 1 to 65534");
      if (Number(c.w ?? 8) > Number(c.k ?? 12)) e.push("connection: w must not be larger than k (IEC 60870-5-104 recommends w <= 2/3 k)");
      if (!(Number(c.t2_s ?? 10) < Number(c.t1_s ?? 15) && Number(c.t1_s ?? 15) < Number(c.t3_s ?? 20))) e.push("connection: the timers must satisfy t2 < t1 < t3");
      const seen = new Map();
      (cfg.points || []).forEach((p, i) => {
        const a = p.address || {}, fam = a.type ? GW_FAM[a.type] : null;
        if (!(Number.isInteger(a.ioa) && a.ioa >= 1 && a.ioa <= 16777215)) e.push(`points/${i}/address/ioa: must be a whole number from 1 to 16777215`);
        if (!cas.includes(Number(a.ca))) e.push(`${p.tag_id}: common address ${a.ca} is not in connection/common_addresses`);
        if (a.type && !fam) e.push(`points/${i}/address/type: '${a.type}' is not a monitor ASDU type`);
        if (fam && !GW_DT[fam].includes(p.data_type)) e.push(`${p.tag_id}: a ${a.type} (${GW_LABEL[fam]}) cannot be '${p.data_type}' (use ${GW_DT[fam].join(" or ")})`);
        const k = `${a.ca}/${a.ioa}`; if (seen.has(k)) e.push(`${p.tag_id}: CA ${a.ca} IOA ${a.ioa} is already tag ${seen.get(k)}`); seen.set(k, p.tag_id);
      });
    }
    if (cfg.type === "dnp3") {
      if (!c.host) e.push("connection: 'host' is a required property");
      if (!Number.isInteger(Number(c.outstation_address))) e.push("connection: 'outstation_address' is a required property");
      if (Number(c.master_address ?? 1) === Number(c.outstation_address)) e.push("connection: master_address and outstation_address must differ");
      const seen = new Map();
      (cfg.points || []).forEach((p, i) => {
        const a = p.address || {}, ok = {binary_input: ["bool", "int", "string"], binary_output_status: ["bool", "int", "string"],
          double_bit_binary_input: ["enum", "int", "string"]}[a.group] || ["float", "int", "string"];
        if (!DNP_LABEL[a.group] && !["frozen_counter", "binary_output_status", "analog_output_status"].includes(a.group)) e.push(`points/${i}/address/group: '${a.group}' is not a DNP3 point type`);
        if (!(Number.isInteger(a.index) && a.index >= 0 && a.index <= 65535)) e.push(`points/${i}/address/index: must be a whole number from 0 to 65535`);
        if (!ok.includes(p.data_type)) e.push(`${p.tag_id}: a ${a.group} point cannot be '${p.data_type}' (use ${ok.join(" or ")})`);
        const k = `${a.group}/${a.index}`; if (seen.has(k)) e.push(`${p.tag_id}: ${a.group} ${a.index} is already tag ${seen.get(k)}`); seen.set(k, p.tag_id);
      });
    }
    if (cfg.type === "opcua") {
      if (!/^opc\.tcp:\/\/[^/:]+(:\d+)?(\/.*)?$/.test(c.endpoint_url || "")) e.push("connection/endpoint_url: must be opc.tcp://host[:port][/path]");
      if ((c.security_policy === "None") !== (c.security_mode === "None")) e.push("connection: security_mode 'None' goes with security_policy 'None', and only with it");
      (cfg.points || []).forEach((p, i) => { if (!/^(ns=\d+|nsu=[^;]+);[isgb]=.+$|^i=\d+$/.test(p.address?.node_id || "")) e.push(`points/${i}/address/node_id: '${p.address?.node_id || ""}' is not a valid NodeId`); });
    }
    devs.forEach((d, i) => {
      if (!ID_RE.test(d.id || "")) e.push(`connection/${what}/${i}/id: '${d.id}' does not match the ID pattern`);
      if (!d.host) e.push(`connection/${what}/${i}: 'host' is a required property`);
    });
    if (new Set(devs.map((d) => d.id)).size !== devs.length) e.push(`connection/${what}: duplicate id`);
    if (cfg.type === "udp" && !(Number.isInteger(c.bind_port) && c.bind_port >= 1 && c.bind_port <= 65535)) e.push("connection/bind_port: must be a whole number from 1 to 65535");
    if (cfg.type === "snmp") {
      if (!["1", "2c", "3"].includes(c.version)) e.push("connection/version: must be '1', '2c' or '3'");
      if (c.version === "3" && !c.v3?.username) e.push("connection/v3: 'username' is a required property");
      if (c.version !== "3" && !c.community_ref) e.push("connection: 'community_ref' is a required property");
    }
    const seen = new Set();
    (cfg.points || []).forEach((p, i) => {
      const a = p.address || {};
      if (!TAG_RE.test(p.tag_id || "")) e.push(`points/${i}/tag_id: '${p.tag_id}' does not match the tag pattern (lower case, dot-separated)`);
      if (seen.has(p.tag_id)) e.push(`points/${i}/tag_id: duplicate tag_id '${p.tag_id}'`);
      seen.add(p.tag_id);
      if (!["mqtt", "opcua", "dnp3", "iec61850", "iec104", "camera", ...RECORD_TYPES, ...MED_TYPES, ...BLD_TYPES, ...PLC_TYPES, ...AREA_TYPES, ...IOT_TYPES, ...METER_TYPES, ...OG_TYPES].includes(cfg.type) && !devs.some((d) => d.id === a.device)) e.push(`points/${i}/address/device: unknown ${cfg.type === "udp" ? "sender" : "device"} '${a.device}'`);
      if (cfg.type === "snmp" && !/^\.?[0-2](\.(0|[1-9]\d{0,9}))+$/.test(a.oid || "")) e.push(`points/${i}/address/oid: '${a.oid || ""}' is not a numeric OID`);
      if (cfg.type === "udp" && a.format === "json" && !/^(\/[^/]*)*$/.test(a.value_pointer || "x")) e.push(`points/${i}/address/value_pointer: must start with /`);
      if (cfg.type === "udp" && a.format === "nmea" && !(a.sentence && a.field >= 1)) e.push(`points/${i}/address: NMEA needs a sentence and a field from 1`);
    });
    const refs = JSON.stringify(c).match(/"[a-z_]*_ref":"[^"]*"/g) || [];
    refs.forEach((x) => { const [k, v] = x.replace(/"/g, "").split(":"); if (!secrets.has(v)) e.push(`connection/${k}: secret '${v}' is not stored yet — enter the password again`); });
    return e;
  }

  // ------------------------------------------------------------------ connector simulation
  function setStatus(sid, state, devices, lastError) {
    const s = sources.get(sid); if (!s) return;
    const prev = s.status?.state;
    const cfg = s.config;
    const st = {spec: "1.0", src: sid, kind: "connector", type: cfg.type, version: "1.0.0", boot: s.boot, state,
      since: prev === state ? s.status.since : iso(now()), ts: iso(now()), uptime_s: Math.round((now() - s.started) / 1000),
      config_revision: cfg.revision, devices,
      stats: {points: cfg.points.length, values_total: s.values, values_per_s: r(s.values / Math.max(1, (now() - s.started) / 1000), 2),
        batches_total: s.batches, dropped_total: 0, scan_overruns_total: 0},
      last_error: lastError || null};
    s.status = st;
    push({type: "status", source_id: sid, state, status: st});
  }
  function deviceReachable(cfg, dev, ms) {
    if (cfg.type === "udp") return stationHeard(cfg, dev);
    if (cfg.type === "mqtt") return brokerOk(cfg);
    if (cfg.type === "opcua") return !uaAccess(cfg).error;
    if (cfg.type === "dnp3") return !dnpAccess(cfg).error;
    if (cfg.type === "iec61850") return !iecAccess(cfg).error;
    if (cfg.type === "iec104") return !gwAccess(cfg).error;
    if (cfg.type === "bacnet") return (cfg.connection.devices || []).some((d) => !bmsDevice(d).error);
    if (cfg.type === "camera") return !camWhich(cfg).error;
    if (RECORD_TYPES.includes(cfg.type)) return !recordAccess(cfg).error;
    if (cfg.type === "knx") return !knxAccess(cfg).error;
    if (cfg.type === "lon") return !lonAccess(cfg, dev).error;
    if (PLC_TYPES.includes(cfg.type)) return plcReachable(cfg, dev);
    if (AREA_TYPES.includes(cfg.type)) return !areaSim(cfg, dev).error;
    if (IOT_TYPES.includes(cfg.type)) return iotReachable(cfg, dev);
    if (METER_TYPES.includes(cfg.type)) return !meterAccess(cfg, dev).error;
    if (OG_TYPES.includes(cfg.type)) return !ogAccess(cfg, dev).error;
    if (MED_TYPES.includes(cfg.type)) return !medAccess(cfg, cfg.type === "fhir" || !pushedListen(cfg) && cfg.type !== "sdc" ? undefined : dev).error;
    if (cfg.type === "snmp") return !snmpAccess(cfg, dev).error;
    if (cfg.source_id === "modbus-mcc-01") return !(dev.id === "feeder-2" && feeder2Down(ms));
    return isPump(cfg.connection) && Number(dev.unit_id) === PUMP.unit;
  }
  function pointValue(cfg, p, ms, s) {
    if (cfg.type === "udp") return udpValue(p, ms);
    if (cfg.type === "mqtt") return mqttValue(cfg, p, ms);
    if (cfg.type === "opcua") return uaValue(cfg, p, ms);
    if (cfg.type === "dnp3") return dnpValue(cfg, p, ms);
    if (cfg.type === "iec61850") return iecValue(cfg, p, ms);
    if (cfg.type === "iec104") return gwValue(cfg, p, ms);
    if (cfg.type === "bacnet") return bmsValue(cfg, p, ms);
    if (cfg.type === "camera") return camValue(cfg, p, ms);
    if (cfg.type === "sql") return sqlValue(cfg, p, ms);
    if (cfg.type === "rest") return restValue(cfg, p, ms);
    if (cfg.type === "file") return fileValue(cfg, p, ms);
    if (MED_TYPES.includes(cfg.type)) return medValue(cfg, p, ms);
    if (cfg.type === "knx") return knxValue(cfg, p, ms);
    if (cfg.type === "lon") return lonValue(cfg, p, ms);
    if (PLC_TYPES.includes(cfg.type)) return plcValue(cfg, p, ms);
    if (AREA_TYPES.includes(cfg.type)) return areaValue(cfg, p, ms);
    if (IOT_TYPES.includes(cfg.type)) return iotValue(cfg, p, ms);
    if (METER_TYPES.includes(cfg.type)) return meterValue(cfg, p, ms);
    if (OG_TYPES.includes(cfg.type)) return ogValue(cfg, p, ms);
    if (cfg.type === "snmp") {
      const dev = cfg.connection.devices.find((d) => d.id === p.address.device), acc = dev ? snmpAccess(cfg, dev) : {};
      return acc.kind ? snmpConvert(p, mib(acc.kind, ms)[String(p.address.oid).replace(/^\./, "")], s, ms) : null;
    }
    if (cfg.source_id === "modbus-mcc-01") return {v: mccValue(p.tag_id, ms), q: 192};
    const raw = pumpRegister(p.address.table, p.address.address, ms);
    if (raw === undefined) return {v: null, q: 4, f: ["EXC2"]};                 // address does not exist on the device
    return {v: scale(p, raw), q: 192};
  }
  function tick() {
    const ms = now(), batch = [];
    sources.forEach((s, sid) => {
      const cfg = s.config;
      if (!cfg.enabled || ms < s.connectAt) return;
      if (cfg.type === "snmp" && ms - (s.lastPoll || 0) < (cfg.acquisition?.default_scan_ms || 10000) - 50) return;   // SNMP polls slower
      s.lastPoll = ms;
      const devs = devicesOf(cfg).map((d) => {
        const up = deviceReachable(cfg, d, ms), was = s.devState[d.id];
        if (up && was !== "connected") event(sid, "conn.connected", "info", `Device ${d.id} connected`, {device: d.id});
        if (!up && was !== "unreachable") {
          event(sid, "conn.lost", "medium", `Device ${d.id} unreachable`, {device: d.id, attrs: {error: "CONN_TIMEOUT"}});
          cfg.points.filter((p) => devOfPoint(cfg, p) === d.id).forEach((p) => batch.push(record(p.tag_id, null, 24, ms)));
        }
        s.devState[d.id] = up ? "connected" : "unreachable";
        if (up) s.lastOk[d.id] = iso(ms);
        const e = up ? null : IOT_TYPES.includes(cfg.type) ? iotError(cfg, d) : METER_TYPES.includes(cfg.type) ? meterAccess(cfg, d).error : OG_TYPES.includes(cfg.type) ? ogAccess(cfg, d).error : AREA_TYPES.includes(cfg.type) ? areaSim(cfg, d).error : cfg.type === "enip" ? enipAccess(cfg, d).error : cfg.type === "knx" ? knxAccess(cfg).error : cfg.type === "lon" ? lonAccess(cfg, d).error : MED_TYPES.includes(cfg.type) ? medAccess(cfg, cfg.type === "fhir" || !pushedListen(cfg) && cfg.type !== "sdc" ? undefined : d).error : RECORD_TYPES.includes(cfg.type) ? recordAccess(cfg).error : cfg.type === "opcua" ? uaAccess(cfg).error : cfg.type === "dnp3" ? dnpAccess(cfg).error : cfg.type === "iec61850" ? iecAccess(cfg).error : cfg.type === "iec104" ? gwAccess(cfg).error : cfg.type === "mqtt" ? {code: "CONN_REFUSED", message: `cannot connect to ${cfg.connection.broker_url} (in this demo the broker is ${BROKER})`}
          : cfg.type === "snmp" ? snmpAccess(cfg, d).error : cfg.type === "udp"
          ? {code: "CONN_TIMEOUT", message: `no datagram from sender ${d.id} for ${cfg.connection.silence_timeout_s ?? 60} s`}
          : {code: "CONN_TIMEOUT", message: `No response from unit ${d.unit_id} within ${cfg.acquisition?.request_timeout_ms ?? 1000} ms`};
        return {id: d.id, state: s.devState[d.id], last_ok: s.lastOk[d.id] || null, ...(e ? {error: e} : {})};
      });
      cfg.points.forEach((p) => {
        if (s.devState[devOfPoint(cfg, p)] !== "connected" || p.enabled === false) return;
        const pv = pointValue(cfg, p, ms, s);
        if (!pv) return;                                                         // nothing new for this point (no telegram / first rate sample)
        const {v, q, f} = pv, prev = latest.get(p.tag_id);
        const db = p.deadband?.value || 0;
        const changed = !prev || prev.q !== q || (typeof v === "number" && typeof prev.v === "number" ? Math.abs(v - prev.v) > db : v !== prev.v);
        if (changed) { batch.push(record(p.tag_id, v, q, ms, f)); s.values++; }
      });
      s.batches++;
      notifications(sid, cfg, s, ms);
      if (MED_TYPES.includes(cfg.type)) medNotifications(sid, cfg, s, ms);
      if (PLC_TYPES.includes(cfg.type)) plcNotifications(sid, cfg, s, ms);
      const up = devs.filter((d) => d.state === "connected").length;
      const state = up === devs.length ? "running" : up ? "degraded" : "error";
      const err = devs.find((d) => d.error)?.error;
      if (state !== s.status?.state || ms - (s.lastStatus || 0) > 10000) { setStatus(sid, state, devs, err ? {...err, ts: iso(ms)} : null); s.lastStatus = ms; }
    });
    if (batch.length) push({type: "values", values: batch.map(({t, v, q, ts}) => ({t, v, q, ts}))});
  }

  function notifications(sid, cfg, s, ms) {
    const t = Math.floor((ms - t0) / 1000);
    if (cfg.type === "udp" && cfg.connection.syslog && t % 30 === 15 && s.lastSys !== t && cfg.connection.senders.some((x) => stationHeard(cfg, x))) {
      s.lastSys = t;
      const sender = cfg.connection.senders.find((x) => stationHeard(cfg, x)), m = parseSyslog(stationFrame(ms).syslog);
      event(sid, "syslog.message", "medium", m.message, {device: sender.id, attrs: {severity: "warning", facility: m.facility, hostname: m.hostname, app_name: m.app_name}});
    }
    if (cfg.type === "snmp" && cfg.connection.traps) {
      const sw = cfg.connection.devices.find((d) => snmpAccess(cfg, d).kind === "switch"), phase = Math.floor((ms - t0) / 45000);
      if (sw && s.trapPhase !== undefined && phase !== s.trapPhase) {
        const down = phase % 2 === 1;
        event(sid, "snmp.trap", down ? "medium" : "info", `${down ? "linkDown" : "linkUp"} from ${sw.id}: ifIndex.4=4, ifDescr.4=GigabitEthernet1/0/4`,
          {device: sw.id, attrs: {trap: down ? "linkDown" : "linkUp", trap_oid: `1.3.6.1.6.3.1.1.5.${down ? 3 : 4}`}});
      }
      s.trapPhase = phase;
    }
  }

  function startSource(sid) {
    const s = sources.get(sid);
    s.boot = crypto.randomUUID ? crypto.randomUUID() : String(Math.random());
    s.started = now(); s.values = 0; s.batches = 0; s.devState = {}; s.lastOk = s.lastOk || {}; s.rates = {}; s.lastPoll = 0;
    s.connectAt = now() + 1200;                                              // the connector takes a moment to connect
    if (!s.config.enabled) { setStatus(sid, "waiting_config", [], null); return; }
    setStatus(sid, "connecting", devicesOf(s.config).map((d) => ({id: d.id, state: "connecting", last_ok: null})), null);
  }

  // ------------------------------------------------------------------ validation (mirrors the Modbus schema + connector checks)
  const REG_ENC = ["float32", "uint16", "int16", "uint32", "int32", "float64", "uint64", "int64", "bit", "string"];
  const ENC = {holding_register: REG_ENC, input_register: REG_ENC, coil: ["bool"], discrete_input: ["bool"]};
  const DT_OK = {bool: ["bool", "bit"], string: ["string"], int: REG_ENC.slice(0, 8), float: REG_ENC.slice(0, 8), enum: REG_ENC.slice(0, 8)};
  function validate(cfg) {
    const e = [], c = cfg.connection || {};
    if (!cfg.name) e.push("name: 'name' is a required property");
    if (!ID_RE.test(cfg.source_id || "")) e.push(`source_id: '${cfg.source_id || ""}' does not match the ID pattern (lower case letters, digits, dashes)`);
    if (!ID_RE.test(cfg.site || "")) e.push(`site: '${cfg.site || ""}' does not match the ID pattern (lower case letters, digits, dashes)`);
    if (c.transport === "tcp") {
      if (!c.host) e.push("connection: 'host' is a required property");
      if (!(c.port >= 1 && c.port <= 65535)) e.push("connection/port: must be between 1 and 65535");
    } else if (c.transport === "rtu") { if (!c.serial?.device) e.push("connection/serial: 'device' is a required property"); }
    else e.push("connection/transport: must be 'tcp' or 'rtu'");
    const devs = c.devices || [];
    if (!devs.length) e.push("connection/devices: at least one device is required");
    devs.forEach((d, i) => {
      if (!ID_RE.test(d.id || "")) e.push(`connection/devices/${i}/id: '${d.id}' does not match the ID pattern`);
      if (!(Number.isInteger(d.unit_id) && d.unit_id >= 0 && d.unit_id <= 247)) e.push(`connection/devices/${i}/unit_id: must be a whole number from 0 to 247`);
    });
    if (new Set(devs.map((d) => d.id)).size !== devs.length) e.push("connection/devices: duplicate device id");
    if (new Set(devs.map((d) => d.unit_id)).size !== devs.length) e.push("connection/devices: two devices share a unit_id");
    const a = cfg.acquisition || {};
    if (a.default_scan_ms !== undefined && !(a.default_scan_ms >= 100)) e.push("acquisition/default_scan_ms: must be at least 100");
    const seen = new Set();
    (cfg.points || []).forEach((p, i) => {
      const ad = p.address || {};
      if (!TAG_RE.test(p.tag_id || "")) e.push(`points/${i}/tag_id: '${p.tag_id}' does not match the tag pattern (lower case, dot-separated)`);
      if (seen.has(p.tag_id)) e.push(`points/${i}/tag_id: duplicate tag_id '${p.tag_id}'`);
      seen.add(p.tag_id);
      if (!devs.some((d) => d.id === ad.device)) e.push(`points/${i}/address/device: unknown device '${ad.device}'`);
      if (!ENC[ad.table]) e.push(`points/${i}/address/table: '${ad.table}' is not a register type`);
      else if (!ENC[ad.table].includes(ad.encoding)) e.push(`points/${i}/address/encoding: '${ad.encoding}' is not allowed for ${ad.table}`);
      if (!(Number.isInteger(ad.address) && ad.address >= 0 && ad.address <= 65535)) e.push(`points/${i}/address/address: must be a whole number from 0 to 65535`);
      if (ad.encoding === "bit" && !(ad.bit >= 0 && ad.bit <= 15)) e.push(`points/${i}/address/bit: must be 0 to 15`);
      if (ad.encoding === "string" && !(ad.length >= 1)) e.push(`points/${i}/address/length: required for text`);
      if (ENC[ad.table] && !(DT_OK[p.data_type] || []).includes(ad.encoding) && !(ad.table === "coil" || ad.table === "discrete_input"))
        e.push(`points/${i}/data_type: '${p.data_type}' does not fit encoding '${ad.encoding}'`);
    });
    return e;
  }

  // ------------------------------------------------------------------ catalog
  const SPECIFIED = new Set(["modbus", "opcua", "mqtt", "iec61850", "iec104", "dnp3", "camera", "udp", "snmp", "bacnet", "sql", "rest", "file", "hl7", "astm", "sdc", "fhir", "knx", "lon", "enip", "profinet", "s7", "melsec", "fins", "coap", "lwm2m", "amqp", "dlms", "iec62056", "mbus", "wmbus", "hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"]);
  const PUMP_TAGS = [
    {name: "flow", address: {table: "holding_register", address: 0, encoding: "float32"}, data_type: "float", unit: "m3/h"},
    {name: "discharge-pressure", address: {table: "holding_register", address: 2, encoding: "float32"}, data_type: "float", unit: "bar"},
    {name: "reservoir-level", address: {table: "holding_register", address: 4, encoding: "uint16"}, data_type: "float", unit: "m", scaling: {gain: 0.01, offset: 0}},
    {name: "water-temp", address: {table: "holding_register", address: 5, encoding: "int16"}, data_type: "float", unit: "degC", scaling: {gain: 0.1, offset: 0}},
    {name: "pump-1-running", address: {table: "coil", address: 0, encoding: "bool"}, data_type: "bool"},
    {name: "pump-2-running", address: {table: "coil", address: 1, encoding: "bool"}, data_type: "bool"},
    {name: "run-hours", address: {table: "holding_register", address: 10, encoding: "uint32"}, data_type: "int", unit: "h"},
  ];
  function catalog() {
    const types = (window.__DEMO_CATALOG__ || []).map((t) => {
      const protocols = t.protocols.map((p) => ({...p, status: ["modbus", "udp", "snmp", "mqtt", "opcua", "dnp3", "iec61850", "iec104", "bacnet", "camera", "sql", "rest", "file", "hl7", "astm", "sdc", "fhir", "knx", "lon", "enip", "profinet", "s7", "melsec", "fins", "coap", "lwm2m", "amqp", "dlms", "iec62056", "mbus", "wmbus", "hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"].includes(p.connector) ? "available" : SPECIFIED.has(p.connector) ? "specified" : "planned"}));
      return {...t, protocols, available: protocols.filter((p) => p.status === "available").length};
    });
    return {types, available: ["ais", "amqp", "astm", "bacnet", "ble", "camera", "can", "coap", "datex2", "dicom", "dlms", "dnp3", "enip", "etp", "fhir", "file", "fins", "flow", "gigevision", "grpc", "hart", "hl7", "iec104", "iec61850", "iec62056", "iolink", "ipmi", "knx", "lon", "lorawan", "lwm2m", "matter", "mbus", "melsec", "modbus", "mqtt", "mtconnect", "netconf", "nmea2000", "ocpp", "opcda", "opcua", "profinet", "prometheus", "redfish", "rest", "s7", "sdc", "snmp", "sql", "srt", "sunspec", "surveillance", "teltonika", "transit", "udp", "webrtc", "websocket", "wits0", "witsml", "wmbus", "zigbee"], templates: window.__DEMO_TEMPLATES__ || {}, secrets: true, demo: {site: "ps-west", devices: [
      {name: "Pump Station West", device_id: "pump-plc", ...PUMP, unit_id: PUMP.unit, tags: PUMP_TAGS},
      {type: "snmp", name: "Server room switch and UPS", community: "public", v3: SNMP_V3, trap_port: TRAP_PORT,
        devices: [{id: "server-room-sw", host: "127.0.0.1", port: 161, name: "Server room switch"}, {id: "ups-1", host: "127.0.0.1", port: 1161, name: "UPS 10 kVA"}]},
      {type: "mqtt", name: "Water meters and solar plant (MQTT broker)", broker_url: BROKER,
        subscriptions: [{topic_filter: "meters/+/telemetry", qos: 1}, {topic_filter: "spBv1.0/solar/#", qos: 0}]},
      {type: "iec61850", name: "Feeder 21 relay", host: IED.host, port: IED.port, ied_name: IED.name,
        description: "protection relay: measurements, breaker, overcurrent; trips every 4 min; 2 reports"},
      {type: "camera", name: "Gate 1 camera", host: CAM.host, onvif: true, onvif_port: CAM.gate.port, username: CAM.user, password: CAM.password,
        probe_address: CAM.discovery, description: "1080p H.264; motion every 90 s, barrier input every 4 min"},
      {type: "camera", name: "Loading bay camera", host: CAM.host, onvif: false, rtsp_url: CAM.bay.rtsp, username: CAM.user, password: CAM.password,
        description: "RTSP only, 720p; the stream drops for 40 s every 8 min"},
      {type: "bacnet", name: "Building A BMS", devices: [{id: "ahu-1", host: BMS.host, port: BMS.port, name: "AHU-1 controller"},
        {id: "vav-3-12", host: BMS.host, port: BMS.port, network: 5, mac: "0c", device_instance: 3012, name: "VAV 3-12"},
        {id: "vav-3-13", host: BMS.host, port: BMS.port, network: 5, mac: "0d", device_instance: 3013, name: "VAV 3-13"}],
        description: "AHU, chiller plant power and two MS/TP VAV boxes behind the router; filter alarm every 7 min, fan override every 9 min"},
      {type: "iec104", name: "Substation 66/11 kV gateway", host: GW.host, port: GW.port, common_addresses: [GW.ca], device_time_zone: "UTC",
        description: "busbar, transformer, breakers, alarms, tap changer, energy counter; trips every 5 min"},
      {type: "dnp3", name: "Feeder 3 RTU", host: RTU.host, port: RTU.port, outstation_address: RTU.outstation, master_address: RTU.master,
        description: "11 kV feeder: currents, voltages, power, breaker, alarms, counters; trips every 3 min"},
      {type: "opcua", name: "Bottling line 1 PLC", endpoint_url: UA.url, security_policy: "Basic256Sha256", security_mode: "SignAndEncrypt",
        thumbprint: UA.thumb, username: UA.user, password: UA.password},
      {type: "sql", name: "Plant historian (SQL Server)", engine: "sqlserver", engine_label: "SQL Server", host: REC.sql.host, port: REC.sql.port,
        database: REC.sql.database, username: REC.sql.user, password: REC.sql.password,
        queries: [{id: "live-values", sql: "SELECT TagName, Value, Quality, SampleTime FROM dbo.LiveValues", shape: "narrow", key_column: "TagName",
          value_column: "Value", quality_column: "Quality", time_column: "SampleTime", scan_ms: 5000}],
        description: "password Reader@2026; tables dbo.TankFarm, dbo.LiveValues, dbo.AlarmLog, lims.Results (read-only login)"},
      {type: "rest", name: "Tank farm portal (REST API)", base_url: REC.rest.base, auth: "api_key", connection: {api_key_name: "X-API-Key", api_key_in: "header"},
        secrets: {"api-key": REC.rest.key}, requests: [{id: "plant", path: "/api/v1/plant", scan_ms: 10000}, {id: "tags", path: "/api/v1/tags.csv", format: "csv", decimal: ",", scan_ms: 10000}],
        description: `API key ${REC.rest.key}; tanks, pumps and meter as JSON, lab tags as CSV, alarms at /api/v1/alarms`},
      {type: "file", name: "Lab and logger exports (folder)", kind: "local", root: REC.files.root, time_zone: "Africa/Cairo",
        files: [{id: "lab", pattern: "lims/results_*.csv", delimiter: ";", decimal: ",", skip_rows: 2, encoding: "utf-8-sig", key_column: "parameter", value_column: "result",
          time_column: "time", time_format: "%d.%m.%Y %H:%M:%S", scan_ms: 30000}, {id: "logger", pattern: "logger/*.log", mode: "new_rows", key_column: "tag", value_column: "value", time_column: "ts", scan_ms: 10000},
          {id: "weather", pattern: "weather.json", format: "json", time_column: "/time", scan_ms: 30000}],
        description: "new lab results file (Cairo time, decimal commas) every 5 min; logger rows every 10 s; weather JSON"},
      {type: "file", name: "The same exports on SFTP", kind: "sftp", host: REC.files.sftp.host, port: REC.files.sftp.port, username: REC.files.sftp.user,
        password: REC.files.sftp.password, root: REC.files.sftp.root, time_zone: "Africa/Cairo",
        files: [{id: "lab", pattern: "lims/results_*.csv", delimiter: ";", decimal: ",", skip_rows: 2, encoding: "utf-8-sig", key_column: "parameter", value_column: "result",
          time_column: "time", time_format: "%d.%m.%Y %H:%M:%S", scan_ms: 30000}],
        description: `password ${REC.files.sftp.password}; Test shows the server key to pin`},
      {type: "file", kind: "s3", name: "Lab and logger exports (S3 bucket)", bucket: REC.files.s3.bucket, region: REC.files.s3.region, endpoint: REC.files.s3.endpoint, root: "/",
        access_key_id: REC.files.s3.key, secret_access_key: REC.files.s3.secret, time_zone: "Africa/Cairo",
        files: [{id: "lab", pattern: "lims/results_*.csv", delimiter: ";", decimal: ",", skip_rows: 2, encoding: "utf-8-sig", key_column: "parameter", value_column: "result",
          time_column: "time", time_format: "%d.%m.%Y %H:%M:%S", scan_ms: 30000}, {id: "weather", pattern: "weather.json", format: "json", time_column: "/time", scan_ms: 30000}],
        description: `MinIO, path style, Signature V4 · secret ${REC.files.s3.secret}`},
      {type: "hl7", name: "ICU monitor gateway (HL7 v2)", bind_host: "127.0.0.1", bind_port: MEDSIM.hl7.port, time_zone: "Africa/Cairo",
        senders: [{id: "icu-gateway", host: MEDSIM.hl7.host, name: "ICU monitor gateway"}],
        description: "ICU beds 1 and 2: heart rate, SpO2, NIBP, respiration every 5 s (ORU^R01), alarms (ORU^R40); save, then edit and Browse"},
      {type: "astm", name: "Chemistry analyzer (ASTM)", bind_host: "127.0.0.1", bind_port: MEDSIM.astm.port, time_zone: "Africa/Cairo",
        senders: [{id: "cobas", host: MEDSIM.astm.host, name: "cobas c 311"}],
        description: "glucose, creatinine, ALT, potassium and sodium every 30 s (E1381 frames); save, then edit and Browse"},
      {type: "sdc", name: "ICU Bed 1 monitor (SDC)", devices: [{id: "bed1-monitor", epr: MEDSIM.sdc.epr, name: "ICU Bed 1 monitor"}],
        description: "found by WS-Discovery; heart rate, SpO2, pulse, NIBP, rhythm and two alert conditions from its MDIB"},
      {type: "fhir", name: "Hospital FHIR server (vitals)", base_url: MEDSIM.fhir.base, auth: "bearer", secrets: {token: MEDSIM.fhir.token},
        searches: [{id: "icu-vitals", params: {category: "vital-signs", device: "Device/monitor-1"}, mode: "latest", scan_ms: 30000}],
        description: "token tok-fhir; vital-signs Observations of two ICU monitors, a new set every 30 s (patients pseudonymised)"},
      {type: "knx", name: "Office floor 3 (KNX IP)", mode: "tunnel", host: KNXSIM.host, port: KNXSIM.port,
        tags: [{name: "room-101-temp", address: {group_address: "1/1/1", dpt: "9.001"}, data_type: "float", unit: "°C"},
          {name: "room-101-setpoint", address: {group_address: "1/1/2", dpt: "9.001"}, data_type: "float", unit: "°C"},
          {name: "office-lights", address: {group_address: "0/0/1", dpt: "1.001"}, data_type: "bool"},
          {name: "blinds-position", address: {group_address: "2/1/1", dpt: "5.001"}, data_type: "float", unit: "%"},
          {name: "floor-power", address: {group_address: "3/0/2", dpt: "14.056"}, data_type: "float", unit: "W"},
          {name: "floor-energy", address: {group_address: "3/0/1", dpt: "13.013", read: "poll"}, data_type: "int", unit: "kWh"}],
        description: "room temperature and set point, lights, dimmer, blinds, HVAC mode, CO2, energy, weather; try Import ETS group addresses and Listen on the bus"},
      {type: "lon", name: "Building B (LonWorks)", bind_port: 1628, routers: [{id: "lip-1", host: LONSIM.host, port: LONSIM.port, name: "LON/IP router"}],
        domain: {id: LONSIM.domain, subnet: 1, node: 126},
        devices: [{id: "ahu-1", subnet: 1, node: 10, name: "AHU-1 controller"}, {id: "main-meter", subnet: 1, node: 20, name: "Main meter"},
          {id: "light-3-12", neuron_id: "04a1b2c3d4e5", name: "Office light 3.12"}],
        description: "AHU, meter and a light addressed by Neuron ID; Browse lists each device's network variables and the SNVTs that fit"},
      {type: "enip", name: "Tank farm PLCs (EtherNet/IP)", probe_address: "10.20.1.255",
        devices: [{id: "clx", host: ENIPSIM.clx.host, slot: 0, kind: "logix", name: "ControlLogix tank farm"}, {id: "slc", host: ENIPSIM.slc.host, kind: "pccc", name: "SLC 5/05 wellhead"}],
        description: "ControlLogix in slot 0 (tank level, pressure, pumps as structures, a program) and an SLC (N7, F8, B3, T4, ST10); Find devices also shows a PowerFlex 525 and a Micro850"},
      {type: "profinet", name: "Tank farm PROFINET devices", interface: PNSIM.iface,
        devices: [{id: "io1", name_of_station: "et200sp-tank1", name: "Tank 1 remote I/O"}],
        description: "ET 200SP (channel line break 1 min in 3), SINAMICS G120 (maintenance warning), Festo valve terminal and an unnamed device; Browse finds them"},
      {type: "s7", name: "Tank farm S7-300 (Siemens S7)", devices: [{id: "cpu315", host: AREASIM.s7.host, cpu: "s7-300", name: "CPU 315-2 PN/DP"}],
        tags: [{name: "tank-level", address: {address: "DB1.DBD0", type: "REAL"}, data_type: "float", unit: "m"}, {name: "pump-running", address: {address: "DB1.DBX18.0"}, data_type: "bool"},
          {name: "cpu-state", address: {status: "cpu_state"}, data_type: "string"}],
        description: "DB1 process data, DB2 energy, an optimized DB3 (refused), markers, I/O, T5, C3; Browse memory lists the DBs; try Paste tag list"},
      {type: "melsec", name: "Press line 3 (MELSEC Q)", devices: [{id: "q03", host: AREASIM.melsec.host, port: 5007, transport: "tcp", name: "Q03UDVCPU"}],
        tags: [{name: "press-level", address: {address: "D100", type: "REAL"}, data_type: "float"}, {name: "press-running", address: {address: "M0"}, data_type: "bool"}],
        description: "D100 REAL, D102 speed, D104 DINT, D110 text, M / X / Y bits, W1A0, R0, TN5, CN3, SD203 status"},
      {type: "fins", name: "Bottling line (Omron CJ2M)", devices: [{id: "cj2m", host: AREASIM.fins.host, transport: "udp", name: "CJ2M-CPU33"}],
        tags: [{name: "filler-level", address: {address: "D100", type: "REAL"}, data_type: "float"}, {name: "run-mode", address: {status: "run_mode"}, data_type: "string"}],
        description: "D100 REAL, D102 speed, D104 DINT bottles, D110 text, D120 BCD, CIO bits, W, H, A262 cycle time, EM bank 0"},
      {type: "coap", name: "Pump room CoAP gateway", devices: [{id: "gw", host: COAPSIM.host, port: COAPSIM.dtls_port, security: "psk", psk_identity: COAPSIM.identity, psk: COAPSIM.key, name: "Pump room gateway"}],
        tags: [{name: "pump-room-temp", address: {path: "/sensors/temp", observe: true}, data_type: "float", unit: "°C"}, {name: "pump-power", address: {path: "/meter/energy", pointer: "power"}, data_type: "float", unit: "W"}],
        description: `DTLS PSK (key ${COAPSIM.key}); temperature and energy observable, humidity, SenML meter, CBOR, block-wise log; plain UDP on 5683`},
      {type: "lwm2m", name: "NB-IoT devices (LwM2M server)", port: LWSIM.port, dtls_port: LWSIM.dtls_port,
        devices: [{id: "wm-004117", endpoint: "urn:imei:356938035643809", security: "psk", psk_identity: "wm-004117", psk: LWSIM.devices["urn:imei:356938035643809"].key, name: "Water meter, building B"}],
        tags: [{name: "meter-temp", address: {path: "/3303/0/5700"}, data_type: "float", unit: "°C"}, {name: "meter-battery", address: {path: "/3/0/9", observe: false}, data_type: "int", unit: "%"},
          {name: "meter-rssi", address: {path: "/4/0/2"}, data_type: "int", unit: "dBm"}],
        description: "a water meter (DTLS) registers; a tanker tracker (plain CoAP) also tries: save, then Browse devices and Add device"},
      {type: "amqp", name: "Plant RabbitMQ (AMQP 0-9-1)", version: "0-9-1", host: MQSIM.host, port: MQSIM.port, username: MQSIM.user, password: MQSIM.password, sources: [{exchange: "plant", binding_keys: ["line1.#", "utilities.#"]}],
        tags: [{name: "filler-speed", address: {format: "json", routing_key: "line1.filler.status", value_pointer: "/speed"}, data_type: "float", unit: "bpm"},
          {name: "chiller-kw", address: {format: "json", routing_key: "utilities.*.meter", headers: {meter: "chiller-1"}, value_pointer: "/kw"}, data_type: "float", unit: "kW"}],
        description: "user daq / daq-demo; exchange 'plant': filler status, chiller meter (header meter=chiller-1), boiler temperature; Listen & pick values"},
      {type: "amqp", name: "Building meters (AMQP 1.0)", version: "1.0", host: MQSIM.host, port: MQSIM.port, username: MQSIM.user, password: MQSIM.password, sources: [{address: "meters"}],
        tags: [{name: "bldg-b-kwh", address: {format: "json", headers: {meter: "bldg-b"}, value_pointer: "/kwh"}, data_type: "float", unit: "kWh"}],
        description: "user daq / daq-demo; queue 'meters' over AMQP 1.0 (as Event Hubs or Service Bus would send them)"},
      {type: "dlms", name: "Feeder 3 smart meter (DLMS, HLS-GMAC)", description: `TCP wrapper ${DLMSSIM.wrapper.host}:4059 · management client, HLS-GMAC keys filled in · 15-minute load profile`,
        connection: {devices: [{id: "feeder-3", name: "Feeder 3 meter", host: DLMSSIM.wrapper.host, port: 4059, client_sap: 1, auth: "high_gmac", system_title: "4F50434152450001",
          invocation_counter_obis: "0.0.43.1.1.255", time_zone: "Africa/Cairo", profile_backfill_h: 24}]},
        secrets: {"ek-feeder-3": DLMSSIM.ek, "ak-feeder-3": DLMSSIM.ak},
        tags: [{name: "energy-import", address: {obis: "1.0.1.8.0.255"}, data_type: "float", unit: "Wh"}, {name: "profile-energy", address: {obis: "1.0.99.1.0.255", class_id: 7, column: "1.0.1.8.0.255"}, data_type: "float", unit: "Wh"}]},
      {type: "dlms", name: "Incomer meter on RS-485 (DLMS over HDLC)", description: `HDLC through a gateway ${DLMSSIM.hdlc.host}:4060 · physical address 17 · reader client, password ${DLMSSIM.password}`,
        connection: {devices: [{id: "incomer", name: "Incomer meter", host: DLMSSIM.hdlc.host, port: 4060, framing: "hdlc", server_physical: 17, client_sap: 32, auth: "low"}]},
        secrets: {"pw-incomer": DLMSSIM.password}},
      {type: "iec62056", name: "Older meters (IEC 62056-21)", description: `serial gateway ${IECSIM.host}:${IECSIM.port} · meters 418 and 4711`,
        connection: {devices: [{id: "incomer", name: "Incomer", host: IECSIM.host, port: IECSIM.port, address: "418"}, {id: "aux", name: "Auxiliary", host: IECSIM.host, port: IECSIM.port, address: "4711"}]},
        tags: [{name: "incomer-energy", address: {code: "1.8.0"}, data_type: "float", unit: "kWh"}]},
      {type: "mbus", name: "Plant room M-Bus", description: `M-Bus gateway ${MBUSSIM.host}:${MBUSSIM.port} · heat meter at address 2; search the bus for the others`,
        connection: {host: MBUSSIM.host, port: MBUSSIM.port, devices: [{id: "heat", name: "Chiller heat meter", primary_address: 2}]},
        tags: [{name: "heat-energy", address: {quantity: "energy"}, data_type: "float", unit: "kWh"}]},
      {type: "wmbus", name: "Building B radio meters", description: `gateway ${WMSIM.host}:${WMSIM.port} (raw telegrams) · water meter 12345678 with its key; three more meters on the air`,
        connection: {receiver: "raw", host: WMSIM.host, port: WMSIM.port, devices: [{id: "water", name: "Building B water", meter_id: "12345678"}]},
        secrets: {"key-water": WMSIM.water},
        tags: [{name: "water-volume", address: {quantity: "volume"}, data_type: "float", unit: "m³"}]},
      {type: "hart", name: "Wellpad 7 HART instruments", description: `HART-IP multiplexer ${HARTSIM.mux.host} (PT-101, TT-102, FT-103 behind it) · H2S detector ${HARTSIM.gas.host} · FSK modem ${HARTSIM.serial} (polling addresses 1 and 2)`,
        connection: {devices: [{id: "mux", name: "Wellpad multiplexer", host: HARTSIM.mux.host, protocol: "tcp"}, {id: "pt-101", name: "PT-101 Wellhead pressure", via: "mux", unique_id: "21A000A101"},
          {id: "gas", name: "AT-201 H2S detector", host: HARTSIM.gas.host}, {id: "lt-301", name: "LT-301 Crude tank level", transport: "serial", serial: {device: HARTSIM.serial, baud: 1200, parity: "O"}, polling_address: 1}]},
        tags: [{name: "wellhead-pressure", address: {device: "pt-101", variable: "pv"}, data_type: "float", unit: "kPa"}]},
      {type: "wits0", name: "Rig 7 WITS0 feed", description: `EDR on TCP ${RIG.wits.host}:${RIG.wits.port} · well ZOHR-7, a block every second`,
        connection: {mode: "client", host: RIG.wits.host, port: RIG.wits.port},
        tags: [{name: "bit-depth", address: {item: "0108"}, data_type: "float", unit: "m"}, {name: "hookload", address: {item: "0114"}, data_type: "float", unit: "kN"}]},
      {type: "witsml", name: "Rig 7 WITSML store", description: `${RIG.witsml} · user ${RIG.user} / ${RIG.password} · well ZOHR-7: 48 h time log and a depth log`,
        connection: {url: RIG.witsml, username: RIG.user, devices: [{id: "surface", name: "Surface time log", uid_well: RIG.well, uid_wellbore: RIG.wellbore, uid_log: "log-time", backfill_h: 24}]},
        secrets: {password: RIG.password},
        tags: [{name: "hookload", address: {mnemonic: "HKLD"}, data_type: "float", unit: "kN"}]},
      {type: "etp", name: "Rig 7 ETP 1.2 store", description: `${RIG.etp} · user ${RIG.user} / ${RIG.password} · surface time log and depth log channels`,
        connection: {url: RIG.etp, username: RIG.user, devices: [{id: "surface", name: "Surface time log", uri: RIG.timeLog, backfill_h: 24}]},
        secrets: {password: RIG.password},
        tags: [{name: "rpm", address: {mnemonic: "RPM"}, data_type: "float", unit: "rpm"}]},
      {type: "opcda", name: "Gas plant DCS (OPC DA / HDA)", description: `OPC servers ${OPCSIM.da} and ${OPCSIM.hda} on the Windows bridge '${OPCSIM.edge}'`, edge_id: OPCSIM.edge,
        connection: {server_progid: OPCSIM.da, hda_progid: OPCSIM.hda, hda_backfill_h: 24},
        tags: [{name: "separator-pressure", address: {item_id: "Plant.Separator.PT101.PV"}, data_type: "float", unit: "bar"}]},
      {type: "ocpp", name: "Car park EV chargers", description: `chargers connect to ws://<edge>:${CSMS.port}${CSMS.prefix}/<id> · forwarded to the CSMS ${CSMS.url} · AC 1.6J and DC 2.0.1; a visitor's charger is forwarded but not recorded`,
        connection: {bind_port: CSMS.port, path_prefix: CSMS.prefix, upstream: {url: CSMS.url}, devices: [{id: "ac-1", name: "Car park AC 1", charge_point_id: "CP-AC-1"}, {id: "dc-1", name: "Fast charger DC 1", charge_point_id: "CP-DC-1"}]},
        tags: [{name: "ac-1-energy", address: {device: "ac-1", connector: 1, measurand: "Energy.Active.Import.Register"}, data_type: "float", unit: "Wh"},
          {name: "ac-1-status", address: {device: "ac-1", connector: 1, field: "status"}, data_type: "string"},
          {name: "dc-1-power", address: {device: "dc-1", connector: 1, measurand: "Power.Active.Import"}, data_type: "float", unit: "W"}]},
      {type: "sunspec", name: "Rooftop solar and battery", description: `SunSpec over Modbus TCP ${SUNSIM.host}:${SUNSIM.port} · inverter (unit 1), battery and grid meter (unit 2), small inverter (unit 3, map at 0)`,
        connection: {transport: "tcp", host: SUNSIM.host, port: SUNSIM.port, devices: [{id: "inverter", name: "50 kW inverter", unit_id: 1}, {id: "battery", name: "Battery and grid meter", unit_id: 2}]},
        acquisition: {default_scan_ms: 2000},
        tags: [{name: "pv-power", address: {device: "inverter", model: 103, point: "W"}, data_type: "float", unit: "W"},
          {name: "pv-energy", address: {device: "inverter", model: 103, point: "WH"}, data_type: "float", unit: "Wh"},
          {name: "battery-soc", address: {device: "battery", model: 802, point: "SoC"}, data_type: "float", unit: "%"}]},
      {type: "flow", name: "Core router and plant switches (flows)", description: `IPFIX from the core router ${FLOWSIM.router.host} (domain ${FLOWSIM.router.domain}) to UDP ${FLOWSIM.port}; sFlow from the plant switches (agent ${FLOWSIM.switches.agent}) to UDP ${FLOWSIM.sflow}; a NetFlow v9 router ${FLOWSIM.stranger.host} is not configured yet`,
        connection: {bind_port: FLOWSIM.port, sflow_port: FLOWSIM.sflow, devices: [{id: "core-router", name: "Core router", host: FLOWSIM.router.host, source_id: FLOWSIM.router.domain},
          {id: "plant-switches", name: "Plant switches", host: FLOWSIM.switches.host, source_id: FLOWSIM.switches.agent}]}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "wan-bps", address: {device: "core-router", metric: "bits_per_s"}, data_type: "float", unit: "bit/s"},
          {name: "modbus-bps", address: {device: "core-router", metric: "bits_per_s", filter: {protocol: "tcp", port: 502}}, data_type: "float", unit: "bit/s"},
          {name: "top-talkers", address: {device: "core-router", metric: "top_sources"}, data_type: "string"},
          {name: "uplink-in", address: {device: "plant-switches", interface: 1, counter: "in_bps"}, data_type: "float", unit: "bit/s"}]},
      {type: "websocket", name: "Plant data platform (WebSocket feed)", description: `${WSSIM.url} · bearer token ${WSSIM.token} · telemetry, batch and weather messages after a subscribe message`,
        connection: {url: WSSIM.url, auth: "bearer", subscribe: ['{"action": "subscribe", "channels": ["plant", "weather"], "auth": "${token}"}']}, secrets: {token: WSSIM.token},
        tags: [{name: "feed-flow", address: {pointer: "/values/flow", time_pointer: "/ts", match: [{pointer: "/type", equals: "telemetry"}]}, data_type: "float", unit: "m3/h"},
          {name: "feed-pump", address: {pointer: "/values/pump_running", match: [{pointer: "/type", equals: "telemetry"}]}, data_type: "bool"},
          {name: "roof-temp", address: {pointer: "/data/temp_c", time_pointer: "/time", match: [{pointer: "/type", equals: "weather"}]}, data_type: "float", unit: "°C"}]},
      {type: "grpc", name: "Leaf switch (gNMI)", description: `gNMI ${GNMISIM.host}:${GNMISIM.port} (cleartext) · user ${GNMISIM.user} / ${GNMISIM.password} · OpenConfig interfaces, CPU, PSU`,
        connection: {mode: "gnmi", host: GNMISIM.host, port: GNMISIM.port, auth: "password", username: GNMISIM.user}, secrets: {password: GNMISIM.password}, acquisition: {default_scan_ms: 5000},
        tags: [{name: "eth1-in-bps", address: {path: "/interfaces/interface[name=Ethernet1]/state/counters/in-octets", rate: true, rate_factor: 8}, data_type: "float", unit: "bit/s"},
          {name: "eth4-status", address: {path: "/interfaces/interface[name=Ethernet4]/state/oper-status", mode: "on_change"}, data_type: "string"},
          {name: "switch-cpu", address: {path: "/system/cpus/cpu[index=0]/state/total/instant"}, data_type: "float", unit: "%"}]},
      {type: "grpc", name: "MES tank service (gRPC)", description: `gRPC ${MESSIM.host}:${MESSIM.port} (cleartext, reflection) · bearer token ${MESSIM.token} · ${MESSIM.svc}`,
        connection: {mode: "generic", host: MESSIM.host, port: MESSIM.port, auth: "bearer"}, secrets: {token: MESSIM.token}, acquisition: {default_scan_ms: 5000},
        tags: [{name: "tk-1-level", address: {method: `${MESSIM.svc}/GetTank`, request: {id: "TK-1"}, pointer: "/level_m"}, data_type: "float", unit: "m"},
          {name: "tk-1-status", address: {method: `${MESSIM.svc}/GetTank`, request: {id: "TK-1"}, pointer: "/status"}, data_type: "string"},
          {name: "tk-3-live", address: {method: `${MESSIM.svc}/StreamReadings`, request: {tank_id: "TK-3", interval_ms: 2000}, pointer: "/level_m"}, data_type: "float", unit: "m"}]},
      {type: "snmp", name: "Main St corridor (NTCIP devices)", community: "public",
        description: "signal controller int-12 (NTCIP 1202), message sign vms-7 (1203), road weather station rwis-3 (1204), radar detector det-21 (1209); community public",
        devices: [["int-12", 16100, "Main St / 5th Ave signal controller"], ["vms-7", 16101, "Ring road message sign 7"], ["rwis-3", 16102, "Road weather station 3"], ["det-21", 16103, "Radar detector 21"]]
          .map(([id, port, name]) => ({id, host: "127.0.0.1", port, name}))},
      {type: "datex2", name: "Ring road traffic centre (DATEX II)", description: `${TRSIM.tmc} · measured data v2.3 and v3, site table, travel times, situations, VMS`,
        connection: {feeds: [["measured", "/v2/measured.xml.gz"], ["sites", "/v2/sites.xml"], ["traveltimes", "/v2/traveltimes.xml"], ["events", "/v3/situations.xml"], ["vms", "/v2/vms.xml"]].map(([id, u]) => ({id, url: TRSIM.tmc + u}))},
        acquisition: {default_scan_ms: 30000},
        tags: [{name: "ring-north-flow", address: {site: "RR-N-0101", quantity: "flow"}, data_type: "float", unit: "veh/h"},
          {name: "ring-north-speed", address: {site: "RR-N-0101", quantity: "speed"}, data_type: "float", unit: "km/h"},
          {name: "airport-travel-time", address: {feed: "traveltimes", site: "TT-RR-N", quantity: "travel_time"}, data_type: "float", unit: "s"},
          {name: "active-incidents", address: {feed: "events", situation: "active"}, data_type: "int"},
          {name: "vms-rr-n-01", address: {feed: "vms", vms_unit: "VMS-RR-N-01", field: "text"}, data_type: "string"}]},
      {type: "transit", name: "City buses (GTFS Realtime + SIRI)", description: `${TRSIM.bus} · API key header x-api-key: ${TRSIM.key} · 3 routes, 6 buses, a detour`,
        connection: {feeds: [{id: "gtfs", url: `${TRSIM.bus}/gtfs-rt/all.pb`, format: "gtfs-rt"}, {id: "tahrir", url: `${TRSIM.bus}/siri/service`, format: "siri", siri_request: {type: "sm", requestor: "opcare", stop: "S105"}}],
          auth: "header", header_name: "x-api-key"}, secrets: {"api-key": TRSIM.key}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "route-22-mean-delay", address: {route: "R22", field: "mean_delay"}, data_type: "float", unit: "s"},
          {name: "route-22-buses", address: {route: "R22", field: "vehicles"}, data_type: "int"},
          {name: "bus-101-delay", address: {vehicle: "BUS-101", field: "delay"}, data_type: "int", unit: "s"},
          {name: "tahrir-next-bus", address: {feed: "tahrir", stop: "S105", field: "next_arrival"}, data_type: "int", unit: "s"},
          {name: "service-alerts", address: {alerts: "active"}, data_type: "int"}]},
      {type: "surveillance", name: "Cairo airport ADS-B receiver", description: `Beast output ${TRSIM.adsb.host}:30005 · 5 flights, MSR92 squawks 7700`,
        connection: {input: "beast", host: TRSIM.adsb.host, port: 30005, receiver: {lat: TRSIM.airport[0], lon: TRSIM.airport[1]}, watch: ["QTR*"]},
        tags: [{name: "aircraft-in-view", address: {summary: "aircraft"}, data_type: "int"}, {name: "msr777-altitude", address: {aircraft: "010203", field: "altitude"}, data_type: "float", unit: "ft"},
          {name: "msr777-speed", address: {aircraft: "010203", field: "ground_speed"}, data_type: "float", unit: "kt"}, {name: "emergencies", address: {summary: "emergencies"}, data_type: "int"}]},
      {type: "surveillance", name: "Cairo ACC system tracks (ASTERIX)", description: `ASTERIX CAT021 / 048 / 062 to udp/${TRSIM.asterix} on the edge node`,
        connection: {input: "asterix", port: TRSIM.asterix, radar: {lat: TRSIM.radar[0], lon: TRSIM.radar[1]}},
        tags: [{name: "uae923-altitude", address: {callsign: "UAE923", field: "altitude"}, data_type: "float", unit: "ft"}, {name: "tracks", address: {summary: "aircraft"}, data_type: "int"}]},
      {type: "redfish", name: "Row C servers (Redfish BMCs)", description: "https://10.40.7.11 and https://10.40.7.12 · root / calvin · self-signed certificates · fan 3 of srv-c07 fails 5 min into every 15",
        connection: {devices: [{id: "srv-c07", url: "https://10.40.7.11", name: "srv-c07 (Thermal / Power)"}, {id: "srv-c08", url: "https://10.40.7.12", name: "srv-c08 (Sensors)"}],
          username: "root", tls: {insecure_skip_verify: true}}, secrets: {password: "calvin"}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "c07-cpu1-temp", address: {device: "srv-c07", sensor: "CPU1 Temp"}, data_type: "float", unit: "°C"},
          {name: "c07-inlet-temp", address: {device: "srv-c07", sensor: "System Board Inlet Temp"}, data_type: "float", unit: "°C"},
          {name: "c07-fan3", address: {device: "srv-c07", sensor: "Fan 3"}, data_type: "float", unit: "rpm"},
          {name: "c07-health", address: {device: "srv-c07", summary: "rollup_health"}, data_type: "string"},
          {name: "c07-power", address: {device: "srv-c07", summary: "power_watts"}, data_type: "float", unit: "W"},
          {name: "c08-cpu1-temp", address: {device: "srv-c08", sensor: "CPU1Temp"}, data_type: "float", unit: "°C"}]},
      {type: "ipmi", name: "Storage head 1 (IPMI)", description: "10.40.9.21 (UDP 623) · admin / Ipmi@2026 · fan 3 fails 7 min into every 15",
        connection: {devices: [{id: "stor-01", host: "10.40.9.21", name: "Storage head 1"}], username: "admin"}, secrets: {password: "Ipmi@2026"}, acquisition: {default_scan_ms: 5000},
        tags: [{name: "stor-01-cpu1", address: {device: "stor-01", sensor: "CPU1 Temp"}, data_type: "float", unit: "°C"}, {name: "stor-01-fan3", address: {device: "stor-01", sensor: "Fan3"}, data_type: "float", unit: "rpm"},
          {name: "stor-01-fan3-state", address: {device: "stor-01", sensor: "Fan3", field: "state"}, data_type: "string"}, {name: "stor-01-power", address: {device: "stor-01", summary: "power_watts"}, data_type: "float", unit: "W"}]},
      {type: "prometheus", name: "Row B exporter (Prometheus)", description: "http://10.40.8.7:9100/metrics · node, UPS, cooling (CRAH), PDU",
        connection: {targets: [{id: "row-b", url: "http://10.40.8.7:9100/metrics"}]}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "ups-a-charge", address: {metric: "ups_battery_charge_percent", labels: {ups: "ups-a"}}, data_type: "float", unit: "%"},
          {name: "ups-a-load", address: {metric: "ups_load_percent", labels: {ups: "ups-a"}}, data_type: "float", unit: "%"},
          {name: "crah-1-supply", address: {metric: "crah_supply_air_temperature_celsius", labels: {unit: "crah-1"}}, data_type: "float", unit: "°C"},
          {name: "pdu-b07-total", address: {metric: "pdu_outlet_power_watts", aggregate: "sum"}, data_type: "float", unit: "W"},
          {name: "node-cpu-busy", address: {metric: "node_cpu_seconds_total", labels: {mode: "user"}, aggregate: "sum", rate: true}, data_type: "float"}]},
      {type: "netconf", name: "Edge router 07 (NETCONF)", description: "10.40.1.7:830 · netconf / Netconf@2026 · ge-0/0/2 flaps every 4 min",
        connection: {devices: [{id: "edge-rtr-07", host: "10.40.1.7", host_key_fingerprint: DCSIM.nc.fp}], username: "netconf", notifications: true}, secrets: {password: "Netconf@2026"}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "uplink-1-in", address: {device: "edge-rtr-07", path: "/ietf-interfaces:interfaces/interface[name='ge-0/0/0']/statistics/in-octets", rate: true}, data_type: "float", unit: "B/s"},
          {name: "customer-a-status", address: {device: "edge-rtr-07", path: "/ietf-interfaces:interfaces/interface[name='ge-0/0/2']/oper-status"}, data_type: "string"},
          {name: "optic-ge0-rx", address: {device: "edge-rtr-07", path: "/opcare-optics:optics/transceiver[port='ge-0/0/0']/rx-power-dbm"}, data_type: "float", unit: "dBm"}]},
      {type: "srt", name: "Studio A and OB van (SRT)", description: "studio A encoder 10.20.1.15:9000 (passphrase Studio-A-2026, AES-256) · the OB van calls the edge node on udp/9001 from 196.218.40.7",
        connection: {streams: [{id: "studio-a", name: "Studio A encoder", host: "10.20.1.15", port: 9000, passphrase_ref: "", key_length: 32, latency_ms: 200},
          {id: "ob-van", name: "OB van uplink", mode: "listener", port: 9001, allowed_senders: ["196.218.0.0/16"], latency_ms: 500}]}, secrets: {"srt-passphrase": "Studio-A-2026"}, acquisition: {default_scan_ms: 5000},
        tags: [{name: "studio-a-bitrate", address: {stream: "studio-a", metric: "bitrate_kbps"}, data_type: "float", unit: "kbit/s"}, {name: "studio-a-rtt", address: {stream: "studio-a", metric: "rtt_ms"}, data_type: "float", unit: "ms"},
          {name: "studio-a-resolution", address: {stream: "studio-a", metric: "resolution"}, data_type: "string"}, {name: "ob-van-online", address: {stream: "ob-van", metric: "online"}, data_type: "bool"},
          {name: "ob-van-loss", address: {stream: "ob-van", metric: "loss_pct"}, data_type: "float", unit: "%"}]},
      {type: "gigevision", name: "Line 3 vision cameras (GigE Vision)", description: "192.168.50.11 (top, Mono8, streams to 239.192.50.11:50011) and 192.168.50.12 (side, BayerRG8) · controlled by the inspection PC",
        connection: {cameras: [{id: "cam-top", name: "Top inspection", host: "192.168.50.11", stream: {group: "239.192.50.11", port: 50011}}, {id: "cam-side", host: "192.168.50.12"}]}, acquisition: {default_scan_ms: 5000},
        tags: [{name: "cam-top-temp", address: {camera: "cam-top", feature: "DeviceTemperature"}, data_type: "float", unit: "°C"}, {name: "cam-top-fps", address: {camera: "cam-top", stream: "fps"}, data_type: "float", unit: "fps"},
          {name: "cam-top-incomplete", address: {camera: "cam-top", stream: "frames_incomplete"}, data_type: "int"}, {name: "cam-top-control", address: {camera: "cam-top", info: "control"}, data_type: "string"},
          {name: "cam-side-pixfmt", address: {camera: "cam-side", feature: "PixelFormat"}, data_type: "string"}]},
      {type: "dicom", name: "Radiology (DICOM)", description: "PACS_MAIN @ 10.30.0.20:104 (studies) · RIS_MWL @ 10.30.0.25:104 (worklist) · receiver on 11112 for copies from CT01, MR_SCANNER and the router",
        connection: {ae_title: "OPCARE_DAQ", nodes: [{id: "pacs", name: "Main PACS", host: "10.30.0.20", port: 104, called_ae: "PACS_MAIN"}, {id: "ris", host: "10.30.0.25", port: 104, called_ae: "RIS_MWL"}],
          time_zone: "Africa/Cairo", receiver: {port: 11112, ae_title: "OPCARE_RX", allowed_callers: [{host: "10.30.10.0/24"}, {host: "10.30.0.30", ae_title: "ROUTER"}]}}, acquisition: {default_scan_ms: 60000},
        tags: [{name: "pacs-online", address: {node: "pacs", metric: "online"}, data_type: "bool"}, {name: "ct-studies-today", address: {node: "pacs", query: {model: "study", match: {StudyDate: "today", ModalitiesInStudy: "CT"}}}, data_type: "int"},
          {name: "last-study-age", address: {node: "pacs", query: {model: "study", match: {StudyDate: "today"}}, result: "newest_age_min"}, data_type: "float", unit: "min"},
          {name: "ct01-worklist", address: {node: "ris", query: {model: "worklist", match: {ScheduledStationAETitle: "CT01", ScheduledProcedureStepStartDate: "today"}}}, data_type: "int"},
          {name: "rx-ct-images-today", address: {receiver: "images_today", modality: "CT"}, data_type: "int"}]},
      {type: "webrtc", name: "Port gate cameras (WebRTC / WHEP)", description: "https://media.port.example/gate1/whep (H.264 1080p) and /quay3/whep (VP8 720p) · bearer token whep-2026",
        connection: {endpoints: [{id: "gate-1", name: "Gate 1", url: "https://media.port.example/gate1/whep", token_ref: ""}, {id: "quay-3", url: "https://media.port.example/quay3/whep", token_ref: "", audio: false}]},
        secrets: {token: "whep-2026"}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "gate-1-online", address: {endpoint: "gate-1", metric: "online"}, data_type: "bool"}, {name: "gate-1-fps", address: {endpoint: "gate-1", metric: "video_fps"}, data_type: "float", unit: "fps"},
          {name: "gate-1-resolution", address: {endpoint: "gate-1", metric: "resolution"}, data_type: "string"}, {name: "quay-3-bitrate", address: {endpoint: "quay-3", metric: "video_bitrate_kbps"}, data_type: "float", unit: "kbit/s"}]},
      {type: "lorawan", name: "Farm sensors (ChirpStack)", description: `ChirpStack v4 on ${WLSIM.broker} · application site-sensors · cold room, water tank and greenhouse sensors (EU868)`,
        connection: {source: "chirpstack", broker_url: WLSIM.broker, chirpstack: {application_ids: ["+"]},
          devices: [{id: "cold-room-1", name: "Cold room 1", dev_eui: "70B3D57ED0050A01"}, {id: "tank-2", name: "Water tank 2", dev_eui: "70B3D57ED0050A02"}]}, acquisition: {default_scan_ms: 10000, offline_after_s: 3600},
        tags: [{name: "cold-room-1-temperature", address: {device: "cold-room-1", field: "temperatureSensor.1"}, data_type: "float", unit: "°C"},
          {name: "cold-room-1-rssi", address: {device: "cold-room-1", metric: "rssi"}, data_type: "float", unit: "dBm"},
          {name: "tank-2-distance", address: {device: "tank-2", field: "distance"}, data_type: "float", unit: "mm"},
          {name: "tank-2-uplink-loss", address: {device: "tank-2", metric: "loss_pct"}, data_type: "float", unit: "%"}]},
      {type: "lorawan", name: "Farm gateways (packet forwarder)", description: `two gateways send to UDP ${WLSIM.udpPort} from ${WLSIM.gwNet}0/24 · session keys for the cold room sensor`,
        connection: {source: "semtech_udp", semtech_udp: {port: 1700, allowed_senders: ["10.40.1.0/24"]},
          devices: [{id: "cold-room-1", dev_addr: "26011F01", decoder: "cayenne", app_s_key_ref: "", nwk_s_key_ref: ""}]},
        secrets: {"appskey-cold-room-1": "000102030405060708090a0b0c0d0e0f", "nwkskey-cold-room-1": "2b7e151628aed2a6abf7158809cf4f3c"}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "cold-room-1-temperature", address: {device: "cold-room-1", field: "temperature_1"}, data_type: "float", unit: "°C"},
          {name: "gateway-a235-online", address: {gateway: "0016c001ff10a235", metric: "online"}, data_type: "bool"}]},
      {type: "zigbee", name: "Cold store Zigbee (Zigbee2MQTT)", description: `Zigbee2MQTT on ${WLSIM.broker} · Aqara climate and door sensors, a Tuya metering plug, a Hue bulb`,
        connection: {source: "zigbee2mqtt", broker_url: WLSIM.broker, zigbee2mqtt: {base_topic: "zigbee2mqtt"},
          devices: [{id: "climate", name: "Cold room climate", friendly_name: "cold-room/climate"}, {id: "door", name: "Cold room door", friendly_name: "cold-room/door"},
            {id: "compressor", name: "Compressor plug", friendly_name: "compressor-plug"}]}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "cold-room-temperature", address: {device: "climate", property: "temperature"}, data_type: "float", unit: "°C"},
          {name: "cold-room-door-open", address: {device: "door", property: "contact"}, data_type: "bool"},
          {name: "compressor-power", address: {device: "compressor", property: "power"}, data_type: "float", unit: "W"},
          {name: "zigbee-open-for-joining", address: {network: "permit_join"}, data_type: "bool"}]},
      {type: "zigbee", name: "Cold store Zigbee (Phoscon / deCONZ)", description: `${WLSIM.deconz.url} · API key ${WLSIM.deconz.key}`,
        connection: {source: "deconz", deconz: {url: WLSIM.deconz.url, api_key_ref: ""}, devices: [{id: "climate", name: "Cold room climate", mac: "00:15:8d:00:01:a2:b3:c4"}]},
        secrets: {"api-key": WLSIM.deconz.key}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "cold-room-humidity", address: {device: "climate", property: "humidity"}, data_type: "float", unit: "%"}]},
      {type: "ble", name: "Cold chain BLE tags", description: `Ruuvi Gateway (C8:25:2D:8E:9C:2C) and a Theengs gateway on ${WLSIM.broker} · BTHome thermometer, encrypted door sensor, RuuviTag, pallet iBeacon`,
        connection: {broker_url: WLSIM.broker, gateways: [{id: "store-gw", kind: "ruuvi_gateway", mac: "C8:25:2D:8E:9C:2C"}, {id: "dock-gw", kind: "theengs"}],
          devices: [{id: "fridge", name: "Fridge thermometer", mac: "A4:C1:38:11:22:33"}, {id: "freezer-door", name: "Freezer door", mac: "3C:2E:F5:AA:BB:CC", bindkey_ref: ""},
            {id: "ruuvi", name: "Ruuvi tag", mac: "CB:B8:33:4C:88:4F"}, {id: "pallet-7", name: "Pallet 7", ibeacon: {uuid: "e2c56db5-dffb-48d2-b060-d0f5a71096e0", major: 100, minor: 7}}]},
        secrets: {"bindkey-freezer-door": "231d39c1d7cc1ab1aee224cd096db932"}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "fridge-temperature", address: {device: "fridge", field: "temperature"}, data_type: "float", unit: "°C"},
          {name: "freezer-door-open", address: {device: "freezer-door", field: "door"}, data_type: "bool"},
          {name: "pallet-7-zone", address: {device: "pallet-7", metric: "gateway"}, data_type: "string"}]},
      {type: "matter", name: "Office Matter fabric", description: `${WLSIM.matter.url} (python-matter-server) · Eve Weather, Eve Energy, Aqara door sensor, Hue bridge · OTBR ${WLSIM.matter.otbr}`,
        connection: {url: WLSIM.matter.url, otbr: {url: WLSIM.matter.otbr}, devices: [{id: "roof-weather", name: "Roof weather", node_id: 11}, {id: "compressor", name: "Compressor plug", node_id: 12},
          {id: "freezer-1", name: "Freezer 1", node_id: 14, endpoint: 3}]}, acquisition: {default_scan_ms: 10000},
        tags: [{name: "roof-temperature", address: {device: "roof-weather", measurement: "temperature"}, data_type: "float", unit: "°C"},
          {name: "compressor-power", address: {device: "compressor", measurement: "power"}, data_type: "float", unit: "W"},
          {name: "freezer-1-temperature", address: {device: "freezer-1", measurement: "temperature"}, data_type: "float", unit: "°C"},
          {name: "thread-role", address: {thread: "state"}, data_type: "string"}]},
      {type: "mtconnect", name: "VMC 07 (MTConnect agent)", description: `${MTCSIM.url} · MTConnect 2.2 · devices VMC-3Axis and Lathe-2 · sample stream`,
        connection: {url: MTCSIM.url, device: "VMC-3Axis", interval_ms: 500},
        tags: [{name: "vmc07-execution", address: {device: "VMC-3Axis", data_item: "execution"}, data_type: "string"},
          {name: "vmc07-spindle-speed", address: {device: "VMC-3Axis", data_item: "Srpm"}, data_type: "float", unit: "rpm"},
          {name: "vmc07-part-count", address: {device: "VMC-3Axis", data_item: "part_count"}, data_type: "int"},
          {name: "vmc07-x-position", address: {device: "VMC-3Axis", data_item: "Xact"}, data_type: "float", unit: "mm"},
          {name: "vmc07-spindle-temp-alarm", address: {device: "VMC-3Axis", data_item: "Stemp_cond"}, data_type: "string"}]},
      {type: "mtconnect", name: "Lathe 2 (SHDR adapter)", description: `SHDR adapter ${MTCSIM.adapter.host}:${MTCSIM.adapter.port} (no agent) · * PING / PONG heartbeat`,
        connection: {mode: "adapter", host: MTCSIM.adapter.host, port: MTCSIM.adapter.port},
        tags: [{name: "lathe2-execution", address: {key: "execution"}, data_type: "string"}, {name: "lathe2-x-position", address: {key: "Xact"}, data_type: "float", unit: "mm"}]},
      {type: "iolink", name: "Line 3 IO-Link master", description: `ifm IoT Core http://${IOLSIM.host}/ · user ${IOLSIM.user} / ${IOLSIM.password} · distance (port 1, IODD), temperature (port 2, IODD), pressure (port 3)`,
        connection: {api: "iotcore", url: `http://${IOLSIM.host}/`, auth: "basic", username: IOLSIM.user,
          devices: [{id: "tank-level", port: 1, name: "Tank 1 level sensor"}, {id: "oven-temp", port: 2, name: "Oven zone 2"}, {id: "air-pressure", port: 3, name: "Air supply"}]},
        secrets: {password: IOLSIM.password, "iodd-0": (window.__DEMO_IODDS__ || {})[1] || "", "iodd-1": (window.__DEMO_IODDS__ || {})[2] || ""}, acquisition: {default_scan_ms: 1000},
        tags: [{name: "tank-distance", address: {device: "tank-level", item: "Distance"}, data_type: "float", unit: "mm"},
          {name: "oven-temperature", address: {device: "oven-temp", item: "Temperature"}, data_type: "float", unit: "°C"},
          {name: "air-pressure", address: {device: "air-pressure", bit_offset: 0, bit_length: 32, type: "float32"}, data_type: "float", unit: "bar"},
          {name: "tank-sensor-port", address: {device: "tank-level", status: true}, data_type: "string"}]},
      {type: "opcua", name: "Machine hall (OPC UA companion specifications)", endpoint_url: HALL.url, security_policy: "None", security_mode: "None",
        description: "EUROMAP 77 moulding machine IMM-07, umati machine tool DMU-50, PackML filler, Weihenstephan labeller: use Find machines"},
      {type: "iec61850", name: "Wind turbine WTG07 (IEC 61400-25)", host: WTG.host, port: WTG.port, ied_name: WTG.name, description: "3.6 MW turbine: WTUR, WROT, WGEN, WNAC, WMET, WALM; gusty wind; a fault for 30 s every 10 min; 2 reports",
        reports: [{rcb_ref: `${WTG.ld}/LLN0.BR.brcbOp`, buffered: true, trigger_options: ["dchg", "qchg", "gi"]}, {rcb_ref: `${WTG.ld}/LLN0.RP.urcbMX`, buffered: false, trigger_options: ["dchg", "qchg", "gi"]}],
        tags: [{name: "wtg07-power", address: {object_ref: `${WTG.ld}/WTUR1.W.mag.f`, fc: "MX"}, data_type: "float", unit: "kW"},
          {name: "wtg07-wind", address: {object_ref: `${WTG.ld}/WNAC1.WdSpd.mag.f`, fc: "MX"}, data_type: "float", unit: "m/s"},
          {name: "wtg07-state", address: {object_ref: `${WTG.ld}/WTUR1.TurSt.actSt`, fc: "ST"}, data_type: "int"}]},
      {type: "can", name: "Genset 1 CAN bus", description: `CAN-to-Ethernet gateway ${VMSIM.canet.host}:${VMSIM.canet.port} · J1939 engine (address 0), CANopen I/O node 5, body controller (use the demo's DBC file in step 3)`,
        connection: {adapter: "canet", transport: "tcp", host: VMSIM.canet.host, port: VMSIM.canet.port, request_pgns: [{pgn: 65253, device: "engine", interval_s: 30}],
          devices: [{id: "engine", name: "Genset 1 engine", kind: "j1939", source_address: 0}, {id: "io", name: "CANopen I/O node", kind: "canopen", node_id: 5}, {id: "body", name: "Body controller", kind: "frames"}]},
        dbc: window.__DEMO_DBC__ || "",
        tags: [{name: "engine-speed", address: {device: "engine", spn: 190}, data_type: "float", unit: "rpm"}, {name: "generator-power", address: {device: "engine", spn: 2452}, data_type: "float", unit: "W"},
          {name: "active-faults", address: {device: "engine", dm1: "active_count"}, data_type: "int"}]},
      {type: "nmea2000", name: "MV Opcare Pioneer NMEA 2000", description: `YDWG-02 RAW ${VMSIM.ydwg.host}:${VMSIM.ydwg.port} · twin engines, tanks, batteries, GNSS, depth, wind`,
        connection: {adapter: "ydraw", transport: "tcp", host: VMSIM.ydwg.host, port: VMSIM.ydwg.port, allow_requests: true},
        tags: [{name: "latitude", address: {pgn: 129025, field: "latitude"}, data_type: "float", unit: "°"}, {name: "port-engine-rpm", address: {pgn: 127488, field: "speed", instance: 0}, data_type: "float", unit: "rpm"}]},
      {type: "ais", name: "Port Said AIS receiver", description: `AIS receiver ${VMSIM.ais.host}:${VMSIM.ais.port} · five vessels, a base station and a buoy`,
        connection: {mode: "client", host: VMSIM.ais.host, port: VMSIM.ais.port, devices: [{id: "receiver", kind: "receiver"}, {id: "pioneer", name: "MT Opcare Pioneer", mmsi: 622123456}]},
        tags: [{name: "vessels-in-range", address: {device: "receiver", field: "vessels"}, data_type: "int"}, {name: "pioneer-latitude", address: {device: "pioneer", field: "latitude"}, data_type: "float", unit: "°"}]},
      {type: "teltonika", name: "Cairo delivery fleet", description: `trackers connect to TCP ${VMSIM.tel} · truck 07 (IMEI 356307042441013) and van 12 (356307042441021); one unknown tracker is refused`,
        connection: {bind_port: VMSIM.tel, devices: [{id: "truck-07", name: "Truck 07", imei: "356307042441013"}, {id: "van-12", name: "Van 12", imei: "356307042441021"}]},
        tags: [{name: "truck-07-speed", address: {device: "truck-07", field: "speed"}, data_type: "int", unit: "km/h"}, {name: "truck-07-volts", address: {device: "truck-07", io: 66}, data_type: "float", unit: "V"}]},
      {type: "udp", name: "GNSS and weather station", bind_port: STATION.port, senders: [{id: "station", host: "127.0.0.1", name: "GNSS + weather station"}]}]}};
  }

  // ------------------------------------------------------------------ API
  const json = (body, status = 200) => new Response(status === 204 ? null : JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});
  const err = (status, code, message, details) => json({error: {code, message, ...(details ? {details} : {})}}, status);
  const sleep = (ms) => new Promise((res) => setTimeout(res, ms));
  function prepare(body, create, sid) {
    if (!body || typeof body !== "object") return [null, err(400, "BAD_REQUEST", "body must be a JSON object")];
    const id = sid || body.source_id, existing = sources.get(id);
    if (create && existing) return [null, err(409, "EXISTS", `source ${id} already exists`)];
    if (!create && !existing) return [null, err(404, "NOT_FOUND", `source ${id} not found`)];
    const doc = {spec: "1.0", revision: existing ? existing.config.revision + 1 : 1, enabled: true, ...JSON.parse(JSON.stringify(body)), source_id: id};
    doc.spec = "1.0"; doc.revision = existing ? existing.config.revision + 1 : 1;
    if (!["modbus", "udp", "snmp", "mqtt", "opcua", "dnp3", "iec61850", "iec104", "bacnet", "camera", "sql", "rest", "file", "hl7", "astm", "sdc", "fhir", "knx", "lon", "enip", "profinet", "s7", "melsec", "fins", "coap", "lwm2m", "amqp", "dlms", "iec62056", "mbus", "wmbus", "hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"].includes(doc.type)) return [null, err(422, "CONNECTOR_UNAVAILABLE", `no ${doc.type} connector is installed yet; available: ['ais', 'amqp', 'astm', 'bacnet', 'camera', 'can', 'coap', 'datex2', 'dicom', 'dlms', 'dnp3', 'enip', 'etp', 'fhir', 'file', 'fins', 'gigevision', 'flow', 'grpc', 'hart', 'hl7', 'iec104', 'iec61850', 'iec62056', 'iolink', 'ipmi', 'knx', 'lon', 'lwm2m', 'mbus', 'melsec', 'modbus', 'mqtt', 'mtconnect', 'netconf', 'nmea2000', 'ocpp', 'opcda', 'opcua', 'profinet', 'prometheus', 'redfish', 'rest', 's7', 'sdc', 'snmp', 'sql', 'srt', 'sunspec', 'surveillance', 'teltonika', 'transit', 'udp', 'webrtc', 'websocket', 'wits0', 'witsml', 'wmbus']`)];
    const errors = doc.type === "modbus" ? validate(doc) : validateOther(doc);
    if (errors.length) return [null, err(422, "CFG_INVALID", "configuration is not valid", errors)];
    const taken = doc.points.map((p) => p.tag_id).filter((t) => tagOwner.has(t) && tagOwner.get(t) !== id);
    if (taken.length) return [null, err(409, "TAG_IN_USE", "tag ids already belong to another source", taken)];
    return [doc, null];
  }
  function save(doc, user, create) {
    const prev = sources.get(doc.source_id);
    if (prev) prev.config.points.forEach((p) => { if (!doc.points.some((q) => q.tag_id === p.tag_id)) { tagOwner.delete(p.tag_id); latest.delete(p.tag_id); } });
    sources.set(doc.source_id, {...(prev || {}), config: doc, updated_by: user, updated_ms: now(), status: prev?.status});
    doc.points.forEach((p) => tagOwner.set(p.tag_id, doc.source_id));
    audit.unshift({ts: iso(now()), user, action: create ? "create_source" : "update_source", target: doc.source_id, detail: `revision ${doc.revision}`});
    const restart = !prev || JSON.stringify(prev.config.connection) !== JSON.stringify(doc.connection) || prev.config.enabled !== doc.enabled;
    if (restart) startSource(doc.source_id);
    event(doc.source_id, "config.applied", "info", `Configuration revision ${doc.revision} applied`, {attrs: {revision: doc.revision}});
  }
  function readAddress(cfg, address, data_type) {
    const dev = devicesOf(cfg).find((d) => d.id === devOfPoint(cfg, {address}));
    if (!dev || !deviceReachable(cfg, dev, now())) return {v: null, q: 24};
    return pointValue(cfg, {tag_id: "adhoc", address: {...address, ...(address.transform === "rate" ? {transform: "none"} : {})}, data_type}, now()) || {v: null, q: 4};
  }
  async function testConnection(cfg) {
    if (RECORD_TYPES.includes(cfg.type)) return recordsTest(cfg);
    if (MED_TYPES.includes(cfg.type)) return medTest(cfg);
    if (BLD_TYPES.includes(cfg.type)) return bldTest(cfg);
    if (PLC_TYPES.includes(cfg.type)) return plcTest(cfg);
    if (AREA_TYPES.includes(cfg.type)) return areaTest(cfg);
    if (IOT_TYPES.includes(cfg.type)) return iotTest(cfg);
    if (METER_TYPES.includes(cfg.type)) return meterTest(cfg);
    if (OG_TYPES.includes(cfg.type)) return ogTest(cfg);
    if (cfg.type === "camera") {
      await sleep(rnd(400, 800));
      const w = camWhich(cfg);
      if (w.error) { await sleep(w.error.code === "CONN_TIMEOUT" ? 900 : 100); return {devices: [{id: "camera", ok: false, latency_ms: w.error.code === "CONN_TIMEOUT" ? 10000 : r(rnd(8, 20), 1), error: w.error}]}; }
      if (w.cam === CAM.bay && bayDown(now())) return {devices: [{id: "camera", ok: false, latency_ms: r(rnd(5, 9), 1), error: {code: "PROTOCOL_ERROR", message: "RTSP DESCRIBE answered 503"}}]};
      return {devices: [{id: "camera", ok: true, latency_ms: r(rnd(40, 90), 1), info: {...(w.onvif ? {manufacturer: "Opcare", model: "SIM-CAM 4K", firmware: "2.4.1",
        serial: "SIM18080", hardware: "SIM-HW-1", profile: cfg.connection.profile_token === "sub" ? "SubStream (sub)" : "MainStream (main)", profiles: 2, event_topics: 4} : {}),
        stream_uri: w.onvif ? (cfg.connection.profile_token === "sub" ? "rtsp://127.0.0.1:18554/stream2" : CAM.gate.rtsp) : w.cam.rtsp, codec: "H.264", resolution: w.cam.res}}]};
    }
    if (cfg.type === "bacnet") {
      await sleep(rnd(200, 400));
      return {devices: await Promise.all((cfg.connection.devices || []).map(async (d) => {
        const f = bmsDevice(d);
        if (f.error) { await sleep(700); return {id: d.id, ok: false, latency_ms: f.error.code === "CONN_TIMEOUT" ? 9000 : r(rnd(3, 9), 1), error: f.error}; }
        return {id: d.id, ok: true, latency_ms: r(f.dev.network ? rnd(25, 60) : rnd(2, 8), 1), info: bmsInfo(f)}; }))};
    }
    if (cfg.type === "iec104") {
      await sleep(rnd(200, 400));
      const a = gwAccess(cfg), c = cfg.connection;
      if (a.error) { await sleep(600); return {devices: [{id: "station", ok: false, latency_ms: a.host ? r(rnd(20, 40), 1) : (c.t0_s ?? 30) * 1000, error: a.error}]}; }
      const counts = {};
      Object.values(GW_OBJECTS).forEach(([t]) => { if (GW_FAM[t] !== "IT") counts[GW_LABEL[GW_FAM[t]]] = (counts[GW_LABEL[GW_FAM[t]]] || 0) + 1; });
      return {devices: [{id: "station", ok: true, latency_ms: r(rnd(4, 12), 1), info: {host: `${a.host.host}:${a.host.port ?? 2404}`,
        common_addresses: c.common_addresses.map(Number), objects: counts, tls: false}}]};
    }
    if (cfg.type === "iec61850") {
      await sleep(rnd(200, 400));
      const a = iecAccess(cfg), c = cfg.connection;
      if (a.error) { await sleep(600); return {devices: [{id: "ied", ok: false, latency_ms: c.timeout_ms ?? 10000, error: a.error}]}; }
      return {devices: [{id: "ied", ok: true, latency_ms: r(rnd(2, 8), 1), info: {logical_devices: [a.ied.ld], vendor: "Opcare", software: a.ied === IEDS[0] ? "1.0" : "2.4",
        report_control_blocks: 2, datasets: 2}}]};
    }
    if (cfg.type === "dnp3") {
      await sleep(rnd(150, 350));
      const a = dnpAccess(cfg), c = cfg.connection;
      if (a.error) { await sleep(800); return {devices: [{id: "outstation", ok: false, latency_ms: c.response_timeout_ms ?? 5000, error: a.error}]}; }
      return {devices: [{id: "outstation", ok: true, latency_ms: r(rnd(2, 9), 1), info: {outstation: RTU.outstation, master: RTU.master,
        points: {"Binary input": 4, "Double-bit input": 2, "Counter": 2, "Analog input": 10}, iin: ["CLASS_2_EVENTS"], tls: false}}]};
    }
    if (cfg.type === "opcua") {
      await sleep(rnd(300, 600));
      const a = uaAccess(cfg), c = cfg.connection;
      if (a.error) return {devices: [{id: "server", ok: false, latency_ms: r(rnd(20, 60), 1), error: a.error,
        ...(a.endpoints ? {info: {endpoints: UA.offered.map((x) => x.replace("|", "/")), ...(a.cert ? {server_thumbprint: UA.thumb, server_certificate: UA.cert} : {})}} : {})}]};
      if (isHall(cfg)) return {devices: [{id: "server", ok: true, latency_ms: r(rnd(40, 70), 1), info: {endpoint: c.endpoint_url, security: "None/None", server: "Opcare demo · Machine hall",
        server_state: "Running", product: "Opcare demo · Machine hall", namespaces: ["http://opcfoundation.org/UA/DI/", "http://opcfoundation.org/UA/Machinery/", "http://opcfoundation.org/UA/MachineTool/",
          "http://opcfoundation.org/UA/PlasticsRubber/IMM2MES/", "http://opcfoundation.org/UA/PackML/", "http://opcfoundation.org/UA/Weihenstephan/", HALL.ns]}}]};
      return {devices: [{id: "server", ok: true, latency_ms: r(rnd(40, 70), 1), info: {endpoint: c.endpoint_url,
        security: c.security_policy === "None" ? "None/None" : `${c.security_policy}/${c.security_mode}`, server: "Opcare demo · Bottling line 1 PLC",
        server_thumbprint: UA.thumb, server_state: "Running", product: "Opcare demo · Bottling line 1 PLC", namespaces: [UA.ns]}}]};
    }
    if (cfg.type === "mqtt") {
      await sleep(rnd(200, 450));
      const c = cfg.connection, ok = brokerOk(cfg);
      return {devices: [ok ? {id: "broker", ok: true, latency_ms: r(rnd(3, 9), 1), info: {broker: c.broker_url.replace(/^mqtts?:\/\//, ""), tls: c.broker_url.startsWith("mqtts"),
        protocol: c.protocol_version === "3.1.1" ? "3.1.1" : "5.0", subscriptions: Object.fromEntries(c.subscriptions.map((x) => [x.topic_filter, `QoS ${x.qos ?? 1}`]))}}
        : {id: "broker", ok: false, latency_ms: 0, error: (c.auth || "anonymous") !== "anonymous" && c.broker_url.replace(/\/$/, "") === BROKER
          ? {code: "AUTH_FAILED", message: "broker refused the connection: not authorized (the demo broker allows anonymous access)"}
          : {code: "CONN_REFUSED", message: `cannot connect to ${c.broker_url} (in this demo the broker is ${BROKER})`}}]};
    }
    if (cfg.type === "udp") {
      const heard = cfg.connection.senders.some((x) => stationHeard(cfg, x)), listen = Math.min(30, Math.max(3, (cfg.acquisition?.request_timeout_ms || 5000) / 1000));
      await sleep(heard ? 1200 : Math.min(listen * 1000, 4000));
      return {devices: cfg.connection.senders.map((x) => stationHeard(cfg, x)
        ? {id: x.id, ok: true, latency_ms: 0, info: {from: STATION.host, datagrams: 3, format: "json, nmea"}}
        : {id: x.id, ok: false, latency_ms: listen * 1000, error: {code: "CONN_TIMEOUT", message: `no datagram from ${x.host} on udp port ${cfg.connection.bind_port} within ${listen} s` +
          (Number(cfg.connection.bind_port) !== STATION.port ? " (in this demo the station sends to port 5514)" : "")}})};
    }
    if (cfg.type === "snmp") {
      await sleep(rnd(150, 400));
      return {devices: cfg.connection.devices.map((d) => {
        const acc = snmpAccess(cfg, d);
        if (acc.error) return {id: d.id, ok: false, latency_ms: cfg.acquisition?.request_timeout_ms || 2000, error: acc.error};
        const m = mib(acc.kind, now());
        return {id: d.id, ok: true, latency_ms: r(rnd(1, 4), 1), info: {sysName: m["1.3.6.1.2.1.1.5.0"][1], sysDescr: m["1.3.6.1.2.1.1.1.0"][1], uptime_s: Math.floor(m["1.3.6.1.2.1.1.3.0"][1] / 100)}};
      })};
    }
    const pump = isPump(cfg.connection);
    if (!pump && cfg.source_id !== "modbus-mcc-01") await sleep(Number(cfg.acquisition?.request_timeout_ms) || 1000);
    return {devices: cfg.connection.devices.map((d) => {
      const ok = cfg.source_id === "modbus-mcc-01" ? deviceReachable(cfg, d, now()) : pump && Number(d.unit_id) === PUMP.unit;
      return ok ? {id: d.id, ok: true, latency_ms: r(rnd(2, 9), 1)}
        : {id: d.id, ok: false, latency_ms: Number(cfg.acquisition?.request_timeout_ms) || 1000,
          error: {code: "CONN_TIMEOUT", message: pump ? `No response from unit ${d.unit_id}` : `No response from ${cfg.connection.host}:${cfg.connection.port} (in this demo, only the simulated devices answer)`}};
    })};
  }
  function listSources() {
    return [...sources.values()].map((s) => ({source_id: s.config.source_id, site: s.config.site, type: s.config.type, name: s.config.name,
      enabled: s.config.enabled, revision: s.config.revision, updated: iso(s.updated_ms), updated_by: s.updated_by,
      state: s.status?.state || "unknown", status: s.status || null})).sort((a, b) => (a.site + a.source_id).localeCompare(b.site + b.source_id));
  }
  function listTags(url) {
    const src = url.searchParams.get("source"), q = url.searchParams.get("q");
    const out = [];
    sources.forEach((s) => s.config.points.forEach((p) => {
      if (p.enabled === false || (src && s.config.source_id !== src) || (q && !p.tag_id.includes(q))) return;
      const l = latest.get(p.tag_id);
      out.push({tag_id: p.tag_id, source_id: s.config.source_id, site: s.config.site, data_type: p.data_type, unit: p.unit || null,
        v: l ? l.v : null, q: l ? l.q : null, ts: l?.ts || null, rx: l?.rx || null, f: l?.f || null});
    }));
    calcs.forEach((c, t) => { if ((src && src !== "calc") || (q && !t.includes(q))) return; const l = latest.get(t);
      out.push({tag_id: t, source_id: "calc", site: c.doc.site, data_type: c.doc.data_type, unit: c.doc.unit || null, v: l ? l.v : null, q: l ? l.q : null, ts: l?.ts || null, rx: l?.rx || null, f: null}); });
    return out.sort((a, b) => a.tag_id.localeCompare(b.tag_id));
  }


  // ------------------------------------------------------------------ user accounts (as daq_platform/accounts.py)
  const ROLE_RANK = {viewer: 1, operator: 2, engineer: 3, admin: 4};
  const ROLE_TEXT = {viewer: "Sees live values, history and events", operator: "Same as viewer today; will acknowledge alarms when alarms are added",
    engineer: "Operator + adds and changes data sources", admin: "Engineer + deletes sources and manages users"};
  const DEMO_LOGIN = {username: "admin", password: "Opcare@2026"};
  const users = new Map();
  const certThumbs = new Map();       // OPC UA client certificate name -> thumbprint
  const sessions = new Map();         // token -> username
  function addUser(username, name, role, password, mustChange, email = null) {
    users.set(username, {username, name, email, role, password, active: true, must_change_password: mustChange,
      created: iso(now()), updated: iso(now()), last_login: null});
  }
  addUser("admin", "Khaled (administrator)", "admin", DEMO_LOGIN.password, false);
  addUser("ahmed.hassan", "Ahmed Hassan", "engineer", "Engineer@2026", false, "ahmed@example.com");
  addUser("control.room", "Control Room", "viewer", "Viewer@2026", false);
  const publicUser = (u) => { const {password, ...rest} = u; return rest; };
  const tenants = new Map();                     // customers (7.1)
  function passwordProblem(pw, username) {
    if (typeof pw !== "string" || pw.length < 10) return "the password needs at least 10 characters";
    if (!/[A-Za-z]/.test(pw) || !/\d/.test(pw)) return "the password needs letters and at least one digit";
    if (username && pw.toLowerCase().includes(username.toLowerCase())) return "the password must not contain the user name";
    return null;
  }
  const NO_LOGIN = new Set(["/api/health", "/api/login"]);
  const PW_ALLOWED = new Set(["/api/me", "/api/me/password", "/api/logout"]);
  function whoIs(token, path) {
    const u = users.get(sessions.get(token));
    if (!u || !u.active) return {error: err(401, "UNAUTHORIZED", "please sign in")};
    if (u.must_change_password && !PW_ALLOWED.has(path)) return {error: err(403, "PASSWORD_CHANGE_REQUIRED", "change your password first")};
    return {u};
  }
  function needs(path, method) {
    if (path.startsWith("/api/users") || path.startsWith("/api/tenants") || (path.startsWith("/api/sources/") && method === "DELETE")) return "admin";
    if (path.startsWith("/api/secrets") || path === "/api/opcua-certificate" || path === "/api/sources-check" || path === "/api/sources-test" || path === "/api/sources-browse" ||
      (path.startsWith("/api/sources") && method !== "GET" && !/\/admin\/(ping|get_diagnostics)$/.test(path))) return "engineer";
    if (path === "/api/audit") return "admin";
    if (path === "/api/analytics/settings") return method === "GET" ? "engineer" : "admin";
    if (path === "/api/analytics/run") return "engineer";
    if (path === "/api/analytics/backtest" && method !== "GET") return "admin";
    if (path.startsWith("/api/insights/") && path.endsWith("/feedback")) return "operator";
    if (path === "/api/predictive/run" || path === "/api/predictive/settings") return method === "PUT" ? "admin" : "engineer";
    if (path.startsWith("/api/work-orders/") && method === "PATCH") return "engineer";
    if (path.startsWith("/api/assets/") && method === "DELETE") return "admin";
    if (path.startsWith("/api/assets") && path.endsWith("/auto-bind")) return "viewer";
    if (path.startsWith("/api/assets") && method !== "GET") return "engineer";
    if (path.startsWith("/api/templates/") && method === "DELETE") return "admin";
    if (path === "/api/history-settings" && method === "PUT") return "admin";
    if (path.startsWith("/api/calcs/") && method === "DELETE") return "admin";
    if (path.startsWith("/api/alarm-rules") && method !== "GET") return "engineer";
    if (path.startsWith("/api/screens") && method !== "GET") return "engineer";
    if (path.startsWith("/api/reports") && method !== "GET") return "engineer";
    if (path.startsWith("/api/energy/bills")) return "operator";
    if (path.startsWith("/api/energy") && method !== "GET" && path !== "/api/energy/cost") return "engineer";
    if ((path.startsWith("/api/notify/channels") || path === "/api/notify/settings") && method !== "GET") return "admin";
    if (path.startsWith("/api/notify/") && !["/api/notify/log", "/api/notify/pages"].includes(path)) return "engineer";
    if (path.startsWith("/api/notify")) return "operator";
    if (path.startsWith("/api/alarms") && method !== "GET") return "operator";
    if (path.startsWith("/api/calcs") && method !== "GET") return "engineer";
    if (path.startsWith("/api/templates") && method !== "GET") return "engineer";
    return "viewer";
  }
  async function accountsApi(method, p, body, who, token) {
    let m;
    if (p === "/api/login") {
      const name = String(body?.username || "").trim().toLowerCase(), u = users.get(name);
      await sleep(250);
      if (!u || !u.active || u.password !== body?.password) {
        audit.unshift({ts: iso(now()), user: name || "?", action: "login_failed", target: name || "?", detail: ""});
        return err(401, "LOGIN_FAILED", "user name or password is not correct");
      }
      const tok = crypto.randomUUID ? crypto.randomUUID() + crypto.randomUUID() : String(Math.random()).slice(2) + Date.now();
      sessions.set(tok, name); u.last_login = iso(now());
      audit.unshift({ts: iso(now()), user: name, action: "login", target: name, detail: ""});
      return json({token: tok, expires_ms: now() + 12 * 3600e3, user: name, name: u.name, role: u.role, must_change_password: u.must_change_password, kind: "session"});
    }
    if (p === "/api/logout") { sessions.delete(token); audit.unshift({ts: iso(now()), user: who.username, action: "logout", target: who.username, detail: ""}); return json(null, 204); }
    if (p === "/api/live/ticket") return json({ticket: "demo", expires_s: 30});
    if (p === "/api/me") return json({user: who.username, name: who.name, role: who.role, must_change_password: who.must_change_password, kind: "session"});
    if (p === "/api/me/password") {
      if (body?.current !== who.password) return err(400, "BAD_PASSWORD", "the current password is not correct");
      const prob = passwordProblem(body?.new, who.username);
      if (prob) return err(400, "WEAK_PASSWORD", prob);
      if (body.new === who.password) return err(400, "WEAK_PASSWORD", "choose a password different from the current one");
      who.password = body.new; who.must_change_password = false;
      audit.unshift({ts: iso(now()), user: who.username, action: "change_password", target: who.username, detail: ""});
      return json(null, 204);
    }
    // customers (roadmap 7.1): kept in the page; single sign-on itself needs the real platform
    if (p === "/api/tenants" && method === "GET") {
      const sites = [...new Set([...sources.values()].map((x) => x.config?.site || x.site).filter(Boolean))].sort();
      return json({tenants: [...tenants.values()].map((t) => ({...t, users: [...users.values()].filter((u) => u.tenant === t.tenant_id).length})),
        sites, roots: aTree().assets.filter((x) => !x.parent_id).map((x) => ({asset_id: x.asset_id, name: x.name, kind: x.kind}))});
    }
    if ((m = p.match(/^\/api\/tenants\/([a-z0-9][a-z0-9-]{1,39})$/)) && method === "PUT") {
      if (!String(body?.name || "").trim()) return err(400, "BAD_REQUEST", "name");
      const sso = (body.sso || []).map(({client_secret, bind_password, ...x}) => ({...x, has_secret: !!(client_secret || bind_password)}));
      const t = {tenant_id: m[1], name: body.name.trim(), name_ar: body.name_ar || null, sites: body.sites || [], roots: body.roots || [], sso, active: true};
      tenants.set(m[1], t);
      audit.unshift({ts: iso(now()), user: who.username, action: "tenant.save", target: m[1], detail: `sites ${JSON.stringify(t.sites)}`});
      return json({...t, users: 0});
    }
    if (p === "/api/users" && method === "GET") return json({users: [...users.values()].sort((a, b) => a.username.localeCompare(b.username)).map(publicUser),
      roles: ROLE_TEXT, tenants: [...tenants.values()].map((t) => ({tenant_id: t.tenant_id, name: t.name}))});
    if (p === "/api/users" && method === "POST") {
      const name = String(body?.username || "").trim().toLowerCase();
      if (!/^[a-z0-9][a-z0-9._-]{1,31}$/.test(name)) return err(400, "BAD_REQUEST", "user name: 2-32 lower case letters, digits, dot, dash or underscore");
      if (!ROLE_RANK[body.role]) return err(400, "BAD_REQUEST", "role must be one of viewer, operator, engineer, admin");
      const prob = passwordProblem(body.password, name);
      if (prob) return err(400, "WEAK_PASSWORD", prob);
      if (users.has(name)) return err(409, "EXISTS", `user ${name} already exists`);
      addUser(name, String(body.name || "").trim() || name, body.role, body.password, body.must_change_password !== false, body.email || null);
      if (body.tenant && tenants.has(body.tenant)) { const u = users.get(name); u.tenant = body.tenant; u.roles = body.roles || []; u.source = "local"; }
      audit.unshift({ts: iso(now()), user: who.username, action: "create_user", target: name, detail: `role ${body.role}`});
      return json(publicUser(users.get(name)), 201);
    }
    if ((m = p.match(/^\/api\/users\/([^/]+)(\/password)?$/))) {
      const name = decodeURIComponent(m[1]), u = users.get(name);
      if (!u) return err(404, "NOT_FOUND", `user ${name} not found`);
      const admins = [...users.values()].filter((x) => x.role === "admin" && x.active).length;
      const endSessions = () => [...sessions].forEach(([t, n]) => { if (n === name && t !== token) sessions.delete(t); });
      if (m[2]) {
        const prob = passwordProblem(body?.password, name);
        if (prob) return err(400, "WEAK_PASSWORD", prob);
        u.password = body.password; u.must_change_password = name !== who.username; endSessions();
        audit.unshift({ts: iso(now()), user: who.username, action: "reset_password", target: name, detail: ""});
        return json(null, 204);
      }
      if (method === "DELETE") {
        if (name === who.username) return err(400, "SELF", "you cannot delete your own account");
        if (u.role === "admin" && u.active && admins <= 1) return err(400, "LAST_ADMIN", "the platform must keep at least one active admin");
        users.delete(name); endSessions();
        audit.unshift({ts: iso(now()), user: who.username, action: "delete_user", target: name, detail: ""});
        return json(null, 204);
      }
      const role = body?.role ?? u.role, active = body?.active ?? u.active;
      if (!ROLE_RANK[role]) return err(400, "BAD_REQUEST", "role must be one of viewer, operator, engineer, admin");
      if (name === who.username && (role !== "admin" || !active)) return err(400, "SELF", "you cannot remove your own admin role or disable yourself");
      if (u.role === "admin" && u.active && (role !== "admin" || !active) && admins <= 1) return err(400, "LAST_ADMIN", "the platform must keep at least one active admin");
      const changes = [role !== u.role ? `role ${role}` : null, active !== u.active ? `active ${active}` : null].filter(Boolean).join(", ") || "details";
      Object.assign(u, {role, active: Boolean(active), name: String(body?.name ?? u.name).trim() || name, email: body?.email ?? u.email, updated: iso(now())});
      if (!u.active) endSessions();
      audit.unshift({ts: iso(now()), user: who.username, action: "update_user", target: name, detail: changes});
      return json(publicUser(u));
    }
    return null;
  }


  // ------------------------------------------------------------------ asset model (as daq_platform/assets.py)
  const A_KINDS = ["enterprise", "site", "area", "unit", "equipment"];
  const A_LABEL = {enterprise: "Enterprise", site: "Site", area: "Area", unit: "Unit", equipment: "Equipment"};
  const A_PARENTS = {enterprise: [null], site: [null, "enterprise"], area: ["site"], unit: ["area"], equipment: ["area", "unit", "equipment"]};
  const A_ID = /^[a-z0-9][a-z0-9._-]{0,99}$/, A_ROLE = /^[a-z][a-z0-9_]{0,63}$/;
  let aSeeded = false;
  const assetsDb = new Map(), assetTags = new Map();   // asset_id -> asset; asset_id -> [{role, tag_id}]
  function knownTags() { const k = new Map(); sources.forEach((s) => s.config.points.forEach((pt) => k.set(pt.tag_id, {pt, s})));
    calcs.forEach((c, t) => k.set(t, {pt: {tag_id: t, data_type: c.doc.data_type, unit: c.doc.unit}, s: {config: {source_id: "calc", site: c.doc.site}}})); return k; }
  function aSeed() {
    for (const a of (window.__DEMO_ASSETS__?.assets || [])) {
      assetsDb.set(a.asset_id, {asset_id: a.asset_id, parent_id: a.parent_id || null, kind: a.kind, name: a.name, description: a.description || "",
        attrs: a.attrs || {}, sort: a.sort || 0, template: a.template || null, updated: iso(now()), updated_by: "khaled"});
      if (a.tags?.length) assetTags.set(a.asset_id, a.tags.map((t) => ({role: t.role, tag_id: t.tag_id})));
    }
  }
  function aAllowed(kind) { return A_KINDS.filter((k) => A_PARENTS[k].includes(kind)); }
  function aPath(id) { const out = []; let a = assetsDb.get(assetsDb.get(id)?.parent_id); while (a) { out.unshift({asset_id: a.asset_id, name: a.name, kind: a.kind}); a = assetsDb.get(a.parent_id); } return out; }
  function aBrief(a) { const {updated_by, ...r} = a; return {...r, tags: (assetTags.get(a.asset_id) || []).length}; }
  function aTree() {
    return {kinds: A_KINDS.map((k) => ({id: k, label: A_LABEL[k], parents: A_PARENTS[k], children: aAllowed(k)})), count: assetsDb.size,
      assets: [...assetsDb.values()].sort((x, y) => (x.sort - y.sort) || x.name.localeCompare(y.name)).map(aBrief)};
  }
  function aDetail(id) {
    const a = assetsDb.get(id); if (!a) return err(404, "NOT_FOUND", `no asset '${id}'`);
    const k = knownTags();
    const tag_bindings = (assetTags.get(id) || []).map((b) => { const t = k.get(b.tag_id), l = latest.get(b.tag_id);
      return {...b, known: !!t, source_id: t?.s.config.source_id || null, data_type: t?.pt.data_type || null, unit: t?.pt.unit || null,
        v: l ? l.v : null, q: l ? l.q : null, ts: l?.ts || null}; });
    const children = [...assetsDb.values()].filter((c) => c.parent_id === id).sort((x, y) => x.name.localeCompare(y.name)).map(aBrief);
    const out = {...a, path: aPath(id), children, tag_bindings, allowed_children: aAllowed(a.kind)};
    if (a.template) { const t = allTpl().get(a.template);
      if (!t) out.template_info = {template_id: a.template, name: a.template, missing: true};
      else { out.template_info = {template_id: t.template_id, name: t.name, version: t.version || 1, industry: t.industry, builtin: t.builtin, attributes: t.attributes};
        out.conformance = conformance(t, a.attrs || {}, tag_bindings); } }
    return json(out);
  }
  function aCheck(next, tags) {
    const errs = [], k = knownTags(), seen = new Map(), tpls = allTpl();
    next.forEach((a, id) => {
      if (!A_KINDS.includes(a.kind)) { errs.push(`${id}/kind: '${a.kind}' is not one of ${A_KINDS.join(", ")}`); return; }
      if (a.template) { const t = tpls.get(a.template);
        if (!t) errs.push(`${id}: template '${a.template}' does not exist`);
        else { if (t.kind !== a.kind) errs.push(`${id}: template ${t.name} is for a ${t.kind}, not a ${a.kind}`); checkAttrs(t, a.attrs || {}).forEach((x) => errs.push(`${id}: ${x}`)); } }
      const par = a.parent_id ? next.get(a.parent_id) : null;
      if (a.parent_id && !par) errs.push(`${id}/parent_id: no asset '${a.parent_id}'`);
      else if (!A_PARENTS[a.kind].includes(par ? par.kind : null)) errs.push(`${id}: a ${a.kind} belongs under ${A_PARENTS[a.kind].map((x) => x || "the top level").join(" or ")}, not ${par ? "a " + par.kind : "the top level"}`);
      let c = par, n = 0; while (c && n++ < 10000) { if (c.asset_id === id) { errs.push(`${id}/parent_id: this would make a loop`); break; } c = next.get(c.parent_id); }
    });
    tags.forEach((list, id) => { const roles = new Set(); list.forEach((b) => {
      if (!A_ROLE.test(b.role || "")) errs.push(`${id}/tags: role '${b.role}' must be lower case letters, digits or _`);
      if (roles.has(b.role)) errs.push(`${id}/tags: role '${b.role}' is used twice`); roles.add(b.role);
      if (!k.has(b.tag_id)) errs.push(`${id}/tags: tag '${b.tag_id}' is not configured in any source`);
      if (seen.has(b.tag_id) && seen.get(b.tag_id) !== id) errs.push(`${id}/tags: tag '${b.tag_id}' is bound twice`); seen.set(b.tag_id, id);
    }); });
    return errs.length ? err(422, "ASSET_INVALID", errs[0], errs) : null;
  }
  function aClean(b, old) {
    const a = {...(old || {}), ...b}; a.name = String(a.name || "").trim(); a.description = String(a.description || "");
    a.attrs = (a.attrs && typeof a.attrs === "object") ? a.attrs : {}; a.parent_id = a.parent_id || null; a.sort = Number(a.sort || 0); a.template = a.template || null;
    if (!a.name) return [null, err(422, "ASSET_INVALID", "name is required")];
    if (!A_ID.test(a.asset_id || "")) return [null, err(422, "ASSET_INVALID", "asset_id: lower case letters, digits, '.', '_' or '-', up to 100")];
    return [a, null];
  }
  function aCommit(next, tags, who, detail) {
    const e = aCheck(next, tags); if (e) return e;
    assetsDb.clear(); next.forEach((a, id) => assetsDb.set(id, a));
    assetTags.clear(); tags.forEach((l, id) => { if (assetsDb.has(id) && l.length) assetTags.set(id, l); });
    audit.unshift({ts: iso(now()), user: who.username, action: "assets.save", target: detail, detail: ""});
    return null;
  }
  function aTagsWithout(tags, list, keep) {   // a tag moves to the asset it is bound to last
    const ids = new Set(list.map((b) => b.tag_id)), out = new Map();
    tags.forEach((l, id) => out.set(id, id === keep ? l : l.filter((b) => !ids.has(b.tag_id))));
    return out;
  }
  function aSlug(name) { let b = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 90) || "asset", id = b, i = 2; while (assetsDb.has(id)) id = `${b}-${i++}`; return id; }
  function aCsv(text) {
    const lines = text.split(/\r?\n/).filter((l) => l.trim()); if (!lines.length) return [];
    const sep = (lines[0].match(/;/g) || []).length > (lines[0].match(/,/g) || []).length ? ";" : ",";
    const head = lines[0].split(sep).map((h) => h.trim());
    return lines.slice(1).map((l) => { const c = l.split(sep), r = {attrs: {}}; head.forEach((h, i) => { const v = (c[i] || "").trim();
      if (["asset_id", "parent_id", "kind", "name", "description"].includes(h)) r[h] = v;
      else if (h === "tags") r.tags = v ? v.split(/[;|]/).map((x) => x.trim()).filter(Boolean).map((x) => { const [role, tag_id] = x.split("="); return {role: role.trim(), tag_id: (tag_id || "").trim()}; }) : [];
      else if (v) r.attrs[h] = v; }); return r; });
  }
  async function assetsApi(method, p, body, who, url) {
    let m;
    if (p === "/api/assets" && method === "GET") return json(aTree());
    if (p === "/api/assets-export") return json({format: "opcare-assets/1", exported: iso(now()),
      assets: [...assetsDb.values()].map(({updated, updated_by, template, ...a}) => ({...a, tags: assetTags.get(a.asset_id) || []}))});
    if (p === "/api/assets" && method === "POST") {
      const [a, e] = aClean({...body, asset_id: body?.asset_id || aSlug(String(body?.name || ""))}); if (e) return e;
      if (assetsDb.has(a.asset_id)) return err(409, "EXISTS", `asset '${a.asset_id}' already exists`);
      applyTpl(a, true);
      const next = new Map(assetsDb); next.set(a.asset_id, {...a, updated: iso(now()), updated_by: who.username});
      const e2 = aCommit(next, new Map(assetTags), who, a.asset_id); if (e2) return e2;
      const d = aDetail(a.asset_id); return json(await d.json(), 201);
    }
    if (p === "/api/assets-import" && method === "POST") {
      const list = body?.csv != null ? aCsv(String(body.csv)) : (body?.assets || []);
      const replace = body?.mode === "replace", next = replace ? new Map() : new Map(assetsDb), tags = replace ? new Map() : new Map(assetTags);
      for (const [i, r] of list.entries()) { const [a, e] = aClean(r, replace ? null : assetsDb.get(r.asset_id)); if (e) { const b = await e.json(); return err(422, "ASSET_INVALID", `row ${i + 1}: ${b.error.message}`, [`row ${i + 1}: ${b.error.message}`]); }
        const {tags: t, ...rest} = a; next.set(a.asset_id, {...rest, updated: iso(now()), updated_by: who.username}); if (t) tags.set(a.asset_id, t); }
      const deleted = replace ? [...assetsDb.keys()].filter((id) => !next.has(id)).length : 0;
      const e = aCommit(next, tags, who, `import ${list.length}`); return e || json({imported: list.length, deleted});
    }
    if ((m = p.match(/^\/api\/assets\/([^/]+)\/tags$/)) && method === "PUT") {
      const id = decodeURIComponent(m[1]); if (!assetsDb.has(id)) return err(404, "NOT_FOUND", `no asset '${id}'`);
      const list = (body?.tags || []).map((b) => ({role: String(b.role || ""), tag_id: String(b.tag_id || "")}));
      const tags = aTagsWithout(new Map(assetTags), list, id); tags.set(id, list);
      const e = aCommit(new Map(assetsDb), tags, who, id); return e || aDetail(id);
    }
    if ((m = p.match(/^\/api\/assets\/([^/]+)$/))) {
      const id = decodeURIComponent(m[1]), old = assetsDb.get(id);
      if (method === "GET") return aDetail(id);
      if (!old) return err(404, "NOT_FOUND", `no asset '${id}'`);
      if (method === "PUT") { const [a, e] = aClean({...body, asset_id: id}, old); if (e) return e;
        applyTpl(a, a.template !== old.template);
        const next = new Map(assetsDb); next.set(id, {...a, updated: iso(now()), updated_by: who.username});
        const e2 = aCommit(next, new Map(assetTags), who, id); return e2 || aDetail(id); }
      if (method === "DELETE") {
        const kids = (x) => [...assetsDb.values()].filter((c) => c.parent_id === x).map((c) => c.asset_id);
        if (kids(id).length && url.searchParams.get("recursive") !== "1") return err(409, "HAS_CHILDREN", `'${old.name}' contains ${kids(id).length} asset(s); delete them first or delete recursively`);
        const gone = [], walk = (x) => { gone.push(x); kids(x).forEach(walk); }; walk(id);
        const next = new Map(assetsDb), tags = new Map(assetTags); gone.forEach((x) => { next.delete(x); tags.delete(x); });
        const e = aCommit(next, tags, who, `delete ${id}`); return e || json({deleted: gone.length});
      }
    }
    return null;
  }


  // ------------------------------------------------------------------ asset templates (as daq_platform/templates.py; word lists from it)
  const AT = window.__DEMO_ASSET_TEMPLATES__ || {packs: [], synonyms: {}, noise: [], units: {}, address_skip: [], type_ok: {}};
  const AT_NOISE = new Set(AT.noise), AT_SKIP = new Set(AT.address_skip);
  const customTpl = new Map();
  const allTpl = () => { const m = new Map(); customTpl.forEach((t, k) => m.set(k, {...t, builtin: false})); AT.packs.forEach((t) => m.set(t.template_id, {...t, builtin: true})); return m; };
  const splitW = (t) => String(t).replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2").toLowerCase().split(/[^a-z0-9%]+/).filter(Boolean);
  const expandW = (ws) => ws.flatMap((w) => (AT.synonyms[w] || w).split(" ")).filter((w) => !AT_NOISE.has(w));
  function segmentW(word, vocab) {
    const n = word.length, best = new Array(n + 1).fill(null); best[0] = [];
    for (let i = 0; i < n; i++) { if (!best[i]) continue; for (let j = i + 2; j <= n; j++) { const pc = word.slice(i, j);
      if (vocab.has(pc) && (!best[j] || best[j].length > best[i].length + 1)) best[j] = [...best[i], pc]; } }
    return best[n] && best[n].length > 1 ? best[n] : null;
  }
  function wordsOf(text, vocab) {
    const raw = [];
    for (const w of splitW(text)) { if (!vocab.has(w) && !(w in AT.synonyms) && w.length >= 5) raw.push(...(segmentW(w, vocab) || [w])); else raw.push(w); }
    return [...new Set(expandW(raw))];
  }
  const unitKey = (u) => { const k = String(u || "").trim().toLowerCase().replace("³", "3").replace(/\^| /g, ""); return AT.units[k] || k; };
  const typeOk = (role, dt) => (AT.type_ok[role.data_type || "any"] || AT.type_ok.any || []).includes(dt);
  const unitOk = (role, u) => !role.units?.length || !u || role.units.map(unitKey).includes(unitKey(u));
  function addressNames(a) {
    const out = [];
    if (!a || typeof a !== "object") return out;
    for (const [k, v0] of Object.entries(a)) {
      if (AT_SKIP.has(k)) continue;
      if (v0 && typeof v0 === "object") { out.push(...addressNames(v0)); continue; }
      if (typeof v0 !== "string" || !v0) continue;
      let v = v0.includes(";s=") ? v0.split(";s=").pop() : v0.startsWith("s=") ? v0.slice(2) : v0;
      if (/^(ns[iu]?=[^;]*;)?[ig]=[0-9a-fA-F-]+$/.test(v)) continue;
      const last = v.replace(/^\/+|\/+$/g, "").split(/[./\\:]/).pop();
      if (last && !/^\d+$/.test(last)) out.push(last);
    }
    return out.slice(0, 4);
  }
  function propose(t, tags, prefix) {
    const phr = (r) => [...(r.match || []), r.label || "", r.role.replace(/_/g, " ")].filter(Boolean);
    const vocab = new Set([...t.roles.flatMap((r) => phr(r).flatMap((p) => expandW(splitW(p)))), ...Object.keys(AT.synonyms), ...AT.noise].filter((w) => w.length >= 2));
    const phrases = new Map(t.roles.map((r) => [r.role, phr(r).map((p) => [p, new Set(wordsOf(p, vocab))])]));
    const best = new Map(), rejected = [];
    for (const tg of tags) {
      const texts = [["tag", wordsOf(tg.tag_id.split(".").pop(), vocab)]];
      if (prefix && tg.tag_id.startsWith(prefix) && tg.tag_id.slice(prefix.length).replace(/^[.-]+|[.-]+$/g, "")) texts.push(["tag", wordsOf(tg.tag_id.slice(prefix.length), vocab)]);
      for (const n of tg.names || []) texts.push(["name", wordsOf(n, vocab)]);
      for (const r of t.roles) {
        let top = null;
        for (const [via, tw] of texts) { if (!tw.length) continue; const ts = new Set(tw);
          for (const [p, pw] of phrases.get(r.role)) { if (!pw.size || ![...pw].every((w) => ts.has(w)) || pw.size / ts.size < 0.5) continue;
            const score = 10 * pw.size - 2 * (ts.size - pw.size) + (via === "name" ? 1 : 0); if (!top || score > top[0]) top = [score, p, via]; } }
        if (!top) continue;
        const why = !typeOk(r, tg.data_type) ? `data type ${tg.data_type} does not suit ${r.data_type}` : !unitOk(r, tg.unit) ? `unit ${tg.unit} is not one of ${r.units.join(", ")}` : null;
        if (why) rejected.push({tag_id: tg.tag_id, role: r.role, reason: why}); else best.set(`${r.role}\u0000${tg.tag_id}`, top);
      }
    }
    const ranked = [...best.entries()].map(([k, v]) => [...k.split("\u0000"), ...v]).sort((a, b) => (b[2] - a[2]) || a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]));
    const byTag = new Map(tags.map((x) => [x.tag_id, x])), takenR = new Map(), takenT = new Set();
    for (const [role, tid, score, p, via] of ranked) {
      if (takenR.has(role) || takenT.has(tid)) continue;
      const alts = ranked.filter((x) => x[0] === role && x[2] === score && x[1] !== tid && !takenT.has(x[1])).map((x) => x[1]).sort().slice(0, 10);
      const r = t.roles.find((x) => x.role === role);
      takenR.set(role, {role, label: r.label || role, tag_id: tid, score, matched: p, via, data_type: byTag.get(tid).data_type, unit: byTag.get(tid).unit || null, alternatives: alts});
      takenT.add(tid);
    }
    return {template_id: t.template_id, candidates: tags.length, bindings: t.roles.filter((r) => takenR.has(r.role)).map((r) => takenR.get(r.role)),
      missing_required: t.roles.filter((r) => r.required && !takenR.has(r.role)).map((r) => r.role),
      unbound_optional: t.roles.filter((r) => !r.required && !takenR.has(r.role)).map((r) => r.role),
      unmatched_tags: tags.map((x) => x.tag_id).filter((x) => !takenT.has(x)).sort().slice(0, 500),
      rejected: rejected.filter((x) => !takenT.has(x.tag_id)).slice(0, 100), ambiguous: [...takenR.values()].filter((b) => b.alternatives.length).map((b) => b.role)};
  }
  function conformance(t, attrs, bindings) {
    const by = new Map(bindings.map((b) => [b.role, b]));
    const roles = t.roles.map((r) => { const b = by.get(r.role);
      const status = !b ? (r.required ? "missing" : "optional") : !b.data_type ? "unknown_tag" : !typeOk(r, b.data_type) ? "wrong_type" : !unitOk(r, b.unit) ? "wrong_unit" : "bound";
      return {role: r.role, label: r.label || r.role, required: !!r.required, data_type: r.data_type, units: r.units || [], status, tag_id: b ? b.tag_id : null}; });
    const names = new Set(t.roles.map((r) => r.role));
    const missing = t.attributes.filter((a) => a.required && (attrs[a.name] === undefined || attrs[a.name] === "")).map((a) => a.name);
    const problems = roles.filter((r) => ["missing", "wrong_type", "wrong_unit", "unknown_tag"].includes(r.status)).length;
    return {complete: !problems && !missing.length, roles, extra_roles: [...by.keys()].filter((r) => !names.has(r)).sort(), missing_attributes: missing,
      bound: roles.filter((r) => r.status === "bound").length, of: roles.length, problems: problems + missing.length};
  }
  function checkAttrs(t, attrs) {
    const errs = [];
    for (const a of t?.attributes || []) { const v = attrs[a.name]; if (v === undefined || v === null || v === "") continue;
      if (a.type === "number" && (typeof v === "boolean" || isNaN(Number(v)))) errs.push(`attrs/${a.name}: '${v}' is not a number`);
      else if (a.type === "choice" && !(a.choices || []).includes(String(v))) errs.push(`attrs/${a.name}: '${v}' is not one of ${(a.choices || []).join(", ")}`);
      else if (a.type === "date" && !/^\d{4}-\d{2}-\d{2}$/.test(String(v))) errs.push(`attrs/${a.name}: '${v}' is not a date (YYYY-MM-DD)`);
      else if (a.type === "bool" && typeof v !== "boolean" && !["true", "false", "yes", "no", "1", "0"].includes(String(v).toLowerCase())) errs.push(`attrs/${a.name}: '${v}' is not yes / no`); }
    return errs;
  }
  function applyTpl(a, fill) {
    const t = allTpl().get(a.template || ""); if (!t) return;
    const at = {...a.attrs};
    for (const d of t.attributes) { const v = at[d.name];
      if (v === undefined || v === "") { if (fill && d.default !== undefined) at[d.name] = d.default; continue; }
      if (d.type === "number" && typeof v === "string" && v.trim() !== "" && !isNaN(Number(v))) at[d.name] = Number(v);
      else if (d.type === "bool" && typeof v === "string" && ["true", "false", "yes", "no", "1", "0"].includes(v.toLowerCase())) at[d.name] = ["true", "yes", "1"].includes(v.toLowerCase()); }
    a.attrs = at;
  }
  function candidates(prefix, sourceId, own, exclude) {
    const free = [], elsewhere = [], owner = new Map();
    assetTags.forEach((l, id) => l.forEach((b) => owner.set(b.tag_id, id)));
    sources.forEach((s) => { if (sourceId && s.config.source_id !== sourceId) return; s.config.points.forEach((pt) => {
      if (prefix && !pt.tag_id.startsWith(prefix)) return;
      const o = owner.get(pt.tag_id);
      if ((o && o !== own) || exclude?.has(pt.tag_id)) { elsewhere.push({tag_id: pt.tag_id, asset_id: o || null}); return; }
      free.push({tag_id: pt.tag_id, source_id: s.config.source_id, data_type: pt.data_type, unit: pt.unit || null, names: addressNames(pt.address)}); }); });
    return [free.sort((a, b) => a.tag_id.localeCompare(b.tag_id)), elsewhere];
  }
  const tplUsage = () => { const u = {}; assetsDb.forEach((a) => { if (a.template) u[a.template] = (u[a.template] || 0) + 1; }); return u; };
  function cleanTpl(d) {
    const e = [];
    if (!/^[a-z0-9][a-z0-9-]{1,63}$/.test(d.template_id || "")) e.push(`template_id: '${d.template_id}' — 2-64 lower-case letters, digits or dashes`);
    if (!String(d.name || "").trim()) e.push("name: 1-120 characters");
    if (!Array.isArray(d.roles) || !d.roles.length) e.push("roles: a list of 1-200 tag roles");
    const seen = new Set();
    (d.roles || []).forEach((r, i) => { if (!/^[a-z][a-z0-9_]{0,63}$/.test(r.role || "")) e.push(`roles/${i}/role: '${r.role}' — lower-case letters, digits and _, starting with a letter`);
      else if (seen.has(r.role)) e.push(`roles/${i}/role: '${r.role}' is given twice`); seen.add(r.role); });
    return e;
  }
  async function templatesApi(method, p, body, who, url) {
    let m;
    if (p === "/api/templates" && method === "GET") {
      const u = tplUsage();
      const items = [...allTpl().values()].map((t) => ({template_id: t.template_id, name: t.name, kind: t.kind, industry: t.industry, description: t.description, version: t.version,
        builtin: t.builtin, roles: t.roles.length, required_roles: t.roles.filter((r) => r.required).length, attributes: t.attributes.length, used_by: u[t.template_id] || 0}))
        .sort((a, b) => a.industry.localeCompare(b.industry) || a.name.localeCompare(b.name));
      return json({templates: items, industries: [...new Set(items.map((t) => t.industry))].sort()});
    }
    if (p === "/api/templates" && method === "POST") {
      let d = {...(body || {})};
      if (d.copy_of) { const src = allTpl().get(d.copy_of); if (!src) return err(404, "NOT_FOUND", `template ${d.copy_of} not found`);
        const {copy_of, ...rest} = d; d = {...JSON.parse(JSON.stringify(src)), ...rest, version: 1};
        if (!rest.template_id) { let id = `${src.template_id}-custom`, n = 2; while (allTpl().has(id)) id = `${src.template_id}-custom-${n++}`; d.template_id = id; d.name = rest.name || `${src.name} (custom)`; } }
      delete d.builtin; delete d.used_by;
      const e = cleanTpl(d); if (e.length) return err(422, "TEMPLATE_INVALID", `${e.length} problem(s): ${e[0]}`, e);
      if (allTpl().has(d.template_id)) return err(409, "EXISTS", `template ${d.template_id} already exists`);
      customTpl.set(d.template_id, d); audit.unshift({ts: iso(now()), user: who.username, action: "templates.create", target: d.template_id, detail: d.name});
      return json({...d, builtin: false, used_by: 0}, 201);
    }
    if ((m = p.match(/^\/api\/templates\/([^/]+)\/instantiate$/)) && method === "POST") {
      const t = allTpl().get(decodeURIComponent(m[1])); if (!t) return err(404, "NOT_FOUND", "template not found");
      const items = body?.items || []; if (!items.length) return err(400, "BAD_REQUEST", "items: a list of 1-1000 {name, prefix | source_id, …}");
      const next = new Map(assetsDb), tags = new Map(assetTags), report = [], errs = [], used = new Set();
      for (const [i, it] of items.entries()) {
        if (!it?.name) { errs.push(`items/${i}: a name is required`); continue; }
        let id = it.asset_id; if (!id) { const b = it.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "asset"; id = b; let n = 2; while (next.has(id)) id = `${b}-${n++}`; }
        const a = {asset_id: id, parent_id: body.parent_id || null, kind: t.kind, name: it.name, description: it.description || "", attrs: it.attrs || {}, sort: 0, template: t.template_id, updated: iso(now()), updated_by: who.username};
        applyTpl(a, true);
        let prop = null;
        if (it.prefix || it.source_id) { const [free] = candidates(it.prefix, it.source_id, null, used); prop = propose(t, free, it.prefix || null);
          tags.set(id, prop.bindings.map((b) => ({role: b.role, tag_id: b.tag_id}))); prop.bindings.forEach((b) => used.add(b.tag_id)); }
        const missing = prop ? prop.missing_required : t.roles.filter((r) => r.required).map((r) => r.role);
        if (body.require_complete && missing.length) errs.push(`items/${i} (${it.name}): no tag found for ${missing.join(", ")}`);
        next.set(id, a); report.push({asset_id: id, name: a.name, bound: (tags.get(id) || []).length, missing_required: missing, ambiguous: prop ? prop.ambiguous : []});
      }
      if (errs.length) return err(422, "ASSET_INVALID", `${errs.length} problem(s): ${errs[0]}`, errs);
      const e = aCommit(next, tags, who, `instantiate ${t.template_id}`); return e || json({created: report}, 201);
    }
    if ((m = p.match(/^\/api\/templates\/([^/]+)$/))) {
      const id = decodeURIComponent(m[1]), t = allTpl().get(id); if (!t) return err(404, "NOT_FOUND", `template ${id} not found`);
      if (method === "GET") return json({...t, used_by: tplUsage()[id] || 0});
      if (t.builtin) return err(409, "BUILTIN", method === "DELETE" ? `${t.name} is a built-in template and cannot be deleted` : `${t.name} is a built-in template: copy it to change it`);
      if (method === "PUT") { const d = {...t, ...body, template_id: id, version: (t.version || 1) + 1}; delete d.builtin; delete d.used_by;
        const e = cleanTpl(d); if (e.length) return err(422, "TEMPLATE_INVALID", `${e.length} problem(s): ${e[0]}`, e);
        customTpl.set(id, d); audit.unshift({ts: iso(now()), user: who.username, action: "templates.update", target: id, detail: `version ${d.version}`});
        return json({...d, builtin: false, used_by: tplUsage()[id] || 0}); }
      if (method === "DELETE") { const u = tplUsage()[id] || 0; if (u) return err(409, "IN_USE", `${u} asset(s) use ${t.name}: change their template first`);
        customTpl.delete(id); audit.unshift({ts: iso(now()), user: who.username, action: "templates.delete", target: id, detail: t.name}); return json({deleted: id}); }
    }
    if ((m = p.match(/^\/api\/assets\/([^/]+)\/auto-bind$/)) && method === "POST") {
      const id = decodeURIComponent(m[1]), a = assetsDb.get(id); if (!a) return err(404, "NOT_FOUND", `asset ${id} not found`);
      const tid = body?.template_id || a.template; if (!tid) return err(422, "BIND_INVALID", "the asset has no template: choose one first");
      const t = allTpl().get(tid); if (!t) return err(404, "NOT_FOUND", `template ${tid} not found`);
      if (!body?.prefix && !body?.source_id) return err(422, "BIND_INVALID", "give a tag prefix (e.g. ps-west.p101.) or a source");
      const [free, elsewhere] = candidates(body.prefix, body.source_id, id);
      const proposal = {...propose(t, free, body.prefix || null), bound_elsewhere: elsewhere.slice(0, 200)};
      if (!body.apply) return json({proposal});
      if (ROLE_RANK[who.role] < ROLE_RANK.engineer) return err(403, "FORBIDDEN", `role ${who.role} cannot do this (needs engineer)`);
      const chosen = Array.isArray(body.bindings) ? body.bindings : proposal.bindings, roles = new Set(chosen.map((b) => b.role)), tg = new Set(chosen.map((b) => b.tag_id));
      const list = [...(assetTags.get(id) || []).filter((b) => !roles.has(b.role) && !tg.has(b.tag_id)), ...chosen.filter((b) => b.tag_id).map((b) => ({role: b.role, tag_id: b.tag_id}))];
      const tags = aTagsWithout(new Map(assetTags), list, id); tags.set(id, list);
      const next = new Map(assetsDb); next.set(id, {...a, template: tid, updated: iso(now()), updated_by: who.username});
      const e = aCommit(next, tags, who, id); if (e) return e;
      return json({proposal, asset: await aDetail(id).json()});
    }
    return null;
  }


  // ------------------------------------------------------------------ history queries and retention (as daq_platform/history.py)
  let historySettings = {raw_days: 730, hourly_days: 1825, daily_days: 0};
  const H_UNITS = {s: 1000, m: 60000, h: 3600000, d: 86400000, w: 604800000};
  const H_LADDER = ["1s", "5s", "10s", "30s", "1m", "5m", "15m", "30m", "1h", "2h", "3h", "6h", "12h", "1d", "1w", "1mo"];
  function hInterval(t) { if (t === "1mo") return ["1mo", 30 * 86400000]; const m = /^(\d{1,6})(s|m|h|d|w)$/.exec(t || ""); if (!m || Number(m[1]) === 0) return null; return [`${m[1]}${m[2]}`, Number(m[1]) * H_UNITS[m[2]]]; }
  function historyQuery(url) {
    const q = url.searchParams, tags = [...new Set((q.get("tags") || "").split(",").map((t) => t.trim()).filter(Boolean))];
    if (!tags.length) return err(400, "BAD_REQUEST", "tags: one or more tag ids, comma separated");
    const to = q.get("to") ? Date.parse(q.get("to")) : now(), from = q.get("from") ? Date.parse(q.get("from")) : to - Number(q.get("minutes") || 60) * 60000;
    if (!(to > from)) return err(400, "BAD_REQUEST", "to must be after from");
    const aggs = (q.get("agg") || "avg,min,max").split(",").map((a) => a.trim()).filter(Boolean);
    const bad = aggs.filter((a) => !["avg", "min", "max", "first", "last", "count", "sum", "delta"].includes(a));
    if (bad.length) return err(400, "BAD_REQUEST", `agg: ${bad.join(", ")}`);
    const base = {from: iso(from), to: iso(to), timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"};
    const unit = (t) => { for (const s of sources.values()) { const pt = s.config.points.find((x) => x.tag_id === t); if (pt) return [pt.unit || null, pt.data_type, s.config.source_id]; }
      const c = calcs.get(t); return c ? [c.doc.unit, c.doc.data_type, "calc"] : [null, null, null]; };
    const ser = (t, points) => { const [u, dt, src] = unit(t); return {tag_id: t, unit: u, data_type: dt, source_id: src, known: !!src, points}; };
    const iv = (q.get("interval") || "auto").toLowerCase();
    if (iv === "raw") return json({...base, interval: "raw", source: "raw", aggregates: [], series: tags.map((t) => ser(t, (history.get(t) || []).filter((h) => { const x = Date.parse(h.ts); return x >= from && x < to; }).map((h) => ({t: h.ts, v: h.v, q: h.q}))))});
    const maxPts = Math.max(1, Math.min(Number(q.get("max_points") || 1000), 100000));
    let ivl = iv === "auto" ? null : hInterval(iv);
    if (iv === "auto") { for (const n of H_LADDER) { const x = hInterval(n); if ((to - from) / x[1] <= maxPts) { ivl = x; break; } } ivl = ivl || hInterval("1mo"); }
    if (!ivl) return err(400, "BAD_REQUEST", `interval '${iv}': auto, raw, or a number with s, m, h, d or w, or 1mo`);
    const [label, ms] = ivl;
    const key = (x) => { if (ms < 86400000) { if (ms < 3600000) return x - x % ms; const d = new Date(x); d.setHours(0, 0, 0, 0); return d.getTime() + Math.floor((x - d.getTime()) / ms) * ms; }
      const d = new Date(x); d.setHours(0, 0, 0, 0); if (label === "1mo") d.setDate(1); else if (label === "1w") d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return d.getTime(); };
    const series = tags.map((t) => {
      const g = new Map();
      for (const h of history.get(t) || []) { const x = Date.parse(h.ts); if (x < from || x >= to || h.q < 192 || typeof h.v !== "number") continue;
        const k = key(x), a = g.get(k); if (!a) g.set(k, [1, h.v, h.v, h.v, h.v, h.v]); else { a[0]++; a[1] += h.v; a[2] = Math.min(a[2], h.v); a[3] = Math.max(a[3], h.v); a[5] = h.v; } }
      let prev = null;
      return ser(t, [...g.keys()].sort((a, b) => a - b).map((k) => { const a = g.get(k), pt = {t: iso(k)};
        for (const ag of aggs) pt[ag] = ag === "avg" ? a[1] / a[0] : ag === "min" ? a[2] : ag === "max" ? a[3] : ag === "first" ? a[4] : ag === "last" ? a[5] : ag === "count" ? a[0] : ag === "sum" ? a[1] : a[5] - (prev ?? a[4]);
        prev = a[5]; return pt; }));
    });
    return json({...base, interval: label, interval_ms: ms, source: ms < 3600000 ? "raw" : ms < 86400000 ? "rollup_1h" : "rollup_1d", aggregates: aggs, series});
  }
  async function calcsApi(method, p, body, who, url) {
    let m;
    const view = (c) => { const l = latest.get(c.doc.tag_id); return {...c.doc, v: l ? l.v : null, q: l ? l.q : null, ts: l ? l.ts : null, error: calcErr.get(c.doc.tag_id) || null}; };
    if (p === "/api/history" && method === "GET") return historyQuery(url);
    if (p === "/api/history-settings" && method === "GET") return json({...historySettings, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC", timescale: false});
    if (p === "/api/history-settings" && method === "PUT") {
      const n = {...historySettings}, errs = [];
      for (const k of Object.keys(n)) if (k in (body || {})) { const v = body[k]; if (!Number.isInteger(v) || v < 0 || v > 36500) errs.push(`${k}: a whole number of days, 0 (keep everything) to 36500`); else n[k] = v; }
      if (n.raw_days && n.hourly_days && n.hourly_days < n.raw_days) errs.push("hourly_days: keep hours at least as long as raw values (or 0)");
      if (n.hourly_days && n.daily_days && n.daily_days < n.hourly_days) errs.push("daily_days: keep days at least as long as hours (or 0)");
      if (errs.length) return err(422, "SETTINGS_INVALID", errs[0], errs);
      historySettings = n; audit.unshift({ts: iso(now()), user: who.username, action: "history.settings", target: "history", detail: JSON.stringify(n)});
      return json({...n, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC", timescale: false, deleted: {}});
    }
    if (p === "/api/calcs" && method === "GET") return json({calcs: [...calcs.values()].sort((a, b) => a.doc.tag_id.localeCompare(b.doc.tag_id)).map(view)});
    if (p === "/api/calcs-check" && method === "POST") {
      let expr; try { expr = compileExpr(body?.expression); } catch (e) { return json({ok: false, error: e.message, inputs: []}); }
      const inputs = expr.inputs.map((t) => { const l = latest.get(t); return {tag_id: t, v: l ? l.v : null, q: l ? l.q : null, ts: l ? l.ts : null}; });
      const miss = inputs.filter((x) => x.q === null).map((x) => x.tag_id);
      if (miss.length) return json({ok: false, error: `no value yet for ${miss.join(", ")}`, inputs});
      const r = calcCompute({expr, doc: {data_type: body?.data_type || "float"}}, (x) => latest.get(x));
      return json({ok: !r.err, v: r.v, q: r.q, ts: iso(r.ts), error: r.err, inputs});
    }
    const save = (d, create, tid) => {
      const errs = []; let expr = null;
      const tag = tid || String(d?.tag_id || "").trim();
      if (!/^(?=.{1,200}$)[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*$/.test(tag)) errs.push(`tag_id: '${tag}' — dot-separated segments of lower-case letters, digits and dashes`);
      const dt = d?.data_type || "float"; if (!["float", "int", "bool"].includes(dt)) errs.push("data_type: one of float, int, bool");
      try { expr = compileExpr(d?.expression); if (!expr.inputs.length) errs.push("expression: use at least one tag, e.g. {site.device.tag} * 2"); if (expr.inputs.includes(tag)) errs.push("expression: a calculation cannot use itself"); }
      catch (e) { errs.push(`expression: ${e.message}`); }
      if (errs.length) return err(422, "CALC_INVALID", errs[0], errs);
      if (tagOwner.has(tag)) return err(409, "EXISTS", `${tag} is a tag of source ${tagOwner.get(tag)}`);
      if (create && calcs.has(tag)) return err(409, "EXISTS", `calculation ${tag} already exists`);
      const known = new Set([...tagOwner.keys(), ...calcs.keys()]), unknown = expr.inputs.filter((t) => !known.has(t));
      if (unknown.length) return err(422, "CALC_INVALID", `expression: not configured: ${unknown.join(", ")}`);
      const site = d?.site || [...sources.values()].find((s) => s.config.points.some((x) => x.tag_id === expr.inputs[0]))?.config.site || tag.split(".")[0];
      const doc = {tag_id: tag, site, name: String(d?.name || "").trim(), expression: String(d.expression).trim(), data_type: dt, unit: String(d?.unit || "").trim() || null,
        description: String(d?.description || "").trim(), enabled: true, inputs: expr.inputs, updated: iso(now()), updated_by: who.username};
      const old = calcs.get(tag); calcs.set(tag, {doc, expr});
      try { calcOrder(); } catch (e) { if (old) calcs.set(tag, old); else calcs.delete(tag); return err(422, "CALC_INVALID", `expression: ${e.message}`); }
      rebuildDeps(); runCalcs([], tag);
      audit.unshift({ts: iso(now()), user: who.username, action: create ? "calcs.create" : "calcs.update", target: tag, detail: doc.expression});
      return json({...view(calcs.get(tag)), backfilled: 0}, create ? 201 : 200);
    };
    if (p === "/api/calcs" && method === "POST") return save(body, true);
    if ((m = p.match(/^\/api\/calcs\/([^/]+)\/backfill$/)) && method === "POST") {
      const tag = decodeURIComponent(m[1]); if (!calcs.has(tag)) return err(404, "NOT_FOUND", `calculation ${tag} not found`);
      return json({tag_id: tag, written: 0});
    }
    if ((m = p.match(/^\/api\/calcs\/([^/]+)$/))) {
      const tag = decodeURIComponent(m[1]); const c = calcs.get(tag);
      if (!c) return err(404, "NOT_FOUND", `calculation ${tag} not found`);
      if (method === "GET") return json(view(c));
      if (method === "PUT") return save(body, false, tag);
      if (method === "DELETE") {
        const users = [...calcs.entries()].filter(([t, x]) => t !== tag && x.expr.inputs.includes(tag)).map(([t]) => t);
        if (users.length) return err(409, "IN_USE", `${tag} is used by the calculation(s) ${users.join(", ")}`);
        for (const [aid, list] of assetTags) if (list.some((b) => b.tag_id === tag)) return err(409, "IN_USE", `${tag} is bound to the asset ${aid}: unbind it first`);
        calcs.delete(tag); rebuildDeps(); calcErr.delete(tag); latest.delete(tag);
        audit.unshift({ts: iso(now()), user: who.username, action: "calcs.delete", target: tag, detail: ""});
        return json({deleted: tag});
      }
    }
    return null;
  }


  // ------------------------------------------------------------------ alarms (as daq_platform/alarms.py, ISA-18.2)
  const A_PRIO = {critical: 1, high: 2, medium: 3, low: 4};
  const alarmRules = new Map(), alarmsNow = new Map(), alarmJournal = [], alarmPend = new Map();
  let aIndex = null, aIndexAt = 0;
  [{rule_id: "incomer-power-high", name: "Incomer power high", target: {tag: "ss-giza.mcc01.incomer.p-total"}, condition: {type: "high", limit: 470, deadband: 10}, priority: "medium", message: "Incomer at {value} {unit} (above {limit})"},
   {rule_id: "tx-winding-hot", name: "Transformer winding hot", target: {template: "power-transformer", role: "winding_temperature"}, condition: {type: "high", limit: 74, deadband: 1}, priority: "high", message: "{asset}: winding {value} °C"},
   {rule_id: "incomer-overcurrent", name: "Incomer overcurrent", target: {tag: "ss-giza.mcc01.incomer.overcurrent-alarm"}, condition: {type: "equals", value: true}, priority: "critical"},
   {rule_id: "feeder-2-comm", name: "Feeder 2 meter not answering", target: {tag: "ss-giza.mcc01.feeder-2.p-total"}, condition: {type: "bad_quality"}, priority: "low", on_delay_s: 5}]
    .forEach((r) => alarmRules.set(r.rule_id, {enabled: true, on_delay_s: 0, off_delay_s: 0, message: "", ...r, updated: iso(now()), updated_by: "khaled"}));
  function alarmIndex() {
    if (aIndex && now() - aIndexAt < 5000) return aIndex;
    if (!assetsDb.size && !aSeeded) { aSeeded = true; aSeed(); }
    aIndex = new Map(); aIndexAt = now();
    const add = (tag, r, asset) => { if (!aIndex.has(tag)) aIndex.set(tag, []); aIndex.get(tag).push([r, asset]); };
    const assetOf = new Map(); assetTags.forEach((l, a) => l.forEach((b) => assetOf.set(b.tag_id, a)));
    alarmRules.forEach((r) => {
      if (!r.enabled) return;
      if (r.target.tag) add(r.target.tag, r, assetOf.get(r.target.tag) || null);
      else assetsDb.forEach((a) => { if (a.template === r.target.template) (assetTags.get(a.asset_id) || []).filter((b) => b.role === r.target.role).forEach((b) => add(b.tag_id, r, a.asset_id)); });
    });
    return aIndex;
  }
  function aCond(r, v, q, active) {
    const c = r.condition;
    if (c.type === "bad_quality") return q < 64;
    if (q < 64 || v === null || v === undefined) return active;                                    // no judgement on a Bad value
    const db = active ? (c.deadband || 0) : 0;
    if (c.type === "high" || c.type === "high_high") return v > c.limit - db;
    if (c.type === "low" || c.type === "low_low") return v < c.limit + db;
    if (c.type === "equals") return v === c.value;
    if (c.type === "not_equals") return v !== c.value;
    return false;
  }
  const aState = (a) => a.active ? (a.acked ? "ack_active" : "unack_active") : "unack_rtn";
  function aView(a) {
    const shelved = !!a.shelved_until && Date.parse(a.shelved_until) > now();
    const recent = (a.acts || []).filter((x) => now() - x < 60000).length;
    return {...a, acts: undefined, state: aState(a), priority_rank: A_PRIO[a.priority], shelved, chattering: recent >= 3};
  }
  function aText(r, asset, tag, v) {
    const unit = knownTags().get(tag)?.pt.unit || "", name = assetsDb.get(asset)?.name || tag;
    const fmt = (r.message || `${r.name}: {asset}`).replace(/\{asset\}/g, name).replace(/\{tag\}/g, tag).replace(/\{value\}/g, typeof v === "number" ? +v.toFixed(2) : String(v))
      .replace(/\{unit\}/g, unit).replace(/\{limit\}/g, r.condition.limit ?? "").replace(/\{name\}/g, r.name);
    return fmt;
  }
  function aLog(a, event, user, comment) {
    if (typeof nOnAlarm === "function") setTimeout(() => nOnAlarm(event, a, user), 0);
    alarmJournal.unshift({id: alarmJournal.length + 1, ts: iso(now()), alarm_id: a.alarm_id, rule_id: a.rule_id, tag_id: a.tag_id, asset_id: a.asset_id, priority: a.priority,
      event, user: user || null, value: a.value ?? null, message: a.message, comment: comment || null});
    if (alarmJournal.length > 5000) alarmJournal.pop();
  }
  function aPublish(a) { push(a.gone ? {type: "alarm", alarm_id: a.alarm_id, normal: true} : {type: "alarm", alarm: aView(a)}); }
  function alarmCheck(tag, val, ms) {
    for (const [r, asset] of alarmIndex().get(tag) || []) {
      const id = `${r.rule_id}|${tag}`, a = alarmsNow.get(id), want = aCond(r, val.v, val.q, !!a?.active);
      if (want === !!a?.active) { alarmPend.delete(id); if (a) a.value = val.v; continue; }
      const delay = (want ? r.on_delay_s : r.off_delay_s) || 0;
      if (delay && !alarmPend.has(id)) { alarmPend.set(id, {at: now() + delay * 1000, want, r, asset, tag, val}); continue; }
      if (!delay) aTransition(r, asset, tag, val, want);
    }
  }
  function aTransition(r, asset, tag, val, want) {
    const id = `${r.rule_id}|${tag}`; let a = alarmsNow.get(id);
    if (want) {
      a = a || {alarm_id: id, rule_id: r.rule_id, tag_id: tag, asset_id: asset, asset_name: assetsDb.get(asset)?.name || null, area: assetsDb.get(assetsDb.get(asset)?.parent_id)?.name || null,
        acked: false, count: 0, acts: []};
      Object.assign(a, {active: true, acked: false, priority: r.priority, value: val.v, unit: knownTags().get(tag)?.pt.unit || null, activated: iso(now()), message: aText(r, asset, tag, val.v)});
      a.count += 1; a.acts = [...(a.acts || []), now()].slice(-20);
      alarmsNow.set(id, a); aLog(a, "active"); aPublish(a);
    } else if (a) {
      a.active = false; a.cleared = iso(now()); a.value = val.v; aLog(a, "cleared");
      if (a.acked) { alarmsNow.delete(id); aPublish({alarm_id: id, gone: true}); } else aPublish(a);
    }
  }
  setInterval(() => {
    alarmPend.forEach((p, id) => { if (now() >= p.at) { alarmPend.delete(id); const l = latest.get(p.tag); if (l && aCond(p.r, l.v, l.q, !!alarmsNow.get(id)?.active) === p.want) aTransition(p.r, p.asset, p.tag, l, p.want); } });
    alarmsNow.forEach((a) => { if (a.shelved_until && Date.parse(a.shelved_until) <= now()) { a.shelved_until = null; aLog(a, "unshelved", "system", "shelf time over"); aPublish(a); } });
  }, 1000);
  function aSummary() {
    const by = {}; Object.keys(A_PRIO).forEach((p) => { by[p] = {active: 0, unacked: 0}; });
    let shelved = 0, unacked = 0;
    alarmsNow.forEach((x) => { const v = aView(x); if (v.shelved) { shelved++; return; } if (x.active) by[x.priority].active++; if (!x.acked) { by[x.priority].unacked++; unacked++; } });
    const rate = alarmJournal.filter((e) => e.event === "active" && now() - Date.parse(e.ts) < 600000).length;
    return {active: [...alarmsNow.values()].filter((x) => x.active).length, unacked, shelved, by_priority: by, rate_10min: rate, flood: rate > 10};
  }
  function aList(q) {
    const g = (k) => q.get(k);
    let items = [...alarmsNow.values()].map(aView);
    if (g("shelved") === "only") items = items.filter((a) => a.shelved); else if (!["1", "true"].includes(g("shelved"))) items = items.filter((a) => !a.shelved);
    [["priority", "priority"], ["asset", "asset_id"], ["rule", "rule_id"], ["tag", "tag_id"], ["area", "area"], ["state", "state"]].forEach(([k, f]) => { if (g(k)) items = items.filter((a) => (a[f] || "") === g(k)); });
    const s = (g("q") || "").toLowerCase(); if (s) items = items.filter((a) => (a.message || "").toLowerCase().includes(s) || a.tag_id.includes(s));
    items.sort((x, y) => (x.priority_rank - y.priority_rank) || (x.acked - y.acked) || (Date.parse(y.activated) - Date.parse(x.activated)));
    return {alarms: items.slice(0, Number(g("limit") || 2000)), total: items.length, summary: aSummary()};
  }
  function aRuleView(r) { let n = 0; alarmIndex().forEach((l) => { n += l.filter(([x]) => x.rule_id === r.rule_id).length; }); return {...r, tags: n}; }
  function aRuleCheck(b, create, rid) {
    const id = create ? String(b?.rule_id || "") : rid, errs = [];
    if (!ID_RE.test(id)) errs.push("rule_id: lower-case letters, digits and dashes");
    if (create && alarmRules.has(id)) return [null, err(409, "EXISTS", `rule '${id}' already exists`)];
    const t = b?.target || {};
    if (!(t.tag && TAG_RE.test(t.tag)) && !(t.template && t.role)) errs.push("target: a tag, or a template and a role");
    const c = b?.condition || {};
    if (!["high", "high_high", "low", "low_low", "equals", "not_equals", "bad_quality"].includes(c.type)) errs.push("condition.type: high, high_high, low, low_low, equals, not_equals or bad_quality");
    if (["high", "high_high", "low", "low_low"].includes(c.type) && typeof c.limit !== "number") errs.push("condition.limit: a number");
    if (!A_PRIO[b?.priority]) errs.push("priority: critical, high, medium or low");
    if (errs.length) return [null, err(422, "RULE_INVALID", errs[0], errs)];
    return [{rule_id: id, name: b.name || id, target: t.tag ? {tag: t.tag} : {template: t.template, role: t.role}, condition: c, priority: b.priority,
      on_delay_s: Number(b.on_delay_s || 0), off_delay_s: Number(b.off_delay_s || 0), message: b.message || "", enabled: b.enabled !== false}, null];
  }
  function aKpis(hours) {
    const from = now() - hours * 3600000, acts = alarmJournal.filter((e) => e.event === "active" && Date.parse(e.ts) >= from);
    const buckets = new Map(); acts.forEach((e) => { const k = Math.floor(Date.parse(e.ts) / 600000); buckets.set(k, (buckets.get(k) || 0) + 1); });
    const periods = Math.max(1, Math.ceil(hours * 6)), mix = {}, top = new Map(), topR = new Map();
    Object.keys(A_PRIO).forEach((p) => { mix[p] = acts.length ? Math.round(acts.filter((e) => e.priority === p).length * 1000 / acts.length) / 10 : 0; });
    acts.forEach((e) => { top.set(e.alarm_id, {alarm_id: e.alarm_id, message: e.message, count: (top.get(e.alarm_id)?.count || 0) + 1}); topR.set(e.rule_id, (topR.get(e.rule_id) || 0) + 1); });
    const views = [...alarmsNow.values()].map(aView);
    return {hours, activations: acts.length, per_hour: Math.round(acts.length / hours * 10) / 10, per_10min_avg: Math.round(acts.length / periods * 100) / 100,
      per_10min_max: Math.max(0, ...buckets.values()), flood_pct: Math.round([...buckets.values()].filter((n) => n > 10).length * 1000 / periods) / 10,
      chattering: views.filter((a) => a.chattering).map((a) => a.alarm_id), standing: views.filter((a) => a.active && now() - Date.parse(a.activated) > 86400000).map((a) => a.alarm_id),
      shelved: views.filter((a) => a.shelved).map((a) => a.alarm_id), priority_mix_pct: mix,
      top: [...top.values()].sort((a, b) => b.count - a.count).slice(0, 10), top_rules: [...topR].sort((a, b) => b[1] - a[1]).slice(0, 10).map(([r, count]) => ({rule_id: r, name: alarmRules.get(r)?.name || r, count}))};
  }
  async function alarmsApi(method, p, body, who, url) {
    let m; const q = url.searchParams;
    if (p === "/api/alarms" && method === "GET") return json(aList(q));
    if (p === "/api/alarms-summary") return json(aSummary());
    if (p === "/api/alarms-ack" && method === "POST") {
      let ids = body?.ids;
      if (body?.all) ids = aList(new URLSearchParams(Object.entries(body).filter(([k]) => ["priority", "area", "asset", "rule", "tag", "state", "q"].includes(k)).concat([["limit", "10000"]]))).alarms.filter((a) => !a.acked).map((a) => a.alarm_id);
      else if (!Array.isArray(ids) || !ids.length) return err(400, "BAD_REQUEST", "ids: a list of alarm ids, or all: true");
      let n = 0;
      for (const id of ids) { const a = alarmsNow.get(id); if (!a || a.acked) continue; n++;
        a.acked = true; a.acked_by = who.username; a.acked_at = iso(now()); aLog(a, "ack", who.username, body?.comment);
        if (!a.active) { alarmsNow.delete(id); aPublish({alarm_id: id, gone: true}); } else aPublish(a); }
      return json({acknowledged: n});
    }
    if ((m = p.match(/^\/api\/alarms\/(.+)\/(shelve|unshelve|comment)$/)) && method === "POST") {
      const a = alarmsNow.get(decodeURIComponent(m[1])); if (!a) return err(404, "NOT_FOUND", "no such active alarm");
      if (m[2] === "shelve") {
        const min = Number(body?.minutes), reason = String(body?.reason || "").trim();
        if (!(min >= 1 && min <= 10080)) return err(422, "SHELVE_INVALID", "minutes: 1 to 10080 (7 days)");
        if (reason.length < 3) return err(422, "SHELVE_INVALID", "reason: say why (at least 3 characters)");
        if (a.priority === "critical" && min > 480) return err(422, "SHELVE_INVALID", "a critical alarm can be shelved for at most 8 hours");
        Object.assign(a, {shelved_until: iso(now() + min * 60000), shelved_by: who.username, shelve_reason: reason}); aLog(a, "shelved", who.username, reason);
      } else if (m[2] === "unshelve") { a.shelved_until = null; aLog(a, "unshelved", who.username); }
      else { const t = String(body?.text || "").trim(); if (!t) return err(422, "COMMENT_INVALID", "text: the comment"); aLog(a, "comment", who.username, t); }
      aPublish(a); return json(aView(a));
    }
    if (p === "/api/alarm-history") {
      const to = q.get("to") ? Date.parse(q.get("to")) : now(), from = q.get("from") ? Date.parse(q.get("from")) : to - Number(q.get("hours") || 24) * 3600000;
      return json(alarmJournal.filter((e) => { const t = Date.parse(e.ts); return t >= from && t < to && (!q.get("alarm") || e.alarm_id === q.get("alarm")) && (!q.get("tag") || e.tag_id === q.get("tag"))
        && (!q.get("asset") || e.asset_id === q.get("asset")) && (!q.get("event") || e.event === q.get("event")); }).slice(0, Number(q.get("limit") || 1000)));
    }
    if (p === "/api/alarm-kpis") return json(aKpis(Number(q.get("hours") || 24)));
    if (p === "/api/alarm-rules" && method === "GET") return json({rules: [...alarmRules.values()].map(aRuleView)});
    if (p === "/api/alarm-rules" && method === "POST") { const [r, e] = aRuleCheck(body, true); if (e) return e; alarmRules.set(r.rule_id, {...r, updated: iso(now()), updated_by: who.username}); aIndex = null;
      audit.unshift({ts: iso(now()), user: who.username, action: "alarm_rules.create", target: r.rule_id, detail: r.name}); return json(aRuleView(alarmRules.get(r.rule_id)), 201); }
    if ((m = p.match(/^\/api\/alarm-rules\/([^/]+)$/))) {
      const rid = decodeURIComponent(m[1]); if (!alarmRules.has(rid)) return err(404, "NOT_FOUND", `no rule '${rid}'`);
      if (method === "PUT") { const [r, e] = aRuleCheck(body, false, rid); if (e) return e; alarmRules.set(rid, {...r, updated: iso(now()), updated_by: who.username}); aIndex = null;
        audit.unshift({ts: iso(now()), user: who.username, action: "alarm_rules.update", target: rid, detail: r.name}); return json(aRuleView(alarmRules.get(rid))); }
      if (method === "DELETE") { alarmRules.delete(rid); aIndex = null; [...alarmsNow.keys()].filter((k) => k.startsWith(rid + "|")).forEach((k) => { alarmsNow.delete(k); aPublish({alarm_id: k, gone: true}); });
        audit.unshift({ts: iso(now()), user: who.username, action: "alarm_rules.delete", target: rid, detail: ""}); return json({deleted: rid}); }
    }
    return null;
  }

  // ------------------------------------------------------------------ notifications (as daq_platform/notify.py; the demo sends nothing)
  const nPeople = new Map(), nRotas = new Map(), nPolicies = new Map(), nChannels = new Map(), nPages = new Map(), nLog = [];
  const nSettings = {public_url: null, group_window_s: 30};
  const N_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
  [{person_id: "ahmed", name: "Ahmed Nabil", role: "Control room operator", phone: "+201001230001", whatsapp: "+201001230001", language: "ar"},
   {person_id: "laila", name: "Laila Mostafa", role: "Control room operator", phone: "+201001230002", whatsapp: "+201001230002", language: "en"},
   {person_id: "tarek", name: "Tarek Fouad", role: "Shift engineer", phone: "+201001230003", email: "tarek@utility.example", language: "en"},
   {person_id: "khaled", name: "Khaled (manager)", role: "Operations manager", phone: "+201001230004", email: "ops@utility.example", language: "en"}]
    .forEach((x) => nPeople.set(x.person_id, {enabled: true, email: null, whatsapp: null, username: null, ...x}));
  nRotas.set("substation-duty", {rota_id: "substation-duty", name: "Control room", mode: "weekly", shifts: [
    {name: "Day", days: N_DAYS, from: "08:00", to: "20:00", people: ["ahmed"]}, {name: "Night", days: N_DAYS, from: "20:00", to: "08:00", people: ["laila"]}], overrides: [], fallback: []});
  nPolicies.set("substation-urgent", {policy_id: "substation-urgent", name: "Substation urgent", enabled: true, match: {priorities: ["critical", "high"], areas: [], rules: [], assets: []},
    steps: [{after_min: 0, targets: [{rota: "substation-duty"}], channels: ["whatsapp", "sms"]}, {after_min: 5, targets: [{person: "tarek"}], channels: ["sms", "email"]},
      {after_min: 15, targets: [{person: "khaled"}], channels: ["sms"]}], repeat_min: 0, stop_when_cleared: false, notify_ack: true});
  nChannels.set("whatsapp", {provider: "meta", enabled: true, phone_number_id: "1055000000", access_token_ref: "whatsapp-token", template: "opcare_alarm", language: "en"});
  nChannels.set("sms", {provider: "twilio", enabled: true, account_sid: "AC0000demo", auth_token_ref: "twilio-token", sender: "+12025550100"});
  function nHM(x) { const [a, b] = x.split(":").map(Number); return a * 60 + b; }
  function nOnCall(r, at) {        // in the browser's time zone
    const d = new Date(at), mins = d.getHours() * 60 + d.getMinutes(), dow = (d.getDay() + 6) % 7;
    const cover = (r.overrides || []).filter((o) => Date.parse(o.from) <= at && at < Date.parse(o.to)).flatMap((o) => o.people);
    if (cover.length) return [...new Set(cover)];
    let found = [];
    if (r.mode === "weekly") {
      for (const sh of r.shifts) {
        const f = nHM(sh.from), t = nHM(sh.to);
        if (sh.days.includes(N_DAYS[dow]) && mins >= f && (t > f ? mins < t : true)) found.push(...sh.people);
        if (t <= f && sh.days.includes(N_DAYS[(dow + 6) % 7]) && mins < t) found.push(...sh.people);
      }
    } else {
      const start = new Date(`${r.start}T${r.handover}`).getTime(), days = Math.floor((at - start) / 86400000);
      found = [r.members[at < start ? 0 : Math.floor(days / r.length_days) % r.members.length]];
    }
    found = [...new Set(found)];
    return found.length ? found : (r.fallback || []);
  }
  function nUntil(r, at) {
    const now = nOnCall(r, at).join();
    for (let t = Math.ceil(at / 900000) * 900000; t < at + 8 * 86400000; t += 900000) if (nOnCall(r, t).join() !== now) return iso(t);
    return null;
  }
  const nName = (id) => nPeople.get(id)?.name || id;
  function nPageView(p) { return {...p, created: iso(p.created_ms), next: p.next_ms ? iso(p.next_ms) : null, paged: p.paged.map((i) => ({person_id: i, name: nName(i)}))}; }
  function nSend(p, idx, kind) {
    const pol = nPolicies.get(p.policy_id), step = pol.steps[idx], at = now();
    const ids = [...new Set(step.targets.flatMap((t) => t.rota ? nOnCall(nRotas.get(t.rota) || {mode: "weekly", shifts: []}, at) : t.person ? [t.person] : []))].filter((i) => nPeople.get(i)?.enabled);
    p.steps_sent.push({step: idx, kind, at: iso(at), people: ids});
    for (const i of ids) {
      if (!p.paged.includes(i)) p.paged.push(i);
      const per = nPeople.get(i);
      for (const ch of step.channels) {
        const addr = {whatsapp: per.whatsapp, sms: per.phone, email: per.email}[ch];
        if (!addr) continue;
        nLog.unshift({id: nLog.length + 1, ts: iso(at), page_id: p.page_id, alarm_id: p.alarm_id, person_id: i, person: per.name, channel: ch, address: addr, kind,
          status: nChannels.get(ch)?.enabled ? "sent" : "failed", attempts: 1, latency_ms: 300 + Math.round(Math.random() * 900), provider_ref: null,
          error: nChannels.get(ch)?.enabled ? "hosted demo: not really sent" : `the ${ch} channel is not set up`,
          text: `[${p.alarm.priority.toUpperCase()}] ${kind === "escalation" ? `ESCALATION, not acknowledged for ${step.after_min} min: ` : ""}${p.alarm.message}`});
      }
    }
    if (nLog.length > 2000) nLog.length = 2000;
  }
  function nAdvance(p) {
    const pol = nPolicies.get(p.policy_id);
    if (!pol) return;
    while (p.step + 1 < pol.steps.length && now() >= p.created_ms + pol.steps[p.step + 1].after_min * 60000) { p.step++; nSend(p, p.step, p.step ? "escalation" : "alert"); }
    p.next_ms = p.step + 1 < pol.steps.length ? p.created_ms + pol.steps[p.step + 1].after_min * 60000 : null;
  }
  function nOnAlarm(event, a, user) {
    if (event === "active") {
      for (const pol of nPolicies.values()) {
        const m = pol.match;
        if (!pol.enabled || (m.priorities.length && !m.priorities.includes(a.priority)) || [...nPages.values()].some((p) => p.alarm_id === a.alarm_id && p.policy_id === pol.policy_id)) continue;
        const p = {page_id: Math.random().toString(16).slice(2, 14), alarm_id: a.alarm_id, policy_id: pol.policy_id, policy_name: pol.name, state: "open", created_ms: now(), step: -1,
          alarm: {priority: a.priority, message: a.message, asset_name: a.asset_name, area: a.area}, paged: [], steps_sent: []};
        nPages.set(p.page_id, p); nAdvance(p);
      }
    } else if (event === "ack" || event === "shelved") {
      for (const p of [...nPages.values()].filter((x) => x.alarm_id === a.alarm_id)) {
        Object.assign(p, {state: "closed", close_reason: event === "ack" ? "acked" : "shelved", closed_by: user, closed: iso(now()), next_ms: null});
        nPages.delete(p.page_id); nClosed.unshift(p); if (nClosed.length > 500) nClosed.pop();
      }
    }
  }
  const nClosed = [];
  setInterval(() => nPages.forEach(nAdvance), 2000);
  async function notifyApi(method, p, body, who, url) {
    let m; const q = url.searchParams;
    const lists = {people: [nPeople, "person"], rotas: [nRotas, "rota"], policies: [nPolicies, "policy"]};
    if (p === "/api/notify") {
      return json({open_pages: nPages.size, queued: 0, sent: nLog.filter((x) => x.status === "sent").length, failed: nLog.filter((x) => x.status === "failed").length, grouped: 0,
        channels: Object.fromEntries(["whatsapp", "sms", "email", "webhook"].map((c) => [c, !!nChannels.get(c)?.enabled])), people: nPeople.size, rotas: nRotas.size,
        policies: nPolicies.size, public_url: nSettings.public_url,
        on_call: [...nRotas.values()].map((r) => ({rota_id: r.rota_id, name: r.name, people: nOnCall(r, now()).map((i) => ({person_id: i, name: nName(i)})), until: nUntil(r, now()), override: false})),
        open: [...nPages.values()].map(nPageView)});
    }
    if (p === "/api/notify/log") return json(nLog.filter((x) => (!q.get("alarm") || x.alarm_id === q.get("alarm")) && (!q.get("status") || x.status === q.get("status")))
      .map((x) => ROLE_RANK[who.role] >= ROLE_RANK.engineer ? x : {...x, address: x.address.slice(0, 4) + "…" + x.address.slice(-3)}).slice(0, Number(q.get("limit") || 500)));
    if (p === "/api/notify/pages") return json({pages: [...[...nPages.values()], ...nClosed].map(nPageView)});
    if (p === "/api/notify/settings") { if (method === "PUT") Object.assign(nSettings, {public_url: body?.public_url || null, group_window_s: Number(body?.group_window_s ?? 30)}); return json(nSettings); }
    if (p === "/api/notify/channels") return json({channels: ["whatsapp", "sms", "email", "webhook"].map((c) => ({channel: c, providers: {email: ["smtp"], sms: ["twilio", "http"], whatsapp: ["meta", "twilio"], webhook: ["webhook"]}[c],
      configured: nChannels.has(c), ...(nChannels.get(c) || {})})), secrets: ["twilio-token", "whatsapp-token"], secrets_here: true});
    if ((m = p.match(/^\/api\/notify\/channels\/(\w+)$/))) {
      if (method === "DELETE") { nChannels.delete(m[1]); return json({deleted: m[1]}); }
      nChannels.set(m[1], {enabled: true, ...body}); return json(nChannels.get(m[1]));
    }
    if (p === "/api/notify/test") return json({status: "failed", latency_ms: null, error: "the hosted demo does not send messages; on your platform this sends a real test", provider_ref: null});
    if ((m = p.match(/^\/api\/notify\/(people|rotas|policies)$/))) {
      const [map, kind] = lists[m[1]];
      if (method === "GET") return json({[m[1]]: [...map.values()].map((x) => kind === "rota" ? {...x, on_call: nOnCall(x, now()), until: nUntil(x, now())} : x)});
      const id = String(body?.[`${kind}_id`] || "").toLowerCase();
      if (!ID_RE.test(id)) return err(422, "NOTIFY_INVALID", `${kind}_id: lower-case letters, digits and dashes`);
      if (map.has(id)) return err(409, "EXISTS", `${kind} '${id}' already exists`);
      if (kind === "person" && !(body.phone || body.email || body.whatsapp)) return err(422, "NOTIFY_INVALID", "give at least one of e-mail, mobile or WhatsApp");
      map.set(id, {enabled: true, ...body, [`${kind}_id`]: id}); return json(map.get(id), 201);
    }
    if ((m = p.match(/^\/api\/notify\/(people|rotas|policies)\/([^/]+)$/))) {
      const [map, kind] = lists[m[1]], id = decodeURIComponent(m[2]);
      if (!map.has(id)) return err(404, "NOT_FOUND", `no ${kind} '${id}'`);
      if (method === "DELETE") { map.delete(id); return json({deleted: id}); }
      map.set(id, {enabled: true, ...body, [`${kind}_id`]: id}); return json(map.get(id));
    }
    return null;
  }

  // ------------------------------------------------------------------ screens (as daq_platform/screens.py; kept in this browser tab)
  const scr = new Map(), scrVersions = new Map();
  (() => {
    const t = (tag) => ({tag: `ss-giza.mcc01.${tag}`});
    const doc = {screen_id: "mcc01", name: "Substation MCC-01", name_ar: "المحطة الفرعية MCC-01", folder: "Power", home: false, size: {w: 1920, h: 1080}, background: null, template: null, order: 0,
      elements: [
        {id: "title", type: "text", x: 30, y: 26, w: 1100, h: 44, label: "Giza substation — MCC-01", label_ar: "محطة الجيزة — MCC-01", props: {size: 28, bold: true}},
        {id: "clock", type: "clock", x: 1660, y: 24, w: 230, h: 46},
        {id: "frame", type: "frame", x: 30, y: 90, w: 1280, h: 960, label: "Single line", label_ar: "المخطط الأحادي"},
        {id: "bus-in", type: "busbar", x: 640, y: 140, w: 1, h: 120, points: [[640, 140], [640, 260]]},
        {id: "incomer-cb", type: "breaker", x: 620, y: 260, w: 40, h: 40, label: "Incomer", label_ar: "قاطع الدخل", asset: "giza-incomer", bind: {tripped: t("incomer.overcurrent-alarm")}},
        {id: "incomer-kw", type: "value", x: 690, y: 258, w: 170, h: 44, asset: "giza-incomer", bind: {value: t("incomer.p-total")}, props: {unit: "kW", decimals: 0}},
        {id: "incomer-v", type: "value", x: 870, y: 258, w: 150, h: 44, bind: {value: t("incomer.voltage-l1")}, props: {decimals: 1}},
        {id: "incomer-hz", type: "value", x: 1030, y: 258, w: 150, h: 44, bind: {value: t("incomer.frequency")}, props: {decimals: 2}},
        {id: "bus-1", type: "busbar", x: 640, y: 300, w: 1, h: 80, points: [[640, 300], [640, 380]]},
        {id: "tr1", type: "transformer", x: 610, y: 380, w: 60, h: 100, label: "TR-1", label_ar: "المحول TR-1", asset: "giza-tr1", bind: {temperature: t("tr1.winding-temp")}},
        {id: "bus-2", type: "busbar", x: 640, y: 480, w: 1, h: 120, points: [[640, 480], [640, 600]]},
        {id: "lv-bus", type: "busbar", x: 200, y: 600, w: 900, h: 1, points: [[200, 600], [1100, 600]], props: {width: 7}},
        ...[1, 2, 3].flatMap((n) => {
          const x = 200 + n * 225;
          return [{id: `f${n}-line`, type: "busbar", x, y: 600, w: 1, h: 160, points: [[x, 600], [x, 760]]},
            {id: `f${n}-arrow`, type: "arrow", x, y: 760, w: 1, h: 60, points: [[x, 760], [x, 820]]},
            {id: `f${n}-label`, type: "text", x: x - 90, y: 830, w: 180, h: 30, label: `Feeder ${n}`, label_ar: `المغذي ${n}`, props: {size: 15, bold: true, align: "middle"}},
            {id: `f${n}-kw`, type: "value", x: x - 85, y: 870, w: 170, h: 40, bind: {value: t(`feeder-${n}.p-total`)}, props: {unit: "kW", decimals: 0}}];
        }),
        {id: "kpi-kw", type: "kpi", x: 1340, y: 100, w: 260, h: 110, label: "Incomer power", label_ar: "قدرة الدخل", bind: {value: t("incomer.p-total")}, props: {unit: "kW", decimals: 0}},
        {id: "kpi-pf", type: "kpi", x: 1620, y: 100, w: 260, h: 110, label: "Power factor", label_ar: "معامل القدرة", bind: {value: t("incomer.pf")}, props: {decimals: 3}},
        {id: "bar-tr", type: "bar", x: 1340, y: 240, w: 540, h: 58, label: "TR-1 winding temperature", label_ar: "حرارة ملفات المحول", bind: {value: t("tr1.winding-temp")}, props: {min: 20, max: 120, hi: 74, hihi: 100, unit: "°C"}},
        {id: "trend", type: "trend", x: 1340, y: 330, w: 540, h: 250, label: "Incomer power, 1 h", label_ar: "قدرة الدخل، ساعة", bind: {value: t("incomer.p-total")}, props: {minutes: 60}},
        {id: "alarms", type: "alarms", x: 1340, y: 610, w: 540, h: 300, label: "Alarms", label_ar: "الإنذارات", props: {rows: 9}},
      ]};
    scr.set(doc.screen_id, {...doc, version: 1, updated: iso(now()), updated_by: "khaled"});
    scrVersions.set(doc.screen_id, [{version: 1, doc: scr.get(doc.screen_id), saved: iso(now()), saved_by: "khaled"}]);
  })();
  function tagValues(tags) {
    const k = knownTags(), out = {};
    tags.forEach((tg) => { const v = latest.get(tg), d = k.get(tg); if (v || d) out[tg] = {v: v ? v.v : null, q: v ? v.q : null, ts: v ? v.ts : null, unit: d?.pt.unit || null, data_type: d?.pt.data_type || null}; });
    return out;
  }
  const scrTags = (doc, roles = {}) => [...new Set(doc.elements.flatMap((e) => Object.values(e.bind || {}).map((b) => b.tag || roles[b.role]).filter(Boolean)))];
  function scrClean(b, id) {
    if (!ID_RE.test(id || "")) return [null, err(422, "SCREEN_INVALID", "screen_id: lower-case letters, digits and dashes")];
    if (!String(b?.name || "").trim()) return [null, err(422, "SCREEN_INVALID", "name: required")];
    const els = Array.isArray(b.elements) ? b.elements : [];
    const known = window.OpcareSymbols?.all || {};
    for (const [i, e] of els.entries()) if (!known[e.type]) return [null, err(422, "SCREEN_INVALID", `elements[${i}].type: unknown '${e.type}'`)];
    return [{screen_id: id, name: String(b.name).slice(0, 80), name_ar: b.name_ar || null, folder: b.folder || null, size: b.size || {w: 1920, h: 1080}, background: b.background || null,
      template: b.template || null, home: !!b.home, order: Number(b.order || 0), elements: els}, null];
  }
  function scrSave(doc, user) {
    const list = scrVersions.get(doc.screen_id) || [], version = (list[0]?.version || 0) + 1, full = {...doc, version, updated: iso(now()), updated_by: user};
    scr.set(doc.screen_id, full); list.unshift({version, doc: full, saved: iso(now()), saved_by: user}); scrVersions.set(doc.screen_id, list.slice(0, 30));
    const kt = knownTags();
    return {...full, warnings: scrTags(doc).filter((tg) => !kt.has(tg)).map((tg) => `tag ${tg} does not exist (yet)`)};
  }
  // ------------------------------------------------------------------ reports (roadmap 2.4): the page works on the demo's
  // own history (the last hours this browser has run); files and sending are made by the real platform only
  const reps = new Map();
  (() => {
    const T = "ss-giza.mcc01.";
    reps.set("mcc-shift", {report_id: "mcc-shift", name: "MCC-01 shift report", name_ar: "تقرير وردية لوحة MCC-01", period: "shift", send_at: "07:00", enabled: true,
      shifts: [{name: "Day", name_ar: "النهارية", from: "08:00", to: "20:00"}, {name: "Night", name_ar: "الليلية", from: "20:00", to: "08:00"}],
      sections: [{type: "figures", title: "Power", title_ar: "الطاقة", items: [
        {label: "Incomer power, average", label_ar: "متوسط قدرة الدخل", tag: T + "incomer.p-total", agg: "avg", unit: "kW", decimals: 0},
        {label: "Incomer power, peak", label_ar: "أقصى قدرة للدخل", tag: T + "incomer.p-total", agg: "max", unit: "kW", decimals: 0},
        {label: "Energy (power × hours)", label_ar: "الطاقة (القدرة × الساعات)", tag: T + "incomer.p-total", agg: "energy", unit: "kWh", decimals: 0},
        {label: "TR-1 winding, highest", label_ar: "أعلى حرارة لملفات المحول", tag: T + "tr1.winding-temp", agg: "max", unit: "°C", decimals: 1}]},
        {type: "alarms", title: "Alarms", title_ar: "الإنذارات"}],
      delivery: {people: [], rotas: [], channels: ["email"], formats: ["pdf"]}, updated: iso(now()), updated_by: "khaled"});
  })();
  async function reportsApi(method, p, body, who, url) {
    let m;
    if (p === "/api/reports" && method === "GET") return json({reports: [...reps.values()].map((r) => ({...r, last_run: null})), stats: {made: 0, sent: 0, failed: 0},
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"});
    if (p === "/api/report-runs") return json({runs: []});
    if (p === "/api/reports" && method === "POST") {
      if (!body?.report_id || !body?.sections?.length) return err(400, "BAD_REQUEST", "report_id and at least one section");
      if (reps.has(body.report_id)) return err(409, "EXISTS", `report '${body.report_id}' already exists`);
      reps.set(body.report_id, {...body, updated: iso(now()), updated_by: who.username}); return json(reps.get(body.report_id), 201);
    }
    if ((m = p.match(/^\/api\/reports\/([^/]+)$/))) {
      const id = decodeURIComponent(m[1]);
      if (!reps.has(id)) return err(404, "NOT_FOUND", `no report '${id}'`);
      if (method === "GET") return json(reps.get(id));
      if (method === "PUT") { reps.set(id, {...body, report_id: id, updated: iso(now()), updated_by: who.username}); return json(reps.get(id)); }
      if (method === "DELETE") { reps.delete(id); return json({deleted: id}); }
    }
    if ((m = p.match(/^\/api\/reports\/([^/]+)\/view$/))) {
      const r = reps.get(decodeURIComponent(m[1]));
      if (!r) return err(404, "NOT_FOUND", "no such report");
      const to = now(), from = to - 12 * 3600000, hours = (to - from) / 3600000;       // the demo has only the hours it has been open
      const sections = r.sections.map((s) => {
        if (s.type === "figures") return {...s, items: s.items.map((it) => {
          const pts = (history.get(it.tag) || []).filter((x) => Date.parse(x.ts) >= from && typeof x.v === "number" && x.q >= 192).map((x) => x.v);
          const avg = pts.length ? pts.reduce((a, b) => a + b, 0) / pts.length : null;
          const value = !pts.length ? null : it.agg === "avg" ? avg : it.agg === "max" ? Math.max(...pts) : it.agg === "min" ? Math.min(...pts) : it.agg === "energy" ? avg * Math.min(hours, (to - Date.parse((history.get(it.tag) || [])[0]?.ts || to)) / 3600000)
            : it.agg === "last" ? pts[pts.length - 1] : it.agg === "delta" ? pts[pts.length - 1] - pts[0] : avg;
          return {...it, value};
        })};
        if (s.type === "alarms") return {...s, by_priority: {critical: 0, high: 0, medium: 0, low: 0}, total: 0, top: [], standing: 0, mean_ack_min: null};
        if (s.type === "workorders") return {...s, opened: 0, closed: 0, open_at_end: 0, items: []};
        if (s.type === "readings") return {...s, items: []};
        return {...s, rows: [], total: (s.columns || []).map(() => null), count: 0};
      });
      return json({report_id: r.report_id, name: r.name, name_ar: r.name_ar, site: "Giza substation (demo)", site_ar: "محطة الجيزة (عرض)",
        period: {kind: r.period, from: iso(from), to: iso(to), from_ms: from, to_ms: to, label: "The last 12 hours (demo)", label_ar: "آخر 12 ساعة (عرض)"}, generated: iso(to), sections});
    }
    if (/^\/api\/(reports\/[^/]+\/(file|send)|report-runs\/)/.test(p))
      return err(501, "NOT_AVAILABLE", "PDF and Excel files, and sending by e-mail and WhatsApp, are made by the platform, not in this browser demo");
    return null;
  }
  // ------------------------------------------------------------------ energy (roadmap 3.1): illustrative figures for the
  // demo's substation; consumption from history, costs and the check against bills are worked out by the platform
  const EN = window.OPCARE_ENERGY || {presets: [], utilities: {electricity: "kWh", water: "m³", gas: "m³"}};
  const enTariffs = new Map(EN.presets.filter((t) => t.tariff_id === "eg-mv-2026-04").map((t) => [t.tariff_id, {...t, source: t.source}]));
  const enMeters = new Map([
    ["incomer", {meter_id: "incomer", name: "MCC-01 incomer", name_ar: "دخل لوحة MCC-01", utility: "electricity", kind: "register", tag: "ss-giza.mcc01.incomer.energy-import", factor: 1, tariff_id: "eg-mv-2026-04", account: "NCEDC 1100-0001"}],
    ["feeders", {meter_id: "feeders", name: "Outgoing feeders", name_ar: "المغذيات الخارجة", utility: "electricity", kind: "virtual", terms: [{tags: "ss-giza.mcc01.feeder-*.energy-import", factor: 1}]}],
    ["losses", {meter_id: "losses", name: "Panel losses", name_ar: "فقد اللوحة", utility: "electricity", kind: "virtual", terms: [{meter: "incomer", factor: 1}, {meter: "feeders", factor: -1}]}]]);
  function enMonths(n) {
    const out = [], d = new Date(); d.setDate(1);
    for (let i = n - 1; i >= 0; i--) { const x = new Date(d.getFullYear(), d.getMonth() - i, 1); out.push({month: `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}`, partial: i === 0}); }
    return out;
  }
  async function energyApi(method, p, body, who, url) {
    if (p === "/api/energy" && method === "GET") return json({meters: [...enMeters.values()], tariffs: [...enTariffs.values()], bills: [], presets: EN.presets, utilities: EN.utilities,
      settings: {tolerance: 2}, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"});
    if (p === "/api/energy/monthly") {
      const months = enMonths(Math.min(36, Number(url.searchParams.get("months") || 12)));
      const base = months.map((m, i) => Math.round((520000 + 90000 * Math.sin((Number(m.month.slice(5)) - 2) / 12 * 2 * Math.PI)) * (m.partial ? new Date().getDate() / 30 : 1)));
      const q = {incomer: base, feeders: base.map((v) => Math.round(v * 0.987)), losses: base.map((v) => Math.round(v * 0.013))};
      return json({months, currency: "EGP", meters: [...enMeters.values()].map((m) => ({...m, unit: "kWh",
        values: q[m.meter_id].map((v) => ({quantity: v, export: null, cost: m.tariff_id ? Math.round(v * 2.55 * 100) / 100 : null}))}))});
    }
    if (p === "/api/energy/reconcile") return json({tolerance: 2, bills: [], counted: 0, passed: 0, verdict: false});
    if (p === "/api/energy/carbon") return json({factors: [], sources: [], entries: [], presets: [], settings: {gwp: "AR6", intensity: null, memo: [], target: null},
      gwp_sets: ["AR6", "AR5"], refrigerants: [], scopes: [1, 2, 3], categories: []});
    if (p === "/api/energy/performance") return json({enpis: [], baselines: [], kinds: ["meter", "counter", "integral", "hours", "avg", "cdd", "hdd", "days", "constant", "asset_count"]});
    if (p.startsWith("/api/energy")) return err(501, "NOT_AVAILABLE", "Meters, tariffs and bills are saved and worked out by the platform, not in this browser demo");
    return null;
  }
  async function screensApi(method, p, body, who, url) {
    let m;
    if (p === "/api/values") return json(tagValues((url.searchParams.get("tags") || "").split(",").filter(Boolean)));
    if (p === "/api/screens" && method === "GET") return json({screens: [...scr.values()].map((d) => ({screen_id: d.screen_id, name: d.name, name_ar: d.name_ar, folder: d.folder, template: d.template,
      home: d.home, size: d.size, order: d.order, version: d.version, updated: d.updated, updated_by: d.updated_by, elements: d.elements.length}))});
    if (p === "/api/screens" && method === "POST") {
      const id = String(body?.screen_id || "").toLowerCase();
      if (scr.has(id)) return err(409, "EXISTS", `screen '${id}' already exists`);
      const [doc, e] = scrClean(body, id); if (e) return e;
      return json(scrSave(doc, who.username), 201);
    }
    if ((m = p.match(/^\/api\/screens\/([^/]+)(\/(data|versions|restore))?$/))) {
      const id = decodeURIComponent(m[1]), cur = scr.get(id);
      if (!cur) return err(404, "NOT_FOUND", `no screen '${id}'`);
      if (m[3] === "data") {
        const asset = url.searchParams.get("asset"), roles = {};
        if (asset) (assetTags.get(asset) || []).forEach((b) => { roles[b.role] = b.tag_id; });
        const assets = {};
        [asset, ...cur.elements.map((e) => e.asset)].filter(Boolean).forEach((a) => { const x = assetsDb.get(a); if (x) assets[a] = {name: x.name, parent_id: x.parent_id}; });
        return json({roles, values: tagValues(scrTags(cur, roles)), assets});
      }
      if (m[3] === "versions") return json({versions: (scrVersions.get(id) || []).map((v) => ({version: v.version, saved: v.saved, saved_by: v.saved_by, elements: v.doc.elements.length}))});
      if (m[3] === "restore") { const v = (scrVersions.get(id) || []).find((x) => x.version === Number(body?.version)); if (!v) return err(404, "NOT_FOUND", "no such version"); return json(scrSave(v.doc, who.username)); }
      if (method === "GET") return json(cur);
      if (method === "PUT") {
        if (body?.base_version !== undefined && body.base_version !== null && body.base_version !== cur.version) return err(409, "CHANGED", `${cur.updated_by} saved this screen meanwhile (version ${cur.version}); reload it first`);
        const [doc, e] = scrClean(body, id); if (e) return e;
        return json(scrSave(doc, who.username));
      }
      if (method === "DELETE") { scr.delete(id); scrVersions.delete(id); return json({deleted: id}); }
    }
    return null;
  }
  alarmsReady = true;

  // ---- Insights (roadmap 6.1): a snapshot of the live service run on the gated-community twin's history
  // (182 days with known faults; pilots/gated-community/analytics_backtest.py). Confirm / dismiss work in the page.
  const INS = window.__DEMO_INSIGHTS__ || {insights: [], forecasts: [], backtest: null, settings: {models: {}, promote: []}};
  const insById = new Map(INS.insights.map((i) => [i.id, i]));
  function insightsApi(method, p, body, who, url) {
    let m;
    if (p === "/api/insights" && method === "GET") {
      const st = url.searchParams.get("state") || "open";
      const all = [...insById.values()], judged = all.filter((i) => i.verdict);
      const conf = judged.filter((i) => i.verdict === "confirmed").length;
      return json({insights: all.filter((i) => st === "all" || i.state === st).map(({series, ...i}) => i), open: all.filter((i) => i.state === "open").length,
        judged: judged.length, confirmed: conf, live_precision: judged.length ? Math.round(1000 * conf / judged.length) / 1000 : null, last_run: INS.settings.last_run || {}});
    }
    if ((m = p.match(/^\/api\/insights\/([^/]+)$/)) && method === "GET") {
      const i = insById.get(decodeURIComponent(m[1])); return i ? json(i) : err(404, "NOT_FOUND", "no such insight");
    }
    if ((m = p.match(/^\/api\/insights\/([^/]+)\/feedback$/)) && method === "POST") {
      const i = insById.get(decodeURIComponent(m[1])); if (!i) return err(404, "NOT_FOUND", "no such insight");
      const note = String(body?.note || "").trim();
      if (!["confirmed", "dismissed"].includes(body?.verdict)) return err(400, "BAD_REQUEST", "verdict: confirmed or dismissed, with an optional note");
      if (body.verdict === "dismissed" && note.length < 3) return err(400, "BAD_REQUEST", "say why it is dismissed (3 characters or more): it makes the model less sensitive there");
      i.verdict = body.verdict; i.notes = [...(i.notes || []), {by: who.username, at: iso(now()), verdict: body.verdict, note}];
      return json(i);
    }
    if (p === "/api/forecasts") return json({forecasts: INS.forecasts});
    if (p === "/api/analytics/backtest" && method === "GET") return json(INS.backtest || {});
    if (p === "/api/analytics/settings" && method === "GET") return json(INS.settings);
    if (p === "/api/analytics/settings" && method === "PUT") { if (Array.isArray(body?.promote)) INS.settings.promote = body.promote; return json(INS.settings); }
    if (p === "/api/analytics/run") return err(501, "NOT_AVAILABLE", "the models run in the platform on the site's history; this page shows a run on the twin's 182 days");
    return err(404, "NOT_FOUND", "no such route");
  }

  // ---- Failure risk (roadmap 6.2): a daily rating of the gated-community twin's equipment, 18 days before the end of a
  // year in which equipment wore out (pilots/gated-community/predictive_backtest.py). Approve / cancel work in the page.
  const PMD = window.__DEMO_PREDICTIVE__ || {ratings: {}, requests: [], last_run: {}, backtest: null};
  function predictiveApi(method, p, body, who, url) {
    let m;
    const items = Object.values(PMD.ratings).sort((a, b) => (b.risk ?? -1) - (a.risk ?? -1));
    if (p === "/api/predictive") return json({assets: items, last_run: PMD.last_run,
      counts: Object.fromEntries(["high", "medium", "low", "repair", "unknown"].map((b) => [b, items.filter((a) => a.band === b).length]))});
    if ((m = p.match(/^\/api\/predictive\/assets\/([^/]+)$/))) { const a = PMD.ratings[decodeURIComponent(m[1])]; return a ? json(a) : err(404, "NOT_FOUND", "no rating"); }
    if (p === "/api/predictive/backtest") return json(PMD.backtest || {});
    if (p === "/api/predictive/run") return err(501, "NOT_AVAILABLE", "the platform rates the equipment on the site's history; this page shows a rating of the twin");
    if (p === "/api/work-orders" && method === "GET") { const st = url.searchParams.get("state"); return json({work_orders: PMD.requests.filter((w) => !st || w.state === st)}); }
    if ((m = p.match(/^\/api\/work-orders\/(\d+)$/)) && method === "PATCH") {
      const w = PMD.requests.find((x) => x.wo_id === Number(m[1])); if (!w) return err(404, "NOT_FOUND", "no such work order");
      if (!["open", "cancelled"].includes(body?.state)) return err(409, "BAD_STATE", "a request becomes open or cancelled");
      w.state = body.state; return json(w);
    }
    return err(501, "NOT_AVAILABLE", "work orders are kept by the platform, not in this browser demo");
  }

  async function handle(method, url, body, token) {
    const p = url.pathname.replace(/^.*\/api\//, "/api/");
    let m;
    if (p === "/api/health") return json({status: "ok", time: iso(now()), db: "browser (demo)", login_hint: DEMO_LOGIN});
    let who = null;
    if (!NO_LOGIN.has(p)) {
      const w = whoIs(token || url.searchParams.get("token"), p);
      if (w.error) return w.error;
      who = w.u;
      const need = needs(p, method);
      if (ROLE_RANK[who.role] < ROLE_RANK[need]) return err(403, "FORBIDDEN", `role ${who.role} cannot do this (needs ${need})`);
    }
    const acc = await accountsApi(method, p, body, who, token);
    if (acc) return acc;
    if (p === "/api/docs" || p.startsWith("/api/docs/") || p.startsWith("/api/docs-pdf/")) return docsApi(p, url);
    if (p.startsWith("/api/alarm")) { const r = await alarmsApi(method, p, body, who, url); if (r) return r; }
    if (p.startsWith("/api/notify")) { const r = await notifyApi(method, p, body, who, url); if (r) return r; }
    if (p.startsWith("/api/screens") || p === "/api/values") { const r = await screensApi(method, p, body, who, url); if (r) return r; }
    if (p.startsWith("/api/reports") || p.startsWith("/api/report-runs")) { const r = await reportsApi(method, p, body, who, url); if (r) return r; }
    if (p.startsWith("/api/energy")) { const r = await energyApi(method, p, body, who, url); if (r) return r; }
    if (p.startsWith("/api/insights") || p.startsWith("/api/analytics") || p === "/api/forecasts") return insightsApi(method, p, body, who, url);
    if (p.startsWith("/api/predictive") || p.startsWith("/api/work-orders")) return predictiveApi(method, p, body, who, url);
    if (p === "/api/assistant/settings") return json({enabled: true, provider: "anthropic", model: "claude-sonnet-5-5", base_url: "https://api.anthropic.com", api_key_secret: "assistant-api-key",
      max_steps: 8, ready: false, model_name: null, tools: ["now", "find", "latest", "history", "alarms_active", "alarm_history", "work_orders", "maintenance_due", "insights", "failure_risk", "energy_usage", "carbon", "oee", "shift_logbook"]});
    if (p === "/api/assistant/conversations") return json({conversations: []});
    if (p.startsWith("/api/assistant")) return err(409, "NOT_CONFIGURED", "this browser demo has no language model connected: on the platform an administrator sets Claude (with its key) or an on-premise model, and the assistant then answers from the site's data");
    if (p === "/api/maintenance") return json({plans: [], kinds: ["run_hours", "starts", "usage", "calendar", "condition"]});
    if (p === "/api/maintenance/due") return json({due: []});
    if (p === "/api/production") return json({lines: [], reasons: [], areas: [], areas_all: []});
    if (p.startsWith("/api/production") || p.startsWith("/api/logbook")) return err(501, "NOT_AVAILABLE", "OEE and the shift logbook are kept by the platform, not in this browser demo");
    if (p.startsWith("/api/maintenance")) return err(501, "NOT_AVAILABLE", "Maintenance plans are kept and checked by the platform, not in this browser demo");
    if (p === "/api/history" || p === "/api/history-settings" || p.startsWith("/api/calcs")) { const r = await calcsApi(method, p, body, who, url); if (r) return r; }
    if (p.startsWith("/api/assets") || p.startsWith("/api/templates")) {
      if (!assetsDb.size && !aSeeded) { aSeeded = true; aSeed(); }
      const r = (await templatesApi(method, p, body, who, url)) || (p.startsWith("/api/assets") ? await assetsApi(method, p, body, who, url) : null); if (r) return r; }
    if (p === "/api/catalog") return json(catalog());
    if (p === "/api/sources" && method === "GET") return json(listSources());
    if (p === "/api/sources" && method === "POST") { const [doc, e] = prepare(body, true); if (e) return e; save(doc, "khaled", true); return json(doc, 201); }
    if (p === "/api/sources-check") {
      const create = url.searchParams.get("mode") !== "update";
      const [doc, e] = prepare(body, create, url.searchParams.get("source_id")); return e || json({ok: true, config: doc});
    }
    if (p === "/api/opcua-certificate") {
      const name = body?.name || url.searchParams.get("name") || "opcua-client", cert_ref = `${name}.cert.pem`, key_ref = `${name}.key.pem`;
      if (!/^[A-Za-z0-9_-]{1,64}$/.test(name)) return err(400, "BAD_REQUEST", "certificate name: 1-64 letters, digits, dash or underscore");
      const exists = secrets.has(cert_ref) && secrets.has(key_ref);
      if (method === "GET" && !exists) return json({cert_ref, key_ref, exists: false});
      let created = false;
      if (method === "POST" && (!exists || body?.regenerate)) {
        const tp = Array.from(crypto.getRandomValues(new Uint8Array(20)), (b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
        const pem = "-----BEGIN CERTIFICATE-----\n" + btoa(`Opcare DAQ demo certificate ${tp} (the hosted demo makes no real key)`) + "\n-----END CERTIFICATE-----\n";
        secrets.set(cert_ref, pem); secrets.set(key_ref, "(private key kept on the edge node)"); certThumbs.set(name, tp);
        audit.unshift({ts: iso(now()), user: who.username, action: "create_opcua_certificate", target: name, detail: tp});
        created = true;
      }
      return json({cert_ref, key_ref, exists: true, created, thumbprint: certThumbs.get(name), application_uri: `urn:opcare:daq:${name}`,
        subject: "O=Opcare Smart Services,CN=Opcare DAQ " + name, not_after: "2036-11-27", certificate_pem: secrets.get(cert_ref)});
    }
    if (p === "/api/secrets" && method === "GET") return json({names: [...secrets.keys()].sort(), managed_here: true});
    if ((m = p.match(/^\/api\/secrets\/([^/]+)$/)) && method === "PUT") {
      const name = decodeURIComponent(m[1]);
      if (!/^[A-Za-z0-9._-]{1,128}$/.test(name)) return err(400, "BAD_REQUEST", "secret name: 1-128 letters, digits, dot, dash or underscore");
      if (typeof body?.value !== "string" || !body.value) return err(400, "BAD_REQUEST", "value must be text");
      secrets.set(name, body.value);
      audit.unshift({ts: iso(now()), user: "khaled", action: "store_secret", target: name, detail: ""});
      return json(null, 204);
    }
    if (p === "/api/sources-browse") {
      const create = url.searchParams.get("mode") !== "update";
      const [doc, e] = prepare(body?.config, create, url.searchParams.get("source_id"));
      const res = {spec: "1.0", request_id: ulid(), src: "edge-agent", done: true, ts: iso(now())};
      if (e) { const b = await e.json(); return json({...res, ok: false, error: {code: b.error.code, message: [].concat(b.error.details || b.error.message).join("; ")}}, 502); }
      return browseResponse(res, doc, body);
    }
    if (p === "/api/sources-test") {
      const create = url.searchParams.get("mode") !== "update";
      const [doc, e] = prepare(body, create, url.searchParams.get("source_id"));
      if (e) { const b = await e.json(); return json({spec: "1.0", request_id: ulid(), src: "edge-agent", ok: false, done: true, ts: iso(now()), error: {code: b.error.code, message: [].concat(b.error.details || b.error.message).join("; ")}}, 502); }
      return json({spec: "1.0", request_id: ulid(), src: "edge-agent", ok: true, done: true, ts: iso(now()), result: await testConnection(doc)});
    }
    if ((m = p.match(/^\/api\/sources\/([^/]+)\/admin\/([a-z_]+)$/))) {
      const s = sources.get(decodeURIComponent(m[1])), op = m[2];
      if (!s) return err(404, "NOT_FOUND", "source not found");
      const res = {spec: "1.0", request_id: ulid(), src: s.config.source_id, ok: true, done: true, ts: iso(now())};
      if (op === "ping") res.result = {version: "1.0.0", state: s.status?.state};
      else if (op === "test_connection") res.result = await testConnection(s.config);
      else if (op === "read_now") res.result = {values: (body?.addresses || []).map((a) => ({address: a.address, ...readAddress(s.config, a.address, a.data_type), ts: iso(now())}))};
      else if (op === "get_diagnostics") res.result = {runtime: {state: s.status?.state, revision: s.config.revision}};
      else if (op === "browse" && s.config.type !== "modbus") return browseResponse({...res, src: s.config.source_id}, s.config, body || {});
      else return json({...res, ok: false, error: {code: "OP_UNSUPPORTED", message: `${op} is not supported by the modbus connector`}}, 502);
      await sleep(rnd(80, 250));
      return json(res);
    }
    if ((m = p.match(/^\/api\/sources\/([^/]+)$/))) {
      const sid = decodeURIComponent(m[1]), s = sources.get(sid);
      if (method === "GET") return s ? json({config: s.config, status: s.status || null}) : err(404, "NOT_FOUND", `source ${sid} not found`);
      if (method === "PUT") { const [doc, e] = prepare(body, false, sid); if (e) return e; save(doc, "khaled", false); return json(doc); }
      if (method === "DELETE") {
        if (!s) return err(404, "NOT_FOUND", `source ${sid} not found`);
        s.config.points.forEach((pt) => { tagOwner.delete(pt.tag_id); latest.delete(pt.tag_id); });
        sources.delete(sid);
        audit.unshift({ts: iso(now()), user: "khaled", action: "delete_source", target: sid, detail: ""});
        return json(null, 204);
      }
    }
    if (p === "/api/tags") return json(listTags(url));
    if ((m = p.match(/^\/api\/tags\/([^/]+)\/history$/))) {
      const minutes = Number(url.searchParams.get("minutes") || 60), from = now() - minutes * 60000;
      return json((history.get(decodeURIComponent(m[1])) || []).filter((h) => Date.parse(h.ts) >= from).slice(-Number(url.searchParams.get("limit") || 2000)));
    }
    if (p === "/api/events") return json(events.slice(0, Number(url.searchParams.get("limit") || 100)));
    if (p === "/api/audit") return json(audit);
    if (p === "/api/stats") return json({ingest: {}, sequences: {}, live_clients: streams.size});
    // report files (PDF, Excel, Word) are made by the platform's own report engine, not in the browser
    if (method === "GET" && /\/(file|pack|pdf|xlsx|workbook|worksheet|welcome)$|\.(pdf|xlsx|docx)$/.test(p))
      return err(501, "NOT_AVAILABLE", "In this browser demo the PDF, Excel and Word files are not made (the platform makes them): use Print instead");
    return err(404, "NOT_FOUND", `no route ${method} ${p}`);
  }

  async function browseResponse(res, doc, args) {
    if (doc.type === "udp") {
      await sleep(Math.min(8, args.listen_s || 10) * 250);
      return json({...res, ok: true, result: listen(doc, args.depth || 1)});
    }
    if (doc.type === "mqtt") {
      await sleep(Math.min(8, args.listen_s || 10) * 250);
      if (!brokerOk(doc)) return json({...res, ok: false, error: {code: "CONN_REFUSED", message: `cannot connect to ${doc.connection.broker_url}`}}, 502);
      return json({...res, ok: true, result: mqttListen(doc)});
    }
    if (doc.type === "iec61850") {
      await sleep(rnd(150, 350));
      const a = iecAccess(doc);
      return a.error ? json({...res, ok: false, error: a.error}, 502) : json({...res, ok: true, result: iecBrowse(args.path, doc)});
    }
    if (doc.type === "camera") {
      await sleep(args.path ? rnd(400, 700) : Math.min(4, args.listen_s || 5) * 500);
      const out = camBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (BLD_TYPES.includes(doc.type)) {
      await sleep(doc.type === "knx" && !args.path ? Math.min(10, args.listen_s || 10) * 200 : rnd(250, 600));
      const out = doc.type === "knx" ? (knxAccess(doc).error ? {error: knxAccess(doc).error} : knxBrowse(doc)) : lonBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (OG_TYPES.includes(doc.type)) {
      await sleep(doc.type === "ais" && !args.path ? Math.min(10, args.listen_s || 10) * 250 : VM_TYPES.includes(doc.type) && !args.path ? 1500 : doc.type === "wits0" ? 1600 : String(args.path || "").startsWith("scan:") ? 3000 : rnd(300, 700));
      const out = ogBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (METER_TYPES.includes(doc.type)) {
      await sleep(doc.type === "wmbus" && !args.path ? Math.min(10, args.listen_s || 10) * 200 : String(args.path || "").startsWith("scan:") ? 2500 : rnd(300, 800));
      const out = meterBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (IOT_TYPES.includes(doc.type)) {
      await sleep(doc.type === "amqp" ? Math.min(8, args.listen_s || 10) * 250 : rnd(250, 600));
      const out = iotBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (AREA_TYPES.includes(doc.type)) {
      await sleep(rnd(250, 600));
      const out = areaBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (PLC_TYPES.includes(doc.type)) {
      await sleep(doc.type === "profinet" && !args.path ? 2000 : args.address ? 2000 : rnd(250, 600));
      const out = doc.type === "enip" ? enipBrowse(doc, args) : pnBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (MED_TYPES.includes(doc.type)) {
      await sleep(rnd(250, 600));
      const out = medBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (RECORD_TYPES.includes(doc.type)) {
      await sleep(rnd(250, 600));
      const out = doc.type === "sql" ? sqlBrowse(doc, args.path) : doc.type === "rest" ? restBrowse(doc, args) : fileBrowse(doc, args);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (doc.type === "bacnet") {
      await sleep(rnd(250, 500));
      const out = bmsBrowse(doc, args.path);
      return out.error ? json({...res, ok: false, error: out.error}, 502) : json({...res, ok: true, result: out});
    }
    if (doc.type === "iec104") {
      await sleep(rnd(250, 500));
      const a = gwAccess(doc);
      if (a.error && a.error.code !== "ADDR_INVALID") return json({...res, ok: false, error: a.error}, 502);
      return json({...res, ok: true, result: gwBrowse(args.path)});
    }
    if (doc.type === "dnp3") {
      await sleep(rnd(200, 450));
      const a = dnpAccess(doc);
      return a.error ? json({...res, ok: false, error: a.error}, 502) : json({...res, ok: true, result: dnpBrowse(args.path)});
    }
    if (doc.type === "opcua") {
      await sleep(rnd(200, 450));
      const a = uaAccess(doc);
      return a.error ? json({...res, ok: false, error: a.error}, 502) : json({...res, ok: true, result: uaBrowse(args.path, doc)});
    }
    if (doc.type === "snmp") {
      await sleep(rnd(200, 500));
      const w = walk(doc, args.path, Math.min(5000, args.max_items || 500));
      return w.error ? json({...res, ok: false, error: w.error}, 502) : json({...res, ok: true, result: w.result});
    }
    return json({...res, ok: false, error: {code: "OP_UNSUPPORTED", message: "browse is not supported by the modbus connector"}}, 502);
  }

  // ------------------------------------------------------------------ the manuals behind the "?" button
  // Built into the page by build_web_demo.py from docs/manuals with the platform's own code (daq_platform.manuals).
  let docsData = null;
  const docs = () => docsData || (docsData = JSON.parse(document.getElementById("demo-docs")?.textContent || '{"manuals":[],"chapters":{},"search":[]}'));
  function docsApi(p, url) {
    let m;
    if (p === "/api/docs") return json({manuals: docs().manuals});
    if (p === "/api/docs/search") {                      // the same rules as Library.search on the platform
      const lang = url.searchParams.get("lang") === "ar" ? "ar" : "en";
      const words = String(url.searchParams.get("q") || "").slice(0, 200).toLowerCase().trim().split(/\s+/).filter((w) => w.length > 1).slice(0, 6);
      if (!words.length) return json({hits: []});
      const hits = [];
      for (const [manual, lg, chapter, chapterTitle, section, sectionTitle, text, heading] of docs().search) {
        if (lg !== lang) continue;
        const low = text.toLowerCase();
        if (!words.every((w) => low.includes(w))) continue;
        const k = low.indexOf(words[0]);
        hits.push({manual, chapter, chapter_title: chapterTitle, section, section_title: sectionTitle,
          excerpt: (k > 60 ? "…" : "") + text.slice(Math.max(0, k - 60), k + 140) + (k + 140 < text.length ? "…" : ""),
          score: (heading ? 3 : 1) * words.reduce((n, w) => n + low.split(w).length - 1, 0)});
      }
      hits.sort((a, b) => b.score - a.score);
      const seen = new Set(), out = [];
      for (const x of hits) { const key = `${x.manual}|${x.chapter}|${x.section}`; if (!seen.has(key)) { seen.add(key); out.push(x); } }
      return json({hits: out.slice(0, 30)});
    }
    if ((m = p.match(/^\/api\/docs\/([\w-]+)\/(en|ar)\/([\w-]+)$/))) {
      const ch = docs().chapters[`${m[1]}/${m[2]}/${m[3]}`];
      return ch ? json(ch) : err(404, "NOT_FOUND", "no such chapter");
    }
    if (p.startsWith("/api/docs-pdf/")) return err(501, "NOT_AVAILABLE", "The manual's PDF is made by the platform; in this browser demo read the manual here");
    return err(404, "NOT_FOUND", "no such manual");
  }

  const realFetch = window.fetch.bind(window);
  window.fetch = async (input, opts = {}) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    if (!url.pathname.includes("/api/")) return realFetch(input, opts);
    let body;
    try { body = opts.body ? JSON.parse(opts.body) : undefined; } catch (e) { return err(400, "BAD_REQUEST", "body is not valid JSON"); }
    await sleep(rnd(15, 60));                                                     // a little network-like delay
    const auth = new Headers(opts.headers || {}).get("Authorization") || "";
    return handle((opts.method || "GET").toUpperCase(), url, body, auth.replace(/^Bearer\s+/i, ""));
  };

  // ------------------------------------------------------------------ the substation that is already configured
  const hr = (dev, address, encoding, extra = {}) => ({device: dev, table: "holding_register", address, encoding, ...extra});
  const mccPoints = [
    ["incomer.p-total", "float", "kW", hr("incomer", 0, "float32")], ["incomer.q-total", "float", "kvar", hr("incomer", 2, "float32")],
    ["incomer.voltage-l1", "float", "V", hr("incomer", 4, "uint16"), 0.1], ["incomer.current-l1", "float", "A", hr("incomer", 5, "uint16"), 0.1],
    ["incomer.frequency", "float", "Hz", hr("incomer", 6, "uint16"), 0.01], ["incomer.pf", "float", null, hr("incomer", 7, "int16"), 0.001],
    ["incomer.energy-import", "int", "kWh", hr("incomer", 10, "uint32")], ["incomer.overcurrent-alarm", "bool", null, hr("incomer", 12, "bit", {bit: 0})],
    ["incomer.breaker-closed", "bool", null, {device: "incomer", table: "coil", address: 0, encoding: "bool"}],
    ["feeder-2.p-total", "float", "kW", hr("feeder-2", 0, "float32")], ["feeder-2.current-l1", "float", "A", hr("feeder-2", 5, "uint16"), 0.1],
    ["tr1.oil-temp", "float", "degC", {device: "tr1-relay", table: "input_register", address: 100, encoding: "int16"}, 0.1],
    ["tr1.winding-temp", "float", "degC", {device: "tr1-relay", table: "input_register", address: 101, encoding: "int16"}, 0.1],
  ].map(([name, dt, unit, address, gain]) => ({tag_id: `ss-giza.mcc01.${name}`, data_type: dt, address, ...(unit ? {unit} : {}),
    ...(gain ? {scaling: {gain, offset: 0}} : {}), ...(dt === "float" ? {deadband: {mode: "abs", value: 0.05}} : {})}));
  const mcc = {spec: "1.0", revision: 1, site: "ss-giza-220kv", source_id: "modbus-mcc-01", type: "modbus", name: "MCC-01 energy meters", enabled: true,
    connection: {transport: "tcp", host: "10.20.1.31", port: 502, devices: [{id: "incomer", unit_id: 1, name: "Incomer meter"},
      {id: "feeder-2", unit_id: 2, name: "Feeder 2 meter"}, {id: "tr1-relay", unit_id: 3, name: "Transformer 1 relay"}]},
    acquisition: {default_scan_ms: 1000, batch_max_values: 500, batch_max_ms: 500, integrity_s: 300, request_timeout_ms: 800},
    points: mccPoints};
  sources.set(mcc.source_id, {config: mcc, updated_by: "demo-setup", updated_ms: t0 - 3600e3});
  mcc.points.forEach((p) => tagOwner.set(p.tag_id, mcc.source_id));
  for (let ms = t0 - 15 * 60e3; ms < t0; ms += 5000) {                         // 15 minutes of history for the charts
    mcc.points.forEach((p) => { if (p.address.device === "feeder-2" && feeder2Down(ms)) record(p.tag_id, null, 24, ms); else record(p.tag_id, mccValue(p.tag_id, ms), 192, ms); });
  }
  const s0 = sources.get(mcc.source_id);
  s0.boot = "demo"; s0.started = t0 - 3600e3; s0.values = 3600 * 8; s0.batches = 3600; s0.devState = {incomer: "connected", "feeder-2": "connected", "tr1-relay": "connected"};
  s0.lastOk = {}; s0.connectAt = 0;
  [["conn.connected", "info", "Device incomer connected"], ["conn.connected", "info", "Device feeder-2 connected"],
    ["conn.connected", "info", "Device tr1-relay connected"]].forEach(([t, sev, msg], i) =>
    events.unshift({spec: "1.0", id: ulid(), src: mcc.source_id, type: t, severity: sev, ts: iso(t0 - 3600e3 + i * 1000), message: msg}));
  setInterval(tick, 1000);
  setTimeout(tick, 50);
})();
