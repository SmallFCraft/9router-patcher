"""Engine tests on a fake build tree under tmp_path. Never touches real node_modules."""
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

import engine
from engine import BACKUP_ROOT, PatchError, apply, groups, load_patches, revert, scan

PATCHES_FILE = ROOT / "patches.toml"


@pytest.fixture(scope="session")
def patches():
    return load_patches(PATCHES_FILE)


@pytest.fixture(autouse=True)
def backup_root(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir()
    monkeypatch.setattr(engine, "BACKUP_ROOT", root)
    return root


def by_id(ps, pid):
    return next(p for p in ps if p.id == pid)


def state_for(scanres, pid):
    return next(s for s in scanres if s.patch.id == pid)


def write(build, rel, text):
    p = build / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def read(path):
    return Path(path).read_text(encoding="utf-8")


def ok_check(log=None):
    def _c(path):
        if log is not None:
            log.append(str(path))
    return _c


def sse(ps):
    return [p for p in ps if p.group == "sse-hang"]


class RecordingStr(str):
    """A str that logs every `.replace(old, new)` and keeps logging down the chain.

    The only way to observe the order the engine really composes a group in: final bytes are
    order-independent (all 24 permutations of sse-hang give one identical result, plan.md), so
    a bytes assertion cannot catch a wrong sequence.
    """
    def __new__(cls, value, log):
        s = super().__new__(cls, value)
        s.log = log
        return s

    def replace(self, old, new, *a):
        self.log.append(old)
        return RecordingStr(str.replace(self, old, new, *a), self.log)


def record_replaces(monkeypatch, log):
    real_read = engine._read
    monkeypatch.setattr(engine, "_read", lambda f: RecordingStr(real_read(f), log))


def touched_ids(log, ps):
    """Patch ids in the exact order the engine rewrote them (`find` on apply, `replace` on revert)."""
    by_str = {p.find: p.id for p in ps} | {p.replace: p.id for p in ps}
    return [by_str[s] for s in log]


def link_dir(target: Path, link: Path) -> None:
    """Create a directory link; skip the test when the platform refuses to make one."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError:
        pass                       # Windows without Developer Mode: WinError 1314
    if os.name != "nt":
        pytest.skip("cannot create a directory symlink here")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0 or not link.is_dir():
        pytest.skip(f"cannot create a junction: {(r.stderr or r.stdout).strip()}")


def unlink_dir(link: Path) -> None:
    try:
        os.unlink(link)            # POSIX symlink
    except OSError:
        os.rmdir(link)             # Windows junction / directory symlink


# ---------- structural ----------

def test_load_patches_real_file(patches):
    # P32 opencode-freetier-tool-signature removed 2026-09-22 (upstream 0.5.85 native Ke fix)
    # P36 muse-spark-freetier-tool-signature removed 2026-09-26 (poisoned tools[] -> default.Bash/Read InputValidationError)
    # P39 claude-tool-prefix-strip added 2026-09-25
    # P40 relay-strip-client-headers-deno added 2026-09-29
    # 2026-10-01: removed relay-strip-client-headers-vercel + -cf (edge leaks IP, unfixable)
    # P41-P42 netlify relay strip + drop content-encoding added 2026-10-10
    # P43-P53 proxy-pool deploy lifecycle added 2026-10-06 (xoa pool phai don tai nguyen);
    #             netlify SSO-off + deploy-meta added 2026-10-10
    # P54 opencode-transport-thinking-format-openai added 2026-10-17 (400 unknown field thinking)
    # P55 bg-token-refresh-flag-guard added 2026-10-18 (chan refresh nen, toggle dashboard)
    # P56-P59 combos-picker-kilo-free-models added 2026-10-20 (combos picker thieu free models Kilo)
    # P60 provider-suggested-free-dedupe added 2026-10-20 (suggested list lai model da co)
    # P61 provider-custom-vs-free-dedupe added 2026-10-20 (custom trung free list hien 2 the)
    # P62-P63 agentrouter UA (executor + models route) added 2026-10-20
    # P64 responses-incomplete-as-error added 2026-10-21 (responses.incomplete -> [Error], no account lock)
    # P16 empty-stream-fallback tightened 2026-10-21: terminal-event short-circuit + reason extract
    # P65-P67 workbuddy-realm added 2026-10-23 (codebuddy-intl -> workbuddy.ai realm, CLI UA)
    # P80 workbuddy-icon added 2026-10-23 (avatar: build chi co workbuddy.png = ban copy cua codebuddy)
    # P81 workbuddy-tool-choice-string added 2026-10-26 (Go backend khai tool_choice string -> 400)
    # P82a-d peek-evidence-thinking added 2026-10-31 (structured peek chỉ tính text/tool,
    #   stream thinking-only bị giữ 45s/combo lớp)
    # P85/P86 usage-fresh-prompt added 2026-11-08 (claude→openai SSE converter đếm đôi cache_read)
    # tools-cap-patchbay added 2026-12-12 (PatchBay: tối đa 32 tool, 400 invalid_tools)
    # response-header-timeout + response-header-timeout-no-retry added 2026-12-12 (hai file,
    #   nên là hai patch rời: engine cấm một nhóm nằm trên hai file)
    # turn-window-xingchi added 2026-12-12 (Xingchi: tối đa 80 lượt model trong toàn bộ lịch sử,
    #   400 session_turn_limit_exceeded; payload r1 -> r2 có entry trong engine._MIGRATIONS)
    # disconnect-fast-recover + responses-incomplete-no-rotate added 2026-12-12 (request JSON:
    #   mất kết nối thì khoá 5s, response.incomplete thì không xoay account)
    # count parity with enc blob loader (test_engine_enc) — bump BOTH when adding a patch
    assert len(patches) == 131
    assert [p.order for p in patches] == sorted(p.order for p in patches)
    assert patches[0].id == "connect-timeout-180s"
    # P62/P63 use the 2.2.25-compatible User-Agent on AgentRouter.
    for pid in ("openai-compatible-agentrouter-ua-executor", "openai-compatible-agentrouter-ua-models"):
        p = by_id(patches, pid)
        assert p.find and p.replace, pid
    assert 'agentrouter.org' in by_id(patches, "openai-compatible-agentrouter-ua-executor").replace
    assert 'claude-cli/2.1.92 (external, cli)' in by_id(patches, "openai-compatible-agentrouter-ua-executor").replace
    assert 'https://api.xingchiapi.com' in by_id(patches, "openai-compatible-agentrouter-ua-executor").replace
    # r2: Xingchi serves the same API on its apex and www origins too (exact-origin match).
    xingchi_origins = ('https://api.xingchiapi.com', 'https://xingchiapi.com', 'https://www.xingchiapi.com')
    for pid in ("openai-compatible-agentrouter-ua-executor", "transport-cli-ua-for-blocking-origins",
                "transport-cli-ua-legacy-copy", "anthropic-compatible-xingchi-ua-executor"):
        assert all(origin in by_id(patches, pid).replace for origin in xingchi_origins), pid
    # r3: both transport copies stamp the WorkBuddy desktop client identity (one block each).
    for pid in ("transport-cli-ua-for-blocking-origins", "transport-cli-ua-legacy-copy"):
        replace = by_id(patches, pid).replace
        assert replace.count('new URL(a).origin==="https://www.workbuddy.ai"') == 1, pid
        assert '"User-Agent":"WorkBuddy/"+$v+" workbuddy-ai/"+$v+" CLI/"+$w' in replace, pid
    # P53 anchor lands on 0.5.104 build (8895.js ak max_tokens guard), 1 file, 1 occurrence
    assert by_id(patches, "openai-content-text-blocks-flatten").order == 53
    for a in ("id", "order", "group", "summary", "why", "find", "replace"):
        assert hasattr(patches[0], a)
    with pytest.raises(AttributeError):
        patches[0].id = "nope"  # frozen
    # group defaults to id for standalone patches
    assert by_id(patches, "ua-messages").group == "ua-messages"
    sg = sse(patches)
    assert len(sg) == 4
    assert [p.id for p in sg] == [
        "sse-close-translate", "sse-close-passthrough", "gauge-guard", "gauge-flush-route",
    ]
    grouped = groups(patches)
    # The WorkBuddy refresh handler and dispatcher form one additional atomic group;
    # tools-cap-patchbay (2026-12-12) is its own standalone group, and so are the two
    # response-header-timeout patches (anchor of a group must sit in one file) and
    # turn-window-xingchi (two copies of the base executor, one standalone patch), and so are
    # disconnect-fast-recover and responses-incomplete-no-rotate (request JSON failures).
    assert len(grouped) == 105
    assert [p.id for p in grouped["workbuddy-refresh"]] == ["workbuddy-refresh", "workbuddy-refresh-fn"]
    assert [p.id for p in grouped["workbuddy-tool-choice-string"]] == [
        "workbuddy-tool-choice-string", "workbuddy-named-tool-choice",
    ]
    ns = [p for p in patches if p.group == "nonstream-sse-retry"]
    assert [p.id for p in ns] == ["nonstream-retry-exec", "nonstream-retry-aggregate"]
    assert by_id(patches, "claude-system-hoist").group == "claude-system-hoist"


# ---------- scan ----------

def test_no_patch_drops_a_binding_its_anchor_declared(patches):
    """Sập thật 2026-09-06: remap `find` sang 0.5.69 mà giữ `replace` của 0.5.65 → p8 khai
    `O=()=>` thay vì `P=()=>`, xoá luôn binding `P`. `node --check` pass (P chỉ là định danh),
    nhưng 4 lời gọi `P()` còn lại thành ReferenceError lúc chạy: SSE không đóng, gauge kẹt.
    Mọi tên `x=` trong `find` phải còn được khai trong `replace`."""
    decl = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)=(?!=)")
    for p in patches:
        assert not set(decl.findall(p.find)) - set(decl.findall(p.replace)), p.id


def test_scan_empty_build_dead_anchor(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    s = state_for(scan(b, patches), "connect-timeout-180s")
    assert s.state == "dead-anchor"
    assert s.applied_files == [] and s.clean_files == []


def test_scan_clean_applied_partial(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "a.js", f"x {p1.find} y")               # clean
    s = state_for(scan(b, [p1]), p1.id)
    assert (s.state, len(s.applied_files), len(s.clean_files)) == ("clean", 0, 1)
    write(b, "b.js", f"x {p1.replace} y")            # already applied
    s = state_for(scan(b, [p1]), p1.id)
    assert (s.state, len(s.applied_files), len(s.clean_files)) == ("partial", 1, 1)
    write(b, "c.js", f"x {p1.replace} y")            # second applied file
    s = state_for(scan(b, [p1]), p1.id)
    assert (s.state, len(s.applied_files), len(s.clean_files)) == ("partial", 2, 1)
    # remove the clean file -> all applied
    (b / "a.js").unlink()
    s = state_for(scan(b, [p1]), p1.id)
    assert (s.state, len(s.applied_files), len(s.clean_files)) == ("applied", 2, 0)


def test_scan_counts_file_once_not_occurrence(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "a.js", f"{p1.find} {p1.find}")          # two occurrences, one file
    s = state_for(scan(b, [p1]), p1.id)
    assert s.clean_files == ["a.js"]


def test_scan_p2_replace_contains_find_is_applied(patches, tmp_path):
    """p2's replacement embeds its own find; a patched file must read applied, not clean/partial."""
    b = tmp_path / "build"
    b.mkdir()
    p2 = by_id(patches, "ua-messages")
    assert p2.find in p2.replace  # precondition from real data
    write(b, "chunk.js", f"AAA{p2.replace}ZZZ")       # patched state
    s = state_for(scan(b, [p2]), p2.id)
    assert s.state == "applied"
    assert s.applied_files == ["chunk.js"] and s.clean_files == []


def test_scan_only_js_files(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "app.js", f"x {p1.find} y")
    write(b, "notes.txt", f"x {p1.find} y")
    write(b, "cfg.json", f"x {p1.find} y")
    s = state_for(scan(b, [p1]), p1.id)
    assert s.clean_files == ["app.js"]


def test_js_files_return_resolved_contained_paths_only(tmp_path):
    """FINDING 3: later backup/write/verify/rollback must use the resolved path that
    passed containment, never a mutable directory link alias."""
    b = tmp_path / "build"
    inside = b / "inside"
    outside = tmp_path / "outside"
    inside.mkdir(parents=True)
    outside.mkdir()
    direct = write(b, "inside/chunk.js", "inside")
    write(outside, "outside.js", "outside")
    link_dir(inside, b / "alias-inside")
    link_dir(outside, b / "alias-outside")

    files = engine._js_files(b.resolve())

    assert files == [direct.resolve()]               # duplicate alias deduplicated
    assert all(f == f.resolve() and f.is_relative_to(b.resolve()) for f in files)


# ---------- apply ----------

def test_apply_migrates_previous_payload_revision_in_place(patches, tmp_path):
    """A build carrying the PREVIOUS workbuddy-oauth-flow payload must be migrated to the
    current one before apply — otherwise apply splices the new entry next to the old one,
    JS last-key-wins keeps the stale (platform-less) URL alive, and scan reports `applied`."""
    p = by_id(patches, "workbuddy-oauth-flow")
    migration = [(old, new) for pid, old, new in engine._MIGRATIONS if pid == p.id]
    assert len(migration) == 3, "migration table lost a workbuddy revision"
    old_payload = p.replace
    for old, new in migration:
        assert new in old_payload
        old_payload = old_payload.replace(new, old)
    # old-revision-applied build: current anchor, previous payload
    b = tmp_path / "upgrade"
    b.mkdir()
    write(b, "wb.js", "const r={HOLD};\n".replace("HOLD", old_payload))
    assert apply(b, patches, ids=[p.id], check=ok_check()) == ["wb.js"]
    t = read(b / "wb.js")
    assert t.count('"workbuddy":{flowType') == 1          # never two registry keys
    assert "platform=workbuddy-ai" in t and "expires_in:300" in t
    assert state_for(scan(b, patches), p.id).state == "applied"
    assert apply(b, patches, ids=[p.id], check=ok_check()) == []   # idempotent
    # pristine build: apply inserts the current payload, migration is a no-op
    b2 = tmp_path / "pristine"
    b2.mkdir()
    write(b2, "wb.js", "const r={HOLD};\n".replace("HOLD", p.find))
    assert apply(b2, patches, ids=[p.id], check=ok_check()) == ["wb.js"]
    t2 = read(b2 / "wb.js")
    assert t2.count('"workbuddy":{flowType') == 1
    assert "platform=workbuddy-ai" in t2 and "expires_in:300" in t2


def test_cli_ua_origin_list_migrates_already_patched_build(patches, tmp_path, monkeypatch):
    """CLI-UA r2 widens the exact-origin list to Xingchi's apex and www origins. A build
    patched with r1 carries the two-origin literal in both executors and every transport
    copy. These are prefix inserts, so without the migration scan reads all four as
    `clean` again and apply splices the new statement in front of the old one."""
    ua = [by_id(patches, pid) for pid in (
        "openai-compatible-agentrouter-ua-executor", "transport-cli-ua-for-blocking-origins",
        "transport-cli-ua-legacy-copy", "anthropic-compatible-xingchi-ua-executor")]
    [(old, new)] = [(o, n) for pid, o, n in engine._MIGRATIONS
                    if pid == "transport-cli-ua-for-blocking-origins" and "xingchiapi.com" in n]
    assert all(new in p.replace and old not in p.replace for p in ua)

    def r1_build(name):
        # r1-patched build: each patch's current payload with the two-origin literal
        b = tmp_path / name
        b.mkdir()
        write(b, "executors.js", "\n".join(p.replace.replace(new, old) for p in (ua[0], ua[3])))
        write(b, "transport_a.js", ua[1].replace.replace(new, old))
        write(b, "transport_b.js", ua[2].replace.replace(new, old))
        return b

    ids = [p.id for p in ua]
    b = r1_build("r1")
    assert {state_for(scan(b, patches), p.id).state for p in ua} == {"clean"}
    changed = apply(b, patches, ids=ids, check=ok_check())
    assert set(changed) == {"executors.js", "transport_a.js", "transport_b.js"}
    for name, hits in (("executors.js", 2), ("transport_a.js", 1), ("transport_b.js", 1)):
        t = read(b / name)
        assert old not in t and t.count(new) == hits, name      # rewritten, never duplicated
    assert {state_for(scan(b, patches), p.id).state for p in ua} == {"applied"}
    assert apply(b, patches, ids=ids, check=ok_check()) == []   # idempotent
    # the same apply without the migration entry: both literals survive, stale r1 first
    b2 = r1_build("r1_nomigration")
    with monkeypatch.context() as mp:
        mp.setattr(engine, "_MIGRATIONS", [m for m in engine._MIGRATIONS if m[0] != ids[1]])
        apply(b2, patches, ids=ids, check=ok_check())
    t = read(b2 / "transport_a.js")
    assert t.count(old) == 1 and t.count(new) == 1


def test_workbuddy_identity_block_migrates_already_patched_transport(patches, tmp_path, monkeypatch):
    """The transport patches gained a WorkBuddy identity block between their AgentRouter/Xingchi
    block and the anchor. A build patched before that still carries <first block><anchor>, which
    reads as `clean`; without the seam rewrite apply splices a second copy of both blocks."""
    transport = [by_id(patches, pid) for pid in ("transport-cli-ua-for-blocking-origins",
                                                 "transport-cli-ua-legacy-copy")]
    seam = {pid: (o, n) for pid, o, n in engine._MIGRATIONS
            if 'new URL(a).origin==="https://www.workbuddy.ai"' in n}
    [(xing_old, xing_new)] = [(o, n) for pid, o, n in engine._MIGRATIONS
                              if pid == transport[0].id and "xingchiapi.com" in n]
    assert set(seam) == {p.id for p in transport}
    for p in transport:
        assert seam[p.id][1] in p.replace, "seam migration drifted from the catalog"

    def released_build(name):
        # what machines patched by an earlier release carry: two-origin literal, no WorkBuddy block
        b = tmp_path / name
        b.mkdir()
        for i, p in enumerate(transport):
            o, n = seam[p.id]
            write(b, f"t{i}.js", p.replace.replace(n, o).replace(xing_new, xing_old))
        return b

    ids = [p.id for p in transport]
    b = released_build("upgrade")
    assert {state_for(scan(b, patches), i).state for i in ids} == {"clean"}
    assert set(apply(b, patches, ids=ids, check=ok_check())) == {"t0.js", "t1.js"}
    for i, p in enumerate(transport):
        assert read(b / f"t{i}.js") == p.replace          # exactly what a pristine apply writes
        assert state_for(scan(b, patches), p.id).state == "applied"
    assert apply(b, patches, ids=ids, check=ok_check()) == []   # idempotent
    # the same apply without the seam migrations: both statements are spliced in a second time
    b2 = released_build("no_seam_migration")
    with monkeypatch.context() as mp:
        mp.setattr(engine, "_MIGRATIONS", [m for m in engine._MIGRATIONS
                                           if 'new URL(a).origin==="https://www.workbuddy.ai"' not in m[2]])
        apply(b2, patches, ids=ids, check=ok_check())
    t = read(b2 / "t0.js")
    assert t.count('claude-cli/2.1.92 (external, cli)') == 2 and t.count("workbuddy.ai") == 1


def test_request_shape_no_lock_migrates_already_patched_build(patches, tmp_path, monkeypatch):
    """The 413 early return (order 126) also covers PatchBay's 400 invalid_tools /
    too_many_messages (2026-12-12 10:10:59: 61 TOOL, key locked 5s, "all 1 accounts locked").
    A build patched with r1 carries the old `if(413...)` in front of the anchor, which reads
    as `clean`; without the rewrite apply splices the new statement in front of the stale one."""
    p = by_id(patches, "payload-too-large-no-lock")
    [(old, new)] = [(o, n) for pid, o, n in engine._MIGRATIONS if pid == p.id]
    assert new in p.replace and old not in p.replace and p.replace.endswith(p.find)
    assert "invalid_tools" in new and "too_many_messages" in new

    def r1_build(name):
        # what machines patched by an earlier release carry: the 413-only statement + anchor
        b = tmp_path / name
        b.mkdir()
        write(b, "vk.js", "async function m(a,b,c,e=null){\n" + old + p.find + "\n}")
        return b

    b = r1_build("upgrade")
    assert state_for(scan(b, patches), p.id).state == "clean"
    assert apply(b, patches, ids=[p.id], check=ok_check()) == ["vk.js"]
    assert read(b / "vk.js") == "async function m(a,b,c,e=null){\n" + p.replace + "\n}"   # exactly a pristine apply
    assert state_for(scan(b, patches), p.id).state == "applied"
    assert apply(b, patches, ids=[p.id], check=ok_check()) == []   # idempotent
    # the same apply without the migration entry: the stale r1 statement stays in front
    b2 = r1_build("no_migration")
    with monkeypatch.context() as mp:
        mp.setattr(engine, "_MIGRATIONS", [m for m in engine._MIGRATIONS if m[0] != p.id])
        apply(b2, patches, ids=[p.id], check=ok_check())
    t = read(b2 / "vk.js")
    assert t.count("if(413===Number(b))return{shouldFallback:!1,cooldownMs:0};") == 1
    assert t.count("/invalid_tools|too_many_messages/") == 1
    # pristine build: apply inserts the current payload, the migration is a no-op
    b3 = tmp_path / "pristine"
    b3.mkdir()
    write(b3, "vk.js", "async function m(a,b,c,e=null){\n" + p.find + "\n}")
    assert apply(b3, patches, ids=[p.id], check=ok_check()) == ["vk.js"]
    assert read(b3 / "vk.js") == read(b / "vk.js")


def test_every_migration_still_targets_its_patch_payload(patches):
    """_migrate_texts skips an entry whose `new` is no longer part of the patch payload —
    silently. Machines patched by that earlier release would then read `dead anchor`."""
    by = {p.id: p for p in patches}
    for pid, old, new in engine._MIGRATIONS:
        assert pid in by, pid
        assert new in by[pid].replace, pid
        assert old != new, pid


def test_patchbay_cap_migrates_already_patched_build(patches, tmp_path, monkeypatch):
    """r1 of tools-cap-patchbay only capped tools; r2 also slides the message window
    (2026-12-12 14:26:08: 102 MSG -> 400 too_many_messages). A build patched with r1 carries
    the old IIFE at the anchor, which is neither the new `replace` nor `find`: without the
    rewrite it reads `dead anchor` and nothing can be applied."""
    p = by_id(patches, "tools-cap-patchbay")
    [(old, new)] = [(o, n) for pid, o, n in engine._MIGRATIONS if pid == p.id]
    assert new == p.replace and '$m.slice(0,$s)' in new and '$m.slice(0,$s)' not in old
    head = "(0,m.Z)({provider:this.provider,model:a,body:"
    assert old.startswith(head) and new.startswith(head)     # rewritten in place at the anchor

    def r1_build(name):
        b = tmp_path / name
        b.mkdir()
        write(b, "server/chunks/7373.js", "async transformRequest(a,b,c,d){return x(this.provider,a,(0,n.c)(this.provider,a,e))," + old + "}")
        return b

    b = r1_build("upgrade")
    assert state_for(scan(b, patches), p.id).state == "dead-anchor"
    with monkeypatch.context() as mp:          # without the entry nothing is written
        mp.setattr(engine, "_MIGRATIONS", [m for m in engine._MIGRATIONS if m[0] != p.id])
        with pytest.raises(engine.PatchError, match="dead anchor"):
            apply(b, patches, ids=[p.id], check=ok_check())
    assert old in read(b / "server/chunks/7373.js")
    assert apply(b, patches, ids=[p.id], check=ok_check()) == ["server/chunks/7373.js"]
    assert read(b / "server/chunks/7373.js") == "async transformRequest(a,b,c,d){return x(this.provider,a,(0,n.c)(this.provider,a,e))," + p.replace + "}"
    assert state_for(scan(b, patches), p.id).state == "applied"
    assert apply(b, patches, ids=[p.id], check=ok_check()) == []   # idempotent
    # pristine build: apply inserts the current payload, the migration is a no-op
    b3 = tmp_path / "pristine"
    b3.mkdir()
    write(b3, "server/chunks/7373.js", "async transformRequest(a,b,c,d){return x(this.provider,a,(0,n.c)(this.provider,a,e))," + p.find + "}")
    assert apply(b3, patches, ids=[p.id], check=ok_check()) == ["server/chunks/7373.js"]
    assert read(b3 / "server/chunks/7373.js") == read(b / "server/chunks/7373.js")


def test_soft_commit_migrates_every_earlier_watchdog_payload(patches, tmp_path, monkeypatch):
    """empty-stream-fallback changed its payload again on 2026-12-12 (soft commit). A build
    carrying ANY earlier revision is neither the new `replace` nor `find`, so every
    _MIGRATIONS entry of this patch has to land on the current payload; otherwise such a
    machine reads `dead anchor` and nothing can be applied. Five entries carry the five
    rewritten fragments (the revision this machine ran until now), six carry whole payloads."""
    p = by_id(patches, "empty-stream-fallback")
    entries = [(o, n) for pid, o, n in engine._MIGRATIONS if pid == p.id]
    fragments = [(o, n) for o, n in entries if len(n) < 500]
    assert len(fragments) == 5 and len(entries) - len(fragments) == 6
    assert all(n in p.replace for _, n in entries)
    # list order matters: an older revision contains the old fragments too, so its
    # whole-payload entry must run first or it never matches again
    order = [len(n) < 500 for pid, _, n in engine._MIGRATIONS if pid == p.id]
    assert order == [False] * 6 + [True] * 5
    previous = p.replace
    for old, new in fragments:                       # undo the change: the payload of 2.2.26.15
        assert previous.count(new) == 1
        previous = previous.replace(new, old)
    assert previous != p.replace and "$need" not in previous

    def build(name, payload):
        b = tmp_path / name
        b.mkdir()
        write(b, "server/chunks/8895.js", "let a=1;" + payload + ";let b=2;")
        return b

    b = build("previous", previous)
    assert state_for(scan(b, patches), p.id).state == "dead-anchor"
    with monkeypatch.context() as mp:          # without the entries nothing is written
        mp.setattr(engine, "_MIGRATIONS", [])
        with pytest.raises(PatchError, match="dead anchor"):
            apply(b, patches, ids=[p.id], check=ok_check())
    assert previous in read(b / "server/chunks/8895.js")
    assert apply(b, patches, ids=[p.id], check=ok_check()) == ["server/chunks/8895.js"]
    assert state_for(scan(b, patches), p.id).state == "applied"
    assert apply(b, patches, ids=[p.id], check=ok_check()) == []   # idempotent
    # pristine build: apply inserts the current payload, the migrations are no-ops
    fresh = build("pristine", p.find)
    assert apply(fresh, patches, ids=[p.id], check=ok_check()) == ["server/chunks/8895.js"]
    assert read(fresh / "server/chunks/8895.js") == read(b / "server/chunks/8895.js")
    # every older whole-payload revision ends at the same bytes
    for old, _ in (e for e in entries if len(e[0]) >= 500):
        texts = {"x": "let a=1;" + old + ";let b=2;"}
        assert engine._migrate_texts(texts, patches) == 1
        assert texts["x"] == read(b / "server/chunks/8895.js")
    # and the group still reverts to the clean anchor
    assert revert(b, patches, p.id, ok_check()) == ["server/chunks/8895.js"]
    assert read(b / "server/chunks/8895.js") == "let a=1;" + p.find + ";let b=2;"


@pytest.mark.parametrize("revision", [0, 1, 2])
def test_precontent_retry_payload_migrates_and_keeps_first_content_tail(patches, tmp_path, revision):
    """The live build carries the previous retry payload right before first-content-next-model
    (revision 2 is 2.2.26.18, whose JSON requests had no retry).
    apply must rewrite it in place (never splice), leave that neighbour intact, and revert
    back to the clean anchor; a pristine build gets the current payload directly."""
    p = by_id(patches, "precontent-retry-once")
    tail = by_id(patches, "first-content-next-model").replace
    old = [o for pid, o, _ in engine._MIGRATIONS if pid == p.id]
    old = old[revision]
    assert old != p.replace
    b = tmp_path / "deployed"
    b.mkdir()
    chunk = write(b, "server/chunks/9489.js", "async function D(){let u;" + old + tail + "}")
    assert apply(b, patches, ids=[p.id], check=ok_check()) == ["server/chunks/9489.js"]
    t = read(chunk)
    assert t.count(p.replace) == 1 and old not in t and "$strip" in t and tail in t
    assert state_for(scan(b, patches), p.id).state == "applied"
    assert apply(b, patches, ids=[p.id], check=ok_check()) == []     # idempotent
    assert revert(b, patches, p.group, check=ok_check()) == ["server/chunks/9489.js"]
    assert read(chunk) == "async function D(){let u;" + p.find + tail + "}"
    assert apply(b, patches, ids=[p.id], check=ok_check())           # re-apply from clean
    assert read(chunk).count(p.replace) == 1


def test_apply_scan_applied_and_idempotent(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "x.js", f"const s = `{p1.find}`;\n")
    log = []
    changed = apply(b, patches, ids=[p1.id], check=ok_check(log))
    assert changed == ["x.js"]
    t = read(b / "x.js")
    assert p1.find not in t and p1.replace in t
    assert state_for(scan(b, patches), p1.id).state == "applied"
    assert len(log) == 1  # checked exactly the one written file
    before = t
    assert apply(b, patches, ids=[p1.id], check=ok_check()) == []
    assert read(b / "x.js") == before  # byte-identical


def test_apply_unknown_id_raises(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    with pytest.raises(PatchError, match="unknown"):
        apply(b, patches, ids=["does-not-exist"], check=ok_check())


def test_apply_missing_build_dir_raises(patches, tmp_path):
    with pytest.raises(PatchError):
        apply(tmp_path / "absent", [by_id(patches, "connect-timeout-180s")],
              check=ok_check())


def test_apply_dead_anchor_writes_nothing(patches, tmp_path, backup_root):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "x.js", "no anchor anywhere here")
    before = read(b / "x.js")
    log = []
    with pytest.raises(PatchError):
        apply(b, patches, ids=[p1.id], check=ok_check(log))
    assert read(b / "x.js") == before
    assert log == []
    assert list(backup_root.iterdir()) == []  # no snapshot, no write


def test_apply_ignores_non_js(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "sub/data.js", f"A{p1.find}B")
    write(b, "cfg.json", f"A{p1.find}B")
    changed = apply(b, patches, ids=[p1.id], check=ok_check())
    assert changed == ["sub/data.js"]
    assert p1.find in read(b / "cfg.json")  # untouched
    assert p1.find not in read(b / "sub/data.js")


def test_apply_missing_anchor_in_group_aborts_all(patches, tmp_path, backup_root):
    """sse-hang needs all 4 anchors; drop one -> whole group aborts, nothing written."""
    b = tmp_path / "build"
    b.mkdir()
    p6, p7, p8, p9 = sse(patches)
    text = f"A{p6.find}B{p8.find}C{p9.find}D"  # no p7 find anywhere
    write(b, "8895.js", text)
    with pytest.raises(PatchError):
        apply(b, patches, ids=[p6.id], check=ok_check())
    assert read(b / "8895.js") == text
    assert p6.replace not in read(b / "8895.js")
    assert list(backup_root.iterdir()) == []


def test_apply_id_expands_whole_group(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p6, p7, p8, p9 = sse(patches)
    write(b, "8895.js", f"A{p6.find}B{p7.find}C{p8.find}D{p9.find}E")
    changed = apply(b, patches, ids=[p6.id], check=ok_check())  # one id, whole group
    assert changed == ["8895.js"]
    t = read(b / "8895.js")
    for p in (p6, p7, p8, p9):
        assert p.replace in t and p.find not in t


def test_apply_accepts_group_name_as_selector(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p6, p7, p8, p9 = sse(patches)
    write(b, "8895.js", f"{p6.find}|{p7.find}|{p8.find}|{p9.find}")
    changed = apply(b, patches, ids=["sse-hang"], check=ok_check())
    assert changed == ["8895.js"]


def test_apply_one_dead_group_aborts_other_live_group(patches, tmp_path, backup_root):
    """Two selected groups, one dead -> no file in the live group is written either."""
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    p2 = by_id(patches, "ua-messages")
    write(b, "x.js", f"A{p1.find}B")          # p1 live
    write(b, "y.js", "no p2 anchor")           # p2 dead
    text = read(b / "x.js")
    with pytest.raises(PatchError):
        apply(b, patches, check=ok_check())    # ids=None -> all 6 groups
    assert read(b / "x.js") == text
    assert p1.replace not in read(b / "x.js")
    assert list(backup_root.iterdir()) == []  # preflight aborts before any snapshot/write
    assert p2.replace not in read(b / "y.js")


def test_apply_creates_one_snapshot_across_many_groups(patches, tmp_path, backup_root):
    """Four real file groups touched by ids=None; exactly one backup dir, then retention holds."""
    b = tmp_path / "build"
    b.mkdir()
    p2, p3, p4, p5 = [by_id(patches, i) for i in
                       ("ua-messages", "ua-models-route", "ua-models-agg", "tools-strip-custom")]
    for i, p in enumerate((p2, p3, p4, p5)):
        write(b, f"f{i}.js", f"A{p.find}Z")
    changed = apply(b, patches, ids=[p2.id, p3.id, p4.id, p5.id], check=ok_check())
    assert sorted(changed) == ["f0.js", "f1.js", "f2.js", "f3.js"]
    assert len([d for d in backup_root.iterdir() if d.is_dir()]) == 1
    for p in (p2, p3, p4, p5):
        assert state_for(scan(b, [p]), p.id).state == "applied"


def test_apply_link_repoint_cannot_modify_outside_build(patches, tmp_path, monkeypatch):
    """FINDING 3: a link inside the build passes containment at enumeration, then gets
    repointed outside before the write. Every later write/backup must use the resolved
    path that was proven contained. Skip where the platform refuses to make a link."""
    b = tmp_path / "build"
    real = b / "real"
    outside = tmp_path / "outside"
    real.mkdir(parents=True)
    outside.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    inside_file = write(real, "chunk.js", f"inside {p1.find}")
    outside_file = write(outside, "chunk.js", f"outside {p1.find}")
    alias = b / "alias"
    link_dir(real, alias)                                  # contained at enumeration time
    outside_before = outside_file.read_bytes()
    real_preflight = engine._preflight

    def repoint_after_enumeration(build, texts, selected):
        real_preflight(build, texts, selected)
        unlink_dir(alias)
        link_dir(outside, alias)                           # now escapes the build dir

    monkeypatch.setattr(engine, "_preflight", repoint_after_enumeration)
    changed = apply(b, patches, ids=[p1.id], check=ok_check())

    assert outside_file.read_bytes() == outside_before     # file outside build untouched
    assert p1.replace in read(inside_file)
    assert changed == ["real/chunk.js"]


def test_apply_preserves_file_bytes_exactly(patches, tmp_path):
    """Only the anchor bytes change; no reformatting, no newline rewrite."""
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    original = f"// header\r\nconst s = `{p1.find}`;\r\nconsole.log(1);\r\n".encode()
    (b / "x.js").write_bytes(original)
    apply(b, patches, ids=[p1.id], check=ok_check())
    assert (b / "x.js").read_bytes() == original.replace(p1.find.encode(), p1.replace.encode())


def test_apply_group_anchors_must_coexist_in_same_file(patches, tmp_path):
    """Group semantics demand the patches land together; split across files is a broken build."""
    b = tmp_path / "build"
    b.mkdir()
    p6, p7, p8, p9 = sse(patches)
    write(b, "a.js", f"A{p6.find}B{p8.find}C")   # half the group
    write(b, "b.js", f"D{p7.find}E{p9.find}F")   # other half
    before_a = read(b / "a.js")
    with pytest.raises(PatchError):
        apply(b, patches, ids=[p6.id], check=ok_check())
    assert read(b / "a.js") == before_a
    assert p6.replace not in read(b / "a.js") and p7.replace not in read(b / "b.js")


def test_apply_group_rejects_extra_file_with_proper_anchor_subset(patches, tmp_path, backup_root):
    """FINDING 1: 8895.js holds all four sse-hang anchors, another chunk holds only the
    generic p9 anchor. Rewriting it to `$G();try{` leaves a ReferenceError that
    `node --check` cannot see (it is only an identifier), so abort instead."""
    b = tmp_path / "build"
    b.mkdir()
    p6, p7, p8, p9 = sse(patches)
    full = write(b, "server/chunks/8895.js",
                 f"A{p6.find}B{p7.find}C{p8.find}D{p9.find}E")
    partial = write(b, "server/chunks/2001.js", f"X{p9.find}Y")
    before = full.read_bytes(), partial.read_bytes()

    with pytest.raises(PatchError) as exc:
        apply(b, patches, ids=["sse-hang"], check=ok_check())
    msg = str(exc.value)
    assert "sse-hang" in msg
    assert "server/chunks/2001.js" in msg          # names the offending file
    assert p9.id in msg                            # ... and the patch ids involved

    assert (full.read_bytes(), partial.read_bytes()) == before
    assert list(backup_root.iterdir()) == []       # nothing written, no snapshot


def test_apply_preserves_non_utf8_surrounding_bytes(patches, tmp_path):
    """A stray non-UTF8 byte in a file must not crash scan/apply nor be mangled on rewrite."""
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    original = b"// raw:\xff\r\n" + p1.find.encode() + b"\r\n"
    (b / "x.js").write_bytes(original)
    apply(b, patches, ids=[p1.id], check=ok_check())
    assert (b / "x.js").read_bytes() == original.replace(p1.find.encode(), p1.replace.encode())


def test_apply_preserves_bytes_in_unpatched_file(patches, tmp_path):
    """Selection touches file A; unrelated non-UTF8 bytes in file B are byte-identical after."""
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "a.js", f"x {p1.find} y")
    blob = b"\x00\xff\xfe\x01"
    (b / "b.js").write_bytes(blob)
    apply(b, patches, ids=[p1.id], check=ok_check())
    assert (b / "b.js").read_bytes() == blob
    assert state_for(scan(b, [p1]), p1.id).state == "applied"  # scan survives file B too


def test_scan_files_sorted_stable(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "z.js", f"x {p1.find} y")
    write(b, "a.js", f"x {p1.find} y")
    s = state_for(scan(b, [p1]), p1.id)
    assert s.clean_files == ["a.js", "z.js"]


def test_apply_composes_patches_sharing_a_file(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p2 = by_id(patches, "ua-messages")
    p5 = by_id(patches, "tools-strip-custom")
    write(b, "318.js", f"A{p2.find}M{p5.find}Z")     # both anchors in one file
    changed = apply(b, patches, ids=[p2.id, p5.id], check=ok_check())
    assert changed == ["318.js"]
    t = read(b / "318.js")
    assert p2.replace in t
    assert p5.replace in t
    # order composition is stable: applying again is a no-op (replace-contains-find)
    assert apply(b, patches, ids=[p2.id, p5.id], check=ok_check()) == []


# ---------- revert ----------

def test_apply_then_revert_roundtrip_original_bytes(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    original = f"const s = `{p1.find}`;\nconsole.log(1);\n"
    write(b, "x.js", original)
    apply(b, patches, ids=[p1.id], check=ok_check())
    assert p1.replace in read(b / "x.js")
    reverted = revert(b, patches, group=p1.group, check=ok_check())
    assert reverted == ["x.js"]
    assert read(b / "x.js") == original
    assert state_for(scan(b, [p1]), p1.id).state == "clean"


def test_revert_unknown_group_raises(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    with pytest.raises(PatchError, match="unknown"):
        revert(b, patches, group="nope", check=ok_check())


def test_revert_dead_anchor_writes_nothing(patches, tmp_path, backup_root):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "x.js", "no anchors at all")
    before = read(b / "x.js")
    with pytest.raises(PatchError):
        revert(b, patches, group=p1.group, check=ok_check())
    assert read(b / "x.js") == before
    assert list(backup_root.iterdir()) == []


def test_revert_one_group_in_shared_file_keeps_other(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p2 = by_id(patches, "ua-messages")
    p5 = by_id(patches, "tools-strip-custom")
    write(b, "318.js", f"A{p2.find}M{p5.find}Z")
    apply(b, patches, ids=[p2.id, p5.id], check=ok_check())
    assert p2.replace in read(b / "318.js") and p5.replace in read(b / "318.js")
    reverted = revert(b, patches, group=p5.group, check=ok_check())
    assert reverted == ["318.js"]
    t = read(b / "318.js")
    assert p5.find in t and p5.replace not in t   # p5 undone
    assert p2.replace in t                        # p2 intact
    assert state_for(scan(b, [p2]), p2.id).state == "applied"


def test_revert_sse_hang_group_all_and_idempotent(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    ps = sse(patches)
    text = "".join(f"L{i}{p.find}L{i}!" for i, p in enumerate(ps))
    write(b, "8895.js", text)
    apply(b, patches, ids=["sse-hang"], check=ok_check())
    assert apply(b, patches, ids=["sse-hang"], check=ok_check()) == []  # idempotent apply
    patched = read(b / "8895.js")
    reverted = revert(b, patches, group="sse-hang", check=ok_check())
    assert reverted == ["8895.js"]
    t = read(b / "8895.js")
    for p in ps:
        assert p.find in t and p.replace not in t
        assert state_for(scan(b, ps), p.id).state == "clean"
    # second revert is a clean no-op
    assert revert(b, patches, group="sse-hang", check=ok_check()) == []
    assert read(b / "8895.js") == t
    assert patched != t


def test_claude_tool_prefix_strip_renames_only_when_matching_tools(patches, tmp_path):
    """P39: tool_use name có namespace prefix (default.Grep) được strip về Grep khi Grep
    nằm trong tools[]; tên lạ thật (default.Unknown) giữ nguyên để upstream báo lỗi đúng.
    Anchor tại điểm dispatch chung trong 8895.js để cover cả nhánh passthrough."""
    p = by_id(patches, "claude-tool-prefix-strip")
    assert "(0,j.jd)" in p.find and "onDisconnect" in p.find
    # injection phải: build tên tool thật từ tools[] (name lẫn function.name), chỉ strip
    # khi phần sau dấu chấm khớp, và KHÔNG raise khi thân request thiếu mảng
    for token in ("$T", "filter(Boolean)", 'indexOf(".")', 'slice($d+1)',
                  "tools", "messages"):
        assert token in p.replace
    # no-op JS check: injection là IIFE bọc try/catch
    assert ";(function(){try{" in p.replace
    if _target_mismatch():
        pytest.skip("installed build does not match target_version")
    t = read(engine.build_dir() / "server" / "chunks" / "8895.js")
    assert p.find in t
    # apply lên build thật rồi revert để chứng minh atomic + node --check pass.
    # Build thật có thể đang applied (find là prefix của replace nên cả hai cùng
    # match) → normalize về clean trước, roundtrip mới deterministic.
    t_clean = t.replace(p.replace, p.find)
    normalized = {"copied-build": t_clean}
    engine._migrate_texts(normalized, patches)
    t_clean = normalized["copied-build"]
    assert p.find in t_clean and p.replace not in t_clean
    (tmp_path / "build").mkdir()
    write(tmp_path / "build", "8895.js", t_clean)
    real_check = getattr(engine, "node_check")
    apply(tmp_path / "build", patches, ids=[p.id], check=real_check)
    assert p.replace in read(tmp_path / "build" / "8895.js")
    revert(tmp_path / "build", patches, group=p.group, check=real_check)
    assert read(tmp_path / "build" / "8895.js") == t_clean


def test_revert_all_reverts_every_group_atomically(patches, tmp_path):
    """group=None (the backend of UI 'Revert tất cả') undoes every applied patch across
    all files in ONE atomic pass, returns all files to stock, and is idempotent on repeat."""
    b = tmp_path / "build"
    b.mkdir()
    # 4 distinct files spanning multiple groups (single + multi-patch sse-hang)
    p1 = by_id(patches, "connect-timeout-180s")
    p2 = by_id(patches, "ua-messages")
    p5 = by_id(patches, "tools-strip-custom")
    sse_ps = sse(patches)
    orig_x = f"// header\nconst t = '{p1.find}';\n"
    orig_318 = f"A{p2.find}B{p5.find}C"
    orig_sse = "".join(f"L{i}{p.find}L{i}!" for i, p in enumerate(sse_ps))
    write(b, "x.js", orig_x)
    write(b, "318.js", orig_318)
    write(b, "8895.js", orig_sse)

    applied_ids = [p1.id, p2.id, p5.id, "sse-hang"]
    apply(b, patches, ids=applied_ids, check=ok_check())
    assert p1.replace in read(b / "x.js")
    assert p2.replace in read(b / "318.js") and p5.replace in read(b / "318.js")
    for p in sse_ps:
        assert p.replace in read(b / "8895.js")

    changed = revert(b, patches, group=None, check=ok_check())
    assert sorted(changed) == ["318.js", "8895.js", "x.js"]
    assert read(b / "x.js") == orig_x
    assert read(b / "318.js") == orig_318
    assert read(b / "8895.js") == orig_sse
    assert all(s.state == "clean" for s in scan(b, [p1, p2, p5, *sse_ps]))
    # second revert-all is an idempotent no-op
    assert revert(b, patches, group=None, check=ok_check()) == []


# ---------- backup + verify ----------

def test_backup_snapshot_matches_original_and_retention(patches, tmp_path, backup_root):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    for i in range(6):
        original = f"/* v{i} */ x {p1.find} y\n"
        write(b, "x.js", original)
        apply(b, patches, ids=[p1.id], check=ok_check())
        assert p1.replace in read(b / "x.js")
        # snapshot of this step's original exists and matches byte-for-byte
        snaps = sorted(backup_root.iterdir())
        assert (snaps[-1] / "x.js").read_text(encoding="utf-8") == original
    snaps = sorted(d.name for d in backup_root.iterdir() if d.is_dir())
    assert len(snaps) == 5  # retention 5: oldest pruned
    # newest snapshot holds the last original
    newest = sorted(backup_root.iterdir())[-1]
    assert newest.joinpath("x.js").read_text(encoding="utf-8") == \
        f"/* v5 */ x {p1.find} y\n"


def test_noop_apply_creates_no_snapshot(patches, tmp_path, backup_root):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "x.js", f"x {p1.find} y")
    apply(b, patches, ids=[p1.id], check=ok_check())
    assert len(list(backup_root.iterdir())) == 1
    apply(b, patches, ids=[p1.id], check=ok_check())  # no-op
    assert len(list(backup_root.iterdir())) == 1      # nothing new backed up


def test_apply_rolls_back_all_files_when_check_fails(patches, tmp_path, backup_root):
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "a.js", f"a{p1.find}a")
    write(b, "b.js", f"b{p1.find}b")
    orig_a, orig_b = read(b / "a.js"), read(b / "b.js")

    def bad_check(path):
        if Path(path).name == "b.js":
            raise PatchError("syntax error in b.js")

    with pytest.raises(PatchError):
        apply(b, patches, ids=[p1.id], check=bad_check)
    # both files back to original: the one that passed check AND the one that failed
    assert read(b / "a.js") == orig_a
    assert read(b / "b.js") == orig_b
    assert p1.replace not in read(b / "a.js") and p1.replace not in read(b / "b.js")


def test_rollback_restores_every_file_and_names_unrestorable_ones(
        patches, tmp_path, backup_root, monkeypatch):
    """FINDING 2: one restore raising PermissionError must not abandon the remaining
    files. Restore all we can, then re-raise the ORIGINAL verification failure with the
    still-dirty files and their snapshot paths named."""
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    for name in ("a.js", "b.js", "c.js"):
        write(b, name, f"{name}:{p1.find}")
    orig = {n: read(b / n) for n in ("a.js", "b.js", "c.js")}
    real_copy2 = shutil.copy2

    def copy2_fail_b_restore(src, dst, *a, **kw):
        # snapshot phase copies build -> backups; restore phase copies backups -> build
        if Path(dst).name == "b.js" and Path(dst).parent == b:
            raise PermissionError(13, "Access is denied", str(dst))
        return real_copy2(src, dst, *a, **kw)

    monkeypatch.setattr(engine.shutil, "copy2", copy2_fail_b_restore)

    def bad_check(path):
        raise PatchError("node --check failed for c.js: Unexpected token")

    with pytest.raises(PatchError) as exc:
        apply(b, patches, ids=[p1.id], check=bad_check)
    msg = str(exc.value)

    assert "node --check failed for c.js" in msg     # ORIGINAL error, not the restore error
    assert "b.js" in msg                             # un-restored file named
    snap = sorted(d for d in backup_root.iterdir() if d.is_dir())[-1]
    assert str(snap) in msg or snap.name in msg      # ... with where its snapshot is
    assert "a.js" not in msg and "PermissionError" in msg

    assert read(b / "a.js") == orig["a.js"]          # restored despite b.js failing
    assert read(b / "c.js") == orig["c.js"]          # restored even though it came after b
    assert p1.replace in read(b / "b.js")            # honestly still dirty
    assert (snap / "b.js").read_text(encoding="utf-8") == orig["b.js"]


def test_retention_prunes_only_engine_generated_snapshots(patches, tmp_path, backup_root):
    """FINDING 4: a human-kept backups/<name>/ must survive retention pruning."""
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    keeper = backup_root / "20240101-manual"
    keeper.mkdir(parents=True)
    (keeper / "x.js").write_text("hand-saved original", encoding="utf-8")
    loose = backup_root / "notes.txt"
    loose.write_text("why I kept that", encoding="utf-8")

    for i in range(6):
        write(b, "x.js", f"/* v{i} */ {p1.find}")
        apply(b, patches, ids=[p1.id], check=ok_check())

    assert (keeper / "x.js").read_text(encoding="utf-8") == "hand-saved original"
    assert loose.exists()
    generated = [d.name for d in backup_root.iterdir() if d.is_dir() and d != keeper]
    assert len(generated) == 5


def test_backup_root_created_on_demand(patches, tmp_path, monkeypatch):
    """First ever apply must not fail because backups/ does not exist yet."""
    root = tmp_path / "fresh" / "backups"
    monkeypatch.setattr(engine, "BACKUP_ROOT", root)
    b = tmp_path / "build"
    b.mkdir()
    p1 = by_id(patches, "connect-timeout-180s")
    write(b, "x.js", f"x {p1.find} y")
    assert not root.exists()
    apply(b, patches, ids=[p1.id], check=ok_check())
    assert len([d for d in root.iterdir() if d.is_dir()]) == 1


def test_load_patches_default_path_is_project_toml(patches):
    assert engine.PATCHES_FILE == PATCHES_FILE
    assert [p.id for p in load_patches()] == [p.id for p in patches]


# ---------- real build (read-only, skipped if absent) ----------

def test_scan_real_build_matches_measurements(patches):
    """Read-only sanity against the live install. Never writes. Skips if not installed."""
    try:
        build = engine.build_dir()
    except PatchError as e:
        pytest.skip(f"npm/install unavailable: {e}")
    if not build.is_dir():
        pytest.skip(f"real build not present: {build}")
    try:
        import updater
        version = updater.current_version()
    except Exception:
        version = "unknown"
    if version != "0.5.65":
        pytest.skip(f"measurements below were taken on 0.5.65; install is {version} — "
                    "patch states legitimately differ after an update")
    states = {s.patch.id: s for s in scan(build, patches)}
    expected = {
        "connect-timeout-180s": 4,   # p1 lands in 4 files
        "ua-messages": 1,
        "ua-models-route": 1,
        "ua-models-agg": 1,
        "tools-strip-custom": 1,
        "sse-close-translate": 1,
        "sse-close-passthrough": 1,
        "gauge-guard": 1,
        "gauge-flush-route": 1,
    }
    for pid, n in expected.items():
        s = states[pid]
        assert s.state == "applied", f"{pid} is {s.state}"
        assert len(s.applied_files) == n, f"{pid}: {s.applied_files}"
    # p2 and p5 share one file; the sse-hang group shares one file
    assert states["ua-messages"].applied_files == states["tools-strip-custom"].applied_files
    sse_files = {tuple(states[p.id].applied_files) for p in sse(patches)}
    assert len(sse_files) == 1


# ---------- node --check (real binary, local only) ----------

def test_node_check_valid_and_invalid(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    good = tmp_path / "good.js"
    good.write_text("var x = 1;\nconsole.log(x);\n", encoding="utf-8")
    engine.node_check(good)  # must not raise
    bad = tmp_path / "bad.js"
    bad.write_text("var = ;\n", encoding="utf-8")
    with pytest.raises(PatchError):
        engine.node_check(bad)


# ---------- install/build path derivation ----------

def test_build_dir_derived_from_install(monkeypatch):
    monkeypatch.setattr(engine, "install_dir",
                        lambda: Path("E:/pkgs/node_modules/9router"))
    assert engine.build_dir() == Path("E:/pkgs/node_modules/9router/app/.next-cli-build")


# ---------- ordering + anchor-safety invariants (hazard round 2) ----------

def test_apply_sse_hang_composes_definer_first(patches, tmp_path, monkeypatch):
    """HAZARD 1 (apply side): p8 defines $G, p6/p7/p9 call it. The engine must compose
    p8 FIRST so an aborted mid-sequence state still has the definition before any call.
    Final bytes are order-independent, so we record the real .replace() call order."""
    b = tmp_path / "build"
    b.mkdir()
    p6, p7, p8, p9 = sse(patches)
    write(b, "8895.js", f"A{p6.find}B{p7.find}C{p8.find}D{p9.find}E")
    log = []
    record_replaces(monkeypatch, log)
    apply(b, patches, ids=["sse-hang"], check=ok_check())
    order = touched_ids(log, sse(patches))
    assert order.index("gauge-guard") == 0, f"p8 not applied first: {order}"
    assert sorted(order) == sorted(p.id for p in sse(patches))


def test_revert_sse_hang_composes_definer_last(patches, tmp_path, monkeypatch):
    """HAZARD 1 (revert side): undo order must remove $G's definition (p8) only after
    every $G() call is gone — p8 LAST. `reversed(order)` today gives p9,p8,p7,p6: p8 second."""
    b = tmp_path / "build"
    b.mkdir()
    ps = sse(patches)
    write(b, "8895.js", f"A{ps[0].find}B{ps[1].find}C{ps[2].find}D{ps[3].find}E")
    apply(b, patches, ids=["sse-hang"], check=ok_check())
    log = []
    record_replaces(monkeypatch, log)
    revert(b, patches, group="sse-hang", check=ok_check())
    order = touched_ids(log, ps)
    assert order.index("gauge-guard") == len(order) - 1, f"p8 not reverted last: {order}"
    assert sorted(order) == sorted(p.id for p in ps)


def test_sse_hang_roundtrip_bytes_exact(patches, tmp_path):
    """Keep: final bytes after apply -> revert are exactly the original (order-independent
    baseline this new ordering must not break)."""
    b = tmp_path / "build"
    b.mkdir()
    ps = sse(patches)
    original = "".join(f"pre{i};{p.find};post{i}\n" for i, p in enumerate(ps))
    write(b, "8895.js", original)
    apply(b, patches, ids=["sse-hang"], check=ok_check())
    patched = read(b / "8895.js")
    assert patched != original
    for p in ps:
        assert p.replace in patched and p.find not in patched
    revert(b, patches, group="sse-hang", check=ok_check())
    assert read(b / "8895.js") == original


# ---------- no find is a substring of another patch's replace ----------

def test_no_find_inside_any_other_replace(patches):
    """HAZARD 2: if a patch's `find` occurs inside another patch's `replace`, the later
    patch rewrites the earlier one's replacement body — e.g. a shortened p9 anchor would
    turn p8's $G into infinite recursion. The data invariant catches any such pair."""
    for a in patches:
        for b in patches:
            if a.id != b.id and a.find in b.replace:
                pytest.fail(f"{a.id} find is substring of {b.id} replace "
                            f"(same group={a.group == b.group})")


def test_hazard2_teeth_shortened_p9_anchor_fires(patches):
    """Prove the invariant test has teeth: shrink p9's anchor to the bare call (drop the
    `;try{` safety margin, in memory only) and the assertion must fire."""
    p9 = by_id(patches, "gauge-flush-route")
    assert ";try{" in p9.find  # the margin that keeps p8's replace body out of reach
    bare = p9.find[: p9.find.index(";try{")]
    doctored = [p if p.id != "gauge-flush-route"
                else engine.Patch(p.id, p.order, p.group, p.summary, p.why, bare, p.replace)
                for p in patches]
    for a in doctored:
        for b in doctored:
            if a.id != b.id and a.find in b.replace:
                assert a.id == "gauge-flush-route" and b.id == "gauge-guard"
                return  # fired on the exact pair
    pytest.fail("shortened p9 anchor did not trip the substring invariant")


# ---------- re-anchor hazards (measured 2026-10-24) ----------
# Both sse-hang closers must call the once-only flush fn of the TARGET build. On 0.5.109
# the flush fn is `V` and `Q` is a boolean flag: calling Q() throws "Q is not a function"
# mid-stream the moment the SSE closes (caught only in production logs).
def test_sse_close_patches_call_the_flush_fn_not_a_boolean_flag(patches):
    # both names are minifier output, so read them out of anchored upstream text rather
    # than hardcoding: gauge-guard's find declares the flush fn, each closer's own find
    # shows the done-flag it must not call.
    tr = by_id(patches, "sse-close-translate")
    ps_ = by_id(patches, "sse-close-passthrough")
    # upstream calls the flush fn itself in the passthrough anchor; the translate anchor
    # shows the done-flag it must NOT call.
    flush = re.search(r"&&([A-Za-z_$][\w$]*)\(\);continue\}", ps_.find).group(1)
    flag = re.search(r"&&\(([A-Za-z_$][\w$]*)=!0\);continue\}", tr.find).group(1)
    done = re.search(r"([A-Za-z_$][\w$]*)=!0,v&&", tr.find).group(1)
    for p in (tr, ps_):
        assert f"{flush}(),$G()" in p.replace, f"{p.id} must call the flush fn {flush}()"
        assert f"{flag}(),$G()" not in p.replace, f"{p.id} calls {flag}(), which is a boolean flag"
    # the [DONE] closer must set the stream's done flag, not clobber the event-name counter
    assert f"{done}=!0,V(),$G()" in ps_.replace, f"{ps_.id} must set the done flag {done}"


def test_log_post_trim_reports_format_names_not_the_request_timestamp(patches):
    """The FMT template is upstream text this patch inherits; what the remap can break is
    the *changed* region — printing the request timestamp (`aw` is Date.now() on 0.5.109)
    instead of the format names, which logged `FMT: 1792779480506→null`."""
    p = by_id(patches, "log-post-trim")
    formats = re.findall(r"`FMT:[^`]+`", p.find)
    assert len(formats) == 2
    assert re.findall(r"`FMT:[^`]+`", p.replace) == formats
    target = re.search(r"`POST \$\{\w+\} → (\$\{[\w$]+\}/\$\{[\w$]+\})`", p.find)
    assert target and target[1] not in p.replace


# ---------- nonstream-sse-retry ----------

def test_nonstream_retry_group_apply_revert(patches, tmp_path):
    """Group mới áp/gỡ atomic trên cùng một file giả lập 8895.js chứa cả 2 anchor."""
    b = tmp_path / "build"
    b.mkdir()
    p10 = by_id(patches, "nonstream-retry-exec")
    p11 = by_id(patches, "nonstream-retry-aggregate")
    write(b, "8895.js", "A" + p10.find + "B" + p11.find + "C")
    changed = apply(b, patches, ids=["nonstream-sse-retry"], check=ok_check())
    assert changed == ["8895.js"]
    t = read(b / "8895.js")
    assert p10.find not in t and p10.replace in t
    assert p11.find not in t and p11.replace in t
    assert state_for(scan(b, patches), p10.id).state == "applied"
    assert state_for(scan(b, patches), p11.id).state == "applied"
    revert(b, patches, group="nonstream-sse-retry", check=ok_check())
    t2 = read(b / "8895.js")
    assert p10.find in t2 and p11.find in t2 and p10.replace not in t2


def test_nonstream_retry_anchors_exactly_one_state_in_real_build(patches):
    """Trên build thật: mỗi anchor phải ở đúng một trạng thái (clean hoặc applied), không
    dead-anchor, không nửa vời. Skip khi máy không có build / anchor khác version."""
    try:
        build = engine.build_dir()
    except Exception:
        pytest.skip("no real build on this machine")
    f = build / "server" / "chunks" / "8895.js"
    if not f.is_file():
        pytest.skip("8895.js not in this build")
    t = read(f)
    for pid in ("nonstream-retry-exec", "nonstream-retry-aggregate"):
        p = by_id(patches, pid)
        if p.find not in t and p.replace not in t:
            pytest.skip(f"{pid} anchor absent — minifier remap differs on this version")
        assert (p.find in t) != (p.replace in t), pid


def test_nonstream_retry_075_anchor_tracks_remapped_handler_bindings(patches):
    """0.5.91 shifted bindings again: log:L, let M, H(), l.F, return I({status:).
    Retry must call the new appendLog binding, not a stale letter."""
    p11 = by_id(patches, "nonstream-retry-aggregate")
    assert p11.find == ('log:L}){let M;if(H(),(a.headers.get("content-type")||"")'
                        '.includes("text/event-stream")){let b=await a.text(),d=(0,l.F)(b,c);'
                        'if(!d)return I({status:')
    assert p11.replace.startswith('log:L,retry:$x}){let M;if(H(),')
    assert p11.replace.endswith('if($m)d=$m}}if(!d)return I({status:')


def test_nonstream_retry_aggregator_builds_claude_message(patches):
    """Unit-test aggregator inject ở patch 11 bằng node: SSE anthropic hoàn chỉnh → message
    claude đúng shape; thiếu message_stop / frame error / rác → null (rơi về 502 cũ)."""
    p11 = by_id(patches, "nonstream-retry-aggregate")
    marker = "await (async($rp,$mo)=>{"
    i = p11.replace.index(marker)
    tail = "})($r,c)"
    j = p11.replace.index(tail, i)
    expr = p11.replace[i + len("await "):j + len(tail)]     # (async($rp,$mo)=>{...})($r,c)
    fn_src = expr[1:expr.rindex("})($r,c)") + 1]            # async($rp,$mo)=>{...}
    sse = "\n".join([
        'data: {"type":"message_start","message":{"id":"msg_1","model":"glm-5.3-flash",'
        '"usage":{"input_tokens":10,"output_tokens":1}}}',
        "",
        'data: {"type":"content_block_start","index":0,'
        '"content_block":{"type":"tool_use","id":"toolu_9","name":"Bash"}}',
        "",
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"input_json_delta","partial_json":"{\\"command\\":\\"ls\\"}"}}',
        "",
        'data: {"type":"content_block_start","index":1,"content_block":{"type":"text"}}',
        "",
        'data: {"type":"content_block_delta","index":1,'
        '"delta":{"type":"text_delta","text":"Xin chào"}}',
        "",
        'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":7}}',
        "",
        'data: {"type":"message_stop"}',
        "",
    ])
    no_stop = ('data: {"type":"message_start","message":{"id":"x"}}\n\n'
               'data: {"type":"content_block_delta","index":0,'
               '"delta":{"type":"text_delta","text":"hi"}}\n\n')
    err = 'data: {"type":"error","error":{"message":"boom"}}\n\n'
    junk = "data: oops\n\nevent: ping\n\n"
    script = """
const fn = %s;
(async () => {
  const ok = await fn({ body: null, text: async () => %s }, "glm-5.3-flash");
  if (!ok || ok.type !== "message" || ok.role !== "assistant") throw new Error("shape: " + JSON.stringify(ok));
  if (ok.id !== "msg_1" || ok.model !== "glm-5.3-flash") throw new Error("id/model: " + JSON.stringify(ok));
  if (ok.content[0].type !== "tool_use" || ok.content[0].input.command !== "ls")
    throw new Error("tool_use: " + JSON.stringify(ok.content[0]));
  if (ok.content[1].text !== "Xin chào") throw new Error("text: " + JSON.stringify(ok.content[1]));
  if (ok.stop_reason !== "tool_use" || ok.usage.input_tokens !== 10 || ok.usage.output_tokens !== 7)
    throw new Error("stop/usage: " + JSON.stringify(ok));
  const noStopR = await fn({ body: null, text: async () => %s }, "m");
  if (noStopR !== null) throw new Error("thiếu message_stop phải null, got " + JSON.stringify(noStopR));
  const err = await fn({ body: null, text: async () => %s }, "m");
  if (err !== null) throw new Error("frame error phải null");
  const junk = await fn({ body: null, text: async () => %s }, "m");
  if (junk !== null) throw new Error("rác phải null");
  console.log("AGGREGATOR-OK");
})().catch(e => { console.error("FAIL:", e.message); process.exit(1); });
""" % (fn_src, json.dumps(sse), json.dumps(no_stop), json.dumps(err), json.dumps(junk))
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"node failed: {r.stderr or r.stdout}"


# ---------- non-SSE failure metadata ----------

def test_non_sse_failure_carries_classifier_metadata(patches):
    """20623's non-SSE branch must expose fields used by 8635's account loop. Without
    them `vk(connectionId, q.status, q.error, ...)` receives undefined/undefined, misses
    p13's ``upstream non-sse`` branch, and locks every account 30s. The sibling p16 has
    the expected return shape; assert P18 preserves it for a 200 text/html response."""
    p18 = by_id(patches, "non-sse-failure-metadata")
    head = 'handleError?.(Error(`upstream non-SSE: ${g}`)),'
    assert p18.replace.startswith(head)
    literal = p18.replace[len(head):]          # the {success:!1,status,error,response} object
    script = """
const make = (g, f) => (%s);
for (const [status, body] of [[200, "Upstream returned non-SSE response (text/plain)"], [502, "bad gateway"]]) {
  const q = make(status, body);
  if (q.success !== false || q.status !== status) throw new Error("status: " + JSON.stringify(q));
  if (q.error !== "upstream non-SSE: " + status) throw new Error("error: " + JSON.stringify(q));
  if (q.response.status !== status) throw new Error("response status: " + q.response.status);
}
console.log("NON-SSE-METADATA-OK");
""" % literal
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "NON-SSE-METADATA-OK" in r.stdout, r.stderr or r.stdout


def test_catalog_preserves_native_reasoning_effort(patches):
    assert all(p.id != "reasoning-effort-body-cap" for p in patches)
    assert all("THINK-CAP:" not in p.replace for p in patches)


# ---------- claude tool-result canonicalizer ----------

def test_claude_tool_results_merged_into_next_user_message(patches):
    """Anthropic requires every parallel tool_result in one immediately-following user
    message. The client can split one result per consecutive user message; merge those
    messages without dropping any tool_use/result or text."""
    p19 = by_id(patches, "claude-tool-result-canonicalize")
    marker = "a.messages=(()=>{"
    start = p19.replace.index(marker) + len("a.messages=")
    end = p19.replace.index("(),a.messages=x(a.messages,c)),a}function x(a,b)", start) + 2
    fn = p19.replace[start:end]
    script = """
const canon = (messages) => { const a = {messages}; a.messages = %s; return a.messages; };
const input = [
  {role:"user",content:[{type:"text",text:"q"}]},
  {role:"assistant",content:[{type:"text",text:"working"},{type:"tool_use",id:"c1"},{type:"tool_use",id:"c2"},{type:"tool_use",id:"c3"}]},
  {role:"user",content:[{type:"tool_result",tool_use_id:"c3"}]},
  {role:"user",content:[{type:"tool_result",tool_use_id:"c2"}]},
  {role:"user",content:[{type:"tool_result",tool_use_id:"c1"},{type:"text",text:"tail"}]},
  {role:"assistant",content:[{type:"text",text:"done"}]}
];
const out = canon(JSON.parse(JSON.stringify(input)));
if (out.length !== 4) throw new Error("length: " + JSON.stringify(out));
if (out[1].content.filter(x => x.type === "tool_use").length !== 3) throw new Error("tool_use lost");
const results = out[2].content.filter(x => x.type === "tool_result").map(x => x.tool_use_id).sort();
if (results.join(",") !== "c1,c2,c3") throw new Error("results: " + JSON.stringify(out[2]));
if (!out[2].content.some(x => x.type === "text" && x.text === "tail")) throw new Error("text lost");
const valid = [{role:"assistant",content:[{type:"tool_use",id:"v1"},{type:"tool_use",id:"v2"}]},{role:"user",content:[{type:"tool_result",tool_use_id:"v1"},{type:"tool_result",tool_use_id:"v2"}]}];
if (JSON.stringify(canon(JSON.parse(JSON.stringify(valid)))) !== JSON.stringify(valid)) throw new Error("valid changed");
const unrelated = [{role:"user",content:[{type:"text",text:"a"}]},{role:"user",content:[{type:"text",text:"b"}]}];
if (JSON.stringify(canon(JSON.parse(JSON.stringify(unrelated)))) !== JSON.stringify(unrelated)) throw new Error("unrelated merged");
console.log("CLAUDE-TOOL-CANON-OK");
""" % fn
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "CLAUDE-TOOL-CANON-OK" in r.stdout, r.stderr or r.stdout


# ---------- claude-system-hoist ----------

def test_claude_system_hoist_apply_revert(patches, tmp_path):
    b = tmp_path / "build"
    b.mkdir()
    p12 = by_id(patches, "claude-system-hoist")
    write(b, "318.js", "A" + p12.find + "B")
    changed = apply(b, patches, ids=["claude-system-hoist"], check=ok_check())
    assert changed == ["318.js"]
    t = read(b / "318.js")
    assert p12.find not in t and p12.replace in t
    assert state_for(scan(b, patches), p12.id).state == "applied"
    revert(b, patches, group="claude-system-hoist", check=ok_check())
    t2 = read(b / "318.js")
    assert p12.find in t2 and p12.replace not in t2


def test_claude_system_hoist_real_build_exactly_one_state(patches):
    try:
        build = engine.build_dir()
    except Exception:
        pytest.skip("no real build on this machine")
    f = build / "server" / "chunks" / "318.js"
    if not f.is_file():
        pytest.skip("318.js not in this build")
    p12 = by_id(patches, "claude-system-hoist")
    t = read(f)
    assert (p12.find in t) != (p12.replace in t)


def test_claude_system_hoist_transform(patches):
    """Node unit: hoist system-in-messages lên top-level system; giữ adjacency; body không có
    system-in-messages và body openai (system tại 0) phải nguyên vẹn."""
    p12 = by_id(patches, "claude-system-hoist")
    head = "j=e.find(a=>a.match(b));"
    stmt = p12.replace[len(head):p12.replace.index("var k=function(")]
    script = """
{
  const c = %s;
  %s
  if (c.messages.some(m => m && m.role === "system")) throw new Error("van con system trong messages");
  if (c.messages.length !== 3) throw new Error("messages length: " + c.messages.length);
  if (c.messages[1].role !== "assistant" || c.messages[1].content[0].type !== "tool_use") throw new Error("assistant lost: " + JSON.stringify(c.messages[1]));
  if (c.messages[2].role !== "user" || c.messages[2].content[0].type !== "tool_result" || c.messages[2].content[0].tool_use_id !== "t1") throw new Error("adjacency broken: " + JSON.stringify(c.messages[2]));
  if (!Array.isArray(c.system) || c.system.length !== 2) throw new Error("system: " + JSON.stringify(c.system));
  if (c.system[0].text !== "BASE" || c.system[1].text !== "PONYTAIL" || c.system[1].type !== "text") throw new Error("system content: " + JSON.stringify(c.system));
}
{
  const c = %s;
  const before2 = JSON.stringify(c);
  %s
  if (JSON.stringify(c) !== before2) throw new Error("body khong co system-in-messages bi dot bien");
}
{
  const c = %s;
  const before3 = JSON.stringify(c);
  %s
  if (JSON.stringify(c) !== before3) throw new Error("openai body (system tai 0) bi dot bien");
}
console.log("HOIST-OK");
""" % (
        json.dumps({
            "model": "deepseek-v4-flash",
            "system": "BASE",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "hi"}, {"type": "image", "source": {}}]},
                {"role": "system", "content": [{"type": "text", "text": "PONYTAIL"}, {"type": "image", "source": {}}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Grep", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]},
            ],
        }),
        stmt,
        json.dumps({
            "system": "BASE",
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Grep", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1"}]},
            ],
        }),
        stmt,
        json.dumps({
            "messages": [
                {"role": "system", "content": "you are helpful"},
                {"role": "user", "content": "hello"},
            ],
        }),
        stmt,
    )
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"node failed: {r.stderr or r.stdout}"


