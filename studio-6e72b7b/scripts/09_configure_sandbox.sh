#!/usr/bin/env bash
set -euo pipefail
umask 077

project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
runtime=$HOME/.local/share/asrlab-openclaw
docker_runtime=$HOME/.local/share/asrlab-docker
phase=$runtime/phase05
mode=${1:---prepare}
case "$mode" in
    --cli)
        [[ $# -ge 3 ]]
        profile=$2
        resolved=$(realpath -e -- "$profile")
        if [[ $resolved == "$runtime/sdlc" ]]; then
            [[ ( $3 == config && ${4:-} == validate ) || ( $3 == sandbox && ${4:-} == explain ) ]]
        else
            [[ $resolved == "$phase"/smoke.* ]]
        fi
        shift 2
        exec env -i HOME="$runtime/cli-home" PATH="$docker_runtime/bin:$runtime/node/bin:/usr/sbin:/usr/bin:/bin" \
            TMPDIR="$runtime/tmp" XDG_RUNTIME_DIR="/run/user/$(id -u)" TZ=Europe/Istanbul \
            DOCKER_CONFIG="$docker_runtime/cli" DOCKER_HOST="unix:///run/user/$(id -u)/asrlab-docker/docker.sock" \
            OPENCLAW_CONFIG_PATH="$profile/openclaw.json" OPENCLAW_STATE_DIR="$profile/state" \
            OPENCLAW_DISABLE_BONJOUR=1 "$runtime/app/bin/openclaw" "$@"
        ;;
    --prepare|--prepare-mapped-writer) [[ $# -le 1 ]] ;;
    *) printf 'Usage: %s [--prepare | --prepare-mapped-writer | --cli <profile> <command ...>]\n' "$0" >&2; exit 2 ;;
esac

[[ $EUID != 0 && -d $runtime && ! -L $runtime && ! -L $phase ]]
mkdir -p "$phase" "$runtime/backups"
exec 9<"$phase"
flock -n 9
profile=$(mktemp -d "$phase/smoke.XXXXXXXX")
mkdir -p "$profile/state/logs" "$profile/sandboxes"
if [[ $mode == --prepare-mapped-writer ]]; then
    mkdir -m 0700 "$profile/workspace"
else
    # A subordinate UID writes here. The private ancestor blocks other host users.
    mkdir -m 0777 "$profile/workspace"
fi
backup=$(mktemp "$runtime/backups/openclaw.phase04.XXXXXXXX.json")
cp -- "$runtime/state/openclaw.json" "$backup"
python3 - "$runtime/state/openclaw.json" "$project/configs/sandbox.example.json" "$profile" "$mode" <<'PY'
import json
from pathlib import Path
import secrets
import sys

live, example, profile = map(Path, sys.argv[1:4])
base = json.loads(live.read_text())
policy = json.loads(example.read_text())
if base["tools"]["deny"] != ["*"]:
    raise SystemExit("The live Gateway is not in its inference-only configuration.")
output = {key: base[key] for key in ("agents", "models", "channels", "cron", "browser", "hooks",
                                   "discovery", "memory", "skills", "plugins", "update")}
output["gateway"] = {
    **base["gateway"],
    "auth": {"mode": "token", "token": secrets.token_urlsafe(48), "allowTailscale": False},
}
output["agents"]["defaults"].update(policy["agents"]["defaults"])
output["agents"]["defaults"]["workspace"] = str(profile / "workspace")
output["agents"]["defaults"]["sandbox"]["workspaceRoot"] = str(profile / "sandboxes")
if sys.argv[4] == "--prepare-mapped-writer":
    output["agents"]["defaults"]["sandbox"]["docker"]["user"] = "0:0"
output["tools"] = policy["tools"]
with (profile / "openclaw.json").open("x") as config:
    json.dump(output, config, indent=2)
    config.write("\n")
PY
printf 'Private backup: %s\n' "$backup"
printf 'Smoke profile: %s\n' "$profile"
"$0" --cli "$profile" config validate
"$0" --cli "$profile" sandbox explain --json
