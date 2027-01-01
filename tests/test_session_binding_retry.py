"""Session-binding recovery of the pre-content retry (precontent-retry-once r5), offline — no provider is called.

AgentRouter answers a follow-up that replays the reasoning item it issued itself with 400/409
`session binding invalidated: the model this session is bound to can no longer serve it; restart the task with a
new session id` (code 30013) whenever the request carries no session identifier — every ZCode request through
9router, because ZCode sends only the `x-session-id` header (not forwarded upstream) and no `prompt_cache_key`.
Measured 2027-01-01 20:49–20:53 through UnoRelay and direct; controlled requests the same evening (R1–R5, S1–S3):
the same body is served with a fresh `prompt_cache_key`, a stable id across turns is served and hits the prompt
cache (34,456 of 34,590 input tokens), and another fresh id each turn is served as well.

The wrapper retries once on the same model with a fresh session id, learns the origin, and from then on attaches a
stable id per client session before the first attempt.
"""
import json
from pathlib import Path

import engine
from test_catalog_05123 import catalog, run_js  # noqa: F401


FIXTURE = Path(__file__).parent / "fixtures" / "retry_05123.json"
LEARN_FILE = ("9router-patch", "session-binding-origins.json")
LEARNED = ["https://agentrouter.test"]

PRELUDE = r'''
const fs=require("node:fs"),path=require("node:path"),realSetTimeout=globalThis.setTimeout;
process.env.APPDATA=__APPDATA__;
let calls,bodies,waits,results,locks,logs,controller,abortOnWait=false;
const setTimeout=(fn,ms)=>{waits.push(ms);queueMicrotask(()=>{if(abortOnWait)controller.abort();fn()});return 1};
const clearTimeout=()=>{};
const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const ORIGIN='https://agentrouter.test';
const account={connectionId:'account0',connectionName:'fixture',providerSpecificData:{baseUrl:ORIGIN+'/v1'}};
const j={mA:async()=>({provider:'fixture',model:'model'}),d_:async()=>null};
const f={c1:async(provider,excluded)=>excluded.has(account.connectionId)?null:account,
  vk:async(id,status)=>{locks.push(status);return {shouldFallback:false}},Pt:async()=>{}};
const y={checkAndRefreshToken:async(provider,acc)=>acc,vN:async()=>{}};
const h={mt:async()=>({})},k={wk:async options=>{calls.push(options.connectionId);bodies.push(options.body);return results.shift()||failure()}};
const l={ag:'http://fixture'},m={RG:async()=>null},n={T0:null};
const o={yj:(status,message)=>new Response(message,{status}),wO:(status,message)=>new Response(message,{status})};
const p={h_:()=>null},q={d:()=>new Headers()},u={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}},v={t:()=>null};
const w={info:()=>{},warn:()=>{}},g={XJ:async()=>null,vO:async()=>{}},z={eG:async()=>null};
const x={info:(...a)=>logs.push(a.join(' ')),warn:(...a)=>logs.push(a.join(' '))};
const BINDING='session binding invalidated: the model this session is bound to can no longer serve it; restart the task with a new session id [trace_id=6acd code=30013]';
const body={stream:true,model:'fixture/model',input:[{type:'message',role:'user',content:[{type:'input_text',text:'fixture'}]},
  {type:'reasoning',id:'rs_1',summary:[],encrypted_content:'gAAAA'+'A'.repeat(256)}],tools:[]};
const chatBody={stream:true,model:'fixture/model',messages:[{role:'user',content:'fixture'}],tools:[]};
const before=JSON.stringify(body);
const failure=(status=502,error='upstream empty stream (no content)',code)=>({success:false,status,error,code,
  response:new Response(JSON.stringify({error:{code,message:error}}),{status})});
const success=()=>({success:true,response:new Response('data: {"type":"response.output_text.delta","delta":"OK"}}\n\n',
  {headers:{'content-type':'text/event-stream'}})});
const learnFile=()=>path.join(process.env.APPDATA,...LEARN_FILE);
function reset(){delete globalThis.$9rSessionBinding;delete globalThis.$9rSessionBindingLoaded;
  for(const key of Object.keys(process.env))if(key.startsWith('9R_SESSION_BINDING'))delete process.env[key]}
async function run(sequence,{session='sess-1',client=null,chat=false,otherOrigin=false,max=null}={}){
  calls=[];bodies=[];waits=[];locks=[];results=sequence;logs=[];controller=new AbortController();
  account.providerSpecificData.baseUrl=(otherOrigin?'https://other.test':ORIGIN)+'/v1';
  const limit=max===null?{}:{[chat?'max_tokens':'max_output_tokens']:max};
  const payload=chat?{...chatBody,...limit}:client===null?{...body,...limit}:{...body,prompt_cache_key:client,...limit};
  const headers=session===null?{}:{'x-session-id':session};
  return I(payload,'fixture/model',{clientRawRequest:{endpoint:'/v1/responses',body:{},headers},
    request:{headers:new Headers(),signal:controller.signal},apiKey:'key',path:null});
}
const LEARNED=['https://agentrouter.test'];
'''.replace("__APPDATA__", "__APPDATA__").replace("...LEARN_FILE", json.dumps(list(LEARN_FILE)) + ".join('/')")


