# tests/test_boot_doctor.py
import pytest
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock
import app_paths
import boot_doctor


@pytest.fixture(autouse=True)
def isolated_boot(monkeypatch, tmp_path):
    import engine, self_update, updater
    monkeypatch.setattr(app_paths, "get_log_dir", lambda: tmp_path)
    monkeypatch.setattr(engine, "install_dir", lambda: tmp_path / "router")
    monkeypatch.setattr(updater, "check_router_compatibility", lambda: {
        "compatible": True, "relation": "match", "local": "0.6.5", "target": "0.6.5"})
    monkeypatch.setattr(updater, "latest_version", lambda: "0.6.5")
    monkeypatch.setattr(self_update, "is_enabled", lambda: True)
    monkeypatch.setattr(self_update, "check_update", lambda url=None: None)

def test_check_node_present(monkeypatch):
    monkeypatch.setattr(app_paths, "which_on_path", lambda cmd: "C:\\Program Files\\nodejs\\node.exe" if "node" in cmd else "C:\\Program Files\\nodejs\\npm.cmd")
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="v22.14.0\n")
        ok, msg = boot_doctor.check_node()
        assert ok is True
        assert "v22.14.0" in msg

def test_check_node_missing(monkeypatch):
    monkeypatch.setattr(app_paths, "which_on_path", lambda cmd: None)
    ok, msg = boot_doctor.check_node()
    assert ok is False
    assert "nodejs.org" in msg

def test_check_9router_missing(monkeypatch):
    monkeypatch.setattr("engine.install_dir", MagicMock(side_effect=Exception("not found")))
    ok, msg = boot_doctor.check_9router()
    assert ok is False

def test_check_9router_present(monkeypatch):
    monkeypatch.setattr("engine.install_dir", lambda: Path("C:/mock/9router"))
    monkeypatch.setattr("updater.current_version", lambda: "0.5.81")
    ok, msg = boot_doctor.check_9router()
    assert ok is True
    assert "0.5.81" in msg

def test_check_and_apply_patches_skips_when_router_newer_than_target(monkeypatch):
    import boot_doctor, engine, updater
    monkeypatch.setattr(updater, "check_router_compatibility",
                        lambda: {"compatible": False, "relation": "newer", "local": "0.5.85", "target": "0.5.81"})
    calls = []
    monkeypatch.setattr(engine, "apply", lambda *a, **k: calls.append(True))
    ok, msg = boot_doctor.check_and_apply_patches()
    assert ok is False
    assert "mới hơn bản vá" in msg
    assert calls == []  # guard chạy TRƯỚC write — chưa từng chạm disk


def test_check_and_apply_patches_skips_when_router_older_than_target(monkeypatch):
    """Hồi quy incident 2026-09-22: local 0.5.81 + target 0.5.85, guard cũ chỉ chặn
    'newer' nên apply 0.5.85 patch lên build 0.5.81 → 8 dead-anchor, nothing written."""
    import boot_doctor, engine, updater
    monkeypatch.setattr(updater, "check_router_compatibility",
                        lambda: {"compatible": False, "relation": "older",
                                 "local": "0.5.81", "target": "0.5.85"})
    calls = []
    monkeypatch.setattr(engine, "apply", lambda *a, **k: calls.append(True))
    ok, msg = boot_doctor.check_and_apply_patches()
    assert ok is False
    assert "cũ hơn bản vá" in msg and "0.5.85" in msg
    assert calls == []  # guard chạy TRƯỚC write — chưa từng chạm disk


def test_install_9router_builds_versioned_cmd_and_runs_it(monkeypatch):
    """install_9router ghim đúng 9router@<target>, không @latest."""
    import boot_doctor, engine, updater
    monkeypatch.setattr(app_paths, "which_on_path", lambda *a, **k: "npm")
    monkeypatch.setattr(updater, "pid_on_port", lambda port: None)
    cmds = []

    class P:
        def __init__(self, cmd, **k):
            cmds.append(cmd)
            self.stdout, self.returncode = [], 0
        def wait(self, timeout=None):
            return 0
        def poll(self):
            return self.returncode

    monkeypatch.setattr(boot_doctor.subprocess, "Popen", P)
    ok, msg = boot_doctor.install_9router()
    assert ok is True
    assert cmds and cmds[0][-1] == f"9router@{engine.target_version()}"


