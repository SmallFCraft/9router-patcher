"""Xingchi counts model turns across the whole history of a Responses request (turn-window-xingchi).

Report 2026-12-12 16:30:19 and 17:31:34: agentic conversations of 591 and 575 messages were refused by
api.xingchiapi.com with 400 session_turn_limit_exceeded ("This conversation has reached 100 model
turns. Run /compact ... or /new") on every key of the provider, each costing about 4 s and a 5 s model
lock, before the combo moved on.

What the gateway counts was measured on 2026-12-12 at 18:15, through this router, with synthetic
bodies of tiny tool rounds: every model turn in the body, whatever the user turns (a model turn is a
run of reasoning, function_call and assistant message items; function_call_output does not count).
104 turns split 52 + 52 over two user turns were accepted and 105 were refused (35 + 35 + 35, and
58 + 57); a Claude Code session in the router logs passed at 104 turns and was refused at 105. That
session held one or two user turns (a stop hook keeps it going), which is why the first revision
(2.2.26.17, a cap per user turn) left it untouched and it was refused again at 18:02:02.

turn-window-xingchi now caps the whole history of a Responses body sent to the three Xingchi origins
at 9R_XINGCHI_TURN_WINDOW (80) model turns: the oldest turns and their tool results go, the opening
messages, every other item and the newest turns stay, and the cut moves in steps so the prompt prefix
is stable between steps. A body with at most 80 model turns is not touched.

The executor method below is the real one from the installed build, run against a local server that
only records what it is sent; no provider is involved."""
import json
import subprocess

import pytest

import app_paths
import engine
from engine import PatchError, scan
from test_catalog_05123 import catalog, run_js  # noqa: F401  (fixture)
from test_engine import ok_check, read, state_for, write
from test_response_header_timeout import EXEC_HEAD, EXEC_TAIL

EXECUTORS = ("server/chunks/9696.js", "server/app/api/v1/systemone/route.js")
XINGCHI = "https://api.xingchiapi.com/v1/responses"
TAIL = ",v=this.buildHeaders(e,c,t,a,u);"
ARGS = ")(this.transformRequest(a,b,c,e),t,this.provider)"


