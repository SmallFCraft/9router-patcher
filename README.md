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
- **`patches.toml`** — the single source of truth for all 142 patches, each measured byte-exact against one specific build of `9router`.

## Features

- **Dashboard** — providers, keys and combos at a glance, live usage, per-group patch state, logs, and a guided update job.
- **Patch engine** — 142 byte-exact patches in 119 groups. Groups apply and revert atomically, and payload revisions left by earlier manager releases on the same 9router build are migrated in place.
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
- **9router `0.6.5`** — the target build pinned in [`config.py`](config.py) (`TARGET_9ROUTER_VERSION`) and [`patches.toml`](patches.toml) (`target_version`); catalogue: 142 patches in 119 groups.
- **Python 3.11+** (developed on 3.14) — only when running from source or building. Dependencies are listed in [`requirements.txt`](requirements.txt).

## Quick start

> [!IMPORTANT]
> Install `9router@0.6.5` specifically. Plain `npm install -g 9router` resolves to `@latest`, and a newer build may no longer match the patch anchors. In that case the engine reports `dead-anchor` and refuses to write. A machine still on `0.5.123` has to be upgraded first: the anchors of this release do not match that build.

### Standalone executable (no Python needed)

1. Download the executable named in [`version.json`](https://phmyhu1710.dev/update/9router-patcher/version.json) — `9router-patch-v<version>.exe`; the manifest also carries its SHA-256.
2. Double-click it. The boot doctor checks Node.js and npm, offers to install `9router@0.6.5` if it is missing, applies the patches and starts the router stack.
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
npm install -g 9router@0.6.5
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

142 patches in 119 groups, each measured against 9router 0.6.5. The table lists the families; every patch has its own `summary` and `why` in [`patches.toml`](patches.toml).

| Family | What it covers | Examples |
|--------|----------------|----------|
| Streaming reliability | Close SSE after terminal events, hold output until the stream has proven itself, retry an empty pre-content stream once, propagate client cancel, bound the Responses reader | `sse-close-translate`, `empty-stream-fallback`, `precontent-retry-once`, `stream-controller-bind-client`, `responses-read-reader` |
| JSON requests | A non-stream request whose upstream stream breaks is retried once on the same account; a dropped connection locks the key for 5 s; `response.incomplete` goes back to the combo without locking a key or rotating accounts | `responses-read-classify`, `disconnect-fast-recover`, `responses-incomplete-no-rotate` |
| Response header budget | A streaming request waits at most 120 s for response headers and then fails once, without retrying the same URL | `response-header-timeout`, `response-header-timeout-no-retry` |
| Failover and error classification | Transient upstream errors fall back with a 5 s lock instead of aborting; `413` never locks a key | `service-error-*`, `4xx-rotate-instead-of-abort`, `payload-too-large-no-lock` |
| Provider request limits | Keep a request inside a provider's hard limits: PatchBay receives at most the first 32 tools and at most 100 messages (system prompts plus the newest ones); Xingchi receives at most the 80 newest model turns of the whole request, whatever its user turns, and `pattern` keywords are dropped from tool parameter schemas on `/responses` (also on KeyRuo, overridable with env) — only where a schema is expected, `default` / `examples` / `const` / `enum` / `dependentRequired` hold data and stay whole; a request the provider cannot accept never locks the key | `tools-cap-patchbay`, `turn-window-xingchi`, `responses-tool-schema-strip`, `payload-too-large-no-lock` |
| Model guard | A provider that answers with another model than the one called is stopped: the served model id is read from the first frames, a mismatch fails the attempt without locking or rotating accounts, and the combo moves on | `model-guard`, `model-guard-stop`, `model-guard-combo` |
| Request and tool shaping | Hoist `role:"system"` to top-level `system`, merge split `tool_result` blocks, strip tool-name prefixes, floor `max_tokens` | `claude-system-hoist`, `claude-tool-result-canonicalize`, `max-tokens-floor` |
| Reasoning and thinking | Keep client thinking as `reasoning_content`, replay reasoning text, count reasoning as content | `claude-thinking-to-reasoning-content`, `responses-reasoning-text-*`, `peek-evidence-*` |
| Usage and logging | Fresh-token prompt accounting, compact console lines, topology counts parallel requests | `usage-fresh-prompt-*`, `log-*`, `topology-parallel-requests` |
| Client identity | Forward the caller's real User-Agent; declare a CLI client only for endpoints that require one | `ua-*`, `transport-cli-ua-*`, `compatible-test-connection-url` |
| WorkBuddy provider | Registration, OAuth device consent, polling, token refresh, quota, tool choice | `workbuddy-*` |
| Proxy pools and relays | Deploy metadata per host, remote teardown on delete, credential redaction, header filtering, tunnel errors | `proxy-pool-*`, `relay-*`, `tunnel-registration-status` |
| Model discovery | De-duplication of suggested models | `provider-*-dedupe` |
| Platform and misc | Connect timeout, MCP spawn on Windows, background token-refresh guard | `connect-timeout-180s`, `mcp-spawn-*`, `bg-token-refresh-flag-guard` |

### Stream watchdog

- **First content** — meaningful text, thinking or tool output must arrive within 30 s. Heartbeats and empty deltas do not count. On timeout the router returns `504` and advances to the next combo model; accounts are not rotated.
- **Commit window** — nothing is forwarded until the stream has produced 16 KB of text, thinking or tool frames (`9R_STREAM_COMMIT_BYTES`) or a terminal frame. Inside the window the same 240 s budget applies: a stall returns `504` and a dropped connection fails the attempt, and because nothing has been sent the combo moves on to the next model without the client seeing an error.
- **Progress** — once output is committed, a 240 s semantic idle budget resets on meaningful output, so a long but progressing stream is not cut by its total duration. When it expires, the error is `stream idle timeout: no content progress for …` (name `ModelStreamIdleTimeoutError`) so clients such as ZCode classify it as a retryable provider timeout, and the stalled model is locked on its connection for `9R_STALL_COOLDOWN_MS` so the retry falls through to the next combo model.
- **Locks before commit** — the exits inside the commit window take the same lock: no first content in time, a stream that goes quiet after its first frame, and the model guard's wait for a frame that names the model. All return `504 9R_FIRST_CONTENT_TIMEOUT`, which the combo answers by moving to the next model, and lock the stalled model on its connection for `9R_STALL_COOLDOWN_MS`, so a later request of the same session does not land on the same stuck upstream straight away.
- **Terminal drain** — OpenAI `finish_reason`, Claude `message_delta.stop_reason`, Responses terminal events and `[DONE]` open a fixed 5 s window for usage and transport close. A tool call alone is not completion.
- **No replay** — output already committed to the client is never replayed through combo fallback. A stream that stalls or drops after the commit window therefore still ends as an error for the client.
- **Client cancel** — a disconnected client (`499`) stops the combo immediately and is logged as `ABORTED`, not as an upstream error.
- **Idle diagnostics** — when the idle budget expires, one `STREAM_IDLE` line reports raw upstream chunks / bytes and converted output chunks / bytes for that request.
- **Encrypted reasoning** — a rejected encrypted-reasoning item permits at most one cleaned retry on the same account. Encrypted reasoning and dependent function-call IDs are removed while plain reasoning, tool-call data and the caller's original body are preserved. An unfixable or repeated rejection returns directly without locking or rotating accounts.
- **JSON requests** — the router asks the provider for SSE and assembles a non-stream answer itself, so nothing reaches the client before the whole response is read. When that read breaks (a reset connection, a stream that ends before completion, an upstream failure event) the request is retried once on the same account inside `9R_JSON_RETRY_BUDGET_MS`; a dropped connection then locks the key for 5 s instead of 30 s. A `response.incomplete` is a property of the request, not of the key: it is neither retried nor sent to the other accounts of the same model. The failure line carries the upstream's frame, byte and content counts.

First-event logs record kind, elapsed time and provider / model, never prompt or thinking text.

After a CLI apply or revert, call `updater.restart_router_stack_if_up()` to reload the build in a running router. It leaves Headroom alone and verifies that the router PID changed; the dashboard already does this.

### Model guard

Some relays answer a request for one model with a different one (a cut-down or cheaper model served under the requested id). `model-guard` (orders 152–154) compares the model the provider actually served with the model that was called, per request and per provider type. It reads the served id from the response headers (`x-model`, `x-model-id`, `openai-model`, `x-upstream-model`, `x-served-model`) and from the body (`model`, `modelVersion`, `model_version`, `message.model`, `response.model`, `response.modelVersion`, `response.model_version`, Gemini `candidates[0].modelVersion`). SSE, NDJSON-like and `text/plain` streams are framed per event, with LF, CRLF and CR line ends; a non-stream JSON body is read whole.

- **Allowed ids** — the requested model plus its aliases. Ids compare case-insensitively, and by default a date suffix (`-2026-12-15`), a `:free` suffix and a vendor prefix (`openai/gpt-…` = `gpt-…`) do not count as differences; `normalize` switches each of the three off, `false` switches all off. A pattern without `*` must be the whole id (`luna` does not match `gpt-6-luna`); `*` stands for any text and is anchored at both ends (`*luna*`, `gpt-6.3-astra-*`).
- **Blocked ids** — patterns in `blocked` are refused even when an alias would allow them, and even when they are the requested model itself (deny wins).
- **Modes** — `off` disables the guard; `monitor` only logs; `balanced` (default) rejects when a served id is seen and is not allowed, and lets a stream through when no id shows up; `strict` also rejects when the window ends without a model id.
- **Window** — a stream is held back until a frame names the model, a content delta arrives, an upstream error frame arrives, or 12 frames / 32 KiB have passed, whichever comes first. Comment, keepalive and event-only frames decide nothing but count toward the window. A stream that starts with content and no id therefore passes in `balanced` and fails in `strict`; later frames are still checked.
- **Mismatch found before any content** — `balanced` and `strict` retry the same request once after 1 s (when `retry` is on and the request is repeatable: no `background`, `conversation`, `previous_response_id` or built-in tool), then return `502 {"error":{"code":"MODEL_MISMATCH"}}`. The failure is about the model, not the account: the request is not retried again on the same account, no key is locked and no account is rotated. In a combo, the session's sticky model is cleared and the remaining candidates are narrowed to the same model on another provider; with none left the request fails.
- **Mismatch found later** — once output is on its way the upstream is cancelled and the client receives an in-band error (`event: error` with `code: MODEL_MISMATCH`; a JSON error line for NDJSON). Inside the commit window this becomes a `502` with the same no-lock handling.
- **Unverified** — `strict` returns `502 MODEL_UNVERIFIED` (no retry) when no model id shows up in time: no id at all, the window exhausted, a frame over 1 MiB, `[DONE]` only, a body over 64 MiB. `balanced` logs `MODEL_UNVERIFIED` and passes the stream.
- **Deadlines** — while the guard holds a stream back, `9R_GUARD_PEEK_TIMEOUT_MS` bounds the wait and `9R_GUARD_BODY_TIMEOUT_MS` bounds a non-stream body read. Both end as `504 9R_FIRST_CONTENT_TIMEOUT`, the same shape as the first-content watchdog: the combo moves on, no account is locked, and the stalled model is locked on its connection for `9R_STALL_COOLDOWN_MS` like the watchdog does. The peek deadline also catches the response-header timeout that fires while the guard is waiting, which used to surface as a plain `502` that locked the key.
- **Upstream errors** — a non-2xx response or an error frame is passed through untouched; the guard never rewrites an error.

The configuration lives in `%APPDATA%\9router-patch\model-guard.json` and is edited on the dashboard. It is read on every request, so a change applies to the next request without a restart. A missing file means defaults; a file that cannot be parsed falls back to defaults and logs one `[MODEL-GUARD] config …` note per minute. The dashboard writes the file atomically (temp file, then replace) under a lock, so two tabs saving at once cannot leave a half-written file.

```json
{
  "mode": "balanced",
  "retry": true,
  "normalize": {"date": true, "free": true, "prefix": true},
  "blocked": ["*luna*", "qwen3*"],
  "aliases": [],
  "rules": {"openai-compatible-responses-1b2c3d4e-5f60-4718-9a0b-c1d2e3f4a5b6/gpt-6.3-astra": {"aliases": ["gpt-6.3-astra-2026-12-15"], "mode": "monitor"}}
}
```

`rules` overrides `mode`, `aliases` and `blocked` for one model of one provider, or for a whole provider. The key's first part is the provider id exactly as the router names it — the last part of the provider's dashboard URL (`openai-compatible-responses-ae533293-…`, `xingchi`, …), connection accounts excluded — so a rule covers every connection of that provider. The bare kind (`openai-compatible-responses` without the id suffix) matches nothing. A request for the model `auto` is checked in `monitor`.

Log lines are `[MODEL-GUARD] <provider id> <requested model> MODEL_MISMATCH <served model>`, `… MODEL_UNVERIFIED <reason>` and `… config <problem>`; ids are cut to safe characters and a value starting with `sk-` is masked.

### Environment variables

All optional. They are read by the patched router process, on every request. To change one, set it for your Windows user (`setx 9R_UA_RESPONSES_ALL 0`), exit the patcher from the tray and start it again, then restart the router from the dashboard: the stack inherits the environment of the patcher that started it, and a running process keeps the environment it was started with. No build is needed.

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_FIRST_CONTENT_TIMEOUT_MS` | `30000` | First meaningful output deadline; a timeout returns `504` and advances the combo model, not accounts. `<=0` disables the gate. |
| `9R_STREAM_COMMIT_BYTES` | `16384` | Text, thinking and tool frames a stream must produce before anything is forwarded to the client. Below it, a stall or a dropped connection falls back to the next combo model. `<=0` forwards from the first content; off when the progress budget is off. |
| `9R_STREAM_PROGRESS_TIMEOUT_MS` | `240000` | Semantic idle budget, inside the commit window and again after commit; heartbeat and empty deltas do not reset it. `<=0` disables the budget and the commit window (output is forwarded from the first content), not the fixed 5 s terminal drain or the raw-chunk stall guard. |
| `9R_STALL_COOLDOWN_MS` | `120000` | After the progress watchdog cuts a committed stream, and after either exit inside the commit window (no first content in time, or a stall after the first frame), lock that model on its provider connection for this long so the client's retry falls through to the next combo model. A blank value (spaces only) keeps the default. With no other model or account to fall through to, the retry cannot use that upstream until the lock expires. `0` disables the lock. |
| `9R_ATTEMPT_DEADLINE_MS` | `240000` | Maximum idle gap between upstream chunks; for a non-stream Responses conversion, the total read budget. `<=0` disables this cap, not the stall or progress watchdogs. |
| `9R_JSON_RETRY_BUDGET_MS` | `120000` | How long after its start a non-stream request may still be retried once on the same account after its upstream stream broke. Streaming requests keep their 30 s limit. `<=0` disables the retry. |
| `9R_ERRBODY_TIMEOUT_MS` | `8000` | Maximum time spent reading a non-2xx response body. |
| `9R_RESPONSE_HEADER_TIMEOUT_MS` | `120000` | Longest wait for the response headers of a streaming request. On expiry the request fails once and the combo moves on; the same URL is not retried. `<=0` disables it. |
| `FETCH_CONNECT_TIMEOUT_MS` | `180000` | Executor timer that covers connect and response headers (raised from 60 s by `connect-timeout-180s`). When it fires, the same URL is tried three more times before the request fails. |
| `9R_XINGCHI_TURN_WINDOW` | `80` | Model turns a Responses request to Xingchi or KeyRuo may hold, counted across its whole history (Xingchi accepts 104 and refuses 105, KeyRuo 99 and 100, whatever the user turns). When there are more, the oldest turns and their tool results are not sent; the request's opening messages, its user messages and the newest turns stay. More than 80 user messages drops the oldest ones outside the opening and the newest turn. A request with at most 80 model turns is not touched. `<=1` disables the window. |
| `9R_XINGCHI_TURN_STEP` | `window/5` | How many turns the cut advances at a time. A fixed step keeps the prompt prefix identical across consecutive requests. Clamped to the window. |
| `9R_TURN_WINDOW_ORIGINS` | four origins | Comma-separated origins to add to the turn window (`https://new.example`); `-https://api.keyruo.com` drops one. The defaults are the three Xingchi origins and KeyRuo. An origin is matched as an origin, so case, a trailing slash, a path or the default port do not matter; junk is ignored. |
| `9R_TURN_WINDOW_BY_ORIGIN` | — | JSON `{origin: size}`: the window of one origin, over `9R_XINGCHI_TURN_WINDOW`. `1` or less switches the window off for that origin; a value that is not a number is ignored. |
| `9R_TOOL_SCHEMA_STRIP` | `pattern` | Comma-separated JSON Schema keywords removed from `tools`/`functions` parameter schemas sent by `openai-compatible` connections to `/responses` of the listed origins. `off`, `none`, `false`, `0`, `no` or an empty value disables the patch at runtime. |
| `9R_TOOL_SCHEMA_ORIGINS` | four origins | Comma-separated origins to add to (or drop with `-`) the schema-strip origin list; the defaults are the three Xingchi origins and KeyRuo. Matched as origins (case, default port, path do not matter); junk is ignored. |
| `9R_UA_CODEX` | `codex_cli_rs/0.177.4 …` | User-Agent sent on `/responses` paths of `openai-compatible` connections. Blank keeps the default. |
| `9R_UA_CLI` | `claude-cli/2.1.288 …` | User-Agent sent on every other route of the listed origins, and on every route of `anthropic-compatible` connections. Blank keeps the default. |
| `9R_UA_ORIGINS` | five origins | Comma-separated origins to add to the list; `-https://agentrouter.org` drops one. The defaults are AgentRouter, the three Xingchi origins and KeyRuo. |
| `9R_UA_SKIP` | — | Origins that are never touched, on any route. |
| `9R_UA_MAP` | — | JSON `{origin: "UA"}` or `{origin: {"responses": "UA", "other": "UA"}}`: an identity of its own for one origin. |
| `9R_UA_RESPONSES_ALL` | on | `0` keeps the Codex identity on `/responses` to the listed origins only. |
| `9R_UA_OFF` | — | Any value other than `0`, `false`, `no`, `off` switches every User-Agent patch off. |
| `9R_WB_APP_VERSION` | `5.12.5` | WorkBuddy desktop version stamped in chat (`WorkBuddy/<v> workbuddy-ai/<v> CLI/<cli>`, `X-IDE-Version`, `X-Client-Version`) and Electron billing/refresh User-Agent. |
| `9R_WB_CLI_VERSION` | `2.181.0` | WorkBuddy bundled CLI version stamped in chat User-Agent (`CLI/<cli>`). |
| `9R_WB_UA` | — | Full User-Agent override for WorkBuddy `/v2/chat/completions` requests (fill-only: caller-supplied `User-Agent` still wins). |
| `9R_WB_ELECTRON_UA` | Electron 37.10.3 UA | Full Electron User-Agent override for WorkBuddy quota (`/v2/billing/meter/get-user-resource`) and token refresh requests. |
| `9R_WB_AGENT_RUNTIME` | — | Optional default `X-Agent-Runtime` (e.g. `local-agent`) for WorkBuddy chat when the caller does not send one. |
| `9R_WB_DESKTOP_COMPAT` | off | `1` enables `x-stainless-*` (Node SDK 7.2.0, without timeout), `baggage` (`codebuddy.session_id`/`conversation_request_id`), and `X-Agent-Runtime: local-agent` on WorkBuddy chat (fill-only). |
| `9R_WB_SDK_VERSION` | `7.2.0` | `x-stainless-package-version` value when `9R_WB_DESKTOP_COMPAT=1`. |
| `9R_BLOCK_ZCODE_QUERY_SOURCES` | `project_memory_extract` | Comma-separated `x-zcode-query-source` values to reject with `400` before any provider call. Blocks ZCode background `project_memory_extract` retry loops; `off`, `false`, `no`, or empty disables the guard. |
| `9R_GUARD_PEEK_TIMEOUT_MS` | `9R_FIRST_CONTENT_TIMEOUT_MS`, else `30000` | Longest the model guard holds a stream back while it looks for the served model id. On expiry the request fails as `504 9R_FIRST_CONTENT_TIMEOUT`: the combo moves on, no account is locked, the stalled model is locked for `9R_STALL_COOLDOWN_MS`. `0` disables the deadline. See [Model guard](#model-guard). |
| `9R_GUARD_BODY_TIMEOUT_MS` | `9R_ATTEMPT_DEADLINE_MS`, else `240000` | Same deadline for the non-stream body the model guard reads. `0` disables it. |

Precedence of the `9R_UA_*` variables: `9R_UA_OFF`, then `9R_UA_SKIP`, then `9R_UA_MAP`, then the defaults. Keys and list entries are matched as origins; a broken value (invalid JSON, a blank, an unparsable origin) is ignored; the helper never throws, so a bad setting leaves the request as the router built it.

## Build from source

```powershell
pip install -r requirements.txt
python build_app.py          # release build, ~24 MB (zstd level 3 via --low-memory)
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
- **Source protection** — all 142 patches are AES-256-GCM encrypted into the binary at build time and decrypted in RAM only. Plaintext `patches.toml` is never unpacked to `%TEMP%`.
- **Headroom is optional** — boot waits at most 3 s for it and lets it finish starting in the background.

## Testing

9router 0.6.5 scratch (2026-12-26, Patch Manager 2.2.28.6 catalogue): **664 passed, 6 skipped, 1 deselected** with a scratch plugin, excluding `tests/test_e2e_binary.py`, measured twice — on a fresh apply of the pristine package and on a copy of the installed build migrated in place; the two end byte-identical in `server/`. `tests/test_launch_source.py` separately without the plugin: **15 passed**. A copy of the migrated build then booted on its own loopback port against a scripted fake upstream: **26/26 checks** (healthy stream with the schema strip on the wire, early and late mismatches, peek timeout with the model lock, `off` / `monitor` / `strict`, deny list, alias glob, retry knob, unreadable config, and the installed payloads for "before").

9router 0.6.5 scratch (2026-12-24, Patch Manager 2.2.28.5): **642 passed, 6 skipped, 1 deselected** with `n9r_scratch`, excluding `tests/test_e2e_binary.py`; `tests/test_launch_source.py` separately without the plugin: **15 passed**.

9router 0.6.3 scratch (2026-12-16, Patch Manager 2.2.28): **634 passed, 4 skipped, 1 deselected** with `n9r_scratch`, excluding `tests/test_e2e_binary.py`. The plugin replaces `engine.install_dir`, so the executable lookup test fails under it. Run `tests/test_launch_source.py` separately without the plugin: **15 passed**, including that test.

Use a scratch installation and scratch backup directory. With the scratch plugin configured:

```powershell
python -X utf8 -m pytest tests/ -q -s --ignore=tests/test_e2e_binary.py -p n9r_scratch -k "not test_node_and_npm_lookups_all_go_through_which_on_path"
python -X utf8 -m pytest tests/test_launch_source.py -q -s
```

Always pass `-s`: pytest's fd-capture on Windows clashes with subprocess handles, and without it more than 20 tests that spawn `node` or a subprocess fail with a spurious `WinError 6`. `-X utf8` avoids CP1252 decoding warnings.

Historical verified baseline (2026-12-13, 9router 0.6.1; not a verification of the current 0.6.3 target): **628 passed, 4 skipped** in under two minutes (Python 3.14.3, `tests/test_e2e_binary.py` left out with `--ignore` — collected, it adds one skip when port `20129` is in use), measured on a scratch copy of 0.6.1 freshly patched with the then-current catalogue under the scratch plugin, plus the plugin's one known artifact, `test_node_and_npm_lookups_all_go_through_which_on_path`, which passes on a real install. The broader 630 passed / 4 skipped figure was inferred for an install carrying that catalogue, not independently measured. A copy of the installed build, rewritten by its migration entries, ended byte-identical to that scratch copy. Skips and failures depend on the installed build and whether its earlier payloads have been migrated; do not treat the 0.6.1 baseline as a current result.

The suite covers stream / retry / cancel behaviour, payload migrations, the encrypted loader, ZIP export, the updater, the dashboard, the build pipeline and the client-identity patches. `tests/test_e2e_binary.py` boots `dist/9router-patch.exe`; it is skipped when port `20129` is already in use.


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
patches.toml       142 patches / 119 groups (single source of truth)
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

### Unreleased

- A `403 client_not_allowed` goes back to the combo without locking or trying another key. OpenAI-compatible connections without a refresh token skip refresh on 403. This does not change provider access policies or client headers.
- If a Responses stream exhausts `max_output_tokens` before commit with no text or tool call, the combo can try its next model. Partial answers keep their usage when supplied and end with `length` (Chat Completions) or `max_tokens` (Messages), not an error printed as assistant text. Already committed streams are not replayed.
- **Xingchi 400 `upstream_error` on large harness tool catalogues** — live probes (2026-12-25) showed Xingchi accepting 8/32/64/96/120-tool bodies and rejecting the 408-tool body (705 KB), regardless of size or reasoning fields. Isolating tools and swapping names/parameter schemas identified `pattern` in JSON Schema: `mcp__rea__capture_web_screenshot` (and 8 of the other 9 REA CDP tools) triggered `400 {"error":{"message":"Upstream request failed","type":"upstream_error"}}` in randomised interleaved blocks (6/6), while removing `pattern` from its `cdp_endpoint` made the same tool pass. Xingchi balances over upstream pools with differing schema tolerance (the same body flips 200/400, with sporadic 503 `billing_service_error`).
- **`responses-tool-schema-strip`** (order 151, standalone) strips configured JSON Schema keywords (default `pattern`) from `tools`/`functions` parameters on `/responses` for `openai-compatible-*` connections whose origin is in the list (default: the three Xingchi origins and KeyRuo). Other keywords, parameter names and tool order are preserved, untouched bodies keep their identity, and the original body is never mutated. Controlled per request by `9R_TOOL_SCHEMA_STRIP` and `9R_TOOL_SCHEMA_ORIGINS` (see the environment table). Tests in `tests/test_tool_schema_strip.py`.
- **`responses-effort-normalize`** (order 155) — on `openai-compatible` connections with `apiType: responses`, a flat `reasoning_effort` in the request becomes `reasoning.effort` (`max` → `xhigh`) after the request is translated and before the executor; an existing `reasoning` object keeps its other fields and the client's body is not mutated. Chat `apiType` connections and Codex providers are left alone. CFA answered `400 Unsupported parameter: reasoning_effort` and the account was locked for a while. Tests in `tests/test_responses_effort.py`.
- **Post-commit stall lock (2026-12-25)** — when the progress watchdog cuts a committed stream, `empty-stream-fallback` (#16) raises `ModelStreamIdleTimeoutError` (`stream idle timeout: no content progress for …`, code `9R_STREAM_PROGRESS_TIMEOUT`) so clients such as ZCode classify it as a retryable provider timeout, and locks the stalled model on its connection for `9R_STALL_COOLDOWN_MS` (default 120 s, `0` disables) so the retry falls through to the next combo model instead of the same stalled upstream. With no other model or account to fall through to (a single connection, no combo), the retry cannot use that upstream until the lock expires.
- **Review fixes (2026-12-26)** — `responses-tool-schema-strip` no longer walks into `default` / `examples` / `const` / `enum` (literal data, not schemas: an object member named `pattern` there used to be dropped). A blank `9R_STALL_COOLDOWN_MS` falls back to the default like the other knobs instead of reading as `0`. `engine._MIGRATIONS` rewrites the 2026-12-25 revisions of `#16` and `responses-tool-schema-strip` in place.
- **Model guard (2026-12-26)** — `model-guard` (order 152), `model-guard-stop` (153) and `model-guard-combo` (154): the served model id is compared with the requested one on every provider; a mismatch is retried once on the same request and then fails without locking or rotating accounts, and the combo only continues with the same model on another provider. See [Model guard](#model-guard). Catalogue is **142 patches in 119 groups**.
- **Second review of the model guard (2026-12-26)** — the guard is revised in place (`engine._MIGRATIONS` rewrites the r1 bytes that reached the installed build the same day):
  - a leading comment or keepalive frame no longer turns an early mismatch into a late one; CR-only line ends and NDJSON-like bodies are framed; a served id nested in `response.modelVersion` is caught; a config file of the wrong shape falls back to defaults instead of throwing;
  - the wait for the first frame is bounded (`9R_GUARD_PEEK_TIMEOUT_MS`); a stream that stays silent ends as `504 9R_FIRST_CONTENT_TIMEOUT` — combo moves on, account untouched, the stalled model locked like the watchdog does — where it used to hang until the header timeout and come back as a plain `502` that locked the key for 30 s (`model-guard-stop` hands the timeout back to the request wrapper as it is; read from the patched handler before any live request);
  - a guard failure inside a combo clears the session's sticky model and no longer retries other accounts of the same model;
  - aliases and blocked patterns accept `*`, blocked ids win over aliases, and `normalize` decides whether a date suffix, `:free` or a vendor prefix count as a difference (dashboard checkboxes);
  - `responses-tool-schema-strip` keeps `dependentRequired` whole;
  - the two exits inside the commit window (no first content in time, a stall after the first frame) lock the stalled model like the post-commit watchdog does;
  - the dashboard saves `model-guard.json` under a lock through a unique temp file, and auto-refresh no longer overwrites the form while it is being edited;
  - a `rules` key names the provider by its id (the last part of the dashboard URL), not by its kind: the guard compares the exact key, so `openai-compatible-responses` without the id suffix never matched. The dashboard hint said otherwise and was corrected;
  - `tests/test_catalog_05123.py::run_js` runs its probes in strict mode again, as the patched bundle does (the fix was reverted together with 2.2.28.1).

### 2.2.28.6

- **Passthrough SSE `[DONE]` sentinel & frame-boundary fixes** — `sse-close-passthrough` (#7) previously checked `b.indexOf("[DONE]")>=0`, terminating any passthrough stream (ZCode `openai→openai`, Claude Code `claude→claude`, Codex `responses→responses`) 50 ms after any chunk whose `reasoning_content`/`content`/`thinking_delta` mentioned `[DONE]` (`empty_model_response`). It now matches only the exact `data: [DONE]` sentinel line and guarantees a blank-line separator before `[DONE]` without adding extra newlines to well-formed streams.
- **Passthrough EOF flush framing** — new standalone patch `sse-flush-passthrough-frame` (order 150) drops truncated trailing JSON fragments in `E`, keeps `event:` + `data:` paired for Claude/Responses, and ensures a blank line separates a preceding `data:` frame from the synthesized `data: [DONE]\n\n` (fixes `JSON parsing failed: Text: {...} [DONE]` at line 2 column 1).
- **Truncated thinking-only streams rotate combos** — `empty-stream-fallback` (#16) no longer commits a stream that ends inside the 16 KB commit window after *only* reasoning/thinking with no text, no tool call, and no real upstream finish event (`finish_reason` / `message_stop` / `response.completed` / Gemini `finishReason`), returning `502` so the combo falls back cleanly; legitimate thinking-only finishes and `>= 16 KB` live thinking still commit. `engine._MIGRATIONS` rewrites the 2.2.28.5 revisions of `#7` and `#16` in place; catalogue is **137 patches in 115 groups**.

### 2.2.28.5

- **Auto-learn hardening (code-review fixes)** — `turn-window-auto-learn-save` / `-load` now honour a `-origin` opt-out in `9R_TURN_WINDOW_ORIGINS` (never learned, never re-added by the loader), store `{origins, turns}` in `%APPDATA%/9router-patch/turn-window-origins.json` while still loading the old array file, write via temp+rename with a 256-origin cap, never overwrite a broken file, and learn the window size from the message's "reached N model turns" (`N-1`, only when smaller than the current window) into `9R_TURN_WINDOW_BY_ORIGIN`. `engine._MIGRATIONS` rewrites the 2.2.28.4 revision in place so an already-patched 0.6.5 build ends with exactly one payload.
- **Tests** — the auto-learn test covers opt-out, broken file, legacy array file, learned window and restart restore; `tests/test_engine.py` pins the migration entries. Full 0.6.5 scratch suite: **642 passed, 6 skipped, 1 deselected**.
- **Nuitka 4.4.4** — `requirements.txt` pin and guard test moved 4.4.3 → 4.4.4 (sdist diff vs 4.4.3: version bump, refcount fixes in `CompiledCodeHelpers.c`, standalone onefile path refactor; no module-graph change). Build with 4.4.4: 686 s cold cache, 23.9 MB exe, `build-report.xml` identical to the 4.4.3 report (838 modules, 25 extensions, 10 DLLs, 8 data files).

### 2.2.28.4

- **Turn-window auto-learns new origins** — `turn-window-auto-learn-save` / `-load` (order 148–149): a 400 `session_turn_limit_exceeded` (or "reached N model turns" / "会话模型已回复") from any `openai-compatible-*` origin outside the default list (OmniAI `sub.omniai.cc`, 2026-12-24) records that origin in `%APPDATA%/9router-patch/turn-window-origins.json` and adds it to `9R_TURN_WINDOW_ORIGINS` in-process, so the turn window cuts the next request to that origin; after a restart the load patch restores the learned origins. No provider is hardcoded.
- **Build: `--low-memory` for the Nuitka onefile payload** — 4.4.3 compresses with zstd level 22 and `threads=--jobs` (14 here), which fails `ZstdError: Allocation error: not enough memory` on 16 GB when ZCode/Claude/Edge are open. `--low-memory` selects level 3 single-threaded (payload 19.2 → 23.7 MB, 0.4 s); `--jobs` is explicit so C compilation stays parallel. Verified: 226 s build, 23.9 MB exe, exit 0.
- **Retired 4 Kilo combo-picker patches** — upstream 0.6.5's combo picker already reads `/api/providers?include=models` (live `kilocode` models: all 479 incl. 15 free), so `combos-picker-kilo-free-{models,fetch,merge,deps}` are obsolete and removed; catalogue is 136 patches in 114 groups. Live chunk `2734-3a1d7309b99add2a.js` reverted to pristine apart from `workbuddy-ui-whitelist`.

### 2.2.28.3

- **Two more 0.6.5 remap bugs** — `openai-content-text-blocks-flatten` tested `a$` (imageGen flag in 0.6.5) instead of effective format `a8`; `proxy-pool-netlify-deploy-meta` passed `siteId:w` (URL) instead of `siteId:v` (site id). Found with acorn scope-binding comparison of every context-only identifier between 0.6.3 and 0.6.5.
- **Dashboard provider page (0.6.5)** — `provider-suggested-free-dedupe` / `provider-custom-vs-free-dedupe` referenced `e1` (in 0.6.5 a timestamp state, not the free-models list) → `e1 is not iterable` on every provider page; now uses `e6`.
- **Responses tool-name alias (0.6.5)** — `responses-tool-name-alias` had wrong remapped bindings (`as`/`aD`/`aL` instead of `ax`/`aQ`) and allowed `.`; Xingchi rejects tool names with `.` (`mcp.fs.read` → 400 upstream_error). Now aliases to `[A-Za-z0-9_-]{1,64}` on every `openai-responses` target, any client (ZCode 409 MCP tools previously hit 400; Claude Code 71 clean tools did not).
- **Usage client OpenAI giữ cache** — ZCode (client OpenAI) thấy `inputTokens 2304 / cacheRead 0` trong khi router ghi `CACHE 252544 / CTX 252848`: finish-chunk override ghi đè usage converter bằng `O9` (+2000) + `WL(openai)` làm mất `cache_read_input_tokens`; nhánh `message_stop` và non-stream claude→openai cũng bỏ cache. Ba patch mới `usage-client-keeps-cache`, `-msgstop`, `-nonstream` (order 145–147, group chung); catalogue 136 patches / 114 groups.


### 2.2.28.2

- **Target 9router 0.6.5** — re-anchor 54 anchors for the new upstream build; `relay-strip-client-headers-cf` retired because upstream 0.6.5 strips hop-by-hop headers itself; `engine._MIGRATIONS` emptied for the new target; catalogue totals are 136 patches in 114 groups.

### 2.2.28.1

- **Real usage beats estimate** — SSE usage merging no longer lets 9router's injected estimate win over a provider's real usage frame (Beeknoee showed 2.8M input tokens instead of ~0.46M); two real usage frames still max-merge.
- **ZCode memory-extract guard** — requests carrying `x-zcode-query-source: project_memory_extract` are rejected with `400` before any provider call, stopping ZCode's background retry loop. `9R_BLOCK_ZCODE_QUERY_SOURCES` overrides the blocked list; `off` disables it.

### 2.2.28

- **Target 9router 0.6.3** — remap the 131 existing patch anchors for the new upstream build; catalogue totals are 136 patches in 110 groups.
- **Streaming and Responses errors** — a failed SSE event wins over buffered content whether reads are split or coalesced, and upstream HTTP status/code survive Responses conversion instead of becoming a retryable 502.
- **WorkBuddy quota hardening** — quota refresh uses WorkBuddy's dedicated dispatcher, with redirects blocked and strict TLS verification retained.
- **WorkBuddy chat profile** — the prior 5.11.7 / CLI 2.176.0 chat-only payload is restored. Missing conversation request IDs use UUIDs; runtime is forwarded only if supplied. OAuth, refresh, quota and model-list requests are unchanged. Offline checks do not establish whether WorkBuddy accepts the request.
- **Live topology counts** — retain active request counts from usage events and pass them to topology, falling back to the initial stats snapshot only until live state exists.
- **Verification status** — verified offline on a 0.6.3 scratch copy (see [Testing](#testing)); no live provider calls.

### 2.2.27.3

- **In-band stream failures keep their upstream status and code through Responses conversion** — a generic `Upstream request failed` message no longer turns a supplied 429 into a retryable 502. Internal metadata is removed from the error reported by the pre-commit gate.
- **Buffered content followed by an error never commits just because both arrive in one chunk** — split and coalesced reads now take the same fallback path. Errors after commitment are still forwarded without replaying output or tool calls. Both fixes are included in the fresh 0.6.3 catalogue; verification uses synthetic streams and scratch builds, not live provider requests. This fixes router-side handling, not the upstream outage itself.

### 2.2.27.2

- **Client-identity and turn-window rules are read from the environment at request time** — twice on 13 December a gateway changed its client rule, and each change cost a release plus a migration. The four User-Agent statements (order 62, 97, 98, 99) now share one helper, byte-identical in each (`globalThis.$9rUa??=`), that reads `9R_UA_CODEX`, `9R_UA_CLI`, `9R_UA_ORIGINS`, `9R_UA_SKIP`, `9R_UA_MAP`, `9R_UA_OFF` and `9R_UA_RESPONSES_ALL` on every call; the turn window reads `9R_TURN_WINDOW_ORIGINS` and `9R_TURN_WINDOW_BY_ORIGIN` (table under *Environment variables*). A new client version, a provider to add or to drop, one provider with an identity of its own, the Responses rule narrowed to the list, everything switched off: each is a variable and a restart, not a release. Origins are matched as origins (case, trailing slash, path and default port do not matter), a broken value is ignored, and the helper never throws, so a bad setting leaves the request as the router built it.

- **`/responses` means the Codex CLI User-Agent on every origin** — the Responses protocol is Codex's own, so a gateway with the same client gate as KeyRuo and Xingchi needs no entry in a list: the `openai-compatible` executor sends the Codex identity on any `/responses` path (a path segment: `/v1/responses`, a trailing slash, `/responses/compact`, a query string; not `/v1/myresponses`). The two transports and the `anthropic-compatible` executor stay with the origin list, because they sit in front of every request, built-in providers with a client identity of their own included. OpenMinds and freegg.app, both off the list and both on the Responses API, answered `200` to `undici`, Codex and Claude Code alike (measured). `9R_UA_RESPONSES_ALL=0` narrows the rule back to the listed origins.

- **Verified with the network blocked** — through a scratch copy of 0.6.1 carrying this catalogue, with the real pipeline and a fake key: KeyRuo and Xingchi send the Codex identity on `/v1/responses` and Claude Code on `/v1/chat/completions`; OpenMinds sends Codex by default and `undici` with `9R_UA_RESPONSES_ALL=0`; each variable does what the table says; a 150-turn history leaves the router as 282 items and 70 model turns, 602 and 150 with KeyRuo dropped from the window, 154 and 38 with a window of 40. No provider was called for this release.

- **A build patched by 2.2.27 or 2.2.27.1 is rewritten in place** — each of the five statements has two entries in `engine._MIGRATIONS`, one from the bytes 2.2.27 released and one from the bytes 2.2.27.1 wrote. On a copy of the installed build they change five files (`5330`, `7525`, `9198`, `9609`, `9696`) and end byte-identical to a fresh apply; without them the old statements survive next to the new ones and `apply` refuses to write (`dead anchor, nothing written: turn-window-xingchi`).

- Three defects were caught before building, by the new tests and by syntax checks: a statement that closed its own block and left the last `}` of its patch unmatched, a caller's `user-agent` left beside the chosen one when it arrived in another case, and a `let a=…,let b=…` in the turn window that was not JavaScript.

### 2.2.27.1

- **KeyRuo is served again, and `/responses` on the five gated origins identifies as Codex CLI** — on 13 December `api.keyruo.com` switched `/v1/chat/completions` off (`400 chat_completions_disabled` for every User-Agent) and, like Xingchi, began refusing Claude Code on its OpenAI models. Replayed with the exact Responses bodies the router sends, `claude-cli/2.1.92 (external, cli)` gets `403 client_not_allowed` ("本站 OpenAI 模型仅支持最新交互式官方编程客户端使用（Codex Desktop/TUI/VSCode、Codex CLI >=0.150、OpenCode 1.x/2.x …）。不支持 Claude Code 跨协议调用、旧版 Codex CLI (<0.150)、无头批处理…") from both hosts, while `codex_cli_rs/0.177.4 (Windows 10.0.26300; x86_64) WindowsTerminal` gets `200` from both; an old Codex is refused by number (`0.101.0` → "请升级至 0.150.0 及以上"). KeyRuo joins the one origin list the four User-Agent patches share with AgentRouter and Xingchi, and on those five origins the identity now follows the route: a path ending in `/responses` carries the Codex CLI User-Agent, every other route (chat completions, the model list, the connection test) keeps `claude-cli/2.1.288 (external, cli)`, the Claude Code CLI installed here, in place of 2.1.92. AgentRouter accepts both identities on `/v1/responses` (measured), so nothing is lost there; the `anthropic-compatible` executor keeps Claude Code on every route. Measured end to end through a scratch copy of 0.6.1 carrying this catalogue: KeyRuo (`gpt-6.1-sol`) and Xingchi (`gpt-6.3-astra`) answer `200` on `/v1/responses` with the Codex identity, with a short history and with 150 tool turns. In 9router the KeyRuo node has to be set to the Responses API type: left on chat, each turn waited for the refusal before the combo moved on. `/v1/messages` on that host answers `403 This group does not allow /v1/messages dispatch` even with a client User-Agent, so an `anthropic-compatible` connection to it stays unusable on this key group.

- **KeyRuo gets the Xingchi turn window** — its gateway refuses the 100th model turn of a request (`400 session_turn_limit_exceeded`; 99 accepted, measured), Xingchi the 105th, so the `turn-window-xingchi` guard now opens for the KeyRuo origin too. A 150-turn history leaves the router as 282 items, 70 model turns, 37 KB, and both hosts accept it.

- **A build patched by 2.2.27 is rewritten in place** — five new entries in `engine._MIGRATIONS` carry the released bytes straight to this catalogue: the four User-Agent statements and the turn-window guard. On a copy of the installed build they change five files (`5330`, `7525`, `9198`, `9609`, `9696`) and end byte-identical to a fresh apply; without them the old statements survive next to the new ones, and for the turn window `apply` refuses to write (`dead anchor, nothing written: turn-window-xingchi`). Each entry has to cover the same span in its old and new bytes: one whose new bytes lacked the closing `;` its old bytes had was caught on the installed build — the statement was rewritten and then inserted a second time — and a test that rebuilds the old payload from the same entry could not see it. `tests/test_engine.py` now checks the shape of every entry and reads the installed build (read-only) to check the entries against it.

### 2.2.27

- **The catalogue now targets 9router 0.6.1** — upstream publishes 0.6.1, and on that build 52 of the 131 anchors no longer matched, so the patcher refused to apply anything. All 52 were re-measured on the pristine 0.6.1 tarball: 40 are pure renames (the minifier rotated its names; `find` and `replace` are remapped together), 12 sit on code upstream changed and were rewritten byte-exact. Nothing became unnecessary: every group was checked against the upstream changelog of 0.5.128–0.6.1 and against the pristine build. Upstream fixed only part of the compatible test-connection URL (a base URL that already ends in `/v1` still produces `/v1/v1/messages`, and `401`/`403` still report `valid: true`), and the new Responses JSON idle timeout (120 s, module 84994) covers less than the catalogue's own reader, which still returns a status for `response.failed`, `response.incomplete` and a stream that ends without `response.completed`. All 131 patches in 105 groups stay; applied to a copy of 0.6.1 they change 57 files, pass `node --check` and revert byte-exact. **Upgrade first**: install `9router@0.6.1` before this version, the anchors do not match a 0.5.123 build. The 31 payload migrations of the 2.2.26.x line are gone with the build they were written for; the first entry written for 0.6.1 is the WorkBuddy model list below. The test suite follows the build: its fixtures were re-cut from 0.6.1, the probes that read installed chunks now locate them by anchor instead of file name, and those tests skip on a machine whose installed 9router is not the target instead of failing.

- **The boot doctor no longer upgrades 9router when nobody can answer** — on Windows `sys.stdin.isatty()` is true for every character device, `NUL` included, and `NUL` is what a process without a console gets for stdin. The doctor took that for a person at the keyboard, asked "Nâng cấp lên v0.6.1 ngay? [Y/n]", read end-of-file as Enter and ran `npm install -g`, stopping the router stack on the way; it happened on 13 December while this build was being smoke-tested on a machine still on 0.5.123. A prompt is now shown only when stdin is a real console handle (`GetConsoleMode` succeeds), and the upgrade question defaults to No — only a typed `y` runs it. The question about installing a missing 9router keeps its default of Yes.
- **WorkBuddy: the model list follows what the service serves today** — the provider definition the patcher registers hard-codes its model list, and WorkBuddy had moved on: `hy4-preview`, `hy3` and `step-5-preview` answer `400 {"code":11102,"msg":"model [hy3] service info not found"}` (on 26 November `hy4-preview` still answered, with `14018` credits exhausted), while the next generation runs under new ids. One small request per id through the router on 13 December, on two `personal_free_user` accounts: `deepseek-v4.1-flash`, `glm-5.3-flash`, `glm-5.3`, `glm-5.2`, `minimax-m3.1-flash`, `kimi-k3`, `kimi-k2.6` and `kimi-k2.8-preview`, plus `hy4`, `hy4-flash`, `step-5`, `glm-5.4`, `glm-5.1`, `minimax-m4`, `minimax-m3`, `kimi-k2.7` and `kimi-k2.5`, answered 200. The list now names those 29 ids (it had 23). The twelve GPT, Grok and Gemini ids stay: they exist and answer `11158` "not allowed for user type [personal_free_user]" — a paid plan, not a missing model. `glm-5.0` (saturated, `14003`) and `glm-5v-turbo` (`11150`, reasoning effort not supported) were left out. The definition sits in four bundles and the patch is a prefix insert, so a build patched with the previous list reads `clean`; `engine._MIGRATIONS` rewrites the old array in place and the result is byte-identical to a fresh apply (checked on a copy of 0.6.1 with `node --check`). Applying it restarts the router once. On 18 December the list was re-synced to the WorkBuddy 5.12.5 remote config (34 models, 31 CLI ids): the 29-id list was replaced by those 31 ids (12 removed, 14 added, 17 kept) and `engine._MIGRATIONS` rewrites the old array in place.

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
- **WorkBuddy (historical)** — this release added WorkBuddy's client identity (`User-Agent`, `X-IDE-*`, `X-Product`) on every route. Version 2.2.28 narrows it to the exact chat endpoint; OAuth, refresh and quota are no longer stamped.
- **Stream idle diagnostics** — an idle timeout logs one `STREAM_IDLE` line with wire and output counters for the request.
- **Engine** — migration entries rewrite builds that already carry the previous Xingchi and WorkBuddy payload, so applying this version never leaves a duplicated statement behind.

Older releases are in the [commit history](https://github.com/SmallFCraft/9router-patcher/commits/main/); each release is a commit whose subject ends with `bump X.Y.Z.W`.

## Notes & disclaimer

This tool patches a locally installed copy of a third-party npm package for personal use. Provider behaviour (quota, content moderation, client restrictions) is outside its control — patches only make the router react correctly (fail fast, fall back, lock briefly). Use at your own discretion and in accordance with your providers' terms.
