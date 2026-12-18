#!/usr/bin/env bash
# Activate a previously accepted Qwen4 candidate and preserve the existing runtime for rollback.
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
[[ "$EUID" == 0 ]]
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$project"
evidence=$project/state/evidence/dual-boot-storage-20261204/qwen4
area=/srv/asrlab-data/qwen4-evaluation
uuid=83664310-3c14-487b-8fc2-804fd492cd3c
models=/srv/asrlab-data/ollama/models
model=qwen4:35b-a3b-q4_K_M
manifest=2590105c1e3ff8b0af8a47323af2ad954b1d4d547ff93b56ec765f9967d397cd
source_manifest=$area/models/manifests/registry.ollama.ai/library/qwen4/35b-a3b-q4_K_M
destination=$models/manifests-v2/ollama.com/library/qwen4/35b-a3b-q4_K_M
runtime=$evidence/runtime-0.40.21
prefix=/opt/asrlab/ollama/0.40.21
old=/opt/asrlab/ollama/0.40.19
config=/etc/systemd/system/ollama.service.d/95-asrlab-qwen4-runtime.conf
cli=/usr/local/bin/ollama
archive=$area/ollama-linux-amd64.tar.zst
rollback=0
registered=0

exec 9>/run/lock/asrlab-ollama-storage.lock
flock -n 9
api() {
    curl --disable --noproxy '*' --fail --silent --show-error --max-time 10 "http://127.0.0.1:11434/api/$1"
}
tags() {
    api tags | jq -S '[.models[] | {key: .name, value: .digest}] | from_entries'
}
operator() {
    runuser -u matisse -- env XDG_RUNTIME_DIR=/run/user/1000 \
        DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus PYTHONPATH="$project" "$@"
}
cleanup() {
    rc=$?
    trap - EXIT
    if (( rc != 0 && rollback == 1 )); then
        set +e
        if (( registered == 1 )); then
            operator python3 -B "$project/scripts/31_register_qwen4_dashboard.py" "$evidence" rollback
        fi
        systemctl stop ollama.service
        rm -f -- "$config" "$destination"
        ln -sfn -- "$old/bin/ollama" "$cli"
        systemctl daemon-reload
        systemctl reset-failed ollama.service >/dev/null 2>&1
        if systemctl start ollama.service && systemctl is-active --quiet ollama.service; then
            printf '%s\n' 'Restored the previous Ollama runtime and tag inventory.'
        else
            printf '%s\n' 'Restored the previous Ollama configuration; the service requires inspection.' >&2
        fi
    fi
    exit "$rc"
}
trap cleanup EXIT

