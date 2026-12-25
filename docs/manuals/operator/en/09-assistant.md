# The operations assistant

The **Assistant** answers questions about the site in plain language, in Arabic or English. For example:

- "Which alarms were active on the pump station last night?"
- "How much water did the compound use this week compared with last week?"
- "What is due for maintenance in the next 7 days?"
- "كم مرة توقفت المضخة 2 هذا الشهر؟"

## How it works

The assistant does not guess. It looks the answer up in the platform with read-only tools: live values, history,
alarms, work orders, maintenance and energy. Every number in its answer is checked against what the tools returned,
and an answer with a number that was not found is marked. It can never change anything: no commands, no settings.

The figures it used are shown under the answer. Open them when a decision depends on the answer.

## Limits

- It knows only what the platform knows. It knows nothing about the outside world.
- A customer's people get answers about their own sites only.
- It needs the assistant add-on of the licence, and a language model your administrator chose: Claude, or a model on
  your own servers. Under **Assistant → Settings** the administrator can also give a fallback model, used when the
  first cannot be reached (for example your own server when the internet is down).

Use the thumbs up or down under an answer. Your feedback is kept for the next improvements.
