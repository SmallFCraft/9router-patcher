# Model Guard

[Patch Manager](../README.md) · [Fingerprint](fingerprint.md) · [Configuration](configuration.md)

Open **Model Guard** at `/#guard` to check whether a provider reports the model you requested. Start with `monitor` to inspect mismatches before enforcing a rule. A relay can report the expected ID while serving a different model. [Fingerprint](fingerprint.md) checks answer patterns separately.

> Fingerprint blocks preserve existing manual `blocked` and `note` fields in rule metadata. Unblocking restores them, including after a dashboard reload.

## Choose a mode

| Mode | Reported ID is disallowed | No ID by the end of the inspection window |
|---|---|---|
| `off` (default) | Skip inspection | Skip inspection |
| `monitor` | Log and pass | Log and pass |
| `balanced` | Reject | Log and pass |
| `strict` | Reject | Reject without retry |

Edit settings on the dashboard. The router reads `%APPDATA%\9router-patch\model-guard.json` on every request. Changes apply to the next request without restarting. The dashboard locks writes and replaces the file atomically. A missing file uses defaults. An unreadable or malformed file also falls back to defaults and logs the same configuration warning at most once per minute.

## Configure model and provider rules

This example checks one requested model in `balanced` mode. One provider runs in `monitor` for that model. Replace the example provider ID with the last segment of its 9router dashboard URL.

```json
{
  "mode": "balanced",
  "retry": true,
  "normalize": {"date": true, "free": true, "prefix": true},
  "blocked": ["*luna*", "qwen3*"],
  "aliases": [],
  "models": ["example-pro"],
  "rules": {
    "openai-compatible-responses-1b2c3d4e-5f60-4718-9a0b-c1d2e3f4a5b6/example-pro": {
      "aliases": ["example-pro-latest"],
      "mode": "monitor"
    }
  }
}
```

- **Scope.** `models` matches the *requested* ID. An empty, missing or malformed list covers all models. Outside the list, the guard reads no frames, compares no IDs, retries nothing and writes no logs.
- **Provider.** Use the exact provider ID for all its connections or `provider-id/model-id` for one model. A bare type such as `openai-compatible-responses` cannot match a provider whose ID includes a suffix. A matching pair rule takes precedence over the provider rule. The two rules do not merge.
- **Mode.** Explicit global `off` disables all checks. Otherwise a valid mode on the selected rule wins. Without a rule mode, `auto` uses `monitor` and other requests use the global mode.
- **Reported IDs.** The requested ID and its aliases are allowed. The selected rule's `aliases` and `blocked` lists add to the global lists. A blocked pattern wins even if the ID matches the request or an alias.
- **Matching.** IDs compare case-insensitively. Exact patterns match the whole normalized ID. For example, `luna` does not match `example-luna`. By default, exact comparisons ignore a date suffix such as `-2026-12-15`, a `:free` suffix and a vendor prefix such as `vendor/`. Set `date`, `free` or `prefix` to `false` to disable that option, or set `normalize` to `false` to disable all three.
- **Wildcards.** In `models`, `aliases` and `blocked`, `*` matches any text. Patterns match from start to end. Use `*luna*` for a substring or `example-pro-*` for a prefix. Wildcards compare against the ID both before and after enabled suffix removal. Include a leading `*` to cover arbitrary vendor prefixes.

## Fingerprint blocks

A `fake` verdict through 9router offers **Chặn cặp này trong Model Guard**. Confirming writes `"blocked": ["*"]` and a Fingerprint note at the exact provider/model key. It keeps other fields such as `mode` and `aliases`. If `models` is nonempty, the dashboard also adds the requested ID when absent.

**Check the effective mode.** The action saves a rule without switching modes. The API returns effective `mode` using the global and pair-specific settings. In `off` the rule is inactive. In `monitor` it only logs. In `balanced` it rejects any reported ID but can pass a response without an ID. In `strict` a missing ID is also rejected. Inspection occurs after an upstream request has been made.

Unblocking restores the marked rule's previous `blocked` and `note` fields, or removes the rule if it had no other fields. It leaves other fields and the expanded `models` list in place. Repeating the block updates its note without replacing the saved fields.

Older blocks created without saved metadata can still be removed, but their overwritten fields cannot be recovered.

## What the router inspects

The `model-guard` patch group (orders 152–154) checks these response fields.

| Source | Fields |
|---|---|
| Headers | `x-model`, `x-model-id`, `openai-model`, `x-upstream-model`, `x-served-model` |
| JSON or event | `model`, `modelVersion`, `model_version`, `message.model`, `response.model`, `response.modelVersion`, `response.model_version` |
| Gemini | `candidates[0].modelVersion`, `candidates[0].model_version` |

The guard reads non-streaming JSON as a whole. It separates SSE, NDJSON-like and `text/plain` streams into events with LF, CRLF or CR line endings. Non-2xx responses and upstream error frames pass through unchanged.

The guard holds a stream until it sees a model ID, a content delta, an upstream error frame, 12 frames or 32 KiB, whichever comes first. Comments, keepalives and event-only frames count toward the limit. If content arrives before an ID, `balanced` passes it and continues checking later frames. `strict` rejects it.

## Errors and retries

**Mismatch before output.** With `retry` enabled, `balanced` and `strict` can resend the same request once after one second. This can incur another charge. The body must be copyable and repeatable, without `background`, `conversation`, `previous_response_id` or built-in tools. If the mismatch persists or no retry is possible, the client receives `502` with `{"error":{"code":"MODEL_MISMATCH"}}`.

A mismatch causes no further same-account retry, key lock or account rotation. A combo clears its sticky model and tries only the same model on another provider. If none remains, the request fails.

**Mismatch after output.** The router cancels the upstream and sends an in-band `event: error` with `code: MODEL_MISMATCH` or a JSON error line for NDJSON. If output is still buffered inside the commit window, the router can return `502` with the same no-lock handling.

**No usable ID.** An exhausted window, a frame over 1 MiB, a stream containing only `[DONE]` or a body over 64 MiB can leave the ID unverified. `strict` returns `502 MODEL_UNVERIFIED` without retry. `balanced` logs `MODEL_UNVERIFIED` and passes the response.

**Timeout.** [Configuration](configuration.md) covers `9R_GUARD_PEEK_TIMEOUT_MS` for the initial stream wait and `9R_GUARD_BODY_TIMEOUT_MS` for a non-streaming body read. Either deadline returns `504 9R_FIRST_CONTENT_TIMEOUT`. This includes a response-header timeout during the initial wait. The combo moves on and the stalled model on that connection enters cooldown for `9R_STALL_COOLDOWN_MS`. The account stays unlocked.

## Logs

```text
[MODEL-GUARD] <provider-id> <requested-model> MODEL_MISMATCH <reported-model>
[MODEL-GUARD] <provider-id> <requested-model> MODEL_UNVERIFIED <reason>
[MODEL-GUARD] config <problem>
```

Unsafe or overlong IDs and values starting with `sk-` are masked as `?`.
