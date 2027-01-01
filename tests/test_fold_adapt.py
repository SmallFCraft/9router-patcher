"""Adaptive fold (2027-01-02), offline — no provider is called.

A learned fold origin is a relay (UnoRelay at 127.0.0.1:21128), so every request over the size that passed through it was
folded, whatever model sat behind it. AgentRouter's model answered some of those folded requests by writing its next tool
call as TEXT in the fold record's own bracket form ("[tool call exec id=…] … [tool result id=…]"); the reply-side record
guard refused them (502), the key was locked for 30 s and Codex retried every second — measured 2027-01-01 23:15–23:17, and
again 2027-01-02 01:12:39, while the previous request of the same thread (01:12:10, folded alike) was served: UnoRelay had
sent one to its "AgentRouter" upstream and the other to "Tài khoản 2". The direct route (no fold) served the same thread.

No address is hard-coded. The pre-content retry (precontent-retry-once r6) and the fold (turn-fold-tool-history r2) share
one lesson table on globalThis, keyed origin|model: a record reply to a request that was folded arms a lesson and the same
request is sent once more unfolded; when that is served the lesson is kept (a TTL, a file) and the fold leaves that key
unfolded from then on. A turn-limit refusal to a request the lesson left unfolded drops the lesson and sends the folded
request once more — what r5 did. The refusal of 01:12:39 came 32.9 s after the start, past the 30 s pre-content budget: the
fold conditions carry their own budget (120 s), and past even that the lesson is taken for the next request.

Every probe runs the catalogue's own bytes of both patches in one Node process: the handler with its retry wrapper, its
upstream replaced by the fold statement itself, so "folded" and "unfolded" are what the wire would carry. The clock is
scripted, which is how the 32.9 s case is reproduced."""
import json
import subprocess
from pathlib import Path

import app_paths
import engine
from engine import apply, scan
from test_catalog_05123 import catalog, run_js  # noqa: F401  (fixture)
from test_engine import ok_check, read, state_for
from test_session_binding_retry import FIXTURE, source_with
from test_turn_fold import BUILDERS, FOLD, METHOD_STOCK, _method, _stock, fold_function

RETRY = "precontent-retry-once"
KEY = "https://agentrouter.test|model"      # the connection model the handler stub resolves
RECORD = "upstream stream failed: source wrote a saved tool-round record as text"
TURN = '[400]: {"error":{"code":"session_turn_limit_exceeded","message":"This conversation has reached 100 model turns."}}'


def factory_expression(patch) -> str:
    """The expression that builds the lesson table, as the wrapper carries it (it evaluates once per process)."""
    r = patch.replace
    return r[r.index("$fa=globalThis.$9rFoldAdapt??=") + len("$fa="):r.index(",$reject=$r=>")]


def fold_prelude(catalog) -> str:
    return "const fold=(b,u,m,log)=>(" + fold_function(catalog[FOLD]) + ")(b,u,'openai-compatible-responses-x',log,m);\n"


PRELUDE = r'''
const fs=require("node:fs"),path=require("node:path"),realSetTimeout=globalThis.setTimeout;
process.env.APPDATA=__APPDATA__;
// a scripted clock: the wrapper and the lesson table read Date.now(); nothing else here does
let now=1790000000000;Date.now=()=>now;
let calls,bodies,waits,results,locks,logs,allLogs=[],controller,abortOnWait=false;
const setTimeout=(fn,ms)=>{waits.push(ms);queueMicrotask(()=>{if(abortOnWait)controller.abort();fn()});return 1};
const clearTimeout=()=>{};
const ORIGIN='https://agentrouter.test';
const account={connectionId:'account0',connectionName:'fixture',providerSpecificData:{baseUrl:ORIGIN+'/v1'}};
// the model a connection serves is its own name, as in the router: a request for 'fixture/model' is served by 'model'
const j={mA:async b=>({provider:'fixture',model:String(b).split('/').pop()}),d_:async()=>null};
const f={c1:async(provider,excluded)=>excluded.has(account.connectionId)?null:account,
  vk:async(id,status)=>{locks.push(status);return {shouldFallback:false}},Pt:async()=>{}};
const y={checkAndRefreshToken:async(provider,acc)=>acc,vN:async()=>{}};
const h={mt:async()=>({})};
// the "upstream" is the fold statement itself: what it returns is what the wire would carry
const onWire=(body,model)=>{if(!process.env['9R_TURN_FOLD_ORIGINS'])return body;
  return (__FOLD__)(body,ORIGIN+'/v1/responses',model)};
const k={wk:async options=>{const sent=onWire(options.body,options.modelInfo.model),folded=sent!==options.body;
  calls.push(folded?'folded':'plain');bodies.push(sent);
  const r=results.shift()||failure();return typeof r==='function'?r({folded}):r}};
const l={ag:'http://fixture'},m={RG:async()=>null},n={T0:null};
const o={yj:(status,message)=>new Response(message,{status}),wO:(status,message)=>new Response(message,{status})};
const p={h_:()=>null},q={d:()=>new Headers()},u={gx:{NOT_FOUND:404,SERVICE_UNAVAILABLE:503}},v={t:()=>null};
const w={info:()=>{},warn:()=>{}},g={XJ:async()=>null,vO:async()=>{}},z={eG:async()=>{}};
const x={info:(...a)=>logs.push(a.join(' ')),warn:(...a)=>logs.push(a.join(' '))};
const failure=(status=502,error='upstream empty stream (no content)',code)=>({success:false,status,error,code,
  response:new Response(JSON.stringify({error:{code,message:error}}),{status})});
const success=()=>({success:true,response:new Response('data: {"type":"response.output_text.delta","delta":"OK"}}\n\n',
  {headers:{'content-type':'text/event-stream'}})});
// scripted upstream answers; `ms` is how long the answer took, on the scripted clock
const ok=()=>success();
const record=ms=>()=>{now+=ms;return failure(502,__RECORD__,'9R_RECORD_REPLY')};
const recordIfFolded=ms=>({folded})=>{now+=ms;return folded?failure(502,__RECORD__,'9R_RECORD_REPLY'):success()};
const turn=ms=>()=>{now+=ms;return failure(400,__TURN__)};
const other=ms=>()=>{now+=ms;return failure(500,'upstream connection lost')};
const adaptFile=()=>path.join(process.env.APPDATA,'9router-patch','turn-fold-adapt.json');
const adaptSaved=()=>fs.existsSync(adaptFile())?JSON.parse(fs.readFileSync(adaptFile(),'utf8')):null;
const adaptLogs=()=>allLogs.filter(l=>l.includes('FOLD-ADAPT'));
const skipLogs=()=>allLogs.filter(l=>l.includes('left unfolded'));
const foldLogs=()=>allLogs.filter(l=>l.includes('rounds folded'));
async function run(sequence,payload,model='fixture/model'){calls=[];bodies=[];waits=[];locks=[];results=sequence;logs=[];
  controller=new AbortController();now+=1000;
  const r=await I(payload,model,{clientRawRequest:{endpoint:'/v1/responses',body:{},headers:{}},
    request:{headers:new Headers(),signal:controller.signal},apiKey:'key',path:null});
  allLogs.push(...logs);return r}
// a new process: no lesson in memory, none on disk, no knob
function reset(){delete globalThis.$9rFoldAdapt;allLogs=[];fs.rmSync(path.join(process.env.APPDATA,'9router-patch'),{recursive:true,force:true});
  for(const key of Object.keys(process.env))if(key.startsWith('9R_TURN_FOLD'))delete process.env[key]}
'''


