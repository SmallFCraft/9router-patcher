"""9router patch manager UI — 2 pages + background update job with SSE console.

Local-only tool with write access to node_modules: binds 127.0.0.1:20129, refuses any request
not addressed to that fixed address, and every POST must carry our own Origin/Referer.
Never reads data.sqlite, never logs .env.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import signal
import socket
import sys
import threading
import time
import urllib.request
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates

import app_paths
import autostart
import boot_doctor
import engine
import fingerprint
import fingerprint_bank
import self_update
import ua_versions
import version

try:
    import updater                      # written in parallel; UI must boot without it
    from traffic_clients import connected_apps
except ImportError:                     # pragma: no cover
    updater = None

HERE = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 20129
PATCHER_INSTANCE = os.urandom(16).hex()
PROBE_TIMEOUT = 0.5                     # loopback probes only (router + headroom); the version
                                        # probes leave the box and use updater's own timeouts
ROUTER_PORT = 20128
ROUTER_STATS = f"http://{HOST}:{ROUTER_PORT}/api/usage/stats"
HEADROOM_READYZ = f"http://{HOST}:8787/readyz"

# Fixed identity of this server. Never derived from the request's own Host header: a
# DNS-rebinding page on evil.example that resolves to 127.0.0.1 controls both Host and
# Origin, so comparing them to each other always passes.
OWN_HOSTS = frozenset({f"{HOST}:{PORT}", f"localhost:{PORT}"})
OWN_ORIGINS = frozenset({f"http://{h}" for h in OWN_HOSTS})

# Lock-probe cache: GET /update must render instantly (handle64 alone takes ~37.6s), so the
# probe runs only when asked — via ?probe=1, GET /update/locks (JS background probe), or the
# update pipeline itself. error None = chưa probe lần nào; "" = probe sạch; str = probe lỗi.
LOCK_CACHE: dict = {"locks": [], "error": None, "probed_at": 0.0}
LAST_UPDATE_STEPS: list = []            # kết quả job gần nhất để GET /update render lại

HISTORY_FILE = app_paths.get_history_file()   # 1 job = 1 dòng JSON, chọn theo thời gian
HISTORY_KEEP = 50


# ---------------------------------------------------------------- probes (all degrade)

def _get_json(url: str, token: str | None = None, *, timeout: float = PROBE_TIMEOUT):
    req = urllib.request.Request(url)
    if token:
        req.add_header("x-9r-cli-token", token)
    with closing(urllib.request.urlopen(req, timeout=timeout)) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


@lru_cache(maxsize=1)
def _local_version() -> str:
    """`updater.current_version()` -> `engine.install_dir()` -> `npm root -g` (~0.4s a spawn).

    lru_cache never stores exceptions, so a failed probe retries on the next page load
    instead of pinning "unknown" for the life of the process.
    """
    return updater.current_version()


def _forget_versions() -> None:
    _local_version.cache_clear()


def probe_versions() -> tuple[str, str]:
    out = []
    # latest_version stays uncached on purpose: it is one registry GET on updater's own
    # timeout, and caching it would hide a freshly published version until restart.
    for fn in (_local_version, lambda: updater.latest_version()):
        try:
            out.append(fn())
        except Exception:
            out.append("unknown")
    return out[0], out[1]


def _router_token() -> str | None:
    """CLI token 9router itself derives: sha256(machine-id + "9r-cli-auth" + cli-secret)[:16],
    sent as `x-9r-cli-token`. Same derivation as src/cli/api/client.js getCliToken()."""
    try:
        base = Path(os.environ.get("APPDATA", "")) / "9router"
        raw = (base / "machine-id").read_text(encoding="utf-8").strip()
        secret = (base / "auth" / "cli-secret").read_text(encoding="utf-8").strip()
        if not raw or not secret:
            return None
        return hashlib.sha256((raw + "9r-cli-auth" + secret).encode()).hexdigest()[:16]
    except OSError:
        return None


def probe_router() -> dict:
    try:
        with closing(socket.create_connection((HOST, ROUTER_PORT), timeout=PROBE_TIMEOUT)):
            up = True
    except Exception:
        return {"up": False, "hung": "unknown"}
    token = _router_token()
    if token is None:                      # auth token unavailable -> unknown, not a wrong 0
        return {"up": up, "hung": "unknown"}
    try:
        return {"up": up, "hung": len(_get_json(ROUTER_STATS, token).get("activeRequests", []))}
    except Exception:
        return {"up": up, "hung": "unknown"}


def _is_headroom_installed() -> bool:
    """True nếu updater có sẵn và máy có cài headroom."""
    try:
        return bool(updater and hasattr(updater, "headroom_status")
                    and updater.headroom_status().get("installed"))
    except Exception:
        return False


def probe_headroom() -> dict:
    """Trạng thái headroom: `installed=False` khi máy chưa cài (module tuỳ chọn).

    Phân biệt "chưa cài" với "cài rồi nhưng DOWN" — UI phải nói rõ cái nào, nếu
    không máy không dùng headroom sẽ thấy thẻ đỏ DOWN vô cớ."""
    installed = _is_headroom_installed()
    try:
        d = _get_json(HEADROOM_READYZ)
        # readyz trả lời nghĩa là headroom ĐANG CHẠY -> chắc chắn đã cài,
        # dù probe pythonw có hụt (frozen exe không thấy sibling pythonw).
        return {"up": True, "installed": True,
                "detail": d.get("status", "ok") if isinstance(d, dict) else "ok"}
    except Exception:
        return {"up": False, "installed": installed,
                "detail": "down" if installed else "chưa cài đặt"}


# ---------------------------------------------------------------- snapshot (GET / LCP)

# GET / used to pay, on every load: `npm root -g` spawn + engine.scan + registry GET +
# loopback probes — TTFB 1.5–2s measured (Lighthouse LCP 4.36s; seconds more on slow DNS),
# and with all CSS/JS inline LCP == TTFB. Pages now render from SNAP: the same data,
# computed off the request path. A daemon refresher (lifespan startup only — TestClient
# without a `with` never runs it, keeping the test suite hermetic and synchronous) keeps
# sections warm while a client is actually viewing; every mutation refreshes what it
# changed synchronously so a redirect target never shows stale badges/buttons.
SNAP: dict = {}
SNAP_LOCK = threading.Lock()
SCAN_LOCK = threading.Lock()
LAST_SNAP_CLIENT = 0.0                  # wall clock of the last page view
SNAP_WORKER_EVERY = 3.0                 # giây — tick nền; router+headroom probe mỗi tick
SCAN_TTL = 30.0                         # giây — ai sửa build ngoài tool cũng thấy trong ≤30s
VERSION_TTL = 60.0                      # giây — latest_version là 1 GET registry ngoài mạng
CLIENT_IDLE_AFTER = 120.0               # không ai xem trang -> worker ngủ, đỡ quét nền
PROBE_SYNC_MAX_AGE = 10.0               # GET / chỉ refresh đồng bộ khi mục quá cũ (idle return)
SCAN_SYNC_MAX_AGE = 120.0


def _snap_scan() -> dict:
    t0 = time.perf_counter()
    build_path, states, error = "", [], ""
    try:
        build = engine.build_dir()
        build_path = str(build)
        states = engine.scan(build, engine.load_patches())
    except Exception as e:              # no npm / no build: dashboard still renders
        error = str(e)
    return {"ok": not error, "error": error, "states": states, "build_path": build_path,
            "scan_seconds": round(time.perf_counter() - t0, 2), "at": time.time()}


def _snap_probes() -> dict:
    return {"ok": True, "router": probe_router(), "headroom": probe_headroom(),
            "at": time.time()}


def _snap_versions() -> dict:
    local, latest = probe_versions()
    return {"ok": "unknown" not in (local, latest), "local": local, "latest": latest,
            "at": time.time()}


def _snap_refresh(scan: bool = False, probes: bool = False, versions: bool = False) -> None:
    """Publish the scan before waiting for unrelated probes or registry I/O."""
    global SNAP
    fresh: dict = {}
    if scan:
        dashboard_scan(force=True)
    if probes:
        fresh["probes"] = _snap_probes()
    if versions:
        fresh["versions"] = _snap_versions()
    if not fresh:
        return
    with SNAP_LOCK:
        SNAP = {**SNAP, **fresh}


def _snap_put_probes(router: dict, headroom: dict) -> None:
    """Feed live probe results back: /action/status probes every 1.5s during actions and
    refreshCards() swaps statgrid from server-rendered HTML — it must never swap stale."""
    global SNAP
    with SNAP_LOCK:
        SNAP = {**SNAP, "probes": {"ok": True, "router": router, "headroom": headroom,
                                   "at": time.time()}}


def _stale(section: dict | None, max_age: float) -> bool:
    return section is None or not section["ok"] or time.time() - section["at"] > max_age


def dashboard_scan(max_age: float = SCAN_SYNC_MAX_AGE, *, force: bool = False) -> dict:
    """Share startup work between console, worker and first page. Writes always rescan."""
    global SNAP
    scan = SNAP.get("scan")
    if not force and not _stale(scan, max_age):
        return scan
    with SCAN_LOCK:
        scan = SNAP.get("scan") or boot_doctor.CLEAN_SCAN
        if force or _stale(scan, max_age):
            scan = _snap_scan()
        with SNAP_LOCK:
            SNAP = {**SNAP, "scan": scan}
        return scan


def _render_snap(*, force: bool = False) -> dict:
    dashboard_scan(force=force)
    if force or _stale(SNAP.get("probes"), PROBE_SYNC_MAX_AGE):
        _snap_refresh(probes=True)
    local, latest = _fresh_versions()
    return {**SNAP, "versions": {"local": local, "latest": latest}}


def _fresh_versions() -> tuple[str, str]:
    """Registry lookups belong to the worker. Retry only a missing local version here."""
    try:
        local = _local_version()
    except Exception:
        local = "unknown"
    return local, SNAP.get("versions", {}).get("latest", "unknown")


def _touch_client() -> None:
    global LAST_SNAP_CLIENT
    LAST_SNAP_CLIENT = time.time()


def _snap_worker() -> None:
    """Warm SNAP in the background while someone is actually viewing the pages; fills once
    at boot so the very first page load is fast too. The loop never dies."""
    try:
        dashboard_scan(SCAN_TTL)
        _snap_refresh(probes=True)
        _snap_refresh(versions=True)
    except Exception:
        pass
    while True:
        time.sleep(SNAP_WORKER_EVERY)
        try:
            if time.time() - LAST_SNAP_CLIENT > CLIENT_IDLE_AFTER:
                continue                # không ai xem — đỡ quét build + GET registry nền
            dashboard_scan(SCAN_TTL)
            probes, versions = SNAP.get("probes"), SNAP.get("versions")
            now = time.time()
            if probes is None or now - probes["at"] > SNAP_WORKER_EVERY:
                _snap_refresh(probes=True)
            if versions is None or now - versions["at"] > VERSION_TTL:
                _snap_refresh(versions=True)
        except Exception:
            pass                        # tick sau thử lại


# ---------------------------------------------------------------- CSRF

def check_host(request: Request) -> None:
    """Every request must be addressed to this server's fixed address, not whatever
    Host the client chose — DNS-rebinding is exactly an attacker-controlled Host."""
    if (request.headers.get("host") or "").lower() not in OWN_HOSTS:
        raise HTTPException(status_code=403, detail="unknown host")


def same_origin(request: Request) -> None:
    """403 any POST whose Origin/Referer is not this same server (browser-only guard)."""
    sent = request.headers.get("origin") or request.headers.get("referer")
    if not sent:
        raise HTTPException(status_code=403, detail="cross-site POST rejected")
    sent = urlsplit(sent)
    if f"{sent.scheme}://{sent.netloc.lower()}" not in OWN_ORIGINS:
        raise HTTPException(status_code=403, detail="cross-site POST rejected")


CSRF = [Depends(same_origin)]

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Uvicorn runtime only: TestClient without a `with` block never runs this, so the
    refresher thread (real npm/network I/O) never exists inside the test suite."""
    threading.Thread(target=_snap_worker, name="snap-refresh", daemon=True).start()
    self_update.cleanup_old_files()
    threading.Thread(target=self_update.run_worker, args=(_UPDATE_STOP,),
                     name="auto-update-worker", daemon=True).start()
    # số phiên bản UA: chỉ đi mạng dưới lifespan, như worker update
    threading.Thread(target=ua_versions.run_worker, args=(_UPDATE_STOP,),
                     name="ua-versions-worker", daemon=True).start()
    threading.Thread(target=fingerprint_bank.run_worker, args=(_UPDATE_STOP,),
                     name="fingerprint-bank", daemon=True).start()
    try:
        yield
    finally:
        _UPDATE_STOP.set()