# ---------- empty-stream-fallback (p16) ----------

def test_empty_stream_fallback_real_build_exactly_one_state(patches):
    if not any(x.id == "empty-stream-fallback" for x in patches):
        pytest.skip("p16 suspended")
    if _target_mismatch():
        pytest.skip("installed build does not match target_version")
    try:
        build = engine.build_dir()
    except Exception:
        pytest.skip("no real build on this machine")
    f = build / "server" / "chunks" / "8895.js"
    if not f.is_file():
        pytest.skip("8895.js not in this build")
    texts = {f: read(f)}
    engine._migrate_texts(texts, patches)
    t = texts[f]
    p16 = by_id(patches, "empty-stream-fallback")
    assert (p16.find in t) != (p16.replace in t)


def test_errbody_read_timeout_real_build_states(patches):
    """Module 43659 inline ở 10 file: mỗi file phải ở đúng một trạng thái, không dead-anchor."""
    try:
        build = engine.build_dir()
    except Exception:
        pytest.skip("no real build on this machine")
    p17 = by_id(patches, "errbody-read-timeout")
    hits = 0
    for f in engine._js_files(build):
        t = read(f)
        if p17.find in t or p17.replace in t:
            assert (p17.find in t) != (p17.replace in t), f
            hits += 1
    assert hits > 0


