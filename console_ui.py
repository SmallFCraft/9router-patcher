"""Console presentation: ANSI colors, box drawing, step printer.

Không thêm dependency: `rich` nằm trong `--nofollow-import-to` của build_app.py (đã bị
loại khỏi exe), nên tự vẽ ANSI rẻ hơn nhiều so với kéo nó trở lại build.
Mọi thứ tự tắt khi stdout không phải TTY hoặc có NO_COLOR — log pipe/CI/test giữ
nguyên text thuần, không lẫn escape code.
"""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
import textwrap

_ANSI_RE = re.compile(r"\033\[[0-9;]*m")

_VT: bool | None = None
_STEP_HEAD = 0          # độ dài hiển thị của dòng bước đang in dở


def _probe_vt() -> bool:
    """Bật VT processing cho console Windows; non-Windows coi như có sẵn."""
    if sys.platform != "win32":
        return True
    try:
        k32 = ctypes.windll.kernel32
        handle = k32.GetStdHandle(-11)                  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if handle in (0, -1, None) or not k32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(k32.SetConsoleMode(handle, mode.value | 0x0004))    # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        return False


def enable_vt() -> bool:
    global _VT
    if _VT is None:
        _VT = _probe_vt()
    return _VT


def color_enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    try:
        if not sys.stdout.isatty():
            return False
    except Exception:
        return False
    return enable_vt()


class Palette:
    """Mã màu rỗng khi tắt màu — caller nối chuỗi thẳng, không cần rẽ nhánh."""

    def __init__(self, on: bool) -> None:
        for name, code in (
            ("reset", "\033[0m"), ("bold", "\033[1m"), ("dim", "\033[2m"),
            ("cyan", "\033[96m"), ("green", "\033[92m"), ("yellow", "\033[93m"),
            ("red", "\033[91m"), ("gray", "\033[90m"), ("white", "\033[97m"),
        ):
            setattr(self, name, code if on else "")


_PALETTES: dict[bool, Palette] = {}


def palette() -> Palette:
    """Tính lại mỗi lần gọi: test đổi sys.stdout (capsys) sau khi module import."""
    on = color_enabled()
    if on not in _PALETTES:
        _PALETTES[on] = Palette(on)
    return _PALETTES[on]


_UNICODE_GLYPHS = {
    "tl": "╭", "tr": "╮", "bl": "╰", "br": "╯",
    "lt": "├", "rt": "┤", "h": "─", "v": "│",
    "dot": "·", "check": "✓", "cross": "✗", "caret": "›",
    "info": "·", "warn": "!", "skip": "○",
}
_ASCII_GLYPHS = {
    "tl": "+", "tr": "+", "bl": "+", "br": "+", "lt": "+", "rt": "+",
    "h": "-", "v": "|", "dot": ".", "check": "v", "cross": "x", "caret": ">",
    "info": "-", "warn": "!", "skip": "o",
}


def glyphs() -> dict[str, str]:
    """Bộ khung vẽ: Unicode nếu encoding console chịu được, không thì ASCII."""
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        "".join(_UNICODE_GLYPHS.values()).encode(enc)
        return _UNICODE_GLYPHS
    except (UnicodeEncodeError, LookupError):
        return _ASCII_GLYPHS


def unicode_ok() -> bool:
    return glyphs() is _UNICODE_GLYPHS


def width() -> int:
    try:
        cols = shutil.get_terminal_size((80, 24)).columns
    except Exception:
        cols = 80
    return max(36, min(cols - 4, 156))


def _vis(text: str) -> int:
    return len(_ANSI_RE.sub("", text))


def header(title: str, version: str = "") -> None:
    """Khối tiêu đề bo góc, tên app + version."""
    p, g, w = palette(), glyphs(), width()
    inner = w - 2
    label = f"{title}  {version}" if version else title
    lines = textwrap.wrap(label, width=max(1, inner - 4), break_long_words=True, break_on_hyphens=False)
    print()
    print(f"  {p.cyan}{g['tl']}{g['h'] * inner}{g['tr']}{p.reset}")
    for line in lines:
        styled = f"  {p.bold}{p.white}{line}{p.reset}"
        print(f"  {p.cyan}{g['v']}{p.reset}{styled}{' ' * max(1, inner - _vis(styled))}{p.cyan}{g['v']}{p.reset}")
    print(f"  {p.cyan}{g['bl']}{g['h'] * inner}{g['br']}{p.reset}")
    print(flush=True)