def probe(tmp_path, catalog, scenario: str) -> None:
    appdata = tmp_path / "appdata"          # %APPDATA% of the probe: the lesson file lives under it
    source = source_with(catalog) + "\n" + PRELUDE.replace("__APPDATA__", json.dumps(str(appdata))) \
        .replace("__FOLD__", "(b,u,m)=>(" + fold_function(catalog[FOLD]) + ")(b,u,'openai-compatible-responses-x',x=>logs.push('TURN-FOLD '+x),m)") \
        .replace("__RECORD__", json.dumps(RECORD)).replace("__TURN__", json.dumps(TURN)) + BUILDERS + scenario
    run_js(tmp_path, source)


def with_key(script: str) -> str:
    return script.replace("__KEY__", json.dumps(KEY))


def test_the_incident_record_after_a_fold_arms_a_lesson_and_the_retry_goes_out_unfolded(catalog, tmp_path):
    probe(tmp_path, catalog, with_key(r'''
(async()=>{
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  const long=agent(137,8),snapshot=JSON.stringify(long);
  // 23:15 on 2027-01-01 and 01:12:39 on 2027-01-02: the folded request is answered with a record
  let r=await run([recordIfFolded(12000),ok()],long);
  assert.equal(r.status,200,'the request is served by the retry');
  assert.deepEqual(calls,['folded','plain'],'first attempt folded, the retry unfolded');
  assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[],'nothing was refused to the client, nothing to lock');
  assert.equal(bodies[0].input.length,155,'the first attempt carried the folded history');
  assert.deepEqual(bodies[1].input,long.input,'the retry carried the history as the client sent it');
  assert.equal(JSON.stringify(long),snapshot,'the caller body must not change');
  const learned=adaptLogs().filter(l=>l.includes('learned '));
  assert.equal(learned.length,1);assert.ok(learned[0].includes(__KEY__),'the lesson names origin|model');
  assert.ok(adaptLogs().some(l=>l.includes('wrote a saved tool-round record as text on '+__KEY__)&&l.includes('retrying once in 1000ms unfolded')),'said why');
  // kept: the next long request of the thread is unfolded from its first attempt — no failing attempt, no wait
  r=await run([ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['plain']);assert.deepEqual(waits,[]);
  assert.deepEqual(bodies[0].input,long.input);
  assert.equal(foldLogs().length,1,'nothing was folded on that request');
  const saved=adaptSaved();
  assert.deepEqual(Object.keys(saved.unfold),[__KEY__],'learned to turn-fold-adapt.json');
  assert.ok(Number.isFinite(saved.unfold[__KEY__])&&saved.unfold[__KEY__]<=now);
  // one TURN-FOLD line says why, and it is throttled: a minute per key however many requests
  assert.equal(skipLogs().length,1,'the retry of the first request and this one: one line');
  assert.ok(skipLogs()[0].includes('137 turns over the size 80 for '+__KEY__),skipLogs()[0]);
  for(let i=0;i<5;i++)await run([ok()],long);
  assert.equal(skipLogs().length,1,'not one line per request');
  now+=60000;await run([ok()],long);
  assert.equal(skipLogs().length,2,'a line a minute later');
  // a history within the size is never folded and never counted as skipped
  await run([ok()],agent(40));
  assert.equal(skipLogs().length,2);assert.deepEqual(calls,['plain']);
  // the lesson is per origin|model: another model on the same origin keeps the fold
  await run([ok()],long,'fixture/other');
  assert.deepEqual(calls,['folded']);
  await run([ok()],long,'FIXTURE/MODEL');
  assert.deepEqual(calls,['plain'],'the case of the model does not matter to the key');
})().catch(e=>{console.error(e);process.exit(1)});
'''))


