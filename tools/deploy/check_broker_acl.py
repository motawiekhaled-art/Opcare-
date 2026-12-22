"""The cloud broker keeps customers apart (roadmap 7.2): an edge gateway's account may use its own site's topics only.

    python tools/deploy/check_broker_acl.py --host localhost --port 8883 --ca ca.pem --user edge-ci-edge --password-file pw \
        --site ci-cloud --other-site another-customer --platform-password-file platform-pw

The proof is delivery, not only the broker's answers: the platform's account publishes a configuration message to the
gateway's own site and to another customer's site, and also a data message for that other site; the gateway, subscribed
to all three and to the whole tree, must receive its own site's message and nothing else. A gateway's publish to another
site's data must not reach the platform either. Exit code 0 when the broker behaves exactly so.
"""
from __future__ import annotations

import argparse
import pathlib
import ssl
import sys
import threading
import time
import uuid

import paho.mqtt.client as mqtt


def client(a, user, pw, name):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{name}-{uuid.uuid4().hex[:6]}", protocol=mqtt.MQTTv5)
    c.username_pw_set(user, pw)
    c.tls_set(ca_certs=a.ca, tls_version=ssl.PROTOCOL_TLS_CLIENT)
    got, ok = [], threading.Event()
    c.on_connect = lambda cl, u, f, rc, p=None: ok.set() if not rc.is_failure else None
    c.on_message = lambda cl, u, m: got.append(m.topic)
    c.connect(a.host, a.port, 30)
    c.loop_start()
    if not ok.wait(20):
        raise SystemExit(f"FAIL  {user} could not connect")
    return c, got


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=8883)
    ap.add_argument("--ca", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--platform-password-file", required=True)
    ap.add_argument("--site", required=True)
    ap.add_argument("--other-site", default="another-customer")
    a = ap.parse_args()
    tag = uuid.uuid4().hex[:8]
    edge, edge_got = client(a, a.user, pathlib.Path(a.password_file).read_text().strip(), "acl-edge")
    plat, plat_got = client(a, "platform", pathlib.Path(a.platform_password_file).read_text().strip(), "acl-platform")
    for t in (f"opcare/v1/{a.site}/config/+", f"opcare/v1/{a.other_site}/config/+", f"opcare/v1/{a.other_site}/data/+", "opcare/#"):
        edge.subscribe(t, 1)
    plat.subscribe(f"opcare/v1/{a.other_site}/data/+", 1)
    time.sleep(2)
    own, other_cfg, other_data = (f"opcare/v1/{a.site}/config/acl-{tag}", f"opcare/v1/{a.other_site}/config/acl-{tag}",
                                  f"opcare/v1/{a.other_site}/data/acl-{tag}")
    for t in (own, other_cfg, other_data):
        plat.publish(t, b"{}", qos=1)
    edge.publish(f"opcare/v1/{a.other_site}/data/forged-{tag}", b"{}", qos=1)   # a gateway writing another customer's data
    time.sleep(4)
    for c in (edge, plat):
        c.loop_stop()
        c.disconnect()
    checks = [(f"the gateway receives its own site's configuration ({own})", own in edge_got),
              (f"the gateway does not receive another customer's configuration ({other_cfg})", other_cfg not in edge_got),
              (f"the gateway does not receive another customer's data ({other_data})", other_data not in edge_got),
              ("the gateway's publish to another customer's data does not reach the platform", not any("forged" in t for t in plat_got))]
    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
