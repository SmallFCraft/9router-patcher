"""9router Patch Manager Desktop Application Launcher.

Target entry point cho Nuitka onefile executable.
Khởi động uvicorn server trên 127.0.0.1:20129 và tự động mở trình duyệt web.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn
import boot_doctor
import tray
import version
from boot_doctor import log_boot
from main import HOST, PORT, ROUTER_PORT, PATCHER_INSTANCE, app, get_log_config
from updater import HEADROOM_PORT


def _fatal(msg: str) -> None:
    """Không có console nào để in traceback khi exe khởi động hỏng: hộp thoại là
    cách duy nhất user thấy lỗi, nếu không mọi lỗi boot đều thành 'bấm không thấy gì'."""
    try:
        ctypes.windll.user32.MessageBoxW(None, msg, "9router Patcher Manager", 0x10)
    except Exception:
        pass


def _hide_console() -> None:
    """Ẩn hẳn cửa sổ console — delegate sang tray.hide_console()."""
    tray.hide_console()


def _console_banner(url: str) -> None:
    """Khối hướng dẫn một lần lúc khởi động — in lại mỗi lệnh chỉ làm console trôi.

    Không lặp tên app/version ở đây: boot doctor vừa in header, hai khối giống nhau
    chỉ tổ chiếm chỗ. Hai dòng URL giữ nguyên chứ không gộp `(dashboard · /logs)`:
    cả hai địa chỉ phải copy được nguyên vẹn.
    """
    import console_ui
    console_ui.enable_vt()
    try:
        console_ui.panel(
            [("Dashboard", url), ("Logs", f"{url}/logs")],
            keys=[("Enter", "Mở Dashboard"), ("L", "Xem Logs"),
                  ("H", "Ẩn Console"), ("Q", "Thoát")],
        )
    except OSError:
        # Console exe onefile (--windows-console-mode=force) thỉnh thoảng từ chối
        # write với OSError 22 (bug 2026-10-10: status_line ném tương tự). Banner
        # chỉ trang trí — nuốt lỗi để boot tiếp tục, dashboard vẫn sống.
        pass


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse đối số dòng lệnh của launcher."""
    parser = argparse.ArgumentParser(
        prog="9router-patch.exe",
        description="9router Patch Manager",
    )
    parser.add_argument(
        "-v", "--version",
        action="version",
        version=f"%(prog)s {version.APP_VERSION}",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bỏ qua kiểm tra port bận, ép chạy lại doctor + server",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Khởi động ẩn trực tiếp vào khay hệ thống, không mở trình duyệt",
    )
    parser.add_argument("--restart-after-pid", type=int, default=0, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def _tray_callbacks(url: str, shutdown_event: threading.Event) -> dict:
    return {
        tray.ID_BROWSER: lambda: webbrowser.open(url),
        tray.ID_ROUTER: lambda: webbrowser.open(f"http://{HOST}:{ROUTER_PORT}"),
        tray.ID_LOGS: lambda: webbrowser.open(f"{url}/logs"),
        tray.ID_SHOW: tray.show_console,
        tray.ID_QUIT: shutdown_event.set,
    }


def _handle_console_command(cmd: str, url: str) -> bool:
    """Xử lý lệnh console tương tác (Enter, L, H, Q).

    Trả về True nếu ứng dụng tiếp tục chạy, False nếu yêu cầu thoát (Q).
    """
    key = cmd.strip().lower()
    if key == "":
        webbrowser.open(url)
    elif key == "l":
        webbrowser.open(f"{url}/logs")
    elif key == "h":
        _hide_console()
    elif key == "q":
        return False
    return True


def _read_console_line(prompt: str, stop: threading.Event) -> str | None:
    """Đọc một dòng console, trả None ngay khi `stop` được set.

    Khi chạy console thật (isatty): dùng msvcrt để poll non-blocking, nhờ vậy
    menu khay hệ thống 'Thoát' thoát app ngay lập tức mà không phải đợi gõ Enter.
    Khi chạy pipe/detached (!isatty): dùng readline chuẩn.
    """
    sys.stdout.write(prompt)
    sys.stdout.flush()

    if not (sys.stdin and sys.stdin.isatty()):
        # pipe/detached: readline chặn vô hạn nên đọc trên thread nền và poll stop —
        # nút Thoát ở khay vẫn thoát được; EOF (pipe đóng) trả None, caller giữ server.
        if stop.is_set():
            return None
        box: list = []

        def _read() -> None:
            try:
                box.append(sys.stdin.readline())
            except Exception:
                box.append("")

        reader = threading.Thread(target=_read, name="console-stdin-reader", daemon=True)
        reader.start()
        while reader.is_alive():
            if stop.wait(0.05):
                return None
        if stop.is_set():
            return None
        line = box[0] if box else ""
        return line.rstrip("\r\n") if line else None

    try:
        import msvcrt
    except ImportError:
        try:
            return input()
        except (EOFError, KeyboardInterrupt):
            return None

    chars: list[str] = []
    while not stop.is_set():
        if not msvcrt.kbhit():
            time.sleep(0.05)
            continue
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):     # mã tiền tố phím đặc biệt: nuốt phím thứ hai
            msvcrt.getwch()
            continue
        if ch in ("\r", "\n"):
            sys.stdout.write("\n")
            sys.stdout.flush()
            return "".join(chars)
        if ch == "\x08":
            if chars:
                chars.pop()
                sys.stdout.write("\b \b")
                sys.stdout.flush()
            continue
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch >= " ":
            chars.append(ch)
            sys.stdout.write(ch)
            sys.stdout.flush()
    return None


