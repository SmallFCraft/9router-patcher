"""Codex Desktop stores inter-agent messages (agent_message) with a content block
{"type":"encrypted_content", "encrypted_content":"<plain text>"} — e.g.
"[MODE: EXECUTE] Xác nhận bạn đang sở hữu backend/src/proxy/websocket.rs" (rollout line
2026-12-30). Replayed history makes upstream gateways verify/decrypt that block and answer
400 invalid_encrypted_content (Xingchi: "The encrypted content for item amsg_… could not
be verified…", 12ZX: "Upstream encrypted content error (details redacted)"); the retry wrapper
recovered by stripping the block and resending after a 1 s wait.

responses-encrypted-content-plaintext-strip: in the openai-compatible executor's
transformRequest (5330.js and its 6492.js copy), on a /responses path of any origin (the
block shape is invalid everywhere), every non-reasoning/non-compaction item's
encrypted_content content block with a non-empty plaintext value (not base64url ciphertext
matching /^[A-Za-z0-9_\\-+/=]{32,}$/) becomes {"type":"input_text","text":value}; an empty
encrypted_content block is dropped; plaintext encrypted_content fields on other blocks and at
item level are removed; real ciphertext (gAAAAAB…, ≥164 chars) and reasoning/compaction
items stay byte-identical. Bodies are copied only when something changed; the original body
is never mutated. `9R_ENCRYPTED_CONTENT_STRIP` (default on; off/none/false/0/no or blank
disables) is read on every request."""
import json

import engine
from test_reasoning_scope import _JD, _TRANSFORM_HEAD, _applied, _executor_methods, _installed_chunk, _run_node


def _patched_source(patches) -> str:
    source = _installed_chunk(_TRANSFORM_HEAD)
    # The installed build may still carry an earlier payload revision; rewrite known revisions
    # before applying, as engine.apply does.
    texts = {"chunk": source}
    engine._migrate_texts(texts, list(patches.values()))
    source = texts["chunk"]
    for pid in ("openai-compatible-agentrouter-ua-executor", "responses-reasoning-text-scope",
                "tools-cap-patchbay", "responses-tool-schema-strip", "subagent-metadata-strip",
                "responses-encrypted-content-plaintext-strip"):
        source = _applied(source, patches[pid])
    return source


