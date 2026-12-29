# Troubleshooting

[README](../README.md) · [Dashboard](dashboard.md) · [Configuration](configuration.md)

## The dashboard will not open

Patch Manager listens on [127.0.0.1:20129](http://127.0.0.1:20129/). The router uses port `20128`. If the manager is already in the system tray, open it from there. To identify a listener without changing anything, run this in PowerShell.

```powershell
Get-NetTCPConnection -LocalPort 20129 -State Listen -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

If another application owns the port, identify it before closing anything. The launcher's `--force` flag does not release the port.

## The dashboard still shows the old version

The sidebar shows the running manager version. A new file in `dist/` does not change an already running instance. Check the downloaded file with `--version` and compare it with the sidebar. The version on **Tổng quan** beside port `20128` belongs to 9router.

If you see **Cần khởi động lại**, let active jobs finish and save any Fingerprint results you need. Restart Patch Manager from its controls and reload the page. A desktop launch can also apply missing patches and restart 9router.

## The router is missing or a patch reports a dead anchor

Check the npm installation visible to the shell that starts Patch Manager.

```powershell
Get-Command node, npm -All | Select-Object Name, Source
npm root -g
npm list -g 9router --depth=0
```

The launcher resolves Node and npm from `PATH`. With several installations, the first matching executable determines which global package is visible. The catalogue targets **9router 0.6.5**. Review [update choices](dashboard.md) before reinstalling or downgrading. For a matching build with a missing anchor, use the [read-only locator](patches.md#diagnose-an-anchor).

## An update stalls or npm reports EBUSY

File-lock detection can take a minute. Watch the update console before starting another job. Save work in applications holding installation files and close those applications normally. Review **Tự khởi động lại tiến trình** before retrying. If the install succeeded but patching failed, check **Bản vá** and router status before sending traffic.

## Traffic disappears or the app name is unknown

- **Đã kết nối** means the app is connected. Between calls an active session can have zero requests in flight.
- **Dữ liệu tạm gián đoạn** means the last sample may be stale. Wait for the next refresh or select **Thử lại**. Check **Nhật ký** for router errors.
- **Chưa rõ ứng dụng** means the router could not attribute the request. Check the `traffic-client-label` and `traffic-client-counts` patches and confirm the router has reloaded the patched build.

## Fingerprint cannot finish a check

| Symptom | What to check |
| --- | --- |
| A model is missing | Check enabled providers and models in 9router. The router model list can be cached for 60 seconds. Custom API mode also allows a manually entered model ID. |
| A custom endpoint fails | Check the public HTTPS host, API prefix, selected protocol and provider permissions. Local or private addresses and redirects are rejected. Do not share your key or a credential-bearing URL. |
| Only two samples are usable | Read the failed sample. If retry is available, choose a language and retry that sample to keep the other two. Each retry can incur charges. |
| Access is refused or Model Guard stops the run | Stop sampling. Check account permissions or the guard rule. Do not switch identities to retry a refusal. |
| The scorer fails to load | Check for Node.js 22 or newer on `PATH` and access to the package registry. Leave digest checks enabled. See [scorer and reference bank](fingerprint.md#scorer-and-reference-bank). |

For a support request, include the manager and router versions, the action taken and a short, redacted error. Remove credentials, private paths, provider account details and request contents.
