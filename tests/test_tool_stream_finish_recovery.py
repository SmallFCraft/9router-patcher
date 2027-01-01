"""Offline regressions for OpenAI tool streams that terminate without finish_reason."""
import shutil

import engine
from test_catalog_05123 import catalog, require_target_build, run_js
from test_stream_idle_diagnostics import _pipeline_source


def test_tool_call_recovery_requires_complete_schema_valid_arguments(catalog, tmp_path, monkeypatch):
    require_target_build()
    live_chunks = engine.build_dir() / "server" / "chunks"
    package = tmp_path / "package"
    scratch_chunks = package / "app" / ".next-cli-build" / "server" / "chunks"
    shutil.copytree(live_chunks, scratch_chunks)
    shutil.copy2(engine.install_dir() / "package.json", package)
    monkeypatch.setattr(engine, "install_dir", lambda: package)
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")

    for patch_id in ("tool-finish-recovery-context", "tool-finish-recovery", "tool-integrity-guard"):
        patch = catalog[patch_id]
        target = scratch_chunks / "8895.js"
        source = target.read_text(encoding="utf-8")
        if patch.replace not in source:
            assert source.count(patch.find) == 1, patch.id
            target.write_text(source.replace(patch.find, patch.replace), encoding="utf-8")

    script = _pipeline_source(catalog) + r'''
{
const body={tools:[{name:'Bash',input_schema:{type:'object',properties:{command:{type:'string'}},required:['command']}},
  {name:'Ping',input_schema:{type:'object',properties:{}}}]};
const frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const start={choices:[{delta:{tool_calls:[{index:0,id:'call_1',type:'function',
  function:{name:'Bash',arguments:''}}]}}]};
const args=JSON.stringify({command:'echo side-chat-ok'});
const argument={choices:[{delta:{tool_calls:[{index:0,function:{arguments:args}}]}}]};
function make(parts,tail='data: [DONE]\n\n'){
  const controller=makeGuard.f({provider:'fixture',model:'fixture-model',reqTag:'tool-recovery',log:{line(){},errorLine(){}}});
  const mapped=converter.i5(format.OPENAI,format.CLAUDE,'fixture',null,null,'fixture-model',null,body);
  const upstream=new Response(parts.join('')+tail);
  return peek(makeGuard.g(upstream,mapped,controller),{'content-type':'text/event-stream'},{controller});
}
function events(text){return text.split(/\r?\n/).filter(line=>line.startsWith('data: '))
  .map(line=>{try{return JSON.parse(line.slice(6))}catch{return null}}).filter(Boolean)}
(async()=>{
  const logs=[];
  console.info=(...items)=>logs.push(items.join(" "));
  const recovered=await make([frame(start),frame(argument)]);
  assert.equal(recovered.success,true);
  const recoveredText=await recovered.response.text(),recoveredEvents=events(recoveredText);
  assert.equal(recoveredEvents.filter(e=>e.delta?.type==='input_json_delta').length,1,
    'complete arguments buffered before [DONE] are delivered once');
  assert.deepEqual(JSON.parse(recoveredEvents.find(e=>e.delta?.partial_json).delta.partial_json),{command:'echo side-chat-ok'});
  assert.equal(recoveredEvents.filter(e=>e.type==='message_stop').length,1);
  assert.equal(recoveredEvents.find(e=>e.type==='message_delta')?.delta?.stop_reason,'tool_use');
  assert.ok(logs.some(line=>line.includes("TOOL_RECOVER calls=1 args_bytes=")));
  assert.doesNotMatch(logs.join(" "),/side-chat-ok|call_1|command/);

  const normal=await make([frame(start),frame(argument),frame({choices:[{delta:{},finish_reason:'tool_calls'}]})]);
  assert.equal(normal.success,true);
  const normalEvents=events(await normal.response.text());
  assert.equal(normalEvents.filter(e=>e.delta?.type==='input_json_delta').length,1,
    'the normal finish path must not duplicate arguments');

  for(const parts of [[frame(start)],[frame(start),frame({choices:[{delta:{tool_calls:[{index:0,
       function:{arguments:'{"command":"echo partial"'}}]}}]})]]){
    const invalid=await make(parts);
    assert.equal(invalid.success,false,'a missing or truncated tool payload must fail before commit');
    assert.equal(invalid.status,502);
  }
  const part=value=>frame({choices:[{delta:{tool_calls:[{index:0,function:{arguments:value}}]}}]});
  const finish=frame({choices:[{delta:{},finish_reason:'tool_calls'}]});
  for(const bad of ['{}','null','[]','{"command":1}','{"command":" "}','{"command":"a"']){
    for(const tail of ['data: [DONE]\n\n',finish]){
      const result=await make([frame(start),part(bad)],tail);
      assert.equal(result.status,502,bad);
    }
  }
  for(const tail of ['',frame({error:{message:'failure'}})+'data: [DONE]\n\n',
    frame({choices:[{delta:{},finish_reason:'length'}]}),'data: {broken\n\ndata: [DONE]\n\n']){
    assert.equal((await make([frame(start),frame(argument)],tail)).status,502,tail);
  }
  const done="data: [DONE]\n\n";
  for(const malformed of ["event:error\n"+frame({message:"failure"}),
      frame({type:"response.failed",response:{error:{message:"failure"}}}),
      frame({type:"content_block_start",index:0,content_block:{type:"tool_use",id:"call_1",name:"Bash",input:{}}}),
      frame({choices:[{delta:{tool_calls:{}}}]})]){
    assert.equal((await make([frame(start),frame(argument),malformed])).status,502,malformed);
  }
  for(const terminal of [done,frame({choices:[{delta:{},finish_reason:"stop"}]})]){
    const late=await make([terminal,frame(start),frame(argument)]);
    assert.doesNotMatch(await late.response.text(),/tool_use|input_json_delta/);
  }
  body.tools.push({name:"Read",input_schema:{type:"object",properties:{limit:{type:"integer",minimum:2500}}}});
  const read=frame({choices:[{delta:{tool_calls:[{index:0,id:"read1",function:{name:"Read",arguments:JSON.stringify({limit:3000})}}]}}]});
  for(const end of [done,finish])assert.equal((await make([read],end)).status,502,"Read limit normalized below minimum");
  const ping=frame({choices:[{delta:{tool_calls:[{index:1,id:"call_2",function:{name:"Ping",arguments:"{}"}}]}}]});
  for(const tail of ['data: [DONE]','data: [DONE]\n\ndata: [DONE]\n\n',finish+'data: [DONE]\n\n']){
    const multi=await make([frame(start),part(args.slice(0,8)),ping,part(args.slice(8))],tail);
    const list=events(await multi.response.text());
    assert.deepEqual(list.filter(x=>x.type.startsWith("content_block_")).map(x=>[x.type,x.index]),
      [0,1].flatMap(index=>["start","delta","stop"].map(kind=>["content_block_"+kind,index])));
    assert.deepEqual(list.filter(x=>x.content_block?.type==='tool_use').map(x=>x.content_block.id),['call_1','call_2']);
    assert.deepEqual(list.filter(x=>x.delta?.partial_json).map(x=>JSON.parse(x.delta.partial_json)),[JSON.parse(args),{}]);
    assert.equal(list.filter(x=>x.type==='message_stop').length,1);
  }
  assert.equal((await make([frame(start),ping])).status,502,'parallel calls fail atomically');
  const abort=new AbortController();let source,cancelled=false,settled=false;
  const open=new ReadableStream({start(c){source=c},cancel(){cancelled=true}});
  const ctl=makeGuard.f({provider:"fixture",model:"fixture",clientSignal:abort.signal,log:{line(){},errorLine(){}}});
  const mapped=converter.i5(format.OPENAI,format.CLAUDE,"fixture",null,null,"fixture",null,body);
  process.env["9R_STREAM_COMMIT_BYTES"]="1";
  const pending=peek(makeGuard.g(new Response(open),mapped,ctl),{},{controller:ctl}).then(r=>{settled=true;return r});
  source.enqueue(enc.encode(frame(start)));await pump();
  source.enqueue(enc.encode(frame(argument)));await pump();
  assert.equal(settled,false,"no tool header committed before terminal");
  abort.abort();await assert.rejects(pending,{name:"AbortError"});await pump();assert.ok(cancelled);
  const committed=await make([frame({choices:[{delta:{content:"visible text"}}]}),frame(start)]);
  assert.ok(committed.success);
  const later=await committed.response.text();
  assert.match(later,/visible text/);assert.match(later,/9R_UPSTREAM_INCOMPLETE/);
  assert.doesNotMatch(later,/tool_use|input_json_delta/);
  process.env["9R_TOOL_RECOVERY"]="off";
  assert.equal((await make([frame(start),frame(argument)])).status,502);
  process.env['9R_TOOL_INTEGRITY']='0';
  assert.equal((await make([frame(start)])).success,true);
})().catch(error=>{console.error(error);process.exitCode=1});
}
'''
    run_js(tmp_path, script)
