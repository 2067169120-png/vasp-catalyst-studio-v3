"""生成区编排:POSCAR + 用户 INCAR → VASP 输入四件套目录。

只产 VASP 输入文件(INCAR/POTCAR/KPOINTS/POSCAR),不写提交脚本(提交移交 M2 集群区)。
INCAR 处理遵循决策1:**原文透传 + 追加补全**——用户 INCAR 一字不改,校验补全项追加于文末。
错误(ValueError/PotcarError)向上冒泡,不吞。
中文注释允许,英文标识符。
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from collections import OrderedDict

from vcstudio.generate.poscar import read_poscar, parse_poscar_species, read_cell_vectors
from vcstudio.generate.input_bundle import write_inputs
from vcstudio.generate.potcar import POTCAR_VARIANT, _resolve_root, load_potcar_bundle
from vcstudio.generate.kpoints import recommend_kpoints, kpoints_str, normalize_kpoints
from vcstudio.generate.incar_builder import (
    parse_incar, validate_and_complete_incar, incar_dict_to_str,
)

_APPEND_BANNER = '# --- vcstudio 自动补全 (validate_and_complete_incar) ---'


def _coerce_incar(incar):
    """把 incar 输入规整为 (incar_dict[大写key], original_text|None)。

    - dict → (大写键 dict, None)(无原文可保,走序列化)。
    - str 且为存在文件 → 读文件文本;否则视为原始 INCAR 文本。均 parse_incar 得 dict。
    """
    if isinstance(incar, dict):
        return OrderedDict((str(k).upper(), v) for k, v in incar.items()), None
    if isinstance(incar, os.PathLike):
        # PathLike 明确指定了文件。缺失或不可读时不能把路径当成 INCAR 正文。
        text = read_poscar(incar)
        return parse_incar(text), text
    if isinstance(incar, str):
        text = read_poscar(incar) if os.path.isfile(incar) else incar
        return parse_incar(text), text
    raise TypeError('incar 须为 dict / 文件路径 / INCAR 文本')


def _render_incar(original_text, incar_dict, completions, system_name):
    """决策1:有原文 → 原文透传 + 追加补全;无原文(dict 输入)→ 合并序列化。"""
    if original_text is not None:
        out = original_text if original_text.endswith('\n') else original_text + '\n'
        if completions:
            out += '\n' + _APPEND_BANNER + '\n' + incar_dict_to_str(completions)
        return out
    merged = OrderedDict(incar_dict)
    merged.update(completions)
    return incar_dict_to_str(merged, system_name)


def build_job_dir(poscar_path, incar, out_dir, *,
                  calc_type: str = 'slab', kpoints=None, validate: bool = True,
                  lib_root: str | None = None, system_name: str = '',
                  force_encut: int | None = None,
                  execution_environment: dict | None = None,
                  method_recipe: dict | None = None) -> dict:
    """生成 VASP 输入四件套到 out_dir。

    Args:
        poscar_path: POSCAR 文件路径。
        incar: dict / INCAR 文件路径 / 原始 INCAR 文本。
        out_dir: 输出目录(exist_ok,幂等覆盖)。
        calc_type: 'molecule'|'slab'|'bulk',决定 KPOINTS 策略。
        kpoints: 显式 [kx,ky,kz];缺省则按 cell 自动推荐。
        validate: 是否校验补全用户 INCAR(缺 ENCUT/MAGMOM 等)。
        lib_root: POTCAR 库根(缺省从 config 读)。
        force_encut: 项目级统一 ENCUT(吸附能项目各成员一致,保 ΔE 可比);
            仅当用户 INCAR 未显式给 ENCUT 时生效。见 validate_and_complete_incar。

    Returns:
        {'ok','out_dir','warnings','kpoints','elements','completions','calc_type'}。
        VASP4/畸形 POSCAR → ValueError;ENMAX>ENCUT/库缺失 → PotcarError(冒泡)。
    """
    if execution_environment is not None:
        raise ValueError(
            'execution_environment 只能由服务端在选定可核验集群 profile '
            '后绑定；builder 不接受计划运行环境')
    # 解析与交付使用同一份快照，原始字节（含换行）直接写回 POSCAR。
    source = Path(poscar_path).read_bytes()
    content = source.decode('utf-8')
    elements, counts = parse_poscar_species(content)
    if not elements:
        raise ValueError(
            'POSCAR 缺元素符号行(VASP4 或畸形),无法生成 POTCAR/MAGMOM;'
            '请补第6行元素符号(VASP5 格式)。')

    cell = read_cell_vectors(content)
    kpts = (normalize_kpoints(kpoints) if kpoints is not None
            else recommend_kpoints(cell, calc_type))
    incar_dict, original_text = _coerce_incar(incar)
    root = _resolve_root(lib_root)
    potentials = load_potcar_bundle(elements, root)
    target = Path(out_dir) / 'POTCAR'
    if target.is_file():
        target, library = target.resolve(), Path(root).resolve()
        # 同时保护未被本次选用的库变体，以及经符号链接指向作业目录的源文件。
        if (any(target.parent == library / name for name in POTCAR_VARIANT.values())
                or any((library / row['variant'] / 'POTCAR').resolve() == target
                       for row in potentials.provenance)):
            raise ValueError('作业输出会覆盖赝势库中的 POTCAR，请选择其他目录。')

    completions, warnings = OrderedDict(), []
    if validate:
        completions, warnings = validate_and_complete_incar(
            incar_dict, elements, counts, lib_root, force_encut=force_encut,
            max_enmax_ev=potentials.max_enmax)

    # ENCUT(仅供 POTCAR 的 ENMAX≤ENCUT 检查;从不写入 INCAR)。用成员判断避免把
    # 用户 ENCUT=0 等假值吞掉;三种来源互斥:用户显式 > 校验补全 > (无则)VASP 默认 max ENMAX。
    if 'ENCUT' in incar_dict:
        raw_encut = incar_dict['ENCUT']
        try:
            if isinstance(raw_encut, bool):   # .TRUE./.FALSE. 被 parse 成 bool,非合法 ENCUT
                raise ValueError
            encut = float(raw_encut)
            if not math.isfinite(encut) or encut <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                f'INCAR 的 ENCUT 必须是正有限数: {raw_encut!r};请提供数值(如 ENCUT = 500)。')
    elif 'ENCUT' in completions:
        encut = int(completions['ENCUT'])
    else:
        # validate=False 且用户未写 ENCUT:VASP 默认取 max ENMAX,用它检查即等价放行
        encut = math.ceil(potentials.max_enmax)

    potcar_text = potentials.checked_text(encut)
    incar_out = _render_incar(original_text, incar_dict, completions, system_name)

    task_type = _infer_task_type(incar_dict)
    # 方法学顾问(warn-only;项目页已有,单作业生成同样要抓 LDIPOL/ISMEAR/ISPIN 类
    # "不崩但算错"的坑——多数人先逐个 slab 建模,这里正是最常见路径)
    warnings += _single_job_advisories(incar_dict, calc_type, elements, counts,
                                       cell, content)

    from vcstudio.generate.method_recipe import builder_recipe, validate_method_recipe
    recipe = (validate_method_recipe(method_recipe) if method_recipe is not None else
              builder_recipe(
                  builder='vcstudio.generate.job_builder/v1', task_type=task_type,
                  calc_type=calc_type, validate=validate, completions=completions,
                  kpoints_source=('explicit' if kpoints is not None else 'recommended'),
                  extra={'force_encut': force_encut},
              ))
    write_inputs(out_dir, {
        'INCAR': incar_out,
        'POTCAR': potcar_text,
        'KPOINTS': kpoints_str(kpts),
        'POSCAR': source,
    })
    return {'ok': True, 'out_dir': str(out_dir), 'warnings': warnings,
            'kpoints': kpts, 'elements': elements,
            # 附加回传(向后兼容的新增键):manifest/预览用
            'completions': dict(completions), 'calc_type': calc_type,
            # 任务类型按 INCAR 推断(NSW=0→static 等):收敛判定按类型分流的前提
            'task_type': task_type, 'method_recipe': recipe,
            # 赝势身份溯源(审查#2):variant/TITEL/ENMAX 供 manifest 落档
            'potcar': potentials.provenance}


def _infer_task_type(incar_dict) -> str:
    """INCAR → task_type:NSW=0/缺省(VASP 默认 0)且非频率 → static;
    IBRION=5/6 → freq;其余 → relax。修复静态单点被按 relax 判收敛的误报。"""
    def _int(v, default):
        try:
            if isinstance(v, bool):
                return default
            return int(float(v))
        except (TypeError, ValueError):
            return default
    up = {str(k).upper(): v for k, v in (incar_dict or {}).items()}
    ibrion = _int(up.get('IBRION'), -1)
    if ibrion in (5, 6, 7, 8):
        return 'freq'
    nsw = _int(up.get('NSW'), 0)
    if nsw <= 0:
        return 'static'
    return 'relax'


def _single_job_advisories(incar_dict, calc_type, elements, counts, cell,
                           poscar_text=None) -> list:
    """单作业防呆(warn-only):复用 project.advisor 规则于单目录生成路径。

    calc_type='molecule' 按气相参考口径查(ISMEAR/开壳层/盒子);slab 查偶极修正 + 真空层。
    advisor 失败静默(顾问绝不挡生成)。"""
    try:
        from vcstudio.project import advisor
        gas = None
        if calc_type == 'molecule':
            gas = {'elements': elements, 'counts': counts, 'cell': cell}
        tips = advisor.advise(incar_dict, has_configs=(calc_type == 'slab'), gas=gas,
                              calc_type=calc_type, poscar_text=poscar_text)
        return [f'[{p}] {msg}' for p, _name, msg in tips]
    except Exception:                                    # noqa: BLE001
        return []
