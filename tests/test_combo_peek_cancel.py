"""The combo route's peek wrapper and a client that drops its connection (2027-01-01 23:14–23:23).

After its "empty peek" the combo handler wraps the executor's stream in a ``ReadableStream`` whose ``cancel`` is
``cancel(a){try{b.cancel(a)}catch{}}`` (pristine 9router 0.6.5, ``server/chunks/635.js``). Codex closes its
connection right after ``response.completed`` while the router still waits for the upstream to close; the router's
own abort listener errors the executor's stream with ``ResponseAborted``, then Next's ``pipeTo`` cancels the wrapper
while the wrapper is still readable, so ``reader.cancel()`` runs on an already errored stream and returns a rejected
promise that the ``try/catch`` cannot see: ``⨯ unhandledRejection: ResponseAborted`` after almost every Codex tool
round through a combo. A request for a provider's own model has no wrapper and logs nothing. Measured on a copy of
the installed build with the real Codex CLI (``inv3\\repro_codex_round.py``): 3 of 3 rounds log it through a
one-model combo, 0 of 3 once the wrapper's promise has its catch. The response itself is complete — usage is
recorded at every ``DONE`` and the tool ran — the leak is only a promise nobody awaited.

``combo-peek-cancel-catch`` gives that promise its catch; a cancel on a live stream still reaches the reader.
"""
import json
import os
from pathlib import Path

import engine
from test_catalog_05123 import catalog, run_js  # noqa: F401

ID = "combo-peek-cancel-catch"
# Pristine 0.6.5 chunks/635.js: the wrapper the combo returns once the peek has seen content.
FACTORY_HEAD = "function(a,b,c=null){let d=c;return new ReadableStream({start(b){for(let c of a)b.enqueue(c)}"
STOCK_CANCEL = "cancel(a){try{b.cancel(a)}catch{}}"
FACTORY_TAIL = "})}"
STOCK_FACTORY = (
    FACTORY_HEAD
    + ",async pull(a){let c;d?(c=await d,d=null):c=await b.read();let{done:e,value:f}=c;e?a.close():a.enqueue(f)},"
    + STOCK_CANCEL + FACTORY_TAIL
)
FIXED_CANCEL = "cancel(a){try{b.cancel(a)?.catch?.(()=>{})}catch{}}"

PROBE = r"""
const reason = Object.assign(new Error('The user aborted a request.'), {name: 'ResponseAborted'});
const tick = () => new Promise((resolve) => setTimeout(resolve, 150));

// The live sequence: the client signal's listener errors the executor's stream, then pipeTo cancels the wrapper
// in the same tick, before the error has reached the wrapper through its pending pull.
async function unhandledAfterDrop(factory) {
  const make = eval('(' + factory + ')');
  const events = [];
  const onUnhandled = (e) => events.push(e && e.name);
  process.on('unhandledRejection', onUnhandled);
  try {
    let upstream;
    const source = new ReadableStream({
      start(c) { upstream = c; c.enqueue(new Uint8Array([1])); },
      pull() { return new Promise(() => {}); },   // the router is still waiting for the upstream
    });
    const wrapped = make([], source.getReader(), null);
    const out = wrapped.getReader();
    const first = await out.read();
    assert.equal(first.value[0], 1, 'the first chunk passes through the wrapper');
    out.releaseLock();
    upstream.error(reason);
    await wrapped.cancel(reason).catch(() => {});
    await tick();
    return events;
  } finally {
    process.off('unhandledRejection', onUnhandled);
  }
}

// The ordinary case: the stream is alive, so the cancel must reach the reader with the same reason.
async function cancelReachesReader(factory) {
  const make = eval('(' + factory + ')');
  const calls = [];
  const events = [];
  const onUnhandled = (e) => events.push(e && e.name);
  process.on('unhandledRejection', onUnhandled);
  try {
    const source = new ReadableStream({
      start(c) { c.enqueue(new Uint8Array([1])); },
      pull() { return new Promise(() => {}); },
      cancel(why) { calls.push(why); },
    });
    const wrapped = make([], source.getReader(), null);
    const out = wrapped.getReader();
    assert.equal((await out.read()).value[0], 1);
    out.releaseLock();
    await wrapped.cancel(reason);
    await tick();
    return {calls: calls.map((c) => (c === reason ? 'same reason' : String(c))), events};
  } finally {
    process.off('unhandledRejection', onUnhandled);
  }
}

(async () => {
  const stock = await unhandledAfterDrop(STOCK);
  const fixed = await unhandledAfterDrop(FIXED);
  assert.deepEqual(stock, ['ResponseAborted'], 'the stock wrapper leaves the abort reason unhandled');
  assert.deepEqual(fixed, [], 'the patched wrapper handles it');
  assert.deepEqual(await cancelReachesReader(STOCK), {calls: ['same reason'], events: []});
  assert.deepEqual(await cancelReachesReader(FIXED), {calls: ['same reason'], events: []});
  // With the pending read handed over (the peek had a read in flight) the same leak, same fix.
  const pending = Promise.resolve({done: false, value: new Uint8Array([7])});
  for (const [factory, expected] of [[STOCK, ['ResponseAborted']], [FIXED, []]]) {
    const make = eval('(' + factory + ')');
    const events = [];
    const onUnhandled = (e) => events.push(e && e.name);
    process.on('unhandledRejection', onUnhandled);
    let upstream;
    const source = new ReadableStream({start(c) { upstream = c; }, pull() { return new Promise(() => {}); }});
    const wrapped = make([], source.getReader(), pending);
    const out = wrapped.getReader();
    assert.equal((await out.read()).value[0], 7);
    out.releaseLock();
    upstream.error(reason);
    await wrapped.cancel(reason).catch(() => {});
    await tick();
    process.off('unhandledRejection', onUnhandled);
    assert.deepEqual(events, expected);
  }
  console.log('probe ok');
})();
"""


def test_catalogue_carries_the_patch(catalog):
    patch = catalog[ID]
    assert (patch.order, patch.group) == (185, ID)
    assert patch.find == STOCK_CANCEL
    assert patch.replace == FIXED_CANCEL
    assert STOCK_FACTORY.count(patch.find) == 1
    fixed = STOCK_FACTORY.replace(patch.find, patch.replace)
    assert fixed != STOCK_FACTORY and fixed.count(FIXED_CANCEL) == 1 and STOCK_CANCEL not in fixed
    for other in catalog.values():
        if other.id != ID:
            assert STOCK_CANCEL not in other.find and STOCK_CANCEL not in other.replace, other.id
    assert "unhandledRejection" in patch.why and "635.js" in patch.why and "Codex CLI" in patch.why


def test_probe_stock_leaks_and_the_patch_holds(tmp_path):
    script = ("const STOCK = " + json.dumps(STOCK_FACTORY) + ";\nconst FIXED = " + json.dumps(STOCK_FACTORY.replace(STOCK_CANCEL, FIXED_CANCEL))
              + ";\n" + PROBE)
    run_js(tmp_path, script)


def test_installed_build_carries_the_patch():
    """Only meaningful on a scratch tree (the suite's plugin points engine.install_dir at one)."""
    root = os.environ.get("N9R_SCRATCH")
    if not root:
        return
    chunk = Path(engine.install_dir()) / "app" / ".next-cli-build" / "server" / "chunks" / "635.js"
    text = chunk.read_text(encoding="utf-8")
    assert text.count(FIXED_CANCEL) == 1 and STOCK_CANCEL not in text
    assert "stream committed" in text, chunk      # the combo module, not some other file
