# Windows Server

For customers whose IT runs Windows only. Supported: Windows Server 2019, 2022 and 2025, and Windows 10/11 for small
sites. It is the same platform and edge agent as on Linux, here as Windows services, with Eclipse Mosquitto as the
broker. Nothing is downloaded on the server.

## Media (Opcare side, 15 minutes on a Windows computer with internet and Python 3.12)

```powershell
.\deploy\windows\build_bundle.ps1 -Out D:\opcare-1.0.0-windows
```

The folder holds:
- Python (python.org's build, as its NuGet package: unpacked, no installer);
- the Mosquitto installer;
- `wheelhouse\` (every Python package);
- `opcare\` (the platform, the connectors, the edge agent and the web pages);
- `SHA256SUMS`.

## Install (20 minutes on the server, as administrator)

```powershell
D:\opcare-1.0.0-windows\opcare\deploy\windows\install.ps1 -Bundle D:\opcare-1.0.0-windows -Site plant-1 -Hostname daq.plant.local `
    [-DbUrl postgresql://opcare@dbserver/opcare -DbPasswordFile .\dbpass] [-Licence .\plant-1.opcare-licence] [-TimeZone "Africa/Cairo"]
```

What the installer does:
1. Checks the media against `SHA256SUMS`.
2. Unpacks a private Python in `C:\Opcare\python` (no installer, no registry, not on PATH) and its packages in `C:\Opcare\venv`, from the
   wheelhouse.
3. Copies the program to `C:\Opcare\app`.
4. Installs Mosquitto as its service `mosquitto`: plain listener on 127.0.0.1 only, TLS on 8883 for gateways.
5. Writes the settings, secrets and site certificates in `C:\ProgramData\Opcare`, readable by Administrators and
   SYSTEM only.
6. Registers the services **OpcarePlatform** and **OpcareEdge**: automatic start, restart on failure.
7. Opens the firewall on 8443 (HTTPS) and 8883 (gateways).

Then open `https://daq.plant.local:8443`. The first admin's password is in
`C:\ProgramData\Opcare\secrets\platform\admin_password`.

**Running it again upgrades:** the program files are replaced; settings, secrets and data are kept.

## Day to day

- **Logs:** `C:\ProgramData\Opcare\logs\` (`platform.log`, `edge.log`, `mosquitto.log`) and the Windows event log.
- **Services:** `Restart-Service OpcarePlatform`, `Get-Service Opcare*`.
- **Database:** SQLite in `C:\ProgramData\Opcare\daq.db` by default. Back it up with the services stopped, or use
  PostgreSQL (`-DbUrl`) for more than about 20,000 tags.
- **Remove:** `deploy\windows\uninstall.ps1`. Data is kept unless you add `-RemoveData`.

**CI:** job `fresh-install-windows` on `windows-latest`:
1. builds the media;
2. installs from it;
3. verifies values through the OpcareEdge service, and the licence;
4. restarts the services and checks they come back.
