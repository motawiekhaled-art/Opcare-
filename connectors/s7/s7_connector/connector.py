"""Siemens S7 connector (spec OSS-DAQ-CON-001 section 15.22), built on opcare_connector_sdk and Opcare's own S7comm
code (s7.py): no third-party S7 library.

Points address CPU memory by absolute address — data blocks (DB1.DBD0, DB2.DBX4.1), markers (MW10, M0.3), the
input and output process images (IW64, Q0.1), timers (T5) and counters (C3) — with an S7 data type (REAL, INT,
DINT, WORD, BOOL, STRING …), or the CPU's operating mode ({"status": "cpu_state"}). Addresses close together are
read in one request and several requests share one PDU (Read Var with many items).

Read-only (spec 12 and 15.22): Setup Communication, Read Var, Read SZL and List Blocks only; the guard refuses
anything else.
"""
from __future__ import annotations

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard
from opcare_connector_sdk.areas import AreaConnector, AreaError, Item

from . import s7 as S


def tsap(v) -> int | None:
    return None if v in (None, "") else int(str(v).replace(".", "").replace(" ", ""), 16)


DEFAULT_SLOT = {"s7-300": 2, "s7-400": 3, "s7-1200": 1, "s7-1500": 1, "et200": 2}


class S7Connector(AreaConnector):
    type = "s7"
    version = "1.0.0"
    label = "S7"
    gap_units = 32                                   # bytes

    def __init__(self):
        super().__init__()
        self.db_sizes: dict = {}

    def _guard(self) -> ReadOnlyGuard:
        def blocked(request):
            if self.sink:
                self.sink.event("guard.blocked", "critical", f"Blocked S7 {request}", attrs={"request": request})
        return ReadOnlyGuard("s7", ALLOW["s7"], on_block=blocked)

    def make_client(self, d: dict, config: dict) -> S.S7Client:
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 5000) / 1000
        slot = d.get("slot", DEFAULT_SLOT.get(d.get("cpu", ""), 1))
        return S.S7Client(self._guard(), d["host"], d.get("port", S.PORT), d.get("rack", 0), slot, d.get("connection_type", "pg"),
                          tsap(d.get("local_tsap")), tsap(d.get("remote_tsap")), timeout, config["connection"].get("pdu_size", 960))

    def max_units(self, area) -> int:
        return 222 // (2 if area in ("T", "C") else 1)          # before a connection: the smallest S7 PDU (240)

    def parse_address(self, a: dict, data_type: str) -> Item:
        if "status" in a:
            if a["status"] != "cpu_state":
                raise AreaError("ADDR_INVALID", f"status '{a['status']}' is not known (cpu_state)")
            return Item("status", 0, 0, special="cpu_state")
        if "address" not in a:
            raise AreaError("ADDR_INVALID", "give 'address' (e.g. DB1.DBD0) or 'status'")
        ad = S.parse_address(a["address"])
        t = (a.get("type") or S.default_type(ad)).upper()
        n = S.check_type(ad, t, a.get("length"))
        area = ("DB", ad.db) if ad.area == "DB" else ad.area
        return Item(area, ad.byte, n, t, ad.bit, (a.get("length") or 254,) if t == "STRING" else ())

    def check_point(self, p: dict, item: Item) -> str | None:
        if item.kind in ("STRING", "CHAR") and p["data_type"] != "string":
            return f"{item.kind} is text: use data type 'string'"
        if item.special == "cpu_state" and p["data_type"] != "string":
            return "cpu_state is text (RUN, STOP …): use data type 'string'"
        return None

    def extract(self, item: Item, data: bytes, offset: int):
        per = 2 if item.area in ("T", "C") else 1
        raw = data[offset * per:(offset + item.count) * per]
        if len(raw) < (item.count * per if item.kind != "STRING" else 2):
            raise AreaError("OUT_OF_RANGE", "the reply is shorter than the address")
        if item.area == "C":
            return S.bcd(int.from_bytes(raw[:2], "big")) if item.kind == "WORD" else int.from_bytes(raw[:2], "big", signed=item.kind == "INT")
        return S.decode(item.kind, raw, item.bit)

    async def read_special(self, client, item: Item):
        return await client.cpu_state()

    async def read_items(self, client, items):
        if not client.is_open:
            await client.open()                         # the negotiated PDU sets the request sizes
        return await super().read_items(client, items)

    async def test_connection(self, config: dict) -> dict:
        res = await super().test_connection(config)
        for e in res["devices"]:
            d = next(x for x in config["connection"]["devices"] if x["id"] == e["id"])
            if e.get("ok"):
                e["info"]["route"] = (f"TSAP {d['remote_tsap']}" if d.get("remote_tsap") else
                                      f"rack {d.get('rack', 0)} slot {d.get('slot', DEFAULT_SLOT.get(d.get('cpu', ''), 1))}")
        return res

    # ---------------------------------------------------------------- browse
    async def browse(self, args: dict) -> dict:
        """'' -> devices; 'dev' -> CPU status, data blocks, markers, inputs, outputs; 'dev/DB5' -> the DB's words."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        devices = {d["id"]: d for d in cfg["connection"]["devices"]}
        path = str(args.get("path") or "")
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                               "info": {"host": d["host"], **({"cpu": d["cpu"]} if d.get("cpu") else {})}} for d in devices.values()]}
        dev_id, _, rest = path.partition("/")
        d = devices.get(dev_id)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{dev_id}'")

        async def fn(c: S.S7Client):
            if not rest:
                items = await self.probe(c, dev_id, [("CPU operating mode", {"device": dev_id, "status": "cpu_state"}, "string", "RUN / STOP …")])
                try:
                    dbs = await c.list_dbs()
                except AreaError as exc:
                    dbs, note = [], f"the CPU does not list its data blocks ({exc}): type DB addresses by hand"
                else:
                    note = None
                items += [{"path": f"{dev_id}/DB{n}", "name": f"DB{n}", "kind": "folder", "has_children": True, "info": {"type": "data block"}} for n in dbs[:500]]
                items += [{"path": f"{dev_id}/{x}", "name": {"M": "Markers (M)", "I": "Inputs (I)", "Q": "Outputs (Q)"}[x], "kind": "folder", "has_children": True,
                           "info": {"type": "memory area"}} for x in ("M", "I", "Q")]
                return {"items": items, **({"note": note} if note else {})}
            if rest in ("M", "I", "Q"):
                kind, step, n = ("MW", 2, 32) if rest == "M" else (f"{rest}B", 1, 16)
                return {"items": await self.probe(c, dev_id, [(f"{kind}{k * step}", {"device": dev_id, "address": f"{kind}{k * step}", **({"type": "INT"} if rest == "M" else {})},
                                                               "int", "") for k in range(n)])}
            if rest.upper().startswith("DB") and rest[2:].isdigit():
                db = int(rest[2:])
                size = await self._db_size(c, db)
                if size == 0:
                    raise ConnectorError("ADDR_INVALID", f"DB{db} cannot be read (missing, or optimized block access: switch it off in TIA Portal)")
                words = [(f"DB{db}.DBW{k}", {"device": dev_id, "address": f"DB{db}.DBW{k}", "type": "INT"}, "int", "") for k in range(0, min(size, 256) - 1, 2)]
                return {"items": await self.probe(c, dev_id, words), "info": {"size_bytes": size},
                        "note": f"DB{db} has {size} bytes. Shown as INT words; set the type (REAL, DINT, BOOL …) from the DB's layout in TIA Portal / STEP 7"}
            raise ConnectorError("ADDR_INVALID", f"unknown path '{path}'")
        return await self._with_client(d, cfg, fn)

    async def _db_size(self, c: S.S7Client, db: int) -> int:
        """Length of a DB by reading single bytes (an out-of-range read is refused): about 17 short reads."""
        if (c.host, db) in self.db_sizes:
            return self.db_sizes[(c.host, db)]

        async def ok(n: int) -> bool:                    # can byte n-1 be read?
            if n <= 0:
                return True
            r = await self.read_items(c, [({"device": "x", "address": f"DB{db}.DBB{n - 1}"}, "int")])
            return r[0][1] == 192
        lo, hi = 0, 1
        while hi <= 65536 and await ok(hi):
            lo, hi = hi, hi * 2
        hi = min(hi, 65536)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            lo, hi = (mid, hi) if await ok(mid) else (lo, mid)
        self.db_sizes[(c.host, db)] = lo
        return lo
