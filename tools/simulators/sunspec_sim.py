"""Simulated SunSpec devices on Modbus TCP for the SunSpec connector's tests and the demo (tools/simulators/modbus_sim.py
underneath, so every request is recorded and the read-only check can see them).

Unit 1, a solar inverter at 40000: models 1 (common), 103 (three-phase inverter), 120 (nameplate), 160 (two MPPT
inputs), then the end marker. Unit 2, a battery system at 40000: models 1, 802 (battery), 124 (storage), 203 (meter,
three-phase wye). Unit 3 has its map at 0 (one of the other base addresses). Values follow a sunny day compressed
into `day_s` seconds (power, voltages, MPPT strings, energy counters that grow, battery state of charge).

encode_model() builds any model's registers from raw values (before scale factors) using the connector's model
definitions, so the simulator and the decoder share no code but the SunSpec definitions themselves.

Run standalone: python tools/simulators/sunspec_sim.py   (port 5502)
"""
from __future__ import annotations

import asyncio
import math
import pathlib
import struct
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "connectors" / "sunspec"))
sys.path.insert(0, str(ROOT / "tools" / "simulators"))

from modbus_sim import ModbusSimulator  # noqa: E402
from sunspec_connector.sunspec import MODELS, NOT_IMPLEMENTED  # noqa: E402


def _regs(t: str, size: int, v) -> list[int]:
    if v is None:
        if t == "string" or t == "pad":
            return [0] * size
        if t == "float32":
            return list(struct.unpack(">HH", struct.pack(">f", float("nan"))))
        ni = NOT_IMPLEMENTED.get(t) or 0
        return [(ni >> (16 * (size - 1 - i))) & 0xFFFF for i in range(size)]
    if t == "string":
        b = str(v).encode()[:size * 2].ljust(size * 2, b"\x00")
        return [b[i] << 8 | b[i + 1] for i in range(0, size * 2, 2)]
    if t == "float32":
        return list(struct.unpack(">HH", struct.pack(">f", float(v))))
    v = int(v) & ((1 << (16 * size)) - 1)
    return [(v >> (16 * (size - 1 - i))) & 0xFFFF for i in range(size)]


def encode_model(mid: int, values: dict, counts: dict | None = None) -> list[int]:
    """Registers of model `mid` from {path: raw value}; repeating groups get counts[group name] instances."""
    counts = counts or {}
    body: list[int] = []

    def group(g: dict, prefix: str) -> None:
        for name, t, size, *_ in g["p"]:
            if name in ("ID", "L") and not prefix:
                body.extend([0] * size)
                continue
            body.extend(_regs(t, size, values.get(prefix + name)))
        for s in g.get("g", []):
            if "c" in s:
                for i in range(1, counts.get(s["n"], 1) + 1):
                    group(s, f"{prefix}{s['n']}[{i}].")
            else:
                group(s, f"{prefix}{s['n']}.")
    group(MODELS[str(mid)]["g"], "")
    body[0], body[1] = mid, len(body) - 2
    known = set()

    def names(g: dict, prefix: str) -> None:
        known.update(prefix + p[0] for p in g["p"])
        for s in g.get("g", []):
            for i in range(1, counts.get(s["n"], 1) + 1):
                names(s, f"{prefix}{s['n']}[{i}]." if "c" in s else f"{prefix}{s['n']}.")
    names(MODELS[str(mid)]["g"], "")
    if set(values) - known:
        raise KeyError(f"model {mid} has no {sorted(set(values) - known)}")
    return body


