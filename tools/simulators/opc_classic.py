"""A simulated OPC Classic server pair (DA 2.05/3.0 and HDA 1.20) behind the backend interface of
connectors/opcda/opcda_connector/backend.py, for tests and the demo on computers without COM.

The real COM path is tested on Windows in CI against the OPC Foundation's test server (OPC-Classic-CoreComponents,
MIT); this simulator lets the connector's own logic (groups, qualities, history back-fill, browse, errors) be tested
everywhere.

    OpcdaConnector(backend_factory=lambda conn, guard: SimBackend(conn, guard, plant))
"""
from __future__ import annotations

import datetime as dt
import math
import time

from opcare_connector_sdk import ConnectorError

PROGID, HDA_PROGID = "Opcare.Sim.DA.1", "Opcare.Sim.HDA.1"


def _plant(t: float) -> dict:
    return {
        "Plant.Separator.PT101.PV": round(42.5 + 1.2 * math.sin(t / 40), 3),
        "Plant.Separator.LT102.PV": round(55.0 + 4 * math.sin(t / 90), 2),
        "Plant.Separator.TT103.PV": round(68.4 + 0.8 * math.sin(t / 60), 2),
        "Plant.Compressor.K201.Speed": round(9450 + 60 * math.sin(t / 25), 1),
        "Plant.Compressor.K201.Running": True,
        "Plant.Compressor.K201.Alarm": int(t // 300) % 7 == 0,
        "Plant.Export.FT301.Total": round(1.25e6 + t % 1e6 * 0.9, 1),
        "Plant.Export.FT301.Status": "NORMAL",
        "Simulation.Random.Real8": round(50 + 30 * math.sin(t / 7), 4),
        "Simulation.Bad.Sensor": 0.0,
    }


ACCESS = {"Plant.Export.FT301.Status": 2}             # write-only: the connector must not read it
UNITS = {"Plant.Separator.PT101.PV": "bar", "Plant.Separator.LT102.PV": "%", "Plant.Separator.TT103.PV": "°C",
         "Plant.Compressor.K201.Speed": "rpm", "Plant.Export.FT301.Total": "m³"}
HDA_STEP = 10.0


class Plant:
    """Shared state of the simulated servers (and a record of every call made to them)."""

    def __init__(self):
        self.calls: list[str] = []
        self.down = False
        self.hda_down = False
        self.connections = 0

    def values(self, t: float | None = None) -> dict:
        return _plant(time.time() if t is None else t)


class SimBackend:
    def __init__(self, conn: dict, guard, plant: Plant):
        self.conn, self.guard, self.plant = conn, guard, plant
        self.handles: dict[int, str] = {}
        self.hda: dict[int, str] = {}
        self.connected = False

    def _check(self, op: str) -> None:
        self.guard.check(op)
        self.plant.calls.append(op)
        if self.plant.down and op.startswith(("CONNECT", "STATUS", "ADD", "SYNC", "BROWSE", "PROP")):
            raise ConnectorError("CONN_CLOSED", "the RPC server is unavailable")

    # -------------------------------------------------------------- DA
    def da_connect(self, update_ms: int) -> dict:
        self._check("CONNECT")
        if (self.conn.get("server_progid") or "") != PROGID and not self.conn.get("server_clsid"):
            raise ConnectorError("CONN_REFUSED", f"cannot start {self.conn.get('server_progid')}: class not registered (server not installed)")
        self.plant.connections += 1
        self.connected = True
        self._check("ADD_GROUP")
        return {**self.da_status(), "revised_update_ms": max(update_ms, 100)}

    def da_status(self) -> dict:
        self._check("STATUS")
        return {"state": "running", "vendor": "Opcare simulated OPC DA server", "version": "3.0.1", "groups": 1,
                "start_time": "2026-12-01T00:00:00+00:00", "current_time": dt.datetime.now(dt.timezone.utc).isoformat()}

    def da_add(self, items):
        self._check("ADD_ITEMS")
        names = _plant(0)
        out = []
        for item, _path in items:
            if item not in names:
                out.append((None, "unknown item id", 0, 0))
                continue
            h = len(self.handles) + 1
            self.handles[h] = item
            v = names[item]
            vt = 11 if isinstance(v, bool) else 3 if isinstance(v, int) else 8 if isinstance(v, str) else 5
            out.append((h, None, vt, ACCESS.get(item, 3)))
        return out

    def da_read(self, handles, device=False):
        self._check("SYNC_READ")
        now = time.time()
        vals = _plant(now)
        ts = dt.datetime.fromtimestamp(now - (0 if device else now % 1), dt.timezone.utc)
        out = []
        for h in handles:
            item = self.handles.get(h)
            if item is None:
                out.append((None, 0, None, "invalid handle"))
            elif item == "Simulation.Bad.Sensor":
                out.append((0.0, 0x10, ts, None))                       # BAD, sensor failure
            else:
                out.append((vals[item], 0xC0, ts, None))
        return out

    def da_browse(self, path):
        self._check("BROWSE")
        items = sorted(_plant(0))
        depth = len(path)
        pref = ".".join(path) + "." if path else ""
        under = [i for i in items if i.startswith(pref)]
        branches = sorted({i[len(pref):].split(".")[0] for i in under if i[len(pref):].count(".") >= 1})
        leaves = [(i[len(pref):], i) for i in under if "." not in i[len(pref):]]
        if depth and not under:
            raise ConnectorError("POINT_NOT_FOUND", f"browse {'/'.join(path)}: no such branch")
        return {"branches": branches, "leaves": leaves}

    def da_properties(self, item_id):
        self._check("PROPERTIES")
        return {"unit": UNITS[item_id]} if item_id in UNITS else {}

    # -------------------------------------------------------------- HDA
    def hda_connect(self) -> dict:
        self._check("HDA_CONNECT")
        if self.plant.hda_down:
            raise ConnectorError("CONN_REFUSED", "cannot start the historian: the RPC server is unavailable")
        if (self.conn.get("hda_progid") or "") != HDA_PROGID and not self.conn.get("hda_clsid"):
            raise ConnectorError("CONN_REFUSED", f"cannot start {self.conn.get('hda_progid')}: class not registered (server not installed)")
        self._check("HDA_STATUS")
        return {"state": "up", "version": "1.20.0", "max_return_values": 500, "vendor": "Opcare simulated OPC HDA server", "status": "OK"}

    def hda_handles(self, item_ids):
        self._check("HDA_HANDLES")
        names = _plant(0)
        out = []
        for i in item_ids:
            if i in names and not isinstance(names[i], str):
                h = len(self.hda) + 1
                self.hda[h] = i
                out.append((h, None))
            else:
                out.append((None, "unknown item id"))
        return out

    def hda_read_raw(self, handles, start, end, max_values):
        self._check("HDA_READ_RAW")
        if self.plant.hda_down:
            raise ConnectorError("CONN_CLOSED", "the historian disconnected")
        out = []
        max_values = min(max_values or 500, 500)
        for h in handles:
            item = self.hda.get(h)
            if item is None:
                out.append(([], "invalid handle", False))
                continue
            t = math.ceil(start.timestamp() / HDA_STEP) * HDA_STEP
            rows = []
            while t <= end.timestamp() and len(rows) < max_values:
                v = _plant(t)[item]
                rows.append((dt.datetime.fromtimestamp(t, dt.timezone.utc), float(v) if not isinstance(v, bool) else v, 0x000400C0))
                t += HDA_STEP
            more = t <= end.timestamp()
            out.append((rows, None if rows else "no data in the interval", more))
        return out

    def hda_browse(self, path):
        self._check("HDA_BROWSE")
        tree = self.da_browse(path)
        self.plant.calls.pop()                                          # not a DA call
        return {"branches": tree["branches"], "leaves": [(n, i) for n, i in tree["leaves"] if not isinstance(_plant(0)[i], str)]}

    def close(self) -> None:
        if self.connected:
            self.plant.calls.append("REMOVE_GROUP")
        self.connected = False
