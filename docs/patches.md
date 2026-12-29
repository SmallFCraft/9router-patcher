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

148 patches in 125 groups, each measured against 9router 0.6.5. The table lists the families; every patch has its own `summary` and `why` in [`patches.toml`](../patches.toml).

| Family | What it covers | Examples |
|--------|----------------|----------|
| Streaming reliability | Close SSE after terminal events, hold output until the stream has proven itself, retry an empty pre-content stream once, propagate client cancel, bound the Responses reader | `sse-close-translate`, `empty-stream-fallback`, `precontent-retry-once`, `stream-controller-bind-client`, `responses-read-reader` |
| JSON requests | A non-stream request whose upstream stream breaks is retried once on the same account; a dropped connection locks the key for 5 s; `response.incomplete` goes back to the combo without locking a key or rotating accounts | `responses-read-classify`, `disconnect-fast-recover`, `responses-incomplete-no-rotate` |
| Response header budget | A streaming request waits at most 120 s for response headers and then fails once, without retrying the same URL; a header timeout skips the remaining accounts of that model and goes to the next combo model | `response-header-timeout`, `response-header-timeout-no-retry`, `first-content-next-model` |
| Failover and error classification | Transient upstream errors fall back with a 5 s lock instead of aborting; `413` and request-scoped failures (the generic 4xx branch, 400 `content-blocked`) never lock a key; `429` honors `Retry-After`; when one model rejects a request and another fails transiently, the retryable status is answered so the client retries | `service-error-*`, `4xx-rotate-instead-of-abort`, `payload-too-large-no-lock`, `retry-after-honor`, `combo-retryable-over-rejection` |
| Provider request limits | Keep a request inside a provider's hard limits: PatchBay receives at most the first 32 tools and at most 100 messages (system prompts plus the newest ones); Xingchi receives at most the 80 newest model turns of the whole request, whatever its user turns, and `pattern` keywords are dropped from tool parameter schemas on `/responses` (also on KeyRuo, overridable with env) — only where a schema is expected, `default` / `examples` / `const` / `enum` / `dependentRequired` hold data and stay whole; a request the provider cannot accept never locks the key | `tools-cap-patchbay`, `turn-window-xingchi`, `responses-tool-schema-strip`, `payload-too-large-no-lock` |
| Model guard | [Model Guard](model-guard.md) compares reported IDs against policy. Enforcement depends on the selected mode | `model-guard`, `model-guard-stop`, `model-guard-combo` |
| Request and tool shaping | Hoist `role:"system"` to top-level `system`, merge split `tool_result` blocks, strip tool-name prefixes, floor `max_tokens`, remove embedded NUL characters | `claude-system-hoist`, `claude-tool-result-canonicalize`, `max-tokens-floor`, `strip-nul-from-request-body` |
| Reasoning and thinking | Keep client thinking as `reasoning_content`, replay reasoning text, count reasoning as content | `claude-thinking-to-reasoning-content`, `responses-reasoning-text-*`, `peek-evidence-*` |
| Usage and logging | Fresh-token prompt accounting, compact console lines, per-client attribution and parallel request counts | `usage-fresh-prompt-*`, `log-*`, `topology-parallel-requests`, `traffic-client-label`, `traffic-client-counts` |
| Client identity | Forward the caller's real User-Agent; declare a CLI client only for endpoints that require one | `ua-*`, `transport-cli-ua-*`, `compatible-test-connection-url` |
| WorkBuddy provider | Registration, OAuth device consent, polling, token refresh, quota, tool choice | `workbuddy-*` |
| Proxy pools and relays | Deploy metadata per host, remote teardown on delete, credential redaction, header filtering, tunnel errors | `proxy-pool-*`, `relay-*`, `tunnel-registration-status` |
| Model discovery | De-duplication of suggested models | `provider-*-dedupe` |
| Platform and misc | Connect timeout, MCP spawn on Windows, background token-refresh guard | `connect-timeout-180s`, `mcp-spawn-*`, `bg-token-refresh-flag-guard` |

## Stream watchdog

The following timings are defaults. See [configuration](configuration.md) for overrides.

- **First content** — meaningful text, thinking or tool output must arrive within 30 s. Heartbeats and empty deltas do not count. On timeout the router returns `504` and advances to the next combo model; accounts are not rotated.
- **Commit window** — nothing is forwarded until the stream has produced 16 KiB of text, thinking or tool frames (`9R_STREAM_COMMIT_BYTES`) or a terminal frame. Inside the window the same 240 s budget applies: a stall returns `504` and a dropped connection fails the attempt, and because nothing has been sent the combo moves on to the next model without the client seeing an error.
- **Progress** — once output is committed, a 240 s semantic idle budget resets on meaningful output, so a long but progressing stream is not cut by its total duration. When it expires, the error is `stream idle timeout: no content progress for …` (name `ModelStreamIdleTimeoutError`) so clients such as ZCode classify it as a retryable provider timeout, and the stalled model is locked on its connection for `9R_STALL_COOLDOWN_MS` so the retry falls through to the next combo model.
- **Locks before commit** — the exits inside the commit window take the same lock: no first content in time, a stream that goes quiet after its first frame, and the model guard's wait for a frame that names the model. All return `504 9R_FIRST_CONTENT_TIMEOUT`, which the combo answers by moving to the next model, and lock the stalled model on its connection for `9R_STALL_COOLDOWN_MS`, so a later request of the same session does not land on the same stuck upstream straight away.
- **Terminal drain** — OpenAI `finish_reason`, Claude `message_delta.stop_reason`, Responses terminal events and `[DONE]` open a fixed 5 s window for usage and transport close. A tool call alone is not completion.
- **No replay** — output already committed to the client is never replayed through combo fallback. A stream that stalls or drops after the commit window therefore still ends as an error for the client.
- **Client cancel** — a disconnected client (`499`) stops the combo immediately and is logged as `ABORTED`, not as an upstream error.
- **Idle diagnostics** — when the idle budget expires, one `STREAM_IDLE` line reports raw upstream chunks / bytes and converted output chunks / bytes for that request.
- **Encrypted reasoning** — a rejected encrypted-reasoning item permits at most one cleaned retry on the same account. Encrypted reasoning and dependent function-call IDs are removed while plain reasoning, tool-call data and the caller's original body are preserved. An unfixable or repeated rejection returns directly without locking or rotating accounts.
- **JSON requests** — the router asks the provider for SSE and assembles a non-stream answer itself, so nothing reaches the client before the whole response is read. When that read breaks (a reset connection, a stream that ends before completion, an upstream failure event) the request is retried once on the same account inside `9R_JSON_RETRY_BUDGET_MS`; a dropped connection then locks the key for 5 s instead of 30 s. A `response.incomplete` is a property of the request, not of the key: it is neither retried nor sent to the other accounts of the same model. The failure line carries the upstream's frame, byte and content counts.

First-event logs record kind, elapsed time and provider / model, never prompt or thinking text.
