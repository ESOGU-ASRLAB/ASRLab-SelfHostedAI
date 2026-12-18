[CmdletBinding()]
param([string]$ModelDirectory)

$ErrorActionPreference = 'Stop'
$address = '127.0.0.1'
$port = 11434
$version = '0.40.21'
$endpoint = '{0}:{1}' -f $address, $port
$api = "http://$endpoint"
$executable = Join-Path $PSScriptRoot "ollama-$version\ollama.exe"

if (!(Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "The verified Ollama $version executable is missing: $executable"
}
if (!$ModelDirectory) {
    $ModelDirectory = [Environment]::GetEnvironmentVariable('OLLAMA_MODELS', 'User')
    if (!$ModelDirectory) { $ModelDirectory = Join-Path $env:USERPROFILE '.ollama\models' }
}
if (!(Test-Path -LiteralPath $ModelDirectory -PathType Container)) {
    $null = New-Item -ItemType Directory -Path $ModelDirectory
}

$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
if ($listeners.Count) {
    $ownerIds = @($listeners.OwningProcess | Select-Object -Unique)
    $owner = if ($ownerIds.Count -eq 1) { Get-Process -Id $ownerIds[0] -ErrorAction SilentlyContinue }
    if (!$owner -or $owner.Path -ine $executable -or ($listeners.LocalAddress | Where-Object { $_ -ne $address })) {
        throw "TCP port $port is already in use by a different process or bound outside the required loopback address."
    }
    $runningVersion = (Invoke-RestMethod -Uri "$api/api/version" -TimeoutSec 5).version
    if ($runningVersion -ne $version) { throw "Unexpected running Ollama version: $runningVersion" }
    [pscustomobject]@{ Address = $api; Version = $runningVersion; ProcessId = $owner.Id; Models = $ModelDirectory }
    return
}

$logDirectory = Join-Path $PSScriptRoot 'logs'
$null = New-Item -ItemType Directory -Path $logDirectory -Force
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$stdout = Join-Path $logDirectory "ollama-$stamp.out.log"
$stderr = Join-Path $logDirectory "ollama-$stamp.error.log"
$settings = @{
    OLLAMA_HOST = $endpoint
    OLLAMA_NO_CLOUD = '1'
    OLLAMA_NUM_PARALLEL = '1'
    OLLAMA_MAX_LOADED_MODELS = '1'
    OLLAMA_CONTEXT_LENGTH = '16384'
    OLLAMA_MODELS = $ModelDirectory
}
$previousSettings = @{}
foreach ($key in $settings.Keys) {
    $previousSettings[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
    [Environment]::SetEnvironmentVariable($key, $settings[$key], 'Process')
}
try {
    $server = Start-Process -FilePath $executable -ArgumentList 'serve' -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
} finally {
    foreach ($key in $previousSettings.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previousSettings[$key], 'Process')
    }
}

$deadline = (Get-Date).AddSeconds(30)
do {
    if ($server.HasExited) { throw "Ollama exited with code $($server.ExitCode). See $stderr" }
    try {
        $runningVersion = (Invoke-RestMethod -Uri "$api/api/version" -TimeoutSec 2).version
    } catch {
        $runningVersion = $null
    }
    if ($runningVersion) { break }
    Start-Sleep -Milliseconds 500
} while ((Get-Date) -lt $deadline)

$active = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
if ($runningVersion -ne $version -or !$active.Count -or ($active | Where-Object { $_.OwningProcess -ne $server.Id -or $_.LocalAddress -ne $address })) {
    if (!$server.HasExited) { Stop-Process -Id $server.Id }
    throw "Ollama API version or loopback listener verification failed. See $stderr"
}
[pscustomobject]@{ Address = $api; Version = $runningVersion; ProcessId = $server.Id; Models = $ModelDirectory; Log = $stderr }
