#!/usr/bin/env bash
set -euo pipefail
umask 077

runtime=$HOME/.local/share/asrlab-docker
version=29.10.1
buildx=v0.39.1
socket=/run/user/$(id -u)/asrlab-docker/docker.sock
unit=asrlab-docker-rootless.service
export DOCKER_CONFIG="$runtime/cli"
export PATH="$runtime/bin:/usr/sbin:/usr/bin:/bin"
unset DOCKER_HOST DOCKER_CONTEXT

run() {
    local status=0
    printf '\n$'; printf ' %q' "$@"; printf '\n'
    "$@" || status=$?
    printf '[exit %d]\n' "$status"
    return "$status"
}

check_space() {
    local available
    available=$(df -B1 --output=avail "$HOME" | awk 'NR == 2 {print $1}')
    (( available >= 15 * 1024**3 + $1 )) || { printf 'Internal free-space reserve would be at risk.\n' >&2; return 1; }
}

verify() {
    run systemctl --user is-active "$unit"
    run docker --context asrlab-rootless version
    run docker context inspect asrlab-rootless --format '{{.Endpoints.docker.Host}}'
    docker --context asrlab-rootless info --format '{{json .}}' | jq -e '
      select(.CgroupVersion == "2" and .CgroupDriver == "systemd" and .CpuCfsQuota and
             .MemoryLimit and .PidsLimit and any(.SecurityOptions[]; contains("rootless"))) |
      {ServerVersion, Driver, DriverStatus, DockerRootDir, CgroupDriver, CgroupVersion, CpuCfsQuota,
       MemoryLimit, PidsLimit, SecurityOptions, ContainerdCommit, RuncCommit}'
    run docker buildx version
    run df -B1 -P "$runtime"
    run du -sb "$runtime/bin" "$runtime/cli"
}

[[ $EUID != 0 && $(uname -sm) == 'Linux x86_64' ]]
mode=${1:---verify}
case "$mode" in
    --verify) [[ $# -le 1 ]]; verify; exit ;;
    --install) [[ $# -le 2 ]] ;;
    --start) [[ $# -eq 1 ]] ;;
    *) printf 'Usage: %s [--verify|--install [archive-directory]|--start]\n' "$0" >&2; exit 2 ;;
esac

cg=$(systemctl show "user@$(id -u).service" -p ControlGroup --value)
for controller in cpu memory pids; do
    grep -qw "$controller" "/sys/fs/cgroup$cg/cgroup.controllers"
done
for prerequisite in newuidmap newgidmap slirp4netns; do run command -v "$prerequisite"; done
[[ ! -L $runtime ]]
run mkdir -p "$runtime"
exec 9<"$runtime"
run flock -n 9

if [[ $mode == --install && ! -e $runtime/bin ]]; then
    check_space "$((2 * 1024**3))"
    stage=$(mktemp -d "$runtime/.install.XXXXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    run mkdir -p "$stage/bin/cli-plugins" "$stage/core" "$stage/extras"
    for package in "docker-$version.tgz" "docker-rootless-extras-$version.tgz"; do
        if [[ $# == 2 ]]; then
            run cp -- "$2/$package" "$stage/$package"
        else
            run curl --disable --proto '=https' --proto-redir '=https' -fsSL --max-time 300 \
                "https://download.docker.com/linux/static/stable/x86_64/$package" -o "$stage/$package"
        fi
    done
    (
        cd "$stage"
        run sha256sum --strict --check <<'SUMS'
061642059fa7f2ed9b2f04a327a951cff4249585cf04b2661c2a6539197c9962  docker-29.10.1.tgz
11eb5fa9a88e5971e71713aa277dbd916b7d368c6625844cacffa1c42b8df60c  docker-rootless-extras-29.10.1.tgz
SUMS
    )
    run tar -xzf "$stage/docker-$version.tgz" --strip-components=1 -C "$stage/core" --no-same-owner
    run tar -xzf "$stage/docker-rootless-extras-$version.tgz" --strip-components=1 -C "$stage/extras" --no-same-owner
    run cp -p -- "$stage/core/"* "$stage/bin/"
    run cp -p -- "$stage/extras/rootlesskit" "$stage/extras/dockerd-rootless.sh" "$stage/bin/"
    # Docker bind-mounts this executable for the non-root container user.
    run chmod 0755 "$stage/bin/docker-init"
    run curl --disable --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 300 \
        "https://github.com/docker/buildx/releases/download/$buildx/buildx-$buildx.linux-amd64" \
        -o "$stage/bin/cli-plugins/docker-buildx"
    run sha256sum --strict --check <<<"903090816da68f8bc1a2ff5346dd163a5adacfce4548d003c75df42cd47a9bf4  $stage/bin/cli-plugins/docker-buildx"
    run chmod 0755 "$stage/bin/cli-plugins/docker-buildx"
    run mv -T --no-clobber "$stage/bin" "$runtime/bin"
fi
[[ $(docker --version) == "Docker version $version,"* ]]
run mkdir -p "$runtime/data" "$runtime/exec" "$DOCKER_CONFIG/cli-plugins"
plugin="$DOCKER_CONFIG/cli-plugins/docker-buildx"
if [[ ! -e $plugin && ! -L $plugin ]]; then
    run ln -s "$runtime/bin/cli-plugins/docker-buildx" "$plugin"
fi
if ! docker context inspect asrlab-rootless >/dev/null 2>&1; then
    run docker context create asrlab-rootless --docker "host=unix://$socket"
fi
[[ $(docker context inspect asrlab-rootless --format '{{.Endpoints.docker.Host}}') == "unix://$socket" ]]

if ! systemctl --user is-active --quiet "$unit"; then
    [[ ! -e $socket && ! -L $socket ]] || { printf 'Rootless socket path is occupied.\n' >&2; exit 1; }
    check_space 0
    run systemd-run --user --collect --unit="$unit" --description="ASRLab rootless Docker Engine" \
        --property=Delegate=yes --property=Restart=no --property=UMask=0077 \
        --property=RuntimeDirectory=asrlab-docker --property=RuntimeDirectoryMode=0700 \
        --setenv="PATH=$PATH" --setenv="XDG_RUNTIME_DIR=/run/user/$(id -u)" \
        --setenv="DOCKERD_ROOTLESS_ROOTLESSKIT_STATE_DIR=/run/user/$(id -u)/asrlab-docker/rootlesskit" \
        --setenv=DOCKERD_ROOTLESS_ROOTLESSKIT_DISABLE_HOST_LOOPBACK=true \
        "$runtime/bin/dockerd-rootless.sh" --host="unix://$socket" \
        --config-file=/dev/null --data-root="$runtime/data" --exec-root="$runtime/exec" \
        --pidfile="/run/user/$(id -u)/asrlab-docker/dockerd.pid" \
        --exec-opt native.cgroupdriver=systemd
    for (( attempt=0; attempt<30; attempt++ )); do
        if docker --context asrlab-rootless info >/dev/null 2>&1; then break; fi
        if ! systemctl --user is-active --quiet "$unit"; then break; fi
        sleep 1
    done
fi
verify
