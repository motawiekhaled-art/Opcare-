"""The cloud broker keeps customers apart (roadmap 7.2): an edge gateway's account may use its own site's topics only.

    python tools/deploy/check_broker_acl.py --host localhost --port 8883 --ca ca.pem --user edge-ci-edge --password-file pw \
        --site ci-cloud --other-site somebody-else

Subscribing to its own site's configuration is granted; to another site's configuration, to the whole tree, or to
another site's data is refused (SUBACK failure). Exit code 0 when the broker answers exactly so.
"""
from __future__ import annotations

import argparse
import pathlib
import ssl
import sys
import threading

import paho.mqtt.client as mqtt


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=8883)
    ap.add_argument("--ca", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--site", required=True)
    ap.add_argument("--other-site", default="another-customer")
    a = ap.parse_args()
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="acl-check", protocol=mqtt.MQTTv311)
    c.username_pw_set(a.user, pathlib.Path(a.password_file).read_text().strip())
    c.tls_set(ca_certs=a.ca, tls_version=ssl.PROTOCOL_TLS_CLIENT)
    got, done = {}, threading.Event()
    pending = {}

    def on_subscribe(client, userdata, mid, codes, props):
        got[pending[mid]] = [getattr(x, "value", x) for x in codes][0]
        if len(got) == len(pending):
            done.set()
    connected = threading.Event()
    c.on_connect = lambda *x: connected.set()
    c.on_subscribe = on_subscribe
    c.connect(a.host, a.port, 30)
    c.loop_start()
    if not connected.wait(20):
        print("FAIL  could not connect")
        return 1
    want = {f"opcare/v1/{a.site}/config/+": True, f"opcare/v1/{a.other_site}/config/+": False, "opcare/#": False,
            f"opcare/v1/{a.other_site}/data/+": False}
    for t in want:
        _, mid = c.subscribe(t, 1)
        pending[mid] = t
    done.wait(20)
    c.loop_stop()
    ok = True
    for t, allowed in want.items():
        code = got.get(t)
        granted = code is not None and code < 0x80
        good = granted == allowed
        ok &= good
        print(f"{'PASS' if good else 'FAIL'}  subscribe {t}: {'granted' if granted else 'refused'} (expected {'granted' if allowed else 'refused'})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
