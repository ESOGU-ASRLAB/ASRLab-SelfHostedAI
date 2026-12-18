#!/usr/bin/env bash
set -euo pipefail

if [[ $# -gt 1 || ( $# -eq 1 && $1 != --install-missing ) ]]; then
    printf 'Usage: %s [--install-missing]\n' "$0" >&2
    exit 2
fi

run() {
    local status=0
    printf '\n$'
    printf ' %q' "$@"
    printf '\n'
    "$@" || status=$?
    printf '[exit %s]\n' "$status"
    return "$status"
}

source /etc/os-release
if [[ $ID != ubuntu ]]; then
    printf 'This dependency script requires Ubuntu.\n' >&2
    exit 1
fi

if ! run nvidia-smi --query-gpu=name,driver_version,compute_cap,memory.total,memory.used,memory.free,utilization.gpu --format=csv; then
    printf 'NVIDIA verification failed. Inspect the supported Ubuntu driver before making any changes.\n' >&2
    exit 1
fi

required_tools=(python3 git curl tar zstd lspci ss systemctl jq flock pgrep)
ubuntu_packages=(python3 git curl tar zstd pciutils iproute2 systemd jq util-linux procps)
missing_packages=()
for index in "${!required_tools[@]}"; do
    if ! run command -v "${required_tools[index]}"; then
        missing_packages+=("${ubuntu_packages[index]}")
    fi
done

ca_bundle=/etc/ssl/certs/ca-certificates.crt
if ! run test -s "$ca_bundle"; then
    missing_packages+=(ca-certificates)
fi

if (( ${#missing_packages[@]} )); then
    printf 'Missing Ubuntu dependencies: %s\n' "${missing_packages[*]}" >&2
    if [[ ${1-} != --install-missing ]]; then
        exit 1
    fi
    run sudo apt-get update
    run sudo apt-get install --no-install-recommends "${missing_packages[@]}"
    for tool in "${required_tools[@]}"; do run command -v "$tool"; done
    run test -s "$ca_bundle"
fi

run lspci -nnk -d 10de:
run cat /proc/driver/nvidia/version
run python3 --version
run python3 -c 'import json, ssl, urllib.request; assert json.loads("{\"ok\": true}")["ok"]; print(ssl.OPENSSL_VERSION)'
run git --version
run git hash-object --stdin </dev/null
run curl --version
run tar --version
run zstd --version
run ss --version
run systemctl --version
run jq --version
run flock --version
run pgrep --version
