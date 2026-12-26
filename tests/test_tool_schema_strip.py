"""Xingchi (api.xingchiapi.com, gpt-6.3-astra) refused every harness request through 9router
with 400 {"error":{"message":"Upstream request failed","type":"upstream_error"}} (2026-12-25).

Measured with the router's exact wire body: 408 tools (705 KB) -> 400 repeatably; the same body
with 8/32/64/96/112/120 tools -> 200, so it is not size or the turn window. 8 control tools pass;
8 + mcp__rea__capture_web_screenshot -> 400 (6/6 in randomised interleaved blocks), while
8 + mcp__rea__analyze_web_bundle -> 200. Swapping name/description and parameters between those
two showed the parameter schema is the trigger. Capture cut down to its two required string
properties still fails; dropping its cdp_endpoint `pattern` (an ECMA regex full of \\x00/\\x2f
escapes) passes; a simple `^https?://.*$` pattern passes; all `pattern` keys stripped from the
408 tools passed. The gateway balances over upstream pools whose schema tolerance differs (same
body flips 200/400 run to run; sporadic 503 billing_service_error), so only repeated pairs count.

responses-tool-schema-strip: in the openai-compatible executor's transformRequest, when the
request goes to a /responses path of a listed origin (defaults: the three Xingchi origins and
KeyRuo, the same gateway class), drop the configured JSON Schema keywords (default: pattern)
from every tool's parameter schema. The body is copied only where something changed; other
origins, other routes and clean tools keep their object identity. `9R_TOOL_SCHEMA_STRIP`
(comma list, `off`/empty disables) and `9R_TOOL_SCHEMA_ORIGINS` (+/- origin list) are read on
every request."""
import json

import engine
from test_reasoning_scope import _JD, _TRANSFORM_HEAD, _applied, _executor_methods, _installed_chunk, _run_node

_CAPTURE_PATTERN = r"^[A-Za-z][+\-.0-9A-Za-z]*://[^#\x2f?\\]*:([0-9]+)(?:[#\x2f?\\]|$)[^\x00]*(?:\x00[^\x00]*)*$"


def _patched_source(patches) -> str:
    source = _installed_chunk(_TRANSFORM_HEAD)
    # The installed build may still carry a previous payload revision (r1 of 2026-12-25): its
    # find anchor is gone, so rewrite known revisions to the current payload before applying.
    texts = {"chunk": source}
    engine._migrate_texts(texts, list(patches.values()))
    source = texts["chunk"]
    for pid in ("openai-compatible-agentrouter-ua-executor", "responses-reasoning-text-scope",
                "tools-cap-patchbay", "responses-tool-schema-strip"):
        source = _applied(source, patches[pid])
    return source


def test_tool_schema_pattern_is_stripped_only_for_listed_responses_origins():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    assert "responses-tool-schema-strip" in patches, "responses-tool-schema-strip missing from patches.toml"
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
const PAT = PATTERN;
const capParams = () => ({
  type: 'object',
  properties: {
    cdp_endpoint: {type: 'string', minLength: 1, pattern: PAT, description: 'CDP endpoint'},
    target_id: {type: 'string', minLength: 1},
    allowed_origins: {type: 'array', items: {type: 'string', minLength: 1}},
  },
  required: ['cdp_endpoint', 'target_id'],
  additionalProperties: false,
});
const chatBody = () => ({
  model: 'gpt-6.3-astra',
  messages: [{role: 'user', content: 'hi'}],
  stream: true,
  tools: [
    {type: 'function', function: {name: 'mcp__rea__capture_web_screenshot', description: 'Cap', parameters: capParams()}},
    {type: 'function', function: {name: 'plain_tool', description: 'Plain', parameters: {type: 'object', properties: {q: {type: 'string'}}}}},
  ],
});
const respBody = () => ({
  model: 'gpt-6.3-astra',
  input: 'hi',
  tools: [
    {type: 'function', name: 'mcp__rea__capture_web_screenshot', description: 'Cap', parameters: capParams()},
    {type: 'function', name: 'plain_tool', description: 'Plain', parameters: {type: 'object', properties: {q: {type: 'string'}}}},
  ],
});
const cdps = body => {
  const t = body.tools[0];
  return (t.function ? t.function.parameters : t.parameters).properties.cdp_endpoint;
};

