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
    ap.add_argument("--ecm-days", type=float, help="the energy measures (LED street lighting, lower pump pressure) took effect that many days ago (step 3.2)")
    ap.add_argument("--state", help="file where the twin keeps its meters across restarts (default: next to a --db file)")
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on; 0.0.0.0 lets phones on the same network connect (--usability does this)")
    ap.add_argument("--usability", action="store_true",
                    help="usability test session (roadmap 2.3): operator accounts operator1-3, 2 days of history, and a moderator console to start incidents")
    a = ap.parse_args()
    if a.usability and not a.history_days:
        a.history_days = 2
    if a.usability and a.host == "127.0.0.1":
        a.host = "0.0.0.0"
    db = a.db if "://" in a.db else f"sqlite:///{a.db}"
    if a.history_days:
        print(f"  generating {a.history_days:g} days of history first …", flush=True)
    state = a.state or (db.split("sqlite:///", 1)[1] + ".twin.json" if db.startswith("sqlite:///") and ":memory:" not in db else None)
    async with Pilot(db=db, port=a.port, cameras=not a.no_cameras, chargers=not a.no_chargers, admin_password=a.admin_password,
                     history_days=a.history_days, host=a.host, state_path=state, ecm_days=a.ecm_days) as p:
        for inc in a.incident:
            name, kw = parse_incident(inc)
            p.twin.model.incident(name, **kw)
        print(f"\n  Opcare Gardens pilot: {len(p.twin.sources())} sources, {p.twin.tag_count():,} tags", flush=True)
        print(f"  Open {p.base}/  — sign in as admin / {a.admin_password}", flush=True)
        if p.with_alarms:
            from pilot import TECH_PASSWORD, TECH_USERS
            print(f"  Technician app: {p.base}/app/  — {', '.join(TECH_USERS.values())} / {TECH_PASSWORD}", flush=True)
        if a.usability:
            import logging
            logging.getLogger("opcare.notify").setLevel(logging.ERROR)     # no channels on the pilot: keep the console readable
            await usability_accounts(p)
            await moderator(p)
        else:
            print("  Ctrl+C stops it.\n", flush=True)
            await asyncio.Event().wait()


TEST_PASSWORD = "Opcare-test-2026"


async def usability_accounts(p) -> None:
    from daq_platform.accounts import AccountError
    for i in range(1, 4):
        try:
            await p.accounts.create_user("moderator", {"username": f"operator{i}", "name": f"Operator {i}", "role": "operator",
                                                       "password": TEST_PASSWORD, "must_change_password": False})
        except AccountError:
            pass                                                   # a database kept from an earlier session
    print(f"  Usability test: operator1, operator2, operator3 / {TEST_PASSWORD}", flush=True)


async def moderator(p) -> None:
    """Moderator console: start the incidents the tasks need, without code."""
    m = p.twin.model
    help_text = ("  Commands:  pump_trip pump=1 | villa_leak villa=c-012 | gate_forced gate=gate-2 | fire_alarm | power_cut zone=c\n"
                 "             tank_low | intruder zone=3 | clear (everything back to normal) | who (on call now) | quit")
    print(help_text + "\n", flush=True)
    loop = asyncio.get_running_loop()
    while True:
        try:
            line = (await loop.run_in_executor(None, input, "  moderator> ")).strip()
        except EOFError:                                       # no keyboard (started as a service): keep running
            await asyncio.Event().wait()
        if not line:
            continue
        if line in ("quit", "exit"):
            return
        if line == "clear":
            m.clear()
            print("  back to normal", flush=True)
            continue
        if line == "who":
            for r in p.platform.notify.on_call_now():
                print(f"  {r['name']}: {', '.join(x['name'] for x in r['people']) or 'nobody'}", flush=True)
            continue
        name, *args = line.split()
        try:
            kw = dict(parse_incident(f"x:{','.join(args)}")[1]) if args else {}
            if name == "pump_trip" and "pump" in kw:
                kw["pump"] = int(kw["pump"]) - 1                    # P-1 is pump 0 in the twin
            if name == "villa_leak" and "villa" in kw:
                kw["villa"] = str(kw["villa"]).replace("-", "")
            m.incident(name, **kw)
            print(f"  started: {name} {kw or ''}", flush=True)
        except Exception as e:                                # a typo must not stop the session
            print(f"  could not start {line!r}: {e}\n{help_text}", flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
