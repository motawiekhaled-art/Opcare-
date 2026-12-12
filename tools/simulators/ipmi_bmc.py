"""An IPMI 2.0 BMC (RMCP+ over UDP) for the connector tests and the demo (Opcare DAQ): the RAKP handshake with cipher
suites 3 and 17, an SDR repository (full and compact sensor records), sensor readings and thresholds, chassis
status, a SEL, Get Device ID and the DCMI power reading.

Fan 3 slows below its critical threshold after `fan_fails_after` seconds and a SEL entry is added. CI checks this
simulator with ipmitool (an independent client), so the connector is tested against a BMC that ipmitool accepts.
Any command that would change something (chassis control, set commands, clear SEL...) is refused with completion
code 0xD4 and recorded in `writes`.

    python tools/simulators/ipmi_bmc.py --port 6230        # ipmitool -I lanplus -H 127.0.0.1 -p 6230 -U admin -P Ipmi@2026 sdr
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import math
import os
import pathlib
import struct
import sys
import time

for _p in ("connectors/ipmi", "connectors/sdk-python"):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / _p))
from ipmi_connector import rmcp as R  # noqa: E402

GUID = bytes.fromhex("4f504341524553494d424d4330303037")      # "OPCARESIMBMC0007"
READ_ONLY = {(R.NETFN_APP, 0x01), (R.NETFN_APP, 0x38), (R.NETFN_APP, 0x3B), (R.NETFN_APP, 0x3C), (R.NETFN_APP, 0x54), (R.NETFN_APP, 0x37),
             (R.NETFN_CHASSIS, 0x01), (R.NETFN_SE, 0x2D), (R.NETFN_SE, 0x27), (R.NETFN_SE, 0x20), (R.NETFN_SE, 0x2F),
             (R.NETFN_STORAGE, 0x20), (R.NETFN_STORAGE, 0x22), (R.NETFN_STORAGE, 0x23), (R.NETFN_STORAGE, 0x40),
             (R.NETFN_STORAGE, 0x42), (R.NETFN_STORAGE, 0x43), (R.NETFN_STORAGE, 0x48), (R.NETFN_STORAGE, 0x10), (R.NETFN_DCMI, 0x01),
             (R.NETFN_DCMI, 0x02)}


def full_sdr(rid: int, num: int, name: str, stype: int, unit: int, m: int, b: int, rexp: int, thresholds: dict, entity: int = 7, analog: int = 0) -> bytes:
    """A type 01 full sensor record (IPMI 43.1); thresholds as raw bytes {"unc":..,"uc":..,"unr":..,"lnc":..,"lc":..,"lnr":..}."""
    order = ["lnc", "lc", "lnr", "unc", "uc", "unr"]
    mask = sum(1 << i for i, k in enumerate(order) if k in thresholds)
    body = bytes([0x20, 0x00, num, entity, 1, 0x7F, 0x68, stype, 0x01]) + struct.pack("<HHH", 0x7A95, 0x7A95, mask)
    body += bytes([analog << 6, unit, 0, 0, m & 0xFF, (m >> 2) & 0xC0, b & 0xFF, (b >> 2) & 0xC0, 0, ((rexp & 0xF) << 4) | 0,
                   0, 0, 0, 0, 0xFF, 0x00])
    body += bytes([thresholds.get(k, 0) for k in ("unr", "uc", "unc", "lnr", "lc", "lnc")]) + bytes([2, 2, 0, 0, 0])
    nm = name.encode()[:16]
    body += bytes([0xC0 | len(nm)]) + nm
    return struct.pack("<HBBB", rid, 0x51, 0x01, len(body)) + body


def compact_sdr(rid: int, num: int, name: str, stype: int, evtype: int, entity: int = 7) -> bytes:
    body = bytes([0x20, 0x00, num, entity, 1, 0x7F, 0x40, stype, evtype]) + b"\x00" * 6 + bytes([0, 0, 0, 0, 0, 0, 0]) + b"\x00" * 3 + bytes([0])
    nm = name.encode()[:16]
    body += bytes([0xC0 | len(nm)]) + nm
    return struct.pack("<HBBB", rid, 0x51, 0x02, len(body)) + body


class IpmiBmc(asyncio.DatagramProtocol):
    def __init__(self, username: str = "admin", password: str = "Ipmi@2026", fan_fails_after: float = 10 ** 9, t0: float | None = None,
                 suites: tuple = (3, 17), kg: str | None = None):
        self.username, self.password = username.encode(), password.encode()
        self.kg = kg.encode() if kg else None
        self.t0 = time.time() if t0 is None else t0
        self.fan_fails_after = fan_fails_after
        self.suites = suites
        self.pending: dict[int, dict] = {}               # BMC session id -> handshake state
        self.sessions: dict[int, dict] = {}              # BMC session id -> {keys, console sid, priv}
        self.commands: list[tuple[int, int]] = []
        self.writes: list[str] = []
        self.opened = self.closed = 0
        self.transport = None
        self.port = 0
        self.down = False
        self.intrusion = False
        self.sdrs = [full_sdr(1, 0x01, "CPU1 Temp", 0x01, 1, 1, 0, 0, {"unc": 85, "uc": 95, "unr": 100}),
                     full_sdr(2, 0x02, "Inlet Temp", 0x01, 1, 1, 0, 0, {"unc": 38, "uc": 42, "unr": 47, "lnc": 5, "lc": 3}, entity=0x37),
                     full_sdr(3, 0x30, "Fan1", 0x04, 18, 60, 0, 0, {"lnc": 40, "lc": 25}, entity=0x1D),
                     full_sdr(4, 0x31, "Fan2", 0x04, 18, 60, 0, 0, {"lnc": 40, "lc": 25}, entity=0x1D),
                     full_sdr(5, 0x32, "Fan3", 0x04, 18, 60, 0, 0, {"lnc": 40, "lc": 25}, entity=0x1D),
                     full_sdr(6, 0x40, "PSU1 Power", 0x0B, 6, 4, 0, 0, {"unc": 190, "uc": 200}, entity=0x0A),
                     full_sdr(7, 0x41, "12V", 0x02, 4, 6, 0, -2, {"unc": 210, "uc": 215, "lnc": 190, "lc": 185}, entity=0x07),
                     compact_sdr(8, 0x50, "Intrusion", 0x05, 0x6F, entity=0x17),
                     compact_sdr(9, 0x51, "PS1 Status", 0x08, 0x6F, entity=0x0A)]
        self.sel: list[bytes] = []
        self.add_sel(0x10, 0x01, 0x6F, 0x02, 0xFF, 0xFF, t=self.t0 - 3600)        # Event Logging Disabled: log area reset / cleared
        self.fan_logged = False

    # ------------------------------------------------------------ values
    def t(self) -> float:
        return time.time() - self.t0

    def add_sel(self, stype: int, num: int, evtype: int, d1: int, d2: int = 0xFF, d3: int = 0xFF, t: float | None = None) -> None:
        rid = len(self.sel) + 1
        self.sel.append(struct.pack("<HBIHBBBBBBB", rid, 0x02, int(t or time.time()), 0x0020, 0x04, stype, num, evtype, d1, d2, d3))

    def fan_failed(self) -> bool:
        failed = self.t() >= self.fan_fails_after
        if failed and not self.fan_logged:
            self.fan_logged = True
            self.add_sel(0x04, 0x32, 0x01, 0x52, 20, 25)                     # Fan3: lower critical going low, reading 20, threshold 25
        return failed

    def raw(self, num: int) -> tuple[int, int, int] | None:
        """sensor number -> (raw reading, status byte, state bits)."""
        t = self.t()
        fail = self.fan_failed()
        vals = {0x01: int(52 + 6 * math.sin(t / 30)), 0x02: int(23 + math.sin(t / 90)), 0x30: 124 + int(3 * math.sin(t / 5)),
                0x31: 122 + int(3 * math.sin(t / 5 + 1)), 0x32: 20 if fail else 120 + int(3 * math.sin(t / 5 + 2)),
                0x40: int(53 + 4 * math.sin(t / 20)), 0x41: int(201 + math.sin(t / 9))}
        if num in vals:
            v = vals[num]
            bits = 0
            if num == 0x32 and fail:
                bits = 0b011                                                   # at or below lower non-critical and lower critical
            return v, 0xC0, bits
        if num == 0x50:
            return 0, 0xC0, 0x01 if self.intrusion else 0x00
        if num == 0x51:
            return 0, 0xC0, 0x01                                              # presence detected
        return None

    # ------------------------------------------------------------ commands
    def handle(self, netfn: int, cmd: int, data: bytes, sess: dict | None) -> tuple[int, bytes]:
        self.commands.append((netfn, cmd))
        if (netfn, cmd) not in READ_ONLY:
            self.writes.append(f"netfn 0x{netfn:02x} cmd 0x{cmd:02x}")
            return 0xD4 if netfn in (R.NETFN_CHASSIS, R.NETFN_STORAGE, R.NETFN_SE) else 0xC1, b""
        if (netfn, cmd) == (R.NETFN_APP, 0x38):                               # Get Channel Authentication Capabilities
            return 0, bytes([0x01, 0x80 | 0x04, 0x04, 0x02, 0, 0, 0, 0])
        if (netfn, cmd) == (R.NETFN_APP, 0x01):                               # Get Device ID
            return 0, bytes([0x20, 0x81, 0x02, 0x47, 0x02, 0xBF, 0x00, 0x00, 0x00, 0x34, 0x12, 0, 0, 0, 0])   # manufacturer 0: not a real vendor
        if (netfn, cmd) == (R.NETFN_APP, 0x3B):                               # Set Session Privilege Level
            want = data[0] & 0x0F if data else 0
            if sess and want:
                if want > sess["max"]:
                    return 0x81, b""
                sess["priv"] = want
            return 0, bytes([sess["priv"] if sess else 2])
        if (netfn, cmd) == (R.NETFN_APP, 0x3C):                               # Close Session
            sid = struct.unpack("<I", data[:4])[0] if len(data) >= 4 else 0
            if sid in self.sessions:
                del self.sessions[sid]
                self.closed += 1
            return 0, b""
        if (netfn, cmd) == (R.NETFN_APP, 0x37):                               # Get System GUID
            return 0, GUID
        if (netfn, cmd) == (R.NETFN_APP, 0x54):                               # Get Channel Cipher Suites
            return 0xC1, b""
        if (netfn, cmd) == (R.NETFN_CHASSIS, 0x01):                           # Get Chassis Status
            return 0, bytes([0x01 | (0x02 << 5), 0x00, 0x01 if self.intrusion else 0x00, 0x00])
        if (netfn, cmd) in ((R.NETFN_STORAGE, 0x20), (R.NETFN_SE, 0x20)):     # Get SDR Repository Info / Get Device SDR Info
            if netfn == R.NETFN_SE:
                return 0, bytes([len(self.sdrs), 0x01])
            return 0, bytes([0x51]) + struct.pack("<HH", len(self.sdrs), 0xFFFF) + struct.pack("<II", int(self.t0), int(self.t0)) + bytes([0x02])
        if (netfn, cmd) == (R.NETFN_STORAGE, 0x22):                           # Reserve SDR Repository
            return 0, struct.pack("<H", 0x0101)
        if (netfn, cmd) == (R.NETFN_STORAGE, 0x23):                           # Get SDR
            _, rid, off, n = struct.unpack("<HHBB", data[:6])
            idx = 0 if rid == 0 else rid - 1
            if idx >= len(self.sdrs):
                return 0xCB, b""
            rec = self.sdrs[idx]
            nxt = 0xFFFF if idx + 1 >= len(self.sdrs) else idx + 2
            n = len(rec) - off if n == 0xFF else n
            if n > 32:
                return 0xCA, b""
            return 0, struct.pack("<H", nxt) + rec[off:off + n]
        if (netfn, cmd) == (R.NETFN_SE, 0x2D):                                # Get Sensor Reading
            r = self.raw(data[0])
            if r is None:
                return 0xCB, b""
            return 0, bytes([r[0], r[1], r[2] & 0xFF, 0x80])
        if (netfn, cmd) == (R.NETFN_SE, 0x27):                                # Get Sensor Thresholds
            for rec in self.sdrs:
                if rec[3] == 0x01 and rec[7] == data[0]:
                    mask = rec[18]
                    return 0, bytes([mask, rec[41], rec[40], rec[39], rec[38], rec[37], rec[36]])
            return 0xCB, b""
        if (netfn, cmd) == (R.NETFN_SE, 0x2F):                                # Get Sensor Type
            for rec in self.sdrs:
                if rec[7] == data[0]:
                    return 0, bytes([rec[12], rec[13]])
            return 0xCB, b""
        if (netfn, cmd) == (R.NETFN_STORAGE, 0x40):                           # Get SEL Info
            self.fan_failed()
            last = struct.unpack("<I", self.sel[-1][3:7])[0] if self.sel else 0
            return 0, bytes([0x51]) + struct.pack("<HHII", len(self.sel), 16 * (512 - len(self.sel)), last, int(self.t0)) + bytes([0x02])
        if (netfn, cmd) == (R.NETFN_STORAGE, 0x42):                           # Reserve SEL
            return 0, struct.pack("<H", 0x0202)
        if (netfn, cmd) == (R.NETFN_STORAGE, 0x43):                           # Get SEL Entry
            _, rid, off, n = struct.unpack("<HHBB", data[:6])
            if not self.sel:
                return 0xCB, b""
            idx = 0 if rid == 0 else len(self.sel) - 1 if rid == 0xFFFF else rid - 1
            if idx >= len(self.sel):
                return 0xCB, b""
            nxt = 0xFFFF if idx + 1 >= len(self.sel) else idx + 2
            rec = self.sel[idx]
            return 0, struct.pack("<H", nxt) + rec[off:off + (16 - off if n == 0xFF else n)]
        if (netfn, cmd) == (R.NETFN_STORAGE, 0x48):                           # Get SEL Time
            return 0, struct.pack("<I", int(time.time()))
        if (netfn, cmd) == (R.NETFN_STORAGE, 0x10):                           # Get FRU Inventory Area Info
            return 0xCB, b""
        if netfn == R.NETFN_DCMI and cmd == 0x01:                             # DCMI Get Capabilities
            return 0, bytes([0xDC, 1, 5, 2, 0x01, 0, 0])
        if netfn == R.NETFN_DCMI and cmd == 0x02:                             # DCMI Get Power Reading
            w = int(212 + 15 * math.sin(self.t() / 20))
            return 0, bytes([0xDC]) + struct.pack("<HHHHII", w, 180, 260, 215, int(time.time()), 1000) + bytes([0x40])
        return 0xC1, b""

    # ------------------------------------------------------------ RMCP / RMCP+
    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, pkt: bytes, addr) -> None:
        if self.down:
            return
        try:
            self._packet(pkt, addr)
        except (R.IpmiError, struct.error, IndexError, ValueError):
            pass

    def _send(self, pkt: bytes, addr) -> None:
        self.transport.sendto(pkt, addr)

    def _packet(self, pkt: bytes, addr) -> None:
        if pkt[:4] != R.RMCP:
            return
        if pkt[4] != 0x06:                                                    # v1.5: only session-less Get Channel Auth Capabilities
            _, _, sid, _, msg = R.parse_packet(pkt)
            netfn, seq, cmd, data, rq = R.ipmi_request_parse(msg)
            if sid != 0 or (netfn, cmd) != (R.NETFN_APP, 0x38):
                return
            cc, out = self.handle(netfn, cmd, data, None)
            self._send(R.v15_packet(R.ipmi_response(netfn, seq, cmd, cc, out, rq)), addr)
            return
        ptype, sid = pkt[5] & 0x3F, struct.unpack("<I", pkt[6:10])[0]
        if ptype == R.PT_IPMI and sid == 0:                                   # session-less v2.0 (Get Channel Auth Capabilities)
            _, _, _, _, msg = R.parse_packet(pkt)
            netfn, seq, cmd, data, rq = R.ipmi_request_parse(msg)
            cc, out = self.handle(netfn, cmd, data, None) if (netfn, cmd) == (R.NETFN_APP, 0x38) else (0xD4, b"")
            self._send(R.v20_packet(R.PT_IPMI, 0, 0, R.ipmi_response(netfn, seq, cmd, cc, out, rq)), addr)
            return
        if ptype == R.PT_OPEN_REQ:
            p = R.parse_packet(pkt)[4]
            tag, priv, csid = p[0], p[1] & 0x0F, struct.unpack("<I", p[4:8])[0]
            a, i, c = p[12], p[20], p[28]
            suite = next((s for s in self.suites if R.SUITES[s][:3] == (a, i, c)), None)
            if suite is None:
                self._send(R.v20_packet(R.PT_OPEN_RSP, 0, 0, bytes([tag, 0x11, 0, 0]) + struct.pack("<I", csid) + b"\x00" * 28), addr)
                return
            bsid = int.from_bytes(os.urandom(4), "little") | 0x100
            self.pending[bsid] = {"csid": csid, "suite": suite, "max": priv or 4}
            body = bytes([tag, 0, priv or 4, 0]) + struct.pack("<II", csid, bsid) + p[12 - 4:12 + 20]
            self._send(R.v20_packet(R.PT_OPEN_RSP, 0, 0, body), addr)
            return
        if ptype == R.PT_RAKP1:
            p = R.parse_packet(pkt)[4]
            tag, bsid = p[0], struct.unpack("<I", p[4:8])[0]
            st = self.pending.get(bsid)
            if st is None:
                return
            rm, role, ulen = p[8:24], p[24], p[27]
            user = p[28:28 + ulen]
            hf = R.SUITES[st["suite"]][3]
            if user != self.username:
                self._send(R.v20_packet(R.PT_RAKP2, 0, 0, bytes([tag, 0x0D, 0, 0]) + struct.pack("<I", st["csid"])), addr)
                return
            rc = os.urandom(16)
            kuid = R.pad_key(self.password)
            code = hmac.new(kuid, struct.pack("<II", st["csid"], bsid) + rm + rc + GUID + bytes([role, ulen]) + user, hf).digest()
            st.update(rm=rm, rc=rc, role=role, user=user, max=min(st["max"], 4), priv=min(role & 0x0F or 4, 4))
            self._send(R.v20_packet(R.PT_RAKP2, 0, 0, bytes([tag, 0, 0, 0]) + struct.pack("<I", st["csid"]) + rc + GUID + code), addr)
            return
        if ptype == R.PT_RAKP3:
            p = R.parse_packet(pkt)[4]
            tag, bsid = p[0], struct.unpack("<I", p[4:8])[0]
            st = self.pending.pop(bsid, None)
            if st is None:
                return
            hf, ilen = R.SUITES[st["suite"]][3], R.SUITES[st["suite"]][5]
            kuid = R.pad_key(self.password)
            want = hmac.new(kuid, st["rc"] + struct.pack("<I", st["csid"]) + bytes([st["role"], len(st["user"])]) + st["user"], hf).digest()
            if not hmac.compare_digest(want, p[8:8 + len(want)]):
                self._send(R.v20_packet(R.PT_RAKP4, 0, 0, bytes([tag, 0x0F, 0, 0]) + struct.pack("<I", st["csid"])), addr)
                return
            keys = R.derive(st["suite"], R.pad_key(self.kg) if self.kg else kuid, st["rm"], st["rc"], st["role"], st["user"])
            icv = hmac.new(keys.sik, st["rm"] + struct.pack("<I", bsid) + GUID, hf).digest()[:ilen]
            self.sessions[bsid] = {"keys": keys, "csid": st["csid"], "priv": 2, "max": st["role"] & 0x0F or 4, "seq": 0}
            self.opened += 1
            self._send(R.v20_packet(R.PT_RAKP4, 0, 0, bytes([tag, 0, 0, 0]) + struct.pack("<I", st["csid"]) + icv), addr)
            return
        if ptype == R.PT_IPMI:
            sess = self.sessions.get(sid)
            if sess is None:
                return
            _, _, _, _, msg = R.parse_packet(pkt, sess["keys"])
            netfn, seq, cmd, data, rq = R.ipmi_request_parse(msg)
            cc, out = self.handle(netfn, cmd, data, sess)
            sess["seq"] += 1
            self._send(R.v20_packet(R.PT_IPMI, sess["csid"], sess["seq"], R.ipmi_response(netfn, seq, cmd, cc, out, rq), sess["keys"]), addr)

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "IpmiBmc":
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=(host, port))
        self.port = self.transport.get_extra_info("sockname")[1]
        return self

    def stop(self) -> None:
        if self.transport:
            self.transport.close()


async def _main(port: int) -> None:
    b = await IpmiBmc().start("0.0.0.0", port)
    print(f"IPMI BMC on udp/{b.port} (admin / Ipmi@2026)")
    await asyncio.Event().wait()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=6230)
    asyncio.run(_main(ap.parse_args().port))