# No /docs, /redoc, /openapi.json: this app mutates node_modules and runs `npm i -g`;
# a machine-readable catalogue of those endpoints is pure liability for a local tool.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=_lifespan, dependencies=[Depends(check_host)])
templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.globals["app_version"] = version.APP_VERSION
templates.env.globals["patcher_instance"] = PATCHER_INSTANCE

_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 44 46" fill="#ff5924">'
    '<path fill-rule="evenodd" d="M4 19C4 8.5 12 1 23 1s18 7.3 18 17.4c0 5-2.5 9.9-6.3 14.2'
    'L23 45H8.5l12-12.6C10 32 4 26.7 4 19Zm11-.9c0 4 3 6.9 7.5 6.9s7.6-3.1 7.6-7.2'
    'c0-3.9-3-7-7.4-7.4-4.5 0-7.7 3.2-7.7 7.3Z"/><path d="M1 35h12L1 45z"/></svg>'
)
_ASSET_CACHE = {"Cache-Control": "public, max-age=31536000, immutable"}
_UI_ASSETS = HERE / "templates" / "assets"


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(_FAVICON_SVG, media_type="image/svg+xml",
                    headers={"Cache-Control": "max-age=86400"})


@app.get("/font.css", include_in_schema=False)
def font_css():
    """Be Vietnam Pro, with Latin and Vietnamese subsets embedded in the CSS."""
    return Response((HERE / "templates" / "_fonts.html").read_bytes(),
                    media_type="text/css", headers=_ASSET_CACHE)


@app.get("/ui/device.js", include_in_schema=False)
def device_script():
    return Response((_UI_ASSETS / "device.js").read_bytes(),
                    media_type="text/javascript", headers=_ASSET_CACHE)


@app.get("/ui/device.png", include_in_schema=False)
def device_image():
    return Response((_UI_ASSETS / "device.png").read_bytes(),
                    media_type="image/png", headers=_ASSET_CACHE)


@app.get("/ui/device-case.png", include_in_schema=False)
def device_case_image():
    return Response((_UI_ASSETS / "device-case.png").read_bytes(),
                    media_type="image/png", headers=_ASSET_CACHE)


@app.get("/ui/device-board.png", include_in_schema=False)
def device_board_image():
    return Response((_UI_ASSETS / "device-board.png").read_bytes(),
                    media_type="image/png", headers=_ASSET_CACHE)


def _error(request: Request, msg: str):
    """Patch refused: render the shell with a banner instead of a 500 traceback."""
    return templates.TemplateResponse(request, "base.html",
                                      {"banner": msg}, status_code=409)


@app.get("/logs", include_in_schema=False)
def logs_page(request: Request):
    ctx = _gather_logs()
    ctx["log_line_kind"] = log_line_kind
    ctx["headroom_installed"] = _is_headroom_installed()
    return templates.TemplateResponse(request, "logs.html", ctx)


@app.get("/api/logs", include_in_schema=False)
def logs_api():
    return JSONResponse(_gather_logs())


@lru_cache(maxsize=1)
def _traffic_provider_names(token: str, _window: int) -> dict[str, str]:
    # ponytail: short cache of local names only. Add invalidation if edits need instant updates.
    data = _get_json(f"http://{HOST}:{ROUTER_PORT}/api/provider-nodes", token)
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        return {}
    return {
        row["id"].lower(): row["name"]
        for row in data["nodes"] if isinstance(row, dict)
        and isinstance(row.get("id"), str) and isinstance(row.get("name"), str)
    }