def test_install_9router_reports_tail_on_npm_failure(monkeypatch):
    """npm exit != 0 → msg chứa 3 dòng cuối (không còn mã exit trần trụi như 4294963214)."""
    import boot_doctor, updater
    monkeypatch.setattr(app_paths, "which_on_path", lambda *a, **k: "npm")
    monkeypatch.setattr(updater, "pid_on_port", lambda port: None)
    out = ["npm error code EBUSY\n", "npm error syscall rename\n", "npm error path E:\\x\n"]

    class Lines:
        def __init__(self, lines):
            self._it = iter(lines)
        def readline(self, *a):
            try:
                return next(self._it)
            except StopIteration:
                return ""
        def close(self):
            pass

    class P:
        def __init__(self, cmd, **k):
            self.stdout = Lines(out)
            self.returncode = 4294963214
        def wait(self, timeout=None):
            return 0
        def poll(self):
            return self.returncode

    monkeypatch.setattr(boot_doctor.subprocess, "Popen", P)
    ok, msg = boot_doctor.install_9router()
    assert ok is False
    assert "EBUSY" in msg and "4294963214" in msg


def test_install_9router_stops_stack_first_and_restarts_after(monkeypatch):
    """EBUSY 2026-09-22: npm rename app/ fail khi router còn nghe port.
    install_9router phải tắt stack trước npm và bật lại sau (kể cả npm fail)."""
    import boot_doctor, updater
    monkeypatch.setattr(app_paths, "which_on_path", lambda *a, **k: "npm")
    monkeypatch.setattr(updater, "pid_on_port", lambda port: 1234 if port == 20128 else None)
    calls = []
    monkeypatch.setattr(updater, "stop_router_stack",
                        lambda emit: calls.append("stop") or True)
    monkeypatch.setattr(updater, "start_router_stack",
                        lambda emit: calls.append("start") or True)

    class Lines:
        def readline(self, *a):
            return ""
        def close(self):
            pass

    class P:
        def __init__(self, cmd, **k):
            self.stdout = Lines()
            self.returncode = 0
        def wait(self, timeout=None):
            return 0
        def poll(self):
            return self.returncode

    monkeypatch.setattr(boot_doctor.subprocess, "Popen", P)
    ok, _ = boot_doctor.install_9router()
    assert ok is True
    assert calls == ["stop", "start"]


def test_install_9router_skips_stack_when_nothing_listening(monkeypatch):
    """Không ai nghe port → không đụng stack."""
    import boot_doctor, updater
    monkeypatch.setattr(app_paths, "which_on_path", lambda *a, **k: "npm")
    monkeypatch.setattr(updater, "pid_on_port", lambda port: None)
    calls = []
    monkeypatch.setattr(updater, "stop_router_stack",
                        lambda emit: calls.append("stop") or True)
    monkeypatch.setattr(updater, "start_router_stack",
                        lambda emit: calls.append("start") or True)

    class Lines:
        def readline(self, *a):
            return ""
        def close(self):
            pass

    class P:
        def __init__(self, cmd, **k):
            self.stdout = Lines()
            self.returncode = 0
        def wait(self, timeout=None):
            return 0
        def poll(self):
            return self.returncode

    monkeypatch.setattr(boot_doctor.subprocess, "Popen", P)
    ok, _ = boot_doctor.install_9router()
    assert ok is True
    assert calls == []


def test_boot_logs_ring_buffer():
    boot_doctor.log_boot("Test line 1")
    logs = boot_doctor.get_boot_logs()
    assert any("Test line 1" in l for l in logs)


def test_run_doctor_banner_shows_app_version(capsys, monkeypatch):
    """Boot header in đúng APP_VERSION hiện tại (2.1.2)."""
    import boot_doctor
    import version

    monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "self_update", None, raising=False)

    boot_doctor.run_doctor(interactive=False)
    out = capsys.readouterr().out
    assert f"v{version.APP_VERSION}" in out


