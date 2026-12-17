# Gate 3: the customer accepts its monthly energy and carbon report

Gate 3 of the roadmap is passed when a customer accepts its monthly energy and carbon report. The platform records
the acceptance itself. Find it under Reports › **Report acceptance (Gate 3)**.

## How a report is sent for acceptance

- **Every month:** the report's definition names who accepts it, under *Who accepts it* in the report editor. Each
  report sent on schedule, or with *Send now*, asks those people.
- **Once:** open a report made (Reports › Reports made). Under **Ask for acceptance**, tick the people and press
  **Send for acceptance**. The links are shown once, so they can also be passed on by hand.

Each person gets a link by e-mail or WhatsApp: `https://<platform>/r/<token>`.

- The link is the key, so no account is needed.
- The page shows the report in the person's language (Arabic or English), with its PDF and Excel files.
- The person presses **Accept the report**, or writes what should be corrected and presses **Request corrections**.
- Only a hash of the link is stored.
- The answer, the comment, the time and the address it came from are kept and written to the audit log.

A report corrected and sent again makes a new request. Gate 3 is passed by the first monthly report with the energy
and carbon (Greenhouse gases) section that is accepted.

## Rehearsal on the twin

`pilots/gated-community/tests/test_gate3_rehearsal.py` runs the whole exchange:
1. The monthly carbon and ESG report goes to the developer's general manager.
2. He asks for corrections: a generator refill is missing.
3. The operator types the receipt in, and the report is sent again with Scope 1 higher by the hand-worked amount.
4. He accepts it, and Gate 3 is passed.

## At the real site

1. Agree with the customer which monthly report they accept, and who signs it off (one or more people).
2. Set *Who accepts it* on that report, and make sure the platform's public address is set (Alarms › Who is told ›
   Settings), so the links in the messages work.
3. On the 1st the report goes out. Check Reports › Report acceptance (Gate 3) for the answer.
4. A request for corrections arrives with a comment. Correct the data (a receipt, a meter, a factor version), then
   send the report again from its page.
5. When it is accepted, the Gate 3 page shows *Passed*, with who accepted it and when. Note it on the roadmap.
