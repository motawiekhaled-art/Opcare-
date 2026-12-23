<#
  Removes the Opcare DAQ services and program files (run as administrator). Data stays in C:\ProgramData\Opcare
  (database, secrets, logs) unless -RemoveData; Mosquitto stays unless -RemoveBroker.
#>
param([string]$InstallDir = "C:\Opcare", [switch]$RemoveData, [switch]$RemoveBroker)
$ErrorActionPreference = "Continue"
foreach ($s in @("OpcareEdge", "OpcarePlatform")) {
    if (Get-Service $s -ErrorAction SilentlyContinue) { Stop-Service $s -Force; sc.exe delete $s | Out-Null }
}
Get-NetFirewallRule -DisplayName "Opcare DAQ*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Remove-Item -Recurse -Force $InstallDir -ErrorAction SilentlyContinue
if ($RemoveBroker -and (Test-Path "$env:ProgramFiles\mosquitto\uninstall.exe")) {
    Stop-Service mosquitto -ErrorAction SilentlyContinue
    Start-Process -Wait "$env:ProgramFiles\mosquitto\uninstall.exe" -ArgumentList "/S"
}
if ($RemoveData) { Remove-Item -Recurse -Force (Join-Path $env:ProgramData "Opcare") }
Write-Host "Opcare DAQ removed" $(if (-not $RemoveData) { "(data kept in $env:ProgramData\Opcare)" })
