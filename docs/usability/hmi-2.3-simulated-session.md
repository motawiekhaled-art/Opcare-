# Step 2.3 screens — simulated staff session (score sheets)

> **SIMULATED. This is not the roadmap's usability pass.** Claude played three compound staff roles and did the ten
> tasks of the kit (hmi-2.3-usability-test.md) cold, in Arabic, on each role's device, working only from what the screen
> showed (screenshots of the real pilot in `--usability` mode, driven tap by tap). Times are estimates for a person
> (reading plus taps), and the SEQ/SUS figures are predictions, not answers from people. The aim was to find where real
> staff are likely to get stuck before they sit down. The roadmap pass still needs the real session with real staff.

Date: 13 December 2026 · build: branch `hmi` (PR #40) · pilot: Gated Community, `run.py --usability`

## Who

| | Role | Device | Profile used for judging |
|---|---|---|---|
| P1 | Gate guard | Phone (390 × 844) | Reads Arabic only, little experience with apps, will not read tag ids or English |
| P2 | Maintenance technician | Phone, tablet upright (1024 × 1366) for task 7 | Reads Arabic and some English, knows the equipment |
| P3 | Control-room operator | PC (1600 × 1000), phone for task 10 | Used to SCADA screens, reads English labels |

Two rounds: **Round 1** on the build as it was; then the issues were fixed (list below); **Round 2** on the fixed build.

Result: **S** done alone · **A** done with a hint from the moderator, or only after a long detour · **F** not done.

## P1 — Gate guard (phone)

| # | Task | R1 result | R1 wrong turns | R2 result | R2 taps | R2 est. time | Pred. SEQ R1 → R2 | Notes |
|---|---|---|---|---|---|---|---|---|
| 1 | Sign in, switch to Arabic | S | 0 | S | 4 | 40 s | 6 → 6 | The language button is the letter «ع»; recognisable, but small |
| 2 | Level of tank T-1 | S | 0 | S | 1 | 12 s | 6 → 7 | |
| 3 | Which pumps are running | S | 1 | S | 0 | 15 s | 5 → 7 | R1: list ran P-3, P-2, P-1 in Arabic (reversed) |
| 4 | Pump trip: find and acknowledge | S | 0 | S | 3 | 30 s | 6 → 6 | Faceplate title still English («Booster pump P-2») |
| 5 | Electricity of neighbourhood C | **A** | 2 | S | 0 | 15 s | 3 → 6 | R1: total was under 50 villas (≈3,300 px of scrolling), or shown as `gc.zone-c.total.elec-kw` |
| 6 | Gate 2 state and visitors inside | **F** | 3 | S | 1 | 25 s | 2 → 6 | R1: «مفتوح: closed» and visitors only as `gc.gate-2.visitors-inside` |
| 7 | T-1 over the last 24 h | S | 0 | S | 3 | 30 s | 5 → 5 | Chart has no hour marks on its time axis |
| 8 | Technician on call | **A** | 2 | S | 1 | 20 s | 3 → 5 | R1: link at the very bottom; page opened half-scrolled. Rota titles still English |
| 9 | Villa C-012 leak: find, shelve 1 h with reason | **F** | — | S | 4 | 60 s | 1 → 5 | R1: the shelve form vanished within a second (live refresh); «تعليق» read as «comment» |
| 10 | Header pressure on the phone | S | 0 | S | 1 | 15 s | 6 → 6 | |
| | **Total** | **6 S · 2 A · 2 F** | | **10 S** | | ≈ 4.4 min | | Predicted SUS: R1 ≈ 48, R2 ≈ 70 |

## P2 — Maintenance technician (phone; tablet for task 7)

| # | Task | R1 result | R1 wrong turns | R2 result | R2 taps | R2 est. time | Pred. SEQ R1 → R2 | Notes |
|---|---|---|---|---|---|---|---|---|
| 1 | Sign in, Arabic | S | 0 | S | 4 | 30 s | 6 → 6 | |
| 2 | T-1 level | S | 0 | S | 1 | 10 s | 7 → 7 | |
| 3 | Pumps running | S | 0 | S | 0 | 10 s | 6 → 7 | |
| 4 | Pump trip: find and ack | S | 0 | S | 3 | 20 s | 6 → 7 | |
| 5 | Neighbourhood C kW | S | 1 | S | 0 | 10 s | 4 → 7 | R1: read it from the tag id |
| 6 | Gate 2 and visitors | S | 1 | S | 1 | 20 s | 4 → 6 | R1: «مفتوح: closed» made him look twice |
| 7 | T-1 24 h trend (tablet, upright) | **A** | 2 | S | 3 | 25 s | 3 → 6 | R1: the drawing at half size, captions ≈7 px; had to pinch-zoom. R2: upright tablets get the list |
| 8 | Technician on call | S | 1 | S | 1 | 15 s | 4 → 6 | |
| 9 | Villa leak: shelve with reason | **F** | — | S | 3 | 40 s | 1 → 6 | R2: taps the alarm in «إنذارات الحي C» and lands on the villa |
| 10 | Header pressure on phone | S | 0 | S | 1 | 10 s | 6 → 7 | |
| | **Total** | **8 S · 1 A · 1 F** | | **10 S** | | ≈ 3.2 min | | Predicted SUS: R1 ≈ 62, R2 ≈ 80 |

## P3 — Control-room operator (PC; phone for task 10)

| # | Task | R1 result | R1 wrong turns | R2 result | R2 clicks | R2 est. time | Pred. SEQ R1 → R2 | Notes |
|---|---|---|---|---|---|---|---|---|
| 1 | Sign in, Arabic | S | 0 | S | 4 | 25 s | 6 → 6 | |
| 2 | T-1 level | S | 0 | S | 1 | 8 s | 7 → 7 | Drawing reads well; some Arabic captions touch pipes |
| 3 | Pumps running | S | 0 | S | 0 | 8 s | 7 → 7 | |
| 4 | Pump trip: find and ack | S | 0 | S | 3 | 15 s | 7 → 7 | Blinking priority marker on the Water button and on P-2 |
| 5 | Neighbourhood C kW | S | 0 | S | 0 | 5 s | 7 → 7 | On the overview |
| 6 | Gate 2 and visitors | S | 0 | S | 1 | 12 s | 6 → 6 | |
| 7 | T-1 24 h trend | S | 0 | S | 1 | 10 s | 6 → 6 | Trend already on the water screen |
| 8 | Technician on call | S | 0 | S | 1 | 10 s | 6 → 6 | |
| 9 | Villa leak: shelve with reason | **A** | 2 | S | 4 | 35 s | 2 → 6 | R1: form vanished in the faceplate; got there through the Alarms page, where «تعليق…» and «تعليق نصي…» sit side by side |
| 10 | Header pressure on phone | S | 0 | S | 1 | 15 s | 6 → 6 | |
| | **Total** | **9 S · 1 A** | | **10 S** | | ≈ 2.4 min | | Predicted SUS: R1 ≈ 74, R2 ≈ 83 |

## What tripped them up, and what was done

| # | Issue | Who | Severity | Fixed in this PR |
|---|---|---|---|---|
| 1 | The shelve form in a faceplate was wiped by the next live value (≈1 s), so nobody could type a reason. The automated test was too fast to notice | all | Critical | Faceplate rebuilds the alarm list only when an alarm changes; test now waits 3 s before typing |
| 2 | Phone list showed tag ids (`gc.gate-2.visitors-inside`) for figures whose caption sits beside them on the drawing | P1, P2 | Critical for Arabic-only staff | List borrows the caption to the left (and the button above: «الحي C · الكهرباء»); pilot figures without a caption got labels; test checks all 12 screens |
| 3 | The twin flagged a "leak" in 276 of 300 villas (steady household flow > 2 h), drowning the real alarms (badge 276) | all | Critical (pilot) | Household water now comes in bursts; only real leaks flag (≈5–9) |
| 4 | Shelve was «تعليق», the same word as comment («تعليق نصي») | all | High | Shelve is now «تأجيل», comment «ملاحظة» |
| 5 | Long groups (50 villas) came before the summary and links: neighbourhood total and «من المناوب» needed ~3,000 px of scrolling | P1, P2 | High | Groups over 20 rows go last |
| 6 | Opening a screen or page kept the old scroll position (landed mid-page) | P1, P2 | Medium | Screens and pages open at the top |
| 7 | Upright tablet drew the 1920-wide screen at half size (captions ≈7 px) | P2 | High on tablets | Upright tablets and narrow windows get the list; the «رسم/قائمة» button still overrides |
| 8 | Arabic list ran right-to-left by drawing position: P-3 before P-1, C-010 before C-001 | P1 | Medium | Lists follow drawing order in both languages |
| 9 | Gate shown as «مفتوح: closed»; text values untranslated; «2.00» visitors | P1, P2 | Medium | State widgets show their own text («مغلقة»), text values translated, decimals respected |
| 10 | Check valves and other drawing-only symbols took rows in the list | P1 | Low | Dropped from the list |
| 11 | Alarms listed on a screen could not be tapped | P2 | Medium | Tapping one opens the faceplate of what raised it |
| 12 | «?» for a missing value | P1 | Low | «لا توجد قراءة» |

## Still open (not fixed here)

1. **Asset names are English inside Arabic text**: «Villa C-012», «Booster pump P-2», «Neighbourhood C», rota titles
   («MAINTENANCE ON CALL»), screen folders. Needs an Arabic name on assets and rotas (`name_ar`) used in messages,
   faceplates and lists. Suggested as a small follow-up step; it touches the asset model.
2. **Language per person**: guards should start in Arabic without finding «ع». Store the language on the user account.
3. **Trends** have no hour marks, and the overview power trend shows the grid line but not solar.
4. **Phone faceplate** shows tag ids and timestamps; useful to engineers, noise for guards.
5. The **on-call page** shows the red "no channel set up" warning to operators; it should go to admins only.
6. Villa rows read «القدرة: نعم»; «الكهرباء: موجودة» would be plainer.
7. On the PC drawing some Arabic captions touch pipes or boxes («ضغط الخط», «إلى الشبكة»).

## How it was run

A small driver started the pilot exactly as `run.py --usability` does (accounts operator1–3, two days of history) and a
browser at each role's screen size. Each step was one tap on visible text or a position, followed by a screenshot that
was read before deciding the next tap, as a person would. Moderator incidents were the kit's (`pump_trip pump=2`,
`villa_leak villa=c-012`, `clear`). Round 2 was run on the fixed build; tasks whose path the fixes did not touch were
re-checked on the screens they use.
