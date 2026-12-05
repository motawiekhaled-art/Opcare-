"""A DLMS/COSEM electricity meter for tests and the demo: TCP wrapper (IEC 62056-47) and HDLC over TCP (as behind a
serial gateway), three clients like a utility meter:

    SAP 16  public client, no security: clock, serial number, invocation counters, object list
    SAP 32  reader, low-level security (password "12345678"): registers, load profile
    SAP 1   management, HLS-GMAC with security suite 0 (keys below): everything

Objects: clock, serial number, logical device name, firmware, energies (+A, -A, +R, -R), voltages, currents,
frequency, power, power factor, status, power failures, a 15-minute load profile (clock, status, +A, -A) generated
from the clock, invocation counters. GET only: SET and ACTION (other than the HLS reply) are refused and recorded.

    m = DlmsMeter(); await m.start()          # m.wrapper_port, m.hdlc_port
"""
from __future__ import annotations

import asyncio
import math
import os
import struct
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "connectors", "dlms"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "connectors", "sdk-python"))

from dlms_connector import axdr as X  # noqa: E402
from dlms_connector import cosem as C  # noqa: E402
from dlms_connector import hdlc as H  # noqa: E402

EK = bytes.fromhex("000102030405060708090A0B0C0D0E0F")
AK = bytes.fromhex("D0D1D2D3D4D5D6D7D8D9DADBDCDDDEDF")
SYSTEM_TITLE = bytes.fromhex("4F50434D45544552")          # "OPCMETER"
PASSWORD = b"12345678"
T = X.Typed
O = X.obis_bytes


