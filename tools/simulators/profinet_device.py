"""Simulated PROFINET IO devices, for tests and the demo.

Each device answers DCP Identify (all, or by its NameOfStation) and DCP Get on an Ethernet link — the in-memory
Segment of profinet_connector.dcp, or a raw socket — and DCE/RPC Read Implicit on UDP (one server for all devices,
told apart by the PNIO object UUID, as devices behind one test address must be):

  et200sp-tank1   Siemens ET 200SP interface module, vendor 0x002A device 0x0313, I&M0 6ES7155-6AU01-0BN0;
                  slot 2 has a channel line break (subslot 1, channel 3) for 60 s out of every 180 s
  g120-pump1      Siemens SINAMICS G120 drive, vendor 0x002A device 0x0505; maintenance required on slot 1
  (unnamed)       a new device without NameOfStation and IP, as a factory-fresh one is

Everything received is recorded in `received` (DCP service and RPC opnum) so tests can check that only Identify,
Get and Read Implicit arrived. Its frame encoding is written separately from the connector's.
"""
from __future__ import annotations

import asyncio
import ipaddress
import struct
import time
import uuid as uuidlib


def ascii_pad(s: str, n: int) -> bytes:
    return s.encode("ascii")[:n].ljust(n, b" ")


DEVICES = [
    {"name": "et200sp-tank1", "type": "ET200SP", "vendor": 0x002A, "device": 0x0313, "mac": "28:63:36:5a:10:01", "ip": "127.0.0.1",
     "order": "6ES7155-6AU01-0BN0", "serial": "S C-K6PN12345", "hw": 3, "sw": (4, 2, 1)},
    {"name": "g120-pump1", "type": "SINAMICS G120", "vendor": 0x002A, "device": 0x0505, "mac": "28:63:36:5a:20:02", "ip": "127.0.0.1",
     "order": "6SL3246-0BA22-1FA0", "serial": "XA-J81234567", "hw": 1, "sw": (4, 7, 13)},
    {"name": "", "type": "DEVICE", "vendor": 0x0263, "device": 0x0001, "mac": "02:00:5e:00:00:07", "ip": "0.0.0.0",
     "order": "", "serial": "", "hw": 0, "sw": (0, 0, 0)},
]


