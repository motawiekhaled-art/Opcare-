# Commissioning a site

## 1. Survey

Send the client the **data acquisition questionnaire**. From the answers, write the **data acquisition report**: the
inventory of sources, the interface and protocol of each, the architecture, the network zones and the open items.
The client approves it before anything is installed.

## 2. Prepare

- The server or VM, sized for the tag count (administrator manual, *Installation*).
- The network zones and firewall rules: people → platform 8443; gateways → broker 8883; edge agent → devices on
  their protocol ports. Deny by default.
- For each device: its address, port, register or point map, credentials. Ask for the vendor's point list; do not
  guess addresses.
- Tag names agreed with the client: `site.area.equipment.value`.

## 3. Install and connect

1. Install (administrator manual, chapter 2).
2. One source per protocol first. **Test connection**, then **Browse** or add tags. Compare a few values with the
   device's own display before adding the rest.
3. Use templates for repeated equipment: one pump template, applied to every pump.
4. Alarm rules on the template roles, on-call rotas and escalation.
5. Screens, reports, people.

## 4. Check before acceptance

- Every source connected, every value good.
- Scaling and units checked against the devices' displays.
- A link cut between a gateway and the server: values are kept and arrive in order afterwards.
- A power cut: everything comes back by itself.
- The hardening checklist ticked; a pen test run.

## 5. Site acceptance test

Under **Acceptance**, create the SAT once every source runs. The platform builds the tests from the configuration:

| Part | What is tested |
|---|---|
| A | points: the device's reading against the platform's, at the same moment |
| B | alarms, notifications, reports, screens |
| C | resilience: link loss, power cut |
| D | security (pen test, hardening) and control, where used |

Send the protocol PDF to the client before the visit. On site, type the readings; the platform takes its own values,
judges the resilience tests from its records, and keeps a punch list (A blocks acceptance, B to fix by a date,
C observation). **Issue for signature** produces a certified PDF that Opcare and the client sign digitally (PAdES);
the platform checks the signed file when it is uploaded. The site is accepted when every test passed or has a B or C
punch item, and no A item is open.

Details: `docs/sat/site-acceptance-test.md`.
