"""批量远程操作线程体。Tk 与 gui_web 共用，串行复用连接，延迟导入 paramiko。"""
from __future__ import annotations

import inspect
import os
import posixpath
import re

from vcstudio.cluster import submitter
from vcstudio.cluster.batch_results import BatchFailures, cancellation_result, mutation_note, refresh_note
from vcstudio.cluster.connection import ConnectError, close_quiet, open_client
from vcstudio.cluster.schedulers import get_dialect
from vcstudio.shared import manifest as manifest_mod


def _host_evidence(error: ConnectError) -> dict:
    """仅透传连接层捕获的真实主机密钥证据。"""
    return {key: getattr(error, key, '') for key in ('fingerprint', 'algorithm', 'host')}


def _connected(prof, pw, trust_new, run, *, use_sftp=False, **empty):
    """只在建立连接时处理主机确认。操作及会话初始化失败不得伪装成空结果。"""
    try:
        client, jump = open_client(prof, pw, trust_new=trust_new)
    except ConnectError as exc:
        if exc.needs_trust:
            return {'needs_trust': True, 'message': str(exc), **_host_evidence(exc),
                    **(empty or {'results': []})}
        raise RuntimeError(str(exc)) from exc

    try:
        if not use_sftp:
            return run(client)
        sftp = client.open_sftp()
        try:
            return run(client, sftp)
        finally:
            # 断开时关闭通道可能再次报错，不能覆盖已完成的作业及恢复信息。
            close_quiet(sftp)
    finally:
        close_quiet(client, jump)


# 输入和清单形状错误只影响当前作业。调度器快照获取等整批操作不在此捕获。
_INPUT_ERRORS = (ValueError, TypeError, AttributeError, LookupError, OverflowError, OSError)


def _job_errors():
    from paramiko.ssh_exception import SSHException
    return (*_INPUT_ERRORS, RuntimeError, EOFError, SSHException)


def _mutate_batch(prof, pw, dirs, trust_new, action, mutate, *, use_sftp=False):
    """每个目录只调用一次适配器，按原顺序报告提交、续算或改参的结果。"""
    def run(client, sftp=None):
        results = []
        receipts = []
        failures = BatchFailures()
        for index, directory in enumerate(dirs):
            try:
                manifest = mutate(client, sftp, directory)
                note = mutation_note(action, manifest)
            except _job_errors() as exc:
                results.append((directory, False, failures.record(index, exc)))
            else:
                results.append((directory, True, note))
                if action == 'submit':
                    # Keep the accepted identity even if job.yaml is replaced before
                    # the project allow-list can be saved. Never parse localized notes.
                    receipts.append({
                        'index': index, 'scheduler_job_id': str(manifest['scheduler_job_id']),
                        'attempt_id': submitter.public_attempt_id(manifest),
                        'replayed': bool(manifest.get('_submission_replayed'))})
        payload = {'needs_trust': False, 'results': results}
        if receipts:
            payload['submission_receipts'] = receipts
        return failures.apply(payload)

    return _connected(prof, pw, trust_new, run, use_sftp=use_sftp)


def _submission_conflicts(prof, dirs):
    """整批预检。每个冲突组只展开一次路径，避免序列化时生成平方级的响应。"""
    planned = {}
    for index, directory in enumerate(dirs):
        try:
            remote = posixpath.normpath(submitter.planned_remote_dir(prof, directory))
        except (ValueError, TypeError, OSError, AttributeError):
            continue  # 单作业的详细输入错误仍由 submit_job/preflight 返回。
        planned.setdefault(remote, []).append(index)

    details = {}
    for remote, indices in planned.items():
        if len(indices) > 1:
            paths = ', '.join(str(dirs[i]) for i in indices)
            details[indices[0]] = f'：{remote} ← {paths}'
            for i in indices[1:]:
                details[i] = f'：{remote}'
    if not details:
        return None
    message = ('整批未提交：多个本地作业映射到同一远程目录，可能互相覆盖。'
               '请重命名作业目录或设置不同 remote_namespace')
    return [(d, False, message + details.get(i, '')) for i, d in enumerate(dirs)]


