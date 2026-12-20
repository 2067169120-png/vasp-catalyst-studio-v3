"""单项目报告的冻结合同、可见模型和图表。"""
from __future__ import annotations

import copy
import os
from collections.abc import Mapping
from datetime import datetime, timezone

from .science import _method_number


class ReportModelBuilder:
    """单项目报告的冻结合同、可见模型和图表。"""
    def _project_report_contracts(self, proj, project_path, summary, fed, *,
                                  requested_kind, report_kind, formats,
                                  eligible_final, gate_reason,
                                  report_model_sha256, report_spec=None,
                                  reaction_view=None,
                                  reaction_projection_binding=None):
        """Freeze the report request, scientific snapshot and gate decision."""
        from vcstudio.project.report_contracts import (
            ClaimRecord,
            ReportSnapshot,
            ReportSpec,
            ValidationCheck,
            ValidationResult,
            validate_bindings,
        )

        generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        project_fingerprint = self._report_scientific_fingerprint(proj, summary)
        reaction_binding = (
            self._validated_reaction_projection_binding(
                reaction_projection_binding)
            if reaction_projection_binding is not None else None)
        reaction_binding_sha256 = str(
            (reaction_binding or {}).get('sha256') or '')
        reaction_projection_sha256 = str(
            (reaction_binding or {}).get('source_projection_sha256') or '')
        input_fingerprint = self._bind_reaction_projection_fingerprint(
            project_fingerprint, reaction_binding_sha256)
        member_dirs = self._project_member_dirs(proj)
        project_root = os.path.abspath(os.path.normpath(str(
            proj.get('root') or os.path.dirname(str(project_path)))))
        resolved_jobs = []
        for index, path in enumerate(member_dirs, 1):
            manifest = self._manifest.load_manifest(path) or {}
            resolved_jobs.append(
                self._workspace_job_id(path, manifest)
                if report_spec is not None else
                self._portable_member_id(path, project_root, index, manifest))
        if report_spec is None:
            project_id = str(
                proj.get('project_uuid') or proj.get('name') or 'project')
            spec = ReportSpec(
                requested_kind=requested_kind,
                audience='researcher',
                locale='zh-CN',
                formats=tuple(formats),
                scope={
                    'kind': 'project',
                    'project_ids': [project_id],
                    'job_ids': resolved_jobs,
                },
                policy_refs=({
                    'id': 'project-final-report-gate',
                    'version': '1',
                },),
                created_at_utc=generated_at,
            )
        else:
            source_spec = (report_spec if isinstance(report_spec, ReportSpec)
                           else ReportSpec.from_mapping(report_spec))
            if source_spec.requested_kind != requested_kind:
                raise ValueError('工作台 ReportSpec.requested_kind 与报告请求不一致')
            if tuple(source_spec.formats) != tuple(formats):
                raise ValueError('工作台 ReportSpec.formats 与渲染格式不一致')
            project_ids = list(source_spec.scope.get('project_ids') or [])
            if len(project_ids) != 1:
                raise ValueError('单项目报告必须绑定恰好一个 opaque project_id')
            project_id = str(project_ids[0])
            spec = ReportSpec(
                preset_id=source_spec.preset_id,
                requested_kind=source_spec.requested_kind,
                audience=source_spec.audience,
                locale=source_spec.locale,
                formats=source_spec.formats,
                scope=source_spec.scope,
                outline=source_spec.outline,
                theme_id=source_spec.theme_id,
                template_ref={
                    'id': f'vcstudio-{source_spec.theme_id}',
                    'version': '1',
                },
                policy_refs=({
                    'id': 'project-final-report-gate',
                    'version': '1',
                },),
                options=source_spec.options,
                created_at_utc=generated_at,
            )
        source = {
            'source_id': f'project:{project_id}',
            'kind': 'project_scientific_projection',
            'schema': 'vcstudio.report-project-projection/v1',
            # The registry resolves this ID. A raw project.yaml locator would
            # disclose a local path and describe bytes different from this digest.
            'sha256': project_fingerprint,
        }
        sources = [source]
        if reaction_binding is not None:
            sources.append({
                'source_id': f'reaction-projection-binding:{project_id}',
                'kind': 'canonical_reaction_domain_projection_binding',
                'schema': reaction_binding['schema'],
                'state': reaction_binding['state'],
                'sha256': reaction_binding['sha256'],
            })
        if reaction_projection_sha256:
            sources.append({
                'source_id': f'reaction-projection:{project_id}',
                'kind': 'canonical_reaction_domain_projection',
                'schema': str((reaction_view or {}).get(
                    'source_projection_schema') or ''),
                'sha256': reaction_projection_sha256,
            })
        scope_state = ((summary or {}).get('_report_scope')
                       if isinstance(summary, dict) else {}) or {}
        if report_spec is not None:
            selected_configuration_ids = list(
                scope_state.get('selected_configuration_ids') or [])
            dependency_job_ids = list(
                scope_state.get('dependency_job_ids') or [])
            excluded_configuration_ids = list(
                scope_state.get('excluded_configuration_ids') or [])
            resolved_jobs = list(dict.fromkeys(
                [*dependency_job_ids, *selected_configuration_ids]))
        else:
            selected_configuration_ids = list(resolved_jobs)
            dependency_job_ids = []
            excluded_configuration_ids = []
        resolved_scope = {
            'project_ids': [project_id],
            'scope_sha256': self._report_scope_sha256(spec),
            # ``job_ids`` is retained for v1 readers, but now means exactly the
            # members whose bytes participate in this frozen snapshot.
            'job_ids': resolved_jobs,
            'requested_job_ids': list(spec.scope.get('job_ids') or []),
            'requested_configuration_ids': list(
                spec.scope.get('configuration_ids') or []),
            'selected_configuration_ids': selected_configuration_ids,
            'dependency_job_ids': dependency_job_ids,
            'excluded_configuration_ids': excluded_configuration_ids,
            'species': list(spec.scope.get('species') or []),
            'configuration_ids': list(
                spec.scope.get('configuration_ids') or []),
            'stable_only': bool(spec.scope.get('stable_only')),
            'include_failed': bool(spec.scope.get('include_failed')),
            'selected_rows': len((summary or {}).get('rows') or []),
        }
        scientific_payload = self._report_scientific_payload(proj, summary)
        if report_spec is not None:
            payload_member_ids = [
                str(item.get('member_id') or '')
                for item in scientific_payload.get('members') or []
                if isinstance(item, dict) and item.get('member_id')
            ]
            payload_configuration_ids = [
                str(item.get('configuration_id') or item.get('job_id') or '')
                for item in scientific_payload.get('rows') or []
                if isinstance(item, dict)
                and (item.get('configuration_id') or item.get('job_id'))
            ]
            if (sorted(payload_member_ids) != sorted(resolved_jobs)
                    or len(payload_member_ids) != len(scientific_payload['members'])):
                raise RuntimeError(
                    'ReportSnapshot payload members 与 resolved_scope.job_ids 不一致')
            if (sorted(payload_configuration_ids) != sorted(selected_configuration_ids)
                    or len(payload_configuration_ids) != len(scientific_payload['rows'])):
                raise RuntimeError(
                    'ReportSnapshot payload rows 与 selected_configuration_ids 不一致')
        snapshot = ReportSnapshot(
            spec_sha256=spec.semantic_sha256,
            input_fingerprint=input_fingerprint,
            created_at_utc=generated_at,
            resolved_scope=resolved_scope,
            sources=tuple(sources),
            payload={
                'project': {
                    'project_id': project_id,
                    'name': str(proj.get('name') or ''),
                },
                'adsorption_summary': scientific_payload,
                'free_energy_path': self._json_safe_report_result(fed or {}),
                'reaction_workbench': self._json_safe_report_result({
                    'graph': (reaction_view or {}).get('graph'),
                    'ledger': (reaction_view or {}).get('ledger'),
                    'condition_revision': (reaction_view or {}).get(
                        'condition_revision'),
                    'frozen_network': (reaction_view or {}).get('frozen_network'),
                    'report_binding': (reaction_view or {}).get('report_binding'),
                } if reaction_view else {}),
            },
            evidence={
                'final_report_gate': {
                    'eligible': bool(eligible_final),
                    'reason': str(gate_reason or ''),
                },
                'method_consistency': self._json_safe_report_result(
                    (summary or {}).get('method_consistency') or {}),
                'method_confirmation': self._json_safe_report_result(
                    self._method_confirmation(proj)),
                'reaction_binding': self._json_safe_report_result({
                    'projection_binding': reaction_binding,
                    'source_projection_sha256': reaction_projection_sha256 or None,
                    'graph_sha256': ((reaction_view or {}).get('graph') or {}).get(
                        'graph_sha256'),
                    'ledger_sha256': ((reaction_view or {}).get('ledger') or {}).get(
                        'ledger_sha256'),
                    'condition_revision_sha256': (
                        ((reaction_view or {}).get('condition_revision') or {}).get(
                            'revision_sha256')),
                    'frozen_network_sha256': (
                        ((reaction_view or {}).get('frozen_network') or {}).get(
                            'frozen_network_sha256')),
                    'artifact_status': (reaction_view or {}).get('artifact_status'),
                    'scientific_status': (reaction_view or {}).get(
                        'scientific_status'),
                }),
            },
        )
        english = spec.locale == 'en-US'
        gate_check = ValidationCheck(
            id='adsorption-result-delivery-gate',
            status='pass' if eligible_final else 'fail',
            severity='blocking',
            required=True,
            message=(
                ('Reference-state, adsorption-energy, and method evidence satisfy '
                 'the adsorption-result delivery gate.'
                 if english else '参考态、吸附能与方法证据满足吸附结果交付门槛。')
                if eligible_final else
                ('The final-report delivery gate is blocked; inspect the bound '
                 'snapshot evidence.' if english else
                 str(gate_reason or '最终报告门禁未通过'))
            ),
            evidence_refs=('snapshot:evidence/final_report_gate',),
            remediation=(None if eligible_final else
                         ('Complete reference-state, numeric Delta E, and method-'
                          'comparability evidence, then validate again.'
                          if english else
                          '补齐参考态、有效 ΔE 与方法一致性证据后重新验证。')),
        )
        reaction_graph = (reaction_view or {}).get('graph') or {}
        has_path = bool(
            (fed and fed.get('steps')) or reaction_graph.get('thermodynamic_ready'))
        path_check = ValidationCheck(
            id='thermodynamic-path-coverage',
            status='pass' if has_path else 'warn',
            severity='warning',
            required=False,
            message=(
                ('A balanced reaction free-energy pathway is included.'
                 if english else '已包含配平反应路径的自由能台阶。')
                if has_path else
                ('A complete free-energy pathway is absent; no kinetic or '
                 'complete thermodynamic claim is supported.' if english else
                 '未包含完整自由能台阶；不得据此声称动力学或完整热力学结论。')),
            evidence_refs=(
                ('snapshot:payload/reaction_workbench',)
                if reaction_graph.get('thermodynamic_ready') else
                ('snapshot:payload/free_energy_path',)),
        )
        reaction_checks = []
        if reaction_view:
            reaction_complete = bool(
                reaction_graph.get('artifact_status') == 'available'
                and ((reaction_view.get('ledger') or {}).get('artifact_status')
                     == 'available'))
            reaction_checks.append(ValidationCheck(
                id='canonical-reaction-binding',
                status='pass' if reaction_complete else 'warn',
                severity='warning', required=False,
                message=(
                    'Canonical reaction graph and thermochemistry ledger are fully bound.'
                    if english and reaction_complete else
                    'Canonical reaction graph or thermochemistry ledger is incomplete.'
                    if english else
                    'canonical 反应图与热化学账本已完整绑定。'
                    if reaction_complete else
                    'canonical 反应图或热化学账本不完整；缺项保持 missing。'),
                evidence_refs=('snapshot:evidence/reaction_binding',),
            ))
            kinetic_ready = reaction_graph.get('kinetic_ready') is True
            reaction_checks.append(ValidationCheck(
                id='reaction-kinetic-readiness',
                status='pass' if kinetic_ready else 'warn',
                severity='warning', required=False,
                message=(
                    'Every bound elementary step has compatible TS frequency and mode evidence.'
                    if english and kinetic_ready else
                    'Kinetic readiness is incomplete; no complete-mechanism claim is supported.'
                    if english else
                    '所有已绑定基元步骤均具有兼容的 TS 频率与模式证据。'
                    if kinetic_ready else
                    '动力学资格不完整；不得据此声称完整机理。'),
                evidence_refs=('snapshot:payload/reaction_workbench',),
            ))
        reaction_source_status = str(
            (reaction_view or {}).get('scientific_status') or 'unknown')
        kinetic_qualification_allowed = bool(
            report_kind == 'final'
            and reaction_graph.get('kinetic_ready') is True
            and reaction_source_status in {'verified', 'release'})
        qualification = (
            'kinetic_evidence_verified' if kinetic_qualification_allowed else
            'adsorption_result_verified' if report_kind == 'final' else 'diagnostic')
        has_nonblocking_warning = (
            not has_path or any(check.status == 'warn' for check in reaction_checks))
        validation_status = ('passed_with_warnings'
                             if eligible_final and has_nonblocking_warning
                             else 'passed' if eligible_final else 'blocked')
        claim = ClaimRecord(
            id='claim.adsorption.delivery',
            text=(
                ('The adsorption-energy results in this report pass the declared '
                 'delivery gate.' if english else
                 '本报告中的吸附能结果通过声明的交付门禁。')
                if report_kind == 'final' else
                ('This report records available data and blocking evidence only; '
                 'it is not a final scientific conclusion.' if english else
                 '当前报告仅记录可用数据与阻断原因，不构成最终科学结论。')),
            qualification=(
                'adsorption_result_verified' if report_kind == 'final'
                else 'diagnostic'),
            status='supported' if report_kind == 'final' else 'limited',
            evidence_refs=('check:adsorption-result-delivery-gate',),
        )
        claims = [claim]
        if kinetic_qualification_allowed:
            claims.append(ClaimRecord(
                id='claim.kinetic.bound-steps',
                text=(
                    'The bound elementary steps have compatible TS frequency and mode '
                    'and activation-free-energy evidence; this does not establish '
                    'mechanism completeness.' if english else
                    '已绑定基元步骤具有兼容的 TS 频率与模式及活化自由能证据；'
                    '该资格不证明机理完整。'),
                qualification='kinetic_evidence_verified',
                status='supported',
                evidence_refs=('check:reaction-kinetic-readiness',),
            ))
        validation = ValidationResult(
            spec_sha256=spec.semantic_sha256,
            snapshot_sha256=snapshot.semantic_sha256,
            validated_at_utc=generated_at,
            validator={
                'id': 'project-final-report-gate',
                'version': '1',
            },
            status=validation_status,
            effective_kind=report_kind,
            final_allowed=bool(report_kind == 'final' and eligible_final),
            scientific_qualification=qualification,
            claim_ceiling=(
                'bound_elementary_step_kinetics_not_complete_mechanism'
                if kinetic_qualification_allowed else
                'electronic_adsorption_screen'),
            report_model_sha256=report_model_sha256,
            checks=(gate_check, path_check, *reaction_checks),
            claims=tuple(claims),
        )
        validate_bindings(spec, snapshot, validation)
        return {
            'report_id': f'{project_id}-{spec.preset_id}-{report_kind}',
            'input_fingerprint': input_fingerprint,
            'scientific_qualification': qualification,
            'claim_ceiling': validation.claim_ceiling,
            'preset_id': spec.preset_id,
            'report_spec': spec.to_dict(),
            'report_snapshot': snapshot.to_dict(),
            'validation': validation.to_dict(),
            'claims': [item.to_dict() for item in validation.claims],
            'contract_refs': {
                'spec': {'schema': spec.schema, 'sha256': spec.semantic_sha256},
                'snapshot': {
                    'schema': snapshot.schema,
                    'sha256': snapshot.semantic_sha256,
                    'input_fingerprint': input_fingerprint,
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

    def _project_report_model(self, proj, summary, fed, *, report_kind='final',
                              figures=None, comparison_context=None,
                              report_contracts=None, report_spec=None,
                              reaction_report_binding=None):
        """Build the single source of truth consumed by HTML/DOCX/PDF renderers."""
        from vcstudio.project.report_contracts import ReportSpec

        spec = None
        if report_spec is not None:
            spec = (report_spec if isinstance(report_spec, ReportSpec)
                    else ReportSpec.from_mapping(report_spec))
        locale = spec.locale if spec is not None else 'zh-CN'
        english = locale == 'en-US'
        try:
            precision = int((spec.options if spec is not None else {}).get(
                'precision', 3))
        except (TypeError, ValueError):
            precision = 3
        precision = max(2, min(8, precision))
        # These service-owned references are part of visible-content identity.
        # Put them on the base model before report_content_sha256 is computed;
        # adding them only after ValidationResult would make preview/render
        # bindings disagree and would let theme changes escape the content hash.
        template_ref = None
        policy_refs = []
        if spec is not None:
            template_ref = self._json_safe_report_result(
                spec.template_ref or {
                    'id': f'vcstudio-{spec.theme_id}',
                    'version': '1',
                })
            policy_refs = self._json_safe_report_result(
                list(spec.policy_refs) or [{
                    'id': 'project-final-report-gate',
                    'version': '1',
                }])
        evaluation = self._candidate_eval().evaluate_candidate(
            summary, project=proj, fed=fed)
        stable_only = True if spec is None else bool(
            spec.scope.get('stable_only'))
        if stable_only:
            selected = self._comparison_model().stable_species_rows(summary)
        else:
            selected = []
            for raw in (summary or {}).get('rows') or []:
                row = dict(raw or {})
                selected.append({
                    'species': row.get('species') or 'unknown',
                    'name': row.get('name') or row.get('job_id') or '—',
                    'delta_e': row.get('delta_e'),
                    'co_minima': [],
                    'method_status': (
                        (row.get('method_check') or {}).get('status')
                        if isinstance(row.get('method_check'), dict) else
                        row.get('method_status')) or 'unverified',
                    'state': row.get('state') or 'UNKNOWN',
                })
        method = summary.get('method_consistency') or {}
        basis = evaluation.get('basis') or {}
        decision = evaluation.get('decision') or {}
        profile = evaluation.get('profile') or {}
        evidence = evaluation.get('evidence') or {}
        trend = profile.get('trend') or {}
        short_chain = profile.get('short_chain_risk') or {}
        rows = []
        for row in selected:
            co_minima = row.get('co_minima') or []
            delta_e = _method_number(row.get('delta_e'))
            rows.append([
                row.get('species'),
                row.get('name'),
                (f'{delta_e:.{precision}f}' if delta_e is not None else '—'),
                (
                    f'{len(co_minima) + 1} near-degenerate configurations'
                    if english and co_minima else
                    'Unique minimum configuration'
                    if english and stable_only else
                    f'{len(co_minima) + 1} 个近简并构型'
                    if co_minima else
                    '唯一最低构型' if stable_only else
                    str(row.get('state') or 'UNKNOWN')
                ),
                row.get('method_status') or 'unverified',
            ])
        if english:
            findings = [
                (
                    f"Decision priority: {decision.get('priority') or 'hold_for_evidence'}; "
                    f"profile verdict: {decision.get('profile_verdict') or 'unknown'}; "
                    f"data quality: {decision.get('data_quality') or 'unknown'}."
                ),
                f'Adsorption-sequence trend: {trend.get("status") or "insufficient"}; '
                f'short-chain risk: {short_chain.get("status") or "unknown"}.',
            ]
        else:
            findings = [
                decision.get('summary_zh') or '当前数据仅支持吸附能层面的初筛判断。',
                f'吸附序列趋势：{trend.get("status") or "insufficient"}；'
                f'短链风险：{short_chain.get("status") or "unknown"}。',
            ]
        if fed:
            u_l = _method_number(fed.get('u_l'))
            pds = fed.get('pds_index')
            if english:
                findings.append(
                    'Free-energy pathway: '
                    f'U_L={f"{u_l:.{precision}f}" if u_l is not None else "—"} V; '
                    f'PDS={pds if pds is not None else "—"}.')
            else:
                findings.append(
                    '自由能路径：'
                    f'U_L={f"{u_l:.{precision}f}" if u_l is not None else "—"} V，'
                    f'PDS={pds if pds is not None else "—"}。')
        limitations = []
        reaction_binding = (
            copy.deepcopy(dict(reaction_report_binding))
            if isinstance(reaction_report_binding, Mapping) else None)
        reaction_tables = {
            str(item.get('table_id') or ''): copy.deepcopy(dict(item))
            for item in (reaction_binding or {}).get('tables') or []
            if isinstance(item, Mapping) and item.get('table_id')
        }
        if not english:
            reaction_table_labels = {
                'reaction-map-edges': (
                    '反应图边', [
                        '步骤', '反应物', '产物', '过渡态', '反应 ΔG / eV',
                        '观测 ΔE‡ / eV', '热修正 ΔG‡ / eV', '状态',
                    ]),
                'thermochemistry-ledger': (
                    '热化学账本', [
                        '对象', '标签', 'E0', 'ZPE', 'ΔH', '-TΔS',
                        '标准态修正', '标准态', 'T', 'P', '模型', 'ΔG', '状态',
                    ]),
            }
            for table_id, (title, columns) in reaction_table_labels.items():
                table = reaction_tables.get(table_id)
                if table is not None:
                    table['title'] = title
                    table['columns'] = columns
        if reaction_binding:
            limitations.extend(str(value) for value in
                               reaction_binding.get('limitations') or [])
        for missing in (evidence.get('coverage') or {}).get('missing_species') or []:
            limitations.append(
                f'Missing species evidence: {missing}.' if english
                else f'缺少证据：{missing}')
        method_warnings = list(method.get('warnings') or [])
        if english and method_warnings:
            limitations.append(
                f'Method comparability has {len(method_warnings)} unresolved '
                'warning(s); inspect the bound validation evidence before reuse.')
        elif not english:
            limitations.extend(str(value) for value in method_warnings)
        comparability = evaluation.get('comparability') or {}
        if english:
            for category, prefix in (
                    ('blocking', 'Comparability blocker'),
                    ('warnings', 'Comparability warning')):
                for index, item in enumerate(comparability.get(category) or [], 1):
                    code = (str(item.get('code') or '').strip()
                            if isinstance(item, dict) else '')
                    limitations.append(
                        f'{prefix}: {code or f"UNSPECIFIED_{index}"}.')
        else:
            limitations.extend(
                str(item.get('message') or item)
                for item in comparability.get('blocking') or [])
            limitations.extend(
                str(item.get('message') or item)
                for item in comparability.get('warnings') or [])
        if not fed:
            limitations.append(
                'No balanced reaction free-energy pathway is available; U_L '
                'cannot be inferred from adsorption-energy differences.'
                if english else
                '未获得配平反应路径的自由能台阶，不能由吸附能差值推导 U_L。')
        else:
            fed_warnings = list(fed.get('warnings') or [])
            if english and fed_warnings:
                limitations.append(
                    f'The free-energy pathway has {len(fed_warnings)} validation '
                    'warning(s); inspect the bound pathway evidence.')
            elif not english:
                limitations.extend(str(value) for value in fed_warnings)
        if english:
            methods = [
                'Adsorption energy is defined as E_ads = E(slab+ads) - E(slab) '
                '- E(adsorbate); negative values indicate exothermic adsorption.',
                'This report uses the lis_eads_sabatier_screen_v1 screening policy. '
                'Its intervals are heuristics, not a universal optimum across '
                'materials, coverages, or computational settings.',
                f'Method-comparability status: {method.get("status") or "unverified"}.',
                'Configurations within approximately 0.15 eV are retained as '
                'near-degenerate candidates rather than forced into one minimum.',
            ]
        else:
            methods = [
                '吸附能定义：E_ads = E(slab+ads) - E(slab) - E(adsorbate)，负值表示放热吸附。',
                ('本报告使用 lis_eads_sabatier_screen_v1 初筛策略；区间是筛选启发式，'
                 '不是跨材料、覆盖度和计算设置通用的最佳吸附能标准。'),
                f'方法可比性状态：{method.get("status") or "unverified"}。',
                ('吸附能小于约 0.15 eV 的构型按近简并处理，不强行声明唯一最稳构型。'),
            ]
        if fed:
            if english:
                methods.append(
                    'Reaction steps include ZPE-TS corrections.'
                    if fed.get('thermo_corrected') else
                    'Reaction steps currently use electronic energies without '
                    'ZPE-TS corrections.')
            else:
                methods.append(
                    '反应台阶已叠加 ZPE−TS 热校正。'
                    if fed.get('thermo_corrected')
                    else '反应台阶当前为未叠加 ZPE−TS 的电子能口径。')
        project_name = str(proj.get('name') or ('Catalyst' if english else '催化剂'))
        claim_ceiling = (decision.get('claim_ceiling') or
                         evidence.get('level') or 'electronic_adsorption_screen')
        if english:
            subtitle = (
                'First-principles screening report for Li-S cathode catalysts'
                if report_kind == 'final' else
                'Research draft: content and evidence remain editable'
                if report_kind == 'draft' else
                'Diagnostic report: evidence does not yet satisfy the final gate')
            metadata = {
                'Project': project_name,
                'Project ID': proj.get('project_uuid') or '—',
                'Data quantity': basis.get('quantity') or 'delta_E_ads',
                'Method gate': method.get('status') or 'unverified',
                'Claim ceiling': claim_ceiling,
                'Evaluation policy': (evaluation.get('audit') or {}).get('policy_id')
                                     or 'lis_eads_sabatier_screen_v1',
                'Numeric precision': f'{precision} decimal places',
            }
            executive_summary = (
                f"The selected evidence supports an adsorption-energy screening "
                f"decision of {decision.get('priority') or 'hold_for_evidence'}. "
                'Free-energy and kinetic evidence are required before broader '
                'catalytic-performance claims.'
            )
            table_title = (
                'Minimum-energy configuration and electronic adsorption energy by species'
                if stable_only else
                'Electronic adsorption energy and state for selected configurations')
            table_columns = [
                'Species', 'Configuration', 'E_ads / eV',
                'Near-degeneracy protection' if stable_only else 'Job state',
                'Method status',
            ]
            table_caption = (
                'The minimum E_ads is selected within each species; configurations '
                'within 0.15 eV remain near-degenerate candidates. Adjacent rows '
                'must not be subtracted directly as reaction steps.'
                if stable_only else
                'All configurations in the frozen workbench scope are retained; '
                'failed or unfinished entries display an explicit missing value.')
        else:
            subtitle = (
                '锂硫电池正极催化材料第一性原理筛选报告'
                if report_kind == 'final' else
                '研究草稿：内容与证据仍可继续编辑' if report_kind == 'draft' else
                '诊断报告：证据尚未满足最终结论门槛')
            metadata = {
                '项目': project_name,
                '项目标识': proj.get('project_uuid') or '—',
                '数据口径': basis.get('quantity') or 'delta_E_ads',
                '方法门禁': method.get('status') or 'unverified',
                '结论上限': claim_ceiling,
                '评价策略': (evaluation.get('audit') or {}).get('policy_id')
                            or 'lis_eads_sabatier_screen_v1',
                '数值精度': f'小数点后 {precision} 位',
            }
            executive_summary = decision.get('summary_zh') or (
                '当前结果仅支持吸附能初筛，建议结合自由能和势垒继续验证。')
            table_title = ('各物种最稳吸附构型与电子吸附能' if stable_only
                           else '所选构型的电子吸附能与状态')
            table_columns = ['物种', '构型', 'E_ads / eV',
                             '近简并保护' if stable_only else '作业状态', '方法状态']
            table_caption = (
                '同一物种按 E_ads 最低值选取；差值不超过 0.15 eV 的构型'
                '保留为近简并候选。该表不能直接相邻相减作为反应台阶。'
                if stable_only else
                '按工作台冻结的数据范围保留全部所选构型；失败或未完成项以缺失数值明确显示。')
        model = {
            'schema': 'vcstudio.research-report/v1',
            'locale': locale,
            'outline': (list(spec.outline) if spec is not None else None),
            'preset_id': (spec.preset_id if spec is not None else 'scientific-review'),
            'template_ref': template_ref,
            'policy_refs': policy_refs,
            'title': (f'{project_name} Adsorption-Energy and Reaction-Path Assessment'
                      if english else f'{project_name} 吸附能与反应路径评估'),
            'subtitle': subtitle,
            'kicker': 'VASP CATALYST STUDIO · RESEARCH REPORT',
            'report_kind': report_kind,
            'metadata': metadata,
            'executive_summary': executive_summary,
            'key_findings': findings,
            'candidate_evaluations': self._candidate_evaluation_table(
                [evaluation], locale=locale, precision=precision),
            'adsorption_table': {
                'title': table_title,
                'columns': table_columns,
                'rows': rows,
                'caption': table_caption,
            },
            'reaction_map_table': reaction_tables.get('reaction-map-edges'),
            'thermochemistry_table': reaction_tables.get('thermochemistry-ledger'),
            'figures': list(figures or []),
            'methods': methods,
            'limitations': list(dict.fromkeys(limitations)),
            'recommendations': self._recommendation_blocks(
                [evaluation], locale=locale),
            'comparison_context': comparison_context or {},
            'extensions': ({
                'reaction_report_binding': reaction_binding,
            } if reaction_binding else {}),
        }
        if report_contracts:
            model.update(self._json_safe_report_result(report_contracts))
        else:
            # Legacy direct callers remain renderable, but the explicit
            # qualification prevents the renderer from inferring science state
            # from a subtitle or filename.
            model.update({
                'scientific_qualification': (
                    'adsorption_result_verified' if report_kind == 'final'
                    else 'diagnostic'),
                'claim_ceiling': claim_ceiling,
            })
        return model

    def _project_report_figures(self, proj, summary, fed, out_dir, report_spec=None):
        """Generate report figures from the same selected rows/fed snapshot."""
        from vcstudio.project.report_contracts import ReportSpec

        spec = None
        if report_spec is not None:
            spec = (report_spec if isinstance(report_spec, ReportSpec)
                    else ReportSpec.from_mapping(report_spec))
        english = bool(spec is not None and spec.locale == 'en-US')
        nc = self._nc()
        os.makedirs(out_dir, exist_ok=True)
        selected = self._comparison_model().stable_species_rows(summary)
        name = str(proj.get('name') or 'project')
        figures, files = [], []
        if selected:
            data = {
                'adsorbates': [row['species'] for row in selected],
                'substrates': {name: [row['delta_e'] for row in selected]},
            }
            bar_files = nc.adsorption_bar(
                data, os.path.join(out_dir, 'adsorption_profile.png'),
                negative_up=False, value_labels=True,
                title='Adsorption-energy profile', formats=('png', 'pdf'))
            files.extend(bar_files)
            figures.append({
                'path': bar_files[0],
                'title': ('Electronic adsorption energies of minimum-energy '
                          'Li-S configurations' if english else
                          'Li-S 物种最稳构型的电子吸附能'),
                'caption': (
                    'More negative values indicate stronger adsorption; stronger '
                    'adsorption does not automatically imply better catalytic performance.'
                    if english else
                    '数值越负表示吸附越强；过强吸附不自动等同于更优催化性能。'),
            })
            table_files = nc.energy_matrix_table(
                data, os.path.join(out_dir, 'adsorption_table.png'),
                title='Adsorption-energy screening', formats=('png', 'pdf'))
            files.extend(table_files)
        if fed and fed.get('steps'):
            ladder_files = nc.free_energy_ladder(
                [{
                    'name': name,
                    'G': [step['G'] for step in fed['steps']],
                    'pds_index': fed.get('pds_index'),
                    'u_l': fed.get('u_l'),
                }],
                os.path.join(out_dir, 'free_energy_ladder.png'),
                step_labels=[step.get('label') or step.get('species')
                             for step in fed['steps']],
                show_ul=True, title='Li-S reaction free-energy path',
                formats=('png', 'pdf'))
            files.extend(ladder_files)
            figures.append({
                'path': ladder_files[0],
                'title': ('Free-energy steps of the balanced reaction pathway'
                          if english else '配平反应路径的自由能台阶'),
                'caption': (
                    'PDS and U_L are taken from the electron-resolved free-energy '
                    'definition and are not re-derived by the plotting layer.'
                    if english else
                    'PDS 与 U_L 直接取自自由能模块的逐电子定义，不由绘图层重新推导。'),
            })
        return figures, files
