import contextlib
import json
import os
import shutil
import subprocess
import tempfile

import pytest

import app_paths
import engine
from test_catalog_05123 import require_target_build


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
const cli = 'claude-cli/2.1.358 (external, cli)';
const codex = 'codex_cli_rs/0.180.0 (Windows 10.0.26300; x86_64) WindowsTerminal';
// r6 (2026-12-27): every route of these origins that speaks OpenAI says Codex — a request converted
// from Claude Code to chat completions included; the Messages path keeps the Claude Code UA
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com',
                     'https://xingchiapi.com', 'https://www.xingchiapi.com']) {
  for (const ua of [undefined, 'node', 'actual-client/1.0']) {
    const raw = ua ? {'User-Agent': ua} : {};
    assert.equal(headers(origin + '/v1', raw)['User-Agent'], codex);
    assert.equal(headers(origin + '/v1/chat/completions', raw)['User-Agent'], codex);
    assert.equal(headers(origin + '/v1/messages', raw)['User-Agent'], cli);
  }
}
for (const host of ['other.example', 'api.xingchiapi.com.evil.example', 'evil.example/api.xingchiapi.com',
                    'xingchiapi.com.evil.example'])
  assert.equal(headers('https://' + host + '/v1', {'user-agent': 'actual-client/1.0'})['User-Agent'], undefined);
""" % statement
    result = _node(script)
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
const cli = 'claude-cli/2.1.358 (external, cli)';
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
    result = _node(script)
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
  const C = async (url) => { called = url; return {ok, status: status ?? (ok ? 200 : 500)}; };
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
    result = _node(script)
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
const h = {Du: {REASONING: 'reasoning', SUMMARY_TEXT: 'summary_text'}};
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
    result = _node(script)
    assert result.returncode == 0, result.stderr


def test_transport_forces_a_client_user_agent_on_every_route():
    """Trạm transport là nơi duy nhất mọi đường request đi qua: chat, models, validate. Từ
    2026-12-13 đường /responses mang UA Codex CLI (KeyRuo và Xingchi chặn Claude Code trên model OpenAI).
    Từ 2026-12-27 (r6) mọi đường OpenAI của các origin trong danh sách cũng mang UA Codex: gateway từ chối
    Claude Code trên model OpenAI ở mọi đường. Chỉ đường /v1/messages giữ claude-cli."""
    patch = next(p for p in engine.load_patches() if p.id == "transport-cli-ua-for-blocking-origins")
    statement = patch.replace[: -len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.358 (external, cli)';
const codex = 'codex_cli_rs/0.180.0 (Windows 10.0.26300; x86_64) WindowsTerminal';
const run = (url, init, opts = null) => {
  let a = url, b = init, i = opts, c = opts, h = opts, k = opts;
  %s
  return new Headers(b.headers);
};
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com',
                     'https://xingchiapi.com', 'https://www.xingchiapi.com']) {
  for (const path of ['/v1/models', '/v1/chat/completions', '/v1/responses', '/v1/messages']) {
    const url = origin + path;
    for (const headers of [{}, {'User-Agent': '9router'}, {'user-agent': 'actual-client/1.0'}]) {
      assert.equal(run(url, {headers}).get('user-agent'), path === '/v1/messages' ? cli : codex,
                   url + ' ' + JSON.stringify(headers));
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
    result = _node(script)
    assert result.returncode == 0, result.stderr


def test_legacy_transport_copy_also_forces_a_client_user_agent():
    """Bản transport 99198 (middleware) cũng tự gán globalThis.fetch — phải phủ riêng. r6: mọi đường
    OpenAI của origin trong danh sách mang UA Codex, chỉ /v1/messages giữ claude-cli."""
    patch = next(p for p in engine.load_patches() if p.id == "transport-cli-ua-legacy-copy")
    statement = patch.replace[: -len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.358 (external, cli)';
const codex = 'codex_cli_rs/0.180.0 (Windows 10.0.26300; x86_64) WindowsTerminal';
const run = (url, init, opts = null) => {
  let a = url, b = init, h = opts, i = opts, c = opts, k = opts;
  %s
  return new Headers(b.headers);
};
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com',
                      'https://xingchiapi.com', 'https://www.xingchiapi.com'])
  for (const path of ['/v1/models', '/v1/chat/completions', '/v1/messages'])
    for (const headers of [{}, {'User-Agent': '9router'}])
      assert.equal(run(origin + path, {headers}).get('user-agent'), path === '/v1/messages' ? cli : codex);
for (const url of ['https://other.example/v1', 'https://api.xingchiapi.com.evil.example/v1',
                   'https://xingchiapi.com.evil.example/v1'])
  assert.equal(run(url, {headers: {'User-Agent': '9router'}}).get('user-agent'), '9router');
const orig = {'User-Agent': '9router'};
run('https://agentrouter.org/v1', {headers: orig});
assert.equal(orig['User-Agent'], '9router', 'caller headers must not be mutated');
""" % statement
    result = _node(script)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("patch_id", ["transport-cli-ua-for-blocking-origins",
                                      "transport-cli-ua-legacy-copy"])
