#!/usr/bin/env bash
# Operator-authorized GPT entry 6 on the Crucial NVMe. Run once.
set -Eeuo pipefail
umask 077
trap 'printf "Stopped at line %s with exit code %s. Inspect the saved GPT evidence before retrying.\n" "$LINENO" "$?" >&2' ERR

[[ "$EUID" == 0 && "$#" == 1 ]]
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C

disk=/dev/nvme0n1
partition=/dev/nvme0n1p6
evidence=$1
start=419670016
end=1740963839
sectors=1321293824
linux_guid=0fc63daf-8483-4772-8e79-3d69d8477de4
label=asrlab-data
spec="start=$start, size=$sectors, type=$linux_guid, name=\"$label\""

[[ -d "$evidence" && "$(realpath "$evidence")" == "$evidence" ]]
[[ "$(stat -c '%u:%a' "$evidence")" == 1000:700 ]]
[[ "$(findmnt -nro MAJ:MIN --target "$evidence")" == "$(findmnt -nro MAJ:MIN --mountpoint /)" ]]
[[ ! -e "$evidence/before.sfdisk" && ! -e "$evidence/before.gpt" ]]
[[ "$(lsblk -dn -o MODEL "$disk" | xargs)" == CT1000P3PSSD8 ]]
[[ "$(blockdev --getss "$disk")" == 512 ]]
[[ "$(readlink -f "$(findmnt -nr -o SOURCE --mountpoint /)")" == /dev/nvme0n1p5 ]]
[[ "$(readlink -f "$(findmnt -nr -o SOURCE --mountpoint /boot/efi)")" == /dev/nvme0n1p1 ]]
if findmnt -nr -S /dev/nvme0n1p3 || findmnt -nr -S /dev/nvme0n1p4; then
    printf '%s\n' 'A Windows partition is mounted. Stop before writing.' >&2
    exit 1
fi
[[ ! -e "$partition" && ! -e /sys/class/block/nvme0n1p6 ]]
(( start + sectors - 1 == end && start % 2048 == 0 ))
root_free=$(df -B1 --output=avail / | tail -n 1)
(( root_free >= 15 * 1024**3 + 16 * 1024**2 ))

printf '%s  %s\n' 23ff34df219588dab8f43be9df1fd0835d3582a12235e8da5e3a2491b82b7e5a "$evidence/pre-shrink.sfdisk" |
    sha256sum --check --strict
sfdisk --version
mke2fs -V
sfdisk --verify "$disk"
sfdisk --dump "$disk" >"$evidence/before.sfdisk"
sed -E '/^\/dev\/nvme0n1p3 /s/size= *1740724224,/size=   419430400,/' \
    "$evidence/pre-shrink.sfdisk" | diff -u - "$evidence/before.sfdisk"
sgdisk --backup="$evidence/before.gpt" "$disk"
[[ -s "$evidence/before.gpt" ]]
sha256sum -- "$evidence/before.sfdisk" "$evidence/before.gpt"
sync -f "$evidence"

free_gap() {
    sfdisk --list-free --output Start,End,Sectors "$disk" |
        awk -v start="$start" -v end="$end" -v sectors="$sectors" '
            $1 == start && $2 == end && $3 == sectors { print; matches++ }
            END { exit(matches != 1) }'
}

free_gap
options=(--append --partno 6 --no-reread --no-tell-kernel --wipe never --wipe-partitions never --lock=yes)
printf '%s\n' "$spec" | sfdisk --no-act "${options[@]}" "$disk"
sfdisk --dump "$disk" | diff -u "$evidence/before.sfdisk" -
free_gap
printf '%s\n' "$spec" | sfdisk "${options[@]}" "$disk"
sfdisk --verify "$disk"
sfdisk --dump "$disk" >"$evidence/after.sfdisk"
grep -v "^$partition " "$evidence/after.sfdisk" | diff -u "$evidence/before.sfdisk" -
sfdisk --json "$disk" | python3 -c '
import json, sys
disk = json.load(sys.stdin)["partitiontable"]
target, first, count, guid, label = sys.argv[1:]
parts = disk["partitions"]
assert len(parts) == 6
part, = (part for part in parts if part["node"] == target)
assert (part["start"], part["size"], part["type"].lower(), part["name"]) == (int(first), int(count), guid, label)
print("Verified GPT entry", part)
' "$partition" "$start" "$sectors" "$linux_guid" "$label"

if [[ ! -e /sys/class/block/nvme0n1p6 ]]; then
    partx --add --nr 6 "$disk"
fi
udevadm settle --timeout=20
[[ -b "$partition" ]]
[[ "$(lsblk -dn -o PKNAME "$partition")" == nvme0n1 ]]
[[ "$(cat /sys/class/block/nvme0n1p6/partition)" == 6 ]]
[[ "$(cat /sys/class/block/nvme0n1p6/start)" == "$start" ]]
[[ "$(cat /sys/class/block/nvme0n1p6/size)" == "$sectors" ]]
[[ "$(blockdev --getsize64 "$partition")" == "$((sectors * 512))" ]]
if findmnt -nr -S "$partition"; then
    printf 'Unexpected mount on %s. Stop before format.\n' "$partition" >&2
    exit 1
fi
signatures=$(wipefs --no-act --noheadings --output TYPE,OFFSET "$partition")
if [[ -n "$signatures" ]]; then
    printf 'Unexpected signatures on %s. Stop before format.\n%s\n' "$partition" "$signatures" >&2
    exit 1
fi
mkfs.ext4 -q -L "$label" -m 1 -E nodiscard "$partition"
blkid -p "$partition" | tee "$evidence/partition.blkid"
[[ "$(blkid -p -s TYPE -o value "$partition")" == ext4 ]]
[[ "$(blkid -p -s LABEL -o value "$partition")" == "$label" ]]
sfdisk --dump "$disk" | diff -u "$evidence/after.sfdisk" -
( cd "$evidence" && sha256sum before.sfdisk before.gpt after.sfdisk partition.blkid >SHA256SUMS && sha256sum --check SHA256SUMS )
chmod 0644 -- "$evidence"/{before.sfdisk,before.gpt,after.sfdisk,partition.blkid,SHA256SUMS}
sync -f "$evidence"
printf 'Created and verified only %s.\n' "$partition"
