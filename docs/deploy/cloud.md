# Cloud (Kubernetes, Helm)

`deploy/helm/opcare` installs the following in any Kubernetes 1.27+ (EKS, AKS, GKE, k3s on a VM, or the customer's
own):

| Part | What it is |
|---|---|
| Platform | one replica; TLS ends at the ingress |
| TimescaleDB | a StatefulSet, or a managed PostgreSQL |
| Mosquitto | the broker for the edge gateways (TLS, password, a per-gateway ACL) |
| Licence server | optional, for Opcare's own cloud |
| Network policies | the database and the broker's plain listener take connections from the platform only |

Several customers share one installation through the platform's customers (`docs/security/multi-site-and-sso.md`).
The broker also keeps them apart: each gateway may publish and read only its own site's topics.

## Install (20 minutes)

```bash
docker build -f platform/Dockerfile -t registry.example.com/opcare/daq-platform:1.0.0 . && docker push …
helm install opcare deploy/helm/opcare -n opcare --create-namespace --wait \
  --set image.platform=registry.example.com/opcare/daq-platform \
  --set ingress.enabled=true --set ingress.host=daq.example.com --set ingress.className=nginx \
  --set broker.hostname=mqtt.example.com \
  --set "edgeGateways[0].id=zq-edge-01" --set "edgeGateways[0].site=zqa" \
  --set-file licence.file=zq.opcare-licence
kubectl get secret opcare-secrets -n opcare -o jsonpath='{.data.admin_password}' | base64 -d; echo
```

- **DNS:** point `daq.example.com` at the ingress, and `mqtt.example.com` at the `opcare-broker-tls` LoadBalancer
  (port 8883).
- **HTTPS:** use cert-manager (`ingress.annotations`) or an existing TLS Secret (`ingress.tlsSecret`).
- **Generated secrets** are made once and kept across upgrades (`helm.sh/resource-policy: keep`): passwords, the
  site CA and the broker certificate.
- **Managed database:** `--set database.external.url=postgresql://opcare@db.example.com:5432/opcare`
  `--set database.external.passwordSecret=opcare-db`.

**Edge gateways:** add each to `edgeGateways` (`helm upgrade`), then run
`python deploy/helm/edge_bundle.py --release opcare -n opcare zq-edge-01` and continue as in [edge.md](edge.md).

**Opcare's licence server:** `--set licenceServer.enabled=true --set licenceServer.host=licences.opcareservices.com`.
Copy issued licence files into its volume (`kubectl cp x.opcare-licence opcare/<pod>:/srv/licences/`).

**CI:** job `fresh-install-cloud`:
1. builds the images;
2. starts a kind cluster and installs the chart, with the licence server;
3. checks the broker ACL with two gateways of different customers;
4. runs a gateway from its bundle on the runner, as a site would;
5. verifies values, licence and time.
