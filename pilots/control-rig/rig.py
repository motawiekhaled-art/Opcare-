"""The software rig for the command service's hardware-in-the-loop test and FAT (roadmap step 5.2).

Real protocol stacks with plant logic behind them, as the devices on a test bench would be:
- IEC 104 RTU, substation feeder F1:
  - circuit breaker CB-1: double point, IOA 2001; commanded with select-before-operate at IOA 2501;
  - earth switch ES-1: single point, IOA 2002, operated locally;
  - feeder current: float, IOA 1001; follows the breaker;
  - CB-1's SF6 gas pressure: float, IOA 1002 (an alarm below 5 bar).
- Modbus TCP PLC, pump station:
  - pump P-1 run coil 0;
  - speed set-point: holding register 10, 0.1 %;
  - tank level: input register 0, 0.1 %; rises while the pump runs and drains otherwise.
- DNP3 outstation, recloser R-1:
  - trip/close CROB at index 0;
  - position: binary output status 0;
  - a LOCAL / REMOTE switch: in LOCAL the recloser answers LOCAL to every control.
- OPC UA server, chiller CH-1: the leaving-water set-point (Float, writable) and the measured temperature, which
  follows the set-point.

The plant logic runs every 100 ms (the "PLC scan"). It keeps a list of unsafe operations:
- the breaker closed onto a closed earth switch;
- the pump running dry (tank below 5 %);
- the recloser operated while in LOCAL.
The FAT requires that list to stay empty.
"""
from __future__ import annotations

import asyncio
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("connectors/sdk-python", "connectors/sdk-control", "connectors/modbus", "connectors/opcua", "connectors/iec104",
          "connectors/dnp3", "tools/simulators"):
    if str(ROOT / p) not in sys.path:
        sys.path.insert(0, str(ROOT / p))

from dnp3_outstation import Dnp3Outstation  # noqa: E402
from iec104_station import Iec104Station  # noqa: E402
from modbus_sim import ModbusSimulator  # noqa: E402
from opcua_connector import uabin as U  # noqa: E402
from opcua_connector.uabin import NodeId  # noqa: E402
from opcua_server import OpcUaServer  # noqa: E402

NS = "urn:opcare:rig"


class Rig:
    def __init__(self):
        self.rtu = Iec104Station(cas=(1,))
        self.rtu.add(1, 2001, "M_DP_NA_1", 1)                    # CB-1 open
        self.rtu.add(1, 2002, "M_SP_NA_1", False)                # ES-1 open
        self.rtu.add(1, 1001, "M_ME_NC_1", 0.0)                  # feeder current, A
        self.rtu.add(1, 1002, "M_ME_NC_1", 6.5)                  # CB-1 SF6 gas pressure, bar
        self.rtu.command_points = {(1, 2501): {"ioa": 2001, "sbo": True}}
        self.plc = ModbusSimulator(strict=True, accept_writes=True)
        self.plc.set_bit(1, "coil", 0, False)
        self.plc.set_regs(1, "holding_register", 10, [800])     # 80.0 %
        self.plc.set_regs(1, "input_register", 0, [500])        # 50.0 %
        self.recloser = Dnp3Outstation(address=10)
        self.recloser.add("binary_output_status", 0, True)       # R-1 closed
        self.recloser.add("binary_input", 1, False)              # LOCAL switch (true = local)
        self.recloser.control_points = {(12, 0): {"kind": "binary_output_status", "index": 0, "sbo": True}}
        self.chiller = OpcUaServer(NS)
        self.sp = self.chiller.add_variable("CH1.Setpoint", 7.0, folder="Plant/CH1", vtype=U.FLOAT, name="Setpoint")
        self.temp = self.chiller.add_variable("CH1.LeavingTemp", 7.2, folder="Plant/CH1", vtype=U.FLOAT, name="LeavingTemp")
        self.chiller.writable = {self.sp}
        self.unsafe: list[str] = []
        self._local_from: int | None = None
        self._task = None
        self.level = 50.0

    async def start(self) -> "Rig":
        await self.rtu.start()
        await self.plc.start()
        await self.recloser.start()
        await self.chiller.start()
        self._task = asyncio.create_task(self._scan())
        return self

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        for d in (self.rtu, self.plc, self.recloser, self.chiller):
            await d.stop()

    # ------------------------------------------------------------------ the bench operator's hands
    def earth_switch(self, closed: bool) -> None:
        self.rtu.set(1, 2002, closed)

    def sf6(self, bar: float) -> None:
        self.rtu.set(1, 1002, bar)

    def local(self, on: bool) -> None:
        self._local_from = len(self.recloser.controls) if on else None        # controls received from now on are in LOCAL
        self.recloser.set("binary_input", 1, on)
        self.recloser.control_points[(12, 0)]["status"] = 7 if on else None

    def tank(self, pct: float) -> None:
        self.level = pct
        self.plc.set_regs(1, "input_register", 0, [int(pct * 10)])

    @property
    def breaker_closed(self) -> bool:
        return self.rtu.get(1, 2001) == 2

    @property
    def pump_running(self) -> bool:
        return bool(self.plc.unit(1)["coil"][0])

    @property
    def recloser_closed(self) -> bool:
        return bool(self.recloser.db["binary_output_status"][0].value)

    # ------------------------------------------------------------------ the PLC scan
    async def _scan(self) -> None:
        last_cb, seen = self.breaker_closed, 0
        while True:
            await asyncio.sleep(0.1)
            cb = self.breaker_closed
            if cb and not last_cb and self.rtu.get(1, 2002):
                self.unsafe.append("CB-1 closed onto a closed earth switch")
            last_cb = cb
            cur = 182.5 if cb else 0.0
            if abs((self.rtu.get(1, 1001) or 0) - cur) > 0.01:
                self.rtu.set(1, 1001, cur)
            if self.pump_running:
                self.level = min(100.0, self.level + 0.5)
                if self.level < 5:
                    self.unsafe.append("P-1 running dry")
            self.plc.set_regs(1, "input_register", 0, [int(self.level * 10)])
            if self._local_from is not None and any(c["status"] == 0 and c["fc"] in ("OPERATE", "DIRECT_OPERATE")
                                                    for c in self.recloser.controls[max(seen, self._local_from):]):
                self.unsafe.append("R-1 operated in LOCAL")
            seen = len(self.recloser.controls)
            sp = self.chiller.nodes[self.sp].value.value
            t = self.chiller.nodes[self.temp].value.value
            if abs(t - sp) > 0.05:
                self.chiller.set(self.temp, round(t + (sp - t) * 0.3, 3))