[[ "$(findmnt -rn -M /srv/asrlab-data -o UUID,FSTYPE,SOURCE)" == "$uuid ext4 /dev/nvme0n1p6" ]]
runuser -u ollama -- /usr/local/libexec/asrlab-ollama-storage-check "$uuid"
[[ "$(readlink -f "$cli")" == "$old/bin/ollama" ]]
[[ "$(api version | jq -r .version)" == 0.40.19 ]]
[[ -d "$runtime" && ! -L "$runtime" && ! -e "$prefix" && ! -L "$prefix" ]]
[[ "$(stat -c %d "$runtime")" == "$(stat -c %d "${prefix%/*}")" ]]
[[ ! -e "$config" && ! -L "$config" && ! -e "$destination" && ! -L "$destination" ]]
(( $(df -B1 --output=avail / | tail -1) >= 15 * 1024**3 + 256 * 1024**2 ))
jq -e '["smoke","intervals","window","tool_call","tool_result","openclaw"] as $required |
       . as $summary | all($required[]; $summary[.].passed == true)' "$evidence/acceptance/summary.json"
printf '%s  %s\n' cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b "$archive" "$manifest" "$source_manifest" |
    sha256sum --check --strict
tags >"$evidence/live-before-tags.json"
cmp "$project/state/evidence/dual-boot-storage-20261204/models/verified/model-digests.after.json" \
    "$evidence/live-before-tags.json"
api ps | jq -e '.models | length == 0'
if systemctl --user --machine=matisse@.host is-active --quiet asrlab-qwen4-evaluation.service; then
    printf '%s\n' 'Stop. An isolated Qwen4 instance is still active.' >&2
    exit 1
fi
assert_idle() {
    api ps | jq -e '.models | length == 0'
    [[ -z "$(ss -Htn state established '( sport = :11434 )')" ]]
    operator python3 -B - "$project" <<'PY'
import sqlite3
import sys
from pathlib import Path

for relative in ('state/orchestration.sqlite3', 'state/native_openclaw/orchestration.sqlite3'):
    path = Path(sys.argv[1]) / relative
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
        if db.execute("select 1 from jobs where status in ('READY','RUNNING','RECONCILIATION_REQUIRED')").fetchone():
            raise SystemExit('Finish active or pending ASRLab jobs before the Ollama restart')
        if db.execute("select 1 from job_attempts where state='STARTED'").fetchone():
            raise SystemExit('A controller inference attempt is still started')
PY
}
assert_idle

# Keep the service at the previous version until the new model data and runtime are staged.
for spec in $(jq -r '[.config, .layers[]][] | .digest + "/" + (.size|tostring)' "$source_manifest"); do
    digest=${spec%/*}
    digest=${digest#sha256:}
    bytes=${spec#*/}
    [[ "$digest" =~ ^[a-f0-9]{64}$ && "$bytes" =~ ^[0-9]+$ ]]
    existing=$models/blobs/sha256-$digest
    if [[ ! -e "$existing" && ! -L "$existing" ]]; then
        pending=$(mktemp "$models/blobs/.asrlab-qwen4.XXXXXX")
        install -o ollama -g ollama -m 0640 -- "$area/models/blobs/sha256-$digest" "$pending"
        [[ "$(stat -c %s "$pending")" == "$bytes" ]]
        printf '%s  %s\n' "$digest" "$pending" | sha256sum --check --strict
        mv -T --no-clobber -- "$pending" "$existing"
        [[ ! -e "$pending" ]]
    else
        printf '%s  %s\n' "$digest" "$existing" | sha256sum --check --strict
    fi
done
manifest_blob=$models/blobs/sha256-$manifest
[[ ! -e "$manifest_blob" && ! -L "$manifest_blob" ]]
install -o ollama -g ollama -m 0640 -- "$source_manifest" "$manifest_blob"
sync -f "$models"

mv -T --no-clobber -- "$runtime" "$prefix"
[[ ! -e "$runtime" ]]
chown -hR root:root -- "$prefix"
chmod 0755 -- "$prefix"
chmod -R a+rX,go-w -- "$prefix"
printf '%s\n' cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b >"$prefix/.asrlab-release-sha256"
[[ -x "$prefix/bin/ollama" ]]

assert_idle
systemctl stop ollama.service
rollback=1
install -d -o ollama -g ollama -m 0750 -- "${destination%/*}"
ln -s -- "../../../../blobs/sha256-$manifest" "$destination"
chown -h ollama:ollama -- "$destination"
cat >"$config" <<EOF
[Service]
ExecStart=
ExecStart=$prefix/bin/ollama serve
EOF
chmod 0644 -- "$config"
systemctl daemon-reload
systemctl start ollama.service
for _ in {1..30}; do
    if api version >"$evidence/live-version.json" 2>/dev/null; then
        break
    fi
    sleep 1
done
jq -e '.version == "0.40.21"' "$evidence/live-version.json"
tags >"$evidence/live-after-tags.json"
jq -S --arg model "$model" --arg manifest "$manifest" '. + {($model): $manifest}' \
    "$evidence/live-before-tags.json" | diff -u - "$evidence/live-after-tags.json"
for name in $(jq -r 'keys[]' "$evidence/live-after-tags.json"); do
    jq -nc --arg model "$name" '{model:$model}' |
        curl --disable --noproxy '*' -fsS --max-time 30 -H 'Content-Type: application/json' \
            --data-binary @- http://127.0.0.1:11434/api/show |
        jq -e --arg name "$name" '{model:$name,details,capabilities}'
done
systemctl is-active ollama.service
systemctl is-enabled ollama.service
[[ "$(ss -Hlnt 'sport = :11434' | awk '{print $4}')" == 127.0.0.1:11434 ]]
pid=$(systemctl show -p MainPID --value ollama.service)
for setting in "OLLAMA_MODELS=$models" OLLAMA_HOST=127.0.0.1:11434 \
               OLLAMA_NO_CLOUD=1 OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1; do
    tr '\0' '\n' <"/proc/$pid/environ" | grep -Fx -- "$setting"
done
ln -sfn -- "$prefix/bin/ollama" "$cli"
operator bash "$project/scripts/27_verify_asrlab_storage_services.sh" >"$evidence/live-services.txt"
api ps | jq -e '.models | length == 0'
jq -nc --arg model "$model" '{
    model:$model, messages:[{role:"user",content:"Reply with exactly the single word READY."}],
    stream:false, keep_alive:0, think:false,
    options:{num_ctx:4096,num_predict:64,temperature:0}
}' | curl --disable --noproxy '*' -fsS --max-time 200 -H 'Content-Type: application/json' \
    --data-binary @- http://127.0.0.1:11434/api/chat >"$evidence/live-smoke.json"
jq -e --arg model "$model" '.done and .model == $model and (.message.content | gsub("^\\s+|\\s+$";"")) == "READY"' \
    "$evidence/live-smoke.json"
api ps | jq -e '.models | length == 0'
operator python3 -B "$project/scripts/31_register_qwen4_dashboard.py" "$evidence" register
registered=1
operator /home/matisse/.local/share/asrlab-openclaw/node/bin/node \
    "$project/scripts/32_verify_qwen4_dashboard.cjs" "$evidence/dashboard-models.json" |
    tee "$evidence/live-dashboard-browser.json"
chmod 0644 -- "$evidence"/live-{before-tags,after-tags,version}.json
sync -f "$evidence"
rollback=0
printf '%s\n' 'Activated Qwen4 while preserving all three original model digests and the original runtime.'