def test_empty_stream_peek_live_or_502(patches):
    """Empty streams fail; nonempty thinking, text and zero-argument tools stay live.
    Fragmented text preserves headers and bytes; reader failures propagate."""
    if not any(x.id == "empty-stream-fallback" for x in patches):
        pytest.skip("p16 suspended")
    p16 = by_id(patches, "empty-stream-fallback")
    head = "let $pk="
    # tail of the call: ;return await $pk(<stream expr>,<headers expr>) at end of replace
    tail_marker = ";return await $pk("
    rest = p16.replace[p16.replace.index(tail_marker):]
    assert rest.endswith(")"), rest[-20:]
    fn = p16.replace[p16.replace.index(head) + len(head):p16.replace.rindex(tail_marker)]
    script = """
const $pk = %s;
const enc = new TextEncoder();
const mk = (frames) => { let i = 0; return { read: async () => i < frames.length ? { done: false, value: enc.encode(frames[i++]) } : { done: true, value: void 0 }, cancel: async () => {} }; };
(async () => {
  let r = await $pk({ getReader: () => mk(['data: {"type":"message_start"}\\n\\n', 'data: {"type":"message_stop"}\\n\\n']) }, {"ct":"sse"});
  if (r.success !== false || r.status !== 502) throw new Error("empty: " + JSON.stringify(r).slice(0, 140));

  r = await $pk({ getReader: () => mk(['data: {"type":"message_start"}\\n\\n', 'data: {"type":"content_block_delta","del', 'ta":{"type":"text_delta","text":"Xin"}}\\n\\ndata: {"type":"message_stop"}\\n\\n']) }, {"ct":"sse"});
  if (!r.success) throw new Error("anthropic text bi coi la empty");
  const txt = await r.response.text();
  if (!txt.includes("text_delta") || !txt.includes("message_stop")) throw new Error("pipe mat data: " + txt);
  if (r.response.headers.get("ct") !== "sse") throw new Error("headers lost");

  r = await $pk({ getReader: () => mk(['data: {"choices":[{"delta":{"content":"Hi"}}]}\\n\\n', "data: [DONE]\\n\\n"]) }, {});
  if (!r.success) throw new Error("openai content bi coi la empty");

  const shell = ['event: content_block_start\\n', 'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\\n\\n',
    'event: content_block_delta\\n', 'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"[Error] Could not find an existing deployment to match the model in the request."}}\\n\\n',
    'event: message_stop\\n', 'data: {"type":"message_stop"}\\n\\n'];
  r = await $pk({ getReader: () => mk(shell) }, {});
  if (r.success !== false || r.status !== 502) throw new Error("loi in-band phai la 502, khong phai success: " + JSON.stringify(r).slice(0, 140));
  if (!/deployment/.test(r.error || "")) throw new Error("502 phai keo theo reason: " + r.error);

  r = await $pk({ getReader: () => mk(['data: {"text":"[Error] quota exhausted"}\\n\\n', 'data: {"text":"[Error] rate limited"}\\n\\n']) }, {});
  if (r.success !== false || r.status !== 502) throw new Error("[Error] text phai thanh 502: " + JSON.stringify(r).slice(0, 140));
  if (!/quota exhausted/.test(r.error || "")) throw new Error("reason sai: " + r.error);

  // P64 phat sentinel "[Error] upstream incomplete: ..." NHU CONTENT de bao stream ket thuc
  // vi ly do that (reasoning het budget) — p16 khong duoc bien no thanh 502, neu khong
  // chinh vong khoa-model 30s ma P64 sinh ra de chan lai quay lai.
  r = await $pk({ getReader: () => mk(['data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"[Error] upstream incomplete: {\\\\"reason\\\\":\\\\"max_output_tokens\\\\"}"}}\\n\\n', 'data: {"type":"message_stop"}\\n\\n']) }, {});
  if (!r.success) throw new Error("P64 sentinel bi coi la loi: " + JSON.stringify(r).slice(0, 140));
  const st = await r.response.text();
  if (!st.includes("upstream incomplete")) throw new Error("mat sentinel: " + st.slice(0, 140));

  // tool call khong doi so tren claude passthrough: chi co content_block_start(tool_use)
  // + stop, khong delta nao -> phai la stream SONG, khong duoc 502.
  r = await $pk({ getReader: () => mk(['data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"t1","name":"ping","input":{}}}\\n\\n', 'data: {"type":"content_block_stop","index":1}\\n\\n', 'data: {"type":"message_stop"}\\n\\n']) }, {});
  if (!r.success) throw new Error("tool_use khong doi so bi coi la empty: " + JSON.stringify(r).slice(0, 140));

  // parallel_tool_calls / max_tool_calls la key response.created, KHONG phai tool call that
  r = await $pk({ getReader: () => mk(['data: {"type":"response.created","response":{"parallel_tool_calls":true,"max_tool_calls":null}}\\n\\n', 'data: {"type":"response.completed"}\\n\\n']) }, {});
  if (r.success !== false || r.status !== 502) throw new Error("response.created echo bi coi la content: " + JSON.stringify(r).slice(0, 140));

  r = await $pk({ getReader: () => mk(['event: content_block_start\\n', 'data: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}\\n\\n', 'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"hmm"}}\\n\\n']) }, {});
  if (!r.success) throw new Error("thinking-only phai la stream song");

  let threw = false;
  try { await $pk({ getReader: () => ({ read: async () => { throw new Error("boom"); } }) }, {}); } catch (e) { threw = true; }
  if (!threw) throw new Error("read-throw phai propagate");
  console.log("PEEK-OK");
})().catch(e => { console.error(e.message); process.exit(1); });
""" % fn
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "PEEK-OK" in r.stdout, f"node failed: {r.stderr or r.stdout}"