def test_boot_check_update_step_reports_results(capsys, monkeypatch):
    """Bước [1/5] kiểm tra exe: mới nhất / có bản mới / mất mạng."""
    import boot_doctor
    import self_update

    monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (True, "ok"))

    # 1. Có bản mới -> swap -> báo đã cập nhật
    monkeypatch.setattr(self_update, "check_update",
                        lambda url=None: {"version": "9.9.9", "has_update": True,
                                          "url": "https://x/y.exe", "sha256": ""})
    monkeypatch.setattr(self_update, "download_and_swap",
                        lambda meta, on_progress=None: {"ok": True, "error": None})
    boot_doctor.run_doctor(interactive=False)
    out = capsys.readouterr().out
    assert "[1/5]" in out
    assert "9.9.9" in out
    assert "Đã cập nhật v9.9.9" in out

    # 2. Mất mạng -> bỏ qua, vẫn boot tiếp
    monkeypatch.setattr(self_update, "check_update", lambda url=None: None)
    assert boot_doctor.run_doctor(interactive=False) is True
    out = capsys.readouterr().out
    assert "Bỏ qua" in out


def test_boot_restarts_after_successful_self_update(capsys, monkeypatch):
    """Boot hoán đổi exe mới xong -> gọi restart_self, bản mới có hiệu lực ngay."""
    import boot_doctor
    import self_update

    monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "ok"))
    restarted = []
    monkeypatch.setattr(self_update, "restart_self",
                        lambda: restarted.append(True) or (_ for _ in ()).throw(SystemExit(0)))
    monkeypatch.setattr(self_update, "check_update",
                        lambda url=None: {"version": "9.9.9", "has_update": True,
                                          "url": "https://x/y.exe", "sha256": ""})
    monkeypatch.setattr(self_update, "download_and_swap",
                        lambda meta, on_progress=None: {"ok": True, "error": None})

    with pytest.raises(SystemExit):
        boot_doctor.run_doctor(interactive=False)

    out = capsys.readouterr().out
    assert "Đã cập nhật v9.9.9" in out
    assert "khởi động lại" in out
    assert len(restarted) == 1


def test_boot_doctor_invokes_download_run_when_update_available(monkeypatch, capsys):
    """Bước [1/5] tải exe qua console_ui.download_run (progress bar + spinner)."""
    import boot_doctor
    import console_ui
    import self_update

    called = []

    def fake_download_run(label, fn, log_fn=None):
        called.append(label)
        return fn(on_progress=None)

    monkeypatch.setattr(console_ui, "download_run", fake_download_run)
    monkeypatch.setattr(self_update, "check_update",
                        lambda url=None: {"version": "3.0.0", "has_update": True,
                                          "url": "https://x/y.exe", "sha256": ""})
    monkeypatch.setattr(self_update, "download_and_swap",
                        lambda meta, on_progress=None: {"ok": True, "error": None})
    monkeypatch.setattr(self_update, "restart_self",
                        lambda: (_ for _ in ()).throw(SystemExit(0)))

    with pytest.raises(SystemExit):
        boot_doctor.run_doctor(interactive=False)

    assert any("3.0.0" in c for c in called)


def test_ask_yn_defaults_no_on_eof(monkeypatch):
    import console_ui
    monkeypatch.setattr(console_ui, "prompt", lambda icon, q: None)
    assert boot_doctor._ask_yn("Nâng cấp?", default=True) is False
    assert boot_doctor._ask_yn("Nâng cấp?", default=False) is False


def test_ask_yn_accepts_only_explicit_yes(monkeypatch):
    import boot_doctor
    import console_ui
    for ans, expect in (("y", True), ("Y", True), ("yes", True), ("có", True),
                        ("n", False), ("no", False), ("không", False), ("", True)):
        monkeypatch.setattr(console_ui, "prompt", lambda icon, q, _a=ans: _a)
        assert boot_doctor._ask_yn("Q?", default=True) is expect, ans


def test_run_doctor_calls_on_interactive_needed_before_prompt(monkeypatch):
    """Khi cần hỏi user (can_ask=True), on_interactive_needed phải được gọi trước prompt (để hiện lại console khi chạy --tray)."""
    import boot_doctor
    import console_ui, updater
    events = []
    monkeypatch.setattr(boot_doctor, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(console_ui, "prompt", lambda *a, **k: events.append("prompt") or "n")
    monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (True, "ok"))
    monkeypatch.setattr(updater, "check_router_compatibility",
                        lambda: {"compatible": False, "relation": "older",
                                 "local": "0.5.81", "target": "0.5.85"})
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (True, "ok"))

    boot_doctor.run_doctor(
        interactive=True,
        on_interactive_needed=lambda: events.append("show_console"),
    )
    assert events == ["show_console", "prompt"]


