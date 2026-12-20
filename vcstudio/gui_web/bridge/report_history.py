"""报告历史复验、渲染与登记。"""
from __future__ import annotations

import copy
import json
import os
import re
import time

from vcstudio.shared.digests import sha256_file as _sha256_file

from .report_contract import (
    _REPORT_FORMATS,
    _REPORT_KINDS,
    _REPORT_QUALIFICATIONS,
    _ReportInputChanged,
)


class ReportHistory:
    """报告历史复验、渲染与登记。"""
    def _report_workbench_validate_history_entry(self, entry):
        """Re-audit one immutable revision from bytes, never history labels.

        History is an index, not scientific authority.  This seam verifies the
        manifest hash, all rendered files, the frozen model, the three contract
        sidecars, their semantic bindings, and the exact revision projection.
        Only then are scientific status and qualification derived from the
        validated ValidationResult.
        """
        result = {
            'ok': False,
            'current': False,
            'scientific_status': None,
            'scientific_qualification': None,
            'validation_status': None,
            'publication_gate_status': 'unknown',
            'error': None,
        }
        try:
            if not isinstance(entry, dict):
                raise TypeError('历史报告 revision 必须为对象')
            manifest_path = str(entry.get('manifest') or '')
            expected_manifest_sha256 = str(
                entry.get('manifest_sha256') or '').strip().lower()
            if (not manifest_path or not os.path.isabs(manifest_path)
                    or not os.path.isfile(manifest_path)
                    or not re.fullmatch(r'[0-9a-f]{64}',
                                        expected_manifest_sha256)
                    or _sha256_file(manifest_path)
                    != expected_manifest_sha256):
                raise RuntimeError('历史报告 manifest 不存在或哈希已变化')
            try:
                with open(manifest_path, 'r', encoding='utf-8') as handle:
                    manifest = json.load(handle)
            except Exception as exc:                     # noqa: BLE001 fail closed
                raise RuntimeError(f'历史报告 manifest 无法解析：{exc}') from exc
            if not isinstance(manifest, dict):
                raise RuntimeError('历史报告 manifest 必须为对象')

            raw_kind = str(manifest.get('report_kind') or '').strip().lower()
            raw_qualification = str(
                manifest.get('scientific_qualification') or '').strip().lower()
            scientific_fingerprint = str(
                manifest.get('input_fingerprint') or '').strip().lower()
            report_model_sha256 = str(
                manifest.get('report_model_sha256') or '').strip().lower()
            model_sha256 = str(
                manifest.get('model_sha256') or '').strip().lower()
            normalized_contracts = self._validated_report_contract_refs(
                manifest.get('contracts'), raw_kind, require_sidecars=True)
            for key in ('spec', 'snapshot', 'validation'):
                if (str(entry.get(f'{key}_sha256') or '').strip().lower()
                        != normalized_contracts[key]['sha256']):
                    raise RuntimeError(
                        f'历史报告 {key} 语义哈希与 revision 不一致')
            if (str(entry.get('report_model_sha256') or '').strip().lower()
                    != report_model_sha256):
                raise RuntimeError('历史报告正文指纹与 revision 不一致')

            report_files = entry.get('files')
            contract_files = entry.get('contract_files')
            if not isinstance(report_files, dict) or not report_files:
                raise RuntimeError('历史报告格式文件清单无效')
            if (not isinstance(contract_files, dict)
                    or set(contract_files) != {'spec', 'snapshot', 'validation'}):
                raise RuntimeError('历史报告 contract sidecar 清单不完整')
            files = {
                str(fmt): str(path) for fmt, path in report_files.items()
                if fmt in _REPORT_FORMATS and path
            }
            if set(files) != set(report_files):
                raise RuntimeError('历史报告包含未知格式文件')
            files['model'] = str(entry.get('model_file') or '')
            files['manifest'] = manifest_path
            for key, path in contract_files.items():
                files[f'contract_{key}'] = str(path or '')

            payloads = self._validate_report_contract_sidecars(
                files,
                normalized_contracts,
                kind=raw_kind,
                scientific_fingerprint=scientific_fingerprint,
                scientific_qualification=raw_qualification,
                report_model_sha256=report_model_sha256,
            )
            from vcstudio.project.report_contracts import (
                ReportSnapshot,
                ReportSpec,
                ValidationResult,
                validate_bindings,
            )
            from vcstudio.project.report_service import _lineage_id

            spec = ReportSpec.from_mapping(payloads['spec'])
            snapshot = ReportSnapshot.from_mapping(
                payloads['snapshot'], spec=spec)
            validation = ValidationResult.from_mapping(
                payloads['validation'], spec=spec, snapshot=snapshot)
            validate_bindings(spec, snapshot, validation)
            snapshot_payload = snapshot.to_dict()
            project_ids = list(spec.scope.get('project_ids') or [])
            if (not project_ids
                    or entry.get('_audit_project_id', project_ids[0]) != project_ids[0]
                    or list(snapshot.resolved_scope.get('project_ids') or []) != project_ids
                    or _lineage_id(project_ids[0], spec.to_dict()) != entry.get('report_id')):
                raise RuntimeError('历史报告 revision 与项目身份或冻结范围不一致')
            record = self._report_workbench_project_record(project_ids[0])
            if str(spec.scope.get('kind') or '') == 'comparison':
                current = self._comparison_report_current_state(record['path'], spec)
                if current['scientific_fingerprint'] != snapshot.input_fingerprint:
                    raise RuntimeError('历史比较报告科学输入指纹已失效')
                if validation.final_allowed and not current['eligible_final']:
                    raise RuntimeError('历史比较报告最终门禁已失效')
            else:
                evidence_payload = snapshot_payload.get('evidence') or {}
                reaction_evidence = (
                    evidence_payload.get('reaction_binding') or {}
                    if isinstance(evidence_payload, dict) else {})
                if not isinstance(reaction_evidence, dict):
                    raise RuntimeError(
                        '历史报告 snapshot reaction projection 绑定无效')
                project_payload = (
                    (snapshot_payload.get('payload') or {}).get('project') or {})
                snapshot_project_id = str(
                    project_payload.get('project_id') or '').strip()
                if project_ids != [snapshot_project_id]:
                    raise RuntimeError(
                        '历史报告 snapshot 与所选项目身份不一致')
                context = self._report_workbench_project_context(record['path'])
                current_summary = self._adsorption.delta_e_rows(context['project'])
                current_summary = self._report_workbench_scope_summary(
                    context, current_summary, spec, frozen_snapshot=snapshot_payload)
                if (validation.final_allowed and not self._final_report_gate(
                        context['project'], current_summary)[0]):
                    raise RuntimeError('历史报告最终门禁已失效')
                current_project_fingerprint = self._report_scientific_fingerprint(
                    context['project'], current_summary)
                current_reaction_binding = (
                    self._current_reaction_projection_binding(
                        context['project'], snapshot_project_id,
                        context=context))
                frozen_reaction_binding = reaction_evidence.get(
                    'projection_binding')
                sources = snapshot_payload.get('sources') or []
                if frozen_reaction_binding is not None:
                    expected_reaction_binding = (
                        self._validated_reaction_projection_binding(
                            frozen_reaction_binding))
                    binding_sources = [
                        item for item in sources
                        if isinstance(item, dict)
                        and item.get('kind')
                        == 'canonical_reaction_domain_projection_binding'
                    ]
                    if (len(binding_sources) != 1
                            or binding_sources[0].get('schema')
                            != expected_reaction_binding['schema']
                            or binding_sources[0].get('state')
                            != expected_reaction_binding['state']
                            or binding_sources[0].get('sha256')
                            != expected_reaction_binding['sha256']):
                        raise RuntimeError(
                            '历史报告 snapshot versioned reaction source 无效')
                    if current_reaction_binding != expected_reaction_binding:
                        raise RuntimeError(
                            '历史报告 canonical reaction projection 已失效')
                    snapshot_reaction_state = {
                        'algorithm': 'versioned',
                        'sha256': expected_reaction_binding['sha256'],
                    }
                    current_snapshot_fingerprint = (
                        self._bind_reaction_projection_fingerprint(
                            current_project_fingerprint,
                            current_reaction_binding['sha256']))
                else:
                    legacy_hash = str(reaction_evidence.get(
                        'source_projection_sha256') or '').strip().lower()
                    legacy_sources = [
                        item for item in sources
                        if isinstance(item, dict)
                        and item.get('kind')
                        == 'canonical_reaction_domain_projection'
                    ]
                    if (not re.fullmatch(r'[0-9a-f]{64}', legacy_hash)
                            or len(legacy_sources) != 1
                            or str(legacy_sources[0].get('sha256') or '').lower()
                            != legacy_hash):
                        raise RuntimeError(
                            '历史报告 snapshot 缺少合法旧 reaction projection 绑定')
                    if (current_reaction_binding.get('state') != 'present'
                            or current_reaction_binding.get(
                                'source_projection_sha256') != legacy_hash):
                        raise RuntimeError(
                            '历史报告 canonical reaction projection 已失效')
                    snapshot_reaction_state = {
                        'algorithm': 'legacy_present',
                        'sha256': legacy_hash,
                    }
                    current_snapshot_fingerprint = (
                        self._bind_reaction_projection_fingerprint(
                            current_project_fingerprint, legacy_hash,
                            legacy_present=True))
                if snapshot.input_fingerprint != current_snapshot_fingerprint:
                    raise RuntimeError('历史报告 snapshot 科学输入指纹已失效')
                marker = context['project'].get('autopilot_report')
                if not isinstance(marker, dict):
                    raise RuntimeError('历史报告缺少 canonical marker，不能恢复 current')
                # Only the exact head revision also owns this mutable marker.
                # Older revisions have already proved their own immutable
                # reaction binding above, even when a comparison is now head.
                marker_revision = marker.get('revision') or {}
                if (marker_revision.get('revision_id') == entry.get('revision_id')
                        or marker.get('manifest') == manifest_path):
                    marker_reaction_state = self._report_marker_current_reaction_state(
                        context['project'], marker)
                    if marker_reaction_state != snapshot_reaction_state:
                        raise RuntimeError(
                            '历史报告 marker 与 snapshot reaction projection 绑定不一致')
            derived_kind = validation.effective_kind
            derived_qualification = validation.scientific_qualification
            if raw_kind != derived_kind:
                raise RuntimeError('历史报告 manifest 与 ValidationResult 科学状态不一致')
            if raw_qualification != derived_qualification:
                raise RuntimeError('历史报告 manifest 与 ValidationResult 科学资格不一致')
            if str(entry.get('scientific_status') or '') != derived_kind:
                raise RuntimeError('历史报告 revision 科学状态不一致')
            if (str(entry.get('scientific_qualification') or '')
                    != derived_qualification):
                raise RuntimeError('历史报告 revision 科学资格不一致')
            if snapshot.input_fingerprint != scientific_fingerprint:
                raise RuntimeError('历史报告 snapshot 与 manifest 输入指纹不一致')

            revision_fields = (
                'schema', 'report_id', 'revision_id', 'sequence',
                'parent_manifest_sha256', 'spec_sha256', 'snapshot_sha256',
                'validation_sha256', 'report_model_sha256', 'created_at_utc',
            )
            revision = {key: entry.get(key) for key in revision_fields}
            self._validate_report_manifest(
                manifest_path,
                kind=derived_kind,
                model_sha256=model_sha256,
                scientific_fingerprint=scientific_fingerprint,
                contracts=normalized_contracts,
                scientific_qualification=derived_qualification,
                files=files,
                report_model_sha256=validation.report_model_sha256,
                revision=revision,
            )
            result.update({
                'ok': True,
                'current': True,
                'scientific_status': derived_kind,
                'scientific_qualification': derived_qualification,
                'validation_status': validation.status,
                'publication_gate_status': (
                    'eligible' if validation.final_allowed else 'blocked'),
                'error': None,
            })
        except Exception as exc:                         # noqa: BLE001 public seam
            result['error'] = str(exc)
        return result

    def _report_workbench_render_build(self, build, out_dir, *, stem, revision):
        """Render one already frozen preview build; marker/history remain separate."""
        target = os.path.abspath(os.path.normpath(str(out_dir or '').strip()))
        if not str(out_dir or '').strip():
            raise ValueError('未指定报告目录')
        os.makedirs(target, exist_ok=True)
        model = copy.deepcopy(build['model'])
        model['revision'] = copy.deepcopy(dict(revision or {}))
        if revision and revision.get('report_id'):
            model['report_id'] = revision['report_id']
        wanted = tuple((build['contracts']['report_spec'] or {}).get('formats') or [])
        safe_stem = self._safe_report_stem(stem)
        rendered = self._json_safe_report_result(
            self._paper().render_report_bundle(
                model, target, stem=safe_stem, formats=wanted))
        rendered.setdefault('ok', True)
        rendered_files = (dict(rendered.get('files') or {})
                          if isinstance(rendered.get('files'), dict) else {})
        sidecars = (dict(rendered.get('sidecar_files') or {})
                    if isinstance(rendered.get('sidecar_files'), dict) else {})
        model_file = str(rendered.get('model_file') or sidecars.get('model')
                         or rendered_files.get('model') or '')
        missing = [
            fmt for fmt in wanted
            if not rendered_files.get(fmt)
            or not os.path.isfile(str(rendered_files.get(fmt)))
        ]
        error = str(rendered.get('error') or '').strip()
        if rendered.get('ok') is False or error:
            rendered.update({
                'ok': False, 'artifact_status': 'failed',
                'error': error or '报告渲染器返回失败状态',
            })
        elif missing:
            rendered.update({
                'ok': False, 'artifact_status': 'failed',
                'error': '报告渲染器未产出所请求格式：' + '、'.join(sorted(missing)),
            })
        elif not model_file or not os.path.isfile(model_file):
            rendered.update({
                'ok': False, 'artifact_status': 'failed',
                'error': '报告渲染器未产出冻结 model sidecar',
            })
        elif (str(rendered.get('report_model_sha256') or '').lower()
              != build['report_model_sha256']):
            rendered.update({
                'ok': False, 'artifact_status': 'failed',
                'error': '报告渲染器正文指纹与冻结预览不一致',
            })
        elif (str(rendered.get('input_fingerprint') or '')
              != build['scientific_fingerprint']):
            rendered.update({
                'ok': False, 'artifact_status': 'failed',
                'error': '报告渲染器输入指纹与冻结快照不一致',
            })
        rendered.update({
            'kind': build['report_kind'],
            'scientific_status': build['report_kind'],
            'scientific_qualification': build['contracts'][
                'scientific_qualification'],
            'requested_kind': build['requested_kind'],
            'eligible_final': build['eligible_final'],
            'publication_gate_status': (
                'eligible' if build['eligible_final'] else 'blocked'),
            'desired_report_kind': (
                'final' if build['eligible_final'] else 'diagnostic'),
            'gate_reason': build['gate_reason'],
            'figures': build['figure_files'],
            'model_file': model_file,
            'error': rendered.get('error'),
        })
        rendered.setdefault('artifact_status', 'complete')
        return rendered

    def _persist_comparison_report_marker(self, build, rendered, *, revision):
        """Persist a comparison marker after replaying every selected project."""
        kind = str(build.get('report_kind') or '').strip().lower()
        qualification = str(
            build.get('contracts', {}).get('scientific_qualification') or '')
        if kind not in _REPORT_KINDS or qualification not in _REPORT_QUALIFICATIONS:
            raise ValueError('比较报告科学状态或资格无效')
        normalized_contracts = self._validated_report_contract_refs(
            rendered.get('contracts') or
            build.get('contracts', {}).get('contract_refs') or {},
            kind, require_sidecars=True)
        with self._report_marker_lock:
            current = self._comparison_report_current_state(
                build['project_path'], build['contracts']['report_spec'])
            if (current.get('scientific_fingerprint')
                    != build.get('scientific_fingerprint')):
                raise _ReportInputChanged(
                    '比较报告生成期间项目结果已变化，产物未登记；请重新生成')
            if kind == 'final' and current.get('eligible_final') is not True:
                raise _ReportInputChanged(
                    '比较报告生成期间最终门禁已变化，产物未登记：'
                    + str(current.get('gate_reason') or '比较门禁未通过'))
            context = self._report_workbench_project_context(build['project_path'])
            if context['project_id'] != build['project_id']:
                raise _ReportInputChanged('比较报告锚点项目身份已变化，产物未登记')

            rendered_files = dict(rendered.get('files') or {})
            marker_files = dict(rendered_files)
            marker_files['model'] = rendered.get('model_file')
            contract_files = rendered.get('contract_files') or {}
            if not isinstance(contract_files, dict):
                raise TypeError('比较报告 contract_files 必须为对象')
            for key, value in contract_files.items():
                marker_files[f'contract_{key}'] = value
            if rendered.get('manifest'):
                marker_files.setdefault('manifest', rendered.get('manifest'))
            by_format = {}
            for declared_format, raw_path in marker_files.items():
                if not raw_path or not os.path.isfile(str(raw_path)):
                    continue
                by_format[str(declared_format)] = os.path.abspath(str(raw_path))
            if not {'html', 'docx', 'pdf'}.intersection(by_format):
                raise RuntimeError('比较报告 marker 没有可读的正式产物')
            manifest_path = os.path.abspath(str(rendered.get('manifest') or ''))
            if (not manifest_path or by_format.get('manifest') != manifest_path):
                raise RuntimeError('比较报告 manifest 未纳入 marker 文件绑定')
            report_model_sha256 = str(
                rendered.get('report_model_sha256') or '').strip().lower()
            scientific_fingerprint = str(
                current.get('scientific_fingerprint') or '').strip().lower()
            self._validate_report_contract_sidecars(
                by_format, normalized_contracts, kind=kind,
                scientific_fingerprint=scientific_fingerprint,
                scientific_qualification=qualification,
                report_model_sha256=report_model_sha256)
            self._validate_report_manifest(
                manifest_path, kind=kind,
                model_sha256=rendered.get('model_sha256'),
                scientific_fingerprint=scientific_fingerprint,
                contracts=normalized_contracts,
                scientific_qualification=qualification,
                files=by_format,
                report_model_sha256=report_model_sha256,
                revision=revision)
            hashes = {fmt: _sha256_file(path) for fmt, path in by_format.items()}
            primary = (by_format.get('pdf') or by_format.get('html')
                       or next(iter(by_format.values())))
            generated_at = time.strftime('%Y-%m-%dT%H:%M:%S')
            marker = {
                'schema': 'vcstudio.report-marker/v2',
                'generated_at': generated_at,
                'input_fingerprint': scientific_fingerprint,
                'scientific_fingerprint': scientific_fingerprint,
                'artifact_status': 'ready',
                'kind': kind,
                'scientific_status': kind,
                'scientific_qualification': qualification,
                'gate_reason': str(build.get('gate_reason') or ''),
                'file': primary,
                'report_sha256': _sha256_file(primary),
                'files': by_format,
                'sha256': hashes,
                'report_hashes': hashes,
                'figures_dir': os.path.abspath(str(build.get('figure_dir') or
                                                   os.path.dirname(primary))),
                'model_sha256': str(rendered.get('model_sha256') or ''),
                'report_model_sha256': report_model_sha256,
                'contracts': normalized_contracts,
                'manifest': manifest_path,
                'workspace_project_id': build['project_id'],
                'scope_kind': 'comparison',
                'comparison_project_ids': list(build['comparison_project_ids']),
                'comparison_preset_key': str(build.get('preset_key') or ''),
                'revision': self._json_safe_report_result(revision or {}),
            }
            project = context['project']
            persisted = dict(project)
            persisted['autopilot_report'] = marker
            if kind == 'draft':
                persisted.pop('autopilot_report_done', None)
            else:
                persisted['autopilot_report_done'] = generated_at
            persisted.pop('autopilot_report_blocked', None)
            try:
                self._adsorption.save_project(context['project_root'], persisted)
            except Exception as exc:                     # noqa: BLE001 durable boundary
                raise RuntimeError(f'比较报告 marker 落盘失败：{exc}') from exc
            project['autopilot_report'] = marker
            if kind == 'draft':
                project.pop('autopilot_report_done', None)
            else:
                project['autopilot_report_done'] = generated_at
            project.pop('autopilot_report_blocked', None)
            build['project'].update(project)
            return marker

    def _report_workbench_persist_build(self, build, rendered, *, revision):
        if rendered.get('ok') is False:
            raise RuntimeError(rendered.get('error') or '报告渲染失败，不能登记 marker')
        if build.get('build_kind') == 'comparison':
            return self._persist_comparison_report_marker(
                build, rendered, revision=revision)
        rendered_files = dict(rendered.get('files') or {})
        marker_files = dict(rendered_files)
        marker_files['model'] = rendered.get('model_file')
        contract_files = rendered.get('contract_files') or {}
        if not isinstance(contract_files, dict):
            raise TypeError('报告渲染器 contract_files 必须为对象')
        for key, value in contract_files.items():
            marker_files[f'contract_{key}'] = value
        if rendered.get('manifest'):
            marker_files.setdefault('manifest', rendered.get('manifest'))
        return self._persist_report_marker(
            build['project'], build['summary'], marker_files,
            kind=build['report_kind'],
            reason=build['gate_reason'],
            figures_dir=build['figure_dir'],
            model_sha256=rendered.get('model_sha256'),
            report_model_sha256=rendered.get('report_model_sha256'),
            contracts=(rendered.get('contracts')
                       or build['contracts'].get('contract_refs') or {}),
            scientific_qualification=build['contracts'][
                'scientific_qualification'],
            manifest=rendered.get('manifest'),
            project_path=build['project_path'],
            expected_input_fingerprint=build['input_fingerprint'],
            expected_scientific_fingerprint=build['scientific_fingerprint'],
            expected_reaction_projection_binding=build.get(
                'reaction_projection_binding'),
            expected_reaction_projection_sha256=(
                build.get('reaction_projection_sha256')
                if build.get('reaction_projection_binding') is None else None),
            expected_project_id=(build['project'].get('project_uuid')
                                 or build['project'].get('name') or ''),
            workspace_project_id=build['project_id'],
            report_spec=build['contracts']['report_spec'],
            revision=revision,
        )

    @staticmethod
    def _report_workbench_error(error):
        from vcstudio.project.report_insights import redact

        return str(redact(str(error)))

    def _report_workbench_project_path(self, project_id):
        """Resolve only a unique registry-owned opaque project identity."""
        return self._report_workbench_project_record(project_id)['path']

    def _report_workbench_project_record(self, project_id):
        record = self._resolve_project_id(project_id)
        canonical = record['path']
        if not os.path.isfile(canonical):
            raise ValueError('registered project is unavailable')
        return record
