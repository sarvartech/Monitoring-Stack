<#
.SYNOPSIS
    Cleanly uninstalls Prometheus windows_exporter and removes its firewall rule.
#>
[CmdletBinding()]
param([int]$Port = 9182)

$ErrorActionPreference = "SilentlyContinue"

Write-Host "[INFO] Removing Firewall rule..." -ForegroundColor Cyan
Get-NetFirewallRule -DisplayName "Enterprise Monitoring - Prometheus windows_exporter ($Port)" | Remove-NetFirewallRule

Write-Host "[INFO] Uninstalling windows_exporter..." -ForegroundColor Cyan
$app = Get-WmiObject -Class Win32_Product | Where-Object { $_.Name -like "*windows_exporter*" }
if ($app) {
    $app.Uninstall() | Out-Null
    Write-Host "[OK] windows_exporter uninstalled." -ForegroundColor Green
} else {
    Write-Host "[WARN] windows_exporter installation not found." -ForegroundColor Yellow
}