// --- the report: chat-shaped body (ZCode -> 9router -> /responses) to api.xingchiapi.com
let original = chatBody(), snapshot = JSON.stringify(original);
let out = turn('https://api.xingchiapi.com/v1', original);
assert.deepEqual(cdps(out), {type: 'string', minLength: 1, description: 'CDP endpoint'}, 'pattern dropped, other keywords kept');
assert.equal(out.tools[0].function.description, 'Cap');
assert.equal(out.tools[0].function.name, 'mcp__rea__capture_web_screenshot');
assert.equal(out.tools[1], original.tools[1], 'clean tool reused by reference');
assert.equal(out.tools[0].function.parameters.required[0], 'cdp_endpoint');
assert.equal(out.tools[0].function.parameters.additionalProperties, false);
assert.equal(JSON.stringify(original), snapshot, 'request body must not be mutated (retry source + request log)');
assert.equal(out.model, original.model);
assert.deepEqual(out.messages, original.messages);

// --- same schema in Responses-native shape
out = turn('https://api.xingchiapi.com/v1', respBody());
assert.deepEqual(cdps(out), {type: 'string', minLength: 1, description: 'CDP endpoint'});
assert.equal(out.tools[0].parameters.properties.target_id.pattern, undefined);

// --- the other default origins and origin spellings
for (const base of ['https://api.xingchiapi.com/v1', 'https://xingchiapi.com/v1', 'https://www.xingchiapi.com/v1',
                    'https://api.keyruo.com/v1', 'https://API.XINGCHIAPI.COM:443/v1/', 'https://www.XINGCHIAPI.com:443/v1']) {
  assert.equal(cdps(turn(base, chatBody())).pattern, undefined, base);
}

// --- other origins, other routes: the very same body object comes back untouched
for (const base of ['https://api.openai.com/v1', 'https://agentrouter.org/v1', 'https://freegg.app/v1',
                    'https://api.xingchiapi.com.evil.example/v1', 'https://evil.example/api.xingchiapi.com/v1',
                    'https://apixingchiapi.com/v1', 'https://xingchiapi.com:444/v1', 'http://api.xingchiapi.com/v1',
                    'http://xingchiapi.com/v1', 'not a url']) {
  const b = chatBody();
  assert.equal(turn(base, b), b, base);
  assert.equal(cdps(turn(base, chatBody())).pattern, PAT, base);
}
// --- a listed origin on the chat route is untouched too (apiType chat; buildUrl -> /chat/completions)
for (const base of ['https://api.xingchiapi.com/v1', 'https://api.keyruo.com/v1']) {
  const b = chatBody();
  assert.equal(turn(base, b, {apiType: 'chat'}), b, 'chat completions keeps pattern: ' + base);
}

// --- the real 408-tool shape: every pattern anywhere in tool parameters goes, nothing else changes
const tool400 = {type: 'object', properties: {
  path: {type: 'string', pattern: PAT},
  origins: {type: 'array', items: {type: 'string', pattern: '^(?:[\\x2f\\\\]|[A-Za-z]:[\\x2f\\\\])[^\\x00]*$'}},
  fields: {type: 'object', patternProperties: {'^x-': {type: 'string', pattern: '^p_'}}, dependencies: {a: {properties: {b: {type: 'string', pattern: '^d_'}}}}},
  pattern: {type: 'string', pattern: '^[0-9a-f]{64}$', description: 'a property literally named pattern'},
  nested: {anyOf: [{type: 'object', properties: {id: {type: 'string', pattern: '^sess_[A-Za-z0-9_-]+$'}}},
                    {type: 'null'}]},
}, $defs: {inner: {type: 'string', pattern: '^unk_[0-9a-f]{64}$'}}, required: ['path']};
const big = {model: 'm', input: 'x', tools: [{type: 'function', name: 't', parameters: tool400}]};
out = turn('https://api.xingchiapi.com/v1', big);
const p = out.tools[0].parameters;
assert.equal(JSON.stringify(p).includes('"pattern":"'), false, 'no schema pattern keyword left: ' + JSON.stringify(p));
assert.deepEqual(p.properties.path, {type: 'string'}, 'other keywords kept');
assert.deepEqual(p.properties.pattern, {type: 'string', description: 'a property literally named pattern'}, 'property named pattern stays');
assert.equal(p.properties.nested.anyOf[0].properties.id.pattern, undefined);
assert.equal(p.$defs.inner.pattern, undefined);
assert.deepEqual(Object.keys(p.properties.fields.patternProperties), ['^x-'], 'patternProperties key (not keyword) kept');
assert.equal(p.properties.fields.patternProperties['^x-'].pattern, undefined, 'pattern inside a patternProperties schema goes');
assert.equal(p.properties.fields.dependencies.a.properties.b.pattern, undefined);
assert.deepEqual(p.required, ['path']);
assert.equal(JSON.stringify(big).includes('"pattern":"'), true, 'original still holds its patterns');
assert.equal(big.tools[0].parameters.properties.path.pattern, PAT, 'input still untouched');