def step_begin(label: str, text: str) -> None:
    """In nhãn bước NGAY trước khi chạy việc nặng (handle64 có thể mất ~40s)."""
    global _STEP_HEAD
    p = palette()
    prefix = f"  {label}  "
    chunks = textwrap.wrap(text, width=max(1, width() - len(prefix)), break_long_words=True, break_on_hyphens=False)
    if not chunks:
        chunks = [""]
    print(f"{p.gray}{prefix}{p.reset}{p.white}{chunks[0]}{p.reset}", end="", flush=True)
    for chunk in chunks[1:]:
        print(f"\n  {p.gray}{' ' * len(label)}{p.reset}  {p.white}{chunk}{p.reset}", end="", flush=True)
    _STEP_HEAD = len(label) + len(chunks[-1]) + 4


def step_end(status: str, kind: str = "info", note: str = "") -> None:
    """Chấm dẫn + badge trạng thái, đóng dòng bước đang mở.

    Dòng step luôn đúng `width()`: note dài thì chấm thu về 2 và note cắt gọn,
    không bao giờ tràn qua mép box (đo 2026-09-23: badge+note từng tràn +95 cột)."""
    global _STEP_HEAD
    p, g = palette(), glyphs()
    color = {"ok": p.green, "warn": p.yellow, "bad": p.red}.get(kind, p.cyan)
    if _STEP_HEAD + 3 + len(status) > width():
        print("\n  ", end="")
        _STEP_HEAD = 2
    head_room = _STEP_HEAD + 1 + 2 + len(status)
    avail = width() - head_room
    budget = max(0, avail - 2)          # chỗ cho dot + note
    if note:
        max_note = budget - 2
        if max_note < 12:
            note, dots = "", g["dot"] * max(0, budget)
        else:
            short = note if len(note) <= max_note else note[:max_note - 1] + "…"
            dots = g["dot"] * max(2, budget - len(short) - 1)
            note = short
    else:
        dots = g["dot"] * max(0, min(avail, width() - _STEP_HEAD - len(status)))
    tail = f"{color}{status}{p.reset}" + (f" {p.gray}{note}{p.reset}" if note else "")
    print(f" {p.gray}{dots}{p.reset}  {tail}", flush=True)


def success(text: str, note: str = "") -> None:
    p, g = palette(), glyphs()
    print(f"\n  {p.green}{g['check']}{p.reset} {p.bold}{text}{p.reset}"
          + (f" {p.gray}{note}{p.reset}" if note else ""))
    print(flush=True)


def panel(rows: list[tuple[str, str]], keys: list[tuple[str, str]] | None = None) -> None:
    """Hộp thông tin: các dòng nhãn/giá trị, tuỳ chọn khối phím tắt ngăn bằng gạch ngang."""
    p, g, w = palette(), glyphs(), width()
    inner = w - 2
    print(f"  {p.gray}{g['tl']}{g['h'] * inner}{g['tr']}{p.reset}")
    for label, value in rows:
        label_text = f"  {label}  "
        value_width = inner - len(label_text) - 1
        if len(value) > value_width:
            chunks = textwrap.wrap(value, width=max(1, inner - 2), break_long_words=True, break_on_hyphens=False) or [""]
            first_line = f"  {p.bold}{label}{p.reset}"
            print(f"  {p.gray}{g['v']}{p.reset}{first_line}{' ' * max(1, inner - _vis(first_line))}{p.gray}{g['v']}{p.reset}")
            lead = "  "
        else:
            chunks = [value]
            lead = f"  {p.bold}{label}{p.reset}  "
        for index, chunk in enumerate(chunks):
            line = f"{lead if index == 0 else '  '}{p.cyan}{chunk}{p.reset}"
            print(f"  {p.gray}{g['v']}{p.reset}{line}{' ' * max(1, inner - _vis(line))}{p.gray}{g['v']}{p.reset}")
    if keys:
        print(f"  {p.gray}{g['lt']}{g['h'] * inner}{g['rt']}{p.reset}")
        key_rows = []
        current = ""
        for key, desc in keys:
            item = f"[{key}] {desc}"
            candidate = f"{current}   {item}" if current else item
            if current and len(candidate) > inner - 4:
                key_rows.append(current)
                current = item
            else:
                current = candidate
        if current:
            key_rows.append(current)
        for key_row in key_rows:
            styled = key_row
            for key, _ in keys:
                styled = styled.replace(f"[{key}]", f"{p.yellow}[{key}]{p.gray}")
            line = f"  {p.gray}{styled}{p.reset}"
            print(f"  {p.gray}{g['v']}{p.reset}{line}{' ' * max(1, inner - _vis(line))}{p.gray}{g['v']}{p.reset}")
    print(f"  {p.gray}{g['bl']}{g['h'] * inner}{g['br']}{p.reset}", flush=True)


