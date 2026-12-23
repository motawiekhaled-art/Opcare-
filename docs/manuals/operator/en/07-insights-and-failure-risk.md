# Insights and failure risk

The platform watches the data for what people easily miss. These features need the analytics and predictive add-ons of
your licence.

## Insights

An **insight** is something unusual the models found, for example:

- **A leak:** water leaving the network that no villa meter accounts for, often at night.
- **A pattern change:** a meter that suddenly reads very differently from its usual week.
- **A forecast:** a tank that will run low tomorrow at the current use.

Each insight says what was seen, where, since when, and why the model thinks so. Please judge it:
- **Confirm** when it was real.
- **Dismiss** when it was not, with a reason: the model then becomes less sensitive for that signal.

Your answers are also how the platform measures its own precision ("confirmed share").

## Failure risk

**Failure risk** gives each piece of equipment a **health index** (0–100) and its risk of failing in the next 30
days. The health index comes from condition indicators: a value against what it should be at that load and
temperature, vibration against its limits, and how often a fault signal comes on. The risk also weighs how often
equipment of that type has failed before. Each rating says in words why.

| Risk | Meaning |
|---|---|
| Low | below 20 % |
| Medium | 20 % or more: plan a look |
| High | 50 % or more: a work order **request** is opened for the planner to approve or cancel |

Equipment with an open breakdown work order is under repair and not rated.

The model is a guide, not a verdict. A technician's look decides.
