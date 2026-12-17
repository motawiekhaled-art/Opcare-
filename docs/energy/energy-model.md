# Energy model (roadmap step 3.1)

The **Energy** tab shows what each meter used and what it cost, month by month, and checks the utility's bills against
the platform's own figures. Four pages:

| Page | What it is for | Who can change it |
|---|---|---|
| Use and cost | 12 months per meter (the current month so far, marked *), quantity and cost; a chart of the meter picked | — |
| Utility bills | each bill against the platform; type in a bill from the paper bill | operator (bills), engineer (tolerance) |
| Meters | counter tags on assets, and virtual meters | engineer |
| Tariffs | the site's tariffs; Egyptian presets with their source and date | engineer |

## Meters

A **meter** is a counter tag that only goes up (kWh, m³) on an asset. The consumption of a period is the increase of the
counter from its last value before the period to its last value in it, times a **factor** (a CT ratio, or 0.001 for a
Wh counter). A two-way electricity meter also has an **export counter** (energy sent to the network by roof solar), and
a **demand tag** (kW) when the tariff charges for the highest demand.

A **virtual meter** is a sum of other meters and tags, each line with a factor (1 adds, −1 takes away). A tag pattern
with `*` sums many counters in one line:

| Virtual meter | Lines |
|---|---|
| 11 kV and transformer losses | intake − T1 − T2 |
| Common services | T1 + T2 − every LV feeder (`gc.ss*.feeder-*.energy-import`) |
| Water not billed | inlet − every villa (`gc.zone-*.*.water-m3`) − clubhouse, mosque, school, irrigation |

## Tariffs

A tariff has **classes** and **blocks**: the month's total picks the class (the first whose limit it does not pass),
and inside the class the blocks are charged one after the other, each up to its limit, counted from zero. A flat price
is one class with one block. On top of that, any of:

- **time of use** — each hour at its period's price (peak 17:00–22:00, say; days of the week and months can be set);
- **solar export** — net metering (the export first offsets the import of the month; a surplus is carried as a credit)
  or a price per kWh exported;
- a **demand charge** per kW of the highest demand (with a minimum), a **monthly fee**, fixed **fees** per bill;
- **surcharges** as a percentage of the energy charge (sewage = 80 % of the water charge) or of the subtotal (VAT).

A utility's monthly bill charges the month's quantity as it is; for periods far from a month (a week, say) the limits
and monthly charges are scaled to the days. **Try it** on the tariff page works out a month's bill line by line.

### Presets (Egypt)

The presets are copied into a site tariff (**Use a copy**) and should be checked against a real bill: the published
sources do not always agree, and each preset says where its figures come from.

| Preset | Figures | Source |
|---|---|---|
| Residential electricity, August 2026 | 0–50 kWh 0.68; 51–100: 50 at 0.68, rest at 0.98; 101–650 in blocks of 1.15 / 1.73 / 2.14; 651–1000 all at 2.41; over 1000 all at 2.74 EGP/kWh; service EGP 1–40 by class | egytric.com, quoting EgyptERA and the Ministry of Electricity |
| Commercial electricity, April 2026 | 1.62 / 2.16 / 2.64 / 2.74 / 2.79 EGP/kWh by class | EgyptERA schedule, April 2026 (class limits from the earlier commercial schedule: check) |
| Medium voltage 11/22 kV, April 2026 | 2.55 EGP/kWh | EgyptERA schedule, April 2026 |
| Household water, 2026 | 0–10 m³ 2.00; 10–20 3.00; 20–30 4.00; over 30 4.50 EGP/m³; sewage 80 %; service EGP 15 | banker.news, June 2026 |
| Household gas | 0–30 m³ 2.50; 31–60 3.25; over 60 3.75 EGP/m³, all of the month at its tier | invest.albanknote.com (no effective date given) |
| Time of use (template) | peak 17:00–22:00 3.45, other hours 2.30 | example prices: enter the contract's |

## Utility bills

Type in a bill from the paper bill: the meter, the **two reading dates**, the quantity billed, the amount, the export
(two-way meters), the readings and the bill number; tick **estimated reading** when the utility did not read the meter.
For every bill the platform checks:

1. **Metering** — its own consumption between the two reading dates (local midnight) against the bill's quantity (and
   export);
2. **Tariff** — the meter's tariff applied to the bill's own quantity against the bill's amount.

Both within the tolerance (±2 %, setting on the bills page) is a pass. An estimated bill is shown but not counted. The
same reading dates typed again replace the bill (a correction).

## API

| Endpoint | Role | What |
|---|---|---|
| `GET /api/energy` | viewer | meters, tariffs, bills, presets, settings |
| `GET /api/energy/usage?month=YYYY-MM` · `?from=&to=` (dates or times) `&meters=` | viewer | consumption, export, highest demand and cost line by line, per meter |
| `GET /api/energy/monthly?months=12&meters=` | viewer | quantity and cost per meter per month |
| `GET /api/energy/reconcile` | viewer | every bill against the platform; the verdict |
| `POST /api/energy/cost {tariff \| tariff_id, quantity, export, max_kw, days}` | viewer | what a quantity costs |
| `PUT /api/energy/meters/{id}` · `DELETE` | engineer | a meter (loops between virtual meters refused) |
| `PUT /api/energy/tariffs/{id}` · `DELETE` | engineer | a tariff (one in use cannot be deleted) |
| `POST /api/energy/bills` · `DELETE /api/energy/bills/{id}` | operator | bills |
| `PUT /api/energy/settings {tolerance}` | engineer | the tolerance in % |
