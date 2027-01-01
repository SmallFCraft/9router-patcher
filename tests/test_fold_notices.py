"""The fold and the notices a client puts between tool rounds (2027-01-02), offline — no provider is called.

Codex thread `01a2d1df-…` on 2027-01-02 01:58, Xingchi behind UnoRelay: `[TURN-FOLD] 151 turns -> 151 | 146 rounds folded |
560 -> 414 items`, then `400 session_turn_limit_exceeded … This conversation has reached 105 model turns`. The thread's
rollouts hold, after nearly every tool output, a developer message — `<current_time_reminder>It is … UTC.</current_time_reminder>`,
at times `<command_sessions>…</command_sessions>` — 217 of 735 items. The fold turned every `[call, output]` into one assistant
message, but a developer message is not a model turn and ends the run, so no two folded rounds were ever adjacent: each stayed a
turn of its own for the router's count and for the gateway's. Threads without those notices fold as designed (111 -> 23).

r3: a notice that sits right before a round that folds moves into that round's record (`\\n[developer]\\n<text>`, after the
result), so the rounds become adjacent and merge. Into the NEXT round, never the previous one: a record once sent never changes,
and the newest notice — the one before the model's own turn — stays what the client wrote. Nothing is dropped; a notice that
precedes anything else (a user message, a final answer, a round that cannot fold) stays where it is. Which developer messages
count is `9R_TURN_FOLD_NOTICES` (a regular expression on the start of the text; off = the r2 fold).

Every probe runs the catalogue's own bytes on synthetic histories in the Codex shape."""
import json
import subprocess

import app_paths
import engine
from engine import apply, scan
from test_catalog_05123 import catalog, run_js  # noqa: F401  (fixture)
from test_engine import ok_check, read, state_for
from test_turn_fold import BUILDERS, FOLD, METHOD_STOCK, _method, _stock, fold_function

X = "https://api.xingchiapi.com/v1/responses"


def arrow_of(text: str) -> str:
    """The arrow function inside a fold payload, without its arguments."""
    return text[text.index("{b=") + 3:text.index(")(b,(()=>{")] + ")"


def prelude(catalog, previous: bool = False) -> str:
    """fold = the catalogue's fold; old = the revision before it when `previous`."""
    out = ("const logs=[];const fold=(b,u,m)=>(" + fold_function(catalog[FOLD])
           + ")(b,u,'openai-compatible-responses-x',x=>logs.push(x),m);\n")
    if previous:
        out += "const old=(b)=>(" + arrow_of(engine._FOLD_R2) + ")(b,'" + X + "','openai-compatible-responses-x',()=>{});\n"
    return out


NOTICE_BUILDERS = r'''
const notice=t=>({type:'message',role:'developer',content:[{type:'input_text',text:t}]});
const time=i=>notice(`<current_time_reminder>It is 2027-01-02 0${i%10}:${String(i%60).padStart(2,'0')}:00 UTC.</current_time_reminder>`);
const sessions=()=>notice('<command_sessions>none</command_sessions>');
const instructions=()=>notice('<developer_instructions># Instructions Be extremely persistent.</developer_instructions>');
// the reported shape: a time reminder after every round, a command_sessions notice after every seventh
const codex=(rounds,per=0)=>{const input=[user('task')];for(let i=1;i<=rounds;i++){if(per&&i%per===1&&i>1)input.push(user('next '+i));
  input.push(call(i),out(i));if(i%7===0)input.push(sessions());input.push(time(i))}
  return {model:'m',instructions:'sys',input,stream:true,store:false}};
const textOf=i=>(i.content||[]).map(p=>p.text||'').join('');
const devs=b=>b.input.filter(x=>x.role==='developer');
'''


