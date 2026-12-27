# Public demo compound

The Opcare Gardens digital twin (300 villas, 17 sources, 11 protocols) with the platform, on the internet, for the
app stores' reviewers and for sales demonstrations.

| What | Where |
|---|---|
| Platform (staff) | `https://<domain>/` – user `admin`, password `DEMO_ADMIN_PASSWORD` |
| Residents' app | `https://<domain>/resident/`, or the store app with the address `https://<domain>` |
| Reviewer account | `DEMO_REVIEWER_EMAIL` / `DEMO_REVIEWER_PASSWORD` (sign in with e-mail and password), villa C-012 |
| Technician app | `https://<domain>/app/` |

What is on it: about 40 days of history; last month's utility bills issued to all villas; this month's service charge;
two notices; three residents. Payments go to the **demo payment page** (`/demo-pay/`), which says that no money moves:
*Pay (demo)* marks the charge paid through the same signed callback Paymob sends; a Fawry reference is "paid at an
outlet" by itself after 3 minutes (`DEMO_FAWRY_AFTER_S`).

Everything is kept in memory. At **03:30 Cairo time** the demo starts again from scratch, so whatever visitors change
is gone the next morning, and nothing anyone types is kept for long.

## Set up (once)

1. A small cloud server (2 vCPU, 4 GB RAM, Ubuntu with Docker) and a domain pointing at it, e.g. `demo.opcareservices.com`.
2. `git clone` the repository on it, `cp deploy/demo/.env.example deploy/demo/.env`, and set the domain and two long
   random passwords (`openssl rand -base64 24`).
3. `docker compose -f deploy/demo/docker-compose.yml --env-file deploy/demo/.env up -d --build`
4. After about 5 minutes, open `https://<domain>/` and sign in. `docker compose … logs -f demo` shows
   "demo compound ready".

To update: `git pull` and the same `up -d --build`. The reviewers' details go into `apps/residents/store/review-notes.md`'s text.
