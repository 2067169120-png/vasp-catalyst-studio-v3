"""结构批次的目录证据、事务授权和恢复校验。"""
from __future__ import annotations

import contextlib
import copy
import errno
import hashlib
import json
import os
import re
import stat
import tempfile
import time
import uuid
from datetime import datetime, timezone

import yaml

from .structure_contract import (
    _STRUCTURE_MANIFEST_REGISTRATION_FIELDS,
    _STRUCTURE_RECOVERY_BINDING_SCHEMA,
    _STRUCTURE_RECOVERY_LOCK_NAME,
    _STRUCTURE_RECOVERY_MAX_BYTES,
    _STRUCTURE_RECOVERY_NAME,
    _STRUCTURE_RECOVERY_SCHEMA,
)


class StructureRecovery:
    """结构批次的目录证据、事务授权和恢复校验。"""
    @staticmethod
    def _structure_directory_identity(path):
        """重开目录并取得不可由路径字符串替代的实体 identity。"""
        canonical = os.path.abspath(os.path.expanduser(str(path or '')))
        if not canonical or not os.path.isdir(canonical):
            raise ValueError('Selected output folder is unavailable')
        # 逐级拒绝 symlink/junction/reparse，避免 leaf 本身正常但祖先重定向。
        probe = canonical
        while True:
            info = os.lstat(probe)
            attributes = int(getattr(info, 'st_file_attributes', 0) or 0)
            if stat.S_ISLNK(info.st_mode) or attributes & 0x400:
                raise ValueError('Output folder must not traverse a reparse point or symlink')
            parent = os.path.dirname(probe)
            if not parent or parent == probe:
                break
            probe = parent

        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes

            class _ByHandleFileInformation(ctypes.Structure):
                _fields_ = [
                    ('dwFileAttributes', wintypes.DWORD),
                    ('ftCreationTime', wintypes.FILETIME),
                    ('ftLastAccessTime', wintypes.FILETIME),
                    ('ftLastWriteTime', wintypes.FILETIME),
                    ('dwVolumeSerialNumber', wintypes.DWORD),
                    ('nFileSizeHigh', wintypes.DWORD),
                    ('nFileSizeLow', wintypes.DWORD),
                    ('nNumberOfLinks', wintypes.DWORD),
                    ('nFileIndexHigh', wintypes.DWORD),
                    ('nFileIndexLow', wintypes.DWORD),
                ]

            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            create_file = kernel32.CreateFileW
            create_file.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            create_file.restype = wintypes.HANDLE
            get_info = kernel32.GetFileInformationByHandle
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ByHandleFileInformation)]
            get_info.restype = wintypes.BOOL
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [wintypes.HANDLE]
            close_handle.restype = wintypes.BOOL
            handle = create_file(
                canonical,
                0x0080,          # FILE_READ_ATTRIBUTES
                0x0007,          # FILE_SHARE_READ | WRITE | DELETE
                None, 3,         # OPEN_EXISTING
                0x02000000 | 0x00200000,  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
                None,
            )
            invalid = ctypes.c_void_p(-1).value
            if handle in (None, invalid):
                raise OSError(ctypes.get_last_error(), 'Unable to reopen output folder')
            try:
                identity = _ByHandleFileInformation()
                if not get_info(handle, ctypes.byref(identity)):
                    raise OSError(ctypes.get_last_error(), 'Unable to identify output folder')
                if int(identity.dwFileAttributes) & 0x400:
                    raise ValueError('Output folder must not be a reparse point')
                return {
                    'kind': 'windows-file-id',
                    'volume_serial': int(identity.dwVolumeSerialNumber),
                    'file_id': ((int(identity.nFileIndexHigh) << 32)
                                | int(identity.nFileIndexLow)),
                }
            finally:
                close_handle(handle)

        flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        descriptor = os.open(canonical, flags)
        try:
            reopened = os.fstat(descriptor)
            if not stat.S_ISDIR(reopened.st_mode):
                raise ValueError('Selected output is not a directory')
            return {'kind': 'posix-inode', 'device': int(reopened.st_dev),
                    'inode': int(reopened.st_ino)}
        finally:
            os.close(descriptor)

    @classmethod
    def _structure_file_evidence(cls, path, *, include_bytes=False):
        """用 no-follow/reparse-safe handle 读取文件并返回实体、大小与 SHA-256。"""
        target = os.path.abspath(os.path.expanduser(str(path or '')))
        parent = os.path.dirname(target)
        name = os.path.basename(target)
        if not parent or name in {'', '.', '..'}:
            raise ValueError('Recovery member file is invalid')
        cls._structure_directory_identity(parent)

        identity = None
        if os.name == 'nt':
            import ctypes
            import msvcrt
            from ctypes import wintypes

            class _ByHandleFileInformation(ctypes.Structure):
                _fields_ = [
                    ('dwFileAttributes', wintypes.DWORD),
                    ('ftCreationTime', wintypes.FILETIME),
                    ('ftLastAccessTime', wintypes.FILETIME),
                    ('ftLastWriteTime', wintypes.FILETIME),
                    ('dwVolumeSerialNumber', wintypes.DWORD),
                    ('nFileSizeHigh', wintypes.DWORD),
                    ('nFileSizeLow', wintypes.DWORD),
                    ('nNumberOfLinks', wintypes.DWORD),
                    ('nFileIndexHigh', wintypes.DWORD),
                    ('nFileIndexLow', wintypes.DWORD),
                ]

            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            create_file = kernel32.CreateFileW
            create_file.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            create_file.restype = wintypes.HANDLE
            get_info = kernel32.GetFileInformationByHandle
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ByHandleFileInformation)]
            get_info.restype = wintypes.BOOL
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [wintypes.HANDLE]
            close_handle.restype = wintypes.BOOL
            handle = create_file(
                target,
                0x80000000 | 0x0080,  # GENERIC_READ | FILE_READ_ATTRIBUTES
                0x0001,               # FILE_SHARE_READ; blocks replacement while open
                None, 3,              # OPEN_EXISTING
                0x00200000 | 0x08000000,  # OPEN_REPARSE_POINT | SEQUENTIAL_SCAN
                None,
            )
            invalid = ctypes.c_void_p(-1).value
            handle_value = handle if isinstance(handle, int) else getattr(handle, 'value', None)
            if handle_value in (None, invalid):
                raise OSError(ctypes.get_last_error(), 'Unable to reopen recovery member')
            transferred = False
            try:
                info = _ByHandleFileInformation()
                if not get_info(handle, ctypes.byref(info)):
                    raise OSError(ctypes.get_last_error(), 'Unable to identify recovery member')
                if int(info.dwFileAttributes) & (0x400 | 0x10):
                    raise ValueError('Recovery member must be a regular non-reparse file')
                identity = {
                    'kind': 'windows-file-id',
                    'volume_serial': int(info.dwVolumeSerialNumber),
                    'file_id': ((int(info.nFileIndexHigh) << 32)
                                | int(info.nFileIndexLow)),
                }
                descriptor = msvcrt.open_osfhandle(
                    int(handle_value), os.O_RDONLY | getattr(os, 'O_BINARY', 0))
                transferred = True
            finally:
                if not transferred:
                    close_handle(handle)
        else:
            dir_flags = (os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
                         | getattr(os, 'O_NOFOLLOW', 0))
            parent_fd = os.open(parent, dir_flags)
            try:
                descriptor = os.open(
                    name, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0), dir_fd=parent_fd)
            finally:
                os.close(parent_fd)

        digest = hashlib.sha256()
        chunks = [] if include_bytes else None
        total = 0
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError('Recovery member must be a regular file')
            if identity is None:
                identity = {
                    'kind': 'posix-inode', 'device': int(opened.st_dev),
                    'inode': int(opened.st_ino),
                }
            while True:
                chunk = os.read(descriptor, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > _STRUCTURE_RECOVERY_MAX_BYTES:
                    raise ValueError('Recovery member exceeds the safe size limit')
                digest.update(chunk)
                if chunks is not None:
                    chunks.append(chunk)
        finally:
            os.close(descriptor)
        result = {'identity': identity, 'size': total, 'sha256': digest.hexdigest()}
        if chunks is not None:
            result['bytes'] = b''.join(chunks)
        return result

    @staticmethod
    def _structure_binding_hash(binding):
        encoded = json.dumps(
            binding, ensure_ascii=False, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode('utf-8')
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _structure_manifest_immutable_hash(manifest):
        """Hash every manifest field except the three server registration namespaces."""
        if not isinstance(manifest, dict):
            raise ValueError('Candidate manifest must be an object')
        immutable = {
            key: copy.deepcopy(value)
            for key, value in manifest.items()
            if key not in _STRUCTURE_MANIFEST_REGISTRATION_FIELDS
        }
        try:
            encoded = json.dumps(
                immutable, ensure_ascii=False, sort_keys=True,
                separators=(',', ':'), allow_nan=False).encode('utf-8')
        except (TypeError, ValueError) as exc:
            raise ValueError('Candidate manifest immutable fields are not canonical') from exc
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def _structure_create_batch_lock(cls, batch_dir):
        """Create the never-unlinked batch lock before publishing its identity."""
        lock_path = os.path.join(batch_dir, _STRUCTURE_RECOVERY_LOCK_NAME)
        flags = (os.O_RDWR | os.O_CREAT | os.O_EXCL
                 | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0))
        descriptor = os.open(lock_path, flags, 0o600)
        try:
            os.write(descriptor, b'\0')
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return cls._structure_file_evidence(lock_path)['identity']

    @classmethod
    @contextlib.contextmanager
    def _structure_batch_guard(cls, batch_dir):
        """Hold one stable OS byte lock for the complete validation/register transaction."""
        expected_batch_identity = cls._structure_directory_identity(batch_dir)
        lock_path = os.path.join(batch_dir, _STRUCTURE_RECOVERY_LOCK_NAME)
        lock_identity = None
        if os.name == 'nt':
            import ctypes
            import msvcrt
            from ctypes import wintypes

            class _ByHandleFileInformation(ctypes.Structure):
                _fields_ = [
                    ('dwFileAttributes', wintypes.DWORD),
                    ('ftCreationTime', wintypes.FILETIME),
                    ('ftLastAccessTime', wintypes.FILETIME),
                    ('ftLastWriteTime', wintypes.FILETIME),
                    ('dwVolumeSerialNumber', wintypes.DWORD),
                    ('nFileSizeHigh', wintypes.DWORD),
                    ('nFileSizeLow', wintypes.DWORD),
                    ('nNumberOfLinks', wintypes.DWORD),
                    ('nFileIndexHigh', wintypes.DWORD),
                    ('nFileIndexLow', wintypes.DWORD),
                ]

            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            create_file = kernel32.CreateFileW
            create_file.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            create_file.restype = wintypes.HANDLE
            get_info = kernel32.GetFileInformationByHandle
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ByHandleFileInformation)]
            get_info.restype = wintypes.BOOL
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [wintypes.HANDLE]
            close_handle.restype = wintypes.BOOL
            handle = create_file(
                lock_path, 0xC0000000, 0x0003, None, 3,
                0x00200000 | 0x08000000, None)
            invalid = ctypes.c_void_p(-1).value
            handle_value = handle if isinstance(handle, int) else getattr(handle, 'value', None)
            if handle_value in (None, invalid):
                raise OSError(ctypes.get_last_error(), 'Unable to open candidate batch lock')
            transferred = False
            try:
                info = _ByHandleFileInformation()
                if not get_info(handle, ctypes.byref(info)):
                    raise OSError(ctypes.get_last_error(), 'Unable to identify batch lock')
                if int(info.dwFileAttributes) & (0x400 | 0x10):
                    raise ValueError('Candidate batch lock must be a regular non-reparse file')
                lock_identity = {
                    'kind': 'windows-file-id',
                    'volume_serial': int(info.dwVolumeSerialNumber),
                    'file_id': ((int(info.nFileIndexHigh) << 32)
                                | int(info.nFileIndexLow)),
                }
                descriptor = msvcrt.open_osfhandle(
                    int(handle_value), os.O_RDWR | getattr(os, 'O_BINARY', 0))
                transferred = True
            finally:
                if not transferred:
                    close_handle(handle)
        else:
            descriptor = os.open(
                lock_path, os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0))
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                os.close(descriptor)
                raise ValueError('Candidate batch lock must be a regular file')
            lock_identity = {
                'kind': 'posix-inode', 'device': int(opened.st_dev),
                'inode': int(opened.st_ino),
            }
        locked = False
        try:
            if os.name == 'nt':
                import msvcrt

                while True:
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    try:
                        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                            raise
                        time.sleep(0.025)
            else:  # pragma: no cover - exercised by Linux CI
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_EX)
                locked = True
            if cls._structure_directory_identity(batch_dir) != expected_batch_identity:
                raise ValueError('Candidate batch directory changed while acquiring its lock')
            yield lock_identity
        finally:
            try:
                if locked:
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    if os.name == 'nt':
                        import msvcrt

                        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                    else:  # pragma: no cover - exercised by Linux CI
                        import fcntl

                        fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    @classmethod
    def _structure_write_recovery_authority(cls, batch_dir, authority, expected_identity):
        """原子持久化 batch authority，写入前后都核对 batch 目录实体。"""
        if cls._structure_directory_identity(batch_dir) != expected_identity:
            raise ValueError('Candidate batch directory identity changed')
        descriptor, temporary = tempfile.mkstemp(
            prefix=f'{_STRUCTURE_RECOVERY_NAME}.', suffix='.tmp', dir=batch_dir)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as handle:
                json.dump(authority, handle, ensure_ascii=False, sort_keys=True, indent=2)
                handle.write('\n')
                handle.flush()
                os.fsync(handle.fileno())
            if cls._structure_directory_identity(batch_dir) != expected_identity:
                raise ValueError('Candidate batch directory identity changed during recovery save')
            os.replace(temporary, os.path.join(batch_dir, _STRUCTURE_RECOVERY_NAME))
            temporary = None
            try:
                flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
                directory_fd = os.open(batch_dir, flags)
            except OSError:
                pass
            else:
                try:
                    os.fsync(directory_fd)
                except OSError:
                    pass
                finally:
                    os.close(directory_fd)
        finally:
            if temporary:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass

    @staticmethod
    def _structure_candidate_stem(candidate, index):
        site = candidate.get('site') if isinstance(candidate.get('site'), dict) else {}
        term = (candidate.get('termination')
                if isinstance(candidate.get('termination'), dict) else {})
        hint = str(site.get('site_id') or term.get('termination_id') or f'candidate-{index + 1}')
        safe = re.sub(r'[^A-Za-z0-9_.-]+', '-', hint).strip('-.')[:48]
        return f'{index + 1:03d}-{safe or "candidate"}-{candidate["structure_hash"][:10]}'

    @staticmethod
    def _structure_recovery_binding(member):
        keys = (
            'schema', 'operation_id', 'batch_id', 'job_id', 'job_name',
            'structure_hash', 'poscar_size', 'poscar_sha256',
            'manifest_immutable_sha256', 'registration_transaction_id',
            'destination_directory_identity', 'batch_directory_identity',
            'batch_lock_file_identity', 'job_directory_identity',
            'poscar_file_identity',
        )
        return {key: copy.deepcopy(member.get(key)) for key in keys}

    @staticmethod
    def _structure_recovery_public(member):
        """Derive the browser projection only from immutable recovery fields."""
        return {
            'job_id': str(member.get('job_id') or ''),
            'structure_hash': str(member.get('structure_hash') or ''),
            'scientific_status': 'candidate',
            'state': 'CREATED',
            'submission_ready': False,
        }

    @staticmethod
    def _structure_validate_registration_result(result):
        allowed = {
            (True, False, True),
            (False, True, False),
        }
        if (not isinstance(result, dict)
                or set(result) != {'added', 'preexisting', 'owned'}
                or any(type(result[key]) is not bool for key in result)
                or (result['added'], result['preexisting'], result['owned']) not in allowed):
            raise RuntimeError('Candidate ledger returned an invalid registration state')
        return result

    def _structure_ensure_registration_released(self, job_dir, transaction_id):
        """Ensure a candidate is durably present without transient rollback ownership."""
        result = self._ledger.ensure_registration_released(job_dir, transaction_id)
        expected = {'present', 'owned', 'added', 'preexisting', 'released'}
        allowed = {
            (True, False, False),
            (False, True, False),
            (False, False, True),
        }
        if (not isinstance(result, dict) or set(result) != expected
                or any(type(result[key]) is not bool for key in expected)
                or result['present'] is not True or result['owned'] is not False
                or (result['added'], result['preexisting'], result['released']) not in allowed):
            raise RuntimeError('Candidate ledger returned an invalid final registration state')
        return True

    def _structure_freeze_recovery_authority(
            self, stage, destination_identity, operation_id, batch_id, staged_records):
        """在 batch 发布前冻结目录实体、POSCAR 内容和 manifest 绑定。"""
        lock_identity = self._structure_create_batch_lock(stage)
        batch_identity = self._structure_directory_identity(stage)
        transaction_id = uuid.uuid4().hex
        members = []
        for record in staged_records:
            job_dir = os.path.join(stage, record['job_name'])
            job_identity = self._structure_directory_identity(job_dir)
            poscar = self._structure_file_evidence(os.path.join(job_dir, 'POSCAR'))
            if (poscar['sha256'] != record['poscar_sha256']
                    or poscar['size'] != record['poscar_size']):
                raise ValueError('Staged POSCAR does not match its frozen candidate')
            manifest = self._manifest.load_manifest(job_dir)
            if not isinstance(manifest, dict):
                raise ValueError('Staged candidate manifest is unreadable')
            member = {
                'schema': _STRUCTURE_RECOVERY_BINDING_SCHEMA,
                'operation_id': operation_id,
                'batch_id': batch_id,
                'job_id': record['job_id'],
                'job_name': record['job_name'],
                'structure_hash': record['structure_hash'],
                'poscar_size': poscar['size'],
                'poscar_sha256': poscar['sha256'],
                'manifest_immutable_sha256': (
                    self._structure_manifest_immutable_hash(manifest)),
                'registration_transaction_id': transaction_id,
                'destination_directory_identity': copy.deepcopy(destination_identity),
                'batch_directory_identity': copy.deepcopy(batch_identity),
                'batch_lock_file_identity': copy.deepcopy(lock_identity),
                'job_directory_identity': copy.deepcopy(job_identity),
                'poscar_file_identity': copy.deepcopy(poscar['identity']),
            }
            member['binding_sha256'] = self._structure_binding_hash(
                self._structure_recovery_binding(member))
            manifest['registration_recovery'] = copy.deepcopy(member)
            manifest['registration_recovery'].pop('public', None)
            self._manifest.save_manifest(job_dir, manifest)
            members.append(member)
        now = datetime.now(timezone.utc).isoformat()
        authority = {
            'schema': _STRUCTURE_RECOVERY_SCHEMA,
            'operation_id': operation_id,
            'batch_id': batch_id,
            'registration_transaction_id': transaction_id,
            'destination_directory_identity': copy.deepcopy(destination_identity),
            'batch_directory_identity': copy.deepcopy(batch_identity),
            'batch_lock_file_identity': copy.deepcopy(lock_identity),
            'created_at': now,
            'updated_at': now,
            'status': 'registration_pending',
            'members': members,
            'registration_pending': [member['job_id'] for member in members],
            'owner_release_pending': [],
            'corruptions': [],
            'result': None,
        }
        self._structure_write_recovery_authority(stage, authority, batch_identity)
        return authority

    def _structure_read_recovery_authority(self, batch_dir, expected_operation_id=None):
        batch_identity = self._structure_directory_identity(batch_dir)
        evidence = self._structure_file_evidence(
            os.path.join(batch_dir, _STRUCTURE_RECOVERY_NAME), include_bytes=True)
        try:
            authority = json.loads(evidence['bytes'].decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError('Candidate batch recovery authority is unreadable') from exc
        if not isinstance(authority, dict) or authority.get('schema') != _STRUCTURE_RECOVERY_SCHEMA:
            raise ValueError('Candidate batch recovery authority has an invalid schema')
        operation_id = str(authority.get('operation_id') or '').lower()
        batch_id = str(authority.get('batch_id') or '')
        if not re.fullmatch(r'[a-f0-9]{32}', operation_id):
            raise ValueError('Candidate batch recovery authority has an invalid operation id')
        if expected_operation_id and operation_id != expected_operation_id:
            raise ValueError('Candidate batch recovery authority belongs to another operation')
        if batch_id != os.path.basename(os.path.normpath(batch_dir)):
            raise ValueError('Candidate batch recovery authority has an invalid batch id')
        if authority.get('batch_directory_identity') != batch_identity:
            raise ValueError('Candidate batch directory identity changed after creation')
        if not isinstance(authority.get('destination_directory_identity'), dict):
            raise ValueError('Candidate recovery destination identity is invalid')
        if not re.fullmatch(
                r'[a-f0-9]{32}', str(authority.get('registration_transaction_id') or '')):
            raise ValueError('Candidate recovery registration transaction is invalid')
        if not isinstance(authority.get('batch_lock_file_identity'), dict):
            raise ValueError('Candidate batch lock identity is invalid')
        members = authority.get('members')
        if not isinstance(members, list) or not members or len(members) > 256:
            raise ValueError('Candidate batch recovery authority has invalid members')
        job_ids = [str(member.get('job_id') or '') for member in members
                   if isinstance(member, dict)]
        job_names = [str(member.get('job_name') or '') for member in members
                     if isinstance(member, dict)]
        if (len(job_ids) != len(members)
                or len(set(job_ids)) != len(job_ids)
                or len(set(job_names)) != len(job_names)):
            raise ValueError('Candidate batch recovery authority has duplicate members')
        pending = authority.get('registration_pending')
        if (not isinstance(pending, list)
                or any(not isinstance(value, str) for value in pending)
                or len(set(pending)) != len(pending)
                or not set(pending).issubset(set(job_ids))):
            raise ValueError('Candidate batch recovery authority has invalid pending members')
        owner_release_pending = authority.get('owner_release_pending')
        if (not isinstance(owner_release_pending, list)
                or any(not isinstance(value, str) for value in owner_release_pending)
                or len(set(owner_release_pending)) != len(owner_release_pending)
                or not set(owner_release_pending).issubset(set(job_ids))):
            raise ValueError('Candidate batch recovery authority has invalid owner releases')
        status = authority.get('status')
        if status not in {'registration_pending', 'complete', 'corrupt'}:
            raise ValueError('Candidate batch recovery authority has an invalid status')
        if status == 'complete' and (pending or owner_release_pending):
            raise ValueError('Completed candidate recovery authority has unfinished members')
        return authority

    def _structure_operation_from_authority(self, batch_dir, authority, destination_id):
        status = 'complete' if authority.get('status') == 'complete' else 'registration_pending'
        return {
            'created_at': time.monotonic(),
            'status': status,
            'operation_id': authority['operation_id'],
            'batch_id': authority['batch_id'],
            'final_batch': batch_dir,
            'destination_id': destination_id,
            'job_records': [
                {'job_name': member.get('job_name'),
                 'public': self._structure_recovery_public(member)}
                for member in authority['members']
            ],
            'result': copy.deepcopy(authority.get('result')),
        }

    def _structure_load_recovery_operation(self, root, operation_id, destination_id):
        batch_id = f'structure-candidates-{operation_id[:12]}'
        batch_dir = os.path.join(root, batch_id)
        authority = self._structure_read_recovery_authority(batch_dir, operation_id)
        if authority.get('destination_directory_identity') != self._structure_directory_identity(root):
            raise ValueError('Candidate recovery destination directory identity changed')
        operation = self._structure_operation_from_authority(
            batch_dir, authority, destination_id)
        self._structure_operations[operation_id] = operation
        return operation

    def _structure_scan_recovery_authorities(self, root, destination_id):
        """选择输出目录时扫描持久 authority，使进程重启后仍可显式恢复。"""
        try:
            entries = list(os.scandir(root))
        except OSError:
            return
        candidates = [
            entry for entry in entries
            if entry.name.startswith('structure-candidates-')
            and entry.is_dir(follow_symlinks=False)
        ]
        for entry in sorted(candidates, key=lambda item: item.name)[:256]:
            try:
                authority = self._structure_read_recovery_authority(entry.path)
                if authority.get('destination_directory_identity') != (
                        self._structure_directory_identity(root)):
                    continue
                operation = self._structure_operation_from_authority(
                    entry.path, authority, destination_id)
            except Exception:                             # noqa: BLE001 untrusted sibling ignored
                continue
            existing = self._structure_operations.get(authority['operation_id'])
            if not existing or existing.get('status') in {
                    'registration_pending', 'corrupt', 'complete'}:
                self._structure_operations[authority['operation_id']] = operation

    def _structure_validate_recovery_member(self, operation, authority, member):
        def corrupt(code):
            raise ValueError(code)

        if not isinstance(member, dict):
            corrupt('invalid_member_record')
        job_name = str(member.get('job_name') or '')
        job_id = str(member.get('job_id') or '')
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', job_name)
                or os.path.basename(job_name) != job_name):
            corrupt('invalid_job_name')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', job_id):
            corrupt('invalid_job_id')
        binding = self._structure_recovery_binding(member)
        if binding.get('schema') != _STRUCTURE_RECOVERY_BINDING_SCHEMA:
            corrupt('invalid_binding_schema')
        if (binding.get('operation_id') != operation['operation_id']
                or binding.get('batch_id') != operation['batch_id']
                or binding.get('destination_directory_identity')
                != authority.get('destination_directory_identity')
                or binding.get('batch_directory_identity')
                != authority.get('batch_directory_identity')
                or binding.get('batch_lock_file_identity')
                != authority.get('batch_lock_file_identity')
                or binding.get('registration_transaction_id')
                != authority.get('registration_transaction_id')):
            corrupt('candidate_binding_mismatch')
        if member.get('binding_sha256') != self._structure_binding_hash(binding):
            corrupt('candidate_binding_hash_mismatch')
        job_dir = os.path.join(operation['final_batch'], job_name)
        try:
            job_identity = self._structure_directory_identity(job_dir)
        except Exception as exc:                          # noqa: BLE001 mapped to public code
            raise ValueError('job_directory_unavailable') from exc
        if job_identity != member.get('job_directory_identity'):
            corrupt('job_directory_identity_mismatch')
        try:
            poscar = self._structure_file_evidence(os.path.join(job_dir, 'POSCAR'))
        except Exception as exc:                          # noqa: BLE001 mapped to public code
            raise ValueError('poscar_unreadable_or_reparse') from exc
        if poscar['identity'] != member.get('poscar_file_identity'):
            corrupt('poscar_file_identity_mismatch')
        if poscar['size'] != member.get('poscar_size'):
            corrupt('poscar_size_mismatch')
        if poscar['sha256'] != member.get('poscar_sha256'):
            corrupt('poscar_sha256_mismatch')
        try:
            manifest_evidence = self._structure_file_evidence(
                os.path.join(job_dir, 'job.yaml'), include_bytes=True)
            manifest = yaml.safe_load(manifest_evidence['bytes'].decode('utf-8'))
        except Exception as exc:                          # noqa: BLE001 mapped to public code
            raise ValueError('manifest_unreadable_or_reparse') from exc
        if not isinstance(manifest, dict):
            corrupt('manifest_unreadable_or_reparse')
        if manifest.get('job_id') != job_id or manifest.get('job_uuid') != job_id:
            corrupt('manifest_job_id_mismatch')
        inputs = manifest.get('inputs') if isinstance(manifest.get('inputs'), dict) else {}
        hub = (inputs.get('structure_hub')
               if isinstance(inputs.get('structure_hub'), dict) else {})
        if (hub.get('operation_id') != operation['operation_id']
                or hub.get('structure_hash') != member.get('structure_hash')
                or inputs.get('poscar_sha256') != member.get('poscar_sha256')):
            corrupt('manifest_candidate_binding_mismatch')
        manifest_binding = manifest.get('registration_recovery')
        expected_manifest_binding = copy.deepcopy(member)
        expected_manifest_binding.pop('public', None)
        if manifest_binding != expected_manifest_binding:
            corrupt('manifest_recovery_binding_mismatch')
        try:
            immutable_hash = self._structure_manifest_immutable_hash(manifest)
        except ValueError as exc:
            raise ValueError('manifest_immutable_fields_invalid') from exc
        if immutable_hash != member.get('manifest_immutable_sha256'):
            corrupt('manifest_immutable_sha256_mismatch')
        registration = manifest.get('registration')
        if not isinstance(registration, dict):
            corrupt('manifest_registration_state_invalid')
        registration_pending = manifest.get('registration_pending')
        if not isinstance(registration_pending, bool):
            corrupt('manifest_registration_state_invalid')
        expected_status = 'pending' if registration_pending else 'registered'
        if registration.get('status') != expected_status:
            corrupt('manifest_registration_state_invalid')
        return {
            'member': member, 'manifest': manifest, 'job_dir': job_dir,
            'public': self._structure_recovery_public(member),
        }

    def _structure_validate_recovery(self, operation, lock_identity=None):
        authority = self._structure_read_recovery_authority(
            operation['final_batch'], operation['operation_id'])
        if (lock_identity is not None
                and authority.get('batch_lock_file_identity') != lock_identity):
            raise ValueError('batch_lock_file_identity_mismatch')
        root = os.path.dirname(operation['final_batch'])
        if authority.get('destination_directory_identity') != (
                self._structure_directory_identity(root)):
            raise ValueError('destination_directory_identity_mismatch')
        validated = []
        corruptions = []
        for member in authority['members']:
            try:
                validated.append(
                    self._structure_validate_recovery_member(operation, authority, member))
            except Exception as exc:                      # noqa: BLE001 mapped to public code
                corruptions.append({
                    'job_id': str((member or {}).get('job_id') or 'unknown'),
                    'code': str(exc) or 'recovery_integrity_failure',
                })
        return authority, validated, corruptions

    def _structure_corruption_result(self, operation, authority, corruptions, *, replayed):
        member_ids = [
            str(member.get('job_id') or 'unknown')
            for member in authority['members']
        ]
        all_ids = list(dict.fromkeys([
            *[str(value) for value in authority.get('registration_pending') or []],
            *[str(item.get('job_id') or 'unknown') for item in corruptions],
        ])) or member_ids
        authority.update({
            'status': 'corrupt',
            'updated_at': datetime.now(timezone.utc).isoformat(),
            'registration_pending': all_ids,
            'corruptions': copy.deepcopy(corruptions),
            'result': None,
        })
        if (authority.get('operation_id') == operation.get('operation_id')
                and authority.get('batch_id') == operation.get('batch_id')):
            try:
                self._structure_write_recovery_authority(
                    operation['final_batch'], authority,
                    authority['batch_directory_identity'])
            except Exception:                             # noqa: BLE001 corruption remains fail-closed
                pass
        result = self._structure_sanitize({
            'ok': False, 'partial': True, 'replayed': bool(replayed),
            'corruption': True, 'recovery_status': 'corrupt',
            'operation_id': operation['operation_id'],
            'scientific_status': 'candidate', 'batch_id': operation['batch_id'],
            'jobs': [], 'registration_pending': all_ids,
            'discoverability': 'partial', 'corruptions': corruptions,
            'warnings': [
                'Candidate recovery integrity failed; registration did not complete and any '
                'transaction-owned addition was rolled back.'
            ],
            'submission': 'not_performed', 'promotion': 'not_performed',
            'error': 'Candidate batch corruption detected; registration remains pending.',
        })
        operation['status'] = 'registration_pending'
        operation['last_result'] = copy.deepcopy(result)
        return result
