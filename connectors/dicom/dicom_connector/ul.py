"""DICOM Upper Layer (PS3.8) and DIMSE (PS3.7) over TCP (and TLS): associations as SCU and as SCP, presentation
context negotiation, P-DATA fragmentation, and the C-ECHO, C-FIND and C-STORE messages. Opcare's own code."""
from __future__ import annotations

import asyncio
import struct

from . import dataset as D

APP_CONTEXT = "1.2.840.10008.3.1.1.1"
IMPL_UID, IMPL_VERSION = "1.2.826.0.1.3680043.10.1374.1", "OPCARE_DAQ_10"
VERIFICATION = "1.2.840.10008.1.1"
STUDY_ROOT_FIND, PATIENT_ROOT_FIND, WORKLIST_FIND = "1.2.840.10008.5.1.4.1.2.2.1", "1.2.840.10008.5.1.4.1.2.1.1", "1.2.840.10008.5.1.4.31"
STORAGE_PREFIX = "1.2.840.10008.5.1.4.1.1."
C_STORE, C_FIND, C_ECHO, C_CANCEL = 0x0001, 0x0020, 0x0030, 0x0FFF
RSP = 0x8000
NO_DATASET = 0x0101
PENDING = (0xFF00, 0xFF01)
# transfer syntaxes whose data set (before the pixel data) is Explicit VR Little Endian: the receiver reads their headers
ENCAPSULATED = ["1.2.840.10008.1.2.4.50", "1.2.840.10008.1.2.4.51", "1.2.840.10008.1.2.4.57", "1.2.840.10008.1.2.4.70",
                "1.2.840.10008.1.2.4.80", "1.2.840.10008.1.2.4.81", "1.2.840.10008.1.2.4.90", "1.2.840.10008.1.2.4.91",
                "1.2.840.10008.1.2.4.100", "1.2.840.10008.1.2.4.101", "1.2.840.10008.1.2.4.102", "1.2.840.10008.1.2.4.103",
                "1.2.840.10008.1.2.4.201", "1.2.840.10008.1.2.4.202", "1.2.840.10008.1.2.4.203", "1.2.840.10008.1.2.5"]
RECEIVE_TS = [D.EXPLICIT_LE, D.IMPLICIT_LE, D.DEFLATED_LE, D.EXPLICIT_BE] + ENCAPSULATED
REJECT_REASON = {(1, 1): "no reason given", (1, 2): "application context not supported", (1, 3): "calling AE title not recognised",
                 (1, 7): "called AE title not recognised", (2, 1): "no reason given (ACSE)", (2, 2): "protocol version not supported",
                 (3, 1): "temporary congestion", (3, 2): "local limit exceeded"}
STATUS = {0x0000: "success", 0xA700: "out of resources", 0xA900: "data set does not match SOP class", 0xC000: "cannot understand",
          0xFE00: "cancelled", 0x0122: "SOP class not supported", 0x0211: "unrecognised operation", 0xA801: "move destination unknown"}


class DimseError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _ae(s: str) -> bytes:
    return s.encode("ascii")[:16].ljust(16, b" ")


def _item(t: int, body: bytes) -> bytes:
    return struct.pack(">BBH", t, 0, len(body)) + body


def _uid(t: int, uid: str) -> bytes:
    return _item(t, uid.encode("ascii"))


def assoc_rq(called: str, calling: str, contexts: list[tuple[int, str, list[str]]], max_pdu: int) -> bytes:
    body = struct.pack(">HH", 1, 0) + _ae(called) + _ae(calling) + b"\x00" * 32 + _uid(0x10, APP_CONTEXT)
    for pc_id, abstract, tss in contexts:
        sub = _uid(0x30, abstract) + b"".join(_uid(0x40, ts) for ts in tss)
        body += _item(0x20, bytes([pc_id, 0, 0, 0]) + sub)
    ui = _item(0x51, struct.pack(">I", max_pdu)) + _uid(0x52, IMPL_UID) + _item(0x55, IMPL_VERSION.encode())
    body += _item(0x50, ui)
    return struct.pack(">BBI", 0x01, 0, len(body)) + body


