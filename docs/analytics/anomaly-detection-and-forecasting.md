# Anomaly detection and forecasting (roadmap 6.1)

The platform looks at its own history every hour and reports what a person would want to know before it turns
into an alarm or a bill: a value that is out of its usual pattern, a reading that has frozen or is drifting, a
villa leaking water, water lost in the network, a tank that will run low, a pump bearing heading for its limit, a
bin that will be full before the collection, and tomorrow's energy demand.

- Models: `platform/daq_platform/analytics/core.py` (pure NumPy; scikit-learn only for the machine-learning
  candidates).
- Loading the history, running the use cases, scoring and the backtest: `analytics/runner.py`.
- The live service (hourly runs, insights, feedback, promotion to alarms, forecasts): `analytics/service.py`.
- The screens: the **Insights** tab (`platform/web/insights.js`), in English and Arabic.
- The backtest on the gated-community twin: `pilots/gated-community/analytics_backtest.py` (GC.15, a CI job of its
  own that keeps `backtest.md` and `backtest.json` as an artifact).

## Agreed with Khaled

| Question | Decision |
|---|---|
| Use cases | All four: abnormal values against the normal pattern; water leaks and losses; energy and demand forecast; equipment and tank forecasts |
| Models | Both, chosen per use case: statistics by default, machine learning only where the backtest shows a clear gain |
| Targets | Precision ≥ 80 %, recall ≥ 80 %, day-ahead forecast error ≤ 10 % |
| Alerts | An insights list with confirm / dismiss; an insight is promoted to an alarm by rule |

## Use cases and models

Every model works on hourly values (the `rollup_1h` table) and is causal: the hour being judged is compared only with
hours before it. The same code therefore scores a year of history in a backtest and the last hour in the live service.
Every statistical insight says why in words, with the numbers.

| Use case | What it finds | Statistical model (default) | Machine-learning candidate |
|---|---|---|---|
| Abnormal values | Out of pattern; stuck; drifting; several signals of one area changing together | The value against the same hour of the last 6 weeks and of the last 7 days (whichever is closer), in local time; spread from the same hours. Out of pattern at z ≥ 5. A routine that repeats on the last two days, a value common at this hour on 5 % of the last 28 days, on/off signals, and jumps when a pump or valve of the same equipment changed state are not faults. Stuck: unchanged for 8 hours although it normally changes every hour. Drift: the 24-hour average of z stays beyond 2.5 against the weeks and beyond 1.25 against the days. Live data also judges each hour's highest and lowest reading, so a spike of minutes is not hidden by the hour's average | Isolation forest on the z-features |
| Water | Villa leaks; network losses | Leak: the night's lowest use (01:00–05:00) ≥ 12 l/h on 2 nights in a row (a closed house uses close to 0). Losses: station outflow − villa use − irrigation against its own 4-week pattern, z ≥ 5 for 2 hours | — |
| Energy | Tomorrow's hourly demand, energy and peak of each meter | The hour-of-week profile of the last 4 weeks, adjusted by temperature (a slope per hour of the day; tomorrow's temperature = the same hour today) | Gradient boosting on hour, weekday, temperature, last week and yesterday, retrained weekly |
| Equipment and tanks | A tank that will run low; a bearing that will reach its limit; a bin full before collection | Tank: below its usual 5th percentile and the 6-hour trend reaches 25 % within 12 hours. Bearing: the daily maximum above outdoor temperature while running, its 14-day trend reaching 80 °C within 21 days. Bin: the usual filling profile by hour projected to the 07:00 collection, full at 90 % | — |

The model of each use case is chosen by the backtest: machine learning only when its F1 is at least 2 points better
than the statistics (for forecasts: a day-ahead error at least half a point lower).

## Backtest on the twin

`analytics_backtest.py` generates the compound's history with the twin's own physics and puts known faults in it
(`faults.py`), then runs every candidate over the history and scores it.

- The first 6 weeks are warm-up and not scored.
- Sensor faults on the pattern tags: stuck, spike, shift and drift, sized in units of the signal's own spread.
- Villa leaks, one at a time; 9 villas leak from the start ("hidden" leaks, also counted).
- Pipe bursts; supply cuts that last until the tanks are low; two pump bearings wearing out and replaced.
- An alert is right when it overlaps a fault on the same target from 1 hour before to 24 hours after, or falls in
  the window a burst or supply cut explains (the station, water and MV signals react to it). A fault is found when at
  least one alert overlaps it.
- Tank, bearing and bin alerts are right when the limit is actually crossed within the alert's horizon, found when
  the alert came before the crossing.
- Forecasts: the error of each day's energy (MAPE), plus hourly and peak errors.

The thresholds were tuned on fault plan 61 (182 days). Plan 63 (365 days) was not used for tuning. The figures are
from the runs of 21 December 2026 (the history ends at the hour of the run, so they move by a point or two between runs).

