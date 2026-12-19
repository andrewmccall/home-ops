# AGENTS

Flux GitOps for the k3s cluster on vecna: `cluster/` is applied by Flux, `ansible/` sets up hosts.
Cluster setup and DNS domain: `cluster/README.md`.

- **Storage.** Before adding or changing a PersistentVolumeClaim, StorageClass or anything Longhorn,
  read `cluster/core/longhorn/README.md`: which disk each class uses, which volumes go to the
  encrypted off-site backup, and volume moves and labels made by hand that git does not record.
- **Postgres.** The CloudNativePG operator and its CRDs come from the HelmRelease in
  `cluster/core/cloudnative-pg/`. Read its README before upgrading the operator: each upgrade
  restarts every Postgres instance, and downgrades are unsupported.
- **Exposing a service.** Before adding a route or a namespace, a NetworkPolicy, publishing
  anything on the internet, or touching DNS, the Gateways or the Cloudflare tunnel, read
  `cluster/apps/networking/README.md`: routes attach to the `internal` or `external` Gateway,
  `external` (public) also needs a namespace label, and pods are reachable from the LAN unless
  a NetworkPolicy closes them.
- **Wi-Fi and UniFi keys.** Before recommending a Wi-Fi channel, handling a Wi-Fi or
  Zigbee link-quality alert, or adding a UniFi key, read
  `cluster/apps/networking/README.md#wi-fi-channels`: 2.4 GHz stays off Zigbee's channel
  and 5 GHz off radar channels, and channels are set by hand in the UniFi app.
- **Logins.** Before giving an app a login, or changing users, groups or who may use an app,
  read `cluster/apps/authentik/README.md`: Authentik is the single OIDC login, configured by
  blueprints in git; users live only in Authentik.
- **Monitoring.** Before adding a dashboard (here or from another repo), alert rule, scrape
  target or log query, or touching Grafana, Prometheus, Alertmanager, Loki or Vector, read
  `cluster/apps/monitoring/README.md`. To monitor an app (its logs, metrics, OTLP traces,
  Gateway traffic, Postgres), read `cluster/apps/monitoring/APPS.md`.
- **Dependency updates.** Before adding an image or changing when or how something updates,
  read `cluster/README.md#updates-and-maintenance-windows`: a 7-day release cooldown, nightly
  automerges, a Sunday batch for images Renovate cannot date, and gated k3s upgrades at 01:00
  on Monday. Prefer an image's Docker Hub source.
- **Check before committing.** `python scripts/verify-releases.py --base origin/main` renders every
  HelmRelease and fails on errors Flux would hit; CI runs it as `validate`.