def test_a_turn_limit_on_an_unfolded_request_drops_the_lesson_and_folds_again(catalog, tmp_path):
    """The relay sends the next request to an upstream that does count turns (Xingchi behind the same origin)."""
    probe(tmp_path, catalog, with_key(r'''
(async()=>{
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  const long=agent(137,8);
  assert.equal((await run([recordIfFolded(0),ok()],long)).status,200);
  assert.deepEqual(calls,['folded','plain']);
  assert.deepEqual(Object.keys(adaptSaved().unfold),[__KEY__]);
  // the lesson leaves it unfolded, the upstream names the turn limit: forgotten, sent folded once more
  let r=await run([turn(0),ok()],long);
  assert.equal(r.status,200,'served by the folded retry');
  assert.deepEqual(calls,['plain','folded']);assert.deepEqual(waits,[1000]);assert.deepEqual(locks,[]);
  assert.equal(bodies[0].input.length,long.input.length);assert.equal(bodies[1].input.length,155);
  const forgot=adaptLogs().filter(l=>l.includes('forgot '));
  assert.equal(forgot.length,1);assert.ok(forgot[0].includes(__KEY__)&&forgot[0].includes('turn limit'),forgot[0]);
  assert.ok(allLogs.some(l=>l.startsWith('RETRY Upstream 400 names the turn limit on an unfolded '+__KEY__)),'the retry line says why');
  assert.deepEqual(adaptSaved(),{unfold:{}},'the lesson is gone from the file');
  // from now on this key folds again from its first attempt
  r=await run([ok()],long);
  assert.deepEqual(calls,['folded']);assert.deepEqual(waits,[]);
  // a turn limit on a request nobody unfolded (folded, as here) is the r5 behaviour: the gateway answer goes back
  r=await run([turn(0)],long);
  assert.equal(r.status,400);assert.deepEqual(calls,['folded']);assert.deepEqual(waits,[],'no retry');
  assert.equal(adaptLogs().filter(l=>l.includes('forgot ')).length,1);
  assert.deepEqual(adaptSaved(),{unfold:{}});
})().catch(e=>{console.error(e);process.exit(1)});
'''))


def test_the_011239_case_a_refusal_past_the_pre_content_budget(catalog, tmp_path):
    """01:12:39 on 2027-01-02: FIRST_TEXT 32727 ms, the guard refused at 32948 ms. The pre-content budget is 30 s, so
    r5 sent no retry and the key was locked. The fold conditions carry their own budget, and past even that the lesson
    is taken for the next request instead."""
    probe(tmp_path, catalog, with_key(r'''
(async()=>{
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  const long=agent(137,8);
  // 33 s: past the pre-content budget, inside the fold budget (120 s): retried, served, learned
  let r=await run([record(32948),ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['folded','plain']);assert.deepEqual(waits,[1000]);
  assert.deepEqual(bodies[1].input,long.input,'unfolded, although the generic retry would have resent the folded body');
  assert.deepEqual(Object.keys(adaptSaved().unfold),[__KEY__]);
  // past the fold budget too: no retry (the refusal stands, the key is locked as before), but the lesson is armed
  reset();fs.rmSync(path.join(process.env.APPDATA,'9router-patch'),{recursive:true,force:true});
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  r=await run([record(130000)],long);
  assert.equal(r.status,502,'no retry over the budget');assert.deepEqual(calls,['folded']);assert.deepEqual(waits,[]);
  assert.deepEqual(locks,[502]);
  assert.ok(adaptLogs().some(l=>l.includes('no retry on '+__KEY__)&&l.includes('the next request goes unfolded')),'said what it did');
  assert.equal(adaptSaved(),null,'an armed lesson is not a learned one: nothing written yet');
  // the next request (after the 30 s lock) goes unfolded; served: the lesson is confirmed and kept
  now+=31000;
  r=await run([ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['plain']);assert.deepEqual(waits,[]);
  assert.deepEqual(bodies[0].input,long.input);
  assert.ok(adaptLogs().some(l=>l.includes('learned '+__KEY__)),'confirmed by the served request');
  assert.deepEqual(Object.keys(adaptSaved().unfold),[__KEY__]);
  // the other direction: a lesson that is wrong, refused past the budget, is dropped for the next request
  r=await run([turn(130000)],long);
  assert.equal(r.status,400);assert.deepEqual(calls,['plain']);assert.deepEqual(waits,[]);
  assert.equal(adaptLogs().filter(l=>l.includes('forgot ')).length,1);
  assert.deepEqual(adaptSaved(),{unfold:{}});
  r=await run([ok()],long);assert.deepEqual(calls,['folded']);
  // the budget of the fold conditions is a knob
  reset();fs.rmSync(path.join(process.env.APPDATA,'9router-patch'),{recursive:true,force:true});
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';process.env['9R_TURN_FOLD_ADAPT_BUDGET_MS']='10000';
  r=await run([record(32948),ok()],long);
  assert.equal(r.status,502,'inside 120 s, past a 10 s budget: not retried');assert.deepEqual(calls,['folded']);
  assert.ok(adaptLogs().some(l=>l.includes('the refusal came after 10000 ms')));
})().catch(e=>{console.error(e);process.exit(1)});
'''))