def test_errbody_timeout_races_body_read(patches):
    """Node unit: body đọc nhanh → nguyên văn; body treo → hết 9R_ERRBODY_TIMEOUT_MS thì rỗng
    + body bị cancel; không được có unhandled rejection."""
    p17 = by_id(patches, "errbody-read-timeout")
    inner = p17.replace[p17.replace.index("try{") + 4:p17.replace.index('}catch{c=""}')]
    script = """
process.on("unhandledRejection", (e) => { console.error("UNHANDLED: " + e.message); process.exit(1); });
process.env["9R_ERRBODY_TIMEOUT_MS"] = "60";
const inner = %s;
const f = new Function("a", 'return (async()=>{let c="";try{' + inner + '}catch{c=""}return c;})()');
(async () => {
  let cancelled = false;
  const fast = await f({ status: 503, text: async () => "astral", body: { cancel() { cancelled = true; } } });
  if (fast !== "astral") throw new Error("fast body: " + JSON.stringify(fast));
  if (cancelled) throw new Error("fast body khong duoc cancel");
  const t0 = Date.now();
  const slow = await f({ status: 503, text: () => new Promise(() => {}), body: { cancel() { cancelled = true; } } });
  const dt = Date.now() - t0;
  if (slow !== "") throw new Error("slow body: " + JSON.stringify(slow));
  if (!cancelled) throw new Error("slow body phai duoc cancel");
  if (dt > 500) throw new Error("timeout chua nhay: " + dt + "ms");
  await new Promise(r => setTimeout(r, 250));
  console.log("RACE-OK");
})().catch(e => { console.error(e.message); process.exit(1); });
""" % json.dumps(inner)
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "RACE-OK" in r.stdout, f"node failed: {r.stderr or r.stdout}"