@app.get("/api/traffic", include_in_schema=False)
def traffic():
    def label(value: str, fallback: str) -> str:
        value = value.strip()
        if (not re.fullmatch(r"[\w .+()/:-]{1,96}", value) or "://" in value
                or sanitize_log_line(value) != value):
            return fallback
        return value

    def provider_name(key: str) -> str:
        configured = label(names.get(key, ""), "")
        if configured:
            return configured
        if key.startswith("openai-compatible-"):
            return "Provider OpenAI tương thích"
        if key.startswith("anthropic-compatible-"):
            return "Provider Anthropic tương thích"
        return label(key, "Provider chưa rõ")

    result = {"available": False, "active": [], "error": None}
    token = _router_token()
    if token:
        try:
            data = _get_json(ROUTER_STATS, token, timeout=2.0)
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and isinstance(data.get("activeRequests"), list):
            names = {}
            counts: dict[tuple[str, str, str | None], int] = {}
            for row in data["activeRequests"]:
                if not isinstance(row, dict):
                    continue
                provider, model, count = row.get("provider"), row.get("model"), row.get("count")
                if not isinstance(provider, str) or not isinstance(model, str) or type(count) is not int or count < 1:
                    continue
                clients = row.get("clientCounts")
                known = {name: n for name, n in clients.items()
                         if name in ("Codex", "Claude Code", "ChatGPT", "ZCode")
                         and type(n) is int and n > 0} if isinstance(clients, dict) else {}
                # A missing or inconsistent breakdown must never inflate the router's total.
                if sum(known.values()) > count:
                    known.clear()
                remaining = count - sum(known.values())
                if remaining:
                    known[None] = remaining
                route = (provider.lower(), label(model, "Model chưa rõ"))
                for client, n in known.items():
                    key = (*route, client)
                    counts[key] = counts.get(key, 0) + n
            error = data.get("errorProvider")
            error = error.lower() if isinstance(error, str) and error else None
            if counts or error:
                try:
                    names = _traffic_provider_names(token, int(time.monotonic() // 30))
                except (OSError, ValueError):
                    pass
            result = {
                "available": True,
                "active": [
                    {"provider": provider_name(provider), "model": model, "client": client, "count": count}
                    for (provider, model, client), count in sorted(counts.items(), key=lambda item: (-item[1], item[0][:2]))
                ],
                "error": provider_name(error) if error else None,
            }
    # TCP peers can outlive requests. Keep them separate from the provider rows.
    result["connectedApps"] = connected_apps(ROUTER_PORT) if updater and result["available"] else []
    # Sampling progress is local. It cannot identify a request in the router's aggregate stats.
    job = fingerprint.JOBS.current()
    if job and job.state == "sampling" and not job.cancel.event.is_set():
        for ri, round_ in enumerate(job.rounds, 1):
            samples = round_["samples"]
            for si, sample in enumerate(samples, 1):
                if sample.state == "sending":
                    result["fingerprint"] = {"round": ri, "sample": si, "samples": len(samples)}
                    break
            if "fingerprint" in result:
                break
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- log cleanup

LOG_SCOPES = ("all", "doctor", "update", "app", "router", "headroom")


def _log_clear_targets(scope: str) -> list[Path]:
    """Files belonging to one log scope. router-stack.json is state, never returned:
    it is not *.log and not the history file."""
    d = app_paths.get_log_dir()
    if scope == "doctor":
        return [d / "boot.log"]
    if scope == "update":
        return [HISTORY_FILE]
    try:
        logs = [p for p in d.glob("*.log") if p.is_file()]
    except OSError:
        return []
    if scope == "router":
        return [p for p in logs if p.name.startswith("router-")]
    if scope == "headroom":
        return [p for p in logs if p.name.startswith("headroom-")]
    if scope == "app":
        # pre-split naming (node-*.log) and the app's own logs all render in the App tab
        return [p for p in logs
                if not p.name.startswith(("router-", "headroom-", "boot."))]
    return logs + [HISTORY_FILE]                         # all


def _wipe_file(p: Path) -> tuple[bool, int]:
    """(emptied, bytes_freed). A file still held open (uvicorn's app.log, or the log of a
    running router/headroom) cannot be unlinked on Windows — Python opens it share-read/write
    but not share-delete — so fall back to truncating it in place."""
    try:
        size = p.stat().st_size
    except OSError:
        return False, 0
    try:
        p.unlink()
        return True, size
    except OSError:
        pass
    try:
        os.truncate(p, 0)
        return True, size
    except OSError:
        return False, 0


@app.post("/logs/clear", dependencies=CSRF)
def logs_clear(scope: Annotated[str, Form()] = "all"):
    """Empty the chosen log scope and free its disk. Destructive on purpose: the page this
    returns to renders empty, which is the confirmation."""
    if scope not in LOG_SCOPES:
        raise HTTPException(status_code=400, detail="unknown log scope")
    if scope in ("all", "doctor"):
        boot_doctor.clear_boot_logs()                   # RAM ring buffer, not just the file
    emptied = freed = 0
    for p in _log_clear_targets(scope):
        ok, size = _wipe_file(p)
        if ok:
            emptied += 1
            freed += size
    return RedirectResponse(f"/logs?cleared={emptied}&freed={freed}", status_code=303)


def _latest_backup() -> datetime | None:
    """Newest engine backup snapshot (names are UTC stamps); None = chưa backup lần nào."""
    try:
        stamps = []
        for d in engine.BACKUP_ROOT.iterdir():
            try:
                stamps.append(datetime.strptime(d.name, engine.BACKUP_STAMP)
                              .replace(tzinfo=timezone.utc))
            except ValueError:
                pass                       # thư mục lạ trong backups/ — bỏ qua
        return max(stamps, default=None)
    except OSError:
        return None


# ---------------------------------------------------------------- lock probe + update job

def _steps_dicts(steps) -> list[dict]:
    return [{"title": getattr(s, "title", ""), "ok": bool(getattr(s, "ok", False)),
             "log": getattr(s, "log", "")} for s in (steps or [])]


def _record_history(started_at: float, autostop: bool, steps) -> None:
    """Append one JSON line per run (trim to HISTORY_KEEP) — để xem lại/copy log các lần cũ."""
    rec = {"started_at": started_at,
           "time_str": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started_at)),
           "ok": all(bool(getattr(s, "ok", False)) for s in steps),
           "autostop": autostop, "steps": _steps_dicts(steps)}
    try:
        HISTORY_FILE.parent.mkdir(exist_ok=True)
        lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines() \
            if HISTORY_FILE.exists() else []
        lines.append(json.dumps(rec, ensure_ascii=False))
        HISTORY_FILE.write_text("\n".join(lines[-HISTORY_KEEP:]) + "\n", encoding="utf-8")
    except OSError:
        pass                                # history là tiện ích — không được phá job


def _load_history() -> list[dict]:
    try:
        lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return list(reversed(out[-HISTORY_KEEP:]))      # mới nhất trước


def _probe_locks() -> None:
    """handle64 probe (~37.6s measured on this box) — chỉ chạy khi được yêu cầu tường minh."""
    try:
        locks = updater.find_locks()
        LOCK_CACHE.update(locks=locks, error="", probed_at=time.time())
    except Exception as e:          # timeout/missing binary must NOT read as "no locks"
        LOCK_CACHE.update(locks=[], error=str(e), probed_at=time.time())


class JobState:
    """Single-slot background update job. Events are buffered (not a queue) so an SSE client
    that attaches late still receives everything, and reconnects replay from an index."""

    def __init__(self):
        self.events: list[dict] = []
        self.cond = threading.Condition()
        self.running = False
        self.done = True


JOB = JobState()


class ActionState:
    """Single-slot background stack action (Tắt/Bật 9router + headroom). The old routes ran
    stop/start synchronously, so the browser could not paint the next page (LCP element =
    status chips) until `_wait_port` finished — measured LCP 33s on Bật tất cả. Now fetch
    gets 202 immediately and polls /action/status; plain form submits keep the sync path."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.name = ""                  # router-stop / router-start / headroom-stop / headroom-start
        self.done = True
        self.ok: bool | None = None     # None = chưa xong; False = fn trả False hoặc raise
        self.lines: list[str] = []      # emit() log từ updater, capped


ACTION = ActionState()


class OpSlot:
    """Single-slot claim for whichever long-running op owns the stack right now.

    THE one check-and-set gate between the two async kinds of long-running work and the
    sync (no-JS) routes. It does not replace JOB/ACTION state — it is the mutual-exclusion
    primitive they share. `kind` is purely for /update's lock probe to know whether a job
    or a toggle is occupying the slot.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.kind = None

    def acquire(self, kind: str) -> bool:
        with self.lock:
            if self.kind is not None:
                return False
            self.kind = kind
            return True

    def release(self) -> None:
        with self.lock:
            self.kind = None


OP_SLOT = OpSlot()
_UPDATE_STOP = threading.Event()        # dừng auto-update worker lúc shutdown


# ---------------------------------------------------------------- pages

@app.get("/")
def index(request: Request):
    _touch_client()
    known = request.headers.get("x-dashboard-panels")
    snap = _render_snap(force=known is not None and request.headers.get("x-dashboard-refresh") == "manual")
    scan, probes, versions = snap["scan"], snap["probes"], snap["versions"]
    states: list[engine.PatchState] = scan["states"]
    error, build_path = scan["error"], scan["build_path"]
    grouped: dict[str, list[engine.PatchState]] = {}
    for s in states:
        grouped.setdefault(s.patch.group, []).append(s)
    groups = [{
        "name": g,
        "members": ms,
        # group action is atomic, so the group carries one state, not four
        "state": ("dead-anchor" if any(x.state == "dead-anchor" for x in ms) else
                  "applied" if all(x.state == "applied" for x in ms) else
                  "clean" if all(x.state == "clean" for x in ms) else "partial"),
        "files": sorted({f for x in ms for f in x.applied_files}),
    } for g, ms in grouped.items()]
    counts = {k: sum(1 for s in states if s.state == k)
              for k in ("applied", "clean", "partial", "dead-anchor")}
    # The filter chips select whole groups, so they must count groups — not patches.
    # A group is "partial" when its members disagree, which no per-patch tally can see.
    group_counts = {k: sum(1 for g in groups if g["state"] == k)
                    for k in ("applied", "clean", "partial", "dead-anchor")}
    backup = _latest_backup()
    compat = {"compatible": True, "relation": "match", "local": versions["local"],
              "target": getattr(engine, "target_version", lambda: "0.5.81")()}
    try:
        compat_fn = getattr(updater, "check_router_compatibility", None)
        if callable(compat_fn):
            compat = compat_fn(versions["local"])
    except Exception:
        pass
    ctx = {
        "groups": groups,
        "patch_count": len(states),
        "counts": counts,
        "group_counts": group_counts,
        "dead": [s.patch.id for s in states if s.state == "dead-anchor"],
        "error": error,
        "router": probes["router"],
        "headroom": probes["headroom"],
        "local_version": versions["local"],
        "latest_version": versions["latest"],
        "compat": compat,
        "build_path": build_path,
        "scan_seconds": scan["scan_seconds"],
        "now_epoch": scan["at"],           # thời điểm quét thật — "vừa xong" tính từ đó
        "backup_epoch": backup.timestamp() if backup else None,
        "bg_refresh_enabled": not _bg_refresh_flag().is_file(),
        "bg_refresh_applied": _bg_refresh_flag_applied(states),
        "model_guard": _model_guard_config(),
        "ua_versions": ua_versions.status(),
        "fingerprint": _fingerprint_ctx(),
    }
    # Compare only display data. A new scan timestamp alone must not rebuild the patch list.
    patches = [(s.patch.id, s.patch.group, s.patch.summary, s.state) for s in states]
    panels = {
        "patches": (patches, bool(error), compat),
        "home": (patches, bool(error), compat, versions["local"], probes["router"], probes["headroom"],
                 ctx["backup_epoch"], ctx["bg_refresh_enabled"], ctx["bg_refresh_applied"]),
        "guard": ctx["model_guard"],
        "fingerprint": ctx["fingerprint"],
        "settings": ctx["ua_versions"],
    }
    ctx["rev"] = {name: hashlib.sha256(repr((name, data)).encode()).hexdigest()[:24]
                  for name, data in panels.items()}
    ctx["known"] = set(known.split(",")) if known is not None else None
    template = "panels/dashboard.html" if known is not None else "index.html"
    return templates.TemplateResponse(request, template, ctx, headers={
        "Cache-Control": "no-store", "Vary": "X-Dashboard-Panels",
    })


