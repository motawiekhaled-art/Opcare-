"""Run the packing line's pilot: python pilots/packing-line/run.py [--days 14] [--port 8090]

It writes the line PLC's history of the last days and codes the stops from the tally sheet. It prints the OEE check
(the platform against the tally sheet, shift by shift), then keeps the platform running until Ctrl+C.
"""
import argparse
import asyncio

from line_pilot import Pilot
from oee_check import compare, print_sheet


async def main(days: int, port: int | None) -> None:
    async with Pilot(days=days, port=port) as p:
        n = await p.code_from_sheet()
        rows, total = await compare(p)
        print_sheet(rows, total, n)
        print(f"\nPlatform: {p.base}  (admin / {p.admin_password})  - Production tab. Ctrl+C to stop.")
        while True:
            await asyncio.sleep(3600)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--port", type=int)
    a = ap.parse_args()
    try:
        asyncio.run(main(a.days, a.port))
    except KeyboardInterrupt:
        pass
