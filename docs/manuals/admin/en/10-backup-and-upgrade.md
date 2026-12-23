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

## Upgrading

1. Read the release notes.
2. Take a backup.
3. Install the new version:

```bash
cd opcare && git fetch && git checkout v1.0.1
sudo docker compose -f deploy/docker-compose.yml up -d --build
```

Configuration, history, people and secrets are kept. The database schema updates itself at start. Edge gateways are
upgraded the same way, one at a time; they keep buffering while they restart.

Windows Server: run the new bundle's `install.ps1`; Kubernetes: `helm upgrade`.
