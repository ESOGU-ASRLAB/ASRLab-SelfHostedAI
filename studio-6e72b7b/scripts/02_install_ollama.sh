#!/usr/bin/env bash
set -euo pipefail

version=0.40.19
archive_size=1649689331
archive_sha256=8eb99f9dd91c82f4c51a2c891415bfbdf07bd43f627d82514c47dfd613d2070f
archive_url="https://github.com/ollama/ollama/releases/download/v$version/ollama-linux-amd64.tar.zst"
project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
unit_source=$project_dir/configs/ollama.service
unit_path=/etc/systemd/system/ollama.service
prefix=/opt/asrlab/ollama/$version
cli=/usr/local/bin/ollama
api=http://127.0.0.1:11434
socket_filter='sport = :11434'

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

run() {
    local status=0
    printf '\n$' >&2
    printf ' %q' "$@" >&2
    printf '\n' >&2
    "$@" || status=$?
    printf '[exit %s]\n' "$status" >&2
    return "$status"
}

api_get() {
    curl --disable --noproxy '*' --fail --silent --show-error --max-time 5 "$api/$1"
}

check_unit() {
    local fragment
    fragment=$(run systemctl show --property=FragmentPath --value ollama.service)
    [[ -z $fragment || $fragment == "$unit_path" ]] || fail "Existing Ollama unit: $fragment"
    [[ -z $(run systemctl show --property=DropInPaths --value ollama.service) ]] || fail 'Ollama has existing systemd overrides.'
    if [[ -e $unit_path || -L $unit_path ]]; then
        if [[ -L $unit_path ]] || ! run cmp -- "$unit_source" "$unit_path"; then
            fail 'Existing Ollama service differs from the ASRLab unit.'
        fi
    fi
}

verify() {
    local version_response tags_response listeners main_pid servers effective_env
    check_unit
    run test -x "$cli"
    run env OLLAMA_HOST=127.0.0.1:11434 "$cli" --version
    run systemctl is-active ollama.service
    run systemctl is-enabled ollama.service
    run systemctl --no-pager --lines=0 status ollama.service
    version_response=$(run api_get api/version)
    tags_response=$(run api_get api/tags)
    printf 'API version: %s\nAPI tags: %s\n' "$version_response" "$tags_response"
    effective_env=$(run systemctl show --property=Environment --value ollama.service)
    listeners=$(run ss -H -lnt "$socket_filter")
    printf '%s\n' "$listeners"
    main_pid=$(run systemctl show --property=MainPID --value ollama.service)
    servers=$(run pgrep -f '(^|/)ollama serve($| )')
    [[ $servers == "$main_pid" ]] || fail 'Expected exactly one ollama serve process matching the systemd MainPID.'
    run python3 -E - "$version" "$version_response" "$tags_response" "$listeners" 3<<<"$effective_env" <<'PY'
import json
import shlex
import sys

version, version_json, tags_json, socket_list = sys.argv[1:]
with open(3) as systemd_environment:
    environment = dict(entry.split('=', 1) for entry in shlex.split(systemd_environment.read()))
expected = {
    'OLLAMA_HOST': '127.0.0.1:11434',
    'OLLAMA_NO_CLOUD': '1',
    'OLLAMA_NUM_PARALLEL': '1',
    'OLLAMA_MAX_LOADED_MODELS': '1',
    'OLLAMA_MODELS': '/var/lib/ollama/models',
    'OLLAMA_CONTEXT_LENGTH': '4096',
}
assert json.loads(version_json)['version'] == version, 'Unexpected API version'
assert isinstance(json.loads(tags_json)['models'], list), 'Invalid tag response'
assert [row.split()[3] for row in socket_list.splitlines()] == ['127.0.0.1:11434'], 'Unexpected bind addresses'
for key, value in expected.items():
    assert environment.get(key) == value, f'Unexpected service configuration for {key}'
    print(f'{key}={value}')
PY
}