@app.get("/update")
def update_page(request: Request, probe: str = ""):
    _touch_client()
    if probe == "1" and updater is not None:
        _probe_locks()                  # no-JS path: slow render on purpose (user asked)
    local, latest = _fresh_versions()
    ctx = {
        "local_version": local, "latest_version": latest,
        "target_version": engine.target_version(),
        "locks": LOCK_CACHE["locks"],
        "steps": LAST_UPDATE_STEPS,
        "history": _load_history(),
        "probed_at": LOCK_CACHE["probed_at"] or None,
        "self_update": self_update.state(),
        "auto_update_enabled": self_update.is_enabled(),
        "auto_start_enabled": autostart.is_enabled(),
        "auto_start_supported": autostart.is_supported(),
    }
    if LOCK_CACHE["error"] is not None:
        ctx["lock_error"] = LOCK_CACHE["error"]
    return templates.TemplateResponse(request, "update.html", ctx)


@app.get("/update/locks")
def update_locks():
    """JSON lock probe for the page's background refresh — same ~37.6s cost, off the render path."""
    _probe_locks()
    # Chỉ trả pid và process name cho client; filesystem path của lock là nội bộ máy
    locks = [{"pid": l.pid, "name": l.name} for l in LOCK_CACHE["locks"]]
    return JSONResponse({"locks": locks, "error": LOCK_CACHE["error"],
                         "probed_at": LOCK_CACHE["probed_at"],
                         "job_running": JOB.running})


@app.post("/settings/auto-update", dependencies=CSRF)
def set_auto_update(request: Request, enabled: Annotated[str, Form()] = "1"):
    """Bật/tắt tự động cập nhật exe nền. Lưu vào settings.json ngay, không cần reload."""
    on = enabled in ("1", "true", "True")
    self_update.set_enabled(on)
    return JSONResponse({"ok": True, "auto_update": on})


@app.post("/settings/auto-start", dependencies=CSRF)
def set_auto_start(request: Request, enabled: Annotated[str, Form()] = "1"):
    """Bật/tắt khởi động cùng Windows (chạy ẩn vào tray)."""
    on = enabled in ("1", "true", "True")
    ok, err = autostart.set_enabled(on)
    return JSONResponse({
        "ok": ok,
        "auto_start": on if ok else autostart.is_enabled(),
        "supported": autostart.is_supported(),
        "error": err,
    })


_BG_REFRESH_FLAG_NAME = "disable-bg-refresh.flag"


def _bg_refresh_flag() -> Path:
    return app_paths.get_app_data_dir() / _BG_REFRESH_FLAG_NAME


@app.get("/api/bg-refresh")
def bg_refresh_status():
    return JSONResponse({
        "enabled": not _bg_refresh_flag().is_file(),
        "applied": _bg_refresh_flag_applied(),
    })


@app.post("/settings/bg-refresh", dependencies=CSRF)
def set_bg_refresh(request: Request, enabled: Annotated[str, Form()] = "1"):
    """Tắt/bật background token refresh của 9router (patch P55 đọc flag file)."""
    on = enabled in ("1", "true", "True")
    flag = _bg_refresh_flag()
    try:
        if on:
            flag.unlink(missing_ok=True)
        else:
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text("disabled", encoding="utf-8")
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return JSONResponse({
        "ok": True,
        "enabled": on,
        "applied": _bg_refresh_flag_applied(),
    })


def _bg_refresh_flag_applied(states: list | None = None) -> bool:
    """True khi flag đã nằm trong bản vá router (tick kế sẽ no-op)."""
    if states is None:
        # Lấy từ SNAP (đã warm nền, TTL 30s) thay vì engine.scan() đồng bộ ~1.5s mỗi
        # request API/toggle. _render_snap chỉ quét lại khi SNAP quá cũ (120s).
        try:
            states = _render_snap()["scan"]["states"]
        except Exception:
            return False
    return any(s.patch.id == "bg-token-refresh-flag-guard"
               and s.state == "applied" for s in states)


_MODEL_GUARD_MODES = ("off", "monitor", "balanced", "strict")
_MODEL_GUARD_NORM = ("date", "free", "prefix")
# models: mẫu của ID model ĐÃ GỌI mà guard soi; rỗng = mọi model. Model ngoài danh sách guard bỏ qua.
_MODEL_GUARD_DEFAULT = {
    "mode": "off", "retry": True, "blocked": [], "aliases": [], "models": [], "rules": {},
    "normalize": {"date": True, "free": True, "prefix": True},
}
# The router reads model-guard.json on every request and two dashboard tabs may save at once:
# one writer at a time, each through its own temp file, published by an atomic replace.
_MODEL_GUARD_LOCK = threading.RLock()


def _model_guard_path() -> Path:
    return app_paths.get_app_data_dir() / "model-guard.json"


def _model_guard_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str):
            s = item.strip()[:200]
            if s and s not in out:
                out.append(s)
    return out[:200]


def _model_guard_rule(value) -> dict:
    if not isinstance(value, dict):
        return {}
    rule = {}
    if value.get("mode") in _MODEL_GUARD_MODES:
        rule["mode"] = value["mode"]
    for key in ("blocked", "aliases"):
        items = _model_guard_list(value.get(key))
        if items:
            rule[key] = items
    note = value.get("note")
    if isinstance(note, str) and note.strip():
        rule["note"] = note.strip()[:200]      # router bỏ qua; fingerprint dùng để đánh dấu rule nó ghi
    previous = value.get("fingerprint_previous")
    if isinstance(previous, dict):
        rule["fingerprint_previous"] = _model_guard_rule(
            {key: previous[key] for key in ("blocked", "note") if key in previous})
    return rule


def _model_guard_norm(value) -> dict:
    """date / free / prefix compare on unless switched off; `false` switches all three off."""
    if value is False:
        return dict.fromkeys(_MODEL_GUARD_NORM, False)
    value = value if isinstance(value, dict) else {}
    return {key: value.get(key) is not False for key in _MODEL_GUARD_NORM}


def _model_guard_clean(data) -> dict:
    if not isinstance(data, dict):
        data = {}
    rules = {}
    if isinstance(data.get("rules"), dict):
        for key, value in data["rules"].items():
            if isinstance(key, str) and key.strip():
                rule = _model_guard_rule(value)
                if rule:
                    rules[key.strip()[:321]] = rule
    return {
        "mode": data.get("mode") if data.get("mode") in _MODEL_GUARD_MODES else "off",
        "retry": data.get("retry") is not False,
        "blocked": _model_guard_list(data.get("blocked")),
        "aliases": _model_guard_list(data.get("aliases")),
        "models": _model_guard_list(data.get("models")),
        "rules": rules,
        "normalize": _model_guard_norm(data.get("normalize")),
    }


