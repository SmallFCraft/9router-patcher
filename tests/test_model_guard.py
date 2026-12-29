"""Model Guard (patch `model-guard`) and its combo hook (`model-guard-combo`).

Both payloads run exactly as the catalogue carries them, in strict mode, inside a separate
node process against synthetic upstreams. No network and no real install: APPDATA points at
the test's temp dir, which is where the payload reads model-guard.json from.

tests/fixtures/model_guard_scenarios.js holds the upstream scenarios (the payload goes where
the /*GUARD*/ marker is); tests/fixtures/model_guard_combo_scenarios.js drives the combo
loop of tests/fixtures/combo_05123.js once the hook is spliced into it.
"""
import json
from pathlib import Path
import subprocess

import pytest

import app_paths
import engine

FIXTURES = Path(__file__).resolve().parent / "fixtures"
END_MARK = "/*end guard*/"


def _patches():
    return {p.id: p for p in engine.load_patches("patches.toml")}


def _run_js(tmp_path, script, timeout):
    node = app_paths.which_on_path("node")
    if not node:
        pytest.skip("node not installed")
    # the payload is far longer than the Windows command-line cap, so the probe runs from a file
    probe = tmp_path / "probe.cjs"
    probe.write_text(script, encoding="utf-8")
    result = subprocess.run([node, str(probe)], cwd=tmp_path, capture_output=True, text=True,
                            timeout=timeout, encoding="utf-8")
    assert result.returncode == 0, (result.stderr or result.stdout)[-6000:]
    return result.stdout + result.stderr


def test_model_guard_payload_scenarios(tmp_path):
    guard = _patches()["model-guard"]
    # one self-contained block on a single line, ending on the text it keeps
    assert "\n" not in guard.replace
    assert guard.replace.startswith("{ const $base=bg,")
    assert guard.replace.endswith(END_MARK + guard.find)
    script = (FIXTURES / "model_guard_scenarios.js").read_text(encoding="utf-8")
    assert script.startswith("'use strict';") and script.count("/*GUARD*/") == 1
    script = script.replace("/*GUARD*/", guard.replace.split(END_MARK)[0])

    out = _run_js(tmp_path, script, 120)

    rows = json.loads(next(line[5:] for line in out.splitlines() if line.startswith("ROWS")))
    names = [name for name, _ in rows]
    assert len(names) == len(set(names)) and len(names) >= 28, names
    for needle in ("leading comment frame", "CR-only mismatch", "ndjson mismatch", "nested response.modelVersion",
                   "invalid json config", "peek deadline", "header-timeout abort", "body deadline",
                   "deny wins over allow", "skips the guard", "outside the scope"):
        assert any(needle in name for name in names), needle
    print()
    for name, obj in rows:
        print(f"  {name} {obj}" if obj else f"  {name}")


def test_model_guard_combo_hook_scenarios(tmp_path):
    ps = _patches()
    patch = ps["model-guard-combo"]
    combo = (FIXTURES / "combo_05123.js").read_text(encoding="utf-8")
    assert combo.count(patch.find) == 1
    # the hook keeps the status/error parsing it is anchored on and only appends to it
    assert patch.replace.startswith(patch.find)
    script = combo.replace(patch.find, patch.replace)
    script += (FIXTURES / "model_guard_combo_scenarios.js").read_text(encoding="utf-8")

    out = _run_js(tmp_path, script, 60)

    assert "COMBO-OK" in out
    print()
    for line in out.splitlines():
        if line.startswith("ROW "):
            print("  ", line[4:])