def submit_batch(prof, pw, dirs, trust_new, *, idempotency_key=None):
    dirs = list(dirs)
    conflicts = _submission_conflicts(prof, dirs)
    if conflicts:
        return {'needs_trust': False, 'results': conflicts}

    # 未提供操作标识时保留历史四参数适配器接口。
    options = {'idempotency_key': idempotency_key} if idempotency_key else {}

    def submit(client, sftp, directory):
        return submitter.submit_job(client, sftp, prof, directory, **options)

    return _mutate_batch(prof, pw, dirs, trust_new, 'submit', submit, use_sftp=True)


def _render_note(directory):
    """本地结构图是附加结果，不能把已经完成的下载改判为失败。"""
    try:
        from vcstudio.external import povray_render

        figs_dir = os.path.join(directory, 'figs')
        result = povray_render.render_poscar_views(
            os.path.join(directory, 'CONTCAR'), figs_dir,
            os.path.basename(os.path.normpath(directory)))
        if result['ok']:
            return f',结构图 ✓ → {figs_dir}'
        error = str(result['error'])
    except Exception as exc:  # 可选渲染器独立于下载及最终证据写入。
        error = str(exc) or type(exc).__name__
    return f',结构图跳过({error[:60]})'


def fetch_batch(prof, pw, dirs, trust_new, files=None):
    """默认由各作业的 manifest 选文件。手选清单即便是迭代器也适用于整批。"""
    selected = list(files) if files is not None else None
    render_indices = []

    def fetch(client, sftp):
        results = []
        for directory in dirs:
            try:
                submitter.assert_profile_binding(
                    prof, directory, '拉回结果', allow_legacy_read=True)
                # 下载时复查同一 profile 和实际读取的 manifest，防止两次检查间换代。
                fetched, missing = submitter.fetch_results(
                    client, sftp, directory, files=selected, profile=prof)
                msg = '已拉回 ' + ('、'.join(fetched) if fetched else '(无)')
                if missing:
                    msg += f'(远端缺 {"、".join(missing)})'
                if 'CONTCAR' in fetched:
                    render_indices.append(len(results))
                results.append((directory, bool(fetched), msg))
            except _job_errors() as exc:
                results.append((directory, False, str(exc) or type(exc).__name__))
        return {'needs_trust': False, 'results': results}

    payload = _connected(prof, pw, trust_new, fetch, use_sftp=True)
    # 先完成全部传输并释放连接，再按原顺序渲染，避免长时间占用远程会话。
    for index in render_indices:
        directory, ok, msg = payload['results'][index]
        payload['results'][index] = (directory, ok, msg + _render_note(directory))
    return payload


def _continuable(manifest, allow_round_limit_override):
    if (not manifest or manifest.get('state') not in submitter.CONTINUE_TERMINAL_STATES
            or not submitter.valid_scheduler_job_id(manifest.get('scheduler_job_id'))
            or str(manifest.get('task_type') or '') == 'neb'):
        return False
    results = manifest.get('results') or {}
    diagnosis = results.get('diagnosis') or {}
    if diagnosis.get('restartable') is not True:
        return False
    rounds = submitter._continue_rounds(results)
    return allow_round_limit_override or rounds < submitter.CONTINUE_MAX_ROUNDS


def filter_continuable(dirs, *, allow_round_limit_override=False):
    """仅本地预筛。显式人工确认只放宽轮次上限，损坏的诊断或轮次一律跳过。"""
    eligible, skipped = [], 0
    for directory in dirs:
        try:
            if _continuable(manifest_mod.load_manifest(directory), allow_round_limit_override):
                eligible.append(directory)
                continue
        except _INPUT_ERRORS:
            pass
        skipped += 1
    return eligible, skipped


