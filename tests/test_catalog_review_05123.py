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
const f={hk:()=>({shouldFallback:false})},h={rs:x=>x};
let lookedUp=0;
async function lock(){const p={backoffLevel:0},b=402,c="you've reached your additional usage limit for your plan",e='github',k=Date.now()+100000;
let '''+p.replace+r'''
lookedUp++;return {shouldFallback:true};}
(async()=>{assert.equal((await lock()).shouldFallback,false);assert.equal(lookedUp,0)})();
''')


def test_chat_refresh_workbuddy_uses_own_dispatcher(catalog, tmp_path):
    p=catalog['workbuddy-chat-refresh']
    run_js(tmp_path, r'''
let legacy=0,workbuddy=0;
const q={gx:{UNAUTHORIZED:401,FORBIDDEN:403}};
const a4={noAuth:false,refreshCredentials:async()=>{legacy++;return {accessToken:'intl'}}};
const k={qZ:fn=>fn(),$B:async(provider,credentials)=>{assert.equal(provider,'workbuddy');assert.equal(credentials.refreshToken,'fixture');workbuddy++;return {accessToken:'wb'}}};
async function run(aw,status){const as={status},c={refreshToken:'fixture'},d=null;
'''+p.replace+r'''
return a}catch(e){throw e}return null;}
(async()=>{
assert.equal((await run('workbuddy',401)).accessToken,'wb');
assert.equal(await run('workbuddy',403),null);
assert.equal(workbuddy,1);assert.equal(legacy,0);
assert.equal((await run('codebuddy-intl',401)).accessToken,'intl');assert.equal(legacy,1);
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
const b=await G('https://agentrouter.org/v1',{headers:{'User-Agent':'claude-cli/1.0.0'},$9rClientIdentity:true});
assert.equal(b.headers['User-Agent'],'claude-cli/1.0.0');assert.equal(rewrites,0);
await G('https://other.invalid/',{headers:{'User-Agent':'claude-cli/1.0.0'}});assert.equal(rewrites,1);
})();
''')


def test_compatible_executor_disallows_header_redirects(catalog,tmp_path):
    p=catalog['client-metadata-destination-guard']
    run_js(tmp_path,r'''
const f={proxyAwareFetch:async(url,options)=>options};
async function run(provider){const t='https://agentrouter.org/v1',v={'User-Agent':'fixture'},a='{}',z=null,c=null,l=null;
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
async function run(status){const a={status},b='fixture',c='model',N='text/html',d='<html>Login</html>',f='Login required',G={handleError:()=>{}},L=null,K=null;
let '''+p.replace+r'''K,'test'):null,G?.'''+upstream.replace+r'''}
(async()=>{
for(const status of [200,201,204]){const r=await run(status);assert.equal(r.response.ok,false);assert.equal(r.response.status,502);assert.equal(r.status,502);assert.match(r.error,/upstream_protocol_error/)}
assert.equal((await run(403)).response.status,403);
})();
''')


def test_quota_reset_cannot_override_denied_classifier(catalog, tmp_path):
    patch = catalog['service-error-reset-classifier']
    run_js(tmp_path, r'''
async function decide(y,allowed){const B='antigravity',b={connectionId:'fixture'},u={status:429,error:'fixture'},C='model',z=Date.now();let checks=0;
const f={vk:async()=>{checks++;return {shouldFallback:allowed}}};if('''+patch.replace+r'''return [true,checks]}return [false,checks]}
(async()=>{assert.deepEqual(await decide(true,false),[false,1]);assert.deepEqual(await decide(true,true),[true,1])})();
''')
