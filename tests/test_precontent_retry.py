"""Exercise installed account/guard functions offline, never provider endpoints."""
import json
from pathlib import Path

import engine
from test_catalog_05123 import catalog, run_js


FIXTURE = Path(__file__).parent / "fixtures" / "retry_05123.json"


def test_bounded_precontent_retry(catalog, tmp_path):
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))["account"]
    for patch in catalog.values():
        if patch.group in {"precontent-retry", "stream-cancel"} and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, source + r"""
let calls,locks,waits,results,accounts,controller,abortOnWait,elapsed=0,abortDuring=false;
const now=Date.now;Date.now=()=>now()+elapsed;
const setTimeout=(fn,ms)=>{waits.push(ms);queueMicrotask(()=>{if(abortOnWait)controller.abort();fn()});return 1};
const clearTimeout=()=>{};
const j={mA:async()=>({provider:'fixture',model:'model'}),d_:async()=>null};
const f={c1:async(provider,excluded)=>accounts.find(a=>!excluded.has(a.connectionId))||null,
  vk:async(id,status)=>{locks.push([id,status]);return {shouldFallback:true}},Pt:async()=>{}};
const y={checkAndRefreshToken:async(provider,account)=>account,vN:async()=>{}};
const h={mt:async()=>({})},k={wk:async options=>{
  calls.push(options.connectionId);assert.ok(calls.length<=8,'unbounded retry');
  assert.equal(JSON.stringify({...options.body,model:undefined}),before,'fresh input per attempt/account');
  assert.strictEqual(options.clientSignal,controller.signal);
  options.body.messages[0].content[0].text='mutated by translator';options.body.tools[0].name='alias';
  if(abortDuring)controller.abort();
  if(elapsed<0)elapsed=31000;
  return results.shift()||failure();
}},l={ag:'http://fixture'},m={RG:async()=>null},n={T0:null};
const o={yj:(status,message)=>new Response(message,{status}),wO:(status,message)=>new Response(message,{status})};
const p={h_:()=>null},q={d:()=>new Headers()},u={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}},v={t:()=>null};
const w={info:()=>{},warn:()=>{}},g={XJ:async()=>null,vO:async()=>{}},z={eG:async()=>null},x={info:()=>{},warn:()=>{}};
const body={stream:true,messages:[{role:'user',content:[{type:'text',text:'fixture'}]}],
  tools:[{name:'fixture_tool',input_schema:{type:'object'}}]};
const before=JSON.stringify(body);
const failure=(status=502,error='upstream empty stream (no content)')=>({success:false,status,error,
  response:new Response(JSON.stringify({error:{message:error}}),{status})});
const success=()=>({success:true,response:new Response('data: {"choices":[{"delta":{"content":"OK"}}]}\n\n',
  {headers:{'content-type':'text/event-stream'}})});
async function run(sequence,count=1,abort=false){
  calls=[];locks=[];waits=[];results=sequence;controller=new AbortController();abortOnWait=abort;
  accounts=Array.from({length:count},(_,i)=>({connectionId:'account'+i,connectionName:'fixture'}));
  const response=await I(body,'fixture/model',{clientRawRequest:null,request:{headers:new Headers(),signal:controller.signal},apiKey:'key',path:null});
  assert.equal(JSON.stringify(body),before,'caller history/tools must not change');
  return response;
}
(async()=>{
  assert.equal((await run([failure(),success()])).status,200);
  assert.deepEqual(calls,['account0','account0']);assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[]);
  assert.equal((await run([failure(),failure(),success()],2)).status,200);
  assert.deepEqual(calls,['account0','account0','account1']);assert.equal(locks.length,1);
  assert.equal((await run([],2)).status,502);
  assert.deepEqual(calls,['account0','account0','account1','account1']);assert.equal(locks.length,2);
  for(const status of [400,401,402,403,429]){
    assert.equal((await run([failure(status)])).status,status);
    assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);
  }
  assert.equal((await run([failure(502,'unrelated upstream failure')])).status,502);
  assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);
  for(const error of ['upstream stream failed: Upstream request failed','upstream non-SSE: 502']){
    assert.equal((await run([failure(502,error),success()])).status,200);
    assert.equal(calls.length,2);
  }
  const partial='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'+
    'data: {"error":{"message":"late failure"}}\n\n';
  const committed=await run([{success:true,response:new Response(partial)}]);
  assert.equal(await committed.text(),partial);assert.equal(calls.length,1);assert.deepEqual(waits,[]);
  assert.equal((await run([failure(),success()],1,true)).status,499);
  assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);
  abortDuring=true;
  assert.equal((await run([failure(),success()])).status,499);
  assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);abortDuring=false;
  elapsed=-1;
  assert.equal((await run([failure(),success()])).status,502);
  assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);elapsed=0;
  for(const error of ['upstream stream failed: insufficient_quota','upstream stream failed: authentication_error',
    'upstream stream failed: Rate limit exceeded']){
    await run([failure(502,error),success()]);assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);
  }
})().catch(error=>{console.error(error);process.exit(1)});
""")


