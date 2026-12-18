#!/usr/bin/env bash
# Read-only service and registry checks for the storage integration.
set -euo pipefail
umask 077
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
mount_dir=/srv/asrlab-data
uuid=83664310-3c14-487b-8fc2-804fd492cd3c
system=(ollama.service ssh.service rustdesk.service)
user=(asrlab-docker-rootless.service asrlab-openclaw-phase04.service asrlab-native-worker.service asrlab-native-dashboard.service)
printf 'Boot ID: %s\n' "$(cat /proc/sys/kernel/random/boot_id)"
[[ "$(findmnt -rn -M "$mount_dir" -o UUID,FSTYPE)" == "$uuid ext4" ]]
findmnt -rn -M "$mount_dir" -o SOURCE,UUID,FSTYPE,TARGET,OPTIONS
for unit in "${system[@]}"; do
    printf '%s ' "$unit"
    systemctl is-active "$unit"
    systemctl is-enabled "$unit"
done
for unit in "${user[@]}"; do
    printf '%s ' "$unit"
    systemctl --user is-active "$unit"
    systemctl --user is-enabled "$unit"
done
[[ "$(loginctl show-user "$(id -un)" -p Linger --value)" == yes ]]
"$project/scripts/07_install_docker.sh" --verify
"$project/scripts/06_configure_openclaw.sh" --cli gateway health --json | jq -e 'select(.ok) | {ok}'
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:19001/health | jq -e '.ok'
python3 -B - "$project" <<'PY'
import json
from pathlib import Path
import runpy
import sqlite3
import sys
from urllib.request import ProxyHandler, Request, build_opener

project = Path(sys.argv[1])
expected = runpy.run_path(str(project / 'scripts/21_verify_ollama_manifest_backup.py'))['PINNED']
opener = build_opener(ProxyHandler({}))
with opener.open('http://127.0.0.1:11434/api/tags', timeout=5) as response:
    observed = {row['name']: row['digest'] for row in json.load(response)['models']}
for model, digest in expected.items():
    if observed.get(model) != digest:
        raise SystemExit(f'Missing or changed pinned model {model}')
    request = Request('http://127.0.0.1:11434/api/show',
                      data=json.dumps({'model': model}).encode(),
                      headers={'Content-Type': 'application/json'})
    with opener.open(request, timeout=15) as response:
        details = json.load(response)['details']
        print(model, digest, details['format'], details['quantization_level'])
for path in ('state/orchestration.sqlite3', 'state/native_openclaw/orchestration.sqlite3'):
    with sqlite3.connect((project / path).as_uri() + '?mode=ro', uri=True) as db:
        active, = db.execute(
            "select count(*) from jobs where status in ('READY','RUNNING','RECONCILIATION_REQUIRED')"
        ).fetchone()
        started, = db.execute("select count(*) from job_attempts where state = 'STARTED'").fetchone()
    print(f'{path}: {active} active or pending jobs and {started} started attempts.')
    if active or started:
        raise SystemExit('ASRLab has jobs or attempts requiring review')
PY
listeners=$(ss -Hlnt '( sport = :2375 or sport = :2376 or sport = :11434 or sport = :18789 or sport = :19001 )')
printf '%s\n' "$listeners"
awk '
    $4 == "127.0.0.1:11434" { ollama++; next }
    $4 == "127.0.0.1:18789" { gateway++; next }
    $4 == "[::1]:18789" { next }
    $4 == "127.0.0.1:19001" { dashboard++; next }
    { unexpected=1 }
    END { exit (ollama != 1 || gateway != 1 || dashboard != 1 || unexpected) }
' <<<"$listeners"
[[ -n "$(ss -Hlnt 'sport = :22')" ]]
printf '%s\n' 'SSH is listening on port 22. RustDesk service is active.'
efibootmgr -v | awk '/^Boot(Current|Order|Next):/ || /^Boot[0-9]/{sub(/\.efi\).*/, ".efi)"); print}'
root_free=$(df -B1 --output=avail / | tail -n 1)
(( root_free >= 15 * 1024**3 ))
df -B1 --output=source,avail,target / "$mount_dir"
