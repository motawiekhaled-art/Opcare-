"""300 residents at once (Gate 9): sign in that many residents and have them use the residents' app together, the way
a compound's residents would on a Friday evening, and measure it.

Each virtual resident has its own connection (a phone) and session. They sign in over 30 seconds (--ramp; a notice's
link reaching the compound, and a session then lasts 90 days), then all of them at the same moment make the same visit
several times: the home screen (me), the meters, alerts, notices, passes and requests, a visitor pass made and
then cancelled. It records the time of every answer and every error; the result is what Gate 9 asks for.

On a staging copy or the digital twin (never a live compound: it adds and removes residents), --setup adds the test
residents first (loadtest+NNN@example.invalid, one per villa), accepts their invitations with a password and, at the
end, deletes them again:

    python tools/loadtest/residents_load.py --url http://127.0.0.1:8080 --admin-password-file deploy/secrets/platform/admin_password \\
        --setup --residents 300 --gate9

--gate9 records the result as Gate 9's load evidence (the server checks it against the residents it saw itself).
Only the Python standard library. Exit code 1 if the run does not meet Gate 9's targets.
"""
from __future__ import annotations

import argparse
import http.client
import json
import pathlib
import secrets
import statistics
import sys
import threading
import time
import urllib.parse

TARGET_RESIDENTS, TARGET_P95_MS, TARGET_SIGNIN_P95_MS = 300, 1000, 3000
VISIT = [("GET", "/api/resident/me"), ("GET", "/api/resident/meters"), ("GET", "/api/resident/alerts"), ("GET", "/api/resident/notices"),
         ("GET", "/api/resident/passes"), ("GET", "/api/resident/requests")]


class Client:
    """One keep-alive connection, like a resident's phone."""

    def __init__(self, base: str, timeout: float = 60):
        u = urllib.parse.urlsplit(base)
        self.https, self.host, self.port, self.timeout = u.scheme == "https", u.hostname, u.port or (443 if u.scheme == "https" else 80), timeout
        self.c = None

    def _conn(self):
        if self.c is None:
            if self.https:
                import ssl
                self.c = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=ssl._create_unverified_context())
            else:
                self.c = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self.c

    def call(self, method: str, path: str, token: str | None = None, body=None) -> tuple[int, object, float]:
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        for attempt in (0, 1):
            t0 = time.perf_counter()
            try:
                c = self._conn()
                c.request(method, path, body=data, headers=h)
                r = c.getresponse()
                raw = r.read()
                ms = (time.perf_counter() - t0) * 1000
                try:
                    return r.status, json.loads(raw) if raw else None, ms
                except ValueError:
                    return r.status, raw[:200].decode("utf-8", "replace"), ms
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError):
                self.close()                       # the server closed an idle keep-alive connection: one new connection
                if attempt:
                    raise
        raise RuntimeError("unreachable")

    def close(self):
        if self.c is not None:
            self.c.close()
            self.c = None


def admin_token(base: str, user: str, password: str) -> str:
    st, r, _ = Client(base).call("POST", "/api/login", body={"username": user, "password": password})
    if st != 200:
        raise SystemExit(f"admin sign-in: {st} {r}")
    return r["token"]


def villas(base: str, token: str, n: int) -> list[str]:
    st, r, _ = Client(base).call("GET", "/api/assets", token)
    if st != 200:
        raise SystemExit(f"assets: {st} {r}")
    items = r["assets"] if isinstance(r, dict) else r
    out = [a["asset_id"] for a in items if a.get("template") == "villa"]
    if len(out) < 1:
        raise SystemExit("no villa: --setup needs a compound set up from the buildings/compound pack")
    return [out[i % len(out)] for i in range(n)]


