"""Factory acceptance test (FAT) of the command service on the software rig (roadmap step 5.2).

Each step is carried out as people would carry it out: through the platform's HTTP API, with the operator's, the
approver's and the administrator's own logins. The rig's own state is then checked: the breaker, the pump, the tank,
the recloser and the chiller.

The result is a FAT record:
- fat-record.json;
- fat-record.md, with each step's procedure, expected result, observed result and verdict;
- a SHA-256 of the steps, so the record cannot be changed unnoticed after it is signed;
- the signature lines for the tester and the client's witness.

    python pilots/control-rig/run.py            # runs the FAT and writes the record to pilots/control-rig/out/
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
import time
from datetime import datetime, timezone

from rig_pilot import SITE, T, RigPilot

OUT = pathlib.Path(__file__).resolve().parent / "out"
STEPS = []


def step(fid: str, title: str, title_ar: str, procedure: str, expected: str):
    def deco(fn):
        STEPS.append({"id": fid, "title": title, "title_ar": title_ar, "procedure": procedure, "expected": expected, "fn": fn})
        return fn
    return deco


async def cmd(p: RigPilot, token: str, sid: str, tag: str, value, reason: str = "FAT procedure step"):
    return await p.call(token, "POST", "/api/commands", {"source_id": sid, "tag_id": tag, "value": value, "reason": reason})


def check(cond, what: str):
    if not cond:
        raise AssertionError(what)


@step("FAT-01", "Only granted people can operate", "التشغيل لأصحاب الصلاحية فقط",
      "As control-room (no grant), and as khaled (administrator, no grant), send a pump speed command.",
      "Both refused with NO_CONTROL_GRANT; the PLC receives no write.")
async def fat01(p):
    n = len(p.rig.plc.writes)
    for tok in ("t-view", "t-admin"):
        st, e = await cmd(p, tok, "rig-plc", T["speed"], 60)
        check(st == 403 and e["error"]["code"] == "NO_CONTROL_GRANT", f"{tok}: {st} {e}")
    check(len(p.rig.plc.writes) == n, "a write reached the PLC")
    return "control-room and khaled refused (403 NO_CONTROL_GRANT); PLC writes unchanged"


@step("FAT-02", "Routine set-point (Modbus)", "نقطة ضبط عادية (Modbus)",
      "As op.sara, set P-1 speed to 65 % with a reason.",
      "Executed at once without approval; the PLC register holds 650; read-back 65.")
async def fat02(p):
    st, r = await cmd(p, "t-op", "rig-plc", T["speed"], 65, "Reduce pressure for the night")
    check(st == 200 and r["state"] == "executed", f"{st} {r}")
    check(p.rig.plc.unit(1)["holding_register"][10] == 650 and r["readback"] == 65, f"register {p.rig.plc.unit(1)['holding_register'][10]}, read back {r.get('readback')}")
    return f"executed, register 650, read back {r['readback']}"


@step("FAT-03", "Value interlock: tank too low", "شرط حماية على قيمة: الخزان منخفض",
      "Set the tank to 6 % on the rig; as op.sara, start P-1.",
      "Refused with INTERLOCK naming 'Tank above 10 %' and the level found; the pump stays off.")
async def fat03(p):
    p.rig.tank(6)
    await p.until(lambda: (p.latest(T["level"]) or 99) < 10, "tank level 6 %")
    st, e = await cmd(p, "t-op", "rig-plc", T["pump"], True, "Start P-1")
    check(st == 409 and e["error"]["code"] == "INTERLOCK" and "Tank above 10 %" in e["error"]["message"], f"{st} {e}")
    check(not p.rig.pump_running, "the pump started")
    return f"refused: {e['error']['message']}"


@step("FAT-04", "Pump start with the interlock met", "تشغيل المضخة مع تحقق شرط الحماية",
      "Set the tank to 40 %; as op.sara, start P-1.",
      "Executed; the PLC coil is on and the tank level rises.")
async def fat04(p):
    p.rig.tank(40)
    await p.until(lambda: (p.latest(T["level"]) or 0) >= 40, "tank level 40 %")
    st, r = await cmd(p, "t-op", "rig-plc", T["pump"], True, "Fill the tank")
    check(st == 200 and p.rig.pump_running, f"{st} {r}")
    lv = p.rig.level
    await asyncio.sleep(1.0)
    check(p.rig.level > lv, "tank not rising")
    st, r = await cmd(p, "t-op", "rig-plc", T["pump"], False, "Tank filled")
    check(st == 200 and not p.rig.pump_running, f"stop: {st} {r}")
    return f"pump ran, tank {lv:.1f} -> {p.rig.level:.1f} %, then stopped"


@step("FAT-05", "Critical breaker close: four eyes, select-before-operate (IEC 104)", "غلق القاطع الحرج: شخصان واختيار قبل التشغيل (IEC 104)",
      "As op.sara, close CB-1. Try to approve it as op.sara, then approve as eng.mona.",
      "Waits for approval; op.sara cannot approve (FOUR_EYES); after eng.mona approves the RTU receives select then execute, CB-1 closes and the feeder current appears.")
async def fat05(p):
    st, c = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Energise F1 after commissioning tests")
    check(st == 202 and c["state"] == "pending_approval" and not p.rig.breaker_closed, f"{st} {c}")
    st, e = await p.call("t-op", "POST", f"/api/commands/{c['command_id']}/approve", {})
    check(st == 403 and e["error"]["code"] == "FOUR_EYES", f"self approval: {st} {e}")
    n = len(p.rig.rtu.commands)
    st, r = await p.call("t-eng", "POST", f"/api/commands/{c['command_id']}/approve", {"note": "Checked the permit"})
    check(st == 200 and r["state"] == "executed" and p.rig.breaker_closed, f"{st} {r}")
    seq = [(x["type"], x["select"]) for x in p.rig.rtu.commands[n:]]
    check(seq == [("C_DC_NA_1", True), ("C_DC_NA_1", False)], f"sequence {seq}")
    await p.until(lambda: (p.latest(T["amps"]) or 0) > 100, "feeder current")
    return f"approved by eng.mona; RTU saw select then execute; CB-1 closed; {p.latest(T['amps'])} A"


@step("FAT-06", "Earth switch interlock", "شرط حماية مفتاح التأريض",
      "Open CB-1 (approved), close ES-1 on the rig, then ask to close CB-1.",
      "The close is refused at once with 'Earth switch ES-1 open'; the RTU receives no command.")
async def fat06(p):
    st, c = await cmd(p, "t-op", "rig-rtu", T["cb"], False, "Open F1 for the earthing")
    st, r = await p.call("t-eng", "POST", f"/api/commands/{c['command_id']}/approve", {})
    check(st == 200 and not p.rig.breaker_closed, f"open: {st} {r}")
    p.rig.earth_switch(True)
    await p.until(lambda: p.latest(T["es"]) is True, "ES-1 closed")
    n = len(p.rig.rtu.commands)
    st, e = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Try to close onto the earth")
    check(st == 409 and "Earth switch ES-1 open" in e["error"]["message"] and len(p.rig.rtu.commands) == n, f"{st} {e}")
    return f"refused: {e['error']['message']}; nothing sent to the RTU"


@step("FAT-07", "Interlocks checked again at approval", "إعادة فحص شروط الحماية عند الموافقة",
      "Open ES-1, ask to close CB-1, then close ES-1 before eng.mona approves.",
      "The approval is refused with the interlock; CB-1 stays open.")
async def fat07(p):
    p.rig.earth_switch(False)
    await p.until(lambda: p.latest(T["es"]) is False, "ES-1 open")
    st, c = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Close F1")
    check(st == 202, f"{st} {c}")
    p.rig.earth_switch(True)
    await p.until(lambda: p.latest(T["es"]) is True, "ES-1 closed while waiting")
    st, e = await p.call("t-eng", "POST", f"/api/commands/{c['command_id']}/approve", {})
    check(st == 409 and e["error"]["code"] == "INTERLOCK" and not p.rig.breaker_closed, f"{st} {e}")
    p.rig.earth_switch(False)
    await p.until(lambda: p.latest(T["es"]) is False, "ES-1 open again")
    return "refused at approval; CB-1 open"


@step("FAT-08", "Lock-out work order blocks", "أمر عمل العزل يمنع التشغيل",
      "Open a lock-out work order on Feeder F1; ask to close CB-1 and to start P-1; close the work order; ask again for P-1.",
      "CB-1 refused naming the work order (the lock-out on F1 covers the breaker under it); P-1, on another area, is not affected; after the work order is done CB-1 can be requested.")
async def fat08(p):
    wo = await p.platform.field.create({"title": "Lock-out F1 for cable termination", "asset_id": "rig-f1", "lockout": True}, "eng.mona")
    st, e = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Close F1")
    check(st == 409 and f"#{wo['wo_id']}" in e["error"]["message"], f"{st} {e}")
    st, r = await cmd(p, "t-op", "rig-plc", T["speed"], 70, "Raise speed")
    check(st == 200, f"pump station affected: {st} {r}")
    await p.platform.field.update(wo["wo_id"], {"state": "done", "result": "Termination done, lock-out removed"}, "eng.mona")
    st, c = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Close F1 after the termination")
    check(st == 202, f"after lock-out: {st} {c}")
    await p.call("t-op", "POST", f"/api/commands/{c['command_id']}/cancel", {})
    return f"refused while work order #{wo['wo_id']} was open; P-1 unaffected; accepted once it was done"


@step("FAT-09", "Active alarm blocks", "الإنذار النشط يمنع التشغيل",
      "Drop CB-1's SF6 pressure to 4.2 bar on the rig (alarm 'CB-1 SF6 pressure low'); ask to close CB-1; restore the pressure.",
      "Refused naming the alarm; accepted for approval once the alarm clears.")
async def fat09(p):
    p.rig.sf6(4.2)
    await p.until(lambda: any(a.get("active") and a["rule_id"] == "cb1-sf6-low" for a in p.platform.alarms.alarms.values()), "SF6 alarm")
    st, e = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Close F1")
    check(st == 409 and "CB-1 SF6 pressure low" in e["error"]["message"], f"{st} {e}")
    p.rig.sf6(6.5)
    await p.until(lambda: not any(a.get("active") and a["rule_id"] == "cb1-sf6-low" for a in p.platform.alarms.alarms.values()), "SF6 alarm cleared")
    st, c = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Close F1")
    check(st == 202, f"{st} {c}")
    await p.call("t-op", "POST", f"/api/commands/{c['command_id']}/cancel", {})
    return f"refused: {e['error']['message']}"


@step("FAT-10", "Stale data refuses", "البيانات القديمة ترفض الأمر",
      "Stop the RTU answering (link lost) and wait past the earth switch value's 8 s age limit; ask to close CB-1.",
      "Refused: the earth switch value is too old, or no longer good, to rely on.")
async def fat10(p):
    p.rig.rtu.respond = False
    t0 = time.monotonic()
    await asyncio.sleep(9)
    st, e = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Close F1")
    p.rig.rtu.respond = True
    check(st == 409 and any(w in e["error"]["message"] for w in ("old", "quality", "no value")), f"{st} {e}")
    await p.until(lambda: p.agent.running[(SITE, "rig-rtu")][0].state == "running", "RTU back", 30)
    await p.until(lambda: (p.store.latest_of([T["es"]]).get(T["es"]) or (None, 0))[1] >= 192 and p.latest(T["es"]) is False, "ES-1 good again", 30)
    return f"refused after {time.monotonic() - t0:.0f} s: {e['error']['message']}"


@step("FAT-11", "Recloser trip and close (DNP3), and the LOCAL switch", "فتح وغلق معيد الغلق (DNP3) ومفتاح التحكم المحلي",
      "As op.sara, trip R-1 (critical: eng.mona approves); then put R-1 in LOCAL on the rig and ask to close it.",
      "The trip goes out as SELECT then OPERATE and R-1 opens. In LOCAL the recloser answers LOCAL: the command is reported failed and R-1 stays open.")
async def fat11(p):
    st, c = await cmd(p, "t-op", "rig-recloser", T["rec"], False, "Trip R-1 for the line patrol")
    st, r = await p.call("t-eng", "POST", f"/api/commands/{c['command_id']}/approve", {})
    check(st == 200 and not p.rig.recloser_closed, f"trip: {st} {r}")
    check([x["fc"] for x in p.rig.recloser.controls[-2:]] == ["SELECT", "OPERATE"], f"sequence {p.rig.recloser.controls[-2:]}")
    p.rig.local(True)
    await p.until(lambda: p.latest(T["local"]) is True, "R-1 in LOCAL")
    st, c = await cmd(p, "t-op", "rig-recloser", T["rec"], True, "Close R-1 after the patrol")
    st, r = await p.call("t-eng", "POST", f"/api/commands/{c['command_id']}/approve", {})
    check(st == 502 and "LOCAL" in r["error"]["message"] and not p.rig.recloser_closed, f"local: {st} {r}")
    p.rig.local(False)
    return "trip executed (SELECT, OPERATE); in LOCAL the close failed with LOCAL; R-1 open"


@step("FAT-12", "Chiller set-point (OPC UA)", "نقطة ضبط المبرد (OPC UA)",
      "As op.sara, set CH-1's leaving-water set-point to 8.5 °C; then try 14 °C.",
      "8.5 executed with its own Float type and the leaving temperature follows; 14 refused as outside 5 .. 12.")
async def fat12(p):
    st, r = await cmd(p, "t-op", "rig-chiller", T["sp"], 8.5, "Energy saving set-point")
    check(st == 200 and abs(r["readback"] - 8.5) < 1e-6, f"{st} {r}")
    await p.until(lambda: abs((p.latest(T["lwt"]) or 0) - 8.5) < 0.2, "leaving temperature follows")
    st, e = await cmd(p, "t-op", "rig-chiller", T["sp"], 14, "Too warm")
    check(st == 409, f"{st} {e}")
    return f"8.5 °C executed, leaving water {p.latest(T['lwt']):.2f} °C; 14 °C refused"


@step("FAT-13", "Approval expires", "انتهاء مهلة الموافقة",
      "Ask to close CB-1 and let 10 minutes pass without approval (the service's clock is moved on).",
      "The command expires; approving it afterwards is refused; the RTU receives nothing.")
async def fat13(p):
    st, c = await cmd(p, "t-op", "rig-rtu", T["cb"], True, "Close F1")
    check(st == 202, f"{st} {c}")
    n = len(p.rig.rtu.commands)
    old = p.platform.commands.clock
    p.platform.commands.clock = lambda: old() + 11 * 60_000
    try:
        st, lst = await p.call("t-eng", "GET", "/api/commands")
        st2, e = await p.call("t-eng", "POST", f"/api/commands/{c['command_id']}/approve", {})
    finally:
        p.platform.commands.clock = old
    state = next(x["state"] for x in lst["commands"] if x["command_id"] == c["command_id"])
    check(state == "expired" and st2 == 409 and len(p.rig.rtu.commands) == n, f"{state} {st2} {e}")
    return "expired; approval refused; nothing sent"


@step("FAT-14", "The record and the audit trail", "السجل وسجل التدقيق",
      "Open the record of commands and the audit log.",
      "Every command of this FAT is there with who asked, the reason, the interlocks as found, who approved or rejected and the result; the audit log has each step.")
async def fat14(p):
    st, lst = await p.call("t-eng", "GET", "/api/commands")
    cs = lst["commands"]
    states = {c["state"] for c in cs}
    check({"executed", "refused", "failed", "cancelled", "expired"} <= states, f"states {states}")
    check(all(c["reason"] and c["requested_by"] for c in cs), "a command without its person or reason")
    check(all(c["approval"]["by"] == "eng.mona" for c in cs if c["critical"] and c["state"] == "executed"), "a critical command executed without eng.mona")
    check(all(c["interlocks"] for c in cs if c["state"] != "refused" or c["error"]["code"] == "INTERLOCK"), "interlocks not recorded")
    st, audit = await p.call("t-admin", "GET", "/api/audit")
    rows = audit if isinstance(audit, list) else audit.get("entries", audit.get("rows", []))
    acts = {a["action"] for a in rows}
    need = {"command.requested", "command.approved", "command.executed", "command.refused", "command.failed", "command.cancelled",
            "command.expired", "command.denied", "control.grant", "control.document"}
    check(need <= acts, f"missing in the audit log: {need - acts}")
    return f"{len(cs)} commands recorded ({', '.join(sorted(states))}); audit log complete"


@step("FAT-15", "Nothing unsafe, nothing unexpected on the wire", "لا عمليات غير آمنة ولا طلبات غير متوقعة",
      "Read the rig's unsafe-operation list and each device's log of requests received.",
      "No unsafe operation. The devices received only reads and the control requests of spec 12a: no clock set, no restart, no other write.")
async def fat15(p):
    check(p.rig.unsafe == [], f"unsafe: {p.rig.unsafe}")
    from opcare_connector_sdk import ALLOW
    rtu_ok = set(ALLOW["iec104"]) | {f"{t}:{m}" for t in ("C_SC_NA_1", "C_DC_NA_1", "C_SE_NA_1", "C_SE_NB_1", "C_SE_NC_1") for m in ("SELECT", "EXEC")}
    check(set(p.rig.rtu.requests) <= rtu_ok, f"RTU got {set(p.rig.rtu.requests) - rtu_ok}")
    rec_ok = {"READ", "CONFIRM", "WRITE", "ENABLE_UNSOLICITED", "DISABLE_UNSOLICITED", "SELECT", "OPERATE", "DIRECT_OPERATE"}
    check(set(p.rig.recloser.requests) <= rec_ok, f"recloser got {set(p.rig.recloser.requests) - rec_ok}")
    ua_ok = set(ALLOW["opcua"]) | {"Write", "Call"}
    check(set(p.rig.chiller.requests) <= ua_ok, f"chiller got {set(p.rig.chiller.requests) - ua_ok}")
    check({fc for _u, fc, _s, _v in p.rig.plc.writes} <= {5, 6, 15, 16}, "PLC got another write")
    return (f"no unsafe operation; RTU {len(p.rig.rtu.requests)}, recloser {len(p.rig.recloser.requests)}, chiller "
            f"{len(p.rig.chiller.requests)} requests, PLC {len(p.rig.plc.writes)} writes, all allowed")


async def run(out: pathlib.Path = OUT, print_rows: bool = False) -> dict:
    started = datetime.now(timezone.utc)
    rows = []
    async with RigPilot() as p:
        for s in STEPS:
            t0 = time.monotonic()
            try:
                observed, ok = await s["fn"](p), True
            except Exception as exc:  # noqa: BLE001 - every failure goes in the record
                observed, ok = f"FAILED: {exc.__class__.__name__ if not isinstance(exc, AssertionError) else ''} {exc}".replace("FAILED:  ", "FAILED: "), False
            row = {k: s[k] for k in ("id", "title", "title_ar", "procedure", "expected")} | {
                "observed": observed, "result": "pass" if ok else "fail", "seconds": round(time.monotonic() - t0, 1),
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            rows.append(row)
            if print_rows:
                print(f"{row['id']}  {'PASS' if ok else 'FAIL'}  {row['title']}\n         {observed}")
    body = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    rec = {"title": "Command service FAT - software rig", "title_ar": "اختبار القبول في المصنع لخدمة الأوامر - منصة الاختبار البرمجية",
           "roadmap_step": "5.2", "rig": "pilots/control-rig (IEC 104 RTU, Modbus PLC, DNP3 recloser, OPC UA chiller)",
           "started": started.isoformat(timespec="seconds"), "steps": rows, "passed": sum(r["result"] == "pass" for r in rows),
           "failed": sum(r["result"] == "fail" for r in rows), "sha256": hashlib.sha256(body.encode()).hexdigest(),
           "signatures": {"tested_by": None, "witnessed_by": None}}
    out.mkdir(parents=True, exist_ok=True)
    (out / "fat-record.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    (out / "fat-record.md").write_text(markdown(rec))
    return rec


def verify(rec: dict) -> bool:
    return hashlib.sha256(json.dumps(rec["steps"], ensure_ascii=False, sort_keys=True).encode()).hexdigest() == rec["sha256"]


def markdown(rec: dict) -> str:
    lines = [f"# {rec['title']}", "", f"{rec['title_ar']}", "", f"- Roadmap step: {rec['roadmap_step']}", f"- Rig: {rec['rig']}",
             f"- Started: {rec['started']}", f"- Result: **{rec['passed']} passed, {rec['failed']} failed**",
             f"- SHA-256 of the steps: `{rec['sha256']}`", "", "| Step | Title | Expected | Observed | Result |", "|---|---|---|---|---|"]
    for r in rec["steps"]:
        lines.append(f"| {r['id']} | {r['title']}<br>{r['title_ar']} | {r['expected']} | {r['observed']} | **{r['result'].upper()}** |")
    lines += ["", "## Procedures", ""] + [f"- **{r['id']}**: {r['procedure']}" for r in rec["steps"]]
    lines += ["", "## Signatures", "", "| Role | Name | Signature | Date |", "|---|---|---|---|",
              "| Tested by (Opcare Smart Services) | | | |", "| Witnessed by (client) | | | |", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    r = asyncio.run(run(print_rows=True))
    print(f"\n{r['passed']} passed, {r['failed']} failed - record in {OUT}")
