"""Simulated patient-monitor gateway (HL7 v2.6 over MLLP, IHE PCD-01 / PCD-04 style) for tests and the demo.

Every `period_s` it sends one ORU^R01 per bed with heart rate, SpO2, pulse rate, respiration rate, NIBP and
temperature as MDC-coded OBX segments (ISO/IEEE 11073-10101 codes), and ORU^R40 alarms when a value leaves
its limits. PID carries a medical record number and a name, so tests can check they never leave the receiver.

    gw = Hl7Gateway(beds=[("ICU", "Bed 1", "MRN1001", "Doe^Jane"), ...], period_s=2)
    await gw.push_to("127.0.0.1", 2575)      # client mode: connect to the receiver and push (usual set-up)
    await gw.serve(0)                        # server mode: listen; push to whoever connects (gw.port)

Received acknowledgements are kept in `acks` (MSA-1 codes), so tests see the receiver's answers.
"""
from __future__ import annotations

import asyncio
import math
import random
import time
from datetime import datetime, timezone

VT, FS, CR = b"\x0b", b"\x1c", b"\x0d"

# (MDC code, MDC reference id, unit code^unit text, base, amplitude, low limit, high limit)
VITALS = [
    ("147842", "MDC_ECG_HEART_RATE", "264864^/min^MDC", 78, 6, 50, 120),
    ("150456", "MDC_PULS_OXIM_SAT_O2", "262688^%^MDC", 97, 1.5, 90, 101),
    ("149530", "MDC_PULS_OXIM_PULS_RATE", "264864^/min^MDC", 78, 6, 50, 120),
    ("151562", "MDC_RESP_RATE", "264928^/min^MDC", 16, 2, 8, 30),
    ("150021", "MDC_PRESS_BLD_NONINV_SYS", "266016^mm[Hg]^MDC", 122, 8, 90, 160),
    ("150022", "MDC_PRESS_BLD_NONINV_DIA", "266016^mm[Hg]^MDC", 78, 5, 50, 100),
    ("150344", "MDC_TEMP", "268192^Cel^MDC", 36.9, 0.3, 35.5, 38.0),
]


def hl7_ts(t: float | None = None) -> str:
    d = datetime.fromtimestamp(t or time.time(), timezone.utc)
    return d.strftime("%Y%m%d%H%M%S.") + f"{d.microsecond // 1000:03d}" + "+0000"


