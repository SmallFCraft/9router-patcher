"""First-content deadline and semantic timing; synthetic streams only."""
import json
from pathlib import Path

from test_catalog_05123 import catalog, run_js


FIXTURES = Path(__file__).parent / "fixtures"


def peek_source(catalog):
    return catalog["empty-stream-fallback"].replace.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]


def test_first_content_timeout_cancels_silent_or_heartbeat_stream(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\r\n\r\n';
const watchdog=setTimeout(()=>{throw Error('first-content gate still waiting')},1200);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='40';
(async()=>{
  for(const heartbeat of [false,true]){
    let cancelled=false,tick;
    const upstream=new ReadableStream({start(c){if(heartbeat)tick=setInterval(()=>c.enqueue(enc.encode(': keepalive\n\n'+frame({choices:[{delta:{content:''}}]}))),3)},cancel(){cancelled=true;clearInterval(tick);return new Promise(()=>{})}});
    const abort=new AbortController(),errors=[];
    const result=await peek(upstream,{}, {controller:{signal:abort.signal,abort:()=>abort.abort(),handleError:e=>errors.push(e)}});
    assert.equal(result.success,false);assert.equal(result.status,504);
    assert.equal(result.code,'9R_FIRST_CONTENT_TIMEOUT');
    assert.equal(cancelled,true);assert.equal(abort.signal.aborted,true);
    assert.equal(errors.length,1);assert.match(result.error,/first content timeout/i);
    assert.equal((await result.response.json()).error.code,'9R_FIRST_CONTENT_TIMEOUT');
  }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_first_content_logs_thinking_then_text_without_changing_bytes(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n';
const watchdog=setTimeout(()=>{throw Error('semantic log probe still waiting')},1200);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='30';
(async()=>{
  const thinking=frame({type:'content_block_delta',delta:{type:'thinking_delta',thinking:'PRIVATE_THOUGHT'}});
  const answer=frame({type:'content_block_delta',delta:{type:'text_delta',text:'PRIVATE_ANSWER'}});
  const tool=frame({type:'content_block_start',content_block:{type:'tool_use',name:'PRIVATE_TOOL',input:{}}});
  const tail=answer+tool+frame({type:'message_stop'});
  let controller,cancelled=false;
  const stream=new ReadableStream({start(c){controller=c;for(const byte of enc.encode(thinking))c.enqueue(Uint8Array.of(byte))},cancel(){cancelled=true}});
  const logs=[],abort=new AbortController();
  const result=await peek(stream,{'x-fixture':'kept'},{controller:{signal:abort.signal,abort:()=>abort.abort()},started:Date.now()-10,provider:'fixture',model:'fixture',log:{line:(...args)=>logs.push(args.join(' '))}});
  assert.equal(result.success,true);assert.equal(result.response.headers.get('x-fixture'),'kept');
  assert.equal(logs.filter(x=>/FIRST_THINKING \d+ms/.test(x)).length,1);
  setTimeout(()=>{controller.enqueue(enc.encode(tail));controller.close()},65);
  assert.equal(await result.response.text(),thinking+tail);
  assert.equal(abort.signal.aborted,false);assert.equal(cancelled,false);
  for(const type of ['THINKING','TEXT','TOOL'])assert.equal(logs.filter(x=>x.includes('FIRST_'+type+' ')).length,1);
  assert.doesNotMatch(logs.join('\n'),/PRIVATE_/);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_first_content_timeout_uses_existing_combo_order(catalog, tmp_path):
    guard = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    combo = (FIXTURES / "combo_05123.js").read_text(encoding="utf-8")
    for patch in catalog.values():
        if patch.find in combo and patch.replace not in combo:
            combo = combo.replace(patch.find, patch.replace)
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\nconst makeGuard=(()=>{const d={xM:1000},e={s:()=>{},T:false};" + guard + ";return {f,g}})();\n" + combo + r'''
const o={Cf:100},j={JA:new Set()},l={},k={},C=new Map(),f={},w={};
const d={hk:status=>({shouldFallback:status===504,cooldownMs:0})},h={Xh:model=>({provider:model.split('/')[0]})};
const frame=x=>'data: '+JSON.stringify(x)+'\n\n',good=frame({choices:[{delta:{content:'OK'}}]})+'data: [DONE]\n\n';
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='20';
process.env['9R_ATTEMPT_DEADLINE_MS']='-1';
const watchdog=setTimeout(()=>{throw Error('combo never rotated')},1200);
async function run(allSilent){
  const calls=[],cancelled=[];
  const response=await H({body:{},models:['one/A','two/B','three/C'],comboStrategy:'fallback',autoSwitch:false,
    log:{info:()=>{},warn:()=>{}},handleSingleModel:async(_,model)=>{
      calls.push(model);assert.ok(calls.length<=3,'must visit each candidate only once');
      const response=allSilent||calls.length===1?new Response(new ReadableStream({cancel(){cancelled.push(model);return new Promise(()=>{})}})):new Response(good);
      const controller=makeGuard.f({log:{line:()=>{},errorLine:()=>{}}});
      return (await peek(makeGuard.g(response,new TransformStream(),controller,message=>new TextEncoder().encode('[Error] '+message)),{'content-type':'text/event-stream'},{controller})).response;
    }});
  return {response,calls,cancelled};
}
(async()=>{
  const next=await run(false);assert.deepEqual(next.calls,['one/A','two/B']);assert.deepEqual(next.cancelled,['one/A']);assert.equal(await next.response.text(),good);
  const exhausted=await run(true);assert.equal(exhausted.response.status,504);assert.deepEqual(exhausted.calls,['one/A','two/B','three/C']);assert.deepEqual(exhausted.cancelled,exhausted.calls);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_first_content_config_defaults_and_disable(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const nativeTimeout=globalThis.setTimeout,delays=[];
const setTimeout=(fn,ms)=>{delays.push(ms);return nativeTimeout(fn,ms===30000?5:ms)};
const watchdog=nativeTimeout(()=>{throw Error('configuration probe still waiting')},1000);
(async()=>{
  for(const value of [undefined,'','invalid','Infinity','2147483648']){
    if(value===undefined)delete process.env['9R_FIRST_CONTENT_TIMEOUT_MS'];else process.env['9R_FIRST_CONTENT_TIMEOUT_MS']=value;
    const result=await peek(new ReadableStream(),{});
    assert.equal(result.status,504);assert.equal(delays.at(-1),30000);
  }
  for(const value of ['0','-1']){
    process.env['9R_FIRST_CONTENT_TIMEOUT_MS']=value;
    const before=delays.length;
    const stream=new ReadableStream({start(c){nativeTimeout(()=>{c.enqueue(new TextEncoder().encode('data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'));c.close()},15)}});
    const result=await peek(stream,{});assert.equal(result.success,true);assert.equal(delays.length,before);assert.match(await result.response.text(),/OK/);
  }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_client_abort_is_not_a_first_content_timeout(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const watchdog=setTimeout(()=>{throw Error('client abort did not wake gate')},1000);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='5000';
(async()=>{
  const client=new AbortController(),controller=new AbortController(),errors=[];
  const pending=peek(new ReadableStream({cancel(){throw new Error('transport cancel')}}),{}, {controller:{signal:client.signal,abort:()=>controller.abort(),handleError:e=>errors.push(e)}});
  client.abort();
  const result=await pending.catch(e=>e);
  assert.equal(result.status,undefined,'client abort must not be reported as 504');
  assert.equal(result.name,'AbortError');assert.deepEqual(errors,[]);assert.equal(controller.signal.aborted,false);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_timeout_aborts_upstream_not_client(catalog, tmp_path):
    guard = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\nconst makeGuard=(()=>{const d={xM:1000},e={s:()=>{},T:false};" + guard + ";return {f,g}})();\n" + r'''
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='25';process.env['9R_ATTEMPT_DEADLINE_MS']='-1';
const watchdog=setTimeout(()=>{throw Error('signal probe still waiting')},1200);
(async()=>{
  const client=new AbortController(),errors=[],controller=makeGuard.f({clientSignal:client.signal,log:{line(){},errorLine(){}},onError:e=>errors.push(e)});
  let cancelled;
  const cancellation=new Promise(resolve=>{cancelled=resolve});
  const upstream=new ReadableStream({cancel(){cancelled();return new Promise(()=>{})}});
  const result=await peek(makeGuard.g(new Response(upstream),new TransformStream(),controller,m=>new TextEncoder().encode('[Error] '+m)),{},{controller});
  await cancellation;
  assert.equal(result.status,504);assert.equal(result.code,'9R_FIRST_CONTENT_TIMEOUT');
  assert.equal(controller.signal.aborted,true,'timeout must abort the upstream request signal');
  assert.equal(client.signal.aborted,false,'timeout must not abort the client signal');
  assert.equal(errors.length,1);
  const disconnected=new AbortController(),guard=makeGuard.f({clientSignal:disconnected.signal,log:{line(){},errorLine(){}},onError:e=>{throw e}});
  const pending=peek(makeGuard.g(new Response(new ReadableStream()),new TransformStream(),guard,m=>new TextEncoder().encode('[Error] '+m)),{},{controller:guard});
  disconnected.abort();const aborted=await pending.catch(e=>e);
  assert.equal(aborted.name,'AbortError');assert.equal(aborted.status,undefined);
  assert.equal(disconnected.signal.aborted,true);assert.equal(guard.signal.aborted,true);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_timeout_bypasses_same_model_account_rotation(catalog, tmp_path):
    account = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["account"]
    for patch in catalog.values():
        if patch.find in account and patch.replace not in account:
            account = account.replace(patch.find, patch.replace)
    run_js(tmp_path, account + r"""
const calls=[],locks=[],controller=new AbortController();
const j={mA:async()=>({provider:'fixture',model:'model'}),d_:async()=>null};
const f={c1:async(_,excluded)=>['A','B','C'].filter(id=>!excluded.has(id)).map(connectionId=>({connectionId}))[0],vk:async id=>{locks.push(id);return{shouldFallback:true}},Pt:async()=>{}};
const y={checkAndRefreshToken:async(_,account)=>account,vN:async()=>{}};
const h={mt:async()=>({})},g={XJ:async()=>null,vO:async()=>{}},m={RG:async()=>null},n={T0:null},p={h_:()=>null},q={d:()=>new Headers()},u={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}},v={t:()=>null},z={eG:async()=>null},x={info:()=>{},warn:()=>{}};
const l={ag:'http://fixture'};
const o={yj:(status,message)=>new Response(message,{status}),wO:(status,message)=>new Response(message,{status})};
const w={info:()=>{},warn:()=>{}};
const k={wk:async options=>{calls.push(options.connectionId);return{success:false,status:504,code:'9R_FIRST_CONTENT_TIMEOUT',error:'upstream first content timeout after 30000ms',response:new Response('{}',{status:504})}}};
(async()=>{
  const result=await I({stream:true,messages:[]},'fixture/model',{clientRawRequest:null,request:{headers:new Headers(),signal:controller.signal},apiKey:'key',path:null});
  assert.equal(result.status,504);assert.deepEqual(calls,['A']);assert.deepEqual(locks,[]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_progress_watchdog_lets_stream_finish_after_output_starts(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const first=frame({choices:[{delta:{content:'partial'}}]});
const tail=frame({choices:[{delta:{content:'more'}}]});
const nativeTimeout=globalThis.setTimeout,delays=[];
const setTimeout=(fn,ms)=>{delays.push(ms);return nativeTimeout(fn,ms===30000?10:ms===240000?150:ms)};
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';delete process.env['9R_STREAM_PROGRESS_TIMEOUT_MS'];
(async()=>{
 let cancelled=false,timer;
 const slow=new ReadableStream({start(c){c.enqueue(enc.encode(first));timer=nativeTimeout(()=>{c.enqueue(enc.encode(tail));c.close()},60)},cancel(){cancelled=true;clearTimeout(timer)}});
 const result=await peek(slow,{},{controller:{abort(){}}});
 assert.equal(await result.response.text(),first+tail,'the default must allow a pause longer than the old watchdog');
 assert.equal(cancelled,false);assert.ok(delays.includes(240000));
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_progress_watchdog_drains_terminal_streams(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const first=frame({choices:[{delta:{content:'partial'}}]});
const nativeTimeout=globalThis.setTimeout;
const setTimeout=(fn,ms)=>nativeTimeout(fn,ms===5000?180:ms);
const watchdog=nativeTimeout(()=>{throw Error('terminal drain hung')},2500);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='35';
(async()=>{
 for(const [finish,tail] of [
  [frame({choices:[{delta:{},finish_reason:'tool_calls'}]}),frame({choices:[],usage:{completion_tokens:7}})+'data: [DONE]\n\n'],
  [frame({type:'message_delta',delta:{stop_reason:'end_turn'}}),frame({type:'message_stop'})],
  [frame({type:'response.completed'}),': late close\n\n'],
  ['data: [DONE]\n\n',null]
 ]){
  let cancelled=0,source;
  const upstream=new ReadableStream({start(c){source=c;c.enqueue(enc.encode(first));c.enqueue(enc.encode(finish))},cancel(){cancelled++;return new Promise(()=>{})}});
  const errors=[],logs=[],decoder=new TextDecoder();
  const result=await peek(upstream,{}, {controller:{handleError:e=>errors.push(e)},log:{line:(...args)=>logs.push(args.join(' '))}});
  const reader=result.response.body.getReader();
  assert.equal(decoder.decode((await reader.read()).value),first);
  assert.equal(decoder.decode((await reader.read()).value),finish);
  if(tail!==null)nativeTimeout(()=>{source.enqueue(enc.encode(tail));source.close()},80);
  let text='';for(;;){const part=await reader.read();if(part.done)break;text+=decoder.decode(part.value)}
  assert.equal(text,tail??'');assert.equal(cancelled,tail===null?1:0);assert.deepEqual(errors,[]);
  assert.equal(logs.filter(x=>/FIRST_FINISH \d+ms/.test(x)).length,1);
 }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_peek_preserves_encrypted_error_classification_before_truncation(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder();
(async()=>{
 for(const error of [
  {code:'invalid_encrypted_content',message:'Invalid request'},
  {message:"The encrypted content '"+'A'.repeat(300)+"' could not be verified."},
  {message:'Encrypted content could not be decrypted or parsed.'}
 ]){
  const result=await peek(new Response('data: '+JSON.stringify({type:'response.failed',response:{error}})+'\n\n').body,{});
  assert.equal(result.success,false);assert.equal(result.code,'invalid_encrypted_content');
  assert.ok(result.error.length<260,'display message stays bounded');
 }
 const result=await peek(new Response('data: '+JSON.stringify({error:{message:"Unknown parameter: 'invalid_encrypted_content'"}})+'\n\n').body,{});
 assert.notEqual(result.code,'invalid_encrypted_content');
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_internal_stall_before_first_content_returns_failure(catalog, tmp_path):
    guard = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";const makeGuard=(()=>{const d={xM:1000},e={s:()=>{},T:false};" + guard + ";return {f,g}})();" + r'''
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_ATTEMPT_DEADLINE_MS']='20';
const watchdog=setTimeout(()=>{throw Error('internal abort hung')},1000);
(async()=>{
 const client=new AbortController(),errors=[];
 const controller=makeGuard.f({clientSignal:client.signal,log:{line(){},errorLine(){}},onError:e=>errors.push(e)});
 const upstream=new ReadableStream();
 const result=await peek(makeGuard.g(new Response(upstream),new TransformStream(),controller,m=>new TextEncoder().encode('[Error] '+m)),{},{controller});
 assert.equal(result.success,false);assert.equal(result.status,502);assert.match(result.error,/upstream/);
 assert.equal(client.signal.aborted,false);assert.equal(errors.length,1);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_progress_watchdog_stops_silence_heartbeats_and_empty_tool_deltas(catalog, tmp_path):

    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const first=frame({choices:[{delta:{content:'PRIVATE_PARTIAL'}}]});
const watchdog=setTimeout(()=>{throw Error('progress watchdog did not fire')},2000);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='50';
(async()=>{
  for(const noise of ['',': keepalive\n\n',frame({choices:[{delta:{content:'',tool_calls:[{index:0,function:{arguments:''}}]}}]})]){
    let cancelled=false,tick;
    const upstream=new ReadableStream({start(c){c.enqueue(enc.encode(first));if(noise)tick=setInterval(()=>c.enqueue(enc.encode(noise)),4)},cancel(){cancelled=true;clearInterval(tick);return new Promise(()=>{})}});
    const client=new AbortController(),abort=new AbortController(),errors=[];
    const result=await peek(upstream,{}, {controller:{signal:AbortSignal.any([client.signal,abort.signal]),abort:()=>abort.abort(),handleError:e=>errors.push(e)}});
    const reader=result.response.body.getReader();assert.equal(new TextDecoder().decode((await reader.read()).value),first);
    await assert.rejects(async()=>{for(;;){if((await reader.read()).done)throw Error('unexpected clean EOF')}},e=>e.code==='9R_STREAM_PROGRESS_TIMEOUT'&&/no content progress for 50ms/.test(e.message));
    assert.equal(abort.signal.aborted,true);assert.equal(client.signal.aborted,false);assert.equal(cancelled,true);
    assert.equal(errors.length,1);assert.equal(errors[0].code,'9R_STREAM_PROGRESS_TIMEOUT');
    assert.doesNotMatch(errors[0].message,/PRIVATE_/);
  }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_progress_watchdog_resets_on_each_semantic_event_and_keeps_bytes(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\r\n\r\n';
const frames=[
 {type:'content_block_delta',delta:{type:'text_delta',text:'Hi'}},
 {type:'content_block_delta',delta:{type:'thinking_delta',thinking:'reasoning'}},
 {type:'content_block_delta',delta:{type:'input_json_delta',partial_json:'{}'}},
 {choices:[{delta:{tool_calls:[{index:0,function:{arguments:'{}'}}]}}]},
 {type:'response.function_call_arguments.delta',delta:'{}'},
 {type:'content_block_delta',delta:{type:'signature_delta',signature:'signature'}},
 {candidates:[{content:{parts:[{text:'thought',thought:true}]}}]},
 {type:'message_stop'}
].map(frame);
const watchdog=setTimeout(()=>{throw Error('semantic progress did not finish')},3000);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='140';
(async()=>{
 let source,tick,index=0,cancelled=false;
 const upstream=new ReadableStream({start(c){source=c;c.enqueue(enc.encode(frames[index++]));tick=setInterval(()=>{if(index===frames.length){clearInterval(tick);c.close();return}const bytes=enc.encode(frames[index++]);for(const byte of bytes)c.enqueue(Uint8Array.of(byte))},40)},cancel(){cancelled=true;clearInterval(tick)}});
 const result=await peek(upstream,{'x-fixture':'kept'});
 assert.equal(result.response.headers.get('x-fixture'),'kept');
 assert.equal(await result.response.text(),frames.join(''));assert.equal(cancelled,false);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_progress_watchdog_terminal_cancellation_backpressure_and_late_errors(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const first=frame({choices:[{delta:{content:'partial'}}]});
const watchdog=setTimeout(()=>{throw Error('watchdog cleanup did not finish')},3000);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='80';
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
(async()=>{
 for(const end of ['data: [DONE]\n\n',frame({type:'message_stop'}),frame({type:'response.completed'}),frame({type:'response.incomplete'}),frame({type:'response.failed',response:{error:{message:'late failure'}}}),frame({error:{message:'late error'}})]){
  let cancelled=0,source;
  const upstream=new ReadableStream({start(c){source=c;c.enqueue(enc.encode(first));c.enqueue(enc.encode(end));setTimeout(()=>{c.enqueue(enc.encode(': tail\n\n'));c.close()},120)},cancel(){cancelled++}});
  const abort=new AbortController(),errors=[];
  const result=await peek(upstream,{}, {controller:{signal:abort.signal,abort:()=>abort.abort(),handleError:e=>errors.push(e)}});
  assert.equal(await result.response.text(),first+end+': tail\n\n');await delay(100);
  assert.equal(cancelled,0);assert.equal(abort.signal.aborted,false);assert.deepEqual(errors,[]);
 }
 let cancelled=0;
 const result=await peek(new ReadableStream({start(c){c.enqueue(enc.encode(first))},cancel(){cancelled++}}),{});
 await delay(120);const reader=result.response.body.getReader();
 assert.equal(new TextDecoder().decode((await reader.read()).value),first,'slow client must not lose queued data');
 await reader.cancel('client stopped');assert.equal(cancelled,1);
 await delay(100);
 const abort=new AbortController(),errors=[];
 const pending=await peek(new ReadableStream({start(c){c.enqueue(enc.encode(first))}}),{}, {controller:{signal:abort.signal,clientSignal:abort.signal,handleError:e=>errors.push(e)}});
 const r=pending.response.body.getReader();await r.read();const next=r.read();abort.abort();
 await assert.rejects(next,{name:'AbortError'});await delay(100);assert.deepEqual(errors,[]);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_progress_watchdog_defaults_invalid_and_disabled(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const nativeTimeout=globalThis.setTimeout,delays=[];
const setTimeout=(fn,ms)=>{delays.push(ms);return nativeTimeout(fn,ms===240000?10:ms)};
const watchdog=nativeTimeout(()=>{throw Error('progress configuration did not finish')},1500);
const first='data: {"choices":[{"delta":{"content":"OK"}}]}\n\n';
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';
(async()=>{
 for(const value of [undefined,'','invalid','Infinity','2147483648']){
  if(value===undefined)delete process.env['9R_STREAM_PROGRESS_TIMEOUT_MS'];else process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']=value;
  const result=await peek(new ReadableStream({start(c){c.enqueue(new TextEncoder().encode(first))}}),{});
  await assert.rejects(result.response.text(),e=>e.code==='9R_STREAM_PROGRESS_TIMEOUT');assert.equal(delays.at(-1),240000);
 }
 for(const value of ['0','-1']){
  process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']=value;const before=delays.length;
  const result=await peek(new ReadableStream({start(c){c.enqueue(new TextEncoder().encode(first));nativeTimeout(()=>c.close(),25)}}),{});
  assert.equal(await result.response.text(),first);assert.equal(delays.length,before);
 }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')



def test_progress_watchdog_formats_errors_and_preserves_upstream_abort(catalog, tmp_path):
    fixtures = json.loads((FIXTURES / "streaming_05123.json").read_text(encoding="utf-8"))
    guard = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\nconst makeGuard=(()=>{const d={xM:1000},e={s:()=>{},T:false};" + guard + ";return {f,g}})();\n" +
           "const factories={9024:" + fixtures["sse_formatter"] + ",30320:" + fixtures["responses_formatter"] + r'''};
const formats={CLAUDE:'claude',OPENAI:'openai',OPENAI_RESPONSES:'openai-responses'},loaded={
  14170:{h:formats},17242:{},78959:{$U:'data: [DONE]\n\n'},
  43659:{xJ:(status,message)=>({error:{type:'server_error',code:'internal_server_error',message}})}
};
function load(id){if(loaded[id])return loaded[id];const out=loaded[id]={};factories[id](null,out,load);return out}
load.d=(out,exports)=>{for(const key of Object.keys(exports))Object.defineProperty(out,key,{get:exports[key]})};
const format=load(9024),responses=load(30320),enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const watchdog=setTimeout(()=>{throw Error('guard and formatter probe did not finish')},2500);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='60';process.env['9R_ATTEMPT_DEADLINE_MS']='-1';
(async()=>{
 for(const [name,first,formatError] of [
  ['claude',frame({type:'content_block_delta',delta:{type:'text_delta',text:'partial'}}),message=>format.mb(504,message,formats.CLAUDE)],
  ['openai',frame({choices:[{delta:{content:'partial'}}]}),message=>format.mb(504,message,formats.OPENAI)],
  ['responses',frame({type:'response.output_text.delta',delta:'partial'}),responses.Hr]
 ]){
  for(const cause of ['watchdog','upstream','client','incomplete']){
   const client=new AbortController(),errors=[];
   const controller=makeGuard.f({clientSignal:client.signal,onError:error=>errors.push(error),log:{line(){},errorLine(){}}});
   let cancelled=false;
   const upstream=new ReadableStream({start(c){c.enqueue(enc.encode(first+(cause==='incomplete'?'data: {"unfinished":':'')))},cancel(){cancelled=true}});
   const result=await peek(makeGuard.g(new Response(upstream),new TransformStream(),controller,formatError),{}, {controller,formatError});
   const reader=result.response.body.getReader(),head=new TextDecoder().decode((await reader.read()).value);
   assert.ok(head.startsWith(first),name);
   const pending=reader.read();
   if(cause==='client'){
    client.abort();await assert.rejects(pending,{name:'AbortError'});assert.deepEqual(errors,[]);
   }else if(cause==='incomplete'){
    await assert.rejects(pending,error=>error.code==='9R_STREAM_PROGRESS_TIMEOUT');
   }else{
    if(cause==='upstream'){controller.handleError(Error('attempt deadline exceeded'));controller.abort()}
    let tail='',part=await pending;
    while(!part.done){tail+=new TextDecoder().decode(part.value);part=await reader.read()}
    assert.match(tail,name==='responses'?/event: response.failed/:name==='claude'?/event: error/:/data: \{"error":/);
    if(name!=='responses')assert.match(tail,cause==='watchdog'?/no content progress for 60ms/:/upstream connection lost/);
    if(cause==='watchdog')assert.equal(errors[0].code,'9R_STREAM_PROGRESS_TIMEOUT');
    assert.equal(errors.length,1);
   }
   assert.equal(client.signal.aborted,cause==='client');assert.equal(controller.signal.aborted,true);
   await new Promise(resolve=>setTimeout(resolve,5));assert.equal(cancelled,true);
  }
 }
})().catch(error=>{console.error(error);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')



def test_progress_watchdog_never_replays_a_committed_combo(catalog, tmp_path):
    source = (FIXTURES / "combo_05123.js").read_text(encoding="utf-8")
    for patch in catalog.values():
        if patch.find in source and patch.replace not in source:
            source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + source + r'''
const o={Cf:100},j={JA:new Set()},l={},k={},C=new Map(),f={},w={};
const d={hk:()=>({shouldFallback:true,cooldownMs:0})},h={Xh:model=>({provider:model.split('/')[0]})};
const watchdog=setTimeout(()=>{throw Error('postcommit combo did not stop')},1500);
process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='50';
(async()=>{
 for(const event of [{choices:[{delta:{content:'partial'}}]},{choices:[{delta:{tool_calls:[{function:{name:'tool',arguments:'{}'}}]}}]}]){
  const calls=[],payload='data: '+JSON.stringify(event)+'\n\n';
  const response=await H({body:{},models:['one/A','two/B'],comboStrategy:'fallback',autoSwitch:false,log:{info(){},warn(){}},handleSingleModel:async(_,model)=>{
   calls.push(model);return(await peek(new ReadableStream({start(c){c.enqueue(new TextEncoder().encode(payload))}}),{'content-type':'text/event-stream'})).response;
  }});
  const reader=response.body.getReader();assert.equal(new TextDecoder().decode((await reader.read()).value),payload);
  await assert.rejects(reader.read(),e=>e.code==='9R_STREAM_PROGRESS_TIMEOUT');assert.deepEqual(calls,['one/A']);
 }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_progress_watchdog_emits_stream_idle_timeout_and_locks_stalled_model(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n';
const watchdog=setTimeout(()=>{throw Error('watchdog recovery probe did not finish')},4000);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='0';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='60';
(async()=>{
 // r5: a blank value (spaces only) falls back to the default instead of reading as 0
 for(const [env, expected] of [[undefined,120000],['1234',1234],['0',0],['nope',120000],['-5',120000],['',120000],['   ',120000],[' 1500 ',1500]]){
  if(env===undefined)delete process.env['9R_STALL_COOLDOWN_MS'];else process.env['9R_STALL_COOLDOWN_MS']=env;
  const first=frame({choices:[{delta:{content:'partial'}}]});
  const locks=[],errors=[];
  const result=await peek(new ReadableStream({start(c){c.enqueue(enc.encode(first))}}),{}, {controller:{handleError:e=>errors.push(e)},model:'gpt-6.3-astra',onStall:(m,t)=>locks.push([m,t])});
  const reader=result.response.body.getReader();
  assert.equal(new TextDecoder().decode((await reader.read()).value),first);
  await assert.rejects(reader.read(),e=>e.code==='9R_STREAM_PROGRESS_TIMEOUT'&&e.name==='ModelStreamIdleTimeoutError'&&/^stream idle timeout: no content progress for 60ms$/.test(e.message));
  assert.equal(errors.length,1);assert.equal(errors[0].name,'ModelStreamIdleTimeoutError');
  assert.match(errors[0].message,/\b(stream idle|stream stalled|timeout|timed out)\b/i,'ZCode Stream Recovery regex');
  assert.deepEqual(locks,expected>0?[['gpt-6.3-astra',expected]]:[]);
 }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')


def test_watchdog_stall_locks_the_model_on_its_connection(catalog):
    replacement = catalog["empty-stream-fallback"].replace
    assert "connectionId:z,onStall:" in replacement
    assert 'modelLock_"+$m' in replacement
    assert "updateProviderConnection" in replacement


def test_precommit_timeouts_lock_the_model_too(catalog, tmp_path):
    """r6 (review 2026-12-26): the two exits before commit — no first content in time, and a stream
    that goes quiet inside the commit window — took no cooldown lock, so the combo rotated to the
    next candidate and came straight back to the stalled model. They now lock like the watchdog
    after commit does; 9R_STALL_COOLDOWN_MS=0 switches it off."""
    # the real 16 KB commit window: with "commit on first content" there is nothing before commit
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n';
const watchdog=setTimeout(()=>{throw Error('pre-commit lock probe did not finish')},5000);
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='80';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='40';
(async()=>{
 for(const [env, ttl] of [[undefined,120000],['3210',3210],['0',0],['   ',120000],['nope',120000],['-5',120000]]){
  if(env===undefined)delete process.env['9R_STALL_COOLDOWN_MS'];else process.env['9R_STALL_COOLDOWN_MS']=env;
  // (a) first content never arrives
  {const locks=[],errors=[];
   const result=await peek(new ReadableStream({start(c){}}),{}, {controller:{handleError:e=>errors.push(e)},model:'m-timed',onStall:(m,t)=>locks.push([m,t])});
   assert.equal(result.success,false);assert.equal(result.status,504);assert.equal(result.code,'9R_FIRST_CONTENT_TIMEOUT');
   assert.equal(result.error,'upstream first content timeout after 80ms');
   assert.equal(errors.length,1);assert.equal(errors[0].code,'9R_FIRST_CONTENT_TIMEOUT');
   assert.deepEqual(locks,ttl>0?[['m-timed',ttl]]:[],String(env));
  }
  // (b) first content arrived, then the stream went quiet inside the commit window
  {const locks=[],errors=[];
   const first=frame({choices:[{delta:{content:'partial'}}]});
   const result=await peek(new ReadableStream({start(c){c.enqueue(enc.encode(first))}}),{}, {controller:{handleError:e=>errors.push(e)},model:'m-stall',onStall:(m,t)=>locks.push([m,t])});
   assert.equal(result.success,false);assert.equal(result.status,504);assert.equal(result.code,'9R_FIRST_CONTENT_TIMEOUT');
   assert.equal(result.error,`upstream stream stalled at ${first.length}B before 16384B of content`);
   assert.equal(errors.length,1);assert.equal(errors[0].code,'9R_FIRST_CONTENT_TIMEOUT');
   assert.deepEqual(locks,ttl>0?[['m-stall',ttl]]:[],String(env));
  }
 }
 // a model without the option, and a stream that commits normally, lock nothing
 {const result=await peek(new ReadableStream({start(c){c.enqueue(enc.encode(frame({choices:[{delta:{content:'hi'}}]})))}}),{}, {});
  assert.equal(result.success,false,'no lock code may throw without onStall');
 }
 {const locks=[];
  const result=await peek(new ReadableStream({start(c){c.enqueue(enc.encode(frame({choices:[{delta:{content:'hello'}}]})));c.close()}}),{}, {model:'m-ok',onStall:(m,t)=>locks.push([m,t])});
  assert.equal(result.success,true);assert.deepEqual(locks,[]);
 }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''', commit_bytes=None)


def test_precommit_exits_carry_the_lock_call_once_each(catalog):
    """The lock call sits in both pre-commit exits and nowhere else in the payload."""
    replacement = catalog["empty-stream-fallback"].replace
    assert replacement.count("if($stall){$lock();$status=504;") == 1
    assert replacement.count("if($timed){$lock();$status=504;") == 1
    assert replacement.count("$lock();") == 2
    assert 'let $lock=()=>{try{let $raw=process.env["9R_STALL_COOLDOWN_MS"]' in replacement
    # the guard codes come back as request failures: no same-account retry, no cooldown/rotation
    tail = replacement[replacement.index('let $guard=$providerCode==="MODEL_MISMATCH"||$providerCode==="MODEL_UNVERIFIED";'):]
    assert tail.startswith(
        'let $guard=$providerCode==="MODEL_MISMATCH"||$providerCode==="MODEL_UNVERIFIED";'
        'if($guard)$reason="model guard: "+$why;return{success:!1,status:$status,code:$code,error:$reason,'
        '...($guard?{$9rRequestFailure:!0}:{}),response:')
