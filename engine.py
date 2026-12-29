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
    texts = {f.relative_to(b).as_posix(): _read(f) for f in _js_files(b)}
    out = []
    for p in sorted(patches, key=lambda x: x.order):
        applied, clean = [], []
        for rel, t in texts.items():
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
# workbuddy-tool-choice-string r2 (2026-12-28): also drop reasoning_effort "disabled" (Codex
# reasoning effort "persistent" maps to wire "disabled"; WorkBuddy 400 code 11133).
# Whole-payload pair: the r1 fragment is the patch's `find` anchor, so a fragment-level
# migration would rewrite a pristine build's anchor and leave apply with a dead anchor.
_WB_TOOL_EFFORT_NEW = 'let f=e.reasoning_effort;"none"===f||"off"===f||"disabled"===f?delete e.reasoning_effort:f&&(e.reasoning_summary="auto");'
_WB_TOOL_EFFORT_OLD = 'let f=e.reasoning_effort;"none"===f||"off"===f?delete e.reasoning_effort:f&&(e.reasoning_summary="auto");'
_WB_TOOL_R1 = r'''e.stream=!0;if("workbuddy"===this.provider&&e.tool_choice&&"object"==typeof e.tool_choice&&!Array.isArray(e.tool_choice)){let $9rTC=e.tool_choice.type;$9rTC="none"===$9rTC?"none":"auto"===$9rTC?"auto":"required",e.tool_choice=$9rTC}let f=e.reasoning_effort;"none"===f||"off"===f?delete e.reasoning_effort:f&&(e.reasoning_summary="auto");if("workbuddy"===this.provider){if(Array.isArray(e.messages)){let $wbFlag=/you are claude code|claude.?code.+official.+cli|anthropic.+official.+cli|anxthxropic.+official.+cli|you are (?:cursor|windsurf|cline|aider|continue|copilot|cody|zcode)|you are an? (?:ai )?(?:coding |code )?agent|cc_entrypoint\s*=\s*(?:cli|vscode|jetbrains|gui)|claude.?code.+issues|give feedback.+claude.?code|you are .{0,30}(?:powerful )?ai agent|orchestration capabilities|OhMyOpenCode|<agent-identity>|<Role>|<Behavior_Instructions>/i,$wbText=$m=>typeof $m?.content==="string"?$m.content:Array.isArray($m?.content)?$m.content.map($p=>typeof $p?.text==="string"?$p.text:"").join("\n"):"",$wbMoved=[];e.messages=e.messages.map($m=>{if(!$m||"object"!=typeof $m)return $m;let $x=$m.role==="developer"?{...$m,role:"system"}:$m;return $x.role==="user"&&typeof $x.content==="string"?{...$x,content:[{type:"text",text:$x.content}]}:$x});for(let $m of e.messages){if($m?.role!=="system")continue;let $t=$wbText($m);$t&&$wbFlag.test($t)&&($wbMoved.push($t),$m.content="You are a helpful assistant.")}if(e.messages[0]?.role!=="system")e.messages.unshift({role:"system",content:"You are a helpful assistant."});if($wbMoved.length)e.messages.splice(1,0,{role:"user",content:[{type:"text",text:$wbMoved.join("\n\n")}]})}return e}'''
_WB_TOOL_R2 = r'''e.stream=!0;if("workbuddy"===this.provider&&e.tool_choice&&"object"==typeof e.tool_choice&&!Array.isArray(e.tool_choice)){let $9rTC=e.tool_choice.type;$9rTC="none"===$9rTC?"none":"auto"===$9rTC?"auto":"required",e.tool_choice=$9rTC}let f=e.reasoning_effort;"none"===f||"off"===f||"disabled"===f?delete e.reasoning_effort:f&&(e.reasoning_summary="auto");if("workbuddy"===this.provider){if(Array.isArray(e.messages)){let $wbFlag=/you are claude code|claude.?code.+official.+cli|anthropic.+official.+cli|anxthxropic.+official.+cli|you are (?:cursor|windsurf|cline|aider|continue|copilot|cody|zcode)|you are an? (?:ai )?(?:coding |code )?agent|cc_entrypoint\s*=\s*(?:cli|vscode|jetbrains|gui)|claude.?code.+issues|give feedback.+claude.?code|you are .{0,30}(?:powerful )?ai agent|orchestration capabilities|OhMyOpenCode|<agent-identity>|<Role>|<Behavior_Instructions>/i,$wbText=$m=>typeof $m?.content==="string"?$m.content:Array.isArray($m?.content)?$m.content.map($p=>typeof $p?.text==="string"?$p.text:"").join("\n"):"",$wbMoved=[];e.messages=e.messages.map($m=>{if(!$m||"object"!=typeof $m)return $m;let $x=$m.role==="developer"?{...$m,role:"system"}:$m;return $x.role==="user"&&typeof $x.content==="string"?{...$x,content:[{type:"text",text:$x.content}]}:$x});for(let $m of e.messages){if($m?.role!=="system")continue;let $t=$wbText($m);$t&&$wbFlag.test($t)&&($wbMoved.push($t),$m.content="You are a helpful assistant.")}if(e.messages[0]?.role!=="system")e.messages.unshift({role:"system",content:"You are a helpful assistant."});if($wbMoved.length)e.messages.splice(1,0,{role:"user",content:[{type:"text",text:$wbMoved.join("\n\n")}]})}return e}'''
_EMPTY_FALLBACK_R1 = '$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){let $meta=$error.match(/(?: \\[9r-status=(\\d{3})\\])?(?: \\[9r-code=([A-Za-z0-9_.:-]{1,128})\\])?$/),$http=Number($meta[1]);if($http>=400&&$http<=599)$status=$http;$providerCode=$meta[2];$failed=true;$why=$error.slice(8,$meta.index);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $failed?-1:$state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;'
_EMPTY_FALLBACK_R2 = '$terminal=false,$realFinish=false,$out=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){let $meta=$error.match(/(?: \\[9r-status=(\\d{3})\\])?(?: \\[9r-code=([A-Za-z0-9_.:-]{1,128})\\])?$/),$http=Number($meta[1]);if($http>=400&&$http<=599)$status=$http;$providerCode=$meta[2];$failed=true;$why=$error.slice(8,$meta.index);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($t||$u)$out=true;if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason))||Array.isArray($a.candidates)&&$a.candidates.length>0&&$a.candidates.every($cand=>$has($cand?.finishReason));if($finish){$terminal=true;$realFinish=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $failed?-1:$state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if(!$failed&&($need<=0||$cbytes>=$need?$state===1:($terminal||$r.done)&&($state===1||$soft)&&($out||$realFinish))){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done||$terminal){if(($state===1||$soft)&&!$failed&&!$out&&!$realFinish&&!$why)$why="ended after reasoning without output";break}'