def test_plaintext_encrypted_content_blocks_are_normalized_on_responses():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    assert "responses-encrypted-content-plaintext-strip" in patches, \
        "responses-encrypted-content-plaintext-strip missing from patches.toml"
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
const cipher = 'gAAAAABr' + 'A'.repeat(260);
const withEnv = (vars, fn) => { const old = {}; for (const [k, v] of Object.entries(vars)) { old[k] = process.env[k]; if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  try { return fn(); } finally { for (const [k, v] of Object.entries(old)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; } } };

const plain = '[MODE: EXECUTE] Xác nhận bạn đang sở hữu backend/src/proxy/websocket.rs';
const agent = () => ({type: 'agent_message', id: 'amsg_1', author: '/root', recipient: '/root/review',
  content: [{type: 'input_text', text: 'Message Type: NEW_TASK'}, {type: 'encrypted_content', encrypted_content: plain}]});
const body = () => ({model: 'gpt-6.3-astra', stream: true, input: [
  {type: 'message', role: 'user', content: [{type: 'input_text', text: 'hi'}]},
  {type: 'reasoning', id: 'rs_1', summary: [], encrypted_content: 'pirten_ref:v1:abcDEFghijklmnopqrstuvwxyz0123456789ABCDEFG'},
  {type: 'reasoning', id: 'rs_2', summary: [], encrypted_content: cipher},
  agent(),
]});
let original = body(), snap = JSON.stringify(original);
let out = turn('https://api.12zx.net/v1', original);
assert.notEqual(out, original);
assert.equal(JSON.stringify(original), snap, 'original body must not mutate');
assert.deepEqual(out.input[3].content, [{type: 'input_text', text: 'Message Type: NEW_TASK'}, {type: 'input_text', text: plain}]);
assert.deepEqual(out.input[1], original.input[1], 'plaintext reasoning ref untouched');
assert.deepEqual(out.input[2], original.input[2], 'ciphertext reasoning untouched');
assert.deepEqual(out.input[0], original.input[0]);
assert.equal(out.model, original.model);

// ciphertext content block untouched and the body comes back as the same object
const cipherBody = () => ({model: 'm', input: [{type: 'agent_message', id: 'a2', content: [{type: 'input_text', text: 'hi'}, {type: 'encrypted_content', encrypted_content: cipher}]}]});
let cb = cipherBody();
assert.equal(turn('https://api.xingchiapi.com/v1', cb), cb, 'ciphertext block leaves body untouched');

// top-level plaintext fields on custom_tool_call / function_call removed; generic block field removed
let tc = {model: 'm', input: [
  {type: 'custom_tool_call', call_id: 'c1', name: 'exec', input: 'code', encrypted_content: 'some plaintext'},
  {type: 'function_call', call_id: 'c2', name: 'wait', arguments: '{}', encrypted_content: cipher},
  {type: 'input_text', text: 'keep', encrypted_content: 'plain field'},
]};
let tco = turn('https://api.xingchiapi.com/v1', tc);
assert.equal(tco.input[0].encrypted_content, undefined);
assert.equal(tco.input[0].input, 'code');
assert.equal(tco.input[1].encrypted_content, cipher, 'ciphertext top-level untouched');
assert.equal(tco.input[2].text, 'keep');
assert.equal(tco.input[2].encrypted_content, undefined);

// compaction/reasoning untouched
let comp = {model: 'm', input: [{type: 'compaction', encrypted_content: 'plain compaction text'}, {type: 'reasoning', encrypted_content: 'plain reasoning text'}]};
assert.equal(turn('https://api.xingchiapi.com/v1', comp), comp);

// clean body untouched
let clean = {model: 'm', input: [{type: 'message', role: 'user', content: [{type: 'input_text', text: 'hi'}]}]};
assert.equal(turn('https://api.xingchiapi.com/v1', clean), clean);

// provider gate / route gate
let pbody = body();
assert.equal(turn('https://api.xingchiapi.com/v1', pbody, {provider: 'anthropic-compatible-fixture'}), pbody);
let cbody = body();
assert.equal(turn('https://api.xingchiapi.com/v1', cbody, {apiType: 'chat'}), cbody, 'chat route untouched');

// all /responses origins normalized (no origin gate)
for (const base of ['https://api.xingchiapi.com/v1', 'https://api.12zx.net/v1', 'https://api.openai.com/v1', 'https://relay.example.test']) {
  assert.equal(turn(base, body()).input[3].content[1].type, 'input_text', base);
}

// env off values
for (const off of ['off', 'OFF', 'none', 'false', '0', 'no', '']) {
  const b = body();
  assert.equal(withEnv({'9R_ENCRYPTED_CONTENT_STRIP': off}, () => turn('https://api.xingchiapi.com/v1', b)), b, JSON.stringify(off));
}
withEnv({'9R_ENCRYPTED_CONTENT_STRIP': 'on'}, () => {
  assert.equal(turn('https://api.xingchiapi.com/v1', body()).input[3].content[1].type, 'input_text');
});

// short / long values: 32-char base64url token stays; empty block drops; short plaintext converts
let edge = {model: 'm', input: [{type: 'agent_message', id: 'a', content: [
  {type: 'encrypted_content', encrypted_content: 'x'.repeat(32)},
  {type: 'encrypted_content', encrypted_content: 'short token'},
  {type: 'encrypted_content', encrypted_content: ''},
]}]};
let eo = turn('https://api.xingchiapi.com/v1', edge);
assert.equal(eo.input[0].content[0].type, 'encrypted_content', '32-char base64url token stays');
assert.deepEqual(eo.input[0].content[1], {type: 'input_text', text: 'short token'});
assert.equal(eo.input[0].content.length, 2, 'empty encrypted_content block removed');
// non-array input untouched
let ni = {model: 'm', input: 'hi'};
assert.equal(turn('https://api.xingchiapi.com/v1', ni), ni);
console.log('ENC-STRIP-OK');
""".replace("JD", json.dumps(_JD)).replace("EXECUTOR", _executor_methods(_patched_source(patches)))
    _run_node(script, "ENC-STRIP-OK")
