"""多项目方法对比、候选评价及批量报告。"""
from __future__ import annotations

import copy
import hashlib
import json
import ntpath
import os
import posixpath
import re
import tempfile
from datetime import datetime, timezone

from .report_contract import _REPORT_KINDS
from .science import _method_bool, _method_integer, _method_number


class Comparison:
    """多项目方法对比、候选评价及批量报告。"""
    _COMPARISON_INPUTS_SCHEMA = 'vcstudio.comparison-inputs/v1'

    @staticmethod
    def _comparison_u_by_element(fingerprint):
        """Map DFT+U vectors onto POTCAR elements without comparing spin.

        Catalyst projects can legitimately contain different metals, so a raw
        LDAUU vector is not a cross-project protocol identifier.  Mapping the
        vector to element names lets :mod:`project.comparison` check only
        elements shared by a pair of projects.
        """
        fp = fingerprint if isinstance(fingerprint, dict) else {}
        potcars = fp.get('potcar_ids') or {}
        elements = [str(element) for element in potcars]
        if not elements:
            return None
        values = fp.get('u_values')
        if not isinstance(values, dict):
            return {element: {'enabled': False} for element in elements}
        enabled = _method_bool(values.get('LDAU'))
        if enabled is False or values.get('LDAU') is False:
            return {element: {'enabled': False} for element in elements}
        if enabled is not True and values.get('LDAU') is not True:
            return None

        def _tokens(key, *, integer=False):
            raw = values.get(key)
            if isinstance(raw, (list, tuple)):
                items = list(raw)
            else:
                items = str(raw or '').replace(',', ' ').split()
            parsed = []
            for item in items:
                number = _method_number(item)
                if number is None or (integer and number != int(number)):
                    return None
                parsed.append(int(number) if integer else round(number, 10))
            return parsed

        orbitals = _tokens('LDAUL', integer=True)
        strengths = _tokens('LDAUU')
        exchanges = _tokens('LDAUJ')
        if (orbitals is None or strengths is None or exchanges is None
                or not (len(orbitals) == len(strengths) == len(exchanges)
                        == len(elements))):
            return None
        ldau_type = _method_integer(values.get('LDAUTYPE'))
        result = {}
        for index, element in enumerate(elements):
            if orbitals[index] < 0:
                result[element] = {'enabled': False}
            else:
                result[element] = {
                    'enabled': True,
                    'type': ldau_type,
                    'l': orbitals[index],
                    'u_eV': strengths[index],
                    'j_eV': exchanges[index],
                }
        return result

    def _comparison_method_evidence(self, project, summary):
        """Build a spin-neutral cross-project protocol from actual job evidence."""
        method = (summary or {}).get('method_consistency') or {}
        if str(method.get('status') or '').lower() != 'verified':
            return {
                'status': 'unverified',
                'fingerprint': '',
                'missing': ['项目内部方法证据尚未 verified'],
            }
        members = (project or {}).get('members') or {}
        configs = [str(path) for path in (members.get('configs') or []) if path]
        selected_names = {
            str(row.get('name') or '')
            for row in self._comparison_model().stable_species_rows(summary)
        }
        representative = next(
            (path for path in configs
             if os.path.basename(os.path.normpath(path)) in selected_names),
            configs[0] if configs else members.get('clean_slab'),
        )
        if not representative:
            return {
                'status': 'unverified',
                'fingerprint': '',
                'missing': ['没有可读取的周期能量操作数'],
            }
        try:
            from vcstudio.project import energy_gate
            manifest = self._manifest.load_manifest(representative)
            record = energy_gate.method_record(
                representative, manifest, '跨项目代表构型')
        except Exception as exc:                         # noqa: BLE001
            return {
                'status': 'unverified',
                'fingerprint': '',
                'missing': [f'实际方法证据读取失败：{exc}'],
            }
        fp = record.get('fingerprint') or {}
        known = record.get('known') or {}
        required = ('functional', 'dispersion', 'encut',
                    'kpoints_scheme', 'potcar_ids')
        missing = [field for field in required if not known.get(field)]
        potcars = dict(fp.get('potcar_ids') or {})
        if not potcars and 'potcar_ids' not in missing:
            missing.append('potcar_ids')
        u_by_element = self._comparison_u_by_element(fp)
        if u_by_element is None:
            missing.append('u_values_by_element')
        protocol = {
            'functional': fp.get('functional'),
            'dispersion': fp.get('dispersion'),
            'encut_eV': _method_number(fp.get('encut')),
            'kpoints_scheme': fp.get('kpoints_scheme'),
            'reference_mode': str((summary or {}).get('reference_mode') or ''),
            'energy_quantity': 'E0',
        }
        if missing:
            return {
                'status': 'unverified',
                'fingerprint': '',
                'protocol': protocol,
                'potcar_ids': potcars,
                'u_by_element': u_by_element or {},
                'source_job': str(representative),
                'missing': list(dict.fromkeys(missing)),
            }
        encoded = json.dumps(
            protocol, ensure_ascii=False, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode('utf-8')
        return {
            'status': 'verified',
            'fingerprint': hashlib.sha256(encoded).hexdigest(),
            'protocol': protocol,
            'potcar_ids': potcars,
            'u_by_element': u_by_element,
            'source_job': str(representative),
            'missing': [],
        }

    @staticmethod
    def _candidate_evaluation_table(
            evaluations, *, title=None, locale='zh-CN', precision=3):
        """Render candidate decisions in the report's selected locale.

        The evaluator deliberately stores auditable machine codes plus Chinese
        operator guidance.  An English report must not merely translate the
        section heading while leaking that operator guidance into its body, so
        this projection is rebuilt from the locale-neutral decision fields.
        """
        english = str(locale or '').strip() == 'en-US'
        precision = max(2, min(8, int(precision)))
        rows = []
        for evaluation in evaluations or []:
            candidate = evaluation.get('candidate') or {}
            decision = evaluation.get('decision') or {}
            evidence = evaluation.get('evidence') or {}
            profile = evaluation.get('profile') or {}
            thermo = evaluation.get('thermodynamics') or {}
            if english:
                summary = (
                    f"Priority: {decision.get('priority') or 'hold_for_evidence'}; "
                    f"profile verdict: {decision.get('profile_verdict') or 'unknown'}; "
                    f"data quality: {decision.get('data_quality') or 'unknown'}."
                )
            else:
                summary = decision.get('summary_zh') or '证据不足'
            rows.append([
                candidate.get('name') or ('Project' if english else '项目'),
                decision.get('priority') or 'hold_for_evidence',
                summary,
                (profile.get('short_chain_risk') or {}).get('status') or 'unknown',
                evidence.get('claim_ceiling') or 'electronic_adsorption_screen',
                ('—' if thermo.get('u_l_V') is None
                 else f'{thermo.get("u_l_V"):.{precision}f}'),
                ('—' if thermo.get('eta_V') is None
                 else f'{thermo.get("eta_V"):.{precision}f}'),
            ])
        if english:
            resolved_title = title or 'Candidate follow-up priority'
            columns = [
                'Catalyst', 'Recommendation', 'Assessment', 'Short-chain risk',
                'Claim ceiling', 'U_L / V', 'eta / V',
            ]
            caption = (
                'advance prioritizes free-energy, solvation, and key-barrier '
                'calculations; hold_for_evidence requires the stated evidence '
                'gaps to be closed first. Adsorption energy alone is not activity.'
            )
        else:
            resolved_title = title or '候选材料后续计算优先级'
            columns = [
                '催化剂', '建议', '评价结论', '短链风险',
                '结论上限', 'U_L / V', 'η / V',
            ]
            caption = (
                'advance 表示建议优先进入自由能、溶剂化与关键 NEB；'
                'hold_for_evidence 表示先补齐方法或物种证据。电子吸附能不直接等同于活性。')
        return {
            'title': resolved_title,
            'columns': columns,
            'rows': rows,
            'caption': caption,
        } if rows else None

    @staticmethod
    def _recommendation_blocks(evaluations, *, locale='zh-CN'):
        english = str(locale or '').strip() == 'en-US'
        english_guidance = {
            'RECONCILE_METHOD_CONFLICTS': (
                'Reconcile method conflicts',
                'Known method conflicts invalidate direct subtraction of total energies.'),
            'AUDIT_METHOD_PROVENANCE': (
                'Audit method provenance',
                'Complete method fingerprints and comparability evidence before ranking.'),
            'CALC_VALID_ADSORBATE_REFERENCE': (
                'Calculate a valid adsorbate reference',
                'A verified reference energy is required for the declared adsorption-energy formula.'),
            'RESOLVE_ADSORPTION_ENERGIES': (
                'Resolve adsorption-energy inputs',
                'At least one numeric and method-compatible adsorption energy is required.'),
            'CALC_MISSING_LIS_SPECIES': (
                'Calculate missing Li-S species',
                'Sequence coverage is required to assess anchoring and terminal-product risk.'),
            'SAMPLE_MORE_CONFIGURATIONS': (
                'Sample more configurations',
                'One geometry cannot establish the global minimum adsorption state.'),
            'VERIFY_ADSORPTION_GEOMETRY': (
                'Verify adsorption geometries',
                'Check adsorbate integrity and surface reconstruction before comparing minima.'),
            'CALC_ZPE_ENTROPY': (
                'Calculate ZPE and entropy corrections',
                'Electronic adsorption energy does not replace adsorption or reaction free energy.'),
            'CALC_SOLVATION_LONG_CHAIN': (
                'Calculate consistent solvation corrections',
                'Vacuum adsorption energies may misrepresent long-chain anchoring in electrolyte.'),
            'BUILD_BALANCED_FREE_ENERGY_PATH': (
                'Build a balanced free-energy pathway',
                'Adsorption energies of different Li2Sx species are not adjacent reaction steps.'),
            'AUDIT_FREE_ENERGY_METRICS': (
                'Audit free-energy metrics',
                'Inconsistent potential identities cannot support activity ranking.'),
            'NEB_LI2S_CHARGE_DECOMPOSITION': (
                'Calculate the Li2S charge-decomposition barrier',
                'Strong short-chain binding may create a terminal-product trap.'),
            'NEB_DISCHARGE_KEY_STEPS': (
                'Calculate key discharge barriers',
                'Adsorption energy is thermodynamic evidence and cannot replace kinetics.'),
            'ADD_DAC_BASELINES': (
                'Add DAC baseline calculations',
                'Bare-slab and corresponding SAC baselines are required to test dual-site synergy.'),
        }
        blocks, seen = [], set()
        for evaluation in evaluations or []:
            candidate = ((evaluation.get('candidate') or {}).get('name')
                         or ('Project' if english else '项目'))
            for item in evaluation.get('recommendations') or []:
                code = str(item.get('code') or '')
                key = (candidate, code)
                if key in seen:
                    continue
                seen.add(key)
                separator = ', ' if english else '、'
                targets = separator.join(
                    str(value) for value in item.get('targets') or [])
                if english:
                    action, reason = english_guidance.get(code, (
                        code.replace('_', ' ').title() or 'Complete evidence action',
                        'Complete this evidence action before making stronger claims.',
                    ))
                    suffix = f' Targets: {targets}.' if targets else ''
                    title = f'{item.get("priority") or "P2"} · {candidate} · {action}'
                    text = f'{reason}{suffix}'
                else:
                    suffix = f'；目标：{targets}' if targets else ''
                    title = (
                        f'{item.get("priority") or "P2"} · {candidate} · '
                        f'{item.get("action_zh") or code}'
                    )
                    text = f'{item.get("reason") or ""}{suffix}'
                blocks.append({
                    'title': title,
                    'text': text,
                })
        return blocks

    @staticmethod
    def _portable_locator_parts(value):
        """Parse a locator lexically, independent from this process's host OS.

        Report contracts may be replayed or validated on a host other than the
        one which first wrote their private locators.  ``os.path`` therefore
        cannot decide whether a value is Windows, UNC, or POSIX: on Linux, for
        example, ``D:\\jobs\\config`` is one ordinary filename.  This helper
        intentionally does no expansion, realpath lookup, or filesystem access.
        It merely normalizes explicit separators and returns an anchor plus the
        path components below it.
        """
        raw = str(value or '').strip()
        if not raw:
            return '', '', ()

        # A drive prefix, a backslash-rooted locator, and //host/share all use
        # Windows rules even if the current process is running on POSIX.
        windows_style = bool(re.match(r'^[A-Za-z]:', raw)) or raw.startswith(
            ('\\\\', '\\', '//'))
        if windows_style:
            normalized = ntpath.normpath(raw.replace('/', '\\'))
            drive, tail = ntpath.splitdrive(normalized)
            if drive.startswith(('\\\\', '//')):
                unc_drive = drive.replace('/', '\\').casefold()
                anchor = f'unc:{unc_drive}'
            elif drive:
                anchor = f'drive:{drive.casefold()}'
            elif ntpath.isabs(normalized):
                # A locator rooted on the current Windows drive has no public
                # drive letter, but remains a distinct lexical namespace.
                anchor = 'windows-root'
            else:
                anchor = ''
            parts = tuple(
                part for part in tail.replace('\\', '/').split('/')
                if part and part != '.')
            return 'windows', anchor, parts

        normalized = posixpath.normpath(raw.replace('\\', '/'))
        anchor = 'posix-root' if normalized.startswith('/') else ''
        parts = tuple(
            part for part in normalized.split('/') if part and part != '.')
        return 'posix', anchor, parts

    @classmethod
    def _portable_relative_locator(cls, job_dir, project_root):
        """Return a safe lexical member-relative locator, or ``None``.

        Relative output is allowed only where both locators have the same
        lexical namespace and the member is demonstrably below the project
        root.  Different drives, UNC shares, absolute-vs-relative locators,
        and sibling paths deliberately fall back to a basename-plus-index ID.
        """
        job_style, job_anchor, job_parts = cls._portable_locator_parts(job_dir)
        root_style, root_anchor, root_parts = cls._portable_locator_parts(
            project_root)
        if (not job_parts or job_style != root_style
                or job_anchor != root_anchor or len(job_parts) <= len(root_parts)):
            return None

        # Windows paths are case-insensitive regardless of the CI host.  POSIX
        # paths remain case-sensitive so two scientific member names are not
        # silently collapsed merely because tests execute on Windows.
        if job_style == 'windows':
            same_root = tuple(part.casefold() for part in job_parts[:len(root_parts)]) == (
                tuple(part.casefold() for part in root_parts))
        else:
            same_root = job_parts[:len(root_parts)] == root_parts
        if not same_root:
            return None

        relative_parts = job_parts[len(root_parts):]
        if not relative_parts or any(part == '..' for part in relative_parts):
            return None
        if job_style == 'windows':
            relative_parts = tuple(part.casefold() for part in relative_parts)
        return '/'.join(relative_parts)

    @classmethod
    def _portable_member_id(cls, job_dir, project_root, index, manifest=None):
        """Return a path-free logical member ID for report contracts.

        Stable opaque manifest identities take precedence.  Without one, use a
        lexical relative locator only when it is safe across Windows, POSIX, and
        UNC syntax; otherwise use a basename plus the caller's deterministic
        member index.  Neither branch resolves a browser-facing locator.
        """
        manifest = manifest if isinstance(manifest, dict) else {}
        job_uuid = str(manifest.get('job_uuid') or '').strip()
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', job_uuid):
            return job_uuid

        relative = cls._portable_relative_locator(job_dir, project_root)
        if relative:
            return relative

        style, _anchor, parts = cls._portable_locator_parts(job_dir)
        base = parts[-1] if parts else 'member'
        if style == 'windows':
            base = base.casefold()
        # A bare drive name is an absolute-locator fragment, not a useful
        # logical basename.  Avoid ever returning it as a public member ID.
        if re.fullmatch(r'[A-Za-z]:', base):
            base = 'member'
        return f'{base}:{index}'

    @classmethod
    def _semantic_without_locators(cls, value):
        """Remove navigation-only paths from a scientific fingerprint payload."""
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                lowered = str(key).lower()
                if (lowered in {'path', 'root', 'dir', 'directory', 'locator',
                                'source_job', 'display_name'}
                        or lowered.endswith(('_path', '_dir', '_locator'))):
                    continue
                result[str(key)] = cls._semantic_without_locators(item)
            return result
        if isinstance(value, (list, tuple)):
            return [cls._semantic_without_locators(item) for item in value]
        return value

    def _comparison_items(self, paths, preset_key=None):
        items = []
        for raw_path in paths or []:
            path = str(raw_path or '').strip()
            proj = self._load_project_for_path(path)
            if proj is None:
                items.append({'path': path, 'project': None})
                continue
            summary = dict(self._adsorption.delta_e_rows(proj) or {})
            explicit_fingerprint = (
                summary.get('comparison_method_fingerprint')
                or proj.get('comparison_method_fingerprint')
            )
            if not explicit_fingerprint:
                method_evidence = self._comparison_method_evidence(proj, summary)
                summary['comparison_method_evidence'] = method_evidence
                if method_evidence.get('fingerprint'):
                    summary['comparison_method_fingerprint'] = (
                        method_evidence['fingerprint'])
            if preset_key:
                fed, reason, _title = self._proj_fed_preset(proj, summary, preset_key)
            else:
                fed, reason = self._proj_fed(proj, summary)
            items.append({
                'path': path, 'project': proj, 'summary': summary,
                'fed': fed, 'fed_reason': reason,
            })
        return items

    def _comparison_snapshot_for_paths(self, paths, preset_key=None, *, bind_inputs=True):
        """Resolve one ordered comparison set and bind every row to opaque IDs."""
        normalized_paths = [str(path or '').strip() for path in (paths or [])]
        if (len(normalized_paths) < 2 or any(not path for path in normalized_paths)
                or len({self._analysis_workbench_path_key(path)
                        for path in normalized_paths}) != len(normalized_paths)):
            raise ValueError('批次报告至少需要选择 2 个不同项目')
        items = self._comparison_items(normalized_paths, preset_key)
        if len(items) != len(normalized_paths):
            raise RuntimeError('比较项目解析数量与请求不一致')
        id_by_path = {}
        id_by_uuid = {}
        project_ids = []
        for path, item in zip(normalized_paths, items):
            project = item.get('project') if isinstance(item, dict) else None
            if not isinstance(project, dict):
                raise ValueError('比较项目不存在或 project.yaml 已移动')
            project_id = self._workspace_project_id(path, project)
            if project_id in project_ids:
                raise ValueError(f'比较项目 opaque 身份重复：{project_id}')
            project_ids.append(project_id)
            item['project_id'] = project_id
            id_by_path[self._analysis_workbench_path_key(path)] = project_id
            raw_uuid = str(project.get('project_uuid') or '').strip()
            if raw_uuid:
                id_by_uuid[raw_uuid] = project_id
        snapshot = self._comparison_model().build_comparison_snapshot(
            items, preset_key=preset_key)
        projects = snapshot.get('projects') or []
        if len(projects) != len(items):
            raise RuntimeError('比较快照项目数量与冻结请求不一致')
        resolved_ids = []
        for project in projects:
            if not isinstance(project, dict):
                raise RuntimeError('比较快照包含无效项目记录')
            raw_path = str(project.get('path') or '')
            project_id = (id_by_path.get(self._analysis_workbench_path_key(raw_path))
                          if raw_path else None)
            if not project_id:
                project_id = id_by_uuid.get(str(project.get('project_uuid') or ''))
            if not project_id or project_id in resolved_ids:
                raise RuntimeError('比较快照无法确定绑定 opaque project_id')
            project['project_id'] = project_id
            resolved_ids.append(project_id)
        if set(resolved_ids) != set(project_ids):
            raise RuntimeError('比较快照项目身份与冻结请求不一致')
        if bind_inputs:
            snapshot['comparison_inputs'] = self._comparison_report_inputs(items, preset_key)
        return items, snapshot, project_ids

    def _comparison_report_inputs(self, items, preset_key):
        """Preserve each participant's scientific evidence beyond the displayed minima."""
        from vcstudio.project.report_contracts import ReportSpec, sha256_json

        bindings = []
        for item in items:
            project = item['project']
            project_id = item['project_id']
            summary = item['summary']
            if (project.get('members') or {}).get('configs'):
                # Comparisons have no per-project member filter. Reuse the
                # workbench's unique job resolution and include failed members.
                # The actual pathway (possibly a different preset) is already
                # calculated by _comparison_items and must not be recomputed here.
                spec = ReportSpec(scope={
                    'kind': 'project', 'project_ids': [project_id], 'include_failed': True,
                })
                summary = self._report_workbench_scope_summary(
                    {'project': project, 'project_id': project_id}, summary, spec)
            fed = item.get('fed') or {}
            if preset_key:
                # A non-Li-S preset has its own selected species and electrode.
                pathway = self._semantic_without_locators({
                    key: fed[key] for key in (
                        'steps', 'per_electron', 'mu_e', 'thermo_meta',
                        'thermo_correction_fingerprint') if key in fed
                })
            else:
                pathway = self._report_path_evidence(fed, requested=True)
            bindings.append({
                'project_id': project_id,
                'adsorption_sha256': self._report_scientific_fingerprint(project, summary),
                'path_sha256': sha256_json(pathway),
            })
        return {'schema': self._COMPARISON_INPUTS_SCHEMA, 'projects': bindings}

    def proj_compare_preview(self, project_ids, preset_key=None):
        try:
            records = self._resolve_project_ids(project_ids, min_count=2)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                projects=[], comparison_gate={}, can_plot=False,
                can_final_report=False)
        result = self._call_with_project_bindings(
            records,
            lambda: self._proj_compare_preview_for_paths(
                [record['path'] for record in records], preset_key=preset_key),
            failure={
                'projects': [], 'comparison_gate': {}, 'can_plot': False,
                'can_final_report': False,
            })
        return self._project_locator_projection(result, records)

    def _proj_compare_preview_for_paths(self, paths, preset_key=None):
        """Preview every selected project, including moved/blocked selections."""
        try:
            snapshot = self._comparison_model().build_comparison_snapshot(
                self._comparison_items(paths, preset_key), preset_key=preset_key)
            return {'ok': True, **snapshot, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'projects': [], 'comparison_gate': {},
                    'can_plot': False, 'can_final_report': False, 'error': str(e)}

    def proj_evaluate_candidate(self, project_id, options=None):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(evaluation=None)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._proj_evaluate_candidate_for_path(
                record['path'], options),
            failure={'evaluation': None})
        return self._project_public_result(result)

    def _proj_evaluate_candidate_for_path(self, path, options=None):
        """Return deterministic, auditable follow-up priority for one project."""
        try:
            proj = self._load_project_for_path((path or '').strip())
            if proj is None:
                return {'ok': False, 'evaluation': None,
                        'error': '项目不存在或 project.yaml 已被移动'}
            summary = self._adsorption.delta_e_rows(proj)
            fed, _reason = self._proj_fed(proj, summary)
            evaluation = self._candidate_eval().evaluate_candidate(
                summary, project=proj, fed=fed, options=options)
            return {'ok': True, 'evaluation': evaluation, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'evaluation': None, 'error': str(e)}

    def _comparison_figures(self, snapshot, out_dir):
        nc = self._nc()
        os.makedirs(out_dir, exist_ok=True)
        figures, files, skipped = [], [], []
        matrix = snapshot.get('adsorption_matrix') or {}
        if matrix.get('rows') and matrix.get('cols'):
            heat_files = nc.heatmap_matrix(
                matrix, os.path.join(out_dir, 'adsorption_comparison.png'),
                cbar_label=r'$E_\mathrm{ads}$ (eV)',
                title='Most-stable adsorption configurations',
                cmap='cividis_r',
                formats=('png', 'pdf'))
            files.extend(heat_files)
            figures.append({
                'path': heat_files[0],
                'title': '多催化剂最稳构型吸附能矩阵',
                'caption': ('仅比较同一规范物种，'
                            '空白表示该项目没有可审计数值。'),
            })
        ladder = snapshot.get('ladder') or {}
        if snapshot.get('can_plot') and ladder.get('paths'):
            ladder_files = nc.free_energy_ladder(
                ladder['paths'], os.path.join(out_dir, 'free_energy_comparison.png'),
                step_labels=ladder.get('step_labels'), show_ul=True, mark_pds=False,
                title='Multi-catalyst free-energy pathways',
                formats=('png', 'pdf'))
            files.extend(ladder_files)
            figures.append({
                'path': ladder_files[0],
                'title': '多催化剂自由能台阶叠加比较',
                'caption': ('图中项目使用相同步骤顺序'
                            '与能量修正口径；U_L 采用各项目自由能模块的权威值。'),
            })
        else:
            skipped.append({
                'kind': 'ladder',
                'reason': '；'.join((snapshot.get('comparison_gate') or {}).get('blocking') or
                                    (snapshot.get('comparison_gate') or {}).get('warnings') or
                                    ['没有至少两组可比自由能路径']),
            })
        return figures, files, skipped

    def _comparison_report_scientific_payload(self, snapshot, preset_key=None):
        """Return the path-free projection shared by build, CAS and marker replay."""
        logical_projects = []
        for index, project in enumerate(snapshot.get('projects') or [], 1):
            stable_name = project.get('name') or f'project-{index}'
            logical_projects.append({
                'project_id': (project.get('project_id')
                               or project.get('project_uuid') or stable_name
                               or f'project-{index}'),
                'name': stable_name,
                'status': project.get('status'),
                'block_reasons': project.get('block_reasons') or [],
                'warnings': project.get('warnings') or [],
                'method_status': project.get('method_status'),
                'method_signature': project.get('method_signature'),
                'method_evidence': self._semantic_without_locators(
                    project.get('method_evidence') or {}),
                'species': project.get('species') or [],
                'ladder': project.get('ladder') or {},
            })
        return self._json_safe_report_result({
            'schema': snapshot.get('schema'),
            'preset_key': preset_key or '',
            **({'comparison_inputs': snapshot['comparison_inputs']}
               if 'comparison_inputs' in snapshot else {}),
            'ranking_deadband_eV': snapshot.get('ranking_deadband_eV'),
            'projects': logical_projects,
            'comparison_gate': snapshot.get('comparison_gate') or {},
            'adsorption_matrix': snapshot.get('adsorption_matrix') or {},
            'ladder': snapshot.get('ladder') or {},
        })

    def _comparison_report_contracts(self, snapshot, *, formats, requested_kind,
                                     report_kind, preset_key=None,
                                     report_model_sha256):
        """Build the same versioned contract chain for a comparison report."""
        from vcstudio.project.report_contracts import (
            ClaimRecord,
            ReportSnapshot,
            ReportSpec,
            ValidationCheck,
            ValidationResult,
            sha256_json,
            validate_bindings,
        )

        generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        scientific_payload = self._comparison_report_scientific_payload(
            snapshot, preset_key)
        project_ids = [
            str(item.get('project_id') or '')
            for item in scientific_payload.get('projects') or []]
        if (len(project_ids) < 2 or any(not item for item in project_ids)
                or len(project_ids) != len(set(project_ids))):
            raise ValueError('比较报告必须绑定至少两个不同的 opaque project_id')
        scientific_fingerprint = sha256_json(scientific_payload)
        spec = ReportSpec(
            preset_id='multi-catalyst-comparison',
            requested_kind=requested_kind,
            audience='researcher',
            locale='zh-CN',
            formats=tuple(formats),
            scope={
                'kind': 'comparison',
                'project_ids': project_ids,
                'job_ids': [],
            },
            policy_refs=({
                'id': 'multi-project-comparison-gate',
                'version': '1',
            },),
            options={
                'preset_key': preset_key or '',
                **({'inputs_schema': self._COMPARISON_INPUTS_SCHEMA}
                   if 'comparison_inputs' in snapshot else {}),
            },
            created_at_utc=generated_at,
        )
        report_snapshot = ReportSnapshot(
            spec_sha256=spec.semantic_sha256,
            input_fingerprint=scientific_fingerprint,
            created_at_utc=generated_at,
            resolved_scope={'project_ids': project_ids, 'job_ids': []},
            payload=scientific_payload,
            evidence={'comparison_gate': snapshot.get('comparison_gate') or {}},
        )
        can_final = bool(snapshot.get('can_final_report'))
        gate = snapshot.get('comparison_gate') or {}
        gate_reason = '；'.join(gate.get('blocking') or gate.get('warnings') or [])
        gate_check = ValidationCheck(
            id='multi-project-comparison-gate',
            status='pass' if can_final else 'fail',
            severity='blocking',
            required=True,
            message=('项目数据、方法与自由能路径满足定量比较门槛。'
                     if can_final else gate_reason or '跨项目比较门禁未通过'),
            evidence_refs=('snapshot:evidence/comparison_gate',),
            remediation=(None if can_final else
                         '补齐项目内参考态、方法证据和同口径自由能路径后重试。'),
        )
        qualification = ('thermodynamic_path_verified'
                         if report_kind == 'final' else 'diagnostic')
        claim = ClaimRecord(
            id='claim.comparison.delivery',
            text=('所选项目满足声明的跨项目定量比较门槛。'
                  if report_kind == 'final' else
                  '当前比较仅用于诊断缺项，不支持定量排序结论。'),
            qualification=qualification,
            status='supported' if report_kind == 'final' else 'limited',
            evidence_refs=('check:multi-project-comparison-gate',),
        )
        validation = ValidationResult(
            spec_sha256=spec.semantic_sha256,
            snapshot_sha256=report_snapshot.semantic_sha256,
            validated_at_utc=generated_at,
            validator={'id': 'multi-project-comparison-gate', 'version': '1'},
            status='passed' if can_final else 'blocked',
            effective_kind=report_kind,
            final_allowed=bool(report_kind == 'final' and can_final),
            scientific_qualification=qualification,
            claim_ceiling='cross_project_thermodynamic_screen',
            report_model_sha256=report_model_sha256,
            checks=(gate_check,),
            claims=(claim,),
        )
        validate_bindings(spec, report_snapshot, validation)
        return {
            'report_id': f'comparison-{scientific_fingerprint[:16]}-{report_kind}',
            'input_fingerprint': scientific_fingerprint,
            'scientific_qualification': qualification,
            'claim_ceiling': validation.claim_ceiling,
            'preset_id': spec.preset_id,
            'report_spec': spec.to_dict(),
            'report_snapshot': report_snapshot.to_dict(),
            'validation': validation.to_dict(),
            'claims': [item.to_dict() for item in validation.claims],
            'contract_refs': {
                'spec': {'schema': spec.schema, 'sha256': spec.semantic_sha256},
                'snapshot': {
                    'schema': report_snapshot.schema,
                    'sha256': report_snapshot.semantic_sha256,
                    'input_fingerprint': scientific_fingerprint,
                },
                'validation': {
                    'schema': validation.schema,
                    'sha256': validation.semantic_sha256,
                    'status': validation.status,
                    'final_allowed': validation.final_allowed,
                    'report_model_sha256': validation.report_model_sha256,
                },
            },
        }

    def _comparison_report_build(self, paths, preset_key, wanted, requested,
                                 work_dir):
        """Freeze a comparison model for the shared ReportService lifecycle."""
        items, snapshot, project_ids = self._comparison_snapshot_for_paths(
            paths, preset_key)
        figures, figure_files, skipped = self._comparison_figures(
            snapshot, os.path.join(str(work_dir), 'comparison_figures'))
        evaluations = []
        item_by_path = {
            self._analysis_workbench_path_key(item.get('path')): item
            for item in items if isinstance(item, dict) and item.get('path')}
        for project in snapshot.get('projects') or []:
            raw_path = str(project.get('path') or '')
            source = item_by_path.get(self._analysis_workbench_path_key(raw_path))
            if not source or not source.get('project'):
                continue
            evaluations.append(self._candidate_eval().evaluate_candidate(
                source.get('summary') or {}, project=source['project'],
                fed=source.get('fed')))
        matrix = snapshot.get('adsorption_matrix') or {}
        comparison_rows = [
            [name, *[('—' if value is None else f'{value:.3f}')
                     for value in values]]
            for name, values in zip(
                matrix.get('rows') or [], matrix.get('values') or [])
        ]
        gate = snapshot.get('comparison_gate') or {}
        eligible = bool(snapshot.get('can_final_report'))
        gate_reason = '；'.join(
            gate.get('blocking') or gate.get('warnings') or [])
        report_kind = ('final' if requested == 'final' and eligible else
                       'draft' if requested == 'draft' else 'diagnostic')
        qualification = ('thermodynamic_path_verified'
                         if report_kind == 'final' else 'diagnostic')
        model = {
            'schema': 'vcstudio.research-report/v1',
            'locale': 'zh-CN',
            'title': '多催化剂吸附能与自由能路径比较',
            'subtitle': (
                '批次比较研究报告' if report_kind == 'final' else
                '批次比较草稿：内容与证据仍可继续编辑'
                if report_kind == 'draft' else
                '诊断型批次报告：方法或路径证据尚未完全可比'),
            'kicker': 'VASP CATALYST STUDIO · COMPARATIVE STUDY',
            'report_kind': report_kind,
            'scientific_qualification': qualification,
            'claim_ceiling': 'cross_project_thermodynamic_screen',
            'metadata': {
                '已选项目': snapshot.get('selected_count'),
                '可评价项目': snapshot.get('ready_count'),
                '同图台阶项目': snapshot.get('ladder_ready_count'),
                '比较门禁': gate.get('status'),
                '反应预设': preset_key or 'Li-S discharge',
                '数据指纹': snapshot.get('data_fingerprint'),
            },
            'executive_summary': (
                f'本批次选择 {snapshot.get("selected_count")} 个催化剂项目，'
                f'{snapshot.get("ready_count")} 个具有可审计吸附能；'
                f'比较门禁状态为 {gate.get("status")}。'
                + ('当前可生成同轴自由能台阶比较。' if snapshot.get('can_plot')
                   else '当前不强行叠加不可比的自由能路径。')),
            'key_findings': [
                (evaluation.get('decision') or {}).get('summary_zh') or
                f'{(evaluation.get("candidate") or {}).get("name") or "项目"}：证据不足'
                for evaluation in evaluations
            ],
            'candidate_evaluations': self._candidate_evaluation_table(
                evaluations, title='候选材料后续计算优先级'),
            'comparison_table': {
                'title': '多催化剂最稳构型吸附能比较',
                'columns': ['催化剂', *(matrix.get('cols') or [])],
                'rows': comparison_rows,
                'caption': ('每个物种采用项目内最低 E_ads 构型；0.15 eV 内的构型'
                            '作为近简并候选保留。不同 Li2Sx 不能依次相减代替反应自由能。'),
            },
            'figures': figures,
            'methods': [
                '各项目先按规范物种分组并选取最稳构型，再进行横向比较。',
                '台阶图仅叠加步骤标签、顺序和能量修正口径一致的自由能路径。',
                '项目间自旋初态可不同；是否可比较由实际能量操作数和方法证据决定。',
            ],
            'limitations': [
                *gate.get('blocking', []), *gate.get('warnings', []),
                *[f'{item.get("display_name")}: {reason}'
                  for item in snapshot.get('projects') or []
                  for reason in item.get('block_reasons') or []],
                *[f'{item.get("display_name")}: {warning}'
                  for item in snapshot.get('projects') or []
                  for warning in item.get('warnings') or []],
                *[f'图表未生成（{item.get("kind") or "unknown"}）：'
                  f'{item.get("reason") or "原因未记录"}' for item in skipped],
            ],
            'recommendations': self._recommendation_blocks(evaluations),
        }
        content_hasher = getattr(self._paper(), 'report_content_sha256', None)
        if not callable(content_hasher):
            from vcstudio.project.paper_report import report_content_sha256

            content_hasher = report_content_sha256
        report_model_sha256 = str(content_hasher(model)).lower()
        contracts = self._comparison_report_contracts(
            snapshot, formats=wanted, requested_kind=requested,
            report_kind=report_kind, preset_key=preset_key,
            report_model_sha256=report_model_sha256)
        scope_ids = list((contracts.get('report_spec') or {}).get(
            'scope', {}).get('project_ids') or [])
        if scope_ids != project_ids:
            raise RuntimeError('比较报告 contract scope 与冻结项目身份不一致')
        model.update(self._json_safe_report_result(contracts))
        anchor = self._report_workbench_project_context(str(paths[0]))
        return {
            'build_kind': 'comparison',
            'project': anchor['project'],
            'project_path': anchor['project_path'],
            'project_root': anchor['project_root'],
            'project_id': anchor['project_id'],
            'report_spec': contracts['report_spec'],
            'requested_kind': requested,
            'report_kind': report_kind,
            'eligible_final': eligible,
            'gate_reason': gate_reason,
            'fed_reason': '',
            'input_fingerprint': contracts['input_fingerprint'],
            'scientific_fingerprint': contracts['input_fingerprint'],
            'report_model_sha256': report_model_sha256,
            'contracts': contracts,
            'model': model,
            'figure_dir': os.path.join(str(work_dir), 'comparison_figures'),
            'figure_files': figure_files,
            'default_stem': '多催化剂_批次比较报告',
            'comparison_snapshot': snapshot,
            'comparison_project_ids': project_ids,
            'comparison_paths': [str(item) for item in paths],
            'comparison_items': items,
            'comparison_skipped': skipped,
            'qualification': qualification,
            'preset_key': preset_key,
        }

    def _comparison_report_publish_via_service(
            self, paths, out_dir, *, preset_key, wanted, requested):
        """Register a server-built comparison preview, then use ReportService."""
        import shutil
        import uuid

        from vcstudio.project.report_service import (
            PREVIEW_TOKEN_SCHEMA,
            _lineage_id,
            _PreviewRecord,
        )

        service = self._reports()
        service._cleanup_expired()
        temp_root = tempfile.mkdtemp(
            prefix='vcstudio-comparison-preview-', dir=service._temp_root)
        try:
            build = self._comparison_report_build(
                paths, preset_key, wanted, requested, temp_root)
            report_id = _lineage_id(
                build['project_id'], build['contracts']['report_spec'])
            base_revision, base_manifest = service._history_base(
                build['project_root'], build['project_id'], report_id, context=build)
            refs = build['contracts'].get('contract_refs') or {}
            preview_id = uuid.uuid4().hex + uuid.uuid4().hex
            token = {
                'schema': PREVIEW_TOKEN_SCHEMA,
                'preview_id': preview_id,
                'project_id': build['project_id'],
                'spec_sha256': str((refs.get('spec') or {}).get('sha256') or ''),
                'snapshot_sha256': str(
                    (refs.get('snapshot') or {}).get('sha256') or ''),
                'validation_sha256': str(
                    (refs.get('validation') or {}).get('sha256') or ''),
                'report_model_sha256': build['report_model_sha256'],
                'base_revision': base_revision,
                'base_manifest_sha256': base_manifest,
            }
            for field in ('spec_sha256', 'snapshot_sha256',
                          'validation_sha256', 'report_model_sha256'):
                if not re.fullmatch(r'[0-9a-f]{64}', str(token.get(field) or '')):
                    raise RuntimeError(f'比较报告冻结预览缺少有效 {field}')
            now = float(service._clock())
            record = _PreviewRecord(
                preview_id=preview_id,
                operation_id='comparison-' + uuid.uuid4().hex,
                project_id=build['project_id'],
                project_path=build['project_path'],
                project_root=build['project_root'],
                report_id=report_id,
                created_at_utc=datetime.now(timezone.utc).replace(
                    microsecond=0).isoformat(),
                created_at=now,
                expires_at=now + service._ttl,
                base_revision=base_revision,
                base_manifest_sha256=base_manifest,
                build=build,
                token=token,
                temp_root=temp_root,
            )
            service._register_preview(record)
        except Exception:
            shutil.rmtree(temp_root, ignore_errors=True)
            raise
        result = service.publish(
            build['project_path'], out_dir, preview_id, token,
            stem=build['default_stem'], public=False, record_artifact=True)
        return result, build

    def _proj_batch_report_revisioned_impl(
            self, paths, out_dir, preset_key=None, formats=None,
            include_individual=True, final=True, requested_kind=None):
        """Publish comparison and child reports through revisioned services."""
        report_kind = None
        qualification = None
        gate_reason = ''
        eligible = None
        requested = None
        target = None
        individual = []
        try:
            wanted = self._normalize_report_formats(formats)
            requested = (('final' if bool(final) else 'diagnostic')
                         if requested_kind is None else
                         str(requested_kind or '').strip().lower())
            if requested not in _REPORT_KINDS:
                raise ValueError('requested_kind 必须为 final、diagnostic 或 draft')
            if not str(out_dir or '').strip():
                return self._report_failure_envelope('未指定批次报告目录')
            target = os.path.abspath(os.path.normpath(str(out_dir).strip()))
            if include_individual:
                used_stems = set()
                for index, source in enumerate(
                        self._comparison_items(list(paths or []), preset_key)):
                    project = source.get('project')
                    if project is None:
                        continue
                    base = self._safe_report_stem(
                        f'{project.get("name") or "project"}_吸附能评估报告')
                    stem = base
                    serial = 2
                    while stem in used_stems:
                        stem = f'{base}_{serial}'
                        serial += 1
                    used_stems.add(stem)
                    child = self._proj_report_bundle_for_path(
                        source['path'], target, wanted, final=final, stem=stem,
                        requested_kind=requested)
                    individual.append({
                        'path': source['path'],
                        'name': project.get('name') or f'项目{index + 1}',
                        'kind': child.get('kind'),
                        'files': child.get('files') or {},
                        'revision': child.get('revision') or {},
                        'marker': child.get('marker'),
                        'ok': bool(child.get('ok')),
                        'error': child.get('error'),
                    })
            comparison_result, build = self._comparison_report_publish_via_service(
                list(paths or []), target, preset_key=preset_key,
                wanted=wanted, requested=requested)
            report_kind = build['report_kind']
            qualification = build['qualification']
            gate_reason = build['gate_reason']
            eligible = build['eligible_final']
            snapshot = build['comparison_snapshot']
            gate = snapshot.get('comparison_gate') or {}
            if comparison_result.get('ok') is not True:
                failed = copy.deepcopy(comparison_result)
                failed.update({
                    'ok': False,
                    'artifact_status': (
                        'partial_success' if any(
                            item.get('ok') is True for item in individual)
                        else 'failed'),
                    'requested_kind': requested,
                    'gate_reason': gate_reason,
                    'files': {
                        'comparison': {},
                        'individual': individual,
                    },
                    'figures': comparison_result.get('assets') or [],
                    'skipped': build['comparison_skipped'],
                    'blocked': gate.get('blocking') or [],
                    'warnings': gate.get('warnings') or [],
                    'snapshot': snapshot,
                    'out_dir': target,
                })
                return failed

            return {
                'ok': True,
                'kind': report_kind,
                'artifact_status': str(
                    comparison_result.get('artifact_status') or 'complete'),
                'scientific_status': report_kind,
                'scientific_qualification': qualification,
                'gate_reason': gate_reason,
                'publication_gate_status': (
                    'eligible' if eligible else 'blocked'),
                'desired_report_kind': ('final' if eligible else 'diagnostic'),
                'marker': comparison_result.get('marker'),
                'revision': comparison_result.get('revision') or {},
                'manifest': comparison_result.get('manifest'),
                'requested_kind': requested,
                'files': {
                    'comparison': comparison_result.get('files') or {},
                    'individual': individual,
                },
                'figures': (comparison_result.get('assets')
                            or build['figure_files']),
                'skipped': build['comparison_skipped'],
                'blocked': gate.get('blocking') or [],
                'warnings': gate.get('warnings') or [],
                'snapshot': snapshot,
                'history': self._reports().history(build['project_path']),
                'out_dir': target,
                'error': comparison_result.get('error'),
            }
        except Exception as exc:                         # noqa: BLE001 stable adapter
            gate_fields = ({
                'publication_gate_status': ('eligible' if eligible else 'blocked'),
                'desired_report_kind': ('final' if eligible else 'diagnostic'),
            } if eligible is not None else {})
            failed = self._report_failure_envelope(
                exc, kind=report_kind, qualification=qualification,
                gate_reason=gate_reason,
                requested_kind=(requested or
                                str(requested_kind or '').strip().lower() or None),
                **gate_fields)
            has_success = any(item.get('ok') is True for item in individual)
            failed['artifact_status'] = (
                'partial_success' if has_success else 'failed')
            # Preserve the batch breakdown only after at least one child was
            # actually attempted.  Validation failures that happen before any
            # publication retain the stable generic failure envelope (`files={}`).
            if individual:
                failed['files'] = {
                    'comparison': {}, 'individual': individual}
            if target is not None:
                failed['out_dir'] = target
            return failed

    def proj_batch_report(self, project_ids, out_dir, preset_key=None, formats=None,
                          include_individual=True, final=True, requested_kind=None):
        try:
            records = self._resolve_project_ids(project_ids, min_count=2)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                files={}, marker=None, kind=None, scientific_status=None,
                artifact_status='failed')
        result = self._call_with_project_bindings(
            records,
            lambda: self._proj_batch_report_for_paths(
                [record['path'] for record in records], out_dir,
                preset_key=preset_key, formats=formats,
                include_individual=include_individual, final=final,
                requested_kind=requested_kind),
            failure={
                'files': {}, 'marker': None, 'kind': None,
                'scientific_status': None, 'artifact_status': 'failed',
            })
        return self._project_locator_projection(result, records)

    def _proj_batch_report_for_paths(
            self, paths, out_dir, preset_key=None, formats=None,
            include_individual=True, final=True, requested_kind=None):
        """Generate revisioned individual and multi-catalyst reports."""
        return self._proj_batch_report_revisioned_impl(
            paths, out_dir, preset_key=preset_key, formats=formats,
            include_individual=include_individual, final=final,
            requested_kind=requested_kind)
