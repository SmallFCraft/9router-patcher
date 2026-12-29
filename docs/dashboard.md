# Dashboard and launcher

[Back to the README](../README.md)

Open [Patch Manager](http://127.0.0.1:20129/) to manage the installation. The router has its own [dashboard](http://127.0.0.1:20128/). Patch Manager accepts local requests only and checks the origin of requests that change state. It reads router statistics through the local API and never opens the router's `data.sqlite` directly.

**Launcher.** Run `9router-patch.exe` to run the boot checks and open the dashboard in your default browser. From source, use `python app.py`.

| Option | Effect |
| --- | --- |
| `--tray` | Start hidden in the Windows system tray without opening a browser. |
| `--force` | Run the boot checks and attempt to start the server even if the port is busy. This does not free the port. |
| `-v`, `--version` | Print the Patch Manager version and exit. |

In the console, press **Enter** to open the dashboard, **L** for logs, **H** to hide the console or **Q** to quit Patch Manager. The tray menu also opens the router dashboard.

**Navigation.** The seven views below use the same browser tab. Bookmark the paths relative to `http://127.0.0.1:20129`. Update and Logs load on first visit. Their standalone URLs, `/update` and `/logs`, also work.

**Refresh.** Select **Làm mới** for a manual refresh. The optional 15-second refresh is off by default. The browser remembers your choice. Automatic checks pause when the browser tab is hidden and skip busy forms. The dashboard updates changed panels in place and leaves the update console and logs alone.

## Overview (`/`)

Open **Tổng quan** to check router status and pending patches. Switch between the 3D and compact layouts in the sidebar.

- **Luồng** shows providers on the left, the router in the middle and clients on the right. Orange arrows carry requests toward providers. Blue arrows carry responses back. The diagram fits the active providers automatically. Pause stops only the animation.
- **Thiết bị** opens the assembled router. Choose **Tách lớp** or **Bo mạch** to inspect it. In either view, scroll over the scene or use **+** and **−** to zoom. The reset button restores the default camera.

While visible, the traffic diagram checks local activity about every three seconds, independently of the 15-second dashboard refresh. A connected app may have no active requests. If the router cannot identify the client, the diagram shows **Chưa rõ ứng dụng**. An error link opens the router log. See [traffic troubleshooting](troubleshooting.md#traffic-disappears-or-the-app-name-is-unknown).

**Service controls.** Choose **Điều khiển** to start or stop 9router and optional Headroom together, or to control Headroom separately. Stopping the router interrupts clients using the proxy. The stack starts 9router on port `20128` first. Headroom can take tens of seconds to listen on `8787`, so startup waits only three seconds for it and reports its status separately.

For scripts, use the same managed lifecycle. Save work before stopping services.

```python
import updater

updater.stop_router_stack(print)
updater.start_router_stack(print)
```

The stop operation closes the router first, then Headroom. If the installation's own `cli.js` supervises the server, the manager stops that process tree to prevent it from immediately spawning a new server. It preserves Windows quoting in saved launch commands, including paths with spaces. Starting a second server manually can leave the old process serving stale code. If startup fails, check the launch output and `logs\router-*.log` for errors such as `MODULE_NOT_FOUND`.

## Patches (`/#patches`)

Open **Bản vá** to search by name or description and filter groups by status. Expand a group to inspect each patch. **Apply and revert operate on a whole group or the entire catalogue.** Individual rows show status only. The dashboard hides patch payloads.

![Patch groups, status filters and available actions](images/patches.png)

*Screenshot uses sample data. Counts and states depend on your installation.*

| State | Meaning |
| --- | --- |
| `clean` | The original code is available to patch. |
| `applied` | The replacement is present. |
| `partial` | Only part of the expected change is present, or group members have different states. |
| `dead-anchor` | The expected code cannot be located. Check the installed version before retrying. |

See the [patch guide](patches.md) for engine commands and anchor diagnosis.

## Update (`/#update`)

**Cập nhật** manages two separate products. The Patch Manager controls check for a new manager release, enable automatic manager updates and, in the executable build, start the manager with Windows. The compatible-version action reinstalls the supported 9router release and can downgrade a newer installation.

For the 9router update job, expand **Cập nhật nâng cao**.

1. Leave **Cài phiên bản mới nhất trên npm** unchecked to install the catalogue target, currently `9router@0.6.5`. Checking it sets `skip_gate` and installs `9router@latest`, which may be incompatible. **Neither dashboard choice runs an anchor dry run before installation.**
2. Save work in applications using the installation. **Tự khởi động lại tiến trình** (`autostop`) is checked by default. The job checks for file locks, stops running stack services and may close other processes holding installation files. Turn it off to manage those processes yourself. Open files can cause npm to fail with `EBUSY`.
3. Select **Cập nhật và áp dụng lại bản vá**. Follow the console as the job checks local and npm versions, checks locks, installs the selected package globally, restores `better-sqlite3` if missing and reapplies the catalogue.
4. Check the final patch and service states. The job attempts to restart processes it stopped, even after an npm or patch failure. Services already stopped stay stopped. If npm fails, the job skips patching. If patching fails after installation, the router may be running without the patches. Reinstall the compatible version and verify the groups before resuming traffic.

Returning to Update reuses the loaded panel. Open **Lịch sử cập nhật** to review past runs.

## Logs (`/#logs`)

**Nhật ký** shows snapshots from five sources. Link directly to a source with `/#logs/doctor` (startup checks), `/#logs/update` (update history), `/#logs/app`, `/#logs/router` or `/#logs/headroom`. On the standalone page, use paths such as `/logs#router`.

The dashboard reuses the snapshot for 15 seconds when you switch away and back. Returning after that interval fetches a new snapshot. Select **Làm mới** to fetch one immediately, or reload the standalone page. Search and severity filters survive dashboard tab changes.

- Press **/** to search, **Enter** or **Shift+Enter** to move between matches and **Esc** to clear the search. Filter by errors or warnings, toggle line numbers and wrapping, or jump to the bottom.
- Copy the selected source, download a `.txt` file or copy all diagnostics. Review exported text before sharing it.
- **Xóa thẻ này** clears the selected source. **Xóa tất cả** clears every source, including update history. Clearing is irreversible. Save any diagnostics you need first.

## Model Guard (`/#guard`)

Choose which requested models to check and how to handle a mismatch. Review the [Model Guard guide](model-guard.md) before changing aliases, blocked IDs or provider rules.

## Fingerprint (`/#fingerprint`)

Opening **Fingerprint** does not start a model check. Review the destination and round count before starting. Each full round sends three potentially billable samples. See the [fingerprint guide](fingerprint.md) for connection options, retries and results.

## Settings (`/#settings`)

Open **Cài đặt** to see the effective Codex CLI and Claude Code User-Agent versions. **Kiểm tra ngay** checks npm immediately. The optional daily check updates version numbers without a router restart. See [configuration](configuration.md) for overrides and fallback values. The startup and manager update shortcut opens **Cập nhật**.