def source_with(catalog):
    """The fixture's single-model handler with the current pre-content retry applied, as the build carries it."""
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))["account"]
    for patch in catalog.values():
        if patch.group in {"precontent-retry", "stream-cancel"} and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    return source


def probe(tmp_path, catalog, scenario, learned=False):
    appdata = tmp_path / "appdata"
    if learned:
        (appdata / LEARN_FILE[0]).mkdir(parents=True)
        (appdata / LEARN_FILE[0] / LEARN_FILE[1]).write_text(json.dumps(LEARNED), encoding="utf-8")
    run_js(tmp_path, source_with(catalog) + PRELUDE.replace("__APPDATA__", json.dumps(str(appdata))) + scenario)


def test_rejection_retries_once_with_a_fresh_session_id_and_learns_the_origin(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  assert.equal((await run([failure(409,BINDING),success()])).status,200);
  assert.equal(calls.length,2,'exactly one retry');assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[]);
  assert.equal(bodies[0].prompt_cache_key,undefined,'an origin not known yet goes out as the client sent it');
  assert.match(bodies[1].prompt_cache_key,UUID,'the retry carries a fresh session id');
  assert.equal(bodies[1].input.length,body.input.length,'history untouched: the reasoning item stays');
  assert.deepEqual(Object.keys(bodies[1]).sort(),Object.keys({...body,model:'fixture/model',prompt_cache_key:1}).sort(),'no other field added');
  assert.equal(JSON.stringify(body),before,'the caller body must not change');
  assert.ok(logs.some(l=>l.includes('SESSION')&&l.includes('learned')),'the origin is learned');
  assert.ok(fs.existsSync(learnFile()),'learned origins are persisted');
  assert.deepEqual(JSON.parse(fs.readFileSync(learnFile(),'utf8')),LEARNED);
})().catch(e=>{console.error(e);process.exit(1)});
''')


def test_known_origin_gets_a_stable_id_per_client_session(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  await run([success()]);const first=bodies[0].prompt_cache_key;
  assert.match(first,UUID);
  await run([success()]);assert.equal(bodies[0].prompt_cache_key,first,'same client session, same id');
  await run([success()],{session:'sess-2'});assert.notEqual(bodies[0].prompt_cache_key,first,'another session, another id');
  await run([success()],{client:'thread-9'});assert.equal(bodies[0].prompt_cache_key,'thread-9','an id the client sends itself is kept');
  await run([success()],{session:null});const fresh=bodies[0].prompt_cache_key;
  assert.match(fresh,UUID);
  await run([success()],{session:null});assert.notEqual(bodies[0].prompt_cache_key,fresh,'no session to derive from: a fresh id per request');
  await run([success()],{chat:true});assert.equal('prompt_cache_key' in bodies[0],false,'chat-shaped bodies are left alone');
  await run([success()],{otherOrigin:true});assert.equal('prompt_cache_key' in bodies[0],false,'an origin never learned is left alone');
  assert.deepEqual(waits,[]);assert.equal(logs.some(l=>l.includes('SESSION')),false,'nothing to log when nothing was refused');
})().catch(e=>{console.error(e);process.exit(1)});
''', learned=True)


