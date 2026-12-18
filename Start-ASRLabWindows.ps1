[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$loopback = '127.0.0.1'
$appRoot = $PSScriptRoot
& (Join-Path $appRoot 'Start-ASRLabOllama.ps1')

$gateway = @(Get-NetTCPConnection -State Listen -LocalPort 18789 -ErrorAction SilentlyContinue)
if (!$gateway.Count) {
    & (Join-Path $appRoot 'Start-ASRLabOpenClaw.ps1')
} else {
    $node = Join-Path $appRoot 'node-v24.23.0-win-x64\node.exe'
    $gatewayOwners = @($gateway.OwningProcess | Select-Object -Unique)
    if ($gatewayOwners.Count -ne 1 -or (Get-Process -Id $gatewayOwners[0]).Path -ine $node -or
        ($gateway.LocalAddress | Where-Object { $_ -notin $loopback, '::1' })) {
        throw 'TCP 18789 is occupied by an unexpected process or is bound outside loopback.'
    }
    $null = Invoke-WebRequest 'http://127.0.0.1:18789/readyz' -UseBasicParsing -TimeoutSec 5
}

$dashboardPort = 19001
$dashboardUrl = "http://$loopback" + ":$dashboardPort"
$source = Join-Path $appRoot 'studio-6e72b7b'
$launcher = Join-Path $appRoot 'run_windows_dashboard.py'
$dashboard = @(Get-NetTCPConnection -State Listen -LocalPort $dashboardPort -ErrorAction SilentlyContinue)
if ($dashboard.Count) {
    $owners = @($dashboard.OwningProcess | Select-Object -Unique)
    $owner = if ($owners.Count -eq 1) { Get-CimInstance Win32_Process -Filter "ProcessId=$($owners[0])" }
    if (!$owner -or !$owner.CommandLine.Contains($launcher) -or ($dashboard.LocalAddress | Where-Object { $_ -ne $loopback })) {
        throw "TCP $dashboardPort is occupied by an unexpected process or is bound outside loopback."
    }
} else {
    $python = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    if (!(Test-Path -LiteralPath (Join-Path $source 'orchestrator\native_dashboard.py') -PathType Leaf)) {
        throw "The source snapshot is missing: $source"
    }
    $logDirectory = Join-Path $appRoot 'logs'
    $null = New-Item -ItemType Directory -Path $logDirectory -Force
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $stdout = Join-Path $logDirectory "dashboard-$stamp.out.log"
    $stderr = Join-Path $logDirectory "dashboard-$stamp.error.log"
    $arguments = @('-B', '-X', 'utf8', ('"{0}"' -f $launcher), '--source', ('"{0}"' -f $source))
    $process = Start-Process -FilePath $python -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    $deadline = (Get-Date).AddSeconds(20)
    do {
        if ($process.HasExited) { throw "Dashboard exited with code $($process.ExitCode). See $stderr" }
        try { $healthy = (Invoke-RestMethod "$dashboardUrl/health" -TimeoutSec 2).ok } catch { $healthy = $false }
        if ($healthy) { break }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    $binding = @(Get-NetTCPConnection -State Listen -LocalPort $dashboardPort -ErrorAction SilentlyContinue)
    if (!$healthy -or !$binding.Count -or ($binding | Where-Object { $_.OwningProcess -ne $process.Id -or $_.LocalAddress -ne $loopback })) {
        if (!$process.HasExited) { Stop-Process -Id $process.Id }
        throw "Dashboard health or loopback validation failed. See $stderr"
    }
}

$null = Invoke-RestMethod "$dashboardUrl/health" -TimeoutSec 5
Write-Host "ASRLab Sohbet  $dashboardUrl/#chat"
[pscustomobject]@{
    Dashboard = "$dashboardUrl/#workspace"
    Mode = 'Read-only'
    AccessKeyFile = Join-Path $env:LOCALAPPDATA 'ASRLabStudio\dashboard-windows\dashboard.key'
    Gateway = 'http://127.0.0.1:18789'
}