def test_the_reported_shape_r2_left_every_round_a_turn_of_its_own_r3_merges_them(catalog, tmp_path):
    run_js(tmp_path, prelude(catalog, previous=True) + BUILDERS + NOTICE_BUILDERS + r'''
const X=__X__,b=codex(120),snapshot=JSON.stringify(b);
// r2 (live from 01:45 until this revision): the fold runs and changes nothing the gateway counts
const o2=old(b);
assert.equal(turnsOf({input:b.input}),120);
assert.equal(turnsOf(o2),120,'r2: 120 turns before, 120 after — the 01:58:45 refusal');
assert.equal(folded(o2).length,120);assert.equal(devs(o2).length,137,'every notice still between the records');
// r3: the rounds are adjacent once the notices between them travel with the round that follows
const o=fold(b,X);
assert.notEqual(o,b);
assert.equal(turnsOf(o),1,'one model turn for the whole run of rounds');
assert.equal(folded(o).length,120);
assert.equal(o.input.length,1+120+1,'user, 120 records, the newest notice');
// record 1 has no notice before it; record i carries the reminder that followed round i-1
assert.equal(text(folded(o)[0]),'[tool call shell id=c1]\n{"cmd":"ls"}\n[tool result id=c1]\nr1');
for(const i of [2,3,60,120]){const t=text(folded(o)[i-1]);
  assert.ok(t.startsWith(`[tool call shell id=c${i}]\n{"cmd":"ls"}\n[tool result id=c${i}]\nr${i}\n[developer]\n`),t);
  assert.ok(t.endsWith(textOf(time(i-1))),'record '+i+' carries the notice before it: '+t)}
// round 7 was followed by a sessions notice and a time notice: both travel, in their order
assert.ok(text(folded(o)[7]).endsWith('\n[developer]\n<command_sessions>none</command_sessions>\n[developer]\n'+textOf(time(7))));
// the newest notice — the one before the model's own turn — is the client's developer message, untouched, last
assert.equal(o.input[o.input.length-1],b.input[b.input.length-1],'the same object, in the same place');
assert.equal(devs(o).length,1);
assert.equal(JSON.stringify(b),snapshot,'the caller body is never touched');
assert.deepEqual(logs,['120 turns -> 1 | 120 rounds folded | 378 -> 122 items | 136 notices folded']);
// folding the folded body is a no-op: a record is final when it is written
assert.equal(fold(o,X),o);assert.equal(logs.length,1);
'''.replace("__X__", json.dumps(X)))


def test_what_travels_and_what_stays(catalog, tmp_path):
    run_js(tmp_path, prelude(catalog) + BUILDERS + NOTICE_BUILDERS + r'''
const X=__X__;
// a notice before a round with reasoning: the thought stays first, the notice last
const head=[user('go'),think(1,'plan 1'),call(1),out(1),time(1),think(2,'plan 2'),call(2),out(2),time(2)];
let b={input:[...head,...Array.from({length:90},(_,i)=>[call(30+i),out(30+i),time(30+i)]).flat()]};
let o=fold(b,X);
assert.equal(text(folded(o)[0]),'[thought]\nplan 1\n[tool call shell id=c1]\n{"cmd":"ls"}\n[tool result id=c1]\nr1');
assert.equal(text(folded(o)[1]),'[thought]\nplan 2\n[tool call shell id=c2]\n{"cmd":"ls"}\n[tool result id=c2]\nr2\n[developer]\n'+textOf(time(1)));
assert.equal(turnsOf(o),1);
// instructions are not notices: right before a round they stay a developer message and still end the run
const mid=[instructions(),time(0),user('go'),...Array.from({length:60},(_,i)=>[call(i+1),out(i+1),time(i+1)]).flat(),instructions(),
  ...Array.from({length:60},(_,i)=>[call(i+61),out(i+61),time(i+61)]).flat()];
o=fold({input:mid},X);
assert.equal(o.input[0],mid[0],'the opening instructions stay first');assert.equal(o.input[1],mid[1],'and the notice behind them');
assert.deepEqual(devs(o).map(textOf),[textOf(mid[0]),textOf(mid[1]),textOf(time(60)),textOf(instructions()),textOf(time(120))]);
assert.equal(turnsOf(o),2,'the instructions in the middle still separate the two runs');
// a notice that precedes a user message, a final answer, a round that cannot fold, or nothing at all: stays
const stay=[user('go'),...Array.from({length:40},(_,i)=>[call(i+1),out(i+1),time(i+1)]).flat(),time(999),user('next'),
  ...Array.from({length:40},(_,i)=>[call(i+41),out(i+41)]).flat(),time(500),say(999,'done'),time(998),
  think(200,''),call(200),{type:'function_call_output',call_id:'c200',output:image},
  ...Array.from({length:40},(_,i)=>[call(i+300),out(i+300)]).flat(),time(777)];
o=fold({input:stay},X);
assert.deepEqual(devs(o).map(textOf),[textOf(time(40)),textOf(time(999)),textOf(time(500)),textOf(time(998)),textOf(time(777))],
  'five notices had no foldable round right after them');
assert.equal(o.input[o.input.length-1],stay[stay.length-1],'the newest notice is last, the same object');
// the unfoldable round stays whole, the notice and the reasoning before it in their places
const k=o.input.findIndex(x=>x.type==='function_call'&&x.call_id==='c200');
assert.equal(textOf(o.input[k-2]),textOf(time(998)));assert.equal(o.input[k-1].type,'reasoning');
assert.equal(o.input[k+1].type,'function_call_output');
assert.equal(turnsOf(o),5);
// every item that is not a record is the client's own object, and the client's order is kept
const gone=new Set(devs({input:stay}).filter(x=>!devs(o).includes(x)));
assert.deepEqual(o.input.filter(x=>!folded({input:[x]}).length),stay.filter(x=>o.input.includes(x)));
assert.equal(gone.size,39,'time(1..39) travelled; the five behind them had no foldable round after them');
// a history within the size is the very same object, notices and all
const small=codex(40);assert.equal(fold(small,X),small);
assert.equal(logs.filter(l=>l.includes('turns ->')).length,3);
'''.replace("__X__", json.dumps(X)))


