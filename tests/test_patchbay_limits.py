"""PatchBay (https://patchbay.cv) hard request limits: at most 32 tools, at most 100
messages (their docs; measured 2026-12-12 with the configured key: 32 tools -> 200,
33 -> 400 invalid_tools; 100 messages -> 200, 101 -> 400 too_many_messages).

Report 2026-12-12 10:10:59: an agent client sent 94 MSG / 61 TOOL, every request got
400 invalid_tools, the classifier locked Key 1 for the model for 5s and the combo logged
"all 1 accounts locked" before moving to the next model.

tools-cap-patchbay: when the destination origin is exactly https://patchbay.cv, send
only the first 32 tools, in client order, without touching the request body.

Report 2026-12-12 14:26:08 (r2): with the tool cap in place the same agent sent 102 MSG /
73 TOOL and got 400 too_many_messages ("A request may contain at most 100 messages"). The
same wrapper now slides the message window: leading system prompts plus the newest
messages, at most 100 in total, opened on a user turn so no tool result is orphaned and
no assistant(tool_calls) -> tool pair is split. payload-too-large-no-lock still returns
at once for the codes the router cannot avoid (tested in tests/test_payload_too_large.py)."""
from test_reasoning_scope import _JD, _applied, _executor_methods, _installed_chunk, _run_node

import engine


