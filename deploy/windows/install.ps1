<#
  Opcare DAQ on Windows Server 2019 / 2022 / 2025 (roadmap 7.2). Run as administrator; downloads nothing.

      .\install.ps1 -Bundle D:\opcare-1.0.0-windows -Site plant-1 -Hostname daq.plant.local `
          [-DbUrl postgresql://opcare@dbserver/opcare -DbPasswordFile .\dbpass]  [-Licence .\plant.opcare-licence]

  Installs, from the media build_bundle.ps1 made:
    C:\Opcare\python      Python (a private copy unpacked from the media: no installer, not on PATH)        C:\Opcare\venv   its packages (from the wheelhouse)
    C:\Opcare\app         the platform, the connectors, the edge agent, the web pages
    Mosquitto             the site broker, as its Windows service "mosquitto" (TLS on 8883 for edge gateways)
    services              OpcarePlatform and OpcareEdge (automatic start, restart on failure)
    data                  C:\ProgramData\Opcare: database (SQLite unless -DbUrl), secrets, logs, the edge agent's buffer
    firewall              inbound 8443 (people, HTTPS) and 8883 (edge gateways, MQTT over TLS)
  Running it again upgrades in place: settings, secrets and data are kept.
#>
param(
    [Parameter(Mandatory = $true)] [string]$Bundle,
    [Parameter(Mandatory = $true)] [string]$Site,
    [string]$Hostname = ([System.Net.Dns]::GetHostEntry($env:COMPUTERNAME).HostName),
    [string]$InstallDir = "C:\Opcare",
    [string]$DbUrl,
    [string]$DbPasswordFile,
    [string]$Licence,
    [string]$TimeZone = "UTC"
)
$ErrorActionPreference = "Stop"
$started = Get-Date
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this as administrator."
}
if ($Site -notmatch '^[a-z0-9][a-z0-9-]{0,62}$') { throw "-Site: lower case letters, digits and dashes" }
$Bundle = (Resolve-Path $Bundle).Path
$data = Join-Path $env:ProgramData "Opcare"

Write-Host "1/7 Checking the media"
$bad = @()
foreach ($line in Get-Content "$Bundle\SHA256SUMS") {
    $hash, $rel = $line -split "  ", 2
    $f = Join-Path $Bundle $rel
    if (-not (Test-Path $f) -or (Get-FileHash -Algorithm SHA256 $f).Hash.ToLower() -ne $hash) { $bad += $rel }
}
if ($bad.Count) { throw "the media is damaged or changed: $($bad[0..9] -join ', ')" }

Write-Host "2/7 Python"
$py = "$InstallDir\python\python.exe"
if (-not (Test-Path $py)) {
    $pkg = Get-ChildItem "$Bundle\python-*-amd64.nupkg" | Select-Object -First 1
    $tmp = Join-Path $env:TEMP "opcare-python"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Copy-Item $pkg.FullName "$tmp.zip" -Force
    Expand-Archive "$tmp.zip" $tmp -Force
    New-Item -ItemType Directory -Force -Path "$InstallDir\python" | Out-Null
    Copy-Item -Recurse -Force "$tmp\tools\*" "$InstallDir\python"
    Remove-Item -Recurse -Force $tmp, "$tmp.zip"
    if (-not (Test-Path $py)) { throw "Python was not unpacked to $InstallDir\python" }
}
if (-not (Test-Path "$InstallDir\venv\Scripts\python.exe")) { & $py -m venv "$InstallDir\venv"; if ($LASTEXITCODE) { throw "venv failed" } }
$vpy = "$InstallDir\venv\Scripts\python.exe"
& $vpy -m pip install --disable-pip-version-check -q --no-index --find-links "$Bundle\wheelhouse" -r "$Bundle\opcare\deploy\windows\requirements.txt"
if ($LASTEXITCODE) { throw "installing the Python packages failed" }

Write-Host "3/7 The platform and the connectors"
foreach ($s in @("OpcareEdge", "OpcarePlatform")) { if (Get-Service $s -ErrorAction SilentlyContinue) { Stop-Service $s -Force -ErrorAction SilentlyContinue } }
$app = "$InstallDir\app"
if (Test-Path $app) { Remove-Item -Recurse -Force $app }
New-Item -ItemType Directory -Force -Path $app, "$InstallDir\schemas" | Out-Null
$src = "$Bundle\opcare"
Copy-Item -Recurse "$src\platform\daq_platform" "$app\daq_platform"
Copy-Item -Recurse "$src\platform\web" "$app\web"
Copy-Item -Recurse "$src\connectors\sdk-python\opcare_connector_sdk" "$app\opcare_connector_sdk"
Copy-Item -Recurse "$src\edge\edge_agent" "$app\edge_agent"
Get-ChildItem -Directory "$src\connectors" | ForEach-Object { Get-ChildItem -Directory $_.FullName -Filter "*_connector" } | ForEach-Object { Copy-Item -Recurse $_.FullName "$app\$($_.Name)" }
Copy-Item -Recurse "$src\docs\connector-spec\schemas\*" "$InstallDir\schemas"
Copy-Item "$src\deploy\windows\opcare_service.py" "$app\opcare_service.py"

Write-Host "4/7 The broker (Mosquitto)"
$mosq = "$env:ProgramFiles\mosquitto"
if (-not (Test-Path "$mosq\mosquitto.exe")) {
    $installer = Get-ChildItem "$Bundle\mosquitto-*-install-windows-x64.exe" | Select-Object -First 1
    $p = Start-Process -Wait -PassThru $installer.FullName -ArgumentList "/S"
    if ($p.ExitCode) { throw "the Mosquitto installer failed ($($p.ExitCode))" }
}
if (-not (Get-Service mosquitto -ErrorAction SilentlyContinue)) { & "$mosq\mosquitto.exe" install }

Write-Host "5/7 Settings, secrets and certificates"
$args_ = @("$src\deploy\windows\winsetup.py", "--site", $Site, "--hostname", $Hostname, "--mosquitto", $mosq, "--app", $app,
           "--schemas", "$InstallDir\schemas", "--python", $vpy, "--timezone", $TimeZone)
if ($DbUrl) { $args_ += @("--db", $DbUrl) }
if ($DbPasswordFile) { $args_ += @("--db-password-file", (Resolve-Path $DbPasswordFile).Path) }
if ($Licence) { $args_ += @("--licence", (Resolve-Path $Licence).Path) }
& $vpy @args_
if ($LASTEXITCODE) { throw "writing the settings failed" }
icacls "$data\secrets" /inheritance:r /grant:r "Administrators:(OI)(CI)F" "SYSTEM:(OI)(CI)F" | Out-Null
icacls "$data\server.json" /inheritance:r /grant:r "Administrators:F" "SYSTEM:F" | Out-Null

Write-Host "6/7 Services"
$base = & $vpy -c "import sys; print(sys._base_executable)"
$sitePackages = & $vpy -c "import site; print(site.getsitepackages()[-1])"
foreach ($svc in @(@{Name = "OpcarePlatform"; Which = "platform"; Display = "Opcare DAQ platform"; Dep = "mosquitto"},
                   @{Name = "OpcareEdge"; Which = "edge"; Display = "Opcare DAQ edge agent"; Dep = "mosquitto/OpcarePlatform"})) {
    $script = "$app\service_$($svc.Which).py"
    @"
import site, sys
site.addsitedir(r"$sitePackages")
sys.path.insert(0, r"$app")
from opcare_service import main
main("$($svc.Which)")
"@ | Set-Content -Encoding ASCII $script
    if (Get-Service $svc.Name -ErrorAction SilentlyContinue) { sc.exe delete $svc.Name | Out-Null; Start-Sleep -Seconds 2 }
    sc.exe create $svc.Name binPath= "`"$base`" `"$script`"" start= auto depend= $svc.Dep DisplayName= $svc.Display | Out-Null
    if ($LASTEXITCODE) { throw "sc.exe create $($svc.Name) failed ($LASTEXITCODE)" }
    sc.exe failure $svc.Name reset= 86400 actions= restart/10000/restart/30000/restart/60000 | Out-Null
}
Restart-Service mosquitto
Start-Service OpcarePlatform
Start-Service OpcareEdge

