"""托管调度器、管线状态计算及单轮调度。"""
from __future__ import annotations

import copy
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from vcstudio.shared.digests import sha256_file as _sha256_file

from .job_states import _ACTIVE_STATES

_STAGES = ('generate', 'submit', 'monitor', 'recover', 'analysis', 'report_done')

_TERMINAL_FAIL = ('FAILED', 'UNCONVERGED')


class Pipeline:
    """托管调度器、管线状态计算及单轮调度。"""
    # ── 进程级自动托管调度器 ────────────────────────────────────────────────
    _PIPELINE_LOCATOR_KEYS = frozenset({
        'path', 'paths', 'project_path', 'project_paths', 'project_root',
        'root', 'dir', 'dirs', 'directory', 'directories', 'locator',
        'locators', 'destination', 'report', 'files', 'figures_dir',
        'out_dir', 'output_dir', 'manifest_path', 'recovery_path',
    })

    _PIPELINE_RUNTIME_KEYS = (
        'running', 'paused', 'tick_running', 'enabled', 'interval_seconds',
        'last_started', 'last_finished', 'next_check', 'outcome_seq',
        'outcome_history', 'last_outcome', 'last_error',
    )

    @classmethod
    def _pipeline_public_value(cls, value, *, key=''):
        """Recursively project one pipeline value across the browser boundary."""
        normalized = str(key or '').strip().lower().replace('-', '_')
        if isinstance(value, dict):
            projected = {}
            for raw_key, item in value.items():
                item_key = str(raw_key)
                item_normalized = item_key.strip().lower().replace('-', '_')
                if (item_normalized in cls._PIPELINE_LOCATOR_KEYS
                        or item_normalized.endswith(('_path', '_paths', '_dir', '_dirs'))):
                    continue
                safe_key = cls._pipeline_public_value(item_key, key='field_name')
                projected[str(safe_key)] = cls._pipeline_public_value(
                    item, key=item_normalized)
            return projected
        if isinstance(value, (list, tuple)):
            return [cls._pipeline_public_value(item, key=normalized) for item in value]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if normalized == 'last_error' and value:
            return 'Pipeline scheduler operation failed.'
        try:
            from vcstudio.project.report_insights import redact
            projected = redact(value, key=normalized)
            # ``redact`` JSON-normalises unknown objects with ``str(value)``.
            # Re-check that resulting string so PathLike/custom objects cannot
            # smuggle a locator or credential through their textual form.
            if isinstance(projected, str):
                projected = redact(projected, key=normalized)
                return cls._workspace_public_text(projected)
            return projected
        except Exception:                                 # noqa: BLE001 fail-safe projection
            return '[redacted-sensitive-value]'

    @classmethod
    def _pipeline_public_state(cls, state):
        source = state if isinstance(state, dict) else {}
        return {
            key: cls._pipeline_public_value(source.get(key), key=key)
            for key in cls._PIPELINE_RUNTIME_KEYS
        }

    def _publish_pipeline_runtime(self, state):
        """保存调度线程的只读快照；前端只轮询该快照，不再自己驱动计算。"""
        with self._pipeline_runtime_lock:
            self._pipeline_runtime = copy.deepcopy(
                self._pipeline_public_state(state))

    def start_background_services(self):
        """启动唯一后台调度线程；由桌面入口调用，重复调用安全。"""
        try:
            try:
                self._method_recipe_recovery_state = (
                    self._method_recipe_publisher_instance().recover_all())
            except Exception:                             # noqa: BLE001 recovery remains fail-closed
                self._method_recipe_recovery_state = {
                    'finalized': 0, 'rolled_back': 0, 'blocked': 1,
                }
            if self._pipeline_supervisor is None:
                cls = self._pipeline_supervisor_cls
                if cls is None:
                    from vcstudio.gui_web.pipeline_supervisor import PipelineSupervisor
                    cls = PipelineSupervisor
                self._pipeline_supervisor = cls(
                    self._autopilot_cfg, self.pipeline_tick,
                    self._publish_pipeline_runtime)
            started = bool(self._pipeline_supervisor.start())
            return {'ok': True, 'started': started,
                    'state': self._pipeline_public_state(
                        self._pipeline_supervisor.snapshot()), 'error': None}
        except Exception:                                 # noqa: BLE001 public boundary
            return {'ok': False, 'started': False, 'state': None,
                    'error': 'Pipeline scheduler could not be started.'}

    def stop_background_services(self):
        """关闭后台线程；已在执行的一拍不会被暴力终止。"""
        try:
            if self._pipeline_supervisor is None:
                return {'ok': True, 'stopped': True, 'error': None}
            stopped = bool(self._pipeline_supervisor.stop(timeout=2.0))
            return {'ok': stopped, 'stopped': stopped,
                    'error': None if stopped else '后台任务仍在收尾，将在本拍结束后退出'}
        except Exception:                                 # noqa: BLE001 public boundary
            return {'ok': False, 'stopped': False,
                    'error': 'Pipeline scheduler could not be stopped.'}

    def pipeline_runtime_status(self):
        """返回调度器状态与最近一拍结果，供 UI 展示下一次检查和阻塞原因。"""
        try:
            if self._pipeline_supervisor is not None:
                state = self._pipeline_supervisor.snapshot()
            else:
                with self._pipeline_runtime_lock:
                    state = copy.deepcopy(self._pipeline_runtime)
            return {'ok': True, 'state': self._pipeline_public_state(state),
                    'error': None}
        except Exception:                                 # noqa: BLE001 public boundary
            return {'ok': False, 'state': None,
                    'error': 'Pipeline runtime status is unavailable.'}

    def pipeline_wake(self):
        """要求后台线程立即补跑一拍；不会创建第二个并发调度器。"""
        started = self.start_background_services()
        if not started.get('ok'):
            return {'ok': False, 'queued': False, 'error': started.get('error')}
        try:
            queued = bool(self._pipeline_supervisor.wake())
            return {'ok': True, 'queued': queued, 'error': None}
        except Exception:                                 # noqa: BLE001 public boundary
            return {'ok': False, 'queued': False,
                    'error': 'Pipeline scheduler could not be woken.'}

    # ── 自动驾驶管线 ─────────────────────────────────────────────────────────────
    def _autopilot_cfg(self):
        try:
            ui = self._config.get_ui_state()
        except Exception:                                 # noqa: BLE001
            ui = {}
        d = self._ui_defaults(ui if isinstance(ui, dict) else {})
        return {'enabled': d['autopilot'], 'interval': d['poll_interval'],
                'cont': d['autopilot_continue'], 'fetch': d['autopilot_fetch'],
                'report': d['autopilot_report'],
                'campaigns': d['autopilot_campaigns']}

    def _member_states(self, proj, *, manifests=None):
        """项目成员状态、续算轮次与远端结果是否已完整回到本地。"""
        out = []
        for d in self._project_member_dirs(proj):
            # 只读概览共享本轮清单，托管、提交、报告等操作仍独立重验。
            m = self._projection_manifest(d, manifests)
            if m is None:
                out.append({'dir': d, 'state': None, 'restartable': False, 'rounds': 0})
                continue
            res = m.get('results') or {}
            dgn = res.get('diagnosis') or {}
            out.append({'dir': d, 'state': m.get('state'),
                        'restartable': bool(dgn.get('restartable')),
                        'rounds': int(res.get('continue_rounds', 0) or 0),
                        'local_results_ready': self._local_results_ready(d, m)})
        return out

    @staticmethod
    def _local_results_ready(job_dir, manifest):
        """当前调度轮次的结果已完整下载；旧轮次同名文件不能冒充新结果。"""
        if not manifest:
            return False
        remote_dir = str(manifest.get('remote_dir') or '')
        if not remote_dir:
            # 本地导入的已算结果没有远端身份，沿用其 manifest 状态/能量证据。
            return True
        job_id = str(manifest.get('scheduler_job_id') or '')
        results = manifest.get('results') or {}
        if (str(manifest.get('state') or '') != 'DONE'
                or not job_id or not results.get('fetched_at')
                or str(results.get('fetched_state') or '') != 'DONE'
                or str(results.get('fetched_job_id') or '') != job_id
                or str(results.get('fetched_remote_dir') or '') != remote_dir):
            return False
        try:
            from vcstudio.cluster.execution_plan import current_attempt_token
            if (str(results.get('fetched_attempt_token') or '')
                    != current_attempt_token(manifest)):
                return False
        except (ImportError, TypeError, ValueError):
            return False
        contract = results.get('fetch_contract') or {}
        if (not isinstance(contract, dict)
                or str(contract.get('state') or '') != 'DONE'
                or str(contract.get('scheduler_job_id') or '') != job_id
                or str(contract.get('remote_dir') or '') != remote_dir
                or str(contract.get('attempt_token') or '')
                != str(results.get('fetched_attempt_token') or '')):
            return False
        hashes = results.get('fetched_sha256') or {}
        sizes = results.get('fetched_sizes') or {}
        fetched = {str(name) for name in (results.get('fetched') or [])}
        for filename in fetched:
            path = os.path.join(job_dir, *filename.split('/'))
            try:
                if (not os.path.isfile(path)
                        or int(sizes.get(filename, -1)) != os.path.getsize(path)
                        or str(hashes.get(filename) or '') != _sha256_file(path)):
                    return False
            except (OSError, TypeError, ValueError):
                return False
        if str(manifest.get('task_type') or '') == 'neb':
            return bool(fetched)
        required = {'CONTCAR', 'OSZICAR', 'OUTCAR'}
        missing = {str(name) for name in (results.get('fetched_missing') or [])}
        return (required.issubset(fetched) and required.isdisjoint(missing)
                and required.issubset(set(hashes))
                and required.issubset(set(sizes)))

    def _project_stage(self, states, has_marker):
        """成员状态 + 报告标记 → (stage, needs_human, recover_round)。规则见 pipeline_status。"""
        all_states = [s['state'] for s in states]
        exhausted = any(s['state'] in _TERMINAL_FAIL and s['restartable']
                        and s['rounds'] >= 3 for s in states)
        needs_human = (any(s == 'NEEDS_HUMAN' for s in all_states) or exhausted
                       or any(s['state'] in _TERMINAL_FAIL and not s['restartable']
                              for s in states))
        recover_round = max([s['rounds'] for s in states
                             if s['restartable'] and s['state'] in _TERMINAL_FAIL] or [0])
        if not states:
            stage = 'generate'
        elif any(s == 'CREATED' for s in all_states):
            stage = 'submit'
        elif any(s in _ACTIVE_STATES for s in all_states):
            stage = 'monitor'
        elif any(s['restartable'] and s['state'] in _TERMINAL_FAIL and s['rounds'] < 3
                 for s in states):
            stage = 'recover'
        elif all_states and all(s == 'DONE' for s in all_states):
            if not all(s.get('local_results_ready', True) for s in states):
                stage = 'monitor'  # 已结束但结果尚未完整回收，不能提前进入分析
            else:
                stage = 'report_done' if has_marker else 'analysis'
        elif any(s in _TERMINAL_FAIL for s in all_states):
            stage = 'analysis'                            # 达上限/不可续算：转人工，不再伪装恢复中
        else:
            stage = 'generate'
        return stage, needs_human, recover_round

    def pipeline_status(self):
        """每项目管线阶段:生成→提交→监控→恢复(n/3)→分析→报告完成;NEEDS_HUMAN 红旗。"""
        try:
            snapshot = self._project_registry_snapshot(include_progress=False)
        except Exception:
            snapshot = None
        return self._pipeline_projection(snapshot)

    def _pipeline_projection(self, snapshot, *, manifests=None):
        if snapshot is None:
            return self._pipeline_unavailable()
        try:
            projs = []
            failures = copy.deepcopy(snapshot['failures'])
            for index, record in enumerate(snapshot['records'], start=1):
                registered_index = record.get('registry_index', index)
                if record['project_id'] in snapshot['duplicate_ids']:
                    failures.append({
                        'project_ref': f'registered-project-{registered_index}',
                        'code': 'duplicate_project_id',
                        'message': 'Registered project identity is ambiguous.',
                    })
                    continue
                try:
                    proj = record.get('read_view', record['project'])
                    states = self._member_states(proj, manifests=manifests)
                    # 已存在但损坏的清单不能被当成尚未生成的作业。仅在读取真实
                    # 文件时验证缺失，内存适配器的空结果仍由适配器自身定义。
                    missing = getattr(self._ledger, 'manifest_missing', None)
                    if (callable(missing) and hasattr(self._manifest, 'manifest_path')
                            and any(s['state'] is None and not missing(s['dir']) for s in states)):
                        raise ValueError('unreadable project job')
                    summary = self._adsorption.delta_e_rows(proj)
                    raw_marker = (proj.get('autopilot_report')
                                  if isinstance(proj.get('autopilot_report'), dict)
                                  else {})
                    canonical = self._canonical_report_status(proj, summary)
                    has_marker = bool(canonical.get('artifact_current'))
                    raw_blocked = (proj.get('autopilot_report_blocked')
                                   if isinstance(proj.get('autopilot_report_blocked'), dict)
                                   else {})
                    has_legacy_blocked = self._blocked_report_marker_current(
                        proj, summary)
                    marker = raw_marker if has_marker else {}
                    use_legacy_blocked = bool(has_legacy_blocked and not raw_marker)
                    blocked = raw_blocked if use_legacy_blocked else {}
                    report_files = ((marker or {}).get('files') or
                                    (blocked or {}).get('files') or {})
                    public_report_files = {
                        str(fmt): True for fmt, value in report_files.items()
                        if value
                    }
                    raw_contracts = ((marker or {}).get('contracts') or {})
                    public_contracts = {
                        str(kind): {
                            field: contract.get(field)
                            for field in ('schema', 'sha256', 'file_sha256', 'size')
                            if field in contract
                        }
                        for kind, contract in raw_contracts.items()
                        if isinstance(contract, dict)
                    }
                    if raw_marker:
                        scientific_status = canonical['scientific_status']
                    elif use_legacy_blocked:
                        scientific_status = 'diagnostic'
                    else:
                        scientific_status = None
                    all_done = self._project_all_done(states)
                    eligible_now = bool(canonical.get('eligible_final'))
                    publication_gate_status = (
                        'pending' if not all_done else
                        'eligible' if eligible_now else 'blocked')
                    desired_report_kind = ('final' if eligible_now else 'diagnostic')
                    closes_pipeline = bool(
                        (has_marker and scientific_status != 'draft')
                        or use_legacy_blocked)
                    stage, needs_human, rr = self._project_stage(
                        states, closes_pipeline)
                    artifact_status = (
                        canonical['artifact_status'] if raw_marker else
                        'ready' if use_legacy_blocked else
                        'stale' if raw_blocked else 'missing')
                    report_reason = self._workspace_public_text(
                        (canonical.get('report_reason') if raw_marker else '')
                        or (blocked or {}).get('reason')
                        or (canonical.get('report_reason')
                            if publication_gate_status == 'blocked' else '')
                        or '')
                    qualification = (
                        (canonical.get('scientific_qualification') if raw_marker else '')
                        or ('diagnostic' if use_legacy_blocked else None))
                    projs.append({
                        'project_id': record['project_id'],
                        'name': self._workspace_public_text(proj.get('name')),
                        'profile': self._workspace_public_text(
                            ((proj.get('launch') or {}).get('resources') or {}).get('profile')),
                        'stage': stage, 'stage_index': _STAGES.index(stage),
                        'stages': list(_STAGES), 'needs_human': needs_human,
                        'recover_round': rr,
                        'done': sum(1 for s in states if s['state'] == 'DONE'),
                        'total': len(states),
                        'artifact_status': artifact_status,
                        'artifact_current': bool(canonical.get('artifact_current')),
                        'scientific_status': scientific_status,
                        'scientific_qualification': qualification,
                        'scientific_stale': bool(canonical.get('scientific_stale')),
                        'publication_gate_status': publication_gate_status,
                        'desired_report_kind': desired_report_kind,
                        'report_kind': scientific_status,
                        # Compatibility alias: unlike the legacy implementation,
                        # this now reflects science state rather than file presence.
                        'report_status': scientific_status,
                        'report_reason': report_reason,
                        'report_files': public_report_files,
                        'report_contracts': public_contracts,
                    })
                except Exception:                         # noqa: BLE001 单个坏项目降级但不泄露路径
                    failures.append({
                        'project_ref': f'registered-project-{registered_index}',
                        'code': 'project_status_unavailable',
                        'message': 'Registered project status could not be read.',
                    })
            registered_total = snapshot['registered_total']
            successful_count = len(projs)
            failed_count = len(failures)
            if failed_count:
                status = 'unavailable' if successful_count == 0 else 'degraded'
                error = (
                    'No registered project status could be read.'
                    if status == 'unavailable' else
                    f'{failed_count} of {registered_total} registered project statuses '
                    f'could not be read; counts cover {successful_count} readable '
                    'projects only.'
                )
            else:
                status = 'ready'
                error = None
            return {
                'ok': status != 'unavailable',
                'status': status,
                'registered_total': registered_total,
                'successful_count': successful_count,
                'failed_count': failed_count,
                'failures': failures,
                'projects': projs,
                'error': error,
            }
        except Exception:                                 # noqa: BLE001 registry failure is public-safe
            return self._pipeline_unavailable()

    @staticmethod
    def _pipeline_unavailable():
        return {
            'ok': False,
            'status': 'unavailable',
            'registered_total': None,
            'successful_count': 0,
            'failed_count': None,
            'failures': [{
                'project_ref': 'project-registry',
                'code': 'project_registry_unavailable',
                'message': 'Registered projects could not be listed.',
            }],
            'projects': [],
            'error': 'Project registry status is unavailable.',
        }

    @staticmethod
    def _base(d):
        return os.path.basename(os.path.normpath(str(d)))

    def _tick_cluster(self, name, prof, pw, ap, events, errors):
        """单集群一轮；所有写远端动作只落在项目保存的显式提交白名单。"""
        def _key(path):
            return os.path.normcase(os.path.abspath(os.path.normpath(str(path))))

        managed_dirs = {}
        for registered_index, project_path in enumerate(
                self._adsorption.list_projects(), start=1):
            try:
                project = self._load_project_for_path(project_path)
                launch = (project or {}).get('launch') or {}
                resources = launch.get('resources') or {}
                if not (project or {}).get('autopilot_managed') or resources.get('profile') != name:
                    continue
                member_dirs = {
                    _key(path) for path in self._project_member_dirs(project)
                    if os.path.isabs(path)
                }
                submitted_dirs = launch.get('submitted_job_dirs') or []
                # 必须同时是该项目成员、且确由一站式提交成功后写入 launch 的目录。
                for path in submitted_dirs:
                    if path and os.path.isabs(path) and _key(path) in member_dirs:
                        managed_dirs[_key(path)] = str(path)
            except Exception:                             # noqa: BLE001 isolated project
                errors.append(
                    f'集群「{name}」项目托管清单读取失败'
                    f'(registered-project-{registered_index})')

        def _in_scope(job_dir):
            # 空白名单必须 fail closed，绝不能退化成“台账里的所有旧任务”。
            return _key(job_dir) in managed_dirs

        sync_ok = True
        did_remote_action = False

        def _record_remote_failure(stage, _detail=None):
            nonlocal sync_ok
            sync_ok = False
            label = {'refresh': '刷新', 'continue': '续算', 'fetch': '下载'}.get(stage, stage)
            text = f'集群「{name}」{label}失败；请查看集群诊断'
            events.append({'kind': stage, 'cluster': name, 'text': text})
            errors.append(f'集群「{name}」同步失败({label})')

        # project.launch.submitted_job_dirs 是远程写操作的授权真源；台账只是 UI 索引，
        # 丢条目后仍须继续监控明确托管的项目，不能静默停管。
        entries = [(path, self._manifest.load_manifest(path))
                   for path in managed_dirs.values()]
        targets = [d for d, m in entries
                   if m and m.get('scheduler_job_id') and m.get('cluster') == name
                   and m.get('state') in ('SUBMITTED', 'QUEUED', 'RUNNING')
                   and _in_scope(d)]
        if targets:
            res = self._bo().refresh_batch(prof, pw, targets, False)
            if res.get('needs_trust'):
                events.append({'kind': 'skip',
                               'cluster': name,
                               'text': f'集群「{name}」主机指纹未信任,跳过本轮'})
                errors.append(f'集群「{name}」同步失败:主机指纹未信任')
                return False
            did_remote_action = True
            for d, note in (res.get('results') or []):
                events.append({'kind': 'refresh', 'cluster': name,
                               'text': f'集群「{name}」任务状态已刷新'})
                if str(note).startswith('查询失败:'):
                    _record_remote_failure('refresh')
        entries2 = [(path, self._manifest.load_manifest(path))
                    for path in managed_dirs.values()]
        # 续算:刷新后 restartable 终态且 attempts<3 → 自动续算(复用 filter_continuable)
        if ap['cont']:
            try:
                cdirs = [d for d, m in entries2
                         if m and m.get('cluster') == name and _in_scope(d)]
                eligible, _sk = self._bo().filter_continuable(cdirs)
                if eligible:
                    cres = self._bo().continue_batch(prof, pw, eligible, False)
                    if cres.get('needs_trust'):
                        _record_remote_failure('continue', '主机指纹未信任')
                        return False
                    did_remote_action = True
                    for d, ok, msg in (cres.get('results') or []):
                        events.append({'kind': 'continue', 'cluster': name,
                                       'text': f'集群「{name}」续算请求已处理'})
                        if not ok:
                            _record_remote_failure('continue')
            except Exception:                             # noqa: BLE001 isolated cluster
                _record_remote_failure('continue')
        # 拉回：不能只看“本轮新变 DONE”。应用可能在任务结束后才重启，此时本地
        # 没有 fetched_at/关键输出；每拍重新检查缺口，fetch_results 成功写 fetched_at，
        # 因而完整结果天然幂等，未完整的结果会在下拍继续补拉。
        if ap['fetch']:
            try:
                needs_fetch = []
                for job_dir, manifest in entries2:
                    if (not manifest or manifest.get('cluster') != name
                            or manifest.get('state') != 'DONE'
                            or not manifest.get('remote_dir') or not _in_scope(job_dir)):
                        continue
                    if not self._local_results_ready(job_dir, manifest):
                        needs_fetch.append(job_dir)
                if needs_fetch:
                    fres = self._bo().fetch_batch(prof, pw, needs_fetch, False)
                    if fres.get('needs_trust'):
                        _record_remote_failure('fetch', '主机指纹未信任')
                        return False
                    did_remote_action = True
                    for d, ok, msg in (fres.get('results') or []):
                        events.append({'kind': 'fetch', 'cluster': name,
                                       'text': f'集群「{name}」结果回收请求已处理'})
                        if not ok:
                            _record_remote_failure('fetch')
            except Exception:                             # noqa: BLE001 isolated cluster
                _record_remote_failure('fetch')
        return sync_ok and did_remote_action

    def _project_all_done(self, states):
        return bool(states) and all(s['state'] == 'DONE' for s in states)

    def _tick_reports(self, events, errors):
        """Generate an idempotent HTML/DOCX/PDF bundle once calculations finish.

        Managed submissions and imported-result projects share this close-out
        path.  If the final scientific gate is not satisfied, the renderer
        emits a clearly labelled diagnostic bundle instead of silently doing
        nothing or mislabelling it as a final result.
        """
        for pp in self._adsorption.list_projects():
            try:
                proj = self._load_project_for_path(pp)
                if proj is None:
                    continue
                is_imported = bool(
                    proj.get('import_source') or proj.get('result_import')
                    or proj.get('imported_results'))
                if not proj.get('autopilot_managed') and not is_imported:
                    continue
                # A reference-library-only import has no clean slab/config pair
                # and therefore no project report to close out.  Keep it reusable
                # as a reference library without producing a misleading
                # “adsorption report”.
                members = proj.get('members') or {}
                if (is_imported
                        and (not members.get('clean_slab')
                             or not list(members.get('configs') or []))):
                    continue
                # Do not interpret a relative locator using the scheduler's working
                # directory, or promote a read-only rebasing into report evidence.
                if any(not os.path.isabs(d) for d in self._project_member_dirs(proj)):
                    errors.append('自动报告需要已确认的绝对成员路径，请先核对项目位置')
                    continue
                states = self._member_states(proj)
                if not self._project_all_done(states):
                    continue
                if not all(state.get('local_results_ready', True) for state in states):
                    # 远端 DONE 但轻量结果仍未完整回到本地时，不抢跑报告；_tick_cluster
                    # 会在本拍先补拉，成功后这里重新读 manifest 即可同拍继续。
                    continue
                summary = self._adsorption.delta_e_rows(proj)
                if self._report_marker_current(proj, summary):
                    current_marker = proj.get('autopilot_report') or {}
                    current_science = self._report_marker_science_state(
                        proj, current_marker, summary)
                    if (not current_science.get('stale')
                            and current_science.get('kind') != 'draft'):
                        continue
                frozen_input_fingerprint = self._report_input_fingerprint(proj, summary)
                frozen_scientific_fingerprint = self._report_scientific_fingerprint(
                    proj, summary)
                frozen_project_id = str(
                    proj.get('project_uuid') or proj.get('name') or '')
                name = proj.get('name', '') or self._base(os.path.dirname(str(pp)))
                root = proj.get('root') or os.path.dirname(str(pp))
                report_dir = os.path.join(root, 'report')
                os.makedirs(report_dir, exist_ok=True)
                report_formats = self._available_report_formats()
                rep = self._proj_report_bundle_for_path(
                    pp, report_dir, report_formats, final=True,
                    stem=f'{name}_吸附能评估报告')
                if not rep.get('ok'):
                    errors.append(f'项目「{name}」自动报告生成失败')
                    continue
                report_files = {
                    str(fmt): str(path)
                    for fmt, path in (rep.get('files') or {}).items()
                    if path and os.path.isfile(str(path))
                }
                required = set(report_formats)
                if not required.issubset(report_files):
                    missing = '、'.join(sorted(required - set(report_files)))
                    errors.append(f'项目「{name}」报告包缺少:{missing}')
                    continue
                marker = rep.get('marker') if isinstance(rep.get('marker'), dict) else None
                if marker is None:
                    # Test doubles and legacy render adapters may only return
                    # files.  They still use the same canonical persistence seam.
                    try:
                        marker_files = dict(report_files)
                        fallback_sidecars = (rep.get('sidecar_files')
                                             if isinstance(rep.get('sidecar_files'), dict)
                                             else {})
                        model_file = (rep.get('model_file')
                                      or fallback_sidecars.get('model'))
                        if model_file:
                            marker_files['model'] = model_file
                        for key, value in (rep.get('contract_files') or {}).items():
                            marker_files[f'contract_{key}'] = value
                        if rep.get('manifest'):
                            marker_files.setdefault('manifest', rep.get('manifest'))
                        marker = self._persist_report_marker(
                            proj, summary, marker_files,
                            kind=rep.get('kind') or 'diagnostic',
                            reason=rep.get('gate_reason') or '',
                            figures_dir=os.path.join(report_dir, 'figures'),
                            model_sha256=rep.get('model_sha256'),
                            report_model_sha256=rep.get('report_model_sha256'),
                            contracts=rep.get('contracts') or {},
                            scientific_qualification=rep.get(
                                'scientific_qualification'),
                            manifest=rep.get('manifest'),
                            project_path=pp,
                            expected_input_fingerprint=frozen_input_fingerprint,
                            expected_scientific_fingerprint=(
                                frozen_scientific_fingerprint),
                            expected_project_id=frozen_project_id,
                        )
                    except Exception:                     # noqa: BLE001 isolated project
                        errors.append(f'项目「{name}」报告标记落盘失败')
                        continue
                marker_science = self._report_marker_science_state(
                    proj, marker, summary)
                if marker_science.get('stale'):
                    errors.append(f'项目「{name}」报告验证状态在落盘后失效')
                    continue
                events.append({'kind': 'report_done',
                               'project_id': self._workspace_project_id(pp, proj),
                               'project': name,
                               'formats': sorted(report_files),
                               'report_kind': marker_science['kind'],
                               'engine': 'paper_report_bundle',
                               'n_figures': len(rep.get('figures') or []),
                               'text': (f'项目「{name}」'
                                        f'{"最终" if marker_science["kind"] == "final" else "诊断"}'
                                        '报告（Word + PDF + HTML）已自动生成')})
            except Exception:                             # noqa: BLE001 isolated project
                errors.append('项目报告自动化异常')

    # ── 一键出图接线:全 DONE 项目自动出图升级(auto_figures 场景感知 + 期刊风格) ──
    def _af_scenario(self, proj):
        """项目 → auto_figures 场景(lis/general)。只读项目自身口径，不受后来 UI 切换影响。"""
        mode = str((proj or {}).get('work_mode') or
                   ((proj or {}).get('preparation') or {}).get('work_mode') or '')
        if mode == 'lis' or (proj or {}).get('config_species') or (proj or {}).get('species_refs'):
            return 'lis'
        return 'general'

    def _af_molecules_dir(self):
        try:
            return (self._config.load_config().get('lis_molecules_dir') or '').strip() or None
        except Exception:                                 # noqa: BLE001
            return None

    def _auto_figures_for_project(self, proj, pp, out_dir):
        """全 DONE 项目一键出图:优先 auto_figures.run_auto_figures(场景感知 + 期刊风格 + 多面板),
        引擎不可用(缺 matplotlib)/偏好关闭 → 回退 proj_figures(bar/table/ladder)。"""
        prefs = self.figure_prefs_get()
        if prefs.get('auto_figures', True):
            try:
                r = self._af().run_auto_figures(
                    proj, self._af_scenario(proj), out_dir,
                    journal=prefs.get('journal_style', 'nature'),
                    adsorption_mod=self._adsorption,
                    molecules_dir=self._project_molecules_dir(proj),
                    compose_panel=bool(prefs.get('multi_panel', True)))
                if r.get('ok'):
                    return {'out_dir': r.get('out_dir'), 'files': list(r.get('files') or []),
                            'panel': r.get('panel'), 'manifest': list(r.get('manifest') or []),
                            'engine': 'auto_figures'}
            except Exception:                             # noqa: BLE001 引擎不可用 → 回退
                pass
        fig = self._proj_figures_for_path(
            pp, ['bar', 'table', 'ladder'], out_dir)
        return {'out_dir': fig.get('out_dir'), 'files': [], 'panel': None,
                'manifest': [], 'engine': 'proj_figures'}

    # ── campaign 全链推进接线:消费 next_derivations 自动派生下一阶段作业(自动驾驶时) ──
    def _tick_campaigns(self, events, errors):
        """扫已登记 campaign,消费 next_derivations 自动派生下一阶段作业并 mark_derived(幂等)。

        依赖 campaign_templates(不可用则整体跳过);每目录/每项失败只记 event/error,绝不抛出。
        """
        try:
            ct = self._ct()
        except Exception:                                 # noqa: BLE001 模块不可用 → 跳过
            return
        try:
            ui = self._config.get_ui_state()
        except Exception:                                 # noqa: BLE001
            ui = {}
        for cdir in list((ui or {}).get('campaign_dirs') or []):
            try:
                pending = ct.next_derivations(cdir)
            except Exception as e:                        # noqa: BLE001
                errors.append(f'批次「{self._base(cdir)}」推进扫描失败:{e}')
                continue
            for item in pending:
                src = item.get('src_dir')
                derive = item.get('derive')
                if not src or not os.path.isdir(str(src)):
                    continue
                try:
                    if derive == 'estatic':
                        r = self.derive_estatic(src, item.get('kinds') or ['pdos'])
                        ok = bool(r.get('ok'))
                    elif derive == 'freq':
                        r = self.derive_freq(src)
                        ok = bool(r.get('ok'))
                    else:
                        continue
                    if ok:
                        try:
                            ct.mark_derived(cdir, item.get('src_id'), derive)
                        except Exception as e:            # noqa: BLE001 记事件失败下拍再试
                            errors.append(f'批次派生标记失败:{e}')
                        events.append({'kind': 'derive',
                                       'text': f'{self._base(src)}:自动派生 {derive} '
                                               f'({self._base(cdir)})'})
                except Exception as e:                    # noqa: BLE001 单项失败不拖垮其他
                    errors.append(f'批次自动派生失败({self._base(src)}/{derive}):{e}')

    def pipeline_tick(self):
        """Run at most one automation tick in this backend process."""
        if not self._pipeline_lock.acquire(blocking=False):
            return self._pipeline_public_value({
                'ok': True,
                'events': [{'kind': 'skip', 'text': '上一轮自动托管仍在执行，本轮已跳过'}],
                'errors': [], 'synced': 0,
                'last_sync': time.strftime('%Y-%m-%d %H:%M:%S'),
                'busy': True,
            })
        try:
            try:
                outcome = self._pipeline_tick_once()
            except Exception:                             # noqa: BLE001 browser boundary
                outcome = {
                    'ok': False, 'events': [],
                    'errors': ['Pipeline automation failed.'], 'synced': 0,
                    'last_sync': time.strftime('%Y-%m-%d %H:%M:%S'),
                }
            return self._pipeline_public_value(outcome)
        finally:
            self._pipeline_lock.release()

    def _pipeline_tick_once(self):
        """服务端一拍编排(幂等,全部复用现有方法):逐集群刷新/续算/拉回 + 自动报告。

        返回 {'ok','events':[{kind,text,...}],'errors':[...],'last_sync','synced'}。
        无凭据的 profile 记 skip event;各阶段失败只记 event/error,绝不抛到 JS。
        """
        events, errors, synced = [], [], 0
        ap = self._autopilot_cfg()
        if not ap['enabled']:
            # Remote automation remains fail-closed.  Report close-out is an
            # independent, local-only stage: imported completed results should
            # still receive their report when the user has left the global
            # cluster monitor disabled.  Do not load profiles/secrets/campaigns
            # on this path.
            if ap['report']:
                try:
                    self._tick_reports(events, errors)
                except Exception:                         # noqa: BLE001 isolated stage
                    errors.append('报告自动化失败')
            return {'ok': True, 'events': events, 'errors': errors, 'synced': 0,
                    'last_sync': time.strftime('%Y-%m-%d %H:%M:%S')}
        try:
            profiles = self._profiles.load_profiles()
        except Exception:                                 # noqa: BLE001 public-safe error
            profiles = {}
            errors.append('读取集群配置失败')
        # 项目仍声明托管、但配置已删除时必须明确报警；静默忽略会让用户误以为
        # 任务仍在监控。逐项目隔离，坏项目不能掩盖其它服务器。
        try:
            for registered_index, project_path in enumerate(
                    self._adsorption.list_projects(), start=1):
                try:
                    project = self._load_project_for_path(project_path)
                    if not (project or {}).get('autopilot_managed'):
                        continue
                    profile_name = str(((((project or {}).get('launch') or {})
                                        .get('resources') or {}).get('profile') or '')).strip()
                    if profile_name and profile_name not in profiles:
                        project_ref = self._workspace_project_id(
                            project_path, project)
                        errors.append(
                            f'托管项目「{project_ref}」引用的'
                            f'服务器「{profile_name}」已不存在；请恢复该配置或停止托管')
                except Exception:                         # noqa: BLE001 isolated project
                    errors.append(
                        '托管项目读取失败'
                        f'(registered-project-{registered_index})')
        except Exception:                                 # noqa: BLE001 public-safe error
            errors.append('托管项目注册表读取失败')
        runnable = []
        for name, prof in profiles.items():
            try:
                if getattr(prof, 'auth', 'key') == 'password':
                    pw = self._secrets.get_password(name)
                    if not pw:
                        events.append({'kind': 'skip', 'cluster': name,
                                       'text': f'集群「{name}」无保存凭据,跳过本轮同步'})
                        continue
                else:
                    pw = None
                runnable.append((name, prof, pw))
            except Exception:                             # noqa: BLE001 isolated credential
                errors.append(f'集群「{name}」读取凭据失败')

        def _run_cluster(name, profile, password):
            cluster_events, cluster_errors = [], []
            try:
                did_sync = bool(self._tick_cluster(
                    name, profile, password, ap, cluster_events, cluster_errors))
            except Exception:                             # noqa: BLE001 isolated cluster
                did_sync = False
                cluster_errors.append(f'集群「{name}」同步失败')
            return did_sync, cluster_events, cluster_errors

        completed = {}
        if runnable:
            with ThreadPoolExecutor(
                    max_workers=min(8, len(runnable)),
                    thread_name_prefix='vcs-pipeline') as pool:
                futures = {
                    pool.submit(_run_cluster, name, prof, pw): name
                    for name, prof, pw in runnable
                }
                for future in as_completed(futures):
                    completed[futures[future]] = future.result()
        # Preserve profile order in the user-visible event log even though the
        # network work above runs concurrently.
        for name, _prof, _pw in runnable:
            did_sync, cluster_events, cluster_errors = completed[name]
            synced += int(did_sync)
            events.extend(cluster_events)
            errors.extend(cluster_errors)
        # campaign 派生是独立能力；一站式吸附能启用续算/拉回不能顺带推进别的批次。
        if ap['campaigns']:
            try:
                self._tick_campaigns(events, errors)
            except Exception:                             # noqa: BLE001 isolated stage
                errors.append('批次全链推进失败')
        if ap['report']:
            try:
                self._tick_reports(events, errors)
            except Exception:                             # noqa: BLE001 isolated stage
                errors.append('报告自动化失败')
        return {'ok': True, 'events': events, 'errors': errors, 'synced': synced,
                'last_sync': time.strftime('%Y-%m-%d %H:%M:%S')}
