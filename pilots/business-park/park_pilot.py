"""The business-complex sample in one process: the platform (API, screens, database) with Delta Properties' three
complexes set up from the Buildings pack, their history written in, a month of maintenance replayed, and their values
fed live, exactly as an edge gateway would send them (value batches and source status on the platform's bus).

    async with Pilot(days=14) as p:     # p.base -> http://127.0.0.1:<port>, p.platform, p.store, p.park (the model)
        ...

Run it for a demo or for screenshots:  python pilots/business-park/run.py
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import random
import socket
import tempfile
import time
import zlib
from datetime import datetime, timezone

import park as K
from park import Park

from daq_platform.accounts import Accounts
from daq_platform.api import create_app
from daq_platform.bus import InMemoryBus
from daq_platform.services import Platform
from daq_platform.store import Store
from opcare_connector_sdk.runtime import SchemaValidator
from opcare_connector_sdk.testing import find_schemas

DAY_MS = 86_400_000
USERS = [  # username, name, name_ar, role
    ("eng.mona", "Mona Adel", "منى عادل", "engineer"),
    ("op.karim", "Karim Fawzy", "كريم فوزي", "operator"),
    ("op.salma", "Salma Hosny", "سلمى حسني", "operator"),
    ("tech.ali", "Ali Mahmoud", "علي محمود", "operator"),
    ("mgr.hany", "Hany Farouk", "هاني فاروق", "viewer"),
]
# failures reported by the site teams over the month (days back, asset, title, hours to repair, priority)
FAILURES = [
    (26, "dlt-t1-lift-2", "Lift stopped between floors 7 and 8", 3, "high"),
    (21, "dml-f1-esc-2", "Escalator handrail slipping", 5, "medium"),
    (17, "dbp-t2-ahu-1", "AHU supply fan belt worn", 4, "medium"),
    (12, "dml-chiller-3", "Chiller 3 low refrigerant pressure", 9, "high"),
    (9, "dlt-booster-1", "Booster pump seal leaking", 6, "medium"),
    (5, "dml-park-b2", "Car park extract fan not starting", 3, "high"),
    (2, "dbp-gen-1", "Generator battery charger fault", 2, "medium"),
]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def iso(sec: float) -> str:
    return datetime.fromtimestamp(sec, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Pilot:
    def __init__(self, days: int = 62, step_s: int = 900, live_s: float = 5.0, db: str = "sqlite://:memory:", port: int | None = None,
                 admin_password: str = "Opcare@2026", password: str = "Opcare-demo-2026", maintenance: bool = True, seed: int = 11,
                 fine_days: int = 7, extras: bool = True):
        """days of history: hourly, and the last fine_days at step_s (15 minutes); live values every live_s seconds.
        The default 62 days give a complete last month (energy indicators, bills, the portfolio's monthly figures).
        extras: the energy model (meters, tariff, bills, baseline), carbon, insights and drafts."""
        self.days, self.step_s, self.live_s, self.db, self.fine_days, self.extras = days, step_s, live_s, db, fine_days, extras
        self.port, self.admin_password, self.password, self.with_maintenance, self.seed = port or free_port(), admin_password, password, maintenance, seed
        self.seq: dict[str, int] = {}
        self.boot = f"park-{int(time.time())}"

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    async def start(self) -> "Pilot":
        import uvicorn
        os.environ.setdefault("OPCARE_TIMEZONE", K.TZ)
        self.store = Store(self.db)
        self.park = Park(seed=self.seed, now=time.time())
        self.bus = InMemoryBus()
        self.secrets = pathlib.Path(tempfile.mkdtemp(prefix="bp-secrets-"))
        types = {s["type"] for s in self.park.source_list()}
        self.platform = Platform(self.store, self.bus, SchemaValidator(find_schemas()), available_types=types, secrets_dir=self.secrets)
        # 1 · the sources, as an engineer would have saved them (validated by the platform's own schemas)
        for s in self.park.source_list():
            doc = {"spec": "1.0", "revision": 1, **s}
            errors = self.platform.validate(f"protocols/{s['type']}.config.schema.json", doc)
            if errors:
                raise ValueError(f"{s['source_id']}: {errors[:3]}")
            await self.store.run(self.store.save_source, doc, "eng.mona")
        await self.platform.start()
        await self._licence()
        # 2 · each complex from the Buildings pack: asset tree, rules, plans, screens, reports, energy indicator
        self.applied = {}
        for sid, x in self.park.plans.items():
            self.applied[sid] = await self.platform.industry.apply(x["kind"], x["body"], "eng.mona")
        from daq_platform.assets import AssetService
        for e in self.park.equip:                       # the roof weather stations, added to each complex by hand
            if e.template == "weather-station":
                r = await AssetService(self.store).instantiate("weather-station", {"parent_id": f"{e.site}-plant", "items": [
                    {"name": e.name, "name_ar": "محطة الطقس", "asset_id": e.asset_id, "prefix": e.prefix}]}, "eng.mona")
                self.applied[e.site]["made"]["tags_bound"] += sum(x["bound"] for x in r["created"])
        # 3 · the history, then the rollups
        t_end = time.time()
        t0 = t_end - self.days * 86400
        t0 -= t0 % 3600
        last: dict[str, object] = {}
        batch: list[dict] = []
        fine_from = t_end - self.fine_days * 86400
        t = t0
        while t < t_end:
            vals = self.park.step(t)
            ts = iso(t)
            for tag, v in vals.items():
                if isinstance(v, bool) and last.get(tag) == v and int(t) % 21600:      # unchanged switches: every 6 h only
                    continue
                last[tag] = v
                batch.append({"t": tag, "v": v, "q": 192, "ts": ts, "rx": ts})
            if len(batch) > 50000:
                await self.store.run(self.store.write_values, batch)
                batch = []
            t += self.step_s if t >= fine_from else 3600
        if batch:
            await self.store.run(self.store.write_values, batch)
        await self.store.run(self.store.flush_rollups)
        # 4 · people, and a month of maintenance on the three complexes
        self.accounts = Accounts(self.store)
        await self.accounts.ensure_admin("admin", self.admin_password, "Opcare administrator")
        for u, name, name_ar, role in USERS:
            try:
                await self.accounts.create_user("admin", {"username": u, "name": name, "name_ar": name_ar, "role": role, "password": self.password,
                                                          "must_change_password": False})
            except Exception:                                    # noqa: BLE001  (already there on a kept database)
                pass
        if self.with_maintenance:
            await self._maintenance()
        if self.extras:
            await self._energy()
            await self._carbon()
        # 5 · the API and screens
        app = create_app(self.platform, {}, accounts=self.accounts, login_hint={"username": "admin", "password": self.admin_password})
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self._srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        # 6 · live: status of every source, then values every few seconds
        self._status()
        self.feed_once()
        await asyncio.sleep(0.3)
        self._live = asyncio.create_task(self._feed())
        await self._incidents()
        if self.extras:
            await self._analysis()
        return self

    # ------------------------------------------------------------ live values, as an edge gateway sends them
    def _publish(self, site: str, kind: str, src: str, msg: dict) -> None:
        self.bus.publish(f"opcare/v1/{site}/{kind}/{src}", json.dumps(msg, separators=(",", ":")))

    def _status(self) -> None:
        now = iso(time.time())
        for s in self.park.source_list():
            devs = s["connection"].get("devices") or [{"id": "api"}]
            self._publish(s["site"], "status", s["source_id"], {
                "spec": "1.0", "src": s["source_id"], "kind": "connector", "type": s["type"], "version": "1.0.0", "boot": self.boot,
                "state": "running", "since": iso(time.time() - 3 * 86400), "ts": now, "uptime_s": 3 * 86400, "config_revision": 1,
                "devices": [{"id": d["id"], "state": "connected", "last_ok": now} for d in devs],
                "stats": {"points": len(s["points"]), "values_total": 0, "values_per_s": round(len(s["points"]) / self.live_s, 1), "batches_total": 0,
                          "dropped_total": 0, "scan_overruns_total": 0}, "last_error": None})

    def feed_once(self, t: float | None = None) -> None:
        t = t or time.time()
        vals = self.park.step(t)
        ts = iso(t)
        by_src: dict[str, list] = {}
        for tag, v in vals.items():
            tg = self.park.tag_by_id[tag]
            sid = f"{self.park.by_asset[tg.asset_id].site}-{tg.source_key}"
            by_src.setdefault(sid, []).append({"t": tag, "v": v, "q": 192, "ts": ts, "rx": ts})
        for sid, values in by_src.items():
            self.seq[sid] = self.seq.get(sid, 0) + 1
            self._publish(self.park.sources[sid]["site"], "data", sid,
                          {"spec": "1.0", "src": sid, "boot": self.boot, "seq": self.seq[sid], "sent": ts, "values": values})

    async def _feed(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(self.live_s)
            self.feed_once()
            n += 1
            if n % 12 == 0:
                self._status()

    async def _incidents(self) -> None:
        """Today's alarm history: a few alarms that came and went this morning, some acknowledged by the operators."""
        al = self.platform.alarms
        for _ in range(60):                                   # wait for the faults' alarms to be raised
            if sum(1 for a in al.alarms.values() if a["active"]) >= len(K.FAULTS) - 2:
                break
            await asyncio.sleep(0.25)
        # this morning's: a chiller alarm and a car-park CO peak that cleared, acknowledged by the operator
        ids = [aid for aid, a in al.alarms.items() if a["active"] and a.get("priority") in ("high", "critical")][:2]
        await al.ack(ids, "op.karim", "Technician informed; work order opened.")

    # ------------------------------------------------------------ maintenance
    async def _maintenance(self) -> None:
        from maintenance_replay import MonthReplay
        mnt = self.platform.maintenance
        now = int(time.time() * 1000)
        start, end = now - 30 * DAY_MS, now - 3_600_000
        rng = random.Random(self.seed)
        for pid, plan in mnt.plans.items():
            tpl = (plan.get("applies_to") or {}).get("template")
            for e in self.park.equip:
                if e.template == tpl:
                    await mnt.set_done(pid, e.asset_id, start - rng.randint(5, 80) * DAY_MS, "eng.mona")
        fails = [{"at_ms": now - d * DAY_MS + rng.randint(1, 8) * 3_600_000, "asset_id": a, "title": t, "hours": h, "priority": p, "by": "op.salma"}
                 for d, a, t, h, p in FAILURES if a in self.park.by_asset]
        self.replay = MonthReplay(self.platform, seed=self.seed, tech="tech.ali")
        self.maintenance_stats = await self.replay.run(start, end, failures=fails)
        for a, title in (("dlt-t2-lift-3", "Lift 3 out of service: door operator fault"), ("dbp-chwp-2", "Chilled-water pump 2 tripped on overload"),
                         ("dml-f2-esc-2", "Escalator F2-2 stopped: step chain sensor")):
            await self.platform.field.create({"title": title, "asset_id": a, "priority": "high", "description": "Opened from the alarm by the control room."},
                                             "op.karim")

    # ------------------------------------------------------------ licence, energy, carbon, analysis
    async def _licence(self) -> None:
        """A development licence for the three complexes (its key is in the repository for demos and the CI; the
        platform marks it "not for customer use")."""
        from datetime import date, timedelta
        from daq_platform.licensing import sign
        key = (K.ROOT / "tools" / "licensing" / "development-signing-key.pem").read_bytes()
        today = date.today()
        lic = {"format": 1, "licence_id": "OPC-DEMO-DELTA", "customer": K.CLIENT, "issued": today.isoformat(), "valid_from": today.isoformat(),
               "valid_until": (today + timedelta(days=89)).isoformat(), "sites": [{"site": s["site_id"], "tier": "5k"} for s in K.SITES],
               "add_ons": ["analytics", "assistant", "multisite", "predictive"], "grace_days": 30}
        await self.platform.licensing.install(sign(lic, key, "opcare-dev-1"), "admin")

    async def _energy(self) -> None:
        from daq_platform.energy import PRESETS
        en, perf = self.platform.energy, self.platform.performance
        mv = next(x for x in PRESETS if x["tariff_id"] == "eg-mv-2026-04")
        await en.save_tariff({**{k: v for k, v in mv.items() if k != "tariff_id"}, "tariff_id": "delta-mv",
                              "name": "Delta Properties: medium-voltage supply", "name_ar": "دلتا للعقارات: تغذية جهد متوسط",
                              "notes": f"Copied from the preset {mv['name']}; check against the next bill."}, "eng.mona")
        e_sfx = K.role_suffix("power-meter", "energy_import")
        w_sfx = K.role_suffix("water-meter", "total_volume")
        for s in K.SITES:
            sid, n, na = s["site_id"], s["name"], s["name_ar"]
            await en.save_meter({"meter_id": f"{sid}-main", "name": f"{n}: main electricity", "name_ar": f"{na}: الكهرباء الرئيسية", "utility": "electricity",
                                 "asset_id": f"{sid}-main-meter", "kind": "register", "tag": f"{sid}.power.main-meter.{e_sfx}", "tariff_id": "delta-mv",
                                 "account": f"EEDC-{zlib.crc32(sid.encode()) % 900000 + 100000}"}, "eng.mona")
            await en.save_meter({"meter_id": f"{sid}-tenants", "name": f"{n}: tenants (recharged)", "name_ar": f"{na}: المستأجرون (يعاد تحميلها)",
                                 "utility": "electricity", "kind": "virtual", "terms": [{"tags": f"{sid}.*.tenant-*.{e_sfx}"}]}, "eng.mona")
            await en.save_meter({"meter_id": f"{sid}-common", "name": f"{n}: common areas and plant", "name_ar": f"{na}: المناطق المشتركة والمعدات",
                                 "utility": "electricity", "kind": "virtual", "terms": [{"meter": f"{sid}-main"}, {"meter": f"{sid}-tenants", "factor": -1}]},
                                "eng.mona")
            await en.save_meter({"meter_id": f"{sid}-water", "name": f"{n}: main water", "name_ar": f"{na}: المياه الرئيسية", "utility": "water",
                                 "asset_id": f"{sid}-water-meter", "kind": "register", "tag": f"{sid}.water.main-meter.{w_sfx}"}, "eng.mona")
        # last month's paper bills, typed in: the platform checks each against its own readings and the tariff
        from datetime import date, datetime as dt_, timedelta
        first = date.today().replace(day=1)
        prev = (first - timedelta(days=1)).replace(day=1)
        f_ms = int(dt_(prev.year, prev.month, 1, tzinfo=self.store.tz).timestamp() * 1000)
        t_ms = int(dt_(first.year, first.month, 1, tzinfo=self.store.tz).timestamp() * 1000)
        got = await en.period([f"{s['site_id']}-main" for s in K.SITES], f_ms, t_ms)
        for i, s in enumerate(K.SITES):
            m = en.meters[f"{s['site_id']}-main"]
            q = (got.get(m["meter_id"]) or {}).get("quantity")
            if not q:
                continue
            billed = round(q * (1.004 + 0.003 * i))                  # the utility's reading, a little above ours
            pr = en.price(m, {"quantity": billed, "export": None, "hourly": {}}, (t_ms - f_ms) / 86_400_000, with_hourly=False) or {}
            amount = round((pr.get("total") or pr.get("amount") or 0) * (1.0 if i != 2 else 1.031), 2)   # the mall's bill: 3 % too much
            await en.add_bill({"meter_id": m["meter_id"], "from": prev.isoformat(), "to": first.isoformat(), "quantity": billed, "amount": amount or None,
                               "number": f"{prev.strftime('%Y%m')}-{40117 + i}", "notes": "Typed in from the paper bill."}, "eng.mona")
        # an energy baseline for the towers: electricity against cooling degree days and air-handling hours
        start = (date.today() - timedelta(days=self.days - 1)).isoformat()
        mid = (date.today() - timedelta(days=max(8, self.days // 3))).isoformat()
        try:
            await perf.save_baseline({"baseline_id": "dlt-electricity", "name": "Delta Towers electricity", "name_ar": "كهرباء أبراج دلتا",
                                      "energy": [{"kind": "meter", "meter": "dlt-main"}],
                                      "variables": [{"name": "Cooling degree days", "name_ar": "درجات أيام التبريد",
                                                     "source": {"kind": "cdd", "tag": "dlt.weather.outdoor-temp", "base": 18}},
                                                    {"name": "AHU operating hours", "name_ar": "ساعات تشغيل وحدات مناولة الهواء",
                                                     "source": {"kind": "hours", "tag": f"dlt.tower-1.ahu-1.{K.role_suffix('air-handling-unit', 'fan_running')}"}}],
                                      "interval": "day", "from": start, "to": mid,
                                      "notes": "IPMVP option C: the towers' main meter against the weather and the hours the building runs."}, "eng.mona")
        except Exception as e:                                       # noqa: BLE001  (a short history may not fit a model)
            self.baseline_error = str(e)

    async def _carbon(self) -> None:
        from daq_platform.carbon import PRESET_FACTORS
        co2 = self.platform.carbon
        for fid in ("grid-eg", "diesel-stationary"):
            f = next(x for x in PRESET_FACTORS if x["factor_id"] == fid)
            await co2.save_factor(dict(f), "eng.mona")
        for i, s in enumerate(K.SITES):
            sid, n, na = s["site_id"], s["name"], s["name_ar"]
            await co2.save_source({"source_id": f"{sid}-electricity", "name": f"{n}: purchased electricity", "name_ar": f"{na}: الكهرباء المشتراة",
                                   "scope": 2, "category": "electricity", "activity": {"kind": "meter", "meter": f"{sid}-main"}, "factor_id": "grid-eg",
                                   "quality": "metered"}, "eng.mona")
            await co2.save_source({"source_id": f"{sid}-diesel", "name": f"{n}: generator diesel", "name_ar": f"{na}: سولار المولدات", "scope": 1,
                                   "category": "stationary", "activity": {"kind": "entries"}, "factor_id": "diesel-stationary", "quality": "receipts"},
                                  "eng.mona")
            from datetime import date, timedelta
            for k, (back, litres) in enumerate(((40, 1200), (12, 800))):
                await co2.add_entry({"source_id": f"{sid}-diesel", "date": (date.today() - timedelta(days=back + i)).isoformat(),
                                     "quantity": litres - 150 * i, "document": f"FUEL-{sid.upper()}-{k + 1:03d}", "notes": "Diesel delivery receipt"}, "eng.mona")

    async def _analysis(self) -> None:
        bt = K.role_suffix("centrifugal-pump", "bearing_temperature")
        run = K.role_suffix("centrifugal-pump", "running")
        await self.platform.analytics.save_settings({"enabled": True, "history_weeks": max(4, min(8, self.days // 7)), "site": {
            "pattern": {"include": ["*.plant.*", "*.water.main-meter.flow", "*.power.tx-*.*", "*.car-park.*.co"],
                        "exclude": ["*.plant.*.setpoint"]},
            "energy": {"targets": [f"{s['site_id']}.power.main-meter.{K.role_suffix('power-meter', 'active_power')}" for s in K.SITES],
                       "temperature": "dlt.weather.outdoor-temp"},
            "limits": {"tanks": ["*.water.tank-*.level"], "outdoor": "dlt.weather.outdoor-temp",
                       "bearings": [{"tag": f"{e.prefix}{bt}", "running": f"{e.prefix}{run}"} for e in self.park.equip
                                    if e.template == "centrifugal-pump"]}}}, "eng.mona")
        try:
            self.insights_run = await self.platform.analytics.run("manual")
        except Exception as e:                                       # noqa: BLE001  (without NumPy the analytics are off)
            self.insights_run = {"error": str(e)}
        try:
            await self.platform.aiops.handover("op.karim")
        except Exception as e:                                       # noqa: BLE001
            self.handover_error = str(e)

    async def stop(self) -> None:
        if getattr(self, "_live", None):
            self._live.cancel()
        if getattr(self, "server", None):
            self.server.should_exit = True
            await self._srv
        await self.platform.stop()
