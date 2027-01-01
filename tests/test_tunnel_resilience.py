"""Offline tests for the four tunnel resilience patches (2026-12-30).

Background: 9router's Cloudflare quick tunnel gets a new *.trycloudflare.com hostname on every
spawn, and that hostname's DNS takes ~8-9 minutes; https://raba3k4.abc-tunnel.us answers
Cloudflare 530 in the meantime. Every Patch Manager router restart killed the cloudflared child
with the server, and the 60 s health check / process-only watchdog could not cope with the wait.

- tunnel-detached-spawn (6457.js): spawn cloudflared detached so it survives a non-tree kill
  of the router and keeps the same hostname.
- tunnel-reuse-ready (6457.js): aa() reuses a live, connected cloudflared (metrics /ready
  readyConnections >= 1) instead of respawning it while the public alias has no DNS yet.
- tunnel-health-timeout (6457.js): the 60 s alias health wait becomes 9R_TUNNEL_HEALTH_TIMEOUT_MS.
- tunnel-watchdog-readiness (4123.js): the watchdog restarts a cloudflared that is alive but has
  readyConnections=0 (e.g. after sleep/hibernate), after two consecutive watchdog ticks.

The probes cut the real functions out of the installed chunks, apply the patches, and run them
in strict mode against stubs (no cloudflared, no network)."""
import json
import re

import engine
from test_catalog_05123 import require_target_build
from test_reasoning_scope import _run_node


def _chunk_with(anchor: str) -> str:
    require_target_build()
    hits = [f for f in sorted((engine.build_dir() / "server" / "chunks").glob("*.js"))
            if anchor in f.read_text(encoding="utf-8")]
    assert len(hits) == 1, [f.name for f in hits]
    return hits[0].read_text(encoding="utf-8")


def _cut(source: str, start: str, end: str) -> str:
    i = source.index(start)
    return source[i:source.index(end, i)]


def _applied(source: str, patch) -> str:
    if patch.replace not in source:
        assert source.count(patch.find) == 1, patch.id
        source = source.replace(patch.find, patch.replace)
    return source


_AA = "async function aa(a=20128){"
_AB = "async function ab(){"
_P = "async function p(a){"
_Q = "async function q(a){"


def _aa_source(patches) -> str:
    src = _chunk_with(_AA)
    for pid in ("tunnel-detached-spawn", "tunnel-reuse-ready", "tunnel-health-timeout"):
        src = _applied(src, patches[pid])
    return _cut(src, _AA, _AB)


def _health_helper(aa: str) -> str:
    start = aa.index("async function(a,b={cancelled:!1}){")
    end = aa.index("}(h,b)", start) + 1
    return aa[start:end]


def test_tunnel_patches_exist_with_unique_anchors():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    for pid in ("tunnel-detached-spawn", "tunnel-reuse-ready", "tunnel-health-timeout",
                "tunnel-watchdog-readiness"):
        assert pid in patches, pid
    require_target_build()
    # the target build may be patched already (scratch tree) or pristine: whichever it is,
    # each anchor or its payload must sit exactly once in the one chunk that carries the feature
    for pid in ("tunnel-detached-spawn", "tunnel-reuse-ready", "tunnel-health-timeout"):
        chunk = _chunk_with(_AA)
        n = chunk.count(patches[pid].replace) + chunk.count(patches[pid].find)
        assert n == 1, (pid, n)
    chunk = _chunk_with("let n=global.__appSingleton")
    n = chunk.count(patches["tunnel-watchdog-readiness"].replace) + chunk.count(patches["tunnel-watchdog-readiness"].find)
    assert n == 1, ("tunnel-watchdog-readiness", n)


