# Licences

One licence file per installation, signed by Opcare. It works on all four targets, offline. Where the site has
internet it renews itself online.

## What a licence holds

- **Sites, each with a tag tier:** 1k, 5k, 20k, 100k or unlimited. A site entry names a site (`gc=20k`), or gives a
  number of further sites (`2x5k`: any two more sites of 5,000 tags each). A site's tags are those its sources
  publish; calculated tags are free.
- **Add-ons:**

  | Add-on | Feature |
  |---|---|
  | `analytics` | anomaly detection and forecasting |
  | `predictive` | predictive maintenance |
  | `assistant` | operations assistant |
  | `sso` | single sign-on |
  | `multisite` | customers |

  Add-ons not in the licence are off.
- **Validity:** start date, end date, and the grace days (30).
- **Optional:**
  - the installation id, which binds the licence to one installation (shown under Admin → Licence);
  - the online renewal address.

## When the installation goes beyond its licence

| State | When | What happens |
|---|---|---|
| ok | inside the licence | — |
| warning | the licence ends within 30 days, or a site uses 90 % of its tier | a banner for Opcare's staff |
| grace | more sites or tags than licensed, expired, another installation, the evaluation over | banner, audit; **everything works** for 30 days |
| restricted | after the grace | no new sources, no adding points or enabling sources; unlicensed add-ons stop. **Data collection, viewing, alarms, notifications and control never stop** |

Fixing the cause clears the problem: for example, a bigger licence, or removing a source.

**Customers never see Opcare's licence.** Only Opcare's staff get the banner and the Admin → Licence panel.

**No licence installed:** a 60-day evaluation runs from the first start, with 2 sites of 5k tags and all add-ons.

## Issuing (Opcare)

```bash
python tools/licensing/opcare_licence.py keygen --out ~/opcare-keys/opcare-1.pem      # once; keep it offline
#   put the printed public key in platform/daq_platform/licence_keys.py as "opcare-1": (<key>, "production")
python tools/licensing/opcare_licence.py issue --key ~/opcare-keys/opcare-1.pem --key-id opcare-1 \
    --id OPC-2027-0042 --customer "Zq Developments" --until 2027-12-31 --site zqa=20k --any-sites 2x5k \
    --add-on analytics --add-on sso --installation <id> --deployment on-premise \
    --renewal-url https://licences.opcareservices.com/api/licence/renew --out zq-2027.opcare-licence
```

**Keys and checking:**
- Signatures are Ed25519 over the licence's canonical JSON. A changed file, or one signed by an unknown key, is
  refused.
- The **development key** (`tools/licensing/development-signing-key.pem`, in this repository) is for tests and
  demos. Its licences say "Development licence — not for customer use", and none may run longer than 90 days.

**Installing:**
- Admin → Licence → Install a licence file.
- `deploy/setup.py licence <file>` on a Linux server.
- `-Licence <file>` on Windows.
- `--set-file licence.file=<file>` in Helm.
- `OPCARE_LICENCE_FILE` for any target.

**Online renewal (both modes).** When a licence names a renewal address, the platform asks Opcare's licence server
every few days (`renewal.every_days`) for a newer issue of the same licence, and reports its usage (sites, tags,
add-ons in use).
- **The server** (`python -m daq_platform.licence_server`, or `licenceServer.enabled` in Helm) answers only someone
  who shows a signature of a licence it issued, and only for the bound installation. It holds no private key.
- **Forged answers** are refused by the signature check.
- **Without internet** nothing changes: the file keeps working to its end date.

## API

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/licence` | Opcare admin | state, licence, sites and tiers, add-ons, problems with days of grace left, renewal |
| `PUT /api/licence` | Opcare admin | install a licence file |
| `POST /api/licence/renew` | Opcare admin | ask the licence server now |
| `GET /api/me` | Opcare staff | `licence: {state, banner, development, evaluation}` |