def test_transport_stamps_workbuddy_client_identity_on_every_route(patch_id):
    """Only exact WorkBuddy chat requests receive fill-only desktop 5.12.5 identity + trace."""
    patch = next(p for p in engine.load_patches(engine.PATCHES_FILE) if p.id == patch_id)
    statement = patch.replace[:-len(patch.find)]
    script = """
'use strict';
const assert = require('node:assert/strict');
const run = (url, init, ctx = null, env = {}) => {
  const prev = {};
  for (const [k, v] of Object.entries(env)) { prev[k] = process.env[k]; if (v == null) delete process.env[k]; else process.env[k] = v; }
  try {
    let a = url, b = init, c = null, i = ctx, h = ctx, k = ctx;
    %s
    return new Headers(b.headers);
  } finally {
    for (const [k, v] of Object.entries(prev)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  }
};
const app = '5.12.5', cli = '2.181.0';
const platform = process.platform === 'win32' ? 'windows' : process.platform === 'darwin' ? 'darwin' : 'linux';
const identity = {
  'User-Agent': `WorkBuddy/${app} workbuddy-ai/${app} CLI/${cli}`,
  'Accept': 'application/json',
  'X-Requested-With': 'XMLHttpRequest',
  'x-codebuddy-request': '1',
  'X-Private-Data': 'true',
  'X-Domain': 'www.workbuddy.ai',
  'X-IDE-Type': 'WorkBuddy', 'X-IDE-Name': 'WorkBuddy', 'X-IDE-Version': app,
  'X-Client-Version': app, 'X-Client-Platform': platform, 'X-Client-Product': 'workbuddy-ai',
  'X-Product': 'SaaS'};
const agent = {'X-Agent-Intent': 'craft', 'X-Agent-Purpose': 'conversation', 'X-Agent-Type': 'main'};
// chat: the identity plus the agent + trace headers, on top of what the executor already set
const chat = run('https://www.workbuddy.ai/v2/chat/completions',
                 {headers: {Authorization: 'Bearer fixture', 'X-Conversation-ID': 'conv-1'}});
for (const [name, value] of Object.entries({...identity, ...agent}))
  assert.equal(chat.get(name), value, 'chat ' + name);
assert.equal(chat.get('authorization'), 'Bearer fixture');
assert.equal(chat.get('x-conversation-id'), 'conv-1');
assert.equal(chat.get('x-stainless-lang'), null, 'desktop compat off by default');
assert.equal(chat.get('baggage'), null, 'baggage off by default');
const compat = run('https://www.workbuddy.ai/v2/chat/completions',
                   {headers: {'X-Conversation-ID': 'conv-9', 'X-Conversation-Request-ID': 'req-9'}},
                   null, {'9R_WB_DESKTOP_COMPAT': '1'});
assert.equal(compat.get('x-stainless-lang'), 'js');
assert.equal(compat.get('x-stainless-package-version'), '7.2.0');
assert.equal(compat.get('x-stainless-timeout'), null, 'desktop compat omits timeout');
assert.equal(compat.get('x-agent-runtime'), 'local-agent');
assert.equal(compat.get('baggage'), 'buddyId=,buddyName=,codebuddy.session_id=conv-9,codebuddy.conversation_request_id=req-9');
assert.match(chat.get('traceparent') || '', /^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/);
assert.match(chat.get('b3') || '', /^[0-9a-f]{32}-[0-9a-f]{16}-1-[0-9a-f]{16}$/);
assert.equal(chat.get('x-b3-traceid'), chat.get('x-trace-id'));
assert.equal(chat.get('x-b3-sampled'), '1');
// chat must NOT carry billing-only headers
for (const forbidden of ['x-machine-id', 'x-session-id', 'x-device-token'])
  assert.equal(chat.get(forbidden), null, 'chat must not carry ' + forbidden);
// env overrides work without rebuilding
const overridden = run('https://www.workbuddy.ai/v2/chat/completions', {headers: {}}, null,
                       {'9R_WB_APP_VERSION': '5.13.0', '9R_WB_CLI_VERSION': '2.190.0'});
assert.equal(overridden.get('user-agent'), 'WorkBuddy/5.13.0 workbuddy-ai/5.13.0 CLI/2.190.0');
assert.equal(overridden.get('x-ide-version'), '5.13.0');
const customUa = run('https://www.workbuddy.ai/v2/chat/completions', {headers: {}}, null,
                     {'9R_WB_UA': 'WorkBuddy/5.12.5 WorkBuddy/5.12.5 CLI/2.181.0'});
assert.equal(customUa.get('user-agent'), 'WorkBuddy/5.12.5 WorkBuddy/5.12.5 CLI/2.181.0');
assert.equal(chat.get('user-agent'), identity['User-Agent'], 'an exact chat URL with a query is still chat');
const queried = run('https://www.workbuddy.ai/v2/chat/completions?trace=1', {headers: {}});
assert.equal(queried.get('user-agent'), identity['User-Agent']);
// every other route on the same origin is not a chat request: no injected identity at all
for (const path of ['/v2/billing/meter/get-user-resource', '/v2/plugin/auth/token/refresh',
                    '/v2/plugin/auth/state?platform=workbuddy-ai', '/v2/models']) {
  const src = {'X-Refresh-Token': 'fixture'};
  const h = run('https://www.workbuddy.ai' + path, {headers: src});
  for (const name of [...Object.keys(identity), ...Object.keys(agent), 'traceparent', 'b3'])
    assert.equal(h.get(name), null, path + ' must not carry ' + name);
  assert.equal(h.get('x-refresh-token'), 'fixture');
  assert.deepEqual(Object.fromEntries(h), {'x-refresh-token': 'fixture'}, path + ' headers unchanged');
}
// a header the operator/executor configured for the provider is left alone (fill-only)
const kept = run('https://www.workbuddy.ai/v2/chat/completions',
                 {headers: {'User-Agent': 'override/1', 'Accept': 'text/event-stream', 'traceparent': '00-fixed'}});
assert.equal(kept.get('user-agent'), 'override/1');
assert.equal(kept.get('accept'), 'text/event-stream');
assert.equal(kept.get('traceparent'), '00-fixed');
assert.equal(kept.get('x-ide-type'), 'WorkBuddy');
const lower = run('https://www.workbuddy.ai/v2/chat/completions',
                  {headers: {'user-agent': 'override/2', 'x-agent-intent': 'custom'}});
assert.equal(lower.get('user-agent'), 'override/2');
assert.equal(lower.get('x-agent-intent'), 'custom');
assert.equal(lower.get('x-agent-purpose'), 'conversation');
// a relay hop (c=null verifies legacy copy checks h, not c), a non-chat path, another origin, a lookalike host and a bad URL stay untouched
assert.equal(run('https://www.workbuddy.ai/v2/chat/completions', {headers: {}},
                 {vercelRelayUrl: 'https://relay'}).get('user-agent'), null);
for (const url of ['https://www.workbuddy.ai/v1/chat/completions', 'https://www.workbuddy.ai/v2/chat/completions/',
                   'https://www.workbuddy.ai/v2/chat/completions-extra', 'https://www.workbuddy.ai.evil.example/v2/chat/completions',
                   'https://evil.example/www.workbuddy.ai', 'http://www.workbuddy.ai/v2/chat/completions',
                   'https://www.workbuddy.ai:8443/v2/chat/completions', 'not-a-url'])
  assert.equal(run(url, {headers: {}}).get('user-agent'), null, url);
// the AgentRouter / Xingchi rule in front of it still applies (r6: Codex on every OpenAI route of the list)
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com', 'https://xingchiapi.com'])
  assert.equal(run(origin + '/v1/models', {headers: {}}).get('user-agent'), 'codex_cli_rs/0.180.0 (Windows 10.0.26300; x86_64) WindowsTerminal');
""" % statement
    result = _node(script)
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
const w = {t: x => (typeof x === 'string' ? x : ''), z: (c, b) => c.map(x => x.text || x.image_url?.url || '').join(' ')};
const u = {M: x => x};
const v = {$q: (mt, d) => 'data:' + mt + ';base64,' + d};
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
const make = src => { const m = Function('return (' + src + ')')(); return (turn, opts) => m('model', {messages: [turn]}, false, null, opts || {}).messages; };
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

    helpers = cut("function s(", "function x(a,b){if(!a){if(b.finishReasonSent||!b.started)")
    chat = cut("function x(a,b){if(!a){if(b.finishReasonSent||!b.started)",
               "(0,d.kz)(e.h.OPENAI,e.h.OPENAI_RESPONSES,null,")
    claude = "(function(){" + cut("function ak(a,b){a.thinkingBlockStarted", "au(f.h.OPENAI,f.h.CLAUDE,null,") + "return " + cut("au(f.h.OPENAI,f.h.CLAUDE,null,", "),c(32546)", "au(f.h.OPENAI,f.h.CLAUDE,null,") + ";})()"
    script = r"""
const assert = require('node:assert/strict');
const k = {
  z7: {USER:'user', TOOL:'tool', ASSISTANT:'assistant', SYSTEM:'system', DEVELOPER:'developer'},
  R4: {TEXT:'text', IMAGE:'image', TOOL_USE:'tool_use', TOOL_RESULT:'tool_result',
       THINKING:'thinking', REDACTED_THINKING:'redacted_thinking'},
  x4: {TEXT:'text', IMAGE_URL:'image_url', FUNCTION:'function'}};
const j = {rP: 'fixture', B7: text => ({reasoning_content: text})};
const f = {k: (meta, delta, reason) => ({...meta, choices: [{delta, finish_reason: reason}]})};
const i = Object.assign(x => x, {B7: text => ({reasoning_content: text})});
const tt = {z: c => c.map(x => x.text).join(''), t: x => x};
const af = {Vi: x => x?.reasoning_content || ''};
const ah = af;
const ag = {kU: x => (typeof x === 'string' ? x : '')};
const ai = ag;
const ae = {Q: reason => reason};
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


def test_responses_tool_done_items_have_completed_status():
    """ZCode validates status on function_call and custom_tool_call done items.
    Both copies of the OpenAI-to-Responses converter must carry the same fix."""
    require_target_build()
    patch = next(p for p in engine.load_patches() if p.id == "responses-tool-call-status")
    assert patch.replace.endswith('status:"completed"};')
    for name in ("9777.js", "6492.js"):
        source = _installed_chunk(name)
        if patch.replace not in source:
            assert source.count(patch.find) == 1, name
            source = source.replace(patch.find, patch.replace)
        start = source.index("function p(a,b,c,d,e){")
        ends = [source.find(marker, start) for marker in ("function u(a,b){", "function u(a){")]
        functions = source[start:min(end for end in ends if end >= 0)]
        done_builder = "s" if name == "9777.js" else "r"
        _run_node("""
