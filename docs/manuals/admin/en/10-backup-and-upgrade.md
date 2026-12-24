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

> Warning: a backup you have never restored is not a backup. Restore once on another computer at handover, and
> once a year.

## Restoring

On a new computer: copy the repository at the same version, unpack the secrets archive into `deploy/`, start it
(`up -d`), restore the dump into the database (`pg_restore -U opcare -d opcare --clean`), and unpack the device
secrets into the `opcare_devicesecrets` volume.

## Updating (Admin → Updates)

Opcare publishes signed releases on two channels: **stable** (the default) and **preview** (release candidates for
pilot sites and partners). Each minor release gets security fixes for 12 months ("Fixes until" on the page).

**Once, on the server:** `sudo python3 deploy/updater.py install` (it copies itself to `/usr/local/lib/opcare/`; run it
again after an update that changes `deploy/updater.py`). It runs every minute (a systemd timer) and does the
work the platform must not do itself: Docker, the backup, the restart. The server needs to reach Opcare's images: give
it a read token once (`sudo docker login ghcr.io`), or use offline update files.

**Each update:**

1. **Admin → Updates** shows the version this server runs and the releases available on its channel, with what each
   changes. It checks every 6 hours, through remote support or the **Feed address**; press **Check now** to check at
   once. A release that fixes a security problem is marked *security* and raises the alarm *Security update
   available*.
2. Read the release notes, then press **Install** and **Install now**.
3. Within a minute the updater checks the release is Opcare's (its own copy of Opcare's keys), backs up the database
   and the secrets into its own folder `/var/lib/opcare-updater/backups/` (root only), gets the images by digest,
   restarts the platform on the new version
   and waits for it to be healthy. Sign in again after the restart.
4. If the new version does not come up within 5 minutes, the updater goes back to the previous version and restores
   the backup. **Earlier updates** shows *Installed*, *Rolled back* or *Refused* with the reason; the audit trail
   records who installed what.

**The channel** is the server's decision, not only the page's: the updater installs previews only when
`deploy/.env` (root's file) says `OPCARE_UPDATE_CHANNEL=preview`. It never installs a release older than the one
running, nor one from a feed older than the last it used.

**If a roll back reports that the database restore failed**, the platform is on the previous version but its database
needs restoring by hand from the dump named in **Earlier updates** (in `/var/lib/opcare-updater/backups/`), as in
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
