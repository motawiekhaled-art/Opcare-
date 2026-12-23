# Secure development lifecycle — Opcare Data Acquisition Platform

This is Opcare Smart Services' secure product development process for the Opcare Data Acquisition Platform, written
to meet IEC 62443-4-1. The requirement-by-requirement register is `security/iec62443/sdl-4-1-register.json`, and the
report made from it is [iec62443-4-1-sdl.md](iec62443-4-1-sdl.md). Where this document and the register disagree,
correct both in the same pull request.

> Note: requirement identifiers (SM-1 … SG-7) follow IEC 62443-4-1:2018. The register summarises each requirement in
> Opcare's own words; the auditor works from the purchased standard.

## 1. Scope and roles (SM-1 … SM-5)

| Item | Value |
|---|---|
| Product | Opcare Data Acquisition Platform: central platform, edge agent, connector images, control images, field app, deployment kits |
| Not in scope | the customer's network, hosts and field devices (see the hardening guide); third-party services the customer connects (mail, SMS, identity providers) |
| Product security officer | Khaled (CEO), until a dedicated security lead is appointed |
| Developers | everyone who opens a pull request to this repository, including AI coding assistants working under a named human reviewer |
| Reviewer | Khaled reviews and merges every pull request; nothing is pushed to `main` directly |

The process applies to every change: new features, fixes, dependencies, documentation that customers act on, and the
deployment kits. Each roadmap step states its security requirements and tests before it is built.

Developers learn the process from this document, `CLAUDE.md`, the connector specification and the hardening guide.
Security training of each developer is recorded in the training register of the partner programme (the same courses
and exam that partners take, with the developer track).

## 2. Security requirements (SR-1 … SR-5)

- **Product security context:** the zones and conduits ([zones-and-conduits.md](zones-and-conduits.md)) and the
  target security level SL 2 of zones Z2 and Z3. The customer's own measures are listed there and in the hardening
  guide.
- **Threat model:** [threat-model.md](threat-model.md), reviewed whenever a conduit, a zone, an external interface or a
  privilege changes, and at least once per release.
- **Security requirements:** IEC 62443-3-3 SL 2 (`security/iec62443/sl2-register.json`) and IEC 62443-4-2 SL-C 2
  (`security/iec62443/cr-4-2-register.json`), plus the normative rules of the connector specification (read-only images,
  section 12; control images, section 12a).
- **Review:** a change that adds an interface, a role, a request type to devices or a dependency states its security
  impact in the pull request (template: `.github/pull_request_template.md`). A new kind of request to field devices
  needs a change of the connector specification first.

## 3. Secure design (SD-1 … SD-4)

Principles every design follows:

1. **Read-only by construction.** Data acquisition cannot write to devices: write services are absent from the
   read-only images, a guard checks every request against the protocol's allow-list, and a file manifest proves the
   images unchanged. Control lives in separate images with grants, reasons, interlocks and four-eyes approval.
2. **Deny by default.** Customers' people see nothing unless a handler opts in (`tenant=True`); broker accounts may
   publish only their own topics; firewall rules are allow-lists.
3. **Least privilege.** Roles on asset subtrees; control never part of a role; containers non-root without
   capabilities.
4. **Defence in depth.** Zones and conduits; TLS on every network conduit the platform owns; the platform keeps its own
   audit even when the site has none.
5. **Fail safe.** A bad or missing value is published as bad quality, never frozen; the licence never stops data
   collection, alarms or control; a stale interlock value refuses the command.
6. **Secrets apart.** Device secrets are stored apart from configuration, never returned by the API, and referenced by
   name.

Design review happens in the pull request: the description says which principles the change touches, and the
reviewer checks it against the threat model.

## 4. Secure implementation (SI-1, SI-2)

- **Coding rules:** Python with parameterised SQL only (`?` placeholders through the store); JSON schemas at every
  boundary (connector configuration, messages, API bodies); no `eval`, no shell with user input; strict CSP (no inline
  scripts) in the web pages; tokens only in the `Authorization` header; secrets never logged.
- **Dependencies:** only libraries whose licence is allowed (no AGPL, SSPL, BSL or non-commercial; GPL code only in a
  separate repository talking over MQTT). Every image's dependencies are in the SBOM, checked in CI.
