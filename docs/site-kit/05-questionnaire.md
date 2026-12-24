# Data acquisition questionnaire

Send it before the site visit; the answers tell which systems, protocols and networks the site has, and so what the
survey must check and which gateway to order.

- The ready questionnaire for a gated community (300 villas, clubhouse, mosque, school, two gates): outdoor utilities,
  building systems, security and access, residents' services:
  [pilots/gated-community/survey/Data Acquisition Questionnaire - Gated Community Pilot.pdf](../../pilots/gated-community/survey/Data%20Acquisition%20Questionnaire%20-%20Gated%20Community%20Pilot.pdf)
  (fillable in any PDF reader; its questions are in `questionnaire-spec.json` beside it).
- For a tower, mall or hospital, or another customer: ask Claude for "a data acquisition questionnaire for <customer>"
  (the `data-acquisition-questionnaire` skill builds a tailored, fillable PDF). The answers then go into the
  **data acquisition report** and the **offer** (the `data-acquisition-report` and `build-offer` skills).