def test_a_record_with_a_notice_still_opens_like_a_record(catalog, tmp_path):
    """Both reply-side guards (9router's and UnoRelay's) know a record by its opening and its result line."""
    run_js(tmp_path, prelude(catalog) + BUILDERS + NOTICE_BUILDERS + r'''
const X=__X__,b=codex(100,9),o=fold(b,X);
assert.equal(o.input.filter(x=>x.role==='user').length,12,'a user message before every ninth round still separates');
assert.equal(turnsOf(o),12);
for(const r of folded(o)){const t=r.content[0].text;
  assert.ok(t.startsWith('[tool call ')||t.startsWith('[thought]'),t.slice(0,40));
  assert.ok(t.includes('[tool result id='),'the result line is still there');
  assert.equal(r.type,'message');assert.equal(r.role,'assistant');assert.equal(r.id,undefined);assert.equal(r.content.length,1);
  assert.equal(r.content[0].type,'output_text')}
// 12 records have no notice behind them: round 1 and every round behind a user message; the other 88 carry one
assert.equal(folded(o).filter(r=>!r.content[0].text.includes('\n[developer]\n')).length,12);
assert.ok(folded(o).filter((r,i)=>i%9!==0).every(r=>r.content[0].text.includes('\n[developer]\n')),'the notices travelled');
assert.ok(folded(o).every(r=>!r.content[0].text.startsWith('[developer]')),'none opens with the notice');
'''.replace("__X__", json.dumps(X)))


def test_the_knob(catalog, tmp_path):
    run_js(tmp_path, prelude(catalog, previous=True) + BUILDERS + NOTICE_BUILDERS + r'''
const X=__X__,b=codex(90,0),N=devs(b).length;
assert.equal(N,102,'90 time reminders and 12 sessions notices');
// off: the r2 fold, item for item
for(const v of ['off','none','false','0','no',' OFF ']){
  const o=withEnv({'9R_TURN_FOLD_NOTICES':v},()=>fold(b,X));
  assert.deepEqual(o,old(b),'switch off = r2: '+v);assert.equal(folded(o).length,90);assert.equal(turnsOf(o),90);
  assert.equal(devs(o).length,N)}
// unset and blank: the two Codex notices
for(const vars of [{},{'9R_TURN_FOLD_NOTICES':''}]){
  const o=withEnv(vars,()=>fold(b,X));assert.equal(turnsOf(o),1);assert.equal(devs(o).length,1)}
// junk is not a switch: a pattern that is not a regular expression keeps the default
for(const v of ['(','[','*','\\','(?i)','^(']){
  const o=withEnv({'9R_TURN_FOLD_NOTICES':v},()=>fold(b,X));
  assert.equal(turnsOf(o),1,'junk keeps the default: '+JSON.stringify(v));assert.equal(devs(o).length,1)}
// a pattern of one's own: only what it names travels — and a sessions notice has a time notice, not a round, behind it
let o=withEnv({'9R_TURN_FOLD_NOTICES':'^<command_sessions>'},()=>fold(b,X));
assert.equal(turnsOf(o),90,'the time reminders stay between the rounds');assert.equal(devs(o).length,N);
assert.ok(folded(o).every(r=>!r.content[0].text.includes('[developer]')));
// the literal form, with flags; a global flag must not make the rule alternate
o=withEnv({'9R_TURN_FOLD_NOTICES':'/^<CURRENT_TIME_REMINDER>/ig'},()=>fold(b,X));
assert.equal(turnsOf(o),13,'the sessions notices stay between the rounds: the pattern names the time tag only');assert.equal(devs(o).length,13);
// leading space before the tag is tolerated by the match; the text is kept as written
const spaced={input:[user('go'),call(1),out(1),notice('  <current_time_reminder>x</current_time_reminder>'),call(2),out(2),
  ...Array.from({length:90},(_,i)=>[call(i+3),out(i+3)]).flat()]};
o=fold(spaced,X);
assert.ok(text(folded(o)[1]).endsWith('\n[developer]\n<current_time_reminder>x</current_time_reminder>'));
assert.equal(text(folded(o)[0]),'[tool call shell id=c1]\n{"cmd":"ls"}\n[tool result id=c1]\nr1');
// read on every call
withEnv({'9R_TURN_FOLD_NOTICES':'off'},()=>assert.equal(turnsOf(fold(b,X)),90));
assert.equal(turnsOf(fold(b,X)),1);
// a developer message that is not all text (an image part) is never a notice
const pic={input:[user('go'),call(1),out(1),{type:'message',role:'developer',content:[{type:'input_text',text:'<current_time_reminder>a'},
  {type:'input_image',image_url:'data:image/png;base64,AAA'}]},...Array.from({length:90},(_,i)=>[call(i+2),out(i+2)]).flat()]};
o=fold(pic,X);assert.equal(devs(o).length,1);assert.equal(o.input[2].content.length,2);
'''.replace("__X__", json.dumps(X)))


