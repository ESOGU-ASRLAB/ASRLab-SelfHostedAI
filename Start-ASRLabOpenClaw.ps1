[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$node = Join-Path $PSScriptRoot 'node-v24.23.0-win-x64\node.exe'
$package = Join-Path $PSScriptRoot 'openclaw-2026.11.13\node_modules\openclaw'
$entryName = (Get-Content -LiteralPath (Join-Path $package 'package.json') -Raw | ConvertFrom-Json).bin.openclaw
$entry = Join-Path $package $entryName
$state = Join-Path $env:LOCALAPPDATA 'ASRLabStudio\openclaw'
$config = Join-Path $state 'openclaw.json'
$settings = Get-Content -LiteralPath $config -Raw | ConvertFrom-Json
$port = 18789
$url = "http://127.0.0.1:$port/readyz"

if ($settings.gateway.bind -ne 'loopback' -or $settings.gateway.auth.mode -ne 'token' -or
    [string]::IsNullOrWhiteSpace($settings.gateway.auth.token) -or $settings.tools.deny -notcontains '*' -or
    $settings.tools.exec.security -ne 'deny' -or $settings.browser.enabled -or $settings.cron.enabled -or
    @($settings.channels.PSObject.Properties).Count -ne 0) {
    throw 'The isolated, inference-only OpenClaw settings are required.'
}
if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
    throw "Gateway port $port is already occupied."
}

$logDirectory = Join-Path $PSScriptRoot 'logs'
$null = New-Item -ItemType Directory -Path $logDirectory -Force
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$stdout = Join-Path $logDirectory "openclaw-$stamp.out.log"
$stderr = Join-Path $logDirectory "openclaw-$stamp.error.log"
$oldState = $env:OPENCLAW_STATE_DIR
$oldConfig = $env:OPENCLAW_CONFIG_PATH
try {
    $env:OPENCLAW_STATE_DIR = $state
    $env:OPENCLAW_CONFIG_PATH = $config
    & $node $entry config validate
    if ($LASTEXITCODE -ne 0) { throw 'OpenClaw configuration validation failed.' }
    $arguments = @(('"{0}"' -f $entry), 'gateway', 'run', '--bind', 'loopback', '--port', [string]$port)
    $process = Start-Process -FilePath $node -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
} finally {
    $env:OPENCLAW_STATE_DIR = $oldState
    $env:OPENCLAW_CONFIG_PATH = $oldConfig
}

$ready = $null
$deadline = (Get-Date).AddSeconds(45)
do {
    if ($process.HasExited) { throw "OpenClaw exited with code $($process.ExitCode). See $stderr" }
    try { $ready = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2 } catch { }
    if ($ready) { break }
    Start-Sleep -Milliseconds 600
} while ((Get-Date) -lt $deadline)

$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
if (!$ready -or $ready.StatusCode -ne 200 -or !$listeners.Count -or ($listeners | Where-Object {
    $_.LocalAddress -notin '127.0.0.1', '::1' -or $_.OwningProcess -ne $process.Id
})) {
    if (!$process.HasExited) { Stop-Process -Id $process.Id }
    throw "Gateway readiness or loopback verification failed. See $stderr"
}
[pscustomobject]@{ Readiness = $url; ProcessId = $process.Id; Model = $settings.agents.defaults.model.primary; Log = $stderr }
