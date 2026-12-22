# Multi-site and security: customers, roles on equipment, single sign-on (roadmap step 7.1)

One platform serves several customers. Each customer sees only its own sites. Its people hold roles on parts of its
asset tree. They sign in with a platform password or through their own identity provider. Opcare's staff keep the
configuration: sources, alarm rules, screens, reports and templates.

Code: `platform/daq_platform/tenancy.py` and `sso.py`; `api.py` (`auth(…, tenant=True)`); the **Admin** tab
(`web/admin.js`); the sign-in box (`web/app.js`). Tests: `platform/tests/test_tenancy.py`, `test_sso.py` and
`test_tenancy_gui.py`; `pilots/gated-community/tests/test_gc19_multisite.py`; `tools/scale/scale_test.py`; and
`tools/interop/sso_interop.py` (CI job `sso-interop`).

## Customers (tenants)

A customer has:
- a short code, used for sign-in and in links;
- a name in English and Arabic;
- **sites**: the site names its sources publish under (`opcare/v1/<site>/…`);
- **asset trees**: the root assets of its part of the asset model;
- optionally, its identity providers.

A site or an asset tree belongs to one customer at most. Saving a clash is refused.

**Who owns a tag.** A tag belongs to the site its source publishes it under (the `tags.site_id` column), not to the
first part of its id. Tag ids need not start with the site's name: the demo has `gate.barrier` in site `ps`. A tag
named like another customer's tags stays with the site it came from. The test covers both cases (`common.meter`
and `zqa.spoof`).

**Opcare's staff** are accounts with no customer, plus the API tokens of machines. They see every customer with their
platform role, as before.

## Roles on equipment

A customer's person holds roles on assets, for example `[{"asset": "zqa-ps", "role": "operator"}]`. `"*"` means the
whole customer.
- **A role covers everything under that asset.** An operator of the pump station operates its pumps.
- **The highest role that applies wins.** A person can be a viewer on the site and an engineer on one chiller.
- **A tag** is seen through the asset it is bound to. A tag bound to no asset needs a role on the whole customer, or on
  one of its asset trees.
- **An alarm** is seen through its tag, or through the asset it was raised on.
- **A work order** is seen through its asset. A customer's person must name the equipment when opening one.

What the roles mean for a customer's person:

| Role | May |
|---|---|
| viewer | see live values, history, alarms, assets, insights and failure risk of the equipment; ask the assistant |
| operator | as viewer, and acknowledge, shelve and comment on its alarms, write the shift logbook, open and work on work orders, give feedback on insights |
| engineer | as operator, and approve or cancel the predictive model's maintenance requests |
| admin | as engineer; with admin on the whole customer (`*`), also manage the customer's own people and their roles |

## Deny by default

Every API handler calls `auth(request, role)`. Customer accounts pass only where the handler was written to filter by
customer: `auth(request, role, tenant=True)`. Every other route answers **403 `TENANT_FORBIDDEN`** to them. So a new
route is closed to customers until someone writes its filter.

The routes that serve customers, filtered to the caller's customer and roles:
- me, sign-out and own password;
- tags, values, history and the history query;
- the live stream: values, alarms, and the status and events of the customer's sources;
- sources (read only) and events;
- assets (the tree, each asset's details and card, and its QR code);
- alarms: list, summary, history, acknowledge, shelve, comment and my alarms;
- work orders and their photos;
- maintenance due and history;
- the shift logbook and the handover draft;
- insights, forecasts and failure risk;
- energy usage of meters on the customer's equipment;
- the assistant, whose tools see only the customer's data, and the push subscription;
- people (for an admin of the whole customer).

The pentest's route reader (`security/pentest/pentest.py`) reads the `tenant=True` mark. The isolation sweep in
`test_tenancy.py` then calls every GET route as a person of customer B, with customer A's ids in the paths. The sweep
checks three things:
- **no leaks:** nothing of A comes back;
- **every route is accounted for:** each route either filters or refuses;
- **B's own data:** what B does see is B's.

GC.19 runs the same sweep on the compound.

**Caching.** The asset tree, the tag bindings and the list of tags named unlike their site are kept in memory.
- **A change made through the platform** marks them stale: assets, bindings, templates applied, imports and sources.
  They are read again before the next check.
- **Every 5 minutes** they are also read again in the background, as a safety net. Checks go on with what is loaded.
- **At 1 million tags** a cold read takes 2.1 s, for 500,000 bindings.

## People and their roles (Admin tab)

**Opcare's admin** gets two panels:
- **Customers**: add or edit a customer with its sites, its asset trees and its identity providers.
- **Users**, with a column for the customer and the roles on equipment. A new user is either Opcare staff (with a
  platform role) or a customer's person (with roles on equipment, picked from that customer's tree).