def test_a_record_reply_that_no_fold_caused_keeps_the_old_path_and_teaches_nothing(catalog, tmp_path):
    """The 15:18 case of 2027-01-01: the model writes a record although the history was not folded. Unfolding cannot
    help; the generic 502 retry resends the same body, as r5 did, and no lesson is armed."""
    probe(tmp_path, catalog, r'''
(async()=>{
  const long=agent(137,8);
  // the origin is not a fold origin at all
  let r=await run([record(0),record(0)],long);
  assert.equal(r.status,502);assert.deepEqual(calls,['plain','plain']);assert.deepEqual(waits,[1000]);
  assert.deepEqual(locks,[502]);
  assert.deepEqual(bodies[0].input,bodies[1].input,'the retry carries the same history');
  assert.equal(adaptLogs().length,0,'nothing to learn from');assert.equal(adaptSaved(),null);
  assert.equal(skipLogs().length,0);assert.equal(foldLogs().length,0);
  // a fold origin with the fold switched off: the same
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';process.env['9R_TURN_FOLD']='0';
  r=await run([record(0),record(0)],long);
  assert.equal(r.status,502);assert.deepEqual(calls,['plain','plain']);assert.equal(adaptLogs().length,0);
  // a fold origin, a history within the size: no fold, so no lesson
  delete process.env['9R_TURN_FOLD'];
  r=await run([record(0),record(0)],agent(40));
  assert.equal(r.status,502);assert.deepEqual(calls,['plain','plain']);assert.equal(adaptLogs().length,0);
  assert.equal(adaptSaved(),null);assert.equal(globalThis.$9rFoldAdapt.folded.size,0,'no fold was ever counted');
})().catch(e=>{console.error(e);process.exit(1)});
''')


def test_an_unconfirmed_lesson_lives_for_a_while_and_a_confirmed_one_for_the_ttl(catalog, tmp_path):
    probe(tmp_path, catalog, with_key(r'''
(async()=>{
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  const long=agent(137,8);
  // the unfolded retry fails for another reason: the lesson stays armed (10 minutes), unconfirmed, unwritten
  let r=await run([recordIfFolded(0),other(0)],long);
  assert.equal(r.status,500);assert.deepEqual(calls,['folded','plain']);assert.equal(adaptSaved(),null);
  assert.equal(adaptLogs().filter(l=>l.includes('learned ')).length,0);
  assert.ok(skipLogs().length===1&&skipLogs()[0].includes('learned by a retry, not yet confirmed'),'the line says it was not confirmed yet');
  r=await run([ok()],long);
  assert.deepEqual(calls,['plain'],'still armed: unfolded');assert.equal(r.status,200);
  assert.ok(adaptLogs().some(l=>l.includes('learned '+__KEY__)),'and confirmed by this success');
  assert.deepEqual(Object.keys(adaptSaved().unfold),[__KEY__]);
  // TTL: a minute; after it the entry is dropped and the request folds again
  reset();fs.rmSync(path.join(process.env.APPDATA,'9router-patch'),{recursive:true,force:true});
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';process.env['9R_TURN_FOLD_ADAPT_TTL_MS']='60000';
  r=await run([recordIfFolded(0),ok()],long);assert.equal(r.status,200);
  r=await run([ok()],long);assert.deepEqual(calls,['plain']);
  now+=29000;r=await run([ok()],long);assert.deepEqual(calls,['plain'],'inside the TTL');
  now+=31001;r=await run([recordIfFolded(0),ok()],long);
  assert.deepEqual(calls,['folded','plain'],'past the TTL: folded first, refused, retried unfolded');
  assert.equal(adaptLogs().filter(l=>l.includes('learned '+__KEY__)).length,2,'and learned again');
  // TTL 0: never expires
  reset();fs.rmSync(path.join(process.env.APPDATA,'9router-patch'),{recursive:true,force:true});
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';process.env['9R_TURN_FOLD_ADAPT_TTL_MS']='0';
  r=await run([recordIfFolded(0),ok()],long);assert.equal(r.status,200);
  now+=365*86400000;r=await run([ok()],long);assert.deepEqual(calls,['plain']);
  // an armed lesson that nobody confirms expires (ONCE_MS); a failure of another kind confirms nothing
  reset();process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';process.env['9R_TURN_FOLD_ADAPT_ONCE_MS']='20000';
  r=await run([recordIfFolded(0),other(0)],long);assert.equal(r.status,500);
  now+=9000;r=await run([other(0)],long);assert.deepEqual(calls,['plain'],'inside ONCE_MS, and not confirmed by a failure');
  assert.equal(adaptSaved(),null);
  now+=10001;r=await run([ok()],long);assert.deepEqual(calls,['folded'],'past it: folded again');
  assert.equal(adaptSaved(),null,'nothing was ever confirmed');
  // a failed unfolded retry that meets the turn limit: forgotten, and the folded request follows at once (the old
  // behaviour inside the same request), still inside the budget
  reset();process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  r=await run([recordIfFolded(0),turn(0),ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['folded','plain','folded']);
  assert.deepEqual(waits,[1000],'the third attempt follows without a wait');assert.equal(bodies[2].input.length,155);
  assert.equal(adaptLogs().filter(l=>l.includes('forgot ')).length,1);
  assert.deepEqual(adaptSaved(),{unfold:{}});
  // over the budget that third attempt is not made
  reset();process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  r=await run([recordIfFolded(70000),turn(70000)],long);
  assert.equal(r.status,400);assert.deepEqual(calls,['folded','plain']);assert.deepEqual(waits,[1000]);
  assert.equal(adaptLogs().filter(l=>l.includes('forgot ')).length,1);
  // a client cancel during the wait stops everything, as for every retry
  reset();process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';abortOnWait=true;
  r=await run([recordIfFolded(0),ok()],long);
  assert.equal(r.status,499);assert.deepEqual(calls,['folded']);
  assert.ok(globalThis.$9rFoldAdapt.skip.has(__KEY__),'armed before the wait, for the request the client sends next');
})().catch(e=>{console.error(e);process.exit(1)});
'''))


