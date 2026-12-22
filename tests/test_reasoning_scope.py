import json
import shutil
import subprocess

import pytest

import engine
from test_catalog_05123 import require_target_build

_TRANSFORM_HEAD = ("transformRequest(a,b,c,d){let e=this.applyJsonSchemaFallback("
                   "this.applyNousAttribution(a,b,c,d));")
_ITEM_HEAD = 'let b=function(a){if(!a||"object"!=typeof a)return null;'


def _installed_chunk(anchor: str) -> str:
    """The one server chunk that holds the anchor. Chunks are renamed and moved between
    builds (the compatible executor: 318.js -> 7373.js -> 5330.js), so never a file name."""
    require_target_build()
    hits = [f for f in sorted((engine.build_dir() / "server" / "chunks").glob("*.js"))
            if anchor in f.read_text(encoding="utf-8")]
    # 0.6.5 duplicates some modules into chunks/6492.js (shared chunk); prefer the real module copy.
    real = [f for f in hits if f.name != "6492.js"]
    if real:
        hits = real
    assert len(hits) == 1, [f.name for f in hits]
    return hits[0].read_text(encoding="utf-8")


def _run_node(script: str, marker: str) -> None:
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node"], input=script, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and marker in r.stdout, r.stderr or r.stdout


def _applied(source: str, patch) -> str:
    if patch.replace not in source:
        assert source.count(patch.find) == 1, patch.id
        source = source.replace(patch.find, patch.replace)
    return source


def _cut(source: str, start: str, end: str) -> str:
    i = source.index(start)
    return source[i:source.index(end, i)]


def _reasoning_item_fn(converter: str) -> str:
    """Return the openai->responses reasoning-item closure as source (installed 9777.js)."""
    return _cut(converter, _ITEM_HEAD, "}(a);b&&e.input.push(b)}")[len("let b="):] + "}"


# module 57647: picks /responses vs /chat/completions from apiType or provider id
_JD = 'function k(a,b=null){let c=b?.providerSpecificData?.apiType;return"chat"===c||"responses"===c?c:"string"==typeof a&&a.includes("responses")?"responses":"chat"}'


def _executor_methods(source: str) -> str:
    """transformRequest + buildUrl of the installed compatible executor (module 96179, 37888
    since 0.6.1); both follow the first method of the class."""
    module = source[source.index(_TRANSFORM_HEAD):]
    methods = _cut(module, _TRANSFORM_HEAD, "applyNousAttribution(a,b,c,d){")
    methods += _cut(module, "buildUrl(a,b,c=0,d=null){let e=d?.runtimeTransport;", "resolveAuthDescriptor(){")
    return methods