def prompt_label() -> str:
    """Prompt idle của app quản lý (boot_doctor và app.py dùng chung một chỗ duy nhất).

    Chữ `patch` + `›`: phân biệt với CLI 9router thật (ai cũng biết npm package tên
    gì), giữ style caret xám của cả console."""
    p, g = palette(), glyphs()
    return f"  {p.cyan}patch{p.reset} {p.gray}{g['caret']}{p.reset} "


def status_line(text: str) -> None:
    """Một dòng trạng thái ngay trên prompt idle.

    Wrap theo `width()` để giữ nguyên trạng thái dài trên console hẹp."""
    p = palette()
    lines = textwrap.wrap(text, width=max(1, width() - 4), break_long_words=True, break_on_hyphens=False) or [""]
    try:
        for line in lines:
            print(f"  {p.gray}{line}{p.reset}", flush=True)
    except OSError:
        # Console exe onefile (--windows-console-mode=force) thỉnh thoảng từ chối write
        # với OSError 22 (Invalid argument). Dòng trạng thái chỉ trang trí — nuốt lỗi
        # như boot_doctor.log_boot, không được để nó làm sập boot (bug 2026-10-10:
        # app.py:main → status_line → OSError → _fatal dialog, dashboard tắt).
        pass


def detail(icon: str, text: str) -> None:
    """Dòng phụ dưới một step: canh lề với khung, màu icon theo ngữ nghĩa."""
    p, g = palette(), glyphs()
    color = {g["cross"]: p.red, g["check"]: p.green,
             g["info"]: p.gray, g["warn"]: p.yellow, g["skip"]: p.gray}.get(icon.strip(), p.gray)
    print(f"  {p.gray}{g['v']}{p.reset} {color}{icon}{p.reset} {text}", flush=True)


def prompt(icon: str, question: str) -> str | None:
    """Hỏi trong khung step: lồng dưới rail `│`; None nghĩa là input bị hủy."""
    p, g = palette(), glyphs()
    try:
        return input(f"  {p.gray}{g['v']}{p.reset} {p.cyan}{icon}{p.reset} {question}").strip()
    except (EOFError, KeyboardInterrupt):
        return None


def _spinner_frames() -> list[str]:
    """Bảng khung spinner dùng chung: braille khi terminal hỗ trợ unicode, ASCII fallback."""
    return (["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"] if unicode_ok()
            else ["-", "\\", "|", "/"])


def npm_run(target: str, installer, log_fn=None, label: str = "npm install -g") -> tuple[bool, str]:
    """Chạy npm cài 9router@target: spinner 1 dòng + kết quả gọn trong khung step.

    `installer` là hàm (on_output=None) -> (ok, msg); tách ra để caller
    (boot_doctor) giữ logic stop-stack/retry, console_ui chỉ lo vẽ.
    """
    import sys as _sys
    p, g = palette(), glyphs()
    live = _is_live()
    frames = _spinner_frames()
    print(f"  {p.gray}{g['v']}{p.reset} {p.cyan}{label} 9router@{target}{p.reset}", flush=True)
    i, last = [0], [""]

    def tick(line: str) -> None:
        if not live:
            log = line if line == last[0] else line  # pipe: log thật, không spinner
            last[0] = line
            print(f"  {p.gray}{g['v']}{p.reset} {p.gray}{log[:100]}{p.reset}", flush=True)
            return
        i[0] += 1
        limit = max(1, width() - 6)
        marker = "…" if unicode_ok() else "..."
        short = line if len(line) <= limit else line[:max(0, limit - len(marker))] + marker
        frame = (f"\r  {p.gray}{g['v']}{p.reset} "
                 f"{p.cyan}{frames[i[0] % len(frames)]}{p.reset} {short}")
        _sys.stdout.write(frame + " " * max(0, _vis(last[0]) - _vis(frame)))
        last[0] = frame
        _sys.stdout.flush()

    ok, msg = installer(on_output=tick)
    if live:
        _clear_line()
    if not ok:
        if log_fn:
            log_fn(f"ERROR: {msg}")
        print(f"  {p.gray}{g['v']}{p.reset} {p.red}✗{p.reset} {msg}", flush=True)
        print(f"  {p.gray}{g['v']}{p.reset} {p.gray}Mở Dashboard → trang Update để cài lại thủ công.{p.reset}",
              flush=True)
    else:
        print(f"  {p.gray}{g['v']}{p.reset} {p.green}✓{p.reset} 9router@{target} đã sẵn sàng",
              flush=True)
    return ok, msg


