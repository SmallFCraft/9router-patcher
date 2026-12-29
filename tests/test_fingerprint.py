"""Fingerprint model (Dubias / lm.ikale.io đi qua router) — test không mạng: HTTP chạy trên socket
loopback thật, gói lmfpd là tarball giả, node không được gọi, không provider."""
import hashlib
import io
import json
import random
import socket
import tarfile
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app_paths
import fingerprint as fp
import ua_versions

KEY = "sk_test_router_key_0123456789abcdef"
LANGS = {
    "en": {"space": " ", "openings": ["Hello."], "actions": ["Pick"],
           "request": "{action} {count} integers from 1 to 355.", "rules": "RULES",
           "endings": ["END"], "separators": ["SEP"], "start": "Start now."},
    "ja": {"space": "", "openings": ["こんにちは。"], "actions": ["選んで"],
           "request": "{action}1から355までの整数を{count}個。", "rules": "ルール",
           "endings": ["終わり"], "separators": ["区切り"], "start": "開始。"},
}


@pytest.fixture(autouse=True)
def scratch_appdata(tmp_path, monkeypatch):
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path / "9router-patch")
    monkeypatch.setattr(fp, "_check_scorer", lambda: None)  # real preflight covered by test_fingerprint_streaming
    for name in list(__import__("os").environ):
        if name.startswith("9R_FP_"):
            monkeypatch.delenv(name)
    return tmp_path / "9router-patch"


def analysis(top="gpt-6-luna", p=0.97, second=("gpt-6.3-astra", 0.02), decision="ranked", used=3):
    ranked = [{"model": top, "name": top + "-name", "family": "GPT", "p": p}]
    if second:
        ranked.append({"model": second[0], "name": second[0] + "-name", "family": "GPT", "p": second[1]})
    return {"ok": True, "decision": decision, "used_outputs": used, "ranked": ranked}


def sse(*events, done=True, sep="\n\n"):
    out = ""
    for event in events:
        out += "data: " + (event if isinstance(event, str) else json.dumps(event)) + sep
    if done:
        out += "data: [DONE]" + sep
    return out.encode("utf-8")


NUMBERS = " ".join(str(random.Random(3).randint(1, 355)) for _ in range(300))


# ---------------------------------------------------------------- challenge + parser

def test_generate_challenges_match_lmfpd_shape():
    rng = random.Random(11)
    first = fp.generate_challenges(3, [], LANGS, rng)
    assert len({c["expected_count"] for c in first}) == 3                  # ba độ dài khác nhau
    assert all(292 <= c["expected_count"] <= 332 and c["lang"] in LANGS for c in first)
    for c in first:
        lang = LANGS[c["lang"]]
        assert c["prompt"].startswith(lang["openings"][0] + lang["space"])
        assert str(c["expected_count"]) in c["prompt"] and lang["rules"] in c["prompt"]
        assert c["prompt"].endswith(lang["start"]) and "{" not in c["prompt"] and lang["start"] in c["prompt"]
    # request của challenge chứa đúng độ dài và một action trong bảng của ngôn ngữ đó
    assert all(any(lang["request"].format(action=a, count=c["expected_count"]) in c["prompt"]
                   for a in lang["actions"]) for c in first for lang in [LANGS[c["lang"]]])
    # độ dài đã dùng không lặp lại ở vòng sau
    later = fp.generate_challenges(3, [c["expected_count"] for c in first], LANGS, rng)
    assert not {c["expected_count"] for c in later} & {c["expected_count"] for c in first}
    with pytest.raises(fp.FingerprintError):
        fp.generate_challenges(42, [], LANGS, rng)


def test_real_language_templates_cover_eleven_languages():
    langs = fp.load_languages()
    assert sorted(langs) == ["de", "en", "es", "fr", "it", "ja", "ko", "pt", "ru", "vi", "zh"]
    for code, lang in langs.items():
        assert lang["request"].format(action="X", count=5).count("5") >= 1, code
        assert len(lang["openings"]) == len(lang["actions"]) == len(lang["endings"]) == 5, code
        assert len(lang["separators"]) == 4, code
    got = fp.generate_challenges(41, [], langs, random.Random(0))
    assert {c["lang"] for c in got} == set(langs)          # 41 challenge chạm đủ 11 ngôn ngữ
    assert len({c["expected_count"] for c in got}) == 41 and all(292 <= c["expected_count"] <= 332 for c in got)


def test_parse_numbers_follows_lmfpd_runs():
    assert fp.parse_numbers("12, 7 300\n9 and 400 5 999 abc 3 4") == [12, 7, 300, 9]
    assert fp.parse_numbers("最初の値: 5 6 7") == [5, 6, 7]
    assert fp.parse_numbers("") == [] and fp.parse_numbers("0 356 400") == []
    assert len(fp.parse_numbers(NUMBERS)) == 300


def test_custom_transport_requires_public_https_and_same_origin_endpoint():
    def public(host, *_, **__):
        address = "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"
        return [(None, None, None, None, (address, 443))]
    assert fp.custom_url("https://api.example.com/v1", "/v1/chat/completions", resolver=public).endswith(
        "/v1/chat/completions")
    for base, endpoint in (("http://api.example.com/v1", ""),
                           ("https://127.0.0.1/v1", ""),
                           ("https://user:pass@api.example.com/v1", ""),
                           ("https://api.example.com/v1?token=secret", ""),
                           ("https://api.example.com/v1", "https://evil.example/v1/chat/completions"),
                           ("https://api.example.com/v1", "chat/completions?query=1"),
                           ("https://api.example.com/v1", "messages#fragment"),
                           ("https://api.example.com/v1", "/"),
                           ("https://api.example.com/v1", "../responses"),
                           ("https://api.example.com/v1", r"\\evil.example\v1"),
                           ("https://api.example.com/v1", "//evil.example/v1")):
        with pytest.raises(fp.FingerprintError):
            fp.custom_url(base, endpoint, resolver=public)
    assert fp._custom_request_path("/v1", "/v1/chat/completions") == "/v1/chat/completions"
    assert fp._custom_request_path("/v1/chat/completions", "/v1/chat/completions") == "/v1/chat/completions"
    assert fp._custom_models_path("/v1", "") == "/v1/models"
    assert fp._custom_models_path("/v1/chat/completions", "/v1/chat/completions") == "/v1/models"


def test_custom_models_and_job_keep_key_out_of_history_and_use_direct_transport(monkeypatch):
    key = "sk-custom-fixture-secret"
    seen, scored = [], []
    monkeypatch.setattr(fp, "install_package", lambda cancel=None, log=None: {"state": "ready", "dir": "pkg"})
    def collect(base, kind, model, prompt, expected_count, holder, auth, **kw):
        seen.append((base, kind, model, auth, kw["custom"], kw["rewrite_off"]))
        holder.lang, holder.expected_count, holder.state, holder.text = kw["lang"], expected_count, "done", NUMBERS
        holder.count = expected_count
        return fp.SampleResult()
    monkeypatch.setattr(fp, "collect", collect)
    monkeypatch.setattr(fp, "score", lambda pkg, rounds, *, data_dir: scored.extend(rounds) or {
        "ok": True, "bank_built_at": "today", "models": 89, "rounds": [analysis()]})
    run = fp.Job("custom1", fp.Target("demo/model", "demo/model", "", "chat"), 1, .75,
                 "https://api.example.com/v1", None, fp.settings(), mode="custom", api_key=key,
                 endpoint="/v1/chat/completions")
    fp.run_job(run)
    assert run.state == "done" and run.requests == 3
    assert len(seen) == 3 and all(call == (run.base, "chat", "demo/model", key, True, True) for call in seen)
    assert len(scored) == 1 and run.target.provider == ""
    assert key not in json.dumps(run.snapshot()) and run.token is None and run.api_key == ""
    assert run.mode == "custom" and run.can_retry()
    assert not any(s["can_retry"] for s in run.snapshot()["rounds"][0]["samples"])


