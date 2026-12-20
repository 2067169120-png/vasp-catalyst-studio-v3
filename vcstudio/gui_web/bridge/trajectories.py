"""轨迹取帧、修复预览及确认后的续算。"""
from __future__ import annotations

import copy
import inspect
import os
import re

from .job_actions import JobActions


class Trajectories:
    """轨迹取帧、修复预览及确认后的续算。"""
    # ── 结构—轨迹—诊断播放器（opaque job/frame token only）──────────────
    _TRAJECTORY_DENIED_FIELDS = frozenset({
        'path', 'paths', 'local_path', 'source_path', 'job_dir', 'remote_dir',
        'directory', 'directories', 'command', 'command_line', 'shell_command',
        'argv', 'stdout', 'stderr', 'password', 'passwd', 'secret', 'secrets',
        'credential', 'credentials', 'authorization', 'api_key', 'access_key',
        'private_key', 'ssh_private_key', 'token', 'api_token', 'access_token',
        'refresh_token', 'auth_token', 'environment', 'env',
    })

    @classmethod
    def _trajectory_denied_field(cls, field):
        normalized = str(field or '').strip().lower().replace('-', '_')
        if normalized in cls._TRAJECTORY_DENIED_FIELDS:
            return True
        if (normalized.endswith('_token')
                and normalized not in {
                    'session_token', 'frame_token', 'plan_token'}):
            return True
        compact = re.sub(r'[^a-z0-9]', '', normalized)
        if compact in {
                'path', 'paths', 'jobdir', 'remotedir', 'command', 'commandline',
                'shellcommand', 'password', 'passwd', 'secret', 'secrets',
                'credential', 'credentials', 'authorization', 'apikey',
                'accesskey', 'privatekey', 'sshprivatekey', 'token', 'apitoken',
                'accesstoken', 'refreshtoken', 'authtoken', 'environment', 'env'}:
            return True
        return normalized.endswith((
            '_path', '_paths', '_dir', '_dirs', '_directory', '_directories',
            '_command', '_password', '_passwd', '_secret', '_private_key',
            '_credential', '_credentials',
        ))

    @classmethod
    def _trajectory_public_text(cls, value, *, field=''):
        text = cls._workspace_public_text(value, limit=8000)
        text = re.sub(
            r'-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----.*?'
            r'(?:-----END(?: [A-Z0-9]+)* PRIVATE KEY-----|$)',
            '<redacted-private-key>', text, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(
            r'(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@',
            r'\1<redacted-credentials>@', text)
        text = re.sub(
            r'(?i)\b(?:bearer\s+|sk-|ghp_|github_pat_|xox[baprs]-)'
            r'[A-Za-z0-9._~+\-/=]+', '<redacted-secret>', text)
        text = re.sub(
            r'(?i)\b(?:password|passwd|secret|credential|authorization|token|'
            r'api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|'
            r'private[\s_-]?key)'
            r'\s*[:=]\s*(?:"[^"]*"|\'[^\']*\'|\S+)',
            '<redacted-secret>', text)
        if str(field or '').lower() != 'xyz' and re.search(
                r'(?i)(?<![A-Za-z0-9_])(?:qsub|sbatch|srun|ssh|scp|rsync|'
                r'mpirun|mpiexec|vasp_std|vasp_gam|vasp_ncl|rm|cp|mv|cd)'
                r'(?:\s|$)', text):
            return '<redacted-command>'
        return text

    @classmethod
    def _trajectory_public_value(cls, value, *, field='', _seen=None, _depth=0):
        """Recursively project every trajectory success/failure DTO to public data."""
        if _depth > 32:
            return '<redacted-overdeep-value>'
        if _seen is None:
            _seen = set()
        if isinstance(value, dict):
            identity = id(value)
            if identity in _seen:
                return '<redacted-recursive-value>'
            _seen.add(identity)
            projected = {}
            try:
                for key, item in value.items():
                    if cls._trajectory_denied_field(key):
                        continue
                    safe_key = cls._trajectory_public_text(key, field='field_name')
                    projected[str(safe_key)] = cls._trajectory_public_value(
                        item, field=str(key), _seen=_seen, _depth=_depth + 1)
            finally:
                _seen.remove(identity)
            return projected
        if isinstance(value, (list, tuple, set, frozenset)):
            identity = id(value)
            if identity in _seen:
                return '<redacted-recursive-value>'
            _seen.add(identity)
            try:
                return [
                    cls._trajectory_public_value(
                        item, field=field, _seen=_seen, _depth=_depth + 1)
                    for item in value
                ]
            finally:
                _seen.remove(identity)
        if value is None or isinstance(value, (bool, int, float)):
            return copy.deepcopy(value)
        if field == 'xyz':
            # XYZ is generated from a server-selected allow-listed frame, never
            # copied from a diagnostic message or path-bearing source field.
            return str(value)
        return cls._trajectory_public_text(value, field=field)

    @classmethod
    def _trajectory_failure(cls, error, **fields):
        payload = {'ok': False, 'stale': False, **fields, 'error': error}
        return cls._trajectory_public_value(payload)

    def trajectory_open(self, job_id, kind=None):
        try:
            record = self._resolve_workspace_job_id(job_id)
            result = self._trj().open(
                record['job_dir'], record['job_id'], kind=(str(kind).strip() if kind else None))
            return self._trajectory_public_value(result)
        except Exception as exc:                          # noqa: BLE001 public boundary
            return self._trajectory_failure(exc)

    def trajectory_steps(self, session_token, offset=0, limit=50, stride=1):
        try:
            result = self._trj().steps(
                str(session_token or ''), offset=offset, limit=limit, stride=stride)
            return self._trajectory_public_value(result)
        except Exception as exc:                          # noqa: BLE001 public boundary
            return self._trajectory_failure(exc)

    def trajectory_frame(self, frame_token):
        try:
            return self._trajectory_public_value(
                self._trj().frame(str(frame_token or '')))
        except Exception as exc:                          # noqa: BLE001 public boundary
            return self._trajectory_failure(exc)

    def trajectory_repair_preview(self, session_token):
        try:
            preview = self._trj().repair_preview
            try:
                parameters = inspect.signature(preview).parameters
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    'Trajectory repair service cannot prove manual override binding.') from exc
            supports_kwargs = any(
                item.kind == inspect.Parameter.VAR_KEYWORD
                for item in parameters.values())
            if not supports_kwargs and 'allow_round_limit_override' not in parameters:
                raise RuntimeError(
                    'Trajectory repair service does not support manual override binding.')
            return self._trajectory_public_value(
                preview(str(session_token or ''), allow_round_limit_override=True))
        except Exception as exc:                          # noqa: BLE001 public boundary
            return self._trajectory_failure(exc)

    @classmethod
    def _public_repair_operation(cls, result, job_id):
        """Strip job directories from the existing batch-operation response."""
        result = result if isinstance(result, dict) else {}
        public = {key: copy.deepcopy(result.get(key)) for key in (
            'ok', 'needs_trust', 'needPassword', 'cancelled', 'busy', 'code',
            'requires_manual_recovery', 'idempotency_key', 'duplicate', 'replayed',
            'fingerprint', 'algorithm', 'host', 'scheduler_job_ids', 'recovery_count',
        ) if result.get(key) is not None}
        if result.get('recovery_details'):
            public['recovery_details'] = cls._job_recovery_details(result)
        rows = []
        for row in result.get('results') or []:
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                continue
            rows.append({'job_id': job_id, 'ok': bool(row[1]),
                         'message': cls._workspace_public_text(row[2])})
        public['results'] = rows
        if result.get('error'):
            public['error'] = cls._workspace_public_text(result.get('error'))
        return public

    @staticmethod
    def _trajectory_require_keywords(function, names, *, label):
        try:
            parameters = inspect.signature(function).parameters
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f'{label} cannot prove required repair bindings.') from exc
        supports_kwargs = any(
            item.kind == inspect.Parameter.VAR_KEYWORD
            for item in parameters.values())
        missing = [name for name in names
                   if not supports_kwargs and name not in parameters]
        if missing:
            raise RuntimeError(
                f'{label} does not support required server-owned repair bindings.')

    def _trajectory_assert_continue_adapter(self):
        required = (
            'expected_cas_by_job', 'expected_correction_by_job',
            'allow_round_limit_override',
        )
        continuation = self.continue_jobs
        self._trajectory_require_keywords(
            continuation, required, label='Continuation API adapter')
        if (inspect.ismethod(continuation)
                and continuation.__self__ is self
                and continuation.__func__ is JobActions.continue_jobs):
            self._trajectory_require_keywords(
                self._bo().continue_batch, required,
                label='Continuation batch adapter')

    def trajectory_confirm_repair(self, plan_token, decision, name, password,
                                  trust_new=False, idempotency_key=None,
                                  job_id=None, request_fingerprint=None):
        """Confirm only the existing bounded, idempotent, INCAR-frozen recovery seam."""
        try:
            decision_value = str(decision or '')
            operation_key = str(idempotency_key or '')
            fingerprint = str(request_fingerprint or '').strip().lower()
            if not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
                raise ValueError(
                    'repair confirmation request fingerprint is missing or invalid')
            current = None
            if job_id is not None:
                if decision_value != 'continue_frozen_incar':
                    raise ValueError('repair remains paused; replay decision is invalid')
                current = self._resolve_workspace_job_id(str(job_id or ''))
                reconcile = getattr(self._trj(), 'reconcile_repair_outcome', None)
                if callable(reconcile):
                    durable = reconcile(
                        current['job_dir'], current['job_id'],
                        str(plan_token or ''), operation_key)
                    if durable is not None:
                        prepared = durable['prepared']
                        if prepared.get('request_fingerprint') != fingerprint:
                            raise RuntimeError(
                                'durable repair intent does not match this confirmation request')
                        public = self._public_repair_operation(
                            durable['operation'], prepared['job_id'])
                        public['correction_intent'] = {
                            'record_hash': prepared['intent_record_hash'],
                            'status': 'prepared',
                        }
                        public['correction_outcome'] = durable['correction_outcome']
                        return self._trajectory_public_value(public)
            self._trajectory_assert_continue_adapter()
            prepare = self._trj().prepare_repair
            self._trajectory_require_keywords(
                prepare, ('allow_round_limit_override', 'request_fingerprint'),
                label='Trajectory repair service')
            prepared = prepare(
                str(plan_token or ''), decision_value, operation_key,
                allow_round_limit_override=True,
                request_fingerprint=fingerprint)
            if prepared.get('request_fingerprint') != fingerprint:
                raise RuntimeError(
                    'trajectory repair service returned a mismatched request fingerprint')
            current = current or self._resolve_workspace_job_id(prepared['job_id'])
            if current['job_id'] != prepared['job_id']:
                raise RuntimeError('job registry identity changed; repair remains paused')
            if (os.path.realpath(current['job_dir'])
                    != os.path.realpath(str(prepared['job_dir']))):
                raise RuntimeError('job registry binding changed; repair remains paused')
            expected_cas = self._trj().assert_repair_cas(
                prepared, ledger_job_id=current['job_id'], manifest=current['manifest'])
            correction_binding = prepared.get('journal_binding')
            if not isinstance(expected_cas, dict):
                raise RuntimeError('repair CAS binding is unavailable')
            if not isinstance(correction_binding, dict):
                raise RuntimeError('repair correction binding is unavailable')
            continue_kwargs = {
                'idempotency_key': prepared['operation_key'],
                'expected_cas_by_job': {
                    os.path.realpath(current['job_dir']): expected_cas,
                },
                'expected_correction_by_job': {
                    os.path.realpath(current['job_dir']): correction_binding,
                },
                'allow_round_limit_override': True,
            }
            result = self.continue_jobs(
                [current['job_dir']], name, password, trust_new, **continue_kwargs)
            public = self._public_repair_operation(result, prepared['job_id'])
            provisional = self._job_operation_retryable(result, 1)
            public['correction_intent'] = {
                'record_hash': prepared['intent_record_hash'],
                'status': 'prepared',
            }
            if not provisional:
                public['correction_outcome'] = self._trj().record_repair_outcome(
                    prepared, result)
            return self._trajectory_public_value(public)
        except Exception as exc:                          # noqa: BLE001 public boundary
            return self._trajectory_failure(exc)