usage="Usage: $0 [--verify | --install [verified-archive]]"
case ${1---verify} in
    --verify) [[ $# -le 1 ]] || fail "$usage"; verify; exit ;;
    --install) [[ $# -le 2 ]] || fail "$usage" ;;
    *) fail "$usage" ;;
esac

[[ $(uname -srm) == Linux*' x86_64' ]] || fail 'This pinned archive targets Linux x86-64.'
[[ $(cat /proc/1/comm) == systemd ]] || fail 'Run the installer on the native systemd host.'
exec 9<"$project_dir"
run flock -n 9 || fail 'Another installation is running in this workspace.'

check_unit
existing_cli=$(command -v ollama || true)
[[ -z $existing_cli || $existing_cli == "$cli" ]] || fail "Existing Ollama binary: $existing_cli"
if [[ -e $cli || -L $cli ]]; then
    [[ $(readlink -- "$cli") == "$prefix/bin/ollama" ]] || fail "Existing CLI differs: $cli"
fi
if [[ -e $prefix || -L $prefix ]]; then
    [[ ! -L $prefix && -x $prefix/bin/ollama && -f $prefix/.asrlab-release-sha256 ]] || fail "Existing install differs: $prefix"
    [[ $(<"$prefix/.asrlab-release-sha256") == "$archive_sha256" ]] || fail "Release fingerprint differs: $prefix"
fi

if systemctl is-active --quiet ollama.service; then
    verify
    exit
fi
[[ -z $(run ss -H -lnt "$socket_filter") ]] || fail 'Port 11434 is already occupied.'
if pgrep -x ollama >/dev/null; then fail 'An Ollama process is already running.'; fi

account=$(getent passwd ollama || true)
if [[ -n $account ]]; then
    IFS=: read -r _ _ _ _ _ account_home account_shell <<<"$account"
    [[ $account_home == /var/lib/ollama && $account_shell == /usr/sbin/nologin && $(id -gn ollama) == ollama ]] || fail 'Existing Ollama account differs from the ASRLab service account.'
elif getent group ollama >/dev/null || [[ -e /var/lib/ollama || -L /var/lib/ollama ]]; then
    fail 'An Ollama group or state directory already exists.'
fi

root=()
if (( EUID != 0 )); then
    root=(sudo -n)
    run "${root[@]}" true || fail 'The system installation requires sudo authentication in the host terminal.'
fi

if [[ ! -e $prefix ]]; then
    work=$(mktemp -d)
    staged=
    cleanup() {
        if [[ -n $staged ]]; then
            run "${root[@]}" rm -rf -- "$staged" || true
        fi
        rm -rf -- "$work"
    }
    trap cleanup EXIT
    if [[ $# -eq 2 ]]; then
        archive=$(realpath -e -- "$2")
        run test -f "$archive"
    else
        archive=$work/ollama-linux-amd64.tar.zst
        run curl --disable --proto '=https' --proto-redir '=https' --fail --show-error --silent --location --retry 2 --connect-timeout 20 --max-time 900 --output "$archive" "$archive_url"
    fi
    [[ $(stat -c %s -- "$archive") == "$archive_size" ]] || fail 'Archive size differs from the release asset.'
    run sha256sum --check --strict <<<"$archive_sha256  $archive"
    run mkdir -- "$work/files"
    run tar --zstd --extract --file "$archive" --directory "$work/files" --no-same-owner --no-same-permissions
    run test -x "$work/files/bin/ollama"
    run test -d "$work/files/lib/ollama"
    printf '%s\n' "$archive_sha256" > "$work/files/.asrlab-release-sha256"
    run "${root[@]}" mkdir -p -- "${prefix%/*}"
    staged=$(run "${root[@]}" mktemp -d "${prefix%/*}/.asrlab-stage.XXXXXXXX")
    run "${root[@]}" cp -R --no-preserve=ownership -- "$work/files/." "$staged/"
    run "${root[@]}" chmod 0755 -- "$staged"
    run "${root[@]}" mv -T --no-clobber -- "$staged" "$prefix"
    [[ ! -e $staged ]] || fail "Another process populated $prefix."
    staged=
    run rm -rf -- "$work"
    trap - EXIT
fi

if [[ ! -L $cli ]]; then
    run "${root[@]}" ln -s -- "$prefix/bin/ollama" "$cli"
fi
if [[ -z $account ]]; then
    run "${root[@]}" useradd --system --user-group --no-create-home --home-dir /var/lib/ollama --shell /usr/sbin/nologin ollama
fi
if [[ ! -e $unit_path ]]; then
    run "${root[@]}" install -o root -g root -m 0644 -- "$unit_source" "$unit_path"
fi
run systemd-analyze verify "$unit_path"
run "${root[@]}" systemctl daemon-reload
run "${root[@]}" systemctl enable --now ollama.service
for (( attempt=1; attempt<=30; attempt++ )); do
    if api_get api/version >/dev/null 2>&1; then
        verify
        exit
    fi
    sleep 1
done
fail 'Ollama did not answer its loopback health check within 30 seconds.'