def test_custom_models_use_v1_models_and_auth_without_leaking_key(monkeypatch, tmp_path):
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    for name in ("9R_FP_CLIENT_UA", "9R_UA_CODEX", "9R_UA_AUTO", "9R_UA_OFF", "9R_UA_SKIP", "9R_UA_MAP"):
        monkeypatch.delenv(name, raising=False)
    key = "sk-custom-fixture-secret"
    seen = []
    class Response:
        status = 200
        def read(self, size):
            return json.dumps({"data": [{"id": "demo/model"}, {"id": "demo/model"}, {"id": key}]}).encode()
    class Connection:
        def request(self, method, path, headers):
            seen.append((method, path, headers))
        def getresponse(self):
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(fp.socket, "getaddrinfo", lambda *_, **__: [(None, None, None, None, ("93.184.216.34", 443))])
    monkeypatch.setattr(fp, "_custom_connection", lambda *args: Connection())
    assert fp.custom_models("https://api.example.com/v1", "", key, "chat") == [{"id": "demo/model"}]
    assert seen[0][0:2] == ("GET", "/v1/models")
    assert seen[0][2]["Authorization"] == f"Bearer {key}"

    def models_ua():
        fp.custom_models("https://api.example.com/v1", "", key, "chat")
        return seen[-1][2].get("User-Agent")

    ua_versions.path().write_text(json.dumps({"auto": True, "codex": "0.230.1"}))
    monkeypatch.setenv("9R_UA_AUTO", "off")
    assert models_ua() == ua_versions.status()["fallback"]["codex"]
    monkeypatch.setenv("9R_UA_CODEX", "configured/1")
    assert models_ua() == "configured/1"
    monkeypatch.setenv("9R_UA_MAP", '{"https://api.example.com":{"other":"configured/2"}}')
    assert models_ua() == "configured/2"
    monkeypatch.setenv("9R_FP_CLIENT_UA", "configured/3")
    assert models_ua() == "configured/3"
    monkeypatch.setenv("9R_UA_SKIP", "https://API.example.com:443/")
    assert models_ua() is None
    monkeypatch.delenv("9R_UA_SKIP")
    monkeypatch.setenv("9R_UA_OFF", "1")
    assert models_ua() is None


# ---------------------------------------------------------------- kết luận

def test_find_id_name_normalisation():
    ids = ["gpt-6-astra", "gpt-6.3-astra", "gpt-6-luna", "openai/gpt-4o", "qwen3.8-max-0902"]
    assert fp.find_id(ids, "openai/GPT-6.3-astra:free") == "gpt-6.3-astra"
    assert fp.find_id(ids, "gpt-6.3-astra-2026-12-01") == "gpt-6.3-astra"
    assert fp.find_id(ids, "gpt-6.3-astra-latest") == "gpt-6.3-astra"
    assert fp.find_id(ids, "gpt-6.3-astra-thinking") == "gpt-6.3-astra"
    assert fp.find_id(ids, "qwen3.8-max-0902-preview") == "qwen3.8-max-0902"
    assert fp.find_id(ids, "gpt-6.3-astra-mini") is None            # hậu tố là model khác
    assert fp.find_id(ids, "gpt-6.1-sol") == "gpt-6-astra"          # ngân hàng gộp 6.1-sol vào astra
    assert fp.find_id(["gpt-6.1-sol", "gpt-6-astra"], "gpt-6.1-sol") == "gpt-6.1-sol"


@pytest.mark.parametrize("suffix", ["-uncensored", ":uncensored", ":Uncensored:free"])
def test_judge_uncensored_variant(suffix):
    base = "deepseek-v4.1-flash-1214"
    variant = base + "-uncensored"
    model = "demo/" + base + suffix
    missing = fp.judge(model, analysis(top=base, second=None))
    assert missing["verdict"] == "unlisted" and missing["named"] is None
    assert missing["top"][0]["model"] == base
    listed = fp.judge(model, analysis(top=base, second=(variant, 0.02)))
    assert listed["verdict"] == "fake" and listed["named"]["model"] == variant
    assert fp.judge(model, analysis(top=variant, second=(base, 0.02)))["verdict"] == "real"
    assert fp.judge(base + ":free", analysis(top=base, second=None))["verdict"] == "real"


def test_judge_verdicts_follow_exo_switch_rules():
    real = fp.judge("gpt-6.3-astra", analysis(top="gpt-6.3-astra", p=0.86, second=("gpt-6.2-astra", 0.13)))
    assert real["verdict"] == "real" and real["percent"] == pytest.approx(0.86)
    assert real["named"]["model"] == "gpt-6.3-astra" and real["top"][0]["model"] == "gpt-6.3-astra"

    fake = fp.judge("gpt-6.3-astra", analysis())
    assert fake["verdict"] == "fake" and fake["percent"] == pytest.approx(0.97)
    assert "khớp gpt-6-luna-name thay vì gpt-6.3-astra-name" in fake["note"] and "cùng hãng" in fake["note"]

    unsure = fp.judge("gpt-6.3-astra", analysis(p=0.61, second=("gpt-6.3-astra", 0.38)))
    assert unsure["verdict"] == "unsure"

    unlisted = fp.judge("some-unknown-model", analysis())
    assert unlisted["verdict"] == "unlisted" and unlisted["percent"] == pytest.approx(0.97)

    assert fp.judge("m", analysis(decision="not_model"))["verdict"] == "not_model"
    assert fp.judge("m", analysis(decision="unscorable", used=2))["verdict"] == "unscorable"
    assert fp.judge("gpt-6-luna", analysis(p=None))["verdict"] == "unsure"
    # vòng chỉ còn 1–2 câu trả lời: lmfpd vẫn xếp hạng (partial) nhưng không có độ tin cậy — báo gần nhất, không kết luận
    partial = fp.judge("gpt-6.3-astra", analysis(decision="partial", used=2, p=None, second=None))
    assert partial["verdict"] == "unsure" and partial["percent"] is None
    assert "2/3" in partial["note"] and "gần nhất là gpt-6-luna-name" in partial["note"]
    assert fp.judge("gpt-6.3-astra", analysis(decision="partial", used=1, p=None))["verdict"] == "unsure"
    # ngưỡng là knob: hạ xuống thì vòng "quá sát" thành kết luận
    assert fp.judge("gpt-6.3-astra", analysis(p=0.61, second=("gpt-6.3-astra", 0.38)), 0.6)["verdict"] == "fake"


def test_summarize_rounds():
    v = lambda verdict, pct=0.9: {"verdict": verdict, "percent": pct, "note": "", "named": None,  # noqa: E731
                                  "top": [{"name": "n-" + verdict}]}
    assert fp.summarize([v("fake"), v("unsure")])["verdict"] == "fake"
    assert fp.summarize([v("real", 0.8), v("real", 0.95)])["percent"] == 0.95
    mixed = fp.summarize([v("real"), v("fake")])
    assert mixed["verdict"] == "unsure" and "1 vòng khớp n-real" in mixed["note"] and "1 vòng khớp n-fake" in mixed["note"]
    assert mixed["rounds"] == {"real": 1, "fake": 1, "other": 0}
    assert fp.summarize([v("unscorable"), v("not_model")])["verdict"] == "unscorable"
    assert fp.summarize([])["verdict"] == "failed"


# ---------------------------------------------------------------- gói

