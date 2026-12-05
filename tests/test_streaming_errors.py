"""Synthetic SSE regressions; no credentials or provider requests."""
import json
from pathlib import Path

import pytest

import engine
from test_catalog_05123 import catalog, run_js


def test_peek_rejects_empty_deltas_and_early_errors(catalog, tmp_path):
    replacement = catalog["empty-stream-fallback"].replace
    peek = replacement.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, "const peek=" + peek + r''';
const enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const guard=setTimeout(()=>{throw new Error('peek test timed out')},5000);
const failure={type:'content_block_delta',delta:{type:'text_delta',text:'[Error] Upstream HTTP/2 stream failed'}};
const empty=[
  {type:'content_block_delta',delta:{type:'text_delta',text:''}},
  {type:'content_block_delta',delta:{type:'thinking_delta',thinking:''}},
  {type:'content_block_delta',delta:{type:'signature_delta',signature:''}},
  {type:'content_block_delta',delta:{type:'input_json_delta',partial_json:''}},
  {type:'content_block_start',content_block:{type:'thinking',thinking:''}},
  {choices:[{delta:{content:''}}]},
  {type:'response.output_text.delta',delta:''}
];
async function reject(parts,reason){
  let i=0,cancelled=false;
  const result=await peek({getReader:()=>({
    read:async()=>i<parts.length?{value:enc.encode(parts[i++]),done:false}:{done:true},
    cancel:async()=>{cancelled=true}
  })},{});
  assert.equal(result.success,false,parts.join(''));
  assert.equal(result.status,502);assert.ok(cancelled);
  assert.match(result.error,reason);
}
(async()=>{
  for(const first of empty){
    await reject([frame(first),frame(failure)],/HTTP\/2/);
    await reject([frame(first)+frame(failure)],/HTTP\/2/);
  }
  const variants=[
    frame(failure),
    'event: content_block_delta\r\ndata: {"type": "content_block_delta",\r\ndata: "delta": {"type": "text_delta", "text": "[Error] Rate limit exceeded"}}\r\n\r\n',
    frame({choices:[{delta:{content:'[Error] Rate limit exceeded'}}]}),
    frame({type:'error',error:{message:'Rate limit exceeded'}}),
    frame({type:'response.failed',response:{error:{message:'Upstream HTTP/2 stream failed'}}}),
    frame({candidates:[{content:{parts:[{text:'[Error] Rate limit exceeded'}]}}]}),
    'event: error\ndata: {"message":"Rate limit exceeded"}\n\n'
  ];
  for(const value of variants){
    await reject([value],/Rate limit|HTTP\/2/);
    await reject([...value],/Rate limit|HTTP\/2/);
  }
  await reject(['data: {"type":"response.created","response":{"parallel_tool_calls":true}}\n\n','data: [DONE]\n\n'],/no content/);
})().catch(error=>{console.error(error);process.exitCode=1}).finally(()=>clearTimeout(guard));
''')