def test_the_same_key_behind_a_relay_that_balances_two_upstreams(catalog, tmp_path):
    """The limit of a lesson: 9router sees origin|model, not the upstream a relay picks. When one key holds an upstream
    that imitates records and another that counts turns, no lesson lasts — and every request still ends served, with up
    to two extra attempts."""
    probe(tmp_path, catalog, with_key(r'''
(async()=>{
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  const long=agent(137,8);
  // upstream A imitates the record, upstream B counts turns; B answers the folded request this time
  let r=await run([recordIfFolded(0),turn(0),ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['folded','plain','folded'],'record → unfolded → turn limit → folded');
  assert.deepEqual(adaptSaved(),{unfold:{}},'no lesson is kept either way');
  // B refuses a request nobody unfolded; r5 sends nothing again: the client retries, A answers the folded request
  r=await run([turn(0)],long);
  assert.equal(r.status,400);assert.deepEqual(calls,['folded']);assert.deepEqual(waits,[]);
  r=await run([recordIfFolded(0),ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['folded','plain']);
  assert.deepEqual(Object.keys(adaptSaved().unfold),[__KEY__],'learned from A');
  // B, to an unfolded request: dropped; the folded retry meets A: refused — that is the 502 of before, once
  r=await run([turn(0),record(0)],long);
  assert.equal(r.status,502);assert.deepEqual(calls,['plain','folded']);assert.deepEqual(locks,[502]);
  assert.deepEqual(adaptSaved(),{unfold:{}});
})().catch(e=>{console.error(e);process.exit(1)});
'''))


def test_switches_and_the_file(catalog, tmp_path):
    def file(case: Path, body: str) -> None:
        """A turn-fold-adapt.json as an earlier process left it, under the probe's %APPDATA%."""
        d = case / "appdata" / "9router-patch"
        d.mkdir(parents=True)
        (d / "turn-fold-adapt.json").write_text(body, encoding="utf-8")

    # a file written by an earlier process is loaded once; expired, broken, future and shapeless entries add nothing
    for n, (body, unfolded) in enumerate((
            (json.dumps({"unfold": {KEY: 1790000000000 - 3600000}}), True),
            (json.dumps({"unfold": {KEY: 1790000000000 - 8 * 86400000}}), False),
            (json.dumps({"unfold": {KEY: 1790000000500000}}), False),
            ("not json", False), (json.dumps(["https://agentrouter.test|model"]), False),
            (json.dumps({"unfold": {"": 1790000000000, "x" * 700: 1790000000000, "no-origin|model": 1790000000000}}), False))):
        case = tmp_path / f"file-{n}"
        file(case, body)
        probe(case, catalog, json.dumps(unfolded).lower() + r''';(async()=>{
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  const r=await run([ok()],agent(137,8));
  assert.equal(r.status,200);assert.deepEqual(calls,[__UNFOLD__?'plain':'folded']);
})().catch(e=>{console.error(e);process.exit(1)});
'''.replace("__UNFOLD__", "true" if unfolded else "false"))

    probe(tmp_path, catalog, with_key(r'''
(async()=>{
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  const long=agent(137,8),T0=()=>globalThis.$9rFoldAdapt;
  // 9R_TURN_FOLD_ADAPT off: the table is never asked; a record after a fold keeps the r5 path (the same body again)
  process.env['9R_TURN_FOLD_ADAPT']='0';
  let r=await run([recordIfFolded(0),recordIfFolded(0)],long);
  assert.equal(r.status,502);assert.deepEqual(calls,['folded','folded'],'switch off: folded, and folded again');
  assert.deepEqual(bodies[0].input,bodies[1].input);assert.equal(adaptLogs().length,0);assert.equal(adaptSaved(),null);
  for(const v of ['off','none','false','no']){process.env['9R_TURN_FOLD_ADAPT']=v;
    await run([recordIfFolded(0),recordIfFolded(0)],long);assert.deepEqual(calls,['folded','folded'],v)}
  // junk keeps it on
  process.env['9R_TURN_FOLD_ADAPT']='maybe';
  r=await run([recordIfFolded(0),ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['folded','plain']);
  // learning off: the retry works, the lesson lives in the process only, nothing is written
  reset();process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';process.env['9R_TURN_FOLD_ADAPT_LEARN']='0';
  r=await run([recordIfFolded(0),ok()],long);
  assert.equal(r.status,200);assert.deepEqual(calls,['folded','plain']);assert.equal(adaptSaved(),null);
  assert.ok(adaptLogs().some(l=>l.includes('learned')&&l.includes('not written: 9R_TURN_FOLD_ADAPT_LEARN off')));
  r=await run([ok()],long);assert.deepEqual(calls,['plain'],'remembered for this process');
  r=await run([turn(0),ok()],long);assert.deepEqual(calls,['plain','folded']);assert.equal(adaptSaved(),null,'nothing to remove');
  // where the fold itself does not run, the lesson is never asked and nothing is counted
  reset();process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';
  r=await run([recordIfFolded(0),ok()],long);assert.equal(r.status,200);
  const skips=T0().skips.get(__KEY__);
  process.env['9R_TURN_FOLD_ORIGINS']='-https://agentrouter.test';
  r=await run([ok()],long);assert.deepEqual(calls,['plain']);assert.equal(T0().skips.get(__KEY__),skips,'no skip for a request that would not fold anyway');
  process.env['9R_TURN_FOLD_ORIGINS']='https://agentrouter.test';process.env['9R_TURN_FOLD']='0';
  await run([ok()],long);assert.equal(T0().skips.get(__KEY__),skips,'nor with the fold switched off');
  // the key ignores the case of the origin and of the model: the fold's URL against the handler's baseUrl
  reset();process.env['9R_TURN_FOLD_ORIGINS']='HTTPS://AgentRouter.test';
  r=await run([recordIfFolded(0),ok()],{...agent(137,8),model:'whatever'},'fixture/MODEL');
  assert.equal(r.status,200);assert.deepEqual(calls,['folded','plain']);
  assert.deepEqual(Object.keys(adaptSaved().unfold),[__KEY__]);
  const T=T0();
  assert.equal(T.key('https://AgentRouter.test:443/v1/','MODEL'),__KEY__,'the origin and the model are normalised');
  assert.equal(T.key('HTTPS://AGENTROUTER.TEST',''), 'https://agentrouter.test|');
  assert.equal(T.key('', 'm'),'');assert.equal(T.key('not a url','m'),'');
  // the signatures
  assert.equal(T.sig({success:false,code:'9R_RECORD_REPLY',error:'x'}),true);
  assert.equal(T.sig({success:false,error:'upstream stream failed: source wrote a saved tool-round record as text'}),true);
  assert.equal(T.sig({success:false,error:'upstream stream failed: something else'}),false);
  assert.equal(T.sig({success:true}),false);assert.equal(T.sig(null),false);
  assert.equal(T.lim({success:false,error:__TURN__}),true);
  assert.equal(T.lim({success:false,error:'This conversation has reached 100 model turns.'}),true);
  assert.equal(T.lim({success:false,error:'当前会话模型已回复 100 轮'}),true);
  assert.equal(T.lim({success:false,error:'invalid_request'}),false);assert.equal(T.lim({success:true,error:__TURN__}),false);
  // the budget: the pre-content one for everything else, 120 s for the fold conditions unless set
  assert.equal(T.budget(30000,false),30000);assert.equal(T.budget(30000,true),120000);
  for(const junk of ['abc','-5','']){process.env['9R_TURN_FOLD_ADAPT_BUDGET_MS']=junk;assert.equal(T.budget(30000,true),120000,'junk keeps the default: '+junk)}
  process.env['9R_TURN_FOLD_ADAPT_BUDGET_MS']='250000';assert.equal(T.budget(30000,true),250000);
  process.env['9R_TURN_FOLD_ADAPT_BUDGET_MS']='0';assert.equal(T.budget(30000,true),0,'0 is a value: nothing is retried');
  delete process.env['9R_TURN_FOLD_ADAPT_BUDGET_MS'];
  // at most 255 lessons are kept, the newest; the table names nothing of the request it was built for
  for(let i=0;i<300;i++)T.learn('https://h'+i+'.test|m',null);
  const saved=adaptSaved();
  assert.equal(Object.keys(saved.unfold).length,255);assert.equal(Object.keys(saved.unfold)[0],'https://h45.test|m');
  assert.equal(Object.keys(saved.unfold).includes(__KEY__),false,'the oldest went first');
  // the table is the wrapper's and the fold's: these names, nothing else
  assert.deepEqual(Object.keys(T).sort(),['arm','budget','confirm','folded','forget','key','learn','lim','logged','mark',
    'note','on','record','sig','skip','skipped','skips','turnLimit'].sort());
})().catch(e=>{console.error(e);process.exit(1)});
'''.replace("__TURN__", json.dumps(TURN))))


