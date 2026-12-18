#!/usr/bin/env bash
set -euo pipefail

model=nemotron-3.5-lightning:30b-a3b-q4_K_M
digest=e7a64ff15fb174c42b4f463e5c888c4f2c7b9cabf9e8d65a1c0874405426c1b2
declared_bytes=25430749387
weights_bytes=25430738944
api=http://127.0.0.1:11434
project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)

run() {
    local status=0
    printf '\n$' >&2
    printf ' %q' "$@" >&2
    printf '\n' >&2
    "$@" || status=$?
    printf '\n[exit %s]\n' "$status" >&2
    return "$status"
}

usage="Usage: $0 [--verify | --pull]"
if [[ $# -gt 1 || ( ${1---verify} != --verify && ${1-} != --pull ) ]]; then
    printf '%s\n' "$usage" >&2
    exit 2
fi

exec 9<"$project_dir"
run flock -n 9
run systemctl is-active ollama.service
tags=$(run curl --disable --noproxy '*' --fail --silent --show-error --max-time 10 "$api/api/tags")
model_count() {
    jq --exit-status --arg model "$model" '[.models[] | select(.name == $model)] | length'
}
if [[ $(model_count <<<"$tags") == 0 ]]; then
    if [[ ${1-} != --pull ]]; then
        printf 'The requested local model is missing: %s\n' "$model" >&2
        exit 1
    fi

    storage=$(systemctl show --property=Environment --value ollama.service | sed -n 's/.*OLLAMA_MODELS=\([^ ]*\).*/\1/p')
    [[ $storage == /var/lib/ollama/models ]] || { printf 'Unexpected Ollama storage path: %s\n' "$storage" >&2; exit 1; }
    free_bytes=$(df -B1 --output=avail -- "${storage%/*}" | awk 'NR == 2 {print $1}')
    if [[ ! $free_bytes =~ ^[0-9]+$ ]] || (( free_bytes < declared_bytes )); then
        printf 'Model storage needs %s bytes, available: %s\n' "$declared_bytes" "$free_bytes" >&2
        exit 1
    fi

    printf 'Storage available: %s bytes; manifest blobs: %s bytes.\n' "$free_bytes" "$declared_bytes"
    # The CLI writes continuous carriage-return progress. Preserve a bounded transcript.
    run env OLLAMA_HOST=127.0.0.1:11434 ollama pull "$model" 2>&1 | tr '\r' '\n' | awk '
        !length { next }
        /pulling [0-9a-f]+:/ { if (++progress % 100 != 1) next }
        { print; fflush() }
    '
    tags=$(run curl --disable --noproxy '*' --fail --silent --show-error --max-time 10 "$api/api/tags")
fi

run jq --exit-status --arg model "$model" --arg digest "$digest" \
    --argjson minimum_bytes "$weights_bytes" '
    [.models[] | select(.name == $model)] | if length != 1 then error("expected one exact tag") else .[0] end |
    if (.digest | sub("^sha256:"; "")) != $digest then error("model digest mismatch")
    elif .size < $minimum_bytes then error("model size is smaller than the weights blob")
    elif .details.quantization_level != "Q4_K_M" then error("unexpected quantization")
    else {name, digest, size, details} end
' <<<"$tags"

metadata=$(run curl --disable --noproxy '*' --fail --silent --show-error --max-time 30 \
    --header 'Content-Type: application/json' --data "{\"model\":\"$model\"}" "$api/api/show")
run jq --exit-status '
    .model_info as $info | $info["general.architecture"] as $architecture |
    if $architecture != "nemotron_h_moe" then error("unexpected architecture: \($architecture)")
    elif .details.quantization_level != "Q4_K_M" then error("unexpected quantization")
    else {architecture: $architecture, capabilities, details, parameters,
          context_length: $info[$architecture + ".context_length"],
          parameter_count: $info["general.parameter_count"]} end
' <<<"$metadata"
