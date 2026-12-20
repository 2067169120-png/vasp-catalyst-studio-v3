"""表面候选创建与中断后的台账登记。"""
from __future__ import annotations

import copy
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone

from .structure_contract import _STRUCTURE_RECOVERY_SCHEMA


class StructureRegistration:
    """表面候选创建与中断后的台账登记。"""
    def _structure_resume_registration(self, operation, *, replayed):
        """Run recovery under one stable OS lock and an owned ledger transaction."""
        try:
            with self._structure_batch_guard(operation['final_batch']) as lock_identity:
                return self._structure_resume_registration_locked(
                    operation, replayed=replayed, lock_identity=lock_identity)
        except Exception as exc:                          # noqa: BLE001 mapped to public code
            fallback = {
                'schema': _STRUCTURE_RECOVERY_SCHEMA,
                'members': operation.get('job_records') or [],
                'batch_directory_identity': {},
            }
            return self._structure_corruption_result(
                operation, fallback,
                [{'job_id': 'unknown', 'code': str(exc) or 'authority_invalid'}],
                replayed=replayed)

    def _structure_resume_registration_locked(
            self, operation, *, replayed, lock_identity):
        """Validate, own, revalidate and durably commit each pending registration."""
        authority, validated, corruptions = self._structure_validate_recovery(
            operation, lock_identity)
        if corruptions:
            return self._structure_corruption_result(
                operation, authority, corruptions, replayed=replayed)
        transaction_id = authority['registration_transaction_id']
        warnings = []
        jobs_by_id = {}
        now = datetime.now(timezone.utc).isoformat()

        # A crash may occur after durable authority commit but before owner release.
        # Releasing the same persisted transaction is safe and never removes the entry.
        for job_id in list(authority.get('owner_release_pending') or []):
            item = next(value for value in validated
                        if value['public']['job_id'] == job_id)
            try:
                if not self._structure_ensure_registration_released(
                        item['job_dir'], transaction_id):
                    raise RuntimeError('Candidate ledger registration is not stable')
            except Exception as exc:                      # noqa: BLE001 durable replay remains
                warnings.append(
                    'Candidate ledger owner release remains pending: '
                    + self._structure_sanitize(str(exc)))
                continue
            authority['owner_release_pending'].remove(job_id)
            authority['updated_at'] = now
            self._structure_write_recovery_authority(
                operation['final_batch'], authority,
                authority['batch_directory_identity'])

        for original in validated:
            job_id = original['public']['job_id']
            public = self._structure_recovery_public(original['member'])
            current = self._structure_validate_recovery_member(
                operation, authority, original['member'])
            manifest = current['manifest']
            job_dir = current['job_dir']
            authority_pending = set(authority.get('registration_pending') or [])
            if job_id not in authority_pending:
                try:
                    self._structure_ensure_registration_released(job_dir, transaction_id)
                except Exception as exc:                  # noqa: BLE001 keep recovery explicit
                    if job_id not in authority['owner_release_pending']:
                        authority['owner_release_pending'].append(job_id)
                    authority.update({
                        'status': 'registration_pending', 'updated_at': now,
                        'result': None,
                    })
                    self._structure_write_recovery_authority(
                        operation['final_batch'], authority,
                        authority['batch_directory_identity'])
                    warnings.append(
                        'Candidate ledger final verification remains pending: '
                        + self._structure_sanitize(str(exc)))
                else:
                    if job_id in authority['owner_release_pending']:
                        authority['owner_release_pending'].remove(job_id)
                        authority['updated_at'] = now
                        self._structure_write_recovery_authority(
                            operation['final_batch'], authority,
                            authority['batch_directory_identity'])
                public['registration_pending'] = False
                jobs_by_id[job_id] = public
                continue
            registration = dict(manifest.get('registration') or {})
            attempts = int(registration.get('attempts') or 0) + 1
            try:
                self._structure_validate_registration_result(
                    self._ledger.register_owned(job_dir, transaction_id))
            except Exception as exc:                      # noqa: BLE001 durable pending evidence
                safe_error = self._structure_sanitize(str(exc))
                manifest['registration_pending'] = True
                manifest['registration'] = {
                    'status': 'pending', 'attempts': attempts,
                    'last_attempt_at': now, 'last_error': safe_error,
                }
                try:
                    self._manifest.save_manifest(job_dir, manifest)
                except Exception:                         # noqa: BLE001 original pending is durable
                    warnings.append(
                        'Ledger registration failed and its latest error could not be persisted; '
                        'the original registration_pending marker remains authoritative.')
                public['registration_pending'] = True
                jobs_by_id[job_id] = public
                warnings.append('Candidate ledger registration remains pending: ' + safe_error)
                continue

            # The ledger entry is now transaction-owned. Reopen and verify the entire
            # batch authority plus every immutable member before trusting that entry.
            try:
                refreshed_authority, refreshed, post_corruptions = (
                    self._structure_validate_recovery(operation, lock_identity))
            except Exception as exc:                      # noqa: BLE001 owned rollback boundary
                self._ledger.unregister_owned(job_dir, transaction_id)
                return self._structure_corruption_result(
                    operation, authority,
                    [{'job_id': job_id,
                      'code': str(exc) or 'post_registration_authority_invalid'}],
                    replayed=replayed)
            if post_corruptions:
                self._ledger.unregister_owned(job_dir, transaction_id)
                return self._structure_corruption_result(
                    operation, refreshed_authority, post_corruptions,
                    replayed=replayed)
            authority = refreshed_authority
            current = next(value for value in refreshed
                           if value['public']['job_id'] == job_id)
            manifest = current['manifest']
            manifest['registration_pending'] = False
            manifest['registration'] = {
                'status': 'registered', 'attempts': attempts,
                'last_attempt_at': now, 'registered_at': now, 'last_error': None,
            }
            try:
                self._manifest.save_manifest(job_dir, manifest)
                after_manifest_authority, _after_manifest, after_manifest_corruptions = (
                    self._structure_validate_recovery(operation, lock_identity))
                if after_manifest_corruptions:
                    raise ValueError(after_manifest_corruptions[0]['code'])
            except Exception as exc:                      # noqa: BLE001 owned rollback only
                try:
                    self._ledger.unregister_owned(job_dir, transaction_id)
                except Exception as rollback_exc:         # noqa: BLE001 explicit pending warning
                    warnings.append(
                        'Owned ledger rollback requires recovery: '
                        + self._structure_sanitize(str(rollback_exc)))
                manifest['registration_pending'] = True
                manifest['registration'] = {
                    'status': 'pending', 'attempts': attempts,
                    'last_attempt_at': now,
                    'last_error': self._structure_sanitize(str(exc)),
                }
                try:
                    self._manifest.save_manifest(job_dir, manifest)
                except Exception:                         # noqa: BLE001 authority still says pending
                    pass
                public['registration_pending'] = True
                jobs_by_id[job_id] = public
                warnings.append(
                    'Owned candidate registration was rolled back because durable '
                    'post-registration verification failed: '
                    + self._structure_sanitize(str(exc)))
                continue

            authority = after_manifest_authority
            authority['registration_pending'] = [
                value for value in authority['registration_pending'] if value != job_id
            ]
            if job_id not in authority['owner_release_pending']:
                authority['owner_release_pending'].append(job_id)
            authority.update({
                'status': 'registration_pending', 'updated_at': now,
                'corruptions': [], 'result': None,
            })
            try:
                self._structure_write_recovery_authority(
                    operation['final_batch'], authority,
                    authority['batch_directory_identity'])
            except Exception as exc:                      # noqa: BLE001 roll back only owned entry
                self._ledger.unregister_owned(job_dir, transaction_id)
                manifest['registration_pending'] = True
                manifest['registration'] = {
                    'status': 'pending', 'attempts': attempts,
                    'last_attempt_at': now,
                    'last_error': self._structure_sanitize(str(exc)),
                }
                try:
                    self._manifest.save_manifest(job_dir, manifest)
                except Exception:                         # noqa: BLE001 disk authority remains pending
                    pass
                authority, validated, _ = self._structure_validate_recovery(
                    operation, lock_identity)
                public['registration_pending'] = True
                jobs_by_id[job_id] = public
                warnings.append(
                    'Owned candidate registration was rolled back because the batch '
                    'authority was not durable: ' + self._structure_sanitize(str(exc)))
                continue

            try:
                committed_authority, _committed, commit_corruptions = (
                    self._structure_validate_recovery(operation, lock_identity))
            except Exception as exc:                      # noqa: BLE001 owned rollback boundary
                commit_corruptions = [{
                    'job_id': job_id,
                    'code': str(exc) or 'post_commit_authority_invalid',
                }]
                committed_authority = authority
            if commit_corruptions:
                self._ledger.unregister_owned(job_dir, transaction_id)
                manifest['registration_pending'] = True
                manifest['registration'] = {
                    'status': 'pending', 'attempts': attempts,
                    'last_attempt_at': now,
                    'last_error': 'post_registration_integrity_failure',
                }
                try:
                    self._manifest.save_manifest(job_dir, manifest)
                except Exception:                         # noqa: BLE001 corruption stays explicit
                    pass
                if job_id not in committed_authority['registration_pending']:
                    committed_authority['registration_pending'].append(job_id)
                committed_authority['owner_release_pending'] = [
                    value for value in committed_authority['owner_release_pending']
                    if value != job_id
                ]
                return self._structure_corruption_result(
                    operation, committed_authority, commit_corruptions,
                    replayed=replayed)
            authority = committed_authority

            try:
                if not self._structure_ensure_registration_released(
                        job_dir, transaction_id):
                    raise RuntimeError('Candidate ledger registration is not stable')
            except Exception as exc:                      # noqa: BLE001 owner remains durable
                warnings.append(
                    'Candidate ledger owner release remains pending: '
                    + self._structure_sanitize(str(exc)))
            else:
                authority['owner_release_pending'].remove(job_id)
                authority['updated_at'] = now
                try:
                    self._structure_write_recovery_authority(
                        operation['final_batch'], authority,
                        authority['batch_directory_identity'])
                except Exception as exc:                  # noqa: BLE001 replay clears marker
                    warnings.append(
                        'Released ledger owner marker remains pending in batch authority: '
                        + self._structure_sanitize(str(exc)))
            public['registration_pending'] = False
            jobs_by_id[job_id] = public

        # Re-read under the same stable batch lock: response state is never inferred
        # from stale in-memory flags.
        authority, validated, final_corruptions = self._structure_validate_recovery(
            operation, lock_identity)
        if final_corruptions:
            return self._structure_corruption_result(
                operation, authority, final_corruptions, replayed=replayed)
        pending = list(authority.get('registration_pending') or [])
        owner_pending = list(authority.get('owner_release_pending') or [])
        for item in validated:
            job_id = item['public']['job_id']
            public = jobs_by_id.get(job_id) or self._structure_recovery_public(item['member'])
            public['registration_pending'] = job_id in pending
            jobs_by_id[job_id] = public
        jobs = [jobs_by_id[item['public']['job_id']] for item in validated]
        if pending or owner_pending:
            result = self._structure_sanitize({
                'ok': False, 'partial': True, 'replayed': bool(replayed),
                'operation_id': operation['operation_id'],
                'scientific_status': 'candidate', 'batch_id': operation['batch_id'],
                'jobs': jobs, 'registration_pending': pending,
                'owner_release_pending': owner_pending,
                'discoverability': 'partial', 'warnings': list(dict.fromkeys(warnings)),
                'submission': 'not_performed', 'promotion': 'not_performed',
                'error': 'Candidate ledger registration recovery is incomplete.',
            })
            authority.update({
                'status': 'registration_pending', 'updated_at': now,
                'corruptions': [], 'result': None,
            })
            try:
                self._structure_write_recovery_authority(
                    operation['final_batch'], authority,
                    authority['batch_directory_identity'])
            except Exception as exc:                      # noqa: BLE001 remain pending
                result['warnings'].append(
                    'Batch recovery authority update remains pending: '
                    + self._structure_sanitize(str(exc)))
            operation['status'] = 'registration_pending'
            operation['last_result'] = copy.deepcopy(result)
            return result

        result = self._structure_sanitize({
            'ok': True, 'partial': False, 'replayed': bool(replayed),
            'operation_id': operation['operation_id'],
            'scientific_status': 'candidate', 'batch_id': operation['batch_id'],
            'jobs': jobs, 'registration_pending': [], 'owner_release_pending': [],
            'discoverability': 'complete', 'warnings': list(dict.fromkeys(warnings)),
            'submission': 'not_performed', 'promotion': 'not_performed',
            'error': None,
        })
        authority.update({
            'status': 'complete', 'updated_at': now,
            'registration_pending': [], 'owner_release_pending': [],
            'corruptions': [], 'result': copy.deepcopy(result),
        })
        try:
            self._structure_write_recovery_authority(
                operation['final_batch'], authority,
                authority['batch_directory_identity'])
        except Exception as exc:                          # noqa: BLE001 completion must be durable
            operation['status'] = 'registration_pending'
            return self._structure_sanitize({
                **result, 'ok': False, 'partial': True,
                'recovery_pending': True, 'discoverability': 'partial',
                'warnings': result['warnings'] + [
                    'Ledger markers are complete but batch recovery authority is not durable.'
                ],
                'error': self._structure_sanitize(str(exc)),
            })
        operation['status'] = 'complete'
        operation['result'] = copy.deepcopy(result)
        return result

    def surface_create_candidates(self, operation_token, output_token):
        """显式确认后原子创建 candidate 批次；相同 operation token 幂等重放。"""
        operation_id = str(operation_token or '').strip().lower()
        destination_id = str(output_token or '').strip().lower()
        failure = {'ok': False, 'replayed': False, 'operation_id': operation_id or None,
                   'scientific_status': 'candidate',
                   'batch_id': None, 'jobs': [], 'warnings': [], 'error': None}
        if (not re.fullmatch(r'[a-f0-9]{32}', operation_id)
                or not re.fullmatch(r'[a-f0-9]{32}', destination_id)):
            failure['error'] = 'Candidate operation or output selection is missing or expired'
            return failure
        stage = None
        with self._structure_hub_lock:
            self._structure_hub_prune()
            operation = self._structure_operations.get(operation_id)
            destination = self._structure_output_selections.get(destination_id)
            if not destination:
                failure['error'] = 'Candidate operation or output selection is missing or expired'
                return failure
            if not operation:
                try:
                    operation = self._structure_load_recovery_operation(
                        destination['path'], operation_id, destination_id)
                except Exception:                         # noqa: BLE001 path-free recovery miss
                    failure['error'] = (
                        'Candidate operation is expired and no valid persistent recovery '
                        'authority was found')
                    return failure
            if operation.get('status') == 'complete':
                if operation.get('destination_id') != destination_id:
                    failure['error'] = 'Candidate operation is bound to a different output selection'
                    return failure
                return self._structure_resume_registration(operation, replayed=True)
            try:
                current_identity = self._structure_directory_identity(destination['path'])
            except Exception as exc:                       # noqa: BLE001 fail closed at entity boundary
                failure['error'] = self._structure_sanitize(str(exc))
                return failure
            if current_identity != destination.get('identity'):
                failure['error'] = 'The selected output directory entity changed after selection.'
                return failure
            if operation.get('status') == 'registration_pending':
                if operation.get('destination_id') != destination_id:
                    failure['error'] = 'Candidate operation is bound to a different output selection'
                    return failure
                return self._structure_resume_registration(operation, replayed=True)
            if operation.get('status') == 'creating':
                failure['error'] = 'Candidate operation is already being created'
                return failure
            bound_destination = operation.get('destination_id')
            if bound_destination and bound_destination != destination_id:
                failure['error'] = 'Candidate operation is bound to a different output selection'
                return failure
            operation['destination_id'] = destination_id
            operation['status'] = 'creating'
            try:
                root = destination['path']
                batch_id = f'structure-candidates-{operation_id[:12]}'
                final_batch = os.path.join(root, batch_id)
                if os.path.exists(final_batch):
                    raise FileExistsError(
                        'A candidate batch with this operation identity already exists')
                stage = tempfile.mkdtemp(prefix='.vcstudio-structure-', dir=root)
                staged_records = []
                for index, candidate in enumerate(operation['candidates']):
                    job_id = ('structure-' + candidate['structure_hash'][:20]
                              + f'-{index + 1:03d}')
                    job_name = self._structure_candidate_stem(candidate, index)
                    job_dir = os.path.join(stage, job_name)
                    os.makedirs(job_dir, exist_ok=False)
                    poscar_path = os.path.join(job_dir, 'POSCAR')
                    with open(poscar_path, 'w', encoding='utf-8', newline='\n') as handle:
                        handle.write(candidate['poscar'])
                    hub = self._structure_sanitize({
                        'schema': 'vcstudio.structure-hub/v1',
                        'operation_id': operation_id,
                        'scientific_status': 'candidate',
                        'source': copy.deepcopy(candidate['source']),
                        'adsorbate_source': copy.deepcopy(candidate.get('adsorbate_source')),
                        'builder': copy.deepcopy(candidate.get('builder') or {}),
                        'site_explorer': copy.deepcopy(candidate.get('site_explorer') or {}),
                        'parameters': copy.deepcopy(candidate.get('slab_parameters') or {}),
                        'termination': copy.deepcopy(candidate.get('termination')),
                        'site': copy.deepcopy(candidate.get('site')),
                        'structure_hash': candidate['structure_hash'],
                        'limitations': copy.deepcopy(candidate.get('limitations') or []),
                    })
                    warnings = [
                        'Candidate geometry only: no calculation was submitted and no scientific '
                        'state was promoted.',
                    ]
                    if candidate.get('site'):
                        warnings.append(
                            'Geometric adsorption site candidate; this is not an active-site claim.')
                    manifest = self._manifest.new_manifest(
                        job_id=job_id,
                        system=self._structure_sanitize(
                            candidate['poscar'].splitlines()[0].strip() or job_id),
                        task_type='relax', calc_type='slab',
                        inputs={
                            'natoms': int(candidate.get('natoms') or 0),
                            'poscar_sha256': candidate['poscar_sha256'],
                            'recipe': {
                                'kind': 'surface_workbench',
                                'builder': self._structure_sanitize(
                                    candidate.get('builder') or {}),
                                'parameters': self._structure_sanitize(
                                    candidate.get('slab_parameters') or {}),
                            },
                            'structure_hub': hub,
                        },
                        warnings=warnings,
                    )
                    manifest['job_uuid'] = job_id
                    manifest['scientific_status'] = 'candidate'
                    manifest['submission_ready'] = False
                    manifest['registration_pending'] = True
                    manifest['registration'] = {
                        'status': 'pending', 'attempts': 0,
                        'last_attempt_at': None, 'last_error': None,
                    }
                    self._manifest.save_manifest(job_dir, manifest)
                    public = {
                        'job_id': job_id, 'structure_hash': candidate['structure_hash'],
                        'scientific_status': 'candidate', 'state': 'CREATED',
                        'submission_ready': False, 'registration_pending': True,
                    }
                    staged_records.append({
                        'job_name': job_name, 'job_id': job_id,
                        'structure_hash': candidate['structure_hash'],
                        'poscar_sha256': candidate['poscar_sha256'],
                        'poscar_size': len(candidate['poscar'].encode('utf-8')),
                        'public': public,
                    })
                authority = self._structure_freeze_recovery_authority(
                    stage, destination['identity'], operation_id, batch_id,
                    staged_records)
                if self._structure_directory_identity(root) != destination['identity']:
                    raise RuntimeError('The selected output directory entity changed during creation')
                os.replace(stage, final_batch)
                stage = None
                if self._structure_directory_identity(final_batch) != (
                        authority['batch_directory_identity']):
                    raise RuntimeError('The candidate batch identity changed during publication')
                operation.update({
                    'status': 'registration_pending', 'operation_id': operation_id,
                    'batch_id': batch_id, 'final_batch': final_batch,
                    'job_records': [
                        {'job_name': record['job_name'], 'public': record['public']}
                        for record in staged_records
                    ],
                })
                return self._structure_resume_registration(operation, replayed=False)
            except Exception as e:                        # noqa: BLE001 atomic stage is recoverable
                operation['status'] = 'prepared'
                operation.pop('destination_id', None)
                failure['error'] = self._workspace_public_text(e)
                return failure
            finally:
                if stage:
                    shutil.rmtree(stage, ignore_errors=True)

    def surface_recover_candidates(self, operation_token, output_token):
        """显式扫描 batch authority，供 operation TTL 或进程重启后幂等补登记。"""
        operation_id = str(operation_token or '').strip().lower()
        destination_id = str(output_token or '').strip().lower()
        failure = {
            'ok': False, 'partial': True, 'replayed': True,
            'operation_id': operation_id or None,
            'scientific_status': 'candidate', 'batch_id': None,
            'jobs': [], 'registration_pending': [], 'warnings': [],
            'discoverability': 'partial', 'error': None,
        }
        if (not re.fullmatch(r'[a-f0-9]{32}', operation_id)
                or not re.fullmatch(r'[a-f0-9]{32}', destination_id)):
            failure['error'] = 'Candidate recovery operation or output selection is invalid'
            return failure
        with self._structure_hub_lock:
            self._structure_hub_prune()
            destination = self._structure_output_selections.get(destination_id)
            if not destination:
                failure['error'] = 'Candidate recovery output selection is missing or expired'
                return failure
            try:
                if self._structure_directory_identity(destination['path']) != (
                        destination['identity']):
                    raise ValueError('destination_directory_identity_mismatch')
                operation = self._structure_load_recovery_operation(
                    destination['path'], operation_id, destination_id)
            except Exception as exc:                      # noqa: BLE001 explicit structured failure
                failure['error'] = (
                    'Persistent candidate recovery authority is unavailable or invalid: '
                    + self._structure_sanitize(str(exc)))
                return failure
            return self._structure_resume_registration(operation, replayed=True)
