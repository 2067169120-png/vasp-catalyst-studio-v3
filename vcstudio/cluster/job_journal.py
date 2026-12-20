"""记录提交、续算和取消的执行证据，重启后根据本地事实重放或要求人工确认。

这里只读写已持锁的作业目录，不发起任何集群命令。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time

from vcstudio.shared import manifest as manifest_mod

from .execution_plan import public_attempt_id
from .job_operations import _canonical_job_dir

_SUBMISSION_RECOVERY_FILE = '.vcstudio-submit-recovery.json'
_SUBMISSION_RECOVERY_SCHEMA = 1
_JOB_ACTION_JOURNAL_FILE = '.vcstudio-job-actions.json'
_JOB_ACTION_JOURNAL_SCHEMA = 1
_JOB_ACTION_STATUSES = {
    'prepared', 'remote_accepted', 'succeeded', 'failed', 'unknown_remote_outcome',
}
_JOB_ACTION_UNRESOLVED = {'prepared', 'remote_accepted', 'unknown_remote_outcome'}
_CORRECTION_JOURNAL_SCHEMA = 'vcstudio.correction-journal-link/v1'


class UnknownRemoteSubmission(RuntimeError):
    """A scheduler may have accepted a job whose local identity is not durable."""

    code = 'unknown_remote_submission'
    busy = False
    requires_manual_recovery = True

    def __init__(self, message, *, recovery_status='unknown_remote_submission',
                 scheduler_job_id=''):
        super().__init__(message)
        self.recovery_status = str(recovery_status or 'unknown_remote_submission')
        self.scheduler_job_id = str(scheduler_job_id or '')


class UnknownRemoteJobOperation(RuntimeError):
    """A continue/cancel command may have reached the scheduler but is unresolved."""

    code = 'unknown_remote_job_operation'
    busy = False
    requires_manual_recovery = True

    def __init__(self, message, *, action='', recovery_status='unknown_remote_outcome',
                 scheduler_job_id=''):
        super().__init__(message)
        self.action = str(action or '')
        self.recovery_status = str(recovery_status or 'unknown_remote_outcome')
        self.scheduler_job_id = str(scheduler_job_id or '')


class ReplayedJobOperationFailure(RuntimeError):
    """A durable operation key already has a terminal failed result."""

    code = 'job_operation_failed'
    busy = False
    requires_manual_recovery = False
    replayed = True


def _fsync_directory(path: str) -> None:
    try:
        flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
        descriptor = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _valid_sha256(value) -> str:
    digest = str(value or '').strip().lower()
    return digest if re.fullmatch(r'[0-9a-f]{64}', digest) else ''


def _submission_recovery_path(job_dir) -> str:
    return os.path.join(_canonical_job_dir(job_dir), _SUBMISSION_RECOVERY_FILE)


def _durable_json_write(path: str, payload: dict) -> None:
    parent = os.path.dirname(path)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f'.{os.path.basename(path)}.', suffix='.tmp', dir=parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'))
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(parent)
    finally:
        try:
            os.remove(temporary)
        except FileNotFoundError:
            pass


def _read_submission_recovery(job_dir) -> dict | None:
    path = _submission_recovery_path(job_dir)
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        raise UnknownRemoteSubmission(
            '提交恢复记录不可读；为避免重复提交，必须人工核对调度器后再处理。',
            recovery_status='invalid_recovery_journal') from exc
    valid_statuses = {
        'preparing', 'submitting', 'remote_accepted',
        'unknown_remote_submission',
    }
    neb_hashes = payload.get('neb_image_poscar_sha256') \
        if isinstance(payload, dict) else None
    neb_hashes_valid = (
        neb_hashes is None
        or (isinstance(neb_hashes, dict) and 3 <= len(neb_hashes) <= 1000
            and all(re.fullmatch(r'[0-9]{2,4}', str(key or ''))
                    and re.fullmatch(r'[0-9a-f]{64}', str(value or ''))
                    for key, value in neb_hashes.items())
            and list(neb_hashes) == [
                f'{index:02d}' for index in range(len(neb_hashes))]))
    if (not isinstance(payload, dict)
            or payload.get('schema') != _SUBMISSION_RECOVERY_SCHEMA
            or not isinstance(payload.get('status'), str)
            or payload.get('status') not in valid_statuses
            or not isinstance(payload.get('transaction_id'), str)
            or not payload.get('transaction_id')
            or (payload.get('incar_sha256') is not None
                and re.fullmatch(
                    r'[0-9a-f]{64}', str(payload.get('incar_sha256') or ''))
                is None)
            or not neb_hashes_valid):
        raise UnknownRemoteSubmission(
            '提交恢复记录无效；为避免重复提交，必须人工核对调度器后再处理。',
            recovery_status='invalid_recovery_journal')
    return payload


def _write_submission_recovery(job_dir, payload: dict) -> None:
    _durable_json_write(_submission_recovery_path(job_dir), payload)


def _clear_submission_recovery(job_dir) -> None:
    path = _submission_recovery_path(job_dir)
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    _fsync_directory(os.path.dirname(path))


def _job_action_journal_path(job_dir) -> str:
    return os.path.join(_canonical_job_dir(job_dir), _JOB_ACTION_JOURNAL_FILE)


def _validate_job_action_key(value) -> str:
    key = str(value or '').strip()
    if key and (len(key) > 128
                or not re.fullmatch(r'[A-Za-z0-9_.:-]{12,128}', key)):
        raise ValueError('无效的作业操作请求标识')
    return key


def _validate_correction_binding(value, *, idempotency_key='') -> dict | None:
    if value is None:
        return None
    required = {
        'schema', 'correction_id', 'intent_record_hash', 'plan_id',
        'plan_token_sha256', 'job_id', 'ledger_job_id', 'manifest_job_id',
        'cas_anchor_sha256', 'idempotency_key',
    }
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError('续算 correction journal 绑定无效')
    if value.get('schema') != _CORRECTION_JOURNAL_SCHEMA:
        raise ValueError('续算 correction journal schema 无效')
    if not re.fullmatch(r'[0-9a-f]{24}', str(value.get('correction_id') or '')):
        raise ValueError('续算 correction id 无效')
    for name in ('intent_record_hash', 'plan_id', 'plan_token_sha256',
                 'cas_anchor_sha256'):
        if not re.fullmatch(r'[0-9a-f]{64}', str(value.get(name) or '')):
            raise ValueError(f'续算 correction {name} 无效')
    for name in ('job_id', 'ledger_job_id', 'manifest_job_id'):
        if (not isinstance(value.get(name), str) or not value[name]
                or len(value[name]) > 160):
            raise ValueError(f'续算 correction {name} 无效')
    key = _validate_job_action_key(value.get('idempotency_key'))
    if not key or idempotency_key and key != idempotency_key:
        raise ValueError('续算 correction 与操作请求标识不一致')
    if value['job_id'] != value['ledger_job_id']:
        raise ValueError('续算 correction 与台账身份不一致')
    return dict(value)


def _empty_job_action_journal() -> dict:
    return {'schema': _JOB_ACTION_JOURNAL_SCHEMA, 'operations': []}


def _job_action_request_sha256(payload: dict) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _read_job_action_journal(job_dir) -> dict:
    """Read and validate the durable continue/cancel operation ledger.

    An unreadable journal is never treated as empty: doing so after a crash
    could repeat a scheduler mutation whose result was already accepted.
    """
    path = _job_action_journal_path(job_dir)
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return _empty_job_action_journal()
    except (OSError, ValueError, RecursionError) as exc:
        raise UnknownRemoteJobOperation(
            '作业远端操作 journal 不可读；为避免重复续算/取消，必须人工核对调度器。',
            recovery_status='invalid_journal') from exc
    operations = payload.get('operations') if isinstance(payload, dict) else None
    valid = (payload.get('schema') == _JOB_ACTION_JOURNAL_SCHEMA
             if isinstance(payload, dict) else False)
    valid = valid and isinstance(operations, list)
    if valid:
        for record in operations:
            if (not isinstance(record, dict)
                    or not isinstance(record.get('transaction_id'), str)
                    or not record.get('transaction_id')
                    or not isinstance(record.get('action'), str)
                    or record.get('action') not in {
                        'continue', 'tune_continue', 'cancel'}
                    or not isinstance(record.get('status'), str)
                    or record.get('status') not in _JOB_ACTION_STATUSES
                    or not isinstance(record.get('source_job_id'), str)
                    or ('target_attempt_id' in record
                        and (not isinstance(record['target_attempt_id'], str)
                             or not re.fullmatch(r'[0-9a-f]{64}', record['target_attempt_id'])))
                    or record.get('idempotency_key') is not None
                    and not isinstance(record.get('idempotency_key'), str)
                    or record.get('request_sha256') is not None
                    and (not isinstance(record.get('request_sha256'), str)
                         or not re.fullmatch(
                             r'[0-9a-f]{64}', record['request_sha256']))
                    or record.get('intent_sha256') is not None
                    and (not isinstance(record.get('intent_sha256'), str)
                         or not re.fullmatch(
                             r'[0-9a-f]{64}', record['intent_sha256']))
                    or record.get('request') is not None
                    and not isinstance(record.get('request'), dict)):
                valid = False
                break
            request = record.get('request')
            request_digest = str(record.get('request_sha256') or '')
            if (request is not None
                    and _job_action_request_sha256(request) != request_digest):
                valid = False
                break
            try:
                _validate_correction_binding(
                    record.get('correction'),
                    idempotency_key=str(record.get('idempotency_key') or ''))
            except ValueError:
                valid = False
                break
    if not valid:
        raise UnknownRemoteJobOperation(
            '作业远端操作 journal 无效；为避免重复续算/取消，必须人工核对调度器。',
            recovery_status='invalid_journal')
    return payload


def _write_job_action_journal(job_dir, payload: dict) -> None:
    _durable_json_write(_job_action_journal_path(job_dir), payload)


def _job_action_attempt(manifest: dict | None, *, action: str,
                        transaction_id: str = '', idempotency_key: str = '') -> dict | None:
    """Match one action, even when only the manifest survives a restart."""
    if not transaction_id and not idempotency_key:
        return None
    attempts = (manifest or {}).get('attempts') if isinstance(manifest, dict) else None
    if not isinstance(attempts, list):
        return None
    expected_action = {
        'continue': 'contcar_restart',
        'tune_continue': 'incar_tuned_restart',
        'cancel': 'cancel',
        'submit': '',  # Initial submissions have no action field.
    }[action]
    for attempt in reversed(attempts):
        if not isinstance(attempt, dict):
            continue
        same_action = (attempt.get('action') or '') == expected_action
        if idempotency_key and str(attempt.get('idempotency_key') or '') == idempotency_key:
            if not same_action:
                raise ValueError('同一作业操作请求标识不能用于不同的远端动作')
            return attempt
        if (same_action and transaction_id
                and str(attempt.get('operation_transaction_id') or '') == transaction_id):
            return attempt
    return None


def _current_scheduler_attempt(manifest: dict | None) -> dict | None:
    """Return the newest attempt that owns the manifest's current scheduler id."""
    current_job_id = str((manifest or {}).get('scheduler_job_id') or '')
    attempts = (manifest or {}).get('attempts') if isinstance(manifest, dict) else None
    if not current_job_id or not isinstance(attempts, list):
        return None
    return next((
        attempt for attempt in reversed(attempts)
        if isinstance(attempt, dict)
        and str(attempt.get('job_id') or '') == current_job_id
    ), None)