const assert = require('node:assert/strict');
const i = {cR: 'custom', aH: {CUSTOM: 'custom'}};
const k = {Du: {CUSTOM_TOOL_CALL: 'custom_tool_call', FUNCTION_CALL: 'function_call'}};
%s
const events = [];
const state = {funcCallIds: {0: 'call_1'}, funcNames: {0: 'Bash'}, funcItemAdded: {},
  funcItemDone: {}, funcArgsDone: {}, funcArgsBuf: {0: JSON.stringify({command: 'pwd'})},
  customToolNames: new Set(), toolNameMap: new Map()};
    %s(state, (event, data) => events.push(data), 0);
const done = events.find(event => event.type === 'response.output_item.done');
assert.equal(done.item.type, 'function_call');
assert.equal(done.item.status, 'completed');
assert.equal(done.item.arguments, JSON.stringify({command: 'pwd'}));
console.log('RESPONSES-TOOL-STATUS-OK');
        """ % (functions, done_builder), "RESPONSES-TOOL-STATUS-OK")


UA_PATCHES = ("openai-compatible-agentrouter-ua-executor", "transport-cli-ua-for-blocking-origins",
              "transport-cli-ua-legacy-copy", "anthropic-compatible-xingchi-ua-executor")
UA_ORIGINS = ('["https://agentrouter.org","https://api.xingchiapi.com","https://xingchiapi.com",'
              '"https://www.xingchiapi.com","https://api.keyruo.com"]')


def test_ua_origin_list_is_one_literal_shared_by_the_four_patches():
    """KeyRuo (r4, 2026-12-13) joins the list the four UA patches share: one literal, so the
    engine._MIGRATIONS rewrite of the list reaches every place at once."""
    patches = engine.load_patches()
    for pid in UA_PATCHES:
        patch = next(p for p in patches if p.id == pid)
        assert patch.replace.count(UA_ORIGINS) == 1 and patch.replace.count("keyruo") == 1, pid
        assert "keyruo" not in patch.find, pid
    assert sum(p.replace.count(UA_ORIGINS) for p in patches) == len(UA_PATCHES)


def _ua_runner(patch_id):
    """(câu lệnh patch chèn vào, biểu thức trả header, tên provider) để chạy MỘT patch UA trong Node."""
    patch = next(p for p in engine.load_patches() if p.id == patch_id)
    transport = patch_id.startswith("transport-")
    statement = patch.replace[: -len(patch.find)] if transport else patch.replace.replace(patch.find, "")
    provider = "anthropic-compatible-fixture" if patch_id.startswith("anthropic-") else "openai-compatible-fixture"
    return statement, ("b.headers" if transport else "h"), provider


def _run_ua_script(script):
    result = _node(script)
    assert result.returncode == 0, result.stderr


def _node(script, appdata=None, env=None, timeout=20):
    """Chạy probe JS trong node, APPDATA trỏ vào thư mục tạm (riêng cho từng lần chạy trừ khi test đưa
    `appdata`): helper r7 đọc ua-versions.json từ %APPDATA%, nên test không bao giờ nhìn vào file thật
    của máy. Biến 9R_UA_* của máy bị bỏ; `env` ghi đè lên phần còn lại. Node lấy qua PATH."""
    node = app_paths.which_on_path("node")
    if not node:
        pytest.skip("node not installed")
    child = {k: v for k, v in os.environ.items() if not k.upper().startswith("9R_UA")}
    with tempfile.TemporaryDirectory() if appdata is None else contextlib.nullcontext(appdata) as tmp:
        child["APPDATA"] = str(tmp)
        child.update(env or {})
        return subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace", env=child)


@pytest.mark.parametrize("patch_id", UA_PATCHES[:3])
def test_responses_path_carries_the_codex_cli_user_agent(patch_id):
    """On the evening of 2026-12-13 KeyRuo and Xingchi began refusing Claude Code on OpenAI models
    (403 client_not_allowed, "no cross-protocol calls from Claude Code"). Replayed with the router's
    own Responses bodies, claude-cli was refused by both and codex_cli_rs/0.177.4 — then the latest
    published Codex CLI, above their floor of 0.150 — was accepted by both and by AgentRouter. The
    literal follows the latest stable @openai/codex (0.180.0 since 2026-12-27); it was not re-measured
    live, see engine._MIGRATIONS for the rewrite of a build that still carries 0.177.4. Every
    request whose path ends in /responses to a listed origin therefore carries the Codex UA. r6
    (2026-12-27): every other OpenAI route of a listed origin (chat completions, models) carries it
    too — the gateways refuse Claude Code on OpenAI models on any route, so a Claude Code request the
    router converts to chat completions must not say claude-cli; only the Messages path keeps the
    Claude Code UA. r5 (2.2.27.2): Responses is Codex's own protocol, so the
    openai-compatible executor goes by path alone — any origin, the list included (OpenMinds and
    freegg.app, outside the list, answered 200 with the Codex UA). The two transports sit in front of
    every request, built-in providers with a client identity of their own included, so off the list
    they leave the request alone. The path is read as a whole segment: a trailing slash, a query
    string and /v1/responses/compact belong to the Responses family, /v1/myresponses does not."""
    statement, out, provider = _ua_runner(patch_id)
    by_path = not patch_id.startswith("transport-")
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.358 (external, cli)';
const codex = 'codex_cli_rs/0.180.0 (Windows 10.0.26300; x86_64) WindowsTerminal';
globalThis.provider = %(provider)s;
function run(url, headers) {
  let a = url, b = {headers}, c = url, h = {}, i = null, k = null;
  %(statement)s
  return new Headers(%(out)s);
}
const same = (headers) => headers['User-Agent'] || headers['user-agent'] || null;
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com', 'https://xingchiapi.com',
                      'https://www.xingchiapi.com', 'https://api.keyruo.com']) {
  for (const path of ['/v1/responses', '/responses', '/api/v2/responses', '/v1/responses/', '/v1/responses?x=1',
                      '/v1/responses/compact', '/v1/responses/other', '/backend-api/codex/responses'])
    for (const headers of [{}, {'User-Agent': 'undici'}, {'user-agent': 'actual-client/1.0'}])
      assert.equal(run(origin + path, headers).get('user-agent'), codex, origin + path);
  for (const path of ['/v1/models', '/v1/chat/completions', '/v1/messages', '/v1', '/v1/myresponses', '/v1/responses-batch'])
    assert.equal(run(origin + path, {'User-Agent': 'actual-client/1.0'}).get('user-agent'), path === '/v1/messages' ? cli : codex, origin + path);
}
// off the list: the executor still goes by the path, the transports leave the request alone
for (const url of ['https://openminds.one/v1/responses', 'https://freegg.app/v1/responses', 'https://other.example/responses',
                   'http://127.0.0.1:8080/v1/responses', 'https://api.keyruo.com.evil.example/v1/responses',
                   'https://evil.example/api.xingchiapi.com/v1/responses', 'http://api.xingchiapi.com/v1/responses',
                   'https://api.xingchiapi.com:444/v1/responses', 'https://apixingchiapi.com/v1/responses'])
  for (const headers of [{}, {'User-Agent': 'undici'}, {'user-agent': 'actual-client/1.0'}])
    assert.equal(run(url, headers).get('user-agent'), %(by_path_only)s, url);
for (const url of ['https://api.keyruo.com.evil.example/v1/models', 'https://evil.example/api.xingchiapi.com/v1/chat/completions',
                   'http://api.xingchiapi.com/v1/models', 'https://api.xingchiapi.com:444/v1', 'https://apixingchiapi.com/v1',
                   'https://other.example/v1/chat/completions'])
  assert.equal(run(url, {'User-Agent': 'undici'}).get('user-agent'), %(untouched)s, url);
assert.equal(run('not-a-url', {'User-Agent': 'undici'}).get('user-agent'), %(untouched)s, 'not-a-url');
""" % {"provider": json.dumps(provider), "statement": statement, "out": out,
       "by_path_only": "codex" if by_path else "same(headers)",
       "untouched": "'undici'" if patch_id.startswith("transport-") else "null"}
    _run_ua_script(script)


