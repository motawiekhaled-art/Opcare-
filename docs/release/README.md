# Releases

| Version | Notes |
|---|---|
| 1.0.0 | [1.0.0.md](1.0.0.md) |

## Making a release (Khaled)

1. Merge the release's pull request into `main`; CI is green.
2. Check `VERSION` and `docs/release/<version>.md`.
3. Run `python tools/security/check_repo_settings.py` (branch protection; IEC 62443-4-1 SM-7).
4. GitHub → Actions → **Release** → *Run workflow* on `main` with **publish** ticked. Or push the tag `v<version>`.
5. The workflow builds the images (amd64 and arm64), the offline media, the Windows bundle and the SBOM; signs the
   images and `SHA256SUMS` with Sigstore (keyless); and creates the GitHub release and the tag.
6. The images go to GitHub Container Registry as private packages, like the repository. Customers install from the
   offline media or the Windows bundle; for Kubernetes, give the customer or partner a read token, or make the
   packages public in the package settings.

## Version rules

`VERSION` and `platform/daq_platform/__init__.py` hold the version; `platform/tests/test_release.py` checks that every
place that names it (images, chart, installers, offline media) agrees. The upgrade check runs from the pilot sites'
build and from main on every change, so a release never needs a manual database step.