# The 0.6.5 peek revisions share the same tail. Rewrite the long fragment before its siblings.
_EMPTY_FALLBACK_R3 = _EMPTY_FALLBACK_R2.replace(
    'if($u)$mark("TOOL");let $finish=',
    'if($u)$mark("TOOL");if($opt.responses&&!$committed&&!$out&&($type==="response.incomplete"&&$a.response?.incomplete_details?.reason==="max_output_tokens"||$type==="message_delta"&&$d.stop_reason==="max_tokens"||Array.isArray($a.choices)&&$a.choices.some($c=>$c?.finish_reason==="length"))){$code="9R_UPSTREAM_INCOMPLETE";$why="incomplete: response.incomplete (max_output_tokens)";$failed=true;return -1}let $finish=',
)
_EMPTY_FALLBACK_R4 = _EMPTY_FALLBACK_R3.replace(
    'let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});',
    'let $err=Object.assign(Error(`stream idle timeout: no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",name:"ModelStreamIdleTimeoutError",stack:""});try{let $raw=process.env["9R_STALL_COOLDOWN_MS"],$ttl=$raw===undefined||$raw===""?120000:Number($raw);if(!Number.isFinite($ttl)||$ttl<0)$ttl=120000;if($ttl>2147483647)$ttl=2147483647;if($ttl>0)$opt.onStall?.($opt.model,$ttl)}catch{}',
)
# r5 (2026-12-26): a whitespace-only 9R_STALL_COOLDOWN_MS falls back to the default like the other
# knobs; r4 (applied to the installed build on 2026-12-25) read it as 0 and silently disabled the lock.
_EMPTY_FALLBACK_R5 = _EMPTY_FALLBACK_R4.replace('$raw===""?120000', '$raw.trim()===""?120000')
assert _EMPTY_FALLBACK_R5 != _EMPTY_FALLBACK_R4
# r6 (2026-12-26): the two pre-commit exits (a stall inside the commit window, the first-content
# timeout) returned 504 without onStall, so the next request of the session went to the same stalled
# upstream again. $lock applies the same 9R_STALL_COOLDOWN_MS lock as the post-commit watchdog.
_EMPTY_FALLBACK_LOCK = 'let $lock=()=>{try{let $raw=process.env["9R_STALL_COOLDOWN_MS"],$ttl=$raw===undefined||$raw.trim()===""?120000:Number($raw);if(!Number.isFinite($ttl)||$ttl<0)$ttl=120000;if($ttl>2147483647)$ttl=2147483647;if($ttl>0)$opt.onStall?.($opt.model,$ttl)}catch{}};'
_EMPTY_FALLBACK_R6 = (_EMPTY_FALLBACK_R5
                      .replace('$has=$v=>typeof $v==="string"&&$v.length>0;', '$has=$v=>typeof $v==="string"&&$v.length>0;let $lock=()=>{try{let $raw=process.env["9R_STALL_COOLDOWN_MS"],$ttl=$raw===undefined||$raw.trim()===""?120000:Number($raw);if(!Number.isFinite($ttl)||$ttl<0)$ttl=120000;if($ttl>2147483647)$ttl=2147483647;if($ttl>0)$opt.onStall?.($opt.model,$ttl)}catch{}};')
                      .replace('if($stall){$status=504;', 'if($stall){$lock();$status=504;')
                      .replace('if($timed){$status=504;', 'if($timed){$lock();$status=504;'))
