"""Soft commit in the stream watchdog (empty-stream-fallback).

2026-12-12, router logs of a Claude Code agent on gpt-6.1-sol via Responses-API relays:
18 streams were killed with "no content progress for 240000ms" in three days. The snapshots
show the same shape every time: a few thinking tokens, then the relay keeps the socket alive
with ~1.8 KB frames about once a second while the model never resumes; a retry of the same
turn answered in 20-26 s. The cut was right, but those first tokens had already been handed
to the client ("stream committed"), so the combo could only surface an error.

Now nothing leaves the router until the stream has shown 9R_STREAM_COMMIT_BYTES (16 KB) of
text/thinking/tool frames or a terminal frame. Inside that window a stall or a drop has sent
nothing, so it is an ordinary failed attempt and the combo moves on. Synthetic streams only."""
import json

from test_catalog_05123 import catalog, run_js
from test_first_content import FIXTURES, peek_source

SOFT = dict(commit_bytes=None)        # the real default, not the legacy pin of run_js
THINK = "const think=t=>frame({type:'content_block_delta',delta:{type:'thinking_delta',thinking:t}});"
HEAD = "const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\\n\\n';"


def test_nothing_leaves_the_router_before_the_stream_proves_itself(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n',sleep=ms=>new Promise(r=>setTimeout(r,ms));
process.env['9R_STREAM_COMMIT_BYTES']='300';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='5000';process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='2000';
const think=t=>frame({type:'content_block_delta',delta:{type:'thinking_delta',thinking:t}});
const text=frame({type:'content_block_delta',delta:{type:'text_delta',text:'answer'}}),stop=frame({type:'message_stop'});
const first=': keep-alive\n\n'+think('Let me ')+think('look');
let source;const upstream=new ReadableStream({start(c){source=c;c.enqueue(enc.encode(first))}});
const logs=[];
const pending=peek(upstream,{'x-fixture':'kept'},{log:{line:(...a)=>logs.push(a.join(' '))},started:Date.now(),provider:'fixture',model:'fixture'});
let settled=false;pending.then(()=>settled=true,()=>settled=true);
(async()=>{
  await sleep(60);
  assert.equal(settled,false,'two small content frames are below the threshold: nothing is committed');
  assert.match(logs.join('\n'),/FIRST_THINKING \d+ms/,'detection is still logged at arrival');
  const rest=think('at the files now')+text+stop;
  source.enqueue(enc.encode(rest));source.close();
  const result=await pending;
  assert.equal(result.success,true);assert.equal(result.response.headers.get('x-fixture'),'kept');
  assert.equal(await result.response.text(),first+rest,'every buffered byte, in order, keep-alive included');
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_burst_then_keepalives_is_a_failed_attempt_not_a_client_error(catalog, tmp_path):
    """The reported shape. The first-content gate is shorter than the progress budget on
    purpose: once content was seen, the budget must be the thing that decides."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + r''';
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n';
delete process.env['9R_STREAM_COMMIT_BYTES'];process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='300';process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='40';
const keep=frame({type:'response.in_progress',sequence_number:1,response:{id:'resp_1',object:'response',status:'in_progress',output:[],padding:'x'.repeat(1700)}});
let tick,cancelled=false;
const upstream=new ReadableStream({start(c){for(const t of ['Okay,','the user','wants'])c.enqueue(enc.encode(frame({type:'response.reasoning_summary_text.delta',item_id:'rs_1',output_index:0,summary_index:0,delta:t})));tick=setInterval(()=>c.enqueue(enc.encode(keep)),10)},
  cancel(){cancelled=true;clearInterval(tick);return new Promise(()=>{})}});
const abort=new AbortController(),errors=[],t0=Date.now();
(async()=>{
  const result=await peek(upstream,{}, {controller:{signal:abort.signal,abort:()=>abort.abort(),handleError:e=>errors.push(e)},started:t0,provider:'xing',model:'gpt'});
  const elapsed=Date.now()-t0;
  assert.equal(result.success,false);assert.equal(result.status,504);assert.equal(result.code,'9R_FIRST_CONTENT_TIMEOUT');
  assert.match(result.error,/stream stalled at \d+B before 16384B of content/,'default threshold, stall reason');
  assert.doesNotMatch(result.error,/first content timeout/);
  assert.ok(elapsed>150&&elapsed<900,`decided by the progress budget, not the first-content gate: ${elapsed}ms`);
  assert.equal(cancelled,true,'upstream reader is released');assert.equal(abort.signal.aborted,true,'upstream fetch is aborted');
  assert.equal(errors.length,1);assert.equal(errors[0].code,'9R_FIRST_CONTENT_TIMEOUT');assert.equal(errors[0].stack,'');
  assert.equal((await result.response.json()).error.code,'9R_FIRST_CONTENT_TIMEOUT');
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearInterval(tick));
''', **SOFT)


def test_burst_then_upstream_drop_propagates_as_a_failure(catalog, tmp_path):
    """A dropped connection inside the window is an ordinary transport failure of this
    attempt (the combo retries elsewhere); it is never turned into a live stream."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + THINK + r''';
(async()=>{
  let source;
  const upstream=new ReadableStream({start(c){source=c;c.enqueue(enc.encode(think('Let me ')+think('look')))}});
  const pending=peek(upstream,{}, {controller:{abort(){},handleError(){}},started:Date.now()}).then(r=>({resolved:r}),e=>({rejected:e}));
  setTimeout(()=>source.error(new TypeError('terminated')),30);
  const out=await pending;
  assert.equal(out.resolved,undefined);assert.equal(out.rejected?.name,'TypeError');assert.equal(out.rejected.message,'terminated');
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_small_complete_streams_are_delivered_intact(catalog, tmp_path):
    """Short answers never reach 16 KB; a terminal frame or EOF commits them whole, and a
    stream without any content is still refused."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r''';
const text=t=>frame({type:'content_block_delta',delta:{type:'text_delta',text:t}}),stop=frame({type:'message_stop'});
const run=async parts=>{let i=0;
  return peek({getReader:()=>({read:async()=>i<parts.length?{done:false,value:enc.encode(parts[i++])}:{done:true},cancel:async()=>{}})},{})};
(async()=>{
  const tool=frame({type:'content_block_start',index:1,content_block:{type:'tool_use',id:'t1',name:'ping',input:{}}});
  for(const parts of [[text('Hi'),stop],[text('Hi')+'data: [DONE]\n\n'],[text('Hi'),stop,'data: [DONE]\n\n'],[text('Done.')],[tool,frame({type:'content_block_stop',index:1}),stop]]){
    const r=await run(parts);assert.equal(r.success,true,JSON.stringify(parts).slice(0,90));
    assert.equal(await r.response.text(),parts.join(''));
  }
  for(const parts of [[],[frame({type:'message_start'})],[frame({type:'message_start'}),stop]]){
    const r=await run(parts);assert.equal(r.success,false,parts.join(''));assert.equal(r.status,502);
  }
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_error_frame_after_a_few_tokens_stays_a_failure(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + THINK + r''';
const boom='event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}\n\n';
(async()=>{
  let i=0;const parts=[think('Let me '),boom];
  const r=await peek({getReader:()=>({read:async()=>i<parts.length?{done:false,value:enc.encode(parts[i++])}:{done:true},cancel:async()=>{}})},{});
  assert.equal(r.success,false,'an in-band error is never handed to the client as a live stream');
  assert.equal(r.status,502);assert.match(r.error,/Overloaded/);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_budget_before_commit_slides_with_every_semantic_event(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + THINK + r''';
process.env['9R_STREAM_COMMIT_BYTES']='1000000';process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='200';
const abort=new AbortController(),t0=Date.now();
const upstream=new ReadableStream({start(c){let n=0;const tick=setInterval(()=>{c.enqueue(enc.encode(think('slow thought')));if(++n===5)clearInterval(tick)},120)},cancel(){return new Promise(()=>{})}});
(async()=>{
  const r=await peek(upstream,{}, {controller:{signal:abort.signal,abort:()=>abort.abort(),handleError(){}},started:t0});
  const elapsed=Date.now()-t0;
  assert.equal(r.success,false);assert.equal(r.status,504);assert.match(r.error,/stream stalled/);
  assert.ok(elapsed>620&&elapsed<1300,`200ms after the LAST content event (~800ms), not after the first: ${elapsed}ms`);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_client_cancel_inside_the_window_is_not_a_stall(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + THINK + r''';
process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='5000';
const client=new AbortController(),controller=new AbortController(),errors=[];
const pending=peek(new ReadableStream({start(c){c.enqueue(enc.encode(think('Let me ')))},cancel(){return new Promise(()=>{})}}),{},
  {controller:{signal:client.signal,abort:()=>controller.abort(),handleError:e=>errors.push(e)}}).then(r=>({resolved:r}),e=>({rejected:e}));
setTimeout(()=>client.abort(),30);
(async()=>{
  const out=await pending;
  assert.equal(out.resolved,undefined,'a client cancel must not become a 504 the combo would retry');
  assert.equal(out.rejected?.name,'AbortError');assert.deepEqual(errors,[]);assert.equal(controller.signal.aborted,false);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_prefix_size_guard_waits_for_content_but_not_for_a_proven_stream(catalog, tmp_path):
    """1 MiB of prefix without any content is still refused; once content was seen the
    buffer is bounded by the progress budget, so keep-alives cannot trip the old guard."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + THINK + r''';
process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='3000';
const stop=frame({type:'message_stop'}),flood=': keep-alive\n\n'.repeat(180000);
const reader=parts=>{let i=0;return{getReader:()=>({read:async()=>i<parts.length?{done:false,value:enc.encode(parts[i++])}:{done:true},cancel:async()=>{}})}};
(async()=>{
  const silent=await peek(reader([flood]),{});
  assert.equal(silent.success,false);assert.equal(silent.status,502);assert.match(silent.error,/1 MiB/);
  const parts=[think('start'),flood,think('y'.repeat(17000)),stop],abort=new AbortController();
  const s=await peek(reader(parts),{'content-type':'text/event-stream'}, {controller:{signal:abort.signal,abort:()=>abort.abort(),handleError(){}}});
  assert.equal(s.success,true);assert.equal((await s.response.text()).length,parts.join('').length);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_window_switches(catalog, tmp_path):
    """9R_STREAM_COMMIT_BYTES <= 0 keeps the old commit-on-first-content. A disabled
    progress budget has no window either: there would be nothing to wait for. Anything
    that is not a usable number falls back to the 16 KB default."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + THINK + r''';
const attempt=async()=>{let source;
  const upstream=new ReadableStream({start(c){source=c;c.enqueue(enc.encode(think('Let me ')))},cancel(){return new Promise(()=>{})}});
  const abort=new AbortController(),t0=Date.now();
  const result=await peek(upstream,{}, {controller:{signal:abort.signal,abort:()=>abort.abort(),handleError(){}},started:t0});
  const elapsed=Date.now()-t0;
  if(result.success)source.close();                         // release a stream committed on first content
  return {elapsed,result};
};
(async()=>{
  for(const [commit,progress] of [['0','400'],['-5','400'],[undefined,'0'],[undefined,'-1']]){
    if(commit===undefined)delete process.env['9R_STREAM_COMMIT_BYTES'];else process.env['9R_STREAM_COMMIT_BYTES']=commit;
    process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']=progress;
    const a=await attempt();
    assert.equal(a.result.success,true,`commit on first content for commit=${commit} progress=${progress}`);
    assert.ok(a.elapsed<200,`no window to wait in: ${a.elapsed}ms`);
  }
  for(const value of [undefined,'','nope','99999999999','1e30']){   // not usable numbers: the 16 KB default
    if(value===undefined)delete process.env['9R_STREAM_COMMIT_BYTES'];else process.env['9R_STREAM_COMMIT_BYTES']=value;
    process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='400';
    const a=await attempt();
    assert.equal(a.result.success,false,`default window holds the tokens for ${value}`);assert.equal(a.result.status,504);
    assert.match(a.result.error||'',/before 16384B of content/);
    assert.ok(a.elapsed>=380,`released by the progress budget: ${a.elapsed}ms`);
  }
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_stall_inside_the_window_moves_to_the_next_combo_model(catalog, tmp_path):
    guard = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    combo = (FIXTURES / "combo_05123.js").read_text(encoding="utf-8")
    for patch in catalog.values():
        if patch.find in combo and patch.replace not in combo:
            combo = combo.replace(patch.find, patch.replace)
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\nconst makeGuard=(()=>{const d={xM:1000},e={s:()=>{},T:false};" + guard + ";return {f,g}})();\n" + combo + r''';
const o={Cf:100},j={JA:new Set()},l={},k={},C=new Map(),f={},w={};
const d={hk:status=>({shouldFallback:status===504,cooldownMs:0})},h={Xh:model=>({provider:model.split('/')[0]})};
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n';
const good=frame({choices:[{delta:{content:'OK'}}]})+'data: [DONE]\n\n';
process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='150';
const stalled=()=>new ReadableStream({start(c){for(const t of ['Okay,','the user'])c.enqueue(enc.encode(frame({type:'response.reasoning_summary_text.delta',delta:t})))},
  cancel(){return new Promise(()=>{})}});
const watchdog=setTimeout(()=>{throw Error('combo never rotated')},4000);
(async()=>{
  const calls=[];
  const response=await H({body:{},models:['one/A','two/B','three/C'],comboStrategy:'fallback',autoSwitch:false,
    log:{info:()=>{},warn:()=>{}},handleSingleModel:async(_,model)=>{
      calls.push(model);
      const sse={'content-type':'text/event-stream'};
      const response=model==='one/A'?new Response(stalled(),{headers:sse}):new Response(good,{headers:sse});   // stalls after two tokens
      const controller=makeGuard.f({log:{line(){},errorLine(){}}});
      return (await peek(makeGuard.g(response,new TransformStream(),controller,message=>new TextEncoder().encode('[Error] '+message)),sse,{controller})).response;
    }});
  assert.deepEqual(calls,['one/A','two/B'],'the stalled attempt is an ordinary failure, so the combo rotates');
  assert.equal(await response.text(),good);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''', **SOFT)


def test_thinking_only_eof_inside_window_rotates_to_next_combo_model(catalog, tmp_path):
    """If model 1/3 emits < 16 KB of reasoning_content and closes without output or a real
    finish_reason (only EOF or synthetic [DONE]), the combo rotates to model 2/3 instead of
    committing an empty_model_response turn."""
    guard = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    combo = (FIXTURES / "combo_05123.js").read_text(encoding="utf-8")
    for patch in catalog.values():
        if patch.find in combo and patch.replace not in combo:
            combo = combo.replace(patch.find, patch.replace)
    run_js(tmp_path, '"use strict";\nconst peek=' + peek_source(catalog) + ";\nconst makeGuard=(()=>{const d={xM:1000},e={s:()=>{},T:false};" + guard + ";return {f,g}})();\n" + combo + r''';
const o={Cf:100},j={JA:new Set()},l={},k={},C=new Map(),f={},w={};
const d={hk:status=>({shouldFallback:status===502,cooldownMs:0})},h={Xh:model=>({provider:model.split('/')[0]})};
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n';
const truncated=frame({choices:[{delta:{reasoning_content:'short thought cut off'},finish_reason:null}]})+'data: [DONE]\n\n';
const good=frame({choices:[{delta:{content:'OK from backup'},finish_reason:'stop'}]})+'data: [DONE]\n\n';
const watchdog=setTimeout(()=>{throw Error('combo never rotated')},4000);
(async()=>{
  const calls=[];
  const response=await H({body:{},models:['one/A','two/B','three/C'],comboStrategy:'fallback',autoSwitch:false,
    log:{info:()=>{},warn:()=>{}},handleSingleModel:async(_,model)=>{
      calls.push(model);
      const sse={'content-type':'text/event-stream'};
      const response=model==='one/A'?new Response(truncated,{headers:sse}):new Response(good,{headers:sse});
      const controller=makeGuard.f({log:{line(){},errorLine(){}}});
      return (await peek(makeGuard.g(response,new TransformStream(),controller,message=>new TextEncoder().encode('[Error] '+message)),sse,{controller})).response;
    }});
  assert.deepEqual(calls,['one/A','two/B'],'truncated thinking-only attempt rotates to next combo model');
  assert.equal(await response.text(),good);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''', **SOFT)
