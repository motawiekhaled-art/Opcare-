# Drafts

The **Drafts** tab holds drafts the platform writes from the site's own data. Nothing in a draft happens until a person
reads it and approves it, and approving never writes to the equipment.

## The four kinds

- **Alarm burst.** When 5 or more alarms come on within 15 minutes, a draft makes itself. It groups the alarms (by zone
  or station when that is shorter), gives the likely cause and the first checks. The cause is one of three: the
  communication with one source was lost (most alarms are bad readings from it), a power loss, or the first alarm,
  upstream of the others. Approving it can acknowledge the burst's alarms, with the draft as the comment.
- **Shift handover.** Choose the logbook area and press **Draft the shift handover**. The draft gives the alarms that
  came on, those still active or not acknowledged, the work orders opened and closed, open insights, sources down and
  open logbook issues. Approving it writes it to that area's shift logbook.
- **Work order.** A high or critical alarm that has stood for 30 minutes with no work order gets a draft: the title, the
  trade and the steps. Approving it opens the work order, assigned to the person you type.
- **Energy and pump schedule.** An engineer asks for it. For the pumps, chillers and compressors with a power reading,
  it shows the energy used in the time-of-use peak over the last 7 days, how much can move out of the peak and what
  that saves at the tariff's prices. Approving it opens a work order: an engineer changes the run times in the
  controller or the BMS.

## Reading a draft

Read the draft as you would a colleague's note. You may change the text before you approve it. Reject a draft that is
wrong, and say why; the reason is kept with it.

Under the title you see who made the draft (or "made by itself") and whether the rules wrote it or the language model
rewrote it. The model only rewrites the rule text: every number of its text must be in the draft's facts, or the
rule text is kept and the draft says why.

> Warning: a draft is a suggestion. Go to the equipment before you act on the cause it gives.

## Who does what

- An operator makes and approves bursts, handovers and work orders.
- An engineer makes and approves schedules.
- An administrator turns the drafts that make themselves and the model's rewriting on or off, and chooses the
  time-of-use tariff the schedules are priced at. The model and its fallback (the cloud by default, the site's own
  server for a closed site) are set in the assistant's settings.
