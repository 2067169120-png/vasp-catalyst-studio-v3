"""集群绑定、调度轮次和输入合同。计划阶段不连接服务器。"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shlex

from vcstudio.engines.calcspec import ENGINE_RUN_CONTRACTS, get_run_contract
from vcstudio.shared import manifest as manifest_mod
from vcstudio.shared.execution_environment import (
    from_cluster_profile,
    validate_execution_environment,
)
from vcstudio.shared.scientific_inputs import resolve_input_closure

from .job_operations import job_operation

_ENGINE_LABELS = {
    'vasp': 'VASP',
    'gaussian': 'Gaussian',
    'cp2k': 'CP2K',
    'castep': 'CASTEP',
}
_ENGINE_COMMAND_EXAMPLES = {
    key: contract.command_example for key, contract in ENGINE_RUN_CONTRACTS.items()
}


def _job_engine(m: dict | None) -> str:
    """Return the manifest engine; old manifests remain VASP-compatible.

    ``inputs.engine`` was introduced by quick submit.  Older generated VASP
    jobs do not carry it, so an absent/blank value intentionally means VASP.
    A present but unsupported value is *not* coerced to VASP.
    """
    inputs = (m or {}).get('inputs') or {}
    if not isinstance(inputs, dict):
        return 'vasp'
    return str(inputs.get('engine') or 'vasp').strip().lower() or 'vasp'


_PROFILE_BINDING_FIELDS = (
    'name', 'hostname', 'port', 'username', 'scheduler', 'scheduler_bin',
    'remote_root', 'use_jump', 'jump_host', 'jump_port', 'jump_user',
)


def _normalise_binding_value(field: str, value):
    if field in {'port', 'jump_port'}:
        try:
            return int(value or 22)
        except (TypeError, ValueError):
            return 22
    if field == 'use_jump':
        return bool(value)
    text = str(value or '').strip()
    if field in {'hostname', 'jump_host', 'scheduler'}:
        return text.lower()
    if field == 'remote_root' and text:
        return posixpath.normpath(text)
    return text


def profile_binding(profile) -> dict:
    """Return the immutable remote endpoint identity stored with every job.

    A display name alone is not an endpoint identity: users may edit a saved
    profile in-place and keep the same name.  The digest deliberately excludes
    resource choices (queue/nodes/walltime) but includes every field that can
    redirect a remote action to a different account, scheduler, jump host or
    directory namespace.
    """
    endpoint = {
        field: _normalise_binding_value(field, getattr(profile, field, None))
        for field in _PROFILE_BINDING_FIELDS
    }
    encoded = json.dumps(endpoint, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    return {
        'schema': 1,
        'fingerprint': hashlib.sha256(encoded).hexdigest(),
        'endpoint': endpoint,
    }


def assert_profile_binding(profile, job_dir: str, action: str,
                           manifest: dict | None = None, *,
                           allow_legacy_read: bool = False) -> dict:
    """Fail closed when a remote action targets a job owned by another server.

    Scheduler job ids and remote paths are only meaningful inside the cluster
    recorded in ``job.yaml``.  Letting the UI-selected profile override that
    identity could download unrelated files, mutate a foreign work directory,
    or even cancel an unrelated same-numbered job on another scheduler.
    """
    m = manifest if manifest is not None else manifest_mod.load_manifest(job_dir)
    if m is None:
        raise ValueError(f'{action}失败：作业目录缺可读 job.yaml')
    expected = str(getattr(profile, 'name', '') or '').strip()
    actual = str(m.get('cluster') or '').strip()
    if not actual:
        raise ValueError(f'{action}失败：作业尚未绑定服务器，不能使用「{expected}」执行远程操作')
    if not expected or actual != expected:
        raise ValueError(
            f'{action}失败：作业属于服务器「{actual}」，当前选择的是「{expected}」；'
            '为防止操作错误服务器，已阻止本次操作')
    stored = m.get('cluster_binding')
    stored_fingerprint = (str(stored.get('fingerprint') or '').strip()
                          if isinstance(stored, dict) else '')
    if not stored_fingerprint:
        if allow_legacy_read and stored is None:
            return m
        raise ValueError(
            f'{action}失败：旧作业缺服务器端点绑定，不能仅凭同名 profile 执行远程操作；'
            '请先通过显式认领/重新绑定流程核验服务器后再操作')
    current = profile_binding(profile)
    if stored_fingerprint != current['fingerprint']:
        raise ValueError(
            f'{action}失败：服务器「{expected}」的连接端点已与作业提交时不同'
            '（主机/端口/用户/调度器/跳板机/远程根目录之一已改变）；'
            '为防止误操作同名的另一台服务器，已阻止本次操作')
    return m


def _environment_identity(value: dict) -> tuple[str, str, str, str]:
    evidence = value.get('evidence') or {}
    return (
        str(value.get('engine') or '').strip().lower(),
        str(value.get('vasp_version') or '').strip(),
        str(value.get('build_identity') or '').strip(),
        str(evidence.get('sha256') or '').strip().lower(),
    )


def _planned_execution_environment(profile) -> dict | None:
    """Validate the profile's separate scientific build attestation.

    Endpoint identity remains in ``cluster_binding`` and is deliberately not
    folded into the scientific build identity.
    """
    return from_cluster_profile(profile)


def _execution_environment_issues(profile, manifest: dict | None) -> list[str]:
    if _job_engine(manifest) != 'vasp':
        return []
    try:
        planned = _planned_execution_environment(profile)
    except ValueError as exc:
        return [f'集群 VASP 版本/编译环境证据不完整：{exc}']
    inputs = (manifest or {}).get('inputs') or {}
    current = inputs.get('execution_environment') if isinstance(inputs, dict) else None
    if current is None:
        return []
    try:
        authoritative = validate_execution_environment(current)
    except ValueError as exc:
        return [f'job.yaml 的 VASP 执行环境证据无效：{exc}']
    if planned is None:
        return [
            'job.yaml 已绑定 VASP 版本/编译身份，但当前集群 profile 没有可核验的'
            '对应环境证据；为防止方法漂移，已拒绝提交']
    if _environment_identity(authoritative) != _environment_identity(planned):
        return [
            'job.yaml 已绑定的 VASP 版本/编译身份与当前集群 profile 证据冲突；'
            '为防止方法漂移，已拒绝提交']
    return []


def _bind_execution_environment_locked(job_dir: str, profile,
                                       manifest: dict | None = None) -> dict:
    """Bind trusted profile evidence while the caller owns the job lock."""
    item = manifest if manifest is not None else manifest_mod.load_manifest(job_dir)
    if item is None:
        raise ValueError('作业目录缺可读 job.yaml，无法绑定执行环境')
    if _job_engine(item) != 'vasp':
        return item
    issues = _execution_environment_issues(profile, item)
    if issues:
        raise ValueError('；'.join(issues))
    planned = _planned_execution_environment(profile)
    if planned is None:
        return item
    inputs = item.setdefault('inputs', {})
    current = inputs.get('execution_environment')
    if current is not None:
        # Validation and equality were checked above.  Preserve the original
        # authoritative record byte-for-byte on an idempotent replay.
        return item
    inputs['execution_environment'] = planned
    manifest_mod.save_manifest(job_dir, item)
    return item


def bind_execution_environment(job_dir: str, profile) -> dict:
    """Atomically bind a profile's VASP build evidence before reuse advice.

    This public entry point owns the per-job lock.  ``submit_job`` already owns
    that lock and therefore calls the private ``*_locked`` helper instead.
    Rebinding the same identity is idempotent; conflicting authority fails
    closed without changing ``job.yaml``.
    """
    with job_operation(job_dir, '绑定 VASP 执行环境'):
        return _bind_execution_environment_locked(job_dir, profile)


def current_attempt_token(m: dict | None) -> str:
    """Return a stable token for the manifest's current scheduler attempt.

    New attempts persist the token.  Legacy and continuation attempts derive
    the same value deterministically, allowing final fetch evidence to bind to
    one scheduler job without rewriting old audit history.
    """
    m = m or {}
    job_id = str(m.get('scheduler_job_id') or '')
    attempts = list(m.get('attempts') or [])
    attempt = next((item for item in reversed(attempts)
                    if isinstance(item, dict)
                    and str(item.get('job_id') or '') == job_id), {})
    persisted = str((attempt or {}).get('attempt_token') or '').strip()
    if persisted:
        return persisted
    binding = m.get('cluster_binding') or {}
    payload = {
        'job_id': job_id,
        'remote_dir': str(m.get('remote_dir') or ''),
        'cluster': str(m.get('cluster') or ''),
        'cluster_fingerprint': (str(binding.get('fingerprint') or '')
                                if isinstance(binding, dict) else ''),
        'attempt_n': (attempt or {}).get('n'),
        'attempt_at': str((attempt or {}).get('at') or ''),
        'attempt_action': str((attempt or {}).get('action') or
                              (attempt or {}).get('result') or ''),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def public_attempt_id(m) -> str:
    """只向浏览器公开代次摘要，旧清单中的 attempt_token 可能含有私有信息。"""
    try:
        job_id = m.get('scheduler_job_id')
        if type(job_id) not in (str, int) or not str(job_id or '').strip():
            return ''
        return hashlib.sha256(current_attempt_token(m).encode('utf-8')).hexdigest()
    except Exception:  # 损坏或缺失的清单不能提供可确认的取消目标。
        return ''


def _engine_command_template(profile, engine: str) -> str:
    """Select one engine's configured command without unsafe cross-fallback.

    ``vasp_cmd`` remains the fallback for VASP only.  Non-VASP engines must
    have their own entry in ``engine_commands`` and can therefore never run a
    stale ``vasp_std`` line by accident.
    """
    raw = getattr(profile, 'engine_commands', {}) or {}
    commands = {}
    if isinstance(raw, dict):
        commands = {str(key).strip().lower(): str(value or '').strip()
                    for key, value in raw.items()}
    command = commands.get(engine, '')
    if engine == 'vasp' and not command:
        command = str(getattr(profile, 'vasp_cmd', '') or '').strip()
    return command


def _missing_command_message(profile, engine: str) -> str:
    label = _ENGINE_LABELS.get(engine, engine or '未知引擎')
    if engine == 'vasp':
        return (
            f'集群「{getattr(profile, "name", "")}」未配置 VASP 执行命令；'
            '请填写 vasp_cmd（旧配置继续兼容）或 engine_commands.vasp。')
    example = _ENGINE_COMMAND_EXAMPLES.get(engine, '<完整执行命令>')
    return (
        f'集群「{getattr(profile, "name", "")}」未配置 {label} 执行命令；'
        f'请在 engine_commands.{engine} 中填写，例如「{example}」。'
        '为防止误算，系统不会用 VASP 命令代替。')


def _declared_input_files(job_dir: str, m: dict | None) -> tuple[list[str], list[str]]:
    """Resolve and validate the files uploaded for one manifest.

    VASP consumes the shared task/INCAR-aware scientific closure; NEB image
    paths are the only supported nested names.  Other engines consume their
    explicit ``inputs.files`` closure.  Escapes, links and reserved journal
    files are rejected before any SSH operation.
    """
    engine = _job_engine(m)
    if m is None:
        # Preserve the established diagnostics for a directory with no
        # manifest; preflight will separately report the missing job.yaml.
        return [], ['作业目录缺 INCAR/POSCAR/KPOINTS/POTCAR(先在生成页产出四件套)']
    closure = resolve_input_closure(job_dir, m)
    names = list(closure.get('requirements') or {})
    reasons = closure.get('requirements') or {}
    errs: list[str] = []
    for name in closure.get('missing') or []:
        reason = str(reasons.get(name) or '清单声明/闭包校验')
        if str(name).startswith(('invalid input declaration:',
                                 'invalid required input:')):
            errs.append(f'作业清单输入文件名非法：{name}')
            continue
        if engine == 'vasp':
            errs.append(f'作业目录缺或无法安全读取 {name}（{reason} 的必需输入）')
        else:
            errs.append(
                f'{_ENGINE_LABELS.get(engine, engine)} 输入闭包不完整：{name}（{reason}）')
    names = [name for name in names if name in (closure.get('files') or {})]
    if not names and not errs:
        errs.append('作业清单没有可上传的输入文件')
    return names, errs


def _local_vasp_icharg(job_dir: str) -> int | None:
    """读取本地 INCAR 的 ICHARG；提交/续算文件契约只以实际输入为准。"""
    try:
        from vcstudio.generate.incar_builder import parse_incar
        with open(os.path.join(job_dir, 'INCAR'), 'r', encoding='utf-8',
                  errors='replace') as handle:
            value = parse_incar(handle.read()).get('ICHARG')
        return int(value) if not isinstance(value, bool) else None
    except (OSError, TypeError, ValueError):
        return None


def _primary_input(engine: str, names: list[str]) -> str:
    """Choose the main file used by ``{input}``/``{stem}`` placeholders."""
    try:
        return get_run_contract(engine).primary_input(names)
    except ValueError:
        return names[0] if names else ''


def _engine_task(m: dict | None, job_dir: str | None = None) -> str | None:
    """Resolve a non-VASP task from manifest evidence, then its local input."""
    m = m or {}
    inputs = m.get('inputs') or {}
    if not isinstance(inputs, dict):
        inputs = {}
    raw = (inputs.get('gaussian_task') or inputs.get('task')
           or (m.get('task_type') if m.get('task_type') != 'quick' else None))
    if raw:
        return str(raw).strip().lower()
    if job_dir:
        try:
            from vcstudio.engines import get_backend
            return get_backend(_job_engine(m)).infer_task(job_dir)
        except (OSError, TypeError, ValueError):
            return None
    return None


def _non_vasp_input_contract_issues(engine: str, job_dir: str, names: list[str]) -> list[str]:
    """Run the engine checker before any SSH action."""
    try:
        from vcstudio.engines import get_backend
        contract = get_run_contract(engine)
        primary = contract.primary_input(names)
        issues = []
        if not primary or not primary.lower().endswith(contract.input_suffixes):
            issues.append(
                f'{_ENGINE_LABELS.get(engine, engine)} 清单没有受支持的主输入'
                f'({"/".join(contract.input_suffixes)})。')
        issues.extend(str(item) for item in get_backend(engine).check_inputs(job_dir))
        return issues
    except (OSError, TypeError, ValueError) as exc:
        return [f'{_ENGINE_LABELS.get(engine, engine)} 输入检查失败：{exc}']


def _render_engine_command(profile, engine: str, names: list[str],
                           job_name: str) -> str:
    """Render the small, documented placeholder set in an engine command.

    Unknown braces (including shell ``${VAR}``) are deliberately untouched.
    Filenames are shell-quoted before insertion.
    """
    command = _engine_command_template(profile, engine)
    if not command:
        return ''
    primary = _primary_input(engine, names)
    if ('{input}' in command or '{stem}' in command) and not primary:
        raise ValueError(
            f'{_ENGINE_LABELS.get(engine, engine)} 执行命令使用了 '
            '{input}/{stem}，但 job.yaml 没有可用的 inputs.files。')
    try:
        ppn = int(getattr(profile, 'ppn', 0) or 0)
    except (TypeError, ValueError):
        ppn = 0
    try:
        nodes = int(getattr(profile, 'nodes', 1) or 1)
    except (TypeError, ValueError):
        nodes = 1
    values = {
        'engine': engine,
        'input': shlex.quote(primary) if primary else '',
        'stem': shlex.quote(os.path.splitext(primary)[0]) if primary else '',
        'job_name': shlex.quote(job_name),
        'nodes': str(nodes),
        # 未配置核数时先保留 token；preflight/build_script_text 只在
        # 命令真正被脚本使用时报错。这样不会误伤自带运行行的旧 VASP 模板。
        'ppn': str(ppn) if ppn > 0 else '{ppn}',
        'cores': str(nodes * ppn) if ppn > 0 else '{cores}',
    }
    out = command
    for key, value in values.items():
        out = out.replace('{' + key + '}', value)
    return out
