"""Simulated MTConnect agent and SHDR adapter for the MTConnect connector's tests and the demo.

A 3-axis vertical machining centre "VMC-3Axis" and a lathe "Lathe-2" run a simple cycle: execution ACTIVE / READY /
STOPPED, part count, program, positions and loads, spindle speed and temperature, a spindle-temperature condition that
goes to WARNING (native code OVERTEMP) and back, a vibration TIME_SERIES and a DATA_SET of macro variables.

    MTConnectAgent(version="2.2")  — REST: GET /probe, /current, /sample (from, count, interval + heartbeat for a
                                     multipart stream), /<device>/…, /assets; MTConnectError NO_DEVICE, OUT_OF_RANGE,
                                     INVALID_REQUEST; PUT / POST are refused and recorded in `writes`.
                                     `restart()` starts a new instance; `buffer` bounds the sequence buffer.
    ShdrAdapter()                  — TCP: sends every value on connect, then changes as SHDR lines; answers `* PING`
                                     with `* PONG <ms>`; everything received is recorded in `received`.

    python tools/simulators/mtconnect_agent.py [http_port] [shdr_port]
"""
from __future__ import annotations

import asyncio
import math
import sys
import time
import urllib.parse
import uuid as _uuid
from xml.sax.saxutils import escape

DEVICES = {
    "VMC-3Axis": {"uuid": "opcare-vmc-01", "id": "d1", "items": [
        # id, name, category, type, subType, units, component, representation
        ("avail", "avail", "EVENT", "AVAILABILITY", "", "", "", "VALUE"),
        ("estop", "estop", "EVENT", "EMERGENCY_STOP", "", "", "Controller", "VALUE"),
        ("mode", "mode", "EVENT", "CONTROLLER_MODE", "", "", "Controller", "VALUE"),
        ("system", "system", "CONDITION", "SYSTEM", "", "", "Controller", "VALUE"),
        ("execution", "execution", "EVENT", "EXECUTION", "", "", "Controller/Path[path1]", "VALUE"),
        ("program", "program", "EVENT", "PROGRAM", "", "", "Controller/Path[path1]", "VALUE"),
        ("part_count", "PartCount", "EVENT", "PART_COUNT", "ALL", "", "Controller/Path[path1]", "VALUE"),
        ("path_feedrate", "Fact", "SAMPLE", "PATH_FEEDRATE", "ACTUAL", "MILLIMETER/SECOND", "Controller/Path[path1]", "VALUE"),
        ("macros", "macros", "EVENT", "VARIABLE", "", "", "Controller/Path[path1]", "DATA_SET"),
        ("Xact", "Xact", "SAMPLE", "POSITION", "ACTUAL", "MILLIMETER", "Axes/Linear[X]", "VALUE"),
        ("Xload", "Xload", "SAMPLE", "LOAD", "", "PERCENT", "Axes/Linear[X]", "VALUE"),
        ("Yact", "Yact", "SAMPLE", "POSITION", "ACTUAL", "MILLIMETER", "Axes/Linear[Y]", "VALUE"),
        ("Zact", "Zact", "SAMPLE", "POSITION", "ACTUAL", "MILLIMETER", "Axes/Linear[Z]", "VALUE"),
        ("servo_z", "servo_z", "CONDITION", "ACTUATOR", "", "", "Axes/Linear[Z]", "VALUE"),
        ("Srpm", "Srpm", "SAMPLE", "ROTARY_VELOCITY", "ACTUAL", "REVOLUTION/MINUTE", "Axes/Rotary[C]", "VALUE"),
        ("Sload", "Sload", "SAMPLE", "LOAD", "", "PERCENT", "Axes/Rotary[C]", "VALUE"),
        ("Stemp", "Stemp", "SAMPLE", "TEMPERATURE", "", "CELSIUS", "Axes/Rotary[C]", "VALUE"),
        ("Stemp_cond", "Stemp_cond", "CONDITION", "TEMPERATURE", "", "", "Axes/Rotary[C]", "VALUE"),
        ("Svib", "Svib", "SAMPLE", "DISPLACEMENT", "", "MILLIMETER", "Axes/Rotary[C]", "TIME_SERIES"),
        ("power", "power", "SAMPLE", "WATTAGE", "", "WATT", "Systems/Electric", "VALUE"),
    ]},
    "Lathe-2": {"uuid": "opcare-lathe-02", "id": "d2", "items": [
        ("l_avail", "avail", "EVENT", "AVAILABILITY", "", "", "", "VALUE"),
        ("l_execution", "execution", "EVENT", "EXECUTION", "", "", "Controller/Path[path1]", "VALUE"),
        ("l_part_count", "PartCount", "EVENT", "PART_COUNT", "ALL", "", "Controller/Path[path1]", "VALUE"),
        ("l_Srpm", "Srpm", "SAMPLE", "ROTARY_VELOCITY", "ACTUAL", "REVOLUTION/MINUTE", "Axes/Rotary[C]", "VALUE"),
    ]},
}
TAG = {"AVAILABILITY": "Availability", "EMERGENCY_STOP": "EmergencyStop", "CONTROLLER_MODE": "ControllerMode", "EXECUTION": "Execution",
       "PROGRAM": "Program", "PART_COUNT": "PartCount", "PATH_FEEDRATE": "PathFeedrate", "VARIABLE": "VariableDataSet",
       "POSITION": "Position", "LOAD": "Load", "ROTARY_VELOCITY": "RotaryVelocity", "TEMPERATURE": "Temperature",
       "DISPLACEMENT": "DisplacementTimeSeries", "WATTAGE": "Wattage"}


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int((t % 1) * 1e6):06d}Z"


