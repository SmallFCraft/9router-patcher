"""Local synthetic lmfpd packages. No provider or registry network."""
import base64
import hashlib
import json
import time
from http.client import IncompleteRead
from types import SimpleNamespace

import pytest

import fingerprint as fp
from test_fingerprint import FakeResponse, GOOD, scratch_appdata, tarball, wait_for_job
from test_dashboard_navigation import dashboard
from test_web import OWN, web


@pytest.fixture
def bank(scratch_appdata, monkeypatch, request):
    import fingerprint_bank as updater

    old, new = getattr(request, "param", ("2026-12-22T00:00:00Z", "2026-12-27T00:00:00Z"))

    def archive(version, ids, built):
        data = {"schema": "robust-number-fingerprint-bank", "models": [{"id": i} for i in ids],
                "built_at": built}
        return tarball({**GOOD, "package/package.json": json.dumps({"version": version}).encode(),
                        "package/data/unified_bank.json": json.dumps(data).encode()})

    base = archive(fp.PACKAGE_VERSION, ["a"], old)
    monkeypatch.setattr(fp, "PACKAGE_SHA256", hashlib.sha256(base).hexdigest())
    monkeypatch.setattr(fp, "JOBS", fp.Jobs())
    monkeypatch.setattr(fp.urllib.request, "urlopen", lambda *a, **k: FakeResponse(base))
    fp.install_package()
    version = "0.0.9999999999999"
    package = archive(version, ["a", "b"], new)
    meta = {"name": "lmfpd", "version": version, "dist": {
        "integrity": "sha512-" + base64.b64encode(hashlib.sha512(package).digest()).decode()}}
    calls = []

    def registry(req, timeout):
        url = req.full_url
        calls.append(url)
        assert url.startswith("https://registry.npmjs.org/lmfpd/")
        return FakeResponse(json.dumps(meta).encode() if url.endswith("latest") else package)

    def score(root, rounds, *, data_dir):
        assert root == fp.package_dir() and (data_dir / "shared_detector.bin").is_file()
        assert len(rounds[0]) == 3
        return {"models": 1 if data_dir == root / "data" else 2, "rounds": [{"ok": True, "used_outputs": 3}]}

    monkeypatch.setattr(fp.urllib.request, "urlopen", registry)
    monkeypatch.setattr(fp, "score", score)
    return SimpleNamespace(update=updater, calls=calls, meta=meta, version=version)


@pytest.mark.parametrize("bank,accepted", [
    (("2026-12-27T00:00:00Z", "2026-12-27T00:00:00.500Z"), True),
    (("2026-12-27T00:00:00.500Z", "2026-12-27T00:00:00Z"), False),
    (("2026-12-27T00:00:00Z", "2027-02-29T00:00:00Z"), False),
], indirect=["bank"])
def test_bank_utc_timestamp(bank, accepted):
    state = bank.update.refresh()
    assert state["version"] == (bank.version if accepted else fp.PACKAGE_VERSION)
    assert bool(state.get("error")) is not accepted


def test_bank_interrupted_worker(bank, monkeypatch):
    def interrupted(*args, **kwargs):
        raise IncompleteRead(b"")

    monkeypatch.setattr(fp.urllib.request, "urlopen", interrupted)
    waits = iter([False, True])
    bank.update.run_worker(SimpleNamespace(wait=lambda delay: next(waits)))
    assert bank.update.status()["error"]


@pytest.mark.parametrize("install", [True, False])
def test_bank_interrupted_post(web, bank, monkeypatch, install):
    if install:
        (fp.package_dir() / "ok.json").unlink()
        monkeypatch.setattr(fp, "_sha256_file", lambda path: "")

    def interrupted(*args, **kwargs):
        raise IncompleteRead(b"")

    monkeypatch.setattr(fp, "_download", interrupted)
    response = web["client"].post("/api/fingerprint/bank", headers={"Origin": OWN})
    assert response.status_code == 200 and not response.json()["ok"]
    assert response.json()["bank"]["version"] == fp.PACKAGE_VERSION


def test_bank_rollback_holds_until_strictly_newer(bank, monkeypatch):
    held = bank.meta["version"] = "0.0.9999999999998"
    assert bank.update.refresh()["version"] == held
    state = bank.update.refresh(rollback=True)
    monkeypatch.setattr(time, "time", lambda: state["checked"] + 86410)
    bank.meta["version"] = "0.0.9999999999997"
    assert bank.update.refresh()["hold"] == held
    monkeypatch.setattr(time, "time", lambda: state["checked"] + 172820)
    bank.meta["version"] = bank.version
    assert bank.update.refresh()["version"] == bank.version


