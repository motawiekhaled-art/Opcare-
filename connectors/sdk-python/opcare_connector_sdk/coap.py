"""CoAP (RFC 7252) message layer with Observe (RFC 7641) and block-wise transfer (RFC 7959), Opcare code, plus the
payload formats IoT devices send: CBOR (RFC 8949, decoding), SenML JSON / CBOR (RFC 8428) and CoRE link format
(RFC 6690). Used by the CoAP connector (client role) and the LwM2M connector (server role for registrations, client
role for Read / Observe / Discover).

The endpoint runs over anything that sends and receives datagrams: a UDP socket (one or many peers) or a DTLS
association from opcare_connector_sdk.dtls. Confirmable messages are retransmitted with the RFC 7252 timing, duplicate
confirmable messages are answered from a cache, and responses are matched by token.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import struct
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

CON, NON, ACK, RST = 0, 1, 2, 3
GET, POST, PUT, DELETE, FETCH = 1, 2, 3, 4, 5
O_IF_MATCH, O_URI_HOST, O_ETAG, O_OBSERVE, O_URI_PORT, O_LOCATION_PATH, O_URI_PATH, O_CONTENT_FORMAT = 1, 3, 4, 6, 7, 8, 11, 12
O_MAX_AGE, O_URI_QUERY, O_ACCEPT, O_LOCATION_QUERY, O_BLOCK2, O_BLOCK1, O_SIZE2 = 14, 15, 17, 20, 23, 27, 28
ACK_TIMEOUT, ACK_RANDOM_FACTOR, MAX_RETRANSMIT = 2.0, 1.5, 4
CF_TEXT, CF_LINK, CF_OCTETS, CF_JSON, CF_CBOR, CF_SENML_JSON, CF_SENML_CBOR = 0, 40, 42, 50, 60, 110, 112
CF_LWM2M_TLV, CF_LWM2M_JSON, CF_LWM2M_CBOR = 11542, 11543, 11544
FORMATS = {0: "text/plain", 40: "application/link-format", 42: "application/octet-stream", 50: "application/json", 60: "application/cbor",
           110: "application/senml+json", 112: "application/senml+cbor", 11542: "application/vnd.oma.lwm2m+tlv",
           11543: "application/vnd.oma.lwm2m+json", 11544: "application/vnd.oma.lwm2m+cbor"}
CODE_NAMES = {0x41: "2.01 Created", 0x42: "2.02 Deleted", 0x43: "2.03 Valid", 0x44: "2.04 Changed", 0x45: "2.05 Content", 0x5F: "2.31 Continue",
              0x80: "4.00 Bad Request", 0x81: "4.01 Unauthorized", 0x82: "4.02 Bad Option", 0x83: "4.03 Forbidden", 0x84: "4.04 Not Found",
              0x85: "4.05 Method Not Allowed", 0x86: "4.06 Not Acceptable", 0x88: "4.08 Request Entity Incomplete", 0x8C: "4.12 Precondition Failed",
              0x8D: "4.13 Request Entity Too Large", 0x8F: "4.15 Unsupported Content-Format", 0xA0: "5.00 Internal Server Error",
              0xA1: "5.01 Not Implemented", 0xA2: "5.02 Bad Gateway", 0xA3: "5.03 Service Unavailable", 0xA4: "5.04 Gateway Timeout"}


def code(c: int, d: int) -> int:
    return (c << 5) | d


def code_text(c: int) -> str:
    return CODE_NAMES.get(c, f"{c >> 5}.{c & 31:02d}")


CONTENT, CREATED, CHANGED, DELETED, NOT_FOUND, BAD_REQUEST, METHOD_NOT_ALLOWED, UNAUTHORIZED, FORBIDDEN = \
    code(2, 5), code(2, 1), code(2, 4), code(2, 2), code(4, 4), code(4, 0), code(4, 5), code(4, 1), code(4, 3)


class CoapError(Exception):
    def __init__(self, message: str, code_: int = 0):
        super().__init__(message)
        self.code = code_


# ---------------------------------------------------------------- messages
@dataclass
class Message:
    mtype: int = CON
    code: int = GET
    mid: int = 0
    token: bytes = b""
    options: list[tuple[int, bytes]] = field(default_factory=list)
    payload: bytes = b""

    def opt(self, number: int) -> bytes | None:
        return next((v for n, v in self.options if n == number), None)

    def opts(self, number: int) -> list[bytes]:
        return [v for n, v in self.options if n == number]

    def uint(self, number: int) -> int | None:
        v = self.opt(number)
        return int.from_bytes(v, "big") if v is not None else None

    @property
    def path(self) -> str:
        return "/" + "/".join(v.decode("utf-8", "replace") for v in self.opts(O_URI_PATH))

    @property
    def query(self) -> dict[str, str]:
        out = {}
        for v in self.opts(O_URI_QUERY):
            k, _, val = v.decode("utf-8", "replace").partition("=")
            out[k] = val
        return out

    @property
    def content_format(self) -> int | None:
        return self.uint(O_CONTENT_FORMAT)

    @property
    def is_request(self) -> bool:
        return 1 <= self.code <= 31

    @property
    def is_response(self) -> bool:
        return self.code >= 64


def uint_bytes(v: int) -> bytes:
    return v.to_bytes((v.bit_length() + 7) // 8, "big") if v else b""


def encode(m: Message) -> bytes:
    out = bytearray([0x40 | (m.mtype << 4) | len(m.token), m.code]) + struct.pack(">H", m.mid) + m.token
    last = 0
    for number, value in sorted(m.options, key=lambda o: o[0]):
        delta, ln = number - last, len(value)
        last = number

        def nib(x):
            return (x, b"") if x < 13 else (13, bytes([x - 13])) if x < 269 else (14, struct.pack(">H", x - 269))
        dn, dext = nib(delta)
        ln_, lext = nib(ln)
        out += bytes([(dn << 4) | ln_]) + dext + lext + value
    if m.payload:
        out += b"\xff" + m.payload
    return bytes(out)


def decode(data: bytes) -> Message:
    if len(data) < 4 or data[0] >> 6 != 1:
        raise CoapError("not a CoAP message")
    tkl = data[0] & 0x0F
    if tkl > 8:
        raise CoapError("bad token length")
    m = Message((data[0] >> 4) & 3, data[1], struct.unpack_from(">H", data, 2)[0], data[4:4 + tkl])
    i, number = 4 + tkl, 0
    while i < len(data):
        if data[i] == 0xFF:
            m.payload = data[i + 1:]
            break
        dn, ln = data[i] >> 4, data[i] & 0x0F
        i += 1

        def ext(x):
            nonlocal i
            if x == 13:
                i += 1
                return data[i - 1] + 13
            if x == 14:
                i += 2
                return struct.unpack_from(">H", data, i - 2)[0] + 269
            if x == 15:
                raise CoapError("reserved option nibble")
            return x
        number += ext(dn)
        ln = ext(ln)
        m.options.append((number, data[i:i + ln]))
        i += ln
    return m


def block_option(num: int, more: bool, szx: int) -> bytes:
    return uint_bytes((num << 4) | (8 if more else 0) | szx)


def parse_block(v: bytes) -> tuple[int, bool, int]:
    n = int.from_bytes(v, "big")
    return n >> 4, bool(n & 8), n & 7


def path_options(path: str) -> list[tuple[int, bytes]]:
    path, _, query = path.partition("?")
    out = [(O_URI_PATH, seg.encode()) for seg in path.strip("/").split("/") if seg]
    out += [(O_URI_QUERY, q.encode()) for q in query.split("&") if q]
    return out


# ---------------------------------------------------------------- endpoint
@dataclass
class _Pending:
    future: asyncio.Future
    observe: Callable[[Message], None] | None = None


class Endpoint:
    """CoAP message layer for one transport. send_to(peer, bytes) transmits; feed(peer, bytes) receives.
    handler(peer, request) -> response Message (code, options, payload) or None serves incoming requests."""

    def __init__(self, send_to: Callable[[object, bytes], None], handler: Callable[[object, Message], Awaitable[Message | None]] | None = None):
        self.send_to, self.handler = send_to, handler
        self.mid = random.randrange(0x10000)
        self.pending: dict[tuple, _Pending] = {}                  # (peer, token) -> waiter
        self.observers: dict[tuple, Callable[[Message], None]] = {}
        self.retransmit: dict[tuple, asyncio.Task] = {}           # (peer, mid) -> task
        self.mid_token: dict[tuple, bytes] = {}                   # (peer, mid) of our confirmable requests -> token
        self.seen: dict[tuple, tuple[float, bytes | None]] = {}   # duplicate detection: (peer, mid) -> (time, response)
        self.stats = {"sent": 0, "received": 0, "retransmissions": 0, "timeouts": 0, "notifications": 0}

    def next_mid(self) -> int:
        self.mid = (self.mid + 1) & 0xFFFF
        return self.mid

    def _send(self, peer, m: Message) -> None:
        self.stats["sent"] += 1
        self.send_to(peer, encode(m))

    async def request(self, peer, method: int, path: str, *, options: list | None = None, payload: bytes = b"", confirmable: bool = True,
                      timeout_s: float = 30.0, observe: Callable[[Message], None] | None = None, token: bytes | None = None) -> Message:
        """Send a request and wait for its response (piggybacked or separate). With observe, later notifications with
        the same token go to that callback until cancel_observe()."""
        tok = token or os.urandom(4)
        m = Message(CON if confirmable else NON, method, self.next_mid(), tok, path_options(path) + list(options or []), payload)
        fut = asyncio.get_running_loop().create_future()
        self.pending[(peer, tok)] = _Pending(fut, observe)
        if observe:
            self.observers[(peer, tok)] = observe
        try:
            self._send(peer, m)
            if confirmable:
                self.mid_token[(peer, m.mid)] = tok
                self.retransmit[(peer, m.mid)] = asyncio.get_running_loop().create_task(self._retransmit(peer, m, fut))
            return await asyncio.wait_for(asyncio.shield(fut), timeout_s)
        except asyncio.TimeoutError:
            self.stats["timeouts"] += 1
            self.observers.pop((peer, tok), None)
            raise CoapError(f"no answer to {path}") from None
        finally:
            self.pending.pop((peer, tok), None)
            self.mid_token.pop((peer, m.mid), None)
            t = self.retransmit.pop((peer, m.mid), None)
            if t:
                t.cancel()

    async def _retransmit(self, peer, m: Message, fut: asyncio.Future) -> None:
        delay = ACK_TIMEOUT * random.uniform(1, ACK_RANDOM_FACTOR)
        for _ in range(MAX_RETRANSMIT):
            await asyncio.sleep(delay)
            if fut.done():
                return
            self.stats["retransmissions"] += 1
            self._send(peer, m)
            delay *= 2
        await asyncio.sleep(delay)
        if not fut.done():
            fut.set_exception(CoapError(f"no acknowledgement after {MAX_RETRANSMIT} retransmissions"))

    def acked(self, peer, mid: int) -> None:
        t = self.retransmit.pop((peer, mid), None)
        if t:
            t.cancel()

    def cancel_observe(self, peer, token: bytes) -> None:
        self.observers.pop((peer, token), None)

    async def get(self, peer, path: str, *, accept: int | None = None, timeout_s: float = 30.0, confirmable: bool = True,
                  block_szx: int = 6) -> Message:
        """GET with block-wise transfer of large responses (RFC 7959): returns one Message with the whole payload."""
        opts = [(O_ACCEPT, uint_bytes(accept))] if accept is not None else []
        r = await self.request(peer, GET, path, options=opts, timeout_s=timeout_s, confirmable=confirmable)
        b2 = r.opt(O_BLOCK2)
        if b2 is None or r.code != CONTENT:
            return r
        body, (num, more, szx) = bytearray(r.payload), parse_block(b2)
        while more:
            if len(body) > 1 << 20:
                raise CoapError("response larger than 1 MiB")
            r2 = await self.request(peer, GET, path, options=opts + [(O_BLOCK2, block_option(num + 1, False, szx))], timeout_s=timeout_s)
            if r2.code != CONTENT or r2.opt(O_BLOCK2) is None:
                raise CoapError(f"block-wise transfer broken at block {num + 1}: {code_text(r2.code)}", r2.code)
            num, more, szx = parse_block(r2.opt(O_BLOCK2))
            body += r2.payload
        r.payload = bytes(body)
        r.options = [(n, v) for n, v in r.options if n != O_BLOCK2]
        return r

    def feed(self, peer, data: bytes) -> None:
        try:
            m = decode(data)
        except (CoapError, IndexError, struct.error):
            return
        self.stats["received"] += 1
        now = time.monotonic()
        if len(self.seen) > 2000:
            self.seen = {k: v for k, v in self.seen.items() if now - v[0] < 247}
        if m.mtype in (ACK, RST):
            self.acked(peer, m.mid)
            if m.mtype == RST:
                tok = self.mid_token.pop((peer, m.mid), None)
                w = self.pending.get((peer, tok)) if tok is not None else None
                if w and not w.future.done():
                    w.future.set_exception(CoapError("the device reset the request (RST)"))
                return
        if m.is_response:
            key = (peer, m.token)
            if m.mtype == CON:
                self._send(peer, Message(ACK, 0, m.mid))
            w = self.pending.get(key)
            if w and not w.future.done():
                w.future.set_result(m)
                return
            cb = self.observers.get(key)
            if cb and m.opt(O_OBSERVE) is not None:
                self.stats["notifications"] += 1
                cb(m)
            elif m.mtype in (CON, NON) and not cb and m.opt(O_OBSERVE) is not None:
                self._send(peer, Message(RST, 0, m.mid))         # a notification nobody wants: stop it (RFC 7641 3.6)
            return
        if m.is_request:
            dup = self.seen.get((peer, m.mid))
            if dup and m.mtype == CON:
                if dup[1]:
                    self.send_to(peer, dup[1])
                return
            self.seen[(peer, m.mid)] = (now, None)
            if self.handler is None:
                if m.mtype == CON:
                    self._send(peer, Message(ACK, METHOD_NOT_ALLOWED, m.mid, m.token))
                return
            asyncio.get_running_loop().create_task(self._serve(peer, m))

    async def _serve(self, peer, req: Message) -> None:
        try:
            resp = await self.handler(peer, req)
        except Exception:                                        # noqa: BLE001 — a handler error is a 5.00 to the peer
            resp = Message(code=code(5, 0))
        if resp is None:
            return
        resp.mtype = ACK if req.mtype == CON else NON
        resp.mid = req.mid if req.mtype == CON else self.next_mid()
        resp.token = req.token
        raw = encode(resp)
        self.seen[(peer, req.mid)] = (time.monotonic(), raw)
        self.stats["sent"] += 1
        self.send_to(peer, raw)

    def close(self) -> None:
        for t in self.retransmit.values():
            t.cancel()
        self.retransmit.clear()
        for w in self.pending.values():
            if not w.future.done():
                w.future.set_exception(CoapError("endpoint closed"))
        self.observers.clear()


# ---------------------------------------------------------------- CBOR (decoding only)
class _Cbor:
    def __init__(self, b: bytes):
        self.b, self.i = b, 0

    def byte(self) -> int:
        self.i += 1
        return self.b[self.i - 1]

    def take(self, n: int) -> bytes:
        if self.i + n > len(self.b):
            raise ValueError("truncated CBOR")
        self.i += n
        return self.b[self.i - n:self.i]

    def arg(self, info: int):
        if info < 24:
            return info
        if info in (24, 25, 26, 27):
            return int.from_bytes(self.take(1 << (info - 24)), "big")
        if info == 31:
            return None                                          # indefinite length
        raise ValueError("bad CBOR additional information")

    def item(self):
        ib = self.byte()
        major, info = ib >> 5, ib & 31
        if major == 7:
            if info == 20:
                return False
            if info == 21:
                return True
            if info in (22, 23):
                return None
            if info == 25:
                h = struct.unpack(">H", self.take(2))[0]
                s, e, f = h >> 15, (h >> 10) & 31, h & 1023
                v = (f / 1024) * 2 ** -14 if e == 0 else float("inf") if e == 31 else (1 + f / 1024) * 2 ** (e - 15)
                return -v if s else v
            if info == 26:
                return struct.unpack(">f", self.take(4))[0]
            if info == 27:
                return struct.unpack(">d", self.take(8))[0]
            if info == 31:
                return _BREAK
            return info
        n = self.arg(info)
        if major == 0:
            return n
        if major == 1:
            return -1 - n
        if major in (2, 3):
            if n is None:
                parts = []
                while (p := self.item()) is not _BREAK:
                    parts.append(p)
                return (b"" if major == 2 else "").join(parts)
            raw = self.take(n)
            return raw if major == 2 else raw.decode("utf-8", "replace")
        if major == 4:
            out = []
            while n is None or len(out) < n:
                v = self.item()
                if v is _BREAK:
                    break
                out.append(v)
            return out
        if major == 5:
            out = {}
            k = 0
            while n is None or k < n:
                key = self.item()
                if key is _BREAK:
                    break
                out[key] = self.item()
                k += 1
            return out
        if major == 6:
            return self.item()                                   # tags: the tagged value
        raise ValueError("bad CBOR")


_BREAK = object()


def cbor_loads(b: bytes):
    d = _Cbor(b)
    v = d.item()
    return v


# ---------------------------------------------------------------- SenML (RFC 8428)
SENML_CBOR_LABELS = {-2: "bn", -3: "bt", -4: "bu", -5: "bv", -6: "bs", -1: "bver", 0: "n", 1: "u", 2: "v", 3: "vs", 4: "vb", 5: "s", 6: "t", 7: "ut", 8: "vd"}


def senml(records: list) -> list[dict]:
    """SenML pack (already parsed JSON, or CBOR with integer labels) -> resolved records {name, value, unit, time}."""
    out, bn, bt, bu, bv = [], "", 0.0, None, 0
    for r in records:
        if not isinstance(r, dict):
            continue
        r = {SENML_CBOR_LABELS.get(k, k): v for k, v in r.items()}
        bn = r.get("bn", bn)
        bt = r.get("bt", bt)
        bu = r.get("bu", bu)
        bv = r.get("bv", bv)
        name = bn + str(r.get("n", ""))
        if "v" in r:
            value = r["v"] + bv if bv else r["v"]                  # a base value only when there is one: integers stay integers
        elif "vs" in r:
            value = r["vs"]
        elif "vb" in r:
            value = r["vb"]
        elif "vd" in r:
            value = r["vd"]
        elif "vlo" in r:
            value = r["vlo"]
        else:
            value = None
        out.append({"name": name, "value": value, "unit": r.get("u", bu), "time": bt + r.get("t", 0)})
    return out


def senml_loads(payload: bytes, fmt: int) -> list[dict]:
    return senml(cbor_loads(payload) if fmt == CF_SENML_CBOR else json.loads(payload))


# ---------------------------------------------------------------- CoRE link format (RFC 6690)
LINK_RE = re.compile(r'<([^>]*)>((?:;[^,;"=]+(?:="[^"]*"|=[^,;]*)?)*)')


def parse_links(text: str) -> list[dict]:
    out = []
    for m in LINK_RE.finditer(text):
        attrs = {}
        for a in re.finditer(r';([^,;=]+)(?:="([^"]*)"|=([^,;]*))?', m.group(2)):
            attrs[a.group(1).strip()] = a.group(2) if a.group(2) is not None else (a.group(3) if a.group(3) is not None else True)
        out.append({"href": m.group(1), **attrs})
    return out


# ---------------------------------------------------------------- payload -> value
def payload_value(payload: bytes, fmt: int | None, pointer: str | None = None):
    """Decode a response payload to one value: text (number when it looks like one), JSON / CBOR (with an optional
    JSON pointer, e.g. /temp or /0/v), SenML (pointer = record name, default the first record), octets (hex)."""
    if fmt in (CF_SENML_JSON, CF_SENML_CBOR):
        recs = senml_loads(payload, fmt)
        if not recs:
            raise CoapError("empty SenML pack")
        if pointer:
            want = pointer.lstrip("/")
            r = next((x for x in recs if x["name"] == want or x["name"].endswith("/" + want) or x["name"].endswith(want)), None)
            if r is None:
                raise CoapError(f"no SenML record '{want}' (have: {', '.join(x['name'] for x in recs[:10])})")
            return r["value"]
        return recs[0]["value"]
    if fmt in (CF_JSON, CF_CBOR):
        doc = json.loads(payload) if fmt == CF_JSON else cbor_loads(payload)
        return json_pointer(doc, pointer) if pointer else doc
    if fmt == CF_OCTETS:
        return payload.hex()
    text = payload.decode("utf-8", "replace").strip()
    if pointer and text[:1] in "{[":
        return json_pointer(json.loads(text), pointer)
    return number_or_text(text)


def number_or_text(text: str):
    if re.fullmatch(r"[-+]?\d+", text):
        return int(text)
    try:
        return float(text) if re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", text) else text
    except ValueError:
        return text


def json_pointer(doc, pointer: str):
    cur = doc
    for raw in pointer.strip("/").split("/") if pointer.strip("/") else []:
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            cur = cur[int(key)]
        elif isinstance(cur, dict):
            cur = cur[key] if key in cur else cur[int(key)] if key.lstrip("-").isdigit() and int(key) in cur else cur[key]
        else:
            raise KeyError(key)
    return cur
