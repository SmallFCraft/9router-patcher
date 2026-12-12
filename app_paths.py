"""Centralized path resolution for 9router Patch Manager.

Handles differences between running from source (.py) and running as a Nuitka
onefile compiled executable (.exe). Read-only data files resolve from bundle dir
(temp dir in onefile); writable state resolves to %APPDATA%/9router-patch/ in frozen mode.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

_BUNDLE_DIR = Path(__file__).resolve().parent
_WIN_PATHEXT = (".COM", ".EXE", ".BAT", ".CMD")


def is_frozen() -> bool:
    """True when running inside Nuitka compiled binary."""
    # Nuitka injects __compiled__ into module globals; sys.frozen is None
    return "__compiled__" in globals()


def get_bundle_dir() -> Path:
    """Directory containing code and embedded read-only assets (templates, patches.enc)."""
    return _BUNDLE_DIR


def get_app_data_dir() -> Path:
    """User-writable state directory in %APPDATA%."""
    base = Path(os.environ.get("APPDATA") or Path.home())
    app_data = base / "9router-patch"
    app_data.mkdir(parents=True, exist_ok=True)
    return app_data


def get_log_dir() -> Path:
    """Directory for restart logs and history."""
    if is_frozen():
        d = get_app_data_dir() / "logs"
    else:
        d = get_bundle_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def which_on_path(name: str) -> str | None:
    """`shutil.which` nhưng chỉ tìm trên PATH — không bao giờ lấy ở thư mục làm việc hiện hành.

    Trên Windows `shutil.which` chèn cwd vào ĐẦU danh sách tìm. Exe double-click từ thư mục
    tải về (2026-12-12: `D:\\Dowload D`) thì cwd = thư mục đó, nên một node.exe/npm.cmd bỏ
    chung chỗ (portable Node) thắng Node đã cài, và patcher đọc `npm root -g` của nhầm bản
    Node — "tìm sai nguồn". Entry PATH rỗng hoặc "." cũng nghĩa là cwd nên bỏ qua luôn.
    """
    if sys.platform != "win32":
        return shutil.which(name)
    if os.path.dirname(name):
        return name if os.path.isfile(name) else None
    exts = [e for e in (os.environ.get("PATHEXT") or "").split(os.pathsep) if e]
    names = [name] if os.path.splitext(name)[1] else [name + e for e in (exts or _WIN_PATHEXT)]
    for folder in (os.environ.get("PATH") or os.defpath).split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or folder in (os.curdir, os.pardir):
            continue
        for cand in names:
            full = os.path.join(folder, cand)
            if os.path.isfile(full):
                return full
    return None


def get_history_file() -> Path:
    return get_log_dir() / "update-history.jsonl"


def get_stack_state_file() -> Path:
    return get_log_dir() / "router-stack.json"


def get_current_exe() -> Path:
    """Đường dẫn tuyệt đối của binary đang chạy (sys.argv[0] là path thật của .exe trên đĩa)."""
    return Path(sys.argv[0]).resolve()


def get_backup_root() -> Path:
    """Backups directory. Sits outside the repo / outside the exe directory."""
    if is_frozen():
        # sys.argv[0] is the true path to 9router-patch.exe on disk
        return get_current_exe().parent.parent / "9router-backups"
    return get_bundle_dir().parent / "9router-backups"
