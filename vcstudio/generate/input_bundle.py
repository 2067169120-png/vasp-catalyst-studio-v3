"""在作业目录内暂存 VASP 输入。只替换本次指定的文件，异常时逆序恢复。"""
from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

_INPUTS = frozenset({"INCAR", "KPOINTS", "POSCAR", "POTCAR"})


def _version(path: Path, *, check_target: bool = False) -> tuple[int, ...] | None:
    """检测其他写入者的替换或编辑。重命名可能改变 ctime，不能用它判断。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if check_target:
        if not stat.S_ISREG(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"输入目标必须是普通文件：{path.name}")
        if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
            raise PermissionError(f"输入目标为只读文件：{path.name}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode


def _stage(directory: Path, stage: Path, contents: Mapping[str, str | bytes]) -> dict:
    previous = stage / "previous"
    previous.mkdir()
    existing = {name: _version(directory / name, check_target=True) for name in contents}
    for name, content in contents.items():
        item = stage / name
        if isinstance(content, bytes):
            item.write_bytes(content)
        else:
            # 保留原有文本换行，避免已有 CRLF 在 Windows 上变成 CRCRLF。
            if os.linesep == "\r\n":
                content = content.replace("\r\n", "\n")
            item.write_text(content, encoding="utf-8")
        if existing[name] is not None:
            shutil.copy2(directory / name, previous / name)
            shutil.copymode(directory / name, item)
    return existing


def _cleanup(stage: Path, contents: Mapping[str, str | bytes]) -> None:
    # 仅清理这一轮创建的已知文件，不递归操作用户的作业目录。
    previous = stage / "previous"
    for name in contents:
        (stage / name).unlink(missing_ok=True)
        (previous / name).unlink(missing_ok=True)
    with suppress(FileNotFoundError):  # 创建备份目录本身就可能失败
        previous.rmdir()
    stage.rmdir()


def write_inputs(out_dir: str | os.PathLike, contents: Mapping[str, str | bytes]) -> None:
    """同目录逐文件原子替换。并发写入者或未清理的中断记录会阻止下一次覆盖。

    不承诺跨文件原子可见性。若进程被强制中断或回滚也遇到 I/O 错误，
    保留暂存目录与 previous 中的原始文件，供人工核对。
    """
    contents = dict(contents)
    if not contents or not _INPUTS.issuperset(contents):
        raise ValueError("仅支持写入 VASP 输入文件。")
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    stage = destination / ".vcstudio-inputs.stage"
    try:
        stage.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise FileExistsError(
            "该作业正在写入或上次写入被中断，请先核对 .vcstudio-inputs.stage。"
        ) from exc

    attempted = {}
    try:
        existing = _stage(destination, stage, contents)
        for name in contents:
            if _version(destination / name) != existing[name]:
                raise OSError(f"暂存期间输入目标已改变：{name}")
            # 先登记，避免 replace 已完成但返回 Python 时被中断，漏掉当前文件。
            attempted[name] = _version(stage / name)
            os.replace(stage / name, destination / name)
        for name, version in attempted.items():
            if _version(destination / name) != version:
                raise OSError(f"写入期间输入目标已改变：{name}")
    except BaseException as error:
        failed = []
        for name in reversed(attempted):
            previous = stage / "previous" / name
            try:
                if _version(stage / name) is not None:
                    continue  # 替换未执行，目标仍归原写入者所有。
                if _version(destination / name) != attempted[name]:
                    failed.append(name)
                    continue
                if existing[name] is not None:
                    os.replace(previous, destination / name)
                else:
                    (destination / name).unlink(missing_ok=True)
            except OSError:
                failed.append(name)
        if failed:
            raise OSError(
                f"输入回滚未完成（{', '.join(failed)}），请核对 .vcstudio-inputs.stage/previous。"
            ) from error
        # 回滚本身中断时绝不能在 finally 中删除恢复副本。
        try:
            _cleanup(stage, contents)
        except OSError as cleanup_error:
            raise error from cleanup_error
        raise
    try:
        _cleanup(stage, contents)
    except OSError as error:
        raise OSError("输入已写入，但清理失败，请核对 .vcstudio-inputs.stage。") from error