def test_peek_keeps_live_bytes_cancellation_and_late_failure(catalog, tmp_path):
    replacement = catalog["empty-stream-fallback"].replace
    peek = replacement.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, "const peek=" + peek + r''';
const enc=new TextEncoder(),frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const guard=setTimeout(()=>{throw new Error('peek test timed out')},5000);
(async()=>{
  for(const first of [
    {type:'content_block_delta',delta:{type:'text_delta',text:'Xin chào'}},
    {type:'content_block_delta',delta:{type:'thinking_delta',thinking:'reasoning'}},
    {type:'content_block_delta',delta:{type:'signature_delta',signature:'signature'}},
    {type:'content_block_delta',delta:{type:'input_json_delta',partial_json:'{}'}},
    {type:'content_block_start',content_block:{type:'tool_use',id:'call_1',name:'ping',input:{}}},
    {type:'response.output_item.added',item:{type:'function_call',name:'ping'}},
    {type:'response.output_item.done',item:{type:'message',content:[{type:'output_text',text:'completed text'}]}},
    {type:'response.output_item.done',item:{type:'function_call',name:'ping',arguments:'{}'}},
    {choices:[{delta:{reasoning_content:'reasoning'}}]},
    {choices:[{delta:{content:[{type:'text',text:'Hi'}]}}]},
    {candidates:[{content:{parts:[{text:'reasoning',thought:true}]}}]},
    {candidates:[{content:{parts:[{functionCall:{name:'ping',args:{}}}]}}]},
    {choices:[{delta:{tool_calls:[{index:0,function:{name:'ping',arguments:''}}]}}]},
    {type:'content_block_delta',delta:{type:'text_delta',text:'[Error] upstream incomplete: max_output_tokens'}}
  ]){
    const bytes=enc.encode(frame(first)),parts=Array.from(bytes,byte=>new Uint8Array([byte]));
    let i=0,cancelled=false;
    const result=await peek({getReader:()=>({
      read:async()=>i<parts.length?{done:false,value:parts[i++]}:new Promise(()=>{}),
      cancel:async reason=>{cancelled=reason}
    })},{'x-fixture':'preserved'});
    assert.ok(result.success,'valid content must return without EOF');
    assert.equal(result.response.headers.get('x-fixture'),'preserved');
    const reader=result.response.body.getReader(),out=[];
    let size=0;
    while(size<bytes.length){const value=(await reader.read()).value;out.push(value);size+=value.length}
    assert.deepEqual(Buffer.concat(out),Buffer.from(bytes));
    await reader.cancel('client stopped');assert.equal(cancelled,'client stopped');
  }
  const completedItem=frame({type:'response.output_item.done',item:{type:'message',content:[{type:'output_text',text:'Hello'}]}});
  let doneIndex=0;
  const completed=await peek({getReader:()=>({read:async()=>doneIndex++===0?{value:enc.encode(completedItem)}:doneIndex===2?{value:enc.encode(frame({type:'response.completed',response:{status:'completed'}}))}:{done:true},cancel:async()=>{}})},{});
  assert.equal(completed.success,true,'completed message item text is content');
  assert.match(await completed.response.text(),/Hello/);
  const first=frame({choices:[{delta:{content:'partial'}}]});
  const late=frame({error:{message:'late transport failure'}});
  let i=0;
  const result=await peek({getReader:()=>({read:async()=>i++===0?{value:enc.encode(first)}:i===2?{value:enc.encode(late)}:{done:true},cancel:async()=>{}})},{});
  assert.equal(await result.response.text(),first+late,'no replay or lost late error');
  i=0;
  const broken=await peek({getReader:()=>({read:async()=>{if(i++===0)return{value:enc.encode(first)};throw new Error('socket lost')},cancel:async()=>{}})},{});
  await assert.rejects(broken.response.text(),/socket lost/);
  await assert.rejects(peek({getReader:()=>({read:async()=>{throw new Error('early socket lost')},cancel:async()=>{}})},{}),/early socket lost/);
})().catch(error=>{console.error(error);process.exitCode=1}).finally(()=>clearTimeout(guard));
''')


def test_combo_empty_thinking_start_is_not_content(catalog, tmp_path):
    patch = catalog["peek-evidence-thinking-content-block-start"]
    run_js(tmp_path, r'''
const k={kz:{CONTENT_BLOCK_START:'content_block_start'}},j={R4:{TOOL_USE:'tool_use',TEXT:'text',THINKING:'thinking'}};
const p=value=>typeof value==='string'&&value.length>0;
function evidence(a){let b=false;if(false){}''' + patch.replace + r'''return b}
assert.equal(evidence({type:'content_block_start',content_block:{type:'thinking',thinking:''}}),false);
assert.equal(evidence({type:'content_block_start',content_block:{type:'thinking',thinking:'reasoning'}}),true);
assert.equal(evidence({type:'content_block_start',content_block:{type:'tool_use',input:{}}}),true);
''')


def test_usage_missing_is_unknown_but_explicit_zero_and_cache_are_preserved(catalog, tmp_path):
    run_js(tmp_path, r'''
const f={_6:a=>a};
''' + catalog["log-done-format"].replace + r'''
for(const usage of [null,undefined,{},[],{prompt_tokens:12},{completion_tokens:3}]){
  const line=k({usage,latency:{total:42,ttft:7}});
  assert.match(line,/USAGE unknown/);assert.doesNotMatch(line,/NEW 0.*OUT 0/);
  assert.match(line,/42ms.*TTFT 7ms/);
}
assert.match(k({usage:{prompt_tokens:0,completion_tokens:0}}),/NEW 0.*OUT 0/);
assert.match(k({usage:{input_tokens:10,output_tokens:2}}),/NEW 10.*OUT 2/);
assert.match(k({usage:{prompt_tokens:100,completion_tokens:2,cached_tokens:60,cache_creation_input_tokens:10}}),/NEW 30.*CACHE.*60.*10.*CTX 100.*OUT 2/);
''')


