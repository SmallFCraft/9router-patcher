"""Offline E2E of the raw guard, real SSE converter and semantic watchdog."""
import json
from pathlib import Path

import pytest

import engine
from test_catalog_05123 import catalog, require_target_build, run_js

FIXTURES = Path(__file__).parent / "fixtures"


def _pipeline_source(catalog):
    require_target_build()
    guard = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    peek = catalog["empty-stream-fallback"].replace.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    chunks = engine.build_dir() / "server" / "chunks"
    # 0.6.5: same module 90332, new local names — converter registration is `au(f.h.OPENAI,
    # f.h.CLAUDE,null,...)`; helpers exported as Ws/kz/Y8 are ay/au/aw in the module scope.
    reg = "au(f.h.OPENAI,f.h.CLAUDE,null,"
    source = (chunks / "9777.js").read_text(encoding="utf-8")
    helpers = source[source.index("function ak(a,b){a.thinkingBlockStarted"):source.index(reg)]
    start = source.index(reg) + len(reg)
    claude = source[start:source.index("),c(32546)", start)]
    registry = source[source.index("function aw(a,b,c,d){"):source.index("function az(){}")]
    return (
        "const ROOT=" + json.dumps(str(chunks)) + ";\nconst peek=" + peek
        + ";\nconst makeGuard=(()=>{const d={xM:360000},e={s(){},T:false};"
        + guard + ";return {f,g}})();\n" + r'''
const fs=require('node:fs'),path=require('node:path'),factories={},cache={};
for(const name of fs.readdirSync(ROOT)){
  if(!name.endsWith('.js'))continue;
  const src=fs.readFileSync(path.join(ROOT,name),'utf8'),at=src.indexOf('exports.modules=');
  if(at<0)continue;
  const definitions=eval('('+src.slice(at+'exports.modules='.length,src.lastIndexOf(';'))+')');
  for(const id in definitions)factories[id]??=definitions[id];
}
// Only streaming code executes. Accounting/persistence and request-only imports cannot run.
const external={35024:{xq:{}},47370:{uw(){},E5:async()=>{}},43659:{},
  60210:{HR:chunks=>chunks},62842:{},24:{},17043:{A:{id:'opencode'}},95189:{Xh:model=>({provider:String(model).split('/')[0]})}};
const pure=new Set([14170,33077,19804,69320,13371,43698,17242,32271,34097,
  44090,26922,44236,73483,9024,30320,92306,78959,4845,71857]);
function req(id){
  if(id in external)return external[id];
  if(id in cache)return cache[id].exports;
  assert.ok(pure.has(id),'unexpected executable dependency '+id);
  assert.ok(factories[id],'missing installed module '+id);
  const module={exports:{}};cache[id]=module;
  try{factories[id](module,module.exports,req)}catch(e){throw Error('module '+id+': '+e.message)}
  return module.exports;
}
req.d=(exports,defs)=>{for(const key in defs)Object.defineProperty(exports,key,{get:defs[key],enumerable:true})};
const registry=(()=>{
  const f=req(14170),k=req(43698),g=req(17242),ag=req(44236),ah=req(44090),
    ai=req(26922),aj="proxy_",j=req(60210),i={},o=req(9024),q=external[17043],h=external[95189];
  let e=new Map;
  function au(a,b,request,stream){if(stream)e.set(`${a}:${b}`,stream)}
''' + helpers + "\n" + reg + claude + ");\n" + registry + r'''
  return {Y8:aw,Ws:ay,kz:au};
})();
external[90332]=registry;
req(4845);
external[73483]={...req(73483),IF(){}};
const converter=req(71857),format=req(14170).h;
const enc=new TextEncoder(),frame=a=>enc.encode('data: '+JSON.stringify(a)+'\n\n');
const pump=()=>new Promise(setImmediate);
const text={type:'response.output_text.delta',delta:'PRIVATE_TEXT'};
const tool={type:'response.output_item.added',output_index:0,
  item:{type:'function_call',id:'fc_fixture',call_id:'call_fixture',name:'fixture',arguments:''}};
function start(first=text,{loggerThrows=false,firstMs=30000,clientSignal}={}){
  process.env['9R_FIRST_CONTENT_TIMEOUT_MS']=String(firstMs);
  process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='1000';
  process.env['9R_ATTEMPT_DEADLINE_MS']='10000';
  const info=[],logs=[],errors=[];let source,cancelled=false;
  const upstream=new ReadableStream({start(c){source=c},cancel(){cancelled=true}});
  const controller=makeGuard.f({provider:'fixture',model:'fixture-model',reqTag:'fixture-tag',clientSignal,
    onError:e=>errors.push(e),log:{
      line:(...a)=>info.push(a.join(' ')),
      errorLine:(...a)=>{if(loggerThrows&&a.join(' ').includes('STREAM_IDLE'))throw Error('logger offline');logs.push(a.join(' '))}}});
  const mapped=converter.i5(format.OPENAI_RESPONSES,format.CLAUDE,'fixture',null,null,'fixture-model');
  const pending=peek(makeGuard.g(new Response(upstream),mapped,controller),
    {'content-type':'text/event-stream','x-fixture':'kept'},{controller});
  const bytes=[];
  const send=data=>{bytes.push(data);source.enqueue(data)};
  if(first)send(frame(first));
  return {pending,send,logs,info,errors,controller,bytes,close:()=>source.close(),
    get cancelled(){return cancelled}};
}
async function consume(run){
  const result=await run.pending;
  assert.equal(result.success,true);
  assert.equal(result.response.headers.get('x-fixture'),'kept');
  const reader=result.response.body.getReader(),decoder=new TextDecoder();let output='',error;
  const done=(async()=>{
    try{for(;;){const next=await reader.read();if(next.done){output+=decoder.decode();break}output+=decoder.decode(next.value,{stream:true})}}
    catch(e){error=e}
  })();
  await pump();
  return {reader,done,get output(){return output},get error(){return error}};
}
function diagnostic(run){
  const lines=run.logs.filter(x=>x.includes('STREAM_IDLE'));
  assert.equal(lines.length,1,'one payload-free snapshot on the error channel');
  assert.equal(run.info.filter(x=>x.includes('STREAM_IDLE')).length,0,'info logging may be filtered out');
  assert.match(lines[0],/fixture-tag/);assert.match(lines[0],/fixture\/fixture-model/);
  assert.doesNotMatch(lines[0],/PRIVATE_|call_fixture|fc_fixture/);
  const fields=Object.fromEntries([...lines[0].matchAll(/(\w+)=(\d+|none)/g)].map(m=>[m[1],m[2]==='none'?null:Number(m[2])]));
  assert.equal(fields.wire_chunks,run.bytes.length);
  assert.equal(fields.wire_bytes,run.bytes.reduce((n,b)=>n+b.byteLength,0));
  return fields;
}
'''
    )


