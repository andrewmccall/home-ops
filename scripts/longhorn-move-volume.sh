#!/bin/bash
# Move a single-replica Longhorn volume to the disks with another tag, live: add a replica there,
# wait for it to rebuild, drop the old one. Usage: longhorn-move-volume.sh <volume> <tag>
# (volume: the PV name, pvc-...; tag: ssd, hdd or scratch). See cluster/core/longhorn/README.md.
set -euo pipefail
V=$1 TAG=$2 NS=longhorn NODE=${NODE:-vecna}
k() { kubectl -n $NS "$@"; }

targets=$(k get nodes.longhorn.io "$NODE" -o json | TAG=$TAG python3 -c '
import json, os, sys
node = json.load(sys.stdin)
for name, disk in node["spec"]["disks"].items():
    if os.environ["TAG"] in disk["tags"]:
        print(node["status"]["diskStatus"][name]["diskUUID"], end=" ")')
[ -n "$targets" ] || { echo "no disk on $NODE has the tag $TAG"; exit 1; }
[ "$(k get volumes.longhorn.io "$V" -o jsonpath='{.status.state} {.status.robustness} {.spec.numberOfReplicas}')" = "attached healthy 1" ] \
  || { echo "$V must be attached and healthy, with one replica"; exit 1; }

# The copy takes the volume's snapshots with it, so it needs the volume's actual size (snapshots
# included), not the size the app sees. Leave a tenth spare for the writes that come in meanwhile.
need=$(k get volumes.longhorn.io "$V" -o jsonpath='{.status.actualSize}')
free=$(k get nodes.longhorn.io "$NODE" -o json | TAG=$TAG python3 -c '
import json, os, sys
node = json.load(sys.stdin)
print(max(node["status"]["diskStatus"][name]["storageAvailable"]
          for name, disk in node["spec"]["disks"].items() if os.environ["TAG"] in disk["tags"]))')
[ $((need + need / 10)) -le "$free" ] || {
  echo "$V holds $((need >> 30)) GiB with its snapshots; the $TAG disk has $((free >> 30)) GiB free."
  echo "Delete its old snapshots in the Longhorn UI first, or pick another disk."; exit 1; }

# "<replica> <disk> <state>" for replicas on (reps new) or off (reps old) the target disks.
reps() {
  k get replicas.longhorn.io -l longhornvolume="$V" \
    -o jsonpath='{range .items[*]}{.metadata.name} {.spec.diskID} {.status.currentState}{"\n"}{end}' \
    | awk -v want="$1" -v t="$targets" 'BEGIN { n = split(t, a, " "); for (i = 1; i <= n; i++) on[a[i]] }
        NF && (($2 in on) ? "new" : "old") == want'
}
old=$(reps old | awk '{print $1}')
[ -n "$old" ] || { echo "$V is already on $TAG"; exit 0; }

restore() { k patch settings.longhorn.io replica-soft-anti-affinity --type merge -p '{"value":"false"}' >/dev/null; }
trap restore EXIT
k patch settings.longhorn.io replica-soft-anti-affinity --type merge -p '{"value":"true"}' >/dev/null
k patch volumes.longhorn.io "$V" --type merge -p "{\"spec\":{\"diskSelector\":[\"$TAG\"],\"numberOfReplicas\":2}}" >/dev/null
start=$SECONDS done=
while [ $((SECONDS - start)) -lt 7200 ]; do
  rw=$(k get engines.longhorn.io -l longhornvolume="$V" -o jsonpath='{.items[0].status.replicaModeMap}' | { grep -o '"RW"' || true; } | wc -l)
  if [ "$rw" -ge 2 ] && reps new | grep -q ' running$'; then done=1; break; fi
  sleep 10
done
[ -n "$done" ] || { echo "rebuild did not finish; volume left with 2 replicas"; reps old; reps new; exit 1; }
k patch volumes.longhorn.io "$V" --type merge -p '{"spec":{"numberOfReplicas":1}}' >/dev/null
k delete replicas.longhorn.io "$old"
echo "moved $V to $TAG after ~$((SECONDS - start))s"
