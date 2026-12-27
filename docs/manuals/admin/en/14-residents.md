# The residents' app

The residents' app gives each villa's residents their own page on their phone: their villa's electricity, water and gas
use, alerts when water runs all night in their villa, service requests to the FM team, the owners' association's
notices, and passes for their visitors. Residents see their own villa only, never another's, and nothing of the
platform itself.

The app is at **https://<your server>/resident/**. It opens in the phone's browser; *Add to Home Screen* installs it
like an app, and *Turn on alerts on this phone* (on the villa page) lets leak alerts and notices arrive as
notifications. It is in Arabic, with English one tap away.

Residents can also install **Opcare Residents** from Google Play or the App Store. On the first start the app asks for
the compound's address (the one on the welcome letter); after that it is the same app, with notifications through
Firebase. For those notifications, set the Firebase project id and service account under **Alarms → Notify → Channels
→ Push** (Opcare gives both; see `apps/residents/README.md`).

## Adding residents (the owners' association)

**Admin → Residents.** Add each resident with the villa (its asset id, for example `villa-c012`), the name, a phone
number and/or an e-mail address, and the language. Several residents may share a villa.

For a whole compound, **Import from a file**: a CSV with the columns `villa,name,phone,email,language` (at most 2,000
lines a file). A line whose phone or e-mail is already known updates that resident. Lines that fail are listed with
the reason.

**Deactivate** signs the resident out at once and stops their sign-in, for example when a villa is sold.

The licence counts the villas that have an active resident (chapter 9).

## The welcome letter

**Admin → Residents → Welcome letter** makes a one-page letter for the owners' association to print and hand out, in
English or Arabic: the app's address with its QR code, how to sign in and add it to the home screen, what it does,
whose data is whose, and the help line you type. It uses the platform's public address (Notifications → Channels)
when one is set; set it first, so the QR code works from residents' phones outside the compound.

## How residents sign in

- **With their phone:** they type the number the association registered, and a 6-digit code arrives by SMS (or
  WhatsApp, if SMS is not set up; Notifications, chapter 6). A code is valid for 10 minutes; at most 5 codes an hour per
  number. The app never says whether a number is registered.
- **With e-mail and password:** press **Invite** next to the resident. They get an e-mail with a link, valid for 7 days,
  to set their password; afterwards they sign in with e-mail and password. A resident who signed in by phone can also
  set a password on the villa page.

A sign-in lasts 90 days on that phone. A new password, deactivation or *Sign out* ends it.

## What reaches the FM team

A resident's request becomes a work order on their villa, in the state *requested*, with their name and photo. The FM
team opens, works and closes it as any work order (in the technician app too). The resident sees each change: sent,
being handled, work in progress, done, with what was done.

## Notices

**Notices to residents:** the compound's site id, a title and text (in English and Arabic). Every resident of the
compound sees it in the app, and those who turned alerts on get a notification.

## Visitor passes at the gate

A resident makes a pass for a visitor, a day and a number of hours; the app shows its code and QR. At the gate, the
guard opens the technician app → **Scan**, scans the QR (or types the code) and sees *Let the visitor in* or *Do not let
in* with the reason. A pass works once, only in its hours, and the resident can cancel it.

## Fees and payments

**Admin → Residents → Fees and payments** bills villas and lets residents pay in the app. The money goes straight from
the resident to the association's gateway account; card numbers never reach the platform.

1. **Set up the gateways** for the compound (its site id), with the accounts the association opened:
   - **Paymob** (cards and wallets): the public key, the secret key and the HMAC secret (both stored as secrets, by
     name), and the integration ids of card and wallet. In the Paymob dashboard, set the *transaction processed
     callback* to the address shown under the form.
   - **Fawry** (pay at Fawry): the merchant code and the secure key (a secret), and how long a reference stays valid.
     Ask Fawry to send the *server notification (v2)* to the address shown.
2. **Issue a charge**: a title in English and Arabic, the amount in EGP, the due date, and the villas (`all`, or villa
   ids separated by commas). Each villa gets its own charge, and its residents see it under **Payments**.