def test_catalogue_carries_r3_and_every_earlier_fold_walks_to_it(catalog, tmp_path):
    fold = catalog[FOLD]
    assert engine._FOLD_R3 == fold.replace and engine._FOLD_R2 != fold.replace and engine._FOLD_R1 != fold.replace
    assert ("turn-fold-tool-history", engine._FOLD_R2, engine._FOLD_R3) in engine._MIGRATIONS
    assert ("turn-fold-tool-history", engine._FOLD_R1, engine._FOLD_R3) in engine._MIGRATIONS
    assert not [e for e in engine._MIGRATIONS if e[0] == FOLD and e[2] != engine._FOLD_R3], "no entry ends at r1 or r2"
    for token in ("9R_TURN_FOLD_NOTICES", "current_time_reminder", "command_sessions", "9R_TURN_FOLD_ADAPT", "9R_TURN_FOLD_WINDOW"):
        assert token in fold.why, token
    assert fold.replace.count("9R_TURN_FOLD_NOTICES") == 1, "the revision test of test_engine reads tokens"
    assert fold.replace.count("9R_TURN_FOLD_WINDOW") == 1
    assert fold.find == "directFetch:l=null}){let m=this.getFallbackCount()"
    assert fold.replace.startswith("directFetch:l=null}){b=(($9b,$9u,$9p,$9l,$9dl)=>{try{")
    assert fold.replace.endswith('$9m):i?.debug?.("TURN-FOLD",$9m))},a);let m=this.getFallbackCount()')
    # the revision adds the notice rule and nothing else
    for token in ("$9isN($9it)){$9th.push($9it)", "$9isN($9t)", "[developer]\\n", "notices folded"):
        assert fold.replace.count(token) == 1, token
    assert "127.0.0.1" not in fold.replace
    # no provider is named by the notice rule
    for name in ("xingchi", "agentrouter", "keyruo", "omniai", "unorelay", "21128"):
        assert fold.replace.lower().count(name) == engine._FOLD_R2.lower().count(name), name
    # a build patched by the 01:45 revision (r2) and one patched before it (r1) become a fresh apply
    fresh, old2, old1 = tmp_path / "fresh", tmp_path / "old2", tmp_path / "old1"
    for name in ("6492.js", "8553.js"):
        for build in (fresh, old2, old1):
            (build / "chunks").mkdir(parents=True, exist_ok=True)
        (fresh / "chunks" / name).write_text(METHOD_STOCK.replace(fold.find, fold.replace), encoding="utf-8", newline="")
        (old2 / "chunks" / name).write_text(METHOD_STOCK.replace(fold.find, engine._FOLD_R2), encoding="utf-8", newline="")
        (old1 / "chunks" / name).write_text(METHOD_STOCK.replace(fold.find, engine._FOLD_R1), encoding="utf-8", newline="")
    rels = ["chunks/6492.js", "chunks/8553.js"]
    for build in (old2, old1):
        assert state_for(scan(build, [fold]), FOLD).state == "dead-anchor", "a build patched before this revision"
        assert sorted(apply(build, [fold], ids=[FOLD], check=ok_check())) == rels
        for name in ("6492.js", "8553.js"):
            assert read(build / "chunks" / name) == read(fresh / "chunks" / name)
        assert state_for(scan(build, [fold]), FOLD).state == "applied"
        assert apply(build, [fold], ids=[FOLD], check=ok_check()) == []


