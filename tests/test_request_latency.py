"""Run the stock 0.6.5 handler tail, base executor and commit guard against loopback."""
import pytest

import engine
from test_catalog_05123 import catalog, require_target_build, run_js
from test_response_header_timeout import EXEC_HEAD, EXEC_TAIL


def _pipeline(catalog, chunk):
    require_target_build()
    chunks = engine.build_dir() / 'server/chunks'
    handler = (chunks / '8895.js').read_text(encoding='utf-8')
    transport = (chunks / chunk).read_text(encoding='utf-8')
    start = handler.index('if(bl.connectionProxyEnabled&&bl.connectionNoProxy){')
    tail = handler[start:handler.index('}u=(S.then?', start)]
    start = transport.index(EXEC_HEAD)
    method = transport[start:transport.index(EXEC_TAIL, start) + len(EXEC_TAIL)]
    peek = catalog['empty-stream-fallback'].replace.split('let $pk=', 1)[1].rsplit(';return await $pk(', 1)[0]
    return 'const peek=' + peek + ';\n' + r'''
const http=require('node:http'),delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const d={cI:{},DR:x=>x||{attempts:0},pH:3000,gx:{BAD_GATEWAY:502,RATE_LIMITED:429}},g={s(){}};
const seen=[],lines=[],counts={},sockets=new Set();
const frame='data: {"type":"response.output_text.delta","delta":"PRIVATE_OUTPUT"}\n\n';
const end='data: {"type":"response.completed","response":{}}\n\n';
const server=http.createServer(async(req,res)=>{
  let raw='';req.setEncoding('utf8');for await(const chunk of req)raw+=chunk;
  const {mode}=JSON.parse(raw);seen.push(raw);sockets.add(req.socket);
  counts[mode]=(counts[mode]||0)+1;
  if(mode==='drop')return req.socket.destroy();
  if(mode==='abort')return;
  if(mode==='retry'&&counts[mode]===1){res.writeHead(502);return res.end('PRIVATE_ERROR')}
  if(mode==='json')return res.end('{"answer":42}');
  if(mode==='slow')await delay(90);
  res.writeHead(200,{'content-type':'text/event-stream'});res.flushHeaders();
  if(mode==='empty')return res.end();
  if(mode==='slow')await delay(75);
  res.write(frame);
  if(mode==='slow')await delay(60);
  res.end(end);
});
let url;
const send=(target,options)=>{assert.equal(target,url);return fetch(target,options)};
const f={proxyAwareFetch:send,Fm:send};
class Exec{
  constructor(){this.provider='fixture';this.config={retry:{502:{attempts:1,delayMs:5}}}}
  shouldRetry(){return false}
  getFallbackCount(){return 1}
  buildUrl(){return url}
  transformRequest(a,b){return b}
  buildHeaders(){return {'content-type':'application/json','authorization':'Bearer PRIVATE_HEADER'}}
''' + method + r'''
}
const executor=new Exec();
async function route(a,tag,bg=executor,client=new AbortController(),broken=false){
  const S={line:(key,icon,msg)=>{if(msg.startsWith('LATENCY ')){
    if(broken)throw Error('log unavailable');lines.push({key,msg});
  }},debug(){}};
  const aF=Date.now()-30,aH=tag,aD='fixture',aE='PRIVATE_MODEL',aG='PRIVATE_SESSION',a4='fixture',
    a6={},a7=null,a8='responses',aI=a8,aQ=a8,aW=a.mode!=='json',aY=aW,aX=false,au=null,
    X=null,Y='fixture',Z='',V=null,$='PRIVATE_KEY',c={apiKey:'PRIVATE_KEY'},bl={},bf=null,bh=null,bi=()=>{},
    $clientSignal=client.signal,bk={signal:client.signal,handleComplete(){},handleError(){}},
    a3={logTargetRequest(){},logError(){}},C={g4(){}},i={h:{OPENAI_RESPONSES:'responses-api'}},
    t={E5:async()=>{},ox:async()=>{}},w={$R(){},Fo(){}},r={gx:d.gx},
    p={lR:()=>'',A1:status=>({success:false,status})},
    y={N:async({providerResponse})=>({success:true,response:new Response(await providerResponse.text())})},
    z={$:()=>({}),M:({providerResponse})=>peek(providerResponse.body,{}, {controller:bk})};
  let aw=a,ax,ay,az,aA,aB,aC;
''' + tail + r'''
}
const records=key=>lines.filter(x=>x.key===key).map(({msg})=>Object.fromEntries(
  msg.split(' ').slice(1).map(pair=>pair.split('='))));
async function request(body,tag,...args){
  const result=await route(body,tag,...args);
  assert.equal(result.success,true);assert.equal(await result.response.text(),body.mode==='json'?'{"answer":42}':frame+end);
}
process.env['9R_STREAM_COMMIT_BYTES']='16384';
process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='3000';
process.env['9R_RESPONSE_HEADER_TIMEOUT_MS']='0';
process.env['9R_REQUEST_LATENCY']='1';
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  url='http://127.0.0.1:'+server.address().port+'/v1/responses?PRIVATE_URL';
'''


END = r'''
  assert.doesNotMatch(JSON.stringify(lines),/PRIVATE_|héllo|127\.0\.0\.1|Bearer|\/responses/);
})().catch(error=>{console.error(error);process.exitCode=1})
.finally(()=>{server.closeAllConnections();server.close()});
'''


