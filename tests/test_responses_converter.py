from pathlib import Path

from test_catalog_05123 import catalog, run_js


def test_responses_converter_stops_on_terminal_cancel_or_deadline(catalog, tmp_path):
    source = (Path(__file__).parent / 'fixtures/responses_converter_05123.js').read_text(encoding='utf-8')
    for patch in catalog.values():
        if patch.group == 'responses-read' and patch.find in source:
            source = source.replace(patch.find, patch.replace)
    run_js(tmp_path, 'const factory=' + source + r''';
const deps={84994:{A:async reader=>reader.read(),k:class IdleTimeout extends Error{}},60210:{HR:x=>x},43659:{A1:(status,error)=>({success:false,status,error})},41004:{gx:{BAD_GATEWAY:502}},14170:{h:{OPENAI_RESPONSES:'responses'}},35024:{xq:{}},86171:{Fo:()=>({}),qr:()=>{},$R:x=>x},47370:{ox:async()=>{}}};
const load=id=>deps[id]||{},out={};load.d=(obj,fields)=>{for(const [k,v] of Object.entries(fields))Object.defineProperty(obj,k,{get:v})};factory({},out,load);
const watchdog=setTimeout(()=>{throw Error('converter still waiting')},1500);
const event=(name,data)=>new TextEncoder().encode(`event: ${name}\r\ndata: ${JSON.stringify(data)}\r\n\r\n`);
async function run(start,client=new AbortController()){
  const body=new ReadableStream({start,cancel:()=>new Promise(()=>{})});
  return out.I({providerResponse:new Response(body,{headers:{'content-type':'text/event-stream'}}),sourceFormat:'responses',targetFormat:'responses',requestStartTime:Date.now(),trackDone:()=>{},appendLog:()=>{},clientSignal:client.signal});
}
(async()=>{
  process.env['9R_ATTEMPT_DEADLINE_MS']='100';
  const item={type:'message',content:[{type:'output_text',text:'OK'}]};
  const ok=await run(c=>{for(const b of event('response.completed',{response:{output:[item],usage:{output_tokens:3}}}))c.enqueue(Uint8Array.of(b))});
  assert.ok(ok.success);const json=await ok.response.json();assert.deepEqual(json.output,[item]);assert.equal(json.usage.output_tokens,3);
  const silent=await run(()=>{});assert.equal(silent.status,504);
  const client=new AbortController();const pending=run(()=>{},client);client.abort();assert.equal((await pending).status,499);
  const genuine=await run(c=>c.error(Object.assign(Error('lost'),{name:'ResponseAborted'})));assert.equal(genuine.status,502);
  const failed=await run(c=>c.enqueue(event('response.failed',{response:{error:{message:'failed'}}})));assert.equal(failed.status,502);
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
''')
