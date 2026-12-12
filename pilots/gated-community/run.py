"""Run the Gated Community pilot: the digital twin of Opcare Gardens (300 villas, 17 systems, 11 protocols), the platform
and its edge agent, with every source and the asset model loaded.

    python pilots/gated-community/run.py                 # http://127.0.0.1:8090  (admin / Opcare@2026)
    python pilots/gated-community/run.py --port 9000 --db /tmp/gc.db --no-cameras
    python pilots/gated-community/run.py --incident pump_trip:pump=1 --incident intruder:zone=3
    python pilots/gated-community/run.py --history-days 365 --db /tmp/gc.db     # a year of history first (~3 min)
"""
from __future__ import annotations

import argparse
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from pilot import Pilot  # noqa: E402


def parse_incident(text: str) -> tuple[str, dict]:
    name, _, args = text.partition(":")
    kw = {}
    for part in filter(None, args.split(",")):
        k, _, v = part.partition("=")
        kw[k] = int(v) if v.isdigit() else v
    return name, kw


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--db", default="sqlite://:memory:", help="database URL (default: in memory); e.g. sqlite:////tmp/gc.db")
    ap.add_argument("--admin-password", default="Opcare@2026")
    ap.add_argument("--history-days", type=float, default=0, help="first run the model through that many past days (hourly), so there is history")
    ap.add_argument("--no-cameras", action="store_true", help="leave out the four ONVIF cameras (their streams use some CPU)")
    ap.add_argument("--no-chargers", action="store_true", help="leave out the eight OCPP chargers")
    ap.add_argument("--incident", action="append", default=[], help="name[:key=value,…], e.g. pump_trip:pump=1, fire_alarm, intruder:zone=3")
    a = ap.parse_args()
    db = a.db if "://" in a.db else f"sqlite:///{a.db}"
    if a.history_days:
        print(f"  generating {a.history_days:g} days of history first …", flush=True)
    async with Pilot(db=db, port=a.port, cameras=not a.no_cameras, chargers=not a.no_chargers, admin_password=a.admin_password,
                     history_days=a.history_days) as p:
        for inc in a.incident:
            name, kw = parse_incident(inc)
            p.twin.model.incident(name, **kw)
        print(f"\n  Opcare Gardens pilot: {len(p.twin.sources())} sources, {p.twin.tag_count():,} tags", flush=True)
        print(f"  Open {p.base}/  — sign in as admin / {a.admin_password}", flush=True)
        print("  Ctrl+C stops it.\n", flush=True)
        await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