// --- legacy functions[] array
const fnBody = {model: 'm', messages: [], functions: [{name: 'f', description: 'd', parameters: capParams()}]};
out = turn('https://api.xingchiapi.com/v1', fnBody);
assert.equal(out.functions[0].parameters.properties.cdp_endpoint.pattern, undefined);
assert.equal(out.functions[0].parameters.properties.target_id.minLength, 1);

// --- clean tools: body comes back as the same object (no needless copy)
{
  const clean = {model: 'm', input: 'x', tools: [{type: 'function', name: 'a', parameters: {type: 'object', properties: {x: {type: 'string'}}}},
                                                  {type: 'function', name: 'b', parameters: {}}]};
  assert.equal(turn('https://api.xingchiapi.com/v1', clean), clean);
}

// --- env knobs: off / empty disables, keyword list and origin list are live
const withEnv = (vars, fn) => { const old = {}; for (const [k, v] of Object.entries(vars)) { old[k] = process.env[k]; if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  try { return fn(); } finally { for (const [k, v] of Object.entries(old)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; } } };
for (const off of ['off', 'OFF', 'none', 'false', '0', 'no', '']) {
  const b = chatBody();
  assert.equal(withEnv({'9R_TOOL_SCHEMA_STRIP': off}, () => turn('https://api.xingchiapi.com/v1', b)), b, 'disabled by ' + JSON.stringify(off));
}
withEnv({'9R_TOOL_SCHEMA_STRIP': 'format'}, () => {
  const b = {model: 'm', input: 'x', tools: [{type: 'function', name: 't', parameters: {type: 'object', properties: {p: {type: 'string', format: 'uri', pattern: PAT}}}}]};
  const x = turn('https://api.xingchiapi.com/v1', b);
  assert.equal(x.tools[0].parameters.properties.p.format, undefined);
  assert.equal(x.tools[0].parameters.properties.p.pattern, PAT, 'pattern kept when not listed');
});
withEnv({'9R_TOOL_SCHEMA_STRIP': 'pattern, format'}, () => {
  const b = {model: 'm', input: 'x', tools: [{type: 'function', name: 't', parameters: {type: 'object', properties: {p: {type: 'string', format: 'uri', pattern: PAT}}}}]};
  const x = turn('https://api.xingchiapi.com/v1', b);
  assert.deepEqual(x.tools[0].parameters.properties.p, {type: 'string'});
});
withEnv({'9R_TOOL_SCHEMA_ORIGINS': '+https://relay.example.test'}, () => {
  assert.equal(cdps(turn('https://relay.example.test/v1', chatBody())).pattern, undefined, 'added origin');
  assert.equal(cdps(turn('https://api.xingchiapi.com/v1', chatBody())).pattern, undefined, 'defaults stay');
});
withEnv({'9R_TOOL_SCHEMA_ORIGINS': '-https://api.xingchiapi.com'}, () => {
  const b = chatBody();
  assert.equal(turn('https://api.xingchiapi.com/v1', b), b, 'dropped origin keeps pattern');
  assert.equal(cdps(turn('https://api.keyruo.com/v1', chatBody())).pattern, undefined, 'other defaults stay');
});
withEnv({'9R_TOOL_SCHEMA_ORIGINS': '+junk,-also junk,,https://x/v1'}, () => {
  assert.equal(cdps(turn('https://api.xingchiapi.com/v1', chatBody())).pattern, undefined, 'junk ignored');
});
console.log('TOOL-SCHEMA-STRIP-OK');
""".replace("PATTERN", json.dumps(_CAPTURE_PATTERN)).replace("JD", json.dumps(_JD)) \
   .replace("EXECUTOR", _executor_methods(_patched_source(patches)))
    _run_node(script, "TOOL-SCHEMA-STRIP-OK")


def test_literal_values_keep_their_keys():
    """default / examples / const / enum hold data, not schemas: a member literally named `pattern`
    (or any other listed keyword) must survive the walk. r1 (2026-12-25) recursed into them.
    dependentRequired joins them in r3 (2026-12-26): it maps property names to the names they
    need, so `pattern: ['flags']` there is a constraint, not a regex to strip."""
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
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
const creds = (base, apiType) => ({apiKey: 'fixture', providerSpecificData: {baseUrl: base, apiType}});
const turn = (base, body) => new Stub().transformRequest('m', body, true, creds(base, 'responses'));
const withEnv = (vars, fn) => { const old = {}; for (const [k, v] of Object.entries(vars)) { old[k] = process.env[k]; if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  try { return fn(); } finally { for (const [k, v] of Object.entries(old)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; } } };
const literal = () => ({
  type: 'object',
  properties: {q: {type: 'string', pattern: '^q$'}},
  default: {pattern: 'default-value', q: 'x'},
  examples: [{pattern: 'example-value'}],
  const: {pattern: 'const-value'},
  enum: [{pattern: 'enum-value'}, 'plain'],
  dependentRequired: {pattern: ['flags', 'mode'], other: ['q']},
});
const body = (parameters) => ({model: 'm', input: 'x', tools: [{type: 'function', name: 't', parameters}]});
const p = turn('https://api.xingchiapi.com/v1', body(literal())).tools[0].parameters;
assert.equal(p.properties.q.pattern, undefined, 'schema keyword still stripped');
assert.deepEqual(p.default, {pattern: 'default-value', q: 'x'});
assert.deepEqual(p.examples, [{pattern: 'example-value'}]);
assert.deepEqual(p.const, {pattern: 'const-value'});
assert.deepEqual(p.enum, [{pattern: 'enum-value'}, 'plain']);
assert.deepEqual(p.dependentRequired, {pattern: ['flags', 'mode'], other: ['q']}, 'dependency map kept whole');
// nested: a property schema with its own dependency map keeps the map, loses only the regex
withEnv({}, () => {
  const x = turn('https://api.xingchiapi.com/v1', body({type: 'object', properties: {
    outer: {type: 'object', pattern: '^o$', properties: {q: {type: 'string', pattern: '^q$'}}, dependentRequired: {q: ['pattern'], pattern: ['q']}},
  }})).tools[0].parameters;
  assert.deepEqual(x.properties.outer, {type: 'object', properties: {q: {type: 'string'}}, dependentRequired: {q: ['pattern'], pattern: ['q']}});
});
// a literal-holder name that is itself listed is still a keyword where a schema is expected
withEnv({'9R_TOOL_SCHEMA_STRIP': 'pattern, default'}, () => {
  const x = turn('https://api.xingchiapi.com/v1', body({...literal(), properties: {...literal().properties, default: {type: 'string', pattern: '^d$'}}})).tools[0].parameters;
  assert.equal('default' in x, false, 'default stripped at schema position');
  assert.deepEqual(x.properties.default, {type: 'string'}, 'property named default stays, its pattern goes');
  assert.deepEqual(x.examples, [{pattern: 'example-value'}]);
});
console.log('TOOL-SCHEMA-LITERALS-OK');
""".replace("JD", json.dumps(_JD)).replace("EXECUTOR", _executor_methods(_patched_source(patches)))
    _run_node(script, "TOOL-SCHEMA-LITERALS-OK")
