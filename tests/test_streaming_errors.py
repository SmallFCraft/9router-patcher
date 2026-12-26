"""Synthetic SSE regressions; no credentials or provider requests."""
from pathlib import Path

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


def test_buffered_error_wins_over_content_in_the_same_read(catalog, tmp_path):
    peek = catalog["empty-stream-fallback"].replace.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, "const peek=" + peek + r''';
const frame=value=>'data: '+JSON.stringify(value)+'\n\n',enc=new TextEncoder();
const text=frame({choices:[{delta:{content:'buffered partial output'}}]});
const failed=frame({type:'response.failed',response:{error:{message:'Upstream request failed'}}});
const converted=frame({choices:[{delta:{content:'[Error] Upstream request failed'},finish_reason:'stop'}]});
async function run(parts){let index=0,cancelled=false;
  const result=await peek({getReader:()=>({read:async()=>index<parts.length?
    {value:enc.encode(parts[index++]),done:false}:{done:true},cancel:async()=>{cancelled=true}})},{});
  return {result,cancelled};
}
(async()=>{
  for(const failure of [failed,converted])for(const parts of [[text,failure],[text+failure],[text+failure+'data: [DONE]\n\n']]){
    const {result,cancelled}=await run(parts);
    assert.equal(result.success,false,'buffered output followed by an error must never commit');
    assert.equal(result.status,502);assert.equal(result.error,'upstream stream failed: Upstream request failed');
    assert.equal(cancelled,true);
  }
  const stop=frame({choices:[{delta:{},finish_reason:'stop'}]});
  for(const parts of [[text,stop],[text+stop]]){
    const {result}=await run(parts);assert.equal(result.success,true);
    assert.equal(await result.response.text(),parts.join(''));
  }
})().catch(error=>{console.error(error);process.exitCode=1});
''', commit_bytes="16384")


def test_responses_error_metadata_survives_conversion_and_peek(catalog, tmp_path):
    converter = catalog["responses-incomplete-as-error"].replace
    peek = catalog["empty-stream-fallback"].replace.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, "'use strict';const peek=" + peek + ";function convert(c,d,b={}){"
           "const g={c:({promptTokens,completionTokens,totalTokens,cachedTokens})=>({prompt_tokens:promptTokens,"
           "completion_tokens:completionTokens,total_tokens:totalTokens,prompt_tokens_details:{cached_tokens:cachedTokens}})},"
           "f={k:(meta,delta,finish)=>({choices:[{delta,finish_reason:finish}]})},"
           "k={rP:'fixture',bC:{STOP:'stop'}};" + converter + r'''return null;}
const frame=value=>'data: '+JSON.stringify(value)+'\n\n';
(async()=>{
  for(const type of ['error','response.failed'])for(const [error,status,code,message] of [
    [{message:'Upstream request failed',status:429,code:'rate_limit_exceeded'},429,'rate_limit_exceeded','Upstream request failed'],
    [{message:'Invalid request',status_code:400,code:'invalid_encrypted_content'},400,'invalid_encrypted_content','Invalid request'],
    [{message:'Upstream request failed',status:503,code:'server_error'},503,'server_error','Upstream request failed'],
    [{message:'Upstream request failed'},502,undefined,'Upstream request failed'],
    [{message:'Upstream request failed',status:200},502,undefined,'Upstream request failed'],
    [{message:'',status:429,code:'rate_limit_exceeded'},429,'rate_limit_exceeded',null]
  ]){
    const value=convert(type,type==='error'?{error}:{response:{error}});
    const result=await peek(new Response(frame(value)).body,{});
    assert.equal(result.success,false);assert.equal(result.status,status,JSON.stringify(error));
    assert.equal(result.code,code);
    if(message)assert.equal(result.error,(code==='invalid_encrypted_content'?'upstream ':'upstream stream failed: ')+message);
    else assert.match(result.error,/rate_limit_exceeded/,'message-less errors keep the JSON fallback');
    assert.doesNotMatch(result.error,/\[9r-(?:status|code)=/,'internal tags are not user-facing');
  }
  const state={finishReasonSent:true};
  assert.equal(convert('response.failed',{response:{error:{message:'ignored'}}},state),null);
  const event={response:{incomplete_details:{reason:'max_output_tokens'},usage:{
    input_tokens:14,output_tokens:6,input_tokens_details:{cached_tokens:4},output_tokens_details:{reasoning_tokens:5}}}};
  const session={},incomplete=convert('response.incomplete',event,session);
  assert.equal(incomplete.choices[0].finish_reason,'length');
  assert.deepEqual(incomplete.choices[0].delta,{});
  assert.equal(incomplete.usage.total_tokens,20);assert.equal(incomplete.usage.prompt_tokens_details.cached_tokens,4);
  assert.equal(incomplete.usage.completion_tokens_details.reasoning_tokens,5);
  assert.equal(convert('response.incomplete',event,session),null);
  const thinking=frame({choices:[{delta:{reasoning_content:'not visible'}}]});
  const run=stream=>peek(new Response(stream).body,{},{responses:true});
  for(const end of [incomplete,{type:'response.incomplete',...event},{type:'message_delta',delta:{stop_reason:'max_tokens'}}]){
    for(const prefix of ['',thinking]){
      const result=await run(prefix+frame(end));
      assert.equal(result.success,false);assert.equal(result.code,'9R_UPSTREAM_INCOMPLETE');
      assert.equal(result.status,502);assert.match(result.error,/^upstream incomplete: .*max_output_tokens/);
    }
    for(const delta of [{content:'partial'},{tool_calls:[{id:'call_1',function:{name:'once'}}]}]){
      const stream=frame({choices:[{delta}]})+frame(end);
      const result=await run(stream);
      assert.equal(result.success,true);assert.equal(await result.response.text(),stream);
    }
  }
})().catch(error=>{console.error(error);process.exitCode=1});
''', commit_bytes="16384")


