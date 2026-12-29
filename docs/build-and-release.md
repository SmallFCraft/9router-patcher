# Build and release

[README](../README.md) · [Testing](testing.md)

Run PowerShell from the repository root on Windows with Python 3.11+.

```powershell
python -m pip install -r requirements.txt
```

## Rebuild the dashboard bundle

Skip this step if the bundled JavaScript is current. After editing `device.js`, `pcb-art.js` or `fingerprint.js` in [tools/dashboard](../tools/dashboard/), run these commands before packaging.

```powershell
npm --prefix tools/dashboard ci
npm --prefix tools/dashboard run build
```

The first command installs the locked development dependencies. The second bundles Three.js and the dashboard code into [templates/assets/device.js](../templates/assets/device.js). The Python build packages the existing templates without running npm.

## Build the executable

Check `APP_VERSION` and `APP_CHANGELOG` in [version.py](../version.py). Close running copies of the dashboard and keep archives outside `dist/`. If an output file is locked, the build can force-close processes by executable name. After staging, it removes older `9router-patch*.exe` files and the legacy `dist/files/` directory.

**Choose one command.** Both modes overwrite the same executable, versioned copy and manifest. Running the development build last replaces the release artifacts.

| Purpose | PowerShell command | Compression |
| --- | --- | --- |
| Release | `python build_app.py` | zstd level 3 via `--low-memory` |
| Local development | `python build_app.py --fast` | None, faster build and larger file |

[build_app.py](../build_app.py) encrypts `patches.toml` with AES-256-GCM and compiles the launcher with Nuitka. The executable decrypts the catalogue in memory. It leaves the plaintext catalogue out of the temporary extraction directory.

The local executable is `dist/9router-patch.exe`. Launching it runs the boot doctor, which can apply pending patches and restart the installed router. The dashboard opens at `http://127.0.0.1:20129`. Recipients need Node.js and npm on PATH. Headroom is optional and can finish starting in the background after a three-second wait.

## Publish a release

Use a successful **release** build. Publish both files directly under [the update root](https://phmyhu1710.dev/update/9router-patcher/). Keep the manifest at this URL because existing installations have it compiled in.

1. Check `dist/version.json` for the expected `version`, `url`, `sha256` and `changelog`.
2. Upload `dist/9router-patch-v<APP_VERSION>.exe` first. Verify that the manifest URL for the executable returns HTTP 200 and that the downloaded file's SHA-256 matches the manifest.
3. Upload `dist/version.json` last. Publishing it earlier can send existing installations to a missing executable.
