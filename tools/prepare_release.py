"""Validate the wheel against the tagged checkout, then name and hash both downloads."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile


def _verify_wheel(root: Path, wheel: Path, version: str) -> None:
    package = root / "vcstudio"
    required = {p for p in package.rglob("*.py") if p.is_file()}
    for folder in ("gui_web/assets", "shared/locales"):
        required.update(p for p in (package / folder).rglob("*")
                        if p.is_file() and "__pycache__" not in p.parts)
    expected = {path.relative_to(root).as_posix() for path in required}
    with ZipFile(wheel) as archive:
        members = set(archive.namelist())
        if len(members) != len(archive.namelist()) or archive.testzip():
            raise ValueError("Duplicate or corrupt wheel entries")
        metadata_dir = f"vcstudio-{version}.dist-info/"
        metadata = BytesParser().parsebytes(archive.read(metadata_dir + "METADATA"))
        if metadata["Name"] != "vcstudio" or metadata["Version"] != version:
            raise ValueError("The wheel metadata does not match the release")
        packaged = {name for name in members if not name.startswith(metadata_dir)}
        if packaged != expected:
            raise ValueError(f"Unexpected or missing package files: {sorted(packaged ^ expected)}")
        for path in sorted(required):
            name = path.relative_to(root).as_posix()
            if archive.read(name) != path.read_bytes():
                raise ValueError(f"The packaged file differs from the checkout: {name}")


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare(root: Path, tag: str, version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or tag != f"v{version}":
        raise ValueError("Expected a stable tag matching the package version")
    dist = root / "dist"
    source = dist / "VASP Catalyst Studio.exe"
    exe = dist / f"VASP-Catalyst-Studio-{tag}-windows.exe"
    wheel = dist / f"vcstudio-{version}-py3-none-any.whl"
    notes = (root / "docs" / "releases" / f"{tag}.md").read_text(encoding="utf-8").strip()
    if not all(asset.name in notes for asset in (exe, wheel)):
        raise ValueError("Release notes must identify both downloads")
    allowed = {exe.name, wheel.name, exe.name + ".sha256", wheel.name + ".sha256"}
    for pattern in ("VASP-Catalyst-Studio-*.exe*", "vcstudio-*.whl*"):
        if any(path.name not in allowed for path in dist.glob(pattern)):
            raise ValueError("The release directory contains other versions")
    with source.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Invalid Windows executable")
    _verify_wheel(root, wheel, version)
    shutil.copyfile(source, exe)
    lines = []
    for asset in (exe, wheel):
        line = f"{_digest(asset)} *{asset.name}"
        asset.with_name(asset.name + ".sha256").write_bytes((line + "\n").encode("ascii"))
        lines.append(line)
        print(line)
    checksums = "\n".join(lines)
    (dist / "release-notes.md").write_text(
        f"{notes}\n\n## SHA-256\n\n```text\n{checksums}\n```\n", encoding="utf-8")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    from vcstudio import __version__

    prepare(root, os.environ["RELEASE_TAG"], __version__)
