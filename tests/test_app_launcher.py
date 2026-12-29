"""Tests for main.py log config export and app launcher behavior."""
import pytest

import main


def test_get_log_config_returns_valid_uvicorn_dict():
    """get_log_config() returns expected dict structure for uvicorn."""
    cfg = main.get_log_config()
    assert isinstance(cfg, dict)
    assert cfg["version"] == 1
    assert "uvicorn" in cfg["loggers"]
    assert "formatters" in cfg
    assert "handlers" in cfg
    assert cfg["handlers"]["default"]["class"] == "logging.FileHandler"


def test_log_config_survives_consoleless_attach_mode(monkeypatch):
    """Exe chạy attach-mode: sys.stdout is None -> dictConfig + emit không được crash.

    Regression: uvicorn DefaultFormatter gọi sys.stdout.isatty() lúc khởi tạo,
    máy bạn báo 'Unable to configure formatter default' 2026-09-21.
    """
    import logging
    import logging.config
    import sys
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    logging.config.dictConfig(main.get_log_config())   # phải không raise
    logging.getLogger("uvicorn").info("consoleless probe")
    logging.shutdown()


def test_app_launcher_imports_cleanly():
    """app.py imports app, HOST, PORT without side effects."""
    import app
    assert app.HOST == "127.0.0.1"
    assert app.PORT == 20129
    assert app.app is main.app


def test_port_busy_detects_bound_port():
    """_port_busy returns True if port has listener, False if free."""
    import socket
    import app
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))   # ephemeral port ngẫu nhiên, không đụng port thật
    probe.listen(1)
    try:
        free_port = probe.getsockname()[1]
        assert app._port_busy("127.0.0.1", free_port) is True
    finally:
        probe.close()
    assert app._port_busy("127.0.0.1", free_port) is False


def test_parse_args_supports_tray():
    import app
    args = app._parse_args(["--tray"])
    assert args.tray is True
    args_default = app._parse_args([])
    assert args_default.tray is False


def test_main_tray_stays_silent_when_port_busy(monkeypatch):
    """Hồi quy 2026-09-26: lần bật thứ hai từ HKCU Run (app đã chạy trong khay)
    không được mở browser — chính thứ cờ --tray sinh ra để tránh."""
    import app
    monkeypatch.setattr(app, "_port_busy", lambda host, port: True)
    opened = []
    monkeypatch.setattr(app.webbrowser, "open", lambda url: opened.append(url))

    app.main(["--tray"])
    assert opened == []

    app.main([])
    assert len(opened) == 1


def test_main_tray_skips_browser_and_hides_console_on_free_port(monkeypatch):
    """--tray khi port rảnh: ẩn console NGAY TRƯỚC doctor, bỏ qua browser-launcher."""
    import app
    monkeypatch.setattr(app, "_port_busy", lambda host, port: False)
    hidden = []
    doctor_called = []
    monkeypatch.setattr(app, "_hide_console", lambda: hidden.append("hidden"))
    def fake_doctor(**kwargs):
        doctor_called.append(len(hidden))
        return False
    monkeypatch.setattr(app.boot_doctor, "run_doctor", fake_doctor)
    opened = []
    monkeypatch.setattr(app.webbrowser, "open", lambda url: opened.append(url))

    app.main(["--tray"])
    assert opened == []
    # _hide_console phải được gọi TRƯỚC KHI run_doctor chạy (để che suốt thời gian boot)
    assert doctor_called == [1]


def test_tray_open_router_keeps_patcher_dashboard_separate(monkeypatch):
    import threading
    import app
    opened = []
    monkeypatch.setattr(app.webbrowser, "open", opened.append)
    icon = app.tray.TrayIcon("test")
    icon.callbacks = app._tray_callbacks("http://127.0.0.1:20129", threading.Event())
    assert opened == []
    icon.on_menu(app.tray.ID_ROUTER)
    icon.on_menu(app.tray.ID_BROWSER)
    assert opened == ["http://127.0.0.1:20128", "http://127.0.0.1:20129"]


