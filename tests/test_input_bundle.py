"""生成输入前完成校验；写入失败时保留用户已有计算。"""
from __future__ import annotations

import builtins
import os
from pathlib import Path

import pytest

from vcstudio.generate.input_bundle import write_inputs
from vcstudio.generate.job_builder import build_job_dir
from vcstudio.generate.potcar import PotcarError, potcar_provenance, read_enmax

POSCAR = b"C test\r\n1.0\r\n8 0 0\r\n0 8 0\r\n0 0 9\r\nC\r\n1\r\nDirect\r\n0 0 0\r\n"
FAKE_POTCAR = "TITEL = synthetic C\nENMAX = 301.25;\n"
INPUTS = ("INCAR", "POTCAR", "KPOINTS", "POSCAR")


@pytest.fixture
def build(tmp_path):
    poscar = tmp_path / "input"
    poscar.write_bytes(POSCAR)
    lib = tmp_path / "lib"
    (lib / "C").mkdir(parents=True)
    (lib / "C" / "POTCAR").write_text(FAKE_POTCAR, encoding="utf-8")

    def generate(**kwargs):
        return build_job_dir(
            kwargs.pop("poscar", poscar), kwargs.pop("incar", "ENCUT = 450\n"),
            kwargs.pop("out_dir", tmp_path / "out"), lib_root=lib, **kwargs,
        )
    return generate


def _existing(root):
    root.mkdir()
    for name in (*INPUTS, "OUTCAR", "job.yaml"):
        (root / name).write_bytes(f"old {name}".encode())
    return _contents(root)


def _contents(root):
    return {path.name: path.read_bytes() for path in root.iterdir()}


def test_invalid_recipe_does_not_overwrite_previous_inputs(tmp_path, build):
    before = _existing(tmp_path / "out")
    with pytest.raises(ValueError, match="recipe"):
        build(method_recipe={})
    assert _contents(tmp_path / "out") == before


@pytest.mark.parametrize("grid", [
    [2, 2], [3, 3, 1, 1], [0, 5, 1], [-3, 3, 1], [True, 1, 1],
    [3, 1.5, 1], [3, float("inf"), 1], "333",
])
def test_bad_grid_is_rejected_before_creating_a_directory(tmp_path, build, grid):
    with pytest.raises(ValueError, match="(?i)kpoints"):
        build(kpoints=grid)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("validate", [False, True])
