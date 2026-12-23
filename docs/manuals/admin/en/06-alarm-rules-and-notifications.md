# Alarm rules and notifications

The alarms follow ISA-18.2 / IEC 62682.

## Rules

An alarm rule watches **one tag**, or **one role of a template on every asset that uses it**: "centrifugal pump >
fault" covers every pump, "villa > water leak" every villa.

| Condition | Example |
|---|---|
| high, high-high | bearing temperature above 80 °C, above 90 °C |
| low, low-low | tank level below 20 %, below 10 % |
| equals, not equals | pump fault = true; gate state = "forced" |
| bad quality | the value's quality is bad: lost communication, a failed sensor |

Each rule has:
- a **priority**: critical, high, medium or low;
- a **message** that says what is wrong and what to do;
- for limits, a **deadband** the value must cross back before the alarm clears;
- an **on delay** (the condition must hold this long before the alarm goes active) and an **off delay** (it must be
  gone this long before the alarm clears), so a value hovering at a limit does not chatter.

For a condition on several values (pump running and no flow, the network loss above 15 %), make a **calculation**
(Sources → Calculations) and put the rule on the calculated tag.

## Good practice

- An alarm is something an operator must **act** on. Information belongs in reports.
- Critical means people, property or supply at risk now. Keep it rare.
- Each message says what is wrong and what to do: "Tank 1 low-low: check pumps 1–3 and the inlet valve".
- Put rules on template roles where you can: every pump then has the same alarms.
- Look at **Alarms → Figures** every month: alarms per 10 minutes, time in flood (more than 10 alarms in 10
  minutes), the most frequent alarms, chattering alarms (3 or more activations in a minute), standing alarms
  (active more than 24 hours) and shelved alarms. Fix the noisiest rules first.

## Notifications

**Alarms → Notify** decides who is told, how, and when. Engineers set up:

| Part | What it is |
|---|---|
| **People** | each person with their channels: field app push, e-mail, SMS, WhatsApp |
| **On-call rotas** | shifts and members in order: who is on call now |
| **Escalation policies** | which alarms (priority, branch of the asset tree) go to which rota, with **escalation steps**: for example the on-call technician at once, the supervisor if nobody acknowledges within 10 minutes, the facility manager after 30 |
| **Channels** | the mail server, the SMS gateway (Twilio or any HTTP gateway), WhatsApp, webhooks to other systems |

**On call now** and **Escalations in progress** show the current state. Every message is kept with its delay and
delivery status. Secrets (the mail password, the SMS key) are given by their secret name and never shown.
