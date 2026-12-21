"""GC.13 – the compound attacked (step 5.3): the automated penetration test against the pilot installation.

The full twin runs (17 sources, 11 protocols, alarms, calculated tags, the technicians' accounts), configured as a
real site would be: no demo sign-in hint. Then security/pentest attacks it from the outside as a tester would:
every API route without a token and with the next lower role, session theft and reuse, guessing and spraying
passwords, injection into every route, path traversal, oversized bodies, the security headers and a command by an
admin who has no control grant on a real pillar of the street-lighting gateway. Every check must pass.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "security" / "pentest"))


def test_the_compound_withstands_the_automated_pentest():
    from pilot import Pilot
    from pentest import HttpPentest, Report

    async def run():
        async with Pilot(cameras=False, chargers=False, screens=False, login_hint=False) as p:
            report = Report()
            await asyncio.to_thread(HttpPentest(report, p.base, "admin", p.admin_password).run)
            failed = [f"{r.id} {r.name}: {r.detail}" for r in report.failed]
            assert not failed, "\n".join(failed)
            by = {r.id: r for r in report.results}
            assert "source gc-" in by["PT-12"].detail                       # refused on a real source, for want of a grant
            assert by["PT-20"].status == "SKIP"                             # HTTPS: platform/tests/test_security_pentest.py
            assert sum(r.status == "PASS" for r in report.results) >= 22
    asyncio.run(run())
