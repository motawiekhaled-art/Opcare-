# Security

The platform is built to IEC 62443-4-1 (secure development) and to the component requirements of IEC 62443-4-2.
The full settings are in `docs/security/hardening.md`; this chapter gives what an administrator must know.

## Defaults that are already on

- HTTPS only, TLS 1.2 or newer, on port 8443. Plain HTTP only on the computer itself.
- Sign-out after 60 minutes idle, and 12 hours after sign-in at the latest.
- Passwords of at least 10 characters with letters and a digit; 5 wrong passwords lock the account for 5 minutes;
  20 failures from one address block it for 5 minutes.
- Strict security headers; no tokens in addresses.
- The broker refuses anonymous clients, and each account may publish only its own topics.
- Containers run as non-root, with no extra privileges.
- Connectors **cannot** write to devices. Control is separate, granted point by point, never part of a role.

## What the site must do

- Put the platform, the edge gateways and the field devices in separate network zones, with firewall rules that
  deny by default (see the zones document of the project).
- Replace the site's self-made HTTPS certificate by one from the customer's certificate authority, or distribute
  the site CA to the browsers.
- Set the login banner (`LOGIN_BANNER`) if the customer's policy needs a system-use notice.
- Give every person their own account, with the smallest role that does the job.
- Review the **audit log** and the people list every month; disable accounts of people who left.
- Keep the installation upgraded: security fixes come with the releases.
- Tick the site checklist of the hardening guide before acceptance.

## Reporting a vulnerability

Follow `SECURITY.md` in the release: it says where to report, what to include, and how Opcare handles the report.