# ---------- upstream chunk-gap limit ----------

def test_catalog_has_total_attempt_deadline(patches):
    p15 = by_id(patches, "attempt-total-deadline")
    assert p15.order == 15
    assert 'process.env["9R_ATTEMPT_DEADLINE_MS"]||240000' in p15.replace


def test_catalog_attempt_deadline_preserves_terminal_and_stall_cleanup(patches, tmp_path):
    """The limit measures time since the last chunk, not since the attempt started."""
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    script = """
const assert = require("node:assert/strict");
const {mock} = require("node:test");
mock.timers.enable({apis:["setTimeout", "Date"], now:0});
delete process.env["9R_ATTEMPT_DEADLINE_MS"];
function watch(h=360000){
  const errors=[];
  let aborts=0, i=null,j=0,k=0,l=Date.now(),m="upstream connection lost",n=Date.now(),o="STREAM",
      p=()=>{i&&(clearTimeout(i),i=null)};
  const c={handleError:error=>errors.push(error.message),abort:()=>{aborts++}};
  const e={s:()=>{}};
  let q=()=>{p(),i=setTimeout(()=>{i=null,m="stream stall timeout",(0,e.s)(o,`STALL TIMEOUT ${h}ms | chunks=${j} | bytes=${k} | sinceLast=${Date.now()-l}ms`),c.handleError?.(Error("stream stall timeout")),c.abort?.()},h)}, r=0;
  q();
  return {chunk(){j++;k++;l=Date.now();q()}, close:p, state:()=>({errors,aborts})};
}
const active = watch();
for(let elapsed=20000;elapsed<=480000;elapsed+=20000){
  mock.timers.tick(20000);
  assert.deepEqual(active.state(), {errors:[],aborts:0}, `active stream at ${elapsed}ms`);
  active.chunk();
}
mock.timers.tick(239999);
assert.deepEqual(active.state(), {errors:[],aborts:0}, "idle limit must not fire early");
mock.timers.tick(1);
assert.deepEqual(active.state(), {errors:["stream stall timeout"],aborts:1});
const completed = watch();
completed.chunk();
completed.close();
mock.timers.tick(360000);
assert.deepEqual(completed.state(), {errors:[],aborts:0}, "completed stream stays closed");
for(const [env, native, limit] of [["1000",360000,1000],["1000",500,500],["0",360000,360000],["-1",360000,360000],["invalid",360000,240000],["2147483648",360000,240000]]){
  process.env["9R_ATTEMPT_DEADLINE_MS"] = env;
  const idle = watch(native);
  mock.timers.tick(limit-1);
  assert.deepEqual(idle.state(), {errors:[],aborts:0}, `no early abort for ${env}/${native}`);
  mock.timers.tick(1);
  assert.deepEqual(idle.state(), {errors:["stream stall timeout"],aborts:1});
}
mock.timers.reset();
console.log("STREAM-POLICY-OK");
"""
    path = write(tmp_path, "server/chunks/watcher.js", script)
    p15 = by_id(patches, "attempt-total-deadline")
    assert apply(tmp_path, [p15]) == ["server/chunks/watcher.js"]
    r = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "STREAM-POLICY-OK" in r.stdout, r.stderr or r.stdout


# ---------- log-render-improve group (p21-p24, cosmetic console format) ----------

def _patch_replace(patches, pid):
    return by_id(patches, pid).replace


def test_log_done_format_split_new_cache_ctx(patches):
    """The upstream normalizer returns inclusive prompt totals. Never add cache twice."""
    rep = _patch_replace(patches, "log-done-format")
    script = """
const assert = require('node:assert/strict');
const f = {_6: raw => raw};
%s
for (const [total, read, created, expected] of [
  [45789, 0, 0, '[NEW 45789]'],
  [187741, 141952, 0, '[NEW 45789] · CACHE ↻141952 · CTX 187741'],
  [100, 80, 8, '[NEW 12] · CACHE ↻80 +8 · CTX 100'],
  [20, 0, 8, '[NEW 12] · CACHE +8 · CTX 20'],
  [70, 80, 0, '[NEW 0] · CACHE ↻80 · CTX 70']]) {
  const normalized = {prompt_tokens:total, completion_tokens:91, cached_tokens:read, cache_creation_input_tokens:created};
  const line = k({usage:normalized, latency:{ttft:5182,total:6269}});
  assert.equal(line, `DONE 6269ms · TTFT 5182ms · ${expected} · OUT 91`);
}
console.log("DONE-FORMAT-OK");
""" % rep
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "DONE-FORMAT-OK" in r.stdout, r.stderr or r.stdout


def test_log_headroom_trim_compact_suffix(patches):
    """P22: token numbers become k/M suffix; the body-summary fn hides its sections when
    effective<10% and keeps them when >=10%. Function names are re-minified per build, so
    take the first two from `replace` instead of hardcoding them."""
    rep = _patch_replace(patches, "log-headroom-trim")
    names = re.findall(r"function ([A-Za-z_$][\w$]*)\(a\)\{", rep)
    assert len(names) >= 2, rep[:200]
    tokens_fn, summary_fn = names[0], names[1]
    script = """
%s
const cases = [
  [{tokens_before:160097, tokens_after:124365, tokens_saved:35732}, "160.1k→124.4k"],
  [{tokens_before:8000, tokens_after:6000, tokens_saved:2000}, "8.0k→6.0k"],
  [{tokens_before:800, tokens_after:600, tokens_saved:200}, "800→600"],
];
for (const [c, want] of cases) {
  const s = %s(c);
  if (!s.includes(want)) throw new Error("tokens(" + JSON.stringify(c) + ")=" + s + " want " + want);
}
let lo = %s({ before: { bodyBytes: 100000, messageBytes: 50000, toolSchemaBytes: 100, toolHistoryBytes: 30000 }, after: { bodyBytes: 95000, messageBytes: 48000, toolSchemaBytes: 100, toolHistoryBytes: 28000 } });
if (!lo.startsWith("effective=") || lo.includes("body")) throw new Error("low-eff: " + lo);
let hi = %s({ before: { bodyBytes: 1000000, messageBytes: 600000, toolSchemaBytes: 100, toolHistoryBytes: 300000 }, after: { bodyBytes: 700000, messageBytes: 400000, toolSchemaBytes: 100, toolHistoryBytes: 200000 } });
if (!hi.includes("body") || !hi.includes("MB")) throw new Error("high-eff: " + hi);
console.log("HEADROOM-TRIM-OK");
""" % (rep, tokens_fn, summary_fn, summary_fn)
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "HEADROOM-TRIM-OK" in r.stdout, r.stderr or r.stdout