def test_unverifiable_reasoning_is_dropped_on_retry(catalog, tmp_path):
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))["account"]
    for patch in catalog.values():
        if patch.group in {"precontent-retry", "stream-cancel"} and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    peek = catalog["empty-stream-fallback"].replace.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, "const peek=" + peek + ";" + source + r'''
let calls,bodies,locks,results,controller,firstDuration=0,elapsed=0;
const now=Date.now;Date.now=()=>now()+elapsed;
const setTimeout=(fn,ms)=>{queueMicrotask(fn);return 1},clearTimeout=()=>{};
const j={mA:async()=>({provider:'fixture',model:'model'}),d_:async()=>null};
const f={c1:async(provider,excluded)=>['account0','account1'].filter(id=>!excluded.has(id))
    .map(connectionId=>({connectionId,connectionName:'fixture'}))[0]||null,
  vk:async(id,status)=>{locks.push(status);return {shouldFallback:true}},Pt:async()=>{}};
const y={checkAndRefreshToken:async(provider,account)=>account,vN:async()=>{}};
const h={mt:async()=>({})},g={XJ:async()=>null,vO:async()=>{}},m={RG:async()=>null},n={T0:null},p={h_:()=>null},q={d:()=>new Headers()},u={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}},v={t:()=>null},z={eG:async()=>null},x={info:()=>{},warn:()=>{}};
const l={ag:'http://fixture'};
const o={yj:(status,message)=>new Response(message,{status}),wO:(status,message)=>new Response(message,{status})};
const w={info:()=>{},warn:()=>{}};
const encrypted='gAAA'+'A'.repeat(256);
const plainReasoning={type:'reasoning',id:'rs_plain',summary:[{type:'summary_text',text:'visible context'}]};
const otherCall={type:'function_call',id:'fc_other',call_id:'call_other',name:'list_files',arguments:'{}'};
const agentMessage={type:'agent_message',id:'amsg_1',author:'/root',recipient:'/root/review',
  content:[{type:'input_text',text:'Message Type: NEW_TASK'},{type:'encrypted_content',encrypted_content:encrypted}]};
const agentEncryptedOnly={type:'agent_message',id:'amsg_2',author:'/root',recipient:'/root/review',
  content:[{type:'encrypted_content',encrypted_content:'not-ciphertext'}]};
const agentPlain={type:'agent_message',id:'amsg_3',author:'/root',recipient:'/root/review',
  content:[{type:'input_text',text:'visible'}]};
const body={stream:true,input:[
  {type:'message',role:'user',content:[{type:'input_text',text:'list the files'}]},
  {type:'reasoning',id:'rs_1',summary:[],encrypted_content:encrypted},
  {type:'function_call',id:'fc_1',call_id:'call_1',name:'list_files',arguments:'{"path":"."}'},
  {type:'function_call',id:'fc_2',call_id:'call_2',name:'read_file',arguments:'{"path":"a.txt"}'},
  {type:'function_call_output',call_id:'call_1',output:'a.txt'},
  {type:'function_call_output',call_id:'call_2',output:'contents'},
  {type:'message',role:'user',content:[{type:'input_text',text:'thanks, continue'}]},
  {type:'reasoning',id:'rs_2',summary:[],encrypted_content:encrypted},
  plainReasoning,otherCall,{type:'function_call_output',call_id:'call_other',output:'b.txt'},
  agentMessage,agentEncryptedOnly,agentPlain]};
const before=JSON.stringify(body);
const message=`upstream stream failed: The encrypted content '${encrypted}' could not be verified.`;
const failure=(error=message,status=502,code)=>({success:false,status,code,error,response:new Response(JSON.stringify({error:{code,message:error}}),{status})});
const success=()=>({success:true,response:new Response('data: {"type":"response.output_text.delta","delta":"OK"}\n\n',
  {headers:{'content-type':'text/event-stream'}})});
const k={wk:async options=>{
  calls.push(options.connectionId);bodies.push(JSON.stringify({...options.body,model:undefined}));
  assert.ok(calls.length<=2,'encrypted-content failure must not rotate accounts');
  if(calls.length===1)elapsed+=firstDuration;
  return results.shift()||failure();
}};
function run(request,sequence,duration=0){
  calls=[];bodies=[];locks=[];results=sequence;controller=new AbortController();
  firstDuration=duration;elapsed=0;
  return I(request,'fixture/model',{clientRawRequest:null,request:{headers:new Headers(),signal:controller.signal},apiKey:'key',path:null});
}
(async()=>{
  const response=await run(body,[failure(),success()]);
  assert.equal(response.status,200,'cleaned retry must complete the request');
  assert.deepEqual(calls,['account0','account0']);
  assert.equal(bodies[0],before);
  const sent=JSON.parse(bodies[1]).input;
  const [prompt,,{id:firstID,...firstCall},{id:secondID,...secondCall},firstOutput,secondOutput,nextPrompt,,,,otherOutput,agent1,agent2,agent3]=body.input;
  assert.deepEqual(sent,[prompt,firstCall,secondCall,firstOutput,secondOutput,nextPrompt,plainReasoning,otherCall,otherOutput,agent1,agent2,agent3],
    'retry must preserve complete agent_message task envelopes, including encrypted-only content');
  const diagnostics=[];
  x.info=(...args)=>diagnostics.push(args);
  for(const stream of [true,false]){
    diagnostics.length=0;
    const taskOnly={stream,input:[agent1,agent2]};
    const rejected=await run(taskOnly,[failure('Upstream encrypted content error (details redacted)',400),success()]);
    assert.equal(rejected.status,400,'return rejection to combo instead of sending a header-only task');
    assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);
    assert.deepEqual(JSON.parse(bodies[0]),taskOnly);
    assert.ok(diagnostics.some(([tag])=>tag==='SUBAGENT'));
    assert.doesNotMatch(JSON.stringify(diagnostics),/gAAAA|not-ciphertext|NEW_TASK|amsg_|\/root/);
  }
  assert.equal(JSON.stringify(body),before,'caller history must not change');

  const plain={stream:true,input:[body.input[0]]};
  const unfixable=await run(plain,[failure(),success()]);
  assert.equal(unfixable.status,502,'do not retry an identical rejected body');
  assert.match(await unfixable.text(),/could not be verified/);
  assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);

  const late=await run(body,[failure(),success()],31000);
  assert.equal(late.status,502,'keep the existing time limit for retry');
  assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);

  const stuck=await run(body,[failure(),failure('bad request',400,'invalid_encrypted_content')]);
  assert.equal(stuck.status,400,'surface the final rejection');
  assert.deepEqual(calls,['account0','account0']);assert.deepEqual(locks,[]);

  const codeOnly=await run(body,[failure('upstream stream failed: Invalid request',502,'invalid_encrypted_content'),success()]);
  assert.equal(codeOnly.status,200,'the provider error code survives a generic message');
  assert.equal(JSON.parse(bodies[1]).input.filter(item=>item.type==='reasoning').length,1,'only plain reasoning may remain');
  assert.deepEqual(calls,['account0','account0']);

  const plainStuck=await run(plain,[failure('upstream stream failed: Invalid request',502,'invalid_encrypted_content'),success()]);
  assert.equal(plainStuck.status,502,'an unfixable rejected body is not replayed under the same account');
  assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);

  const unrelated=await run(body,[failure("upstream stream failed: Unknown parameter: 'invalid_encrypted_content'"),success()]);
  assert.equal(unrelated.status,200,'a parameter word alone must not trigger a cleaned retry');
  assert.equal(bodies[1],bodies[0]);assert.deepEqual(locks,[]);

  for(const error of [
    'Upstream encrypted content error (details redacted)',
    "upstream stream failed: The encrypted_content 'abc' could not be parsed.",
    '[400]: {"error":{"code":"invalid_encrypted_content","message":"Upstream encrypted content error (details redacted)","type":"invalid_request_error"}}'
  ]){
    const redacted=await run(body,[failure(error,400),success()]);
    assert.equal(redacted.status,200,'redacted/malformed encrypted content retries clean: '+error);
    assert.notEqual(bodies[1],bodies[0]);assert.deepEqual(calls,['account0','account0']);assert.deepEqual(locks,[]);
  }

  const truncated='upstream stream failed: The encrypted content \''+'A'.repeat(240)+' could not be verified.';
  const lateWindow=await run(body,[failure(truncated),success()]);
  assert.equal(lateWindow.status,200,'the phrase must match even when the message is cut at 200 chars');
  assert.notEqual(bodies[1],bodies[0]);
  process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';
  for(const error of [
    {code:'invalid_encrypted_content',message:'Invalid request'},
    {message:"The encrypted content '"+encrypted+"' could not be verified."}
  ]){
    const parsed=await peek(new Response('data: '+JSON.stringify({type:'response.failed',response:{error}})+'\n\n').body,{});
    const recovered=await run(body,[parsed,success()]);
    assert.equal(recovered.status,200);assert.deepEqual(JSON.parse(bodies[1]).input,sent);
    assert.deepEqual(calls,['account0','account0']);assert.deepEqual(locks,[]);
    const rejected=await peek(new Response('data: '+JSON.stringify({error})+'\n\n').body,{});
    assert.equal((await run(plain,[rejected,success()])).status,502);
    assert.deepEqual(calls,['account0']);assert.deepEqual(locks,[]);
  }

})().catch(error=>{console.error(error);process.exit(1)});
''')


