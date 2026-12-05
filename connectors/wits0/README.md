# WITS level 0 connector (`wits0`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.33 (draft.14). Receives the WITS0 feed of a rig's electronic
drilling recorder or mud-logging unit — `&&` … `!!` blocks of four-digit item codes and values — in three modes:
`client` (connect to the EDR's TCP port), `listen` (the EDR connects; only from `allowed_senders`, spec 2 rule 4) and
`serial` (RS-232 or a transparent gateway).

- Points name the item code (`0108` bit depth, `0114` hookload…); browse lists the items heard with their record-1
  names and units. Absent values (`-999.25`, empty) publish nothing.
- Time stamps: reception time, or the block's own date and time items (0105 / 0106 in `time_zone`).
- A feed silent for `silence_s` is unreachable; a client reconnects.

**Opcare's own WITS code** (`wits0_connector/wits.py`); `pyserial` (BSD) only.

- **Read-only (spec 12 and 15.33):** receives only; the one thing it may send is the empty heartbeat block
  (`heartbeat_s`, spec 12 rule 7).

Tests: `python -m pytest connectors/wits0/tests -q` against the WITS feed of `tools/simulators/drilling_rig.py`.