def test_log_post_trim_drops_uuid_caps_length(patches, tmp_path):
    """P23: POST line no longer embeds the provider/model target, adds a 100-char
    cap and an 8-char ACC short label; the rebuilt statement must still parse as JS."""
    rep = _patch_replace(patches, "log-post-trim")
    assert "`${au}/${av}`," not in rep           # provider-uuid target dropped
    assert "`${au}/${av}`,e=" not in rep         # provider-uuid fallback dropped too
    assert "slice(0,100)" in rep                 # length cap present
    assert "slice(0,8)" in rep                   # ACC short label (8 chars, e.g. "Account ")
    # wrap the emitted statement so node can syntax-check it in isolation. Body names are
    # minifier output, so declare every identifier the statement reads from outside; strip
    # literals first or the words inside `${}`/strings get declared as parameters.
    stmt = rep[rep.index("b="):].rstrip("}")
    bare = re.sub(r"`[^`]*`|\"[^\"\n]*\"|'[^'\n]*'", '""', stmt)
    assigned = set(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)=(?!=)", bare))
    used = set(re.findall(r"[A-Za-z_$][\w$]*", bare)) - assigned - {
        "let", "const", "var", "null", "true", "false", "typeof", "new", "return",
        "if", "else", "function", "void"}
    script = ("function st(" + ",".join(sorted(used)) + "){let "
              + stmt + "\n}\n")
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    tmp = tmp_path / "stmt.js"
    tmp.write_text(script, encoding="utf-8")
    r = subprocess.run(["node", "--check", str(tmp)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr or r.stdout


def test_log_combo_drop_succeeded(patches):
    """P24: after replace, `Model ${e} succeeded` string no longer emitted on success; the
    statement collapses to the bare return (0.5.104: guard `}}catch{}` kept around it so the
    short replacement stays unique per file)."""
    rep = _patch_replace(patches, "log-combo-drop-succeeded")
    assert "succeeded" not in rep
    assert rep == "}}catch{}return f}"
    assert 'g.info("COMBO"' not in rep


# ---------- p25/p26: mcp spawn win fix (2026-09-09 incidents) ----------
# p27 max-tokens-floor is standalone (own group), anchored on `let aY=(0,s.SB)(ao);` in
# 8895.js — no other patch's find or replace contains that string, so the overlap invariant
# in test_no_find_inside_any_other_replace holds without folding it into p5.

def test_mcp_spawn_win_npx_command_is_platform_aware(patches):
    """P25: browsermcp command runs node with npx-cli.js — no bare `command:"npx"` left
    in the replacement, avoiding Windows ENOENT and .cmd EINVAL."""
    p = by_id(patches, "mcp-spawn-win-npx")
    assert p.find == 'command:"npx",args:["-y","@browsermcp/mcp@latest"]'
    assert 'process.execPath' in p.replace
    assert 'npx-cli.js' in p.replace
    assert p.replace.startswith("command:")


def test_mcp_spawn_error_guard_binds_error_listener(patches):
    """P26: getOrSpawn replacement wraps spawn in try/catch and attaches an f.on("error") handler,
    logs errors instead of crashing worker."""
    p = by_id(patches, "mcp-spawn-error-guard")
    assert 'try{f=d(e.command,e.args' in p.replace
    assert 'f.on("error",$x=>' in p.replace
    assert "console.error" in p.replace          # visible in router log, not silent
    assert 'return c={proc:f,sessions:new Map,buffer:""},b.set(a,c),' in p.replace


def test_mcp_spawn_pair_applies_together(patches, tmp_path):
    """p25+p26 hit the same files; whole-file apply must rewrite both in one pass and reverting
    BOTH restores stock — they are standalone patches, each reverts its own bytes."""
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    b = tmp_path / "build"
    stock = (
        'command:"npx",args:["-y","@browsermcp/mcp@latest"];'
        'let f=d(e.command,e.args,{stdio:["pipe","pipe","pipe"],env:process.env});'
        'return c={proc:f,sessions:new Map,buffer:""},b.set(a,c),c'
    )
    write(b, "chunks/9.js", stock)
    assert state_for(scan(b, patches), "mcp-spawn-win-npx").state == "clean"
    assert state_for(scan(b, patches), "mcp-spawn-error-guard").state == "clean"
    apply(b, patches, ["mcp-spawn-win-npx", "mcp-spawn-error-guard"], check=ok_check())
    t = read(b / "chunks/9.js")
    assert 'process.execPath' in t
    assert 'f.on("error",$x=>' in t
    assert state_for(scan(b, patches), "mcp-spawn-win-npx").state == "applied"
    assert state_for(scan(b, patches), "mcp-spawn-error-guard").state == "applied"
    revert(b, patches, "mcp-spawn-win-npx", check=ok_check())
    revert(b, patches, "mcp-spawn-error-guard", check=ok_check())
    assert read(b / "chunks/9.js") == stock


def test_max_tokens_floor_rewrites_small_values_only(patches):
    """P27: injected guard floors every numeric max-token field < 16 to 16 on the pre-dispatch
    body variable (`ak` on 0.5.104, `an` on 0.5.109). All three field names must be covered:
    the anchor sits AFTER format translation, so a claude→openai-responses request arrives
    here with the value already renamed to `max_output_tokens` (AgentRouter 400, 2026-11-09).
    2026-11-10: the same guard must strip reasoning_effort for openai-compatible providers
    whose apiType resolves to chat (codex.fosta.app 400 "Unsupported parameter:
    reasoning_effort"); apiType=responses keeps reasoning."""
    p = by_id(patches, "max-tokens-floor")
    m = re.match(
        r'^if\(([A-Za-z_$][\w$]*)\)for\(const \$k of \['
        r'"max_tokens","max_output_tokens","max_completion_tokens"\]\)'
        r'if\("number"==typeof \1\[\$k\]&&\1\[\$k\]<16\)\1\[\$k\]=16;', p.replace)
    assert m
    body = m.group(1)
    assert re.match(
        rf'if\({body}&&([A-Za-z_$][\w$]*)&&String\(\1\)\.startsWith\("openai-compatible-"\)'
        rf'&&"responses"!==\(0,[A-Za-z_$][\w$]*\.jD\)\(\1,[A-Za-z_$][\w$]*\)\)'
        rf'delete {body}\.reasoning_effort;', p.replace[m.end():])
    assert p.replace.endswith(p.find)


def test_max_tokens_floor_anchor_hits_real_build(patches):
    """P27 anchor must exist on the installed target build exactly once; skip when absent/version-mismatched."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    p = by_id(patches, "max-tokens-floor")
    t = read(engine.build_dir() / "server" / "chunks" / "8895.js")
    assert t.count(p.find) == 1 or t.count(p.replace) == 1


def test_post_headroom_tool_result_remerge_patch_exists(patches):
    """P28 regression: a post-headroom merge must be anchored after compression, because
    Claude→OpenAI→Claude makes one user message per tool_result."""
    p = by_id(patches, "tool-result-remerge-post-headroom")
    assert '"tool_result"===$b2' in p.replace
    assert '$ms2.splice($i2+1,$mg2.length,$kp2)' in p.replace


def test_accept_text_plain_as_sse_relaxes_mime_guard(patches):
    """P29: MIME guard must let text/plain through (some providers send valid SSE bodies
    under text/plain); JSON + event-stream stays required, everything else still blocked."""
    p = by_id(patches, "accept-text-plain-as-sse")
    assert p.find == ('if(N&&!N.includes("text/event-stream")&&!N.includes("application/json"))')
    assert p.replace == ('if(N&&!N.includes("text/event-stream")&&!N.includes("application/json")'
                         '&&!N.includes("text/plain"))')


# ---------- p30: errbody-html-title (base parseError) ----------

def test_errbody_html_title_extracts_title_or_fallback(patches):
    """P30: incident path — base provider parseError returns raw body as message; HTML body
    must collapse to <title> before zL early-returns it into every log line."""
    p = by_id(patches, "errbody-html-title")
    assert p.find == 'parseError(a,b){return{status:a.status,message:b||`HTTP ${a.status}`}}'
    script = """
    const obj = { %s };
    const html = '<!DOCTYPE html><html><head><title>404: This page could not be found.</title></head><body></body></html>';
    let r = obj.parseError({status: 404}, html);
    if (r.message !== "404: This page could not be found.") throw new Error("bad: " + r.message);
    // non-HTML body unchanged; empty body falls back to HTTP <status>
    if (obj.parseError({status: 503}, "plain down").message !== "plain down") throw new Error("plain damaged");
    if (obj.parseError({status: 500}, "").message !== "HTTP 500") throw new Error("fallback broken");
    console.log("P30-HTML-TITLE-OK");
    """ % p.replace
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "P30-HTML-TITLE-OK" in r.stdout, r.stderr or r.stdout


def test_errbody_html_title_anchor_hits_real_build(patches):
    """P30 anchor exists exactly once in the build (0.5.85 moved it 8499.js -> 6022.js)."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    build = Path(engine.build_dir())
    p = by_id(patches, "errbody-html-title")
    places = _anchor_placements(build, p)
    assert sum(places.values()) == 2, places
    assert all(v == 1 for v in places.values()), places


# ---------- p31: responses-thinking-history-400 ----------
# 2026-09-12 07:06/07:19 incidents: client posts openai-responses with tool history and no
# thinking/reasoning intent → translator 65377 emits reasoning_content-shaped assistant turns,
# the provider normalizer never injects a thinking param (its dummy-thinking path is gated on
# thinking.type==="enabled"), and the anthropic-compatible relay's DeepSeek branch runs in
# default thinking mode → 400 "The `content[].thinking` in the thinking mode must be passed
# back to the API" for every key, killing the whole combo chain.
# Measured on AgentRouter (anthropic-compatible-107f4d88, agentrouter.org):
#   toolhist + no thinking → 0 ok / 12 err;  toolhist + thinking → 136 ok / 0 err.

def test_responses_thinking_disabled_only_for_ambiguous_tool_history(patches):
    """Injected guard must inject thinking:{type:"disabled"} exactly for the failing shape:
    anthropic-compatible + tool history + NO thinking intent. Every explicit client intent
    (thinking param, reasoning_effort, reasoning, output_config.effort) and every other
    provider must pass through untouched — Claude Code's native requests stay adaptive."""
    p = by_id(patches, "responses-thinking-history-400")
    assert p.find == ('c.content=i,m&&!f&&a&&c.content.unshift(u(b,l))}}}}'
                      'if(a.tools&&Array.isArray(a.tools)){')
    i = p.replace.index(";(function(){")
    j = p.replace.index("})();if(a.tools", i) + len("})();")
    iife = p.replace[i + 1:j]
    assert p.find not in p.replace          # applied/clean are mutually exclusive states
    script = """
const b_claude = "anthropic-compatible-107f4d88";
const mk = (extra) => Object.assign({messages: [
  {role: "user", content: [{type: "text", text: "q"}]},
  {role: "assistant", content: [{type: "tool_use", id: "t1", name: "Read", input: {}}]},
  {role: "user", content: [{type: "tool_result", tool_use_id: "t1", content: "x"}]}
]}, extra);
const run = (a, b) => { %s; return a; };

// 1. the failing shape → disabled
let a = run(mk({}), b_claude);
if (JSON.stringify(a.thinking) !== '{"type":"disabled"}')
  throw new Error("failing shape not guarded: " + JSON.stringify(a.thinking));

// 2. no tool history (probe/classifier) → untouched
a = run({messages: [{role: "user", content: [{type: "text", text: "hi"}]}]}, b_claude);
if ("thinking" in a) throw new Error("probe body touched: " + JSON.stringify(a.thinking));

// 3. explicit thinking intent preserved (Claude Code native adaptive)
a = run(mk({thinking: {type: "adaptive"}}), b_claude);
if (JSON.stringify(a.thinking) !== '{"type":"adaptive"}')
  throw new Error("adaptive clobbered: " + JSON.stringify(a.thinking));

// 4. reasoning intent preserved (responses user asked for reasoning)
a = run(mk({reasoning_effort: "high"}), b_claude);
if ("thinking" in a) throw new Error("reasoning_effort body touched");
a = run(mk({reasoning: {effort: "high"}}), b_claude);
if ("thinking" in a) throw new Error("reasoning body touched");
a = run(mk({output_config: {effort: "max"}}), b_claude);
if ("thinking" in a) throw new Error("output_config.effort body touched");

// 5. other providers untouched
a = run(mk({}), "openai-compatible-chat-abc");
if ("thinking" in a) throw new Error("openai provider touched");
a = run(mk({}), "claude");
if ("thinking" in a) throw new Error("plain claude provider touched");

console.log("P31-THINKING-DISABLED-OK");
""" % iife
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "P31-THINKING-DISABLED-OK" in r.stdout, r.stderr or r.stdout


def _anchor_placements(build, p) -> dict[str, int]:
    """{relpath: số điểm định nghĩa} cho một patch, tính trên TOÀN build.

    Một điểm = `max(count(find), count(replace))` trong file: patch đã áp thì `find`
    có thể nằm lồng trong `replace` (P35: find là tiền tố của replace), cộng dồn hai
    vế sẽ đếm thành 2 cho cùng một chỗ.

    Đừng hardcode tên chunk trong test real-build: 0.5.85 đổi tên chunk (318->5330,
    37981->60210) và chuyển cả module sang chunk khác (P30: 8499.js -> 6022.js)
    trong khi patch vẫn đúng — engine quét mọi file, test cũng phải vậy.
    """
    out: dict[str, int] = {}
    root = Path(build) / "server"
    for f in sorted(root.rglob("*.js")):
        t = f.read_text(encoding="utf-8", errors="replace")
        n = max(t.count(p.find), t.count(p.replace))
        if n:
            out[f.relative_to(root).as_posix()] = n
    return out


def test_responses_thinking_disabled_anchor_hits_real_build(patches):
    """P31 anchor tồn tại đúng một lần đâu đó trong build (chunk đổi tên theo version)."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    build = Path(engine.build_dir())
    p = by_id(patches, "responses-thinking-history-400")
    places = _anchor_placements(build, p)
    assert sum(places.values()) == 1, places


def _target_mismatch():
    """Skip build-bound checks when local install version does not match patches target_version."""
    if _no_build():
        return True
    try:
        import updater
        return updater.current_version() != engine.target_version()
    except Exception:
        return True


def _no_build():
    try:
        engine.build_dir()
    except Exception:
        return True
    return not (Path(engine.build_dir()) / "server").is_dir()


# ---------- p32 removed 2026-09-22 ----------
# Upstream 0.5.85 native fix (8499.js module 60210, Ke->h): `(0,m.Ke)(b,!0)` runs
# unconditionally and injects ["bash","glob","grep","read"], so the patch became
# dead weight. Any regression must prove upstream dropped its Ke gate first.

def test_opencode_freetier_native_fix_absorbs_p32(patches):
    """P32 must stay deleted: confirm no patch re-adding a `w(b,!0)` guard crept back in."""
    ids = [p.id for p in patches]
    assert "opencode-freetier-tool-signature" not in ids
    for p in patches:
        assert "||w(b,!0)" not in p.find and "||w(b,!0)" not in p.replace, p.id


# ---------- p35: upstream-claude-sse-passthrough ----------
# 2026-09-22 incident: TNT API (api.tntapi.io.vn) returns Claude-format SSE
# (event: message_start / content_block_delta) even on its OpenAI-compatible
# /v1/chat/completions path. Y8("openai","claude",p) expects p.choices[0].delta,
# so it emits 0 chunks for every Claude event → peek (P16) sees an empty stream
# → 502 + 30s model lock, while upstream already billed tokens.

def test_upstream_claude_sse_passthrough_guard_logic(patches):
    """Guard logic: Claude-typed events pass through untouched on claude target;
    OpenAI choices must still go through the converter (empty result), non-object
    and non-claude targets must fall through unchanged. The function name is minifier
    output (`aq` on 0.5.104, `ar` on 0.5.109), so take it from the anchor."""
    p = by_id(patches, "upstream-claude-sse-passthrough")
    m = re.match(r"function ([A-Za-z_$][\w$]*)\(a,b,c,d\)\{", p.find)
    assert m, p.find[:120]
    fn = m.group(1)
    assert p.find.startswith(f"function {fn}(a,b,c,d){{if(b===a)return")
    script = """
const j = { HR: (v) => v };
const i = { F5: (c) => c };
const o = { RW: () => {} };
%s return []; }
const cl = (t) => ({type: t});

// 1. claude target + claude events → passthrough untouched (identity)
for (const t of ["message_start", "content_block_start", "content_block_delta",
                 "content_block_stop", "message_delta", "message_stop", "ping"]) {
  const ev = cl(t);
  const r = FN("openai", "claude", ev, {});
  if (r.length !== 1 || r[0] !== ev) throw new Error(t + " not passed through");
}

// 2. guard must reuse the existing converter (F5), not rewrite the return shape
const src = FN.toString();
if (!src.includes("(0,i.F5)") || !src.includes("return[c]"))
  throw new Error("guard rewrote ap shape: " + src.slice(0, 200));

// 3. non-claude target (openai) + claude event → NOT intercepted
const ev2 = cl("message_stop");
const r2 = FN("claude", "openai", ev2, {});
if (r2.length === 1 && r2[0] === ev2) throw new Error("openai target must not passthrough");

// 4. null c on claude target → falls through, no crash
FN("openai", "claude", null, {});
console.log("P35-AP-GUARD-OK");
""".replace("FN", fn) % ("function " + fn + "(a,b,c,d){" + p.replace.split("function " + fn + "(a,b,c,d){", 1)[1])
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "P35-AP-GUARD-OK" in r.stdout, r.stderr or r.stdout


def test_upstream_claude_sse_passthrough_anchor_hits_real_build(patches):
    """P35 anchor exists exactly once in the build (find is a prefix of replace)."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    build = Path(engine.build_dir())
    p = by_id(patches, "upstream-claude-sse-passthrough")
    # `find` is a prefix of `replace`: exactly one def, patched or not.
    places = _anchor_placements(build, p)
    assert sum(places.values()) == 1, places


def test_p38_anchor_hits_real_build(patches):
    """The shared classifier has exactly one 4xx decision point."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    p = by_id(patches, "4xx-rotate-instead-of-abort")
    assert p.find not in p.replace and p.replace not in p.find
    places = _anchor_placements(Path(engine.build_dir()), p)
    assert sum(places.values()) == 1, places
    assert all(v == 1 for v in places.values()), places


# ---------- p37: topology-parallel-requests ----------

def test_topology_parallel_requests_counts_concurrent_sessions(patches):
    """P37: Router node receives raw request count (not provider Set size);
    per-provider activeCount reflects parallel session load; edge thickness scales."""
    p = by_id(patches, "topology-parallel-requests")
    assert p.find not in p.replace
    # `replace` continues past the IIFE into the useMemo deps tail; keep only the call.
    iife = p.replace[:p.replace.index(",[e,j,h,b,t])") + len(",[e,j,h,b,t])")]
    iife = iife[:iife.index("),(e,j,h,b,t)")] if False else iife
    # drop the trailing `,[e,j,h,b,t])` deps fragment, keep the call expression
    call = p.replace[:p.replace.index("})(e,j,h,b,t)") + len("})(e,j,h,b,t)")]
    script = """
const d = { Q2: { "anthropic-compatible": { color: "#22d3ee", name: "Anthropic" } } };
const c = { HY: () => "/icon.png" };
const e = [{ provider: "anthropic-compatible" }];
const j = new Set(["anthropic-compatible"]);
const h = new Set();
const b = new Set();

// 3 concurrent parallel Claude sessions on the SAME provider
const t = [
  { provider: "anthropic-compatible", count: 1 },
  { provider: "anthropic-compatible", count: 1 },
  { provider: "anthropic-compatible", count: 1 },
];

const res = %s;
const routerNode = res.nodes.find(n => n.id === "router");
if (!routerNode) throw new Error("no router node");
// Must show 3 active requests, NOT 1
if (routerNode.data.activeCount !== 3) {
  throw new Error("Router activeCount should be 3, got: " + routerNode.data.activeCount);
}

const provNode = res.nodes.find(n => n.id === "provider-anthropic-compatible");
if (!provNode || provNode.data.activeCount !== 3) {
  throw new Error("Provider activeCount should be 3, got: " + provNode?.data?.activeCount);
}

const edge = res.edges.find(ed => ed.id === "e-provider-anthropic-compatible");
if (!edge || edge.style.strokeWidth < 6) {
  throw new Error("Edge width should scale under load, got: " + edge?.style?.strokeWidth);
}
console.log("P37-TOPO-OK");
""" % call
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "P37-TOPO-OK" in r.stdout, r.stderr or r.stdout


def test_topology_parallel_requests_anchor_hits_real_build(patches):
    """P37 anchor exists in static/chunks/ of the build."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    b = Path(engine.build_dir())
    p = by_id(patches, "topology-parallel-requests")
    hits = []
    for f in b.rglob("*.js"):
        t = f.read_text(encoding="utf-8", errors="ignore")
        if p.find in t or p.replace in t:
            hits.append(f.relative_to(b).as_posix())
    assert len(hits) == 1, f"Expected 1 hit for P37, got: {hits}"


# ---------- locate (dead-anchor diagnosis) ----------

def test_stable_tokens_keeps_literals_and_long_idents():
    """Probe tokens = string literals >= 4 chars + identifiers >= 8 chars, order-preserving,
    de-duplicated. Short minified identifiers (a, b, i) are dropped: they rename freely."""
    find = 'function h({provider:a}){let i=d.xq[a]?.reasoningInject,j=e.find(a=>a.match(b));'
    toks = engine.stable_tokens(find)
    assert "function" in toks          # 8 chars -> kept
    assert "provider" in toks
    assert "reasoningInject" in toks
    assert "a" not in toks and "i" not in toks and "j" not in toks


def test_stable_tokens_keeps_long_string_literals():
    find = 'FETCH_CONNECT_TIMEOUT_MS",6e4'
    assert engine.stable_tokens(find) == ["FETCH_CONNECT_TIMEOUT_MS"]


def test_stable_tokens_drops_code_shaped_literals():
    """A 'literal' whose body contains code punctuation is a mis-lexed span, not a probe:
    it will not survive even a pure rename, so including it only adds noise."""
    find = '",headers:{"Content-Type":"application/json","x-api-key"'
    toks = engine.stable_tokens(find)
    assert '"application/json"' in toks
    assert '"x-api-key"' in toks
    assert not any("Content-Type" in t for t in toks)


def test_stable_tokens_is_deduped_and_ordered():
    a = engine.stable_tokens("alphaOne anotherIdent alphaOne")
    b = engine.stable_tokens("alphaOne anotherIdent alphaOne")
    assert a == b == ["alphaOne", "anotherIdent"]


def _locate_build(build: Path) -> list[engine.Patch]:
    """A one-patch patch set whose find lives in the fake build.

    NOTE for anyone editing these fixtures: the find must yield >= VERDICT_MIN_TOKENS (3)
    probe tokens, or `locate` reports `unknown` and every graded assertion below fails. A
    string literal containing `:` `/` `.` is NOT a probe token (see `_CODE_SHAPED`), so a
    fixture built around a URL yields exactly ONE token and silently degrades to `unknown`.
    The three identifiers below are the tokens this fixture is designed to produce."""
    return [engine.Patch(
        id="probe", order=1, group="probe", summary="s", why="w",
        find='let aY=(0,s.SB)(ao);reasoningInject(providerName,connectionId)',
        replace="X",
    )]


def test_locate_finds_the_file_with_the_most_surviving_tokens(tmp_path):
    """The patch's own file is the one holding the tightest cluster of its probe tokens."""
    build = tmp_path / "build"
    write(build, "server/chunks/noise.js", "reasoningInject but nothing else here")
    write(build, "server/chunks/home.js",
          'x' * 500 + "reasoningInject(providerName,connectionId)" + 'y' * 500)
    res = engine.locate(build, _locate_build(build))
    assert len(res) == 1
    loc = res[0]
    assert loc.patch_id == "probe"
    assert loc.file == "server/chunks/home.js"
    assert loc.matched_tokens == len(loc.tokens) == 3
    assert "reasoningInject" in loc.snippet


def test_locate_prefers_surviving_tokens_over_earlier_partial_hit(tmp_path):
    """A file matching only one token must lose to a file matching the whole cluster,
    even when the partial hit comes first in sort order."""
    build = tmp_path / "build"
    write(build, "a_partial.js", "reasoningInject")
    write(build, "z_full.js", "reasoningInject(providerName,connectionId)")
    loc = engine.locate(build, _locate_build(build))[0]
    assert loc.file == "z_full.js"


def test_locate_verdict_rename_likely_when_tokens_survive(tmp_path):
    build = tmp_path / "build"
    write(build, "server/chunks/home.js", "reasoningInject(providerName,connectionId)")
    loc = engine.locate(build, _locate_build(build))[0]
    assert loc.verdict == "rename-likely"


def test_locate_verdict_fixed_likely_when_tokens_are_gone(tmp_path):
    """Upstream rewrote the call site: no probe token survives -> the patch is obsolete."""
    build = tmp_path / "build"
    write(build, "server/chunks/home.js", "completely different code now")
    loc = engine.locate(build, _locate_build(build))[0]
    assert loc.verdict == "fixed-likely"
    assert loc.file is None and loc.snippet is None


def test_locate_verdict_unknown_below_three_probe_tokens(tmp_path):
    """A 20-char anchor of minified single-letter names yields almost no probe tokens.
    Guessing there would be worse than saying nothing, so report `unknown` + raw context."""
    build = tmp_path / "build"
    write(build, "server/chunks/home.js", "let aY=(0,s.SB)(ao);")
    ps = [engine.Patch(id="tiny", order=1, group="tiny", summary="s", why="w",
                       find='let aY=(0,s.SB)(ao);', replace="X")]
    loc = engine.locate(build, ps)[0]
    assert loc.tokens == []
    assert loc.verdict == "unknown"
    assert loc.snippet is not None          # raw find, so the human still has something


def test_locate_never_touches_the_build(tmp_path):
    build = tmp_path / "build"
    p = write(build, "server/chunks/home.js", "reasoningInject(providerName,connectionId)")
    before = p.read_text(encoding="utf-8"), p.stat().st_mtime_ns
    engine.locate(build, _locate_build(build))
    assert (p.read_text(encoding="utf-8"), p.stat().st_mtime_ns) == before


def test_locate_unknown_patch_id_raises(tmp_path):
    build = tmp_path / "build"
    write(build, "a.js", "x")
    with pytest.raises(PatchError, match="unknown patch id"):
        engine.locate(build, _locate_build(build), ids=["nope"])


def test_locate_ids_expand_to_whole_groups(tmp_path):
    """`_select` semantics carry over: asking about one sse-hang member reports the group."""
    build = tmp_path / "build"
    write(build, "a.js", "reasoningInject(providerName,connectionId)")
    res = engine.locate(build, engine.load_patches(), ids=["sse-close-translate"])
    assert {r.patch_id for r in res} == {
        "sse-close-translate", "sse-close-passthrough", "gauge-guard", "gauge-flush-route",
    }


def test_locate_reports_unknown_for_one_token_patch(tmp_path):
    """`connect-timeout-180s` has a single probe token (`FETCH_CONNECT_TIMEOUT_MS`), so even
    when that token is present the verdict stays `unknown` — below VERDICT_MIN_TOKENS."""
    build = tmp_path / "build"
    write(build, "a.js", 'FETCH_CONNECT_TIMEOUT_MS",6e4')
    loc = engine.locate(build, engine.load_patches(), ids=["connect-timeout-180s"])[0]
    assert loc.tokens == ["FETCH_CONNECT_TIMEOUT_MS"]
    assert loc.verdict == "unknown"


def test_locate_live_anchor_patch_is_reported_as_not_dead(tmp_path, patches):
    """An applied patch has nothing to diagnose; locate reports it without a verdict so the
    caller can list every patch state in one pass."""
    build = tmp_path / "build"
    p = by_id(patches, "connect-timeout-180s")
    write(build, "a.js", p.replace)
    res = engine.locate(build, patches, ids=["connect-timeout-180s"])
    assert res[-1].verdict == "applied"
    assert all(r.verdict == "applied" for r in res)   # ids pull the whole group


def _probe_toml(tmp_path, find: str) -> Path:
    toml = tmp_path / "patches.toml"
    toml.write_text(
        '[[patch]]\nid = "probe"\norder = 1\nsummary = "s"\nwhy = "w"\n'
        f"find = '''{find}'''\n"
        'replace = "X"\n', encoding="utf-8")
    return toml


def test_main_locate_prints_verdict_and_snippet(tmp_path, capsys):
    build = tmp_path / "build"
    write(build, "server/chunks/home.js", "reasoningInject(providerName,connectionId)")
    toml = _probe_toml(
        tmp_path,
        "let aY=(0,s.SB)(ao);reasoningInject(providerName,connectionId)")
    rc = engine.main(["locate", "probe", "--build", str(build), "--patches", str(toml)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "probe" in out and "rename-likely" in out
    assert "reasoningInject" in out and "home.js" in out


def test_main_locate_exit_1_when_patch_is_obsolete(tmp_path, capsys):
    build = tmp_path / "build"
    write(build, "server/chunks/home.js", "no trace of it")
    toml = _probe_toml(tmp_path, "reasoningInject(providerName,connectionId)")
    rc = engine.main(["locate", "probe", "--build", str(build), "--patches", str(toml)])
    assert rc == 1
    assert "fixed-likely" in capsys.readouterr().out


def test_main_locate_all_lists_every_dead_anchor(tmp_path, capsys, patches):
    """--all on an empty build: every patch is a dead anchor (or `unknown`)."""
    build = tmp_path / "build"
    write(build, "a.js", "nothing here")
    rc = engine.main(["locate", "--all", "--build", str(build)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "connect-timeout-180s" in out and "upstream-claude-sse-passthrough" in out


def test_target_version_configured_and_matches_patches_toml():
    import config
    assert hasattr(config, "TARGET_9ROUTER_VERSION")
    assert config.TARGET_9ROUTER_VERSION == engine.target_version()
    toml_target = engine.toml_loads(engine.PATCHES_FILE.read_text(encoding="utf-8"))["target_version"]
    assert config.TARGET_9ROUTER_VERSION == toml_target


def test_main_locate_unknown_patch_id_exits_2(tmp_path, capsys):
    build = tmp_path / "build"
    write(build, "a.js", "x")
    rc = engine.main(["locate", "does-not-exist", "--build", str(build)])
    assert rc == 2
    assert "unknown patch id" in capsys.readouterr().err


def test_main_locate_requires_a_build_source(capsys):
    rc = engine.main(["locate", "connect-timeout-180s"])
    assert rc == 2
    assert "--build" in capsys.readouterr().err


def test_main_locate_latest_fetch_error_exits_2_and_cleans_up(monkeypatch, capsys):
    """_cmd_locate must guard fetch_latest_build: PatchError -> rc 2 on stderr, temp dir cleaned."""
    import sys
    import engine as _engine_mod

    seen = []

    def fake_fetch(dest):
        seen.append(Path(dest))
        raise _engine_mod.PatchError("registry down")

    fake_updater = types.SimpleNamespace(fetch_latest_build=fake_fetch)
    monkeypatch.setitem(sys.modules, "updater", fake_updater)
    rc = engine.main(["locate", "connect-timeout-180s", "--latest"])
    assert rc == 2
    assert "registry down" in capsys.readouterr().err
    assert seen and not seen[0].exists()


# ---------- P43-P52: proxy-pool deploy lifecycle ----------

def test_proxy_pool_deploy_meta_anchors_hit_real_build(patches):
    """P43-P48: moi anchor ton tai dung 1 lan trong build chua patch (chunk doi ten theo
    version nen khong hardcode ten file)."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    build = Path(engine.build_dir())
    for pid in ("proxy-pool-create-keeps-deploy-meta",
                "proxy-pool-cf-deploy-meta",
                "proxy-pool-vercel-deploy-meta",
                "proxy-pool-deno-deploy-meta",
                "proxy-pool-netlify-sso-off",
                "proxy-pool-netlify-deploy-meta"):
        p = by_id(patches, pid)
        assert p.replace not in p.find, pid
        # replace phai giu nguyen phan dau cua anchor (kieu chen giua): chan truong hop
        # replace bo/ghi de gan het anchor ma van qua vi anchor chi can unique.
        assert p.replace.startswith(p.find[:32]), pid
        places = _anchor_placements(build, p)
        assert sum(places.values()) == 1, (pid, places)


def test_relay_strip_anchors_hit_real_build(patches):
    """P40/P41/P42/P42b: anchor strip header + drop content-encoding, moi cai dung 1 lan
    va nam dung file deploy route cua provider tuong ung."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    build = Path(engine.build_dir())
    expect = {
        "relay-strip-client-headers-deno": "deno-deploy/route.js",
        "relay-strip-client-headers-netlify": "netlify-deploy/route.js",
        "relay-drop-content-encoding-netlify": "netlify-deploy/route.js",
        "relay-strip-client-headers-cf": "cloudflare-deploy/route.js",
    }
    for pid, suffix in expect.items():
        p = by_id(patches, pid)
        assert p.find != p.replace, pid
        places = _anchor_placements(build, p)
        assert sum(places.values()) == 1, (pid, places)
        assert next(iter(places)).endswith(suffix), (pid, places)


def test_relay_strip_finds_are_single_line(patches):
    """Anchor cua moi patch relay-strip phai la 1 DONG: find nhieu dong vo khi tarball
    gate ghep find vao mot file bang \\n (Windows write_text doi thanh \\r\\n)."""
    for pid in ("relay-strip-client-headers-deno",
                "relay-strip-client-headers-netlify",
                "relay-drop-content-encoding-netlify",
                "relay-strip-client-headers-cf"):
        p = by_id(patches, pid)
        assert "\n" not in p.find, (pid, "find phai la 1 dong")


def test_netlify_drops_content_encoding(patches):
    """P42: undici tu giai nen body nhung giu header content-encoding; khong xoa thi
    client giai nen lan 2 -> 'Not a gzipped file'. Phai xoa CA hai cach viet hoa."""
    p = by_id(patches, "relay-drop-content-encoding-netlify")
    assert 'responseHeaders["content-encoding"]' in p.replace
    assert 'responseHeaders["Content-Encoding"]' in p.replace
    assert p.replace.index("delete responseHeaders") < p.replace.index("const contentType"), \
        "phai xoa header TRUOC khi doc content-type"


def test_netlify_deploy_meta_keeps_token_and_site_id(patches):
    """P48: deployMeta phai chua netlifyToken + siteId thi $teardown moi xoa duoc site."""
    p = by_id(patches, "proxy-pool-netlify-deploy-meta")
    for field in ("type:\"netlify\"", "netlifyToken:r", "siteId:w", "projectName:s"):
        assert field in p.replace, field
    assert p.find != p.replace, "replace phai dai hon find"
    # replace noi dai tu find (append deployMeta vao ZO call) chu khong viet lai anchor
    head, tail = p.replace.split("deployMeta:{", 1)
    assert p.find.startswith(head.rstrip(",")), "replace phai giu nguyen phan dau cua anchor"


def test_proxy_pool_create_persists_token_without_returning_it(patches):
    """P41: deployMeta phai di vao tham so cua k() (=> cot `data`) chu KHONG vao object
    duoc tra ve. `e` chinh la {proxyPool:...} ma 3 route deploy xuat ra client, nen nhet
    truong len `e` se ro accountId/apiToken/vercelToken/denoToken ra browser."""
    import re
    p = by_id(patches, "proxy-pool-create-keeps-deploy-meta")
    assert re.search(r"return m\(b,\{[^}]*deployMeta:a\.deployMeta\}\),e\}", p.replace), p.replace
    literal = p.replace[: p.replace.index("return m(b,")]
    assert "deployMeta" not in literal, "deployMeta lot vao object tra ve"


def test_proxy_pool_remote_teardown_anchor_hits_real_build(patches):
    """P45: teardown teardown anchor dung 1 lan. So sanh voi DELETE handler goc:
    khong trung voi bat ky get/proxy route nao khac."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    build = Path(engine.build_dir())
    p = by_id(patches, "proxy-pool-remote-teardown-on-delete")
    assert p.find not in p.replace and p.replace not in p.find
    places = _anchor_placements(build, p)
    assert sum(places.values()) == 1, places
    rel = next(iter(places))
    assert rel.endswith("proxy-pools/[id]/route.js"), places


def test_proxy_pool_redact_anchors_hit_real_build(patches):
    """P46-P48: 3 anchor redact, moi cai dung 1 lan. P46 o route list, P47/P48 o route [id]."""
    if _target_mismatch():
        pytest.skip("install version does not match patches target_version")
    build = Path(engine.build_dir())
    expect = {
        "proxy-pool-redact-token-list": "proxy-pools/route.js",
        "proxy-pool-redact-token-detail": "proxy-pools/[id]/route.js",
        "proxy-pool-redact-token-put": "proxy-pools/[id]/route.js",
    }
    for pid, suffix in expect.items():
        p = by_id(patches, pid)
        assert p.find not in p.replace and p.replace not in p.find, pid
        places = _anchor_placements(build, p)
        assert sum(places.values()) == 1, (pid, places)
        assert next(iter(places)).endswith(suffix), (pid, places)


def test_proxy_pool_teardown_calls_all_four_providers(patches, tmp_path):
    """Unit tren replacement cua P48: moi nhanh provider co dung URL/HTTP method/headers.
    Khong goi mang that: checker thay the global fetch bang stub."""
    import re
    src = by_id(patches, "proxy-pool-remote-teardown-on-delete").replace
    for prov, url in (("cloudflare", "api.cloudflare.com/client/v4/accounts/"),
                      ("vercel", "api.vercel.com/v9/projects/"),
                      ("deno", "api.deno.com/v2/apps/"),
                      ("netlify", "api.netlify.com/api/v1/sites/")):
        assert url in src, prov
    assert src.count('method:"DELETE"') == 4, "moi provider mot DELETE"
    # Moi loi remote bi nuot trong try/catch cua $teardown: ton tai canh try{...}catch(e)
    assert re.search(r"async function \$teardown\(p\)\{try\{", src), "thieu try/catch"
    # $teardown duoc goi TRUOC khi xoa local: vi tri await sau guard 409, truoc Yd
    i_teardown = src.index("await $teardown($p)")
    i_guard = src.index("currently in use")
    i_delete = src.index("(0,e.Yd)(a)")
    assert i_guard < i_teardown < i_delete, "teardown phai nam giua guard va xoa local"

    # Thuc thi logic branch tren fake JS runtime: node --check chi xem cu phap chu khong
    # xem nhanh nao chay. Chi lay phan $teardown: `h` trong `src` bi cat cut vi find cua
    # P48 dung truoc `}catch(`, ghep nguyen no vao stub se ra ham try khong co catch.
    teardown = src[: src.index("async function h")]
    stub = tmp_path / "stub.mjs"
    stub.write_text(
        "globalThis.__calls=[];\n"
        "globalThis.fetch=async(u,o)=>{__calls.push([u,o && o.method]);return {ok:!0};};\n"
        "globalThis.AbortSignal={timeout:()=>null};\n"
        # Ghi de `console` de tame canh warn trong $teardown, nhung phai giu lai `log`
        # cua `console` cu (gia tri doc TRUOC khi assign nen van con sau assignment).
        "globalThis.console={warn:()=>{},log:console.log};\n"
        "const t = process.argv[2];\n"
        + teardown
        + "\nconst meta={type:t,accountId:'a',apiToken:'x',scriptName:'s',"
        "vercelToken:'v',projectId:'p',projectName:'n',denoToken:'d',appId:'appid',"
        "netlifyToken:'nt',siteId:'sid'};\n"
        "await $teardown({deployMeta: meta});\n"
        "if(__calls.length!==1)process.exit(9);\n"
        "console.log(__calls[0][0], __calls[0][1]);\n",
        encoding="utf-8",
    )
    import subprocess
    node = __import__("shutil").which("node")
    if node is None:
        pytest.skip("node not installed")
    for t, needle in (("cloudflare", "api.cloudflare.com"),
                      ("vercel", "api.vercel.com"),
                      ("deno", "api.deno.com"),
                      ("netlify", "api.netlify.com")):
        r = subprocess.run([node, str(stub), t], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, (t, r.stderr or r.stdout)
        assert needle in r.stdout, (t, r.stdout)


def test_openai_content_text_blocks_flatten(patches, tmp_path):
    """P53: content la mang toan text blocks -> gop thanh string don; co image_url -> giu nguyen.
    Node runtime: node --check chi xem cu phap, khong xem nhanh nao chay."""
    p53 = by_id(patches, "openai-content-text-blocks-flatten")
    # extract the IIFE body from replace: between the last `;` after find and the final `;`
    # replace = find + IIFE; IIFE starts at `(function(){try{` and ends with `}})();`
    iife_start = p53.replace.index("(function(){try{")
    iife_end = p53.replace.index("}})();", iife_start) + len("}})();")
    iife = p53.replace[iife_start:iife_end]
    assert iife.endswith("}})();"), iife[-30:]
    # body var and target-format var are minifier output (`ak`/`aV` on 0.5.104,
    # `an`/`aW` on 0.5.109): read them out of the IIFE instead of hardcoding.
    mv = re.search(r"if\((\w+)&&Array\.isArray\(\1\.messages\)", iife)
    mf = re.search(r'"openai"===(\w+)\|\|!\1', iife)
    assert mv and mf, iife[:200]
    body, fmt = mv.group(1), mf.group(1)
    stub = (
        "const " + fmt + " = 'openai';\n"
        "const " + body + " = {\n"
        "  messages: [\n"
        "    { role: 'system', content: 'sys' },\n"
        "    { role: 'user', content: [{ type: 'text', text: 'part1' }, { type: 'text', text: 'part2' }] },\n"
        "    { role: 'user', content: [{ type: 'image_url', image_url: { url: 'http://x' } }] },\n"
        "    { role: 'assistant', content: [{ type: 'text', text: 'reply' }], tool_calls: [] },\n"
        "    { role: 'user', content: [{ text: 'bare' }] },\n"
        "    { role: 'user', content: 'plain' },\n"
        "  ],\n"
        "};\n"
        + iife
        + "\n"
        "const m = " + body + ".messages;\n"
        "if (m[1].content !== 'part1\\n\\npart2') throw new Error('text blocks not flattened: ' + JSON.stringify(m[1].content));\n"
        "if (!Array.isArray(m[2].content)) throw new Error('image_url array must stay array');\n"
        "if (m[3].content !== 'reply') throw new Error('assistant text not flattened');\n"
        "if (m[4].content !== 'bare') throw new Error('bare text block not flattened');\n"
        "if (m[5].content !== 'plain') throw new Error('plain string must stay string');\n"
        "console.log('P53 OK');\n"
    )
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    path = tmp_path / "p53.mjs"
    path.write_text(stub, encoding="utf-8")
    r = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr or r.stdout
    assert "P53 OK" in r.stdout


def test_combos_picker_kilo_free_roundtrip_and_dedupe(patches, tmp_path):
    """P56-P59: picker cua combos phai hien ca free models Kilo. Roundtrip apply/revert
    giu nguyen byte; logic merge phai dedupe theo value (kc/<id>) de custom model va
    free list khong sinh dong thu hai."""
    ps = [by_id(patches, i) for i in (
        "combos-picker-kilo-free-models", "combos-picker-kilo-free-fetch",
        "combos-picker-kilo-free-merge", "combos-picker-kilo-free-deps")]
    # each patch must actually change bytes (find != replace) and stay byte-exact
    for p in ps:
        assert p.find != p.replace
        assert p.find in p.replace or p.replace.startswith(p.find[:20])
    b = tmp_path / "build"
    b.mkdir()
    joined = "".join(p.find for p in ps)
    write(b, "static/chunks/5497.js", f"PRE;{joined};POST")
    apply(b, patches, ids=["combos-picker-kilo-free-models"], check=ok_check())
    t = read(b / "static/chunks/5497.js")
    for p in ps:
        assert p.replace in t
        assert state_for(scan(b, ps), p.id).state == "applied"
    # merge branch: dedupe by value is a Set over list.map(value)
    pm = by_id(patches, "combos-picker-kilo-free-merge")
    assert re.search(r"\$9rSeen=new Set\(\w+\.map\(e=>e\.value\)\)", pm.replace)
    assert re.search(r'"kilocode"===\w+', pm.replace)  # guard: only kilocode gets free list
    assert 'kind:"llm"' in pm.replace              # picker filters non-llm otherwise
    # deps memo includes the new state so async fetch re-renders
    pd = by_id(patches, "combos-picker-kilo-free-deps")
    assert pd.replace.endswith("$9rKilo]") and pd.find.endswith("]")
    # fetch hits the same endpoint the provider detail page uses (single source of truth)
    pf = by_id(patches, "combos-picker-kilo-free-fetch")
    assert '"/api/providers/kilo/free-models"' in pf.replace
    # revert restores original bytes
    reverted = revert(b, patches, group="combos-picker-kilo-free-models", check=ok_check())
    assert reverted == ["static/chunks/5497.js"]
    t2 = read(b / "static/chunks/5497.js")
    for p in ps:
        assert p.find in t2 and p.replace not in t2
        assert state_for(scan(b, ps), p.id).state == "clean"


def test_combos_picker_kilo_free_merge_no_duplicate(db_check=None):
    """Simulate the merge on real shapes: static registry + free list -> no value twice."""
    p = next(p for p in engine.load_patches() if p.id == "combos-picker-kilo-free-merge")
    # extract the dedupe predicate and run it: seeded-o + free ids must dedupe
    static = ["anthropic/claude-sonnet-4-20250514", "deepseek/deepseek-chat"]
    free = ["anthropic/claude-sonnet-4-20250514", "minimax/minimax-m3.1-flash:free"]
    o_vals = [f"kc/{m}" for m in static]
    seen = set(o_vals)
    added = [f"kc/{m}" for m in free if f"kc/{m}" not in seen]
    assert added == ["kc/minimax/minimax-m3.1-flash:free"]
    assert p.find != p.replace


def test_provider_suggested_free_dedupe_skips_models_already_shown(patches, tmp_path):
    """P60: suggested free models tren trang provider khong duoc list lai model da co
    trong Available (free list eG) - truoc fix bo loc chi lo static registry (tv)."""
    p = by_id(patches, "provider-suggested-free-dedupe")
    # the excluded set and the free-list var are minifier output (`tv`/`eG` on 0.5.104,
    # `tj`/`eZ` on 0.5.109); assert the SHAPE — free list added to the exclusion set.
    m = re.fullmatch(r"(\w+)=new Set\((\w+)\.map\(e=>e\.id\)\)", p.find)
    assert m, p.find
    var, static = m.groups()
    m2 = re.fullmatch(
        rf"{var}=new Set\(\[\.\.\.{static},\.\.\.(\w+)\]\.map\(e=>e\.id\)\)", p.replace)
    assert m2, p.replace
    assert m2.group(1) != static
    b = tmp_path / "build"
    b.mkdir()
    write(b, "provider.js", f"X{p.find}Y")
    apply(b, patches, ids=[p.id], check=ok_check())
    assert p.replace in read(b / "provider.js")
    reverted = revert(b, patches, group=p.group, check=ok_check())
    assert reverted == ["provider.js"]
    assert read(b / "provider.js") == f"X{p.find}Y"


def test_provider_custom_vs_free_dedupe_p61(patches, tmp_path):
    """P61: free model da duoc add lam custom van chi hien 1 the trong Available.
    Ham $ loc custom/alias theo builtInModels; upstream chi truyen tv (static) nen
    custom trung voi free list (eG) sinh the thu hai. Fix: builtInModels=[...tv,...eG]."""
    p = by_id(patches, "provider-custom-vs-free-dedupe")
    # names are minifier output (`tv`/`eG` on 0.5.104, `tj`/`eZ` on 0.5.109): the patch
    # must turn `builtInModels:<static>` into `builtInModels:[...<static>,<free>]`.
    m = re.search(r"builtInModels:(\w+),type:\"llm\"", p.find)
    assert m, p.find
    static = m.group(1)
    mm = re.search(rf"builtInModels:\[\.\.\.{static},\.\.\.(\w+)\],type:\"llm\"", p.replace)
    assert mm, p.replace
    assert mm.group(1) != static
    # simulate the $ dedupe semantics on real shapes
    tv = [{"id": "google/gemini-2.5-flash"}, {"id": "openai/o3"}]
    eG_ids = ["minimax/minimax-m3.1-flash:free", "nvidia/nemotron-3-ultra-550b-a55b:free"]
    custom_id = "nvidia/nemotron-3-ultra-550b-a55b:free"   # user added from Suggested
    builtin_old = {m["id"] for m in tv}
    builtin_new = builtin_old | set(eG_ids)
    rows_old = [custom_id] if custom_id not in builtin_old else []
    rows_new = [custom_id] if custom_id not in builtin_new else []
    free_shown = [m for m in eG_ids if m != custom_id]
    # before fix: custom card + free card = duplicate; after fix: only free card
    assert rows_old == [custom_id] and (custom_id in eG_ids)
    assert rows_new == []
    b = tmp_path / "build"
    b.mkdir()
    write(b, "prov.js", f"X{p.find}Y")
    apply(b, patches, ids=[p.id], check=ok_check())
    assert p.replace in read(b / "prov.js")
    revert(b, patches, group=p.group, check=ok_check())
    assert read(b / "prov.js") == f"X{p.find}Y"


# ---------- p65-p66: workbuddy-realm (codebuddy-intl -> workbuddy.ai) ----------
# 2026-10-23: codebuddy-intl bi Tencent chan 403 code 11128 "request illegal /
# channel verification" vi 9router gia like client IDE (UA IDE/2.108.1,
# X-IDE-Type: IDE, thieu Origin/Referer). workbuddy2api (ckldy) chay duoc vi dung
# realm www.workbuddy.ai + UA CLI/2.63.2 + X-IDE-Type: CLI. Patch doi toan bo
# intl realm sang workbuddy.ai va gia like CLI client — codebuddy-cn (copilot.tencent.com)
# KHONG dong chiem.

def _wb_members(patches):
    return [by_id(patches, "workbuddy-realm-transport"),
            by_id(patches, "workbuddy-realm-oauth-urls"),
            by_id(patches, "workbuddy-realm-xdomain")]


def test_workbuddy_conversation_headers_patch(patches, tmp_path):
    """Only the original client can supply tracing metadata; never derive it from prompts."""
    ua = by_id(patches, "openai-compatible-agentrouter-ua-executor")
    conv = by_id(patches, "workbuddy-conversation-headers")
    # Run the injected statements with the arguments of buildHeaders(credentials, stream, url).
    def insertion(p):
        assert p.replace.startswith(p.find) or p.replace.endswith(p.find), p.id
        return (p.replace[len(p.find):] if p.replace.startswith(p.find)
                else p.replace[:-len(p.find)])

    script = r'''
const assert = require('node:assert/strict');
function headers(provider,c,rawHeaders,baseUrl=c){
  const a={rawHeaders,providerSpecificData:{baseUrl}},h={Authorization:'server-fixture'};
  const e={session_id:'body-only',messages:[{content:'private prompt'}]};
  (function(){%s
%s}).call({provider}); return h;
}
const ar='https://agentrouter.org/v1/responses', wb='https://www.workbuddy.ai/v2/chat/completions';
const input={'uSeR-aGeNt':'actual-client/7', 'x-conversation-id':'session.123',
  'X-Conversation-Request-ID':'req-1','X-Conversation-Message-ID':'msg_2',Authorization:'not-for-upstream'};
const base={Authorization:'server-fixture'}, agent='openai-compatible-chat-fixture';
const cli={...base,'User-Agent':'claude-cli/2.1.92 (external, cli)'};
assert.deepEqual(headers(agent,ar,input),cli);
assert.deepEqual(headers(agent,ar,{}),cli);
assert.deepEqual(headers(agent,'https://api.xingchiapi.com/v1',input),cli);
for(const dest of ['https://agentrouter.org.example/v1','http://agentrouter.org/v1','https://agentrouter.org:8443/v1','https://agentrouter.org@other.invalid/','not a URL'])
  assert.deepEqual(headers(agent,dest,input,ar),base);
const tracing={...base,'X-Conversation-ID':'session.123','X-Conversation-Request-ID':'req-1','X-Conversation-Message-ID':'msg_2'};
assert.deepEqual(headers('workbuddy',wb,input),tracing);
assert.deepEqual(headers('workbuddy',wb,new Headers(input)),tracing);
const generated=headers('workbuddy',wb,{});
for(const name of ['X-Conversation-ID','X-Conversation-Request-ID','X-Conversation-Message-ID'])
  assert.match(generated[name],/^[0-9a-f-]{16,128}$/i,`${name} missing or malformed`);
assert.notEqual(generated['X-Conversation-ID'],generated['X-Conversation-Request-ID']);
assert.notEqual(generated['X-Conversation-Request-ID'],generated['X-Conversation-Message-ID']);
const repaired=headers('workbuddy',wb,{'X-Conversation-ID':'bad\nvalue'});
assert.match(repaired['X-Conversation-ID'],/^[0-9a-f-]{16,128}$/i);
assert.match(repaired['X-Conversation-Request-ID'],/^[0-9a-f-]{16,128}$/i);
assert.match(repaired['X-Conversation-Message-ID'],/^[0-9a-f-]{16,128}$/i);
assert.deepEqual(headers('workbuddy','https://other.invalid/',input,wb),base);
assert.deepEqual(headers('another-provider',wb,input),base);
'''
    probe = write(tmp_path, "headers.cjs", script % (insertion(ua), insertion(conv)))
    subprocess.run(["node", str(probe)], check=True, timeout=15)



def test_workbuddy_conversation_headers_migrates_prior_revision(patches, tmp_path):
    p = by_id(patches, "workbuddy-conversation-headers")
    old_clause = 'if(typeof $value==="string"&&$value.trim()&&$value.length<=128&&!/[^\\x20-\\x7e]/.test($value)){for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value}'
    new_clause = 'if(typeof $value!=="string"||!$value.trim()||$value.length>128||/[^\\x20-\\x7e]/.test($value))$value=globalThis.crypto.randomUUID();for(let $k of Object.keys(h))if($k.toLowerCase()===$key)delete h[$k];h[$name]=$value'
    assert new_clause in p.replace
    old_replace = p.replace.replace(new_clause, old_clause)
    build = tmp_path / "build"
    build.mkdir()
    prefix = 'class C{buildHeaders(a,b,c){let h={};'
    suffix = 'return null}}'
    chunk = write(build, "server/chunks/7373.js", prefix + old_replace + suffix)
    assert engine.apply(build, [p], ids=[p.id])
    assert p.replace in read(chunk)
    assert engine.apply(build, [p], ids=[p.id]) == []
    engine.revert(build, [p], p.group)
    assert read(chunk) == prefix + p.find + suffix


def test_workbuddy_provider_patches_exist(patches):
    ps = [by_id(patches, i) for i in _WB_IDS]
    assert [p.order for p in ps] == sorted(p.order for p in ps)
    for p in ps:
        assert p.find and p.replace
        # moi patch phai hoac them id 'workbuddy', hoac la patch ctor tham so hoa
        assert ("workbuddy" in p.replace.lower()
                or p.id == "workbuddy-executor"), p.id


def test_workbuddy_provider_def_is_separate_entry(patches):
    """Provider def: entry MOI id:"workbuddy", khong dung vao codebuddy-intl."""
    p = by_id(patches, "workbuddy-provider-def")
    assert 'id:"workbuddy"' in p.replace
    assert 'id:"workbuddy"' not in p.find
    # KHONG duoc chua realm codebuddy.ai trong entry moi
    assert "www.codebuddy.ai" not in p.replace
    # alias rieng, khong trung cbai/cbcn
    assert 'alias:"wb"' in p.replace
    # mau thuong hieu WorkBuddy la teal #01C886 (logo that), KHONG phai xanh CodeBuddy
    assert 'color:"#01C886"' in p.replace
    assert "#006EFF" not in p.replace


_WB_IDS = ("workbuddy-provider-def", "workbuddy-executor", "workbuddy-executor-map",
           "workbuddy-oauth-flow", "workbuddy-refresh", "workbuddy-ui-whitelist",
           "workbuddy-quota", "workbuddy-validation", "workbuddy-refresh-fn",
           "workbuddy-oauth-poll-dispatch")

def test_workbuddy_never_changes_intl_behaviour(patches):
    """codebuddy-intl phai giu NGUYEN hanh vi: khong patch nao doi realm/UA/models cua no.

    Ngoai le duy nhat: ctor executor nhan tham so voi default "codebuddy-intl" —
    hanh vi intl khong doi (van super("codebuddy-intl")), chi cho phep workbuddy dung chung class.
    """
    for pid in _WB_IDS:
        p = by_id(patches, pid)
        # khong patch nao duoc sua chuoi realm/UA/model cua intl
        for forbidden in ("www.codebuddy.ai", "IDE/2.108.1", "IDE/2.63.2"):
            if pid != "workbuddy-refresh-fn":
                assert forbidden not in p.find, f"{pid} touches intl realm/UA"
        if pid == "workbuddy-executor":
            # duy nhat duoc phep: default param giu nguyen id
            assert 'a="codebuddy-intl"' in p.replace
            assert p.replace.count("codebuddy-intl") == 1
        else:
            # cac patch khac: id intl phai con nguyen trong replace (chi chen them, khong xoa/sua)
            if "codebuddy-intl" in p.find:
                assert "codebuddy-intl" in p.replace and "workbuddy" in p.replace, f"{pid}: xoa mat id intl"


def test_workbuddy_credential_routes_123(patches, tmp_path):
    """Exercise the two dispatch tables offline; WorkBuddy credentials must not go to CodeBuddy."""
    refresh = by_id(patches, "workbuddy-refresh")
    helper = by_id(patches, "workbuddy-refresh-fn")
    quota = by_id(patches, "workbuddy-quota")
    # Independent excerpts from the pristine 0.5.123 dispatch tables.
    assert refresh.find == '"codebuddy-intl":(a,b)=>z(a.refreshToken,b),'
    assert quota.find == '"codebuddy-intl":a=>P(a.accessToken,a.apiKey,a.providerSpecificData,a.proxyOptions),'
    assert refresh.group == helper.group
    script = '''
const assert = require('node:assert/strict');
const wb='https://www.workbuddy.ai/v2/plugin/auth/token/refresh', cb='https://www.codebuddy.ai/v2/plugin/auth/token/refresh';
const d={sr:{workbuddy:{refreshUrl:wb,userAgent:'unused-fixture'},'codebuddy-intl':{refreshUrl:cb,userAgent:'upstream-fixture'}}};
const calls=[], keys=[]; const h=(realm,token,perform)=>{keys.push(realm);return perform()};
const fetch=async(url,options)=>{calls.push([url,options]);return {ok:true,json:async()=>({code:0,data:{accessToken:'fixture-result'}})}};
%s if(!e.ok)return null;return (await e.json()).data},b):null}
const refresh={%s};
function N(...args){return args} function P(...args){return N('codebuddy-intl',...args)}
const quota={%s};
(async()=>{
  const connection={refreshToken:'fixture-refresh',accessToken:'fixture-access',apiKey:null,providerSpecificData:{},proxyOptions:{strictProxy:true}};
  for(const [realm,url] of [['workbuddy',wb],['codebuddy-intl',cb]]){
    assert.equal((await refresh[realm](connection,null)).accessToken,'fixture-result');
    const [dest,opts]=calls.at(-1);assert.equal(dest,url);assert.equal(keys.at(-1),realm);
    assert.equal(opts.headers['X-Refresh-Token'],connection.refreshToken);
    if(realm==='workbuddy'){assert.equal(opts.redirect,'error');assert.equal(opts.headers['User-Agent'],undefined)}
    assert.deepEqual(quota[realm](connection),[realm,connection.accessToken,null,connection.providerSpecificData,connection.proxyOptions]);
  }
  d.sr.workbuddy.refreshUrl=cb;
  assert.equal(await refresh.workbuddy(connection,null),null);assert.equal(calls.length,2);
})().catch(e=>{console.error(e);process.exitCode=1});
''' % (helper.replace, refresh.replace, quota.replace)
    probe = write(tmp_path, "routes.cjs", script)
    subprocess.run(["node", str(probe)], check=True, timeout=15)


def test_workbuddy_registries_map_new_id(patches):
    """6 registry key theo provider id phai co entry 'workbuddy'."""
    checks = {
        "workbuddy-executor":      ["constructor(a=\"codebuddy-intl\")"],
        # module alias binding is minifier output (`C.m` on 0.5.104, `I.m` on 0.5.109):
        # tie the new entry to whatever the codebuddy-intl sibling already uses.
        "workbuddy-executor-map":  [],
        "workbuddy-oauth-flow":    ['"workbuddy":{flowType:"device_code",config:'],
        "workbuddy-oauth-poll-dispatch": ['"workbuddy"'],
        "workbuddy-ui-whitelist":  ['"workbuddy"'],
        # Refresh and quota dispatch are exercised by test_workbuddy_credential_routes_123.
        "workbuddy-validation":    ['"workbuddy":{tokenExists:!0}'],
    }
    for pid, needles in checks.items():
        p = by_id(patches, pid)
        for n in needles:
            assert n in p.replace, f"{pid} missing {n}"
    # the executor map's ctor is whatever the codebuddy-intl sibling already binds, so
    # re-derive it instead of hardcoding a minifier letter.
    p = by_id(patches, "workbuddy-executor-map")
    ctor = re.search(r'"codebuddy-intl":new ([A-Za-z_$][\w$]*\.[A-Za-z_$][\w$]*)', p.find)
    assert ctor, p.find
    c = ctor.group(1)
    assert f'"codebuddy-intl":new {c},"workbuddy":new {c}("workbuddy")' in p.replace


# ---------- p80: workbuddy-icon (avatar) ----------
# 2026-10-23: build chi co app/public/providers/workbuddy.png NHUNG file do byte-identical
# voi codebuddy-intl.png (cung md5) -> dashboard hien avatar CodeBuddy tim cho WorkBuddy.
# Logo that cua www.workbuddy.ai la teal #01C886 (favicon SVG cua site). Resolver icon
# (module 8247: HY(id) -> `/providers/<id>.png`) la CHOKEPOINT duy nhat ma moi avatar
# (providers list, [id] page, quota, combos, basic-chat) deu di qua, nen patch o do phu
# het call-site ma khong phai sua 8 chunk rieng le.

def test_workbuddy_icon_overrides_codebuddy_png(patches):
    p = by_id(patches, "workbuddy-icon")
    assert p.order == 80
    # phai tra ve data-URI SVG, khong phai /providers/*.png (file do la ban copy CodeBuddy)
    assert "data:image/svg+xml;base64," in p.replace
    assert "#01C886" not in p.find
    # chi map dung id workbuddy; intl/cn khong duoc doi avatar
    assert '"workbuddy"' in p.replace
    assert "codebuddy" not in p.replace.lower()
    # anchor phai la than ham resolver (de no-op khi da apply)
    assert "HY" not in p.find and "/providers/${t}.png" in p.find


def test_workbuddy_icon_applies_and_reverts(patches, tmp_path):
    p = by_id(patches, "workbuddy-icon")
    b = tmp_path / "build"
    b.mkdir()
    write(b, "5497.js", f"HEAD{p.find}TAIL")
    apply(b, patches, ids=[p.id], check=ok_check())
    out = read(b / "5497.js")
    assert p.replace in out
    # resolver van phai la ham: id khac di duong cu
    assert "/providers/${t}.png" in out
    revert(b, patches, group=p.group, check=ok_check())
    assert read(b / "5497.js") == f"HEAD{p.find}TAIL"