def test_stream_abort_unblocks_pending_reader(catalog, tmp_path):
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if (patch.group in {"precontent-retry", "stream-cancel"} or patch.id == "attempt-total-deadline") and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, "const d={xM:360000},e={s:()=>{},T:false};\n" + source + r'''
const enc=new TextEncoder(),log={line:()=>{},errorLine:()=>{}};
process.env['9R_ATTEMPT_DEADLINE_MS']='20';
const timeout=ms=>new Promise(resolve=>setTimeout(()=>resolve({timeout:true}),ms));
(async()=>{
  for(const hangCancel of [false,true]){
    const controller=f({log}),errors=[];
    const upstream=new ReadableStream({cancel(){return hangCancel?new Promise(()=>{}):undefined}});
    const stream=g(new Response(upstream),new TransformStream(),controller,
      message=>enc.encode('[Error] '+message));
    const reader=stream.getReader();
    const first=await Promise.race([reader.read(),timeout(500)]);
    assert.equal(first.timeout,undefined,'stall timeout must wake pending reader');
    assert.match(new TextDecoder().decode(first.value),/\[Error\] stream stall timeout/);
    assert.equal((await reader.read()).done,true);assert.equal(controller.signal.aborted,true);
  }
  process.env['9R_ATTEMPT_DEADLINE_MS']='-1';
  const incoming=new AbortController(),controller=f({log,clientSignal:incoming.signal});
  const stream=g(new Response(new ReadableStream()),new TransformStream(),controller,
    message=>enc.encode('[Error] '+message));
  const reader=stream.getReader(),pending=reader.read();incoming.abort();
  const first=await Promise.race([pending,timeout(500)]);
  assert.equal(first.timeout,undefined,'client abort must wake pending reader');
  assert.equal((await reader.read()).done,true);assert.equal(controller.isConnected(),false);
})().catch(error=>{console.error(error);process.exit(1)});
''')


