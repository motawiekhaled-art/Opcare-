"""MLLP framing (HL7 v2 Minimal Lower Layer Protocol, release 2): <VT> message <FS><CR>."""
from __future__ import annotations

import asyncio

VT, FS, CR = b"\x0b", b"\x1c", b"\x0d"


class MllpError(ValueError):
    pass


async def read_frame(reader: asyncio.StreamReader, max_bytes: int) -> bytes | None:
    """The next message, or None when the peer closed the connection. Bytes before <VT> are skipped."""
    while True:
        b = await reader.read(1)
        if not b:
            return None
        if b == VT:
            break
    buf = bytearray()
    while True:
        try:
            chunk = await reader.readuntil(FS)
        except asyncio.IncompleteReadError:
            return None
        except asyncio.LimitOverrunError as exc:
            chunk = await reader.read(exc.consumed)
            buf += chunk
            if len(buf) > max_bytes:
                raise MllpError(f"message larger than {max_bytes // 1024} kB") from None
            continue
        buf += chunk[:-1]
        if len(buf) > max_bytes:
            raise MllpError(f"message larger than {max_bytes // 1024} kB")
        nxt = await reader.read(1)
        if nxt == CR:
            return bytes(buf)
        if not nxt:
            return bytes(buf)                   # tolerate a missing final CR at close
        buf += FS + nxt                         # a stray FS inside the message (not MLLP-conform, but seen)


async def write_frame(writer: asyncio.StreamWriter, data: bytes) -> None:
    writer.write(VT + data + FS + CR)
    await writer.drain()