def test_the_fold_statement_alone_asks_the_table_and_survives_a_broken_one(catalog, tmp_path):
    """The contract the fold relies on: `on`, `skip` (a Map of entries with an `until`), `skipped`, `note`."""
    run_js(tmp_path, fold_prelude(catalog) + BUILDERS + r'''
const X='https://api.xingchiapi.com/v1/responses',K='https://api.keyruo.com/v1/responses';
const calls=[],logs=[],ask=(b,u,m)=>fold(b,u,m,x=>logs.push(x));
globalThis.$9rFoldAdapt={on:()=>true,skip:new Map([['https://api.xingchiapi.com|gpt-6.3-astra',{until:Infinity,t:1}]]),
  skipped:(k,log,t,w)=>{calls.push(['skipped',k,t,w]);log&&log('SKIP '+k+' '+t+' '+w)},note:k=>calls.push(['note',k])};
const long=agent(140),snapshot=JSON.stringify(long);
// a key with a live lesson: the very same object, one counted skip with the facts, told through the executor's logger
assert.equal(ask(long,X,'GPT-6.3-Astra'),long,'the case of the model does not matter');
assert.deepEqual(calls,[['skipped','https://api.xingchiapi.com|gpt-6.3-astra',140,80]]);
assert.deepEqual(logs,['SKIP https://api.xingchiapi.com|gpt-6.3-astra 140 80']);
// another model on the origin, another origin, a caller that passes no model: no lesson, folded, counted for its own key
assert.notEqual(ask(long,X,'gpt-6.1-sol'),long);
assert.notEqual(ask(long,K,'gpt-6.3-astra'),long);
assert.notEqual(ask(long,X),long);
assert.deepEqual(calls.slice(1),[['note','https://api.xingchiapi.com|gpt-6.1-sol'],['note','https://api.keyruo.com|gpt-6.3-astra'],['note','https://api.xingchiapi.com|']]);
assert.equal(logs.filter(l=>l.startsWith('SKIP')).length,1,'a fold logs its own TURN-FOLD line, never the skip line');
assert.ok(logs.slice(1).every(l=>l.includes('rounds folded')));
// an expired lesson is dropped and the request folds
globalThis.$9rFoldAdapt.skip.set('https://api.xingchiapi.com|gpt-6.1-sol',{until:Date.now()-1,t:1});
assert.notEqual(ask(long,X,'gpt-6.1-sol'),long);
assert.equal(globalThis.$9rFoldAdapt.skip.has('https://api.xingchiapi.com|gpt-6.1-sol'),false);
// the switch is the table's: off means fold, and no count
globalThis.$9rFoldAdapt.on=()=>false;calls.length=0;
assert.notEqual(ask(long,X,'gpt-6.3-astra'),long);assert.deepEqual(calls,[],'neither skipped nor counted');
// a history within the size never asks; neither does an origin nobody listed
globalThis.$9rFoldAdapt.on=()=>true;
const small=agent(80);assert.equal(ask(small,X,'gpt-6.3-astra'),small);
assert.equal(ask(long,'https://other.example/v1/responses','gpt-6.3-astra'),long);
assert.deepEqual(calls,[],'not asked');
// a broken table folds exactly as r1 did, silently
const askAgain=()=>{calls.length=0;const o=ask(long,X,'gpt-6.3-astra');assert.notEqual(o,long,'folded');assert.equal(o.input.length,141)};
globalThis.$9rFoldAdapt={on:()=>{throw Error('broken')}};askAgain();
globalThis.$9rFoldAdapt={on:()=>true,skip:null};askAgain();
globalThis.$9rFoldAdapt={on:()=>true,skip:new Map([['https://api.xingchiapi.com|gpt-6.3-astra',{until:Date.now()+1000}]]),skipped:()=>{throw Error('broken')}};askAgain();
globalThis.$9rFoldAdapt={on:()=>true,skip:new Map(),note:()=>{throw Error('broken')}};askAgain();
globalThis.$9rFoldAdapt=null;askAgain();
delete globalThis.$9rFoldAdapt;askAgain();
assert.equal(JSON.stringify(long),snapshot,'the caller body is never touched');
''')


