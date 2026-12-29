# 9router Patch Manager

[![Published version](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fphmyhu1710.dev%2Fupdate%2F9router-patcher%2Fversion.json&query=%24.version&label=published&style=flat-square)](https://phmyhu1710.dev/update/9router-patcher/version.json)
![Windows](https://img.shields.io/badge/platform-Windows-0078D6?style=flat-square)
![Router target](https://img.shields.io/badge/9router-0.6.5-374151?style=flat-square)

Manage a local [9router](https://www.npmjs.com/package/9router) installation on Windows. Open the dashboard to see whether the router is running, which clients are sending requests and which patch groups need attention.

[Quick start](#quick-start) · [Dashboard guide](docs/dashboard.md) · [Troubleshooting](docs/troubleshooting.md) · [Changelog](CHANGELOG.md)

![Overview showing three active requests from Codex and Claude Code, with three patches pending](docs/images/dashboard.png)

*Patch Manager 2.3.3 with sample traffic. The dashboard uses Vietnamese labels. The guides pair those labels with English instructions.*

## Quick start

Install **Node.js and npm** and make them available on `PATH`. Use **Node.js 22 or newer** for Fingerprint. Patch Manager manages a separate global installation of **9router 0.6.5**. The [catalogue](patches.toml) contains 148 patches in 125 groups for that specific build.

> [!WARNING]
> The desktop launcher can apply missing patches and restart the router. Let active requests finish first. If you already use another router version, review the [update options](docs/dashboard.md) before changing your global installation.

### Windows executable

1. Open the [published manifest](https://phmyhu1710.dev/update/9router-patcher/version.json). Download the executable from its `url` field. The published build may differ from the [source version](version.py).
2. In PowerShell, run `Get-FileHash -Algorithm SHA256 .\9router-patch-v2.3.3.exe` using the actual downloaded filename. Compare the result with `sha256` in the manifest. Stop if they differ. The executable is unsigned.
3. Launch the executable. The startup checks can offer to install the supported router version if it is missing. Open [Patch Manager](http://127.0.0.1:20129/) if the browser does not open automatically.

### Run from source

Use Python 3.11 or newer. For a fresh installation, install the supported router with `npm install -g 9router@0.6.5`. Skip that command if the target version is already installed.

```powershell
git clone https://github.com/SmallFCraft/9router-patcher.git
cd 9router-patcher
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Visit [the local dashboard](http://127.0.0.1:20129/). Select **Bản vá** to review pending groups. Running `main.py` starts the dashboard directly. Use `app.py` for the desktop launcher with startup checks and tray controls.

## How it works

```mermaid
flowchart LR
    Client["Client app"] -->|Requests| Router["9router · 20128"]
    Router --> Provider["Model provider"]
    UI["Patch Manager · 20129"] -->|Status and control| Router
    UI -->|Optional service| Headroom["Headroom · 8787"]
    UI --> Engine["Patch engine"]
    Catalog["patches.toml"] --> Engine
    Engine -->|Back up, patch and check| Files["Installed router files"]
    Router -.->|Loads at startup| Files
```

The dashboard listens on `127.0.0.1:20129`. The engine backs up changed files, checks the resulting JavaScript with `node --check` and rolls back a failed write or syntax check. A running router must reload changed code. The dashboard handles that restart.

## Guides

| Task | Guide |
| --- | --- |
| Check traffic, control services, filter logs or update 9router | [Dashboard and launcher](docs/dashboard.md) |
| Inspect patch states, diagnose missing anchors or use the Python API | [Patch catalogue and engine](docs/patches.md) |
| Compare reported model IDs against your rules | [Model Guard](docs/model-guard.md) |
| Compare answer patterns through 9router or a custom HTTPS API | [Fingerprint](docs/fingerprint.md) |
| Set timeouts, provider options and User-Agent versions | [Configuration](docs/configuration.md) |
| Resolve startup, update and sampling problems | [Troubleshooting](docs/troubleshooting.md) |
| Run offline checks without changing your installation | [Testing](docs/testing.md) |
| Rebuild the dashboard bundle or package a Windows executable | [Build and release](docs/build-and-release.md) |

**Fingerprint can incur charges.** Each round requests three samples. Retries can cost extra. In **API tùy chỉnh**, the key and requests go directly to the host you enter, outside 9router and Model Guard. Use only trusted destinations and accounts you are authorized to use.

This project modifies a local installation of third-party software. Follow the terms of your providers and keep backups, logs and credentials private.
