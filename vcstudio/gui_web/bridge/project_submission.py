"""按成员角色为项目配置资源并提交。"""
from __future__ import annotations

import copy
import os
import re
import time

from vcstudio.cluster import job_journal
from vcstudio.cluster.execution_plan import public_attempt_id
from vcstudio.cluster.job_operations import (
    JobOperationBusy, _canonical_job_dir, job_operation, project_submission_operation,
)

from .job_states import _ACTIVE_STATES

# MPI/调度器中“进程数/核数”的常见写法。既用于自动轨的 vasp_cmd，也用于
# 模板轨渲染后的最终脚本；覆盖无空格、等号和长参数三种常见形式。
_CORE_COUNT_RE = re.compile(
    r'(?<![\w-])(?:--?np|-n|--ntasks(?:-per-node)?|ppn|ncpus|mpiprocs)'
    r'(?:\s*=\s*|\s+)?(\d+)\b')
_CORE_PLACEHOLDER_RE = re.compile(
    r'(?<![\w-])(?:--?np|-n|--ntasks(?:-per-node)?|ppn|ncpus|mpiprocs)'
    r'(?:\s*=\s*|\s+)?\{(?:cores|ppn)\}')
_NODE_COUNT_RE = re.compile(
    r'(?<![\w-])(?:--nodes|-N|nodes)(?:\s*=\s*|\s+)(\d+)\b')
_WALLTIME_RE = re.compile(
    r'(?<![\w-])(?:--time|-t|walltime)(?:\s*=\s*|\s+)'
    r'((?:\d+-)?\d{1,4}(?::[0-5]\d){0,2})\b'
    r'|#BSUB\s+-W\s+((?:\d+-)?\d{1,4}(?::[0-5]\d){0,2})\b')
_WALLTIME_PLACEHOLDER_RE = re.compile(
    r'(?<![\w-])(?:--time|-t|walltime)(?:\s*=\s*|\s+)\{walltime\}'
    r'|#BSUB\s+-W\s+\{walltime\}')


def _parallel_counts(text) -> list[int]:
    """提取命令/脚本中可确认的 MPI 或调度器核数。"""
    return [int(match.group(1)) for match in _CORE_COUNT_RE.finditer(str(text or ''))]


def _walltimes(text) -> list[str]:
    """提取 Slurm/PBS/LSF 常见墙时指令中的值。"""
    values = []
    for match in _WALLTIME_RE.finditer(str(text or '')):
        values.append(match.group(1) or match.group(2))
    return values


def _empty_result():
    return {'ok': False, 'results': [], 'submitted': [], 'skipped': [],
            'resources': {}, 'needs_trust': False, 'automation_enabled': False,
            'busy': False, 'requires_manual_recovery': False, 'recovery_details': []}


def _project_root(path, project):
    """The registry locator owns the lock and save destination, including directory aliases."""
    path = os.path.realpath(os.path.abspath(path))
    root = path if os.path.isdir(path) else os.path.dirname(path)
    declared = project.get('root')
    if declared:
        if os.path.exists(path) and _canonical_job_dir(declared) != _canonical_job_dir(root):
            raise ValueError('项目根目录与登记位置不一致，请刷新后重新确认')
        # Some in-memory project providers have no project.yaml on disk.
        if not os.path.exists(path):
            root = os.path.realpath(os.path.abspath(declared))
    return root


def _management_binding(project):
    """Only reject edits to identity, membership or launch authority during submission."""
    return copy.deepcopy((
        project.get('project_uuid'), (project.get('preparation') or {}).get('project_uuid'),
        project.get('root'), project.get('members'), project.get('species_ref_jobs'),
        project.get('launch'), project.get('autopilot_managed')))


def _member_manifest(provider, directory):
    """Read durable submission evidence before deciding an active member can be skipped."""
    if not os.path.isdir(directory):
        return provider.load_manifest(directory)
    with job_operation(directory, '核对项目提交记录'):
        manifest = provider.load_manifest(directory)
        recovery = job_journal._read_submission_recovery(directory)
        if recovery:
            # A committed manifest may have survived final journal cleanup.
            # Reconcile using the original key without issuing any scheduler call.
            job_journal._reconcile_submission_recovery(
                directory, manifest, recovery.get('idempotency_key') or '')
        return manifest