**A customer's admin** (admin on `*`) sees only the customer's people. They can add them, edit their roles, reset
their passwords and disable them. The customer and the role cannot be chosen beyond the admin's own customer. An admin
cannot remove their own admin role on the whole customer.

A customer's admin does not count as one of the platform's admins, so the last Opcare admin stays protected.

New roles apply from the person's next sign-in: changing them ends the person's sessions.

**What a customer's person sees.** They get the tabs that serve them: Live values, Alarms (active and history),
Insights, the Assistant, and Admin for a customer's admin. The header shows the customer's name, in Arabic when the
interface is in Arabic.

## Single sign-on

Each provider maps groups to roles: `mapping: [{group, asset, role}]`.
- A group matches by name, or by the CN of a DN (`CN=Pump-Operators,OU=Groups,…`).
- The person gets the highest role per asset that their groups give.
- **Someone in none of the mapped groups is refused**, and the refusal is audited.
- **The first sign-in creates the account** (`<customer>.<name>`), with no password on the platform.
- **Every sign-in brings the roles up to date with the groups.** Removing someone from a group in the directory
  removes the role at their next sign-in.
- **Secrets** (client secret, service-account password) never go back to the browser. Saving with an empty secret
  keeps the stored one.

**The sign-in page.** "Sign in with your organization" asks for the customer's code, then offers that customer's
providers. An unknown code shows nothing, so the list of customers is never shown.

**OpenID Connect**
- The authorization code flow with PKCE (S256), state and nonce. A state is good once, for 10 minutes.
- The ID token's signature is checked against the provider's published keys (JWKS, fetched again once for a new key
  id), together with its issuer, audience, expiry and nonce.
- Accepted algorithms: RS256/384/512, PS256, ES256/384 and EdDSA; `none` and HMAC are refused.
- The issuer must be `https://`, except on localhost.
- Groups come from the `groups` claim; the user name from `preferred_username`, then the e-mail, then `sub`.
- Libraries: PyJWT (MIT) and cryptography.

**SAML 2.0**
- SP-initiated: an HTTP-Redirect AuthnRequest, answered by an HTTP-POST response to `/api/sso/saml/acs`. The SP's
  metadata is at `/api/sso/saml/metadata`.
- The signature, on the response or on the assertion, is checked against the IdP certificate configured for the
  provider, with signxml (Apache-2.0).
- **Only the signed part is read afterwards.** An unsigned assertion slipped in beside the signed one is ignored (the
  signature-wrapping case in `test_sso.py`).
- Then these are checked: the destination; the issuer; the audience; the validity window, with 2 minutes of clock
  skew; and the subject confirmation's recipient, expiry and `InResponseTo`, which must be a request this platform
  sent. Each request id is used once, and the RelayState must match.
- XML is parsed without entities or network access.

**LDAP / Active Directory**
1. The platform binds with a service account and finds the person with the provider's filter, e.g.
   `(sAMAccountName={username})`. The name typed is escaped.
2. It binds as that person with the password they typed. An empty password is refused, so the bind is never anonymous.
3. It reads the groups from `memberOf`. For directories without `memberOf`, set `group_base` and the platform searches
   for the groups that list the person (`member`, `uniqueMember` or `memberUid`).

