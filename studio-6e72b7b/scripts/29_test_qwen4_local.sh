#!/usr/bin/env bash
# Test the verified Qwen4 package with its supported runtime in an isolated loopback instance.
set -Eeuo pipefail
umask 077
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
area=/srv/asrlab-data/qwen4-evaluation
evidence=$project/state/evidence/dual-boot-storage-20261204/qwen4
archive=$area/ollama-linux-amd64.tar.zst
runtime=$evidence/runtime-0.40.21
tag=$area/models/manifests/registry.ollama.ai/library/qwen4/35b-a3b-q4_K_M
port=11435
unit=asrlab-qwen4-evaluation.service
reserve=$((15 * 1024**3))

[[ "$EUID" != 0 && -O "$area" ]]
[[ "$(findmnt -rn -M /srv/asrlab-data -o UUID,FSTYPE)" == '83664310-3c14-487b-8fc2-804fd492cd3c ext4' ]]
[[ -f "$tag" && ! -L "$tag" ]]
mkdir -p -- "$evidence"
[[ ! -e "$runtime" && ! -e "$evidence/acceptance" ]]
printf '%s  %s\n' cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b "$archive" |
    sha256sum --check --strict
printf '%s  %s\n' 2590105c1e3ff8b0af8a47323af2ad954b1d4d547ff93b56ec765f9967d397cd "$tag" |
    sha256sum --check --strict

expanded=$(python3 -B - "$archive" <<'PY'
from pathlib import PurePosixPath
import subprocess
import sys
import tarfile

size = 0
with subprocess.Popen(['zstd', '-dqc', sys.argv[1]], stdout=subprocess.PIPE) as decompressor:
    with tarfile.open(fileobj=decompressor.stdout, mode='r|') as archive:
        for entry in archive:
            path = PurePosixPath(entry.name)
            if path.is_absolute() or '..' in path.parts or (path.parts and path.parts[0] not in ('bin', 'lib')):
                raise SystemExit(f'Unexpected archive path {path}')
            if entry.issym() or entry.islnk():
                target = PurePosixPath(entry.linkname)
                if target.is_absolute() or '..' in target.parts:
                    raise SystemExit(f'Unexpected archive link {path}')
            elif not (entry.isfile() or entry.isdir()):
                raise SystemExit(f'Unexpected archive entry {path}')
            size += ((entry.size + 4095) // 4096) * 4096
    while decompressor.stdout.read(1024**2):
        pass
    if decompressor.wait() != 0:
        raise SystemExit('Runtime archive decompression failed')
print(size)
PY
)
root_free=$(df -B1 --output=avail / | tail -1)
printf 'Runtime expansion: %s bytes. Root available before extraction: %s bytes.\n' "$expanded" "$root_free"
(( root_free - expanded >= reserve + 512 * 1024**2 ))
mkdir -m 0700 -- "$runtime"
tar --use-compress-program=zstd --extract --file="$archive" --directory="$runtime" \
    --no-same-owner --no-same-permissions
(( $(df -B1 --output=avail / | tail -1) >= reserve ))
[[ -x "$runtime/bin/ollama" ]]
[[ -z "$(ss -Hlnt "sport = :$port")" ]]
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:11434/api/ps | jq -e '.models | length == 0'
mkdir -p -- "$area/home"
systemd-run --user --unit="$unit" --service-type=exec \
    --property=NoNewPrivileges=yes --property=MemoryHigh=27G --property=MemoryMax=29G \
    --property=MemorySwapMax=512M --property=Restart=no --property=RuntimeMaxSec=30min \
    --setenv="HOME=$area/home" --setenv="OLLAMA_MODELS=$area/models" \
    --setenv="OLLAMA_HOST=127.0.0.1:$port" --setenv=OLLAMA_CONTEXT_LENGTH=4096 \
    --setenv=OLLAMA_NO_CLOUD=1 --setenv=OLLAMA_NUM_PARALLEL=1 --setenv=OLLAMA_MAX_LOADED_MODELS=1 \
    --setenv=OLLAMA_KEEP_ALIVE=3m "$runtime/bin/ollama" serve
cleanup() {
    rc=$?
    trap - EXIT
    systemctl --user stop "$unit" || true
    journalctl --user -u "$unit" --no-pager --output=cat |
        grep -Eiv 'authorization|127.0.0.1.*(token|key)' >"$evidence/runtime-journal.txt" || true
    exit "$rc"
}
trap cleanup EXIT
for _ in {1..30}; do
    if curl --noproxy '*' -fsS --max-time 3 "http://127.0.0.1:$port/api/version" \
            >"$evidence/runtime-version.json" 2>/dev/null; then
        break
    fi
    sleep 1
done
jq -e '.version == "0.40.21"' "$evidence/runtime-version.json"
[[ "$(ss -Hlnt "sport = :$port" | awk '{print $4}')" == "127.0.0.1:$port" ]]
cd "$project"
python3 -B -m benchmarks.qwen4_local_acceptance "$port" "${1:-$evidence/acceptance}"
