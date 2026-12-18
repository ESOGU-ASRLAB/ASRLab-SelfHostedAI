#!/usr/bin/env bash
set -euo pipefail
umask 077

runtime=$HOME/.local/share/asrlab-openclaw
node_version=v24.23.0
openclaw_version=2026.11.13
node_archive=node-$node_version-linux-x64.tar.xz
node_sha=2fc22187ff0f84142061112bb34fa8e1f5161172f0735b8aa98ba45917fa2369
package_sri=sha512-OILKeVkIL4DREGf+s2abDV3Mv9oz3HdBrqXyAq+X66//3R3mFsl3KVQGIi29yYyc/RJppwj3mLB4Y1Q2dEuJEA==

run() {
    local status=0
    printf '\n$'; printf ' %q' "$@"; printf '\n'
    "$@" || status=$?
    printf '[exit %d]\n' "$status"
    return "$status"
}

verify() {
    run "$runtime/node/bin/node" --version
    run "$runtime/node/bin/node" "$runtime/node/bin/npm" --version
    run "$runtime/node/bin/node" --no-warnings -e 'const d = new (require("node:sqlite").DatabaseSync)(":memory:"); if (d.prepare("select 1 as ok").get().ok !== 1) process.exit(1)'
    run "$runtime/node/bin/node" -p "require(process.argv[1]).version" "$runtime/app/lib/node_modules/openclaw/package.json"
    run env -i HOME="$runtime/cli-home" PATH="$runtime/node/bin:/usr/bin:/bin" "$runtime/app/bin/openclaw" --version
}

mode=${1:---verify}
case $mode in
    --verify)
        [[ $# -le 1 ]]
        verify
        exit
        ;;
    --install) [[ $# -le 2 ]] ;;
    *) printf 'Usage: %s [--verify | --install [reviewed-openclaw.tgz]]\n' "$0" >&2; exit 2 ;;
esac

[[ $(uname -sm) == 'Linux x86_64' && $EUID != 0 ]]
[[ ! -L $runtime ]]
run mkdir -p "$runtime" "$runtime/cli-home" "$runtime/tmp"
exec 9<"$runtime"
run flock -n 9
run df -B1 -P "$runtime"
staging=$(mktemp -d "$runtime/.install.XXXXXXXX")
trap 'rm -rf -- "$staging"' EXIT

if [[ ! -e $runtime/node && ! -L $runtime/node ]]; then
    run curl --disable --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 300 \
        "https://nodejs.org/dist/$node_version/$node_archive" -o "$staging/$node_archive"
    run sha256sum --strict --check <<<"$node_sha  $staging/$node_archive"
    run mkdir "$staging/node"
    run tar -xJf "$staging/$node_archive" -C "$staging/node" --strip-components=1 --no-same-owner
    [[ $("$staging/node/bin/node" --version) == "$node_version" ]]
    run mv -T --no-clobber "$staging/node" "$runtime/node"
fi
[[ $("$runtime/node/bin/node" --version) == "$node_version" ]]

if [[ ! -e $runtime/app && ! -L $runtime/app ]]; then
    package=$staging/openclaw-$openclaw_version.tgz
    if [[ $# == 2 ]]; then
        run cp -- "$2" "$package"
    else
        run curl --disable --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 300 \
            "https://registry.npmjs.org/openclaw/-/openclaw-$openclaw_version.tgz" -o "$package"
    fi
    actual_sri=sha512-$(openssl dgst -sha512 -binary "$package" | openssl base64 -A)
    run test "$actual_sri" = "$package_sri"
    run env -i HOME="$runtime/cli-home" PATH="$runtime/node/bin:/usr/bin:/bin" \
        "$runtime/node/bin/npm" install --global --prefix "$staging/app" \
        --cache "$staging/npm-cache" --userconfig=/dev/null --globalconfig="$staging/npmrc" \
        --registry=https://registry.npmjs.org/ --ignore-scripts --no-audit --no-fund "$package"
    [[ $("$runtime/node/bin/node" -p "require(process.argv[1]).version" \
        "$staging/app/lib/node_modules/openclaw/package.json") == "$openclaw_version" ]]
    run mv -T --no-clobber "$staging/app" "$runtime/app"
fi
[[ $("$runtime/node/bin/node" -p "require(process.argv[1]).version" \
    "$runtime/app/lib/node_modules/openclaw/package.json") == "$openclaw_version" ]]
verify
run du -sb "$runtime/node" "$runtime/app"
run df -B1 -P "$runtime"