def setup(base: str, token: str, n: int, log=print) -> list[dict]:
    """Add n test residents, invite each and accept the invitation with a password (staging or twin only)."""
    vs = villas(base, token, n)
    tag = secrets.token_hex(3)
    rows = ["villa,name,phone,email,language"] + [f"{v},Load test {i:03d},,loadtest+{tag}-{i:03d}@example.invalid,{'ar' if i % 2 else 'en'}"
                                                   for i, v in enumerate(vs)]
    c = Client(base)
    st, r, _ = c.call("POST", "/api/residents/import", token, {"csv": "\n".join(rows)})
    if st != 200 or r.get("failed"):
        raise SystemExit(f"importing the test residents: {st} {r}")
    st, r, _ = c.call("GET", "/api/residents", token)
    mine = [x for x in r["residents"] if (x.get("email") or "").startswith(f"loadtest+{tag}-")]
    accounts = []
    for x in mine:
        st, inv, _ = c.call("POST", f"/api/residents/{x['resident_id']}/invite", token)
        link = (inv or {}).get("link") if st == 200 else None
        if not link:
            raise SystemExit("the invitation link is e-mailed, not returned: run --setup on a staging copy without a public address, "
                             "or give --accounts with residents who already have a password")
        pw = "Lt-" + secrets.token_urlsafe(10) + "7"
        st, res, _ = c.call("POST", "/api/resident/invite", None, {"token": link.split("#invite=", 1)[1], "password": pw})
        if st != 200:
            raise SystemExit(f"accepting the invitation of {x['email']}: {st} {res}")
        accounts.append({"resident_id": x["resident_id"], "email": x["email"], "password": pw})
    log(f"set up {len(accounts)} test residents")
    return accounts


def cleanup(base: str, token: str, accounts: list[dict], log=print) -> None:
    c = Client(base)
    for a in accounts:
        c.call("DELETE", f"/api/residents/{a['resident_id']}", token)
    log(f"deleted {len(accounts)} test residents")


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return round(v[min(len(v) - 1, max(0, int(round(p / 100 * len(v) + 0.5)) - 1))], 1)


def run(base: str, accounts: list[dict], rounds: int = 3, ramp_s: float = 30, log=print) -> dict:
    """The accounts sign in over `ramp_s` seconds (residents follow a notice's link, they do not all press the button
    in the same second; a session then lasts 90 days), then all of them use the app at the same moment, `rounds`
    visits each; the measures Gate 9 asks for."""
    n = len(accounts)
    gate = threading.Barrier(n)
    lock = threading.Lock()
    times: list[float] = []
    by_path: dict[str, list[float]] = {}
    signins: list[float] = []
    errors: list[str] = []

    t_start = time.monotonic()

    def resident(i, a):
        c = Client(base)
        tok = None
        try:
            time.sleep(max(0.0, t_start + ramp_s * i / max(1, n) - time.monotonic()))
            st, r, ms = c.call("POST", "/api/resident/login/password", None, {"email": a["email"], "password": a["password"]})
            with lock:
                signins.append(ms)
                if st != 200:
                    errors.append(f"sign-in {st}")
            tok = r["token"] if st == 200 else None
            gate.wait(ramp_s + 300)                                  # all together from here
            if tok is None:
                return
            for _ in range(rounds):
                for method, path in VISIT:
                    st, _, ms = c.call(method, path, tok)
                    with lock:
                        times.append(ms)
                        by_path.setdefault(path, []).append(ms)
                        if st != 200:
                            errors.append(f"{path} {st}")
                st, p, ms = c.call("POST", "/api/resident/passes", tok, {"visitor": "Load test visitor", "hours": 2})
                with lock:
                    times.append(ms)
                    by_path.setdefault("POST /api/resident/passes", []).append(ms)
                    if st != 201:
                        errors.append(f"pass {st} {p}")
                if st == 201:
                    st, _, ms = c.call("DELETE", f"/api/resident/passes/{p['code']}", tok)
                    with lock:
                        times.append(ms)
                        if st not in (200, 204):
                            errors.append(f"cancel pass {st}")
            c.call("POST", "/api/resident/logout", tok)
        except Exception as e:                                       # noqa: BLE001 — every failure counts as an error
            with lock:
                errors.append(f"{type(e).__name__}: {e}"[:120])
        finally:
            c.close()

    threads = [threading.Thread(target=resident, args=(i, a), daemon=True) for i, a in enumerate(accounts)]
    started = int(time.time() * 1000)
    for t in threads:
        t.start()
    for t in threads:
        t.join(1800)
    ended = int(time.time() * 1000)
    out = {"residents": n, "concurrency": n, "signins": len(signins), "requests": len(times) + len(signins), "errors": len(errors),
           "p95_ms": pct(times, 95), "p99_ms": pct(times, 99), "median_ms": round(statistics.median(times), 1) if times else 0.0,
           "signin_p95_ms": pct(signins, 95), "started_ms": started, "ended_ms": ended, "rounds": rounds, "ramp_s": ramp_s,
           "tool": "tools/loadtest/residents_load.py", "error_samples": sorted(set(errors))[:10],
           "p95_by_screen_ms": {k: pct(v, 95) for k, v in sorted(by_path.items())}}
    log(f"{n} residents at once: {out['requests']:,} requests in {(ended - started) / 1000:.1f} s, {len(errors)} errors; "
        f"answers 95 % within {out['p95_ms']} ms (99 % {out['p99_ms']} ms, median {out['median_ms']} ms); sign-ins 95 % within {out['signin_p95_ms']} ms")
    log("95 % by screen: " + ", ".join(f"{k.rsplit('/', 1)[-1]} {v} ms" for k, v in out["p95_by_screen_ms"].items()))
    return out


