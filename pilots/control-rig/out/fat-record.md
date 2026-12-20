# Command service FAT - software rig

اختبار القبول في المصنع لخدمة الأوامر - منصة الاختبار البرمجية

- Roadmap step: 5.2
- Rig: pilots/control-rig (IEC 104 RTU, Modbus PLC, DNP3 recloser, OPC UA chiller)
- Started: 2026-12-20T09:33:42+00:00
- Result: **15 passed, 0 failed**
- SHA-256 of the steps: `3bc6f5795017b111180199a08e1795c19f8dc54fe48965076ed7bd10df2a1895`

| Step | Title | Expected | Observed | Result |
|---|---|---|---|---|
| FAT-01 | Only granted people can operate<br>التشغيل لأصحاب الصلاحية فقط | Both refused with NO_CONTROL_GRANT; the PLC receives no write. | control-room and khaled refused (403 NO_CONTROL_GRANT); PLC writes unchanged | **PASS** |
| FAT-02 | Routine set-point (Modbus)<br>نقطة ضبط عادية (Modbus) | Executed at once without approval; the PLC register holds 650; read-back 65. | executed, register 650, read back 65.0 | **PASS** |
| FAT-03 | Value interlock: tank too low<br>شرط حماية على قيمة: الخزان منخفض | Refused with INTERLOCK naming 'Tank above 10 %' and the level found; the pump stays off. | refused: Tank above 10 %: 6.0 | **PASS** |
| FAT-04 | Pump start with the interlock met<br>تشغيل المضخة مع تحقق شرط الحماية | Executed; the PLC coil is on and the tank level rises. | pump ran, tank 40.0 -> 45.0 %, then stopped | **PASS** |
| FAT-05 | Critical breaker close: four eyes, select-before-operate (IEC 104)<br>غلق القاطع الحرج: شخصان واختيار قبل التشغيل (IEC 104) | Waits for approval; op.sara cannot approve (FOUR_EYES); after eng.mona approves the RTU receives select then execute, CB-1 closes and the feeder current appears. | approved by eng.mona; RTU saw select then execute; CB-1 closed; 182.5 A | **PASS** |
| FAT-06 | Earth switch interlock<br>شرط حماية مفتاح التأريض | The close is refused at once with 'Earth switch ES-1 open'; the RTU receives no command. | refused: Earth switch ES-1 open: True; nothing sent to the RTU | **PASS** |
| FAT-07 | Interlocks checked again at approval<br>إعادة فحص شروط الحماية عند الموافقة | The approval is refused with the interlock; CB-1 stays open. | refused at approval; CB-1 open | **PASS** |
| FAT-08 | Lock-out work order blocks<br>أمر عمل العزل يمنع التشغيل | CB-1 refused naming the work order (the lock-out on F1 covers the breaker under it); P-1, on another area, is not affected; after the work order is done CB-1 can be requested. | refused while work order #1 was open; P-1 unaffected; accepted once it was done | **PASS** |
| FAT-09 | Active alarm blocks<br>الإنذار النشط يمنع التشغيل | Refused naming the alarm; accepted for approval once the alarm clears. | refused: no active alarm on Breaker CB-1: CB-1 SF6 pressure low (high) | **PASS** |
| FAT-10 | Stale data refuses<br>البيانات القديمة ترفض الأمر | Refused: the earth switch value is too old, or no longer good, to rely on. | refused after 14 s: Earth switch ES-1 open: no value | **PASS** |
| FAT-11 | Recloser trip and close (DNP3), and the LOCAL switch<br>فتح وغلق معيد الغلق (DNP3) ومفتاح التحكم المحلي | The trip goes out as SELECT then OPERATE and R-1 opens. In LOCAL the recloser answers LOCAL: the command is reported failed and R-1 stays open. | trip executed (SELECT, OPERATE); in LOCAL the close failed with LOCAL; R-1 open | **PASS** |
| FAT-12 | Chiller set-point (OPC UA)<br>نقطة ضبط المبرد (OPC UA) | 8.5 executed with its own Float type and the leaving temperature follows; 14 refused as outside 5 .. 12. | 8.5 °C executed, leaving water 8.38 °C; 14 °C refused | **PASS** |
| FAT-13 | Approval expires<br>انتهاء مهلة الموافقة | The command expires; approving it afterwards is refused; the RTU receives nothing. | expired; approval refused; nothing sent | **PASS** |
| FAT-14 | The record and the audit trail<br>السجل وسجل التدقيق | Every command of this FAT is there with who asked, the reason, the interlocks as found, who approved or rejected and the result; the audit log has each step. | 19 commands recorded (cancelled, executed, expired, failed, refused); audit log complete | **PASS** |
| FAT-15 | Nothing unsafe, nothing unexpected on the wire<br>لا عمليات غير آمنة ولا طلبات غير متوقعة | No unsafe operation. The devices received only reads and the control requests of spec 12a: no clock set, no restart, no other write. | no unsafe operation; RTU 18, recloser 150, chiller 54 requests, PLC 4 writes, all allowed | **PASS** |

## Procedures

- **FAT-01**: As control-room (no grant), and as khaled (administrator, no grant), send a pump speed command.
- **FAT-02**: As op.sara, set P-1 speed to 65 % with a reason.
- **FAT-03**: Set the tank to 6 % on the rig; as op.sara, start P-1.
- **FAT-04**: Set the tank to 40 %; as op.sara, start P-1.
- **FAT-05**: As op.sara, close CB-1. Try to approve it as op.sara, then approve as eng.mona.
- **FAT-06**: Open CB-1 (approved), close ES-1 on the rig, then ask to close CB-1.
- **FAT-07**: Open ES-1, ask to close CB-1, then close ES-1 before eng.mona approves.
- **FAT-08**: Open a lock-out work order on Feeder F1; ask to close CB-1 and to start P-1; close the work order; ask again for P-1.
- **FAT-09**: Drop CB-1's SF6 pressure to 4.2 bar on the rig (alarm 'CB-1 SF6 pressure low'); ask to close CB-1; restore the pressure.
- **FAT-10**: Stop the RTU answering (link lost) and wait past the earth switch value's 8 s age limit; ask to close CB-1.
- **FAT-11**: As op.sara, trip R-1 (critical: eng.mona approves); then put R-1 in LOCAL on the rig and ask to close it.
- **FAT-12**: As op.sara, set CH-1's leaving-water set-point to 8.5 °C; then try 14 °C.
- **FAT-13**: Ask to close CB-1 and let 10 minutes pass without approval (the service's clock is moved on).
- **FAT-14**: Open the record of commands and the audit log.
- **FAT-15**: Read the rig's unsafe-operation list and each device's log of requests received.

## Signatures

| Role | Name | Signature | Date |
|---|---|---|---|
| Tested by (Opcare Smart Services) | | | |
| Witnessed by (client) | | | |