def test_run_doctor_non_interactive_never_asks(monkeypatch):
    """interactive=False (stdin không phải TTY) không được gọi prompt nào."""
    import boot_doctor
    import console_ui, updater
    called = []
    monkeypatch.setattr(console_ui, "prompt", lambda *a, **k: called.append(a) or "")
    monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (True, "ok"))
    monkeypatch.setattr(updater, "check_router_compatibility",
                        lambda: {"compatible": False, "relation": "older",
                                 "local": "0.5.81", "target": "0.5.85"})
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (True, "ok"))
    boot_doctor.run_doctor(interactive=False)
    assert called == []


@pytest.mark.skipif(sys.platform != "win32", reason="hành vi NUL/isatty riêng Windows")
def test_stdin_nul_is_not_a_tty(monkeypatch):
    """Hồi quy 2026-12-13: stdin=NUL (exe boot không console) có isatty()==True nhưng
    không phải console — doctor không được coi là có người ngồi trước máy."""
    import boot_doctor
    nul = open("NUL")
    try:
        monkeypatch.setattr(sys, "stdin", nul)
        assert nul.isatty() is True            # tiền đề của lỗi: isatty() nói dối
        assert boot_doctor._stdin_is_tty() is False
    finally:
        nul.close()


@pytest.mark.skipif(sys.platform != "win32", reason="console riêng Windows")
def test_stdin_real_console_is_a_tty(tmp_path):
    """Console thật (double-click exe) vẫn là TTY. Con process chạy trong console mới
    ẩn, không redirect std handle (redirect thì nó kế thừa stdin của cha), ghi kết quả
    ra file vì stdout là console handle."""
    import subprocess
    out = tmp_path / "is_tty.txt"
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    try:
        subprocess.run(
            [sys.executable, "-X", "utf8", "-c",
             "import sys; from pathlib import Path; import boot_doctor; "
             "Path(sys.argv[1]).write_text(repr(boot_doctor._stdin_is_tty()))", str(out)],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdin=None, stdout=None, stderr=None, timeout=120,
            creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=si, close_fds=True)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("không tạo được console mới trên máy này")
    assert out.read_text() == "True"


@pytest.mark.skipif(sys.platform != "win32", reason="hành vi NUL/isatty riêng Windows")
def test_run_doctor_nul_stdin_never_asks(monkeypatch):
    """Hồi quy 2026-12-13: app.main truyền interactive=isatty() → True với stdin=NUL.
    Bản cài cũ hơn target: không prompt, không npm — chỉ cảnh báo rồi boot tiếp."""
    import boot_doctor, console_ui, self_update, updater
    asked, ran = [], []
    nul = open("NUL")
    try:
        monkeypatch.setattr(sys, "stdin", nul)
        monkeypatch.setattr(console_ui, "prompt", lambda *a, **k: asked.append(a) or "")
        monkeypatch.setattr(console_ui, "npm_run", lambda *a, **k: ran.append(a))
        monkeypatch.setattr(self_update, "check_update", lambda url=None: None)
        monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "ok"))
        monkeypatch.setattr(boot_doctor, "check_9router", lambda: (True, "ok"))
        monkeypatch.setattr(updater, "check_router_compatibility",
                            lambda: {"compatible": False, "relation": "older",
                                     "local": "0.5.123", "target": "0.6.1"})
        monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (True, "ok"))
        monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (True, "ok"))
        assert boot_doctor.run_doctor(interactive=True) is True
    finally:
        nul.close()
    assert asked == [] and ran == []


def test_upgrade_prompt_defaults_to_no(monkeypatch):
    """Câu hỏi đổi bản cài (tắt router stack + npm install -g) phải là [y/N]: Enter/EOF
    không bao giờ đồng ý. test_ask_yn_defaults_no_on_eof ghi yêu cầu này từ 2026-09-23."""
    import boot_doctor, console_ui, self_update, updater
    asked, ran = [], []
    monkeypatch.setattr(boot_doctor, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(console_ui, "prompt", lambda icon, q: asked.append(q) or "")
    monkeypatch.setattr(console_ui, "npm_run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(self_update, "check_update", lambda url=None: None)
    monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (True, "ok"))
    monkeypatch.setattr(updater, "check_router_compatibility",
                        lambda: {"compatible": False, "relation": "older",
                                 "local": "0.5.123", "target": "0.6.3"})
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (True, "ok"))
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (True, "ok"))
    assert boot_doctor.run_doctor(interactive=True) is True
    assert asked == ["Nâng cấp lên v0.6.3 ngay? [y/N]: "]
    assert ran == []


