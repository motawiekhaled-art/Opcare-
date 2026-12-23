# Release channels and support policy (1.x)

## Channels

| Channel | For | What it carries |
|---|---|---|
| **stable** | customers' sites (the default) | releases: 1.0.0, 1.0.1, 1.1.0 … |
| **preview** | pilot sites and partners who agree to it | everything in stable, plus release candidates (1.1.0-rc.1) a few weeks before the release |

An installation follows one channel (Admin → Updates). A preview site moves to the release when it comes out, like
any other site; it can go back to stable at any time.

## Versions

`major.minor.patch`. A **patch** (1.0.1) fixes problems and never changes how the platform is used. A **minor** (1.1.0)
adds features; everything that worked keeps working, configuration and data are kept, and the database updates
itself. A **major** (2.0.0) may change behaviour; its notes say what to do first, and 1.x keeps getting fixes for a
year after it.

## How long a version is fixed

Each **minor release gets security and critical fixes for 12 months** from the day it is published (its 1.x.y
patches). The feed carries the date for each release ("Fixes until" under Admin → Updates; the support desk sees each
site's date through remote support). After it, update to a supported 1.x: every 1.x upgrades from 1.0.0 directly
(the feed's "upgrades from" says if a release ever needs a stop on the way).

**Security fixes** are marked in the feed; installations raise the alarm **Security update available** until they
install it.

## What is signed

| What | Signed with | Checked by |
|---|---|---|
| Container images | Sigstore, keyless, by this repository's Release workflow | `deploy/release_verify.py image` |
| Files of the release (`SHA256SUMS`) | Sigstore, keyless | `deploy/release_verify.py blob`, `offline.py load` |
| Update feeds and offline update files | Opcare's release key (Ed25519, `platform/daq_platform/release_keys.py`) | the platform, and again by `deploy/updater.py` before it installs |

The feed pins every image by digest (`name@sha256:…`), so an installation runs exactly the image Opcare signed. A feed
older than one an installation has seen is refused. The development release key in this repository is trusted only
with `OPCARE_ALLOW_DEV_UPDATES=1` (tests, demos, the twin), never on a customer's server.