3. The resident presses **Pay by card or wallet** (Paymob's own page opens) or **Pay at Fawry** (the app shows a
   reference number to pay at any Fawry outlet, bank app or wallet). A charge becomes **paid** only when the
   gateway's signed callback arrives with the same amount; the resident gets a notification and can download a
   receipt (English or Arabic).
4. **Record a payment** for cash or a bank transfer at the office (say how it was paid), or **Cancel** a charge
   issued by mistake.

The list shows what is due and paid. A gateway payment whose amount does not match the charge is shown in red and does
not mark it paid: check it in the gateway's dashboard. Refunds are made in the gateway's dashboard.

> Note: a new server takes **test payments only**: Paymob test keys and Fawry's staging server. Live payments need
> `OPCARE_PAYMENTS_LIVE=1` in the server's environment (`deploy/.env`), set by Opcare once the association's gateway
> accounts are live.

## Utility bills from the meters

When the compound resells electricity, water or gas to the villas, the platform prepares each month's bills from the
villa meters (**Admin → Residents → Fees and payments → Utility bills from the meters**).

1. **The tariff**, per utility: the price bands (`50:0.68, 100:0.78, *:1.55` means the first 50 kWh at 0.68 EGP, the
   next 50 at 0.78, the rest at 1.55), charged **progressively** (each band at its price) or **whole** (all the month's
   use at the price of the band it falls in), and a fixed monthly fee. Set how many days after issuing a bill is due.
2. **The draft**: on the 1st of each month (or with **Prepare from the meters** for a chosen month) every villa gets a
   line per utility: the last reading before the month, the last reading in it, the use and the amount.
3. **The checks**: a meter that went backwards (replaced or reset), no readings in the month, no meter, or a use more
   than 3 times the compound's median. **Correct** a line by typing the month's use, or leave the villa out, always with
   the reason; a meter that went backwards must be corrected or left out before issuing. A new draft for the same month
   keeps the corrections.
4. **Issue the bills** (from the 1st of the next month): each villa gets one charge, *Utilities, <month>*, with its
   meters, and the residents see it under **Payments** and pay it like any charge. Issued bills are not changed;
   cancel a charge to correct it.

## Recurring charges, reminders and collections

- **Recurring charges**: a title, an amount, the villas (`all` or a list), the day of the month it is issued (1–28)
  and how many days later it is due. It is issued once a month, on that day; *Pause* stops it until *Resume*.
- **Reminders**: residents with a charge still due get a notification 3 days before the due date, on the day, and 7
  days after, each once (and an SMS too if you tick it and the SMS channel is set up). Paid charges are not reminded.
- **Collections**: for the months you choose, what was issued and paid, the collection rate, the split between
  one-off, recurring and utility charges, how it was paid (Paymob, Fawry, office), what is still owed by days past due
  (current, 1–30, 31–60, 61–90, over 90) and the villas that owe most. **Excel for the accountant** downloads the same
  as a workbook with three sheets: *Summary*, *Owing* and *Charges* (every charge, filterable).

## The board's view

**Board** (a tab of its own) gives the owners' association board its compound month by month. Anyone with a role on
the site sees it, including the association's own people when the compound is a customer; admins of the site also set
it up.

- **Figures at the top**: collected this month and this year, owed today, net this year, requests within the service level.
- **Budget against actual**: per category, the month and the year so far, with *better (+) / worse (−)*. Income is
  what residents paid in the month (service charges and fees; utility bills). Electricity, water and gas bought are
  the utility's bills for the **supply meters** (entered under **Energy**, or made by the meters' utility). The other
  expenses are those the association records here (maintenance, security, cleaning, staff, other).
- **Utility losses**: what the compound bought (the supply meters' bills whose reading period ends in the month)
  against what it billed the villas (the month's issued utility bills). The difference is network loss, theft,
  common areas or meters not read; a supply meter that also feeds pumps, the clubhouse or street lighting shows those
  too.
- **Residents' requests**: received and done in the month, the median time to close, the share within the
  association's service level (hours) and those open past it now.
- **Board pack**: the same as a PDF in English or Arabic, for the board's monthly meeting.

To set it up (admins): the service level and the supply meters per utility, the year's budget (a yearly amount per
category, spread over the months), and the expenses as they come.
