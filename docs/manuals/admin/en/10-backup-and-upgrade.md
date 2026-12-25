# Backup and upgrade

## What to back up

1. The **database**: configuration, history, people, alarms, work orders.
2. The **secrets**: `deploy/.env`, `deploy/secrets`, the broker's password file.
3. The **device secrets**: the passwords and certificates of the sources (the `opcare_devicesecrets` volume).

```bash
sudo docker compose -f deploy/docker-compose.yml exec -T db pg_dump -U opcare -Fc opcare > opcare-$(date +%F).dump
sudo tar czf opcare-secrets-$(date +%F).tgz deploy/.env deploy/secrets deploy/mosquitto/passwd
sudo docker run --rm -v opcare_devicesecrets:/s -v "$PWD":/b alpine tar czf /b/opcare-device-secrets-$(date +%F).tgz -C /s .
```

Run it every night (cron or the site's backup system), keep copies **off the server**, and keep the secrets
archives as carefully as passwords.

> Warning: a backup you have never restored is not a backup. Run the restore drill at handover, after each upgrade
> and once a quarter, and restore once a year on another computer.

**The restore drill** proves the backup restores, without touching the live database:

```bash
sudo python3 deploy/restore_drill.py
```

It takes a fresh backup, restores it into a scratch database (`opcare_drill`), checks the schema version and that
the people, equipment, audit trail, alarm journal and readings are all there, then drops the scratch database. It
prints PASSED or what is missing, and keeps a report in `/var/lib/opcare-updater/drills/`. `--dump FILE` tries an
existing dump instead, such as a nightly one.

The secrets archive includes `deploy/secrets/platform/data_key`. Without it, the site keys kept encrypted in the
database cannot be read on a new computer, and remote support must be given new keys.

## Restoring

On a new computer: copy the repository at the same version, unpack the secrets archive into `deploy/`, start it
(`up -d`), restore the dump into the database (`pg_restore -U opcare -d opcare --clean`), and unpack the device
secrets into the `opcare_devicesecrets` volume.

## Updating (Admin → Updates)

Opcare publishes signed releases on two channels: **stable** (the default) and **preview** (release candidates for
pilot sites and partners). Each minor release gets security fixes for 12 months ("Fixes until" on the page).

**Once, on the server:** `sudo python3 deploy/updater.py install` (it copies itself to `/usr/local/lib/opcare/`; run it
again after an update that changes `deploy/updater.py`). It runs every minute (a systemd timer) and does the
work the platform must not do itself: Docker, the backup, the restart.

**Where updates come from:** customer servers take Opcare's signed **offline update files** only
(`OPCARE_UPDATE_SOURCE=offline` in `deploy/.env`, the default). The Updates page still shows the releases on your
channel, with *Ask Opcare for the offline update file* in place of **Install**. Only a server that Opcare has given a
read token for its images (`sudo docker login ghcr.io`) sets `OPCARE_UPDATE_SOURCE=online` and installs from the page
directly.

**Each update:**

1. **Admin → Updates** shows the version this server runs and the releases available on its channel, with what each
   changes. It checks every 6 hours, through remote support or the **Feed address**; press **Check now** to check at
   once. A release that fixes a security problem is marked *security* and raises the alarm *Security update
   available*.
2. Read the release notes. Put the release's `opcare-update-<version>.tar` from Opcare into
   `deploy/updates/incoming/` (see *A server without internet* below), then press **Install** and **Install now** on it
   (an online server: **Install** next to the release).
3. Within a minute the updater checks the release is Opcare's (its own copy of Opcare's keys), backs up the database
   and the secrets into its own folder `/var/lib/opcare-updater/backups/` (root only), gets the images by digest,
   restarts the platform on the new version
   and waits for it to be healthy. Sign in again after the restart.
4. If the new version does not come up within 5 minutes, the updater goes back to the previous version. If the new
   version had already changed the database, the updater restores the backup into a separate database and swaps it in
   only once the restore has worked. It keeps the database it replaced as `opcare_failed_<date and time>` for you to
   drop when you no longer need it (`DROP DATABASE opcare_failed_…`). If the database was not changed, it is kept
   as it is and nothing is restored. **Earlier updates** shows *Installed*, *Rolled back* or *Refused* with the reason; the audit trail
   records who installed what.

**The channel** is the server's decision: `OPCARE_UPDATE_CHANNEL` in `deploy/.env` (root's file), `stable` unless it
says `preview`. The Updates page shows it and cannot change it. To change it, edit the line and run
`docker compose up -d`. The updater never installs a release older than the one running, and never uses a feed older
than the newest it has seen.

**If a roll back reports that the database restore failed**, the platform is on the previous version and its database
was left as the new version left it (the updater never drops it before a restore has worked). It needs restoring by
hand from the dump named in **Earlier updates** (in `/var/lib/opcare-updater/backups/`), as in
"Restoring" above.

**A server without internet:** copy the release's `opcare-update-<version>.tar` (from Opcare, on a USB disk) into
`deploy/updates/incoming/`. It appears under **Offline update files**, checked (signature and contents); press
**Install**.

**Without the updater** (by hand), on Windows Server or Kubernetes: take a backup, then

```bash
sudo sed -i 's/^OPCARE_VERSION=.*/OPCARE_VERSION=1.0.1/' deploy/.env
sudo docker compose -f deploy/docker-compose.yml up -d --no-build
```

Windows Server: run the new bundle's `install.ps1`; Kubernetes: `helm upgrade`. Configuration, history, people and
secrets are kept; the database schema updates itself at start. Edge gateways are upgraded the same way, one at a time;
they keep buffering while they restart.
