"""HL7 v2 over MLLP receiver (spec OSS-DAQ-CON-001 section 15.14): vital signs and device data from patient
monitor gateways (Philips IntelliBridge, GE CARESCAPE Gateway, Mindray eGateway, Dräger Infinity Gateway),
ventilators, infusion pumps and anaesthesia machines through their HL7 interfaces, and results from LIS / HIS
feeds — ORU^R01 observations (IHE PCD-01 DEC) and ORU^R40 alarms (IHE PCD-04 ACM).

The connector listens for gateways that push to it (mode "listen", the usual set-up) or connects to a gateway that
pushes over the connection it accepts (mode "connect"). It answers each message with the HL7 acknowledgement and
sends nothing else: no queries, no orders, no updates. Patient identity is pseudonymized at the edge (section 14a).

Tags name a bed or a device and a parameter code, never a patient.
"""
from __future__ import annotations

import asyncio
import ipaddress
import random
import time
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.privacy import Privacy
from opcare_connector_sdk.tcp import Senders, TcpListener, client_tls, server_tls

from . import message as hl7
from .mllp import MllpError, read_frame, write_frame

GOOD_STATUS = {"", "F", "C", "R", "U", "A"}           # final, corrected, device data not verified (IHE PCD), changed to final
UNCERTAIN_STATUS = {"P", "S", "I", "O"}                # preliminary, partial, pending, order detail
NUMERIC = {"NM", "SN", "NA", "NR"}
CODED = {"CWE", "CE", "CNE", "CF"}
PRIORITY = {"PH": "high", "PM": "medium", "PL": "low", "PN": "info"}


def zone(name: str | None):
    if name in (None, "", "UTC", "Etc/UTC"):
        return timezone.utc
    return ZoneInfo(name)


def location_of(pv1: hl7.Segment | None) -> str:
    """PV1-3 assigned patient location as point of care ^ room ^ bed (facility and the rest left out), trailing
    empties removed: "ICU^^Bed 12"."""
    if pv1 is None:
        return ""
    return "^".join(pv1.components(3)[:3]).rstrip("^")


def obx_value(obx: hl7.Segment) -> object:
    vt, raw = obx.comp(2), obx.reps(5)
    if not raw or raw == [""]:
        return None
    first = raw[0]
    comps = [hl7.unescape(c, obx.d) for c in first.split(obx.d.component)]
    if vt == "SN":                                   # comparator ^ num1 ^ separator ^ num2
        try:
            return float(comps[1]) if len(comps) > 1 and comps[1] else None
        except ValueError:
            return None
    if vt in NUMERIC:
        try:
            return float(comps[0])
        except ValueError:
            return None
    if vt in CODED:
        return comps[1] if len(comps) > 1 and comps[1] else comps[0]
    if vt in ("DTM", "TS"):
        return hl7.parse_ts(comps[0]) or comps[0]
    return obx.text(5)


