# Engineer

An engineer does everything an operator does, and sets the platform up: data sources, assets, alarm rules, notifications, screens, reports and maintenance plans.

## Add a data source

1. Open **Sources** and press **New source**. The wizard has four steps: **Source & protocol**, **Connection**, **Tags**, **Review & save**.
2. **Source & protocol:** choose the family on the left (for example **Energy & Utilities**), then the protocol (for example **Modbus TCP**). Give the source a name.
3. **Connection:** choose the edge agent that reaches the device, then fill in the address, port and the protocol's settings. Passwords and certificates are stored encrypted and never shown again.
4. Press **Test connection**. The agent tries the device and says what it found or what went wrong.
5. **Tags:** where the protocol allows it (OPC UA, BACnet, SNMP, many meters), press **Browse** and pick the points from the list. Otherwise add each tag by hand: name, address, data type, unit, scaling.
6. **Review & save:** check the summary and save. Values arrive within seconds.

Name tags after the site, for example `gc.ps1.pump-1.running` (site, area, equipment, value): rules, screens, reports and customers' access all use these names.

![New source, step 1: the protocol](images/en/e-newsource.jpg)

## Change, pause or check a source

1. In **Sources**, press **Edit** to change a source. Each change becomes a new revision; other sources keep running.
2. **Disable** stops a source and keeps its configuration and history.
3. In **Live values**, press **Test connection** under a source to check it, and read its state: **Running**, **Connecting**, **Degraded**, **Error**, **Offline** or **Waiting config**.

![Sources](images/en/e-sources.jpg)

## Build the asset tree

1. Open **Assets → Hierarchy**. The tree describes the site as people think of it: compound, pump station, pump.
2. Press **Add top-level asset**, or choose an asset and add a child under it.
3. Give it a type (pump, tank, chiller, gate, lift, meter) and bind its tags, or apply a **template** so it gets the values, alarm rules and maintenance plans of its type.
4. **Calculations** makes new tags from others, for example the water lost in the network (the bulk meter minus all the villa meters). Calculated tags are free in the licence.
5. Open an asset and choose **QR** to print its sticker for the field app.

![The asset tree](images/en/e-assets.jpg)

## Apply an industry pack

A pack sets up a whole building or compound in one step: the asset tree, the tags, the alarm rules, the maintenance plans, the screens, the reports and the energy indicators.

1. Open **Assets → Industry packs** and choose the building type: **Gated compound**, **Office or residential tower**, **Mall or retail centre** or **Hospital**.
2. Type the **Site id**. It is the first part of every tag name of the site (with `gc`, villa A-001's tags start `gc.zone-a.a001.`). Tags named this way bind by themselves.
3. Type the site's name, its **Name in Arabic** and, if you have it, the **Main electricity meter tag (optional)** for the monthly energy indicators.
4. Answer **How big is it?**: neighbourhoods and villas, floors, pump stations, chillers, beds and so on.
5. Press **Preview** to see how many of each piece of equipment it will make, then **Apply the pack**.
6. The table shows what was **Made now** and what was **Already there**. Press **Open the site**, **Its overview screen** or **Its daily report** to check the result.

You can apply again after adding a source: only what is missing is made, and rules you already have are kept.

![Industry packs](images/en/e-packs.jpg)

## Write an alarm rule

1. Open **Alarms → Rules** and press **New rule**.
2. Choose what it watches: one tag, or one value of a template on every asset that uses it (for example every pump's fault signal).
3. Choose the condition: high, high-high, low, low-low, equals, not equals, or bad quality. Set the limit.
4. Set the **priority** and a **message** that says what is wrong and what to do, for example “Tank 1 low-low: check pumps 1–3 and the inlet valve”.
5. For limits, set a deadband and on and off delays so a value near the limit does not raise the alarm again and again. Save.

Look at **Alarms → Figures** every month and fix the noisiest rules first.

![Alarm rules](images/en/e-rules.jpg)

## Decide who is told

1. Open **Alarms → Notify**.
2. **People:** each person's channels (field app, e-mail, SMS, WhatsApp).
3. **Rotas:** who is on call, shift by shift.
4. **Policies:** which alarms go to which rota, and the escalation steps, for example the technician at once, the supervisor after 10 minutes without acknowledgement.
5. **Channels** (mail server, SMS gateway, WhatsApp) are set by an administrator.

![Notify: who is on call and the escalations](images/en/e-notify.jpg)

## Draw a screen

1. Open **Screens**. Press **New screen**, or **Edit** under an existing screen.
2. Drag symbols from the library on the left: pumps, valves, tanks, chillers, breakers, meters, gates, values and trends.
3. Bind each symbol to its asset or tag. A symbol bound to an asset shows its state and alarms by itself.
4. Press **Save**. Screens keep their versions; an older one can be brought back.

![The screen editor](images/en/e-screenedit.jpg)

## Set up a report

1. Open **Reports** and press **New report**.
2. Give it an id, a name in English and Arabic, and the period (daily, shift or monthly).
3. Under **What it shows**, add figures, alarm and work order sections.
4. Tick **Send on schedule**, choose the people, the time, how (e-mail or WhatsApp) and the files (PDF, Excel). Save.

![A new report](images/en/e-reportnew.jpg)

## Plan maintenance and approve requests

1. Open **Maintenance** and press **New plan** under **Plans**.
2. Choose the asset or template and the trigger: calendar, running hours, starts, usage or condition. Save.
3. **Maintenance → Failure risk** rates each piece of equipment. A high risk opens a work order **request**: approve it to make it a work order, or cancel it.

![Failure risk](images/en/e-risk.jpg)

## Run the site acceptance test

1. Open **Acceptance**. Under **New SAT**, type the title, client and location, then press **Make the SAT**.
2. Work through the test: the platform takes its own readings while you read the devices' displays.
3. The result is a certified PDF that Opcare and the customer sign digitally.

![Site acceptance](images/en/e-sat.jpg)

## Operate equipment (only with a control grant)

1. Open **Control**. **Points you may operate** lists the points your grant covers; without a grant the list is empty.
2. Choose the point and the value, type the **Reason** and send.
3. A critical point waits for a second person to approve it within 10 minutes. Nobody approves their own command.
4. **Record of commands** keeps who asked, why, who approved and the result.

![Control](images/en/e-control.jpg)

## Map the site's own tag names

When the contractor named the points their own way, the pack cannot bind them by name.

1. Open **Assets → Tag mapping**. Choose the site and either **A file: CSV or Excel export** or **The points of a source configured here**, then press **Import and suggest**.
2. Each point shows the equipment and value it most likely is: **Sure**, **Likely** or **Check**.
3. Choose the **Mode** of each row: **map** keeps the name, **rename** gives the point the pack's name. Rename before go-live: history under the old name stays there.
4. Press **Apply all sure ones (map)**, tick the others and press **Apply the ticked rows**. For many rows, **Export CSV**, correct it in Excel and **Import the corrected CSV**.

## Commission the site

1. Open **Acceptance → Commissioning** and choose the site.
2. **Checked by the platform** must be green: sources, equipment, values, alarm rules, on call, people, licence, maintenance.
3. Raise each alarm rule once on the real equipment. For a rule you cannot raise safely, test it on the device, then press **Mark tested**.
4. Under **Signed by the engineer**, press **Done** for each item when it is true.
5. The administrator then presses **Go live**. Follow the 30 days under **Gate 8**.
