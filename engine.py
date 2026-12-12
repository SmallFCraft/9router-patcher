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
# ponytail: flat list checked on every apply; move to a versioned table past a handful.
_MIGRATIONS: list[tuple[str, str, str]] = [
    ('empty-stream-fallback',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$terminal=false,$committed=false,$seen=new Set,$wake;if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");if($t||$h||$u)return 1;return ["message_stop","response.completed","response.done","response.incomplete"].includes($type)?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if(!$state)$state=$next;if($next<0){$terminal=true;break}}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||30000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=30000;let $client=$opt.controller?.clientSignal,$remaining=$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$watch=!$terminal&&$limit>0&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($watch)$remaining=$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;if($size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();$rd.releaseLock?.();throw $error}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,formatError:P,log:L,tag:K,started:y,provider:b,model:c})',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$providerCode,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;if(!$soft&&$size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();if(!$signal?.aborted||!$opt.controller?.clientSignal||$opt.controller.clientSignal.aborted){$rd.releaseLock?.();throw $error}$failed=true;$why="upstream connection lost"}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();if($providerCode==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test($why))$code="invalid_encrypted_content";$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,formatError:P,log:L,tag:K,started:y,provider:b,model:c})'),
    ('precontent-retry-once',
     'u=await(async()=>{if(d?.signal?.aborted)return{success:!1,response:new Response(null,{status:499})};let $start=Date.now(),$reject=$r=>!$r.success&&[400,422,502,503,504].includes($r.status)&&($r.code==="invalid_encrypted_content"||/\\binvalid_encrypted_content\\b|\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test(String($r.error||""))),$strip=$body=>{if(!Array.isArray($body?.input))return $body;let $out=[],$hit=false,$drop=false;for(let $item of $body.input){if($item?.type==="reasoning"){if($drop=typeof $item.encrypted_content==="string"&&!!$item.encrypted_content){$hit=true;continue}}else if($item?.type==="message"||$item?.type==="function_call_output")$drop=false;else if($drop&&$item?.type==="function_call")$item=(({id:$id,...$rest})=>$rest)($item);$out.push($item)}return $hit?{...$body,input:$out}:$body},$run=async($body=a)=>(0,j.wk)({body:{...structuredClone($body),model:`${B}/${C}`},modelInfo:{provider:B,model:C},credentials:i,log:v,clientRawRequest:c,clientSignal:d?.signal,connectionId:b.connectionId,userAgent:E,apiKey:e,ccFilterNaming:!!p.ccFilterNaming,rtkEnabled:!!p.rtkEnabled,headroomEnabled:!!p.headroomEnabled,headroomUrl:p.headroomUrl||k.ag,headroomCompressUserMessages:!!p.headroomCompressUserMessages,headroomTimeoutMs:p.headroomTimeoutMs,cavemanEnabled:!!p.cavemanEnabled,cavemanLevel:p.cavemanLevel||"full",ponytailEnabled:!!p.ponytailEnabled,ponytailLevel:p.ponytailLevel||"full",customPromptEnabled:!!p.customPromptEnabled,customPrompt:p.customPrompt||"",reaAllowEnabled:!!p.reaAllowEnabled,pxpipeEnabled:!!p.pxpipeEnabled,pxpipeMinChars:p.pxpipeMinChars,pxpipeTimeoutMs:p.pxpipeTimeoutMs,pxpipeTransform:p.pxpipeEnabled?await (0,l.RG)():null,onPxpipeEvent:m.T0,providerThinking:q,providerOverrides:(p.providerOverrides||{})[B]||null,sourceFormatOverride:d?.url?(0,t.t)(new URL(d.url).pathname,a):null,onCredentialsRefreshed:async a=>{await (0,w.vN)(b.connectionId,{...a,existingProviderSpecificData:b.providerSpecificData,testStatus:"active"})},onRequestSuccess:async()=>{await (0,f.Pt)(b.connectionId,b,C),(0,g.vO)(b.connectionId,C)}}),$result=await $run(),$error=String($result.error||""),$rejected=$reject($result),$body=$rejected?$strip(a):a;if(!$result.success&&!d?.signal?.aborted&&Date.now()-$start<30000&&($rejected?$body!==a:([502,503,504].includes($result.status)&&/^upstream (?:empty stream|stream failed|non-sse)/i.test($error)&&!/rate.?limit|quota|authenticat|unauthorized|forbidden|invalid.?api.?key|payment/i.test($error)))){$result.response?.body?.cancel().catch(()=>{});v.info("RETRY",`Pre-content ${$result.status}; retrying once in 1000ms`);await new Promise($resolve=>{let $signal=d?.signal,$timer;let $done=()=>{clearTimeout($timer);$signal?.removeEventListener("abort",$done);$resolve()};$timer=setTimeout($done,1000);$signal?.addEventListener("abort",$done,{once:!0});$signal?.aborted&&$done()});if(!d?.signal?.aborted)$result=await $run($body)}return $reject($result)?{...$result,$9rRequestFailure:!0}:$result})();if(d?.signal?.aborted)return new Response(null,{status:499});if(u.$9rRequestFailure)return u.response;',
     'u=await(async()=>{if(d?.signal?.aborted)return{success:!1,response:new Response(null,{status:499})};let $start=Date.now(),$reject=$r=>!$r.success&&[400,422,502,503,504].includes($r.status)&&($r.code==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test(String($r.error||""))),$strip=$body=>{if(!Array.isArray($body?.input))return $body;let $out=[],$hit=false,$drop=false;for(let $item of $body.input){if($item?.type==="reasoning"){if($drop=typeof $item.encrypted_content==="string"&&!!$item.encrypted_content){$hit=true;continue}}else if($item?.type==="message"||$item?.type==="function_call_output")$drop=false;else if($drop&&$item?.type==="function_call")$item=(({id:$id,...$rest})=>$rest)($item);$out.push($item)}return $hit?{...$body,input:$out}:$body},$run=async($body=a)=>(0,j.wk)({body:{...structuredClone($body),model:`${B}/${C}`},modelInfo:{provider:B,model:C},credentials:i,log:v,clientRawRequest:c,clientSignal:d?.signal,connectionId:b.connectionId,userAgent:E,apiKey:e,ccFilterNaming:!!p.ccFilterNaming,rtkEnabled:!!p.rtkEnabled,headroomEnabled:!!p.headroomEnabled,headroomUrl:p.headroomUrl||k.ag,headroomCompressUserMessages:!!p.headroomCompressUserMessages,headroomTimeoutMs:p.headroomTimeoutMs,cavemanEnabled:!!p.cavemanEnabled,cavemanLevel:p.cavemanLevel||"full",ponytailEnabled:!!p.ponytailEnabled,ponytailLevel:p.ponytailLevel||"full",customPromptEnabled:!!p.customPromptEnabled,customPrompt:p.customPrompt||"",reaAllowEnabled:!!p.reaAllowEnabled,pxpipeEnabled:!!p.pxpipeEnabled,pxpipeMinChars:p.pxpipeMinChars,pxpipeTimeoutMs:p.pxpipeTimeoutMs,pxpipeTransform:p.pxpipeEnabled?await (0,l.RG)():null,onPxpipeEvent:m.T0,providerThinking:q,providerOverrides:(p.providerOverrides||{})[B]||null,sourceFormatOverride:d?.url?(0,t.t)(new URL(d.url).pathname,a):null,onCredentialsRefreshed:async a=>{await (0,w.vN)(b.connectionId,{...a,existingProviderSpecificData:b.providerSpecificData,testStatus:"active"})},onRequestSuccess:async()=>{await (0,f.Pt)(b.connectionId,b,C),(0,g.vO)(b.connectionId,C)}}),$result=await $run(),$error=String($result.error||""),$rejected=$reject($result),$body=$rejected?$strip(a):a;if(!$result.success&&!d?.signal?.aborted&&Date.now()-$start<30000&&($rejected?$body!==a:([502,503,504].includes($result.status)&&/^upstream (?:empty stream|stream failed|non-sse)/i.test($error)&&!/rate.?limit|quota|authenticat|unauthorized|forbidden|invalid.?api.?key|payment/i.test($error)))){$result.response?.body?.cancel().catch(()=>{});v.info("RETRY",`Pre-content ${$result.status}; retrying once in 1000ms`);await new Promise($resolve=>{let $signal=d?.signal,$timer;let $done=()=>{clearTimeout($timer);$signal?.removeEventListener("abort",$done);$resolve()};$timer=setTimeout($done,1000);$signal?.addEventListener("abort",$done,{once:!0});$signal?.aborted&&$done()});if(!d?.signal?.aborted)$result=await $run($body)}return $reject($result)?{...$result,$9rRequestFailure:!0}:$result})();if(d?.signal?.aborted)return new Response(null,{status:499});if(u.$9rRequestFailure)return u.response;'),
    ('precontent-retry-once',
     'u=await(async()=>{if(d?.signal?.aborted)return{success:!1,response:new Response(null,{status:499})};let $start=Date.now(),$run=async()=>(0,j.wk)({body:{...structuredClone(a),model:`${B}/${C}`},modelInfo:{provider:B,model:C},credentials:i,log:v,clientRawRequest:c,clientSignal:d?.signal,connectionId:b.connectionId,userAgent:E,apiKey:e,ccFilterNaming:!!p.ccFilterNaming,rtkEnabled:!!p.rtkEnabled,headroomEnabled:!!p.headroomEnabled,headroomUrl:p.headroomUrl||k.ag,headroomCompressUserMessages:!!p.headroomCompressUserMessages,headroomTimeoutMs:p.headroomTimeoutMs,cavemanEnabled:!!p.cavemanEnabled,cavemanLevel:p.cavemanLevel||"full",ponytailEnabled:!!p.ponytailEnabled,ponytailLevel:p.ponytailLevel||"full",customPromptEnabled:!!p.customPromptEnabled,customPrompt:p.customPrompt||"",reaAllowEnabled:!!p.reaAllowEnabled,pxpipeEnabled:!!p.pxpipeEnabled,pxpipeMinChars:p.pxpipeMinChars,pxpipeTimeoutMs:p.pxpipeTimeoutMs,pxpipeTransform:p.pxpipeEnabled?await (0,l.RG)():null,onPxpipeEvent:m.T0,providerThinking:q,providerOverrides:(p.providerOverrides||{})[B]||null,sourceFormatOverride:d?.url?(0,t.t)(new URL(d.url).pathname,a):null,onCredentialsRefreshed:async a=>{await (0,w.vN)(b.connectionId,{...a,existingProviderSpecificData:b.providerSpecificData,testStatus:"active"})},onRequestSuccess:async()=>{await (0,f.Pt)(b.connectionId,b,C),(0,g.vO)(b.connectionId,C)}}),$result=await $run();if(!$result.success&&[502,503,504].includes($result.status)&&Date.now()-$start<30000&&/^upstream (?:empty stream|stream failed|non-sse)/i.test(String($result.error||""))&&!/rate.?limit|quota|authenticat|unauthorized|forbidden|invalid.?api.?key|payment/i.test(String($result.error||""))&&!d?.signal?.aborted){$result.response?.body?.cancel().catch(()=>{});v.info("RETRY",`Pre-content ${$result.status}; retrying once in 1000ms`);await new Promise($resolve=>{let $signal=d?.signal,$timer;let $done=()=>{clearTimeout($timer);$signal?.removeEventListener("abort",$done);$resolve()};$timer=setTimeout($done,1000);$signal?.addEventListener("abort",$done,{once:!0});$signal?.aborted&&$done()});if(!d?.signal?.aborted)$result=await $run()}return $result})();if(d?.signal?.aborted)return new Response(null,{status:499});',
     'u=await(async()=>{if(d?.signal?.aborted)return{success:!1,response:new Response(null,{status:499})};let $start=Date.now(),$reject=$r=>!$r.success&&[400,422,502,503,504].includes($r.status)&&($r.code==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test(String($r.error||""))),$strip=$body=>{if(!Array.isArray($body?.input))return $body;let $out=[],$hit=false,$drop=false;for(let $item of $body.input){if($item?.type==="reasoning"){if($drop=typeof $item.encrypted_content==="string"&&!!$item.encrypted_content){$hit=true;continue}}else if($item?.type==="message"||$item?.type==="function_call_output")$drop=false;else if($drop&&$item?.type==="function_call")$item=(({id:$id,...$rest})=>$rest)($item);$out.push($item)}return $hit?{...$body,input:$out}:$body},$run=async($body=a)=>(0,j.wk)({body:{...structuredClone($body),model:`${B}/${C}`},modelInfo:{provider:B,model:C},credentials:i,log:v,clientRawRequest:c,clientSignal:d?.signal,connectionId:b.connectionId,userAgent:E,apiKey:e,ccFilterNaming:!!p.ccFilterNaming,rtkEnabled:!!p.rtkEnabled,headroomEnabled:!!p.headroomEnabled,headroomUrl:p.headroomUrl||k.ag,headroomCompressUserMessages:!!p.headroomCompressUserMessages,headroomTimeoutMs:p.headroomTimeoutMs,cavemanEnabled:!!p.cavemanEnabled,cavemanLevel:p.cavemanLevel||"full",ponytailEnabled:!!p.ponytailEnabled,ponytailLevel:p.ponytailLevel||"full",customPromptEnabled:!!p.customPromptEnabled,customPrompt:p.customPrompt||"",reaAllowEnabled:!!p.reaAllowEnabled,pxpipeEnabled:!!p.pxpipeEnabled,pxpipeMinChars:p.pxpipeMinChars,pxpipeTimeoutMs:p.pxpipeTimeoutMs,pxpipeTransform:p.pxpipeEnabled?await (0,l.RG)():null,onPxpipeEvent:m.T0,providerThinking:q,providerOverrides:(p.providerOverrides||{})[B]||null,sourceFormatOverride:d?.url?(0,t.t)(new URL(d.url).pathname,a):null,onCredentialsRefreshed:async a=>{await (0,w.vN)(b.connectionId,{...a,existingProviderSpecificData:b.providerSpecificData,testStatus:"active"})},onRequestSuccess:async()=>{await (0,f.Pt)(b.connectionId,b,C),(0,g.vO)(b.connectionId,C)}}),$result=await $run(),$error=String($result.error||""),$rejected=$reject($result),$body=$rejected?$strip(a):a;if(!$result.success&&!d?.signal?.aborted&&Date.now()-$start<30000&&($rejected?$body!==a:([502,503,504].includes($result.status)&&/^upstream (?:empty stream|stream failed|non-sse)/i.test($error)&&!/rate.?limit|quota|authenticat|unauthorized|forbidden|invalid.?api.?key|payment/i.test($error)))){$result.response?.body?.cancel().catch(()=>{});v.info("RETRY",`Pre-content ${$result.status}; retrying once in 1000ms`);await new Promise($resolve=>{let $signal=d?.signal,$timer;let $done=()=>{clearTimeout($timer);$signal?.removeEventListener("abort",$done);$resolve()};$timer=setTimeout($done,1000);$signal?.addEventListener("abort",$done,{once:!0});$signal?.aborted&&$done()});if(!d?.signal?.aborted)$result=await $run($body)}return $reject($result)?{...$result,$9rRequestFailure:!0}:$result})();if(d?.signal?.aborted)return new Response(null,{status:499});if(u.$9rRequestFailure)return u.response;'),
    ("attempt-total-deadline",
     'q=()=>{p(),i=setTimeout(()=>{i=null,m="stream stall timeout",(0,e.s)(o,`STALL TIMEOUT ${h}ms | chunks=${j} | bytes=${k} | sinceLast=${Date.now()-l}ms`),c.handleError?.(Error("stream stall timeout")),c.abort?.()},h)},$tot=(+process.env["9R_ATTEMPT_DEADLINE_MS"]||240000),$td=$tot>0?setTimeout(()=>{if(!i)return;(0,e.s)(o,`ATTEMPT DEADLINE total=${Date.now()-n}ms (9R_ATTEMPT_DEADLINE_MS=${$tot})`),c.handleError?.(Error(`attempt deadline exceeded ${Date.now()-n}ms`)),c.abort?.()},$tot):null,',
     '$idle=Number(process.env["9R_ATTEMPT_DEADLINE_MS"]||240000),$stall=Math.min(h,!Number.isFinite($idle)||$idle>2147483647?240000:$idle>0?$idle:h),q=()=>{p(),i=setTimeout(()=>{i=null,m="stream stall timeout",(0,e.s)(o,`STALL TIMEOUT ${$stall}ms | chunks=${j} | bytes=${k} | sinceLast=${Date.now()-l}ms`),c.handleError?.(Error("stream stall timeout")),c.abort?.()},$stall)},'),
    ("stream-controller-aborted-state",
     'return{signal:$signal,startTime:j,isConnected:()=>!k&&!$signal.aborted,handleDisconnect:',
     'return{signal:$signal,clientSignal:$clientSignal,startTime:j,isConnected:()=>!k&&!$signal.aborted,handleDisconnect:'),
    ("workbuddy-conversation-headers",
     'if(typeof $value==="string"&&$value.trim()&&$value.length<=128&&!/[^\\x20-\\x7e]/.test($value)){for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value}',
     'if(typeof $value!=="string"||!$value.trim()||$value.length>128||/[^\\x20-\\x7e]/.test($value))$value=globalThis.crypto.randomUUID();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value'),
    # Upgrade previous payloads, including Windows CRLF copies, before preflight.
    ('empty-stream-fallback',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd)=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$bf="",$ev=/text_delta|thinking_delta|signature_delta|input_json_delta|"type":"tool_use"|"delta":\\s*\\{"content":\\s*"[^"]|"text":\\s*"[^"]|"thinking":\\s*"[^"]|(?<![A-Za-z_])tool_calls|"type":"function_call|output_text\\.delta/,$er=/"text":"\\[Error\\] (?!upstream incomplete)((?:[^"\\\\]|\\\\.)*)"/,$end=/"type":"(?:response\\.(?:completed|done|failed|incomplete)|error|message_stop)"|\\[DONE\\]/,$why=/"(?:message|reason)":"((?:[^"\\\\]|\\\\.){1,500})"/g;for(;;){let $r2=await $rd.read();if($r2.done)break;$bf+=$dc.decode($r2.value,{stream:!0});if($er.test($bf))break;if($ev.test($bf)){let $en=new TextEncoder();return{success:!0,response:new Response(new ReadableStream({start($c){$c.enqueue($en.encode($bf));(async()=>{for(;;){let $r3;try{$r3=await $rd.read()}catch{break}if($r3.done)break;$c.enqueue($r3.value)}try{$c.close()}catch{}})()},cancel(){try{$rd.cancel()}catch{}}}),{headers:$hd})}}if($end.test($bf))break}let $w="";{let $em=$er.exec($bf);if($em)$w=$em[1];}if(!$w){let $wm=null;while(($wm=$why.exec($bf)))$w=$wm[1];}$w&&($w=$w.replace(/\\\\"/g,"\\"").replace(/\\\\n/g," ").replace(/\\s+/g," ").trim().slice(0,200));try{$rd.cancel()}catch{}return{success:!1,status:502,error:"upstream empty stream"+($w?" "+$w:" (no content)"),response:new Response(JSON.stringify({error:{message:"[502]: upstream returned an empty stream"+($w?": "+$w:" (no content)")}}),{status:502,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)})',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$providerCode,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;if(!$soft&&$size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();if(!$signal?.aborted||!$opt.controller?.clientSignal||$opt.controller.clientSignal.aborted){$rd.releaseLock?.();throw $error}$failed=true;$why="upstream connection lost"}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();if($providerCode==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test($why))$code="invalid_encrypted_content";$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,formatError:P,log:L,tag:K,started:y,provider:b,model:c})'),
    ('empty-stream-fallback',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd)=>{\n  let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false;\n  let $has=$v=>typeof $v==="string"&&$v.length>0;\n  let $event=$frame=>{\n    let $data=[],$type="";\n    for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){\n      if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));\n      else if($line.startsWith("event:"))$type=$line.slice(6).trim();\n    }\n    if(!$data.length)return 0;\n    let $raw=$data.join("\\n"),$a;\n    if($raw.trim()==="[DONE]")return -1;\n    try{$a=JSON.parse($raw)}catch{return 0}\n    if(!$a||typeof $a!=="object")return 0;\n    $type=$a.type||$type;\n    if($type==="error"||$type==="response.failed"||$a.error){\n      let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;\n      if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;\n      $why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";\n      $failed=true;return -1;\n    }\n    let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$other=[$a.thinking,$d.thinking,$d.signature,$d.partial_json,$block.thinking];\n    if($type==="response.output_text.delta")$text.push($a.delta);\n    if(typeof $type==="string"&&/^response\\.(reasoning_text|reasoning_summary_text|function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);\n    let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);\n    if(Array.isArray($a.choices))for(let $choice of $a.choices){\n      let $v=$choice?.delta||$choice?.message||{};\n      $text.push($v.content,$v.output_text);$other.push($v.reasoning_content);\n      if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);\n      $tool||=(Array.isArray($v.tool_calls)&&$v.tool_calls.length>0)||!!$v.function_call;\n    }\n    if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){\n      if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){\n        $other.push($part?.text);$tool||=!!$part?.functionCall;\n      }\n    }\n    let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));\n    if($error){$failed=true;$why=$error.slice(8);return -1}\n    if($tool||$text.some($has)||$other.some($has))return 1;\n    return ["message_stop","response.completed","response.done","response.incomplete"].includes($type)?-1:0;\n  };\n  try{\n    let $state=0,$separator=/\\r?\\n\\r?\\n|\\r\\r/g;\n    while(!$state){\n      let $r=await $rd.read();\n      $separator.lastIndex=Math.max(0,$pending.length-3);\n      $pending+=$r.done?$dc.decode():$dc.decode($r.value,{stream:true});\n      if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}\n      let $match,$end=0;\n      while(($match=$separator.exec($pending))){\n        $state=$event($pending.slice($end,$match.index));$end=$separator.lastIndex;\n        if($state)break;\n      }\n      $pending=$pending.slice($end);\n      if(!$state&&$r.done&&$pending)$state=$event($pending);\n      if($state===1)return{success:!0,response:new Response(new ReadableStream({\n        start($c){for(let $value of $head)$c.enqueue($value);$head=[]},\n        async pull($c){let $next=await $rd.read();$next.done?$c.close():$c.enqueue($next.value)},\n        cancel($reason){return $rd.cancel($reason)}\n      }),{headers:$hd})};\n      if($state<0||$r.done)break;\n      if($size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}\n    }\n  }catch($error){$rd.releaseLock?.();throw $error}\n  try{Promise.resolve($rd.cancel()).catch(()=>{})}catch{}\n  $why=$why.replace(/\\s+/g," ").trim().slice(0,200);\n  let $reason=($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");\n  return{success:!1,status:$status,error:$reason,response:new Response(JSON.stringify({error:{message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}\n};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)})',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$providerCode,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;if(!$soft&&$size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();if(!$signal?.aborted||!$opt.controller?.clientSignal||$opt.controller.clientSignal.aborted){$rd.releaseLock?.();throw $error}$failed=true;$why="upstream connection lost"}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();if($providerCode==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test($why))$code="invalid_encrypted_content";$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,formatError:P,log:L,tag:K,started:y,provider:b,model:c})'),
    ('empty-stream-fallback',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd)=>{\r\n  let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false;\r\n  let $has=$v=>typeof $v==="string"&&$v.length>0;\r\n  let $event=$frame=>{\r\n    let $data=[],$type="";\r\n    for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){\r\n      if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));\r\n      else if($line.startsWith("event:"))$type=$line.slice(6).trim();\r\n    }\r\n    if(!$data.length)return 0;\r\n    let $raw=$data.join("\\n"),$a;\r\n    if($raw.trim()==="[DONE]")return -1;\r\n    try{$a=JSON.parse($raw)}catch{return 0}\r\n    if(!$a||typeof $a!=="object")return 0;\r\n    $type=$a.type||$type;\r\n    if($type==="error"||$type==="response.failed"||$a.error){\r\n      let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;\r\n      if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;\r\n      $why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";\r\n      $failed=true;return -1;\r\n    }\r\n    let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$other=[$a.thinking,$d.thinking,$d.signature,$d.partial_json,$block.thinking];\r\n    if($type==="response.output_text.delta")$text.push($a.delta);\r\n    if(typeof $type==="string"&&/^response\\.(reasoning_text|reasoning_summary_text|function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);\r\n    let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);\r\n    if(Array.isArray($a.choices))for(let $choice of $a.choices){\r\n      let $v=$choice?.delta||$choice?.message||{};\r\n      $text.push($v.content,$v.output_text);$other.push($v.reasoning_content);\r\n      if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);\r\n      $tool||=(Array.isArray($v.tool_calls)&&$v.tool_calls.length>0)||!!$v.function_call;\r\n    }\r\n    if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){\r\n      if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){\r\n        $other.push($part?.text);$tool||=!!$part?.functionCall;\r\n      }\r\n    }\r\n    let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));\r\n    if($error){$failed=true;$why=$error.slice(8);return -1}\r\n    if($tool||$text.some($has)||$other.some($has))return 1;\r\n    return ["message_stop","response.completed","response.done","response.incomplete"].includes($type)?-1:0;\r\n  };\r\n  try{\r\n    let $state=0,$separator=/\\r?\\n\\r?\\n|\\r\\r/g;\r\n    while(!$state){\r\n      let $r=await $rd.read();\r\n      $separator.lastIndex=Math.max(0,$pending.length-3);\r\n      $pending+=$r.done?$dc.decode():$dc.decode($r.value,{stream:true});\r\n      if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}\r\n      let $match,$end=0;\r\n      while(($match=$separator.exec($pending))){\r\n        $state=$event($pending.slice($end,$match.index));$end=$separator.lastIndex;\r\n        if($state)break;\r\n      }\r\n      $pending=$pending.slice($end);\r\n      if(!$state&&$r.done&&$pending)$state=$event($pending);\r\n      if($state===1)return{success:!0,response:new Response(new ReadableStream({\r\n        start($c){for(let $value of $head)$c.enqueue($value);$head=[]},\r\n        async pull($c){let $next=await $rd.read();$next.done?$c.close():$c.enqueue($next.value)},\r\n        cancel($reason){return $rd.cancel($reason)}\r\n      }),{headers:$hd})};\r\n      if($state<0||$r.done)break;\r\n      if($size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}\r\n    }\r\n  }catch($error){$rd.releaseLock?.();throw $error}\r\n  try{Promise.resolve($rd.cancel()).catch(()=>{})}catch{}\r\n  $why=$why.replace(/\\s+/g," ").trim().slice(0,200);\r\n  let $reason=($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");\r\n  return{success:!1,status:$status,error:$reason,response:new Response(JSON.stringify({error:{message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}\r\n};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)})',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$providerCode,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;if(!$soft&&$size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();if(!$signal?.aborted||!$opt.controller?.clientSignal||$opt.controller.clientSignal.aborted){$rd.releaseLock?.();throw $error}$failed=true;$why="upstream connection lost"}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();if($providerCode==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test($why))$code="invalid_encrypted_content";$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,formatError:P,log:L,tag:K,started:y,provider:b,model:c})'),
    ('log-done-format',
     'function k({usage:a,latency:b}){let c=(0,f._6)(a)||a||{},d=c.prompt_tokens??c.input_tokens??0,e=c.completion_tokens??c.output_tokens??0,g=c.cached_tokens??c.cache_read_input_tokens??c.prompt_tokens_details?.cached_tokens??0,h=c.cache_creation_input_tokens??0,i=`[NEW ${Math.max(0,d-g-h)}]`;if(g||h){let a=[];g&&a.push(`↻${g}`),h&&a.push(`+${h}`),i+=` \\xb7 CACHE ${a.join(" ")} \\xb7 CTX ${d}`}let j=b?.ttft?` \\xb7 TTFT ${b.ttft}ms`:"";return`DONE ${b?.total??0}ms${j} \\xb7 ${i} \\xb7 OUT ${e}`}',
     'function k({usage:a,latency:b}){if(!a||!Number.isFinite(a.prompt_tokens??a.input_tokens)||!Number.isFinite(a.completion_tokens??a.output_tokens))return`DONE ${b?.total??0}ms${b?.ttft?` · TTFT ${b.ttft}ms`:""} · USAGE unknown`;let c=(0,f._6)(a)||a||{},d=c.prompt_tokens??c.input_tokens??0,e=c.completion_tokens??c.output_tokens??0,g=c.cached_tokens??c.cache_read_input_tokens??c.prompt_tokens_details?.cached_tokens??0,h=c.cache_creation_input_tokens??0,i=`[NEW ${Math.max(0,d-g-h)}]`;if(g||h){let a=[];g&&a.push(`↻${g}`),h&&a.push(`+${h}`),i+=` \\xb7 CACHE ${a.join(" ")} \\xb7 CTX ${d}`}let j=b?.ttft?` \\xb7 TTFT ${b.ttft}ms`:"";return`DONE ${b?.total??0}ms${j} \\xb7 ${i} \\xb7 OUT ${e}`}'),
    ('peek-evidence-thinking-content-block-start',
     'else if(a.type===k.kz.CONTENT_BLOCK_START){let c=a.content_block||{};c.type===j.R4.TOOL_USE&&(b=!0),c.type===j.R4.TEXT&&p(c.text)&&(b=!0),c.type===j.R4.THINKING&&(b=!0)}',
     'else if(a.type===k.kz.CONTENT_BLOCK_START){let c=a.content_block||{};c.type===j.R4.TOOL_USE&&(b=!0),c.type===j.R4.TEXT&&p(c.text)&&(b=!0),c.type===j.R4.THINKING&&p(c.thinking)&&(b=!0)}'),
    ('empty-stream-fallback',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd)=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false;let $has=$v=>typeof $v==="string"&&$v.length>0;let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$other=[$a.thinking,$d.thinking,$d.signature,$d.partial_json,$block.thinking];if($type==="response.output_text.delta")$text.push($a.delta);if(typeof $type==="string"&&/^response\\.(reasoning_text|reasoning_summary_text|function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$other.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=(Array.isArray($v.tool_calls)&&$v.tool_calls.length>0)||!!$v.function_call;}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){$text.push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}if($tool||$text.some($has)||$other.some($has))return 1;return ["message_stop","response.completed","response.done","response.incomplete"].includes($type)?-1:0;};try{let $state=0,$separator=/\\r?\\n\\r?\\n|\\r\\r/g;while(!$state){let $r=await $rd.read();$separator.lastIndex=Math.max(0,$pending.length-3);$pending+=$r.done?$dc.decode():$dc.decode($r.value,{stream:true});if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}let $match,$end=0;while(($match=$separator.exec($pending))){$state=$event($pending.slice($end,$match.index));$end=$separator.lastIndex;if($state)break;}$pending=$pending.slice($end);if(!$state&&$r.done&&$pending)$state=$event($pending);if($state===1)return{success:!0,response:new Response(new ReadableStream({start($c){for(let $value of $head)$c.enqueue($value);$head=[]},async pull($c){let $next=await $rd.read();$next.done?$c.close():$c.enqueue($next.value)},cancel($reason){return $rd.cancel($reason)}}),{headers:$hd})};if($state<0||$r.done)break;if($size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$rd.releaseLock?.();throw $error}try{Promise.resolve($rd.cancel()).catch(()=>{})}catch{}$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,error:$reason,response:new Response(JSON.stringify({error:{message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)})',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$providerCode,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;if(!$soft&&$size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();if(!$signal?.aborted||!$opt.controller?.clientSignal||$opt.controller.clientSignal.aborted){$rd.releaseLock?.();throw $error}$failed=true;$why="upstream connection lost"}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();if($providerCode==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test($why))$code="invalid_encrypted_content";$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,formatError:P,log:L,tag:K,started:y,provider:b,model:c})'),
    ('empty-stream-fallback',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$seen=new Set,$wake;if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=()=>{try{Promise.resolve($rd.cancel()).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=(Array.isArray($v.tool_calls)&&$v.tool_calls.length>0)||!!$v.function_call;}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");if($t||$h||$u)return 1;return ["message_stop","response.completed","response.done","response.incomplete"].includes($type)?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if(!$state)$state=$next;if($state<0)break}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Error($why));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1)return{success:!0,response:new Response(new ReadableStream({start($c){for(let $value of $head)$c.enqueue($value);$head=[]},async pull($c){let $next=await $rd.read();$scan($next.value,$next.done);if($pending.length>1048576)$pending="";$next.done?$c.close():$c.enqueue($next.value)},cancel($reason){return $rd.cancel($reason)}}),{headers:$hd})};if($state<0||$r.done)break;if($size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();$rd.releaseLock?.();throw $error}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,log:L,tag:K,started:y,provider:b,model:c})',
     ';(0,m.ox)((0,l.$R)({provider:b,model:c,connectionId:z,latency:{ttft:0,total:Date.now()-y},tokens:{prompt_tokens:0,completion_tokens:0},request:(0,l.Fo)(u,v),providerRequest:x||w||null,providerResponse:"[Streaming - raw response not captured]",response:{content:"[Streaming in progress...]",thinking:null,type:"streaming"},pxpipe:J,status:"success"},{id:I})).catch(a=>{console.error("[RequestDetail] Failed to save streaming request:",a.message)});let $pk=async($ps,$hd,$opt={})=>{let $rd=$ps.getReader(),$dc=new TextDecoder(),$head=[],$pending="",$size=0,$why="",$status=502,$failed=false,$providerCode,$code,$timed=false,$beg=Date.now(),$ms=Number(process.env["9R_FIRST_CONTENT_TIMEOUT_MS"]||30000),$terminal=false,$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);if(!Number.isFinite($ms)||$ms>2147483647)$ms=30000;let $boundary=new Promise($resolve=>{$wake=$resolve}),$abort=()=>$wake(),$signal=$opt.controller?.signal,$timer=$ms>0?setTimeout(()=>{$timed=true;$wake()},$ms):null;let $cancel=$reason=>{try{Promise.resolve($rd.cancel($reason)).catch(()=>{})}catch{}},$has=$v=>typeof $v==="string"&&$v.length>0;let $mark=$kind=>{if($seen.has($kind))return;$seen.add($kind);try{$opt.log?.line?.($opt.tag,"ℹ",`FIRST_${$kind} ${Math.max(0,Date.now()-(Number.isFinite($opt.started)?$opt.started:$beg))}ms · ${$opt.provider||"unknown"}/${$opt.model||"unknown"}`)}catch{}};let $event=$frame=>{let $data=[],$type="";for(let $line of $frame.split(/\\r\\n|\\n|\\r/)){if($line.startsWith("data:"))$data.push($line.slice(5).replace(/^ /,""));else if($line.startsWith("event:"))$type=$line.slice(6).trim();}if(!$data.length)return 0;let $raw=$data.join("\\n"),$a;if($raw.trim()==="[DONE]")return -1;try{$a=JSON.parse($raw)}catch{return 0}if(!$a||typeof $a!=="object")return 0;$type=$a.type||$type;if($type==="error"||$type==="response.failed"||$a.error){let $err=$a.error||$a.response?.error||$a,$code=$err.status??$err.status_code??$a.status;if(Number.isInteger($code)&&$code>=400&&$code<=599)$status=$code;$providerCode=$err?.code;$why=$has($err)?$err:[$err.message,$err.code].find($has)||"upstream stream failed";$failed=true;return -1;}let $d=$a.delta||{},$block=$a.content_block||{},$text=[$a.text,$d.text,$block.text],$thinking=[$a.thinking,$d.thinking,$d.signature,$block.thinking],$other=[$d.partial_json];if($type==="response.output_text.delta")$text.push($a.delta);if(/^response\\.(reasoning_text|reasoning_summary_text)\\.delta$/.test($type))$thinking.push($a.delta);if(/^response\\.(function_call_arguments|custom_tool_call_input)\\.delta$/.test($type))$other.push($a.delta);if(Array.isArray($a.item?.content))for(let $part of $a.item.content)$text.push($part?.text);let $tool=$block.type==="tool_use"||["function_call","custom_tool_call"].includes($a.item?.type);if(Array.isArray($a.choices))for(let $choice of $a.choices){let $v=$choice?.delta||$choice?.message||{};$text.push($v.content,$v.output_text);$thinking.push($v.reasoning_content);if(Array.isArray($v.content))for(let $part of $v.content)$text.push($part?.text);$tool||=Array.isArray($v.tool_calls)&&$v.tool_calls.some($call=>!$committed&&$has($call?.id)||[$call?.function?.name,$call?.function?.arguments,$call?.custom?.name,$call?.custom?.input].some($has))||[$v.function_call?.name,$v.function_call?.arguments].some($has);}if(Array.isArray($a.candidates))for(let $candidate of $a.candidates){if(Array.isArray($candidate?.content?.parts))for(let $part of $candidate.content.parts){($part?.thought?$thinking:$text).push($part?.text);$tool||=!!$part?.functionCall;}}let $error=$text.find($v=>$has($v)&&$v.startsWith("[Error] ")&&!$v.startsWith("[Error] upstream incomplete"));if($error){$failed=true;$why=$error.slice(8);return -1}let $t=$text.some($has),$h=$thinking.some($has),$u=$tool||$other.some($has);if($h)$mark("THINKING");if($t)$mark("TEXT");if($u)$mark("TOOL");let $finish=["message_stop","response.completed","response.done","response.incomplete"].includes($type)||$type==="message_delta"&&$has($d.stop_reason)||Array.isArray($a.choices)&&$a.choices.length>0&&$a.choices.every($choice=>$has($choice?.finish_reason));if($finish){$terminal=true;$mark("FINISH")}if($t||$h||$u)return 1;return $finish?-1:0;};let $scan=($bytes,$done)=>{let $state=0;$pending+=$dc.decode($bytes,{stream:!$done});let $frames=$pending.split(/\\r?\\n\\r?\\n|\\r\\r/);$pending=$done?"":$frames.pop();for(let $frame of $frames){let $next=$event($frame);if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){$terminal=true;$mark("FINISH");break}}return $state};try{$signal?.addEventListener("abort",$abort,{once:true});for(;;){$signal?.throwIfAborted();let $r=await Promise.race([$rd.read(),$boundary]);if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}$signal?.throwIfAborted();let $state=$scan($r.value,$r.done);if(!$r.done){$head.push($r.value);$size+=$r.value.byteLength}if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;let $limit=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000);if(!Number.isFinite($limit)||$limit>2147483647)$limit=240000;let $client=$opt.controller?.clientSignal,$remaining=$terminal?5000:$limit,$clock,$closed=false,$overflow=false,$sink;let $stop=()=>{$closed=true;clearTimeout($clock);$client?.removeEventListener("abort",$disconnect)},$disconnect=()=>{if(!$closed){$stop();$sink.error($client.reason);$cancel($client.reason)}},$expire=$c=>{if($closed||$signal?.aborted)return;$stop();if($terminal){$c.close();$cancel();return}let $err=Object.assign(Error(`no content progress for ${$limit}ms`),{code:"9R_STREAM_PROGRESS_TIMEOUT",stack:""});try{$opt.controller?.handleError?.($err)}catch{}try{$opt.controller?.abort?.()}catch{}$cancel($err);try{let $frame=!$pending&&!$overflow&&$opt.formatError?.($err.message);if($frame){$c.enqueue($frame);$c.close();return}}catch{}$c.error($err)};return{success:!0,response:new Response(new ReadableStream({start($c){$sink=$c;for(let $value of $head)$c.enqueue($value);$head=[];$client?.addEventListener("abort",$disconnect,{once:true});if($client?.aborted)$disconnect()},async pull($c){let $at=performance.now(),$ended=$terminal,$watch=($terminal||$limit>0)&&!$client?.aborted;if($watch){if($remaining<=0){$expire($c);return}$clock=setTimeout(()=>$expire($c),Math.ceil($remaining))}try{let $next=await $rd.read();if($closed)return;if($next.done){$stop();$c.close();return}let $progress=$terminal?0:$scan($next.value,false);if($pending.length>1048576){$pending="";$overflow=true}if($terminal&&!$ended)$remaining=5000;else if($watch)$remaining=!$terminal&&$progress===1?$limit:$remaining-(performance.now()-$at);$c.enqueue($next.value)}catch($err){if(!$closed){$stop();$cancel($err);throw $err}}finally{clearTimeout($clock)}},cancel($reason){$stop();$cancel($reason)}}),{headers:$hd})}}if($state<0||$r.done)break;if(!$soft&&$size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}}}catch($error){$cancel();if(!$signal?.aborted||!$opt.controller?.clientSignal||$opt.controller.clientSignal.aborted){$rd.releaseLock?.();throw $error}$failed=true;$why="upstream connection lost"}finally{clearTimeout($timer);$signal?.removeEventListener("abort",$abort)}$cancel();if($providerCode==="invalid_encrypted_content"||/\\bencrypted content(?: +[^\\s]+)? +could not be (?:verified|decrypted)\\b/i.test($why))$code="invalid_encrypted_content";$why=$why.replace(/\\s+/g," ").trim().slice(0,200);let $reason=$code?"upstream "+$why:($failed?"upstream stream failed":"upstream empty stream")+($why?": "+$why:" (no content)");return{success:!1,status:$status,code:$code,error:$reason,response:new Response(JSON.stringify({error:{code:$code,message:`[${$status}]: ${$reason}`}}),{status:$status,headers:{"Content-Type":"application/json","Access-Control-Allow-Origin":"*"}})}};return await $pk(R,{...n.RK,...(0,o.d)(a.headers)},{controller:G,formatError:P,log:L,tag:K,started:y,provider:b,model:c})'),
    # workbuddy-oauth-flow r2: auth/state needs ?platform=workbuddy-ai (400 "platform is
    # empty") and expires_in:300 (the frontend otherwise falls back to a 120s consent window).
    # Neither old byte occurs in a pristine 0.5.123 build; each occurs exactly once in a
    # build where the previous revision was applied.
    ("workbuddy-oauth-flow",
     '"stateUrl":"https://www.workbuddy.ai/v2/plugin/auth/state"',
     '"stateUrl":"https://www.workbuddy.ai/v2/plugin/auth/state?platform=workbuddy-ai"'),
    ("workbuddy-oauth-flow",
     'verification_uri:$d.authUrl,user_code:"",interval:5}',
     'verification_uri:$d.authUrl,user_code:"",interval:5,expires_in:300}'),
    # workbuddy-oauth-flow r3: a 429/503 during consent polling must stay "pending" so the
    # device loop retries; previously any non-200 was fatal and ended the sign-in.
    ("workbuddy-oauth-flow",
     'if(!$res.ok)return{ok:!1,data:{error:"request_failed"}};',
     'if(!$res.ok){let $retry=$res.headers.get("retry-after");return [429,503].includes($res.status)&&($retry===null||/^\\d+$/.test($retry)&&Number($retry)<=10)?{ok:!0,data:{error:"slow_down"}}:{ok:!1,data:{error:"request_failed"}}}'),
    # compatible-test-connection-url r2: accept 404 model_not_found as valid (model list changed)
    # old replace only changed g=f.ok; new one is g=f.ok||404===f.status
    ("compatible-test-connection-url",
     'g=f.ok;',
     'g=f.ok||404===f.status;'),
    # CLI-UA origins r2 (2026-12-12): Xingchi serves one API on xingchiapi.com and
    # www.xingchiapi.com as well as api.xingchiapi.com. Builds patched with r1 carry the
    # two-origin literal in both executors and every transport copy. These are prefix
    # inserts (find is the tail of replace), so without this rewrite scan reads all four
    # as `clean` again and apply splices the new statement in front of the old one,
    # leaving the stale r1 statement in the build.
    ("transport-cli-ua-for-blocking-origins",
     '["https://agentrouter.org","https://api.xingchiapi.com"].includes(',
     '["https://agentrouter.org","https://api.xingchiapi.com","https://xingchiapi.com","https://www.xingchiapi.com"].includes('),
    # WorkBuddy client identity (2026-12-12): each transport patch gained a second block
    # between its AgentRouter/Xingchi block and the anchor. A build patched before that
    # carries <first block><anchor>; rewrite the seam so the patch keeps reading as applied
    # instead of splicing a second copy of both blocks in front of the anchor.
    ("transport-cli-ua-for-blocking-origins",
     'b={...b,headers:$h}}let e="string"==typeof a?a:a.toString(),i=t(c?.vercelRelayUrl);if(i){',
     'b={...b,headers:$h}}if(!c?.vercelRelayUrl&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"){let $h=new Headers(b.headers||{}),$u=new URL(a),$v="5.11.7",$w="2.176.0",$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,"X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main"};if("/v2/chat/completions"!==$u.pathname)for(let $n of["X-Agent-Intent","X-Agent-Purpose","X-Agent-Type"])delete $o[$n];for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}let e="string"==typeof a?a:a.toString(),i=t(c?.vercelRelayUrl);if(i){'),
    ("transport-cli-ua-legacy-copy",
     'b={...b,headers:$h}}let e="string"==typeof a?a:a.toString(),f=G(c?.vercelRelayUrl);if(f){',
     'b={...b,headers:$h}}if(!c?.vercelRelayUrl&&"string"==typeof a&&URL.canParse(a)&&new URL(a).origin==="https://www.workbuddy.ai"){let $h=new Headers(b.headers||{}),$u=new URL(a),$v="5.11.7",$w="2.176.0",$o={"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w,"X-IDE-Type":"WorkBuddy","X-IDE-Name":"WorkBuddy","X-IDE-Version":$v,"X-Client-Version":$v,"X-Client-Platform":"win32"===process.platform?"windows":"darwin"===process.platform?"darwin":"linux","X-Client-Product":"workbuddy-ai","X-Product":"SaaS","X-Agent-Intent":"craft","X-Agent-Purpose":"conversation","X-Agent-Type":"main"};if("/v2/chat/completions"!==$u.pathname)for(let $n of["X-Agent-Intent","X-Agent-Purpose","X-Agent-Type"])delete $o[$n];for(let $n of Object.keys($o))$h.has($n)||$h.set($n,$o[$n]);b={...b,headers:$h}}let e="string"==typeof a?a:a.toString(),f=G(c?.vercelRelayUrl);if(f){'),
    # Request-shape no-lock r2 (2026-12-12): patchbay.cv answers 400 invalid_tools /
    # too_many_messages to every key alike, yet the classifier still locked the model for
    # 5s. The 413 early return (order 126) now covers those codes as well. Builds patched
    # with r1 carry the old `if(413...)` in front of the anchor; this prefix insert would
    # otherwise read as `clean` and splice a second, stale statement in front of the new one.
    ("payload-too-large-no-lock",
     'if(413===Number(b))return{shouldFallback:!1,cooldownMs:0};',
     'if(413===Number(b)||400===Number(b)&&/invalid_tools|too_many_messages/.test((()=>{try{return"string"==typeof c?c:JSON.stringify(c)}catch{return""}})()))return{shouldFallback:!1,cooldownMs:0};'),
    # PatchBay cap r2 (2026-12-12 14:26:08): the same IIFE now also slides the message window.
    # A build patched with r1 (tools only) carries the old IIFE at the anchor, which matches
    # neither the new `replace` nor `find` — `dead anchor, nothing written`. Rewrite r1 -> r2.
    ("tools-cap-patchbay",
     '(0,m.Z)({provider:this.provider,model:a,body:(($9rb)=>{try{if($9rb&&"object"==typeof $9rb&&Array.isArray($9rb.tools)&&$9rb.tools.length>32&&this.provider?.startsWith("openai-compatible-")){let $u=this.buildUrl(a,c,0,d);if(URL.canParse($u)&&"https:"===new URL($u).protocol&&"https://patchbay.cv"===new URL($u).origin){let $keep=$9rb.tools.slice(0,32),$c=$9rb.tool_choice,$n="object"==typeof $c&&null!==$c?$c.function?.name??$c.name:null;("function"!==$c?.type||"string"!=typeof $n||$keep.some($t=>($t?.function?.name??$t?.name)===$n))&&($9rb={...$9rb,tools:$keep})}}}catch{}return $9rb})(e)})}',
     '(0,m.Z)({provider:this.provider,model:a,body:(($9rb)=>{try{if($9rb&&"object"==typeof $9rb&&this.provider?.startsWith("openai-compatible-")){let $u=this.buildUrl(a,c,0,d);if(URL.canParse($u)&&"https:"===new URL($u).protocol&&"https://patchbay.cv"===new URL($u).origin){if(Array.isArray($9rb.tools)&&$9rb.tools.length>32){let $keep=$9rb.tools.slice(0,32),$c=$9rb.tool_choice,$n="object"==typeof $c&&null!==$c?$c.function?.name??$c.name:null;("function"!==$c?.type||"string"!=typeof $n||$keep.some($t=>($t?.function?.name??$t?.name)===$n))&&($9rb={...$9rb,tools:$keep})}if(Array.isArray($9rb.messages)&&$9rb.messages.length>100){let $m=$9rb.messages,$s=0,$f;for(;$s<$m.length&&$m[$s]?.role==="system";$s++);$f=Math.max($s,$m.length-100+$s);let $i=$f;for(;$i<$m.length&&$m[$i]?.role!=="user";$i++);for($f=$i<$m.length?$i:$f;$f<$m.length&&$m[$f]?.role==="tool";$f++);$f<$m.length&&$f>$s&&($9rb={...$9rb,messages:$m.slice(0,$s).concat($m.slice($f))})}}}}catch{}return $9rb})(e)})}'),
    # turn-window-xingchi r2 (2026-12-12 18:40): r1 (2.2.26.17) capped each user turn on its
    # own, but the gateway counts model turns across the whole history, so a stop-hook driven
    # session with one or two user turns was still refused. r1 sits at the anchor in both copies
    # of the base executor and matches neither the new `replace` nor `find`: rewrite it.
    ("turn-window-xingchi",
     '($9b,$9u,$9p)=>{try{if(!$9b||"object"!=typeof $9b||!Array.isArray($9b.input)||"string"!=typeof $9p||!$9p.startsWith("openai-compatible-"))return $9b;let $9o="";try{$9o=URL.canParse($9u)?new URL($9u).origin:""}catch{return $9b}if("https://api.xingchiapi.com"!==$9o&&"https://xingchiapi.com"!==$9o&&"https://www.xingchiapi.com"!==$9o)return $9b;let $9m=Number(process.env["9R_XINGCHI_TURN_WINDOW"]||80);(!Number.isFinite($9m)||$9m>1e4)&&($9m=80);if(!($9m>1))return $9b;let $9g=Number(process.env["9R_XINGCHI_TURN_STEP"]||Math.max(1,Math.floor($9m/5)));(!Number.isFinite($9g)||$9g<1||$9g>$9m)&&($9g=Math.max(1,Math.floor($9m/5)));let $9in=$9b.input,$9n=$9in.length,$9c=$9in.map($9i=>{let $9t=$9i?.type||($9i?.role?"message":"");return"message"===$9t?"user"===$9i.role?1:"assistant"===$9i.role?2:0:"reasoning"===$9t||/_call$/.test($9t)?2:/_output$/.test($9t)?3:0}),$9keep=[],$9cut=false;for(let $9i=0;$9i<$9n;){let $9s=$9i,$9bs=[];for(;1===$9c[$9i];)$9i++;let $9f=$9i;for(;$9i<$9n&&1!==$9c[$9i];$9i++)2===$9c[$9i]&&2!==$9c[$9i-1]&&$9bs.push($9i);if($9bs.length>$9m){let $9k=$9bs.length-$9g*Math.ceil(($9bs.length-$9m)/$9g);for(let $9j=$9s;$9j<$9f;$9j++)$9keep.push($9j);for(let $9j=$9bs[$9bs.length-$9k];$9j<$9i;$9j++)$9keep.push($9j);$9cut=true}else for(let $9j=$9s;$9j<$9i;$9j++)$9keep.push($9j)}let $9kc=$9keep.map($9j=>$9c[$9j]),$9kn=$9keep.length,$9U=0,$9fin=()=>{let $9ids=new Set;for(let $9j of $9keep)if(2===$9c[$9j]&&"string"==typeof $9in[$9j]?.call_id)$9ids.add($9in[$9j].call_id);for(let $9j of $9keep)if(3===$9c[$9j]&&"string"==typeof $9in[$9j]?.call_id&&!$9ids.has($9in[$9j].call_id))return $9b;return{...$9b,input:$9keep.map($9j=>$9in[$9j])}};for(let $9i=0;$9i<$9kn;$9i++)1===$9kc[$9i]&&$9U++;if($9U<=$9m)return $9cut?$9fin():$9b;let $9h=$9kn;for(let $9i=0;$9i<$9kn;$9i++)if(2===$9kc[$9i]||3===$9kc[$9i]){$9h=$9i;break}let $9hu=0;for(let $9i=0;$9i<$9h;$9i++)1===$9kc[$9i]&&$9hu++;let $9ku=$9U-$9g*Math.ceil(($9U-$9m)/$9g),$9cu=new Array($9kn+1).fill(0);for(let $9i=$9kn-1;$9i>=0;$9i--)$9cu[$9i]=$9cu[$9i+1]+(1===$9kc[$9i]?1:0);let $9j=-1;for(let $9i=$9h;$9i<$9kn;$9i++)if(1===$9kc[$9i]&&1!==$9kc[$9i-1]&&$9cu[$9i]+$9hu<=$9ku){$9j=$9i;break}if($9j<0)return $9cut?$9fin():$9b;let $9mid=[],$9room=$9m-$9hu-$9cu[$9j];for(let $9i=$9j-1;$9i>=$9h&&$9room>0;$9i--)1===$9kc[$9i]&&($9mid.push($9keep[$9i]),$9room--);$9keep=$9keep.slice(0,$9h).concat($9mid.reverse(),$9keep.slice($9j));return $9fin()}catch{return $9b}}',
     '($9b,$9u,$9p)=>{try{if(!$9b||"object"!=typeof $9b||!Array.isArray($9b.input)||"string"!=typeof $9p||!$9p.startsWith("openai-compatible-"))return $9b;let $9o="";try{$9o=URL.canParse($9u)?new URL($9u).origin:""}catch{return $9b}if("https://api.xingchiapi.com"!==$9o&&"https://xingchiapi.com"!==$9o&&"https://www.xingchiapi.com"!==$9o)return $9b;let $9m=Number(process.env["9R_XINGCHI_TURN_WINDOW"]||80);(!Number.isFinite($9m)||$9m>1e4)&&($9m=80);if(!($9m>1))return $9b;let $9g=Number(process.env["9R_XINGCHI_TURN_STEP"]||Math.max(1,Math.floor($9m/5)));(!Number.isFinite($9g)||$9g<1||$9g>$9m)&&($9g=Math.max(1,Math.floor($9m/5)));let $9in=$9b.input,$9n=$9in.length,$9c=$9in.map($9i=>{let $9t=$9i?.type||($9i?.role?"message":"");return"message"===$9t?"user"===$9i.role?1:"assistant"===$9i.role?2:0:"reasoning"===$9t||/_call$/.test($9t)?2:/_output$/.test($9t)?3:0}),$9r=[];for(let $9i=0;$9i<$9n;$9i++)2===$9c[$9i]&&2!==$9c[$9i-1]&&$9r.push($9i);let $9T=$9r.length;if(!($9T>$9m))return $9b;let $9h=$9r[0],$9s=$9r[$9g*Math.ceil(($9T-$9m)/$9g)],$9keep=[];for(let $9i=0;$9i<$9s;$9i++)2!==$9c[$9i]&&3!==$9c[$9i]&&$9keep.push($9i);for(let $9i=$9s;$9i<$9n;$9i++)$9keep.push($9i);let $9kc=$9keep.map($9j=>$9c[$9j]),$9kn=$9keep.length,$9U=0;for(let $9i=0;$9i<$9kn;$9i++)1===$9kc[$9i]&&$9U++;if($9U>$9m){let $9d=$9g*Math.ceil(($9U-$9m)/$9g),$9cur=$9kn,$9out=[];let $9i=$9kn-1;for(;$9i>=0&&1!==$9kc[$9i];$9i--);for(;$9i>=0&&1===$9kc[$9i-1];$9i--);$9cur=$9i;for(let $9j=0;$9j<$9kn;$9j++){if($9d>0&&$9j<$9cur&&1===$9kc[$9j]&&$9keep[$9j]>=$9h){$9d--;continue}$9out.push($9keep[$9j])}$9keep=$9out}let $9ids=new Set;for(let $9j of $9keep)if(2===$9c[$9j]&&"string"==typeof $9in[$9j]?.call_id)$9ids.add($9in[$9j].call_id);for(let $9j of $9keep)if(3===$9c[$9j]&&"string"==typeof $9in[$9j]?.call_id&&!$9ids.has($9in[$9j].call_id))return $9b;return{...$9b,input:$9keep.map($9j=>$9in[$9j])}}catch{return $9b}}'),
    # 2026-12-12 soft commit: five fragments of the previous payload (commit on first
    # content) -> current payload (commit after 16 KB of content frames or a terminal
    # frame, so an early stall or drop falls back instead of erroring the client).
    # Kept LAST: an older revision also contains these old fragments, and rewriting them
    # before its whole-payload entry would leave that entry unmatched.
    ('empty-stream-fallback',
     'if($state===1){$committed=true;',
     'if($state===1&&$need>0&&!$terminal&&!$r.done&&$cbytes<$need){$soft=true;clearTimeout($timer);$timer=setTimeout(()=>{$stall=true;$wake()},$limit0)}else if($state===1||$soft&&!$failed&&$state<0||$soft&&$r.done){$committed=true;'),
    ('empty-stream-fallback',
     ',$committed=false,$seen=new Set,$wake;',
     ',$committed=false,$cbytes=0,$soft=false,$stall=false,$limit0=Number(process.env["9R_STREAM_PROGRESS_TIMEOUT_MS"]||240000),$seen=new Set,$wake;if(!Number.isFinite($limit0)||$limit0>2147483647)$limit0=240000;let $need=$limit0>0?Number(process.env["9R_STREAM_COMMIT_BYTES"]||16384):0;($need>1e7||!Number.isFinite($need))&&($need=16384);$need<0&&($need=0);'),
    ('empty-stream-fallback',
     'if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;',
     'if($stall){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`stream stalled at ${$cbytes}B before ${$need}B of content`;$opt.controller?.handleError?.(Object.assign(Error($why),{code:$code,stack:""}));$opt.controller?.abort?.();break}if($timed){$status=504;$code="9R_FIRST_CONTENT_TIMEOUT";$why=`first content timeout after ${$ms}ms`;'),
    ('empty-stream-fallback',
     'if(!$state)$state=$next;if($next<0){',
     'if($next===1)$cbytes+=$frame.length+2;if(!$state)$state=$next;if($next<0){'),
    ('empty-stream-fallback',
     'if($size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}',
     'if(!$soft&&$size>1048576){$why="SSE prefix exceeds 1 MiB without content";break}'),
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
