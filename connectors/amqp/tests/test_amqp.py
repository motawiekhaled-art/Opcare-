"""AMQP connector tests: unit tests of the 0-9-1 field tables and the 1.0 type system; the connector end to end with
both protocols against tools/simulators/amqp_broker.py (JSON / raw values, routing keys, headers, timestamps, broker
restart, wrong password, missing queue, browse, read-only). Independent peers, test-only: pika (BSD) as a 0-9-1 client of
the simulator, Qpid Proton (Apache-2.0) as a 1.0 client of the simulator and as a 1.0 peer for the connector, and a
real RabbitMQ 4 (both protocols) when RABBITMQ_HOST is set (CI).

Run from the repository root:  python -m pytest connectors/amqp/tests -q
"""
import asyncio
import json
import os
import pathlib
import socket
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/amqp", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from amqp_connector import AmqpConnector  # noqa: E402
from amqp_connector import amqp091 as A  # noqa: E402
from amqp_connector import amqp10 as T  # noqa: E402
from amqp_connector.connector import key_matches  # noqa: E402
from amqp_broker import AmqpBroker  # noqa: E402

SITE = "hq-cairo"
SECRETS = {"amqp-pw": "daq-secret", "bad-pw": "nope"}
POINTS = [
    ("pump1-temp", {"format": "json", "routing_key": "site1.pump1.temp", "value_pointer": "/value", "timestamp_pointer": "/ts",
                    "timestamp_format": "epoch_s"}, "float"),
    ("any-pump-status", {"format": "json", "routing_key": "site1.*.status", "value_pointer": "/running"}, "bool"),
    ("level", {"format": "raw", "routing_key": "site1.tank.level"}, "float"),
    ("m1-kwh", {"format": "json", "source": "meters", "headers": {"meter": "m1"}, "value_pointer": "/kwh"}, "float"),
    ("m2-kwh", {"format": "json", "source": "meters", "headers": {"meter": "m2"}, "value_pointer": "/kwh"}, "float"),
    ("bad-json", {"format": "json", "routing_key": "site1.junk", "value_pointer": "/v"}, "float"),
]
FORBIDDEN_091 = {(40, 10), (40, 20), (50, 30), (50, 40), (50, 50), (60, 40), (60, 70), (60, 90), (60, 110), (90, 10)}


def cfg(port, version="0-9-1", points=POINTS, pw="amqp-pw", sources=None):
    if sources is None:
        sources = [{"exchange": "telemetry", "binding_keys": ["site1.#"]}, {"queue": "meters"}] if version == "0-9-1" else \
            [{"address": "/queues/telemetry-q"}, {"address": "meters"}]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "amqp", "name": "Plant broker", "enabled": True,
            "connection": {"version": version, "host": "127.0.0.1", "port": port, "username": "daq", "password_ref": pw,
                           "heartbeat_s": 30, "sources": sources},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"{SITE}.amqp.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


async def broker() -> AmqpBroker:
    b = AmqpBroker(users={"daq": "daq-secret"})
    await b.start()
    b.declare_exchange("telemetry", "topic")
    b.declare_queue("meters")
    b.declare_queue("telemetry-q")                    # for 1.0, whose sources are addresses (queues)
    b.bind("telemetry-q", "telemetry", "#")
    return b


def feed(b: AmqpBroker, n: int = 0) -> None:
    b.publish("telemetry", "site1.pump1.temp", json.dumps({"value": 21.5 + n, "ts": 1764590400 + n}))
    b.publish("telemetry", "site1.pump7.status", json.dumps({"running": True}))
    b.publish("telemetry", "site1.tank.level", f"{3.25 + n}")
    b.publish("telemetry", "site1.junk", "not json {")
    b.publish("telemetry", "site2.pump1.temp", json.dumps({"value": 99}))          # not bound / not matched
    b.enqueue("meters", json.dumps({"kwh": 1200.5 + n}), {"headers": {"meter": "m1"}})
    b.enqueue("meters", json.dumps({"kwh": 800 + n}), {"headers": {"meter": "m2"}, "timestamp": 1764590400})