def test_tunnel_detached_spawn_reads_env_and_defaults_on():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    p = patches["tunnel-detached-spawn"]
    assert "9R_TUNNEL_DETACHED" in p.replace and "detached:" in p.replace
    expr = p.replace[p.replace.index("detached:"):p.replace.index(",windowsHide")]
    script = r"""
'use strict';
const assert = require('node:assert/strict');
const expr = EXPR_SOURCE;
const on = new Function('return (' + expr.replace('detached:', '') + ')');
const withEnv = (v, fn) => { const old = process.env['9R_TUNNEL_DETACHED']; if (v === undefined) delete process.env['9R_TUNNEL_DETACHED']; else process.env['9R_TUNNEL_DETACHED'] = v;
  try { return fn(); } finally { if (old === undefined) delete process.env['9R_TUNNEL_DETACHED']; else process.env['9R_TUNNEL_DETACHED'] = old; } };
assert.equal(withEnv(undefined, on), true, 'default on');
assert.equal(withEnv('1', on), true);
for (const off of ['0', 'false', 'no', 'off', 'OFF']) assert.equal(withEnv(off, on), false, off);
process.stdout.write('TUNNEL-DETACHED-OK\n');
""".replace("EXPR_SOURCE", json.dumps(expr))
    _run_node(script, "TUNNEL-DETACHED-OK")


def test_tunnel_reuse_ready_reuses_connected_process_and_respawns_disconnected():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    aa = _aa_source(patches)
    script = r"""
'use strict';
const assert = require('node:assert/strict');
const logs = [];
const origLog = console.log; console.log = (...a) => logs.push(a.join(' '));
const st = { alive: true, state: { shortId: 'abc123', tunnelUrl: 'https://old.trycloudflare.com' },
  direct: false, public: false, ready: 1, spawn: 0, kill: 0 };
let K = null, M = false, u = 'C:/pid', L = null, Y = null;
const W = { cancelToken: { cancelled: false }, spawnInProgress: false, lastRestartAt: 0, activeLocalPort: null };
const O = () => st.alive;
const m = () => st.state;
const o = () => 'newid';
const N = () => { st.kill++; st.alive = false; };
const _ = () => {};
const w = () => {};
const l = () => {};
const J = async () => 'C:/cloudflared.exe';
const C = 'http2';
const D = new Set(['http2', 'quic', 'auto']);
const V = { Xx: async () => {} };
const T = 'https://abc-tunnel.invalid';
const $ = async () => {};
const n = () => {};
const e = () => ({ mkdtempSync: () => 'C:/tmp/x', writeFileSync() {}, rmSync() {} });
const g = () => ({ join: (...a) => a.join('/') });
const s = () => ({ tmpdir: () => 'C:/tmp', platform: () => 'win32' });
const t = { spawn: () => { st.spawn++; const h = { on(ev, fn) { if (ev === 'data') setTimeout(() => fn(Buffer.from('https://new123.trycloudflare.com')), 1); } }; return { pid: 4242, stdout: h, stderr: h, on() {} }; } };
const U = async (url) => { if (url.includes('r' + st.state.shortId)) return st.public; return st.direct; };
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, opts) => {
  if (String(url).includes('/ready')) {
    if (st.ready === null) throw new Error('no metrics');
    return { ok: true, json: async () => ({ status: 200, readyConnections: st.ready }) };
  }
  return realFetch(url, opts);
};
AA_SOURCE
(async () => {
  // 1) alive + connected (readyConnections=1), alias has no DNS yet -> reuse, no kill/spawn
  st.alive = true; st.direct = false; st.public = false; st.ready = 1; st.kill = 0; st.spawn = 0;
  const r1 = await aa(20128);
  assert.equal(r1.alreadyRunning, true);
  assert.equal(r1.tunnelUrl, 'https://old.trycloudflare.com');
  assert.equal(r1.publicUrl, 'https://rabc123.abc-tunnel.us');
  assert.equal(st.kill, 0, 'must not kill a connected tunnel');
  assert.equal(st.spawn, 0, 'must not spawn a second cloudflared');
  assert.ok(logs.some(x => x.includes('process alive and connected')), logs.join('\n'));

  // 2) alive + both URLs healthy -> reuse as before, no /ready needed
  st.alive = true; st.direct = true; st.public = true; st.ready = 0; st.kill = 0;
  const r2 = await aa(20128);
  assert.equal(r2.alreadyRunning, true);
  assert.equal(st.kill, 0);
  assert.ok(logs.some(x => x.includes('already running, reuse')), logs.join('\n'));

  // 3) alive + readyConnections=0 + alias unhealthy -> respawn (kill + spawn)
  st.alive = true; st.direct = false; st.public = false; st.ready = 0; st.kill = 0; st.spawn = 0;
  process.env['9R_TUNNEL_HEALTH_TIMEOUT_MS'] = '50';
  let failed = false;
  try { await aa(20128); } catch (err) { failed = true; assert.match(err.message, /Health check timeout/); }
  assert.equal(failed, true, 'respawned tunnel must reach the health check');
  assert.equal(st.kill, 1, 'disconnected tunnel must be killed for respawn');
  assert.equal(st.spawn, 1, 'disconnected tunnel must be respawned');
  assert.ok(logs.some(x => x.includes('ready=0')), logs.join('\n'));

  origLog('TUNNEL-REUSE-OK');
})().catch(e => { origLog(e.stack || String(e)); process.exitCode = 1; });
""".replace("AA_SOURCE", aa)
    _run_node(script, "TUNNEL-REUSE-OK")