def _job_action_replay(manifest: dict, action: str, evidence: dict) -> dict:
    replay = dict(manifest)
    replay[f'_{action}_replayed'] = True
    if action == 'cancel':
        replay['_cancelled_job_id'] = str(
            evidence.get('target_job_id') or evidence.get('source_job_id') or '')
    return replay


def _job_action_generation_matches(manifest: dict, record: dict,
                                   evidence: dict | None) -> bool:
    if not evidence:
        return False
    if record.get('action') in {'continue', 'tune_continue'}:
        if (str(record.get('request_sha256') or '') !=
                str(evidence.get('operation_request_sha256') or '')):
            return False
        if (str(record.get('intent_sha256') or '') !=
                str(evidence.get('operation_intent_sha256') or '')):
            return False
    current = str(manifest.get('scheduler_job_id') or '')
    if record.get('action') in {'continue', 'tune_continue'}:
        expected = str(record.get('result_job_id') or evidence.get('job_id') or '')
        current_attempt = _current_scheduler_attempt(manifest)
        record_transaction = str(record.get('transaction_id') or '')
        evidence_transaction = str(
            evidence.get('operation_transaction_id') or '')
        authority = manifest.get('execution_authority')
        authority_transaction = (
            str(authority.get('transaction_id') or '')
            if isinstance(authority, dict) else '')
        authority_incar = (
            _valid_sha256(authority.get('current_incar_sha256'))
            if isinstance(authority, dict) else '')
        evidence_incar = _valid_sha256(evidence.get('incar_sha256'))
        authority_job_id = (
            str(authority.get('scheduler_job_id') or '')
            if isinstance(authority, dict) else '')
        current_attempt_token = str(
            (current_attempt or {}).get('attempt_token') or '')
        evidence_attempt_token = str(evidence.get('attempt_token') or '')
        if (not current_attempt or current_attempt is not evidence
                or not record_transaction
                or record_transaction != evidence_transaction
                or authority_transaction != record_transaction
                or authority_job_id != current
                or not authority_incar
                or authority_incar != evidence_incar
                or not current_attempt_token
                or current_attempt_token != evidence_attempt_token):
            return False
        request = record.get('request')
        binding = manifest.get('cluster_binding')
        cluster_fingerprint = (
            str(binding.get('fingerprint') or '')
            if isinstance(binding, dict) else '')
        expected_profile = ''
        expected_remote = ''
        if isinstance(request, dict):
            expected_profile = str(request.get('profile_fingerprint') or '')
            expected_remote = str(request.get('remote_dir_sha256') or '')
        expected_profile = expected_profile or str(
            evidence.get('profile_fingerprint') or '')
        expected_remote = expected_remote or str(
            evidence.get('remote_dir_sha256') or '')
        actual_remote = hashlib.sha256(
            str(manifest.get('remote_dir') or '').encode('utf-8')).hexdigest()
        if (not expected_profile or cluster_fingerprint != expected_profile
                or not expected_remote or actual_remote != expected_remote):
            return False
    else:
        expected = str(record.get('source_job_id') or
                       evidence.get('target_job_id') or '')
        if (expected != str(evidence.get('target_job_id') or '')
                or evidence.get('result') != 'cancelled'
                or ('target_attempt_id' in record
                    and record['target_attempt_id'] != evidence.get('target_attempt_id'))
                or ('target_attempt_id' in evidence
                    and evidence['target_attempt_id'] != public_attempt_id(manifest))):
            return False
        # A cancellation records target_job_id, never a new scheduler attempt.
        # Any later launch supersedes it even if the scheduler reused the id.
        for attempt in reversed(manifest.get('attempts') or []):
            if attempt is evidence:
                break
            if isinstance(attempt, dict) and attempt.get('job_id'):
                return False
    return bool(expected and current == expected)


