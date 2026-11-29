"""Simulated laboratory analyzer (ASTM E1381 low level + E1394 / LIS2-A2 records) for tests and the demo.

It sends result messages as an analyzer does: bids with ENQ, waits for ACK, sends numbered frames with checksums
(records longer than 240 characters continue in ETB frames), repeats a frame on NAK (up to 6 times), ends with
EOT. `corrupt_next` damages one frame's checksum so the receiver must NAK it. It also sends a host query (Q
record), which a read-only receiver must leave unanswered.

    an = AstmAnalyzer(name="cobas-c311", tests=[("GLU", "mmol/L", 5.4), ...])
    await an.send_to_host("127.0.0.1", 5001)    # TCP: the analyzer connects to the receiver (usual set-up)
    await an.serve(0)                           # TCP: the analyzer listens; the receiver connects (an.port)
    await an.send_over(read, write)             # any byte stream (a serial line, a pty)
"""
from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta, timezone

ENQ, ACK, NAK, EOT, STX, ETX, ETB, CR, LF = b"\x05", b"\x06", b"\x15", b"\x04", b"\x02", b"\x03", b"\x17", b"\r", b"\n"
CAIRO = timezone(timedelta(hours=2))


def checksum(body: bytes) -> bytes:
    return f"{sum(body) % 256:02X}".encode()


class AstmAnalyzer:
    def __init__(self, name: str = "cobas-c311", tests=None, period_s: float = 2.0, frame_size: int = 240,
                 patients=(("PID12345", "Ibrahim^Mona", "19810302"), ("PID67890", "Kamel^Youssef", "19650917"))):
        self.name, self.period_s, self.frame_size, self.patients = name, period_s, frame_size, patients
        self.tests = tests or [("GLU", "mmol/L", 5.4, 3.9, 6.1), ("CREA", "umol/L", 82, 59, 104),
                               ("ALT", "U/L", 28, 0, 41), ("K", "mmol/L", 4.2, 3.5, 5.1), ("NA", "mmol/L", 140, 136, 145)]
        self.sent_messages = 0
        self.naks = 0
        self.corrupt_next = False
        self.send_query = True
        self.n = 0
        self.override: dict[str, str] = {}
        self.server = None
        self.port = 0
        self.replies: list[bytes] = []

    # ---------------------------------------------------------------- records
    def message(self) -> list[str]:
        self.n += 1
        now = datetime.now(CAIRO)
        stamp = now.strftime("%Y%m%d%H%M%S")
        pid, name, dob = self.patients[self.n % len(self.patients)]
        tests = "\\".join(f"^^^{t[0]}" for t in self.tests)          # repeat delimiter between ordered tests
        recs = [f"H|\\^&|||{self.name}^2.1^SN0001|||||LIS||P|1|{stamp}",
                f"P|1||{pid}||{name}||{dob}|F",
                f"O|1|S{self.n:05d}||{tests}|R|{stamp}|||||N||||Serum"]
        for i, (code, unit, base, lo, hi) in enumerate(self.tests, start=1):
            v = self.override.get(code) or f"{base * (1 + 0.08 * random.uniform(-1, 1)):.{1 if base < 20 else 0}f}"
            try:
                fv = float(v.lstrip("<>"))
                flag = "H" if fv > hi else "L" if fv < lo else "N"
            except ValueError:
                flag = ""
            recs.append(f"R|{i}|^^^{code}^^1|{v}|{unit}|{lo} to {hi}|{flag}||F||lab01||{stamp}|{self.name}")
        recs.append(f"C|1|I|Result reviewed automatically{' ' * 220}by the analyzer rule engine|G")   # long: two frames
        recs.append("L|1|N")
        return recs

    def query(self) -> list[str]:
        stamp = datetime.now(CAIRO).strftime("%Y%m%d%H%M%S")
        return [f"H|\\^&|||{self.name}^2.1^SN0001|||||LIS||P|1|{stamp}", "Q|1|^S00999||^^^ALL||||||||O", "L|1|N"]

    # ---------------------------------------------------------------- E1381 sender
    def frames(self, records: list[str]) -> list[bytes]:
        out, fn = [], 1
        for rec in records:
            data = (rec + "\r").encode("latin-1")
            chunks = [data[i:i + self.frame_size] for i in range(0, len(data), self.frame_size)]
            for k, chunk in enumerate(chunks):
                body = str(fn % 8).encode() + chunk + (ETX if k == len(chunks) - 1 else ETB)
                out.append(STX + body + checksum(body) + CR + LF)
                fn += 1
        return out

    async def send_over(self, read, write, records: list[str] | None = None) -> bool:
        """One transmission; True when the receiver accepted every frame."""
        await write(ENQ)
        reply = await asyncio.wait_for(read(1), 15)
        self.replies.append(reply)
        if reply != ACK:
            await write(EOT)
            return False
        for f in self.frames(records or self.message()):
            for attempt in range(6):
                out = f
                if self.corrupt_next:
                    self.corrupt_next = False
                    out = f[:-4] + (b"00" if f[-4:-2] != b"00" else b"01") + CR + LF
                await write(out)
                reply = await asyncio.wait_for(read(1), 15)
                self.replies.append(reply)
                if reply == ACK:
                    break
                self.naks += 1
            else:
                await write(EOT)
                return False
        await write(EOT)
        self.sent_messages += 1
        return True

    async def run_stream(self, read, write, once: bool = False) -> None:
        while True:
            await self.send_over(read, write)
            if self.send_query:
                self.send_query = False
                await self.send_over(read, write, self.query())
            if once:
                return
            await asyncio.sleep(self.period_s)

    async def send_to_host(self, host: str, port: int, once: bool = False) -> None:
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)

                async def write(b):
                    writer.write(b)
                    await writer.drain()
                try:
                    await self.run_stream(reader.read, write, once)
                finally:
                    writer.close()
                if once:
                    return
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
                if once:
                    raise
            await asyncio.sleep(1)

    async def serve(self, port: int = 0, host: str = "127.0.0.1") -> None:
        async def handle(reader, writer):
            async def write(b):
                writer.write(b)
                await writer.drain()
            try:
                await self.run_stream(reader.read, write)
            except (OSError, asyncio.TimeoutError):
                pass
            finally:
                writer.close()
        self.server = await asyncio.start_server(handle, host, port)
        self.port = self.server.sockets[0].getsockname()[1]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Simulated laboratory analyzer (ASTM E1381 / E1394)")
    ap.add_argument("--to", default="127.0.0.1:5001", help="host:port of the receiver")
    a = ap.parse_args()
    host, port = a.to.rsplit(":", 1)
    asyncio.run(AstmAnalyzer().send_to_host(host, int(port)))
