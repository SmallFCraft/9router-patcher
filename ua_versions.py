"""Số phiên bản trong User-Agent router khai cho Codex CLI và Claude Code — tự lấy từ npm.

Bốn câu lệnh UA của catalogue (order 62, 97, 98, 99) ghép `codex_cli_rs/<số> (Windows …)` và
`claude-cli/<số> (external, cli)`. Trước 2026-12-27 mỗi bản mới của hai CLI là một lần sửa
catalogue cộng một entry migrate. Từ r7, khi biến môi trường (9R_UA_CODEX / 9R_UA_CLI) để
trống, router lấy số từ %APPDATA%\\9router-patch\\ua-versions.json; literal trong catalogue
chỉ còn là phần dự phòng. Module này giữ file đó.

- Dashboard là bên duy nhất đi mạng: GET {registry}/<gói>/latest cho @openai/codex và
  @anthropic-ai/claude-code (registry npm, không phải provider), mỗi ngày một lần, thêm nút
  "Kiểm tra ngay" trên card. Chỉ nhận `X.Y.Z`; thứ gì khác bị bỏ qua.
- Router đọc lại theo mtime của file nên có bản mới không cần khởi động lại router.
- Thất bại mạng giữ nguyên file cũ: request của client không bao giờ bị ảnh hưởng.
- Auto-fetch defaults off: the card must write `auto: true` before the worker or router uses registry versions. `auto: false` and 9R_UA_AUTO=0 both force fallback literals. Knob khác: 9R_UA_AUTO_REGISTRY (registry khác, ví dụ mirror).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import app_paths

# khoá = trường trong file; giá trị = gói npm mà router lấy số
PACKAGES = {"codex": "@openai/codex", "cli": "@anthropic-ai/claude-code"}
# (tiền tố, hậu tố) của chuỗi UA — phải khớp literal dự phòng trong bốn câu lệnh UA của catalogue
TEMPLATES = {"codex": ("codex_cli_rs/", " (Windows 10.0.26300; x86_64) WindowsTerminal"),
             "cli": ("claude-cli/", " (external, cli)")}
FALLBACK = {"codex": "0.180.0", "cli": "2.1.358"}      # literal dự phòng của catalogue, 2026-12-27
FILE_NAME = "ua-versions.json"
DEFAULT_REGISTRY = "https://registry.npmjs.org"
EVERY = 24 * 3600          # hỏi registry một lần mỗi ngày
CHECK_EVERY = 3600         # worker nền xem một lần mỗi giờ
START_DELAY = 15           # đợi router/dashboard khởi động xong rồi mới đi mạng
TIMEOUT = 8.0
MAX_BYTES = 1 << 20

_VERSION = re.compile(r"\d+\.\d+\.\d+")
_LOCK = threading.Lock()      # một lần hỏi registry tại một thời điểm: worker nền và nút bấm
_STATE = {"lastTryAt": 0.0, "error": ""}


def registry() -> str:
    """Registry npm; 9R_UA_AUTO_REGISTRY trỏ sang mirror. URL khác http(s) về mặc định."""
    raw = (os.environ.get("9R_UA_AUTO_REGISTRY") or "").strip()
    if raw:
        parts = urlsplit(raw)
        if parts.scheme in ("http", "https") and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
    return DEFAULT_REGISTRY


def path() -> Path:
    return app_paths.get_app_data_dir() / FILE_NAME


def ua_for(key: str, version: str) -> str:
    """Chuỗi UA router ghép từ một số phiên bản — cùng phép ghép với helper trong catalogue."""
    head, tail = TEMPLATES[key]
    return f"{head}{version}{tail}"


def _now() -> float:
    return time.time()


def _iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds") if stamp else ""


def _version(value) -> str:
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else ""


def _stamp(value) -> str:
    """fetchedAt chỉ giữ khi đọc được thành thời điểm."""
    if not isinstance(value, str):
        return ""
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return ""
    return value


def _age(state: dict) -> float:
    try:
        stamp = datetime.fromisoformat(state["fetchedAt"]).timestamp()
    except (TypeError, ValueError):
        return float("inf")
    return _now() - stamp


def load() -> dict:
    """File trên đĩa về dạng an toàn: thiếu, hỏng, sai shape đều ra mặc định (bật, chưa có số nào)."""
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        data = None      # đang bị thay thế / hỏng: không khẳng định gì, lần ghi sau sẽ sửa
    if not isinstance(data, dict):
        data = {}
    return {"auto": data.get("auto") is True,
            "codex": _version(data.get("codex")), "cli": _version(data.get("cli")),
            "fetchedAt": _stamp(data.get("fetchedAt"))}


def _save(state: dict) -> tuple[bool, str]:
    """Ghi nguyên bộ: file tạm rồi thay atomically — router đọc file này giữa chừng request."""
    target = path()
    payload = json.dumps(state, ensure_ascii=False, indent=2)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        for attempt in range(4):          # Windows: the replace needs the destination briefly unopened
            try:
                tmp.replace(target)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        return False, str(e)
    return True, ""


def effective(state: dict) -> dict:
    """UA router gửi khi không đặt 9R_UA_CODEX / 9R_UA_CLI: số trong file nếu bật, không thì literal dự phòng."""
    return {key: ua_for(key, state[key] if state["auto"] and state[key] else FALLBACK[key]) for key in PACKAGES}


def _origin(url: str) -> tuple | None:
    try:
        parts = urlsplit(url.strip())
        if parts.scheme == "https" and parts.hostname:
            return parts.hostname.encode("idna"), parts.port or 443
    except ValueError:
        pass
    return None


def direct_ua(url: str, kind: str, override: str = "") -> str:
    """FP trực tiếp dùng giao thức đã chọn, kể cả khi GET /models. Không hỏi npm ở đây."""
    off = {"0", "false", "no", "off"}
    disabled = os.getenv("9R_UA_OFF", "").strip().lower()
    origin = _origin(url)
    if not origin or (disabled and disabled not in off):
        return ""
    if any(_origin(item) == origin for item in os.getenv("9R_UA_SKIP", "").split(",")):
        return ""
    try:
        rules = json.loads(os.getenv("9R_UA_MAP") or "{}")
    except ValueError:
        rules = {}
    mapped = next((v for k, v in rules.items() if _origin(k) == origin), "") if isinstance(rules, dict) else ""
    if isinstance(mapped, dict):
        mapped = mapped.get("responses" if kind == "responses" else "other")
    key = "cli" if kind == "messages" else "codex"
    for value in (override, mapped, os.getenv("9R_UA_" + key.upper())):
        if isinstance(value, str) and value.strip() and value.isascii() and value.isprintable():
            return value.strip()
    state = load()
    if os.getenv("9R_UA_AUTO", "").strip().lower() in off:
        state["auto"] = False
    return effective(state)[key]


def status() -> dict:
    state = load()
    return {"auto": state["auto"], "codex": state["codex"], "cli": state["cli"],
            "fetchedAt": state["fetchedAt"], "stale": _age(state) > EVERY,
            "error": _STATE["error"], "lastTryAt": _iso(_STATE["lastTryAt"]),
            "effective": effective(state),
            "fallback": {key: ua_for(key, FALLBACK[key]) for key in PACKAGES},
            "registry": registry()}


def set_auto(flag: bool) -> dict:
    """Công tắc trên card: router và dashboard cùng đọc `auto` trong file."""
    with _LOCK:
        state = load()
        state["auto"] = bool(flag)
        ok, err = _save(state)
        result = {"ok": ok, **status()}
        if not ok:
            result["error"] = err
        return result


def _open_url(request: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout)


def _latest(package: str, base: str, timeout: float) -> str:
    request = urllib.request.Request(f"{base}/{quote(package, safe='@/')}/latest",
                                     headers={"Accept": "application/json"})
    with _open_url(request, timeout) as resp:
        body = resp.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError(f"{package}: response over {MAX_BYTES} bytes")
    data = json.loads(body.decode("utf-8"))
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) else ""


def _error(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    if isinstance(e, urllib.error.URLError):
        return f"không nối được registry ({e.reason})"
    return type(e).__name__ if not str(e) else str(e)[:120]


def fetch(base: str, timeout: float) -> tuple[dict[str, str], list[str]]:
    """Hỏi từng gói; một gói hỏng không làm hỏng gói kia. Trả về (số hợp lệ theo khoá, danh sách lỗi)."""
    versions, errors = {}, []
    for key, package in PACKAGES.items():
        try:
            raw = _latest(package, base, timeout)
        except Exception as e:  # noqa: BLE001  mạng, DNS, TLS, JSON hỏng: ghi lỗi, giữ số cũ
            errors.append(f"{package}: {_error(e)}")
            continue
        if _version(raw):
            versions[key] = raw
        else:
            errors.append(f"{package}: registry trả số phiên bản lạ ({raw[:40]!r})")
    return versions, errors


def refresh(force: bool = False) -> dict:
    """Hỏi registry khi quá hạn (hoặc khi có người bấm). Thất bại không đụng file."""
    with _LOCK:
        state = load()
        if not state["auto"]:
            return status()
        if not force and _age(state) <= EVERY:
            return status()
        _STATE["lastTryAt"] = _now()
        try:
            versions, errors = fetch(registry(), TIMEOUT)
        except Exception as e:  # noqa: BLE001
            versions, errors = {}, [str(e)[:120]]
        for key, version in versions.items():
            state[key] = version
        if versions:
            state["fetchedAt"] = _iso(_STATE["lastTryAt"])
        _STATE["error"] = "; ".join(errors)
        ok, err = _save(state)
        if not ok:
            _STATE["error"] = err
        return status()


def run_worker(stop: threading.Event) -> None:
    """Chỉ chạy dưới lifespan (uvicorn): đợi khởi động xong, rồi mỗi giờ xem đã quá hạn chưa."""
    if stop.wait(START_DELAY):
        return
    while True:
        try:
            refresh()
        except Exception:  # noqa: BLE001  không bao giờ làm chết worker
            pass
        if stop.wait(CHECK_EVERY):
            return
