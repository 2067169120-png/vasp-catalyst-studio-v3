"""会话恢复、偏好设置与项目事实投影。"""
from __future__ import annotations

import copy
import re


class Workspace:
    """会话恢复、偏好设置与项目事实投影。"""
    # ── Phase B:可恢复工作区上下文（UI 偏好与项目科学事实严格分轴） ─────────────
    _WORKSPACE_CONTEXT_SCHEMA = 'vcstudio.workspace-context/v1'

    _WORKSPACE_RUNTIME_FIELDS = (
        'running', 'paused', 'tick_running', 'enabled', 'interval_seconds',
        'last_started', 'last_finished', 'next_check', 'outcome_seq',
    )

    @classmethod
    def _workspace_context_failure(cls, error):
        return {
            'ok': False,
            'schema': cls._WORKSPACE_CONTEXT_SCHEMA,
            'authority_id': None,
            'state_revision': None,
            'selection': None,
            'workspace_intent': {'scenario': None, 'engine': None,
                                 'calculation': None},
            'project': None,
            'pipeline': None,
            'runtime': None,
            'sync': {'last_check_at': None, 'last_success_at': None,
                     'status': 'unknown', 'synced_targets': 0},
            'restore': {'panels': {}, 'filters': {}, 'sort': {}, 'scroll': {},
                        'draft_refs': {}},
            'unsaved': {'known': False, 'dirty': None, 'draft_ids': []},
            'activity': {'latest_cursor': 0, 'unread': 0, 'recent': [],
                         'durable': False},
            'projects': [],
            'degraded': [{'kind': 'workspace_state_unavailable',
                          'message': cls._workspace_public_text(error)}],
            'error': cls._workspace_public_text(error),
        }

    def workspace_preferences_update(self, patch, expected_revision,
                                     expected_authority_id=None):
        """Atomically update UI-only workspace preferences with revision CAS."""
        try:
            if not isinstance(expected_authority_id, str) \
                    or not re.fullmatch(r'[a-f0-9]{32}', expected_authority_id):
                raise ValueError(
                    'expected_authority_id is required for workspace-state CAS')
            result = self._ws().update(
                patch, expected_revision, expected_authority_id)
            return {
                'ok': bool(result.get('ok')),
                'conflict': bool(result.get('conflict')),
                'authority_id': result.get('authority_id'),
                'state_revision': result.get('state_revision'),
                'preferences': result.get('preferences'),
                'error': self._workspace_public_text(result.get('error')) or None,
            }
        except Exception as e:                            # noqa: BLE001 JSON-safe bridge envelope
            return {'ok': False, 'conflict': False, 'authority_id': None,
                    'state_revision': None,
                    'preferences': None,
                    'error': self._workspace_public_text(e)}

    def _workspace_intent(self, degraded):
        # Embedders historically override these three narrow accessors on an
        # Api instance.  Preserve that explicit adapter seam; the production
        # class path below always reads one atomic settings-context snapshot.
        legacy_names = ('scenario_get', 'engine_get', 'calculation_get')
        if all(callable(self.__dict__.get(name)) for name in legacy_names):
            try:
                scenario_result = self.scenario_get()
                engine_result = self.engine_get()
                calculation_result = self.calculation_get()
                scenario = scenario_result.get('scenario') or {}
                scenario_view = {
                    'key': scenario.get('key'), 'name': scenario.get('name'),
                    'configured': bool(scenario_result.get('configured')),
                    'source': 'legacy.context.adapter',
                }
                engine_view = {
                    'key': engine_result.get('engine'),
                    'configured': bool(engine_result.get('configured')),
                    'allowed': bool(engine_result.get('engine')),
                    'capability': engine_result.get('capability') or {},
                    'source': 'legacy.context.adapter',
                }
                key = calculation_result.get('active_calculation') or None
                calculation_view = {
                    'key': key,
                    'configured': bool(calculation_result.get('configured')),
                    'allowed': bool(key and key in (calculation_result.get('allowed') or [])),
                    'allowed_keys': list(calculation_result.get('allowed') or []),
                    'engine': calculation_result.get('engine') or None,
                    'source': 'legacy.context.adapter',
                }
                return {'scenario': scenario_view, 'engine': engine_view,
                        'calculation': calculation_view}
            except Exception as e:                       # noqa: BLE001 compatibility adapter
                degraded.append({'kind': 'workspace_intent_unavailable',
                                 'message': self._workspace_public_text(e)})
        try:
            result = self.settings_context_get()
            context = result.get('context') if result.get('ok') else None
            if not isinstance(context, dict):
                raise RuntimeError(result.get('error') or 'workspace context unavailable')
            scenario = context.get('scenario') or {}
            configured = context.get('configured') or {}
            scenario_view = {
                'key': scenario.get('key'),
                'name': scenario.get('name'),
                'configured': bool(configured.get('scenario')),
                'source': 'settings_context.authority',
            }
            engine_view = {
                'key': context.get('engine'),
                'configured': bool(configured.get('engine')),
                'allowed': bool(context.get('engine')),
                'capability': context.get('capability') or {},
                'source': 'settings_context.authority',
            }
            key = context.get('calculation') or None
            calculation_view = {
                'key': key,
                'configured': bool(configured.get('calculation')),
                'allowed': bool(key and key in (context.get('allowed') or [])),
                'allowed_keys': list(context.get('allowed') or []),
                'engine': context.get('engine') or None,
                'source': 'settings_context.authority',
            }
        except Exception as e:                            # noqa: BLE001 partial context remains usable
            message = self._workspace_public_text(e)
            degraded.extend([
                {'kind': 'scenario_unavailable', 'message': message},
                {'kind': 'engine_unavailable', 'message': message},
                {'kind': 'calculation_unavailable', 'message': message},
            ])
            scenario_view = None
            engine_view = None
            calculation_view = None
        return {'scenario': scenario_view, 'engine': engine_view,
                'calculation': calculation_view}

    def _workspace_runtime(self, degraded):
        try:
            result = self.pipeline_runtime_status()
        except Exception as e:                            # noqa: BLE001
            degraded.append({'kind': 'runtime_unavailable',
                             'message': self._workspace_public_text(e)})
            return None, {}, {'last_check_at': None, 'last_success_at': None,
                              'status': 'unknown', 'synced_targets': 0}, {
                                  'latest_cursor': 0, 'unread': 0, 'recent': [],
                                  'durable': False}
        state = result.get('state') if result.get('ok') else None
        if not isinstance(state, dict):
            degraded.append({'kind': 'runtime_unavailable',
                             'message': self._workspace_public_text(result.get('error'))})
            return None, {}, {'last_check_at': None, 'last_success_at': None,
                              'status': 'unknown', 'synced_targets': 0}, {
                                  'latest_cursor': 0, 'unread': 0, 'recent': [],
                                  'durable': False}
        runtime = {key: copy.deepcopy(state.get(key))
                   for key in self._WORKSPACE_RUNTIME_FIELDS}
        runtime['last_error'] = (self._workspace_public_text(state.get('last_error'))
                                 if state.get('last_error') else None)
        outcome = state.get('last_outcome') if isinstance(state.get('last_outcome'), dict) else {}
        try:
            synced = max(0, int(outcome.get('synced') or 0))
        except (TypeError, ValueError):
            synced = 0
        outcome_errors = outcome.get('errors') if isinstance(outcome.get('errors'), list) else []
        has_sync_error = bool(runtime['last_error'] or outcome_errors)
        if synced and has_sync_error:
            sync_status = 'partial'
            degraded.append({
                'kind': 'sync_partial_failure',
                'message': f'{len(outcome_errors) + int(bool(runtime["last_error"]))} '
                           'sync error(s) occurred after at least one target succeeded',
            })
        elif synced:
            sync_status = 'succeeded'
        elif has_sync_error:
            sync_status = 'failed'
        elif outcome:
            sync_status = 'checked'
        else:
            sync_status = 'unknown'
        sync = {
            'last_check_at': state.get('last_finished'),
            'last_success_at': state.get('last_finished') if synced else None,
            'status': sync_status,
            'synced_targets': synced,
        }
        recent = []
        history = state.get('outcome_history') if isinstance(
            state.get('outcome_history'), list) else []
        for item in history[-5:]:
            if not isinstance(item, dict):
                continue
            item_outcome = item.get('outcome') if isinstance(item.get('outcome'), dict) else {}
            errors = item_outcome.get('errors') if isinstance(
                item_outcome.get('errors'), list) else []
            events = item_outcome.get('events') if isinstance(
                item_outcome.get('events'), list) else []
            try:
                item_synced = max(0, int(item_outcome.get('synced') or 0))
            except (TypeError, ValueError):
                item_synced = 0
            item_failed = bool(item.get('error') or errors)
            recent.append({
                'cursor': int(item.get('seq') or 0),
                'ts': item.get('finished'),
                'kind': 'pipeline_tick',
                'status': ('partial' if item_synced and item_failed else
                           'failed' if item_failed else 'completed'),
                'event_count': len(events),
                'error_count': len(errors) + int(bool(item.get('error'))),
                'durability': 'process',
            })
        activity = {
            'latest_cursor': int(state.get('outcome_seq') or 0),
            'unread': 0,
            'recent': recent,
            'durable': False,
        }
        return runtime, state, sync, activity

    def _workspace_project_facts(self, project_id, project, list_row, pipeline_row,
                                 selected_job_id, degraded, *, member_manifests=None,
                                 standalone_dirs=()):
        member_dirs = self._project_member_dirs(project)
        engines, task_types = set(), set()
        manifests = {}
        unreadable = 0
        for directory in member_dirs:
            try:
                manifest = self._projection_manifest(directory, member_manifests)
            except Exception:                             # noqa: BLE001 member remains explicitly partial
                manifest = None
            if not isinstance(manifest, dict):
                unreadable += 1
                continue
            job_id = self._workspace_job_id(directory, manifest)
            # 同一标识匹配多个成员时不能按列表顺序猜测用户选的是哪一个。
            manifests[job_id] = None if job_id in manifests else manifest
            inputs = manifest.get('inputs') if isinstance(manifest.get('inputs'), dict) else {}
            raw_engine = inputs.get('engine') or 'vasp'
            try:
                engine = self._ta().normalize_engine(raw_engine)
            except Exception:                             # noqa: BLE001 legacy-safe VASP fallback
                engine = str(raw_engine or 'vasp').strip().lower() or 'vasp'
            if engine:
                engines.add(engine)
            task_type = str(manifest.get('task_type') or '').strip()
            if task_type:
                task_types.add(task_type)
        if unreadable:
            degraded.append({
                'kind': 'project_manifest_incomplete', 'project_id': project_id,
                'count': unreadable,
                'message': f'{unreadable} 个项目成员的 job.yaml 不可读',
            })
        preparation = project.get('preparation') or {}
        project_mode = str(project.get('work_mode') or
                           (preparation.get('work_mode')
                            if isinstance(preparation, dict) else '') or '').strip() or None
        engine_list = sorted(engines)
        task_list = sorted(task_types)
        project_view = {
            'id': project_id,
            'name': list_row.get('name') or '',
            'selection_status': 'valid',
            'project_mode': project_mode,
            'member_count': int(list_row.get('n_members') or len(member_dirs)),
            'done_count': int((pipeline_row or {}).get('done')
                              if (pipeline_row or {}).get('done') is not None
                              else list_row.get('n_done') or 0),
            'actual_engines': engine_list,
            'actual_engine': engine_list[0] if len(engine_list) == 1 and not unreadable else None,
            'actual_task_types': task_list,
            'actual_task_type': task_list[0] if len(task_list) == 1 and not unreadable else None,
            'facts_completeness': 'complete' if not unreadable else 'partial',
        }
        selected_job = None
        if selected_job_id:
            # 独立作业可在本项目内恢复选择，不能改变项目科学成员数、引擎或进度。
            science_keys = {self._workspace_path_key(d) for d in member_dirs}
            for directory in standalone_dirs:
                if self._workspace_path_key(directory) in science_keys:
                    continue
                try:
                    candidate = self._projection_manifest(directory, member_manifests)
                except Exception:                         # 无法恢复的选择单独降级
                    continue
                if (isinstance(candidate, dict)
                        and self._workspace_job_id(directory, candidate) == selected_job_id):
                    manifests[selected_job_id] = None if selected_job_id in manifests else candidate
            manifest = manifests.get(selected_job_id)
            if manifest is None:
                degraded.append({
                    'kind': 'selected_job_missing', 'job_id': selected_job_id,
                    'message': '保存的作业选择不属于当前项目或其清单不可读',
                })
            else:
                inputs = manifest.get('inputs') if isinstance(manifest.get('inputs'), dict) else {}
                raw_engine = inputs.get('engine') or 'vasp'
                try:
                    job_engine = self._ta().normalize_engine(raw_engine)
                except Exception:                         # noqa: BLE001
                    job_engine = str(raw_engine or 'vasp').strip().lower() or 'vasp'
                updated = self._job_update_time(manifest)
                selected_job = {
                    'id': selected_job_id,
                    'state': manifest.get('state'),
                    'engine': job_engine,
                    'task_type': manifest.get('task_type') or None,
                    'calc_type': manifest.get('calc_type') or None,
                    'updated_at': updated or None,
                }
        return project_view, selected_job

    def _workspace_pipeline_view(self, pipeline_row):
        if not isinstance(pipeline_row, dict):
            return None
        allowed = (
            'stage', 'stage_index', 'stages', 'needs_human', 'recover_round',
            'done', 'total', 'artifact_status', 'scientific_status',
            'scientific_qualification', 'publication_gate_status',
            'desired_report_kind', 'report_kind', 'report_status', 'report_reason',
        )
        out = {key: copy.deepcopy(pipeline_row.get(key)) for key in allowed}
        out['report_reason'] = self._workspace_public_text(out.get('report_reason')) or None
        blockers = []
        if out.get('needs_human'):
            blockers.append({'kind': 'manual_intervention_required',
                             'message': '至少一个项目成员需要人工处理'})
        if out.get('publication_gate_status') == 'blocked':
            blockers.append({'kind': 'publication_gate_blocked',
                             'message': out.get('report_reason') or '报告发布门禁未通过'})
        out['blockers_state'] = 'known'
        out['blockers'] = blockers
        return out

    def _workspace_context_build(self):
        """Return one canonical, path-free workspace context snapshot.

        ``workspace_intent`` contains user preferences.  ``project`` (including
        its selected-job subrecord) and ``pipeline`` contain only facts read
        from the selected registered project and its manifests.
        """
        try:
            state = self._ws().read()
        except Exception as e:                            # noqa: BLE001 state is the restore authority
            return self._workspace_context_failure(e)
        preferences = copy.deepcopy(state.get('preferences') or {})
        degraded = []
        intent = self._workspace_intent(degraded)

        member_manifests = {}
        try:
            registry = self._project_registry_snapshot(manifests=member_manifests)
        except Exception as e:                            # noqa: BLE001
            registry = {'public_rows': [], 'by_id': {}, 'duplicate_ids': set(),
                        'failures': []}
            degraded.append({'kind': 'project_registry_unavailable',
                             'message': self._workspace_public_text(e)})
        if registry['duplicate_ids']:
            degraded.append({'kind': 'duplicate_project_id',
                             'message': '项目注册表包含重复 opaque project_id'})
        if registry['failures']:
            degraded.append({'kind': 'project_registry_incomplete',
                             'count': len(registry['failures']),
                             'message': '部分注册项目不可读'})
        try:
            pipeline_result = self._pipeline_projection(
                registry if 'records' in registry else None, manifests=member_manifests)
        except Exception as e:                            # noqa: BLE001
            pipeline_result = {'ok': False, 'projects': [], 'error': str(e)}
        if not pipeline_result.get('ok'):
            degraded.append({'kind': 'pipeline_status_unavailable',
                             'message': self._workspace_public_text(
                                 pipeline_result.get('error'))})
        pipeline_by_id = {
            str(row.get('project_id') or ''): row
            for row in (pipeline_result.get('projects') or []) if isinstance(row, dict)
        }

        projects = []
        candidates = {}
        for list_row in registry['public_rows']:
            if not isinstance(list_row, dict):
                continue
            project_id = str(list_row.get('project_id') or '')
            matches = registry['by_id'].get(project_id) or []
            if len(matches) != 1:
                continue
            record = matches[0]
            project = record.get('read_view', record['project'])
            pipeline_row = pipeline_by_id.get(project_id)
            row = {
                'project_id': project_id,
                'name': list_row.get('name') or '',
                'n_members': int(list_row.get('n_members') or 0),
                'n_done': int((pipeline_row or {}).get('done')
                              if (pipeline_row or {}).get('done') is not None
                              else list_row.get('n_done') or 0),
                'stage': (pipeline_row or {}).get('stage'),
                'needs_human': ((pipeline_row or {}).get('needs_human')
                                if pipeline_row is not None else None),
            }
            projects.append(row)
            candidates.setdefault(project_id, []).append(
                {'project': project, 'list_row': list_row,
                 'pipeline_row': pipeline_row})

        current_id = preferences.get('current_project_id')
        selection_status = 'none'
        selected = None
        if current_id:
            matches = candidates.get(current_id) or []
            if len(matches) == 1 and isinstance(matches[0].get('project'), dict):
                selection_status = 'valid'
                selected = matches[0]
            elif len(matches) > 1 or current_id in registry['duplicate_ids']:
                selection_status = 'ambiguous'
                if current_id not in registry['duplicate_ids']:
                    degraded.append({'kind': 'duplicate_project_id', 'project_id': current_id,
                                     'message': '保存的项目 ID 对应多个注册项目'})
            else:
                selection_status = 'missing'
                degraded.append({'kind': 'selected_project_missing',
                                 'project_id': current_id,
                                 'message': '保存的项目选择已不存在或不可读'})

        project_view = None
        selected_job = None
        pipeline_view = None
        if selected is not None:
            record = registry['by_id'][current_id][0]
            standalone = (directory for directory, role in self._registered_job_roles(record)
                          if role == 'standalone') if selected['project'].get('standalone') else ()
            project_view, selected_job = self._workspace_project_facts(
                current_id, selected['project'], selected['list_row'],
                selected['pipeline_row'], preferences.get('selected_job_id'), degraded,
                member_manifests=member_manifests, standalone_dirs=standalone)
            project_view['selected_job'] = selected_job
            pipeline_view = self._workspace_pipeline_view(selected['pipeline_row'])
            if pipeline_view is None:
                degraded.append({'kind': 'selected_pipeline_unavailable',
                                 'project_id': current_id,
                                 'message': '当前项目的管线状态不可用'})

        runtime, _runtime_state, sync, activity = self._workspace_runtime(degraded)
        draft_refs = copy.deepcopy(preferences.get('draft_refs') or {})
        dirty_drafts = sorted(
            draft_id for draft_id, ref in draft_refs.items()
            if isinstance(ref, dict) and ref.get('dirty') is True)
        has_draft_signal = bool(draft_refs)
        selection = {
            'route': copy.deepcopy(preferences.get('route')),
            'route_hash': ((preferences.get('route') or {}).get('hash')
                           if isinstance(preferences.get('route'), dict) else None),
            'project_id': current_id,
            'analysis_id': preferences.get('current_analysis_id'),
            'job_id': preferences.get('selected_job_id'),
            'selection_status': selection_status,
            'source': ('persisted_user_preference'
                       if any(preferences.get(key) is not None
                              for key in ('route', 'current_project_id',
                                          'current_analysis_id', 'selected_job_id'))
                       else 'default'),
        }
        return {
            'ok': True,
            'schema': self._WORKSPACE_CONTEXT_SCHEMA,
            'authority_id': state.get('authority_id'),
            'state_revision': state.get('revision'),
            'selection': selection,
            'workspace_intent': intent,
            'project': project_view,
            'pipeline': pipeline_view,
            'runtime': runtime,
            'sync': sync,
            'restore': {
                'panels': copy.deepcopy(preferences.get('panels') or {}),
                'filters': copy.deepcopy(preferences.get('filters') or {}),
                'sort': copy.deepcopy(preferences.get('sort') or {}),
                'scroll': copy.deepcopy(preferences.get('scroll') or {}),
                'draft_refs': draft_refs,
            },
            'unsaved': {
                'known': has_draft_signal,
                'dirty': bool(dirty_drafts) if has_draft_signal else None,
                'draft_ids': dirty_drafts,
            },
            'activity': activity,
            'projects': projects,
            'degraded': degraded,
            'error': None,
        }

    def workspace_context(self):
        """Public JSON-safe workspace context endpoint."""
        try:
            return self._workspace_context_build()
        except Exception as e:                            # noqa: BLE001 bridge must never leak exceptions
            return self._workspace_context_failure(e)

    def workspace_context_get(self):
        """Compatibility alias for clients that use explicit getter names."""
        return self.workspace_context()