def test_rotated_id_replaces_the_previous_one_for_later_requests(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  assert.equal((await run([failure(409,BINDING),success()],{client:'thread-1',session:'sess-5'})).status,200);
  assert.equal(bodies[0].prompt_cache_key,'thread-1','the first attempt carries the client id');
  const rotated=bodies[1].prompt_cache_key;assert.match(rotated,UUID);assert.notEqual(rotated,'thread-1');
  await run([success()],{client:'thread-1',session:'sess-5'});assert.equal(bodies[0].prompt_cache_key,rotated,'later requests of the session use the rotated id');
  await run([success()],{client:'thread-1',session:'sess-6'});assert.equal(bodies[0].prompt_cache_key,'thread-1','other sessions keep their own');
  await run([failure(409,BINDING),success()],{session:'sess-7'});
  const derived=bodies[0].prompt_cache_key,second=bodies[1].prompt_cache_key;
  assert.match(derived,UUID);assert.notEqual(second,derived,'a derived id the gateway stops honouring is rotated too');
  await run([success()],{session:'sess-7'});assert.equal(bodies[0].prompt_cache_key,second);
  process.env["9R_SESSION_BINDING_TTL_MS"]="20";
  await run([failure(409,BINDING),success()],{client:'thread-8',session:'sess-8'});
  await new Promise(r=>realSetTimeout(r,60));
  await run([success()],{client:'thread-8',session:'sess-8'});
  assert.equal(bodies[0].prompt_cache_key,'thread-8','an expired rotation falls back to what the session would otherwise send');
})().catch(e=>{console.error(e);process.exit(1)});
''', learned=True)


def test_switches_and_signature(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  process.env["9R_SESSION_BINDING"]="0";
  assert.equal((await run([failure(409,BINDING)])).status,409);assert.equal(calls.length,1);assert.deepEqual(waits,[]);
  await run([success()],{session:'s'});assert.equal('prompt_cache_key' in bodies[0],false,'switch off: nothing attached');
  delete process.env["9R_SESSION_BINDING"];
  process.env["9R_SESSION_BINDING_ORIGINS"]="-https://agentrouter.test";
  assert.equal((await run([failure(409,BINDING)])).status,409);assert.equal(calls.length,1);
  await run([success()],{session:'s'});assert.equal('prompt_cache_key' in bodies[0],false,'an excluded origin is not managed even if learned');
  delete process.env["9R_SESSION_BINDING_ORIGINS"];
  assert.equal((await run([failure(409,'Conflict: another request holds the session')])).status,409);
  assert.equal(calls.length,1,'an unrelated 409 keeps its single attempt');
  assert.equal((await run([failure(401,BINDING)])).status,401);assert.equal(calls.length,1,'401 is not a session-binding condition');
  assert.equal((await run([failure(409,BINDING)],{chat:true})).status,409);assert.equal(calls.length,1,'chat-shaped body: nothing to attach');
  assert.equal((await run([failure(409,'Nha cung cap bao loi HTTP 409 [invalid_request_error]. Nguon noi: '+BINDING),success()])).status,200);
  assert.equal(calls.length,2,'the sentence relayed inside another error is recognised');
  assert.equal((await run([failure(502,'upstream stream failed: {"type":"error","error":{"code":"session_binding_invalidated","message":"session binding invalidated"}}'),success()])).status,200);
  assert.equal(calls.length,2,'the code in an in-band error frame is recognised');
  reset();fs.rmSync(path.join(process.env.APPDATA,'9router-patch'),{recursive:true,force:true});
  process.env["9R_SESSION_BINDING_ORIGINS"]="+https://agentrouter.test";
  await run([success()],{session:'s'});assert.match(bodies[0].prompt_cache_key,UUID,'a configured origin is managed from the first request');
  await run([success()],{otherOrigin:true});assert.equal('prompt_cache_key' in bodies[0],false);
})().catch(e=>{console.error(e);process.exit(1)});
''', learned=True)


def test_second_rejection_is_returned_on_the_normal_path_and_cancel_stops_the_retry(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  assert.equal((await run([failure(409,BINDING),failure(409,BINDING)])).status,409,'still refused: the gateway answer is returned');
  assert.equal(calls.length,2);assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[409],'the normal account path decides what the 409 means');
  assert.equal(JSON.stringify(body),before);
  abortOnWait=true;
  assert.equal((await run([failure(409,BINDING),success()])).status,499,'a client cancel during the wait stops the retry');
  assert.equal(calls.length,1);
})().catch(e=>{console.error(e);process.exit(1)});
''', learned=True)


def test_learning_can_be_switched_off(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  process.env["9R_SESSION_BINDING_LEARN"]="0";
  assert.equal((await run([failure(409,BINDING),success()])).status,200);assert.equal(calls.length,2,'this request is still retried');
  assert.equal(fs.existsSync(learnFile()),false,'nothing persisted');
  await run([success()],{session:'s'});assert.equal('prompt_cache_key' in bodies[0],false,'nothing learned: the next request starts as before');
})().catch(e=>{console.error(e);process.exit(1)});
''')


