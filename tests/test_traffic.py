import io

import pytest
from fastapi.testclient import TestClient

import main
from test_catalog_05123 import catalog, require_target_build, run_js


def test_pending_clients_follow_the_router_request_lifetime(catalog, tmp_path):
    import engine

    require_target_build()
    chunks = engine.build_dir() / 'server' / 'chunks'
    usage = (chunks / '3192.js').read_text(encoding='utf-8')
    start = usage.index('function M(a,b,c){let d=(a[b]||0)+c;')
    tracker = usage[start:usage.index('async function P()', start)]
    reg, stats = catalog['traffic-client-label'], catalog['traffic-client-counts']
    for patch, text in [(reg, (chunks / '8895.js').read_text(encoding='utf-8')), (stats, usage)]:
        assert patch.replace in text or patch.find in text
    run_js(tmp_path, r'''
const D={byModel:{},byAccount:{}}, E={}, F=new Map(), J={emit(){}}, K=()=>{};
''' + tracker + r'''
const t={E5:async()=>{}};
function begin(a4, headers={}, Y="id") {
  const aE="m", aD="p", X={headers}, Z=headers["user-agent"], bh=O(aE,aD,Y,true);
  ''' + reg.replace + r'''
  return bh;
}
function counts(a="id") {
  const b="account", c="m (p)", d=D.byAccount[a]?.[c], e=[c,"m","p"], r={activeRequests:[]};
  if(!d) return {};
  ''' + stats.replace + r'''
  assert.equal(r.activeRequests[0].count,d);
  return r.activeRequests[0].clientCounts;
}
const one=begin("codex"), two=begin(null,{originator:"codex_desktop"});
const other=begin("claude"), unknown=begin(null,{"user-agent":"unrecognized/private"});
const separate=begin(null,{"user-agent":"ZCode/1.2"},"second");
assert.deepEqual(counts(),{Codex:2,"Claude Code":1});
assert.deepEqual(counts("second"),{ZCode:1});
two.finish(true);two.finish();other.touch();
assert.deepEqual(counts(),{Codex:1,"Claude Code":1});
one.finish();other.finish();assert.deepEqual(counts(),{});
unknown.finish();separate.finish();assert.equal(F.size,0);
for (const [agent,name] of [["ChatGPT/2","ChatGPT"],["Codex/1","Codex"],["codex_cli_rs/1","Codex"]]){
  const req=begin(null,{"user-agent":agent});assert.deepEqual(counts(),{[name]:1});req.finish();
}
clearTimeout(E.timer);
''')


