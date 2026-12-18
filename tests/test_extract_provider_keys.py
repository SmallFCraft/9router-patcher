"""Run: python -I tests/test_extract_provider_keys.py (synthetic credentials only)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "extract_provider_keys.py"


def test_export():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "backup.json"
        output = root / "keys"
        data = {
            "providerNodes": [
                {"id": "p1", "name": "Same/Name"},
                {"id": "p2", "name": "Same/Name"},
            ],
            "providerConnections": [
                {"provider": "p1", "apiKey": "fake-key-1", "isActive": False},
                {"provider": "p1", "apiKey": "fake-key-1"},
                {"provider": "p1", "apiKey": "fake-key-2"},
                {"provider": "p2", "apiKey": "fake-key-3"},
                {"provider": "builtin", "apiKey": "fake-key-4"},
                {"provider": "oauth", "authType": "oauth", "accessToken": "fake-token"},
            ],
            "apiKeys": [{"key": "fake-router-key"}],
        }
        source.write_text(json.dumps(data), encoding="utf-8-sig")
        original = source.read_bytes()
        cmd = [sys.executable, "-I", str(SCRIPT), str(source), "-o", str(output)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        assert result.returncode == 0, "Export failed: " + result.stderr
        files = sorted(output.glob("*.txt"))
        assert len(files) == 3
        assert sorted(p.read_text(encoding="utf-8") for p in files) == [
            "fake-key-1\nfake-key-2\n", "fake-key-3\n", "fake-key-4\n"
        ]
        assert all(p.resolve().parent == output.resolve() for p in files)
        assert "fake-" not in result.stdout + result.stderr
        before = {p.name: p.read_bytes() for p in files}
        for suffix in (2, 3):
            result = subprocess.run(cmd, capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
            next_output = root / f"keys-{suffix}"
            assert before == {p.name: p.read_bytes() for p in next_output.glob("*.txt")}
            assert str(next_output.resolve()) in result.stdout
            assert "fake-" not in result.stdout + result.stderr
        assert before == {p.name: p.read_bytes() for p in files}
        assert source.read_bytes() == original
        (root / "keys-4").write_text("do not overwrite", encoding="utf-8")
        result = subprocess.run(cmd, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert (root / "keys-4").read_text(encoding="utf-8") == "do not overwrite"
        assert before == {p.name: p.read_bytes() for p in (root / "keys-5").glob("*.txt")}

        for bad in ({}, {"providerConnections": [None]},
                    {"providerConnections": [{"provider": "p", "apiKey": "fake\nkey"}]}):
            source.write_text(json.dumps(bad), encoding="utf-8")
            result = subprocess.run(cmd[:-1] + [str(root / "bad-output")],
                                    capture_output=True, text=True)
            assert result.returncode != 0
            assert not (root / "bad-output").exists()
            assert "fake" not in result.stdout + result.stderr
        source.write_text('{"secret": "fake-secret", broken}', encoding="utf-8")
        result = subprocess.run(cmd, capture_output=True, text=True)
        assert result.returncode != 0
        assert "fake-secret" not in result.stdout + result.stderr


if __name__ == "__main__":
    test_export()
    print("PASS: grouping, deduplication, OAuth exclusion, safe filenames, no overwrite, validation.")