def test_model_guard_payloads_match_their_migration_targets():
    """A catalogue edit without the matching _MIGRATIONS entry would strand the bytes already installed."""
    ps = _patches()
    assert ps["model-guard"].replace == engine._GUARD_R4 == engine._GUARD_R2.replace(
        engine._GUARD_SCOPE_OLD, engine._GUARD_SCOPE_NEW).replace(engine._GUARD_MODE_OLD, engine._GUARD_MODE_NEW)
    assert ps["model-guard-combo"].replace == engine._GUARD_COMBO_R2
    assert ps["model-guard-stop"].replace == engine._GUARD_STOP_R2
    # the timeout branch sits before the r1 branch so that the entry's old (find + r1 branch) is
    # not a prefix of its new, and its new is contained in the payload — _migrate_texts needs both
    stop_old = engine._GUARD_STOP_FIND + engine._GUARD_STOP_R1
    # model-guard: r1 is rewritten whole; r2b (on the installed build) only needs the scope fragment
    entries = {"model-guard": [(engine._GUARD_R1, engine._GUARD_R4), (engine._GUARD_SCOPE_OLD, engine._GUARD_SCOPE_NEW),
                               (engine._GUARD_MODE_OLD, engine._GUARD_MODE_NEW)],
               "model-guard-combo": [(engine._GUARD_COMBO_R1, engine._GUARD_COMBO_R2)],
               "model-guard-stop": [(stop_old, engine._GUARD_STOP_R2)]}
    for pid, pairs in entries.items():
        for old, new in pairs:
            assert (pid, old, new) in engine._MIGRATIONS, pid
            assert old != new and old not in new and new in ps[pid].replace, pid
    # the whole-payload entry runs first: once the fragment is rewritten, the r1 text no longer matches it
    order = [i for i, e in enumerate(engine._MIGRATIONS) if e[0] == "model-guard"]
    assert len(order) == 3 and order[0] < order[1] < order[2]
    assert engine._MIGRATIONS[order[0]][1:] == (engine._GUARD_R1, engine._GUARD_R4)
    assert engine._MIGRATIONS[order[1]][1:] == (engine._GUARD_SCOPE_OLD, engine._GUARD_SCOPE_NEW)
    assert engine._MIGRATIONS[order[2]][1:] == (engine._GUARD_MODE_OLD, engine._GUARD_MODE_NEW)


