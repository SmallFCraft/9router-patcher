"""Web UI tests: TestClient with engine + probes + updater faked — no build, network, npm."""
import json
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient

import app_paths
import engine
import main

REAL_PATCHES = engine.load_patches()
OWN = f"http://{main.HOST}:{main.PORT}"          # the only origin the guard may accept
EVIL = f"http://evil.example:{main.PORT}"        # DNS-rebinding page, resolves to 127.0.0.1


def boom(*a, **k):
    raise OSError("hermetic test: no network")


def _state(p, state):
    applied = ["f0.js"] if state in ("applied", "partial") else []
    clean = ["f1.js"] if state in ("clean", "partial") else []
    return engine.PatchState(patch=p, state=state, applied_files=applied, clean_files=clean)


@pytest.fixture()
def web(monkeypatch, tmp_path):
    """Hermetic app: engine faked, every socket/urllib call raises, updater is a stub."""
    rec = {"apply": [], "revert": [], "locks": [], "steps": [], "router": []}
    monkeypatch.setattr(engine, "build_dir", lambda: Path("D:/hermetic/build"))
    monkeypatch.setattr(engine, "load_patches", lambda: REAL_PATCHES)
    # Mixed by default: p1 clean, phần còn lại applied — toolbar render cả Apply tất cả
    # lẫn Revert tất cả, nên guard 409 của route không chặn oan các test apply/revert.
    monkeypatch.setattr(engine, "scan",
                        lambda build, patches, **kw: [_state(p, "clean" if i == 0 else "applied")
                                                      for i, p in enumerate(patches)])
    monkeypatch.setattr(engine, "apply",
                        lambda *a, **k: rec["apply"].append((a, k)) or [])
    monkeypatch.setattr(engine, "revert",
                        lambda *a, **k: rec["revert"].append((a, k)) or [])
    monkeypatch.setattr(main.socket, "create_connection", boom)
    monkeypatch.setattr(main.urllib.request, "urlopen", boom)
    monkeypatch.setattr(main, "updater", SimpleNamespace(
        current_version=lambda: "0.5.65",
        latest_version=lambda: "0.5.65",
        find_locks=lambda target=None: rec["locks"],
        run_update=lambda *a, **k: rec["steps"],
        stop_router_stack=lambda emit: rec["router"].append("stop") or True,
        start_router_stack=lambda emit: rec["router"].append("start") or True,
        stop_headroom=lambda emit: True,
        start_headroom=lambda emit: True,
        check_router_compatibility=lambda *a, **k: {"compatible": True, "relation": "match",
                                                    "local": "0.5.65", "target": "0.5.65"},
        restart_router_stack_if_up=lambda emit=None: rec["router"].append("restart") or "ok",
        install_target_router=lambda *a, **k: (True, "ok"),
        headroom_status=lambda refresh=False: {"installed": True, "pythonw": "pyw.exe", "reason": ""},
    ))
    monkeypatch.setattr(main, "HISTORY_FILE", tmp_path / "update-history.jsonl")
    main.LOCK_CACHE.update(locks=[], error=None, probed_at=0.0)
    main.LAST_UPDATE_STEPS = []
    main.JOB = main.JobState()
    main.ACTION = main.ActionState()
    main.OP_SLOT = main.OpSlot()
    monkeypatch.setattr(main.self_update, "_STATE", {"phase": "idle", "applied_version": None})
    main.SNAP = {}      # snapshot GET / là process-global: mỗi test phải fill lại từ đầu
    # default base_url is http://testserver, which would let a wrong-Host request look right
    rec["client"] = TestClient(main.app, base_url=OWN, follow_redirects=False)
    main._forget_versions()      # version cache is process-global; don't leak between tests
    return rec


def set_scan(monkeypatch, mapping):
    monkeypatch.setattr(engine, "scan",
                        lambda build, patches, **kw: [_state(p, mapping.get(p.id, "applied"))
                                                      for p in patches])

# ---------- GET / ----------

def test_index_lists_all_9_patches(web):
    r = web["client"].get("/")
    assert r.status_code == 200
    for p in REAL_PATCHES:
        assert p.id in r.text
    assert "applied" in r.text


def test_index_never_leaks_patch_payload(web):
    """Regression: even though patches.toml is encrypted in the exe, the dashboard must not
    render the find/replace body or per-patch why/file lists — that would defeat the encryption."""
    r = web["client"].get("/")
    text = r.text
    for p in REAL_PATCHES:
        assert p.find not in text, f"patch find leaked for {p.id}"
        assert p.replace not in text, f"patch replace leaked for {p.id}"
        assert p.why not in text, f"patch why leaked for {p.id}"
    assert "<details class=\"patch\"" not in text
    assert "Copy find" not in text and "Copy replace" not in text
    # state badges still render so users see what is applied
    assert 'class="patch-row"' in text


def test_index_hides_internal_paths_for_public_users(web):
    """The dashboard is published to end users: internal filesystem paths of the
    installed package or the build tree must never appear in the served HTML."""
    r = web["client"].get("/")
    text = r.text
    assert "server/app/api" not in text, "internal route path leaked"
    assert "server/chunks" not in text, "internal chunk path leaked"
    assert "node_modules" not in text, "install path leaked"
    assert "<div class=\"gfiles\">" not in text, "per-patch file list still rendered"
    assert "build_path" not in text, "build tree variable leaked"


def test_update_page_hides_lock_file_paths(web):
    """Lock rows must show PID + process name only; the path of the file lock is internal."""
    import main
    # force a lock record into the cached list
    main.LOCK_CACHE["locks"] = [
        type("L", (), {"pid": 1234, "name": "worker.exe", "path": r"C:\x\node_modules\9router\app"})()
    ]
    r = web["client"].get("/update")
    assert r.status_code == 200
    assert "PID 1234" in r.text and "worker.exe" in r.text
    assert r"C:\x\node_modules" not in r.text
    assert "Copy path" not in r.text


def test_index_probes_fail_degrades_gracefully(web):
    """Fixture makes every probe's socket/urllib call raise — page still renders."""
    r = web["client"].get("/")
    assert r.status_code == 200
    assert "down" in r.text          # router + headroom fallback
    assert "unknown" in r.text       # hung-requests fallback
    assert "0.5.65" in r.text        # versions from stubbed updater


def test_index_dead_anchor_banner(web, monkeypatch):
    set_scan(monkeypatch, {"sse-close-translate": "dead-anchor"})
    r = web["client"].get("/")
    assert r.status_code == 200
    assert "dead-anchor" in r.text
    # `"banner" in text` is vacuous: base.html's <style> always defines a .banner class
    assert 'class="banner"' in r.text
    assert "sse-close-translate" in r.text.split('class="banner"')[1].split("</p>")[0]


def test_sse_group_has_exactly_one_action(web, monkeypatch):
    """Khi các group có cả file applied lẫn clean (mixed): mỗi group có đúng 1 form apply và 1 form revert."""
    set_scan(monkeypatch, {p.id: "partial" for p in REAL_PATCHES})
    html = web["client"].get("/").text
    # one apply + one revert control for the whole 4-patch group, never per-patch
    assert html.count('name="ids" value="sse-hang"') == 1
    assert html.count('name="group" value="sse-hang"') == 1
    # group count = number of patch groups (was 31 with opencode-freetier-tool-signature,
    # now one less after 0.5.85 native-fix removal); derive instead of hardcode.
    # Count inside the grid only: the toolbar's revert-all hidden input is not a group control.
    grid = html.split('<section class="ggrid">')[1]
    assert grid.count('name="group" value=') == len(engine.groups(REAL_PATCHES))


def test_index_has_apply_all_form(web, monkeypatch):
    """Khi toàn bộ clean: cả toolbar và mọi group đều hiện form /apply."""
    set_scan(monkeypatch, {p.id: "clean" for p in REAL_PATCHES})
    html = web["client"].get("/").text
    assert html.count('action="/apply"') >= 7  # per-group + 1 apply-all


# ---------- CSRF on POST ----------

def test_post_apply_without_origin_403(web):
    r = web["client"].post("/apply", data={})
    assert r.status_code == 403
    assert web["apply"] == []