# ===================================================================== unit tests
def test_codecs_and_key_matching():
    t = {"s": "text", "i": -5, "big": 2 ** 40, "f": 1.5, "b": True, "n": None, "nested": {"x": [1, "a"]}}
    assert A.Reader(A.table(t)).table() == t
    vals = [None, True, False, T.UInt(0), T.UInt(7), T.UInt(70000), T.ULong(0), T.ULong(2 ** 40), -3, 2 ** 40, 1.25, "héllo",
            T.Symbol("amqp:accepted"), b"\x00\xff", [1, "a", [2]], {"k": 1, T.Symbol("s"): [True]}, T.Timestamp(1764590400000),
            "x" * 300, list(range(100))]
    for v in vals:
        got, i = T.decode(T.encode(v))
        assert got == v and i == len(T.encode(v)), v
    d, _ = T.decode(T.encode(T.Described(T.ULong(0x10), ["c", None, T.UInt(512)])))
    assert d.descriptor == 0x10 and d.value == ["c", None, 512]
    arr, _ = T.decode(T.symbol_array(["PLAIN", "ANONYMOUS"]))
    assert arr == ["PLAIN", "ANONYMOUS"] and isinstance(arr[0], T.Symbol)
    assert T.plain(T.Timestamp(1764590400000)) == "2025-12-01T12:00:00Z"
    assert key_matches("site1.#", "site1.a.b") and key_matches("site1.#", "site1") and key_matches("*.pump.*", "a.pump.b")
    assert not key_matches("site1.*", "site1.a.b") and not key_matches("site1.*.x", "site2.a.x")
    assert ALLOW["amqp"] == frozenset({"CONNECT", "CONSUME", "ACKNOWLEDGE"})


# ===================================================================== end to end with the simulator
@pytest.mark.parametrize("version", ["0-9-1", "1.0"])
def test_values_restart_and_read_only(version):
    async def run():
        b = await broker()
        port = b.port if version == "0-9-1" else b.port10
        try:
            async with Harness(AmqpConnector(), site=SITE, secrets=SECRETS) as h:
                res = (await h.admin("test_connection", {"config": cfg(port, version)}))["result"]["devices"][0]
                assert res["ok"], res
                assert res["info"]["product"] == "Opcare AMQP simulator" and res["info"]["protocol"] == f"AMQP {version}"
                assert len(res["info"]["sources_ok"]) == 2
                assert len(b.queues["meters"].consumers) == 0                    # the test took nothing from the queue
                h.config(cfg(port, version))
                await h.wait_for(lambda: h.rt.c.state == "connected", 5, "connected")
                feed(b)
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 5, "every point")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["pump1-temp"]["v"] == 21.5 and v["pump1-temp"]["ts"].startswith("2025-12-01T12:00:00")
                assert v["any-pump-status"]["v"] is True and v["level"]["v"] == 3.25
                assert v["m1-kwh"]["v"] == 1200.5 and v["m2-kwh"]["v"] == 800
                if version == "0-9-1":
                    assert v["m2-kwh"]["ts"].startswith("2025-12-01T12:00:00")  # the message timestamp property
                assert (v["bad-json"]["q"], v["bad-json"]["f"]) == (0, ["PARSE_ERROR"])
                # 0-9-1: the binding key leaves site2 at the broker; 1.0: the queue has everything, site2 is not a point
                assert (h.rt.c.stats["unmatched"] == 0) if version == "0-9-1" else (h.rt.c.stats["unmatched"] >= 1)
                b.drop()                                                         # the broker restarts
                await h.wait_for(lambda: any(m.get("type") == "conn.lost" for m in h.mq.msgs("event")), 5, "unreachable")
                await h.wait_for(lambda: h.rt.c.state == "connected", 8, "reconnected")
                feed(b, 1)
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.amqp.level"]["v"] == 4.25 and h.mq.latest()[f"{SITE}.amqp.m1-kwh"]["v"] == 1201.5,
                                 5, "values after the restart")
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert diag["connected"] and diag["reconnects"] >= 1 and diag["client"]["messages"] >= 5
                assert h.schema_errors() == []
            await asyncio.sleep(0.2)
            if version == "0-9-1":
                assert not (set(b.methods) & FORBIDDEN_091), set(b.methods) & FORBIDDEN_091
                assert b.acks >= 12 and not [q for q in b.queues if q.startswith("amq.gen-")]   # temporary queues are gone
            else:
                assert set(b.performatives) <= {T.SASL_INIT, T.OPEN, T.BEGIN, T.ATTACH, T.FLOW, T.DISPOSITION, T.DETACH, T.END, T.CLOSE}
                assert T.TRANSFER not in b.performatives and b.dispositions >= 12
        finally:
            await b.stop()
    asyncio.run(run())


