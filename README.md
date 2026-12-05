# 9router Patch Manager

Local-only management dashboard and patch engine for the [9router](https://www.npmjs.com/package/9router) npm package — an AI proxy that routes Claude-Code-compatible clients (Claude Code, ZCode, …) across multiple LLM providers, keys and combo fallback chains.

This repo does **not** contain the proxy itself. It manages a locally installed copy of it:

- **`main.py`** — FastAPI dashboard (binds `127.0.0.1:20129`): provider/key/combo overview, live usage stats, patch apply/revert buttons, and an update job with an SSE console.
- **`updater.py`** — update pipeline: version probe → lock probe → dry-run anchor gate → stop stack → `npm install` → re-apply patches → restart. Owns the port-based lifecycle of the managed stack (router `:20128`, headroom `:8787`).
- **`engine.py`** — the patch engine: loads `patches.toml`, scans the installed build, applies/reverts find-and-replace patches atomically with per-operation backups, `node --check` verification and automatic rollback. Pure data + filesystem — no HTTP.
- **`patches.toml`** — the single source of truth for all patches (currently 119), each measured byte-exact against a specific build of `9router`.

`assets/patches.enc` is the encrypted copy embedded in the standalone exe; regenerate it with `python tools\make_patches_blob.py` (also done automatically as build step 1).

```
┌──────────────┐   manages    ┌─────────────────────────────┐
│ dashboard    │─────────────▶│ npm 9router (installed copy)│
│ 127.0.0.1:   │              │ router  :20128              │
│ 20129        │              │ headroom:8787               │
└──────┬───────┘              └──────────┬──────────────────┘
       │ engine.apply / revert           │ serves Claude-Code-
       ▼                                 ▼ clients
┌──────────────┐    patches    ┌─────────────────────────────┐
│ patches.toml │──────────────▶│ app/.next-cli-build/*.js    │
└──────────────┘  find/replace └─────────────────────────────┘
```

## Requirements

- **Windows** (lifecycle uses `taskkill /T /F`, drive-letter paths; other platforms untested)
- **Python 3.11+** (developed on 3.14)
- **Node.js + npm** with the target package installed globally: `npm install -g 9router`
- Python dependencies listed in `requirements.txt`, including `cryptography` for the encrypted catalog

## Installation

```powershell
git clone <this-repo> 9router
cd 9router
pip install -r requirements.txt
```

The engine auto-detects the global npm install directory. If the target package is not installed yet:

```powershell
npm install -g 9router
```

## Usage

### Dashboard

```powershell
python main.py
```

Then open `http://127.0.0.1:20129`. The dashboard is local-only: it refuses any request not addressed to `127.0.0.1:20129`, and every mutating POST must carry the page's own `Origin`/`Referer`. It never reads the proxy's `data.sqlite` and never logs `.env` contents.

From the UI you can:

- inspect the installed build, patch states (applied / clean / dead-anchor) and group summaries (payloads and internal file paths are not rendered)
- apply or revert patches — individually or as atomic groups
- run the update job (`version probe → lock → stop → npm install → re-apply → restart`) while watching the live SSE console
- toggle **Khởi động cùng Windows** on the `/update` page — writes `9router-patch.vbs` into the user's Startup folder (`shell:startup`), which launches the exe hidden via `wscript.exe` (exe build only; the Run key is not used)
- export a version-pinned ZIP of the patched build for Node.js panels: `python tools\export_patches.py` writes `dist/nodaroo-9router-<version>.zip`
- watch boot step `[1/5]` download a new exe through `console_ui.download_run` — live braille spinner + progress bar (`%` + MB) instead of a frozen console

### Applying patches from the CLI

```python
import engine
patches = engine.load_patches(engine.PATCHES_FILE)  # source TOML explicitly
engine.scan(engine.build_dir(), patches) # per-patch state against the installed build
engine.apply(engine.build_dir(), patches, ids=["empty-stream-fallback"])
engine.revert(engine.build_dir(), patches, group="sse-hang")
```

`ids` accepts patch ids or group names and always expands to whole groups. Every operation: preflight (no dead/partial anchors, group must live in one file) → snapshot to the backup root → write all files → `node --check` every written file → roll **every** file back on any failure.

The installed build is usually already patched with an earlier payload revision. `engine._MIGRATIONS` rewrites those previous byte runs to the current payload in place before preflight, so `apply` upgrades an older patched build instead of failing with `dead-anchor`.

### Diagnosing a dead anchor (CLI)

When an upstream build renames things, a patch's `find` stops matching and the update job's
dry-run gate reports `dead-anchor`. Before editing `patches.toml`, ask the engine where that
code went in the new build:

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

Four output states:

- **`applied`** — the replacement is already present; nothing to diagnose (visible under `--all`).
- **`rename-likely`** — most probe tokens (string literals, identifiers ≥8 chars) still sit
  together in one file. The code is there, the minifier renamed its short identifiers: remap
  `find` **and** `replace` together, never `find` alone.
- **`fixed-likely`** — the tokens are gone or scattered. Upstream changed or deleted that code
  path; the patch is probably obsolete.
- **`unknown`** — the anchor is too short to yield probe tokens (a ~20-char anchor of
  single-letter names like `connect-timeout-180s`), so no verdict is possible. The raw `find`
  is printed instead; read it by eye.

`--latest` downloads and unpacks the newest registry tarball into a temp dir instead of
`--build`; `--all` prints all results including `applied` rows, not only dead patches.
Exit codes: 0 = clean or remappable (`applied` / `rename-likely`), 1 = at least one patch needs a
human decision or is obsolete (`fixed-likely` / `unknown`), 2 = usage or operational error.
The command is read-only — it prints evidence, it never edits `patches.toml`. The update job's
dry-run gate runs the same diagnosis inline, so the console already shows it when the gate turns red.

### Managed stack lifecycle

```python
import updater
updater.stop_router_stack(lambda m: print(m))   # port-based taskkill /T /F (router + headroom)
updater.start_router_stack(lambda m: print(m))
```

Always restart the stack through these functions. Starting the server by hand can silently fail to take the port while the old process keeps serving stale code (a stale process holds `:20128` and the new one dies quietly leaving an empty log).

## The patch system

`patches.toml` is the single source of truth. Each patch is a byte-exact `find`/`replace` pair measured against one specific build of the package:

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
- `group` — patches of one feature live in the same file and apply/revert atomically; `defines` marks a patch that must apply first / revert last when it defines a symbol others call.
- Injected identifiers always use a `$` prefix so they can never collide with minified single-letter names.
- When the upstream package updates, identifier remaps must change `find` and `replace` **together** — a remapped `find` with an old `replace` passes `node --check` and still breaks at runtime.
- Patch state is version-locked: measurements taken on one build are re-verified by the test suite against the live install.

## Current patch set (119 patches / 98 groups)

| # | id | what it does |
|---|----|--------------|
| 1 | connect-timeout-180s | upstream connect timeout 60s → 180s |
| 2–4 | ua-* | send `claude-cli` User-Agent on messages/models routes (provider 401s otherwise) |
| 5 | tools-strip-custom | drop `type:"custom"` tools some providers reject with 400 |
| 6–9 | sse-hang (group) | close SSE streams after terminal events, keep the in-flight gauge consistent |
| 10–11 | nonstream-sse-retry (group) | retry stream:false requests that receive garbage SSE and aggregate the answer instead of 502 |
| 12 | claude-system-hoist | hoist `role:"system"` messages out of `messages[]` to top-level `system` (strict backend validators) |
| 13 | service-error-fast-recover | `400 service_error` / `upstream non-SSE` → fallback now, 5s lock instead of 30s |
| 15 | attempt-total-deadline | cap the gap between upstream chunks at 240s by default, not the total stream duration |
| 16 | empty-stream-fallback | require first semantic output within 30s, then allow 240s semantic idle and a 5s terminal drain |
| 17 | errbody-read-timeout | bound error-body reads to 8s (some providers hang chunked error bodies) |
| 18 | non-sse-failure-metadata | non-SSE 200 blocker now carries status+error → lock classifier takes the 5s transient branch instead of the 30s default |
| 19 | claude-tool-result-canonicalize | merge tool_result blocks a client split across consecutive user messages into one, matching Anthropic adjacency (stops flaky 400 tool_use-without-tool_result) |
| 21–24 | log-* (group) | cosmetic reformat of upstream console lines (DONE / headroom / POST / COMBO); no router behavior touched |
| 25 | mcp-spawn-win-npx | browsermcp MCP bridge runs `node npx-cli.js` instead of bare `npx` (Windows spawn ENOENT) |
| 26 | mcp-spawn-error-guard | MCP bridge logs spawn failures with plugin context and attaches a child `error` listener |
| 27 | max-tokens-floor | `max_tokens < 16` → 16 before dispatch (some gateways 400 "must be greater than 2" on classifier/probe calls) |
| 28 | tool-result-remerge-post-headroom | re-merge split `tool_result` user messages after Headroom Claude→OpenAI→Claude round-trip (prevents upstream 400) |
| 29 | accept-text-plain-as-sse | MIME guard lets `text/plain` through — some providers send valid SSE bodies as text/plain |
| 30 | errbody-html-title | base `parseError` collapses an HTML error body to its `<title>` instead of dumping the whole page into logs |
| 31 | responses-thinking-history-400 | `openai-responses` body + tool history with no thinking intent → inject `thinking:{type:"disabled"}` for `anthropic-compatible` upstreams (AgentRouter DeepSeek 400 "`content[].thinking` must be passed back") |
| 33 | opencode-responses-maxtokens-floor | floor `max_output_tokens` at 16 on the `opencode` responses route — upstream emits 0 for probes and gets a 400 |
| 34 | opencode-responses-noeffort-minimal | map `reasoning.effort` `none`/`disabled` to `minimal` for `muse-spark-*` — upstream only accepts `[minimal,low,medium,high,xhigh,max]` and passes `none` straight through to a 400 |
| 35 | upstream-claude-sse-passthrough | let native Claude-shaped SSE frames (`message_start` / `content_block_*` / `ping`) pass through un-translated when an upstream speaks Anthropic dialect on `/v1/chat/completions` |
| 37 | topology-parallel-requests | topology counts parallel REQUESTS, not providers — the router badge summed distinct providers to 1 no matter how many sessions ran |
| 38 | 4xx-rotate-instead-of-abort | the classifier's last branch treated every 4xx (bar 401/402/403/429) as fatal → combo loop aborted the whole request with a raw 400; now the model rotates |
| 39 | claude-tool-prefix-strip | strip a namespace prefix (`default.Grep` → `Grep`) from `tool_use.name` in history when the bare name exists in `tools[]` — Bedrock validates `tool_use.name ∈ tools[]` and rejects the whole request otherwise |

### Additional patch families

The table above lists the original patch families, not the entire catalog. The current catalog also includes:

- Relay header filtering, deployment metadata, remote teardown and credential redaction for proxy pools.
- Kilo free-model discovery and deduplication; provider-specific CLI User-Agent handling restricted by destination.
- WorkBuddy provider registration, device consent, token refresh, quota and tool-choice handling.
- Thinking/reasoning preservation, fresh-token usage accounting, image tool results and tool-name aliases.
- Pre-content retry, client cancellation propagation and bounded Responses readers.
- First-content combo fallback, tunnel registration error handling, destination-scoped reasoning cleanup and HTTP 413 handling without account locking.

See `patches.toml` for all 119 patch IDs and 98 groups. Apply order values are not patch counts.

### Stream recovery in 2.2.26.12

Before commit, meaningful thinking, text or tool output must arrive within 30s by default. Heartbeats and empty deltas do not count. After commit, the 240s semantic idle budget resets on meaningful output, not total generation time: a progressing stream may run longer.

OpenAI `finish_reason`, Claude `message_delta.stop_reason`, Responses terminal events and `[DONE]` start a fixed 5s drain window for usage and transport close. A tool call alone is not completion. Committed output is never replayed through combo fallback. First-event logs record kind, elapsed time and provider/model, not prompt or thinking text.

Encrypted-reasoning rejection permits at most one cleaned retry on the same account. It removes encrypted reasoning and dependent function-call IDs while preserving plain reasoning, tool-call data and the caller's original body. An unfixable or repeated rejection returns directly without account locking/rotation.

After CLI apply/revert, use `updater.restart_router_stack_if_up()` to reload the build in a running router; this leaves headroom alone and verifies the router PID changed. The dashboard already performs this restart.

## Environment variables

| variable | default | effect |
|----------|---------|--------|
| `9R_ATTEMPT_DEADLINE_MS` | `240000` | streaming: max idle gap between upstream chunks; non-stream Responses conversion: total read budget. `<=0` disables this cap, not the stall/progress watchdogs. |
| `9R_FIRST_CONTENT_TIMEOUT_MS` | `30000` | first meaningful output deadline; timeout returns 504 and advances combo model, not accounts. `<=0` disables this gate. |
| `9R_STREAM_PROGRESS_TIMEOUT_MS` | `240000` | post-commit semantic idle budget; heartbeat/empty deltas do not reset it. `<=0` disables this budget, not the fixed 5s terminal drain or raw-chunk stall guard. |
| `9R_ERRBODY_TIMEOUT_MS` | `8000` | max time spent reading a non-2xx response body |
| `FETCH_CONNECT_TIMEOUT_MS` | `180000` | (patched) upstream connect timeout |

## Testing

```powershell
python -X utf8 -m pytest tests/ -q -s
```

Verified 2026-12-05: **558 passed, 5 skipped** (Python 3.14.3, Nuitka 4.4, installed 9router 0.5.123). Always use `-s` on Windows to avoid fd-capture subprocess handle failures; UTF-8 mode avoids CP1252 decoding warnings. Skips cover the busy dashboard port, legacy engine measurements/chunk and non-Windows tray paths. The suite covers stream/retry/cancel behavior, migrations, ZIP export, updater, dashboard and encrypted loader.

## Distribution (Standalone Executable)

You can build a single `.exe` to share with others so they do not need Python, pip, or git:

```powershell
pip install -r requirements.txt
python build_app.py
```

The local executable is `dist/9router-patch.exe`. Upload `dist/9router-patch-v2.2.26.12.exe` and `dist/version.json` side by side at the configured update hosting root, not a `files/` subdirectory. **Upload the exe first, verify HTTP 200, then upload the manifest.** The manifest includes version, URL, SHA-256 and changelog. Use `python build_app.py --fast` for development builds.

Runtime behavior:

- **Zero install for recipients**: double-click the `.exe` → boots FastAPI on `127.0.0.1:20129` and opens the default browser automatically.
- **Requirements on target machine**: Node.js and the supported global 9router package are required. Headroom is optional and starts in the background without blocking boot on its cold start. The `.exe` manages the stack; it does not bundle Node or 9router itself.
- **Source protection**: all 119 patches from `patches.toml` are AES-256-GCM encrypted into the binary at build time and decrypted in RAM only. Plaintext `patches.toml` is never unpacked to `%TEMP%`.
- **Runtime storage**: logs and stack state resolve to `%APPDATA%\9router-patch\logs\` when running from the binary; backups sit in `9router-backups\` alongside the folder containing the `.exe`.
- **SmartScreen**: because the binary is not code-signed, Windows SmartScreen may show an unknown publisher warning on first launch (click *More info* → *Run anyway*).

## Project structure

```
app.py          desktop launcher (opens browser + uvicorn)
build_app.py    automated build script (encrypt -> Nuitka compile)
app_paths.py    path abstraction (repo dev vs %APPDATA% frozen)
main.py         FastAPI dashboard (127.0.0.1:20129)
updater.py      update pipeline + stack lifecycle (ports 20128 / 8787)
engine.py       patch engine: scan / apply / revert, backups, node --check
patches.toml    119 patches / 98 groups (single source of truth)
templates/      dashboard pages (Jinja2, 8-bit cartoon theme)
tests/          pytest suite
tools/          make_patches_blob.py (encrypter), export_patches.py (Node panel ZIP)
version.py      application version and update changelog
```

Backups live **outside** the repository (default `<repo-parent>/9router-backups/`): they are byte-exact snapshots used for rollback, never executed, and kept out of the tree so repo-wide security scanners don't flag them.

## Notes & disclaimer

This tool patches a locally installed copy of a third-party npm package for personal use. Provider behaviour (quota, content moderation, client restrictions) is outside its control — patches only make the router react correctly (fail fast, fall back, lock briefly). Use at your own discretion and in accordance with your providers' terms.
