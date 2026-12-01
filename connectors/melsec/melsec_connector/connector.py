"""Mitsubishi MELSEC connector (spec OSS-DAQ-CON-001 section 15.23), built on opcare_connector_sdk and Opcare's own
MC protocol code (mc.py): no third-party MELSEC library.

Points address devices as in GX Works — D100, D100.F (a bit of a word), M10, X1F, W1A0, R0, ZR20000, TN5, CN3,
SD203 — with a type (INT, DINT, REAL, STRING …; BOOL for bit devices). Devices close together are read in one
Batch Read (up to 960 words); bit devices are read in word units, 16 points per word.

Read-only (spec 12 and 15.23): Batch Read in word units and Read CPU Model only; the guard refuses anything else.
"""
from __future__ import annotations

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard
from opcare_connector_sdk.areas import AreaConnector, AreaError, Item

from . import mc as M

BROWSE = [("D", "INT", 32), ("M", "BOOL", 32), ("X", "BOOL", 32), ("Y", "BOOL", 32), ("W", "INT", 16), ("B", "BOOL", 32), ("R", "INT", 16),
          ("TN", "INT", 16), ("CN", "INT", 16), ("SD", "INT", 0), ("SM", "BOOL", 0)]
SPECIAL = {"SD": [(200, "RUN / STOP switch (0 RUN, 1 STOP)"), (203, "operating status (0 RUN, 2 STOP, 3 PAUSE)"), (0, "latest self-diagnostic error code"),
                  (210, "clock: year"), (211, "clock: month")],
           "SM": [(400, "always ON"), (0, "diagnostic error"), (1, "self-diagnostic error"), (412, "1 s clock")]}


class MelsecConnector(AreaConnector):
    type = "melsec"
    version = "1.0.0"
    label = "MELSEC"
    gap_units = 16

    def _guard(self) -> ReadOnlyGuard:
        def blocked(request):
            if self.sink:
                self.sink.event("guard.blocked", "critical", f"Blocked MC protocol {request}", attrs={"request": request})
        return ReadOnlyGuard("melsec", ALLOW["melsec"], on_block=blocked)

    def make_client(self, d: dict, config: dict) -> M.McClient:
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 3000) / 1000
        return M.McClient(self._guard(), d["host"], d.get("port", 5007), d.get("transport", "tcp"), d.get("network", 0), d.get("station", 0xFF),
                          d.get("module_io", 0x03FF), d.get("module_station", 0), d.get("monitoring_timer", 4), timeout)

    def max_units(self, area) -> int:
        return M.MAX_WORDS * 16 if M.DEVICES[area][2] else M.MAX_WORDS

    def parse_address(self, a: dict, data_type: str) -> Item:
        ad = M.parse_address(a.get("address", ""))
        is_bit = M.DEVICES[ad.device][2]
        t = (a.get("type") or ("BOOL" if is_bit or ad.bit is not None or data_type == "bool" else "INT")).upper()
        n = M.words_for(ad, t, a.get("length"))
        return Item(ad.device, ad.number, n, t, ad.bit)

    def check_point(self, p: dict, item: Item) -> str | None:
        if item.kind == "STRING" and p["data_type"] != "string":
            return "STRING is text: use data type 'string'"
        return None

    def extract(self, item: Item, data: bytes, offset: int):
        if M.DEVICES[item.area][2]:
            return bool(data[offset])
        raw = data[offset * 2:(offset + item.count) * 2]
        if len(raw) < item.count * 2:
            raise AreaError("OUT_OF_RANGE", "the reply is shorter than the address")
        return M.decode(item.kind, raw, item.bit)

    async def browse(self, args: dict) -> dict:
        """'' -> devices; 'plc' -> device types; 'plc/D' -> the first points of that device type with their values."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        devices = {d["id"]: d for d in cfg["connection"]["devices"]}
        path = str(args.get("path") or "")
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True, "info": {"host": d["host"]}}
                              for d in devices.values()]}
        dev_id, _, rest = path.partition("/")
        d = devices.get(dev_id)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{dev_id}'")
        if not rest:
            return {"items": [{"path": f"{dev_id}/{name}", "name": f"{name} · {M.NAMES[name]}", "kind": "folder", "has_children": True,
                               "info": {"type": "bit device" if M.DEVICES[name][2] else "word device"}} for name, _t, _n in BROWSE],
                    "note": "Shows the first points of each device type; add any other device (D2000, M1500, ZR…) by hand"}
        spec = next((b for b in BROWSE if b[0] == rest.upper()), None)
        if spec is None:
            raise ConnectorError("ADDR_INVALID", f"unknown path '{path}'")
        name, t, n = spec
        base = M.DEVICES[name][1]
        fmt = (lambda k: f"{name}{k:X}") if base == 16 else (lambda k: f"{name}{k}")
        if name in SPECIAL:
            cands = [(fmt(k), {"device": dev_id, "address": fmt(k), **({"type": t} if t != "BOOL" else {})}, "bool" if t == "BOOL" else "int", desc)
                     for k, desc in SPECIAL[name]]
        else:
            cands = [(fmt(k), {"device": dev_id, "address": fmt(k), **({"type": t} if t != "BOOL" else {})}, "bool" if t == "BOOL" else "int", "")
                     for k in range(n)]

        async def fn(c):
            return {"items": await self.probe(c, dev_id, cands),
                    **({"note": "Shown as INT; set DINT / REAL for two-word values and STRING for text, from the program's device comments"} if t == "INT" else {})}
        return await self._with_client(d, cfg, fn)
