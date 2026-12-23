<#
  Opcare DAQ - Windows Server installation media (roadmap 7.2). Run on a Windows computer with internet, in the
  repository at the release tag, with Python 3.12 (64-bit) on PATH:

      .\deploy\windows\build_bundle.ps1 -Out C:\opcare-1.0.0-windows

  The folder holds everything the server needs, so install.ps1 downloads nothing:
      python-3.12.x-amd64.nupkg        Python (python.org's build, as a NuGet package: unpacked, no installer; PSF licence)
      mosquitto-2.x-install-windows-x64.exe   the MQTT broker (Eclipse Mosquitto, EPL-2.0 / EDL-1.0; a separate program)
      wheelhouse\                      the Python packages (requirements.txt), as wheels
      opcare\                          the platform, the connectors, the edge agent, the web pages, the schemas, deploy\
      SHA256SUMS
#>
param(
    [string]$Out = "opcare-1.0.0-windows",
    [string]$PythonVersion = "3.12.8",
    [string]$MosquittoVersion = "2.0.20"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
if (Test-Path $Out) { throw "$Out exists" }
New-Item -ItemType Directory -Force -Path $Out, "$Out\wheelhouse", "$Out\opcare" | Out-Null
$Out = (Resolve-Path $Out).Path
# Python as its NuGet package (python.org's full 64-bit build as a plain folder): no installer, no registry, so it never
# collides with another Python on the server
Invoke-WebRequest "https://www.nuget.org/api/v2/package/python/$PythonVersion" -OutFile "$Out\python-$PythonVersion-amd64.nupkg"
Invoke-WebRequest "https://mosquitto.org/files/binary/win64/mosquitto-$MosquittoVersion-install-windows-x64.exe" -OutFile "$Out\mosquitto-$MosquittoVersion-install-windows-x64.exe"
python -m pip download --disable-pip-version-check -q -r "$PSScriptRoot\requirements.txt" pip setuptools wheel -d "$Out\wheelhouse"
if ($LASTEXITCODE) { throw "pip download failed" }
foreach ($d in @("platform\daq_platform", "platform\web", "connectors", "edge\edge_agent", "docs\connector-spec\schemas", "docs\connector-spec\schemas-control", "docs\manuals",
                 "deploy\windows", "deploy\mosquitto", "deploy\setup.py", "tools\soak", "tools\simulators", "tools\licensing", "tools\deploy")) {
    $dst = Join-Path "$Out\opcare" $d
    New-Item -ItemType Directory -Force -Path (Split-Path $dst) | Out-Null
    Copy-Item -Recurse -Force (Join-Path $repo $d) $dst
}
Get-ChildItem -Recurse -Directory "$Out\opcare" -Filter __pycache__ | Remove-Item -Recurse -Force
Get-ChildItem -Recurse -Directory "$Out\opcare\connectors" -Filter tests | Remove-Item -Recurse -Force
Get-ChildItem -Recurse -File $Out | Where-Object Name -ne "SHA256SUMS" | ForEach-Object {
    "{0}  {1}" -f (Get-FileHash -Algorithm SHA256 $_.FullName).Hash.ToLower(), $_.FullName.Substring($Out.Length + 1).Replace("\", "/")
} | Set-Content -Encoding ASCII "$Out\SHA256SUMS"
$mb = [math]::Round((Get-ChildItem -Recurse -File $Out | Measure-Object Length -Sum).Sum / 1MB)
Write-Host "Windows installation media: $Out ($mb MB). On the server: .\opcare\deploy\windows\install.ps1 -Bundle $Out -Site <site> -Hostname <name>"
