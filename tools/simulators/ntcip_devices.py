"""NTCIP field devices on the SNMP agent simulator (Opcare DAQ tests and demo): an 8-phase dual-ring actuated
signal controller (NTCIP 1202), a dynamic message sign (NTCIP 1203), a road weather station (NTCIP 1204) and
a radar detector (NTCIP 1209), each with the NTCIP 1201 global module table.

Values move with time: phases cycle 1+5 -> 2+6 -> 3+7 -> 4+8, detectors count vehicles, the pavement cools
below freezing and a sensor reports "missing". OIDs are written out here from the standards' object
definitions (not taken from the connector), so the tests compare two independent spellings.

    python tools/simulators/ntcip_devices.py --port 10162      # one agent answering for all four devices
"""
from __future__ import annotations

import argparse
import asyncio
import math
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from snmp_sim import COUNTER32, INTEGER, OCTET_STRING, SnmpAgent  # noqa: E402

DEV = "1.3.6.1.4.1.1206.4.2"
ASC, DMS, TSS, ESS, GLOBAL = DEV + ".1", DEV + ".3", DEV + ".4", DEV + ".5", DEV + ".6"
CYCLE = [(1, 5, 8), (2, 6, 25), (3, 7, 8), (4, 8, 20)]          # (ring 1 phase, ring 2 phase, green seconds)
YELLOW, RED = 4, 2


class Intersection:
    """Dual-ring 8-phase timing: returns the state of every phase at time t."""

    def __init__(self, t0: float | None = None):
        self.t0 = time.monotonic() if t0 is None else t0
        self.length = sum(g + YELLOW + RED for _, _, g in CYCLE)

    def state(self, t: float | None = None) -> tuple[dict[int, str], int, int]:
        """-> ({phase: 'green'|'yellow'|'red'}, next pair index, cycle second)"""
        s = ((time.monotonic() if t is None else t) - self.t0) % self.length
        states = {p: "red" for p in range(1, 9)}
        at = 0
        for i, (a, b, g) in enumerate(CYCLE):
            if s < at + g + YELLOW + RED:
                part = "green" if s < at + g else "yellow" if s < at + g + YELLOW else "red"
                states[a] = states[b] = part
                return states, (i + 1) % len(CYCLE), int(s)
            at += g + YELLOW + RED
        return states, 0, int(s)

    def mask(self, colour: str) -> int:
        st, _, _ = self.state()
        return sum(1 << (p - 1) for p, c in st.items() if c == colour)

    def next_mask(self) -> int:
        _, nxt, _ = self.state()
        a, b, _ = CYCLE[nxt]
        return (1 << (a - 1)) | (1 << (b - 1))


def _global(agent: SnmpAgent, make: str, model: str, version: str) -> None:
    agent.set(f"{GLOBAL}.1.2.0", INTEGER, 2)                                  # globalMaxModules
    for row, (mk, md, vs, ty) in enumerate([(make, model, version, 2), (make, model + " firmware", "4.2.1", 3)], 1):
        agent.set(f"{GLOBAL}.1.3.1.1.{row}", INTEGER, row)                     # moduleNumber
        agent.set(f"{GLOBAL}.1.3.1.3.{row}", OCTET_STRING, mk.encode())         # moduleMake
        agent.set(f"{GLOBAL}.1.3.1.4.{row}", OCTET_STRING, md.encode())         # moduleModel
        agent.set(f"{GLOBAL}.1.3.1.5.{row}", OCTET_STRING, vs.encode())         # moduleVersion
        agent.set(f"{GLOBAL}.1.3.1.6.{row}", INTEGER, ty)                       # moduleType
    agent.set(f"{GLOBAL}.3.1.0", COUNTER32, lambda: int(time.time()))          # globalTime
    agent.set(f"{GLOBAL}.3.6.0", COUNTER32, lambda: int(time.time()) + 7200)   # controllerLocalTime (UTC+2)


