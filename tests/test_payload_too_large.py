import json
from pathlib import Path

import engine
from test_catalog_05123 import require_target_build, run_js

# 413 from the reported incident: {"error":{"message":"openai_error","type":"bad_response_status_code",...}}
TOO_LARGE = '{"error":{"message":"openai_error","type":"bad_response_status_code","param":"","code":"bad_response_status_code"}}'
_CLASSIFIER_MODULE = "12557:(a,b,c)=>{"
_COOLDOWN_MODULE = "3662:(a,b,c)=>{"
_VK_HEAD = "async function r(a,b,c,d=null,f=null,i=null){"
_VK_TAIL = "async function s(a,b,c=null){"


def _installed_chunk(anchor: str) -> str:
    """The first server chunk (sorted) that holds the anchor. Chunks are renamed and modules
    are moved or inlined between builds (the classifier: 7187.js -> 11 callers on 0.6.1; the
    lock function: 874.js -> 8271.js), so never a file name."""
    require_target_build()
    for f in sorted((engine.build_dir() / "server" / "chunks").glob("*.js")):
        text = f.read_text(encoding="utf-8")
        if anchor in text:
            return text
    raise AssertionError(f"no server chunk holds {anchor!r}")


def _installed_chunk_migrated(anchor: str, patches) -> str:
    """The same chunk with every earlier payload revision rewritten, as apply sees it."""
    texts = {Path("chunk.js"): _installed_chunk(anchor)}
    engine._migrate_texts(texts, patches)
    return texts[Path("chunk.js")]


def _applied(source: str, *patches) -> str:
    for patch in patches:
        if patch.replace not in source:
            assert source.count(patch.find) == 1, patch.id
            source = source.replace(patch.find, patch.replace)
    return source


def _cut(source: str, start: str, end: str) -> str:
    i = source.index(start)
    return source[i:source.index(end, i)]


def _classifier(source: str) -> str:
    """The installed status classifier hk (module 12557), verbatim."""
    module = source[source.index(_CLASSIFIER_MODULE):]
    body = _cut(module, "function e(a=0){", 'function g(a){if(!a)return"";')
    assert "function f(a,b,c=0,g=null){" in body and body.count("function ") == 2, body[:80]
    return body


def _cooldown_table(source: str) -> str:
    """The installed cooldown/error declarations of module 3662 (d e f g h i=[...]), verbatim."""
    module = source.index(_COOLDOWN_MODULE)
    start = source.index("let d={400:{", module)
    array = source.index("i=[", start)
    depth, end = 0, None
    for n in range(array + 2, len(source)):
        if source[n] == "[":
            depth += 1
        elif source[n] == "]":
            depth -= 1
            if depth == 0:
                end = n + 1
                break
    body = source[start:end]
    assert body.count(";let ") == 0 and body.count("=") >= 6, body[-80:]
    return body + ";({EQ:f,fh:h,t2:i,wf:g})"


def _lock_fn(source: str) -> str:
    """The installed account-lock function vk (module 80238), verbatim."""
    return _cut(source, _VK_HEAD, _VK_TAIL)