def _repair_preflight(dirs, options, cas_by_job, correction_by_job):
    """按 CAS、correction 顺序整批复证，保留校验过的原始绑定交给作业锁内再次校验。"""
    try:
        # 按真实调用方式检查，包括仅限位置的参数。绝不通过试调或重试探测。
        inspect.signature(submitter.continue_from_contcar).bind(None, None, None, **options)
    except (TypeError, ValueError):
        message = ('续算适配器不支持修复 CAS/correction 门禁，已在连接前拒绝；'
                   '请升级适配器后重试')
        return {}, {'ok': False, 'needs_trust': False, 'error': message,
                    'results': [(d, False, message) for d in dirs]}

    bindings = {}
    guards = (
        ('expected_cas', cas_by_job, '续算修复 CAS'),
        ('correction_binding', correction_by_job, '续算 correction'),
    )
    for param, mapping, label in guards:
        if mapping is None:
            continue
        rejected = []
        for directory in dirs:
            try:
                key = str(directory)
                expected = (mapping.get(os.path.realpath(directory)) or mapping.get(key)
                            if isinstance(mapping, dict) else None)
                if expected is None:
                    raise ValueError(f'{label} 未绑定当前作业，未建立远程连接')
                if param == 'expected_cas':
                    submitter.assert_repair_content_cas(directory, expected)
                else:
                    submitter.assert_repair_correction_binding(expected, options['idempotency_key'])
                bindings.setdefault(key, {})[param] = expected
            except (*_INPUT_ERRORS, RuntimeError) as exc:
                rejected.append((directory, False, str(exc)))
        if rejected:
            return {}, {'ok': False, 'needs_trust': False, 'results': rejected,
                        'error': f'{label} 预检失败，未建立远程连接'}
    return bindings, None


def continue_batch(prof, pw, dirs, trust_new, *, idempotency_key=None,
                   allow_round_limit_override=False,
                   expected_cas_by_job=None,
                   expected_correction_by_job=None):
    """自动续算保留轮次上限。修复预检失败时整批不连接，不降级为无门禁调用。"""
    guarded = expected_cas_by_job is not None or expected_correction_by_job is not None
    options = {}
    if idempotency_key or guarded:
        options = {
            'max_rounds': None if allow_round_limit_override else submitter.CONTINUE_MAX_ROUNDS,
            'idempotency_key': idempotency_key,
            'expected_cas': None,
            'correction_binding': None,
        }
    elif allow_round_limit_override:
        options['max_rounds'] = None

    if guarded:
        dirs = list(dirs)
        bindings, error = _repair_preflight(
            dirs, options, expected_cas_by_job, expected_correction_by_job)
        if error:
            return error

    def resume(client, _sftp, directory):
        # 无操作标识及修复约束时仍支持旧的三参数调用。
        kwargs = options | bindings[str(directory)] if guarded else options
        return submitter.continue_from_contcar(client, prof, directory, **kwargs)

    return _mutate_batch(prof, pw, dirs, trust_new, 'continue', resume)


def tune_batch(prof, pw, job_dir, changes, trust_new, from_contcar=True, *,
               idempotency_key=None):
    """人工改参续算单个作业，不受自动轮次上限约束。"""
    def tune(client, sftp, directory):
        return submitter.continue_with_incar_changes(
            client, sftp, prof, directory, changes, max_rounds=None,
            restart_from_contcar=from_contcar, idempotency_key=idempotency_key)

    return _mutate_batch(prof, pw, [job_dir], trust_new, 'tune_continue', tune, use_sftp=True)


