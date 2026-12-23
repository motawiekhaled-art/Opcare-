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

## QR stickers

Each asset has a QR code (Assets → the asset → QR). Print and stick it on the equipment. Technicians scan it with the
field app to open the asset's card.