def test_restart_launcher_waits_for_parent_before_port_check(monkeypatch):
    import app
    events = []
    monkeypatch.setattr(app, "_wait_for_restart_parent", lambda pid: events.append(("wait", pid)) or True)
    monkeypatch.setattr(app, "_port_busy", lambda *a: events.append("port") or True)
    monkeypatch.setattr(app.webbrowser, "open", lambda url: None)
    app.main(["--restart-after-pid", "1234"])
    assert events == [("wait", 1234), "port"]


def test_wait_for_restart_parent_never_kills_live_process():
    import subprocess
    import sys
    import app
    process = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(0.4)"])
    try:
        assert app._wait_for_restart_parent(process.pid, timeout=0.01) is False
        assert process.poll() is None
        assert app._wait_for_restart_parent(process.pid, timeout=5) is True
    finally:
        process.wait(timeout=5)


@pytest.mark.parametrize("payload", [b'not json', b'{"ok":false}', b'{"ok":true}'])
def test_browser_readiness_rejects_unrelated_http_response(monkeypatch, payload):
    import io
    import app
    opened, logs = [], []
    monkeypatch.setattr(app.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(payload))
    monkeypatch.setattr(app.webbrowser, "open", opened.append)
    monkeypatch.setattr(app, "log_boot", logs.append)
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    assert app._open_browser_when_ready("http://127.0.0.1:20129", timeout=0.01) is False
    assert opened == []
    assert logs and "Dashboard" in logs[-1]


def test_browser_readiness_uses_cheap_status_endpoint(monkeypatch):
    import io
    import json
    import app
    requested, opened = [], []
    def response(url, **kwargs):
        requested.append(url)
        return io.BytesIO(json.dumps({"ok": True, "instance": app.PATCHER_INSTANCE, "app_version": app.version.APP_VERSION}).encode())
    monkeypatch.setattr(app.urllib.request, "urlopen", response)
    monkeypatch.setattr(app.webbrowser, "open", opened.append)
    assert app._open_browser_when_ready("http://127.0.0.1:20129") is True
    assert requested == ["http://127.0.0.1:20129/api/self-update/status"]
    assert opened == ["http://127.0.0.1:20129"]


def test_doctor_exception_aborts_before_server(monkeypatch):
    import app
    monkeypatch.setattr(app, "_port_busy", lambda *a: False)
    monkeypatch.setattr(app.boot_doctor, "run_doctor", lambda **k: (_ for _ in ()).throw(RuntimeError("doctor exploded")))
    logs = []
    monkeypatch.setattr(app.boot_doctor, "log_boot", logs.append)
    monkeypatch.setattr(app.uvicorn, "Config", lambda *a, **k: pytest.fail("server started after doctor failure"))
    app.main([])
    assert "doctor exploded" in logs[-1]


