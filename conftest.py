"""Repository-wide pytest set-up.

The platform sends a strict Content-Security-Policy (step 5.3, daq_platform/security.py: no eval, no inline
scripts). Playwright's wait_for_function() evaluates its predicate with eval inside the page, which that policy
rightly blocks, so the functional browser tests open their pages with bypass_csp=True. The policy itself is tested,
enforced, by platform/tests/test_security_gui.py, which passes bypass_csp=False and fails on any CSP violation.
"""
from __future__ import annotations


def _default_bypass_csp() -> None:
    try:
        from playwright.async_api import Browser as AsyncBrowser
        from playwright.sync_api import Browser as SyncBrowser
    except ImportError:
        return
    for cls in (AsyncBrowser, SyncBrowser):
        for name in ("new_page", "new_context"):
            original = getattr(cls, name)
            if getattr(original, "_opcare_csp", False):
                continue

            def wrapped(self, *args, _original=original, **kwargs):
                kwargs.setdefault("bypass_csp", True)
                return _original(self, *args, **kwargs)
            wrapped._opcare_csp = True
            setattr(cls, name, wrapped)


_default_bypass_csp()