class Hl7Connector(Connector):
    type = "hl7"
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
        self.default_device = "gateway"
        self.state: dict[str, str] = {}
        self.last_msg: dict[str, float] = {}
        self.seen: dict[tuple, dict] = {}                 # browse: (sender, location, device, code, sub_id, is_alarm) -> info
        self.latest: dict[str, tuple] = {}                # tag -> (value, quality, flags, ts) for read_now
        self.by_code: dict[str, list] = {}
        self.stats = {"messages": 0, "observations": 0, "alarms": 0, "acks": 0, "rejected": 0, "ignored_types": {},
                      "connections": 0}
        self.guard = ReadOnlyGuard("hl7", ALLOW["hl7"], on_block=self._blocked)
        self._enc = "utf-8"

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        conn = config["connection"]
        ids = [s["id"] for s in conn.get("senders", [])] if conn.get("mode", "listen") == "listen" else ["gateway"]
        self.default_device = ids[0] if ids else "gateway"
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
        listen = conn.get("mode", "listen") == "listen"
        ids = set()
        for s in conn.get("senders", []) if listen else []:
            try:
                ipaddress.ip_network(s["host"], strict=False)
            except ValueError:
                errs.append(f"connection/senders/{s['id']}: '{s['host']}' is not an address or network")
            if s["id"] in ids:
                errs.append(f"connection/senders: the id '{s['id']}' is used twice")
            ids.add(s["id"])
        if listen and (conn.get("tls") or {}).get("enabled") and not conn["tls"].get("client_cert_ref"):
            errs.append("connection/tls: a listener needs the node certificate (client_cert_ref and client_key_ref)")
        for p in config["points"]:
            a = p["address"]
            if a.get("sender") and listen and a["sender"] not in ids:
                errs.append(f"{p['tag_id']}: unknown sender '{a['sender']}'")
            if a.get("field") in ("abnormal_flags", "status") and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: field {a['field']} is text: use data_type string")
            if a.get("field") == "alarm" and p["data_type"] not in ("bool", "string"):
                errs.append(f"{p['tag_id']}: field alarm is active / not active: use data_type bool (or string for the text)")
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked HL7 {request}", attrs={"request": request})

    def _index(self) -> None:
        self.by_code = {}
        for p in self.table.points.values():
            self.by_code.setdefault(p.address["code"].strip().lower(), []).append(p)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.devices(config)
        self.privacy = Privacy.from_config(config["connection"].get("privacy"), self.secret,
                                           self.state_file(f"hl7-privacy-{config.get('source_id', 'source')}.key"))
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
        if conn.get("mode", "listen") == "listen":
            delay = 2.0
            while True:
                try:
                    self.guard.check("LISTEN")
                    lst = TcpListener(conn.get("bind_host", "0.0.0.0"), conn["bind_port"], Senders(conn["senders"]),
                                      self._serve, server_tls(conn.get("tls"), self.secret_path))
                    await lst.open_port()
                    self.listener = lst
                    for d in self.devices(self.config):
                        self.state.setdefault(d, "connecting")
                    await asyncio.Event().wait()                 # serve until stopped
                except ConnectorError as exc:
                    for d in self.devices(self.config):
                        self._set_state(d, "unreachable", exc)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60)
        delay = 2.0
        while True:                                              # connect mode: the gateway pushes over our connection
            try:
                self.guard.check("CONNECT")
                try:
                    reader, writer = await asyncio.wait_for(asyncio.open_connection(
                        conn["host"], conn["port"], ssl=client_tls(conn.get("tls"), self.secret, self.secret_path)),
                        self._timeout())
                except (asyncio.TimeoutError, TimeoutError):
                    raise ConnectorError("CONN_TIMEOUT", f"no answer from {conn['host']}:{conn['port']}") from None
                except OSError as exc:
                    raise ConnectorError("CONN_REFUSED", f"{conn['host']}:{conn['port']}: {exc.strerror or exc}") from None
                self._set_state("gateway", "connected")
                delay = 2.0
                await self._serve(reader, writer, "gateway")
                raise ConnectorError("CONN_CLOSED", f"{conn['host']}:{conn['port']} closed the connection")
            except ConnectorError as exc:
                self._set_state("gateway", "unreachable", exc)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60)

    def _timeout(self) -> float:
        return (self.config.get("acquisition") or {}).get("request_timeout_ms", 5000) / 1000

    async def _watch_silence(self) -> None:
        """A sender that has sent nothing for silence_timeout_s is unreachable (its points become 24)."""
        while True:
            await asyncio.sleep(1)
            limit = self.config["connection"].get("silence_timeout_s", 300)
            if not limit:
                continue
            now = time.monotonic()
            for d, t in list(self.last_msg.items()):
                if now - t > limit:
                    del self.last_msg[d]
                    self._set_state(d, "unreachable", ConnectorError("TIMEOUT", f"no HL7 message for {limit} s"))

    # ---------------------------------------------------------------- one connection
    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, sender: str) -> None:
        conn = self.config["connection"]
        self.stats["connections"] += 1
        max_bytes = conn.get("max_message_kb", 1024) * 1024
        while True:
            try:
                frame = await read_frame(reader, max_bytes)
            except MllpError as exc:
                self.stats["rejected"] += 1
                self.sink.event("device.error", "medium", f"HL7 framing error from {sender}: {exc}", device=sender)
                return
            if frame is None:
                return
            ack = self.on_message(frame, sender)
            if ack and conn.get("ack", "original") == "original":
                self.guard.check("ACK")
                await write_frame(writer, ack.encode(self._enc))
                self.stats["acks"] += 1

    # ---------------------------------------------------------------- messages
    def on_message(self, data: bytes, sender: str) -> str | None:
        """Handle one message; returns the acknowledgement to send (None when the message has no usable MSH)."""
        text, self._enc = hl7.decode(data, self.config["connection"].get("encoding", "utf-8"))
        try:
            msg = hl7.parse(text, self._enc)
        except hl7.Hl7Error as exc:
            self.stats["rejected"] += 1
            self.sink.event("device.error", "medium", f"Unreadable HL7 message from {sender}: {exc}", device=sender)
            return None
        self.stats["messages"] += 1
        self.last_msg[sender] = time.monotonic()
        self._set_state(sender, "connected")
        self.sink.device_ok(sender)
        mtype, trigger = msg.type
        try:
            if mtype == "ORU" and trigger == "R40":
                self._alarm(msg, sender)
            elif mtype == "ORU":
                self._observations(msg, sender)
            else:
                key = f"{mtype}^{trigger}"
                self.stats["ignored_types"][key] = self.stats["ignored_types"].get(key, 0) + 1
        except Exception as exc:                                  # noqa: BLE001 - never lose the connection over content
            self.sink.event("device.error", "medium", f"HL7 {mtype}^{trigger} from {sender} not processed: {exc}",
                            device=sender)
            return hl7.build_ack(msg, "AE", "message could not be processed")
        return hl7.build_ack(msg, "AA")

    def _context(self, msg: hl7.Message):
        """Per OBX: (OBX, location, OBR) in message order, PV1 / OBR of the group the OBX belongs to."""
        pv1 = obr = None
        for seg in msg.segments:
            if seg.name == "PV1":
                pv1 = seg
            elif seg.name == "OBR":
                obr = seg
            elif seg.name == "OBX":
                yield seg, location_of(pv1), obr

    def _matches(self, p, sender, location, device, sub_id) -> bool:
        a = p.address
        return ((not a.get("sender") or a["sender"] == sender)
                and (not a.get("location") or a["location"].strip().lower() == location.lower())
                and (not a.get("device") or a["device"].strip().lower() == device.lower())
                and (not a.get("sub_id") or a["sub_id"].strip() == sub_id))

    def _candidates(self, code: list[str]) -> list:
        keys = {code[0].lower()} if code else set()
        if len(code) > 1 and code[1]:
            keys.add(code[1].lower())
        if code:
            keys.add("^".join(code[:3]).lower())
        out = []
        for k in keys:
            out += self.by_code.get(k, [])
        return list({id(p): p for p in out}.values())

    def _observations(self, msg: hl7.Message, sender: str) -> None:
        tz = zone(self.config["connection"].get("time_zone"))
        pid = msg.first("PID")
        patient = self.privacy.patient_id(pid.comp(3, 1)) if pid else None
        msh_ts = hl7.parse_ts(msg.msh.comp(7), tz)
        default_dev = msg.msh.comp(3, 1)
        for obx, location, obr in self._context(msg):
            code = obx.components(3)
            if not code or not code[0] and not (len(code) > 1 and code[1]):
                continue
            device = obx.comp(18, 1) or default_dev
            sub_id = obx.raw(4)
            status = obx.comp(11).upper()
            value = obx_value(obx)
            ts = hl7.parse_ts(obx.comp(14), tz) or (hl7.parse_ts(obr.comp(7), tz) if obr else None) or msh_ts
            abnormal = [x for x in obx.reps(8) if x]
            self.stats["observations"] += 1
            self._remember(sender, location, device, code, sub_id, obx.comp(6, 1) or obx.comp(6, 2), value, obx.comp(2),
                           ts, patient)
            for p in self._candidates(code):
                if p.address.get("field") == "alarm" or not self._matches(p, sender, location, device, sub_id):
                    continue
                v, q, flags = self._point_value(p, value, status, abnormal)
                self.latest[p.tag_id] = (v, q, flags, ts)
                self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)

    def _point_value(self, p, value, status: str, abnormal: list[str]):
        field = p.address.get("field", "value")
        flags = [f"ABN:{x}"[:32] for x in abnormal[:4]]
        if field == "abnormal_flags":
            return ",".join(abnormal), Q.GOOD, []
        if field == "status":
            return status, Q.GOOD, []
        if status in GOOD_STATUS:
            q = Q.GOOD
        elif status in UNCERTAIN_STATUS:
            q = Q.UNCERTAIN
        else:
            return None, Q.BAD, flags + [f"STATUS:{status}"[:32]]
        if not q == Q.GOOD:
            flags.append(f"STATUS:{status}"[:32])
        if value is None or value == "":
            return None, Q.BAD, flags + ["NULL"]
        if p.data_type == "bool":
            s = str(value).strip().lower()
            if s in ("1", "1.0", "true", "on", "yes", "y", "present", "active"):
                return True, q, flags
            if s in ("0", "0.0", "false", "off", "no", "n", "absent", "inactive"):
                return False, q, flags
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
        if p.data_type in ("float", "int", "double"):
            try:
                n = float(value)
            except (TypeError, ValueError):
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
            return (int(n) if p.data_type == "int" and n.is_integer() else n), q, flags
        return str(value), q, flags

    def _alarm(self, msg: hl7.Message, sender: str) -> None:
        """IHE PCD-04: the first OBX names the alarm condition; MDC_ATTR_EVENT_PHASE / ALARM_STATE OBX follow."""
        tz = zone(self.config["connection"].get("time_zone"))
        pid = msg.first("PID")
        obxs = list(self._context(msg))
        if not obxs:
            return
        cond, location, obr = next(((o, loc, b) for o, loc, b in obxs if "ATTR" not in o.comp(3, 2).upper()), obxs[0])
        code = cond.components(3)
        text = str(obx_value(cond) or (code[1] if len(code) > 1 else code[0]))
        attrs = {o.comp(3, 2).upper(): str(obx_value(o) or "") for o, _, _ in obxs}
        phase = (attrs.get("MDC_ATTR_EVENT_PHASE") or "").lower()
        state = (attrs.get("MDC_ATTR_ALARM_STATE") or "").lower()
        flags = [x for x in cond.reps(8) if x]
        priority = next((PRIORITY[f] for f in flags if f in PRIORITY), "medium")
        ts = hl7.parse_ts(cond.comp(14), tz) or (hl7.parse_ts(obr.comp(7), tz) if obr else None) or \
            hl7.parse_ts(msg.msh.comp(7), tz)
        device = cond.comp(18, 1) or msg.msh.comp(3, 1)
        ended = phase in ("end", "stop", "deescalate") or state in ("inactive", "off")
        self.stats["alarms"] += 1
        ev = {"location": location, "device": device, "code": "^".join(code[:3]), "text": text[:200], "priority": "".join(
            f for f in flags if f in PRIORITY), "phase": phase or ("end" if ended else "start"), "alarm_state": state,
              **self.privacy.patient_attrs(pid.comp(3, 1) if pid else None, pid.text(5) if pid else None)}
        self.sink.event("medical.alarm", "info" if ended else priority,
                        f"{'Alarm ended' if ended else 'Alarm'}: {text[:120]}{f' at {location}' if location else ''}",
                        device=sender, attrs={k: v for k, v in ev.items() if v})
        self._remember(sender, location, device, code, cond.raw(4), "", text, "alarm", ts,
                       self.privacy.patient_id(pid.comp(3, 1)) if pid else None)
        for p in self._candidates(code):
            if p.address.get("field") == "alarm" and self._matches(p, sender, location, device, ""):
                v = (not ended) if p.data_type == "bool" else (text if not ended else "")
                self.latest[p.tag_id] = (v, Q.GOOD, [], ts)
                self.sink.value(p.tag_id, v, Q.GOOD, ts=ts)

    def _remember(self, sender, location, device, code, sub_id, unit, value, vtype, ts, patient) -> None:
        key = (sender, location, device, code[0] if code else "", sub_id, vtype == "alarm")   # a value and its alarm share a code
        e = self.seen.get(key) or {"count": 0}
        e.update(count=e["count"] + 1, text=code[1] if len(code) > 1 else "", system=code[2] if len(code) > 2 else "",
                 unit=unit, sample=value, type=vtype, ts=ts, patient=patient)
        self.seen[key] = e
        if len(self.seen) > 5000:
            self.seen.pop(next(iter(self.seen)))

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        conn = config["connection"]
        t0 = time.monotonic()
        out = []
        if conn.get("mode", "listen") == "listen":
            running = self.listener is not None and self.config.get("connection", {}).get("bind_port") == conn["bind_port"]
            if not running:
                lst = TcpListener(conn.get("bind_host", "0.0.0.0"), conn["bind_port"], Senders(conn["senders"]), self._refuse)
                try:
                    await lst.open_port()
                    bound = True
                except ConnectorError as exc:
                    return {"devices": [{"id": s["id"], "ok": False, "latency_ms": 0, "error": exc.as_dict()} for s in conn["senders"]]}
                finally:
                    await lst.close()
            for s in conn["senders"]:
                last = self.last_msg.get(s["id"]) if running else None
                info = {"listening": f"tcp {conn.get('bind_host', '0.0.0.0')}:{conn['bind_port']}", "sender": s["host"],
                        "last_message_s_ago": round(time.monotonic() - last, 1) if last else None,
                        "messages": self.stats["messages"] if running else 0}
                out.append({"id": s["id"], "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info})
            return {"devices": out}
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection(conn["host"], conn["port"],
                                                                  ssl=client_tls(conn.get("tls"), self.secret, self.secret_path)), 5)
            w.close()
            return {"devices": [{"id": "gateway", "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                                 "info": {"connected": f"{conn['host']}:{conn['port']}"}}]}
        except (asyncio.TimeoutError, TimeoutError):
            err = ConnectorError("CONN_TIMEOUT", f"no answer from {conn['host']}:{conn['port']}")
        except OSError as exc:
            err = ConnectorError("CONN_REFUSED", f"{conn['host']}:{conn['port']}: {exc.strerror or exc}")
        return {"devices": [{"id": "gateway", "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                             "error": err.as_dict()}]}

    @staticmethod
    async def _refuse(reader, writer, sender):
        writer.close()

    async def browse(self, args: dict) -> dict:
        """What the gateways have sent: '' -> one folder per sender / location; a folder -> its parameters with
        the last value, unit and time. Waits up to listen_s (default 10) when nothing has arrived yet."""
        if not self.task:
            raise ConnectorError("OP_UNSUPPORTED", "save and start the source first: browse lists what the gateways send to it")
        listen = min(int(args.get("listen_s", 10)), 60)
        t_end = time.monotonic() + listen
        while not self.seen and time.monotonic() < t_end:
            await asyncio.sleep(0.2)
        path = str(args.get("path") or "")
        groups: dict[str, list] = {}
        for (sender, location, device, code, sub_id, _), e in self.seen.items():
            groups.setdefault(f"{sender}/{location or device}", []).append((sender, location, device, code, sub_id, e))
        if not path:
            return {"items": [{"path": g, "name": g.split("/", 1)[1] or g.split("/")[0], "kind": "folder", "has_children": True,
                               "info": {"sender": g.split("/")[0], "parameters": len(v)}} for g, v in sorted(groups.items())]}
        items = []
        for sender, location, device, code, sub_id, e in groups.get(path, []):
            addr = {"code": code, "sender": sender, **({"location": location} if location else {"device": device} if device else {})}
            alarm = e["type"] == "alarm"
            if alarm:
                addr["field"] = "alarm"
            elif sub_id and sum(1 for x in groups[path] if x[3] == code and x[5]["type"] != "alarm") > 1:
                addr["sub_id"] = sub_id
            sample = e["sample"]
            items.append({"path": f"{path}/{code}/{sub_id}{'/alarm' if alarm else ''}", "name": f"{e['text'] or code}{' (alarm)' if alarm else ''}", "kind": "variable", "has_children": False,
                          "address": addr, "data_type": "bool" if alarm else "float" if isinstance(sample, float) else "string",
                          "info": {"code": code, "system": e["system"], "unit": e["unit"], "sample": "" if sample is None else str(sample)[:60],
                                   "ts": e["ts"], "count": e["count"], "sub_id": sub_id, "device": device,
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
            e = next((e for (s, loc, dev, code, sub, alarm), e in reversed(self.seen.items())
                      if code.lower() == str(addr.get("code", "")).lower() and alarm == (addr.get("field") == "alarm")
                      and (not addr.get("location") or loc.lower() == addr["location"].lower())
                      and (not addr.get("sender") or s == addr["sender"])), None)
            out.append({"address": addr, "v": e["sample"] if e else None, "q": Q.GOOD if e else Q.UNCERTAIN,
                        "ts": (e or {}).get("ts") or now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "listening": bool(self.listener), "senders": dict(self.state),
                "refused_unknown_peers": self.listener.refused_unknown if self.listener else 0,
                "parameters_seen": len(self.seen), "privacy": self.privacy.mode}
