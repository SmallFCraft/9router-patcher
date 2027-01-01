"""The reply-side record guard (r9 of empty-stream-fallback; r7 and r8 were the earlier revisions).

2027-01-01, 15:18:13: a Codex thread (01a2cdd0, JadePassage) on the direct route 9router -> Xingchi,
after the fold's `120 turns -> 37 | 110 rounds folded`, answered its next tool call as TEXT in the
fold record's form — `[tool call exec id=call_4efce50a…]`, arguments, `[tool result id=…]` with an
invented output — so the agent waited for a call that never came. The same imitation had reached two
threads through UnoRelay at 12:45. A model that has a hundred of these records in its context writes
the next one, and nothing in 9router read the reply before it left the 16 KB commit window.

Now, when the request carried such records and offered tools, the stream reader reads the text of
the reply line by line: a line that opens like a record of either fold (the bracket form, or
UnoRelay's `Saved transcript of an earlier tool round` / `Call x (id y):`) fails the attempt before
commit as 502 `9R_RECORD_REPLY`, which precontent-retry-once answers with one same-account retry and
the combo with the next model; reasoning is held back until the first message or tool frame for at
most 9R_RECORD_GUARD_HOLD_MS, so the record is still inside the window; once the stream is committed
the record is not delivered — the stream fails with the same reason.

r8 (2027-01-01 17:20, after r7 had been installed at 16:56 and two more records got through, thread
01a2d075): only the text of MESSAGES is read — Responses `output_text` deltas and message snapshots,
chat `content`, Claude text blocks, Gemini text parts — never a reasoning item's own text or a
summary snapshot; every message starts a fresh line buffer; a record inside a code fence is refused
like any other; and reasoning text is held like thinking, so it cannot commit the stream. An inline
mention (`[tool call exec id=call_x]` after other text or inside backticks) is still an answer.

r9 (2027-01-01 19:20, after a seventh record got through at 18:08:13 on api12zx with r8 live, thread
01a2d075): only the arm changes — the reader stays r8. r7 and r8 armed the guard only when the body had a
non-empty top-level `tools`/`functions` array; Codex Desktop 0.180 (multi-agent v2, paginated history)
declares its tools INSIDE the history as `additional_tools` items and sends no top-level `tools`, so the
arm answered 0 for every such thread, on every provider, and the guard had never been armed outside the
harness — whose requests carried a top-level array. Tools declared in the history count now, and so does
a conversation that already used tools. An installed r7 or r8 keeps the old arm after
`controller:G,records:` and is rewritten in place, once.
9R_RECORD_GUARD=off restores r6. Synthetic streams only; nothing here reads the installed build."""
import engine
from test_catalog_05123 import catalog, run_js
from test_first_content import peek_source

SOFT = dict(commit_bytes=None)        # the real 16 KB window, not the legacy pin of run_js
CALL_HEAD = "formatError:R,log:M,tag:L,started:y,provider:b,model:c,responses:s===d.h.OPENAI_RESPONSES,connectionId:z"

