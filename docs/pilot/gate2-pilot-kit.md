# Gate 2 pilot kit — 30 days of monitoring

**Gate 2 (end of Phase 2):** a 30-day monitoring pilot at a customer, with uptime of at least 99.5 % and the platform
used every day. This kit covers the rehearsal on the Gated Community twin (Khaled's choice, while the customer site is
chosen) and the real pilot afterwards. Both are measured the same way.

## 1. How it is measured (built into the platform)

Reports › **Pilot monitoring (Gate 2)**, or `GET /api/pilot`.

- **Each minute** the platform writes one row: how many enabled sources are connected, and how many values arrived.
- **Good minute:** the platform was running, values arrived, and at least 90 % of the sources were connected (the
  share is a setting).
- **Uptime:** good minutes divided by the minutes of the pilot. 99.5 % of 30 days allows **216 minutes** down or
  without data.
- **Kinds of outage** (listed when 2 minutes or longer):
  - *platform not running*: no row for those minutes;
  - *no data arriving*: running, but no values;
  - *sources disconnected*: values, but fewer than 90 % of the sources connected.
- **Used daily:** at least one person signed in with a user name opened the platform that day (machine tokens do not
  count). Changes made (acknowledgements, comments, work orders, reports…) are counted too.
- **Verdict:**
  - **On track:** the downtime so far still fits the 216 minutes, and every day so far was used.
  - **Passed:** the 30 days are over, uptime is at least 99.5 %, and every day was used.
- A report can carry a **"Uptime and use"** section, for example a weekly e-mail to Khaled with the week's uptime,
  outages and who used it.

The admin sets the first day under Reports › Pilot monitoring (Gate 2): the first day, the number of days (30), the
target (99.5) and the share of sources (90).

## 2. Rehearsal on the twin (30 days on a cloud server)

What runs: the 300-villa twin (17 kinds of equipment, 11 protocols) and the platform, in one container. The twin keeps
its meters across restarts, and the history is made once (2 days), on the first start only.

1. **Rent a small Linux server:** 2 vCPU, 4 GB RAM, 40 GB disk, Ubuntu 24.04, with Docker installed. Any cloud will do:
   Azure, AWS, DigitalOcean, Hetzner, or one in Egypt.
2. **Point a domain name at the server** (an A record), for example `pilot.opcareservices.com`.
3. **Start it on the server:**
   ```
   git clone https://github.com/motawiekhaled-art/Opcare-.git && cd Opcare-
   DOMAIN=pilot.opcareservices.com docker compose -f deploy/pilot-twin/docker-compose.yml up -d --build
   ```
   Caddy gets the HTTPS certificate by itself. Phones need HTTPS for the technician app's camera and push alerts.
4. **First day:**
   - Open `https://pilot.opcareservices.com/` and sign in as `admin` / `Opcare@2026`, then change the password (Admin).
   - Add the people who will use it daily (Admin), with their own user names.
   - In Reports › Pilot monitoring (Gate 2), set the first day.
5. **Updates during the 30 days:**
   ```
   git pull && docker compose -f deploy/pilot-twin/docker-compose.yml up -d --build
   ```
   Each update stops the platform for about a minute. That counts as downtime, as it would at a customer: plan
   updates, and keep them few.

**Daily routine for the rehearsal (10 minutes a day):**

| Who | Every day |
|---|---|
| Control-room operator (or Khaled's team member playing it) | Sign in, look at the overview, acknowledge new alarms, read the daily facility report |
| Technician (app) | Open **My alarms**; once a week, the plant readings round |
| Khaled | Once a week: Reports › Pilot monitoring (Gate 2) |

The twin raises alarms by itself: hidden villa leaks, gate events, pumps changing over. Those are enough to
acknowledge and to open work orders on. For incidents on demand (a pump trip, a fire alarm), run the twin locally
with `--usability`; its console takes `pump_trip pump=2`, `villa_leak villa=c-012` and `clear`.

## 3. The real pilot at a customer

| Before | Who | Done |
|---|---|---|
| Site chosen; a contact person and a sponsor named | Khaled | ☐ |
| Data Acquisition Questionnaire returned and the report approved (the `data-acquisition-*` skills) | Opcare | ☐ |
| Edge PC on site; installed with `docs/INSTALL.md`, then `tools/soak/install_check.py` passes | Opcare engineer | ☐ |
| Sources connected; tags, assets and alarm rules checked with the site's engineer | Opcare engineer | ☐ |
| Users created; people, rotas and policies under Alarms › Who is told; technicians' phones with the app and alerts on | Opcare + site | ☐ |
| A one-hour training session (operators and technicians: `docs/field/technician-app.md`) | Opcare | ☐ |
| First day set under Pilot monitoring (Gate 2); a weekly report with the "Uptime and use" section to Khaled and the sponsor | Opcare | ☐ |

**During the 30 days:** a weekly 30-minute review with the site. Look at uptime and outages, who used it, alarms that
were noise (tune the rules), and requests. Log every outage with its cause and fix.

**Exit:** Pilot monitoring shows **Passed** (uptime ≥ 99.5 %, used every one of the 30 days). The weekly reports and
the outage log make the pilot report for the customer, and the case for the order.

**If a day is missed or the downtime runs out:** the gate is not passed. Note the cause, fix it, and start the
30 days again; the measurement keeps the earlier days for the record.