LIMIT = ("Nha cung cap bao loi HTTP 413 [context_length_exceeded]. Yeu cau vuot gioi han ngu canh. Giam noi dung hoac so token. "
         "Nguon noi: The system instructions, current message, tools and requested output exceed the context window. "
         "Reduce the output limit or use a larger context window.")


def test_output_limit_refusal_retries_once_with_a_smaller_limit_and_learns(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  assert.equal((await run([failure(413,__LIMIT__),success()],{max:128000})).status,200);
  assert.equal(calls.length,2,'exactly one retry');assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[]);
  assert.equal(bodies[0].max_output_tokens,128000,'the first attempt goes out as asked');
  assert.equal(bodies[1].max_output_tokens,32000,'the retry asks for 32000 output tokens');
  assert.equal('prompt_cache_key' in bodies[1],false,'an unrelated refusal adds no session id');
  assert.equal(JSON.stringify(body),before,'the caller body must not change');
  assert.ok(logs.some(l=>l.includes('OUTPUT-LIMIT')),'the refusal is reported');
  await run([success()],{max:128000});
  assert.equal(calls.length,1,'the origin and model are remembered: no failing attempt next time');
  assert.equal(bodies[0].max_output_tokens,32000,'clamped before the first attempt');
  await run([success()],{max:128000,otherOrigin:true});
  assert.equal(bodies[0].max_output_tokens,128000,'another origin keeps its own limit');
  await run([success()],{max:20000});
  assert.equal(bodies[0].max_output_tokens,20000,'a limit under the ceiling is never raised');
})().catch(e=>{console.error(e);process.exit(1)});
'''.replace("__LIMIT__", json.dumps(LIMIT)))


def test_output_limit_signature_and_switches(catalog, tmp_path):
    probe(tmp_path, catalog, r'''
