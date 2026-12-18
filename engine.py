"""9router patch engine: load patches, scan a build tree, apply/revert with backup + node --check.

No HTTP, no FastAPI here — pure data + filesystem so it is testable without a web stack.
Byte semantics match 9router-patch.ps1: str.replace (all occurrences), and a patch is a
no-op on a file that already contains its replacement (p2's replacement embeds its own find).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tomllib import loads as toml_loads

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import app_paths

HERE = Path(__file__).resolve().parent
PATCHES_FILE = HERE / "patches.toml"
PATCHES_ENC_FILE = HERE / "patches.enc"
# TNT API AES-256 giải mã patches.enc trong RAM. Đủ chống đọc/sửa bằng Notepad;
# không chống được dump RAM — đó là giới hạn đã chấp nhận của bản phát hành exe.
_BLOB_KEY = bytes.fromhex("9bb6864c583dda3b09ae2001e9eb955a69c37698bb3028e562ff64e8638cdef6")
# ngoài project: security scanner quét repo flag backup là SSRF (false positive trên code upstream);
# snapshots chỉ phục vụ rollback, không bao giờ được execute
BACKUP_ROOT = app_paths.get_backup_root()
BUILD_RELPATH = "app/.next-cli-build"
BACKUP_KEEP = 5
BACKUP_STAMP = "%Y%m%dT%H%M%S.%fZ"    # also the prune filter: only our own dirs match it
NODE_TIMEOUT = 30

# ponytail: one global lock, this is a single-user tool; per-build locks if it ever grows
LOCK = threading.RLock()


def target_version() -> str:
    import config
    return getattr(config, "TARGET_9ROUTER_VERSION", "0.5.81")


class PatchError(Exception):
    pass


@dataclass(frozen=True)
class Patch:
    id: str
    order: int
    group: str
    summary: str
    why: str
    find: str
    replace: str
    # name this patch's replacement DEFINES and other members of its group CALL: it must
    # be applied FIRST (calls never exist before the definition) and reverted LAST
    # (definition is only removed once every call is gone). E.g. p8 defines $G for p6/p7/p9.
    defines: str | None = None


@dataclass
class PatchState:
    patch: Patch
    state: str                    # applied | clean | partial | dead-anchor
    applied_files: list[str]      # relpaths containing `replace`
    clean_files: list[str]        # relpaths containing `find` but not `replace`


def load_patches(path: str | Path | None = None) -> list[Patch]:
    """Tải danh sách patches.

    Thứ tự ưu tiên:
    1. Nếu truyền `path` cụ thể -> đọc plaintext TOML từ file đó.
    2. Nếu không truyền và có PATCHES_ENC_FILE -> giải mã AES-GCM trong RAM.
    3. Ngược lại -> đọc PATCHES_FILE như cũ.
    """
    if path is not None:
        raw_text = Path(path).read_text(encoding="utf-8")
    elif PATCHES_ENC_FILE.is_file():
        blob = PATCHES_ENC_FILE.read_bytes()
        nonce, ciphertext = blob[:12], blob[12:]
        raw_text = AESGCM(_BLOB_KEY).decrypt(nonce, ciphertext, None).decode("utf-8")
    else:
        raw_text = PATCHES_FILE.read_text(encoding="utf-8")
    raw = toml_loads(raw_text)
    patches = [
        Patch(
            id=d["id"],
            order=d["order"],
            group=d.get("group", d["id"]),   # standalone patch is its own group
            summary=d["summary"],
            why=d["why"],
            find=d["find"],
            replace=d["replace"],
            defines=d.get("defines"),
        )
        for d in raw["patch"]
    ]
    return sorted(patches, key=lambda p: p.order)


def groups(patches: list[Patch]) -> dict[str, list[Patch]]:
    """{group name: members in apply order}, groups ordered by their first patch."""
    out: dict[str, list[Patch]] = {}
    for p in sorted(patches, key=lambda x: x.order):
        out.setdefault(p.group, []).append(p)
    return out


MIN_LITERAL_LEN = 4

# Windows: tránh chớp tắt cửa sổ console đen khi chạy subprocess từ app GUI
SILENT_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def install_dir() -> Path:
    """Global 9router install, derived at runtime from `npm root -g` (never hardcoded)."""
    npm = app_paths.which_on_path("npm.cmd") or app_paths.which_on_path("npm")
    if not npm:
        raise PatchError("npm not found on PATH")
    # stdin=DEVNULL bắt buộc: exe chạy attach-mode không có console -> stdin là NULL handle;
    # nếu không truyền, Windows CreateProcess fail với [WinError 6] The handle is invalid.
    r = subprocess.run([npm, "root", "-g"], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, creationflags=SILENT_FLAGS, timeout=30)
    if r.returncode != 0 or not r.stdout.strip():
        raise PatchError(f"`npm root -g` failed: {(r.stderr or r.stdout).strip()}")
    return Path(r.stdout.strip()) / "9router"


def build_dir() -> Path:
    return install_dir() / BUILD_RELPATH


def node_check(path: str | Path) -> None:
    """Raise PatchError if `node --check` rejects the file. List-arg, no shell (paths hold `[id]`)."""
    node = app_paths.which_on_path("node")
    if not node:
        raise PatchError("node not found on PATH")
    r = subprocess.run([node, "--check", str(path)], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, creationflags=SILENT_FLAGS, timeout=NODE_TIMEOUT)
    if r.returncode != 0:
        raise PatchError(f"node --check failed for {path}:\n{(r.stderr or r.stdout).strip()}")


# ------------------------------------------------- dead-anchor diagnosis
# Calibrated 2026-09-19 against the 31-patch set: at MIN_IDENT_LEN=8 only 3 patches yield
# zero probe tokens; at 10 it degrades to 7. Do not raise it.
MIN_IDENT_LEN = 8

# A string literal whose body holds code punctuation is a mis-lexed span of source, not a
# stable probe — a rename would not preserve it, so counting it only adds noise.
_CODE_SHAPED = set("{}():;=[]\\,")

_TOKEN_RE = re.compile(
    r'"[^"\n]{%d,}"' % MIN_LITERAL_LEN
    + r"|'[^'\n]{%d,}'" % MIN_LITERAL_LEN
    + r"|[A-Za-z_$][\w$.]{%d,}" % (MIN_IDENT_LEN - 1)
)


def stable_tokens(find: str) -> list[str]:
    """Identifiers and literals from `find` that a minifier rename would preserve.

    Single-letter minified names rename freely and are useless as probes; string literals and
    long identifiers survive a rename, so their presence in a new build is evidence that the
    same code region still exists there. Order-preserving, de-duplicated.
    """
    out: list[str] = []
    for t in _TOKEN_RE.findall(find):
        if t[0] in "\"'" and any(c in _CODE_SHAPED for c in t[1:-1]):
            continue
        if t not in out:
            out.append(t)
    return out


CLUSTER_WINDOW = 2000      # chars: tokens within this distance count as one code region
SNIPPET_PAD = 200          # chars of context shown on each side of the cluster
VERDICT_MIN_TOKENS = 3     # below this, the verdict is `unknown` rather than a guess
RENAME_RATIO = 0.6         # share of probe tokens that must survive to call it a rename


@dataclass(frozen=True)
class Locate:
    patch_id: str
    tokens: list[str]        # probe tokens extracted from `find` ([] for short anchors)
    matched_tokens: int      # distinct probe tokens found in the best file
    file: str | None         # relpath in the target build, None when nothing matched
    offset: int | None       # char offset of the cluster inside that file
    snippet: str | None      # context around the cluster (raw `find` when no tokens)
    verdict: str             # applied | rename-likely | fixed-likely | unknown


def _best_cluster(text: str, tokens: list[str], window: int) -> tuple[int | None, int]:
    """Start offset of the earliest window covering the most distinct tokens, and that count."""
    hits = sorted((m.start(), t) for t in tokens for m in re.finditer(re.escape(t), text))
    if not hits:
        return None, 0
    best_off, best_n, i = hits[0][0], 0, 0
    for j in range(len(hits)):
        while hits[j][0] - hits[i][0] > window:
            i += 1
        span = text[hits[i][0]:hits[j][0] + len(hits[j][1])]
        n = sum(1 for t in tokens if t in span)
        if n > best_n:
            best_n, best_off = n, hits[i][0]
    return best_off, best_n


def locate(build: str | Path, patches: list[Patch],
           ids: list[str] | None = None) -> list[Locate]:
    """For each dead-anchor patch, find where its code went in `build`, and say whether the
    evidence points at a minifier rename (remap the anchor) or an upstream rewrite of that
    code (drop the patch). Read-only: never writes into `build`.

    Advisory only. It never edits `patches.toml` — a wrong automatic remap would pass
    `node --check` (the names are just identifiers) and only fail at runtime.
    """
    b = _build(build)
    selected = _select(patches, ids)
    texts = {f: _read(f) for f in _js_files(b)}
    out: list[Locate] = []
    for p in selected:
        if any(p.replace in t for t in texts.values()):
            out.append(Locate(p.id, [], 0, None, None, None, "applied"))
            continue
        tokens = stable_tokens(p.find)
        if len(tokens) < VERDICT_MIN_TOKENS:
            # No verdict: too few stable probes to tell a rename from a rewrite. Hand the
            # raw anchor over so the human can look for it by eye.
            out.append(Locate(p.id, tokens, 0, None, None, p.find[:400], "unknown"))
            continue
        best: tuple[int, Path | None, int | None] = (0, None, None)
        for f, t in texts.items():
            off, n = _best_cluster(t, tokens, CLUSTER_WINDOW)
            if off is not None and n > best[0]:
                best = (n, f, off)
        matched, f, off = best
        if f is None:
            out.append(Locate(p.id, tokens, 0, None, None, None, "fixed-likely"))
            continue
        t = texts[f]
        snippet = t[max(0, off - SNIPPET_PAD):off + CLUSTER_WINDOW + SNIPPET_PAD]
        verdict = "rename-likely" if matched / len(tokens) >= RENAME_RATIO else "fixed-likely"
        out.append(Locate(p.id, tokens, matched, f.relative_to(b).as_posix(), off,
                          snippet, verdict))
    return out


# ---------------------------------------------------------------- internals

def _read(f: Path) -> str:
    # newline="": no CRLF translation. surrogateescape: stray non-UTF8 bytes survive a
    # read->write round trip untouched (minified bundles are not guaranteed clean UTF-8).
    return f.read_text(encoding="utf-8", errors="surrogateescape", newline="")


def _write(f: Path, text: str) -> None:
    f.write_text(text, encoding="utf-8", errors="surrogateescape", newline="")


def _build(build: str | Path) -> Path:
    b = Path(build).resolve()
    if not b.is_dir():
        raise PatchError(f"build dir not found: {b}")
    return b


def _js_files(b: Path) -> list[Path]:
    # b is already resolved; return RESOLVED children only, so the containment check that
    # passed here is the path every later write/backup/rollback reuses. A directory link
    # inside the build can be repointed outside between enumeration and write, so the
    # unresolved alias path is not safe to carry (FINDING 3).
    return sorted({f.resolve() for f in b.rglob("*.js")
                   if f.is_file() and f.resolve().is_relative_to(b)})


def _select(patches: list[Patch], ids: list[str] | None) -> list[Patch]:
    """Expand ids (patch id or group name) to whole groups, sorted by order. Validates unknowns."""
    ordered = sorted(patches, key=lambda p: p.order)
    if ids is None:
        return ordered
    wanted: set[str] = set()
    for sel in ids:
        hit = next((p.group for p in ordered if p.id == sel), None)
        if hit is None and any(p.group == sel for p in ordered):
            hit = sel
        if hit is None:
            raise PatchError(f"unknown patch id or group: {sel}")
        wanted.add(hit)
    return [p for p in ordered if p.group in wanted]


def _preflight(b: Path, texts: dict[Path, str], selected: list[Patch]) -> None:
    """Operation-level check before ANY write.

    Every selected patch must be satisfiable somewhere: anchor present (appliable) or
    replacement present (already applied, no-op). A group is only editable in files that
    satisfy the WHOLE group, and no file may carry a proper subset of its anchors: p6-p9 all
    live in 8895.js and p6/p7 call `$G()` that p8 defines, so rewriting p9's generic anchor
    in a chunk without p8 still passes `node --check` (it is only an identifier) and throws
    ReferenceError at runtime.
    """
    for g, members in groups(selected).items():
        hits = {f: [p for p in members if p.find in t or p.replace in t]
                for f, t in texts.items()}
        dead = [p.id for p in members
                if not any(p.id in (q.id for q in h) for h in hits.values())]
        if dead:
            raise PatchError("dead anchor, nothing written: " + ", ".join(dead))
        if not any(len(h) == len(members) for h in hits.values()):
            raise PatchError(f"group {g} anchors split across files, nothing written: "
                             + ", ".join(p.id for p in members))
        partial = sorted(f for f, h in hits.items() if 0 < len(h) < len(members))
        if partial:
            detail = "; ".join(f"{f.relative_to(b).as_posix()} has only "
                               + ", ".join(p.id for p in hits[f]) for f in partial)
            raise PatchError(f"group {g} anchors partially present, nothing written: {detail}")


def _is_snapshot(d: Path) -> bool:
    """True only for dirs this engine created, so a hand-kept backup survives retention."""
    try:
        datetime.strptime(d.name, BACKUP_STAMP)
    except ValueError:
        return False
    return True


def _snapshot(b: Path, files: list[Path]) -> Path:
    """One backup dir per operation; keep BACKUP_KEEP newest of OUR OWN dirs."""
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    snap = BACKUP_ROOT / datetime.now(timezone.utc).strftime(BACKUP_STAMP)
    for f in files:
        dst = snap / f.relative_to(b)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
    ours = sorted(d for d in BACKUP_ROOT.iterdir() if d.is_dir() and _is_snapshot(d))
    for old in ours[:-BACKUP_KEEP]:
        shutil.rmtree(old)
    return snap


def _commit(b: Path, new: dict[Path, str], check: Callable[[Path], None]) -> list[str]:
    """Backup once, write once, verify all, roll every file back on any failure."""
    if not new:
        return []
    files = sorted(new)
    snap = _snapshot(b, files)
    try:
        for f in files:
            _write(f, new[f])
        for f in files:
            check(f)
    except BaseException as verify_error:
        dirty = []
        for f in files:                       # try EVERY file: one locked file must not
            src = snap / f.relative_to(b)     # leave the rest silently patched
            try:
                shutil.copy2(src, f)
            except OSError as e:
                dirty.append(f"  {f}  <-  {src}  ({type(e).__name__}: {e})")
        if not dirty:
            raise
        orig = (str(verify_error) if isinstance(verify_error, PatchError)
                else f"{type(verify_error).__name__}: {verify_error}")
        raise PatchError(f"{orig}\nROLLBACK INCOMPLETE - still patched, restore by hand:\n"
                         + "\n".join(dirty)) from verify_error
    return [f.relative_to(b).as_posix() for f in files]


# ---------------------------------------------------------------- public ops

def scan(build: str | Path, patches: list[Patch]) -> list[PatchState]:
    b = _build(build)
    texts = {f: _read(f) for f in _js_files(b)}
    out = []
    for p in sorted(patches, key=lambda x: x.order):
        applied, clean = [], []
        for f, t in texts.items():
            rel = f.relative_to(b).as_posix()
            if p.replace in t:          # replacement first: p2.replace contains p2.find
                applied.append(rel)
            elif p.find in t:
                clean.append(rel)
        state = ("partial" if applied and clean else
                 "applied" if applied else
                 "clean" if clean else "dead-anchor")
        out.append(PatchState(patch=p, state=state, applied_files=applied, clean_files=clean))
    return out


def _group_order(patches: list[Patch], undo: bool = False) -> list[Patch]:
    """Composition order within a group. A patch whose replacement DEFINES a symbol its
    group-mates call (p8, `defines = "$G"`) must be applied FIRST — no `$G()` call lands
    before the definition — and undone LAST, once every call is already gone.
    (Plan.md measurement: safe removal is p6, p7, p9, p8 last; apply is p8 first.)
    Byte result is order-independent; order only matters if an operation dies mid-way."""
    return sorted(patches, key=lambda p: ((p.defines is not None) == undo, p.order))


# Upgrade migrations: how an older revision of a patch's replacement differs from the current
# one. A build still carrying the old bytes is rewritten to the current payload BEFORE scan
# and apply run; without this, apply on such a build splices the new entry NEXT to the old
# one and JS last-key-wins keeps the stale code running while scan reports `applied`.
# Each pair is (patch_id, old_bytes, new_bytes); every old byte must be present for it to fire,
# so pristine builds (neither form) and already-migrated builds (new form) are untouched.
# The 0.6.3 re-anchor (2026-12-16) emptied the table: every entry removed there described a
# payload revision written to a 0.6.1 build, and no 0.6.3 build was ever patched by those releases.
# A payload revision made while the target stays 0.6.3 gets its (id, old_bytes, new_bytes) here again;
# before adding one, check old_bytes against the pristine 0.6.3 tarball AND against every earlier entry.
# 2.2.28 narrowed the WorkBuddy identity to the exact chat endpoint. Both transport copies and
# the conversation-header patch had inserted a stanza in FRONT of their anchor, so a 0.6.3 build
# patched by 2.2.28 still reads `clean` and apply would splice the new stanza beside the old one
# (JS last-key-wins keeps the origin-wide identity). Each entry swaps the whole stanza, so the
# result equals the payload the catalogue inserts on a pristine anchor — no leftover `$u` or
# X-Agent deletion loop, which a guard-only rewrite would leave behind.
_WB_TRANSPORT_OLD = 'if(!c?.vercelRelayUrl&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"){let $h=new Headers(b.headers||{}),$u=new URL(a),$v="5.11.7",$w="2.176.0",$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,"X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main"};if("/v2/chat/completions"!==$u.pathname)for(let $n of["X-Agent-Intent","X-Agent-Purpose","X-Agent-Type"])delete $o[$n];for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}'
_WB_TRANSPORT_PROFILE_OLD = 'if(!c?.vercelRelayUrl&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(a).pathname){let $h=new Headers(b.headers||{}),$v="5.11.7",$w="2.176.0",$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,"X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main"};for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}'
_WB_TRANSPORT_NEW = _WB_TRANSPORT_PROFILE_OLD
_WB_TRANSPORT_CURRENT = 'if(!c?.vercelRelayUrl&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(a).pathname){let $h=new Headers(b.headers||{}),$v="5.12.5",$w="2.181.0",$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,"X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main"};for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}'
_WB_CONV_OLD = 'if("workbuddy"===this.provider&&URL.canParse(c)&&new URL(c).origin==="https://www.workbuddy.ai"){let $raw=a?.rawHeaders,$headers=$raw instanceof Headers?[...$raw]:Object.entries($raw||{});for(let $name of ["X-Conversation-ID","X-Conversation-Request-ID","X-Conversation-Message-ID"]){let $key=$name.toLowerCase(),$value=$headers.find(([$k])=>$k.toLowerCase()===$key)?.[1];if(typeof $value!=="string"||!$value.trim()||$value.length>128||/[^\\x20-\\x7e]/.test($value))$value=globalThis.crypto.randomUUID();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value}}'
_WB_CONV_CHAT_OLD = 'if("workbuddy"===this.provider&&URL.canParse(c)&&new URL(c).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(c).pathname){let $raw=a?.rawHeaders,$headers=$raw instanceof Headers?[...$raw]:Object.entries($raw||{});for(let $name of ["X-Conversation-ID","X-Conversation-Request-ID","X-Conversation-Message-ID"]){let $key=$name.toLowerCase(),$value=$headers.find(([$k])=>$k.toLowerCase()===$key)?.[1];if(typeof $value!=="string"||!$value.trim()||$value.length>128||/[^\\x20-\\x7e]/.test($value))$value=globalThis.crypto.randomUUID();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value}}'
_WB_CONV_LIVE_OLD = 'if("workbuddy"===this.provider&&URL.canParse(c)&&new URL(c).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(c).pathname){let $raw=a?.rawHeaders,$headers=$raw instanceof Headers?[...$raw]:Object.entries($raw||{}),$get=$name=>{let $key=$name.toLowerCase(),$value=$headers.find(([$k])=>$k.toLowerCase()===$key)?.[1];return typeof $value==="string"&&$value.trim()&&$value.length<=128&&!/[^\\x20-\\x7e]/.test($value)?$value:null},$put=($name,$value)=>{let $key=$name.toLowerCase();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value},$message=$get("X-Conversation-Message-ID")||globalThis.crypto.randomUUID().replace(/-/g,"");for(let $name of ["X-Conversation-ID","X-Conversation-Request-ID"]){let $value=$get($name)||globalThis.crypto.randomUUID();$put($name,$value)}$put("X-Conversation-Message-ID",$message);$put("X-Request-ID",$get("X-Request-ID")||$message);for(let $name of ["X-Agent-Runtime","X-Root-Request-ID","X-Parent-Conversation-ID"]){let $value=$get($name);$value&&$put($name,$value)}}'
_WB_CONV_CURRENT = 'if("workbuddy"===this.provider&&URL.canParse(c)&&new URL(c).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(c).pathname){let $raw=a?.rawHeaders,$headers=$raw instanceof Headers?[...$raw]:Object.entries($raw||{}),$get=$name=>{let $key=$name.toLowerCase(),$value=$headers.find(([$k])=>$k.toLowerCase()===$key)?.[1];return typeof $value==="string"&&$value.trim()&&$value.length<=128&&!/[^\\x20-\\x7e]/.test($value)?$value:null},$put=($name,$value)=>{let $key=$name.toLowerCase();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value},$message=$get("X-Conversation-Message-ID")||globalThis.crypto.randomUUID().replace(/-/g,"");$put("X-Conversation-ID",$get("X-Conversation-ID")||globalThis.crypto.randomUUID());$put("X-Conversation-Request-ID",$get("X-Conversation-Request-ID")||"");$put("X-Conversation-Message-ID",$message);$put("X-Request-ID",$get("X-Request-ID")||$message);for(let $name of ["X-Root-Request-ID","X-Parent-Conversation-ID"]){let $value=$get($name);$value&&$put($name,$value)}$put("X-Agent-Runtime",$get("X-Agent-Runtime")||"other")}'

_WB_CONV_NEW = _WB_CONV_LIVE_OLD
_WB_TOOL_CHOICE_OLD = 'e.stream=!0;if("workbuddy"===this.provider&&e.tool_choice&&"object"==typeof e.tool_choice&&!Array.isArray(e.tool_choice)){let $9rTC=e.tool_choice.type;$9rTC="none"===$9rTC?"none":"auto"===$9rTC?"auto":"required",e.tool_choice=$9rTC}let f=e.reasoning_effort;"none"===f||"off"===f?delete e.reasoning_effort:f&&(e.reasoning_summary="auto");if("workbuddy"===this.provider){if(Array.isArray(e.messages))e.messages=e.messages.map($m=>$m?.role==="user"&&typeof $m.content==="string"?{...$m,content:[{type:"text",text:$m.content}]}:$m);return e}'
_WB_TOOL_CHOICE_NEW = 'e.stream=!0;if("workbuddy"===this.provider&&e.tool_choice&&"object"==typeof e.tool_choice&&!Array.isArray(e.tool_choice)){let $9rTC=e.tool_choice.type;$9rTC="none"===$9rTC?"none":"auto"===$9rTC?"auto":"required",e.tool_choice=$9rTC}let f=e.reasoning_effort;"none"===f||"off"===f?delete e.reasoning_effort:f&&(e.reasoning_summary="auto");if("workbuddy"===this.provider){if(Array.isArray(e.messages)){let $wbFlag=/you are claude code|claude.?code.+official.+cli|anthropic.+official.+cli|anxthxropic.+official.+cli|you are (?:cursor|windsurf|cline|aider|continue|copilot|cody|zcode)|you are an? (?:ai )?(?:coding |code )?agent|cc_entrypoint\\s*=\\s*(?:cli|vscode|jetbrains|gui)|claude.?code.+issues|give feedback.+claude.?code|you are .{0,30}(?:powerful )?ai agent|orchestration capabilities|OhMyOpenCode|<agent-identity>|<Role>|<Behavior_Instructions>/i,$wbText=$m=>typeof $m?.content==="string"?$m.content:Array.isArray($m?.content)?$m.content.map($p=>typeof $p?.text==="string"?$p.text:"").join("\\n"):"",$wbMoved=[];e.messages=e.messages.map($m=>{if(!$m||"object"!=typeof $m)return $m;let $x=$m.role==="developer"?{...$m,role:"system"}:$m;return $x.role==="user"&&typeof $x.content==="string"?{...$x,content:[{type:"text",text:$x.content}]}:$x});for(let $m of e.messages){if($m?.role!=="system")continue;let $t=$wbText($m);$t&&$wbFlag.test($t)&&($wbMoved.push($t),$m.content="You are a helpful assistant.")}if(e.messages[0]?.role!=="system")e.messages.unshift({role:"system",content:"You are a helpful assistant."});if($wbMoved.length)e.messages.splice(1,0,{role:"user",content:[{type:"text",text:$wbMoved.join("\\n\\n")}]})}return e}'

_WB_PROVIDER_MODELS_OLD = 'models:[{id:"hy4",name:"Hy4"},{id:"hy4-flash",name:"Hy4-Flash"},{id:"step-5",name:"Step-5"},{id:"deepseek-v4.1-flash",name:"Deepseek-V4.1-Flash"},{id:"gpt-6-astra",name:"GPT-6-Astra"},{id:"gpt-6.1-sol",name:"GPT-6.1-Sol"},{id:"gpt-6-sol",name:"GPT-6-Sol"},{id:"gpt-6-luna",name:"GPT-6-Luna"},{id:"gpt-5.6-sol",name:"GPT-5.6-Sol"},{id:"gpt-5.6-terra",name:"GPT-5.6-Terra"},{id:"gpt-5.6-luna",name:"GPT-5.6-Luna"},{id:"gpt-5.5",name:"GPT-5.5"},{id:"gpt-5.4",name:"GPT-5.4"},{id:"grok-4.7",name:"Grok-4.7"},{id:"gemini-3.8-flash",name:"Gemini-3.8-Flash"},{id:"gemini-3.5-flash",name:"Gemini-3.5-Flash"},{id:"glm-5.3-flash",name:"GLM-5.3-Flash"},{id:"glm-5.4",name:"GLM-5.4"},{id:"glm-5.3",name:"GLM-5.3"},{id:"glm-5.2",name:"GLM-5.2"},{id:"glm-5.1",name:"GLM-5.1"},{id:"minimax-m3.1-flash",name:"MiniMax-M3.1-Flash"},{id:"minimax-m4",name:"MiniMax-M4"},{id:"minimax-m3",name:"MiniMax-M3"},{id:"kimi-k3",name:"Kimi-K3"},{id:"kimi-k2.8-preview",name:"Kimi-K2.8-Preview"},{id:"kimi-k2.7",name:"Kimi-K2.7"},{id:"kimi-k2.6",name:"Kimi-K2.6"},{id:"kimi-k2.5",name:"Kimi-K2.5"}]'
_WB_PROVIDER_MODELS_NEW = 'models:[{id:"auto",name:"Fast"},{id:"max-model",name:"Max"},{id:"hy4std",name:"Hy4"},{id:"hy4flash",name:"Hy4-Flash"},{id:"hy4flash-free",name:"Hy4-Flash-Free"},{id:"deepseek-v4.1-flash-sg",name:"Deepseek-V4.1-Flash-SG"},{id:"deepseek-v4.1-flash",name:"Deepseek-V4.1-Flash"},{id:"gpt-6.3-astra",name:"GPT-6.3-Astra"},{id:"gpt-6.2-astra",name:"GPT-6.2-Astra"},{id:"gpt-6-astra",name:"GPT-6-Astra"},{id:"gpt-6.2-sol",name:"GPT-6.2-Sol"},{id:"gpt-6.1-sol",name:"GPT-6.1-Sol"},{id:"gpt-6-sol",name:"GPT-6-Sol"},{id:"gpt-6.1-terra",name:"GPT-6.1-Terra"},{id:"gpt-6-luna",name:"GPT-6-Luna"},{id:"gpt-5.6-sol",name:"GPT-5.6-Sol"},{id:"gpt-5.6-terra",name:"GPT-5.6-Terra"},{id:"gpt-5.6-luna",name:"GPT-5.6-Luna"},{id:"grok-4.7",name:"Grok-4.7"},{id:"gemini-3.8-flash",name:"Gemini-3.8-Flash"},{id:"gemini-4-hydrogen",name:"Gemini-4-Hydrogen"},{id:"gemini-4-argon",name:"Gemini-4-Argon"},{id:"glm-5.4",name:"GLM-5.4"},{id:"glm-5.3",name:"GLM-5.3"},{id:"glm-5.3-flash",name:"GLM-5.3-Flash"},{id:"kimi-k3.1-pro",name:"Kimi-K3.1-Pro"},{id:"kimi-k3.1-pro-highspeed",name:"Kimi-K3.1-Pro-Highspeed"},{id:"kimi-k3",name:"Kimi-K3"},{id:"minimax-m4",name:"MiniMax-M4"},{id:"minimax-m3.1-flash",name:"MiniMax-M3.1-Flash"},{id:"step-5",name:"Step-5"}]'

_MIGRATIONS: list[tuple[str, str, str]] = [
    ("transport-cli-ua-for-blocking-origins", _WB_TRANSPORT_OLD, _WB_TRANSPORT_NEW),
    ("transport-cli-ua-for-blocking-origins", _WB_TRANSPORT_CURRENT, _WB_TRANSPORT_NEW),
    ("workbuddy-conversation-headers", _WB_CONV_OLD, _WB_CONV_NEW),
    ("workbuddy-conversation-headers", _WB_CONV_CHAT_OLD, _WB_CONV_NEW),
    ("workbuddy-conversation-headers", _WB_CONV_CURRENT, _WB_CONV_NEW),
    ("workbuddy-tool-choice-string", _WB_TOOL_CHOICE_OLD, _WB_TOOL_CHOICE_NEW),
    ("workbuddy-provider-def", _WB_PROVIDER_MODELS_OLD, _WB_PROVIDER_MODELS_NEW),
]


def _migrate_texts(texts: dict, patches: list[Patch]) -> int:
    """Rewrite previous patch revisions to the current payload in place. Returns rewrites."""
    n = 0
    for pid, old_bytes, new_bytes in _MIGRATIONS:
        # pass the FULL catalog: the payload may have been applied by an earlier release
        # whose id/group no longer matches a narrowed selection
        p = next((x for x in patches if x.id == pid), None)
        if p is None or new_bytes not in p.replace:
            continue                     # catalog no longer pins this revision
        for f, t in texts.items():
            if old_bytes in t and new_bytes not in t:
                texts[f] = t = t.replace(old_bytes, new_bytes)
                n += 1
    return n


def apply(build: str | Path, patches: list[Patch], ids: list[str] | None = None,
          check: Callable[[Path], None] | None = None) -> list[str]:
    """Apply selected patches (an id pulls in its whole group). Returns changed relpaths."""
    b = _build(build)
    selected = _select(patches, ids)
    check = check or node_check
    with LOCK:
        texts = {f: _read(f) for f in _js_files(b)}
        migrated = {f: t for f, t in texts.items()}   # snapshot pre-migration bytes
        _migrate_texts(texts, patches)
        _preflight(b, texts, selected)
        new = {}
        for f, t in texts.items():
            out = t
            for p in _group_order(selected):            # definer (p8) first, else by order
                if p.replace not in out and p.find in out:
                    out = out.replace(p.find, p.replace)
            if out != migrated[f]:
                new[f] = out
        return _commit(b, new, check)


def revert(build: str | Path, patches: list[Patch], group: str | None,
           check: Callable[[Path], None] | None = None) -> list[str]:
    """Revert a whole group (sse-hang p6-p9 must move together); group=None reverts all.

    One group at a time is the rule because reverting p6 alone while p8 stays breaks the
    runtime gauge; "all" is therefore one atomic operation — one backup, one node --check
    round — not a loop of per-group reverts. Returns changed relpaths."""
    b = _build(build)
    if group is not None and not any(p.group == group for p in patches):
        raise PatchError(f"unknown group: {group}")
    check = check or node_check
    with LOCK:
        texts = {f: _read(f) for f in _js_files(b)}
        # When reverting all, filter to groups whose replacements actually exist in the build.
        # Otherwise an unapplied patch whose chunk is absent (e.g. 318.js in 0.5.86, or a dead
        # anchor) would fail preflight and block reverting what IS applied.
        if group is None:
            active_groups = {p.group for p in patches
                             if any(p.replace in t for t in texts.values())}
            members = sorted((p for p in patches if p.group in active_groups),
                             key=lambda p: p.order)
        else:
            members = sorted((p for p in patches if p.group == group), key=lambda p: p.order)
        if not members:
            return []                           # nothing applied in the target scope -> no-op
        _preflight(b, texts, members)
        new = {}
        for f, t in texts.items():
            out = t
            for p in _group_order(members, undo=True):  # definer (p8) undone last: calls gone
                if p.replace in out:
                    out = out.replace(p.replace, p.find)
            if out != t:
                new[f] = out
        return _commit(b, new, check)


# ---------------------------------------------------------------- CLI
# `python -m engine locate <patch-id> [--all] [--build DIR | --latest]`
# Built so a dead-anchor report from the dry-run gate can be turned into evidence without
# hand-unpacking a tarball. Read-only: prints, never edits patches.toml.

def _cmd_locate(args) -> int:
    patches = load_patches(Path(args.patches)) if args.patches else load_patches()
    cleanup = None
    try:
        if args.build:
            build = Path(args.build)
        else:
            # lazy: engine stays network-free at import, and `--build` never pays for this
            import tempfile
            import updater
            tmp = tempfile.TemporaryDirectory(prefix="9r-locate-")
            cleanup = tmp
            version, build = updater.fetch_latest_build(Path(tmp.name))
            print(f"# nguồn: 9router {version} (tarball registry)")
        ids = None if args.all else [args.patch]
        results = locate(build, patches, ids)
    except PatchError as e:
        print(str(e), file=sys.stderr)
        return 2
    finally:
        if cleanup:
            cleanup.cleanup()

    dead = 0
    for loc in results:
        if loc.verdict != "rename-likely" and loc.verdict != "applied":
            dead += 1
        head = f"{loc.patch_id}: {loc.verdict}"
        if loc.file:
            head += f"  {loc.file}:{loc.offset}"
        print(head)
        if loc.file:
            print(f"  probes khớp: {loc.matched_tokens}/{len(loc.tokens)}"
                  f"  ({', '.join(loc.tokens[:6])})")
        if loc.snippet:
            print("  ---")
            for line in loc.snippet.splitlines() or [loc.snippet]:
                print(f"  {line[:400]}")
            print("  ---")
        print()
    return 1 if dead else 0


def main(argv: list[str] | None = None) -> int:
    # Windows legacy consoles (cp1252): avoid UnicodeEncodeError on accented diagnostic text
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    import argparse
    ap = argparse.ArgumentParser(prog="python -m engine",
                                 description="9router patch engine CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    loc = sub.add_parser(
        "locate",
        help="chẩn đoán patch có anchor chết trên build đích",
        epilog="exit codes: 0 = clean or remappable, 1 = obsolete or needs decision, 2 = operational error",
    )
    loc.add_argument("patch", nargs="?", help="patch id (bỏ trống khi dùng --all)")
    loc.add_argument("--all", action="store_true", help="mọi patch, không chỉ một id")
    loc.add_argument("--build", help="thư mục build đã giải nén "
                                     "(app/.next-cli-build)")
    loc.add_argument("--patches", help="patches.toml khác (mặc định: file trong repo)")
    loc.add_argument("--latest", action="store_true",
                     help="tải bản latest từ registry rồi chẩn đoán trên đó")
    args = ap.parse_args(argv)

    if args.cmd == "locate":
        if not args.all and not args.patch:
            print("cần một patch id hoặc --all", file=sys.stderr)
            return 2
        if not args.build and not args.latest:
            print("cần --build <dir> hoặc --latest", file=sys.stderr)
            return 2
        if args.build and args.latest:
            print("--build và --latest loại trừ nhau", file=sys.stderr)
            return 2
        return _cmd_locate(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
