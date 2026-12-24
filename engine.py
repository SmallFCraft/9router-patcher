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
# The 0.6.5 re-anchor (2026-12-22) emptied the table: every entry removed there described a
# payload revision written to a 0.6.3 build, and no 0.6.5 build was ever patched by those releases.
# A payload revision made while the target stays 0.6.5 gets its (id, old_bytes, new_bytes) here again;
# before adding one, check old_bytes against the pristine 0.6.5 tarball AND against every earlier entry.
# 2026-12-24 — the auto-learn patches were written once with the first revision (array-only
# file, no opt-out, logger x.info) to the live 0.6.5 build by 2.2.28.4; that revision is
# rewritten in place to the current payload so apply never leaves a second IIFE next to the old.
_TW_SAVE_R1 = (
    ';(()=>{try{if(!I||I.success||400!==I.status)return;let $m=String(I.error||"").toLowerCase();if(!($m.'
    'includes("session_turn_limit_exceeded")||/reached \\d+ model turns/.test($m)||$m.includes("会话模型已回复"))'
    ')return;let $u="";try{$u=new URL((b.providerSpecificData&&b.providerSpecificData.baseUrl)||"").origi'
    'n}catch{return}if(!$u||"string"!=typeof A||!A.startsWith("openai-compatible-"))return;let $fs=requir'
    'e("fs"),$d=(process.env.APPDATA||process.env.HOME||"")+"/9router-patch";try{$fs.mkdirSync($d,{recurs'
    'ive:!0})}catch{}let $f=$d+"/turn-window-origins.json",$l=[];try{$l=JSON.parse($fs.readFileSync($f,"u'
    'tf8")||"[]")}catch{}if(!Array.isArray($l))$l=[];if(!$l.includes($u)){$l.push($u);try{$fs.writeFileSy'
    'nc($f,JSON.stringify($l))}catch{}let $cur=(process.env["9R_TURN_WINDOW_ORIGINS"]||"").split(",").map'
    '(x=>x.trim()).filter(Boolean);$cur.includes($u)||(process.env["9R_TURN_WINDOW_ORIGINS"]=[...$cur,$u]'
    '.join(","),x.info&&x.info("TURN-WINDOW",`learned ${$u} (session_turn_limit_exceeded); window applies'
    ' from the next request`))}}catch{}})();'
)
_TW_LOAD_R1 = (
    '(()=>{try{if(globalThis.$9rTWLoaded)return;globalThis.$9rTWLoaded=1;let $fs=require("fs"),$d=(proces'
    's.env.APPDATA||process.env.HOME||"")+"/9router-patch",$f=$d+"/turn-window-origins.json",$l=[];try{$l'
    '=JSON.parse($fs.readFileSync($f,"utf8")||"[]")}catch{}if(Array.isArray($l)){let $cur=(process.env["9'
    'R_TURN_WINDOW_ORIGINS"]||"").split(",").map(x=>x.trim()).filter(Boolean),$ch=false;for(let $o of $l)'
    'if(typeof $o==="string"&&$o&&!$cur.includes($o)){$cur.push($o);$ch=true}$ch&&(process.env["9R_TURN_W'
    'INDOW_ORIGINS"]=$cur.join(","))}}catch{}})();'
)
_SSE_CLOSE_PS_R1 = 'u?.appendConvertedChunk?.(b),f.enqueue(n.encode(b)),d&&X();if(b&&b.indexOf("[DONE]")>=0){T=!0,X(),setTimeout(()=>{try{f.terminate()}catch{}},50)}continue}'
_SSE_CLOSE_PS_R2 = '((G.$9rDn=h.startsWith("data:")&&"[DONE]"===h.slice(5).trim())?(b=(G.$9rOpen?"\\n":"")+"data: [DONE]\\n\\n",G.$9rSkipNl=!0):(G.$9rSk=!h&&!!G.$9rSkipNl,G.$9rSkipNl=!1),G.$9rOpen=!!h&&!G.$9rDn,G.$9rData=!!h&&!G.$9rDn&&h.startsWith("data:")),(G.$9rDn||!G.$9rSk)&&(u?.appendConvertedChunk?.(b),f.enqueue(n.encode(b))),d&&X();if(G.$9rDn){T=!0,X(),setTimeout(()=>{try{f.terminate()}catch{}},50)}continue}'
_WB_CONV_R1 = r'if("workbuddy"===this.provider&&URL.canParse(c)&&new URL(c).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(c).pathname){let $raw=a?.rawHeaders,$headers=$raw instanceof Headers?[...$raw]:Object.entries($raw||{}),$get=$name=>{let $key=$name.toLowerCase(),$value=$headers.find(([$k])=>$k.toLowerCase()===$key)?.[1];return typeof $value==="string"&&$value.trim()&&$value.length<=128&&!/[^\x20-\x7e]/.test($value)?$value:null},$put=($name,$value)=>{let $key=$name.toLowerCase();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value},$message=$get("X-Conversation-Message-ID")||globalThis.crypto.randomUUID().replace(/-/g,"");for(let $name of ["X-Conversation-ID","X-Conversation-Request-ID"]){let $value=$get($name)||globalThis.crypto.randomUUID();$put($name,$value)}$put("X-Conversation-Message-ID",$message);$put("X-Request-ID",$get("X-Request-ID")||$message);for(let $name of ["X-Agent-Runtime","X-Root-Request-ID","X-Parent-Conversation-ID"]){let $value=$get($name);$value&&$put($name,$value)}}'
_WB_CONV_R2 = r'if("workbuddy"===this.provider&&URL.canParse(c)&&new URL(c).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(c).pathname){let $cr=require("node:crypto"),$raw=a?.rawHeaders,$headers=$raw instanceof Headers?[...$raw]:Object.entries($raw||{}),$get=$name=>{let $key=$name.toLowerCase(),$value=$headers.find(([$k])=>$k.toLowerCase()===$key)?.[1];return typeof $value==="string"&&$value.trim()&&$value.length<=128&&!/[^\x20-\x7e]/.test($value)?$value:null},$put=($name,$value)=>{let $key=$name.toLowerCase();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value},$u7=()=>{let $t=Date.now().toString(16).padStart(12,"0"),$r=$cr.randomBytes(10);$r[0]=$r[0]&15|112;$r[2]=$r[2]&63|128;return $t+$r.toString("hex")},$seed=a?.connectionId||a?.refreshToken||a?.accessToken||a?.apiKey,$conv=$get("X-Conversation-ID");if(!$conv){if(typeof $seed==="string"&&$seed){let $sk=$get("x-session-id")||$get("anthropic-session-id")||$get("x-client-session-id")||"",$b=$cr.createHash("sha256").update("wb-conv|"+$seed+"|"+$sk).digest();$b[6]=$b[6]&15|64;$b[8]=$b[8]&63|128;let $x=$b.toString("hex");$conv=$x.slice(0,8)+"-"+$x.slice(8,12)+"-"+$x.slice(12,16)+"-"+$x.slice(16,20)+"-"+$x.slice(20,32)}else $conv=globalThis.crypto.randomUUID()}let $message=$get("X-Conversation-Message-ID")||$u7();$put("X-Conversation-ID",$conv);$put("X-Conversation-Request-ID",$get("X-Conversation-Request-ID")||globalThis.crypto.randomUUID());$put("X-Conversation-Message-ID",$message);$put("X-Request-ID",$get("X-Request-ID")||$message);let $rt=$get("X-Agent-Runtime")||(process.env["9R_WB_AGENT_RUNTIME"]||"").trim();$rt&&$put("X-Agent-Runtime",$rt);for(let $name of ["X-Root-Request-ID","X-Parent-Conversation-ID"]){let $value=$get($name);$value&&$put($name,$value)}}'
_WB_CONV_R3 = r'if("workbuddy"===this.provider&&URL.canParse(c)&&new URL(c).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(c).pathname){let $cr=require("node:crypto"),$raw=a?.rawHeaders,$headers=$raw instanceof Headers?[...$raw]:Object.entries($raw||{}),$get=$name=>{let $key=$name.toLowerCase(),$value=$headers.find(([$k])=>$k.toLowerCase()===$key)?.[1];return typeof $value==="string"&&$value.trim()&&$value.length<=128&&!/[^\x20-\x7e]/.test($value)?$value:null},$put=($name,$value)=>{let $key=$name.toLowerCase();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value},$u7=()=>{let $t=Date.now().toString(16).padStart(12,"0"),$r=$cr.randomBytes(10);$r[0]=$r[0]&15|112;$r[2]=$r[2]&63|128;return $t+$r.toString("hex")},$seed=a?.connectionId||a?.refreshToken||a?.accessToken||a?.apiKey,$conv=$get("X-Conversation-ID");if(!$conv){if(typeof $seed==="string"&&$seed){let $sk=$get("x-session-id")||$get("anthropic-session-id")||$get("x-client-session-id")||"",$b=$cr.createHash("sha256").update("wb-conv|"+$seed+"|"+$sk).digest();$b[6]=$b[6]&15|64;$b[8]=$b[8]&63|128;let $x=$b.toString("hex");$conv=$x.slice(0,8)+"-"+$x.slice(8,12)+"-"+$x.slice(12,16)+"-"+$x.slice(16,20)+"-"+$x.slice(20,32)}else $conv=globalThis.crypto.randomUUID()}let $req=$get("X-Conversation-Request-ID")||$u7(),$message=$get("X-Conversation-Message-ID")||$u7();$put("X-Conversation-ID",$conv);$put("X-Conversation-Request-ID",$req);$put("X-Root-Request-ID",$get("X-Root-Request-ID")||$req);$put("X-Conversation-Message-ID",$message);$put("X-Request-ID",$get("X-Request-ID")||$message);let $tok=a?.apiKey||a?.accessToken;typeof $tok==="string"&&/^(ck_|pt_)/.test($tok)&&$put("X-API-Key",$tok);let $rt=$get("X-Agent-Runtime")||(process.env["9R_WB_AGENT_RUNTIME"]||"").trim();$rt&&$put("X-Agent-Runtime",$rt);let $pc=$get("X-Parent-Conversation-ID");$pc&&$put("X-Parent-Conversation-ID",$pc)}'
_WB_QUOTA_R1 = '(0,d.proxyAwareFetch)((0,f.U)(a).url,{method:"POST",redirect:"error",strictTls:!0,headers:{...e.xq[a]?.headers||{},Authorization:`Bearer ${i}`,"Content-Type":"application/json",Accept:"application/json"},body:"{}"},h)'
_WB_QUOTA_R2 = '(0,d.proxyAwareFetch)((0,f.U)(a).url,{method:"POST",redirect:"error",strictTls:!0,headers:{...e.xq[a]?.headers||{},...("workbuddy"===a?(()=>{let $c=require("node:crypto"),$e=process.env,$v=($e["9R_WB_APP_VERSION"]||"").trim()||"5.12.5",$el=($e["9R_WB_ELECTRON_UA"]||"").trim()||`Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) WorkBuddyAI/${$v} workbuddy-ai/${$v} Chrome/138.0.7204.251 Electron/37.10.3 Safari/537.36`,$d=$s=>$c.createHash("sha256").update($s+"|"+i).digest("hex").slice(0,32);return{"User-Agent":$el,Origin:"https://www.workbuddy.ai",Referer:"https://www.workbuddy.ai/","X-Requested-With":"XMLHttpRequest","X-CodeBuddy-Request":"1","Accept-Language":"en-US","X-Domain":"www.workbuddy.ai","X-No-Enterprise-Id":"1","X-Request-ID":$c.randomUUID().replace(/-/g,""),"X-Machine-ID":$d("wb-machine"),"X-Session-ID":$d("wb-session")}})():{}),Authorization:`Bearer ${i}`,"Content-Type":"application/json",Accept:"application/json"},body:"{}"},h)'
_WB_QUOTA_R3 = '(0,d.proxyAwareFetch)((0,f.U)(a).url,{method:"POST",redirect:"error",strictTls:!0,headers:{...e.xq[a]?.headers||{},...("workbuddy"===a?(()=>{let $c=require("node:crypto"),$e=process.env,$v=($e["9R_WB_APP_VERSION"]||"").trim()||"5.12.5",$el=($e["9R_WB_ELECTRON_UA"]||"").trim()||`Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) WorkBuddyAI/${$v} workbuddy-ai/${$v} Chrome/138.0.7204.251 Electron/37.10.3 Safari/537.36`,$d=$s=>{let $b=$c.createHash("sha256").update($s+"|"+i).digest();$b[6]=$b[6]&15|64;$b[8]=$b[8]&63|128;let $x=$b.toString("hex");return $x.slice(0,8)+"-"+$x.slice(8,12)+"-"+$x.slice(12,16)+"-"+$x.slice(16,20)+"-"+$x.slice(20,32)},$r={"User-Agent":$el,Origin:"https://www.workbuddy.ai",Referer:"https://www.workbuddy.ai/","X-Requested-With":"XMLHttpRequest","X-CodeBuddy-Request":"1","Accept-Language":"en-US","X-Domain":"www.workbuddy.ai","X-No-Enterprise-Id":"1","X-Request-ID":$c.randomUUID().replace(/-/g,""),"X-Machine-ID":$d("wb-machine"),"X-Session-ID":$d("wb-session")};return typeof i==="string"&&/^(ck_|pt_)/.test(i)&&($r["X-API-Key"]=i),$r})():{}),Authorization:`Bearer ${i}`,"Content-Type":"application/json",Accept:"application/json"},body:"{}"},h)'
_WB_REFRESH_R1 = 'async function $9rRefreshWorkbuddy($token,$log){let $url=d.sr.workbuddy?.refreshUrl;if(!$token||$url!=="https://www.workbuddy.ai/v2/plugin/auth/token/refresh")return null;return(0,g.A)("workbuddy",$token,async()=>{let $res=await fetch($url,{method:"POST",redirect:"error",headers:{"Content-Type":"application/json",Accept:"application/json","X-Refresh-Token":$token},body:"{}"});if(!$res.ok)return null;let $payload=await $res.json(),$data=$payload?.data;return $payload?.code===0&&$data?.accessToken?{accessToken:$data.accessToken,refreshToken:$data.refreshToken||$token,expiresIn:$data.expiresIn}:null},$log)}'
_WB_REFRESH_R2 = 'async function $9rRefreshWorkbuddy($token,$log){let $url=d.sr.workbuddy?.refreshUrl;if(!$token||$url!=="https://www.workbuddy.ai/v2/plugin/auth/token/refresh")return null;return(0,g.A)("workbuddy",$token,async()=>{let $c=require("node:crypto"),$e=process.env,$v=($e["9R_WB_APP_VERSION"]||"").trim()||"5.12.5",$el=($e["9R_WB_ELECTRON_UA"]||"").trim()||`Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) WorkBuddyAI/${$v} workbuddy-ai/${$v} Chrome/138.0.7204.251 Electron/37.10.3 Safari/537.36`,$d=$s=>$c.createHash("sha256").update($s+"|"+$token).digest("hex").slice(0,32),$res=await fetch($url,{method:"POST",redirect:"error",headers:{"Content-Type":"application/json",Accept:"application/json","User-Agent":$el,Origin:"https://www.workbuddy.ai",Referer:"https://www.workbuddy.ai/","X-Requested-With":"XMLHttpRequest","X-CodeBuddy-Request":"1","Accept-Language":"en-US","X-Domain":"www.workbuddy.ai","X-No-Enterprise-Id":"1","X-Request-ID":$c.randomUUID().replace(/-/g,""),"X-Machine-ID":$d("wb-machine"),"X-Session-ID":$d("wb-session"),"X-Refresh-Token":$token},body:"{}"});if(!$res.ok)return null;let $payload=await $res.json(),$data=$payload?.data;return $payload?.code===0&&$data?.accessToken?{accessToken:$data.accessToken,refreshToken:$data.refreshToken||$token,expiresIn:$data.expiresIn}:null},$log)}'
_WB_REFRESH_R3 = 'async function $9rRefreshWorkbuddy($token,$log){let $url=d.sr.workbuddy?.refreshUrl;if(!$token||$url!=="https://www.workbuddy.ai/v2/plugin/auth/token/refresh")return null;return(0,g.A)("workbuddy",$token,async()=>{let $c=require("node:crypto"),$e=process.env,$v=($e["9R_WB_APP_VERSION"]||"").trim()||"5.12.5",$el=($e["9R_WB_ELECTRON_UA"]||"").trim()||`Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) WorkBuddyAI/${$v} workbuddy-ai/${$v} Chrome/138.0.7204.251 Electron/37.10.3 Safari/537.36`,$d=$s=>{let $b=$c.createHash("sha256").update($s+"|"+$token).digest();$b[6]=$b[6]&15|64;$b[8]=$b[8]&63|128;let $x=$b.toString("hex");return $x.slice(0,8)+"-"+$x.slice(8,12)+"-"+$x.slice(12,16)+"-"+$x.slice(16,20)+"-"+$x.slice(20,32)},$res=await fetch($url,{method:"POST",redirect:"error",headers:{"Content-Type":"application/json",Accept:"application/json","User-Agent":$el,Origin:"https://www.workbuddy.ai",Referer:"https://www.workbuddy.ai/","X-Requested-With":"XMLHttpRequest","X-CodeBuddy-Request":"1","Accept-Language":"en-US","X-Domain":"www.workbuddy.ai","X-No-Enterprise-Id":"1","X-Request-ID":$c.randomUUID().replace(/-/g,""),"X-Machine-ID":$d("wb-machine"),"X-Session-ID":$d("wb-session"),"X-Refresh-Token":$token},body:"{}"});if(!$res.ok)return null;let $payload=await $res.json(),$data=$payload?.data;return $payload?.code===0&&$data?.accessToken?{accessToken:$data.accessToken,refreshToken:$data.refreshToken||$token,expiresIn:$data.expiresIn}:null},$log)}'
_WB_TRANS_BODY_R1 = '&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(a).pathname){let $h=new Headers(b.headers||{}),$v="5.11.7",$w="2.176.0",$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,"X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main"};for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}'
_WB_TRANS_BODY_R2 = '&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(a).pathname){let $h=new Headers(b.headers||{}),$e=process.env,$v=($e["9R_WB_APP_VERSION"]||"").trim()||"5.12.5",$w=($e["9R_WB_CLI_VERSION"]||"").trim()||"2.181.0",$ua=($e["9R_WB_UA"]||"").trim(),$cr=require("node:crypto"),$tid=$cr.randomBytes(16).toString("hex"),$sid=$cr.randomBytes(8).toString("hex"),$pid=$cr.randomBytes(8).toString("hex"),$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,Accept:"application/json","X-Requested-With":"XMLHttpRequest","x-codebuddy-request":"1","X-Private-Data":"true","X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main",traceparent:`00-${$tid}-${$sid}-01`,b3:`${$tid}-${$sid}-1-${$pid}`,"X-B3-TraceId":$tid,"X-B3-ParentSpanId":$pid,"X-B3-SpanId":$sid,"X-B3-Sampled":"1","X-Trace-ID":$tid};$ua&&($o["User-Agent"]=$ua);for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}'
_WB_TRANS_BODY_R3 = '&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"&&"/v2/chat/completions"===new URL(a).pathname){let $h=new Headers(b.headers||{}),$e=process.env,$v=($e["9R_WB_APP_VERSION"]||"").trim()||"5.12.5",$w=($e["9R_WB_CLI_VERSION"]||"").trim()||"2.181.0",$ua=($e["9R_WB_UA"]||"").trim(),$cr=require("node:crypto"),$tid=$cr.randomBytes(16).toString("hex"),$sid=$cr.randomBytes(8).toString("hex"),$pid=$cr.randomBytes(8).toString("hex"),$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,Accept:"application/json","X-Requested-With":"XMLHttpRequest","x-codebuddy-request":"1","X-Private-Data":"true","X-Domain":"www.workbuddy.ai","X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main",traceparent:`00-${$tid}-${$sid}-01`,b3:`${$tid}-${$sid}-1-${$pid}`,"X-B3-TraceId":$tid,"X-B3-ParentSpanId":$pid,"X-B3-SpanId":$sid,"X-B3-Sampled":"1","X-Trace-ID":$tid};$ua&&($o["User-Agent"]=$ua);if(/^(1|true|yes|on)$/i.test(($e["9R_WB_DESKTOP_COMPAT"]||"").trim())){Object.assign($o,{"x-stainless-lang":"js","x-stainless-package-version":($e["9R_WB_SDK_VERSION"]||"").trim()||"7.2.0","x-stainless-os":"win32"===process.platform?"Windows":"darwin"===process.platform?"MacOS":"Linux","x-stainless-arch":process.arch,"x-stainless-runtime":"node","x-stainless-runtime-version":process.version,"x-stainless-retry-count":"0","X-Agent-Runtime":"local-agent",baggage:`buddyId=,buddyName=,codebuddy.session_id=${$h.get("x-conversation-id")||""},codebuddy.conversation_request_id=${$h.get("x-conversation-request-id")||""}`})}for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}'
_EMPTY_FALLBACK_R1 = '$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){let $meta=$error.match(/(?: \\[9r-status=(\\d{3})\\])?(?: \\[9r-code=([A-Za-z0-9_.:-]{1,128})\\])?$/),$http=Number($meta[1]);if($http>=400&&$http<=599)$status=$http;$providerCode=$meta[2];$failed=true;$why=$error.slice(8,$meta.index);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $failed?-1:$state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;'
_EMPTY_FALLBACK_R2 = '$terminal=false,$realFinish=false,$out=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){let $meta=$error.match(/(?: \\[9r-status=(\\d{3})\\])?(?: \\[9r-code=([A-Za-z0-9_.:-]{1,128})\\])?$/),$http=Number($meta[1]);if($http>=400&&$http<=599)$status=$http;$providerCode=$meta[2];$failed=true;$why=$error.slice(8,$meta.index);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($t||$u)$out=true;if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason))||Array.isArray($a.candidates)&&$a.candidates.length>0&&$a.candidates.every($cand=>$has($cand?.finishReason));if($finish){$terminal=true;$realFinish=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $failed?-1:$state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if(!$failed&&($need<=0||$cbytes>=$need?$state===1:($terminal||$r.done)&&($state===1||$soft)&&($out||$realFinish))){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done||$terminal){if(($state===1||$soft)&&!$failed&&!$out&&!$realFinish&&!$why)$why="ended after reasoning without output";break}'
_MIGRATIONS: list[tuple[str, str, str]] = [
    ("turn-window-auto-learn-save", _TW_SAVE_R1, r""";(()=>{try{if(!I||I.success||400!==I.status)return;let $raw=String(I.error||""),$m=$raw.toLowerCase();if(!($m.includes("session_turn_limit_exceeded")||/reached \d+ model turns/.test($m)||$m.includes("会话模型已回复")))return;let $u="";try{$u=new URL((b.providerSpecificData&&b.providerSpecificData.baseUrl)||"").origin}catch{return}if(!$u||!/^https?:\/\//.test($u)||"string"!=typeof A||!A.startsWith("openai-compatible-"))return;let $norm=$x=>{try{return new URL($x).origin}catch{return ""}};let $cur=(process.env["9R_TURN_WINDOW_ORIGINS"]||"").split(",").map(x=>x.trim()).filter(Boolean);if($cur.some(x=>x.charAt(0)==="-"&&$norm(x.slice(1))===$u))return;let $mm=$raw.match(/reached (\d+) model turns/i),$n=$mm?Number($mm[1])-1:NaN;let $by={};try{$by=JSON.parse(process.env["9R_TURN_WINDOW_BY_ORIGIN"]||"{}")||{}}catch{$by={}}if(!$by||"object"!=typeof $by||Array.isArray($by))$by={};let $ek=Object.keys($by).find(x=>$norm(x)===$u),$v=$ek?Number($by[$ek]):NaN;let $w=Number.isFinite($v)&&$v>1?$v:(Number(process.env["9R_XINGCHI_TURN_WINDOW"]||80)||80);if(!Number.isFinite($w)||$w>1e4)$w=80;let $learnN=Number.isFinite($n)&&$n>1&&$n<$w;let $fs=require("fs"),$d=(process.env.APPDATA||process.env.HOME||"")+"/9router-patch";try{$fs.mkdirSync($d,{recursive:!0})}catch{}let $f=$d+"/turn-window-origins.json",$data=null;try{if($fs.existsSync($f)){let $p=JSON.parse($fs.readFileSync($f,"utf8")||"null");$data=Array.isArray($p)?{origins:$p,turns:{}}:$p&&"object"==typeof $p?$p:null}}catch{return}$data=$data||{origins:[],turns:{}};if(!Array.isArray($data.origins))$data.origins=[];if(!$data.turns||"object"!=typeof $data.turns||Array.isArray($data.turns))$data.turns={};let $changed=false;if(!$data.origins.includes($u)){$data.origins=$data.origins.slice(-255).concat($u);$changed=true}if($learnN){let $tk=Object.keys($data.turns).find(x=>$norm(x)===$u)||$u;if($data.turns[$tk]!==$n){$data.turns[$tk]=$n;$changed=true}}if($changed){try{let $tmp=$f+"."+process.pid+".tmp";$fs.writeFileSync($tmp,JSON.stringify($data));$fs.renameSync($tmp,$f)}catch{return}}if(!$cur.includes($u))process.env["9R_TURN_WINDOW_ORIGINS"]=[...$cur,$u].join(",");if($learnN){$by[$ek||$u]=$n;try{process.env["9R_TURN_WINDOW_BY_ORIGIN"]=JSON.stringify($by)}catch{}}if($changed&&x.warn)x.warn("TURN-WINDOW",`learned ${$u} (session_turn_limit_exceeded)${$learnN?" window="+$n:""}; applies from the next request`)}catch{}})();"""),
    ("turn-window-auto-learn-load", _TW_LOAD_R1, r"""(()=>{try{if(globalThis.$9rTWLoaded)return;let $fs=require("fs"),$d=(process.env.APPDATA||process.env.HOME||"")+"/9router-patch",$f=$d+"/turn-window-origins.json";if(!$fs.existsSync($f)){globalThis.$9rTWLoaded=1;return}let $p=JSON.parse($fs.readFileSync($f,"utf8")||"null");let $l=Array.isArray($p)?$p:$p&&Array.isArray($p.origins)?$p.origins:[];let $t=!Array.isArray($p)&&$p&&$p.turns&&"object"==typeof $p.turns&&!Array.isArray($p.turns)?$p.turns:{};let $norm=$x=>{try{return new URL($x).origin}catch{return ""}};let $cur=(process.env["9R_TURN_WINDOW_ORIGINS"]||"").split(",").map(x=>x.trim()).filter(Boolean);let $off=$o=>$cur.some(x=>x.charAt(0)==="-"&&$norm(x.slice(1))===$o);let $ch=false;for(let $o of $l){if(typeof $o!=="string"||!/^https?:\/\//.test($o)||$cur.includes($o)||$off($o))continue;$cur.push($o);$ch=true}if($ch)process.env["9R_TURN_WINDOW_ORIGINS"]=$cur.join(",");let $by={};try{$by=JSON.parse(process.env["9R_TURN_WINDOW_BY_ORIGIN"]||"{}")||{}}catch{$by={}}if(!$by||"object"!=typeof $by||Array.isArray($by))$by={};let $bc=false;for(let $k of Object.keys($t)){let $v=Number($t[$k]);if(!Number.isFinite($v)||$v<=1||$v>1e4||$off($k))continue;if(Object.keys($by).some(x=>$norm(x)===$norm($k)))continue;$by[$k]=$v;$bc=true}if($bc)process.env["9R_TURN_WINDOW_BY_ORIGIN"]=JSON.stringify($by);globalThis.$9rTWLoaded=1}catch{}})();"""),
    ("sse-close-passthrough", _SSE_CLOSE_PS_R1, _SSE_CLOSE_PS_R2),
    ("empty-stream-fallback", _EMPTY_FALLBACK_R1, _EMPTY_FALLBACK_R2),
    ("workbuddy-conversation-headers", _WB_CONV_R1, _WB_CONV_R3),
    ("workbuddy-conversation-headers", _WB_CONV_R2, _WB_CONV_R3),
    ("workbuddy-quota-fetch-security", _WB_QUOTA_R1, _WB_QUOTA_R3),
    ("workbuddy-quota-fetch-security", _WB_QUOTA_R2, _WB_QUOTA_R3),
    ("workbuddy-refresh-fn", _WB_REFRESH_R1, _WB_REFRESH_R3),
    ("workbuddy-refresh-fn", _WB_REFRESH_R2, _WB_REFRESH_R3),
    ("transport-cli-ua-for-blocking-origins", "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R1, "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
    ("transport-cli-ua-for-blocking-origins", "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R2, "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
    ("transport-cli-ua-legacy-copy", "if(!c?.vercelRelayUrl" + _WB_TRANS_BODY_R1, "if(!h?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
    ("transport-cli-ua-legacy-copy", "if(!h?.vercelRelayUrl" + _WB_TRANS_BODY_R2, "if(!h?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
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
