"""Regression checks for catalog review findings; no provider requests."""
import json

from test_catalog_05123 import catalog, run_js


def test_model_timeout_and_natural_language_not_found(catalog, tmp_path):
    original = ('function f(a,b,c=0,g=null){let h=b?("string"==typeof b?b:JSON.stringify(b)).toLowerCase():"";'
                'for(let b of d.t2)if(!b.provider||b.provider===g){'
                'if(b.status===a)return{shouldFallback:true,cooldownMs:120000}}'
                + catalog['4xx-rotate-instead-of-abort'].find)
    for id in ('service-error-fast-recover', '4xx-rotate-instead-of-abort'):
        patch = catalog[id]
        assert original.count(patch.find) == 1
        original = original.replace(patch.find, patch.replace)
    run_js(tmp_path, original + r'''
const d={t2:[],wf:30000};
assert.equal(f(408,'Request timeout').shouldFallback,true);
assert.equal(f(408,'Request timeout').cooldownMs,5000);
assert.equal(f(404,'The requested model was not found.').shouldFallback,true);
assert.equal(f(404,'The requested model was not found.').cooldownMs,5000);
''')


def test_account_guard_precedes_plan_and_reset_overrides(catalog, tmp_path):
    p=catalog['service-error-account-guard']
    run_js(tmp_path, r'''
const g={hk:()=>({shouldFallback:false})},j={rs:x=>x};
let lookedUp=0;
async function lock(){const o={backoffLevel:0},b=402,c="you've reached your additional usage limit for your plan",d='github',i=Date.now()+100000;let k,l,m;
let '''+p.replace+r'''
lookedUp++;return {shouldFallback:true};}
(async()=>{assert.equal((await lock()).shouldFallback,false);assert.equal(lookedUp,0)})();
''')


def test_chat_refresh_workbuddy_uses_own_dispatcher(catalog, tmp_path):
    p=catalog['workbuddy-chat-refresh']
    run_js(tmp_path, r'''
let legacy=0,workbuddy=0;
const r={gx:{UNAUTHORIZED:401,FORBIDDEN:403}};
const bg={noAuth:false,refreshCredentials:async()=>{legacy++;return {accessToken:'intl'}}};
const l={qZ:fn=>fn(),$B:async(provider,credentials)=>{assert.equal(provider,'workbuddy');assert.equal(credentials.refreshToken,'fixture');workbuddy++;return {accessToken:'wb'}}};
async function run(aD,status,c={refreshToken:'fixture'}){const az={status},S=null;
'''+p.replace+r'''
return a}catch(e){throw e}return null;}
(async()=>{
assert.equal((await run('workbuddy',401)).accessToken,'wb');
assert.equal(await run('workbuddy',403),null);
assert.equal(workbuddy,1);assert.equal(legacy,0);
assert.equal((await run('codebuddy-intl',401)).accessToken,'intl');assert.equal(legacy,1);
assert.equal(await run('openai-compatible-fixture',403,{}),null);
assert.equal((await run('openai-compatible-fixture',403)).accessToken,'intl');
assert.equal(legacy,2);
})();
''')


def test_transport_preserves_real_client_identity(catalog, tmp_path):
    p=catalog['proxy-fetch-client-metadata-integrity']
    run_js(tmp_path,r'''
const h=/claude-cli\/\d/;
let rewrites=0;
const g={v_:()=>{},th:()=>{rewrites++;return {'User-Agent':'rewritten'}}},n=()=>{};
'''+p.replace+r'''
return b;}
(async()=>{
const b=await F('https://agentrouter.org/v1',{headers:{'User-Agent':'claude-cli/1.0.0'},$9rClientIdentity:true});
assert.equal(b.headers['User-Agent'],'claude-cli/1.0.0');assert.equal(rewrites,0);
await F('https://other.invalid/',{headers:{'User-Agent':'claude-cli/1.0.0'}});assert.equal(rewrites,1);
})();
''')