def assoc_ac(rq: dict, results: dict[int, tuple[int, str]], max_pdu: int) -> bytes:
    body = struct.pack(">HH", 1, 0) + _ae(rq["called"]) + _ae(rq["calling"]) + b"\x00" * 32 + _uid(0x10, APP_CONTEXT)
    for pc_id, (result, ts) in sorted(results.items()):
        body += _item(0x21, bytes([pc_id, 0, result, 0]) + _uid(0x40, ts or D.IMPLICIT_LE))
    ui = _item(0x51, struct.pack(">I", max_pdu)) + _uid(0x52, IMPL_UID) + _item(0x55, IMPL_VERSION.encode())
    body += _item(0x50, ui)
    return struct.pack(">BBI", 0x02, 0, len(body)) + body


def parse_assoc(body: bytes) -> dict:
    """A-ASSOCIATE-RQ or -AC body (after the 6-byte PDU header)."""
    if len(body) < 68:
        raise DimseError("PROTOCOL_ERROR", "short A-ASSOCIATE PDU")
    out = {"called": body[4:20].decode("ascii", "replace").strip(), "calling": body[20:36].decode("ascii", "replace").strip(),
           "contexts": [], "max_pdu": 0, "impl_uid": "", "impl_version": ""}
    pos = 68
    while pos + 4 <= len(body):
        t, ln = body[pos], struct.unpack(">H", body[pos + 2:pos + 4])[0]
        it = body[pos + 4:pos + 4 + ln]
        pos += 4 + ln
        if t in (0x20, 0x21):
            pc = {"id": it[0], "result": it[2], "abstract": None, "ts": []}
            p = 4
            while p + 4 <= len(it):
                st, sl = it[p], struct.unpack(">H", it[p + 2:p + 4])[0]
                uid = it[p + 4:p + 4 + sl].decode("ascii", "replace").rstrip("\x00 ")
                if st == 0x30:
                    pc["abstract"] = uid
                elif st == 0x40:
                    pc["ts"].append(uid)
                p += 4 + sl
            out["contexts"].append(pc)
        elif t == 0x50:
            p = 0
            while p + 4 <= len(it):
                st, sl = it[p], struct.unpack(">H", it[p + 2:p + 4])[0]
                v = it[p + 4:p + 4 + sl]
                if st == 0x51 and sl >= 4:
                    out["max_pdu"] = struct.unpack(">I", v[:4])[0]
                elif st == 0x52:
                    out["impl_uid"] = v.decode("ascii", "replace").rstrip("\x00 ")
                elif st == 0x55:
                    out["impl_version"] = v.decode("ascii", "replace").strip()
                p += 4 + sl
    return out