class DlmsMeter:
    def __init__(self, host: str = "127.0.0.1", serial: str = "OPC2026000417", logical: int = 1, physical: int = 17,
                 max_pdu: int = 512, profile_days: int = 3, deviation: int = -120, hdlc_max_info: int = 128):
        self.host, self.serial, self.logical, self.physical = host, serial, logical, physical
        self.max_pdu, self.profile_days, self.deviation = max_pdu, profile_days, deviation
        self.hdlc_max_info = hdlc_max_info
        self.t0 = time.time()
        self.wrapper_port = self.hdlc_port = 0
        self.servers = []
        self.services: list[str] = []          # every service a client asked for
        self.refused: list[str] = []
        self.ic = {1: 0}                        # last invocation counter seen per client SAP
        self.server_ic = 100
        self.connections: set = set()
        self.online = True

    # ---------------------------------------------------------------- values
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def energy(self, at: datetime, export: bool = False) -> int:
        """Wh, increasing with time (about 2.4 kW import, 0.3 kW export on average)."""
        h = at.timestamp() / 3600
        return int((1_830_000 + 2400 * h + 120 * math.sin(h / 3)) if not export else (210_000 + 300 * h)) % 4_000_000_000

    def objects(self) -> dict[tuple[int, bytes], dict]:
        t = time.time() - self.t0
        now = self.now()
        o = {}

        def reg(obis, value, scaler, unit, typ, cls=3):
            o[(cls, O(obis))] = {2: T(typ, value), 3: T(X.STRUCTURE, [T(X.INT8, scaler), T(X.ENUM, unit)])}
        o[(8, O("0.0.1.0.0.255"))] = {2: T(X.OCTET_STRING, X.encode_datetime(now, self.deviation)), 3: T(X.INT16, self.deviation),
                                      4: T(X.UINT8, 0)}
        o[(1, O("0.0.96.1.0.255"))] = {2: T(X.VISIBLE_STRING, self.serial)}
        o[(1, O("0.0.42.0.0.255"))] = {2: T(X.OCTET_STRING, b"OPC" + self.serial.encode()[-13:])}
        o[(1, O("1.0.0.2.0.255"))] = {2: T(X.VISIBLE_STRING, "OPC-EM-3.2.1")}
        o[(1, O("0.0.96.10.1.255"))] = {2: T(X.UINT8, 0)}
        o[(1, O("0.0.96.7.21.255"))] = {2: T(X.UINT16, 3)}
        o[(1, O("0.0.43.1.1.255"))] = {2: T(X.UINT32, self.ic.get(1, 0))}
        reg("1.0.1.8.0.255", self.energy(now), 0, 30, X.UINT32)
        reg("1.0.2.8.0.255", self.energy(now, True), 0, 30, X.UINT32)
        reg("1.0.3.8.0.255", 412_300 + int(t * 0.1), 0, 32, X.UINT32)
        reg("1.0.4.8.0.255", 98_100 + int(t * 0.02), 0, 32, X.UINT32)
        for k, (v, c) in enumerate(((32, 31), (52, 51), (72, 71))):
            reg(f"1.0.{v}.7.0.255", int(2300 + 25 * math.sin(t / 20 + k)), -1, 35, X.UINT16)
            reg(f"1.0.{c}.7.0.255", int(1050 + 140 * math.sin(t / 30 + k)), -2, 33, X.UINT16)
        reg("1.0.14.7.0.255", int(5000 + 4 * math.sin(t / 15)), -2, 44, X.UINT16)
        reg("1.0.1.7.0.255", int(2400 + 300 * math.sin(t / 40)), 0, 27, X.INT32)
        reg("1.0.13.7.0.255", int(960 + 15 * math.sin(t / 50)), -3, 255, X.INT16)
        capture = [(8, "0.0.1.0.0.255", 2), (1, "0.0.96.10.1.255", 2), (3, "1.0.1.8.0.255", 2), (3, "1.0.2.8.0.255", 2)]
        o[(7, O("1.0.99.1.0.255"))] = {
            2: "profile",
            3: T(X.ARRAY, [T(X.STRUCTURE, [T(X.UINT16, c), O(ob), T(X.INT8, a), T(X.UINT16, 0)]) for c, ob, a in capture]),
            4: T(X.UINT32, 900), 5: T(X.ENUM, 1), 7: T(X.UINT32, len(self.profile_rows())), 8: T(X.UINT32, self.profile_days * 96)}
        o[(15, C.ASSOCIATION)] = {2: "object_list", 3: T(X.ARRAY, [T(X.INT8, 16), T(X.INT8, 0)])}
        return o

    def profile_rows(self, start: datetime | None = None, end: datetime | None = None) -> list:
        now = self.now()
        last = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 15)
        first = last - timedelta(minutes=15 * (self.profile_days * 96 - 1))
        rows, at = [], first
        while at <= last:
            if (start is None or at >= start) and (end is None or at <= end):
                rows.append(at)
            at += timedelta(minutes=15)
        return rows

    def profile_value(self, rows) -> X.Typed:
        out = []
        for at in rows:
            status = 0x80 if at.hour == 3 and at.minute == 0 else 0          # a daily "power down" flag at 03:00 UTC
            out.append(T(X.STRUCTURE, [T(X.OCTET_STRING, X.encode_datetime(at, self.deviation)), T(X.UINT8, status),
                                       T(X.UINT32, self.energy(at)), T(X.UINT32, self.energy(at, True))]))
        return T(X.ARRAY, out)

    def object_list(self, sap: int) -> X.Typed:
        out = []
        for (cls, obis), attrs in sorted(self.objects().items(), key=lambda x: (x[0][1], x[0][0])):
            if not self.allowed(sap, cls, obis):
                continue
            access = T(X.ARRAY, [T(X.STRUCTURE, [T(X.INT8, a), T(X.ENUM, 1), None]) for a in sorted(attrs)])
            out.append(T(X.STRUCTURE, [T(X.UINT16, cls), T(X.UINT8, 0), obis, T(X.STRUCTURE, [access, T(X.ARRAY, [])])]))
        return T(X.ARRAY, out)

    @staticmethod
    def allowed(sap: int, cls: int, obis: bytes) -> bool:
        if sap == 16:                           # public client
            return obis in (O("0.0.1.0.0.255"), O("0.0.96.1.0.255"), O("0.0.42.0.0.255"), O("0.0.43.1.1.255"), C.ASSOCIATION)
        return True

    # ---------------------------------------------------------------- servers
    async def start(self, wrapper_port: int = 0, hdlc_port: int = 0) -> "DlmsMeter":
        w = await asyncio.start_server(lambda r, wr: self._conn(r, wr, "wrapper"), self.host, wrapper_port)
        h = await asyncio.start_server(lambda r, wr: self._conn(r, wr, "hdlc"), self.host, hdlc_port)
        self.servers = [w, h]
        self.wrapper_port = w.sockets[0].getsockname()[1]
        self.hdlc_port = h.sockets[0].getsockname()[1]
        return self

    def stop(self) -> None:
        for s in self.servers:
            s.close()
        self.drop()

    def drop(self) -> None:
        for w in list(self.connections):
            w.close()
        self.connections.clear()

    async def _conn(self, reader, writer, mode: str) -> None:
        self.connections.add(writer)
        assoc = _Assoc(self)
        try:
            if mode == "wrapper":
                buf = b""
                while True:
                    data = await reader.read(4096)
                    if not data:
                        return
                    buf += data
                    while len(buf) >= 8:
                        ver, src, dst, n = struct.unpack(">HHHH", buf[:8])
                        if len(buf) < 8 + n:
                            break
                        apdu, buf = buf[8:8 + n], buf[8 + n:]
                        if dst != self.logical or not self.online:
                            continue
                        res = assoc.handle(src, apdu)
                        if res is not None:
                            writer.write(struct.pack(">HHHH", 1, dst, src, len(res)) + res)
                            await writer.drain()
            else:
                await self._hdlc(reader, writer, assoc)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self.connections.discard(writer)
            writer.close()

    async def _hdlc(self, reader, writer, assoc) -> None:
        my_addr, size = H.server_address(self.logical, self.physical)
        fr = H.FrameReader(_Rd(reader))
        ns = nr = 0
        client = None
        rx_buf = b""
        tx_chunks: list[bytes] = []
        while True:
            try:
                raw = await fr.frame(3600)
            except Exception:                                     # noqa: BLE001
                return
            try:
                f = H.parse_frame(raw)
            except Exception:                                     # noqa: BLE001
                continue
            if f["dest"] != my_addr or not self.online:
                continue                                          # another meter on the bus
            client = f["src"]
            me, them = H.enc_addr(my_addr, size), H.enc_addr(client, 1)
            c = f["control"]

            async def send(control, info=b"", seg=False):
                writer.write(H.build_frame(them, me, control, info, seg))
                await writer.drain()
            if c == H.SNRM:
                ns = nr = 0
                params = b"\x05\x01" + bytes([self.hdlc_max_info]) + b"\x06\x01" + bytes([self.hdlc_max_info]) + \
                    b"\x07\x04\x00\x00\x00\x01\x08\x04\x00\x00\x00\x01"
                await send(H.UA, b"\x81\x80" + bytes([len(params)]) + params)
                assoc = _Assoc(self)
            elif c == H.DISC:
                await send(H.UA)
                assoc = _Assoc(self)
            elif c & 0x01 == 0:                                   # I-frame
                nr = (((c >> 1) & 7) + 1) & 7
                rx_buf += f["info"]
                if f["segmented"]:
                    await send((nr << 5) | 0x11)
                    continue
                apdu = rx_buf[3:] if rx_buf[:3] == H.LLC_REQUEST else rx_buf
                rx_buf = b""
                res = assoc.handle(client, apdu)
                if res is None:
                    continue
                data = H.LLC_RESPONSE + res
                tx_chunks = [data[k:k + self.hdlc_max_info] for k in range(0, len(data), self.hdlc_max_info)]
                chunk = tx_chunks.pop(0)
                await send((nr << 5) | 0x10 | (ns << 1), chunk, bool(tx_chunks))
                ns = (ns + 1) & 7
            elif c & 0x0F == 0x01:                                # RR: the client wants the next segment
                if tx_chunks:
                    chunk = tx_chunks.pop(0)
                    await send((nr << 5) | 0x10 | (ns << 1), chunk, bool(tx_chunks))
                    ns = (ns + 1) & 7


