"""A simulated drilling rig for tests and the demo: one drilling model (time-based, so history is consistent) behind

- a WITS level 0 feed: a TCP server the connector connects to, a client that connects to the connector's listener,
  or a 'serial' line (TCP socket for pyserial's socket:// URL); a block every `interval_s`;
- a WITSML 1.4.1.1 store (SOAP over HTTP, Basic authentication): well, wellbore, a time-indexed surface log
  (one row every 5 s, back to 48 h ago) and a depth-indexed log (one row per 0.5 m drilled), with
  returnElements, maxReturnNodes and partial results (result 2);
- an ETP 1.2 store (WebSocket + Avro) with the same channels: see etp_store.py.

Write functions (AddToStore, UpdateInStore, DeleteFromStore) answer an error and are recorded in `refused`.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import math
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

T0 = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc).timestamp()      # spud of the simulated well
STEP_S = 5                                                               # time log spacing
WELL, WELLBORE = "w-zohr-7", "wb-zohr-7-st0"
USER, PASSWORD = "opcare", "rig-data"

CHANNELS = [  # mnemonic, unit, description, WITS item
    ("BITDEP", "m", "Bit depth", "0108"), ("HOLEDEP", "m", "Hole depth", "0110"), ("BLKPOS", "m", "Block position", "0112"),
    ("ROP", "m/h", "Rate of penetration", "0113"), ("HKLD", "kN", "Hookload", "0114"), ("WOB", "kN", "Weight on bit", "0116"),
    ("TORQUE", "kN.m", "Rotary torque", "0118"), ("RPM", "rpm", "Rotary speed", "0120"), ("SPP", "kPa", "Standpipe pressure", "0121"),
    ("SPM1", "1/min", "Pump 1 stroke rate", "0123"), ("TVA", "m3", "Active tank volume", "0126"), ("FLOWIN", "L/min", "Flow in", "0130"),
    ("MWIN", "kg/m3", "Mud density in", "0132"), ("GASA", "%", "Total gas", "0140")]


def model(t: float) -> dict[str, float]:
    """The rig at epoch time t: drilling ahead at ~18 m/h with connections every 30 minutes."""
    e = t - T0
    cycle = e % 1800                                    # a 30-minute stand: 27 min drilling, 3 min connection
    drilling = cycle < 1620
    rop = (18 + 4 * math.sin(e / 600) + 2 * math.sin(e / 97)) if drilling else 0.0
    hole = 3000 + (e // 1800) * 1620 * 18 / 3600 + min(cycle, 1620) * (18 / 3600)
    bit = hole if drilling else hole - 0.5
    return {"BITDEP": round(bit, 2), "HOLEDEP": round(hole, 2), "BLKPOS": round(28 - (cycle / 1620) * 27 if drilling else 28.0, 2),
            "ROP": round(rop, 2), "HKLD": round((1180 - 95 * math.sin(e / 300)) if drilling else 1450, 1),
            "WOB": round((95 + 12 * math.sin(e / 300)) if drilling else 0.0, 1), "TORQUE": round((18.5 + 2 * math.sin(e / 45)) if drilling else 0.0, 2),
            "RPM": round((120 + 5 * math.sin(e / 33)) if drilling else 0.0, 1), "SPP": round((21500 + 400 * math.sin(e / 120)) if drilling else 300, 0),
            "SPM1": round(95.0 if drilling else 0.0, 1), "TVA": round(82.4 + 0.6 * math.sin(e / 900), 2),
            "FLOWIN": round(2850 + 40 * math.sin(e / 200) if drilling else 0.0, 0), "MWIN": round(1210 + 2 * math.sin(e / 1800), 1),
            "GASA": round(max(0.0, 0.8 + 0.6 * math.sin(e / 400) + (1.5 if 900 < cycle < 960 else 0)), 2)}


def iso(t: float) -> str:
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def wits_block(t: float) -> bytes:
    m = model(t)
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    items = {"0101": "ZOHR-7", "0105": d.strftime("%y%m%d"), "0106": d.strftime("%H%M%S")}
    items.update({w: f"{m[mn]:.2f}" for mn, _, _, w in CHANNELS})
    return ("&&\r\n" + "".join(f"{k}{v}\r\n" for k, v in items.items()) + "!!\r\n").encode()


# ----------------------------------------------------------------------------------------------------- WITS0
class WitsFeed:
    def __init__(self, interval_s: float = 1.0):
        self.interval = interval_s
        self.received = b""                             # what connectors sent us (heartbeats only, we hope)
        self.writers: list[asyncio.StreamWriter] = []
        self.tasks: list[asyncio.Task] = []

    async def start(self, port: int = 0, host: str = "127.0.0.1") -> "WitsFeed":
        self.server = await asyncio.start_server(self._client, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.tasks.append(asyncio.create_task(self._tick()))
        return self

    async def _client(self, r, w) -> None:
        self.writers.append(w)
        try:
            while True:
                d = await r.read(1024)
                if not d:
                    break
                self.received += d
        except (ConnectionError, OSError):
            pass
        if w in self.writers:
            self.writers.remove(w)

    async def push_to(self, host: str, port: int) -> None:
        """Rig as a client: connect to a listener (retrying until it is there)."""
        async def run():
            while True:
                try:
                    r, w = await asyncio.open_connection(host, port)
                except OSError:
                    await asyncio.sleep(0.3)
                    continue
                await self._client(r, w)
                await asyncio.sleep(0.3)
        self.tasks.append(asyncio.create_task(run()))

    async def _tick(self) -> None:
        import time as _t
        while True:
            await asyncio.sleep(self.interval)
            blk = wits_block(_t.time())
            for w in list(self.writers):
                try:
                    w.write(blk)
                    await w.drain()
                except (ConnectionError, OSError):
                    pass

    def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        self.server.close()
        for w in self.writers:
            w.close()


# ----------------------------------------------------------------------------------------------------- WITSML
NS = "http://www.witsml.org/schemas/1series"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(el, name):
    return next((c for c in el if _local(c.tag) == name), None)


class WitsmlStore:
    """WITSML 1.4.1.1 Store (read functions), with a time log back to `history_h` hours and a depth log."""

    def __init__(self, history_h: float = 48, max_rows: int = 2000):
        self.history_h, self.max_rows = history_h, max_rows
        self.calls: list[str] = []
        self.refused: list[str] = []
        self.queries: list[tuple[str, str, str]] = []

    def start(self, port: int = 0, host: str = "127.0.0.1") -> "WitsmlStore":
        store = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                auth = self.headers.get("Authorization", "")
                n = int(self.headers.get("Content-Length", 0))
                request = self.rfile.read(n)            # read the body first, or Windows and macOS clients see a reset
                if auth != "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode():
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="WITSML"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = store.soap(request)
                self.send_response(200)
                self.send_header("Content-Type", "text/xml; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer((host, port), H)
        self.port = self.httpd.server_address[1]
        self.url = f"http://{host}:{self.port}/witsml/store"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # -------------------------------------------------------------- SOAP
    def soap(self, raw: bytes) -> bytes:
        try:
            body = next(e for e in ET.fromstring(raw).iter() if _local(e.tag) == "Body")[0]
        except (ET.ParseError, StopIteration, IndexError):
            return self._fault("malformed request")
        fn = _local(body.tag)
        self.calls.append(fn)
        args = {_local(c.tag): (c.text or "") for c in body}
        if fn == "WMLS_GetVersion":
            return self._resp(fn, [("Result", "1.4.1.1,1.3.1.1")])
        if fn == "WMLS_GetCap":
            cap = ('<capServers xmlns="http://www.witsml.org/api/141" apiVers="1.4.1"><capServer apiVers="1.4.1">'
                   '<name>Opcare simulated rig store</name><vendor>Opcare Smart Services</vendor><version>1.0</version>'
                   '<schemaVersion>1.3.1.1,1.4.1.1</schemaVersion><growingTimeoutPeriod dataObject="log">60</growingTimeoutPeriod>'
                   '<function name="WMLS_GetFromStore"><dataObject>well</dataObject><dataObject>wellbore</dataObject>'
                   '<dataObject maxDataNodes="10000" maxDataPoints="1000000">log</dataObject></function>'
                   '<function name="WMLS_GetVersion"/><function name="WMLS_GetCap"/></capServer></capServers>')
            return self._resp(fn, [("Result", "1"), ("CapabilitiesOut", cap), ("SuppMsgOut", "")])
        if fn != "WMLS_GetFromStore":
            self.refused.append(fn)
            return self._resp(fn, [("Result", "-999"), ("SuppMsgOut", "this simulated store is read-only")])
        wml, query, options = args.get("WMLtypeIn", ""), args.get("QueryIn", ""), args.get("OptionsIn", "")
        self.queries.append((wml, query, options))
        code, xml, msg = self.get_from_store(wml, query, options)
        return self._resp(fn, [("Result", str(code)), ("XMLout", xml), ("SuppMsgOut", msg)])

    def _resp(self, fn: str, parts) -> bytes:
        inner = "".join(f"<{k}>{escape(v)}</{k}>" for k, v in parts)
        return (f'<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
                f'<soap:Body><ns:{fn}Response xmlns:ns="http://www.witsml.org/message/120">{inner}</ns:{fn}Response>'
                f'</soap:Body></soap:Envelope>').encode()

    def _fault(self, s: str) -> bytes:
        return (f'<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><soap:Fault>'
                f'<faultcode>soap:Client</faultcode><faultstring>{escape(s)}</faultstring></soap:Fault></soap:Body></soap:Envelope>').encode()

    # -------------------------------------------------------------- objects
    def get_from_store(self, wml: str, query: str, options: str) -> tuple[int, str, str]:
        opts = dict(p.split("=", 1) for p in options.split(";") if "=" in p)
        try:
            q = ET.fromstring(query)
        except ET.ParseError:
            return -409, "", "the query is not XML"
        head = f'xmlns="{NS}" version="1.4.1.1"'
        if wml == "well":
            return 1, (f'<wells {head}><well uid="{WELL}"><name>ZOHR-7</name><field>Zohr</field><country>Egypt</country>'
                       f'<operator>Opcare demo operator</operator><statusWell>drilling</statusWell></well></wells>'), ""
        if wml == "wellbore":
            return 1, (f'<wellbores {head}><wellbore uidWell="{WELL}" uid="{WELLBORE}"><nameWell>ZOHR-7</nameWell><name>ZOHR-7 ST0</name>'
                       f'<statusWellbore>drilling</statusWellbore><isActive>true</isActive></wellbore></wellbores>'), ""
        if wml != "log":
            return -430, "", f"{wml} is not supported"
        lq = _find(q, "log")
        if lq is None:
            return -401, "", "missing log element"
        uid = lq.get("uid", "")
        if lq.get("uidWell") not in ("", WELL) or lq.get("uidWellbore") not in ("", WELLBORE) or uid not in ("", "log-time", "log-depth"):
            return 1, f"<logs {head}/>", ""
        import time as _t
        now = _t.time()
        logs = []
        for luid in (["log-time", "log-depth"] if not uid else [uid]):
            logs.append(self._log(luid, lq, opts, now))
        code = 2 if any(c == 2 for c, _ in logs) else 1
        return code, f"<logs {head}>{''.join(x for _, x in logs)}</logs>", "more data" if code == 2 else ""

    def _rows(self, luid: str, now: float) -> tuple[list, list]:
        if luid == "log-time":
            end = now - now % STEP_S
            start = end - self.history_h * 3600
            n = int((end - start) / STEP_S)
            return [start + i * STEP_S for i in range(n + 1)], ["TIME"] + [c[0] for c in CHANNELS]
        hole = model(now)["HOLEDEP"]
        return [round(3000 + 0.5 * i, 2) for i in range(int((hole - 3000) / 0.5) + 1)], ["DEPTH", "ROP", "WOB", "RPM", "GASA"]

    def _log(self, luid: str, lq, opts: dict, now: float) -> tuple[int, str]:
        idx, mnems = self._rows(luid, now)
        timed = luid == "log-time"
        units = {"TIME": "s", "DEPTH": "m", **{c[0]: c[1] for c in CHANNELS}}
        desc = {c[0]: c[2] for c in CHANNELS}
        ret = opts.get("returnElements", "requested")
        first = iso(idx[0]) if timed else f"{idx[0]}"
        last = iso(idx[-1]) if timed else f"{idx[-1]}"
        header = (f"<nameWell>ZOHR-7</nameWell><nameWellbore>ZOHR-7 ST0</nameWellbore>"
                  f"<name>{'Surface time log 5 s' if timed else 'Depth log 0.5 m'}</name><objectGrowing>true</objectGrowing>"
                  f"<indexType>{'date time' if timed else 'measured depth'}</indexType>"
                  + (f"<startDateTimeIndex>{first}</startDateTimeIndex><endDateTimeIndex>{last}</endDateTimeIndex>" if timed
                     else f'<startIndex uom="m">{first}</startIndex><endIndex uom="m">{last}</endIndex>')
                  + f"<direction>increasing</direction><indexCurve>{mnems[0]}</indexCurve>"
                  + "".join(f'<logCurveInfo uid="{m}"><mnemonic>{m}</mnemonic>{f"<unit>{units[m]}</unit>" if m != "TIME" else ""}'
                            f'<curveDescription>{desc.get(m, "Index")}</curveDescription>'
                            f'<typeLogData>{"date time" if m == "TIME" else "double"}</typeLogData></logCurveInfo>' for m in mnems))
        if ret in ("header-only", "id-only"):
            return 1, f'<log uidWell="{WELL}" uidWellbore="{WELLBORE}" uid="{luid}">{header if ret == "header-only" else ""}</log>'
        ld = _find(lq, "logData")
        want = [m.strip() for m in ((_find(ld, "mnemonicList").text or "") if ld is not None and _find(ld, "mnemonicList") is not None else "").split(",") if m.strip()]
        want = [m for m in want if m in mnems] or mnems
        if mnems[0] not in want:
            want = [mnems[0]] + want
        s = _find(lq, "startDateTimeIndex" if timed else "startIndex")
        e = _find(lq, "endDateTimeIndex" if timed else "endIndex")
        lo = (dt.datetime.fromisoformat(s.text.replace("Z", "+00:00")).timestamp() if timed else float(s.text)) if s is not None and s.text else None
        hi = (dt.datetime.fromisoformat(e.text.replace("Z", "+00:00")).timestamp() if timed else float(e.text)) if e is not None and e.text else None
        sel = [x for x in idx if (lo is None or x >= lo - 1e-6) and (hi is None or x <= hi + 1e-6)]
        limit = min(int(opts.get("maxReturnNodes", self.max_rows)), self.max_rows)
        code = 2 if len(sel) > limit else 1
        sel = sel[:limit]
        rows = []
        for x in sel:
            m = model(x) if timed else model(T0 + (x - 3000) / 18 * 3600)
            rows.append(",".join([iso(x) if timed else f"{x}"] + [f"{m[k]}" for k in want[1:]]))
        data = (f"<logData><mnemonicList>{','.join(want)}</mnemonicList><unitList>{','.join(units.get(m, '') for m in want)}</unitList>"
                + "".join(f"<data>{r}</data>" for r in rows) + "</logData>")
        return code, f'<log uidWell="{WELL}" uidWellbore="{WELLBORE}" uid="{luid}">{header if ret == "all" else ""}{data}</log>'


async def main():
    feed = await WitsFeed().start(5150, "0.0.0.0")
    store = WitsmlStore().start(8090, "0.0.0.0")
    print(f"WITS0 on tcp/{feed.port}, WITSML on {store.url} ({USER}/{PASSWORD})")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
