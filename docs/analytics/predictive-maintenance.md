# Predictive maintenance (roadmap 6.2)

Every piece of equipment gets a failure risk for the next 30 days, recalculated every day. The risk comes from two
things:

- its condition: its signals compared with how it ran when it was healthy;
- how often equipment of its type has failed before.

Each risk says why in words. A high risk raises a work order request for the planner. The planner either approves it,
and it goes to the technicians, or cancels it.

- The engine is `platform/daq_platform/predictive.py`, written in NumPy. One module does the rating, the backtest and
  the live service.
- The screen is **Maintenance › Failure risk** (`platform/web/predictive.js`), in English and Arabic.
- The twin's wear and failures are in `pilots/gated-community/wear.py`.
- The backtest is `pilots/gated-community/predictive_backtest.py`. It is pilot test GC.16, which has its own CI job;
  the job keeps `backtest.md` and `backtest.json` as an artifact.

## Agreed with Khaled

| Question | Decision |
|---|---|
| Equipment | Pumps and motors; HVAC (chillers and AHUs); transformers and switchgear; lifts, gates and barriers |
| Method | A health index from condition indicators, combined with the failure history; each score explains itself |
| Target | At least 80 % of the failures flagged at least 7 days ahead, with at most one false high-risk flag per asset per quarter |
| Action | The risk is shown for each asset under Maintenance; a high risk opens a work order request for the planner to approve |

## How the risk is worked out

### Condition indicators

Each equipment template has a failure profile (`PROFILES`). A profile is a set of indicators on the template's roles.

| Template | Watched for | Indicators |
|---|---|---|
| centrifugal-pump | bearing | vibration, as the daily maximum while running against ISO 10816 class II (warning 4.5 mm/s, limit 7.1 mm/s); bearing temperature, given the pump's power and the outdoor temperature |
| submersible-pump | impeller | motor current while running |
| water-chiller | condenser | power, given the load and the outdoor temperature; chilled water supply temperature, given the load |
| air-handling-unit | fan and belt | room CO₂, return air temperature and supply air temperature, each for the time of day, while the fan runs |
| power-transformer | cooling | winding and oil temperature, given the load (and load²) and the outdoor temperature |
| lift | door operator | how many hours had a door or controller fault |
| vehicle-gate | barrier motor | barrier cycle time; how many hours had a barrier fault |

There are three kinds of indicator.

- **Residual.** The platform learns what the signal should be from the equipment's own drivers (load, power, outdoor
  temperature, time of day). It fits a straight-line model on a reference period of healthy running, and then compares
  each day with that model.
  - The reference starts at the beginning of the history, and again at each repair. It ends once the equipment has run
    168 hours, spread over at least 7 days.
  - Until a unit has a reference of its own, a sister unit's reference stands in. This applies to units of the same
    template, such as two chillers or three pumps.
  - The day's average difference from the model, in units of the reference days' spread, is the indicator's **z**.
  - The spread is never taken as smaller than the sensor's accuracy, `min_spread`: for example 0.3 °C for air
    temperatures, 30 ppm for CO₂ and 1 °C for windings. A change smaller than the sensor can measure is not a fault.
- **Level.** The daily maximum while running, placed on a scale from the warning value (z = 3) to the limit (z = 10).
- **Events.** The hours with a fault in the last 7 days, compared with the reference rate, expressed as the z of a
  Poisson count.

