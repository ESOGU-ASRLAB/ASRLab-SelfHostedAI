#!/usr/bin/env bash
# Cut over only Ollama, restoring its previous configuration if any check fails.
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C

[[ "$EUID" == 0 && "$#" == 2 ]]
uuid=$1
evidence=$2
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source=/var/lib/ollama/models
mount_dir=/srv/asrlab-data
destination=$mount_dir/ollama/models
mount_unit=$(systemd-escape --path --suffix=mount "$mount_dir")
service=ollama.service
dropin_dir=/etc/systemd/system/ollama.service.d
dropin=$dropin_dir/90-asrlab-model-storage.conf
guard=/usr/local/libexec/asrlab-ollama-storage-check
base_url=http://127.0.0.1:11434
stopped=0
masked=0
installed_guard=0
installed_dropin=0

exec 9>/run/lock/asrlab-ollama-storage.lock
flock -n 9
[[ "$uuid" =~ ^[a-f0-9-]{36}$ && "$(realpath "$evidence")" == "$evidence" ]]
[[ "$(stat -c '%u:%a' "$evidence")" == 1000:700 ]]
[[ ! -e "$dropin" && ! -L "$dropin" && ! -e "$guard" && ! -L "$guard" ]]
[[ ! -e "$evidence/model-digests.before.json" && ! -e "$evidence/copy-verification.json" ]]
[[ "$(systemctl show -p User --value "$service")" == ollama ]]
[[ "$(findmnt -rn -M "$mount_dir" -o UUID,FSTYPE,SOURCE)" == "$uuid ext4 /dev/nvme0n1p6" ]]
[[ "$(findmnt -rn -T "$destination" -o UUID,SOURCE)" == "$uuid /dev/nvme0n1p6" ]]
root_free=$(df -B1 --output=avail / | tail -n 1)
(( root_free >= 15 * 1024**3 + 32 * 1024**2 ))

api() {
    curl --noproxy '*' --fail --silent --show-error --max-time 5 "$base_url/$1"
}
verify_registry() {
    local path=$1
    python3 -B - "$project/scripts/21_verify_ollama_manifest_backup.py" "$path" <<'PY'
import json
import runpy
import sys
from pathlib import Path

expected = runpy.run_path(sys.argv[1])['PINNED']
observed = json.loads(Path(sys.argv[2]).read_text())
if observed != expected:
    raise SystemExit('Local model digests do not match the three approved tags')
print(f'Verified {len(observed)} local Ollama tag digests.')
PY
}
registry() {
    api api/tags | jq -S '[.models[] | {key: .name, value: .digest}] | from_entries'
}
idle() {
    runuser -u matisse -- python3 -B - "$project" <<'PY'
import sqlite3
import sys
from pathlib import Path

for path in ('state/orchestration.sqlite3', 'state/native_openclaw/orchestration.sqlite3'):
    with sqlite3.connect((Path(sys.argv[1]) / path).as_uri() + '?mode=ro', uri=True) as db:
        active, = db.execute(
            "select count(*) from jobs where status in ('READY','RUNNING','RECONCILIATION_REQUIRED')"
        ).fetchone()
        started, = db.execute("select count(*) from job_attempts where state = 'STARTED'").fetchone()
    print(f'{path}: {active} active or pending jobs and {started} started attempts.')
    if active or started:
        raise SystemExit('ASRLab is not idle')
PY
    api api/ps | jq -e '.models | length == 0'
    [[ -z "$(ss -Htn state established '( sport = :11434 )')" ]]
}
check_live() {
    local path=$1 pid
    for _ in {1..15}; do
        if registry >"$path.tmp" 2>/dev/null; then
            mv -T -- "$path.tmp" "$path"
            break
        fi
        sleep 1
    done
    cmp -- "$evidence/model-digests.before.json" "$path"
    verify_registry "$path"
    pid=$(systemctl show --property MainPID --value "$service")
    [[ "$pid" =~ ^[1-9][0-9]*$ ]]
    for setting in "OLLAMA_MODELS=$destination" "OLLAMA_HOST=127.0.0.1:11434" \
                   OLLAMA_NO_CLOUD=1 OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1; do
        tr '\0' '\n' <"/proc/$pid/environ" | grep -Fx -- "$setting"
    done
    [[ "$(ss -Hlnt 'sport = :11434' | awk '{print $4}')" == 127.0.0.1:11434 ]]
    runuser -u ollama -- "$guard" "$uuid"
    (( $(df -B1 --output=avail / | tail -n 1) >= 15 * 1024**3 ))
    df -B1 --output=source,avail,target / "$mount_dir"
}
rollback() {
    local rc=$?
    trap - EXIT
    if (( rc != 0 && stopped == 1 )); then
        set +e
        printf '%s\n' 'Cutover check failed. Restoring the original Ollama service configuration.' >&2
        systemctl stop "$service"
        if (( masked == 1 )); then
            systemctl unmask --runtime "$mount_unit"
        fi
        if (( installed_dropin == 1 )); then
            rm -- "$dropin"
        fi
        if (( installed_guard == 1 )); then
            rm -- "$guard"
        fi
        systemctl daemon-reload
        systemctl reset-failed "$service" >/dev/null 2>&1
        if systemctl start "$service" && systemctl is-active "$service"; then
            printf '%s\n' 'Original Ollama service restarted.'
        else
            printf '%s\n' 'Original configuration restored. Ollama requires service inspection.' >&2
        fi
    fi
    exit "$rc"
}
trap rollback EXIT