HEAD = r'''
const enc=new TextEncoder(),frame=x=>'data: '+JSON.stringify(x)+'\n\n',sleep=ms=>new Promise(r=>setTimeout(r,ms));
const created=frame({type:'response.created',response:{id:'resp_1'}});
const rsItem=frame({type:'response.output_item.added',output_index:0,item:{type:'reasoning',id:'rs_1',summary:[]}})+frame({type:'response.output_item.done',output_index:0,item:{type:'reasoning',id:'rs_1',summary:[]}});
const rs=t=>frame({type:'response.reasoning_summary_text.delta',item_id:'rs_1',output_index:0,summary_index:0,delta:t});
const msgAdded=()=>frame({type:'response.output_item.added',output_index:1,item:{type:'message',id:'msg_1',role:'assistant',content:[]}});
const tx=t=>frame({type:'response.output_text.delta',item_id:'msg_1',output_index:1,content_index:0,delta:t});
const msgDone=t=>frame({type:'response.output_item.done',output_index:1,item:{type:'message',id:'msg_1',role:'assistant',content:[{type:'output_text',text:t}]}});
const completed=frame({type:'response.completed',response:{id:'resp_1',status:'completed',output:[]}});
const RECORD='[tool call exec id=call_4efce50ad6264f53a8a502c21437cb993]\ntext(await tools.exec_command({cmd:"Get-Content work/build.log"}));\n[tool result id=call_4efce50ad6264f53a8a502c21437cb993]\nScript completed. Wall time: 0.9 seconds\nOutput: build ok\n';
const reader=chunks=>{const r={cancelled:false};r.getReader=()=>({read:async()=>chunks.length?{done:false,value:chunks.shift()}:{done:true},cancel:async()=>{r.cancelled=true}});return r};
const opt=(extra={})=>{const abort=new AbortController(),errors=[],logs=[];return{abort,errors,logs,o:{controller:{signal:abort.signal,abort:()=>abort.abort(),handleError:e=>errors.push(e)},
  formatError:m=>enc.encode(frame({type:'error',error:{code:'9R_RECORD_REPLY',message:m}})),log:{line:(...a)=>logs.push(a.join(' '))},tag:'T',started:Date.now(),provider:'xing',model:'gpt-6.1-sol',records:3,responses:true,...extra}}};
const run=(chunks,o)=>peek(reader(chunks),{},o.o);
const bytes=(...parts)=>parts.map(p=>enc.encode(p));
'''


def test_a_record_written_as_text_is_refused_before_commit(catalog, tmp_path):
    """The reported shape: reasoning, then the next call as a record. With the real window and
    with commit-on-first-content alike, nothing reaches the client and the attempt fails the
    ordinary way, so the same account is tried once more and then the next model."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  for(const first of [[created,rsItem,rs('Checking the build log'),msgAdded()],[msgAdded()],[created]]){
    const w=opt(),r=await run(bytes(...first,tx(RECORD),completed),w);
    assert.equal(r.success,false);assert.equal(r.status,502);assert.equal(r.code,'9R_RECORD_REPLY');
    assert.equal(r.error,'upstream stream failed: source wrote a saved tool-round record as text');
    assert.equal((await r.response.json()).error.code,'9R_RECORD_REPLY');
    assert.match(w.logs.join('\n'),/RECORD-GUARD refused a reply that writes a saved tool-round record as text · xing\/gpt-6.1-sol · before commit · \d+ chars read/);
    assert.deepEqual(w.errors,[],'a refusal before commit is an ordinary failed attempt, not a client error');
    assert.equal(w.abort.signal.aborted,false,'the account is not blamed: no lock, no abort');
  }
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_a_record_cut_into_tiny_deltas_and_odd_chunks_is_still_refused(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const wire=created+rsItem+rs('look')+msgAdded()+[...RECORD].map(tx).join('')+completed,all=enc.encode(wire),chunks=[];
  for(let i=0;i<all.length;i+=37)chunks.push(all.slice(i,i+37));            // frames cut anywhere
  const r=await run(chunks,opt());
  assert.equal(r.success,false);assert.equal(r.code,'9R_RECORD_REPLY');
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_thinking_is_held_until_the_first_text_or_tool_frame(catalog, tmp_path):
    """Commit-on-first-content is pinned by run_js. Reasoning alone used to commit the stream
    at once; now it waits, and every buffered byte leaves in order once the answer comes."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  for(const next of [[msgAdded(),tx('Here is the answer.\n'),completed],[frame({type:'response.output_item.added',output_index:1,item:{type:'function_call',id:'fc_1',call_id:'call_a1',name:'exec',arguments:''}}),frame({type:'response.function_call_arguments.delta',item_id:'fc_1',output_index:1,delta:'{"cmd":"dir"}'}),completed]]){
    const first=created+rsItem+rs('Let me look'),w=opt();let source;
    const stream=new ReadableStream({start(c){source=c;c.enqueue(enc.encode(first))}});
    const pending=peek(stream,{},w.o);let settled=false;pending.then(()=>settled=true,()=>settled=true);
    await sleep(150);
    assert.equal(settled,false,'reasoning is held back, nothing is committed yet');
    const rest=next.join('');source.enqueue(enc.encode(rest));source.close();
    const r=await pending;
    assert.equal(r.success,true);assert.equal(await r.response.text(),first+rest,'every byte, in order');
    assert.match(w.logs.join('\n'),/FIRST_THINKING \d+ms/,'detection is still logged at arrival');
  }
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_the_hold_keeps_the_progress_budget_and_the_first_content_gate(catalog, tmp_path):
    """Held frames are content for the two timers: a reasoning phase longer than the first-content
    gate is not a timeout, and a stream that goes quiet while held still fails like any stall."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
process.env['9R_FIRST_CONTENT_TIMEOUT_MS']='150';
(async()=>{
  let tick;
  const stream=new ReadableStream({start(c){let n=0;tick=setInterval(()=>{n++;
    if(n<=5)c.enqueue(enc.encode(rs('thought '+(n)+'\n')));                       // 300 ms of reasoning under a 150 ms gate
    else if(n===6)c.enqueue(enc.encode(msgAdded()+tx('done')));
    else{clearInterval(tick);c.enqueue(enc.encode(completed));c.close()}},60)},cancel(){clearInterval(tick)}});
  const ok=await peek(stream,{},opt().o),out=await ok.response.text();
  assert.equal(ok.success,true);assert.equal(out.split('thought ').length-1,5);assert.match(out,/done/);
  process.env['9R_STREAM_PROGRESS_TIMEOUT_MS']='150';
  const w=opt(),quiet=new ReadableStream({start(c){c.enqueue(enc.encode(created+rsItem+rs('then silence')))},cancel(){return new Promise(()=>{})}});
  const r=await peek(quiet,{},w.o);
  assert.equal(r.success,false);assert.equal(r.status,504);assert.equal(r.code,'9R_FIRST_CONTENT_TIMEOUT');
  assert.match(r.error,/stream stalled at \d+B before 16384B of content/);
  assert.equal(w.errors.length,1);assert.equal(w.errors[0].code,'9R_FIRST_CONTENT_TIMEOUT');
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_without_the_hold_the_record_fails_the_committed_stream(catalog, tmp_path):
    """9R_RECORD_GUARD_HOLD_MS=0 keeps r6's commit on the first reasoning frame. The record
    that follows is then refused in flight: the client gets an error frame, never the record."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