def test_reasoning_text_replay_is_scoped_to_origins_that_require_it():
    """freegg.app /v1/responses 400 'Invalid input[2].content: array too long. Expected an array
    with maximum length 0' (2026-12-04; same invalid body retried on 4 keys, then 5s key lock).

    responses-reasoning-text-replay thêm content:[{reasoning_text}] cho MỌI đích vì
    AgentRouter/deepseek đòi reasoning_text được gửi lại. freegg.app từ chối đúng trường đó.
    Sửa ở executor compatible: chỉ bỏ content khi URL đích là origin https://freegg.app."""
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    source = _applied(_installed_chunk(_TRANSFORM_HEAD), patches["openai-compatible-agentrouter-ua-executor"])
    source = _applied(source, patches["responses-reasoning-text-scope"])
    item = _reasoning_item_fn(_applied(_installed_chunk(_ITEM_HEAD), patches["responses-reasoning-text-replay"]))
    script = r"""
const assert = require('node:assert/strict');
const h = {Du: {REASONING: 'reasoning', SUMMARY_TEXT: 'summary_text'},jD: Function('a', 'b', 'return (' + JD + ')(a, b)')};
// the installed item closure, with the AgentRouter replay patch applied
const item = Function('h', 'return (' + ITEM + ')')(h);
// installed compatible-executor methods; cross-module helpers are the real 57647
// (URL apiType picker) and identity stubs for the param-quirk / reasoning-inject passes
const n = {c: (provider, model, body) => body};   // 74379: provider param quirks
const m = {Z: ({body}) => body};                  // 86724: reasoning inject
const o = {_3: body => body};                     // 55399: claude-format quirk pass (0.6.1); a
                                                  // non-claude format comes back untouched
class Stub {
  constructor() { this.provider = 'openai-compatible-fixture'; this.config = {}; }
  applyNousAttribution(a, b) { return b; }
  applyJsonSchemaFallback(a) { return a; }
  EXECUTOR
}
const creds = base => ({apiKey: 'fixture', providerSpecificData: {baseUrl: base, apiType: 'responses'}});
const turn = (base, body) => new Stub().transformRequest('m', body, true, creds(base));
const msg = (role, text) => ({type: 'message', role, content: [{type: role === 'user' ? 'input_text' : 'output_text', text}]});
const reasoning = {role: 'assistant', content: 'a', reasoning_content: 'plan', reasoning_encrypted_content: 'enc'};
const bodyOf = extra => ({model: 'm', input: [msg('user', 'q'), item(reasoning), ...extra], stream: true, store: false});
// --- the report: freegg rejects a non-empty reasoning.content
let body = turn('https://freegg.app/v1', bodyOf([]));
assert.equal(body.input[1].content, undefined, 'freegg: reasoning.content dropped');
assert.deepEqual(body.input[1].summary, [{type: 'summary_text', text: 'plan'}], 'freegg: summary kept');
assert.equal(body.input[1].encrypted_content, 'enc', 'freegg: encrypted_content kept');
assert.equal(body.input[0].content[0].text, 'q', 'ordinary message kept');
// --- every other origin keeps the AgentRouter/deepseek behaviour
const want = [{type: 'reasoning_text', text: 'plan'}];
for (const base of ['https://agentrouter.org', 'https://api.openai.com/v1', 'https://api.xingchiapi.com',
                    'https://freegg.app.evil.example', 'https://evil.example/freegg.app',
                    'https://freegg.app:444/v1', 'http://freegg.app/v1']) {
  assert.deepEqual(turn(base, bodyOf([])).input[1].content, want, base);
}
for (const base of ['https://freegg.app/v1', 'https://freegg.app/v1/', 'https://freegg.app', 'https://FREEGG.APP/v1']) {
  assert.equal(turn(base, bodyOf([])).input[1].content, undefined, base);
}
// --- freegg: non-reasoning items keep their own content arrays; tools untouched
const image = {type: 'message', role: 'user', content: [{type: 'input_image', image_url: 'data:image/png;base64,AA=='}]};
const tools = [{type: 'function', name: 'Read', parameters: {}}];
body = turn('https://freegg.app/v1', {...bodyOf([
  {type: 'function_call', call_id: 'c1', name: 'Read', arguments: '{}'},
  {type: 'function_call_output', call_id: 'c1', output: 'ok'}, image]), tools});
assert.deepEqual(body.input.map(x => x.type), ['message', 'reasoning', 'function_call', 'function_call_output', 'message']);
assert.equal(body.input[1].content, undefined);
assert.deepEqual(body.input[4].content, image.content, 'image message content untouched');
assert.deepEqual(body.tools, tools, 'tools untouched');
// --- untouched shapes: chat body, empty/non-array input
for (const other of [{model: 'm', messages: [{role: 'assistant', content: 'a', reasoning_content: 'plan'}]},
                     {model: 'm', input: []}, {model: 'm'}, {model: 'm', input: 'x'}]) {
  assert.deepEqual(turn('https://freegg.app/v1', structuredClone(other)), other, JSON.stringify(other));
}
// --- the original body must not be mutated (request log + retry source)
const original = bodyOf([]);
const snapshot = JSON.stringify(original);
turn('https://freegg.app/v1', original);
assert.equal(JSON.stringify(original), snapshot);
console.log('REASONING-SCOPE-OK');
""".replace("ITEM", json.dumps(item)).replace("JD", json.dumps(_JD))        .replace("EXECUTOR", _executor_methods(source))
    _run_node(script, "REASONING-SCOPE-OK")
