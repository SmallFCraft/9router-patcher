"""Startup preflight doctor and environment preparation for 9router Patch Manager."""
from __future__ import annotations

import collections
import os
import queue
import subprocess
import sys
import threading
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
CLEAN_SCAN: dict | None = None
BOOT_STATUS: dict[str, dict] = {}
NPM_INSTALL_TIMEOUT = 300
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
    """Enter chọn mặc định. EOF/Ctrl+C luôn hủy; nhập sai phải xác nhận lại."""
    import console_ui
    suffix = " [Y/n]: " if default else " [y/N]: "
    while True:
        answer = console_ui.prompt("?", question + suffix)
        if answer is None:
            return False
        answer = answer.strip().casefold()
        if not answer:
            return default
        if answer in ("y", "yes", "có"):
            return True
        if answer in ("n", "no", "không"):
            return False
        console_ui.status_line("Nhập y/yes/có hoặc n/no/không.")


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
    tail: collections.deque[str] = collections.deque(maxlen=3)
    log_boot(f"Bắt đầu cài đặt 9router@{target} toàn cục qua npm...")
    cmd = [npm, "install", "-g", f"9router@{target}"]
    proc = None
    reader = None
    output: queue.Queue[str | BaseException | None] = queue.Queue()

    def terminate_install() -> str | None:
        if proc is None or proc.poll() is not None:
            return None
        # npm.cmd giữ node.exe làm tiến trình con. Chỉ dừng cây npm vừa tạo.
        try:
            if sys.platform == "win32":
                killed = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                        capture_output=True, stdin=subprocess.DEVNULL,
                                        creationflags=SILENT_FLAGS, timeout=10)
                if killed.returncode != 0 and proc.poll() is None:
                    raise OSError("Không dừng được cây npm")
            else:
                proc.kill()
            proc.wait(timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            try:
                proc.kill()
                proc.wait(timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
            return f"Chưa xác nhận dừng toàn bộ npm ({type(exc).__name__}). Không bật lại Router/Headroom tự động."
        return None

    def read_output() -> None:
        try:
            if proc.stdout:
                for line in iter(proc.stdout.readline, ""):
                    output.put(line)
        except Exception as exc:
            output.put(exc)
        finally:
            output.put(None)

    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL,
                                text=True, bufsize=1, creationflags=SILENT_FLAGS)
        deadline = time.monotonic() + NPM_INSTALL_TIMEOUT
        reader = threading.Thread(target=read_output, name="npm-output", daemon=True)
        reader.start()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            line = output.get(timeout=remaining)
            if line is None:
                break
            if isinstance(line, BaseException):
                raise line
            cleaned = line.strip()
            if cleaned:
                tail.append(cleaned)
                log_boot(f"npm: {cleaned}")
                if on_output:
                    on_output(cleaned)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise queue.Empty
        proc.wait(timeout=remaining)
        if proc.returncode == 0:
            result = True, f"Cài đặt 9router@{target} thành công"
        else:
            err = f"npm cài 9router@{target} thất bại (exit {proc.returncode})"
            if tail:
                err += ": " + " | ".join(tail)
            if any("EBUSY" in t for t in tail):
                err += " — file đang bị process giữ (router chưa tắt hẳn?)"
            result = False, err
    except (queue.Empty, subprocess.TimeoutExpired):
        result = False, f"npm install quá thời gian {NPM_INSTALL_TIMEOUT:g}s"
    except KeyboardInterrupt:
        result = False, "Đã hủy cài đặt 9router."
    except Exception as exc:
        result = False, f"Lỗi trong quá trình cài đặt 9router: {exc}"
    finally:
        cleanup_error = terminate_install()
        if reader is not None:
            reader.join(timeout=1)
            if reader.is_alive():
                cleanup_error = "npm còn giữ luồng đầu ra. Không bật lại Router/Headroom tự động."
        if proc is not None and proc.stdout and (reader is None or not reader.is_alive()):
            proc.stdout.close()
        if stopped and not cleanup_error:
            _start_stack_after_npm()
    if cleanup_error:
        result = False, f"{result[1]} {cleanup_error}"
    log_boot(f"{'OK' if result[0] else 'ERROR'}: {result[1]}")
    return result

def check_and_apply_patches(on_output=None) -> tuple[bool, str]:
    global CLEAN_SCAN
    CLEAN_SCAN = None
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
        start = time.perf_counter()
        build_path = engine.build_dir()
        if not build_path.exists():
            return False, "Thư mục build 9router không tồn tại"
        patches = engine.load_patches()
        states = engine.scan(build_path, patches)
        unapplied = [s.patch.id for s in states if s.state != "applied"]
        if not unapplied:
            # Only an unchanged build can seed the dashboard with the preflight scan.
            CLEAN_SCAN = {"ok": True, "error": "", "states": states, "build_path": str(build_path),
                          "scan_seconds": round(time.perf_counter() - start, 2), "at": time.time()}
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
        return False, "Không có updater, chưa xác minh được router stack."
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
        r_up = updater.pid_on_port(20128) is not None
        h_up = updater.pid_on_port(8787) is not None
        msg = (f"Router :20128 {'đang' if r_up else 'chưa'} lắng nghe. "
               f"Headroom :8787 {'đang' if h_up else 'chưa'} lắng nghe.")
        if not h_up:
            msg += " Headroom có thể còn khởi động nền, xem Nhật ký."
        return bool(ok and r_up), msg
    except Exception as e:
        err = f"Lỗi khởi động router stack: {e}"
        log_boot(f"ERROR: {err}")
        return False, err

def run_doctor(interactive: bool = True,
               on_interactive_needed: Callable[[], None] | None = None) -> bool:
    """Doctor lúc khởi động: 5 bước, mỗi bước một dòng `nhãn ... badge`.

    Thiếu Node/npm hoặc 9router thì dừng. Bản vá/router lỗi vẫn mở dashboard
    để sửa, đồng thời giữ cảnh báo thay vì tuyên bố dịch vụ đã sẵn sàng.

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
    BOOT_STATUS.clear()
    started = time.monotonic()

    def finish(name: str, ok: bool, status: str, detail: str = "") -> None:
        BOOT_STATUS[name] = {"ok": ok, "detail": detail or status}
        console_ui.step_end(status, "ok" if ok else "warn", f"{time.monotonic() - started:.1f}s")
        if detail:
            console_ui.status_line(detail)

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
        enabled = self_update.is_enabled()
        meta = self_update.check_update() if enabled else None
        if meta is None:
            BOOT_STATUS["update"] = {"ok": not enabled, "detail": "Đã tắt tự cập nhật" if not enabled else "Chưa kiểm tra được cập nhật"}
            console_ui.step_end("Bỏ qua", "warn", "đã tắt tự cập nhật" if not enabled else "không lấy được thông tin")
        elif not meta["has_update"]:
            BOOT_STATUS["update"] = {"ok": True, "detail": "Mới nhất"}
            console_ui.step_end("Mới nhất", "info")
        else:
            console_ui.step_end("Có bản mới", "info")
            console_ui.status_line(f"Tự cập nhật Patcher lên v{meta['version']} theo cài đặt; Patcher sẽ khởi động lại.")
            res = console_ui.download_run(
                f"Tải bản cập nhật v{meta['version']}",
                lambda on_progress=None: self_update.download_and_swap(meta, on_progress=on_progress),
                log_boot,
            )
            BOOT_STATUS["update"] = {"ok": bool(res["ok"]), "detail": res.get("error") or f"Đã cập nhật v{meta['version']}"}
            if res["ok"]:
                console_ui.status_line(f"Đã cập nhật v{meta['version']}, khởi động lại Patcher...")
                self_update.restart_self()
            else:
                console_ui.status_line(f"Cảnh báo cập nhật Patcher: {res.get('error') or 'tải thất bại'}")
    except Exception as e:              # noqa: BLE001 - cập nhật lỗi không được chặn boot
        BOOT_STATUS["update"] = {"ok": False, "detail": f"{type(e).__name__}: {e}"}
        console_ui.step_end("Cảnh báo", "warn")
        console_ui.status_line(f"{type(e).__name__}: {e}")

    # 2. Node.js & npm — thiếu là không chạy được gì.
    started = time.monotonic()
    console_ui.step_begin("[2/5]", "Kiểm tra Node.js & npm")
    ok, msg = check_node()
    finish("node", ok, "OK" if ok else "Thiếu", msg)
    if not ok:
        if can_ask:
            _prepare_prompt()
            console_ui.prompt(g["info"], "Nhấn Enter để thoát...")
        return False

    # 3. 9router toàn cục — thiếu thì hỏi cài; cũ hơn bản vá thì hỏi nâng cấp.
    started = time.monotonic()
    console_ui.step_begin("[3/5]", "Kiểm tra 9router toàn cục")
    ok, msg = check_9router()
    compat = current_compat()
    relation = (compat or {}).get("relation")
    patch_allowed = ok and relation not in ("older", "newer")
    stack_allowed = True

    if not ok:
        finish("router", False, "Chưa cài", msg)
        if not can_ask:
            return False
        _prepare_prompt()
        target = engine.target_version()
        console_ui.status_line(f"Cài 9router v{target} toàn cục qua npm. Router/Headroom đang chạy sẽ được tạm dừng rồi bật lại.")
        if not _ask_yn(f"Cài 9router v{target} qua npm?", default=False):
            console_ui.detail(g["skip"], "Bỏ qua cài đặt 9router.")
            return False
        installed, msg = console_ui.npm_run(target, install_9router, log_boot)
        if not installed:
            BOOT_STATUS["router"] = {"ok": False, "detail": msg}
            return False
        ok, msg = check_9router()
        BOOT_STATUS["router"] = {"ok": ok, "detail": msg}
        if not ok:
            console_ui.status_line(msg)
            return False
        patch_allowed = (current_compat() or {}).get("relation") == "match"
    elif relation == "older" and can_ask:
        _prepare_prompt()
        target = compat.get("target", engine.target_version())
        local_v = compat.get("local", "cũ")
        finish("router", False, "Cần cập nhật", f"Đã cài v{local_v}, bản hỗ trợ v{target}. Bản vá chưa áp được.")
        console_ui.status_line("Nâng cấp sẽ tạm dừng Router/Headroom đang chạy, cài qua npm rồi bật lại.")
        # default No: nâng cấp = tắt router stack + npm install -g, chỉ "y" mới chạy.
        if _ask_yn(f"Nâng cấp lên v{target} ngay?", default=False):
            installed, install_msg = console_ui.npm_run(target, install_9router, log_boot)
            stack_allowed = installed
            ok, msg = check_9router()
            if not ok:
                BOOT_STATUS["router"] = {"ok": False, "detail": msg}
                console_ui.status_line(msg)
                return False
            patch_allowed = installed and (current_compat() or {}).get("relation") == "match"
            BOOT_STATUS["router"] = {"ok": patch_allowed, "detail": msg if installed else install_msg}
            if not patch_allowed:
                console_ui.status_line(install_msg if not installed else "Phiên bản sau cài đặt chưa khớp bộ vá.")
        else:
            console_ui.detail(g["skip"], f"Giữ v{local_v} — bỏ qua patch.")
    elif relation == "older":
        target = compat.get("target", engine.target_version())
        local_v = compat.get("local", "cũ")
        finish("router", False, "Cần cập nhật", f"Đã cài v{local_v}, bản hỗ trợ v{target}. Vào Dashboard để nâng cấp.")
    elif relation == "newer":
        target = compat.get("target", engine.target_version())
        local_v = compat.get("local", "")
        finish("router", False, "Lệch phiên bản", f"Đã cài v{local_v}, bản hỗ trợ v{target}. Vào Dashboard để căn chỉnh.")
    else:
        finish("router", True, "OK", msg)

    # 4. Patches — lỗi chỉ cảnh báo, dashboard vẫn sửa được.
    if patch_allowed:
        console_ui.status_line("Tự áp dụng bản vá còn thiếu. Nếu tệp thay đổi, Router đang chạy sẽ được khởi động lại.")
    started = time.monotonic()
    console_ui.step_begin("[4/5]", "Kiểm tra patch")
    p_ok, p_msg = check_and_apply_patches() if patch_allowed else (False, "Bỏ qua bản vá vì cài đặt/phiên bản chưa được xác minh.")
    finish("patches", p_ok, "OK" if p_ok else "Cảnh báo", p_msg)

    # 5. Proxy Router Stack.
    started = time.monotonic()
    console_ui.step_begin("[5/5]", "Khởi động router stack")
    s_ok, s_msg = ensure_router_stack() if stack_allowed else (False, "Bỏ qua khởi động stack vì nâng cấp chưa hoàn tất. Xem Nhật ký.")
    finish("stack", s_ok, "OK" if s_ok else "Cảnh báo", s_msg)

    console_ui.status_line("Kiểm tra hoàn tất." if all(item["ok"] for item in BOOT_STATUS.values())
                           else "Kiểm tra hoàn tất. Còn cảnh báo, mở Dashboard để xử lý.")
    return True
