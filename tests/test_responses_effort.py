"""Exercise the translated body at the executor boundary, without provider traffic."""
import subprocess

import app_paths
import engine
from test_reasoning_scope import _JD


def test_responses_effort_at_executor_boundary():
    patches = engine.load_patches(engine.PATCHES_FILE)
    source = 'let bg=(0,u.getExecutor)(aD),bh=(0,t.uw)(aE,aD,Y,!0),bi=()=>bh?.finish();'
    for p in patches:
        if p.id in ('max-tokens-floor', 'responses-effort-normalize'):
            assert source.count(p.find) == 1
            source = source.replace(p.find, p.replace)
    script = '''
const assert=require('node:assert/strict'),e={jD:''' + _JD + '''};
const u={getExecutor:()=>({})},t={uw:()=>null},Y=null,aE='gpt-6.3-astra';
function run(aw,apiType='responses',aD='openai-compatible-responses-test'){
 const c={providerSpecificData:{apiType}};
 ''' + source + '''
 return aw;
}
const body={reasoning_effort:'high',input:[],stream:true,tools:[{type:'function',name:'lookup'}]};
const out=run(body);
assert.equal('reasoning_effort' in out,false,'flat effort leaked to Responses');
assert.deepEqual(out.reasoning,{effort:'high'});
assert.equal(body.reasoning_effort,'high');
assert.equal(out.tools,body.tools);
assert.deepEqual(run({...body,reasoning:{summary:'auto',effort:'medium'}}).reasoning,{summary:'auto',effort:'medium'});
assert.deepEqual(run({...body,reasoning:{summary:'auto'},reasoning_effort:'max'}).reasoning,{summary:'auto',effort:'xhigh'});
assert.deepEqual(run(out),out);
assert.equal(run({...body},'chat').reasoning,undefined);
assert.equal(run({...body},'responses','codex').reasoning_effort,'high');
'''
    subprocess.run([app_paths.which_on_path('node')], input=script, text=True, check=True, timeout=15)
