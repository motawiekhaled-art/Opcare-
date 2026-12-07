"""Simulated gNMI target for the gRPC connector's tests and the demo (Opcare's own HTTP/2 + gRPC code in the server
role, connectors/grpc): a data-centre / plant-network switch with OpenConfig-style paths.

    /interfaces/interface[name=Ethernet1..4]/state/{oper-status, admin-status, counters/in-octets, out-octets,
                                                    in-pkts, out-pkts, in-errors, in-discards}
    /system/state/hostname, /system/memory/state/{physical, used}, /system/cpus/cpu[index=0]/state/total/instant
    /components/component[name=PSU1|Chassis]/state/{temperature/instant, oper-status}

Capabilities, Get (JSON_IETF containers or scalar leaves) and Subscribe (STREAM with SAMPLE / ON_CHANGE /
TARGET_DEFINED, ONCE and POLL) are served; Set answers PERMISSION_DENIED and is recorded in `set_calls` (the connector
must never call it). Authentication: gNMI-style `username` / `password` metadata when `password` is set.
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

from grpc_connector import gnmi as N  # noqa: E402
from grpc_connector import grpc as Gr  # noqa: E402

M = ".gnmi."
IFACES = ["Ethernet1", "Ethernet2", "Ethernet3", "Ethernet4"]


class GnmiTarget:
    def __init__(self, username: str = "admin", password: str | None = "gnmi-pass", rate_bps: float = 8e6):
        self.username, self.password, self.rate = username, password, rate_bps
        self.t0 = time.time()
        self.down: set[str] = {"Ethernet4"}
        self.set_calls = 0
        self.subscribes: list[dict] = []
        self.gets = 0
        self.server: Gr.Server | None = None
        self.port = 0

    # ---------------------------------------------------------------- the data
    def state(self) -> dict:
        t = time.time() - self.t0
        ifs = []
        for i, n in enumerate(IFACES):
            up = n not in self.down
            octets = int(1_000_000 * (i + 1) + (self.rate / 8) * (i + 1) * t) if up else 1_000_000 * (i + 1)
            ifs.append({"name": n, "state": {"name": n, "admin-status": "UP", "oper-status": "UP" if up else "DOWN",
                                              "counters": {"in-octets": octets, "out-octets": octets // 2, "in-pkts": octets // 800,
                                                           "out-pkts": octets // 1600, "in-errors": 3 * i, "in-discards": i}}})
        return {"interfaces": {"interface": ifs},
                "system": {"state": {"hostname": "opcare-leaf-1"}, "memory": {"state": {"physical": 8589934592, "used": 3221225472 + int(1e6 * math.sin(t))}},
                           "cpus": {"cpu": [{"index": 0, "state": {"total": {"instant": round(17 + 5 * math.sin(t / 5), 1)}}}]}},
                "components": {"component": [{"name": "PSU1", "state": {"temperature": {"instant": round(41.5 + math.sin(t / 7), 1)}, "oper-status": "ACTIVE"}},
                                             {"name": "Chassis", "state": {"temperature": {"instant": round(36 + math.sin(t / 9), 1)}, "oper-status": "ACTIVE"}}]}}

    def leaves(self) -> dict[str, object]:
        return dict(N.leaves("", self.state()))

    def select(self, path: str) -> dict[str, object]:
        """Leaves at or under a path text (keys must match; a key '*' or a missing key matches all)."""
        want = N.parse_path(path)["elem"]
        out = {}
        for p, v in self.leaves().items():
            have = N.parse_path(p)["elem"]
            if len(have) < len(want):
                continue
            if all(h["name"] == w["name"] and all((h.get("key") or {}).get(k) == x or x == "*" for k, x in (w.get("key") or {}).items())
                   for h, w in zip(have, want)):
                out[p] = v
        return out

    # ---------------------------------------------------------------- service
    def _auth(self, hdrs: dict):
        if self.password is None:
            return 0
        return 0 if hdrs.get("username") == self.username and hdrs.get("password") == self.password else 16

    async def capabilities(self, requests, ctx):
        async for _ in requests:
            break
        yield N.G.encode(M + "CapabilityResponse", {"supported_models": [
            {"name": "openconfig-interfaces", "organization": "OpenConfig working group", "version": "3.0.0"},
            {"name": "openconfig-system", "organization": "OpenConfig working group", "version": "1.0.0"},
            {"name": "openconfig-platform", "organization": "OpenConfig working group", "version": "0.24.0"}],
            "supported_encodings": ["JSON", "JSON_IETF", "PROTO"], "gNMI_version": "0.10.0"})

    def _notification(self, paths: list[str], prefix: str = "", scalars: bool = True) -> dict:
        ups = []
        for full in paths:
            for p, v in self.select(prefix.rstrip("/") + full if prefix else full).items():
                rel = p[len(prefix.rstrip("/")):] if prefix else p
                ups.append({"path": N.parse_path(rel), "val": N.typed(v)})
        return {"timestamp": time.time_ns(), **({"prefix": N.parse_path(prefix)} if prefix else {}), "update": ups}

    async def get(self, requests, ctx):
        req = None
        async for r in requests:
            req = N.G.decode(M + "GetRequest", r)
        self.gets += 1
        prefix = N.path_text(req.get("prefix")) if req.get("prefix") else ""
        notes = []
        for p in req.get("path", []):
            text = N.path_text(p)
            sel = self.select((prefix.rstrip("/") if prefix != "/" else "") + text)
            if not sel:
                raise Gr.GrpcError(5, f"path {text} not found")
            if len(sel) == 1 and next(iter(sel)) == (prefix.rstrip("/") if prefix != "/" else "") + text:
                notes.append(self._notification([text], prefix if prefix != "/" else ""))
            else:                                            # a container: one JSON_IETF value
                tree = _subtree(self.state(), N.parse_path((prefix.rstrip("/") if prefix != "/" else "") + text)["elem"])
                notes.append({"timestamp": time.time_ns(), "update": [{"path": p, "val": {"json_ietf_val": __import__("json").dumps(tree).encode()}}]})
        yield N.G.encode(M + "GetResponse", {"notification": notes})

    async def subscribe(self, requests, ctx):
        it = requests.__aiter__()
        first = await it.__anext__()
        sl = N.G.decode(M + "SubscribeRequest", first).get("subscribe") or {}
        self.subscribes.append(sl)
        prefix = N.path_text(sl.get("prefix")) if sl.get("prefix") else ""
        prefix = "" if prefix == "/" else prefix
        subs = [(N.path_text(s.get("path")), s.get("mode", "TARGET_DEFINED"), (s.get("sample_interval") or 0) / 1e9) for s in sl.get("subscription", [])]
        for p, _, _ in subs:
            if not self.select(prefix + p):
                raise Gr.GrpcError(5, f"path {p} not found")

        def resp(note):
            return N.G.encode(M + "SubscribeResponse", {"update": note})
        yield resp(self._notification([p for p, _, _ in subs], prefix))
        yield N.G.encode(M + "SubscribeResponse", {"sync_response": True})
        mode = sl.get("mode", "STREAM")
        if mode == "ONCE":
            return
        if mode == "POLL":
            async for r in it:
                if "poll" in N.G.decode(M + "SubscribeRequest", r):
                    yield resp(self._notification([p for p, _, _ in subs], prefix))
                    yield N.G.encode(M + "SubscribeResponse", {"sync_response": True})
            return
        due = {p: time.monotonic() + (iv or 1.0) for p, m, iv in subs if m != "ON_CHANGE"}
        last = {p: self.select(prefix + p) for p, m, _ in subs if m == "ON_CHANGE"}
        while True:
            await asyncio.sleep(0.1)
            now = time.monotonic()
            for p, m, iv in subs:
                if m == "ON_CHANGE":
                    cur = self.select(prefix + p)
                    changed = [k for k, v in cur.items() if last[p].get(k) != v]
                    if changed:
                        last[p] = cur
                        yield resp({"timestamp": time.time_ns(), "update": [{"path": N.parse_path(k), "val": N.typed(cur[k])} for k in changed]})
                elif now >= due[p]:
                    due[p] = now + (iv or 1.0)
                    yield resp(self._notification([p], prefix))

    async def set(self, requests, ctx):
        self.set_calls += 1
        async for _ in requests:
            pass
        raise Gr.GrpcError(7, "this target is read-only for Opcare")
        yield b""                                            # noqa: unreachable — makes this an async generator

    async def start(self, host: str = "127.0.0.1", port: int = 0, ssl_ctx=None) -> "GnmiTarget":
        h = {f"/{N.SERVICE}/Capabilities": self.capabilities, f"/{N.SERVICE}/Get": self.get, f"/{N.SERVICE}/Subscribe": self.subscribe,
             f"/{N.SERVICE}/Set": self.set}
        self.server = await Gr.Server(h, check=self._auth).start(host, port, ssl_ctx)
        self.port = self.server.port
        return self

    def stop(self) -> None:
        if self.server:
            self.server.stop()


def _subtree(tree, elems):
    cur = tree
    for e in elems:
        if isinstance(cur, dict) and e["name"] in cur:
            cur = cur[e["name"]]
        else:
            return None
        if isinstance(cur, list) and e.get("key"):
            k, v = next(iter(e["key"].items()))
            cur = next((x for x in cur if str(x.get(k)) == v), None)
    return cur


if __name__ == "__main__":
    async def _main():
        t = await GnmiTarget().start("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 57400)
        print(f"gNMI target on :{t.port} (admin / gnmi-pass)")
        await asyncio.Event().wait()
    asyncio.run(_main())
