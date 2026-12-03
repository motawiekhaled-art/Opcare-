"""DTLS 1.2 PSK (opcare_connector_sdk.dtls): our client against our server in memory (both cipher suites, wrong keys,
lost datagrams, replays, fragmented handshakes) and against OpenSSL's s_server / s_client (skipped when the openssl
command cannot do DTLS with PSK).

Run from the repository root:  python -m pytest connectors/sdk-python/tests/test_dtls.py -q
"""
import asyncio
import pathlib
import shutil
import socket
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "connectors/sdk-python"))

import pytest  # noqa: E402

from opcare_connector_sdk import dtls as D  # noqa: E402

KEY = bytes.fromhex("000102030405060708090a0b0c0d0e0f")


def pair(suites=D.SUITES, client_key=KEY, lose=(), mtu=1200, lookup=None):
    """Our client and server joined in memory; `lose` holds indexes of datagrams to drop (counted in both directions);
    `mtu` applies to the server, whose flights are then fragmented."""
    sent = {"n": 0}
    jar = D.CookieJar()
    peer = ("10.0.0.7", 5684)
    holder = {}

    def deliver(to, data):
        k = sent["n"]
        sent["n"] += 1
        if k in lose:
            return
        asyncio.get_running_loop().call_soon(to, data)

    def to_server(data):
        srv = holder.get("srv")
        if data[0] == D.CT_HANDSHAKE and data[13] == D.HS_CLIENT_HELLO and data[3:5] == b"\x00\x00" and (srv is None or srv.state == "connected"):
            ch = D.parse_client_hello(data[25:13 + int.from_bytes(data[11:13], "big")])
            if not jar.check(peer, ch.random, ch.cookie):
                holder["cli"].feed(D.hello_verify_request(0, int.from_bytes(data[17:19], "big"), jar.make(peer, ch.random)))
                return
            srv = holder["srv"] = D.DtlsConnection(False, lambda b: deliver(holder["cli"].feed, b), psk_lookup=lookup or (lambda i: KEY if i == b"dev" else None),
                                                   suites=suites, mtu=mtu)
            srv.mseq_recv = srv.mseq_send = int.from_bytes(data[17:19], "big")
            srv.seq_w[0] = int.from_bytes(data[5:11], "big")
            srv.on_data = lambda b: holder.setdefault("server_got", []).append(b)
        srv.feed(data)
    cli = holder["cli"] = D.DtlsConnection(True, lambda b: deliver(to_server, b), identity=b"dev", psk=client_key, suites=suites)
    cli.on_data = lambda b: holder.setdefault("client_got", []).append(b)
    return holder


@pytest.mark.parametrize("suite", [D.PSK_AES_128_CCM_8, D.PSK_AES_128_CBC_SHA256])
def test_handshake_and_data_both_suites(suite):
    async def run():
        h = pair(suites=(suite,))
        h["cli"].start()
        await asyncio.wait_for(h["cli"].done, 3)
        await asyncio.sleep(0.05)
        assert h["srv"].state == "connected" and h["srv"].peer_identity == b"dev" and h["cli"].suite == suite
        h["cli"].send_app(b"GET /temp")
        await asyncio.sleep(0.05)
        h["srv"].send_app(b"21.5")
        await asyncio.sleep(0.05)
        assert h["server_got"] == [b"GET /temp"] and h["client_got"] == [b"21.5"]
        rec = D.record(D.CT_APP, 1, 99, D.seal(h["cli"].keys, D.CT_APP, 1, 99, b"once"))
        h["srv"].feed(rec)
        h["srv"].feed(rec)                                             # the same record again: dropped
        assert h["server_got"][-1] == b"once" and h["server_got"].count(b"once") == 1
        h["cli"]._stop_retransmit()
        h["srv"]._stop_retransmit()
    asyncio.run(run())


def test_wrong_key_unknown_identity_lost_datagrams_and_fragments():
    async def run():
        h = pair(client_key=bytes(16))                                 # wrong key: our Finished does not authenticate at the server,
        h["cli"].start()                                               # which drops it silently (RFC 6347 4.1.2.7): no handshake
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(h["cli"].done), 1.5)
        assert h["cli"].state == "finished_sent" and h["srv"].state == "key_exchanged"
        h["cli"]._stop_retransmit()
        h["srv"]._stop_retransmit()

        h = pair(lookup=lambda i: None)                                # unknown identity
        h["cli"].start()
        with pytest.raises(D.DtlsError, match="unknown_psk_identity"):
            await asyncio.wait_for(h["cli"].done, 3)

        h = pair(lose={1, 4})                                          # lose the HelloVerifyRequest's answer and the server's Finished
        h["cli"].start()
        await asyncio.wait_for(h["cli"].done, 8)                       # retransmission after 1 s, then 2 s
        assert h["cli"].state == "connected"
        h["cli"]._stop_retransmit()

        h = pair(mtu=60)                                               # the server's handshake messages split across records
        h["cli"].start()
        await asyncio.wait_for(h["cli"].done, 3)
        assert h["cli"].state == "connected"
        h["cli"]._stop_retransmit()
        h["srv"]._stop_retransmit()
    asyncio.run(run())


