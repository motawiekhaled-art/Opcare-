# OEE, downtime and the shift logbook (roadmap step 4.2)

Production tab: `daq_platform/production.py`, `web/production.js`.

## Lines

An engineer defines each line (`PUT /api/production/lines/{id}`):

| Field | What it is |
|---|---|
| `running_tag` | The line's running signal (on/off); every off period is a stop |
| `total_tag` | A counter of everything made (the infeed or filler counter) |
| `reject_tag` or `good_tag` | A counter of rejects, or of good units; without either, everything made counts as good |
| `ideal_rate` | Units a minute at nameplate speed; the ideal cycle time is 60 / ideal_rate seconds |
| `micro_stop_s` | Stops shorter than this (default 120 s) are minor stops: a speed loss, not downtime |
| `shifts` | Up to 6, each `{name, name_ar, from, to, days}`; a shift past midnight ends the next day; `days` 0 = Monday … 6 = Sunday |

## OEE

OEE follows Nakajima, as in ISO 22400-2. It is worked out per shift; days and periods add up the shifts' times and
counts.

```
planned production time = shift − planned stops (stops coded with a planned reason: break, cleaning, …)
run time                = planned production time − downtime (every other stop of micro_stop_s or more, uncoded included)
availability = run time / planned production time
performance  = ideal cycle time × total count / run time
quality      = good count / total count
OEE          = availability × performance × quality   (= good count × ideal cycle time / planned production time)
```

- **Counts** are the counters' readings at the end of the shift less those at the start. Each is the last reading at
  or before that moment.
- **Shifts with no data** are left out of the period's figures. These are shifts before the line's signal was
  recorded, so they have no OEE rather than an OEE of zero.
- **Stops nobody has coded** count as downtime until someone gives them a reason. Coding a break with its reason gives
  that time back to availability.

## Reasons

- The default reason tree has planned reasons (break, cleaning, planned maintenance, no orders) and unplanned ones
  (breakdowns, mechanical and electrical; changeover; material shortage; quality problem; no operator; other).
- Engineers change the tree with `PUT /api/production/settings {reasons}`.
- Operators code a stop on the Stops table, or from the shift logbook, with
  `PUT /api/production/lines/{id}/stops/reason {start_ms, code, note}`.
- The losses Pareto ranks the minutes lost by reason. Minor stops appear in it as a speed loss.

## Shift logbook

Each line has a logbook. So does each area set up in `PUT /api/production/settings {areas}`, for example security, a
control room or a workshop. An area has its own shifts, and optionally an asset for its summary.

- **Notes** are added by operators to the current shift, or to a given date and shift. A note can be marked as an
  **open issue**.
- **Open issues** are carried to every later shift until someone closes them. A shift's view still shows issues that
  were open when it started, marked as closed if they have been closed since.
- **The shift's summary** is filled in by the platform:
  - alarms raised, by priority;
  - work orders opened and closed (under the area's asset, or the whole site);
  - for a line: the stops, the counts and OEE.
- **The handover** is signed by whoever takes over: "I have read the notes and take over". It can be signed once, and
  only from two hours before the shift ends.

The logbook shows in Arabic or English. Notes are kept as written, in either language.

## API

| Call | Role |
|---|---|
| `GET /api/production` | viewer: lines, reasons, areas |
| `PUT /api/production/settings` | engineer: reasons, logbook areas |
| `PUT` · `DELETE /api/production/lines/{id}` | engineer |
| `GET /api/production/lines/{id}/oee?from=&to=` | viewer: totals, shifts, days, losses |
| `GET /api/production/lines/{id}/stops?from=&to=[&all=1]` | viewer (`all=1` includes minor stops) |
| `PUT /api/production/lines/{id}/stops/reason` | operator |
| `GET /api/logbook/{area}[?date=&shift=]` | viewer: the current or a given shift |
| `POST /api/logbook-entries` · `POST /api/logbook-entries/{id}/close` | operator |
| `POST /api/logbook/{area}/sign` | operator |

## Test: OEE equals a manual count over 2 weeks

`pilots/packing-line` is a packing line's twin. It simulates two shifts a day, Sunday to Thursday, with:
- breaks and cleaning;
- changeovers;
- mechanical and electrical breakdowns;
- material shortages;
- minor stops;
- slow cycles;
- rejects.

It writes the PLC's history into the platform and keeps the supervisor's tally sheet beside it: the stops of two minutes
or more with their reasons, and the counters at each handover.

The supervisor codes the stops from the sheet. `tests/test_pl_oee.py` then checks, for the 20 shifts of two weeks and
for the period, that:
- the platform's availability, performance, quality and OEE equal the sheet's own arithmetic;
- the bottle counts are the same.

To see the comparison sheet and the platform, run `python pilots/packing-line/run.py`.

The compound's logbooks (gate guards, the utilities control room, the maintenance workshop) are tested in
`pilots/gated-community/tests/test_gc9_logbook.py`.
