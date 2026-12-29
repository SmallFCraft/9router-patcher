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
| `9R_STALL_COOLDOWN_MS` | `120000` | After the progress watchdog cuts a committed stream, and after either exit inside the commit window (no first content in time, or a stall after the first frame), lock that model on its provider connection for this long so the client's retry falls through to the next combo model. A blank value (spaces only) keeps the default. With no other model or account to fall through to, the retry cannot use that upstream until the lock expires. `0` disables the lock. |
| `9R_ATTEMPT_DEADLINE_MS` | `240000` | Maximum idle gap between upstream chunks; for a non-stream Responses conversion, the total read budget. `<=0` disables this cap, not the stall or progress watchdogs. |
| `9R_JSON_RETRY_BUDGET_MS` | `120000` | How long after its start a non-stream request may still be retried once on the same account after its upstream stream broke. Streaming requests keep their 30 s limit. `<=0` disables the retry. |
| `9R_ERRBODY_TIMEOUT_MS` | `8000` | Maximum time spent reading a non-2xx response body. |
| `9R_RESPONSE_HEADER_TIMEOUT_MS` | `120000` | Longest wait for the response headers of a streaming request. On expiry the request fails once and the combo moves on; the same URL is not retried. `<=0` disables it. |
| `9R_HEADER_TIMEOUT_NEXT_MODEL` | on | A `502` whose error text is `response header timeout after …ms` goes straight back to the combo: the remaining accounts of that model are not tried and no key is locked. `0`, `false`, `no` or `off` restores the account rotation of earlier releases. |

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
| `9R_XINGCHI_TURN_WINDOW` | `80` | Model turns a Responses request to Xingchi or KeyRuo may hold, counted across its whole history (Xingchi accepts 104 and refuses 105, KeyRuo 99 and 100, whatever the user turns). When there are more, the oldest turns and their tool results are not sent; the request's opening messages, its user messages and the newest turns stay. More than 80 user messages drops the oldest ones outside the opening and the newest turn. A request with at most 80 model turns is not touched. `<=1` disables the window. |
| `9R_XINGCHI_TURN_STEP` | `window/5` | How many turns the cut advances at a time. A fixed step keeps the prompt prefix identical across consecutive requests. Clamped to the window. |
| `9R_TURN_WINDOW_ORIGINS` | four origins | Comma-separated origins to add to the turn window (`https://new.example`); `-https://api.keyruo.com` drops one. The defaults are the three Xingchi origins and KeyRuo. An origin is matched as an origin, so case, a trailing slash, a path or the default port do not matter; junk is ignored. |
| `9R_TURN_WINDOW_BY_ORIGIN` | — | JSON `{origin: size}`: the window of one origin, over `9R_XINGCHI_TURN_WINDOW`. `1` or less switches the window off for that origin; a value that is not a number is ignored. |
| `9R_TOOL_SCHEMA_STRIP` | `pattern` | Comma-separated JSON Schema keywords removed from `tools`/`functions` parameter schemas sent by `openai-compatible` connections to `/responses` of the listed origins. `off`, `none`, `false`, `0`, `no` or an empty value disables the patch at runtime. |
| `9R_TOOL_SCHEMA_ORIGINS` | four origins | Comma-separated origins to add to (or drop with `-`) the schema-strip origin list; the defaults are the three Xingchi origins and KeyRuo. Matched as origins (case, default port, path do not matter); junk is ignored. |
| `9R_SUBAGENT_META_STRIP` | on | Controls filtering of subagent metadata for Responses requests to configured origins. Disable with `off` to keep original metadata. Respect provider permissions and stop on refusal. |
| `9R_SUBAGENT_META_ORIGINS` | three origins | Comma-separated origins to add to (or drop with `-`) the subagent-marker strip list; the defaults are the three Xingchi origins. Matched as origins (case, default port, path do not matter); junk is ignored. |
| `9R_STRIP_NUL` | on | Remove U+0000 from string values in the outgoing request body before JSON serialization. Use `0`, `false`, `no` or `off` to disable. |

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