def test_prf_matches_a_published_vector():
    # TLS 1.2 PRF (SHA-256) test vector from the IETF TLS working group (Joe Birr-Pixton's tls12prf vectors)
    secret = bytes.fromhex("9bbe436ba940f017b17652849a71db35")
    seed = bytes.fromhex("a0ba9f936cda311827a6f796ffd5198c")
    out = D.prf(secret, b"test label", seed, 100)
    assert out.hex().startswith("e3f229ba727be17b8d122620557cd453c2aab21d07c3d495329b52d4e61edb5a6b301791e90d35c9c9a46b4e14baf9af0fa022f7077def17abfd3797c0564bab4fbc9166")


def openssl_psk() -> bool:
    if not shutil.which("openssl"):
        return False
    out = subprocess.run(["openssl", "ciphers", "PSK-AES128-CCM8"], capture_output=True, text=True)
    return out.returncode == 0


def free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.mark.skipif(not openssl_psk(), reason="openssl with DTLS PSK cipher suites not available")
@pytest.mark.skipif(sys.platform == "win32", reason="openssl s_server on the Windows runners does not answer over DTLS; checked on Linux and macOS")
@pytest.mark.parametrize("cipher,suite", [("PSK-AES128-CCM8", D.PSK_AES_128_CCM_8), ("PSK-AES128-CBC-SHA256", D.PSK_AES_128_CBC_SHA256)])
def test_interop_openssl_server_and_client(cipher, suite):
    """OpenSSL (an independent DTLS implementation) as the server for our client, and as the client of our server.
    CCM_8 (the CoAP suite, 64-bit tags) is only offered at security level 0 by some OpenSSL builds, hence @SECLEVEL=0."""
    async def run():
        loop = asyncio.get_running_loop()
        port = free_udp()
        srv = subprocess.Popen(["openssl", "s_server", "-dtls1_2", "-accept", f"127.0.0.1:{port}", "-nocert", "-psk", KEY.hex(),
                                "-psk_identity", "dev1", "-cipher", f"{cipher}:@SECLEVEL=0", "-quiet"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            await asyncio.sleep(0.8)
            c = D.DtlsClient("127.0.0.1", port, b"dev1", KEY, timeout_s=8, suites=(suite,))
            got = loop.create_future()
            c.on_data = lambda b: got.done() or got.set_result(b)
            await c.connect()
            c.send(b"hello from opcare\n")
            assert await asyncio.wait_for(loop.run_in_executor(None, srv.stdout.readline), 5) == b"hello from opcare\n"
            srv.stdin.write(b"hello from openssl\n")
            srv.stdin.flush()
            assert await asyncio.wait_for(got, 5) == b"hello from openssl\n"
            c.close()
        finally:
            srv.kill()

        server = D.DtlsServer(lambda ident: KEY if ident == b"dev2" else None)
        port = await server.start("127.0.0.1", 0)
        got = loop.create_future()
        server.on_data = lambda peer, b: got.done() or got.set_result((peer, b))
        cli = subprocess.Popen(["openssl", "s_client", "-dtls1_2", "-connect", f"127.0.0.1:{port}", "-psk", KEY.hex(), "-psk_identity", "dev2",
                                "-cipher", f"{cipher}:@SECLEVEL=0", "-quiet"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            await asyncio.sleep(1.0)
            cli.stdin.write(b"ping from openssl\n")
            cli.stdin.flush()
            peer, data = await asyncio.wait_for(got, 8)
            assert data == b"ping from openssl\n" and server.identity_of(peer) == b"dev2" and server.stats["cookies"] >= 1
            server.send(peer, b"pong from opcare\n")
            assert await asyncio.wait_for(loop.run_in_executor(None, cli.stdout.readline), 5) == b"pong from opcare\n"
        finally:
            cli.kill()
            server.close()
    asyncio.run(run())
