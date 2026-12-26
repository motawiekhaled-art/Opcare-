# Administrator

An administrator does everything an engineer does, and manages people, customers, partners, the licence and control.

## Add a person

1. Open **Admin** and press **Add user**.
2. Fill in **Full name**, **User name**, **E-mail** (optional) and the **Role**. For a customer's person, choose the **Customer** and give roles on their equipment.
3. Type a temporary password, or press **New random password**. Press **Create user**.
4. Give the person their user name and temporary password. They choose their own password at the first sign-in.

| Role | Can |
| --- | --- |
| viewer | see |
| operator | as viewer, and acknowledge, shelve, logbook, work orders |
| engineer | as operator, and configuration and approval of maintenance requests |
| admin | everything, including people, licence and security |

![Admin: adding a person](images/en/a-adduser.jpg)

## Change a role, reset a password, or remove a person

1. In **Admin → Users**, change the role in the person's row.
2. **Reset password** gives a new temporary password.
3. When someone leaves, press **Disable**: their sessions end at once and their history (who acknowledged what) stays. **Delete** only when the account was made by mistake.

## Add a customer

1. In **Admin**, press **Add customer** (needs the multi-site add-on).
2. Give the customer's name in English and Arabic and choose their sites.
3. Add their people with **Add user**, choosing the customer. A customer's people see only their own sites.
4. For single sign-on, open the customer and add a provider (OpenID Connect, SAML 2.0 or LDAP) with its group mapping.

## Install or renew the licence

1. Open **Admin**. The **Licence** panel shows the customer, validity, each site's tags against its tier, and the add-ons.
2. Press **Install a licence file** and choose the file Opcare sent. The panel updates at once.
3. A banner warns 30 days before the end, or when a site uses 90 % of its tier.

Data collection, alarms, notifications and control never stop, whatever the licence state.

![The licence panel](images/en/a-admin.jpg)

## Handle partners and licence requests (Opcare staff)

1. In **Admin → Licence**, press **Partners and licence requests**.
2. **Add partner**: name, tier (registered, certified or premier), country, and the customers it looks after. Add the partner's people.
3. Under **Licence requests**, make the licence offline with the production key, then press **Issue with file…**. The platform checks the file's signature before the partner can download it. **Refuse…** asks for a reason, which the partner sees.

![Partners and licence requests](images/en/a-partners.jpg)

## Grant control of equipment

1. Open **Control → Control grants**.
2. Choose the **Person**, then tick **May command**, **May approve**, or both.
3. Limit the grant to sites, sources or equipment, add a note, and press **Save the grant**.

Give control only on the customer's written request, and test every point on site with the plant's operator present.

![Control grants](images/en/a-grants.jpg)

## Watch the platform's own health

1. The platform raises its own alarms in **Alarms**: the data disk nearly full, audit records failing, an account locked after wrong passwords, an address blocked.
2. Treat them like equipment alarms: acknowledge, find the cause, fix it. For example, free disk space or shorten the history retention.
3. **Admin → Audit** lists who changed what and when.

## Keep backups

1. Back up the database and the secrets every night, and keep the copies off the server (administrator manual, chapter 10).
2. Restore a backup on another computer at handover, and once a year.

## Track the product launch (Gate 7)

1. Open **Reports → Product launch (Gate 7)**.
2. The four criteria show their state: the v1.0.0 release, the IEC 62443 audit, the first paying customer's licence, and two certified partners.
3. Under **Record the evidence**, enter the release address, the audit booking and the customer's licence file with its invoice reference. The partners criterion is counted from the data.
4. When all four pass, press Sign under Sign Gate 7.

![Product launch (Gate 7)](images/en/a-launch.jpg)

## Take a site live and follow Gate 8

1. Open **Acceptance → Commissioning**. When it says **Ready to go live**, press **Go live**. If a check cannot be finished, write the **Agreed exceptions** with the customer first.
2. Open **Acceptance → Gate 8**. Review **Week by week** with the customer every week.
3. On day 30, when every criterion is green, fill in **Sign Gate 8** with the name of the customer's representative who accepts, and press **Sign**.

## Set the logbook areas and their shifts

1. Open **Admin → Logbook areas** (an engineer or an administrator).
2. **Add an area** for each place that keeps a shift logbook: the control room, the gates, the workshop. Give its name in English and Arabic.
3. Choose a pattern (three 8-hour shifts, two 12-hour shifts, or a day shift from Saturday to Wednesday), or type the shifts: name, from, to and the days. A shift may run past midnight.
4. Press **Save**. The logbook, the handover drafts and Gate 9 follow these shifts from the next shift on.

## Close Phase 9 (Gate 9)

1. Open **Reports → Phase 9 done (Gate 9)**. Choose **The day** to judge, or leave it empty for the last 24 hours.
2. Four criteria come from that day's records: stored keys sealed, the portfolio kept up, residents served (requests picked up within 4 hours), and every AI draft decided by a person (each alarm burst triaged, a handover approved, nothing waiting more than 2 hours).
3. Two need evidence, recorded by their tools on a staging copy or the twin (they add throwaway residents and delete them):
   `python tools/loadtest/residents_load.py --url <platform> --admin-password-file <file> --setup --gate9` (300 residents at once), and
   `python security/pentest/run.py --url <platform> --password-file <file> --phase9 --gate9` (the security review of the new surfaces).
   Evidence counts for 30 days and only for the version that is running.
4. When all six pass, fill in **Sign Gate 9** and press **Sign**. **Report (English)** and **Report (Arabic)** give the PDF for the customer.

## Turn on remote support

1. Open **Admin → Remote support**.
2. Type **Opcare's support desk**, the **Site key id** and the **Site key** that Opcare gave you, tick **Send this site's health to Opcare**, press **Save**, then **Send now**.
3. When Opcare asks for a support bundle, press **Send the bundle**. It holds no passwords and no history.

## Install an update

1. Open **Admin → Updates**. It shows **This installation**, the number of **Updates** and **Fixes until**.
2. Press **Check now**. Each available release shows what it changes; *security* marks a release that fixes a security problem.
3. Read the **Release notes**, press **Install**, then **Install now**. The platform restarts on the new version within a few minutes; sign in again.
4. **Earlier updates** shows *Installed*, or *Rolled back* if the new version did not start (the server is then back on the previous version, with its data).

A server without internet: copy the update file Opcare sends into `deploy/updates/incoming`; it appears under **Offline update files**.