def signal_controller(agent: SnmpAgent, x: Intersection | None = None) -> Intersection:
    x = x or Intersection()
    _global(agent, "Opcare Traffic", "ATC-2070 sim", "1202v03")
    agent.set(f"{ASC}.1.1.0", INTEGER, 8)                                    # maxPhases
    agent.set(f"{ASC}.1.3.0", INTEGER, 1)                                    # maxPhaseGroups
    for p in range(1, 9):
        g = next(gr for a, b, gr in CYCLE if p in (a, b))
        for col, val in ((1, p), (2, 7 if p % 2 == 0 else 0), (4, 5), (6, g), (8, YELLOW * 10), (9, RED * 10), (22, 1 if p <= 4 else 2)):
            agent.set(f"{ASC}.1.2.1.{col}.{p}", INTEGER, val)               # phaseNumber, Walk, MinGreen, Max1, Yellow, RedClear, Ring
    agent.set(f"{ASC}.1.4.1.1.1", INTEGER, 1)                                # phaseStatusGroupNumber
    agent.set(f"{ASC}.1.4.1.2.1", INTEGER, lambda: x.mask("red"))
    agent.set(f"{ASC}.1.4.1.3.1", INTEGER, lambda: x.mask("yellow"))
    agent.set(f"{ASC}.1.4.1.4.1", INTEGER, lambda: x.mask("green"))
    agent.set(f"{ASC}.1.4.1.7.1", INTEGER, lambda: x.mask("green") & 0b10101010)            # walks on the through phases
    agent.set(f"{ASC}.1.4.1.8.1", INTEGER, lambda: 0b00110000 if int(time.monotonic()) % 3 else 0)   # vehicle calls
    agent.set(f"{ASC}.1.4.1.10.1", INTEGER, lambda: x.mask("green") | x.mask("yellow"))
    agent.set(f"{ASC}.1.4.1.11.1", INTEGER, x.next_mask)
    agent.set(f"{ASC}.2.1.0", INTEGER, 4)                                    # maxVehicleDetectors
    agent.set(f"{ASC}.2.3.0", INTEGER, 1)
    agent.set(f"{ASC}.2.4.1.1.1", INTEGER, 1)
    agent.set(f"{ASC}.2.4.1.2.1", INTEGER, lambda: x.mask("green") & 0x0F)  # vehicleDetectorStatusGroupActive
    agent.set(f"{ASC}.2.4.1.3.1", INTEGER, 0b1000)                          # detector 4 alarm
    agent.set(f"{ASC}.2.5.1.0", INTEGER, lambda: int(time.monotonic() // 60) % 256)    # volumeOccupancySequence
    agent.set(f"{ASC}.2.5.2.0", INTEGER, 60)
    agent.set(f"{ASC}.2.5.3.0", INTEGER, 4)
    for d in range(1, 5):
        agent.set(f"{ASC}.2.5.4.1.1.{d}", INTEGER, (lambda d=d: 10 + 3 * d + int(4 * math.sin(time.monotonic() / 30 + d))))
        agent.set(f"{ASC}.2.5.4.1.2.{d}", INTEGER, 211 if d == 4 else (lambda d=d: 30 + 4 * d))   # 0.5 %; 211 = no activity fault
    agent.set(f"{ASC}.3.5.0", INTEGER, 2)                                    # unitControlStatus: systemControl
    agent.set(f"{ASC}.3.6.0", INTEGER, 2)                                    # unitFlashStatus: notFlash
    agent.set(f"{ASC}.3.7.0", INTEGER, 0)
    agent.set(f"{ASC}.3.8.0", INTEGER, 0b10000000)                           # unitAlarmStatus1: coordActive
    agent.set(f"{ASC}.3.9.0", INTEGER, 0b00100000)                           # shortAlarmStatus: detectorFault
    agent.set(f"{ASC}.4.10.0", INTEGER, 3)                                   # coordPatternStatus
    agent.set(f"{ASC}.4.11.0", INTEGER, 2)                                   # localFreeStatus: notFree
    agent.set(f"{ASC}.4.12.0", INTEGER, lambda: x.state()[2])               # coordCycleStatus
    agent.set(f"{ASC}.4.13.0", INTEGER, lambda: x.state()[2])
    agent.set(f"{ASC}.6.1.0", INTEGER, 2)
    for n in (1, 2):
        agent.set(f"{ASC}.6.2.1.1.{n}", INTEGER, n)
        agent.set(f"{ASC}.6.2.1.16.{n}", INTEGER, 2)                         # preemptState: notActive
    agent.set(f"{ASC}.7.1.0", INTEGER, 2)
    for r in (1, 2):
        agent.set(f"{ASC}.7.6.1.1.{r}", INTEGER, 0)                          # ringStatus
    agent.set(f"{ASC}.8.1.0", INTEGER, 8)
    agent.set(f"{ASC}.8.3.0", INTEGER, 1)
    agent.set(f"{ASC}.8.4.1.1.1", INTEGER, 1)
    agent.set(f"{ASC}.8.4.1.2.1", INTEGER, lambda: x.mask("red"))
    agent.set(f"{ASC}.8.4.1.3.1", INTEGER, lambda: x.mask("yellow"))
    agent.set(f"{ASC}.8.4.1.4.1", INTEGER, lambda: x.mask("green"))
    return x


MULTI = "[jl3]ACCIDENT AHEAD[nl]LEFT LANE CLOSED[np][jl3]USE EXIT 14[nl]EXPECT DELAYS"


def message_sign(agent: SnmpAgent, message: str = MULTI) -> None:
    _global(agent, "Opcare Signs", "VMS-3L full matrix", "1203v03")
    agent.set(f"{DMS}.1.2.0", INTEGER, 6)                                    # dmsSignType: vmsFull
    agent.set(f"{DMS}.1.3.0", INTEGER, 1800)
    agent.set(f"{DMS}.1.4.0", INTEGER, 7200)
    agent.set(f"{DMS}.5.2.0", INTEGER, 12)                                   # dmsNumChangeableMsg
    for mem, num, text in ((3, 7, message), (5, 1, message), (7, 1, "")):
        agent.set(f"{DMS}.5.8.1.1.{mem}.{num}", INTEGER, mem)               # dmsMessageMemoryType
        agent.set(f"{DMS}.5.8.1.3.{mem}.{num}", OCTET_STRING, text.encode())  # dmsMessageMultiString
        agent.set(f"{DMS}.5.8.1.9.{mem}.{num}", INTEGER, 4)                 # dmsMessageStatus: valid
    agent.set(f"{DMS}.6.5.0", OCTET_STRING, bytes([3, 0, 7, 0x5A, 0x3C]))    # dmsMsgTableSource: changeable 7
    agent.set(f"{DMS}.6.7.0", INTEGER, 8)                                    # dmsMsgSourceMode: central
    agent.set(f"{DMS}.7.4.0", INTEGER, 16)
    agent.set(f"{DMS}.7.5.0", INTEGER, lambda: 12 + int(time.monotonic() // 120) % 4)
    agent.set(f"{DMS}.9.6.0", INTEGER, 0)                                    # dmsStatDoorOpen
    agent.set(f"{DMS}.9.7.1.0", INTEGER, 1 << 4)                             # shortErrorStatus: lamp error
    agent.set(f"{DMS}.9.7.36.1.3.1", INTEGER, lambda: 31 + int(3 * math.sin(time.monotonic() / 90)))


def weather_station(agent: SnmpAgent) -> None:
    _global(agent, "Opcare RWIS", "ESS-400", "1204v04")
    t = time.monotonic
    agent.set(f"{ESS}.2.1.1.0", INTEGER, 2)                                  # essNtcipCategory: permanent
    agent.set(f"{ESS}.2.2.1.0", INTEGER, 30044420)                           # essLatitude (microdegrees)
    agent.set(f"{ESS}.2.2.2.0", INTEGER, 31235712)
    agent.set(f"{ESS}.2.15.1.0", INTEGER, 0)                                 # essDoorStatus
    agent.set(f"{ESS}.2.15.2.0", INTEGER, 96)                                # essBatteryStatus %
    agent.set(f"{ESS}.1.7.4.0", INTEGER, lambda: 10132 + int(20 * math.sin(t() / 600)))   # 1/10 hPa
    agent.set(f"{ESS}.1.11.1.0", INTEGER, lambda: (300 + int(20 * math.sin(t() / 50))) % 360)
    agent.set(f"{ESS}.1.11.2.0", INTEGER, lambda: 42 + int(10 * math.sin(t() / 40)))     # 1/10 m/s
    agent.set(f"{ESS}.1.11.41.0", INTEGER, lambda: 85 + int(15 * math.sin(t() / 33)))
    agent.set(f"{ESS}.2.5.1.0", INTEGER, 2)
    for i, base in ((1, 38), (2, 41)):
        agent.set(f"{ESS}.2.5.2.1.1.{i}", INTEGER, i)
        agent.set(f"{ESS}.2.5.2.1.3.{i}", INTEGER, (lambda base=base: base + int(25 * math.sin(t() / 300))))  # 1/10 deg C
    agent.set(f"{ESS}.2.5.4.0", INTEGER, lambda: 12 + int(5 * math.sin(t() / 300)))
    agent.set(f"{ESS}.1.13.3.0", INTEGER, lambda: 78 + int(8 * math.sin(t() / 200)))
    agent.set(f"{ESS}.2.6.5.0", INTEGER, 2)                                  # essPrecipYesNo: noPrecip
    agent.set(f"{ESS}.2.6.6.0", INTEGER, 3)                                  # essPrecipSituation: noPrecipitation
    agent.set(f"{ESS}.1.13.19.0", INTEGER, 0)
    agent.set(f"{ESS}.2.8.1.0", INTEGER, lambda: 25000 + int(9000 * math.sin(t() / 120)))  # 1/10 m
    agent.set(f"{ESS}.2.9.1.0", INTEGER, 2)                                  # numEssPavementSensors
    for i in (1, 2):
        agent.set(f"{ESS}.2.9.2.1.1.{i}", INTEGER, i)
        agent.set(f"{ESS}.2.9.2.1.7.{i}", INTEGER, (lambda: 12 if math.sin(t() / 300) < -0.3 else 3) if i == 1 else 3)  # iceWarning / dry
        agent.set(f"{ESS}.2.9.2.1.8.{i}", INTEGER, (lambda: 20 + int(40 * math.sin(t() / 300))) if i == 1 else 1001)    # sensor 2 missing
        agent.set(f"{ESS}.2.9.2.1.13.{i}", INTEGER, -25)
        agent.set(f"{ESS}.2.9.2.1.14.{i}", INTEGER, 2)                       # essSurfaceBlackIceSignal: noIce
    agent.set(f"{ESS}.2.12.9.0", INTEGER, lambda: 35 + int(10 * math.sin(t() / 100)))     # essPM25


def detector(agent: SnmpAgent, zones: int = 4) -> None:
    _global(agent, "Opcare Detection", "RD-4 radar", "1209v02")
    t = time.monotonic
    agent.set(f"{TSS}.1.2.0", INTEGER, 2)                                    # sensorSystemStatus: oK
    agent.set(f"{TSS}.1.4.0", INTEGER, zones)
    agent.set(f"{TSS}.1.7.0", INTEGER, 1)                                    # sensorTechnology: other (radar)
    for z in range(1, zones + 1):
        agent.set(f"{TSS}.1.5.1.1.{z}", INTEGER, z)
        agent.set(f"{TSS}.1.5.1.14.{z}", INTEGER, 2 if z < zones else 4)     # zone 4: noActivity
        agent.set(f"{TSS}.3.1.1.1.{z}", COUNTER32, lambda: int(t()) // 30 * 30)
        agent.set(f"{TSS}.3.1.1.2.{z}", INTEGER, (lambda z=z: 18 + 2 * z + int(5 * math.sin(t() / 60 + z))) if z < zones else 65535)
        agent.set(f"{TSS}.3.1.1.3.{z}", INTEGER, (lambda z=z: 80 + 15 * z) if z < zones else 65535)     # 1/10 %
        agent.set(f"{TSS}.3.1.1.4.{z}", INTEGER, (lambda z=z: 850 + 40 * z + int(60 * math.sin(t() / 45))) if z < zones else 65535)  # 1/10 km/h
        agent.set(f"{TSS}.3.1.1.5.{z}", INTEGER, 2 if z < zones else 4)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=10162)
    ap.add_argument("--community", default="public")
    args = ap.parse_args()
    agent = SnmpAgent(community=args.community)
    signal_controller(agent)
    message_sign(agent)
    weather_station(agent)
    detector(agent)
    port = await agent.start("0.0.0.0", args.port)
    print(f"NTCIP devices (1202, 1203, 1204, 1209) on udp/{port}, community {args.community}")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
