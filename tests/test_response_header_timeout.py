"""Response-header timeout for streaming requests.

response-header-timeout (8895.js) + response-header-timeout-no-retry (567.js).

Why (2026-12-12): the stock executor timer FETCH_CONNECT_TIMEOUT_MS (180 s after
connect-timeout-180s) covers connect AND headers; when it fires, the executor retries the
same URL up to three times before the combo sees a failure. Measured over three days of
router logs: 53 of 3544 healthy streams got their first token after 60 s (max 257 s), so the
60 s first proposed would have cut ~1.5% of good requests; one request waited 172.8 s and
then failed with ECONNRESET. Default 120 s (p99.8). Only streaming requests; <=0 disables.

The signal expression and the executor method below are the real catalogue bytes; the
server is a local socket that never answers, so no provider is involved."""
import json

import pytest

import engine
from test_catalog_05123 import catalog, require_target_build, run_js

EXEC_HEAD = "async execute({model:a,body:b,stream:c,credentials:e,signal:h,log:i,proxyOptions:j=null,providerOverrides:k=null,directFetch:l=null}){"
EXEC_TAIL = "throw n||Error(`All ${m} URLs failed with status ${o}`)}"


def signal_expr(patch):
    """The `signal:` argument of the patched upstream call: source of an arrow IIFE."""
    r = patch.replace
    return r[r.index("signal:") + len("signal:"):r.index(",log:d,proxyOptions:bb")]


def patches():
    return {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}


def test_header_timeout_anchor_only_swaps_the_signal_and_stops_before_the_catch():
    by = patches()
    p = by["response-header-timeout"]
    tail = "au=a.response,av=a.url,aw=a.headers,ax=a.transformedBody,bc=a.responseFormat||aL;let b=(0,C.g4)(ar);b?.size&&(as=new Map([...as||[],...b])),aX.logTargetRequest(av,aw,ax)}"
    assert p.find == "signal:ba.signal,log:d,proxyOptions:bb,providerOverrides:aq});" + tail
    assert p.replace.endswith(",log:d,proxyOptions:bb,providerOverrides:aq});ba.$9rl?.();" + tail)
    assert "catch(c)" not in p.find and "catch(c)" not in p.replace      # chatcore-client-cancel-status inserts there
    assert p.replace.count("ba.$9rl") == 3 and 'code:"9R_RESPONSE_HEADER_TIMEOUT"' in p.replace
    # it must neither begin inside another patch's replace nor have another patch begin inside its own find
    for other in by.values():
        if other.id == p.id:
            continue
        assert not other.replace.endswith(p.find[:32]), other.id
        assert not p.find.endswith(other.find[:16]), other.id
        assert p.find not in other.replace and p.replace not in other.replace, other.id
    n = by["response-header-timeout-no-retry"]
    assert n.find == '"AbortError"===b.name&&!a)throw b;'
    assert n.replace == '"AbortError"===b.name&&!a||"9R_RESPONSE_HEADER_TIMEOUT"===b?.code)throw b;'
    assert n.group == n.id and p.group == p.id            # two files: the engine forbids one group across files


