"""Exercise the bundle's actual combo order and stream peek, without contacting providers."""
from pathlib import Path

from test_catalog_05123 import catalog, run_js


def test_subagent_affinity_keeps_tool_turns_and_fallback_local(catalog, tmp_path):
    source = (Path(__file__).parent / 'fixtures' / 'combo_05123.js').read_text(encoding='utf-8')
    for patch in catalog.values():
        if patch.group == 'combo-subagent-affinity' or patch.id in {
            'log-combo-drop-succeeded', 'log-combo-stream-committed', 'combo-stop-client-cancel',
        }:
            assert source.count(patch.find) == 1, patch.id
            source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, source + r'''
const C=new Map(),d={hk:()=>({shouldFallback:true,requestScoped:true})},h={Xh:()=>({provider:'fixture'})};
const o={Cf:1000},j={JA:new Set()},l={PV:'response.',eI:{OUTPUT_TEXT_DELTA:'response.output_text.delta'}};
const logs=[],log={info:(...args)=>logs.push(args),warn:(...args)=>logs.push(args)};
const [A,B2]=['one/a','two/b'], models=[A,B2];
const task={type:'agent_message',content:[{type:'input_text',text:'Message Type: NEW_TASK\nPayload:\n'},
    {type:'encrypted_content',encrypted_content:'gAAAA_PRIVATE_TASK_XXXXXXXXXXXXXXXXXXXX'}]};
const root={prompt_cache_key:'private-root',client_metadata:{'x-codex-turn-metadata':JSON.stringify({thread_id:'root-thread'})},input:[{type:'message',role:'user',content:'private prompt'}]};
const child={prompt_cache_key:'private-child',client_metadata:{'x-codex-parent-thread-id':'root-thread','x-codex-turn-metadata':JSON.stringify({thread_id:'child-thread',parent_thread_id:'root-thread'})},input:[task]};
const tool={...child,input:[task,{type:'function_call_output',call_id:'1',output:'private tool output'}]};
const ok=()=>Response.json({choices:[{message:{content:'ok'}}]});
const sse=()=>new Response('data: {"type":"response.output_text.delta","delta":"ok"}\n\n',{headers:{'content-type':'text/event-stream'}});
const fail=()=>Response.json({error:{message:'invalid_encrypted_content'}},{status:400});
let now=5000; Date.now=()=>now;
async function run(comboName,body,expected,replies=[ok],options={}){
  const calls=[],snapshot=JSON.stringify(body);
  const res=await H({body,comboName,models,comboStrategy:'round-robin',autoSwitch:false,log,...options,
    handleSingleModel:async(payload,model)=>{calls.push([model,JSON.stringify(payload)]);return replies[calls.length-1]()}});
  await res.text();assert.deepEqual(calls,expected.map(model=>[model,snapshot]),comboName);
  assert.equal(JSON.stringify(body),snapshot);assert.deepEqual(models,[A,B2]);
}
(async()=>{
  delete process.env['9R_SUBAGENT_AFFINITY'];delete process.env['9R_SUBAGENT_AFFINITY_TTL_MS'];
  await run('main',root,[A],[sse]);
  await run('main',child,[A]);
  await run('main',tool,[A]);
  await run('main',{...root,client_metadata:{},prompt_cache_key:'independent'},[B2]);
  await run('main',tool,[A,B2],[fail,ok]);
  await run('main',tool,[B2]); // updated only the child
  await run('main',{...child,client_metadata:{'x-codex-parent-thread-id':'root-thread'},prompt_cache_key:'sibling'},[A]);
  await run('main',tool,[B2,A],[fail,fail]);
  await run('main',tool,[B2]); // no pin to a failed candidate
  await run('main',child,[A], [ok],{models:[A]});
  const turn=values=>({'x-codex-turn-metadata':JSON.stringify(values)});
  await run('nested',{...root,client_metadata:turn({thread_id:'root-t'})},[A]);
  await run('nested',{input:[task],client_metadata:turn({thread_id:'child-t',parent_thread_id:'root-t'})},[A]);
  await run('nested',{input:[task],client_metadata:turn({thread_id:'child-t'})},[A]);
  await run('nested',{input:[task],client_metadata:{'x-codex-turn-metadata':'{bad'}},[B2]);
  await run('isolated',{},[A]);await run('isolated',child,[B2]);
  await run('expired',root,[A]);process.env['9R_SUBAGENT_AFFINITY_TTL_MS']='1000';now+=1001;
  await run('expired',child,[B2]);
  await run('off',root,[A]);process.env['9R_SUBAGENT_AFFINITY']='off';await run('off',child,[B2]);
  delete process.env['9R_SUBAGENT_AFFINITY'];
  await run('ordinary',root,[A]);await run('ordinary',root,[B2]); // normal traffic still rotates
  await run('ordinary',child,[B2]); // newest committed parent
  await run('ordinary',child,[A], [ok],{comboStrategy:'fallback'});
  assert.ok(logs.some(row=>row[0]==='SUBAGENT'));
  assert.doesNotMatch(JSON.stringify(logs),/private|gAAAA|NEW_TASK\nPayload/i);
})().catch(err=>{console.error(err);process.exit(1)});
''')
