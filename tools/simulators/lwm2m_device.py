"""Simulated LwM2M client device (an NB-IoT water meter with sensors), over UDP or DTLS 1.2 PSK, for tests and the demo.

It registers with an LwM2M server (POST /rd), sends updates every lifetime / 2, de-registers on stop, and answers:
  Read          text/plain (single resource), SenML JSON (LwM2M 1.1 only), TLV (any level); other formats 4.06
  Observe       notifications every second while observed
  Discover      Accept application/link-format: the resources of an object or instance
  anything else 4.05 Method Not Allowed (recorded)
Objects: /1/0 server, /3/0 device, /4/0 connectivity, /6/0 location, /3303/0 and /3303/1 temperature, /3304/0 humidity,
/3200/0 digital input, /3331/0 energy. Every request is recorded in `requests` as (method, path, accept) so tests can
check that only GET arrived. Its CoAP and TLV encoding are written separately from the connector's.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "connectors/sdk-python"))
from coap_device import _enc_opts, _opts, _uint  # noqa: E402
from opcare_connector_sdk.dtls import DtlsClient  # noqa: E402

# (object, instance, resource) -> type; multiple resources map to {instance: value}
TYPES = {3: {0: "s", 1: "s", 2: "s", 3: "s", 7: "i", 9: "i", 10: "i", 13: "t", 16: "s", 17: "s", 20: "i"}, 1: {0: "i", 1: "i", 7: "s"},
         4: {0: "i", 2: "i", 3: "i", 4: "s", 8: "i"}, 6: {0: "f", 1: "f", 2: "f", 5: "t"},
         3303: {5700: "f", 5701: "s", 5601: "f", 5602: "f"}, 3304: {5700: "f", 5701: "s"}, 3200: {5500: "b", 5501: "i"}, 3331: {5805: "f", 5701: "s"}}


class Lwm2mDevice:
    def __init__(self, server: tuple[str, int], endpoint: str = "urn:imei:356938035643809", psk: tuple[bytes, bytes] | None = None,
                 version: str = "1.1", lifetime: int = 300, binding: str = "U"):
        self.server, self.endpoint, self.psk, self.version, self.lifetime, self.binding = server, endpoint, psk, version, lifetime, binding
        self.t0 = time.time()
        self.requests: list[tuple[int, str, int | None]] = []
        self.observers: dict[str, dict] = {}
        self.reg_location = ""
        self.registered = asyncio.Event()
        self.transport = None
        self.dtls: DtlsClient | None = None
        self.tasks: list[asyncio.Task] = []
        self.mid = 4000
        self.pending: dict[int, asyncio.Future] = {}
        self.objects = [(1, 0), (3, 0), (4, 0), (6, 0), (3303, 0), (3303, 1), (3304, 0), (3200, 0), (3331, 0)]

    # ---------------------------------------------------------------- the data
    def resources(self, obj: int, inst: int) -> dict:
        t = time.time() - self.t0
        if obj == 3:
            return {0: "Opcare Labs", 1: "LW-NB100", 2: "WM-2026-004117", 3: "1.4.2", 7: {0: 3700, 1: 5000}, 9: max(0, 98 - int(t / 600)),
                    10: 412, 13: int(time.time()), 16: self.binding, 17: "Water meter", 20: 0}
        if obj == 1:
            return {0: 101, 1: self.lifetime, 7: self.binding}
        if obj == 4:
            return {0: 6, 2: -87 + int(3 * math.sin(t / 40)), 3: 22, 4: {0: "10.120.4.17"}, 8: 40117}
        if obj == 6:
            return {0: 30.0444, 1: 31.2357, 2: 23.0, 5: int(time.time())}
        if obj == 3303:
            v = (21.5 if inst == 0 else 8.5) + 1.5 * math.sin(t / 20)
            return {5700: round(v, 2), 5701: "Cel", 5601: 19.8, 5602: 24.1}
        if obj == 3304:
            return {5700: round(48 + 4 * math.sin(t / 30), 1), 5701: "%RH"}
        if obj == 3200:
            return {5500: int(t / 5) % 2 == 0, 5501: 117 + int(t / 5)}
        if obj == 3331:
            return {5805: round(152340.0 + t * 0.25, 2), 5701: "Wh"}
        return {}

    # ---------------------------------------------------------------- encodings
    @staticmethod
    def tlv(kind: int, ident: int, value: bytes) -> bytes:
        t = kind << 6 | (0x20 if ident > 255 else 0)
        ln = len(value)
        if ln < 8:
            t |= ln
            lb = b""
        elif ln < 256:
            t |= 0x08
            lb = bytes([ln])
        else:
            t |= 0x10
            lb = struct.pack(">H", ln)
        return bytes([t]) + (struct.pack(">H", ident) if ident > 255 else bytes([ident])) + lb + value

    @staticmethod
    def raw(typ: str, v) -> bytes:
        if typ == "s":
            return str(v).encode()
        if typ == "f":
            return struct.pack(">d", v)
        if typ == "b":
            return b"\x01" if v else b"\x00"
        n = int(v)
        for size in (1, 2, 4, 8):
            if -(1 << (8 * size - 1)) <= n < 1 << (8 * size - 1):
                return n.to_bytes(size, "big", signed=True)
        return n.to_bytes(8, "big", signed=True)

    def tlv_resources(self, obj: int, res: dict) -> bytes:
        out = b""
        for rid, v in res.items():
            typ = TYPES[obj][rid]
            if isinstance(v, dict):
                out += self.tlv(2, rid, b"".join(self.tlv(1, k, self.raw(typ, x)) for k, x in v.items()))
            else:
                out += self.tlv(3, rid, self.raw(typ, v))
        return out

    def read(self, parts: list[int], accept: int | None) -> tuple[int, int, bytes]:
        """-> (code, content format, payload)."""
        obj = parts[0]
        insts = [i for o, i in self.objects if o == obj]
        if not insts or (len(parts) >= 2 and parts[1] not in insts):
            return 0x84, 0, b""
        if len(parts) >= 3 and parts[2] not in self.resources(obj, parts[1]):
            return 0x84, 0, b""
        if accept == 40:                                             # Discover
            links = [f"</{obj}/{i}>" for i in insts] if len(parts) == 1 else [f"</{obj}/{parts[1]}>"]
            links += [f"</{obj}/{parts[1] if len(parts) > 1 else insts[0]}/{r}>" for r in self.resources(obj, parts[1] if len(parts) > 1 else insts[0])]
            return 0x45, 40, ",".join(links).encode()
        if accept in (None, 0) and len(parts) >= 3:
            v = self.resources(obj, parts[1])[parts[2]]
            if isinstance(v, dict):
                if len(parts) == 4:
                    v = v.get(parts[3])
                else:
                    return 0x86, 0, b""                              # a multiple resource has no text form
            text = ("1" if v else "0") if isinstance(v, bool) else str(v)
            return 0x45, 0, text.encode()
        if accept == 110 and self.version != "1.0":
            recs = []
            for i in ([parts[1]] if len(parts) >= 2 else insts):
                for rid, v in self.resources(obj, i).items():
                    if len(parts) >= 3 and rid != parts[2]:
                        continue
                    for ri, x in (v.items() if isinstance(v, dict) else [(None, v)]):
                        name = f"/{obj}/{i}/{rid}" + (f"/{ri}" if ri is not None else "")
                        key = "vs" if isinstance(x, str) else "vb" if isinstance(x, bool) else "v"
                        recs.append({"n": name, key: x})
            return 0x45, 110, json.dumps(recs).encode()
        if accept in (11542, None):
            if len(parts) >= 3:
                res = {parts[2]: self.resources(obj, parts[1])[parts[2]]}
                return 0x45, 11542, self.tlv_resources(obj, res)
            if len(parts) == 2:
                return 0x45, 11542, self.tlv_resources(obj, self.resources(obj, parts[1]))
            return 0x45, 11542, b"".join(self.tlv(0, i, self.tlv_resources(obj, self.resources(obj, i))) for i in insts)
        return 0x86, 0, b""

    # ---------------------------------------------------------------- transport
    def _send(self, data: bytes) -> None:
        if self.dtls:
            self.dtls.send(data)
        else:
            self.transport.sendto(data)

    def _mid(self) -> int:
        self.mid = (self.mid + 1) & 0xFFFF
        return self.mid

    def received(self, data: bytes) -> None:
        if len(data) < 4:
            return
        mtype, tkl, code, mid = (data[0] >> 4) & 3, data[0] & 15, data[1], struct.unpack_from(">H", data, 2)[0]
        token = data[4:4 + tkl]
        opts, _payload = _opts(data, 4 + tkl)
        if code >= 64 or mtype == 2:                                  # a response to our registration request
            f = self.pending.pop(mid, None)
            if f and not f.done():
                f.set_result((code, opts))
            return
        if mtype == 3:                                               # RST: stop notifications on that message
            for k in [k for k, o in self.observers.items() if o.get("last_mid") == mid]:
                self.observers.pop(k)
            return
        path = "/" + "/".join(v.decode() for n, v in opts if n == 11)
        accept = next((int.from_bytes(v, "big") for n, v in opts if n == 17), None)
        self.requests.append((code, path, accept))
        rtype, rmid = (2, mid) if mtype == 0 else (1, self._mid())
        head = bytes([0x40 | rtype << 4 | len(token)])
        if code != 1:
            self._send(head + bytes([0x85]) + struct.pack(">H", rmid) + token)
            return
        try:
            parts = [int(x) for x in path.strip("/").split("/") if x]
        except ValueError:
            parts = []
        if not parts or parts[0] == 0:
            self._send(head + bytes([0x81 if parts else 0x84]) + struct.pack(">H", rmid) + token)
            return
        rc, fmt, body = self.read(parts, accept)
        out = [(12, _uint(fmt))] if rc == 0x45 else []
        obs = next((v for n, v in opts if n == 6), None)
        if obs is not None and rc == 0x45:
            if int.from_bytes(obs, "big") == 0:
                self.observers[path] = {"token": token, "seq": 2, "parts": parts, "accept": accept}
                out.append((6, _uint(1)))
            else:
                self.observers.pop(path, None)
        self._send(head + bytes([rc]) + struct.pack(">H", rmid) + token + _enc_opts(out) + (b"\xff" + body if body else b""))

    async def _request(self, code: int, path_parts: list[str], query: list[str], payload: bytes = b"") -> tuple[int, list]:
        mid = self._mid()
        token = os.urandom(2)
        opts = [(11, p.encode()) for p in path_parts] + [(15, q.encode()) for q in query] + ([(12, _uint(40))] if payload else [])
        msg = bytes([0x40 | len(token), code]) + struct.pack(">H", mid) + token + _enc_opts(opts) + (b"\xff" + payload if payload else b"")
        fut = asyncio.get_running_loop().create_future()
        self.pending[mid] = fut
        for attempt in range(4):
            self._send(msg)
            try:
                return await asyncio.wait_for(asyncio.shield(fut), 2 * (attempt + 1))
            except asyncio.TimeoutError:
                continue
        raise TimeoutError("no answer from the LwM2M server")

    async def start(self) -> "Lwm2mDevice":
        loop = asyncio.get_running_loop()
        if self.psk:
            self.dtls = DtlsClient(self.server[0], self.server[1], self.psk[0], self.psk[1], timeout_s=10)
            self.dtls.on_data = self.received
            await self.dtls.connect()
        else:
            dev = self

            class P(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    dev.received(data)
            self.transport, _ = await loop.create_datagram_endpoint(P, remote_addr=self.server)
        self.tasks.append(loop.create_task(self._life()))
        self.tasks.append(loop.create_task(self._notifier()))
        return self

    async def register(self) -> None:
        links = ",".join(f"</{o}/{i}>" for o, i in self.objects).encode()
        q = [f"ep={self.endpoint}", f"lt={self.lifetime}", f"lwm2m={self.version}", f"b={self.binding}"]
        code, opts = await self._request(2, ["rd"], q, links)
        if code != 0x41:
            raise RuntimeError(f"registration refused: {code >> 5}.{code & 31:02d}")
        self.reg_location = "/".join(v.decode() for n, v in opts if n == 8)
        self.registered.set()

    async def _life(self) -> None:
        try:
            while True:
                try:
                    await self.register()
                except (TimeoutError, RuntimeError):
                    await asyncio.sleep(2)
                    continue
                while True:
                    await asyncio.sleep(max(1, self.lifetime / 2))
                    code, _ = await self._request(2, self.reg_location.split("/"), [])
                    if code != 0x44:
                        break                                    # the server forgot us: register again
        except asyncio.CancelledError:
            pass

    async def _notifier(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            for path, o in list(self.observers.items()):
                rc, fmt, body = self.read(o["parts"], o["accept"])
                o["seq"] += 1
                mid = self._mid()
                o["last_mid"] = mid
                try:
                    self._send(bytes([0x40 | 1 << 4 | len(o["token"]), rc]) + struct.pack(">H", mid) + o["token"]
                               + _enc_opts([(6, _uint(o["seq"])), (12, _uint(fmt))]) + b"\xff" + body)
                except Exception:                                # noqa: BLE001 — the association is gone
                    self.observers.pop(path, None)

    async def stop(self, deregister: bool = True) -> None:
        if deregister and self.reg_location:
            try:
                await asyncio.wait_for(self._request(4, self.reg_location.split("/"), []), 2)
            except (TimeoutError, asyncio.TimeoutError):
                pass
        for t in self.tasks:
            t.cancel()
        if self.dtls:
            self.dtls.close()
        if self.transport:
            self.transport.close()


if __name__ == "__main__":
    async def main():
        host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
        dev = await Lwm2mDevice((host, 5684), psk=(b"wm-004117", bytes.fromhex("6f70636172652d6c776d326d2d6b6579"))).start()
        await dev.registered.wait()
        print(f"registered as {dev.endpoint} at /{dev.reg_location}")
        await asyncio.Event().wait()
    asyncio.run(main())