def test_catalogue_carries_both_revisions_and_the_migrations(catalog, tmp_path):
    fold, retry = catalog[FOLD], catalog[RETRY]
    # the catalogue's fold is r3 since 2027-01-02 (test_fold_notices); what this file is about is in r2 and r3 alike
    assert engine._FOLD_R2 != fold.replace and engine._FOLD_R3 == fold.replace and engine._FOLD_R1 != fold.replace
    assert ("turn-fold-tool-history", engine._FOLD_R1, fold.replace) in engine._MIGRATIONS
    for part in ("$9fa.on()", "globalThis.$9rFoldAdapt", "$9fa.skip.get($9fk)", "$9fa.note($9fk)"):
        assert fold.replace.count(part) == engine._FOLD_R2.count(part), part
    assert engine._PRE_RETRY_R6 == retry.replace
    assert factory_expression(retry).startswith("globalThis.$9rFoldAdapt??=(()=>{")
    # the fold's revision touches only its own statement: the anchor, the head and the tail are as they were
    assert fold.find == "directFetch:l=null}){let m=this.getFallbackCount()"
    assert fold.replace.startswith("directFetch:l=null}){b=(($9b,$9u,$9p,$9l,$9dl)=>{try{")
    assert fold.replace.endswith('$9m):i?.debug?.("TURN-FOLD",$9m))},a);let m=this.getFallbackCount()')
    for token in ("9R_TURN_FOLD_ADAPT", "origin|model", "globalThis", "$9rFoldAdapt"):
        assert token in fold.why, token
    for token in ("9R_TURN_FOLD", "9R_TURN_FOLD_ORIGINS", "9R_TURN_FOLD_WINDOW", "9R_TURN_FOLD_BY_ORIGIN"):
        assert token in fold.why, token
    assert fold.replace.count("9R_TURN_FOLD_WINDOW") == 1, "the revision test of test_engine reads this token"
    # no address, no provider: the payloads learn, they do not name
    assert "127.0.0.1" not in fold.replace and "127.0.0.1" not in retry.replace
    factory = factory_expression(retry)
    # the lesson table names no provider at all; the fold's revision adds none to what r1 already carried (its default
    # origin list, unchanged since 2027-01-01)
    for name in ("xingchi", "agentrouter", "keyruo", "omniai", "unorelay", "21128"):
        assert name not in factory.lower(), name
        assert fold.replace.lower().count(name) == engine._FOLD_R1.lower().count(name), name
    # a build patched by 2.3.5 (the fold r1 in both executor copies, the retry r5) becomes a fresh apply
    fresh, old = tmp_path / "fresh", tmp_path / "old"
    for name in ("6492.js", "8553.js"):
        (fresh / "chunks").mkdir(parents=True, exist_ok=True)
        (old / "chunks").mkdir(parents=True, exist_ok=True)
        (fresh / "chunks" / name).write_text(METHOD_STOCK.replace(fold.find, fold.replace), encoding="utf-8", newline="")
        (old / "chunks" / name).write_text(METHOD_STOCK.replace(fold.find, engine._FOLD_R1), encoding="utf-8", newline="")
    assert state_for(scan(old, [fold]), FOLD).state == "dead-anchor", "the live build before this revision"
    # the walk rewrites r1 first; apply then finds the catalogue's payload already there and writes nothing more
    assert sorted(apply(old, [fold], ids=[FOLD], check=ok_check())) == ["chunks/6492.js", "chunks/8553.js"]
    for name in ("6492.js", "8553.js"):
        assert read(old / "chunks" / name) == read(fresh / "chunks" / name) == METHOD_STOCK.replace(fold.find, fold.replace)
    assert state_for(scan(old, [fold]), FOLD).state == "applied"
    assert apply(old, [fold], ids=[FOLD], check=ok_check()) == []
    # the retry: a fixture carrying r5, and one carrying r4, walk to r6
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))["account"]
    for older in (engine._PRE_RETRY_R5, engine._PRE_RETRY_R4):
        texts = {"3904.js": fixture.replace(retry.find, older)}
        assert engine._migrate_texts(texts, list(catalog.values())) >= 1
        assert retry.replace in texts["3904.js"] and older not in texts["3904.js"]
    # every earlier revision still reaches the catalogue's bytes, and nothing new is left out
    for pid, old_bytes, new_bytes in engine._MIGRATIONS:
        if pid in (FOLD, RETRY):
            assert new_bytes in catalog[pid].replace, (pid, len(old_bytes))
    assert ("precontent-retry-once", engine._PRE_RETRY_R4, engine._PRE_RETRY_R6) in engine._MIGRATIONS
    assert ("precontent-retry-once", engine._PRE_RETRY_R5, engine._PRE_RETRY_R6) in engine._MIGRATIONS