def test_wrong_password_missing_queue_browse_and_validation():
    async def run():
        b = await broker()
        try:
            async with Harness(AmqpConnector(), site=SITE, secrets=SECRETS) as h:
                for version, port in (("0-9-1", b.port), ("1.0", b.port10)):
                    bad = (await h.admin("test_connection", {"config": cfg(port, version, pw="bad-pw")}))["result"]["devices"][0]
                    assert not bad["ok"] and bad["error"]["code"] == "AUTH_FAILED", bad
                    srcs = [{"queue": "nope"}] if version == "0-9-1" else [{"address": "nope"}]
                    miss = (await h.admin("test_connection", {"config": cfg(port, version, sources=srcs, points=[])}))["result"]["devices"][0]
                    assert not miss["ok"] and miss["error"]["code"] == "ADDR_INVALID" and "nope" in miss["error"]["message"]
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    dead = s.getsockname()[1]
                down = (await h.admin("test_connection", {"config": cfg(dead)}))["result"]["devices"][0]
                assert not down["ok"] and down["error"]["code"] == "CONN_REFUSED"

                async def later():
                    await asyncio.sleep(0.8)
                    feed(b)
                task = asyncio.create_task(later())
                res = (await h.admin("browse", {"config": cfg(b.port), "listen_s": 2}, timeout_ms=8000))["result"]
                await task
                by = {i["path"]: i for i in res["items"]}
                assert {"site1.pump1.temp", "site1.tank.level", "site1.pump1.temp|/value"} <= set(by)
                assert by["site1.pump1.temp|/value"]["address"] == {"routing_key": "site1.pump1.temp", "source": "telemetry", "format": "json",
                                                                    "value_pointer": "/value"}
                assert by["site1.tank.level"]["address"]["format"] == "raw" and by["site1.tank.level"]["data_type"] == "float"
                assert "meters" in res["note"] and len(b.queues["meters"].messages) == 2    # the existing queue was not consumed
            conf = cfg(1, points=[("x", {"format": "raw", "source": "other", "value_pointer": "/a"}, "float")],
                       sources=[{"exchange": "e", "queue": "q"}, {"queue": "q", "address": "a"}, {"exchange": "e", "binding_keys": ["a.b#"]}])
            errs = await AmqpConnector().validate(conf)
            assert any("either exchange" in e for e in errs) and any("AMQP 1.0 settings" in e for e in errs)
            assert any("whole words" in e for e in errs) and any("not one of the connection's sources" in e for e in errs)
            assert any("need format 'json'" in e for e in errs)
            errs = await AmqpConnector().validate(cfg(1, "1.0", points=[], sources=[{"exchange": "e"}]))
            assert any("needs an address" in e for e in errs) and any("0-9-1 settings" in e for e in errs)
        finally:
            await b.stop()
    asyncio.run(run())


def _test_pki(tmp: pathlib.Path):
    """A test CA and a server certificate for 127.0.0.1 (cryptography, as used by the SNMP connector)."""
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import datetime
    import ipaddress
    now = datetime.datetime.now(datetime.timezone.utc)
    pem = lambda c: c.public_bytes(serialization.Encoding.PEM).decode()  # noqa: E731

    def make(cn, issuer=None, issuer_key=None, ca=False, ip=None):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        b = (x509.CertificateBuilder().subject_name(name).issuer_name(issuer or name).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
             .not_valid_after(now + datetime.timedelta(days=2))
             .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
             .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=not ca,
                                          data_encipherment=False, key_agreement=False, key_cert_sign=ca, crl_sign=ca,
                                          encipher_only=False, decipher_only=False), critical=True))
        if issuer_key is not None:
            b = b.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
            b = b.add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        if ip:
            b = b.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), critical=False)
        return key, b.sign(issuer_key or key, hashes.SHA256())
    ca_key, ca = make("Opcare test CA", ca=True)
    srv_key, srv = make("amqp-broker", ca.subject, ca_key, ip="127.0.0.1")
    _, other_ca = make("Some other CA", ca=True)
    (tmp / "srv.pem").write_text(pem(srv))
    (tmp / "srv.key").write_bytes(srv_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))
    return pem(ca), pem(other_ca)