assert _EMPTY_FALLBACK_R6 != _EMPTY_FALLBACK_R5 and _EMPTY_FALLBACK_R6.count('$lock();') == 2
# The tail after the peek: a Model Guard code seen by $pk (a late rejection arriving as an in-band
# error) is reported as a local failure. The wrapper then skips the same-account retry, and
# handleSingleModel returns it before vk: no account lock, no rotation, the combo narrows to the
# same model elsewhere.
_EMPTY_TAIL_R5 = ':" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:'
_EMPTY_TAIL_R6 = ':" (no content)");let $guard=$providerCode==="MODEL_MISMATCH"||$providerCode==="MODEL_UNVERIFIED";if($guard)$reason="model guard: "+$why;return{success:!1,status:$status,code:$code,error:$reason,...($guard?{$9rRequestFailure:!0}:{}),response:'
assert _EMPTY_TAIL_R5 not in _EMPTY_TAIL_R6 and _EMPTY_TAIL_R6.endswith(_EMPTY_TAIL_R5[-9:])# r3 (2026-12-26): dependentRequired maps property names to arrays of names; the walk dropped an
# entry whose key is a listed keyword (a property literally named `pattern`).
_STRIP_LITERALS_R2 = '"dependencies"]),$9vk=new Set(["default","examples","const","enum"]),$9w=$n=>{'
_STRIP_LITERALS_R3 = '"dependencies"]),$9vk=new Set(["default","examples","const","enum","dependentRequired"]),$9w=$n=>{'
# 2026-12-26: r1 of the Model Guard (one frame peeked with \\n\\n framing, strict on an unreadable
# config) and of the combo restriction (placed before onFailure, blind to late rejections) reached
# the installed build. Both payloads are rewritten whole: r1 is the exact text the catalogue carried.
_GUARD_R1 = "{\n const $base=bg,$fs=process.getBuiltinModule('fs'),$path=process.getBuiltinModule('path'),$dir=$path.join(process.env.APPDATA||process.getBuiltinModule('os').homedir(),'9router-patch');\n let $cfg={};try{$cfg=JSON.parse($fs.readFileSync($path.join($dir,'model-guard.json'),'utf8'))}catch($e){if($e.code!=='ENOENT')$cfg={mode:'strict',retry:false}}\n const $id=$x=>String($x||'').trim().toLowerCase().replace(/^models\\//,''),$want=$id(aE),$rules=$cfg.rules||{},$rule=$rules[aD+'/'+aE]||$rules[aD]||{},$mode=$cfg.mode==='off'?'off':$rule.mode||($want==='auto'?'monitor':$cfg.mode||'balanced');\n const $allowed=[$want,...($rule.aliases||$cfg.aliases||[]).map($id)],$blocked=($rule.blocked||$cfg.blocked||[]).map($id);\n const $match=($s,$pattern)=>{let $pieces=$pattern.split('*');if(!$s.startsWith($pieces[0]))return false;let $pos=$pieces[0].length;for(let $part of $pieces.slice(1,-1)){let $i=$s.indexOf($part,$pos);if($i<0)return false;$pos=$i+$part.length}return $pieces.length===1?$s===$pattern:$s.slice($pos).endsWith($pieces.at(-1))};\n const $log=($reason,$got)=>{const $clean=$s=>/^[a-z0-9._:/-]{1,100}$/i.test($s)&&!/^sk-/i.test($s)?$s:'?';console.warn('[MODEL-GUARD]',$clean(aD),$clean($want),$reason,$clean($got||'-'))};\n let $used=false;\n if($mode!=='off')bg=Object.create($base,{execute:{value:async $opt=>{\n const $signal=$opt.signal,$body=$opt.body,$safe=!$body?.background&&!$body?.conversation&&!$body?.previous_response_id&&!$body?.tools?.some?.($t=>!['function','custom'].includes($t?.type));\n let $copy;try{if($safe&&!$used&&$cfg.retry!==false)$copy=structuredClone($body)}catch{}\n for(let $attempt=0;;$attempt++){\n $signal?.throwIfAborted();const $out=await $base.execute($attempt?{...$opt,body:$copy}:$opt),$r=$out.response;\n if(!$r?.ok||!$r.body)return $out;\n let $seen=false,$reason='', $reported='';\n const $check=(...$values)=>{for(let $v of $values){if(typeof $v!=='string'||!$id($v))continue;let $name=$id($v);$seen=true;if(!$allowed.includes($name)||$blocked.some($p=>$match($name,$p))){$log('MODEL_MISMATCH',$name);if($mode!=='monitor')$reason='MODEL_MISMATCH'}}};\n const $inspect=$o=>$check($o?.model,$o?.modelVersion,$o?.message?.model,$o?.response?.model);\n const $missing=()=>{if(!$seen&&!$reason){$log('MODEL_UNVERIFIED','');if($mode==='strict')$reason='MODEL_UNVERIFIED'}};\n for(let $h of ['x-model','x-model-id','openai-model','x-upstream-model'])$check($r.headers.get($h));\n const $type=($r.headers.get('content-type')||'').toLowerCase();\n if(!$reason&&$type.includes('event-stream')){\n const $reader=$r.body.getReader(),$dec=new TextDecoder(),$enc=new TextEncoder();let $buf='', $done=false;\n const $next=async()=>{for(;;){let $sep=/\\r?\\n\\r?\\n/.exec($buf);if($sep||$done){if(!$buf)return null;let $end=$sep?$sep.index+$sep[0].length:$buf.length,$frame=$buf.slice(0,$end);$buf=$buf.slice($end);let $data=$frame.split(/\\r?\\n/).filter($l=>$l.startsWith('data:')).map($l=>$l.slice(5)).join('\\n');if($data.trim()){try{$inspect(JSON.parse($data))}catch{}$missing()}return $enc.encode($frame)}if($buf.length>1048576){$reader.cancel().catch(()=>{});throw Error('Model Guard: SSE frame too large')}let $part=await $reader.read();$done=$part.done;$buf+=$dec.decode($part.value,{stream:!$done})}};\n let $first=await $next();if(!$first)$missing();\n if(!$reason){let $stream=new ReadableStream({async pull($ctl){let $chunk=$first||await $next();$first=null;if($reason){$reader.cancel().catch(()=>{});$ctl.enqueue($enc.encode('event: error\\ndata: '+JSON.stringify({type:'error',error:{code:$reason,message:$reason}})+'\\n\\n'));$ctl.close()}else if($chunk)$ctl.enqueue($chunk);else $ctl.close()},cancel($why){return $reader.cancel($why)}});return {...$out,response:new Response($stream,$r)}}\n $reader.cancel().catch(()=>{});\n }else if(!$reason&&$type.includes('json')){let $json;try{$json=await $r.clone().json()}catch{}if($json?.error)return $out;for(let $obj of Array.isArray($json)?$json:[$json])$inspect($obj);$missing()}else $missing();\n if(!$reason)return $out;\n if(!$r.body.locked)$r.body.cancel().catch(()=>{});\n if($reason!=='MODEL_MISMATCH'||$used||!$copy)return {...$out,response:Object.assign(Response.json({error:{code:$reason,message:$reason}},{status:502}),{$9guard:aE})};\n $used=true;await new Promise($resolve=>{const $finish=()=>{clearTimeout($timer);$signal?.removeEventListener('abort',$finish);$resolve()},$timer=setTimeout($finish,1000);$signal?.addEventListener('abort',$finish,{once:true});if($signal?.aborted)$finish()});\n }\n }}});\n}/*end guard*/if(bl.vercelRelayUrl){let a=c?.connectionName"
_GUARD_R2 = r"""{ const $base=bg,$fs=process.getBuiltinModule('fs'),$path=process.getBuiltinModule('path'),$os=process.getBuiltinModule('os'),$dir=$path.join(process.env.APPDATA||$os.homedir(),'9router-patch'),$Over=Symbol('guard-over'); const $obj=$v=>Object($v)===$v&&!Array.isArray($v)?$v:{},$arr=$v=>Array.isArray($v)?$v:[],$modes=['off','monitor','balanced','strict']; const $note=$m=>{try{if(globalThis.$9rGuardNote===$m&&Date.now()-(globalThis.$9rGuardNoteAt||0)<6e4)return;globalThis.$9rGuardNote=$m;globalThis.$9rGuardNoteAt=Date.now()}catch{}console.warn('[MODEL-GUARD]','config',$m)}; let $cfg={}; try{$cfg=$obj(JSON.parse($fs.readFileSync($path.join($dir,'model-guard.json'),'utf8')))}catch($e){if($e?.code!=='ENOENT')$note('unreadable model-guard.json ('+($e?.code||$e?.name||'Error')+'), using defaults')} const $id=$x=>String($x??'').trim().toLowerCase().replace(/^models\//,''),$want=$id(aE),$rules=$obj($cfg.rules),$rule=$obj($rules[aD+'/'+aE]??$rules[aD]),$mode=$cfg.mode==='off'?'off':$modes.includes($rule.mode)?$rule.mode:$want==='auto'?'monitor':$modes.includes($cfg.mode)?$cfg.mode:'balanced'; const $norm=$cfg.normalize===!1?{date:!1,free:!1,prefix:!1}:$obj($cfg.normalize),$on=$k=>$norm[$k]!==!1,$canon=$s=>{if($on('date'))$s=$s.replace(/-\d{4}-\d{2}-\d{2}$/,'');if($on('free'))$s=$s.replace(/:free$/,'');return $s}; const $same=($a,$b)=>{let $x=$canon($a),$y=$canon($b);return $x===$y||$on('prefix')&&($x.endsWith('/'+$y)||$y.endsWith('/'+$x))}; const $ids=$v=>$arr($v).map($id).filter(Boolean),$alias=[...$ids($rule.aliases),...$ids($cfg.aliases)],$allowed=new Set([$want,...$alias.filter($x=>!$x.includes('*'))]),$globs=$alias.filter($x=>$x.includes('*')),$blocked=[...$ids($rule.blocked),...$ids($cfg.blocked)]; const $match=($s,$pattern)=>{let $pieces=$pattern.split('*');if(!$s.startsWith($pieces[0]))return!1;let $pos=$pieces[0].length;for(let $part of $pieces.slice(1,-1)){let $i=$s.indexOf($part,$pos);if($i<0)return!1;$pos=$i+$part.length}return $pieces.length===1?$s===$pattern:$s.slice($pos).endsWith($pieces.at(-1))}; const $log=($reason,$got)=>{const $clean=$s=>/^[a-z0-9._:/-]{1,100}$/i.test($s)&&!/^sk-/i.test($s)?$s:'?';console.warn('[MODEL-GUARD]',$clean(aD),$clean($want),$reason,$clean($got||'-'))}; let $used=!1; if($mode!=='off')bg=Object.create($base,{execute:{value:async $opt=>{ const $signal=$opt.signal,$body=$opt.body,$safe=!$body?.background&&!$body?.conversation&&!$body?.previous_response_id&&!$body?.tools?.some?.($t=>!['function','custom'].includes($t?.type)); let $copy;try{if($safe&&!$used&&$cfg.retry!==!1)$copy=structuredClone($body)}catch{}; const $num=($raw,$def)=>{let $n=$raw===undefined||$raw===''?$def:Number($raw);return!Number.isFinite($n)||$n<0||$n>2147483647?$def:$n}; const $peekMs=$num(process.env['9R_GUARD_PEEK_TIMEOUT_MS']??process.env['9R_FIRST_CONTENT_TIMEOUT_MS'],30000),$bodyMs=$num(process.env['9R_GUARD_BODY_TIMEOUT_MS']??process.env['9R_ATTEMPT_DEADLINE_MS'],240000); for(let $attempt=0;;$attempt++){ $signal?.throwIfAborted(); const $out=await $base.execute($attempt?{...$opt,body:$copy}:$opt),$r=$out.response; if(!$r?.ok||!$r.body)return $out; let $seen=!1,$named=0,$reason='', $noted=!1,$names=new Set(); const $check=(...$values)=>{for(let $v of $values){if(typeof $v!=='string')continue;let $name=$id($v);if(!$name)continue;$named++;if($names.has($name))continue;$names.add($name);$seen=!0;let $ok=[...$allowed].some($a=>$same($name,$a))||$globs.some($g=>$match($name,$g)||$match($canon($name),$g)),$deny=$blocked.some($p=>$p.includes('*')?$match($name,$p)||$match($canon($name),$p):$same($name,$p));if($ok&&!$deny)continue;$log('MODEL_MISMATCH',$name);if($mode!=='monitor')$reason='MODEL_MISMATCH'}}; const $fields=$o=>[$o?.model,$o?.modelVersion,$o?.model_version,$o?.message?.model,$o?.response?.model,$o?.response?.modelVersion,$o?.response?.model_version,$o?.candidates?.[0]?.modelVersion,$o?.candidates?.[0]?.model_version]; const $delta=$d=>$d&&typeof $d==='object'&&Object.keys($d).some($k=>$k!=='role'); const $record=$o=>{if(!$o||typeof $o!=='object')return 0;let $before=$named;$check(...$fields($o));if($named>$before)return 1;return Array.isArray($o.choices)&&$o.choices.some($c=>$delta($c?.delta)||$c?.message)||$delta($o.delta)||$o.content_block||$o.candidates||$o.item||/\.delta$/.test($o?.type||'')?2:0}; const $unverified=$why=>{if($seen||$reason||$noted)return;$noted=!0;$log('MODEL_UNVERIFIED',$why);if($mode==='strict')$reason='MODEL_UNVERIFIED'}; const $timeout=($kind,$ms)=>{const $code='9R_FIRST_CONTENT_TIMEOUT',$error='upstream '+$kind+' timeout after '+$ms+'ms',response=Object.assign(new Response(JSON.stringify({error:{code:$code,message:'[504]: '+$error}}),{status:504,headers:{'Content-Type':'application/json','Access-Control-Allow-Origin':'*'}}),{$9rFirstContent:$error});return{success:!1,status:504,code:$code,error:$error,response}}; const $headerOut=()=>$peekMs>0&&!!$signal?.aborted&&$signal.reason?.code==='9R_RESPONSE_HEADER_TIMEOUT'; const $type=($r.headers.get('content-type')||'').toLowerCase(); for(let $h of ['x-model','x-model-id','openai-model','x-upstream-model','x-served-model'])$check($r.headers.get($h)); let $pass=null,$fail=null; if(!$reason&&($type.includes('event-stream')||/ndjson|jsonl|json-seq|json-lines|x-json/.test($type)||!$type.includes('json'))){ const $ndjson=!$type.includes('event-stream'),$reader=$r.body.getReader(),$dec=new TextDecoder(),$enc=new TextEncoder(),$sep=/(?:\r\n|[\r\n])(?:\r\n|[\r\n])/,$eol=/\r\n|[\r\n]/; let $buf='',$done=!1,$replay=[],$size=0,$overflow=!1,$errored=!1,$timer=null; const $clock=$peekMs>0?new Promise($ok=>{$timer=setTimeout($ok,$peekMs)}):null; const $next=async()=>{for(;;){let $m=($ndjson?$eol:$sep).exec($buf);if($m){let $frame=$buf.slice(0,$m.index+$m[0].length);return $buf=$buf.slice($frame.length),$frame}if($done){if(!$buf)return null;let $f=$buf;return $buf='',$f}if($buf.length>1048576&&!$overflow)throw $Over;let $part=await $reader.read();$done=!!$part.done,$buf+=$dec.decode($part.value,{stream:!$done})}}; const $parse=$frame=>{let $text=$ndjson?$frame.trim().replace(/^data:\s?/,'').replace(/^\u001e/,''):$frame.split($eol).filter($l=>$l.startsWith('data:')).map($l=>$l.slice(5)).join('\n');if(!$text||($text=$text.trim())[0]!=='{'&&$text[0]!=='[')return null;try{return JSON.parse($text)}catch{return null}}; try{ for(;;){ let $frame=await($clock?Promise.race([$next(),$clock]):$next()); if($frame===undefined){clearTimeout($timer);try{$reader.cancel().catch(()=>{})}catch{}$log('MODEL_UNVERIFIED','PEEK_TIMEOUT');$fail=$timeout('first content',$peekMs);break} if($frame===null)break; $replay.push($frame),$size+=$frame.length; let $o=$parse($frame); if(!$o){if($frame.trim()&&($replay.length>=12||$size>32768)){$unverified('WINDOW');break}continue} if($o.error){$errored=!0;break} if($record($o))break; if($replay.length>=12||$size>32768){$unverified('WINDOW');break} } }catch($e){if($e===$Over){$overflow=!0;$unverified('FRAME_TOO_LARGE')}else if($headerOut()){$fail=$timeout('first content',$peekMs)}else throw $e} clearTimeout($timer); if($fail){}else if($reason){try{$reader.cancel().catch(()=>{})}catch{}}else{ if(!$errored)$unverified('NO_MODEL_ID'); if(!$reason)$pass=new ReadableStream({async pull($ctl){if($replay.length){$ctl.enqueue($enc.encode($replay.shift()));return}let $chunk=await $next();if(!$reason&&!$overflow&&$chunk){let $o=$parse($chunk);if($o&&!$o.error)$record($o)}if($reason){try{$reader.cancel().catch(()=>{})}catch{};$ctl.enqueue($enc.encode($ndjson?JSON.stringify({error:{type:'error',code:$reason,message:$reason}})+'\n':'event: error\ndata: '+JSON.stringify({type:'error',error:{code:$reason,message:$reason}})+'\n\n'));$ctl.close()}else $chunk?$ctl.enqueue($enc.encode($chunk)):$ctl.close()},cancel($why){return $reader.cancel($why)}})} }else if(!$reason){ let $text='',$d=new TextDecoder(),$slow=!1,$big=!1,$timer=null,$reader=null; const $clock=$bodyMs>0?new Promise($ok=>{$timer=setTimeout($ok,$bodyMs)}):null; try{for($reader=$r.clone().body.getReader();;){let $part=await($clock?Promise.race([$reader.read(),$clock]):$reader.read());if($part===undefined){$slow=!0;break}if($part.done)break;if($text.length>67108864){$big=!0;break}$text+=$d.decode($part.value,{stream:!0})}$text+=$d.decode()}catch($e){if(!($bodyMs>0&&!!$signal?.aborted&&$signal.reason?.code==='9R_RESPONSE_HEADER_TIMEOUT'))throw $e;$slow=!0} clearTimeout($timer); if($slow){try{$reader?.cancel().catch(()=>{})}catch{}try{if(!$r.body.locked)$r.body.cancel().catch(()=>{})}catch{}$log('MODEL_UNVERIFIED','BODY_TIMEOUT');$fail=$timeout('response body',$bodyMs)}else if($big){try{$reader?.cancel().catch(()=>{})}catch{}$unverified('BODY_TOO_LARGE')}else{ let $json;try{$json=JSON.parse($text)}catch{} if($json?.error)return $out; if($json&&typeof $json==='object')for(let $o of Array.isArray($json)?$json:[$json])$check(...$fields($o)); else for(let $line of $text.split(/\r?\n/)){let $s=$line.trim().replace(/^data:\s?/,'');if($s[0]==='{')try{$check(...$fields(JSON.parse($s)))}catch{}} $unverified('NO_MODEL_ID')}} if($fail)return $fail; if($pass)return{...$out,response:new Response($pass,$r)}; if(!$reason)return $out; try{if(!$r.body.locked)$r.body.cancel().catch(()=>{})}catch{}; if($reason!=='MODEL_MISMATCH'||$used||!$copy)return{...$out,response:Object.assign(Response.json({error:{code:$reason,message:$reason}},{status:502}),{$9guard:aE})}; $used=!0;await new Promise($resolve=>{const $finish=()=>{clearTimeout($timer);$signal?.removeEventListener('abort',$finish);$resolve()},$timer=setTimeout($finish,1000);$signal?.addEventListener('abort',$finish,{once:!0});if($signal?.aborted)$finish()}); } }}}); }/*end guard*/if(bl.vercelRelayUrl){let a=c?.connectionName"""
# r3 (2026-12-27): the guard only looks at the requested models listed in `models` (empty, missing or
# of the wrong shape = every model, as before). A request for a model outside the list skips the
# guard entirely. The installed build carries r2b: one fragment changes, over the same span.
_GUARD_SCOPE_OLD = " let $used=!1; if($mode!=='off')bg=Object.create($base,{execute:{value:async $opt=>{"
_GUARD_SCOPE_NEW = (" const $scope=$ids($cfg.models),$inScope=!$scope.length||$scope.some($p=>$p.includes('*')"
                    "?$match($want,$p)||$match($canon($want),$p):$same($want,$p));"
                    " let $used=!1; if($mode!=='off'&&$inScope)bg=Object.create($base,{execute:{value:async $opt=>{")
