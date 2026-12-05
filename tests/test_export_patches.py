"""Exercise the exporter against a tiny npm tarball; never install or contact providers."""
import io
import shutil
import sys
import tarfile
from pathlib import Path
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine
import updater


@pytest.fixture
def package(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "target_version", lambda: "0.5.123")
    monkeypatch.setattr(engine, "BACKUP_ROOT", tmp_path / "backups")
    catalog = tmp_path / "patches.toml"
    catalog.write_text('''target_version = "0.5.123"
[[patch]]
id = "fixture"
order = 1
summary = "fixture"
why = "fixture"
find = "const value = 1;"
replace = "const value = 2;"
''', encoding="utf-8")
    monkeypatch.setattr(engine, "PATCHES_FILE", catalog)
    tarball = tmp_path / "package.tgz"
    files = {
        "package/package.json": b'{"version":"0.5.123"}',
        "package/app/.next-cli-build/server/chunks/a.js": b"const value = 1;\r\n",
        "package/app/.next-cli-build/static/chunks/old.js": b"const oldPatch = false;\n",
        "package/app/.next-cli-build/server/manifest.json": b"{}",
        "package/app/node_modules/native.node": b"not portable",
        "package/.env": b"PRIVATE_FIXTURE=not-for-export",
    }

    def download(url, destination):
        assert url == "https://registry.npmjs.org/9router/-/9router-0.5.123.tgz"
        with tarfile.open(tarball, "w:gz") as archive:
            for name, content in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
        return tarball

    monkeypatch.setattr(updater, "_fetch_tarball", download)
    return catalog, files, tmp_path / "out" / "patches.zip"


def test_export_overlays_all_build_javascript_without_private_or_native_files(package):
    from tools import export_patches

    if not shutil.which("node"):
        pytest.skip("node not installed")
    catalog, files, output = package
    counts = export_patches.export_patches(output)
    assert counts == (1, 2)
    prefix = "node_modules/9router/app/.next-cli-build/"
    with ZipFile(output) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {
            prefix + "server/chunks/a.js", prefix + "static/chunks/old.js"
        }
        assert archive.read(prefix + "server/chunks/a.js") == b"const value = 2;\r\n"
        # Replacing an unchanged file removes a previously deployed, now-deleted patch.
        assert archive.read(prefix + "static/chunks/old.js") == b"const oldPatch = false;\n"
    assert files["package/app/.next-cli-build/server/chunks/a.js"] == b"const value = 1;\r\n"
    assert catalog.is_file()


@pytest.mark.parametrize("failure", ["catalog_version", "package_version", "dead_anchor", "syntax", "overlap", "archive_path"])
def test_export_failure_preserves_previous_zip(package, failure):
    from tools import export_patches

    if not shutil.which("node"):
        pytest.skip("node not installed")
    catalog, files, output = package
    output.parent.mkdir()
    output.write_bytes(b"previous verified archive")
    if failure == "catalog_version":
        catalog.write_text(catalog.read_text(encoding="utf-8").replace('target_version = "0.5.123"', 'target_version = "0.5.124"'), encoding="utf-8")
    elif failure == "package_version":
        files["package/package.json"] = b'{"version":"0.5.124"}'
    elif failure == "dead_anchor":
        files["package/app/.next-cli-build/server/chunks/a.js"] = b"const unrelated = 0;"
    elif failure == "syntax":
        catalog.write_text(catalog.read_text(encoding="utf-8").replace("const value = 2;", "const = ;"), encoding="utf-8")
    elif failure == "overlap":
        with catalog.open("a", encoding="utf-8") as f:
            f.write('''
[[patch]]
id = "overlap"
order = 2
summary = "fixture"
why = "fixture"
find = "1;"
replace = "3;"
''')
    else:
        files["../escaped.js"] = b"throw Error('outside package');"
    with pytest.raises((engine.PatchError, tarfile.TarError)):
        export_patches.export_patches(output)
    assert output.read_bytes() == b"previous verified archive"
    assert list(output.parent.iterdir()) == [output]
    assert not (catalog.parent / "escaped.js").exists()
