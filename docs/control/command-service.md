# The command service (roadmap step 5.2)

Code: `platform/daq_platform/commands.py`. Screen: the **Control** tab. Test bench: `pilots/control-rig` (FAT).

## Who may operate: control grants

Nobody may command or approve until an administrator grants it, administrators included (Control › Control grants,
`PUT /api/control-grants/{user}`):

```json
{"command": true, "approve": false, "scope": {"sites": [], "sources": ["rig-plc"], "assets": ["rig-f1"]}, "note": "Shift operator"}
```

- **Scope:**
  - a site covers all its sources;
  - a source covers all its writable points;
  - an asset covers the points whose control entry names that asset, or anything under it.
- **Any role can be granted control**, including viewers. What a person may operate comes from their grant, not their
  role.
- **Four eyes:** nobody approves their own command.

## What each point needs

These are kept with the source's control document (`PUT /api/sources/{id}/control`, spec 12a) and never published to
the connector:

| Field | Meaning |
|---|---|
| `asset_id` | The equipment: for grants, for the alarm interlock, and for lock-out |
| `critical` | true: a second person with an approve grant must approve, within 10 minutes |
| `interlocks` | Conditions checked when the command is asked for, and again just before it is sent |

## Interlocks

| Kind | Example | Refused when |
|---|---|---|
| `value` | `{"kind": "value", "tag_id": "rig.f1.es1", "op": "==", "value": false, "max_age_s": 8, "text": "Earth switch ES-1 open"}` | The condition is false, or the value is missing, not Good, or older than `max_age_s` (default 300 s) |
| `alarm` | `{"kind": "alarm"}` · `{"kind": "alarm", "asset_id": "f1", "min_priority": "high"}` · `{"kind": "alarm", "rule_id": "cb1-sf6-low"}` | A matching alarm is active on the equipment (or on the given asset or anything under it) |
| `work_order` | always, for a point with an asset | An open work order marked **lock-out** is on the equipment or on anything above it (a lock-out on a feeder covers its breakers) |

A work order is a lock-out when it is opened with `"lockout": true`.

## A command's life

```
POST /api/commands {source_id, tag_id, value, reason}
  └ no grant ─────────────────────────────→ 403 (audit: command.denied)
  └ not writable / interlock fails ───────→ 409, kept as refused, with the interlocks as found
  └ routine point ─→ sent ─→ executed (200, with read-back) | failed (502: the device refused or did not answer)
  └ critical point ─→ pending_approval (202)
        approve (another person with an approve grant; interlocks checked again) ─→ sent ─→ executed | failed | refused
        reject (with a reason) │ cancel (by whoever asked) │ 10 minutes pass ─→ expired
```

- Every command is kept, the refused ones included. A record holds:
  - who asked, the reason and the value;
  - the interlocks as found when it was asked for, and again at approval;
  - who approved or rejected, and their note;
  - the result, with the read-back and the protocol steps.

  The records are at `GET /api/commands` and `GET /api/commands/{id}`.
- The audit log has every step: `command.requested`, `.denied`, `.refused`, `.approved`, `.rejected`, `.cancelled`,
  `.expired`, `.executed` and `.failed`, plus `control.grant` and `control.document`.

## API

| Call | Who |
|---|---|
| `GET /api/commands/points` | Anyone signed in: the writable points, their live value, and what the caller may do |
| `POST /api/commands` | A person with a command grant |
| `GET /api/commands[?state=pending]` · `GET /api/commands/{id}` | Anyone signed in |
| `POST /api/commands/{id}/approve` · `/reject` | A person with an approve grant (not the requester); reject needs a note |
| `POST /api/commands/{id}/cancel` | The requester, while it waits |
| `GET` · `PUT` · `DELETE /api/control-grants[/{user}]` | Administrators |

## HIL and FAT

There is no physical rig yet, so `pilots/control-rig` is the software rig:
- an IEC 104 RTU with a breaker and earth switch;
- a Modbus PLC with a pump and tank;
- a DNP3 recloser with a LOCAL switch;
- an OPC UA chiller.

Their real protocol stacks run, with plant logic behind them, against the edge agent and the platform.

The FAT has 15 steps (`fat.py`). They run through the API as the operator, the approver and the administrator would.
The FAT record (`out/fat-record.md` and `.json`) carries a SHA-256 of the results and signature lines for the tester
and the client's witness. All 15 steps pass (`pilots/control-rig/tests/test_fat.py`).
