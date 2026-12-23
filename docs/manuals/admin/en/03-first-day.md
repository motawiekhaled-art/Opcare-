# The first day

| When | What |
|---|---|
| 09:00 | install (chapter 2): 10–30 minutes |
| 09:30 | sign in, change the admin password, install the licence (chapter 9), add the people who will help |
| 10:00 | the first source for each protocol, from the questionnaire's inventory; **Test connection**; values arriving |
| 11:00 | edge gateways, with their sources |
| 13:00 | the rest of the sources; assets; alarm rules; the HTTPS certificate trusted in browsers |
| 16:00 | install check, backups set up, handover to the customer's administrator |

## Checklist before handover

- [ ] The `admin` password changed, and each person has their own account. Nobody shares an account.
- [ ] The licence installed (or the evaluation running, with its end date noted).
- [ ] Every source **connected**, values **good**.
- [ ] Alarm rules for the critical equipment, and an on-call rota and an escalation policy for critical alarms.
- [ ] A backup taken and restored once on another computer (chapter 10).
- [ ] The site checklist of the hardening guide ticked (chapter 11).
- [ ] The customer's administrator has this manual, and the operators have theirs.

## The site acceptance test

For a project, the first days end with the site acceptance test (SAT) under **Acceptance**. The platform builds the
test from the configuration, takes its own readings while you read the devices' displays, judges the link-loss and
power-cut tests from its records, and issues a certified PDF that Opcare and the customer sign digitally. See the
integrator manual, *Commissioning a site*.
