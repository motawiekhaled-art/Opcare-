# The licence

> Note: only Opcare's staff see the licence. Customers' people never see it.

## What a licence holds

- **Sites, each with a tag tier:** 1k, 5k, 20k, 100k or unlimited. A site's tags are those its sources publish;
  calculated tags are free.
- **Add-ons:** `analytics` (anomalies and forecasts), `predictive` (predictive maintenance), `assistant`,
  `sso` (single sign-on), `multisite` (customers), `residents` (the residents' app, priced per villa per year: the licence
  says how many villas may have resident accounts, `resident_villas`). Add-ons not in the licence are off.
- **Validity:** start and end dates, and 30 days of grace.
- Optionally, the **installation id** it is bound to, and the online renewal address.

With no licence installed, a **60-day evaluation** runs from the first start: 2 sites of 5k tags, all add-ons.

## Installing

Admin → Licence → **Install a licence file** and choose the file Opcare sent. Or on the server:
`python3 deploy/setup.py licence <file>`. The panel shows the validity, each site's use of its tier, and the
add-ons enabled.

Online renewal: **Check for a renewal now**, or let the platform check by itself before the end date.

## When the installation goes beyond its licence

| State | When | What happens |
|---|---|---|
| ok | inside the licence | — |
| warning | ends within 30 days, or a site uses 90 % of its tier | a banner for Opcare's staff |
| grace | more sites or tags than licensed, expired, another installation | banner, audit; everything works for 30 days |
| restricted | after the grace | no new sources or tags; unlicensed add-ons stop |

**Data collection, viewing, alarms, notifications and control never stop**, whatever the licence state. Fixing the
cause (a bigger licence, or removing a source) clears the state at once.

## Partners and licence requests (Opcare's staff)

**Admin → Licence → Partners and licence requests** lists Opcare's partners, the customers each owns and their people,
and the licence requests partners send from their portal. Make the licence offline with
`tools/licensing/opcare_licence.py` and the production key, then **Issue with file…**: the platform checks the file's
signature before the partner can download it. **Refuse…** asks for a reason, which the partner sees.
