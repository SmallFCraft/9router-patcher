"""A JSON (non-stream) request whose upstream stream breaks before it completes.

Reported 2026-12-12 19:07:48: the side call Claude Code issues after a turn (2 MSG, stream:false)
went to Xingchi, the upstream held the socket for 89 s and reset it (ECONNRESET). The router
always asks the provider for SSE and assembles the JSON itself, so nothing had reached the client;
still the converter answered one generic 502 "Failed to convert streaming response to JSON", the
account loop had no retry for it (precontent-retry-once only knew errors that start with
"upstream ..." and arrive within 30 s), the classifier locked the key for 30 s and the combo moved
to another model.

The router logs of 5-12 December hold 20 such conversions on 5 connections: 11 x
response.incomplete (ar), 4 x "Upstream request failed" (xing), "Upstream service temporarily
unavailable" x2, "Upstream response stream was interrupted" x1, a capacity message, one reset.
After a failure on one xing key the other key of the same provider answered within 15-29 s (three
incidents with this error; in one both keys failed). On 2026-12-10 18:05 one request ended
incomplete on four accounts of ar in a row, 22-53 s each, every account locked 30 s.

Now the reader tags what broke and counts upstream activity, the catch returns a status, a code and
the reason, a JSON request retries once on the same account inside 9R_JSON_RETRY_BUDGET_MS, a
dropped connection locks the key for 5 s instead of 30, and response.incomplete goes back to the
combo before any key state is written. Every probe below runs the catalogue's own code on synthetic
streams and fixtures of the 9router build the catalogue targets; no provider is involved.
"""
import json
from pathlib import Path

import pytest

import engine
from engine import scan
from test_catalog_05123 import catalog, run_js  # noqa: F401  (fixture)
from test_engine import _target_mismatch, read

FIXTURES = Path(__file__).parent / "fixtures"
CONVERTER = FIXTURES / "responses_converter_05123.js"
ACCOUNT = FIXTURES / "retry_05123.json"
LOST = "upstream connection lost: terminated (ECONNRESET)"


