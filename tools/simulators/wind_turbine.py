"""Simulated wind turbine for the IEC 61400-25 profile of the IEC 61850 connector: tools/simulators/iec61850_server.py
serving scl/wind_turbine.icd (IED WTG07, logical device WTG, the 61400-25-2 logical nodes), driven by a small
turbine model: gusty wind, a 3.6 MW power curve (cut-in 3 m/s, rated 12.5 m/s, cut-out 25 m/s), rotor and generator
speed, blade pitch above rated wind, temperatures, energy / operating-hour / start counters (CTE actCtVal) and the
turbine, rotor, generator and alarm states (STV actSt).

Turbine state codes used here (TurSt.actSt; the code list of a real turbine is the manufacturer's):
  1 stopped, 2 waiting for wind, 3 starting, 4 producing, 5 stopping, 6 maintenance, 7 fault.

    wt = await WindTurbine(period_s=0.5).start()        # wt.server.port, wt.fault(), wt.clear()
"""
from __future__ import annotations

import asyncio
import math
import pathlib
import random
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from iec61850_server import Iec61850Server  # noqa: E402

SCL = pathlib.Path(__file__).resolve().parent / "scl" / "wind_turbine.icd"
LD = "WTG07WTG"
STATES = {1: "stopped", 2: "waiting for wind", 3: "starting", 4: "producing", 5: "stopping", 6: "maintenance", 7: "fault"}


def power_kw(v: float) -> float:
    if v < 3 or v >= 25:
        return 0.0
    if v >= 12.5:
        return 3600.0
    return 3600.0 * ((v - 3) / 9.5) ** 3


class WindTurbine:
    def __init__(self, period_s: float = 1.0, mean_wind: float = 9.5, seed: int = 7, host: str = "127.0.0.1", port: int = 0):
        self.server = Iec61850Server(SCL, host=host, port=port)
        self.period = period_s
        self.mean = mean_wind
        self.rng = random.Random(seed)
        self.task: asyncio.Task | None = None
        self.state = 4
        self.energy_wh = 18_204_331_000
        self.hours = 61_204
        self.starts = 3_412
        self.alarms = 57
        self.forced: int | None = None
        self.t0 = time.time()

    async def start(self) -> "WindTurbine":
        self._step()
        await self.server.start()
        self.task = asyncio.create_task(self._loop())
        return self

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
        await self.server.stop()

    @property
    def port(self) -> int:
        return self.server.port

    def fault(self) -> None:
        self.forced = 7

    def clear(self) -> None:
        self.forced = None
        self.starts += 1

    def wind(self) -> float:
        t = time.time() - self.t0
        return max(0.0, self.mean + 2.2 * math.sin(t / 40) + 1.1 * math.sin(t / 7.3) + self.rng.uniform(-0.4, 0.4))

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.period)
            self._step()

    def _set(self, ref: str, fc: str, v) -> None:
        self.server.set(f"{LD}/{ref}", fc, v)

    def _step(self) -> None:
        v = self.wind()
        st = self.forced or (4 if 3 <= v < 25 else 2)
        p = power_kw(v) if st == 4 else 0.0
        rotor = 0.0 if st != 4 else min(14.0, 5.0 + 0.8 * v)
        pitch = 0.0 if st == 4 and v < 12.5 else (90.0 if st != 4 else min(30.0, 2.2 * (v - 12.5)))
        self.energy_wh += int(p * 1000 * self.period / 3600 * 60)               # counters run 60x
        if st == 4:
            self.hours += 0 if self.rng.random() > 0.05 else 1
        if self.forced == 7 and self.state != 7:
            self.alarms += 1
        self.state = st
        t = time.time() - self.t0
        f = lambda x: round(float(x), 3)  # noqa: E731
        self._set("WNAC1.WdSpd.mag.f", "MX", f(v))
        self._set("WNAC1.WdDir.mag.f", "MX", f(4 * math.sin(t / 25)))
        self._set("WNAC1.Dir.mag.f", "MX", f(312 + 6 * math.sin(t / 300)))
        self._set("WNAC1.ExTmp.mag.f", "MX", 18.5)
        self._set("WNAC1.IntlTmp.mag.f", "MX", f(27 + p / 400))
        self._set("WMET1.MetAlt1Hor.mag.f", "MX", f(v * 1.04))
        self._set("WMET1.HorWdDir.mag.f", "MX", f(310 + 5 * math.sin(t / 200)))
        self._set("WMET1.EnvTmp.mag.f", "MX", 18.2)
        self._set("WMET1.EnvPres.mag.f", "MX", 1011.6)
        self._set("WMET1.EnvHum.mag.f", "MX", 64.0)
        self._set("WTUR1.W.mag.f", "MX", f(p))
        self._set("WTUR1.VAr.mag.f", "MX", f(p * 0.05))
        self._set("WTUR1.DmdW.mag.f", "MX", 3600.0)
        self._set("WROT1.RotSpd.mag.f", "MX", f(rotor))
        for b in (1, 2, 3):
            self._set(f"WROT1.PtAngValBl{b}.mag.f", "MX", f(pitch + 0.05 * b))
        self._set("WGEN1.GnSpd.mag.f", "MX", f(rotor * 107.5))
        self._set("WGEN1.W.mag.f", "MX", f(p * 1.02))
        self._set("WGEN1.GnTmpSta.mag.f", "MX", f(62 + p / 120))
        self._set("WGEN1.GnTmpRtr.mag.f", "MX", f(55 + p / 150))
        self._set("WTRM1.TrmTmpShfBrg1.mag.f", "MX", f(41 + p / 300))
        self._set("WTRM1.GbxOilTmp.mag.f", "MX", f(52 + p / 250))
        self._set("WTRM1.GbxOilLev.mag.f", "MX", 87.0)
        self._set("WCNV1.CnvTmp.mag.f", "MX", f(38 + p / 200))
        self._set("WCNV1.Hz.mag.f", "MX", f(50 + 0.02 * math.sin(t / 9)))
        self._set("WYAW1.YwAng.mag.f", "MX", f(312 + 6 * math.sin(t / 300)))
        self._set("WTUR1.TotWh.actCtVal", "ST", self.energy_wh)
        self._set("WTUR1.OpTmh.actCtVal", "ST", self.hours)
        self._set("WTUR1.StrCnt.actCtVal", "ST", self.starts)
        self._set("WYAW1.CabTwstCnt.actCtVal", "ST", 2)
        self._set("WALM1.AlmCnt.actCtVal", "ST", self.alarms)
        self._set("WTUR1.TurSt.actSt", "ST", st)
        self._set("WROT1.RotSt.actSt", "ST", 4 if st == 4 else 1)
        self._set("WGEN1.GnSt.actSt", "ST", 4 if st == 4 else 1)
        self._set("WCNV1.CnvSt.actSt", "ST", 4 if st == 4 else 1)
        self._set("WYAW1.YwSt.actSt", "ST", 1)
        self._set("WALM1.AlmSt.actSt", "ST", 1 if st == 7 else 0)


async def _main() -> None:
    wt = await WindTurbine(host="0.0.0.0", port=10102).start()
    print(f"Wind turbine WTG07 (IEC 61400-25 over MMS) on port {wt.port}")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