def _is_live() -> bool:
    """True khi stdout là console thật — pipe/redirect phải giữ log sạch, không escape."""
    import sys as _sys
    return _sys.stdout.isatty() if hasattr(_sys.stdout, "isatty") else False


def _clear_line() -> None:
    """Xóa dòng spinner đang vẽ bằng \\r (chỉ có tác dụng trên console thật)."""
    import sys as _sys
    _sys.stdout.write("\r" + " " * (width() - 2) + "\r")


def download_run(label: str, downloader, log_fn=None) -> dict:
    """Progress bar + spinner 1 dòng khi tải file (exe mới), trả nguyên kết quả downloader.

    `downloader` là callable(on_progress=None) -> {"ok": bool, "error": str | None};
    `on_progress(done_bytes, total_bytes)` khớp chữ ký `self_update.download_and_swap`.
    Non-TTY: không có `\\r` — in mốc 25/50/75/100% thành dòng thuần cho log file.
    """
    import sys as _sys
    p, g = palette(), glyphs()
    live = _is_live()
    frames = _spinner_frames()
    print(f"  {p.gray}{g['v']}{p.reset} {p.cyan}{label}...{p.reset}", flush=True)

    i = [0]
    last_ms = [-1]                      # mốc 25% đã in ở non-TTY, tránh lặp cùng dòng

    def on_prog(done: int, total: int) -> None:
        i[0] += 1
        done_mb = done / (1024 * 1024)
        if total > 0:
            # Content-Length có thể báo thiếu/thừa (CDN, gzip) — clamp để không vẽ
            # "125%" hay bar 19 ký tự tràn khỏi width().
            pct = min(100, int(done / total * 100))
            total_mb = total / (1024 * 1024)
            if not live:
                ms = pct // 25
                if ms > last_ms[0]:
                    last_ms[0] = ms
                    print(f"  {p.gray}{g['v']}{p.reset} {p.gray}Đã tải {pct}% "
                          f"({done_mb:.1f}/{total_mb:.1f} MB){p.reset}", flush=True)
                return
            metrics = f" {pct}% ({done_mb:.1f}/{total_mb:.1f} MB)"
            bar_width = max(1, min(16, width() - len(metrics) - 9))
            filled = min(bar_width, int(bar_width * done / total))
            bar = "=" * filled + (">" if filled < bar_width else "") + " " * max(0, bar_width - 1 - filled)
            line = (f"\r  {p.gray}{g['v']}{p.reset} {p.cyan}{frames[i[0] % len(frames)]}{p.reset} "
                    f"[{bar}] {pct}% ({done_mb:.1f}/{total_mb:.1f} MB)")
        else:
            if not live:                # không biết total → pipe log im lặng, console vẽ spinner
                return
            line = (f"\r  {p.gray}{g['v']}{p.reset} {p.cyan}{frames[i[0] % len(frames)]}{p.reset} "
                    f"Đang tải ({done_mb:.1f} MB)...")

        # đệm theo độ dài HIỂN THỊ: len() đếm cả escape code → tô thiếu, dư glyph khung cũ
        _sys.stdout.write(line + " " * max(1, width() - 2 - _vis(line)))
        _sys.stdout.flush()

    try:
        res = downloader(on_progress=on_prog)
    finally:
        # try/finally: downloader ném (KeyError url, lỗi mạng) thì dòng \r đang vẽ vẫn
        # phải được xóa — không thì console còn sót escape + frame cũ.
        if live:
            _clear_line()

    err = res.get("error")
    if not res.get("ok"):
        if log_fn:
            log_fn(f"ERROR: {label} thất bại: {err}")
        print(f"  {p.gray}{g['v']}{p.reset} {p.red}{g['cross']}{p.reset} {err or 'Tải file thất bại'}",
              flush=True)
    else:
        print(f"  {p.gray}{g['v']}{p.reset} {p.green}{g['check']}{p.reset} {label} hoàn tất",
              flush=True)
    return res