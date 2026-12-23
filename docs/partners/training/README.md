# Opcare training and certification

Three tracks, each with modules (chapters of the manuals), labs on the gated-community twin
(`pilots/gated-community`), and a certification exam in the platform (**Training** tab).

| Track | For | Modules | Labs | Exam | Certificate |
|---|---|---|---|---|---|
| **Certified operator** | operators, supervisors, technicians — customers' and partners' | 7 (about 6 hours) | O1–O3 | 20 questions, 30 minutes, pass at 80 % | 2 years |
| **Certified commissioning engineer** | partners' and customers' engineers | 8 (about 16 hours) | E1–E4 | 20 questions, 40 minutes, pass at 80 % | 2 years |
| **Certified connector developer** | developers, including Opcare's own (IEC 62443-4-1 SM-4) | 5 (about 12 hours) | D1–D2 | 16 questions, 30 minutes, pass at 80 % | 2 years |

The courses, labs and question banks live in `platform/daq_platform/exams/<track>.json`; every question names the
chapter that answers it, and a test checks that every chapter exists.

## How the exam works

- Each attempt draws its questions at random from the track's bank and shuffles the options.
- The time runs from the start; a paper that arrives late fails.
- The paper is graded on the server, once. The result shows the score and, per topic, the chapters to read again.
  The right answers are never shown, so the bank stays useful.
- After a failed attempt, the next one is possible after 24 hours.
- Every start and submission is in the audit log.

## Certificates

A pass gives a certificate valid for two years, signed with the installation's certificate key (Ed25519). The PDF
carries the verification address and its QR code. Anyone can check a certificate without signing in, at
`/verify/<certificate number>` or `GET /api/certificates/<number>/verify`. Opcare's staff can revoke a certificate
(with a reason); the check then says so.

For certificates that customers and other partners trust, issue them on Opcare's own platform, whose key is set with
`OPCARE_CERT_SIGNING_KEY` and kept like the licence key.

## Training records (IEC 62443-4-1 SM-4)

The attempts and certificates of Opcare's developers are the training records the secure development process asks
for: **Training → All certificates** (staff admins) lists them.
