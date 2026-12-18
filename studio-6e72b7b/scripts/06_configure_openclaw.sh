#!/usr/bin/env bash
set -euo pipefail
umask 077

project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
runtime=$HOME/.local/share/asrlab-openclaw
state=$runtime/state
config=$state/openclaw.json
cli=$runtime/app/bin/openclaw
unit=asrlab-openclaw-phase04.service
environment=(env -i "HOME=$runtime/cli-home" "PATH=$runtime/node/bin:/usr/bin:/bin"
    "OPENCLAW_STATE_DIR=$state" "OPENCLAW_CONFIG_PATH=$config" "TMPDIR=$runtime/tmp" "TZ=Europe/Istanbul"
    "OPENCLAW_DISABLE_BONJOUR=1")

mode=${1:---configure}
if [[ $mode == --cli ]]; then
    shift
    exec "${environment[@]}" "$cli" "$@"
fi
if [[ $# -gt 1 || ( $mode != --configure && $mode != --start ) ]]; then
    printf 'Usage: %s [--configure | --start | --cli <command ...>]\n' "$0" >&2
    exit 2
fi
[[ $EUID != 0 && -x $cli && -d $runtime && ! -L $runtime && ! -L $state ]]

if [[ $mode == --start ]]; then
    "${environment[@]}" "$cli" config validate
    if systemctl --user is-active --quiet "$unit"; then
        "${environment[@]}" "$cli" gateway health
        exit
    fi
    [[ -z $(ss -H -lnt 'sport = :18789') ]] || { printf 'Port 18789 is occupied.\n' >&2; exit 1; }
    exec systemd-run --user --collect --unit="$unit" --description='ASRLab Phase 04 local inference gateway' \
        --property=Restart=no --property=NoNewPrivileges=yes --property=UMask=0077 \
        --working-directory="$runtime" "${environment[@]}" "$cli" gateway run
fi

mkdir -p "$state/logs" "$runtime/workspace" "$runtime/tmp"
exec 9<"$runtime"
flock -n 9
python3 - "$project/configs/openclaw.example.json" "$config" "$runtime/workspace" "$runtime/backups" "${environment[@]}" "$cli" <<'PY'
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

example, target, workspace, backups = map(Path, sys.argv[1:5])
environment, cli = sys.argv[5:-1], sys.argv[-1]
if target.is_symlink() or (target.exists() and not target.is_file()):
    raise SystemExit("The isolated configuration path is not a regular file.")
desired = json.loads(example.read_text(encoding="utf-8"))
desired["agents"]["defaults"]["workspace"] = str(workspace)
prior = None
if target.exists():
    prior_bytes = target.read_bytes()
    prior = json.loads(prior_bytes)
    token = prior.get("gateway", {}).get("auth", {}).get("token", "")
else:
    token = ""
desired["gateway"]["auth"]["token"] = token if isinstance(token, str) and re.fullmatch(
    r"[A-Za-z0-9_-]{43,}", token
) else secrets.token_urlsafe(48)

if desired == prior and target.stat().st_mode & 0o777 == 0o600:
    print("Isolated ASRLab config already matches; backup not needed.")
else:
    with tempfile.TemporaryDirectory(prefix="config-check-", dir=target.parent) as stage:
        pending = Path(stage) / target.name
        with pending.open("x", encoding="utf-8") as out:
            json.dump(desired, out, indent=2)
            out.write("\n")
        subprocess.run(
            [*environment, f"OPENCLAW_CONFIG_PATH={pending}", cli, "config", "validate"], check=True,
        )
        if prior is None:
            print("New isolated profile; no previous configuration to back up.")
        else:
            backups.mkdir(mode=0o700, exist_ok=True)
            now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            backup = backups / f"openclaw.{now}.json"
            with backup.open("xb") as saved:
                saved.write(prior_bytes)
            print(f"Configuration backup: {backup}")
        pending.replace(target)
        print(f"Prepared configuration: {target}")
PY
"${environment[@]}" "$cli" config validate
