"""Simulated plant gRPC service with server reflection, for the gRPC connector's tests and the demo (Opcare's own
HTTP/2 + gRPC code in the server role, connectors/grpc). The same service as connectors/grpc/tests/plant.proto:

    service opcare.plant.v1.PlantService {
      rpc GetTank(TankRequest) returns (Tank);                       // unary read
      rpc ListTanks(ListTanksRequest) returns (ListTanksResponse);   // unary read
      rpc StreamReadings(StreamRequest) returns (stream Reading);    // server streaming read
      rpc SetSetpoint(SetpointRequest) returns (SetpointReply);      // a write — the connector must refuse it
      rpc UploadLog(stream LogChunk) returns (UploadReply);          // client streaming — refused
      rpc WatchCommands(stream Reading) returns (stream Reading);    // bidirectional — refused
    }

Reflection: grpc.reflection.v1 and v1alpha (disable with reflection=False). Authentication: `authorization: Bearer
<token>` when a token is set. Every call is recorded in `calls`.
"""
from __future__ import annotations

import asyncio
import math
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("connectors/sdk-python", "connectors/grpc"):
    sys.path.insert(0, str(ROOT / p))

from grpc_connector import grpc as Gr  # noqa: E402
from grpc_connector import protobuf as pb  # noqa: E402
from grpc_connector import reflection as Rf  # noqa: E402

PKG = "opcare.plant.v1"
SVC = f"{PKG}.PlantService"
OPT, REP = 1, 3
STRING, DOUBLE, BOOL, ENUM, MSG, INT64, UINT32, BYTES = 9, 1, 8, 14, 11, 3, 13, 12


def f(name, num, typ, label=OPT, type_name=None):
    return {"name": name, "number": num, "type": typ, "label": label, **({"type_name": type_name} if type_name else {})}


TS = ".google.protobuf.Timestamp"
P = f".{PKG}."
MESSAGES = [
    {"name": "TankRequest", "field": [f("id", 1, STRING)]},
    {"name": "ListTanksRequest", "field": [f("site", 1, STRING)]},
    {"name": "Pump", "field": [f("name", 1, STRING), f("running", 2, BOOL), f("speed_rpm", 3, DOUBLE)]},
    {"name": "Tank", "field": [f("id", 1, STRING), f("level_m", 2, DOUBLE), f("temperature_c", 3, DOUBLE), f("status", 4, ENUM, OPT, P + "Status"),
                               f("updated", 5, MSG, OPT, TS), f("alarms", 6, STRING, REP), f("pumps", 7, MSG, REP, P + "Pump"),
                               f("analog", 8, MSG, REP, P + "Tank.AnalogEntry"), f("cycles", 9, INT64)],
     "nested_type": [{"name": "AnalogEntry", "field": [f("key", 1, STRING), f("value", 2, DOUBLE)], "options": {"map_entry": True}}]},
    {"name": "ListTanksResponse", "field": [f("tanks", 1, MSG, REP, P + "Tank")]},
    {"name": "StreamRequest", "field": [f("tank_id", 1, STRING), f("interval_ms", 2, UINT32)]},
    {"name": "Reading", "field": [f("tank_id", 1, STRING), f("level_m", 2, DOUBLE), f("time", 3, MSG, OPT, TS)]},
    {"name": "SetpointRequest", "field": [f("tank_id", 1, STRING), f("level_m", 2, DOUBLE)]},
    {"name": "SetpointReply", "field": [f("accepted", 1, BOOL)]},
    {"name": "LogChunk", "field": [f("data", 1, BYTES)]},
    {"name": "UploadReply", "field": [f("bytes", 1, UINT32)]},
]
ENUMS = [{"name": "Status", "value": [{"name": "STATUS_UNKNOWN", "number": 0}, {"name": "FILLING", "number": 1},
                                      {"name": "DRAINING", "number": 2}, {"name": "IDLE", "number": 3}]}]


def m(name, i, o, cs=False, ss=False):
    return {"name": name, "input_type": P + i, "output_type": P + o, "client_streaming": cs, "server_streaming": ss}


SERVICE = {"name": "PlantService", "method": [m("GetTank", "TankRequest", "Tank"), m("ListTanks", "ListTanksRequest", "ListTanksResponse"),
                                              m("StreamReadings", "StreamRequest", "Reading", ss=True), m("SetSetpoint", "SetpointRequest", "SetpointReply"),
                                              m("UploadLog", "LogChunk", "UploadReply", cs=True), m("WatchCommands", "Reading", "Reading", True, True)]}
