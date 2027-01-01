# Configuration

[README](../README.md) · [Dashboard](dashboard.md) · [Fingerprint settings](fingerprint.md#environment-variables) · [Model Guard](model-guard.md)

## Files and backups

| Data | Location on Windows |
| --- | --- |
| Desktop logs, stack state and update history | `%APPDATA%\9router-patch\logs\` |
| Source logs, stack state and update history | `logs\` in the repository |
| Model Guard policy and client versions | `model-guard.json` and `ua-versions.json` under `%APPDATA%\9router-patch\` |
| Fingerprint package and reference bank | `%APPDATA%\9router-patch\fingerprint\` |
| Router file backups | `9router-backups\` one level above the directory containing the executable, or one level above the repository in source mode |

For example, an executable in `C:\Tools\Patcher\` uses `C:\Tools\9router-backups\`. Backups contain installed router code. Keep them and runtime logs out of Git.

## When changes take effect

- The router reads Model Guard rules on each request. Update client versions in **Cài đặt** without restarting the router when automatic version lookup is enabled.
- Environment overrides are optional. Existing processes keep the environment they inherited. After changing Windows user variables, exit Patch Manager from the tray, relaunch it with the new environment and restart the router from **Tổng quan** when idle. No rebuild is necessary.
- The [Fingerprint variables](fingerprint.md#environment-variables) belong to Patch Manager. Direct API calls also use its client settings.

## Stream and request deadlines

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_FIRST_CONTENT_TIMEOUT_MS` | `30000` | First meaningful output deadline; a timeout returns `504` and advances the combo model, not accounts. `<=0` disables the gate. |
| `9R_STREAM_COMMIT_BYTES` | `16384` | Text, thinking and tool frames a stream must produce before anything is forwarded to the client. Below it, a stall or a dropped connection falls back to the next combo model. `<=0` forwards from the first content; off when the progress budget is off. |
| `9R_STREAM_PROGRESS_TIMEOUT_MS` | `240000` | Semantic idle budget, inside the commit window and again after commit; heartbeat and empty deltas do not reset it. `<=0` disables the budget and the commit window (output is forwarded from the first content), not the fixed 5 s terminal drain or the raw-chunk stall guard. |
| `9R_TOOL_INTEGRITY` | on | Buffer translated OpenAI→Claude tool calls until all indexed arguments pass JSON and declared-schema checks. `0`, `false`, `no` or `off` restores direct stream translation. |
| `9R_TOOL_RECOVERY` | on | With tool integrity enabled, a literal `[DONE]` can complete buffered schema-valid calls when `finish_reason` was omitted. Invalid, incomplete or unclean-EOF calls fail before commit; `0`, `false`, `no` or `off` disables this recovery and falls back instead. |
| `9R_STALL_COOLDOWN_MS` | `120000` | After the progress watchdog cuts a committed stream, and after either exit inside the commit window (no first content in time, or a stall after the first frame), lock that model on its provider connection for this long so the client's retry falls through to the next combo model. A blank value (spaces only) keeps the default. With no other model or account to fall through to, the retry cannot use that upstream until the lock expires. `0` disables the lock. |
| `9R_RECORD_GUARD` | on | Reply-side record guard. When a request carried fold records (assistant messages that open like a record of `turn-fold-tool-history`, or of a relay's fold in front of it) and offered tools — a top-level `tools` or `functions` array, tools declared inside the history as `additional_tools` items (how Codex Desktop 0.180 sends them), or a conversation that already used tools —, the router reads the reply's message text line by line before forwarding it (Responses output text and message snapshots, chat, Claude and Gemini text; every message starts on a fresh line; a record inside a code fence is refused too): a line that opens like a record fails the attempt before commit as `502 9R_RECORD_REPLY` (one same-account retry, then the next combo model), and after commit the stream fails instead of delivering the record. `0`, `false`, `no` or `off` restores forwarding replies unread. |
| `9R_RECORD_GUARD_HOLD_MS` | `60000` | With the guard armed, thinking frames and the reasoning's own text are held back (not counted toward `9R_STREAM_COMMIT_BYTES`) until the first message text or tool frame, for at most this long from the start of the read, so a record written after reasoning is still refused before commit. `0` holds nothing; a blank or unusable value keeps the default. |
| `9R_ATTEMPT_DEADLINE_MS` | `240000` | Maximum idle gap between upstream chunks; for a non-stream Responses conversion, the total read budget. `<=0` disables this cap, not the stall or progress watchdogs. |
| `9R_JSON_RETRY_BUDGET_MS` | `120000` | How long after its start a non-stream request may still be retried once on the same account after its upstream stream broke. Streaming requests keep their 30 s limit. `<=0` disables the retry. |
| `9R_SESSION_BINDING` | on | When a Responses upstream refuses a follow-up that replays the reasoning item it issued itself with `session_binding_invalidated` (AgentRouter, code 30013) because the request carries no session id — every ZCode request: it sends only the `x-session-id` header, which is not forwarded, and no `prompt_cache_key` — the router waits 1 s and resends the same history once on the same model with a fresh `prompt_cache_key`. On origins known to ask for this (learned from a recovered refusal, or listed in `9R_SESSION_BINDING_ORIGINS`) a Responses-shaped body without `prompt_cache_key` gets a stable id derived from the connection, the model and the client session (header `x-claude-code-session-id`, `x-session-id`, `session-id`, `session_id` or `x-amp-thread-id`, else the body's `session_id`/`conversation_id`; no session at all: a fresh id per request). An id the client sends itself is kept until the gateway refuses it. `0`, `false`, `no` or `off` disables all of it. |
| `9R_SESSION_BINDING_ORIGINS` | *(learned)* | Comma-separated origins. `https://host` or `+https://host`: manage that origin from its first request, without waiting for a refusal. `-https://host`: never manage it, even if learned (this also switches off the output-limit recovery for it). Blank: only origins learned at runtime. |
| `9R_SESSION_BINDING_LEARN` | on | Remember a recovered origin in `%APPDATA%\9router-patch\session-binding-origins.json` (read back at startup) so later requests attach the id before their first attempt. `0`, `false`, `no` or `off`: the refused request is still retried, the origin is not remembered. |
| `9R_SESSION_BINDING_TTL_MS` | `1800000` | How long a rotated id — the fresh one that replaced an id the gateway refused — is used for the rest of that client session. `0` = no expiry. |
| `9R_OUTPUT_LIMIT_RETRY` | on | When a Responses upstream answers 400/413 `context_length_exceeded` and its message names the requested output ("requested output", "output limit", `max_output_tokens`) — exosai.tech counts `input + max_output_tokens` against a window of about 128 Ki and refuses every ZCode turn that asks for 128,000 output tokens — the router waits 1 s and resends once with `max_output_tokens` (a chat body's `max_tokens`) lowered to `9R_OUTPUT_LIMIT_RETRY_MAX`; for the rest of the process that origin and model get the cap before the first attempt. A refusal that stays is returned to the combo unchanged. `0`, `false`, `no` or `off` disables it. |
| `9R_OUTPUT_LIMIT_RETRY_MAX` | `32000` | The output limit used for that retry and for later requests to the same origin and model. |
| `9R_ERRBODY_TIMEOUT_MS` | `8000` | Maximum time spent reading a non-2xx response body. |
| `9R_RESPONSE_HEADER_TIMEOUT_MS` | `120000` | Longest wait for the response headers of a streaming request. On expiry the request fails once and the combo moves on; the same URL is not retried. `<=0` disables it. |
| `9R_HEADER_TIMEOUT_NEXT_MODEL` | on | A `502` whose error text is `response header timeout after …ms` goes straight back to the combo: the remaining accounts of that model are not tried and no key is locked. `0`, `false`, `no` or `off` restores the account rotation of earlier releases. |

## Request latency

`9R_REQUEST_LATENCY` defaults to **off**. Set it to `1`, `on`, `true` or `yes` to add `LATENCY` lines to the router console for ordinary requests using the base executor. No extra requests are sent. The diagnostic fields exclude URLs, headers, prompts, tool arguments, responses and error text.

Each handler invocation gets a process-local `id`. At handler exit, `attempt` numbers its sends in order. `stage` is `retry`, `response` (non-stream), `commit` (accepted stream) or `error`. `status` is the upstream HTTP status, not the final client status. `none` means unavailable or not applicable.

- `prepare_ms`: handler start to serialization (on retries, from the new executor iteration). `serialize_ms` includes NUL cleanup and JSON encoding. `wire_bytes` counts UTF-8 bytes in the serialized body passed to fetch, excluding headers.
- `queue_ms`: fetch start to Undici starting the headers, including dispatch, pool and possible connection setup. `send_ms` ends when Undici reports the body sent locally, not when the provider receives it. `wait_headers_ms` runs from there to response headers.
- `first_chunk_ms`: response headers to first raw body chunk, not first generated token. `after_chunk_ms`: first chunk to stream acceptance, including any remaining upstream wait and buffering. `commit_ms` is cumulative from handler start, not time to stream completion.
- `fetch_ms` measures the entire fetch until it resolves or throws. It overlaps the transport intervals; do not add them together. If `transport_requests` is not exactly one, individual Undici intervals are omitted rather than mixing different requests.

## Retry and failover

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_RETRY_AFTER_MAX_MS` | `300000` | On `429`, the account lock lasts as long as the upstream asks: the `Retry-After` header (seconds or HTTP date) first, else `retry_after_ms` / `retryAfterMs` (milliseconds) or `retry_after` / `retryAfter` (seconds or HTTP date) in the error body, capped at this value. `0` disables it; a blank or invalid value uses the default. |
| `9R_REQUEST_SCOPED_NO_LOCK` | on | A request-scoped failure — the classifier's generic 4xx branch — goes back to the combo without locking a key or trying the other keys of the model. `0`, `false`, `no` or `off` restores the 5 s lock and the account rotation of earlier releases; a 400 `content-blocked` never locks. |
| `9R_COMBO_RETRY_OVER_REJECT` | on | Every model of a combo failed and one of them rejected the request (a request-scoped 4xx, for example `413 request_too_large`) while another failed for its own reasons (locked or stalled model, 5xx, 429, a thrown error): the router answers with that retryable status instead of the 4xx, so the client retries instead of dropping the turn; the message names both (`… \| another model rejected the request (413)`). When every model rejected the request, or the other failure is itself final (401/403, a 400 keyword), the first 4xx goes back as before. `0`, `false`, `no` or `off` restores the first request-scoped failure of earlier releases. |
| `9R_COMBO_RETRY_WINDOW_MS` | `300000` | How long one combo keeps answering the retryable status, counted from the first such answer of a run of them (a run ends when none came for this long); after that the 4xx goes back to the client. `0` = no limit, the client's own retry budget decides; a blank or invalid value uses the default. |
| `FETCH_CONNECT_TIMEOUT_MS` | `180000` | Executor timer that covers connect and response headers (raised from 60 s by `connect-timeout-180s`). When it fires, the same URL is tried three more times before the request fails. |

## Request formatting

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_TURN_FOLD` | `1` | Above the size of an origin, a Responses request has every tool round folded into one assistant text message (the call, its arguments, its text result and the summary of the reasoning before it). Nothing is cut: the folded history only grows, which is what Xingchi accepts since it started refusing trimmed histories on 2026-12-31 (`400 session_turn_limit_exceeded`, “session history turn regression or sliding-window prefix rewrite detected; history-rewriting proxies are not supported”), and the prompt cache works again. A round whose results are missing or carry an image or a file stays structured and still counts; a history over the size made only of such rounds is sent as it is and answered 400. Measured on Xingchi on 2027-01-01, not on KeyRuo or OmniAI. `0`, `off`, `none`, `false` or `no` sends the body as the client wrote it. |
| `9R_TURN_FOLD_ORIGINS` | four origins | Comma-separated origins to add (`https://new.example` or `+https://new.example`, a relay in front of the gateway included) or remove (`-https://api.keyruo.com`). The defaults are the three Xingchi origins and KeyRuo; the auto-learn patches add an origin here when it answers `session_turn_limit_exceeded`. An origin listed here folds every long request through it, whatever model sits behind it; `9R_TURN_FOLD_ADAPT` then leaves the keys whose answer to a fold is a record unfolded. An origin is matched as an origin, so case, a trailing slash, a path or the default port do not matter; junk is ignored. |
| `9R_TURN_FOLD_WINDOW` | `80` | Model turns above which a history is folded, counted the way the gateway counts them: runs of reasoning, tool-call and assistant items across the whole request, whatever the user turns (Xingchi accepts 104 and refuses 105, KeyRuo 99 and 100). `0` or `1` switches the fold off; a value that is not a whole positive number up to 10000 is ignored. |
| `9R_TURN_FOLD_BY_ORIGIN` | — | JSON `{origin: size}`: the size of one origin, over `9R_TURN_FOLD_WINDOW`. `0` or `1` switches the fold off for that origin; a value that is not a whole positive number up to 10000 is ignored. |
| `9R_TURN_FOLD_NOTICES` | `^<(?:current_time_reminder\|command_sessions)>` | Which developer messages between tool rounds travel into the record of the round that follows them — a regular expression on the start of the text (`/pattern/flags` is accepted too; the flags `g` and `y` are dropped). Without it every round stays a turn of its own when the client puts a developer notice behind each round (Codex Desktop's time reminders): `151 turns -> 151`. A notice that does not sit right before a foldable round is never moved, and the newest notice stays a developer message. `0`, `false`, `no`, `off` or `none`: the notices stay between the records. |
| `9R_TURN_FOLD_ADAPT` | on | Before a history is folded, the fold asks a lesson table keyed `origin|model`. When the record guard refuses a reply to a request that was folded (`9R_RECORD_REPLY`), the pre-content retry sends the same request once more unfolded; served, that key is left unfolded from then on. A `session_turn_limit_exceeded` on a request the lesson left unfolded drops the lesson and sends the folded request once more. Lessons are kept in `%APPDATA%\9router-patch\turn-fold-adapt.json` (at most 255, the newest; delete a key or the file to start over). `0`, `false`, `no`, `off` or `none` folds every key again and keeps the same-body retry. |
| `9R_TURN_FOLD_ADAPT_LEARN` | on | Write lessons to that file and load them at start. `0` keeps them in the process only. |
| `9R_TURN_FOLD_ADAPT_TTL_MS` | `604800000` | How long a confirmed lesson lives (7 days); after it the next long request of that key is folded again. `0` = never expires. |
| `9R_TURN_FOLD_ADAPT_ONCE_MS` | `600000` | How long an armed lesson lives while no served request has confirmed it (10 minutes — long enough for the client's next request after a 30 s lock). |
| `9R_TURN_FOLD_ADAPT_BUDGET_MS` | `120000` | Time from the start of the request within which the two fold conditions still retry (2 minutes) — longer than the pre-content budget of the other retries (30 s for streams) because a record reply can arrive late (32.9 s on 2027-01-02). Past it the refusal stands and the lesson is taken for the next request. |
| `9R_TOOL_SCHEMA_STRIP` | `pattern` | Comma-separated JSON Schema keywords removed from `tools`/`functions` parameter schemas sent by `openai-compatible` connections to `/responses` of the listed origins. `off`, `none`, `false`, `0`, `no` or an empty value disables the patch at runtime. |
| `9R_TOOL_SCHEMA_ORIGINS` | four origins | Comma-separated origins to add to (or drop with `-`) the schema-strip origin list; the defaults are the three Xingchi origins and KeyRuo. Matched as origins (case, default port, path do not matter); junk is ignored. |
| `9R_SUBAGENT_META_STRIP` | on | Controls filtering of subagent metadata for Responses requests to configured origins. Disable with `off` to keep original metadata. Respect provider permissions and stop on refusal. |
| `9R_SUBAGENT_META_ORIGINS` | three origins | Comma-separated origins to add to (or drop with `-`) the subagent-marker strip list; the defaults are the three Xingchi origins. Matched as origins (case, default port, path do not matter); junk is ignored. |
| `9R_SUBAGENT_AFFINITY` | on | In round-robin combos, prefer the child thread’s last successful model, then the parent’s. Ordinary requests rotate as before. Set `off`, `0`, `false` or `no` to disable this preference. |
| `9R_SUBAGENT_AFFINITY_TTL_MS` | `1800000` | Idle lifetime of the in-memory combo/thread association (30 minutes). Blank, invalid or non-positive values use the default. The router keeps at most 2,048 entries across combos. |
| `9R_ENCRYPTED_CONTENT_STRIP` | on | Normalise plaintext `encrypted_content` blocks in `/responses` input into `input_text`; Codex `agent_message` can carry either plaintext or ciphertext. Ciphertext, reasoning and compaction items stay intact during normalisation. Use `off`, `none`, `false`, `0`, `no` or a blank value to disable. The retry path independently preserves agent messages. |
| `9R_TUNNEL_DETACHED` | on | Spawn the router's `cloudflared` quick tunnel detached so it survives a Patch Manager router restart (`taskkill` without `/T`) and keeps its `*.trycloudflare.com` hostname; the router reuses it on boot. `0`, `false`, `no` or `off` restores the old child-process behaviour (a restart then respawns the tunnel and its DNS waits ~8–9 min again). Read at spawn time; a router restart is needed. |
| `9R_TUNNEL_HEALTH_TIMEOUT_MS` | `600000` | How long `/api/tunnel/enable` and the boot auto-resume wait for the public tunnel alias to answer `/api/health`. TryCloudflare DNS takes ~8–9 min after a new hostname, so the old 60 s ended in `Health check timeout after 60000ms` (HTTP 500, dashboard "Tunnel created but not reachable") while the tunnel came up later. `0` checks once and fails immediately; a blank or invalid value uses the default. |
| `9R_STRIP_NUL` | on | Remove U+0000 from string values in the outgoing request body before JSON serialization. Use `0`, `false`, `no` or `off` to disable. |

The tunnel patches probe cloudflared's own metrics endpoint on `127.0.0.1:20241`–`20245` (`/ready`, `readyConnections`): `tunnel-reuse-ready` reuses a live connected tunnel instead of respawning it, and `tunnel-watchdog-readiness` restarts one that is alive but has 0 connections after two consecutive watchdog ticks (≥60 s, cooldown 120 s). These ports are not configurable.

## Client versions and origins

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_UA_CODEX` | `codex_cli_rs/0.180.0 …` | User-Agent sent on `/responses` paths of `openai-compatible` connections (any origin) and, since 2026-12-27, on every other OpenAI route of the listed origins (chat completions, models). Blank uses the number from `ua-versions.json` (see `9R_UA_AUTO`), else the fallback literal. |
| `9R_UA_CLI` | `claude-cli/2.1.358 …` | User-Agent sent on `/v1/messages` of the listed origins — every route of `anthropic-compatible` connections there. Blank uses the number from `ua-versions.json`, else the fallback literal. |
| `9R_UA_AUTO` | off | `0`, `false`, `no` or `off` forces the fallback literals. The dashboard card's switch (`auto: true` in the file) enables daily npm fetching and makes the router use `ua-versions.json`; missing/broken file defaults off. |
| `9R_UA_AUTO_REGISTRY` | `https://registry.npmjs.org` | npm registry the dashboard asks for the latest `@openai/codex` and `@anthropic-ai/claude-code` (a mirror such as `https://registry.npmmirror.com` works). |
| `9R_UA_ORIGINS` | five origins | Comma-separated origins to add to the list; `-https://agentrouter.org` drops one. The defaults are AgentRouter, the three Xingchi origins and KeyRuo. |
| `9R_UA_SKIP` | — | Origins that are never touched, on any route. |
| `9R_UA_MAP` | — | JSON `{origin: "UA"}` or `{origin: {"responses": "UA", "other": "UA"}}`: an identity of its own for one origin. |
| `9R_UA_RESPONSES_ALL` | on | `0` keeps the Codex identity on `/responses` to the listed origins only. |
| `9R_UA_OFF` | — | Any value other than `0`, `false`, `no`, `off` switches every User-Agent patch off. |

Precedence of the `9R_UA_*` variables: `9R_UA_OFF`, then `9R_UA_SKIP`, then `9R_UA_MAP`, then the defaults. Keys and list entries are matched as origins; a broken value (invalid JSON, a blank, an unparsable origin) is ignored; the helper never throws, so a bad setting leaves the request as the router built it.

## WorkBuddy

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_WB_APP_VERSION` | `5.12.5` | WorkBuddy desktop version stamped in chat (`WorkBuddy/<v> workbuddy-ai/<v> CLI/<cli>`, `X-IDE-Version`, `X-Client-Version`) and Electron billing/refresh User-Agent. |
| `9R_WB_CLI_VERSION` | `2.181.0` | WorkBuddy bundled CLI version stamped in chat User-Agent (`CLI/<cli>`). |
| `9R_WB_UA` | — | Full User-Agent override for WorkBuddy `/v2/chat/completions` requests (fill-only: caller-supplied `User-Agent` still wins). |
| `9R_WB_ELECTRON_UA` | Electron 37.10.3 UA | Full Electron User-Agent override for WorkBuddy quota (`/v2/billing/meter/get-user-resource`) and token refresh requests. |
| `9R_WB_AGENT_RUNTIME` | — | Optional default `X-Agent-Runtime` (e.g. `local-agent`) for WorkBuddy chat when the caller does not send one. |
| `9R_WB_DESKTOP_COMPAT` | off | `1` enables `x-stainless-*` (Node SDK 7.2.0, without timeout), `baggage` (`codebuddy.session_id`/`conversation_request_id`), and `X-Agent-Runtime: local-agent` on WorkBuddy chat (fill-only). |
| `9R_WB_SDK_VERSION` | `7.2.0` | `x-stainless-package-version` value when `9R_WB_DESKTOP_COMPAT=1`. |

## Background requests and Model Guard

| Variable | Default | Effect |
|----------|---------|--------|
| `9R_BLOCK_ZCODE_QUERY_SOURCES` | `project_memory_extract` | Comma-separated `x-zcode-query-source` values to reject with `400` before any provider call. Blocks ZCode background `project_memory_extract` retry loops; `off`, `false`, `no`, or empty disables the guard. |
| `9R_GUARD_PEEK_TIMEOUT_MS` | `9R_FIRST_CONTENT_TIMEOUT_MS`, else `30000` | Longest the model guard holds a stream back while it looks for the served model id. On expiry the request fails as `504 9R_FIRST_CONTENT_TIMEOUT`: the combo moves on, no account is locked, the stalled model is locked for `9R_STALL_COOLDOWN_MS`. `0` disables the deadline. See [Model guard](model-guard.md). |
| `9R_GUARD_BODY_TIMEOUT_MS` | `9R_ATTEMPT_DEADLINE_MS`, else `240000` | Same deadline for the non-stream body the model guard reads. `0` disables it. |
