"""Unit tests for tray.py: pure-logic paths, no Win32 calls."""
import sys
from types import SimpleNamespace

import pytest

import tray


@pytest.mark.skipif(sys.platform == "win32",
                    reason="these are the non-Windows no-op paths")
def test_hide_console_noop_off_windows():
    assert tray.console_hwnd() == 0
    assert tray.hide_console() is False
    assert tray.show_console() is False


@pytest.mark.skipif(sys.platform == "win32",
                    reason="these are the non-Windows no-op paths")
def test_available_false_without_console():
    assert tray.available() is False


def test_trim_memory_returns_bool():
    """trim_memory không bao giờ nổ — chỉ là gợi ý nhả RAM, không được làm app sập."""
    assert isinstance(tray.trim_memory(), bool)


def test_dispatch_calls_callback_and_returns_true():
    called = []
    cbs = {1: lambda: called.append("a"), 2: lambda: called.append("b")}
    assert tray.dispatch(cbs, 2) is True
    assert called == ["b"]


def test_dispatch_unknown_id_is_noop():
    assert tray.dispatch({1: lambda: None}, 99) is False


def test_popup_menu_includes_router_between_dashboard_and_logs(monkeypatch):
    entries = []
    api = SimpleNamespace(
        CreatePopupMenu=lambda: 1,
        AppendMenuW=lambda menu, flags, cmd, label: entries.append((flags, cmd, label)),
        GetCursorPos=lambda pt: None,
        SetForegroundWindow=lambda hwnd: None,
        TrackPopupMenu=lambda *args: 5,
        DestroyMenu=lambda menu: None,
    )
    monkeypatch.setattr(tray.ctypes, "windll", SimpleNamespace(user32=api), raising=False)
    assert tray.TrayIcon("test")._show_menu() == 5
    assert entries == [
        (tray.MF_STRING, 1, "Mở Dashboard"),
        (tray.MF_STRING, 5, "Mở 9router"),
        (tray.MF_STRING, 3, "Mở System Logs"),
        (tray.MF_STRING, 2, "Hiện Console"),
        (tray.MF_SEPARATOR, 0, None),
        (tray.MF_STRING, 4, "Thoát"),
    ]


def test_router_command_does_not_collide_with_existing_commands():
    assert len({tray.ID_ROUTER, tray.ID_BROWSER, tray.ID_SHOW,
                tray.ID_LOGS, tray.ID_QUIT}) == 5


def test_on_menu_delegates_to_callbacks():
    seen = []
    icon = tray.TrayIcon("9router Patcher Manager")
    icon.callbacks = {tray.ID_SHOW: lambda: seen.append("show")}
    icon.on_menu(tray.ID_SHOW)
    assert seen == ["show"]
    icon.on_menu(999)          # unknown id: no crash, no call
    assert seen == ["show"]


def test_tray_icon_start_noop_off_windows():
    if sys.platform != "win32":
        assert tray.TrayIcon("x").start() is False


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 shell APIs")
def test_tray_available_on_windows():
    """available() không được phụ thuộc GetConsoleWindow: pytest chạy không console."""
    assert tray.available() is True


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 shell APIs")
def test_tray_icon_really_creates_shell_icon():
    """Regression: user32.GetConsoleWindow + int HWND_MESSAGE + thiếu argtypes làm
    Shell_NotifyIconW chưa bao giờ được gọi, nên [H] ẩn console mà không có icon khay."""
    icon = tray.TrayIcon("9router tray test")
    assert icon.start() is True
    try:
        assert icon.hwnd != 0
        assert icon._added is True
        assert icon._thread is not None and icon._thread.is_alive()
    finally:
        icon.stop()
    assert icon.hwnd == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 shell APIs")
def test_hide_and_show_console_return_bool_on_windows(monkeypatch):
    """Without a console, return False without raising."""
    monkeypatch.setattr(tray, "console_hwnd", lambda: 0)
    assert tray.hide_console() is False
    assert tray.show_console() is False
    assert tray.set_console_title("x") is False


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 shell APIs")
def test_console_windows_includes_root_frame():
    """Windows Terminal bọc console trong frame cha: ẩn cả hai mới mất khỏi taskbar."""
    wins = tray._console_windows()
    if tray.console_hwnd():
        assert wins and wins[0] == tray.console_hwnd()
    else:
        assert wins == []


def test_log_line_kind_unchanged_contract():
    """Nhắc: ERROR đỏ, WARN vàng, INFO trung tính — template logs.html phụ thuộc."""
    from main import log_line_kind
    assert log_line_kind("ERROR: x") == "err"
    assert log_line_kind("WARN: x") == "warn"
    assert log_line_kind("INFO: ok") == ""