@pytest.mark.parametrize("starting_state", ["clean", "prior-release", "interim", "interim-crlf", "previous", "first_content", "progress"])
def test_stream_payload_upgrade_is_idempotent_and_reversible(catalog, tmp_path, monkeypatch, starting_state):
    previous = json.loads((Path(__file__).parent / "fixtures" / "streaming_05123.json").read_text(encoding="utf-8"))
    patches = [catalog[pid] for pid in ("empty-stream-fallback", "log-done-format", "peek-evidence-thinking-content-block-start")]
    parts = []
    for key, patch in zip(("peek", "usage", "thinking"), patches):
        if starting_state == "prior-release":
            value = previous[key]
        elif starting_state in ("previous", "first_content", "progress"):
            value = previous["peek_" + starting_state] if key == "peek" else patch.replace
        elif starting_state == "interim":
            value = previous["peek_interim"] if key == "peek" else patch.replace
        else:
            value = patch.find
        if key == "peek":
            value = "async function handler(){" + value + "}"
        elif key == "thinking":
            value = "function evidence(a){let b=false;if(false){}" + value + "return b}"
        parts.append(value)
    original = "\n".join(parts)
    build = tmp_path / "build"
    build.mkdir()
    chunk = build / "stream.js"
    chunk.write_text(original, encoding="utf-8")
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    engine.apply(build, patches)
    applied = chunk.read_text(encoding="utf-8")
    assert all(state.state == "applied" for state in engine.scan(build, patches))
    assert engine.apply(build, patches) == []
    engine.revert(build, patches, None)
    assert all(state.state == "clean" for state in engine.scan(build, patches))
    engine.apply(build, patches)
    assert chunk.read_text(encoding="utf-8") == applied
    if starting_state != "clean":
        assert applied != original


def test_combo_retries_only_before_content_and_logs_commit(catalog, tmp_path):
    source = (Path(__file__).parent / "fixtures" / "combo_05123.js").read_text(encoding="utf-8")
    log_patch = catalog.get("log-combo-stream-committed")
    if log_patch:
        source = source.replace(log_patch.find, log_patch.replace)
    replacement = catalog["empty-stream-fallback"].replace
    peek = replacement.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, "const peek=" + peek + ";\n" + source + r'''
const n={Cf:1000},i={JA:new Set()},k={},j={},B=new Map(),e={},v={};
const d={hk:status=>({shouldFallback:status===502,cooldownMs:0})};
const g={Xh:model=>({provider:model.split('/')[0]})};
const frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const early=frame({choices:[{delta:{content:''}}]})+frame({choices:[{delta:{content:'[Error] Upstream HTTP/2 stream failed'}}]});
const good=frame({choices:[{delta:{content:'OK'}}]})+'data: [DONE]\n\n';
const late=frame({choices:[{delta:{content:'partial'}}]})+frame({error:{message:'late transport failure'}});
async function run(streams){
  const calls=[],logs=[];
  const response=await G({body:{},models:['one/first','two/second'],comboStrategy:'fallback',autoSwitch:false,
    log:{info:(scope,message)=>logs.push(message),warn:()=>{}},handleSingleModel:async(body,model)=>{
      calls.push(model);assert.ok(calls.length<=streams.length,'unexpected replay after content');
      const reader=new Response(streams[calls.length-1]).body;
      return (await peek(reader,{'content-type':'text/event-stream'})).response;
    }});
  return {response,calls,logs};
}
(async()=>{
  const retried=await run([early,good]);
  assert.deepEqual(retried.calls,['one/first','two/second']);
  assert.equal(await retried.response.text(),good);
  assert.ok(retried.logs.some(line=>line.includes('stream committed')),'first content is not success');
  assert.ok(!retried.logs.some(line=>line.includes('succeeded')));
  const committed=await run([late]);
  assert.equal(await committed.response.text(),late);
  assert.deepEqual(committed.calls,['one/first']);
})().catch(error=>{console.error(error);process.exitCode=1});
''')