@pytest.mark.parametrize("patch_id", UA_PATCHES)
def test_keyruo_origin_gets_a_client_user_agent(patch_id):
    """KeyRuo (api.keyruo.com) joined the UA list on 2026-12-13: it serves /v1/responses only —
    /v1/chat/completions answers 400 chat_completions_disabled whatever the UA — behind a client gate
    (403 client_not_allowed for `undici`, which is what the router sends without the patch). Responses
    carries the Codex UA there; r6 (2026-12-27): so does every other OpenAI route of a listed origin,
    and only the Messages path keeps the Claude Code UA — the executor that serves /v1/messages asks for
    it explicitly, the other statements read it off the path.
    r5: on the executor every /responses path carries the Codex UA whatever the host (the protocol
    is the signature); the transports and the Messages executor still go by exact origin."""
    statement, out, provider = _ua_runner(patch_id)
    anthropic = patch_id.startswith("anthropic-")
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.358 (external, cli)';
const codex = 'codex_cli_rs/0.180.0 (Windows 10.0.26300; x86_64) WindowsTerminal';
globalThis.provider = %(provider)s;
function run(url, headers) {
  let a = url, b = {headers}, c = url, h = {}, i = null, k = null;
  %(statement)s
  return new Headers(%(out)s);
}
for (const headers of [{}, {'User-Agent': 'undici'}, {'user-agent': 'actual-client/1.0'}])
  assert.equal(run('https://api.keyruo.com/v1/responses', headers).get('user-agent'), %(on_responses)s, 'responses');
