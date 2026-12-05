<#
  Opcare DAQ - OPC Classic bridge installer (run as administrator on the OPC server's computer).

  Installs Python packages into a private virtual environment, copies the bridge, writes the settings and registers
  the Windows service "OpcareBridge". The bridge is a second edge node of the site: sources whose configuration has
  "edge_id": "<EdgeId>" run here, read-only (OPC DA 2.05a / 3.0 and HDA 1.20 over COM).

  .\install-bridge.ps1 -Broker mqtts://edge-01.site.local:8883 -Site ss-cairo -EdgeId opc-host-01 `
      -Username bridge-opc-host-01 -PasswordFile .\mqtt_password -CaFile .\site-ca.pem [-ServiceAccount DOMAIN\opc-reader]

  Requirements: 64-bit Python 3.11+ for 64-bit OPC servers (OPC servers are out-of-process, so the bitness of the OPC
  Core Components installed with the server must include the one of Python). The OPC Core Components (proxy/stub DLLs)
  come with every OPC Classic server.
#>
param(
    [Parameter(Mandatory = $true)] [string]$Broker,
    [Parameter(Mandatory = $true)] [string]$Site,
    [Parameter(Mandatory = $true)] [string]$EdgeId,
    [Parameter(Mandatory = $true)] [string]$Username,
    [Parameter(Mandatory = $true)] [string]$PasswordFile,
    [string]$CaFile,
    [string]$ServiceAccount,
    [string]$Python = "py",
    [string]$Source = (Resolve-Path "$PSScriptRoot\..\..").Path
)
$ErrorActionPreference = "Stop"
$home_ = Join-Path $env:ProgramData "Opcare\bridge"
$app = Join-Path $env:ProgramFiles "Opcare\bridge"
New-Item -ItemType Directory -Force -Path $home_, "$home_\data", "$home_\secrets", $app | Out-Null

# Private virtual environment with the permissive runtime dependencies only
& $Python -3 -m venv "$app\venv"
& "$app\venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "comtypes>=1.4,<2" "pywin32>=306"
foreach ($d in @("connectors\sdk-python\opcare_connector_sdk", "connectors\opcda\opcda_connector", "edge\edge_agent", "docs\connector-spec\schemas")) {
    $target = Join-Path $app ($d -replace '^.*\\', '')
    if ($d -like "docs*") { $target = Join-Path $app "docs\connector-spec\schemas"; New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null }
    Copy-Item -Recurse -Force (Join-Path $Source $d) $target
}
$sitePackages = & "$app\venv\Scripts\python.exe" -c "import site; print(site.getsitepackages()[-1])"
Set-Content -Path (Join-Path $sitePackages "opcare-bridge.pth") -Value $app
# (the SDK finds the schemas at $app\docs\connector-spec\schemas by walking up from its own files)

# Settings and the broker password (readable by administrators and the service account only)
Copy-Item -Force $PasswordFile "$home_\mqtt_password"
if ($CaFile) { Copy-Item -Force $CaFile "$home_\site-ca.pem" }
$settings = @{ broker = $Broker; site = $Site; edge_id = $EdgeId; username = $Username; password_file = "$home_\mqtt_password";
               data_dir = "$home_\data"; secrets_dir = "$home_\secrets"; connectors = "opcda" }
if ($CaFile) { $settings.ca_file = "$home_\site-ca.pem" }
$settings | ConvertTo-Json | Set-Content -Encoding UTF8 "$home_\bridge.json"
icacls "$home_\mqtt_password" /inheritance:r /grant:r "Administrators:F" "SYSTEM:F" | Out-Null
if ($ServiceAccount) {
    icacls "$home_" /grant "${ServiceAccount}:(OI)(CI)M" | Out-Null
    icacls "$home_\mqtt_password" /grant "${ServiceAccount}:R" | Out-Null
}

# The service. It is hosted by the base python.exe (not the virtual environment's launcher, which the service control
# manager cannot talk to) running a small script that adds the environment's packages; pywin32's servicemanager then
# connects to the service control manager (the way frozen Python services do).
$base = & "$app\venv\Scripts\python.exe" -c "import sys; print(sys._base_executable)"
$sitePackages = & "$app\venv\Scripts\python.exe" -c "import site; print(site.getsitepackages()[-1])"
@"
import site, sys
site.addsitedir(r"$sitePackages")
sys.path.insert(0, r"$app")
from edge_agent.winservice import main
main()
"@ | Set-Content -Encoding ASCII "$app\bridge_service.py"
if (Get-Service OpcareBridge -ErrorAction SilentlyContinue) {
    Stop-Service OpcareBridge -ErrorAction SilentlyContinue
    sc.exe delete OpcareBridge | Out-Null
    Start-Sleep -Seconds 2
}
sc.exe create OpcareBridge binPath= "`"$base`" `"$app\bridge_service.py`"" start= auto DisplayName= "Opcare DAQ edge bridge (OPC Classic)" | Out-Null
if ($LASTEXITCODE) { throw "sc.exe create failed ($LASTEXITCODE)" }
sc.exe description OpcareBridge "Reads OPC DA / HDA servers on this computer for the Opcare Data Acquisition Platform (read-only)." | Out-Null
if ($ServiceAccount) {
    $cred = Get-Credential -UserName $ServiceAccount -Message "Password of the account the bridge runs as (it needs DCOM access to the OPC server)"
    sc.exe config OpcareBridge obj= $ServiceAccount password= $cred.GetNetworkCredential().Password | Out-Null
}
Start-Service OpcareBridge
Write-Host "Opcare bridge installed and started (log: $home_\bridge.log). In the platform, set the OPC Classic source's edge node to '$EdgeId'."
Write-Host "Remove it with: Stop-Service OpcareBridge; sc.exe delete OpcareBridge"
