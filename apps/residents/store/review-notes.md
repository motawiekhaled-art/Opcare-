# Opcare Residents – notes for the stores' reviewers

The reviewers must be able to sign in. Before the first submission, Opcare sets up:

1. **A demo compound server** reachable from the internet over HTTPS, for example `https://demo.opcareservices.com`
   (the digital twin of Opcare Gardens, `python pilots/gated-community/run.py --history-days 40 --host 0.0.0.0` behind
   HTTPS), with payments in test mode.
2. **A reviewer resident** with e-mail and password (Admin → Residents → Add the resident, then *Invite*, and set the
   password from the invitation), on a villa with a bill, a pass and a notice.

**Text for "App Review Information" / "App access":**

> Opcare Residents is the residents' app of gated compounds that run the Opcare platform; each compound has its own
> server. To review: open the app, type the compound address `https://demo.opcareservices.com`, then under "Or with
> e-mail and password" sign in with `reviewer@opcareservices.com` / `<password>`. The demo compound's payments run in
> test mode: "Pay at Fawry" shows a reference number; "Pay by card or wallet" opens Paymob's test page (use the test
> card shown on that page or in our note below). Notifications: allow them under "Turn on alerts on this phone".

Add the test card from the Paymob account's own test-mode documentation to this note when submitting.