class ProfinetDevices:
    def __init__(self, rpc_host: str = "127.0.0.1", rpc_port: int = 0, devices: list[dict] | None = None):
        self.devices = [dict(d) for d in (devices or DEVICES)]
        self.rpc_host, self.rpc_port = rpc_host, rpc_port
        self.t0 = time.time()
        self.received: list[tuple[str, int]] = []
        self.links: list = []
        self.tasks: list[asyncio.Task] = []
        self.rpc = None
        self.offline: set[str] = set()
        self.force_diag: bool | None = None
        self.no_device_diag_record = False

    # ---------------------------------------------------------------- DCP
    def _blocks(self, d: dict) -> bytes:
        def blk(opt, sub, info, data):
            b = struct.pack(">BBHH", opt, sub, len(data) + 2, info) + data
            return b + (b"\x00" if len(b) % 2 else b"")
        ip = ipaddress.IPv4Address(d["ip"]).packed
        out = blk(2, 1, 0, d["type"].encode()) + blk(2, 2, 0, d["name"].encode()) + blk(2, 3, 0, struct.pack(">HH", d["vendor"], d["device"]))
        out += blk(2, 4, 0, bytes([0x01, 0])) + blk(2, 5, 0, bytes([1, 2, 2, 1, 2, 2, 2, 3, 2, 4, 2, 7]))
        out += blk(1, 2, 0x0001 if d["ip"] != "0.0.0.0" else 0, ip + bytes([255, 255, 255, 0]) + bytes(4))
        out += blk(2, 7, 0, bytes([0, 1]))
        return out

    def attach(self, link) -> None:
        """Answer DCP on this link (a dcp.SegmentLink or RawLink): one listener per simulated device."""
        self.links.append(link)
        self.tasks.append(asyncio.get_running_loop().create_task(self._serve(link)))

    async def _serve(self, link) -> None:
        while True:
            frame = await link.queue.get()
            if len(frame) < 26 or struct.unpack_from(">H", frame, 12)[0] != 0x8892:
                continue
            fid, svc, stype, xid, _delay, length = struct.unpack_from(">HBBIHH", frame, 14)
            if stype != 0:
                continue
            self.received.append(("DCP", svc))
            body = frame[26:26 + length]
            requester = frame[6:12]
            for d in self.devices:
                if d["name"] in self.offline or (d["name"] == "" and "(unnamed)" in self.offline):
                    continue
                mac = bytes.fromhex(d["mac"].replace(":", ""))
                if fid == 0xFEFE and svc == 5:
                    opt, sub, ln = struct.unpack_from(">BBH", body)
                    if (opt, sub) == (2, 2) and body[4:4 + ln].decode() != d["name"]:
                        continue
                    blocks = self._blocks(d)
                    dcp = struct.pack(">HBBIHH", 0xFEFF, 5, 1, xid, 0, len(blocks)) + blocks
                elif fid == 0xFEFD and svc == 3 and frame[:6] == mac:
                    blocks = self._blocks(d)
                    dcp = struct.pack(">HBBIHH", 0xFEFD, 3, 1, xid, 0, len(blocks)) + blocks
                elif fid == 0xFEFD and svc == 4 and frame[:6] == mac:   # Set: refused (and recorded above)
                    dcp = struct.pack(">HBBIHH", 0xFEFD, 4, 5, xid, 0, 0)
                else:
                    continue
                f = requester + mac + struct.pack(">H", 0x8892) + dcp
                f += b"\x00" * max(0, 60 - len(f))
                if hasattr(link, "seg"):                            # in-memory segment: deliver from the device's MAC
                    for end in link.seg.ends:
                        if end is not link and (end.mac == requester):
                            end.deliver(f)
                else:
                    link.sock.send(f)

    # ---------------------------------------------------------------- records
    def diagnosis_active(self) -> bool:
        if self.force_diag is not None:
            return self.force_diag
        return (time.time() - self.t0) % 180 >= 120

    def im0(self, d: dict) -> bytes:
        body = struct.pack(">H", d["vendor"]) + ascii_pad(d["order"], 20) + ascii_pad(d["serial"], 16) + struct.pack(">H", d["hw"]) \
            + b"V" + bytes(d["sw"]) + struct.pack(">HHH", 3, 0xF600, 0x0004) + bytes([1, 1]) + struct.pack(">H", 0x001E)
        return struct.pack(">HHBB", 0x0020, len(body) + 2, 1, 0) + body

    def diag_blocks(self, d: dict, slot_filter: int | None) -> bytes:
        entries = []
        if d["name"] == "et200sp-tank1" and self.diagnosis_active():
            entries.append((2, 1, 3, 0x0006, 0))                     # slot 2.1 channel 3 line break, fault
        if d["name"] == "g120-pump1":
            entries.append((1, 1, 0x8000, 0x0017, 1))                 # threshold warning, maintenance required
        out = b""
        for slot, sub, ch, err, maint in entries:
            if slot_filter is not None and slot != slot_filter:
                continue
            props = (maint << 9) | (1 << 11)                          # specifier: appears
            body = struct.pack(">I", 0) + struct.pack(">HHHHH", slot, sub, ch, props, 0x8000) + struct.pack(">HHH", ch, props, err)
            out += struct.pack(">HHBB", 0x0010, len(body) + 2, 1, 1) + body
        return out

    def record(self, d: dict, index: int, slot: int, subslot: int) -> bytes | None:
        if index == 0xAFF0 and (slot, subslot) == (0, 1):
            return self.im0(d)
        if index == 0xF80C and not self.no_device_diag_record:
            return self.diag_blocks(d, None)
        if index == 0xF00C:                                           # API 0: every slot
            return self.diag_blocks(d, None)
        if index == 0xC00C:
            return self.diag_blocks(d, slot)
        if index == 0x800C:
            return self.diag_blocks(d, slot)
        return None

    async def start(self) -> "ProfinetDevices":
        sim = self

        class P(asyncio.DatagramProtocol):
            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, addr):
                out = sim._rpc(data)
                if out:
                    self.tr.sendto(out, addr)
        self.rpc, _ = await asyncio.get_running_loop().create_datagram_endpoint(P, local_addr=(self.rpc_host, self.rpc_port))
        self.rpc_port = self.rpc.get_extra_info("sockname")[1]
        return self

    def _rpc(self, data: bytes) -> bytes | None:
        if len(data) < 80 or data[0] != 4 or data[1] != 0:
            return None
        obj = uuidlib.UUID(bytes_le=data[8:24]).bytes
        activity = data[40:56]
        opnum = struct.unpack_from("<H", data, 68)[0]
        self.received.append(("RPC", opnum))
        instance, dev_id, vendor = struct.unpack(">HHH", obj[10:16])
        d = next((x for x in self.devices if (x["vendor"], x["device"]) == (vendor, dev_id) and x["name"] not in self.offline), None)
        if d is None:
            return None
        ndr = data[80:]
        blk = ndr[20:]
        seq = struct.unpack_from(">H", blk, 6)[0]
        api, slot, subslot = struct.unpack_from(">IHH", blk, 24)
        index = struct.unpack_from(">H", blk, 34)[0]
        if opnum != 5:
            status, rec = bytes([0xDE, 0x80, 0xA9, 0x00]), b""        # only Read Implicit is served
        else:
            rec = self.record(d, index, slot, subslot)
            status, rec = (b"\x00\x00\x00\x00", rec) if rec is not None else (bytes([0xDE, 0x80, 0xB0, 0x0A]), b"")
        res = struct.pack(">HHBBH", 0x8009, 60, 1, 0, seq) + bytes(16) + struct.pack(">IHH2xHIHH", api, slot, subslot, index, len(rec), 0, 0) + bytes(20)
        body = status + struct.pack("<IIII", len(res) + len(rec), len(res) + len(rec) + 64, 0, len(res) + len(rec)) + res + rec
        hdr = bytes([4, 2, 0x0A, 0]) + b"\x10\x00\x00" + b"\x00" + data[8:24] + data[24:40] + activity \
            + struct.pack("<IIIHHHHHBB", 0, 1, struct.unpack_from("<I", data, 64)[0], opnum, 0xFFFF, 0xFFFF, len(body), 0, 0, 0)
        return hdr + body

    def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        if self.rpc:
            self.rpc.close()


if __name__ == "__main__":
    import sys
    sys.path.insert(0, "connectors/profinet")
    from profinet_connector import dcp

    async def main():
        sim = await ProfinetDevices(rpc_port=34964).start()
        iface = sys.argv[1] if len(sys.argv) > 1 else "lo"
        sim.attach(dcp.RawLink(iface))
        print(f"PROFINET devices on {iface}, RPC on udp/{sim.rpc_port}")
        await asyncio.Event().wait()
    asyncio.run(main())