class ProjectSubmission:
    """按成员角色为项目配置资源并提交。"""
    def submit_project_with_resources(self, project_id, profile_name, cores,
                                      walltime, password=None, trust_new=False,
                                      idempotency_key=None):
        """Submit one registered project selected by opaque identity."""
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(**_empty_result())
        # Do not hold the API-wide identity lock across a network operation.
        # Rebind this record under the per-project lock and again before each save.
        result = self._submit_project_with_resources_for_path(
            record['path'], profile_name, cores, walltime, password=password,
            trust_new=trust_new, idempotency_key=idempotency_key, record=record)
        return self._project_public_result(result)

    def _submit_project_with_resources_for_path(
            self, project_path, profile_name, cores,
            walltime, password=None, trust_new=False, idempotency_key=None, *, record=None):
        """按本次选择的核数/墙时提交项目，不改集群 profile 的持久配置。"""
        try:
            project_path = str(project_path or '').strip()
            initial = record['project'] if record else self._load_project_for_path(project_path)
            if initial is None:
                raise ValueError('项目不存在或 project.yaml 无法读取')
            root = _project_root(project_path, initial)

            def reload_project():
                current = (self._rebind_project_record(record) if record
                           else self._load_project_for_path(project_path))
                if (not current or _canonical_job_dir(_project_root(project_path, current))
                        != _canonical_job_dir(root)):
                    raise ValueError('项目目录已变化，请刷新后重新确认')
                return current

            with project_submission_operation(root):
                return self._submit_project_locked(
                    root, reload_project, profile_name, cores, walltime, password,
                    trust_new, idempotency_key,
                    verify_write=record is not None or os.path.exists(project_path))
        except JobOperationBusy as exc:
            return {**_empty_result(), 'busy': True, 'code': 'project_busy', 'error': str(exc)}
        except Exception as exc:  # noqa: BLE001 public identity/lock failure
            if str(exc) == self._identity_mismatch_message():
                return self._project_identity_mismatch(**_empty_result())
            return {**_empty_result(), 'error': str(exc)}

    def _submit_project_locked(self, root, reload_project, profile_name, cores, walltime,
                               password, trust_new, idempotency_key, *, verify_write):
        base = _empty_result()
        try:
            project = reload_project()
            binding = _management_binding(project)
            try:
                if isinstance(cores, bool) or not str(cores).strip().isdecimal():
                    raise ValueError
                ncores = int(cores)
            except (TypeError, ValueError) as e:
                raise ValueError('核数必须是正整数') from e
            if ncores <= 0:
                raise ValueError('核数必须是正整数')
            wall = str(walltime or '').strip()
            if not re.fullmatch(r'\d{1,4}:[0-5]\d:[0-5]\d', wall):
                raise ValueError('墙时格式应为 HH:MM:SS，例如 48:00:00')
            hours, minutes, seconds = (int(value) for value in wall.split(':'))
            if hours * 3600 + minutes * 60 + seconds <= 0:
                raise ValueError('墙时必须大于 00:00:00')
            prof, pw, resolve_error = self._resolve(str(profile_name or '').strip(), password)
            if resolve_error:
                return {**base, 'error': resolve_error.get('error')}
            launch_profile = copy.copy(prof)
            launch_profile.nodes = 1
            launch_profile.ppn = ncores
            launch_profile.walltime = wall
            resources = {'profile': prof.name, 'nodes': 1, 'cores': ncores,
                         'ppn': ncores, 'walltime': wall}
            if hasattr(self._sub(), 'profile_binding'):
                resources['profile_binding'] = self._sub().profile_binding(prof)
            mode = str(getattr(prof, 'script_mode', 'auto') or 'auto')
            raw_commands = getattr(prof, 'engine_commands', {}) or {}
            commands = ({str(key).strip().lower(): str(value or '').strip()
                         for key, value in raw_commands.items()}
                        if isinstance(raw_commands, dict) else {})
            mapped_vasp = str(commands.get('vasp') or '').strip()
            command = mapped_vasp or str(getattr(prof, 'vasp_cmd', '') or '')
            if mode == 'auto':
                rendered_command = command.replace('{cores}', str(ncores)).replace(
                    '{ppn}', str(ncores))
                literal_counts = _parallel_counts(rendered_command)
                if literal_counts and any(value != ncores for value in literal_counts):
                    raise ValueError(
                        f'服务器 vasp_cmd 中的 MPI/任务核数 {literal_counts} 与本次选择 '
                        f'{ncores} 核不一致；请改为 {{cores}} 占位符或删除冲突硬编码')
                if mapped_vasp:
                    # copy.copy 不会复制 dict；新建一份，避免“本次核数”
                    # 反向修改已保存的 profile。
                    launch_profile.engine_commands = {
                        **commands, 'vasp': rendered_command}
                else:
                    launch_profile.vasp_cmd = rendered_command
            elif mode == 'template':
                template_path = str(getattr(prof, 'template_path', '') or '')
                if not template_path or not os.path.isfile(template_path):
                    raise ValueError('模板模式但模板文件不存在；请重新选择提交脚本')
                with open(template_path, 'r', encoding='utf-8', errors='replace') as handle:
                    template_text = handle.read()
                if not _CORE_PLACEHOLDER_RE.search(template_text):
                    raise ValueError(
                        '提交模板必须在有效的 MPI/调度器核数参数中使用 '
                        '{cores} 或 {ppn} 占位符')
                if not _WALLTIME_PLACEHOLDER_RE.search(template_text):
                    raise ValueError(
                        '提交模板必须在有效的调度器墙时参数中使用 {walltime} 占位符')
                rendered_template = (template_text
                                     .replace('{cores}', str(ncores))
                                     .replace('{ppn}', str(ncores))
                                     .replace('{nodes}', '1')
                                     .replace('{walltime}', wall))
                template_counts = _parallel_counts(rendered_template)
                if not template_counts or any(value != ncores for value in template_counts):
                    raise ValueError(
                        f'提交模板渲染后的 MPI/任务核数 {template_counts} 与本次选择 '
                        f'{ncores} 核冲突；请删除模板中的硬编码资源')
                node_counts = [int(match.group(1))
                               for match in _NODE_COUNT_RE.finditer(rendered_template)]
                if node_counts and any(value != 1 for value in node_counts):
                    raise ValueError(
                        f'提交模板硬编码节点数 {node_counts}，与一站式提交的 1 节点冲突')
                template_walltimes = _walltimes(rendered_template)
                if (not template_walltimes
                        or any(value != wall for value in template_walltimes)):
                    raise ValueError(
                        f'提交模板渲染后的墙时 {template_walltimes} 与本次选择 {wall} 冲突；'
                        '请删除模板中的硬编码墙时')
            else:
                raise ValueError(f'未知提交脚本模式：{mode!r}')

            # 与状态监控/报告共用同一成员枚举：除 clean/gas/config 外，导入项目的
            # species_ref_jobs/molecules 中若仍是 CREATED，也必须能在这一站提交。
            # 已完成的分子参考会在下面按 DONE 安全跳过。
            job_dirs = list(dict.fromkeys(
                str(d) for d in self._project_member_dirs(project) if d))
            previous_launch = dict(project.get('launch') or {})
            previous_resources = dict(previous_launch.get('resources') or {})
            previous_profile = str(previous_resources.get('profile') or '').strip()
            previous_binding = previous_resources.get('profile_binding') or {}
            current_binding = resources.get('profile_binding') or {}
            previous_submitted = list(previous_launch.get('submitted_job_dirs') or [])
            if previous_submitted and previous_profile and previous_profile != prof.name:
                raise ValueError(
                    f'该项目已有 {len(previous_submitted)} 个作业由服务器'
                    f'「{previous_profile}」自动托管，不能改用「{prof.name}」覆盖项目'
                    '级服务器绑定。请继续使用原服务器，或新建项目。')
            if (previous_submitted and previous_binding
                    and previous_binding.get('fingerprint')
                    != current_binding.get('fingerprint')):
                raise ValueError(
                    f'服务器「{prof.name}」的连接端点已与项目首次提交时不同；'
                    '为防止同名配置接管旧任务，已阻止本次提交。请恢复原配置或新建项目。')

            if not job_dirs:
                raise ValueError('项目没有可核对的成员作业，未提交')
            positions = {directory: index for index, directory in enumerate(job_dirs)}
            eligible, skipped, reconciled = [], [], []
            recoveries, problems, identities = base['recovery_details'], [], {}
            base.update(skipped=skipped, resources=resources)
            for job_dir in job_dirs:
                try:
                    manifest = _member_manifest(self._manifest, job_dir)
                    state = (manifest or {}).get('state')
                    job_id = (manifest or {}).get('scheduler_job_id')
                    if state == 'UPLOADED' and not job_id:
                        raise job_journal.UnknownRemoteSubmission(
                            '作业已上传但没有调度器回执，请人工核对',
                            recovery_status='missing_scheduler_job_id')
                except job_journal.UnknownRemoteSubmission as exc:
                    recoveries.append({
                        'index': positions[job_dir], 'code': exc.code, 'action': 'submit',
                        'recovery_status': exc.recovery_status, 'scheduler_job_id': exc.scheduler_job_id})
                    base['results'].append({'dir': job_dir, 'ok': False, 'message': str(exc)})
                    base['requires_manual_recovery'] = True
                    continue
                if manifest is None:
                    skipped.append({'dir': job_dir, 'reason': '缺少可读 job.yaml'})
                    problems.append(f'{self._base(job_dir)} 缺少可读 job.yaml')
                elif state == 'DONE':
                    # 已收敛分子参考是只读依赖，可跨服务器复用；它既不应进入本项目
                    # 的提交白名单，也不应因保留了原服务器 job_id 而被误判为串服。
                    skipped.append({'dir': job_dir, 'reason': '当前状态 DONE 不重复提交'})
                elif job_id:
                    bound_profile = str(manifest.get('cluster') or '').strip()
                    if bound_profile and bound_profile != prof.name:
                        raise ValueError(
                            f'项目成员 {self._base(job_dir)} 已绑定服务器'
                            f'「{bound_profile}」(作业号 {job_id})，不能改投'
                            f'「{prof.name}」。同一项目当前只允许一台服务器'
                            '自动托管。')
                    if bound_profile == prof.name:
                        if hasattr(self._sub(), 'assert_profile_binding'):
                            self._sub().assert_profile_binding(
                                prof, job_dir, '项目继续托管', manifest=manifest)
                        reconciled.append(job_dir)
                        identities[job_dir] = (str(job_id), public_attempt_id(manifest))
                    skipped.append({'dir': job_dir, 'reason': f'已有作业号 {job_id}'})
                elif state in _ACTIVE_STATES:
                    skipped.append({'dir': job_dir, 'reason': f'当前状态 {state} 不重复提交'})
                else:
                    eligible.append(job_dir)

            managed_before = list(dict.fromkeys(previous_submitted + reconciled))
            repair_needed = bool(
                managed_before
                and (previous_launch.get('automation_pending')
                     or not project.get('autopilot_managed')
                     or previous_profile != prof.name
                     or any(d not in previous_submitted for d in reconciled)))

            accepted = []
            if eligible:
                self._bind_reuse_execution_environment(eligible, prof)
                guarded = self._reuse_submission_guard(eligible)
                if guarded is not None:
                    return {**base, 'code': guarded.get('code'),
                            'blocked_job_ids': guarded.get('blocked_job_ids') or [],
                            'reuse_advisory': guarded.get('advisory'),
                            'error': guarded.get('error')}
                response = self._run_job_operation_once(
                    idempotency_key, action=f'project-submit:{ncores}:{wall}', profile=prof.name,
                    dirs=eligible, binding={'root': _canonical_job_dir(root),
                                            'profile': current_binding.get('fingerprint')},
                    invoke=lambda: self._submit_batch_with_idempotency(
                        self._bo().submit_batch, launch_profile, pw, eligible,
                        trust_new, idempotency_key))
                if response.get('needs_trust'):
                    return {**base, 'needs_trust': True, **self._host_key_evidence(response),
                            'error': response.get('message') or '需要确认服务器指纹'}
                accepted = self._merge_project_receipts(
                    base, response, eligible, positions, problems, identities)

            managed = list(dict.fromkeys(managed_before + accepted))
            wrote_management = False
            if accepted or repair_needed:
                try:
                    self._persist_project_management(
                        root, reload_project, binding, resources, managed, prof, pw, verify_write,
                        identities)
                    wrote_management = True
                except Exception as exc:  # 避免把远端成功回执随本地写回失败一起丢弃。
                    problems.append(str(exc))
                    base['requires_manual_recovery'] = True
                    for directory in accepted or reconciled:
                        job_id = identities.get(directory, ('', ''))[0]
                        recoveries.append({
                            'index': positions[directory], 'code': 'project_management_pending',
                            'action': 'submit', 'recovery_status': 'management_pending',
                            'scheduler_job_id': job_id})
            if base.get('requires_manual_recovery'):
                problems.append('部分提交回执或托管设置待核对，请人工核对调度器及项目记录，勿重复提交')
            if recoveries:
                base['recovery_details'] = sorted(
                    self._job_recovery_details(base), key=lambda row: row['index'])
                base['recovery_count'] = len(base['recovery_details'])
                base['code'] = recoveries[0].get('code') or 'unknown_remote_submission'
            base['results'].sort(key=lambda row: positions[row['dir']])
            base['skipped'].sort(key=lambda row: positions[row['dir']])
            return {**base, 'ok': not problems, 'automation_enabled': wrote_management and not problems,
                    'error': '；'.join(problems) or None}
        except JobOperationBusy as exc:
            return {**base, 'busy': True, 'code': exc.code, 'error': str(exc)}
        except Exception as exc:  # noqa: BLE001
            if str(exc) == self._identity_mismatch_message():
                base['error_code'] = 'identity_mismatch'
            return {**base, 'error': self._workspace_public_text(exc)}

    def _merge_project_receipts(self, result, response, eligible, positions, problems, identities):
        """Match exactly one receipt per directory and map indices back to the project."""
        rows = response.get('results') or []
        expected = set(eligible)
        confirmed = {}
        accepted, replayed = [], set()
        mismatch = not isinstance(rows, (list, tuple))
        for row in rows if not mismatch else ():
            if (not isinstance(row, (tuple, list)) or len(row) != 3
                    or not isinstance(row[0], str) or row[0] not in expected
                    or not isinstance(row[1], bool)):
                mismatch = True
                continue
            job_dir, success, message = row
            if job_dir in confirmed:
                mismatch = True
                confirmed[job_dir] = None
                continue
            confirmed[job_dir] = {'dir': job_dir, 'ok': success, 'message': str(message)}
        details = self._job_recovery_details(response)
        for detail in details:
            if detail['index'] >= len(eligible):
                mismatch = True
                continue
            directory = eligible[detail['index']]
            detail['index'] = positions[directory]
            result['recovery_details'].append(detail)
            if confirmed.get(directory):
                confirmed[directory]['ok'] = False
        for item in response.get('submission_receipts') or ():
            if (not isinstance(item, dict) or type(item.get('index')) is not int
                    or not 0 <= item['index'] < len(eligible)):
                mismatch = True
                continue
            directory = eligible[item['index']]
            if not (confirmed.get(directory) or {}).get('ok') or directory in identities:
                mismatch = True
                continue
            identities[directory] = (item.get('scheduler_job_id'), item.get('attempt_id'))
            if item.get('replayed'):
                replayed.add(directory)
        for directory in eligible:
            receipt = confirmed.get(directory)
            if receipt is None:
                mismatch = True
                result['recovery_details'].append({
                    'index': positions[directory], 'action': 'submit',
                    'code': 'unknown_remote_submission', 'recovery_status': 'missing_receipt',
                    'scheduler_job_id': ''})
                continue
            if receipt['ok']:
                accepted.append(directory)
                if directory in replayed or response.get('replayed') is True:
                    result['skipped'].append({
                        'dir': directory, 'reason': receipt['message'], 'replayed': True})
                    continue
                result['submitted'].append(directory)
            result['results'].append(receipt)
        if mismatch or details or response.get('requires_manual_recovery'):
            result['requires_manual_recovery'] = True
        result['busy'] = bool(response.get('busy'))
        if response.get('error'):
            problems.append(str(response['error']))
        failed = len(eligible) - len(accepted)
        if failed:
            problems.append(f'{failed} 个作业提交未确认，请查看逐项结果')
        elif response.get('ok') is False or response.get('busy'):
            problems.append('提交未完成，请核对调度器和作业台账')
        return accepted

    def _persist_project_management(self, root, reload_project, binding, resources,
                                    managed, prof, pw, verify_write, identities):
        """Persist the accepted jobs first. A later failure leaves a repairable launch."""
        def save(expected, launch, *, enabled):
            for directory, (job_id, attempt_id) in identities.items():
                current = _member_manifest(self._manifest, directory) or {}
                if (not job_id or not attempt_id
                        or str(current.get('scheduler_job_id') or '') != job_id
                        or public_attempt_id(current) != attempt_id):
                    raise ValueError('作业代次已变化，未覆盖项目托管记录，请人工核对')
                if hasattr(self._sub(), 'assert_profile_binding'):
                    self._sub().assert_profile_binding(
                        prof, directory, '项目托管写回', manifest=current)
            latest = reload_project()
            if _management_binding(latest) != expected:
                raise ValueError('项目成员、身份或托管绑定已变化，未覆盖现有项目记录')
            updated = {**latest, 'launch': launch, 'autopilot_managed': enabled}
            if self._adsorption.save_project(root, updated) is False:
                raise OSError('写入项目白名单失败')
            if verify_write:
                if _management_binding(reload_project()) != _management_binding(updated):
                    raise OSError('项目托管白名单写入后回读不一致')
            else:
                # Legacy in-memory providers can return a live project object.
                latest.update(updated)
            return _management_binding(updated)

        latest = reload_project()
        launch = {**(latest.get('launch') or {}), 'resources': resources,
                  'submitted_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
                  'submitted_job_dirs': managed, 'automation_pending': True}
        try:
            pending = save(binding, launch, enabled=bool(latest.get('autopilot_managed')))
        except Exception as exc:
            raise RuntimeError(f'提交成功但 launch 资源写回失败：{exc}') from exc
        if getattr(prof, 'auth', 'key') == 'password':
            try:
                self._save_password_verified(prof.name, pw)
            except Exception as exc:
                raise RuntimeError(f'提交成功但密码未能保存到系统凭据库：{exc}') from exc
        switches = dict(autopilot=True, autopilot_continue=True,
                        autopilot_fetch=True, autopilot_report=True)
        try:
            if self._config.set_ui_state(**switches) is False:
                raise OSError('无法启用自动托管')
            if hasattr(self._config, 'get_ui_state'):
                stored = self._config.get_ui_state()
                if any(stored.get(key) is not True for key in switches):
                    raise OSError('自动托管开关写入后回读不一致')
            complete = dict(launch)
            complete.pop('automation_pending')
            save(pending, complete, enabled=True)
            if self._pipeline_supervisor is not None:
                self._pipeline_supervisor.reconfigure()
                self._pipeline_supervisor.wake()
        except Exception as exc:
            raise RuntimeError(f'任务已提交，但自动托管设置保存失败：{exc}') from exc
