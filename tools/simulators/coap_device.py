"""Simulated CoAP device (a pump-room IoT gateway), over UDP and over DTLS 1.2 PSK, for tests and the demo.

  /.well-known/core   link format
  /sensors/temp       text/plain, observable (a notification every second), °C
  /sensors/hum        text/plain, %RH
  /meter/energy       SenML JSON pack, observable: voltage, current, power, energy
  /status             JSON {"state", "uptime", "battery"}
  /cbor               CBOR map {"t": 21.5, "on": true}
  /info/name          text "Pump room gateway"
  /log                3000-byte JSON array, served block-wise (Block2, 512-byte blocks)
  /secret             4.01 Unauthorized

Methods other than GET answer 4.05 Method Not Allowed; every request is recorded in `requests` as (method, path) so
tests can check that only GET arrived. Its CoAP encoding is written separately from the connector's (the DTLS code is
the SDK's, checked against OpenSSL).
"""
from __future__ import annotations

import asyncio
import json
import math
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "connectors/sdk-python"))
from opcare_connector_sdk.dtls import DtlsServer  # noqa: E402

LINKS = ('</sensors/temp>;rt="temperature";if="sensor";ct=0;obs,</sensors/hum>;rt="humidity";ct=0,'
         '</meter/energy>;rt="energy-meter";ct=110;obs,</status>;ct=50,</cbor>;ct=60,</info/name>;ct=0,</log>;ct=50;sz=3000,</secret>')


def _opts(data: bytes, i: int):
    num, out = 0, []
    while i < len(data) and data[i] != 0xFF:
        d, ln = data[i] >> 4, data[i] & 15
        i += 1
        if d == 13:
            d, i = data[i] + 13, i + 1
        elif d == 14:
            d, i = (data[i] << 8 | data[i + 1]) + 269, i + 2
        if ln == 13:
            ln, i = data[i] + 13, i + 1
        elif ln == 14:
            ln, i = (data[i] << 8 | data[i + 1]) + 269, i + 2
        num += d
        out.append((num, data[i:i + ln]))
        i += ln
    return out, (data[i + 1:] if i < len(data) else b"")


def _enc_opts(opts) -> bytes:
    out, last = b"", 0
    for num, val in sorted(opts, key=lambda o: o[0]):               # stable: repeated options (path segments) keep their order
        d, ln = num - last, len(val)
        last = num
        hd = (d, b"") if d < 13 else (13, bytes([d - 13]))
        hl = (ln, b"") if ln < 13 else (13, bytes([ln - 13])) if ln < 269 else (14, struct.pack(">H", ln - 269))
        out += bytes([hd[0] << 4 | hl[0]]) + hd[1] + hl[1] + val
    return out