def _model_guard_config() -> dict:
    try:
        return _model_guard_clean(json.loads(_model_guard_path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return _model_guard_clean(_MODEL_GUARD_DEFAULT)


@app.get("/api/model-guard")
def model_guard_status():
    return JSONResponse({"ok": True, "config": _model_guard_config()})


def _model_guard_write(cfg: dict) -> tuple[bool, str]:
    """Ghi model-guard.json nguyên bộ: file tạm riêng rồi thay atomically — router đọc mỗi request
    nên không bao giờ được thấy file dở. Trả về (ok, lỗi)."""
    path = _model_guard_path()
    payload = json.dumps(cfg, ensure_ascii=False, indent=2)
    with _MODEL_GUARD_LOCK:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            for attempt in range(4):          # Windows: the replace needs the destination briefly unopened
                try:
                    tmp.replace(path)         # atomic: a reader sees the old file or the new one, never a half
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.05)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            return False, str(e)
    return True, ""


@app.post("/settings/model-guard", dependencies=CSRF)
def set_model_guard(
    mode: Annotated[str, Form()] = "off",
    retry: Annotated[str, Form()] = "1",
    blocked: Annotated[str, Form()] = "",
    aliases: Annotated[str, Form()] = "",
    models: Annotated[str, Form()] = "",
    rules: Annotated[str, Form()] = "",
    norm_date: Annotated[str, Form()] = "1",
    norm_free: Annotated[str, Form()] = "1",
    norm_prefix: Annotated[str, Form()] = "1",
):
    """Ghi model-guard.json — file mà patch model-guard đọc trong router."""
    try:
        parsed_rules = json.loads(rules) if rules.strip() else {}
    except ValueError as e:
        return JSONResponse({"ok": False, "error": f"rules JSON không hợp lệ: {e}"}, status_code=400)
    if not isinstance(parsed_rules, dict):
        return JSONResponse({"ok": False, "error": "rules phải là object JSON"}, status_code=400)
    cfg = _model_guard_clean({
        "mode": mode,
        "retry": retry in ("1", "true", "True"),
        "blocked": blocked.splitlines(),
        "aliases": aliases.splitlines(),
        "models": models.splitlines(),
        "rules": parsed_rules,
        "normalize": {"date": norm_date in ("1", "true", "True"),
                      "free": norm_free in ("1", "true", "True"),
                      "prefix": norm_prefix in ("1", "true", "True")},
    })
    ok, err = _model_guard_write(cfg)
    if not ok:
        return JSONResponse({"ok": False, "error": err}, status_code=500)
    return JSONResponse({"ok": True, "config": cfg, "blocked": _fingerprint_blocked(cfg)})


# ---------------------------------------------------------------- số phiên bản trong User-Agent

@app.get("/api/ua-versions")
def ua_versions_status():
    """Số trong ua-versions.json, UA router sẽ gửi và trạng thái lần hỏi registry gần nhất."""
    return JSONResponse({"ok": True, **ua_versions.status()})


@app.post("/api/ua-versions/refresh", dependencies=CSRF)
def ua_versions_refresh():
    """Nút "Kiểm tra ngay": hỏi registry không chờ hết hạn. Router nhận số mới không cần khởi động lại."""
    return JSONResponse({"ok": True, **ua_versions.refresh(force=True)})


@app.post("/api/ua-versions/auto", dependencies=CSRF)
def ua_versions_set_auto(auto: Annotated[str, Form()] = "1"):
    """Công tắc: tắt thì dashboard không hỏi registry nữa và router dùng literal dự phòng."""
    return JSONResponse(ua_versions.set_auto(auto in ("1", "true", "True")))


# ---------------------------------------------------------------- fingerprint (Dubias / lm.ikale.io)

# Rule Model Guard do fingerprint ghi: blocked ["*"] + note bắt đầu bằng dấu này để gỡ đúng rule.
_FP_NOTE = "fingerprint"


def _fp_text(value: str, limit: int = 200) -> str:
    """Chuỗi an toàn để đặt vào model/provider: không khoảng trắng, không ký tự điều khiển."""
    value = str(value).strip()
    if not value or len(value) > limit or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return ""
    return value


def _fingerprint_blocked(cfg: dict | None = None) -> list[dict]:
    out = []
    cfg = _model_guard_config() if cfg is None else cfg
    for key, rule in cfg["rules"].items():
        if rule.get("blocked") == ["*"] and str(rule.get("note", "")).startswith(_FP_NOTE):
            provider, _, model = key.partition("/")
            out.append({"key": key, "provider": provider, "model": model,
                        "note": rule["note"][len(_FP_NOTE):].strip(": "),
                        "mode": "off" if cfg["mode"] == "off" else rule.get(
                            "mode", "monitor" if model.strip().lower().removeprefix("models/") == "auto" else cfg["mode"])})
    return out


def _fingerprint_ctx() -> dict:
    return {"enabled": True, "settings": fingerprint.settings(),
            "package": fingerprint.package_info(),
            "bank": fingerprint_bank.status(),
            "blocked": _fingerprint_blocked()}


@app.get("/api/fingerprint")
def fingerprint_status():
    return JSONResponse({"ok": True, **_fingerprint_ctx()})


@app.post("/api/fingerprint/bank", dependencies=CSRF)
def fingerprint_bank_update(action: Annotated[str, Form()] = "check"):
    if action not in ("check", "rollback"):
        return JSONResponse({"ok": False, "error": "Thao tác không hợp lệ."}, status_code=400)
    bank = fingerprint_bank.refresh(force=action == "check", rollback=action == "rollback")
    return JSONResponse({"ok": not bank.get("error"), "bank": bank})


@app.get("/api/fingerprint/models")
def fingerprint_models():
    """Model router đang bán (management API), kèm node và đường gọi mặc định."""
    try:
        models = fingerprint.router_models(f"http://{HOST}:{ROUTER_PORT}", _router_token())
    except Exception as e:  # noqa: BLE001  router tắt / không có token: báo lỗi, dashboard không sập
        return JSONResponse({"ok": False, "error": f"không đọc được danh sách model của router: {fingerprint.clean(e)}"},
                            status_code=502)
    return JSONResponse({"ok": True, "models": models})


@app.post("/api/fingerprint/custom/models", dependencies=CSRF)
def fingerprint_custom_models(
    base_url: Annotated[str, Form()] = "",
    endpoint: Annotated[str, Form()] = "",
    api_key: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = "auto",
):
    try:
        models = fingerprint.custom_models(base_url, endpoint, api_key, kind)
    except fingerprint.FingerprintError as exc:
        return JSONResponse({"ok": False, "error": fingerprint.clean(exc, api_key)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": fingerprint.clean(exc, api_key)}, status_code=502)
    return JSONResponse({"ok": True, "models": models}, headers={"Cache-Control": "no-store"})


@app.post("/api/fingerprint/run", dependencies=CSRF)
def fingerprint_run(
    mode: Annotated[str, Form()] = "router",
    model: Annotated[str, Form()] = "",
    upstream: Annotated[str, Form()] = "",
    provider: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = "auto",
    rounds: Annotated[str, Form()] = "1",
    threshold: Annotated[str, Form()] = "",
    base_url: Annotated[str, Form()] = "",
    endpoint: Annotated[str, Form()] = "",
    api_key: Annotated[str, Form()] = "",
):
    """Bắt đầu một lượt fingerprint chạy nền; tiến trình và kết quả qua GET /api/fingerprint/job."""
    model = _fp_text(model)
    if not model:
        return JSONResponse({"ok": False, "error": "Model không hợp lệ."}, status_code=400)
    if mode not in ("router", "custom") or (mode == "router" and (base_url or endpoint or api_key)):
        return JSONResponse({"ok": False, "error": "Nguồn mô hình không hợp lệ."}, status_code=400)
    cfg = fingerprint.settings()
    try:
        count = int(rounds)
        if not 1 <= count <= cfg["max_rounds"]:
            raise ValueError
    except ValueError:
        return JSONResponse({"ok": False, "error": f"Số vòng phải là số nguyên từ 1 đến {cfg['max_rounds']}."},
                            status_code=400)
    try:
        limit = float(threshold) if threshold.strip() else cfg["threshold"]
    except ValueError:
        limit = -1.0
    if not 0.5 <= limit <= 0.99:
        return JSONResponse({"ok": False, "error": "Ngưỡng phải từ 0.5 đến 0.99."}, status_code=400)
    if mode == "custom":
        try:
            destination, kind = fingerprint.custom_target(base_url, endpoint, api_key, kind)
        except fingerprint.FingerprintError as exc:
            return JSONResponse({"ok": False, "error": fingerprint.clean(exc, api_key)}, status_code=400)
        upstream, provider = model, ""
        token = None
    else:
        if kind not in (*fingerprint.KINDS, "auto"):
            return JSONResponse({"ok": False, "error": "Đường gọi không hợp lệ."}, status_code=400)
        upstream = _fp_text(upstream) or model.rsplit("/", 1)[-1]
        provider = _fp_text(provider, 120)
        token = _router_token()
        if not token:
            return JSONResponse({"ok": False, "error": "Không đọc được token của 9router (auth/cli-secret)."},
                                status_code=409)
        destination = f"http://{HOST}:{ROUTER_PORT}"
    target = fingerprint.Target(model, upstream, provider, kind)
    try:
        job = fingerprint.JOBS.start(base=destination, token=token, rounds=count,
                                     threshold=limit, config=cfg,
                                     target=target, mode=mode, api_key=api_key, endpoint=endpoint)
    except fingerprint.FingerprintError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=409)
    return JSONResponse({"ok": True, "job": job.snapshot()})


@app.post("/api/fingerprint/retry", dependencies=CSRF)
def fingerprint_retry(
    id: Annotated[str, Form()] = "",
    round: Annotated[str, Form()] = "",
    # FastAPI treats a blank scalar as absent. Only omission may request all three samples.
    sample: Annotated[list[str] | None, Form()] = None,
    whole: Annotated[str, Form()] = "",
    language: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "router",
    base_url: Annotated[str, Form()] = "",
    endpoint: Annotated[str, Form()] = "",
    api_key: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = "auto",
):
    if not _fp_text(id) or not re.fullmatch("[0-9]", round):
        return JSONResponse({"ok": False, "error": "Lượt hoặc vòng kiểm tra không hợp lệ."}, status_code=400)
    if sample is not None:
        if whole or len(sample) != 1 or sample[0] not in ("0", "1", "2"):
            return JSONResponse({"ok": False, "error": "Mẫu kiểm tra không hợp lệ."}, status_code=400)
    elif language:
        return JSONResponse({"ok": False, "error": "Chọn một mẫu để đổi ngôn ngữ."}, status_code=400)
    elif whole != "1" and (mode == "custom" or whole):
        # Older router clients request a whole round by omitting sample.
        return JSONResponse({"ok": False, "error": "Chọn mẫu cần thử lại hoặc chạy lại cả vòng."}, status_code=400)
    custom = {}
    if mode == "custom":
        try:
            destination, kind = fingerprint.custom_target(base_url, endpoint, api_key, kind)
        except fingerprint.FingerprintError as exc:
            return JSONResponse({"ok": False, "error": fingerprint.clean(exc, api_key)}, status_code=400)
        custom = dict(api_key=api_key, destination=destination, kind=kind)
        token = None
    else:
        if mode != "router" or api_key or base_url or endpoint or kind != "auto":
            return JSONResponse({"ok": False, "error": "Nguồn mô hình không hợp lệ."}, status_code=400)
        token = _router_token()
        if not token:
            return JSONResponse({"ok": False, "error": "Không đọc được token của 9router."}, status_code=409)
    try:
        job = fingerprint.JOBS.retry(jid=id, round_index=int(round), sample_index=int(sample[0]) if sample else None,
                                     language=language, token=token, **custom)
    except fingerprint.FingerprintError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=409)
    return JSONResponse({"ok": True, "job": job.snapshot()})


@app.get("/api/fingerprint/job")
def fingerprint_job(id: str = ""):
    job = fingerprint.JOBS.get(id) if id else (fingerprint.JOBS.current() or fingerprint.JOBS.last())
    if job is None:
        return JSONResponse({"ok": False, "error": "Chưa có lượt fingerprint nào."}, status_code=404)
    return JSONResponse({"ok": True, "job": job.snapshot()})


@app.post("/api/fingerprint/stop", dependencies=CSRF)
def fingerprint_stop(id: Annotated[str, Form()] = ""):
    return JSONResponse({"ok": True, "stopped": fingerprint.JOBS.cancel(id) is not None})


@app.post("/api/fingerprint/block", dependencies=CSRF)
def fingerprint_block(
    provider: Annotated[str, Form()] = "",
    model: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
):
    """Lưu rule blocked ["*"] cho một cặp; việc chặn phụ thuộc mode Model Guard hiện có."""
    provider, model = _fp_text(provider, 120), _fp_text(model)
    if not provider or not model:
        return JSONResponse({"ok": False, "error": "Cần id provider và tên model."}, status_code=400)
    with _MODEL_GUARD_LOCK:
        cfg = _model_guard_config()
        key = f"{provider}/{model}"
        rule = cfg["rules"].setdefault(key, {})
        if "fingerprint_previous" not in rule:
            legacy = rule.get("blocked") == ["*"] and str(rule.get("note", "")).startswith(_FP_NOTE)
            rule["fingerprint_previous"] = {} if legacy else {
                field: rule[field] for field in ("blocked", "note") if field in rule}
        rule.update(blocked=["*"], note=f"{_FP_NOTE}: {note.strip()}"[:200].rstrip())
        # guard chỉ soi các model trong `models`: một rule cho model ngoài danh sách sẽ không có tác dụng
        if cfg["models"] and model not in cfg["models"]:
            cfg["models"] = _model_guard_list([*cfg["models"], model])
        ok, err = _model_guard_write(cfg)
        if not ok:
            return JSONResponse({"ok": False, "error": err}, status_code=500)
        blocked = _fingerprint_blocked(cfg)
        mode = next(item["mode"] for item in blocked if item["key"] == key)
        return JSONResponse({"ok": True, "key": key, "mode": mode, "blocked": blocked})


@app.post("/api/fingerprint/unblock", dependencies=CSRF)
def fingerprint_unblock(
    provider: Annotated[str, Form()] = "",
    model: Annotated[str, Form()] = "",
):
    """Gỡ rule fingerprint của một cặp provider/model; rule viết tay khác giữ nguyên."""
    provider, model = _fp_text(provider, 120), _fp_text(model)
    with _MODEL_GUARD_LOCK:
        cfg = _model_guard_config()
        key = f"{provider}/{model}"
        rule = cfg["rules"].get(key)
        if not rule or not str(rule.get("note", "")).startswith(_FP_NOTE):
            return JSONResponse({"ok": False, "error": "Cặp này không có rule do fingerprint ghi."}, status_code=409)
        previous = rule.pop("fingerprint_previous", {})
        rule.pop("blocked", None)
        rule.pop("note", None)
        rule.update(previous)
        if not rule:
            del cfg["rules"][key]
        ok, err = _model_guard_write(cfg)
        if not ok:
            return JSONResponse({"ok": False, "error": err}, status_code=500)
        return JSONResponse({"ok": True, "blocked": _fingerprint_blocked(cfg)})


@app.post("/update/self", dependencies=CSRF)
def trigger_self_update(request: Request):
    """Kiểm tra + tải + hoán đổi exe ngay theo yêu cầu thủ công. Chiếm OP_SLOT."""
    if not OP_SLOT.acquire("job"):
        return JSONResponse({"ok": False, "error": "update/thao tác khác đang chạy"},
                            status_code=409)
    try:
        st = self_update.state()
        if st.get("applied_version") and self_update.is_newer(st["applied_version"], version.APP_VERSION):
            return JSONResponse({"ok": True, "error": None, "state": st})
        meta = self_update.check_update()
        if not meta:
            return JSONResponse({"ok": False, "error": "Không kết nối được máy chủ cập nhật",
                                 "state": self_update.state()})
        if not meta["has_update"]:
            return JSONResponse({"ok": True, "error": None, "message": "Đã là bản mới nhất",
                                 "state": self_update.state()})
        res = self_update.download_and_swap(meta)
        return JSONResponse({"ok": res["ok"], "error": res["error"],
                             "state": self_update.state()})
    finally:
        OP_SLOT.release()


@app.get("/api/self-update/status", include_in_schema=False)
def self_update_status():
    st = self_update.state()
    return JSONResponse({"ok": True, **st, "instance": PATCHER_INSTANCE,
                         "app_version": version.APP_VERSION,
                         "restart_supported": app_paths.is_frozen(),
                         "operation": OP_SLOT.kind}, headers={"Cache-Control": "no-store"})


@app.post("/update/self/restart", dependencies=CSRF, include_in_schema=False)
def self_update_restart(background: BackgroundTasks):
    if not app_paths.is_frozen():
        return JSONResponse({"ok": False, "error": "Chạy từ source .py — chỉ bản exe hỗ trợ khởi động lại."},
                            status_code=409)
    if not OP_SLOT.acquire("restart"):
        return JSONResponse({"ok": False, "error": "thao tác khác đang chạy"}, status_code=409)
    try:
        self_update.restart_self()
    except SystemExit:
        # Spawn succeeded; flush the response before gracefully stopping the old server.
        background.add_task(os.kill, os.getpid(), signal.SIGINT)
    except Exception:
        OP_SLOT.release()
        return JSONResponse({"ok": False, "error": "Không mở được patcher. Thử lại hoặc mở exe thủ công."},
                            status_code=500)
    return JSONResponse({"ok": True, "message": "Đang khởi động lại patcher..."})


@app.post("/update", dependencies=CSRF)
def update_run(request: Request, autostop: Annotated[str, Form()] = "",
               skip_gate: Annotated[str, Form()] = ""):
    if not OP_SLOT.acquire("job"):
        return JSONResponse({"ok": False, "error": "update/thao tác khác đang chạy"},
                            status_code=409)
    t0 = time.time()
    skip = skip_gate == "1"
    pin = None if skip else engine.target_version()
    try:
        steps = updater.run_update(autostop=autostop == "1", skip_gate=skip, target_pin=pin)
    except Exception as e:
        steps = [{"title": "update failed", "ok": False, "log": str(e)}]
    finally:
        OP_SLOT.release()
    globals()["LAST_UPDATE_STEPS"] = steps
    _record_history(t0, autostop == "1", steps)
    LOCK_CACHE.update(locks=[], error=None, probed_at=0.0)   # npm vừa đụng install — dò lại
    _forget_versions()                  # npm just moved the installed version
    _snap_refresh(scan=True, versions=True)   # install vừa đổi — snapshot mới trước khi render
    with SNAP_LOCK:
        versions = SNAP["versions"]
    return templates.TemplateResponse(request, "update.html", {
        "local_version": versions["local"], "latest_version": versions["latest"],
        "target_version": engine.target_version(),
        "locks": [], "steps": steps,
    })


# ---------------------------------------------------------------- background job + SSE

@app.post("/update/start", dependencies=CSRF)
def update_start(request: Request, autostop: Annotated[str, Form()] = "",
                 skip_gate: Annotated[str, Form()] = ""):
    if updater is None:
        return JSONResponse({"ok": False, "error": "updater module missing"}, status_code=503)
    if not OP_SLOT.acquire("job"):
        return JSONResponse({"ok": False, "error": "update/thao tác khác đang chạy"}, status_code=409)
    with JOB.cond:
        JOB.events = []
        JOB.running = True
        JOB.done = False
    started_at = time.time()
    LOCK_CACHE.update(locks=[], error=None, probed_at=0.0)

    def emit(ev: dict) -> None:
        with JOB.cond:
            JOB.events.append(ev)
            JOB.cond.notify_all()

    def run() -> None:
        global LAST_UPDATE_STEPS
        skip = skip_gate == "1"
        pin = None if skip else engine.target_version()
        try:
            steps = updater.run_update(emit=emit, autostop=autostop == "1",
                                       skip_gate=skip, target_pin=pin)
            LAST_UPDATE_STEPS = steps
            _record_history(started_at, autostop == "1", steps)
            _forget_versions()          # npm vừa đổi version — dashboard không được hiện bản cũ
            _snap_refresh(scan=True, versions=True)   # snapshot mới TRƯỚC khi báo done
            emit({"type": "done", "ok": all(s.ok for s in steps)})
        except Exception as e:          # noqa: BLE001 - job không được chết im lặng
            _forget_versions()
            _snap_refresh(scan=True, versions=True)
            emit({"type": "done", "ok": False, "error": str(e)})
        finally:
            with JOB.cond:
                JOB.done = True
                JOB.running = False
                JOB.cond.notify_all()
            OP_SLOT.release()

    threading.Thread(target=run, name="update-job", daemon=True).start()
    return JSONResponse({"ok": True}, status_code=202)


@app.get("/update/stream")
def update_stream():
    """SSE feed of the running job. Heartbeats keep proxies from closing an idle stream."""
    def gen():
        idx = 0
        while True:
            with JOB.cond:
                if idx >= len(JOB.events) and not JOB.done:
                    JOB.cond.wait(10)
                evs = JOB.events[idx:]
                idx = len(JOB.events)
                done = JOB.done
            for ev in evs:
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            if done:
                if not evs:
                    yield 'data: {"type": "done"}\n\n'
                return
            if not evs:
                yield ": ping\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- actions

def _guard_updater(request: Request):
    if updater is None:
        return _error(request, "updater module missing")
    return None


def _wants_json(request: Request) -> bool:
    """fetch() gửi Accept: application/json; form submit thường (no-JS fallback) thì không."""
    return "application/json" in (request.headers.get("accept") or "")


def _start_action(request: Request, name: str, fn) -> Response:
    """202 + chạy fn(emit) trong thread nền; tiến độ + kết quả xem qua GET /action/status."""
    if updater is None:
        return JSONResponse({"ok": False, "error": "updater module missing"}, status_code=503)
    if not OP_SLOT.acquire("action"):
        return JSONResponse({"ok": False, "error": "update/thao tác khác đang chạy"}, status_code=409)
    with ACTION.lock:
        ACTION.running, ACTION.name, ACTION.done, ACTION.ok = True, name, False, None
        ACTION.lines = []

    def emit(ev: dict) -> None:
        if ev.get("type") != "line":
            return
        with ACTION.lock:
            ACTION.lines.append(str(ev.get("text", "")))
            del ACTION.lines[:-40]

    def run():
        try:
            r = fn(emit)
            with ACTION.lock:
                ACTION.ok = r is not False
        except Exception as e:      # noqa: BLE001 - lỗi phải thấy được qua /action/status
            with ACTION.lock:
                ACTION.ok = False
                ACTION.lines.append(f"{type(e).__name__}: {e}")
        finally:
            with ACTION.lock:
                ACTION.done = True
                ACTION.running = False
            OP_SLOT.release()

    threading.Thread(target=run, name=f"action-{name}", daemon=True).start()
    return JSONResponse({"ok": True, "action": name}, status_code=202)


def _toggle(request: Request, name: str, fn) -> Response:
    """Hai hành vi một route: fetch -> 202 nền; form thường -> chạy xong mới redirect (giữ cũ).
    Cả hai đường đều phải claim OP_SLOT trước khi đụng stack — route sync từng bypass
    toàn bộ guard (2026-09-07 code review)."""
    if _wants_json(request):
        return _start_action(request, name, lambda emit: fn(emit))
    if err := _guard_updater(request):
        return err
    if not OP_SLOT.acquire("action"):
        return JSONResponse({"ok": False, "error": "update/thao tác khác đang chạy"},
                            status_code=409)
    try:
        fn(lambda ev: None)
    finally:
        OP_SLOT.release()
    _snap_refresh(probes=True)          # trạng thái vừa đổi thật — trang redirect phải thấy ngay
    return RedirectResponse("/", status_code=303)


@app.post("/router/stop", dependencies=CSRF)
def router_stop(request: Request):
    return _toggle(request, "router-stop", lambda emit: updater.stop_router_stack(emit))


@app.post("/router/start", dependencies=CSRF)
def router_start(request: Request):
    return _toggle(request, "router-start", lambda emit: updater.start_router_stack(emit))


@app.post("/headroom/stop", dependencies=CSRF)
def headroom_stop(request: Request):
    return _toggle(request, "headroom-stop", lambda emit: updater.stop_headroom(emit))


@app.post("/headroom/start", dependencies=CSRF)
def headroom_start(request: Request):
    return _toggle(request, "headroom-start", lambda emit: updater.start_headroom(emit))


@app.get("/action/status")
def action_status():
    """Live state cho nút Tắt/Bật: tiến độ action + probe từng service (≤0.5s mỗi cái)."""
    with ACTION.lock:
        snap = {"running": ACTION.running, "name": ACTION.name, "done": ACTION.done,
                "ok": ACTION.ok, "lines": list(ACTION.lines[-10:])}
    router, headroom = probe_router(), probe_headroom()
    _snap_put_probes(router, headroom)  # poll thấy trạng thái thật -> snapshot phải theo kịp
    snap["router"], snap["headroom"] = router, headroom
    return JSONResponse(snap)


@app.post("/router/align-target", dependencies=CSRF)
def router_align_target(request: Request):
    """Hạ cấp/cài 9router đúng bản target khi máy đang chạy bản mới hơn."""
    if updater is None:
        return JSONResponse({"ok": False, "error": "updater module missing"}, status_code=503)
    if not OP_SLOT.acquire("action"):
        return JSONResponse({"ok": False, "error": "update/thao tác khác đang chạy"},
                            status_code=409)
    try:
        ok, msg = updater.install_target_router()
    finally:
        OP_SLOT.release()
    _forget_versions()                  # npm vừa đổi bản cài — cache version phải dò lại
    return JSONResponse({"ok": ok, "message": msg})


def _states_or_none() -> list | None:
    """Scan rồi trả states, None nếu không quét được (no build / npm / toml hỏng):
    route phải giữ hành vi cũ thay vì chặn oan."""
    try:
        return engine.scan(engine.build_dir(), engine.load_patches())
    except Exception:
        return None


@app.post("/apply", dependencies=CSRF)
def apply(request: Request, ids: Annotated[list[str] | None, Form()] = None):
    """No ids -> apply everything. An id or group name pulls in its whole group (engine)."""
    try:
        compat_fn = getattr(updater, "check_router_compatibility", None)
        if callable(compat_fn) and not request.query_params.get("force"):
            compat = compat_fn()
            action = {"newer": "hạ cấp về", "older": "nâng cấp lên"}.get(compat.get("relation"))
            if action:
                return _error(request, f"9router v{compat['local']} khác bản vá "
                                       f"(v{compat['target']}). Hãy {action} v{compat['target']} trước.")
    except Exception:
        pass                            # không dò được bản cài -> giữ hành vi cũ (cho apply)
    if not ids:
        # Apply-all gửi từ F12 sau khi đã apply hết: từ chối sớm, không đụng build.
        # partial vẫn còn file clean để apply -> cho qua (engine apply idempotent).
        states = _states_or_none()
        if states is not None and not any(s.state in ("clean", "partial") for s in states):
            return _error(request, "Không còn patch clean nào để apply.")
    try:
        changed = engine.apply(engine.build_dir(), engine.load_patches(), ids=ids or None)
    except Exception as e:              # PatchError, but also EBUSY/PermissionError on
        return _error(request, str(e))  # node_modules and a corrupt patches.toml
    if changed:
        # Build đổi mà router cũ vẫn chạy trong RAM => patch vô dụng (đo 2026-09-23).
        try:
            restart_fn = getattr(updater, "restart_router_stack_if_up", None)
            if callable(restart_fn):
                restart_fn()
        except Exception:
            pass                        # apply đã xong — restart lỗi không được 500
    _snap_refresh(scan=True)            # build vừa đổi — dashboard không được render state cũ
    return RedirectResponse("/", status_code=303)


@app.post("/revert", dependencies=CSRF)
def revert(request: Request, group: Annotated[str, Form()]):
    """Group only (group="all" reverts every group atomically): reverting p6 alone
    while p8 stays breaks the runtime gauge."""
    if group == "all":
        # Revert-all gửi từ F12 khi chưa apply gì: từ chối sớm, không đụng build.
        # partial vẫn có file đã replace -> còn gì đó để revert.
        states = _states_or_none()
        if states is not None and not any(s.state in ("applied", "partial") for s in states):
            return _error(request, "Không còn patch applied nào để revert.")
    try:
        changed = engine.revert(engine.build_dir(), engine.load_patches(),
                                group=None if group == "all" else group)
    except Exception as e:
        return _error(request, str(e))
    if changed:
        # Revert cũng ghi build — cùng bệnh với apply.
        try:
            restart_fn = getattr(updater, "restart_router_stack_if_up", None)
            if callable(restart_fn):
                restart_fn()
        except Exception:
            pass                        # revert đã xong — restart lỗi không được 500
    _snap_refresh(scan=True)            # build vừa đổi — dashboard không được render state cũ
    return RedirectResponse("/", status_code=303)


@app.post("/shutdown", dependencies=CSRF)
def shutdown(request: Request):
    """Stop the dashboard server itself.

    Closing the tab leaves the process running (and holding :20129), so the UI needs an
    explicit exit. SIGINT is what uvicorn treats as a graceful shutdown; the signal is
    raised after the response is flushed, otherwise the client sees a dropped connection."""
    if not OP_SLOT.acquire("shutdown"):
        return JSONResponse({"ok": False, "error": "thao tác khác đang chạy"}, status_code=409)

    def stop():
        time.sleep(0.5)                 # let the 202 reach the browser first
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=stop, name="shutdown", daemon=True).start()
    return JSONResponse({"ok": True, "action": "shutdown"}, status_code=202)


