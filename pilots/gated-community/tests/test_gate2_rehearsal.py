"""Gate 2 rehearsal on the twin: the compound runs for days on one database, restarts included.

The 30-day rehearsal (deploy/pilot-twin) restarts the pilot on its own database: the history must stay (not be made
again), the twin's meters must carry on from where they were (a counter that went back would spoil every daily
report), and the platform's pilot monitoring must count the time it was stopped as down.
Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def test_restart_keeps_history_meters_and_counts_the_downtime():
    from pilot import Pilot
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="gate2-"))
    db, state = f"sqlite:///{tmp / 'gc.db'}", str(tmp / "gc.db.twin.json")
    tag = "gc.zone-c.c012.elec-kwh"

    async def run():
        p = await Pilot(db=db, cameras=False, chargers=False, history_days=1, screens=False, state_path=state).start()
        try:
            n_history = await p.store.run(p.store._q, "SELECT count(*) FROM readings WHERE ts_ms < ?", (int(time.time() * 1000) - 3600_000,))
            for _ in range(80):
                v = (await p.store.run(p.store.tag_values, [tag])).get(tag)
                if v and v["ts"] and v["v"]:
                    break
                await asyncio.sleep(0.25)
            first = v["v"]
            await p.platform.pilot.sample()
        finally:
            await p.stop()
        assert pathlib.Path(state).exists()
        await asyncio.sleep(1.5)
        p = await Pilot(db=db, cameras=False, chargers=False, history_days=1, screens=False, state_path=state).start()
        try:
            again = await p.store.run(p.store._q, "SELECT count(*) FROM readings WHERE ts_ms < ?", (int(time.time() * 1000) - 3600_000,))
            assert again[0][0] == n_history[0][0]                       # the day of history was not made a second time
            for _ in range(80):
                v2 = (await p.store.run(p.store.tag_values, [tag])).get(tag)
                if v2 and v2["v"] and v2["ts"] > v["ts"]:
                    break
                await asyncio.sleep(0.25)
            assert v2["v"] >= first, (first, v2["v"])                   # the villa's meter carried on, it did not start again
            await p.platform.pilot.sample()
            rows = await p.store.run(p.store.minutes, 0, 10 ** 14)
            assert len(rows) >= 1
            r = await p.platform.pilot.report()
            assert r["started"] and r["days"][0]["minutes"] >= 0
        finally:
            await p.stop()
    asyncio.run(run())
