"""IEEE 11073 SDC consumer (spec OSS-DAQ-CON-001 section 15.16): live metrics and alert conditions from SDC
medical devices (patient monitors, ventilators, anaesthesia workstations, infusion systems, OR integration;
Dräger, Philips, Getinge and others supporting IEEE 11073-10700/20701), read with the BICEPS Get service.

Each configured device is found by its endpoint reference (WS-Discovery Resolve) or its transport address, its
hosted services are read with WS-Transfer Get, the MDIB once with GetMdib (to know every handle, code and unit),
then the configured states are polled with GetMdState on each scan. The connector never calls SetService,
ActivateService or ContextService, never subscribes, and never reads patient context states (section 14a).
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.tcp import client_tls

from . import soap

GOOD_VALIDITY = {"Vld", "Vldated", ""}
UNCERTAIN_VALIDITY = {"Ong", "Qst", "Calib"}
OFF = {"Off", "StndBy", "Shtdn", "Fail"}
PRIORITY = {"Hi": "high", "Me": "medium", "Lo": "low", "None": "info"}


def ms_to_iso(v) -> str | None:
    try:
        return datetime.fromtimestamp(int(v) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class SdcConnector(Connector):
    type = "sdc"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.state: dict[str, str] = {}
        self.devs: dict[str, soap.Device] = {}
        self.descr: dict[str, dict[str, dict]] = {}          # device -> handle -> descriptor
        self.alarm_presence: dict[tuple, bool] = {}
        self.latest: dict[str, tuple] = {}
        self.stats = {"polls": 0, "values": 0, "errors": 0, "mdib_reads": 0, "last_ms": None}
        self.guard = ReadOnlyGuard("sdc", ALLOW["sdc"], on_block=self._blocked)

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked SDC {request}", attrs={"request": request})

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, ids = [], set()
        for d in config["connection"]["devices"]:
            if d["id"] in ids:
                errs.append(f"connection/devices: the id '{d['id']}' is used twice")
            ids.add(d["id"])
            if not d.get("epr") and not d.get("address"):
                errs.append(f"connection/devices/{d['id']}: set the endpoint reference (epr) or the address")
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            if a.get("field") == "presence" and p["data_type"] != "bool":
                errs.append(f"{p['tag_id']}: field presence is true / false: use data_type bool")
            if a.get("field") == "validity" and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: field validity is text: use data_type string")
        return errs

    def _client(self, config: dict) -> soap.Client:
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 5000) / 1000
        return soap.Client(self.guard, client_tls(config["connection"].get("tls"), self.secret, self.secret_path), timeout)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.tasks = [asyncio.create_task(self._run(d)) for d in config["connection"]["devices"]]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or config.get("acquisition") != self.config.get("acquisition"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _set_state(self, device: str, state: str, exc: ConnectorError | None = None) -> None:
        if self.state.get(device) != state:
            self.state[device] = state
            self.sink.device_state(device, state, exc)

    async def _locate(self, client: soap.Client, d: dict) -> soap.Device:
        xaddr = d.get("address")
        if not xaddr:
            timeout = self.config["connection"].get("discovery_timeout_s", 3) if self.config else 3
            found = await soap.discover(self.guard, timeout, epr=d["epr"])
            if not found or not found[0]["xaddrs"]:
                raise ConnectorError("CONN_TIMEOUT", f"no SDC device answered the Resolve for {d['epr']} "
                                                     "(discovery multicast blocked? then set the address)")
            xaddr = found[0]["xaddrs"][0]
        dev = await asyncio.to_thread(soap.get_metadata, client, xaddr, d.get("epr"))
        if d.get("epr") and dev.epr and dev.epr != d["epr"]:
            raise ConnectorError("ADDR_INVALID", f"{xaddr} is device {dev.epr}, not {d['epr']}")
        return dev

    async def _run(self, d: dict) -> None:
        delay = 2.0
        did = d["id"]
        while True:
            try:
                client = self._client(self.config)
                dev = await self._locate(client, d)
                mdib = await asyncio.to_thread(soap.get_mdib, client, dev)
                self.stats["mdib_reads"] += 1
                self.devs[did] = dev
                self.descr[did] = {x["handle"]: x for x in soap.descriptors(mdib)}
                self._set_state(did, "connected")
                delay = 2.0
                md_state = mdib.find(f"{{{soap.PM}}}MdState")
                if md_state is not None:
                    self._publish(did, soap.states(md_state))
                await self._poll(client, did, dev)
            except ConnectorError as exc:
                self.stats["errors"] += 1
                self._set_state(did, "unreachable", exc)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _poll(self, client: soap.Client, did: str, dev: soap.Device) -> None:
        while True:
            scan = max((self.config.get("acquisition") or {}).get("default_scan_ms", 1000), 500) / 1000
            t0 = time.monotonic()
            handles = sorted({p.address["handle"] for p in self.table.points.values() if p.address["device"] == did})
            if handles:
                st = await asyncio.to_thread(soap.get_md_state, client, dev, handles)
                self.stats["polls"] += 1
                self.stats["last_ms"] = client.last_ms
                self._publish(did, soap.states(st))
                self.sink.device_ok(did)
            await asyncio.sleep(max(0.05, scan - (time.monotonic() - t0)))

    def _publish(self, did: str, sts: dict[str, dict]) -> None:
        known = self.descr.get(did, {})
        for p in self.table.points.values():
            a = p.address
            if a["device"] != did:
                continue
            h = a["handle"]
            if h not in sts:
                if known and h not in known:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NOT_FOUND"])
                continue
            v, q, flags, ts = self._value(p, sts[h], known.get(h, {}), did)
            self.latest[p.tag_id] = (v, q, flags, ts)
            self.stats["values"] += 1
            self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)
        for h, e in sts.items():                               # alert conditions -> events on change
            if "presence" in e and h in known:
                key = (did, h)
                prev = self.alarm_presence.get(key)
                if prev is not None and prev != e["presence"]:
                    dsc = known[h]
                    text = dsc["type"].get("text") or h
                    self.sink.event("medical.alarm", PRIORITY.get(dsc.get("priority"), "medium") if e["presence"] else "info",
                                    f"{'Alarm' if e['presence'] else 'Alarm ended'}: {text} on {did}", device=did,
                                    attrs={"handle": h, "code": dsc["type"].get("code", ""), "text": text[:200],
                                           "priority": dsc.get("priority", ""), "kind": dsc.get("alert_kind", ""),
                                           "phase": "start" if e["presence"] else "end"})
                self.alarm_presence[key] = e["presence"]

    @staticmethod
    def _value(p, e: dict, dsc: dict, did: str) -> tuple:
        field = p.address.get("field", "value")
        ts = ms_to_iso(e.get("time"))
        if field == "presence":
            if "presence" not in e:
                return None, Q.BAD_CONFIG_ERROR, ["NOT_ALERT"], ts
            return e["presence"], Q.GOOD, [], ts
        if field == "validity":
            return e.get("validity") or "", Q.GOOD, [], ts
        if e.get("activation") in OFF:
            return None, Q.BAD, [f"ACT:{e['activation']}"], ts
        validity = e.get("validity", "")
        raw = e.get("value")
        if validity == "Inv" or validity == "NA":
            return None, Q.BAD, [f"VALIDITY:{validity}"], ts
        if raw is None:
            return None, Q.BAD, ["NULL"], ts
        q = Q.GOOD if validity in GOOD_VALIDITY else Q.UNCERTAIN
        flags = [] if q == Q.GOOD else [f"VALIDITY:{validity}"]
        if p.data_type in ("float", "int", "double"):
            try:
                n = float(raw)
            except ValueError:
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts
            return (int(n) if p.data_type == "int" and n.is_integer() else n), q, flags, ts
        if p.data_type == "bool":
            return str(raw).lower() in ("true", "1", "on"), q, flags, ts
        return str(raw), q, flags, ts

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        client = self._client(config)
        out = []
        for d in config["connection"]["devices"]:
            t0 = time.monotonic()
            entry = {"id": d["id"]}
            try:
                dev = await self._locate(client, d)
                mdib = await asyncio.to_thread(soap.get_mdib, client, dev)
                ds = soap.descriptors(mdib)
                entry.update(ok=True, info={"epr": dev.epr, "address": dev.xaddr, "friendly_name": dev.friendly, **dev.model,
                                            "metrics": sum(1 for x in ds if x["element"] == "Metric"),
                                            "alert_conditions": sum(1 for x in ds if "AlertCondition" in x["element"]),
                                            "services": sorted(dev.services)})
            except ConnectorError as exc:
                entry.update(ok=False, error=exc.as_dict())
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """'' -> the configured devices and the SDC devices that answer a WS-Discovery Probe; a device -> its
        metrics and alert conditions (MDS › VMD › channel), each with code, unit and current value."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        devs = {d["id"]: d for d in cfg["connection"]["devices"]}
        path = str(args.get("path") or "")
        if not path:
            items = [{"path": did, "name": d.get("name") or did, "kind": "folder", "has_children": True,
                      "info": {"epr": d.get("epr", ""), "address": d.get("address", "")}} for did, d in devs.items()]
            listen = min(int(args.get("listen_s", cfg["connection"].get("discovery_timeout_s", 3))), 30)
            try:
                found = await soap.discover(self.guard, listen)
            except OSError:
                found = []
            known = {d.get("epr") for d in devs.values()} | {d.get("address") for d in devs.values()}
            for f in found:
                if f["epr"] in known or any(x in known for x in f["xaddrs"]):
                    continue
                sid = "dev-" + f["epr"].replace("urn:uuid:", "")[:8].lower()
                items.append({"path": f"new:{f['epr']}", "name": f["epr"], "kind": "folder", "has_children": True,
                              "info": {"found": True, "address": (f["xaddrs"] or [""])[0], "scopes": f["scopes"][:5]},
                              "device_entry": {"id": sid, "epr": f["epr"], **({"address": f["xaddrs"][0]} if f["xaddrs"] else {})}})
            return {"items": items}
        if path.startswith("new:"):
            epr = path[4:]
            d = {"id": "dev-" + epr.replace("urn:uuid:", "")[:8].lower(), "epr": epr}
            entry = d
        else:
            d = devs.get(path)
            entry = None
            if d is None:
                raise ConnectorError("ADDR_INVALID", f"no device '{path}'")
        client = self._client(cfg)
        dev = await self._locate(client, d) if not (entry is None and path in self.devs) else self.devs[path]
        mdib = await asyncio.to_thread(soap.get_mdib, client, dev)
        ds = soap.descriptors(mdib)
        md_state = mdib.find(f"{{{soap.PM}}}MdState")
        sts = soap.states(md_state) if md_state is not None else {}
        names = {x["handle"]: (x["type"].get("text") or x["handle"]) for x in ds}
        items = []
        for x in ds:
            if x["element"] != "Metric" and "AlertCondition" not in x["element"]:
                continue
            st = sts.get(x["handle"], {})
            alert = "AlertCondition" in x["element"]
            where = " › ".join(names[h] for h in x["path"][:-1] if h in names)
            numeric = "Numeric" in x["kind"] or "RealTimeSample" in x["kind"]
            items.append({"path": f"{path}/{x['handle']}", "name": f"{names[x['handle']]}", "kind": "variable", "has_children": False,
                          "address": {"device": d["id"], "handle": x["handle"], **({"field": "presence"} if alert else {})},
                          "data_type": "bool" if alert else "float" if numeric else "string",
                          "info": {"where": where, "code": x["type"].get("code", ""), "unit": x["unit"].get("text") or x["unit"].get("code", ""),
                                   "kind": x["kind"].replace("Descriptor", ""), "sample": str(st.get("presence") if alert else st.get("value", ""))[:60],
                                   "validity": st.get("validity", ""), **({"priority": x.get("priority")} if alert else {})},
                          **({"device_entry": entry} if entry else {})})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        out = []
        for t in args.get("tag_ids") or []:
            if not self.table or t not in self.table.points:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            p = self.table.points[t]
            did = p.address["device"]
            if did not in self.devs:
                out.append({"t": t, "v": None, "q": Q.BAD_COMM_FAILURE, "ts": now_iso()})
                continue
            st = soap.states(await asyncio.to_thread(soap.get_md_state, self._client(self.config), self.devs[did], [p.address["handle"]]))
            v, q, _, ts = self._value(p, st.get(p.address["handle"], {}), {}, did) if p.address["handle"] in st else (None, Q.BAD_CONFIG_ERROR, [], None)
            out.append({"t": t, "v": v, "q": q, "ts": ts or now_iso()})
        for a in args.get("addresses") or []:
            addr = a["address"]
            dev = self.devs.get(addr.get("device"))
            if dev is None:
                out.append({"address": addr, "v": None, "q": Q.BAD_COMM_FAILURE, "ts": now_iso()})
                continue
            st = soap.states(await asyncio.to_thread(soap.get_md_state, self._client(self.config), dev, [addr["handle"]]))

            class _P:
                address, data_type = addr, a.get("data_type", "float")
            v, q, _, ts = self._value(_P, st[addr["handle"]], {}, addr["device"]) if addr["handle"] in st else (None, Q.BAD_CONFIG_ERROR, [], None)
            out.append({"address": addr, "v": v, "q": q, "ts": ts or now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {k: {"epr": v.epr, "address": v.xaddr, "get_service": v.get_service}
                                          for k, v in self.devs.items()}}
