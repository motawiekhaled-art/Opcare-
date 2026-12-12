"""Redfish connector (spec OSS-DAQ-CON-001 section 15.51): server and chassis management controllers (iDRAC, iLO,
XClarity, OpenBMC and other DMTF Redfish services) read over HTTPS.

Tags are sensors (temperatures, fans, voltages, power supplies, from the Sensors collection or the older Thermal and
Power resources), summaries (system health, power state and power draw, model, firmware) or any property of any
resource (a JSON pointer). New log entries (SEL / event logs) and health changes become events.

Read-only (spec 12 rule 14): GET only. The one exception is the session login and logout that Redfish defines for
authentication (POST to the SessionService's Sessions collection, DELETE of that same session) — no other resource is
ever created, changed or deleted, and no action is invoked.
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
import ssl
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import http
from opcare_connector_sdk.records import coerce

HEALTH = {"OK": 0, "Warning": 1, "Critical": 2}
SEVERITY = {"OK": "info", "Warning": "medium", "Critical": "high"}
SESSIONS = "/redfish/v1/SessionService/Sessions"


def pointer(doc, ptr: str):
    """RFC 6901 JSON pointer -> value; KeyError when absent."""
    if ptr in ("", "/"):
        return doc
    for part in ptr.lstrip("/").split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(doc, list):
            doc = doc[int(part)]
        elif isinstance(doc, dict):
            doc = doc[part]
        else:
            raise KeyError(part)
    return doc


def _odata(x) -> str | None:
    return x.get("@odata.id") if isinstance(x, dict) else None


def sensor_from(d: dict, chassis: str, source: str) -> dict:
    """A Sensor resource, or a Thermal / Power array member -> one normalised sensor."""
    st = d.get("Status") or {}
    th = d.get("Thresholds") or {}
    thr = lambda k: (th.get(k) or {}).get("Reading")                        # noqa: E731
    if source == "sensor":
        reading, units = d.get("Reading"), d.get("ReadingUnits")
        limits = {"upper_warning": thr("UpperCaution"), "upper_critical": thr("UpperCritical"), "upper_fatal": thr("UpperFatal"),
                  "lower_warning": thr("LowerCaution"), "lower_critical": thr("LowerCritical")}
    else:
        if "ReadingCelsius" in d or source == "temperature":
            reading, units = d.get("ReadingCelsius"), "Cel"
        elif source == "fan":
            reading, units = d.get("Reading"), d.get("ReadingUnits") or "RPM"
        elif source == "voltage":
            reading, units = d.get("ReadingVolts"), "V"
        elif source == "power_supply":
            reading = d.get("PowerOutputWatts", d.get("LastPowerOutputWatts"))
            units = "W"
        else:
            reading, units = d.get("PowerConsumedWatts"), "W"
        limits = {"upper_warning": d.get("UpperThresholdNonCritical"), "upper_critical": d.get("UpperThresholdCritical"),
                  "upper_fatal": d.get("UpperThresholdFatal"), "lower_warning": d.get("LowerThresholdNonCritical"),
                  "lower_critical": d.get("LowerThresholdCritical")}
    name = d.get("Name") or d.get("FanName") or d.get("MemberId") or d.get("Id") or "?"
    return {"name": name, "id": d.get("Id") or d.get("MemberId") or name, "chassis": chassis, "source": source,
            "reading": reading, "units": units, "health": st.get("Health"), "state": st.get("State"),
            "type": d.get("ReadingType") or {"temperature": "Temperature", "fan": "Fan", "voltage": "Voltage",
                                              "power_supply": "Power", "power_control": "Power"}.get(source), **limits,
            **({"capacity": d.get("PowerCapacityWatts")} if source == "power_control" else {})}


class Bmc:
    """One Redfish service: session, discovery, a snapshot of the resources the tags need."""

    def __init__(self, owner: "RedfishConnector", c: dict, dev: dict):
        self.o, self.c, self.dev = owner, c, dev
        self.base = dev["url"].rstrip("/")
        self.token: str | None = None
        self.session_url: str | None = None
        self.root: dict = {}
        self.systems: dict[str, dict] = {}            # id -> resource
        self.chassis: dict[str, dict] = {}
        self.managers: dict[str, dict] = {}
        self.sensor_urls: dict[str, list[str]] = {}   # chassis id -> Sensors collection member URLs
        self.sensor_ids: dict[str, str] = {}          # lower-case name / id -> member URL (from discovery)
        self.expand = False
        self.logs: list[str] = []                     # Entries collection URLs
        self.seen: dict[str, set] = {}                # entries URL -> entry ids already reported
        self.log_count: int | None = None
        self.sensors: list[dict] = []
        self.health: dict[str, str] = {}
        self.extra: dict[str, dict] = {}              # resource path -> document (address "resource")
        self.discovered = 0.0
        self.requests = 0

    # ------------------------------------------------------------ HTTP
    def _cred(self) -> tuple[str, str]:
        user = self.dev.get("username") or self.c.get("username")
        ref = self.dev.get("password_ref") or self.c.get("password_ref")
        if not user or not ref:
            raise ConnectorError("CFG_INVALID", f"{self.dev['id']}: no username / password_ref")
        return user, self.o.secret(ref)

    def _ssl(self):
        if not self.base.startswith("https:"):
            return None
        ctx = ssl.create_default_context()
        t = self.c.get("tls") or {}
        if t.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.o.secret(t["ca_cert_ref"]))
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    async def _http(self, method: str, path: str, body: bytes | None = None, extra: dict | None = None):
        h = {"Accept": "application/json", "OData-Version": "4.0", **(extra or {})}
        if self.c.get("auth", "session") == "basic":
            u, p = self._cred()
            h["Authorization"] = "Basic " + base64.b64encode(f"{u}:{p}".encode()).decode()
        elif self.token and method != "POST":
            h["X-Auth-Token"] = self.token
        url = path if path.startswith("http") else self.base + path
        self.requests += 1
        return await http.request(method, url, h, body, self._ssl(), self.c.get("timeout_ms", 15000) / 1000, limit=32 * 2 ** 20)

    async def login(self) -> None:
        if self.c.get("auth", "session") == "basic":
            return
        self.o.guard.check("SESSION_LOGIN")
        u, p = self._cred()
        r = await self._http("POST", SESSIONS, json.dumps({"UserName": u, "Password": p}).encode(), {"Content-Type": "application/json"})
        if r.status in (401, 403, 400):
            raise ConnectorError("AUTH_FAILED", f"{self.dev['id']}: session login refused (HTTP {r.status})")
        if r.status not in (200, 201, 204) or not r.headers.get("x-auth-token"):
            raise ConnectorError("PROTOCOL_ERROR", f"{self.dev['id']}: session login answered HTTP {r.status} without X-Auth-Token")
        self.token = r.headers["x-auth-token"]
        loc = r.headers.get("location") or ""
        self.session_url = loc if loc.startswith("http") else (loc or None)

    async def logout(self) -> None:
        if self.token and self.session_url:
            self.o.guard.check("SESSION_LOGOUT")
            try:
                await self._http("DELETE", self.session_url)
            except ConnectorError:
                pass
        self.token = self.session_url = None

    async def get(self, path: str) -> dict:
        self.o.guard.check("GET")
        if self.c.get("auth", "session") == "session" and not self.token:
            await self.login()
        r = await self._http("GET", path)
        if r.status == 401 and self.c.get("auth", "session") == "session":        # the session expired: log in again once
            self.token = None
            await self.login()
            r = await self._http("GET", path)
        if r.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"{self.dev['id']}: HTTP {r.status} for {path}")
        if r.status == 404:
            raise ConnectorError("ADDR_INVALID", f"{self.dev['id']}: no resource {path}")
        if r.status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"{self.dev['id']}: HTTP {r.status} {r.reason} for {path}")
        try:
            return json.loads(r.body)
        except ValueError:
            raise ConnectorError("PROTOCOL_ERROR", f"{self.dev['id']}: {path} is not JSON") from None

    async def members(self, path: str, limit: int = 1000) -> list[str]:
        out, page = [], path
        while page and len(out) < limit:
            d = await self.get(page)
            out += [m["@odata.id"] for m in d.get("Members", []) if _odata(m)]
            page = d.get("Members@odata.nextLink")
        return out[:limit]

    # ------------------------------------------------------------ discovery and snapshots
    async def discover(self) -> None:
        self.root = await self.get("/redfish/v1/")
        self.systems, self.chassis, self.managers = {}, {}, {}
        for key, store in (("Systems", self.systems), ("Chassis", self.chassis), ("Managers", self.managers)):
            if _odata(self.root.get(key)):
                for url in await self.members(self.root[key]["@odata.id"], 64):
                    d = await self.get(url)
                    store[d.get("Id") or url.rstrip("/").rsplit("/", 1)[-1]] = d
        self.expand = bool(((self.root.get("ProtocolFeaturesSupported") or {}).get("ExpandQuery") or {}).get("Levels"))
        self.sensor_urls, self.sensor_ids = {}, {}
        for cid, ch in self.chassis.items():
            if _odata(ch.get("Sensors")):
                urls = await self.members(ch["Sensors"]["@odata.id"], 2000)
                self.sensor_urls[cid] = urls
                if not self.expand:
                    for u in urls:
                        try:
                            s = await self.get(u)
                        except ConnectorError:
                            continue
                        for k in (s.get("Id"), s.get("Name")):
                            if k:
                                self.sensor_ids[f"{cid}\x00{k.lower()}"] = u
        self.logs = []
        for owner in list(self.managers.values()) + list(self.systems.values()):
            if _odata(owner.get("LogServices")):
                for svc in await self.members(owner["LogServices"]["@odata.id"], 16):
                    try:
                        d = await self.get(svc)
                    except ConnectorError:
                        continue
                    if _odata(d.get("Entries")):
                        self.logs.append(d["Entries"]["@odata.id"])
        self.discovered = time.monotonic()

    async def snapshot(self, needs: dict) -> None:
        """Refresh what the tags use. needs: {"sensors": set of (chassis or None, key), "systems", "chassis", "managers",
        "resources": set of paths}."""
        if not self.root or time.monotonic() - self.discovered > 600:
            await self.discover()
        out: list[dict] = []
        for cid, ch in self.chassis.items():
            want = [k for (c, k) in needs["sensors"] if c in (None, cid)]
            if not want and not needs.get("all_sensors"):
                continue
            if _odata(ch.get("Thermal")):
                th = await self.get(ch["Thermal"]["@odata.id"])
                out += [sensor_from(t, cid, "temperature") for t in th.get("Temperatures", [])]
                out += [sensor_from(f, cid, "fan") for f in th.get("Fans", [])]
            if _odata(ch.get("Power")):
                pw = await self.get(ch["Power"]["@odata.id"])
                out += [sensor_from(v, cid, "voltage") for v in pw.get("Voltages", [])]
                out += [sensor_from(p, cid, "power_supply") for p in pw.get("PowerSupplies", [])]
                out += [sensor_from(p, cid, "power_control") for p in pw.get("PowerControl", [])]
            if cid in self.sensor_urls:
                if self.expand:
                    d = await self.get(ch["Sensors"]["@odata.id"] + "?$expand=.($levels=1)")
                    out += [sensor_from(m, cid, "sensor") for m in d.get("Members", []) if "Reading" in m or "Status" in m]
                else:
                    urls = self.sensor_urls[cid] if needs.get("all_sensors") else \
                        sorted({self.sensor_ids[f"{cid}\x00{k}"] for k in want if f"{cid}\x00{k}" in self.sensor_ids})
                    for u in urls:
                        try:
                            out.append(sensor_from(await self.get(u), cid, "sensor"))
                        except ConnectorError:
                            continue
        self.sensors = out
        for sid in list(self.systems) if needs.get("systems") else []:
            self.systems[sid] = await self.get(self.systems[sid]["@odata.id"])
        for cid in list(self.chassis) if needs.get("chassis") else []:
            self.chassis[cid] = await self.get(self.chassis[cid]["@odata.id"])
        for mid in list(self.managers) if needs.get("managers") else []:
            self.managers[mid] = await self.get(self.managers[mid]["@odata.id"])
        for path in needs.get("resources", ()):
            try:
                self.extra[path] = await self.get(path)
            except ConnectorError as e:
                self.extra[path] = {"__error__": e.code}

    async def new_log_entries(self, first: bool, limit: int) -> list[dict]:
        out, total = [], 0
        for url in self.logs:
            try:
                d = await self.get(url)
            except ConnectorError:
                continue
            ents = d.get("Members", [])
            total += d.get("Members@odata.count", len(ents))
            seen = self.seen.setdefault(url, set())
            for e in ents:
                eid = str(e.get("Id") or e.get("@odata.id"))
                if eid in seen:
                    continue
                seen.add(eid)
                if not first and len(out) < limit:
                    out.append(e)
            if len(seen) > 20000:
                self.seen[url] = set(list(seen)[-10000:])
        self.log_count = total
        return out


class RedfishConnector(Connector):
    type = "redfish"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.bmcs: dict[str, Bmc] = {}
        self.state: dict[str, str] = {}
        self.sent: dict[str, tuple] = {}
        self.stats = {"polls": 0, "errors": 0, "values": 0, "events": 0}
        self.guard = ReadOnlyGuard("redfish", ALLOW["redfish"])

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        c, errs = config["connection"], []
        ids = [d["id"] for d in c["devices"]]
        if len(set(ids)) != len(ids):
            errs.append("connection/devices: two devices with the same id")
        for d in c["devices"]:
            if not ((d.get("username") or c.get("username")) and (d.get("password_ref") or c.get("password_ref"))):
                errs.append(f"connection/devices/{d['id']}: needs username and password_ref (its own or the connection's)")
        for p in config["points"]:
            if p["address"]["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{p['address']['device']}'")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("redfish", ALLOW["redfish"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked Redfish {r}", attrs={"request": r}))
        c = config["connection"]
        self.bmcs = {d["id"]: Bmc(self, c, d) for d in c["devices"]}
        self.tasks = [asyncio.create_task(self._run(b)) for b in self.bmcs.values()]

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []
        await asyncio.gather(*(asyncio.wait_for(b.logout(), 3) for b in self.bmcs.values()), return_exceptions=True)

    def _points(self, did: str) -> list:
        return [p for p in self.table.points.values() if p.address["device"] == did]

    def _period(self, did: str) -> float:
        ms = min([p.scan_ms for p in self._points(did)] or [self.config["acquisition"].get("default_scan_ms", 30000)])
        return max(ms, 1000) / 1000

    def _set_state(self, did: str, state: str, exc=None) -> None:
        if self.state.get(did) != state:
            self.state[did] = state
            self.sink.device_state(did, state, exc)
        elif state == "connected":
            self.sink.device_ok(did)

    @staticmethod
    def needs(points: list[dict], health_events: bool) -> dict:
        n = {"sensors": set(), "systems": False, "chassis": False, "managers": False, "resources": set(), "all_sensors": health_events}
        for a in points:
            if "sensor" in a:
                n["sensors"].add((a.get("chassis"), a["sensor"].lower()))
            elif "resource" in a:
                n["resources"].add(a["resource"])
            elif a.get("summary") in ("chassis_health", "power_watts", "power_capacity_watts"):
                n["chassis"] = True
                if a["summary"] != "chassis_health":                    # PowerControl (Power resource) or the TotalPower sensor
                    n["sensors"] |= {(a.get("chassis"), "\x00power"), (a.get("chassis"), "totalpower")}
            elif a.get("summary") in ("firmware_version", "manager_health"):
                n["managers"] = True
            elif a.get("summary") != "log_entries":
                n["systems"] = True
        return n

    async def _run(self, b: Bmc) -> None:
        c = self.config["connection"]
        delay, first_log, last_log = 2.0, True, 0.0
        while True:
            start = time.monotonic()
            try:
                pts = self._points(b.dev["id"])
                await b.snapshot(self.needs([p.address for p in pts], c.get("health_events", True)))
                self.stats["polls"] += 1
                self._set_state(b.dev["id"], "connected")
                if (c.get("log_events", True) or any(p.address.get("summary") == "log_entries" for p in pts)) and (first_log or time.monotonic() - last_log >= c.get("log_scan_ms", 60000) / 1000):
                    fresh = await b.new_log_entries(first_log, c.get("max_events_per_poll", 100))
                    for e in fresh if c.get("log_events", True) else []:
                        sev = SEVERITY.get(e.get("Severity") or e.get("MessageSeverity"), "low")
                        self.sink.event("redfish.log", sev, (e.get("Message") or e.get("Name") or "log entry")[:1000], device=b.dev["id"],
                                        attrs={k: v for k, v in {"id": e.get("Id"), "created": e.get("Created"), "message_id": e.get("MessageId"),
                                                                 "entry_type": e.get("EntryType"), "sensor_type": e.get("SensorType"),
                                                                 "severity": e.get("Severity")}.items() if v is not None})
                        self.stats["events"] += 1
                    first_log, last_log = False, time.monotonic()
                for p in pts:
                    v, q, f = self.value_of(b, p.address, p.data_type)
                    self._emit(p, v, q, f)
                if c.get("health_events", True):
                    self._health_events(b)
                delay = 2.0
                await asyncio.sleep(max(0.2, self._period(b.dev["id"]) - (time.monotonic() - start)) * random.uniform(0.98, 1.02))
            except asyncio.CancelledError:
                raise
            except Exception as exc:                                    # noqa: BLE001
                if not isinstance(exc, ConnectorError):
                    exc = ConnectorError("INTERNAL", f"{type(exc).__name__}: {exc}")
                self.stats["errors"] += 1
                b.root = {}
                self._set_state(b.dev["id"], "unreachable", exc)
                await asyncio.sleep(min(delay, self._period(b.dev["id"])) * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 300.0)

    def _health_events(self, b: Bmc) -> None:
        now = {f"system {sid}": (d.get("Status") or {}).get("HealthRollup") or (d.get("Status") or {}).get("Health") for sid, d in b.systems.items()}
        now.update({f"{s['chassis']}/{s['name']}": s["health"] for s in b.sensors if s["health"]})
        first = not b.health
        for k, h in now.items():
            old = b.health.get(k)
            if not first and old is not None and h and old != h:
                self.sink.event("redfish.health", SEVERITY.get(h, "low"), f"{k}: health {old} -> {h}", device=b.dev["id"],
                                attrs={"component": k, "from": old, "to": h})
                self.stats["events"] += 1
        b.health = {k: v for k, v in now.items() if v}

    def _emit(self, p, v, q, flags) -> None:
        key = (v, q, tuple(flags))
        if self.sent.get(p.tag_id) == key:
            return
        self.sent[p.tag_id] = key
        self.stats["values"] += 1
        self.sink.value(p.tag_id, v, q, flags=flags)

    # ---------------------------------------------------------------- values
    @staticmethod
    def _typed(raw, data_type: str):
        if raw in HEALTH and data_type in ("int", "float"):
            raw = HEALTH[raw]
        elif raw in HEALTH and data_type == "bool":
            raw = raw == "OK"
        elif isinstance(raw, (dict, list)):
            raw = json.dumps(raw, separators=(",", ":"))
        return coerce(raw, data_type)

    def value_of(self, b: Bmc, a: dict, data_type: str) -> tuple:
        try:
            if "sensor" in a:
                key = a["sensor"].lower()
                found = [s for s in b.sensors if (a.get("chassis") in (None, s["chassis"])) and key in (s["name"].lower(), str(s["id"]).lower())]
                if not found:
                    return None, Q.BAD_CONFIG_ERROR, ["SENSOR_NOT_FOUND"]
                if len({(s["chassis"], s["source"], s["id"]) for s in found}) > 1 and len({s["chassis"] for s in found}) > 1:
                    return None, Q.BAD_CONFIG_ERROR, ["AMBIGUOUS_GIVE_CHASSIS"]
                s = found[0]
                f = a.get("field", "reading")
                raw = s.get(f)
                if f == "reading" and raw is None:
                    return None, Q.BAD, ["NOT_PRESENT" if s["state"] in ("Absent", "Disabled", "UnavailableOffline") else "NO_READING"]
                if raw is None:
                    return None, Q.BAD_CONFIG_ERROR, ["NOT_REPORTED"]
                q = Q.GOOD if f != "reading" or s["health"] in (None, "OK") else Q.UNCERTAIN
                return self._typed(raw, data_type), q, ([] if q == Q.GOOD else [f"HEALTH_{s['health'].upper()}"])
            if "resource" in a:
                doc = b.extra.get(a["resource"])
                if doc is None:
                    return None, Q.BAD_COMM_FAILURE, ["NOT_READ"]
                if "__error__" in doc:
                    return None, Q.BAD_CONFIG_ERROR, [doc["__error__"]]
                try:
                    return self._typed(pointer(doc, a["pointer"]), data_type), Q.GOOD, []
                except (KeyError, IndexError, ValueError):
                    return None, Q.BAD_CONFIG_ERROR, ["POINTER_NOT_FOUND"]
            k = a["summary"]
            if k == "log_entries":
                return (None, Q.BAD_COMM_FAILURE, ["NOT_READ"]) if b.log_count is None else (coerce(b.log_count, data_type), Q.GOOD, [])
            if k in ("chassis_health", "power_watts", "power_capacity_watts"):
                ch = b.chassis.get(a["chassis"]) if a.get("chassis") else next(iter(b.chassis.values()), None)
                if ch is None:
                    return None, Q.BAD_CONFIG_ERROR, ["CHASSIS_NOT_FOUND"]
                if k == "chassis_health":
                    raw = (ch.get("Status") or {}).get("Health")
                else:
                    cid = ch.get("Id")
                    pc = [s for s in b.sensors if s["chassis"] == cid and s["source"] == "power_control"]
                    if k == "power_watts":
                        tp = [s for s in b.sensors if s["chassis"] == cid and s["source"] == "sensor" and s["type"] == "Power"
                              and s["id"].lower() in ("totalpower", "power", "systempower")]
                        raw = pc[0]["reading"] if pc and pc[0]["reading"] is not None else (tp[0]["reading"] if tp else None)
                    else:
                        raw = pc[0].get("capacity") if pc else None
            elif k in ("firmware_version", "manager_health"):
                m = next(iter(b.managers.values()), None)
                if m is None:
                    return None, Q.BAD_CONFIG_ERROR, ["MANAGER_NOT_FOUND"]
                raw = m.get("FirmwareVersion") if k == "firmware_version" else (m.get("Status") or {}).get("Health")
            else:
                sysd = b.systems.get(a["system"]) if a.get("system") else next(iter(b.systems.values()), None)
                if sysd is None:
                    return None, Q.BAD_CONFIG_ERROR, ["SYSTEM_NOT_FOUND"]
                st = sysd.get("Status") or {}
                raw = {"system_health": st.get("Health"), "rollup_health": st.get("HealthRollup") or st.get("Health"),
                       "power_state": sysd.get("PowerState"), "model": sysd.get("Model"), "serial": sysd.get("SerialNumber"),
                       "bios_version": sysd.get("BiosVersion")}[k]
            if raw is None:
                return None, Q.BAD, ["NOT_REPORTED"]
            return self._typed(raw, data_type), Q.GOOD, []
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    # ---------------------------------------------------------------- admin
    async def _tmp(self, config: dict, did: str) -> Bmc:
        own = config.get("connection") == self.config.get("connection")
        b = self.bmcs.get(did) if own else None
        if b is None or not b.root:
            dev = next((d for d in config["connection"]["devices"] if d["id"] == did), None)
            if dev is None:
                raise ConnectorError("ADDR_INVALID", f"unknown device '{did}'")
            b = Bmc(self, config["connection"], dev)
            await b.discover()
        return b

    async def test_connection(self, config: dict) -> dict:
        out = []
        for dev in config["connection"]["devices"]:
            t0 = time.monotonic()
            b = Bmc(self, config["connection"], dev)
            try:
                await b.discover()
                pts = [p for p in config["points"] if p["address"]["device"] == dev["id"]]
                await b.snapshot({**self.needs([p["address"] for p in pts], False), "all_sensors": True, "systems": True})
            except ConnectorError as exc:
                out.append({"id": dev["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()})
                await b.logout()
                continue
            sysd = next(iter(b.systems.values()), {})
            info = {"redfish": b.root.get("RedfishVersion"), "vendor": b.root.get("Vendor") or next(iter(b.root.get("Oem") or {}), None),
                    "product": b.root.get("Product"), "systems": len(b.systems), "chassis": len(b.chassis), "sensors": len(b.sensors),
                    "model": sysd.get("Model"), "serial": sysd.get("SerialNumber"), "power_state": sysd.get("PowerState"),
                    "health": (sysd.get("Status") or {}).get("HealthRollup") or (sysd.get("Status") or {}).get("Health"),
                    "auth": "session" if config["connection"].get("auth", "session") == "session" else "basic", "logs": len(b.logs)}
            if pts:
                info["points_found"] = f"{sum(1 for p in pts if self.value_of(b, p['address'], p['data_type'])[1] != Q.BAD_CONFIG_ERROR)} of {len(pts)}"
            await b.logout()
            out.append({"id": dev["id"], "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                        "info": {k: v for k, v in info.items() if v is not None}})
        return {"devices": out}

    async def read_now(self, args: dict) -> dict:
        out = []
        for tag in args.get("tag_ids", []):
            p = self.table.points.get(tag) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"unknown tag {tag}")
            b = self.bmcs.get(p.address["device"])
            v, q, _ = self.value_of(b, p.address, p.data_type) if b else (None, Q.BAD_COMM_FAILURE, [])
            out.append({"t": tag, "v": v, "q": q, "ts": now_iso()})
        for item in args.get("addresses", []):
            a = item["address"]
            b = await self._tmp(self.config, a["device"])
            await b.snapshot({**self.needs([a], False)})
            v, q, _ = self.value_of(b, a, item["data_type"])
            out.append({"address": a, "v": v, "q": q, "ts": now_iso()})
        return {"values": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                               "info": {"url": d["url"]}} for d in cfg["connection"]["devices"]]}
        did, _, sub = path.partition("/")
        b = await self._tmp(cfg, did)
        if not sub:
            await b.snapshot({"sensors": set(), "systems": True, "chassis": True, "managers": True, "resources": set(), "all_sensors": False})
            items = []
            for k, label in (("system_health", "System health"), ("rollup_health", "Health (rollup)"), ("power_state", "Power state"),
                             ("model", "Model"), ("serial", "Serial number"), ("bios_version", "BIOS version"),
                             ("chassis_health", "Chassis health"), ("firmware_version", "BMC firmware"), ("manager_health", "BMC health")):
                v = self.value_of(b, {"summary": k}, "string")[0]
                if v is not None:
                    items.append({"path": f"{did}#{k}", "name": label, "kind": "variable", "has_children": False,
                                  "data_type": "string", "address": {"device": did, "summary": k}, "info": {"sample": v}})
            items += [{"path": f"{did}/{cid}", "name": f"Chassis {cid} · {ch.get('Name') or ''}".strip(" ·"), "kind": "folder", "has_children": True,
                       "info": {"type": ch.get("ChassisType"), "model": ch.get("Model"), "health": (ch.get("Status") or {}).get("Health")}}
                      for cid, ch in b.chassis.items()]
            return {"items": items}
        cid = sub
        if cid not in b.chassis:
            raise ConnectorError("ADDR_INVALID", f"no chassis '{cid}' at {did}")
        await b.snapshot({"sensors": set(), "systems": False, "chassis": False, "managers": False, "resources": set(), "all_sensors": True})
        items, seen = [], set()
        multi = len(b.chassis) > 1
        for s in sorted((x for x in b.sensors if x["chassis"] == cid), key=lambda x: (x["source"] != "sensor", x["type"] or "", x["name"])):
            key = s["name"].lower()
            if key in seen:
                continue
            seen.add(key)
            addr = {"device": did, **({"chassis": cid} if multi else {}), "sensor": s["name"]}
            unit = {"Cel": "°C", "RPM": "rpm", "Percent": "%", "%": "%"}.get(s["units"], s["units"])
            items.append({"path": f"{did}/{cid}#{s['source']}:{s['id']}", "name": f"{s['name']}" + (f" ({unit})" if unit else ""), "kind": "variable",
                          "has_children": False, "data_type": "float" if isinstance(s["reading"], (int, float)) else "string", "address": addr,
                          "info": {"sample": s["reading"], "health": s["health"], "state": s["state"], "type": s["type"],
                                   **({"unit": unit} if unit else {}), **({"upper_critical": s["upper_critical"]} if s["upper_critical"] is not None else {}),
                                   "from": "Sensors" if s["source"] == "sensor" else ("Thermal" if s["source"] in ("temperature", "fan") else "Power")}})
            if s["health"]:
                items.append({"path": f"{did}/{cid}#{s['source']}:{s['id']}:health", "name": f"{s['name']} health", "kind": "variable",
                              "has_children": False, "data_type": "string", "address": {**addr, "field": "health"}, "info": {"sample": s["health"]}})
        return {"items": items}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {d: {"requests": b.requests, "sensors": len(b.sensors), "logs": len(b.logs),
                                              "session": bool(b.token), "expand": b.expand} for d, b in self.bmcs.items()}}