def test_single_read_binds_potcar_to_its_provenance(tmp_path, build, monkeypatch, validate):
    potcar = tmp_path / "lib" / "C" / "POTCAR"
    real_open = builtins.open
    reads = []

    def observe(path, mode="r", *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and Path(path) == potcar and "r" in mode:
            reads.append(path)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", observe)
    result = build(incar="NSW = 0\n", validate=validate)
    assert len(reads) == 1
    assert result["potcar"] == [{
        "element": "C", "variant": "C", "titel": "synthetic C", "enmax": 301.25,
    }]
    assert (tmp_path / "out" / "POTCAR").read_text(encoding="utf-8") == FAKE_POTCAR
    assert (tmp_path / "out" / "POSCAR").read_bytes() == POSCAR
    assert ("ENCUT" in result["completions"]) is validate


def test_rebuild_from_same_poscar_keeps_source_bytes_and_unrelated_files(tmp_path, build):
    root = tmp_path / "out"
    before = _existing(root)
    (root / "POSCAR").write_bytes(POSCAR)
    result = build(poscar=root / "POSCAR", kpoints=(5, 3, 1))
    after = _contents(root)
    assert result["kpoints"] == [5, 3, 1]
    assert after.keys() == before.keys()
    assert after["POSCAR"] == POSCAR
    assert after["job.yaml"] == before["job.yaml"]
    assert after["OUTCAR"] == before["OUTCAR"]


@pytest.mark.parametrize("preexisting", [False, True])
def test_replace_failure_rolls_back_all_written_members(tmp_path, build, monkeypatch, preexisting):
    dest = tmp_path / "out"
    before = _existing(dest) if preexisting else {}
    replace = os.replace
    injected = []

    def fail_third(source, target):
        if Path(target) == dest / "KPOINTS" and not injected:
            injected.append(True)
            raise PermissionError("simulated locked input")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", fail_third)
    with pytest.raises(PermissionError, match="locked input"):
        build()
    assert injected
    assert (_contents(dest) if dest.exists() else {}) == before


def test_in_progress_or_interrupted_generation_is_never_overwritten(tmp_path, build):
    stage = tmp_path / "out" / ".vcstudio-inputs.stage"
    stage.mkdir(parents=True)
    (stage / "INCAR").write_bytes(b"pending")
    with pytest.raises(FileExistsError, match="vcstudio-inputs"):
        build()
    assert _contents(stage) == {"INCAR": b"pending"}
    assert list(stage.parent.iterdir()) == [stage]


def test_failed_restore_preserves_recovery_copy_and_blocks_retry(tmp_path, build, monkeypatch):
    dest = tmp_path / "out"
    before = _existing(dest)
    replace = os.replace

    def fail_install_and_restore(source, target):
        if Path(target) == dest / "KPOINTS" or Path(source).parent.name == "previous":
            raise PermissionError("simulated lock")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", fail_install_and_restore)
    with pytest.raises(OSError, match="回滚未完成"):
        build()
    backup = dest / ".vcstudio-inputs.stage" / "previous"
    for name in INPUTS:
        assert (backup / name).read_bytes() == before[name]
    with pytest.raises(FileExistsError):
        build()


def test_fractional_encut_is_compared_without_truncation(tmp_path, build):
    build(incar="ENCUT = 301.5\n")
    assert "ENCUT = 301.5" in (tmp_path / "out" / "INCAR").read_text(encoding="utf-8")


def test_failed_backup_directory_creation_keeps_original_error(tmp_path, build, monkeypatch):
    dest = tmp_path / "out"
    before = _existing(dest)
    mkdir = Path.mkdir

    def fail_previous(path, *args, **kwargs):
        if path == dest / ".vcstudio-inputs.stage" / "previous":
            raise PermissionError("backup denied")
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", fail_previous)
    with pytest.raises(PermissionError, match="backup denied"):
        build()
    assert _contents(dest) == before


@pytest.mark.parametrize("preexisting", [False, True])
def test_interrupt_after_replace_restores_even_the_last_member(tmp_path, build, monkeypatch, preexisting):
    dest = tmp_path / "out"
    before = _existing(dest) if preexisting else {}
    replace = os.replace

    def interrupt_after_install(source, target):
        replace(source, target)
        if Path(target) == dest / "POSCAR" and Path(source).parent.name != "previous":
            raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", interrupt_after_install)
    with pytest.raises(KeyboardInterrupt):
        build()
    assert _contents(dest) == before


def test_interrupted_rollback_keeps_recovery_copy(tmp_path, build, monkeypatch):
    dest = tmp_path / "out"
    before = _existing(dest)
    replace = os.replace

    def interrupt_restore(source, target):
        if Path(source).parent.name == "previous":
            raise KeyboardInterrupt
        if Path(target) == dest / "POTCAR":
            raise PermissionError("locked")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", interrupt_restore)
    with pytest.raises(KeyboardInterrupt):
        build()
    assert (dest / ".vcstudio-inputs.stage" / "previous" / "INCAR").read_bytes() == before["INCAR"]
    with pytest.raises(FileExistsError):
        build()


@pytest.mark.parametrize("preexisting", [False, True])
def test_changed_target_is_not_overwritten_during_install(tmp_path, build, monkeypatch, preexisting):
    dest = tmp_path / "out"
    before = _existing(dest) if preexisting else {}
    replace = os.replace

    def edit_next_target(source, target):
        if Path(target) == dest / "INCAR" and Path(source).parent.name != "previous":
            (dest / "POTCAR").write_bytes(b"edited after staging")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", edit_next_target)
    with pytest.raises(OSError):
        build()
    assert _contents(dest) == {**before, "POTCAR": b"edited after staging"}


@pytest.mark.parametrize("preexisting", [False, True])
@pytest.mark.parametrize("fail_install", [False, True])
def test_rollback_preserves_later_edit_and_recovery_files(
        tmp_path, build, monkeypatch, preexisting, fail_install):
    dest = tmp_path / "out"
    before = _existing(dest) if preexisting else {}
    replace = os.replace

    def edit_installed_file(source, target):
        if Path(target) == dest / "POTCAR" and Path(source).parent.name != "previous":
            (dest / "INCAR").write_bytes(b"newer edit")
            if fail_install:
                raise PermissionError("locked")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", edit_installed_file)
    with pytest.raises(OSError, match="回滚未完成"):
        build()
    assert (dest / "INCAR").read_bytes() == b"newer edit"
    if preexisting:
        assert (dest / ".vcstudio-inputs.stage" / "previous" / "INCAR").read_bytes() == before["INCAR"]
    with pytest.raises(FileExistsError):
        build()


@pytest.mark.parametrize("fail_install", [False, True])
def test_cleanup_error_distinguishes_commit_from_abort(tmp_path, build, monkeypatch, fail_install):
    dest = tmp_path / "out"
    before = _existing(dest)
    replace, unlink = os.replace, Path.unlink

    def install(source, target):
        if fail_install and Path(target) == dest / "POTCAR":
            raise PermissionError("locked POTCAR")
        return replace(source, target)

    def fail_cleanup(path, *args, **kwargs):
        if path == dest / ".vcstudio-inputs.stage" / "previous" / "POSCAR":
            raise OSError("cleanup blocked")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "replace", install)
    monkeypatch.setattr(Path, "unlink", fail_cleanup)
    with pytest.raises(OSError, match="locked POTCAR" if fail_install else "已写入"):
        build()
    for name in INPUTS:
        assert ((dest / name).read_bytes() == before[name]) is fail_install
    with pytest.raises(FileExistsError):
        build()


