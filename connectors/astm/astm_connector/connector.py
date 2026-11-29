"""ASTM E1394 / CLSI LIS2-A2 laboratory analyzer receiver (spec OSS-DAQ-CON-001 section 15.15): results from
chemistry, immunoassay, haematology, coagulation, blood-gas and urine analyzers (Roche cobas, Sysmex XN,
Abbott Architect / Alinity, Beckman AU / DxI, Siemens Atellica, Mindray BS / BC, radiometer ABL …) over TCP
(the analyzer connects to us, or we connect to it or to a terminal server) or a serial line (RS-232).

The connector is a receiver only: it acknowledges frames (ACK, or NAK for a damaged frame), never bids for the
line, never answers host queries and never sends orders. Patient identity is pseudonymized at the edge (14a).

Each result is a record: every one is published with its own completion time, also when it repeats the last
value (spec 7.2 rule 6). Tags name an analyzer and a test, never a patient or a specimen.
"""
from __future__ import annotations

import asyncio
import ipaddress
import random
import threading
import time
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.privacy import Privacy
from opcare_connector_sdk.tcp import Senders, TcpListener

from . import protocol as astm

GOOD_STATUS = {"", "F", "C", "R", "V", "M"}        # final, correction, previously transmitted, verified, MIC
UNCERTAIN_STATUS = {"P", "S", "I", "Q"}            # preliminary, partial, in instrument (pending), QC result
BAD_STATUS = {"X", "N", "D"}                       # cannot be done, not ordered, deleted


def zone(name: str | None):
    if name in (None, "", "UTC", "Etc/UTC"):
        return timezone.utc
    return ZoneInfo(name)


class SerialStream:
    """A serial line as async read / write: pyserial (BSD) in a worker thread."""

    def __init__(self, cfg: dict):
        try:
            import serial
        except ImportError:
            raise ConnectorError("INTERNAL", "pyserial is not installed here (the connector image has it)") from None
        try:
            self.port = serial.Serial(cfg["device"], baudrate=cfg.get("baud", 9600), bytesize=cfg.get("data_bits", 8),
                                      parity=cfg.get("parity", "N"), stopbits=cfg.get("stop_bits", 1), timeout=0.2)
        except (serial.SerialException, OSError, ValueError) as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot open {cfg['device']}: {exc}") from None
        self.lock = threading.Lock()

    async def read(self, n: int) -> bytes:
        while True:
            data = await asyncio.to_thread(self._read, n)
            if data is None:
                return b""
            if data:
                return data

    def _read(self, n):
        try:
            return self.port.read(n)
        except OSError:
            return None

    async def write(self, data: bytes) -> None:
        await asyncio.to_thread(self.port.write, data)

    def close(self) -> None:
        try:
            self.port.close()
        except OSError:
            pass


