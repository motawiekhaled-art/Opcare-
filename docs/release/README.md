# Releases

| Version | Notes |
|---|---|
| 1.0.0 | [1.0.0.md](1.0.0.md) |

## Once: Opcare's release key (Khaled)

The update feeds and offline update files are signed with Opcare's release key ([support policy](support-policy.md)).

1. On your own computer: `python tools/release/opcare_release.py keygen --out ~/opcare-keys/opcare-release-1.pem`.
   Keep the `.pem` offline and backed up; never commit it.
2. Put the printed public key into `platform/daq_platform/release_keys.py` **and** `deploy/updater.py` as
   `"opcare-release-1": ("<key>", "production")` (a pull request; a test checks the two are equal).
3. GitHub → Settings → Secrets and variables → Actions → *New repository secret* `OPCARE_RELEASE_KEY` with the content of
   the `.pem`. (Or keep it offline and sign each release's feed yourself with `opcare_release.py feed --key …`.)

A publishing run of the Release workflow stops if the secret is missing, or if the key it signs with is not a
production key in both tables (`opcare_release.py check-keys`): sites must be able to verify every release.

## Making a release (Khaled)

1. Merge the release's pull request into `main`; CI is green.
2. Check `VERSION` and `docs/release/<version>.md`.
3. Run `python tools/security/check_repo_settings.py` (branch protection; IEC 62443-4-1 SM-7).
4. GitHub → Actions → **Release** → *Run workflow* on `main` with **publish** ticked. Or push the tag `v<version>`.
5. The workflow builds the images (amd64 and arm64), the offline media, the Windows bundle and the SBOM; signs the
   images and `SHA256SUMS` with Sigstore (keyless); signs the channel's update feed (`opcare-<v>-stable-feed.json`, or
   `-preview-` for a release candidate) and the offline update file (`opcare-update-<v>.tar`) with Opcare's release
   key; and creates the GitHub release and the tag.
6. The images go to GitHub Container Registry as private packages, like the repository. Customers install from the
   offline media or the Windows bundle; for Kubernetes, give the customer or partner a read token, or make the
   packages public in the package settings.
7. Publish the feed: on Opcare's support desk, Admin → Remote support → **Release feeds** → *Publish the feed* with
   the release's feed file; commit the same file to `docs/release/feeds/<channel>.json` (the next release adds to it).
   Sites learn of it at their next heartbeat.

Channels, version numbers and how long each release is fixed: [support-policy.md](support-policy.md).

## Version rules

`VERSION` and `platform/daq_platform/__init__.py` hold the version; `platform/tests/test_release.py` checks that every
place that names it (images, chart, installers, offline media) agrees. The upgrade check runs from the pilot sites'
build and from main on every change, so a release never needs a manual database step.
