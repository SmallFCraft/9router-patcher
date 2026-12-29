# 9router Patch Manager — Operating Rules

Authoritative rules live in [CLAUDE.md](CLAUDE.md). Read it first; this file is only the quick pointer.

## Quick Reference

- **Test Suite**: Historical verified results are for 9router 0.6.1 only (2026-12-13): 628 passed, 4 skipped on a scratch copy carrying the 2.2.27.2 catalogue, with one known scratch-plugin artifact; 630 passed / 4 skipped was an expectation, not a direct measurement. 9router 0.6.5 scratch (2026-12-26, Patch Manager 2.2.28.6 catalogue): **709 passed, 6 skipped, 1 deselected** with a scratch plugin on both a fresh pristine apply and a migrated copy of the installed build (identical apart from line endings in one dashboard chunk the installed build carries with CRLF; 664 passed before the fingerprint card's tests), excluding `tests/test_e2e_binary.py`; `tests/test_launch_source.py` without the plugin: **15 passed**; a booted copy of the migrated build against a fake loopback upstream: **26/26 checks**; the fingerprint card end to end on a copy of the patched router with a fake upstream replaying stored answers: **30/30 checks**. 9router 0.6.5 scratch (2026-12-27, working tree with the AgentRouter failover and lock-hygiene catalogue and `combo-retryable-over-rejection` — 144 patches, applied to the live install on 2026-12-27 at 18:53; the dashboard exe was rebuilt from the same tree at 18:57): **733 passed, 7 skipped, 1 deselected** on both trees, and a booted copy of the migrated build beside a copy of the installed build and a copy started with `9R_REQUEST_SCOPED_NO_LOCK=0`, all against a fake loopback upstream: **102/102 checks**; four more booted copies for the combo's final answer (the installed build, the migrated build, `9R_COMBO_RETRY_OVER_REJECT=0`, `9R_COMBO_RETRY_WINDOW_MS=1200`) against a fake upstream whose second combo model answers `413 request_too_large`: **44/44 checks** — the installed build answers 413 where the migrated build answers 503/502, and the same request is served 4.6 s later. 9router 0.6.5 scratch (2026-12-24, Patch Manager 2.2.28.5): **642 passed, 6 skipped, 1 deselected** with `n9r_scratch`, excluding `tests/test_e2e_binary.py`. The plugin replaces `engine.install_dir`, so the executable lookup test fails under it. Run `tests/test_launch_source.py` separately without the plugin: **15 passed**, including that test. 9router 0.6.3 scratch (2026-12-16, Patch Manager 2.2.28): **634 passed, 4 skipped, 1 deselected** with `n9r_scratch`, excluding `tests/test_e2e_binary.py`. The plugin replaces `engine.install_dir`, so the executable lookup test fails under it. Run `tests/test_launch_source.py` separately without the plugin: **15 passed**, including that test. `tests/test_e2e_binary.py` only runs when port 20129 is free, and then boots `dist\9router-patch.exe` — its boot doctor applies pending patches to the real install and restarts the router, so never leave a freshly built exe in `dist/` with unapplied patches and then run the suite.
- **External executables**: resolve node/npm with `app_paths.which_on_path()`, never `shutil.which` (on Windows it searches the working directory first — the exe's own folder when double-clicked).
- **Engine Tests**: Historical 0.6.1 baseline only (140 passed, 1 skipped before migration; 140 passed, 2 skipped after migration). 0.6.3 scratch (`test_engine.py` + `test_engine_enc.py`): **145 passed, 2 skipped**.
- **Provider rules are environment variables**: the User-Agent statements and the turn window read `9R_UA_*` and `9R_TURN_WINDOW_*` on every request (see [configuration](docs/configuration.md)); a changed gateway rule is a variable and a restart, not a release. Change a payload's shape only when the rule itself changes.
- **Never probe a provider with other client identities or bulk sampling**: a `client_not_allowed` means stop for that provider; on 2026-12-13 the user's KeyRuo account was deactivated (`401 USER_INACTIVE`) during fingerprint sampling after mismatched-UA probes. Verify patches offline (unit tests, scratch copy, the real pipeline with the network blocked and a fake key) and ask before any live request.
- **Model fingerprint** ([guide](docs/fingerprint.md), /#fingerprint) compares response patterns using the Dubias challenge and lmfpd. The default mode uses 9router's client key in-process. The user can explicitly select a direct custom HTTPS API in the UI. For agent checks, stay offline, never probe providers directly or change identities. Any live sampling needs explicit user approval for the route and number of rounds. Each round requests three samples and transient retries can cost extra. A refusal (401/402/403/429, client_not_allowed) or Model Guard block ends the run.
- **Autostart**: `shell:startup\9router-patch.vbs` (wscript ẩn); không dùng Run key / schtasks (xem [CLAUDE.md](CLAUDE.md))
- **Build Executable**: `python build_app.py` -> `dist\9router-patch.exe` (see [build and release](docs/build-and-release.md))
- **Dashboard Port**: `127.0.0.1:20129` (local-only, CSRF-guarded)
- **GitNexus Repo**: `--repo 9router-patcher` on every call (16 repos indexed; bare tool names `impact`/`context`/`query`/`detect_changes` — never `gitnexus_*` prefix. CLI: prefer `npx gitnexus` / explicit `node E:\Apps\npm-global\node_modules\gitnexus\dist\cli\index.js`; PATH `gitnexus.CMD` is stale 1.6.4-rc.48)
- **Patches**: `patches.toml` single source (148 patches, 125 groups; target 9router 0.6.5).
<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **9router-patcher** (1741 symbols, 5061 relationships, 153 execution flows).

> Index stale? Run `node .gitnexus/run.cjs analyze --index-only` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? Bootstrap with `npx`, `bunx`, or `pnpm dlx` — e.g. `bunx gitnexus@latest analyze` (npm 11 npx crash; #1939).

## Always Do

- **MUST run impact before editing.** Use `impact({target: "symbolName", direction: "upstream"})` or `node .gitnexus/run.cjs impact "symbolName" --direction upstream --repo .`; report callers, processes, and risk. Never substitute grep for graph analysis.
- **MUST analyze graph changes before committing.** Use `detect_changes({scope: "all"})` (MCP) or `node .gitnexus/run.cjs detect-changes --scope all --repo .` (CLI fallback). `partial: true` or `truncated: true` is not a clean check — a zero means unseen, not unaffected; re-run it. For regression review: `detect_changes({scope: "compare", base_ref: "main"})` or `node .gitnexus/run.cjs detect-changes --scope compare --base-ref "main" --repo .`.
- MUST warn on HIGH/CRITICAL `risk` pre-edit; never use `riskSharedAxes` to waive a HIGH/CRITICAL `risk` warning. Compare File/symbol: MCP File omits axes; Graph-RAG expands File.
- **MUST treat `risk: UNKNOWN` as unresolved, not as low.** An empty caller set is not evidence the symbol is unused — it can also mean the callers are not resolvable by the index (plain-object property access, dynamic dispatch, cross-language calls). `impact` pairs `UNKNOWN` with a `riskNote` saying so. Confirm with a text search before treating the symbol as safe to change or delete; do not proceed on the strength of a zero.
- **MUST use `query({search_query: "concept"})` for concepts/flows, `context({name: "symbolName"})` for a named symbol, or `impact` for blast radius, on read-only callers, dependencies, imports, or execution flow.** Graph first; text search only for empty/`UNKNOWN`/literals.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method before MCP/CLI impact analysis.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis, and never read `UNKNOWN` as an all-clear — it means the walk could not answer, which is the one verdict that requires confirming by other means.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit before MCP/CLI graph change analysis.

## Resources

| Resource | Use for |
| --- | --- |
| `gitnexus://repo/9router-patcher/context` | Codebase overview, check index freshness |
| `gitnexus://repo/9router-patcher/clusters` | All functional areas |
| `gitnexus://repo/9router-patcher/processes` | All execution flows |
| `gitnexus://repo/9router-patcher/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
| --- | --- |
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->
(Plugin regenerates content between the markers above. Authoritative GitNexus rules are in CLAUDE.md — if the regenerated block disagrees, CLAUDE.md wins.)