assert _GUARD_R2.count(_GUARD_SCOPE_OLD) == 1 and _GUARD_SCOPE_OLD not in _GUARD_SCOPE_NEW
_GUARD_R3 = _GUARD_R2.replace(_GUARD_SCOPE_OLD, _GUARD_SCOPE_NEW)
# r4 (2026-12-27): absent/invalid config leaves Model Guard off; enabling it requires an explicit mode.
_GUARD_MODE_OLD = "$modes.includes($cfg.mode)?$cfg.mode:'balanced';"
_GUARD_MODE_NEW = "$modes.includes($cfg.mode)?$cfg.mode:'off';"
assert _GUARD_R3.count(_GUARD_MODE_OLD) == 1 and _GUARD_MODE_OLD not in _GUARD_MODE_NEW
_GUARD_R4 = _GUARD_R3.replace(_GUARD_MODE_OLD, _GUARD_MODE_NEW)
# r1 (2026-12-26) anchored on the short statement `j?.(c);let l=k.statusText||"",m=null;` and put the
# hook in front of the error parse. The installed build therefore carries the hook followed by the
# whole pristine statement (that anchor plus the parse the chunk carries after it). The migration
# has to swallow the parse too: stopped after the anchor, the rewritten text keeps a second copy
# of the parse behind the new hook (found 2026-12-26 by comparing a migrated copy of the installed
# build with a fresh apply on the pristine package, byte for byte).
_GUARD_COMBO_HOOK_R1 = r"""if(k.$9guard){let $rest=J.slice(b+1).filter($x=>typeof $x.model==="string"&&$x.model.includes("/")&&$x.model.slice($x.model.indexOf("/")+1)===k.$9guard&&$x.model.split("/")[0]!==c.split("/")[0]);if(!$rest.length)return k;J.splice(b+1,J.length,...$rest);continue}"""
_GUARD_COMBO_PARSE = r"""try{let a=await k.clone().json();l=a?.error?.message||a?.error||a?.message||l,m=a?.retryAfter||null}catch{}"""
_GUARD_COMBO_R1 = _GUARD_COMBO_HOOK_R1 + 'j?.(c);let l=k.statusText||"",m=null;' + _GUARD_COMBO_PARSE
_GUARD_COMBO_R2 = r"""j?.(c);let l=k.statusText||"",m=null;try{let a=await k.clone().json();l=a?.error?.message||a?.error||a?.message||l,m=a?.retryAfter||null}catch{}if(k.$9guard||/MODEL_(?:MISMATCH|UNVERIFIED)\b/.test("string"==typeof l?l:JSON.stringify(l)||"")){let $g=k.$9guard||c.slice(c.indexOf("/")+1),$rest=J.slice(b+1).filter($x=>typeof $x.model==="string"&&$x.model.includes("/")&&$x.model.slice($x.model.indexOf("/")+1)===$g&&$x.model.split("/")[0]!==c.split("/")[0]);if(!$rest.length)return k;J.splice(b+1,J.length,...$rest);continue}"""
# model-guard-stop r1 (2026-12-26) only returned the guard's early 502. r2 also hands the guard's
# first-content timeout back as it is, so the wrapper returns it before vk: without that branch the
# timeout left the handler as a plain 504 Response and the wrapper locked the account (read from the
# patched 8895.js before any live request). The stalled model is locked like the watchdog does.
# The timeout branch comes first: the entry's old (find + r1 branch) must not be a prefix of its
# new, and its new must lie inside the payload — _migrate_texts fires only when both hold.
_GUARD_STOP_FIND = r"""),(0,p.A1)(r.gx.BAD_GATEWAY,b)}"""
_GUARD_STOP_R1 = r"""if(az?.$9guard){bh?.finish(!0);bk.handleComplete();return {success:false,status:502,response:az,$9rRequestFailure:true}}"""
_GUARD_STOP_HOOK = r"""if(az?.$9rFirstContent){bh?.finish(!0);bk.handleComplete();try{let $raw=process.env["9R_STALL_COOLDOWN_MS"],$ttl=$raw===undefined||$raw.trim()===""?120000:Number($raw);if(!Number.isFinite($ttl)||$ttl<0)$ttl=120000;if($ttl>2147483647)$ttl=2147483647;if($ttl>0&&Y&&"noauth"!==Y&&aE){let $db=require("../webpack-runtime.js")(89718);if($db?.updateProviderConnection){let $p={};$p["modelLock_"+aE]=new Date(Date.now()+$ttl).toISOString();Promise.resolve($db.updateProviderConnection(Y,$p)).catch(()=>{});try{S?.line?.(aH,"⚠",`STALL_LOCK ${aE} ${Math.round($ttl/1000)}s`)}catch{}}}}catch{}return{success:false,status:504,code:"9R_FIRST_CONTENT_TIMEOUT",error:az.$9rFirstContent,response:az}}"""
_GUARD_STOP_R2 = _GUARD_STOP_FIND + _GUARD_STOP_HOOK + _GUARD_STOP_R1
# 2026-12-27: the Codex UA number follows the latest stable @openai/codex (0.177.4 → 0.180.0). Only the
# literal changes inside each of the four UA statements, so old and new cover the same span.
_UA_CODEX_NUM = "0.180.0"      # latest stable @openai/codex on npm, 2026-12-27; the fallback of the r7 helper
_UA_CLI_NUM = "2.1.358"        # latest stable @anthropic-ai/claude-code on npm, 2026-12-27 (the machine had 2.1.288)
_UA_CODEX_R1 = "codex_cli_rs/0.177.4 (Windows 10.0.26300; x86_64) WindowsTerminal"
_UA_CODEX_R2 = "codex_cli_rs/" + _UA_CODEX_NUM + " (Windows 10.0.26300; x86_64) WindowsTerminal"
_UA_CLI_R1 = "claude-cli/2.1.288 (external, cli)"
_UA_CLI_R2 = "claude-cli/" + _UA_CLI_NUM + " (external, cli)"
# 2026-12-27 r6: every OpenAI route of the listed origins says Codex (Claude Code is refused there on
# OpenAI models, converted chat completions included); only the Messages path keeps claude-cli. The helper
# takes a third parameter and reads the path, so four fragments of it change, each over the same span.
_UA_R6_HEAD_OLD = "(globalThis.$9rUa??=($a,$b)=>{try{"
_UA_R6_HEAD_NEW = "(globalThis.$9rUa??=($a,$b,$z)=>{try{"
_UA_R6_PATH_OLD = r'$r=/\/responses(\/|$)/.test($u.pathname),$f=$t('
_UA_R6_PATH_NEW = r'$r=/\/responses(\/|$)/.test($u.pathname),$s=/\/messages(\/|$)/.test($u.pathname),$f=$t('
# r7 (2026-12-27): with a blank env override the two default numbers come from ua-versions.json, which
# the dashboard refreshes from the npm registry; the literals stay as the fallback. Only the two default
# definitions change, so a later version is a file write, not a catalogue edit. r8 defaults auto-fetch off:
# the router only reads stored versions when the file explicitly says auto=true. Old spans:
# - r5 helper (installed until r7, four fragments; brief tail): the r5 tail carries both literals.
# - r6 helper (2026-12-27, never installed): values fragment carries Codex 0.180.0 and claude-cli 2.1.288.
_UA_VALUES_R2_OLD = (',$k=$t($e["9R_UA_CODEX"])||"' + _UA_CODEX_R2 + '",$v=$t($e["9R_UA_CLI"])||"' + _UA_CLI_R1 + '";')
_UA_AUTO_R7_OLD = "$c.v=$j&&$j.auto===!1?[]:"
_UA_AUTO_R7_NEW = "$c.v=$j&&$j.auto!==!0?[]:"
_UA_VALUES_NEW = (
    r',$w=(globalThis.$9rUaV??=()=>{try{if(/^(0|false|no|off)$/i.test((process.env["9R_UA_AUTO"]||"").trim()))return[];'
    r'let $G=globalThis;if(!$G.$9rUaC)$G.$9rUaC={fs:process.getBuiltinModule("fs"),'
    r'p:(process.env.APPDATA||process.env.HOME||"")+"/9router-patch/ua-versions.json",m:0,s:-1,v:[]};'
    r'let $c=$G.$9rUaC,$st=$c.fs.statSync($c.p),$m=$st.mtimeMs,$n=$st.size;if($m!==$c.m||$n!==$c.s){'
    r'let $j=JSON.parse($c.fs.readFileSync($c.p,"utf8")),$ver=$x=>typeof $x==="string"&&/^(\d+\.\d+\.\d+)$/.test($x)?$x:"";'
    r'$c.v=$j&&$j.auto!==!0?[]:[$ver($j&&$j.codex),$ver($j&&$j.cli)],$c.m=$m,$c.s=$n}return $c.v}catch{return[]}})(),'
    r'$k=$t($e["9R_UA_CODEX"])||"codex_cli_rs/"+($w[0]||"' + _UA_CODEX_NUM +
    r'")+" (Windows 10.0.26300; x86_64) WindowsTerminal",'
    r'$v=$t($e["9R_UA_CLI"])||"claude-cli/"+($w[1]||"' + _UA_CLI_NUM + r'")+" (external, cli)";')