@pytest.fixture(autouse=True)
def backup_root(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir()
    monkeypatch.setattr(engine, "BACKUP_ROOT", root)


def patches():
    return {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}


def window_function(patch) -> str:
    """The arrow function inside the patch, without its arguments."""
    r = patch.replace
    return r[len("u=("):r.index(ARGS)]


def superseded_functions(pid: str, by) -> list[str]:
    """Earlier revisions of the patch payload that a long-lived install may still carry."""
    p = by[pid]
    return [old for owner, old, new in engine._MIGRATIONS
            if owner == pid and new in p.replace and old not in p.replace]


def _stock(rel: str, by) -> str:
    """A file of the installed build with the two executor patches undone (skips without a build)."""
    try:
        src = (engine.build_dir() / rel).read_text(encoding="utf-8")
    except (OSError, AttributeError):
        pytest.skip("installed build not available")
    for pid in ("turn-window-xingchi", "response-header-timeout-no-retry"):
        p = by[pid]
        for payload in [p.replace] + ["u=(" + old + ARGS + TAIL for old in superseded_functions(pid, by)]:
            if payload in src:
                src = src.replace(payload, p.find)
    return src


def _method(src: str) -> str:
    start = src.index(EXEC_HEAD)
    return src[start:src.index(EXEC_TAIL, start) + len(EXEC_TAIL)]


def _run(script: str) -> None:
    node = app_paths.which_on_path("node")
    if not node:
        pytest.skip("node not installed")
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0 and "TURN-WINDOW-EXEC-OK" in r.stdout, r.stderr[-3000:] or r.stdout[-3000:]


def test_anchor_is_stock_code_right_after_the_transform_hook(catalog):
    by = catalog
    p = by["turn-window-xingchi"]
    assert p.find == "u=this.transformRequest(a,b,c,e)" + TAIL
    assert p.replace == "u=(" + window_function(p) + ARGS + TAIL
    assert p.group == p.id, "one standalone patch: its anchor sits in two copies of the base executor"
    # independent of the PatchBay wrapper, which lives inside transformRequest itself
    q = by["tools-cap-patchbay"]
    assert p.order > q.order
    for other in by.values():
        if other.id == p.id:
            continue
        assert p.find not in other.find and other.find not in p.find, other.id
        assert p.find[:24] not in other.replace, other.id


@pytest.mark.parametrize("rel", EXECUTORS)
def test_anchor_is_present_once_in_each_copy_of_the_base_executor(catalog, rel):
    by = catalog
    src = _stock(rel, by)
    assert src.count(by["turn-window-xingchi"].find) == 1
    assert by["turn-window-xingchi"].find in _method(src)


def test_both_copies_of_the_executor_carry_the_same_method(catalog):
    texts = [_method(_stock(rel, catalog)) for rel in EXECUTORS]
    assert texts[0] == texts[1]


def test_window_function(catalog, tmp_path):
    run_js(tmp_path, "const win=(b,u,p='openai-compatible-chat-fixture')=>(" + window_function(catalog["turn-window-xingchi"])
           + ")(b,u,p);\n" + r'''
const X='https://api.xingchiapi.com/v1/responses';
const user=(t='task')=>({type:'message',role:'user',content:[{type:'input_text',text:t}]});
const call=i=>({type:'function_call',call_id:'c'+i,name:'Read',arguments:'{}'});
const out=i=>({type:'function_call_output',call_id:'c'+i,output:'r'+i});
const think=i=>({type:'reasoning',id:'rs_'+i,summary:[{type:'summary_text',text:'plan'+i}],encrypted_content:'enc'+i});
const say=i=>({type:'message',role:'assistant',content:[{type:'output_text',text:'step '+i}]});
const rng=(a,b)=>{let o=[];for(let i=a;i<b;i++)o.push(call(i),out(i));return o};
const text=x=>x.content?.[0]?.text;
// agentic loop: one user message, then n model turns; every third turn opens with reasoning and a text item
const agent=(n,k=3)=>{const input=[user()];for(let i=1;i<=n;i++){if(i%k===0)input.push(think(i),say(i));input.push(call(i),out(i))}
  return {model:'m',instructions:'sys',input,tools:[{type:'function',name:'Read',parameters:{}}],stream:true,store:false}};
// a history of `turns` user turns, each answered by `per` tool rounds
const chat=(turns,per=1)=>({input:Array.from({length:turns},(_,t)=>[user('q'+t),
  ...Array.from({length:per},(_,k)=>[call(t*1000+k),out(t*1000+k)]).flat()]).flat()});
// the body the gateway refused at 18:15: n + m tool rounds split over two user turns
const two=(n,m)=>({input:[user('A'),...rng(0,n),say('done'),user('B'),...rng(1000,1000+m)]});
const calls=b=>b.input.filter(x=>x.type==='function_call').map(x=>x.call_id);
const outs=b=>b.input.filter(x=>x.type==='function_call_output');
const users=b=>b.input.filter(x=>x.type==='message'&&x.role==='user');
const wellFormed=b=>outs(b).every(o=>calls(b).includes(o.call_id));
const subsequence=(o,b)=>{let j=-1;return o.input.every(x=>{j=b.input.indexOf(x,j+1);return j>=0})};
// model turns, counted the way the gateway counts them
const turnsOf=b=>{let t=0,prev=0;for(const x of b.input){const c=x.type==='message'?(x.role==='user'?1:x.role==='assistant'?2:0):(x.type==='reasoning'||/_call$/.test(x.type))?2:/_output$/.test(x.type)?3:0;if(c===2&&prev!==2)t++;prev=c}return t};
const firstCall=n=>calls(win(agent(n),X))[0];
const whole=(o,b,msg)=>{assert.ok(subsequence(o,b),msg);assert.ok(wellFormed(o),msg);assert.ok(turnsOf(o)<=80,msg)};

// --- within the cap: the very same object
for(const n of [0,1,79,80]){const b=agent(n);assert.equal(win(b,X),b,'n='+n)}
// --- one user turn with 100 model turns: the task plus the newest 68 (window 80, step 16: 100 - 2*16)
let b=agent(100),snapshot=JSON.stringify(b),o=win(b,X);
assert.notEqual(o,b);
assert.equal(JSON.stringify(b),snapshot,'the request body is never mutated (request log + retry source)');
assert.equal(o.input[0],b.input[0],'the message that opens the history is kept');
assert.equal(o.instructions,'sys');assert.equal(o.tools,b.tools);assert.equal(o.model,'m');assert.equal(o.store,false);
assert.equal(calls(o).length,68);
assert.equal(calls(o)[0],'c33');assert.equal(calls(o).at(-1),'c100');
assert.equal(o.input[1],b.input.find(x=>x.id==='rs_33'),'the window opens on the reasoning item of turn 33');
assert.deepEqual(o.input.slice(1),b.input.slice(b.input.indexOf(o.input[1])),'from the cut to the end, in order');
assert.ok(!o.input.some(x=>text(x)==='step 30')&&o.input.some(x=>text(x)==='step 33'),'text and reasoning of a dropped turn go with it');
assert.ok(o.input.filter(x=>x.type==='reasoning').every(x=>x.id.slice(3)%3===0),'reasoning items travel with their turn');
// --- the cut moves in steps of 16 turns: the prefix is byte-identical between steps
let prev=null,changes=0;
for(let n=81;n<=140;n++){const s=firstCall(n);if(s!==prev)changes++;prev=s}
assert.equal(changes,4);
for(const [n,c] of [[81,'c17'],[96,'c17'],[97,'c33'],[112,'c33'],[113,'c49']])assert.equal(firstCall(n),c,String(n));
const a1=win(agent(90),X).input,a2=win(agent(91),X).input;
assert.equal(JSON.stringify(a1.slice(0,-4)),JSON.stringify(a2.slice(0,-6)),'same prefix while the step does not move');
// --- the cap is on the whole history, as the gateway counts it: the body it refused, 58 + 57 rounds
b=two(58,57);assert.equal(turnsOf(b),116);o=win(b,X);
assert.equal(turnsOf(o),68);assert.equal(calls(o)[0],'c48');
assert.deepEqual(users(o).map(text),['A','B']);
assert.deepEqual(o.input.filter(x=>x.type==='message').map(text),['A','step done','B']);
assert.equal(o.input.length,1+2*10+1+1+2*57);
assert.deepEqual(o.input.slice(1,21),b.input.slice(97,117),'ten rounds of turn A, whole');
whole(o,b,'58 + 57');
// --- and 35 + 35 + 35 over three user turns
b={input:[user('A'),...rng(0,35),say('d1'),user('B'),...rng(1000,1035),say('d2'),user('C'),...rng(2000,2035)]};
assert.equal(turnsOf(b),107);o=win(b,X);
assert.equal(turnsOf(o),75);assert.equal(calls(o).length,73);assert.equal(calls(o)[0],'c32');
assert.deepEqual(users(o).map(text),['A','B','C']);whole(o,b,'35 x 3');
// --- many short user turns: the total is what is capped, every user message stays in order
for(const [t,per,kept,first] of [[2,80,80,'c1000'],[40,5,72,'c25003'],[60,2,72,'c24000']]){
  const h=chat(t,per);assert.ok(turnsOf(h)>80);o=win(h,X);
  assert.equal(calls(o).length,kept,t+' x '+per);assert.equal(calls(o)[0],first);
  assert.deepEqual(users(o).map(text),Array.from({length:t},(_,k)=>'q'+k,'q'+t));
  whole(o,h,t+' x '+per)}
for(const [t,per] of [[80,1],[1,80],[2,40]]){const h=chat(t,per);assert.equal(win(h,X),h,t+' x '+per)}
// --- a stop-hook session: a user message every two rounds, 300 rounds
b={input:[user('task')]};for(let i=0;i<300;i++){b.input.push(call(i),out(i));if(i%2===1)b.input.push(user('nudge'+i))}
o=win(b,X);
assert.equal(turnsOf(o),76);assert.equal(calls(o)[0],'c224');
assert.equal(text(users(o)[0]),'task');assert.equal(text(users(o).at(-1)),'nudge299');
assert.equal(users(o).length,71);
assert.ok(users(o).slice(1).every(u=>+text(u).slice(5)>=161),'the oldest user messages of the dropped part go first');
whole(o,b,'stop-hook session');
// --- user messages inside the kept turns: only user messages may go
b={input:[user('task')]};for(let i=0;i<100;i++)b.input.push(user('a'+i),user('b'+i),call(i),out(i));
o=win(b,X);
assert.equal(calls(o).length,68);assert.equal(outs(o).length,68);assert.equal(calls(o)[0],'c32');
assert.equal(users(o).length,73);assert.deepEqual(users(o).slice(0,3).map(text),['task','a0','b0']);
whole(o,b,'dense');
// --- the newest user turn is never cut
b={input:[user('task'),...rng(0,120),user('x1'),user('x2'),user('x3')]};
o=win(b,X);assert.deepEqual(users(o).map(text),['task','x1','x2','x3']);assert.equal(calls(o).length,72);whole(o,b,'trailing prompt');
// --- more than 80 user messages: the opening message and the newest turns, at most 80 user messages
b=chat(150,1);o=win(b,X);
assert.equal(calls(o).length,70);assert.equal(calls(o)[0],'c80000');
assert.equal(users(o).length,70);
assert.deepEqual(users(o).slice(0,2).map(text),['q0','q81']);assert.equal(text(users(o).at(-1)),'q149');
for(const c of calls(o).slice(1)){assert.equal(text(o.input[o.input.findIndex(x=>x.call_id===c)-1]),'q'+(+c.slice(1)/1000),'every later round follows its own message')}
assert.equal(o.input.at(-1),b.input.at(-1));whole(o,b,'150 short turns');
// --- user messages and other items inside the dropped part stay; assistant items there go
b={input:[{type:'message',role:'developer',content:[{type:'input_text',text:'dev'}]},user(),
          ...rng(1,21),user('note'),{type:'compaction',encrypted_content:'x'},...rng(21,101)]};
o=win(b,X);
assert.deepEqual(o.input.slice(0,4),b.input.slice(0,2).concat(b.input[42],b.input[43]));
assert.equal(calls(o)[0],'c33');assert.equal(calls(o).length,68);whole(o,b,'kept items of the dropped part');
// --- leading system and developer items stay in front of the original task
b=agent(100);
b.input.unshift({type:'message',role:'developer',content:[{type:'input_text',text:'dev'}]},
                {type:'message',role:'system',content:[{type:'input_text',text:'sys2'}]});
o=win(b,X);
assert.deepEqual(o.input.slice(0,3).map(x=>x.role),['developer','system','user']);
assert.equal(calls(o)[0],'c33');
// --- a tool result whose call lies before the cut is never forwarded
b=agent(100);b.input.push(out(1));
assert.equal(win(b,X),b,'an orphan result leaves the body as is, for the provider to answer');
b=chat(150,1);b.input.push({type:'function_call_output',call_id:'c5000',output:'again'});
assert.equal(win(b,X),b,'a result of a dropped turn stops the window');
// --- every length stays inside the cap
for(let n=81;n<=200;n+=7){const h=agent(n);whole(win(h,X),h,'n='+n)}
// --- other destinations, look-alike hosts, other provider families and non-Responses bodies: the same object
b=agent(140);
for(const url of ['https://agentrouter.org/v1/responses','https://api.xingchiapi.com.evil.example/v1',
                  'https://evil.example/api.xingchiapi.com/v1','http://api.xingchiapi.com/v1',
                  'https://apixingchiapi.com/v1','https://xingchiapi.com:444/v1','not a url',undefined,'']){
  assert.equal(win(b,url),b,String(url));
}
for(const url of ['https://api.xingchiapi.com','https://api.xingchiapi.com/v1/','https://XINGCHIAPI.COM/v1/responses',
                  'https://www.xingchiapi.com/v1/responses','https://xingchiapi.com/responses']){
  assert.notEqual(win(b,url),b,url);
}
for(const p of ['anthropic-compatible-x','openai-responses-x','workbuddy','openai-compatible','']){
  assert.equal(win(b,X,p),b,String(p));
}
for(const other of [{messages:[{role:'user',content:'q'}]},{input:'plain text'},{input:['a','b']},
                    {input:[{role:'user',content:'q'}]},{input:[user(),{type:'item_reference',id:'x'}]},
                    {input:[]},{},null,undefined,'str']){
  const c=structuredClone(other);
  assert.equal(win(c,X),c,JSON.stringify(other));
}
// --- 9R_XINGCHI_TURN_WINDOW: <=1 off, a smaller window keeps fewer turns, junk falls back to the default
for(const off of ['0','-5','1']){process.env['9R_XINGCHI_TURN_WINDOW']=off;const d=agent(140);assert.equal(win(d,X),d,off)}
process.env['9R_XINGCHI_TURN_WINDOW']='40';
assert.equal(calls(win(agent(100),X)).length,100-8*Math.ceil((100-40)/8),'window 40, step 8');
assert.equal(turnsOf(win(two(58,57),X)),36,'window 40, step 8 on the refused body: 116 - 10*8 turns');
process.env['9R_XINGCHI_TURN_STEP']='200';                       // never larger than the window
assert.equal(calls(win(agent(100),X)).length,36,'a step beyond the window is clamped to window/5');
for(const junk of ['abc','99999999999','1e30']){process.env['9R_XINGCHI_TURN_WINDOW']=junk;assert.equal(calls(win(agent(100),X)).length,68,junk)}
''')


@pytest.mark.parametrize("rel", EXECUTORS)
def test_real_executor_sends_the_windowed_body(catalog, rel):
    """The stock executor loop, patched like a real apply, decides per attempt: the Xingchi origin gets
    the capped history, on the first attempt and on a retry alike; nobody else notices."""
    by = catalog
    p = by["turn-window-xingchi"]
    src = _stock(rel, by)
    assert src.count(p.find) == 1
    method = _method(src.replace(p.find, p.replace))
    assert method.count(p.replace) == 1 and method.count("JSON.stringify(u)") == 1
    _run("const assert=require('node:assert/strict');const METHOD=" + json.dumps(method) + r'''
const http=require('node:http');
let seen=[],fail=0;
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
const user=(t='task')=>({type:'message',role:'user',content:[{type:'input_text',text:t}]});
const say=t=>({type:'message',role:'assistant',content:[{type:'output_text',text:t}]});
const round=(id,output)=>[{type:'function_call',call_id:id,name:'Read',arguments:'{}'},{type:'function_call_output',call_id:id,output}];
const agent=n=>({model:'m',instructions:'sys',input:[user(),...Array.from({length:n},(_,i)=>round('c'+i,'r'+i)).flat()],
  tools:[{type:'function',name:'Read',parameters:{}}],stream:true,store:false});
// the body the gateway refused at 18:15: 58 + 57 tool rounds over two user turns, each under 80
const two=()=>({model:'m',input:[user('A'),...Array.from({length:58},(_,i)=>round('c'+i,'r')).flat(),say('done A'),
  user('B'),...Array.from({length:57},(_,i)=>round('b'+i,'r')).flat()],stream:true,store:false});
const short=(turns,per=1)=>({model:'m',input:Array.from({length:turns},(_,t)=>[user('q'+t),...Array.from({length:per},(_,k)=>round('s'+t+'_'+k,'r')).flat()]).flat(),
  stream:true,store:false});
const label=x=>x.content?.[0]?.text||x.call_id;
const turns=b=>b.input.filter(x=>x.type==='function_call').length;
const send=async(u,b)=>{url=u;seen=[];await new Exec().execute({model:'m',body:b,stream:true,credentials:{},signal:new AbortController().signal,
  log:{debug(){}},proxyOptions:null,providerOverrides:null});return seen[0]};
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  // --- one user turn with 140 model turns to Xingchi: the provider is sent the task and the newest 76 turns
  let b=agent(140),snapshot=JSON.stringify(b);
  let got=await send('https://api.xingchiapi.com/v1/responses',b);
  assert.equal(turns(got),140-4*16);
  assert.deepEqual(got.input[0],b.input[0]);      // the body travelled as JSON, so compare by value
  assert.equal(got.instructions,'sys');assert.deepEqual(got.tools,b.tools);
  assert.equal(got.input.at(-1).call_id,'c139');
  assert.equal(JSON.stringify(b),snapshot,'the body the caller holds is not modified');
  // --- a retry of the same attempt is windowed too (the wrapper sits inside the per-URL loop)
  fail=1;fetches=0;got=await send('https://api.xingchiapi.com/v1/responses',agent(140));
  assert.equal(fetches,2);assert.equal(seen.length,2);
  assert.ok(seen.every(x=>turns(x)===140-4*16));
  // --- the other two Xingchi origins
  for(const u of ['https://www.xingchiapi.com/v1/responses','https://xingchiapi.com/v1/responses']){
    assert.equal(turns(await send(u,agent(140))),140-4*16,u);
  }
  // --- the refused shape: two user turns of 58 and 57 rounds reach Xingchi with 68
  got=await send('https://api.xingchiapi.com/v1/responses',two());
  assert.equal(turns(got),67);
  assert.deepEqual(got.input.slice(0,2).map(label),['A','c48']);
  assert.deepEqual(got.input.filter(x=>x.type==='message').map(label),['A','done A','B']);
  // --- a history of many short user turns is capped as a whole
  got=await send('https://api.xingchiapi.com/v1/responses',short(40,5));
  assert.equal(turns(got),72);
  assert.deepEqual(got.input.slice(0,27).map(label),[...Array.from({length:26},(_,k)=>'q'+k),'s25_3']);
  // --- every other destination receives the body untouched
  for(const u of ['https://agentrouter.org/v1/responses','https://api.xingchiapi.com.evil.example/v1/responses',
                  'http://api.xingchiapi.com/v1/responses','https://apixingchiapi.com/v1/responses']){
    b=two();got=await send(u,b);
    assert.equal(got.input.length,b.input.length,u);assert.equal(turns(got),115,u);
  }
  // --- a chat-completions body to Xingchi is left alone
  b={model:'m',messages:[{role:'user',content:'q'},...Array.from({length:140},()=>({role:'user',content:'x'}))]};
  got=await send('https://api.xingchiapi.com/v1/chat/completions',b);
  assert.equal(got.messages.length,b.messages.length);
  // --- within the window nothing is touched
  for(const body of [agent(80),short(2,40)]){got=await send('https://api.xingchiapi.com/v1/responses',body);assert.deepEqual(got.input,body.input)}
  console.log('TURN-WINDOW-EXEC-OK');
  server.closeAllConnections();server.close();
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{server.closeAllConnections?.();server.close()});
''')


def test_first_window_payload_is_rewritten_to_the_whole_history_window(catalog, tmp_path, monkeypatch):
    """2.2.26.17 shipped a payload that capped each user turn on its own. It sits at the anchor in both
    copies of the base executor and matches neither the current `replace` nor `find`: without the
    rewrite such a machine (the one this was written on) reads `dead anchor` and nothing is applied."""
    by = catalog
    p = by["turn-window-xingchi"]
    assert superseded_functions(p.id, by) == [old for pid, old, _ in engine._MIGRATIONS if pid == p.id]
    old = superseded_functions(p.id, by)[0]
    assert "$9cut=true" in old and "$9r=" not in old, "the payload of 2.2.26.17"
    head, tail = "let a=1;", ";let b=2;"
    r1 = head + "u=(" + old + ARGS + TAIL + tail
    fresh = head + p.replace + tail

    def build(name, text):
        b = tmp_path / name
        b.mkdir()
        for rel in EXECUTORS:
            write(b, rel, text)
        return b

    b = build("r1", r1)
    assert state_for(scan(b, [p]), p.id).state == "dead-anchor"
    with monkeypatch.context() as mp:          # without the entry nothing is written
        mp.setattr(engine, "_MIGRATIONS", [])
        with pytest.raises(PatchError, match="dead anchor"):
            engine.apply(b, [p], ids=[p.id], check=ok_check())
    assert read(b / EXECUTORS[0]) == r1
    assert set(engine.apply(b, [p], ids=[p.id], check=ok_check())) == set(EXECUTORS)
    assert all(read(b / rel) == fresh for rel in EXECUTORS)
    assert state_for(scan(b, [p]), p.id).state == "applied"
    assert engine.apply(b, [p], ids=[p.id], check=ok_check()) == [], "idempotent"
    # pristine build: apply inserts the current payload, the migration is a no-op
    clean = build("pristine", head + p.find + tail)
    assert set(engine.apply(clean, [p], ids=[p.id], check=ok_check())) == set(EXECUTORS)
    assert all(read(clean / rel) == read(b / rel) for rel in EXECUTORS), "migrated == freshly applied"
    # the group still reverts to the clean anchor
    assert set(engine.revert(b, [p], p.id, ok_check())) == set(EXECUTORS)
    assert all(read(b / rel) == head + p.find + tail for rel in EXECUTORS)
    texts = {"x": r1}
    assert engine._migrate_texts(texts, [p]) == 1 and texts["x"] == fresh
    assert engine._migrate_texts(texts, [p]) == 0, "the current payload is left alone"

