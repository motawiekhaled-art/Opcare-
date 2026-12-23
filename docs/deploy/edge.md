# Edge gateway

A small computer at a site runs the edge agent with every Linux connector (about 60 types). It connects to the
platform's broker over TLS with its own account, so it can be on-premise or in Opcare's cloud. Values collected while
the link is down are kept on the gateway and sent when the link is back (store-and-forward, in the `edgedata` volume).

**Hardware:** x86-64 or ARM64 (for example an industrial PC, a Raspberry Pi 4/5 class box, or a Siemens IOT2050).
Docker 24 or later. The image is built for both (`linux/amd64`, `linux/arm64`; CI job `edge-arm64`).

## Install (15 minutes)

1. **On the server.** On an on-premise server:
   ```bash
   sudo python3 deploy/setup.py add-edge edge-02 --bundle --hostname daq.plant.local   # add --with-image for a gateway without internet
   sudo docker compose -f deploy/docker-compose.yml restart broker
   ```
   For the cloud, list the gateway in the release's values (`edgeGateways: [{id: edge-02, site: plant-1}]`,
   `helm upgrade`), then run `python deploy/helm/edge_bundle.py --release opcare -n opcare edge-02`.
2. **Copy** the zip (`deploy/secrets/edge-nodes/edge-02.zip`) to the gateway.
3. **On the gateway:** `unzip edge-02.zip -d opcare-edge && cd opcare-edge && sudo ./install.sh`. It gives the
   password file to the container's user only, loads the bundled image if there is one (offline), and starts the gateway.
4. **Open the link:** the gateway must reach the server's port 8883 (TCP, outbound from the gateway).
5. **On the screens:** sources whose **Edge node** is `edge-02` run on the gateway. Its status shows under Sources.

The bundle holds:
- `.env`: the broker, site and edge id;
- `docker-compose.yml`;
- `mqtt_password`: the gateway's own broker account;
- `site-ca.pem`: to trust the broker;
- `device-secrets/`: device passwords for sources on this gateway, as files named by their `*_ref`.

**In the cloud,** a gateway's account may publish only its own site's topics. The ACL is generated per gateway, and
CI job `fresh-install-cloud` checks that it refuses another site's topics.

## Day to day

- **Logs:** `docker compose logs -f`.
- **Upgrade:** set `OPCARE_VERSION` in `.env`, then `docker compose up -d`.
- **Restart:** the gateway comes back by itself (`restart: unless-stopped`).

## Gateways on Windows

The OPC Classic bridge (`bridges/opc-classic/install-bridge.ps1`) is a Windows gateway for OPC DA and HDA servers.
