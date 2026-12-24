# Assets and templates

## The asset tree

The **asset tree** describes the site as people think of it: compound → pump station 1 → pump 1. Each asset has a
type (pump, tank, chiller, transformer, gate, lift, meter …), properties (make, model, rating, installation date) and
its tags.

The tree is used everywhere:
- **Roles** are given on a branch and inherited below it (chapter 8).
- **Alarms** carry the asset and its path.
- **Maintenance** plans and work orders belong to assets.
- **Reports and energy** add up by branch.
- The **failure-risk** model weighs the failure history of each type.

Open **Assets**, add children with **Add child**, and drag tags onto an asset, or let a template do it.

## Templates

A **template** is the model of a type of equipment: which values a pump has (running, fault, current, vibration,
running hours), their units, alarm rules and maintenance plans. Apply it to 40 pumps and each gets the same
structure; change the template and the change goes to every pump.

The platform comes with templates for the common equipment of buildings, utilities and plants. **Copy to customise**
before changing a built-in template; keep the built-in one for the next site.

## Industry packs

An **industry pack** sets up a whole site in one step. Open **Assets → Industry packs** and choose the
**Buildings & compounds** pack's building type: gated compound, office or residential tower, mall or retail centre, or
hospital.

1. Give the **site id**. It is the first part of every tag name of the site: with `gc`, a villa's tags are
   `gc.zone-a.a001.…` and a booster pump's are `gc.ps1.p1.…`. Name the tags in the sources this way and they bind by
   themselves.
2. Give the site's name in English and Arabic, and, if there is one, the tag of the main electricity meter (a kWh
   register) for the monthly energy indicators.
3. Answer **How big is it?** (neighbourhoods and villas, floors, pump stations, chillers, lifts, beds…).
4. Press **Preview**: the list shows every kind of equipment and how many, and the rules, plans, screens and reports
   that come with them.
5. Press **Apply the pack**. The table shows what was **made now** and what was **already there**.

Applying again adds only what is missing, so it is safe to apply after adding a source. An alarm rule the site already
has for the same value of the same kind of equipment is kept, not doubled. Change the made rules, plans and screens like
any other; the pack does not overwrite them.

## Tag mapping (the site's own names)

When the site's BMS, SCADA or PLC names its points its own way ("PS1_P1_TRIP", "AHU-03 SAT"), the pack cannot bind
them by name. Open **Assets → Tag mapping**, choose the site and import its tag list: a CSV or Excel export (the first
row names the columns: Name, Description, Units, Type, Device, Address), or the points of a source already configured.
Each row gets the equipment and the value it most likely is, marked *Sure*, *Likely* or *Check*.

- **map** keeps the point's name and binds it to the equipment's value;
- **rename** gives the source's point the pack's name (`<tag prefix><value>`, for example `gc.ps1.p3.fault`) and
  binds it. History recorded under the old name stays under it, so rename before go-live.

**Apply all sure ones (map)** applies the sure rows; tick others and press **Apply the ticked rows**; or **Export CSV**,
correct the asset, value and mode columns in Excel and **Import the corrected CSV**. Rows *not acquired yet* are
points no source collects: add them to a source and import again.

## QR stickers

Each asset has a QR code (Assets → the asset → QR). Print and stick it on the equipment. Technicians scan it with the
field app to open the asset's card.
