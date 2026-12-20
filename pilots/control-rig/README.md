# Control rig: hardware-in-the-loop test and FAT of the command service (roadmap step 5.2)

There is no physical rig yet. This is the software rig: the real protocol stacks of four devices, with plant logic
behind them, running in one process with the edge agent and the platform.

| Device | Protocol | What can be operated | Plant logic |
|---|---|---|---|
| Feeder F1 RTU | IEC 104 | CB-1 breaker, by select-before-operate | Feeder current follows the breaker. ES-1 earth switch and the SF6 pressure are set by the bench operator. |
| Pump station PLC | Modbus TCP | P-1 run, P-1 speed | The tank rises while P-1 runs. |
| Recloser R-1 | DNP3 | Trip / close, by SELECT + OPERATE | A LOCAL switch: in LOCAL it answers LOCAL. |
| Chiller CH-1 | OPC UA | Leaving-water set-point | The leaving temperature follows the set-point. |

The rig keeps a list of unsafe operations:
- closing onto a closed earth switch;
- running the pump dry;
- operating the recloser in LOCAL.

The FAT requires that list to stay empty.

| File | What it is |
|---|---|
| `rig.py` | The devices and the plant logic (a 100 ms scan). |
| `rig_pilot.py` | The rig, the edge agent with the control connectors, and the platform set up as a site would be: sources, assets, an SF6 alarm, control documents with critical points and interlocks, and grants. op.sara may command, eng.mona may approve; khaled, an administrator, may do neither. |
| `fat.py` | The 15 FAT steps, carried out through the HTTP API as the people would, and the FAT record (`out/fat-record.md`, `.json`) with a SHA-256 of the steps and signature lines. |
| `run.py` | Runs the FAT and prints each step: `python pilots/control-rig/run.py` |
| `tests/test_fat.py` | RIG.1: every step passes and the record's digest checks out. |

## FAT steps

| Step | What it checks |
|---|---|
| FAT-01 | Only people with a grant can operate (administrators too need one) |
| FAT-02 | A routine set-point on Modbus executes at once and reads back |
| FAT-03 / 04 | Value interlock: no pump start below 10 % tank, a start above it |
| FAT-05 | Critical breaker: four eyes. The RTU sees select, then execute. |
| FAT-06 | Earth-switch interlock |
| FAT-07 | Interlocks are checked again at approval |
| FAT-08 | A lock-out work order on the feeder blocks the breaker under it |
| FAT-09 | An active alarm (CB-1 SF6 low) blocks |
| FAT-10 | Stale or bad data refuses (link to the RTU lost) |
| FAT-11 | DNP3 recloser: trip by SELECT + OPERATE; in LOCAL the device's refusal is reported |
| FAT-12 | OPC UA chiller set-point, and its limits |
| FAT-13 | An unapproved command expires after 10 minutes |
| FAT-14 | The record and the audit log are complete |
| FAT-15 | Nothing unsafe happened, and the devices received nothing beyond reads and spec 12a's control requests |

When a physical rig exists, the same `fat.py` steps apply. Point `rig_pilot.sources()` at the real devices and replace
the bench operator's actions (`rig.earth_switch()` and the rest) with the people at the rig.