for (const path of ['/v1/chat/completions', '/v1/models', '/v1/messages'])
  for (const headers of [{}, {'User-Agent': 'undici'}, {'user-agent': 'actual-client/1.0'}])
    assert.equal(run('https://api.keyruo.com' + path, headers).get('user-agent'), %(other_routes)s, path);
for (const url of ['https://keyruo.com/v1/responses', 'https://api.keyruo.com.evil.example/v1/responses',
                   'https://evil.example/api.keyruo.com/v1/responses', 'http://api.keyruo.com/v1/responses',
                   'https://api.keyruo.com:444/v1/responses'])
  assert.equal(run(url, {'User-Agent': 'undici'}).get('user-agent'), %(off_list_responses)s, url);
for (const url of ['https://keyruo.com/v1/models', 'https://api.keyruo.com.evil.example/v1/chat/completions',
                   'https://evil.example/api.keyruo.com/v1/models', 'http://api.keyruo.com/v1/models',
                   'https://api.keyruo.com:444/v1'])
  assert.equal(run(url, {'User-Agent': 'undici'}).get('user-agent'), %(untouched)s, url);
assert.equal(run('not-a-url', {'User-Agent': 'undici'}).get('user-agent'), %(untouched)s, 'not-a-url');
""" % {"provider": json.dumps(provider), "statement": statement, "out": out,
       "on_responses": "cli" if anthropic else "codex",
       "other_routes": "cli" if anthropic else "(path === '/v1/messages' ? cli : codex)",
       "off_list_responses": "codex" if patch_id == UA_PATCHES[0] else "null" if anthropic else "'undici'",
       "untouched": "'undici'" if patch_id.startswith("transport-") else "null"}
    _run_ua_script(script)


def _helper_of(patch_id):
    """Helper $9rUa đúng như nó nằm trong câu lệnh của patch (giữa `globalThis.$9rUa??=` và dấu `)(` ngay
    trước đối số của lời gọi). r7 nhúng thêm một helper đọc ua-versions.json kết thúc bằng `})(),` và
    phép chuẩn hoá origin cũng có `catch{return""}}`, nên chỉ cắt ở `catch{return""}})(` — kết thúc thật."""
    patch = next(p for p in engine.load_patches() if p.id == patch_id)
    start = patch.replace.index("globalThis.$9rUa??=") + len("globalThis.$9rUa??=")
    end = patch.replace.index('catch{return""}})(', start) + len('catch{return""}}')
    assert end > start + len('catch{return""}}') + 200, "helper cut too early"
    return patch.replace[start:end]


def test_ua_statements_share_one_helper_that_reads_the_environment():
    """r5 (2026-12-13): twice that day a gateway changed its client rule and each change was a release
    plus a migration (KeyRuo in the list, then Codex instead of Claude Code on /responses). The four
    statements now share one helper, byte for byte, and take every value from the environment at
    request time; the defaults sit in the helper once per statement, and nothing of the earlier
    revisions is left in the catalogue. r6 (2026-12-27): the helper takes a third parameter (the
    Messages executor asks for the Claude Code UA explicitly) and reads the /messages path itself, so
    every OpenAI route of a listed origin says Codex; each UA string is read once and used in both
    branches of the return expression."""
    helpers = {pid: _helper_of(pid) for pid in UA_PATCHES}
    assert len(set(helpers.values())) == 1
    helper = helpers[UA_PATCHES[0]]
    assert helper.startswith("($a,$b,$z)=>{try{") and helper.endswith('catch{return""}}')
    for name in ("9R_UA_CODEX", "9R_UA_CLI", "9R_UA_ORIGINS", "9R_UA_SKIP", "9R_UA_MAP", "9R_UA_OFF",
                 "9R_UA_RESPONSES_ALL"):
        assert helper.count(f'"{name}"') == 1, name
    # one lookup per knob (r6 reads each UA string once, into $k and $v)
    assert helper.count(UA_ORIGINS) == 1 and helper.count("$e[") == 7
    for p in engine.load_patches():
        if p.id not in UA_PATCHES:
            continue
        assert p.replace.count(helper) == 1 and p.replace.count("globalThis.$9rUa??=") == 1, p.id
        assert p.replace.count("codex_cli_rs/") == 1 and p.replace.count("claude-cli/") == 1, p.id
        assert "2.1.92" not in p.replace and "$uaUrl" not in p.replace, p.id
    # r6: only the Messages executor passes the third argument; the shared fragments are byte-identical
    assert next(p for p in engine.load_patches() if p.id == UA_PATCHES[3]).replace.count("})(new URL(c).origin,!0,!0);") == 1
    assert sum(p.replace.count("})(new URL(c).origin,!0,!0);") for p in engine.load_patches() if p.id in UA_PATCHES) == 1
    # r7: the two numbers come from ua-versions.json; its reader is one shared helper, defined once per statement
    assert helper.count("globalThis.$9rUaV??=") == 1 and helper.count("ua-versions.json") == 1 and helper.count('"9R_UA_AUTO"') == 1
    # the scope of each statement is unchanged: generic connections for the executors, unflagged
    # requests for the transports (a provider with a client identity of its own is left alone)
    assert "this.provider?.startsWith(\"openai-compatible-\")" in next(p for p in engine.load_patches() if p.id == UA_PATCHES[0]).replace
    assert "this.provider?.startsWith(\"anthropic-compatible-\")" in next(p for p in engine.load_patches() if p.id == UA_PATCHES[3]).replace
    for pid in UA_PATCHES[1:3]:
        assert next(p for p in engine.load_patches() if p.id == pid).replace.startswith("if(!b.$9rClientIdentity&&")


@pytest.mark.parametrize("patch_id", UA_PATCHES)
def test_ua_values_come_from_the_environment(patch_id):
    """Every situation a later gateway change can bring, without a release: a new client version, a
    provider that must not be touched, a provider to add to or drop from the list, one provider with
    an identity of its own, the Responses rule kept to the listed origins, everything switched off.
    Junk (broken JSON, blanks, unparsable origins)
    falls back to the defaults and nothing ever throws: the request goes out as the router built it.
    A caller's own UA is what "untouched" means here."""
    statement, out, provider = _ua_runner(patch_id)
    kind = ("anthropic" if patch_id.startswith("anthropic-")
            else "transport" if patch_id.startswith("transport-") else "executor")
    script = """
const assert = require('node:assert/strict');
const K = 'https://api.keyruo.com', X = 'https://api.xingchiapi.com', O = 'https://other.example';
const CODEX = 'codex_cli_rs/0.180.0 (Windows 10.0.26300; x86_64) WindowsTerminal';
const CLI = 'claude-cli/2.1.358 (external, cli)';
const CALLER = 'caller/1.0';
const NAMES = ['9R_UA_CODEX', '9R_UA_CLI', '9R_UA_ORIGINS', '9R_UA_SKIP', '9R_UA_MAP', '9R_UA_OFF', '9R_UA_RESPONSES_ALL', '9R_UA_AUTO'];
const KIND = %(kind)r;
globalThis.provider = %(provider)s;
function run(url, headers = {'user-agent': CALLER}) {
  let a = url, b = {headers}, c = url, h = {...headers}, i = null, k = null;
  %(statement)s
  return new Headers(%(out)s);
}
const set = (env) => { for (const n of NAMES) delete process.env[n];
  for (const [k, v] of Object.entries(env)) if (v !== undefined) process.env[k] = v; };
const base = {
  executor:  {[K + '/v1/responses']: CODEX, [O + '/v1/responses']: CODEX, [K + '/v1/models']: CODEX, [O + '/v1/models']: CALLER, [K + '/v1/messages']: CLI},
  transport: {[K + '/v1/responses']: CODEX, [O + '/v1/responses']: CALLER, [K + '/v1/models']: CODEX, [O + '/v1/models']: CALLER, [K + '/v1/messages']: CLI},
  anthropic: {[K + '/v1/responses']: CLI, [O + '/v1/responses']: CALLER, [K + '/v1/messages']: CLI, [O + '/v1/messages']: CALLER},
}[KIND];
const R = K + '/v1/responses', OTH = KIND === 'anthropic' ? K + '/v1/messages' : K + '/v1/models';
const O_R = O + '/v1/responses', O_T = O + OTH.slice(K.length);       // the same two routes on another host
const check = (env, want) => { set(env); for (const [url, expected] of Object.entries({...base, ...want}))
  assert.equal(run(url).get('user-agent'), expected, JSON.stringify(env) + ' ' + url); };
const NEW = 'codex_cli_rs/0.200.0 (test)', NEWCLI = 'claude-cli/9.9.9 (external, cli)', OWN = 'OpenCode/2.9 (custom)';
check({}, {});
// a newer client version, the day a gateway raises its floor (r6: every OpenAI route of a listed origin follows it)
check({'9R_UA_CODEX': NEW}, KIND === 'anthropic' ? {[R]: CLI, [OTH]: CLI}
                                               : {[R]: NEW, [O_R]: KIND === 'transport' ? CALLER : NEW, [OTH]: NEW});
// the Claude Code UA now belongs to the Messages path alone
check({'9R_UA_CLI': NEWCLI}, KIND === 'anthropic' ? {[R]: NEWCLI, [OTH]: NEWCLI} : {[K + '/v1/messages']: NEWCLI});
// one more provider on the list, one dropped (normalised: scheme case, trailing slash)
check({'9R_UA_ORIGINS': 'https://other.example,-https://api.keyruo.com/'},
      {[OTH]: CALLER, [O_T]: KIND === 'anthropic' ? CLI : CODEX, [R]: KIND === 'executor' ? CODEX : CALLER, [O_R]: KIND === 'anthropic' ? CLI : CODEX,
       [K + '/v1/messages']: CALLER});
// a provider that must keep whatever UA it gets
check({'9R_UA_SKIP': 'https://api.keyruo.com , junk'}, {[R]: CALLER, [OTH]: CALLER, [K + '/v1/messages']: CALLER});
// one provider with an identity of its own: a string for every route, or per route
check({'9R_UA_MAP': '{"https://api.keyruo.com":"' + OWN + '"}', }, {[R]: OWN, [OTH]: OWN, [K + '/v1/messages']: OWN});
check({'9R_UA_MAP': '{"https://api.keyruo.com":{"responses":"A/1","other":"B/2"}}'}, {[R]: KIND === 'anthropic' ? 'B/2' : 'A/1', [OTH]: 'B/2', [K + '/v1/messages']: 'B/2'});
// junk falls back to the defaults
for (const junk of ['{', '[1,2]', 'null', '5', '"str"', '{"https://api.keyruo.com":""}', '{"https://api.keyruo.com":5}'])
  check({'9R_UA_MAP': junk}, {});
for (const junk of [{'9R_UA_CODEX': '   '}, {'9R_UA_CLI': ''}, {'9R_UA_ORIGINS': ',, -not-a-url, -'}, {'9R_UA_SKIP': '  '},
                    {'9R_UA_RESPONSES_ALL': ''}])
  check(junk, {});
// a gateway that punishes a client identity it never asked for: the Responses rule narrows to the list
check({'9R_UA_RESPONSES_ALL': '0'}, {[O_R]: CALLER});
check({'9R_UA_RESPONSES_ALL': ' off '}, {[O_R]: CALLER});
check({'9R_UA_RESPONSES_ALL': '1'}, {});
// everything off, and the order of precedence
const ALL_OFF = {[R]: CALLER, [OTH]: CALLER, [O_R]: CALLER, [O_T]: CALLER, [K + '/v1/messages']: CALLER};
check({'9R_UA_OFF': '1'}, ALL_OFF);
check({'9R_UA_OFF': '0'}, {});
check({'9R_UA_OFF': '1', '9R_UA_MAP': '{"https://api.keyruo.com":"X/1"}'}, ALL_OFF);                 // off wins
check({'9R_UA_SKIP': 'https://api.keyruo.com', '9R_UA_MAP': '{"https://api.keyruo.com":"X/1"}'}, {[R]: CALLER, [OTH]: CALLER, [K + '/v1/messages']: CALLER});   // skip wins
set({});
assert.equal(run('not-a-url').get('user-agent'), CALLER);                     // never throws
// a caller UA in another case never ends up beside the chosen one
assert.equal(run(R, {'user-agent': CALLER, 'USER-AGENT': CALLER}).get('user-agent'), KIND === 'anthropic' ? CLI : CODEX);
""" % {"kind": kind, "provider": json.dumps(provider), "statement": statement, "out": out}
    _run_ua_script(script)