def test_client_disconnect_is_not_an_upstream_failure(catalog, tmp_path):
    source = json.loads(FIXTURE.read_bytes())["execute"]
    if patch := catalog.get("chatcore-client-cancel-status"):
        assert source.count(patch.find) == 1
        source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, r"""
async function run(error, $clientSignal){
  const finished=[],failures=[];
  const a={},a5=null,aT=true,aC='probe',bb={},aq=null,aB='',U='fixture',Y='fixture-conn',aG='',a4=null,aQ='responses',aL='responses',a6=null,a7=null,a3={logTargetRequest:()=>{}},aR=true,aW=true;
  const aE='model',aD='fixture',aF=Date.now(),aw={},aH='tag',ax=new Map(),aY=true,au=null,az=null,aA='',aB2='';
  const bf=null;
  const S={errorLine:(tag,icon,line)=>failures.push(line)};
  const C={g4:()=>new Map()};
  let completed=0;
  const bk={signal:$clientSignal,handleComplete:()=>{completed++},handleError:()=>{}};
  const bg={execute:async({signal})=>{signal.throwIfAborted();throw error}};
  const bh={finish:failed=>finished.push(failed)};
  const t={E5:async entry=>{failures.push(entry.status)},ox:async()=>{}};
  const w={Fo:()=>({}),$R:entry=>entry},r={gx:{BAD_GATEWAY:502}};
  const p={A1:(status,error)=>({status,error}),lR:error=>error.name};
  const result=await(async()=>{
""" + source + r"""
  })();
  return {status:result.status,finished,failures,completed};
}
(async()=>{
  const disconnected=new Error();disconnected.name='ResponseAborted';
  const cancelled=await run(disconnected,AbortSignal.abort(disconnected));
  assert.equal(cancelled.status,499);
  assert.deepEqual(cancelled.finished,[]);
  assert.deepEqual(cancelled.failures,[]);assert.equal(cancelled.completed,1);
  const genuine=await run(disconnected,new AbortController().signal);
  assert.equal(genuine.status,502);assert.deepEqual(genuine.finished,[true]);
  assert.equal(genuine.failures[0],'FAILED 502');
  assert.match(genuine.failures[1],/ERROR 502/);assert.equal(genuine.completed,0);
})().catch(error=>{console.error(error);process.exit(1)});
""")


