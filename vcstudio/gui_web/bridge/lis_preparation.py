"""锂硫吸附项目的参考体系核对与输入准备。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time

from vcstudio.shared.digests import sha256_file as _sha256_file

from .science import (
    _formula_composition,
    _method_bool,
    _method_choice,
    _method_integer,
    _method_number,
    _method_u_by_element,
    _method_vector,
    _poscar_composition_cell,
    _titel_element,
)


class LisPreparation:
    """锂硫吸附项目的参考体系核对与输入准备。"""
    # ── 吸附能项目页(镜像 gui/project_tab 调用面:列表/创建/ΔE/CSV/报告) ─────────
    def proj_scan_structures(self, root, clean_slab=None, reference_species=None):
        """递归发现可用于 slab/adsorption 的普通结构文件（严格只读）。"""
        try:
            source = str(root or '').strip()
            if not source:
                raise ValueError('请先选择结构根目录')
            items = self._adsorption.scan_structure_files(source)
            for item in items:
                resolution = self._resolve_lis_member_incar(item.get('path'))
                item.update({
                    'incar_path': resolution['path'],
                    'incar_sha256': resolution['sha256'],
                    'incar_status': resolution['status'],
                    'incar_issues': resolution['issues'],
                    'incar_source': resolution['source'],
                })
            grouped = {'items': items, 'species_groups': [], 'warnings': []}
            clean = str(clean_slab or '').strip()
            if clean:
                if reference_species:
                    grouped = self._adsorption.identify_config_species(
                        clean, items, reference_species=reference_species)
                else:
                    grouped = self._adsorption.identify_config_species(clean, items)
            return {'ok': True, 'root': os.path.abspath(source),
                    'items': grouped.get('items') or [],
                    'species_groups': grouped.get('species_groups') or [],
                    'warnings': grouped.get('warnings') or [], 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'root': str(root or ''), 'items': [],
                    'species_groups': [], 'warnings': [], 'error': str(e)}

    def proj_scan_lis_inputs(self, root, reference_species=None):
        """一次只读识别逐目录 INCAR、clean slab 与 adsorption 结构族。"""
        empty = {
            'ok': False, 'root': str(root or ''), 'incar': '',
            'incar_candidates': [], 'clean_slab': '', 'clean_candidates': [],
            'clean_incar': '', 'clean_incar_sha256': '',
            'clean_incar_status': 'missing', 'clean_incar_issues': [],
            'clean_incar_source': '',
            'configs': [], 'structures': [], 'warnings': [],
            'species_groups': [], 'unresolved_species': 0,
            'source_read_only': True,
        }
        try:
            source = str(root or '').strip()
            if not source:
                raise ValueError('请先选择本次计算文件夹')
            if reference_species:
                scanned = self._adsorption.scan_lis_input_bundle(
                    source, reference_species=reference_species)
            else:
                scanned = self._adsorption.scan_lis_input_bundle(source)
            result = dict(scanned or {})
            return {**empty, **result, 'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {**empty, 'error': str(e)}

    def proj_resolve_member_incar(self, structure_path, fallback_incar=''):
        """只读解析一个结构实际会使用的 INCAR，供逐项选择后的界面即时复核。"""
        try:
            result = self._resolve_lis_member_incar(
                structure_path, fallback_incar=fallback_incar)
            return {'ok': result.get('status') == 'ready', **result,
                    'error': None if result.get('status') == 'ready'
                    else '；'.join(result.get('issues') or ['没有可用的 INCAR'])}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'path': '', 'sha256': '', 'status': 'invalid',
                    'source': '', 'issues': [str(e)], 'error': str(e)}

    def _resolve_lis_member_incar(self, structure_path, *, fallback_incar='',
                                  expected_path='', expected_sha256=''):
        """后端重新绑定结构同目录 INCAR；本地文件优先，显式备用只补缺失。"""
        structure = os.path.abspath(os.path.expanduser(str(structure_path or '').strip()))
        if not os.path.isfile(structure):
            raise ValueError(f'结构文件不存在：{structure}')
        resolver = getattr(self._adsorption, 'resolve_structure_incar', None)
        if callable(resolver):
            resolved = dict(resolver(structure, fallback=str(fallback_incar or '').strip()) or {})
        else:
            parent = os.path.dirname(structure)
            candidates = []
            try:
                names = os.listdir(parent)
            except OSError as exc:
                raise ValueError(f'无法读取结构目录：{parent}：{exc}') from exc
            for name in names:
                path = os.path.join(parent, name)
                if name.casefold() == 'incar' and os.path.isfile(path) and not os.path.islink(path):
                    candidates.append(os.path.abspath(path))
            if len(candidates) > 1:
                resolved = {'path': '', 'status': 'ambiguous', 'source': 'same_directory',
                            'issues': ['同目录存在多个大小写不同的 INCAR，无法安全选择']}
            else:
                fallback = os.path.abspath(os.path.expanduser(str(fallback_incar).strip())) \
                    if str(fallback_incar or '').strip() else ''
                selected = candidates[0] if candidates else fallback
                source = 'same_directory' if candidates else ('explicit_fallback' if selected else '')
                resolved = {'path': selected, 'status': 'ready' if selected else 'missing',
                            'source': source, 'issues': [] if selected else ['同目录缺少 INCAR']}
        path = os.path.abspath(os.path.expanduser(str(
            resolved.get('path') or resolved.get('incar_path') or '').strip())) \
            if str(resolved.get('path') or resolved.get('incar_path') or '').strip() else ''
        issues = [str(item) for item in (resolved.get('issues') or []) if str(item).strip()]
        status = str(resolved.get('status') or ('ready' if path else 'missing'))
        if path:
            if not os.path.isfile(path):
                status = 'missing'
                issues.append(f'INCAR 不存在：{path}')
            elif os.path.islink(path):
                status = 'invalid'
                issues.append('INCAR 不能是符号链接')
            else:
                from vcstudio.generate.incar_builder import parse_incar
                try:
                    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
                        parsed = parse_incar(handle.read())
                except (OSError, ValueError) as exc:
                    parsed = {}
                    issues.append(f'INCAR 无法读取/解析：{exc}')
                if not parsed:
                    status = 'invalid'
                    issues.append('INCAR 未解析到任何 KEY=VALUE 参数')
                ispin = _method_integer(parsed.get('ISPIN')) if parsed else None
                if parsed and 'ISPIN' in parsed and ispin not in {1, 2}:
                    status = 'invalid'
                    issues.append(f'ISPIN={parsed.get("ISPIN")!r} 无效（仅允许 1 或 2）')
                if parsed and 'ENCUT' in parsed:
                    encut = _method_number(parsed.get('ENCUT'))
                    if encut is None or encut <= 0:
                        status = 'invalid'
                        issues.append(f'ENCUT={parsed.get("ENCUT")!r} 不是正数')
                for key in ('AEXX', 'HFSCREEN'):
                    if parsed and key in parsed and _method_number(parsed.get(key)) is None:
                        status = 'invalid'
                        issues.append(f'{key}={parsed.get(key)!r} 必须是有限数值')
                if (parsed and 'LDAUTYPE' in parsed
                        and _method_integer(parsed.get('LDAUTYPE')) is None):
                    status = 'invalid'
                    issues.append(f'LDAUTYPE={parsed.get("LDAUTYPE")!r} 必须是整数')
                for key in ('NSW', 'IBRION', 'NELM', 'ISIF'):
                    if parsed and key in parsed and _method_integer(parsed.get(key)) is None:
                        status = 'invalid'
                        issues.append(f'{key}={parsed.get(key)!r} 必须是整数')
        digest = _sha256_file(path) if path and os.path.isfile(path) and not os.path.islink(path) else ''
        expected = os.path.abspath(os.path.expanduser(str(expected_path or '').strip())) \
            if str(expected_path or '').strip() else ''
        if expected and path and os.path.normcase(expected) != os.path.normcase(path):
            status = 'changed'
            issues.append(f'扫描时绑定的 INCAR 已变化：原 {expected}，现 {path}；请重新扫描')
        if expected_sha256 and digest and str(expected_sha256).lower() != digest.lower():
            status = 'changed'
            issues.append('INCAR 在扫描后内容已变化；请重新扫描并确认后再生成')
        if issues and status == 'ready':
            status = 'invalid'
        return {
            'path': path, 'incar_path': path, 'sha256': digest,
            'incar_sha256': digest, 'status': status,
            'incar_status': status, 'source': str(resolved.get('source') or ''),
            'issues': issues, 'incar_issues': issues,
        }

    @staticmethod
    def _reasonable_reference_energy(value) -> bool:
        """Li-S 参考态能量硬门：有限、负值且避免明显解析污染。"""
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(float(value)) and -10000.0 <= float(value) < 0.0)

    def _validated_reference_project(self, reference_project_path, required_species=None):
        """加载并验证本批实际使用的参考物种，返回受审计的能量与目录。

        参考项目可以包含尚未完成的其它 Li-S 物种；那些作业与本批没有直接
        能量关系，不能阻止当前构型提交。调用方传入 ``required_species`` 后只
        对这些标签执行 DONE/能量/方法签名硬门，同时仍明确拒绝缺失标签。
        """
        raw_path = str(reference_project_path or '').strip()
        if not raw_path:
            raise ValueError('请选择已导入并收敛的 Li-S 参考结果项目')
        project = self._load_project_for_path(raw_path)
        if project is None:
            raise ValueError('Li-S 参考项目不存在或 project.yaml 无法读取')
        jobs = dict(project.get('species_ref_jobs') or {})
        if not jobs:
            raise ValueError('参考项目没有 species_ref_jobs；请先把 Li-S 结果导入为分子参考')
        filter_requested = required_species is not None
        requested = {
            str(species or '').strip() for species in (required_species or [])
            if str(species or '').strip()
        }
        missing = sorted(requested - set(jobs))
        if missing:
            raise ValueError('参考项目缺少本批物种：' + '、'.join(missing))
        selected_jobs = ({species: jobs[species] for species in sorted(requested)}
                         if filter_requested else jobs)
        energies, resolved_jobs, signatures = {}, {}, {}
        composition_labels = {}
        reference_root = str(project.get('root') or os.path.dirname(raw_path))
        for raw_species, raw_job_dir in sorted(selected_jobs.items()):
            species = str(raw_species or '').strip()
            if not species:
                raise ValueError('参考项目包含空物种名')
            composition = _formula_composition(species)
            if composition:
                composition_key = tuple(sorted(composition.items()))
                previous = composition_labels.get(composition_key)
                if previous and previous != species:
                    raise ValueError(
                        f'参考标签 {previous} 与 {species} 具有相同原子组成；'
                        'POSCAR 无法区分别名/异构体/电荷或自旋态，请先保留唯一明确参考')
                composition_labels[composition_key] = species
            job_dir = os.path.expanduser(str(raw_job_dir or '').strip())
            if not os.path.isabs(job_dir):
                job_dir = os.path.join(reference_root, job_dir)
            job_dir = os.path.abspath(os.path.normpath(job_dir))
            manifest = self._manifest.load_manifest(job_dir)
            if manifest is None:
                raise ValueError(f'参考物种 {species} 缺少可读 job.yaml')
            if manifest.get('state') != 'DONE':
                raise ValueError(
                    f'参考物种 {species} 尚未通过 DONE 门（当前 {manifest.get("state") or "未知"}）')
            from vcstudio.project import energy_gate
            energy, manifest, _completion = energy_gate.validate_done_energy(
                job_dir, f'参考物种 {species}', self._manifest, require_oszicar=True)
            if not self._reasonable_reference_energy(energy):
                raise ValueError(f'参考物种 {species} 的 DONE 能量缺失或不合理')
            energies[species] = float(energy)
            resolved_jobs[species] = job_dir
            signatures[species] = dict(
                (manifest.get('results') or {}).get('reference_method_signature')
                or (manifest.get('inputs') or {}).get('reference_method_signature') or {})
        return project, energies, resolved_jobs, signatures

    @staticmethod
    def _reference_method_check(signatures, incar_path, planned_potcar=None,
                                effective_encut=None, encut_source=None,
                                planned_element_orders=None, effective_ispin=None,
                                planned_kpoints=None):
        """Compare hard method invariants that are knowable before generation."""
        from vcstudio.campaign import fingerprint as fingerprint_mod
        from vcstudio.generate.incar_builder import parse_incar

        with open(incar_path, 'r', encoding='utf-8', errors='replace') as handle:
            incar = {str(key).upper(): value for key, value in parse_incar(handle.read()).items()}
        gga = str(incar.get('GGA') or '').strip().upper()
        functional = {'RP': 'RPBE', 'PE': 'PBE', 'PS': 'PBEsol', '91': 'PW91'}.get(
            gga, gga or None)
        if functional is None and planned_potcar:
            flavors = {str(titel).split()[0].upper()
                       for titel in planned_potcar if str(titel).split()}
            # In normal VASP workflows a PAW_PBE POTCAR with no explicit GGA
            # uses the PBE semilocal base.  Treating this as "unknown" would let
            # an explicit RPBE reference slip through a human override.
            if flavors == {'PAW_PBE'}:
                functional = 'PBE'
        has_explicit_encut = incar.get('ENCUT') is not None
        explicit_encut = _method_number(incar.get('ENCUT'))
        planned_encut = explicit_encut if has_explicit_encut else _method_number(effective_encut)
        planned_ldau = _method_bool(incar.get('LDAU', False))
        explicit_ispin = _method_integer(incar.get('ISPIN')) \
            if 'ISPIN' in incar else None
        local_method_issues = []
        planned_hybrid_value = (_method_bool(incar.get('LHFCALC'))
                                if 'LHFCALC' in incar else False)
        if 'LHFCALC' in incar and planned_hybrid_value is None:
            local_method_issues.append(
                f'新任务 LHFCALC={incar.get("LHFCALC")!r} 不是合法布尔值')
        planned_hybrid = planned_hybrid_value is True
        planned_aexx = (0.25 if planned_hybrid and 'AEXX' not in incar
                        else _method_number(incar.get('AEXX')))
        planned_hfscreen = (0.0 if planned_hybrid and 'HFSCREEN' not in incar
                            else _method_number(incar.get('HFSCREEN')))
        for key, value in (('AEXX', planned_aexx), ('HFSCREEN', planned_hfscreen)):
            if key in incar and value is None:
                local_method_issues.append(
                    f'新任务 {key}={incar.get(key)!r} 不是有限数值')
        effective_functional = (
            None if local_method_issues else fingerprint_mod.canonical_functional(
                base=functional, metagga=incar.get('METAGGA'),
                lhfcalc=planned_hybrid, aexx=planned_aexx,
                hfscreen=planned_hfscreen))
        planned = {
            'functional': effective_functional,
            'base_functional': functional,
            'ivdw': _method_integer(incar.get('IVDW', 0)),
            'ispin': (explicit_ispin if 'ISPIN' in incar
                      else (_method_integer(effective_ispin) or 1)),
            'ispin_source': ('member_incar' if 'ISPIN' in incar
                             else ('generated_completion' if effective_ispin is not None
                                   else 'vasp_default')),
            'ldau': planned_ldau,
            'ldautype': _method_integer(incar.get('LDAUTYPE')),
            'ldaul': _method_vector(incar.get('LDAUL'), integer=True),
            'ldauu': _method_vector(incar.get('LDAUU')),
            'ldauj': _method_vector(incar.get('LDAUJ')),
            'encut': planned_encut,
            'encut_source': encut_source or (
                'shared_incar' if explicit_encut is not None else 'unavailable'),
            'metagga': _method_choice(incar.get('METAGGA')),
            'lhfcalc': planned_hybrid,
            'aexx': planned_aexx,
            'hfscreen': planned_hfscreen,
            'potcar_titel': list(planned_potcar or []),
            'element_orders': [list(order) for order in (planned_element_orders or [])],
            'kpoints_scheme': planned_kpoints,
        }
        issues, warnings, advisories = list(local_method_issues), [], []
        checked = 0
        for species, signature in sorted((signatures or {}).items()):
            if not signature:
                warnings.append(f'{species}: 导入结果缺方法签名')
                continue
            reference_base = (signature.get('base_functional')
                              or signature.get('gga') or signature.get('functional'))
            legacy_hybrid_label = str(reference_base or '').strip().upper() in {
                'HSE03', 'HSE06', 'PBE0'}
            reference_hybrid_value = (
                _method_bool(signature.get('lhfcalc'))
                if 'lhfcalc' in signature else
                (None if legacy_hybrid_label else False))
            reference_hybrid = reference_hybrid_value is True
            reference_aexx = (
                0.25 if reference_hybrid and 'aexx' not in signature
                else _method_number(signature.get('aexx')))
            reference_hfscreen = (
                0.0 if reference_hybrid and 'hfscreen' not in signature
                else _method_number(signature.get('hfscreen')))
            reference_method_invalid = (
                ('lhfcalc' in signature and reference_hybrid_value is None)
                or ('aexx' in signature and reference_aexx is None)
                or ('hfscreen' in signature and reference_hfscreen is None))
            reference = {
                'functional': (
                    None if reference_method_invalid
                    else fingerprint_mod.canonical_functional(
                        base=reference_base, metagga=signature.get('metagga'),
                        lhfcalc=(reference_hybrid
                                 if 'lhfcalc' in signature else None),
                        aexx=reference_aexx,
                        hfscreen=reference_hfscreen)),
                'base_functional': reference_base,
                'ivdw': _method_integer(signature.get('ivdw')),
                'ispin': _method_integer(signature.get('ispin')),
                'ldau': _method_bool(signature.get('ldau')),
                'ldautype': _method_integer(signature.get('ldautype')),
                'ldaul': signature.get('ldaul'),
                'ldauu': signature.get('ldauu'),
                'ldauj': signature.get('ldauj'),
                'encut': _method_number(signature.get('encut')),
                'metagga': _method_choice(signature.get('metagga')),
                'lhfcalc': (None if reference_hybrid_value is None
                            else reference_hybrid),
                'aexx': reference_aexx,
                'hfscreen': reference_hfscreen,
            }
            reference_elements = list(signature.get('potcar_elements') or [])
            if not reference_elements:
                reference_elements = [
                    _titel_element(titel) for titel in signature.get('potcar_titel') or []]
            reference['element_orders'] = (
                [reference_elements]
                if reference_elements and all(reference_elements) else [])
            for key in ('functional', 'ivdw', 'metagga', 'lhfcalc'):
                if reference.get(key) is None or planned.get(key) is None:
                    warnings.append(f'{species}: 无法核对 {key}')
                elif reference[key] != planned[key]:
                    issues.append(
                        f'{species}: {key} 参考={reference[key]!r}，新任务={planned[key]!r}')
                else:
                    checked += 1
            reference_spin = reference.get('ispin')
            planned_spin = planned.get('ispin')
            if reference_spin is None or planned_spin is None:
                warnings.append(f'{species}: 无法核对 ISPIN')
            elif reference_spin not in {1, 2}:
                issues.append(f'{species}: 参考分子 ISPIN={reference_spin!r} 无效（仅允许 1 或 2）')
            elif planned_spin not in {1, 2}:
                issues.append(f'{species}: 新任务 ISPIN={planned_spin!r} 无效（仅允许 1 或 2）')
            elif reference_spin == planned_spin:
                checked += 1
            elif reference_spin == 1 and planned_spin == 2:
                advisories.append(
                    f'{species}: 参考分子 ISPIN=1，新建 clean slab/adsorption 作业 '
                    'ISPIN=2；不同体系可按各自基态磁性设置，这不是自动不兼容。'
                    '参考分子的自旋设置不参与周期体系 INCAR 绑定；建议保留其基态验证记录')
            else:
                advisories.append(
                    f'{species}: 参考分子 ISPIN={reference_spin}，新建 clean slab/adsorption '
                    f'作业 ISPIN={planned_spin}；不同体系可按各自基态磁性设置，这不是自动'
                    '不兼容。新任务将使用自己的局部自旋设置')
            reference_u = _method_u_by_element(reference)
            planned_u = _method_u_by_element(planned)
            if reference_u is None or planned_u is None:
                warnings.append(f'{species}: 无法按 POTCAR/POSCAR 元素顺序可靠核对 DFT+U')
            else:
                missing_elements = sorted(set(reference_u) - set(planned_u))
                if missing_elements:
                    warnings.append(
                        f'{species}: 新任务缺参考元素 '
                        f'{", ".join(missing_elements)} 的可靠 DFT+U 映射')
                for element in sorted(set(reference_u) & set(planned_u)):
                    if reference_u[element] != planned_u[element]:
                        issues.append(
                            f'{species}: {element} DFT+U 参考={reference_u[element]!r}，'
                            f'新任务={planned_u[element]!r}')
                    else:
                        checked += 1
            if reference.get('encut') is None or planned.get('encut') is None:
                warnings.append(f'{species}: ENCUT 证据不完整')
            elif abs(float(reference['encut']) - planned['encut']) > 1e-8:
                issues.append(
                    f'{species}: ENCUT 参考={reference["encut"]} eV，'
                    f'新任务={planned["encut"]} eV')
            else:
                checked += 1
            if not signature.get('potcar_titel'):
                warnings.append(f'{species}: 参考结果缺 POTCAR TITEL')
            elif not planned['potcar_titel']:
                warnings.append(f'{species}: 无法在提交前核对计划 POTCAR TITEL')
            else:
                planned_set = set(planned['potcar_titel'])
                missing = [titel for titel in signature['potcar_titel']
                           if titel not in planned_set]
                if missing:
                    issues.append(f'{species}: POTCAR TITEL 不一致：{missing}')
                else:
                    checked += len(signature['potcar_titel'])
            if reference['lhfcalc'] and planned['lhfcalc']:
                if reference['aexx'] is None or planned['aexx'] is None:
                    warnings.append(f'{species}: 杂化泛函 AEXX 证据不完整')
                elif abs(reference['aexx'] - planned['aexx']) > 1e-12:
                    issues.append(
                        f'{species}: AEXX 参考={reference["aexx"]}，'
                        f'新任务={planned["aexx"]}')
                else:
                    checked += 1
                if reference['hfscreen'] is None or planned['hfscreen'] is None:
                    warnings.append(f'{species}: 杂化泛函 HFSCREEN 证据不完整')
                elif abs(float(reference['hfscreen']) - planned['hfscreen']) > 1e-12:
                    issues.append(
                        f'{species}: HFSCREEN 参考={reference["hfscreen"]}，'
                        f'新任务={planned["hfscreen"]}')
                else:
                    checked += 1
        status = 'incompatible' if issues else ('verified' if not warnings else 'unverified')
        return {'status': status, 'issues': issues, 'warnings': warnings,
                'advisories': advisories,
                'checked_fields': checked, 'planned': planned,
                'reference_signatures': signatures}

    @staticmethod
    def _periodic_method_check(clean_plan, member_plans):
        """核对 clean slab 与各 adsorption 的能量可比方法；运行控制键允许不同。"""
        from vcstudio.project.method_policy import compare_plans

        issues, warnings, advisories, checked = [], [], [], 0
        for member_name, plan in member_plans.items():
            result = compare_plans(
                clean_plan, plan, left_label='clean slab',
                right_label=member_name, relation='periodic_delta')
            issues.extend(result['issues'])
            warnings.extend(result['warnings'])
            advisories.extend(result['notes'])
            checked += int(result.get('checked_fields') or 0)
        return {'issues': issues, 'warnings': warnings, 'advisories': advisories,
                'checked_fields': checked}

    @staticmethod
    def _lis_repair_plan(structure_paths, plans, parsed_incars,
                         structure_compositions, incar_records,
                         member_source_evidence=None):
        """Build a read-only, hash-bound repair preview for managed copies.

        Only mechanically safe fixes are proposed here: aligning periodic
        ``ENCUT`` upward to the largest effective value, and supplying a local
        MAGMOM candidate when a collinear ``ISPIN=2`` member has none (or the
        vector length cannot match its own POSCAR).  Functional, dispersion,
        POTCAR, DFT+U and the magnetic state itself are scientific choices and
        are deliberately never auto-selected.
        """
        actions, suggestions = [], []

        def _label(path):
            name = os.path.basename(path)
            if name.casefold() in {'poscar', 'contcar'}:
                name = os.path.basename(os.path.dirname(path))
            return name or path

        effective = {
            path: _method_number((plans.get(path) or {}).get('encut'))
            for path in structure_paths
        }
        finite = [value for value in effective.values() if value is not None and value > 0]
        if finite and len({round(value, 10) for value in finite}) > 1:
            target = max(finite)
            target = int(target) if target == int(target) else target
            for path in structure_paths:
                parsed = parsed_incars.get(path) or {}
                old = _method_number(parsed.get('ENCUT')) if 'ENCUT' in parsed else None
                if old is not None and abs(old - float(target)) <= 1e-10:
                    continue
                record = incar_records.get(path) or {}
                actions.append({
                    'member': _label(path), 'structure_path': path,
                    'incar_path': record.get('path') or '',
                    'before_sha256': record.get('sha256') or '',
                    'key': 'ENCUT', 'old': old, 'new': target,
                    'reason': ('将周期成员 ENCUT 统一提高到当前组的安全最大值；'
                               '只修改受管项目副本，不改源目录'),
                    'risk': 'low',
                })

        try:
            from vcstudio.generate.incar_builder import build_magmom, has_magnetic
        except Exception:                                # noqa: BLE001
            build_magmom = has_magnetic = None
        if build_magmom and has_magnetic:
            for path in structure_paths:
                parsed = parsed_incars.get(path) or {}
                plan = plans.get(path) or {}
                composition = structure_compositions.get(path) or {}
                elements, counts = list(composition), list(composition.values())
                if plan.get('ispin_source') == 'generated_completion':
                    # build_job_dir will add its audited MAGMOM/ISPIN
                    # completion to this managed member; no manual suggestion.
                    continue
                if plan.get('ispin') != 2 or not elements or not has_magnetic(elements):
                    continue
                noncollinear = _method_bool(parsed.get('LNONCOLLINEAR')) is True
                if noncollinear:
                    continue
                raw = parsed.get('MAGMOM')
                vector = _method_vector(raw)
                if vector is not None and len(vector) == sum(counts):
                    continue
                candidate = build_magmom(elements, counts)
                if not candidate:
                    continue
                record = incar_records.get(path) or {}
                suggestions.append({
                    'member': _label(path), 'structure_path': path,
                    'incar_path': record.get('path') or '',
                    'before_sha256': record.get('sha256') or '',
                    'key': 'MAGMOM', 'old': raw, 'new': candidate,
                    'reason': ('ISPIN=2 的 MAGMOM 应按本目录 POSCAR 的 NIONS 顺序给出；'
                               '磁矩初态属于科学选择，只给候选，不自动写入'),
                    'risk': 'scientific_choice',
                })

        if not actions and not suggestions:
            return None
        evidence = {}
        for path in structure_paths:
            supplied = dict((member_source_evidence or {}).get(path) or {})
            files = {}
            for raw_name, record in supplied.items():
                if not isinstance(record, dict):
                    continue
                name = str(raw_name or '').upper()
                file_path = str(record.get('path') or '').strip()
                digest = str(record.get('sha256') or '').strip().lower()
                if file_path or digest:
                    files[name] = {'path': file_path, 'sha256': digest}
            if 'INCAR' not in files:
                record = incar_records.get(path) or {}
                files['INCAR'] = {
                    'path': record.get('path') or '',
                    'sha256': record.get('sha256') or '',
                }
            evidence[path] = {'files': files}
        payload = {
            'schema': 1, 'actions': actions, 'suggestions': suggestions,
            'evidence': evidence,
        }
        plan_id = hashlib.sha256(json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).hexdigest()
        return {**payload, 'plan_id': plan_id,
                'source_unchanged': True, 'target': 'managed_project_copy'}

    def proj_prepare_lis(self, name, slab_path, config_items, incar_path,
                         out_root, reference_project_id, method_confirmation=None,
                         member_incars=None, repair_request=None):
        """Prepare Li-S inputs using one registry-owned opaque reference ID."""
        try:
            reference = self._resolve_project_id(reference_project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                project_id=None, name=None, reference_species=[],
                advisories=[], warnings=[], method_check=None,
                needs_method_confirmation=False, repair_plan=None,
                needs_repair_decision=False)
        result = self._call_with_project_bindings(
            [reference],
            lambda: self._proj_prepare_lis_for_reference_path(
                name, slab_path, config_items, incar_path, out_root,
                reference['path'], method_confirmation=method_confirmation,
                member_incars=member_incars, repair_request=repair_request),
            failure={
                'project_id': None, 'name': None, 'reference_species': [],
                'advisories': [], 'warnings': [], 'method_check': None,
                'needs_method_confirmation': False, 'repair_plan': None,
                'needs_repair_decision': False,
            })
        if result.get('error_code') == 'identity_mismatch':
            return result
        locator = str(result.pop('project_path', '') or '')
        result.pop('job_dirs', None)
        result.pop('preparation', None)
        result['project_id'] = None
        result['name'] = None
        records = []
        if locator:
            try:
                project = self._load_project_for_path(locator)
                if isinstance(project, dict):
                    result['project_id'] = self._workspace_project_id(locator, project)
                    result['name'] = str(project.get('name') or name or '')
                    records.append({
                        'project_id': result['project_id'],
                        'path': self._canonical_project_path(locator),
                        'project': project,
                    })
            except Exception:                             # noqa: BLE001 result remains fail-closed
                pass
        return self._project_locator_projection(result, records)

    def _proj_prepare_lis_for_reference_path(
            self, name, slab_path, config_items, incar_path,
            out_root, reference_project_path, method_confirmation=None,
            member_incars=None, repair_request=None):
        """用既有参考能与每个结构同目录的 INCAR 建立可直接提交的 Li-S 项目。"""
        empty = {'ok': False, 'project_path': None, 'job_dirs': [],
                 'reference_species': [], 'advisories': [], 'warnings': [],
                 'method_check': None, 'needs_method_confirmation': False,
                 'repair_plan': None, 'needs_repair_decision': False}
        try:
            project_name = str(name or '').strip()
            slab = os.path.abspath(os.path.expanduser(str(slab_path or '').strip()))
            fallback_incar = os.path.abspath(os.path.expanduser(
                str(incar_path or '').strip())) if str(incar_path or '').strip() else ''
            output = os.path.abspath(os.path.expanduser(str(out_root or '').strip()))
            if (not project_name or project_name in ('.', '..')
                    or os.path.basename(project_name) != project_name):
                raise ValueError('项目名不能为空，且不能包含路径分隔符')
            if not os.path.isfile(slab):
                raise ValueError('清洁表面结构文件不存在')
            if fallback_incar and not os.path.isfile(fallback_incar):
                raise ValueError('显式备用 INCAR 不存在')
            if not str(out_root or '').strip():
                raise ValueError('请选择项目输出根目录')
            target = os.path.join(output, project_name)

            requested_species = {
                str(item.get('species') or '').strip()
                for item in (config_items or []) if isinstance(item, dict)
                and str(item.get('species') or '').strip()
            }
            reference, refs, ref_jobs, ref_signatures = self._validated_reference_project(
                reference_project_path, required_species=requested_species)
            configs, source_species, source_species_evidence = [], {}, {}
            source_incar_evidence = {}
            seen_paths, seen_members = set(), set()
            for raw_item in (config_items or []):
                if not isinstance(raw_item, dict):
                    raise ValueError('吸附构型列表格式无效')
                path = os.path.abspath(os.path.expanduser(
                    str(raw_item.get('path') or '').strip()))
                species = str(raw_item.get('species') or '').strip()
                if not os.path.isfile(path):
                    raise ValueError(f'吸附构型结构文件不存在：{path}')
                if not species:
                    raise ValueError(f'请为构型 {os.path.basename(path)} 选择 Li-S 物种')
                if species not in refs:
                    raise ValueError(f'构型物种 {species} 在已验证参考结果中不存在')
                key = os.path.normcase(path)
                if key in seen_paths:
                    raise ValueError(f'吸附构型重复：{path}')
                member_stem = os.path.splitext(os.path.basename(path))[0]
                if member_stem.casefold() in ('poscar', 'contcar'):
                    member_stem = os.path.basename(os.path.dirname(path))
                member_stem = re.sub(r'[^A-Za-z0-9_.-]', '_',
                                     member_stem) or 'config'
                member_key = member_stem.casefold()
                if member_key in seen_members:
                    raise ValueError('多个构型会生成同名作业目录；请先给结构文件使用不同文件名')
                seen_paths.add(key)
                seen_members.add(member_key)
                configs.append(path)
                source_species[path] = species
                source_incar_evidence[path] = {
                    'path': str(raw_item.get('incar_path') or raw_item.get('incar') or '').strip(),
                    'sha256': str(raw_item.get('incar_sha256') or '').strip(),
                }
            if not configs:
                raise ValueError('至少选择一个 adsorption 构型结构')

            # Resolve the actual same-directory quartet at prepare time.  A
            # complete valid quartet is an atomic member input and will later
            # be copied byte-for-byte; a partial folder may still use the
            # established generator/fallback path.  Re-resolution in
            # create_project binds these hashes across the staging copy.
            member_input_bundles = {}
            quartet_resolver = getattr(
                self._adsorption, 'resolve_structure_quartet', None)
            if callable(quartet_resolver):
                for structure_path in [slab, *configs]:
                    bundle = dict(quartet_resolver(structure_path) or {})
                    if (bundle.get('status') == 'invalid'
                            or bundle.get('mode') == 'blocked'):
                        label = (os.path.basename(os.path.dirname(structure_path))
                                 if os.path.basename(structure_path).casefold()
                                 in {'poscar', 'contcar'}
                                 else os.path.basename(structure_path))
                        raise ValueError(
                            f'{label} 的同目录四件套不可用：'
                            + '；'.join(bundle.get('issues') or ['输入校验失败']))
                    member_input_bundles[structure_path] = bundle

            supplied_incars = dict(member_incars or {}) \
                if isinstance(member_incars, dict) else {}
            clean_expected = supplied_incars.get('clean_slab') or {}
            if isinstance(clean_expected, str):
                clean_expected = {'path': clean_expected}

            config_expected_map = supplied_incars.get('configs') or {}
            if isinstance(config_expected_map, list):
                config_expected_map = {
                    os.path.normcase(os.path.abspath(str(item.get('path') or ''))): item
                    for item in config_expected_map
                    if isinstance(item, dict) and item.get('path')
                }
            elif isinstance(config_expected_map, dict):
                config_expected_map = {
                    os.path.normcase(os.path.abspath(str(key))): value
                    for key, value in config_expected_map.items()
                }
            else:
                config_expected_map = {}

            def _assert_scanned_quartet_unchanged(structure_path, expected):
                """Bind prepare-time inputs to the quartet the user reviewed."""
                if not isinstance(expected, dict):
                    return
                scanned = expected.get('quartet')
                if not isinstance(scanned, dict) or not scanned:
                    return
                current = member_input_bundles.get(structure_path) or {}
                scanned_mode = str(
                    scanned.get('mode') or expected.get('input_mode') or '').lower()
                current_mode = str(current.get('mode') or '').lower()
                if scanned_mode and scanned_mode != current_mode:
                    raise ValueError(
                        f'{structure_path} 的四件套模式在扫描后已变化'
                        f'（{scanned_mode} → {current_mode or "unknown"}）；请重新扫描')
                scanned_files = scanned.get('files') or {}
                current_files = current.get('files') or {}
                if not isinstance(scanned_files, dict):
                    raise ValueError(f'{structure_path} 的扫描四件套证据格式无效')
                scanned_names = {str(name).upper() for name in scanned_files}
                current_names = {str(name).upper() for name in current_files}
                if scanned_names != current_names:
                    raise ValueError(
                        f'{structure_path} 的四件套文件集在扫描后已变化；请重新扫描')
                for raw_name, record in scanned_files.items():
                    name = str(raw_name).upper()
                    if not isinstance(record, dict):
                        raise ValueError(
                            f'{structure_path} 的 {name} 扫描证据格式无效')
                    actual = current_files.get(name) or current_files.get(raw_name) or {}
                    expected_path = str(record.get('path') or '').strip()
                    actual_path = str(actual.get('path') or '').strip()
                    if (expected_path and actual_path
                            and os.path.normcase(os.path.realpath(expected_path))
                            != os.path.normcase(os.path.realpath(actual_path))):
                        raise ValueError(
                            f'{structure_path} 的 {name} 路径在扫描后已变化；请重新扫描')
                    expected_hash = str(record.get('sha256') or '').strip().lower()
                    actual_hash = str(actual.get('sha256') or '').strip().lower()
                    if (not re.fullmatch(r'[0-9a-f]{64}', expected_hash)
                            or expected_hash != actual_hash):
                        raise ValueError(
                            f'{structure_path} 的 {name} 内容在扫描后已变化；请重新扫描')

            _assert_scanned_quartet_unchanged(slab, clean_expected)
            for config_path in configs:
                _assert_scanned_quartet_unchanged(
                    config_path,
                    config_expected_map.get(os.path.normcase(config_path)) or {})

            clean_incar_result = self._resolve_lis_member_incar(
                slab, fallback_incar=fallback_incar,
                expected_path=str(clean_expected.get('path') or clean_expected.get('incar_path') or ''),
                expected_sha256=str(clean_expected.get('sha256') or
                                    clean_expected.get('incar_sha256') or ''))
            if clean_incar_result['status'] != 'ready':
                raise ValueError(
                    'clean slab 的 INCAR 不可用：'
                    + '；'.join(clean_incar_result['issues'] or ['同目录缺少 INCAR']))
            member_incar_paths = {slab: clean_incar_result['path']}
            member_incar_records = {slab: clean_incar_result}
            for config_path in configs:
                expected = source_incar_evidence.get(config_path) or {}
                supplied = config_expected_map.get(os.path.normcase(config_path)) or {}
                if isinstance(supplied, str):
                    supplied = {'path': supplied}
                expected_path = str(supplied.get('incar_path') or supplied.get('path')
                                    or expected.get('path') or '')
                expected_sha = str(supplied.get('incar_sha256') or supplied.get('sha256')
                                   or expected.get('sha256') or '')
                resolved = self._resolve_lis_member_incar(
                    config_path, fallback_incar=fallback_incar,
                    expected_path=expected_path, expected_sha256=expected_sha)
                if resolved['status'] != 'ready':
                    label = os.path.basename(os.path.dirname(config_path)) or os.path.basename(config_path)
                    raise ValueError(
                        f'构型 {label} 的 INCAR 不可用：'
                        + '；'.join(resolved['issues'] or ['同目录缺少 INCAR']))
                member_incar_paths[config_path] = resolved['path']
                member_incar_records[config_path] = resolved

            for structure_path, bundle in member_input_bundles.items():
                if bundle.get('mode') != 'copy':
                    continue
                quartet_incar = str(
                    ((bundle.get('files') or {}).get('INCAR') or {}).get('path') or '')
                if (not quartet_incar
                        or os.path.normcase(os.path.realpath(quartet_incar))
                        != os.path.normcase(os.path.realpath(
                            member_incar_paths[structure_path]))):
                    raise ValueError(
                        f'{structure_path} 的 INCAR 与同目录四件套绑定不一致；请重新扫描')

            # Capture the source structures before parsing/method planning.  These
            # digests, together with the INCAR digests captured by the resolver,
            # are passed into create_project and checked around every copy.
            member_poscar_hashes = {
                path: _sha256_file(path) for path in [slab, *configs]
            }
            member_source_evidence = {
                path: {
                    'poscar': {'path': path, 'sha256': member_poscar_hashes[path]},
                    'incar': {'path': member_incar_paths[path],
                              'sha256': member_incar_records[path]['sha256']},
                }
                for path in [slab, *configs]
            }
            for path, bundle in member_input_bundles.items():
                if bundle.get('mode') != 'copy':
                    continue
                for filename, record in (bundle.get('files') or {}).items():
                    member_source_evidence[path][filename.lower()] = {
                        'path': str(record.get('path') or ''),
                        'sha256': str(record.get('sha256') or ''),
                    }

            slab_composition, slab_cell = _poscar_composition_cell(slab)
            structure_compositions = {slab: slab_composition}
            for config_path in configs:
                config_composition, config_cell = _poscar_composition_cell(config_path)
                structure_compositions[config_path] = config_composition
                if any(abs(float(config_cell[i][j]) - float(slab_cell[i][j])) > 1e-6
                       for i in range(3) for j in range(3)):
                    raise ValueError(
                        f'构型 {os.path.basename(config_path)} 与 clean slab 晶格不一致；'
                        '不能将不同周期模型的总能直接相减')
                delta_composition = {}
                for element in set(slab_composition) | set(config_composition):
                    difference = config_composition.get(element, 0) - slab_composition.get(element, 0)
                    if difference < 0:
                        raise ValueError(
                            f'构型 {os.path.basename(config_path)} 比 clean slab 少 {element} 原子，'
                            '无法识别为“slab + 吸附物”')
                    if difference:
                        delta_composition[element] = difference
                declared = _formula_composition(source_species[config_path])
                if declared != delta_composition:
                    actual = ''.join(element + (str(count) if count != 1 else '')
                                     for element, count in sorted(delta_composition.items())) or '无'
                    raise ValueError(
                        f'构型 {os.path.basename(config_path)} 选择了 '
                        f'{source_species[config_path]}，但 config−slab 实际组成为 {actual}；'
                        '请更正物种或结构')
                source_species_evidence[config_path] = {
                    'status': 'exact', 'source': 'poscar_minus_clean_slab',
                    'species': source_species[config_path],
                    'adsorbate_composition': delta_composition,
                    'clean_source': slab,
                }

            lib_root = ''
            try:
                lib_root = self._config.load_config().get('potcar_lib_root', '') or ''
            except Exception:                             # noqa: BLE001
                pass
            all_elements = sorted({
                element for composition in structure_compositions.values()
                for element in composition
            })
            from vcstudio.generate.incar_builder import parse_incar
            parsed_incars = {}
            explicit_encuts = {}
            for structure_path, member_incar in member_incar_paths.items():
                with open(member_incar, 'r', encoding='utf-8', errors='replace') as handle:
                    parsed = {str(key).upper(): value
                              for key, value in parse_incar(handle.read()).items()}
                parsed_incars[structure_path] = parsed
                if 'ENCUT' in parsed:
                    value = _method_number(parsed.get('ENCUT'))
                    if value is None or value <= 0:
                        raise ValueError(
                            f'{member_incar} 的 ENCUT={parsed.get("ENCUT")!r} 无效')
                    explicit_encuts[structure_path] = value

            distinct_encuts = sorted({round(value, 10) for value in explicit_encuts.values()})
            encut_issues = []
            if len(distinct_encuts) > 1:
                encut_issues.append(
                    '周期成员显式 ENCUT 不一致：' + '；'.join(
                        f'{os.path.basename(os.path.dirname(path)) or os.path.basename(path)}='
                        f'{value:g} eV' for path, value in explicit_encuts.items()))
            group_encut = distinct_encuts[0] if len(distinct_encuts) == 1 else None
            auto_encut = None
            if not explicit_encuts and lib_root:
                try:
                    from vcstudio.generate import potcar as _potcar
                    max_enmax = _potcar.max_enmax(all_elements, lib_root)
                    auto_encut = int(math.ceil(1.3 * max_enmax / 50.0) * 50)
                except Exception:                         # noqa: BLE001 精确错误由生成阶段返回
                    auto_encut = None

            plans = {}
            # 跨目录差异属于“最终能量可比性”证据，不属于“作业能否运行”硬门。
            # 本目录 INCAR/POSCAR/KPOINTS/POTCAR 的合法性在前面的成员输入门处理。
            reference_issues, reference_warnings, method_advisories = [], [], []
            reference_warnings.extend(encut_issues)
            checked_fields = 0
            for structure_path in [slab, *configs]:
                elements = list(structure_compositions[structure_path])
                planned_titels = []
                bundle = member_input_bundles.get(structure_path) or {}
                local_potcar = ((bundle.get('files') or {}).get('POTCAR') or {}).get('path')
                local_kpoints = ((bundle.get('files') or {}).get('KPOINTS') or {}).get('path')
                local_default_encut = None
                try:
                    from vcstudio.generate.kpoints import recommend_kpoints
                    planned_kpoints = {
                        'scheme': 'Gamma',
                        'grid': recommend_kpoints(slab_cell, 'slab'),
                        'shift': [0.0, 0.0, 0.0],
                    }
                except Exception:                         # noqa: BLE001 仅降级方法证据
                    planned_kpoints = None
                if bundle.get('mode') == 'copy' and local_potcar:
                    try:
                        from vcstudio.generate import methods_text as _methods_text
                        with open(local_potcar, 'r', encoding='utf-8',
                                  errors='replace') as handle:
                            potcar_text = handle.read()
                            planned_titels = [
                                row.get('titel') or ''
                                for row in _methods_text.parse_potcar_titels(potcar_text)]
                        enmax_values = [float(value) for value in re.findall(
                            r'\bENMAX\s*=\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)',
                            potcar_text, re.I)]
                        if enmax_values and all(math.isfinite(value)
                                                for value in enmax_values):
                            # VASP's effective default when ENCUT is omitted.
                            local_default_encut = max(enmax_values)
                        if local_kpoints:
                            with open(local_kpoints, 'r', encoding='utf-8',
                                      errors='replace') as handle:
                                planned_kpoints = _methods_text.parse_kpoints_scheme(
                                    handle.read())
                    except Exception:                     # noqa: BLE001 四件套硬门已给精确错误
                        planned_titels, local_default_encut, planned_kpoints = [], None, None
                elif lib_root:
                    try:
                        from vcstudio.generate import potcar as _potcar
                        planned_titels = [row.get('titel') or '' for row in
                                          _potcar.potcar_provenance(elements, lib_root)]
                    except Exception:                     # noqa: BLE001 方法检查降级为证据缺项
                        planned_titels = []
                if structure_path in explicit_encuts:
                    effective_encut = explicit_encuts[structure_path]
                    encut_source = 'member_incar'
                elif bundle.get('mode') == 'copy':
                    effective_encut = local_default_encut
                    encut_source = 'source_quartet_vasp_default_max_enmax'
                elif group_encut is not None:
                    effective_encut = group_encut
                    encut_source = 'project_member_incar'
                elif auto_encut is not None:
                    effective_encut = auto_encut
                    encut_source = 'potcar_enmax_1.3_round_up_50'
                else:
                    effective_encut = None
                    encut_source = ('unavailable:no_potcar_lib_root' if not lib_root
                                    else 'unavailable:potcar_enmax')
                signatures = ({source_species[structure_path]:
                               ref_signatures[source_species[structure_path]]}
                              if structure_path in configs else {})
                effective_ispin = None
                if (bundle.get('mode') != 'copy'
                        and 'ISPIN' not in parsed_incars[structure_path]
                        and 'MAGMOM' not in parsed_incars[structure_path]):
                    try:
                        from vcstudio.generate.incar_builder import has_magnetic
                        if has_magnetic(elements):
                            effective_ispin = 2
                    except Exception:                     # noqa: BLE001 仅影响预览证据
                        effective_ispin = None
                check = self._reference_method_check(
                    signatures, member_incar_paths[structure_path],
                    planned_potcar=planned_titels,
                    effective_encut=effective_encut, encut_source=encut_source,
                    planned_element_orders=[elements],
                    effective_ispin=effective_ispin,
                    planned_kpoints=planned_kpoints)
                check['planned']['element_orders'] = [elements]
                plans[structure_path] = check['planned']
                if structure_path in configs:
                    label = os.path.basename(os.path.dirname(structure_path)) \
                        if os.path.basename(structure_path).casefold() in ('poscar', 'contcar') \
                        else os.path.basename(structure_path)
                    reference_issues.extend(f'{label}: {item}' for item in check['issues'])
                    reference_warnings.extend(f'{label}: {item}' for item in check['warnings'])
                    method_advisories.extend(
                        f'{label}: {item}' for item in check.get('advisories') or [])
                    checked_fields += int(check.get('checked_fields') or 0)

            periodic = self._periodic_method_check(
                plans[slab], {
                    (os.path.basename(os.path.dirname(path))
                     if os.path.basename(path).casefold() in ('poscar', 'contcar')
                     else os.path.basename(path)): plans[path]
                    for path in configs
                })
            reference_issues.extend(periodic['issues'])
            reference_warnings.extend(periodic['warnings'])
            method_advisories.extend(periodic.get('advisories') or [])
            checked_fields += periodic['checked_fields']
            planned_members = {
                ('clean_slab' if path == slab else
                 (os.path.basename(os.path.dirname(path))
                  if os.path.basename(path).casefold() in ('poscar', 'contcar')
                  else os.path.basename(path))): plan
                for path, plan in plans.items()
            }
            method_check = {
                # analysis_blocked 只表示这些能量当前不能直接进入最终 ΔE/报告；
                # 作业本身仍可按各目录四件套生成并提交。
                'status': ('analysis_blocked' if reference_issues else
                           ('review' if reference_warnings else
                            ('advisory' if method_advisories else 'verified'))),
                'execution_status': 'ready',
                'comparability_status': (
                    'incompatible' if reference_issues else
                    ('unverified' if reference_warnings else 'verified')),
                'issues': reference_issues, 'warnings': reference_warnings,
                'advisories': list(dict.fromkeys(method_advisories)),
                'notes': list(dict.fromkeys(method_advisories)),
                'submission_allowed': True,
                'analysis_ready': not reference_issues and not reference_warnings,
                'checked_fields': checked_fields,
                # 兼容旧消费者：代表性 planned 取首个 adsorption；完整矩阵另存。
                'planned': plans[configs[0]], 'planned_members': planned_members,
                'reference_signatures': ref_signatures,
            }
            repair_plan = self._lis_repair_plan(
                [slab, *configs], plans, parsed_incars,
                structure_compositions, member_incar_records,
                member_source_evidence)
            if repair_plan:
                repair_plan['manual_review'] = list(dict.fromkeys([
                    *reference_issues, *reference_warnings,
                ]))
                method_check['repair_plan'] = repair_plan
                repair_notes = [
                    f'{action["member"]}: {action["key"]} 可在受管副本中智能修复；'
                    '源目录不会修改'
                    for action in repair_plan['actions']
                ]
                repair_notes.extend(
                    f'{item["member"]}: {item["key"]} 仅提供候选建议；不会自动修改'
                    for item in repair_plan.get('suggestions') or [])
                method_check['advisories'] = list(dict.fromkeys([
                    *method_check.get('advisories', []), *repair_notes,
                ]))
                method_check['notes'] = list(method_check['advisories'])
                if method_check['status'] == 'verified':
                    method_check['status'] = 'advisory'
            decision = dict(repair_request or {}) \
                if isinstance(repair_request, dict) else {}
            member_incar_patches = {}
            if repair_plan and repair_plan.get('actions'):
                mode = str(decision.get('mode') or '').strip().lower()
                supplied_plan = str(decision.get('plan_id') or '').strip().lower()
                if mode and supplied_plan != repair_plan['plan_id']:
                    return {**empty, 'reference_species': sorted(refs),
                            'method_check': method_check, 'repair_plan': repair_plan,
                            'error': '智能修复预览已过期；输入文件可能变化，请重新预览'}
                if mode not in {'keep', 'apply'}:
                    return {**empty, 'reference_species': sorted(refs),
                            'method_check': method_check, 'repair_plan': repair_plan,
                            'needs_repair_decision': True, 'error': None}
                if mode == 'apply':
                    for action in repair_plan['actions']:
                        member_incar_patches.setdefault(
                            action['structure_path'], {})[action['key']] = action['new']
                        if action['key'] == 'ENCUT':
                            plans[action['structure_path']]['encut'] = float(action['new'])
                            plans[action['structure_path']]['encut_source'] = \
                                'managed_copy_low_risk_repair'

                    # ENCUT is the only auto-repairable field.  Re-evaluate its
                    # comparability after the previewed patches so the stored
                    # plan and UI describe the bytes that will actually run.
                    reference_issues[:] = [
                        item for item in reference_issues if 'ENCUT' not in item]
                    reference_warnings[:] = [
                        item for item in reference_warnings if 'ENCUT' not in item]
                    for path in configs:
                        species = source_species[path]
                        label = (os.path.basename(os.path.dirname(path))
                                 if os.path.basename(path).casefold()
                                 in ('poscar', 'contcar') else os.path.basename(path))
                        reference_encut = _method_number(
                            (ref_signatures.get(species) or {}).get('encut'))
                        planned_encut = _method_number(plans[path].get('encut'))
                        if reference_encut is None or planned_encut is None:
                            reference_warnings.append(
                                f'{label}: {species}: ENCUT 证据不完整')
                        elif abs(reference_encut - planned_encut) > 1e-8:
                            reference_issues.append(
                                f'{label}: {species}: ENCUT 参考={reference_encut} eV，'
                                f'新任务={planned_encut} eV')
                    clean_encut = _method_number(plans[slab].get('encut'))
                    for path in configs:
                        member_encut = _method_number(plans[path].get('encut'))
                        label = (os.path.basename(os.path.dirname(path))
                                 if os.path.basename(path).casefold()
                                 in ('poscar', 'contcar') else os.path.basename(path))
                        if clean_encut is None or member_encut is None:
                            reference_warnings.append(
                                f'clean slab ↔ {label}: ENCUT 证据不完整')
                        elif abs(clean_encut - member_encut) > 1e-8:
                            reference_issues.append(
                                f'clean slab ↔ {label}: ENCUT 不一致'
                                f'（{clean_encut!r} vs {member_encut!r}）')
                    method_check['issues'] = list(dict.fromkeys(reference_issues))
                    method_check['warnings'] = list(dict.fromkeys(reference_warnings))
                    method_check['comparability_status'] = (
                        'incompatible' if method_check['issues'] else
                        ('unverified' if method_check['warnings'] else 'verified'))
                    method_check['analysis_ready'] = (
                        not method_check['issues'] and not method_check['warnings'])
                    method_check['status'] = (
                        'analysis_blocked' if method_check['issues'] else
                        ('review' if method_check['warnings'] else 'advisory'))
                    method_check['repairs'] = [
                        {**action, 'applied': True, 'source_unchanged': True}
                        for action in repair_plan['actions']]
                method_check['repair_decision'] = {
                    'mode': mode, 'plan_id': repair_plan['plan_id'],
                    'source_unchanged': True,
                }
            confirmation = dict(method_confirmation or {}) \
                if isinstance(method_confirmation, dict) else {}
            if confirmation.get('confirmed') and str(confirmation.get('reason') or '').strip():
                method_check['confirmation'] = {
                    'confirmed': True,
                    'reason': str(confirmation.get('reason') or '').strip(),
                    'confirmed_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
                }

            molecules_dir = str(reference.get('molecules_dir') or '').strip()
            if molecules_dir and not os.path.isabs(molecules_dir):
                molecules_dir = os.path.join(
                    str(reference.get('root') or os.path.dirname(reference_project_path)),
                    molecules_dir)
            if not molecules_dir:
                parents = [os.path.dirname(path) for path in ref_jobs.values()]
                molecules_dir = os.path.commonpath(parents) if parents else reference.get('root')
            reference_path = os.path.abspath(str(reference_project_path))
            if os.path.isdir(reference_path):
                reference_path = os.path.join(reference_path, 'project.yaml')
            member_inputs = [{
                'role': 'clean_slab',
                'poscar': {'path': slab, 'sha256': member_poscar_hashes[slab]},
                'incar': {'path': member_incar_paths[slab],
                          'sha256': member_incar_records[slab]['sha256'],
                          'source': member_incar_records[slab]['source']},
                'input_bundle': member_input_bundles.get(slab),
            }]
            member_inputs.extend({
                'role': 'config', 'species': source_species[path],
                'poscar': {'path': path, 'sha256': member_poscar_hashes[path]},
                'incar': {'path': member_incar_paths[path],
                          'sha256': member_incar_records[path]['sha256'],
                          'source': member_incar_records[path]['source']},
                'input_bundle': member_input_bundles.get(path),
                'species_evidence': source_species_evidence[path],
            } for path in configs)
            request_inputs = {
                'name': project_name,
                'slab': {'path': slab, 'sha256': member_poscar_hashes[slab]},
                # 代表性旧字段保留；真实逐成员绑定以 members 为准。
                'incar': {'path': member_incar_paths[slab],
                          'sha256': member_incar_records[slab]['sha256']},
                'configs': [
                    {'path': path, 'sha256': member_poscar_hashes[path],
                     'incar_path': member_incar_paths[path],
                     'incar_sha256': member_incar_records[path]['sha256'],
                     'input_bundle': member_input_bundles.get(path),
                     'species': source_species[path],
                     'species_evidence': source_species_evidence[path]}
                    for path in configs
                ],
                'members': member_inputs,
                'reference_project': reference_path,
                'species_refs': refs,
                'species_ref_jobs': ref_jobs,
                'planned_method': method_check['planned'],
                'planned_methods': method_check['planned_members'],
                'repair_decision': method_check.get('repair_decision'),
            }
            request_sha256 = hashlib.sha256(json.dumps(
                request_inputs, ensure_ascii=False, sort_keys=True,
                separators=(',', ':')).encode('utf-8')).hexdigest()
            preparation = {
                'schema': 2, 'request_sha256': request_sha256,
                'inputs': request_inputs,
                'prepared_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
                'method_check': method_check,
            }
            if os.path.exists(target):
                existing = self._load_project_for_path(target)
                old_hash = ((existing or {}).get('preparation') or {}).get('request_sha256')
                if existing is not None and old_hash == request_sha256:
                    members = existing.get('members') or {}
                    job_dirs = [path for path in (
                        [members.get('clean_slab'), members.get('gas_ref')]
                        + list(members.get('configs') or [])) if path]
                    return {'ok': True, 'project_path': os.path.join(target, 'project.yaml'),
                            'job_dirs': job_dirs, 'reference_species': sorted(refs),
                            'advisories': [], 'warnings': ['输入指纹一致，已复用现有项目'],
                            'reused': True, 'preparation': existing.get('preparation'),
                            'method_check': method_check,
                            'needs_method_confirmation': False,
                            'error': None}
                raise FileExistsError(
                    f'目标项目已存在且输入指纹不同，不会覆盖：{target}；'
                    '请更换项目名')
            result = self._adsorption.create_project(
                target, project_name, clean_poscar=slab,
                config_poscars=configs,
                incar_path=(fallback_incar or member_incar_paths[slab]),
                member_incars=member_incar_paths,
                member_source_evidence=member_source_evidence,
                member_input_bundles=member_input_bundles,
                lib_root=(lib_root or None),
                config_species=source_species, species_refs=refs,
                config_species_evidence=source_species_evidence,
                species_ref_jobs=ref_jobs, molecules_dir=molecules_dir,
                reference_project=reference_path, preparation=preparation,
                fail_if_exists=True,
                member_incar_patches=member_incar_patches)
            warnings = []
            for member, _job_dir, item_warnings in (result.get('generated') or []):
                warnings.extend(f'{member}:{warning}' for warning in (item_warnings or []))
            warnings.extend(f'{member}:{message}'
                            for member, message in (result.get('errors') or []))
            advisories = [f'[{priority}·{advisor}] {message}'
                          for priority, advisor, message in (result.get('advisories') or [])]
            job_dirs = [job_dir for _member, job_dir, _warnings
                        in (result.get('generated') or [])]
            build_errors = list(result.get('errors') or [])
            complete = (bool(result.get('ok')) and not build_errors
                        and len(job_dirs) == len(configs) + 1)
            error = None if complete else '整组未完整生成；不会自动提交，请按 warnings 修正后重建项目'
            return {'ok': complete, 'project_path': result.get('project_path'),
                    'job_dirs': job_dirs, 'reference_species': sorted(refs),
                    'reused': False, 'preparation': preparation,
                    'method_check': method_check,
                    'repair_plan': repair_plan,
                    'needs_method_confirmation': False,
                    'advisories': advisories, 'warnings': warnings, 'error': error}
        except Exception as e:                            # noqa: BLE001
            return {**empty, 'error': str(e)}
