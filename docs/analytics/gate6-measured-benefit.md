# Gate 6: one model in live use with a measured benefit

The gate asks that at least one of the phase 6 models is in live use and that its benefit is measured. Two models
are measured: the **leak model** (6.1, water) and the **operations assistant** (6.3, time).

- The measurement engine is `platform/daq_platform/benefit.py`: the A/B rules, the time model, the live months,
  the Gate 6 record and the monthly PDF.
- The screen is **Insights › Benefit**: this month's figures, the Gate 6 checks, the sign-off and the monthly report.
- The A/B on the twin is `pilots/gated-community/gate6_ab.py`. It is pilot test GC.18, which has its own CI job; the
  job keeps `ab.md`, `ab.json` and `benefit.pdf` as an artifact.

## Agreed with Khaled

| Question | Decision |
|---|---|
| Model in live use | Both: the operations assistant (time-saved target) and water leak detection (water target) |
| Measurement | A/B on the twin now; before/after on the site later |
| Targets | Water: ≥ 50 % less water lost, new leaks found within 48 h. Assistant: answers ≥ 3 × faster than finding them in the screens, ≥ 90 % right, handover writing time halved |
| Evidence | A live Benefit page, a monthly report, and the Gate 6 record signed |

The gate passes when one model meets all its checks. The site's before/after then confirms it.

## Water: the leak model

**The old way.** A villa leak is found when the monthly bill shows it:
- the meters are read on the 1st of the month;
- the bill reaches the resident 5 days later, and they call;
- the plumber fixes it 2 days after that.

A leak may also stop by itself before then.

**With the model.** The leak is found at the end of the second night that water ran all night (the moment the
insight opens). It is fixed 2 days later.

Water lost = the leak's rate × the hours it ran. All three settings (meter-reading day, bill delay, repair time) can
be changed under Benefit settings.

### A/B on the twin (plan 61, the 6.1 history: 182 days, counted from go-live after the 6-week warm-up)

| | Result | Target |
|---|---|---|
| Leaks running after go-live | 20: 11 new villa leaks (12 l/min, each stops by itself after 3–8 days) and the 9 the compound had before go-live | |
| Water lost the old way | 1,405 m³ | |
| Water lost with the model | 684 m³ | |
| Reduction | **51 % less** | ≥ 50 %: met |
| New leaks found within 48 hours | **10 of 11 (91 %)**; median 30 h after the leak started | ≥ 90 %: met |

**Where the saving comes from:**
- **The 9 leaks the compound had before go-live** (19–78 l/h each) run for weeks until a bill shows them. The model
  sees them as soon as it runs, and they are fixed two days later: 398 m³ lost the old way against 23 m³, 94 % less.
- **The new villa leaks** in the twin stop by themselves after 3–8 days, usually before the bill would catch them. Here
  the saving is the days between the repair (2 days after the model finds the leak) and the leak's natural end. On
  some leaks that is nothing.

**How firm the result is:**
- It passes **narrowly**.
- It is **sensitive to the repair time.** With repairs on the same day the saving would be larger. With 3 days it would
  fall below 50 %.
- The one new leak found after more than 48 hours started in the small hours: its first night was not a full night,
  so the model only had two full nights by the morning after the next.

### Live (Benefit page and monthly report)

A leak the model found counts as saved water only when a work order on that villa was done, meaning it was fixed:

> saved = the leak's night flow × (when the old way would have fixed it − when it was fixed)

- Insights that people dismissed do not count.
- **Live figures assume an unfixed leak would have kept running until the bill showed it.** The twin A/B, where each
  leak's natural end is known, is the more conservative measure.
- The money uses the water tariff's price per m³, or a price set under Benefit settings.

## Operations assistant

**The old way.** A question is answered by finding the answer in the screens. Its time is estimated with the
keystroke-level model (Card, Moran and Newell): for each kind of question, the screen path's points, clicks, typing,
page loads and reading (`SCREEN_STEPS`):

| Kind of question | Live | History | Alarms | Maintenance | Energy |
|---|---|---|---|---|---|
| Time in the screens | 11.5 s | 28.6 s | 30.1 s | 24.0 s | 27.0 s |

The median over the questions that need data (not the safety ones) is 27 s.

**With the assistant.** The time is typing the question plus the measured answer time.

**The handover:**
- by hand: looking up each fact in the screens, then typing every character;
- with the assistant: drafting it, then reading the draft at 230 words a minute and correcting a tenth of it.

### A/B on the twin