process.env['9R_RECORD_GUARD_HOLD_MS']='0';
(async()=>{
  const first=created+rsItem+rs('thinking'),w=opt(),r=await run(bytes(first,tx(RECORD),completed),w);
  assert.equal(r.success,true,'the stream was committed on the reasoning frame');
  const out=await r.response.text();
  assert.ok(out.startsWith(first));assert.ok(!out.includes('[tool call'),'the record never reaches the client');
  assert.match(out,/the reply was refused, retry/,'an error frame ends the stream');
  assert.equal(w.errors.length,1);assert.equal(w.errors[0].code,'9R_RECORD_REPLY');assert.equal(w.errors[0].stack,'');
  assert.match(w.logs.join('\n'),/RECORD-GUARD refused .* · after commit · /);
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_a_record_after_sixteen_kilobytes_of_answer_fails_the_stream(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const answer=msgAdded()+tx('All tests pass. '.repeat(1400)),w=opt(),r=await run(bytes(created,answer,tx(RECORD),completed),w);
  assert.equal(r.success,true,'16 KB of real text commit the stream');
  const out=await r.response.text();
  assert.ok(out.startsWith(created+answer));assert.ok(!out.includes('[tool call'));assert.match(out,/the reply was refused, retry/);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_inline_mentions_and_unarmed_replies_pass_unchanged(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const inline='Each saved round looks like `[tool call exec id=call_x]` in the transcript.\n',later='The transcript keeps [tool call exec id=call_x] after other text on its line.\n';
  const cases=[
    ['inline',tx(inline),{}],['after text',tx(later),{}],
    ['unarmed',tx(RECORD),{records:undefined}],['zero',tx(RECORD),{records:0}],['off',tx(RECORD),{off:'9R_RECORD_GUARD'}]];
  for(const [name,part,extra] of cases){
    if(extra.off)process.env[extra.off]='off';else delete process.env['9R_RECORD_GUARD'];
    const {off,...o}=extra,w=opt(o),wire=created+rsItem+rs('look')+msgAdded()+part+completed,r=await run(bytes(wire),w);
    assert.equal(r.success,true,name);assert.equal(await r.response.text(),wire,name+': byte for byte');
    assert.doesNotMatch(w.logs.join('\n'),/RECORD-GUARD/,name);
  }
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_a_record_inside_a_code_fence_is_refused_too(catalog, tmp_path):
    """r7 exempted fenced lines and kept one fence state for the whole stream. A reply that is a
    record in a fence is still no tool call; and a fence in the reasoning switched the guard off for
    everything that followed (2027-01-01 16:57). Fences are read like any other line now."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const fenced='Here is the next step:\n```\n[tool call exec id=call_x]\n{}\n[tool result id=call_x]\nout\n```\nthen the fix.\n';
  const r=await run(bytes(created,msgAdded(),tx(fenced),completed),opt());
  assert.equal(r.success,false);assert.equal(r.code,'9R_RECORD_REPLY');
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_reasoning_that_carries_its_own_text_does_not_blind_the_guard(catalog, tmp_path):
    """The live shape of 2027-01-01 16:56 (Xingchi, effort ultra): the reasoning item's summary
    parts arrive with `..._text.done` frames that carry `text`, and the item carries 20 KB of its
    own text with an unterminated code fence; the record follows in slow small deltas. r7 read all
    of that as reply text: the fence switched it off for the rest of the stream and the text
    committed the stream, so both records of that answer reached the client whole. r8 reads message
    text only and holds reasoning like thinking: nothing is committed and the record is refused at
    its first line. The same reasoning followed by a real answer passes byte for byte."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const part=(n,t)=>frame({type:'response.reasoning_summary_part.added',item_id:'rs_1',output_index:0,summary_index:n,part:{type:'summary_text',text:''}})
    +frame({type:'response.reasoning_summary_text.delta',item_id:'rs_1',output_index:0,summary_index:n,delta:t})
    +frame({type:'response.reasoning_summary_text.done',item_id:'rs_1',output_index:0,summary_index:n,text:t})
    +frame({type:'response.reasoning_summary_part.done',item_id:'rs_1',output_index:0,summary_index:n,part:{type:'summary_text',text:t}});
  const titles=['**Locating cached packages**','**Adding directory state**','**Implementing scroll restoration**'];
  const own='Planning the change in detail.\n```js\nconst first = 1;\n'+'Look at the provider page and the settings page, then decide. '.repeat(400);
  assert.ok(own.length>16384,'the reasoning text alone fills the commit window');
  const reasoning=created+frame({type:'response.output_item.added',output_index:0,item:{type:'reasoning',id:'rs_1',summary:[]}})
    +titles.map((t,i)=>part(i,t)).join('')
    +frame({type:'response.output_item.done',output_index:0,item:{type:'reasoning',id:'rs_1',encrypted_content:'enc',
      summary:titles.map(t=>({type:'summary_text',text:t})),content:[{type:'reasoning_text',text:own}]}});
  const w=opt(),r=await run(bytes(reasoning,msgAdded(),...[...RECORD].map(tx),completed),w);
  assert.equal(r.success,false);assert.equal(r.code,'9R_RECORD_REPLY');
  assert.ok(!(await r.response.text()).includes('[tool call'),'the record never reaches the client');
  assert.match(w.logs.join('\n'),/RECORD-GUARD refused .* · before commit · \d+ chars read/,'the 20 KB of reasoning text did not commit the stream');
  const ok=opt(),wire=reasoning+msgAdded()+tx('All done.\n')+completed,good=await run(bytes(wire),ok);
  assert.equal(good.success,true);assert.equal(await good.response.text(),wire,'held, then every byte in order');
  assert.doesNotMatch(ok.logs.join('\n'),/RECORD-GUARD/);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_reasoning_that_quotes_the_record_form_is_not_a_record(catalog, tmp_path):
    """A model may draft the call in its reasoning in the record's form. Reasoning is not the
    reply: it is neither read nor able to commit the stream."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const quote='[tool call exec id=call_draft]\n{"cmd":"ls"}\n[tool result id=call_draft]\nfile\n';
  const reasoning=created+frame({type:'response.output_item.added',output_index:0,item:{type:'reasoning',id:'rs_1',summary:[]}})
    +frame({type:'response.reasoning_summary_text.delta',item_id:'rs_1',output_index:0,summary_index:0,delta:quote})
    +frame({type:'response.reasoning_summary_text.done',item_id:'rs_1',output_index:0,summary_index:0,text:quote})
    +frame({type:'response.output_item.done',output_index:0,item:{type:'reasoning',id:'rs_1',encrypted_content:'enc',summary:[{type:'summary_text',text:quote}],content:[{type:'reasoning_text',text:quote}]}});
  const w=opt(),wire=reasoning+msgAdded()+tx('Running it for real now.\n')+completed,r=await run(bytes(wire),w);
  assert.equal(r.success,true);assert.equal(await r.response.text(),wire);assert.doesNotMatch(w.logs.join('\n'),/RECORD-GUARD/);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_each_message_starts_on_a_fresh_line(catalog, tmp_path):
    """A first message that does not end with a newline, then its snapshots, then a second message:
    the second one's first line is still a first line (r7 glued it to the previous text)."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const one='First part, no newline at the end';
  const first=msgAdded()+tx(one)+frame({type:'response.output_text.done',item_id:'msg_1',output_index:1,content_index:0,text:one})
    +frame({type:'response.output_item.done',output_index:1,item:{type:'message',id:'msg_1',role:'assistant',content:[{type:'output_text',text:one}]}});
  const tx2=t=>frame({type:'response.output_text.delta',item_id:'msg_2',output_index:2,content_index:0,delta:t});
  const second=frame({type:'response.output_item.added',output_index:2,item:{type:'message',id:'msg_2',role:'assistant',content:[]}});
  const w=opt(),bad=await run(bytes(created,first,second,tx2('[tool call exec id=call_c0de]\n{}\n'),completed),w);
  assert.equal(bad.success,false);assert.equal(bad.code,'9R_RECORD_REPLY');
  assert.match(w.logs.join('\n'),/before commit · \d{1,2} chars read/,'refused on the first few characters of the second message');
  const ok=opt(),wire=created+first+second+tx2('All good here.\n')+completed,good=await run(bytes(wire),ok);
  assert.equal(good.success,true);assert.equal(await good.response.text(),wire);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_claude_and_gemini_shaped_text_is_read_the_same_way(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const claude=t=>'data: '+JSON.stringify({type:'content_block_delta',index:0,delta:{type:'text_delta',text:t}})+'\n\n';
  const gemini=parts=>'data: '+JSON.stringify({candidates:[{content:{parts}}]})+'\n\n';
  for(const chunks of [[claude('[tool call exec id=call_x]\n')],[claude('sure\n'),claude('[tool result id=call_x]\nout')],
                      [gemini([{text:'[tool call exec id=call_x]'}])],[gemini([{text:'answer\n'}]),gemini([{text:'[tool result id=call_x]'}])]]){
    const w=opt({responses:false}),r=await run(bytes(...chunks,completed),w);
    assert.equal(r.success,false,chunks.join(''));assert.equal(r.code,'9R_RECORD_REPLY');
  }
  const mid=opt({responses:false}),glued=gemini([{text:'answer '}])+gemini([{text:'[tool result id=call_x]'}])+completed,plain=await run(bytes(glued),mid);
  assert.equal(plain.success,true,'a mention after other text of the same line is not a record');assert.equal(await plain.response.text(),glued);
  const w=opt({responses:false}),wire=gemini([{thought:true,text:'[tool call exec id=call_x]\n'},{text:'The answer.\n'}])+completed,ok=await run(bytes(wire),w);
  assert.equal(ok.success,true,'a thought part is reasoning, not the reply');assert.equal(await ok.response.text(),wire);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_the_other_record_form_the_thought_prefix_and_a_late_line_are_refused(catalog, tmp_path):
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const forms=[
    'Saved transcript of an earlier tool round of this session, kept as text to stay within the session\'s turn limit.\nCall exec (id call_9ec62e51):\ntools.exec_command({cmd:"ls"})\nOutput of exec (id call_9ec62e51):\nfile\n',
    '[thought]\nCheck the shadow camera\n[tool call exec id=call_b0c58e71]\n{}\n[tool result id=call_b0c58e71]\nok',
    'Reasoning before the round:\nplan\nCall shell (id c2):\n{"cmd":"ls"}\n',
    'I will run the tests now.\n[tool call exec id=call_x]\n{}'];
  for(const text of forms){
    const w=opt(),r=await run(bytes(created,msgAdded(),tx(text),completed),w);
    assert.equal(r.success,false,JSON.stringify(text).slice(0,60));assert.equal(r.code,'9R_RECORD_REPLY');
  }
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_a_message_sent_whole_without_deltas_is_read_too(catalog, tmp_path):
    """Sources that send the text only in output_item.done are read; a snapshot of a message
    whose deltas were already read is not read a second time."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const r=await run(bytes(created,msgAdded(),msgDone(RECORD),completed),opt());
  assert.equal(r.success,false);assert.equal(r.code,'9R_RECORD_REPLY');
  const w=opt(),wire=created+msgAdded()+tx('All good.')+msgDone('All good.')+completed,ok=await run(bytes(wire),w);
  assert.equal(ok.success,true);assert.equal(await ok.response.text(),wire);
})().catch(e=>{console.error(e);process.exitCode=1});
''', **SOFT)


def test_thinking_only_finishes_and_chat_shaped_streams(catalog, tmp_path):
    """A real finish after reasoning only still commits (the 2026-12-24 rule). The arm does not
    depend on the upstream's format: a chat-shaped client stream is read the same way."""
    run_js(tmp_path, "const peek=" + peek_source(catalog) + ";\n" + HEAD + r'''
(async()=>{
  const w=opt(),wire=created+rsItem+rs('summary')+completed,ok=await run(bytes(wire),w);
  assert.equal(ok.success,true);assert.equal(await ok.response.text(),wire);
  const chat='data: '+JSON.stringify({choices:[{delta:{content:'Running it now.\n[tool call exec id=call_x]\n'}}]})+'\n\n',bad=opt({responses:false});
  const r=await peek(reader([enc.encode(chat)]),{},bad.o);
  assert.equal(r.success,false);assert.equal(r.code,'9R_RECORD_REPLY');
})().catch(e=>{console.error(e);process.exitCode=1});
''')


def test_the_call_arms_the_reader_from_the_final_body(catalog, tmp_path):
    """The arm counts assistant messages that open like a record, in either body shape, and
    only when the request offered tools."""
    payload = catalog["empty-stream-fallback"].replace
    start = payload.index("{controller:G,records:") + len("{controller:G,records:")
    arm = payload[start:payload.index(",formatError:R,log:M,tag:L,started:y", start)]
    assert arm.startswith("($9b=>{") and arm.endswith("})(x||w)")
    run_js(tmp_path, "const w=null,arm=x=>" + arm + r''';
const rec={type:'message',role:'assistant',content:[{type:'output_text',text:'[tool call exec id=call_a]\n{}\n[tool result id=call_a]\n1'}]};
const tool={type:'function',name:'exec',parameters:{type:'object'}},user={type:'message',role:'user',content:[{type:'input_text',text:'hi'}]};
const responses={input:[user,rec,{type:'message',role:'assistant',content:[{type:'output_text',text:'done'}]}],tools:[tool]};
assert.equal(arm(responses),1);
assert.equal(arm({...responses,tools:[]}),0,'no tools offered: nothing to imitate into');
assert.equal(arm({...responses,input:[user]}),0);
const chat={messages:[{role:'user',content:'hi'},{role:'assistant',content:'[thought]\nplan\n[tool call exec id=c]:\n{}\n[tool result id=c]:\nok'}],tools:[{type:'function',function:{name:'x'}}]};
assert.equal(arm(chat),1);
assert.equal(arm({...chat,messages:[{role:'user',content:'[tool call exec id=c]'}]}),0,'a user message is not a record');
assert.equal(arm(JSON.stringify(responses)),1,'a body that is already text');
assert.equal(arm(JSON.stringify(chat)),1);
assert.equal(arm('{"input":[],"tools":[]}'),0);assert.equal(arm('not json'),0);assert.equal(arm(null),0);assert.equal(arm(42),0);
const other={input:[{...rec,content:[{type:'output_text',text:'Saved transcript of an earlier tool round of this session.\nCall exec (id call_1):\nx\nOutput of exec (id call_1):\ny'}]}],tools:[tool]};
assert.equal(arm(other),1,'the other fold\'s record form counts too');
const quoted={input:[{...rec,content:[{type:'output_text',text:'The format is `[tool call exec id=call_a]` inline.'}]}],tools:[tool]};
assert.equal(arm(quoted),0);
''')
    assert "{controller:G,records:" + arm + ",formatError:R,log:M" in payload


def test_tools_declared_in_the_history_arm_the_guard_too(catalog, tmp_path):
    """Codex Desktop 0.180 (multi-agent v2, paginated history) sends no top-level `tools`: its tools
    are `additional_tools` items in the input, with namespaced definitions. On 2027-01-01 at 18:08:13
    the arm answered 0 for such a thread (01a2d075, api12zx) and a seventh record reached the client
    although r8 was live — the guard had never been armed outside the harness. Tools offered in the
    history count: declared there, or already used there."""
    payload = catalog["empty-stream-fallback"].replace
    start = payload.index("{controller:G,records:") + len("{controller:G,records:")
    arm = payload[start:payload.index(",formatError:R,log:M,tag:L,started:y", start)]
    run_js(tmp_path, "const w=null,arm=x=>" + arm + r''';
const rec={type:'message',role:'assistant',content:[{type:'output_text',text:'[tool call exec id=call_a]\n{}\n[tool result id=call_a]\n1'}]};
const user={type:'message',role:'user',content:[{type:'input_text',text:'hi'}]};
const declared={type:'additional_tools',id:'at_1',role:'developer',tools:[{type:'namespace',name:'functions',description:'',tools:[{type:'custom',name:'exec',description:'Run JavaScript',format:{type:'text'}}]}]};
const codex={input:[user,declared,rec],tool_choice:'auto',parallel_tool_calls:false};
assert.equal(arm(codex),1,'tools declared in the history arm the guard');
assert.equal(arm(JSON.stringify(codex)),1,'a body that is already text');
assert.equal(arm({...codex,input:[user,{type:'additional_tools',role:'developer',tools:[]},rec]}),0,'an empty declaration offers nothing');
assert.equal(arm({input:[user,{type:'custom_tool_call',call_id:'call_1',name:'exec',input:'x'},{type:'custom_tool_call_output',call_id:'call_1',output:'y'},rec]}),1,'a conversation that already used tools');
assert.equal(arm({input:[user,{type:'function_call',call_id:'call_1',name:'f',arguments:'{}'},rec]}),1);
assert.equal(arm({messages:[{role:'user',content:'hi'},{role:'assistant',content:'[tool call exec id=c]:\n{}',tool_calls:[{id:'c',type:'function',function:{name:'f',arguments:'{}'}}]}]}),1,'chat: tool_calls in the history');
assert.equal(arm({messages:[{role:'user',content:'hi'},{role:'tool',tool_call_id:'c',content:'ok'},{role:'assistant',content:'[tool call exec id=c]:\n{}'}]}),1,'chat: a tool result in the history');
assert.equal(arm({input:[user,rec]}),0,'no tools in any form: nothing to imitate into');
assert.equal(arm({input:[user,{type:'message',role:'user',content:[{type:'input_text',text:'[tool call exec id=c]'}]},rec],tools:[]}),0,'a user message is not a record');
''')


def test_r9_is_the_catalogue_payload_and_the_installed_revisions_migrate_to_it(catalog):
    """A catalogue edit without the matching migration would strand the bytes already installed:
    the build before 16:56 carries r6 of the body without the arm, the build installed at 16:56
    carries r7 with the first arm, the build installed at 17:43 carries r8 with it. All three end at
    r9: the r8 body and the arm that also counts tools declared in the history."""
    payload = catalog["empty-stream-fallback"].replace
    assert payload.count(engine._EMPTY_FALLBACK_R8) == 1
    assert engine._EMPTY_FALLBACK_R7 not in payload and engine._EMPTY_FALLBACK_R6 not in payload
    new_tail = payload[payload.index(CALL_HEAD):]
    with_arm = "{controller:G,records:" + engine._RG_ARM9 + ","
    old_arm = "{controller:G,records:" + engine._RG_ARM + ","
    assert old_arm not in payload and with_arm in payload
    installed = {
        "r6": payload.replace(engine._EMPTY_FALLBACK_R8, engine._EMPTY_FALLBACK_R6).replace(with_arm, "{controller:G,"),
        "r7": payload.replace(engine._EMPTY_FALLBACK_R8, engine._EMPTY_FALLBACK_R7).replace(with_arm, old_arm),
        "r8": payload.replace(with_arm, old_arm),
    }
    assert engine._EMPTY_FALLBACK_R7 not in installed["r6"] and engine._RG_ARM not in installed["r6"]
    assert installed["r7"].count(engine._EMPTY_FALLBACK_R7) == 1 and installed["r7"].count(engine._RG_ARM) == 1
    assert installed["r8"].count(engine._EMPTY_FALLBACK_R8) == 1 and installed["r8"].count(engine._RG_ARM) == 1
    assert engine._RG_ARM9 not in installed["r7"] and engine._RG_ARM9 not in installed["r8"]
    patches = list(catalog.values())
    for name, rewrites in (("r6", 2), ("r7", 2), ("r8", 1)):
        texts = {"8895.js": "HEAD" + installed[name] + "TAIL"}
        assert engine._migrate_texts(texts, patches) == rewrites, name
        assert texts["8895.js"] == "HEAD" + payload + "TAIL", name
        assert engine._migrate_texts(texts, patches) == 0, "idempotent"
    no_arm = "{controller:G," + CALL_HEAD + ",onStall:($m,$t)=>{try{"
    for old, new in ((engine._EMPTY_FALLBACK_R6, engine._EMPTY_FALLBACK_R8), (engine._EMPTY_FALLBACK_R7, engine._EMPTY_FALLBACK_R8),
                     (no_arm, "{controller:G,records:" + engine._RG_ARM9 + "," + CALL_HEAD + ",onStall:($m,$t)=>{try{"),
                     (old_arm + "formatError:R,", with_arm + "formatError:R,")):
        assert ("empty-stream-fallback", old, new) in engine._MIGRATIONS
        assert old != new and old not in new and new in payload
    order = [i for i, e in enumerate(engine._MIGRATIONS) if e[0] == "empty-stream-fallback"]
    whole = [i for i in order if engine._MIGRATIONS[i][2] is engine._EMPTY_FALLBACK_R8]
    assert len(whole) == 7 and whole == sorted(whole) and max(whole) < order[-1], "whole-body entries first"
    for _, _, new in engine._MIGRATIONS:
        if new.endswith(new_tail):
            assert new == new_tail, "every call entry ends at the current tail"