- **Implementation review:** every pull request is reviewed by Khaled before merge, with the CI results in front of
  him. The pull request template's security checklist is part of the review.

## 5. Verification and validation (SVV-1 … SVV-5)

| Test | Where | When |
|---|---|---|
| Security requirements tests (authentication, roles, tenancy, sessions, headers, control, read-only guard) | `platform/tests`, `connectors/*/tests` | every change (CI) |
| Read-only images unchanged | `docs/connector-spec/tools/readonly_manifest.py`, `test_readonly_images.py` | every change (CI) |
| Automated penetration test (PT-xx) | `security/pentest` | every change (CI), and on site at acceptance (SAT D.01) |
| Known vulnerabilities in dependencies | `tools/security/audit.py` (pip-audit) | every change (CI) |
| Licence policy and SBOM | `tools/security/sbom.py --resolve` | every change (CI) |
| Threat mitigation tests | the tests named for each threat in the threat model | every change (CI) |
| Independent penetration test | an outside firm | before the first certification audit, then yearly |

The automated tests are written by the developers; independence (SVV-5) comes from the outside penetration test and
the certification body's assessment.

## 6. Security-related issues (DM-1 … DM-6)

1. **Receiving:** reports from customers, partners, researchers and the automated checks, through the channel in
   [SECURITY.md](../../SECURITY.md). Dependency advisories arrive through the CI audit.
2. **Recording:** each issue gets a private record (a private GitHub security advisory in this repository) with the
   date received.
3. **Assessing:** severity with CVSS 3.1, in the context of the zones (is the component reachable from Z5? does it
   need an account?). A dependency vulnerability judged not exploitable goes into `security/audit-allowlist.json` with
   the reason and a review date; CI fails when the date passes.
4. **Addressing:** a fix, a mitigation in the hardening guide, or a documented decision not to fix, with the reason.
   Target times from the assessment: critical 14 days, high 30 days, medium 90 days, low with the next release.
5. **Disclosing:** customers and partners are told through a security advisory with the affected versions, the fix
   and any workaround. The reporter is credited if they wish.
6. **Reviewing the practice:** once a year, and after any critical issue, the product security officer reviews the
   records and this section.

## 7. Security updates (SUM-1 … SUM-5)

- Every security update is a normal release: it passes the full CI, including the fresh-install jobs of every target.
- The release notes say which issues it fixes, whether it must be installed, and any change the site must make.
- Updates of third-party components (Python packages, base images, Mosquitto, PostgreSQL) are listed the same way,
  from the SBOM difference between releases.
- Delivery: images and bundles from Opcare's registry or as offline media (`deploy/offline.py`); the checksums are
  published with the release. Signed images are an open action (IEC 62443-3-3 SR 3.4).
- Timely delivery follows the target times above.

## 8. Security guidelines for customers (SG-1 … SG-7)

| Guideline | Document |
|---|---|
| Defence in depth of the product and what the environment must add | [zones-and-conduits.md](zones-and-conduits.md) |
| Hardening | [hardening.md](hardening.md) |
| Secure disposal | [secure-disposal.md](secure-disposal.md) |
| Secure operation, account management | the administrator manual (`docs/manuals/admin`), chapters *People, customers and single sign-on* and *Security* |
| Installation | `docs/deploy/` |

These documents are reviewed with every release in the release checklist; a change of a security default changes the
hardening guide in the same pull request.

## 9. Process verification and improvement (SM-12, SM-13)

The registers and their reports are checked on every change (`security/iec62443/gap_report.py --check`,
`security/iec62443/cert_pack.py --check`): evidence that disappears fails the build. Once a year the product security
officer reviews this process against the year's issues and audits, and records the changes in this document's history.

## 10. Development environment and keys (SM-6 … SM-8)

- The source is in a private GitHub repository; `main` is changed only through reviewed pull requests.
- CI runs on GitHub-hosted runners from the repository's workflow files, which are reviewed like code.
- The licence signing key is generated by Khaled with `tools/licensing/opcare_licence.py keygen` and kept offline;
  only its public key is in the product. The development key in the repository is limited to 90-day licences marked
  "not for customer use".
- Signing keys for releases and certificates of partners are kept the same way: offline, named holder, never in the
  repository.