def _port_busy(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _wait_for_restart_parent(pid: int, timeout: float = 30.0) -> bool:
    """Wait for the prior patcher process before doctor binds its dashboard port."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE, no terminate rights
        if not handle:
            return ctypes.get_last_error() == 87  # process already exited
        try:
            return kernel.WaitForSingleObject(handle, int(timeout * 1000)) == 0
        finally:
            kernel.CloseHandle(handle)
    import os
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def _open_browser_when_ready(url: str, timeout: float = 10.0, *, open_browser: bool = True) -> bool:
    """Chỉ báo sẵn sàng khi HTTP trả đúng trạng thái của instance này."""
    deadline = time.monotonic() + timeout
    error = "hết thời gian chờ"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/self-update/status", timeout=0.5) as response:
                status = json.load(response)
            if (not isinstance(status, dict) or status.get("ok") is not True
                    or status.get("instance") != PATCHER_INSTANCE
                    or status.get("app_version") != version.APP_VERSION):
                raise ValueError("phản hồi HTTP không phải trạng thái dashboard hiện tại")
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            time.sleep(0.2)
            continue
        if open_browser:
            try:
                if webbrowser.open(url) is False:
                    log_boot("Không mở được trình duyệt; Dashboard vẫn sẵn sàng.")
            except Exception as exc:
                log_boot(f"Không mở được trình duyệt: {type(exc).__name__}: {exc}")
        return True
    message = f"Dashboard chưa sẵn sàng: {error}"
    log_boot(message)
    import console_ui
    console_ui.status_line(message)
    return False


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    if args.restart_after_pid:
        if not _wait_for_restart_parent(args.restart_after_pid):
            print("Không thể chờ tiến trình patcher cũ thoát; không khởi động instance mới.")
            return
    url = f"http://{HOST}:{PORT}"

    # Console mặc định (cp437/cp1252) không in được tiếng Việt — ép UTF-8,
    # lỗi ký tự thay bằng "?" thay vì làm sập app.
    try:
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    # 1. Nếu port 20129 đã có tiến trình khác lắng nghe: mở trình duyệt và thoát ngay,
    # KHÔNG chạy doctor để tránh lần bật thứ hai auto-apply/restart stack đè lên app đang chạy.
    # --force bỏ qua nhánh này (dùng khi bản cũ đang chạy và muốn chạy bản mới).
    if _port_busy(HOST, PORT):
        if not args.force:
            # --tray: lần bật thứ hai từ HKCU Run lúc Windows logon, app đã chạy sẵn trong
            # khay — mở browser ở đây đúng thứ cờ này sinh ra để tránh.
            if args.tray:
                log_boot("Port bận — instance đang chạy, giữ im lặng (--tray).")
            else:
                print(f"Port {PORT} đã được sử dụng. Mở dashboard trong trình duyệt...")
                print("(Dùng --force để chạy lại doctor + server bất chấp port đang bận.)")
                webbrowser.open(url)
            return
        print(f"Port {PORT} đang bận nhưng --force được bật — chạy doctor rồi thử khởi động.")

    # 2. Chạy preflight startup doctor trước khi server khởi động.
    # Chỉ interactive khi stdin là TTY (console thật): stdin đóng/pipe mà vẫn True
    # thì prompt (Y/n) mặc định đồng ý sẽ tự npm install -g khi không có người.
    # --tray: ẩn console ngay đầu để logon không hiện cửa sổ suôt quá trình doctor;
    # doctor chỉ gọi show_console một lần khi thật sự cần hỏi (thiếu Node/9router).
    if args.tray:
        _hide_console()
    try:
        kwargs = {"interactive": bool(sys.stdin and sys.stdin.isatty())}
        if args.tray:
            def _show_for_prompt() -> None:
                if tray.available():
                    tray.show_console()
            kwargs["on_interactive_needed"] = _show_for_prompt
        ok = boot_doctor.run_doctor(**kwargs)
        if not ok:
            return
    except Exception as e:
        boot_doctor.log_boot(f"Lỗi khi chạy boot_doctor: {e}")
        return

    # 3. Chạy uvicorn trong thread nền với shutdown event
    config = uvicorn.Config(
        app,
        host=HOST,
        port=PORT,
        log_config=get_log_config(),
    )
    server = uvicorn.Server(config)
    shutdown_event = threading.Event()

    def run_server():
        server.run()
        shutdown_event.set()

    server_thread = threading.Thread(target=run_server, name="uvicorn-server", daemon=True)
    server_thread.start()

    # 4. Xác nhận HTTP trước khi báo sẵn sàng hoặc mở trình duyệt.
    if not _open_browser_when_ready(url, open_browser=not args.tray):
        server.should_exit = True
        server_thread.join(timeout=3.0)
        return
    if args.tray:
        log_boot("Khởi động ở chế độ khay hệ thống (--tray), không mở trình duyệt.")
        if tray.available():
            _hide_console()

    import console_ui
    console_ui.status_line("Dashboard sẵn sàng")
    for name, port in (("Router", ROUTER_PORT), ("Headroom", HEADROOM_PORT)):
        state = "đang lắng nghe" if _port_busy(HOST, port) else "chưa lắng nghe"
        console_ui.status_line(f"{name} :{port} {state}")
    try:
        from main import dashboard_scan
        scan = dashboard_scan()
        if not scan["ok"]:
            raise RuntimeError(scan.get("error") or "scan unavailable")
        states = scan["states"]
        n_ok = sum(1 for state in states if state.state == "applied")
        console_ui.status_line(f"Patch {n_ok}/{len(states)} đã áp dụng")
    except Exception as exc:
        log_boot(f"Không kiểm tra được trạng thái patch: {exc}")
        console_ui.status_line("Patch chưa xác định — xem log")
    for name, label in (("node", "Node.js/npm"), ("router", "9router"),
                        ("patches", "Patch"), ("stack", "Router/Headroom")):
        status = boot_doctor.BOOT_STATUS.get(name)
        if status and not status["ok"]:
            console_ui.status_line(f"Cảnh báo {label}: {status['detail']}")

    # 5. Giữ console tương tác trên main thread + tray icon khi ẩn
    tray.set_console_title(f"9router Patcher Manager v{version.APP_VERSION}")
    _console_banner(url)
    tray_icon = None
    if tray.available():
        tray_icon = tray.TrayIcon(f"9router Patcher Manager v{version.APP_VERSION}",
                                  icon_path=(Path(__file__).parent / "assets" / "app.ico"))
        tray_icon.callbacks = _tray_callbacks(url, shutdown_event)
        try:
            if tray_icon.start():
                log_boot("Tray icon sẵn sàng — ấn [H] để ẩn console về khay.")
            else:
                tray_icon = None
        except Exception:
            tray_icon = None

    # stdin không tương tác (redirect/pipe đóng): không đọc stdin, nếu không EOF
    # lúc boot làm dashboard tắt ngay. Chỉ thoát loop khi user gõ Q hoặc Quit ở khay.
    interactive = bool(sys.stdin and sys.stdin.isatty())
    if not interactive:
        try:
            shutdown_event.wait()
        except KeyboardInterrupt:
            pass
        finally:
            if tray_icon is not None:
                tray_icon.stop()
            server.should_exit = True
            server_thread.join(timeout=3.0)
        return
    try:
        while not shutdown_event.is_set():
            try:
                import console_ui
                cmd = _read_console_line(console_ui.prompt_label(), shutdown_event)
            except KeyboardInterrupt:
                break
            except OSError:
                # Console exe onefile teardown giữa chừng (process bị terminate, msvcrt
                # write vào handle đã đóng) — nuốt như _console_banner, thoát sạch.
                break
            if cmd is None:
                # shutdown_event đã set (khay Thoát) — thoát loop
                break
            state = _handle_console_command(cmd, url)
            if state is False:
                break
            # "9router > " chỉ nhắc lệnh; hướng dẫn đã in một lần ở banner trên.
    except KeyboardInterrupt:
        pass
    finally:
        if tray_icon is not None:
            tray_icon.stop()
        server.should_exit = True
        server_thread.join(timeout=3.0)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # exe attach-mode: stdout rỗng, không hộp thoại = lỗi im lặng
        _fatal(f"Không thể khởi động 9router Patcher Manager:\n\n{e}\n\n"
               f"{traceback.format_exc()}")
        raise
