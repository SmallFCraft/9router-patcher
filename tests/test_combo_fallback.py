"""Run the real recover classifier and combo loop without provider calls."""
import json
from pathlib import Path

import engine
from test_catalog_05123 import catalog, run_js


def test_combo_content_blocked_tries_next_candidate_without_rewriting(catalog, tmp_path, monkeypatch):
    fixtures = Path(__file__).parent / "fixtures"
    original = json.loads((fixtures / "recover_05123.json").read_text(encoding="utf-8"))["clean"]
    build = tmp_path / "clean"
    build.mkdir()
    chunk = build / "classifier.js"
    chunk.write_text(original, encoding="utf-8")
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    patches = [catalog["service-error-fast-recover"], catalog["4xx-rotate-instead-of-abort"]]
    engine.apply(build, patches)
    classifier = chunk.read_text(encoding="utf-8")
    combo = (fixtures / "combo_05123.js").read_text(encoding="utf-8")
    run_js(tmp_path, 'const classifierSource=' + json.dumps(classifier) + ';\n' + combo + r'''
const o={Cf:500},j={JA:new Set()},l={},k={},C=new Map();
const classify=Function('d','e',classifierSource+';return f')({t2:[],EQ:{maxLevel:15},wf:30000},()=>2000);
const d={hk:classify};
assert.deepEqual(classify(400,'content-blocked'),{shouldFallback:true,cooldownMs:5000});
const h={Xh:model=>({provider:model.split('/')[0]})};
const f={},w={},log={info:()=>{},warn:()=>{}};
const body={messages:[{role:'user',content:'fixture question'},
  {role:'assistant',tool_calls:[{id:'call_1',type:'function',function:{name:'read_item',arguments:'{}'}}]},
  {role:'tool',tool_call_id:'call_1',content:'fixture result'}],
  tools:[{type:'function',function:{name:'read_item',parameters:{type:'object',properties:{}}}}]};
const before=JSON.stringify(body);
const failure=(status,message)=>new Response(JSON.stringify({error:{message}}),{
  status,headers:{'Content-Type':'application/json','x-fixture-error':'preserved'}});
const success=()=>new Response(JSON.stringify({choices:[{message:{role:'assistant',content:'OK'},finish_reason:'stop'}]}),{
  headers:{'Content-Type':'application/json'}});
async function run(responses,models=['ar/first','other/second','third/last'],strategy='fallback'){
  const calls=[];C.clear();
  const response=await H({body,models,comboStrategy:strategy,comboStickyLimit:2,autoSwitch:false,
    comboName:'fixture-combo',sessionId:'fixture-session',log,handleSingleModel:async(payload,model)=>{
      assert.strictEqual(payload,body);
      assert.equal(JSON.stringify(payload),before);
      calls.push(model);assert.ok(calls.length<=responses.length,'unexpected extra attempt');
      return responses[calls.length-1];
    }});
  assert.equal(JSON.stringify(body),before);
  return {response,calls};
}
(async()=>{
  for(const strategy of ['fallback','round-robin']){
    for(const models of [['ar/first','other/second','third/last'],['one/first','one/second','two/last']]){
      for(const message of ['content-blocked',
        '[400]: {"error":{"code":"content-blocked","message":"content-blocked (request id: fixture)","type":"agent_router_api_error"}}',
        JSON.stringify({error:{code:'session_turn_limit_exceeded',message:'当前会话模型已回复 105 轮，This conversation has reached 105 model turns.',type:'invalid_request_error'}})]){
        const result=await run([failure(400,message),success()],models,strategy);
        assert.equal(result.response.status,200);
        assert.deepEqual(result.calls,models.slice(0,2));
      }
    }
  }
  const first=failure(400,'content-blocked (request id: first)');
  const exhausted=await run([first,failure(400,'content-blocked'),failure(400,'content-blocked')]);
  assert.equal(exhausted.response.status,400);
  assert.equal(exhausted.response.status,first.status);
  assert.deepEqual(exhausted.calls,['ar/first','other/second','third/last']);
  const single=await run([failure(400,'content-blocked')],['ar/only']);
  assert.equal(single.response.status,400);assert.equal(single.calls.length,1);
  // 400/401/402/403 kèm content-blocked đều được phân loại theo message, không có deny-list theo status.
  for(const [status,message] of [[400,'invalid request'],[400,'authentication_error: content-blocked'],
    [401,'content-blocked'],[402,'content-blocked'],[403,'content-blocked']]){
    const result=await run([failure(status,message),failure(status,message),failure(status,message)]);
    assert.equal(result.response.status,status);
    assert.deepEqual(result.calls,['ar/first','other/second','third/last']);
  }
  const stream='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'+
    'data: {"error":{"code":"content-blocked","message":"content-blocked"}}\n\n';
  const committed=await run([new Response(stream,{headers:{'Content-Type':'text/event-stream'}})]);
  assert.equal(await committed.response.text(),stream);assert.equal(committed.calls.length,1);
})().catch(error=>{console.error(error);process.exitCode=1});
''')
    assert engine.apply(build, patches) == []
    assert all(s.state == "applied" for s in engine.scan(build, patches))
    engine.revert(build, patches, patches[0].group)
    engine.apply(build, patches)
    assert chunk.read_text(encoding="utf-8") == classifier
    engine.revert(build, patches, None)
    model_patch = catalog["4xx-rotate-instead-of-abort"]
    expected = original.replace(model_patch.replace, model_patch.find)
    assert chunk.read_text(encoding="utf-8") == expected