@pytest.mark.parametrize("traffic", ["silence", "lifecycle", "tool-arguments", "partial"])
def test_timeout_reports_wire_separately_from_converter_output(catalog, tmp_path, traffic):
    run_js(tmp_path, _pipeline_source(catalog) + "\nconst traffic=" + json.dumps(traffic) + r''';
require('node:test').test('wire snapshot survives watchdog abort',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:0});
  const run=start(traffic==='tool-arguments'?tool:text),client=await consume(run);
  assert.match(client.output,traffic==='tool-arguments'?/tool_use/:/PRIVATE_TEXT/);
  const initial=client.output;
  for(let i=0;i<4;i++){
    t.mock.timers.tick(200);
    if(traffic==='lifecycle')run.send(frame({type:'response.in_progress'}));
    if(traffic==='tool-arguments')run.send(frame({type:'response.function_call_arguments.delta',item_id:'fc_fixture',delta:'PRIVATE_ARGUMENT'}));
    if(traffic==='partial')run.send(enc.encode(i===0?'data: {"type":"response.output_text.delta","delta":"':'PRIVATE_PARTIAL'));
    await pump();
  }
  assert.equal(client.output,initial,'no new client content despite raw traffic');
  t.mock.timers.tick(250);await client.done;await pump();
  assert.equal(client.error?.code,'9R_STREAM_PROGRESS_TIMEOUT');
  assert.equal(run.cancelled,true);assert.equal(run.controller.signal.aborted,true);
  assert.equal(run.errors.length,1);
  const stats=diagnostic(run);
  assert.equal(stats.output_chunks,traffic==='tool-arguments'?2:3);
  assert.equal(stats.output_bytes,enc.encode(initial).byteLength);
  assert.ok(stats.output_idle_ms>=1000);
  if(traffic==='silence')assert.ok(stats.wire_idle_ms>=1000);
  else assert.equal(stats.wire_idle_ms,250);
});
''')