def _job_action_unknown(record: dict, *, message: str | None = None):
    action = str(record.get('action') or '')
    label = {
        'continue': '续算',
        'tune_continue': '改参续算',
        'cancel': '取消',
    }.get(action, '远端操作')
    status = str(record.get('status') or 'unknown_remote_outcome')
    job_id = str(record.get('result_job_id') or record.get('source_job_id') or '')
    raise UnknownRemoteJobOperation(
        message or f'上次{label}的远端结果尚未安全落盘；已禁止自动重试，请人工核对调度器。',
        action=action, recovery_status=status, scheduler_job_id=job_id)


def _reconcile_job_action(job_dir, manifest: dict, action: str,
                          idempotency_key: str, *,
                          intent_sha256: str = '',
                          correction_binding: dict | None = None) -> dict | None:
    """Replay one completed key or reject every unresolved remote outcome."""
    expected_correction = _validate_correction_binding(
        correction_binding, idempotency_key=idempotency_key)
    journal = _read_job_action_journal(job_dir)
    changed = False
    for record in journal['operations']:
        if record.get('status') not in _JOB_ACTION_UNRESOLVED:
            continue
        if record.get('correction') != expected_correction:
            _job_action_unknown(
                record,
                message='未完成的远端操作与 correction intent 不一致；'
                '已禁止重放或再次提交。')
        evidence = _job_action_attempt(
            manifest, action=str(record.get('action') or ''),
            transaction_id=str(record.get('transaction_id') or ''))
        if (record.get('status') == 'remote_accepted'
                and _job_action_generation_matches(manifest, record, evidence)):
            # The manifest replacement is authoritative.  A crash while marking
            # the journal terminal can be reconciled without another scheduler call.
            record['status'] = 'succeeded'
            record['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
            changed = True
            continue
        _job_action_unknown(record)
    if changed:
        try:
            _write_job_action_journal(job_dir, journal)
        except OSError:
            # The manifest already proves the exact transaction.  Retaining the
            # remote_accepted record remains safe and will be reconciled again.
            pass

    if idempotency_key:
        matches = [record for record in journal['operations']
                   if str(record.get('idempotency_key') or '') == idempotency_key]
        if matches:
            record = matches[-1]
            if record.get('action') != action:
                raise ValueError('同一作业操作请求标识不能用于不同的远端动作')
            stored_intent = str(record.get('intent_sha256') or '')
            if intent_sha256 and stored_intent != intent_sha256:
                subject = ('改参续算内容' if action == 'tune_continue'
                           else '续算授权内容')
                raise ValueError(f'同一作业操作请求标识不能用于不同的{subject}')
            if record.get('correction') != expected_correction:
                _job_action_unknown(
                    record,
                    message='远端操作 journal 与 correction intent 不一致；'
                    '已禁止重放或再次提交。')
            status = record.get('status')
            if status == 'failed':
                raise ReplayedJobOperationFailure(
                    str(record.get('message') or '远端作业操作失败'))
            if status == 'succeeded':
                evidence = _job_action_attempt(
                    manifest, action=action,
                    transaction_id=str(record.get('transaction_id') or ''))
                if not _job_action_generation_matches(manifest, record, evidence):
                    _job_action_unknown(
                        record,
                        message='远端操作 journal 与当前作业代次不一致；'
                        '已禁止用旧请求重放，请刷新后重新确认。')
                return _job_action_replay(manifest, action, evidence)

        # A successfully committed manifest remains sufficient if a user or
        # maintenance tool removed only the bounded terminal journal history.
        evidence = _job_action_attempt(
            manifest, action=action, idempotency_key=idempotency_key)
        if evidence:
            evidence_intent = str(evidence.get('operation_intent_sha256') or '')
            if intent_sha256 and evidence_intent != intent_sha256:
                subject = ('改参续算内容' if action == 'tune_continue'
                           else '续算授权内容')
                raise ValueError(f'同一作业操作请求标识不能用于不同的{subject}')
            if evidence.get('correction') != expected_correction:
                raise UnknownRemoteJobOperation(
                    '作业 attempt 与 correction intent 不一致；已禁止重放或再次提交。',
                    action=action, recovery_status='correction_binding_mismatch')
            fallback_record = {
                'action': action,
                'transaction_id': str(
                    evidence.get('operation_transaction_id') or ''),
                'request_sha256': str(
                    evidence.get('operation_request_sha256') or ''),
                'intent_sha256': str(
                    evidence.get('operation_intent_sha256') or ''),
                'source_job_id': str(
                    evidence.get('prev_job_id') if action in {
                        'continue', 'tune_continue'}
                    else evidence.get('target_job_id') or ''),
                'result_job_id': str(
                    evidence.get('job_id') if action in {
                        'continue', 'tune_continue'}
                    else evidence.get('target_job_id') or ''),
            }
            if _job_action_generation_matches(manifest, fallback_record, evidence):
                return _job_action_replay(manifest, action, evidence)
            _job_action_unknown(
                fallback_record,
                message='作业操作请求属于旧的调度器代次；请刷新目标列表后重新确认。')
    if action == 'cancel':
        # A new browser session generates a new request key. The durable
        # cancellation after the last launch still applies to this generation.
        current_id = str(manifest.get('scheduler_job_id') or '')
        attempts = manifest.get('attempts')
        for attempt in reversed(attempts if isinstance(attempts, list) else []):
            if not isinstance(attempt, dict):
                continue
            if attempt.get('job_id'):
                break
            if (attempt.get('action') == 'cancel'
                    and str(attempt.get('target_job_id') or '') == current_id):
                if _job_action_generation_matches(manifest, {'action': 'cancel'}, attempt):
                    return _job_action_replay(manifest, 'cancel', attempt)
                _job_action_unknown(
                    attempt, message='已有取消记录与当前作业代次不一致，请人工核对调度器。')
        # A rolled-back manifest must not make an accepted cancellation executable
        # again. Earlier launches with a recycled scheduler number may be superseded.
        for previous in reversed(journal['operations']):
            if (previous['action'] != 'cancel' or previous['status'] != 'succeeded'
                    or previous['source_job_id'] != current_id):
                continue
            evidence = _job_action_attempt(
                manifest, action='cancel', transaction_id=previous['transaction_id'])
            if not evidence and (not previous.get('target_attempt_id')
                                 or previous['target_attempt_id'] == public_attempt_id(manifest)):
                _job_action_unknown(
                    previous, message='取消已成功但清单缺少对应记录，请人工核对调度器。')
            break
    return None


def _start_job_action(job_dir, action: str, idempotency_key: str,
                      source_job_id: str, *, request: dict | None = None,
                      request_sha256: str = '', intent_sha256: str = '',
                      correction_binding: dict | None = None,
                      target_attempt_id: str = '') -> dict:
    correction = _validate_correction_binding(
        correction_binding, idempotency_key=idempotency_key)
    journal = _read_job_action_journal(job_dir)
    # Reconciliation should have rejected every unresolved record.  Re-check
    # before writing so this helper is safe if used by a future caller directly.
    unresolved = [record for record in journal['operations']
                  if record.get('status') in _JOB_ACTION_UNRESOLVED]
    if unresolved:
        _job_action_unknown(unresolved[-1])
    terminal = [record for record in journal['operations']
                if record.get('status') in {'succeeded', 'failed'}]
    journal['operations'] = terminal[-63:]
    now = time.strftime('%Y-%m-%dT%H:%M:%S')
    record = {
        'transaction_id': os.urandom(16).hex(),
        'action': action,
        'status': 'prepared',
        'idempotency_key': idempotency_key or None,
        'source_job_id': str(source_job_id or ''),
        'result_job_id': None,
        'created_at': now,
        'updated_at': now,
        'message': None,
        'correction': correction,
    }
    if target_attempt_id:
        record['target_attempt_id'] = target_attempt_id
    if request is not None:
        record['request'] = request
        record['request_sha256'] = request_sha256
        record['intent_sha256'] = intent_sha256
    journal['operations'].append(record)
    _write_job_action_journal(job_dir, journal)
    return record


def replay_repair_continuation_locked(job_dir, idempotency_key: str,
                                      correction_binding: dict) -> dict | None:
    """Replay exact durable continuation evidence without any remote seam.

    The caller must hold :func:`job_operation` until its correction outcome is
    durable, so the submitter journal and immutable audit pair form one local
    crash-recovery critical section.
    """
    operation_key = _validate_job_action_key(idempotency_key)
    binding = _validate_correction_binding(
        correction_binding, idempotency_key=operation_key)
    manifest = manifest_mod.load_manifest(job_dir)
    if manifest is None:
        raise ValueError('作业目录缺 job.yaml，无法重放修复审计')
    if str(binding.get('manifest_job_id') or '') != str(
            manifest.get('job_id') or binding.get('ledger_job_id') or ''):
        raise UnknownRemoteJobOperation(
            'job.yaml 与 correction intent 身份不一致；已禁止重放。',
            action='continue', recovery_status='correction_binding_mismatch')
    replay = _reconcile_job_action(
        job_dir, manifest, 'continue', operation_key,
        correction_binding=binding)
    if replay is None or not replay.get('_continue_replayed'):
        return None
    return replay


def _update_job_action(job_dir, record: dict, status: str, **fields) -> None:
    journal = _read_job_action_journal(job_dir)
    transaction_id = str(record.get('transaction_id') or '')
    stored = next((item for item in journal['operations']
                   if item.get('transaction_id') == transaction_id), None)
    if stored is None:
        raise OSError('作业远端操作 journal 丢失当前事务')
    stored.update(fields)
    stored['status'] = status
    stored['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
    if status in {'succeeded', 'failed'}:
        stored['finished_at'] = stored['updated_at']
    _write_job_action_journal(job_dir, journal)
    record.update(stored)


def _mark_job_action_unknown(job_dir, record: dict, message: str) -> None:
    try:
        _update_job_action(
            job_dir, record, 'unknown_remote_outcome', message=str(message or ''))
    except Exception:  # noqa: BLE001 - the fsynced prepared record is the safety gate
        pass


def _reconcile_submission_recovery(job_dir, manifest: dict | None,
                                   idempotency_key: str) -> dict | None:
    """Return an authoritative replay or fail closed on an uncertain submit."""
    recovery = _read_submission_recovery(job_dir)
    if recovery is None:
        attempt = _job_action_attempt(manifest, action='submit', idempotency_key=idempotency_key)
        if attempt is None:
            return None
        if _current_scheduler_attempt(manifest) is not attempt:
            raise UnknownRemoteSubmission(
                '提交请求与当前作业代次不一致；请刷新后重新确认。',
                recovery_status='generation_mismatch', scheduler_job_id=attempt.get('job_id'))
        replay = dict(manifest)
        replay['_submission_replayed'] = True
        return replay

    if recovery.get('status') == 'preparing':
        # The scheduler is unreachable in this phase, but the remote leaf may
        # already contain a partial upload.  Silent retry would reuse that
        # unverified directory, so require explicit operator cleanup/recovery.
        raise UnknownRemoteSubmission(
            '上次提交停在远端目录准备阶段；调度器尚未确认接收，但远端可能有半成品。'
            '请人工核对并清理后再显式恢复。',
            recovery_status='preparing')

    manifest = manifest or {}
    recovery_job_id = str(recovery.get('scheduler_job_id') or '')
    current_job_id = str(manifest.get('scheduler_job_id') or '')
    matching_attempt = _current_scheduler_attempt(manifest) or {}
    transaction_id = recovery['transaction_id']
    recorded = (
        bool(matching_attempt)
        and not matching_attempt.get('action')
        and matching_attempt.get('idempotency_key') == recovery.get('idempotency_key')
        and str(manifest.get('job_id') or '') == recovery.get('manifest_job_id')
        and manifest.get('cluster') == recovery.get('cluster')
        and manifest.get('remote_dir') == recovery.get('remote_dir')
    )
    recovered_incar_sha256 = _valid_sha256(recovery.get('incar_sha256'))
    authority = manifest.get('execution_authority') or {}
    if recovered_incar_sha256:
        # Older VASP manifests persisted the transaction only in execution_authority.
        authority_matches = (
            isinstance(authority, dict)
            and authority.get('transaction_id') == transaction_id
            and matching_attempt.get('operation_transaction_id', transaction_id) == transaction_id
            and str(authority.get('scheduler_job_id') or '') == recovery_job_id
            and _valid_sha256(matching_attempt.get('incar_sha256')) == recovered_incar_sha256
            and _valid_sha256(authority.get('current_incar_sha256')) == recovered_incar_sha256)
    elif 'operation_transaction_id' in matching_attempt:
        authority_matches = matching_attempt['operation_transaction_id'] == transaction_id
    else:
        # Legacy non-VASP jobs have no authority record. Require the exact
        # durable operation key and engine in addition to the job identity.
        engine = recovery.get('engine')
        authority_matches = bool(
            recovery.get('idempotency_key') and engine and engine != 'vasp'
            and matching_attempt.get('engine') == engine)
    recovered_neb_hashes = recovery.get('neb_image_poscar_sha256') or {}
    inputs = manifest.get('inputs')
    manifest_neb_hashes = inputs.get('image_poscar_sha256') if isinstance(inputs, dict) else None
    neb_authority_matches = (
        not recovered_neb_hashes
        or (recovered_neb_hashes == manifest_neb_hashes
            and isinstance(authority, dict)
            and authority.get('neb_image_poscar_sha256')
            == recovered_neb_hashes
            and matching_attempt.get('neb_image_poscar_sha256')
            == recovered_neb_hashes)
    )
    if (recovery.get('status') == 'remote_accepted' and recovery_job_id
            and current_job_id == recovery_job_id and recorded
            and authority_matches and neb_authority_matches):
        if idempotency_key != str(recovery.get('idempotency_key') or ''):
            raise ValueError('提交请求标识与已受理的事务不一致，请核对原作业')
        # Crash/cleanup failure after the manifest replacement: the canonical
        # manifest already carries the exact remote identity, so cleanup and
        # replay are safe without another scheduler call.
        try:
            _clear_submission_recovery(job_dir)
        except OSError:
            # A stale journal is safe once the same remote identity is durable
            # in job.yaml; keep returning the authoritative current state.
            pass
        replay = dict(manifest)
        replay['_submission_replayed'] = True
        return replay

    raise UnknownRemoteSubmission(
        '上次提交的远端结果尚未安全写入本地；已禁止自动重试，请人工核对调度器。',
        recovery_status=str(recovery.get('status') or 'unknown_remote_submission'),
        scheduler_job_id=recovery_job_id)