def test_payload_too_large_never_locks_or_rotates_accounts(tmp_path):
    """freegg.app 413 (2026-12-04 21:36-21:57): mot request 364 MSG/101 TOOL bi tu choi vi
    qua lon, nhung vk coi 413 nhu loi cua key -> khoa tung key 5s, xoay het 5 key, bao
    "all 5 accounts locked" roi lap lai; request treo 83-122s (TTFT 83089ms, 122241ms).

    413 la loi cua BODY, khong cua key: phai tra ketqua ve ngay, khong khoa key, de combo
    chuyen model ke tiep. Moi trang thai khac giu nguyen hanh vi (429/401/403/400/5xx).

    2026-12-27 (account guard r2): loi cua REQUEST cung khong khoa key — classifier danh dau
    requestScoped cho 4xx chung, va vk nhan ra 400 content-blocked. Khoa key va xoay account
    chi con cho loi cua key (401/403/404/429/5xx, service_error)."""
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    texts = {Path("classifier.js"): _installed_chunk(_CLASSIFIER_MODULE)}
    engine._migrate_texts(texts, list(patches.values()))
    classifier = _classifier(_applied(texts[Path("classifier.js")], patches["4xx-rotate-instead-of-abort"]))
    table = _cooldown_table(_installed_chunk(_COOLDOWN_MODULE))
    lock = _lock_fn(_applied(_installed_chunk_migrated(_VK_HEAD, list(patches.values())), patches["payload-too-large-no-lock"]))
    script = r"""
const TOO_LARGE = @@TOO_LARGE@@;
// the installed cooldown/error table (module 3662), verbatim
const d = eval(@@TABLE@@);
const f = Function('d', @@CLASSIFIER@@ + ';return f')(d);
const j = {rs: provider => provider};
const rows = [{id: 'key-1', name: 'Key 1', backoffLevel: 0}, {id: 'key-2', name: 'Key 2', backoffLevel: 0}];
const writes = [], warns = [];
const d0 = {
  getProviderConnections: async () => structuredClone(rows),
  updateProviderConnection: async (id, patch) => { writes.push({id, patch}); },
};
const n = {warn: (...a) => warns.push(a.join(' '))};
const h = {fh: 3600000};
const vk = Function('e', 'g', 'h', 'j', 'n', 'const r = (' + @@LOCK@@ + ');return r')(d0, {hk: f, S5: (model, ms) => ({[model ? 'modelLock_' + model : 'modelLock___all']: new Date(Date.now() + ms).toISOString()}), Bl: () => false, Qo: () => '', kJ: () => null}, h, j, n);
const run = async (status, body) => { writes.length = 0; warns.length = 0;
  return {out: await vk('key-1', status, body, 'openai-compatible-chat-x', null, null), writes: [...writes], warns: [...warns]}; };
(async () => {
  // --- the report: 413 must not lock the key or ask for another account
  const big = await run(413, TOO_LARGE);
  assert.equal(big.writes.length, 0, '413: key must not be marked unavailable/locked: ' + JSON.stringify(big.writes));
  assert.equal(big.out.shouldFallback, false, '413: must not rotate to the next account');
  assert.equal(big.warns.length, 0, '413: no "locked" warning');
  // --- PatchBay request-shape 400s (2026-12-12 10:10:59): every key is rejected alike
  // ('tools' must be an array of at most 32 tools / at most 100 messages), yet the key was
  // locked for 5s and the combo reported "all 1 accounts locked" before moving on
  for (const [body, note] of [
    ['{"error":{"message":"`tools` must be an array of at most 32 tools.","type":"invalid_request_error","code":"invalid_tools","param":"tools"}}', 'invalid_tools'],
    ['{"error":{"message":"A request may contain at most 100 messages.","type":"invalid_request_error","code":"too_many_messages","param":"messages"}}', 'too_many_messages'],
    ['[400]: {"error":{"code":"too_many_messages"}}', 'status-prefixed body'],
    [{error: {code: 'invalid_tools'}}, 'error passed as an object']]) {
    const r = await run(400, body);
    assert.equal(r.writes.length, 0, note + ': key must not be marked unavailable/locked');
    assert.equal(r.out.shouldFallback, false, note + ': must not rotate to the next account');
    assert.equal(r.warns.length, 0, note + ': no "locked" warning');
  }
  // --- 2026-12-31: 400 session_turn_limit_exceeded (Xingchi "session history turn regression
  // detected; history-rewriting proxies are not supported, please use /compact") is a property
  // of the conversation, not of the key: no lock, no rotation; the combo moves on or the client /compact
  for (const body of [
    '[400]: {"error":{"code":"session_turn_limit_exceeded","message":"session history turn regression detected; history-rewriting proxies are not supported, please use /compact","type":"invalid_request_error"}}',
    '{"error":{"code":"session_turn_limit_exceeded","message":"This conversation has reached 100 model turns."}}',
    '{"error":{"message":"session history turn regression detected","type":"invalid_request_error"}}']) {
    const r = await run(400, body);
    assert.equal(r.writes.length, 0, 'turn limit: key must not be marked unavailable/locked');
    assert.equal(r.out.shouldFallback, false, 'turn limit: must not rotate to the next account');
    assert.equal(r.out.requestScoped, true, 'turn limit: reported as request-scoped');
    assert.equal(r.warns.length, 0, 'turn limit: no "locked" warning');
  }
  // --- every key-scoped status keeps its behaviour
  const rotate = async (status, body, note) => {
    const r = await run(status, body);
    assert.equal(r.out.shouldFallback, true, note + ': still rotates');
    assert.equal(r.writes.length, 1, note + ': still records the failure on the key');
    assert.equal(r.writes[0].patch.testStatus, 'unavailable', note);
    assert.equal(r.writes[0].patch.errorCode, status, note);
    return r;
  };
  await rotate(429, '{"error":"rate limit exceeded"}', '429');
  await rotate(401, 'invalid api key', '401');
  await rotate(403, 'forbidden', '403');
  await rotate(404, 'model not found', '404');
  await rotate(400, '{"error":{"code":"service_error"}}', '400 service_error');
  await rotate(500, 'internal error', '500');
  await rotate(503, 'upstream unavailable', '503');
  // the two codes only short-circuit on a 400; neighbouring statuses still rotate
  await rotate(500, '{"error":{"code":"invalid_tools"}}', '500 invalid_tools');
  await rotate(503, '{"error":{"code":"too_many_messages"}}', '503 too_many_messages');
  // 402 on github is still a calendar-month lock
  assert.equal((await rotate(402, "you've reached your additional usage limit for your plan", '402')).out.shouldFallback, true);
  // --- request-scoped failures (2026-12-27): back to the combo, no key state, no rotation
  // content-blocked: the fast-recover classifier returns no flag; vk recognises the text
  for (const body of ['{"error":{"code":"content-blocked"}}', '{"error":{"code":"content_blocked"}}',
                      '[400]: {"error":{"code":"content-blocked","message":"content-blocked (request id: fixture)","type":"agent_router_api_error"}}']) {
    assert.equal(f(400, body, 0, 'openai-compatible-chat-x').shouldFallback, true);
    const r = await run(400, body);
    assert.equal(r.writes.length, 0, 'content-blocked: key must not be marked unavailable/locked');
    assert.equal(r.out.shouldFallback, false, 'content-blocked: must not rotate to the next account');
    assert.equal(r.out.requestScoped, true, 'content-blocked: reported as request-scoped');
    assert.equal(r.warns.length, 0, 'content-blocked: no "locked" warning');
  }
  // the generic 4xx branch: requestScoped on the classifier verdict
  for (const [body, note] of [['{"error":{"code":"invalid_request"}}', 'invalid_request'],
                              ['{"error":{"code":"context_length_exceeded"}}', 'context_length_exceeded'],
                              ['invalid tools', '400 message without a code']]) {
    assert.equal(f(400, body, 0, 'openai-compatible-chat-x').requestScoped, true, note);
    const r = await run(400, body);
    assert.equal(r.writes.length, 0, note + ': no account state write');
    assert.equal(r.out.shouldFallback, false, note + ': must not rotate to the next account');
  }
  // --- no connection id / noauth: unchanged early return
  assert.deepEqual(await vk(null, 413, TOO_LARGE, 'p'), {shouldFallback: false, cooldownMs: 0});
  // --- 414 is an ordinary 4xx: request-scoped like the rest, no longer "rotates"
  const nonstandard = await run(414, TOO_LARGE);
  assert.equal(nonstandard.out.shouldFallback, false, '414 does not rotate credentials');
  assert.equal(nonstandard.writes.length, 0, '414 does not change account state');
  console.log('413-NO-LOCK-OK');
})().catch(e => { console.error(e); process.exitCode = 1; });
""".replace("@@TABLE@@", json.dumps(table)).replace("@@TOO_LARGE@@", json.dumps(TOO_LARGE))        .replace("@@CLASSIFIER@@", json.dumps(classifier)).replace("@@LOCK@@", json.dumps(lock))
    run_js(tmp_path, script)