| Check | Result | Target |
|---|---|---|
| Answers against the screens | **Not measured yet: answer times need a real model.** Set `ASSISTANT_PROVIDER` and its key or server (the CI secrets of GC.17 also serve GC.18). | ≥ 3 × faster |
| Answers right (GC.17) | Needs a real model | ≥ 90 % |
| Handover of a control-room shift (16 facts, 162 words) | 420 s typed from the screens; 77 s drafted and corrected: **18 %** | ≤ 50 %: met |

So the assistant cannot pass the gate until a model has been graded. The water model carries the gate on the twin.

### Live

Benefit › Operations assistant shows, for the month:
- questions asked;
- the share marked right;
- the median answer time;
- the hours saved (each answer against the screen time, less typing and waiting);
- handovers drafted, and the minutes from the end of the shift to the signature, drafted against written by hand.

## The Gate 6 record

**Insights › Benefit** shows the five checks:

| Check | What it measures |
|---|---|
| W1 | water reduction |
| W2 | new leaks found within 48 hours |
| A1 | answers faster |
| A2 | answers right |
| A3 | handover time |

Each check shows its target, the twin result, and pass or fail.

How the record is filled and signed:
- An administrator saves the A/B result (`POST /api/gate6/ab` with `ab.json`).
- Engineers and managers sign it with their name, title and a comment.
- New evidence clears the signatures, so the record is signed again.
- The **monthly report** (PDF) holds the month's water and assistant figures, the Gate 6 checks and the signatures.

### On the site (before/after)

**Water.** Compare the water lost to leaks in the months before go-live with the months after:
- before: the bills and the water balance;
- after: the Benefit page.

**Assistant:**
- operators mark answers right or wrong in the tab;
- the screen time per question is replaced by times measured on site (Benefit settings `screen_seconds_per_question`);
- the handover is measured as minutes from the end of the shift to the signature, before and after the drafts.

## API

| Method and path | Role | |
|---|---|---|
| `GET /api/benefit?month=YYYY-MM` | viewer | the month's water and assistant figures |
| `GET /api/benefit/report.pdf?month=YYYY-MM` | viewer | the monthly report |
| `PUT /api/benefit/settings` | admin | `bill_day`, `bill_delay_days`, `repair_days`, `water_price`, `currency`, `screen_seconds_per_question` |
| `GET /api/gate6` | viewer | the checks, the A/B summary, the signatures |
| `POST /api/gate6/ab` | admin | save the twin A/B result (`gate6_ab.py` writes it) |
| `POST /api/gate6/sign` | engineer | `{name, title, comment}` |

## Test

- `platform/tests/test_benefit.py` covers:
  - the old way's dates and the A/B rows (found, not found, a leak that stops by itself);
  - the time models;
  - a live month: a confirmed leak fixed by a work order counts; a dismissed one does not;
  - the water price;
  - the Gate 6 record: no evidence, then the A/B, the roles, the signature, the signatures cleared by new evidence;
  - the PDF;
  - the page in a browser.
- `pilots/gated-community/tests/test_gc18_gate6.py` (CI job "gate6-benefit") runs the A/B on the twin, then the live
  month on the same history. The leak model finds a villa leak, a work order fixes it, the month counts the water saved,
  and the record is signed.

## How robust is the water result (found in step 7.2)

The twin's half-year used to end at the hour the job ran, so Gate 6 gave a different answer on different days. With the
same seed (61):

| Half-year ending | Water lost, less | New leaks found within 48 h | W1 / W2 |
|---|---|---|---|
| 2026-12-22 09:00 UTC (signed off) | 51 % | 91 % (10 of 11) | pass / pass |
| 2026-12-22 21:00 UTC | 50 % | 82 % (9 of 11) | pass / fail |
| 2026-12-22 18:00 UTC (CI on `main`) | 51 % | 82 % | pass / fail |
| 2026-12-15 00:00 UTC | 38 % | 82 % | fail / fail |

The history now ends at a fixed hour (`HISTORY_END` in `pilots/gated-community/analytics_backtest.py`), so the gate is
reproducible. The table shows two things:
- **Water:** the 50 % target holds for some windows and not others. The leak model's benefit is real but close to the
  target.
- **Within 48 h:** with only 11 new leaks, one leak found late moves the share by 9 points.

Before quoting the figure to a customer, run more windows and seeds (`OPCARE_BACKTEST_UNTIL`, `seed=`) and report the
range. The site before/after (still pending) is the real measure.
