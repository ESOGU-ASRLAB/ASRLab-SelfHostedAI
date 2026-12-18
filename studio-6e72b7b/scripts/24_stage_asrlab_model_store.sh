#!/usr/bin/env bash
# Stage a copy on the verified ext4 mount without touching the running Ollama store.
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
[[ "$EUID" == 0 && "$#" == 1 ]]
uuid=$1
source=/var/lib/ollama/models
mount_dir=/srv/asrlab-data
destination=$mount_dir/ollama/models
[[ "$(findmnt -rn -M "$mount_dir" -o UUID,FSTYPE,SOURCE)" == "$uuid ext4 /dev/nvme0n1p6" ]]
[[ "$(findmnt -rn -T "$source" -o SOURCE)" == /dev/nvme0n1p5 ]]
[[ "$(realpath "$source")" == "$source" && -d "$source" && ! -e "$destination" && ! -L "$destination" ]]
[[ "$(stat -c '%U:%G' "$mount_dir")" == root:root && ! -e "$mount_dir/ollama" && ! -L "$mount_dir/ollama" ]]
[[ "$(systemctl show -p User --value ollama.service)" == ollama ]]
systemctl is-active ollama.service
source_bytes=$(du -sB1 "$source" | awk '{print $1}')
target_free=$(df -B1 --output=avail "$mount_dir" | tail -n 1)
root_free=$(df -B1 --output=avail / | tail -n 1)
printf 'Source allocated bytes: %s. Target available bytes: %s. Root available bytes: %s.\n' "$source_bytes" "$target_free" "$root_free"
(( target_free >= source_bytes + 1024**3 && root_free >= 15 * 1024**3 + 32 * 1024**2 ))
if [[ -n "$(find "$source" -xdev ! -type d ! -type f ! -type l -print -quit)" ]]; then
    printf '%s\n' 'Unexpected special file in the model store.' >&2
    exit 1
fi
find "$source" -xdev -type l -printf 'Link %P -> %l\n'
install -d -o root -g root -m 0755 -- "$mount_dir/ollama"
install -d -o ollama -g ollama -m 0750 -- "$destination"
[[ "$(findmnt -rn -T "$destination" -o UUID,FSTYPE,SOURCE)" == "$uuid ext4 /dev/nvme0n1p6" ]]
rsync --archive --hard-links --acls --xattrs --numeric-ids --one-file-system --info=stats1 -- "$source/" "$destination/"
sync -f "$destination"
df -B1 --output=source,avail,target / "$mount_dir"
