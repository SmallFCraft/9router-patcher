"""Startup preflight doctor and environment preparation for 9router Patch Manager."""
from __future__ import annotations

import collections
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import app_paths
import engine
import version
try:
    import updater
except ImportError:
    updater = None

_BOOT_LOGS = collections.deque(maxlen=500)
SILENT_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

def log_boot(msg: str) -> None:
    timestamp = time.strftime("%H:%M:%S")
    line = f"[{timestamp}] {msg}"
    _BOOT_LOGS.append(line)
    try:
        log_file = app_paths.get_log_dir() / "boot.log"
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def get_boot_logs() -> list[str]:
    return list(_BOOT_LOGS)

def clear_boot_logs() -> None:
    # File wiped by main.py._wipe_file so the emptied count and freed bytes stay accurate.
    _BOOT_LOGS.clear()

def check_node() -> tuple[bool, str]:
    node = app_paths.which_on_path("node")
    npm = app_paths.which_on_path("npm.cmd") or app_paths.which_on_path("npm")
    if not (node and npm):
        msg = "Thiếu Node.js hoặc npm. Vui lòng cài đặt bản LTS từ https://nodejs.org/"
        log_boot(f"ERROR: {msg}")
        return False, msg
    try:
        r = subprocess.run([node, "--version"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=5,
                           creationflags=SILENT_FLAGS)
        ver = r.stdout.strip()
        if r.returncode != 0 or not ver:
            msg = f"node --version lỗi (exit {r.returncode}) — cài lại Node.js LTS"
            log_boot(f"ERROR: {msg}")
            return False, msg
        msg = f"Node.js {ver} & npm sẵn sàng"
        log_boot(f"OK: {msg} — {node}")     # hai bản Node trên một máy: boot.log phải gọi tên bản được dùng
        return True, msg
    except Exception as e:
        msg = f"Không kiểm tra được phiên bản Node.js: {e}"
        log_boot(f"ERROR: {msg}")
        return False, msg

def current_compat() -> dict | None:
    """Compat local↔target, None khi không dò được. Một chỗ duy nhất gọi
    updater.check_router_compatibility — check_9router() và run_doctor() dùng chung."""
    if not updater:
        return None
    try:
        return updater.check_router_compatibility()
    except Exception:
        return None


def check_9router() -> tuple[bool, str]:
    """9router toàn cục đã cài chưa, và có bản npm mới hơn không.

    KHÔNG tự npm update lúc boot: bản mới thường đổi minify, anchor cũ chết theo
    (đo 2026-09-22: ua-messages unknown trên 0.5.85). Chỉ báo có bản mới, để người
    dùng chạy /update (có dry-run gate) khi sẵn sàng.
    """
    try:
        idir = engine.install_dir()
        ver = updater.current_version() if updater else "unknown"
        msg = f"9router v{ver} đã cài đặt tại {idir.name}"
        compat = current_compat()
        if compat:
            relation = compat.get("relation")
            target = compat.get("target", "")
            if relation == "older":
                msg += f" (cũ hơn bản vá v{target} — nâng cấp lên v{target} để patch khớp)"
            elif relation == "newer":
                msg += f" (mới hơn bản vá v{target} — patch chưa kiểm chứng, không tự áp dụng)"
        else:
            latest = ""
            if updater:
                try:
                    latest = updater.latest_version()
                except Exception:
                    latest = ""
            if ver != "unknown" and latest and latest != ver:
                msg += f" (npm có bản {latest} — vào Dashboard → cập nhật an toàn)"
        # msg chỉ in tên thư mục ("9router") cho gọn UI; log ghi đủ đường dẫn để nhận ra
        # patcher đang đọc nhầm bản cài (hai bản Node = hai `npm root -g`).
        log_boot(f"OK: {msg} — {idir}")
        return True, msg
    except Exception:
        msg = "Chưa phát hiện gói 9router toàn cục"
        log_boot(f"WARN: {msg}")
        return False, msg

def _stack_emit(ev) -> None:
    log_boot(str(ev.get("text", "")) if isinstance(ev, dict) else str(ev))


def _stop_stack_for_npm(on_output=None) -> bool:
    """Tắt router stack trước npm: process đang giữ file app/ → EBUSY rename
    (đo 2026-09-22: npm exit 4294963214 khi router còn nghe :20128).
    True = đã tắt, caller bật lại sau npm."""
    if not updater:
        return False
    pid_on_port = getattr(updater, "pid_on_port", None)
    try:
        running = callable(pid_on_port) and (
            pid_on_port(20128) is not None or pid_on_port(8787) is not None)
    except Exception:
        running = False
    if not running:
        return False
    log_boot("Tắt router stack trước khi npm (tránh EBUSY)...")
    if on_output:
        on_output("Tắt router stack trước khi cài đặt...")
    stop_fn = getattr(updater, "stop_router_stack", None)
    if not callable(stop_fn):
        return False
    try:
        stop_fn(_stack_emit)
    except Exception as e:          # tắt hụt thì npm sẽ báo — không chặn ở đây
        log_boot(f"WARN: tắt router stack lỗi: {e}")
    return True


def _start_stack_after_npm() -> None:
    if not updater:
        return
    start_fn = getattr(updater, "start_router_stack", None)
    if not callable(start_fn):
        return
    try:
        ok = start_fn(_stack_emit)
        log_boot(f"Bật lại router stack: {'OK' if ok else 'THẤT BẠI — xem logs/'}")
    except Exception as e:
        log_boot(f"ERROR: bật lại router stack lỗi: {e}")


def _ask_yn(question: str, default: bool = False) -> bool:
    """Hỏi (Y/n) hoặc (y/N) theo style console.

    EOF / stdin đóng (chạy detached, pipe, task scheduler) → trả `default`.
    Mặc định `False`: câu hỏi ở đây dẫn tới `npm install -g` đổi bản cài toàn cục,
    không được tự đồng ý khi không có người ngồi trước máy.
    """
    import console_ui
    suffix = " [Y/n]: " if default else " [y/N]: "
    ans = console_ui.prompt("?", question + suffix).strip().lower()
    if not ans:                     # EOF hoặc Enter suông
        return default
    return ans in ("y", "yes")


def _stdin_is_tty() -> bool:
    """stdin có phải console thật (có người gõ được) không — cổng duy nhất của mọi prompt.

    Hỏi `isatty()` là không đủ: trên Windows nó trả True cho mọi thiết bị ký tự, kể cả
    NUL — stdin của process không có console (DEVNULL, detached, no-window). Đo
    2026-12-13: boot exe với stdin=NUL → doctor coi là có người, hỏi "Nâng cấp lên
    v0.6.1 ngay?", đọc EOF thành Enter → npm install -g + restart router vô chủ.
    `GetConsoleMode` chỉ thành công với handle console thật (NUL và pipe: lỗi 6).
    """
    try:
        if not (sys.stdin and sys.stdin.isatty()):
            return False
        if sys.platform != "win32":
            return True
        import ctypes
        import msvcrt
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        mode = wintypes.DWORD()
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        return bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    except Exception:
        return False


def install_9router(on_output=None) -> tuple[bool, str]:
    npm = app_paths.which_on_path("npm.cmd") or app_paths.which_on_path("npm")
    if not npm:
        return False, "Không tìm thấy npm để cài đặt"
    target = getattr(engine, "target_version", lambda: "0.5.85")()
    stopped = _stop_stack_for_npm(on_output)
    tail: list[str] = []
    log_boot(f"Bắt đầu cài đặt 9router@{target} toàn cục qua npm...")
    cmd = [npm, "install", "-g", f"9router@{target}"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL,
                                text=True, bufsize=1, creationflags=SILENT_FLAGS)
        if proc.stdout:
            for line in iter(proc.stdout.readline, ""):
                cleaned = line.strip()
                if cleaned:
                    tail.append(cleaned)
                    log_boot(f"npm: {cleaned}")
                    if on_output:
                        on_output(cleaned)
            proc.stdout.close()
        try:
            proc.wait(timeout=300)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
            err = "npm install quá thời gian 300s — đã hủy tiến trình"
            log_boot(f"ERROR: {err}")
            return False, err
        if proc.returncode == 0:
            log_boot(f"Cài đặt 9router@{target} thành công")
            return True, f"Cài đặt 9router@{target} thành công"
        err = f"npm cài 9router@{target} thất bại (exit {proc.returncode})"
        if tail:
            err += ": " + " | ".join(tail[-3:])
        if any("EBUSY" in t for t in tail):
            err += " — file đang bị process giữ (router chưa tắt hẳn?)"
        log_boot(f"ERROR: {err}")
        return False, err
    except Exception as e:
        err = f"Lỗi trong quá trình cài đặt 9router: {e}"
        log_boot(f"ERROR: {err}")
        return False, err
    finally:
        if stopped:
            _start_stack_after_npm()

def check_and_apply_patches(on_output=None) -> tuple[bool, str]:
    try:
        compat = current_compat()
        relation = (compat or {}).get("relation")
        if compat and relation in ("newer", "older"):
            direction = "mới hơn" if relation == "newer" else "cũ hơn"
            action = ("hạ cấp về" if relation == "newer"
                      else "nâng cấp lên")
            msg = (f"9router v{compat['local']} {direction} bản vá "
                   f"(v{compat['target']}) — {action} v{compat['target']} "
                   f"trước khi apply để tránh lỗi")
            log_boot(f"WARN: {msg}")
            return False, msg
        build_path = engine.build_dir()
        if not build_path.exists():
            return False, "Thư mục build 9router không tồn tại"
        patches = engine.load_patches()
        states = engine.scan(build_path, patches)
        unapplied = [s.patch.id for s in states if s.state != "applied"]
        if not unapplied:
            msg = f"{len(patches)}/{len(patches)} Patches đã áp dụng"
            log_boot(f"OK: {msg}")
            return True, msg
        log_boot(f"Phát hiện {len(unapplied)} patch chưa áp dụng. Bắt đầu auto-apply...")
        if on_output:
            on_output(f"Đang tự động áp dụng {len(unapplied)} patch...")
        changed = engine.apply(build_path, patches)
        n = len(unapplied)
        msg = f"Đã áp dụng thành công {n} patches ({len(changed)} files thay đổi)"
        log_boot(f"OK: {msg}")
        if changed and updater:
            # Router cũ còn nghe :20128 giữ build cũ trong RAM — bước [5/5] sẽ
            # early-return vì cổng vẫn nghe, nên restart ngay tại đây.
            restart_fn = getattr(updater, "restart_router_stack_if_up", None)
            if callable(restart_fn):
                rmsg = restart_fn(lambda ev: log_boot(str(ev.get("text", ""))))
                log_boot(f"OK: {rmsg}")
                msg = f"{msg}. {rmsg}"
        return True, msg
    except Exception as e:
        err = f"Lỗi khi kiểm tra/áp dụng patch: {e}"
        log_boot(f"ERROR: {err}")
        return False, err

def ensure_router_stack(on_output=None) -> tuple[bool, str]:
    if not updater:
        return True, "updater module không có sẵn"
    try:
        r_up = updater.pid_on_port(20128) is not None
        h_up = updater.pid_on_port(8787) is not None
        if r_up and h_up:
            msg = "Router stack đang chạy (port 20128 & 8787)"
            log_boot(f"OK: {msg}")
            return True, msg
        log_boot("Khởi động router stack trong nền...")
        if on_output:
            on_output("Khởi động proxy router trong nền...")
        ok = updater.start_router_stack(lambda ev: log_boot(str(ev.get("text", ""))))
        return ok, "Đã khởi động router stack" if ok else "Không thể khởi động router stack"
    except Exception as e:
        err = f"Lỗi khởi động router stack: {e}"
        log_boot(f"ERROR: {err}")
        return False, err

def run_doctor(interactive: bool = True,
               on_interactive_needed: Callable[[], None] | None = None) -> bool:
    """Doctor lúc khởi động: 5 bước, mỗi bước một dòng `nhãn ... badge`.

    Chặn boot chỉ ở bước 1 (thiếu node) và bước 2 (thiếu 9router, non-interactive);
    các bước còn lại lỗi thì chỉ CẢNH BÁO — vào được dashboard hãy sửa sau.

    Quy tắc prompt: câu hỏi đổi bản cài toàn cục chỉ hiện khi stdin là TTY
    (console thật — xem `_stdin_is_tty`; NUL của process không console không tính)
    và mặc định trả lời No. stdin đóng (task scheduler, pipe, detached) → coi như
    non-interactive, KHÔNG tự npm khi không có người xác nhận (đo 2026-09-23,
    2026-12-13).

    `on_interactive_needed`: callback gọi một lần trước khi hỏi user (dùng khi chạy
    --tray mà console đang bị ẩn — hiện lại cửa sổ để user thấy câu hỏi).
    """
    import console_ui
    console_ui.enable_vt()
    console_ui.header("9router Patch Manager", f"v{version.APP_VERSION}")
    g = console_ui.glyphs()
    can_ask = interactive and _stdin_is_tty()

    def _prepare_prompt() -> None:
        if on_interactive_needed:
            try:
                on_interactive_needed()
            except Exception:
                pass

    # 1. Tự cập nhật exe (đồng bộ) — có bản mới thì swap + restart ngay.
    console_ui.step_begin("[1/5]", "Kiểm tra bản cập nhật")
    try:
        import self_update
        meta = self_update.check_update()
        if meta is None:
            console_ui.step_end("Bỏ qua", "warn")
        elif not meta["has_update"]:
            console_ui.step_end("Mới nhất", "info")
        else:
            res = console_ui.download_run(
                f"Tải bản cập nhật v{meta['version']}",
                lambda on_progress=None: self_update.download_and_swap(meta, on_progress=on_progress),
                log_boot,
            )
            if res["ok"]:
                console_ui.step_end(f"Đã cập nhật v{meta['version']}", "info", "khởi động lại...")
                self_update.restart_self()
            else:
                console_ui.step_end("Cảnh báo", "warn", (res.get("error") or "")[:60])
    except Exception as e:              # noqa: BLE001 - cập nhật lỗi không được chặn boot
        console_ui.step_end("Cảnh báo", "warn", f"{type(e).__name__}: {e}"[:60])

    # 2. Node.js & npm — thiếu là không chạy được gì.
    console_ui.step_begin("[2/5]", "Kiểm tra Node.js & npm")
    ok, msg = check_node()
    if ok:
        console_ui.step_end("OK", "ok")
    else:
        console_ui.step_end("Thiếu", "bad")
        console_ui.detail(g["warn"], msg)
        if can_ask:
            _prepare_prompt()
            input("  Nhấn Enter để thoát...")
        return False

    # 3. 9router toàn cục — thiếu thì hỏi cài; cũ hơn bản vá thì hỏi nâng cấp.
    console_ui.step_begin("[3/5]", "Kiểm tra 9router toàn cục")
    ok, msg = check_9router()
    compat = current_compat()
    relation = (compat or {}).get("relation")

    if not ok:
        if not can_ask:
            console_ui.step_end("Thiếu", "bad")
            return False
        _prepare_prompt()
        console_ui.step_end("Chưa cài", "warn")
        console_ui.detail(g["info"], msg)
        if _ask_yn("9router chưa được cài đặt. Cài toàn cục qua npm?", default=True):
            console_ui.npm_run(getattr(engine, "target_version", lambda: "0.5.85")(),
                               install_9router, log_boot)
        else:
            console_ui.detail(g["skip"], "Bỏ qua cài đặt 9router.")
    elif relation == "older" and can_ask:
        _prepare_prompt()
        target = compat.get("target", engine.target_version())
        local_v = compat.get("local", "cũ")
        console_ui.step_end("Cần cập nhật", "warn")
        console_ui.detail(g["warn"], f"Đã cài v{local_v}, bản hỗ trợ v{target} — patch chưa áp được.")
        # default No: nâng cấp = tắt router stack + npm install -g, chỉ "y" mới chạy.
        if _ask_yn(f"Nâng cấp lên v{target} ngay?", default=False):
            console_ui.npm_run(target, install_9router, log_boot)
        else:
            console_ui.detail(g["skip"], f"Giữ v{local_v} — bỏ qua patch.")
    elif relation == "older":
        target = compat.get("target", engine.target_version())
        local_v = compat.get("local", "cũ")
        console_ui.step_end("Cần cập nhật", "warn")
        console_ui.detail(g["warn"], f"Đã cài v{local_v}, bản hỗ trợ v{target} — vào Dashboard để nâng cấp.")
    elif relation == "newer":
        target = compat.get("target", engine.target_version())
        local_v = compat.get("local", "")
        console_ui.step_end("Lệch version", "warn")
        console_ui.detail(g["warn"], f"Đã cài v{local_v}, bản hỗ trợ v{target} — vào Dashboard để căn chỉnh.")
    else:
        console_ui.step_end("OK", "ok")

    # 4. Patches — lỗi chỉ cảnh báo, dashboard vẫn sửa được.
    console_ui.step_begin("[4/5]", "Kiểm tra patch")
    p_ok, p_msg = check_and_apply_patches()
    if p_ok:
        console_ui.step_end("OK", "ok")
    else:
        console_ui.step_end("Cảnh báo", "warn")
        console_ui.detail(g["warn"], p_msg[:100])

    # 5. Proxy Router Stack.
    console_ui.step_begin("[5/5]", "Khởi động router stack")
    s_ok, s_msg = ensure_router_stack()
    if s_ok:
        console_ui.step_end("OK", "ok")
    else:
        console_ui.step_end("Cảnh báo", "warn")
        console_ui.detail(g["warn"], s_msg[:100])

    console_ui.success("Sẵn sàng", "mở Web Dashboard...")
    return True
