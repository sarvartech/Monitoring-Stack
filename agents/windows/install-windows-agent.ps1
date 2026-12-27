<#
.SYNOPSIS
    Enterprise VM Monitoring — Windows Agent Installer (Prometheus windows_exporter)
.DESCRIPTION
    Downloads and silently installs Prometheus windows_exporter as a Windows Service,
    enables CPU, RAM, Disk, Network, Process, Service, OS, and System collectors,
    configures Windows Firewall (port 9182), and verifies the /metrics endpoint.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install-windows-agent.ps1
    powershell -ExecutionPolicy Bypass -File .\install-windows-agent.ps1 -Version "0.30.5" -Port 9182
#>

[CmdletBinding()]
param(
    [string]$Version = "0.30.5",
    [int]$Port = 9182,
    [string]$PrometheusIP = ""
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

# Ensure Administrator privileges
$currentPrincipal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $currentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Please run this PowerShell script as Administrator!"
    exit 1
}

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$arch = if ([Environment]::Is64BitOperatingSystem) { "amd64" } else { "386" }
$msiName = "windows_exporter-$Version-$arch.msi"
$downloadUrl = "https://github.com/prometheus-community/windows_exporter/releases/download/v$Version/$msiName"
$tempMsi = Join-Path $env:TEMP $msiName

Write-Host "[INFO] Downloading windows_exporter v$Version ($arch)..." -ForegroundColor Cyan
try {
    Invoke-WebRequest -Uri $downloadUrl -OutFile $tempMsi -UseBasicParsing
} catch {
    Write-Error "Failed to download $downloadUrl : $_"
    exit 1
}

Write-Host "[INFO] Installing windows_exporter silently on port $Port..." -ForegroundColor Cyan
$collectors = "cpu,logical_disk,memory,net,os,process,service,system,time"
$msiArgs = @(
    "/i", "`"$tempMsi`"",
    "ENABLED_COLLECTORS=`"$collectors`"",
    "LISTEN_PORT=$Port",
    "/qn",
    "/norestart"
)
$proc = Start-Process -FilePath "msiexec.exe" -ArgumentList $msiArgs -Wait -PassThru
if ($proc.ExitCode -ne 0 -and $proc.ExitCode -ne 3010) {
    Write-Error "MSI installation failed with exit code $($proc.ExitCode)"
    exit $proc.ExitCode
}

# Ensure service is running and set to Automatic
Write-Host "[INFO] Verifying windows_exporter Windows Service..." -ForegroundColor Cyan
Start-Sleep -Seconds 2
$svc = Get-Service -Name "windows_exporter" -ErrorAction SilentlyContinue
if ($svc) {
    Set-Service -Name "windows_exporter" -StartupType Automatic
    if ($svc.Status -ne "Running") {
        Start-Service -Name "windows_exporter"
        Start-Sleep -Seconds 2
    }
} else {
    Write-Error "Service 'windows_exporter' was not found after installation."
    exit 1
}

# Configure Windows Firewall rule
$ruleName = "Enterprise Monitoring - Prometheus windows_exporter ($Port)"
Write-Host "[INFO] Configuring Windows Firewall rule '$ruleName'..." -ForegroundColor Cyan
Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
$fwParams = @{
    DisplayName = $ruleName
    Direction   = "Inbound"
    Protocol    = "TCP"
    LocalPort   = $Port
    Action      = "Allow"
    Profile     = "Any"
}
if ($PrometheusIP -ne "") {
    $fwParams["RemoteAddress"] = $PrometheusIP
}
New-NetFirewallRule @fwParams | Out-Null

# Self-test /metrics endpoint
Write-Host "[INFO] Testing http://127.0.0.1:$Port/metrics ..." -ForegroundColor Cyan
$resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/metrics" -UseBasicParsing -TimeoutSec 10
if ($resp.StatusCode -eq 200 -and $resp.Content -match "windows_cpu_time_total") {
    $ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object {
        $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown"
    } | Select-Object -First 1 -ExpandProperty IPAddress)
    if (-not $ip) { $ip = "<WINDOWS_IP>" }
    $hostName = $env:COMPUTERNAME

    Write-Host ""
    Write-Host "[OK] Windows Monitoring Agent (windows_exporter v$Version) is RUNNING!" -ForegroundColor Green
    Write-Host "  Endpoint: http://${ip}:${Port}/metrics"
    Write-Host "  Register on Prometheus VM:"
    Write-Host "    sudo vm-targets add windows ${ip}:${Port} ${hostName} WINDOWS-INFRA prod" -ForegroundColor Yellow
    Write-Host ""
} else {
    Write-Error "Metrics verification failed!"
    exit 1
}

Remove-Item -Path $tempMsi -Force -ErrorAction SilentlyContinue
