"""报告修订范围、证据资格与当前状态。"""
from __future__ import annotations

import json
import os
import re

from vcstudio.shared.digests import sha256_file as _sha256_file

from .report_contract import _REPORT_KINDS, _REPORT_QUALIFICATIONS


class ReportStatus:
    """报告修订范围、证据资格与当前状态。"""
    def _report_marker_owner_matches(self, project, project_id):
        """Match the project being displayed, not the project named by the marker."""
        root = str(project.get('root') or '')
        identity = self._workspace_project_id(os.path.join(root, 'project.yaml'), project)
        if identity == project_id:
            return True
        # Older registries can name the project directory instead of project.yaml.
        return (bool(root) and identity.startswith('registry-')
                and self._workspace_project_id(root, project) == project_id)

    def _report_marker_scoped_summary(self, project, marker, summary):
        """Reapply the frozen workbench scope before checking marker freshness."""
        current = summary or self._adsorption.delta_e_rows(project)
        workspace_project_id = str(
            (marker or {}).get('workspace_project_id') or '').strip()
        if not workspace_project_id:
            return current, None
        if not self._report_marker_owner_matches(project, workspace_project_id):
            return None, '报告 marker 不属于当前项目'
        files = marker.get('files') if isinstance(marker.get('files'), dict) else {}
        spec_path = str(files.get('contract_spec') or '')
        if not spec_path or not os.path.isfile(spec_path):
            return None, '报告 marker 缺少冻结 ReportSpec sidecar'
        try:
            from vcstudio.project.report_contracts import ReportSpec

            with open(spec_path, 'r', encoding='utf-8') as handle:
                spec = ReportSpec.from_mapping(json.load(handle))
            spec_ref = ((marker.get('contracts') or {}).get('spec')
                        if isinstance(marker.get('contracts'), dict) else {}) or {}
            if str(spec_ref.get('sha256') or '') != spec.semantic_sha256:
                raise ValueError('ReportSpec sidecar 与 marker contract ref 不一致')
            expected_scope_sha256 = self._report_scope_sha256(spec)
            snapshot_ref = (marker.get('contracts') or {}).get('snapshot') or {}
            snapshot_digest = snapshot_ref.get('file_sha256')
            current_scope = (current.get('_report_scope')
                             if isinstance(current, dict) else None)
            if (isinstance(current_scope, dict)
                    and snapshot_digest
                    and current_scope.get('replayed_snapshot_sha256') == snapshot_digest
                    and current_scope.get('scope_sha256') == expected_scope_sha256):
                return current, None
            # A caller may have supplied a summary filtered by a different
            # ReportSpec.  Re-expanding from the project is the only safe way to
            # replay the marker's frozen selector; filtering an already-filtered
            # projection could silently drop selected configurations.
            if isinstance(current_scope, dict):
                current = self._adsorption.delta_e_rows(project)
            context = {
                'project': project,
                'project_id': workspace_project_id,
            }
            # A pre-workbench-inputs snapshot needs its original hash algorithm
            # plus an independent comparison of the frozen free-energy evidence.
            snapshot_path = str(files.get('contract_snapshot') or '')
            if (not os.path.isfile(snapshot_path)
                    or _sha256_file(snapshot_path) != snapshot_digest):
                raise ValueError('报告 snapshot sidecar 缺失或哈希已变化')
            with open(snapshot_path, 'r', encoding='utf-8') as handle:
                snapshot = json.load(handle)
            replayed = self._report_workbench_scope_summary(
                context, current, spec, frozen_snapshot=snapshot)
            replayed['_report_scope']['replayed_snapshot_sha256'] = snapshot_digest
            return replayed, None
        except Exception as exc:                          # noqa: BLE001 fail-closed status
            return None, f'冻结 ReportSpec 范围无法重放：{exc}'

    def _comparison_report_marker_science_state(self, project, marker):
        """Validate a comparison marker against every frozen project input."""
        marker = marker if isinstance(marker, dict) else {}
        raw_kind = str(marker.get('kind') or '').strip().lower()
        qualification = str(
            marker.get('scientific_qualification') or '').strip().lower()

        def stale(reason):
            return {
                'kind': raw_kind if raw_kind in _REPORT_KINDS else 'diagnostic',
                'qualification': (qualification
                                  if qualification in _REPORT_QUALIFICATIONS
                                  else 'diagnostic'),
                'reason': str(reason or '比较报告 marker 验证失败'),
                'stale': True,
                'eligible_final': False,
                'gate_reason': str(reason or ''),
            }

        try:
            if str(marker.get('scope_kind') or '') != 'comparison':
                return stale('比较报告 marker 缺少 comparison scope 标记')
            if raw_kind not in _REPORT_KINDS:
                return stale('比较报告 marker kind 无效')
            if str(marker.get('scientific_status') or '') != raw_kind:
                return stale('比较报告 marker 科学状态不一致')
            if qualification not in _REPORT_QUALIFICATIONS:
                return stale('比较报告 marker 科学资格无效')
            if raw_kind == 'final' and qualification != 'thermodynamic_path_verified':
                return stale('最终比较报告缺少 thermodynamic_path_verified 资格')
            if raw_kind != 'final' and qualification != 'diagnostic':
                return stale('非最终比较报告声明了越权科学资格')
            if str(marker.get('artifact_status') or '') != 'ready':
                return stale('比较报告 marker 未声明 ready')
            files = marker.get('files') if isinstance(marker.get('files'), dict) else {}
            spec_path = str(files.get('contract_spec') or '')
            if not spec_path or not os.path.isfile(spec_path):
                return stale('比较报告 marker 缺少 ReportSpec sidecar')
            from vcstudio.project.report_contracts import ReportSpec

            with open(spec_path, 'r', encoding='utf-8') as handle:
                spec = ReportSpec.from_mapping(json.load(handle))
            if str(spec.scope.get('kind') or '') != 'comparison':
                return stale('比较报告 ReportSpec scope 无效')
            project_ids = [str(item) for item in spec.scope.get('project_ids') or []]
            if project_ids != list(marker.get('comparison_project_ids') or []):
                return stale('比较报告 marker 与 ReportSpec 项目身份不一致')
            workspace_id = str(marker.get('workspace_project_id') or '')
            if (not project_ids or workspace_id != project_ids[0]
                    or not self._report_marker_owner_matches(project, workspace_id)):
                return stale('比较报告锚点身份无效')
            refs = marker.get('contracts') if isinstance(marker.get('contracts'), dict) else {}
            if str((refs.get('spec') or {}).get('sha256') or '') != spec.semantic_sha256:
                return stale('比较报告 ReportSpec 与 contract ref 不一致')
            index, _projects = self._analysis_workbench_project_index()
            anchor_path = index.get(workspace_id)
            if not anchor_path:
                return stale('比较报告锚点项目已无法从注册表解析')
            current = self._comparison_report_current_state(anchor_path, spec)
            scientific_fingerprint = str(
                marker.get('scientific_fingerprint') or '').strip().lower()
            if (not re.fullmatch(r'[0-9a-f]{64}', scientific_fingerprint)
                    or scientific_fingerprint
                    != current.get('scientific_fingerprint')):
                return stale('比较报告科学输入指纹已失效')
            report_model_sha256 = str(
                marker.get('report_model_sha256') or '').strip().lower()
            normalized_contracts = self._validated_report_contract_refs(
                refs, raw_kind, require_sidecars=True)
            self._validate_report_contract_sidecars(
                files, normalized_contracts, kind=raw_kind,
                scientific_fingerprint=scientific_fingerprint,
                scientific_qualification=qualification,
                report_model_sha256=report_model_sha256)
            manifest_path = str(marker.get('manifest') or '')
            if (not manifest_path or not files.get('manifest')
                    or self._analysis_workbench_path_key(manifest_path)
                    != self._analysis_workbench_path_key(files['manifest'])):
                return stale('比较报告 manifest 未纳入 marker 文件绑定')
            self._validate_report_manifest(
                manifest_path, kind=raw_kind,
                model_sha256=marker.get('model_sha256'),
                scientific_fingerprint=scientific_fingerprint,
                contracts=normalized_contracts,
                scientific_qualification=qualification,
                files=files,
                report_model_sha256=report_model_sha256,
                revision=marker.get('revision') or {})
            eligible = bool(current.get('eligible_final'))
            desired = 'final' if eligible else 'diagnostic'
            gate_reason = str(current.get('gate_reason') or '')
            if raw_kind != 'draft' and raw_kind != desired:
                return stale(
                    '当前比较门禁已通过，诊断报告需升级为最终报告'
                    if desired == 'final' else gate_reason or '比较门禁已阻断')
            return {
                'kind': raw_kind,
                'qualification': qualification,
                'reason': '' if raw_kind == 'final' else gate_reason,
                'stale': False,
                'eligible_final': eligible,
                'gate_reason': gate_reason,
            }
        except Exception as exc:                          # noqa: BLE001 fail closed
            return stale(f'比较报告验证记录无效：{exc}')

    def _report_marker_current_reaction_state(self, project, marker):
        marker = marker if isinstance(marker, dict) else {}
        if 'reaction_projection_binding' in marker:
            expected_binding = self._validated_reaction_projection_binding(
                marker.get('reaction_projection_binding'))
            if ('reaction_projection_sha256' in marker
                    and str(marker.get('reaction_projection_sha256') or '').strip().lower()
                    != expected_binding['sha256']):
                raise ValueError('报告 marker 包含冲突的 reaction projection 绑定')
            workspace_project_id = str(
                marker.get('workspace_project_id') or '').strip()
            if not workspace_project_id:
                raise ValueError('报告 marker 缺少 reaction projection 项目身份')
            current_binding = self._current_reaction_projection_binding(
                project, workspace_project_id)
            if current_binding != expected_binding:
                raise ValueError('报告 marker 的 canonical reaction projection 已失效')
            return {
                'algorithm': 'versioned',
                'sha256': current_binding['sha256'],
            }

        # The first reaction-aware marker shape stored only a raw source hash.
        # An explicitly empty value was never a bound absence state and must not
        # silently fall back to legacy unbound semantics.
        if 'reaction_projection_sha256' not in marker:
            if marker.get('workspace_project_id') or marker.get('revision'):
                raise ValueError('工作台报告 marker 缺少 reaction projection 绑定')
            return {'algorithm': 'unbound', 'sha256': ''}
        expected = str(
            marker.get('reaction_projection_sha256') or '').strip().lower()
        if not re.fullmatch(r'[0-9a-f]{64}', expected):
            raise ValueError('报告 marker 的 reaction projection 绑定为空或无效')
        workspace_project_id = str(
            marker.get('workspace_project_id') or '').strip()
        if not workspace_project_id:
            raise ValueError('报告 marker 缺少 reaction projection 项目身份')
        current_binding = self._current_reaction_projection_binding(
            project, workspace_project_id)
        if (current_binding.get('state') != 'present'
                or current_binding.get('source_projection_sha256') != expected):
            raise ValueError('报告 marker 的 canonical reaction projection 已失效')
        return {'algorithm': 'legacy_present', 'sha256': expected}

    def _report_marker_current_reaction_hash(self, project, marker):
        """Compatibility projection of the validated marker binding state."""
        return self._report_marker_current_reaction_state(
            project, marker)['sha256']

    def _report_marker_current(self, project, summary=None) -> bool:
        marker = (project or {}).get('autopilot_report')
        if not isinstance(marker, dict):
            return False
        if marker.get('scope_kind') == 'comparison':
            try:
                declared = marker.get('files')
                hashes = marker.get('sha256') or marker.get('report_hashes')
                if (not isinstance(declared, dict) or not declared
                        or not isinstance(hashes, dict)
                        or not {'html', 'docx', 'pdf'}.intersection(declared)):
                    return False
                if not all(
                        os.path.isfile(str(path))
                        and str(hashes.get(fmt) or '')
                        and _sha256_file(str(path)) == str(hashes.get(fmt))
                        for fmt, path in declared.items()):
                    return False
                return not self._comparison_report_marker_science_state(
                    project, marker).get('stale', True)
            except Exception:                            # noqa: BLE001 stale on uncertainty
                return False
        try:
            current = summary or self._adsorption.delta_e_rows(project)
            current, scope_error = self._report_marker_scoped_summary(
                project, marker, current)
            if scope_error:
                return False
            reaction_state = self._report_marker_current_reaction_state(
                project, marker)
            reaction_hash = reaction_state['sha256']
            scientific = str(marker.get('scientific_fingerprint') or '').strip().lower()
            if scientific:
                current_scientific = self._bind_reaction_projection_fingerprint(
                    self._report_scientific_fingerprint(project, current),
                    reaction_hash,
                    legacy_present=(
                        reaction_state['algorithm'] == 'legacy_present'))
                if (not re.fullmatch(r'[0-9a-f]{64}', scientific)
                        or scientific != current_scientific):
                    return False
            elif marker.get('input_fingerprint') != (
                    self._bind_reaction_projection_fingerprint(
                        self._report_input_fingerprint(project, current),
                        reaction_hash,
                        legacy_present=(
                            reaction_state['algorithm'] == 'legacy_present'))):
                return False
            declared = marker.get('files')
            hashes = marker.get('sha256') or marker.get('report_hashes')
            if isinstance(declared, dict) and isinstance(hashes, dict) and declared:
                if not {'html', 'docx', 'pdf'}.intersection(declared):
                    return False
                files_current = all(
                    os.path.isfile(str(path))
                    and str(hashes.get(fmt) or '')
                    and _sha256_file(str(path)) == str(hashes.get(fmt))
                    for fmt, path in declared.items())
                if not files_current:
                    return False
                return not self._report_marker_science_state(
                    project, marker, current).get('stale', True)
            report_path = str(marker.get('file') or '')
            if not report_path or not os.path.isfile(report_path):
                return False
            expected_hash = str(marker.get('report_sha256') or '')
            if not expected_hash or _sha256_file(report_path) != expected_hash:
                return False
            return not self._report_marker_science_state(
                project, marker, current).get('stale', True)
        except Exception:                                # noqa: BLE001 失效即重建，绝不误报完成
            return False

    def _blocked_report_marker_current(self, project, summary=None) -> bool:
        """Validate legacy ``autopilot_report_blocked`` records fail closed."""
        marker = (project or {}).get('autopilot_report_blocked')
        if not isinstance(marker, dict):
            return False
        try:
            current = summary or self._adsorption.delta_e_rows(project)
            if marker.get('input_fingerprint') != self._report_input_fingerprint(
                    project, current):
                return False
            declared = marker.get('files') or {}
            hashes = marker.get('sha256') or marker.get('report_hashes') or {}
            if not isinstance(declared, dict) or not declared:
                return False
            for fmt, path in declared.items():
                if not os.path.isfile(str(path)):
                    return False
                if hashes and _sha256_file(str(path)) != str(hashes.get(fmt) or ''):
                    return False
            return True
        except Exception:                                # noqa: BLE001
            return False

    def _report_marker_science_state(self, project, marker, summary=None) -> dict:
        """Resolve current science state and staleness without trusting marker text."""
        marker = marker if isinstance(marker, dict) else {}
        if marker.get('scope_kind') == 'comparison':
            return self._comparison_report_marker_science_state(project, marker)
        current = summary or self._adsorption.delta_e_rows(project)
        raw_kind = str(marker.get('kind') or '').strip().lower()
        stored_reason = str(
            marker.get('gate_reason') or marker.get('reason') or '')
        contracts = marker.get('contracts') if isinstance(
            marker.get('contracts'), dict) else {}

        def _stale(reason, *, kind='diagnostic', qualification='diagnostic'):
            return {
                'kind': kind,
                'qualification': qualification,
                'reason': str(reason or '报告 marker 验证失败'),
                'stale': True,
            }

        current, scope_error = self._report_marker_scoped_summary(
            project, marker, current)
        if scope_error:
            return _stale(scope_error, kind=raw_kind or 'diagnostic')
        eligible, current_reason = self._final_report_gate(project, current)
        desired_kind = 'final' if eligible else 'diagnostic'

        if raw_kind and raw_kind not in _REPORT_KINDS:
            return _stale(f'报告 marker kind 无效：{raw_kind}')

        # A missing kind is the only accepted legacy-final shape.  Both it and
        # explicit final markers must pass today's scientific gate.  Modern
        # metadata on a kind-less marker is ambiguous and therefore not legacy.
        if not raw_kind:
            if contracts or marker.get('manifest') or marker.get('scientific_fingerprint'):
                return _stale('报告 marker 缺少显式 kind，不能验证现代 contract 元数据')
            if not eligible:
                return _stale(current_reason or stored_reason)
            return {
                'kind': 'final',
                'qualification': 'adsorption_result_verified',
                'reason': '',
                'stale': False,
            }

        if str(marker.get('artifact_status') or '').strip().lower() != 'ready':
            return _stale('报告 marker 未声明 artifact_status=ready')
        declared_science = str(marker.get('scientific_status') or '').strip().lower()
        if declared_science != raw_kind:
            return _stale('报告 marker kind 与 scientific_status 不一致')
        qualification = str(
            marker.get('scientific_qualification') or '').strip().lower()
        if qualification not in _REPORT_QUALIFICATIONS:
            return _stale('报告 marker scientific_qualification 无效')
        if raw_kind == 'final' and qualification == 'diagnostic':
            return _stale('最终报告 marker 使用了 diagnostic 科学资格')
        if raw_kind != 'final' and qualification != 'diagnostic' and not contracts:
            return _stale('无 contract 的非最终报告 marker 声明了越权科学资格')

        scientific_fingerprint = str(
            marker.get('scientific_fingerprint') or '').strip().lower()
        try:
            reaction_state = self._report_marker_current_reaction_state(
                project, marker)
            reaction_hash = reaction_state['sha256']
            current_scientific_fingerprint = (
                self._bind_reaction_projection_fingerprint(
                    self._report_scientific_fingerprint(project, current),
                    reaction_hash,
                    legacy_present=(
                        reaction_state['algorithm'] == 'legacy_present')))
        except Exception as exc:                          # noqa: BLE001 fail closed
            return _stale(str(exc), kind=raw_kind,
                          qualification=qualification)
        if (not re.fullmatch(r'[0-9a-f]{64}', scientific_fingerprint)
                or scientific_fingerprint
                != current_scientific_fingerprint):
            return _stale('报告 marker 科学输入指纹已失效', kind=raw_kind,
                          qualification=qualification)

        modern_files = marker.get('files') if isinstance(marker.get('files'), dict) else {}
        if raw_kind == 'final' and not contracts:
            return _stale('最终报告 marker 缺少完整 contract 验证链')
        if contracts:
            try:
                if str(marker.get('schema') or '') != 'vcstudio.report-marker/v2':
                    raise ValueError('marker schema 无效')
                report_model_sha256 = str(
                    marker.get('report_model_sha256') or '').strip().lower()
                if not re.fullmatch(r'[0-9a-f]{64}', report_model_sha256):
                    raise ValueError('report_model_sha256 无效')
                normalized_contracts = self._validated_report_contract_refs(
                    contracts, raw_kind, require_sidecars=True)
                self._validate_report_contract_sidecars(
                    modern_files, normalized_contracts, kind=raw_kind,
                    scientific_fingerprint=scientific_fingerprint,
                    scientific_qualification=qualification,
                    report_model_sha256=report_model_sha256)
                manifest_path = str(marker.get('manifest') or '')
                marker_manifest = str(modern_files.get('manifest') or '')
                if (not manifest_path or not marker_manifest
                        or os.path.normcase(os.path.abspath(manifest_path))
                        != os.path.normcase(os.path.abspath(marker_manifest))):
                    raise RuntimeError('manifest 路径未纳入 marker 文件绑定')
                self._validate_report_manifest(
                    manifest_path, kind=raw_kind,
                    model_sha256=marker.get('model_sha256'),
                    scientific_fingerprint=scientific_fingerprint,
                    contracts=normalized_contracts,
                    scientific_qualification=qualification,
                    files=modern_files,
                    report_model_sha256=report_model_sha256,
                    revision=marker.get('revision') or {})
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                return _stale(
                    f'报告验证记录无效：{exc}',
                    kind=raw_kind,
                    qualification=qualification,
                )
        elif marker.get('manifest') or any(
                key.startswith('contract_') or key == 'manifest'
                for key in modern_files):
            return _stale('报告 marker 的 manifest/contract 元数据不完整')

        if raw_kind == 'draft':
            return {
                'kind': 'draft',
                'qualification': qualification,
                'reason': stored_reason,
                'stale': False,
            }
        if raw_kind != desired_kind:
            if desired_kind == 'final':
                return _stale(
                    '当前最终门禁已通过，已有诊断报告需升级为最终报告',
                    kind=raw_kind, qualification=qualification)
            return _stale(current_reason or stored_reason,
                          kind=raw_kind, qualification=qualification)
        return {
            'kind': raw_kind,
            'qualification': qualification,
            'reason': '' if raw_kind == 'final' else (current_reason or stored_reason),
            'stale': False,
        }

    def _report_marker_kind(self, project, marker, summary=None) -> str:
        """Compatibility wrapper returning the validated marker science kind."""
        return self._report_marker_science_state(
            project, marker, summary).get('kind') or 'diagnostic'

    def _canonical_report_status(self, project, summary=None) -> dict:
        """Resolve one project's canonical artifact and science axes."""
        current = summary or self._adsorption.delta_e_rows(project)
        marker = ((project or {}).get('autopilot_report')
                  if isinstance((project or {}).get('autopilot_report'), dict)
                  else {})
        if marker.get('scope_kind') == 'comparison':
            science = self._comparison_report_marker_science_state(project, marker)
            artifact_current = self._report_marker_current(project, current)
            eligible = bool(science.get('eligible_final'))
            reason = str(science.get('reason') or '')
            if not artifact_current and not reason:
                reason = '比较报告产物文件、哈希或冻结输入已失效，请重新生成'
            return {
                'schema': 'vcstudio.report-status/v1',
                'artifact_status': 'ready' if artifact_current else 'stale',
                'artifact_current': bool(artifact_current),
                'has_marker': True,
                'marker_kind': str(marker.get('kind') or 'diagnostic'),
                'scientific_status': science.get('kind') or 'diagnostic',
                'scientific_qualification': (
                    science.get('qualification') or 'diagnostic'),
                'scientific_stale': bool(science.get('stale')),
                'eligible_final': eligible,
                'publication_gate_status': 'eligible' if eligible else 'blocked',
                'desired_report_kind': 'final' if eligible else 'diagnostic',
                'report_reason': reason,
                'files': dict(marker.get('files') or {}),
                'revision': self._json_safe_report_result(
                    marker.get('revision') or {}),
            }
        gate_current = current
        scope_error = None
        if marker:
            gate_current, scope_error = self._report_marker_scoped_summary(
                project, marker, current)
        if scope_error:
            eligible, gate_reason = False, scope_error
            gate_current = current
        else:
            eligible, gate_reason = self._final_report_gate(project, gate_current)
        desired_kind = 'final' if eligible else 'diagnostic'
        publication_gate_status = 'eligible' if eligible else 'blocked'
        if marker:
            science = self._report_marker_science_state(project, marker, gate_current)
            artifact_current = self._report_marker_current(project, gate_current)
            reason = str(science.get('reason') or '')
            if not artifact_current and not reason:
                reason = '报告产物文件、哈希或冻结输入已失效，请重新生成'
            return {
                'schema': 'vcstudio.report-status/v1',
                'artifact_status': 'ready' if artifact_current else 'stale',
                'artifact_current': bool(artifact_current),
                'has_marker': True,
                'marker_kind': str(marker.get('kind') or 'legacy-final'),
                'scientific_status': science.get('kind') or desired_kind,
                'scientific_qualification': (
                    science.get('qualification') or 'diagnostic'),
                'scientific_stale': bool(science.get('stale')),
                'eligible_final': bool(eligible),
                'publication_gate_status': publication_gate_status,
                'desired_report_kind': desired_kind,
                'report_reason': reason,
                'files': dict(marker.get('files') or {}),
                'revision': self._json_safe_report_result(
                    marker.get('revision') or {}),
            }
        return {
            'schema': 'vcstudio.report-status/v1',
            'artifact_status': 'missing',
            'artifact_current': False,
            'has_marker': False,
            'marker_kind': None,
            'scientific_status': None,
            'scientific_qualification': None,
            'scientific_stale': False,
            'eligible_final': bool(eligible),
            'publication_gate_status': publication_gate_status,
            'desired_report_kind': desired_kind,
            'report_reason': '' if eligible else str(gate_reason or ''),
            'files': {},
            'revision': {},
        }
