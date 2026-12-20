"""报告指纹、合同文件和提交标记校验。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from vcstudio.shared.digests import sha256_file as _sha256_file

from .report_contract import _REPORT_KINDS, _REPORT_QUALIFICATIONS, _ReportInputChanged
from .science import _method_number


class ReportEvidence:
    """报告指纹、合同文件和提交标记校验。"""
    @staticmethod
    def _method_confirmation(project) -> dict:
        check = ((project or {}).get('preparation') or {}).get('method_check') or {}
        confirmation = check.get('confirmation') or {}
        return confirmation if isinstance(confirmation, dict) else {}

    def _final_report_gate(self, project, summary):
        """Return whether ``summary`` is a deliverable adsorption-energy result."""
        rows = list((summary or {}).get('rows') or [])
        if not (summary or {}).get('has_ref'):
            return False, '未设置有效气相/逐物种参考态；当前差值不是完整吸附能'
        if not rows:
            return False, '没有吸附构型结果'
        invalid_refs = [row.get('name') for row in rows if not row.get('reference_valid')]
        if invalid_refs:
            return False, '以下构型的参考态未通过完整性校验：' + '、'.join(
                str(name or '?') for name in invalid_refs)
        incomplete = [row.get('name') for row in rows
                      if _method_number(row.get('delta_e')) is None]
        if incomplete:
            return False, '以下构型尚无有效 ΔE：' + '、'.join(
                str(name or '?') for name in incomplete)
        method = (summary or {}).get('method_consistency') or {}
        status = str(method.get('status') or 'unverified')
        if status == 'incompatible':
            return False, '能量项方法不兼容：' + '；'.join(method.get('issues') or [])
        if status != 'verified':
            confirmation = self._method_confirmation(project)
            if not (confirmation.get('confirmed')
                    and str(confirmation.get('reason') or '').strip()):
                return False, '方法证据仍为 unverified，且没有保存带理由的人工确认'
        return True, ''

    @staticmethod
    def _report_path_evidence(fed, requested):
        """Bind the operands of the Li-S pathway, excluding unrelated library entries."""
        from vcstudio.project.freeenergy import LIS_PRESET
        from vcstudio.project.report_contracts import sha256_json

        if not requested:
            return {'state': 'not_requested'}
        if not fed:
            return {'state': 'unavailable'}
        # The molecule library may contain hundreds of unrelated jobs. Only the
        # lithium reference and precipitates participate in discharge_path().
        molecules = {'S8', 'Li2S'}
        molecules.update(name for _, _, products in LIS_PRESET for name, _ in products)
        energies = fed.get('_comparison_reference_energies') or {}
        corrections = fed.get('thermo_meta') or {}
        evidence = {
            key: fed[key] for key in (
                'steps', 'pds_index', 'per_electron', 'u_l', 'mu_li',
                'thermo_corrected', 'temperature_K',
            ) if key in fed
        }
        evidence['molecular_energies'] = {
            name: energies[name] for name in molecules if name in energies}
        evidence['corrections'] = {
            name: corrections[name] for name, _, _ in LIS_PRESET if name in corrections}
        if (len(corrections) == len(evidence['corrections'])
                and fed.get('thermo_correction_fingerprint')):
            evidence['correction_sha256'] = fed['thermo_correction_fingerprint']
        method = fed.get('method_consistency') or {}
        evidence['method'] = {
            key: method[key] for key in ('status', 'ok', 'verified', 'managed')
            if key in method}
        return {'state': 'present', 'sha256': sha256_json(evidence)}

    @staticmethod
    def _legacy_report_inputs(frozen_snapshot):
        if frozen_snapshot is None:
            return False
        payload = frozen_snapshot.get('payload') or {}
        return 'workbench_inputs' not in (payload.get('adsorption_summary') or {})

    def _bind_report_scope_inputs(self, project, summary, spec, frozen_snapshot):
        """Use one scoped calculation for the model, both fingerprints and replay."""
        from vcstudio.project.report_service import _public_value

        scope = summary['_report_scope']
        rows = summary['rows']
        frozen = (frozen_snapshot or {}).get('payload') or {}
        old_summary = frozen.get('adsorption_summary') or {}
        legacy = self._legacy_report_inputs(frozen_snapshot)
        if not legacy and len(rows) != scope['input_rows']:
            # delta_e_rows ranks the entire project. An excluded minimum must
            # never affect a new scoped report or its freshness.
            minima = {}
            for row in rows:
                value = _method_number(row.get('delta_e'))
                species = row.get('species')
                if value is not None:
                    minima[species] = min(minima.get(species, value), value)
            for row in rows:
                value = _method_number(row.get('delta_e'))
                row['dd_e'] = (round(value - minima[row.get('species')], 6)
                               if value is not None else None)
                row['is_most_stable'] = row['dd_e'] == 0.0

        requested = bool(spec.options.get('include_thermochemistry'))
        if requested:
            fed, reason = self._proj_fed(project, summary)
            # This value is embedded in the frozen snapshot and its warnings
            # may also appear verbatim in the HTML, DOCX and PDF.
            fed = _public_value(self._json_safe_report_result(fed)) if fed else None
            reason = _public_value(str(reason)) if reason else None
        else:
            fed, reason = None, '当前 ReportSpec 未请求热化学校正或反应路径'
        summary['_report_path_result'] = (fed, reason)
        path_evidence = self._report_path_evidence(fed, requested)
        if legacy:
            # Older fingerprints cover only adsorption and reaction projection.
            # Recheck the authenticated, frozen pathway separately and reproduce
            # the original digest without rewriting the revision or sidecars.
            if self._report_path_evidence(frozen.get('free_energy_path'), requested) != path_evidence:
                raise ValueError('历史报告自由能路径或热校正证据已变化')
            return
        scope['workbench_inputs'] = {
            'schema': 'vcstudio.report-workbench-inputs/v1',
            'scope_sha256': scope['scope_sha256'],
            'free_energy': path_evidence,
        }
        if frozen_snapshot is not None and old_summary['workbench_inputs'] != scope['workbench_inputs']:
            raise ValueError('报告所选范围、自由能路径或热校正证据已变化')

    def _report_scientific_payload(self, project, summary) -> dict:
        """Return path-independent scientific inputs for report contracts."""
        from vcstudio.project.report_contracts import sha256_json

        summary = summary if isinstance(summary, dict) else {}
        project_root = os.path.abspath(os.path.normpath(str(
            project.get('root') or os.curdir)))
        scope_state = summary.get('_report_scope') or {}
        scoped = isinstance(scope_state, dict) and 'included_member_ids' in scope_state
        included_member_ids = set(scope_state.get('included_member_ids') or [])
        members = []
        for index, job_dir in enumerate(self._project_member_dirs(project), 1):
            manifest = self._manifest.load_manifest(job_dir) or {}
            workspace_member_id = self._workspace_job_id(job_dir, manifest)
            if scoped and workspace_member_id not in included_member_ids:
                continue
            results = manifest.get('results') or {}
            attempts = []
            for attempt in manifest.get('attempts') or []:
                if not isinstance(attempt, dict):
                    continue
                attempts.append({
                    key: attempt.get(key) for key in (
                        'n', 'round', 'job_id', 'prev_job_id', 'action',
                        'result', 'reason', 'attempt_token', 'engine')
                    if key in attempt
                })
            members.append({
                'member_id': (workspace_member_id if scoped else
                              self._portable_member_id(
                                  job_dir, project_root, index, manifest)),
                'state': manifest.get('state'),
                'scheduler_job_id': manifest.get('scheduler_job_id'),
                'attempts': attempts,
                'energy_e0_eV': results.get('energy_e0_eV'),
                'fetched_job_id': results.get('fetched_job_id'),
                'fetched_attempt_token': results.get('fetched_attempt_token'),
                'fetched_sha256': results.get('fetched_sha256') or {},
                'fetched_sizes': results.get('fetched_sizes') or {},
            })
            if 'workbench_inputs' in scope_state:
                # A recomputed calculation can have the same numeric E0 and
                # method verdict. Bind the inputs of the participating jobs
                # without exposing their locators or including excluded jobs.
                inputs = manifest.get('inputs') or {}
                members[-1]['calculation_sha256'] = sha256_json({
                    'inputs': inputs.get('sha256') or {},
                    'method': self._semantic_without_locators(
                        results.get('reference_method_signature') or {}),
                })
        reference_evidence = []
        selected_species = set(scope_state.get('selected_species') or [])
        for item in summary.get('species_reference_evidence') or []:
            if not isinstance(item, dict):
                continue
            if (scoped and selected_species
                    and str(item.get('species') or '') not in selected_species):
                continue
            reference_evidence.append({
                key: item.get(key) for key in (
                    'species', 'state', 'energy', 'valid', 'reference_valid',
                    'cache_refresh_needed', 'sha256', 'fingerprint', 'note')
                if key in item
            })
        confirmation = self._method_confirmation(project)
        return self._json_safe_report_result({
            'project_id': project.get('project_uuid') or project.get('name'),
            **({'workbench_inputs': scope_state['workbench_inputs']}
               if 'workbench_inputs' in scope_state else {}),
            'members': members,
            'slab': summary.get('slab'),
            'ref': summary.get('ref'),
            'has_ref': bool(summary.get('has_ref')),
            'reference_mode': summary.get('reference_mode'),
            'species_reference_evidence': reference_evidence,
            'method_consistency': summary.get('method_consistency') or {},
            'method_confirmation': {
                key: confirmation.get(key) for key in (
                    'confirmed', 'reason', 'scope', 'confirmed_by',
                    'evidence_refs', 'allowed_claims') if key in confirmation
            },
            'rows': [{
                key: row.get(key) for key in (
                    'configuration_id', 'job_id', 'name', 'species', 'state',
                    'e_config', 'e_slab', 'e_ref', 'delta_e', 'dd_e',
                    'reference_valid', 'reference_state', 'method_status',
                    'note') if key in row
            } for row in (summary.get('rows') or [])],
        })

    def _report_scientific_fingerprint(self, project, summary) -> str:
        payload = self._report_scientific_payload(project, summary)
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False).encode('utf-8')
        return hashlib.sha256(encoded).hexdigest()

    def _report_input_fingerprint(self, project, summary) -> str:
        """Bind a final report to member attempts, downloaded files and ΔE rows."""
        summary = summary if isinstance(summary, dict) else {}
        scope_state = summary.get('_report_scope') or {}
        scoped = isinstance(scope_state, dict) and 'included_member_ids' in scope_state
        included_member_ids = set(scope_state.get('included_member_ids') or [])
        members = []
        for job_dir in self._project_member_dirs(project):
            manifest = self._manifest.load_manifest(job_dir) or {}
            if (scoped and self._workspace_job_id(job_dir, manifest)
                    not in included_member_ids):
                continue
            results = manifest.get('results') or {}
            attempts = manifest.get('attempts') or []
            members.append({
                'dir': os.path.abspath(os.path.normpath(str(job_dir))),
                'state': manifest.get('state'),
                'job_id': manifest.get('scheduler_job_id'),
                'attempt': attempts[-1] if attempts else None,
                'energy_e0_eV': results.get('energy_e0_eV'),
                'fetched_job_id': results.get('fetched_job_id'),
                'fetched_remote_dir': results.get('fetched_remote_dir'),
                'fetched_sha256': results.get('fetched_sha256') or {},
            })
        reference_evidence = summary.get('species_reference_evidence') or []
        selected_species = set(scope_state.get('selected_species') or [])
        if scoped and selected_species:
            reference_evidence = [
                item for item in reference_evidence
                if isinstance(item, dict)
                and str(item.get('species') or '') in selected_species
            ]
        payload = {
            'project': project.get('project_uuid') or project.get('name'),
            **({'workbench_inputs': scope_state['workbench_inputs']}
               if 'workbench_inputs' in scope_state else {}),
            'members': members,
            'reference_mode': summary.get('reference_mode'),
            'species_reference_evidence': reference_evidence,
            'method_consistency': summary.get('method_consistency') or {},
            'method_confirmation': self._method_confirmation(project),
            'rows': [{
                'name': row.get('name'), 'species': row.get('species'),
                'delta_e': row.get('delta_e'), 'dd_e': row.get('dd_e'),
                'reference_job': row.get('reference_job'),
                'reference_valid': row.get('reference_valid'),
            } for row in (summary.get('rows') or [])],
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), default=str).encode('utf-8')
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def _validated_report_contract_refs(cls, contracts, kind, *, require_sidecars=False) -> dict:
        """Validate marker contract references; empty remains legacy-compatible."""
        refs = cls._json_safe_report_result(contracts or {})
        if not isinstance(refs, dict):
            raise TypeError('报告 contracts 必须为对象')
        if not refs:
            return {}
        expected = {
            'spec': 'vcstudio.report-spec/v1',
            'snapshot': 'vcstudio.report-snapshot/v1',
            'validation': 'vcstudio.report-validation/v1',
        }
        if set(refs) != set(expected):
            missing = sorted(set(expected) - set(refs))
            unknown = sorted(set(refs) - set(expected))
            detail = []
            if missing:
                detail.append('缺少 ' + '、'.join(missing))
            if unknown:
                detail.append('未知 ' + '、'.join(unknown))
            raise ValueError('报告 contracts 不完整：' + '；'.join(detail))
        normalized = {}
        for key, schema in expected.items():
            record = refs.get(key)
            if not isinstance(record, dict):
                raise TypeError(f'报告 contract {key} 必须为对象')
            if str(record.get('schema') or '') != schema:
                raise ValueError(f'报告 contract {key} schema 无效')
            digest = str(record.get('sha256') or '').strip().lower()
            if not re.fullmatch(r'[0-9a-f]{64}', digest):
                raise ValueError(f'报告 contract {key} sha256 无效')
            normalized[key] = dict(record)
            normalized[key]['sha256'] = digest
            if require_sidecars:
                sidecar = str(record.get('path') or '').strip()
                file_digest = str(record.get('file_sha256') or '').strip().lower()
                size = record.get('size')
                if (not sidecar or os.path.basename(sidecar) != sidecar
                        or sidecar in {'.', '..'}):
                    raise ValueError(f'报告 contract {key} sidecar 路径无效')
                if not re.fullmatch(r'[0-9a-f]{64}', file_digest):
                    raise ValueError(f'报告 contract {key} file_sha256 无效')
                if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                    raise ValueError(f'报告 contract {key} size 无效')
                normalized[key]['path'] = sidecar
                normalized[key]['file_sha256'] = file_digest
                normalized[key]['size'] = size
        validation = normalized['validation']
        status = str(validation.get('status') or '').strip().lower()
        final_allowed = validation.get('final_allowed')
        if status not in {'passed', 'passed_with_warnings', 'blocked', 'unknown'}:
            raise ValueError('报告 validation status 无效')
        if not isinstance(final_allowed, bool):
            raise TypeError('报告 validation final_allowed 必须为布尔值')
        if kind == 'final' and (
                status not in {'passed', 'passed_with_warnings'}
                or final_allowed is not True):
            raise ValueError('最终报告 marker 缺少通过且 final_allowed=true 的验证')
        if kind != 'final' and final_allowed is True:
            raise ValueError('非最终报告 marker 不得声明 final_allowed=true')
        if require_sidecars:
            report_model_digest = str(
                validation.get('report_model_sha256') or '').strip().lower()
            if not re.fullmatch(r'[0-9a-f]{64}', report_model_digest):
                raise ValueError('报告 validation report_model_sha256 无效')
            normalized['validation']['report_model_sha256'] = report_model_digest
        return normalized

    @staticmethod
    def _validate_report_contract_sidecars(files, contracts, *, kind,
                                             scientific_fingerprint,
                                             scientific_qualification,
                                             report_model_sha256) -> dict:
        """Validate full sidecar bytes, semantic digests, and cross-bindings."""
        from vcstudio.project.report_contracts import (
            ReportSnapshot,
            ReportSpec,
            ValidationResult,
            validate_bindings,
        )

        payloads = {}
        for key, record in contracts.items():
            sidecar_path = str((files or {}).get(f'contract_{key}') or '')
            if not sidecar_path or not os.path.isfile(sidecar_path):
                raise RuntimeError(
                    f'报告标记落盘失败：缺少 contract {key} sidecar')
            if os.path.basename(sidecar_path) != str(record.get('path') or ''):
                raise RuntimeError(
                    f'报告标记落盘失败：contract {key} 路径不一致')
            if _sha256_file(sidecar_path) != str(record.get('file_sha256') or ''):
                raise RuntimeError(
                    f'报告标记落盘失败：contract {key} 文件哈希不一致')
            if os.path.getsize(sidecar_path) != record.get('size'):
                raise RuntimeError(
                    f'报告标记落盘失败：contract {key} 文件大小不一致')
            try:
                with open(sidecar_path, 'r', encoding='utf-8') as handle:
                    payload = json.load(handle)
            except Exception as exc:                     # noqa: BLE001
                raise RuntimeError(
                    f'报告标记落盘失败：contract {key} 无法解析：{exc}') from exc
            if not isinstance(payload, dict):
                raise RuntimeError(
                    f'报告标记落盘失败：contract {key} 必须为对象')
            payloads[key] = payload

        try:
            spec = ReportSpec.from_mapping(payloads['spec'])
            snapshot = ReportSnapshot.from_mapping(payloads['snapshot'], spec=spec)
            validation = ValidationResult.from_mapping(
                payloads['validation'], spec=spec, snapshot=snapshot)
            validate_bindings(spec, snapshot, validation)
        except Exception as exc:                         # noqa: BLE001
            raise RuntimeError(
                f'报告标记落盘失败：contract 绑定或内容无效：{exc}') from exc

        semantic = {
            'spec': spec.semantic_sha256,
            'snapshot': snapshot.semantic_sha256,
            'validation': validation.semantic_sha256,
        }
        for key, digest in semantic.items():
            if digest != contracts[key]['sha256']:
                raise RuntimeError(
                    f'报告标记落盘失败：contract {key} 语义哈希不一致')
        if snapshot.input_fingerprint != scientific_fingerprint:
            raise RuntimeError('报告标记落盘失败：snapshot 输入指纹不一致')
        declared_snapshot_input = str(
            contracts['snapshot'].get('input_fingerprint') or '')
        if declared_snapshot_input and declared_snapshot_input != scientific_fingerprint:
            raise RuntimeError('报告标记落盘失败：snapshot ref 输入指纹不一致')
        if validation.effective_kind != kind:
            raise RuntimeError('报告标记落盘失败：validation 科学状态不一致')
        if validation.scientific_qualification != scientific_qualification:
            raise RuntimeError('报告标记落盘失败：validation 科学资格不一致')
        if validation.report_model_sha256 != report_model_sha256:
            raise RuntimeError('报告标记落盘失败：validation 正文指纹不一致')
        validation_ref = contracts['validation']
        if (str(validation_ref.get('status') or '') != validation.status
                or validation_ref.get('final_allowed') is not validation.final_allowed
                or validation_ref.get('report_model_sha256')
                != validation.report_model_sha256):
            raise RuntimeError('报告标记落盘失败：validation ref 元数据不一致')
        return payloads

    @classmethod
    def _validate_report_manifest(cls, path, *, kind, model_sha256,
                                  scientific_fingerprint, contracts,
                                  scientific_qualification, files,
                                  report_model_sha256, revision=None) -> dict:
        """Validate the committed manifest before it may anchor a ready marker."""
        manifest_path = str(path or '')
        if not manifest_path or not os.path.isfile(manifest_path):
            raise RuntimeError('报告标记落盘失败：manifest 不存在或不可读')
        try:
            with open(manifest_path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
        except Exception as exc:                            # noqa: BLE001
            raise RuntimeError(f'报告标记落盘失败：manifest 无法解析：{exc}') from exc
        if not isinstance(payload, dict):
            raise RuntimeError('报告标记落盘失败：manifest 必须为对象')
        if str(payload.get('schema') or '') != 'vcstudio.paper-report.bundle/v2':
            raise RuntimeError('报告标记落盘失败：manifest schema 无效')
        if str(payload.get('artifact_status') or '') != 'complete':
            raise RuntimeError('报告标记落盘失败：manifest 未声明 complete')
        for field in ('report_kind', 'scientific_status'):
            if str(payload.get(field) or '').strip().lower() != kind:
                raise RuntimeError('报告标记落盘失败：manifest 科学状态不一致')
        if (str(payload.get('scientific_qualification') or '').strip().lower()
                != scientific_qualification):
            raise RuntimeError('报告标记落盘失败：manifest 科学资格不一致')
        declared_model = str(payload.get('model_sha256') or '').strip().lower()
        expected_model = str(model_sha256 or '').strip().lower()
        if (not re.fullmatch(r'[0-9a-f]{64}', declared_model)
                or not re.fullmatch(r'[0-9a-f]{64}', expected_model)
                or declared_model != expected_model):
            raise RuntimeError('报告标记落盘失败：manifest model_sha256 不一致')
        declared_report_model = str(
            payload.get('report_model_sha256') or '').strip().lower()
        expected_report_model = str(report_model_sha256 or '').strip().lower()
        if (not re.fullmatch(r'[0-9a-f]{64}', declared_report_model)
                or not re.fullmatch(r'[0-9a-f]{64}', expected_report_model)
                or declared_report_model != expected_report_model):
            raise RuntimeError(
                '报告标记落盘失败：manifest report_model_sha256 不一致')
        model_path = str((files or {}).get('model') or '')
        model_record = payload.get('model_file')
        if (not model_path or not os.path.isfile(model_path)
                or not isinstance(model_record, dict)):
            raise RuntimeError('报告标记落盘失败：冻结 model sidecar 缺失')
        if os.path.basename(model_path) != str(model_record.get('path') or ''):
            raise RuntimeError('报告标记落盘失败：model sidecar 路径不一致')
        model_file_sha256 = _sha256_file(model_path)
        if (model_file_sha256 != str(model_record.get('sha256') or '').lower()
                or model_file_sha256 != expected_model
                or os.path.getsize(model_path) != model_record.get('size')):
            raise RuntimeError('报告标记落盘失败：model sidecar 哈希或大小不一致')
        try:
            with open(model_path, 'rb') as handle:
                frozen_model_bytes = handle.read()
            frozen_model = json.loads(frozen_model_bytes.decode('utf-8'))
        except Exception as exc:                         # noqa: BLE001
            raise RuntimeError(
                f'报告标记落盘失败：model sidecar 无法解析：{exc}') from exc
        if not isinstance(frozen_model, dict):
            raise RuntimeError('报告标记落盘失败：model sidecar 必须为对象')
        try:
            canonical_model_bytes = json.dumps(
                frozen_model, ensure_ascii=False, sort_keys=True,
                separators=(',', ':'), allow_nan=False).encode('utf-8')
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f'报告标记落盘失败：model sidecar 不是规范 JSON：{exc}') from exc
        if (canonical_model_bytes != frozen_model_bytes
                or hashlib.sha256(canonical_model_bytes).hexdigest()
                != expected_model):
            raise RuntimeError('报告标记落盘失败：model sidecar 不是规范冻结模型')
        try:
            from vcstudio.project.paper_report import frozen_report_content_sha256

            frozen_report_model = frozen_report_content_sha256(frozen_model)
        except Exception as exc:                         # noqa: BLE001
            raise RuntimeError(
                f'报告标记落盘失败：model sidecar 正文投影无法复算：{exc}') from exc
        if frozen_report_model != expected_report_model:
            raise RuntimeError(
                '报告标记落盘失败：model sidecar 正文指纹与 validation 不一致')
        declared_input = str(payload.get('input_fingerprint') or '').strip().lower()
        if (not re.fullmatch(r'[0-9a-f]{64}', declared_input)
                or declared_input != scientific_fingerprint):
            raise RuntimeError('报告标记落盘失败：manifest 输入指纹不一致')
        declared_contracts = payload.get('contracts')
        if not isinstance(declared_contracts, dict):
            raise RuntimeError('报告标记落盘失败：manifest contracts 无效')
        if declared_contracts != contracts:
            raise RuntimeError('报告标记落盘失败：manifest contracts 不一致')
        if revision is not None:
            declared_revision = payload.get('revision')
            expected_revision = cls._json_safe_report_result(revision)
            if declared_revision != expected_revision:
                raise RuntimeError('报告标记落盘失败：manifest revision 不一致')

        report_files = {
            fmt: str(value) for fmt, value in (files or {}).items()
            if fmt in {'html', 'docx', 'pdf'}
        }
        declared_formats = payload.get('formats')
        declared_files = payload.get('files')
        if (not isinstance(declared_formats, list)
                or set(map(str, declared_formats)) != set(report_files)
                or not isinstance(declared_files, dict)
                or set(declared_files) != set(report_files)):
            raise RuntimeError('报告标记落盘失败：manifest 格式清单不一致')
        for fmt, report_path in report_files.items():
            record = declared_files.get(fmt)
            if not isinstance(record, dict):
                raise RuntimeError(
                    f'报告标记落盘失败：manifest 文件记录 {fmt} 无效')
            if os.path.basename(report_path) != str(record.get('path') or ''):
                raise RuntimeError(
                    f'报告标记落盘失败：manifest 文件路径 {fmt} 不一致')
            if (_sha256_file(report_path) != str(record.get('sha256') or '').lower()
                    or os.path.getsize(report_path) != record.get('size')):
                raise RuntimeError(
                    f'报告标记落盘失败：manifest 文件记录 {fmt} 不一致')
        return payload

    def _persist_blocked_report_marker(self, project, summary, reason, files):
        """Compatibility wrapper: new diagnostic artifacts use the canonical marker."""
        return self._persist_report_marker(
            project, summary, files, kind='diagnostic', reason=reason)

    def _persist_report_marker(self, project, summary, files, *, kind='final',
                               reason='', figures_dir=None, model_sha256=None,
                               report_model_sha256=None,
                               contracts=None, scientific_qualification=None,
                               manifest=None, project_path=None,
                               expected_input_fingerprint=None,
                               expected_scientific_fingerprint=None,
                               expected_reaction_projection_binding=None,
                               expected_reaction_projection_sha256=None,
                               expected_project_id=None,
                               workspace_project_id=None, report_spec=None,
                               revision=None):
        """Atomically persist one canonical report artifact marker.

        ``kind`` is the scientific status; successful persistence only proves
        that files exist and match their hashes.  These axes must remain
        independent so a diagnostic artifact can never be displayed as final.
        """
        kind = str(kind or '').strip().lower()
        if kind not in _REPORT_KINDS:
            raise ValueError('报告 marker kind 必须为 final、diagnostic 或 draft')
        qualification = str(scientific_qualification or (
            'adsorption_result_verified' if kind == 'final' else 'diagnostic'
        )).strip().lower()
        if qualification not in _REPORT_QUALIFICATIONS:
            raise ValueError('报告 scientific_qualification 无效')
        if kind == 'final' and qualification == 'diagnostic':
            raise ValueError('最终报告不能使用 diagnostic 科学资格')
        if kind != 'final' and qualification != 'diagnostic' and not contracts:
            raise ValueError('无 contract 的非最终报告只能使用 diagnostic 科学资格')
        if kind == 'final' and not contracts:
            raise ValueError('最终报告 marker 必须包含完整 contract 链与 manifest')
        normalized_contracts = self._validated_report_contract_refs(
            contracts, kind, require_sidecars=bool(contracts))

        with self._report_marker_lock:
            current_project = project
            current_summary = summary
            if project_path:
                current_project = self._load_project_for_path(str(project_path).strip())
                if current_project is None:
                    raise _ReportInputChanged('报告已生成但项目在落盘前被移动或删除，未登记产物')
                current_summary = self._adsorption.delta_e_rows(current_project)
            current_project_id = str(
                current_project.get('project_uuid') or current_project.get('name') or '')
            if expected_project_id and current_project_id != str(expected_project_id):
                raise _ReportInputChanged('报告已生成但项目身份已变化，未登记产物')
            if report_spec is not None:
                if not str(workspace_project_id or '').strip():
                    raise _ReportInputChanged(
                        '报告已生成但缺少工作台项目身份，未登记 scoped 产物')
                try:
                    current_summary = self._report_workbench_scope_summary(
                        {
                            'project': current_project,
                            'project_id': str(workspace_project_id),
                        },
                        current_summary,
                        report_spec,
                    )
                except Exception as exc:                 # noqa: BLE001 scope CAS boundary
                    raise _ReportInputChanged(
                        f'报告生成期间冻结范围无法重放，产物未登记：{exc}') from exc
            current_reaction_projection_binding = None
            legacy_reaction_projection_sha256 = ''
            reaction_binding_sha256 = ''
            legacy_reaction_fingerprint = False
            if expected_reaction_projection_binding is not None:
                if not str(workspace_project_id or '').strip():
                    raise _ReportInputChanged(
                        '报告已生成但缺少 reaction projection 项目身份，未登记产物')
                try:
                    expected_reaction_binding = (
                        self._validated_reaction_projection_binding(
                            expected_reaction_projection_binding))
                    current_reaction_projection_binding = (
                        self._current_reaction_projection_binding(
                            current_project, workspace_project_id))
                except Exception as exc:                 # noqa: BLE001 CAS fail closed
                    raise _ReportInputChanged(
                        '报告生成期间 canonical reaction projection 无法重放，'
                        f'产物未登记：{exc}') from exc
                if current_reaction_projection_binding != expected_reaction_binding:
                    raise _ReportInputChanged(
                        '报告生成期间 canonical reaction projection 已变化，产物未登记')
                reaction_binding_sha256 = current_reaction_projection_binding[
                    'sha256']
                if expected_reaction_projection_sha256 is not None:
                    redundant_hash = str(
                        expected_reaction_projection_sha256 or '').strip().lower()
                    if redundant_hash != reaction_binding_sha256:
                        raise _ReportInputChanged(
                            '报告 reaction projection 兼容绑定与版本化绑定不一致')
            elif expected_reaction_projection_sha256 is not None:
                expected_reaction_hash = str(
                    expected_reaction_projection_sha256 or '').strip().lower()
                if not re.fullmatch(r'[0-9a-f]{64}', expected_reaction_hash):
                    raise _ReportInputChanged(
                        '报告 reaction projection 绑定为空或无效，产物未登记')
                if not str(workspace_project_id or '').strip():
                    raise _ReportInputChanged(
                        '报告已生成但缺少 reaction projection 项目身份，未登记产物')
                current_binding = self._current_reaction_projection_binding(
                    current_project, workspace_project_id)
                if expected_reaction_hash == current_binding['sha256']:
                    current_reaction_projection_binding = current_binding
                    reaction_binding_sha256 = current_binding['sha256']
                elif (current_binding.get('state') == 'present'
                      and expected_reaction_hash
                      == current_binding.get('source_projection_sha256')):
                    # Read compatibility for the short-lived present-only marker
                    # shape.  Empty values are rejected above and can never mean
                    # a bound absence state.
                    legacy_reaction_projection_sha256 = expected_reaction_hash
                    reaction_binding_sha256 = expected_reaction_hash
                    legacy_reaction_fingerprint = True
                else:
                    raise _ReportInputChanged(
                        '报告生成期间 canonical reaction projection 已变化，产物未登记')
            current_input_fingerprint = self._bind_reaction_projection_fingerprint(
                self._report_input_fingerprint(current_project, current_summary),
                reaction_binding_sha256,
                legacy_present=legacy_reaction_fingerprint)
            current_scientific_fingerprint = (
                self._bind_reaction_projection_fingerprint(
                    self._report_scientific_fingerprint(
                        current_project, current_summary),
                    reaction_binding_sha256,
                    legacy_present=legacy_reaction_fingerprint))
            if (expected_input_fingerprint
                    and current_input_fingerprint != expected_input_fingerprint):
                raise _ReportInputChanged('报告生成期间作业或结果已变化，产物未登记；请重新生成')
            if (expected_scientific_fingerprint
                    and current_scientific_fingerprint
                    != expected_scientific_fingerprint):
                raise _ReportInputChanged('报告生成期间科学输入已变化，产物未登记；请重新生成')
            if kind == 'final':
                eligible, gate_reason = self._final_report_gate(
                    current_project, current_summary)
                if not eligible:
                    raise _ReportInputChanged(
                        '报告生成期间最终门禁已变化，产物未登记：' + gate_reason)

            items = (files.items() if isinstance(files, dict)
                     else ((None, path) for path in files))
            by_format = {}
            for declared_format, raw_path in items:
                if not raw_path or not os.path.isfile(str(raw_path)):
                    continue
                output_path = os.path.abspath(str(raw_path))
                suffix = str(declared_format or '').strip().lower()
                if not suffix:
                    suffix = (os.path.splitext(output_path)[1].lower().lstrip('.')
                              or 'file')
                by_format[suffix] = output_path
            if not by_format:
                raise RuntimeError('报告标记落盘失败：没有可读的报告文件')
            if not {'html', 'docx', 'pdf'}.intersection(by_format):
                raise RuntimeError('报告标记落盘失败：没有可读的报告产物格式')
            manifest_path = os.path.abspath(str(
                manifest or by_format.get('manifest') or '')) if (
                    manifest or by_format.get('manifest')) else ''
            marker_manifest = by_format.get('manifest')
            if manifest_path and (not marker_manifest
                                  or os.path.normcase(os.path.abspath(marker_manifest))
                                  != os.path.normcase(manifest_path)):
                raise RuntimeError(
                    '报告标记落盘失败：manifest 未包含在哈希绑定文件中')
            if kind == 'final' and not manifest_path:
                raise RuntimeError('报告标记落盘失败：最终报告缺少 manifest')
            if normalized_contracts:
                normalized_report_model_sha256 = str(
                    report_model_sha256 or '').strip().lower()
                if not re.fullmatch(r'[0-9a-f]{64}', normalized_report_model_sha256):
                    raise RuntimeError(
                        '报告标记落盘失败：缺少有效 report_model_sha256')
                self._validate_report_contract_sidecars(
                    by_format, normalized_contracts, kind=kind,
                    scientific_fingerprint=current_scientific_fingerprint,
                    scientific_qualification=qualification,
                    report_model_sha256=normalized_report_model_sha256)
            else:
                normalized_report_model_sha256 = ''
            if normalized_contracts or manifest_path:
                self._validate_report_manifest(
                    manifest_path, kind=kind, model_sha256=model_sha256,
                    scientific_fingerprint=current_scientific_fingerprint,
                    contracts=normalized_contracts,
                    scientific_qualification=qualification, files=by_format,
                    report_model_sha256=normalized_report_model_sha256,
                    revision=revision)
            hashes = {fmt: _sha256_file(path) for fmt, path in by_format.items()}
            primary = (by_format.get('pdf') or by_format.get('html')
                       or next(iter(by_format.values())))
            generated_at = time.strftime('%Y-%m-%dT%H:%M:%S')
            marker = {
                'schema': 'vcstudio.report-marker/v2',
                'generated_at': generated_at,
                'input_fingerprint': current_input_fingerprint,
                'scientific_fingerprint': current_scientific_fingerprint,
                'artifact_status': 'ready',
                'kind': kind,
                'scientific_status': kind,
                'scientific_qualification': qualification,
                'gate_reason': str(reason or ''),
                'file': primary,                         # 旧界面只读兼容
                'report_sha256': _sha256_file(primary),
                'files': by_format,
                'sha256': hashes,
                'report_hashes': hashes,                 # 旧自动报告 marker 兼容
                'figures_dir': os.path.abspath(str(
                    figures_dir or os.path.dirname(primary))),
                'model_sha256': str(model_sha256 or ''),
                'report_model_sha256': normalized_report_model_sha256,
                'contracts': normalized_contracts,
                'manifest': (os.path.abspath(manifest_path)
                             if manifest_path else ''),
                'workspace_project_id': str(workspace_project_id or ''),
                'revision': self._json_safe_report_result(revision or {}),
            }
            if current_reaction_projection_binding is not None:
                marker['reaction_projection_binding'] = (
                    current_reaction_projection_binding)
                marker['reaction_projection_sha256'] = (
                    current_reaction_projection_binding['sha256'])
            elif legacy_reaction_projection_sha256:
                marker['reaction_projection_sha256'] = (
                    legacy_reaction_projection_sha256)
            root = current_project.get('root') or os.path.dirname(primary)
            persisted = dict(current_project)
            persisted['autopilot_report'] = marker
            if kind == 'draft':
                persisted.pop('autopilot_report_done', None)
            else:
                persisted['autopilot_report_done'] = generated_at
            persisted.pop('autopilot_report_blocked', None)
            try:
                self._adsorption.save_project(root, persisted)
            except Exception as exc:                     # noqa: BLE001
                raise RuntimeError(f'报告标记落盘失败：{exc}') from exc
            current_project['autopilot_report'] = marker
            if kind == 'draft':
                current_project.pop('autopilot_report_done', None)
            else:
                current_project['autopilot_report_done'] = generated_at
            current_project.pop('autopilot_report_blocked', None)
            if project is not current_project:
                project['autopilot_report'] = marker
                if kind == 'draft':
                    project.pop('autopilot_report_done', None)
                else:
                    project['autopilot_report_done'] = generated_at
                project.pop('autopilot_report_blocked', None)
            return marker
