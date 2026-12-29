"""Số phiên bản UA tự lấy từ npm (ua_versions.py) — nguồn của %APPDATA%\\9router-patch\\ua-versions.json
mà helper r7 trong bốn câu lệnh UA đọc. Không đi mạng: `_open_url` được thay bằng registry giả."""
import json

import pytest

import app_paths
import engine
import ua_versions


class Registry:
    """Registry giả: map gói → version (hoặc Exception để ném lỗi)."""

    def __init__(self, table, calls=None):
        self.table = table
        self.calls = calls if calls is not None else []
        self.urls = []

    def __call__(self, request, timeout):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        self.urls.append(url)
        package = next((p for p in self.table if f"/{p}/latest" in url), None)
        value = self.table.get(package)
        if isinstance(value, Exception):
            raise value
        body = json.dumps({"version": value} if value is not None else {}).encode()
        registry = self

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return body[:n] if n and n > 0 else body
        return Resp()


@pytest.fixture()
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ua_versions, "_STATE", {"lastTryAt": 0.0, "error": ""})
    return tmp_path


def test_templates_and_fallbacks_match_the_catalogue():
    """Chuỗi dashboard hiển thị phải đúng thứ router dựng từ cùng số: cùng tiền tố/hậu tố làm fallback."""
    assert ua_versions.ua_for("codex", engine._UA_CODEX_NUM) == engine._UA_CODEX_R2
    assert ua_versions.ua_for("cli", engine._UA_CLI_NUM) == engine._UA_CLI_R2
    assert ua_versions.TEMPLATES["codex"][1] == ' (Windows 10.0.26300; x86_64) WindowsTerminal'
    assert ua_versions.TEMPLATES["cli"][1] == " (external, cli)"


def test_version_accepts_only_plain_semver():
    for good in ("0.181.0", "2.1.360", "10.0.0"):
        assert ua_versions._version(good) == good
    for bad in ("0.181.0-beta", "v0.181.0", "0.181", "0.181.0.1", "", " 0.181.0 ", None, 181, ["1.2.3"]):
        assert ua_versions._version(bad) == ""


def test_registry_knob_defaults_to_npm_and_accepts_a_mirror(monkeypatch):
    monkeypatch.delenv("9R_UA_AUTO_REGISTRY", raising=False)
    assert ua_versions.registry() == "https://registry.npmjs.org"
    monkeypatch.setenv("9R_UA_AUTO_REGISTRY", "https://registry.npmmirror.com/")
    assert ua_versions.registry() == "https://registry.npmmirror.com"
    monkeypatch.setenv("9R_UA_AUTO_REGISTRY", "file:///etc/passwd")
    assert ua_versions.registry() == "https://registry.npmjs.org"


def test_load_defaults_on_missing_and_broken_files(home):
    state = ua_versions.load()
    assert state == {"auto": False, "codex": "", "cli": "", "fetchedAt": ""}
    path = home / "ua-versions.json"
    for text in ("not json", "null", '"str"', "[1,2]", "{}", json.dumps({"codex": "x", "cli": 5})):
        path.write_text(text, encoding="utf-8")
        assert ua_versions.load() == {"auto": False, "codex": "", "cli": "", "fetchedAt": ""}, text
    path.write_text(json.dumps({"auto": False, "codex": "0.181.0", "cli": "2.1.360",
                                "fetchedAt": "2026-12-28T00:00:00+00:00"}), encoding="utf-8")
    assert ua_versions.load() == {"auto": False, "codex": "0.181.0", "cli": "2.1.360",
                                  "fetchedAt": "2026-12-28T00:00:00+00:00"}


def test_effective_uses_the_file_only_when_auto_is_on(home):
    (home / "ua-versions.json").write_text(json.dumps({"auto": True, "codex": "0.181.0", "cli": "2.1.360"}), encoding="utf-8")
    assert ua_versions.effective(ua_versions.load()) == {
        "codex": "codex_cli_rs/0.181.0 (Windows 10.0.26300; x86_64) WindowsTerminal",
        "cli": "claude-cli/2.1.360 (external, cli)"}
    (home / "ua-versions.json").write_text(json.dumps({"auto": False, "codex": "0.181.0", "cli": "2.1.360"}),
                                           encoding="utf-8")
    assert ua_versions.effective(ua_versions.load()) == {
        "codex": ua_versions.ua_for("codex", ua_versions.FALLBACK["codex"]),
        "cli": ua_versions.ua_for("cli", ua_versions.FALLBACK["cli"])}


