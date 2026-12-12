"""Field devices for the install check and the soak test of a real installation (deploy/): a Modbus TCP device with
three units and a UDP JSON sender. Every second each writes a running counter, so the platform's history shows any
lost value as a gap in the count; values also change smoothly (sine) so the screens look alive.

    python tools/soak/devices.py --modbus-port 15020 --udp-to 127.0.0.1:15514 [--unit3-offline-every 3600]

--unit3-offline-every N: Modbus unit 3 stops answering for 60 s every N seconds (a device dropping off the network).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import pathlib
import socket
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "simulators"))
from modbus_sim import ModbusSimulator  # noqa: E402


async def run(modbus_port: int, udp_to: tuple[str, int], offline_every: int, host: str = "0.0.0.0") -> None:
    sim = ModbusSimulator()
    for unit in (1, 2, 3):
        sim.set_regs(unit, "holding_register", 0, [0, 0, 0])
    port = await sim.start(host, modbus_port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f"Modbus units 1-3 on {host}:{port}; UDP JSON to {udp_to[0]}:{udp_to[1]}", flush=True)
    t0 = time.monotonic()
    n = 0
    while True:
        n += 1
        t = time.monotonic() - t0
        for unit in (1, 2, 3):
            sim.set_regs(unit, "holding_register", 0, [n & 0xFFFF, round(500 + 100 * math.sin(t / 60 + unit)) & 0xFFFF, unit])
        if offline_every:
            if int(t) % offline_every < 60 and t > 60:
                sim.offline.add(3)
            else:
                sim.offline.discard(3)
        sock.sendto(json.dumps({"counter": n, "temp": round(25 + 3 * math.sin(t / 120), 2)}).encode(), udp_to)
        await asyncio.sleep(max(0.0, t0 + n - time.monotonic()))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modbus-port", type=int, default=15020)
    ap.add_argument("--udp-to", default="127.0.0.1:15514")
    ap.add_argument("--unit3-offline-every", type=int, default=0)
    a = ap.parse_args()
    h, _, p = a.udp_to.rpartition(":")
    asyncio.run(run(a.modbus_port, (h, int(p)), a.unit3_offline_every))


if __name__ == "__main__":
    main()
