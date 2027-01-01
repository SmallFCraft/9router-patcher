"""Fold tool rounds instead of cutting them (2027-01-01).

Since 2026-12-31 Xingchi refuses a history that was cut: "session history turn regression
detected" for the stepped cut and "session history turn regression or sliding-window prefix
rewrite detected; history-rewriting proxies are not supported, please use /new" for the cut of one
turn at a time (a 137-round Codex thread was refused that way on 2027-01-01 at 03:28, on both
routes through this router). The turn window that did the cutting is withdrawn: engine._WITHDRAWN
puts its payload back to the stock anchor, and `turn-fold-tool-history` folds instead. The gateway
counts a model turn as a run of reasoning, call and assistant-message items broken by outputs and
user messages, so above the size of an origin every tool round becomes one assistant text message
— the call, its arguments, its text result and the summary of the reasoning before it — and the
history only grows. Measured through the router on 2027-01-01 at 04:00 with five synthetic bodies:
the folded body was accepted at first sight, after one more round, after a user message and five
more rounds (7,552 cached tokens) and when a session the gateway had seen cut switched to the
folded form (3,584 cached). Nothing is ever cut: a round the fold cannot express stays as it is.

The fold reads its own rule from the environment on every call — 9R_TURN_FOLD,
9R_TURN_FOLD_ORIGINS, 9R_TURN_FOLD_WINDOW, 9R_TURN_FOLD_BY_ORIGIN — and the two auto-learn
patches, which once fed the window, add an origin to that list when it answers 400
session_turn_limit_exceeded.

Every probe runs the catalogue's own bytes on synthetic histories; no provider is involved."""
import json
import subprocess
from pathlib import Path

import pytest

import app_paths
import engine
from engine import PatchError, apply, revert, scan
from test_catalog_05123 import catalog, require_target_build, run_js  # noqa: F401  (fixture)
from test_engine import _target_mismatch, ok_check, read, state_for, write
from test_response_header_timeout import EXEC_HEAD, EXEC_TAIL

FOLD = "turn-fold-tool-history"
SAVE = "turn-fold-auto-learn-save"
LOAD = "turn-fold-auto-learn-load"
# 0.6.3 uses one shared chunk for the base executor; 0.6.5 carries a second copy of `execute`
EXECUTORS = ("server/chunks/6492.js", "server/chunks/8553.js")
# the copy the probes can run outside the build: 6492.js's dispatches through module helpers
RUNNABLE = ("server/chunks/8553.js",)
XING = "https://api.xingchiapi.com/v1/responses"
PROVIDER = "openai-compatible-chat-fixture"
FIND = "directFetch:l=null}){let m=this.getFallbackCount()"


def fold_function(patch) -> str:
    """The arrow function inside the patch, without its arguments."""
    r = patch.replace
    return r[r.index("{b=") + 3:r.index(")(b,(()=>{")] + ")"


def save_statement(patch) -> str:
    """The IIFE the save patch prepends to its anchor (the replace starts with it)."""
    return patch.replace[:patch.replace.index("})();") + 5]


def load_statement(patch) -> str:
    """The IIFE the load patch appends to its anchor (the replace ends with it)."""
    return patch.replace[len(patch.find):]


def _stock(rel: str, by) -> str:
    """A file of the installed build with the executor patches undone (skips without a build)."""
    try:
        src = (engine.build_dir() / rel).read_text(encoding="utf-8")
    except (OSError, AttributeError):
        pytest.skip("installed build not available")
    texts = {rel: src}
    engine._migrate_texts(texts, list(by.values()))    # a withdrawn payload goes first
    src = texts[rel]
    for pid in (FOLD, "response-header-timeout-no-retry", "strip-nul-from-request-body"):
        p = by[pid]
        if p.replace in src:
            src = src.replace(p.replace, p.find)
    return src


def _method(src: str) -> str:
    start = src.index(EXEC_HEAD)
    assert src.count(EXEC_HEAD) == 1, "one base executor per file"
    return src[start:src.index(EXEC_TAIL, start) + len(EXEC_TAIL)]


def _run(script: str, marker: str) -> None:
    node = app_paths.which_on_path("node")
    if not node:
        pytest.skip("node not installed")
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0 and marker in r.stdout, r.stderr[-3000:] or r.stdout[-3000:]


