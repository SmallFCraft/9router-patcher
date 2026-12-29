"""Fingerprint model theo phương pháp Dubias / lm.ikale.io — phần bù của Model Guard.

Model Guard bắt provider *khai* một ID khác với ID đã gọi. Một relay "đè tem" — cho chạy
model này rồi gắn tên model kia vào — vẫn qua được vì ID tròn trịa. Module này hỏi thẳng
hành vi: gửi qua chính 9router 3 challenge gợi N số nguyên (đúng generator của gói `lmfpd`,
MIT — xem assets/fingerprint/LICENSE.lmfpd), rồi chấm phân bố số theo ngân hàng tham chiếu.

- Gói lmfpd (3 module toán + dữ liệu) tải một lần vào %APPDATA%, ghim theo sha256; chỉ các
  file trong MEMBERS được chép ra, phần còn lại của gói không chạy.
- Qua 9router, router quyết định User-Agent gửi lên provider. Với API tùy chỉnh,
  tải model và lấy mẫu dùng cùng cấu hình User-Agent theo giao thức.
- Chỉ tự thử lại lỗi tạm thời. 401/402/403/429 hoặc Model Guard chặn thì dừng cả lượt.

Key client và CLI token chỉ tồn tại trong tiến trình; mọi chuỗi lỗi đều được lọc key trước
khi nằm trong kết quả.

Knob (đọc mỗi lần dùng): 9R_FP_PACKAGE_URL + 9R_FP_PACKAGE_SHA256 (ghim gói
khác), 9R_FP_THRESHOLD, 9R_FP_MAX_ROUNDS, 9R_FP_TIMEOUT_MS, 9R_FP_TOTAL_MS, 9R_FP_MAX_CHARS,
9R_FP_CLIENT_UA (UA riêng của Fingerprint nếu được đặt).
"""
from __future__ import annotations

import hashlib
import ipaddress
import http.client
import json
import os
import re
import secrets
import select
import socket
import ssl
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import app_paths
import ua_versions

# Bản lmfpd 0.0.1798136798414 (2026-12-24): ba module chạy lúc chấm đã đọc hết — toán thuần
# và một đoạn WebAssembly nhúng không có import (không chạm được file/mạng). Tên file trong
# gói có hậu tố hash nên đổi theo bản: đổi pin là đổi cả MEMBERS.
PACKAGE_VERSION = "0.0.1798136798414"
PACKAGE_URL = f"https://registry.npmjs.org/lmfpd/-/lmfpd-{PACKAGE_VERSION}.tgz"
PACKAGE_SHA256 = "085fd98cc5b317bb53a761e46e1d49bfd6d5d64dcc5b9de06c4dcf199220bdc3"
# thành viên trong tarball -> (file trong thư mục gói, trần byte)
MEMBERS = {
    "package/package.json": ("package.json", 64 << 10),
    "package/LICENSE": ("LICENSE", 16 << 10),
    "package/bin/fpd-gbqws3kn.js": ("bin/fpd-gbqws3kn.js", 256 << 10),
    "package/bin/fpd-v7qh6e8w.js": ("bin/fpd-v7qh6e8w.js", 64 << 10),
    "package/bin/fpd-r7exp63t.js": ("bin/fpd-r7exp63t.js", 512 << 10),
    "package/data/shared_detector.bin": ("data/shared_detector.bin", 96 << 20),
    "package/data/unified_bank.json": ("data/unified_bank.json", 128 << 20),
}

KINDS = ("responses", "chat", "messages")
SAMPLES_PER_ROUND = 3
# Ngưỡng exo-switch dùng cho Dubias — "đủ chắc" để gọi là đúng model hay là model khác.
DEFAULT_THRESHOLD = 0.75

# Ngân hàng gộp hai tên này vào một dấu vân (chính display_name của gpt-6-astra là
# "gpt-6-astra/6.1-sol"); chỉ dùng khi ngân hàng không có mục riêng cho tên đã gọi.
BANK_SAME = {"gpt-6-1-sol": "gpt-6-astra"}
# Từ nêu cài đặt hoặc ngày phát hành, không phải tên model khác.
_EXTRA_WORDS = frozenset(("latest", "preview", "thinking", "reasoning", "none", "minimal", "low",
                          "medium", "high", "xhigh", "free", "beta", "exp"))

_GUARD_LINE = re.compile(r"\[MODEL-GUARD\] (\S+) (\S+) (MODEL_MISMATCH|MODEL_UNVERIFIED)(?: (\S+))?")
_DIGITS = re.compile(r"\d+")
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)


class FingerprintError(Exception):
    """Lỗi có thể hiện cho người dùng — chuỗi đã lọc key."""


class Cancelled(Exception):
    pass


