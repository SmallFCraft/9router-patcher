"""AgentRouter failover and lock hygiene (2026-12-27): account loop, account guard and the error-body parser.

Every probe runs the real catalogue bytes in strict mode; nothing talks to a provider.
  first-content-next-model (order 121) — a response-header timeout goes back to the combo like a
      first-content timeout: the remaining accounts of the model are not tried, no key is locked.
  service-error-account-guard (order 89, r2) — a request-scoped verdict and a 400 content-blocked
      return to the combo without writing key state.
  retry-after-honor (order 156) — a 429 carries its Retry-After header / retry_after body field
      into resetsAtMs, which the account loop turns into the lock deadline.
"""
import json
from pathlib import Path

import pytest

import engine
from test_catalog_05123 import require_target_build, run_js
from test_payload_too_large import _applied, _installed_chunk, _lock_fn


def _patches():
    return {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}


def _migrated(name, anchor):
    """An installed chunk with every earlier payload revision rewritten, as apply sees it."""
    patches = engine.load_patches(engine.PATCHES_FILE)
    texts = {Path(name): _installed_chunk(anchor)}
    engine._migrate_texts(texts, patches)
    return texts[Path(name)], patches


def test_header_timeout_bypasses_account_rotation_with_kill_switch(tmp_path):
    by = _patches()
    patch = by["first-content-next-model"]
    assert patch.find == 'if(I.success)return I.response;let J="claude"===A?(0,p.h_)(I.status,I.error,I.response?.headers):null;'
    assert patch.replace.startswith('if(I.success||I.status===504&&I.code==="9R_FIRST_CONTENT_TIMEOUT"||I.status===502&&')
    branch = patch.replace[:patch.replace.index("let J=")]          # the early return alone: the tail needs A and p
    run_js(tmp_path, "const branch=" + json.dumps(branch) + r''';
const route=Function('I','vk','"use strict";return (async()=>{'+branch+'return await vk()})()');
(async()=>{
  const response=Response.json({error:{message:'timeout'}},{status:502});let calls=0;
  const vk=async()=>{calls++;return 'locked'};
  const headerTimeout={success:false,status:502,error:'[9R_RESPONSE_HEADER_TIMEOUT]: response header timeout after 90000ms',response};
  const off=async value=>{if(value===undefined)delete process.env['9R_HEADER_TIMEOUT_NEXT_MODEL'];else process.env['9R_HEADER_TIMEOUT_NEXT_MODEL']=value};
  // what the executor's catch builds once the header budget is spent: the error text is the only mark
  await off(undefined);calls=0;
  assert.strictEqual(await route(headerTimeout,vk),response);assert.equal(calls,0,'default: back to the combo before vk');
  assert.strictEqual(await route({success:false,status:502,error:new Error('response header timeout after 30ms'),response},vk),response);
  assert.equal(calls,0,'an Error object is read through .message');
  for(const value of ['0','false','off','NO']){
    await off(value);calls=0;
    assert.strictEqual(await route(headerTimeout,vk),'locked',value);assert.equal(calls,1,value+': classified and locked again');
  }
  await off(undefined);calls=0;
  // every other failure keeps the account loop: other 502s, other statuses
  for(const result of [{success:false,status:502,error:'[502]: upstream unavailable',response},
                       {success:false,status:502,error:'[FETCH_FAILED]: response header timeout',response},
                       {success:false,status:503,error:'[503]: response header timeout after 90000ms',response},
                       {success:false,status:504,error:'[504]: upstream gateway timeout',response}]){
    assert.strictEqual(await route(result,vk),'locked',result.error);calls=0;
  }
  // the watchdog's first-content timeout and a success return before any account work, as before
  assert.strictEqual(await route({success:false,status:504,code:'9R_FIRST_CONTENT_TIMEOUT',error:'upstream first content timeout after 30000ms',response},vk),response);
  assert.strictEqual(await route({success:true,response},vk),response);
  assert.equal(calls,0);
  await off(undefined);
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_request_scoped_verdicts_do_not_lock_the_account(tmp_path):
    """r2 of the account guard. vk is the installed function with the catalogue applied; hk is a stub so each
    verdict shape can be pinned: the generic 4xx branch of the classifier (requestScoped), a 400 content-blocked
    (the fast-recover classifier returns no flag for it), and the shapes that must keep locking."""
    require_target_build()
    by = _patches()
    source, _ = _migrated("8271.js", "async function r(a,b,c,d=null,f=null,i=null){")
    lock = _lock_fn(_applied(source, by["service-error-account-guard"]))
    run_js(tmp_path, "const LOCK=" + json.dumps(lock) + r''';
const writes=[],warns=[];
const e={getProviderConnections:async()=>[{id:'key-1',name:'Key 1',backoffLevel:0}],updateProviderConnection:async(id,patch)=>{writes.push(patch)}};
const n={warn:(...a)=>warns.push(a.join(' '))};
let decision;
const g={hk:()=>decision,S5:(model,ms)=>({['modelLock_'+model]:new Date(Date.now()+ms).toISOString()}),Bl:()=>false,Qo:()=>'',kJ:()=>null};
const vk=Function('e','g','h','j','n','const r=('+LOCK+');return r')(e,g,{fh:3600000},{rs:x=>x},n);
const run=async(status,message,{resetsAtMs=null,provider='openai-compatible-chat-x'}={})=>{writes.length=0;warns.length=0;
  return {out:await vk('key-1',status,message,provider,null,resetsAtMs),writes:[...writes],warns:[...warns]}};
const noLock=(r,note)=>{assert.equal(r.out.shouldFallback,false,note);assert.equal(r.out.cooldownMs,0,note);
  assert.equal(r.out.requestScoped,true,note);assert.equal(r.writes.length,0,note+': no key state');assert.equal(r.warns.length,0,note)};
(async()=>{
  // the generic 4xx branch of the classifier: requestScoped with shouldFallback — it used to lock the key for 5 s and rotate
  decision={shouldFallback:true,cooldownMs:5000,requestScoped:true};
  noLock(await run(400,'{"error":{"code":"invalid_request","message":"bad input"}}'),'generic request-scoped 400');
  noLock(await run(405,'method not allowed'),'request-scoped 405');
  noLock(await run(400,'bad input',{resetsAtMs:Date.now()+60000}),'request-scoped with a reset hint: nothing is locked, nothing to override');
  // content-blocked: the fast-recover classifier returns no flag, the guard recognises the text itself
  decision={shouldFallback:true,cooldownMs:5000};
  for(const [status,message,note] of [
    [400,'content-blocked','bare text'],
    [400,'[400]: {"error":{"code":"content-blocked","message":"content-blocked (request id: fixture)","type":"agent_router_api_error"}}','AgentRouter body'],
    [400,'{"error":{"code":"content_blocked"}}','underscore spelling'],
    [400,{error:{code:'content-blocked'}},'error passed as an object']]){
    noLock(await run(status,message),'content-blocked '+note);
  }
  assert.equal((await run(401,'content-blocked')).writes.length,1,'content-blocked on a 401 is still a key problem');
  // the shapes that keep locking the account
  const locks=async(status,message,note,d)=>{
    decision=d;
    const r=await run(status,message);
    assert.equal(r.out.shouldFallback,true,note);assert.equal(r.writes.length,1,note);assert.equal(r.writes[0].testStatus,'unavailable',note);
    assert.equal(r.warns.length,1,note);
    return r;
  };
  await locks(400,'{"error":{"code":"service_error"}}','service_error',{shouldFallback:true,cooldownMs:5000});
  await locks(429,'{"error":{"code":"token_cooldown"}}','429 backoff',{shouldFallback:true,cooldownMs:2000,newBackoffLevel:1});
  await locks(404,'model not found','404',{shouldFallback:true,cooldownMs:120000});
  await locks(500,'internal error','5xx',{shouldFallback:true,cooldownMs:30000});
  // the kill switch: 9R_REQUEST_SCOPED_NO_LOCK=0/false/no/off hands the generic 4xx back their 5 s lock and
  // the account rotation; a 400 content-blocked keeps its own rule whatever the switch says
  const withSwitch=async(value,fn)=>{const old=process.env['9R_REQUEST_SCOPED_NO_LOCK'];
    if(value===undefined)delete process.env['9R_REQUEST_SCOPED_NO_LOCK'];else process.env['9R_REQUEST_SCOPED_NO_LOCK']=value;
    try{return await fn()}finally{if(old===undefined)delete process.env['9R_REQUEST_SCOPED_NO_LOCK'];else process.env['9R_REQUEST_SCOPED_NO_LOCK']=old}};
  const scoped={shouldFallback:true,cooldownMs:5000,requestScoped:true},plain={shouldFallback:true,cooldownMs:5000};
  const agentrouter='[400]: {"error":{"code":"content-blocked","message":"content-blocked (request id: fixture)","type":"agent_router_api_error"}}';
  for(const value of [undefined,'1']){
    await withSwitch(value,async()=>{decision=scoped;noLock(await run(400,'{"error":{"code":"invalid_request","message":"bad input"}}'),'switch '+value+': on')});
  }
  for(const value of ['0','false','no','off','NO']){
    await withSwitch(value,async()=>{
      const r=await locks(400,'{"error":{"code":"invalid_request","message":"bad input"}}','switch '+value,scoped);
      assert.equal(r.out.cooldownMs,5000,value);assert.equal(r.out.requestScoped,undefined,value+': not a request-scoped verdict any more');
      decision=plain;noLock(await run(400,agentrouter),'switch '+value+': content-blocked still locks nothing');
    });
  }
  // a reset hint still sets the lock deadline of a key-scoped verdict
  decision={shouldFallback:true,cooldownMs:2000};
  const reset=await run(429,'token_cooldown',{resetsAtMs:Date.now()+5000});
  assert.equal(reset.writes.length,1);assert.ok(reset.out.cooldownMs>3000&&reset.out.cooldownMs<=5000,'the lock follows the reset hint');
  // the github plan limit still wins over the classifier's own cooldown
  decision={shouldFallback:true,cooldownMs:5000};
  const plan=await run(402,"you've reached your additional usage limit for your plan",{provider:'github'});
  assert.equal(plan.out.shouldFallback,true);assert.equal(plan.writes.length,1,'the calendar-month lock is kept');
  assert.ok(plan.out.cooldownMs>864e5,'locked until the first of next month');
  // no fallback from the classifier: returned as before, nothing written
  decision={shouldFallback:false,cooldownMs:0};
  assert.deepEqual((await run(413,'too large')).out,{shouldFallback:false,cooldownMs:0});
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_retry_after_header_and_body_set_the_lock_deadline(tmp_path):
    """zL (module 43659) with retry-after-honor applied: the installed function, patched in memory, called the
    way the executor calls it — the executor is the second argument. Its base class owns a parseError that
    answers every body with {status,message}, and zL returns inside that branch: r1 of the patch sat behind
    it and never ran for an openai-/anthropic-compatible provider. Both exits must read the same hint."""
    require_target_build()
    by = _patches()
    patch = by["retry-after-honor"]
    # a scratch tree that already carries the payload is read as it is; the live build gets it in memory
    source = _applied(_migrated("1803.js", 'async function g(a,b=null){let c="";')[0], patch)
    start = source.index("async function g(a,b=null){")
    assert source.count("function $9rRetryAt(a,c){") == 1
    parser = source[start:source.index("function i(a,b,c,d,e=null){", start)]      # g, h, the helper
    base = by["errbody-html-title"].replace          # the base executor's parseError as the installed build carries it
    assert base.startswith("parseError(a,b){return{status:a.status,message:")
    run_js(tmp_path, 'process.env["9R_ERRBODY_TIMEOUT_MS"]="200";\nconst d={O:{429:"Rate limit exceeded",503:"Service temporarily unavailable"}};\n'
           + "const base={" + base + "};\n" + parser + r"""
const zl=async(status,body,headers,executor=null)=>g(new Response(body,{status,headers}),executor);
const near=(value,ms,note,tol=1500)=>{assert.ok(Number.isFinite(value),note+': no deadline');assert.ok(Math.abs(value-Date.now()-ms)<=tol,note+': '+(value-Date.now())+'ms')};
const none=async(status,body,headers,note,executor=null)=>{const out=await zl(status,body,headers,executor);assert.equal(out.resetsAtMs,undefined,note);return out};
const withEnv=async(value,fn)=>{const old=process.env['9R_RETRY_AFTER_MAX_MS'];if(value===undefined)delete process.env['9R_RETRY_AFTER_MAX_MS'];else process.env['9R_RETRY_AFTER_MAX_MS']=value;try{return await fn()}finally{if(old===undefined)delete process.env['9R_RETRY_AFTER_MAX_MS'];else process.env['9R_RETRY_AFTER_MAX_MS']=old}};
const date=ms=>new Date(Date.now()+ms).toUTCString();
(async()=>{
  // the base class answers with the raw body: proof that this exit is the one taken
  assert.equal((await zl(429,'{"error":{"message":"slow"}}',{},base)).message,'{"error":{"message":"slow"}}');
  for(const [exit,executor,fallback] of [['generic',null,'Rate limit exceeded'],['parseError',base,'HTTP 429']]){
    const note=n=>exit+' exit, '+n;
    await withEnv(undefined,async()=>{
      // the report: token_cooldown with retry_after 53 s used to lock the key for 2 s
      let out=await zl(429,'{"error":{"code":"token_cooldown","retry_after":53}}',{},executor);
      near(out.resetsAtMs,53000,note('body retry_after (seconds)'));assert.match(out.message,/token_cooldown/,note('the message is unchanged'));
      assert.equal(out.statusCode,429);assert.deepEqual(Object.keys(out).sort(),['message','resetsAtMs','statusCode'],'no extra field');
      near((await zl(429,'{"error":{"code":"token_cooldown"},"retry_after":39}',{},executor)).resetsAtMs,39000,note('top-level retry_after'));
      near((await zl(429,'{"error":{"code":"token_cooldown"},"retry_after":39.5}',{},executor)).resetsAtMs,39500,note('fractional seconds'));
      near((await zl(429,'{"error":{"retry_after_ms":1700}}',{},executor)).resetsAtMs,1700,note('body retry_after_ms'),800);
      near((await zl(429,'{"retry_after_ms":2500}',{},executor)).resetsAtMs,2500,note('top-level retry_after_ms'),800);
      near((await zl(429,'{"error":{"code":"token_cooldown"},"retry_after":39}',{'retry-after':'7'},executor)).resetsAtMs,7000,note('the Retry-After header wins over the body'));
      near((await zl(429,'{"error":{"message":"slow"}}',{'retry-after':'53'},executor)).resetsAtMs,53000,note('header delta-seconds'));
      near((await zl(429,'{"error":{"message":"slow"}}',{'Retry-After':date(60000)},executor)).resetsAtMs,60000,note('header HTTP-date'),2500);
      near((await zl(429,`{"error":{"retry_after":"${date(45000)}"}}`,{},executor)).resetsAtMs,45000,note('body HTTP-date'),2500);
      near((await zl(429,'{"error":{"retry_after":3600}}',{},executor)).resetsAtMs,300000,note('default cap 300 s'));
      near((await zl(429,'{"error":{"retry_after_ms":99999999}}',{},executor)).resetsAtMs,300000,note('the cap holds for milliseconds'));
      const text=await zl(429,'rate limit exceeded, retry after 60s',{},executor);
      assert.equal(text.resetsAtMs,undefined,note('a hint inside free text is not read'));
    });
    await withEnv('10000',async()=>{near((await zl(429,'{"error":{"retry_after":53}}',{},executor)).resetsAtMs,10000,note('configured cap'))});
    for(const value of ['abc','-5',''])await withEnv(value,async()=>{near((await zl(429,'{"error":{"retry_after":53}}',{},executor)).resetsAtMs,53000,note('cap '+JSON.stringify(value)+' is the default'))});
    await withEnv('0',async()=>{await none(429,'{"error":{"retry_after":53}}',{'retry-after':'53'},note('0 disables'),executor)});
    await withEnv(undefined,async()=>{
      for(const [body,what] of [['{"error":{"retry_after":-5}}','negative'],['{"error":{"retry_after":0}}','zero'],['{"error":{"retry_after":"soon"}}','not a date'],
                                ['{"error":{"message":"rate limit"}}','no hint'],['not json','not json'],['','empty body']])
        await none(429,body,{},note(what),executor);
      await none(429,'{"error":{"retry_after":53}}',{'retry-after':'0'},note('header zero'),executor);
      await none(429,'{"error":{"retry_after":53}}',{'retry-after':'later'},note('header not a date'),executor);
      // only 429: other statuses are untouched even when they carry the field
      for(const status of [503,400,402])await none(status,'{"error":{"message":"slow","retry_after":53}}',{'retry-after':'53'},note('status '+status),executor);
      // a body that does not arrive in time still answers, without a deadline
      const slow=new Response(new ReadableStream({start(){}}),{status:429});
      const slowOut=await g(slow,executor);assert.equal(slowOut.resetsAtMs,undefined);assert.equal(slowOut.message,fallback);
    });
  }
  // what the parseError exit keeps of its own: a subclass deadline wins and is not capped; anything that is
  // not an object answer (a throw, null) falls through to the generic exit
  const own={parseError(a){return{status:a.status,message:'quota',...(429===a.status?{resetsAtMs:Date.now()+36e5}:{})}}};
  near((await zl(429,'{"error":{"retry_after":5}}',{'retry-after':'5'},own)).resetsAtMs,3600000,'subclass deadline',5000);
  assert.equal((await zl(503,'{"error":{"retry_after":53}}',{'retry-after':'53'},own)).resetsAtMs,undefined,'only 429 gets a computed deadline');
  near((await zl(429,'{"error":{"retry_after":53}}',{},own)).resetsAtMs,3600000,'subclass deadline, no header',5000);
  near((await zl(429,'{"error":{"retry_after":53}}',{},{parseError(){throw new Error('x')}})).resetsAtMs,53000,'a throwing parseError falls through');
  near((await zl(429,'{"error":{"retry_after":53}}',{},{parseError(){return null}})).resetsAtMs,53000,'a null answer falls through');
  assert.equal((await zl(400,'{"error":{"message":"bad"}}',{},base)).resetsAtMs,undefined,'a 400 through the base class: no field');
})().catch(e=>{console.error(e);process.exitCode=1});
"""
)


def test_earlier_revisions_are_rewritten_in_place(tmp_path):
    """The installed build carries r1 of both statements (2.2.28.6). Rewritten in memory — the build is read,
    never written — each statement is the current one exactly once, and a copy of those two files takes
    nothing more from apply. Without the entries apply would splice the new statement beside the old one."""
    require_target_build()
    patches = engine.load_patches(engine.PATCHES_FILE)
    by = {p.id: p for p in patches}
    wanted = {"first-content-next-model": "3904.js", "service-error-account-guard": "8271.js"}
    old = {pid: next(o for p, o, _ in engine._MIGRATIONS if p == pid) for pid in wanted}
    texts = {Path(name): (engine.build_dir() / "server" / "chunks" / name).read_text(encoding="utf-8") for name in wanted.values()}
    carried = {pid: texts[Path(name)].count(old[pid]) for pid, name in wanted.items()}
    engine._migrate_texts(texts, patches)
    for pid, name in wanted.items():
        assert texts[Path(name)].count(old[pid]) == 0, f"{pid}: the earlier revision survived"
        assert texts[Path(name)].count(by[pid].replace) == 1, pid
    if not any(carried.values()):
        pytest.skip("the installed build already carries the current statements")
    build = tmp_path / "build"
    chunks = build / "server" / "chunks"
    chunks.mkdir(parents=True)
    for name, text in texts.items():
        (chunks / name).write_text(text, encoding="utf-8")
    members = [by[pid] for pid in wanted]
    assert {s.patch.id: s.state for s in engine.scan(build, members)} == {pid: "applied" for pid in wanted}
    assert engine.apply(build, members) == []
    # the same two files without the entries: neither anchor is present any more, so apply-all refuses to write
    stale = tmp_path / "stale"
    (stale / "server" / "chunks").mkdir(parents=True)
    for name in wanted.values():
        (stale / "server" / "chunks" / name).write_text((engine.build_dir() / "server" / "chunks" / name).read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(engine, "_MIGRATIONS", [])
        with pytest.raises(engine.PatchError, match="dead anchor"):
            engine.apply(stale, members)