@pytest.fixture(autouse=True)
def backup_root(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir()
    monkeypatch.setattr(engine, "BACKUP_ROOT", root)


def responses_read(catalog):
    return sorted((p for p in catalog.values() if p.group == "responses-read"), key=lambda p: p.order)


def converter_source(catalog) -> str:
    """The converter module (pristine 0.6.3 fixture) with the responses-read members it holds applied
    (responses-read-signal sits in the caller, outside this fixture)."""
    source = CONVERTER.read_text(encoding="utf-8")
    for p in in_fixture(catalog):
        source = source.replace(p.find, p.replace)
    return source


def in_fixture(catalog):
    source = CONVERTER.read_text(encoding="utf-8")
    members = [p for p in responses_read(catalog) if p.find in source]
    assert {p.id for p in members} == {"responses-read-input", "responses-read-reader",
                                       "responses-read-read", "responses-read-classify"}
    assert all(source.count(p.find) == 1 for p in members)
    return members


CONVERTER_HARNESS = r'''
// 84994: the build's own idle read of the converter (A) and its timeout error (k), 0.6.3
const deps={84994:{A:async reader=>reader.read(),k:class IdleTimeout extends Error{}},
  60210:{HR:x=>x},43659:{A1:(status,error)=>({success:false,status,error,
  response:new Response(JSON.stringify({error:{message:error}}),{status})})},41004:{gx:{BAD_GATEWAY:502}},
  14170:{h:{OPENAI_RESPONSES:'responses'}},35024:{xq:{}},86171:{Fo:()=>({}),qr:()=>{},$R:x=>x},47370:{ox:async()=>{}}};
const load=id=>deps[id]||{},out={};load.d=(obj,fields)=>{for(const [k,v] of Object.entries(fields))Object.defineProperty(obj,k,{get:v})};
factory({},out,load);
const errors=[],original=console.error;console.error=(...args)=>errors.push(args);
const watchdog=setTimeout(()=>{throw Error('converter still waiting')},1500);
const event=(name,data)=>new TextEncoder().encode(`event: ${name}\r\ndata: ${JSON.stringify(data)}\r\n\r\n`);
const completed=()=>event('response.completed',{response:{output:[{type:'message',content:[{type:'output_text',text:'OK'}]}],
  usage:{output_tokens:3}}});
async function run(start,client=new AbortController()){
  const body=new ReadableStream({start,cancel:()=>new Promise(()=>{})});
  return out.I({providerResponse:new Response(body,{headers:{'content-type':'text/event-stream'}}),
    sourceFormat:'responses',targetFormat:'responses',requestStartTime:Date.now(),trackDone:()=>{},
    appendLog:()=>{},clientSignal:client.signal});
}
const wire=()=>{const args=errors.at(-1);return args&&args.slice(1).find(arg=>typeof arg==='string'&&arg.includes('wire '))};
// frames must reach the reader before the stream breaks: an errored stream drops what is still queued
function feed(chunks,end){return c=>{let k=0;step();function step(){if(k<chunks.length){c.enqueue(chunks[k++]);setTimeout(step,4)}else try{end&&end(c)}catch{}}}}
const created=()=>event('response.created',{response:{id:'resp_1'}});
'''


def test_converter_names_what_broke_the_read(catalog, tmp_path):
    run_js(tmp_path, 'const factory=' + converter_source(catalog) + ';' + CONVERTER_HARNESS + r'''
(async()=>{
  process.env['9R_ATTEMPT_DEADLINE_MS']='100';
  const reset=Object.assign(new TypeError('terminated'),{cause:Object.assign(new Error('read ECONNRESET'),{code:'ECONNRESET'})});
  const dropped=await run(feed([created(),event('response.output_text.delta',{delta:'he'})],c=>c.error(reset)));
  assert.equal(dropped.success,false);assert.equal(dropped.status,502);
  assert.equal(dropped.code,'9R_UPSTREAM_DISCONNECTED');
  assert.equal(dropped.error,'upstream connection lost: terminated (ECONNRESET)');
  assert.equal((await dropped.response.json()).error.message,dropped.error);
  assert.match(wire(),/frames=2 bytes=\d+ content=1 first_content=\d+ms idle=\d+ms/);

  const silent=await run(feed([created()],c=>c.error(reset)));
  assert.equal(silent.code,'9R_UPSTREAM_DISCONNECTED');
  assert.match(wire(),/frames=1 bytes=\d+ content=0 first_content=none idle=\d+ms/);

  const eof=await run(feed([event('response.output_item.added',{item:{type:'reasoning'}}),
    event('response.reasoning_summary_text.delta',{delta:'hmm'})],c=>c.close()));
  assert.equal(eof.status,502);assert.equal(eof.code,'9R_UPSTREAM_DISCONNECTED');
  assert.equal(eof.error,'upstream connection lost: Responses SSE ended before completion');
  assert.match(wire(),/frames=2 bytes=\d+ content=2/);

  const failed=await run(c=>c.enqueue(event('response.failed',{response:{error:{message:'Upstream request failed',code:''}}})));
  assert.equal(failed.status,502);assert.equal(failed.code,undefined);
  assert.equal(failed.error,'upstream stream failed: Upstream request failed');

  const unavailable=await run(c=>c.enqueue(event('response.failed',{response:{error:{message:'busy',code:'server_error',status:503}}})));
  assert.equal(unavailable.status,503);assert.equal(unavailable.code,'server_error');
  assert.equal(unavailable.error,'upstream stream failed: busy');

  const refused=await run(c=>c.enqueue(event('error',{error:'quota exceeded for key',code:'insufficient_quota',status:429})));
  assert.equal(refused.status,429);assert.equal(refused.code,'insufficient_quota');
  assert.equal(refused.error,'upstream stream failed: quota exceeded for key');

  const noMessage=await run(c=>c.enqueue(event('response.failed',{response:{error:null}})));
  assert.equal(noMessage.status,502);assert.equal(noMessage.error,'upstream stream failed: response.failed');

  const multi=await run(c=>c.enqueue(event('error',{error:{message:'Upstream\n service\tfailed  '+ 'x'.repeat(300)}})));
  assert.equal(multi.error,'upstream stream failed: Upstream service failed '+'x'.repeat(176));

  const incomplete=await run(c=>c.enqueue(event('response.incomplete',{response:{status:'incomplete',
    incomplete_details:{reason:'max_output_tokens'},output:[]}})));
  assert.equal(incomplete.success,false);assert.equal(incomplete.status,502);
  assert.equal(incomplete.code,'9R_UPSTREAM_INCOMPLETE');
  assert.equal(incomplete.error,'upstream incomplete: response.incomplete (max_output_tokens)');

  const plain=await run(c=>c.enqueue(event('response.incomplete',{response:{status:'incomplete',output:[]}})));
  assert.equal(plain.code,'9R_UPSTREAM_INCOMPLETE');
  assert.equal(plain.error,'upstream incomplete: response.incomplete');
  assert.equal(wire(),undefined,'a classified event does not print wire stats');

  const item={type:'message',content:[{type:'output_text',text:'OK'}]};
  const ok=await run(feed([completed()],c=>c.close()));
  assert.ok(ok.success);assert.equal(ok.code,undefined);const json=await ok.response.json();
  assert.deepEqual(json.output,[item]);assert.equal(json.usage.output_tokens,3);

  const deadline=await run(()=>{});
  assert.equal(deadline.status,504);assert.equal(deadline.code,undefined);
  assert.equal(deadline.error,'Responses SSE read deadline exceeded');
  const client=new AbortController();const pending=run(()=>{},client);client.abort();
  assert.equal((await pending).status,499);
  const aborted=await run(c=>c.error(Object.assign(Error('lost'),{name:'ResponseAborted'})));
  assert.equal(aborted.status,502);assert.equal(aborted.error,'upstream connection lost: lost');
  console.error=original;
})().catch(e=>{process.exitCode=1;original(e)}).finally(()=>clearTimeout(watchdog));
''')


def account_source(catalog) -> str:
    source = json.loads(ACCOUNT.read_text(encoding="utf-8"))["account"]
    for patch in catalog.values():
        if (patch.group in {"precontent-retry", "stream-cancel"} or patch.id == "responses-incomplete-no-rotate") \
                and patch.find in source:
            assert source.count(patch.find) == 1, patch.id
            source = source.replace(patch.find, patch.replace)
    return source


ACCOUNT_HARNESS = r'''
let calls,bodies,locks,waits,results,accounts,controller,abortOnWait,elapsed=0,jump=0;
const now=Date.now;Date.now=()=>now()+elapsed;
const setTimeout=(fn,ms)=>{waits.push(ms);queueMicrotask(()=>{if(abortOnWait)controller.abort();fn()});return 1};
const clearTimeout=()=>{};
const j={mA:async()=>({provider:'fixture',model:'model'}),d_:async()=>null};
const f={c1:async(provider,excluded)=>accounts.find(a=>!excluded.has(a.connectionId))||null,
  vk:async(id,status,error)=>{locks.push([id,status,error]);return {shouldFallback:true}},Pt:async()=>{}};
const y={checkAndRefreshToken:async(provider,account)=>account,vN:async()=>{}};
const h={mt:async()=>({})},g={XJ:async()=>null,vO:async()=>{}},m={RG:async()=>null},n={T0:null},p={h_:()=>null},q={d:()=>new Headers()},u={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}},v={t:()=>null},z={eG:async()=>null},x={info:()=>{},warn:()=>{}};
const l={ag:'http://fixture'};
const o={yj:(status,message)=>new Response(message,{status}),wO:(status,message)=>new Response(message,{status})};
const w={info:()=>{},warn:()=>{}};
const failure=(status=502,error="upstream connection lost: terminated (ECONNRESET)",code="9R_UPSTREAM_DISCONNECTED")=>
  ({success:false,status,error,code,response:new Response(JSON.stringify({error:{message:error}}),{status})});
const success=()=>({success:true,response:new Response('{}',{status:200,headers:{'content-type':'application/json'}})});
const k={wk:async options=>{
  calls.push(options.connectionId);bodies.push(JSON.stringify(options.body));
  assert.ok(calls.length<=8,'unbounded retry');
  elapsed+=jump;
  return results.shift()||failure();
}};
async function run(request,sequence,{count=1,abort=false,first=0}={}){
  calls=[];bodies=[];locks=[];waits=[];results=sequence;controller=new AbortController();abortOnWait=abort;
  elapsed=0;jump=first;
  accounts=Array.from({length:count},(_,k)=>({connectionId:'account'+k,connectionName:'fixture'}));
  return I(request,'fixture/model',{clientRawRequest:null,request:{headers:new Headers(),signal:controller.signal},apiKey:'key',path:null});
}
const prompt={role:'user',content:[{type:'text',text:'fixture'}]};
const LOST='upstream connection lost: terminated (ECONNRESET)';
const json={stream:false,messages:[prompt],tools:[{name:'fixture_tool',input_schema:{type:'object'}}]};
const stream={...json,stream:true};
'''


def test_json_request_retries_once_on_the_same_account(catalog, tmp_path):
    """Nothing reaches the client of a JSON request before the whole response is read, so a
    broken read is retried on the same account (never a rotation) inside its own budget."""
    run_js(tmp_path, account_source(catalog) + ACCOUNT_HARNESS + r'''
(async()=>{
  const before=JSON.stringify(json);
  let response=await run(json,[failure(),success()],{first:89000});   // the 19:07:48 incident
  assert.equal(response.status,200);
  assert.deepEqual(calls,['account0','account0']);assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[]);
  assert.equal(JSON.stringify(json),before,'caller body must not change');

  response=await run(json,[failure(),failure(),success()]);
  assert.equal(response.status,502,'one retry only');
  assert.deepEqual(calls,['account0','account0']);assert.deepEqual(waits,[1000]);
  assert.deepEqual(locks,[['account0',502,LOST]]);                   // then the normal fallback

  response=await run(json,[failure(502,'upstream connection lost: Responses SSE ended before completion'),success()]);
  assert.equal(response.status,200);assert.deepEqual(calls,['account0','account0']);

  response=await run(json,[failure(502,'upstream stream failed: Upstream request failed',undefined),success()],{first:40000});
  assert.equal(response.status,200,'an upstream failure event is transient too');
  assert.deepEqual(calls,['account0','account0']);assert.deepEqual(locks,[]);

  response=await run(json,[failure(503,'upstream stream failed: Upstream service temporarily unavailable',undefined),success()]);
  assert.equal(response.status,200);assert.deepEqual(calls,['account0','account0']);

  response=await run(json,[failure(502,'upstream empty stream (no content)',undefined),success()],{first:60000});
  assert.equal(response.status,200);assert.deepEqual(calls,['account0','account0']);

  for(const [sequence,first] of [[[failure(),success()],121000],[[failure(400,'Bad request',undefined),success()],5000],
    [[failure(429,'upstream stream failed: Rate limit exceeded',undefined),success()],5000],
    [[failure(502,'upstream stream failed: insufficient_quota',undefined),success()],5000],
    [[failure(502,'upstream stream failed: authentication_error',undefined),success()],5000],
    [[failure(504,'Responses SSE read deadline exceeded',undefined),success()],5000],
    [[failure(502,'Failed to convert streaming response to JSON',undefined),success()],5000]]){
    response=await run(json,sequence,{first});
    assert.notEqual(response.status,200);assert.deepEqual(calls,['account0'],JSON.stringify(sequence[0]));
    assert.deepEqual(waits,[]);assert.equal(locks.length,1);
  }

  assert.equal((await run(json,[failure(),success()],{abort:true,first:5000})).status,499);
  assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[]);

  process.env['9R_JSON_RETRY_BUDGET_MS']='60000';
  response=await run(json,[failure(),success()],{first:61000});
  assert.deepEqual(calls,['account0'],'the budget is configurable');
  response=await run(json,[failure(),success()],{first:59000});
  assert.deepEqual(calls,['account0','account0']);
  process.env['9R_JSON_RETRY_BUDGET_MS']='0';
  response=await run(json,[failure(),success()],{first:5000});
  assert.deepEqual(calls,['account0'],'<=0 turns the JSON retry off');
  process.env['9R_JSON_RETRY_BUDGET_MS']='not a number';
  response=await run(json,[failure(),success()],{first:119000});
  assert.deepEqual(calls,['account0','account0'],'an unusable value falls back to 120s');
  delete process.env['9R_JSON_RETRY_BUDGET_MS'];

  // a streaming request keeps its 30s limit and its own error vocabulary
  response=await run(stream,[failure(),success()],{first:5000});
  assert.equal(response.status,502,'connection lost is not a stream-path reason');
  assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);
  response=await run(stream,[failure(502,'upstream empty stream (no content)',undefined),success()],{first:31000});
  assert.equal(response.status,502);assert.deepEqual(calls,['account0']);
  response=await run(stream,[failure(502,'upstream empty stream (no content)',undefined),success()],{first:20000});
  assert.equal(response.status,200);assert.deepEqual(calls,['account0','account0']);
})().catch(error=>{console.error(error);process.exit(1)});
''')


def test_json_request_drops_unverifiable_reasoning_before_the_retry(catalog, tmp_path):
    """A rejected encrypted reasoning item is cleaned before the retry, on JSON requests too."""
    run_js(tmp_path, account_source(catalog) + ACCOUNT_HARNESS + r'''
(async()=>{
  const encrypted='gAAA'+'A'.repeat(256);
  const request={stream:false,input:[
    {type:'message',role:'user',content:[{type:'input_text',text:'continue'}]},
    {type:'reasoning',id:'rs_1',summary:[],encrypted_content:encrypted},
    {type:'function_call',id:'fc_1',call_id:'call_1',name:'list_files',arguments:'{}'},
    {type:'function_call_output',call_id:'call_1',output:'a.txt'}]};
  const rejected=()=>failure(502,'upstream stream failed: Invalid request','invalid_encrypted_content');
  let response=await run(request,[rejected(),success()],{first:40000});
  assert.equal(response.status,200);
  assert.deepEqual(calls,['account0','account0']);assert.deepEqual(locks,[]);
  const sent=JSON.parse(bodies[1]).input;
  assert.deepEqual(sent,[request.input[0],{type:'function_call',call_id:'call_1',name:'list_files',arguments:'{}'},
    {type:'function_call_output',call_id:'call_1',output:'a.txt'}]);

  response=await run({stream:false,input:[request.input[0]]},[rejected(),success()],{first:5000});
  assert.equal(response.status,502,'an identical rejected body is not replayed');
  assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);
})().catch(error=>{console.error(error);process.exit(1)});
''')


def test_incomplete_response_skips_key_state_and_account_rotation(catalog, tmp_path):
    run_js(tmp_path, account_source(catalog) + ACCOUNT_HARNESS + r'''
(async()=>{
  const incomplete=()=>failure(502,'upstream incomplete: response.incomplete (max_output_tokens)','9R_UPSTREAM_INCOMPLETE');
  let response=await run(json,[incomplete(),success()],{count:4,first:22000});
  assert.equal(response.status,502,'the failure itself goes back to the combo');
  assert.equal((await response.json()).error.message,'upstream incomplete: response.incomplete (max_output_tokens)');
  assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);assert.deepEqual(locks,[]);

  const denied='[403]: '+JSON.stringify({error:{code:'client_not_allowed',type:'permission_error'}});
  const spawnBlocked='[403]: '+JSON.stringify({error:{code:'subagent_disabled',message:'公益分组暂不支持多子代理并发派生（Multi-Agent Spawn）',type:'permission_error'}});
  for(const request of [json,stream]){
    for(const event of [failure(403,denied,null),failure(403,'denied','client_not_allowed'),incomplete(),
                        failure(403,spawnBlocked,null),failure(403,'denied','subagent_disabled')]){
      response=await run(request,[event,success()],{count:2});
      assert.equal(response.status,event.status);
      assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);assert.deepEqual(locks,[]);
    }
  }
  for(const other of ['[403]: {bad JSON','[403]: {"error":{"message":"client_not_allowed"}}']){
    response=await run(stream,[failure(403,other,null),success()],{count:2});
    assert.equal(response.status,200);assert.equal(locks.length,1);
  }

  // any other 502 still rotates: the early return keys on the code alone
  const upstream=()=>failure(502,'upstream stream failed: Upstream request failed',undefined);
  response=await run(json,[upstream(),upstream(),success()],{count:2});
  assert.equal(response.status,200);assert.deepEqual(calls,['account0','account0','account1']);
  assert.deepEqual(locks,[['account0',502,'upstream stream failed: Upstream request failed']]);
})().catch(error=>{console.error(error);process.exit(1)});
''')


def test_dropped_connection_locks_the_key_for_five_seconds(catalog, tmp_path):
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
    for patch_id in ("service-error-fast-recover", "4xx-rotate-instead-of-abort", "disconnect-fast-recover"):
        patch = catalog[patch_id]
        assert source.count(patch.find) == 1, patch_id
        source = source.replace(patch.find, patch.replace)
    assert catalog["disconnect-fast-recover"].find.startswith("let h=b?(")
    run_js(tmp_path, source + r'''
const d={t2:[{text:'rate limit',backoff:true},{status:429,backoff:true},{status:404,cooldownMs:120000}],EQ:{maxLevel:15},wf:30000};
const e=()=>2000;
for(const message of ['upstream connection lost: terminated (ECONNRESET)',
  'upstream connection lost: Responses SSE ended before completion','Upstream connection lost: reset']){
  assert.equal(f(502,message).shouldFallback,true);
  assert.equal(f(502,message).cooldownMs,5000,message);
}
assert.equal(f(503,'upstream connection lost: fetch failed (EPIPE)').cooldownMs,5000);
assert.equal(f(504,'upstream connection lost: other side closed').cooldownMs,5000);
for(const [status,message,cooldown] of [
  [502,'Failed to convert streaming response to JSON',30000],
  [502,'upstream stream failed: Upstream request failed',30000],
  [502,'upstream incomplete: response.incomplete',30000],
  [504,'Responses SSE read deadline exceeded',30000],
  [400,'upstream connection lost: terminated',5000],
  [502,'upstream stream failed: Rate limit exceeded',2000]]){
  assert.equal(f(status,message).cooldownMs,cooldown,`${status} ${message}`);
}
assert.equal(f(400,'upstream connection lost: terminated').requestScoped,true,'4xx keeps its own branch');
''')


def test_installed_build_is_left_in_one_state_per_patch(catalog):
    """The real build carries whatever release was applied last: each of these patches must be
    either fully applied or fully absent there, never half and half. Scanned over the whole
    build — the classifier that disconnect-fast-recover patches is inlined into every caller."""
    if _target_mismatch():
        pytest.skip("installed build does not match target_version")
    build = engine.build_dir()
    wanted = responses_read(catalog) + [catalog[pid] for pid in
                                        ("precontent-retry-once", "first-content-next-model",
                                         "disconnect-fast-recover", "responses-incomplete-no-rotate")]
    states = {s.patch.id: s.state for s in scan(build, wanted)}
    assert set(states.values()) <= {"applied", "clean"}, states
    # stock, both converters answer with the generic message; with the catch patched, only the
    # chat converter's is left
    chunk = read(build / "server/chunks/8895.js")
    patched = catalog["responses-read-classify"].replace in chunk
    assert chunk.count('"Failed to convert streaming response to JSON"') == (1 if patched else 2)
