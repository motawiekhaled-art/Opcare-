# Carbon and ESG (roadmap step 3.3)

Energy › **Carbon and ESG** keeps the site's greenhouse-gas inventory by the GHG Protocol Corporate Standard, and the
monthly carbon and ESG report sends it out.

## What is counted

| Scope | Sources (Gated Community pilot) | Activity data |
|---|---|---|
| 1 | standby generator (diesel), patrol cars (petrol), maintenance truck (diesel), chiller and split-unit refrigerant top-ups (R-134a, R-410A) | fuel receipts and job sheets, typed in |
| 2 | electricity for the compound's services: the 11 kV intake less the villas' feeders | metered (energy model, step 3.1) |
| 3, reported apart | residents' electricity and natural gas | metered |
| memo, outside the scopes | R-22 top-ups (HCFC-22 is not a Kyoto gas) | job sheets |
| memo, never subtracted | rooftop solar generation × the grid factor: emissions avoided | metered |

The boundary is operational control: the operator's own sources in Scopes 1 and 2, the residents' homes apart.

**Scope 2** is reported two ways:

- **location-based**: the grid factor;
- **market-based**: a supplier's or contract factor when the source has one. Egypt publishes no residual mix, so
  without one the market-based figure falls back to the location factor, as the GHG Protocol's Scope 2 Guidance
  allows.

**Intensity** is tonnes CO2e of Scopes 1 + 2 per occupied villa.

**Target:** Scopes 1 + 2 down 30 % from 2026 to 2030. This is editable.

## Emission factors

Every factor names its source and, where it is worked out, its derivation. A factor is changed by adding a **version**
with a later "valid from" date. Each month is calculated with the version in force on its first day, so months already
reported do not move.

| Factor | Value | Source |
|---|---|---|
| Egypt grid electricity (default) | 0.438 kg CO2e/kWh (2025) | Ember (2026) via LowCarbonPower. It is a life-cycle intensity: replace it with the IEA's combustion factor where the client has the IEA data |
| Egypt grid, 2021 | 0.402 kg CO2/kWh | Climate Analytics |
| Egypt grid, IFI combined margin | 0.411 kg CO2/kWh | IFI harmonised dataset v2.0. For project accounting (avoided emissions), not for an inventory |
| Diesel, generators | 74.1 kg CO2, 3 g CH4, 0.6 g N2O per GJ; 43.0 GJ/t; 0.84 kg/L | IPCC 2006 |
| Diesel, vehicles | 74.1 kg CO2, 3.9 g CH4, 3.9 g N2O per GJ | IPCC 2006 |
| Petrol, vehicles | 69.3 kg CO2, 33 g CH4, 3.2 g N2O per GJ; 44.3 GJ/t; 0.74 kg/L | IPCC 2006 |
| Natural gas, homes | 56.1 kg CO2, 5 g CH4, 0.1 g N2O per GJ; 36.5 MJ/m³ (assumed: check the supplier's bill) | IPCC 2006 |
| Refrigerants | GWP of the blend from its components: R-410A = 50 % HFC-32 + 50 % HFC-125 | IPCC AR6 (AR5 selectable) |

Global warming potentials are IPCC AR6, 100-year: CH4 29.8, N2O 273, HFC-32 771, HFC-125 3,740, HFC-134a 1,530. AR5 can
be selected in the settings.

## Audit trail

**Audit trail** on any source shows:

- the formula with its numbers;
- the factor version, its source and its derivation;
- the GWPs used;
- the receipts with their document numbers, who typed them and when (or the metered activity day by day);
- every change made to the source or its factor.

The platform's audit log records every change to factors, sources, entries and settings.

## The GHG worksheet and the external review

**GHG worksheet (Excel)** downloads the period's inventory:

- *Read me*: the boundary, the method and the platform's totals, with a reviewer's sign-off block;
- *GWP*: the GWPs, and each refrigerant blend's GWP as a formula;
- *Factors*: every factor version used, with kg CO2e per unit as a formula;
- *Calculation*: one row per source and month, with activity × factor per gas → t CO2e (location-based and
  market-based);
- *Summary*: SUMIFS by scope and month, next to the platform's totals.

The formulas recalculate in Excel or LibreOffice, independently of the platform. The automatic tests recalculate the
worksheet in LibreOffice and require the platform's totals.

**External review (real site):**

1. Agree the boundary, the sources and the factors with the reviewer before the first period.
2. Each quarter (or year), send the worksheet with the period's receipts and the energy model's utility-bill
   reconciliation (step 3.1). That reconciliation shows the metered electricity agrees with the utility's bills.
3. The reviewer:
   - recalculates the worksheet;
   - samples receipts against the entries, using the audit trail on the Carbon page;
   - checks the factors' sources;
   - signs the *Read me* sheet.
4. File the signed worksheet. A correction is made by entering it in the platform, not by editing the worksheet, so
   the platform and the worksheet stay the same.

## The monthly report

The report section **Greenhouse gases** (type `carbon`) can be put in any report. The pilot's *Monthly carbon and ESG
report* (on the 1st, 08:30) sends it with the utilities figures, as PDF and Excel in Arabic or English. A WhatsApp
summary gives one line with the CO2e totals.

## API

| Endpoint | Role | What |
|---|---|---|
| `GET /api/energy/carbon` | viewer | factors (all versions), sources, recent entries, presets, settings |
| `GET /api/energy/carbon/inventory?from=&to=&interval=month\|day` | viewer | the inventory: per source and interval, totals by scope, intensity, memo |
| `GET /api/energy/carbon/audit/{source}?from=&to=` | viewer | the audit trail of one source's figure |
| `GET /api/energy/carbon/worksheet?from=&to=` | viewer | the GHG worksheet (.xlsx) |
| `PUT /api/energy/carbon/factors` · `DELETE /api/energy/carbon/factors/{id}/{valid_from}` | engineer | factor versions |
| `PUT` · `DELETE /api/energy/carbon/sources/{id}` | engineer | emission sources |
| `POST /api/energy/carbon/entries` · `DELETE /api/energy/carbon/entries/{id}` | operator | receipts and job sheets |
| `PUT /api/energy/carbon/settings {gwp, intensity, memo, target}` | engineer | settings |
