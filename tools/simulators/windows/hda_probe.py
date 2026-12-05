"""Diagnostics for CI (Windows): read the HDA test server directly with the connector's COM client and print what
comes back. python tools/simulators/windows/hda_probe.py Opcare.HdaTest.1"""
import datetime as dt
import pathlib
import sys
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "connectors/sdk-python"), str(ROOT / "connectors/opcda")]
sys.coinit_flags = 0
import comtypes  # noqa: E402

from opcare_connector_sdk import ALLOW, ReadOnlyGuard  # noqa: E402
from opcda_connector import com  # noqa: E402

hda = com.ComHda(sys.argv[1] if len(sys.argv) > 1 else "Opcare.HdaTest.1", None, None, ReadOnlyGuard("opcda", ALLOW["opcda"]))
try:
    print("status", hda.connect())
    hs = hda.handles(["Plant/PT101", "Plant/Nope"])
    print("handles", hs)
    end = dt.datetime.now(dt.timezone.utc)
    res = hda.read_raw([hs[0][0]], end - dt.timedelta(hours=1), end, 1000)
    rows, err, more = res[0]
    print("read_raw", len(rows), err, more, rows[:3])
except Exception:                                                     # noqa: BLE001
    traceback.print_exc()
    sys.exit(1)