def test_combo_stops_only_on_internal_client_cancellation(catalog, tmp_path):
    source = FIXTURE.with_name("combo_05123.js").read_text(encoding="utf-8")
    if patch := catalog.get("combo-stop-client-cancel"):
        assert source.count(patch.find) == 1
        source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, source + r'''
const C=new Map(),h={Xh:()=>({provider:'fixture'})};
const d={hk:status=>({shouldFallback:true,requestScoped:status===499})};
const log={info:()=>{},warn:()=>{}};
async function run(first){
  C.clear();
  const calls=[];
  const response=await H({body:{},models:['one/first','two/second'],comboStrategy:'round-robin',
    autoSwitch:false,log,handleSingleModel:async(_,model)=>{
      calls.push(model);return calls.length===1?first:new Response('ok');
    }});
  return {response,calls};
}
(async()=>{
  const cancellation=new Response(null,{status:499});
  const cancelled=await run(cancellation);
  assert.strictEqual(cancelled.response,cancellation);
  assert.deepEqual(cancelled.calls,['one/first']);
  for(const status of [499,502]){
    const failed=await run(new Response(JSON.stringify({error:{message:'upstream error'}}),{status}));
    assert.equal(await failed.response.text(),'ok');
    assert.deepEqual(failed.calls,['one/first','two/second']);
  }
})().catch(error=>{console.error(error);process.exit(1)});
''')


