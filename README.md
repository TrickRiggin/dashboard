# XENEON Dashboard

A localhost-only Windows dashboard built for the 2560×720 Corsair XENEON Edge. It replaces the useful part of iCUE with a small Python server and a static browser UI: no npm, no build step, and no cloud service required.

This is a personal control-room dashboard, not a general iCUE widget or a plug-and-play hardware monitor. The defaults are safe and generic; the deeper hardware integrations are intentionally easy to adapt.

## What it shows

- A clock, workday countdown, weather, air quality, and indoor temperature.
- Local CPU, GPU, VRAM, RAM, power, temperature, storage, network, and Node.js process telemetry.
- Optional NVIDIA DGX Spark telemetry over OpenSSH.
- Optional Sentry, Railway, Vercel, and GitHub status.
- Local Claude Code and Codex session activity.
- An annunciator panel for offline services, sensor failures, and heat thresholds.

The UI targets a physical 2560×720 display. It is deliberately dense, square, and phosphor-green rather than responsive SaaS wallpaper.

## Requirements

- Windows 11
- Python 3.11 or newer
- Microsoft Edge or Google Chrome
- Optional: [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) for richer sensor data
- Optional: NVIDIA drivers and `nvidia-smi` for GPU data
- Optional: Windows OpenSSH aliases for remote DGX Spark hosts

The application uses only Python's standard library.

## Quick start

```powershell
git clone https://github.com/TrickRiggin/dashboard.git
Set-Location dashboard
Copy-Item config.example.json config.json
Copy-Item .env.example .env
& '.\Start XENEON Dashboard.bat'
```

You can also run the launcher directly:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-dashboard.ps1
```

The launcher starts the server at `http://127.0.0.1:44771/` and opens a chromeless browser window on the first 2560×720 display it finds.

## Configuration

Copy `config.example.json` to `config.json`, then edit the local copy. `config.json` is ignored because it normally contains your location, work schedule, and SSH host aliases.

`spark.hosts` accepts OpenSSH host aliases such as `my-spark`. The dashboard calls the system `ssh` client; it does not read, store, or ship SSH keys or SSH configuration.

`headnode.host` accepts a Linux head node SSH alias. Set it in your local config (blank disables polling). The host needs Python 3, key-based SSH access, and an already trusted SSH host key. It reports CPU load/package temperature, RAM excluding reclaimable cache, root filesystem usage, physical-NIC traffic, and uptime. Polling runs every 5 seconds, backing off to 30 seconds when offline. No remote files or packages are installed.

Optional provider credentials live in `.env`, which is also ignored:

| Integration | Variables |
| --- | --- |
| Sentry | `SENTRY_AUTH_TOKEN`, `SENTRY_ORG` |
| Railway | `RAILWAY_API_TOKEN` |
| Vercel | `VERCEL_ACCESS_TOKEN`, `VERCEL_TEAM_ID` |
| GitHub | `GITHUB_PAT` or `GITHUB_TOKEN` |

Missing credentials simply leave the corresponding panel offline.

## Safety

The server refuses to bind to anything except an IPv4 loopback address or `localhost`. That guard is intentional: the dashboard can terminate local Node.js processes, resolve Sentry issues, and read remote hardware statistics.

The Node and Sentry actions require a deliberate hold gesture in the UI and a dashboard-specific request header. Those are operator safeguards, not authentication. Do not remove the loopback restriction unless you also add real authentication and transport security.

The launcher will restart an existing dashboard process on its configured port. If another application owns that port, it fails closed instead of killing the unrelated process.

## Hardware notes

The checked-in sensor preferences are tuned for one Windows workstation, including a Ryzen 9 9950X3D, an NVIDIA GPU, LibreHardwareMonitor, and an Antec Vortex View display. Missing hardware degrades to blank or fallback readings; adapt the sensor IDs and thresholds in `server.py` for your machine.

Remote Spark polling uses one SSH round trip per host and expects Linux tools including `nvidia-smi`, `free`, `/proc/stat`, and `/proc/net/dev`.

## Development

The whole stack is four active source files:

- `server.py` — HTTP APIs, hardware reads, remote polling, and provider integrations
- `static/index.html` — tile structure
- `static/styles.css` — layout and visual system
- `static/app.js` — polling, formatting, and UI behavior

Refresh the dashboard window after frontend edits. Restart the Python process after changing `server.py`.

Basic checks:

```powershell
python -m py_compile .\server.py
node --check .\static\app.js
```

## License

The application code is released under the [MIT License](LICENSE). Bundled fonts retain their SIL Open Font License terms; see [third-party notices](THIRD_PARTY_NOTICES.md) and [`static/fonts/OFL.txt`](static/fonts/OFL.txt).