registry >"$evidence/model-digests.before.json"
verify_registry "$evidence/model-digests.before.json"
idle
systemctl stop "$service"
stopped=1
rsync --archive --hard-links --acls --xattrs --numeric-ids --one-file-system --itemize-changes \
    -- "$source/" "$destination/"
python3 -B "$project/scripts/25_verify_asrlab_model_copy.py" \
    "$source" "$destination" "$evidence/copy-verification.json"
sync -f "$destination"

install -d -o root -g root -m 0755 -- "${guard%/*}" "$dropin_dir"
install -o root -g root -m 0755 -- "$project/configs/systemd/asrlab-ollama-storage-check" "$guard"
installed_guard=1
runuser -u ollama -- "$guard" "$uuid"
cat >"$evidence/ollama-storage.conf" <<EOF
[Unit]
RequiresMountsFor=$destination
BindsTo=$mount_unit
After=$mount_unit
AssertPathIsMountPoint=$mount_dir

[Service]
Environment=OLLAMA_MODELS=$destination
ExecStartPre=$guard $uuid
ReadWritePaths=$destination
ReadOnlyPaths=$source
EOF
install -o root -g root -m 0644 -- "$evidence/ollama-storage.conf" "$dropin"
installed_dropin=1
systemd-analyze verify "$service"
systemctl daemon-reload
systemctl start "$service"
check_live "$evidence/model-digests.after.json"

# Simulate loss of the mount and confirm the enabled Ollama unit cannot start.
systemctl stop "$mount_unit"
if systemctl is-active --quiet "$service" || findmnt -rn -M "$mount_dir" >/dev/null; then
    printf '%s\n' 'Mount loss did not stop Ollama as expected.' >&2
    exit 1
fi
runuser -u ollama -- test ! -w "$mount_dir"
[[ ! -e "$mount_dir/ollama" ]]
systemctl mask --runtime "$mount_unit"
masked=1
if systemctl start "$service"; then
    printf '%s\n' 'Ollama unexpectedly started without the data mount.' >&2
    exit 1
fi
if systemctl is-active --quiet "$service" || findmnt -rn -M "$mount_dir" >/dev/null; then
    printf '%s\n' 'The masked-mount test returned an unexpected active unit.' >&2
    exit 1
fi
printf '%s\n' 'Verified Ollama stops on mount loss and cannot start while the mount is unavailable.'
systemctl unmask --runtime "$mount_unit"
masked=0
systemctl reset-failed "$service" >/dev/null 2>&1 || true
systemctl start "$service"
check_live "$evidence/model-digests.recovered.json"
sha256sum -- "$evidence"/copy-verification.json "$evidence"/ollama-storage.conf "$evidence"/model-digests.*.json
chmod 0644 -- "$evidence"/copy-verification.json "$evidence"/ollama-storage.conf "$evidence"/model-digests.*.json
sync -f "$evidence"
printf '%s\n' 'Ollama cutover and mount recovery passed. Original local store retained for rollback.'
