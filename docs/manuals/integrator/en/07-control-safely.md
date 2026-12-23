# Control, safely

Some sites need the platform to operate equipment: open a breaker, start a pump, change a set-point. Opcare keeps this
apart from data acquisition on purpose.

## Two images

| | Read-only image | Control image |
|---|---|---|
| Built from | `connectors/<type>/Dockerfile` | `connectors/<type>/Dockerfile.control` |
| Can write | no: there is no code for it | only the points its control document lists |
| Exists for | every protocol | Modbus, OPC UA, IEC 104, DNP3 |

The edge agent runs the control image for a source only while its **control document** is enabled; otherwise the
read-only image.

## The control document

Saved by an administrator for the source (`PUT /api/sources/{id}/control`): the writable points, each with its mode
(direct, or select-before-operate), limits (`min`, `max`) or allowed `values`, the asset, whether it is **critical**,
and its **interlocks**. A point not listed cannot be written.

## Who may operate

Nobody, administrators included, until an administrator gives a **control grant** (Control → Control grants): to
command, to approve, or both, on sites, sources or assets. Grants are separate from roles. Nobody approves their own
command.

## Interlocks

| Kind | Refused when |
|---|---|
| value | a condition is false, or its value is missing, not good, or too old (for example "earth switch open") |
| alarm | a matching alarm is active on the equipment |
| work order | an open work order marked **lock-out** is on the equipment or above it |

They are checked when the command is asked for, and again just before it is sent.

## A command

1. The operator asks, with a **reason**.
2. A **critical** point waits for a second person with an approve grant, within 10 minutes.
3. The platform sends it; the control connector checks again (schema, expiry, limits, a repeated command id).
4. The device executes; the connector reads the point back.
5. Everything is kept: who asked, why, the interlocks as found, who approved, the result and the read-back.

> Warning: test every control point with the plant's operator present, on site, before handover. The site
> acceptance test lists each point under D.3.