class Machine:
    """The simulated values; `tick()` returns the (item id, value, extra) that changed."""

    def __init__(self, period_s: float = 0.5):
        self.t0, self.period = time.time(), period_s
        self.values: dict[str, tuple] = {}
        self.unavailable_lathe = False

    def snapshot(self) -> dict[str, tuple]:
        t = time.time() - self.t0
        cyc = t % 30
        execution = "ACTIVE" if cyc < 22 else "READY" if cyc < 28 else "STOPPED"
        hot = (t % 40) > 30
        v = {
            "avail": ("AVAILABLE",), "estop": ("ARMED",), "mode": ("AUTOMATIC",), "system": ("NORMAL", "", ""),
            "execution": (execution,), "program": ("O1234-BRACKET",), "part_count": (str(int(t // 6)),),
            "path_feedrate": (f"{(25.0 + 5 * math.sin(t)) if execution == 'ACTIVE' else 0.0:.2f}",),
            "macros": ({"#500": f"{12.5:.1f}", "#501": str(int(t // 6) % 7), "TOOL": "T12"},),
            "Xact": (f"{100 * math.sin(t / 3):.3f}",), "Xload": (f"{30 + 10 * math.sin(t):.1f}",),
            "Yact": (f"{60 * math.cos(t / 3):.3f}",), "Zact": (f"{-20 - 5 * math.sin(t / 2):.3f}",),
            "servo_z": ("NORMAL", "", ""),
            "Srpm": (f"{(8000 + 200 * math.sin(t / 4)) if execution == 'ACTIVE' else 0:.0f}",), "Sload": (f"{42 + 8 * math.sin(t / 2):.1f}",),
            "Stemp": (f"{(71.0 if hot else 46.0) + math.sin(t / 5):.1f}",),
            "Stemp_cond": ("WARNING", "OVERTEMP", "Spindle temperature high") if hot else ("NORMAL", "", ""),
            "Svib": ([f"{0.01 * math.sin(t * 10 + k):.4f}" for k in range(5)],),
            "power": (f"{(11500 + 800 * math.sin(t)) if execution == 'ACTIVE' else 1200:.0f}",),
            "l_avail": ("UNAVAILABLE" if self.unavailable_lathe else "AVAILABLE",), "l_execution": ("UNAVAILABLE" if self.unavailable_lathe else "READY",),
            "l_part_count": ("UNAVAILABLE" if self.unavailable_lathe else str(400 + int(t // 20)),), "l_Srpm": ("UNAVAILABLE" if self.unavailable_lathe else "0",),
        }
        return v

    def tick(self) -> list[tuple[str, tuple]]:
        new = self.snapshot()
        changed = [(k, v) for k, v in new.items() if self.values.get(k) != v]
        self.values.update(dict(changed))
        return changed


ITEM = {i[0]: (dev, i) for dev, d in DEVICES.items() for i in d["items"]}


class MTConnectAgent:
    def __init__(self, version: str = "2.2", buffer: int = 2048, period_s: float = 0.25, machine: Machine | None = None):
        self.version, self.buffer_size, self.period = version, buffer, period_s
        self.machine = machine or Machine()
        self.requests: list[tuple[str, str]] = []
        self.writes: list[tuple[str, str]] = []
        self.server = None
        self.port = 0
        self._restart()

    def _restart(self) -> None:
        self.instance = str(int(time.time() * 1000) % 10 ** 9 + len(getattr(self, "requests", [])))
        self.seq = 1
        self.buffer: list[tuple] = []                       # (seq, ts, item id, value tuple)
        self.machine.values = {}
        self._add(self.machine.tick())
        self.changed = asyncio.Event() if _loop_running() else None

    def restart(self) -> None:
        """A new agent instance: the sequence starts again."""
        self._restart()

    def _add(self, changes) -> None:
        now = time.time()
        for k, v in changes:
            self.buffer.append((self.seq, now, k, v))
            self.seq += 1
        if len(self.buffer) > self.buffer_size:
            del self.buffer[: len(self.buffer) - self.buffer_size]

    @property
    def first(self) -> int:
        return self.buffer[0][0] if self.buffer else self.seq

    # ------------------------------------------------------------ documents
    def _ns(self, kind: str) -> str:
        return f'xmlns="urn:mtconnect.org:MTConnect{kind}:{self.version}"'

    def _header(self, extra: str = "") -> str:
        return (f'<Header creationTime="{_iso(time.time())[:19]}Z" sender="opcare-sim" instanceId="{self.instance}" version="{self.version}.0" '
                f'deviceModelChangeTime="{_iso(self.machine.t0)}" bufferSize="{self.buffer_size}" schemaVersion="{self.version}"{extra}/>')

    def probe(self, device: str | None = None) -> str:
        devs = []
        for name, d in DEVICES.items():
            if device and device not in (name, d["uuid"]):
                continue
            tree: dict = {}
            for it in d["items"]:
                node = tree
                for part in [x for x in it[6].split("/") if x]:
                    node = node.setdefault(part, {})
                node.setdefault("__items__", []).append(it)

            def render(node: dict, depth: int) -> str:
                out = ""
                items = node.get("__items__", [])
                if items:
                    out += "<DataItems>" + "".join(
                        f'<DataItem id="{i[0]}" name="{i[1]}" category="{i[2]}" type="{i[3]}"' + (f' subType="{i[4]}"' if i[4] else "")
                        + (f' units="{i[5]}"' if i[5] else "") + (f' representation="{i[7]}"' if i[7] != "VALUE" else "")
                        + (' sampleRate="10"' if i[7] == "TIME_SERIES" else "") + "/>" for i in items) + "</DataItems>"
                kids = [k for k in node if k != "__items__"]
                if kids:
                    out += "<Components>"
                    for k in kids:
                        tag, _, nm = k.partition("[")
                        nm = nm.rstrip("]")
                        out += f'<{tag} id="{d["id"]}_{tag.lower()}{nm.lower()}"' + (f' name="{nm}"' if nm else "") + ">" + render(node[k], depth + 1) + f"</{tag}>"
                    out += "</Components>"
                return out
            devs.append(f'<Device id="{d["id"]}" name="{name}" uuid="{d["uuid"]}"><Description manufacturer="Opcare" model="SIM-{d["id"]}">Simulated {name}</Description>'
                        + render(tree, 0) + "</Device>")
        if device and not devs:
            return self.error("NO_DEVICE", f"Could not find the device '{device}'")
        return (f'<?xml version="1.0" encoding="UTF-8"?><MTConnectDevices {self._ns("Devices")}>{self._header()}'
                f'<Devices>{"".join(devs)}</Devices></MTConnectDevices>')

    def error(self, code: str, text: str) -> str:
        return (f'<?xml version="1.0" encoding="UTF-8"?><MTConnectError {self._ns("Error")}>{self._header()}'
                f'<Errors><Error errorCode="{code}">{escape(text)}</Error></Errors></MTConnectError>')

    def _obs(self, seq: int, ts: float, k: str, v: tuple) -> tuple[str, str, str, str]:
        dev, it = ITEM[k]
        cat, typ, rep = it[2], it[3], it[7]
        stamp = f'dataItemId="{k}" timestamp="{_iso(ts)}" sequence="{seq}"' + (f' name="{it[1]}"' if it[1] else "") + (f' subType="{it[4]}"' if it[4] else "")
        if cat == "CONDITION":
            level = v[0]
            tag = {"NORMAL": "Normal", "WARNING": "Warning", "FAULT": "Fault", "UNAVAILABLE": "Unavailable"}[level]
            el = f'<{tag} {stamp} type="{typ}"' + (f' nativeCode="{v[1]}"' if v[1] else "") + (f">{escape(v[2])}</{tag}>" if v[2] else "/>")
            return dev, it[6], "Condition", el
        tag = TAG.get(typ, typ.title().replace("_", ""))
        val = v[0]
        if rep == "DATA_SET":
            body = "UNAVAILABLE" if val == "UNAVAILABLE" else "".join(f'<Entry key="{escape(a)}">{escape(b)}</Entry>' for a, b in val.items())
            el = f'<{tag} {stamp} count="{0 if val == "UNAVAILABLE" else len(val)}">{body}</{tag}>'
        elif rep == "TIME_SERIES":
            el = f'<{tag} {stamp} sampleCount="{len(val)}" sampleRate="10">{" ".join(val)}</{tag}>'
        else:
            el = f"<{tag} {stamp}>{escape(str(val))}</{tag}>"
        return dev, it[6], "Samples" if cat == "SAMPLE" else "Events", el

    def streams(self, obs: list[tuple], device: str | None = None, nxt: int | None = None) -> str:
        groups: dict = {}
        for o in obs:
            dev, comp, grp, el = self._obs(*o)
            if device and device not in (dev, DEVICES[dev]["uuid"]):
                continue
            groups.setdefault(dev, {}).setdefault(comp, {}).setdefault(grp, []).append(el)
        body = ""
        for dev, comps in groups.items():
            body += f'<DeviceStream name="{dev}" uuid="{DEVICES[dev]["uuid"]}">'
            for comp, grps in comps.items():
                last = comp.split("/")[-1] if comp else "Device"
                ctype, _, cname = last.partition("[")
                body += f'<ComponentStream component="{ctype}" componentId="{DEVICES[dev]["id"]}_{comp or "dev"}"' + (f' name="{cname.rstrip("]")}"' if cname else "") + ">"
                for g in ("Samples", "Events", "Condition"):
                    if g in grps:
                        body += f"<{g}>{''.join(grps[g])}</{g}>"
                body += "</ComponentStream>"
            body += "</DeviceStream>"
        extra = f' nextSequence="{nxt if nxt is not None else self.seq}" firstSequence="{self.first}" lastSequence="{self.seq - 1}"'
        return f'<?xml version="1.0" encoding="UTF-8"?><MTConnectStreams {self._ns("Streams")}>{self._header(extra)}<Streams>{body}</Streams></MTConnectStreams>'

    def current(self, device: str | None = None) -> str:
        latest = {}
        for o in self.buffer:
            latest[o[2]] = o
        for k, v in self.machine.values.items():                       # values older than the buffer
            latest.setdefault(k, (self.first, time.time(), k, v))
        return self.streams(sorted(latest.values()), device)

    def sample(self, frm: int | None, count: int, device: str | None = None) -> tuple[str, int]:
        frm = self.first if frm is None else frm
        if frm < self.first or frm > self.seq:
            return self.error("OUT_OF_RANGE", f"'from' must be between {self.first} and {self.seq}"), 404
        obs = [o for o in self.buffer if o[0] >= frm][:count]
        nxt = obs[-1][0] + 1 if obs else frm
        return self.streams(obs, device, nxt), 200

    # ------------------------------------------------------------ HTTP
    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(self.period)
            ch = self.machine.tick()
            if ch:
                self._add(ch)
                self.changed.set()
                self.changed = asyncio.Event()

    async def _conn(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(r.readline(), 10)
            method, target, _ = line.decode("latin-1").split(" ", 2)
            hdrs = {}
            while (h := await r.readline()) not in (b"\r\n", b"\n", b""):
                k, _, v = h.decode("latin-1").partition(":")
                hdrs[k.strip().lower()] = v.strip()
            if int(hdrs.get("content-length", 0) or 0):
                await r.readexactly(int(hdrs["content-length"]))
            self.requests.append((method, target))
            u = urllib.parse.urlsplit(target)
            q = dict(urllib.parse.parse_qsl(u.query))
            parts = [p for p in u.path.split("/") if p]
            if method != "GET":
                self.writes.append((method, target))
                return await self._send(w, 400, self.error("UNSUPPORTED", "this agent is read-only"))
            device = parts[0] if len(parts) == 2 else None
            req = parts[-1] if parts else "probe"
            if device and device not in DEVICES and device not in {d["uuid"] for d in DEVICES.values()}:
                return await self._send(w, 404, self.error("NO_DEVICE", f"Could not find the device '{device}'"))
            if req == "probe" or (len(parts) == 1 and parts[0] in DEVICES):
                return await self._send(w, 200, self.probe(device or (parts[0] if parts and parts[0] in DEVICES else None)))
            if req == "current":
                return await self._send(w, 200, self.current(device))
            if req == "assets":
                return await self._send(w, 200, f'<?xml version="1.0"?><MTConnectAssets {self._ns("Assets")}>{self._header()}<Assets/></MTConnectAssets>')
            if req != "sample":
                return await self._send(w, 400, self.error("INVALID_REQUEST", f"unknown request {req}"))
            frm = int(q["from"]) if q.get("from") else None
            count = int(q.get("count", 100))
            if "interval" not in q:
                doc, status = self.sample(frm, count, device)
                return await self._send(w, status, doc)
            await self._stream(r, w, frm, count, int(q["interval"]), int(q.get("heartbeat", 10000)), device)
        except (ConnectionError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError):
            pass
        finally:
            w.close()

    async def _send(self, w, status: int, body: str) -> None:
        b = body.encode()
        w.write(f"HTTP/1.1 {status} {'OK' if status == 200 else 'Error'}\r\nContent-Type: text/xml\r\nContent-Length: {len(b)}\r\nConnection: close\r\n\r\n".encode() + b)
        await w.drain()

    async def _stream(self, r, w, frm, count, interval, heartbeat, device) -> None:
        frm = self.first if frm is None else frm
        if frm < self.first or frm > self.seq:
            return await self._send(w, 404, self.error("OUT_OF_RANGE", f"'from' must be between {self.first} and {self.seq}"))
        boundary = _uuid.uuid4().hex
        w.write(f"HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace;boundary={boundary}\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n".encode())
        inst = self.instance
        last_sent = time.monotonic()
        nxt = frm
        while True:
            if self.instance != inst:
                break                                                  # restarted: the client must start again
            if nxt < self.first:
                doc = self.error("OUT_OF_RANGE", "the client fell behind the buffer")
                nxt = self.seq
            else:
                doc, _ = self.sample(nxt, count, device)
                got = [o for o in self.buffer if o[0] >= nxt][:count]
                if not got and time.monotonic() - last_sent < heartbeat / 1000:
                    try:
                        await asyncio.wait_for(self.changed.wait(), max(interval / 1000, 0.01))
                    except asyncio.TimeoutError:
                        pass
                    continue
                if got:
                    nxt = got[-1][0] + 1
            part = f"--{boundary}\r\nContent-type: text/xml\r\nContent-length: {len(doc.encode())}\r\n\r\n{doc}\r\n".encode()
            w.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
            await w.drain()
            last_sent = time.monotonic()
            await asyncio.sleep(interval / 1000)

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "MTConnectAgent":
        self.changed = asyncio.Event()
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"http://{host}:{self.port}/"
        self.ticker = asyncio.create_task(self._tick())
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
        if getattr(self, "ticker", None):
            self.ticker.cancel()


def _loop_running() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


class ShdrAdapter:
    """An SHDR adapter for VMC-3Axis (keys as the data item names)."""

    def __init__(self, period_s: float = 0.25, heartbeat_ms: int = 2000, machine: Machine | None = None):
        self.period, self.heartbeat = period_s, heartbeat_ms
        self.machine = machine or Machine()
        self.received: list[str] = []
        self.clients: list = []
        self.server = None
        self.port = 0

    @staticmethod
    def line(k: str, v: tuple, ts: float) -> str | None:
        if k not in ITEM or ITEM[k][0] != "VMC-3Axis":
            return None
        it = ITEM[k][1]
        stamp = _iso(ts)
        if it[2] == "CONDITION":
            level, code, msg = v
            return f"{stamp}|{k}|{level}|{code}||{'HIGH' if code else ''}|{msg}"
        if it[7] == "TIME_SERIES":
            return f"{stamp}|{k}|{len(v[0])}|10|{' '.join(v[0])}"
        if it[7] == "DATA_SET":
            return f"{stamp}|{k}|" + " ".join(f"{a}={b}" for a, b in v[0].items())
        return f"{stamp}|{k}|{v[0]}"

    async def _conn(self, r, w) -> None:
        self.clients.append(w)
        try:
            now = time.time()
            snap = self.machine.snapshot()
            self.machine.values = dict(snap)
            for k, v in snap.items():
                ln = self.line(k, v, now)
                if ln:
                    w.write((ln + "\n").encode())
            w.write(b"* shdrVersion: 2\n* adapterVersion: opcare-sim 1.0\n")
            await w.drain()
            while True:
                line = await r.readline()
                if not line:
                    break
                text = line.decode().strip()
                self.received.append(text)
                if text == "* PING":
                    w.write(f"* PONG {self.heartbeat}\n".encode())
                    await w.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            if w in self.clients:
                self.clients.remove(w)
            w.close()

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(self.period)
            ch = self.machine.tick()
            now = time.time()
            lines = [ln for k, v in ch if (ln := self.line(k, v, now))]
            # several values on one line, as adapters do
            simple = [ln for ln in lines if ln.count("|") == 2]
            others = [ln for ln in lines if ln.count("|") != 2]
            out = []
            if simple:
                out.append(f"{_iso(now)}|" + "|".join(ln.split("|", 1)[1] for ln in simple))
            out += others
            for w in list(self.clients):
                try:
                    w.write(("\n".join(out) + "\n").encode())
                    await w.drain()
                except (ConnectionError, OSError):
                    pass

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "ShdrAdapter":
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.ticker = asyncio.create_task(self._tick())
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
        for w in self.clients:
            w.close()
        if getattr(self, "ticker", None):
            self.ticker.cancel()


if __name__ == "__main__":
    async def _main():
        a = await MTConnectAgent().start("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 5000)
        s = await ShdrAdapter().start("0.0.0.0", int(sys.argv[2]) if len(sys.argv) > 2 else 7878)
        print(f"MTConnect agent on :{a.port}, SHDR adapter on :{s.port}")
        await asyncio.Event().wait()
    asyncio.run(_main())