| Use case | Model | Plan 61, 182 days (tuned) | Plan 63, 365 days (held out) | Target |
|---|---|---|---|---|
| Abnormal values | statistics | precision 92.3 %, recall 72.4 % (21/29) | precision 79.2 %, recall 67.6 % (46/68) | 80 % / 80 % — **not met** |
| Abnormal values | isolation forest | precision 10.4 %, recall 72.4 % | precision 6.1 %, recall 50.0 % | not chosen |
| Water leaks and losses | statistics | 100 % / 100 % (26/26) | 100 % / 100 % (42/42) | met |
| Tanks and bearings | statistics | 100 % / 100 % (10/10) | 100 % / 100 % (10/10) | met |
| Energy, day ahead | statistics | 2.8 % | 2.9 % | ≤ 10 %: met (chosen) |
| Energy, day ahead | seasonal naive | 6.5 % | 5.3 % | — |
| Energy, day ahead | gradient boosting | 2.8 % | 3.6 % | not chosen (no clear gain) |

### Where abnormal values fall short

The pattern detector does not yet meet 80 % / 80 %. What it misses, by the backtest's lists:

- **Short spikes and small shifts that stay inside the signal's normal daily range.** A spike of 8 sensor spreads
  on a signal that swings much more than that over a day (header pressure, wet-well level, soil temperature) is
  within what the same hour has looked like in past weeks. On real data the hour's highest and lowest readings help
  (a spike of minutes stands out there); the twin's history has one value an hour, so the backtest cannot show that.
- **Slow drifts on signals with a strong routine** (wet-well level, transformer loads), which the daily baseline
  follows.
- On the held-out year, most false alerts are **substation loads in February** when the street lighting switches on
  with the earlier sunset: several signals of the substation change at once and are reported as one area change.
  Each one is a real change of pattern, but not a fault.

Tried and not kept, because they cost more than they gained on one plan or the other: weather adjustment of the
baseline, a ±1-hour tolerance on the time of day, a rolling spread, and an hour-to-hour step detector (it doubled the
false alerts for 1–2 more faults found).

What would close the gap, in order: run on the pilot site's real data with several samples per hour (the spike case);
label the first months of insights there (confirm / dismiss) and tune on them rather than on the twin; per-signal
thresholds from that feedback (already in place: each dismissal makes that signal 25 % less sensitive, up to 3 times).

## In the platform

### Insights

Each run (hourly by default, and on *Run now*) looks at the last 10 weeks. An insight is one episode of one model on
one target: open while it goes on (a leak stays open through the day after a leaking night), then ended. It keeps its
first and last hour, its score, the words of why, and the signals of an area change.

People with the operator role or above confirm or dismiss it with a note (a dismissal needs one). The confirmed share
of judged insights is the live precision shown on the tab. Dismissing makes that signal's model (or that villa's) 25 %
less sensitive, at most 3 times.

### Promotion to alarms

Settings › *Raise an alarm for*: a kind of insight (for example water leak), a lowest score and a priority. While such
an insight is open it is an alarm of rule `analytics.<use case>.<kind>` on its target: journaled, notified to the
on-call people and acknowledged like any other alarm, cleared when the insight ends.

### Forecasts

After each run, each energy meter gets tomorrow's 24 hourly values from local midnight, the day's energy and peak, and
how far off yesterday's forecast was.

### API

| Method and path | Role | |
|---|---|---|
| `GET /api/insights?state=open\|all&use_case=` | viewer | the list, open count, live precision, last run |
| `GET /api/insights/{id}` | viewer | one insight with its signal from 3 days before to 1 day after |
| `POST /api/insights/{id}/feedback` | operator | `{"verdict": "confirmed" \| "dismissed", "note": "..."}` |
| `GET /api/forecasts` | viewer | tomorrow's forecast of each meter |
| `GET /api/analytics/settings` | engineer | settings, the models running, whether scikit-learn is installed |
| `PUT /api/analytics/settings` | admin | `enabled`, `interval_min`, `history_weeks`, `site` (which tags each use case watches), `models`, `cfg`, `promote` |
| `POST /api/analytics/run` | engineer | run now |
| `GET /api/analytics/backtest` | viewer | the saved backtest summary |
| `POST /api/analytics/backtest` | admin | save a backtest result (`backtest.json`) and apply its choice of models |

`site` has the same shape as `site_config()` in `analytics_backtest.py`: `pattern` (include / exclude patterns),
`water` (villa registers, station outflow, what to subtract), `energy` (meters, outdoor temperature) and `limits`
(tanks, bearings with their running signal, outdoor temperature, bins).

### Installing

The platform image has NumPy and scikit-learn (both BSD-licensed). On a computer without NumPy the platform runs as
before and the tab says what to install; without scikit-learn the machine-learning candidates are simply left out.

## Test

- `platform/tests/test_analytics.py`: the models on synthetic series (shift, stuck, drift, short spike in the hour's
  extreme, on/off signals, area grouping, two-night leaks, forecasts), the scoring, the live service on a store with 10
  weeks of history (an insight opens, raises an alarm, ends, clears it; feedback; forecasts; settings checks), the
  API's roles, and the tab in a browser (English and Arabic).
- `pilots/gated-community/tests/test_gc15_analytics.py` (CI job "analytics-backtest"): the 182-day backtest on the
  twin, then the live service on the same history at an hour inside a leak it found: the insight opens and its alarm
  is raised.
- Held-out check: `python pilots/gated-community/analytics_backtest.py --days 365 --seed 63`.