class _Rd:
    def __init__(self, reader):
        self.reader = reader

    async def read(self, n=4096):
        return await self.reader.read(n)


class _Assoc:
    """One application association (state per connection)."""

    def __init__(self, meter: DlmsMeter):
        self.m = meter
        self.sap = None
        self.ok = False
        self.pending_hls = False
        self.sec: C.Security | None = None
        self.stoc = b""
        self.client_title = b""
        self.blocks: list[bytes] = []
        self.max_pdu = meter.max_pdu

    def handle(self, sap: int, apdu: bytes) -> bytes | None:
        if apdu[0] == 0x60:
            return self.aarq(sap, apdu)
        if apdu[0] == 0x62:
            self.m.services.append("RELEASE")
            self.ok = False
            return bytes([0x63, 0x03, 0x80, 0x01, 0x00])
        if not self.ok and not self.pending_hls:
            return bytes([0xD8, 0x01, 0x01])
        ciphered = apdu[0] in (0xC8, 0xC9, 0xCA, 0xCB)
        if self.sec is not None:
            if not ciphered:
                return bytes([0xD8, 0x01, 0x03])
            n, i = X.dec_len(apdu, 1)
            ic = struct.unpack(">I", apdu[i + 1:i + 5])[0]
            if ic <= self.m.ic.get(self.sap, 0):
                return bytes([0xD8, 0x02, 0x06])                 # invocation counter error
            try:
                apdu = self._decrypt(apdu)
            except Exception:                                     # noqa: BLE001
                return bytes([0xD8, 0x02, 0x05])
            self.m.ic[self.sap] = ic
        res = self.service(apdu)
        if self.sec is not None and res and res[0] in (0xC4, 0xC5, 0xC7):
            res = self.sec.encrypt({0xC4: 0xCC, 0xC5: 0xCD, 0xC7: 0xCF}[res[0]], res)
        return res

    def _decrypt(self, b: bytes) -> bytes:
        n, i = X.dec_len(b, 1)
        body = b[i:i + n]
        sc = body[0]
        iv = self.client_title + body[1:5]
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        dec = Cipher(algorithms.AES(EK), modes.GCM(iv, body[-12:], min_tag_length=12)).decryptor()
        dec.authenticate_additional_data(bytes([sc]) + AK)
        return dec.update(body[5:-12]) + dec.finalize()

    def aarq(self, sap: int, apdu: bytes) -> bytes:
        self.m.services.append("AARQ")
        n, i = (apdu[1], 2) if apdu[1] < 0x80 else (int.from_bytes(apdu[3:3 + (apdu[1] & 0x7F)], "big"), 2 + (apdu[1] & 0x7F))
        f = C.parse_ber(apdu[i:])
        ctx = f.get(0xA1, b"")[-1:] or b"\x01"
        mech = f.get(0x8B, b"")[-1:]
        mech = mech[0] if mech else 0
        auth_value = C.parse_ber(f.get(0xAC, b"")).get(0x80, b"")
        init = C.parse_ber(f.get(0xBE, b"")).get(0x04, b"")
        self.client_title = C.parse_ber(f.get(0xA6, b"")).get(0x04, b"")
        self.sap = sap
        need = {16: 0, 32: 1, 1: 5}.get(sap)
        accepted, diag = True, 0
        if need is None:
            accepted, diag = False, 1
        elif mech != need:
            accepted, diag = False, 13 if mech else 14
        elif need == 1 and auth_value != PASSWORD:
            accepted, diag = False, 13
        elif need == 5 and (ctx[0] != C.LN_CIPHERED or len(self.client_title) != 8):
            accepted, diag = False, 2
        conformance = 0x001215
        if init[:1] == b"\x21" and need == 5:
            try:
                init = self._decrypt(init)
            except Exception:                                     # noqa: BLE001
                accepted, diag = False, 13
        if accepted and init[:1] == b"\x01":
            k = init.find(b"\x5F\x1F")
            if k > 0:
                conformance &= int.from_bytes(init[k + 4:k + 7], "big")
                self.max_pdu = min(self.m.max_pdu, struct.unpack(">H", init[k + 7:k + 9])[0] or 0xFFFF)
        body = C.context_name(ctx[0]) + C.tlv(0xA2, b"\x02\x01" + bytes([0 if accepted else 1])) + \
            C.tlv(0xA3, C.tlv(0xA1, b"\x02\x01" + bytes([diag if not (accepted and need == 5) else 14])))
        if need == 5:
            body += C.tlv(0xA4, C.tlv(0x04, SYSTEM_TITLE))
        if accepted and need:
            body += C.tlv(0x88, b"\x07\x80") + bytes([0x89]) + C.mechanism_name(need)[1:]
        if accepted and need == 5:
            self.stoc = os.urandom(16)
            body += C.tlv(0xAA, C.tlv(0x80, self.stoc))
            self.sec = C.Security(SYSTEM_TITLE, EK, AK, ic=self.m.server_ic)
            self.sec.server_title = self.client_title
            self.ctos = auth_value
        resp = bytes([0x08, 0x00, 0x06, 0x5F, 0x1F, 0x04, 0x00]) + conformance.to_bytes(3, "big") + struct.pack(">H", self.m.max_pdu) + b"\x00\x07"
        if not accepted:
            resp = bytes([0x0E, 0x01, 0x06, 0x00])                # confirmed-service-error: initiate, other
        elif need == 5:
            resp = self.sec.encrypt(0x28, resp)
            self.m.server_ic = self.sec.ic
        body += C.tlv(0xBE, C.tlv(0x04, resp))
        self.ok = accepted and need != 5
        self.pending_hls = accepted and need == 5
        return C.tlv(0x61, body)

    def service(self, apdu: bytes) -> bytes:
        kind = apdu[0]
        if kind == 0xC0:
            return self.get(apdu)
        if kind == 0xC3:
            return self.action(apdu)
        name = {0xC1: "SET", 0xC2: "EVENT", 0xC5: "SET"}.get(kind, f"0x{kind:02x}")
        self.m.services.append(name)
        self.m.refused.append(name)
        return bytes([0xD8, 0x01, 0x02])                          # service unknown

    def action(self, apdu: bytes) -> bytes:
        iid = apdu[2]
        cls = struct.unpack(">H", apdu[3:5])[0]
        obis, method = apdu[5:11], apdu[11]
        self.m.services.append(f"ACTION {cls}/{X.obis_text(obis)}/{method}")
        if cls == 15 and obis == C.ASSOCIATION and method == 1 and self.pending_hls:
            reply, _ = X.decode(apdu, 13)
            ok = isinstance(reply, bytes) and len(reply) == 17 and reply[0] == 0x10 and \
                self.sec.gmac(self.client_title + reply[1:5], b"\x10" + AK + self.stoc) == reply[5:]
            if not ok:
                return bytes([0xC7, 0x01, iid, 0x0D])                 # scope of access violated
            self.pending_hls, self.ok = False, True
            ic = self.sec.ic
            self.sec.ic += 1
            mine = b"\x10" + struct.pack(">I", ic) + self.sec.gmac(SYSTEM_TITLE + struct.pack(">I", ic), b"\x10" + AK + self.ctos)
            return bytes([0xC7, 0x01, iid, 0x00, 0x01, 0x00]) + X.encode(mine)
        self.m.refused.append(f"ACTION {cls}/{X.obis_text(obis)}/{method}")
        return bytes([0xC7, 0x01, iid, 0x03])                         # read-write denied

    def get(self, apdu: bytes) -> bytes:
        kind, iid = apdu[1], apdu[2]
        if kind == 0x02:                                              # next block
            self.m.services.append("GET-NEXT")
            n = struct.unpack(">I", apdu[3:7])[0]
            return self._block(iid, n)
        if kind == 0x01:
            self.m.services.append("GET")
            data = self.value(apdu, 3)[0]
            body = (b"\x00" + data) if data[0] != 0xFF else (b"\x01" + data[1:2])
            res = bytes([0xC4, 0x01, iid]) + body
            if len(res) > self.max_pdu:
                return self._start_blocks(iid, data)
            return res
        if kind == 0x03:
            self.m.services.append("GET-LIST")
            n, i = X.dec_len(apdu, 3)
            parts = []
            for _ in range(n):
                data, i = self.value(apdu, i)
                parts.append((b"\x00" + data) if data[0] != 0xFF else (b"\x01" + data[1:2]))
            res = bytes([0xC4, 0x03, iid]) + X.enc_len(n) + b"".join(parts)
            if len(res) > self.max_pdu:
                return self._start_blocks(iid, X.enc_len(n) + b"".join(parts))
            return res
        return bytes([0xD8, 0x01, 0x02])

    def _start_blocks(self, iid: int, raw: bytes) -> bytes:
        size = self.max_pdu - 20
        self.blocks = [raw[k:k + size] for k in range(0, len(raw), size)]
        return self._block(iid, 0)

    def _block(self, iid: int, ack: int) -> bytes:
        if ack >= len(self.blocks):
            return bytes([0xC4, 0x02, iid, 0x01]) + struct.pack(">I", ack + 1) + b"\x01\x10"    # no long get in progress
        n = ack + 1
        chunk = self.blocks[ack]
        last = n == len(self.blocks)
        return bytes([0xC4, 0x02, iid, 0x01 if last else 0x00]) + struct.pack(">I", n) + b"\x00" + X.enc_len(len(chunk)) + chunk

    def value(self, b: bytes, i: int) -> tuple[bytes, int]:
        """Attribute descriptor (+ selective access) at b[i:] -> (encoded Data, or 0xFF + result, next index)."""
        cls = struct.unpack(">H", b[i:i + 2])[0]
        obis, attr = b[i + 2:i + 8], b[i + 8]
        i += 9
        selector, params = 0, None
        if i < len(b) and b[i] == 0x01:
            selector = b[i + 1]
            params, i = X.decode(b, i + 2)
        elif i < len(b):
            i += 1
        objs = self.m.objects()
        if (cls, obis) not in objs:
            known = [c for c, o in objs if o == obis]
            return bytes([0xFF, 9 if known else 4]), i
        if not self.m.allowed(self.sap, cls, obis):
            return bytes([0xFF, 3]), i
        if attr == 1:
            return X.encode(obis), i
        v = objs[(cls, obis)].get(attr)
        if v is None:
            return bytes([0xFF, 4]), i
        if v == "object_list":
            return X.encode(self.m.object_list(self.sap)), i
        if v == "profile":
            start = end = None
            rows = self.m.profile_rows()
            if selector == 1 and params:
                start = X.parse_datetime(params[1]).to_utc() if isinstance(params[1], bytes) else None
                end = X.parse_datetime(params[2]).to_utc() if isinstance(params[2], bytes) else None
                rows = self.m.profile_rows(start, end)
            elif selector == 2 and params:
                first, last = params[0], params[1]
                rows = rows[first - 1:(last if last else len(rows))]
            elif selector:
                return bytes([0xFF, 13]), i
            return X.encode(self.m.profile_value(rows)), i
        return X.encode(v), i


async def _main() -> None:
    m = await DlmsMeter().start(int(os.environ.get("WRAPPER_PORT", 4059)), int(os.environ.get("HDLC_PORT", 4060)))
    print(f"DLMS meter: wrapper {m.wrapper_port}, HDLC {m.hdlc_port} (logical 1, physical 17); clients 16 public, "
          f"32 password {PASSWORD.decode()}, 1 HLS-GMAC", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