# secret-looking tokens. Everything that reaches the page goes through sanitize_log_line.

_PATH_RE = re.compile(
    r'[a-zA-Z]:\\[^\s"\'<>]+'                          # C:\...\... (drive path)
    r'|\\(?:[^\s"\'<>\\]+\\)+[^\s"\'<>]*'              # \Users\me\x (relative/UNC)
    r'|/(?:[^\s"\'<>]+/)*(?:node_modules|server|\.next)[^\s"\'<>]*'
    r'|(?:node_modules|server|\.next-cli-build|\.env)[^\s"\'<>]*'   # bare segment
)
_SECRET_RE = re.compile(
    r"(?i)(?:api[_-]?key|secret|token|password|bearer|auth)"
    r"\s*[:=]\s*[\"']?[^\s\"'&]+[\"']?"
    r"|bearer\s+[^\s\"'&]+"
)
_HEX_RE = re.compile(r"\b(?:sha256:[0-9a-f]{16,}|[0-9a-f]{32,}"
                     r"|(?:sk|pk|ghp|gho|xox[bp])[-_][A-Za-z0-9_-]{8,})\b")


def sanitize_log_line(line: str, search_terms=()) -> str:
    """One-line redaction for log output.

    `search_terms` are patch payload lines: any occurrence is a privacy leak, so the
    whole line is dropped rather than scrubbed in place.
    """
    if search_terms and any(t and len(t) >= 5 and t in line for t in search_terms):
        return "[redacted: patch payload]"
    s = _SECRET_RE.sub("[redacted]", line)
    s = _HEX_RE.sub("[redacted]", s)
    return _PATH_RE.sub("[redacted]", s)


