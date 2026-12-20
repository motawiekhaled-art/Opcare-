# Gate 4: a pilot plant runs its maintenance from the platform for a month

Screen: Maintenance › Monthly scorecard (Gate 4). API: `GET /api/maintenance/gate4?from=&to=&asset=`. Code:
`daq_platform/maintenance_kpi.py`.

## What has to be true

The checks run over a period of at least 28 days, for the plant's assets (`asset` = the plant's top asset):

| Check | Measure | Target |
|---|---|---|
| A whole month | Days in the period | ≥ 28 |
| Planned maintenance done on time | PM compliance: plan work orders due in the period and done by their due time, out of all due | ≥ 90 % |
| Every breakdown has a work order | Line stops coded as breakdowns, each with a work order opened from the stop (or on the line's equipment within the stop) | 100 % |
| Work orders closed in the platform | Work orders opened in the period that are done with a result and a closer (those still open and not yet due are left out) | ≥ 95 % |
| MTTR / MTBF worked out | Line breakdowns: mean duration and run time per breakdown; corrective work orders: mean time to close and the period's hours per work order | worked out |
| Monthly report accepted by the maintenance manager | A monthly report with a Maintenance scorecard section covering the period, accepted from its link | accepted |

Targets can be changed in the `gate4` setting, for example `{"pm_compliance": 0.85}`.

## Due times

A plan's work order is due its plan's `task.due_days` after it opens. Without that, it uses the priority's default:
critical 1 day, high 3, medium 7, low 14. A condition trigger makes the work order high priority, so it is due within
3 days at most.

## How the plant does it

1. **Plans.** Maintenance plans are set up on the equipment (step 4.1). Their work orders open by themselves and go to
   the technicians' app.
2. **Breakdowns.** When a line stops for a breakdown, the operator gives the stop its reason and presses **Open a work
   order** on Production › Stops. The work order is linked to the stop and is on the line's equipment.
3. **Other failures.** Failures not on a line (a lift, a valve) are reported as work orders from the technician app or
   the alarm.
4. **Closing.** Technicians close each work order with what was done; the app keeps who closed it and when.
5. **The monthly report.** At the end of the month, the monthly maintenance report is sent for acceptance to the
   maintenance manager:
   - the report has a **Maintenance scorecard** section with the plant as its asset;
   - Reports › Report made › **Ask for acceptance**.
6. **The verdict.** The Gate 4 page shows the verdict with each check, the breakdowns still without a work order, and
   the planned jobs late or overdue.

## Rehearsals on the twins

The replay is in `pilots/common/maintenance_replay.py`.
- It moves a clock, shared by the store and the maintenance, field-work and production services, hour by hour through
  the month.
- Everything else is the platform's own code:
  - the plans' checks open the work orders;
  - operators open work orders from the breakdown stops;
  - technicians close them, about 1 in 25 a little late.

| Rehearsal | Month | Result |
|---|---|---|
| **PL.2**, packing line (`pilots/packing-line/tests/test_pl_gate4.py`) | 31 days: weekly lubrication of 4 machines, filler service every 60 running hours, monthly belts; 28 breakdowns | PM compliance 100 % (19 of 19). 28 of 28 breakdowns have a work order. 49 of 49 work orders are closed in the platform. MTTR 35.1 min and MTBF 10.6 h, equal to the tally sheet's. Report accepted. **Passed.** |
| **GC.10**, compound (`pilots/gated-community/tests/test_gate4_rehearsal.py`) | 30 days: booster pump services, fire panel monthly test, lifts' half-yearly inspection; 5 failures reported by the site team | PM compliance 100 %. Corrective work orders: MTTR is the mean of the repair times. The facility manager accepts the report in Arabic. **Passed.** |

## On the real plant

- Run the month with the plant's own plans and people.
- Open the Gate 4 page weekly, to catch breakdowns without a work order and late jobs early.
- At month end, send the report for acceptance.

Gate 4 is passed when the page shows every check passed for the month.
