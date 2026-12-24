# Portfolio: many compounds in one view

**Portfolio** (the first tab) shows every compound you look after on one page: the ones this server runs, and the
ones that run their own server and link in. It is for developers with several compounds, facility-management
companies, and Opcare.

## What the page shows

- **Compounds**: one row per compound with the last 30 days: uptime, high and critical alarms acknowledged within
  30 minutes, high and critical alarms active now, open work orders, energy per villa (or per m² or bed) last month,
  sources down, villas and the Gate 8 status. ▲ marks the best compound for each figure, ▼ the worst. A linked
  compound that has not reported for 15 minutes shows *not reporting*.
- **High and critical alarms, every compound**: one list, the most serious first. *Open* takes you to the alarm on
  this server, or to the compound's own server.
- **Monthly report**: last month's portfolio report as a PDF, in English or Arabic.

A customer's people see only their own compounds: the sites of their tenant, and the linked compounds given to it.

## Linking a compound that runs its own server

Nothing connects into the compound. The compound sends its figures out to the portfolio server every 5 minutes, signed
with its key, the same way remote support works.

1. On the **portfolio server**: Portfolio → *Compounds linking in*, type the compound's name and the tenants that
   should see it (for example the FM company and the compound's developer), and press *Give the compound a key*.
   Copy the member id and the key: the key is shown once.
2. On the **compound's server**: Portfolio → *This server's links out*, type the portfolio server's address, the member
   id and the key, and press *Add the link*, then *Send now*. A server can link to up to three portfolio servers.

Both keys are kept encrypted with each server's data key (chapter 10).

## The monthly report

The portfolio server sends last month's report on the 2nd of each month, by e-mail, in each person's language. Under
*Monthly portfolio report*, list the reports: a name, the tenant whose compounds it covers (or none for all) and the
people (from Notifications) who receive it.

## Rolling out a new compound

*Roll out a new compound* sets up a compound from the industry pack, starting from an existing compound's answers
(neighbourhoods, villas, pump stations, gates…). Change only what differs, press *Preview* to see what it will make,
then *Set it up*. For a compound on another server, `GET /api/portfolio/rollout/<site>` gives the template, and
`POST /api/portfolio/rollout` with that template applies it there.