# Dòng nào đáng tô đậm: lỗi đỏ / cảnh báo vàng. Chỉ báo loại — renderer (logs.html)
# chuyển thành class; không sửa nội dung nên sanitize vẫn là bất biến của dòng.
_LOG_BAD_RE = re.compile(r"\b(?:ERROR|FATAL|Traceback|Exception|FAIL|EBUSY|WinError)\b", re.I)
_LOG_WARN_RE = re.compile(r"\b(?:WARN|WARNING|CẢNH BÁO|Warn)\b", re.I)


def log_line_kind(line: str) -> str:
    """'err' | 'warn' | '' — cung cấp cho logs.html để tô đậm dòng sự cố."""
    if _LOG_BAD_RE.search(line):
        return "err"
    if _LOG_WARN_RE.search(line):
        return "warn"
    return ""


def _patch_search_terms() -> tuple[str, ...]:
    """Every distinct payload substring the logger should treat as secret.

    Cache theo mtime của file nguồn: mỗi request /logs gọi 1 lần, mà decrypt
    AES-GCM + parse TOML mỗi lần là phí. load_patches() vẫn là source of truth.
    """
    src = engine.PATCHES_ENC_FILE if engine.PATCHES_ENC_FILE.is_file() else engine.PATCHES_FILE
    try:
        stamp = src.stat().st_mtime_ns
    except OSError:
        stamp = 0
    return _terms_for(stamp)


