"""NEB 各像输入检查和上传前后的文件一致性校验。"""
from __future__ import annotations

import os
import re

from vcstudio.shared import manifest as manifest_mod

# NEB 根目录共享文件(POSCAR 在各 image 子目录,不在根)
_NEB_ROOT_FILES = ('INCAR', 'POTCAR', 'KPOINTS')
_NEB_FRAME_RE = re.compile(r'^\d+$')


def _is_neb(m: dict | None) -> bool:
    """manifest task_type=='neb' → 走 NEB 专用上传/刷新/取证路径。"""
    return bool(m) and str(m.get('task_type') or '') == 'neb'


def _neb_n_images(m: dict | None) -> int | None:
    """中间 image 数:优先 manifest inputs.n_images。"""
    if not m:
        return None
    n = (m.get('inputs') or {}).get('n_images')
    try:
        return int(n)
    except (TypeError, ValueError):
        return None


def _neb_local_frames(job_dir: str) -> list:
    """本地 image 子目录名(纯数字升序):00,01,...,N+1。"""
    try:
        names = [d for d in os.listdir(job_dir)
                 if os.path.isdir(os.path.join(job_dir, d)) and _NEB_FRAME_RE.match(d)]
    except OSError:
        return []
    return sorted(names, key=lambda s: int(s))


def _neb_expected_frames(m: dict | None) -> list[str]:
    """Return the one canonical ``00..N+1`` frame set declared by the manifest."""
    n_images = _neb_n_images(m)
    if n_images is None or n_images < 1 or n_images > 998:
        return []
    return [f'{index:02d}' for index in range(n_images + 2)]


def _read_incar_images(job_dir: str) -> int | None:
    """本地根 INCAR 的 IMAGES 值(缺/读不到 → None)。"""
    try:
        from vcstudio.generate.incar_builder import parse_incar
        with open(os.path.join(job_dir, 'INCAR'), 'r', encoding='utf-8', errors='replace') as f:
            v = parse_incar(f.read()).get('IMAGES')
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    except (OSError, ValueError, TypeError):
        return None


def _neb_input_check(job_dir: str, m: dict) -> list:
    """NEB 提交前输入检查:根共享文件 + 各 image 子目录 POSCAR + IMAGES 与目录数一致性。"""
    errs = []
    for f in _NEB_ROOT_FILES:
        if not os.path.isfile(os.path.join(job_dir, f)):
            errs.append(f'NEB 作业根目录缺 {f}(先在生成页产出 NEB 目录树)')
    frames = _neb_local_frames(job_dir)
    expected_frames = _neb_expected_frames(m)
    if len(frames) < 3:
        errs.append(f'NEB 作业 image 子目录不足(找到 {len(frames)} 个,至少需 00/01/02)')
    for fr in frames:
        if not os.path.isfile(os.path.join(job_dir, fr, 'POSCAR')):
            errs.append(f'NEB image 子目录 {fr} 缺 POSCAR')
    n = _neb_n_images(m)
    if not expected_frames:
        errs.append('NEB manifest n_images 必须是 1..998 的整数')
    elif frames != expected_frames:
        errs.append(
            f'NEB image 子目录必须严格为 00..{expected_frames[-1]}'
            f'（manifest n_images={n}），当前为 {", ".join(frames) or "空"}')
    recorded = (m.get('inputs') or {}).get('image_poscar_sha256')
    if not isinstance(recorded, dict):
        errs.append('NEB 清单缺 image_poscar_sha256；请重新生成目录树后再提交')
    elif set(recorded) != set(frames):
        errs.append(
            'NEB 清单的 image POSCAR 摘要集合与数字 image 目录不一致；'
            '请重新生成目录树')
    else:
        for frame in frames:
            expected = str(recorded.get(frame) or '').strip().lower()
            if re.fullmatch(r'[0-9a-f]{64}', expected) is None:
                errs.append(f'NEB image {frame}/POSCAR 的清单 SHA256 无效')
                continue
            try:
                actual = manifest_mod.sha256_file(
                    os.path.join(job_dir, frame, 'POSCAR')).lower()
            except OSError as exc:
                errs.append(f'NEB image {frame}/POSCAR 无法核对摘要：{exc}')
                continue
            if actual != expected:
                errs.append(
                    f'NEB image {frame}/POSCAR 在生成后已变化；'
                    '拒绝提交不再匹配清单的反应路径')
    return errs


def _freeze_neb_image_authority(job_dir: str, m: dict) -> dict[str, str]:
    """Re-open and freeze the exact canonical local NEB image set."""
    errors = _neb_input_check(job_dir, m)
    if errors:
        raise ValueError('；'.join(errors))
    recorded = (m.get('inputs') or {}).get('image_poscar_sha256') or {}
    return {
        frame: str(recorded[frame]).strip().lower()
        for frame in _neb_expected_frames(m)
    }


def _assert_neb_image_authority(job_dir: str,
                                authority: dict[str, str]) -> None:
    """Ensure no image was added, removed, or changed while upload was running."""
    frames = _neb_local_frames(job_dir)
    if frames != list(authority):
        raise ValueError(
            'NEB image 集合在提交准备期间发生变化；已在联系调度器前停止')
    for frame, expected in authority.items():
        actual = manifest_mod.sha256_file(
            os.path.join(job_dir, frame, 'POSCAR')).lower()
        if actual != expected:
            raise ValueError(
                f'NEB image {frame}/POSCAR 在上传期间发生变化；'
                '已在联系调度器前停止')