def test_combo_empty_thinking_start_is_not_content(catalog, tmp_path):
    patch = catalog["peek-evidence-thinking-content-block-start"]
    run_js(tmp_path, r'''
const l={kz:{CONTENT_BLOCK_START:'content_block_start'}},k={R4:{TOOL_USE:'tool_use',TEXT:'text',THINKING:'thinking'}};
const q=value=>typeof value==='string'&&value.length>0;
function evidence(a){let b=false;if(false){}''' + patch.replace + r'''return b}
assert.equal(evidence({type:'content_block_start',content_block:{type:'thinking',thinking:''}}),false);
assert.equal(evidence({type:'content_block_start',content_block:{type:'thinking',thinking:'reasoning'}}),true);
assert.equal(evidence({type:'content_block_start',content_block:{type:'tool_use',input:{}}}),true);
''')


def test_usage_real_beats_estimated_but_real_frames_still_max_merge(catalog, tmp_path):
    """Beeknoee 2026-12-22 live: finish frame had no usage, 9router injected estimate 7827,
    then provider sent usage 4680; _L max-merged to 7827 and DONE/usageHistory stored it.
    Real provider usage must replace an estimate; two real frames keep max-merge."""
    merge = catalog["usage-real-beats-estimated"].replace
    run_js(tmp_path, "const merge=(()=>{" + merge + ";return m})();\n" + r'''
const estimate={prompt_tokens:7827,completion_tokens:1,total_tokens:7828,estimated:true};
const provider={prompt_tokens:4680,completion_tokens:5,total_tokens:4685,cached_tokens:0,
  prompt_tokens_details:{cached_tokens:0},completion_tokens_details:{reasoning_tokens:0}};
assert.deepEqual(merge(estimate,provider),provider,'provider usage replaces the earlier estimate');
assert.deepEqual(merge(provider,estimate),provider,'estimate must not overwrite provider usage');
assert.equal(merge(null,provider),provider);
assert.equal(merge(provider,null),provider);
const first={prompt_tokens:100,completion_tokens:0,cache_read_input_tokens:1000};
const second={completion_tokens:50,total_tokens:50};
const both=merge(first,second);
assert.equal(both.prompt_tokens,100);
assert.equal(both.completion_tokens,50);
assert.equal(both.cache_read_input_tokens,1000);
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


def test_stream_payload_upgrade_is_idempotent_and_reversible(catalog, tmp_path, monkeypatch):
    patches = [catalog[pid] for pid in ("empty-stream-fallback", "log-done-format", "peek-evidence-thinking-content-block-start")]
    parts = []
    for key, patch in zip(("peek", "usage", "thinking"), patches):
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
    assert applied != original
    assert all(state.state == "applied" for state in engine.scan(build, patches))
    assert engine.apply(build, patches) == []
    engine.revert(build, patches, None)
    assert all(state.state == "clean" for state in engine.scan(build, patches))
    engine.apply(build, patches)
    assert chunk.read_text(encoding="utf-8") == applied


def test_combo_retries_only_before_content_and_logs_commit(catalog, tmp_path):
    source = (Path(__file__).parent / "fixtures" / "combo_05123.js").read_text(encoding="utf-8")
    log_patch = catalog.get("log-combo-stream-committed")
    if log_patch:
        source = source.replace(log_patch.find, log_patch.replace)
    replacement = catalog["empty-stream-fallback"].replace
    peek = replacement.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, "const peek=" + peek + ";\n" + source + r'''
const o={Cf:1000},j={JA:new Set()},l={},k={},C=new Map(),f={},w={};
const d={hk:status=>({shouldFallback:status===502,cooldownMs:0})};
const h={Xh:model=>({provider:model.split('/')[0]})};
const frame=value=>'data: '+JSON.stringify(value)+'\n\n';
const early=frame({choices:[{delta:{content:''}}]})+frame({choices:[{delta:{content:'[Error] Upstream HTTP/2 stream failed'}}]});
const good=frame({choices:[{delta:{content:'OK'}}]})+'data: [DONE]\n\n';
const late=frame({choices:[{delta:{content:'partial'}}]})+frame({error:{message:'late transport failure'}});
async function run(streams){
  const calls=[],logs=[];
  const response=await H({body:{},models:['one/first','two/second'],comboStrategy:'fallback',autoSwitch:false,
    log:{info:(scope,message)=>logs.push(message),warn:()=>{}},handleSingleModel:async(body,model)=>{
      calls.push(model);assert.ok(calls.length<=streams.length,'unexpected replay after content');
      const parts=streams[calls.length-1];
      const reader=Array.isArray(parts)?new ReadableStream({start(c){for(const part of parts)c.enqueue(new TextEncoder().encode(part));c.close()}}):new Response(parts).body;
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
  const committed=await run([[frame({choices:[{delta:{content:'partial'}}]}),frame({error:{message:'late transport failure'}})]]);
  assert.equal(await committed.response.text(),late);
  assert.deepEqual(committed.calls,['one/first']);
})().catch(error=>{console.error(error);process.exitCode=1});
''')

def test_usage_client_keeps_cache_in_stream_and_nonstream(catalog, tmp_path):
    """ZCode (OpenAI client) saw inputTokens 2304 / cacheRead 0 while router recorded CTX 252848.
    The finish-chunk override replaced converter usage with O9(+2000)+WL(openai) (drops
    cache_read_input_tokens), and message_stop/non-stream paths dropped cache too."""
    stream = catalog["usage-client-keeps-cache"].replace
    msgstop = catalog["usage-client-keeps-cache-msgstop"].replace
    nonstream = catalog["usage-client-keeps-cache-nonstream"].replace
    assert "!a.usage" in stream and "(0,h.B)(" in msgstop and "prompt_tokens_details" in nonstream
    js = r"""
let I={finishReason:"stop",usage:{prompt_tokens:304,completion_tokens:904,cache_read_input_tokens:252544}};
const i={Gh:u=>!!u&&(u.prompt_tokens>0||u.input_tokens>0),O9:u=>({...u,prompt_tokens:(u.prompt_tokens||0)+2000}),WL:(u,s)=>u,OF:()=>({prompt_tokens:1})};
let z=0,J=1;
const conv={finish_reason:"stop",usage:{prompt_tokens:252848,completion_tokens:904,total_tokens:253752,prompt_tokens_details:{cached_tokens:252544}}};
function apply(a,s){let b="message_delta"===a.type||a.choices?.[0]?.finish_reason;
if(I.finishReason&&b&&!(0,i.Gh)(a.usage)&&J>0){let b=(0,i.OF)(z,J,s);a.usage=(0,i.WL)(b,s),I.usage=b}
""" + stream + r"""
return a}
let a=JSON.parse(JSON.stringify(conv));apply(a,"openai");
assert.deepEqual(a.usage,conv.usage,"converter usage with cached_tokens is not overwritten");
J=0;let empty={choices:[{finish_reason:"stop"}],finish_reason:"stop"};apply(empty,"openai");
assert.equal(empty.usage.prompt_tokens,2304,"missing usage still falls back to O9(I.usage)");
"""
    run_js(tmp_path, js)


def test_passthrough_done_substring_does_not_terminate_and_flush_separates_frames(catalog, tmp_path):
    """2026-12-24 live ZCode/subagent failures:
    1) sse-close-passthrough checked b.indexOf('[DONE]')>=0, terminating any passthrough stream
       (ZCode openai->openai, Claude Code claude->claude, Codex responses->responses) 50ms after
       any chunk whose reasoning/text/tool payload mentioned '[DONE]' -> empty_model_response.
    2) Missing blank line before [DONE] in transform() or flush() (or truncated trailing data:
       in E) glued JSON and [DONE] into one SSE event -> JSONParseError at line 2 column 1."""
    ps = catalog["sse-close-passthrough"]
    fl = catalog.get("sse-flush-passthrough-frame")
    assert fl is not None, "sse-flush-passthrough-frame patch must exist"
    skeleton = (
        '"use strict";\n'
        'function makeStream(t="openai-compatible-test",onDone=()=>{}){'
        'let E="",G=new Map,H=new TextDecoder("utf-8",{fatal:!1}),n=new TextEncoder,'
        'M=null,T=!1,b="p",p="p",u=null,X=onDone;'
        'return new TransformStream({'
        'transform(a,f){M||(M=Date.now());let h=H.decode(a,{stream:!0});E+=h;'
        'let r=E.split("\\n");for(let a of(E=r.pop()||"",r)){let h=a.trim();'
        'if(b===p){let b,c=!1,d=!1;'
        'if(h.startsWith("data:")&&"[DONE]"===h.slice(5).trim()&&(T=!0),'
        'h.startsWith("data:")&&"[DONE]"!==h.slice(5).trim()){try{JSON.parse(h.slice(5).trim())}catch{continue}}'
        'c||(b=a.startsWith("data:")&&!a.startsWith("data: ")?"data: "+a.slice(5)+"\\n":a+"\\n"),'
        + ps.find +
        '}},'
        'flush(a){let f=H.decode();if(f&&(E+=f),b===p){let b=E.trim();'
        'if(!(b.startsWith("data:")&&"[DONE]"===b.slice(5).trim())&&E){let b=E;'
        + fl.find +
        'u?.appendConvertedChunk?.(b),a.enqueue(n.encode(b))}X();return}}'
        '})}\n'
    )
    assert skeleton.count(ps.find) == 1 and skeleton.count(fl.find) == 1
    patched = skeleton.replace(ps.find, ps.replace).replace(fl.find, fl.replace)
    run_js(tmp_path, patched + r'''
const enc=new TextEncoder(),dec=new TextDecoder(),sleep=ms=>new Promise(r=>setTimeout(r,ms));
function parseSseStrict(raw){
  const events=[];let ev,data=[];
  for(const line of raw.split(/\r\n|\n|\r/)){
    if(line===""){
      if(data.length){events.push({event:ev,data:data.join("\n")});ev=undefined;data=[]}
      continue;
    }
    if(line.startsWith("data:")){let v=line.slice(5);if(v.startsWith(" "))v=v.slice(1);data.push(v)}
    else if(line.startsWith("event:")){let v=line.slice(6);if(v.startsWith(" "))v=v.slice(1);ev=v}
  }
  assert.equal(data.length,0,"trailing un-dispatched SSE data lines: "+JSON.stringify(data));
  return events.map(e=>({...e,json:e.data==="[DONE]"?null:JSON.parse(e.data)}));
}
async function feed(steps,keepOpen=false,provider="openai-compatible-test"){
  const rs=new ReadableStream({async start(c){for(const s of steps){if(s.wait)await sleep(s.wait);try{c.enqueue(enc.encode(s.text))}catch{break}}if(!keepOpen){try{c.close()}catch{}}}});
  const rd=rs.pipeThrough(makeStream(provider)).getReader();
  let out="";
  const guard=setTimeout(()=>{throw Error("stream hung")},1200);
  try{for(;;){const {done,value}=await rd.read();if(done)break;out+=dec.decode(value,{stream:!0})}out+=dec.decode()}finally{clearTimeout(guard)}
  return out;
}
(async()=>{
  const c1={id:"chatcmpl-1",object:"chat.completion.chunk",created:1,model:"m",choices:[{index:0,delta:{role:"assistant",reasoning_content:"error: ... [DONE]."},finish_reason:null}]};
  const c2={id:"chatcmpl-1",object:"chat.completion.chunk",created:1,model:"m",choices:[{index:0,delta:{content:"real answer"},finish_reason:"stop"}]};
  const oa=await feed([{text:"data: "+JSON.stringify(c1)+"\n\n"},{wait:90,text:"data: "+JSON.stringify(c2)+"\n\ndata: [DONE]\n\n"}]);
  const oaEv=parseSseStrict(oa);
  assert.equal(oaEv.length,3);assert.equal(oaEv[1].json.choices[0].delta.content,"real answer");assert.equal(oaEv[2].data,"[DONE]");

  const cl=await feed([
    {text:'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"checking [DONE] sentinel"}}\n\n'},
    {wait:90,text:'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"claude ok"}}\n\nevent: message_stop\ndata: {"type":"message_stop"}\n\n'},
  ]);
  const clEv=parseSseStrict(cl);
  assert.equal(clEv[0].event,"content_block_delta");assert.equal(clEv[1].json.delta.text,"claude ok");assert.equal(clEv[2].event,"message_stop");

  const rp=await feed([
    {text:'event: response.reasoning_text.delta\ndata: {"type":"response.reasoning_text.delta","delta":"mention [DONE]"}\n\n'},
    {wait:90,text:'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"codex ok"}\n\nevent: response.completed\ndata: {"type":"response.completed","response":{"status":"completed"}}\n\n'},
  ]);
  const rpEv=parseSseStrict(rp);
  assert.equal(rpEv[1].json.delta,"codex ok");assert.equal(rpEv[2].event,"response.completed");

  const topTe={choices:[{delta:{reasoning_content:"top te"},finish_reason:null,index:0,logprobs:null}],created:1798095178,id:"chatcmpl-8cb7",model:"deepseek/deepseek-v4.1-flash-1214-free",object:"chat.completion.chunk"};
  const eofNoBlank=await feed([{text:"data: "+JSON.stringify(topTe)+"\n"}]);
  const eofEv=parseSseStrict(eofNoBlank);
  assert.equal(eofEv.length,2);assert.equal(eofEv[0].json.choices[0].delta.reasoning_content,"top te");assert.equal(eofEv[1].data,"[DONE]");

  const noBlankBeforeDone=await feed([{text:"data: "+JSON.stringify(topTe)+"\ndata: [DONE]\n\n"}]);
  const nbEv=parseSseStrict(noBlankBeforeDone);
  assert.equal(nbEv.length,2);assert.equal(nbEv[0].json.choices[0].delta.reasoning_content,"top te");assert.equal(nbEv[1].data,"[DONE]");

  const trunc=await feed([{text:"data: "+JSON.stringify(topTe)+'\n\ndata: {"choices":[{"delta":{"content":"cut'}]);
  const trEv=parseSseStrict(trunc);
  assert.equal(trEv.length,2);assert.equal(trEv[1].data,"[DONE]");

  const eofData=await feed([{text:"data: "+JSON.stringify(c1)+"\ndata: "+JSON.stringify(c2)}]);
  const edEv=parseSseStrict(eofData);
  assert.equal(edEv.length,3);assert.equal(edEv[1].json.choices[0].delta.content,"real answer");assert.equal(edEv[2].data,"[DONE]");

  const clEof=await feed([{text:'event: message_stop\ndata: {"type":"message_stop"}'}]);
  const clEofEv=parseSseStrict(clEof);
  assert.equal(clEofEv[0].event,"message_stop");assert.equal(clEofEv[0].json.type,"message_stop");assert.equal(clEofEv[1].data,"[DONE]");

  const normal="data: "+JSON.stringify(c2)+"\n\ndata: [DONE]\n\n";
  assert.equal(await feed([{text:normal}]),normal);

  const hung=await feed([{text:"data: "+JSON.stringify(c2)+"\n\ndata: [DONE]\n"}],true);
  assert.equal(hung,normal);
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_thinking_only_premature_eof_fails_while_real_finish_commits(catalog, tmp_path):
    """Inside the 16 KB commit window, a stream that ends cleanly after ONLY reasoning/thinking
    with no text, no tool call, and no real upstream finish event must fail (502) so the combo
    rotates instead of handing empty_model_response to ZCode/Claude Code/Codex. Real finish
    events (length/max_tokens/completed/MAX_TOKENS) and >=16 KB live thinking still commit."""
    peek = catalog["empty-stream-fallback"].replace.split("let $pk=", 1)[1].rsplit(";return await $pk(", 1)[0]
    run_js(tmp_path, '"use strict";\nconst peek=' + peek + r''';
const enc=new TextEncoder(),frame=v=>'data: '+JSON.stringify(v)+'\n\n';
async function run(parts){
  let i=0;
  return peek({getReader:()=>({
    read:async()=>i<parts.length?{done:false,value:enc.encode(parts[i++])}:{done:true},
    cancel:async()=>{}
  })},{});
}
(async()=>{
  const oaThink=frame({choices:[{delta:{reasoning_content:'hmm let me check'},finish_reason:null}]});
  const clThink=frame({type:'content_block_delta',delta:{type:'thinking_delta',thinking:'hmm'}});
  const rpThink=frame({type:'response.reasoning_text.delta',delta:'hmm'});
  for(const parts of [
    [oaThink],
    [oaThink,'data: [DONE]\n\n'],
    [oaThink+'data: [DONE]\n\n'],
    [clThink],
    [rpThink],
  ]){
    const r=await run(parts);
    assert.equal(r.success,false,'truncated thinking-only stream must fail: '+JSON.stringify(parts));
    assert.equal(r.status,502);
    assert.match(r.error,/reasoning without output/i);
  }
  for(const parts of [
    [oaThink,frame({choices:[{delta:{},finish_reason:'length'}]}),'data: [DONE]\n\n'],
    [clThink,frame({type:'message_delta',delta:{stop_reason:'max_tokens'}}),frame({type:'message_stop'})],
    [rpThink,frame({type:'response.completed',response:{status:'completed'}})],
    [frame({candidates:[{content:{parts:[{text:'thought',thought:true}]},finishReason:'MAX_TOKENS'}]})],
    [frame({choices:[{delta:{reasoning_content:'x'.repeat(17000)},finish_reason:null}]})],
  ]){
    const r=await run(parts);
    assert.equal(r.success,true,'valid finish or >=16KB thinking must commit: '+JSON.stringify(parts).slice(0,90));
  }
})().catch(e=>{console.error(e);process.exitCode=1});
''', commit_bytes=None)