def test_real_executor_leaves_a_key_with_a_lesson_unfolded(catalog, tmp_path):
    """The stock executor loop, patched like a real apply, with the wrapper's own lesson table: a history over the
    size to a folding origin reaches the wire unfolded for that key, folded for every other."""
    by = catalog
    node = app_paths.which_on_path("node")
    if not node:
        import pytest
        pytest.skip("node not installed")
    p = by[FOLD]
    src = _stock("server/chunks/8553.js", by)
    assert src.count(p.find) == 1
    method = _method(src.replace(p.find, p.replace))
    assert method.count(p.replace) == 1
    script = ("const assert=require('node:assert/strict');const METHOD=" + json.dumps(method)
              + ";const T=" + factory_expression(by[RETRY]) + ";" + r'''
const http=require('node:http'),os=require('node:os'),path=require('node:path');
process.env.APPDATA=path.join(os.tmpdir(),'fold-adapt-probe-'+process.pid);
assert.equal(globalThis.$9rFoldAdapt,T,'one table per process');
let seen=[],fail=0,logs=[];
const server=http.createServer((req,res)=>{let b='';req.on('data',c=>b+=c);req.on('end',()=>{
  seen.push(JSON.parse(b));
  res.writeHead(fail>0?502:200,{'content-type':'application/json'});res.end('{}');fail=Math.max(0,fail-1)})});
const d={cI:{},DR:x=>x||{attempts:0,delayMs:0},pH:1000,gx:{BAD_GATEWAY:502}},g={s(){}};
let fetches=0;
// the executor addresses the provider URL; only the transport is pointed at the local recorder
const f={proxyAwareFetch:(u,o)=>{fetches++;return fetch(`http://127.0.0.1:${server.address().port}${new URL(u).pathname}`,o)}};
const Base=new Function('d','e','f','g','h','i','return class{'+METHOD+'}')(d,{},f,g,{},{});
let url;
class Exec extends Base{
  constructor(){super();this.provider='openai-compatible-chat-fixture';this.config={timeoutMs:1000,retry:{502:{attempts:3,delayMs:5}}}}
  getFallbackCount(){return 1}
  buildUrl(){return url}
  transformRequest(a,b){return b}
  buildHeaders(){return {}}
  shouldRetry(){return false}
}
''' + BUILDERS + r'''
const send=async(u,b,model='m')=>{url=u;seen=[];logs=[];await new Exec().execute({model,body:b,stream:true,credentials:{},
  signal:new AbortController().signal,proxyOptions:null,providerOverrides:null,
  log:{info:(t,m)=>logs.push(t+' '+m),debug:(t,m)=>logs.push('debug '+t+' '+m)}});return seen[0]};
const calls_=b=>b.input.filter(x=>/_call$/.test(x.type)).length;
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const X='https://api.xingchiapi.com/v1/responses',K='https://api.keyruo.com/v1/responses';
  const long=agent(140),KEY='https://api.xingchiapi.com|m';
  let got=await send(X,long);
  assert.equal(calls_(got),0,'folded as before');
  assert.deepEqual(logs.filter(x=>x.startsWith('TURN-FOLD ')).map(x=>x.slice(0,32)),['TURN-FOLD 140 turns -> 1 | 140 r']);
  assert.equal(T.folded.get(KEY),1,'the fold was counted for its key');
  // a lesson for that key: it goes out unfolded, nothing else changes
  T.learn(KEY,null);
  got=await send(X,long);
  assert.equal(calls_(got),140,'the wire carries what the client sent');
  assert.deepEqual(got.input,long.input);assert.equal(T.folded.get(KEY),1,'no fold on that request');
  assert.equal(T.skips.get(KEY),1,'and one skip');
  assert.equal(logs.filter(x=>x.includes('left unfolded: 140 turns over the size 80 for '+KEY)).length,1,'one line through the executor logger');
  got=await send(X,long,'gpt-6.1-sol');
  assert.equal(calls_(got),0,'another model on the origin: folded');
  got=await send(K,long);
  assert.equal(calls_(got),0,'another origin: folded');
  process.env['9R_TURN_FOLD_ADAPT']='0';
  got=await send(X,long);
  assert.equal(calls_(got),0,'switch off: folded, whatever the table says');
  assert.equal(T.skips.get(KEY),1,'and not counted as skipped');
  delete process.env['9R_TURN_FOLD_ADAPT'];
  // a retry of the same attempt is decided per attempt too: still unfolded
  fail=1;fetches=0;got=await send(X,long);
  assert.equal(fetches,2);assert.ok(seen.every(x=>calls_(x)===140));
  console.log('FOLD-ADAPT-EXEC-OK');
  server.closeAllConnections();server.close();
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{server.closeAllConnections?.();server.close()});
''')
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0 and "FOLD-ADAPT-EXEC-OK" in r.stdout, r.stderr[-3000:] or r.stdout[-3000:]
