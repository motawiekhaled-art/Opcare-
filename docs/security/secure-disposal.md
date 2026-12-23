# Secure disposal — removing an Opcare installation, a server or a gateway

When a platform server, an edge gateway or a whole installation is taken out of service, sold, returned or scrapped,
remove the data and the secrets so nobody can use them later (IEC 62443-4-1 SG-4; IEC 62443-3-3 SR 4.2).

## What holds sensitive data

| Where | What |
|---|---|
| The database (volume `opcare_db`, or the PostgreSQL server) | configuration, history, people, audit, work orders |
| `deploy/.env`, `deploy/secrets/`, `deploy/mosquitto/passwd` | passwords, the session secret, the broker accounts |
| Volume `opcare_devicesecrets` | devices' passwords, keys and certificates |
| Edge gateway volume `edgedata` and its bundle | buffered values, the gateway's broker password and the site CA |
| Backups and offline media copies | everything above |
| Windows Server: `C:\ProgramData\Opcare` | the same, as files |

## Steps

1. **Revoke first.** On the remaining platform: disable the gateway's broker account (or remove the gateway with
   `setup.py`), disable people who only used this installation, and change any device password the installation knew
   if the device stays in service.
2. **Keep what the law or contract requires.** Export the reports and audit the customer must keep, then hand them
   over.
3. **Stop and delete the data:**

```bash
sudo docker compose -f deploy/docker-compose.yml down -v      # removes the containers and their volumes
sudo rm -rf deploy/.env deploy/secrets deploy/mosquitto/passwd
```

   On a gateway: `sudo docker compose down -v` in its folder, then delete the folder and the bundle archive.
4. **Wipe the disk** when the computer leaves the customer's hands: an ATA/NVMe secure erase, the vendor's
   sanitise tool, or encryption-key destruction for encrypted disks; otherwise physical destruction. Deleting files is
   not enough on SSDs.
5. **Destroy the backups and media** made from this installation, or keep them only as long as required, encrypted.
6. **Record it:** what was disposed of, how, by whom and when; keep the record with the customer's asset register.

For Kubernetes: `helm uninstall`, delete the namespace's persistent volume claims and secrets, and the managed
database's snapshots.
