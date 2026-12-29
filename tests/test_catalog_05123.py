"""Offline behavior checks for the catalogue (the fixture file names keep the 0.5.123 build
they were first cut from; their text follows the build the catalogue targets)."""
import json
import subprocess

import pytest

import app_paths
import engine


@pytest.fixture(scope="module")
def catalog():
    return {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}


def require_target_build():
    """Skip unless the installed 9router is the version the catalogue targets. The probes that
    read its chunks would otherwise fail for the wrong reason on a machine that has not been
    upgraded yet (or already runs a newer build)."""
    import updater
    try:
        version = updater.current_version()
    except Exception as exc:
        pytest.skip(f"installed 9router not available: {exc}")
    if version != engine.target_version():
        pytest.skip(f"installed 9router is {version}, the catalogue targets {engine.target_version()}")


def run_js(tmp_path, script, commit_bytes="0"):
    """Run a CommonJS probe.

    The catalogue hands nothing to the client until a stream has shown 16 KB of real
    output (9R_STREAM_COMMIT_BYTES). The synthetic streams here are a few frames long
    and were written for "commit on first content", so they pin that mode by default;
    tests/test_soft_commit.py passes commit_bytes=None to exercise the real default.

    The probe runs in strict mode because the patched bundle does: a webpack module body
    that assigns an undeclared identifier throws there, while a sloppy probe would silently
    create a global and stay green (the 2026-12-20 incident)."""
    node = app_paths.which_on_path("node")
    if not node:
        pytest.skip("node not installed")
    probe = tmp_path / "probe.cjs"
    prelude = '"use strict";\nconst assert=require("node:assert/strict");\n'
    if commit_bytes is not None:
        prelude += 'process.env["9R_STREAM_COMMIT_BYTES"] ??= %s;\n' % json.dumps(commit_bytes)
    probe.write_text(prelude + script, encoding="utf-8")
    result = subprocess.run([node, str(probe)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr or result.stdout


def test_messages_preserves_only_valid_user_agent_for_configured_origin(catalog, tmp_path):
    run_js(tmp_path, r'''
const run=(rawHeaders,c)=>{
  const a={rawHeaders,providerSpecificData:{baseUrl:'https://provider.example.test/v1'}};
  const h={Authorization:'Bearer fixture'};
''' + catalog["ua-messages"].replace + r''';
  return new Headers(h);
};
const url='https://provider.example.test/v1/messages';
assert.equal(run({'User-Agent':'example-client/7'},url).get('user-agent'),'example-client/7');
assert.equal(run(new Headers({'user-agent':'example-client/8'}),url).get('user-agent'),'example-client/8');
for(const [raw,target] of [[{},url],[{'user-agent':'bad\nheader'},url],
  [{'user-agent':'x'.repeat(513)},url],[{'user-agent':'valid'},'https://provider.example.test.other.test/'],
  [{'user-agent':'valid'},'http://provider.example.test/v1/messages']]){
  assert.equal(run(raw,target).has('user-agent'),false);
}
assert.equal(run({},url).get('authorization'),'Bearer fixture');
''')


def test_model_listing_user_agent_and_server_auth(catalog, tmp_path):
    anth = catalog["ua-models-route"]
    agent = catalog["openai-compatible-agentrouter-ua-models"]
    agg = catalog["ua-models-agg"]
    run_js(tmp_path, r'''
const fetch=async (url,opts)=>({headers:new Headers(opts.headers),redirect:opts.redirect});
async function anthropic(req,b,c){return fetch(b,{''' + anth.replace + r''':c.apiKey,
  "anthropic-version":"2023-06-01",Authorization:`Bearer ${c.apiKey}`}})}
async function openai(req,b,cred){let j={apiKey:cred.apiKey,providerSpecificData:cred.providerSpecificData};let ''' + agent.replace + r''';return c}
function aggregate(c,a){let d={};''' + agg.replace + r'''`Bearer ${a.apiKey}`;return new Headers(d)}
(async()=>{
  const https='https://agentrouter.org/v1/models',client={headers:new Headers({'User-Agent':'example-client/7'})};
  const c={apiKey:'fixture',providerSpecificData:{baseUrl:'https://agentrouter.org/v1'}};
  for(const fn of [anthropic,openai]){
    const r=await fn(client,https,c);
    assert.equal(r.headers.get('user-agent'),'example-client/7');
    assert.equal(r.headers.get('authorization'),'Bearer fixture');
    assert.equal(r.redirect,'error');
    assert.equal((await fn({headers:new Map()},https,c)).headers.has('user-agent'),false);
    assert.equal((await fn({headers:new Map([['user-agent','bad\nheader']])},https,c)).headers.has('user-agent'),false);
  }
  const other='https://agentrouter.org.other.test/v1/models';
  assert.equal((await openai(client,other,c)).headers.has('user-agent'),false);
  assert.equal((await anthropic(client,other,c)).headers.has('user-agent'),false);
  assert.equal((await anthropic(client,'http://provider.example.test/v1/models',c)).headers.has('user-agent'),false);
  assert.equal((await anthropic(client,https,c)).headers.get('x-api-key'),'fixture');
  assert.equal(aggregate(https,c).get('user-agent'),'9router');
})();
''')


@pytest.mark.parametrize("platform", ["deno", "netlify"])
def test_relay_drops_hop_headers_without_hiding_client_metadata(catalog, tmp_path, platform):
    replacement = catalog[f"relay-strip-client-headers-{platform}"].replace
    if platform == "netlify":
        replacement = ('for(const k of Object.keys(forwardHeaders)){const lower=k.toLowerCase();'
                       + replacement + 'delete forwardHeaders[k];}}\nconst result=new Headers(forwardHeaders);')
    else:
        replacement += '\nconst result=newHeaders;'
    run_js(tmp_path, r'''
const entries={Host:'relay.test',Connection:'keep-alive, authorization, cf-connecting-ip',
  'Keep-Alive':'timeout=5','Proxy-Authorization':'local relay credential',
  'X-Forwarded-For':'192.0.2.1','CF-Connecting-IP':'192.0.2.2',
  'X-Nf-Client-Connection-IP':'192.0.2.3',Forwarded:'for=192.0.2.4',
  Authorization:'Bearer fixture','User-Agent':'example-client/1'};
const newHeaders=new Headers(entries),newRequestInit={headers:newHeaders};
const forwardHeaders={...entries};
''' + replacement + r'''
for(const name of ['host','connection','keep-alive','proxy-authorization']){
  assert.equal(result.has(name),false,name);
}
for(const name of ['X-Forwarded-For','CF-Connecting-IP','X-Nf-Client-Connection-IP',
  'Forwarded','Authorization','User-Agent']){
  assert.equal(result.get(name),entries[name],name);
}
''')


def test_netlify_reports_protected_site_without_changing_sso(catalog, tmp_path):
    patch = catalog["proxy-pool-netlify-sso-off"]
    route = ('let u=await t.json(),v=u.id||u.site_id,w=u.ssl_url||u.url;'
             'if(!v||!w)return d.NextResponse.json({error:"Netlify site created but no site URL returned"},{status:502});'
             'const H=w+"/.netlify/functions/relay",I={proxyUrl:H};'
             'return d.NextResponse.json({proxyPool:I,deployUrl:H},{status:201})')
    assert route.count(patch.find) == 1
    run_js(tmp_path, r'''
const d={NextResponse:{json:(body,{status})=>({body,status})}};
let calls=0;
const fetch=async()=>{calls++};
const g='https://api.example.test',t={},s='fixture',r='fixture-credential',q='fixture-credential',saved=[];
const e={ZO:async pool=>{saved.push(pool);return pool}};
async function deploy(sso_login){
  const t={json:async()=>({id:'site',ssl_url:'https://relay.example.test',sso_login})};
''' + route.replace(patch.find, patch.replace) + r'''
}
(async()=>{
  const protectedSite=await deploy(true);
  assert.equal(calls,0,'must not alter site protection');
  assert.equal(protectedSite.status,409);
  assert.match(protectedSite.body.error,/SSO/i);
  assert.equal(saved.length,1);assert.equal(saved[0].isActive,false);
  assert.equal(saved[0].deployMeta.siteId,'site');
  assert.ok(!JSON.stringify(protectedSite.body).includes('fixture-credential'));
  assert.equal((await deploy(false)).body.warning,undefined);
  assert.equal((await deploy(undefined)).body.warning,undefined);
})();
''')


def test_fallback_distinguishes_temporary_model_and_access_errors(catalog, tmp_path):
    source = (
        'function f(a,b,c=0,g=null){let h=b?("string"==typeof b?b:JSON.stringify(b)).toLowerCase():"";'
        'for(let b of d.t2)if(!b.provider||b.provider===g){if(b.text&&h&&h.includes(b.text)){'
        'if(b.backoff){let a=Math.min(c+1,d.EQ.maxLevel);return{shouldFallback:!0,cooldownMs:e(a),newBackoffLevel:a}}'
        'return{shouldFallback:!0,cooldownMs:b.cooldownMs,modelScoped:!!b.modelScoped}}'
        'if(b.status&&b.status===a){if(b.backoff){let a=Math.min(c+1,d.EQ.maxLevel);'
        'return{shouldFallback:!0,cooldownMs:e(a),newBackoffLevel:a}}'
        'return{shouldFallback:!0,cooldownMs:b.cooldownMs}}}'
        + catalog["4xx-rotate-instead-of-abort"].find
    )
    for patch_id in ("service-error-fast-recover", "4xx-rotate-instead-of-abort"):
        patch = catalog[patch_id]
        assert source.count(patch.find) == 1
        source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, source + r'''
const d={t2:[{text:'request not allowed',cooldownMs:5000},{status:401,cooldownMs:120000},
  {status:403,cooldownMs:120000},{status:404,cooldownMs:120000},{status:429,backoff:true}],
  EQ:{maxLevel:15},wf:30000};
const e=()=>2000;
const error=(code,message='')=>JSON.stringify({error:{code,message}});
for(const [status,body] of [
  [400,error('session_turn_limit_exceeded','This conversation has reached 105 model turns.')],
  [400,'invalid request'], [400,'This hit a content safety check'],
  [400,error('content-blocked','authentication_error')],
  [400,error('content-blocked','insufficient_quota')],
  [400,'request not allowed'],[401,'invalid key'],[402,'payment required'],
  [403,error('model_not_found')],[404,'generic HTML error'],[407,'proxy auth required'],
  [429,error('insufficient_quota')],[451,'unavailable for legal reasons'],
  [400,error('authentication_error','service_error')],
  [400,error('content-blocked','service_error; rate limit')],[400,error('content_blocked')],
  [406,error('model_not_supported')],
  [400,"Model 'fixture-model' does not accept image input."]
]){
  assert.equal(f(status,body).shouldFallback,true,`${status}: ${body}`);
}
for(const [status,body] of [[400,error('service_error')],[502,'upstream non-SSE: 502'],
  [502,new Error('fetch failed',{cause:{code:'ECONNRESET'}})]]){
  assert.equal(f(status,body).shouldFallback,true);
  assert.equal(f(status,body).cooldownMs,5000);
}
assert.equal(f(500,new Error('invalid request')).cooldownMs,5000);
assert.equal(f(429,error('rate_limit_exceeded')).cooldownMs,2000);
''')


def test_workbuddy_named_function_choice_preserves_requested_tool(catalog, tmp_path, monkeypatch):
    legacy = catalog["workbuddy-tool-choice-string"]
    members = [p for p in catalog.values() if p.group == legacy.group]
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    prior = legacy.replace.replace(engine._WB_TOOL_EFFORT_NEW, engine._WB_TOOL_EFFORT_OLD)
    assert prior != legacy.replace
    for label, body in (("clean", legacy.find), ("prior-release", prior)):
        build = tmp_path / label
        build.mkdir()
        chunk = build / "chunk.js"
        source = ("class B{constructor(a){this.provider=a}transformRequest(a,b,c,d){return b}"
                  "async execute(a){return this.transformRequest(a.model,a.body)}}"
                  "class C extends B{transformRequest(a,b,c,d){let e=super.transformRequest(a,b,c,d);"
                  + body + 'return e}parseError(a,b){if(b)try{let a=JSON.parse(b),'
                  'c=a?.msg||a?.message||a?.error?.message||"";}catch{}}}')
        chunk.write_text(source, encoding="utf-8")
        engine.apply(build, members, ids=[legacy.id])
        patched = chunk.read_text(encoding="utf-8")
        run_js(tmp_path, patched + r''';
const tools=[{type:'function',function:{name:'read_item'}},
  {type:'function',function:{name:'list_items'}}];
const run = (provider, choice) => new C(provider).execute({body:{tools,tool_choice:choice}});
(async()=>{
  for(const choice of [{type:'function',function:{name:'read_item'}},
    {type:'function',name:' read_item '}]){
    const result=await run('workbuddy',choice);
    assert.deepEqual(result.tools,[tools[0]]);
    assert.equal(result.tool_choice,'required');
  }
  for(const choice of ['auto','none','required']){
    const result=await run('workbuddy',{type:choice});
    assert.equal(result.tool_choice,choice);
    assert.deepEqual(result.tools,tools);
  }
  const named={type:'function',function:{name:'list_items'}};
  const other=await run('codebuddy-intl',named);
  assert.deepEqual(other.tool_choice,named);
  assert.deepEqual(other.tools,tools);
  for(const name of ['missing','',7]){
    const invalid=await run('workbuddy',{type:'function',function:{name}});
    assert.equal(invalid.response.status,400);
    assert.equal((await invalid.response.json()).error.param,'tool_choice');
  }
  assert.equal(tools.length,2);
})().catch(e=>{console.error(e);process.exitCode=1});
''')
        assert engine.apply(build, members, ids=[legacy.id]) == []
        assert all(s.state == "applied" for s in engine.scan(build, members))
        engine.revert(build, members, legacy.group)
        assert chunk.read_text(encoding="utf-8") == source.replace(body if label == "prior-release" else legacy.replace, legacy.find)


def test_workbuddy_device_consent_and_chat_are_separate_from_codebuddy(catalog, tmp_path):
    registration = catalog["workbuddy-provider-def"].replace
    start = registration.index('{id:"workbuddy"')
    profile = registration[start:registration.index(',{id:"zed"', start)]
    flow = catalog["workbuddy-oauth-flow"]
    transform = catalog["workbuddy-tool-choice-string"].replace
    run_js(tmp_path, 'const p=' + json.dumps({"profile": profile,
           "oauth": flow.replace.removeprefix(flow.find).rstrip(","), "transform": transform}) + r''';
const provider=Function('return ('+p.profile+')')();
assert.equal(provider.alias,'wb');
assert.equal(provider.transport.baseUrl,'https://www.workbuddy.ai/v2/chat/completions');
assert.equal(provider.transport.usage.url,'https://www.workbuddy.ai/v2/billing/meter/get-user-resource');
assert.equal(provider.transport.auth.scheme,'bearer');
assert.equal(provider.transport.headers,undefined);
const body={messages:[{role:'system',content:'original context'},{role:'user',content:'fixture'}],
  tool_choice:{type:'function'}};
const result=Function('e',p.transform+'\nreturn e').call({provider:'workbuddy'},body);
assert.equal(result.messages[0].content,'original context');
assert.deepEqual(result.messages[1].content,[{type:'text',text:'fixture'}]);
assert.equal(result.tool_choice,'required');
let n=0;
const flow=Function('fetch','return ({'+p.oauth+'}).workbuddy')(async(url,opts)=>{
  const u=new URL(url);
  assert.equal(u.origin,'https://www.workbuddy.ai');
  assert.equal(opts.redirect,'error');
  assert.equal(new Headers(opts.headers).has('user-agent'),false);
  const result=[{code:0,data:{state:'fixture-state',authUrl:'https://www.workbuddy.ai/authorize'}},
    {code:11217},{code:0,data:{accessToken:'fixture-token',refreshToken:'fixture-refresh'}}][n++];
  assert.equal(u.pathname,n===1?'/v2/plugin/auth/state':'/v2/plugin/auth/token');
  // Server rejects platform-less state requests with 10001:platform is empty.
  if(n===1)assert.equal(u.searchParams.get('platform'),'workbuddy-ai');
  if(n>1)assert.equal(u.searchParams.get('state'),'fixture-state');
  return {ok:true,json:async()=>result};
});
(async()=>{
  const auth=await flow.requestDeviceCode(flow.config);
  assert.equal(auth.verification_uri,'https://www.workbuddy.ai/authorize');
  assert.equal((await flow.pollToken(flow.config,auth.device_code)).data.error,'authorization_pending');
  assert.equal(flow.mapTokens((await flow.pollToken(flow.config,auth.device_code)).data).refreshToken,'fixture-refresh');
  assert.equal(n,3);
})();
''')
    poll = catalog["workbuddy-oauth-poll-dispatch"]
    assert '"workbuddy"' not in poll.find and '"workbuddy"' in poll.replace


def test_responses_tool_names_survive_image_history(catalog, tmp_path, monkeypatch):
    # Dispatch bindings from the pristine 0.6.5 build.
    source = ('function dispatch(aw,aD,aE,aI,aQ,ax){let S, bj=aw.input?.length;'
              'S?.debug?.("REQUEST",`${aD.toUpperCase()} | ${aE} | ${bj} msgs`);'
              'return {body:aw,reverse:ax}}')
    chunk = tmp_path / "dispatch.js"
    chunk.write_text(source, encoding="utf-8")
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    engine.apply(tmp_path, [p for p in catalog.values() if p.find in source])
    run_js(tmp_path, chunk.read_text(encoding="utf-8") + r'''
const name='desktop:Read Image', retired='desktop/Read Image';
const image={type:'input_image',image_url:'data:image/png;base64,AA=='};
const fixture={
  tools:[{type:'function',name},{type:'function',name:'_9r_tool_1'},
    {type:'function',name:'namespace.Read-v2'}],
  tool_choice:{type:'function',name},
  input:[{type:'function_call',name,call_id:'call_1',arguments:'{"path":"fixture.png"}'},
    {type:'function_call_output',call_id:'call_1',output:'image read'},
    {type:'message',role:'user',content:[image]},
    {type:'function_call',name:retired,call_id:'call_2',arguments:'{}'},
    {type:'function_call_output',call_id:'call_2',output:'done'}]};
const existing=new Map([['_9r_tool_2','original'],[name,'client:Read Image']]);
const {body,reverse}=dispatch(structuredClone(fixture),'openai-compatible-chat-x','gpt-6.3-astra','openai','openai-responses',existing);
const patch=body.tools[0].name, ns=body.tools[2].name, prior=body.input[3].name;
for(const value of [patch,ns,prior]) assert.match(value,/^[A-Za-z0-9_-]{1,64}$/);
assert.equal(new Set([patch,ns,prior,'_9r_tool_1','_9r_tool_2']).size,5);
assert.equal(body.tools[1].name,'_9r_tool_1');
assert.equal(body.tool_choice.name,patch);
assert.deepEqual(body.input,[{...fixture.input[0],name:patch},...fixture.input.slice(1,3),
  {...fixture.input[3],name:prior},fixture.input[4]]);
assert.equal(reverse.get(patch),'client:Read Image');
assert.equal(reverse.get(ns),'namespace.Read-v2');
assert.equal(reverse.get(prior),retired);
assert.equal(reverse.get('_9r_tool_2'),'original');
assert.equal(existing.size,2);
const noTools={input:structuredClone(fixture.input)};
assert.match(dispatch(noTools,'openai-compatible-chat-x','gpt-6.3-astra','openai','openai-responses').body.input[3].name,/^[A-Za-z0-9_-]{1,64}$/);
for(const [from,to] of [['openai','openai'],['claude','openai']])
  assert.deepEqual(dispatch(structuredClone(fixture),'openai-compatible-chat-x','gpt-6.3-astra',from,to).body,fixture);
''')
