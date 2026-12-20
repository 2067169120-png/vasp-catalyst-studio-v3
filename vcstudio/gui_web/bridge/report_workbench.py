"""报告作用域、快照、预览和发布入口。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from collections.abc import Mapping

from .report_contract import _REACTION_PROJECTION_BINDING_SCHEMA
from .science import _method_number
from .services import service_initializer


class ReportWorkbench:
    """报告作用域、快照、预览和发布入口。"""
    # ── Phase C:统一报告工作台服务接线 ─────────────────────────────────────
    @staticmethod
    def _reaction_projection_binding(reaction_view=None):
        """Return one versioned digest for both projection presence and absence."""
        state = 'present' if reaction_view is not None else 'absent'
        semantic = {
            'schema': _REACTION_PROJECTION_BINDING_SCHEMA,
            'state': state,
        }
        if state == 'present':
            source_hash = str(
                (reaction_view or {}).get('source_projection_sha256') or ''
            ).strip().lower()
            if not re.fullmatch(r'[0-9a-f]{64}', source_hash):
                raise ValueError(
                    'canonical reaction projection 缺少有效 source_projection_sha256')
            semantic['source_projection_sha256'] = source_hash
        binding_hash = hashlib.sha256(json.dumps(
            semantic, sort_keys=True, separators=(',', ':'),
        ).encode('utf-8')).hexdigest()
        return {**semantic, 'sha256': binding_hash}

    @staticmethod
    def _validated_reaction_projection_binding(value):
        if not isinstance(value, Mapping):
            raise ValueError('reaction projection binding 必须为对象')
        schema = str(value.get('schema') or '')
        state = str(value.get('state') or '').strip().lower()
        if schema != _REACTION_PROJECTION_BINDING_SCHEMA:
            raise ValueError('reaction projection binding schema 无效')
        if state not in {'present', 'absent'}:
            raise ValueError('reaction projection binding state 无效')
        semantic = {'schema': schema, 'state': state}
        source_hash = str(
            value.get('source_projection_sha256') or '').strip().lower()
        if state == 'present':
            if not re.fullmatch(r'[0-9a-f]{64}', source_hash):
                raise ValueError('reaction projection binding source hash 无效')
            semantic['source_projection_sha256'] = source_hash
        elif source_hash or 'source_projection_sha256' in value:
            raise ValueError('缺席 reaction projection binding 不得声明 source hash')
        expected_hash = hashlib.sha256(json.dumps(
            semantic, sort_keys=True, separators=(',', ':'),
        ).encode('utf-8')).hexdigest()
        declared_hash = str(value.get('sha256') or '').strip().lower()
        if declared_hash != expected_hash:
            raise ValueError('reaction projection binding 语义哈希无效')
        return {**semantic, 'sha256': expected_hash}

    @staticmethod
    def _bind_reaction_projection_fingerprint(
            base, reaction_projection_binding_sha256, *, legacy_present=False):
        reaction_hash = str(
            reaction_projection_binding_sha256 or '').strip().lower()
        if not reaction_hash:
            return base
        if not re.fullmatch(r'[0-9a-f]{64}', reaction_hash):
            raise ValueError('reaction projection binding hash 无效')
        binding_key = (
            'reaction_projection_sha256' if legacy_present else
            'reaction_projection_binding_sha256')
        return hashlib.sha256(json.dumps({
            'project_fingerprint': base,
            binding_key: reaction_hash,
        }, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()

    def _current_reaction_projection_binding(
            self, project, workspace_project_id, *, context=None):
        project_id = str(workspace_project_id or '').strip()
        if not project_id:
            raise ValueError('reaction projection binding 缺少工作台项目身份')
        private_context = context if isinstance(context, Mapping) else {
            'project': project, 'project_id': project_id,
        }
        if private_context.get('project_id') != project_id:
            raise ValueError('reaction projection binding 项目身份不一致')
        source = self._reaction_domain_source
        needs_private_root = bool(
            source is not None and (
                callable(getattr(source, 'for_project', None))
                or callable(getattr(source, 'validated_for_project', None))))
        if needs_private_root and not private_context.get('project_root'):
            try:
                record = self._report_workbench_project_record(project_id)
                private_context = self._report_workbench_project_context(
                    record['path'])
            except Exception:                            # noqa: BLE001 fail closed
                private_context = {
                    'project': project, 'project_id': project_id,
                }
        projection = self._analysis_workbench_reaction_projection(private_context)
        if projection is None:
            return self._reaction_projection_binding()
        from vcstudio.project.reaction_workbench import build_reaction_workbench_view

        view = build_reaction_workbench_view(
            projection, project_id=project_id, conditions={}, precision=4)
        return self._reaction_projection_binding(view)

    def _current_reaction_projection_sha256(self, project, workspace_project_id):
        """Compatibility reader for callers that need only a present source hash."""
        binding = self._current_reaction_projection_binding(
            project, workspace_project_id)
        return str(binding.get('source_projection_sha256') or '')

    def _report_workbench_project_context(self, path):
        """Resolve one project without exposing its registry path to the browser."""
        project_path = str(path or '').strip()
        if not project_path:
            raise ValueError('未指定项目路径')
        project = self._load_project_for_path(project_path)
        if project is None:
            raise FileNotFoundError('项目不存在或 project.yaml 已被移动')
        root = str(project.get('root') or '').strip()
        if not root:
            absolute = os.path.abspath(os.path.normpath(project_path))
            root = absolute if os.path.isdir(absolute) else os.path.dirname(absolute)
        return {
            'project': project,
            'project_path': project_path,
            'project_root': os.path.abspath(os.path.normpath(root)),
            'project_id': self._workspace_project_id(project_path, project),
            'project_name': str(project.get('name') or ''),
        }

    @classmethod
    def _report_scope_sha256(cls, report_spec):
        """Hash only the selector semantics shared by request and replay.

        Service-owned template/policy references change the full ReportSpec
        digest, but they must not make an otherwise identical data selector look
        different while a marker is replayed.  This projection is therefore
        intentionally limited to ``scope``.
        """
        from vcstudio.project.report_contracts import ReportSpec

        spec = (report_spec if isinstance(report_spec, ReportSpec)
                else ReportSpec.from_mapping(report_spec))
        scope = cls._json_safe_report_result(dict(spec.scope))
        encoded = json.dumps(
            scope, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
            allow_nan=False).encode('utf-8')
        return hashlib.sha256(encoded).hexdigest()

    def _report_workbench_scope_summary(self, context, summary, report_spec, *,
                                        frozen_snapshot=None):
        """Apply a validated opaque-ID scope and reject unresolved selections."""
        from vcstudio.project.report_contracts import ReportSpec

        spec = (report_spec if isinstance(report_spec, ReportSpec)
                else ReportSpec.from_mapping(report_spec))
        scope = spec.scope
        project_ids = list(scope.get('project_ids') or [])
        if project_ids != [context['project_id']]:
            raise ValueError('ReportSpec 项目范围与当前项目身份不一致')
        project = context['project']
        member_ids = {}
        member_paths = {}
        config_ids = set()
        config_name_ids = {}
        config_aliases = {}
        members = project.get('members') or {}
        config_paths = {
            self._workspace_path_key(path)
            for path in (members.get('configs') or [])
        }
        for member_dir in self._project_member_dirs(project):
            manifest = self._manifest.load_manifest(member_dir) or {}
            job_id = self._workspace_job_id(member_dir, manifest)
            member_key = self._workspace_path_key(member_dir)
            member_paths.setdefault(job_id, set()).add(member_key)
            member_ids[member_key] = job_id
            if member_key in config_paths:
                config_ids.add(job_id)
                # An adopted job retains its original job_id but receives a new
                # workspace job_uuid. Only this member may use its legacy alias.
                config_aliases[job_id] = {job_id, str(manifest.get('job_id') or '').strip()}
                base_name = os.path.basename(os.path.normpath(str(member_dir)))
                config_name_ids.setdefault(os.path.normcase(base_name), []).append(job_id)

        requested_jobs = set(scope.get('job_ids') or [])
        requested_configs = set(scope.get('configuration_ids') or [])
        known_jobs = set(member_ids.values())
        unknown_jobs = sorted(requested_jobs - known_jobs)
        unknown_configs = sorted(requested_configs - config_ids)
        if unknown_jobs:
            raise ValueError('ReportSpec 包含不属于当前项目的 job_id：'
                             + '、'.join(unknown_jobs))
        if unknown_configs:
            raise ValueError('ReportSpec 包含不属于当前项目的 configuration_id：'
                             + '、'.join(unknown_configs))

        species = set(scope.get('species') or [])
        selected_ids = requested_configs | {
            item for item in requested_jobs if item in config_ids
        }
        has_member_filter = bool(requested_jobs or requested_configs)
        include_failed = bool(scope.get('include_failed'))
        rows = []
        resolved_rows = set()
        for raw in (summary or {}).get('rows') or []:
            row = copy.deepcopy(dict(raw or {}))
            locator = (row.get('job') or row.get('dir') or row.get('path')
                       or row.get('source_job'))
            raw_job = locator or row.get('job_id') or row.get('configuration_id')
            raw_job_text = str(raw_job or '').strip()
            job_id = (raw_job_text if raw_job_text in config_ids else
                      member_ids.get(self._workspace_path_key(raw_job))
                      if raw_job else None)
            # A failed analysis row may carry the source job.yaml as a
            # diagnostic locator. Its unique managed basename is still useful
            # for displaying the failure, never for accepting a foreign energy.
            if not locator or (not job_id and locator == row.get('source_job')
                               and _method_number(row.get('delta_e')) is None
                               and str(row.get('state') or '').upper() != 'DONE'):
                row_name = os.path.basename(os.path.normpath(
                    str(row.get('name') or '')))
                candidates = config_name_ids.get(os.path.normcase(row_name)) or []
                if len(candidates) == 1:
                    if job_id and job_id != candidates[0]:
                        raise ValueError('ReportSpec 构型名称与 configuration_id 冲突')
                    job_id = candidates[0]
            if job_id not in config_ids:
                job_id = None
            if has_member_filter and job_id not in selected_ids:
                continue
            if job_id:
                if job_id in resolved_rows or len(member_paths[job_id]) != 1:
                    raise ValueError('ReportSpec 构型或依赖的作业身份重复，无法唯一绑定')
                for field in ('job_id', 'configuration_id'):
                    declared = str(row.get(field) or '').strip()
                    if declared and (declared not in config_aliases[job_id]
                                     or (declared in known_jobs and declared != job_id)):
                        raise ValueError('ReportSpec 构型来源与 configuration_id 冲突')
                resolved_rows.add(job_id)
                row['job_id'] = job_id
                row['configuration_id'] = job_id
            else:
                # An unrecognised source must not survive as a client-supplied ID.
                row.pop('job_id', None)
            if species and str(row.get('species') or '') not in species:
                continue
            if not include_failed:
                if (str(row.get('state') or '').upper() != 'DONE'
                        or _method_number(row.get('delta_e')) is None):
                    continue
            rows.append(row)
        if selected_ids - resolved_rows:
            raise ValueError('ReportSpec 所选构型缺少可唯一绑定的结果行')
        has_explicit_row_filter = bool(has_member_filter or species)
        if has_explicit_row_filter and not rows:
            raise ValueError('ReportSpec 数据范围没有解析到任何项目构型')
        selected_configuration_ids = sorted(
            row.get('job_id') for row in rows if row.get('job_id')
        )
        unresolved_rows = [
            str(row.get('name') or '?') for row in rows if not row.get('job_id')
        ]
        if unresolved_rows:
            raise ValueError(
                'ReportSpec 无法把构型行绑定到服务器 opaque configuration_id：'
                + '、'.join(unresolved_rows))

        dependency_paths = []
        clean_slab = members.get('clean_slab')
        if clean_slab:
            dependency_paths.append(clean_slab)
        reference_mode = str((summary or {}).get('reference_mode') or '')
        if reference_mode == 'single' and members.get('gas_ref'):
            dependency_paths.append(members.get('gas_ref'))
        elif reference_mode == 'species':
            selected_species = {
                str(row.get('species') or '') for row in rows if row.get('species')
            }
            species_ref_jobs = project.get('species_ref_jobs') or {}
            if isinstance(species_ref_jobs, dict):
                dependency_paths.extend(
                    species_ref_jobs.get(species) for species in selected_species
                    if species_ref_jobs.get(species))
            dependency_paths.extend(
                row.get('reference_job') for row in rows if row.get('reference_job'))
        dependency_job_ids = sorted({
            member_ids.get(self._workspace_path_key(path))
            for path in dependency_paths if path
        } - {None})
        included_member_ids = sorted({
            *selected_configuration_ids, *dependency_job_ids,
        })
        if any(len(member_paths[item]) != 1 for item in included_member_ids):
            raise ValueError('ReportSpec 构型或依赖的作业身份重复，无法唯一绑定')
        excluded_configuration_ids = sorted(config_ids - set(
            selected_configuration_ids))

        scoped = copy.deepcopy(dict(summary or {}))
        scoped['rows'] = rows
        # Method evidence must describe the selected rows, not configurations
        # excluded by the ReportSpec.  Every production delta_e row carries its
        # pairwise method check; legacy rows without it retain the aggregate.
        selected_checks = [
            row.get('method_check') for row in rows
            if isinstance(row.get('method_check'), dict)
        ]
        if selected_checks:
            issues = list(dict.fromkeys(
                item for check in selected_checks
                for item in (check.get('issues') or [])))
            warnings = list(dict.fromkeys(
                item for check in selected_checks
                for item in (check.get('warnings') or [])))
            advisories = list(dict.fromkeys(
                item for check in selected_checks
                for item in (check.get('advisories') or [])))
            # An unfinished row has no energy to compare and is already
            # blocked by the reference/ΔE gate. Do not downgrade the verified
            # numeric subset in the shared adsorption analysis view.
            aggregate = (scoped.get('method_consistency') or {}).get('status')
            statuses = {
                str((row.get('method_check') or {}).get('status')
                    or row.get('method_status') or aggregate or 'unverified')
                for row in rows if _method_number(row.get('delta_e')) is not None
            }
            scoped['method_consistency'] = {
                'status': ('incompatible' if issues or 'incompatible' in statuses else
                           'verified' if not warnings and statuses == {'verified'}
                           else 'unverified'),
                'issues': issues,
                'warnings': warnings,
                'advisories': advisories,
            }
        scoped['_report_scope'] = {
            'scope_sha256': self._report_scope_sha256(spec),
            'available_member_ids': sorted(known_jobs),
            'available_configuration_ids': sorted(config_ids),
            'requested_job_ids': sorted(requested_jobs),
            'requested_configuration_ids': sorted(requested_configs),
            'selected_configuration_ids': selected_configuration_ids,
            'dependency_job_ids': dependency_job_ids,
            'excluded_configuration_ids': excluded_configuration_ids,
            'included_member_ids': included_member_ids,
            'selected_species': sorted(
                {str(row.get('species')) for row in rows if row.get('species')}),
            'input_rows': len((summary or {}).get('rows') or []),
            'selected_rows': len(rows),
        }
        path_project = project
        if (spec.options.get('include_thermochemistry') and excluded_configuration_ids
                and not self._legacy_report_inputs(frozen_snapshot)):
            # The pathway method audit also reads project.members.configs.
            # Restrict it to the same jobs used by the selected energy rows.
            selected = set(selected_configuration_ids)
            configs = [path for path in members.get('configs') or []
                       if member_ids.get(self._workspace_path_key(path)) in selected]
            path_project = {**project, 'members': {**members, 'configs': configs}}
        self._bind_report_scope_inputs(path_project, scoped, spec, frozen_snapshot)
        return scoped

    def _report_workbench_build(self, path, report_spec, work_dir):
        """Build one frozen model/contract chain without publishing artifacts."""
        from vcstudio.project.report_contracts import ReportSpec

        spec = (report_spec if isinstance(report_spec, ReportSpec)
                else ReportSpec.from_mapping(report_spec))
        context = self._report_workbench_project_context(path)
        project = context['project']
        raw_summary = self._adsorption.delta_e_rows(project)
        summary = self._report_workbench_scope_summary(context, raw_summary, spec)
        eligible, gate_reason = self._final_report_gate(project, summary)
        requested = spec.requested_kind
        report_kind = ('final' if requested == 'final' and eligible else
                       'draft' if requested == 'draft' else 'diagnostic')
        fed, fed_reason = summary['_report_path_result']
        reaction_view = None
        projection = self._analysis_workbench_reaction_projection(context)
        if projection is not None:
            from vcstudio.project.reaction_workbench import (
                build_reaction_workbench_view,
            )

            reaction_view = build_reaction_workbench_view(
                projection, project_id=context['project_id'],
                conditions={}, precision=int(spec.options.get('precision', 4)))
        reaction_projection_binding = self._reaction_projection_binding(
            reaction_view)
        reaction_projection_binding_sha256 = reaction_projection_binding['sha256']

        input_fingerprint = self._bind_reaction_projection_fingerprint(
            self._report_input_fingerprint(project, summary),
            reaction_projection_binding_sha256)
        scientific_fingerprint = self._bind_reaction_projection_fingerprint(
            self._report_scientific_fingerprint(project, summary),
            reaction_projection_binding_sha256)
        figure_dir = os.path.join(str(work_dir), 'figures')
        figures, figure_files = self._project_report_figures(
            project, summary, fed, figure_dir, report_spec=spec)
        reaction_figure_error = ''
        if reaction_view is not None:
            try:
                from vcstudio.project.reaction_workbench import render_reaction_map_png

                rendered = render_reaction_map_png(
                    reaction_view['graph'], os.path.join(
                        figure_dir, 'reaction_map.png'))
                figure_files.append(rendered['path'])
                figures.append({
                    'path': rendered['path'],
                    'title': ('Evidence-bound reaction map' if spec.locale == 'en-US'
                              else '证据绑定反应图'),
                    'caption': (
                        'Missing edges remain explicit; rendering does not establish '
                        'mechanism completeness.' if spec.locale == 'en-US' else
                        '缺边保持显式；渲染成功不证明机理完整。'),
                    'alt': (
                        'Reaction-network nodes and directed elementary-step edges, '
                        'with missing or blocked bindings highlighted.'
                        if spec.locale == 'en-US' else
                        '反应网络节点与有向基元步骤边；缺失或阻断绑定被明确标示。'),
                    'figure_id': 'reaction-map',
                    'data_sha256': reaction_view['graph']['graph_sha256'],
                    'evidence_refs': ['snapshot:evidence/reaction_binding'],
                })
            except Exception as exc:                    # noqa: BLE001 optional chart
                reaction_figure_error = self._workspace_public_text(
                    str(exc), limit=1000)
        model = self._project_report_model(
            project, summary, fed, report_kind=report_kind, figures=figures,
            report_spec=spec,
            reaction_report_binding=(
                (reaction_view or {}).get('report_binding')))
        kinetic_qualification_allowed = bool(
            report_kind == 'final' and reaction_view
            and (reaction_view.get('graph') or {}).get('kinetic_ready') is True
            and reaction_view.get('scientific_status') in {'verified', 'release'})
        qualification = (
            'kinetic_evidence_verified' if kinetic_qualification_allowed else
            'adsorption_result_verified' if report_kind == 'final' else 'diagnostic')
        model.update({
            'scientific_qualification': qualification,
            'claim_ceiling': (
                'bound_elementary_step_kinetics_not_complete_mechanism'
                if kinetic_qualification_allowed else
                'electronic_adsorption_screen'),
            'reaction_projection_binding': reaction_projection_binding,
        })
        english = spec.locale == 'en-US'
        if gate_reason and report_kind == 'diagnostic':
            model['limitations'] = [
                ('The final-report gate is blocked; inspect ValidationResult '
                 'and its bound evidence before publication.'
                 if english else f'最终报告门禁未通过：{gate_reason}'),
                *model.get('limitations', []),
            ]
        if fed_reason:
            model['limitations'] = [
                ('The free-energy pathway was not generated for the selected '
                 'scope; no pathway-derived claim is made.'
                 if english else f'自由能台阶未生成：{fed_reason}'),
                *model.get('limitations', []),
            ]
        if reaction_figure_error:
            model['limitations'] = [
                ('The reaction-map table remains bound, but its figure could not '
                 f'be rendered: {reaction_figure_error}' if english else
                 f'反应图表格仍已绑定，但图像渲染不可用：{reaction_figure_error}'),
                *model.get('limitations', []),
            ]
        content_hasher = getattr(self._paper(), 'report_content_sha256', None)
        if not callable(content_hasher):
            from vcstudio.project.paper_report import report_content_sha256

            content_hasher = report_content_sha256
        try:
            report_model_sha256 = str(
                content_hasher(model, outline=spec.outline)).lower()
        except TypeError:
            report_model_sha256 = str(content_hasher(model)).lower()
        contracts = self._project_report_contracts(
            project, path, summary, fed,
            requested_kind=requested,
            report_kind=report_kind,
            formats=spec.formats,
            eligible_final=eligible,
            gate_reason=gate_reason,
            report_model_sha256=report_model_sha256,
            report_spec=spec,
            reaction_view=reaction_view,
            reaction_projection_binding=reaction_projection_binding,
        )
        model.update(self._json_safe_report_result(contracts))
        canonical_spec = contracts['report_spec']
        model.update({
            'locale': canonical_spec['locale'],
            'outline': list(canonical_spec['outline']),
            'preset_id': canonical_spec['preset_id'],
            'template_ref': canonical_spec.get('template_ref'),
            'policy_refs': canonical_spec.get('policy_refs') or [],
        })
        return {
            'project': project,
            'project_path': str(path),
            'project_root': context['project_root'],
            'project_id': context['project_id'],
            'summary': summary,
            'report_spec': spec.to_dict(),
            'requested_kind': requested,
            'report_kind': report_kind,
            'eligible_final': bool(eligible),
            'gate_reason': str(gate_reason or ''),
            'fed_reason': str(fed_reason or ''),
            'input_fingerprint': input_fingerprint,
            'scientific_fingerprint': scientific_fingerprint,
            'reaction_projection_binding': reaction_projection_binding,
            'reaction_projection_binding_sha256': (
                reaction_projection_binding_sha256),
            # Compatibility name retained as a non-empty hash of the complete
            # versioned presence/absence binding, never as an absence bypass.
            'reaction_projection_sha256': reaction_projection_binding_sha256,
            'report_model_sha256': report_model_sha256,
            'contracts': contracts,
            'model': model,
            'figure_dir': figure_dir,
            'figure_files': figure_files,
            'reaction_view': reaction_view,
            'default_stem': self._safe_report_stem(
                f'{project.get("name") or "project"}_{spec.preset_id}'),
        }

    def _report_workbench_render_preview(self, model):
        renderer = getattr(self._paper(), 'render_report_html_preview', None)
        if not callable(renderer):
            from vcstudio.project.paper_report import render_report_html_preview

            renderer = render_report_html_preview
        return self._json_safe_report_result(renderer(model))

    def _report_workbench_current_state(self, path, report_spec=None):
        if report_spec is not None:
            from vcstudio.project.report_contracts import ReportSpec

            candidate = (report_spec if isinstance(report_spec, ReportSpec)
                         else ReportSpec.from_mapping(report_spec))
            if str(candidate.scope.get('kind') or '') == 'comparison':
                return self._comparison_report_current_state(path, candidate)
        context = self._report_workbench_project_context(path)
        project = context['project']
        summary = self._adsorption.delta_e_rows(project)
        if report_spec is not None:
            summary = self._report_workbench_scope_summary(
                context, summary, report_spec)
        eligible, reason = self._final_report_gate(project, summary)
        projection = self._analysis_workbench_reaction_projection(context)
        reaction_view = None
        if projection is not None:
            from vcstudio.project.reaction_workbench import (
                build_reaction_workbench_view,
            )

            precision = 4
            if report_spec is not None:
                try:
                    precision = int(report_spec.options.get('precision', 4))
                except (AttributeError, TypeError, ValueError):
                    precision = 4
            reaction_view = build_reaction_workbench_view(
                projection, project_id=context['project_id'],
                conditions={}, precision=max(2, min(8, precision)))
        reaction_projection_binding = self._reaction_projection_binding(
            reaction_view)
        reaction_projection_binding_sha256 = reaction_projection_binding['sha256']

        return {
            'project_id': context['project_id'],
            'input_fingerprint': self._bind_reaction_projection_fingerprint(
                self._report_input_fingerprint(project, summary),
                reaction_projection_binding_sha256),
            'scientific_fingerprint': self._bind_reaction_projection_fingerprint(
                self._report_scientific_fingerprint(project, summary),
                reaction_projection_binding_sha256),
            'reaction_projection_binding': reaction_projection_binding,
            'reaction_projection_binding_sha256': (
                reaction_projection_binding_sha256),
            'reaction_projection_sha256': reaction_projection_binding_sha256,
            'eligible_final': bool(eligible),
            'gate_reason': str(reason or ''),
        }

    def _comparison_report_current_state(self, path, report_spec):
        """Rebuild one comparison selector for preview CAS and marker freshness."""
        from vcstudio.project.report_contracts import ReportSpec, sha256_json

        spec = (report_spec if isinstance(report_spec, ReportSpec)
                else ReportSpec.from_mapping(report_spec))
        if str(spec.scope.get('kind') or '') != 'comparison':
            raise ValueError('比较报告 current-state 需要 comparison scope')
        project_ids = [str(item) for item in spec.scope.get('project_ids') or []]
        if (len(project_ids) < 2 or len(project_ids) != len(set(project_ids))):
            raise ValueError('比较报告 scope 至少需要两个不同项目')
        context = self._report_workbench_project_context(path)
        if context['project_id'] != project_ids[0]:
            raise ValueError('比较报告锚点项目与 scope 首项目不一致')
        index, _projects = self._analysis_workbench_project_index()
        unresolved = [project_id for project_id in project_ids if project_id not in index]
        if unresolved:
            raise ValueError('比较报告项目已无法从注册表解析：' + '、'.join(unresolved))
        anchor = index[project_ids[0]]
        if (self._analysis_workbench_path_key(anchor)
                != self._analysis_workbench_path_key(context['project_path'])):
            raise ValueError('比较报告锚点项目注册表绑定已变化')
        preset_key = str(spec.options.get('preset_key') or '') or None
        # v1 comparison specs predate the per-job evidence projection. Replay
        # those exact contracts against the live matrix and ladder, without
        # accepting a fallback digest for a newly versioned revision.
        bind_inputs = 'inputs_schema' in spec.options
        if bind_inputs and spec.options['inputs_schema'] != self._COMPARISON_INPUTS_SCHEMA:
            raise ValueError('比较报告科学证据版本不受支持')
        _items, snapshot, resolved_ids = self._comparison_snapshot_for_paths(
            [index[project_id] for project_id in project_ids], preset_key,
            bind_inputs=bind_inputs)
        if resolved_ids != project_ids:
            raise ValueError('比较报告项目顺序或身份已变化')
        fingerprint = sha256_json(
            self._comparison_report_scientific_payload(snapshot, preset_key))
        gate = snapshot.get('comparison_gate') or {}
        eligible = bool(snapshot.get('can_final_report'))
        reason = '；'.join(gate.get('blocking') or gate.get('warnings') or [])
        return {
            'project_id': context['project_id'],
            'input_fingerprint': fingerprint,
            'scientific_fingerprint': fingerprint,
            'eligible_final': eligible,
            'gate_reason': reason,
            'comparison_project_ids': project_ids,
        }

    @service_initializer
    def _workbench_destination_registry(self):
        if self._report_workbench_destinations is None:
            from vcstudio.project.report_insights import OpaqueDestinationRegistry

            self._report_workbench_destinations = OpaqueDestinationRegistry(
                schema='vcstudio.report-workbench-destination/v1',
                purpose='report-workbench',
                token_prefix='report-workbench.',
            )
        return self._report_workbench_destinations

    def report_workbench_bootstrap(self, project_id, preset_id=None):
        try:
            record = self._report_workbench_project_record(project_id)
            return self._call_with_project_bindings(
                [record], lambda: self._reports().bootstrap(
                    record['path'], preset_id=preset_id))
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'schema': 'vcstudio.report-workbench-bootstrap/v1',
                'ok': False, 'project_id': None, 'project': None,
                'catalog': None, 'report_spec': None, 'status': None,
                'history': None, 'error': self._report_workbench_error(exc),
            }

    def report_workbench_preview(self, project_id, request=None):
        try:
            record = self._report_workbench_project_record(project_id)
            records = self._project_records_for_request(record, request)
            return self._call_with_project_bindings(
                records, lambda: self._reports().preview(
                    record['path'], request))
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'schema': 'vcstudio.report-preview/v1', 'ok': False,
                'project_id': None, 'preview_id': None, 'preview_token': None,
                'artifact_status': 'failed', 'error': self._report_workbench_error(exc),
            }

    def report_workbench_pick_destination(self, project_id):
        """Select a directory natively and expose only a project-bound token."""

        schema = 'vcstudio.report-workbench-destination/v1'
        try:
            identifier = str(project_id or '').strip()
            record = self._report_workbench_project_record(identifier)

            def select_destination():
                if self._dialog_fn is not None:
                    path = self._dialog_fn('dir')
                else:
                    import webview

                    win = webview.windows[0] if webview.windows else None
                    selected = (win.create_file_dialog(webview.FOLDER_DIALOG)
                                if win else None)
                    path = selected[0] if selected else None
                if not path:
                    return {
                        'schema': schema, 'ok': True, 'cancelled': True,
                        'destination_token': None, 'display_name': None,
                        'error': None,
                    }
                selected = self._workbench_destination_registry().register(
                    path, binding=identifier)
                return {'ok': True, 'cancelled': False, 'error': None, **selected}

            return self._call_with_project_bindings(
                [record], select_destination)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'schema': schema, 'ok': False, 'cancelled': False,
                'destination_token': None, 'display_name': None,
                'error': self._report_workbench_error(exc),
            }

    def report_workbench_publish(self, project_id, destination_token,
                                 preview_id, expected=None):
        try:
            identifier = str(project_id or '').strip()
            record = self._report_workbench_project_record(identifier)

            def publish():
                if self._report_workbench_destinations is None:
                    raise ValueError('report destination has not been selected')
                out_dir = self._report_workbench_destinations.consume(
                    destination_token, expected_binding=identifier)
                return self._reports().publish(
                    record['path'], out_dir, preview_id, expected,
                    public=True, record_artifact=True)

            return self._call_with_project_bindings([record], publish)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'schema': 'vcstudio.report-publish/v1', 'ok': False,
                'project_id': None, 'preview_id': str(preview_id or '') or None,
                'kind': None, 'artifact_status': 'failed', 'files': {},
                'error': self._report_workbench_error(exc),
            }

    def report_workbench_history(self, project_id):
        try:
            record = self._report_workbench_project_record(project_id)
            return self._call_with_project_bindings(
                [record], lambda: self._reports().history(record['path']))
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'schema': 'vcstudio.report-history/v1', 'ok': False,
                'project_id': None, 'generation': 0, 'revisions': [],
                'error': self._report_workbench_error(exc),
            }
