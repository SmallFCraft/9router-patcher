"""Exercise a long thinking/text stream using the patched pipe and watchdog."""
import json
from pathlib import Path

from test_catalog_05123 import catalog, run_js
from test_first_content import peek_source


def test_progressing_stream_passes_four_minutes(catalog, tmp_path):
    guard = json.loads((Path(__file__).parent / "fixtures" / "retry_05123.json").read_bytes())["guard"]
    for patch in catalog.values():
        if patch.find in guard and patch.replace not in guard:
            guard = guard.replace(patch.find, patch.replace)
    run_js(tmp_path, "const d={xM:360000},e={s(){}};\n" + guard + "\nconst peek=" + peek_source(catalog) + r''';
require('node:test').test('stream completes beyond the old cutoff', async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:0});
  delete process.env['9R_ATTEMPT_DEADLINE_MS'];
  delete process.env['9R_FIRST_CONTENT_TIMEOUT_MS'];
  delete process.env['9R_STREAM_PROGRESS_TIMEOUT_MS'];
  const errors=[],controller=f({onError:e=>errors.push(e.message),log:{line(){},errorLine(){}}});
  const frame=(type,data)=>new TextEncoder().encode('data: '+JSON.stringify({type,...data})+'\n\n');
  let source;
  const upstream=new ReadableStream({start(c){source=c}});
  const pending=peek(g(new Response(upstream),new TransformStream(),controller),{},{controller});
  const thinking=frame('content_block_delta',{delta:{type:'thinking_delta',thinking:'working'}});
  source.enqueue(thinking);
  const result=await pending;
  assert.equal(result.success,true);
  const reader=result.response.body.getReader();
  assert.deepEqual(await reader.read(),{value:thinking,done:false});
  for(let elapsed=20000;elapsed<=300000;elapsed+=20000){
    t.mock.timers.tick(20000);
    assert.deepEqual(errors,[],`stream still producing at ${elapsed}ms`);
    const text=frame('content_block_delta',{delta:{type:'text_delta',text:String(elapsed)}});
    source.enqueue(text);
    assert.deepEqual(await reader.read(),{value:text,done:false});
  }
  const stop=frame('message_stop',{});
  source.enqueue(stop);source.close();
  assert.deepEqual(await reader.read(),{value:stop,done:false});
  assert.equal((await reader.read()).done,true);
  t.mock.timers.tick(360000);
  assert.deepEqual(errors,[]);
  assert.equal(controller.signal.aborted,false);
});
''')
