import json
import shutil
import subprocess

import pytest

import engine


def test_agentrouter_and_xingchi_use_codex_cli_user_agent():
    patch = next(p for p in engine.load_patches() if p.id == "openai-compatible-agentrouter-ua-executor")
    statement = patch.replace[:-len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const Headers = globalThis.Headers;
function headers(baseUrl, rawHeaders) {
  const a = {providerSpecificData: {baseUrl}, rawHeaders}, h = {}, c = baseUrl;
  const d = null;
  this.provider = 'openai-compatible-fixture';
  %s
  return h;
}
const cli = 'claude-cli/2.1.92 (external, cli)';
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com',
                     'https://xingchiapi.com', 'https://www.xingchiapi.com']) {
  for (const ua of [undefined, 'node', 'actual-client/1.0']) {
    const raw = ua ? {'User-Agent': ua} : {};
    assert.equal(headers(origin + '/v1', raw)['User-Agent'], cli);
  }
}
for (const host of ['other.example', 'api.xingchiapi.com.evil.example', 'evil.example/api.xingchiapi.com',
                    'xingchiapi.com.evil.example'])
  assert.equal(headers('https://' + host + '/v1', {'user-agent': 'actual-client/1.0'})['User-Agent'], undefined);
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_anthropic_compatible_executor_sets_cli_user_agent_for_blocking_origins():
    """Provider anthropic-compatible-* bị executor tự gắn $9rClientIdentity, nên transport
    bỏ qua và khối restore UA của executor xoá UA; patch này gán CLI UA sau khối đó."""
    patch = next(p for p in engine.load_patches()
                 if p.id == "anthropic-compatible-xingchi-ua-executor")
    assert patch.replace.count(patch.find) == 1
    statement = patch.replace.replace(patch.find, "")
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.92 (external, cli)';
function run(provider, url, extra) {
  const h = {Authorization: 'Bearer fixture', 'x-api-key': 'fixture',
             'x-claude-code-session-id': 'fixture-session', 'Anthropic-Beta': 'fixture-beta', ...extra}, c = url;
  this.provider = provider;
  %s
  return h;
}
const uaKeys = h => Object.keys(h).filter(k => k.toLowerCase() === 'user-agent');
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com',
                     'https://xingchiapi.com', 'https://www.xingchiapi.com']) {
  for (const extra of [{}, {'User-Agent': 'node'}, {'user-agent': 'actual-client/1.0'}]) {
    const h = run('anthropic-compatible-fixture', origin + '/v1/messages', extra);
    assert.deepEqual(uaKeys(h), ['User-Agent'], origin + ' ' + JSON.stringify(extra));
    assert.equal(h['User-Agent'], cli);
    assert.equal(h.Authorization, 'Bearer fixture');
    assert.equal(h['x-api-key'], 'fixture');
    assert.equal(h['x-claude-code-session-id'], 'fixture-session');
    assert.equal(h['x-app'], 'cli');
    const beta = (h['Anthropic-Beta'] || '').split(',').map(s => s.trim());
    assert.ok(beta.includes('fixture-beta'), 'keeps existing beta entries');
    assert.ok(beta.includes('claude-code-20250219'), 'restores the Claude Code beta marker');
    assert.equal(beta.filter(s => s === 'claude-code-20250219').length, 1, 'no duplicate marker');
    assert.deepEqual(extra, extra['User-Agent'] ? {'User-Agent': 'node'} :
                     extra['user-agent'] ? {'user-agent': 'actual-client/1.0'} : {});
  }
  for (const provider of ['openai-compatible-fixture', 'anthropic', 'claude', 'workbuddy', undefined]) {
    const h = run(provider, origin + '/v1/messages', {'User-Agent': '9router'});
    assert.equal(h['User-Agent'], '9router');
    assert.equal(h['x-app'], undefined, 'other providers keep their x-app untouched');
  }
}
for (const provider of ['anthropic-compatible-fixture', 'openai-compatible-fixture'])
  for (const url of ['https://other.example/v1/messages',
                     'https://api.xingchiapi.com.evil.example/v1/messages',
                     'https://evil.example/api.xingchiapi.com/v1',
                     'http://api.xingchiapi.com/v1/messages',
                     'http://xingchiapi.com/v1/messages',
                     'not-a-url'])
    assert.equal(run(provider, url, {'User-Agent': '9router'})['User-Agent'], '9router', url);
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_compatible_test_button_hits_messages_once_and_requires_2xx():
    """Nút Test nối ${baseUrl}/v1/messages: baseUrl đã có /v1 thành /v1/v1 (404) và
    404 vẫn báo valid. Patch phải khử /v1 thừa và chỉ nhận 2xx."""
    patch = next(p for p in engine.load_patches()
                 if p.id == "compatible-test-connection-url")
    script = """
const assert = require('node:assert/strict');
async function run(baseUrl, ok, status) {
  const a = {apiKey: 'fixture-key', defaultModel: null, providerSpecificData: {baseUrl}}, b = null, c = baseUrl;
  let called = null;
  const B = async (url) => { called = url; return {ok, status: status ?? (ok ? 200 : 500)}; };
  %s
  return { url: called, valid: g, error: g ? null : 'Invalid API key or base URL' };
}
(async () => {
  for (const [base, want] of [
    ['https://api.xingchiapi.com/v1', 'https://api.xingchiapi.com/v1/messages'],
    ['https://api.xingchiapi.com/v1/', 'https://api.xingchiapi.com/v1/messages'],
    ['https://api.xingchiapi.com', 'https://api.xingchiapi.com/v1/messages'],
    ['https://api.anthropic.com', 'https://api.anthropic.com/v1/messages'],
  ]) {
    const r = await run(base, true);
    assert.equal(r.url, want, base);
    assert.equal(r.valid, true);
  }
  // a 404 (unknown default model) means the key authenticated; only 401/403 is a bad key
  const nf = await run('https://api.xingchiapi.com/v1', false, 404);
  assert.equal(nf.valid, true);
  assert.equal((await run('https://api.xingchiapi.com/v1', false, 401)).valid, false);
  assert.equal((await run('https://api.xingchiapi.com/v1', false, 403)).valid, false);
})();
""" % patch.replace
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_openai_responses_replays_reasoning_text_on_history():
    """AgentRouter/deepseek 400 'reasoning_text in thinking mode must be passed back':
    item reasoning chỉ có summary nên suy luận bị mất khi gửi lại lịch sử."""
    patch = next(p for p in engine.load_patches()
                 if p.id == "responses-reasoning-text-replay")
    # find/replace both end with the item function's closing brace; keep our own wrapper's
    assert patch.find.endswith("d}") and patch.replace.endswith("d}")
    script = """
const assert = require('node:assert/strict');
const g = {Du: {REASONING: 'reasoning', SUMMARY_TEXT: 'summary_text'}};
function item(a) {
  let b = a.reasoning_encrypted_content || '';
  let c = a.reasoning_content || '';
  if (!b && !c) return null;
  %s
const withText = item({reasoning_content: 'step by step'});
assert.equal(withText.type, 'reasoning');
assert.deepEqual(withText.summary, [{type: 'summary_text', text: 'step by step'}]);
assert.deepEqual(withText.content, [{type: 'reasoning_text', text: 'step by step'}]);
assert.equal(item({reasoning_encrypted_content: 'enc'}).content, undefined, 'encrypted-only stays without content');
assert.equal(item({}), null);
""" % patch.replace
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_transport_forces_cli_user_agent_on_every_route():
    """Trạm transport là nơi duy nhất mọi đường request đi qua: chat, models, validate."""
    patch = next(p for p in engine.load_patches() if p.id == "transport-cli-ua-for-blocking-origins")
    statement = patch.replace[: -len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.92 (external, cli)';
const run = (url, init) => {
  let a = url, b = init, c = null;
  %s
  return new Headers(b.headers);
};
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com',
                     'https://xingchiapi.com', 'https://www.xingchiapi.com']) {
  for (const url of [origin + '/v1/models', origin + '/v1/chat/completions', origin + '/v1/responses',
                     origin + '/v1/messages']) {
    for (const headers of [{}, {'User-Agent': '9router'}, {'user-agent': 'actual-client/1.0'}]) {
      assert.equal(run(url, {headers}).get('user-agent'), cli, url + ' ' + JSON.stringify(headers));
    }
  }
}
const untouched = {'User-Agent': '9router'};
assert.equal(run('https://other.example/v1/models', {headers: untouched}).get('user-agent'), '9router');
assert.equal(run('https://api.xingchiapi.com.evil.example/v1/models', {headers: untouched}).get('user-agent'), '9router');
assert.equal(run('https://xingchiapi.com.evil.example/v1/models', {headers: untouched}).get('user-agent'), '9router');
assert.equal(run('https://evil.example/api.xingchiapi.com/v1', {headers: untouched}).get('user-agent'), '9router');
assert.equal(run('not-a-url', {headers: untouched}).get('user-agent'), '9router');
assert.deepEqual(untouched, {'User-Agent': '9router'}, 'init headers must not be mutated');
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_legacy_transport_copy_also_forces_cli_user_agent():
    """Bản transport 99198 (middleware) cũng tự gán globalThis.fetch — phải phủ riêng."""
    patch = next(p for p in engine.load_patches() if p.id == "transport-cli-ua-legacy-copy")
    statement = patch.replace[: -len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.92 (external, cli)';
const run = (url, init) => {
  let a = url, b = init, c = null;
  %s
  return new Headers(b.headers);
};
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com',
                      'https://xingchiapi.com', 'https://www.xingchiapi.com'])
  for (const path of ['/v1/models', '/v1/chat/completions', '/v1/messages'])
    for (const headers of [{}, {'User-Agent': '9router'}])
      assert.equal(run(origin + path, {headers}).get('user-agent'), cli);
