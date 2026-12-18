#!/usr/bin/env bash
# Run from a physical Ubuntu terminal as matisse. Sudo reads the NVMe and EFI.
# All generated files are staged locally and copied to a new WD archive directory.
# Redirects intentionally remain unprivileged so evidence belongs to the operator.
# shellcheck disable=SC2024
set -euo pipefail
umask 077

if [[ "$(id -un)" != matisse || "$EUID" == 0 ]]; then
    printf '%s\n' 'Run this as matisse from the workstation console.' >&2
    exit 1
fi

disk=/dev/nvme0n1
windows=/dev/nvme0n1p3
recovery=/dev/nvme0n1p4
archive='/media/matisse/New Volume/ASRLab-Archive'

[[ "$(lsblk -dn -o PTUUID "$disk")" == b69d375e-ce44-42c9-8a4b-b4da64d066a7 ]]
[[ "$(lsblk -dn -o PARTUUID "$windows")" == 04b85b6d-efea-4240-a53c-b41f12712976 ]]
[[ "$(lsblk -dn -o PARTUUID "$recovery")" == 13836bc0-3f94-47a5-93f1-f416fb4ba452 ]]
[[ "$(findmnt -rn -o SOURCE -M /boot/efi)" == /dev/nvme0n1p1 ]]
[[ "$(findmnt -rn -o SOURCE -T "$archive")" == /dev/sda1 ]]
[[ "$(lsblk -dn -o UUID /dev/sda1)" == F01A12D61A1299A4 ]]
[[ "$(realpath "$archive")" == "$archive" && -d "$archive" && -w "$archive" ]]
for partition in "$windows" "$recovery"; do
    if findmnt -rn -S "$partition" >/dev/null; then
        printf 'Stop. %s is mounted.\n' "$partition" >&2
        exit 1
    fi
done
root_free=$(df -B1 --output=avail /tmp | tail -n 1)
(( root_free >= 15 * 1024 * 1024 * 1024 + 256 * 1024 * 1024 ))

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
work=$(mktemp -d /tmp/asrlab-dual-boot-backup.XXXXXX)
trap 'rm -rf -- "$work"' EXIT

sudo -v
sudo -- /usr/sbin/sfdisk --verify "$disk" >"$work/GPT_VERIFY.txt" 2>&1
sudo -- /usr/sbin/sfdisk --dump "$disk" >"$work/NVME_GPT.sfdisk"
# The binary backup holds both headers, the protective MBR and the GPT entry array.
: >"$work/NVME_GPT.bin"
: >"$work/NVME_GPT.check"
sudo -- /usr/sbin/sgdisk --backup="$work/NVME_GPT.bin" "$disk" >"$work/GPT_EXPORT.txt"
sudo -- /usr/sbin/sgdisk --backup="$work/NVME_GPT.check" "$disk" >"$work/GPT_RECHECK.txt"
cmp "$work/NVME_GPT.bin" "$work/NVME_GPT.check"
rm -- "$work/NVME_GPT.check"
sudo -- /usr/bin/tar -C /boot/efi -cf - EFI >"$work/EFI.tar"
sudo -- /usr/bin/tar -C /boot/efi --compare --file="$work/EFI.tar" >"$work/EFI_COMPARE.txt"
tar -tf "$work/EFI.tar" >"$work/EFI_CONTENTS.txt"
grep -Fxi 'EFI/ubuntu/shimx64.efi' "$work/EFI_CONTENTS.txt" >/dev/null
grep -Fxi 'EFI/Microsoft/Boot/bootmgfw.efi' "$work/EFI_CONTENTS.txt" >/dev/null

efibootmgr -v | awk '/^Boot(Current|Order|Next):/ || /^Boot[0-9]/{sub(/\.efi\).*/, ".efi)"); print}' >"$work/UEFI_ENTRIES.txt"
/usr/bin/findmnt -rn -o SOURCE,TARGET,FSTYPE -M /boot/efi >"$work/EFI_MOUNT.txt"
for partition in "$windows" "$recovery"; do
    filename="${partition##*/}"
    if sudo -- /usr/sbin/blkid -p "$partition" >"$work/${filename}-blkid.txt" 2>&1; then rc=0; else rc=$?; fi
    printf 'blkid=%s\n' "$rc" >"$work/${filename}-exit.txt"
    if sudo -- /usr/bin/ntfs-3g.probe --readonly "$partition" >"$work/${filename}-probe.txt" 2>&1; then rc=0; else rc=$?; fi
    printf 'ntfs-3g.probe=%s\n' "$rc" >>"$work/${filename}-exit.txt"
    if sudo -- /usr/bin/ntfsinfo -m "$partition" >"$work/${filename}-ntfsinfo.txt" 2>&1; then rc=0; else rc=$?; fi
    printf 'ntfsinfo=%s\n' "$rc" >>"$work/${filename}-exit.txt"
done

out="$archive/dual-boot-admin-$(TZ=Europe/Istanbul date '+%Y%m%d-%H%M%S')"
mkdir -m 700 -- "$out"

copy_verified() {
    local source=$1 destination=$2 file
    for file in "$source"/*; do
        install -m 600 -- "$file" "$destination/${file##*/}" || return
    done
    (cd "$source" && sha256sum -- *) >"$destination/SHA256SUMS" || return
    (cd "$destination" && sha256sum --check SHA256SUMS) || return
    sync -f "$destination"
}

# Commit boot and partition evidence before checking the independent model store.
copy_verified "$work" "$out"
printf 'Verified GPT, EFI and partition evidence in %s\n' "$out"

model_stage="$work/ollama"
mkdir -- "$model_stage"
if python3 -B "$script_dir/21_verify_ollama_manifest_backup.py" "$model_stage" >"$model_stage/RESULT.txt" 2>&1; then
    model_status=VERIFIED
else
    model_status=INCOMPLETE
fi
printf '%s\n' "$model_status" >"$model_stage/STATUS.txt"
mkdir -m 700 -- "$out/ollama"
copy_verified "$model_stage" "$out/ollama"
cat "$out/ollama/RESULT.txt"
printf 'Ollama manifest status: %s\n' "$model_status"
printf '%s\n' 'Windows user files and Windows-native checks are separate from this export.'
[[ "$model_status" == VERIFIED ]]