def test_header_timeout_signal_expression(catalog, tmp_path):
    run_js(tmp_path, "const iife=" + json.dumps(signal_expr(catalog["response-header-timeout"])) + r''';
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const native=globalThis.setTimeout,delays=[];
globalThis.setTimeout=(fn,ms,...rest)=>{delays.push(ms);return native(fn,ms,...rest)};
const mk=()=>({signal:new AbortController().signal,$9rl:undefined});
const build=(aT,ba)=>new Function('aT','ba','return '+iife)(aT,ba);
(async()=>{
  delete process.env['9R_RESPONSE_HEADER_TIMEOUT_MS'];
  // non-streaming request: untouched, no timer at all
  let ba=mk();assert.equal(build(false,ba),ba.signal);assert.deepEqual(delays,[]);
  // default 120 s, a separate signal, and the cleanup hook stops it
  ba=mk();let s=build(true,ba);
  assert.notEqual(s,ba.signal);assert.deepEqual(delays,[120000]);assert.equal(s.aborted,false);
  assert.equal(typeof ba.$9rl,'function');ba.$9rl();assert.equal(ba.$9rl,null);ba.$9rl?.();
  await sleep(30);assert.equal(s.aborted,false,'the cleanup hook stops the timer');
  // budget per value: anything unusable is the default
  for(const [env,ms] of [['30',30],['abc',120000],['2147483648',120000],['1e30',120000],['',120000]]){
    process.env['9R_RESPONSE_HEADER_TIMEOUT_MS']=env;ba=mk();delays.length=0;
    s=build(true,ba);assert.deepEqual(delays,[ms],env);ba.$9rl();     // not under test: release the timer
  }
  // fires: the signal aborts with a plain Error that carries the code
  process.env['9R_RESPONSE_HEADER_TIMEOUT_MS']='30';ba=mk();s=build(true,ba);
  await sleep(90);
  assert.equal(s.aborted,true);assert.equal(s.reason.name,'Error');assert.equal(s.reason.code,'9R_RESPONSE_HEADER_TIMEOUT');
  assert.equal(s.reason.message,'response header timeout after 30ms');assert.equal(s.reason.stack,'');
  // a client cancel still propagates through the composed signal
  process.env['9R_RESPONSE_HEADER_TIMEOUT_MS']='60000';const client=new AbortController();
  ba={signal:client.signal,$9rl:undefined};s=build(true,ba);assert.equal(s.aborted,false);
  client.abort();assert.equal(s.aborted,true);ba.$9rl?.();
  // <= 0 disables
  for(const env of ['0','-1']){process.env['9R_RESPONSE_HEADER_TIMEOUT_MS']=env;ba=mk();delays.length=0;assert.equal(build(true,ba),ba.signal);assert.deepEqual(delays,[],env)}
  globalThis.setTimeout=native;
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def _executor_method(with_no_retry: bool) -> str:
    """`execute` of the installed base executor (module 74957), patched like a real apply.

    0.6.3 upstream: the executor's own timer aborts with a plain Error and the catch recognises
    it by `z.reason===w.signal.reason`; a header-timeout error is neither that nor an AbortError,
    so it takes the retry branch until the no-retry patch makes it terminal."""
    require_target_build()
    by = patches()
    try:
        src = (engine.build_dir() / "server" / "chunks" / "567.js").read_text(encoding="utf-8")
    except (OSError, AttributeError) as exc:
        pytest.skip(f"installed build not available: {exc}")
    if by["response-header-timeout-no-retry"].replace in src:        # already patched install: go back to stock
        src = src.replace(by["response-header-timeout-no-retry"].replace, by["response-header-timeout-no-retry"].find)
    start = src.index(EXEC_HEAD)
    method = src[start:src.index(EXEC_TAIL, start) + len(EXEC_TAIL)]     # EXEC_TAIL ends with the method's `}`
    assert method.count(by["response-header-timeout-no-retry"].find) == 1
    if with_no_retry:
        method = method.replace(by["response-header-timeout-no-retry"].find, by["response-header-timeout-no-retry"].replace)
    return method


@pytest.mark.parametrize("no_retry", [True, False])
def test_real_executor_gives_up_once_the_header_budget_is_spent(catalog, tmp_path, no_retry):
    """The stock executor loop against a socket that never answers. With the no-retry
    patch the failure surfaces at once; without it the loop re-sends the same URL three
    more times first, which is what the second patch removes."""
    method = _executor_method(no_retry)
    run_js(tmp_path, "const iife=" + json.dumps(signal_expr(catalog["response-header-timeout"])) + ";const METHOD=" + json.dumps(method) + r''';
const http=require('node:http');
const server=http.createServer(()=>{});
const d={cI:{},DR:x=>x,pH:1000,gx:{BAD_GATEWAY:502}},g={s(){}};
let calls=0;
const f={proxyAwareFetch:(u,o)=>{calls++;return fetch(u,o)}};
const Base=new Function('d','e','f','g','h','i','return class{'+METHOD+'}')(d,{},f,g,{}, {});
process.env['9R_RESPONSE_HEADER_TIMEOUT_MS']='60';                       // read when the signal is built
const ba={signal:new AbortController().signal,$9rl:undefined},signal=new Function('aT','ba','return '+iife)(true,ba);
let url;
class Exec extends Base{constructor(){super();this.provider='fixture';this.config={retry:{502:{attempts:3,delayMs:5}}}}
  getFallbackCount(){return 1}buildUrl(){return url}transformRequest(a,b){return b}buildHeaders(){return {}}}
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  url=`http://127.0.0.1:${server.address().port}/v1/chat/completions`;
  const t0=Date.now();let err;
  try{await new Exec().execute({model:'m',body:{},stream:true,credentials:{},signal,log:{debug(){}},proxyOptions:null,providerOverrides:null})}
  catch(e){err=e}
  ba.$9rl?.();
  const elapsed=Date.now()-t0;
  assert.ok(err,'a silent upstream must fail the attempt');assert.equal(err.code,'9R_RESPONSE_HEADER_TIMEOUT');
  assert.equal(err.message,'response header timeout after 60ms');
  assert.equal(calls,NO_RETRY?1:4,'fetch attempts');
  assert.ok(elapsed<900,elapsed+'ms');
  console.log('HEADER-OK');
  server.closeAllConnections();server.close();
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{server.closeAllConnections?.();server.close()});
'''.replace("NO_RETRY", "true" if no_retry else "false"))
