"""Gate 7: the IEC 62443 gaps closed before launch — request rate per client (SR 7.1), audit retention, disk and
audit-failure alarms (SR 2.9, SR 2.10), security alarms (SR 6.2), outgoing addresses http(s) only, container limits
(SR 7.2), static analysis (4-1 SI-2).
Run from the repository root:  python -m pytest platform/tests/test_gate7_hardening.py -q
"""
import asyncio
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python", "tools/security"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform.security import RateLimiter, web_url  # noqa: E402
from test_tenancy import PW, Stack, setup  # noqa: E402


def test_rate_limiter_buckets_per_client():
    rl = RateLimiter(per_min=60, burst=5)
    a = {"path": "/api/tags", "headers": [(b"authorization", b"Bearer token-of-alice-123")], "client": ("10.0.0.5", 1)}
    b = {"path": "/api/tags", "headers": [(b"authorization", b"Bearer token-of-bob-4567")], "client": ("10.0.0.5", 2)}
    anon = {"path": "/api/login", "headers": [], "client": ("10.0.0.9", 3)}
    assert [rl.allow(a) for _ in range(5)] == [0.0] * 5
    wait = rl.allow(a)
    assert 0 < wait <= 1.0 + 1e-9                         # one token a second at 60 a minute
    assert rl.allow(b) == 0.0                             # same address, another session: its own bucket
    assert all(rl.allow(anon) == 0.0 for _ in range(5)) and rl.allow(anon) > 0
    assert rl.allow({"path": "/api/live", "headers": a["headers"], "client": a["client"]}) == 0.0      # the live stream is not counted
    assert rl.allow({"path": "/static/app.js", "headers": [], "client": ("10.0.0.9", 3)}) == 0.0       # only the API
    assert RateLimiter(per_min=0).allow(a) == 0.0          # off
    rl._b[RateLimiter.key(a)][1] -= 2                      # two seconds later: two more
    assert rl.allow(a) == 0.0 and rl.allow(a) == 0.0 and rl.allow(a) > 0


def test_outgoing_addresses_are_http_only():
    assert web_url("https://idp.example.com/.well-known/openid-configuration")
    for bad in ("file:///etc/passwd", "ftp://x/y", "gopher://x", "/etc/passwd", "HTTPS-ish://x"):
        with pytest.raises(ValueError):
            web_url(bad)


def test_rate_limit_through_the_api(monkeypatch):
    monkeypatch.setenv("OPCARE_RATE_PER_MIN", "120")
    monkeypatch.setenv("OPCARE_RATE_BURST", "20")

    async def run():
        async with Stack() as s:
            tok = await s.login("admin")
            codes = [(await s.call("GET", "/api/me", tok))[0] for _ in range(25)]
            assert codes[:20] == [200] * 20 and 429 in codes[20:], codes
            st, r = await s.call("GET", "/api/me", tok)
            assert st == 429 and r["error"]["code"] == "RATE_LIMITED"
            st, _ = await s.call("GET", "/api/health", None)
            assert st == 200                                # health is never limited
            other = await s.login("admin")                  # another session has its own budget
            st, _ = await s.call("GET", "/api/me", other)
            assert st == 200
    asyncio.run(run())


def test_selfwatch_alarms_and_audit_retention(tmp_path, monkeypatch):
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            staff = tok["staff"]
            sw = s.platform.selfwatch
            # disk: an alarm when the data folder runs short (here: the threshold above what is free)
            monkeypatch.setenv("OPCARE_DATA_DIR", str(tmp_path))
            monkeypatch.setenv("OPCARE_DISK_ALARM_PCT", "100")
            st = await sw.check()
            assert st["disk"]["folder"] == str(tmp_path)
            alarms = s.platform.alarms.alarms
            assert alarms["platform.disk-low|data"]["active"]
            monkeypatch.setenv("OPCARE_DISK_ALARM_PCT", "0")
            await sw.check()
            assert not alarms.get("platform.disk-low|data", {}).get("active")
            # an audit record that cannot be written raises an alarm
            real = s.store._x

            def broken(sql, *a, **k):
                if sql.startswith("INSERT INTO audit_log"):
                    raise RuntimeError("disk I/O error")
                return real(sql, *a, **k)
            s.store._x = broken
            with pytest.raises(RuntimeError):
                await s.store.run(s.store.audit, "x", "test", "t", "")
            s.store._x = real
            await sw.check()
            a = alarms["platform.audit-failed|audit"]
            assert a["active"] and "disk I/O error" in a["message"]
            # a locked account raises a security alarm (5 wrong passwords)
            for _ in range(5):
                await s.call("POST", "/api/login", None, {"username": "acme-op", "password": "wrong-Password-1"})
            for _ in range(50):
                if alarms.get("security.account-locked|acme-op", {}).get("active"):
                    break
                await asyncio.sleep(0.05)
            assert alarms["security.account-locked|acme-op"]["active"]
            sw._security["security.account-locked|acme-op"] -= 16 * 60_000
            await sw.check()
            assert not alarms.get("security.account-locked|acme-op", {}).get("active")
            # audit retention: at least 90 days; older records go, and the purge is audited
            st, r = await s.call("PUT", "/api/platform-health", staff, {"retention_days": 30})
            assert st == 400
            st, r = await s.call("PUT", "/api/platform-health", staff, {"retention_days": 365})
            assert st == 200 and r["retention_days"] == 365
            old = int(time.time() * 1000) - 400 * 86_400_000
            await s.store.run(s.store._x, "INSERT INTO audit_log (ts_ms, username, action, target, detail) VALUES (?, 'x', 'old', 't', '')", (old,))
            n = await sw.purge(int(time.time() * 1000))
            assert n == 1
            st, r = await s.call("GET", "/api/platform-health", staff)
            assert st == 200 and r["settings"]["retention_days"] == 365 and r["rate_limit"]["per_min"] > 0
            st, r = await s.call("GET", "/api/platform-health", tok["acme-admin"])
            assert st == 403
            st, log = await s.call("GET", "/api/audit?limit=50", staff)
            assert {"audit.purge", "audit.retention"} <= {e["action"] for e in log}
    asyncio.run(run())


def test_containers_have_limits_and_static_analysis_is_clean():
    yaml = pytest.importorskip("yaml")      # the Linux job installs PyYAML; the Windows/macOS jobs may not
    c = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, svc in c["services"].items():
        assert svc.get("mem_limit") and svc.get("cpus") and svc.get("pids_limit"), name
    e = yaml.safe_load((ROOT / "deploy" / "edge" / "docker-compose.yml").read_text(encoding="utf-8"))
    assert all(s.get("mem_limit") for s in e["services"].values())
    for tpl in ("platform.yaml", "database.yaml", "broker.yaml", "licence-server.yaml"):
        assert "resources:" in (ROOT / "deploy" / "helm" / "opcare" / "templates" / tpl).read_text(encoding="utf-8"), tpl
    pytest.importorskip("bandit")
    import static_analysis
    assert static_analysis.main([]) == 0
