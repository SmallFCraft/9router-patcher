# Testing

[README](../README.md) · [Build and release](build-and-release.md)

## Run the launcher checks

From the repository root on Windows, use Python 3.11+ and Node.js on PATH. Install the project dependencies, pytest and HTTPX for FastAPI's test client.

```powershell
python -m pip install -r requirements.txt
python -m pip install pytest httpx
python -X utf8 -m pytest tests/test_launch_source.py -q -s
```

These checks use mocked process operations and temporary Node.js scripts. They require no scratch plugin or running router. Keep `-s` because pytest's file descriptor capture can cause `WinError 6` in Windows subprocesses. `-X utf8` avoids CP1252 decoding warnings.

## Run the suite on a scratch installation

The suite covers patch migrations, streaming, retries, cancellation, client identity, the encrypted loader, ZIP export, updates, the dashboard and packaging. Some tests inspect installed build files, so results depend on the catalogue already applied.

The following command requires `n9r_scratch`, a local pytest plugin **not included in this repository**. Without it, use the launcher checks above. Removing `-p n9r_scratch` can point tests at the real installation.

1. Prepare a disposable copy of 9router 0.6.5 with the catalogue applied and a separate scratch backup directory.
2. Make the plugin importable by the same Python interpreter. Verify it redirects `engine.install_dir()` to the disposable package directory and `engine.BACKUP_ROOT` to the scratch backup directory.
3. Run the suite below. Run the launcher checks separately as shown above because the plugin replaces the function tested by `test_node_and_npm_lookups_all_go_through_which_on_path`.

```powershell
python -X utf8 -m pytest tests/ -q -s -p n9r_scratch --ignore=tests/test_e2e_binary.py --ignore=tests/test_launch_source.py
```

The optional 3D dashboard checks use Playwright's Chromium by default. Set `DASHBOARD_TEST_CHROMIUM` to use an existing Chromium executable.

## Compiled executable

> [!WARNING]
> [test_e2e_binary.py](../tests/test_e2e_binary.py) launches `dist/9router-patch.exe` when it exists and port 20129 is free. Its boot doctor can apply pending patches to the real installation and restart the router. The pytest plugin cannot redirect the standalone executable. Run this test only when those changes are acceptable.

## Recorded results

The staged Patch Manager **2.3.3** build on a fresh 9router **0.6.5** scratch installation recorded **865 passed, 7 skipped** with both files excluded as above. The separate launcher run recorded **15 passed**. These counts exclude the compiled executable test.

Earlier scratch runs used different catalogues and exclusions. On 0.6.5, versions 2.2.28.6 and 2.2.28.5 recorded 664 and 642 passes respectively, each with 6 skipped and 1 deselected. On 0.6.3, version 2.2.28 recorded 634 passed, 4 skipped and 1 deselected. The measured 0.6.1 baseline was 628 passed and 4 skipped. The earlier estimate of 630 passes was never verified.
