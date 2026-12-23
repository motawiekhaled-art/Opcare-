# Threat model — Opcare Data Acquisition Platform

Method: STRIDE per zone and conduit of [zones-and-conduits.md](zones-and-conduits.md). Each threat names the
mitigation in the product and the test that proves it; the site's own measures are in the hardening guide. Reviewed
with every release and whenever a conduit, zone, external interface or privilege changes (IEC 62443-4-1 SR-2).

## Assets worth protecting

| Asset | Why |
|---|---|
| Field devices and the process | wrong writes can harm people, equipment and supply |
| Values and history | decisions, bills and reports depend on them |
| Configuration and device secrets | they give access to the field |
| Accounts, sessions and tokens | they give access to the platform |
| Customers' data | each customer must see only their own sites |
| The licence and its signing key | Opcare's revenue |

## Threats

| # | Where | STRIDE | Threat | Mitigation in the product | Test |
|---|---|---|---|---|---|
| T1 | C1 field read | Tampering | A connector sends a write to a device | write services absent from read-only images; request guard; image manifest | `readonly_manifest.py`, conformance kit, `test_readonly_images.py` |
| T2 | C1w control | Elevation | Someone commands equipment they should not | control grants separate from roles; reason; interlocks; four-eyes for critical points; record | PT-12, `platform/tests/test_commands.py` |
| T3 | C1w control | Tampering | A command acts on stale or bad data | value interlocks refuse missing, bad or old values; checked again before sending | `test_commands.py` |
| T4 | C3 edge → broker | Spoofing | A gateway publishes data for another site | per-gateway account; ACL limits it to its own site's topics | `tools/deploy/check_broker_acl.py`, PT-30…PT-34 |
| T5 | C3 | Information disclosure | Values read on the network between gateway and broker | MQTT over TLS 1.2+; gateway checks the broker certificate | install check, `verify_install.py` |
| T6 | C5 people | Spoofing | Password guessing | lock-out after 5 failures; address throttling; password policy | PT-05, PT-05b, `test_users.py` |
| T7 | C5 | Spoofing | Stolen session token reused | tokens only in the header; idle and absolute session limits; sessions end on password change or disable | PT-03, PT-04, `test_users.py` |
| T8 | C5 | Information disclosure | A customer's person sees another customer's data | deny-by-default tenancy on every handler; scope filters | `test_tenancy.py`, `multisite_scale` |
| T9 | C5 | Tampering | Script injection in the web pages | strict CSP without inline scripts; output escaping | PT-07, PT-09, browser tests |
| T10 | C5 | Denial of service | Oversized requests exhaust the server | body limit (413 before reading); throttling of sign-ins | PT-10, PT-05b |
| T11 | C6 notifications | Spoofing | Fake inbound SMS/WhatsApp replies acknowledge alarms | inbound webhooks need the provider's signature | PT-01b |
| T12 | Z3 | Information disclosure | Device secrets read through the API | secrets stored apart, never returned, referenced by name | `test_platform.py` secrets tests |
| T13 | Z3 | Repudiation | A person denies a change or command | audit log of every change, sign-in and command with user, time and address | `test_users.py`, `test_commands.py` |
| T14 | Assistant | Elevation | The language model is talked into changing something | the assistant has read-only tools only; numbers checked against tool results; tenancy applies | `test_assistant.py` |
| T15 | Licence | Tampering | A forged or edited licence | Ed25519 signature checked against keys in the product; development key limited to 90 days | `test_licensing.py` |
| T16 | Supply chain | Tampering | A dependency with a known vulnerability or forbidden licence | SBOM, pip-audit with assessed allow-list, licence policy in CI | `supply-chain` CI job |
| T17 | Site acceptance | Repudiation | A signed SAT file altered afterwards | certified PDF; upload checks every signature and change | `test_sat.py` |
| T18 | Partners | Information disclosure | A partner sees customers that are not theirs | partner organisations own their tenants; every partner route is scoped | `test_partners.py` |

## Accepted risks and open actions

- Field protocols without security (Modbus, BACnet/IP, IEC 104 without TLS) on C1: mitigated by zones and the edge
  being the only client; the site owns the firewall.
- Container images are not signed yet (SR 3.4); databases are not encrypted at rest (SR 4.1). Both are actions in the
  IEC 62443-3-3 register.