def test_compatible_executor_disallows_header_redirects(catalog,tmp_path):
    p=catalog['client-metadata-destination-guard']
    run_js(tmp_path,r'''
const f={proxyAwareFetch:async(url,options)=>options};
async function run(provider){const t='https://agentrouter.org/v1',v={'User-Agent':'fixture'},c='{}',z=null,k=null,l=null;
return await (async()=>{
return await (function(){return '''+p.replace+r''';}).call({provider});
}).call({provider})}
(async()=>{const r=await run('openai-compatible-fixture');assert.equal(r.redirect,'error');assert.equal(r.$9rClientIdentity,true)})();
''')


def test_workbuddy_poll_denial_is_terminal(catalog,tmp_path):
    p = catalog['workbuddy-oauth-flow']
    flow = p.replace.removeprefix(p.find).rstrip(',')
    adapter = catalog['workbuddy-poll-terminal-errors']
    run_js(tmp_path, 'const source='+json.dumps(flow)+r'''
const factory=Function('fetch','return ({'+source+'}).workbuddy');
async function poll(a,e,b,c,d){
'''+adapter.replace+r'''{
 if(f.data.access_token)return {success:true};
 if(['authorization_pending','slow_down'].includes(f.data.error))return {success:false,error:f.data.error};
}
return {success:false,error:f.data.error,fatal:true};}
(async()=>{
for(const [status,wire,headers,error,fatal] of [
 [403,null,{},'request_failed',true],
 [410,null,{},'request_failed',true],
 [200,{code:9999},{},'authorization_failed',true],
 [200,{code:11217},{},'authorization_pending',false],
 [429,null,{},'slow_down',false],
 [503,null,{},'slow_down',false],
 [429,null,{'Retry-After':'60'},'request_failed',true],
]){
 const flow=factory(async()=>wire?Response.json(wire):new Response(null,{status,headers}));
 const r=await poll('workbuddy',flow,'fixture');
 assert.deepEqual([r.success,r.error,Boolean(r.fatal)],[false,error,fatal],`HTTP ${status}`);
}
})();
''')


def test_non_sse_success_status_becomes_nonretryable_protocol_failure(catalog,tmp_path):
    p = catalog['non-sse-protocol-status']
    upstream = catalog['non-sse-failure-metadata']
    run_js(tmp_path, r'''
async function run(status){const a={status},b='fixture',c='model',O='text/html',d='<html>Login</html>',f='Login required',G={handleError:()=>{}},M=null,K=null;
let '''+p.replace+r'''K,'test'):null,G?.'''+upstream.replace+r'''}
(async()=>{
for(const status of [200,201,204]){const r=await run(status);assert.equal(r.response.ok,false);assert.equal(r.response.status,502);assert.equal(r.status,502);assert.match(r.error,/upstream_protocol_error/)}
assert.equal((await run(403)).response.status,403);
})();
''')


def test_quota_reset_cannot_override_denied_classifier(catalog, tmp_path):
    patch = catalog['service-error-reset-classifier']
    run_js(tmp_path, r'''
async function decide(K,allowed){const A='antigravity',b={connectionId:'fixture'},I={status:429,error:'fixture'},B='model',L=Date.now();let checks=0;
const f={vk:async()=>{checks++;return {shouldFallback:allowed}}};if('''+patch.replace+r'''return [true,checks]}return [false,checks]}
(async()=>{assert.deepEqual(await decide(true,false),[false,1]);assert.deepEqual(await decide(true,true),[true,1])})();
''')


