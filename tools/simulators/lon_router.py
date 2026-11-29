"""Simulated LonWorks / IP router with three nodes behind it, for tests and the demo.

One IP-852 (CEA-852) channel member on UDP: it takes CN/IP data packets, answers LonTalk SPDU requests addressed
to its nodes in the site domain (subnet/node or Neuron ID addressing) and ignores everything else. Its LonTalk
parsing is written separately from the connector's, from the same published layouts. Nodes:

  AHU-1 controller    subnet 1 node 10: supply / return temperature (SNVT_temp_p), fan (SNVT_switch), HVAC mode,
                      occupancy, valve position (SNVT_lev_percent)
  Main meter          subnet 1 node 20: power (SNVT_power_kilo), energy (SNVT_elec_kwh_l), voltage, frequency, current
  Office light 3.12   subnet 2 node 5, Neuron ID 04a1b2c3d4e5: lamp (SNVT_switch), lux, occupancy

Requests: Network Variable Fetch (0x73) and Query Status (0x51) are answered; any other request is refused with a
failure response and recorded in `received` with its code, so tests can check what reached the network.
"""
from __future__ import annotations

import asyncio
import math
import struct
import time


def s16(v):
    return struct.pack(">h", int(round(v)))


def u16(v):
    return struct.pack(">H", int(round(v)))


