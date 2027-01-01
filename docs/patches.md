# Patch catalogue and engine

[README](../README.md) · [Dashboard](dashboard.md) · [Configuration](configuration.md) · [Testing](testing.md)

The [catalogue](../patches.toml) targets 9router **0.6.5**. You can apply individual groups or the entire catalogue from **Bản vá**. A group is the smallest reversible unit. For example, three pending patches in two groups require at most two group actions.

## Before you write

Check the installed version, review the affected groups and wait for active requests to finish. A successful patch can restart the router. The engine saves its backup outside the application directory, under [the backup root](configuration.md#files-and-backups).

| Scan state | Next step |
| --- | --- |
| `clean` | The original bytes are present. Apply the group if you want the change. |
| `applied` | The replacement is present. Revert the group to restore the original code. |
| `partial` | Inspect the group members. Avoid editing installed chunks by hand. |
| `dead-anchor` | Check the version and [diagnose the anchor](#diagnose-an-anchor) before writing. |

## Engine API

Use a [scratch installation](testing.md) for development. Scanning reads the build selected by `engine.build_dir()`.

```python
import engine

patches = engine.load_patches(engine.PATCHES_FILE)
build = engine.build_dir()
states = engine.scan(build, patches)
```

The following operations **write to the selected build**. Run only the operation you intend.

| Operation | Python |
| --- | --- |
| Apply a patch and its group | `engine.apply(build, patches, ids=["empty-stream-fallback"])` |
| Revert a group | `engine.revert(build, patches, group="sse-hang")` |
| Revert all active groups | `engine.revert(build, patches, group=None)` |

Apply expands IDs to whole groups, migrates earlier payload revisions in memory and checks the selected anchors before writing. Migration can also update previously installed statements outside the selection. The engine takes a snapshot, writes the changed files and runs `node --check` on each. If writing or verification fails, it rolls back the changes.

After using the API on a running installation, `updater.restart_router_stack_if_up()` reloads the router and verifies that the process changed. It leaves Headroom running. The dashboard handles this step for you.

## Diagnose an anchor

A patch depends on a byte sequence called an anchor. After an upstream update the minifier can change names even when behavior stays the same. Use the read-only locator on an unpacked build.

```powershell
python -m engine locate upstream-claude-sse-passthrough --build path/to/app/.next-cli-build
```

The command reports matching tokens, a file offset and a short excerpt when available. Review excerpts before sharing them.

| Verdict | Meaning | What to do |
|---------|---------|------------|
| `applied` | The replacement is already present | Nothing |
| `rename-likely` | Most tokens still occur together. The minifier may have renamed identifiers | Remap `find` **and** `replace` together, never `find` alone |
| `fixed-likely` | The tokens are gone or scattered; upstream changed or deleted that code path | The patch is probably obsolete |
| `unknown` | The anchor is too short to yield probe tokens | Read the raw `find` by eye |

Use `--all` in place of a patch ID to inspect the whole catalogue. Use `--latest` instead of `--build` to download and unpack the latest registry tarball in a temporary directory. The locator never edits the catalogue. Exit code `0` means applied or likely remappable, `1` means at least one result needs review and `2` indicates a usage or operational error.

## Authoring rules

Each `[[patch]]` record pairs a byte-exact `find` with its `replace`, a stable ID and an explicit `order`. The dashboard shows the summary and hides the payload.

- Group dependent patches in the same file. Use `defines` for a base patch that must apply first and revert last.
- Prefix injected identifiers with `$` to avoid collisions with minified names.
- Remap both sides together. A stale replacement can pass syntax checks and fail at runtime.
- When revising an existing payload, handle its old bytes in `engine._MIGRATIONS`. Verify both a pristine and a previously patched scratch build. See [authoring rules](../CLAUDE.md#patch-authoring-rules).

## Patch families

171 patches in 138 groups, each measured against 9router 0.6.5. The table lists the families; every patch has its own `summary` and `why` in [`patches.toml`](../patches.toml).

| Family | What it covers | Examples |
|--------|----------------|----------|
| Streaming reliability | Close SSE after terminal events, hold output until the stream has proven itself, retry an empty pre-content stream once, propagate client cancel, bound the Responses reader, and emit valid terminal tool items | `sse-close-translate`, `empty-stream-fallback`, `precontent-retry-once`, `stream-controller-bind-client`, `responses-read-reader`, `responses-tool-call-status` |
| Tool-call stream integrity | Buffer OpenAI tool deltas per index, validate the complete arguments against the declared schema, and only recover a missing finish marker at literal `[DONE]`; malformed or unclean streams fail before commit | `tool-finish-recovery-context`, `tool-finish-recovery`, `tool-integrity-guard` |
| JSON requests | A non-stream request whose upstream stream breaks is retried once on the same account; a dropped connection locks the key for 5 s; `response.incomplete` goes back to the combo without locking a key or rotating accounts | `responses-read-classify`, `disconnect-fast-recover`, `responses-incomplete-no-rotate` |
| Response header budget | A streaming request waits at most 120 s for response headers and then fails once, without retrying the same URL; a header timeout skips the remaining accounts of that model and goes to the next combo model | `response-header-timeout`, `response-header-timeout-no-retry`, `first-content-next-model` |
| Failover and error classification | Transient upstream errors fall back with a 5 s lock instead of aborting; `413` and request-scoped failures (the generic 4xx branch, 400 `content-blocked`) never lock a key; `429` honors `Retry-After`; when one model rejects a request and another fails transiently, the retryable status is answered so the client retries | `service-error-*`, `4xx-rotate-instead-of-abort`, `payload-too-large-no-lock`, `retry-after-honor`, `combo-retryable-over-rejection` |
| Provider request limits | Keep a request inside a provider's hard limits: PatchBay receives at most the first 32 tools and at most 100 messages (system prompts plus the newest ones); a Responses request to Xingchi or KeyRuo over the size of its origin has each tool round folded into one assistant text message — the history only grows, which is what the gateway accepts since it started refusing trimmed histories on 2026-12-31 — and a round that cannot fold (a missing result, an image, a file) is sent as it is, whatever the count; an origin that answers `session_turn_limit_exceeded` is learned; `pattern` keywords are dropped from tool parameter schemas on `/responses` (also on KeyRuo, overridable with env) — only where a schema is expected, `default` / `examples` / `const` / `enum` / `dependentRequired` hold data and stay whole; a request the provider cannot accept never locks the key | `tools-cap-patchbay`, `turn-fold-tool-history`, `turn-fold-auto-learn-save`, `turn-fold-auto-learn-load`, `responses-tool-schema-strip`, `payload-too-large-no-lock` |
| Model guard | [Model Guard](model-guard.md) compares reported IDs against policy. Enforcement depends on the selected mode | `model-guard`, `model-guard-stop`, `model-guard-combo` |
| Request and tool shaping | Hoist `role:"system"` to top-level `system`, merge split `tool_result` blocks, strip tool-name prefixes, floor `max_tokens`, remove embedded NUL characters, convert plaintext `encrypted_content` blocks to `input_text` on `/responses`, scrub Xingchi subagent markers | `claude-system-hoist`, `claude-tool-result-canonicalize`, `max-tokens-floor`, `strip-nul-from-request-body`, `responses-encrypted-content-plaintext-strip`, `subagent-metadata-strip` |
| Reasoning and thinking | Keep client thinking as `reasoning_content`, replay reasoning text, count reasoning as content | `claude-thinking-to-reasoning-content`, `responses-reasoning-text-*`, `peek-evidence-*` |
| Request latency | [Opt-in timings](configuration.md#request-latency) for each base-executor attempt, including the stream guard decision. Enable both groups; either can be reverted independently. | `request-latency`, `request-latency-transport` |
| Usage and logging | Fresh-token prompt accounting, compact console lines, per-client attribution and parallel request counts; on non-stream requests to a Responses upstream the OpenAI-style cache count (`usage.input_tokens_details.cached_tokens`) reaches usageHistory, the cost, the DONE line and the chat usage handed to the client | `usage-fresh-prompt-*`, `usage-normalizer-openai-cached`, `responses-json-usage-openai-cached`, `log-*`, `topology-parallel-requests`, `traffic-client-label`, `traffic-client-counts` |
| Client identity | Forward the caller's real User-Agent; declare a CLI client only for endpoints that require one | `ua-*`, `transport-cli-ua-*`, `compatible-test-connection-url` |
| WorkBuddy provider | Registration, OAuth device consent, polling, token refresh, quota, tool choice | `workbuddy-*` |
| Proxy pools and relays | Deploy metadata per host, remote teardown on delete, credential redaction, header filtering, tunnel errors | `proxy-pool-*`, `relay-*`, `tunnel-registration-status` |
| Codex subagents | Preserve `agent_message` on retry. For round-robin Responses requests, remember the model that served each thread and prefer the child’s own model, then its parent’s, before capability ranking. | `combo-subagent-affinity`, `combo-subagent-commit`, `combo-subagent-json`, `precontent-retry-once` |
| Cloudflare quick tunnel | Keep the tunnel hostname across router restarts (detached spawn), reuse a connected `cloudflared` instead of respawning while DNS is pending, wait up to 10 min for the alias, restart an alive-but-disconnected tunnel from the watchdog | `tunnel-detached-spawn`, `tunnel-reuse-ready`, `tunnel-health-timeout`, `tunnel-watchdog-readiness` |
| Model discovery | De-duplication of suggested models | `provider-*-dedupe` |
| Platform and misc | Connect timeout, MCP spawn on Windows, background token-refresh guard | `connect-timeout-180s`, `mcp-spawn-*`, `bg-token-refresh-flag-guard` |

## Stream watchdog

The following timings are defaults. See [configuration](configuration.md) for overrides.

- **First content** — meaningful text, thinking or tool output must arrive within 30 s. Heartbeats and empty deltas do not count. On timeout the router returns `504` and advances to the next combo model; accounts are not rotated.
- **Commit window** — nothing is forwarded until the stream has produced 16 KiB of text, thinking or tool frames (`9R_STREAM_COMMIT_BYTES`) or a terminal frame. Inside the window the same 240 s budget applies: a stall returns `504` and a dropped connection fails the attempt, and because nothing has been sent the combo moves on to the next model without the client seeing an error.
- **Progress** — once output is committed, a 240 s semantic idle budget resets on meaningful output, so a long but progressing stream is not cut by its total duration. When it expires, the error is `stream idle timeout: no content progress for …` (name `ModelStreamIdleTimeoutError`) so clients such as ZCode classify it as a retryable provider timeout, and the stalled model is locked on its connection for `9R_STALL_COOLDOWN_MS` so the retry falls through to the next combo model.
- **Locks before commit** — the exits inside the commit window take the same lock: no first content in time, a stream that goes quiet after its first frame, and the model guard's wait for a frame that names the model. All return `504 9R_FIRST_CONTENT_TIMEOUT`, which the combo answers by moving to the next model, and lock the stalled model on its connection for `9R_STALL_COOLDOWN_MS`, so a later request of the same session does not land on the same stuck upstream straight away.
- **Record guard** — a reply to a request whose history carries fold records (`turn-fold-tool-history`, or a relay's records of the same kind) and that offered tools (a top-level `tools` or `functions` array, tools declared inside the history as `additional_tools` items (how Codex Desktop 0.180 sends them), or a conversation that already used tools) has its message text read line by line before it is forwarded (Responses output text and message snapshots, chat, Claude and Gemini text; every message starts on a fresh line): a line that opens like a record (`[tool call … id=…]`, `[tool result id=…]`, `[thought]`, `Saved transcript of an earlier tool round`, `Call … (id …):`) — inside a code fence too — fails the attempt as `502 9R_RECORD_REPLY`. The same account is tried once more (`precontent-retry-once`) — unfolded when the fold had folded the request for its origin and model, see **Fold adaptation** below —, then the combo moves to the next model. Thinking frames and the reasoning's own text are held back until the first message text or tool frame for at most `9R_RECORD_GUARD_HOLD_MS`, so a record written after reasoning is still inside the commit window; once the stream is committed the record is not delivered and the stream fails with the same reason. `9R_RECORD_GUARD=off` restores forwarding replies unread.
- **Terminal drain** — OpenAI `finish_reason`, Claude `message_delta.stop_reason`, Responses terminal events and `[DONE]` open a fixed 5 s window for usage and transport close. A tool call alone is not completion.
- **No replay** — output already committed to the client is never replayed through combo fallback. A stream that stalls or drops after the commit window therefore still ends as an error for the client.
- **Client cancel** — a disconnected client (`499`) stops the combo immediately and is logged as `ABORTED`, not as an upstream error.
- **Client cancel through a combo** — after its empty peek the combo handler wraps the executor's stream, and that wrapper's `cancel` now handles the promise of `reader.cancel()` (`combo-peek-cancel-catch`). Before, a client that dropped its connection after `response.completed` (Codex, while the 5 s terminal drain was still waiting for the upstream) left `⨯ unhandledRejection: ResponseAborted` on the console after nearly every tool round; the response itself was complete.
- **Idle diagnostics** — when the idle budget expires, one `STREAM_IDLE` line reports raw upstream chunks / bytes and converted output chunks / bytes for that request.
- **Subagent handoff** — the only instruction may be the encrypted part of a `NEW_TASK` item. The retry filter preserves every `agent_message`, even when it removes reasoning. If there is nothing else to remove, the router returns the rejection to the combo rather than sending the task header alone. Round-robin Responses requests use `thread_id` or `prompt_cache_key` and parent thread metadata to look up an eligible model. With no match, the usual selection applies. `SUBAGENT` log lines report task presence, route decisions and encrypted rejections without task text or thread IDs. A route match cannot guarantee that an upstream can interpret another provider’s encrypted content.
- **Encrypted reasoning** — a rejected encrypted-reasoning item permits at most one cleaned retry on the same account. Encrypted reasoning and dependent function-call IDs are removed while plain reasoning, tool-call data and the caller's original body are preserved. An unfixable or repeated rejection returns directly without locking or rotating accounts. On `/responses`, plaintext `encrypted_content` blocks (Codex `agent_message` history) are converted to `input_text` before sending (`responses-encrypted-content-plaintext-strip`, `9R_ENCRYPTED_CONTENT_STRIP`); ciphertext, reasoning and compaction items stay intact.
- **Session binding and output limit** — the same one-shot pre-content retry recovers two more refusals before anything reaches the client. (1) `session_binding_invalidated` (AgentRouter, 30013): a follow-up that replays the reasoning the gateway issued is refused when the request has no session id — every ZCode turn, measured 2027-01-01 — and is resent once with a fresh `prompt_cache_key`; on origins that asked for it a stable id per client session is attached from the start (learned origin or `9R_SESSION_BINDING_ORIGINS`). (2) A context-length refusal that names the requested output (exosai counts `max_output_tokens` against a window of about 128 Ki) is resent once with the output limit capped at `9R_OUTPUT_LIMIT_RETRY_MAX`, and that origin and model are capped from then on in the process. Both wait the same 1 s, honour client cancel, keep the history intact, remember what they learned only when the recovered request succeeded, and return the gateway's answer to the combo when the recovery does not help. See `9R_SESSION_BINDING*` and `9R_OUTPUT_LIMIT_RETRY*`.
- **Fold adaptation** — whether a history is folded is decided per origin **and model**, from the upstream's own answers, never from an address in a config. A relay origin learned for the fold (UnoRelay at `127.0.0.1:21128`) made the router fold every long request that passed through it, whatever model sat behind it; AgentRouter's model answered some of those by writing its next tool call as text in the record's bracket form, the record guard refused (502), the key was locked for 30 s and Codex retried every second (2027-01-01 23:15–23:17 and 2027-01-02 01:12:39 — while the previous request of the same thread, folded alike, was served: the relay had sent that one to another upstream). Now when the guard refuses a request that *this* attempt folded, the pre-content retry sends the same request once more **unfolded**; served, the lesson is kept for origin|model (`%APPDATA%\9router-patch\turn-fold-adapt.json`, `9R_TURN_FOLD_ADAPT_TTL_MS`) and the fold leaves that key unfolded from then on — no failing attempt, no lock. A `session_turn_limit_exceeded` on a request the lesson left unfolded drops the lesson and sends the folded request once more, as before. The two conditions have their own budget (`9R_TURN_FOLD_ADAPT_BUDGET_MS`, 120 s: the record of 01:12:39 came 32.9 s after the start, past the 30 s pre-content budget, so r5 sent nothing again); past it the refusal stands and the lesson is still taken for the next request. `9R_TURN_FOLD_ADAPT=0` restores the behaviour of r5, `9R_TURN_FOLD_ADAPT_LEARN=0` keeps lessons in the process only. Behind a relay the router sees origin|model, not the upstream the relay picks: a key that holds an upstream that imitates records and another that counts turns flips its lesson each time (every request still ends served, with up to two extra attempts) — one provider per upstream in 9router gives each its own lesson. Console lines: `[FOLD-ADAPT] … retrying once in 1000ms unfolded`, `[FOLD-ADAPT] learned …`, `[FOLD-ADAPT] forgot …`, `[FOLD-ADAPT] no retry on …`, `[TURN-FOLD] left unfolded: …`.
- **Notices between rounds** — Codex Desktop puts a developer message after nearly every tool round in some threads (`<current_time_reminder>It is … UTC.</current_time_reminder>`, at times `<command_sessions>…</command_sessions>`). The fold turned each round into one assistant message, but a developer message ends a run of model turns, so no two records were ever adjacent: `[TURN-FOLD] 151 turns -> 151 | 146 rounds folded`, and the gateway refused the request as over its limit (thread of 2027-01-02 01:58, Xingchi behind UnoRelay). Since r3 a notice that sits right before a round that folds travels into **that** round's record, after its results (`\n[developer]\n<text>`, one block per notice, in their order); a notice that precedes anything else — a user message, a final answer, a round that cannot fold, the end of the history — stays where it is, the same object. Nothing is dropped; a record once sent never changes (the notice goes into the next round, never into the previous one); the newest notice stays the developer message the client wrote; a record still opens with `[thought]` or `[tool call `, so the reply-side guards know it. The log line ends with `| N notices folded`. `9R_TURN_FOLD_NOTICES` is the regular expression that decides which developer messages count (default: the two tags above; `off` = the fold of r2). **A session the gateway has already seen in the old form** (records with the notices between them) is a rewritten history for it: it keeps refusing that session — with the rewrite sentence now — until it forgets the old form (hours idle) or the client compacts; a new session is stable from its first fold.
- **JSON requests** — the router asks the provider for SSE and assembles a non-stream answer itself, so nothing reaches the client before the whole response is read. When that read breaks (a reset connection, a stream that ends before completion, an upstream failure event) the request is retried once on the same account inside `9R_JSON_RETRY_BUDGET_MS`; a dropped connection then locks the key for 5 s instead of 30 s. A `response.incomplete` is a property of the request, not of the key: it is neither retried nor sent to the other accounts of the same model. The failure line carries the upstream's frame, byte and content counts.

First-event logs record kind, elapsed time and provider / model, never prompt or thinking text.
