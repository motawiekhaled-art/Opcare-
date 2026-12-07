"""HPACK header compression for HTTP/2 (RFC 7541), Opcare's own code: the decoder (static and dynamic tables, integer
and string literals, Huffman-coded strings) and a simple encoder (literal fields without indexing, no Huffman), which
every peer must accept. The Huffman table is the one of RFC 7541 Appendix B.
"""
from __future__ import annotations

STATIC = [None, (":authority", ""), (":method", "GET"), (":method", "POST"), (":path", "/"), (":path", "/index.html"),
          (":scheme", "http"), (":scheme", "https"), (":status", "200"), (":status", "204"), (":status", "206"), (":status", "304"),
          (":status", "400"), (":status", "404"), (":status", "500"), ("accept-charset", ""), ("accept-encoding", "gzip, deflate"),
          ("accept-language", ""), ("accept-ranges", ""), ("accept", ""), ("access-control-allow-origin", ""), ("age", ""), ("allow", ""),
          ("authorization", ""), ("cache-control", ""), ("content-disposition", ""), ("content-encoding", ""), ("content-language", ""),
          ("content-length", ""), ("content-location", ""), ("content-range", ""), ("content-type", ""), ("cookie", ""), ("date", ""),
          ("etag", ""), ("expect", ""), ("expires", ""), ("from", ""), ("host", ""), ("if-match", ""), ("if-modified-since", ""),
          ("if-none-match", ""), ("if-range", ""), ("if-unmodified-since", ""), ("last-modified", ""), ("link", ""), ("location", ""),
          ("max-forwards", ""), ("proxy-authenticate", ""), ("proxy-authorization", ""), ("range", ""), ("referer", ""), ("refresh", ""),
          ("retry-after", ""), ("server", ""), ("set-cookie", ""), ("strict-transport-security", ""), ("transfer-encoding", ""),
          ("user-agent", ""), ("vary", ""), ("via", ""), ("www-authenticate", "")]

HUFFMAN_CODES = [
    0x1ff8, 0x7fffd8, 0xfffffe2, 0xfffffe3, 0xfffffe4, 0xfffffe5, 0xfffffe6, 0xfffffe7, 0xfffffe8, 0xffffea,
    0x3ffffffc, 0xfffffe9, 0xfffffea, 0x3ffffffd, 0xfffffeb, 0xfffffec, 0xfffffed, 0xfffffee, 0xfffffef, 0xffffff0,
    0xffffff1, 0xffffff2, 0x3ffffffe, 0xffffff3, 0xffffff4, 0xffffff5, 0xffffff6, 0xffffff7, 0xffffff8, 0xffffff9,
    0xffffffa, 0xffffffb, 0x14, 0x3f8, 0x3f9, 0xffa, 0x1ff9, 0x15, 0xf8, 0x7fa,
    0x3fa, 0x3fb, 0xf9, 0x7fb, 0xfa, 0x16, 0x17, 0x18, 0x0, 0x1,
    0x2, 0x19, 0x1a, 0x1b, 0x1c, 0x1d, 0x1e, 0x1f, 0x5c, 0xfb,
    0x7ffc, 0x20, 0xffb, 0x3fc, 0x1ffa, 0x21, 0x5d, 0x5e, 0x5f, 0x60,
    0x61, 0x62, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6a,
    0x6b, 0x6c, 0x6d, 0x6e, 0x6f, 0x70, 0x71, 0x72, 0xfc, 0x73,
    0xfd, 0x1ffb, 0x7fff0, 0x1ffc, 0x3ffc, 0x22, 0x7ffd, 0x3, 0x23, 0x4,
    0x24, 0x5, 0x25, 0x26, 0x27, 0x6, 0x74, 0x75, 0x28, 0x29,
    0x2a, 0x7, 0x2b, 0x76, 0x2c, 0x8, 0x9, 0x2d, 0x77, 0x78,
    0x79, 0x7a, 0x7b, 0x7ffe, 0x7fc, 0x3ffd, 0x1ffd, 0xffffffc, 0xfffe6, 0x3fffd2,
    0xfffe7, 0xfffe8, 0x3fffd3, 0x3fffd4, 0x3fffd5, 0x7fffd9, 0x3fffd6, 0x7fffda, 0x7fffdb, 0x7fffdc,
    0x7fffdd, 0x7fffde, 0xffffeb, 0x7fffdf, 0xffffec, 0xffffed, 0x3fffd7, 0x7fffe0, 0xffffee, 0x7fffe1,
    0x7fffe2, 0x7fffe3, 0x7fffe4, 0x1fffdc, 0x3fffd8, 0x7fffe5, 0x3fffd9, 0x7fffe6, 0x7fffe7, 0xffffef,
    0x3fffda, 0x1fffdd, 0xfffe9, 0x3fffdb, 0x3fffdc, 0x7fffe8, 0x7fffe9, 0x1fffde, 0x7fffea, 0x3fffdd,
    0x3fffde, 0xfffff0, 0x1fffdf, 0x3fffdf, 0x7fffeb, 0x7fffec, 0x1fffe0, 0x1fffe1, 0x3fffe0, 0x1fffe2,
    0x7fffed, 0x3fffe1, 0x7fffee, 0x7fffef, 0xfffea, 0x3fffe2, 0x3fffe3, 0x3fffe4, 0x7ffff0, 0x3fffe5,
    0x3fffe6, 0x7ffff1, 0x3ffffe0, 0x3ffffe1, 0xfffeb, 0x7fff1, 0x3fffe7, 0x7ffff2, 0x3fffe8, 0x1ffffec,
    0x3ffffe2, 0x3ffffe3, 0x3ffffe4, 0x7ffffde, 0x7ffffdf, 0x3ffffe5, 0xfffff1, 0x1ffffed, 0x7fff2, 0x1fffe3,
    0x3ffffe6, 0x7ffffe0, 0x7ffffe1, 0x3ffffe7, 0x7ffffe2, 0xfffff2, 0x1fffe4, 0x1fffe5, 0x3ffffe8, 0x3ffffe9,
    0xffffffd, 0x7ffffe3, 0x7ffffe4, 0x7ffffe5, 0xfffec, 0xfffff3, 0xfffed, 0x1fffe6, 0x3fffe9, 0x1fffe7,
    0x1fffe8, 0x7ffff3, 0x3fffea, 0x3fffeb, 0x1ffffee, 0x1ffffef, 0xfffff4, 0xfffff5, 0x3ffffea, 0x7ffff4,
    0x3ffffeb, 0x7ffffe6, 0x3ffffec, 0x3ffffed, 0x7ffffe7, 0x7ffffe8, 0x7ffffe9, 0x7ffffea, 0x7ffffeb, 0xffffffe,
    0x7ffffec, 0x7ffffed, 0x7ffffee, 0x7ffffef, 0x7fffff0, 0x3ffffee, 0x3fffffff]
