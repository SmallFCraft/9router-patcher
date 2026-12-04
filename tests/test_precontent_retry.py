"""Exercise installed account/guard functions offline, never provider endpoints."""
import json
from pathlib import Path

from test_catalog_05123 import catalog, run_js


FIXTURE = Path(__file__).parent / "fixtures" / "retry_05123.json"


def test_bounded_precontent_retry(catalog, tmp_path):
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))["account"]
    for patch in catalog.values():
        if patch.group in {"precontent-retry", "stream-cancel"} and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, source + r'''
let calls,locks,waits,results,accounts,controller,abortOnWait,elapsed=0,abortDuring=false;
const now=Date.now;Date.now=()=>now()+elapsed;
const setTimeout=(fn,ms)=>{waits.push(ms);queueMicrotask(()=>{if(abortOnWait)controller.abort();fn()});return 1};
const clearTimeout=()=>{};
const i={mA:async()=>({provider:'fixture',model:'model'})};
const f={c1:async(provider,excluded)=>accounts.find(a=>!excluded.has(a.connectionId))||null,
  vk:async(id,status)=>{locks.push([id,status]);return {shouldFallback:true}},Pt:async()=>{}};
const w={checkAndRefreshToken:async(provider,account)=>account};
const h={mt:async()=>({})},g={},k={},l={},m={},o={d:()=>({})},t={t:()=>null};
const n={yj:(status,message)=>new Response(message,{status})};
const s={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}};
const v={info:()=>{},warn:()=>{}};
const body={stream:true,messages:[{role:'user',content:[{type:'text',text:'fixture'}]}],
  tools:[{name:'fixture_tool',input_schema:{type:'object'}}]};
const before=JSON.stringify(body);
const failure=(status=502,error='upstream empty stream (no content)')=>({success:false,status,error,
  response:new Response(JSON.stringify({error:{message:error}}),{status})});
const success=()=>({success:true,response:new Response('data: {"choices":[{"delta":{"content":"OK"}}]}\n\n',
  {headers:{'content-type':'text/event-stream'}})});
const j={wk:async options=>{
  calls.push(options.connectionId);assert.ok(calls.length<=8,'unbounded retry');
  assert.equal(JSON.stringify({...options.body,model:undefined}),before,'fresh input per attempt/account');
  assert.strictEqual(options.clientSignal,controller.signal);
  options.body.messages[0].content[0].text='mutated by translator';options.body.tools[0].name='alias';
  if(abortDuring)controller.abort();
  if(elapsed<0)elapsed=31000;
  return results.shift()||failure();
}};
async function run(sequence,count=1,abort=false){
  calls=[];locks=[];waits=[];results=sequence;controller=new AbortController();abortOnWait=abort;
  accounts=Array.from({length:count},(_,i)=>({connectionId:'account'+i,connectionName:'fixture'}));
  const response=await D(body,'fixture/model',null,{headers:new Headers(),signal:controller.signal});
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
''')


def test_stream_abort_unblocks_pending_reader(catalog, tmp_path):
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.group in {"precontent-retry", "stream-cancel"} and patch.find in source:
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
    assert.equal(first.timeout,undefined,'total deadline must wake pending reader');
    assert.match(new TextDecoder().decode(first.value),/\[Error\]/);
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
    run_js(tmp_path, r'''
async function run(error, $clientSignal){
  const pending=[],failures=[];
  const a={},a3=null,aJ='responses',aR=true,aA='probe',aW=null,a7={},ao=null,az='',T='fixture';
  const ax='model',aw='fixture',ay=Date.now(),ap={},c={};
  let completed=0;
  const a6={signal:$clientSignal,handleComplete:()=>{completed++},handleError:()=>{}};
  const a4={execute:async({signal})=>{signal.throwIfAborted();throw error}};
  const s={uw:(...args)=>pending.push(args),E5:async entry=>{failures.push(entry.status)},ox:async()=>{}};
  const v={Fo:()=>({}),$R:entry=>entry},q={gx:{BAD_GATEWAY:502}};
  const o={A1:(status,error)=>({status,error}),lR:error=>error.name};
  const d={errorLine:(tag,icon,line)=>failures.push(line)};
  const result=await(async()=>{
''' + source + r'''
  })();
  return {status:result.status,pending,failures,completed};
}
(async()=>{
  const disconnected=new Error();disconnected.name='ResponseAborted';
  const cancelled=await run(disconnected,AbortSignal.abort(disconnected));
  assert.equal(cancelled.status,499);
  assert.deepEqual(cancelled.pending,[['model','fixture','fixture',false]]);
  assert.deepEqual(cancelled.failures,[]);assert.equal(cancelled.completed,1);
  const genuine=await run(disconnected,new AbortController().signal);
  assert.equal(genuine.status,502);
  assert.equal(genuine.failures[0],'FAILED 502');
  assert.match(genuine.failures[1],/ERROR 502/);assert.equal(genuine.completed,0);
})().catch(error=>{console.error(error);process.exit(1)});
''')


def test_combo_stops_only_on_internal_client_cancellation(catalog, tmp_path):
    source = FIXTURE.with_name("combo_05123.js").read_text(encoding="utf-8")
    if patch := catalog.get("combo-stop-client-cancel"):
        assert source.count(patch.find) == 1
        source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, source + r'''
const B=new Map(),g={Xh:()=>({provider:'fixture'})};
const d={hk:status=>({shouldFallback:true,requestScoped:status===499})};
const log={info:()=>{},warn:()=>{}};
async function run(first){
  B.clear();
  const calls=[];
  const response=await G({body:{},models:['one/first','two/second'],comboStrategy:'round-robin',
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