class SunSpecDevices:
    def __init__(self, day_s: float = 600.0, period_s: float = 0.5):
        self.sim = ModbusSimulator(strict=True)
        self.day_s, self.period = day_s, period_s
        self.t0 = time.time() - day_s * 0.5                               # start at midday
        self.task: asyncio.Task | None = None
        self.energy = {"pv": 48_210_500.0, "imp": 1_204_300.0, "exp": 3_998_100.0}
        self.soc = 62.0
        self.last = time.time()
        self.offline = self.sim.offline

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "SunSpecDevices":
        self.port = await self.sim.start(host, port)
        self._write()
        self.task = asyncio.create_task(self._loop())
        return self

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
        await self.sim.stop()

    @property
    def log(self):
        return self.sim.log

    def sun(self) -> float:
        x = ((time.time() - self.t0) % self.day_s) / self.day_s           # 0..1 over the day
        return max(0.0, math.sin(math.pi * (x * 1.4 - 0.2)))             # sunrise at 0.14, sunset at 0.86

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.period)
            self._write()

    def _write(self) -> None:
        now = time.time()
        dt = now - self.last
        self.last = now
        s = self.sun()
        w = round(48_000 * s * (0.98 + 0.02 * math.sin(now / 5)))
        self.energy["pv"] += w * dt / 3600 * 60                            # the energy counter runs 60x
        load = 22_000 + 3000 * math.sin(now / 30)
        batt_w = round(max(-15_000, min(15_000, (w - load) * 0.5)))
        self.soc = max(5.0, min(98.0, self.soc + batt_w * dt / 3600 * 60 / 200_000 * 100))
        grid = load - w + batt_w
        if grid >= 0:
            self.energy["imp"] += grid * dt / 3600 * 60
        else:
            self.energy["exp"] += -grid * dt / 3600 * 60
        common = lambda md, sn: encode_model(1, {"Mn": "Opcare Solar", "Md": md, "Opt": "sim", "Vr": "3.2.1", "SN": sn, "DA": 1})  # noqa: E731
        a = round(w / (3 * 231) * 100)                                     # A_SF -2
        inv = encode_model(103, {"A": a * 3, "AphA": a, "AphB": a, "AphC": a, "A_SF": -2, "PPVphAB": 4001, "PPVphBC": 3998, "PPVphCA": 4003,
                                 "PhVphA": 2311, "PhVphB": 2308, "PhVphC": 2312, "V_SF": -1, "W": w // 10, "W_SF": 1, "Hz": 5001, "Hz_SF": -2,
                                 "VA": w // 10, "VA_SF": 1, "VAr": 0, "VAr_SF": 1, "PF": 1000 if w else 0, "PF_SF": -1,
                                 "WH": int(self.energy["pv"] // 10), "WH_SF": 1, "DCA": round(w / 650 * 10), "DCA_SF": -1, "DCV": 6500, "DCV_SF": -1,
                                 "DCW": w // 10 + (60 if w else 0), "DCW_SF": 1, "TmpCab": 285 + round(150 * s), "TmpSnk": None, "Tmp_SF": -1,
                                 "St": 4 if w else 2, "Evt1": 0, "Evt2": 0})
        name = encode_model(120, {"DERTyp": 4, "WRtg": 5000, "WRtg_SF": 1, "VARtg": 5000, "VARtg_SF": 1, "ARtg": 75, "ARtg_SF": 0, "WHRtg": None})
        mods = {"DCA_SF": -2, "DCV_SF": -1, "DCW_SF": 0, "DCWH_SF": 0, "N": 2, "Evt": 0, "TmsPer": 0}
        for i, share in ((1, 0.52), (2, 0.48)):
            mods.update({f"module[{i}].ID": i, f"module[{i}].IDStr": f"String {i}", f"module[{i}].DCA": round(w * share / 650 * 100),
                         f"module[{i}].DCV": 6480 + 20 * i, f"module[{i}].DCW": round(w * share), f"module[{i}].DCWH": int(self.energy["pv"] * share),
                         f"module[{i}].Tmp": 30 + round(25 * s), f"module[{i}].DCSt": 4 if w else 2, f"module[{i}].DCEvt": 0 if i == 1 else (1 << 7 if s > 0.9 else 0)})
        mppt = encode_model(160, mods, {"module": 2})
        self.sim.set_regs(1, "holding_register", 40000, [0x5375, 0x6E53] + common("SPV-50K", "INV-0001") + inv + name + mppt + [0xFFFF, 0])
        bat = encode_model(802, {"AHRtg": 400, "WHRtg": 20000, "WHRtg_SF": 1, "WChaRteMax": 1500, "WDisChaRteMax": 1500, "SoC": round(self.soc * 10), "SoC_SF": -1,
                                 "SoH": 970, "SoH_SF": -1, "Typ": 4, "State": 4 if batt_w > 0 else 6 if batt_w < 0 else 9, "ChaSt": 3 if batt_w > 0 else 4 if batt_w < 0 else 6,
                                 "V": 7680, "V_SF": -1, "A": round(batt_w / 768 * 10), "A_SF": -1, "W": batt_w, "W_SF": 0, "CellVMax": 3351, "CellVMin": 3298,
                                 "CellVAvg": 3320, "CellV_SF": -3, "AMax_SF": 0, "AHRtg_SF": 0, "Evt1": 0, "Evt2": 0, "WChaDisChaMax_SF": 1, "DisChaRte_SF": 0,
                                 "DoD_SF": 0, "NCyc": 412})
        stor = encode_model(124, {"WChaMax": 15000, "WChaMax_SF": 0, "ChaState": round(self.soc * 10), "ChaState_SF": -1, "ChaSt": 3 if batt_w > 0 else 4,
                                  "WChaDisChaGra_SF": 0, "VAChaMax_SF": 0, "MinRsvPct_SF": 0, "StorAval_SF": 0, "InBatV_SF": 0, "InOutWRte_SF": 0})
        g = grid
        meter = encode_model(203, {"A": round(abs(g) / 693 * 10), "AphA": round(abs(g) / 693 * 10 / 3), "AphB": round(abs(g) / 693 * 10 / 3), "AphC": round(abs(g) / 693 * 10 / 3),
                                   "A_SF": -1, "PhV": 2310, "PhVphA": 2309, "PhVphB": 2311, "PhVphC": 2310, "PPV": 4000, "PhVphAB": 4001, "PhVphBC": 3999, "PhVphCA": 4000,
                                   "V_SF": -1, "Hz": 5000, "Hz_SF": -2, "W": round(g), "WphA": round(g / 3), "WphB": round(g / 3), "WphC": round(g / 3), "W_SF": 0,
                                   "TotWhExp": int(self.energy["exp"]), "TotWhImp": int(self.energy["imp"]), "TotWh_SF": 0, "VA_SF": 0, "VAR_SF": 0, "PF_SF": -2,
                                   "TotVAh_SF": 0, "TotVArh_SF": 0, "Evt": 0})
        self.sim.set_regs(2, "holding_register", 40000, [0x5375, 0x6E53] + common("SBS-20", "BAT-0042") + bat + stor + meter + [0xFFFF, 0])
        self.sim.set_regs(3, "holding_register", 0, [0x5375, 0x6E53] + common("SPV-10K", "INV-0003") + inv + [0xFFFF, 0])


async def _main() -> None:
    d = await SunSpecDevices().start("0.0.0.0", 5502)
    print(f"SunSpec devices on Modbus TCP port {d.port} (units 1, 2, 3)")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
