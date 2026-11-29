"""Omron FINS connector (spec OSS-DAQ-CON-001 section 15.24), built on opcare_connector_sdk and Opcare's own FINS
code (fins.py): no third-party FINS library.

Points address PLC memory as in CX-Programmer / Sysmac Studio — D100, CIO10, CIO0.05, W5, H20.1, A262, E0_100 —
with a type (INT, DINT, REAL, BCD, STRING …; BOOL for a bit), or the CPU's operating mode ({"status": "run_mode"}).
Words close together are read with one Memory Area Read (up to 990 words).

Read-only (spec 12 and 15.24): Memory Area Read, Controller Data Read and Controller Status Read only (and the
FINS/TCP node address request); the guard refuses anything else.
"""
from __future__ import annotations

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard
from opcare_connector_sdk.areas import AreaConnector, AreaError, Item

from . import fins as F

BROWSE = [("D", 32), ("CIO", 16), ("W", 16), ("H", 16), ("A", 0), ("E0", 16)]
SPECIAL_A = [(262, "maximum cycle time (0.1 ms)"), (264, "present cycle time (0.1 ms)"), (351, "clock: minutes / seconds (BCD)"),
             (400, "error code"), (402, "error flags")]


class FinsConnector(AreaConnector):
    type = "fins"
    version = "1.0.0"
    label = "FINS"
    gap_units = 16

    def _guard(self) -> ReadOnlyGuard:
        def blocked(request):
            if self.sink:
                self.sink.event("guard.blocked", "critical", f"Blocked FINS {request}", attrs={"request": request})
        return ReadOnlyGuard("fins", ALLOW["fins"], on_block=blocked)

    def make_client(self, d: dict, config: dict) -> F.FinsClient:
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 2000) / 1000
        return F.FinsClient(self._guard(), d["host"], d.get("port", F.PORT), d.get("transport", "udp"), d.get("dest_net", 0), d.get("dest_node"),
                            d.get("dest_unit", 0), d.get("src_net", 0), d.get("src_node"), timeout)

    def max_units(self, area) -> int:
        return F.MAX_WORDS

    def parse_address(self, a: dict, data_type: str) -> Item:
        if "status" in a:
            if a["status"] != "run_mode":
                raise AreaError("ADDR_INVALID", f"status '{a['status']}' is not known (run_mode)")
            return Item("status", 0, 0, special="run_mode")
        if "address" not in a:
            raise AreaError("ADDR_INVALID", "give 'address' (e.g. D100) or 'status'")
        ad = F.parse_address(a["address"])
        t = (a.get("type") or ("BOOL" if ad.bit is not None else "INT")).upper()
        return Item(ad.area, ad.word, F.words_for(ad, t, a.get("length")), t, ad.bit)

    def check_point(self, p: dict, item: Item) -> str | None:
        if (item.kind == "STRING" or item.special) and p["data_type"] != "string":
            return f"{item.kind or item.special} is text: use data type 'string'"
        return None

    def extract(self, item: Item, data: bytes, offset: int):
        raw = data[offset * 2:(offset + item.count) * 2]
        if len(raw) < item.count * 2:
            raise AreaError("OUT_OF_RANGE", "the reply is shorter than the address")
        return F.decode(item.kind, raw, item.bit)

    async def read_special(self, client, item: Item):
        return await client.run_mode()

    async def browse(self, args: dict) -> dict:
        """'' -> devices; 'plc' -> run mode and memory areas; 'plc/D' -> the first words of that area with their values."""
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

        async def fn(c):
            if not rest:
                items = await self.probe(c, dev_id, [("Operating mode", {"device": dev_id, "status": "run_mode"}, "string", "PROGRAM / MONITOR / RUN")])
                items += [{"path": f"{dev_id}/{a}", "name": f"{a} · {F.AREA_NAMES.get(a, 'extended data memory bank ' + a[1:])}", "kind": "folder",
                           "has_children": True, "info": {"type": "memory area"}} for a, _n in BROWSE]
                return {"items": items, "note": "Shows the first words of each area; add any other address (D2000, CIO100.07 …) by hand"}
            spec = next((b for b in BROWSE if b[0] == rest.upper()), None)
            if spec is None:
                raise ConnectorError("ADDR_INVALID", f"unknown path '{path}'")
            area, n = spec
            prefix = "E0_" if area == "E0" else area
            cands = ([(f"A{k}", {"device": dev_id, "address": f"A{k}"}, "int", desc) for k, desc in SPECIAL_A] if area == "A" else
                     [(f"{prefix}{k}", {"device": dev_id, "address": f"{prefix}{k}"}, "int", "") for k in range(n)])
            return {"items": await self.probe(c, dev_id, cands),
                    "note": "Shown as INT words; set DINT / REAL (two words, lowest first), BCD, STRING or a bit (D100.03) from the program's symbols"}
        return await self._with_client(d, cfg, fn)
