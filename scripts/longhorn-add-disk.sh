#!/bin/bash
# Format an empty SATA drive, mount it and give it to Longhorn. ERASES THE DRIVE. Run as root on vecna:
#   longhorn-add-disk.sh <serial number> <name> <tag>     e.g. longhorn-add-disk.sh 172619346C84 build0 build
# Refuses a drive that has partitions, a filesystem or a user. See cluster/core/longhorn/README.md.
set -euo pipefail
SERIAL=$1 NAME=$2 TAG=$3 NODE=${NODE:-vecna} MNT=/mnt/$2
K="k3s kubectl -n longhorn"
links=(/dev/disk/by-id/ata-*_"$SERIAL")
[ ${#links[@]} = 1 ] && [ -b "${links[0]}" ] || { echo "no single drive with serial $SERIAL"; exit 1; }
DEV=$(readlink -f "${links[0]}")
[ "$(lsblk -n "$DEV" | wc -l)" = 1 ] && [ -z "$(wipefs -n "$DEV")" ] && [ -z "$(lsblk -no MOUNTPOINT "$DEV" | tr -d ' \n')" ] \
  && [ -z "$(ls "/sys/block/${DEV##*/}/holders")" ] && ! fuser -s "$DEV" || { echo "$DEV ($SERIAL) is in use or not empty"; exit 1; }
[ ! -e "$MNT" ] && ! grep -q " $MNT " /etc/fstab || { echo "$MNT already exists"; exit 1; }
[ -z "$($K get nodes.longhorn.io "$NODE" -o jsonpath="{.spec.disks.$NAME}")" ] || { echo "Longhorn already has a disk $NAME"; exit 1; }

sfdisk -q "$DEV" <<< 'label: gpt
type=linux'
udevadm settle
mkfs.ext4 -q -m 0 -L "$NAME" "${DEV}1"
udevadm settle
# Locked while nothing is mounted on it: with the drive missing, Longhorn would otherwise
# start an empty stand-in disk in this folder, on the root filesystem.
mkdir "$MNT" && chattr +i "$MNT"
cp -p /etc/fstab "/etc/fstab.before-$NAME"
# nofail: vecna still boots when the drive is dead.
echo "UUID=$(blkid -s UUID -o value "${DEV}1") $MNT ext4 defaults,nofail,x-systemd.device-timeout=30s 0 2" >> /etc/fstab
systemctl daemon-reload
mount "$MNT"
findmnt -no SOURCE "$MNT" | grep -qx "${DEV}1" || { echo "$MNT is not the new drive"; exit 1; }

$K patch nodes.longhorn.io "$NODE" --type merge -p "{\"spec\":{\"disks\":{\"$NAME\":{\"path\":\"$MNT\",\"allowScheduling\":true,\"evictionRequested\":false,\"storageReserved\":0,\"diskType\":\"filesystem\",\"tags\":[\"$TAG\"]}}}}" >/dev/null
for _ in $(seq 60); do
  s=$($K get nodes.longhorn.io "$NODE" -o jsonpath="{range .status.diskStatus.$NAME.conditions[*]}{.type}={.status} {end}")
  [[ $s == *Ready=True* && $s == *Schedulable=True* ]] && { echo "$NAME ready: $DEV ($SERIAL) at $MNT, tag $TAG"; exit 0; }
  sleep 5
done
echo "$NAME was added but is not ready: $s"; exit 1