class _Stopped(Exception):
    """Dừng cả lượt vì provider/router từ chối: reason = guard | refused | cancelled."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Cancel:
    """Cờ dừng của một lượt; vòng đọc stream kiểm tra mỗi 0,5 s nên dừng có hiệu lực ngay."""

    def __init__(self) -> None:
        self.event = threading.Event()

    def set(self) -> None:
        self.event.set()

    def check(self) -> None:
        if self.event.is_set():
            raise Cancelled()


# ---------------------------------------------------------------- knobs

def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "on", "true", "yes")


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if lo <= value <= hi else default


def settings() -> dict:
    return {
        "threshold": _num("9R_FP_THRESHOLD", DEFAULT_THRESHOLD, 0.5, 0.99),
        "max_rounds": int(_num("9R_FP_MAX_ROUNDS", 5, 1, 10)),
        "timeout_ms": int(_num("9R_FP_TIMEOUT_MS", 150000, 5000, 600000)),
        "total_ms": int(_num("9R_FP_TOTAL_MS", 300000, 10000, 1800000)),
        "max_chars": int(_num("9R_FP_MAX_CHARS", 200000, 10000, 2000000)),
        "client_ua": os.environ.get("9R_FP_CLIENT_UA", "").strip()[:300],
        # 1 = giữ nguyên các bước viết lại request của router (Ponytail/Caveman) trong request fingerprint
        "keep_rewrite": _flag("9R_FP_KEEP_REWRITE"),
        # số lần gửi lại một mẫu gặp lỗi tạm thời (5xx, đứt kết nối, im lặng): 0 = tắt
        "retries": int(_num("9R_FP_RETRIES", 1, 0, 3)),
    }


# 9router tự viết lại request theo thiết lập của nó (server/chunks/8895.js, hàm executor upstream):
#   REAALLOW và CUSTOMPROMPT chỉ tuỳ thiết lập — không có công tắc theo request;
#   CAVEMAN và PONYTAIL tắt được cho từng request bằng header có sẵn của router.
# Ngân hàng tham chiếu của lmfpd dựng từ request trần (không system prompt), nên request fingerprint tắt
# những gì tắt được; phần không tắt được thì ghi chú vào kết quả (xem _annotate).
REWRITE_OFF_HEADER = "x-9router-token-saver"
_REWRITE_KEYS = {"rea": "reaAllowEnabled", "caveman": "cavemanEnabled", "ponytail": "ponytailEnabled",
                 "custom": "customPromptEnabled"}


def _pin() -> tuple[str, str]:
    url = os.environ.get("9R_FP_PACKAGE_URL", "").strip()
    sha = os.environ.get("9R_FP_PACKAGE_SHA256", "").strip().lower()
    if url.startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", sha):
        return url, sha
    return PACKAGE_URL, PACKAGE_SHA256


# ---------------------------------------------------------------- gói lmfpd

def _data_dir() -> Path:
    return app_paths.get_app_data_dir() / "fingerprint"


def package_dir() -> Path:
    return _data_dir() / ("lmfpd-" + _pin()[1][:12])


def bundled(name: str) -> Path:
    """File đi kèm exe (fingerprint-data/) hoặc nằm trong repo (assets/fingerprint/)."""
    root = app_paths.get_bundle_dir()
    for cand in (root / "fingerprint-data" / name, root / "assets" / "fingerprint" / name):
        if cand.is_file():
            return cand
    raise FingerprintError(f"thiếu file {name} trong bundle")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _pin_version(url: str) -> str:
    match = re.search(r"/lmfpd-([0-9][0-9A-Za-z.-]*)\.tgz$", url)
    return match.group(1) if match else "?"


def package_info() -> dict:
    """Trạng thái gói trên đĩa — chỉ đọc, không tải."""
    url, sha = _pin()
    root = package_dir()
    ok = _read_json(root / "ok.json")
    present = [rel for rel, _ in MEMBERS.values() if (root / rel).is_file()]
    ready = ok.get("sha256") == sha and len(present) == len(MEMBERS)
    version = _read_json(root / "package.json").get("version") or ok.get("version") or _pin_version(url)
    return {
        "state": "ready" if ready else "missing",
        "version": version,
        "sha256": sha[:12],
        "url": url,
        "dir": os.fspath(root),
        "bytes": sum((root / rel).stat().st_size for rel in present),
    }


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


_INSTALL_LOCK = threading.Lock()


def install_package(cancel: Cancel | None = None, log=None) -> dict:
    """Tải (một lần) và bung gói lmfpd đã ghim. Trả về package_info() với state == ready."""
    url, sha = _pin()
    root = package_dir()
    with _INSTALL_LOCK:
        if package_info()["state"] == "ready":
            return package_info()
        try:
            _data_dir().mkdir(parents=True, exist_ok=True)
            tarball = _data_dir() / f"lmfpd-{sha[:12]}.tgz"
            if not (tarball.is_file() and _sha256_file(tarball) == sha):
                _download(url, tarball, sha, cancel, log)
            root.mkdir(parents=True, exist_ok=True)
            with tarfile.open(tarball, "r:gz") as tar:
                for member, (rel, cap) in MEMBERS.items():
                    if cancel:
                        cancel.check()
                    info = tar.getmember(member)
                    src = tar.extractfile(info) if info.isfile() else None
                    if src is None:
                        raise FingerprintError(f"gói lmfpd thiếu {member}")
                    data = src.read(cap + 1)          # không extract() theo path: chỉ đọc đúng thành viên
                    if len(data) > cap:
                        raise FingerprintError(f"{member} lớn hơn trần cho phép")
                    (root / rel).parent.mkdir(parents=True, exist_ok=True)
                    _write_atomic(root / rel, data)
            _write_atomic(root / "ok.json", json.dumps({
                "sha256": sha, "url": url,
                "version": _read_json(root / "package.json").get("version") or _pin_version(url),
                "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }).encode("utf-8"))
        except tarfile.TarError as e:
            raise FingerprintError(f"tarball lmfpd hỏng: {e}") from None
        except KeyError as e:
            raise FingerprintError(f"gói lmfpd không có thành viên {e}") from None
        except OSError as e:
            raise FingerprintError(f"không ghi được gói lmfpd: {e}") from None
    return package_info()


def _download(url: str, dest: Path, sha: str, cancel: Cancel | None, log,
              timeout: float = 120.0, max_bytes: int = 64 << 20) -> None:
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha512() if len(sha) == 128 else hashlib.sha256()
    done = 0
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/octet-stream"})
        # opener mặc định: tôn trọng proxy hệ thống như self_update (request rời máy)
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as out:
            while True:
                if cancel:
                    cancel.check()
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > max_bytes:
                    raise FingerprintError("gói lmfpd lớn hơn trần cho phép")
                digest.update(chunk)
                out.write(chunk)
                if log:
                    log(done)
        if digest.hexdigest() != sha:
            raise FingerprintError(f"{digest.name} gói lmfpd không khớp — không dùng")
        part.replace(dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- challenge

def load_languages() -> dict:
    try:
        data = json.loads(bundled("languages.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise FingerprintError(f"đọc được languages.json: {e}") from None
    if not isinstance(data, dict) or not data:
        raise FingerprintError("languages.json rỗng")
    return data


def _challenge(length, code, lang, rng):
    return {
        "expected_count": length,
        "lang": code,
        "prompt": lang["space"].join([
            rng.choice(lang["openings"]),
            lang["request"].format(action=rng.choice(lang["actions"]), count=length),
            lang["rules"],
            rng.choice(lang["endings"]),
            rng.choice(lang["separators"]),
            lang["start"],
        ]),
    }


def generate_challenges(count: int, used_lengths=(), languages: dict | None = None,
                        rng=None) -> list[dict]:
    """Đúng generator của lmfpd: độ dài riêng biệt trong 292..332 (trừ độ dài đã dùng), mỗi
    challenge một ngôn ngữ ngẫu nhiên, prompt = opening + request + rules + ending +
    separator + start nối bằng khoảng trắng của ngôn ngữ đó."""
    languages = languages if languages is not None else load_languages()
    rng = rng if rng is not None else secrets.SystemRandom()
    codes = sorted(languages)
    pool = [n for n in range(292, 333) if n not in set(used_lengths)]
    if count > len(pool):
        raise FingerprintError("hết độ dài challenge chưa dùng cho lượt này")
    out = []
    for length in rng.sample(pool, count):
        code = rng.choice(codes)
        out.append(_challenge(length, code, languages[code], rng))
    return out


def parse_numbers(text: str) -> list[int]:
    """Bản Python của parseNumbers trong lmfpd (để đếm tiến trình và cho test; chấm dùng bản gốc)."""
    runs: list[list[int]] = []
    current: list[int] = []
    previous_end = 0
    for match in _DIGITS.finditer(text):
        if current and _LETTER.search(text[previous_end:match.start()]):
            runs.append(current)
            current = []
        value = int(match.group(0))
        if 1 <= value <= 355:
            current.append(value)
        previous_end = match.end()
    if current:
        runs.append(current)
    return max(runs, key=len, default=[])


# ---------------------------------------------------------------- router

def _opener(client_ua: str = ""):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    opener.addheaders = [("User-Agent", client_ua)] if client_ua else []   # trống: không gửi UA
    return opener


def _short(e: BaseException) -> str:
    reason = getattr(e, "reason", None)
    text = str(reason) if reason is not None else str(e)
    return " ".join(text.split())[:200] or type(e).__name__


def router_get(base: str, path: str, token: str | None, timeout: float = 5.0):
    """GET management API của router (loopback, không proxy). 127.0.0.1 hỏng DNS thì thử localhost."""
    hosts = [base]
    if base.startswith("http://127.0.0.1"):
        hosts.append(base.replace("http://127.0.0.1", "http://localhost", 1))
    last: Exception | None = None
    for host in hosts:
        req = urllib.request.Request(host.rstrip("/") + path)
        if token:
            req.add_header("x-9r-cli-token", token)
        try:
            with _opener().open(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError:
            raise                                   # router đã trả lời: lỗi thật, không thử host khác
        except (urllib.error.URLError, OSError, ValueError) as e:
            last = e
    raise FingerprintError(f"router không trả lời {path}: {_short(last)}")


def custom_url(base: str, endpoint: str = "", resolver=None, *, kind: str = "auto") -> str:
    """Resolve the complete sample URL once, before attaching a user key."""
    value = base.strip()
    try:
        parts = urlsplit(value)
    except ValueError:
        raise FingerprintError("Base URL không hợp lệ.") from None
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or re.search(r"[\s\\?#\x00-\x1f\x7f]", value) or len(value) > 2048):
        raise FingerprintError("Nhập Base URL HTTPS, bỏ thông tin đăng nhập, dấu ? và #.")
    route = endpoint.strip()
    if (len(endpoint) > 512 or route == "/" or route.startswith("//") or
            re.search(r"[:\\?#\s\x00-\x1f\x7f]", route) or ".." in route.split("/")):
        raise FingerprintError("Chỉ nhập đường dẫn, ví dụ chat/completions. Đặt địa chỉ máy chủ ở Base URL.")
    path = _custom_request_path(parts.path, route.rstrip("/"), kind)
    try:
        port = parts.port or 443
        addresses = (resolver or socket.getaddrinfo)(parts.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError):
        raise FingerprintError("Không phân giải được Base URL.") from None
    try:
        public = bool(addresses) and all(ipaddress.ip_address(item[4][0].split("%", 1)[0]).is_global
                                         for item in addresses)
    except ValueError:
        public = False
    if not public:
        raise FingerprintError("Chỉ hỗ trợ endpoint HTTPS có địa chỉ IP công khai.")
    return f"https://{parts.netloc}{path}"


def _custom_connection(url: str, timeout: float):
    """Connect only to a revalidated public IP and keep original hostname for TLS verification."""
    parts = urlsplit(url)
    addresses = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    last = None
    for family, kind, proto, _, sockaddr in addresses:
        try:
            if not ipaddress.ip_address(sockaddr[0].split("%", 1)[0]).is_global:
                continue
        except ValueError:
            continue
        raw = socket.socket(family, kind, proto)
        raw.settimeout(timeout)
        try:
            raw.connect(sockaddr)
            tls = ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname)
            conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout)
            conn.sock = tls
            return conn
        except (OSError, ssl.SSLError) as exc:
            raw.close()
            last = exc
    raise OSError("không kết nối được endpoint HTTPS công khai") from last


def _validate_api_key(api_key: str) -> None:
    if not isinstance(api_key, str) or not api_key.strip() or len(api_key) > 4096 or not api_key.isprintable():
        raise FingerprintError("Nhập API key hợp lệ.")


def custom_target(base: str, endpoint: str, api_key: str, kind: str) -> tuple[str, str]:
    _validate_api_key(api_key)
    if kind not in (*KINDS, "auto"):
        raise FingerprintError("Giao thức không hợp lệ.")
    url = custom_url(base, endpoint, kind=kind)
    return url, custom_kind(url, kind)


def _auth_headers(kind: str, key: str, destination: str, client_ua: str) -> dict[str, str]:
    headers = {"x-api-key": key} if destination and kind == "messages" else {"Authorization": f"Bearer {key}"}
    if kind == "messages":
        headers["anthropic-version"] = "2023-06-01"
    if destination:
        client_ua = ua_versions.direct_ua(destination, kind, client_ua)
    if client_ua:
        headers["User-Agent"] = client_ua
    return headers


def custom_models(base: str, endpoint: str, api_key: str, kind: str) -> list[dict]:
    url, kind = custom_target(base, endpoint, api_key, kind)
    model_path = _custom_models_path(urlsplit(url).path, endpoint)
    conn = _custom_connection(url, 10)
    try:
        headers = {"Accept": "application/json", **_auth_headers(kind, api_key, url, settings()["client_ua"])}
        conn.request("GET", model_path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            response.read(1024)
            raise FingerprintError(f"API từ chối tải danh sách mô hình (HTTP {response.status}).")
        raw_body = response.read((2 << 20) + 1)
        if len(raw_body) > 2 << 20:
            raise FingerprintError("Danh sách mô hình vượt quá giới hạn 2 MB.")
        data = json.loads(raw_body.decode("utf-8", "replace"))
        raw = data.get("data", data.get("models", [])) if isinstance(data, dict) else []
        if not isinstance(raw, list):
            raise FingerprintError("Danh sách mô hình không đúng định dạng.")
        return list({item["id"][:200]: {"id": item["id"][:200]} for item in raw[:2000]
                     if isinstance(item, dict) and isinstance(item.get("id"), str)
                     and _fp_model_id(item["id"]) and api_key not in item["id"]}.values())
    except (OSError, ssl.SSLError, http.client.HTTPException, ValueError) as exc:
        raise FingerprintError(clean(f"Không tải được danh sách mô hình: {_short(exc)}", api_key)) from None
    finally:
        conn.close()


def _fp_model_id(value: str) -> bool:
    return bool(value and len(value) <= 200 and not any(ord(ch) < 32 for ch in value))


def _split_custom_path(path: str) -> tuple[str, str]:
    """Keep the provider prefix and API version when splitting a pasted endpoint."""
    path = path.rstrip("/")
    for name, route in _PATHS.items():
        suffix = route.removeprefix("/v1")
        if path.endswith(suffix):
            return path.removesuffix(suffix), name
    return path, ""


def custom_kind(url: str, kind: str) -> str:
    if kind != "auto":
        return kind
    return _split_custom_path(urlsplit(url).path)[1] or "chat"


def _custom_models_path(path: str, endpoint: str = "") -> str:
    root, standard = _split_custom_path(path)
    if not standard and endpoint:
        suffix = endpoint.strip().strip("/").removeprefix("v1/")
        root = root.removesuffix("/" + suffix)
    return root + "/models"


def _custom_request_path(base_path: str, route: str, kind: str = "auto") -> str:
    root, standard = _split_custom_path(base_path)
    if standard and route in ("", _PATHS[standard]) and kind in ("auto", standard):
        return base_path.rstrip("/")
    route = "/" + route.lstrip("/") if route else _PATHS["chat" if kind == "auto" else kind]
    if route.startswith("/v1/") and root.endswith("/v1"):
        route = route.removeprefix("/v1")
    return root + route


def default_kind(api_type: str | None, node_type: str | None = "") -> str:
    """Đường gọi khớp với loại node: responses -> /v1/responses, node anthropic -> /v1/messages,
    còn lại /v1/chat/completions."""
    if api_type == "responses":
        return "responses"
    if api_type == "messages" or (not api_type and node_type == "anthropic-compatible"):
        return "messages"
    return "chat"


# 0.6.5 uses the short name in both provider and routedModel for these catalogues.
# ponytail: drop this table when /api/models exposes the connection provider ID.
_CATALOG_ALIASES = {
    "antigravity": "ag", "claude": "cc", "gemini-cli": "gc", "grok-cli": "gcli",
    "opencode-zen": "ocz", "chatgpt": "cgt", "cline": "cl", "cursor": "cu", "github": "gh",
    "iflow": "if", "kilocode": "kc", "kiro": "kr", "mimo-free": "mmf", "qoder-cn": "qdcn",
    "qoder": "qd", "minimax-code": "mm", "minimax-code-global": "mmg", "veoaifree-web": "veo-free",
    "uc-web": "uc", "opencode": "oc", "google-ai-plan": "gaip", "codex": "cx",
    "elevenlabs": "el", "workbuddy": "wb", "api-airforce": "af", "baidu": "qianfan",
    "bazaarlink": "bzl", "bluesminds": "bm", "kilo-gateway": "kgw", "sambanova": "samba",
    "tencent": "hunyuan", "bedrock": "br", "bedrock-xai": "brx",
    "codebuddy-cn": "cbcn", "codebuddy-intl": "cbai",
}


def router_models(base: str, token: str | None, timeout: float = 5.0) -> list[dict]:
    """Only offer models enabled on at least one active connection. Never query upstreams."""
    active = {}
    for conn in router_get(base, "/api/providers", token, timeout)["connections"]:
        if not isinstance(conn, dict) or conn.get("isActive") is False:
            continue
        provider = conn.get("provider")
        if not isinstance(provider, str) or not provider:
            continue
        data = conn.get("providerSpecificData")
        allowed = data.get("enabledModels") if isinstance(data, dict) else None
        active.setdefault(provider, []).append(allowed if isinstance(allowed, list) else None)
    if not active:
        return []
    aliases = {_CATALOG_ALIASES[p]: p for p in active if p in _CATALOG_ALIASES}
    disabled = router_get(base, "/api/models/disabled", token, timeout)["disabled"]
    if not isinstance(disabled, dict) or not all(isinstance(ids, list) for ids in disabled.values()):
        raise FingerprintError("Danh sách mô hình bị tắt không hợp lệ.")
    nodes = [n for n in router_get(base, "/api/provider-nodes", token, timeout).get("nodes", [])
             if isinstance(n, dict) and isinstance(n.get("id"), str) and n["id"]]
    by_id = {n["id"]: n for n in nodes}
    by_prefix = {n["prefix"]: n for n in nodes if isinstance(n.get("prefix"), str) and n["prefix"]}
    out = []
    for m in router_get(base, "/api/models", token, timeout).get("models", []):
        if not isinstance(m, dict) or not isinstance(m.get("model"), str) or not m["model"].strip():
            continue
        name = m.get("provider")
        if not isinstance(name, str) or not name:
            continue
        node = by_id.get(name) or by_prefix.get(name)
        provider = node["id"] if node else aliases.get(name, name)
        if not any(not allowed or m["model"] in allowed for allowed in active.get(provider, ())):
            continue
        # /api/models appends custom entries after filtering disabled built-ins.
        routed = m.get("routedModel")
        keys = {provider, name, routed.partition("/")[0] if isinstance(routed, str) else name}
        if node and isinstance(node.get("prefix"), str):
            keys.add(node["prefix"])
        if any("*" in disabled.get(k, ()) or m["model"] in disabled.get(k, ()) for k in keys):
            continue
        if node:
            full = f"{node.get('prefix')}/{m['model']}" if node.get("prefix") else m.get("fullModel")
            api_type = node.get("apiType")
        else:
            full, api_type = m.get("fullModel"), None
        if not isinstance(full, str) or not full.strip():
            continue
        out.append({
            "full": full[:200],
            "upstream": m["model"][:200],
            "provider": provider[:120] if node else "",   # id provider theo cách Model Guard gọi
            "node": str((node or {}).get("name") or m.get("provider") or "")[:120],
            "kind": default_kind(api_type, (node or {}).get("type")),
        })
    # model của node tự thêm (người dùng thêm tay, cũng là chỗ hay xảy ra "đè tem") đứng trước danh sách
    # dài của các provider tích hợp — ô chọn chỉ vẽ 400 mục đầu.
    out.sort(key=lambda m: not m["provider"])
    return out


def _expired(value, now: float) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return True
    return stamp.timestamp() <= now if stamp.tzinfo else False


def router_flags(base: str, token: str | None, timeout: float = 5.0) -> dict:
    """Các bước viết lại request của router đang bật (GET /api/settings); router không trả lời thì {}."""
    try:
        data = router_get(base, "/api/settings", token, timeout)
    except (FingerprintError, AttributeError, KeyError, TypeError, ValueError):
        return {}                     # thông tin tuỳ chọn: router thiếu endpoint này không được làm hỏng lượt
    if isinstance(data, dict) and isinstance(data.get("settings"), dict):
        data = data["settings"]
    return {key: bool(data.get(name)) for key, name in _REWRITE_KEYS.items()} if isinstance(data, dict) else {}


def pick_client_key(keys) -> str | None:
    """Key client đầu tiên đang bật, chưa hết hạn, không giới hạn model."""
    now = time.time()
    for item in keys if isinstance(keys, list) else []:
        if not isinstance(item, dict) or item.get("isActive") is not True:
            continue
        key = item.get("key")
        if not isinstance(key, str) or not key.strip() or _expired(item.get("expiresAt"), now):
            continue
        access = item.get("access")
        if isinstance(access, dict) and access.get("restricted"):
            continue
        return key.strip()
    return None


def guard_notes(base: str, token: str | None, upstream: str, timeout: float = 5.0) -> dict:
    """Dòng [MODEL-GUARD] mới nhất của model này trong console ring: id provider theo cách
    guard gọi nó và ID mà upstream thực sự khai (bằng chứng "đè tem" khi guard đã chặn)."""
    want = upstream.strip().lower()
    try:
        logs = router_get(base, "/api/translator/console-logs", token, timeout).get("logs", [])
    except (FingerprintError, AttributeError):
        return {}
    for entry in reversed(logs if isinstance(logs, list) else []):
        line = entry.get("line", "") if isinstance(entry, dict) else str(entry)
        match = _GUARD_LINE.search(line)
        if match and match.group(2).lower() == want:
            mismatch = match.group(3) == "MODEL_MISMATCH"      # chỉ dòng MISMATCH có ID upstream khai
            return {"provider": match.group(1), "reason": match.group(3),
                    "served": (match.group(4) or "") if mismatch else ""}
    return {}


# ---------------------------------------------------------------- lấy mẫu

def request_body(kind: str, model: str, prompt: str) -> dict:
    """Đúng body lmfpd gửi: không temperature, không system; chỉ Anthropic cần max_tokens."""
    message = [{"role": "user", "content": prompt}]
    if kind == "responses":
        return {"model": model, "input": message, "stream": True, "store": False}
    if kind == "messages":
        return {"model": model, "messages": message, "max_tokens": 8192, "stream": True}
    return {"model": model, "messages": message, "stream": True, "stream_options": {"include_usage": True}}


_PATHS = {"responses": "/v1/responses", "chat": "/v1/chat/completions", "messages": "/v1/messages"}


def clean(text, key: str = "") -> str:
    """Chuỗi lỗi an toàn để hiện: bỏ key, gọn khoảng trắng, giới hạn độ dài."""
    out = " ".join(str(text).split())
    if key and key in out:
        out = out.replace(key, "[key]")
    return out[:300]


@dataclass
class Sample:
    lang: str = ""
    expected_count: int = 0
    state: str = "waiting"          # waiting | sending | done | failed
    text: str = field(default="", repr=False)
    count: int = 0
    ms: int = 0
    http: int | None = None
    error: str = ""
    reported: str = ""              # ID model upstream tự khai trong stream
    finish: str = ""
    usage: dict = field(default_factory=dict)
    attempts: int = 1               # số request đã gửi cho mẫu này (gửi lại khi lỗi tạm thời)

    accepted: bool | None = None

    def public(self, can_retry: bool = False) -> dict:
        out = {k: getattr(self, k) for k in ("lang", "expected_count", "state", "count", "ms", "http",
                                             "error", "reported", "finish", "attempts")}
        out["preview"] = " ".join(self.text.split())[:160]
        out["accepted"] = False if self.state == "failed" else self.accepted
        out["can_retry"] = can_retry and out["accepted"] is False
        return out


@dataclass
class SampleResult:
    stop: str = ""                  # guard | refused | cancelled — dừng cả lượt


def _obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def _error(value: dict) -> dict:
    err = (value.get("error") or _obj(value.get("response")).get("error")
           or (value if value.get("type") == "error" else None))
    return err if isinstance(err, dict) else {"message": err} if err else {}


def _feed(kind: str, holder: Sample, event) -> str | None:
    """Một sự kiện SSE -> None | 'done' | 'failed'."""
    if not isinstance(event, dict):
        return None
    typ = str(event.get("type") or "")
    if err := _error(event):
        holder.error = clean(err.get("message") or err.get("code") or "error")
        return "failed"

    if kind == "responses":
        response = _obj(event.get("response"))
        if typ in ("response.created", "response.in_progress") and not holder.reported:
            holder.reported = str(response.get("model") or "")[:200]
        elif typ == "response.output_text.delta":
            holder.text += str(event.get("delta") or "")
        elif typ == "response.completed":
            holder.finish = str(response.get("status") or "completed")
            return "done"
        elif typ in ("response.failed", "response.incomplete"):
            holder.error = clean(_obj(response.get("incomplete_details")).get("reason") or typ)
            return "failed"
    elif kind == "chat":
        choices = event.get("choices") if isinstance(event.get("choices"), list) else []
        choice = _obj(choices[0] if choices else None)
        delta = _obj(choice.get("delta"))
        holder.text += str(delta.get("content") or "")
        if not holder.reported and event.get("model"):
            holder.reported = str(event["model"])[:200]
        if isinstance(event.get("usage"), dict):
            holder.finish = holder.finish or "usage"
        if choice.get("finish_reason"):
            holder.finish = str(choice["finish_reason"])
    else:
        delta = _obj(event.get("delta"))
        if typ == "message_start" and not holder.reported:
            holder.reported = str(_obj(event.get("message")).get("model") or "")[:200]
        elif typ == "content_block_delta" and delta.get("type") == "text_delta":
            holder.text += str(delta.get("text") or "")
        elif typ == "message_stop":
            holder.finish = "stop"
            return "done"
    return None


def _whole_json(kind: str, holder: Sample, value) -> str:
    """Relay bỏ qua stream=true và trả nguyên một JSON."""
    if not isinstance(value, dict):
        holder.error = "phản hồi không đúng định dạng"
        return "failed"
    if err := _error(value):
        holder.error = clean(err.get("message") or err.get("code") or "error")
        return "failed"
    holder.reported = str(value.get("model") or "")[:200]
    if kind == "responses":
        for item in value.get("output") or []:
            for part in (item.get("content") or {}) if isinstance(item, dict) else []:
                holder.text += str((part or {}).get("text") or "")
    elif kind == "messages":
        for block in value.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                holder.text += str(block.get("text") or "")
    else:
        choices = value.get("choices") if isinstance(value.get("choices"), list) else []
        message = _obj(_obj(choices[0] if choices else None).get("message"))
        holder.text += str(message.get("content") or "")
    holder.finish = "json"
    return "done"


def _guard_hit(text: str) -> bool:
    low = text.lower()
    return "model guard" in low or "model_mismatch" in low or "model_unverified" in low


_REFUSAL = re.compile(r"client_not_allowed|unauthorized|forbidden|unavailable \(reset|\blocked\b|rate limit", re.I)


_DENIED = (401, 402, 403, 429)
_DENIED_CODES = tuple(map(str, _DENIED))


def _refusal(status: int, text: str) -> bool:
    """Provider/router từ chối. Qua router, 403 của upstream thường thành 503 kèm khoá model, nên nhìn cả chữ."""
    return status in _DENIED or bool(_REFUSAL.search(text))


# Gửi lại một mẫu gặp lỗi tạm thời (xem _sample): chờ bao lâu, và lỗi nào coi là không tạm thời.
RETRY_PAUSE_S = 3.0
RETRY_PAUSE_MAX_S = 60.0     # router khoá model 2 s sau 429, 30 s sau lỗi concurrency — chờ đủ thì mới gửi lại được
_RESET_HINT = re.compile(r"reset after (\d+(?:\.\d+)?)\s*s", re.I)
_FIXED_SHAPE = re.compile(r"max_output_tokens|max_tokens|content_filter|dài hơn|đúng định dạng", re.I)


class _Quiet(Exception):
    pass


class _Deadline(Exception):
    pass


def _socket_of(resp):
    """Socket nằm dưới response — của http.client trực tiếp hoặc bọc trong urllib — để select thay vì readline chặn."""
    obj = resp
    for _ in range(6):
        if obj is None or isinstance(obj, socket.socket):
            return obj
        obj = getattr(obj, "_sock", None) or getattr(obj, "raw", None) or getattr(obj, "fp", None)
    return None


def _open(base: str, path: str, body: bytes, headers: dict, timeout_s: float, total_s: float,
          began: float, cancel: Cancel | None, custom: bool = False):
    """Gửi POST rồi đợi dòng trạng thái bằng select trên socket, 0,5 s một lần — nên vẫn dừng được.
    Router giữ response header cho tới khi upstream có byte đầu (đo E2E 2026-12-26), mà urllib.open()
    chặn cứng trong lúc chờ header. Không bao giờ gửi lại request."""
    url = urlsplit(base)
    conn = (_custom_connection(base, min(timeout_s, 30.0)) if custom else
            http.client.HTTPConnection(url.hostname or "127.0.0.1", url.port or 80,
                                       timeout=min(timeout_s, 30.0)))
    if not custom:
        conn.connect()
    try:
        request_path = url.path if custom else path
        conn.request("POST", request_path, body=body, headers=headers)
        sock = conn.sock
        while True:
            if cancel:
                cancel.check()
            elapsed = time.monotonic() - began
            if elapsed > total_s:
                raise _Deadline
            if elapsed > timeout_s:
                raise _Quiet
            if select.select([sock], [], [], 0.5)[0]:
                break
        sock.settimeout(timeout_s)
        return conn, conn.getresponse()
    except BaseException:
        conn.close()
        raise


def _lines(resp, cancel: Cancel | None, began: float, timeout_s: float, total_s: float,
           max_bytes: int = 8 << 20):
    """Gate socket refills so HTTPResponse can drain its buffer and parse chunk framing."""
    sock = _socket_of(resp)
    raw = getattr(getattr(resp, "fp", None), "raw", None)
    if sock is None or raw is None:
        yield from resp
        return
    last = began

    def check():
        if cancel:
            cancel.check()
        now = time.monotonic()
        if now - began >= total_s:
            raise _Deadline
        if now - last >= timeout_s:
            raise _Quiet
        return min(0.5, total_s - (now - began), timeout_s - (now - last))

    read = raw.readinto

    def readinto(buffer):
        nonlocal last
        while True:
            wait = check()
            if not (isinstance(sock, ssl.SSLSocket) and sock.pending()):
                if not select.select([sock], [], [], wait)[0]:
                    continue
                check()
            try:
                count = read(buffer)
            except (BlockingIOError, ssl.SSLWantReadError):
                continue
            if count is not None:
                if count:
                    last = time.monotonic()
                return count

    # BufferedReader may already hold the next chunk header or trailer. Waiting above
    # it misses those bytes. SocketIO refills also cover partial HTTP chunk framing.
    timeout = sock.gettimeout()
    sock.setblocking(False)
    raw.readinto = readinto
    buf = b""
    try:
        while True:
            check()
            chunk = resp.read1(65536)
            if not chunk:
                break
            last = time.monotonic()
            buf += chunk
            if len(buf) > max_bytes:
                raise FingerprintError("Phản hồi vượt quá giới hạn đọc.")
            *complete, buf = buf.split(b"\n")
            for line in complete:
                check()
                yield line
    finally:
        del raw.readinto
        if sock.fileno() != -1:
            sock.settimeout(timeout)
    if buf:
        check()
        yield buf


def collect(base: str, kind: str, model: str, prompt: str, expected_count: int, holder: Sample,
            key: str, *, timeout_ms: int, total_ms: int, max_chars: int, client_ua: str = "",
            lang: str = "", cancel: Cancel | None = None, rewrite_off: bool = True,
            custom: bool = False) -> SampleResult:
    """Gửi một challenge qua router hoặc API tùy chỉnh, gom câu trả lời vào `holder`."""
    holder.lang, holder.expected_count, holder.state = lang, expected_count, "sending"
    began = time.monotonic()
    timeout_s, total_s = timeout_ms / 1000, total_ms / 1000
    headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "text/event-stream"}
    headers.update(_auth_headers(kind, key, base if custom else "", client_ua))
    if rewrite_off and not custom:
        headers[REWRITE_OFF_HEADER] = "off"
    body = json.dumps(request_body(kind, model, prompt), ensure_ascii=False).encode("utf-8")

    def done(result: SampleResult | None = None) -> SampleResult:
        holder.ms = int((time.monotonic() - began) * 1000)
        holder.text = holder.text[:max_chars]
        holder.count = min(len(parse_numbers(holder.text)), holder.expected_count)
        if holder.state == "sending":
            holder.state = "done" if holder.text.strip() else "failed"
            if not holder.text.strip():
                holder.error = holder.error or "model trả lời rỗng"
        # Vẫn phải dừng nếu đã nhận mã từ chối rồi mới mất kết nối khi đọc body.
        return result or SampleResult(stop="refused" if holder.http in _DENIED else "")

    def failed(error) -> SampleResult:
        # Một số relay trả HTTP 200, mã chặn chỉ có trong JSON hoặc sự kiện SSE.
        holder.state = "failed"
        holder.error = clean(holder.error, key)
        text = str(error)
        if not custom and _guard_hit(text):
            return done(SampleResult(stop="guard"))
        detail = _error(_obj(error))
        if _refusal(resp.status, text) or any(str(detail.get(k)) in _DENIED_CODES
                                             for k in ("code", "status", "statusCode", "status_code")):
            return done(SampleResult(stop="refused"))
        return done()

    def cancelled() -> SampleResult:
        holder.state, holder.error = "failed", "đã dừng"
        return done(SampleResult(stop="cancelled"))

    try:
        if cancel:
            cancel.check()
        conn, resp = _open(base.rstrip("/"), _PATHS[kind], body, headers, timeout_s, total_s, began, cancel,
                           custom=custom)
        try:
            with resp:
                if resp.status != 200:
                    holder.http = resp.status
                    raw = resp.read(4096).decode("utf-8", "replace")
                    holder.error = raw or f"HTTP {resp.status}"
                    return failed(_json_or_none(raw) or raw)
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" not in ctype and "json" in ctype:
                    value = _json_or_none(resp.read(max(1 << 20, max_chars * 8)))
                    if _whole_json(kind, holder, value) == "failed":
                        return failed(value)
                    return done()
                outcome = None
                for raw_line in _lines(resp, cancel, began, timeout_s, total_s, max(1 << 20, max_chars * 8)):
                    line = raw_line.decode("utf-8", "replace").rstrip("\r")
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        break
                    event = _json_or_none(data)
                    if event is None:
                        continue
                    outcome = _feed(kind, holder, event)
                    if outcome == "failed":
                        return failed(event)
                    if outcome == "done":
                        break
                    holder.count = min(len(parse_numbers(holder.text)), holder.expected_count)
                    if len(holder.text) > max_chars:
                        holder.error, holder.state = f"câu trả lời dài hơn {max_chars} ký tự", "failed"
                        return done()
                # stream hết mà chưa có finish: giữ phần đã có — lmfpd tự xét đủ số hay không
                return done()
        finally:
            conn.close()
    except Cancelled:
        return cancelled()
    except _Quiet:
        holder.state = "failed"
        holder.error = f"provider im lặng quá {timeout_s:g} s"
        return done()
    except _Deadline:
        holder.state = "failed"
        holder.error = f"quá {total_s:g} s"
        return done()
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        if cancel is not None and cancel.event.is_set():
            return cancelled()      # socket đóng vì người dùng dừng, không phải lỗi provider
        holder.state = "failed"
        holder.error = clean(f"{type(e).__name__}: {_short(e)}", key)
        return done()


def _json_or_none(raw) -> object | None:
    try:
        return json.loads(raw)
    except (ValueError, TypeError, UnicodeDecodeError):
        return None


# ---------------------------------------------------------------- chấm và kết luận

def bank_data(root: Path, version: str | None = None) -> Path:
    if _pin() != (PACKAGE_URL, PACKAGE_SHA256):
        return root / "data"
    active = version is None
    if active:
        version = _read_json(root / "bank.json").get("version")
    if version == PACKAGE_VERSION or not isinstance(version, str) or not re.fullmatch(r"0\.0\.[0-9]{13}", version):
        return root / "data"
    folder = root / ("bank-" + version)
    if active and not all((folder / name).is_file() for name in ("shared_detector.bin", "unified_bank.json")):
        return root / "data"
    return folder


def _scorer_node() -> str:
    node = app_paths.which_on_path("node")
    if not node:
        raise FingerprintError("không thấy node trên PATH — chấm fingerprint cần Node >= 22")
    return node


def _check_scorer() -> None:
    node = _scorer_node()
    try:
        proc = subprocess.run([node, "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise FingerprintError("không chạy được node — chấm fingerprint cần Node >= 22") from None
    version = re.fullmatch(rb"v(\d+)\.\d+\.\d+(?:[-+][\w.-]+)?\s*", proc.stdout)
    if proc.returncode or not version or int(version[1]) < 22:
        raise FingerprintError("node không tương thích — chấm fingerprint cần Node >= 22")


def score(pkg_dir: Path, rounds: list[list[tuple[str, int]]], *, data_dir: Path | None = None) -> dict:
    """Chấm từng vòng (3 câu trả lời) bằng lmfpd trong node. Trả về dict của score.mjs."""
    node = _scorer_node()
    packed = [[{"text": text, "expected_count": count} for text, count in round] for round in rounds]
    payload = json.dumps({"rounds": packed}, ensure_ascii=False).encode("utf-8")
    try:
        proc = subprocess.run([node, os.fspath(bundled("score.mjs")), os.fspath(pkg_dir),
                               os.fspath(data_dir or bank_data(Path(pkg_dir)))], input=payload,
                              capture_output=True, timeout=180,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise FingerprintError("node chấm điểm quá 180 s") from None
    except OSError as e:
        raise FingerprintError(f"không chạy được node: {e}") from None
    out = _json_or_none(proc.stdout.decode("utf-8", "replace") or "{}")
    if proc.returncode != 0 or not isinstance(out, dict) or not out.get("ok"):
        detail = (out.get("error") if isinstance(out, dict) else "") or proc.stderr.decode("utf-8", "replace")[-300:]
        raise FingerprintError(f"lmfpd không chấm được: {clean(detail) or 'node thoát không thông báo'}")
    return out


def plain(name) -> str:
    n = str(name).strip().lower().rsplit("/", 1)[-1]
    n = re.sub(r":uncensored\b", "-uncensored", n)
    n = re.split(r"[:\[(]", n, maxsplit=1)[0]
    return re.sub(r"[._ ]", "-", n)


_DATE_SUFFIX = re.compile(r"-(?:\d{4}-\d{2}-\d{2}|\d{6,8}|\d{4})$")


def _is_extra(rest: str) -> bool:
    """Phần đuôi sau tên ngắn chỉ là ngày phát hành (2026, 20261201, 2026-12-01) hoặc từ cài đặt."""
    rest = _DATE_SUFFIX.sub("", rest)
    return all((len(w) >= 4 and w.isdigit()) or w in _EXTRA_WORDS for w in rest.split("-") if w)


def find_id(ids, model: str) -> str | None:
    """ID trong ngân hàng thuộc về tên provider dùng: tên trọn, hoặc tên + hậu tố cài đặt."""
    want = plain(model)
    have_list = [str(i) for i in ids]
    for have_id in have_list:
        if plain(have_id) == want:
            return have_id
    if want in BANK_SAME:                          # ngân hàng không có mục riêng cho tên này
        for have_id in have_list:
            if plain(have_id) == BANK_SAME[want]:
                return have_id
    best: tuple[str, str] | None = None
    for have_id in have_list:
        have = plain(have_id)
        long_, short = (want, have) if len(want) > len(have) else (have, want)
        rest = long_[len(short):] if long_.startswith(short) else ""
        if rest.startswith("-") and _is_extra(rest) and (best is None or len(short) > len(best[1])):
            best = (have_id, short)
    return best[0] if best else None


def _verdict(verdict: str, percent=None, note: str = "", named=None, top=()) -> dict:
    return {"verdict": verdict, "percent": percent, "note": note, "summary": note, "top": list(top), "named": named}


def judge(model: str, analysis: dict, threshold: float = DEFAULT_THRESHOLD) -> dict:
    """Một vòng đã chấm -> kết luận, theo quy tắc exo-switch dùng cho Dubias."""
    ranked = [r for r in analysis.get("ranked") or [] if isinstance(r, dict) and r.get("model")]
    top5 = ranked[:5]

    def say(verdict: str, percent=None, note: str = "", named=None) -> dict:
        return _verdict(verdict, percent, note, named, top5)

    decision = analysis.get("decision")
    if decision == "not_model":
        return say("not_model", None, "Các số đi theo quy luật như chương trình sinh ra, không giống "
                                     "trả lời của mô hình ngôn ngữ — không xếp hạng.")
    used = analysis.get("used_outputs")
    if decision not in ("ranked", "partial") or not ranked:
        return say("unscorable", None, f"Chỉ có {used}/3 câu trả lời đủ số để chấm.")
    top = ranked[0]
    if top.get("p") is None:
        if decision == "partial" or (isinstance(used, int) and used < 3):
            # 1–2 câu trả lời: lmfpd vẫn xếp hạng nhưng không có độ tin cậy — chỉ báo gần nhất, không kết luận
            return say("unsure", None, f"Chỉ dùng được {used}/3 câu trả lời — gần nhất là {top['name']}, "
                                       "chưa đủ để kết luận; chạy thêm một vòng.")
        return say("unsure", None, "lmfpd không tính được độ tin cậy cho vòng này — chạy lại.")
    named_id = find_id([r["model"] for r in ranked], model)
    if named_id is None:
        return say("unlisted", top["p"], f"Ngân hàng tham chiếu chưa có dấu vân của {model}; "
                                         f"gần nhất là {top['name']}.")
    mine = next(r for r in ranked if r["model"] == named_id)
    if top["model"] == named_id and mine["p"] >= threshold:
        return say("real", mine["p"], f"Các câu trả lời khớp {mine['name']}.", mine)
    if top["model"] != named_id and top["p"] >= threshold:
        same = ("cùng hãng, khác model" if top.get("family") and top.get("family") == mine.get("family")
                else "khác hãng")
        return say("fake", top["p"], f"Các câu trả lời khớp {top['name']} thay vì "
                                     f"{mine['name']} ({same}).", mine)
    return say("unsure", top["p"], f"Quá sát giữa {top['name']} và các model khác — chạy thêm một vòng.", mine)


def _names(verdicts: list[dict]) -> str:
    names = sorted({(v.get("top") or [{}])[0].get("name") or "?" for v in verdicts})
    return "/".join(names)


def summarize(verdicts: list[dict]) -> dict:
    """Gộp các vòng: có vòng khớp model khác mà không vòng nào khớp đúng -> fake; ngược lại -> real;
    hai phía đều có -> unsure; không vòng nào chấm được -> kết luận trơ đầu tiên."""
    real = [v for v in verdicts if v.get("verdict") == "real"]
    fake = [v for v in verdicts if v.get("verdict") == "fake"]
    if fake and not real:
        out = dict(max(fake, key=lambda v: v["percent"] or 0))
    elif real and not fake:
        out = dict(max(real, key=lambda v: v["percent"] or 0))
    elif real and fake:
        out = _verdict("unsure", None, f"Các vòng không thống nhất: {len(real)} vòng khớp {_names(real)}, "
                                       f"{len(fake)} vòng khớp {_names(fake)}.")
    else:
        out = dict(verdicts[0]) if verdicts else _verdict("failed", None, "Không có vòng nào để chấm.")
    out["rounds"] = {"real": len(real), "fake": len(fake), "other": len(verdicts) - len(real) - len(fake)}
    return out


# ---------------------------------------------------------------- job

@dataclass
class Target:
    model: str                       # chuỗi gửi cho router, ví dụ "omniai/gpt-6.3-astra"
    upstream: str                    # tên model provider nhận — cũng là tên ngân hàng dùng
    provider: str = ""               # id provider theo cách Model Guard gọi (rỗng = chưa biết)
    kind: str = "auto"               # responses | chat | messages | auto


class Job:
    def __init__(self, jid: str, target: Target, rounds: int, threshold: float, base: str,
                 token: str | None, config: dict, *, mode: str = "router", api_key: str = "",
                 endpoint: str = ""):
        self.id = jid
        self.target = target
        self.base = base
        self.token = token
        self.mode = mode
        self.api_key = api_key
        self.endpoint = endpoint
        self.threshold = threshold
        self.config = config
        self.cancel = Cancel()
        self.state = "starting"       # starting | package | sampling | scoring | done | failed
        self.error = ""
        self.package: dict = {}
        self.bank: dict = {}
        self.kind = target.kind if target.kind in KINDS else ""
        self.rounds: list[dict] = [{"samples": [Sample() for _ in range(SAMPLES_PER_ROUND)], "verdict": None}
                                   for _ in range(rounds)]
        self.verdict: dict = {}
        self.guard: dict = {}         # id provider + ID upstream khai, lấy từ log Model Guard
        self.flags: dict = {}         # các bước viết lại request của router đang bật (router_flags)
        self.requests = 0             # số request đã gửi lên router trong lượt này
        self.retried = 0              # số request gửi lại vì lỗi tạm thời
        self.started = time.time()
        self.finished: float | None = None
        self.superseded = False

    def live(self) -> bool:
        return self.finished is None

    def can_retry(self) -> bool:
        if (self.live() or self.superseded or self.state != "done" or self.cancel.event.is_set()
                or self.guard or self.verdict.get("verdict") in (None, "blocked", "cancelled")):
            return False
        return self.mode in ("router", "custom")

    def snapshot(self) -> dict:
        can_retry = self.can_retry()
        return {
            "id": self.id, "state": self.state, "mode": self.mode, "error": self.error, "can_retry": can_retry,
            "target": vars(self.target), "kind": self.kind, "threshold": self.threshold,
            "package": self.package, "bank": self.bank, "guard": self.guard, "flags": self.flags,
            "requests": self.requests, "retried": self.retried,
            "rounds": [{"samples": [s.public(can_retry) for s in r["samples"]], "verdict": r["verdict"]}
                       for r in self.rounds],
            "verdict": self.verdict,
            "started": self.started, "finished": self.finished,
        }


class Jobs:
    """Một lượt fingerprint chạy nền; chỉ một lượt cùng lúc để số request lên provider luôn giới hạn."""

    def __init__(self, keep: int = 6):
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._current: Job | None = None
        self.keep = keep

    def current(self) -> Job | None:
        with self._lock:
            job = self._current
            return job if job is not None and job.live() else None

    def last(self) -> Job | None:
        with self._lock:
            return self._jobs.get(self._order[-1]) if self._order else None

    def start(self, *, base: str, token: str | None, target: Target, rounds: int,
              threshold: float | None = None, config: dict | None = None, mode: str = "router",
              api_key: str = "", endpoint: str = "") -> Job:
        config = settings() if config is None else config
        rounds = max(1, min(int(rounds), int(config["max_rounds"])))
        threshold = float(config["threshold"] if threshold is None else threshold)
        with self._lock:
            if self._current is not None and self._current.live():
                raise FingerprintError("đang có một lượt fingerprint chạy — dừng nó trước")
            job = Job(os.urandom(8).hex(), target, rounds, threshold, base, token, config,
                      mode=mode, api_key=api_key, endpoint=endpoint)
            return self._launch(job)

    def _launch(self, job: Job) -> Job:
        """Caller holds the lock, so only the latest job can be retried."""
        if self._current:
            self._current.superseded = True
        self._current = job
        self._jobs[job.id] = job
        self._order.append(job.id)
        for old in self._order[:-self.keep]:
            self._jobs.pop(old, None)
        self._order = [j for j in self._order if j in self._jobs]
        threading.Thread(target=run_job, args=(job,), daemon=True, name="fingerprint").start()
        return job

    def retry(self, jid: str, round_index: int, sample_index: int | None, language: str, token: str | None,
              *, api_key: str = "", destination: str = "", kind: str = "") -> Job:
        old = self.last()
        if not old or old.id != jid or not old.can_retry():
            raise FingerprintError("Chỉ có thể thử lại lượt gần nhất đã hoàn tất.")
        if type(round_index) is not int or not 0 <= round_index < len(old.rounds):
            raise FingerprintError("Vòng không hợp lệ.")
        if old.mode == "custom":
            if token is not None or destination != old.base or kind != old.kind:
                raise FingerprintError("Dùng đúng địa chỉ và giao thức của lượt trước.")
            _validate_api_key(api_key)
        elif api_key or destination or kind or not isinstance(token, str) or not token.strip():
            raise FingerprintError("Không đọc được token của 9router.")
        if not isinstance(language, str) or (sample_index is None and language):
            raise FingerprintError("Ngôn ngữ không hợp lệ.")
        job = Job(os.urandom(8).hex(), old.target, len(old.rounds), old.threshold, old.base, token,
                  {**old.config, "retries": 0}, mode=old.mode, api_key=api_key, endpoint=old.endpoint)
        job.kind = old.kind
        # A retry reuses other rounds' verdicts, so all rounds must share one bank.
        job.bank = {"version": old.bank.get("version")}
        samples = job.rounds[round_index]["samples"]
        if sample_index is not None:
            if type(sample_index) is not int or not 0 <= sample_index < SAMPLES_PER_ROUND:
                raise FingerprintError("Mẫu không hợp lệ.")
            previous = old.rounds[round_index]["samples"]
            sample = previous[sample_index]
            if sample.state != "failed" and sample.accepted is not False:
                raise FingerprintError("Chỉ có thể thử lại mẫu không được chấm.")
            language = language or sample.lang
            if language not in load_languages():
                raise FingerprintError("Ngôn ngữ không hợp lệ.")
            samples = [replace(s) for s in previous]
            samples[sample_index] = Sample(lang=language, expected_count=sample.expected_count)
        job.rounds = old.rounds.copy()
        job.rounds[round_index] = {"samples": samples, "verdict": None}
        if old.mode == "router":
            try:
                models = router_models(job.base, token)
            except (OSError, FingerprintError, KeyError, ValueError, TypeError, AttributeError):
                raise FingerprintError("Không kiểm tra được danh sách mô hình của 9router.") from None
            if not any(m["full"] == job.target.model and m["upstream"] == job.target.upstream
                       and m["provider"] == job.target.provider for m in models):
                raise FingerprintError("Mô hình hoặc nhà cung cấp không còn hoạt động.")
        with self._lock:
            if self._current is not old or not old.can_retry():
                raise FingerprintError("Đã có lượt khác, hãy tải lại kết quả.")
            return self._launch(job)

    def get(self, jid: str) -> Job | None:
        with self._lock:
            return self._jobs.get(jid)

    def cancel(self, jid: str = "") -> Job | None:
        """Báo dừng một lượt đang chạy; trả về job đó, hoặc None khi không có lượt nào đang chạy."""
        with self._lock:
            job = self._jobs.get(jid) if jid else self._current
            if job is None or not job.live():
                return None
            job.cancel.set()
            return job


JOBS = Jobs()


def _node_kind(base: str, token: str | None, provider: str) -> tuple[str | None, str]:
    try:
        nodes = router_get(base, "/api/provider-nodes", token, 10.0).get("nodes", [])
    except (FingerprintError, AttributeError):
        return None, ""
    for node in nodes:
        if isinstance(node, dict) and node.get("id") == provider:
            return node.get("apiType"), node.get("type") or ""
    return None, ""


def _same_name(served: str, upstream: str) -> bool:
    s, u = plain(served), plain(upstream)
    return s == u or (u in BANK_SAME and s == BANK_SAME[u]) or (s in BANK_SAME and BANK_SAME[s] == u)


def _stop(job: Job, reason: str) -> None:
    """Không dùng ID từ Model Guard để kết luận khi chưa chấm được mẫu."""
    job.state = "done"
    if reason == "guard":
        served = job.guard.get("served")
        pair = f"{job.guard.get('provider') or job.target.provider}/{job.target.upstream}"
        if served and not _same_name(served, job.target.upstream):
            job.error = (f"Model Guard đã chặn vì nhà cung cấp khai ID {served} thay vì "
                         f"{job.target.upstream}. Chưa đủ mẫu để kết luận.")
        elif served:
            job.error = f"Model Guard đang chặn {pair} bằng rule dù ID trùng khớp. Chưa thể chấm điểm."
        elif job.guard.get("reason") == "MODEL_UNVERIFIED":
            job.error = "Model Guard (chế độ strict) đã chặn vì nhà cung cấp không trả về ID mô hình."
        else:
            job.error = (f"Model Guard đã chặn request ({job.guard.get('reason') or 'MODEL_MISMATCH'}) nhưng log "
                         "router chưa ghi ID upstream khai — xem bảng log 9router.")
        job.verdict = {**_verdict("blocked", None, job.error), "source": "guard"}
    elif reason == "refused":
        job.error = "Provider hoặc router từ chối request — dừng cả lượt, không thử lại với danh tính khác."
        job.verdict = _verdict("blocked", None, job.error)
    else:
        job.error = "Đã dừng."
        job.verdict = _verdict("cancelled", None, job.error)


def _transient(holder: Sample) -> bool:
    """Lỗi tạm thời phía provider/router: 5xx, 408, đứt kết nối, im lặng, trả lời rỗng — gửi lại đáng giá.
    4xx (request sai) và câu trả lời bị cắt vì dạng (hết token, quá dài) gửi lại cũng y như cũ."""
    if holder.state != "failed" or holder.text.strip():
        return False
    if holder.http is not None and holder.http < 500 and holder.http != 408:
        return False
    return not _FIXED_SHAPE.search(holder.error or "")


def _retry_wait(hint: str) -> float:
    """Bao nhiêu giây trước khi gửi lại: đủ thời gian router còn khoá model ('reset after Ns' trong thông báo),
    trong trần RETRY_PAUSE_MAX_S; không có gợi ý thì mặc định. Gửi khi còn khoá thì router trả 503 ngay."""
    match = _RESET_HINT.search(hint or "")
    if not match:
        return RETRY_PAUSE_S
    return min(max(float(match.group(1)), 1.0), RETRY_PAUSE_MAX_S)


def _pause(cancel: Cancel, hint: str) -> None:
    """Chờ trước khi gửi lại; người dùng bấm dừng thì thôi chờ ngay."""
    until = time.monotonic() + _retry_wait(hint)
    while True:
        if cancel:
            cancel.check()
        left = until - time.monotonic()
        if left <= 0:
            return
        (cancel.event if cancel else threading.Event()).wait(min(0.2, left))


def _sample(job: Job, challenge: dict, holder: Sample, key: str) -> SampleResult:
    """Một challenge qua router. Lỗi tạm thời thì gửi lại đúng challenge đó (cùng danh tính, nối tiếp) tối đa
    cfg['retries'] lần; bị Model Guard hoặc provider chặn thì không bao giờ gửi lại."""
    cfg = job.config
    retries = 0 if job.mode == "custom" else int(cfg.get("retries", 0))
    result = SampleResult()
    for attempt in range(retries + 1):
        job.cancel.check()
        if attempt:
            job.retried += 1
            for name in ("text", "reported", "finish", "error"):
                setattr(holder, name, "")
            holder.count, holder.http, holder.usage, holder.attempts = 0, None, {}, attempt + 1
        result = collect(job.base, job.kind, job.target.model, challenge["prompt"], challenge["expected_count"],
                         holder, key, timeout_ms=cfg["timeout_ms"], total_ms=cfg["total_ms"],
                         max_chars=cfg["max_chars"], client_ua=cfg["client_ua"], lang=challenge["lang"],
                         cancel=job.cancel, rewrite_off=not cfg.get("keep_rewrite"), custom=job.mode == "custom")
        job.requests += 1
        if result.stop or attempt >= retries or not _transient(holder):
            return result
        _pause(job.cancel, holder.error)
    return result


def _annotate(verdict: dict, job: Job) -> dict:
    """Kết luận kèm ghi chú khi request fingerprint không còn đúng dạng tham chiếu của lmfpd."""
    notes = []
    if job.retried:
        notes.append(f"{job.retried} request gặp lỗi tạm thời đã được gửi lại — tổng cộng {job.requests} request.")
    fixed = [label for key, label in (("rea", "REA Allow"), ("custom", "Custom Prompt")) if job.flags.get(key)]
    if fixed:
        notes.append(f"router đang bật {' và '.join(fixed)} nên request fingerprint mang thêm system prompt mà "
                     "không tắt được theo request (khác dạng tham chiếu của lmfpd) — nếu kết quả là 'unsure' thì "
                     "tắt tạm trên 9router rồi chạy lại")
    kept = [label for key, label in (("ponytail", "Ponytail"), ("caveman", "Caveman")) if job.flags.get(key)]
    if job.config.get("keep_rewrite") and kept:
        notes.append(f"request fingerprint vẫn chịu {'/'.join(kept)} theo 9R_FP_KEEP_REWRITE")
    if notes:
        verdict = {**verdict, "note": " ".join(filter(None, [verdict.get("note", ""), " ".join(notes)]))}
    return verdict


def run_job(job: Job) -> None:
    """Chạy trọn một lượt: gói -> key -> lấy mẫu -> chấm -> kết luận. An toàn để gọi trực tiếp trong test."""
    key = ""
    try:
        _check_scorer()
        job.state = "package"
        job.package = install_package(job.cancel)
        root = Path(job.package["dir"])
        data = bank_data(root, job.bank.get("version"))
        version = job.package.get("version", PACKAGE_VERSION) if data.name == "data" else data.name.removeprefix("bank-")
        languages = load_languages()
        if job.mode == "custom":
            key = job.api_key
        else:
            key = pick_client_key(router_get(job.base, "/api/keys", job.token, 10.0).get("keys")) or ""
            if not key:
                raise FingerprintError("router không có key client nào đang bật và không giới hạn model — "
                                       "tạo một key trên dashboard 9router rồi thử lại")
            job.flags = router_flags(job.base, job.token)
            if not job.kind:
                job.kind = default_kind(*_node_kind(job.base, job.token, job.target.provider))
        job.state = "sampling"
        pending = [rnd for rnd in job.rounds if rnd["verdict"] is None]
        used = [s.expected_count for rnd in job.rounds for s in rnd["samples"] if s.expected_count]
        for rnd in pending:
            waiting = [s for s in rnd["samples"] if s.state == "waiting"]
            if len(waiting) == 1:
                s = waiting[0]
                challenges = [_challenge(s.expected_count, s.lang, languages[s.lang], secrets.SystemRandom())]
            else:
                challenges = generate_challenges(SAMPLES_PER_ROUND, used, languages)
                used += [c["expected_count"] for c in challenges]
            for challenge, holder in zip(challenges, waiting, strict=True):
                result = _sample(job, challenge, holder, key)
                if result.stop == "guard" and job.mode == "router":
                    job.guard = guard_notes(job.base, job.token, job.target.upstream)
                if result.stop:
                    raise _Stopped(result.stop)
        job.cancel.check()
        job.state = "scoring"
        packed = [[(s.text, s.expected_count) if s.state == "done" else ("", s.expected_count or 1)
                   for s in rnd["samples"]] for rnd in pending]
        result = score(root, packed, data_dir=data)
        job.cancel.check()
        job.bank = {"version": version, "built_at": result.get("bank_built_at"), "models": result.get("models"),
                    "rerank": bool(result.get("rerank"))}
        for rnd, analysis in zip(pending, result.get("rounds", []), strict=True):
            for d in analysis.get("diagnostics") or []:
                i = d.get("index")
                if type(i) is int and 0 <= i < SAMPLES_PER_ROUND and isinstance(d.get("accepted"), bool):
                    rnd["samples"][i].accepted = d["accepted"]
            rnd["verdict"] = (judge(job.target.upstream, analysis, job.threshold) if analysis.get("ok")
                              else _verdict("failed", None, clean(analysis.get("error"))))
        job.verdict = summarize([r["verdict"] for r in job.rounds])
        if job.mode == "router":
            job.verdict = _annotate(job.verdict, job)
        job.state = "done"
    except Cancelled:
        _stop(job, "cancelled")
    except _Stopped as e:
        _stop(job, e.reason)
    except Exception as e:  # noqa: BLE001  mọi lỗi đều thành thông báo đã lọc key
        job.state = "failed"
        job.error = clean(str(e) if isinstance(e, FingerprintError) else f"{type(e).__name__}: {e}", key)
        job.verdict = _verdict("failed", None, job.error)
    finally:
        job.api_key = ""
        job.finished = time.time()
