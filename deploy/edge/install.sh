#!/bin/sh
# Start this Opcare edge gateway (roadmap 7.2). Run in this folder, as root (sudo): the password file is given to the
# container's user (10002) only, then the gateway starts and comes back by itself after reboots.
set -e
cd "$(dirname "$0")"
chown 10002:10002 mqtt_password && chmod 400 mqtt_password
chmod 444 site-ca.pem
mkdir -p device-secrets && chown -R 10002:10002 device-secrets && chmod 700 device-secrets
[ -f opcare-edge.tar ] && docker load -i opcare-edge.tar && PULL="--pull never"
docker compose up -d ${PULL:-}
echo "edge gateway started: docker compose logs -f"
