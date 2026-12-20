# Condition-based maintenance (roadmap step 4.1)

The **Maintenance** tab keeps the site's maintenance plans and shows what is due. When a plan comes due on an asset,
a work order opens by itself. It is an ordinary work order (step 2.4), so it appears in the technicians' app. Closing
it starts the plan's next interval on that asset.

## Plans

A plan has three parts:

- **what it applies to:** every asset of a template (e.g. all centrifugal pumps), or a list of assets;
- **the task:** the work order's title in English and Arabic, a description, a checklist, the priority, and who it is
  assigned to;
- **its triggers:** the first one reached makes the plan due.

Each trigger is measured from the history since the plan was last done on that asset:

| Trigger | Measures | Example |
|---|---|---|
| Run hours | the hours a status role was on, counted hour by hour (or the increase of a run-hours counter) | pump service every 400 h |
| Starts | how many times a status role went from off to on | contactor check every 120 starts |
| Usage | the increase of a counter role, or a rate integrated over time | strainers every 250,000 m³ pumped |
| Calendar | days | fire alarm test every 30 days |
| Condition | a role's average or maximum over the last hours against a limit, and its daily values' straight-line trend projected to the limit | bearing vibration over 7.1 mm/s, or projected to reach it within 14 days |

**Status of a plan on an asset:**

| Status | When |
|---|---|
| OK | nothing is close |
| Soon | 90 % of an interval is used (the warning level can be changed) |
| Due | 100 % of an interval is used, a limit is crossed, or the trend reaches the limit within the warning days |
| Overdue | 110 % of an interval is used |

The due list shows each trigger's progress and when it will be due at the recent pace. For a condition trigger it
shows the projected date the limit will be reached.

## Closing the loop

The platform checks every 5 minutes (engineers can press **Check now**).

- A plan that is due, with no work order open for it on that asset, gets one. The work order carries the reasons
  (e.g. "run hours: 412 of 400 h", or "vibration trend reaches 7.1 mm/s in 5.2 days") and the checklist. A condition
  trigger makes it high priority.
- A plan's work order closed as **done** sets "last done" to its closing time and records who closed it. The intervals
  then start again, and a condition trigger only looks at readings measured after it, so a bearing replaced starts
  afresh.
- A service done outside the platform is recorded with **Done today** on the due list, or through the API with a
  date. The same API sets the starting point when the plans are first defined.

## On the Gated Community twin

The twin's pumps can wear:

```python
Pilot(..., wear={0: (40, 0.15)})
```

This gives booster pump P-1's bearing 40 days of wear at 0.15 mm/s a day. The plans are:

- pump service on run hours and starts;
- bearing condition;
- station strainers on the volume pumped;
- chiller service;
- fire alarm panels' monthly test;
- lifts' half-yearly inspection.

`test_gc8_maintenance.py` checks:
- the worn bearing crosses the limit;
- a slower one is caught by its trend;
- the run hours equal the history's own count;
- replacing the bearing and closing the work order resets the plan.

## API

| Endpoint | Role | What |
|---|---|---|
| `GET /api/maintenance` | viewer | the plans |
| `GET /api/maintenance/due?plan=&asset=` | viewer | every plan on every asset: status, triggers, last done, open work order |
| `PUT` · `DELETE /api/maintenance/plans/{id}` | engineer | a plan |
| `POST /api/maintenance/plans/{id}/assets/{asset}/done {when, note}` | operator | record a service done (or the starting point) |
| `POST /api/maintenance/check` | engineer | check now: open what is due, reset what was done |
| `GET /api/maintenance/assets/{asset}` | viewer | an asset's work orders and plans |

## Changes with Gate 4

- **Run hours of an on/off signal** come from its readings. Each state holds until the next reading, so a signal sent
  only when it changes is counted whole. A state with no reading for more than 12 hours stops counting there.
- **The plan resets from the latest closing.** When several of a plan's work orders are done, the latest closing
  starts the next interval. An older work order no longer moves it back.
- **Each plan work order has a due time:** the plan's `task.due_days` after it opens. The default depends on the
  priority: critical 1 day, high 3, medium 7, low 14. Gate 4's PM compliance measures against it.
