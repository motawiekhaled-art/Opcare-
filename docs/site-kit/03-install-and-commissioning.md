# Installation and commissioning guide

From the gateway in its box to **Go live**. About one week for a 300-villa compound with its sources already
reachable. The steps follow Acceptance → Commissioning: when every line there is green, the site can go live.

## Day 1 · The server and the gateway

1. **Install the platform** where the customer chose: on-premise ([docs/deploy/on-premise.md](../deploy/on-premise.md)),
   Opcare's cloud ([cloud.md](../deploy/cloud.md)) or Windows Server ([windows.md](../deploy/windows.md)).
2. **Install the customer's licence:** Admin → Licence → *Install a licence file*. Until then the platform runs on
   its evaluation licence; Commissioning will show *licence* in red.
3. **Install the gateway** ([docs/deploy/edge.md](../deploy/edge.md)): fixed address on the OT network, outbound
   port 8883 to the server. It appears under Sources when it connects.
4. **Remote support:** at Opcare, *Admin → Remote support → Support desk → Give the site a key*. At the site,
   *Admin → Remote support*: the desk's address, the key id and the key, *Send this site's health to Opcare*,
   *Save*, then *Send now*. The desk shows the site within a minute.

## Day 1–2 · The asset model

5. **Assets → Industry packs:** choose the building type, give the **site id** (the first part of every tag name:
   `gc`, `tw1` …), the name in English and Arabic, the main electricity meter's tag if known, and answer
   *How big is it?* Press **Preview**, check the numbers with the site engineer, then **Apply the pack**.

## Day 2–4 · The sources and the tags

6. **Sources → New source** for each system of the survey (BACnet, Modbus, OPC UA, IEC 104, MQTT …). Test each
   connection before saving.
7. **Name the tags.** Two ways, mixed as you like:
   - **Rename at the source:** give each point the pack's name `<site>.<area>.<equipment>.<value>`
     (for example `gc.ps1.p1.fault`). Points named like this bind to their equipment by themselves.
   - **Map what the contractor named:** keep the device's names and use **Assets → Tag mapping**.
8. **Assets → Tag mapping → Import a tag list:** choose the site, then either *The points of a source configured
   here* or *A file* (the BMS or SCADA export, CSV or Excel; the first row names the columns: Name, Description,
   Units, Type, Device, Address). Press **Import and suggest**.
9. Check the suggestions: *Sure* rows are ready; *Likely* and *Check* rows need a look. Choose the **Mode** per row:
   - **map**: the tag keeps its name and is bound to the equipment's value;
   - **rename**: the point gets the pack's name and is bound. Use it where the device names are cryptic. History
     recorded under the old name stays under it, so rename before go-live.
   Press **Apply all sure ones (map)**, tick the others and press **Apply the ticked rows**. For many rows, **Export
   CSV**, correct the *asset_id*, *role* and *mode* columns in Excel with the site engineer, and **Import the
   corrected CSV**.
10. Rows marked *not acquired yet* are points in the export that no source collects: add them to the source, then
    import the list again.

## Day 4–5 · Alarms, people, phones

11. **Alarms → Who is told:** people, on-call rotas and escalation policies. Send a test message to each person.
12. **Raise each alarm rule once** on the real equipment with the site's engineer (a pump trip, a tank low level, a
    lift fault, a fire panel test). Rules that cannot be raised safely (fire, intrusion) are tested on the device's
    test input; then press **Mark tested** in Acceptance → Commissioning with a note.
13. **Admin → Users:** the customer's people with their own user names; technicians install the app, turn on alerts
    and scan a QR sticker (Assets → the asset → QR).
14. **Training:** one hour each for operators and technicians, half a day for the customer's engineer (the user
    guide by role, inside the product under **?**).

## Day 5 · Commissioning and Go live

15. **Acceptance → Commissioning**, the site selected. *Checked by the platform* must be green: sources connected,
    every piece of equipment with its required values bound, at least 98 % of values good and current, every alarm
    rule raised or marked tested, someone on call and a message delivered, two named people signed in, the licence,
    maintenance plans. *Remote support* is advice (green if the site sends its health).
16. Under *Signed by the engineer*, press **Done** for each item once it is true: survey, network approved by the
    customer's IT, nightly backup and one restore tested ([backup](../manuals/admin/en/10-backup-and-upgrade.md)),
    training, phones, handover.
17. When the page says **Ready to go live**, the admin presses **Go live**. If something cannot be finished (for
    example a meter that arrives next month), agree the exception with the customer, write it in *Agreed
    exceptions* and go live: the exception is recorded with the date.
18. **Gate 8 starts.** Run the site acceptance test (Acceptance → Site acceptance test) in the first week.

## The 30 days

- Weekly 30-minute review with the customer from **Acceptance → Gate 8 → Week by week**: uptime, days used, data
  completeness, high alarms acknowledged within 30 minutes, work orders closed. Outages are listed with their cause.
- Opcare watches the site from the support desk; a silent site raises *Site silent (remote support)* at Opcare.
- On day 30, when every criterion is green, Opcare's admin signs Gate 8 with the name of the customer's
  representative who accepts.