def test_check_and_apply_patches_restarts_router_when_changed(monkeypatch, tmp_path):
    """Hồi quy 2026-09-23: bước [4/5] auto-apply (sau npm update ở [3/5]) ghi file xong
    mà [5/5] early-return vì cổng vẫn nghe => router chạy build cũ trong RAM, patch vô dụng.
    changed khác rỗng là bắt buộc restart."""
    from types import SimpleNamespace
    import boot_doctor, engine, updater
    monkeypatch.setattr(updater, "check_router_compatibility",
                        lambda: {"compatible": True, "relation": "match",
                                 "local": "0.5.85", "target": "0.5.85"})
    build = tmp_path / "build"
    build.mkdir()
    monkeypatch.setattr(engine, "build_dir", lambda: build)
    monkeypatch.setattr(engine, "load_patches", lambda: [])
    monkeypatch.setattr(engine, "scan",
                        lambda b, p, **k: [engine.PatchState(
                            patch=SimpleNamespace(id="p1"), state="clean",
                            applied_files=[], clean_files=[])])
    monkeypatch.setattr(engine, "apply", lambda *a, **k: ["server/x.js"])
    restarted = []
    monkeypatch.setattr(updater, "restart_router_stack_if_up",
                        lambda emit=None: restarted.append(True) or "đã khởi động lại router")
    ok, msg = boot_doctor.check_and_apply_patches()
    assert ok is True
    assert restarted == [True]
    assert "khởi động lại" in msg


def test_check_and_apply_patches_no_restart_when_build_unchanged(monkeypatch, tmp_path):
    """apply trả [] (không file nào đổi) thì không được kill router — restart vô ích."""
    from types import SimpleNamespace
    import boot_doctor, engine, updater
    monkeypatch.setattr(updater, "check_router_compatibility",
                        lambda: {"compatible": True, "relation": "match",
                                 "local": "0.5.85", "target": "0.5.85"})
    build = tmp_path / "build"
    build.mkdir()
    monkeypatch.setattr(engine, "build_dir", lambda: build)
    monkeypatch.setattr(engine, "load_patches", lambda: [])
    monkeypatch.setattr(engine, "scan",
                        lambda b, p, **k: [engine.PatchState(
                            patch=SimpleNamespace(id="p1"), state="clean",
                            applied_files=[], clean_files=[])])
    monkeypatch.setattr(engine, "apply", lambda *a, **k: [])
    monkeypatch.setattr(updater, "restart_router_stack_if_up",
                        lambda emit=None: (_ for _ in ()).throw(AssertionError("must not restart")))
    ok, msg = boot_doctor.check_and_apply_patches()
    assert ok is True


def test_invalid_confirmation_reprompts(monkeypatch):
    import console_ui
    answers = iter(["perhaps", "  CÓ  "])
    monkeypatch.setattr(console_ui, "prompt", lambda *args: next(answers))
    assert boot_doctor._ask_yn("Tiếp tục?") is True


@pytest.fixture
def boot_ready(monkeypatch):
    monkeypatch.setattr(boot_doctor, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(boot_doctor, "check_node", lambda: (True, "Node/npm đã kiểm tra"))
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (True, "9router 0.6.5"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (True, "148/148 bản vá"))
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (True, "Router đang chạy"))