def test_tools_are_capped_to_32_only_for_patchbay():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    # the installed chunk may still carry r1 of the cap: normalise it exactly like a real apply
    texts = {"7373.js": _installed_chunk("7373.js")}
    engine._migrate_texts(texts, list(patches.values()))
    source = texts["7373.js"]
    source = _applied(source, patches["openai-compatible-agentrouter-ua-executor"])
    source = _applied(source, patches["responses-reasoning-text-scope"])      # same function, earlier order
    source = _applied(source, patches["tools-cap-patchbay"])
    methods = _executor_methods(source)
    script = r"""
const assert = require('node:assert/strict');
// installed compatible-executor methods (transformRequest + buildUrl) with the freegg
// scope patch and the PatchBay cap applied; helpers as in test_reasoning_scope
const h = {jD: Function('a', 'b', 'return (' + JD + ')(a, b)')};
const n = {c: (provider, model, body) => body};
const seen = [];
const m = {Z: ({body}) => (seen.push(body), body)};   // 86724: what the transport hook receives
class Stub {
  constructor(provider = 'openai-compatible-fixture') { this.provider = provider; this.config = {}; }
  applyNousAttribution(a, b) { return b; }
  applyJsonSchemaFallback(a) { return a; }
  EXECUTOR
}
const creds = (base, apiType = 'chat') => ({apiKey: 'fixture', providerSpecificData: {baseUrl: base, apiType}});
const turn = (base, body, extra = {}) =>
  new Stub(extra.provider).transformRequest('m', body, true, creds(base, extra.apiType));
const tool = i => ({type: 'function', function: {name: 'tool_' + i, parameters: {}}});
const flat = i => ({type: 'function', name: 'tool_' + i, parameters: {}});
const body61 = () => ({model: 'm', messages: [{role: 'user', content: 'hi'}], stream: true,
                       tools: Array.from({length: 61}, (_, i) => tool(i))});
const kept = Array.from({length: 32}, (_, i) => 'tool_' + i);

// --- the report: 61 tools to PatchBay -> exactly the first 32, in client order
const original = body61(), snapshot = JSON.stringify(original);
let before;
let out = turn('https://patchbay.cv/v1', original);
assert.equal(out.tools.length, 32);
assert.deepEqual(out.tools.map(t => t.function.name), kept);
assert.equal(out.tools[0], original.tools[0], 'tool definitions are reused, not rebuilt');
assert.equal(JSON.stringify(original), snapshot, 'request body must not be mutated (retry source + request log)');
assert.equal(seen.at(-1).tools.length, 32, 'the transport hook receives the capped body');
// --- same origin, other base-URL spellings
for (const base of ['https://patchbay.cv', 'https://patchbay.cv/v1/', 'https://PATCHBAY.CV/v1',
                    'https://patchbay.cv/api/v1', 'https://patchbay.cv/v1//']) {
  assert.equal(turn(base, body61()).tools.length, 32, base);
}
// --- every other destination keeps all tools (the very same array object)
for (const base of ['https://patchbay.cv.evil.example/v1', 'https://evil.example/patchbay.cv/v1',
                    'https://apipatchbay.cv/v1', 'http://patchbay.cv/v1', 'https://patchbay.cv:444/v1',
                    'https://agentrouter.org/v1', 'https://freegg.app/v1', 'https://api.xingchiapi.com/v1',
                    'not a url']) {
  const b = body61();
  assert.equal(turn(base, b).tools, b.tools, base);
}
// --- at or below the cap: untouched
for (const count of [0, 1, 31, 32]) {
  const b = {...body61(), tools: Array.from({length: count}, (_, i) => tool(i))};
  assert.equal(turn('https://patchbay.cv/v1', b).tools, b.tools, String(count));
}
// --- forced tool_choice: capped unless it names a tool that would be dropped
const forced = name => ({type: 'function', function: {name}});
let b = {...body61(), tool_choice: forced('tool_5')};
out = turn('https://patchbay.cv/v1', b);
assert.equal(out.tools.length, 32, 'forced tool inside the kept set');
assert.deepEqual(out.tool_choice, forced('tool_5'));
for (const choice of ['auto', 'none', 'required', {type: 'auto'}, {type: 'function', function: {}}]) {
  assert.equal(turn('https://patchbay.cv/v1', {...body61(), tool_choice: choice}).tools.length, 32, JSON.stringify(choice));
}
b = {...body61(), tool_choice: forced('tool_40')};
assert.equal(turn('https://patchbay.cv/v1', b).tools.length, 61,
  'forced tool beyond the cap: request left intact so the provider answers a plain invalid_tools');
// --- other provider families keep every tool even when pointed at the same origin
for (const provider of ['anthropic-compatible-x', 'workbuddy', 'openai-responses-x']) {
  b = body61();
  assert.equal(turn('https://patchbay.cv/v1', b, {provider}).tools, b.tools, provider);
}
// --- Responses API on the same origin: flat tool names, same cap
b = {model: 'm', input: [{role: 'user', content: 'q'}], stream: true,
     tools: Array.from({length: 40}, (_, i) => flat(i))};
out = turn('https://patchbay.cv/v1', b, {apiType: 'responses'});
assert.equal(out.tools.length, 32);
assert.deepEqual(out.tools.map(t => t.name), kept);
assert.equal(turn('https://patchbay.cv/v1', {...b, tool_choice: {type: 'function', name: 'tool_39'}},
  {apiType: 'responses'}).tools.length, 40, 'responses: forced tool beyond the cap');
// --- messages: more than 100 to PatchBay -> leading system prompt(s) + the newest ones, at most 100
const msg = role => ({role, content: role});
const chatU = n => Array.from({length: n}, (_, i) => [msg('user'), msg('assistant')][i % 2]);
const chatA = n => Array.from({length: n}, (_, i) => [msg('assistant'), msg('user')][i % 2]);
const call = (id, n) => ({role: 'assistant', content: null,
                          tool_calls: Array.from({length: n}, (_, k) => ({id: id + '_' + k, type: 'function', function: {name: 'tool_0', arguments: '{}'}}))});
const results = (id, n) => Array.from({length: n}, (_, k) => ({role: 'tool', tool_call_id: id + '_' + k, content: 'r'}));
// every kept tool result answers the assistant message right in front of it
const wellFormed = ms => ms.every((m, k) => {
  if (m.role !== 'tool') return true;
  let j = k - 1;
  while (j >= 0 && ms[j].role === 'tool') j--;
  return j >= 0 && ms[j].role === 'assistant' && ms[j].tool_calls?.some(t => t.id === m.tool_call_id);
});
// a) 102 messages: the system prompt + the newest 99, window opened on a user turn
b = {...body61(), messages: [msg('system'), ...chatU(101)]};
before = JSON.stringify(b);
out = turn('https://patchbay.cv/v1', b);
assert.equal(out.messages.length, 100);
assert.equal(out.messages[0], b.messages[0], 'the system prompt is kept');
assert.deepEqual(out.messages.slice(1), b.messages.slice(3));
assert.equal(out.messages[1].role, 'user');
assert.equal(out.messages.at(-1), b.messages.at(-1), 'the newest message is still the newest');
assert.equal(JSON.stringify(b), before, 'request body must not be mutated');
assert.equal(seen.at(-1).messages.length, 100, 'the transport hook receives the windowed body');
// b) both system prompts are kept; a cut that lands on an assistant reply moves on to the next user turn
b = {...body61(), messages: [msg('system'), msg('system'), ...chatA(150)]};   // 152 messages
out = turn('https://patchbay.cv/v1', b);
assert.equal(out.messages[0], b.messages[0]);
assert.equal(out.messages[1], b.messages[1]);
assert.equal(out.messages[2].role, 'user');
assert.ok(out.messages.length <= 100 && out.messages.length >= 98, String(out.messages.length));
assert.equal(out.messages.at(-1), b.messages.at(-1));
// c) a cut inside a batch of tool results with a later user turn: never open on an orphan result
b = {...body61(), messages: [msg('system'), msg('user'), call('a', 60), ...results('a', 60), ...chatU(40)]};
out = turn('https://patchbay.cv/v1', b);
assert.equal(out.messages.length, 41);                      // the system prompt + the 40 after the batch
assert.equal(out.messages[1].role, 'user');
assert.ok(!out.messages.some(m => m.role === 'tool'), 'the whole tool batch lies before the window');
// d) the current agentic turn is longer than the rest and no user turn follows the cut:
//    the window opens on an assistant message that still carries its own tool results
b = {...body61(), messages: [msg('system'), msg('user'), call('a', 40), ...results('a', 40),
                             call('b', 40), ...results('b', 40), call('c', 40), ...results('c', 40), msg('assistant')]};
out = turn('https://patchbay.cv/v1', b);
assert.equal(out.messages.length, 84);
assert.equal(out.messages[1], b.messages[43]);
assert.equal(out.messages[1].role, 'assistant');
assert.ok(wellFormed(out.messages));
assert.equal(out.messages.at(-1), b.messages.at(-1));
// e) nothing valid to cut away (everything after the cut is one batch of results): left as is
b = {...body61(), messages: [msg('system'), msg('user'), call('a', 150), ...results('a', 150)]};
assert.equal(turn('https://patchbay.cv/v1', b).messages, b.messages);
// --- at or below the cap: untouched (the very same array object)
for (const count of [0, 1, 99, 100]) {
  const ms = Array.from({length: count}, () => msg('user'));
  assert.equal(turn('https://patchbay.cv/v1', {...body61(), messages: ms}).messages, ms, String(count));
}
// --- every other destination keeps the whole history
for (const base of ['https://patchbay.cv.evil.example/v1', 'https://freegg.app/v1', 'not a url']) {
  const ms = chatU(150);
  assert.equal(turn(base, {...body61(), messages: ms}).messages, ms, base);
}
// --- both limits in one request: 61 tools and 150 messages
b = {...body61(), messages: [msg('system'), ...chatU(150)]};
out = turn('https://patchbay.cv/v1', b);
assert.equal(out.tools.length, 32);
assert.ok(out.messages.length <= 100 && out.messages.length >= 98, String(out.messages.length));
assert.equal(out.messages[0].role, 'system');
// --- Responses API on the same origin carries `input`, not `messages`: left as is
b = {model: 'm', input: chatU(150), stream: true, tools: [flat(0)]};
out = turn('https://patchbay.cv/v1', b, {apiType: 'responses'});
assert.equal(out.input, b.input);
// --- untouched shapes
for (const other of [{model: 'm', messages: [{role: 'user', content: 'hi'}]}, {model: 'm', tools: 'x'},
                     {model: 'm', tools: null}, {model: 'm'}, null]) {
  assert.deepEqual(turn('https://patchbay.cv/v1', structuredClone(other)), other, JSON.stringify(other));
}
console.log('PATCHBAY-TOOLS-CAP-OK');
""".replace("JD", _JD).replace("EXECUTOR", methods)
    _run_node(script, "PATCHBAY-TOOLS-CAP-OK")