def refresh_batch(prof, pw, dirs, trust_new):
    def refresh(client):
        # 整批共享一份调度器快照。快照查询失败时绝不以空字典推断终态。
        states, reasons = submitter.query_scheduler(client, prof)
        results = []
        for directory in dirs:
            try:
                submitter.assert_profile_binding(
                    prof, directory, '刷新状态', allow_legacy_read=True)
                manifest = submitter.refresh_job(
                    client, prof, directory, live_states=states, terminal_reasons=reasons)
                note = refresh_note(manifest)
            except _job_errors() as exc:
                note = f'查询失败:{str(exc) or type(exc).__name__}'
            results.append((directory, note))
        return {'needs_trust': False, 'results': results}

    return _connected(prof, pw, trust_new, refresh)


def workdir_lookup(prof, pw, job_id, trust_new):
    """单作业远程工作目录查询。"""
    def lookup(client):
        return {'needs_trust': False, 'workdir': submitter.query_workdir(client, prof, str(job_id))}

    return _connected(prof, pw, trust_new, lookup, workdir='')


def queue_detail(prof, pw, trust_new):
    """集群队列全量明细。"""
    def query(client):
        return {'needs_trust': False, 'jobs': submitter.query_queue_detail(client, prof)}

    return _connected(prof, pw, trust_new, query, jobs=[])


def _sanitize_seg(name: str) -> str:
    """作业名 → 本地目录段，保留字母、数字和 _.-。"""
    return re.sub(r'[^A-Za-z0-9_.-]', '_', str(name or '')) or '_'


def _adopt_one(client, prof, job, jid, local_root):
    workdir = job.get('workdir') or submitter.query_workdir(client, prof, jid)
    if not workdir:
        raise ValueError('查不到工作目录,请单个认领手填')

    seg = _sanitize_seg(job.get('name') or jid)
    local_dir = os.path.join(local_root, seg)
    remote_key = posixpath.normpath(str(workdir))
    # 同名或跨服务器撞号时依次尝试带服务器和作业号的后缀，再追加序号。
    profile_seg = _sanitize_seg(getattr(prof, 'name', '') or 'cluster')
    base = os.path.join(local_root, f'{seg}_{profile_seg}_{jid}')
    serial = 1
    while os.path.isdir(local_dir):
        bound = manifest_mod.load_manifest(local_dir)
        if (bound
                and str(bound.get('scheduler_job_id') or '') == jid
                and str(bound.get('cluster') or '') == str(prof.name)
                and posixpath.normpath(str(bound.get('remote_dir') or '')) == remote_key):
            # 台账丢失时只恢复完全相同的绑定，不再次认领。
            from vcstudio.cluster import ledger

            ledger.register(local_dir)
            return f'已纳管（原绑定）→ {local_dir}'
        local_dir = base if serial == 1 else f'{base}_{serial}'
        serial += 1

    os.makedirs(local_dir, exist_ok=True)
    submitter.adopt_external_job(local_dir, prof, jid, workdir, name=job.get('name', ''))
    return f'已认领 → {local_dir}'


def adopt_scan(prof, pw, trust_new, known_ids, local_root):
    """一次连接完成队列查询、补工作目录与认领。已纳管作业不入结果。"""
    known = {str(k) for k in (known_ids or [])}

    def scan(client):
        results = []
        for job in submitter.query_queue_detail(client, prof):
            jid = ''
            try:
                jid = str(job.get('job_id') or '')
                if jid in known:
                    continue
                if not jid:
                    raise ValueError('认领作业需要非空调度器作业号')
                msg = _adopt_one(client, prof, job, jid, local_root)
            except _job_errors() as exc:
                results.append([jid, False, str(exc) or type(exc).__name__])
            else:
                results.append([jid, True, msg])
        return {'needs_trust': False, 'results': results}

    return _connected(prof, pw, trust_new, scan)


