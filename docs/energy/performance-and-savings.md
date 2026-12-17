# Energy performance and savings (roadmap step 3.2)

Energy › **Performance and savings** shows the site's energy performance indicators (EnPIs, ISO 50001) against their
base period, and the savings of energy measures worked out from a baseline model (ISO 50006, IPMVP option C).

## Indicators (EnPIs)

An EnPI is a numerator over a denominator, e.g. kWh per m³ pumped, per occupied villa per day, per km of road per
night, kW per ton of refrigeration, or a percentage (scale 100). Each part is made of **sources**, one figure per day or
month from the history:

| Source | Figure for an interval |
|---|---|
| Meter | the meter's consumption (energy model, step 3.1) |
| Counter increase | the increase of a counter tag (× factor) |
| Rate × hours | a rate's average × the hours: kW → kWh, m³/h → m³, % load × rated TR → TR·h |
| Hours on | the hours a status was on (e.g. a photocell: dark hours) |
| Average | a tag's average |
| Cooling / heating degree days | from an outdoor temperature, by the hourly method; base in °C |
| Days | the interval's length |
| Constant | e.g. 14.2 km of lit road |
| Number of assets | e.g. villas whose attribute Occupied is true |

The numerator's sources are added; the denominator's are added, then multiplied by the "per" sources (e.g. days). The
table shows the base period's value, the reporting period's, and the change. **The change is not normalised**: a
hotter month raises kWh per villa without anything getting worse. That is what baselines are for.

## Baselines and savings

A baseline is a linear regression of the energy on its relevant variables over a base period before a measure:

    E = intercept + b1 × variable1 + … (up to six variables, daily or monthly intervals)

For degree days, base **auto** tries every balance point from 10 to 30 °C (0.5 °C steps) and keeps the one that fits
best. The model is kept with its statistics:

| Check (ASHRAE Guideline 14) | Limit | If not met |
|---|---|---|
| CV(RMSE) | ≤ 25 % daily, ≤ 15 % monthly | not valid |
| Each variable's t-statistic | \|t\| ≥ 2 | not valid |
| R² | ≥ 0.75 | warning only: a small CV(RMSE) with little variation is acceptable |

For a reporting period the model, with that period's variables, gives the **adjusted baseline**: what would have been
used without the measure. Savings = adjusted baseline − metered, interval by interval and cumulative, with the
**fractional savings uncertainty at 90 %** (ASHRAE Guideline 14, without the autocorrelation correction). Intervals whose
variables lie outside the baseline's range (beyond 10 %) are flagged: the model is used there beyond what it was fitted
on.

## The energy engineer's check

**Engineer's workbook (Excel)** downloads, for the baseline and the reporting period shown:

- *Read me*: the method, the definitions, the platform's result, and a sign-off block (name, signature, agrees yes / no,
  remarks);
- *Baseline*: the baseline intervals' data and the model as live formulas (LINEST, R², degrees of freedom, CV(RMSE),
  t-statistics), next to the platform's coefficients;
- *Reporting*: the reporting intervals, adjusted baseline and savings as formulas, totals, savings %, and the
  uncertainty with TINV.

Opened in Excel or LibreOffice, the formulas recalculate on their own, independently of the platform. The automatic
tests recalculate the workbook in LibreOffice and require the same coefficients and savings. On the real site, the
customer's energy engineer reviews the same workbook and signs it off.

**Sign-off procedure (real site):**

1. Agree the measures, the base period (normally 12 months before the first measure) and the relevant variables with
   the engineer.
2. Define the baselines; check they are valid. Agree a fix for any warning, such as another variable or a monthly
   interval.
3. After each reporting period (monthly), send the engineer the workbook.
4. The engineer recalculates the workbook, checks the data against the meters (spot readings) and signs the *Read me*
   sheet.
5. File the signed workbook with the period's energy review (ISO 50001 clause 6.3).

## API

| Endpoint | Role | What |
|---|---|---|
| `GET /api/energy/performance` | viewer | indicators and baselines (with their models) |
| `GET /api/energy/enpis/values?from=&to=&interval=day\|month&ids=` | viewer | indicator values per interval, base value, change, savings by ratio |
| `PUT` · `DELETE /api/energy/enpis/{id}` | engineer | an indicator |
| `PUT` · `DELETE /api/energy/baselines/{id}` | engineer | a baseline (fitted when saved) |
| `GET /api/energy/baselines/{id}/savings?from=&to=` | viewer | adjusted baseline, metered energy, savings, uncertainty |
| `GET /api/energy/baselines/{id}/data?from=&to=` | viewer | the intervals' energy and variables |
| `GET /api/energy/baselines/{id}/workbook?from=&to=` | viewer | the engineer's workbook (.xlsx) |
