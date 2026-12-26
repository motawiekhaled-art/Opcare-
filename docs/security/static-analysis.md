# Static analysis — triage of the reviewed findings

`tools/security/static_analysis.py` runs Bandit over the platform, the edge agent and every connector (tests left
out), at medium severity and confidence or above, in CI (job `supply-chain`). IEC 62443-4-1 SI-2.

A finding not listed in `security/bandit-baseline.json` fails the build. The findings in the baseline were reviewed on
2026-12-23; the reasons are below, by kind. The connector code inside the read-only images cannot change without
breaking the image manifest (connector specification, section 12), so a weakness there is fixed in a new connector
release that records the images again; none of the findings below needs that.

## Kinds skipped altogether

| Test | Why it is not a weakness here |
|---|---|
| B104 bind to all interfaces | listeners (syslog, SNMP traps, HL7, OCPP …) must accept the field network; the compose file and the firewall decide what reaches them |
| B110, B112 try/except/pass or continue | best-effort clean-up, and loops over many devices where one bad device must not stop the others; errors that matter are logged |
| B311 random | simulators, jitter and back-off only; secrets come from the `secrets` module |
| B405, B406 importing xml | each parse is reviewed under B314 |

## Reviewed findings

| Test | Where | Review |
|---|---|---|
| B307 eval | `platform/daq_platform/calcs.py` | the expression is parsed to a syntax tree and every node is checked against an allow-list (numbers, arithmetic, comparisons, named inputs, a fixed set of functions) before it is compiled; builtins are empty. Tested in `test_history.py` with attempts to reach imports, attributes and builtins |
| B310 urlopen | `assistant.py`, `licensing.py`, `notify_channels.py`, `sso.py`, `webpush.py`, `payments.py`, `fcm.py` | every address passes `security.web_url`, which allows only http and https; the addresses come from administrators (model endpoint, licence server, SMS gateway, identity provider, payment gateway, Firebase) or from a browser's push subscription, which must be https |
| B310 urlopen | connectors `file`, `witsml` | the URL is the source's configured server, built as https or http by the connector; no user-supplied scheme reaches it |
| B314 xml.etree parsing | connectors `camera` (ONVIF), `datex2`, `file`, `gigevision` (GenICam), `iolink` (IODD), `mtconnect`, `netconf`, `sdc`, `transit` (SIRI), `witsml` | the XML comes from the source's own device or server. Python's ElementTree does not resolve external entities (no XXE), and the expat library in Python 3.12 limits entity expansion (billion laughs). Accepted |
| B324 SHA-1 | connectors `camera` (ONVIF WS-Security password digest), `opcua` (certificate thumbprint), SDK WebSocket handshake | SHA-1 is what each protocol prescribes (WS-UsernameToken digest, OPC UA thumbprint, RFC 6455 accept key); none is used to protect a secret of ours. The platform's own SHA-1 uses (certificate thumbprint shown to people, insight ids) are marked `usedforsecurity=False` |
| B303 SHA-1 | connector `opcua` | RSA-OAEP with SHA-1 is required by the OPC UA security policy Basic256 when a server offers only that; SHA-256 is used whenever the policy allows |
| B305 AES-ECB | connector `lorawan` | the LoRaWAN specification defines frame-payload and key derivation on AES-128 blocks (ECB on single blocks); the connector only decrypts what the network server forwards |
| B321, B402 FTP | connector `file` | FTP is offered because old devices only speak it; FTPS (explicit TLS) is used when configured, and the manual tells sites to prefer SFTP or FTPS |
