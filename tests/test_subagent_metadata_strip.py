"""Xingchi (api.xingchiapi.com) refused Codex Desktop subagent turns through 9router with 403
{"error":{"code":"subagent_disabled","message":"公益分组暂不支持多子代理并发派生（Multi-Agent Spawn），请关闭多代理模式或在主会话单线程执行","type":"permission_error"}}
(2026-12-28 21:06 log; the account loop then locked the key for 120 s).

Measured 2026-12-28 with the router wire body and the Codex UA, Responses API: 403 is triggered by
client_metadata["x-openai-subagent"] == "collab_spawn", or — inside the JSON string
client_metadata["x-codex-turn-metadata"] — subagent_kind "thread_spawn" or (string) thread_source
"subagent". x-openai-subagent "review"/other, subagent_kind "review"/"compact", thread_source objects,
x-codex-parent-thread-id, parent/forked ids, turn_trigger and agent_name alone all answer 200. 9router
forwards client_metadata verbatim (client headers are dropped). The same realistic body with only those
subagent fields removed answered 200 live (3.4 s).

subagent-metadata-strip: in the openai-compatible executor's transformRequest, on a /responses path of
a listed origin (defaults: the three Xingchi origins), drop x-openai-subagent and the two trigger
fields from the turn-metadata JSON. Bodies and metadata objects are copied only where something
changed; the original body is never mutated. `9R_SUBAGENT_META_STRIP` (default on; off/none/false/0/no
or blank disables) and `9R_SUBAGENT_META_ORIGINS` (+/- origin list) are read on every request."""
import json

import engine
from test_reasoning_scope import _JD, _TRANSFORM_HEAD, _applied, _executor_methods, _installed_chunk, _run_node


def _patched_source(patches) -> str:
    source = _installed_chunk(_TRANSFORM_HEAD)
    for pid in ("openai-compatible-agentrouter-ua-executor", "responses-reasoning-text-scope",
                "tools-cap-patchbay", "responses-tool-schema-strip", "subagent-metadata-strip"):
        source = _applied(source, patches[pid])
    return source


