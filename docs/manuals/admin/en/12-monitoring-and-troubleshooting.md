# Monitoring and troubleshooting

## Watching the installation

- **Live values**: each source's state, points, values per second and last error; its events.
- **Alarms → Figures**: alarm load, floods, standing alarms.
- **Admin → Audit log**: sign-ins, refusals, every change.
- `GET /api/health` answers when the platform is up: point the site's monitoring at it.
- Put a **bad quality** alarm rule on one tag of each source, so a source that loses its device raises an alarm.

## Day-to-day commands (on-premise)

| Task | Command |
|---|---|
| Status | `sudo docker compose -f deploy/docker-compose.yml ps` |
| Logs | `sudo docker compose -f deploy/docker-compose.yml logs -f --tail 100 edge` (or `platform`, `broker`, `db`) |
| Restart one part | `sudo docker compose -f deploy/docker-compose.yml restart edge` |
| Stop / start | `… down` / `… up -d` (data is kept) |

Everything restarts by itself after a power cut.

## Common problems

| Symptom | Likely cause | What to do |
|---|---|---|
| A source stays **Connecting** | wrong address or port, firewall, device busy | **Test connection**; check the route from the edge agent; check the device allows the agent's address |
| Values **bad** with "timeout" | the device is slow or overloaded | raise the timeout, lower the polling rate, group the reads |
| Values wrong by a factor | scaling or byte order | check the tag's scaling and word order against the device's register map |
| An edge gateway offline | its link to the broker | the gateway keeps buffering; check 8883 to the server and its certificate; values arrive in order when the link returns |
| Browsers warn about the certificate | the site CA is not trusted | distribute the site CA, or install the customer's certificate (`setup.py https`) |
| "Disk almost full" | history retention too long for the disk | shorten the full-detail retention, or add disk |
| A licence banner | beyond the licence (chapter 9) | data collection continues; contact Opcare |

## Remote support

**Admin → Remote support** sends this installation's health to Opcare's support desk every few minutes: sources
connected and down, alarms, the licence, free disk, uptime, errors logged. It is one HTTPS request out through the
firewall, signed with the site's key; nothing connects into the site. Opcare gives the desk's address, the key id and
the key; type them, tick *Send this site's health to Opcare*, *Save* and *Send now*.

The key is kept encrypted in the database with the server's data key (`deploy/secrets/platform/data_key`, made at
installation; servers installed before 9.0 get it with their next update). When Opcare gives the site a **new key**,
the old one keeps working for 7 days: type the new key and *Save* when convenient. The old key stops as soon as the
site sends with the new one.

**At Opcare (the support desk):** the line above the sites shows how many are ok, silent, warning or behind on updates.
*New key* on a site's row makes a new key, shown once (the old one keeps working as above).
`GET /api/support/desk-status` gives the same summary as JSON for an outside monitor (`ok` is false while a site is
silent).

When Opcare asks for a **support bundle**, it appears on the same page (with *Ask me first*, the default): press
*Send the bundle*. A bundle holds the health, the settings and source configurations with every password, secret, key,
token and certificate replaced by `***`, the alarm rules, the last log lines and audit records; no history and no
contact details. *Download a support bundle* gives the same file to send another way.

## Getting help

Collect: the version (the release you installed), the logs of the part concerned (`… logs --since 1h platform > platform.log`),
and the source's events. Send them to Opcare's support or your partner.