class Hl7Gateway:
    def __init__(self, beds=None, period_s: float = 2.0, app: str = "MONGW", facility: str = "CAIRO-HOSP",
                 with_alarms: bool = True):
        self.beds = beds or [("ICU", "Bed 1", "MRN1001", "Doe^Jane"), ("ICU", "Bed 2", "MRN1002", "Hassan^Omar")]
        self.period_s, self.app, self.facility, self.with_alarms = period_s, app, facility, with_alarms
        self.acks: list[str] = []
        self.sent = 0
        self.seq = 0
        self.t0 = time.time()
        self.alarm_on: dict[tuple, bool] = {}
        self.server = None
        self.port = 0
        self.override: dict[tuple, float] = {}            # (bed index, mdc code) -> fixed value for tests
        self.extra: list[str] = []                         # raw messages to send once (tests)

    # ---------------------------------------------------------------- messages
    def _msh(self, mtype: str) -> str:
        self.seq += 1
        return (f"MSH|^~\\&|{self.app}^0012A1FFFE000001^EUI-64|{self.facility}|OPCARE|OPCARE|{hl7_ts()}||{mtype}|"
                f"MSG{self.seq:06d}|P|2.6|||NE|AL||UNICODE UTF-8|||IHE_PCD_001^IHE PCD^1.3.6.1.4.1.19376.1.6.1.1.1^ISO")

    def value(self, i: int, code: str, base: float, amp: float) -> float:
        if (i, code) in self.override:
            return self.override[(i, code)]
        k = time.time() - self.t0
        v = base + amp * math.sin(k / (20 + 7 * i) + i)
        return round(v, 1)

    def oru_r01(self, i: int) -> str:
        unit, room, mrn, name = self.beds[i]
        now = hl7_ts()
        segs = [self._msh("ORU^R01^ORU_R01"),
                f"PID|||{mrn}^^^CAIRO-HOSP^MR||{name}||19720314|F",
                f"PV1||I|{unit}^^{room}^CAIRO-HOSP",
                f"OBR|1|||182777000^monitoring of patient^SCT|||{now}"]
        for n, (code, ref, ucode, base, amp, _lo, _hi) in enumerate(VITALS, start=1):
            v = self.value(i, code, base, amp)
            segs.append(f"OBX|{n}|NM|{code}^{ref}^MDC|1.1.1.{n}|{v}|{ucode}|||||R|||{now}||||"
                        f"{self.app}-{i + 1}^^0012A1FFFE00000{i + 1}^EUI-64")
        return "\r".join(segs) + "\r"

    def oru_r40(self, i: int, code: str, ref: str, text: str, start: bool, priority: str = "PH") -> str:
        unit, room, mrn, name = self.beds[i]
        now = hl7_ts()
        return "\r".join([
            self._msh("ORU^R40^ORU_R40"),
            f"PID|||{mrn}^^^CAIRO-HOSP^MR||{name}",
            f"PV1||I|{unit}^^{room}^CAIRO-HOSP",
            f"OBR|1|AM{self.seq}^{self.app}|AM{self.seq}^{self.app}|196616^MDC_EVT_ALARM^MDC|||{now}",
            f"OBX|1|ST|{code}^{ref}^MDC|1.0.0.0.1|{text}|||{priority}~SP|||F|||{now}||||{self.app}-{i + 1}",
            f"OBX|2|ST|68481^MDC_ATTR_EVENT_PHASE^MDC|1.0.0.0.2|{'start' if start else 'end'}||||||F",
            f"OBX|3|ST|68482^MDC_ATTR_ALARM_STATE^MDC|1.0.0.0.3|{'active' if start else 'inactive'}||||||F",
        ]) + "\r"

    def batch(self) -> list[str]:
        out = list(self.extra)
        self.extra.clear()
        for i in range(len(self.beds)):
            out.append(self.oru_r01(i))
            if not self.with_alarms:
                continue
            for code, ref, _u, base, amp, lo, hi in VITALS:
                v = self.value(i, code, base, amp)
                high = v > hi or v < lo
                if high != self.alarm_on.get((i, code), False):
                    self.alarm_on[(i, code)] = high
                    out.append(self.oru_r40(i, code, ref, f"{ref.split('_')[-1]} {'HIGH' if v > hi else 'LOW'} {v}", high))
        return out

    # ---------------------------------------------------------------- sending
    async def _push(self, reader, writer, once: bool = False) -> None:
        while True:
            for m in self.batch():
                writer.write(VT + m.encode() + FS + CR)
                await writer.drain()
                self.sent += 1
                ack = await asyncio.wait_for(reader.readuntil(FS + CR), 10)
                text = ack.strip(b"\x0b\x1c\r").decode(errors="replace")
                msa = next((s for s in text.split("\r") if s.startswith("MSA")), "MSA|?")
                self.acks.append(msa.split("|")[1])
            if once:
                return
            await asyncio.sleep(self.period_s)

    async def push_to(self, host: str, port: int, once: bool = False) -> None:
        """Client mode: connect to the receiver and push; reconnect after a closed connection."""
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
                try:
                    await self._push(reader, writer, once)
                    if once:
                        writer.close()
                        return
                finally:
                    writer.close()
            except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
                if once:
                    raise
            await asyncio.sleep(1 + random.random())

    async def serve(self, port: int = 0, host: str = "127.0.0.1") -> None:
        """Server mode: listen; every connection gets the stream."""
        async def handle(reader, writer):
            try:
                await self._push(reader, writer)
            except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
                pass
            finally:
                writer.close()
        self.server = await asyncio.start_server(handle, host, port)
        self.port = self.server.sockets[0].getsockname()[1]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Simulated patient-monitor gateway (HL7 v2 / MLLP)")
    ap.add_argument("--to", default="127.0.0.1:2575", help="receiver host:port (client mode)")
    ap.add_argument("--serve", type=int, help="listen on this port instead (server mode)")
    a = ap.parse_args()

    async def main():
        gw = Hl7Gateway()
        if a.serve is not None:
            await gw.serve(a.serve, "0.0.0.0")
            print(f"gateway listening on tcp {gw.port}")
            await asyncio.Event().wait()
        host, port = a.to.rsplit(":", 1)
        print(f"pushing to {host}:{port}")
        await gw.push_to(host, int(port))
    asyncio.run(main())