def tarball(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeResponse:
    def __init__(self, data: bytes):
        self.data = io.BytesIO(data)

    def read(self, n=-1):
        return self.data.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def pin(monkeypatch, data: bytes):
    monkeypatch.setenv("9R_FP_PACKAGE_URL", "https://registry.example/lmfpd-9.9.9.tgz")
    monkeypatch.setenv("9R_FP_PACKAGE_SHA256", hashlib.sha256(data).hexdigest())


GOOD = {
    "package/package.json": b'{"name":"lmfpd","version":"9.9.9","type":"module"}',
    "package/LICENSE": b"MIT",
    **{m: b"// code " + m.encode() for m in ("package/bin/fpd-gbqws3kn.js", "package/bin/fpd-v7qh6e8w.js",
                                             "package/bin/fpd-r7exp63t.js")},
    "package/data/shared_detector.bin": b"\x00" * 64,
    "package/data/unified_bank.json": b"{}",
    "package/bin/fpd.js": b"process.exit(1)",                   # KHÔNG được chép ra
    "package/../../evil.js": b"pwned",                          # KHÔNG được chép ra
}


def test_install_package_verifies_hash_and_extracts_only_pinned_members(monkeypatch):
    data = tarball(GOOD)
    pin(monkeypatch, data)
    calls = []
    monkeypatch.setattr(fp.urllib.request, "urlopen", lambda req, timeout: calls.append(req.full_url) or FakeResponse(data))

    info = fp.install_package()
    assert info["state"] == "ready" and info["version"] == "9.9.9"
    root = fp.package_dir()
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == sorted(
        [*{rel for rel, _ in fp.MEMBERS.values()}, "ok.json"])
    assert not list(root.parent.glob("*.part")) and (root / "LICENSE").read_bytes() == b"MIT"
    assert json.loads((root / "ok.json").read_text("utf-8"))["sha256"] == hashlib.sha256(data).hexdigest()

    assert fp.install_package()["state"] == "ready" and len(calls) == 1      # lần sau không tải lại
    assert fp.package_info()["bytes"] == sum(len(v) for k, v in GOOD.items() if k in fp.MEMBERS)


def test_install_package_refuses_a_tampered_download(monkeypatch):
    data = tarball(GOOD)
    pin(monkeypatch, data)
    monkeypatch.setattr(fp.urllib.request, "urlopen", lambda req, timeout: FakeResponse(data + b"x"))
    with pytest.raises(fp.FingerprintError, match="sha256"):
        fp.install_package()
    assert fp.package_info()["state"] == "missing" and not list(fp.package_dir().glob("*"))
    assert not list(fp.package_dir().parent.glob("*.part"))


def test_install_package_enforces_member_cap(monkeypatch):
    pin(monkeypatch, tarball(GOOD))
    monkeypatch.setattr(fp.urllib.request, "urlopen", lambda req, timeout: FakeResponse(tarball(GOOD)))
    monkeypatch.setitem(fp.MEMBERS, "package/LICENSE", ("LICENSE", 2))
    with pytest.raises(fp.FingerprintError, match="trần"):
        fp.install_package()
    assert fp.package_info()["state"] == "missing"


def test_pin_validation_and_defaults(monkeypatch):
    assert fp._pin() == (fp.PACKAGE_URL, fp.PACKAGE_SHA256)
    monkeypatch.setenv("9R_FP_PACKAGE_URL", "http://evil.example/x.tgz")          # không https -> bỏ qua
    assert fp._pin()[0] == fp.PACKAGE_URL
    assert fp.settings()["threshold"] == 0.75
    monkeypatch.setenv("9R_FP_THRESHOLD", "nan")
    monkeypatch.setenv("9R_FP_MAX_ROUNDS", "99")
    assert fp.settings()["threshold"] == 0.75 and fp.settings()["max_rounds"] == 5


# ---------------------------------------------------------------- key + request

def test_pick_client_key_prefers_active_unrestricted():
    keys = [{"isActive": True, "key": "restricted", "access": {"restricted": True, "allow": []}},
            {"isActive": True, "key": "expired", "expiresAt": "2000-01-01T00:00:00Z"},
            {"isActive": False, "key": "off"},
            {"isActive": "true", "key": "truthy-string"},
            {"isActive": True, "key": "  "},
            {"isActive": True, "key": " fine ", "expiresAt": "2999-01-01T00:00:00Z"}]
    assert fp.pick_client_key(keys) == "fine"
    assert fp.pick_client_key([]) is None and fp.pick_client_key(None) is None
    assert fp.clean(f"bad key fine here\n\nnew line", "fine") == "bad key [key] here new line"
    assert fp.clean("x" * 1000) == "x" * 300


def test_request_body_matches_lmfpd_shapes():
    message = [{"role": "user", "content": "P"}]
    assert fp.request_body("responses", "m", "P") == {"model": "m", "input": message, "stream": True, "store": False}
    assert fp.request_body("chat", "m", "P") == {"model": "m", "messages": message, "stream": True,
                                                 "stream_options": {"include_usage": True}}
    assert fp.request_body("messages", "m", "P") == {"model": "m", "messages": message, "max_tokens": 8192,
                                                     "stream": True}
    assert fp.default_kind("responses") == "responses" and fp.default_kind(None, "anthropic-compatible") == "messages"
    assert fp.default_kind("chat") == "chat" and fp.default_kind(None) == "chat"


# ---------------------------------------------------------------- HTTP loopback

class Router(BaseHTTPRequestHandler):
    """Router giả: ghi lại request, trả kịch bản đã xếp theo thứ tự."""
    seen: list = []
    script: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Router.seen.append({"path": self.path, "headers": dict(self.headers), "body": json.loads(body)})
        status, payload, ctype = Router.script.pop(0)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()


@pytest.fixture()
def router():
    Router.seen, Router.script = [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Router)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


OPTS = dict(timeout_ms=5000, total_ms=10000, max_chars=100000)


def hdr(request, name):
    """Header của request đã gửi — tên header không phân biệt hoa/thường."""
    return next((v for k, v in request["headers"].items() if k.lower() == name.lower()), None)


def collect(base, kind, **kw):
    holder = fp.Sample()
    result = fp.collect(base, kind, "omniai/gpt-6.3-astra", "PROMPT", 300, holder, KEY, **OPTS, **kw)
    return holder, result


def test_collect_reads_each_stream_kind_and_sends_the_lmfpd_body(router):
    Router.script = [
        (200, sse({"type": "response.created", "response": {"model": "gpt-6.3-astra"}},
                  {"type": "response.output_text.delta", "delta": NUMBERS[:900]},
                  {"type": "response.completed", "response": {"status": "completed", "usage": {"output_tokens": 900}}}),
         "text/event-stream"),
        (200, sse({"model": "gpt-6-luna", "choices": [{"delta": {"content": NUMBERS[:900]}}]},
                  {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"total_tokens": 5}}),
         "text/event-stream; charset=utf-8"),
        (200, sse({"type": "message_start", "message": {"model": "gpt-6.3-astra"}},
                  {"type": "content_block_delta", "delta": {"type": "text_delta", "text": NUMBERS[:900]}},
                  {"type": "message_stop"}), "text/event-stream"),
    ]
    for kind in fp.KINDS:
        holder, result = collect(router, kind)
        assert result.stop == "" and holder.state == "done" and holder.error == ""
        assert len(fp.parse_numbers(holder.text)) == holder.count > 80
    assert [r["path"] for r in Router.seen] == ["/v1/responses", "/v1/chat/completions", "/v1/messages"]
    assert Router.seen[0]["body"] == {"model": "omniai/gpt-6.3-astra", "input": [{"role": "user", "content": "PROMPT"}],
                                      "stream": True, "store": False}
    assert all(hdr(r, "Authorization") == f"Bearer {KEY}" for r in Router.seen)
    assert Router.seen[1]["body"]["stream_options"] == {"include_usage": True}
    assert Router.seen[2]["body"]["max_tokens"] == 8192 and hdr(Router.seen[2], "anthropic-version")
    assert all(hdr(r, "User-Agent") is None for r in Router.seen)       # mặc định không gửi UA
    # tắt Ponytail/Caveman của router cho request fingerprint (REA Allow và Custom Prompt không tắt được theo request)
    assert all(hdr(r, fp.REWRITE_OFF_HEADER) == "off" for r in Router.seen)


def test_collect_keeps_the_router_rewrites_only_when_asked(router):
    Router.script = [(200, sse({"type": "response.output_text.delta", "delta": NUMBERS[:900]},
                               {"type": "response.completed", "response": {}}), "text/event-stream")] * 2
    collect(router, "responses", rewrite_off=False)
    assert hdr(Router.seen[0], fp.REWRITE_OFF_HEADER) is None
    collect(router, "responses")
    assert hdr(Router.seen[1], fp.REWRITE_OFF_HEADER) == "off"


def test_router_flags_reads_the_rewrite_switches(monkeypatch):
    pages = {"/api/settings": {"settings": {"reaAllowEnabled": True, "ponytailEnabled": True, "cavemanEnabled": False,
                                            "customPromptEnabled": True, "customPrompt": "x"}}}
    monkeypatch.setattr(fp, "router_get", lambda base, path, token, timeout=5.0: pages[path])
    assert fp.router_flags("http://127.0.0.1:1", "tok") == {"rea": True, "caveman": False, "ponytail": True,
                                                            "custom": True}
    pages["/api/settings"] = {"reaAllowEnabled": True}                 # bản router trả phẳng, không bọc "settings"
    assert fp.router_flags("http://127.0.0.1:1", "tok") == {"rea": True, "caveman": False, "ponytail": False,
                                                            "custom": False}

    def missing(base, path, token, timeout=5.0):
        raise KeyError(path)

    monkeypatch.setattr(fp, "router_get", missing)
    assert fp.router_flags("http://127.0.0.1:1", "tok") == {}


def test_collect_sends_client_ua_only_when_configured(router):
    Router.script = [(200, sse({"type": "response.output_text.delta", "delta": NUMBERS[:900]},
                               {"type": "response.completed", "response": {}}), "text/event-stream")]
    collect(router, "responses", client_ua="my-client/1.0")
    assert hdr(Router.seen[0], "User-Agent") == "my-client/1.0"


def test_collect_accepts_json_answer_and_keeps_truncated_stream(router):
    Router.script = [
        (200, json.dumps({"model": "gpt-6.3-astra", "choices": [{"message": {"content": NUMBERS[:900]}}]}).encode(),
         "application/json"),
        (200, sse({"type": "response.created", "response": {"model": "gpt-6.3-astra"}},
                  {"type": "response.output_text.delta", "delta": NUMBERS[:900]}, done=False), "text/event-stream"),
        (200, sse({"type": "response.failed", "response": {"error": {"message": "upstream said no"}}}), "text/event-stream"),
    ]
    holder, result = collect(router, "chat")
    assert result.stop == "" and holder.state == "done" and holder.finish == "json" and holder.reported == "gpt-6.3-astra"
    holder, result = collect(router, "responses")            # EOF trước response.completed
    assert result.stop == "" and holder.state == "done" and holder.finish == ""
    holder, result = collect(router, "responses")
    assert holder.state == "failed" and holder.error == "upstream said no" and result.stop == ""