class Link:
    """One association's TCP connection: PDUs in and out, DIMSE messages over P-DATA."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, guard=None, timeout: float = 30.0,
                 max_pdu: int = 16384, max_dataset: int = 64 * 1024 * 1024):
        self.r, self.w, self.guard, self.timeout = reader, writer, guard, timeout
        self.max_pdu = max_pdu                     # what we receive
        self.peer_max = 16384                      # what the peer receives (0 = unlimited)
        self.contexts: dict[int, tuple[str, str]] = {}   # accepted: id -> (abstract syntax, transfer syntax)
        self.max_dataset = max_dataset
        self.msg_id = 0
        self.peer: dict = {}

    def _check(self, name: str) -> None:
        if self.guard is not None:
            self.guard.check(name)

    async def read_pdu(self) -> tuple[int, bytes]:
        try:
            hdr = await asyncio.wait_for(self.r.readexactly(6), self.timeout)
            t, length = hdr[0], struct.unpack(">I", hdr[2:6])[0]
            if length > max(self.max_pdu, 65536) + 64 and t == 0x04:
                raise DimseError("PROTOCOL_ERROR", f"P-DATA PDU of {length} bytes is larger than the negotiated maximum")
            if length > 1024 * 1024 and t != 0x04:
                raise DimseError("PROTOCOL_ERROR", "PDU too large")
            body = await asyncio.wait_for(self.r.readexactly(length), self.timeout)
        except asyncio.IncompleteReadError:
            raise DimseError("CONN_CLOSED", "the peer closed the connection") from None
        except asyncio.TimeoutError:
            raise DimseError("CONN_TIMEOUT", "no answer in time") from None
        if t == 0x07:
            raise DimseError("CONN_CLOSED", f"the peer aborted the association (source {body[2] if len(body) > 2 else '?'}, "
                                            f"reason {body[3] if len(body) > 3 else '?'})")
        return t, body

    async def write(self, data: bytes) -> None:
        self.w.write(data)
        await self.w.drain()

    # ---------------------------------------------------------- DIMSE
    async def send(self, pc_id: int, cmd: dict, data: bytes | None = None, name: str | None = None) -> None:
        if name:
            self._check(name)
        cmd = dict(cmd)
        cmd[0x00000800] = 0x0001 if data is not None else NO_DATASET
        for is_cmd, payload in ((True, D.command(cmd)), (False, data)):
            if payload is None:
                continue
            room = (self.peer_max or 1 << 20) - 6 - 6          # PDU header and one PDV header
            room = max(room, 64)
            chunks = [payload[k:k + room] for k in range(0, len(payload), room)] or [b""]
            for i, ch in enumerate(chunks):
                mch = (1 if is_cmd else 0) | (2 if i == len(chunks) - 1 else 0)
                pdv = struct.pack(">IBB", len(ch) + 2, pc_id, mch) + ch
                await self.write(struct.pack(">BBI", 0x04, 0, len(pdv)) + pdv)

    async def receive(self) -> tuple[int, dict, bytes | None]:
        """The next DIMSE message: (presentation context, command, data set bytes or None)."""
        cmd_buf, data_buf = bytearray(), bytearray()
        cmd, pc = None, None
        truncated = False
        while True:
            t, body = await self.read_pdu()
            if t == 0x05:                                         # A-RELEASE-RQ
                raise ReleaseRequested()
            if t != 0x04:
                raise DimseError("PROTOCOL_ERROR", f"unexpected PDU type {t}")
            pos = 0
            while pos + 6 <= len(body):
                ln, pc_id, mch = struct.unpack(">IBB", body[pos:pos + 6])
                frag = body[pos + 6:pos + 4 + ln]
                pos += 4 + ln
                pc = pc_id
                if mch & 1:
                    cmd_buf += frag
                    if mch & 2:
                        cmd = D.decode(bytes(cmd_buf), explicit=False)
                        if cmd.get(0x00000800, NO_DATASET) == NO_DATASET:
                            return pc, cmd, None
                else:
                    if len(data_buf) < self.max_dataset:
                        data_buf += frag
                    else:
                        truncated = True
                    if mch & 2:
                        if cmd is None:
                            raise DimseError("PROTOCOL_ERROR", "data set before its command")
                        cmd["_truncated"] = truncated
                        return pc, cmd, bytes(data_buf)

    def next_id(self) -> int:
        self.msg_id = self.msg_id % 0xFFFF + 1
        return self.msg_id

    async def release(self) -> None:
        try:
            self._check("RELEASE")
            await self.write(struct.pack(">BBI", 0x05, 0, 4) + b"\x00" * 4)
            t, _ = await asyncio.wait_for(self.read_pdu(), 3)
        except (DimseError, asyncio.TimeoutError, OSError, ConnectionError):
            pass
        self.close()

    async def abort(self) -> None:
        try:
            self._check("ABORT")
            await self.write(struct.pack(">BBI", 0x07, 0, 4) + b"\x00\x00\x00\x00")
        except (OSError, ConnectionError, DimseError):
            pass
        self.close()

    def close(self) -> None:
        try:
            self.w.close()
        except (OSError, RuntimeError):
            pass


class ReleaseRequested(Exception):
    pass


async def associate(host: str, port: int, calling: str, called: str, abstracts: list[tuple[str, list[str]]], *, guard=None,
                    timeout: float = 10.0, max_pdu: int = 16384, ssl=None) -> Link:
    """Open a TCP (or TLS) connection and negotiate an association as SCU."""
    if guard is not None:
        guard.check("ASSOCIATE")
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ssl, server_hostname=host if ssl else None), timeout)
    except asyncio.TimeoutError:
        raise DimseError("CONN_TIMEOUT", f"no connection to {host}:{port}") from None
    except ConnectionRefusedError:
        raise DimseError("CONN_REFUSED", f"{host}:{port} refused the connection") from None
    except OSError as e:
        code = "TLS_FAILED" if ssl is not None and "SSL" in type(e).__name__.upper() + str(e).upper() else "CONN_REFUSED"
        raise DimseError(code, f"{host}:{port}: {e}") from None
    link = Link(r, w, guard, timeout, max_pdu)
    contexts = [(1 + 2 * i, a, tss) for i, (a, tss) in enumerate(abstracts)]
    await link.write(assoc_rq(called, calling, contexts, max_pdu))
    t, body = await link.read_pdu()
    if t == 0x03:
        link.close()
        result, source, reason = body[1], body[2], body[3]
        code = "AUTH_FAILED" if (source, reason) in ((1, 3), (1, 7)) else "CONN_REFUSED"
        raise DimseError(code, f"association rejected ({'permanent' if result == 1 else 'transient'}): "
                               f"{REJECT_REASON.get((source, reason), f'source {source} reason {reason}')}")
    if t != 0x02:
        link.close()
        raise DimseError("PROTOCOL_ERROR", f"unexpected PDU type {t} instead of A-ASSOCIATE-AC")
    ac = parse_assoc(body)
    link.peer = ac
    link.peer_max = ac["max_pdu"]
    asked = {c[0]: c[1] for c in contexts}
    for pc in ac["contexts"]:
        if pc["result"] == 0 and pc["id"] in asked:
            link.contexts[pc["id"]] = (asked[pc["id"]], pc["ts"][0] if pc["ts"] else D.IMPLICIT_LE)
    return link


def context_for(link: Link, abstract: str) -> tuple[int, str]:
    for pc_id, (a, ts) in link.contexts.items():
        if a == abstract:
            return pc_id, ts
    raise DimseError("OP_UNSUPPORTED", f"the peer did not accept {abstract}")


async def c_echo(link: Link) -> int:
    pc, _ = context_for(link, VERIFICATION)
    mid = link.next_id()
    await link.send(pc, {0x00000002: VERIFICATION, 0x00000100: C_ECHO, 0x00000110: mid}, name="C-ECHO")
    _, rsp, _ = await link.receive()
    return rsp.get(0x00000900, 0xFFFF)


async def c_find(link: Link, abstract: str, identifier: dict, limit: int = 10000):
    """Yields each matching identifier (decoded); stops with C-CANCEL after `limit` matches. Returns the final status
    through the attribute `link.last_status`."""
    pc, ts = context_for(link, abstract)
    mid = link.next_id()
    explicit = ts != D.IMPLICIT_LE
    await link.send(pc, {0x00000002: abstract, 0x00000100: C_FIND, 0x00000110: mid, 0x00000700: 0},
                    D.encode(identifier, explicit), name="C-FIND")
    n = 0
    cancelled = False
    while True:
        _, rsp, data = await link.receive()
        status = rsp.get(0x00000900, 0xFFFF)
        if status in PENDING:
            n += 1
            if data is not None and n <= limit:
                yield D.decode_ts(data, ts)
            if n == limit and not cancelled:
                await link.send(pc, {0x00000100: C_CANCEL, 0x00000120: mid}, name="C-CANCEL")
                cancelled = True
            continue
        link.last_status = status
        link.last_cancelled = cancelled
        return