HUFFMAN_LENGTHS = [
    13, 23, 28, 28, 28, 28, 28, 28, 28, 24, 30, 28, 28, 30, 28, 28, 28, 28, 28, 28, 28, 28, 30, 28, 28, 28, 28, 28, 28, 28,
    28, 28, 6, 10, 10, 12, 13, 6, 8, 11, 10, 10, 8, 11, 8, 6, 6, 6, 5, 5, 5, 6, 6, 6, 6, 6, 6, 6, 7, 8,
    15, 6, 12, 10, 13, 6, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 8, 7,
    8, 13, 19, 13, 14, 6, 15, 5, 6, 5, 6, 5, 6, 6, 6, 5, 7, 7, 6, 6, 6, 5, 6, 7, 6, 5, 5, 6, 7, 7,
    7, 7, 7, 15, 11, 14, 13, 28, 20, 22, 20, 20, 22, 22, 22, 23, 22, 23, 23, 23, 23, 23, 24, 23, 24, 24, 22, 23, 24, 23,
    23, 23, 23, 21, 22, 23, 22, 23, 23, 24, 22, 21, 20, 22, 22, 23, 23, 21, 23, 22, 22, 24, 21, 22, 23, 23, 21, 21, 22, 21,
    23, 22, 23, 23, 20, 22, 22, 22, 23, 22, 22, 23, 26, 26, 20, 19, 22, 23, 22, 25, 26, 26, 26, 27, 27, 26, 24, 25, 19, 21,
    26, 27, 27, 26, 27, 24, 21, 21, 26, 26, 28, 27, 27, 27, 20, 24, 20, 21, 22, 21, 21, 23, 22, 22, 25, 25, 24, 24, 26, 23,
    26, 27, 26, 26, 27, 27, 27, 27, 27, 28, 27, 27, 27, 27, 27, 26, 30]


class HpackError(ValueError):
    pass


def _tree():
    root: dict = {}
    for sym, (code, n) in enumerate(zip(HUFFMAN_CODES, HUFFMAN_LENGTHS)):
        node = root
        for i in range(n - 1, -1, -1):
            b = (code >> i) & 1
            if i == 0:
                node[b] = sym
            else:
                node = node.setdefault(b, {})
    return root


