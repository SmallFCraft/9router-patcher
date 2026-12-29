'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs');
process.env.APPDATA=process.cwd();fs.mkdirSync('9router-patch',{recursive:true});
const rows=[],row=(name,o)=>rows.push([name,o||{}]);
setTimeout(()=>{fs.writeSync(2,'WATCHDOG rows='+JSON.stringify(rows.map(r=>r[0]))+'\n');process.exit(3)},25000);
let log=[];console.warn=(...a)=>log.push(a.slice(1).join(' '));
const enc=new TextEncoder(),CT={'content-type':'text/event-stream'},ND={'content-type':'application/x-ndjson'},JS={'content-type':'application/json'};
const open=(frames,headers,opts={})=>new Response(new ReadableStream({start(c){for(let f of frames)c.enqueue(typeof f==='string'?enc.encode(f):f);if(!opts.hold)c.close()},cancel(){if(opts.onCancel)opts.onCancel()}}),{headers});
const bytesOf=async r=>Buffer.from(await new Response(r.response.body).arrayBuffer());
const raw=async parts=>Buffer.concat(parts.map(p=>typeof p==='string'?enc.encode(p):p));
async function run(reply,config,opts={}){
 const path='9router-patch/model-guard.json';
 if(config==='__missing__')fs.rmSync(path,{force:true});else{
  let parsed=config;if(typeof config==='string')try{parsed=JSON.parse(config)}catch{}
  if(typeof config!=='string'&&parsed&&typeof parsed==='object'&&!Array.isArray(parsed)&&!Object.hasOwn(parsed,'mode'))parsed={mode:'balanced',...parsed};
  fs.writeFileSync(path,typeof config==='string'&&parsed===config?config:JSON.stringify(parsed));
 }
 if(!opts.keepNote)delete globalThis.$9rGuardNote;log=[];let calls=0,seen=[];
 let bg={execute:async opt=>{const r=await reply(calls++,opt);seen.push(r);return {response:r}}};
 let aD='test',aE=opts.model??'astra';
 /*GUARD*/
 const out=await bg.execute({signal:opts.signal,body:opts.body??{},credentials:{}});
 return {out,calls,log,seen};
}
const withEnv=(vars,fn)=>{const old={};for(const [k,v] of Object.entries(vars)){old[k]=process.env[k];if(v===undefined)delete process.env[k];else process.env[k]=v}return fn().finally(()=>{for(const [k,v] of Object.entries(old)){if(v===undefined)delete process.env[k];else process.env[k]=v}})};
// a first-frame mismatch must end as a local 502 carrying $9guard, with the upstream cancelled
async function rejects(label,reply,cfg,opts={},code='MODEL_MISMATCH'){
 let cancelled=false;const r=await run((n,o)=>reply(n,o),{retry:false,...cfg},opts);
 assert.equal(r.out.response?r.out.response.status:200,502,label+JSON.stringify(r.log));
 assert.equal(r.out.response.$9guard,opts.model??'astra',label);
 assert.equal((await r.out.response.json()).error.code,code,label);
 row(label,{calls:r.calls});
 return r;
}
// a healthy stream must pass byte-exact
async function passes(label,parts,headers,cfg,opts={}){
 const r=await run(()=>open(parts,headers),cfg,opts);
 assert.equal(r.out.response.status,200,label+JSON.stringify(r.log));
 assert.equal(r.out.response.$9rFirstContent,undefined,label+' no timeout marker on a healthy stream');
 assert.ok((await bytesOf(r.out)).equals(await raw(parts)),label+' bytes');
 assert.equal(r.log.filter(l=>l.includes('MODEL_MISMATCH')||l.includes('MODEL_UNVERIFIED')).length,0,label+' log');
 row(label,{});
}
(async()=>{
 // ---------- r1 behaviour kept ----------
 {const r=await run(n=>Response.json({model:n?'astra':'luna-5'}),{mode:'balanced',retry:true});assert.equal(r.calls,2);assert.equal((await r.out.response.json()).model,'astra');row('A1 explicit balanced: early json mismatch -> one retry, then ok')}
 {let cancelled=false;const r=await run(()=>open(['data: {"model":"luna-5"}\n\n'],CT,{hold:true,onCancel:()=>cancelled=true}),{});assert.equal(r.calls,2);assert.equal(r.out.response.status,502);assert.equal(r.out.response.$9guard,'astra');assert.equal((await r.out.response.json()).error.code,'MODEL_MISMATCH');assert.ok(cancelled);row('A2 early sse mismatch -> retry, 502 + $9guard, upstream cancelled')}
 {const r=await run(()=>Response.json({model:'luna-5'}),{mode:'monitor'});assert.equal(r.calls,1);assert.equal(r.out.response.status,200);assert.equal((await r.out.response.json()).model,'luna-5')}
 {const r=await run(()=>Response.json({model:'luna-5'}),{aliases:['luna-5'],retry:false});assert.equal((await r.out.response.json()).model,'luna-5')}
 {const r=await run(()=>Response.json({model:'luna-5'}),{},{body:{tools:[{type:'web_search'}]}});assert.equal(r.calls,1);assert.equal(r.out.response.status,502)}
 {const r=await run(()=>Response.json({}),{mode:'strict',retry:false});assert.equal(r.out.response.status,502);assert.equal(r.out.response.$9guard,'astra');assert.equal((await r.out.response.json()).error.code,'MODEL_UNVERIFIED')}
 {const r=await run(()=>Response.json({}),{retry:false});assert.equal(r.out.response.status,200)}
 {const r=await run(()=>Response.json({model:'luna-5'}),'__missing__');assert.equal(r.calls,1);assert.equal(r.out.response.status,200);assert.equal((await r.out.response.json()).model,'luna-5');assert.equal(r.log.filter(l=>l.includes('MODEL_MISMATCH')).length,0);row('missing config defaults off')}
 {const r=await run(()=>new Response('',{status:401}),{});assert.equal(r.calls,1);assert.equal(r.out.response.status,401)}
 {const r=await run(()=>open(['data: {"model":"astra"}\n\ndata: {"model":"luna-6"}\n\n'],CT),{retry:false});assert.equal(r.out.response.status,200);const t=(await bytesOf(r.out)).toString();assert.ok(t.includes('data: {"model":"astra"}\n\n')&&!t.includes('luna-6')&&t.includes('MODEL_MISMATCH'));row('A8 late mismatch -> in-band error, 200')}
 {const r=await run(()=>open(['data: {"model":"astra"}\n\n'],{...CT,'x-model':'luna-9'}),{retry:false});assert.equal(r.out.response.status,502);assert.equal(r.log.filter(l=>l.includes('MODEL_MISMATCH')).length,1)}
 // ---------- r2: peek window, framing, content types, fields ----------
 await rejects('B1 leading comment frame -> early 502',()=>open([': OPENROUTER PROCESSING\n\n','data: {"model":"luna-5"}\n\n'],CT,{hold:true}),{});
 await rejects('B1b two comment frames + event-only frame',()=>open([': ping\n\n','event: ping\n\ndata:\n\n',': ping\n\n','data: {"model":"luna-5"}\n\n'],CT,{hold:true}),{});
 await rejects('B2 CR-only mismatch -> early 502',()=>open(['data: {"model":"luna-5"}\r\r'],CT,{hold:true}),{});
 await passes('B2b CR-only match passes byte-exact',['data: {"model":"astra"}\r\rdata: {"choices":[{"delta":{"content":"hi"}}]}\r\r'],CT,{mode:'strict'});
 await passes('B24 CRLF split across chunks + LF + CR mix',['data: {"model":"astra"}\r','\n\n','data: {"choices":[{"delta":{"content":"hi"}}]}\r\n\r\n','data: [DONE]\n\n'],CT,{mode:'strict'});
 await rejects('B3 ndjson mismatch -> 502',()=>open(['{"model":"luna-5"}\n'],ND,{hold:true}),{});
 await passes('B3b ndjson match byte-exact',['{"model":"astra"}\n','{"choices":[{"delta":{"content":"hi"}}]}\n'],ND,{mode:'strict'});
 {const r=await run(()=>open(['{"model":"astra"}\n','{"model":"luna-5"}\n'],ND),{retry:false});assert.equal(r.out.response.status,200);const t=(await bytesOf(r.out)).toString();assert.ok(t.includes('{"model":"astra"}\n')&&!t.includes('luna-5')&&t.includes('"code":"MODEL_MISMATCH"'));row('B3c ndjson late mismatch -> in-band error line')}
 await rejects('B4 text/plain SSE mismatch -> 502',()=>open(['data: {"model":"luna-5"}\n\n'],{'content-type':'text/plain'},{hold:true}),{});
 await rejects('B5 nested response.modelVersion',()=>Response.json({response:{model:'astra',modelVersion:'luna-9'}}),{retry:false});
 await rejects('B5b top-level model_version',()=>Response.json({model:'astra',model_version:'luna-9'}),{retry:false});
 {const r=await run(()=>Response.json({model:'astra',modelVersion:'astra'}),{retry:false});assert.equal(r.out.response.status,200)}
 {const gem=['data: '+JSON.stringify({candidates:[{content:{parts:[{text:'x'}]},modelVersion:'gemini-x'}]})+'\n\n'];await rejects('B22 gemini candidates.modelVersion mismatch',()=>open(gem,CT,{hold:true}),{});await passes('B22b gemini match byte-exact',gem,CT,{}, {model:'gemini-x'})}
 // ---------- aliases / normalization / deny ----------
 const AST='gpt-6.3-astra';
 for(const [cfg,reported,ok] of [[{},'gpt-6.3-astra-preview',false],[{},'gpt-6.3-astra-2026-12-15',true],[{},'gpt-6.3-astra:free',true],[{},'openai/gpt-6.3-astra',true],[{normalize:{date:false}},'gpt-6.3-astra-2026-12-15',false],[{normalize:false},'gpt-6.3-astra-2026-12-15',false],[{normalize:false},'gpt-6.3-astra:free',false],[{normalize:false},'openai/gpt-6.3-astra',false],[{normalize:{prefix:false}},'openai/gpt-6.3-astra',false],[{},'models/gpt-6.3-astra',true],[{},'GPT-6.3-ASTRA',true],[{},'gpt-6.3-astra-latest',false]]){
  const r=await run(()=>Response.json({model:reported}),{retry:false,...cfg},{model:AST});
  assert.equal(r.out.response.status,ok?200:502,JSON.stringify([cfg,reported,r.log]));}
 {const r=await run(()=>Response.json({model:'gpt-6.3-astra-preview'}),{aliases:['gpt-6.3-astra-*'],retry:false},{model:AST});assert.equal(r.out.response.status,200);
  const s=await run(()=>Response.json({model:'gpt-6.3-astra-preview'}),{aliases:['*astra-*'],retry:false},{model:AST});assert.equal(s.out.response.status,200);
  const q=await run(()=>Response.json({model:'luna-5'}),{aliases:['gpt-6.3-astra-*'],retry:false},{model:AST});assert.equal(q.out.response.status,502);row('B8 alias glob + normalization')}
 {const r=await run(()=>Response.json({model:'astra'}),{blocked:['*astra*'],retry:false});assert.equal(r.out.response.status,502);const q=await run(()=>Response.json({model:'astra'}),{blocked:['*luna*'],retry:false});assert.equal(q.out.response.status,200);
  const p=await run(()=>Response.json({model:'gpt-6.3-astra'}),{blocked:['astra'],retry:false},{model:'gpt-6.3-astra'});assert.equal(p.out.response.status,200);row('B9 deny wins over allow; blocked ids compare like aliases')}
 // ---------- bad config shapes never throw; default mode is off unless explicitly enabled ----------
 for(const cfg of ['null','{"aliases":"x","blocked":"y"}','{"rules":null}','{"rules":{"test":{"aliases":"z","mode":"bogus"}}}','{"normalize":false}','{"mode":"weird","retry":"no"}','[1,2]','"str"','{"rules":{"test":"str"}}']){
  const r=await run(()=>Response.json({model:'luna-5'}),cfg,{retry:false});assert.equal(r.out.response.status,200,cfg);}
 const explicit=await run(()=>Response.json({model:'luna-5'}),'{"mode":"balanced","aliases":"x","blocked":"y"}',{retry:false});assert.equal(explicit.out.response.status,502);
 {const bad=await run(()=>open(['data: {"model":"luna-5"}\n\n'],CT,{hold:true}),'{not json');assert.equal(bad.calls,1,'malformed config defaults off');assert.equal(bad.out.response.status,200);assert.equal(bad.log.filter(l=>l.includes('config')).length,1);
  const good=await run(()=>Response.json({model:'astra'}),'{not json',{keepNote:true});assert.equal(good.out.response.status,200);assert.equal(good.log.length,0,'the note is rate-limited to once a minute');row('B7 invalid json config -> mode off + one note')}
 {const r=await run(()=>open(['event: error\ndata: {"error":{"status":429}}\n\n'],CT),{mode:'strict',retry:false});assert.equal(r.out.response.status,200);assert.equal((await bytesOf(r.out)).toString(),'event: error\ndata: {"error":{"status":429}}\n\n');row('B20 upstream error frame passes untouched')}
 {const r=await run(()=>open(['data: [DONE]\n\n'],CT),{retry:false});assert.equal(r.out.response.status,200);await rejects('B19b [DONE]-only in strict -> UNVERIFIED',()=>open(['data: [DONE]\n\n'],CT),{mode:'strict'}, {}, 'MODEL_UNVERIFIED')}
 // ---------- window / overflow / late ----------
 {const lead=Array.from({length:12},(_,i)=>': c'+i+'\n\n').join('');const r=await run(()=>open([lead+'data: {"model":"luna-5"}\n\n'],CT),{retry:false});assert.equal(r.out.response.status,200);const t=(await bytesOf(r.out)).toString();assert.ok(t.startsWith(lead)&&!t.includes('luna-5')&&t.includes('MODEL_MISMATCH'));
  await rejects('B12b window exhausted in strict -> UNVERIFIED',()=>open([lead+'data: {"model":"luna-5"}\n\n'],CT),{mode:'strict'}, {}, 'MODEL_UNVERIFIED');row('B12 window exhausted: balanced passes, late mismatch still in-band')}
 {const big='data: '+JSON.stringify({model:'luna-5',pad:'x'.repeat(1100000)});const r=await run(()=>open([big,'\n\n'],CT),{retry:false});assert.equal(r.out.response.status,200);assert.equal((await bytesOf(r.out)).toString(),big+'\n\n');assert.ok(r.log.some(l=>l.includes('FRAME_TOO_LARGE')));
  await rejects('B14b frame over 1 MiB in strict -> UNVERIFIED',()=>open([big,'\n\n'],CT),{mode:'strict'}, {}, 'MODEL_UNVERIFIED');row('B14 frame over 1 MiB: balanced passes through')}
 {const parts=['data: {"choices":[{"delta":{"content":"hello"}}]}\n\n','data: {"model":"luna-5","choices":[{"delta":{"content":"x"}}]}\n\n'];const r=await run(()=>open(parts,CT),{retry:false});assert.equal(r.out.response.status,200);const t=(await bytesOf(r.out)).toString();assert.ok(t.includes('hello')&&!t.includes('luna-5')&&t.includes('MODEL_MISMATCH'));row('B15 delta before model -> late in-band error')}
 await passes('B16 role-only delta then model (strict)',['data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n','data: {"model":"astra","choices":[{"delta":{"content":"hi"}}]}\n\n'],CT,{mode:'strict'});
 {const e=enc.encode('\u00e9');await passes('B13 byte-exact across chunk splits and a split UTF-8 sequence',['data: {"model":"astr','a"}\n','\n','data: {"choices":[{"delta":{"content":"caf',e.slice(0,1),e.slice(1),'!Utf8=\u00e9"}}]}\n\n'],CT,{mode:'strict'})}
 await passes('B17 usage-only frame with model then [DONE]',['data: {"model":"astra","choices":[{"delta":{"content":"ok"}}]}\n\n','data: {"model":"astra","choices":[],"usage":{"total_tokens":3}}\n\n','data: [DONE]\n\n'],CT,{mode:'strict'});
 // ---------- deadlines ----------
 await withEnv({'9R_GUARD_PEEK_TIMEOUT_MS':'60'},async()=>{
  let cancelled=false;const slow=()=>new Response(new ReadableStream({start(c){setTimeout(()=>{try{c.enqueue(enc.encode('data: {"model":"astra"}\n\n'));c.close()}catch{}},250)},cancel(){cancelled=true}}),{headers:CT});
  const r=await run(slow,{retry:false});assert.equal(r.out.success,false);assert.equal(r.out.status,504);assert.equal(r.out.code,'9R_FIRST_CONTENT_TIMEOUT');assert.equal(r.out.error,'upstream first content timeout after 60ms');assert.equal(r.out.response.$9rFirstContent,'upstream first content timeout after 60ms','model-guard-stop reads the marker off the Response');assert.equal((await r.out.response.json()).error.code,'9R_FIRST_CONTENT_TIMEOUT');assert.ok(cancelled,'upstream cancelled');assert.ok(r.log.some(l=>l.includes('PEEK_TIMEOUT')));
  process.env['9R_GUARD_PEEK_TIMEOUT_MS']='0';const r0=await run(slow,{retry:false});assert.equal(r0.out.response.status,200);assert.equal((await bytesOf(r0.out)).toString(),'data: {"model":"astra"}\n\n');
 });
 await withEnv({'9R_GUARD_PEEK_TIMEOUT_MS':undefined,'9R_FIRST_CONTENT_TIMEOUT_MS':'0'},async()=>{const slow=()=>new Response(new ReadableStream({start(c){setTimeout(()=>{try{c.enqueue(enc.encode('data: {"model":"astra"}\n\n'));c.close()}catch{}},120)}}),{headers:CT});const r=await run(slow,{retry:false});assert.equal(r.out.response.status,200)});
 await withEnv({'9R_GUARD_PEEK_TIMEOUT_MS':'0','9R_FIRST_CONTENT_TIMEOUT_MS':'60'},async()=>{const slow=()=>new Response(new ReadableStream({start(c){setTimeout(()=>{try{c.enqueue(enc.encode('data: {"model":"astra"}\n\n'));c.close()}catch{}},120)}}),{headers:CT});const r=await run(slow,{retry:false});assert.equal(r.out.response.status,200)});
 row('B10 peek deadline: default = 9R_FIRST_CONTENT_TIMEOUT_MS, explicit knob, 0 disables');
 await withEnv({'9R_GUARD_PEEK_TIMEOUT_MS':'5000'},async()=>{
  const stuck=signal=>new Response(new ReadableStream({pull(){return new Promise((_,rej)=>{signal.addEventListener('abort',()=>rej(signal.reason),{once:true});if(signal.aborted)rej(signal.reason)})}}),{headers:CT});
  const ac=new AbortController();setTimeout(()=>ac.abort(Object.assign(Error('response header timeout after 1ms'),{code:'9R_RESPONSE_HEADER_TIMEOUT'})),40);
  const r=await run(()=>stuck(ac.signal),{retry:false},{signal:ac.signal});assert.equal(r.out.success,false);assert.equal(r.out.status,504);assert.equal(r.out.code,'9R_FIRST_CONTENT_TIMEOUT');assert.equal(r.out.response.$9rFirstContent,'upstream first content timeout after 5000ms');
  const ac2=new AbortController();setTimeout(()=>ac2.abort(Error('client went away')),40);
  await assert.rejects(run(()=>stuck(ac2.signal),{retry:false},{signal:ac2.signal}),/client went away/);
 });
 await withEnv({'9R_GUARD_PEEK_TIMEOUT_MS':undefined,'9R_FIRST_CONTENT_TIMEOUT_MS':'0'},async()=>{
  const ac=new AbortController();setTimeout(()=>ac.abort(Object.assign(Error('response header timeout after 1ms'),{code:'9R_RESPONSE_HEADER_TIMEOUT'})),40);
  const stuck=signal=>new Response(new ReadableStream({pull(){return new Promise((_,rej)=>{signal.addEventListener('abort',()=>rej(signal.reason),{once:true})})}}),{headers:CT});
  await assert.rejects(run(()=>stuck(ac.signal),{retry:false},{signal:ac.signal}),/response header timeout/);
 });
 row('B11 header-timeout abort during peek -> 504 first-content; client abort rethrows; 0 disables the conversion');
 await withEnv({'9R_GUARD_BODY_TIMEOUT_MS':'60'},async()=>{
  let cancelled=false;const r=await run(()=>new Response(new ReadableStream({start(c){},cancel(){cancelled=true}}),{headers:JS}),{retry:false});assert.equal(r.out.success,false);assert.equal(r.out.status,504);assert.equal(r.out.code,'9R_FIRST_CONTENT_TIMEOUT');assert.equal(r.out.error,'upstream response body timeout after 60ms');assert.equal(r.out.response.$9rFirstContent,'upstream response body timeout after 60ms');assert.ok(cancelled);
  const slowJson=()=>new Response(new ReadableStream({start(c){setTimeout(()=>{try{c.enqueue(enc.encode('{"model":"astra"}'));c.close()}catch{}},200)}}),{headers:JS});const s=await run(slowJson,{retry:false});assert.equal(s.out.response.status,504);
 });
 await withEnv({'9R_GUARD_BODY_TIMEOUT_MS':undefined,'9R_ATTEMPT_DEADLINE_MS':'80'},async()=>{const slowJson=()=>new Response(new ReadableStream({start(c){setTimeout(()=>{try{c.enqueue(enc.encode('{"model":"astra"}'));c.close()}catch{}},200)}}),{headers:JS});const s=await run(slowJson,{retry:false});assert.equal(s.out.response.status,504)});
 await withEnv({'9R_GUARD_BODY_TIMEOUT_MS':undefined,'9R_ATTEMPT_DEADLINE_MS':undefined},async()=>{
   const slowJson=()=>new Response(new ReadableStream({start(c){setTimeout(()=>{try{c.enqueue(enc.encode('{"model":"astra"}'));c.close()}catch{}},50)}}),{headers:JS});const s=await run(slowJson,{retry:false});assert.equal(s.out.response.status,200);assert.equal((await s.out.response.json()).model,'astra');
   await passes('B18b split json body',['{"model":"ast','ra"}'],JS,{mode:'strict'});
 });
 row('B18 body deadline for non-stream json: knob, falls back to 9R_ATTEMPT_DEADLINE_MS');
 // ---------- rule do fingerprint ghi (main.py /api/fingerprint/block): blocked ["*"] + note ----------
 // router không biết tới `note`: chặn hẳn cặp provider/model, và không làm hỏng rule alias viết tay
 await rejects('X1 fingerprint rule blocked ["*"] + note -> 502',()=>open(['data: {"model":"astra"}\n\ndata: [DONE]\n\n'],CT),{retry:false,rules:{'test/astra':{blocked:['*'],note:'fingerprint: khớp gpt-6-luna 99.9%'}}});
 {const r=await run(()=>open(['data: {"model":"astra"}\n\ndata: [DONE]\n\n'],CT),{retry:false,rules:{'test/other':{blocked:['*'],note:'fingerprint: x'}}});assert.equal(r.out.response.status,200);row('X2 fingerprint rule for another pair leaves this one alone',{})}
 await passes('X3 note on a hand-written alias rule is ignored -> passes byte-exact',['data: {"model":"luna-5"}\n\ndata: [DONE]\n\n'],CT,{retry:false,rules:{'test/astra':{aliases:['luna-5'],note:'hand-written'}}});
 // ---------- r3 scope: `models` = patterns of the REQUESTED model; a request outside it skips the guard ----------
 {const r=await run(()=>Response.json({model:'luna-5'}),{models:['astra'],retry:true},{model:'deepseek-v4'});assert.equal(r.calls,1);assert.equal(r.out.response.status,200);assert.equal((await r.out.response.json()).model,'luna-5');assert.equal(r.log.length,0);assert.equal(r.out.response.$9guard,undefined);row('S1 scope: a request for another model skips the guard (no retry, no log)')}
 {const r=await run(()=>Response.json({model:'luna-5'}),{models:['astra'],retry:true});assert.equal(r.calls,2);assert.equal(r.out.response.status,502);row('S2 scope: a listed model is still guarded')}
 {const r=await run(()=>Response.json({model:'luna-5'}),{models:['gpt-6.3-astra'],retry:false},{model:'gpt-6.3-astra-2026-12-15'});assert.equal(r.out.response.status,502,'date suffix compares like an alias');
  const p=await run(()=>Response.json({model:'luna-5'}),{models:['gpt-6.3-astra'],retry:false},{model:'openai/gpt-6.3-astra'});assert.equal(p.out.response.status,502,'vendor prefix compares like an alias');
  const q=await run(()=>Response.json({model:'luna-5'}),{models:['gpt-6.3-astra'],retry:false},{model:'gpt-6.3-astra-mini'});assert.equal(q.out.response.status,200,'a pattern without * must be the whole id');row('S3 scope pattern compares like an alias: date suffix and vendor prefix match, a longer id does not')}
 {const r=await run(()=>Response.json({model:'luna-5'}),{models:['*astra*'],retry:false},{model:'gpt-6.3-astra'});assert.equal(r.out.response.status,502);
  const p=await run(()=>Response.json({model:'luna-5'}),{models:['*astra*'],retry:false},{model:'luna-5'});assert.equal(p.out.response.status,200);row('S4 scope glob')}
 {const r=await run(()=>Response.json({}),{mode:'strict',models:['astra'],retry:false},{model:'other'});assert.equal(r.calls,1);assert.equal(r.out.response.status,200);assert.equal(r.log.length,0);row('S5 strict + model outside the scope: a body without a model id passes, nothing logged')}
 for(const cfg of [{models:[]},{models:'astra'},{models:null},{models:{a:1}}]){
  const r=await run(()=>Response.json({model:'luna-5'}),{...cfg,retry:false},{model:'other'});assert.equal(r.out.response.status,502,JSON.stringify(cfg)+' an empty or wrong-shaped scope = every model');}
 {const r=await run(()=>Response.json({model:'luna-5'}),{mode:'off',models:['astra'],retry:false});assert.equal(r.calls,1);assert.equal(r.out.response.status,200)}
 {const r=await run(()=>open(['data: {"model":"luna-5"}\n\ndata: [DONE]\n\n'],CT),{models:['astra'],retry:false},{model:'other'});assert.equal(r.out.response.status,200);assert.equal((await bytesOf(r.out)).toString(),'data: {"model":"luna-5"}\n\ndata: [DONE]\n\n');assert.equal(r.log.length,0);row('S6 scope: a mismatching stream for another model passes byte-exact')}
 console.log('ROWS '+JSON.stringify(rows));process.exit(0);
})().catch(e=>{console.error('HARNESS FAIL',(e&&e.stack||e));console.error('LOG '+JSON.stringify(log));process.exit(1)});