def test_collect_maps_http_failures_and_never_leaks_the_key(router):
    Router.script = [
        (503, json.dumps({"error": {"message": "Concurrency limit exceeded for account"}}).encode(), "application/json"),
        (502, json.dumps({"error": {"message": "model guard: MODEL_MISMATCH"}}).encode(), "application/json"),
        (429, f"slow down key {KEY}".encode(), "text/plain"),
        (403, json.dumps({"error": {"message": f"client_not_allowed for {KEY}"}}).encode(), "application/json"),
        (401, b"", "application/json"),
    ]
    holder, result = collect(router, "responses")
    assert result.stop == "" and holder.state == "failed" and holder.http == 503
    assert "Concurrency limit" in holder.error
    assert collect(router, "responses")[1].stop == "guard"
    assert collect(router, "responses")[1].stop == "refused"            # 429
    holder, result = collect(router, "responses")
    assert result.stop == "refused" and KEY not in holder.error and "[key]" in holder.error
    assert collect(router, "responses")[1].stop == "refused"            # 401


def test_collect_recognises_guard_and_refusal_as_the_router_shapes_them(router):
    """Qua router thật (E2E 2026-12-26): rule Model Guard trả 502 chỉ có code; upstream 403 thành 503 + khoá model."""
    Router.script = [
        (502, json.dumps({"error": {"code": "MODEL_MISMATCH", "message": "MODEL_MISMATCH"}}).encode(),
         "application/json"),
        (502, json.dumps({"error": {"code": "MODEL_UNVERIFIED", "message": "MODEL_UNVERIFIED"}}).encode(),
         "application/json"),
        (503, json.dumps({"error": {"message": "[openai-compatible-responses-x/gpt-6.3-astra] Unavailable (reset after 1m)"}}).encode(),
         "application/json"),
        (502, json.dumps({"error": {"message": "upstream 403 client_not_allowed"}}).encode(), "application/json"),
        (503, json.dumps({"error": {"message": "Concurrency limit exceeded for account"}}).encode(), "application/json"),
    ]
    assert collect(router, "responses")[1].stop == "guard"              # rule chặn: dạng sớm
    assert collect(router, "responses")[1].stop == "guard"              # strict không có ID
    assert collect(router, "responses")[1].stop == "refused"            # router khoá model sau khi upstream từ chối
    assert collect(router, "responses")[1].stop == "refused"            # router gói lỗi upstream
    assert collect(router, "responses")[1].stop == ""                   # 503 thông thường: một mẫu hỏng, vẫn chạy tiếp


def test_refusal_survives_unreadable_error_body(monkeypatch):
    class Broken(io.BytesIO):
        def read(self, size):
            raise self.failure

    for status, failure in [(401, TimeoutError()), (402, ConnectionResetError()),
                            (403, fp.http.client.IncompleteRead(b"")), (429, OSError())]:
        response = Broken()
        response.status, response.failure = status, failure
        monkeypatch.setattr(fp, "_open", lambda *args, **kwargs: (response, response))
        holder, result = collect("http://127.0.0.1:1", "responses")
        assert result.stop == "refused" and holder.state == "failed" and holder.http == status


def test_refusal_status_in_error_object_only(router):
    Router.script = [
        (200, b'{"error":{"code":403}}', "application/json"),
        (200, b'{"response":{"error":{"status":"402"}}}', "application/json"),
        (200, sse({"type": "response.failed", "response": {"error": {"code": "429"}}}), "text/event-stream"),
        (200, sse({"type": "error", "code": 401}), "text/event-stream"),
        (200, b'{"error":{"message":"chunk 429 of 500"}}', "application/json"),
        (200, sse({"type": "response.output_text.delta", "delta": "401 402 403 429"}), "text/event-stream"),
    ]
    assert [collect(router, "responses")[1].stop for _ in range(6)] == ["refused"] * 4 + ["", ""]


def test_collect_reports_a_dead_router():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    holder, result = collect(f"http://127.0.0.1:{port}", "chat")
    assert result.stop == "" and holder.state == "failed" and holder.error.startswith(("URLError", "Connection"))


