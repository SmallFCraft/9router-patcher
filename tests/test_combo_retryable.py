"""combo-retryable-over-rejection (order 157): the real combo loop (fixture) with the real patched
classifier; no provider calls. A request rejection (a request-scoped 4xx) must not hide a failure the
client would have retried, or a client that does not retry 4xx drops the turn (2026-12-27)."""
import json
from pathlib import Path

import engine
from test_catalog_05123 import catalog, run_js

FIXTURES = Path(__file__).parent / "fixtures"
SCOPED_ASSIGNMENT = 'F=l||String(k.status),H||(H=k.status),I||(I=k);continue}'
TOO_LARGE = json.dumps({"error": {"code": "request_too_large", "type": "invalid_request_error",
                                  "message": "This request is too large to process. Shorten the conversation, remove large "
                                             "attachments or tool definitions, or lower max_tokens, then try again."}})


def _classifier_source(catalog, tmp_path, monkeypatch):
    """The classifier of module 12557 with the two catalogue statements that shape a 4xx, as the router carries it."""
    original = json.loads((FIXTURES / "recover_05123.json").read_text(encoding="utf-8"))["clean"]
    build = tmp_path / "classifier-build"
    build.mkdir()
    chunk = build / "classifier.js"
    chunk.write_text(original, encoding="utf-8")
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    patches = [catalog["service-error-fast-recover"], catalog["4xx-rotate-instead-of-abort"]]
    assert engine.apply(build, patches) == ["classifier.js"]
    assert all(s.state == "applied" for s in engine.scan(build, patches))
    return chunk.read_text(encoding="utf-8")


def test_payload_only_adds_the_final_choice(catalog):
    patch = catalog["combo-retryable-over-rejection"]
    assert patch.order == 157 and patch.group == patch.id
    combo = (FIXTURES / "combo_05123.js").read_text(encoding="utf-8")
    assert combo.count(patch.find) == 1
    assert "\n" not in patch.find and "\n" not in patch.replace
    # the scoped branch no longer writes the failure state the final answer reads …
    assert patch.find.count(SCOPED_ASSIGNMENT) == 1
    assert patch.replace.count("I||(I=k);continue}") == 1
    # … and everything between that branch and the final answer is kept byte for byte
    head = patch.find[:patch.find.index(SCOPED_ASSIGNMENT)]
    kept = patch.find[patch.find.index("s&&s>0&&s<=5e3&&"):patch.find.index("if(I)return i.warn(")]
    assert patch.replace.startswith(head + "I||(I=k);continue}" + kept)
    assert patch.replace.endswith('L=I?F+` | another model rejected the request (${I.status})`:F||"All combo models unavailable";')
    # both knobs are read on every request; nothing is cached
    assert patch.replace.count('process.env["9R_COMBO_RETRY_OVER_REJECT"]') == 1
    assert patch.replace.count('process.env["9R_COMBO_RETRY_WINDOW_MS"]') == 1
    assert '?3e5:Number($9rW)' in patch.replace and "9R_COMBO_RETRY_OVER_REJECT" in patch.why
    # only a status a client retries (5xx, 429) is allowed to win over the rejection
    assert "H>=500||429===H" in patch.replace
    assert "9R_COMBO_RETRY_OVER_REJECT" not in patch.find and "$9r" not in patch.find


