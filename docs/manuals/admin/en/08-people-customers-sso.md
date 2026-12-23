# People, customers and single sign-on

## People

**Admin → Add user**: user name, full name, e-mail, phone (for SMS and WhatsApp), language, and a first password that
the person must change. Then give roles.

| Role | Can |
|---|---|
| viewer | see |
| operator | as viewer, and acknowledge, shelve, logbook, work orders |
| engineer | as operator, and configuration, approval of maintenance requests |
| admin | everything, including people, licence and security |

A role can be given on the **whole installation** or on a **branch of the asset tree**, and is inherited below it.
For example: the security contractor is *operator* on *Compound → Gates*, and sees nothing else.

**Control** is never part of a role, not even admin. It is granted point by point under Control, with a reason
(see the integrator manual, *Control, safely*).

When someone leaves, **disable** the account: their sessions end at once, and their history (who acknowledged what)
stays.

## Customers

With the multisite add-on, one installation serves several **customers** (tenants), for example the owners'
association of each compound. Admin → Add customer, choose their sites, then add their people. A customer's
people see only their own sites: live values, alarms, reports, work orders, assistant answers. They never see
other customers, Opcare's licence, or the platform's configuration.

## Single sign-on

With the SSO add-on, a customer's people can sign in with their organization's account. Single sign-on is set up
per customer: **Admin → Customers → the customer → Single sign-on**, then add a provider.

| Method | Typical |
|---|---|
| OpenID Connect | Microsoft Entra ID, Google Workspace, Keycloak, Okta |
| SAML 2.0 | ADFS, most enterprise identity providers |
| LDAP / Active Directory | on-premise directories |

Give the provider's details (for OIDC the issuer, client id and secret; for SAML the IdP sign-in address and entity
id; for LDAP the server and search base) and the **group mapping**: which directory group gives which role on which
branch. People type the customer's **organization code** under *Sign in with your organization* on the sign-in
page. Their account is made at the first sign-in, and their roles follow their groups at every sign-in. Keep at least
one local admin account for when the directory cannot be reached.