@lru_cache(maxsize=2)
def _terms_for(_stamp: int) -> tuple[str, ...]:
    terms, seen = [], set()
    for p in engine.load_patches():
        for piece in (p.find.splitlines() or [p.find]) + (p.replace.splitlines() or [p.replace]):
            if len(piece) >= 5 and piece not in seen:
                seen.add(piece)
                terms.append(piece)
    return tuple(terms)


def _log_files(log_dir: Path, per_kind_limit: int = 5) -> list[tuple[str, Path]]:
    """Service log files (router-*/headroom-*) newest-first.

    boot.log is deliberately excluded: its content is already the boot section
    (ring buffer), showing it twice would just double the payload.
    per_kind_limit: chỉ lấy N file mới nhất mỗi loại — tránh đọc hàng trăm file
    restart cũ khiến trang /logs phình to megabyte (ponytail: 5 file gần nhất)."""
    files = []
    try:
        candidates = sorted(log_dir.glob("*.log"),
                            key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return files
    counts: dict[str, int] = {}
    for f in candidates:
        if f.name == "boot.log":
            continue
        if f.name.startswith("router-"):
            kind = "router"
        elif f.name.startswith("headroom-"):
            kind = "headroom"
        else:
            kind = "other"
        if counts.get(kind, 0) >= per_kind_limit:
            continue
        counts[kind] = counts.get(kind, 0) + 1
        files.append((kind, f))
    return files


def _tail_log(path: Path, limit: int = 200) -> list[str]:
    # One extra newline keeps a partial UTF-8 line at the seek boundary out of the result.
    with open(path, "rb") as fh:
        pos = fh.seek(0, os.SEEK_END)
        chunks, newlines = [], 0
        while pos and newlines <= limit:
            size = min(pos, 65536)
            pos -= size
            fh.seek(pos)
            chunk = fh.read(size)
            chunks.append(chunk)
            # CR-only progress logs count too. Never count both halves of a split CRLF.
            newlines += chunk.count(b"\n") + chunk.count(b"\r") - chunk.count(b"\r\n")
            if len(chunks) > 1 and chunk.endswith(b"\r") and chunks[-2].startswith(b"\n"):
                newlines -= 1
    return [line.decode("utf-8", "replace")
            for line in b"".join(reversed(chunks)).splitlines()[-limit:]]


@lru_cache(maxsize=1)
def _os_label() -> str:
    return platform.system() + " " + platform.release()


def _gather_logs() -> dict:
    """Aggregate boot + app/service log lines, history runs, and system context.

    app/router/headroom tách riêng vì log proxy có thể rất dài — trang /logs render
    mỗi nhóm vào một tab tự cuộn thay vì một khối khổng lồ.
    """
    terms = _patch_search_terms()
    boot_logs = [sanitize_log_line(line, terms)
                 for line in boot_doctor.get_boot_logs()]
    buckets: dict[str, list[str]] = {"app": [], "router": [], "headroom": []}
    for kind, f in _log_files(app_paths.get_log_dir()):
        try:
            body = _tail_log(f)
        except OSError:
            continue
        # 'other' covers the pre-split naming and the app's own app.log -> App tab
        target = buckets.get(kind, buckets["app"])
        # Filter the catalogue once per tail, still redact each matching line in full.
        text = "\n".join(body)
        matches = tuple(term for term in terms if term in text)
        target.extend(sanitize_log_line(line, matches) for line in body)
    history = []
    for h in _load_history():
        history.append({
            "time_str": h.get("time_str", ""),
            "ok": bool(h.get("ok")),
            "autostop": bool(h.get("autostop")),
            "steps": [{"title": sanitize_log_line(str(s.get("title", "")), terms),
                       "log": sanitize_log_line(str(s.get("log", "")), terms),
                       "ok": bool(s.get("ok"))} for s in h.get("steps", [])],
        })
    local, latest = _fresh_versions()
    context = {
        "python": sys.version.split()[0],
        "os": _os_label(),
        # never the app/home path: the export leaves the machine
        "versions": f"9router local {local} / npm {latest}",
    }
    return {"boot": boot_logs, "history": history, "context": context, **buckets}


def _log_app_path() -> Path:
    """File path for uvicorn runtime log; consumers read this for /logs display."""
    p = app_paths.get_log_dir() / "app.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def get_log_config() -> dict:
    """Access/default logs with timestamps — console hiển thị prompt điều khiển
    menu, uvicorn runtime & access logs được ghi vào file (app.log) cho /logs.
    asctime already carries ',<ms>'; appending %(msecs)03d printed the same ms twice."""
    app_log = str(_log_app_path())
    return {
        "version": 1,
        "disable_existing_loggers": False,
        # Một FileHandler duy nhất cho cả uvicorn + uvicorn.access: hai handler
        # cùng filename có offset riêng → dòng log xé lẫn nhau. AccessFormatter
        # mặc định của uvicorn đã tự format request string, DefaultFormatter đủ.
        "formatters": {
            "default": {
                "()": "uvicorn.logging.DefaultFormatter",
                "fmt": "%(asctime)s %(levelprefix)s %(message)s",
                "datefmt": "%d-%m-%Y %H:%M:%S",
                "use_colors": False,    # Windows: tránh crash isatty() khi stream không phải tty
            },
        },
        "handlers": {
            "default": {"class": "logging.FileHandler", "formatter": "default",
                        "filename": app_log},
        },
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"level": "INFO"},
            "uvicorn.access": {"handlers": ["default"], "level": "INFO", "propagate": False},
        },
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT, log_config=get_log_config())
