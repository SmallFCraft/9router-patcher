"""Export a version-pinned 9router patch ZIP for Node.js panels.

    python -I tools\\export_patches.py
"""
from __future__ import annotations

import argparse
import json
import re
import tarfile
from http.client import HTTPException
from pathlib import Path, PurePosixPath
from subprocess import TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import engine
import updater
from engine import PatchError

PREFIX = f"node_modules/9router/{engine.BUILD_RELPATH}/"


def _extract(tarball: Path, dest: Path) -> None:
    with tarfile.open(tarball) as archive:
        members = archive.getmembers()
        for member in members:
            path = PurePosixPath(member.name)
            if (path.parts[:1] != ("package",) or ".." in path.parts
                    or "\\" in member.name or not (member.isfile() or member.isdir())):
                raise PatchError(f"Unsafe file or path inside tarball: {member.name!r}")
        archive.extractall(dest, members=members, filter="data")


def export_patches(out: Path) -> tuple[int, int]:
    version = engine.target_version()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise PatchError(f"Invalid 9router version: {version!r}")
    if out.suffix.lower() != ".zip":
        raise PatchError("Output file must end with .zip")

    raw = engine.PATCHES_FILE.read_bytes()
    catalog_version = engine.toml_loads(raw.decode("utf-8")).get("target_version")
    if catalog_version != version:
        raise PatchError(
            f"patches.toml targets {catalog_version}, config.py targets {version}")

    with TemporaryDirectory(prefix="9r-export-") as td:
        work = Path(td)
        catalog = work / "patches.toml"
        catalog.write_bytes(raw)
        patches = engine.load_patches(catalog)
        url = f"https://{updater.REGISTRY_HOST}/9router/-/9router-{version}.tgz"
        upstream = work / "upstream"
        _extract(updater._fetch_tarball(url, work), upstream)
        package = upstream / "package"
        manifest = json.loads((package / "package.json").read_bytes())
        if not isinstance(manifest, dict) or manifest.get("version") != version:
            raise PatchError(f"Tarball is not 9router@{version}")
        build = package / engine.BUILD_RELPATH

        bad = [f"{s.patch.id}={s.state}" for s in engine.scan(build, patches)
               if s.state != "clean"]
        if bad:
            raise PatchError("Pristine npm scan failed: " + ", ".join(bad))
        with engine.LOCK:
            previous_backup_root = engine.BACKUP_ROOT
            engine.BACKUP_ROOT = work / "backups"
            try:
                changed = engine.apply(build, patches)
            finally:
                engine.BACKUP_ROOT = previous_backup_root
        if not changed:
            raise PatchError("No files were patched")
        bad = [f"{s.patch.id}={s.state}" for s in engine.scan(build, patches)
               if s.state != "applied"]
        if bad:
            raise PatchError("Post-apply scan failed: " + ", ".join(bad))

        # ponytail: ship all build JS so retired patches disappear too; add a manifest only
        # if upload size later matters.
        files = sorted(p for p in build.rglob("*.js") if p.is_file())
        out.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".9r-zip-", dir=out.parent) as output_dir:
            tmp = Path(output_dir) / out.name
            with ZipFile(tmp, "x", ZIP_DEFLATED, strict_timestamps=False) as archive:
                for path in files:
                    archive.write(path, PREFIX + path.relative_to(build).as_posix())
            with ZipFile(tmp) as archive:
                if archive.testzip() is not None:
                    raise PatchError("ZIP CRC check failed")
            tmp.replace(out)
    return len(patches), len(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export 9router patch ZIP for Node.js panels")
    parser.add_argument("--out", type=Path,
                        help="Default: dist/nodaroo-9router-<version>.zip")
    args = parser.parse_args(argv)
    out = args.out or ROOT / "dist" / f"nodaroo-9router-{engine.target_version()}.zip"
    try:
        patches, files = export_patches(out)
    except (PatchError, tarfile.TarError, BadZipFile, HTTPException, TimeoutExpired,
            OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"{patches} patch, {files} file -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
