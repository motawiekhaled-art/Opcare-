# Opcare Residents – notes for the stores' reviewers

The reviewers must be able to sign in. Before the first submission, Opcare sets up:

1. **The public demo compound** (`deploy/demo`, see its README) at, for example, `https://demo.opcareservices.com`:
   the Opcare Gardens twin with bills, notices and demo payment pages, fresh every night.
2. **The reviewer resident** it creates by itself: `DEMO_REVIEWER_EMAIL` with `DEMO_REVIEWER_PASSWORD` from the
   server's `deploy/demo/.env`, on villa C-012.

**Text for "App Review Information" / "App access":**

> Opcare Residents is the residents' app of gated compounds that run the Opcare platform; each compound has its own
> server. To review: open the app, type the compound address `https://demo.opcareservices.com`, then under "Or with
> e-mail and password" sign in with `reviewer@opcareservices.com` / `<password>`. Payments on the demo compound go
> to a demo payment page where no money moves and no card is asked for: "Pay by card or wallet" opens it, press
> "Pay (demo)"; "Pay at Fawry" shows a reference number that the demo marks paid after about 3 minutes. The demo
> starts again from scratch every night. Notifications: allow them under "Turn on alerts on this phone".