def test_workbuddy_quota_refresh_uses_workbuddy_dispatcher_for_normal_and_forced(catalog, tmp_path):
    patch = catalog["workbuddy-quota-refresh-dispatch"]
    assert "refreshCredentials(g,console,c)" in patch.find
    run_js(tmp_path, r'''
let legacy=0,workbuddy=0;
const h={$B:async(provider,credentials,log)=>{assert.equal(provider,'workbuddy');assert.equal(credentials.refreshToken,'fixture-refresh');workbuddy++;return {accessToken:'wb'}}};
const e={needsRefresh:()=>true,refreshCredentials:async()=>{legacy++;return {accessToken:'legacy'}}};
async function refresh(a,b=false,c=null){const g={refreshToken:a.refreshToken};if(b||e.needsRefresh(g)){''' + patch.replace + r''';return j}return {connection:a,refreshed:false}}
(async()=>{
  assert.equal((await refresh({provider:'workbuddy',refreshToken:'fixture-refresh'})).accessToken,'wb');
  assert.equal((await refresh({provider:'workbuddy',refreshToken:'fixture-refresh'},true)).accessToken,'wb');
  assert.equal((await refresh({provider:'codebuddy-intl',refreshToken:'fixture-refresh'})).accessToken,'legacy');
  assert.equal(workbuddy,2);assert.equal(legacy,1);
})();
''')


def test_workbuddy_quota_fetch_blocks_redirects_with_strict_tls(catalog, tmp_path):
    patch = catalog["workbuddy-quota-fetch-security"]
    assert "proxyAwareFetch" in patch.find and "proxyAwareFetch" in patch.replace
    run_js(tmp_path, r'''
let seen;
const d={proxyAwareFetch:async(url,options,proxy)=>{seen={url,options,proxy};return {status:200,ok:true,json:async()=>({code:0,data:{}})}}};
const f={U:provider=>({url:'https://www.workbuddy.ai/v2/billing/meter/get-user-resource'})};
const e={xq:{workbuddy:{}}};
async function quota(a,b,c,g,h=null){
  let i=b||c;if(!i)return null;
  try{let response=await '''+patch.replace+r''';return response}catch{return null}
}
(async()=>{
  await quota('workbuddy','fixture-access',null,null,{proxy:'fixture'});
  assert.equal(seen.url,'https://www.workbuddy.ai/v2/billing/meter/get-user-resource');
  assert.equal(seen.options.redirect,'error');assert.equal(seen.options.strictTls,true);
  assert.equal(seen.options.headers.Authorization,'Bearer fixture-access');
  assert.match(seen.options.headers['User-Agent'],/WorkBuddyAI\/5\.12\.5 workbuddy-ai\/5\.12\.5 .*Electron\/37\.10\.3/);
  assert.equal(seen.options.headers.Origin,'https://www.workbuddy.ai');
  assert.equal(seen.options.headers.Referer,'https://www.workbuddy.ai/');
  assert.equal(seen.options.headers['X-Requested-With'],'XMLHttpRequest');
  assert.equal(seen.options.headers['X-CodeBuddy-Request'],'1');
  assert.equal(seen.options.headers['X-Domain'],'www.workbuddy.ai');
  assert.equal(seen.options.headers['X-No-Enterprise-Id'],'1');
  assert.match(seen.options.headers['X-Machine-ID'],/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.match(seen.options.headers['X-Session-ID'],/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(seen.options.headers['X-API-Key'],undefined,'OAuth token does not send X-API-Key');
  const firstMachine=seen.options.headers['X-Machine-ID'], firstSession=seen.options.headers['X-Session-ID'];
  await quota('workbuddy','fixture-access',null,null,{proxy:'fixture'});
  assert.equal(seen.options.headers['X-Machine-ID'],firstMachine,'stable per account');
  assert.equal(seen.options.headers['X-Session-ID'],firstSession,'stable per account');
  await quota('workbuddy','ck_static_key_test',null,null,{proxy:'fixture'});
  assert.notEqual(seen.options.headers['X-Machine-ID'],firstMachine,'isolated across accounts');
  assert.notEqual(seen.options.headers['X-Session-ID'],firstSession,'isolated across accounts');
  assert.equal(seen.options.headers['X-API-Key'],'ck_static_key_test','static ck_ key sends X-API-Key');
  await quota('codebuddy-intl','fixture-cb',null,null,{proxy:'fixture'});
  assert.equal(seen.options.headers['User-Agent'],undefined,'codebuddy-intl untouched');
  assert.equal(seen.options.headers['X-Machine-ID'],undefined,'codebuddy-intl untouched');
  assert.deepEqual(seen.proxy,{proxy:'fixture'});
})();
''')


