# 9router Patch Manager

[![version](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fphmyhu1710.dev%2Fupdate%2F9router-patcher%2Fversion.json&query=%24.version&label=version&style=flat-square)](https://phmyhu1710.dev/update/9router-patcher/version.json)
![platform](https://img.shields.io/badge/platform-Windows-0078D6?style=flat-square)
![python](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square)

Local-only management dashboard and patch engine for the [`9router`](https://www.npmjs.com/package/9router) npm package — an AI proxy that routes Claude-Code-compatible clients (Claude Code, ZCode, …) across multiple LLM providers, API keys and combo fallback chains.

This repository does **not** contain the proxy. It manages a locally installed copy of it: it patches the installed build byte-for-byte, keeps the router stack running and keeps itself up to date.

[How it works](#how-it-works) · [Features](#features) · [Requirements](#requirements) · [Quick start](#quick-start) · [Usage](#usage) · [Patch system](#patch-system) · [Build from source](#build-from-source) · [Testing](#testing) · [Project structure](#project-structure) · [What's new](#whats-new) · [Notes & disclaimer](#notes--disclaimer)

## How it works

```text
┌───────────────────────┐   manages    ┌───────────────────────────────┐
│ 9router Patch Manager │─────────────▶│ 9router (global npm install)  │
│ dashboard   :20129    │              │ router   :20128               │
│ updater · engine      │              │ headroom :8787                │
└───────────┬───────────┘              └───────────────┬───────────────┘
            │ apply / revert                           │ serves Claude-Code-
            ▼                                          ▼ compatible clients
┌───────────────────────┐ byte-exact   ┌───────────────────────────────┐
│ patches.toml          │─────────────▶│ app/.next-cli-build/*.js      │
└───────────────────────┘ find/replace └───────────────────────────────┘
```

- **`main.py`** — FastAPI dashboard (binds `127.0.0.1:20129`): provider / key / combo overview, live usage stats, patch apply and revert, an update job with a live console.
- **`updater.py`** — update pipeline and stack lifecycle: version probe → lock probe → dry-run anchor gate → stop stack → `npm install` → re-apply patches → restart. Owns the router (`:20128`) and Headroom (`:8787`) processes.
- **`engine.py`** — the patch engine: loads `patches.toml`, scans the installed build, applies and reverses find-and-replace patches atomically with per-operation backups, `node --check` verification and automatic rollback. Pure data and filesystem — no HTTP.
- **`patches.toml`** — the single source of truth for all patches (currently 131), each measured byte-exact against one specific build of `9router`.

## Features

- **Dashboard** — providers, keys and combos at a glance, live usage, per-group patch state, logs, and a guided update job.
- **Patch engine** — 131 byte-exact patches in 105 groups. Groups apply and revert atomically; a build that already carries an older payload revision is migrated in place.
- **Stream watchdog** — a first-content deadline, a semantic idle budget, a bounded terminal drain, client-cancel propagation and a bounded Responses reader. Nothing reaches the client until a stream has produced 16 KB of real output, so one that stalls or drops before that falls back to the next combo model instead of failing the session.
- **JSON requests** — a non-stream answer is assembled from SSE, so a stream that breaks before it is complete has sent nothing: the request is retried once on the same account, and a key is no longer locked for 30 s over a dropped connection.
- **Failover** — transient upstream errors fall back to the next account or combo model with a short lock, instead of aborting the request or locking a key.
- **Provider request limits** — a request stays inside a provider's hard limits without touching the client's own history: PatchBay receives at most 32 tools and 100 messages, Xingchi at most the 80 newest model turns of the whole request.
- **Provider compatibility** — WorkBuddy as a first-class provider (OAuth, token refresh, quota), CLI-only endpoints such as AgentRouter and Xingchi, and Responses / Anthropic format fixes.
- **Managed stack** — one port-aware lifecycle to start, stop and restart the router and Headroom in the right order.
- **Standalone `.exe`** — one file, self-updating, starts with Windows, hides to the system tray; the patch catalogue is embedded encrypted.
- **CLI diagnostics** — `python -m engine locate` shows where a dead anchor moved in a new build.

## Requirements

- **Windows** — the stack lifecycle uses `taskkill /T /F` and drive-letter paths; other platforms are untested.
- **Node.js + npm** — the managed stack runs on Node.
- **9router `0.5.123`** — the build every patch is measured against, pinned in [`config.py`](config.py) (`TARGET_9ROUTER_VERSION`) and [`patches.toml`](patches.toml) (`target_version`).
- **Python 3.11+** (developed on 3.14) — only when running from source or building. Dependencies are listed in [`requirements.txt`](requirements.txt).

## Quick start

> [!IMPORTANT]
> Install `9router@0.5.123` specifically. Plain `npm install -g 9router` resolves to `@latest`, and a newer build may no longer match the patch anchors. In that case the engine reports `dead-anchor` and refuses to write.

### Standalone executable (no Python needed)

1. Download the executable named in [`version.json`](https://phmyhu1710.dev/update/9router-patcher/version.json) — `9router-patch-v<version>.exe`; the manifest also carries its SHA-256.
2. Double-click it. The boot doctor checks Node.js and npm, offers to install `9router@0.5.123` if it is missing, applies the patches and starts the router stack.
3. The dashboard opens at `http://127.0.0.1:20129`.

On later launches the same doctor runs again: it downloads a newer version of the manager if one is published, applies any patch that is missing, and restarts the router only when something actually changed.

- **Not bundled**: the `.exe` manages the stack but does not include Node or 9router — Node.js and npm must already be on the machine.
- **Found through npm, not by location**: the executable may sit on any drive. It looks 9router up with `npm root -g`, using the first `npm` on `PATH`, and resolves Node and npm on `PATH` only — a `node.exe` dropped next to the executable is ignored. With two Node.js versions on one machine, the intended one has to come first on `PATH`.
- **SmartScreen**: the binary is not code-signed, so Windows may show an unknown-publisher warning on first launch (*More info* → *Run anyway*).
- **Files it writes**: logs and stack state go to `%APPDATA%\9router-patch\logs\`; snapshots of the patched build go to `9router-backups\` next to the `.exe`.

### From source

```powershell
git clone https://github.com/SmallFCraft/9router-patcher.git
cd 9router-patcher
pip install -r requirements.txt
npm install -g 9router@0.5.123
python main.py
```

Open `http://127.0.0.1:20129` and apply the patches from the dashboard. `python app.py` runs the same boot doctor as the executable and then starts the dashboard.

## Usage

### Dashboard

The dashboard is local-only: it refuses any request not addressed to `127.0.0.1:20129`, and every mutating `POST` must carry the page's own `Origin` / `Referer`. It never reads the proxy's `data.sqlite` and never logs `.env` contents.

| Page | What you can do |
|------|-----------------|
| `/` | Inspect the installed build and each patch's state (`applied` / `clean` / `partial` / `dead-anchor`); apply or revert a patch or a whole group |
| `/logs` | Live router and patcher logs |
| `/update` | Run the update job, start or stop the router and Headroom, self-update the manager, toggle start-with-Windows |

Payloads and internal file paths are not rendered in the browser.

### Launcher

```text
9router-patch.exe [--tray] [--force]
9router-patch.exe -v
```

| Option | Effect |
|--------|--------|
| `--tray` | Start hidden in the system tray without opening a browser |
| `--force` | Skip the busy-port check and run the boot doctor and server anyway |
| `-v`, `--version` | Print the version and exit |

In the console window: `Enter` opens the dashboard, `L` opens the logs, `H` hides the console to the tray and `Q` quits. The tray menu also links to the 9router dashboard on `:20128`.

### Update job

The job on `/update` updates 9router and re-applies every patch:

1. Probe the local version and the npm `latest` version.
2. Dry-run the patch anchors against the new tarball. Any dead anchor stops the job **before** the installation is touched.
3. Find the processes holding the installation, stop the stack, run `npm install`, restore `better-sqlite3`.
4. Re-apply all patches and restart whatever was stopped.

Processes the user had already stopped stay stopped.

### Engine API (Python)

```python
import engine

patches = engine.load_patches(engine.PATCHES_FILE)        # source TOML explicitly
states = engine.scan(engine.build_dir(), patches)         # per-patch state
engine.apply(engine.build_dir(), patches, ids=["empty-stream-fallback"])
engine.revert(engine.build_dir(), patches, group="sse-hang")
```

`ids` accepts patch ids or group names and always expands to whole groups. Every operation runs preflight (no dead or partial anchors, a group must live in one file) → snapshot to the backup root → write all files → `node --check` every written file → roll **every** file back on any failure.

The installed build usually already carries an earlier payload revision. `engine._MIGRATIONS` rewrites those previous byte runs to the current payload in place before preflight, so `apply` upgrades an older patched build instead of failing with `dead-anchor`.

### Diagnosing a dead anchor (CLI)

When an upstream build renames things, a patch's `find` stops matching and the dry-run gate reports `dead-anchor`. Before editing `patches.toml`, ask the engine where that code went in the new build:

```powershell
python -m engine locate upstream-claude-sse-passthrough --build path/to/app/.next-cli-build
```

Output is one block per dead patch:

```text
upstream-claude-sse-passthrough: rename-likely  server/chunks/2380.js:0
  probes khớp: 4/4  (function, "object", d.streamToolCallIds, toolNameMap)
  ---
  function at(a,b,c,d){if(b===a)return d&&c&&"object"==typeof c&&(d.streamToolCallIds||(d.streamToolCallIds=new Map),(0,o.RW)(c,d.streamToolCallIds)),[(0,j.HR)((0,i.F5)(c,d?.toolNameMap),d?.toolNameMap)];
  ---
```

| Verdict | Meaning | What to do |
|---------|---------|------------|
| `applied` | The replacement is already present (shown with `--all`) | Nothing |
| `rename-likely` | Most probe tokens still sit together in one file; only the minified names changed | Remap `find` **and** `replace` together, never `find` alone |
| `fixed-likely` | The tokens are gone or scattered; upstream changed or deleted that code path | The patch is probably obsolete |
| `unknown` | The anchor is too short to yield probe tokens | Read the raw `find` by eye |

`--latest` downloads and unpacks the newest registry tarball into a temp directory instead of using `--build`; `--all` prints every patch, not only the dead ones. Exit codes: `0` = clean or remappable, `1` = at least one patch needs a human decision or is obsolete, `2` = usage or operational error. The command is read-only: it prints evidence and never edits `patches.toml`.

### Managed stack lifecycle

```python
import updater

updater.stop_router_stack(lambda m: print(m))    # taskkill /T /F: router, then headroom
updater.start_router_stack(lambda m: print(m))
```

Always restart the stack through these functions. Starting the server by hand can silently fail to take the port while the old process keeps serving stale code: the stale process holds `:20128` and the new one dies quietly, leaving an empty log.

Three rules keep this working on other people's machines:

- **Stop the supervisor, not only the server.** When 9router was started through its own CLI (`9router` in a terminal, or its tray), `cli.js` is a supervisor that respawns the server one second after it dies. `stop_router_stack` recognises that parent — a process whose command line runs `cli.js` inside the install directory — and kills it with its whole tree. A parent outside the install directory is never touched.
- **Command lines follow Windows quoting.** The default launch quotes both `node` and `custom-server.js`, and a saved command line is tokenized with `CommandLineToArgvW`. A user profile with a space in its name (`C:\Users\DEll 7630`) therefore works for both.
- **A failed launch says why.** When the port does not come up, the dashboard prints the install directory it started from and the error lines from `logs\router-*.log` (for example `MODULE_NOT_FOUND` or a `SyntaxError`).

## Patch system

`patches.toml` is the single source of truth. Each patch is a byte-exact `find` / `replace` pair measured against one specific build of the package:

```toml
[[patch]]
id = "service-error-fast-recover"
order = 13
summary = "400 service_error: fallback immediately, lock model 5s instead of 30s"
why   = "transient provider 400 hit the default 30s model lock and killed the whole provider"
find    = 'function e(a,b,c=0){let f=b?(…).toLowerCase():"";for(let b of d.t2)'
replace = 'function e(a,b,c=0){let f=…;if(400===a&&f.includes("service_error"))return{shouldFallback:!0,cooldownMs:5e3};for(let b of d.t2)'
```

Conventions that keep this sane on minified bundles:

- `order` — explicit apply sequence.
- `group` — patches of one feature live in the same file and apply / revert atomically; `defines` marks a patch that must apply first and revert last when it defines a symbol others call.
- Injected identifiers always use a `$` prefix, so they can never collide with minified single-letter names.
- When the upstream package updates, identifier remaps must change `find` and `replace` **together** — a remapped `find` with an old `replace` passes `node --check` and still breaks at runtime.
- Patch state is version-locked: measurements taken on one build are re-verified by the test suite against the live install.

Changing a patch whose `replace` was already released also needs an entry in `engine._MIGRATIONS`, otherwise an already-patched build keeps the old statement and ends up with both. The authoring rules live in [CLAUDE.md](CLAUDE.md).

### Patch catalogue

131 patches in 105 groups. The table lists the families; every patch has its own `summary` and `why` in [`patches.toml`](patches.toml).

| Family | What it covers | Examples |
|--------|----------------|----------|
| Streaming reliability | Close SSE after terminal events, hold output until the stream has proven itself, retry an empty pre-content stream once, propagate client cancel, bound the Responses reader | `sse-close-translate`, `empty-stream-fallback`, `precontent-retry-once`, `stream-controller-bind-client`, `responses-read-reader` |
| JSON requests | A non-stream request whose upstream stream breaks is retried once on the same account; a dropped connection locks the key for 5 s; `response.incomplete` goes back to the combo without locking a key or rotating accounts | `responses-read-classify`, `disconnect-fast-recover`, `responses-incomplete-no-rotate` |
| Response header budget | A streaming request waits at most 120 s for response headers and then fails once, without retrying the same URL | `response-header-timeout`, `response-header-timeout-no-retry` |
| Failover and error classification | Transient upstream errors fall back with a 5 s lock instead of aborting; `413` never locks a key | `service-error-*`, `4xx-rotate-instead-of-abort`, `payload-too-large-no-lock` |
| Provider request limits | Keep a request inside a provider's hard limits: PatchBay receives at most the first 32 tools and at most 100 messages (system prompts plus the newest ones); Xingchi receives at most the 80 newest model turns of the whole request, whatever its user turns; a request the provider cannot accept never locks the key | `tools-cap-patchbay`, `turn-window-xingchi`, `payload-too-large-no-lock` |
| Request and tool shaping | Hoist `role:"system"` to top-level `system`, merge split `tool_result` blocks, strip tool-name prefixes, floor `max_tokens` | `claude-system-hoist`, `claude-tool-result-canonicalize`, `max-tokens-floor` |
| Reasoning and thinking | Keep client thinking as `reasoning_content`, replay reasoning text, count reasoning as content | `claude-thinking-to-reasoning-content`, `responses-reasoning-text-*`, `peek-evidence-*` |
| Usage and logging | Fresh-token prompt accounting, compact console lines, topology counts parallel requests | `usage-fresh-prompt-*`, `log-*`, `topology-parallel-requests` |
| Client identity | Forward the caller's real User-Agent; declare a CLI client only for endpoints that require one | `ua-*`, `transport-cli-ua-*`, `compatible-test-connection-url` |
| WorkBuddy provider | Registration, OAuth device consent, polling, token refresh, quota, tool choice | `workbuddy-*` |
| Proxy pools and relays | Deploy metadata per host, remote teardown on delete, credential redaction, header filtering, tunnel errors | `proxy-pool-*`, `relay-*`, `tunnel-registration-status` |
| Model discovery | Kilo free models in the combo picker, de-duplication of suggested models | `combos-picker-kilo-free-*`, `provider-*-dedupe` |
| Platform and misc | Connect timeout, MCP spawn on Windows, background token-refresh guard | `connect-timeout-180s`, `mcp-spawn-*`, `bg-token-refresh-flag-guard` |

### Stream watchdog

- **First content** — meaningful text, thinking or tool output must arrive within 30 s. Heartbeats and empty deltas do not count. On timeout the router returns `504` and advances to the next combo model; accounts are not rotated.
- **Commit window** — nothing is forwarded until the stream has produced 16 KB of text, thinking or tool frames (`9R_STREAM_COMMIT_BYTES`) or a terminal frame. Inside the window the same 240 s budget applies: a stall returns `504` and a dropped connection fails the attempt, and because nothing has been sent the combo moves on to the next model without the client seeing an error.
- **Progress** — once output is committed, a 240 s semantic idle budget resets on meaningful output, so a long but progressing stream is not cut by its total duration.
- **Terminal drain** — OpenAI `finish_reason`, Claude `message_delta.stop_reason`, Responses terminal events and `[DONE]` open a fixed 5 s window for usage and transport close. A tool call alone is not completion.
- **No replay** — output already committed to the client is never replayed through combo fallback. A stream that stalls or drops after the commit window therefore still ends as an error for the client.
- **Client cancel** — a disconnected client (`499`) stops the combo immediately and is logged as `ABORTED`, not as an upstream error.
- **Idle diagnostics** — when the idle budget expires, one `STREAM_IDLE` line reports raw upstream chunks / bytes and converted output chunks / bytes for that request.
- **Encrypted reasoning** — a rejected encrypted-reasoning item permits at most one cleaned retry on the same account. Encrypted reasoning and dependent function-call IDs are removed while plain reasoning, tool-call data and the caller's original body are preserved. An unfixable or repeated rejection returns directly without locking or rotating accounts.
- **JSON requests** — the router asks the provider for SSE and assembles a non-stream answer itself, so nothing reaches the client before the whole response is read. When that read breaks (a reset connection, a stream that ends before completion, an upstream failure event) the request is retried once on the same account inside `9R_JSON_RETRY_BUDGET_MS`; a dropped connection then locks the key for 5 s instead of 30 s. A `response.incomplete` is a property of the request, not of the key: it is neither retried nor sent to the other accounts of the same model. The failure line carries the upstream's frame, byte and content counts.

First-event logs record kind, elapsed time and provider / model, never prompt or thinking text.

After a CLI apply or revert, call `updater.restart_router_stack_if_up()` to reload the build in a running router. It leaves Headroom alone and verifies that the router PID changed; the dashboard already does this.

### Environment variables

All optional. They are read by the patched router process.

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_FIRST_CONTENT_TIMEOUT_MS` | `30000` | First meaningful output deadline; a timeout returns `504` and advances the combo model, not accounts. `<=0` disables the gate. |
| `9R_STREAM_COMMIT_BYTES` | `16384` | Text, thinking and tool frames a stream must produce before anything is forwarded to the client. Below it, a stall or a dropped connection falls back to the next combo model. `<=0` forwards from the first content; off when the progress budget is off. |
| `9R_STREAM_PROGRESS_TIMEOUT_MS` | `240000` | Semantic idle budget, inside the commit window and again after commit; heartbeat and empty deltas do not reset it. `<=0` disables the budget and the commit window (output is forwarded from the first content), not the fixed 5 s terminal drain or the raw-chunk stall guard. |
| `9R_ATTEMPT_DEADLINE_MS` | `240000` | Maximum idle gap between upstream chunks; for a non-stream Responses conversion, the total read budget. `<=0` disables this cap, not the stall or progress watchdogs. |
| `9R_JSON_RETRY_BUDGET_MS` | `120000` | How long after its start a non-stream request may still be retried once on the same account after its upstream stream broke. Streaming requests keep their 30 s limit. `<=0` disables the retry. |
| `9R_ERRBODY_TIMEOUT_MS` | `8000` | Maximum time spent reading a non-2xx response body. |
| `9R_RESPONSE_HEADER_TIMEOUT_MS` | `120000` | Longest wait for the response headers of a streaming request. On expiry the request fails once and the combo moves on; the same URL is not retried. `<=0` disables it. |
| `FETCH_CONNECT_TIMEOUT_MS` | `180000` | Executor timer that covers connect and response headers (raised from 60 s by `connect-timeout-180s`). When it fires, the same URL is tried three more times before the request fails. |
| `9R_XINGCHI_TURN_WINDOW` | `80` | Model turns a Responses request to Xingchi may hold, counted across its whole history (the gateway accepts 104 and refuses 105, whatever the user turns). When there are more, the oldest turns and their tool results are not sent; the request's opening messages, its user messages and the newest turns stay. More than 80 user messages drops the oldest ones outside the opening and the newest turn. A request with at most 80 model turns is not touched. `<=1` disables the window. |
| `9R_XINGCHI_TURN_STEP` | `window/5` | How many turns the cut advances at a time. A fixed step keeps the prompt prefix identical across consecutive requests. Clamped to the window. |

## Build from source

```powershell
pip install -r requirements.txt
python build_app.py          # release build, ~18 MB (zstd-compressed)
python build_app.py --fast   # development build, ~97 MB (no zstd compression)
```

The build encrypts `patches.toml`, compiles everything with Nuitka into a single file and stages two artifacts in `dist/`:

| Artifact | Purpose |
|----------|---------|
| `dist/9router-patch-v<APP_VERSION>.exe` | Versioned executable to upload |
| `dist/version.json` | Manifest: `version`, `url`, `sha256`, `changelog` |

Upload both side by side to the hosting root (`https://phmyhu1710.dev/update/9router-patcher/`), not to a `files/` subdirectory. **Upload the `.exe` first, verify it returns HTTP 200, then upload the manifest.** Every released executable has the manifest URL compiled in, so a manifest that arrives before its executable makes older installations self-update into a 404.

Runtime properties of the executable:

- **Zero install for recipients** — double-click, and it boots the dashboard on `127.0.0.1:20129` and opens the default browser.
- **Source protection** — all 131 patches are AES-256-GCM encrypted into the binary at build time and decrypted in RAM only. Plaintext `patches.toml` is never unpacked to `%TEMP%`.
- **Headroom is optional** — boot waits at most 3 s for it and lets it finish starting in the background.

## Testing

```powershell
python -X utf8 -m pytest tests/ -q -s
```

Always pass `-s`: pytest's fd-capture on Windows clashes with subprocess handles, and without it more than 20 tests that spawn `node` or a subprocess fail with a spurious `WinError 6`. `-X utf8` avoids CP1252 decoding warnings.

Verified 2026-12-12: **619 passed, 4 skipped** in about 1.5 minutes (Python 3.14.3, Nuitka 4.4.3, installed 9router 0.5.123; `tests/test_e2e_binary.py` was left out with `--ignore` because the executable in `dist/` had been built from an older catalogue — collected, it adds one skip when port `20129` is in use). Skips are environment-dependent — for example measurements pinned to another 9router build, or a chunk that is absent from the installed build.

The suite covers stream / retry / cancel behaviour, migrations, the encrypted loader, ZIP export, the updater, the dashboard, the build pipeline and the client-identity patches. `tests/test_e2e_binary.py` boots `dist/9router-patch.exe`; it is skipped when port `20129` is already in use.

> [!WARNING]
> Booting the executable runs the boot doctor, which applies pending patches to the local installation and restarts the router. Run the e2e test only when that is acceptable.

## Project structure

```text
app.py             desktop launcher: boot doctor, console, tray, uvicorn
app_paths.py       path resolution (repo in dev, %APPDATA% when frozen)
autostart.py       start with Windows (Startup folder + hidden VBS)
boot_doctor.py     5-step startup check: self-update, Node, 9router, patches, stack
build_app.py       release build: encrypt catalogue, compile with Nuitka, stage artifacts
config.py          update host, target 9router version, intervals
console_ui.py      console rendering (spinner, progress, status line)
engine.py          patch engine: scan / apply / revert, backups, node --check, migrations
main.py            FastAPI dashboard (127.0.0.1:20129)
patches.toml       131 patches / 105 groups (single source of truth)
self_update.py     self-update from version.json
tray.py            system tray icon and menu
updater.py         update pipeline + stack lifecycle (ports 20128 / 8787)
version.py         application version and release changelog
assets/            app icon and encrypted catalogue (patches.enc is generated and git-ignored)
templates/         dashboard pages (Jinja2)
tests/             pytest suite
tools/             make_patches_blob.py (encrypter), export_patches.py (Node panel ZIP),
                   apply_reanchor.py (apply re-anchored find/replace pairs)
```

Backups live **outside** the repository (default `<repo-parent>/9router-backups/`). They are byte-exact snapshots used for rollback, never executed, and are kept out of the tree so that repo-wide security scanners do not flag them.

## What's new

### 2.2.26.19

- **A JSON request whose upstream stream breaks is retried on the same account instead of locking the key for 30 s** — at 19:07:48 on 12 December the side call Claude Code issues after a turn (2 messages, `stream:false`) went to Xingchi, the upstream held the socket for 89 s and reset it. The router asks for SSE and assembles such an answer itself, so nothing had reached the client; still the converter replied one generic `502 Failed to convert streaming response to JSON`, the retry knew only errors that start with `upstream` and arrive within 30 s, the key was locked for 30 s and the combo moved to another model. The router logs of 5–12 December hold 20 such conversions on 5 connections: 11 × `response.incomplete`, 4 × `Upstream request failed`, two × `Upstream service temporarily unavailable`, `Upstream response stream was interrupted`, a capacity message and one reset. The reader now tags what broke and the converter returns a status, a code and the reason. A reset or a stream that ends early is retried once on the same account inside `9R_JSON_RETRY_BUDGET_MS` (120 s, because a JSON request can take a minute to fail) and locks the key for 5 s when it fails again. `response.incomplete` — reasoning that used up the output budget — is handed back to the combo before any key state is written, so the next model answers instead of the other accounts of the same one; on 10 December four accounts of one provider failed that way in a row, 22–53 s each. Streaming requests are unchanged. The failure line now reports how many frames, bytes and content events the upstream had sent before the break, which the non-stream path never recorded. A build patched by 2.2.26.18 is rewritten in place — three payloads in two files, then two new patches — and ends byte-identical to a fresh apply.

### 2.2.26.18

- **Xingchi: the turn window now covers the whole request** — 2.2.26.17 capped each user turn on its own, and the refusal came back at 18:02 the same day: a Claude Code session that a stop hook keeps running holds one or two user turns, so there was nothing to cut and the request went out unchanged. Measured through the router with synthetic bodies at 18:15: the gateway counts every model turn in the request body, whatever the user turns — 104 turns split 52 + 52 are accepted, 105 are refused (35 + 35 + 35, and 58 + 57). `turn-window-xingchi` now caps the whole history of a Responses request at its 80 newest model turns (`9R_XINGCHI_TURN_WINDOW`): the oldest turns and their tool results are not sent; the opening messages, the user messages and every other item stay, and more than 80 user messages drops the oldest ones outside the opening and the newest turn. A request with at most 80 model turns is not touched. A build patched by 2.2.26.17 is rewritten in place by a new `engine._MIGRATIONS` entry: two files change, byte-identical to a fresh apply. The shapes the window produces were sent to the real gateway through the router and accepted (76 turns with 59 user messages; 80 turns over two user turns).

### 2.2.26.17

- **Long agent turns keep working on Xingchi** — superseded the same day by 2.2.26.18, which found that the gateway counts turns across the whole request and not per user turn. As released, it worked like this: `api.xingchiapi.com` refuses a request with `400 session_turn_limit_exceeded` ("This conversation has reached 100 model turns. Run /compact … or /new") once a user turn holds more than about 105 model replies. On 10–12 December 37 first attempts went that way: the key was locked for 5 s, the next key of the same provider failed alike, and only then did the combo move on. The gateway counts turns inside the request body itself, so prompt-cache keys and session headers make no difference; the remedy is a shorter turn. For the three Xingchi origins each user turn of a Responses request now carries at most its 80 newest model turns (`9R_XINGCHI_TURN_WINDOW`), and the cut advances 16 turns at a time so the prompt prefix stays stable. Other user turns are not touched, so conversations made of many short turns are sent exactly as before. The client's history is never modified, chat-completions requests to Xingchi are not covered, and the model no longer sees the older turns of a very long tool loop.

### 2.2.26.16

- **A stream that stalls or drops early now falls back instead of failing the session** — the router logs since 5 December hold 45 `no content progress for 240000ms` kills and 13 `terminated` drops. In the incidents measured on 12 December the provider had stopped generating after a short burst of thinking while its relay kept the connection open with keep-alives, so the watchdog's cut was right: a retry of the same turn answered in 20–26 s. The error still reached the client because those first tokens had already been forwarded — once anything has been sent, the combo cannot switch models. The watchdog now holds all output until the stream has produced 16 KB of text, thinking or tool frames (`9R_STREAM_COMMIT_BYTES`) or a terminal frame. A stall or a dropped connection inside that window has sent nothing, so the attempt fails like any other and the combo moves on to the next model. All four incidents with counters had forwarded less than 12 KB. Two limits remain: a stream that stalls after the window still ends as an error, and the client sees its first output only once the window is filled (typically a few seconds). `service-error-fast-recover` needed no change — all 853 upstream errors in the logs were already followed by a fallback.
- **Streaming requests stop waiting for a silent upstream** — the executor's 180 s timer covers connect and response headers, and when it fires the same URL is tried three more times before the combo sees a failure. A streaming request now waits at most 120 s for response headers (`9R_RESPONSE_HEADER_TIMEOUT_MS`) and fails once. 120 s rather than 60 s: 53 of 3544 healthy streams got their first token after 60 s (the latest at 257 s), so a 60 s cap would have cut about 1.5% of good requests.

### 2.2.26.15

- **PatchBay stays under 100 messages** — with the tool cap in place, the same agent request got `400 too_many_messages` ("A request may contain at most 100 messages") at 102 messages. For that origin the router now keeps the leading system prompts plus the newest messages, 100 in total, and opens the window on a user turn so no tool result is orphaned and no `assistant(tool_calls)` → `tool` pair is split. Older turns are no longer sent to this provider. The original request body is never modified, and nothing is trimmed when there is no valid place to cut (the provider rejects it and the combo moves on as before). Installs patched with the tools-only revision are migrated on the next apply.
- **The dashboard can stop a router started by the 9router CLI** — `9router` run in a terminal (or its tray) leaves `cli.js` running as a supervisor that respawns the server one second after it dies, so "Tắt" only made it blink. The stop now takes the supervisor down with its whole tree, provided its command line runs `cli.js` inside the install directory.
- **Start works when a path contains a space** — the default launch command quotes both `node` and `custom-server.js`, and a saved command line is tokenized with `CommandLineToArgvW`. On a profile such as `C:\Users\DEll 7630` the launch died with `MODULE_NOT_FOUND` and every saved command was mistaken for a stale install.
- **Node and npm are resolved on `PATH` only** — `shutil.which` searches the working directory first on Windows, which for a double-clicked executable is its own folder. A `node.exe` or `npm.cmd` sitting next to the executable no longer redirects `npm root -g` to a different Node installation.
- **Quicker diagnosis** — when a launch does not come up, the dashboard prints the install directory it used and the error lines from the router log; the boot log names the Node binary and the full install path.

### 2.2.26.14

- **PatchBay** — `patchbay.cv` accepts at most 32 tools and at most 100 messages per request. When the destination is exactly that origin, the router now sends only the first 32 tools (in client order) instead of failing on `400 invalid_tools`. Tools after the 32nd are not available on that provider; messages were not trimmed in this release (see 2.2.26.15).
- **Request-shape errors no longer lock a key** — `400 invalid_tools` and `400 too_many_messages` return at once so the combo moves to the next model, like `413` already did. Before, the key was locked for 5 s and the combo logged "all accounts locked" for an error that every key would return alike.
- **Smaller executable** — a machine that has `email-validator` installed pulled `numpy`, `trio`, `pytest` and `requests` into the build (31 MB instead of 18 MB). The module is now excluded; FastAPI only imports it for `EmailStr`, which this app never uses.

### 2.2.26.13

- **Xingchi** — the `claude-cli` User-Agent now matches all three Xingchi origins (`api.xingchiapi.com`, `xingchiapi.com`, `www.xingchiapi.com`) in addition to AgentRouter. A base URL on the site domain no longer returns `403 client_not_allowed` on a fully patched installation.
- **WorkBuddy** — requests to `www.workbuddy.ai` carry WorkBuddy's own client identity (`User-Agent`, `X-IDE-*`, `X-Product`) on every route: chat, usage, token refresh and OAuth.
- **Stream idle diagnostics** — an idle timeout logs one `STREAM_IDLE` line with wire and output counters for the request.
- **Engine** — migration entries rewrite builds that already carry the previous Xingchi and WorkBuddy payload, so applying this version never leaves a duplicated statement behind.

Older releases are in the [commit history](https://github.com/SmallFCraft/9router-patcher/commits/main/); each release is a commit whose subject ends with `bump X.Y.Z.W`.

## Notes & disclaimer

This tool patches a locally installed copy of a third-party npm package for personal use. Provider behaviour (quota, content moderation, client restrictions) is outside its control — patches only make the router react correctly (fail fast, fall back, lock briefly). Use at your own discretion and in accordance with your providers' terms.