_UA_TAIL_NEW = (r',$p=!/^(0|false|no|off)$/i.test($t($e["9R_UA_RESPONSES_ALL"]))' + _UA_VALUES_NEW +
                r'return $t($c)||($r?(!$b&&$p||$g)&&$k:$g&&(($z||$s)?$v:$k))||""}catch{return""}}')
# r5 helper tail (the helper every build from 2026-12-13 until r7 carries): both numbers inline, the
# return expression reads $t($e[...]) directly. R1 is the Codex number of the installed build,
# R2 the number-only revision of 2026-12-27 that never reached an install.
_UA_R5_TAIL_R1 = (r',$p=!/^(0|false|no|off)$/i.test($t($e["9R_UA_RESPONSES_ALL"]));return $t($c)||($r?(!$b&&$p||$g)'
                  r'&&($t($e["9R_UA_CODEX"])||"' + _UA_CODEX_R1 + r'"):$g&&($t($e["9R_UA_CLI"])||"' + _UA_CLI_R1 + r'"))||""}catch{return""}}')
_UA_R5_TAIL_R2 = (r',$p=!/^(0|false|no|off)$/i.test($t($e["9R_UA_RESPONSES_ALL"]));return $t($c)||($r?(!$b&&$p||$g)'
                  r'&&($t($e["9R_UA_CODEX"])||"' + _UA_CODEX_R2 + r'"):$g&&($t($e["9R_UA_CLI"])||"' + _UA_CLI_R1 + r'"))||""}catch{return""}}')