def test_tunnel_health_timeout_defaults_to_ten_minutes_and_honours_env():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    helper = _health_helper(_aa_source(patches))
    script = r"""
'use strict';
const assert = require('node:assert/strict');
const helperSrc = HELPER_SOURCE;
const U = async () => false;
const mk = () => new Function('U', 'return ' + helperSrc)(U);
const withEnv = (v, fn) => { const old = process.env['9R_TUNNEL_HEALTH_TIMEOUT_MS']; if (v === undefined) delete process.env['9R_TUNNEL_HEALTH_TIMEOUT_MS']; else process.env['9R_TUNNEL_HEALTH_TIMEOUT_MS'] = v;
  try { return fn(); } finally { if (old === undefined) delete process.env['9R_TUNNEL_HEALTH_TIMEOUT_MS']; else process.env['9R_TUNNEL_HEALTH_TIMEOUT_MS'] = old; } };
(async () => {
  // default (env unset): 600000 ms. Fast-forward the clock and timers so the loop ends at once.
  const realNow = Date.now, realSetTimeout = setTimeout;
  let t = 0; Date.now = () => (t += 100000);
  globalThis.setTimeout = (fn) => { fn(); return 0; };
  let err = null;
  try { await withEnv(undefined, () => mk()('https://x.invalid', { cancelled: false })); } catch (e) { err = e; }
  Date.now = realNow; globalThis.setTimeout = realSetTimeout;
  assert.ok(err, 'expected a timeout error');
  assert.match(err.message, /Health check timeout after 600000ms/, err.message);

  // explicit small timeout: error message follows the env value and returns quickly
  const t0 = Date.now();
  err = null;
  try { await withEnv('50', () => mk()('https://x.invalid', { cancelled: false })); } catch (e) { err = e; }
  assert.ok(err, 'expected a timeout error');
  assert.match(err.message, /Health check timeout after 50ms/, err.message);
  assert.ok(Date.now() - t0 < 4000, 'timeout honoured');

  // junk env falls back to the default number
  let t2 = 0; Date.now = () => (t2 += 100000);
  globalThis.setTimeout = (fn) => { fn(); return 0; };
  err = null;
  try { await withEnv('not-a-number', () => mk()('https://x.invalid', { cancelled: false })); } catch (e) { err = e; }
  Date.now = realNow; globalThis.setTimeout = realSetTimeout;
  assert.match(err.message, /Health check timeout after 600000ms/, err.message);

  // cancelled token still throws cancelled
  await withEnv('50', () => assert.rejects(mk()('https://x.invalid', { cancelled: true }), /cancelled/));

  // healthy on the first poll returns true
  const Uok = async () => true;
  const ok = await withEnv('50', () => new Function('U', 'return ' + helperSrc)(Uok)('https://x.invalid', { cancelled: false }));
  assert.equal(ok, true);

  process.stdout.write('TUNNEL-HEALTH-OK\n');
})().catch(e => { console.error(e); process.exitCode = 1; });
""".replace("HELPER_SOURCE", json.dumps(helper))
    _run_node(script, "TUNNEL-HEALTH-OK")