def node_table(t0: float) -> list[dict]:
    k = lambda: time.time() - t0  # noqa: E731
    return [
        {"id": "ahu-1", "name": "AHU-1 controller", "subnet": 1, "node": 10, "neuron": bytes.fromhex("0400aa000101"), "model": 0x18,
         "nvs": [("nvoSupplyTemp", lambda: s16((16.5 + 1.2 * math.sin(k() / 90)) * 100)),
                 ("nvoReturnTemp", lambda: s16((23.0 + 0.6 * math.sin(k() / 150)) * 100)),
                 ("nvoFanSpeed", lambda: bytes([int(2 * (60 + 20 * (int(k() // 120) % 2))), 1])),
                 ("nvoHvacMode", lambda: bytes([3 if int(k() // 300) % 2 == 0 else 1])),
                 ("nvoOccupancy", lambda: bytes([0 if int(k() // 200) % 3 else 1])),
                 ("nvoValvePos", lambda: s16((35 + 15 * math.sin(k() / 60)) / 0.005))]},
        {"id": "meter-1", "name": "Main meter", "subnet": 1, "node": 20, "neuron": bytes.fromhex("0400aa000202"), "model": 0x20,
         "nvs": [("nvoPower", lambda: u16((48.0 + 6 * math.sin(k() / 45)) * 10)),
                 ("nvoEnergy", lambda: struct.pack(">i", int((982_400.0 + k() / 60) * 10))),
                 ("nvoVoltage", lambda: s16((230.4 + 1.5 * math.sin(k() / 30)) * 10)),
                 ("nvoFrequency", lambda: u16(50.0 * 10)),
                 ("nvoCurrent", lambda: s16((69.5 + 8 * math.sin(k() / 45)) * 10))]},
        {"id": "light-3-12", "name": "Office light 3.12", "subnet": 2, "node": 5, "neuron": bytes.fromhex("04a1b2c3d4e5"), "model": 0x31,
         "nvs": [("nvoLamp", lambda: bytes([200 if int(k() // 40) % 2 == 0 else 0, 1 if int(k() // 40) % 2 == 0 else 0])),
                 ("nvoLux", lambda: u16(420 + 80 * math.sin(k() / 120))),
                 ("nvoOccupancy", lambda: bytes([int(k() // 40) % 2]))]},
    ]


class LonRouter:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, domain: bytes = bytes.fromhex("4f"), name: str = "Opcare LON/IP router"):
        self.host, self.port, self.domain, self.name = host, port, domain, name
        self.t0 = time.time()
        self.nodes = node_table(self.t0)
        self.offline: set[str] = set()
        self.received: list[tuple[str, int]] = []            # (node id or '?', APDU code)
        self.transport = None
        self.seq = 0

    async def start(self) -> "LonRouter":
        loop = asyncio.get_running_loop()
        r = self

        class P(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                r._on(data, addr)
        self.transport, _ = await loop.create_datagram_endpoint(P, local_addr=(self.host, self.port))
        self.port = self.transport.get_extra_info("sockname")[1]
        return self

    def stop(self) -> None:
        if self.transport:
            self.transport.close()

    # ---------------------------------------------------------------- packets
    def _on(self, data: bytes, addr) -> None:
        if len(data) < 20:
            return
        length, ver, ptype, exth = struct.unpack_from(">HBBB", data)
        if ptype != 0x01 or length > len(data):
            return
        lon = data[20 + 4 * exth:length]
        if len(lon) < 2:
            return
        npdu = lon[1]
        pdu_format, fmt, dlc = (npdu >> 4) & 3, (npdu >> 2) & 3, npdu & 3
        if pdu_format != 1:                                       # only SPDU requests are served here
            return
        i = 2
        src_sub, src_node = lon[i], lon[i + 1] & 0x7F
        if fmt == 2:
            dst = ("sn", lon[i + 2], lon[i + 3] & 0x7F)
            i += 4
        elif fmt == 3:
            dst = ("nid", bytes(lon[i + 3:i + 9]))
            i += 9
        else:
            return
        dlen = (0, 1, 3, 6)[dlc]
        dom = bytes(lon[i:i + dlen])
        i += dlen
        if dom != self.domain:
            return
        spdu = lon[i]
        if (spdu >> 4) & 7 != 0:
            return
        trans, apdu = spdu & 0x0F, lon[i + 1:]
        node = next((n for n in self.nodes if (dst[0] == "sn" and (n["subnet"], n["node"]) == dst[1:])
                     or (dst[0] == "nid" and n["neuron"] == dst[1])), None)
        if not apdu:
            return
        self.received.append((node["id"] if node else "?", apdu[0]))
        if node is None or node["id"] in self.offline:
            return
        answer = self._answer(node, apdu)
        resp_npdu = bytes([(1 << 4) | (2 << 2) | dlc, node["subnet"], 0x80 | node["node"], src_sub, 0x80 | src_node]) + dom
        frame = bytes([0x00]) + resp_npdu + bytes([(2 << 4) | trans]) + answer
        self.seq += 1
        self.transport.sendto(struct.pack(">HBBBBHIII", 20 + len(frame), 1, 1, 0, 0, 0, 0x5EED, self.seq, 0) + frame, addr)

    def _answer(self, node: dict, apdu: bytes) -> bytes:
        code = apdu[0]
        if code == 0x73:                                         # NV fetch
            if len(apdu) >= 2 and apdu[1] == 0xFF:
                idx, echo = struct.unpack_from(">H", apdu, 2)[0], apdu[1:4]
            else:
                idx, echo = (apdu[1] if len(apdu) > 1 else 255), apdu[1:2]
            if idx >= len(node["nvs"]):
                return bytes([0x13])
            return bytes([0x33]) + echo + node["nvs"][idx][1]()
        if code == 0x51:                                         # query status
            return bytes([0x31]) + struct.pack(">HHHHH", 0, 2, 0, 0, 1) + bytes([0x01, 0x0E, 16, 0, node["model"]])
        if 0x60 <= code <= 0x7F:
            return bytes([code & 0x1F])                          # network management: failure response
        if 0x50 <= code <= 0x5F:
            return bytes([0x10 | (code & 0x0F)])
        return b""


if __name__ == "__main__":
    async def main():
        r = await LonRouter(port=1628).start()
        print(f"LON/IP router simulator on udp/{r.port}, domain {r.domain.hex()}")
        await asyncio.Event().wait()
    asyncio.run(main())
