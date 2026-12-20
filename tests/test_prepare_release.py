"""Build release metadata from a minimal tagged checkout, without contacting GitHub."""
from __future__ import annotations

import hashlib
from zipfile import ZipFile

import pytest

from tools.prepare_release import prepare


@pytest.fixture
def release_tree(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "VASP Catalyst Studio.exe").write_bytes(b"MZsynthetic")
    wheel = dist / "vcstudio-4.0.0-py3-none-any.whl"
    members = {
        "vcstudio/__init__.py": b'__version__ = "4.0.0"',
        "vcstudio/gui_web/assets/index.html": b"<title>VCS</title>",
        "vcstudio/shared/locales/zh.json": b"{}",
    }
    with ZipFile(wheel, "w") as archive:
        for name, contents in members.items():
            path = tmp_path / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(contents)
            archive.writestr(name, contents)
        archive.writestr("vcstudio-4.0.0.dist-info/METADATA", "Name: vcstudio\nVersion: 4.0.0\n")
    exe = dist / "VASP-Catalyst-Studio-v4.0.0-windows.exe"
    notes = tmp_path / "docs/releases/v4.0.0.md"
    notes.parent.mkdir(parents=True)
    notes.write_text(f"正式版\n{exe.name}\n{wheel.name}\n", encoding="utf-8")
    return exe, wheel


def test_release_checksum_files_match_the_downloads_and_body(tmp_path, release_tree):
    prepare(tmp_path, "v4.0.0", "4.0.0")
    body = (tmp_path / "dist/release-notes.md").read_text(encoding="utf-8")
    assert "正式版" in body
    for asset in release_tree:
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        line = f"{digest} *{asset.name}\n"
        assert asset.with_name(asset.name + ".sha256").read_bytes() == line.encode("ascii")
        assert line in body


@pytest.mark.parametrize("problem", [
    "wrong_tag", "candidate", "stale_version", "mismatched_bytes", "missing_file", "extra_file",
])
def test_inconsistent_inputs_never_reach_upload(tmp_path, release_tree, problem):
    exe, wheel = release_tree
    version, tag = "4.0.0", "v4.0.0"
    if problem == "wrong_tag":
        tag = "v4.0.1"
    elif problem == "candidate":
        tag, version = "v4.0.0rc1", "4.0.0rc1"
    elif problem == "stale_version":
        (exe.parent / "vcstudio-3.3.0-py3-none-any.whl").write_bytes(b"old")
    elif problem == "mismatched_bytes":
        (tmp_path / "vcstudio/gui_web/assets/index.html").write_bytes(b"drift")
    elif problem == "missing_file":
        (tmp_path / "vcstudio/shared/locales/en.json").write_bytes(b"{}")
    elif problem == "extra_file":
        with ZipFile(wheel, "a") as archive:
            archive.writestr("vcstudio/config.yaml", b"unexpected")
    with pytest.raises(ValueError):
        prepare(tmp_path, tag, version)
    assert not exe.exists()
    assert not list(exe.parent.glob("*.sha256"))
    assert not (exe.parent / "release-notes.md").exists()
