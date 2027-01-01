"""OpenAI-style prompt cache on the non-stream path (2026-01-01).

A Responses upstream reports cached prompt tokens in `usage.input_tokens_details.cached_tokens`.
The normalizer `_6` (5330.js) that feeds usageHistory, the cost and the DONE line read only the
top-level Anthropic-style fields, and the chat converter of the JSON path (8895.js) built the
client's usage from the same fields. Measured on a dashboard Test of Xingchi gpt-6.1-sol: the
response had input_tokens 7690 with 7552 cached and output 17; usageHistory stored cached_tokens 0
and cost 0.01555, the ring printed `[NEW 7690]`, while the cached-aware cost is 0.0012.

Every probe runs the catalogue's own bytes on synthetic usage; no provider is involved.
"""
from pathlib import Path

import pytest

import engine
from test_catalog_05123 import catalog, run_js  # noqa: F401  (fixture)
from test_engine import _target_mismatch
from test_responses_json_retry import CONVERTER_HARNESS, converter_source

FIXTURES = Path(__file__).parent / "fixtures"
NORMALIZER = "usage-normalizer-openai-cached"
CONVERTER = "responses-json-usage-openai-cached"


def normalizer_source(catalog) -> str:
    """The pristine `_6` (fixture) with the catalogue's patch applied."""
    patch = catalog[NORMALIZER]
    source = (FIXTURES / "usage_normalizer_065.js").read_text(encoding="utf-8")
    assert source.count(patch.find) == 1
    return source.replace(patch.find, patch.replace)


def test_normalizer_reads_the_responses_detail_and_keeps_anthropic_fields_additive(catalog, tmp_path):
    run_js(tmp_path, "const _6=" + normalizer_source(catalog) + ";\n" + r'''
const openai={input_tokens:7690,input_tokens_details:{cached_tokens:7552},output_tokens:17,
  output_tokens_details:{reasoning_tokens:0},total_tokens:7707};
assert.deepEqual(_6(openai),{prompt_tokens:7690,completion_tokens:17,total_tokens:7707,cached_tokens:7552,
  cache_creation_input_tokens:0},'the Responses detail is the cached subset of input_tokens');
// Anthropic-style fields live outside input_tokens and stay additive.
assert.deepEqual(_6({input_tokens:100,cache_read_input_tokens:362944,cache_creation_input_tokens:10,output_tokens:150}),
  {prompt_tokens:363054,completion_tokens:150,total_tokens:363204,cached_tokens:362944,cache_creation_input_tokens:10});
assert.deepEqual(_6({prompt_tokens:143,completion_tokens:150,cache_read_input_tokens:362944}),
  {prompt_tokens:363087,completion_tokens:150,total_tokens:363237,cached_tokens:362944,cache_creation_input_tokens:0});
// No cache, a top-level value winning over the detail, and the earlier detail spelling.
assert.equal(_6({input_tokens:10,output_tokens:2}).cached_tokens,0);
assert.equal(_6({input_tokens:10,output_tokens:2,cached_tokens:4,input_tokens_details:{cached_tokens:3}}).cached_tokens,4);
assert.equal(_6({prompt_tokens:10,completion_tokens:2,prompt_tokens_details:{cached_tokens:6}}).cached_tokens,6);
assert.equal(_6(null),null);
assert.equal(_6([1]),null);
''')


def test_done_line_splits_new_and_cached_for_a_responses_usage(catalog, tmp_path):
    """`[NEW 7690] · OUT 17` was the visible symptom; the DONE line reads the same normalizer."""
    run_js(tmp_path, "const f={_6:" + normalizer_source(catalog) + "};\n"
           + catalog["log-done-format"].replace + r'''
const line=k({usage:{input_tokens:7690,input_tokens_details:{cached_tokens:7552},output_tokens:17,total_tokens:7707},
  latency:{total:5269}});
assert.equal(line,'DONE 5269ms · [NEW 138] · CACHE ↻7552 · CTX 7690 · OUT 17');
assert.equal(k({usage:{input_tokens:10,output_tokens:2},latency:{total:1}}),'DONE 1ms · [NEW 10] · OUT 2');
''')


