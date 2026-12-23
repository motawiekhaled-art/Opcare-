# Operator

An operator does everything a viewer does, and acts on alarms, keeps the shift logbook and works on work orders.

## Acknowledge an alarm

1. Open **Alarms** (the **Active** view). Work from the top: the list is sorted by priority, critical first.
2. Read the alarm: what is wrong, where (the asset path under the message) and since when.
3. Press **Ack**. To leave a note for the next person, press **Comment…** first, for example “technician on the way”.
4. To see the equipment, press **Asset**.

Acknowledging means “I have seen it and I am dealing with it”. The alarm stays active until its condition is gone.

| Priority | Meaning | Respond |
| --- | --- | --- |
| Critical | people, property or supply at risk now | at once |
| High | equipment stopped or about to stop | within minutes |
| Medium | something is wrong but still working | within the shift |
| Low | for information | when convenient |

**Acknowledge all shown** acknowledges every alarm the filters show. Use it only after reading them all, for example after a power cut. When more than 10 alarms arrive in 10 minutes, a red banner says so: deal with critical and high alarms first and look for the common cause.

![Active alarms, sorted by priority, with Ack, Shelve and Comment](images/en/o-alarms.jpg)

## Shelve an alarm that is already being handled

1. In **Alarms**, press **Shelve…** on the alarm, for example a sensor already waiting for repair.
2. Choose how long, at most 7 days (8 hours for a critical alarm).
3. Type the **Reason**, then press **Shelve**.

The alarm comes back by itself when the time ends. **Show shelved** lists the shelved alarms; the **Shelved** tile counts them.

![Shelving an alarm, with a reason](images/en/o-shelve.jpg)

## Look back at alarm history

1. Open **Alarms → History**.
2. Choose the period, for example **24 hours**.
3. Each line shows when the alarm started, who acknowledged it and any comment.

![Alarm history](images/en/o-history.jpg)

## Keep the shift logbook

1. Open **Production → Shift logbook** and choose the area, for example **Gates and security**.
2. **Open issues from earlier shifts** are listed first. Read them at the start of your shift.
3. Type a note under **Notes of this shift**, for example “Pump 2 changed over to pump 3 at 10:20”. Tick **An open issue (carried over until closed)** if it must stay open across shifts. Press **Add**.
4. At the end of the shift, press **Draft the handover**. Where the licence includes the assistant, it drafts the text from the shift's alarms, notes and work orders. Read it, correct it and save it.
5. The incoming shift reads the notes and presses **I have read the notes and take over**. The handover is signed with their name and the time.

![The shift logbook](images/en/o-logbook.jpg)

## Work on a work order

Work orders are opened from an alarm, a logbook note, a maintenance plan or by hand. Technicians usually work on them in the field app (chapter 7).

1. Open the work order (field app **Work orders**, or the link in **Maintenance**).
2. Press **Start**, or **Take it** to make it yours.
3. Add notes and photos as you go.
4. Type **What was done**, then press **Done**. If the job is not needed, press **Cancel job** and give the reason.

## Check maintenance due

1. Open **Maintenance**. The tiles count **Overdue**, **Due**, **Soon** and **OK** plans.
2. **Needs attention** lists each plan that is due, why (for example “Calendar 33 / 30 d”) and its work order.
3. A work order opens by itself when a plan becomes due. Closing it as done restarts the count.

![Maintenance due](images/en/o-maint.jpg)

## Judge an insight

1. Open **Insights → Open insights**. Each insight says what was seen (a leak, an unusual pattern, a forecast), where and why.
2. Press **Confirm** if it was real, or **Dismiss** with a reason if it was not. The models learn from your answers.

![Insights](images/en/o-insights.jpg)

## Ask the assistant

1. Open **Assistant**.
2. Type a question in Arabic or English, for example “Which alarms are active now?”, and press **Ask**.
3. Read the answer and the figures it used, shown under it. The assistant only reads data; it never changes anything.

![The assistant](images/en/o-assistant.jpg)

## See who is on call

1. Open **Alarms → Notify**.
2. **On call now** shows who is told about new alarms; **Escalations in progress** shows the alarms waiting for an acknowledgement.
