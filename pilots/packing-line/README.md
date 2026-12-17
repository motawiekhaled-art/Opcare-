# Packing line – OEE pilot (roadmap step 4.2)

This is a packing line's twin: filler, capper, labeller and case packer, run as one line at 120 bottles a minute
nameplate. It is the test bed for "OEE equals a manual count over 2 weeks".

| File | What it does |
|---|---|
| `packing_line.py` | The simulator. It works out, second by second, the shifts, breaks, cleaning, changeovers, breakdowns, material shortages, minor stops, slow cycles and rejects. It keeps the PLC's history (running bit, bottle and reject counters) and the supervisor's tally sheet. `tally()` is the sheet's own OEE arithmetic. |
| `line_pilot.py` | The platform with that history written in, the line defined, and a warehouse logbook. `code_from_sheet()` codes the stops from the tally sheet. |
| `oee_check.py` | The platform against the tally, shift by shift and over the period. |
| `run.py` | Runs it, prints the sheet and keeps the platform running: `python pilots/packing-line/run.py [--days 14]`. |
| `tests/test_pl_oee.py` | PL.1: for 20 shifts and the two weeks, availability, performance, quality and OEE are equal and the counts are the same. |

Result (seed 42): two weeks, 832,337 bottles, OEE 77.11 % on both (availability 91.82 %, performance 84.92 %,
quality 98.88 %). Difference 0.0000 percentage points on every shift.