def test_guard_logs_client_cancel_without_masking_upstream_error(catalog, tmp_path):
    source = json.loads(FIXTURE.read_bytes())["guard"]
    for patch in catalog.values():
        if patch.group == "stream-cancel" and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, "const d={xM:360000},e={s:()=>{},T:false};\n" + source + r'''
const disconnected=new Error();disconnected.name='ResponseAborted';
function run(cancelled){
  const lines=[],errors=[],failures=[],client=new AbortController();
  const controller=f({clientSignal:client.signal,
    log:{line:(tag,icon,line)=>lines.push(line),errorLine:(tag,icon,line)=>errors.push(line)},
    onError:error=>failures.push(error)});
  if(cancelled)client.abort(disconnected);
  controller.handleError(disconnected);
  return {lines,errors,failures};
}
const cancelled=run(true);
assert.equal(cancelled.lines.length,1);assert.match(cancelled.lines[0],/ABORTED/);
assert.deepEqual(cancelled.errors,[]);assert.deepEqual(cancelled.failures,[]);
const genuine=run(false);
assert.equal(genuine.errors.length,1);assert.match(genuine.errors[0],/ERROR:/);
assert.deepEqual(genuine.failures,[disconnected]);
''')


def test_guard_rejections_return_at_once_without_retry_or_cooldown(catalog, tmp_path):
    """A Model Guard rejection is a verdict on the model, not a hiccup of the account. The wrapper
    hands it straight back — no second attempt on the same account, no vk (cooldown lock and
    rotation) — both for the early 502 that model-guard-stop builds and for a cut inside the
    commit window, where $pk marks the failure itself (r6)."""
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))["account"]
    for patch in catalog.values():
        # first-content-next-model carries the early return for the watchdog's own 504
        if patch.group in {"precontent-retry", "stream-cancel", "first-content-next-model"} and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    peek = catalog["empty-stream-fallback"].replace.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    # commit_bytes=None keeps the real 16 KB window, so the cut below really lands before commit
    run_js(tmp_path, "const peek=" + peek + ";" + source + r'''
let calls,locks,waits,results,controller,accounts;
const realSetTimeout=globalThis.setTimeout,realClearTimeout=globalThis.clearTimeout;
// only the wrapper's own 1 s retry wait is shortened; the peek's timers stay real
const setTimeout=(fn,ms)=>{if(ms===1000){waits.push(ms);queueMicrotask(fn);return 1}return realSetTimeout(fn,ms)};
const j={mA:async()=>({provider:'fixture',model:'model'}),d_:async()=>null};
const f={c1:async(provider,excluded)=>accounts.find(a=>!excluded.has(a.connectionId))||null,
  vk:async(id,status)=>{locks.push([id,status]);return {shouldFallback:true}},Pt:async()=>{}};
const y={checkAndRefreshToken:async(provider,account)=>account,vN:async()=>{}};
const h={mt:async()=>({})},k={wk:async options=>{calls.push(options.connectionId);return results.shift()}};
const l={ag:'http://fixture'},m={RG:async()=>null},n={T0:null};
const o={yj:(status,message)=>new Response(message,{status}),wO:(status,message)=>new Response(message,{status})};
const p={h_:()=>null},q={d:()=>new Headers()},u={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}},v={t:()=>null};
const w={info:()=>{},warn:()=>{}},g={XJ:async()=>null,vO:async()=>{}},z={eG:async()=>null},x={info:()=>{},warn:()=>{}};
const body={stream:true,messages:[{role:'user',content:[{type:'text',text:'fixture'}]}]};
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='400';
// what model-guard-stop returns when the guard wrapper hands back a 502 carrying $9guard
const guardEarly=code=>({success:false,status:502,$9rRequestFailure:true,
  response:Object.assign(Response.json({error:{code,message:code}},{status:502}),{$9guard:'model'})});
// what $pk returns when the guard cuts the stream inside the commit window with an in-band error
const guardLate=async code=>peek(new ReadableStream({start(c){
  c.enqueue(new TextEncoder().encode('data: {"choices":[{"delta":{"content":"hello"}}]}\n\nevent: error\ndata: '
    +JSON.stringify({type:'error',error:{code,message:'upstream served another model'}})+'\n\n'));c.close()}}),
  {'content-type':'text/event-stream'},{});
const emptyStream=()=>({success:false,status:502,error:'upstream empty stream (no content)',
  response:new Response(JSON.stringify({error:{message:'upstream empty stream (no content)'}}),{status:502})});
const success=()=>({success:true,response:new Response('data: {"choices":[{"delta":{"content":"OK"}}]}\n\n',
  {headers:{'content-type':'text/event-stream'}})});
function run(sequence){
  calls=[];locks=[];waits=[];results=sequence;controller=new AbortController();
  accounts=[{connectionId:'account0',connectionName:'fixture'}];
  return I(body,'fixture/model',{clientRawRequest:null,request:{headers:new Headers(),signal:controller.signal},apiKey:'key',path:null});
}
(async()=>{
  for(const code of ['MODEL_MISMATCH','MODEL_UNVERIFIED']){
    const early=await run([guardEarly(code),success()]);
    assert.equal(early.status,502);assert.equal(early.$9guard,'model');
    assert.equal((await early.json()).error.code,code);
    assert.deepEqual(calls,['account0'],'no second attempt on the same account');
    assert.deepEqual(waits,[]);assert.deepEqual(locks,[],'no cooldown lock, no rotation');
  }
  for(const code of ['MODEL_MISMATCH','MODEL_UNVERIFIED']){
    const cut=await guardLate(code);
    assert.equal(cut.success,false);assert.equal(cut.$9rRequestFailure,true);
    assert.equal(cut.error,'model guard: upstream served another model');
    const late=await run([cut,success()]);
    assert.equal(late.status,502);assert.equal((await late.json()).error.code,code);
    assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);assert.deepEqual(locks,[]);
  }
  // control: an ordinary empty stream still gets its one same-account retry, then the lock
  const recovered=await run([emptyStream(),success()]);
  assert.equal(recovered.status,200);assert.deepEqual(calls,['account0','account0']);
  assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[]);
  const exhausted=await run([emptyStream(),emptyStream()]);
  assert.equal(exhausted.status,502);assert.deepEqual(calls,['account0','account0']);
  assert.deepEqual(waits,[1000]);assert.equal(locks.length,1);
  // the guard's first-content timeout, in the shape model-guard-stop hands it back: 504 before vk
  const guardTimeout={success:false,status:504,code:'9R_FIRST_CONTENT_TIMEOUT',error:'upstream first content timeout after 3000ms',
    response:Response.json({error:{code:'9R_FIRST_CONTENT_TIMEOUT',message:'[504]: upstream first content timeout after 3000ms'}},{status:504})};
  const timedOut=await run([guardTimeout,success()]);
  assert.equal(timedOut.status,504);assert.equal((await timedOut.json()).error.code,'9R_FIRST_CONTENT_TIMEOUT');
  assert.deepEqual(calls,['account0']);assert.deepEqual(waits,[]);assert.deepEqual(locks,[],'no account lock for a model that stayed silent');
  // the same timeout as a plain Response — what the handler returned before model-guard-stop r2 — reaches vk
  const plain=await run([guardTimeout.response,success()]);
  assert.equal(locks.length,1,'a bare 504 Response is treated like an upstream 504: the account is consulted for a lock');
})().catch(error=>{console.error(error);process.exit(1)});
''', commit_bytes=None)


def test_widened_reject_classifier_migrates_to_current_payload():
    """r3 (2026-12-30) of precontent-retry-once also matches 12ZX's redacted
    "Upstream encrypted content error (details redacted)" raw JSON body. The installed build
    carries r2's regex; _MIGRATIONS rewrites it in place without duplicating the payload."""
    by = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    p = by["precontent-retry-once"]
    assert engine._PRE_REJECT_NEW in p.replace and engine._PRE_REJECT_OLD not in p.replace
    assert engine._PRE_REJECT_OLD not in engine._PRE_REJECT_NEW
    old = p.replace.replace(engine._PRE_REJECT_NEW, engine._PRE_REJECT_OLD)
    assert old != p.replace and p.replace not in old
    texts = {"x.js": "HEAD" + old + "TAIL"}
    assert engine._migrate_texts(texts, engine.load_patches(engine.PATCHES_FILE)) == 1
    assert texts["x.js"] == "HEAD" + p.replace + "TAIL"
    assert engine._migrate_texts(texts, engine.load_patches(engine.PATCHES_FILE)) == 0, "idempotent"