def test_real_executor_sends_the_notices_inside_the_records(catalog, tmp_path):
    """The stock executor loop, patched like a real apply: on the wire the notices sit inside the records and the
    history has one model turn per run of rounds, not one per round; with the knob off, the r2 wire."""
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
    script = "const assert=require('node:assert/strict');const METHOD=" + json.dumps(method) + r'''
const http=require('node:http');
let seen=[],logs=[];
const server=http.createServer((req,res)=>{let b='';req.on('data',c=>b+=c);req.on('end',()=>{
  seen.push(JSON.parse(b));
  res.writeHead(200,{'content-type':'application/json'});res.end('{}')})});
const d={cI:{},DR:x=>x||{attempts:0,delayMs:0},pH:1000,gx:{BAD_GATEWAY:502}},g={s(){}};
// the executor addresses the provider URL; only the transport is pointed at the local recorder
const f={proxyAwareFetch:(u,o)=>fetch(`http://127.0.0.1:${server.address().port}${new URL(u).pathname}`,o)};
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
''' + BUILDERS + NOTICE_BUILDERS + r'''
const send=async(u,b,model='m')=>{url=u;seen=[];logs=[];await new Exec().execute({model,body:b,stream:true,credentials:{},
  signal:new AbortController().signal,proxyOptions:null,providerOverrides:null,
  log:{info:(t,m)=>logs.push(t+' '+m),debug:(t,m)=>logs.push('debug '+t+' '+m)}});return seen[0]};
const foldLines=()=>logs.filter(x=>x.startsWith('TURN-FOLD '));
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const X='https://api.xingchiapi.com/v1/responses',K='https://api.keyruo.com/v1/responses',b=codex(130),snapshot=JSON.stringify(b);
  const BEFORE=1+130*2+130+18,AFTER=1+130+1,NOTICES=148-1;
  let got=await send(X,b);
  assert.equal(byType(got,/_call$|_output$|^reasoning$/).length,0,'folded');
  assert.equal(turnsOf(got),1,'one model turn on the wire, where the client sent 130');
  assert.equal(got.input.filter(x=>x.role==='developer').length,1,'only the newest notice is still a developer message');
  assert.equal(got.input.length,AFTER);
  assert.equal(got.input[1].content[0].text,'[tool call shell id=c1]\n{"cmd":"ls"}\n[tool result id=c1]\nr1');
  assert.ok(got.input[2].content[0].text.endsWith('\n[developer]\n'+textOf(time(1))));
  assert.deepEqual(foldLines(),[`TURN-FOLD 130 turns -> 1 | 130 rounds folded | ${BEFORE} -> ${AFTER} items | ${NOTICES} notices folded`]);
  assert.equal(JSON.stringify(b),snapshot,'the body the caller holds is not modified');
  // another origin that folds: the same
  got=await send(K,b,'gpt-6.1-sol');assert.equal(turnsOf(got),1);
  // with the knob off: the notices stay between the rounds, every round its own turn — the r2 wire
  process.env['9R_TURN_FOLD_NOTICES']='off';
  got=await send(X,b);
  assert.equal(turnsOf(got),130);assert.equal(got.input.filter(x=>x.role==='developer').length,148);
  assert.deepEqual(foldLines(),[`TURN-FOLD 130 turns -> 130 | 130 rounds folded | ${BEFORE} -> ${BEFORE-130} items`]);
  delete process.env['9R_TURN_FOLD_NOTICES'];
  // within the size nothing is touched
  got=await send(X,codex(60));assert.deepEqual(got.input,codex(60).input);assert.deepEqual(foldLines(),[]);
  // every other destination receives the body untouched
  got=await send('https://agentrouter.org/v1/responses',b);
  assert.deepEqual(got.input,b.input);assert.equal(turnsOf(got),130);
  console.log('FOLD-NOTICE-EXEC-OK');
  server.closeAllConnections();server.close();
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{server.closeAllConnections?.();server.close()});
'''
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0 and "FOLD-NOTICE-EXEC-OK" in r.stdout, r.stderr[-3000:] or r.stdout[-3000:]