def test_bank_update_daily_manual_and_rollback(bank, monkeypatch):
    root = fp.package_dir()
    state = bank.update.refresh()
    assert state["version"] == bank.version and state["models"] == 2 and state["added"] == ["b"]
    assert state["previous"] == fp.PACKAGE_VERSION and state["checked"]
    assert fp.bank_data(root) != root / "data"
    assert sorted(p.name for p in fp.bank_data(root).iterdir()) == ["shared_detector.bin", "unified_bank.json"]
    assert len(json.loads((root / "data/unified_bank.json").read_bytes())["models"]) == 1
    assert bank.update.refresh()["version"] == bank.version and len(bank.calls) == 2
    assert bank.update.refresh(force=True)["version"] == bank.version and len(bank.calls) == 3
    monkeypatch.setattr(time, "time", lambda: state["checked"] + 86410)
    assert bank.update.refresh()["version"] == bank.version and len(bank.calls) == 4
    old = bank.update.refresh(rollback=True)
    assert old["version"] == fp.PACKAGE_VERSION and old["models"] == 1
    assert fp.bank_data(root) == root / "data"
    monkeypatch.setattr(time, "time", lambda: state["checked"] + 172830)
    assert bank.update.refresh()["version"] == fp.PACKAGE_VERSION
    assert bank.update.refresh(force=True)["version"] == bank.version


@pytest.mark.parametrize("failure", ["hash", "incompatible", "metadata", "busy", "race", "custom"])
def test_bank_failure_keeps_original(bank, monkeypatch, failure):
    def busy():
        fp.JOBS._current = SimpleNamespace(live=lambda: True)

    if failure == "hash":
        bank.meta["dist"]["integrity"] = "sha512-" + base64.b64encode(bytes(64)).decode()
    elif failure == "incompatible":
        monkeypatch.setattr(fp, "score", lambda *a, **kw: {"models": 3, "rounds": []})
    elif failure == "metadata":
        bank.meta["version"] = "../bad"
    elif failure == "busy":
        busy()
    elif failure == "race":
        score = fp.score
        monkeypatch.setattr(fp, "score", lambda *a, **kw: busy() or score(*a, **kw))
    elif failure == "custom":
        monkeypatch.setenv("9R_FP_PACKAGE_URL", "https://registry.example/custom.tgz")
        monkeypatch.setenv("9R_FP_PACKAGE_SHA256", fp.PACKAGE_SHA256)
    state = bank.update.refresh(force=True)
    assert state.get("error") or state.get("custom")
    assert fp.bank_data(fp.package_dir()) == fp.package_dir() / "data"
    if failure in ("busy", "custom"):
        assert not bank.calls


def test_bank_dashboard_post_requires_origin(web, bank):
    url = "/api/fingerprint/bank"
    client = web["client"]
    assert client.post(url).status_code == 403 and not bank.calls
    result = client.post(url, headers={"Origin": OWN}).json()
    assert result["ok"] and result["bank"]["added"] == ["b"]
    assert client.get("/api/fingerprint").json()["bank"]["version"] == bank.version
    assert 'id="fp-bank-check"' in client.get("/").text
    result = client.post(url, data={"action": "rollback"}, headers={"Origin": OWN}).json()
    assert result["ok"] and result["bank"]["version"] == fp.PACKAGE_VERSION


def test_bank_manual_reinstall_after_rollback_checks_the_files(bank):
    state = bank.update.refresh(force=True)
    cached = fp.bank_data(fp.package_dir())
    bank.update.refresh(rollback=True)
    (cached / "shared_detector.bin").write_bytes(b"corrupt")
    assert bank.update.refresh(force=True)["version"] == state["version"]
    assert (cached / "shared_detector.bin").read_bytes() == GOOD["package/data/shared_detector.bin"]


def test_failed_new_update_keeps_last_good_bank_and_rollback(bank):
    current = bank.update.refresh()
    bank.meta["version"] = "0.0.9999999999998"
    assert bank.update.refresh(force=True)["version"] == current["version"]
    bank.meta["dist"]["integrity"] = "invalid"
    state = bank.update.refresh(force=True)
    assert state["error"] and state["previous"] == fp.PACKAGE_VERSION
    assert state["version"] == current["version"]
    assert bank.update.refresh(rollback=True)["version"] == fp.PACKAGE_VERSION


