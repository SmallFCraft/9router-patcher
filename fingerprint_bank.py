"""Update only lmfpd reference data. Keep running the pinned scorer."""
import base64
import json
import random
import re
import tarfile
import tempfile
import threading
import time
import urllib.request
from datetime import datetime
from http.client import HTTPException
from pathlib import Path

import fingerprint as fp


_LOCK = threading.Lock()
_REGISTRY = "https://registry.npmjs.org/lmfpd"
_DAY = 86400


def status() -> dict:
    if fp._pin() != (fp.PACKAGE_URL, fp.PACKAGE_SHA256):
        return {"custom": True}
    root = fp.package_dir()
    state = fp._read_json(root / "bank.json")
    if not isinstance(state.get("checked"), int) or not re.fullmatch(r"0\.0\.[0-9]{13}", str(state.get("version"))):
        return {"version": fp.PACKAGE_VERSION, "checked": 0}
    if state["version"] != fp.PACKAGE_VERSION and fp.bank_data(root) == root / "data":
        return {"version": fp.PACKAGE_VERSION, "checked": 0,
                "error": "Thiếu tệp tham chiếu. Đang dùng bản gốc. Hãy kiểm tra cập nhật."}
    return state


def _latest() -> tuple[str, str]:
    with urllib.request.urlopen(urllib.request.Request(_REGISTRY + "/latest"), timeout=10) as response:
        meta = json.loads(response.read(512 << 10))
    version = meta["version"]
    if meta["name"] != "lmfpd" or not re.fullmatch(r"0\.0\.[0-9]{13}", version):
        raise fp.FingerprintError("Phiên bản lmfpd không tương thích.")
    algorithm, _, encoded = meta["dist"]["integrity"].partition("-")
    digest = base64.b64decode(encoded, validate=True)
    if algorithm != "sha512" or len(digest) != 64:
        raise fp.FingerprintError("Thiếu mã kiểm tra SHA-512 của gói lmfpd.")
    return version, digest.hex()


def _read_bank(folder: Path) -> tuple[str, set[str]]:
    bank = fp._read_json(folder / "unified_bank.json")
    models = bank.get("models")
    if bank.get("schema") != "robust-number-fingerprint-bank" or not isinstance(models, list) or not models:
        raise fp.FingerprintError("Dữ liệu tham chiếu không hợp lệ.")
    ids = {m["id"] for m in models}
    if len(ids) != len(models) or not all(isinstance(i, str) and 0 < len(i) <= 256 and i.isprintable() for i in ids):
        raise fp.FingerprintError("Danh sách mô hình không hợp lệ.")
    built = bank["built_at"]
    if not isinstance(built, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", built):
        raise fp.FingerprintError("Thiếu ngày tạo ngân hàng.")
    datetime.fromisoformat(built)  # Validate calendar dates even on rollback.
    return built, ids


def _verify(root: Path, folder: Path, expected: int):
    # Exercise the pinned decoder and scorer without sending any provider request.
    rng = random.Random(42)
    samples = [(" ".join(str(rng.randint(1, 355)) for _ in range(300)), 300) for _ in range(3)]
    result = fp.score(root, [samples], data_dir=folder)
    trial = result["rounds"][0]
    if result["models"] != expected or not trial.get("ok") or trial.get("used_outputs") != 3:
        raise fp.FingerprintError("Ngân hàng không tương thích với bộ chấm điểm hiện tại.")


def _publish(root: Path, state: dict, data: Path | None = None) -> dict:
    # Same lock as Jobs.start/retry. Don't hold it during network I/O or scoring.
    with fp.JOBS._lock:
        if fp.JOBS._current and fp.JOBS._current.live():
            return {**status(), "error": "Đang lấy mẫu. Ngân hàng chưa thay đổi."}
        if data is not None:
            folder = fp.bank_data(root, state["version"])
            folder.mkdir(exist_ok=True)
            for file in data.iterdir():
                file.replace(folder / file.name)
        state["checked"] = int(time.time())
        fp._write_atomic(root / "bank.json", json.dumps(state).encode())
    return state


def _stage(root: Path, version: str, digest: str, current: str, date: str, previous: set[str]) -> dict:
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        archive = Path(tmp) / "lmfpd.tgz"
        fp._download(f"{_REGISTRY}/-/lmfpd-{version}.tgz", archive, digest, None, None, timeout=30)
        data = Path(tmp) / "data"
        data.mkdir()
        with tarfile.open(archive, "r|gz") as tar:
            for member in tar:
                if member.offset_data + member.size > 256 << 20:
                    raise fp.FingerprintError("Gói lmfpd quá lớn.")
                if member.name not in ("package/data/shared_detector.bin", "package/data/unified_bank.json"):
                    continue
                rel, cap = fp.MEMBERS[member.name]
                if not member.isfile() or not 0 < member.size <= cap:
                    raise fp.FingerprintError("Tệp dữ liệu lmfpd không hợp lệ.")
                with (data / Path(rel).name).open("xb") as out:
                    out.write(tar.extractfile(member).read(cap))
        built, ids = _read_bank(data)
        if not (data / "shared_detector.bin").is_file() or datetime.fromisoformat(built) < datetime.fromisoformat(date):
            raise fp.FingerprintError("Thiếu bộ nhận diện hoặc dữ liệu cũ hơn bản đang dùng.")
        _verify(root, data, len(ids))
        return _publish(root, {"version": version, "built_at": built, "models": len(ids),
                               "previous": current, "added": sorted(ids - previous)}, data)


def refresh(*, force=False, rollback=False) -> dict:
    if not _LOCK.acquire(blocking=False):
        return {**status(), "error": "Đang kiểm tra cập nhật ngân hàng."}
    try:
        state = status()
        if state.get("custom") or (not force and not rollback and 0 <= time.time() - state["checked"] < _DAY):
            return state
        if fp.JOBS.current():
            return {**state, "error": "Chờ lượt kiểm tra mô hình kết thúc rồi thử lại."}
        if fp.package_info()["state"] != "ready":
            if not force:
                return state
            fp.install_package()
        root = fp.package_dir()
        current = state["version"]
        try:
            if rollback:
                if not state.get("previous"):
                    return {**state, "error": "Không còn bản trước để khôi phục."}
                version = state["previous"]
                folder = fp.bank_data(root, version)
                built, models = _read_bank(folder)
                _verify(root, folder, len(models))
                updated = {"version": version, "built_at": built, "models": len(models), "hold": current}
            else:
                version, digest = _latest()
                date, previous = _read_bank(fp.bank_data(root))
                if version > current and (force or version > state.get("hold", "")):
                    return _stage(root, version, digest, current, date, previous)
                updated = {**state, "built_at": date, "models": len(previous), "error": ""}
        except fp.FingerprintError as exc:
            updated = {**state, "error": str(exc)}
        except (OSError, HTTPException, EOFError, ValueError, TypeError, AttributeError, LookupError, tarfile.TarError):
            updated = {**state, "error": "Không thể cập nhật ngân hàng. Vẫn dùng bản hiện tại."}
        return _publish(root, updated)
    except (OSError, HTTPException, fp.FingerprintError):
        return {**status(), "error": "Không thể cài dữ liệu tham chiếu. Kiểm tra kết nối và quyền ghi."}
    finally:
        _LOCK.release()


def run_worker(stop: threading.Event):
    delay = 15
    while not stop.wait(delay):
        state = refresh()
        delay = min(_DAY, max(300, _DAY + state.get("checked", 0) - time.time()))