def test_model_guard_stop_hook_hands_timeouts_straight_back(tmp_path):
    """The guard's first-content timeout must reach the request wrapper as the failure object it is:
    the wrapper returns it before vk (no account lock, no rotation). model-guard-stop sits where the
    handler holds the Response the guarded execute returned; without its second branch the timeout
    went through the ordinary `!az.ok` path, left the handler as a plain 504 Response and the wrapper
    ran vk on it — found on 2026-12-26 by reading the patched handler, before any live request."""
    stop = _patches()["model-guard-stop"]
    assert stop.replace == engine._GUARD_STOP_R2 == stop.find + engine._GUARD_STOP_HOOK + engine._GUARD_STOP_R1
    branches = stop.replace[len(stop.find):]
    assert branches.count("if(az?.$9rFirstContent){") == 1 and branches.count("if(az?.$9guard){") == 1
    assert "'" not in stop.replace, "the catalogue carries this payload in a TOML literal string"
    script = r"""
'use strict';
const assert = require('node:assert/strict');
// the two branches run as the body of the handler, with the names of that scope as parameters
const handler = new Function('az', 'bh', 'bk', 'Y', 'aE', 'S', 'aH', 'require', BRANCHES + ';return "fell-through"');
const timeout = ms => Object.assign(new Response('{}', {status: 504}), {$9rFirstContent: 'upstream first content timeout after ' + ms + 'ms'});
const call = (az, env = {}, conn = 'conn-1') => {
  const writes = [], lines = [], events = [];
  const old = process.env['9R_STALL_COOLDOWN_MS'];
  if (env.ttl === undefined) delete process.env['9R_STALL_COOLDOWN_MS']; else process.env['9R_STALL_COOLDOWN_MS'] = env.ttl;
  try {
    // require("../webpack-runtime.js")(89718): the webpack require of the chunk, then the db module
    const out = handler(az, {finish: v => events.push(['finish', v])}, {handleComplete: () => events.push(['complete'])},
      conn, 'gpt-6.3-astra', {line: (tag, icon, text) => lines.push([tag, icon, text])}, 'tag-1',
      file => { assert.equal(file, '../webpack-runtime.js'); return id => { assert.equal(id, 89718);
        return {updateProviderConnection: (c, p) => writes.push([c, p])}; }; });
    return {out, writes, lines, events};
  } finally { if (old === undefined) delete process.env['9R_STALL_COOLDOWN_MS']; else process.env['9R_STALL_COOLDOWN_MS'] = old; }
};
{
  const az = timeout(3000), r = call(az);
  assert.equal(r.out.success, false); assert.equal(r.out.status, 504);
  assert.equal(r.out.code, '9R_FIRST_CONTENT_TIMEOUT');
  assert.equal(r.out.error, 'upstream first content timeout after 3000ms'); assert.strictEqual(r.out.response, az);
  assert.deepEqual(r.events, [['finish', true], ['complete']], 'tracker and stream controller closed once');
  assert.equal(r.writes.length, 1, 'the stalled model is locked on its connection');
  const [c, p] = r.writes[0];
  assert.equal(c, 'conn-1'); assert.deepEqual(Object.keys(p), ['modelLock_gpt-6.3-astra']);
  const seconds = (new Date(p['modelLock_gpt-6.3-astra']) - Date.now()) / 1000;
  assert.ok(110 <= seconds <= 120, 'default cooldown 120 s: ' + seconds);
  assert.ok(r.lines.some(l => l[2] === 'STALL_LOCK gpt-6.3-astra 120s'), JSON.stringify(r.lines));
}
{
  const az = timeout(3000), r = call(az, {ttl: '0'});
  assert.equal(r.out.code, '9R_FIRST_CONTENT_TIMEOUT'); assert.equal(r.writes.length, 0); assert.equal(r.lines.length, 0);
}
{
  const r = call(timeout(3000), {ttl: '4500'});
  const p = r.writes[0][1]; const seconds = (new Date(p['modelLock_gpt-6.3-astra']) - Date.now()) / 1000;
  assert.ok(3.5 <= seconds <= 4.5, '9R_STALL_COOLDOWN_MS wins: ' + seconds);
}
{
  const r = call(timeout(3000), {}, 'noauth');
  assert.equal(r.out.code, '9R_FIRST_CONTENT_TIMEOUT'); assert.equal(r.writes.length, 0, 'noauth is never locked');
}
{
  // a broken database module must not turn the timeout into a crash
  const az = timeout(3000);
  const out = new Function('az', 'bh', 'bk', 'Y', 'aE', 'S', 'aH', 'require', BRANCHES + ';return "fell-through"')(
    az, {finish(){}}, {handleComplete(){}}, 'conn-1', 'm', {line(){}}, 't', () => { throw Error('no runtime'); });
  assert.equal(out.code, '9R_FIRST_CONTENT_TIMEOUT');
}
{
  // the early guard 502 keeps its own shape, for the wrapper and the combo hook
  const az = Object.assign(Response.json({error: {code: 'MODEL_MISMATCH', message: 'MODEL_MISMATCH'}}, {status: 502}), {$9guard: 'gpt-6.3-astra'});
  const r = call(az);
  assert.equal(r.out.status, 502); assert.equal(r.out.$9rRequestFailure, true); assert.strictEqual(r.out.response, az);
  assert.equal(r.writes.length, 0);
}
{
  // an upstream 504 that is not the guard's stays on the ordinary error path
  const r = call(new Response('{"error":{"message":"gateway timeout"}}', {status: 504}));
  assert.equal(r.out, 'fell-through'); assert.equal(r.writes.length, 0); assert.deepEqual(r.events, []);
}
console.log('STOP-HOOK-OK');
""".replace("BRANCHES", json.dumps(branches))
    assert "STOP-HOOK-OK" in _run_js(tmp_path, script, 60)