def test_json_converter_hands_the_responses_cache_to_chat_clients(catalog, tmp_path):
    """The converter fixture is pristine 0.6.5 with the responses-read members; the patch is
    applied on top and the stream is read through the real `$readResponses`."""
    patch = catalog[CONVERTER]
    source = converter_source(catalog)
    assert source.count(patch.find) == 1
    source = source.replace(patch.find, patch.replace)
    # `sourceFormat` is the client's format and `targetFormat` the upstream's: a dashboard Test is
    # an OpenAI chat client of a Responses upstream, the shape that lost the cache.
    harness = CONVERTER_HARNESS
    old = "sourceFormat:'responses',targetFormat:'responses'"
    assert harness.count(old) == 1
    harness = harness.replace(old, "sourceFormat:'openai',targetFormat:'responses'")
    run_js(tmp_path, 'const factory=' + source + ';' + harness + r'''
const completedWith=usage=>event('response.completed',{response:{id:'resp_1',status:'completed',
  output:[{type:'message',id:'msg_1',role:'assistant',content:[{type:'output_text',text:'OK'}]}],usage}});
const usageOf=async usage=>{
  const out=await run(feed([created(),completedWith(usage)],c=>c.close()));
  assert.ok(out.success);return (await out.response.json()).usage};
(async()=>{
  const openai=await usageOf({input_tokens:7690,input_tokens_details:{cached_tokens:7552},output_tokens:17,
    output_tokens_details:{reasoning_tokens:0},total_tokens:7707});
  assert.deepEqual(openai,{prompt_tokens:7690,completion_tokens:17,total_tokens:7707,
    prompt_tokens_details:{cached_tokens:7552}},'the detail is inside input_tokens and is never added to it');
  const anthropic=await usageOf({input_tokens:100,cache_read_input_tokens:362944,cache_creation_input_tokens:10,output_tokens:150});
  assert.deepEqual(anthropic,{prompt_tokens:363054,completion_tokens:150,total_tokens:363204,
    prompt_tokens_details:{cached_tokens:362944,cache_creation_tokens:10}},'Anthropic-style fields stay additive');
  assert.deepEqual(await usageOf({input_tokens:10,output_tokens:2,total_tokens:12}),
    {prompt_tokens:10,completion_tokens:2,total_tokens:12},'no cache, no detail object');
  assert.deepEqual(await usageOf({input_tokens:100,cached_tokens:40,input_tokens_details:{cached_tokens:40},output_tokens:1}),
    {prompt_tokens:100,completion_tokens:1,total_tokens:101,prompt_tokens_details:{cached_tokens:40}},
    'a top-level value equal to the detail names the same inclusive subset');
})().catch(e=>{process.exitCode=1;original(e)}).finally(()=>clearTimeout(watchdog));
''')


def test_the_two_patches_apply_once_and_revert_clean(catalog, tmp_path, monkeypatch):
    """One file each (one group, one file); `engine.apply` runs node --check on every write."""
    patches = [catalog[NORMALIZER], catalog[CONVERTER]]
    build = tmp_path / "build"
    (build / "chunks").mkdir(parents=True)
    pristine = {
        "5330.js": (FIXTURES / "usage_normalizer_065.js").read_text(encoding="utf-8"),
        "8895.js": '"use strict";function conv(i,h,p){' + patches[1].find
                   + ';return {usage:{prompt_tokens:w,completion_tokens:x,total_tokens:w+x,...D}}}\n',
    }
    for name, text in pristine.items():
        (build / "chunks" / name).write_text(text, encoding="utf-8", newline="")
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    assert all(s.state == "clean" for s in engine.scan(build, patches))
    assert sorted(engine.apply(build, patches)) == ["chunks/5330.js", "chunks/8895.js"]
    applied = {name: (build / "chunks" / name).read_text(encoding="utf-8") for name in pristine}
    assert all(applied[name].count(p.replace) == 1 and p.find not in applied[name]
               for name, p in zip(pristine, patches))
    assert all(s.state == "applied" for s in engine.scan(build, patches))
    assert engine.apply(build, patches) == []
    engine.revert(build, patches, None)
    assert {name: (build / "chunks" / name).read_text(encoding="utf-8") for name in pristine} == pristine
    assert all(s.state == "clean" for s in engine.scan(build, patches))
    engine.apply(build, patches)
    assert {name: (build / "chunks" / name).read_text(encoding="utf-8") for name in pristine} == applied


def test_installed_build_carries_each_patch_whole_or_not_at_all(catalog):
    if _target_mismatch():
        pytest.skip("installed build does not match target_version")
    states = {s.patch.id: s.state
              for s in engine.scan(engine.build_dir(), [catalog[NORMALIZER], catalog[CONVERTER]])}
    assert set(states.values()) <= {"applied", "clean"}, states