def test_fetch_reads_both_packages_and_reports_errors_separately(home, monkeypatch):
    registry = Registry({"@openai/codex": "0.181.0", "@anthropic-ai/claude-code": "2.1.360"})
    monkeypatch.setattr(ua_versions, "_open_url", registry)
    versions, errors = ua_versions.fetch("https://registry.npmjs.org", 5)
    assert versions == {"codex": "0.181.0", "cli": "2.1.360"} and errors == []
    assert registry.urls == ["https://registry.npmjs.org/@openai/codex/latest",
                             "https://registry.npmjs.org/@anthropic-ai/claude-code/latest"]

    bad = Registry({"@openai/codex": "0.181.0-beta", "@anthropic-ai/claude-code": OSError("boom")})
    monkeypatch.setattr(ua_versions, "_open_url", bad)
    versions, errors = ua_versions.fetch("https://registry.npmjs.org", 5)
    assert versions == {} and len(errors) == 2


def test_refresh_writes_versions_and_waits_a_day(home, monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(ua_versions, "_now", lambda: now[0])
    registry = Registry({"@openai/codex": "0.181.0", "@anthropic-ai/claude-code": "2.1.360"})
    monkeypatch.setattr(ua_versions, "_open_url", registry)

    (home / "ua-versions.json").write_text(json.dumps({"auto": True}), encoding="utf-8")
    status = ua_versions.refresh(force=True)
    assert status["codex"] == "0.181.0" and status["cli"] == "2.1.360" and status["stale"] is False
    assert status["effective"]["cli"] == "claude-cli/2.1.360 (external, cli)"
    saved = json.loads((home / "ua-versions.json").read_text(encoding="utf-8"))
    assert saved["codex"] == "0.181.0" and saved["cli"] == "2.1.360" and saved["fetchedAt"].startswith("2027-0")

    calls = len(registry.urls)
    ua_versions.refresh()                       # within 24 h: no request
    assert len(registry.urls) == calls
    now[0] += ua_versions.EVERY + 1
    ua_versions.refresh()
    assert len(registry.urls) == calls + 2


def test_refresh_failures_keep_the_previous_file(home, monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(ua_versions, "_now", lambda: now[0])
    monkeypatch.setattr(ua_versions, "_open_url",
                        Registry({"@openai/codex": "0.181.0", "@anthropic-ai/claude-code": "2.1.360"}))
    (home / "ua-versions.json").write_text(json.dumps({"auto": True}), encoding="utf-8")
    ua_versions.refresh(force=True)
    before = (home / "ua-versions.json").read_text(encoding="utf-8")

    # both fail: nothing changes except the remembered error
    monkeypatch.setattr(ua_versions, "_open_url",
                        Registry({"@openai/codex": OSError("down"), "@anthropic-ai/claude-code": OSError("down")}))
    status = ua_versions.refresh(force=True)
    assert (home / "ua-versions.json").read_text(encoding="utf-8") == before
    assert status["codex"] == "0.181.0" and status["cli"] == "2.1.360" and "boom" not in status["error"]
    assert "down" in status["error"]

    # one answers: its number moves, the other keeps its old number, error names only the failed one
    monkeypatch.setattr(ua_versions, "_open_url",
                        Registry({"@openai/codex": "0.182.0", "@anthropic-ai/claude-code": OSError("down")}))
    status = ua_versions.refresh(force=True)
    assert status["codex"] == "0.182.0" and status["cli"] == "2.1.360" and "claude-code" in status["error"]


def test_auto_off_stops_both_sides(home, monkeypatch):
    registry = Registry({"@openai/codex": "0.181.0", "@anthropic-ai/claude-code": "2.1.360"})
    monkeypatch.setattr(ua_versions, "_open_url", registry)
    status = ua_versions.refresh(force=True)  # missing file defaults off
    assert registry.urls == [] and status["auto"] is False
    status = ua_versions.set_auto(False)
    assert status["ok"] is True and status["auto"] is False
    assert json.loads((home / "ua-versions.json").read_text(encoding="utf-8")) == {
        "auto": False, "codex": "", "cli": "", "fetchedAt": ""}
    status = ua_versions.refresh(force=True)
    assert registry.urls == [] and status["auto"] is False
    assert status["effective"] == {"codex": ua_versions.ua_for("codex", ua_versions.FALLBACK["codex"]),
                                   "cli": ua_versions.ua_for("cli", ua_versions.FALLBACK["cli"])}
    status = ua_versions.set_auto(True)
    assert status["auto"] is True


def test_worker_waits_then_checks_until_stopped(monkeypatch):
    import threading
    calls = []
    monkeypatch.setattr(ua_versions, "START_DELAY", 0)
    monkeypatch.setattr(ua_versions, "CHECK_EVERY", 0.01)
    monkeypatch.setattr(ua_versions, "refresh", lambda force=False: calls.append(force))
    stop = threading.Event()
    t = threading.Thread(target=ua_versions.run_worker, args=(stop,))
    t.start()
    while len(calls) < 2:
        pass
    stop.set()
    t.join(5)
    assert not t.is_alive() and len(calls) >= 2
