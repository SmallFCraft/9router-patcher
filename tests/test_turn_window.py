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
and to KeyRuo (the same gateway: 99 model turns accepted and 100 refused, measured 2026-12-13) at
9R_XINGCHI_TURN_WINDOW (80) model turns: the oldest turns and their tool results go, the opening
messages, every other item and the newest turns stay, and the cut moves in steps so the prompt prefix
is stable between steps. A body with at most 80 model turns is not touched.

Since 2.2.27.2 the window reads its rule from the environment on every call, so a gateway that moves
its limit, or a new provider behind the same one, is a restart away and not a release:
9R_TURN_WINDOW_ORIGINS adds an origin, or drops one with a leading `-`, and
9R_TURN_WINDOW_BY_ORIGIN (JSON, {origin: size}) sets the size of one origin over the general knob.

The executor method below is the real one from the installed build, run against a local server that
only records what it is sent; no provider is involved."""
import json
import subprocess
from pathlib import Path

import pytest

import app_paths
import engine
from engine import PatchError, apply, revert, scan
from test_catalog_05123 import catalog, require_target_build, run_js  # noqa: F401  (fixture)
from test_engine import _anchor_placements, ok_check, read, state_for, write
from test_response_header_timeout import EXEC_HEAD, EXEC_TAIL

# 0.5.123 carried a second copy in systemone/route.js; 0.6.3 uses one shared chunk.
EXECUTORS = ("server/chunks/8553.js",)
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


def _stock(rel: str, by) -> str:
    """A file of the installed build with the two executor patches undone (skips without a build)."""
    try:
        src = (engine.build_dir() / rel).read_text(encoding="utf-8")
    except (OSError, AttributeError):
        pytest.skip("installed build not available")
    for pid in ("turn-window-xingchi", "response-header-timeout-no-retry",
                "strip-nul-from-request-body"):
        p = by[pid]
        if p.replace in src:
            src = src.replace(p.replace, p.find)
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


KEYRUO = "https://api.keyruo.com/v1/responses"
# what the two earlier releases wrote where the window now reads its rule: a guard over the origin,
# 2.2.27 with three origins and 2.2.27.1 with KeyRuo added, each followed by the line that read the size
GUARD_2_2_27 = ('if("https://api.xingchiapi.com"!==$9o&&"https://xingchiapi.com"!==$9o&&'
                '"https://www.xingchiapi.com"!==$9o)return $9b;')
GUARD_2_2_27_1 = GUARD_2_2_27.replace(")return $9b;", '&&"https://api.keyruo.com"!==$9o)return $9b;')
WINDOW_LINE = 'let $9m=Number(process.env["9R_XINGCHI_TURN_WINDOW"]||80);'
GUARD_NOW = "if(!$9w($9o))return $9b;"


def test_keyruo_gets_the_xingchi_turn_window(catalog, tmp_path):
    """KeyRuo (api.keyruo.com) runs the same gateway as Xingchi under the same rule, one notch
    tighter: measured on 2026-12-13 with the stored key, 99 model turns are accepted and 100 are
    refused (400 session_turn_limit_exceeded). It gets the same window, so the body it is sent
    stays under that limit at every length; look-alike hosts and other bodies are untouched."""
    run_js(tmp_path, "const win=(b,u,p='openai-compatible-chat-fixture')=>(" + window_function(catalog["turn-window-xingchi"])
           + ")(b,u,p);\n" + r'''
const K='https://api.keyruo.com/v1/responses',X='https://api.xingchiapi.com/v1/responses';
const user=(t='task')=>({type:'message',role:'user',content:[{type:'input_text',text:t}]});
const call=i=>({type:'function_call',call_id:'c'+i,name:'Read',arguments:'{}'});
const out=i=>({type:'function_call_output',call_id:'c'+i,output:'r'+i});
const agent=n=>({model:'m',instructions:'sys',input:[user(),...Array.from({length:n},(_,i)=>[call(i),out(i)]).flat()],
  tools:[{type:'function',name:'Read',parameters:{}}],stream:true,store:false});
const calls=b=>b.input.filter(x=>x.type==='function_call').map(x=>x.call_id);
const turnsOf=b=>{let t=0,prev=0;for(const x of b.input){const c=x.type==='message'?(x.role==='user'?1:x.role==='assistant'?2:0):(x.type==='reasoning'||/_call$/.test(x.type))?2:/_output$/.test(x.type)?3:0;if(c===2&&prev!==2)t++;prev=c}return t};
const wellFormed=b=>b.input.filter(x=>x.type==='function_call_output').every(o=>calls(b).includes(o.call_id));
// 140 model turns: the same cut as on Xingchi — the task and the newest 76, whole rounds
let b=agent(140),snapshot=JSON.stringify(b),o=win(b,K);
assert.equal(calls(o).length,140-4*16);assert.equal(calls(o)[0],'c64');assert.equal(calls(o).at(-1),'c139');
assert.equal(o.input[0],b.input[0]);assert.equal(o.instructions,'sys');assert.deepEqual(o.tools,b.tools);
assert.equal(JSON.stringify(b),snapshot,'the request body is never mutated');
assert.deepEqual(calls(win(agent(140),K)),calls(win(agent(140),X)),'and Xingchi is cut the same way');
// every length lands inside KeyRuo's own limit of 99
for(let n=81;n<=400;n+=3){const w=win(agent(n),K);assert.ok(turnsOf(w)<=80,'n='+n);assert.ok(wellFormed(w),'n='+n)}
// at most 80 model turns: the very same object
for(const n of [0,1,79,80]){const h=agent(n);assert.equal(win(h,K),h,'n='+n)}
// look-alike hosts, another scheme or port, and a chat-completions body: untouched
for(const u of ['https://keyruo.com/v1/responses','https://api.keyruo.com.evil.example/v1/responses',
                'https://evil.example/api.keyruo.com/v1/responses','http://api.keyruo.com/v1/responses',
                'https://api.keyruo.com:444/v1/responses','https://agentrouter.org/v1/responses','not a url',undefined,'']){
  assert.equal(win(agent(140),u).input.length,281,String(u));}
const chat={model:'m',messages:[{role:'user',content:'q'}]};assert.equal(win(chat,K),chat);
''', )


@pytest.mark.parametrize("release, guard", [("2.2.27", GUARD_2_2_27), ("2.2.27.1", GUARD_2_2_27_1)])
def test_earlier_turn_window_revisions_are_rewritten_never_dead(catalog, tmp_path, monkeypatch, release, guard):
    """turn-window-xingchi: 2.2.27 wrote a guard over three origins, 2.2.27.1 added KeyRuo, and 2.2.27.2
    moves the origin list and the window size into the environment. The replace wraps the anchor, so a
    build patched by an earlier release holds neither the new replace nor the old find: without the
    entry the catalogue reads `dead-anchor` there and refuses to write anything. With it the old guard
    and the old line that read the size are rewritten in place and the build equals a fresh apply.
    The earlier payload is rebuilt from the catalogue the way the entry describes it.
    0.6.3 starts with no migrations (pre-target payloads belong to a different build), so the entry is
    injected here purely to keep the rewrite mechanics covered."""
    p = catalog["turn-window-xingchi"]
    r = p.replace
    span = r[r.index("let $9no="):r.index("(!Number.isFinite($9m)")]        # what the entries write
    assert r.count(span) == 1 and GUARD_NOW in span
    assert "9R_TURN_WINDOW_ORIGINS" in span and "9R_TURN_WINDOW_BY_ORIGIN" in span
    assert p.find not in span and guard not in r and WINDOW_LINE not in r
    assert [e for e in engine._MIGRATIONS if e[0] == p.id] == []
    earlier = r.replace(span, guard + WINDOW_LINE)              # what that release wrote, byte for byte
    assert earlier != r and earlier.count(guard + WINDOW_LINE) == 1
    assert p.find not in earlier and r not in earlier and earlier.endswith(TAIL)
    every = list(catalog.values())
    rel, head, tail = "server/chunks/567.js", "async execute(a,b,c){let u=", ";return u}"

    def build(name, payload):
        b = tmp_path / name
        b.mkdir()
        write(b, rel, head + payload + tail)
        return b

    # without the entries: dead anchor, and nothing is written
    b0 = build("no_migration", earlier)
    assert state_for(scan(b0, every), p.id).state == "dead-anchor"
    with monkeypatch.context() as mp:
        mp.setattr(engine, "_MIGRATIONS", [])
        with pytest.raises(PatchError, match="dead anchor"):
            apply(b0, every, ids=[p.id], check=ok_check())
    assert read(b0 / rel) == head + earlier + tail
    # with a synthetic entry: pre-target payloads are not migrated in the 0.6.3 catalogue.
    entries = [(p.id, guard + WINDOW_LINE, span)]
    with monkeypatch.context() as mp:
        mp.setattr(engine, "_MIGRATIONS", entries)
        b = build("upgrade", earlier)
        assert state_for(scan(b, every), p.id).state == "dead-anchor"
        assert apply(b, every, ids=[p.id], check=ok_check()) == [rel]
        assert apply(b, every, ids=[p.id], check=ok_check()) == []   # idempotent
        assert read(b / rel) == head + r + tail
        assert state_for(scan(b, every), p.id).state == "applied"
        fresh = build("pristine", p.find)
        assert apply(fresh, every, ids=[p.id], check=ok_check()) == [rel]
        assert read(b / rel) == read(fresh / rel)
        assert revert(b, every, p.id, ok_check()) == [rel]           # the patch still reverts
        assert read(b / rel) == head + p.find + tail
        # the entry rewrites only that span: the current payload and a pristine anchor are left alone
        texts = {"old": head + earlier + tail, "now": head + r + tail, "clean": head + p.find + tail}
        assert engine._migrate_texts(texts, every) == 1 and texts["old"] == head + r + tail
        assert engine._migrate_texts(texts, every) == 0
        assert texts["now"] == head + r + tail and texts["clean"] == head + p.find + tail


def test_window_rule_comes_from_the_environment(catalog, tmp_path):
    """2.2.27.2: the origins of the window and its size are read from the environment on every call,
    so a gateway that moves its limit, or a new provider behind the same one, is a restart away and
    not a release. An origin is matched as an origin (scheme, host, port): case, a trailing slash, a
    path or the default port in the file do not matter. Junk is ignored, a broken map switches
    nothing off, and nothing here ever throws."""
    run_js(tmp_path, "const win=(b,u,p='openai-compatible-chat-fixture')=>(" + window_function(catalog["turn-window-xingchi"])
           + ")(b,u,p);\n" + r'''
const X='https://api.xingchiapi.com/v1/responses',K='https://api.keyruo.com/v1/responses',N='https://new.example/v1/responses';
const KEYS=['9R_TURN_WINDOW_ORIGINS','9R_TURN_WINDOW_BY_ORIGIN','9R_XINGCHI_TURN_WINDOW'];
const withEnv=(env,fn)=>{const save=KEYS.map(k=>[k,process.env[k]]);for(const k of KEYS)delete process.env[k];
  Object.assign(process.env,env);try{return fn()}finally{for(const [k,v] of save){if(v===undefined)delete process.env[k];else process.env[k]=v}}};
const user=()=>({type:'message',role:'user',content:[{type:'input_text',text:'task'}]});
const call=i=>({type:'function_call',call_id:'c'+i,name:'Read',arguments:'{}'});
const out=i=>({type:'function_call_output',call_id:'c'+i,output:'r'+i});
const agent=n=>({model:'m',instructions:'sys',input:[user(),...Array.from({length:n},(_,i)=>[call(i),out(i)]).flat()],
  tools:[{type:'function',name:'Read',parameters:{}}],stream:true,store:false});
const calls=b=>b.input.filter(x=>x.type==='function_call').length;
// n model turns under a window of w: the oldest go in steps of w/5 until at most w are left
const kept=(n,w)=>{const s=Math.max(1,Math.floor(w/5));return n-s*Math.ceil((n-w)/s)};
// --- the default rule: four origins at 80; an origin nobody listed is left alone
for(const u of [X,K])assert.equal(calls(win(agent(140),u)),kept(140,80),u);
for(const u of [N,'https://api.keyruo.com.evil.example/v1/responses','https://keyruo.com/v1/responses','not a url',undefined,'']){
  const b=agent(140);assert.equal(win(b,u),b,String(u))}
// --- 9R_TURN_WINDOW_ORIGINS: adds an origin, `-origin` drops one; read on every call, no restart
const d=agent(140);assert.equal(win(d,N),d);
process.env['9R_TURN_WINDOW_ORIGINS']='https://new.example';
assert.equal(calls(win(agent(140),N)),kept(140,80),'added');
assert.equal(calls(win(d,N)),kept(140,80),'the body that was left alone a moment ago, in the same process');
delete process.env['9R_TURN_WINDOW_ORIGINS'];assert.equal(win(d,N),d,'and left alone again');
for(const list of [' HTTPS://New.Example/ ',' https://new.example:443/v1/responses ',' https://new.example , https://new.example/ ',
                   ',, ,-not-a-url, - ,https://new.example']){
  withEnv({'9R_TURN_WINDOW_ORIGINS':list},()=>assert.equal(calls(win(agent(140),N)),kept(140,80),list))}
withEnv({'9R_TURN_WINDOW_ORIGINS':'-https://api.keyruo.com/'},()=>{
  const b=agent(140);assert.equal(win(b,K),b,'KeyRuo dropped');assert.equal(calls(win(agent(140),X)),kept(140,80),'Xingchi keeps the window')});
withEnv({'9R_TURN_WINDOW_ORIGINS':'-https://api.keyruo.com,https://api.keyruo.com/'},()=>assert.equal(calls(win(agent(140),K)),kept(140,80),'dropped and added back'));
withEnv({'9R_TURN_WINDOW_ORIGINS':'-https://api.keyruo.com,-https://api.xingchiapi.com,-https://xingchiapi.com,-https://www.xingchiapi.com'},()=>{
  for(const u of [X,K,'https://xingchiapi.com/v1/responses','https://www.xingchiapi.com/v1/responses']){const b=agent(140);assert.equal(win(b,u),b,'off everywhere '+u)}});
// one origin is exactly one origin: a look-alike host, another scheme or port is somebody else
withEnv({'9R_TURN_WINDOW_ORIGINS':'https://api.keyruo.com.evil.example'},()=>{
  assert.equal(calls(win(agent(140),K)),kept(140,80),'KeyRuo still by its own name');
  assert.equal(calls(win(agent(140),'https://api.keyruo.com.evil.example/v1/responses')),kept(140,80),'the look-alike by its own')});
// --- 9R_TURN_WINDOW_BY_ORIGIN: a size of its own for one origin
withEnv({'9R_TURN_WINDOW_BY_ORIGIN':JSON.stringify({'https://api.xingchiapi.com':30,'https://api.keyruo.com/':40})},()=>{
  assert.equal(calls(win(agent(100),X)),kept(100,30),'Xingchi at 30');assert.equal(calls(win(agent(140),K)),kept(140,40),'KeyRuo at 40')});
for(const key of [' HTTPS://API.KeyRuo.com ','https://api.keyruo.com:443/v1/responses']){
  withEnv({'9R_TURN_WINDOW_BY_ORIGIN':JSON.stringify({[key]:40})},()=>assert.equal(calls(win(agent(140),K)),kept(140,40),key))}
withEnv({'9R_TURN_WINDOW_BY_ORIGIN':'{"https://api.xingchiapi.com":"60"}'},()=>assert.equal(calls(win(agent(100),X)),kept(100,60),'a numeric string'));
// it beats the general knob; the origins it does not name take that knob
withEnv({'9R_TURN_WINDOW_BY_ORIGIN':'{"https://api.xingchiapi.com":30}','9R_XINGCHI_TURN_WINDOW':'50'},()=>{
  assert.equal(calls(win(agent(140),X)),kept(140,30),'per origin wins');
  assert.equal(calls(win(agent(140),'https://xingchiapi.com/v1/responses')),kept(140,50),'the others take the general knob')});
// where the general knob is off, one origin can keep a window of its own; 1 is off for one origin
withEnv({'9R_TURN_WINDOW_BY_ORIGIN':'{"https://api.xingchiapi.com":40}','9R_XINGCHI_TURN_WINDOW':'0'},()=>{
  assert.equal(calls(win(agent(140),X)),kept(140,40));const b=agent(140);assert.equal(win(b,K),b)});
withEnv({'9R_TURN_WINDOW_BY_ORIGIN':'{"https://api.xingchiapi.com":1,"https://api.keyruo.com":0}'},()=>{
  const b=agent(140);assert.equal(win(b,X),b,'1 is off for that origin');assert.equal(calls(win(agent(140),K)),kept(140,80),'0 is not a size: the general knob')});
// a broken map, or a value that is not a number, adds nothing and switches nothing off: the general knob
withEnv({'9R_TURN_WINDOW_BY_ORIGIN':'{"https://api.xingchiapi.com":40}','9R_XINGCHI_TURN_WINDOW':'30'},()=>{
  assert.equal(calls(win(agent(100),X)),kept(100,40),'a per-origin size keeps its own where the general knob is tighter')});
for(const junk of ['{','','null','5','"40"','[40]','{"https://api.xingchiapi.com":"abc"}','{"https://api.xingchiapi.com":""}',
                   '{"https://api.xingchiapi.com":{"n":40}}','{"https://api.xingchiapi.com":[40]}','{"https://api.xingchiapi.com":true}',
                   '{"https://api.xingchiapi.com":false}','{"https://api.xingchiapi.com":null}','{"":40}','{"not a url":40}','{"https://new.example":40}']){
  withEnv({'9R_TURN_WINDOW_BY_ORIGIN':junk,'9R_XINGCHI_TURN_WINDOW':'50'},()=>{
    assert.equal(calls(win(agent(140),X)),kept(140,50),'junk map takes the general knob: '+junk);
    const b=agent(140);assert.equal(win(b,N),b,'a junk map names no new origin: '+junk)})}
// the knobs are read on every call: a value changed under a running process takes effect at once
process.env['9R_XINGCHI_TURN_WINDOW']='40';assert.equal(calls(win(agent(100),X)),kept(100,40));
process.env['9R_TURN_WINDOW_BY_ORIGIN']='{"https://api.xingchiapi.com":60}';assert.equal(calls(win(agent(100),X)),kept(100,60));
delete process.env['9R_TURN_WINDOW_BY_ORIGIN'];assert.equal(calls(win(agent(100),X)),kept(100,40));
''', )


def test_anchor_is_stock_code_right_after_the_transform_hook(catalog):
    by = catalog
    p = by["turn-window-xingchi"]
    assert p.find == "u=this.transformRequest(a,b,c,e)" + TAIL
    assert p.replace == "u=(" + window_function(p) + ARGS + TAIL
    assert p.group == p.id, "one standalone patch: its anchor sits in every copy of the base executor"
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


def test_the_base_executor_has_no_other_copy_in_the_build(catalog):
    """Every copy of the executor must carry the anchor, or that copy sends unwindowed bodies.
    0.5.123 had a second copy in systemone/route.js; should a later build inline it again, the
    anchor shows up there and this fails."""
    try:
        build = Path(engine.build_dir())
    except PatchError:
        pytest.skip("installed build not available")
    require_target_build()
    places = _anchor_placements(build, catalog["turn-window-xingchi"])
    places = {k: v for k, v in places.items() if k != "chunks/6492.js"}
    assert sorted(places) == sorted(rel.removeprefix("server/") for rel in EXECUTORS), places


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




def test_turn_window_auto_learns_an_origin_from_session_turn_limit(catalog, tmp_path):
    """OmniAI (sub.omniai.cc, 2026-12-24) answers 400 session_turn_limit_exceeded at 100 model
    turns but is not in the default origin list. The save patch learns the connection's baseUrl
    origin into %APPDATA%/9router-patch/turn-window-origins.json and 9R_TURN_WINDOW_ORIGINS, so
    the turn-window helper cuts the next request; the load patch restores it after a restart.
    A lower turn limit in the message ("reached 50 model turns") also tightens the origin's
    window; "reached 100" leaves the default 80 alone. A leading `-origin` opt-out is honoured
    by both patches, a broken file is never overwritten, and old array-format files still load.
    Other 400s, other providers and a missing baseUrl change nothing."""
    save = catalog["turn-window-auto-learn-save"].replace
    load = catalog["turn-window-auto-learn-load"].replace
    save_stmt = save[save.index(";(()=>{"):save.index("})();", save.index(";(()=>{")) + 5]
    load_stmt = load[load.index("(()=>{"):load.index("})();", load.index("(()=>{")) + 5]
    assert save.startswith(save_stmt)
    assert "if(J?.requestScoped)return I.response;let K=null,L=I.resetsAtMs||J?.resetsAtMs;" in save
    assert load.startswith('let{provider:A,model:B}=w,C=i?.headers?.get("user-agent")||"",D=new Set,E=null,F=null,G=null;')
    node_script = (
        "const win=(b,u,p='openai-compatible-responses-x')=>(" + window_function(catalog["turn-window-xingchi"]) + ")(b,u,p);\n"
        + "let A='openai-compatible-responses-ae533293-e6f1-4641-b110-9a805a7256f3',B='gpt-6.3-astra',"
        + "b={providerSpecificData:{baseUrl:'https://sub.omniai.cc/v1'}},"
        + "I={success:false,status:400,error:''},x={warn:(tag,msg)=>{if(tag==='TURN-WINDOW')globalThis.learned=msg}};\n"
        + "function learn(){" + save_stmt + "}\n"
        + "function loadLearned(){globalThis.$9rTWLoaded=0;" + load_stmt + "}\n"
        + r'''
const fs=require('fs'),path=require('path'),os=require('os');
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'tw-auto-'));
process.env.APPDATA=dir;delete process.env['9R_TURN_WINDOW_ORIGINS'];delete process.env['9R_TURN_WINDOW_BY_ORIGIN'];
const file=path.join(dir,'9router-patch','turn-window-origins.json');
const user=()=>({type:'message',role:'user',content:[{type:'input_text',text:'task'}]});
const call=i=>({type:'function_call',call_id:'c'+i,name:'Read',arguments:'{}'});
const out=i=>({type:'function_call_output',call_id:'c'+i,output:'r'+i});
const agent=n=>({model:'m',instructions:'sys',input:[user(),...Array.from({length:n},(_,i)=>[call(i),out(i)]).flat()],tools:[{type:'function',name:'Read',parameters:{}}],stream:true,store:false});
const calls=b=>b.input.filter(x=>x.type==='function_call').length;
const N='https://sub.omniai.cc/v1/responses',X='https://api.xingchiapi.com/v1/responses';
const LIMIT100='[400]: {"error":{"code":"session_turn_limit_exceeded","message":"当前会话模型已回复 100 轮，达到上限。This conversation has reached 100 model turns."}}';
const LIMIT50='[400]: {"error":{"code":"session_turn_limit_exceeded","message":"This conversation has reached 50 model turns."}}';
let body=agent(140);assert.equal(calls(win(body,N)),140,'unknown origin untouched before learning');
I={success:false,status:400,error:'[400]: {"error":{"code":"invalid_request"}}'};learn();
assert.equal(fs.existsSync(file),false,'non-turn-limit 400 learns nothing');
I={success:false,status:400,error:LIMIT100};
b.providerSpecificData.baseUrl='';learn();assert.equal(fs.existsSync(file),false,'missing baseUrl learns nothing');
b.providerSpecificData.baseUrl='https://sub.omniai.cc/v1';
const realA=A;A='anthropic-compatible-abc';learn();assert.equal(fs.existsSync(file),false,'non openai-compatible provider learns nothing');A=realA;
process.env['9R_TURN_WINDOW_ORIGINS']='-https://sub.omniai.cc';learn();
assert.equal(fs.existsSync(file),false,'-origin opt-out blocks learning');
delete process.env['9R_TURN_WINDOW_ORIGINS'];
globalThis.learned=null;learn();
assert.ok(globalThis.learned&&globalThis.learned.includes('https://sub.omniai.cc'),'learned log line');
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{}},'100-turn limit keeps default 80 window');
assert.equal(process.env['9R_TURN_WINDOW_ORIGINS'],'https://sub.omniai.cc');
assert.equal(calls(win(agent(140),N)),140-4*16,'next request to the learned origin is windowed');
assert.equal(calls(win(agent(140),X)),140-4*16,'Xingchi still windowed');
assert.equal(calls(win(agent(140),'https://other.example/v1/responses')),140,'other origins untouched');
delete process.env['9R_TURN_WINDOW_ORIGINS'];
assert.equal(calls(win(agent(140),N)),140,'after a restart the env is gone');
loadLearned();
assert.equal(process.env['9R_TURN_WINDOW_ORIGINS'],'https://sub.omniai.cc');
assert.equal(calls(win(agent(140),N)),140-4*16,'load patch restores learned origins');
learn();
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{}},'no duplicate entry');
assert.equal(process.env['9R_TURN_WINDOW_ORIGINS'],'https://sub.omniai.cc','no duplicate env item');
I={success:true,status:200};learn();
I={success:false,status:502,error:'session_turn_limit_exceeded'};learn();
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{}},'success and 502 learn nothing');
I={success:false,status:400,error:LIMIT50};learn();
assert.deepEqual(JSON.parse(fs.readFileSync(file,'utf8')),{origins:['https://sub.omniai.cc'],turns:{'https://sub.omniai.cc':49}},'50-turn limit tightens the window');
assert.deepEqual(JSON.parse(process.env['9R_TURN_WINDOW_BY_ORIGIN']),{'https://sub.omniai.cc':49});
assert.equal(calls(win(agent(140),N)),41,'tighter window applies to the next request');
delete process.env['9R_TURN_WINDOW_ORIGINS'];delete process.env['9R_TURN_WINDOW_BY_ORIGIN'];
loadLearned();
assert.deepEqual(JSON.parse(process.env['9R_TURN_WINDOW_BY_ORIGIN']),{'https://sub.omniai.cc':49},'load patch restores the learned size');
assert.equal(calls(win(agent(140),N)),41);
process.env['9R_TURN_WINDOW_ORIGINS']='-https://sub.omniai.cc';delete process.env['9R_TURN_WINDOW_BY_ORIGIN'];
loadLearned();
assert.equal(process.env['9R_TURN_WINDOW_ORIGINS'],'-https://sub.omniai.cc','load patch honours -origin opt-out');
assert.equal(process.env['9R_TURN_WINDOW_BY_ORIGIN'],undefined,'opt-out also skips the learned size');
delete process.env['9R_TURN_WINDOW_ORIGINS'];
fs.writeFileSync(file,'not-json');I={success:false,status:400,error:LIMIT50};learn();
assert.equal(fs.readFileSync(file,'utf8'),'not-json','broken file is never overwritten');
assert.equal(process.env['9R_TURN_WINDOW_ORIGINS'],undefined,'broken file: env unchanged');
loadLearned();
fs.writeFileSync(file,JSON.stringify(['https://legacy.example']));loadLearned();
assert.equal(process.env['9R_TURN_WINDOW_ORIGINS'],'https://legacy.example','old array-format file still loads');
console.log('TURN-WINDOW-AUTO-LEARN-OK');
'''
    )
    run_js(tmp_path, node_script)