class AstmConnector(Connector):
    type = "astm"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.watch: asyncio.Task | None = None
        self.listener: TcpListener | None = None
        self.privacy = Privacy("drop")
        self.default_device = "analyzer"
        self.state: dict[str, str] = {}
        self.last_msg: dict[str, float] = {}
        self.seen: dict[tuple, dict] = {}                 # (sender, instrument, test) -> last result
        self.latest: dict[str, tuple] = {}
        self.by_test: dict[str, list] = {}
        self.stats = {"messages": 0, "results": 0, "queries_unanswered": 0, "connections": 0, "frames": 0, "nak": 0,
                      "rejected": 0}
        self.guard = ReadOnlyGuard("astm", ALLOW["astm"], on_block=self._blocked)

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        conn = config["connection"]
        ids = [s["id"] for s in conn.get("senders", [])] if conn.get("transport", "tcp_listen") == "tcp_listen" else ["analyzer"]
        self.default_device = ids[0] if ids else "analyzer"
        return ids

    def device_of(self, address: dict) -> str:
        return address.get("sender") or self.default_device

    async def validate(self, config: dict) -> list[str]:
        errs = []
        conn = config["connection"]
        try:
            zone(conn.get("time_zone"))
        except (ZoneInfoNotFoundError, ValueError):
            errs.append(f"connection/time_zone: '{conn.get('time_zone')}' is not an IANA time zone")
        listen = conn.get("transport", "tcp_listen") == "tcp_listen"
        ids = set()
        for s in conn.get("senders", []) if listen else []:
            try:
                ipaddress.ip_network(s["host"], strict=False)
            except ValueError:
                errs.append(f"connection/senders/{s['id']}: '{s['host']}' is not an address or network")
            if s["id"] in ids:
                errs.append(f"connection/senders: the id '{s['id']}' is used twice")
            ids.add(s["id"])
        for p in config["points"]:
            a = p["address"]
            if a.get("sender") and listen and a["sender"] not in ids:
                errs.append(f"{p['tag_id']}: unknown sender '{a['sender']}'")
            if a.get("field") in ("abnormal_flag", "status", "units") and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: field {a['field']} is text: use data_type string")
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked ASTM {request}", attrs={"request": request})

    def _index(self) -> None:
        self.by_test = {}
        for p in self.table.points.values():
            self.by_test.setdefault(p.address["test"].strip().lower(), []).append(p)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.devices(config)
        self.privacy = Privacy.from_config(config["connection"].get("privacy"), self.secret,
                                           self.state_file(f"astm-privacy-{config.get('source_id', 'source')}.key"))
        self._index()
        self.task = asyncio.create_task(self._run())
        self.watch = asyncio.create_task(self._watch_silence())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        self._index()
        return True

    async def stop(self) -> None:
        for t in (self.task, self.watch):
            if t:
                t.cancel()
        await asyncio.gather(*(t for t in (self.task, self.watch) if t), return_exceptions=True)
        self.task = self.watch = None
        if self.listener:
            await self.listener.close()
            self.listener = None

    def _set_state(self, device: str, state: str, exc: ConnectorError | None = None) -> None:
        if self.state.get(device) != state:
            self.state[device] = state
            self.sink.device_state(device, state, exc)

    async def _run(self) -> None:
        conn = self.config["connection"]
        transport = conn.get("transport", "tcp_listen")
        delay = 2.0
        while True:
            try:
                if transport == "tcp_listen":
                    self.guard.check("LISTEN")
                    lst = TcpListener(conn.get("bind_host", "0.0.0.0"), conn["bind_port"], Senders(conn["senders"]), self._serve_tcp)
                    await lst.open_port()
                    self.listener = lst
                    await asyncio.Event().wait()
                elif transport == "tcp_connect":
                    self.guard.check("CONNECT")
                    try:
                        reader, writer = await asyncio.wait_for(asyncio.open_connection(conn["host"], conn["port"]), 10)
                    except (asyncio.TimeoutError, TimeoutError):
                        raise ConnectorError("CONN_TIMEOUT", f"no answer from {conn['host']}:{conn['port']}") from None
                    except OSError as exc:
                        raise ConnectorError("CONN_REFUSED", f"{conn['host']}:{conn['port']}: {exc.strerror or exc}") from None
                    self._set_state("analyzer", "connected")
                    delay = 2.0
                    await self._serve_tcp(reader, writer, "analyzer")
                    raise ConnectorError("CONN_CLOSED", f"{conn['host']}:{conn['port']} closed the connection")
                else:
                    self.guard.check("OPEN_SERIAL")
                    s = await asyncio.to_thread(SerialStream, conn["serial"])
                    self._set_state("analyzer", "connected")
                    delay = 2.0
                    try:
                        await self._session(s.read, s.write, "analyzer")
                    finally:
                        s.close()
                    raise ConnectorError("CONN_CLOSED", f"serial line {conn['serial']['device']} closed")
            except ConnectorError as exc:
                for d in self.devices(self.config):
                    self._set_state(d, "unreachable", exc)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60)

    async def _watch_silence(self) -> None:
        while True:
            await asyncio.sleep(1)
            limit = self.config["connection"].get("silence_timeout_s", 0)
            if not limit:
                continue
            now = time.monotonic()
            for d, t in list(self.last_msg.items()):
                if now - t > limit:
                    del self.last_msg[d]
                    self._set_state(d, "unreachable", ConnectorError("TIMEOUT", f"no ASTM message for {limit} s"))

    async def _serve_tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, sender: str) -> None:
        async def write(data: bytes):
            writer.write(data)
            await writer.drain()
        if sender != "analyzer":
            self._set_state(sender, "connected")
        await self._session(reader.read, write, sender)

    async def _session(self, read, write, sender: str) -> None:
        self.stats["connections"] += 1
        enc = self.config["connection"].get("encoding", "latin-1")

        async def send(b: bytes):
            self.guard.check("ACK" if b == astm.ACK else "NAK")
            await write(b)

        def on_message(data: bytes):
            self.on_message(data.decode(enc, errors="replace"), sender)
        if self.config["connection"].get("framing", "e1381") == "e1381":
            await astm.Link(read, send, on_message, self.stats).run()
            return
        buf = b""                                             # framing "none": records end with CR, a message with L
        while True:
            chunk = await read(4096)
            if not chunk:
                return
            buf += chunk
            while b"\rL|" in buf or buf.startswith(b"L|"):
                i = buf.find(b"\rL|")
                j = buf.find(b"\r", i + 1 if i >= 0 else 0)
                if j < 0:
                    break
                on_message(buf[:j])
                buf = buf[j + 1:].lstrip(b"\r\n")

    # ---------------------------------------------------------------- messages
    def on_message(self, text: str, sender: str) -> None:
        try:
            msg = astm.parse(text)
        except astm.AstmError as exc:
            self.stats["rejected"] += 1
            self.sink.event("device.error", "medium", f"Unreadable ASTM message from {sender}: {exc}", device=sender)
            return
        self.stats["messages"] += 1
        self.last_msg[sender] = time.monotonic()
        self._set_state(sender, "connected")
        self.sink.device_ok(sender)
        tz = zone(self.config["connection"].get("time_zone"))
        h = msg.header()
        instrument = h.comp(5, 1) if h else ""
        msg_ts = astm.parse_ts(h.comp(14), tz) if h else None
        patient, order_ts = None, None
        for r in msg.records:
            if r.type == "P":
                patient = self.privacy.patient_id(r.comp(3) or r.comp(4) or r.comp(5))
            elif r.type == "O":
                order_ts = astm.parse_ts(r.comp(8), tz)
            elif r.type == "Q":
                self.stats["queries_unanswered"] += 1                 # host queries are never answered (read-only)
            elif r.type == "R":
                self._result(r, sender, instrument, tz, order_ts or msg_ts, patient)

    def _result(self, r: astm.Record, sender: str, instrument: str, tz, default_ts, patient) -> None:
        tid = r.components(3)
        test = next((c for c in tid[3:] if c), "") or next((c for c in tid if c), "")
        if not test:
            return
        raw = r.comp(4)
        units, flag, status = r.comp(5), r.comp(7), r.comp(9).upper()
        ts = astm.parse_ts(r.comp(13), tz) or astm.parse_ts(r.comp(12), tz) or default_ts or now_iso()
        self.stats["results"] += 1
        key = (sender, instrument, test)
        e = self.seen.get(key) or {"count": 0}
        e.update(count=e["count"] + 1, sample=raw, units=units, flag=flag, status=status, ts=ts, full_id=r.raw(3),
                 patient=patient)
        self.seen[key] = e
        for p in self.by_test.get(test.lower(), []) + ([] if r.raw(3).lower() == test.lower() else self.by_test.get(r.raw(3).lower(), [])):
            a = p.address
            if a.get("sender") and a["sender"] != sender or a.get("instrument") and a["instrument"].lower() != instrument.lower():
                continue
            v, q, flags = self._point_value(p, raw, units, flag, status)
            self.latest[p.tag_id] = (v, q, flags, ts)
            self.sink.value(p.tag_id, v, q, ts=ts, flags=flags, record=True)

    @staticmethod
    def _point_value(p, raw: str, units: str, flag: str, status: str):
        field = p.address.get("field", "value")
        if field == "abnormal_flag":
            return flag, Q.GOOD, []
        if field == "status":
            return status, Q.GOOD, []
        if field == "units":
            return units, Q.GOOD, []
        flags = [f"ABN:{flag}"[:32]] if flag and flag != "N" else []
        if status in BAD_STATUS:
            return None, Q.BAD, flags + [f"STATUS:{status}"]
        q = Q.UNCERTAIN if status in UNCERTAIN_STATUS else Q.GOOD
        if q != Q.GOOD:
            flags.append(f"STATUS:{status}")
        if raw == "":
            return None, Q.BAD, flags + ["NULL"]
        if p.data_type in ("float", "int", "double"):
            s = raw.strip()
            if s[:1] in "<>":                                       # "<0.5": below the measuring range
                flags.append("LT" if s[0] == "<" else "GT")
                s = s[1:].strip()
            try:
                n = float(s.replace(",", "."))
            except ValueError:
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
            return (int(n) if p.data_type == "int" and n.is_integer() else n), q, flags
        if p.data_type == "bool":
            s = raw.strip().lower()
            if s in ("pos", "positive", "+", "1", "true", "reactive", "detected"):
                return True, q, flags
            if s in ("neg", "negative", "-", "0", "false", "non-reactive", "not detected"):
                return False, q, flags
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
        return raw, q, flags

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        conn = config["connection"]
        t0 = time.monotonic()
        transport = conn.get("transport", "tcp_listen")
        lat = lambda: round((time.monotonic() - t0) * 1000, 1)  # noqa: E731
        if transport == "tcp_listen":
            running = self.listener is not None and self.config.get("connection", {}).get("bind_port") == conn["bind_port"]
            if not running:
                lst = TcpListener(conn.get("bind_host", "0.0.0.0"), conn["bind_port"], Senders(conn["senders"]), self._refuse)
                try:
                    await lst.open_port()
                except ConnectorError as exc:
                    return {"devices": [{"id": s["id"], "ok": False, "latency_ms": lat(), "error": exc.as_dict()} for s in conn["senders"]]}
                finally:
                    await lst.close()
            return {"devices": [{"id": s["id"], "ok": True, "latency_ms": lat(),
                                 "info": {"listening": f"tcp {conn.get('bind_host', '0.0.0.0')}:{conn['bind_port']}", "sender": s["host"],
                                          "messages": self.stats["messages"] if running else 0,
                                          "results": self.stats["results"] if running else 0}} for s in conn["senders"]]}
        if transport == "tcp_connect":
            try:
                r, w = await asyncio.wait_for(asyncio.open_connection(conn["host"], conn["port"]), 5)
                w.close()
                return {"devices": [{"id": "analyzer", "ok": True, "latency_ms": lat(), "info": {"connected": f"{conn['host']}:{conn['port']}"}}]}
            except (asyncio.TimeoutError, TimeoutError):
                err = ConnectorError("CONN_TIMEOUT", f"no answer from {conn['host']}:{conn['port']}")
            except OSError as exc:
                err = ConnectorError("CONN_REFUSED", f"{conn['host']}:{conn['port']}: {exc.strerror or exc}")
            return {"devices": [{"id": "analyzer", "ok": False, "latency_ms": lat(), "error": err.as_dict()}]}
        if self.task and self.config.get("connection", {}).get("serial") == conn.get("serial"):
            return {"devices": [{"id": "analyzer", "ok": self.state.get("analyzer") == "connected", "latency_ms": lat(),
                                 "info": {"serial": conn["serial"]["device"], "messages": self.stats["messages"]}}]}
        try:
            s = await asyncio.to_thread(SerialStream, conn["serial"])
            s.close()
            return {"devices": [{"id": "analyzer", "ok": True, "latency_ms": lat(), "info": {"serial": conn["serial"]["device"]}}]}
        except ConnectorError as exc:
            return {"devices": [{"id": "analyzer", "ok": False, "latency_ms": lat(), "error": exc.as_dict()}]}

    @staticmethod
    async def _refuse(reader, writer, sender):
        writer.close()

    async def browse(self, args: dict) -> dict:
        """'' -> one folder per analyzer; an analyzer -> its tests with the last result, units and flags."""
        if not self.task:
            raise ConnectorError("OP_UNSUPPORTED", "save and start the source first: browse lists what the analyzers send to it")
        t_end = time.monotonic() + min(int(args.get("listen_s", 10)), 60)
        while not self.seen and time.monotonic() < t_end:
            await asyncio.sleep(0.2)
        path = str(args.get("path") or "")
        groups: dict[str, list] = {}
        for (sender, instrument, test), e in self.seen.items():
            groups.setdefault(f"{sender}/{instrument}", []).append((sender, instrument, test, e))
        if not path:
            return {"items": [{"path": g, "name": g.split("/", 1)[1] or g.split("/")[0], "kind": "folder", "has_children": True,
                               "info": {"sender": g.split("/")[0], "tests": len(v)}} for g, v in sorted(groups.items())]}
        items = []
        for sender, instrument, test, e in groups.get(path, []):
            try:
                float(e["sample"].lstrip("<>").replace(",", "."))
                dt = "float"
            except ValueError:
                dt = "string"
            items.append({"path": f"{path}/{test}", "name": test, "kind": "variable", "has_children": False,
                          "address": {"test": test, "sender": sender, **({"instrument": instrument} if instrument else {})},
                          "data_type": dt, "info": {"sample": e["sample"][:60], "units": e["units"], "flag": e["flag"],
                                                    "status": e["status"], "ts": e["ts"], "count": e["count"], "test_id": e["full_id"],
                                                    **({"patient": e["patient"]} if e.get("patient") else {})}})
        return {"items": sorted(items, key=lambda x: x["name"])}

    async def read_now(self, args: dict) -> dict:
        out = []
        for t in args.get("tag_ids") or []:
            if not self.table or t not in self.table.points:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            v, q, _, ts = self.latest.get(t, (None, Q.UNCERTAIN, [], None))
            out.append({"t": t, "v": v, "q": q, "ts": ts or now_iso()})
        for a in args.get("addresses") or []:
            addr = a["address"]
            e = next((e for (s, ins, test), e in reversed(self.seen.items()) if test.lower() == str(addr.get("test", "")).lower()
                      and (not addr.get("instrument") or ins.lower() == addr["instrument"].lower())), None)
            out.append({"address": addr, "v": e["sample"] if e else None, "q": Q.GOOD if e else Q.UNCERTAIN, "ts": (e or {}).get("ts") or now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "listening": bool(self.listener), "senders": dict(self.state), "tests_seen": len(self.seen),
                "refused_unknown_peers": self.listener.refused_unknown if self.listener else 0, "privacy": self.privacy.mode}
