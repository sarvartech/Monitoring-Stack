<#
.SYNOPSIS
    Builds a clean, white-label, customer-ready ZIP release package from Windows.
    Excludes .env, venv, and cache files so no customer credentials ever leak!
#>
param([string]$Version = "v2.0.0")

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$rootDir = Split-Path -Parent $PSScriptRoot
$parentDir = Split-Path -Parent $rootDir
$stageDir = Join-Path $env:TEMP "enterprise-vm-monitor-stage"
$outZip = Join-Path $parentDir "enterprise-vm-monitor-$Version.zip"

if (Test-Path $stageDir) { Remove-Item $stageDir -Recurse -Force }
if (Test-Path $outZip) { Remove-Item $outZip -Force }

$target = Join-Path $stageDir "enterprise-vm-monitor"
New-Item -ItemType Directory -Path $target -Force | Out-Null

# Copy everything except .env, venv, __pycache__
Get-ChildItem -Path $rootDir -Force | Where-Object {
    $_.Name -notin @(".env", ".git", "__pycache__", "venv")
} | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination $target -Recurse -Force
}

# Remove any nested caches/secrets if present
Get-ChildItem -Path $target -Recurse -Force | Where-Object {
    $_.Name -in @(".env", "__pycache__", "venv") -or $_.Extension -eq ".pyc"
} | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

Compress-Archive -Path $target -DestinationPath $outZip -Force
Remove-Item $stageDir -Recurse -Force

Write-Host "[OK] Clean corporate release package created: $outZip" -ForegroundColor Green