FILES = {
    "google/protobuf/timestamp.proto": pb.file_descriptor("google/protobuf/timestamp.proto", "google.protobuf",
                                                          [{"name": "Timestamp", "field": [f("seconds", 1, INT64), f("nanos", 2, 5)]}], []),
    "opcare/plant/v1/plant.proto": pb.file_descriptor("opcare/plant/v1/plant.proto", PKG, MESSAGES, [SERVICE], ENUMS,
                                                      ["google/protobuf/timestamp.proto"]),
}
REG = pb.Registry()
for _raw in FILES.values():
    REG.add_file_descriptor(_raw)


class PlantService:
    def __init__(self, token: str | None = "plant-token", reflection: bool = True, tanks: int = 3):
        self.token, self.reflection, self.n = token, reflection, tanks
        self.t0 = time.time()
        self.calls: list[str] = []
        self.server: Gr.Server | None = None
        self.port = 0

    def tank(self, tid: str) -> dict:
        try:
            i = int(tid.rsplit("-", 1)[1])
        except (IndexError, ValueError):
            raise Gr.GrpcError(5, f"no tank {tid}") from None
        if not 1 <= i <= self.n:
            raise Gr.GrpcError(5, f"no tank {tid}")
        t = time.time() - self.t0
        level = round(4 + 2 * math.sin(t / 20 + i), 3)
        return {"id": tid, "level_m": level, "temperature_c": round(21 + i + math.sin(t / 30), 2),
                "status": ["FILLING", "DRAINING", "IDLE"][(i + int(t // 30)) % 3], "updated": _iso(time.time()),
                "alarms": ["HIGH_LEVEL"] if level > 5.8 else [], "pumps": [{"name": f"P-{i}01", "running": True, "speed_rpm": 1450.0},
                                                                            {"name": f"P-{i}02", "running": False}],
                "analog": {"ph": 7.2, "turbidity_ntu": round(1.5 + 0.1 * i, 2)}, "cycles": 1000 * i + int(t)}

    def _auth(self, hdrs: dict):
        if self.token is None or hdrs.get(":path", "").startswith("/grpc.reflection."):
            return 0
        return 0 if hdrs.get("authorization") == f"Bearer {self.token}" else 16

    async def _one(self, requests, name):
        out = None
        async for r in requests:
            out = REG.decode(P + name, r)
        return out or {}

    async def get_tank(self, requests, ctx):
        req = await self._one(requests, "TankRequest")
        self.calls.append("GetTank")
        yield REG.encode(P + "Tank", self.tank(req.get("id", "")))

    async def list_tanks(self, requests, ctx):
        await self._one(requests, "ListTanksRequest")
        self.calls.append("ListTanks")
        yield REG.encode(P + "ListTanksResponse", {"tanks": [self.tank(f"TK-{i}") for i in range(1, self.n + 1)]})

    async def stream_readings(self, requests, ctx):
        req = await self._one(requests, "StreamRequest")
        self.calls.append("StreamReadings")
        tid = req.get("tank_id") or "TK-1"
        self.tank(tid)
        while True:
            yield REG.encode(P + "Reading", {"tank_id": tid, "level_m": self.tank(tid)["level_m"], "time": _iso(time.time())})
            await asyncio.sleep((req.get("interval_ms") or 500) / 1000)

    async def set_setpoint(self, requests, ctx):
        await self._one(requests, "SetpointRequest")
        self.calls.append("SetSetpoint")
        yield REG.encode(P + "SetpointReply", {"accepted": True})

    async def upload_log(self, requests, ctx):
        n = 0
        async for r in requests:
            n += len(r)
        self.calls.append("UploadLog")
        yield REG.encode(P + "UploadReply", {"bytes": n})

    async def watch_commands(self, requests, ctx):
        self.calls.append("WatchCommands")
        async for r in requests:
            yield r

    async def start(self, host: str = "127.0.0.1", port: int = 0, ssl_ctx=None) -> "PlantService":
        h = {f"/{SVC}/GetTank": self.get_tank, f"/{SVC}/ListTanks": self.list_tanks, f"/{SVC}/StreamReadings": self.stream_readings,
             f"/{SVC}/SetSetpoint": self.set_setpoint, f"/{SVC}/UploadLog": self.upload_log, f"/{SVC}/WatchCommands": self.watch_commands}
        if self.reflection:
            h.update(Rf.handlers(FILES, [SVC]))
        self.server = await Gr.Server(h, check=self._auth).start(host, port, ssl_ctx)
        self.port = self.server.port
        return self

    def stop(self) -> None:
        if self.server:
            self.server.stop()


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int((t % 1) * 1000):03d}Z"


if __name__ == "__main__":
    async def _main():
        s = await PlantService().start("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 50051)
        print(f"plant gRPC service on :{s.port} (Bearer plant-token; reflection on)")
        await asyncio.Event().wait()
    asyncio.run(_main())
