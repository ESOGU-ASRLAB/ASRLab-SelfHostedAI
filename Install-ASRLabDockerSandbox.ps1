[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$context = 'desktop-linux'
$image = 'openclaw-sandbox:2026.11.13-trixie'
$baseDigest = 'sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f'
$recipeHash = '36a2efce2365d8dd20dfef56c3969e803af97a0edfef8a88404ae7134a3ab0fb'
$source = 'https://github.com/openclaw/openclaw/blob/v2026.11.13/scripts/docker/sandbox/Dockerfile'
$recipe = Join-Path $PSScriptRoot 'openclaw-2026.11.13\node_modules\openclaw\scripts\docker\sandbox\Dockerfile'

if ((Get-FileHash -LiteralPath $recipe -Algorithm SHA256).Hash -ine $recipeHash) {
    throw 'The OpenClaw sandbox Dockerfile does not match its expected SHA-256.'
}
$platform = & docker --context $context version --format '{{.Server.Os}}/{{.Server.Arch}}'
if ($LASTEXITCODE -ne 0 -or $platform -ne 'linux/amd64') {
    throw 'Docker Desktop must be running in Linux container mode.'
}

$found = & docker --context $context image ls --filter "reference=$image" --format '{{.ID}}'
if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop image listing failed.' }
if (!$found) {
    if ((Get-Volume -DriveLetter C).SizeRemaining -lt 17GB) {
        throw 'Docker build needs headroom above the 15 GiB disk reserve.'
    }
    $arguments = @(
        '--context', $context, 'build', '--progress=plain', '--pull', '--platform', 'linux/amd64',
        '--label', "org.opencontainers.image.source=$source",
        '--label', "org.asrlab.base.digest=$baseDigest",
        '--label', "org.asrlab.recipe.sha256=$recipeHash",
        '--tag', $image, '--file', $recipe, (Split-Path -Parent $recipe)
    )
    & docker @arguments
    if ($LASTEXITCODE -ne 0) { throw "Sandbox image build failed (Docker exit $LASTEXITCODE)." }
}

& (Join-Path $PSScriptRoot 'Test-ASRLabDockerSandbox.ps1')
& docker --context $context image inspect $image --format 'Image={{.Id}} User={{.Config.User}} Size={{.Size}}'
if ($LASTEXITCODE -ne 0) { throw 'Verified image could not be inspected.' }