@pytest.mark.parametrize("stats,nodes,expected", [
    (
        {"activeRequests": [
            {"provider": "xingchi", "model": "gpt-6", "count": 2, "account": "private@example.test",
             "client": "ChatGPT Desktop", "apiKey": "do-not-export"},
            {"provider": "xingchi", "model": "gpt-6", "count": 1},
            {"provider": "anthropic", "model": "claude", "count": 1},
            {"provider": "xingchi", "model": "gpt-6", "count": True},
        ], "errorProvider": "XINGCHI"},
        {"nodes": [{"id": "xingchi", "name": "Xingchi GPT", "baseUrl": "https://private.test"}]},
        {"available": True, "active": [
            {"provider": "Xingchi GPT", "model": "gpt-6", "client": None, "count": 3},
            {"provider": "anthropic", "model": "claude", "client": None, "count": 1},
        ], "error": "Xingchi GPT"},
    ),
    (
        {"activeRequests": [
            {"provider": "p", "model": "m", "count": 3, "clientCounts": {"Codex": 1, "Claude Code": 1, "private": 1}},
            {"provider": "p", "model": "m", "count": 1, "clientCounts": {"Codex": 1}},
            {"provider": "q", "model": "n", "count": 1, "clientCounts": {"Codex": 1, "ZCode": 1}},
            {"provider": "q", "model": "n", "count": 1, "clientCounts": {"Codex": True}},
        ]}, {}, {"available": True, "active": [
            {"provider": "p", "model": "m", "client": "Codex", "count": 2},
            {"provider": "q", "model": "n", "client": None, "count": 2},
            {"provider": "p", "model": "m", "client": "Claude Code", "count": 1},
            {"provider": "p", "model": "m", "client": None, "count": 1},
        ], "error": None},
    ),
    ({"activeRequests": []}, {}, {"available": True, "active": [], "error": None}),
    ({}, {}, {"available": False, "active": [], "error": None}),
    (OSError("test: offline"), {}, {"available": False, "active": [], "error": None}),
    (
        {"activeRequests": [{"provider": "openai-compatible-chat-private", "model": "m", "count": 1}]},
        OSError("test: provider names unavailable"),
        {"available": True, "active": [
            {"provider": "Provider OpenAI tương thích", "model": "m", "client": None, "count": 1},
        ], "error": None},
    ),
])
def test_traffic_projects_loopback_metadata(monkeypatch, stats, nodes, expected):
    probes = []
    stats_url = "http://127.0.0.1:20128/api/usage/stats"
    nodes_url = "http://127.0.0.1:20128/api/provider-nodes"

    def fake_json(url, token, *, timeout=main.PROBE_TIMEOUT):
        assert token == "local-test"
        probes.append(url)
        value = {stats_url: stats, nodes_url: nodes}[url]
        if isinstance(value, OSError):
            raise value
        return value

    monkeypatch.setattr(main, "_router_token", lambda: "local-test")
    monkeypatch.setattr(main, "_get_json", fake_json)
    monkeypatch.setattr(main, "connected_apps", lambda port: ["ZCode"] if port == 20128 else [])
    if hasattr(main, "_traffic_provider_names"):
        main._traffic_provider_names.cache_clear()
    client = TestClient(main.app, base_url="http://127.0.0.1:20129")
    response = client.get("/api/traffic")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {**expected, "connectedApps": ["ZCode"] if expected["available"] else []}
    assert probes[0] == stats_url
    assert client.get("/api/traffic", headers={"Host": "example.test"}).status_code == 403


def test_slow_stats_get_more_time_only_on_the_flow_page(monkeypatch):
    def slow_stats(req, timeout):
        assert req.full_url == main.ROUTER_STATS
        if timeout < 0.8:
            raise TimeoutError
        return io.BytesIO(b'{"activeRequests":[{"provider":"p","model":"m","count":2}]}')

    monkeypatch.setattr(main.urllib.request, "urlopen", slow_stats)
    monkeypatch.setattr(main, "_router_token", lambda: "local-test")
    monkeypatch.setattr(main, "_traffic_provider_names", lambda *_: {})
    monkeypatch.setattr(main, "connected_apps", lambda _: [])
    with pytest.raises(TimeoutError):
        main._get_json(main.ROUTER_STATS)
    result = TestClient(main.app, base_url="http://127.0.0.1:20129").get("/api/traffic").json()
    assert result["available"] and result["active"][0]["count"] == 2


def test_traffic_reports_fingerprint_sample_separately(monkeypatch):
    fp = main.fingerprint
    job = fp.Job("test", fp.Target(model="p/m", upstream="m"), 2, .75, "", None, {})
    monkeypatch.setattr(fp.JOBS, "current", lambda: job if job.live() else None)
    monkeypatch.setattr(main, "_router_token", lambda: None)
    client = TestClient(main.app, base_url="http://127.0.0.1:20129")

    def read():
        result = client.get("/api/traffic").json()
        assert not result["available"] and result["active"] == []
        return result.get("fingerprint")

    job.state = "sampling"
    assert read() is None
    sample = job.rounds[1]["samples"][2]
    sample.state = "sending"
    assert read() == {"round": 2, "sample": 3, "samples": 3}
    sample.state = "failed"
    assert read() is None
    sample.state, job.state = "sending", "scoring"
    assert read() is None
    job.state = "sampling"
    job.cancel.event.set()
    assert read() is None