def test_partial_bundle_preserves_unrequested_files_and_native_text(tmp_path):
    dest = tmp_path / "out"
    before = _existing(dest)
    write_inputs(dest, {"INCAR": "ENCUT = 450\r\nNSW = 0\r\n", "POSCAR": POSCAR})
    expected = b"ENCUT = 450\r\nNSW = 0\r\n"
    assert _contents(dest) == {**before, "INCAR": expected, "POSCAR": POSCAR}


def test_missing_incar_path_cannot_be_written_as_literal_text(tmp_path, build):
    dest = tmp_path / "out"
    before = _existing(dest)
    with pytest.raises(FileNotFoundError):
        build(incar=tmp_path / "missing-INCAR")
    assert _contents(dest) == before


@pytest.mark.parametrize("selected", [True, False])
def test_job_cannot_overwrite_its_potcar_library(tmp_path, build, selected):
    lib = tmp_path / "lib"
    oxygen = lib / ("o" if os.name == "nt" else "O")
    oxygen.mkdir()
    (oxygen / "POTCAR").write_text("TITEL = synthetic O\nENMAX = 400;\n", encoding="utf-8")
    if selected:
        poscar = tmp_path / "input"
        poscar.write_bytes(POSCAR.replace(b"C\r\n1\r\n", b"C O\r\n1 1\r\n") + b"0 0 0.5\r\n")
    before = _contents(oxygen)
    with pytest.raises(ValueError, match="POTCAR"):
        build(out_dir=oxygen)
    assert _contents(oxygen) == before


@pytest.mark.parametrize("exponent", ["E", "D"])
def test_enmax_exponent_is_checked_in_full_and_preview(tmp_path, build, exponent):
    lib = tmp_path / "lib"
    (lib / "C" / "POTCAR").write_text(f"ENMAX = 5.1{exponent}+02; ENMIN = 250\n", encoding="utf-8")
    assert read_enmax("C", lib) == 510
    assert potcar_provenance(["C"], lib)[0]["enmax"] == 510
    with pytest.raises(PotcarError, match="ENMAX"):
        build(validate=False)
    assert not (tmp_path / "out").exists()
    assert build(incar="NSW = 0\n")["completions"]["ENCUT"] == 700


@pytest.mark.parametrize("header", [
    "ENMAX = 5oops;\n", "ENMAX = \n100;\n", "NOT_ENMAX = 100;\n",
    "ENMAX = 1e999;\n", "ENMAX = 1_0;\n", "x" * (4096 - len("\nENMAX = 5")) + "\nENMAX = 510;\n",
], ids=["suffix", "next-line", "other-key", "overflow", "underscore", "header-boundary"])
def test_bad_enmax_never_replaces_a_job(tmp_path, build, header):
    before = _existing(tmp_path / "out")
    lib = tmp_path / "lib"
    (lib / "C" / "POTCAR").write_text(header, encoding="utf-8")
    with pytest.raises(PotcarError, match="ENMAX"):
        read_enmax("C", lib)
    with pytest.raises(PotcarError, match="ENMAX"):
        build()
    assert _contents(tmp_path / "out") == before


def test_empty_title_never_exposes_next_line_in_provenance(tmp_path, build):
    lib = tmp_path / "lib"
    (lib / "C" / "POTCAR").write_text("TITEL = \nsynthetic-body\nENMAX = 300;\n", encoding="utf-8")
    info = potcar_provenance(["C"], lib)
    assert info[0]["titel"] == ""
    assert build()["potcar"] == info


def test_invalid_potcar_bytes_are_not_silently_rewritten(tmp_path, build):
    before = _existing(tmp_path / "out")
    lib = tmp_path / "lib"
    (lib / "C" / "POTCAR").write_bytes(FAKE_POTCAR.encode() + b"x" * 5000 + b"\xff")
    assert read_enmax("C", lib) == 301.25
    with pytest.raises(PotcarError, match="POTCAR"):
        build()
    assert _contents(tmp_path / "out") == before


def test_enmax_in_comment_or_title_is_not_a_field(tmp_path, build):
    lib = tmp_path / "lib"
    (lib / "C" / "POTCAR").write_text(
        "# previous; ENMAX = 2;\nTITEL = synthetic ENMAX = 3\nENMAX = 510;\n", encoding="utf-8")
    assert read_enmax("C", lib) == 510
    with pytest.raises(PotcarError, match="ENMAX"):
        build()
    assert not (tmp_path / "out").exists()


def test_leading_utf8_bom_does_not_hide_title_or_change_output(tmp_path, build):
    lib = tmp_path / "lib"
    source = lib / "C" / "POTCAR"
    source.write_text(FAKE_POTCAR, encoding="utf-8-sig")
    assert build()["potcar"][0]["titel"] == "synthetic C"
    assert (tmp_path / "out" / "POTCAR").read_bytes() == source.read_bytes()