def test_missing_detector_recovers_with_verified_data(bank):
    state = bank.update.refresh()
    (fp.bank_data(fp.package_dir()) / "shared_detector.bin").unlink()
    assert fp.bank_data(fp.package_dir()) == fp.package_dir() / "data"
    repaired = bank.update.refresh(force=True)
    assert repaired["version"] == state["version"] and not repaired.get("error")
    assert (fp.bank_data(fp.package_dir()) / "shared_detector.bin").is_file()


def test_bank_retry_keeps_original_bank_after_update(bank, monkeypatch):
    def sample(job, challenge, holder, key):
        holder.state = "done"
        holder.expected_count = 300
        holder.text = "123"
        return fp.SampleResult()

    monkeypatch.setattr(fp, "_sample", sample)
    seen = []
    trial = fp.score

    def record(root, rounds, *, data_dir=None):
        data_dir = data_dir or fp.bank_data(root)
        seen.append(data_dir)
        return trial(root, rounds, data_dir=data_dir)

    monkeypatch.setattr(fp, "score", record)
    monkeypatch.setattr(fp, "router_get", lambda *a: {"keys": [{"isActive": True, "key": "local-test"}]})
    monkeypatch.setattr(fp, "router_flags", lambda *a: {})
    monkeypatch.setattr(fp, "router_models", lambda *a: [{"full": "p/m", "upstream": "m", "provider": "p"}])
    job = fp.JOBS.start(base="unused", token="test", target=fp.Target("p/m", "m", "p", "chat"), rounds=1)
    assert wait_for_job(job)["state"] == "done"
    assert bank.update.refresh()["models"] == 2
    retry = fp.JOBS.retry(job.id, 0, None, "", "test")
    assert wait_for_job(retry)["state"] == "done"
    assert seen[0] == seen[-1] == fp.package_dir() / "data"


def test_bank_worker_defers_when_busy_and_checks_daily(bank):
    delays = []

    def wait(delay):
        delays.append(delay)
        if len(delays) == 1:
            fp.JOBS._current = SimpleNamespace(live=lambda: True)
        if len(delays) == 2:
            assert not bank.calls
            fp.JOBS._current = None
        return len(delays) == 3

    bank.update.run_worker(SimpleNamespace(wait=wait))
    assert delays[1] < 3600 and 86390 < delays[2] <= 86400
    assert bank.update.status()["version"] == bank.version


def test_custom_pin_keeps_its_own_data_on_retry(bank, monkeypatch):
    monkeypatch.setenv("9R_FP_PACKAGE_URL", "https://registry.example/lmfpd-0.0.9999999999999.tgz")
    monkeypatch.setenv("9R_FP_PACKAGE_SHA256", fp.PACKAGE_SHA256)
    assert bank.update.refresh(force=True)["custom"] and not bank.calls
    assert fp.bank_data(fp.package_dir(), bank.version) == fp.package_dir() / "data"


def test_automatic_update_does_not_install_before_first_use(scratch_appdata, monkeypatch):
    import fingerprint_bank as updater

    monkeypatch.setattr(fp.urllib.request, "urlopen", lambda *a, **k: pytest.fail("network"))
    assert updater.refresh()["checked"] == 0 and not fp.package_dir().exists()


def test_bank_controls_preserve_form(dashboard):
    page = dashboard
    page.route("**/api/fingerprint/models", lambda r: r.fulfill(json={"ok": True, "models": []}))
    page.route("**/api/fingerprint/job", lambda r: r.fulfill(json={"ok": False}))
    actions = []

    def respond(route):
        actions.append(route.request.post_data)
        data = {"models": 89, "version": fp.PACKAGE_VERSION, "checked": 1798350000}
        if len(actions) == 1:
            data.update(models=90, added=["hy4.1-flash"], previous=fp.PACKAGE_VERSION)
        route.fulfill(json={"ok": True, "bank": data})

    page.route("**/api/fingerprint/bank", respond)
    page.evaluate("location.hash='fingerprint'")
    page.click("#fp-custom")
    page.fill("#fp-base", "https://example.org/v1")
    page.click("#fp-bank-check")
    page.wait_for_selector("#fp-bank-rollback")
    assert "hy4.1-flash" in page.inner_text("#fp-bank")
    assert "90 mô hình" in page.inner_text("#fp-bank")
    page.set_viewport_size({"width": 360, "height": 820})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("#fp-bank-rollback")
    page.wait_for_selector("#fp-bank-rollback", state="hidden")
    assert "89 mô hình" in page.inner_text("#fp-bank")
    assert page.input_value("#fp-base") == "https://example.org/v1"
    assert actions == ["action=check", "action=rollback"]
