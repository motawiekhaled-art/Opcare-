"""Scale test of multi-site operation (roadmap step 7.1): 50 sites x 20,000 tags = 1 million tags, one customer per
site, each with its own people and roles on assets. Runs the platform in-process with a real HTTP server.

    python tools/scale/scale_test.py                                   # full scale (a VM: 4+ cores, 8+ GB)
    python tools/scale/scale_test.py --sites 5 --tags-per-site 2000    # the reduced run CI makes
    python tools/scale/scale_test.py --db postgresql://opcare:...@localhost/opcare

It measures
  * ingest: every tag's value once through the platform (the bus, the store, the live stream, alarms), values/s
  * the API a customer's people use, as each sampled tenant's viewer and pump-room operator: me, tags, values of
    100 tags, a tag's history, alarms, the alarm summary, the asset tree, the asset detail; and staff's tags/values
  * isolation: each sampled tenant gets exactly its own tags, values, alarms and assets and nothing of the others
  * the tenant scope: how long reading the asset tree and tag bindings takes, the process's memory

Verdict (all must hold): every tag ingested; customer API p95 <= --p95-ms (1000) and max <= 5 x that; zero
isolation leaks; scope refresh <= --scope-s (10). Writes <out>/scale-report.md and .json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import random
import resource
import statistics
import sys
import tempfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

PW = "Scale-test-2026!"
AREAS = 10
TAGS_PER_EQUIPMENT = 10


def http(method, url, token=None, body=None, timeout=120):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None, len(raw)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, json.loads(raw) if raw else None, len(raw)


def site_id(i: int) -> str:
    return f"s{i:02d}"


def tag_ids(i: int, n: int) -> list[str]:
    s = site_id(i)
    return [f"{s}.a{(k // (n // AREAS or 1)) % AREAS}.e{k // TAGS_PER_EQUIPMENT:05d}.v{k % TAGS_PER_EQUIPMENT}" for k in range(n)]


def build(store, sites: int, per_site: int, bound: float) -> dict:
    """Sites, sources, tags and asset trees straight into the store (bulk), as an import would."""
    t0 = time.perf_counter()
    now = int(time.time() * 1000)
    for i in range(sites):
        s = site_id(i)
        store._x("INSERT INTO sites (site_id, name) VALUES (?, ?) ON CONFLICT (site_id) DO NOTHING", (s, f"Site {i}"))
        store._x("""INSERT INTO sources (source_id, site_id, type, name, enabled, revision, config, updated_ms, updated_by)
                    VALUES (?, ?, 'modbus', ?, ?, 1, {J}, ?, 'scale') ON CONFLICT (source_id) DO NOTHING""",
                 (f"{s}-plc", s, f"PLC {s}", True, json.dumps({"source_id": f"{s}-plc", "site": s, "points": []}), now))
        tags = tag_ids(i, per_site)
        store._x("INSERT INTO tags (tag_id, source_id, site_id, data_type, unit, name) VALUES (?, ?, ?, 'float', NULL, NULL) ON CONFLICT (tag_id) DO NOTHING",
                 many=[(t, f"{s}-plc", s) for t in tags])
        assets = [{"asset_id": s, "parent_id": None, "kind": "site", "name": f"Site {i}"}]
        assets += [{"asset_id": f"{s}-a{a}", "parent_id": s, "kind": "area", "name": f"Area {a} of site {i}"} for a in range(AREAS)]
        n_eq = int(per_site * bound) // TAGS_PER_EQUIPMENT
        bindings = {}
        for e in range(n_eq):
            first = e * TAGS_PER_EQUIPMENT
            area = tags[first].split(".")[1][1:]
            aid = f"{s}-e{e:05d}"
            assets.append({"asset_id": aid, "parent_id": f"{s}-a{area}", "kind": "equipment", "name": f"Equipment {e}"})
            bindings[aid] = [{"role": f"v{k}", "tag_id": tags[first + k]} for k in range(TAGS_PER_EQUIPMENT)]
        store.save_assets(assets, "scale", bindings, [])
    return {"seconds": round(time.perf_counter() - t0, 1)}


async def main(a) -> int:
    from daq_platform.accounts import Accounts
    from daq_platform.api import create_app
    from daq_platform.bus import InMemoryBus
    from opcare_connector_sdk import SchemaValidator
    from opcare_connector_sdk.testing import find_schemas
    from daq_platform.services import Platform
    from daq_platform.store import Store
    from daq_platform.tenancy import ALL
    import uvicorn

    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp())
    db = a.db or f"sqlite:///{tmp / 'scale.db'}"
    total = a.sites * a.tags_per_site
    print(f"scale test: {a.sites} sites x {a.tags_per_site:,} tags = {total:,} tags, {db.split('://')[0]}", flush=True)
    store = Store(db)
    res: dict = {"sites": a.sites, "tags_per_site": a.tags_per_site, "tags": total, "bound_share": a.bound, "db": db.split("://")[0],
                 "cpus": os.cpu_count()}
    res["build"] = await asyncio.to_thread(build, store, a.sites, a.tags_per_site, a.bound)
    print(f"  built in {res['build']['seconds']} s", flush=True)

    bus = InMemoryBus()
    platform = Platform(store, bus, SchemaValidator(find_schemas()), available_types=set(), secrets_dir=tmp)
    await platform.start()
    accounts = Accounts(store)
    await accounts.ensure_admin("admin", PW)
    for i in range(a.sites):                                    # a customer per site, with an admin, a viewer and a pump-room operator
        s = site_id(i)
        await platform.tenancy.save_tenant(f"c{i:02d}", {"name": f"Customer {i}", "sites": [s], "roots": [s]}, "scale")
        for u, roles in ((f"c{i:02d}-admin", [{"asset": "*", "role": "admin"}]), (f"c{i:02d}-view", [{"asset": "*", "role": "viewer"}]),
                         (f"c{i:02d}-op", [{"asset": f"{s}-a0", "role": "operator"}])):
            await accounts.create_user("scale", {"username": u, "name": u, "password": PW, "role": "viewer", "must_change_password": False})
            await platform.tenancy.set_access(u, f"c{i:02d}", roles, "scale", ALL)
    platform.tenancy.tree.invalidate()                      # measure a cold read of the tree and the bindings
    t0 = time.perf_counter()
    await store.run(platform.tenancy.tree.fresh)
    res["scope_refresh_s"] = round(time.perf_counter() - t0, 2)
    res["bindings"] = len(platform.tenancy.tree.bound)
    print(f"  scope refresh {res['scope_refresh_s']} s ({res['bindings']:,} bindings)", flush=True)
    for i in range(a.sites):                                    # an alarm rule per site, on its first equipment's first tag
        await platform.alarms.save_rule({"rule_id": f"hi-{i:02d}", "name": f"High {i}", "target": {"tag": tag_ids(i, a.tags_per_site)[0]},
                                         "condition": {"type": "high", "limit": 50}, "priority": "high"}, "scale")

    port = a.port
    server = uvicorn.Server(uvicorn.Config(create_app(platform, {}, accounts=accounts), host="127.0.0.1", port=port, log_level="error"))
    srv = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    base = f"http://127.0.0.1:{port}"

    # ---- ingest: every tag once
    t0 = time.perf_counter()
    before = platform.stats["values"]
    iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    seq = 0
    for i in range(a.sites):
        tags = tag_ids(i, a.tags_per_site)
        for k in range(0, len(tags), a.batch):
            seq += 1
            vals = [{"t": t, "v": (99.0 if j == 0 and k == 0 else round(random.uniform(0, 40), 2)), "q": 192, "ts": iso, "rx": iso}
                    for j, t in enumerate(tags[k:k + a.batch])]
            bus.publish(f"opcare/v1/{site_id(i)}/data/{site_id(i)}-plc", json.dumps({"spec": "1.0", "src": f"{site_id(i)}-plc", "boot": "scale", "seq": seq,
                                                                                    "values": vals}))
            if seq % 50 == 0:
                await asyncio.sleep(0)
    while platform.stats["values"] - before < total and time.perf_counter() - t0 < a.ingest_timeout_s:
        await asyncio.sleep(0.2)
    took = time.perf_counter() - t0
    got = platform.stats["values"] - before
    latest = (await store.run(store._q, "SELECT count(*) FROM latest"))[0][0]
    res["ingest"] = {"values": got, "seconds": round(took, 1), "values_per_s": round(got / took), "latest_rows": latest, "complete": latest >= total}
    print(f"  ingest {got:,} values in {took:.1f} s = {got / took:,.0f}/s; latest {latest:,}", flush=True)

    # ---- the API, as customers' people and as staff
    def login(u):
        st, r, _ = http("POST", base + "/api/login", body={"username": u, "password": PW})
        assert st == 200, r
        return r["token"]
    sample = sorted(random.Random(7).sample(range(a.sites), min(a.sample, a.sites)))
    lat: dict[str, list[float]] = {}
    leaks: list[str] = []
    sizes: dict[str, int] = {}

    def timed(name, method, path, token):
        t = time.perf_counter()
        st, body, n = http(method, base + path, token)
        lat.setdefault(name, []).append((time.perf_counter() - t) * 1000)
        sizes[name] = max(sizes.get(name, 0), n)
        return st, body

    def check_tenant(i):
        s = site_id(i)
        other = site_id((i + 1) % a.sites) if a.sites > 1 else None
        mine = tag_ids(i, a.tags_per_site)
        theirs = tag_ids((i + 1) % a.sites, a.tags_per_site) if other else []
        for role in ("view", "op"):
            tok = login(f"c{i:02d}-{role}")
            st, me = timed("me", "GET", "/api/me", tok)
            assert me["tenant"]["tenant_id"] == f"c{i:02d}", me
            st, tags = timed("tags (all of a site)", "GET", "/api/tags?limit=20000", tok)
            ids = {t["tag_id"] for t in tags}
            expect = set(mine) if role == "view" else {t for t in mine if platform.tenancy.tree.bound.get(t, "").startswith(f"{s}-e")
                                                       and platform.tenancy.tree.parent.get(platform.tenancy.tree.bound[t]) == f"{s}-a0"}
            if ids != expect:
                leaks.append(f"{s} {role}: tags {len(ids)} != {len(expect)}; foreign {len([t for t in ids if not t.startswith(s + '.')])}")
            pick = random.Random(i).sample(mine, 50) + (random.Random(i).sample(theirs, 50) if theirs else [])
            st, vals = timed("values of 100 tags", "GET", "/api/values?tags=" + ",".join(pick), tok)
            if any(not t.startswith(s + ".") for t in vals):
                leaks.append(f"{s} {role}: values of another site")
            st, h = timed("history of a tag (1 h)", "GET", f"/api/tags/{mine[0]}/history?minutes=60", tok)
            if theirs:
                st, h = timed("history of a tag (1 h)", "GET", f"/api/tags/{theirs[0]}/history?minutes=60", tok)
                if st != 404:
                    leaks.append(f"{s} {role}: history of another site's tag answered {st}")
            st, al = timed("alarms", "GET", "/api/alarms", tok)
            if any(not (x.get("tag_id") or "").startswith(s + ".") for x in al["alarms"]):
                leaks.append(f"{s} {role}: alarm of another site")
            if role == "view" and len(al["alarms"]) != 1:
                leaks.append(f"{s} view: {len(al['alarms'])} alarms, expected its 1")
            timed("alarm summary", "GET", "/api/alarms-summary", tok)
            st, tree = timed("asset tree", "GET", "/api/assets", tok)
            if any(not x["asset_id"].startswith(s) for x in tree["assets"]):
                leaks.append(f"{s} {role}: asset of another site")
            st, d = timed("asset detail", "GET", f"/api/assets/{s}-a0", tok)
            if other:
                st, d = timed("asset detail", "GET", f"/api/assets/{other}-a0", tok)
                if st != 404:
                    leaks.append(f"{s} {role}: another site's asset answered {st}")
    staff = await asyncio.to_thread(login, "admin")
    for i in sample:
        await asyncio.to_thread(check_tenant, i)
        st, _ = await asyncio.to_thread(timed, "staff: values of 100 tags", "GET", "/api/values?tags=" + ",".join(tag_ids(i, a.tags_per_site)[:100]), staff)
        st, _ = await asyncio.to_thread(timed, "staff: tags (search)", "GET", f"/api/tags?q={site_id(i)}.a1.&limit=2000", staff)
    res["api_ms"] = {k: {"n": len(v), "p50": round(statistics.median(v), 1), "p95": round(sorted(v)[max(0, int(len(v) * 0.95) - 1)], 1),
                         "max": round(max(v), 1), "largest_answer_kb": round(sizes[k] / 1024, 1)} for k, v in lat.items()}
    res["tenants_checked"] = len(sample)
    res["leaks"] = leaks
    res["rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    server.should_exit = True
    await asyncio.gather(srv, return_exceptions=True)
    await platform.stop()
    store.close()

    customer = {k: v for k, v in res["api_ms"].items() if not k.startswith("staff")}
    checks = [("every tag ingested", res["ingest"]["complete"], f"{res['ingest']['latest_rows']:,} of {total:,} tags have a value"),
              (f"customer API p95 <= {a.p95_ms} ms", all(v["p95"] <= a.p95_ms for v in customer.values()),
               "slowest p95: " + max(((v["p95"], k) for k, v in customer.items()), default=(0, "-"))[1]),
              (f"customer API max <= {5 * a.p95_ms} ms", all(v["max"] <= 5 * a.p95_ms for v in customer.values()), ""),
              ("no isolation leaks", not leaks, "; ".join(leaks[:5]) or f"{len(sample)} tenants x 2 people, every answer their own"),
              (f"scope refresh <= {a.scope_s} s", res["scope_refresh_s"] <= a.scope_s, f"{res['scope_refresh_s']} s for {res['bindings']:,} bindings")]
    res["checks"] = [{"check": c, "passed": bool(ok), "detail": d} for c, ok, d in checks]
    res["passed"] = all(ok for _, ok, _ in checks)
    (out / "scale-report.json").write_text(json.dumps(res, indent=2))
    md = [f"# Scale test — {a.sites} sites × {a.tags_per_site:,} tags = {total:,} tags", "",
          f"Database {res['db']}, {res['cpus']} CPUs, {res['rss_mb']:,} MB peak memory. Built in {res['build']['seconds']} s. "
          f"{a.sites} customers, 3 people each; {res['bindings']:,} tags bound to {res['bindings'] // TAGS_PER_EQUIPMENT:,} equipment.", "",
          f"**Verdict: {'PASSED' if res['passed'] else 'FAILED'}**", "", "| Check | Result | Detail |", "|---|---|---|"]
    md += [f"| {c['check']} | {'pass' if c['passed'] else 'FAIL'} | {c['detail']} |" for c in res["checks"]]
    md += ["", f"Ingest: {res['ingest']['values']:,} values in {res['ingest']['seconds']} s = **{res['ingest']['values_per_s']:,} values/s**.", "",
           "| API call | n | p50 ms | p95 ms | max ms | largest answer |", "|---|---|---|---|---|---|"]
    md += [f"| {k} | {v['n']} | {v['p50']} | {v['p95']} | {v['max']} | {v['largest_answer_kb']} KB |" for k, v in res["api_ms"].items()]
    (out / "scale-report.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sites", type=int, default=50)
    ap.add_argument("--tags-per-site", type=int, default=20000)
    ap.add_argument("--bound", type=float, default=0.5, help="share of tags bound to equipment (default 0.5)")
    ap.add_argument("--db", help="store URL (default: a new SQLite file)")
    ap.add_argument("--batch", type=int, default=1000)
    ap.add_argument("--sample", type=int, default=10, help="tenants whose people are checked (default 10)")
    ap.add_argument("--p95-ms", type=int, default=1000)
    ap.add_argument("--scope-s", type=float, default=10)
    ap.add_argument("--ingest-timeout-s", type=int, default=3600)
    ap.add_argument("--port", type=int, default=18077)
    ap.add_argument("--out", default=str(ROOT / "out" / "scale"))
    sys.exit(asyncio.run(main(ap.parse_args())))
