#!/usr/bin/env bash
set -euo pipefail
umask 077

docker_root=$HOME/.local/share/asrlab-docker
export DOCKER_CONFIG="$docker_root/cli"
unset DOCKER_HOST DOCKER_CONTEXT
docker=("$docker_root/bin/docker" --context asrlab-rootless)
package=$HOME/.local/share/asrlab-openclaw/app/lib/node_modules/openclaw
image=openclaw-sandbox:2026.11.13-trixie
source_url=https://github.com/openclaw/openclaw/blob/v2026.11.13/scripts/docker/sandbox/Dockerfile
recipe=$package/scripts/docker/sandbox/Dockerfile
base=sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f
recipe_sha=36a2efce2365d8dd20dfef56c3969e803af97a0edfef8a88404ae7134a3ab0fb

[[ $# -eq 0 && $EUID != 0 ]]
"${docker[@]}" info --format '{{json .SecurityOptions}}' | jq -e 'any(.[]; contains("rootless"))'
sha256sum --strict --check <<<"$recipe_sha  $recipe"
printf 'Verified build source: %s\nBase digest: %s\n' "$source_url" "$base"
if ! "${docker[@]}" image inspect "$image" >/dev/null 2>&1; then
    available=$(df -B1 --output=avail "$docker_root" | awk 'NR == 2 {print $1}')
    (( available >= 17 * 1024**3 )) || { printf 'The build needs headroom above the 15 GiB reserve.\n' >&2; exit 1; }
    started=$SECONDS
    printf '$ docker --context asrlab-rootless build --progress=plain --pull ...\n'
    code=0
    "${docker[@]}" build --progress=plain --pull --platform linux/amd64 \
        --label "org.opencontainers.image.source=$source_url" \
        --label "org.asrlab.base.digest=$base" --label "org.asrlab.recipe.sha256=$recipe_sha" \
        -t "$image" -f "$recipe" "$(dirname "$recipe")" || code=$?
    printf '[build exit %d] [elapsed seconds %d]\n' "$code" "$(( SECONDS - started ))"
    (( code == 0 ))
else
    printf 'Reusing existing image after verifying its provenance labels.\n'
fi
"${docker[@]}" image inspect "$image" | jq -e --arg base "$base" --arg recipe "$recipe_sha" --arg source "$source_url" '
  .[0] | select(.Config.Labels["org.asrlab.base.digest"] == $base and
               .Config.Labels["org.asrlab.recipe.sha256"] == $recipe and
               .Config.Labels["org.opencontainers.image.source"] == $source) |
  {Id, RepoTags, Size, configured_user: .Config.User, labels: .Config.Labels}'
df -B1 -P "$docker_root"
"${docker[@]}" system df -v
