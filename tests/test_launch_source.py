"""Bật/tắt router trên máy ngoài (2026-12-12: người dùng `DEll 7630`, patcher để ở `D:\\Dowload D`).

Router bật tay bằng `9router` thì chạy, mà dashboard Tắt không được (cli.js cha bật lại server
1s sau khi con bị kill) và Bật không được (đường dẫn có dấu cách). Không kill process thật,
không gọi npm thật: mọi subprocess đều được monkeypatch, trừ hai test chạy `node` thật trên
một script chỉ in chữ LAUNCH_OK.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

import app_paths
import boot_doctor
import engine
import updater

REAL_NODE = app_paths.which_on_path("node")
SPACE = "DEll 7630"          # tên người dùng có dấu cách => `npm root -g` có dấu cách


def _install(tmp_path: Path) -> Path:
    cur = tmp_path / SPACE / "npm" / "node_modules" / "9router"
    (cur / "app").mkdir(parents=True)
    return cur


# ---------- tìm node/npm: chỉ trên PATH ----------

def test_which_on_path_never_resolves_from_the_working_directory(monkeypatch, tmp_path):
    """Exe double-click từ thư mục tải về thì cwd = thư mục đó. Một node.exe bỏ chung chỗ
    (portable Node) làm `shutil.which` bỏ qua Node đã cài, patcher đọc `npm root -g` nhầm bản."""
    cwd, bindir = tmp_path / "Dowload D", tmp_path / "Program Files" / "nodejs"
    cwd.mkdir()
    bindir.mkdir(parents=True)
    (cwd / "node.exe").write_bytes(b"MZ")
    (bindir / "node.exe").write_bytes(b"MZ")
    (bindir / "npm.cmd").write_text("x", encoding="ascii")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setenv("PATH", str(bindir))
    assert os.path.isabs(shutil.which("node")) is False      # hành vi của stdlib cần chặn
    assert os.path.normcase(app_paths.which_on_path("node")) == os.path.normcase(str(bindir / "node.exe"))
    assert os.path.normcase(app_paths.which_on_path("npm.cmd")) == os.path.normcase(str(bindir / "npm.cmd"))

    # entry rỗng và "." của PATH cũng nghĩa là "thư mục hiện hành" — bỏ qua luôn
    monkeypatch.setenv("PATH", f";{os.curdir}")
    assert app_paths.which_on_path("node") is None
    assert app_paths.which_on_path("npm.cmd") is None


def test_node_and_npm_lookups_all_go_through_which_on_path(monkeypatch):
    npm_on_path = app_paths.which_on_path("npm.cmd")
    assert updater.NODE == REAL_NODE and updater.NPM == npm_on_path      # hằng số lúc import cũng vậy
    asked = []
    monkeypatch.setattr(app_paths, "which_on_path", lambda name: asked.append(name))
    with pytest.raises(engine.PatchError, match="npm not found"):
        engine.install_dir()
    with pytest.raises(engine.PatchError, match="node not found"):
        engine.node_check("x.js")
    assert boot_doctor.check_node()[0] is False
    assert boot_doctor.install_9router() == (False, "Không tìm thấy npm để cài đặt")
    assert set(asked) == {"npm.cmd", "npm", "node"}     # không có npm.cmd thì mới hỏi tiếp npm


# ---------- Bật: đường dẫn có dấu cách ----------

def _launch(cmd: str, cwd: Path) -> subprocess.CompletedProcess:
    # đúng cách _launch_port_cmd spawn: một chuỗi, shell=False
    return subprocess.run(cmd, shell=False, cwd=cwd, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120)


def _fake_server(cur: Path) -> Path:
    script = cur / "app" / "custom-server.js"
    script.write_text('console.log("LAUNCH_OK", process.argv[1])\n', encoding="utf-8")
    return script


@pytest.mark.skipif(REAL_NODE is None, reason="cần node trên PATH")
def test_default_router_cmd_runs_when_the_install_path_has_a_space(monkeypatch, tmp_path):
    cur = _install(tmp_path)
    script = _fake_server(cur)
    monkeypatch.setattr(updater, "NODE", REAL_NODE)
    monkeypatch.setattr(engine, "install_dir", lambda: cur)
    r = _launch(updater._default_router_cmd(), cur / "app")
    assert r.returncode == 0, r.stderr
    assert "LAUNCH_OK" in r.stdout and str(script) in r.stdout


@pytest.mark.skipif(REAL_NODE is None, reason="cần node trên PATH")
def test_default_router_cmd_runs_when_the_node_path_has_a_space(monkeypatch, tmp_path):
    """Node cài chuẩn nằm ở C:\\Program Files\\nodejs. Shim .cmd đóng vai node ở đường dẫn có
    dấu cách (không copy node.exe 80 MB vào test)."""
    cur = _install(tmp_path)
    _fake_server(cur)
    shim = tmp_path / "Program Files" / "nodejs"
    shim.mkdir(parents=True)
    (shim / "node.cmd").write_bytes(f'@"{REAL_NODE}" %*\r\n'.encode("ascii"))   # .cmd bắt buộc CRLF
    monkeypatch.setattr(updater, "NODE", str(shim / "node.cmd"))
    monkeypatch.setattr(engine, "install_dir", lambda: cur)
    r = _launch(updater._default_router_cmd(), cur / "app")
    assert r.returncode == 0, r.stderr
    assert "LAUNCH_OK" in r.stdout


def test_split_cmdline_keeps_a_quoted_path_with_spaces():
    exe, script = r"C:\Program Files\nodejs\node.exe", str(Path("C:/Users") / SPACE / "9router/app/custom-server.js")
    assert updater._split_cmdline(f'"{exe}" --max-old-space-size=6144 "{script}"') == [exe, "--max-old-space-size=6144", script]
    assert updater._split_cmdline("node --flag x.js") == ["node", "--flag", "x.js"]


def test_saved_router_cmd_with_a_space_in_its_path_is_replayed(monkeypatch, tmp_path):
    """Lệnh chụp lúc Tắt có đường dẫn chứa dấu cách: không được coi là bản cài cũ."""
    cur = _install(tmp_path)
    (cur / "app" / "custom-server.js").write_text("x", encoding="utf-8")
    monkeypatch.setattr(engine, "install_dir", lambda: cur)
    monkeypatch.setattr(updater, "STACK_STATE_FILE", tmp_path / "stack.json")
    saved = f'"C:\\Program Files\\nodejs\\node.exe" --max-old-space-size=6144 "{cur / "app" / "custom-server.js"}"'
    (tmp_path / "stack.json").write_text(json.dumps({"router_cmd": saved}), encoding="utf-8")
    monkeypatch.setattr(updater, "pid_on_port", lambda port: None)
    monkeypatch.setattr(updater, "_wait_port", lambda port, timeout: True)
    pops = []
    monkeypatch.setattr(subprocess, "Popen",
                        lambda cmd, **kw: pops.append(cmd) or type("P", (), {"pid": 1})())
    assert updater.start_router(lambda e: None)
    assert pops == [saved]


def test_saved_router_cmd_from_another_install_is_still_dropped(monkeypatch, tmp_path):
    """Dấu cách không được làm lỏng luật cũ: script nằm ngoài install_dir thì vẫn bỏ."""
    old = tmp_path / SPACE / "old" / "9router"
    (old / "app").mkdir(parents=True)
    (old / "app" / "custom-server.js").write_text("x", encoding="utf-8")
    cur = _install(tmp_path)
    (cur / "app" / "custom-server.js").write_text("x", encoding="utf-8")
    monkeypatch.setattr(engine, "install_dir", lambda: cur)
    monkeypatch.setattr(updater, "STACK_STATE_FILE", tmp_path / "stack.json")
    stale = f'node "{old / "app" / "custom-server.js"}"'
    (tmp_path / "stack.json").write_text(json.dumps({"router_cmd": stale}), encoding="utf-8")
    monkeypatch.setattr(updater, "pid_on_port", lambda port: None)
    monkeypatch.setattr(updater, "_wait_port", lambda port, timeout: True)
    pops = []
    monkeypatch.setattr(subprocess, "Popen",
                        lambda cmd, **kw: pops.append(cmd) or type("P", (), {"pid": 1})())
    assert updater.start_router(lambda e: None)
    assert pops and stale not in pops and "custom-server.js" in pops[0]


# ---------- Tắt: cli.js cha giám sát server ----------

LISTENER, BOSS = 4321, 8765


def _stop_fixture(monkeypatch, tmp_path, cur, boss_cmd):
    child_cmd = f'"C:\\Program Files\\nodejs\\node.exe" --max-old-space-size=6144 "{cur / "app" / "custom-server.js"}"'
    monkeypatch.setattr(engine, "install_dir", lambda: cur)
    monkeypatch.setattr(updater, "STACK_STATE_FILE", tmp_path / "stack.json")
    monkeypatch.setattr(updater, "pid_on_port",
                        lambda port: LISTENER if port == updater.ROUTER_PORT else None)
    monkeypatch.setattr(updater, "_parent_pid", lambda pid: BOSS if pid == LISTENER else None)
    cmdlines = {LISTENER: child_cmd, BOSS: boss_cmd}
    monkeypatch.setattr(updater, "_process_cmdline", lambda pid: cmdlines.get(pid))
    monkeypatch.setattr(updater, "_wait_port_closed", lambda port, timeout=0: True)
    monkeypatch.setattr(updater, "_tunnel_pid_alive", lambda: None)
    kills = []
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **kw: kills.append(cmd) or subprocess.CompletedProcess(cmd, 0, "SUCCESS", ""))
    return child_cmd, kills


def test_stop_router_kills_the_cli_supervisor_not_only_its_server(monkeypatch, tmp_path):
    """`9router` chạy qua CLI: cli.js là cha của server và tự spawn lại server 1s sau khi con
    chết != 0 (tryRestart). Kill mỗi process nghe cổng = Tắt xong nó hồi sinh liền.
    Router KHÔNG dùng /T (patch tunnel-detached-spawn): cloudflared con detached phải sống sót
    để giữ hostname quick tunnel; cli.js và server bị tắt riêng từng process."""
    cur = _install(tmp_path)
    (cur / "cli.js").write_text("x", encoding="utf-8")
    child_cmd, kills = _stop_fixture(
        monkeypatch, tmp_path, cur, f'"C:\\Program Files\\nodejs\\node.exe" "{cur / "cli.js"}" --tray -p 20128"')
    events = []
    assert updater.stop_router(events.append)
    assert kills == [["taskkill", "/PID", str(BOSS), "/F"], ["taskkill", "/PID", str(LISTENER), "/F"]]
    # Bật lại = lệnh của server, không phải của cli.js (spawn lại cli.js = tắt không được lần nữa)
    assert json.loads((tmp_path / "stack.json").read_text(encoding="utf-8"))["router_cmd"] == child_cmd
    assert any("giám sát" in e["text"] for e in events)


def test_stop_router_keeps_the_detached_cloudflared_tunnel(monkeypatch, tmp_path):
    cur = _install(tmp_path)
    _, kills = _stop_fixture(monkeypatch, tmp_path, cur, None)
    monkeypatch.setattr(updater, "_tunnel_pid_alive", lambda: 7777)
    events = []
    assert updater.stop_router(events.append)
    assert kills == [["taskkill", "/PID", str(LISTENER), "/F"]]
    assert any("giữ cloudflared pid 7777" in e["text"] for e in events)


@pytest.mark.parametrize("boss_cmd", [
    f'"C:\\Program Files\\nodejs\\node.exe" "{Path("D:/other/9router/cli.js")}"',   # ngoài install_dir
    f'"C:\\Users\\{SPACE}\\9router-patch.exe" --tray',                              # cha là chính patcher
    None,                                                                           # không đọc được cmdline
])
def test_stop_router_leaves_a_parent_that_is_not_the_supervisor_alone(monkeypatch, tmp_path, boss_cmd):
    cur = _install(tmp_path)
    _, kills = _stop_fixture(monkeypatch, tmp_path, cur, boss_cmd)
    assert updater.stop_router(lambda e: None)
    assert kills == [["taskkill", "/PID", str(LISTENER), "/F"]]


def test_stop_headroom_does_not_look_for_a_supervisor(monkeypatch, tmp_path):
    cur = _install(tmp_path)
    child_cmd, kills = _stop_fixture(
        monkeypatch, tmp_path, cur, f'"C:\\Program Files\\nodejs\\node.exe" "{cur / "cli.js"}"')
    asked = []
    monkeypatch.setattr(updater, "_process_cmdline", lambda pid: asked.append(pid) or child_cmd)
    monkeypatch.setattr(updater, "pid_on_port",
                        lambda port: LISTENER if port == updater.HEADROOM_PORT else None)
    assert updater.stop_headroom(lambda e: None)
    assert kills == [["taskkill", "/PID", str(LISTENER), "/T", "/F"]] and asked == [LISTENER]


@pytest.mark.skipif(sys.platform != "win32", reason="Toolhelp snapshot")
def test_parent_pid_reads_the_real_process_tree():
    assert updater._parent_pid(os.getpid()) == os.getppid()
    assert updater._parent_pid(0) is None


# ---------- dashboard nói ra nguyên nhân ----------

CRASH_LOG = (
    b"  Next.js 15.1\n"
    b"C:\\Users\\DEll 7630\\npm\\node_modules\\9router\\app\\custom-server.js:1\n"
    b"[5AF8:51F4][2025-11-11T08:13:43]i001: Burn v3.14.1.8722\n"
    b" ^\n\n"
    b"SyntaxError: Invalid or unexpected token\n"
    b"    at wrapSafe (node:internal/modules/cjs/loader:1620:18)\n"
    b"Node.js v22.18.0\n"
)


def test_launch_failure_shows_the_error_lines_of_the_spawned_process(monkeypatch, tmp_path):
    """"xem log trong logs/" thì không ai mở: đẩy dòng lỗi của Node/npm lên dashboard."""
    monkeypatch.setattr(updater, "_LAUNCHING", {})
    monkeypatch.setattr(updater, "RESTART_LOG_DIR", tmp_path)
    monkeypatch.setattr(updater, "_wait_port", lambda port, timeout: False)
    monkeypatch.setattr(updater, "pid_on_port", lambda port: None)

    def fake_popen(cmd, **kw):
        kw["stdout"].write(CRASH_LOG)
        return type("P", (), {"pid": 1})()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    events = []
    assert not updater._launch_port_cmd("router", updater.ROUTER_PORT, "node x.js", None, events.append)
    texts = [e["text"] for e in events]
    # file:dòng bị lỗi + tên lỗi — đủ để nhận ra file lạ, không phải bản 9router chính hãng
    assert any("custom-server.js:1" in t for t in texts)
    assert any("SyntaxError: Invalid or unexpected token" in t for t in texts)
    assert not any("Burn v3" in t or "Next.js 15" in t or "wrapSafe" in t for t in texts)   # chỉ dòng lỗi


def test_launch_names_the_install_dir_it_starts_from(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "_LAUNCHING", {})
    monkeypatch.setattr(updater, "RESTART_LOG_DIR", tmp_path)
    monkeypatch.setattr(updater, "_wait_port", lambda port, timeout: True)
    monkeypatch.setattr(updater, "pid_on_port", lambda port: None)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: type("P", (), {"pid": 1})())
    events = []
    assert updater._launch_port_cmd("router", updater.ROUTER_PORT, "node x.js", tmp_path / "app", events.append)
    assert any(f"nguồn: {tmp_path}" in e["text"] for e in events)