@pytest.mark.parametrize('chunk', ['8553.js', '6492.js'])
def test_real_executor_emits_payload_free_utf8_latency_snapshot(catalog, tmp_path, chunk):
    run_js(tmp_path, _pipeline(catalog, chunk) + r'''
  const body={mode:'slow',input:'héllo 🌎 PRIVATE_PROMPT',tool:{arguments:'PRIVATE_ARGS'}};
  await request(body,'A');assert.deepEqual(seen,[JSON.stringify(body)]);
  const [row]=records('A');assert.equal(lines.length,1,'one correlated LATENCY snapshot');
  assert.equal(row.stage,'commit');assert.equal(row.attempt,'1');assert.match(row.id,/^\d+$/);
  assert.equal(Number(row.wire_bytes),Buffer.byteLength(seen[0]));
  for(const name of ['prepare_ms','serialize_ms','queue_ms','send_ms','wait_headers_ms','first_chunk_ms','after_chunk_ms','commit_ms'])
    assert.match(row[name],/^\d+$/,name);
  assert.ok(+row.prepare_ms>=25);assert.ok(+row.wait_headers_ms>=65);
  assert.ok(+row.first_chunk_ms>=50);assert.ok(+row.after_chunk_ms>=40);
  assert.ok(+row.commit_ms>=220);
  await request({mode:'json'},'B');assert.equal(records('B')[0].commit_ms,'none');
''' + END)


def test_latency_switch_off_and_concurrent_attempts_are_isolated(catalog, tmp_path):
    run_js(tmp_path, _pipeline(catalog, '8553.js') + r'''
  delete process.env['9R_REQUEST_LATENCY'];await request({mode:'default'},'off');
  assert.equal(lines.length,0);assert.equal(globalThis.$9rLatencyStorage,undefined);
  process.env['9R_REQUEST_LATENCY']=' YES ';
  const slow={mode:'slow',input:'PRIVATE_LARGE'.repeat(400)},fast={mode:'fast'};
  await Promise.all([request(slow,'S'),request(fast,'F')]);
  assert.equal(lines.length,2);assert.equal(lines[0].key,'F');
  const [s]=records('S'),[f]=records('F');assert.notEqual(s.id,f.id);
  assert.equal(+s.wire_bytes,Buffer.byteLength(JSON.stringify(slow)));
  assert.equal(+f.wire_bytes,Buffer.byteLength(JSON.stringify(fast)));
  assert.ok(+s.first_chunk_ms>=50);assert.ok(+s.wait_headers_ms>=65);
  await request({mode:'json'},'broken',executor,undefined,true);
  process.env['9R_REQUEST_LATENCY']='0';await request({mode:'json'},'off');
  assert.equal(lines.length,2);assert.equal(seen.length,5);assert.ok(sockets.size<seen.length);
''' + END)


def test_retries_errors_and_missing_transport_events(catalog, tmp_path):
    run_js(tmp_path, _pipeline(catalog, '8553.js') + r'''
  await request({mode:'retry'},'R');assert.equal(counts.retry,2);
  const rows=records('R');assert.equal(rows.length,2);assert.equal(rows[0].id,rows[1].id);
  assert.deepEqual(rows.map(x=>x.attempt),['1','2']);assert.equal(rows[0].commit_ms,'none');
  assert.equal(rows[1].stage,'commit');assert.equal(rows[0].status,'502');assert.equal(rows[1].status,'200');
  const once=new Exec();once.config={};
  assert.equal((await route({mode:'drop'},'D',once)).status,502);
  assert.equal(records('D')[0].stage,'error');assert.equal(records('D')[0].wait_headers_ms,'none');
  const client=new AbortController();setTimeout(()=>client.abort(),50);
  assert.equal((await route({mode:'abort'},'A',once,client)).status,499);
  assert.equal(records('A')[0].stage,'error');
  const empty=await route({mode:'empty'},'E');assert.equal(empty.success,false);
  assert.equal(records('E')[0].commit_ms,'none');assert.equal(records('E')[0].first_chunk_ms,'none');
  f.proxyAwareFetch=async()=>new Response(frame+end);
  await request({mode:'no-channel'},'N');const [missing]=records('N');
  assert.equal(missing.transport_requests,'0');
  f.proxyAwareFetch=async(...args)=>{await (await send(...args)).text();return send(...args)};
  await request({mode:'two-hops'},'T');const [multiple]=records('T');
  assert.equal(counts['two-hops'],2);assert.equal(multiple.transport_requests,'2');
  for(const row of [missing,multiple]){
    assert.match(row.fetch_ms,/^\d+$/);
    for(const name of ['queue_ms','send_ms','wait_headers_ms','first_chunk_ms','after_chunk_ms'])
      assert.equal(row[name],'none');
  }
  assert.equal(lines.length,7);
''' + END)


def test_latency_groups_revert_independently(catalog, tmp_path, monkeypatch):
    require_target_build()
    source = engine.build_dir() / 'server/chunks'
    build = tmp_path / 'build'
    chunks = build / 'server/chunks'
    chunks.mkdir(parents=True)
    original = {chunks / name: (source / name).read_bytes()
                for name in ('8895.js', '8553.js', '6492.js')}
    for path, data in original.items():
        path.write_bytes(data)
    monkeypatch.setattr(engine, 'build_dir', lambda: build)
    monkeypatch.setattr(engine, 'BACKUP_ROOT', tmp_path / 'backups')
    patches = [p for p in catalog.values() if p.id.startswith('request-latency-')]
    for group in ('request-latency', 'request-latency-transport'):
        engine.revert(build, patches, group)
        for state in engine.scan(build, patches):
            assert state.state == ('clean' if state.patch.group == group else 'applied')
        run_js(tmp_path, _pipeline(catalog, '8553.js') + r'''
  await request({mode:'fast'},'partial');assert.equal(lines.length,0);assert.equal(seen.length,1);
''' + END)
        engine.apply(build, patches)
        assert engine.apply(build, patches) == []
        assert all(path.read_bytes() == data for path, data in original.items())
