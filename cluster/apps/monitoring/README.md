# Monitoring

Prometheus, Alertmanager and Grafana (kube-prometheus-stack plus the Grafana chart),
Loki for logs, and a Vector agent that ships pod and journal logs to Loki. Check the
live stack with `python3 scripts/verify-monitoring.py`.

**Monitoring an app** (logs, metrics, traces, dashboards and alerts for something
deployed from this or another repository): [APPS.md](APPS.md).

| Piece | Where | Notes |
|---|---|---|
| Prometheus, Alertmanager, node and kube-state metrics | `kube-prometheus-stack/` | No Thanos; 30 days, 10 GB retention. |
| Grafana | `grafana/` | Datasources and dashboards come from git; UI edits do not persist. |
| Loki | `loki/` | Single binary, filesystem storage, 30 days. |
| Vector agent | `vector/agent/` | DaemonSet writing straight to Loki. Skips Loki's and its own pods. |
| mqtt-exporter | `mqtt-exporter/` | Zigbee2MQTT device state from MQTT, independent of Home Assistant. |
| Grafana MCP server | `mcp-grafana/` | Prometheus and Loki queries for Sproozi's SRE runs, at `mcp-grafana.${DOMAIN}` (LAN only). Holds no credential: each call brings a Grafana token, Viewer for Sproozi ([sproozi README](../sproozi/README.md#prometheus-and-loki)). |
| UniFi Poller | `unpoller/` | Access points, radios (channel, utilisation, retries), clients and WAN from the UniFi gateway (`unpoller_*`), with a view-only key. Wi-Fi alerts are in `alerts/network-rules.yaml`; the channels and keys in [networking/README.md](../networking/README.md#wi-fi-channels). |
| smartctl-exporter | `smartctl-exporter/` | SMART health of vecna's NVMe and HDD; [Disk health](#disk-health). |
| Alert rules and routing | `alerts/` | |
| OpenTelemetry collector, Tempo | `otel-collector/`, `tempo/` | OTLP in; traces to Tempo, metrics to Prometheus (`otel_`), logs to Loki ([APPS.md](APPS.md)). |
| Postgres (CloudNativePG) | `cluster/core/cloudnative-pg/` | Every instance in any namespace is scraped; dashboard and `alerts/postgres-rules.yaml`. |
| Envoy Gateway | `cluster/apps/networking/envoy-gateway/monitoring.yaml` | Proxy and controller metrics, per route; Envoy dashboards. |
| Off-site backups (Longhorn to R2) | `cluster/core/longhorn/` | `alerts/backup-rules.yaml`: target down, a missed nightly backup, the bucket over its 100 GB budget, retention not pruning. Size and age from kube-state-metrics on Longhorn's BackupVolume objects. |

## Dashboards

The Grafana sidecar loads every ConfigMap labelled `grafana_dashboard: "1"`, in **any
namespace**, into the folder named by its `grafana_folder` annotation. Grafana's
own home page is `Home` (`grafana/dashboards/home/home.json`).

Build or change a dashboard in the Grafana UI, export it as JSON (Share → Export,
with "Export for sharing externally" **off**), and commit the JSON. Saved UI
changes to a provisioned dashboard are lost on restart.

Reference datasources by these UIDs, which Grafana derives from the datasource names:

| Datasource | UID |
|---|---|
| Prometheus | `PBFA97CFB590B2093` |
| Loki | `P8E80F9AEF21F6940` |

### In this repo

Put the JSON under `grafana/dashboards/<folder>/` and list it in
`grafana/kustomization.yaml`: add the file to that folder's `configMapGenerator`
entry, or add a new entry with its own `grafana_folder` annotation. The generator
turns off Flux variable substitution, which would otherwise eat Grafana's and
PromQL's `$` syntax.

### From another repo (e.g. ashes / andrewmccall/survival)

Ship a ConfigMap from that repo's own Flux path, in any of its namespaces:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: ashes-dashboard
  namespace: ashes-prod
  labels:
    grafana_dashboard: "1"
  annotations:
    grafana_folder: Ashes
data:
  ashes.json: |
    { ...exported dashboard JSON... }
```

A kustomize `configMapGenerator` with `files:` keeps the JSON in its own file. The
ashes Flux Kustomizations (`cluster/apps/ashes/overlays.yaml`) do no variable
substitution. A Flux Kustomization with `postBuild` substitution needs the
`kustomize.toolkit.fluxcd.io/substitute: disabled` annotation on the ConfigMap.

## Metrics and alerts from any namespace

Prometheus selects every ServiceMonitor, PodMonitor and PrometheusRule in the
cluster, without label selectors. An app or an external repo adds scraping and
alerts by shipping those resources next to its workloads.

Alertmanager's one receiver is **Hermes**: warning and critical alerts, except the
house device alerts the k3s upgrade gate also ignores, go to its webhook. Hermes
triages each with Sproozi and asks Andrew on Telegram whether to fix, ignore or be
reminded later (`cluster/apps/hermes/README.md#alert-triage`). That receiver and
its route are in `kube-prometheus-stack/helmrelease.yaml` (`alertmanager.config`),
because the token header needs Alertmanager's own `http_headers`. Keep the
excluded alert names there in step with `cluster/core/system-upgrade/server-plan.yaml`.
To add another channel, put an AlertmanagerConfig in `alerts/` (any namespace's
alerts reach it, because `alertmanagerConfigMatcherStrategy: None` is set in
`kube-prometheus-stack/`) with its credentials in a SOPS secret. `Watchdog` still
goes nowhere; a dead man's switch would notice a broken channel.

| `severity` | Meaning |
|---|---|
| `critical` | Something people rely on is down |
| `warning` | Needs attention; blocks the Monday k3s upgrade (`cluster/core/system-upgrade/`) unless labelled `blocks_upgrade: "false"`, for problems outside the cluster such as Wi-Fi |
| `info`, `none` | Inhibition and dashboards only |

Give every new rule a `severity` and a `summary` annotation, and a `description`
when the fix is not obvious. Before adding a rule, check that the chart's defaults
lack it (`kubectl get prometheusrule -n monitoring`): node, pod, volume, target,
Prometheus and Alertmanager failures are already covered.

## Disk health

`smartctl-exporter` (prometheus-community chart, a privileged DaemonSet with its
own smartctl; the host has none) reads four drives on vecna:

| Device | Drive | Holds |
|---|---|---|
| `nvme0` | Crucial P2 500 GB, `CT500P2SSD8`, rated 150 TBW | OS, containerd, CI runners, Longhorn's fast disk (prod and dev Postgres) |
| `sda` to `sdc`, in port order | Seagate IronWolf 4 TB, `ST4000VN006` | `/mnt/bulk0` |
| ″ | Two HPE/Micron 240 GB SSDs, `MK000240GWEZF` | `/mnt/scratch`, one RAID 0 array (`/dev/md/scratch`): Prometheus, Loki, Tempo, CI, the Ashes map database and its builds |

The SATA names follow the board's ports, so they change when a cable moves: go by the
`model_name` and `serial_number` in the alert (`ansible/inventory/host_vars/vecna/disks.yml` lists them).

Its device filter (`^(nvme\d+|sd[abc])$`) skips the Longhorn volumes, which appear as
iSCSI `IET VIRTUAL-DISK`s. Metrics carry only `device`; `smartctl_device` has the
`model_name` and `serial_number`, which every alert joins in.

`alerts/disk-health-rules.yaml`:

| Alert | Fires when | Severity |
|---|---|---|
| `DiskWearHigh` / `DiskWearCritical` | `smartctl_device_percentage_used` ≥ 80 / ≥ 90 for 1h | warning / critical |
| `DiskWearOutProjected` | 100% wear under 180 days away, for 1 day | warning |
| `DiskSpareLow` / `DiskSpareExhausted` | `smartctl_device_available_spare` within 10 points of / at or below `..._threshold` | warning / critical |
| `DiskCriticalWarning` | `smartctl_device_critical_warning` ≠ 0 | critical |
| `DiskSmartFailed` | `smartctl_device_smart_status` ≠ 1 (SMART overall health failed) | critical |
| `DiskMediaErrors` | `smartctl_device_media_errors` rose in the last day | critical |
| `DiskBadSectorsIncreasing` | HDD `Reallocated_Sector_Ct`, `Current_Pending_Sector` or `Offline_Uncorrectable` rose in the last day | warning |
| `DiskTemperatureHigh` | above the drive's warning temperature for 30m (NVMe `op_limit_max`, 70°C; HDD 55°C) | warning |
| `DiskHealthExporterDown` / `DiskHealthNVMeMissing` | the exporter is not scraped / reports no NVMe wear | warning |

The projection divides the wear left by wear per byte so far
(`percentage_used / smartctl_device_bytes_written`) times the 7-day write rate
from node-exporter (`node_disk_written_bytes_total`). At the
2.5 TB a week of late 2026 (28% used, 63 TB written) it is about 450 days. A
warning holds the Monday k3s upgrade, so a projection under 180 days does too until
the writes drop or the drive is replaced.

`smartctl_device_num_err_log_entries` is not alerted: on the P2 it counts millions
of benign admin-queue "Invalid Field in Command" errors from polling.

To replace a drive: check the off-site backups are current (`alerts/backup-rules.yaml`),
then for the NVMe plan downtime for the node and Longhorn's fast disk
(`cluster/core/longhorn/README.md`); for the HDD copy `/mnt/bulk0` off first.

## Logs

LogQL labels on pod logs: `namespace`, `pod`, `container`, `app`
(`app.kubernetes.io/name`), `instance`, `node`, `stream` (`stdout`/`stderr`),
`source="kubernetes"`. Host journal logs carry `source="journal"`, `node` and `unit`.
Each line is exactly what the container wrote, so `| json` parses an app's own JSON
fields. Vector's metadata stays out of the line: it was 95% of the bytes and tripped
Loki's rate limit. Loki's and Vector's own
logs stay out of Loki: Loki logs every rejected write, and shipping that back
formed a loop that filled the ingestion limit. Use `kubectl logs` for them.

The Vector `vector` and `loki` sinks need a scheme in the address
(`http://...`). Without one, Vector 0.61 fails every request with
`client error (Connect)`, which silently dropped logs for a week. `LogsNotReachingLoki`
and `VectorSinkErrors` now alert on it.

## The house

- **Home Assistant** metrics come from its `prometheus:` integration. That block
  lives in `configuration.yaml` on HA's config volume, **not in git**. Prometheus
  authenticates with a "Prometheus" long-lived token
  (`scripts/configure-prometheus-ha-token.py`, which writes
  `cluster/apps/house/home-assistant/prometheus-token.sops.yaml`). If
  `HomeAssistantDown` fires while HA works, the token was revoked.
- **Zigbee** metrics come from `mqtt-exporter`. Each device is a `topic` label,
  `zigbee2mqtt_<friendly name>`. Device availability needs
  `ZIGBEE2MQTT_CONFIG_AVAILABILITY_ENABLED` on zigbee2mqtt. Mains devices are
  offline after 10 minutes unheard, battery devices after 25 hours.
- `ZigbeeDeviceOffline` leaves out bulbs (names containing light, lamp or bedside),
  because they are switched off at the wall, and Zigbee groups. The group names are
  listed in `alerts/house-rules.yaml` and in the Zigbee table on the Home dashboard;
  update both when you add a group.