def test_tunnel_watchdog_restarts_alive_but_disconnected_after_two_ticks():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    src = _chunk_with("let n=global.__appSingleton")
    src = _applied(src, patches["tunnel-watchdog-readiness"])
    pfn = re.sub(r"\(0,j\.(\w+)\)", lambda m: "j." + m.group(1), _cut(src, _P, _Q))
    pfn = re.sub(r"\(0,i\.(\w+)\)", lambda m: "i." + m.group(1), pfn)
    script = r"""
'use strict';
const assert = require('node:assert/strict');
const logs = [];
const origLog = console.log; console.log = (...a) => logs.push(a.join(' '));
const st = { enabled: true, alive: true, ready: 1, online: true, restarts: 0 };
const b = { cancelToken: { cancelled: false }, spawnInProgress: false, lastRestartAt: 0 };
const j = {
  Qn: () => b,
  nN: () => st.alive,
  u7: async () => st.online,
  cb: async () => { st.restarts++; st.alive = true; st.ready = 1; },
  Lh: 120000,
};
const i = { mt: async () => ({ tunnelEnabled: st.enabled }) };
const o = /^(startup|netchange|sleep|sleep\+netchange|online|unexpected-exit)$/;
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, opts) => {
  if (String(url).includes('/ready')) {
    if (st.ready === null) throw new Error('no metrics');
    return { ok: true, json: async () => ({ status: 200, readyConnections: st.ready }) };
  }
  return realFetch(url, opts);
};
PFN_SOURCE
(async () => {
  // healthy process, ready=1: no restart, counter reset
  st.enabled = true; st.alive = true; st.ready = 1; st.online = true; st.restarts = 0;
  await p('watchdog');
  assert.equal(st.restarts, 0);
  assert.equal(b.$9twNR, 0);

  // alive but readyConnections=0: first watchdog tick only counts, no restart
  st.ready = 0; st.restarts = 0;
  await p('watchdog');
  assert.equal(st.restarts, 0, 'first zero tick must not restart');
  assert.equal(b.$9twNR, 1);
  // sleep event between ticks: logs, does not reset, does not restart
  await p('sleep');
  assert.equal(st.restarts, 0);
  assert.equal(b.$9twNR, 1);
  // second consecutive watchdog tick -> restart
  await p('watchdog');
  assert.equal(st.restarts, 1, 'second zero tick must restart');
  assert.equal(b.$9twNR, 0);
  assert.ok(logs.some(x => x.includes('readyConnections=0')), logs.join('\n'));
  assert.ok(logs.some(x => x.includes('safeRestart (watchdog)')), logs.join('\n'));

  // after restart, healthy -> no more restarts
  st.restarts = 1; st.alive = true; st.ready = 1;
  await p('watchdog');
  assert.equal(st.restarts, 1);

  // metrics unreadable (ready=null): treated as ready, keep old behaviour (no restart)
  st.restarts = 1; st.alive = true; st.ready = null;
  await p('watchdog');
  await p('watchdog');
  assert.equal(st.restarts, 1, 'unreadable /ready must not trigger a restart');

  // process dead: old behaviour still restarts (forced event)
  st.restarts = 1; st.alive = false; st.ready = 1;
  await p('startup');
  assert.equal(st.restarts, 2, 'dead process still restarts as before');

  origLog('TUNNEL-WATCHDOG-OK');
})().catch(e => { origLog(e.stack || String(e)); process.exitCode = 1; });
""".replace("PFN_SOURCE", pfn)
    _run_node(script, "TUNNEL-WATCHDOG-OK")
