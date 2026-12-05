"""IEC 62056-21 meters for tests and the demo: a TCP port (as an optical head on a serial-to-Ethernet gateway) with one
or more meters, each answering the sign-on with its address ("/?!" or "/?<address>!") and a mode C data readout.
The programming option and anything else is refused and recorded.

    sim = Iec62056Line(); await sim.start()        # sim.port
"""
from __future__ import annotations

import asyncio
import math
import os
import time
from datetime import datetime, timezone

STX, ETX, ACK = 0x02, 0x03, 0x06


def bcc(data: bytes) -> int:
    x = 0
    for b in data:
        x ^= b
    return x


class Meter:
    def __init__(self, address: str, number: str, ident: str = "OPC5EM-C4", baud_char: str = "5", phase: float = 0.0):
        self.address, self.number, self.ident, self.baud_char, self.phase = address, number, ident, baud_char, phase
        self.t0 = time.time()

    def lines(self) -> list[str]:
        t = time.time() - self.t0 + self.phase
        now = datetime.now(timezone.utc)
        kwh = 12345.678 + (time.time() - 1.764e9) / 3600 * 2.4
        return ["F.F(00000000)", f"0.0.0({self.number})", f"C.1.0({self.number})", f"0.9.1({now:%H:%M:%S})", f"0.9.2({now:%y-%m-%d})",
                f"1.8.0({kwh:010.3f}*kWh)", f"1.8.1({kwh * 0.62:010.3f}*kWh)", f"1.8.2({kwh * 0.38:010.3f}*kWh)",
                f"2.8.0({kwh * 0.08:010.3f}*kWh)", f"32.7.0({230 + 2 * math.sin(t / 20):05.1f}*V)",
                f"52.7.0({229.5 + 2 * math.sin(t / 22):05.1f}*V)", f"72.7.0({231 + 2 * math.sin(t / 24):05.1f}*V)",
                f"31.7.0({10.5 + math.sin(t / 30):06.2f}*A)", f"14.7.0({50 + 0.02 * math.sin(t / 15):05.2f}*Hz)",
                f"1.6.0({2.345:06.3f}*kW)({now:%y-%m-%d} 10:15)", "C.7.0(0003)",
                "99.1.0(OPCARE DEMO METER)"]


class Iec62056Line:
    def __init__(self, meters: list[Meter] | None = None, host: str = "127.0.0.1"):
        self.meters = meters or [Meter("418", "OPC2026000418"), Meter("4711", "OPC2026004711", phase=50)]
        self.host, self.port, self.server = host, 0, None
        self.requests: list[str] = []
        self.refused: list[str] = []
        self.online = True

    async def start(self, port: int = 0) -> "Iec62056Line":
        self.server = await asyncio.start_server(self._conn, self.host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()

    async def _conn(self, reader, writer) -> None:
        buf = b""
        current = None
        try:
            while True:
                data = await reader.read(1024)
                if not data:
                    return
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("ascii", "replace").strip()
                    if not self.online:
                        continue
                    if text.startswith("/?") and text.endswith("!"):
                        addr = text[2:-1]
                        self.requests.append(f"SIGN_ON {addr}")
                        current = next((m for m in self.meters if m.address == addr or (not addr and m is self.meters[0])), None)
                        if current:
                            writer.write(f"/OPC{current.baud_char}{current.ident}\r\n".encode())
                    elif text[:1] == chr(ACK) and current and len(text) >= 4:
                        option = text[3]
                        self.requests.append(f"ACK option {option}")
                        if option != "0":
                            self.refused.append(f"option {option}")
                            current = None
                            continue
                        body = ("\r\n".join(current.lines()) + "\r\n!\r\n").encode() + bytes([ETX])
                        writer.write(bytes([STX]) + body + bytes([bcc(body)]))
                        current = None
                    elif text:
                        self.requests.append(f"OTHER {text[:20]}")
                        self.refused.append(text[:20])
                    await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()


async def _main() -> None:
    sim = await Iec62056Line().start(int(os.environ.get("PORT", 10001)))
    print(f"IEC 62056-21 line on {sim.port}: meters 418 and 4711", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
