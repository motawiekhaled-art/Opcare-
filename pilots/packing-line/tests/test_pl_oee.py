"""PL.1 – the test of roadmap step 4.2: OEE equals a manual count over two weeks.

The packing line runs 14 days in its twin and keeps two records side by side:
- the PLC's history (the running bit, the bottle and reject counters), written into the platform;
- the supervisor's tally sheet: every stop of two minutes or more with its reason, and the counters at each handover.

The supervisor codes the stops on the platform from the sheet. Then, shift by shift and over the two weeks, the
platform's availability, performance, quality and OEE equal the tally's own arithmetic, and the bottle counts are the
same. The losses Pareto puts minor stops (which the sheet leaves out) under speed loss.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def test_oee_equals_the_manual_count_over_two_weeks():
    from line_pilot import Pilot
    from oee_check import KEYS, compare

    async def run():
        async with Pilot(days=14) as p:
            uncoded = (await p.platform.production.oee("line-1", p.first, p.last))["total"]
            n = await p.code_from_sheet()
            assert n >= 40, n
            rows, total = await compare(p)
            assert len(rows) == 20 and total["extra_platform_shifts"] == []            # 10 working days, 2 shifts
            for r in rows:
                assert r["platform"] and r["platform"]["uncoded"] == 0, r["date"]
                assert r["diff"]["total"] == 0 and r["diff"]["good"] == 0, r
                assert all(r["diff"][k] < 1e-6 for k in KEYS), r
            assert all(total["diff"][k] < 1e-6 for k in KEYS), total
            t = total["tally"]
            assert 0.6 < t["oee"] < 0.9 and t["performance"] < 0.95 and t["quality"] < 0.995      # a realistic line, with speed and quality losses
            L = {x["code"]: x for x in total["losses"]}
            assert L["micro"]["count"] > 100 and L["break"]["planned"] and L["cleaning"]["planned"] and "uncoded" not in L
            # before coding, breaks and cleaning counted as downtime: availability was lower
            assert uncoded["availability"] < total["platform"]["availability"] - 0.05
    asyncio.run(run())