def test_collect_cancel_closes_the_stream(router):
    release = threading.Event()

    class Slow(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", "99999")
            self.end_headers()
            self.wfile.write(b'data: {"type":"response.output_text.delta","delta":"1 2 3"}\n\n')
            self.wfile.flush()
            release.wait(5)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cancel = fp.Cancel()
    threading.Timer(0.4, cancel.set).start()
    began = time.monotonic()
    try:
        holder, result = collect(f"http://127.0.0.1:{server.server_address[1]}", "responses", cancel=cancel)
    finally:
        release.set()
        server.shutdown()
        server.server_close()
    assert time.monotonic() - began < 3                              # không chờ hết timeout 5 s
    assert result.stop == "cancelled" and holder.state == "failed" and holder.error == "đã dừng"


def _server_holding_headers(seen):
    """Router giả giữ nguyên response header (như 9router khi upstream chưa có byte đầu, đo E2E 2026-12-26)."""
    release = threading.Event()

    class Hold(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append(1)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            release.wait(6)                                  # chưa gửi gì, kể cả dòng trạng thái

    server = ThreadingHTTPServer(("127.0.0.1", 0), Hold)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, release


def test_collect_cancel_while_still_waiting_for_headers():
    """Dừng phải có hiệu lực cả lúc chờ response header, và request không được gửi lại."""
    seen = []
    server, release = _server_holding_headers(seen)
    cancel = fp.Cancel()
    threading.Timer(0.4, cancel.set).start()
    began = time.monotonic()
    try:
        holder, result = collect(f"http://127.0.0.1:{server.server_address[1]}", "responses", cancel=cancel)
    finally:
        release.set()
        server.shutdown()
        server.server_close()
    assert time.monotonic() - began < 3
    assert result.stop == "cancelled" and holder.state == "failed" and holder.error == "đã dừng"
    assert seen == [1]


def test_collect_cuts_a_silent_header_wait_at_the_quiet_limit():
    seen = []
    server, release = _server_holding_headers(seen)
    began = time.monotonic()
    try:
        holder = fp.Sample()
        result = fp.collect(f"http://127.0.0.1:{server.server_address[1]}", "responses", "omniai/gpt-6.3-astra",
                            "PROMPT", 300, holder, KEY, total_ms=10000, max_chars=100000, timeout_ms=800)
    finally:
        release.set()
        server.shutdown()
        server.server_close()
    assert time.monotonic() - began < 3 and seen == [1]
    assert result.stop == "" and holder.state == "failed" and holder.error == "provider im lặng quá 0.8 s"


def test_collect_cuts_a_stalled_stream_at_the_quiet_limit(router):
    release = threading.Event()

    class Stall(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", "99999")
            self.end_headers()
            self.wfile.write(b'data: {"type":"response.output_text.delta","delta":"1 2 3"}\n\n')
            self.wfile.flush()
            release.wait(6)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Stall)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        began = time.monotonic()
        holder = fp.Sample()
        result = fp.collect(f"http://127.0.0.1:{server.server_address[1]}", "responses", "omniai/m", "P", 300,
                            holder, KEY, timeout_ms=1200, total_ms=10000, max_chars=100000)
    finally:
        release.set()
        server.shutdown()
        server.server_close()
    assert 1.0 < time.monotonic() - began < 4
    assert result.stop == "" and holder.state == "failed" and holder.error == "provider im lặng quá 1.2 s"


def test_router_get_falls_back_to_localhost_and_reports_a_down_router(monkeypatch):
    answered = []

    class Resp(FakeResponse):
        headers = {}

    def fake_open(req, timeout):
        answered.append(req.host)
        if req.host.startswith("127.0.0.1"):
            raise urllib.error.URLError("getaddrinfo failed")
        return Resp(b'{"keys": []}')

    monkeypatch.setattr(fp.urllib.request, "build_opener", lambda *h: type("O", (), {"open": staticmethod(fake_open),
                                                                                    "addheaders": []})())
    assert fp.router_get("http://127.0.0.1:20128", "/api/keys", "tok") == {"keys": []}
    assert [a.split(":")[0] for a in answered] == ["127.0.0.1", "localhost"]
    assert KEY not in json.dumps(answered)
    def dead(req, timeout):
        raise urllib.error.URLError("refused")
    monkeypatch.setattr(fp.urllib.request, "build_opener", lambda *h: type("O", (), {"open": staticmethod(dead),
                                                                                    "addheaders": []})())
    with pytest.raises(fp.FingerprintError, match="không trả lời"):
        fp.router_get("http://127.0.0.1:1", "/api/keys", "tok")
    def forbidden(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"no"))
    monkeypatch.setattr(fp.urllib.request, "build_opener", lambda *h: type("O", (), {"open": staticmethod(forbidden),
                                                                                    "addheaders": []})())
    with pytest.raises(urllib.error.HTTPError):                # router đã trả lời: nêu nguyên lỗi
        fp.router_get("http://127.0.0.1:1", "/api/keys", "bad")


def test_router_models_excludes_inactive_and_disabled(monkeypatch):
    pages = {
        "/api/providers": {"connections": [
            {"provider": "on", "isActive": False}, {"provider": "on", "isActive": True},
            {"provider": "off", "isActive": False}, {"provider": "workbuddy"},
            {"provider": "deepseek"}, {"provider": "codex"}, {"provider": "hidden"}, {"provider": "limited",
             "providerSpecificData": {"enabledModels": ["keep"]}},
        ]},
        "/api/provider-nodes": {"nodes": [
            {"id": "on", "prefix": "demo"}, {"id": "off", "prefix": "off-node"},
        ]},
        "/api/models/disabled": {"disabled": {
            "on": ["org/by-id"], "demo": ["org/by-prefix"], "hidden": ["*"],
            "ds": ["chat"], "workbuddy": ["disabled"],
        }},
        "/api/models": {"models": [
            {"provider": "off", "model": "hidden"},
            {"provider": "missing", "model": "x", "fullModel": "missing/x"},
            {"provider": "on", "model": "org/by-prefix"},
            {"provider": "demo", "model": "org/by-id"},
            {"provider": "on", "model": "org/keep"},
            {"provider": "hidden", "model": "any", "fullModel": "hidden/any"},
            {"provider": "deepseek", "model": "chat", "fullModel": "deepseek/chat", "routedModel": "ds/chat"},
            {"provider": "wb", "model": "disabled", "fullModel": "wb/disabled"},
            {"provider": "wb", "model": "keep", "fullModel": "wb/keep"},
            {"provider": "cx", "model": "custom", "fullModel": "cx/custom"},
            {"provider": "limited", "model": "other", "fullModel": "limited/other"},
            {"provider": "limited", "model": "keep", "fullModel": "limited/keep"},
        ]},
    }
    monkeypatch.setattr(fp, "router_get", lambda base, path, token, timeout: pages[path])
    assert [m["full"] for m in fp.router_models("", None)] == [
        "demo/org/keep", "wb/keep", "cx/custom", "limited/keep"]
    pages["/api/providers"]["connections"].clear()
    assert fp.router_models("", None) == []


def test_router_models_and_guard_notes(monkeypatch):
    pages = {
        "/api/providers": {"connections": [{"provider": p} for p in
            ("openai-compatible-responses-ae53", "anthropic-compatible-3c5f", "openai", "workbuddy")]},
        "/api/models/disabled": {"disabled": {}},
        "/api/provider-nodes": {"nodes": [
            {"id": "openai-compatible-responses-ae53", "name": "OmniAI", "prefix": "omniai", "type": "openai-compatible", "apiType": "responses"},
            {"id": "anthropic-compatible-3c5f", "name": "AgentRouter DS", "prefix": "agsds", "type": "anthropic-compatible", "apiType": None}]},
        "/api/models": {"models": [
            {"model": "gpt-4o", "provider": "openai", "fullModel": "openai/gpt-4o"},      # tích hợp: xếp sau
            {"model": "gpt-6.3-astra", "provider": "openai-compatible-responses-ae53", "fullModel": "x/gpt-6.3-astra"},
            {"model": "claude-opus-5", "provider": "anthropic-compatible-3c5f"},
            {"model": "kimi-k3.2-flash", "provider": "wb", "fullModel": "wb/kimi-k3.2-flash"},
            {"provider": "wb"}]},
        "/api/translator/console-logs": {"logs": [
            {"line": "noise"}, {"line": "[MODEL-GUARD] p-old gpt-6.3-astra MODEL_MISMATCH gpt-5.6-luna"},
            {"line": "[MODEL-GUARD] openai-compatible-responses-ae53 gpt-6.3-astra MODEL_UNVERIFIED no id"},
            {"line": "[MODEL-GUARD] openai-compatible-responses-ae53 gpt-6.1-sol MODEL_MISMATCH gpt-6-luna"}]},
    }
    monkeypatch.setattr(fp, "router_get", lambda base, path, token, timeout=5.0: pages[path])
    models = fp.router_models("http://127.0.0.1:20128", "tok")
    # model của node compatible (khớp theo id hoặc prefix) đứng trước model của provider tích hợp — ô chọn
    # chỉ vẽ 400 mục đầu; `openai` và `wb` không có node nên xếp sau, giữ thứ tự router trả.
    assert [m["full"] for m in models] == ["omniai/gpt-6.3-astra", "agsds/claude-opus-5",
                                            "openai/gpt-4o", "wb/kimi-k3.2-flash"]
    by_full = {m["full"]: m for m in models}
    assert by_full["omniai/gpt-6.3-astra"] == {"full": "omniai/gpt-6.3-astra", "upstream": "gpt-6.3-astra",
                                               "provider": "openai-compatible-responses-ae53", "node": "OmniAI",
                                               "kind": "responses"}
    assert by_full["agsds/claude-opus-5"]["kind"] == "messages"
    assert by_full["wb/kimi-k3.2-flash"] == {"full": "wb/kimi-k3.2-flash", "upstream": "kimi-k3.2-flash",
                                             "provider": "", "node": "wb", "kind": "chat"}
    # dòng mới nhất của model: UNVERIFIED không có ID upstream khai
    assert fp.guard_notes("http://127.0.0.1:20128", "tok", "gpt-6.3-astra") == {
        "provider": "openai-compatible-responses-ae53", "reason": "MODEL_UNVERIFIED", "served": ""}
    assert fp.guard_notes("http://127.0.0.1:20128", "tok", "GPT-6.1-Sol") == {
        "provider": "openai-compatible-responses-ae53", "reason": "MODEL_MISMATCH", "served": "gpt-6-luna"}
    assert fp.guard_notes("http://127.0.0.1:20128", "tok", "other-model") == {}


# ---------------------------------------------------------------- job

def wire_job(monkeypatch, answers, ring=None, settings=None):
    """Thay mọi phần ra mạng của run_job: gói giả, router giả, node giả, không chờ giữa hai lần gửi."""
    monkeypatch.setattr(fp, "RETRY_PAUSE_S", 0.0)
    monkeypatch.setattr(fp, "install_package", lambda cancel=None, log=None: {"state": "ready", "dir": "pkg",
                                                                             "version": "9.9.9"})
    pages = {"/api/keys": {"keys": [{"isActive": True, "key": KEY}]},
             "/api/translator/console-logs": {"logs": [{"line": ln} for ln in (ring or [])]},
             "/api/provider-nodes": {"nodes": []},
             "/api/settings": {"settings": {"reaAllowEnabled": False, "ponytailEnabled": False,
                                            "customPromptEnabled": False, **(settings or {})}}}
    monkeypatch.setattr(fp, "router_get", lambda base, path, token, timeout=5.0: pages[path])
    scored = []

    def fake_score(pkg_dir, rounds, *, data_dir):
        scored.extend(rounds)
        return {"ok": True, "bank_built_at": "2026-12-22", "models": 89, "rerank": True,
                "rounds": [answers.pop(0) if answers else {"ok": False, "error": "hết kịch bản"} for _ in rounds]}
    monkeypatch.setattr(fp, "score", fake_score)
    return scored


def job(base="http://127.0.0.1:1", kind="responses", rounds=1, provider=""):
    return fp.Job("j1", fp.Target("omniai/gpt-6.3-astra", "gpt-6.3-astra", provider, kind), rounds, 0.75,
                  base, "tok", fp.settings())


def test_run_job_scores_three_answers_per_round_through_the_router(router, monkeypatch):
    Router.script = [(200, sse({"type": "response.output_text.delta", "delta": NUMBERS[:1500]},
                               {"type": "response.completed", "response": {"model": "gpt-6-luna"}}), "text/event-stream")] * 6
    scored = wire_job(monkeypatch, [analysis(), analysis()])
    run = job(router, rounds=2)
    fp.run_job(run)
    assert run.state == "done" and run.error == "" and len(Router.seen) == 6
    assert run.flags == {"rea": False, "caveman": False, "ponytail": False, "custom": False}
    assert all(hdr(req, fp.REWRITE_OFF_HEADER) == "off" for req in Router.seen)
    assert "lmfpd" not in run.verdict["note"] and "Custom Prompt" not in run.verdict["note"]
    assert len(scored) == 2 and all(len(r) == 3 and all(t for t, _ in r) for r in scored)
    prompts = [req["body"]["input"][0]["content"] for req in Router.seen]
    assert len(set(prompts)) == 6                                     # 6 challenge, không prompt trùng
    assert all(hdr(req, "Authorization") == f"Bearer {KEY}" for req in Router.seen)
    assert KEY not in json.dumps(run.snapshot())
    snap = run.snapshot()
    assert snap["verdict"]["verdict"] == "fake" and snap["verdict"]["rounds"] == {"real": 0, "fake": 2, "other": 0}
    assert snap["bank"]["models"] == 89 and snap["rounds"][1]["verdict"]["verdict"] == "fake"
    assert all(s["state"] == "done" and s["ms"] >= 0 and s["preview"] for s in snap["rounds"][0]["samples"])


def test_guard_mismatch_stops_without_a_fingerprint_score(router, monkeypatch):
    Router.script = [(502, json.dumps({"error": {"message": "[502]: model guard: MODEL_MISMATCH"}}).encode(),
                      "application/json")] * 3
    scored = wire_job(monkeypatch, [], ring=["[MODEL-GUARD] openai-compatible-responses-ae53 gpt-6.3-astra MODEL_MISMATCH gpt-6-luna"])
    run = job(router, provider="openai-compatible-responses-ae53")
    fp.run_job(run)
    assert run.state == "done" and len(Router.seen) == 1          # dừng ngay, không gửi mẫu tiếp
    assert run.guard["served"] == "gpt-6-luna" and run.guard["provider"] == "openai-compatible-responses-ae53"
    assert run.verdict["verdict"] == "blocked" and run.verdict["percent"] is None
    assert run.verdict["source"] == "guard"
    assert not scored and not run.verdict["top"] and not run.verdict.get("by_id")
    assert "Model Guard" in run.error and "gpt-6-luna" in run.error


def test_run_job_explains_a_rule_block_and_a_strict_block(router, monkeypatch):
    early = (502, json.dumps({"error": {"code": "MODEL_MISMATCH", "message": "MODEL_MISMATCH"}}).encode(),
             "application/json")
    Router.script = [early] * 3
    wire_job(monkeypatch, [], ring=["[MODEL-GUARD] p-1 gpt-6.3-astra MODEL_MISMATCH gpt-6.3-astra"])
    run = job(router, provider="p-1")
    fp.run_job(run)
    assert len(Router.seen) == 1 and run.verdict["verdict"] == "blocked"      # dừng ở request đầu tiên
    assert "Model Guard đang chặn p-1/gpt-6.3-astra bằng rule" in run.error

    Router.seen.clear()
    Router.script = [(502, json.dumps({"error": {"code": "MODEL_UNVERIFIED", "message": "MODEL_UNVERIFIED"}}).encode(),
                      "application/json")] * 3
    wire_job(monkeypatch, [], ring=["[MODEL-GUARD] p-1 gpt-6.3-astra MODEL_UNVERIFIED NO_MODEL_ID"])
    run = job(router, provider="p-1")
    fp.run_job(run)
    assert len(Router.seen) == 1 and run.verdict["verdict"] == "blocked" and "strict" in run.error

    Router.seen.clear()
    Router.script = [early] * 3
    wire_job(monkeypatch, [], ring=[])                                         # log chưa kịp có dòng guard
    run = job(router, provider="p-1")
    fp.run_job(run)
    assert len(Router.seen) == 1 and run.verdict["verdict"] == "blocked" and "chưa ghi ID" in run.error


def test_run_job_refusal_stops_the_whole_run_without_retry(router, monkeypatch):
    Router.script = [(403, json.dumps({"error": {"message": f"client_not_allowed {KEY}"}}).encode(),
                      "application/json")] * 3
    wire_job(monkeypatch, [])
    run = job(router)
    fp.run_job(run)
    assert len(Router.seen) == 1 and run.state == "done"
    assert run.verdict["verdict"] == "blocked" and "không thử lại với danh tính khác" in run.verdict["note"]
    assert KEY not in json.dumps(run.snapshot())


FULL = [(200, sse({"type": "response.output_text.delta", "delta": NUMBERS[:1500]},
                  {"type": "response.completed", "response": {}}), "text/event-stream")]
SHORT = [(200, sse({"type": "response.output_text.delta", "delta": "1 2 3"},
                   {"type": "response.completed", "response": {}}), "text/event-stream")]


def test_run_job_reports_a_partial_round_as_unsure(router, monkeypatch):
    """Mẫu thứ 3 hỏng, không gửi lại: lmfpd xếp hạng một phần với 2 câu trả lời — unsure kèm tên gần nhất,
    không có độ tin cậy; vòng không có câu trả lời nào là unscorable."""
    monkeypatch.setenv("9R_FP_RETRIES", "0")                                   # tắt gửi lại: đúng 3 request
    Router.script = SHORT + [(503, b'{"error":{"message":"busy"}}', "application/json")] + FULL
    partial = {"ok": True, "decision": "partial", "used_outputs": 2,
               "ranked": [{"model": "gpt-6-astra", "name": "gpt-6-astra/6.1-sol", "family": "GPT", "p": None},
                          {"model": "gpt-6.3-astra", "name": "gpt-6.3-astra", "family": "GPT", "p": None}]}
    scored = wire_job(monkeypatch, [partial])
    run = job(router)
    fp.run_job(run)
    assert run.state == "done" and len(Router.seen) == 3 and run.retried == 0
    assert [s.state for s in run.rounds[0]["samples"]] == ["done", "failed", "done"]
    assert run.verdict["verdict"] == "unsure" and run.verdict["percent"] is None
    assert "Chỉ dùng được 2/3 câu trả lời — gần nhất là gpt-6-astra/6.1-sol" in run.verdict["note"]
    assert run.verdict["top"][0]["model"] == "gpt-6-astra"
    assert len(scored[0]) == 3 and scored[0][1] == ("", run.rounds[0]["samples"][1].expected_count)

    Router.seen.clear()
    Router.script = [(503, b'{"error":{"message":"busy"}}', "application/json")] * 3
    wire_job(monkeypatch, [{"ok": True, "decision": "unscorable", "used_outputs": 0, "ranked": []}])
    run = job(router)
    fp.run_job(run)
    assert run.verdict["verdict"] == "unscorable" and "0/3" in run.verdict["note"]


def test_run_job_resends_a_transient_failure_once_with_the_same_challenge(router, monkeypatch):
    """OmniAI thật trả 503 kèm '[429] gateway_queue_full … (reset after 2s)' ở mẫu thứ 3 (2026-12-26):
    lỗi tạm thời thì gửi lại đúng challenge đó, một lần; 4xx (request sai) thì không gửi lại."""
    busy = (503, json.dumps({"error": {"message": "[node/gpt-6.3-astra] [429]: {\"error\":{\"code\":"
                                              "\"gateway_queue_full\",\"type\":\"rate_limit_error\"}} (reset after 2s)"}}).encode(),
            "application/json")
    Router.script = SHORT + [busy] + FULL + [(400, b'{"error":{"message":"bad request"}}', "application/json")]
    pauses = []
    monkeypatch.setattr(fp, "_pause", lambda cancel, hint: pauses.append(hint))
    scored = wire_job(monkeypatch, [analysis()])
    run = job(router)
    fp.run_job(run)
    assert len(Router.seen) == 4 and run.requests == 4 and run.retried == 1
    assert Router.seen[2]["body"] == Router.seen[1]["body"]                      # cùng challenge, cùng key
    assert hdr(Router.seen[2], "Authorization") == hdr(Router.seen[1], "Authorization")
    assert len(pauses) == 1 and "reset after 2s" in pauses[0]
    samples = run.rounds[0]["samples"]
    assert [(s.state, s.attempts) for s in samples] == [("done", 1), ("done", 2), ("failed", 1)]
    assert samples[1].error == "" and samples[1].count >= 200                   # xóa lỗi của lần 1
    assert len(scored[0]) == 3 and scored[0][0][0] and scored[0][1][0] and scored[0][2][0] == ""
    assert "1 request gặp lỗi tạm thời đã được gửi lại — tổng cộng 4 request" in run.verdict["note"]
    assert KEY not in json.dumps(run.snapshot())


def test_run_job_cancel_during_retry_keeps_last_failure(monkeypatch):
    def busy(base, kind, model, prompt, expected_count, holder, key, **kwargs):
        holder.state, holder.http, holder.error = "failed", 503, "busy"
        return fp.SampleResult()

    wire_job(monkeypatch, [])
    monkeypatch.setattr(fp, "collect", busy)
    monkeypatch.setattr(fp, "_pause", lambda cancel, hint: cancel.set())
    run = job()
    fp.run_job(run)
    sample = run.snapshot()["rounds"][0]["samples"][0]
    assert run.verdict["verdict"] == "cancelled"
    assert (run.requests, run.retried, sample["attempts"]) == (1, 0, 1)
    assert (sample["http"], sample["error"]) == (503, "busy")


def test_run_job_retry_knob_bounds_the_resends(router, monkeypatch):
    """Mọi request đều hỏng tạm thời: mỗi mẫu tốn 1 + retries request rồi thôi; mặc định là 1, trần là 3,
    giá trị ngoài trần (99) về mặc định."""
    busy = [(503, b'{"error":{"message":"busy"}}', "application/json")] * 20
    for env, per_sample in (("1", 2), ("3", 4), ("99", 2), ("0", 1)):
        Router.seen.clear()
        Router.script = list(busy)
        wire_job(monkeypatch, [{"ok": True, "decision": "unscorable", "used_outputs": 0, "ranked": []}])
        if env != "1":
            monkeypatch.setenv("9R_FP_RETRIES", env)
        else:
            monkeypatch.delenv("9R_FP_RETRIES", raising=False)
        run = job(router)
        fp.run_job(run)
        assert len(Router.seen) == 3 * per_sample and run.verdict["verdict"] == "unscorable"
        assert [s.attempts for s in run.rounds[0]["samples"]] == [per_sample] * 3
        assert KEY not in json.dumps(run.snapshot())


def test_transient_and_retry_wait_rules():
    def holder(state="failed", http=None, text="", error=""):
        return fp.Sample(state=state, http=http, text=text, error=error)

    assert fp._transient(holder(http=503, error="busy"))                      # 5xx của router/provider
    assert fp._transient(holder(http=408, error="timeout"))
    assert fp._transient(holder(error="provider im lặng quá 150 s"))          # không có HTTP: đứt kết nối, im lặng
    assert fp._transient(holder(error="model trả lời rỗng"))
    assert not fp._transient(holder(http=400, error="bad request"))           # request sai: gửi lại cũng vậy
    assert not fp._transient(holder(http=404, error="model not found"))
    assert not fp._transient(holder(state="done", text="1 2 3"))
    assert not fp._transient(holder(text="1 2", error="response.failed"))     # đã có chữ: giữ phần đã có
    assert not fp._transient(holder(error="max_output_tokens"))               # hết token, quá dài, sai dạng
    assert not fp._transient(holder(error="câu trả lời dài hơn 100000 ký tự"))
    assert not fp._transient(holder(error="phản hồi không đúng định dạng"))
    assert fp._retry_wait("… (reset after 2s)") == 2.0 and fp._retry_wait("… reset after 0s") == 1.0
    assert fp._retry_wait("… (reset after 30s)") == 30.0                  # router khoá model 30 s: chờ đủ
    assert fp._retry_wait("… reset after 600s") == fp.RETRY_PAUSE_MAX_S
    assert fp._retry_wait("") == fp.RETRY_PAUSE_S
    cancel = fp.Cancel()
    cancel.set()
    with pytest.raises(fp.Cancelled):                                          # bấm dừng trong lúc chờ
        fp._pause(cancel, "reset after 60s")


def test_run_job_notes_when_the_request_cannot_match_the_reference(router, monkeypatch):
    """REA Allow và Custom Prompt của router không tắt được theo request — ghi chú; giữ Ponytail là lựa chọn."""
    Router.script = [(200, sse({"type": "response.output_text.delta", "delta": NUMBERS[:1500]},
                               {"type": "response.completed", "response": {}}), "text/event-stream")] * 6
    wire_job(monkeypatch, [analysis()], settings={"customPromptEnabled": True, "reaAllowEnabled": True})
    run = job(router)
    fp.run_job(run)
    assert run.state == "done" and run.flags == {"rea": True, "caveman": False, "ponytail": False, "custom": True}
    assert hdr(Router.seen[0], fp.REWRITE_OFF_HEADER) == "off"            # vẫn tắt được Ponytail/Caveman
    assert "REA Allow và Custom Prompt" in run.verdict["note"] and "khác dạng tham chiếu của lmfpd" in run.verdict["note"]

    wire_job(monkeypatch, [analysis()], settings={"ponytailEnabled": True})
    monkeypatch.setenv("9R_FP_KEEP_REWRITE", "1")
    run = job(router)
    fp.run_job(run)
    assert run.state == "done" and hdr(Router.seen[3], fp.REWRITE_OFF_HEADER) is None
    assert "Ponytail" in run.verdict["note"] and "9R_FP_KEEP_REWRITE" in run.verdict["note"]
    assert "REA Allow" not in run.verdict["note"]


def test_run_job_needs_a_usable_key_and_node(monkeypatch):
    monkeypatch.setattr(fp, "install_package", lambda cancel=None, log=None: {"state": "ready", "dir": "pkg"})
    monkeypatch.setattr(fp, "router_get", lambda base, path, token, timeout=5.0: {"keys": [{"isActive": False, "key": "x"}]})
    run = job("http://127.0.0.1:1")
    fp.run_job(run)
    assert run.state == "failed" and run.verdict["verdict"] == "failed" and "key client" in run.error


def test_jobs_allow_one_run_at_a_time_and_can_be_stopped(monkeypatch):
    monkeypatch.setattr(fp, "run_job", lambda job: None)             # lượt chạy thật tự set finished
    jobs = fp.Jobs(keep=2)
    first = jobs.start(base="http://127.0.0.1:1", token=None, target=fp.Target("a/b", "b"), rounds=99)
    assert len(first.rounds) == 5 and first.threshold == 0.75            # kẹp theo max_rounds
    with pytest.raises(fp.FingerprintError, match="đang có một lượt"):
        jobs.start(base="http://127.0.0.1:1", token=None, target=fp.Target("a/c", "c"), rounds=1)
    first.finished = time.time()
    assert jobs.current() is None
    second = jobs.start(base="http://127.0.0.1:1", token=None, target=fp.Target("a/c", "c"), rounds=2,
                        threshold=0.9, config={**fp.settings(), "max_rounds": 1})
    assert len(second.rounds) == 1 and second.threshold == 0.9
    assert jobs.cancel(second.id) is second and second.cancel.event.is_set()
    second.finished = time.time()
    for i in range(4):
        job = jobs.start(base="http://127.0.0.1:1", token=None, target=fp.Target("a/x", "x"), rounds=1)
        job.finished = time.time()
    assert len(jobs._jobs) == 2 and jobs.get("nope") is None             # chỉ giữ `keep` lượt gần nhất


def wait_for_job(run):
    deadline = time.monotonic() + 3
    while run.live() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert run.state == "done" and not run.live()
    return run.snapshot()


@pytest.mark.parametrize("status", [503, 403])
def test_custom_retry_only_failed_sample_with_fresh_key(monkeypatch, status, tmp_path):
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    for name in ("9R_FP_CLIENT_UA", "9R_UA_CODEX", "9R_UA_AUTO", "9R_UA_OFF", "9R_UA_SKIP", "9R_UA_MAP"):
        monkeypatch.delenv(name, raising=False)
    scored = wire_job(monkeypatch, [analysis(decision="partial", used=2), analysis(), analysis()])
    monkeypatch.setattr(fp, "router_get", lambda *a, **kw: pytest.fail("unexpected router call"))
    seen, agents = [], []
    def respond(base, path, body, headers, *args, custom):
        agents.append(headers.get("User-Agent"))
        seen.append((base, json.loads(body)["model"], headers["Authorization"], custom))
        answer = {"choices": [{"message": {"content": str(len(seen)) + " " + NUMBERS}}]}
        resp = io.BytesIO(b"busy" if len(seen) == 2 else json.dumps(answer).encode())
        resp.status = status if len(seen) == 2 else 200
        resp.headers = {"Content-Type": "application/json"}
        return io.BytesIO(), resp
    monkeypatch.setattr(fp, "_open", respond)
    jobs = fp.Jobs()
    endpoint = "/private/chat/completions"
    base = "https://api.example.com" + endpoint
    target = fp.Target("demo/model", "demo/model", "", "chat")
    first = jobs.start(base=base, token=None, target=target, rounds=1, mode="custom",
                       endpoint=endpoint, api_key=KEY, config={**fp.settings(), "retries": 2})
    snap = wait_for_job(first)
    assert agents == [ua_versions.status()["fallback"]["codex"]] * len(seen)
    assert not first.api_key and not first.retried
    assert snap["rounds"][0]["samples"][1]["http"] == status
    fresh = KEY[::-1]
    options = dict(token=None, api_key=fresh, destination=first.base, kind=first.kind)
    if status == 403:
        assert not snap["can_retry"] and snap["verdict"]["verdict"] == "blocked"
        with pytest.raises(fp.FingerprintError):
            jobs.retry(first.id, 0, 1, "", **options)
        assert len(seen) == 2
        return
    assert [s["can_retry"] for s in snap["rounds"][0]["samples"]] == [False, True, False]
    for index, override in [(None, {"api_key": ""}), (0, {}), (1, {"api_key": ""}),
                            (1, {"destination": base + "/other"}), (1, {"kind": "responses"})]:
        with pytest.raises(fp.FingerprintError):
            jobs.retry(first.id, 0, index, "", **{**options, **override})
    ua_versions.path().write_text(json.dumps({"auto": True, "codex": "0.230.1"}))
    second = jobs.retry(first.id, 0, 1, "", **options)
    info = wait_for_job(second)
    assert agents[-1] == ua_versions.ua_for("codex", "0.230.1")
    assert second.target == target and second.kind == "chat" and second.endpoint == endpoint
    assert not second.api_key and second.token is None and info["requests"] == 1 and info["can_retry"]
    assert seen == [(base, target.model, f"Bearer {key}", True) for key in (KEY, KEY, KEY, fresh)]
    assert all(value not in json.dumps(info) for value in (fresh, KEY, endpoint, base))
    assert scored[0][::2] == scored[1][::2] and not scored[0][1][0] and scored[1][1][0]
    third = jobs.retry(second.id, 0, None, "", **options)
    assert wait_for_job(third)["requests"] == 3
    assert len(seen) == 7 and seen[-3:] == [seen[3]] * 3
    assert agents[-3:] == [agents[3]] * 3
    assert not third.api_key and not third.retried


def test_retry_replaces_only_selected_answers_and_rescores_one_round(router, monkeypatch):
    partial = dict(analysis(decision="partial", p=None, used=2),
                   diagnostics=[{"index": i, "accepted": i != 1} for i in (2, 0, 1)])
    scored = wire_job(monkeypatch, [analysis(), partial, partial, analysis(), analysis()],
                      settings={"reaAllowEnabled": True})
    monkeypatch.setattr(fp, "load_languages", lambda: LANGS)
    Router.script = FULL * 4 + SHORT + FULL + [(503, b"busy", "text/plain")] + FULL * 4
    jobs = fp.Jobs()
    target = fp.Target("demo/m", "m", "p", "responses")
    first = jobs.start(base=router, token="old", target=target, rounds=2, threshold=0.86)
    snap = wait_for_job(first)
    assert snap["can_retry"] and "REA Allow" not in snap["verdict"]["summary"]
    samples = snap["rounds"][1]["samples"]
    assert [s["accepted"] for s in samples] == [True, False, True]
    assert [s["can_retry"] for s in samples] == [False, True, False]
    language = "en" if samples[1]["lang"] == "ja" else "ja"
    checked = []
    models = []
    def catalog(base, token):
        checked.append((base, token))
        return models
    monkeypatch.setattr(fp, "router_models", catalog)
    for args in [(-1, 1, ""), (2, None, ""), (1, -1, ""), (1, 3, ""), (1, 0, ""),
                 (1, True, ""), (1, 1, "bad"), (1, None, "ja")]:
        with pytest.raises(fp.FingerprintError):
            jobs.retry(first.id, *args, "new")
    assert not checked
    with pytest.raises(fp.FingerprintError):
        jobs.retry(first.id, 1, 1, language, "new")
    assert jobs.last() is first and len(Router.seen) == 6
    models.append({"full": "demo/m", "upstream": "m", "provider": "p"})
    second = jobs.retry(first.id, 1, 1, language, "new")
    info = wait_for_job(second)
    assert checked == [(router, "new")] * 2
    assert second.id != first.id and second.token == "new" and second.threshold == 0.86
    assert info["requests"] == 1 and not info["retried"] and len(Router.seen) == 7
    assert info["rounds"][0] == snap["rounds"][0]
    failed = info["rounds"][1]["samples"][1]
    assert failed["lang"] == language and failed["accepted"] is False and failed["can_retry"]
    prompt = Router.seen[-1]["body"]["input"][0]["content"]
    assert LANGS[language]["rules"] in prompt and str(samples[1]["expected_count"]) in prompt
    assert scored[2] == [scored[1][0], ("", samples[1]["expected_count"]), scored[1][2]]
    assert not first.snapshot()["can_retry"] and first.rounds[1]["samples"][1].text == "1 2 3"
    with pytest.raises(fp.FingerprintError):
        jobs.retry(first.id, 1, None, "", "new")
    third = jobs.retry(second.id, 1, 1, "", "new")
    assert wait_for_job(third)["rounds"][1]["samples"][1]["lang"] == language
    assert scored[3][1][0] and len(Router.seen) == 8
    fourth = jobs.retry(third.id, 0, None, "", "new")
    result = wait_for_job(fourth)
    assert result["requests"] == 3 and len(Router.seen) == 11 and len(scored) == 5
    assert result["rounds"][1] == third.snapshot()["rounds"][1]
    assert len({s.expected_count for r in fourth.rounds for s in r["samples"]}) == 6
    assert KEY not in json.dumps(result)


def test_retry_stops_on_guard_and_wrapped_refusals(router, monkeypatch):
    wire_job(monkeypatch, [analysis()] * 8)
    jobs = fp.Jobs()
    target = fp.Target("demo/m", "m", "p", "responses")
    monkeypatch.setattr(fp, "router_models", lambda *_: [{"full": "demo/m", "upstream": "m", "provider": "p"}])
    blocked = (400, b'{"error":{"code":"content_blocked"}}', "application/json")
    for status, body, mime in [
        (400, b'{"error":{"code":"client_not_allowed"}}', "application/json"),
        (200, b'{"error":{"message":"denied","code":"client_not_allowed"}}', "application/json"),
        (200, sse({"type":"response.failed","response":{"error":{"code":"client_not_allowed"}}}), "text/event-stream"),
        (200, sse({"error":{"code":"MODEL_UNVERIFIED"}}), "text/event-stream"),
        (429, b"busy", "text/plain"),
    ]:
        Router.script = [blocked] + FULL * 2 + [(status, body, mime)] + FULL * 2
        run = jobs.start(base=router, token="old", target=target, rounds=1)
        assert wait_for_job(run)["rounds"][0]["samples"][0]["can_retry"]
        stop = jobs.retry(run.id, 0, None, "", "new")
        snap = wait_for_job(stop)
        assert stop.requests == 1 and not snap["can_retry"] and snap["verdict"]["verdict"] == "blocked"
        with pytest.raises(fp.FingerprintError):
            jobs.retry(stop.id, 0, None, "", "new")


def test_retry_rejects_cancelled_and_concurrent_runs(router, monkeypatch):
    jobs = fp.Jobs()
    target = fp.Target("demo/m", "m", "p", "responses")
    wire_job(monkeypatch, [analysis()])
    Router.script = FULL * 3
    first = jobs.start(base=router, token="old", target=target, rounds=1)
    assert wait_for_job(first)["can_retry"]

    def changed_during_check(base, token):
        second = jobs.start(base=router, token=token, target=target, rounds=1)
        with pytest.raises(fp.FingerprintError):
            jobs.retry(second.id, 0, None, "", token)
        jobs.cancel(second.id)
        return [{"full": "demo/m", "upstream": "m", "provider": "p"}]

    resume = threading.Event()
    monkeypatch.setattr(fp, "install_package", lambda cancel: resume.wait(3) and {"dir": "pkg"})
    monkeypatch.setattr(fp, "router_models", changed_during_check)
    try:
        with pytest.raises(fp.FingerprintError):
            jobs.retry(first.id, 0, None, "", "new")
    finally:
        resume.set()
    cancelled = jobs.last()
    snap = wait_for_job(cancelled)
    assert snap["verdict"]["verdict"] == "cancelled" and not snap["can_retry"]
    with pytest.raises(fp.FingerprintError):
        jobs.retry(cancelled.id, 0, None, "", "new")
    assert len(Router.seen) == 3


def test_score_refuses_when_node_is_missing(monkeypatch):
    monkeypatch.setattr(app_paths, "which_on_path", lambda name: None)
    with pytest.raises(fp.FingerprintError, match="node"):
        fp.score("pkg", [[("1 2 3", 3)] * 3])


@pytest.mark.parametrize("status", [401, 402, 403, 429])
@pytest.mark.parametrize("field", ["code", "status", "statusCode", "status_code"])
def test_collect_stops_on_numeric_refusal_wrapped_in_http_503(router, status, field):
    body = json.dumps({"error": {field: status, "message": "denied"}}).encode()
    Router.script = [(503, body, "application/json")]
    holder, result = collect(router, "responses")
    assert holder.state == "failed" and holder.http == 503
    assert result.stop == "refused" and len(Router.seen) == 1


@pytest.mark.parametrize("body", [b"temporary failure for item 403", b'{"error":{"message":"item 403 failed"}}'])
def test_collect_does_not_treat_numbers_in_error_text_as_refusal(router, body):
    Router.script = [(503, body, "application/json")]
    holder, result = collect(router, "responses")
    assert holder.state == "failed" and holder.http == 503 and not result.stop


def test_collect_reads_messages_json_text_blocks_and_model(router):
    value = {"model": "upstream-model", "content": [
        {"type": "thinking", "thinking": "private"}, {"type": "text", "text": "1 2 "},
        {"type": "tool_use", "name": "ignored"}, {"type": "text", "text": "3"}, None]}
    Router.script = [(200, json.dumps(value).encode(), "application/json")]
    holder, result = collect(router, "messages")
    assert holder.state == "done" and holder.text == "1 2 3" and holder.count == 3
    assert holder.reported == "upstream-model" and holder.finish == "json" and not result.stop


def test_collect_messages_json_error_still_stops_before_reading_text(router):
    value = {"error": {"status": 403, "message": "denied"}, "content": [{"type": "text", "text": "1 2 3"}]}
    Router.script = [(200, json.dumps(value).encode(), "application/json")]
    holder, result = collect(router, "messages")
    assert holder.state == "failed" and holder.error == "denied" and not holder.text
    assert result.stop == "refused"