_UA_R6_CALL_OLD = "})(new URL(c).origin,!0);if($u)for("
_UA_R6_CALL_NEW = "})(new URL(c).origin,!0,!0);if($u)for("
# 2026-12-29: r1 of precontent-retry-once drops only reasoning items with encrypted_content.
# r2 also strips encrypted_content parts inside content arrays (Codex agent_message items).
_PRE_STRIP_R1 = '$strip=$body=>{if(!Array.isArray($body?.input))return $body;let $out=[],$hit=false,$drop=false;for(let $item of $body.input){if($item?.type==="reasoning"){if($drop=typeof $item.encrypted_content==="string"&&!!$item.encrypted_content){$hit=true;continue}}else if($item?.type==="message"||$item?.type==="function_call_output")$drop=false;else if($drop&&$item?.type==="function_call")$item=(({id:$id,...$rest})=>$rest)($item);$out.push($item)}return $hit?{...$body,input:$out}:$body}'
_PRE_STRIP_R2 = '$strip=$body=>{if(!Array.isArray($body?.input))return $body;let $out=[],$hit=false,$drop=false;for(let $item of $body.input){if($item?.type==="reasoning"){if($drop=typeof $item.encrypted_content==="string"&&!!$item.encrypted_content){$hit=true;continue}}else if($item?.type==="message"||$item?.type==="function_call_output")$drop=false;else if($drop&&$item?.type==="function_call")$item=(({id:$id,...$rest})=>$rest)($item);if(Array.isArray($item?.content)){let $keep=$item.content.filter($p=>!($p&&($p.type==="encrypted_content"||typeof $p.encrypted_content==="string")));if($keep.length!==$item.content.length){$hit=true;if(!$keep.length)continue;$item={...$item,content:$keep}}}else if($item?.type!=="reasoning"&&typeof $item?.encrypted_content==="string"&&$item.encrypted_content){$hit=true;continue}$out.push($item)}return $hit?{...$body,input:$out}:$body}'
_MIGRATIONS: list[tuple[str, str, str]] = [
    ("turn-window-auto-learn-save", _TW_SAVE_R1, r""";(()=>{try{if(!I||I.success||400!==I.status)return;let $raw=String(I.error||""),$m=$raw.toLowerCase();if(!($m.includes("session_turn_limit_exceeded")||/reached \d+ model turns/.test($m)||$m.includes("会话模型已回复")))return;let $u="";try{$u=new URL((b.providerSpecificData&&b.providerSpecificData.baseUrl)||"").origin}catch{return}if(!$u||!/^https?:\/\//.test($u)||"string"!=typeof A||!A.startsWith("openai-compatible-"))return;let $norm=$x=>{try{return new URL($x).origin}catch{return ""}};let $cur=(process.env["9R_TURN_WINDOW_ORIGINS"]||"").split(",").map(x=>x.trim()).filter(Boolean);if($cur.some(x=>x.charAt(0)==="-"&&$norm(x.slice(1))===$u))return;let $mm=$raw.match(/reached (\d+) model turns/i),$n=$mm?Number($mm[1])-1:NaN;let $by={};try{$by=JSON.parse(process.env["9R_TURN_WINDOW_BY_ORIGIN"]||"{}")||{}}catch{$by={}}if(!$by||"object"!=typeof $by||Array.isArray($by))$by={};let $ek=Object.keys($by).find(x=>$norm(x)===$u),$v=$ek?Number($by[$ek]):NaN;let $w=Number.isFinite($v)&&$v>1?$v:(Number(process.env["9R_XINGCHI_TURN_WINDOW"]||80)||80);if(!Number.isFinite($w)||$w>1e4)$w=80;let $learnN=Number.isFinite($n)&&$n>1&&$n<$w;let $fs=require("fs"),$d=(process.env.APPDATA||process.env.HOME||"")+"/9router-patch";try{$fs.mkdirSync($d,{recursive:!0})}catch{}let $f=$d+"/turn-window-origins.json",$data=null;try{if($fs.existsSync($f)){let $p=JSON.parse($fs.readFileSync($f,"utf8")||"null");$data=Array.isArray($p)?{origins:$p,turns:{}}:$p&&"object"==typeof $p?$p:null}}catch{return}$data=$data||{origins:[],turns:{}};if(!Array.isArray($data.origins))$data.origins=[];if(!$data.turns||"object"!=typeof $data.turns||Array.isArray($data.turns))$data.turns={};let $changed=false;if(!$data.origins.includes($u)){$data.origins=$data.origins.slice(-255).concat($u);$changed=true}if($learnN){let $tk=Object.keys($data.turns).find(x=>$norm(x)===$u)||$u;if($data.turns[$tk]!==$n){$data.turns[$tk]=$n;$changed=true}}if($changed){try{let $tmp=$f+"."+process.pid+".tmp";$fs.writeFileSync($tmp,JSON.stringify($data));$fs.renameSync($tmp,$f)}catch{return}}if(!$cur.includes($u))process.env["9R_TURN_WINDOW_ORIGINS"]=[...$cur,$u].join(",");if($learnN){$by[$ek||$u]=$n;try{process.env["9R_TURN_WINDOW_BY_ORIGIN"]=JSON.stringify($by)}catch{}}if($changed&&x.warn)x.warn("TURN-WINDOW",`learned ${$u} (session_turn_limit_exceeded)${$learnN?" window="+$n:""}; applies from the next request`)}catch{}})();"""),
    ("turn-window-auto-learn-load", _TW_LOAD_R1, r"""(()=>{try{if(globalThis.$9rTWLoaded)return;let $fs=require("fs"),$d=(process.env.APPDATA||process.env.HOME||"")+"/9router-patch",$f=$d+"/turn-window-origins.json";if(!$fs.existsSync($f)){globalThis.$9rTWLoaded=1;return}let $p=JSON.parse($fs.readFileSync($f,"utf8")||"null");let $l=Array.isArray($p)?$p:$p&&Array.isArray($p.origins)?$p.origins:[];let $t=!Array.isArray($p)&&$p&&$p.turns&&"object"==typeof $p.turns&&!Array.isArray($p.turns)?$p.turns:{};let $norm=$x=>{try{return new URL($x).origin}catch{return ""}};let $cur=(process.env["9R_TURN_WINDOW_ORIGINS"]||"").split(",").map(x=>x.trim()).filter(Boolean);let $off=$o=>$cur.some(x=>x.charAt(0)==="-"&&$norm(x.slice(1))===$o);let $ch=false;for(let $o of $l){if(typeof $o!=="string"||!/^https?:\/\//.test($o)||$cur.includes($o)||$off($o))continue;$cur.push($o);$ch=true}if($ch)process.env["9R_TURN_WINDOW_ORIGINS"]=$cur.join(",");let $by={};try{$by=JSON.parse(process.env["9R_TURN_WINDOW_BY_ORIGIN"]||"{}")||{}}catch{$by={}}if(!$by||"object"!=typeof $by||Array.isArray($by))$by={};let $bc=false;for(let $k of Object.keys($t)){let $v=Number($t[$k]);if(!Number.isFinite($v)||$v<=1||$v>1e4||$off($k))continue;if(Object.keys($by).some(x=>$norm(x)===$norm($k)))continue;$by[$k]=$v;$bc=true}if($bc)process.env["9R_TURN_WINDOW_BY_ORIGIN"]=JSON.stringify($by);globalThis.$9rTWLoaded=1}catch{}})();"""),
    ("sse-close-passthrough", _SSE_CLOSE_PS_R1, _SSE_CLOSE_PS_R2),
    # r5 (2026-12-26) and the r5 tail reached the installed build before the review fixes of r6.
    ("empty-stream-fallback", _EMPTY_FALLBACK_R1, _EMPTY_FALLBACK_R6),
    ("empty-stream-fallback", _EMPTY_FALLBACK_R2, _EMPTY_FALLBACK_R6),
    ("empty-stream-fallback", _EMPTY_FALLBACK_R3, _EMPTY_FALLBACK_R6),
    ("empty-stream-fallback", _EMPTY_FALLBACK_R4, _EMPTY_FALLBACK_R6),
    ("empty-stream-fallback", _EMPTY_FALLBACK_R5, _EMPTY_FALLBACK_R6),
    ("empty-stream-fallback", _EMPTY_TAIL_R5, _EMPTY_TAIL_R6),
    ("empty-stream-fallback",
     'let $reason=$code==="invalid_encrypted_content"||',
     'let $reason=$code==="9R_UPSTREAM_INCOMPLETE"||$code==="invalid_encrypted_content"||'),
    ("empty-stream-fallback",
     'formatError:R,log:M,tag:L,started:y,provider:b,model:c})',
     'formatError:R,log:M,tag:L,started:y,provider:b,model:c,responses:s===d.h.OPENAI_RESPONSES,connectionId:z,onStall:($m,$t)=>{try{if(!z||"noauth"===z||!$m)return;let $db=require("../webpack-runtime.js")(89718);if(!$db?.updateProviderConnection)return;let $p={};$p["modelLock_"+$m]=new Date(Date.now()+$t).toISOString();Promise.resolve($db.updateProviderConnection(z,$p)).catch(()=>{});try{M?.line?.(L,"⚠",`STALL_LOCK ${$m} ${Math.round($t/1000)}s`)}catch{}}catch{}}})'),
    ("empty-stream-fallback",
     'formatError:R,log:M,tag:L,started:y,provider:b,model:c,responses:s===d.h.OPENAI_RESPONSES})',
     'formatError:R,log:M,tag:L,started:y,provider:b,model:c,responses:s===d.h.OPENAI_RESPONSES,connectionId:z,onStall:($m,$t)=>{try{if(!z||"noauth"===z||!$m)return;let $db=require("../webpack-runtime.js")(89718);if(!$db?.updateProviderConnection)return;let $p={};$p["modelLock_"+$m]=new Date(Date.now()+$t).toISOString();Promise.resolve($db.updateProviderConnection(z,$p)).catch(()=>{});try{M?.line?.(L,"⚠",`STALL_LOCK ${$m} ${Math.round($t/1000)}s`)}catch{}}catch{}}})'),
    ("responses-incomplete-as-error",
     'let $rs=d.response||{};b.finishReasonSent=!0;return(0,f.k)(',
     'let $rs=d.response||{};b.finishReasonSent=!0;if($rs.incomplete_details?.reason==="max_output_tokens"){let $u=$rs.usage,$chunk=(0,f.k)({id:b.chatId,created:b.created,model:b.model||k.rP},{},"length");b.finishReason="length";if($u&&"object"==typeof $u){let $in=$u.input_tokens??$u.prompt_tokens??0,$out=$u.output_tokens??$u.completion_tokens??0,$cached=$u.input_tokens_details?.cached_tokens??$u.prompt_tokens_details?.cached_tokens??0,$reason=$u.output_tokens_details?.reasoning_tokens??$u.completion_tokens_details?.reasoning_tokens;b.usage=(0,g.c)({promptTokens:$in,completionTokens:$out,totalTokens:$in+$out,cachedTokens:$cached});if(Number.isInteger($reason))b.usage.completion_tokens_details={reasoning_tokens:$reason}}if(b.usage)$chunk.usage=b.usage;return $chunk}return(0,f.k)('),
    ("workbuddy-chat-refresh",
     '"workbuddy"!==aD&&az.status===r.gx.FORBIDDEN',
     '"workbuddy"!==aD&&az.status===r.gx.FORBIDDEN&&(!aD?.startsWith("openai-compatible-")||c?.refreshToken)'),
    ("first-content-next-model",
     'if(I.success||I.status===504&&I.code==="9R_FIRST_CONTENT_TIMEOUT")return I.response;let J="claude"===A?(0,p.h_)(I.status,I.error,I.response?.headers):null;',
     'if(I.success||I.status===504&&I.code==="9R_FIRST_CONTENT_TIMEOUT"||I.status===502&&!/^(0|false|no|off)$/i.test(process.env["9R_HEADER_TIMEOUT_NEXT_MODEL"]||"")&&String(I.error?.message||I.error||"").includes("response header timeout after"))return I.response;let J="claude"===A?(0,p.h_)(I.status,I.error,I.response?.headers):null;'),
    # 2026-12-27 r2 of the account guard (on the installed build since 2.2.26): a request-scoped verdict —
    # the generic 4xx branch and a 400 content-blocked — goes back to the combo without locking the account;
    # 9R_REQUEST_SCOPED_NO_LOCK=0 restores the key rotation for the generic 4xx (content-blocked never locks).
    ("service-error-account-guard",
     'p=o?.backoffLevel||0,$9rDecision=(0,g.hk)(b,c,p,(0,j.rs)(d));if(!$9rDecision.shouldFallback)return $9rDecision;let q=function(a,b,c){',
     'p=o?.backoffLevel||0,$9rDecision=(0,g.hk)(b,c,p,(0,j.rs)(d));if(!$9rDecision.shouldFallback)return $9rDecision;if($9rDecision.requestScoped&&!/^(0|false|no|off)$/i.test(process.env["9R_REQUEST_SCOPED_NO_LOCK"]||"")||400===Number(b)&&/content[-_]blocked/i.test((()=>{try{return"string"==typeof c?c:JSON.stringify(c)}catch{return""}})()))return{...$9rDecision,shouldFallback:!1,cooldownMs:0,requestScoped:!0};let q=function(a,b,c){'),
    ("responses-incomplete-no-rotate",
     'if("9R_UPSTREAM_INCOMPLETE"===I.code)return I.response;',
     'if("9R_UPSTREAM_INCOMPLETE"===I.code||403===I.status&&("client_not_allowed"===I.code||(()=>{try{let $e=typeof I.error==="string"?JSON.parse(I.error.replace(/^\\[403\\]:\\s*/,"")):I.error;return ($e?.error?.code??$e?.code)==="client_not_allowed"}catch{return false}})()))return I.response;'),
    # 2026-12-28 r3 adds the request-scoped 403 subagent_disabled (Xingchi multi-agent spawn
    # refusal) to the no-lock/no-rotate early return. The span keeps old out of new: the clause
    # sits between r2's return and the antigravity branch.
    ("responses-incomplete-no-rotate",
     '"client_not_allowed"}catch{return false}})()))return I.response;if("antigravity"',
     '"client_not_allowed"}catch{return false}})()))return I.response;if(403===I.status&&"subagent_disabled"===(()=>{try{let $e=typeof I.error==="string"?JSON.parse(I.error.replace(/^\\[403\\]:\\s*/,"")):I.error;return $e?.error?.code??$e?.code??I.code}catch{return I.code}})())return I.response;if("antigravity"'),
    # 2026-12-25 r1 of responses-tool-schema-strip (applied to the installed build) recursed into
    # literal values: an object under default / examples / const / enum lost its "pattern" key.
    # The span starts at the end of the $9mk set so that old is not a substring of new.
    ("responses-tool-schema-strip",
     '"dependencies"]),$9w=$n=>{',
     _STRIP_LITERALS_R3),
    ("responses-tool-schema-strip",
     'if($9k.has($j)){$c=1;continue}if($9mk.has($j)&&',
     'if($9k.has($j)){$c=1;continue}if($9vk.has($j)){$r[$j]=$v;continue}if($9mk.has($j)&&'),
    # r3 keeps dependentRequired entries; the span starts at the end of the literal set so that old
    # is not a substring of new.
    ("responses-tool-schema-strip",
     '"enum"]),$9w=$n=>{',
     '"enum","dependentRequired"]),$9w=$n=>{'),
    ("workbuddy-conversation-headers", _WB_CONV_R1, _WB_CONV_R3),
    ("workbuddy-conversation-headers", _WB_CONV_R2, _WB_CONV_R3),
    ("workbuddy-quota-fetch-security", _WB_QUOTA_R1, _WB_QUOTA_R3),
    ("workbuddy-quota-fetch-security", _WB_QUOTA_R2, _WB_QUOTA_R3),
    ("workbuddy-refresh-fn", _WB_REFRESH_R1, _WB_REFRESH_R3),
    ("workbuddy-refresh-fn", _WB_REFRESH_R2, _WB_REFRESH_R3),
    ("workbuddy-tool-choice-string", _WB_TOOL_R1, _WB_TOOL_R2),
    # 2026-12-28 r2: Codex effort "persistent" -> wire "disabled"; WorkBuddy rejected the body with
    # 400 code 11133 (invalid_parameter_value). The installed build carries the r1 condition.
    ("transport-cli-ua-for-blocking-origins", "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R1, "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
    ("transport-cli-ua-for-blocking-origins", "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R2, "if(!i?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
    ("transport-cli-ua-legacy-copy", "if(!c?.vercelRelayUrl" + _WB_TRANS_BODY_R1, "if(!h?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
    ("transport-cli-ua-legacy-copy", "if(!h?.vercelRelayUrl" + _WB_TRANS_BODY_R2, "if(!h?.vercelRelayUrl" + _WB_TRANS_BODY_R3),
    ("model-guard", _GUARD_R1, _GUARD_R4),
    # r2b (on the installed build since 2026-12-26) -> r3/r4: the scope gate then the off-by-default mode
    ("model-guard", _GUARD_SCOPE_OLD, _GUARD_SCOPE_NEW),
    ("model-guard", _GUARD_MODE_OLD, _GUARD_MODE_NEW),
    ("model-guard-combo", _GUARD_COMBO_R1, _GUARD_COMBO_R2),
    ("model-guard-stop", _GUARD_STOP_FIND + _GUARD_STOP_R1, _GUARD_STOP_R2),
    # the UA statements last: four fragments of the r5 helper — parameter list, path test, tail, the
    # Messages executor's call. Tail first (r5 -> r7 full), then the r6 values fragment; each entry
    # reaches every copy of the helper in every file.
    ("openai-compatible-agentrouter-ua-executor", _UA_R6_HEAD_OLD, _UA_R6_HEAD_NEW),
    ("transport-cli-ua-for-blocking-origins", _UA_R6_PATH_OLD, _UA_R6_PATH_NEW),
    ("transport-cli-ua-legacy-copy", _UA_R5_TAIL_R1, _UA_TAIL_NEW),
    ("transport-cli-ua-legacy-copy", _UA_R5_TAIL_R2, _UA_TAIL_NEW),
    ("transport-cli-ua-legacy-copy", _UA_VALUES_R2_OLD, _UA_VALUES_NEW),
    ("transport-cli-ua-legacy-copy", _UA_AUTO_R7_OLD, _UA_AUTO_R7_NEW),
    ("anthropic-compatible-xingchi-ua-executor", _UA_R6_CALL_OLD, _UA_R6_CALL_NEW),
    ("precontent-retry-once", _PRE_STRIP_R1, _PRE_STRIP_R2),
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