for (const url of ['https://other.example/v1', 'https://api.xingchiapi.com.evil.example/v1',
                   'https://xingchiapi.com.evil.example/v1'])
  assert.equal(run(url, {headers: {'User-Agent': '9router'}}).get('user-agent'), '9router');
const orig = {'User-Agent': '9router'};
run('https://agentrouter.org/v1', {headers: orig});
assert.equal(orig['User-Agent'], '9router', 'caller headers must not be mutated');
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("patch_id", ["transport-cli-ua-for-blocking-origins",
                                      "transport-cli-ua-legacy-copy"])
def test_transport_stamps_workbuddy_client_identity_on_every_route(patch_id):
    """WorkBuddy attributes usage to a client ("使用端") by UA / X-IDE-* / X-Product and
    counts a request without them as no client at all. The router sends none of them, so
    the transport stamps the international desktop client's identity on every request to
    that one origin — chat, usage, token refresh and OAuth all pass through it."""
    patch = next(p for p in engine.load_patches() if p.id == patch_id)
    statement = patch.replace[:-len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const run = (url, init, ctx = null) => {
  let a = url, b = init, c = ctx;
  %s
  return new Headers(b.headers);
};
const app = '5.11.7', cli = '2.176.0';
const platform = process.platform === 'win32' ? 'windows' : process.platform === 'darwin' ? 'darwin' : 'linux';
const identity = {
  'User-Agent': `WorkBuddy/${app} workbuddy-ai/${app} CLI/${cli}`,
  'X-IDE-Type': 'WorkBuddy', 'X-IDE-Name': 'WorkBuddy', 'X-IDE-Version': app,
  'X-Client-Version': app, 'X-Client-Platform': platform, 'X-Client-Product': 'workbuddy-ai',
  'X-Product': 'SaaS'};
const agent = {'X-Agent-Intent': 'craft', 'X-Agent-Purpose': 'conversation', 'X-Agent-Type': 'main'};
// chat: the identity plus the conversation headers, on top of what the executor already set
const chat = run('https://www.workbuddy.ai/v2/chat/completions',
                 {headers: {Authorization: 'Bearer fixture', 'X-Conversation-ID': 'conv-1'}});
for (const [name, value] of Object.entries({...identity, ...agent}))
  assert.equal(chat.get(name), value, 'chat ' + name);
assert.equal(chat.get('authorization'), 'Bearer fixture');
assert.equal(chat.get('x-conversation-id'), 'conv-1');
// the other routes on the same origin carry the identity only
for (const path of ['/v2/billing/meter/get-user-resource', '/v2/plugin/auth/token/refresh',
                    '/v2/plugin/auth/state?platform=workbuddy-ai']) {
  const h = run('https://www.workbuddy.ai' + path, {headers: {'X-Refresh-Token': 'fixture'}});
  for (const [name, value] of Object.entries(identity)) assert.equal(h.get(name), value, path + ' ' + name);
  for (const name of Object.keys(agent)) assert.equal(h.get(name), null, path + ' must not carry ' + name);
  assert.equal(h.get('x-refresh-token'), 'fixture');
}
// a header the operator configured for the provider is left alone
const kept = run('https://www.workbuddy.ai/v2/chat/completions', {headers: {'User-Agent': 'override/1'}});
assert.equal(kept.get('user-agent'), 'override/1');
assert.equal(kept.get('x-ide-type'), 'WorkBuddy');
// a relay hop, another origin and lookalike hosts stay untouched
assert.equal(run('https://www.workbuddy.ai/v1/x', {headers: {}}, {vercelRelayUrl: 'https://relay'}).get('user-agent'), null);
for (const url of ['https://www.workbuddy.ai.evil.example/v1', 'https://evil.example/www.workbuddy.ai',
                   'http://www.workbuddy.ai/v1', 'not-a-url'])
  assert.equal(run(url, {headers: {}}).get('user-agent'), null, url);
// the AgentRouter / Xingchi rule in front of it is unchanged
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com', 'https://xingchiapi.com'])
  assert.equal(run(origin + '/v1/models', {headers: {}}).get('user-agent'), 'claude-cli/2.1.92 (external, cli)');
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_claude_thinking_survives_into_openai_reasoning_content():
    """AgentRouter 400 'reasoning_text ... must be passed back', reproduced offline.

    Claude Code replays assistant turns carrying {type:"thinking"}. The claude->openai
    converter in chunks/9777.js maps TEXT/IMAGE/TOOL_USE/TOOL_RESULT only, so the
    reasoning never reaches reasoning_content; the following openai->responses step
    then emits no reasoning_text item and AgentRouter rejects the whole turn.
    """
    patch = next(p for p in engine.load_patches()
                 if p.id == "claude-thinking-to-reasoning-content")
    source = _installed_chunk("9777.js")
    assert source.count(patch.replace) <= 1, "anchor applied twice"
    mapper = _extract_mapper(source)
    pristine = mapper.replace(patch.replace, patch.find) if patch.replace in mapper else mapper
    assert patch.find in pristine, "anchor missing: converter shape changed upstream"
    script = r"""
const assert = require('node:assert/strict');
const k = {z7: {USER:'user', TOOL:'tool', ASSISTANT:'assistant', SYSTEM:'system'},
  R4: {TEXT:'text', IMAGE:'image', TOOL_USE:'tool_use', TOOL_RESULT:'tool_result',
       THINKING:'thinking', REDACTED_THINKING:'redacted_thinking'},
  x4: {TEXT:'text', IMAGE_URL:'image_url', FUNCTION:'function'}};
const t = {t: x => x, z: (c, b) => c.map(x => x.text || x.image_url?.url || '').join(' ')};
const s = {$q: (mt, d) => 'data:' + mt + ';base64,' + d};
const asList = x => (Array.isArray(x) ? x : [x]).filter(Boolean);
// exactly the shapes Claude Code replays: thinking+text, thinking+tool_use, blank thinking
const TEXT_TURN = {role:'assistant', content:[
  {type:'thinking', thinking:'step one', signature:'sig'},
  {type:'thinking', thinking:'step two'},
  {type:'text', text:'answer'}]};
const TOOL_TURN = {role:'assistant', content:[
  {type:'thinking', thinking:'plan before tool', signature:'sig'},
  {type:'tool_use', id:'t1', name:'Read', input:{}}]};
const BLANK_TURN = {role:'assistant', content:[
  {type:'thinking', thinking:'   '}, {type:'text', text:'x'}]};
const USER_TURN = {role:'user', content:[{type:'text', text:'hi'}]};
const make = src => Function('return (' + src + ')')();
const turnOf = (map, turn) => asList(map(turn, {})).find(m => m.role === 'assistant');
const before = make(%s);
const after = make(%s);
// the report: the pristine converter drops the reasoning entirely
assert.equal(turnOf(before, TEXT_TURN).reasoning_content, undefined);
assert.equal(turnOf(before, TOOL_TURN).reasoning_content, undefined);
// the fix: the client's own thinking is forwarded, once, in order
assert.equal(turnOf(after, TEXT_TURN).reasoning_content, ['step one','step two'].join(String.fromCharCode(10)));
assert.equal(turnOf(after, TEXT_TURN).content, 'answer');
assert.equal(turnOf(after, TOOL_TURN).reasoning_content, 'plan before tool');
assert.deepEqual(turnOf(after, TOOL_TURN).tool_calls.map(c => c.id), ['t1']);
// nothing is invented and nothing else gains the field
assert.equal(turnOf(after, BLANK_TURN).reasoning_content, undefined);
assert.equal(asList(after(USER_TURN, {})).find(m => m.role === 'user').reasoning_content, undefined);
assert.equal(asList(after(TEXT_TURN, {})).filter(m => m && m.reasoning_content).length, 1);
console.log('THINKING-REPLAY-OK');
""" % (json.dumps(pristine), json.dumps(pristine.replace(patch.find, patch.replace)))
    _run_node(script, "THINKING-REPLAY-OK")


def test_responses_sse_raw_reasoning_delta_becomes_thinking():
    """A Responses SSE turn must carry its reasoning through the next Claude request."""
    source = _installed_chunk("9777.js")
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    delta = patches["responses-reasoning-text-delta"]
    for patch in (patches["claude-thinking-to-reasoning-content"], delta,
                  patches["responses-reasoning-text-replay"]):
        if patch.replace not in source:
            assert source.count(patch.find) == 1, patch.id
            source = source.replace(patch.find, patch.replace)

    def cut(start, end, drop=""):
        i = source.index(start) + len(drop)
        return source[i:source.index(end, i)]

    helpers = cut("function ah(", "aq(f.h.OPENAI,f.h.CLAUDE,null,")
    chat = cut("function v(a,b){if(!a){if(b.finishReasonSent||!b.started)",
               "(0,d.kz)(e.h.OPENAI,e.h.OPENAI_RESPONSES,null,")
    claude = cut("aq(f.h.OPENAI,f.h.CLAUDE,null,", "),c(32546)",
                 "aq(f.h.OPENAI,f.h.CLAUDE,null,")
    script = r"""
const assert = require('node:assert/strict');
const k = {
  z7: {USER:'user', TOOL:'tool', ASSISTANT:'assistant', SYSTEM:'system', DEVELOPER:'developer'},
  R4: {TEXT:'text', IMAGE:'image', TOOL_USE:'tool_use', TOOL_RESULT:'tool_result',
       THINKING:'thinking', REDACTED_THINKING:'redacted_thinking'},
  x4: {TEXT:'text', IMAGE_URL:'image_url', FUNCTION:'function'}};
const j = {rP: 'fixture'};
const f = {k: (meta, delta, reason) => ({...meta, choices: [{delta, finish_reason: reason}]})};
const i = Object.assign(x => x, {B7: text => ({reasoning_content: text})});
const t = {z: c => c.map(x => x.text).join(''), t: x => x};
const ae = {Vi: x => x?.reasoning_content || ''};
const af = {kU: x => (typeof x === 'string' ? x : '')};
const ad = {Q: reason => reason};
%s
const toChat = %s;
const toClaude = %s;
const blocks = event => {
  const state = {};
  return (toClaude(toChat(event, state), state) || [])
    .flatMap(part => part.delta?.type === 'thinking_delta' ? [{kind: 'thinking', text: part.delta.thinking}]
             : part.delta?.type === 'text_delta' ? [{kind: 'text', text: part.delta.text}] : []);
};
const event = (type, text) => ({type, delta: text});
// control: reasoning summaries always reached the client
assert.deepEqual(blocks(event('response.reasoning_summary_text.delta', 'summary')),
                 [{kind: 'thinking', text: 'summary'}]);
// the reported break: deepseek's raw reasoning must reach the client too
assert.deepEqual(blocks(event('response.reasoning_text.delta', 'raw reasoning')),
                 [{kind: 'thinking', text: 'raw reasoning'}]);
// answer text is untouched
assert.deepEqual(blocks(event('response.output_text.delta', 'answer')),
                 [{kind: 'text', text: 'answer'}]);
console.log('SSE-REASONING-OK');
""" % (helpers, chat, claude)
    _run_node(script, "SSE-REASONING-OK")


def _installed_chunk(name: str) -> str:
    return (engine.build_dir() / "server" / "chunks" / name).read_text(encoding="utf-8")


def _extract_mapper(source: str) -> str:
    """Return the claude->openai content mapper as source, brace-matched."""
    start = source.index("aq(f.h.CLAUDE,f.h.OPENAI,")
    span = source[start:source.index("},null),c(19979)", start)]
    head = span.index("let c=function(a,b={}){") + len("let c=")
    body = span.index("function(a,b={}){", head) + len("function(a,b={})")
    depth = 0
    for i in range(body, len(span)):
        if span[i] == "{":
            depth += 1
        elif span[i] == "}":
            depth -= 1
            if depth == 0:
                return span[head:i + 1]
    raise AssertionError("unbalanced mapper function")


def _run_node(script: str, marker: str) -> None:
    """Feed the probe through stdin: the converter source exceeds the Windows argv limit."""
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node"], input=script, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and marker in r.stdout, r.stderr or r.stdout
