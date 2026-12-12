"""The whole pilot in one process: the twin, the platform (API, screens, database), an edge agent running the connectors,
the 17 sources saved, and the community's asset model (ISA-95) with templates bound by auto-binding.

    async with Pilot() as p:           # p.base -> http://127.0.0.1:<port>, p.twin, p.platform, p.store
        ...
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import socket
import sys
import tempfile

import twin as T  # noqa: F401  (sets sys.path for platform, edge and connectors)
import community as C

from daq_platform.accounts import Accounts
from daq_platform.api import create_app
from daq_platform.assets import AssetService
from daq_platform.bus import InMemoryBus
from daq_platform.services import Platform
from daq_platform.store import Store
from edge_agent import LocalAgent
from edge_agent.bridge import load_connectors
from opcare_connector_sdk.runtime import SchemaValidator
from opcare_connector_sdk.testing import find_schemas

TYPES = ["mqtt", "opcua", "modbus", "iec104", "bacnet", "sunspec", "lorawan", "rest", "camera", "ocpp"]
TEMPLATED = [  # (template, parent, name, asset_id, tag prefix)
    *[("centrifugal-pump", "ps1-booster-set", f"Booster pump P-{i}", f"ps1-p{i}", f"gc.ps1.p{i}.") for i in range(1, C.PUMPS + 1)],
    ("power-transformer", "ss1", "Transformer T1 (1,500 kVA)", "ss1-t1", "gc.ss1.t1."), ("power-meter", "ss1", "T1 LV main meter", "ss1-t1-meter", "gc.ss1.t1-meter."),
    ("power-transformer", "ss2", "Transformer T2 (1,500 kVA)", "ss2-t2", "gc.ss2.t2."), ("power-meter", "ss2", "T2 LV main meter", "ss2-t2-meter", "gc.ss2.t2-meter."),
    ("water-chiller", "clubhouse-plant", "Chiller CH-1", "club-ch1", "gc.clubhouse.chiller-1."), ("water-chiller", "clubhouse-plant", "Chiller CH-2", "club-ch2", "gc.clubhouse.chiller-2."),
]
ATTRS = {"ps1-p1": {"Manufacturer": "Grundfos", "Model": "NB 100-250", "Rated power": 75, "Rated flow": 150, "Rated head": 52, "Drive": "VFD"},
         "ss1-t1": {"Rated power": 1500, "Primary voltage": 11, "Secondary voltage": 0.4, "Vector group": "Dyn11", "Cooling": "ONAN"},
         "ss2-t2": {"Rated power": 1500, "Primary voltage": 11, "Secondary voltage": 0.4, "Vector group": "Dyn11", "Cooling": "ONAN"},
         "club-ch1": {"Cooling capacity": 350, "Refrigerant": "R134a", "Compressor type": "Screw"},
         "club-ch2": {"Cooling capacity": 350, "Refrigerant": "R134a", "Compressor type": "Screw"}}
ATTRS["ps1-p2"] = ATTRS["ps1-p3"] = ATTRS["ps1-p1"]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def asset_model(twin: "T.Twin") -> tuple[list[dict], list[tuple]]:
    """The hierarchy (with direct tag bindings for assets that have no template yet) and the templated assets."""
    tags = sorted(p.point()["tag_id"] for s in twin.systems.values() for p in s.points
                  if (twin.with_cameras or s.type != "camera") and (twin.with_chargers or s.type != "ocpp"))

    def bind(prefix: str) -> list[dict]:
        return [{"role": t[len(prefix):].replace(".", "_").replace("-", "_"), "tag_id": t} for t in tags if t.startswith(prefix)]

    A = []
    def add(aid, kind, name, parent=None, prefix=None, **attrs):
        a = {"asset_id": aid, "kind": kind, "name": name, "parent_id": parent, "attrs": attrs}
        if prefix:
            a["tags"] = bind(prefix)
        A.append(a)
    add("gc", "site", C.NAME, None, None, Location="New Cairo (fictional)", Villas=len(twin.community.villas))
    for z in C.ZONES:
        add(f"zone-{z}", "area", f"Neighbourhood {z.upper()}", "gc")
        for vl in twin.community.zone(z):
            add(f"villa-{vl.id}", "equipment", vl.name, f"zone-{z}", f"gc.zone-{z}.{vl.id}.", Type=vl.kind, Occupied=vl.occupied, Pool=vl.pool)
    add("ps1", "area", "Pump station PS-1", "gc")
    add("ps1-booster-set", "unit", "Booster set", "ps1")
    add("ps1-tanks", "unit", "Ground tanks", "ps1")
    for i in (1, 2):
        add(f"ps1-tank-{i}", "equipment", f"Ground tank T-{i} (2,500 m³)", "ps1-tanks", f"gc.ps1.tank-{i}.")
    add("ps1-meter", "equipment", "Pump station main meter", "ps1", "gc.ps1.meter.")
    add("ps1-station", "equipment", "Station header and analysers", "ps1-booster-set", None)
    A[-1]["tags"] = [{"role": r, "tag_id": f"gc.ps1.{s}"} for r, s in (("inflow", "inflow"), ("outflow", "outflow"), ("header_pressure", "header-pressure"),
                                                                        ("free_chlorine", "chlorine"), ("turbidity", "turbidity"), ("power", "station-power"),
                                                                        ("energy", "station-energy"), ("tank_low", "tank-low"))]
    add("water", "area", "Water and sewage network", "gc")
    add("water-inlet", "equipment", "Utility inlet bulk meter", "water", "gc.water.inlet.")
    add("sl1", "unit", "Sewage lift station SL-1", "water")
    add("sl1-well", "equipment", "Wet well", "sl1", None)
    A[-1]["tags"] = [{"role": "level", "tag_id": "gc.sl1.wet-well-level"}, {"role": "high_level", "tag_id": "gc.sl1.high-level"}, {"role": "pumped_total", "tag_id": "gc.sl1.pumped-total"}]
    for i in (1, 2):
        add(f"sl1-p{i}", "equipment", f"Sewage pump P-{i}", "sl1", f"gc.sl1.p{i}.")
    add("mv", "area", "11 kV intake", "gc")
    add("mv-intake", "equipment", "Intake feeder", "mv", "gc.mv.intake.")
    for ss, zs in (("ss1", C.T1_ZONES), ("ss2", C.T2_ZONES)):
        add(ss, "area", f"Substation {ss.upper().replace('SS', 'SS-')}", "gc")
        for z in zs:
            add(f"{ss}-feeder-{z}", "equipment", f"LV feeder to neighbourhood {z.upper()}", ss, f"gc.{ss}.feeder-{z}.")
    add("clubhouse", "area", "Clubhouse", "gc")
    add("clubhouse-plant", "unit", "Chiller plant", "clubhouse")
    add("clubhouse-hvac", "unit", "Air handling", "clubhouse")
    for i in range(1, 5):
        add(f"club-ahu-{i}", "equipment", f"AHU-{i}", "clubhouse-hvac", f"gc.clubhouse.ahu-{i}.")
    add("club-pool", "equipment", "Swimming pool plant", "clubhouse", "gc.clubhouse.pool.")
    for i in (1, 2):
        add(f"club-lift-{i}", "equipment", f"Lift L-{i}", "clubhouse", f"gc.clubhouse.lift-{i}.")
    add("club-fire", "equipment", "Fire alarm panel", "clubhouse", "gc.clubhouse.fire-panel.")
    add("club-pv", "equipment", "Roof PV 100 kWp", "clubhouse", "gc.clubhouse.pv-club.")
    add("club-meter", "equipment", "Clubhouse main meter", "clubhouse", "gc.clubhouse.meter.")
    add("club-lighting", "equipment", "Clubhouse lighting", "clubhouse", None)
    A[-1]["tags"] = [{"role": f"zone_{i}_on", "tag_id": f"gc.clubhouse.lighting-zone-{i}.on"} for i in range(1, 5)]
    for b, nm in (("mosque", "Mosque"), ("school", "School")):
        add(b, "area", nm, "gc")
        add(f"{b}-hvac", "equipment", f"{nm} HVAC", b, None)
        A[-1]["tags"] = [{"role": "running", "tag_id": f"gc.{b}.hvac.running"}, {"role": "hall_temperature", "tag_id": f"gc.{b}.hall-temp"}]
        add(f"{b}-meter", "equipment", f"{nm} main meter", b, f"gc.{b}.meter.")
    A.append({"asset_id": "school-pv", "kind": "equipment", "name": "Roof PV 60 kWp", "parent_id": "school", "attrs": {}, "tags": bind("gc.school.pv-school.")})
    A[[a["asset_id"] for a in A].index("school-hvac")]["tags"].append({"role": "occupied", "tag_id": "gc.school.occupied"})
    add("security", "area", "Gates and security", "gc")
    for g in ("gate-1", "gate-2"):
        add(g, "equipment", "Main gate (gate 1)" if g == "gate-1" else "Service gate (gate 2)", "security", f"gc.{g}.")
    add("perimeter", "unit", "Perimeter fence", "security")
    add("perimeter-panel", "equipment", "Intrusion panel", "perimeter", "gc.perimeter.panel.")
    for i in range(1, C.PERIMETER_ZONES + 1):
        add(f"perimeter-zone-{i}", "equipment", f"Fence zone {i}", "perimeter", f"gc.perimeter.zone-{i}.")
    if twin.with_cameras:
        add("cctv", "unit", "CCTV", "security")
        for cid, cname in C.CAMERAS:
            add(cid, "equipment", cname, "cctv", f"gc.cctv.{cid}.")
    add("lighting", "area", "Street lighting", "gc")
    add("lighting-meter", "equipment", "Lighting main meter", "lighting", "gc.lighting.meter.")
    for i in range(1, C.PILLARS + 1):
        add(f"fp{i:02d}", "equipment", f"Feeder pillar FP-{i:02d}", "lighting", f"gc.lighting.fp{i:02d}.")
    add("irrigation", "area", "Irrigation", "gc")
    for i in range(1, C.IRRIGATION_ZONES + 1):
        add(f"irr-zone-{i:02d}", "equipment", f"Irrigation zone {i}", "irrigation", f"gc.irrigation.zone-{i:02d}.")
    for i in range(1, C.SOIL_SENSORS + 1):
        add(f"soil-{i:02d}", "equipment", f"Soil-moisture sensor {i}", "irrigation", f"gc.irrigation.soil-{i:02d}.")
    add("waste", "area", "Waste collection", "gc")
    for i in range(1, C.BINS + 1):
        add(f"bin-{i:02d}", "equipment", f"Waste bin {i}", "waste", f"gc.waste.bin-{i:02d}.")
    add("ev", "area", "EV charging", "gc")
    add("ev-meter", "equipment", "EV chargers meter", "ev", "gc.ev.meter.")
    if twin.with_chargers:
        for did, _, _, kw in C.CHARGERS:
            add(did, "equipment", f"{'DC' if kw > 20 else 'AC'} charger {did.split('-')[-1]} ({kw:g} kW)", "ev", f"gc.ev.{did}.")
    for a in A:                                          # assets without tags of their own keep an empty binding list out
        if "tags" in a and not a["tags"]:
            del a["tags"]
    return A, TEMPLATED


class Pilot:
    def __init__(self, db: str = "sqlite://:memory:", port: int | None = None, cameras: bool = True, chargers: bool = True,
                 admin_password: str = "Opcare@2026", tokens: dict | None = None):
        self.db, self.port = db, port or free_port()
        self.twin = T.Twin(cameras=cameras, chargers=chargers)
        self.admin_password = admin_password
        self.tokens = tokens or {}

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    async def start(self) -> "Pilot":
        import uvicorn
        await self.twin.start()
        self.secrets = pathlib.Path(tempfile.mkdtemp(prefix="gc-secrets-"))
        (self.secrets / "gc-camera-password").write_text("gc-view")
        validator = SchemaValidator(find_schemas())
        os.environ.setdefault("OPCARE_TIMEZONE", C.TZ)          # daily history in the community's local days
        self.bus, self.store = InMemoryBus(), Store(self.db)
        self.platform = Platform(self.store, self.bus, validator, available_types=set(TYPES), secrets_dir=self.secrets)
        await self.platform.start()
        self.agent = LocalAgent(self.bus, load_connectors(TYPES), validator, secrets_dir=self.secrets)
        await self.agent.start()
        self.accounts = Accounts(self.store)
        await self.accounts.ensure_admin("admin", self.admin_password, "Facility manager")
        app = create_app(self.platform, self.tokens, accounts=self.accounts, login_hint={"username": "admin", "password": self.admin_password})
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self._srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        existing = {s["source_id"] for s in await self.store.run(self.store.list_sources)}
        for cfg in self.twin.sources():
            await self.platform.save_source(cfg, "pilot-setup", create=cfg["source_id"] not in existing,
                                            source_id=cfg["source_id"] if cfg["source_id"] in existing else None)
        await asyncio.sleep(0.5)
        self.twin.start_chargers()
        await self.load_assets()
        return self

    async def load_assets(self) -> None:
        svc = AssetService(self.store)
        hierarchy, templated = asset_model(self.twin)
        await svc.import_({"assets": hierarchy, "mode": "replace"}, "pilot-setup")
        tags = sorted(c["tag_id"] for cfg in self.twin.sources() for c in cfg["points"])
        for tid, parent, name, aid, prefix in templated:
            await svc.instantiate(tid, {"parent_id": parent, "items": [{"name": name, "asset_id": aid, "prefix": prefix, "attrs": ATTRS.get(aid, {})}]}, "pilot-setup")
            bound = (await self.store.run(self.store.asset_tags, [aid])).get(aid, [])
            have = {b["tag_id"] for b in bound}
            extra = [{"role": t[len(prefix):].replace("-", "_").replace(".", "_"), "tag_id": t} for t in tags if t.startswith(prefix) and t not in have]
            if extra:                                       # the device's other tags (e.g. breaker status) stay with it as extra roles
                await svc.set_tags(aid, [{"role": b["role"], "tag_id": b["tag_id"]} for b in bound] + extra, "pilot-setup")

    async def stop(self) -> None:
        self.server.should_exit = True
        await asyncio.gather(self._srv, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        await self.twin.stop()
        self.store.close()
