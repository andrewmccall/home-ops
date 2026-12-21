# Longhorn storage

vecna has three Longhorn disks, chosen by tag:

| Disk | Path | Tag | Class | For |
| --- | --- | --- | --- | --- |
| `default-disk-…` | `/var/lib/longhorn/` (NVMe) | `ssd` | `longhorn` (default) | Everything with random I/O: Home Assistant, Zigbee2MQTT, Mosquitto, game databases, Minecraft |
| `bulk0` | `/mnt/bulk0` (4 TB IronWolf, 5400 rpm) | `hdd` | `longhorn-hdd`, `longhorn-hdd-scratch` | Large, rebuildable or append-mostly data |
| `scratch` | `/mnt/scratch` (two 240 GB SATA SSDs, RAID 0: 447 GB) | `scratch` | `longhorn-scratch` | Prometheus, Loki, Tempo, CI runners, the Ashes map database and its builds: heavy writes, and data we can lose or rebuild |

The default class selects `ssd` (`persistence.defaultDiskSelector` in `helmrelease.yaml`), so a
new volume never lands on the spinning disk by accident. `longhorn-hdd` has one replica, `Retain`,
and sits outside the `daily-snapshot` group. For job scratch claims (the Ashes map rebuild) use `longhorn-scratch` (SSD) or
`longhorn-hdd-scratch`: both delete the volume with its claim and are never snapshotted
or backed up. On `longhorn` a scratch volume still attached at 03:00/03:30 is
snapshotted and sent off-site.

## The disks are set up by Ansible

`ansible/inventory/host_vars/vecna/disks.yml` lists every disk: the drive (by serial number), its
mount and its tag. `ansible-playbook disks.yaml` mounts the drives and sets the paths and tags in
Longhorn, which keeps them in its own `Node` object, where Flux can't reach. To add a drive, see
`ansible/README.md#drives`.

The two scratch SSDs (HPE MK000240GWEZF, fitted 2026-12-19) are striped into one array, `/dev/md/scratch`
(RAID 0, since 2026-12-20), so one volume can be bigger than either drive: the Ashes map database
of the whole world is. **Losing either drive loses everything on both**, and `longhorn-scratch` volumes
are never backed up: only put data there that can be rebuilt or lost. The map database is rebuilt by
its build job (hours, for the world). They have their own tag because Longhorn picks between disks with
the same tag by free space: sharing `ssd` would put CI's writes, about four fifths of all the NVMe got,
back beside the databases.

## Volumes moved by hand

These were made on the default class, and a StatefulSet's volume claim template can't change
class, so they were moved by changing the Longhorn volume's `diskSelector`:
`scripts/longhorn-move-volume.sh <pv name> <tag>`, while the app runs. **Git does not record
this.** If one of these claims is deleted and recreated, it comes back on the ssd; move it again
with the script.

A move copies the volume's snapshots too, so a volume can need far more room than the app uses: in
December 2026 map-db used 105 GB but brought 400 GB of old snapshots and filled the scratch array,
which stopped every volume on it. The script now refuses a move the target disk has no room for.
map-db went back to the hdd. On 2026-12-21, with its dead data dropped (5 GB left), it was recreated
on the array from a dump instead of moved, so it brought no snapshots (survival `kubernetes/AGENTS.md`,
"Resizing map-db").

| Namespace | Claim | Tag | Why |
| --- | --- | --- | --- |
| monitoring | `prometheus-kube-prometheus-stack-prometheus-db-…-0` | `scratch` | Constant writes, kept off the NVMe; faster dashboards than on the hdd |
| monitoring | `storage-loki-0` | `scratch` | Same |
| monitoring | `storage-tempo-0` | `scratch` | Same |
| house | `esp-home-cache` | `hdd` | Build cache; slower firmware builds are fine |

The three monitoring volumes hold up to 30 days of history and have no off-site backup: if their
SSD fails, that history is gone and they start again empty.

Prometheus is also out of the daily snapshots (Longhorn volume label
`recurring-job-group.longhorn.io/no-snapshots=enabled` in place of `default`): its churn made
7 snapshots cost 40 GB, and nobody restores metrics from a snapshot. Re-apply the label if the
volume is recreated.

## Settings to know

- `storage-minimal-available-percentage` is 25 (cluster-wide): Longhorn won't place a replica on
  a disk that would be left under 25 % free, so about 2.95 TB of `bulk0` is allocatable.
- `storage-over-provisioning-percentage` is 200 (`helmrelease.yaml`): the sizes of a disk's volumes
  may add up to twice the disk, since volumes are thin. Real use is what the 25 % floor checks.
- `bulk0` reserves 0 bytes; the 25 % floor is the margin.
- `replica-soft-anti-affinity` stays `false`. The move script turns it on for the move (it needs
  two replicas on one node for a moment) and back off after.

## Off-site backups

Every night at 03:30 Longhorn backs up the volumes in the `default` group
(`recurring-jobs.yaml`, `daily-backup`), keeps 14, and uploads only the blocks that
changed. The target is the R2 bucket `vecna-backup` in Cloudflare's EU jurisdiction
(`s3://vecna-backup@auto/`); `backup-target.sops.yaml` holds its endpoint and a token
for that bucket only.

- Encryption at rest is Cloudflare's, with keys Cloudflare manages. R2 has no
  customer-managed keys, and Longhorn cannot send the per-request keys of SSE-C, so
  client-side encryption would need a gateway in front of the bucket.
- Not backed up: `longhorn-hdd` volumes (`bulk-none`: once the ashes map, rebuilt from
  OSM), Prometheus (`no-snapshots`), the scratch classes, and the `snapshot-only` volumes below. Detached
  volumes are skipped.

### Restoring

A volume, with vecna up: Longhorn UI > Backup > pick the backup > Restore, then point
the workload's claim at the new volume (or restore in place over a detached volume).

Everything, after losing vecna: rebuild the node and Flux (the SOPS age key is needed
to decrypt the token), let Longhorn come up, and the backups reappear in the UI within
`pollInterval` (5 minutes). Restore each volume before its app starts, or scale the
app down first. Keep the age key outside vecna.

## Volumes labelled by hand

Longhorn volume labels are not in git. These were changed on 2026-11-10 and 2026-11-11; a recreated
claim comes back in the `default` group and is backed up off-site until relabelled.

| Namespace | Claim | Group | Why |
| --- | --- | --- | --- |
| monitoring | `storage-loki-0` | `snapshot-only` | Logs; 30 days, rebuildable |
| monitoring | `storage-tempo-0` | `snapshot-only` | Traces |
| house | `esp-home-cache` | `snapshot-only` | Build cache |
| house | `home-assistant-whisper-data` | `snapshot-only` | Downloaded speech model |
| house | `home-assistant-piper-data` | `snapshot-only` | Downloaded voice |
| ashes-dev | `game-db-1` | `snapshot-only` | Dev database; only prod is backed up off-site |

```bash
kubectl -n longhorn label volumes.longhorn.io <pv-name> \
  recurring-job-group.longhorn.io/snapshot-only=enabled recurring-job-group.longhorn.io/default-
```