(async()=>{
  const bare='The system instructions, current message, tools and requested output exceed the context window. Reduce the output limit or use a larger context window.';
  assert.equal((await run([failure(413,bare),success()],{max:128000})).status,200,'the bare upstream sentence is recognised too');
  assert.equal(calls.length,2);
  assert.equal((await run([failure(413,'Your input exceeds the context window of this model. Please adjust your input and try again.')],{max:128000})).status,413);
  assert.equal(calls.length,1,'a context refusal that does not name the output limit is not touched');
  assert.equal((await run([failure(413,__LIMIT__)],{max:16000})).status,413);assert.equal(calls.length,1,'nothing left to reduce');
  assert.equal((await run([failure(500,__LIMIT__)],{max:128000})).status,500);assert.equal(calls.length,1,'only 400 and 413 count');
  globalThis.$9rSessionBinding.outputLimits.clear();
  assert.equal((await run([failure(413,__LIMIT__),failure(413,__LIMIT__)],{max:128000})).status,413,'still refused: the gateway answer is returned');
  assert.equal(calls.length,2);assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[413]);
  await run([success()],{max:128000});assert.equal(bodies[0].max_output_tokens,128000,'a recovery that did not work teaches nothing');
  assert.equal((await run([failure(413,__LIMIT__),success()],{chat:true,max:200000})).status,200);
  assert.equal(bodies[0].max_tokens,200000);assert.equal(bodies[1].max_tokens,32000,'a chat body has its max_tokens reduced');
  process.env["9R_OUTPUT_LIMIT_RETRY"]="0";
  assert.equal((await run([failure(413,__LIMIT__)],{max:128000})).status,413);assert.equal(calls.length,1,'switch off');
  await run([success()],{max:128000});assert.equal(bodies[0].max_output_tokens,128000,'switch off: nothing clamped');
  delete process.env["9R_OUTPUT_LIMIT_RETRY"];
  delete process.env["9R_OUTPUT_LIMIT_RETRY"];globalThis.$9rSessionBinding.outputLimits.clear();
  process.env["9R_OUTPUT_LIMIT_RETRY_MAX"]="64000";
  assert.equal((await run([failure(413,__LIMIT__),success()],{max:128000})).status,200);assert.equal(bodies[1].max_output_tokens,64000,'the ceiling is a knob');
  process.env["9R_SESSION_BINDING_ORIGINS"]="-https://agentrouter.test";
  assert.equal((await run([failure(413,__LIMIT__)],{max:128000})).status,413);assert.equal(calls.length,1,'an excluded origin is left alone');
})().catch(e=>{console.error(e);process.exit(1)});
'''.replace("__LIMIT__", json.dumps(LIMIT)))


def test_one_retry_can_carry_both_the_session_id_and_the_smaller_limit(catalog, tmp_path):
    """Found by the booted-copy harness: the first form chose one of the two changes for the retried body."""
    probe(tmp_path, catalog, r"""
(async()=>{
  assert.equal((await run([failure(413,__LIMIT__),success()],{max:128000})).status,200);
  assert.equal(calls.length,2);
  assert.match(bodies[0].prompt_cache_key,UUID,'the known origin gets its session id on the first attempt');
  assert.equal(bodies[1].prompt_cache_key,bodies[0].prompt_cache_key,'and the retry keeps it');
  assert.equal(bodies[0].max_output_tokens,128000);assert.equal(bodies[1].max_output_tokens,32000);
})().catch(e=>{console.error(e);process.exit(1)});
""".replace("__LIMIT__", json.dumps(LIMIT)), learned=True)


def test_a_recovery_that_did_not_work_teaches_nothing(catalog, tmp_path):
    probe(tmp_path, catalog, r"""
(async()=>{
  assert.equal((await run([failure(409,BINDING),failure(409,BINDING)])).status,409);
  await run([success()],{session:'later'});
  assert.equal('prompt_cache_key' in bodies[0],false,'still refused with a new id: the origin is not remembered');
  assert.equal(fs.existsSync(learnFile()),false,'and nothing is persisted');
})().catch(e=>{console.error(e);process.exit(1)});
""")


def test_catalog_carries_the_revision_and_the_migration(catalog):
    """r6 (2027-01-02) adds the fold adaptation to the same wrapper; a build patched by r4 or by r5 (both live) must
    reach the catalogue's bytes in one walk — tests/test_fold_adapt.py covers what r6 adds."""
    patch = catalog["precontent-retry-once"]
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))["account"]
    assert patch.find in fixture and engine._PRE_RETRY_R4 not in fixture and engine._PRE_RETRY_R5 not in fixture
    assert patch.replace not in fixture
    assert engine._PRE_RETRY_R6 == patch.replace, "the migration must land on the catalogue's bytes"
    assert ("precontent-retry-once", engine._PRE_RETRY_R4, engine._PRE_RETRY_R6) in engine._MIGRATIONS
    assert ("precontent-retry-once", engine._PRE_RETRY_R5, engine._PRE_RETRY_R6) in engine._MIGRATIONS
    assert engine._PRE_RETRY_R4 != patch.replace and engine._PRE_RETRY_R5 != patch.replace
    for old in (engine._PRE_RETRY_R4, engine._PRE_RETRY_R5):
        texts = {"3904.js": fixture.replace(patch.find, old)}
        assert engine._migrate_texts(texts, list(catalog.values())) >= 1
        assert patch.replace in texts["3904.js"] and old not in texts["3904.js"]
    for name in ("9R_SESSION_BINDING", "9R_SESSION_BINDING_ORIGINS", "9R_SESSION_BINDING_LEARN", "9R_SESSION_BINDING_TTL_MS",
                 "9R_OUTPUT_LIMIT_RETRY", "9R_OUTPUT_LIMIT_RETRY_MAX", "9R_TURN_FOLD_ADAPT", "9R_TURN_FOLD_ADAPT_LEARN",
                 "9R_TURN_FOLD_ADAPT_TTL_MS", "9R_TURN_FOLD_ADAPT_ONCE_MS", "9R_TURN_FOLD_ADAPT_BUDGET_MS"):
        assert name in patch.why, name
    assert 'process.env["9R_SESSION_BINDING"]' in patch.replace and 'process.env["9R_OUTPUT_LIMIT_RETRY"]' in patch.replace