def _cancel_snapshot(jobs, expected_targets=None, *, provider=manifest_mod):
    """Freeze the complete selection before even the first connection or mutation."""
    frozen = []
    seen = set()
    for directory in jobs:
        key = submitter._canonical_job_dir(directory)
        if key in seen:
            raise ValueError('取消目标包含重复的作业目录，请重新选择')
        seen.add(key)
        if expected_targets is not None:
            job_id, attempt_id = expected_targets[directory]
            if (not isinstance(job_id, str) or not submitter.valid_scheduler_job_id(job_id)
                    or not isinstance(attempt_id, str)
                    or not re.fullmatch(r'[0-9a-f]{64}', attempt_id)):
                raise ValueError('取消目标缺少有效的作业号或代次')
            frozen.append((directory, job_id, attempt_id, None))
            continue
        job_id = ''
        try:
            manifest = provider.load_manifest(directory)
            job_id = str((manifest or {}).get('scheduler_job_id') or '')
            if not job_id:
                raise ValueError('无 job.yaml 或缺 scheduler_job_id,无法取消')
            attempt_id = submitter.public_attempt_id(manifest)
            if not attempt_id:
                raise ValueError('无法核实作业代次，请刷新后重新确认')
        except _job_errors() as exc:
            frozen.append((directory, job_id, '', exc))
        else:
            frozen.append((directory, job_id, attempt_id, None))
    job_ids = [jid for _, jid, _, error in frozen if error is None]
    if len(set(job_ids)) != len(job_ids):
        raise ValueError('取消目标包含重复的调度器作业号，请刷新后重新选择')
    return tuple(frozen)


def cancel_batch(profile, jobs, *, password=None, trust_new=False,
                 idempotency_key=None, expected_targets=None, _legacy_snapshot=None):
    """按原作业号逐条取消。普通单项失败写入 failed，连接失败直接返回 error。"""
    out = {'ok': False, 'cancelled': [], 'failed': [], 'error': None,
           'needs_trust': False}
    try:
        get_dialect(profile.scheduler)
        if _legacy_snapshot is None:
            frozen = _cancel_snapshot(jobs, expected_targets)
        else:
            frozen = _legacy_snapshot
            if expected_targets is not None or [row[0] for row in frozen] != list(jobs):
                raise ValueError('取消目标与已确认的目录不一致')
    except _INPUT_ERRORS as exc:
        out['error'] = str(exc)
        return out
    cancel = submitter.cancel_job
    try:
        parameters = inspect.signature(cancel).parameters
    except (TypeError, ValueError):
        parameters = {}
    checks_generation = all(
        name in parameters and parameters[name].kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        for name in ('expected_job_id', 'expected_attempt_id'))
    accepts_options = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
    if expected_targets is not None and not checks_generation:
        out.update(code='incompatible_cancel_adapter',
                   error='取消适配器不支持作业代次核对，已阻止本次操作')
        return out
    try:
        client, jump = open_client(profile, password, trust_new=trust_new)
    except ConnectError as exc:
        out.update(error=str(exc), needs_trust=exc.needs_trust)
        if exc.needs_trust:
            out.update(_host_evidence(exc))
        return out

    failures = BatchFailures()
    options = {'idempotency_key': idempotency_key} if idempotency_key else {}
    try:
        for index, (directory, jid, attempt_id, error) in enumerate(frozen):
            if error is not None:
                out['failed'].append({'job_id': jid or str(directory),
                                      'reason': failures.record(index, error)})
                continue
            try:
                if checks_generation or accepts_options:
                    options['expected_attempt_id'] = attempt_id
                result = cancel(client, profile, directory, expected_job_id=jid, **options)
                cancelled_id, replayed = cancellation_result(
                    result, jid, attempt_id=attempt_id if checks_generation else None)
                out['cancelled'].append(cancelled_id)
                if replayed:
                    out.setdefault('replayed', []).append(cancelled_id)
            except _job_errors() as exc:
                out['failed'].append({'job_id': jid or str(directory),
                                      'reason': failures.record(index, exc)})
    finally:
        close_quiet(client, jump)
    out['ok'] = not out['failed']
    return failures.apply(out)