def _uint(v: int) -> bytes:
    return v.to_bytes((v.bit_length() + 7) // 8, "big") if v else b""


class CoapDevice:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, dtls_port: int | None = None, psk: dict[bytes, bytes] | None = None):
        self.host, self.port, self.dtls_port = host, port, dtls_port
        self.psk = psk or {b"pump-room-gw": bytes.fromhex("6f70636172652d707368617265642d6b")}
        self.t0 = time.time()
        self.requests: list[tuple[int, str]] = []
        self.observers: dict[tuple, dict] = {}                  # (send function id, peer, path) -> {"token", "seq", "send", "peer"}
        self.udp = None
        self.dtls: DtlsServer | None = None
        self.task = None
        self.mid = 1000

    # ---------------------------------------------------------------- resources
    def content(self, path: str):
        t = time.time() - self.t0
        if path == "/.well-known/core":
            return 40, LINKS.encode()
        if path == "/sensors/temp":
            return 0, f"{21.5 + 1.5 * math.sin(t / 30):.2f}".encode()
        if path == "/sensors/hum":
            return 0, f"{48 + 5 * math.sin(t / 50):.1f}".encode()
        if path == "/meter/energy":
            v, i = 231 + 2 * math.sin(t / 20), 12.5 + 1.5 * math.sin(t / 40)
            pack = [{"bn": "urn:dev:pump-room-gw:meter/", "bt": round(time.time(), 3), "n": "voltage", "u": "V", "v": round(v, 2)},
                    {"n": "current", "u": "A", "v": round(i, 3)}, {"n": "power", "u": "W", "v": round(v * i, 1)},
                    {"n": "energy", "u": "Wh", "v": round(152340 + t * 0.8, 1)}, {"n": "relay", "vb": True}]
            return 110, json.dumps(pack).encode()
        if path == "/status":
            return 50, json.dumps({"state": "ok", "uptime": int(t) + 86400, "battery": 87}).encode()
        if path == "/cbor":
            return 60, bytes.fromhex("a2") + b"\x61t" + b"\xfb" + struct.pack(">d", 21.5) + b"\x62on" + b"\xf5"
        if path == "/info/name":
            return 0, b"Pump room gateway"
        if path == "/log":
            return 50, json.dumps([{"k": k, "msg": f"event {k:04d}"} for k in range(110)]).encode()          # about 3 KB: block-wise
        return None

    # ---------------------------------------------------------------- serving
    def handle(self, data: bytes, send, peer) -> None:
        if len(data) < 4 or data[0] >> 6 != 1:
            return
        mtype, tkl, code, mid = (data[0] >> 4) & 3, data[0] & 15, data[1], struct.unpack_from(">H", data, 2)[0]
        token = data[4:4 + tkl]
        if mtype == 3:                                           # RST: the client does not want our notifications
            for k in [k for k, o in self.observers.items() if o["peer"] == peer]:
                self.observers.pop(k)
            return
        if mtype == 2 or code == 0:
            return
        opts, _payload = _opts(data, 4 + tkl)
        path = "/" + "/".join(v.decode() for n, v in opts if n == 11)
        self.requests.append((code, path))
        rtype = 2 if mtype == 0 else 1
        rmid = mid if mtype == 0 else self._mid()
        if code != 1:
            send(bytes([0x40 | rtype << 4 | len(token), 0x85]) + struct.pack(">H", rmid) + token, peer)
            return
        if path == "/secret":
            send(bytes([0x40 | rtype << 4 | len(token), 0x81]) + struct.pack(">H", rmid) + token, peer)
            return
        res = self.content(path)
        if res is None:
            send(bytes([0x40 | rtype << 4 | len(token), 0x84]) + struct.pack(">H", rmid) + token, peer)
            return
        fmt, body = res
        out_opts = [(12, _uint(fmt))]
        obs = next((v for n, v in opts if n == 6), None)
        key = (id(send), peer, path)
        if obs is not None and path in ("/sensors/temp", "/meter/energy"):
            if int.from_bytes(obs, "big") == 0:
                self.observers[key] = {"token": token, "seq": 2, "send": send, "peer": peer, "path": path}
                out_opts.append((6, _uint(1)))
                out_opts.append((14, _uint(5)))                  # Max-Age 5 s
            else:
                self.observers.pop(key, None)
        b2 = next((v for n, v in opts if n == 23), None)
        if len(body) > 512 or b2 is not None:
            num = int.from_bytes(b2, "big") >> 4 if b2 else 0
            chunk = body[num * 512:(num + 1) * 512]
            more = (num + 1) * 512 < len(body)
            out_opts.append((23, _uint(num << 4 | (8 if more else 0) | 5)))
            body = chunk
        send(bytes([0x40 | rtype << 4 | len(token), 0x45]) + struct.pack(">H", rmid) + token + _enc_opts(out_opts) + b"\xff" + body, peer)

    def _dtls_send(self, data: bytes, peer) -> None:
        self.dtls.send(peer, data)

    def _mid(self) -> int:
        self.mid = (self.mid + 1) & 0xFFFF
        return self.mid

    async def _notifier(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            for key, o in list(self.observers.items()):
                fmt, body = self.content(o["path"])
                o["seq"] += 1
                msg = bytes([0x40 | 1 << 4 | len(o["token"]), 0x45]) + struct.pack(">H", self._mid()) + o["token"] \
                    + _enc_opts([(6, _uint(o["seq"])), (12, _uint(fmt)), (14, _uint(5))]) + b"\xff" + body
                try:
                    o["send"](msg, o["peer"])
                except Exception:                                # noqa: BLE001 — the peer has gone
                    self.observers.pop(key, None)

    async def start(self) -> "CoapDevice":
        loop = asyncio.get_running_loop()
        dev = self

        class P(asyncio.DatagramProtocol):
            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, addr):
                dev.handle(data, self.tr.sendto, addr)
        self.udp, _ = await loop.create_datagram_endpoint(P, local_addr=(self.host, self.port))
        self.port = self.udp.get_extra_info("sockname")[1]
        if self.dtls_port is not None:
            self.dtls = DtlsServer(lambda ident: self.psk.get(ident))
            self.dtls.on_data = lambda peer, b: self.handle(b, self._dtls_send, peer)
            self.dtls_port = await self.dtls.start(self.host, self.dtls_port)
        self.task = loop.create_task(self._notifier())
        return self

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        if self.udp:
            self.udp.close()
        if self.dtls:
            self.dtls.close()


if __name__ == "__main__":
    async def main():
        d = await CoapDevice(port=5683, dtls_port=5684).start()
        print(f"CoAP device on udp/{d.port}, DTLS PSK on udp/{d.dtls_port} (identity pump-room-gw)")
        await asyncio.Event().wait()
    asyncio.run(main())