def test_fresh_install_defaults_no_and_decline_stops_boot(monkeypatch, boot_ready):
    import console_ui
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (False, "Thiếu 9router"))
    asked = []
    monkeypatch.setattr(console_ui, "prompt", lambda icon, text: asked.append(text) or "")
    monkeypatch.setattr(console_ui, "npm_run", lambda *a: pytest.fail("install without approval"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: pytest.fail("patch after decline"))
    assert boot_doctor.run_doctor() is False
    assert asked and "[y/N]" in asked[0]


def test_failed_fresh_install_stops_before_patching(monkeypatch, boot_ready):
    import console_ui
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: (False, "Thiếu 9router"))
    monkeypatch.setattr(console_ui, "prompt", lambda *a: "yes")
    monkeypatch.setattr(console_ui, "npm_run", lambda *a: (False, "npm failed"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: pytest.fail("patch after failed install"))
    assert boot_doctor.run_doctor() is False


def test_install_success_rechecks_package_before_patching(monkeypatch, boot_ready):
    import console_ui
    checks = iter([(False, "missing"), (False, "still missing")])
    monkeypatch.setattr(boot_doctor, "check_9router", lambda: next(checks))
    monkeypatch.setattr(console_ui, "prompt", lambda *a: "yes")
    monkeypatch.setattr(console_ui, "npm_run", lambda *a: (True, "npm exit zero"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: pytest.fail("unverified package patched"))
    assert boot_doctor.run_doctor() is False


def test_failed_upgrade_keeps_dashboard_but_skips_patch(monkeypatch, boot_ready, capsys):
    import console_ui
    monkeypatch.setattr(boot_doctor, "current_compat", lambda: {
        "relation": "older", "local": "0.6.3", "target": "0.6.5"})
    monkeypatch.setattr(console_ui, "prompt", lambda *a: "yes")
    monkeypatch.setattr(console_ui, "npm_run", lambda *a: (False, "npm failed"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: pytest.fail("patch after failed upgrade"))
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: pytest.fail("stack start after failed upgrade"))
    assert boot_doctor.run_doctor() is True
    out = capsys.readouterr().out
    assert "npm failed" in out and "Cảnh báo" in out
    assert "Sẵn sàng" not in out


def test_disabled_self_update_respected_on_boot(monkeypatch, boot_ready):
    import self_update
    monkeypatch.setattr(self_update, "is_enabled", lambda: False)
    monkeypatch.setattr(self_update, "check_update", lambda: pytest.fail("disabled update checked"))
    assert boot_doctor.run_doctor(interactive=False) is True


def test_boot_reports_details_without_claiming_http_readiness(monkeypatch, boot_ready, capsys):
    error = "nguyên nhân " + "x" * 130 + " đuôi lỗi"
    monkeypatch.setattr(boot_doctor, "ensure_router_stack", lambda: (False, error))
    assert boot_doctor.run_doctor(interactive=False) is True
    out = capsys.readouterr().out
    assert "148/148 bản vá" in out and "đuôi lỗi" in out
    assert "Kiểm tra hoàn tất" in out and "Sẵn sàng" not in out


def test_silent_install_timeout_covers_stdout_read(monkeypatch):
    import subprocess, time
    actual_popen = subprocess.Popen
    created = []
    def fake_npm(command, **kwargs):
        if command[0] != "npm":
            return actual_popen(command, **kwargs)
        process = actual_popen([sys.executable, "-u", "-c", "import time; time.sleep(0.5)"], **kwargs)
        created.append(process)
        return process
    monkeypatch.setattr(app_paths, "which_on_path", lambda *a: "npm")
    monkeypatch.setattr(boot_doctor, "_stop_stack_for_npm", lambda *a: False)
    monkeypatch.setattr(boot_doctor, "NPM_INSTALL_TIMEOUT", 0.05, raising=False)
    monkeypatch.setattr(subprocess, "Popen", fake_npm)
    try:
        start = time.monotonic()
        ok, message = boot_doctor.install_9router()
        assert not ok and "quá thời gian" in message
        assert created[0].poll() is not None and time.monotonic() - start < 4
    finally:
        for process in created:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def test_successful_upgrade_rechecks_version_before_patch(monkeypatch, boot_ready):
    import console_ui
    compatible = {"relation": "older", "local": "0.6.3", "target": "0.6.5"}
    events = []
    monkeypatch.setattr(boot_doctor, "current_compat", lambda: compatible)
    monkeypatch.setattr(console_ui, "prompt", lambda *a: "có")
    def install(*args):
        compatible.update(relation="match", local="0.6.5")
        events.append("install")
        return True, "installed"
    def recheck():
        events.append("check")
        return True, "9router 0.6.5"
    monkeypatch.setattr(console_ui, "npm_run", install)
    monkeypatch.setattr(boot_doctor, "check_9router", recheck)
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: (events.append("patch") or True, "applied"))
    assert boot_doctor.run_doctor() is True
    assert events == ["check", "install", "check", "patch"]
    assert boot_doctor.BOOT_STATUS["router"]["ok"] is True


def test_install_wrong_version_never_patches(monkeypatch, boot_ready):
    import console_ui
    compatible = {"relation": "older", "local": "0.6.3", "target": "0.6.5"}
    monkeypatch.setattr(boot_doctor, "current_compat", lambda: compatible)
    monkeypatch.setattr(console_ui, "prompt", lambda *a: "yes")
    monkeypatch.setattr(console_ui, "npm_run", lambda *a: (True, "exit zero"))
    monkeypatch.setattr(boot_doctor, "check_and_apply_patches", lambda: pytest.fail("wrong version patched"))
    assert boot_doctor.run_doctor() is True
    assert boot_doctor.BOOT_STATUS["patches"]["ok"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows npm.cmd process tree")
def test_timeout_kills_owned_npm_tree_before_restoring_stack(monkeypatch, tmp_path):
    import subprocess, threading
    actual_popen = subprocess.Popen
    sibling = actual_popen([sys.executable, "-c", "import time; time.sleep(20)"], creationflags=subprocess.CREATE_NO_WINDOW)
    child_file = tmp_path / "child.pid"
    created, restored, lines = [], [], []
    program = ("import subprocess,sys,time,pathlib; "
               "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(20)']); "
               "pathlib.Path(sys.argv[1]).write_text(str(child.pid)); "
               "print('started',flush=True); time.sleep(20)")
    def fake_npm(command, **kwargs):
        if command[0] != "npm":
            return actual_popen(command, **kwargs)
        process = actual_popen([sys.executable, "-u", "-c", program, str(child_file)], **kwargs)
        created.append(process)
        return process
    monkeypatch.setattr(app_paths, "which_on_path", lambda *a: "npm")
    monkeypatch.setattr(boot_doctor, "_stop_stack_for_npm", lambda *a: True)
    monkeypatch.setattr(boot_doctor, "_start_stack_after_npm", lambda: restored.append(created[0].poll() is not None))
    monkeypatch.setattr(boot_doctor, "NPM_INSTALL_TIMEOUT", 1)
    monkeypatch.setattr(subprocess, "Popen", fake_npm)
    try:
        ok, msg = boot_doctor.install_9router(on_output=lines.append)
        assert not ok and "quá thời gian" in msg and lines == ["started"]
        assert restored == [True] and sibling.poll() is None
        assert not any(t.name == "npm-output" and t.is_alive() for t in threading.enumerate())
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x100000, False, int(child_file.read_text()))
        if handle:
            try:
                assert kernel.WaitForSingleObject(handle, 1000) == 0
            finally:
                kernel.CloseHandle(handle)
    finally:
        sibling.kill()
        sibling.wait(timeout=5)
        for process in created:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows taskkill failure")
def test_cleanup_failure_never_restarts_stack(monkeypatch):
    import subprocess
    from types import SimpleNamespace
    process = SimpleNamespace(pid=123456, stdout=None, returncode=None)
    process.poll = lambda: process.returncode
    process.wait = lambda timeout=None: 0
    process.kill = lambda: setattr(process, "returncode", -1)
    monkeypatch.setattr(app_paths, "which_on_path", lambda *a: "npm")
    monkeypatch.setattr(boot_doctor, "_stop_stack_for_npm", lambda *a: True)
    monkeypatch.setattr(boot_doctor, "_start_stack_after_npm", lambda: pytest.fail("cleanup incomplete"))
    monkeypatch.setattr(boot_doctor, "NPM_INSTALL_TIMEOUT", 0)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("test denial")))
    ok, msg = boot_doctor.install_9router()
    assert not ok and "Chưa xác nhận dừng" in msg


def test_missing_updater_cannot_report_stack_ready(monkeypatch):
    monkeypatch.setattr(boot_doctor, "updater", None)
    assert boot_doctor.ensure_router_stack()[0] is False


def test_background_headroom_does_not_claim_listening(monkeypatch):
    import updater
    started = []
    monkeypatch.setattr(updater, "pid_on_port", lambda port: 1234 if port == 20128 else None)
    monkeypatch.setattr(updater, "start_router_stack", lambda emit: started.append(True) or True)
    ok, message = boot_doctor.ensure_router_stack()
    assert ok and started == [True]
    assert "20128" in message and "8787" in message and "chưa lắng nghe" in message


def test_update_warning_survives_final_summary(monkeypatch, boot_ready, capsys):
    assert boot_doctor.run_doctor(interactive=False) is True
    assert boot_doctor.BOOT_STATUS["update"]["ok"] is False
    assert "Còn cảnh báo" in capsys.readouterr().out