@pytest.mark.parametrize("version", ["0-9-1", "1.0"])
def test_tls_with_ca_check(version):
    import ssl
    import tempfile

    async def run():
        tmp = pathlib.Path(tempfile.mkdtemp())
        ca_pem, other_pem = _test_pki(tmp)
        sctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        sctx.load_cert_chain(tmp / "srv.pem", tmp / "srv.key")
        b = AmqpBroker(users={"daq": "daq-secret"})
        await b.start(ssl=sctx)
        b.declare_exchange("telemetry")
        b.declare_queue("meters")
        conn = AmqpConnector()
        conn.secrets_dir = tmp
        for name, text in (("ca", ca_pem), ("other-ca", other_pem), ("amqp-pw", "daq-secret")):
            (tmp / name).write_text(text)
        c = cfg(b.port if version == "0-9-1" else b.port10, version, sources=[{"queue": "meters"}] if version == "0-9-1" else [{"address": "meters"}])
        c["connection"]["tls"] = {"enabled": True, "ca_cert_ref": "ca"}
        res = (await conn.test_connection(c))["devices"][0]
        assert res["ok"] and res["info"]["tls"] is True, res
        c["connection"]["tls"]["ca_cert_ref"] = "other-ca"
        res = (await conn.test_connection(c))["devices"][0]
        assert res["ok"] is False and res["error"]["code"] == "TLS_FAILED"            # wrong CA: refused
        c["connection"]["tls"]["insecure_skip_verify"] = True
        assert (await conn.test_connection(c))["devices"][0]["ok"]                     # only when explicitly allowed
        await b.stop()
    asyncio.run(run())


# ===================================================================== independent peers (test-only)
def _loop_thread():
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    return loop