Write-Host "7/7 Firewall"
foreach ($r in @(@{Name = "Opcare DAQ HTTPS"; Port = 8443}, @{Name = "Opcare DAQ MQTT TLS (edge gateways)"; Port = 8883})) {
    if (-not (Get-NetFirewallRule -DisplayName $r.Name -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $r.Name -Direction Inbound -Protocol TCP -LocalPort $r.Port -Action Allow | Out-Null
    }
}
$ok = $false
foreach ($i in 1..90) {
    try { if ((Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:8080/api/health" -TimeoutSec 3).StatusCode -eq 200) { $ok = $true; break } } catch { }
    Start-Sleep -Seconds 2
}
if (-not $ok) { Get-Content "$data\logs\platform.log" -Tail 40 -ErrorAction SilentlyContinue; throw "the platform did not start (log: $data\logs\platform.log)" }
$mins = [math]::Round(((Get-Date) - $started).TotalMinutes, 1)
Write-Host ""
Write-Host "Opcare DAQ is running ($mins min). Open https://$($Hostname):8443 (on this computer also http://127.0.0.1:8080)."
Write-Host "First admin: 'admin', password in $data\secrets\platform\admin_password (sign in and change it)."
Write-Host "Site CA for browsers and edge gateways: $data\secrets\tls\ca.pem. Licence: Admin -> Licence."
