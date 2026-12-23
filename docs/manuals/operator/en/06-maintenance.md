# Maintenance due

**Maintenance** shows what is due on each piece of equipment and why. The plans are set by engineers on templates
(every pump) or on single assets.

## Why something is due

| Trigger | Example |
|---|---|
| Calendar | the fire pump's run test every 30 days |
| Running hours | pump 1 every 2,000 running hours (counted from its "running" signal) |
| Starts | a motor every 5,000 starts |
| Usage | a filter every 50,000 m³ through it |
| Condition | bearing temperature rising: its trend reaches the limit within the lead time |

Each line shows **Overdue** (110 % or more), **Due**, **Soon** (from 90 %), **OK**, or **Not measured** (no tag bound
to the value the plan needs), with the figure behind it, for example "1,940 of 2,000 h", and when it will be due at
the recent pace.

## What happens

When a plan becomes due, a **work order opens by itself** with the plan and the readings behind it (unless the plan
was set to leave that to people). When the work order is closed as done, the counter starts again.

The **history** of each piece of equipment lists every job done on it. The maintenance figures use it: mean time
between failures, mean time to repair, and planned against unplanned work.