Notes:
- **Connections:** `ldaps://` or StartTLS is required, because passwords cross the network.
- **Failed sign-ins** share the sign-in throttle.
- **Library:** ldap3 (LGPL-3.0, used unmodified as a library).

**The one-use code.** The browser flows end at `/#sso=<code>`. The fragment is never sent to a server, and the page
swaps the code for a session at `POST /api/sso/redeem` within 60 seconds. Errors come back as `/#sso-error=…` and show
on the sign-in box.

**Audit.** Every sign-on, refusal, account made and change of roles is in the audit log, as are `tenant.save` and
`user.access`.

## API

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/tenants` · `PUT /api/tenants/{code}` · `DELETE /api/tenants/{code}` | Opcare admin | Customers, with the sites and asset roots to choose from; save (sites, roots, `sso` providers); delete (refused while it has people) |
| `PUT /api/users/{name}/access` | Opcare admin; a customer's admin for its people | `{tenant: code \| null, roles: [{asset, role}]}`; `null` makes the person Opcare staff (Opcare admin only) |
| `POST /api/users` | as above | With `tenant` and `roles`, a customer's person |
| `GET /api/sso/options?tenant=` | anyone | The providers of one customer (names only) |
| `GET /api/sso/start/{code}/{provider}` | anyone | Starts OIDC or SAML (302 to the provider) |
| `GET /api/sso/oidc/callback` · `POST /api/sso/saml/acs` | the provider | Ends the flow; 303 to `/#sso=<code>` |
| `POST /api/sso/ldap` | anyone | `{tenant, provider, username, password}` → a session |
| `POST /api/sso/redeem` | anyone | `{code}` → a session |
| `GET /api/sso/saml/metadata` | anyone | The platform's SAML SP metadata |

## Scale

`tools/scale/scale_test.py` runs the platform in-process with 50 sites × 20,000 tags = 1,000,000 tags. Each site is
one customer with three people. Half the tags are bound to 50,000 pieces of equipment.

It measures:
- ingest of every tag's value;
- the API a customer's people use, sampled over 10 customers × 2 people;
- isolation of every answer;
- the scope refresh;
- memory.

**Full run, on 2 CPUs and SQLite** (`docs/scale/scale-test-1m-tags.md`): **passed**.
- **Ingest:** 1,000,000 values in 42 s (23,700 values/s).
- **API p95:** at most 575 ms. That is the slowest call: every tag of a site, 20,000 rows, 3.7 MB. The asset tree is
  305 ms; values, history, alarms and asset details are 4 to 14 ms.
- **Isolation:** no leaks.
- **Scope refresh:** 2.1 s.
- **Memory:** 675 MB peak.

**What the first run found, and what changed.** The first full run failed:
- the asset tree took 1.3 s, because it read all 100,000 assets for every request;
- an asset's details took up to 4 s, for the same reason;
- one request waited 2.4 s on a scope refresh.

The tree is now read per customer with a recursive query. Details read only the asset, the way down to it and its
children. Refreshes happen when something changes, or in the background.

CI runs a reduced test (5 × 2,000) on SQLite and on PostgreSQL + TimescaleDB (job `multisite-scale`). Run the full one
on the target VM before a site goes live: `python tools/scale/scale_test.py --db postgresql://…`.

## Not done yet

- **Multi-factor sign-in** for platform passwords. Customers using SSO get their provider's MFA.
- **SAML:** encrypted assertions and single logout.
- **SCIM provisioning:** accounts are made at first sign-in, and disabled by hand or by a group change.
- **Configuration screens for customers:** screens, reports and rules per customer. Configuration stays with Opcare
  for now.
- **Interoperability tests:** the Keycloak and OpenLDAP flows run in CI (`sso-interop`). They have not been run
  against a customer's own ADFS or Entra ID yet.