@pytest.fixture(autouse=True)
def backup_root(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir()
    monkeypatch.setattr(engine, "BACKUP_ROOT", root)


# builders shared by the probes: a Codex-shaped history of tool rounds
BUILDERS = r'''
const user=t=>({type:'message',role:'user',content:[{type:'input_text',text:t}]});
const think=(i,s)=>({type:'reasoning',id:'rs_'+i,summary:s?[{type:'summary_text',text:s}]:[],encrypted_content:'enc'+i});
const call=(i,name='shell',args='{"cmd":"ls"}')=>({type:'function_call',id:'fc_'+i,call_id:'c'+i,name,arguments:args,status:'completed'});
const custom=(i,input='*** Begin Patch')=>({type:'custom_tool_call',id:'ctc_'+i,call_id:'c'+i,name:'apply_patch',input});
const out=(i,output='r'+i)=>({type:'function_call_output',call_id:'c'+i,output});
const customOut=(i,output)=>({type:'custom_tool_call_output',call_id:'c'+i,output});
const say=(i,t)=>({type:'message',id:'msg_'+i,role:'assistant',content:[{type:'output_text',text:t}]});
const round=(i,s)=>[think(i,s),i%3===0?custom(i):call(i),i%3===0?customOut(i,'done '+i):out(i)];
// tool rounds behind one opening message, a user message before every `per`-th round
const agent=(rounds,per=0)=>{const input=[user('task')];for(let i=1;i<=rounds;i++){
  if(per&&i%per===1&&i>1)input.push(user('next '+i));input.push(...round(i,i%2?'plan '+i:''))}
  return {model:'m',instructions:'sys',input,tools:[{type:'function',name:'shell',parameters:{}}],
    tool_choice:'auto',reasoning:{effort:'low'},stream:true,store:false}};
// rounds without reasoning, the shape the auto-learn probes count
const plain=n=>({model:'m',instructions:'sys',input:[user(),...Array.from({length:n},(_,i)=>[call(i),out(i)]).flat()],
  tools:[{type:'function',name:'shell',parameters:{}}],stream:true,store:false});
const image=[{type:'input_text',text:'shot'},{type:'input_image',image_url:'data:image/png;base64,AAA'}];
const text=x=>x.content?.[0]?.text;
const byType=(b,re)=>b.input.filter(x=>re.test(x.type));
const folded=b=>b.input.filter(x=>x.type==='message'&&x.role==='assistant'&&!x.id);
// model turns, counted the way the gateway counts them
const turnsOf=b=>{let t=0,prev=0;for(const x of b.input){const c=x.type==='message'?(x.role==='user'?1:x.role==='assistant'?2:0)
  :(x.type==='reasoning'||/_call$/.test(x.type))?2:/_output$/.test(x.type)?3:0;if(c===2&&prev!==2)t++;prev=c}return t};
const withEnv=(vars,fn)=>{const saved={};for(const k of Object.keys(vars)){saved[k]=process.env[k];process.env[k]=vars[k]}
  try{return fn()}finally{for(const k of Object.keys(saved)){if(saved[k]===undefined)delete process.env[k];else process.env[k]=saved[k]}}};
'''


def fold_prelude(catalog) -> str:
    return "const fold=(b,u,p='" + PROVIDER + "')=>(" + fold_function(catalog[FOLD]) + ")(b,u,p,()=>{});\n"


def test_fold_turns_tool_rounds_into_assistant_text_above_the_window_size(catalog, tmp_path):
    """The thread Xingchi refused at 03:29 on 2027-01-01: 514 items, 137 model turns, 17 user messages."""
    run_js(tmp_path, "const logs=[];const fold=(b,u,p='" + PROVIDER + "')=>(" + fold_function(catalog[FOLD])
           + ")(b,u,p,m=>logs.push('TURN-FOLD '+m));\n" + BUILDERS + r'''
const X='https://api.xingchiapi.com/v1/responses';
const b=agent(137,8),snapshot=JSON.stringify(b),o=fold(b,X);
assert.equal(b.input.length,429);assert.equal(turnsOf(b),137);assert.equal(b.input.filter(x=>x.role==='user').length,18);
assert.notEqual(o,b);
assert.equal(JSON.stringify(b),snapshot,'the request body is never mutated (request log + retry source)');
// every model turn was one tool round: nothing structured is left, and only the user messages break runs
assert.equal(byType(o,/_call$|_output$/).length,0);
assert.equal(byType(o,/^reasoning$/).length,0,'the reasoning items travel with their round');
assert.equal(turnsOf(o),18,'a run per user message');
const users=b.input.filter(x=>x.role==='user');
assert.deepEqual(o.input.filter(x=>x.role==='user'),users);
assert.ok(o.input.filter(x=>x.role==='user').every((x,i)=>x===users[i]),'kept by reference');
const said=o.input.filter(x=>x.role==='assistant');
assert.equal(said.length,137);
for(let i=1;i<=137;i++){const t=text(said[i-1]);
  assert.ok(t.startsWith(i%2?'[thought]\nplan '+i+'\n[tool call':'[tool call'),'round '+i);
  assert.ok(t.includes('id=c'+i+']'),i);
  assert.ok(t.includes(i%3===0?'*** Begin Patch':'{"cmd":"ls"}'),'the arguments of round '+i);
  assert.ok(t.includes('[tool result id=c'+i+']\n'+(i%3===0?'done '+i:'r'+i)),'the result of round '+i);
  assert.equal(t.split('[thought]').length,1+(i%2?1:0),'only this round\'s summary')}
assert.equal(o.model,'m');assert.equal(o.instructions,'sys');assert.equal(o.stream,true);assert.equal(o.store,false);
assert.equal(o.tools,b.tools);assert.equal(o.tool_choice,'auto');assert.deepEqual(o.reasoning,{effort:'low'});
assert.deepEqual(said[0],{type:'message',role:'assistant',content:[{type:'output_text',
  text:'[thought]\nplan 1\n[tool call shell id=c1]\n{"cmd":"ls"}\n[tool result id=c1]\nr1'}]});
assert.deepEqual(logs,['TURN-FOLD 137 turns -> 18 | 137 rounds folded | 429 -> 155 items']);
// folding a folded body is a no-op: the same object comes back and nothing is logged
assert.equal(fold(o,X),o);
assert.deepEqual(logs,['TURN-FOLD 137 turns -> 18 | 137 rounds folded | 429 -> 155 items']);
''')


def test_fold_leaves_what_it_cannot_express_and_what_is_paired(catalog, tmp_path):
    run_js(tmp_path, fold_prelude(catalog) + BUILDERS + r'''
const X='https://api.xingchiapi.com/v1/responses';
const head=[user('go'),think(1,'s1'),call(2),call(3,'apply_patch','{}'),out(3,'both'),out(2,'both'),
  think(4),call(5),custom(6,'cat f'),customOut(6,'file body'),out(5,image),
  {type:'local_shell_call',id:'lsc_7',call_id:'c7',status:'completed',action:{command:['ls']}},
  {type:'local_shell_call_output',call_id:'c7',output:'listed'},
  {type:'web_search_call',id:'ws_8',status:'completed'},
  think(9),call(10),user('aborted that one'),think(11),say(11,'final answer'),user('thanks')];
const b={input:[...head,...Array.from({length:90},(_,i)=>round(20+i,'')).flat()]},snapshot=JSON.stringify(b),o=fold(b,X);
assert.equal(JSON.stringify(b),snapshot);
const kinds=o.input.map(x=>x.type+(x.role?':'+x.role:'')+(x.id?':'+x.id:''));
assert.deepEqual(kinds.slice(0,15),['message:user','message:assistant',
  'reasoning:rs_4','function_call:fc_5','custom_tool_call:ctc_6','custom_tool_call_output','function_call_output',
  'message:assistant','web_search_call:ws_8',
  'reasoning:rs_9','function_call:fc_10','message:user','reasoning:rs_11','message:assistant:msg_11','message:user']);
// parallel calls whose outputs come back in another order are one message, paired by call_id
assert.deepEqual(o.input[1],{type:'message',role:'assistant',content:[{type:'output_text',text:
  '[thought]\ns1\n[tool call shell id=c2]\n{"cmd":"ls"}\n[tool result id=c2]\nboth\n[tool call apply_patch id=c3]\n{}\n[tool result id=c3]\nboth'}]});
// a round one of whose results carries an image cannot be text: the whole round stays as it was,
// its reasoning included, and the result that is text does not fold on its own
for(const [at,inHead] of [[2,6],[3,7],[4,8],[5,9],[6,10]])assert.equal(o.input[at],head[inHead],'kept by reference, item '+at);
// a local shell round folds; its action is the arguments
assert.equal(text(o.input[7]),'[tool call local_shell_call id=c7]\n{"command":["ls"]}\n[tool result id=c7]\nlisted');
// a call without its result, a final assistant message and the reasoning before it are the client's own shape
for(const [at,inHead] of [[8,13],[9,14],[10,15],[11,16],[12,17],[13,18],[14,19]])assert.equal(o.input[at],head[inHead],'kept by reference, item '+at);
// the 90 text rounds behind them fold
assert.equal(folded(o).length,92);assert.equal(o.input.length,105);
assert.equal(byType(o,/_call$|_output$/).length,6,'two calls, a custom call and its output, one output and the web search stay');
assert.equal(turnsOf(o),4);
// an output that is neither a string nor a list of text parts keeps its round as well
const odd={input:[user(),think(1,''),call(1),{type:'function_call_output',call_id:'c1',output:{deep:true}},...round(2,'')]};
const q=fold({...odd,input:[...odd.input,...Array.from({length:90},(_,i)=>round(30+i,'')).flat()]},X);
assert.deepEqual(q.input.slice(0,4).map(x=>x.type),['message','reasoning','function_call','function_call_output']);
assert.deepEqual(q.input[3].output,{deep:true});
assert.equal(q.input[4].type,'message','the next round folds on its own');
// a result split over several text parts is joined
const parts={input:[user(),think(1,''),call(1),{type:'function_call_output',call_id:'c1',output:[{type:'input_text',text:'a'},{type:'input_text',text:'b'}]},
  ...Array.from({length:90},(_,i)=>round(50+i,'')).flat()]};
assert.ok(text(fold(parts,X).input[1]).endsWith('[tool result id=c1]\na\nb'));
// a compaction item, an unknown item and a null are passed through
const misc={input:[user(),{type:'compaction',id:'cmp_1',encrypted_content:'gAAA'},null,{type:'new_thing'},...round(1,'')]};
const m=fold({...misc,input:[...misc.input,...Array.from({length:90},(_,i)=>round(40+i,'')).flat()]},X);
assert.equal(m.input[1].type,'compaction');assert.equal(m.input[2],null);assert.equal(m.input[3].type,'new_thing');
assert.equal(m.input[4].type,'message');
''')


def test_fold_rule_comes_from_the_environment(catalog, tmp_path):
    """The fold reads its own four knobs on every call, so a gateway that moves its limit, or a new
    provider behind the same one, is a restart away and not a release. An origin is matched as an
    origin (scheme, host, port): case, a trailing slash, a path or the default port do not matter.
    Junk is ignored, a broken map switches nothing off, and nothing here ever throws. The knobs of
    the withdrawn window are not read any more."""
    run_js(tmp_path, fold_prelude(catalog) + BUILDERS + r'''
const X='https://api.xingchiapi.com/v1/responses',K='https://api.keyruo.com/v1/responses',N='https://new.example/v1/responses';
const OLD={'9R_TURN_WINDOW_ORIGINS':'https://new.example','9R_TURN_WINDOW_BY_ORIGIN':'{"https://api.xingchiapi.com":10}',
  '9R_XINGCHI_TURN_WINDOW':'10','9R_XINGCHI_TURN_STEP':'16'};
// --- within the size: the very same object
for(const n of [0,1,79,80]){const b=agent(n);assert.equal(fold(b,X),b,'n='+n)}
// --- above it on the default origins: folded; an origin nobody listed is left alone
for(const u of [X,'https://www.xingchiapi.com/v1/responses','https://xingchiapi.com/v1/responses',K]){
  const b=agent(81),o=fold(b,u);assert.notEqual(o,b,u);assert.equal(turnsOf(o),1,u)}
for(const u of [N,'https://api.keyruo.com.evil.example/v1/responses','https://keyruo.com/v1/responses','not a url',undefined,'']){
  const b=agent(140);assert.equal(fold(b,u),b,String(u))}
// --- the switch is read on every call
for(const v of ['0','off','false','no','none',' OFF ']){const b=agent(140);assert.equal(withEnv({'9R_TURN_FOLD':v},()=>fold(b,X)),b,'switch '+v)}
for(const v of [undefined,'','1','on','yes']){const b=agent(140);assert.notEqual(withEnv({'9R_TURN_FOLD':v},()=>fold(b,X)),b,'switch '+v)}
// --- 9R_TURN_FOLD_WINDOW: the size above which a history folds; 0 or 1 switches it off; junk is 80
const thirty={'9R_TURN_FOLD_WINDOW':'30'};
assert.equal(turnsOf(withEnv(thirty,()=>fold(agent(31),X))),1);
{const b=agent(30);assert.equal(withEnv(thirty,()=>fold(b,X)),b)}
for(const v of ['0','1']){const b=agent(140);assert.equal(withEnv({'9R_TURN_FOLD_WINDOW':v},()=>fold(b,X)),b,'size '+v)}
for(const junk of ['abc','-5','1e30','20000','80.5','"1"',' ']){
  {const b=agent(80);assert.equal(withEnv({'9R_TURN_FOLD_WINDOW':junk},()=>fold(b,X)),b,'junk keeps 80: '+junk)}
  assert.equal(turnsOf(withEnv({'9R_TURN_FOLD_WINDOW':junk},()=>fold(agent(81),X))),1,'junk keeps 80: '+junk)}
// --- 9R_TURN_FOLD_BY_ORIGIN: a size of its own for one origin, as a number or a numeric string;
// it beats the general knob; the origins it does not name take that knob
const forty={'9R_TURN_FOLD_BY_ORIGIN':'{"https://api.xingchiapi.com":40,"https://api.keyruo.com/":"60"}'};
assert.equal(turnsOf(withEnv(forty,()=>fold(agent(41),X))),1);{const b=agent(40);assert.equal(withEnv(forty,()=>fold(b,X)),b)}
assert.equal(turnsOf(withEnv(forty,()=>fold(agent(61),K))),1);{const b=agent(60);assert.equal(withEnv(forty,()=>fold(b,K)),b)}
for(const key of [' HTTPS://API.KeyRuo.com ','https://api.keyruo.com:443/v1/responses']){
  withEnv({'9R_TURN_FOLD_BY_ORIGIN':JSON.stringify({[key]:40})},()=>{assert.equal(turnsOf(fold(agent(41),K)),1,key);const b=agent(40);assert.equal(fold(b,K),b,key)})}
withEnv({'9R_TURN_FOLD_BY_ORIGIN':'{"https://api.xingchiapi.com":30}','9R_TURN_FOLD_WINDOW':'50'},()=>{
  assert.equal(turnsOf(fold(agent(31),X)),1,'per origin wins');
  {const b=agent(30);assert.equal(fold(b,X),b)}
  assert.equal(turnsOf(fold(agent(51),'https://xingchiapi.com/v1/responses')),1,'the others take the general knob');
  {const b=agent(50);assert.equal(fold(b,'https://xingchiapi.com/v1/responses'),b)}});
// where the general knob is off, one origin can keep a size of its own; 0 or 1 is off for one origin
withEnv({'9R_TURN_FOLD_BY_ORIGIN':'{"https://api.xingchiapi.com":40}','9R_TURN_FOLD_WINDOW':'0'},()=>{
  assert.equal(turnsOf(fold(agent(41),X)),1);const b=agent(140);assert.equal(fold(b,K),b)});
for(const off of [0,1,'1']){withEnv({'9R_TURN_FOLD_BY_ORIGIN':JSON.stringify({'https://api.keyruo.com':off})},()=>{
  const b=agent(140);assert.equal(fold(b,K),b,'off for that origin: '+off);assert.equal(turnsOf(fold(agent(81),X)),1,'the others still fold')})}
// a broken map, or a value that is not a whole positive number up to 10000, adds nothing and
// switches nothing off: the general knob
for(const junk of ['{','','null','5','"40"','[40]','{"https://api.xingchiapi.com":"abc"}','{"https://api.xingchiapi.com":""}',
                   '{"https://api.xingchiapi.com":{"n":40}}','{"https://api.xingchiapi.com":[40]}','{"https://api.xingchiapi.com":true}',
                   '{"https://api.xingchiapi.com":false}','{"https://api.xingchiapi.com":null}','{"https://api.xingchiapi.com":0.5}',
                   '{"https://api.xingchiapi.com":-3}','{"https://api.xingchiapi.com":20000}','{"":40}','{"not a url":40}','{"https://new.example":40}']){
  withEnv({'9R_TURN_FOLD_BY_ORIGIN':junk,'9R_TURN_FOLD_WINDOW':'50'},()=>{
    assert.equal(turnsOf(fold(agent(140),X)),1,'junk map takes the general knob: '+junk);
    {const b=agent(50);assert.equal(fold(b,X),b,'junk map takes the general knob: '+junk)}
    const n=agent(140);assert.equal(fold(n,N),n,'a junk map names no new origin: '+junk)})}
// --- 9R_TURN_FOLD_ORIGINS: adds an origin (bare or with +), `-origin` drops one; read on every call
const relay='http://127.0.0.1:21128/v1/responses',d=agent(140);
assert.equal(fold(d,N),d,'not listed');
assert.notEqual(withEnv({'9R_TURN_FOLD_ORIGINS':N},()=>fold(d,N)),d,'added');
assert.notEqual(withEnv({'9R_TURN_FOLD_ORIGINS':'+'+N},()=>fold(d,N)),d,'added with +');
assert.notEqual(withEnv({'9R_TURN_FOLD_ORIGINS':relay},()=>fold(d,relay)),d,'a relay in front of the gateway, added');
withEnv({'9R_TURN_FOLD_ORIGINS':'-https://api.keyruo.com'},()=>{
  const b=agent(140);assert.equal(fold(b,K),b,'KeyRuo dropped');assert.equal(turnsOf(fold(agent(81),X)),1,'Xingchi keeps the fold')});
withEnv({'9R_TURN_FOLD_ORIGINS':'-https://api.keyruo.com,https://api.keyruo.com/'},()=>{
  const b=agent(140);assert.notEqual(fold(b,K),b,'dropped and added back')});
withEnv({'9R_TURN_FOLD_ORIGINS':'-https://api.keyruo.com,-https://api.xingchiapi.com,-https://xingchiapi.com,-https://www.xingchiapi.com'},()=>{
  for(const u of [X,K,'https://xingchiapi.com/v1/responses','https://www.xingchiapi.com/v1/responses']){const b=agent(140);assert.equal(fold(b,u),b,'off everywhere '+u)}});
for(const list of [' HTTPS://New.Example/ ',' https://new.example:443/v1/responses ',' https://new.example , https://new.example/ ',
                   ',, ,-not-a-url, - ,https://new.example']){
  withEnv({'9R_TURN_FOLD_ORIGINS':list},()=>{const b=agent(140);assert.notEqual(fold(b,N),b,'added: '+list)})}
withEnv({'9R_TURN_FOLD_ORIGINS':'+'},()=>{const b=agent(140);assert.equal(fold(b,N),b,'a lone + adds nothing')});
// one origin is exactly one origin: a look-alike host, another scheme or port is somebody else
withEnv({'9R_TURN_FOLD_ORIGINS':'https://api.keyruo.com.evil.example'},()=>{
  assert.equal(turnsOf(fold(agent(81),K)),1,'KeyRuo still by its own name');
  assert.equal(turnsOf(fold(agent(81),'https://api.keyruo.com.evil.example/v1/responses')),1,'the look-alike by its own')});
// --- the knobs of the withdrawn window are nobody's business now
withEnv(OLD,()=>{
  const b=agent(140);assert.equal(fold(b,N),b,'9R_TURN_WINDOW_ORIGINS adds nothing');
  assert.equal(turnsOf(fold(agent(81),X)),1,'an old size of 10 does not move the fold');
  assert.equal(turnsOf(fold(agent(11),X)),11)});
// --- bodies that are not a Responses history are left alone
for(const body of [{model:'m',messages:[{role:'user',content:'q'}]},{input:'hi'},{input:null},{},{input:[[1]]},null,[1],'x']){
  assert.equal(fold(body,X),body,JSON.stringify(body))}
// --- so is another provider family, and a URL that is not one of the origins
const anthropic=agent(140);assert.equal(fold(anthropic,X,'anthropic-compatible-chat-fixture'),anthropic);
for(const u of ['not a url','','/v1/responses','https://api.xingchiapi.com.evil.example/v1/responses',
                'http://api.xingchiapi.com/v1/responses','https://apixingchiapi.com/v1/responses']){
  const body=agent(140);assert.equal(fold(body,u),body,'url '+u)}
''')


def test_nothing_is_cut_what_cannot_fold_stays(catalog, tmp_path):
    """The fold replaces the window; it is not laid over it. Rounds that cannot become text keep
    their shape and their turns whatever the size says — the gateway then answers 400
    session_turn_limit_exceeded, which names the thread, instead of refusing a rewritten history."""
    run_js(tmp_path, "const logs=[];const fold=(b,u,p='" + PROVIDER + "')=>(" + fold_function(catalog[FOLD])
           + ")(b,u,p,m=>logs.push(m));\n" + BUILDERS + r'''
const X='https://api.xingchiapi.com/v1/responses';
// 90 rounds whose result is an image: nothing folds and the body is returned as the same object
const stuck={input:[user(),...Array.from({length:90},(_,i)=>[think(i,''),call(i),out(i,image)]).flat()]},snapshot=JSON.stringify(stuck);
assert.equal(fold(stuck,X),stuck);assert.deepEqual(logs,[],'nothing to report');
withEnv({'9R_TURN_FOLD_WINDOW':'40'},()=>assert.equal(fold(stuck,X),stuck));
// 200 rounds from 0, every odd one with an image: the even ones fold, the odd ones stay whole
const mix={input:[user(),...Array.from({length:200},(_,i)=>[think(i,''),call(i),out(i,i%2?image:'r'+i)]).flat()]};
const m=fold(mix,X);
assert.equal(m.input.length,1+100+300);assert.equal(folded(m).length,100);
assert.equal(byType(m,/_call$/).length,100);assert.equal(byType(m,/_output$/).length,100);
assert.ok(m.input.filter(x=>x.role==='assistant'&&!x.id).every((x,i)=>text(x).includes('id=c'+(2*i)+']')));
assert.deepEqual(logs,['200 turns -> 100 | 100 rounds folded | 601 -> 401 items']);
// folding again finds the 100 remaining runs over 80 and has nothing to fold: the same object
assert.equal(fold(m,X),m);
''')


def test_the_statement_compiles_with_the_patches_around_it(catalog, tmp_path):
    """The fold opens `execute`; the latency patch rewrites the loop head further down the same
    method. Composed as a real apply orders them, and in the reverse order, the method must parse
    and the two results must be the same text."""
    fold = catalog[FOLD]
    assert fold.find == FIND
    assert fold.replace.startswith("directFetch:l=null}){b=(") and fold.replace.endswith("let m=this.getFallbackCount()")
    assert fold.group == fold.id, "one standalone patch: its anchor sits in every copy of the base executor"
    for other in catalog.values():
        if other.id != fold.id:
            assert fold.find not in other.find and other.find not in fold.find, other.id
            assert fold.find[:24] not in other.replace, other.id
    latency = next(p for p in catalog.values() if p.id == "request-latency-attempt")
    assert latency.find.startswith("for(let r=0;r<m;r++){let t=this.buildUrl(a,c,r,e),")
    pristine = ("async execute({model:a,body:b,stream:c,credentials:e,directFetch:l=null}){"
                "let m=this.getFallbackCount(),n=null;for(let r=0;r<m;r++){let t=this.buildUrl(a,c,r,e),"
                "u=this.transformRequest(a,b,c,e),v=this.buildHeaders(e,c,t,a,u);return [u,v]}}")
    pair = sorted((latency, fold), key=lambda p: p.order)
    forward = pristine
    for patch in pair:
        assert forward.count(patch.find) == 1, patch.id
        forward = forward.replace(patch.find, patch.replace)
    reverse = pristine
    for patch in reversed(pair):
        assert reverse.count(patch.find) == 1, patch.id
        reverse = reverse.replace(patch.find, patch.replace)
    assert forward == reverse
    # every patch's own text survives the other whole — that is what `engine.scan` reads
    for patch in pair:
        assert forward.count(patch.replace) == 1, patch.id
    # the stock anchor of the withdrawn window is right there, untouched
    assert forward.count(engine._TW_WINDOW_STOCK) == 1 and engine._TW_WINDOW_R4 not in forward
    run_js(tmp_path, "const M1=new Function('return ({' + " + json.dumps(forward)
           + " + '})');const M2=new Function('return ({' + " + json.dumps(reverse) + " + '})');"
           "assert.equal(typeof M1().execute,'function');assert.equal(typeof M2().execute,'function');")


METHOD_STOCK = ('"use strict";class B{async execute({model:a,body:b,stream:c,credentials:e,directFetch:l=null}){'
                "let m=this.getFallbackCount(),n=null;for(let r=0;r<m;r++){let t=this.buildUrl(a,c,r,e),u="
                "this.transformRequest(a,b,c,e),v=this.buildHeaders(e,c,t,a,u);return u}}"
                "transformRequest(a,b,c,d){return b}buildHeaders(){return{}}buildUrl(){return''}}\n")


def small_build(tmp_path: Path, name: str, text: str) -> Path:
    build = tmp_path / name
    (build / "chunks").mkdir(parents=True)
    (build / "chunks" / "567.js").write_text(text, encoding="utf-8", newline="")
    return build


def test_patch_applies_once_and_reverts_clean(catalog, tmp_path):
    """Both copies of the base executor."""
    build = tmp_path / "build"
    (build / "chunks").mkdir(parents=True)
    for name in ("6492.js", "8553.js"):
        (build / "chunks" / name).write_text(METHOD_STOCK, encoding="utf-8", newline="")
    patches = [catalog[FOLD]]
    assert all(s.state == "clean" for s in engine.scan(build, patches))
    assert sorted(engine.apply(build, patches)) == ["chunks/6492.js", "chunks/8553.js"]
    for name in ("6492.js", "8553.js"):
        text = (build / "chunks" / name).read_text(encoding="utf-8")
        assert text.count(catalog[FOLD].replace) == 1 and catalog[FOLD].find not in text
        assert text.count(engine._TW_WINDOW_STOCK) == 1
    assert all(s.state == "applied" for s in engine.scan(build, patches))
    assert engine.apply(build, patches) == []
    engine.revert(build, patches, None, ok_check())
    for name in ("6492.js", "8553.js"):
        assert (build / "chunks" / name).read_text(encoding="utf-8") == METHOD_STOCK
    assert all(s.state == "clean" for s in engine.scan(build, patches))


def test_the_withdrawn_window_is_put_back_to_stock(catalog, tmp_path, monkeypatch):
    """turn-window-xingchi (the cut) left the catalogue on 2027-01-01. A build it was applied to
    holds neither a patch's find nor any patch's replace, so without this table nothing would ever
    remove it. engine._WITHDRAWN names its two 0.6.5 revisions; `_migrate_texts`, which every
    apply runs first, puts the payload back to the stock anchor. A build that never carried it is
    untouched, and the payload is not stock code: it is in no file of the installed build once the
    executor patches are undone."""
    stock, r3, r4 = engine._TW_WINDOW_STOCK, engine._TW_WINDOW_R3, engine._TW_WINDOW_R4
    every = list(catalog.values())
    assert stock == "u=this.transformRequest(a,b,c,e),v=this.buildHeaders(e,c,t,a,u);" and len(stock) == 64
    assert r4 != r3 and len(r3) == 2655 and len(r4) == 2599
    assert r3.startswith("u=(($9b,$9u,$9p)=>{try{") and r4.startswith("u=(($9b,$9u,$9p)=>{try{")
    assert r3.endswith(")(this.transformRequest(a,b,c,e),t,this.provider),v=this.buildHeaders(e,c,t,a,u);")
    assert "9R_XINGCHI_TURN_STEP\"]||1)" in r4 and '9R_XINGCHI_TURN_STEP"]||Math.max(1,Math.floor($9m/5)))' in r3
    assert [(pid, a, o) for pid, a, o in engine._WITHDRAWN] == [
        ("turn-window-xingchi", r4, stock), ("turn-window-xingchi", r3, stock)]
    assert "turn-window-xingchi" not in catalog, "and it is gone from the catalogue"
    # in every copy of the base executor: one withdrawal, then the stock anchor
    for rel in EXECUTORS:
        src = _stock(rel, catalog)
        assert r3 not in src and r4 not in src, rel
        texts = {rel: src.replace(stock, r4)}
        assert engine._migrate_texts(texts, every) == 1 and texts[rel] == src
        texts = {rel: src.replace(stock, r3)}
        assert engine._migrate_texts(texts, every) == 1 and texts[rel] == src
    texts = {rel: src.replace(stock, r4) for rel in EXECUTORS}
    assert engine._migrate_texts(texts, every) == 2 and all(texts[rel] == src for rel in EXECUTORS)
    # a build that never carried it, one that carries the fold, and the payload inside a longer
    # file next to other code
    clean = {"a.js": METHOD_STOCK, "b.js": METHOD_STOCK.replace(catalog[FOLD].find, catalog[FOLD].replace)}
    before = dict(clean)
    assert engine._migrate_texts(clean, every) == 0 and clean == before
    around = '"use strict";\n' + METHOD_STOCK.replace(stock, r4).rstrip("\n") + "\nconsole.log(1);\n"
    texts = {"a.js": around}
    assert engine._migrate_texts(texts, every) == 1
    assert texts["a.js"] == '"use strict";\n' + METHOD_STOCK.rstrip("\n") + "\nconsole.log(1);\n"
    # through apply: a build patched by 2.3.5 (the window r4, no fold) becomes a fresh apply
    old = small_build(tmp_path, "old", METHOD_STOCK.replace(stock, r4))
    fresh = small_build(tmp_path, "fresh", METHOD_STOCK)
    assert state_for(scan(old, [catalog[FOLD]]), FOLD).state == "clean"
    assert engine.apply(old, every, ids=[FOLD], check=ok_check()) == ["chunks/567.js"]
    assert engine.apply(fresh, every, ids=[FOLD], check=ok_check()) == ["chunks/567.js"]
    assert read(old / "chunks/567.js") == read(fresh / "chunks/567.js") == METHOD_STOCK.replace(
        catalog[FOLD].find, catalog[FOLD].replace)
    assert r4 not in read(old / "chunks/567.js") and read(old / "chunks/567.js").count(stock) == 1
    assert engine.apply(old, every, ids=[FOLD], check=ok_check()) == []      # idempotent
    # without the table the cut would stay in the build for good, under the fold
    stale = small_build(tmp_path, "stale", METHOD_STOCK.replace(stock, r4))
    with monkeypatch.context() as mp:
        mp.setattr(engine, "_WITHDRAWN", [])
        engine.apply(stale, every, ids=[FOLD], check=ok_check())
    assert r4 in read(stale / "chunks/567.js"), "nothing else in the catalogue knows those bytes"


def test_earlier_auto_learn_revisions_are_rewritten_never_dead(catalog, tmp_path, monkeypatch):
    """The auto-learn patches were renamed with the fold and now read and write its knobs. A build
    patched by 2.2.28.4 holds their first revision, one patched by 2.2.28.5 … 2.3.5 the second;
    without the entries apply would splice the new IIFE next to the old one and both would run.
    With them the build equals a fresh apply. Both earlier revisions are rewritten whole: the two
    patches share a file and most of their text, so a fragment entry would half-rewrite whichever
    of them is still at the second revision."""
    every = list(catalog.values())
    both = [catalog[SAVE], catalog[LOAD]]
    checked = []
    for pid, anchor_first, r1, r3 in ((SAVE, False, engine._TW_SAVE_R1, engine._TW_SAVE_R3),
                                      (LOAD, True, engine._TW_LOAD_R1, engine._TW_LOAD_R3)):
        p = catalog[pid]
        assert p.order in (148, 149) and p.group == pid
        assert r3 in p.replace and r3 != r1
        # the statement sits on its side of the anchor: the save patch before it, the load patch after
        assert p.replace == (p.find + r3 if anchor_first else r3 + p.find), pid
        assert "9R_TURN_FOLD_ORIGINS" in r3 and "9R_TURN_WINDOW" not in r3 and "9R_XINGCHI_TURN" not in r3, pid
        assert "TURN-WINDOW" not in r3 and "turn-fold-origins.json" in r3, pid
        assert ("TURN-FOLD" in r3) == (pid == SAVE), "the save patch logs what it learned, the loader is silent"
        entries = [(old, new) for owner, old, new in engine._MIGRATIONS if owner == pid]
        r2 = engine._TW_SAVE_R2 if pid == SAVE else engine._TW_LOAD_R2
        assert entries == [(r1, r3), (r2, r3)], pid
        assert r2 != r3 and r1 not in r2 and r2 != r1, pid
        assert "9R_TURN_WINDOW_ORIGINS" in r2 and "turn-window-origins.json" in r2, pid
        # a small class around the anchor: the save patch's anchor opens a method body, the load
        # patch's is a statement of its own
        prelude = "class A{async run(I,J,A,b,x){" if not anchor_first else "class A{async run(w,i){"
        coda = "return K}}" if not anchor_first else "return w}}"
        stock = prelude + p.find + coda
        patched = prelude + p.replace + coda
        first = prelude + (r1 + p.find if not anchor_first else p.find + r1) + coda
        second = prelude + (r2 + p.find if not anchor_first else p.find + r2) + coda

        def build(name, text):
            return small_build(tmp_path, f"{pid}-{name}", text)

        texts = {"f": first}
        assert engine._migrate_texts(texts, every) == 1 and texts["f"] == patched, pid
        texts = {"f": second}
        assert engine._migrate_texts(texts, every) == 1 and texts["f"] == patched, pid
        texts = {"f": stock}
        assert engine._migrate_texts(texts, every) == 0 and texts["f"] == stock, pid
        texts = {"f": patched}
        assert engine._migrate_texts(texts, every) == 0 and texts["f"] == patched, pid
        # without the entries the anchor is still there (each replace carries it), so apply writes
        # the new statement next to the old one, both run, and the scan cannot tell
        stale = build("no-entries", second)
        with monkeypatch.context() as mp:
            mp.setattr(engine, "_MIGRATIONS", [])
            assert engine.apply(stale, both, ids=[pid], check=ok_check()) == ["chunks/567.js"]
        doubled = read(stale / "chunks/567.js")
        assert doubled.count(r3) == 1 and doubled.count(r2) == 1, pid
        assert state_for(scan(stale, both), pid).state == "applied", pid
        # with them the old revision becomes the new one and the build equals a fresh apply
        for name, text in (("from-r1", first), ("from-r2", second)):
            old, fresh = build(name, text), build(name + "-fresh", stock)
            assert engine.apply(old, both, ids=[pid], check=ok_check()) == ["chunks/567.js"], (pid, name)
            assert engine.apply(fresh, both, ids=[pid], check=ok_check()) == ["chunks/567.js"], (pid, name)
            got = read(old / "chunks/567.js")
            assert got == read(fresh / "chunks/567.js") == patched and got.count(r3) == 1, (pid, name)
            assert engine.apply(old, both, ids=[pid], check=ok_check()) == [], (pid, name)
            assert state_for(scan(old, both), pid).state == "applied", (pid, name)
        checked.append(pid)
    assert checked == [SAVE, LOAD]


def test_auto_learn_feeds_the_fold_its_origins(catalog, tmp_path):
    """OmniAI (sub.omniai.cc, 2026-12-24) answers 400 session_turn_limit_exceeded at 100 model
    turns but is not in the default origin list. The save patch learns the connection's baseUrl
    origin into %APPDATA%/9router-patch/turn-fold-origins.json and 9R_TURN_FOLD_ORIGINS, so the
    fold applies to the next request; the load patch restores it after a restart. A lower turn
    limit in the message ("reached 50 model turns") also lowers the origin's size; "reached 100"
    leaves the default 80 alone. A leading `-origin` opt-out is honoured by both patches, a broken
    file is never overwritten, old array-format files still load, and a list already kept in the
    window's file (turn-window-origins.json) stays there. Other 400s, other providers and a
    missing baseUrl change nothing."""
    save_p, load_p = catalog[SAVE], catalog[LOAD]
    node_script = (
        "const fold=(b,u,p='openai-compatible-responses-x')=>(" + fold_function(catalog[FOLD]) + ")(b,u,p,()=>{});\n"
        + "let A='openai-compatible-responses-ae533293-e6f1-4641-b110-9a805a7256f3',B='gpt-6.3-astra',"
        + "b={providerSpecificData:{baseUrl:'https://sub.omniai.cc/v1'}},"
        + "I={success:false,status:400,error:''},x={warn:(tag,msg)=>{if(tag==='TURN-FOLD')globalThis.learned=msg}};\n"
        + "function learn(){" + save_statement(save_p) + "}\n"
        + "function loadLearned(){globalThis.$9rTWLoaded=0;" + load_statement(load_p) + "}\n"
        + BUILDERS + r'''
const fs=require('fs'),path=require('path'),os=require('os');
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'tf-auto-'));
process.env.APPDATA=dir;delete process.env['9R_TURN_FOLD_ORIGINS'];delete process.env['9R_TURN_FOLD_BY_ORIGIN'];
const file=path.join(dir,'9router-patch','turn-fold-origins.json');
const N='https://sub.omniai.cc/v1/responses',X='https://api.xingchiapi.com/v1/responses';
const LIMIT100='[400]: {"error":{"code":"session_turn_limit_exceeded","message":"当前会话模型已回复 100 轮，达到上限。This conversation has reached 100 model turns."}}';
const LIMIT50='[400]: {"error":{"code":"session_turn_limit_exceeded","message":"This conversation has reached 50 model turns."}}';
const folds=b=>{const o=fold(b,N);return o===b?0:folded(o).length};
let body=plain(140);assert.equal(folds(body),0,'unknown origin untouched before learning');
I={success:false,status:400,error:'[400]: {"error":{"code":"invalid_request"}}'};learn();
assert.equal(fs.existsSync(file),false,'non-turn-limit 400 learns nothing');
I={success:false,status:400,error:LIMIT100};
b.providerSpecificData.baseUrl='';learn();assert.equal(fs.existsSync(file),false,'missing baseUrl learns nothing');
b.providerSpecificData.baseUrl='https://sub.omniai.cc/v1';
const realA=A;A='anthropic-compatible-abc';learn();assert.equal(fs.existsSync(file),false,'non openai-compatible provider learns nothing');A=realA;
process.env['9R_TURN_FOLD_ORIGINS']='-https://sub.omniai.cc';learn();
assert.equal(fs.existsSync(file),false,'-origin opt-out blocks learning');
delete process.env['9R_TURN_FOLD_ORIGINS'];
globalThis.learned=null;learn();
assert.ok(globalThis.learned&&globalThis.learned.includes('https://sub.omniai.cc'),'learned log line, tagged TURN-FOLD');
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{}},'100-turn limit keeps the default size of 80');
assert.equal(process.env['9R_TURN_FOLD_ORIGINS'],'https://sub.omniai.cc');
assert.equal(folds(plain(140)),140,'next request to the learned origin is folded');
{const b=plain(140);assert.notEqual(fold(b,X),b,'Xingchi still folds')}
assert.equal(folds(plain(140)),140);
{const o=plain(140);assert.equal(fold(o,'https://other.example/v1/responses'),o,'other origins untouched')}
delete process.env['9R_TURN_FOLD_ORIGINS'];
assert.equal(folds(plain(140)),0,'after a restart the env is gone');
loadLearned();
assert.equal(process.env['9R_TURN_FOLD_ORIGINS'],'https://sub.omniai.cc');
assert.equal(folds(plain(140)),140,'load patch restores learned origins');
learn();
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{}},'no duplicate entry');
assert.equal(process.env['9R_TURN_FOLD_ORIGINS'],'https://sub.omniai.cc','no duplicate env item');
I={success:true,status:200};learn();
I={success:false,status:502,error:'session_turn_limit_exceeded'};learn();
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{}},'success and 502 learn nothing');
I={success:false,status:400,error:LIMIT50};learn();
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{'https://sub.omniai.cc':49}},'50-turn limit lowers the size');
assert.deepEqual(JSON.parse(process.env['9R_TURN_FOLD_BY_ORIGIN']),{'https://sub.omniai.cc':49});
assert.equal(folds(plain(50)),50,'the lower size applies to the next request');
{const o=plain(49);assert.equal(fold(o,N),o,'and 49 turns are under it')}
delete process.env['9R_TURN_FOLD_ORIGINS'];delete process.env['9R_TURN_FOLD_BY_ORIGIN'];
loadLearned();
assert.deepEqual(JSON.parse(process.env['9R_TURN_FOLD_BY_ORIGIN']),{'https://sub.omniai.cc':49},'load patch restores the learned size');
assert.equal(folds(plain(50)),50);
process.env['9R_TURN_FOLD_ORIGINS']='-https://sub.omniai.cc';delete process.env['9R_TURN_FOLD_BY_ORIGIN'];
loadLearned();
assert.equal(process.env['9R_TURN_FOLD_ORIGINS'],'-https://sub.omniai.cc','load patch honours -origin opt-out');
assert.equal(process.env['9R_TURN_FOLD_BY_ORIGIN'],undefined,'opt-out also skips the learned size');
delete process.env['9R_TURN_FOLD_ORIGINS'];
fs.writeFileSync(file,'not-json');I={success:false,status:400,error:LIMIT50};learn();
assert.equal(fs.readFileSync(file,'utf8'),'not-json','broken file is never overwritten');
assert.equal(process.env['9R_TURN_FOLD_ORIGINS'],undefined,'broken file: env unchanged');
loadLearned();
fs.writeFileSync(file,JSON.stringify(['https://legacy.example']));loadLearned();
assert.equal(process.env['9R_TURN_FOLD_ORIGINS'],'https://legacy.example','old array-format file still loads');
{const o=plain(140);assert.notEqual(fold(o,'https://legacy.example/v1/responses'),o)}
// a list the window kept under its own file name stays there: it is read, and written back to the same file
const dir2=fs.mkdtempSync(path.join(os.tmpdir(),'tf-old-'));
process.env.APPDATA=dir2;delete process.env['9R_TURN_FOLD_ORIGINS'];delete process.env['9R_TURN_FOLD_BY_ORIGIN'];
const oldFile=path.join(dir2,'9router-patch','turn-window-origins.json'),newFile=path.join(dir2,'9router-patch','turn-fold-origins.json');
fs.mkdirSync(path.dirname(oldFile),{recursive:true});fs.writeFileSync(oldFile,JSON.stringify({origins:['https://old.example'],turns:{}}));
loadLearned();
assert.equal(process.env['9R_TURN_FOLD_ORIGINS'],'https://old.example','the window\'s list is read where it is');
{const o=plain(140);assert.notEqual(fold(o,'https://old.example/v1/responses'),o)}
I={success:false,status:400,error:LIMIT100};learn();
assert.ok(fs.existsSync(oldFile)&&!fs.existsSync(newFile),'still the old file');
assert.deepEqual(JSON.parse(fs.readFileSync(oldFile,'utf8')),{origins:['https://old.example','https://sub.omniai.cc'],turns:{}});
console.log('TURN-FOLD-AUTO-LEARN-OK');
'''
    )
    run_js(tmp_path, node_script)


@pytest.mark.parametrize("rel", EXECUTORS)
def test_anchor_is_present_once_in_each_copy_of_the_base_executor(catalog, rel):
    by = catalog
    src = _stock(rel, by)
    assert src.count(by[FOLD].find) == 1
    assert by[FOLD].find in _method(src)
    assert engine._TW_WINDOW_STOCK in _method(src), "the cut is gone and its anchor is stock code again"


def test_the_base_executor_has_no_other_copy_in_the_build(catalog):
    """Every copy of the executor must carry the anchor, or that copy sends unfolded bodies.
    Should a later build inline it again, the anchor shows up there and this fails."""
    try:
        build = Path(engine.build_dir())
    except PatchError:
        pytest.skip("installed build not available")
    require_target_build()
    p = catalog[FOLD]
    places = {}
    root = build / "server"
    for f in sorted(root.rglob("*.js")):
        text = f.read_text(encoding="utf-8", errors="replace")
        texts = {f: text}
        engine._migrate_texts(texts, list(catalog.values()))
        text = texts[f]
        n = max(text.count(p.find), text.count(p.replace))
        if n:
            places[f.relative_to(root).as_posix()] = n
    assert places == {rel.removeprefix("server/"): 1 for rel in EXECUTORS}, places


@pytest.mark.parametrize("rel", RUNNABLE)
def test_real_executor_sends_the_folded_body(catalog, rel):
    """The stock executor loop, patched like a real apply, decides per attempt: a history over the
    size reaches a folding origin as text, on a retry alike; with the switch off, and for rounds
    that cannot fold, the wire carries the body as the client sent it — nothing is cut; nobody
    else notices."""
    by = catalog
    p = by[FOLD]
    src = _stock(rel, by)
    assert src.count(p.find) == 1
    method = _method(src.replace(p.find, p.replace))
    assert method.count(p.replace) == 1 and method.count("JSON.stringify(u)") == 1
    _run("const assert=require('node:assert/strict');const METHOD=" + json.dumps(method) + r'''
const http=require('node:http');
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
const send=async(u,b)=>{url=u;seen=[];logs=[];await new Exec().execute({model:'m',body:b,stream:true,credentials:{},
  signal:new AbortController().signal,proxyOptions:null,providerOverrides:null,
  log:{info:(t,m)=>logs.push(t+' '+m),debug:(t,m)=>logs.push('debug '+t+' '+m)}});return seen[0]};
const foldLines=()=>logs.filter(x=>x.startsWith('TURN-FOLD '));
const debugFolds=()=>logs.filter(x=>x.startsWith('debug TURN-FOLD'));
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const X='https://api.xingchiapi.com/v1/responses';
  // --- 137 rounds over 18 user messages to Xingchi: the provider is sent 137 assistant texts and no tool item
  let b=agent(137,8),snapshot=JSON.stringify(b),got=await send(X,b);
  assert.equal(byType(got,/_call$|_output$|^reasoning$/).length,0);
  assert.equal(folded(got).length,137);
  assert.deepEqual(got.input.filter(x=>x.role==='user'),b.input.filter(x=>x.role==='user'));
  assert.equal(got.input.length,155);assert.equal(turnsOf(got),18);
  assert.equal(got.instructions,'sys');assert.deepEqual(got.tools,b.tools);assert.equal(got.store,false);
  assert.equal(JSON.stringify(b),snapshot,'the body the caller holds is not modified');
  assert.deepEqual(foldLines(),['TURN-FOLD 137 turns -> 18 | 137 rounds folded | 429 -> 155 items']);
  assert.deepEqual(debugFolds(),[]);
  // --- a retry of the same attempt is folded too (the fold sits before the per-URL loop)
  fail=1;fetches=0;got=await send(X,agent(137,8));
  assert.equal(fetches,2);assert.equal(seen.length,2);
  assert.ok(seen.every(x=>x.input.length===155&&turnsOf(x)===18));
  // --- the other default origins
  for(const u of ['https://www.xingchiapi.com/v1/responses','https://xingchiapi.com/v1/responses','https://api.keyruo.com/v1/responses']){
    got=await send(u,agent(100));assert.equal(folded(got).length,100,u)}
  // --- with the fold switched off the wire carries what the client sent: nothing is cut any more
  process.env['9R_TURN_FOLD']='0';
  got=await send(X,agent(140));
  assert.deepEqual(got.input,agent(140).input);assert.equal(byType(got,/_call$/).length,140);
  assert.equal(folded(got).length,0);assert.deepEqual(foldLines(),[]);
  delete process.env['9R_TURN_FOLD'];
  // --- rounds the fold cannot express are sent as they are
  const stuck={model:'m',input:[user('shots'),...Array.from({length:90},(_,i)=>[think(i,''),call(i),out(i,image)]).flat()],stream:true};
  got=await send(X,stuck);
  assert.deepEqual(got.input,stuck.input);assert.equal(byType(got,/_call$/).length,90);assert.deepEqual(foldLines(),[]);
  // --- every other destination receives the body untouched
  for(const u of ['https://agentrouter.org/v1/responses','https://api.xingchiapi.com.evil.example/v1/responses',
                  'http://api.xingchiapi.com/v1/responses','https://apixingchiapi.com/v1/responses','https://relay.example/v1/responses']){
    b=agent(140);got=await send(u,b);
    assert.deepEqual(got.input,b.input,u);assert.equal(turnsOf(got),140,u)}
  // --- a chat-completions body to Xingchi is left alone
  b={model:'m',messages:[{role:'user',content:'q'},...Array.from({length:140},()=>({role:'user',content:'x'}))]};
  got=await send('https://api.xingchiapi.com/v1/chat/completions',b);
  assert.deepEqual(got.messages,b.messages);
  // --- within the size nothing is touched
  for(const body of [agent(80),agent(1)]){got=await send(X,body);assert.deepEqual(got.input,body.input);assert.deepEqual(foldLines(),[])}
  // --- an origin added for the fold, a relay in front of the gateway for one
  process.env['9R_TURN_FOLD_ORIGINS']='+https://relay.example,http://127.0.0.1:21128';
  got=await send('https://relay.example/v1/responses',agent(140));
  assert.equal(folded(got).length,140);
  got=await send('http://127.0.0.1:21128/v1/responses',agent(140));
  assert.equal(folded(got).length,140);
  delete process.env['9R_TURN_FOLD_ORIGINS'];
  console.log('TURN-FOLD-EXEC-OK');
  server.closeAllConnections();server.close();
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{server.closeAllConnections?.();server.close()});
''', "TURN-FOLD-EXEC-OK")


def test_installed_build_carries_the_patch_whole_or_not_at_all(catalog):
    if _target_mismatch():
        pytest.skip("installed build does not match target_version")
    require_target_build()
    states = {s.patch.id: s.state for s in engine.scan(engine.build_dir(), [catalog[FOLD], catalog[SAVE], catalog[LOAD]])}
    assert set(states.values()) <= {"applied", "clean"}, states
