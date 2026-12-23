# Real pilot site kit (roadmap step 8.2)

Everything Opcare needs to take a real compound, tower, mall or hospital from the first visit to Gate 8: **a real
compound live on the Buildings & compounds pack for 30 days.**

| Step | Document / screen | Who |
|---|---|---|
| 1. Questionnaire before the visit | [05-questionnaire.md](05-questionnaire.md) | Opcare sales + the customer |
| 2. Walk the site | [01-site-survey-checklist.md](01-site-survey-checklist.md) | Opcare engineer + the site's engineer |
| 3. Order the gateways | [02-gateway-bill-of-materials.md](02-gateway-bill-of-materials.md) | Opcare |
| 4. Install, map the tags, commission | [03-install-and-commissioning.md](03-install-and-commissioning.md) · [العربية](ar/03-install-and-commissioning.md) | Opcare engineer |
| 5. Hand over and go live | [04-go-live-pack.md](04-go-live-pack.md) · [العربية](ar/04-go-live-pack.md) | Opcare + the customer |
| 6. 30 days live, signed | **Acceptance → Gate 8** | Opcare admin + the customer |

What the platform does for it:

- **Assets → Industry packs** (step 8.1): the site's asset tree, alarm rules, maintenance plans, screens, reports and
  energy indicators from a few answers.
- **Assets → Tag mapping**: the site's own tag list (a CSV or Excel export of the BMS, SCADA or PLC, or the points
  of a source) matched to the equipment. Each point is either *mapped* (keeps the contractor's name) or *renamed*
  (gets the pack's name `<site>.<area>.<equipment>.<value>`). Mixed is normal. Suggestions export to CSV and import
  back after correction in Excel.
- **Acceptance → Commissioning**: the go-live check. The platform checks sources, bound equipment, live values, alarm
  rules raised or tested, on-call and messages, named people, the licence, maintenance plans and remote support; the
  engineer signs the survey, network, backup and restore, training, phones and handover. **Go live** starts Gate 8.
- **Acceptance → Gate 8**: uptime ≥ 99.5 %, used every day, data ≥ 98 % complete, ≥ 90 % of high and critical alarms
  acknowledged within 30 minutes, ≥ 4 work orders closed, over 30 days; week by week for the weekly review; signed
  by Opcare's admin with the customer's name.
- **Admin → Remote support**: the site sends its health to Opcare's support desk every few minutes (HTTPS, outbound,
  signed with the site's key); support bundles go only when the site's admin agrees (or automatically, if they chose
  so). Nothing connects into the site.

On the twin this is pilot test GC.25.
