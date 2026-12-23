# Hardening guide — Opcare Data Acquisition Platform

Roadmap step 5.3 (IEC 62443-3-3 SR 7.6: every security setting and its default). The zones are in
[zones-and-conduits.md](zones-and-conduits.md), and the SL 2 assessment is in
[iec62443-3-3-gap-assessment.md](iec62443-3-3-gap-assessment.md). The automated penetration test proves each
setting on every change and can be run against a site (`security/README.md`).

## Platform (central)

| Setting | Default | What it does | SR |
|---|---|---|---|
| HTTPS on `OPCARE_HTTPS_PORT` (8443) with `OPCARE_HTTPS_CERT` / `OPCARE_HTTPS_KEY` | on in `deploy/` (certificate from the site CA, `setup.py init`; existing installations: `setup.py https`) | TLS 1.2 or newer only; HSTS on HTTPS answers | 3.1, 4.1, 1.13 |
| Plain HTTP 8080 | bound to 127.0.0.1 in `deploy/` | for the computer itself and the install check only | 5.2 |
| `OPCARE_SESSION_IDLE_MIN` (`SESSION_IDLE_MIN` in `.env`) | 60 | sign out after idle minutes; 12 hours after sign-in at the latest | 2.5 |
| `OPCARE_LOGIN_BANNER` (`LOGIN_BANNER`) | empty | the site's system-use notice above the sign-in box | 1.12 |
| `OPCARE_MAX_BODY_MB` | 32 | larger request bodies are refused with 413 before they are read | 7.1 |
| `OPCARE_LOGIN_IP_FAILURES` | 20 | failed sign-ins from one address in 5 min before it is blocked for 5 min | 1.11, 7.1 |
| Per-user lock-out | 5 wrong passwords → 5 min | audited as `account_locked` | 1.11 |
| Password policy | ≥ 10 characters, letters and a digit, not the user name; must change after an admin sets it | | 1.7 |
| Security headers | always | CSP `script-src 'self'` (no inline, no eval), `frame-ancestors 'none'`, nosniff, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, COOP/CORP, `Cache-Control: no-store` on the API, no server version | 2.4, 3.1, 7.7 |
| Tokens in URLs | never | API accepts tokens only in the `Authorization` header; the live stream uses one-use 30-second tickets (`POST /api/live/ticket`); scripts may still use `/api/live?token=` | 3.8, 4.1 |
| End a user's sessions | `DELETE /api/users/{name}/sessions` (admin) | also on password change/reset and when an account is disabled; open live streams close within 30 s | 2.6 |
| Control | nobody, admins included | named grants, reason, interlocks, four-eyes on critical points (step 5.2) | 2.1 |
| `OPCARE_RATE_PER_MIN` / `OPCARE_RATE_BURST` | 3000 / 600 | requests to the API per client (its token, else its address) before 429 with Retry-After; 0 turns it off | 7.1 |
| Audit retention (`PUT /api/platform-health {retention_days}`) | 730 days (90 at least) | older audit records deleted daily; the deletion is audited | 2.9 |
| `OPCARE_DISK_ALARM_PCT`, `OPCARE_DATA_DIR` | 15 %, the database folder | alarm platform.disk-low below this free space | 2.9 |
| Self-watch alarms | always | platform.audit-failed, security.account-locked, security.address-blocked | 2.10, 6.2 |
| Outgoing requests | http and https only | identity providers, SMS gateways, licence server, push services, model endpoint | 3.5 |

## Broker

| Setting | Default | SR |
|---|---|---|
| `allow_anonymous false`, password file from `setup.py` | on | 1.2 |
| ACL `deploy/mosquitto/acl`, deny by default: `platform` → `opcare/#`; every other account (edge agents, connectors, bridges) → write data/event/status/admin-res, read config/control/admin-req | on | 2.1, 5.2 |
| Port 1883 bound to 127.0.0.1; 8883 with TLS 1.2 for further edge nodes | on | 3.1, 5.2 |

## Containers

| Setting | Platform | Edge | Broker |
|---|---|---|---|
| Non-root user | 10002 | 10002 | mosquitto |
| `no-new-privileges` | yes | yes | yes |
| `cap_drop: [ALL]` | yes | yes | — (drops root itself) |
| Memory / CPU / processes limits | 4 GB / 2 / 512 (`PLATFORM_MEMORY`, `PLATFORM_CPUS`) | 2 GB / 2 / 512 (`EDGE_…`) | 512 MB / 1 / 512 (`BROKER_…`) |
| Published ports | 8443, 127.0.0.1:8080 | none (host network for listeners) | 8883, 127.0.0.1:1883 |

## Site checklist (before site acceptance)

- [ ] Firewall rules of the zones document in place, deny by default.
- [ ] Platform computer without an interface on the field network (multi-node, SL 2).
- [ ] Site CA installed in the browsers that use the platform, or a company certificate installed (`secrets/platform/https.pem/.key`).
- [ ] `LOGIN_BANNER` wording approved by the site.
- [ ] Named accounts for every person; no shared accounts; static API tokens only for machines.
- [ ] NTP on every computer; host and broker logs forwarded to the site's syslog/SIEM.
- [ ] Full-disk encryption and endpoint protection on the platform and edge computers.
- [ ] UPS for the platform, edge and network equipment.
- [ ] Backup scheduled and a restore tested (docs/INSTALL.md section 7).
- [ ] `python security/pentest/run.py ...` against the site: no failures.