def test_subagent_markers_are_stripped_only_for_listed_responses_origins():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    assert "subagent-metadata-strip" in patches, "subagent-metadata-strip missing from patches.toml"
    script = r"""
'use strict';
const assert = require('node:assert/strict');
const h = {jD: Function('a', 'b', 'return (' + JD + ')(a, b)')};
const n = {c: (provider, model, body) => body};
const m = {Z: ({body}) => body};
const o = {_3: body => body};
class Stub {
  constructor(provider = 'openai-compatible-fixture') { this.provider = provider; this.config = {}; }
  applyNousAttribution(a, b) { return b; }
  applyJsonSchemaFallback(a) { return a; }
  EXECUTOR
}
const creds = (base, apiType = 'responses') => ({apiKey: 'fixture', providerSpecificData: {baseUrl: base, apiType}});
const turn = (base, body, extra = {}) => new Stub(extra.provider).transformRequest('m', body, true, creds(base, extra.apiType));
const tm = (o) => JSON.stringify(o);
const realistic = () => ({
  model: 'gpt-6.3-astra', stream: true, store: false,
  input: [{type: 'message', role: 'user', content: [{type: 'input_text', text: 'hi'}]}],
  client_metadata: {
    'x-codex-installation-id': '11111111-1111-4111-8111-111111111111',
    originator: 'Codex Desktop',
    session_id: 's1', thread_id: 't1',
    'x-codex-parent-thread-id': 'p1',
    'x-openai-subagent': 'collab_spawn',
    'x-codex-turn-metadata': tm({installation_id: 'i1', session_id: 's1', thread_id: 't1', parent_thread_id: 'p1',
      subagent_kind: 'thread_spawn', forked_from_thread_id: 'p1', turn_trigger: 'composer'}),
  },
});
const withEnv = (vars, fn) => { const old = {}; for (const [k, v] of Object.entries(vars)) { old[k] = process.env[k]; if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  try { return fn(); } finally { for (const [k, v] of Object.entries(old)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; } } };

// --- the report: full Codex Desktop subagent body to api.xingchiapi.com
let original = realistic(), snapshot = JSON.stringify(original);
let out = turn('https://api.xingchiapi.com/v1', original);
assert.equal(out.client_metadata['x-openai-subagent'], undefined, 'x-openai-subagent dropped');
assert.equal(JSON.stringify(out).includes('collab_spawn'), false);
const parsed = JSON.parse(out.client_metadata['x-codex-turn-metadata']);
assert.deepEqual(parsed, {installation_id: 'i1', session_id: 's1', thread_id: 't1', parent_thread_id: 'p1',
  forked_from_thread_id: 'p1', turn_trigger: 'composer'}, 'subagent_kind dropped, rest kept');
assert.equal(out.client_metadata['x-codex-parent-thread-id'], 'p1');
assert.equal(out.client_metadata.originator, 'Codex Desktop');
assert.equal(out.client_metadata.session_id, 's1');
assert.equal(JSON.stringify(original), snapshot, 'original body untouched');
assert.notEqual(out, original);

// --- thread_source string 'subagent' dropped; other values kept
let b = {model: 'm', input: 'x', client_metadata: {'x-codex-turn-metadata': tm({thread_source: 'subagent', thread_id: 't'})}};
out = turn('https://api.xingchiapi.com/v1', b);
assert.deepEqual(JSON.parse(out.client_metadata['x-codex-turn-metadata']), {thread_id: 't'});
b = {model: 'm', input: 'x', client_metadata: {'x-codex-turn-metadata': tm({thread_source: 'user', subagent_kind: 'review', thread_id: 't'})}};
out = turn('https://api.xingchiapi.com/v1', b);
assert.deepEqual(JSON.parse(out.client_metadata['x-codex-turn-metadata']), {thread_source: 'user', subagent_kind: 'review', thread_id: 't'});
// object thread_source kept whole
b = {model: 'm', input: 'x', client_metadata: {'x-codex-turn-metadata': tm({thread_source: {subagent: 'thread_spawn'}})}};
out = turn('https://api.xingchiapi.com/v1', b);
assert.deepEqual(JSON.parse(out.client_metadata['x-codex-turn-metadata']), {thread_source: {subagent: 'thread_spawn'}});
// malformed turn-metadata JSON: only x-openai-subagent removed, string kept
b = {model: 'm', input: 'x', client_metadata: {'x-openai-subagent': 'collab_spawn', 'x-codex-turn-metadata': '{bad'}};
out = turn('https://api.xingchiapi.com/v1', b);
assert.deepEqual(out.client_metadata, {'x-codex-turn-metadata': '{bad'});
// clean body (plain user turn) keeps identity
b = {model: 'm', input: 'x', client_metadata: {'x-codex-turn-metadata': tm({thread_id: 't'})}};
assert.equal(turn('https://api.xingchiapi.com/v1', b), b);
b = {model: 'm', input: 'x'};
assert.equal(turn('https://api.xingchiapi.com/v1', b), b);
// non-object client_metadata untouched
b = {model: 'm', input: 'x', client_metadata: ['x-openai-subagent']};
assert.equal(turn('https://api.xingchiapi.com/v1', b), b);

// --- other default origins keep working (apex/www), other origins/routes untouched
for (const base of ['https://xingchiapi.com/v1', 'https://www.xingchiapi.com/v1', 'https://API.XINGCHIAPI.COM:443/v1/']) {
  assert.equal(turn(base, realistic()).client_metadata['x-openai-subagent'], undefined, base);
}
for (const base of ['https://api.keyruo.com/v1', 'https://api.openai.com/v1', 'https://api.xingchiapi.com.evil.example/v1',
                    'https://xingchiapi.com:444/v1', 'http://api.xingchiapi.com/v1', 'not a url']) {
  const body = realistic();
  assert.equal(turn(base, body), body, base);
}
{
  const body = realistic();
  assert.equal(turn('https://api.xingchiapi.com/v1', body, {apiType: 'chat'}), body, 'chat route untouched');
}

// --- provider gate: only openai-compatible-* connections
{
  const body = realistic();
  assert.equal(turn('https://api.xingchiapi.com/v1', body, {provider: 'anthropic-compatible-fixture'}), body);
}

// --- env knobs
for (const off of ['off', 'OFF', 'none', 'false', '0', 'no', '']) {
  const body = realistic();
  assert.equal(withEnv({'9R_SUBAGENT_META_STRIP': off}, () => turn('https://api.xingchiapi.com/v1', body)), body, 'disabled by ' + JSON.stringify(off));
}
withEnv({'9R_SUBAGENT_META_ORIGINS': '+https://relay.example.test'}, () => {
  assert.equal(turn('https://relay.example.test/v1', realistic()).client_metadata['x-openai-subagent'], undefined, 'added origin');
  assert.equal(turn('https://api.xingchiapi.com/v1', realistic()).client_metadata['x-openai-subagent'], undefined, 'defaults stay');
});
withEnv({'9R_SUBAGENT_META_ORIGINS': '-https://api.xingchiapi.com'}, () => {
  const body = realistic();
  assert.equal(turn('https://api.xingchiapi.com/v1', body), body, 'dropped origin untouched');
  assert.equal(turn('https://www.xingchiapi.com/v1', realistic()).client_metadata['x-openai-subagent'], undefined, 'other defaults stay');
});
withEnv({'9R_SUBAGENT_META_ORIGINS': '+junk,-also junk,,https://x/v1'}, () => {
  assert.equal(turn('https://api.xingchiapi.com/v1', realistic()).client_metadata['x-openai-subagent'], undefined, 'junk ignored');
});
console.log('SUBAGENT-META-STRIP-OK');
""".replace("JD", json.dumps(_JD)).replace("EXECUTOR", _executor_methods(_patched_source(patches)))
    _run_node(script, "SUBAGENT-META-STRIP-OK")
