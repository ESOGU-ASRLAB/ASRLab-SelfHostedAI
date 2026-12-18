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
$startupTimeoutSeconds = 120

if ($settings.gateway.bind -ne 'loopback' -or $settings.gateway.auth.mode -ne 'token' -or
    [string]::IsNullOrWhiteSpace($settings.gateway.auth.token) -or $settings.tools.deny -notcontains '*' -or
    $settings.tools.exec.security -ne 'deny' -or $settings.browser.enabled -or $settings.cron.enabled -or
    @($settings.channels.PSObject.Properties).Count -ne 0) {
    throw 'The isolated, inference-only OpenClaw settings are required.'
}
$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
$startedHere = !$listeners.Count
$stderr = $null
if ($startedHere) {
    Write-Host 'OpenClaw hazirlaniyor...'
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
} else {
    $owners = @($listeners.OwningProcess | Select-Object -Unique)
    $process = if ($owners.Count -eq 1) { Get-Process -Id $owners[0] -ErrorAction SilentlyContinue }
    if (!$process -or $process.Path -ine $node -or ($listeners.LocalAddress | Where-Object { $_ -notin '127.0.0.1', '::1' })) {
        throw "Gateway port $port is occupied by an unexpected process or is bound outside loopback."
    }
}

$logHint = if ($stderr) { " See $stderr" }
$ready = $null
$deadline = (Get-Date).AddSeconds($startupTimeoutSeconds)
do {
    if ($process.HasExited) {
        $exitCode = if ($startedHere) { " with code $($process.ExitCode)" }
        throw "OpenClaw exited$exitCode before becoming ready.$logHint"
    }
    try { $ready = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2 } catch { $ready = $null }
    if ($ready.StatusCode -eq 200) { break }
    Start-Sleep -Milliseconds 600
} while ((Get-Date) -lt $deadline)

$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
if (!$ready -or $ready.StatusCode -ne 200 -or !$listeners.Count -or ($listeners | Where-Object {
    $_.LocalAddress -notin '127.0.0.1', '::1' -or $_.OwningProcess -ne $process.Id
})) {
    if ($startedHere -and !$process.HasExited) { Stop-Process -Id $process.Id }
    throw "Gateway readiness or loopback verification failed.$logHint"
}
[pscustomobject]@{ Readiness = $url; ProcessId = $process.Id; Model = $settings.agents.defaults.model.primary; Log = $stderr }