@pytest.mark.parametrize("tray_mode", [False, True])
@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("router_up", [False, True])
@pytest.mark.parametrize("scan_ok", [False, True])
def test_main_reports_readiness_and_real_stack_status(monkeypatch, capsys, tray_mode, ready, router_up, scan_ok):
    from types import SimpleNamespace
    import app
    events = []
    server = SimpleNamespace(run=lambda: None, should_exit=False)
    monkeypatch.setattr(app, "_port_busy", lambda host, port: (port == 20128 and router_up) or (port == 8787 and not router_up))
    monkeypatch.setattr(app.boot_doctor, "run_doctor", lambda **k: True)
    monkeypatch.setattr(app.uvicorn, "Config", lambda *a, **k: None)
    monkeypatch.setattr(app.uvicorn, "Server", lambda *a: server)
    monkeypatch.setattr(app, "get_log_config", lambda: {})
    monkeypatch.setattr(app.tray, "available", lambda: False)
    monkeypatch.setattr(app.tray, "set_console_title", lambda *a: None)
    monkeypatch.setattr(app, "_hide_console", lambda: events.append("hidden"))
    monkeypatch.setattr(app, "log_boot", lambda msg: None)
    monkeypatch.setattr(app, "_open_browser_when_ready", lambda url, **k: events.append(("ready", k)) or ready)
    monkeypatch.setattr(app, "_console_banner", lambda url: events.append("banner"))
    monkeypatch.setattr(main, "dashboard_scan", lambda: {"ok": scan_ok, "error": "scan failed", "states": [SimpleNamespace(state="applied"), SimpleNamespace(state="clean")]})
    monkeypatch.setattr(app.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    app.main(["--tray"] if tray_mode else [])
    output = capsys.readouterr().out
    assert ("Dashboard sẵn sàng" in output) is ready
    assert ("banner" in events) is ready
    assert ("ready", {"open_browser": not tray_mode}) in events
    if ready:
        assert f"Router :20128 {'đang lắng nghe' if router_up else 'chưa lắng nghe'}" in output
        assert f"Headroom :8787 {'chưa lắng nghe' if router_up else 'đang lắng nghe'}" in output
        assert ("Patch 1/2 đã áp dụng" in output) is scan_ok
        assert ("Patch chưa xác định" in output) is not scan_ok
        assert "Enter" not in output
    else:
        assert server.should_exit is True


def test_browser_readiness_logs_connection_error_without_opening(monkeypatch):
    import app
    logs = []
    def refused(*args, **kwargs):
        raise ConnectionRefusedError("local test refusal")
    monkeypatch.setattr(app.urllib.request, "urlopen", refused)
    monkeypatch.setattr(app.webbrowser, "open", lambda url: pytest.fail("dead browser opened"))
    monkeypatch.setattr(app, "log_boot", logs.append)
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    assert app._open_browser_when_ready("http://127.0.0.1:20129", timeout=0.01) is False
    assert "ConnectionRefusedError: local test refusal" in logs[-1]

def test_browser_launch_error_does_not_undo_http_readiness(monkeypatch):
    import io
    import json
    import app
    calls, logs = [], []
    monkeypatch.setattr(app, "log_boot", logs.append)
    payload = {"ok": True, "instance": app.PATCHER_INSTANCE, "app_version": app.version.APP_VERSION}
    monkeypatch.setattr(app.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps(payload).encode()))
    def fail_open(url):
        calls.append(url)
        raise OSError("browser unavailable")
    monkeypatch.setattr(app.webbrowser, "open", fail_open)
    monkeypatch.setattr(app.time, "sleep", lambda _: pytest.fail("HTTP retried after browser error"))
    assert app._open_browser_when_ready("http://127.0.0.1:20129") is True
    assert calls == ["http://127.0.0.1:20129"]
    assert "browser unavailable" in logs[-1]


def test_boot_patch_warning_is_shown_in_wrapped_status(monkeypatch):
    from types import SimpleNamespace
    import app
    events = []
    server = SimpleNamespace(run=lambda: None, should_exit=False)
    monkeypatch.setattr(app, "_port_busy", lambda *a: False)
    monkeypatch.setattr(app.boot_doctor, "run_doctor", lambda **k: True)
    monkeypatch.setattr(app.boot_doctor, "BOOT_STATUS", {"patches": {"ok": False, "detail": "Patch scan warning"}})
    monkeypatch.setattr(app.uvicorn, "Config", lambda *a, **k: None)
    monkeypatch.setattr(app.uvicorn, "Server", lambda *a: server)
    monkeypatch.setattr(app, "get_log_config", lambda: {})
    monkeypatch.setattr(app.tray, "available", lambda: False)
    monkeypatch.setattr(app.tray, "set_console_title", lambda *a: None)
    monkeypatch.setattr(app, "_open_browser_when_ready", lambda *a, **k: True)
    monkeypatch.setattr(app, "_console_banner", lambda *a: None)
    monkeypatch.setattr(app.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    import console_ui
    monkeypatch.setattr(console_ui, "status_line", events.append)
    monkeypatch.setattr(main, "dashboard_scan", lambda: {"ok": True, "states": []})
    app.main([])
    assert any("Patch scan warning" in line for line in events)