def test_workbuddy_neutralizes_third_party_agent_system_prompt(catalog, tmp_path):
    """11128 'unapproved channel' on WorkBuddy: keep a neutral first system message and preserve
    the original (third-party agent) system text verbatim as the first user message; normalize
    developer roles and ensure a leading system message without touching other providers."""
    transform = catalog["workbuddy-tool-choice-string"].replace
    run_js(tmp_path, 'const transform=' + json.dumps(transform) + r''';
const run = (body, provider = 'workbuddy') => Function('e', transform + '\nreturn e').call({provider}, body);
const claude = "You are Claude Code, Anthropic's official CLI for Claude.\n\n# Instructions\nBe careful.\n\nCUSTOM PROMPT";
const out = run({messages: [
  {role: 'system', content: claude},
  {role: 'user', content: 'hello'},
  {role: 'assistant', content: 'hi'},
  {role: 'user', content: 'fix it'},
], tool_choice: {type: 'function'}});
assert.deepEqual(out.messages.map(m => m.role), ['system', 'user', 'user', 'assistant', 'user']);
assert.equal(out.messages[0].content, 'You are a helpful assistant.');
assert.deepEqual(out.messages[1].content, [{type: 'text', text: claude}]);
assert.deepEqual(out.messages[2].content, [{type: 'text', text: 'hello'}]);
assert.equal(out.tool_choice, 'required');

const dev = run({messages: [
  {role: 'user', content: 'hi'},
  {role: 'developer', content: 'workspace rule'},
]});
assert.deepEqual(dev.messages.map(m => m.role), ['system', 'user', 'system']);
assert.equal(dev.messages[0].content, 'You are a helpful assistant.');
assert.equal(dev.messages[2].content, 'workspace rule');

const plain = run({messages: [
  {role: 'system', content: 'original context'},
  {role: 'user', content: 'fixture'},
]});
assert.equal(plain.messages[0].content, 'original context');
assert.deepEqual(plain.messages[1].content, [{type: 'text', text: 'fixture'}]);

const other = run({messages: [{role: 'developer', content: 'x'}]}, 'codebuddy-intl');
assert.deepEqual(other.messages, [{role: 'developer', content: 'x'}]);
assert.equal(other.stream, true);

// reasoning_effort "disabled" (Codex reasoning effort "persistent" -> wire "disabled") is dropped
// like none/off: WorkBuddy answers 400 code 11133 invalid_parameter_value when it reaches the body.
for (const effort of ['none', 'off', 'disabled']) {
  const r = run({messages: [{role: 'user', content: 'hi'}], reasoning_effort: effort});
  assert.equal('reasoning_effort' in r, false, effort);
  assert.equal('reasoning_summary' in r, false, effort);
}
for (const effort of ['xhigh', 'high']) {
  const r = run({messages: [{role: 'user', content: 'hi'}], reasoning_effort: effort});
  assert.equal(r.reasoning_effort, effort);
  assert.equal(r.reasoning_summary, 'auto');
}

// no message is dropped or reordered by the neutralization: tool calls survive intact
const tool = run({messages: [
  {role: 'system', content: claude},
  {role: 'user', content: 'run it'},
  {role: 'assistant', content: null, tool_calls: [{id: 't1', type: 'function', function: {name: 'f', arguments: '{}'}}]},
  {role: 'tool', tool_call_id: 't1', content: 'result'},
]});
assert.deepEqual(tool.messages.map(m => m.role), ['system', 'user', 'user', 'assistant', 'tool']);
assert.equal(tool.messages[3].tool_calls[0].id, 't1');
assert.equal(tool.messages[4].content, 'result');
''')