def test_post_apply_foreign_origin_403(web):
    r = web["client"].post("/apply", data={}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert web["apply"] == []


def test_post_apply_own_origin_redirects_and_applies(web):
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert len(web["apply"]) == 1
    args, kwargs = web["apply"][0]
    assert kwargs["ids"] is None and len(args) == 2


def test_post_apply_referer_counts_as_own_origin(web):
    r = web["client"].post("/apply", data={}, headers={"Referer": OWN + "/"})
    assert r.status_code == 303


def test_post_apply_selected_ids(web):
    r = web["client"].post("/apply", data={"ids": ["sse-hang"]}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["apply"][0][1]["ids"] == ["sse-hang"]


def test_post_update_without_origin_403(web):
    r = web["client"].post("/update")
    assert r.status_code == 403


# ---------- revert ----------

def test_post_revert_requires_group(web):
    r = web["client"].post("/revert", data={}, headers={"Origin": OWN})
    assert r.status_code == 422
    assert web["revert"] == []


def test_post_revert_group_own_origin(web):
    r = web["client"].post("/revert", data={"group": "sse-hang"}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert web["revert"][0][1]["group"] == "sse-hang"


def test_post_revert_all_maps_to_group_none(web):
    """UI 'Gỡ tất cả' posts group=all; the route translates ONLY that sentinel to
    revert's group=None. Empty POST still 422s — it must never wipe the build."""
    r = web["client"].post("/revert", data={"group": "all"}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["revert"][0][1]["group"] is None
    r = web["client"].get("/")
    assert 'value="all"' in r.text and "Gỡ tất cả" in r.text


def test_toolbar_hides_revert_when_nothing_applied(web, monkeypatch):
    """Chưa apply patch nào (toàn clean): toolbar chỉ hiện Apply tất cả."""
    set_scan(monkeypatch, {p.id: "clean" for p in REAL_PATCHES})
    html = web["client"].get("/").text
    assert "Áp dụng tất cả" in html and 'id="apply-all-form"' in html
    assert "Gỡ tất cả" not in html and 'id="revert-all-form"' not in html


def test_toolbar_hides_apply_all_when_all_applied(web, monkeypatch):
    """Đã apply hết: toolbar chỉ hiện Revert tất cả."""
    set_scan(monkeypatch, {p.id: "applied" for p in REAL_PATCHES})
    html = web["client"].get("/").text
    assert "Gỡ tất cả" in html and 'id="revert-all-form"' in html
    assert "Áp dụng tất cả" not in html and 'id="apply-all-form"' not in html


def test_post_apply_all_noop_when_all_applied_409(web, monkeypatch):
    """F12 hiện lại Apply-all khi đã apply hết: route 409, engine.apply không chạy."""
    set_scan(monkeypatch, {p.id: "applied" for p in REAL_PATCHES})
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code == 409
    assert "Không còn patch clean" in r.text
    assert web["apply"] == []


def test_post_revert_all_noop_when_nothing_applied_409(web, monkeypatch):
    """F12 gửi revert-all khi chưa apply gì: route 409, engine.revert không chạy."""
    set_scan(monkeypatch, {p.id: "clean" for p in REAL_PATCHES})
    r = web["client"].post("/revert", data={"group": "all"}, headers={"Origin": OWN})
    assert r.status_code == 409
    assert "Không còn patch applied" in r.text
    assert web["revert"] == []


def test_post_apply_selected_still_works_when_all_applied(web):
    """Guard chỉ chặn apply-all (ids rỗng); apply per-group vẫn gọi engine như cũ."""
    r = web["client"].post("/apply", data={"ids": ["sse-hang"]}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["apply"][0][1]["ids"] == ["sse-hang"]


def _group_block(html, group):
    """Khối <article> của một group trong danh sách patch."""
    blocks = re.findall(r'<article class="card gcard"[^>]*>.*?</article>', html, re.S)
    hits = [b for b in blocks if group in b]
    assert hits, f"không thấy group block {group}"
    return hits[0]


def test_group_hides_apply_when_group_fully_applied(web, monkeypatch):
    """Group đã applied hết: không còn gì để apply -> nút Apply phải ẩn."""
    set_scan(monkeypatch, {p.id: "applied" for p in REAL_PATCHES})
    html = web["client"].get("/").text
    blk = _group_block(html, "connect-timeout-180s")
    assert 'action="/revert"' in blk and 'Gỡ</button>' in blk
    assert 'action="/apply"' not in blk


def test_group_hides_revert_when_group_fully_clean(web, monkeypatch):
    """Group còn clean (chưa apply): Revert là no-op -> nút Revert phải ẩn."""
    set_scan(monkeypatch, {p.id: "clean" for p in REAL_PATCHES})
    html = web["client"].get("/").text
    blk = _group_block(html, "connect-timeout-180s")
    assert 'action="/apply"' in blk and 'Áp dụng</button>' in blk
    assert 'action="/revert"' not in blk


def test_group_shows_both_when_partial(web, monkeypatch):
    """partial: file này applied, file kia clean -> cả hai nút đều còn việc."""
    set_scan(monkeypatch, {p.id: "partial" for p in REAL_PATCHES})
    blk = _group_block(web["client"].get("/").text, "connect-timeout-180s")
    assert 'action="/apply"' in blk and 'action="/revert"' in blk
    assert 'Áp dụng</button>' in blk and 'Gỡ</button>' in blk


def test_group_hides_both_when_dead_anchor(web, monkeypatch):
    """dead-anchor: build đổi, không apply/revert được -> cả hai nút ẩn."""
    set_scan(monkeypatch, {p.id: "dead-anchor" for p in REAL_PATCHES})
    blk = _group_block(web["client"].get("/").text, "connect-timeout-180s")
    assert 'action="/apply"' not in blk and 'action="/revert"' not in blk


def test_post_apply_all_scan_failure_falls_through_to_engine(web, monkeypatch):
    """Không quét được build (no npm): guard nhường, engine tự báo lỗi như cũ."""
    monkeypatch.setattr(engine, "scan", boom)
    def bad(*a, **k):
        raise engine.PatchError("no build")
    monkeypatch.setattr(engine, "apply", bad)
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code == 409
    assert "no build" in r.text


def test_post_revert_patch_error_is_error_page_not_500(web, monkeypatch):
    def bad(*a, **k):
        raise engine.PatchError("dead anchor, nothing written: gauge-guard")
    monkeypatch.setattr(engine, "revert", bad)
    r = web["client"].post("/revert", data={"group": "sse-hang"}, headers={"Origin": OWN})
    assert r.status_code < 500
    assert "dead anchor" in r.text


def test_post_apply_patch_error_is_error_page_not_500(web, monkeypatch):
    def bad(*a, **k):
        raise engine.PatchError("node --check failed")
    monkeypatch.setattr(engine, "apply", bad)
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code < 500
    assert "node --check" in r.text


def test_post_apply_restarts_router_when_files_changed(web, monkeypatch):
    """Hồi quy 2026-09-23: /apply ghi file build mà không restart => router cũ chạy
    trong RAM, patch chỉ nằm trên đĩa."""
    monkeypatch.setattr(engine, "apply",
                        lambda *a, **k: web["apply"].append((a, k)) or ["f0.js"])
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["router"] == ["restart"]


def test_post_apply_does_not_restart_when_build_unchanged(web):
    """apply trả [] -> không kill service, redirect về / như cũ."""
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["router"] == []


def test_post_revert_restarts_router_when_files_changed(web, monkeypatch):
    """Revert cũng ghi build — cùng bệnh với apply."""
    monkeypatch.setattr(engine, "revert",
                        lambda *a, **k: web["revert"].append((a, k)) or ["f0.js"])
    r = web["client"].post("/revert", data={"group": "sse-hang"}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["router"] == ["restart"]


# ---------- /update ----------

def test_get_update_page(web):
    main.LOCK_CACHE.update(
        locks=[SimpleNamespace(pid=15168, name="node.exe", path=r"E:\Apps\x")],
        error="", probed_at=1.0)
    r = web["client"].get("/update")
    assert r.status_code == 200
    assert "0.5.65" in r.text
    assert "15168" in r.text and "node.exe" in r.text


def test_get_update_never_probes_on_load(web, monkeypatch):
    """handle64 takes ~37.6s: the page must render instantly from cache, probe only on demand."""
    calls = []
    monkeypatch.setattr(main.updater, "find_locks", lambda *a, **k: calls.append(1) or [])
    r = web["client"].get("/update")
    assert r.status_code == 200
    assert calls == []                               # no probe during render
    assert PROBE_WARNING in r.text                   # honest warning until a probe has run
    assert NO_LOCK_CLAIM not in r.text


def test_update_locks_endpoint_probes_and_caches(web):
    web["locks"] = [SimpleNamespace(pid=15168, name="node.exe", path=r"E:\Apps\x")]
    r = web["client"].get("/update/locks")
    assert r.status_code == 200
    body = r.json()
    assert body["locks"][0]["pid"] == 15168 and body["error"] == ""
    assert main.LOCK_CACHE["probed_at"] > 0
    assert "15168" in web["client"].get("/update").text     # cache feeds the next render


def test_get_update_probe_param_runs_probe(web):
    web["locks"] = []
    html = web["client"].get("/update", params={"probe": "1"}).text
    assert NO_LOCK_CLAIM in html                     # probe ran clean -> positive claim


def test_update_start_runs_background_job_and_streams(web, monkeypatch):
    def fake_run(emit=None, autostop=False, skip_gate=False, target_pin=None):
        assert autostop is True
        emit({"type": "step-start", "title": "t", "hint": ""})
        emit({"type": "line", "text": "hello"})
        emit({"type": "step-end", "ok": True, "title": "t"})
        return [SimpleNamespace(title="t", ok=True, log="l")]
    monkeypatch.setattr(main.updater, "run_update", fake_run)
    r = web["client"].post("/update/start", data={"autostop": "1"}, headers={"Origin": OWN})
    assert r.status_code == 202 and r.json()["ok"] is True
    deadline = time.time() + 5
    while not main.JOB.done and time.time() < deadline:
        time.sleep(0.02)
    assert main.JOB.done and not main.JOB.running
    assert main.JOB.events[-1] == {"type": "done", "ok": True}
    assert len(main.LAST_UPDATE_STEPS) == 1          # next GET /update renders the timeline
    assert main.LOCK_CACHE["probed_at"] == 0.0       # job invalidates the lock cache
    stream = web["client"].get("/update/stream")
    assert "text/event-stream" in stream.headers["content-type"]
    assert "hello" in stream.text and '"done"' in stream.text


def test_update_start_second_job_conflict_409(web):
    main.OP_SLOT.acquire("job")
    r = web["client"].post("/update/start", data={}, headers={"Origin": OWN})
    assert r.status_code == 409
    main.OP_SLOT.release()


def test_update_start_without_origin_403(web):
    assert web["client"].post("/update/start", data={}).status_code == 403
    assert main.JOB.running is False


def test_post_update_passes_autostop_and_invalidates_lock_cache(web, monkeypatch):
    seen = {}
    monkeypatch.setattr(main.updater, "run_update", lambda *a, **k: seen.update(k) or [])
    main.LOCK_CACHE.update(probed_at=5.0)
    r = web["client"].post("/update", data={"autostop": "1", "skip_gate": "1"},
                           headers={"Origin": OWN})
    assert r.status_code == 200
    assert seen["autostop"] is True
    assert seen["skip_gate"] is True
    assert main.LOCK_CACHE["probed_at"] == 0.0


def test_post_update_start_passes_skip_gate(web, monkeypatch):
    seen = {}
    monkeypatch.setattr(main.updater, "run_update", lambda *a, **k: seen.update(k) or [])
    r = web["client"].post("/update/start", data={"skip_gate": "1"}, headers={"Origin": OWN})
    assert r.status_code == 202
    deadline = time.time() + 5
    while not main.JOB.done and time.time() < deadline:
        time.sleep(0.02)
    assert seen["skip_gate"] is True


# ---------- history: mỗi lần chạy được ghi lại để xem/copy lại ----------

def test_router_toggle_requires_origin(web):
    assert web["client"].post("/router/stop", data={}).status_code == 403
    assert web["client"].post("/router/start", data={},
                              headers={"Origin": "http://evil.example"}).status_code == 403
    assert web["router"] == []


def test_router_stop_redirects_and_runs_sequential(web):
    r = web["client"].post("/router/stop", data={}, headers={"Origin": OWN})
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert web["router"] == ["stop"]
    r = web["client"].post("/router/start", data={}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["router"] == ["stop", "start"]


def test_sync_toggle_refused_while_update_job_runs(web):
    """BỎ QUA nút JS vẫn POST /router/stop: khi job update đang chạy, route sync phải từ
    chối, không phải chạy taskkill đè lên npm đang cài (2026-09-07 code review)."""
    main.OP_SLOT.acquire("job")
    try:
        r = web["client"].post("/router/stop", data={}, headers={"Origin": OWN})
        assert r.status_code == 409
        assert web["router"] == []                    # nothing was killed
    finally:
        main.OP_SLOT.release()


def test_sync_post_update_refused_while_action_runs(web):
    """POST /update (no-JS twin của /update/start) cũng phải tôn trọng slot: stack đang
    tắt/bật thì không được npm đè lên."""
    main.OP_SLOT.acquire("action")
    try:
        r = web["client"].post("/update", data={"autostop": "0"}, headers={"Origin": OWN})
        assert r.status_code == 409
        assert web["steps"] == []                     # run_update never ran
    finally:
        main.OP_SLOT.release()


def test_headroom_toggle_runs_alone(web):
    r = web["client"].post("/headroom/stop", data={}, headers={"Origin": OWN})
    assert r.status_code == 303
    assert web["router"] == []                       # headroom alone must not toggle router


# ---------- async stack actions: fetch (Accept: application/json) -> 202 + background ----

def _await_action(timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with main.ACTION.lock:               # Lock không reentrant — một lần duy nhất
            if main.ACTION.done:
                return main.ACTION.name, main.ACTION.ok, list(main.ACTION.lines)
        time.sleep(0.02)
    raise AssertionError("action không kết thúc đúng hạn")


def test_router_stop_json_202_runs_background(web):
    r = web["client"].post("/router/stop", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    assert r.json()["ok"] is True
    name, ok, _ = _await_action()
    assert web["router"] == ["stop"]                 # stub chạy trong thread nền
    assert name == "router-stop" and ok is True


def test_router_start_json_202_runs_background(web):
    r = web["client"].post("/router/start", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    name, ok, _ = _await_action()
    assert web["router"] == ["start"]
    assert name == "router-start" and ok is True


def test_action_status_reports_state_and_probes(web, monkeypatch):
    monkeypatch.setattr(main, "probe_router", lambda: {"up": False, "hung": "unknown"})
    monkeypatch.setattr(main, "probe_headroom", lambda: {"up": True, "detail": "ok"})
    r = web["client"].get("/action/status")
    assert r.status_code == 200
    body = r.json()
    assert body["running"] is False and body["done"] is True and body["ok"] is None
    assert body["router"] == {"up": False, "hung": "unknown"}
    assert body["headroom"] == {"up": True, "detail": "ok"}


def test_action_status_polls_while_running(web, monkeypatch):
    release = threading.Event()

    def slow(emit):
        release.wait(2)
    monkeypatch.setattr(main.updater, "stop_router_stack", slow)
    r = web["client"].post("/router/stop", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    body = web["client"].get("/action/status").json()
    assert body["running"] is True and body["done"] is False
    assert body["name"] == "router-stop"
    release.set()
    _await_action()


def test_action_conflict_returns_409(web, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(main.updater, "start_router_stack", lambda emit: release.wait(2))
    r = web["client"].post("/router/start", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    r2 = web["client"].post("/headroom/stop", data={},
                            headers={"Origin": OWN, "Accept": "application/json"})
    assert r2.status_code == 409
    release.set()
    _await_action()


def test_action_refuses_while_update_job_runs(web):
    main.OP_SLOT.acquire("job")
    try:
        r = web["client"].post("/router/stop", data={},
                               headers={"Origin": OWN, "Accept": "application/json"})
        assert r.status_code == 409
    finally:
        main.OP_SLOT.release()
    assert web["router"] == []


def test_update_start_refuses_while_action_runs(web, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(main.updater, "stop_router_stack", lambda emit: release.wait(2))
    r = web["client"].post("/router/stop", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    r2 = web["client"].post("/update/start", data={"autostop": "0"}, headers={"Origin": OWN})
    assert r2.status_code == 409
    release.set()
    _await_action()


def test_action_failure_recorded_not_raised(web, monkeypatch):
    def bad(emit):
        raise RuntimeError("kaput")
    monkeypatch.setattr(main.updater, "start_router_stack", bad)
    r = web["client"].post("/router/start", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    _, ok, lines = _await_action()
    assert ok is False
    assert any("kaput" in x for x in lines)


def test_action_collects_emit_lines(web, monkeypatch):
    def with_lines(emit):
        emit({"type": "line", "text": "đã tắt 9router pid 1 (:20128)"})
        return True
    monkeypatch.setattr(main.updater, "stop_router_stack", with_lines)
    r = web["client"].post("/router/stop", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    _, ok, lines = _await_action()
    assert ok is True
    assert any("pid 1" in x for x in lines)
    assert any("pid 1" in x for x in web["client"].get("/action/status").json()["lines"])


def test_action_false_result_is_not_ok(web, monkeypatch):
    """_launch_port_cmd trả False khi bind timeout — status phải thấy thất bại, không phải ok."""
    monkeypatch.setattr(main.updater, "start_headroom", lambda emit: False)
    r = web["client"].post("/headroom/start", data={},
                           headers={"Origin": OWN, "Accept": "application/json"})
    assert r.status_code == 202
    _, ok, _ = _await_action()
    assert ok is False


def test_dashboard_has_service_markers(web):
    """JS cập nhật chip realtime cần mốc dữ liệu ổn định trong markup."""
    html = web["client"].get("/").text
    assert 'data-service="router"' in html
    assert 'data-service="headroom"' in html
    assert "data-hung" in html
    assert "data-hrdetail" in html


def test_dashboard_shows_toggle_buttons(web):
    html = web["client"].get("/").text
    assert 'action="/router/start"' in html          # fixture: probes fail -> DOWN -> Bật
    assert 'action="/headroom/start"' in html


def test_streamed_job_is_recorded_to_history(web, monkeypatch):
    def fake_run(emit=None, autostop=False, skip_gate=False, target_pin=None):
        emit({"type": "line", "text": "hi"})
        return [SimpleNamespace(title="1. x", ok=True, log="done")]
    monkeypatch.setattr(main.updater, "run_update", fake_run)
    forget = []
    monkeypatch.setattr(main, "_forget_versions", lambda: forget.append(1))
    web["client"].post("/update/start", data={"autostop": "0"}, headers={"Origin": OWN})
    deadline = time.time() + 5
    while not main.JOB.done and time.time() < deadline:
        time.sleep(0.02)
    assert main.HISTORY_FILE.exists()
    assert forget                               # job phải xóa cache version (npm đổi bản)
    html = web["client"].get("/update").text
    assert "Lịch sử chạy" in html and "autostop: tắt" in html
    assert "Copy log" in html


def test_sync_post_update_also_records_history(web):
    web["steps"] = [SimpleNamespace(title="1. npm i -g 9router@latest", ok=True, log="ok")]
    web["client"].post("/update", data={}, headers={"Origin": OWN})
    assert main.HISTORY_FILE.exists()
    hist = main._load_history()
    assert len(hist) == 1 and hist[0]["ok"] is True
    assert hist[0]["steps"][0]["title"].startswith("1.")


def test_post_update_renders_steps(web):
    web["steps"] = [SimpleNamespace(title="npm i -g 9router@latest", ok=True,
                                     log="added 1 package in 30s")]
    r = web["client"].post("/update", headers={"Origin": OWN})
    assert r.status_code == 200
    assert "npm i -g 9router@latest" in r.text
    assert "added 1 package in 30s" in r.text
    assert "<pre>" in r.text


def test_pages_render_when_updater_module_missing(web, monkeypatch):
    """updater.py is written in parallel; UI must boot when it is absent."""
    monkeypatch.setattr(main, "updater", None)
    assert web["client"].get("/").status_code == 200
    assert web["client"].get("/update").status_code == 200


# ---------- /update lock states: found / probed-empty / not-probed ----------

NO_LOCK_CLAIM = "Không có process nào đang giữ thư mục cài đặt"
PROBE_WARNING = "chưa dò được lock"


def render_update(**ctx):
    """Render update.html through the app's own Jinja env.

    lock_error="" (probe ran, no error) is the contract main.py must pass to earn the
    positive claim; GET /update does not pass it yet, so no route reaches that state.
    """
    return main.templates.get_template("update.html").render(ctx)


def test_update_lock_table_makes_neither_claim_nor_warning(web):
    main.LOCK_CACHE.update(
        locks=[SimpleNamespace(pid=15168, name="node.exe", path=r"E:\Apps\x")],
        error="", probed_at=1.0)
    html = web["client"].get("/update").text
    assert "15168" in html                       # state 1: the table speaks for itself
    assert NO_LOCK_CLAIM not in html
    assert PROBE_WARNING not in html


def test_update_claims_no_locks_only_when_probe_reported_success(web):
    html = render_update(locks=[], lock_error="")  # state 2
    assert NO_LOCK_CLAIM in html
    assert PROBE_WARNING not in html


def test_get_update_warns_when_lock_probe_raised(web, monkeypatch):
    """find_locks blows up (handle64 timeout); main.py swallows it into locks=[]."""
    monkeypatch.setattr(main.updater, "find_locks", boom)
    html = web["client"].get("/update").text     # state 3, no error text available
    assert PROBE_WARNING in html
    assert "EBUSY" in html
    assert NO_LOCK_CLAIM not in html
    assert '<p class="banner">' in html          # warning, not a plain note


def test_update_warning_shows_probe_error_text_when_given(web):
    html = render_update(locks=[], lock_error="handle64 timed out after 37.6s")  # state 3
    assert PROBE_WARNING in html
    assert "handle64 timed out after 37.6s" in html
    assert NO_LOCK_CLAIM not in html


def test_post_update_never_claims_no_locks(web):
    """POST runs no lock probe at all; step 3's log is the only lock report there."""
    web["steps"] = [SimpleNamespace(title="lock probe", ok=True, log="no handles")]
    html = web["client"].post("/update", headers={"Origin": OWN}).text
    assert NO_LOCK_CLAIM not in html
    assert PROBE_WARNING in html


# ---------- FINDING 1 (Critical): no docs/openapi for a mutating local tool ----------

def test_docs_redoc_openapi_disabled(web):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert web["client"].get(path).status_code == 404


# ---------- FINDING 2 (Important): DNS rebinding / wrong scheme / wrong Host ----------

def test_evil_origin_and_evil_host_post_403(web):
    """DNS-rebinding page at evil.example resolving to 127.0.0.1: guard must not
    trust the client-supplied Host header as the comparator."""
    h = {"Origin": EVIL, "Host": f"evil.example:{main.PORT}"}
    assert web["client"].post("/apply", data={}, headers=h).status_code == 403
    assert web["client"].post("/update", headers=h).status_code == 403
    assert web["client"].post("/revert", data={"group": "sse-hang"}, headers=h).status_code == 403
    assert web["apply"] == [] and web["revert"] == []


def test_evil_host_get_403(web):
    r = web["client"].get("/", headers={"Host": f"evil.example:{main.PORT}"})
    assert r.status_code == 403


def test_localhost_origin_and_host_accepted(web):
    """Both names of the bound address are our own origin: 127.0.0.1 and localhost."""
    h = {"Origin": f"http://localhost:{main.PORT}", "Host": f"localhost:{main.PORT}"}
    r = web["client"].post("/apply", data={}, headers=h)
    assert r.status_code == 303
    assert len(web["apply"]) == 1


def test_https_origin_over_plain_http_403(web):
    r = web["client"].post("/apply", data={},
                           headers={"Origin": f"https://{main.HOST}:{main.PORT}"})
    assert r.status_code == 403
    assert web["apply"] == []


# ---------- FINDING 3 (Important): `npm root -g` probe memoised (0.4s each spawn) ----------

def test_dashboard_runs_local_version_probe_once_per_page_session(web, monkeypatch):
    calls = []
    monkeypatch.setattr(main.updater, "current_version",
                        lambda: calls.append(1) or "0.5.65")
    assert web["client"].get("/").status_code == 200
    assert web["client"].get("/").status_code == 200
    assert len(calls) == 1               # second render reuses the cached lookup


def test_dashboard_runs_build_scan_once_per_page_session(web, monkeypatch):
    """LCP fix: GET / render từ snapshot — quét build chỉ chạy khi snapshot lạnh/stale."""
    calls = []
    def counting(build, patches, **kw):
        calls.append(1)
        return [_state(p, "applied") for p in patches]
    monkeypatch.setattr(engine, "scan", counting)
    assert web["client"].get("/").status_code == 200
    assert web["client"].get("/").status_code == 200
    assert len(calls) == 1               # second render reuses the snapshot


def test_dashboard_reuses_clean_startup_scan_only_until_mutation(web, monkeypatch, tmp_path):
    monkeypatch.setattr(main.boot_doctor, "current_compat", lambda: {"relation": "match"})
    monkeypatch.setattr(main.boot_doctor, "log_boot", lambda msg: None)
    monkeypatch.setattr(main.boot_doctor, "CLEAN_SCAN", None, raising=False)
    monkeypatch.setattr(engine, "build_dir", lambda: tmp_path)
    calls = []

    def scan(build, patches):
        calls.append(1)
        return [_state(p, "applied") for p in patches]

    monkeypatch.setattr(engine, "scan", scan)
    assert main.boot_doctor.check_and_apply_patches()[0]
    assert web["client"].get("/").status_code == 200
    assert len(calls) == 1
    main._snap_refresh(scan=True)
    assert len(calls) == 2
    monkeypatch.setattr(engine, "scan", lambda *a: [_state(REAL_PATCHES[0], "clean")])
    assert main.boot_doctor.check_and_apply_patches()[0]
    assert main.boot_doctor.CLEAN_SCAN is None


def test_concurrent_cold_pages_share_one_scan(web, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []

    def scan(build, patches):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return [_state(p, "applied") for p in patches]

    monkeypatch.setattr(engine, "scan", scan)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(main._render_snap)
        assert started.wait(3)
        second = pool.submit(main._render_snap)
        try:
            assert not second.done()
        finally:
            release.set()
        assert first.result()["scan"]["ok"] and second.result()["scan"]["ok"]
    assert len(calls) == 1


def test_page_loads_never_wait_for_registry(web, monkeypatch, tmp_path):
    monkeypatch.setattr(main.app_paths, "get_log_dir", lambda: tmp_path)
    calls = []
    monkeypatch.setattr(main.updater, "latest_version", lambda: calls.append(1) or "unknown")
    for _ in range(2):
        for url in ("/", "/update", "/logs"):
            assert web["client"].get(url).status_code == 200
        assert not calls
        main._snap_refresh(versions=True)
        assert calls == [1]
        calls.clear()


def test_local_version_probe_failure_is_not_pinned_and_retried(web, monkeypatch):
    """Cached failure must not pin 'unknown' for the process lifetime."""
    state = {"fail": True}

    def flaky():
        if state["fail"]:
            raise OSError("no network")
        return "0.5.65"
    monkeypatch.setattr(main.updater, "current_version", flaky)
    r1 = web["client"].get("/")
    assert r1.status_code == 200 and "unknown" in r1.text
    state["fail"] = False
    r2 = web["client"].get("/")
    assert r2.status_code == 200 and "0.5.65" in r2.text


# ---------- FINDING 4 (Important): EBUSY / corrupt patches.toml = page, not 500 ----------

def test_post_apply_oserror_is_error_page_not_500(web, monkeypatch):
    def bad(*a, **k):
        raise PermissionError("access denied writing node_modules")
    monkeypatch.setattr(engine, "apply", bad)
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code < 500
    assert "access denied" in r.text


def test_post_revert_oserror_is_error_page_not_500(web, monkeypatch):
    def bad(*a, **k):
        raise OSError("winerror 32: file in use")
    monkeypatch.setattr(engine, "revert", bad)
    r = web["client"].post("/revert", data={"group": "sse-hang"}, headers={"Origin": OWN})
    assert r.status_code < 500
    assert "winerror 32" in r.text


def test_post_apply_corrupt_patches_file_is_error_page_not_500(web, monkeypatch):
    def bad(*a, **k):
        raise ValueError("bad TOML in patches.toml")
    monkeypatch.setattr(engine, "load_patches", bad)
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code < 500
    assert "bad TOML" in r.text


# ---------- FINDING 5 (Minor): banner element only when a patch really is dead ----------

def test_index_has_no_banner_element_when_nothing_wrong(web):
    html = web["client"].get("/").text
    assert '<p class="banner">' not in html


def test_error_page_has_heading_and_working_way_back(web, monkeypatch):
    """base.html standalone (the refusal page) must not be a dead end."""
    monkeypatch.setattr(engine, "apply", boom)
    r = web["client"].post("/apply", data={}, headers={"Origin": OWN})
    assert r.status_code == 409
    assert '<p class="banner">' in r.text
    assert "<h1></h1>" not in r.text
    assert 'href="/"' in r.text


def test_no_dead_anchors_on_any_page(web, monkeypatch):
    monkeypatch.setattr(engine, "apply", boom)
    pages = [web["client"].get("/").text,
             web["client"].get("/update").text,
             web["client"].post("/apply", data={}, headers={"Origin": OWN}).text]
    hrefs = {h for html in pages for h in re.findall(r'href="([^"#]+)"', html)}
    assert hrefs
    for h in hrefs:
        assert web["client"].get(h).status_code != 404, h


def test_shutdown_accepted_with_same_origin(web, monkeypatch):
    """POST /shutdown returns 202 and triggers SIGINT in a background thread.

    Mock threading.Thread: thread thật ngủ 0.5s rồi gọi os.kill(SIGINT), nếu để nó
    chạy thì 0.5s sau nó bắn SIGINT thật vào tiến trình pytest làm exit code 2 (ngắt).
    """
    spawns = []
    monkeypatch.setattr(
        "main.threading.Thread",
        lambda *a, **k: spawns.append((a, k)) or SimpleNamespace(start=lambda: None),
    )
    r = web["client"].post("/shutdown", headers={"Origin": OWN})
    assert r.status_code == 202
    assert r.json() == {"ok": True, "action": "shutdown"}
    assert len(spawns) == 1


def test_shutdown_refused_from_evil_origin(web):
    """CSRF guard rejects cross-site shutdown attempts with 403."""
    r = web["client"].post("/shutdown", headers={"Origin": EVIL})
    assert r.status_code == 403


def test_inline_scripts_in_all_templates_parse(web):
    """Every <script> block in every template must pass `node --check`.

    Regression: a mixed-quote SyntaxError in base.html killed the whole IIFE,
    silently disabling the exit button, theme toggle, copy buttons, and
    auto-refresh on every page. Check what browsers receive after Jinja
    expands the shared scripts and page-specific includes.
    """
    node = app_paths.which_on_path("node")
    if not node:
        pytest.skip("node not on PATH")
    import re
    import subprocess
    import tempfile
    inlined = 0
    for page in ("/", "/logs", "/update"):
        response = web['client'].get(page)
        assert response.status_code == 200
        blocks = re.findall(r"<script>(.*?)</script>", response.text, re.S)
        assert len(blocks) >= 4, page
        for block in blocks:
            block = block.strip()
            if not block:
                continue
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                             encoding="utf-8") as fh:
                fh.write(block)
            try:
                r = subprocess.run([node, "--check", fh.name],
                                   capture_output=True, text=True, timeout=10)
            finally:
                Path(fh.name).unlink(missing_ok=True)
            assert r.returncode == 0, f"{page}: {r.stderr.strip()}"
            inlined += 1
    assert inlined >= 2, f"expected at least 2 script blocks, found {inlined}"



# ---------- self-update routes: /settings/auto-update, /update/self ----------

def test_toggle_auto_update_setting_roundtrip(web):
    """POST /settings/auto-update đổi switch auto-update, không cần reload trang."""
    import self_update

    client = web["client"]
    # 1. CSRF guard: không có Origin -> 403
    r = client.post("/settings/auto-update", data={"enabled": "0"})
    assert r.status_code == 403

    headers = {"Origin": OWN}
    # 2. Tắt:
    r = client.post("/settings/auto-update", data={"enabled": "0"}, headers=headers)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "auto_update": False}
    assert self_update.is_enabled() is False

    # 3. Bật lại:
    r = client.post("/settings/auto-update", data={"enabled": "1"}, headers=headers)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "auto_update": True}
    assert self_update.is_enabled() is True


def test_toggle_bg_refresh_writes_flag_file(web, monkeypatch, tmp_path):
    """POST /settings/bg-refresh ghi/xoa file flag mà patch P55 đọc ở tick refresh nền."""
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client = web["client"]
    flag = tmp_path / "disable-bg-refresh.flag"

    # CSRF guard: thiếu Origin -> 403
    assert client.post("/settings/bg-refresh", data={"enabled": "0"}).status_code == 403

    headers = {"Origin": OWN}
    r = client.post("/settings/bg-refresh", data={"enabled": "0"}, headers=headers)
    assert r.status_code == 200
    assert r.json()["ok"] is True and r.json()["enabled"] is False
    assert flag.is_file()

    assert client.get("/api/bg-refresh").json()["enabled"] is False

    r = client.post("/settings/bg-refresh", data={"enabled": "1"}, headers=headers)
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert not flag.is_file()
    assert client.get("/api/bg-refresh").json()["enabled"] is True


def test_bg_refresh_toggle_repaints_card_without_page_reload(web):
    """Toggle bg-refresh phải vẽ lại card stat ngay, không cần F5.

    POST đã đúng nhưng HTML cũ vẫn hiện TẮT/BẬT → phải reload trang mới thấy.
    Handler gọi window.__9rRefreshCards() (refreshCards swap .statgrid từ server).
    """
    text = web["client"].get("/").text
    assert "window.__9rRefreshCards = refreshCards;" in text, \
        "refreshCards phải được expose cho IIFE xử lý toggle bg-refresh"
    assert "window.__9rRefreshCards()" in text, \
        "toggle bg-refresh phải gọi refresh lại statgrid sau POST, không chỉ toast"


def test_post_update_self_uses_self_update_engine(web, monkeypatch):
    """POST /update/self gọi self_update engine: có bản mới -> tải, không có -> no-op."""
    import self_update

    client = web["client"]
    headers = {"Origin": OWN}

    # Case 1: không kết nối được máy chủ
    monkeypatch.setattr(self_update, "check_update", lambda url=None: None)
    r = client.post("/update/self", headers=headers)
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "máy chủ" in r.json()["error"]

    # Case 2: đã là bản mới nhất
    monkeypatch.setattr(self_update, "check_update",
                        lambda url=None: {"version": "9.0.0", "has_update": False})
    r = client.post("/update/self", headers=headers)
    assert r.status_code == 200
    assert r.json()["ok"] is True

    # Case 3: có bản mới -> tải thành công
    swapped = []
    monkeypatch.setattr(self_update, "check_update",
                        lambda url=None: {"version": "2.0.1", "has_update": True,
                                          "url": "https://fake.com/exe", "sha256": ""})
    monkeypatch.setattr(self_update, "download_and_swap",
                        lambda meta: swapped.append(meta) or {"ok": True, "error": None})

    r = client.post("/update/self", headers=headers)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert len(swapped) == 1


def test_post_update_self_conflicts_with_running_job(web, monkeypatch):
    """POST /update/self chiếm OP_SLOT: job npm đang chạy -> 409."""
    occupy = main.OP_SLOT.acquire("job")
    assert occupy is True
    try:
        r = web["client"].post("/update/self", headers={"Origin": OWN})
        assert r.status_code == 409
    finally:
        main.OP_SLOT.release()


def test_update_page_renders_self_update_section(web):
    """Trang /update hiển thị panel self-update với toggle switch và nút kiểm tra."""
    html = web["client"].get("/update").text
    assert "9router Patch Manager" in html
    assert 'id="auto-update-toggle"' in html
    assert 'id="self-update-btn"' in html


def test_index_shows_optional_headroom_when_not_installed(web, monkeypatch):
    """Máy chưa cài headroom: thẻ headroom hiện CHƯA CÀI rõ ràng, không báo DOWN đỏ."""
    import main
    monkeypatch.setattr(main, "_is_headroom_installed", lambda: False)
    with main.SNAP_LOCK:
        main.SNAP["probes"] = {
            "ok": True,
            "router": {"up": True, "hung": 0},
            "headroom": {"up": False, "installed": False, "detail": "chưa cài đặt"},
            "at": 0.0,
        }
    html = web["client"].get("/").text
    assert "data-service=\"headroom\"" in html
    assert "CHƯA CÀI" in html
    assert "Tiện ích tuỳ chọn" in html


def test_logs_page_shows_banner_when_headroom_not_installed(web, monkeypatch):
    """Trang /logs: tab Headroom có banner giải thích rõ module tuỳ chọn khi chưa cài."""
    import main
    monkeypatch.setattr(main, "_is_headroom_installed", lambda: False)
    html = web["client"].get("/logs").text
    assert "pane-headroom" in html
    assert "Headroom chưa được cài đặt trên máy này" in html
    assert "pip install headroom-ai" in html


def test_header_has_distinct_status_restart_and_exit_controls(web):
    html = web["client"].get("/").text
    assert 'id="patcher-status"' in html
    assert 'role="status"' in html
    assert 'id="app-restart"' in html
    assert 'aria-label="Khởi động lại patcher"' in html
    assert 'id="app-exit"' in html
    assert 'aria-label="Thoát ứng dụng"' in html


def test_manual_self_update_shows_restart_guidance_without_page_reload(web):
    html = web["client"].get("/update").text
    assert 'id="restart-patcher-notice"' in html
    assert 'Cần khởi động lại' in html
    handler = html.split('var selfBtn =', 1)[1].split('var form =', 1)[0]
    assert 'location.reload()' not in handler
    assert 'd.job_running || window.__9rManualUpdate' in html


def test_restart_route_refuses_when_another_operation_owns_slot(web, monkeypatch):
    import self_update
    called = []
    monkeypatch.setattr(main.app_paths, "is_frozen", lambda: True)
    monkeypatch.setattr(self_update, "restart_self", lambda: called.append(True))
    main.OP_SLOT.acquire("job")
    try:
        response = web["client"].post(
            "/update/self/restart", headers={"Origin": OWN})
    finally:
        main.OP_SLOT.release()
    assert response.status_code == 409
    assert called == []


def test_self_update_status_api(web, monkeypatch):
    import self_update
    monkeypatch.setattr(self_update, "state", lambda: {
        "phase": "ready", "applied_version": "2.1.7", "has_update": False,
        "remote_version": "2.1.7", "changelog": "fix stuff"
    })
    r = web["client"].get("/api/self-update/status")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    assert j["phase"] == "ready"
    assert j["applied_version"] == "2.1.7"


def test_self_update_restart_route_enforces_csrf_and_calls_restart(web, monkeypatch):
    import self_update
    called = []
    monkeypatch.setattr(main.app_paths, "is_frozen", lambda: True)
    monkeypatch.setattr(self_update, "restart_self", lambda: called.append(True))
    # No origin -> 403
    assert web["client"].post("/update/self/restart").status_code == 403
    # With origin -> 200 and calls restart_self
    r = web["client"].post("/update/self/restart", headers={"Origin": "http://127.0.0.1:20129"})
    assert r.status_code == 200
    assert len(called) == 1


def test_apply_blocked_when_router_is_newer_than_target(web, monkeypatch):
    monkeypatch.setattr(main.updater, "check_router_compatibility",
                        lambda *a, **k: {"compatible": False, "relation": "newer",
                                         "local": "0.5.85", "target": "0.5.81"})
    import engine as engine_mod
    calls = []
    monkeypatch.setattr(engine_mod, "apply",
                        lambda *a, **k: calls.append((a, k)) or [])
    r = web["client"].post("/apply", headers={"Origin": "http://127.0.0.1:20129"})
    assert r.status_code == 409
    assert "v0.5.81" in r.text and "hạ cấp" in r.text
    assert web["apply"] == []
    assert calls == []  # guard chạy TRƯỚC patch-write — spy không được gọi


def test_apply_blocked_when_router_is_older_than_target(web, monkeypatch):
    """Hồi quy incident 2026-09-22: local cũ + target mới, /apply tay vẫn lọt qua
    guard cũ (chỉ chặn 'newer') → dead-anchor, nothing written."""
    monkeypatch.setattr(main.updater, "check_router_compatibility",
                        lambda *a, **k: {"compatible": False, "relation": "older",
                                         "local": "0.5.81", "target": "0.5.85"})
    import engine as engine_mod
    calls = []
    monkeypatch.setattr(engine_mod, "apply",
                        lambda *a, **k: calls.append((a, k)) or [])
    r = web["client"].post("/apply", headers={"Origin": "http://127.0.0.1:20129"})
    assert r.status_code == 409
    assert "v0.5.85" in r.text and "nâng cấp" in r.text
    assert web["apply"] == []
    assert calls == []  # guard chạy TRƯỚC patch-write — spy không được gọi


def test_update_routes_pass_target_pin_by_default(web, monkeypatch):
    """Sync + async /update mặc định ghim về bản chuẩn; skip_gate=1 mới đi latest."""
    seen = []

    def fake_run_update(*a, **k):
        seen.append(k)
        return []

    monkeypatch.setattr(main.updater, "run_update", fake_run_update)
    targets_version = engine.target_version()

    r = web["client"].post("/update", data={"autostop": "", "skip_gate": ""},
                            headers={"Origin": OWN})
    assert r.status_code == 200
    assert seen and seen[-1].get("target_pin") == targets_version

    seen.clear()
    r = web["client"].post("/update/start",
                            data={"autostop": "1", "skip_gate": ""},
                            headers={"Origin": OWN})
    assert r.status_code == 202
    assert seen and seen[-1].get("target_pin") == targets_version


def test_update_routes_skip_gate_goes_latest(web, monkeypatch):
    """skip_gate=1 là override chọn latest → target_pin phải là None để npm đi latest."""
    seen = []

    def fake_run_update(*a, **k):
        seen.append(k)
        return []

    monkeypatch.setattr(main.updater, "run_update", fake_run_update)

    r = web["client"].post("/update", data={"autostop": "", "skip_gate": "1"},
                            headers={"Origin": OWN})
    assert r.status_code == 200
    assert seen and seen[-1].get("target_pin") is None
    assert seen[-1].get("skip_gate") is True


def test_apply_force_bypasses_newer_router_block(web, monkeypatch):
    monkeypatch.setattr(main.updater, "check_router_compatibility",
                        lambda *a, **k: {"compatible": False, "relation": "newer",
                                         "local": "0.5.85", "target": "0.5.81"})
    r = web["client"].post("/apply?force=1", headers={"Origin": "http://127.0.0.1:20129"})
    assert r.status_code == 303
    assert len(web["apply"]) == 1


def test_router_align_target_calls_install_and_enforces_csrf(web, monkeypatch):
    calls = []
    monkeypatch.setattr(main.updater, "install_target_router",
                        lambda *a, **k: calls.append(True) or (True, "Cài đặt 9router@0.5.81 thành công"))
    assert web["client"].post("/router/align-target").status_code == 403
    r = web["client"].post("/router/align-target", headers={"Origin": "http://127.0.0.1:20129"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert len(calls) == 1


def test_index_script_handles_align_target_feedback(web):
    html = web["client"].get("/").text
    assert "Đã căn chỉnh 9router về phiên bản tương thích" in html
    assert "/router/align-target" in html


def test_base_template_has_self_update_modal(web):
    html = web["client"].get("/").text
    assert 'id="self-update-modal"' in html
    assert 'id="btn-self-update-restart"' in html



def test_index_disables_apply_and_shows_warning_when_router_newer(web, monkeypatch):
    import updater
    set_scan(monkeypatch, {p.id: "partial" for p in REAL_PATCHES})
    newer = {"compatible": False, "relation": "newer", "local": "0.5.86", "target": "0.5.85"}
    monkeypatch.setattr(updater, "check_router_compatibility", lambda *a, **k: newer)
    # the fixture swaps main.updater for a stub namespace — patch the object the route reads
    monkeypatch.setattr(main.updater, "check_router_compatibility", lambda *a, **k: newer)
    html = web["client"].get("/").text
    assert "mới hơn" in html
    assert "disabled" in html
    # not vacuous: every /apply submit button really carries the attribute; revert stays usable
    apply_forms = re.findall(r'<form method="post" action="/apply">.*?</form>', html, re.S)
    assert len(apply_forms) >= 7
    assert all("disabled" in f for f in apply_forms)
    assert 'action="/router/align-target"' in html
    assert "0.5.85" in html and "0.5.86" in html
    assert re.search(r'action="/revert"', html)


def test_index_blocks_apply_and_offers_align_when_router_older(web, monkeypatch):
    """Hồi quy incident 2026-09-22: older mở apply + không có nút align → dead-anchor.
    Giờ older khóa apply như newer, nút align-target hiện cả hai chiều."""
    set_scan(monkeypatch, {p.id: "partial" for p in REAL_PATCHES})
    older = {"compatible": False, "relation": "older", "local": "0.5.70", "target": "0.5.85"}
    monkeypatch.setattr(main.updater, "check_router_compatibility", lambda *a, **k: older)
    html = web["client"].get("/").text
    assert "cũ hơn" in html
    assert "0.5.85" in html
    # not vacuous: every /apply submit button really carries the attribute; revert stays usable
    apply_forms = re.findall(r'<form method="post" action="/apply">.*?</form>', html, re.S)
    assert len(apply_forms) >= 7
    assert all("disabled" in f for f in apply_forms)
    assert 'action="/router/align-target"' in html
    assert "Cài đặt lại v0.5.85" in html
    assert re.search(r'action="/revert"', html)


def test_index_banner_shows_only_version_numbers(web, monkeypatch):
    """Banner is user-facing: version numbers only, never patch payload."""
    newer = {"compatible": False, "relation": "newer", "local": "0.5.85", "target": "0.5.81"}
    monkeypatch.setattr(main.updater, "check_router_compatibility", lambda *a, **k: newer)
    html = web["client"].get("/").text
    banner = html.split('class="banner"')[1].split("</p>")[0]
    for p in REAL_PATCHES:
        assert p.find not in banner and p.replace not in banner and p.id not in banner


def test_update_page_has_safe_target_install_option(web):
    html = web["client"].get("/update").text
    assert engine.target_version() in html
    assert "Cài đặt phiên bản tương thích" in html
    assert "Bản chuẩn (target)" in html     # cột ghim phải tự gọi tên là target


def test_update_align_target_streams_into_console(web):
    """Incident 2026-09-26: bấm «Cài đặt phiên bản tương thích» chỉ hiện toast 3s rồi
    im — user không biết npm đang chạy hay đã xong. Nút phải chạy qua /update/start
    (job nền + SSE) và đổ log vào #console-panel, không phải một fetch chớp nhoáng."""
    html = web["client"].get("/update").text
    assert 'id="align-target-form"' in html
    # both forms go through the shared runner that opens the console + EventSource
    assert html.count("startUpdateJob(") >= 3        # 1 def + 2 call sites
    assert 'new EventSource("/update/stream")' in html
    assert 'panelBox.hidden = false' in html
    # the old blind one-shot fetch straight to /router/align-target must be gone
    assert 'fetch("/router/align-target"' not in html
    # align must NOT skip the dry-run gate: skip_gate="0" is the second argument
    assert 'startUpdateJob(btn, "1", "0",' in html


def test_base_modal_shows_available_update_globally(web, monkeypatch):
    """Server có bản mới nhưng phase chưa "ready": popup toàn cục vẫn phải hiện
    (trước đây chỉ hiện khi phase==="ready" nên user không biết có bản mới)."""
    html = web["client"].get("/").text
    assert 'id="btn-self-update-open"' in html
    assert 'suShow(mode, ver)' in html
    assert 's.has_update && s.remote_version' in html


def test_update_hides_install_button_when_local_already_target(web, monkeypatch):
    """Local đã đúng bản chuẩn: nút align vô nghĩa (npm cài đè đúng phiên bản đang có).
    Hiện trạng ok thay vì form — nút chỉ dành cho máy lệch bản."""
    target = engine.target_version()
    monkeypatch.setattr(main.updater, "current_version", lambda: target)
    main._forget_versions()                 # fixture đã cache "0.5.65"
    html = web["client"].get("/update").text
    assert 'action="/router/align-target"' not in html
    assert "không cần cài lại" in html


def test_update_pinned_badge_when_npm_newer_than_target(web, monkeypatch):
    """Policy target-pin: npm latest > target KHÔNG phải 'có bản mới' — badge phải
    nói đúng 'ghim bản chuẩn', không mâu thuẫn cạnh badge 'khớp bản chuẩn'."""
    target = engine.target_version()
    monkeypatch.setattr(main.updater, "current_version", lambda: target)
    import self_update
    ma, mi, pa, *_ = self_update.parse_version(target)
    newer = f"{ma}.{mi}.{pa + 1}"
    monkeypatch.setattr(main.updater, "latest_version", lambda: newer)  # > target
    main._forget_versions()
    main._snap_refresh(versions=True)  # registry result supplied by the background worker
    html = web["client"].get("/update").text
    assert "khớp bản chuẩn" in html
    assert "có bản mới" not in html
    assert "ghim" in html


def test_probe_headroom_reports_installed_when_port_is_up_even_if_detection_failed(monkeypatch):
    """Safety guard: nếu cổng :8787 đang UP (readyz trả 200), headroom CHẮC CHẮN đã cài
    và đang chạy — tuyệt đối không để UI báo 'CHƯA CÀI' chỉ vì pythonw probe bị hụt."""
    import main
    monkeypatch.setattr(main, "_is_headroom_installed", lambda: False)
    monkeypatch.setattr(main, "_get_json", lambda url, timeout=None: {"status": "ok"})
    res = main.probe_headroom()
    assert res["up"] is True
    assert res["installed"] is True, "Phải tự suy luận installed=True khi readyz phản hồi thành công"


def test_update_page_renders_auto_start_toggle(web, monkeypatch):
    """Trang /update phải render switch auto-start, và tick checked khi đang bật."""
    import autostart
    monkeypatch.setattr(autostart, "is_enabled", lambda: True)
    monkeypatch.setattr(autostart, "is_supported", lambda: True)
    html = web["client"].get("/update").text
    assert 'id="auto-start-toggle"' in html
    assert "Khởi động cùng Windows" in html
    # is_enabled()==True -> thẻ input phải mang thuộc tính checked (không chỉ có id)
    assert re.search(r'<input\b[^>]*\bid="auto-start-toggle"[^>]*\bchecked\b', html) is not None


def test_update_page_disables_auto_start_on_unfrozen_install(web, monkeypatch):
    """Chạy bản .py: bản ghi khởi động chỉ đặt được từ exe -> switch phải disabled."""
    import autostart
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(autostart, "is_supported", lambda: False)
    html = web["client"].get("/update").text
    assert 'id="auto-start-toggle"' in html
    # Siết chặt: thuộc tính disabled phải nằm trên chính thẻ switch auto-start
    assert re.search(r'<input\b[^>]*\bid="auto-start-toggle"[^>]*\bdisabled\b', html) is not None


def test_settings_auto_start_toggle_endpoint(web, monkeypatch):
    """POST /settings/auto-start thay đổi trạng thái thành công."""
    import autostart
    calls = []
    monkeypatch.setattr(autostart, "set_enabled", lambda on: calls.append(on) or (True, None))
    monkeypatch.setattr(autostart, "is_supported", lambda: True)
    monkeypatch.setattr(autostart, "is_enabled", lambda: calls[-1] if calls else False)

    resp = web["client"].post("/settings/auto-start", data={"enabled": "1"}, headers={"Origin": OWN})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["auto_start"] is True
    assert calls == [True]

    resp = web["client"].post("/settings/auto-start", data={"enabled": "0"}, headers={"Origin": OWN})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["auto_start"] is False
    assert calls == [True, False]


def test_settings_auto_start_reports_error_and_real_state(web, monkeypatch):
    """set_enabled fail (vd không phải exe): ok=False, error trả về, auto_start = trạng thái thật."""
    import autostart
    monkeypatch.setattr(autostart, "set_enabled", lambda on: (False, "Chỉ khả dụng trên bản build exe (.exe)"))
    monkeypatch.setattr(autostart, "is_supported", lambda: False)
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)

    resp = web["client"].post("/settings/auto-start", data={"enabled": "1"}, headers={"Origin": OWN})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert body["auto_start"] is False
    assert body["supported"] is False
    assert "exe" in body["error"]


def test_settings_auto_start_rejects_foreign_origin(web):
    """Endpoint đổi registry phải giữ đúng guard Origin như sibling /settings/auto-update."""
    resp = web["client"].post("/settings/auto-start", data={"enabled": "1"}, headers={"Origin": EVIL})
    assert resp.status_code == 403


def test_restart_route_reports_dev_mode_without_claiming_success(web):
    response = web["client"].post("/update/self/restart", headers={"Origin": OWN})
    assert response.status_code == 409
    assert response.json()["ok"] is False
    assert main.OP_SLOT.kind is None


def test_patcher_status_exposes_instance_version_and_restart_support(web):
    response = web["client"].get("/api/self-update/status")
    data = response.json()
    assert data["instance"]
    assert data["app_version"] == main.version.APP_VERSION
    assert data["restart_supported"] is False


def test_repeat_manual_update_keeps_pending_download_without_redownloading(web, monkeypatch):
    monkeypatch.setattr(main.self_update, "state", lambda: {
        "phase": "idle", "applied_version": "9.0.0", "has_update": False})
    monkeypatch.setattr(main.self_update, "check_update", lambda: pytest.fail("already downloaded"))
    data = web["client"].post("/update/self", headers={"Origin": OWN}).json()
    assert data["ok"] is True
    assert data["state"]["applied_version"] == "9.0.0"


NORM_ON = {"date": True, "free": True, "prefix": True}


def test_model_guard_settings_roundtrip(web, monkeypatch, tmp_path):
    """POST /settings/model-guard ghi model-guard.json đúng schema patch model-guard đọc."""
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client = web["client"]
    headers = {"Origin": OWN}

    j = client.get("/api/model-guard").json()["config"]
    assert j == {
        "mode": "off", "retry": True, "blocked": [], "aliases": [], "models": [], "rules": {}, "normalize": NORM_ON}

    assert client.post("/settings/model-guard", data={"mode": "strict"}).status_code == 403
    assert client.post("/settings/model-guard", data={"mode": "strict"},
                       headers={"Origin": EVIL}).status_code == 403

    # `models`: các mẫu model đã gọi mà guard soi; trống = mọi model
    r = client.post("/settings/model-guard", data={
        "mode": "strict", "retry": "0",
        "blocked": "luna-*\n\nqwen3*\nluna-*",
        "aliases": "gpt-6.3-astra-2026",
        "models": " gpt-6.3-astra \n\ngpt-6.3-astra",
        "rules": '{"openai-compatible-responses/gpt-6.3-astra":{"aliases":["astra-alt"],"mode":"monitor"}}',
        "norm_date": "0", "norm_prefix": "0",
    }, headers=headers)
    assert r.status_code == 200 and r.json()["ok"] is True
    saved = json.loads((tmp_path / "model-guard.json").read_text(encoding="utf-8"))
    assert saved == {
        "mode": "strict", "retry": False,
        "blocked": ["luna-*", "qwen3*"], "aliases": ["gpt-6.3-astra-2026"], "models": ["gpt-6.3-astra"],
        "rules": {"openai-compatible-responses/gpt-6.3-astra": {"mode": "monitor", "aliases": ["astra-alt"]}},
        "normalize": {"date": False, "free": True, "prefix": False},
    }
    assert client.get("/api/model-guard").json()["config"] == saved

    r = client.post("/settings/model-guard", data={"mode": "off", "rules": "{bad"}, headers=headers)
    assert r.status_code == 400 and r.json()["ok"] is False
    assert json.loads((tmp_path / "model-guard.json").read_text(encoding="utf-8")) == saved

    html = client.get("/").text
    assert 'id="model-guard-form"' in html
    assert "luna-*" in html and "gpt-6.3-astra-2026" in html
    # ô phạm vi model, phản ánh đúng trạng thái đã lưu
    box = html.split('name="models"', 1)[1].split("</textarea>", 1)[0]
    assert box.endswith(">gpt-6.3-astra")
    # ba ô tuỳ chọn chuẩn hoá ID, phản ánh đúng trạng thái đã lưu
    assert 'name="norm_date"' in html and 'name="norm_free"' in html and 'name="norm_prefix"' in html
    date_box = html.split('name="norm_date"', 1)[1].split(">", 1)[0]
    free_box = html.split('name="norm_free"', 1)[1].split(">", 1)[0]
    assert "checked" not in date_box and "checked" in free_box


def test_model_guard_config_shape_is_repaired_on_read(web, monkeypatch, tmp_path):
    """File sai hình dạng (sửa tay, hoặc router đọc bản cũ) không làm dashboard sập — đọc về default an toàn."""
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client = web["client"]
    path = tmp_path / "model-guard.json"

    path.write_text(json.dumps({"mode": "balanced", "retry": True, "blocked": [], "aliases": [],
                                "rules": {}, "normalize": False}), encoding="utf-8")
    cfg = client.get("/api/model-guard").json()["config"]
    assert cfg["normalize"] == {"date": False, "free": False, "prefix": False}

    for bad in ("x", [True], None, 3):
        path.write_text(json.dumps({"normalize": bad, "mode": "strict"}), encoding="utf-8")
        cfg = client.get("/api/model-guard").json()["config"]
        assert cfg["normalize"] == NORM_ON and cfg["mode"] == "strict"

    path.write_text(json.dumps({"normalize": {"date": 0, "free": False}}), encoding="utf-8")
    cfg = client.get("/api/model-guard").json()["config"]
    assert cfg["normalize"] == {"date": True, "free": False, "prefix": True} and cfg["mode"] == "off"
    assert client.get("/").status_code == 200


def test_model_guard_concurrent_saves_leave_one_whole_file(web, monkeypatch, tmp_path):
    """Hai tab bấm Lưu cùng lúc: mỗi lần ghi một file tạm riêng rồi thay atomically — không file dở, không rác."""
    import threading

    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client = web["client"]
    headers = {"Origin": OWN}
    results = []
    lock = threading.Lock()

    def save(i):
        r = client.post("/settings/model-guard", data={"mode": "monitor", "blocked": f"m{i}"}, headers=headers)
        with lock:
            results.append((r.status_code, r.json().get("ok")))

    threads = [threading.Thread(target=save, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert all(t.is_alive() is False for t in threads)
    assert len(results) == 12 and all(code == 200 and ok is True for code, ok in results), results
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["model-guard.json"], files
    final = json.loads((tmp_path / "model-guard.json").read_text(encoding="utf-8"))
    assert final["mode"] == "monitor" and len(final["blocked"]) == 1 and final["blocked"][0] in {
        f"m{i}" for i in range(12)}


# ---------- số phiên bản UA tự lấy từ npm (ua_versions.py) ----------

def test_ua_versions_endpoints_and_card(web, monkeypatch, tmp_path):
    """GET /api/ua-versions, công tắc auto, nút Kiểm tra ngay (registry giả) và card trên trang chủ."""
    import app_paths
    import ua_versions

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ua_versions, "_STATE", {"lastTryAt": 0.0, "error": ""})
    client, headers = web["client"], {"Origin": OWN}

    j = client.get("/api/ua-versions").json()
    assert j["ok"] is True and j["auto"] is False and j["codex"] == "" and j["cli"] == ""
    assert j["effective"] == {"codex": ua_versions.ua_for("codex", ua_versions.FALLBACK["codex"]),
                              "cli": ua_versions.ua_for("cli", ua_versions.FALLBACK["cli"])}

    assert client.post("/api/ua-versions/auto", data={"auto": "0"}).status_code == 403
    assert client.post("/api/ua-versions/refresh").status_code == 403
    assert client.post("/api/ua-versions/auto", data={"auto": "0"}, headers={"Origin": EVIL}).status_code == 403

    class Resp:
        def __init__(self, package):
            self.package = package

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            v = "0.181.0" if self.package == "@openai/codex" else "2.1.360"
            return json.dumps({"version": v}).encode()

    monkeypatch.setattr(ua_versions, "_open_url", lambda req, timeout: Resp(
        "@openai/codex" if "/@openai/codex/" in req.full_url else "@anthropic-ai/claude-code"))
    assert client.post("/api/ua-versions/refresh", headers=headers).json()["auto"] is False
    j = client.post("/api/ua-versions/auto", data={"auto": "1"}, headers=headers).json()
    assert j["ok"] is True and j["auto"] is True
    j = client.post("/api/ua-versions/refresh", headers=headers).json()
    assert j["ok"] is True and j["codex"] == "0.181.0" and j["cli"] == "2.1.360"
    assert j["effective"] == {"codex": "codex_cli_rs/0.181.0 (Windows 10.0.26300; x86_64) WindowsTerminal",
                              "cli": "claude-cli/2.1.360 (external, cli)"}
    saved = json.loads((tmp_path / "ua-versions.json").read_text(encoding="utf-8"))
    assert saved["codex"] == "0.181.0" and saved["cli"] == "2.1.360" and saved["fetchedAt"]

    html = client.get("/").text
    assert 'id="ua-auto"' in html and 'id="ua-refresh"' in html
    assert "claude-cli/2.1.360 (external, cli)" in html and "codex_cli_rs/0.181.0" in html

    j = client.post("/api/ua-versions/auto", data={"auto": "0"}, headers=headers).json()
    assert j["ok"] is True and j["auto"] is False
    assert json.loads((tmp_path / "ua-versions.json").read_text(encoding="utf-8"))["auto"] is False
    assert j["effective"] == {"codex": ua_versions.ua_for("codex", ua_versions.FALLBACK["codex"]),
                              "cli": ua_versions.ua_for("cli", ua_versions.FALLBACK["cli"])}
    assert "đang tắt" in client.get("/").text


# ---------- fingerprint (Dubias / lm.ikale.io) ----------

def _fp_jobs(monkeypatch, run=None):
    """JOBS riêng cho test; run_job mặc định đứng yên — test tự kết thúc job nên không request nào đi ra."""
    import fingerprint

    jobs = fingerprint.Jobs(keep=4)
    monkeypatch.setattr(fingerprint, "JOBS", jobs)
    monkeypatch.setattr(fingerprint, "run_job", run or (lambda job: None))
    return jobs


def test_fingerprint_status_and_page_card(web, monkeypatch, tmp_path):
    """The form is ready by default. Viewing it never installs or samples."""
    import app_paths
    import fingerprint

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.delenv("9R_FP_ON", raising=False)
    monkeypatch.setattr(fingerprint, "install_package", boom)
    monkeypatch.setattr(fingerprint, "router_get", boom)
    client = web["client"]
    j = client.get("/api/fingerprint").json()
    assert j["ok"] is True and j["enabled"] is True and j["blocked"] == []
    assert j["package"]["state"] == "missing" and j["package"]["version"] == fingerprint.PACKAGE_VERSION
    assert j["settings"]["threshold"] == 0.75 and 1 <= j["settings"]["max_rounds"] <= 10
    html = client.get("/").text
    assert 'id="fingerprint-card"' in html and 'id="fingerprint-form"' in html and 'id="fp-model"' in html
    assert "lm.ikale.io" in html and "/api/fingerprint/run" in html

    assert "9R_FP_ON" not in html and "9R_FP_OFF" not in html
    assert not (tmp_path / "fingerprint").exists()


@pytest.mark.parametrize("base,endpoint,kind,expected,models,protocol", [
    ("/v1", "chat/completions", "auto", "/v1/chat/completions", "/v1/models", "chat"),
    ("/v1/", "/chat/completions", "chat", "/v1/chat/completions", "/v1/models", "chat"),
    ("", "", "auto", "/v1/chat/completions", "/v1/models", "chat"),
    ("/proxy/v1", "/v1/responses", "responses", "/proxy/v1/responses", "/proxy/v1/models", "responses"),
    ("/proxy/v1/messages/", "", "auto", "/proxy/v1/messages", "/proxy/v1/models", "messages"),
    ("/compat/v2/responses", "/v1/responses", "responses", "/compat/v2/responses", "/compat/v2/models", "responses"),
    ("/v1", "messages", "auto", "/v1/messages", "/v1/models", "messages"),
    ("/v1/chat/completions", "/v1/messages", "messages", "/v1/messages", "/v1/models", "messages"),
    ("/v1", "custom/generate", "messages", "/v1/custom/generate", "/v1/models", "messages"),
    ("/v1", "/v1/custom/generate", "chat", "/v1/custom/generate", "/v1/models", "chat"),
    ("/proxy/v1", "/v1/custom/generate", "chat", "/proxy/v1/custom/generate", "/proxy/v1/models", "chat"),
])
def test_fp_custom_endpoints(web, monkeypatch, base, endpoint, kind, expected, models, protocol, tmp_path):
    import io
    import fingerprint as fp
    import ua_versions

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    for name in ("9R_FP_CLIENT_UA", "9R_UA_CLI", "9R_UA_CODEX", "9R_UA_AUTO", "9R_UA_OFF", "9R_UA_SKIP", "9R_UA_MAP"):
        monkeypatch.delenv(name, raising=False)
    ua_versions.path().write_text(json.dumps({"auto": True, "cli": "2.2.0", "codex": "0.211.0"}))
    ua = ua_versions.status()["effective"]["cli" if protocol == "messages" else "codex"]
    jobs = _fp_jobs(monkeypatch)
    sent = []

    class Connection:
        sock = SimpleNamespace(settimeout=lambda _: None)
        def request(self, method, path, headers, body=None):
            sent.append((method, path, 'x-api-key' in headers, 'Authorization' in headers, headers.get("User-Agent")))
        def getresponse(self):
            response = io.BytesIO(b'{"data":[]}')
            response.status = 200
            response.headers = {"Content-Type": "application/json"}
            return response
        def close(self):
            pass

    monkeypatch.setattr(fp.socket, "getaddrinfo", lambda *a, **kw: [(None, None, None, None, ("93.184.216.34", 443))])
    monkeypatch.setattr(fp, "_custom_connection", lambda *_: Connection())
    monkeypatch.setattr(fp, "select", SimpleNamespace(select=lambda *args: ([1], [], [])))
    host = "https://api.example.org"
    form = dict(mode="custom", base_url=host + base, api_key="fixture", endpoint=endpoint, kind=kind, model="demo")
    for path in ("custom/models", "run"):
        response = web["client"].post("/api/fingerprint/" + path, data=form, headers={"Origin": OWN})
        assert response.status_code == 200 and response.json()["ok"]
        assert "fixture" not in response.text
    job = jobs.current()
    assert job.kind == protocol
    fp.collect(job.base, job.kind, "demo", "prompt", 1, fp.Sample(), job.api_key,
               timeout_ms=5000, total_ms=10000, max_chars=100, custom=True)
    auth = (protocol == "messages", protocol != "messages")
    assert sent == [("GET", models, *auth, ua), ("POST", expected, *auth, ua)]


@pytest.mark.parametrize("action", ["custom/models", "run", "retry"])
def test_fp_connection_rejects_invalid_keys_before_lookup(web, monkeypatch, action):
    import fingerprint
    jobs = _fp_jobs(monkeypatch)
    monkeypatch.setattr(fingerprint.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("unexpected DNS"))
    monkeypatch.setattr(main, "_router_token", lambda: pytest.fail("unexpected router credentials"))
    data = dict(base_url="https://api.example.org", mode="custom", model="demo", id="j", round="0", sample="1")
    for key in ("   ", "bad\x7f", "bad\rkey"):
        response = web["client"].post("/api/fingerprint/" + action, headers={"Origin": OWN},
                                      data={**data, "api_key": key})
        assert response.status_code == 400 and not response.json()["ok"]
    if action != "custom/models":
        response = web["client"].post("/api/fingerprint/" + action, headers={"Origin": OWN},
                                      data={**data, "mode": "router"})
        assert response.status_code == 400
    assert jobs.last() is None


def test_fingerprint_run_validates_and_keeps_one_live_job(web, monkeypatch, tmp_path):
    import app_paths

    monkeypatch.delenv("9R_FP_ON", raising=False)
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(main, "_router_token", lambda: "tok-s3cret")
    jobs = _fp_jobs(monkeypatch)
    client, headers, body = web["client"], {"Origin": OWN}, {"model": "omniai/gpt-6.3-astra"}

    assert client.post("/api/fingerprint/run", data=body).status_code == 403
    assert client.post("/api/fingerprint/run", data=body, headers={"Origin": EVIL}).status_code == 403
    assert client.get("/api/fingerprint/job").status_code == 404
    for data in ({"model": "  "}, {"model": "a b"}, {"model": "m", "kind": "grpc"},
                 {"model": "m", "rounds": "0"}, {"model": "m", "rounds": "x"},
                 {"model": "m", "threshold": "0.1"}, {"model": "m", "threshold": "z"}):
        r = client.post("/api/fingerprint/run", data=data, headers=headers)
        assert r.status_code == 400 and r.json()["ok"] is False, data
    assert jobs.current() is None and jobs.last() is None

    r = client.post("/api/fingerprint/run", data={"model": "omniai/gpt-6.3-astra", "provider": "p-1", "rounds": "2",
                                                  "threshold": "0.9"}, headers=headers)
    assert r.status_code == 200 and r.json()["ok"] is True
    job = r.json()["job"]
    assert job["state"] == "starting" and job["threshold"] == 0.9 and len(job["rounds"]) == 2
    assert job["target"] == {"model": "omniai/gpt-6.3-astra", "upstream": "gpt-6.3-astra",
                             "provider": "p-1", "kind": "auto"}          # upstream = phần sau dấu "/"
    assert "tok-s3cret" not in json.dumps(job)

    # đang có lượt chạy: lượt khác bị từ chối — số request lên provider không bao giờ nhân lên
    r = client.post("/api/fingerprint/run", data=body, headers=headers)
    assert r.status_code == 409 and "đang có" in r.json()["error"]
    assert client.get("/api/fingerprint/job", params={"id": job["id"]}).json()["job"]["id"] == job["id"]
    assert client.get("/api/fingerprint/job").json()["job"]["id"] == job["id"]      # không id: lượt gần nhất
    assert client.get("/api/fingerprint/job", params={"id": "nope"}).status_code == 404

    assert client.post("/api/fingerprint/stop").status_code == 403
    assert client.post("/api/fingerprint/stop", headers={"Origin": EVIL}).status_code == 403
    assert client.post("/api/fingerprint/stop", headers=headers).json() == {"ok": True, "stopped": True}
    assert jobs.get(job["id"]).cancel.event.is_set()
    jobs.get(job["id"]).finished = time.time()
    assert client.post("/api/fingerprint/stop", headers=headers).json() == {"ok": True, "stopped": False}

    current = client.post("/api/fingerprint/run", data=body, headers=headers).json()["job"]
    stale = client.post("/api/fingerprint/stop", data={"id": job["id"]}, headers=headers)
    assert stale.json() == {"ok": True, "stopped": False}
    assert not jobs.current().cancel.event.is_set()
    stop = client.post("/api/fingerprint/stop", data={"id": current["id"]}, headers=headers)
    assert stop.json() == {"ok": True, "stopped": True}
    assert jobs.current().cancel.event.is_set()

    monkeypatch.setattr(main, "_router_token", lambda: None)
    r = client.post("/api/fingerprint/run", data=body, headers=headers)
    assert r.status_code == 409 and "token" in r.json()["error"]


def test_fingerprint_retry(web, monkeypatch):
    import fingerprint

    calls, token = [], object()

    def retry(**kwargs):
        if kwargs["jid"] == "stale":
            raise fingerprint.FingerprintError("Lượt đã cũ.")
        calls.append(kwargs)
        return SimpleNamespace(snapshot=lambda: {"id": "next"})

    monkeypatch.setattr(fingerprint, "JOBS", SimpleNamespace(retry=retry))
    monkeypatch.setattr(main, "_router_token", lambda: token)
    client, url, headers = web["client"], "/api/fingerprint/retry", {"Origin": OWN}
    body = {"id": "last", "round": "0"}
    assert client.post(url, data=body).status_code == 403
    assert client.post(url, data=body, headers={"Origin": EVIL}).status_code == 403
    for invalid in ({"id": " "}, {"round": ""}, {"round": "-1"}, {"round": "1.0"}, {"sample": ""},
                    {"sample": "-1"}, {"sample": "3"}, {"sample": "x"}, {"sample": ["0", "1"]},
                    {"language": "vi"}):
        response = client.post(url, headers=headers, data={**body, **invalid})
        assert response.status_code == 400 and not response.json()["ok"], invalid
    assert not calls
    for extra, index, language in (({}, None, ""), ({"sample": "0"}, 0, ""),
                                   ({"sample": "2", "language": "vi"}, 2, "vi")):
        response = client.post(url, headers=headers, data={**body, **extra})
        assert response.json() == {"ok": True, "job": {"id": "next"}}
        assert calls.pop() == dict(jid="last", round_index=0, sample_index=index, language=language, token=token)
    response = client.post(url, headers=headers, data={**body, "id": "stale"})
    assert response.status_code == 409 and response.json()["error"] == "Lượt đã cũ."
    monkeypatch.setattr(main, "_router_token", lambda: None)
    assert client.post(url, headers=headers, data=body).status_code == 409
    assert not calls


def test_fingerprint_custom_retry_checks_destination_without_router(web, monkeypatch):
    import fingerprint
    client, url, headers = web["client"], "/api/fingerprint/retry", {"Origin": OWN}
    calls = []
    def retry(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(snapshot=lambda: {"id": "next"})

    monkeypatch.setattr(fingerprint, "JOBS", SimpleNamespace(retry=retry))
    monkeypatch.setattr(main, "_router_token", lambda: pytest.fail("custom used router"))
    monkeypatch.setattr(fingerprint.socket, "getaddrinfo", lambda *a, **kw: [
        (None, None, None, None, ("93.184.216.34", 443))])
    body = dict(id="last", mode="custom", round="0", sample="1", language="vi",
                base_url="https://api.example.com/v1", endpoint="messages", kind="auto", api_key="fixture")
    assert client.post(url, data=body).status_code == 403
    for bad in ({"base_url":"http://example.com"}, {"endpoint":"//other"}, {"api_key":""},
                {"kind":"unknown"}, {"sample":None, "language":""}, {"mode":"router"}):
        payload = {k:v for k,v in {**body, **bad}.items() if v is not None}
        assert client.post(url, headers=headers, data=payload).status_code == 400
    assert not calls
    result = client.post(url, headers=headers, data=body)
    assert result.json() == {"ok":True,"job":{"id":"next"}}
    assert calls == [dict(jid="last", round_index=0, sample_index=1, language="vi", token=None,
                          api_key="fixture", destination="https://api.example.com/v1/messages", kind="messages")]
    whole = {**body, "whole":"1", "language":""}
    assert client.post(url, headers=headers, data=whole).status_code == 400
    del whole["sample"]
    assert client.post(url, headers=headers, data=whole).json()["ok"]
    assert calls[1] == {**calls[0], "sample_index":None, "language":""}


def test_fingerprint_run_reports_a_failed_job_without_the_key(web, monkeypatch, tmp_path):
    """Lỗi của luồng nền hiện nguyên văn ở /api/fingerprint/job, key đã bị lọc."""
    import app_paths
    import fingerprint

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(main, "_router_token", lambda: "tok-s3cret")

    def fail(job):
        job.state = "failed"
        job.error = fingerprint.clean(f"provider từ chối: Bearer {job.token} sk-live-ABC", job.token)
        job.finished = time.time()

    _fp_jobs(monkeypatch, fail)
    for _ in range(100):                      # đợi luồng nền chạy xong
        r = web["client"].post("/api/fingerprint/run", data={"model": "omniai/gpt-6.3-astra"},
                               headers={"Origin": OWN})
        if r.json()["job"]["finished"] is not None:
            break
        time.sleep(0.05)
    assert r.status_code == 200
    job = r.json()["job"]
    assert job["state"] == "failed" and job["error"] == "provider từ chối: Bearer [key] sk-live-ABC"


def test_fingerprint_block_writes_a_marked_guard_rule_and_unblock_removes_only_that(web, monkeypatch, tmp_path):
    """Nút chặn ghi rule blocked ["*"] có dấu fingerprint; gỡ chỉ đụng rule do fingerprint ghi."""
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client, headers = web["client"], {"Origin": OWN}
    path = tmp_path / "model-guard.json"
    path.write_text(json.dumps({
        "mode": "balanced", "retry": True, "blocked": ["*luna*"], "aliases": [],
        "rules": {"p-keep/m": {"aliases": ["x"]},
                  "p-hand/m": {"blocked": ["*"], "note": "viết tay"},
                  "p-1/gpt-6.3-astra": {"mode": "monitor"}},
        "normalize": NORM_ON}), encoding="utf-8")
    body = {"provider": "p-1", "model": "gpt-6.3-astra", "note": "khớp gpt-6-luna 99.9%"}

    assert client.post("/api/fingerprint/block", data=body).status_code == 403
    assert client.post("/api/fingerprint/block", data=body, headers={"Origin": EVIL}).status_code == 403
    assert client.post("/api/fingerprint/block", data={**body, "provider": "a b"}, headers=headers).status_code == 400
    assert client.post("/api/fingerprint/block", data={**body, "model": ""}, headers=headers).status_code == 400

    r = client.post("/api/fingerprint/block", data=body, headers=headers)
    assert r.status_code == 200 and r.json()["key"] == "p-1/gpt-6.3-astra"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mode"] == "balanced" and saved["blocked"] == ["*luna*"]      # phần khác của file nguyên vẹn
    assert saved["rules"]["p-keep/m"] == {"aliases": ["x"]} and saved["rules"]["p-hand/m"]["note"] == "viết tay"
    # rule có sẵn: giữ phần viết tay, thêm chặn + dấu
    assert saved["rules"]["p-1/gpt-6.3-astra"] == {"mode": "monitor", "blocked": ["*"],
                                                   "note": "fingerprint: khớp gpt-6-luna 99.9%",
                                                   "fingerprint_previous": {}}
    listed = [{"key": "p-1/gpt-6.3-astra", "provider": "p-1", "model": "gpt-6.3-astra",
               "note": "khớp gpt-6-luna 99.9%", "mode": "monitor"}]
    assert r.json()["blocked"] == listed                                   # rule viết tay không lẫn vào
    assert client.get("/api/fingerprint").json()["blocked"] == listed
    html = client.get("/").text
    card = html.split('id="fp-blocked"', 1)[1]
    assert "p-1/gpt-6.3-astra" in card and "p-hand/m" not in card
    # JSON nằm trong thuộc tính: nháy kép bọc ngoài bị cắt cụt ở dấu " đầu tiên (bắt bằng trình duyệt thật
    # 2026-12-26 — danh sách mất sau khi auto-refresh); phải nguyên vẹn từ '[' tới ']'
    tag = card.split(">", 1)[0]
    assert tag.startswith(' class="small" data-json=\'[{"key": "p-1/gpt-6.3-astra"') and tag.rstrip().endswith("}]'")

    # gỡ: rule có phần viết tay giữ lại phần đó
    r = client.post("/api/fingerprint/unblock", data={"provider": "p-1", "model": "gpt-6.3-astra"}, headers=headers)
    assert r.status_code == 200 and r.json()["blocked"] == []
    assert json.loads(path.read_text(encoding="utf-8"))["rules"]["p-1/gpt-6.3-astra"] == {"mode": "monitor"}
    # rule chỉ do fingerprint ghi thì xoá hẳn
    assert client.post("/api/fingerprint/block", data={"provider": "p-2", "model": "m2"},
                       headers=headers).status_code == 200
    assert client.get("/api/model-guard").json()["config"]["rules"]["p-2/m2"] == {"blocked": ["*"], "note": "fingerprint:", "fingerprint_previous": {}}
    assert client.post("/api/fingerprint/unblock", data={"provider": "p-2", "model": "m2"},
                       headers=headers).status_code == 200
    assert "p-2/m2" not in json.loads(path.read_text(encoding="utf-8"))["rules"]

    # rule không phải của fingerprint: từ chối, không đụng
    assert client.post("/api/fingerprint/unblock").status_code == 403
    for key in ("p-hand/m", "p-keep/m"):
        provider, model = key.split("/")
        r = client.post("/api/fingerprint/unblock", data={"provider": provider, "model": model}, headers=headers)
        assert r.status_code == 409, key
    rules = json.loads(path.read_text(encoding="utf-8"))["rules"]
    assert rules["p-hand/m"] == {"blocked": ["*"], "note": "viết tay"} and rules["p-keep/m"] == {"aliases": ["x"]}


def test_fingerprint_note_survives_the_model_guard_form(web, monkeypatch, tmp_path):
    """Lưu form Model Guard sau khi fingerprint đã chặn: dấu fingerprint không bị rơi, nút Gỡ còn nhận ra."""
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client, headers = web["client"], {"Origin": OWN}
    assert client.post("/api/fingerprint/block", data={"provider": "p-1", "model": "gpt-6.3-astra"},
                       headers=headers).status_code == 200
    rules = client.get("/api/model-guard").json()["config"]["rules"]
    r = client.post("/settings/model-guard", data={"mode": "strict", "rules": json.dumps(rules)}, headers=headers)
    assert r.status_code == 200
    assert client.get("/api/fingerprint").json()["blocked"][0]["key"] == "p-1/gpt-6.3-astra"


def test_fingerprint_block_widens_the_guard_scope_to_the_blocked_model(web, monkeypatch, tmp_path):
    """Guard chỉ soi các model trong `models`: chặn một cặp provider/model từ card fingerprint phải đưa
    model đó vào danh sách, nếu không rule vừa ghi không có tác dụng. Danh sách trống = mọi model: không đổi."""
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client, headers = web["client"], {"Origin": OWN}
    assert client.post("/api/fingerprint/block", data={"provider": "p-1", "model": "gpt-6.3-astra"},
                       headers=headers).status_code == 200
    assert client.get("/api/model-guard").json()["config"]["models"] == []

    assert client.post("/settings/model-guard", data={"mode": "balanced", "models": "gpt-6.3-astra"},
                       headers=headers).status_code == 200
    assert client.post("/api/fingerprint/block", data={"provider": "p-2", "model": "kimi-k3.2"},
                       headers=headers).status_code == 200
    cfg = client.get("/api/model-guard").json()["config"]
    assert cfg["models"] == ["gpt-6.3-astra", "kimi-k3.2"]
    assert cfg["rules"]["p-2/kimi-k3.2"] == {"blocked": ["*"], "note": "fingerprint:", "fingerprint_previous": {}}
    # model đã có trong danh sách: không thêm lần hai
    assert client.post("/api/fingerprint/block", data={"provider": "p-3", "model": "gpt-6.3-astra"},
                       headers=headers).status_code == 200
    assert client.get("/api/model-guard").json()["config"]["models"] == ["gpt-6.3-astra", "kimi-k3.2"]


def test_fingerprint_models_need_the_router(web, monkeypatch):
    import fingerprint

    r = web["client"].get("/api/fingerprint/models")
    assert r.status_code == 502 and r.json()["ok"] is False

    table = {
        "/api/providers": {"connections": [{"provider": "n-1"}, {"provider": "builtin"}]},
        "/api/models/disabled": {"disabled": {}},
        "/api/provider-nodes": {"nodes": [{"id": "n-1", "name": "OmniAI", "prefix": "omniai", "type": "openai-compatible",
                                           "apiType": "responses"}]},
        "/api/models": {"models": [
            {"alias": "a", "model": "gpt-6.3-astra", "name": "x", "provider": "n-1", "fullModel": "n-1/gpt-6.3-astra"},
            {"model": "no-provider", "provider": ""},
            {"model": 3, "provider": "n-1"},
            {"model": "gpt-6.3-astra", "provider": "builtin", "fullModel": "alias/gpt-6.3-astra"},
        ]},
    }
    seen = []
    monkeypatch.setattr(fingerprint, "router_get",
                        lambda base, path, token, timeout=5.0: seen.append((base, token)) or table[path])
    monkeypatch.setattr(main, "_router_token", lambda: "tok-s3cret")
    r = web["client"].get("/api/fingerprint/models")
    assert r.status_code == 200 and r.json()["models"] == [
        {"full": "omniai/gpt-6.3-astra", "upstream": "gpt-6.3-astra", "provider": "n-1", "node": "OmniAI", "kind": "responses"},
        {"full": "alias/gpt-6.3-astra", "upstream": "gpt-6.3-astra", "provider": "", "node": "builtin", "kind": "chat"},
    ]
    assert seen == [(f"http://{main.HOST}:{main.ROUTER_PORT}", "tok-s3cret")] * 4

@pytest.mark.parametrize("previous", [{"mode": "monitor", "blocked": ["manual-*"], "note": "manual note", "aliases": ["same"]}, {"note": "manual note"}, {"blocked": ["*"]}, {}])
def test_fingerprint_unblock_restores_prior_fields_after_repeated_block_and_reload(web, monkeypatch, tmp_path, previous):
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    path = tmp_path / "model-guard.json"
    path.write_text(json.dumps({"mode": "balanced", "rules": {"p/m": previous}}), encoding="utf-8")
    client, headers = web["client"], {"Origin": OWN}
    for note in ("first result", "second result"):
        assert client.post("/api/fingerprint/block", data={"provider": "p", "model": "m", "note": note}, headers=headers).status_code == 200
        rules = client.get("/api/model-guard").json()["config"]["rules"]
        assert client.post("/settings/model-guard", data={"mode": "balanced", "rules": json.dumps(rules)}, headers=headers).status_code == 200
    assert client.post("/api/fingerprint/unblock", data={"provider": "p", "model": "m"}, headers=headers).status_code == 200
    rules = json.loads(path.read_text(encoding="utf-8"))["rules"]
    assert rules == ({"p/m": previous} if previous else {})


def test_fingerprint_concurrent_block_and_unblock_keep_both_updates(web, monkeypatch, tmp_path):
    import app_paths
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    assert main.fingerprint_block(provider="old", model="m", note="").status_code == 200
    original_config = main._model_guard_config
    first_read = threading.Event()
    second_lock_attempt = threading.Event()
    first_thread = []
    lock = threading.RLock()

    class ObservedLock:
        def __enter__(self):
            if first_thread and threading.get_ident() != first_thread[0]:
                second_lock_attempt.set()
            lock.acquire()

        def __exit__(self, *args):
            lock.release()

    def paused_config():
        config = original_config()
        if not first_read.is_set():
            first_thread.append(threading.get_ident())
            first_read.set()
            assert second_lock_attempt.wait(5), "second update did not reach lock"
        return config

    monkeypatch.setattr(main, "_MODEL_GUARD_LOCK", ObservedLock())
    monkeypatch.setattr(main, "_model_guard_config", paused_config)
    with ThreadPoolExecutor(max_workers=2) as pool:
        blocked = pool.submit(main.fingerprint_block, provider="new", model="m", note="")
        assert first_read.wait(5)
        unblocked = pool.submit(main.fingerprint_unblock, provider="old", model="m")
        assert blocked.result(timeout=5).status_code == 200
        assert unblocked.result(timeout=5).status_code == 200
    rules = original_config()["rules"]
    assert "old/m" not in rules
    assert rules["new/m"]["blocked"] == ["*"]


@pytest.mark.parametrize("global_mode,rule_mode,model,effective", [("off", "strict", "m", "off"), ("balanced", "monitor", "m", "monitor"), ("strict", None, "m", "strict"), ("strict", None, "auto", "monitor")])
def test_fingerprint_block_reports_effective_guard_mode(web, monkeypatch, tmp_path, global_mode, rule_mode, model, effective):
    import app_paths

    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    (tmp_path / "model-guard.json").write_text(json.dumps({"mode": global_mode, "rules": {f"p/{model}": {"mode": rule_mode}}}), encoding="utf-8")
    response = web["client"].post("/api/fingerprint/block", data={"provider": "p", "model": model}, headers={"Origin": OWN})
    assert response.json()["mode"] == effective
    assert response.json()["blocked"][0]["mode"] == effective
    assert web["client"].get("/api/fingerprint").json()["blocked"][0]["mode"] == effective


@pytest.mark.parametrize("contents", [None, "not json"])
def test_model_guard_missing_or_invalid_reads_return_isolated_defaults(web, monkeypatch, tmp_path, contents):
    path = tmp_path / "model-guard.json"
    monkeypatch.setattr(main, "_model_guard_path", lambda: path)
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    baseline = json.loads(json.dumps(main._MODEL_GUARD_DEFAULT))
    monkeypatch.setattr(main, "_MODEL_GUARD_DEFAULT", json.loads(json.dumps(baseline)))
    first = main._model_guard_config()
    first["rules"]["temp/temp"] = {"blocked": ["*"]}
    first["models"].append("temp")
    first["normalize"]["date"] = False
    assert main._model_guard_config() == baseline


def test_fingerprint_failed_block_write_leaves_no_phantom_rule(web, monkeypatch, tmp_path):
    path = tmp_path / "missing-parent" / "model-guard.json"
    monkeypatch.setattr(main, "_model_guard_path", lambda: path)
    baseline = json.loads(json.dumps(main._MODEL_GUARD_DEFAULT))
    monkeypatch.setattr(main, "_MODEL_GUARD_DEFAULT", json.loads(json.dumps(baseline)))
    assert main._fingerprint_blocked() == []
    response = main.fingerprint_block(provider="temp", model="temp", note="")
    assert response.status_code == 500
    assert not path.exists()
    assert main._fingerprint_blocked() == []
    assert main._model_guard_config() == baseline


def test_guard_save_reports_block_modes_and_preserves_full_pair(web, monkeypatch, tmp_path):
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    client, headers = web["client"], {"Origin": OWN}
    pair = {"provider": "p" * 64, "model": "vendor/" + "m" * 145}
    key = f"{pair['provider']}/{pair['model']}"
    manual = {"blocked": ["previous-*"], "note": "prior rule"}
    path = tmp_path / "model-guard.json"
    path.write_text(json.dumps({"mode": "off", "rules": {key: manual}}), encoding="utf-8")
    result = client.post("/api/fingerprint/block", data=pair, headers=headers).json()
    assert result["blocked"][0] == {**pair, "key": key, "mode": "off", "note": ""}
    cfg = client.get("/api/model-guard").json()["config"]
    response = client.post("/settings/model-guard", headers=headers,
                           data={"mode": "strict", "rules": json.dumps(cfg["rules"])})
    assert response.json()["blocked"] == [{**pair, "key": key, "mode": "strict", "note": ""}]
    assert client.post("/api/fingerprint/unblock", data=pair, headers=headers).status_code == 200
    assert json.loads(path.read_text(encoding="utf-8"))["rules"] == {key: manual}
