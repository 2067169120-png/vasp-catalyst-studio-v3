"""作业操作的幂等调度、状态刷新和认领。"""
from __future__ import annotations

import copy
import hashlib
import inspect
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed


class JobActions:
    """作业操作的幂等调度、状态刷新和认领。"""
    # ── 任务:远程动作(一律先 _resolve 再委托 batch_ops 同名函数) ─────────
    def _delegate(self, name, password, fn):
        """五个远程方法的公共壳:解析集群+密码 → 委托 batch_ops;任何异常兜成 error dict。

        _resolve 内部会读 load_profiles()/keyring,配置损坏或后端报错也须在此兜住,
        绝不穿透到 JS。
        """
        try:
            prof, pw, err = self._resolve(name, password)
            if err:
                return err
            return fn(prof, pw)
        except Exception as e:                            # noqa: BLE001 异常绝不穿透到 JS
            return {'error': str(e)}

    @staticmethod
    def _job_operation_fingerprint(action, profile, dirs, binding=None):
        payload = {
            'action': str(action or ''),
            'profile': str(profile or ''),
            'dirs': sorted({str(item) for item in (dirs or [])}),
            'binding': copy.deepcopy(binding) if binding else None,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
        return hashlib.sha256(raw).hexdigest()

    def _cancel_selection(self, selection, cancel):
        """Check browser confirmations before consulting the in-process receipt cache."""
        from vcstudio.cluster.execution_plan import public_attempt_id
        from vcstudio.cluster.job_operations import _canonical_job_dir

        if not isinstance(selection, (list, tuple)) or not selection:
            raise ValueError('未选择要取消的作业')
        confirmed = isinstance(selection[0], dict)
        paths, seen, targets = [], set(), {}
        if confirmed:
            try:
                parameter = inspect.signature(cancel).parameters.get('expected_targets')
            except (TypeError, ValueError):
                parameter = None
            if parameter is None or parameter.kind not in (
                    inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
                raise ValueError('取消适配器不支持作业代次核对，已阻止本次操作')
        for item in selection:
            if confirmed:
                if not isinstance(item, dict) or set(item) != {'dir', 'job_id', 'attempt_id'}:
                    raise ValueError('取消目标必须完整提供目录、作业号和代次，不能混用旧格式')
                path = item['dir']
            else:
                path = item
            if not isinstance(path, str) or not path.strip():
                raise ValueError('取消目标必须是有效的目录，不能混用两种格式')
            key = _canonical_job_dir(path)
            if key in seen:
                raise ValueError('取消目标包含重复的作业目录，请重新选择')
            seen.add(key)
            paths.append(path)
            if not confirmed:
                continue
            job_id, attempt_id = item['job_id'], item['attempt_id']
            if (not isinstance(job_id, str) or not self._sub().valid_scheduler_job_id(job_id)
                    or not isinstance(attempt_id, str)
                    or not re.fullmatch(r'[0-9a-f]{64}', attempt_id)):
                raise ValueError('取消目标缺少有效的作业号或代次')
            manifest = self._manifest.load_manifest(path) or {}
            if (str(manifest.get('scheduler_job_id') or '') != job_id
                    or public_attempt_id(manifest) != attempt_id):
                raise ValueError('取消目标的作业代次已变化，请刷新后重新确认')
            if manifest.get('state') not in ('SUBMITTED', 'QUEUED', 'RUNNING'):
                raise ValueError('只能取消已提交、排队或运行中的活动作业，请刷新后重新确认')
            targets[path] = (job_id, attempt_id)
        if confirmed and len({job_id for job_id, _ in targets.values()}) != len(paths):
            raise ValueError('取消目标包含重复的调度器作业号，请刷新后重新选择')
        return paths, targets or None

    @staticmethod
    def _job_batch_with_idempotency(function, *args, idempotency_key=None,
                                    required_kwargs=(), **kwargs):
        """Pass supported optional batch keywords without retrying a mutation.

        Production adapters accept the durable operation id and, for manual
        continuation, a server-owned round-limit override.  Older extensions
        and lightweight tests may expose the historical positional signature;
        unsupported optional keywords are filtered before the single call.
        """
        try:
            parameters = inspect.signature(function).parameters
        except (TypeError, ValueError):
            parameters = {}
        supports_kwargs = any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values())
        missing = [
            name for name in required_kwargs
            if not supports_kwargs and name not in parameters
        ]
        if missing:
            return {
                'ok': False,
                'code': 'incompatible_continuation_adapter',
                'results': [],
                'error': (
                    'Continuation adapter does not support the required '
                    'server-owned repair bindings.'),
            }
        call_kwargs = {
            name: value for name, value in kwargs.items()
            if supports_kwargs or name in parameters
        }
        supports_key = supports_kwargs or 'idempotency_key' in parameters
        if supports_key:
            call_kwargs['idempotency_key'] = idempotency_key
        return function(*args, **call_kwargs)

    @classmethod
    def _submit_batch_with_idempotency(cls, submit_batch, profile, password, dirs,
                                       trust_new, idempotency_key):
        """Pass the durable operation id while retaining old injected adapters.

        Production ``batch_ops.submit_batch`` accepts the keyword.  Some
        extensions and lightweight tests still expose the historical four-
        argument callable, so signature inspection avoids a retry-on-TypeError
        pattern that could itself duplicate a remote mutation.
        """
        return cls._job_batch_with_idempotency(
            submit_batch, profile, password, list(dirs), trust_new,
            idempotency_key=idempotency_key)

    def _run_job_operation_once(self, idempotency_key, *, action, profile, dirs, invoke,
                                binding=None):
        """Run one mutating remote batch exactly once per client operation key.

        Password discovery and host-key confirmation deliberately happen before this seam.  Their
        provisional replies must remain retryable with the same key; only an invocation that reaches
        the mutating batch implementation is reserved and cached.  The cache is process-local because
        the job manifests remain the durable source of state across restarts.
        """
        key = str(idempotency_key or '').strip()
        if not key:
            return invoke()
        if len(key) > 128 or not re.fullmatch(r'[A-Za-z0-9_.:-]{12,128}', key):
            return {'ok': False, 'busy': False, 'duplicate': False,
                    'error': '无效的作业操作请求标识'}
        fingerprint = self._job_operation_fingerprint(action, profile, dirs, binding)
        now = time.monotonic()
        with self._job_operation_lock:
            # 有界缓存避免长期开机时无限增长；正在执行的记录绝不逐出。
            expired = [item for item, record in self._job_operations.items()
                       if record.get('state') == 'complete'
                       and now - float(record.get('finished_at') or now) > 3600]
            for item in expired:
                self._job_operations.pop(item, None)
            if len(self._job_operations) > 256:
                complete = sorted(
                    ((item, record) for item, record in self._job_operations.items()
                     if record.get('state') == 'complete'),
                    key=lambda pair: float(pair[1].get('finished_at') or 0))
                for item, _record in complete[:len(self._job_operations) - 256]:
                    self._job_operations.pop(item, None)

            previous = self._job_operations.get(key)
            if previous:
                if previous.get('fingerprint') != fingerprint:
                    return {'ok': False, 'busy': False, 'duplicate': True,
                            'idempotency_key': key,
                            'error': '同一作业操作请求标识不能用于不同的目标'}
                if previous.get('state') == 'running':
                    return {'ok': False, 'busy': True, 'duplicate': True,
                            'idempotency_key': key,
                            'error': '相同作业操作正在执行，请等待当前请求完成'}
                replay = copy.deepcopy(previous.get('result') or {})
                replay['idempotency_key'] = key
                replay['duplicate'] = True
                replay['replayed'] = True
                return replay
            self._job_operations[key] = {
                'state': 'running', 'fingerprint': fingerprint, 'started_at': now,
            }

        try:
            result = invoke()
            if not isinstance(result, dict):
                result = {'ok': False, 'error': '作业操作返回格式无效'}
        except Exception as exc:                          # noqa: BLE001 public bridge must not raise
            result = {'ok': False, 'error': str(exc)}

        provisional = self._job_operation_retryable(result, len(dirs or ()))
        with self._job_operation_lock:
            if provisional:
                self._job_operations.pop(key, None)
            else:
                stored = copy.deepcopy(result)
                stored['idempotency_key'] = key
                stored['duplicate'] = False
                stored['replayed'] = False
                self._job_operations[key] = {
                    'state': 'complete', 'fingerprint': fingerprint,
                    'finished_at': time.monotonic(), 'result': stored,
                }
                result = stored
        return result

    @staticmethod
    def _job_operation_retryable(result, size):
        """只有整批尚未执行时允许同键再进入，混合结果必须重放已收到的回执。"""
        if result.get('requires_manual_recovery') or result.get('recovery_details'):
            return False
        if result.get('cancelled') or any(
                isinstance(row, (list, tuple)) and len(row) >= 2 and row[1] is True
                for row in result.get('results') or []):
            return False
        if result.get('needs_trust') or result.get('error') == 'NEED_PASSWORD':
            return True
        # 兼容旧适配器在未发起任何执行前返回的整批 busy。
        return bool(result.get('busy')) and result.get('busy_count', size) == size

    @staticmethod
    def _job_recovery_details(result):
        """恢复信息只允许输入序号、动作、状态和调度器标识进入 Web 响应。"""
        details = []
        for row in result.get('recovery_details') or []:
            if not isinstance(row, dict) or type(row.get('index')) is not int or row['index'] < 0:
                continue
            entry = {'index': row['index']}
            for key in ('code', 'action', 'recovery_status', 'scheduler_job_id'):
                value = str(row.get(key) or '')
                if re.fullmatch(r'[a-zA-Z0-9_.:\[\]-]{0,128}', value):
                    entry[key] = value
            details.append(entry)
        return details

    @staticmethod
    def _host_key_evidence(value):
        """从连接异常/结果对象或 dict 透传可核对的 SSH 主机证据。"""
        def _get(key):
            if isinstance(value, dict):
                return value.get(key, '')
            return getattr(value, key, '')
        return {key: str(_get(key) or '')
                for key in ('fingerprint', 'algorithm', 'host')}

    def submit_jobs(self, dirs, name, password, trust_new=False, idempotency_key=None):
        def submit(prof, pw):
            try:
                self._bind_reuse_execution_environment(dirs, prof)
                guarded = self._reuse_submission_guard(dirs)
            except Exception as exc:                     # noqa: BLE001 public seam
                return {'ok': False, 'error': self._workspace_public_text(exc)}
            if guarded is not None:
                return guarded
            return self._run_job_operation_once(
                idempotency_key, action='submit', profile=prof.name,
                dirs=dirs, invoke=lambda: self._submit_batch_with_idempotency(
                    self._bo().submit_batch, prof, pw, dirs, trust_new,
                    idempotency_key))

        return self._delegate(name, password, submit)

    def fetch_jobs(self, dirs, name, password, trust_new=False, files=None):
        def _fetch(prof, pw):
            if files is None:
                return self._bo().fetch_batch(prof, pw, list(dirs), trust_new)
            return self._bo().fetch_batch(prof, pw, list(dirs), trust_new, files)
        return self._delegate(name, password, _fetch)

    def continue_jobs(self, dirs, name, password, trust_new=False, idempotency_key=None,
                      expected_cas_by_job=None, expected_correction_by_job=None,
                      allow_round_limit_override=True):
        repair_bound = (expected_cas_by_job is not None
                        or expected_correction_by_job is not None)
        operation_binding = {
            'cas': expected_cas_by_job,
            'correction': expected_correction_by_job,
            'allow_round_limit_override': bool(allow_round_limit_override),
        }
        return self._delegate(name, password,
                              lambda prof, pw: self._run_job_operation_once(
                                  idempotency_key, action='continue', profile=prof.name,
                                  dirs=dirs, binding=operation_binding,
                                  invoke=lambda: self._job_batch_with_idempotency(
                                      self._bo().continue_batch,
                                      prof, pw, list(dirs), trust_new,
                                      idempotency_key=idempotency_key,
                                      required_kwargs=(
                                          ('expected_cas_by_job',
                                           'expected_correction_by_job',
                                           'allow_round_limit_override')
                                          if repair_bound else ()),
                                      allow_round_limit_override=(
                                          allow_round_limit_override),
                                      expected_cas_by_job=expected_cas_by_job,
                                      expected_correction_by_job=(
                                          expected_correction_by_job))))

    def refresh_status(self, name, password, trust_new=False):
        """Refresh one profile without racing the background supervisor."""
        if not self._pipeline_lock.acquire(blocking=False):
            return {
                'needs_trust': False, 'results': [], 'busy': True,
                'error': '后台自动托管正在同步，请等待本轮完成后再手动查询',
            }
        try:
            return self._refresh_status_once(name, password, trust_new)
        finally:
            self._pipeline_lock.release()

    def _refresh_status_once(self, name, password, trust_new=False):
        def _refresh(prof, pw):
            # 目标 dirs 逻辑照抄 jobs_tab._on_refresh_status:
            # 台账里该集群 + 有作业号 + 状态 SUBMITTED/QUEUED/RUNNING
            targets = [d for d, m in self._ledger.load_all()
                       if m and m.get('scheduler_job_id') and m.get('cluster') == prof.name
                       and m.get('state') in ('SUBMITTED', 'QUEUED', 'RUNNING')]
            if not targets:
                return {'needs_trust': False, 'results': []}
            return self._bo().refresh_batch(prof, pw, targets, trust_new)
        return self._delegate(name, password, _refresh)

    def refresh_all_status(self):
        """并行刷新所有服务器上的活跃作业；单台失败、缺密码或待确认指纹不拖累其它服务器。"""
        if not self._pipeline_lock.acquire(blocking=False):
            return {
                'ok': True, 'profiles': [], 'results': [], 'errors': [],
                'needs_trust': False, 'busy': True,
                'error': '后台自动托管正在同步，本次独立刷新已跳过',
            }
        try:
            return self._refresh_all_status_once()
        finally:
            self._pipeline_lock.release()

    def _refresh_all_status_once(self):
        try:
            profiles = self._profiles.load_profiles()
            active = set()
            for _d, manifest in self._ledger.load_all():
                if (manifest and manifest.get('scheduler_job_id')
                        and manifest.get('state') in ('SUBMITTED', 'QUEUED', 'RUNNING')
                        and manifest.get('cluster')):
                    active.add(str(manifest.get('cluster')))
            names = [name for name in profiles if name in active]
            missing_names = sorted(active.difference(profiles))
            if not names and not missing_names:
                return {'ok': True, 'profiles': [], 'results': [], 'errors': [],
                        'needs_trust': False, 'error': None}

            rows, errors, flattened = [], [], []
            if names:
                workers = min(8, len(names))
                with ThreadPoolExecutor(max_workers=workers,
                                        thread_name_prefix='vcs-refresh') as pool:
                    futures = {pool.submit(
                        self._refresh_status_once, name, None, False): name
                               for name in names}
                    for future in as_completed(futures):
                        name = futures[future]
                        try:
                            result = future.result() or {}
                        except Exception as exc:          # noqa: BLE001 单台隔离
                            result = {'error': str(exc)}
                        needs_trust = bool(result.get('needs_trust'))
                        # 缺主机信任时 batch 层没有普通 error；若仍标 ok，前端会把它
                        # 当成“该服务器无活跃作业”而静默吞掉安全提示。
                        error = result.get('error')
                        if needs_trust and not error:
                            error = 'HOST_KEY_CONFIRMATION_REQUIRED'
                        entry = {'name': name,
                                 'ok': not bool(error),
                                 'results': list(result.get('results') or []),
                                 'error': error,
                                 'needs_trust': needs_trust,
                                 **self._host_key_evidence(result)}
                        rows.append(entry)
                        for item in entry['results']:
                            flattened.append({'cluster': name, 'result': item})
                        if entry['error']:
                            errors.append(f'[{name}] {entry["error"]}')
            # 台账仍引用已删除的 profile 时必须显式暴露；否则这些活跃作业会永远
            # 消失在“全部服务器监控”之外，用户误以为没有任务。
            for name in missing_names:
                msg = '集群配置已删除或改名；请恢复同名配置后再监控该服务器上的作业'
                rows.append({'name': name, 'ok': False, 'results': [],
                             'error': msg, 'needs_trust': False,
                             'fingerprint': '', 'algorithm': '', 'host': ''})
                errors.append(f'[{name}] {msg}')
            order = names + missing_names
            rows.sort(key=lambda row: order.index(row['name']))
            return {'ok': not errors, 'profiles': rows, 'results': flattened,
                    'errors': errors,
                    'needs_trust': any(row['needs_trust'] for row in rows),
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'profiles': [], 'results': [], 'errors': [],
                    'needs_trust': False, 'error': str(e)}

    def queue_detail(self, name, password, trust_new=False):
        return self._delegate(name, password,
                              lambda prof, pw: self._bo().queue_detail(
                                  prof, pw, trust_new))

    def job_live_energy(self, job_dir, name=None, password=None, trust_new=False,
                        max_points=400):
        """运行中作业实时能量曲线:本地 OSZICAR 优先,无则经 SSH 读远端(manifest.remote_dir)。

        返回 {'ok','source'('local'|'remote'),'steps':[{'n','e0','de','scf'}],'natoms',
        'state','needs_trust','error'}。远端尚无 OSZICAR(排队中)/未提交 → 中文说明;
        需要密码 → error='NEED_PASSWORD'(前端弹框口径同其余集群操作)。绝不抛。
        """
        empty = {'ok': False, 'source': None, 'steps': [], 'natoms': None,
                 'state': None, 'needs_trust': False}
        try:
            d = (job_dir or '').strip()
            if not d or not os.path.isdir(d):
                return {**empty, 'error': '作业目录不存在'}
            m = self._manifest.load_manifest(d) or {}
            state = m.get('state')
            text, source = None, None
            local = os.path.join(d, 'OSZICAR')
            if os.path.isfile(local):
                with open(local, encoding='utf-8', errors='replace') as f:
                    text = f.read()
                source = 'local'
            else:
                rdir = (m.get('remote_dir') or '').strip()
                requested = str(name or '').strip()
                bound = str(m.get('cluster') or '').strip()
                if rdir and not bound:
                    return {**empty, 'state': state,
                            'error': ('该旧作业虽有远端目录，但未记录所属服务器。为防止从'
                                      '错误服务器读取同名路径，请先通过“认领外部作业”'
                                      '明确绑定服务器后再查看实时能量。')}
                if requested and bound and requested != bound:
                    return {**empty, 'state': state,
                            'error': (f'实时能量拒绝跨服务器读取：作业属于「{bound}」，'
                                      f'当前选择「{requested}」')}
                cl = bound
                if not rdir or not cl:
                    return {**empty, 'state': state,
                            'error': ('本地无 OSZICAR,且该作业没有远端目录/集群记录'
                                      '(尚未提交?);提交后才有实时能量可看。')}
                prof, pw, err = self._resolve(cl, password)
                if err:
                    return {**empty, 'state': state, 'error': err.get('error') or str(err)}
                try:
                    self._sub().assert_profile_binding(
                        prof, d, '读取实时能量', manifest=m,
                        allow_legacy_read=True)
                except Exception as e:                    # noqa: BLE001 连网前失败即停
                    return {**empty, 'state': state, 'error': str(e)}
                conn = self._conn()
                try:
                    client, jump = conn.open_client(prof, pw, trust_new=trust_new)
                except conn.ConnectError as e:
                    return {**empty, 'state': state,
                            'needs_trust': bool(getattr(e, 'needs_trust', False)),
                            **self._host_key_evidence(e),
                            'error': str(e)}
                try:
                    sftp = client.open_sftp()
                    try:
                        with sftp.file(rdir.rstrip('/') + '/OSZICAR', 'r') as f:
                            raw = f.read()
                    finally:
                        sftp.close()
                    text = (raw.decode('utf-8', errors='replace')
                            if isinstance(raw, bytes) else str(raw))
                    source = 'remote'
                except FileNotFoundError:
                    return {**empty, 'state': state,
                            'error': '远端尚无 OSZICAR(排队中或刚启动),稍后再试。'}
                except Exception as e:                    # noqa: BLE001
                    return {**empty, 'state': state, 'error': f'读取远端 OSZICAR 失败:{e}'}
                finally:
                    conn.close_quiet(client, jump)
            steps = self._conv.parse_oszicar(text or '')
            pts = [{'n': i + 1, 'e0': s.get('E0'), 'de': s.get('dE'),
                    'scf': s.get('scf_iters')}
                   for i, s in enumerate(steps)][-int(max_points or 400):]
            natoms = None
            ptxt = self._read_named_text(d, 'POSCAR')
            if ptxt:
                natoms = self._poscar_natoms(ptxt) or None
            return {'ok': True, 'source': source, 'steps': pts, 'natoms': natoms,
                    'state': state, 'needs_trust': False, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {**empty, 'error': str(e)}

    def query_workdir(self, job_id, name, password, trust_new=False):
        """认领辅助:按作业号查远程工作目录(PBS qstat -f;查不到 workdir='')。"""
        return self._delegate(name, password,
                              lambda prof, pw: self._bo().workdir_lookup(
                                  prof, pw, str(job_id), trust_new))

    # ── 任务:认领外部作业 ──
    def _adopt_root_default(self):
        return os.path.join(os.path.expanduser('~'), 'vcstudio_jobs')

    def adopt_root_get(self):
        """认领本地根目录(未配置 → %USERPROFILE%\\vcstudio_jobs)。"""
        default = self._adopt_root_default()
        try:
            ui = self._config.get_ui_state()
            return {'root': (ui.get('adopt_root') or default)}
        except Exception:                                 # noqa: BLE001 读配置失败退默认
            return {'root': default}

    def adopt_root_set(self, path):
        """持久化认领本地根目录(config ui_state)。"""
        try:
            p = (path or '').strip()
            if not p:
                return {'ok': False, 'error': '认领根目录不能为空'}
            self._config.set_ui_state(adopt_root=p)
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def adopt_all(self, name, password, trust_new=False):
        """一键认领全部未纳入作业:一次连接完成 明细→补目录→落认领(委托 adopt_scan)。

        known_ids = 台账里所有带调度器作业号的作业(str);root 从 adopt_root_get。
        """
        def _scan(prof, pw):
            known_ids = {str(m['scheduler_job_id'])
                         for _d, m in self._ledger.load_all()
                         if (m and m.get('scheduler_job_id')
                             and str(m.get('cluster') or '') == str(prof.name))}
            root = self.adopt_root_get().get('root')
            return self._bo().adopt_scan(prof, pw, trust_new, known_ids, root)
        return self._delegate(name, password, _scan)

    def adopt_job(self, local_dir, name, job_id, remote_dir, job_name='', task_type=None):
        try:
            prof = self._profiles.load_profiles().get(name)
            if prof is None:
                return {'error': f'集群「{name}」不存在,请先在集群页保存'}
            kwargs = {'name': job_name}
            if task_type is not None and str(task_type).strip():
                # 严格规范化在 submitter 单一入口完成；这里只透传显式选择。
                kwargs['task_type'] = task_type
            self._sub().adopt_external_job(local_dir, prof, job_id, remote_dir, **kwargs)
            return {'ok': True}
        except Exception as e:                            # noqa: BLE001
            return {'error': str(e)}

    # ── 台账维护 ──
    def remove_jobs(self, dirs):
        try:
            if not isinstance(dirs, (list, tuple)) or not dirs:
                raise ValueError('Expected a selection of job directories.')
            batch = getattr(self._ledger, 'unregister_many', None)
            if callable(batch):
                removed = batch(dirs)
            else:  # Legacy ledger adapters may return None on a successful write.
                removed = sum(self._ledger.unregister(d) is not False for d in dirs)
            return {'ok': removed == len(dirs), 'removed': removed}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def clean_stale(self):
        """Legacy callers still request a fresh scan. The UI passes a reviewed list."""
        try:
            stale = [d for d, m in self._ledger.load_all() if m is None]
            if not stale:
                return {'ok': True, 'removed': 0, 'skipped': 0}
            return self.clean_stale_jobs(stale)
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def clean_stale_jobs(self, dirs):
        """Only remove confirmed, still-missing entries, never newly missing jobs."""
        try:
            if (not isinstance(dirs, (list, tuple)) or not dirs
                    or any(not isinstance(d, str) or not d.strip() for d in dirs)
                    or len(set(dirs)) != len(dirs)):
                raise ValueError('Expected a selection of unique job directories.')
            batch = getattr(self._ledger, 'unregister_many', None)
            if callable(batch):
                removed = batch(dirs, missing_only=True)
            else:
                missing = {d for d, m in self._ledger.load_all() if m is None}
                removed = sum(self._ledger.unregister(d) is not False for d in dirs if d in missing)
            return {'ok': True, 'removed': removed, 'skipped': len(dirs) - removed}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}
