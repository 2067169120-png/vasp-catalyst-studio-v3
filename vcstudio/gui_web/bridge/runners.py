"""批量入口、本机执行及远端文件传输。"""
from __future__ import annotations

import copy
import os

from .science import _norm_calc_type


class Runners:
    """批量入口、本机执行及远端文件传输。"""
    # ── ③提交页·快速批量提交 / 本机运行 / 文件管理 ─────────────────────────────────
    def quick_submit_scan(self, paths, shared_incar=''):
        """只读预检父目录下的 VASP 四件套/结构，不建作业。"""
        try:
            items = [str(p) for p in (paths or []) if str(p).strip()]
            if not items:
                return {'ok': False, 'items': [], 'summary': {}, 'error': '未选择输入文件或目录'}
            result = dict(self._qs().scan_inputs(
                items, shared_incar=str(shared_incar or '').strip()) or {})
            result.setdefault('ok', True)
            result.setdefault('items', [])
            result.setdefault('summary', {})
            result.setdefault('error', None)
            return result
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'items': [], 'summary': {}, 'error': str(e)}

    def quick_submit_build(self, files, out_root, job_prefix='', shared_incar='',
                           lib_root='', calc_type='slab'):
        """任意输入文件(.gjf/.com/.inp/.cell/VASP 目录)→ 逐个建轻量作业目录 + 入台账。

        父目录会递归发现多个 VASP 作业；只有 POSCAR/CONTCAR 时可用
        ``shared_incar`` + ``lib_root`` 批量生成 KPOINTS/POTCAR。返回
        {'ok','jobs','skipped','preflight','error'}，hint 为该引擎的集群运行命令模板。
        """
        try:
            fs = [str(f) for f in (files or []) if str(f).strip()]
            root = (out_root or '').strip()
            if not fs:
                return {'ok': False, 'jobs': [], 'skipped': [], 'preflight': None,
                        'error': '未选择任何输入文件'}
            if not root:
                return {'ok': False, 'jobs': [], 'skipped': [], 'preflight': None,
                        'error': '未选输出根目录'}
            qs = self._qs()
            lib = str(lib_root or '').strip()
            if not lib:
                try:
                    lib = str((self._config.load_config() or {}).get('potcar_lib_root') or '')
                except Exception:                         # noqa: BLE001 设置不可读由 builder 报精确缺项
                    lib = ''
            res = qs.build_quick_jobs(
                fs, root, job_prefix=(job_prefix or ''),
                shared_incar=str(shared_incar or '').strip(),
                lib_root=lib, calc_type=_norm_calc_type(calc_type))
            if not res.get('ok'):
                return {'ok': False, 'jobs': [], 'skipped': list(res.get('skipped') or []),
                        'preflight': res.get('preflight'),
                        'error': res.get('error') or '建作业失败'}
            jobs = [{
                'dir': j['dir'], 'name': j['name'], 'engine': j['engine'], 'id': j.get('id'),
                'files': list(j.get('files') or []),
                'mode': j.get('mode') or 'copy',
                'warnings': list(j.get('warnings') or []),
                'hint': qs.submit_hint(j.get('engine', '')),
                'registered': False,
            } for j in res.get('jobs') or []]
            batch = getattr(self._ledger, 'register_many', None)
            try:
                if callable(batch):
                    batch([j['dir'] for j in jobs])
                    for job in jobs:
                        job['registered'] = True
                else:
                    for job in jobs:
                        self._ledger.register(job['dir'])
                        job['registered'] = True
            except Exception as exc:                     # noqa: BLE001 keep every created directory
                return {'ok': False, 'registration_failed': True, 'jobs': jobs,
                        'skipped': list(res.get('skipped') or []), 'preflight': res.get('preflight'),
                        'error': self._workspace_public_text(exc) or '作业目录已生成，台账登记未完成'}
            return {'ok': True, 'jobs': jobs, 'skipped': list(res.get('skipped') or []),
                    'preflight': res.get('preflight'), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'jobs': [], 'skipped': [], 'preflight': None,
                    'error': str(e)}

    def jobs_cancel_batch(self, dirs, name, password, trust_new=False, idempotency_key=None):
        """批量取消集群作业(逐作业 qdel/scancel + 回写 manifest FAILED/用户取消)。

        返回 {'ok','cancelled':[job_id],'failed':[{job_id,reason}],'needs_trust','error'}。
        """
        try:
            cancel = self._bo().cancel_batch
            ds, targets = self._cancel_selection(dirs, cancel)
            prof, pw, err = self._resolve(name, password)
            if err:
                return err

            if targets:
                options = {'expected_targets': targets}
                binding = [(d, *targets[d]) for d in ds]
            else:
                from vcstudio.cluster.batch_ops import _cancel_snapshot

                frozen = _cancel_snapshot(ds, provider=self._manifest)
                options = {'_legacy_snapshot': frozen} if hasattr(self._bo(), '_cancel_snapshot') else {}
                binding = [(d, job_id, attempt_id) for d, job_id, attempt_id, _ in frozen]

            def _cancel():
                res = self._job_batch_with_idempotency(
                    cancel, prof, ds, **options,
                    password=pw, trust_new=trust_new,
                    idempotency_key=idempotency_key)
                payload = {'ok': bool(res.get('ok')),
                           'cancelled': list(res.get('cancelled') or []),
                           'failed': list(res.get('failed') or []),
                           'needs_trust': bool(res.get('needs_trust')),
                           **self._host_key_evidence(res), 'error': res.get('error')}
                for key in ('busy', 'code', 'busy_count', 'replayed',
                            'requires_manual_recovery', 'recovery_count',
                            'scheduler_job_ids'):
                    if key in res:
                        payload[key] = copy.deepcopy(res[key])
                if res.get('recovery_details'):
                    payload['recovery_details'] = self._job_recovery_details(res)
                return payload
            return self._run_job_operation_once(
                idempotency_key, action='cancel', profile=prof.name,
                dirs=ds, invoke=_cancel, binding=binding)
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'cancelled': [], 'failed': [],
                    'needs_trust': False, 'error': str(e)}

    _LOCAL_INPUT_EXTS = ('.gjf', '.com', '.inp', '.gau')

    def _find_local_input(self, job_dir):
        """作业目录内首个本机引擎输入文件(.gjf/.com/.inp/.gau);无 → None。"""
        import glob
        for ext in self._LOCAL_INPUT_EXTS:
            cands = sorted(glob.glob(os.path.join(job_dir, '*' + ext)))
            if cands:
                return cands[0]
        return None

    def _build_local_cmd(self, job_dir, tmpl):
        """命令模板 + 作业目录输入 → argv 列表。占位符 {input}/{output} 替换,否则末尾追加输入名。

        缺 {input} 占位符也无可识别输入文件 → 直接按模板拆分(用户模板可自含输入)。
        """
        import shlex
        inp = self._find_local_input(job_dir)
        inp_base = os.path.basename(inp) if inp else ''
        out_base = (os.path.splitext(inp_base)[0] + '.log') if inp_base else 'output.log'
        if '{input}' in tmpl or '{output}' in tmpl:
            filled = tmpl.replace('{input}', inp_base).replace('{output}', out_base)
            return shlex.split(filled)
        parts = shlex.split(tmpl)
        if inp_base:
            parts.append(inp_base)
        return parts

    def local_run_start(self, job_dir, cmd_template):
        """本机启动作业(quick/gaussian):按命令模板 + 目录输入文件 → local_runner.start。

        返回 {'ok','pid','cmd','error'}。cmd_template 为设置页存的本地软件命令(如 g16 或
        'g16 {input} {output}')。
        """
        try:
            d = (job_dir or '').strip()
            if not d or not os.path.isdir(d):
                return {'ok': False, 'pid': None, 'cmd': [], 'error': '作业目录不存在'}
            tmpl = (cmd_template or '').strip()
            if not tmpl:
                return {'ok': False, 'pid': None, 'cmd': [],
                        'error': '未配置本机运行命令模板(请在设置页填写,如 g16)'}
            cmd = self._build_local_cmd(d, tmpl)
            if not cmd:
                return {'ok': False, 'pid': None, 'cmd': [], 'error': '命令模板为空'}
            lr = self._lr()
            job = lr.LocalJob(cmd=cmd, cwd=d, log_file=os.path.join(d, 'local_run.log'))
            res = lr.start(job)
            return {'ok': bool(res.get('ok')), 'pid': res.get('pid'),
                    'cmd': cmd, 'error': res.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'pid': None, 'cmd': [], 'error': str(e)}

    def local_run_status(self, job_dir):
        """查询本机作业状态 → {'ok','state','pid','exit_code','log_tail','error'}(轮询)。"""
        try:
            d = (job_dir or '').strip()
            if not d:
                return {'ok': False, 'state': 'NOT_STARTED', 'pid': None,
                        'exit_code': None, 'log_tail': '', 'error': '未指定作业目录'}
            r = self._lr().status(d)
            return {'ok': True, 'state': r.get('state'), 'pid': r.get('pid'),
                    'exit_code': r.get('exit_code'), 'log_tail': r.get('log_tail', ''),
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'state': 'NOT_STARTED', 'pid': None,
                    'exit_code': None, 'log_tail': '', 'error': str(e)}

    def local_run_cancel(self, job_dir):
        """停止本机作业(杀进程树/进程组)→ {'ok','error'}。"""
        try:
            d = (job_dir or '').strip()
            if not d:
                return {'ok': False, 'error': '未指定作业目录'}
            r = self._lr().cancel(d)
            return {'ok': bool(r.get('ok')), 'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    @staticmethod
    def _sftp_is_dir(mode):
        """SFTP st_mode → 是否目录(缺/异常 → False)。"""
        import stat as _stat
        try:
            return bool(_stat.S_ISDIR(int(mode or 0)))
        except (TypeError, ValueError):
            return False

    def remote_ls(self, name, password, remote_path='.', trust_new=False):
        """列远端目录(SFTP listdir_attr)→ {'ok','path','entries':[{name,size,mtime,is_dir}],
        'needs_trust','error'}(文件管理子卡)。"""
        try:
            prof, pw, err = self._resolve(name, password)
            if err:
                return err
            rpath = (remote_path or '.').strip() or '.'
            conn = self._conn()
            try:
                client, jump = conn.open_client(prof, pw, trust_new=trust_new)
            except conn.ConnectError as e:
                return {'ok': False, 'path': rpath, 'entries': [],
                        'needs_trust': bool(getattr(e, 'needs_trust', False)),
                        **self._host_key_evidence(e), 'error': str(e)}
            try:
                sftp = client.open_sftp()
                attrs = sftp.listdir_attr(rpath)
                entries = []
                for a in attrs:
                    entries.append({
                        'name': getattr(a, 'filename', ''),
                        'size': int(getattr(a, 'st_size', 0) or 0),
                        'mtime': int(getattr(a, 'st_mtime', 0) or 0),
                        'is_dir': self._sftp_is_dir(getattr(a, 'st_mode', 0))})
                sftp.close()
            finally:
                conn.close_quiet(client, jump)
            entries.sort(key=lambda e: (not e['is_dir'], e['name'].lower()))
            return {'ok': True, 'path': rpath, 'entries': entries,
                    'needs_trust': False, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'path': remote_path, 'entries': [],
                    'needs_trust': False, 'error': str(e)}

    def remote_fetch_file(self, name, password, remote_path, local_dir, trust_new=False):
        """下载远端单个文件到本地目录(SFTP get)→ {'ok','local_path','needs_trust','error'}。"""
        try:
            rpath = (remote_path or '').strip()
            ldir = (local_dir or '').strip()
            if not rpath:
                return {'ok': False, 'local_path': None, 'needs_trust': False,
                        'error': '未指定远端文件'}
            if not ldir:
                return {'ok': False, 'local_path': None, 'needs_trust': False,
                        'error': '未指定本地保存目录'}
            prof, pw, err = self._resolve(name, password)
            if err:
                return err
            os.makedirs(ldir, exist_ok=True)
            local_path = os.path.join(ldir, os.path.basename(rpath.rstrip('/')))
            conn = self._conn()
            try:
                client, jump = conn.open_client(prof, pw, trust_new=trust_new)
            except conn.ConnectError as e:
                return {'ok': False, 'local_path': None,
                        'needs_trust': bool(getattr(e, 'needs_trust', False)),
                        **self._host_key_evidence(e), 'error': str(e)}
            try:
                sftp = client.open_sftp()
                sftp.get(rpath, local_path)
                sftp.close()
            finally:
                conn.close_quiet(client, jump)
            return {'ok': True, 'local_path': local_path, 'needs_trust': False, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'local_path': None, 'needs_trust': False, 'error': str(e)}
