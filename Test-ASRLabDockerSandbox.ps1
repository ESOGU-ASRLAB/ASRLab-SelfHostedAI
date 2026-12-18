[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$context = 'desktop-linux'
$image = 'openclaw-sandbox:2026.11.13-trixie'
$recipeHash = '36a2efce2365d8dd20dfef56c3969e803af97a0edfef8a88404ae7134a3ab0fb'
$baseDigest = 'sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f'
$engine = & docker --context $context version --format '{{.Server.Os}}/{{.Server.Arch}}'
if ($LASTEXITCODE -ne 0 -or $engine -ne 'linux/amd64') {
    throw 'Start Docker Desktop with its Linux engine before running this check.'
}

$imageJson = & docker --context $context image inspect $image
if ($LASTEXITCODE -ne 0) { throw "Sandbox image is missing: $image" }
$details = (($imageJson -join [Environment]::NewLine) | ConvertFrom-Json)[0]
if ($details.Config.Labels.'org.asrlab.recipe.sha256' -ne $recipeHash -or
    $details.Config.Labels.'org.asrlab.base.digest' -ne $baseDigest -or $details.Config.User -ne 'sandbox') {
    throw 'Sandbox image provenance or image user does not match the reviewed build.'
}

$fixture = Join-Path $PSScriptRoot 'docker-sandbox'
$arguments = @(
    '--context', $context, 'run', '--rm', '--pull=never',
    '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
    '--user=1000:1000', '--cpus=2', '--memory=1g', '--memory-swap=1g', '--pids-limit=256',
    '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,mode=1777',
    '--mount', "type=bind,source=$fixture,target=/inputs,readonly",
    '--entrypoint', 'python3', $details.Id, '-I', '-B', '/inputs/probe.py'
)
& docker @arguments
if ($LASTEXITCODE -ne 0) { throw "Sandbox verification failed with Docker exit code $LASTEXITCODE." }