def test_retryable_failure_wins_over_a_request_rejection(catalog, tmp_path, monkeypatch):
    classifier = _classifier_source(catalog, tmp_path, monkeypatch)
    patch = catalog["combo-retryable-over-rejection"]
    combo = (FIXTURES / "combo_05123.js").read_text(encoding="utf-8")
    script = combo.replace(patch.find, patch.replace)
    script = "const classifierSource=" + json.dumps(classifier) + ";\nconst TOO_LARGE=" + json.dumps(TOO_LARGE) + ";\n" + script
    script += r'''
// the rule table the router ships with: key failures lock long, 429 backs off
const T2=[{status:401,cooldownMs:12e4},{status:402,cooldownMs:12e4},{status:403,cooldownMs:12e4},
  {status:404,cooldownMs:12e4},{status:429,backoff:!0}];
const classify=Function('d','e',classifierSource+';return f')({t2:T2,EQ:{maxLevel:15},wf:3e4},()=>2e3);
const o={Cf:500},j={JA:new Set()},l={},k={},C=new Map();
const d={hk:classify,Qo:at=>String(Math.max(1,Math.ceil((new Date(at).getTime()-Date.now())/1e3)))};
const e={h_:()=>null};
const h={Xh:model=>({provider:model.split('/')[0]})};
const f={wO:(status,message,retryAt,hint)=>new Response(JSON.stringify({error:{message}}),
  {status,headers:{"Content-Type":"application/json","Retry-After":hint}})};
const warns=[];
const log={info(){},warn:(...a)=>warns.push(a.map(x=>typeof x==="string"?x:JSON.stringify(x)).join(" "))};
const body={messages:[{role:"user",content:"fixture question"}]};
const fail=(status,message,extra={})=>new Response(JSON.stringify({error:{message},...extra}),
  {status,headers:{"Content-Type":"application/json"}});
const tooLarge=()=>new Response(TOO_LARGE,{status:413,headers:{"Content-Type":"application/json"}});
const ok=()=>new Response(JSON.stringify({choices:[{message:{role:"assistant",content:"OK"},finish_reason:"stop"}]}),
  {headers:{"Content-Type":"application/json"}});
const LOCKED="All 2 accounts are locked modelLock_ar/first until 2026-12-27T10:01:30.000Z";
const MODELS=["ar/first","other/second"];
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function run(responses,models=MODELS,strategy="fallback",sameRun=false){
  if(!sameRun)delete globalThis.$9rComboMixed;
  const calls=[];warns.length=0;
  const response=await H({body,models,comboStrategy:strategy,comboStickyLimit:2,autoSwitch:false,
    comboName:"fixture-combo",sessionId:"fixture-session",log,handleSingleModel:async(payload,model)=>{
      assert.strictEqual(payload,body);calls.push(model);
      assert.ok(calls.length<=responses.length,"unexpected extra attempt");
      const r=responses[calls.length-1];return typeof r==="function"?r():r}});
  const text=await response.text();
  return {status:response.status,text,calls,retryAfter:response.headers.get("retry-after"),
    answered:warns.some(w=>w.includes("so the client retries")),
    rejected:warns.some(w=>w.includes("returning the first request-scoped failure"))};
}
const mixed=keep=>[fail(503,LOCKED),tooLarge()].map(r=>()=>r.clone());
(async()=>{
  // 1. the case that killed the turn: a locked model, then a model that refuses the request
  let r=await run(mixed());
  assert.equal(r.status,503);assert.deepEqual(r.calls,MODELS);
  assert.ok(r.text.includes(LOCKED)&&r.text.includes("| another model rejected the request (413)"),r.text);
  assert.ok(r.answered&&!r.rejected,warns.join("\n"));
  // 2. the other order
  r=await run([tooLarge(),fail(503,LOCKED)]);
  assert.equal(r.status,503);assert.ok(r.text.includes(LOCKED)&&r.text.includes("(413)"),r.text);
  // 3. every model rejects: the first 4xx, byte for byte, as before
  r=await run([tooLarge(),fail(400,"invalid request")]);
  assert.equal(r.status,413);assert.equal(r.text,TOO_LARGE);assert.deepEqual(r.calls,MODELS);
  assert.ok(r.rejected&&!r.answered,warns.join("\n"));
  r=await run([tooLarge()],["ar/only"]);
  assert.equal(r.status,413);assert.equal(r.text,TOO_LARGE);assert.deepEqual(r.calls,["ar/only"]);
  // 4. the other failure is final too (401/403 lock the key, a 400 keyword): the 4xx still wins
  for(const [status,message] of [[401,"invalid api key"],[403,"forbidden"],[400,"content-blocked (request id: fixture)"]]){
    r=await run([tooLarge(),fail(status,message)]);
    assert.equal(r.status,413,status);assert.equal(r.text,TOO_LARGE);assert.ok(r.rejected&&!r.answered,warns.join("\n"));
    r=await run([fail(status,message),tooLarge()]);
    assert.equal(r.status,413,status);assert.equal(r.text,TOO_LARGE);
  }
  // 5. a thrown error (network, lock check) is retryable: 500
  r=await run([tooLarge(),()=>{throw new Error("fetch failed: ECONNRESET")}]);
  assert.equal(r.status,500);assert.ok(r.text.includes("fetch failed: ECONNRESET")&&r.text.includes("(413)"),r.text);
  // 6. 429 and the 5xx of the other model are retried by clients too
  for(const status of [429,500,502,503,504]){
    r=await run([tooLarge(),fail(status,"upstream "+status)]);
    assert.equal(r.status,status,status);assert.ok(r.text.includes("upstream "+status)&&r.text.includes("(413)"),r.text);
  }
  // 7. retryAfter of the transient failure reaches the client
  r=await run([fail(503,LOCKED,{retryAfter:new Date(Date.now()+7e3).toISOString()}),tooLarge()]);
  assert.equal(r.status,503);assert.ok(Number(r.retryAfter)>=5&&Number(r.retryAfter)<=7,String(r.retryAfter));
  // 8. a model that serves ends the loop as before
  r=await run([fail(503,LOCKED),ok()]);
  assert.equal(r.status,200);assert.deepEqual(r.calls,MODELS);assert.ok(!r.text.includes("another model"));
  r=await run([tooLarge(),ok()]);
  assert.equal(r.status,200);assert.deepEqual(r.calls,MODELS);
  // 9. an anthropic-compatible member and another strategy take the same decision
  r=await run(mixed(),["claude/first","other/second"]);
  assert.equal(r.status,503);
  r=await run(mixed(),MODELS,"round-robin");
  assert.equal(r.status,503);assert.ok(r.text.includes(LOCKED));
  // 10. the switch: old choice for every "off" spelling, new one otherwise
  for(const value of ["0","false","no","off","OFF","No"]){
    process.env["9R_COMBO_RETRY_OVER_REJECT"]=value;
    r=await run(mixed());
    assert.equal(r.status,413,value);assert.equal(r.text,TOO_LARGE);assert.ok(r.rejected&&!r.answered);
  }
  for(const value of ["1","true","yes","on",""]){
    process.env["9R_COMBO_RETRY_OVER_REJECT"]=value;
    r=await run(mixed());
    assert.equal(r.status,503,JSON.stringify(value));
  }
  delete process.env["9R_COMBO_RETRY_OVER_REJECT"];
  // 11. the window: a run of such answers lasts 600 ms from its first one, then the 4xx goes back;
  //     a pause of a window starts a new run, and another combo has its own run
  process.env["9R_COMBO_RETRY_WINDOW_MS"]="600";
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503);
  await sleep(350);
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503);
  await sleep(300);
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,413,warns.join("\n"));assert.equal(r.text,TOO_LARGE);
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,413);
  await sleep(650);
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503);
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503);
  await sleep(350);
  r=await run(mixed(),["x/first","y/second"],"fallback",true);assert.equal(r.status,503);
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503);
  await sleep(300);
  r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,413);
  r=await run(mixed(),["x/first","y/second"],"fallback",true);assert.equal(r.status,503);
  // 0 = no limit
  process.env["9R_COMBO_RETRY_WINDOW_MS"]="0";
  for(let i=0;i<4;i++){r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503);await sleep(300)}
  // blank or invalid = the default (300 s): quick answers stay retryable
  for(const value of ["","abc","-5","99999999999999999999"]){
    process.env["9R_COMBO_RETRY_WINDOW_MS"]=value;
    r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503,JSON.stringify(value));
    r=await run(mixed(),MODELS,"fallback",true);assert.equal(r.status,503,JSON.stringify(value));
  }
  // the map only holds combos seen inside the window
  assert.ok(globalThis.$9rComboMixed instanceof Map&&globalThis.$9rComboMixed.size<=2,String(globalThis.$9rComboMixed.size));
  console.log("COMBO-RETRYABLE-OK");
})().catch(error=>{console.error(error);process.exitCode=1});
'''
    run_js(tmp_path, script)
