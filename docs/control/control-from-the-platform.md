# Control from the platform (roadmap step 5.1)

The normative rules are in the connector spec, section 12a (`docs/connector-spec/CONNECTOR_SPEC.md`). This page
explains how control is put together and how a site uses it.

## Two images per controllable protocol

| | Read-only image | Control image |
|---|---|---|
| Built from | `connectors/{type}/Dockerfile` | `connectors/{type}/Dockerfile.control` |
| Image | `opcare/connector-{type}` | `opcare/connector-{type}-control` |
| Contains | the SDK and `{type}_connector` | the same, plus `opcare_control`, `{type}_control` and `schemas-control` |
| Can write | no: there is no code for it, and the guard blocks every write request | only the points its control document lists |

Control images exist for Modbus, OPC UA, IEC 104 and DNP3.

The read-only images are unchanged by this step, file for file:
- `docs/connector-spec/readonly-images.json` holds each one's Dockerfile and every file it copies, with their SHA-256,
  as recorded from main before this step;
- CI runs `docs/connector-spec/tools/readonly_manifest.py` and fails on any difference;
- CI also checks that no read-only image can import the control packages.

## The control document

An administrator saves it on the platform with `PUT /api/sources/{id}/control`:

```json
{"enabled": true, "select_timeout_ms": 10000,
 "points": [{"tag_id": "ss-cairo.t1.cb", "mode": "sbo", "command": {"ioa": 2501, "type": "C_DC_NA_1"}},
            {"tag_id": "ss-cairo.t1.load", "min": 0, "max": 100},
            {"tag_id": "plant.pump1.trips", "call": {"object_node": "ns=1;s=Pump1", "method_node": "ns=1;s=Pump1.ResetTrips"}}]}
```

The platform publishes it, retained, on `opcare/v1/{site}/control/{source}`. Two things then happen:
- The edge agent runs the source's control image while the document is enabled. Disabling it, or deleting the
  source, takes the source back to the read-only image.
- The control connector refuses any write the document does not allow: a point not listed, a value outside `min` /
  `max`, a value not in `values`.

## Writing

Until the command service (step 5.2) exists, **administrators only**:

```
POST /api/sources/{id}/write   {"tag_id": "ss-cairo.t1.cb", "value": false, "reason": "Open CB for line maintenance, permit 114"}
```

1. **The platform checks first:** the person is an administrator; a reason is given; control is enabled; the point is
   listed.
2. **It sends the command:** admin op `write`, with a new command id and an expiry one minute ahead.
3. **The connector checks again:** schema, expiry, a command id seen before, limits.
4. **The device:**
   - The connector sends the command: direct, or select then execute.
   - It reads the point back.
   - The answer carries `readback` and the `steps` sent, for example
     `["C_DC_NA_1:SELECT (activation confirmation)", "C_DC_NA_1:EXECUTE (...)", "C_RD_NA_1"]`.
5. **The record:**
   - The connector publishes event `control.executed`, `control.refused` or `control.failed`.
   - The platform's audit log has a `control.write` line: who, the point, the value, the reason, the result and the
     command id.

HTTP answers:
- **200:** executed.
- **400:** no reason.
- **403:** not an administrator.
- **409:** refused before anything was sent: control disabled, not writable, out of limits, wrong type.
- **502:** the device refused the command or did not answer.

## Per protocol

| Protocol | Commands | Select-before-operate | Notes |
|---|---|---|---|
| Modbus | FC5 / FC15 coils, FC6 / FC16 holding registers | no (refused) | Input tables, and bits inside registers, are refused. The value goes back through gain, offset and word order. |
| OPC UA | Write (Value attribute), Call (method) | no | Writes with the variable's own type, read first. A method's arguments are a list. |
| IEC 104 | C_SC, C_DC, C_SE_NA / NB / NC | yes: select, confirmation, execute | `command` {ioa, type, qu} when the command IOA differs from the point's. |
| DNP3 | CROB g12v1 (latch, pulse, trip / close), analog output g41v1 / 2 / 3 | yes: SELECT and OPERATE back to back | Any status other than SUCCESS (LOCAL, NO_SELECT …) fails the command. |

## Tests

- **Conformance.** Each control connector has a test against its simulator, with writes accepted:
  `connectors/{type}/tests/test_{type}_control.py`. The tests check that:
  - each command reaches the device and is read back;
  - refusals send nothing;
  - the device's own refusals (LOCAL, NO_SELECT, Bad_NotWritable, a negative confirmation) are reported;
  - the simulator records nothing outside the read allow-list and the control requests.
- **The platform, end to end:** `platform/tests/test_control.py`.
- **Read-only images unchanged:** `connectors/sdk-control/tests/test_readonly_images.py` and the CI image job.

## The edge agent

The production edge agent starts the control image for a source whose control document is enabled, and the
read-only image otherwise.

The all-in-one edge image (`edge/Dockerfile`) copies only the read-only connector packages, so it can never write. A
site that needs control runs the control images.
