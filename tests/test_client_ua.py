import subprocess

import engine


def test_agentrouter_and_xingchi_use_codex_cli_user_agent():
    patch = next(p for p in engine.load_patches() if p.id == "openai-compatible-agentrouter-ua-executor")
    statement = patch.replace[:-len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const Headers = globalThis.Headers;
function headers(baseUrl, rawHeaders) {
  const a = {providerSpecificData: {baseUrl}, rawHeaders}, h = {}, c = baseUrl;
  const d = null;
  this.provider = 'openai-compatible-fixture';
  %s
  return h;
}
const cli = 'claude-cli/2.1.92 (external, cli)';
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com']) {
  for (const ua of [undefined, 'node', 'actual-client/1.0']) {
    const raw = ua ? {'User-Agent': ua} : {};
    assert.equal(headers(origin + '/v1', raw)['User-Agent'], cli);
  }
}
for (const host of ['other.example', 'api.xingchiapi.com.evil.example', 'evil.example/api.xingchiapi.com'])
  assert.equal(headers('https://' + host + '/v1', {'user-agent': 'actual-client/1.0'})['User-Agent'], undefined);
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_transport_forces_cli_user_agent_on_every_route():
    """Trạm transport là nơi duy nhất mọi đường request đi qua: chat, models, validate."""
    patch = next(p for p in engine.load_patches() if p.id == "transport-cli-ua-for-blocking-origins")
    statement = patch.replace[: -len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.92 (external, cli)';
const run = (url, init) => {
  let a = url, b = init, c = null;
  %s
  return new Headers(b.headers);
};
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com']) {
  for (const url of [origin + '/v1/models', origin + '/v1/chat/completions', origin + '/v1/responses',
                     origin + '/v1/messages']) {
    for (const headers of [{}, {'User-Agent': '9router'}, {'user-agent': 'actual-client/1.0'}]) {
      assert.equal(run(url, {headers}).get('user-agent'), cli, url + ' ' + JSON.stringify(headers));
    }
  }
}
const untouched = {'User-Agent': '9router'};
assert.equal(run('https://other.example/v1/models', {headers: untouched}).get('user-agent'), '9router');
assert.equal(run('https://api.xingchiapi.com.evil.example/v1/models', {headers: untouched}).get('user-agent'), '9router');
assert.equal(run('https://evil.example/api.xingchiapi.com/v1', {headers: untouched}).get('user-agent'), '9router');
assert.equal(run('not-a-url', {headers: untouched}).get('user-agent'), '9router');
assert.deepEqual(untouched, {'User-Agent': '9router'}, 'init headers must not be mutated');
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_legacy_transport_copy_also_forces_cli_user_agent():
    """Bản transport 99198 (middleware) cũng tự gán globalThis.fetch — phải phủ riêng."""
    patch = next(p for p in engine.load_patches() if p.id == "transport-cli-ua-legacy-copy")
    statement = patch.replace[: -len(patch.find)]
    script = """
const assert = require('node:assert/strict');
const cli = 'claude-cli/2.1.92 (external, cli)';
const run = (url, init) => {
  let a = url, b = init, c = null;
  %s
  return new Headers(b.headers);
};
for (const origin of ['https://agentrouter.org', 'https://api.xingchiapi.com'])
  for (const path of ['/v1/models', '/v1/chat/completions', '/v1/messages'])
    for (const headers of [{}, {'User-Agent': '9router'}])
      assert.equal(run(origin + path, {headers}).get('user-agent'), cli);
for (const url of ['https://other.example/v1', 'https://api.xingchiapi.com.evil.example/v1'])
  assert.equal(run(url, {headers: {'User-Agent': '9router'}}).get('user-agent'), '9router');
const orig = {'User-Agent': '9router'};
run('https://agentrouter.org/v1', {headers: orig});
assert.equal(orig['User-Agent'], '9router', 'caller headers must not be mutated');
""" % statement
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
