# Model fingerprint

[Patch Manager](../README.md) · [Model Guard](model-guard.md) · [Configuration](configuration.md)

Open **Fingerprint** at `/#fingerprint` to compare a model's answers with a reference bank. Opening the tab loads the local model list and latest result. Starting a check sends **three potentially billable samples per round**. Retries can add charges. A match is statistical evidence, never proof of a model's identity.

> Blocking preserves any existing manual `blocked` patterns and `note` in rule metadata. Unblocking restores those fields, including after the dashboard reloads.

## Choose a source

| | **Qua 9router** | **API tùy chỉnh** |
|---|---|---|
| Destination | Local 9router, which forwards requests to the provider | Directly to the public HTTPS host you enter |
| Key | First enabled, unexpired client key without model restrictions from `GET /api/keys` | API key currently in the form |
| Model Guard | Applies according to router settings | Bypassed |
| Automatic sample retries | Initial check only, one retry by default | None |

**Qua 9router** posts to `/v1/responses`, `/v1/chat/completions` or `/v1/messages` with the router's usual User-Agent patches. By default `x-9router-token-saver: off` disables Ponytail and Caveman for the request. REA Allow and Custom Prompt can still add a system prompt. The result flags these settings because they may affect the comparison. Upstream errors can leave the router connection marked `unavailable` until the next successful request.

**API tùy chỉnh** lets you check a provider before adding it to 9router. Enter the base URL and API key, choose an endpoint and either enter a model ID or load the list from `/models` under the configured API prefix. Loading that list also contacts the host. Private and local addresses and redirects are rejected. The server clears the key when the job finishes. The form clears it when you switch sources or leave Fingerprint.

For direct requests, Messages uses the Claude Code setting. Chat Completions and Responses use Codex CLI. The same protocol selection applies to `/models`. Each list request, sample and manual retry reads the patcher's [User-Agent settings](configuration.md) in this order.

1. `9R_UA_OFF` and `9R_UA_SKIP`
2. `9R_FP_CLIENT_UA`
3. `9R_UA_MAP`
4. Client-specific override
5. Configured or fallback version

The router's origin list applies only to requests through 9router.

## Stop or retry

One check runs at a time with sequential requests. **Dừng** cancels it. A refusal (`401`, `402`, `403`, `429` or `client_not_allowed`) or a Model Guard block ends the run immediately. Refusal, blocking and cancellation disable manual retries.

During the initial router check, a 5xx, 408, dropped connection, silence or empty answer can trigger up to `9R_FP_RETRIES` resends after the router's suggested delay. For example, one round with the default limit can send six sample requests to 9router if all three need a retry. The router's own upstream retry rules apply separately.

On the latest completed check, **Thử lại mẫu** replaces one failed or rejected sample with one new request in the selected language. **Chạy lại vòng** replaces all three samples in that round. Other answers stay in place. Both actions can incur charges and use the original reference bank. Direct retries require the original destination and protocol and use the current form key.

## Read the result

Each Dubias challenge asks for 292–332 random integers between 1 and 355 in one of 11 languages. Each of the three requests uses a different count. Fingerprint adds no system prompt. The scorer evaluates all three answers together.

| Verdict | Meaning |
|---|---|
| `real` | The requested model ranks first and reaches the confidence threshold. |
| `fake` | Another model ranks first and reaches the threshold. A reported ID alone cannot cause this verdict. |
| `unsure` | Confidence is insufficient or rounds disagree. With only one or two usable answers, a partial ranking gives the nearest match without confidence. |
| `unlisted` | The bank lacks a fingerprint for the requested model. |
| `not_model` | The numbers follow a programmatic pattern. |
| `unscorable` | The scorer could not produce a usable ranking. |
| `blocked` | A refusal or Model Guard block stopped the check without a score. |

If both `real` and `fake` occur, the overall result is `unsure`. If only one occurs, the strongest round with that verdict wins. Otherwise the first round determines the summary.

The dial counts received samples during a run, then shows confidence for the closest match and its name. A different selected model's score appears separately when available. Missing scores stay blank. Compact layouts and browsers without WebGL show the fingerprint icon.

Checks work with Model Guard off. Only a `fake` result **through 9router** offers **Chặn cặp này trong Model Guard**. Review the [rule changes and enforcement modes](model-guard.md#fingerprint-blocks) before confirming.

## Scorer and reference bank

Scoring requires **Node 22 or newer** on `PATH`. [fingerprint.py](../fingerprint.py) generates the challenges used by lm.ikale.io, drawing from [languages.json](../assets/fingerprint/languages.json). [score.mjs](../assets/fingerprint/score.mjs) runs the MIT-licensed `lmfpd` scorer in Node.

On first use the patcher downloads the pinned package to `%APPDATA%\9router-patch\fingerprint\`, verifies its SHA-256 and reads only the listed archive members. After installation, the running patcher checks npm every 24 hours. **Kiểm tra cập nhật** checks immediately. These updates send no model requests.

The patcher verifies the npm SHA-512 digest and tests the two data files with synthetic samples and the pinned scorer before switching banks while idle. **Khôi phục bản trước** restores the previous bank and skips the reverted release until a manual check or a newer release. A custom package pin disables bank updates.

## Environment variables

After changing these variables, exit the patcher from the tray and start it again.

| Variable | Default | Effect |
|---|---|---|
| `9R_FP_THRESHOLD` | `0.75` | Confidence needed for `real` or `fake` (0.5–0.99). |
| `9R_FP_MAX_ROUNDS` | `5` | Maximum rounds per run (1–10). |
| `9R_FP_TIMEOUT_MS` | `150000` | Maximum silence per sample in milliseconds. |
| `9R_FP_TOTAL_MS` | `300000` | Maximum duration per sample in milliseconds. |
| `9R_FP_MAX_CHARS` | `200000` | Maximum answer length kept. |
| `9R_FP_CLIENT_UA` | Blank | Optional User-Agent override. Blank uses protocol selection for direct requests and router-managed selection through 9router. |
| `9R_FP_KEEP_REWRITE` | `0` | `1` keeps configured Ponytail and Caveman rewrites through 9router. |
| `9R_FP_RETRIES` | `1` | Automatic resends per transiently failed sample through 9router (0–3). Zero disables them. |
| `9R_FP_PACKAGE_URL`, `9R_FP_PACKAGE_SHA256` | Built-in pin | Supply both an HTTPS URL and a 64-digit hexadecimal SHA-256. Missing or malformed settings use the built-in pin. A download with a mismatched digest is rejected. |