When a profile has two or more indicators, they are also taken **together** (Stouffer's method): several signals that
are each a little off are stronger evidence than any one of them.

### From indicators to a risk

- **Severity** is 0 when the 3-day average of z is below 3, and 1 when it reaches 10. Severity is at least 0.6 when the
  14-day trend of z reaches 10 within 21 days. The health index is 100 × (1 − the worst severity).
- **Failure rate (λ)** comes from the type's breakdown work orders: (failures + 0.5) / (asset-years + 1). A breakdown
  work order is a corrective one, opened neither by a maintenance plan nor by this model. So a type that fails often is
  flagged earlier.
- **Risk** of failure in the next 30 days = 1 − exp(−λ · 30/365 · e^(6 · severity)).
  - High: 50 % or more.
  - Medium: 20 % or more.
  - While a breakdown work order on the asset is open, it is under repair and not rated.

## Backtest on the twin

`wear.py` lets 17 pieces of equipment wear out over a year:

- 3 booster pumps and 2 sewage pumps;
- 2 chillers and 4 AHUs;
- 2 transformers;
- 2 lifts and 2 barriers.

The twin's physics shows the wear in the equipment's own signals:

| Equipment | What the wear shows as |
|---|---|
| Booster pump | vibration and bearing temperature rise |
| Sewage pump | more current and less flow |
| Chiller | more power for the same load, and warmer chilled water |
| AHU | warmer, staler room air |
| Transformer | hotter windings for the same load |
| Lift | door faults come more and more often |
| Barrier | slower cycles and more faults |

- **How each failure unfolds:** the equipment wears from new to failure over 20–50 days, is out for 1–3 days, is
  repaired, and runs healthy for 40–120 days.
- **Sudden failures:** about one in ten failures is sudden, with no wear beforehand (a broken coupling, a burnt
  contactor).
- **Recording:** each failure is recorded the way a plant records it, as a breakdown work order opened at the failure
  and closed at the repair.

The model then rates every piece of equipment day by day, using only what came before each day.

**Scoring rules:**
- A failure counts as **flagged** if the asset was high risk on some day between 45 and 7 days before it.
- A high-risk period counts as a **false flag** if no failure followed within 45 days of its start.

The settings were tuned on wear plan 71 and checked on plan 72, which was not used for tuning.

| | Plan 71, 365 days (tuned) | Plan 72, 365 days (held out) | Target |
|---|---|---|---|
| Failures recorded | 40 (6 sudden) | 42 (4 sudden) | |
| Flagged ≥ 7 days ahead, of all failures | 31 (77.5 %) | 33 (78.6 %) | ≥ 80 % — **just short** |
| Flagged, of the failures the equipment wore towards | 31 of 34 (91 %) | 33 of 38 (87 %) | |
| Median lead | 14 days | 17 days | |
| False flags | 2 in 68 asset-quarters (at most 1 in any asset-quarter) | 0 in 68 | ≤ 1 per asset per quarter: met |

These figures come from the runs of 21 December 2026.

### What it misses

- **Sudden failures** (6 and 4). By definition nothing shows before them.
- **The standby chiller wearing while it stands idle** (2 and 2). Chiller 2 only runs on hot days, so in spring and
  autumn there is no condition data before its failures. On a real site, a standby unit should be run on a schedule:
  that is when its condition is measured.
- **Lift door operators that wear fast** (1 and 2). The fault rate rises clearly only in the last week.
- **One AHU on the held-out year.**

Making the model more sensitive did not help. A lower warning z, a longer trend horizon or a lower high-risk threshold
only added false flags and earlier leads; it found none of the misses, which are in the data, not in the thresholds.

## In the platform

### The screen

**Maintenance › Failure risk** shows:
- counts of high, medium, low and under repair;
- the requests waiting for the planner, each with **Approve** and **Cancel**;
- every rated asset, with its risk, health, reason, failures so far and request.

An asset's page shows:
- its risk over the last 60 days;
- each indicator's z, severity and days to the limit, with its trend.

### Work order requests

A high risk opens a work order in the new state **requested**, assigned to the planner, with the risk and the reasons.
- A request is not opened if the asset already has one waiting or a work order open.
- Approving it needs the engineer role; it becomes an open work order for the technicians.
- Requests do not appear in the technicians' list.
- A request still waiting does not count in the maintenance scorecard (step 4.2).
- Predictive work orders are not counted as corrective, so they do not affect MTBF.

### API

| Method and path | Role | |
|---|---|---|
| `GET /api/predictive` | viewer | every rated asset, highest risk first, with counts and the last run |
| `GET /api/predictive/assets/{id}` | viewer | one asset: risk, health, indicators with trends, request |
| `POST /api/predictive/run` | engineer | rate now (otherwise once a day) |
| `GET /api/predictive/settings` | engineer | settings, the defaults and the failure profiles |
| `PUT /api/predictive/settings` | admin | `enabled`, `auto_request`, `interval_h`, `outdoor_tag`, `cfg` (any of the defaults in `CFG`) |
| `GET/POST /api/predictive/backtest` | viewer / admin | the saved backtest summary |
| `PATCH /api/work-orders/{id}` `{"state": "open" \| "cancelled"}` | engineer for a request | approve or cancel a request |

## Changes to the twin and the templates

- `model.py`: equipment wear and failures (`deg`, `failed`). With no plan set, the twin behaves as before.
- New points:
  - `sl1.p1.fault` and `sl1.p2.fault` (Modbus);
  - `gate-N.barrier-fault` and `gate-N.barrier-cycle-time` (REST).
- The twin now has 3,485 tags.
- The `vehicle-gate` template has two new roles, `barrier_fault` and `barrier_cycle_time` (template version 2).

## Test

- `platform/tests/test_predictive.py` covers:
  - 150 days of two chillers and a lift: the worn chiller and the lift are flagged at least 7 days ahead, the healthy
    chiller is not, and the repaired chiller returns to low risk;
  - the scoring;
  - the service raising one work order request;
  - requests needing a planner and staying out of the scorecard;
  - the API roles;
  - the screen in a browser, in English and Arabic.
- `pilots/gated-community/tests/test_gc16_predictive.py` is the CI job "predictive-backtest". It runs the year on the
  twin, then the live service 10 days before a failure the twin wore towards: the asset is high risk and its request
  waits for the planner.
- Held-out check: `python pilots/gated-community/predictive_backtest.py --seed 72`.