@pytest.mark.filterwarnings("ignore:BlockingConnection is deprecated")
def test_interop_pika_with_the_simulator():
    """pika (BSD) checks the simulator's 0-9-1 framing from the outside: it publishes, binds and consumes with acks."""
    pika = pytest.importorskip("pika")
    loop = _loop_thread()
    b = asyncio.run_coroutine_threadsafe(broker(), loop).result(5)
    try:
        conn = pika.BlockingConnection(pika.ConnectionParameters("127.0.0.1", b.port, credentials=pika.PlainCredentials("daq", "daq-secret")))
        ch = conn.channel()
        q = ch.queue_declare("", exclusive=True, auto_delete=True).method.queue
        ch.queue_bind(q, "telemetry", "site1.#")
        ch.basic_qos(prefetch_count=10)
        ch.basic_publish("telemetry", "site1.a", b'{"v": 1}', pika.BasicProperties(content_type="application/json", headers={"meter": "m1"}))
        loop.call_soon_threadsafe(b.publish, "telemetry", "site1.b", "x" * 10000)
        got = []
        for method, props, body in ch.consume(q, inactivity_timeout=2):
            if method is None:
                break
            got.append((method.routing_key, props.headers, len(body)))
            ch.basic_ack(method.delivery_tag)
            if len(got) == 2:
                break
        assert sorted(got, key=lambda g: g[0]) == [("site1.a", {"meter": "m1"}, 8), ("site1.b", None, 10000)]
        with pytest.raises(pika.exceptions.ChannelClosedByBroker):
            ch.queue_declare("nope", passive=True)
        conn.close()
        with pytest.raises(pika.exceptions.ProbableAuthenticationError):
            pika.BlockingConnection(pika.ConnectionParameters("127.0.0.1", b.port, credentials=pika.PlainCredentials("daq", "wrong")))
    finally:
        asyncio.run_coroutine_threadsafe(b.stop(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)


def test_interop_proton_client_with_the_simulator():
    """Qpid Proton (Apache-2.0) receives from the simulator over AMQP 1.0 with SASL PLAIN."""
    proton = pytest.importorskip("proton")
    from proton.handlers import MessagingHandler
    from proton.reactor import Container
    loop = _loop_thread()
    b = asyncio.run_coroutine_threadsafe(broker(), loop).result(5)
    for i in range(3):
        loop.call_soon_threadsafe(b.enqueue, "meters", json.dumps({"kwh": i}), {"headers": {"meter": "m1"}})
    got = []

    class Recv(MessagingHandler):
        def on_start(self, event):
            event.container.connect(f"amqp://daq:daq-secret@127.0.0.1:{b.port10}", allowed_mechs="PLAIN", allow_insecure_mechs=True)

        def on_connection_opened(self, event):
            event.container.create_receiver(event.connection, "meters")

        def on_message(self, event):
            body = event.message.body                                   # a memoryview into Proton's buffer: copy it
            got.append((bytes(body) if isinstance(body, memoryview) else body, event.message.properties, event.message.subject))
            if len(got) == 3:
                event.connection.close()
    try:
        Container(Recv()).run()
        assert [json.loads(x[0])["kwh"] for x in got] == [0, 1, 2]
        assert got[0][1] == {"meter": "m1"} and got[0][2] == "meters"
        time.sleep(0.2)
        assert b.dispositions == 3
    finally:
        asyncio.run_coroutine_threadsafe(b.stop(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)


def test_interop_proton_peer_for_the_connector():
    """The connector's AMQP 1.0 client against Qpid Proton as the peer: SASL ANONYMOUS, attach, credit, transfers."""
    proton = pytest.importorskip("proton")
    from proton import Message
    from proton.handlers import MessagingHandler
    from proton.reactor import Container
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    sent = []
    links = []

    class Server(MessagingHandler):
        def on_start(self, event):
            self.acceptor = event.container.listen(f"127.0.0.1:{port}")

        def on_link_opening(self, event):
            if event.link.is_sender:
                event.link.source.address = event.link.remote_source.address
                links.append(event.link.remote_source.address)

        def on_sendable(self, event):
            while event.sender.credit and len(sent) < 5:
                n = len(sent)
                m = Message(body=json.dumps({"kwh": 100 + n}).encode() if n % 2 == 0 else {"kwh": 100 + n},
                            subject="site1.meter.m1", properties={"meter": "m1"})
                event.sender.send(m)
                sent.append(n)

    cont = Container(Server())
    th = threading.Thread(target=cont.run, daemon=True)
    th.start()
    time.sleep(0.5)

    async def run():
        conf = cfg(port, "1.0", sources=[{"address": "meters"}],
                   points=[("kwh", {"format": "json", "routing_key": "site1.meter.*", "headers": {"meter": "m1"}, "value_pointer": "/kwh"}, "float")])
        conf["connection"]["auth"] = "anonymous"
        del conf["connection"]["username"], conf["connection"]["password_ref"]
        async with Harness(AmqpConnector(), site=SITE) as h:
            h.config(conf)
            await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.amqp.kwh", {}).get("v") == 104, 5, "the fifth message")
            assert h.rt.c.stats["messages"] == 5 and h.rt.c.client.stats["accepted"] == 5
    try:
        asyncio.run(run())
        assert links == ["meters"]
    finally:
        cont.stop()


@pytest.mark.skipif(not os.environ.get("RABBITMQ_HOST"), reason="RabbitMQ runs in CI (set RABBITMQ_HOST)")
@pytest.mark.parametrize("version", ["0-9-1", "1.0"])
def test_rabbitmq(version):
    """A real RabbitMQ 4: pika sets up an exchange and a queue and publishes; the connector reads with either protocol."""
    import pika
    host = os.environ["RABBITMQ_HOST"]
    user, pw = os.environ.get("RABBITMQ_USER", "guest"), os.environ.get("RABBITMQ_PASSWORD", "guest")
    conn = pika.BlockingConnection(pika.ConnectionParameters(host, int(os.environ.get("RABBITMQ_PORT", 5672)),
                                                             credentials=pika.PlainCredentials(user, pw)))
    ch = conn.channel()
    ch.exchange_declare("opcare-ci", "topic")
    ch.queue_declare("opcare-ci-q", durable=True)          # RabbitMQ 4 refuses transient non-exclusive queues
    ch.queue_purge("opcare-ci-q")
    ch.queue_bind("opcare-ci-q", "opcare-ci", "plant.#")
    pts = [("temp", {"format": "json", "routing_key": "plant.*.temp", "value_pointer": "/value"}, "float"),
           ("ok", {"format": "raw", "routing_key": "plant.pump.ok", "headers": {"unit": "pump"}}, "bool")]
    sources = [{"exchange": "opcare-ci", "binding_keys": ["plant.#"]}] if version == "0-9-1" else [{"address": "/queues/opcare-ci-q"}]

    async def run():
        conf = cfg(5672, version, points=pts, sources=sources)
        conf["connection"].update(host=host, username=user)
        async with Harness(AmqpConnector(), site=SITE, secrets={"amqp-pw": pw}) as h:
            res = (await h.admin("test_connection", {"config": conf}))["result"]["devices"][0]
            assert res["ok"], res
            h.config(conf)
            await h.wait_for(lambda: h.rt.c.state == "connected", 10, "connected")
            await asyncio.sleep(0.5)
            await asyncio.to_thread(lambda: [ch.basic_publish("opcare-ci", "plant.pump.temp", json.dumps({"value": 36.6})),
                                             ch.basic_publish("opcare-ci", "plant.pump.ok", b"true", pika.BasicProperties(headers={"unit": "pump"}))])
            await h.wait_for(lambda: len(h.mq.latest()) == 2, 10, "both points")
            v = {k.split(".")[-1]: x["v"] for k, x in h.mq.latest().items()}
            assert v == {"temp": 36.6, "ok": True}
            assert "RabbitMQ" in json.dumps(h.rt.c.broker)
    try:
        asyncio.run(run())
    finally:
        ch.queue_delete("opcare-ci-q")
        ch.exchange_delete("opcare-ci")
        conn.close()