def meets(r: dict) -> bool:
    return (r["concurrency"] >= TARGET_RESIDENTS and r["errors"] == 0 and r["p95_ms"] <= TARGET_P95_MS and r["signin_p95_ms"] <= TARGET_SIGNIN_P95_MS)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--admin-user", default="admin")
    ap.add_argument("--admin-password-file")
    ap.add_argument("--residents", type=int, default=TARGET_RESIDENTS)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--ramp", type=float, default=30, help="seconds over which the residents sign in (default 30)")
    ap.add_argument("--setup", action="store_true", help="add the test residents first and delete them at the end (staging or twin only)")
    ap.add_argument("--accounts", help="a JSON file of [{email, password}] instead of --setup")
    ap.add_argument("--gate9", action="store_true", help="record the result as Gate 9's load evidence")
    ap.add_argument("--out", help="write the result as JSON here")
    a = ap.parse_args(argv)
    token = None
    if a.setup or a.gate9:
        if not a.admin_password_file:
            ap.error("--admin-password-file is needed for --setup and --gate9")
        token = admin_token(a.url, a.admin_user, pathlib.Path(a.admin_password_file).read_text().strip())
    if a.setup:
        accounts = setup(a.url, token, a.residents)
    elif a.accounts:
        accounts = json.loads(pathlib.Path(a.accounts).read_text())[: a.residents]
    else:
        ap.error("--setup or --accounts")
    try:
        res = run(a.url, accounts, a.rounds, a.ramp)
    finally:
        if a.setup:
            cleanup(a.url, token, accounts)
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(res, indent=1))
    if a.gate9:
        st, r, _ = Client(a.url).call("POST", "/api/gate9/evidence", token, {"kind": "load", **res})
        crit = next((c for c in (r or {}).get("criteria", []) if c["id"] == "load"), None) if st == 200 else None
        print(f"Gate 9 load evidence: {st} · {crit['detail'] if crit else r}")
    ok = meets(res)
    print("meets Gate 9's targets" if ok else "does NOT meet Gate 9's targets", f"({TARGET_RESIDENTS} at once, no errors, 95 % within {TARGET_P95_MS} ms, sign-ins within {TARGET_SIGNIN_P95_MS} ms)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
