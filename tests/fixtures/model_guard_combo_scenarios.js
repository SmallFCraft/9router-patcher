'use strict';
const assert=require('node:assert/strict');
const out=o=>console.log('ROW '+JSON.stringify(o));
const sticky=new Map(),cleared=[];
v.hp=(combo,sess,models)=>{const e=sticky.get(combo+':'+sess);return e&&models.includes(e.model)?e.model:null};
v.V9=(combo,sess,model)=>{sticky.set(combo+':'+sess,{model,lastUsed:Date.now()})};
v.F5=(combo,sess)=>{cleared.push([combo,sess||null]);for(const k of [...sticky.keys()])if(k.startsWith(combo+':'))sticky.delete(k)};
const good=()=>new Response('data: {"choices":[{"delta":{"content":"ok"}}]}\n\n',{headers:{'content-type':'text/event-stream'}});
const plainFail=()=>new Response(JSON.stringify({error:{message:'upstream empty stream'}}),{status:502,headers:{'content-type':'application/json'}});
const guardFail=()=>Object.assign(Response.json({error:{code:'MODEL_MISMATCH',message:'MODEL_MISMATCH'}},{status:502}),{$9guard:'astra'});
const lateFail=()=>Response.json({error:{code:'MODEL_MISMATCH',message:'[502]: model guard: MODEL_MISMATCH'}},{status:502});
const unverifiedFail=()=>Object.assign(Response.json({error:{code:'MODEL_UNVERIFIED',message:'MODEL_UNVERIFIED'}},{status:502}),{$9guard:'astra'});
const passFail=()=>new Response(JSON.stringify({error:{code:'MODEL_MISMATCH_TIMEOUT'}}),{status:502,headers:{'content-type':'application/json'}});
async function play(label,models,reply){
 sticky.clear();cleared.length=0;const calls=[];
 v.V9('combo1','sess-1',models[0]);
 const r=await H({body:{},models,comboName:'combo1',comboStrategy:'smart',sessionId:'sess-1',smartPolicy:'strict',autoSwitch:false,log:{info(){},warn(){}},handleSingleModel:async(_,model)=>{calls.push(model);return reply(model)}});
 out({label,status:r.status,stickyAfter:sticky.get('combo1:sess-1')?.model||null,cleared:cleared.length,calls});
 return {calls,cleared,status:r.status,stickyAfter:sticky.get('combo1:sess-1')?.model||null};
}
(async()=>{
 let a=await play('A_guard_marker_no_same_model',['a/astra','b/other'],m=>m==='a/astra'?guardFail():good());assert.deepEqual(a.calls,['a/astra']);assert.equal(a.status,502);assert.equal(a.stickyAfter,null);assert.equal(a.cleared.length,1);
 let c=await play('C_guard_marker_same_model',['a/astra','b/other','c/astra'],m=>m==='a/astra'?guardFail():good());assert.deepEqual(c.calls,['a/astra','c/astra']);assert.equal(c.stickyAfter,null);assert.equal(c.cleared.length,1);
 let d=await play('D_late_marker',['a/astra','b/other','c/astra'],m=>m==='a/astra'?lateFail():good());assert.deepEqual(d.calls,['a/astra','c/astra']);assert.equal(d.stickyAfter,null);assert.equal(d.cleared.length,1);
 let u=await play('U_unverified_marker',['a/astra','b/other','c/astra'],m=>m==='a/astra'?unverifiedFail():good());assert.deepEqual(u.calls,['a/astra','c/astra']);
 let e=await play('E_plain_failure_control',['a/astra','b/other','c/astra'],m=>m==='a/astra'?plainFail():good());assert.deepEqual(e.calls,['a/astra','b/other']);
 let p=await play('P_lookalike_code_control',['a/astra','b/other','c/astra'],m=>m==='a/astra'?passFail():good());assert.deepEqual(p.calls,['a/astra','b/other']);
 let f=await play('F_late_marker_no_same_model',['a/astra','b/other'],m=>m==='a/astra'?lateFail():good());assert.deepEqual(f.calls,['a/astra']);assert.equal(f.status,502);assert.equal(f.stickyAfter,null);
 console.log('COMBO-OK');process.exit(0);
})().catch(e=>{console.error('HARNESS FAIL',(e&&e.stack||e));process.exit(1)});