def test_progress_completion_cancel_and_logger_failure_keep_stream_contract(catalog, tmp_path):
    run_js(tmp_path, _pipeline_source(catalog) + r'''
require('node:test').test('diagnostics do not change stream control',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:0});
  const run=start(),client=await consume(run);
  for(let i=0;i<6;i++){
    t.mock.timers.tick(600);run.send(frame({type:'response.reasoning_summary_text.delta',delta:'PRIVATE_THINKING'}));await pump();
    assert.equal(run.errors.length,0);
  }
  const tail=frame({type:'response.completed',response:{}});
  run.send(tail.slice(0,17));run.send(tail.slice(17));run.close();
  await client.done;t.mock.timers.tick(10000);
  assert.equal(client.error,undefined);assert.match(client.output,/message_stop/);
  assert.equal(run.errors.length,0);assert.equal(run.logs.length,0);assert.equal(run.info.length,0);

  const cancelled=start(),cancelClient=await consume(cancelled);
  await cancelClient.reader.cancel('client stopped');await cancelClient.done;
  t.mock.timers.tick(10000);await pump();
  assert.equal(cancelled.cancelled,true);assert.equal(cancelled.errors.length,0);assert.equal(cancelled.logs.length,0);assert.equal(cancelled.info.length,0);

  const brokenLog=start(text,{loggerThrows:true}),brokenClient=await consume(brokenLog);
  t.mock.timers.tick(1050);await brokenClient.done;await pump();
  assert.equal(brokenClient.error?.code,'9R_STREAM_PROGRESS_TIMEOUT');assert.equal(brokenLog.cancelled,true);
  assert.equal(brokenLog.errors.length,1);
});
''')


@pytest.mark.parametrize("starting_state", ["clean", "patched"])
def test_diagnostics_apply_revert_without_breaking_existing_patches(catalog, tmp_path, monkeypatch, starting_state):
    original = json.loads((FIXTURES / "retry_05123.json").read_text(encoding="utf-8"))["guard"]
    patches = [p for p in catalog.values() if p.find in original]
    before = original
    if starting_state == "patched":
        for patch in patches:
            if patch.group != "stream-idle-diagnostics":
                before = before.replace(patch.find, patch.replace)
    build = tmp_path / "build"
    build.mkdir()
    chunk = build / "guard.js"
    chunk.write_text(before, encoding="utf-8")
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    engine.apply(build, patches)
    assert all(s.state == "applied" for s in engine.scan(build, patches))
    applied = chunk.read_bytes()
    assert engine.apply(build, patches) == []
    engine.revert(build, patches, "stream-idle-diagnostics")
    assert all(s.state == ("clean" if s.patch.group == "stream-idle-diagnostics" else "applied")
               for s in engine.scan(build, patches))
    engine.apply(build, patches)
    assert chunk.read_bytes() == applied
    engine.revert(build, patches, None)
    assert chunk.read_text(encoding="utf-8") == original