@pytest.mark.parametrize("patch_id", UA_PATCHES)
def test_ua_numbers_come_from_the_versions_file(patch_id, tmp_path):
    """r7 (2026-12-27): a new Codex or Claude Code release is no longer a catalogue edit. With a blank
    env override the helper takes the two numbers from %APPDATA%\\9router-patch\\ua-versions.json — the
    dashboard refreshes it from the npm registry once a day — and builds the same UA strings around
    them. The file is read again when its mtime or size changes, so a new number reaches the router
    without a restart. Only X.Y.Z counts; a missing or broken file, `auto: false` or 9R_UA_AUTO=0 mean
    the fallback literals, and nothing ever throws."""
    statement, out, provider = _ua_runner(patch_id)
    kind = ("anthropic" if patch_id.startswith("anthropic-")
            else "transport" if patch_id.startswith("transport-") else "executor")
    appdata = tmp_path / "appdata"
    appdata.mkdir()
    script = """
'use strict';
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const K = 'https://api.keyruo.com', O = 'https://other.example';
const TAIL = ' (Windows 10.0.26300; x86_64) WindowsTerminal';
const CODEX = 'codex_cli_rs/0.180.0' + TAIL, CLI = 'claude-cli/2.1.358 (external, cli)';
const KIND = %(kind)r;
const R = K + '/v1/responses', OTH = KIND === 'anthropic' ? K + '/v1/messages' : K + '/v1/models', MSG = K + '/v1/messages';
const O_R = O + '/v1/responses';
let reads = 0;
const real = process.getBuiltinModule;
process.getBuiltinModule = name => { const m = real.call(process, name);
  if (name !== 'fs') return m;
  return new Proxy(m, { get(t, p) { if (p === 'readFileSync') return (...a) => { reads++; return t.readFileSync(...a); };
    const v = t[p]; return typeof v === 'function' ? v.bind(t) : v; } }); };
globalThis.provider = %(provider)s;
function run(url, headers = {'user-agent': 'caller/1.0'}) {
  let a = url, b = {headers}, c = url, h = {...headers}, i = null, k = null;
  %(statement)s
  return new Headers(%(out)s);
}
const dir = path.join(process.env.APPDATA, '9router-patch'), file = path.join(dir, 'ua-versions.json');
const write = (text, ahead = 0) => { fs.mkdirSync(dir, {recursive: true}); fs.writeFileSync(file, text);
  if (ahead) { const t = new Date(Date.now() + ahead); fs.utimesSync(file, t, t); } };
const uaOf = (head, version) => head + version + (head === 'codex_cli_rs/' ? TAIL : ' (external, cli)');
// what the statement must send for a codex number x and a claude-cli number y
const want = (x, y) => KIND === 'anthropic' ? {[R]: y, [OTH]: y}
  : {[R]: x, [O_R]: KIND === 'transport' ? undefined : x, [OTH]: x, [MSG]: y};
const check = (label, expected) => { for (const [url, ua] of Object.entries(expected)) {
  if (ua !== undefined) assert.equal(run(url).get('user-agent'), ua, label + ' ' + url); } };
// no file yet: the fallback literals, and nothing is read while the file is missing
check('no file', want(CODEX, CLI));
assert.equal(reads, 0);
// the dashboard wrote two newer numbers: both UA strings follow, every statement alike
write(JSON.stringify({auto: true, codex: '0.181.0', cli: '2.1.360', fetchedAt: '2026-12-28T00:00:00+00:00'}));
const X = uaOf('codex_cli_rs/', '0.181.0'), Y = uaOf('claude-cli/', '2.1.360');
check('file', want(X, Y));
for (let i = 0; i < 5; i++) run(R);
assert.equal(reads, 1, 'an unchanged file is read once (cache keyed on mtime and size)');
// a later write is picked up without a restart
write(JSON.stringify({auto: true, codex: '0.9.0', cli: '2.1.9'}), 5000);
check('rewritten', want(uaOf('codex_cli_rs/', '0.9.0'), uaOf('claude-cli/', '2.1.9')));
assert.equal(reads, 2);
// the env override still wins over the file
process.env['9R_UA_CODEX'] = 'Env/1';
if (KIND !== 'anthropic') { assert.equal(run(R).get('user-agent'), 'Env/1'); assert.equal(run(OTH).get('user-agent'), 'Env/1'); }
assert.equal(run(MSG).get('user-agent'), Y, 'the other value still comes from the file');
delete process.env['9R_UA_CODEX'];
// switched off: the file's own switch, or 9R_UA_AUTO for the router alone
write(JSON.stringify({auto: false, codex: '0.181.0', cli: '2.1.360'}), 10000);
check('auto false in the file', want(CODEX, CLI));
write(JSON.stringify({auto: true, codex: '0.181.0', cli: '2.1.360'}), 15000);
for (const off of ['0', ' off ', 'FALSE']) { process.env['9R_UA_AUTO'] = off; check('9R_UA_AUTO=' + off, want(CODEX, CLI)); }
delete process.env['9R_UA_AUTO'];
check('back on', want(X, Y));
// junk: only X.Y.Z counts, per side; a broken file means both fallbacks and never throws
const junk = [
  ['not json', want(CODEX, CLI)], ['null', want(CODEX, CLI)], ['"str"', want(CODEX, CLI)],
  ['[1,2]', want(CODEX, CLI)], ['{}', want(CODEX, CLI)],
  [JSON.stringify({codex: '0.181.0-beta', cli: '2.1.360'}), want(CODEX, Y)],
  [JSON.stringify({codex: '0.181.0', cli: '2.1.360 (external, cli)'}), want(X, CLI)],
  [JSON.stringify({codex: '1; rm -rf /', cli: 'v2.1.360'}), want(CODEX, CLI)],
  [JSON.stringify({codex: 181, cli: 216}), want(CODEX, CLI)],
  [JSON.stringify({codex: ' 0.181.0 ', cli: ''}), want(CODEX, CLI)],
];
for (let i = 0; i < junk.length; i++) { write(junk[i][0], 20000 + i * 1000); check('junk ' + junk[i][0], junk[i][1]); }
fs.unlinkSync(file);
check('file removed', want(CODEX, CLI));
""" % {"kind": kind, "provider": json.dumps(provider), "statement": statement, "out": out}
    _node(script, appdata=appdata)


def _installed_chunk(name: str) -> str:
    """The responses converter (module 81626) stayed in 9777.js from 0.5.123 to 0.6.1."""
    require_target_build()
    return (engine.build_dir() / "server" / "chunks" / name).read_text(encoding="utf-8")


def _extract_mapper(source: str) -> str:
    """Return the claude->openai content mapper as source (0.6.5: the function passed to au(...))."""
    marker = "au(f.h.CLAUDE,f.h.OPENAI,"
    start = source.index(marker) + len(marker)
    end = source.index("},null),c(19979)", start) + 1
    return source[start:end]


def _run_node(script: str, marker: str) -> None:
    """Feed the probe through stdin: the converter source exceeds the Windows argv limit."""
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node"], input=script, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and marker in r.stdout, r.stderr or r.stdout
