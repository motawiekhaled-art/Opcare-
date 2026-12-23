# Edge gateways

An edge gateway is a small computer (x86-64 or ARM64) at a site, running the edge agent and its connectors. It reads
the site's devices and sends the values to the server or the cloud over MQTT with TLS (port 8883).

## Adding one

On the server:

```bash
python3 deploy/setup.py add-edge <name> --bundle            # add --with-image when the gateway has no internet
```

This makes the gateway's own broker account (allowed to publish only for its own site), the broker's certificate,
and an archive with `install.sh`. Copy the archive to the gateway and run `sudo ./install.sh`. The gateway then
appears with its edge id, and sources can be placed on it.

## Store-and-forward

When the link to the server is down, the gateway keeps the values in its store (the `edgedata` volume) and sends them,
in order and with their original times, when the link is back. Size the gateway's disk for the longest outage you
expect: roughly the values per second × the bytes per value × the seconds of outage.

## Good practice

- One gateway per site or building; one per 20,000 tags at most.
- Give the gateway two interfaces where the site allows: one on the field network, one towards the server. Nothing
  comes in to it from the server side.
- Keep its clock right (NTP): values carry the gateway's time.
- Upgrade gateways one at a time; they keep buffering while they restart.