_ROOT = _tree()


def huffman_decode(data: bytes) -> bytes:
    out = bytearray()
    node, depth, ones = _ROOT, 0, True
    for byte in data:
        for i in range(7, -1, -1):
            b = (byte >> i) & 1
            nxt = node.get(b)
            if nxt is None:
                raise HpackError("invalid Huffman code")
            depth += 1
            ones = ones and b == 1
            if isinstance(nxt, int):
                if nxt == 256:
                    raise HpackError("EOS in a Huffman string")
                out.append(nxt)
                node, depth, ones = _ROOT, 0, True
            else:
                node = nxt
    if depth > 7 or not ones:
        raise HpackError("invalid Huffman padding")
    return bytes(out)


def huffman_encode(data: bytes) -> bytes:
    acc, n = 0, 0
    for b in data:
        acc = (acc << HUFFMAN_LENGTHS[b]) | HUFFMAN_CODES[b]
        n += HUFFMAN_LENGTHS[b]
    pad = (-n) % 8
    acc = (acc << pad) | ((1 << pad) - 1)
    return (acc).to_bytes((n + pad) // 8, "big") if n + pad else b""


def _int(data: bytes, pos: int, prefix: int) -> tuple[int, int]:
    mask = (1 << prefix) - 1
    v = data[pos] & mask
    pos += 1
    if v < mask:
        return v, pos
    m = 0
    while True:
        if pos >= len(data):
            raise HpackError("integer cut short")
        b = data[pos]
        pos += 1
        v += (b & 0x7F) << m
        m += 7
        if not b & 0x80:
            return v, pos
        if m > 35:
            raise HpackError("integer too large")


def _str(data: bytes, pos: int) -> tuple[str, int]:
    if pos >= len(data):
        raise HpackError("string cut short")
    huff = data[pos] & 0x80
    n, pos = _int(data, pos, 7)
    raw = data[pos:pos + n]
    if len(raw) < n:
        raise HpackError("string cut short")
    return (huffman_decode(raw) if huff else raw).decode("utf-8", "replace"), pos + n


def enc_int(v: int, prefix: int, flags: int = 0) -> bytes:
    mask = (1 << prefix) - 1
    if v < mask:
        return bytes([flags | v])
    out = bytearray([flags | mask])
    v -= mask
    while v >= 128:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


class Decoder:
    def __init__(self, max_size: int = 4096):
        self.dynamic: list[tuple[str, str]] = []
        self.max_size = self.limit = max_size

    def _size(self) -> int:
        return sum(len(k) + len(v) + 32 for k, v in self.dynamic)

    def _add(self, k: str, v: str) -> None:
        self.dynamic.insert(0, (k, v))
        while self.dynamic and self._size() > self.max_size:
            self.dynamic.pop()

    def _get(self, i: int) -> tuple[str, str]:
        if 0 < i < len(STATIC):
            return STATIC[i]
        j = i - len(STATIC)
        if 0 <= j < len(self.dynamic):
            return self.dynamic[j]
        raise HpackError(f"header index {i} out of range")

    def decode(self, data: bytes) -> list[tuple[str, str]]:
        out, pos = [], 0
        while pos < len(data):
            b = data[pos]
            if b & 0x80:                                              # indexed field
                i, pos = _int(data, pos, 7)
                out.append(self._get(i))
            elif b & 0x40:                                            # literal with incremental indexing
                i, pos = _int(data, pos, 6)
                k = self._get(i)[0] if i else None
                if k is None:
                    k, pos = _str(data, pos)
                v, pos = _str(data, pos)
                self._add(k, v)
                out.append((k, v))
            elif b & 0x20:                                            # dynamic table size update
                n, pos = _int(data, pos, 5)
                if n > self.limit:
                    raise HpackError("table size above the limit")
                self.max_size = n
                while self.dynamic and self._size() > n:
                    self.dynamic.pop()
            else:                                                     # literal without indexing / never indexed
                i, pos = _int(data, pos, 4)
                k = self._get(i)[0] if i else None
                if k is None:
                    k, pos = _str(data, pos)
                v, pos = _str(data, pos)
                out.append((k, v))
        return out


def encode(headers: list[tuple[str, str]]) -> bytes:
    """Literal header fields without indexing (new names), never Huffman-coded: valid for every decoder."""
    out = bytearray()
    for k, v in headers:
        kb, vb = k.encode(), v.encode()
        out += b"\x00" + enc_int(len(kb), 7) + kb + enc_int(len(vb), 7) + vb
    return bytes(out)
