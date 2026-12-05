import json
import shutil
import subprocess

import pytest

import engine

# 413 from the reported incident: {"error":{"message":"openai_error","type":"bad_response_status_code",...}}
TOO_LARGE = '{"error":{"message":"openai_error","type":"bad_response_status_code","param":"","code":"bad_response_status_code"}}'
_VK_HEAD = "async function m(a,b,c,e=null,i=null,k=null){"


def _installed_chunk(name: str) -> str:
    return (engine.build_dir() / "server" / "chunks" / name).read_text(encoding="utf-8")


def _run_node(script: str, marker: str) -> None:
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node"], input=script, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and marker in r.stdout, r.stderr or r.stdout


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
    body = _cut(source, "function e(a=0){", 'function g(a){if(!a)return"";')
    assert "function f(a,b,c=0,g=null){" in body and body.count("function ") == 2, body[:80]
    return body


def _cooldown_table(source: str) -> str:
    """The installed cooldown/error declarations of module 3662 (d e f g h i=[...]), verbatim."""
    module = source.index("3662:(a,b,c)=>{")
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
    return _cut(source, _VK_HEAD, "async function n(a,b,c=null){")


def test_payload_too_large_never_locks_or_rotates_accounts():
    """freegg.app 413 (2026-12-04 21:36-21:57): mot request 364 MSG/101 TOOL bi tu choi vi
    qua lon, nhung vk coi 413 nhu loi cua key -> khoa tung key 5s, xoay het 5 key, bao
    "all 5 accounts locked" roi lap lai; request treo 83-122s (TTFT 83089ms, 122241ms).

    413 la loi cua BODY, khong cua key: phai tra ketqua ve ngay, khong khoa key, de combo
    chuyen model ke tiep. Moi trang thai khac giu nguyen hanh vi (429/401/403/400/5xx)."""
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    classifier = _classifier(_applied(_installed_chunk("7187.js"), patches["4xx-rotate-instead-of-abort"]))
    table = _cooldown_table(_installed_chunk("2840.js"))
    lock = _lock_fn(_applied(_installed_chunk("874.js"), patches["payload-too-large-no-lock"]))
    script = r"""
const assert = require('node:assert/strict');
const TOO_LARGE = @@TOO_LARGE@@;
// the installed cooldown/error table (module 3662), verbatim
const d = eval(@@TABLE@@);
const f = Function('d', @@CLASSIFIER@@ + ';return f')(d);
const h = {rs: provider => provider};
const rows = [{id: 'key-1', name: 'Key 1', backoffLevel: 0}, {id: 'key-2', name: 'Key 2', backoffLevel: 0}];
const writes = [], warns = [];
const d0 = {
  getProviderConnections: async () => structuredClone(rows),
  updateProviderConnection: async (id, patch) => { writes.push({id, patch}); },
};
const j = {warn: (...a) => warns.push(a.join(' '))};
const g = {fh: 3600000};
const k = Promise.resolve();
const vk = Function('d', 'f', 'g', 'h', 'j', 'k', 'const m = (' + @@LOCK@@ + ');return m')(d0, {hk: f, S5: (model, ms) => ({[model ? 'modelLock_' + model : 'modelLock___all']: new Date(Date.now() + ms).toISOString()}), Bl: () => false, Qo: () => '', kJ: () => null}, g, h, j, k);
const run = async (status, body) => { writes.length = 0; warns.length = 0;
  return {out: await vk('key-1', status, body, 'openai-compatible-chat-x', null, null), writes: [...writes], warns: [...warns]}; };
(async () => {
  // --- the report: 413 must not lock the key or ask for another account
  const big = await run(413, TOO_LARGE);
  assert.equal(big.writes.length, 0, '413: key must not be marked unavailable/locked: ' + JSON.stringify(big.writes));
  assert.equal(big.out.shouldFallback, false, '413: must not rotate to the next account');
  assert.equal(big.warns.length, 0, '413: no "locked" warning');
  // --- every other status keeps its behaviour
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
  await rotate(400, '{"error":{"code":"content-blocked"}}', '400 content-blocked');
  await rotate(500, 'internal error', '500');
  await rotate(503, 'upstream unavailable', '503');
  // 402 on github is still a calendar-month lock
  assert.equal((await rotate(402, "you've reached your additional usage limit for your plan", '402')).out.shouldFallback, true);
  // --- no connection id / noauth: unchanged early return
  assert.deepEqual(await vk(null, 413, TOO_LARGE, 'p'), {shouldFallback: false, cooldownMs: 0});
  // --- payload too large on a non-chat status family is not special-cased beyond 413
  assert.equal((await run(414, TOO_LARGE)).out.shouldFallback, true, '414 keeps old behaviour');
  console.log('413-NO-LOCK-OK');
})().catch(e => { console.error(e); process.exitCode = 1; });
""".replace("@@TABLE@@", json.dumps(table)).replace("@@TOO_LARGE@@", json.dumps(TOO_LARGE))        .replace("@@CLASSIFIER@@", json.dumps(classifier)).replace("@@LOCK@@", json.dumps(lock))
    _run_node(script, "413-NO-LOCK-OK")
