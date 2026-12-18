#!/usr/bin/env bash
# Bind only the verified ASRLab ext4 data partition to its persistent mount.
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C

[[ "$EUID" == 0 && "$#" == 2 ]]
uuid=$1
evidence=$2
device=/dev/nvme0n1p6
mount_dir=/srv/asrlab-data
mount_unit=$(systemd-escape --path --suffix=mount "$mount_dir")
[[ "$uuid" =~ ^[a-f0-9-]{36}$ && -d "$evidence" ]]
[[ "$(readlink -f "$evidence")" == "$evidence" && "$(stat -c '%u:%a' "$evidence")" == 1000:700 ]]
[[ "$(blkid -p -s UUID -o value "$device")" == "$uuid" ]]
[[ "$(blkid -p -s TYPE -o value "$device")" == ext4 ]]
[[ "$(blkid -p -s LABEL -o value "$device")" == asrlab-data ]]
[[ "$(cat /sys/class/block/nvme0n1p6/start)" == 419670016 ]]
[[ "$(cat /sys/class/block/nvme0n1p6/size)" == 1321293824 ]]
[[ ! -e "$mount_dir" && ! -L "$mount_dir" && ! -e "$evidence/fstab.before" ]]
if findmnt --fstab --mountpoint "$mount_dir" >/dev/null || grep -Fq "UUID=$uuid" /etc/fstab; then
    printf '%s\n' 'The target mountpoint or UUID already appears in fstab.' >&2
    exit 1
fi

candidate=$(mktemp /etc/.fstab.asrlab.XXXXXX)
committed=0
created=0
cleanup() {
    rc=$?
    trap - EXIT
    set +e
    rm -f -- "$candidate"
    if (( rc != 0 && committed == 1 )); then
        printf '%s\n' 'Mount validation failed. Restoring the previous fstab.' >&2
        if systemctl is-active --quiet "$mount_unit"; then
            systemctl stop "$mount_unit"
        fi
        rollback=$(mktemp /etc/.fstab.asrlab-rollback.XXXXXX)
        cp --preserve=all "$evidence/fstab.before" "$rollback" &&
            mv -T -- "$rollback" /etc/fstab &&
            systemctl daemon-reload
    fi
    if (( rc != 0 && created == 1 )) && ! findmnt -rn -M "$mount_dir" >/dev/null; then
        rmdir -- "$mount_dir"
    fi
    exit "$rc"
}
trap cleanup EXIT
cp --preserve=all /etc/fstab "$evidence/fstab.before"
cp --preserve=all /etc/fstab "$candidate"
printf '\nUUID=%s %s ext4 defaults,nosuid,nodev,noexec,nofail,x-systemd.device-timeout=10s 0 2\n' \
    "$uuid" "$mount_dir" >>"$candidate"
install -d -m 0755 -o root -g root -- "$mount_dir"
created=1
runuser -u ollama -- test ! -w "$mount_dir"
findmnt --verify --tab-file "$candidate"
mv -T -- "$candidate" /etc/fstab
committed=1
systemctl daemon-reload
systemctl start "$mount_unit"
[[ "$(findmnt -rn -M "$mount_dir" -o UUID,FSTYPE,SOURCE)" == "$uuid ext4 $device" ]]
systemctl is-active "$mount_unit"
findmnt -rn -M "$mount_dir" -o SOURCE,TARGET,UUID,FSTYPE,OPTIONS
df -B1 --output=source,size,avail,target / "$mount_dir"
cp --preserve=all /etc/fstab "$evidence/fstab.after"
sync -f /etc/fstab
