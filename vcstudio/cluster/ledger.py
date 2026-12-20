"""本地任务登记表：跨进程串行维护受管作业目录。

状态真相仍在各目录的 ``job.yaml``；ledger 只存路径。所有 read-modify-write 都在同一
稳定锁文件下执行，使用唯一临时文件、文件 fsync、原子替换和目录 durability。Method
Recipe 与 lifecycle 事务可为自己新增的 entry 写内部 owner；普通调用方仍看到原有
list/bool API。
"""
from __future__ import annotations

import copy
import errno
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from weakref import WeakValueDictionary

from vcstudio.shared import manifest as manifest_mod
from vcstudio.shared.config import user_config_dir


LEDGER_NAME = 'jobs.json'
_OWNERS_KEY = '_transaction_owners'
_RECEIPTS_KEY = '_lifecycle_undo_receipts'
_HEX64 = re.compile(r'^[0-9a-f]{64}$')
_HEX32 = re.compile(r'^[0-9a-f]{32}$')
_PROCESS_LOCKS = WeakValueDictionary()
_PROCESS_LOCKS_GUARD = threading.Lock()


class LedgerProjectionError(RuntimeError):
    """A strict lifecycle projection could not safely read or merge the ledger."""


def _registration_owner_id(value: str) -> str:
    """Canonicalize public recovery transaction IDs to the 64-hex ledger schema."""
    transaction_id = str(value or '').strip().lower()
    if _HEX64.fullmatch(transaction_id):
        return transaction_id
    if _HEX32.fullmatch(transaction_id):
        return hashlib.sha256(
            b'vcstudio:structure-registration:v1\0' + transaction_id.encode('ascii')
        ).hexdigest()
    raise ValueError('transaction_id must be 32 or 64 lowercase hexadecimal characters')


def default_ledger_path() -> Path:
    return user_config_dir() / LEDGER_NAME


def _canonical_entry(job_dir: str | os.PathLike) -> str:
    return str(Path(job_dir).resolve())


def _ledger_path(path: str | os.PathLike | None) -> Path:
    return Path(path) if path is not None else default_ledger_path()


def _lock_path(path: Path) -> Path:
    return path.with_name(f'.{path.name}.lock')


def _process_lock(path: Path) -> threading.RLock:
    key = os.path.normcase(str(path.resolve(strict=False)))
    with _PROCESS_LOCKS_GUARD:
        return _PROCESS_LOCKS.setdefault(key, threading.RLock())


@contextmanager
def _cross_process_lock(path: Path):
    """Lock one stable byte; the lock inode is never replaced by ledger writes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'\0')
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == 'nt':
            import msvcrt

            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                        raise
                    time.sleep(0.01)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def _mutation_lock(path: Path):
    with _process_lock(path):
        with _cross_process_lock(_lock_path(path)):
            yield


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise LedgerProjectionError('jobs ledger contains a duplicate field')
    return result


def _finite_number(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise LedgerProjectionError('jobs ledger contains a non-finite number')
    return number


def _decode_ledger(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields,
                           parse_constant=_finite_number, parse_float=_finite_number)
    except (ValueError, RecursionError) as exc:
        raise LedgerProjectionError('jobs ledger is not valid UTF-8 JSON') from exc
    if not isinstance(value, dict) or not isinstance(value.get('job_dirs'), list):
        raise LedgerProjectionError('jobs ledger has an invalid schema')
    return value


def _projection_payload(raw: bytes) -> tuple[dict[str, object], list[str], dict[str, str]]:
    """Strictly decode a lifecycle authority snapshot without repairing or discarding metadata."""
    value = _decode_ledger(raw)
    dirs = value['job_dirs']
    if any(not isinstance(item, str) or not item.strip() or '\0' in item for item in dirs):
        raise LedgerProjectionError('jobs ledger contains an invalid locator')
    raw_owners = value.get(_OWNERS_KEY, {})
    if not isinstance(raw_owners, dict):
        raise LedgerProjectionError('jobs ledger has invalid transaction owners')
    known_dirs = set(dirs)
    if any(not isinstance(entry, str) or entry not in known_dirs
           or not isinstance(owner, str) or not _HEX64.fullmatch(owner)
           for entry, owner in raw_owners.items()):
        raise LedgerProjectionError('jobs ledger has invalid transaction owners')
    receipts = value.get(_RECEIPTS_KEY, {})
    if not isinstance(receipts, dict):
        raise LedgerProjectionError('jobs ledger has invalid lifecycle receipts')
    for transaction_id, receipt in receipts.items():
        if (not isinstance(transaction_id, str) or not _HEX32.fullmatch(transaction_id)
                or not isinstance(receipt, dict)
                or set(receipt) != {
                    'schema', 'transaction_id', 'actual_added', 'actual_removed',
                    'result_sha256', 'applied',
                }
                or receipt.get('schema') != 1 or receipt.get('transaction_id') != transaction_id
                or receipt.get('applied') is not True
                or not _HEX64.fullmatch(str(receipt.get('result_sha256') or ''))
                or not isinstance(receipt.get('actual_added'), list)
                or not isinstance(receipt.get('actual_removed'), list)):
            raise LedgerProjectionError('jobs ledger has invalid lifecycle receipts')
        added = receipt['actual_added']
        removed = receipt['actual_removed']
        if (any(not isinstance(item, dict)
                or set(item) != {'entry', 'expected_owner'}
                or not isinstance(item.get('entry'), str) or not item['entry'].strip()
                or not isinstance(item.get('expected_owner'), str)
                or not _HEX64.fullmatch(item['expected_owner']) for item in added)
                or any(not isinstance(item, dict)
                       or set(item) != {'entry', 'original_owner'}
                       or not isinstance(item.get('entry'), str) or not item['entry'].strip()
                       or (item.get('original_owner') is not None
                           and not _HEX64.fullmatch(str(item['original_owner'])))
                       for item in removed)):
            raise LedgerProjectionError('jobs ledger has invalid lifecycle receipts')
    return value, list(dirs), dict(raw_owners)


def _snapshot_unlocked(path: Path) -> dict[str, object]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if path.is_symlink():
            raise LedgerProjectionError('jobs ledger link target is missing') from None
        exists, raw = False, b''
        payload, dirs, owners = {'job_dirs': []}, [], {}
    except OSError as exc:
        raise LedgerProjectionError('jobs ledger could not be read') from exc
    else:
        exists = True
        payload, dirs, owners = _projection_payload(raw)
    return {
        'path': str(path.resolve(strict=False)), 'exists': exists, 'raw': raw,
        'payload': payload, 'job_dirs': dirs, 'owners': owners,
        'sha256': hashlib.sha256(raw).hexdigest(),
    }


def _entry_key(value: str | os.PathLike) -> str:
    expanded = os.path.expanduser(os.fspath(value))
    return os.path.normcase(os.path.realpath(os.path.abspath(expanded)))


def _entry_index(values, *, field: str) -> dict[str, str]:
    """对本次读取的每个路径仅解析一次，保留原始拼写和台账顺序。"""
    if not isinstance(values, (list, tuple)) or any(
            not isinstance(item, str) or not item.strip() for item in values):
        raise LedgerProjectionError(f'{field} contains an invalid locator')
    index = {}
    for item in values:
        key = _entry_key(item)
        if key in index:
            raise LedgerProjectionError(f'{field} contains duplicate locators')
        index[key] = item
    return index


def _merge_entry_delta(current, base, projected, transaction_id):
    """基于三份有序索引计算实际变更；保留并发写入的条目与扩展字段。"""
    existing = _entry_index(current['job_dirs'], field='current ledger')
    removed = base.keys() - projected.keys()
    owners = dict(current['owners'])
    removed_entries = [item for key, item in existing.items() if key in removed]
    if any(item in owners for item in removed_entries):
        raise LedgerProjectionError(
            'lifecycle projection cannot remove a transaction-owned ledger entry')

    new_entries = [
        item for key, item in projected.items() if key not in base and key not in existing
    ]
    retained = [item for key, item in existing.items() if key not in removed]
    owner = _lifecycle_owner_id(transaction_id)
    owners.update(dict.fromkeys(new_entries, owner))
    updated = copy.deepcopy(current['payload'])
    updated['job_dirs'] = retained + new_entries
    if owners:
        updated[_OWNERS_KEY] = owners
    else:
        updated.pop(_OWNERS_KEY, None)
    actual_added = [{'entry': item, 'expected_owner': owner} for item in new_entries]
    actual_removed = [{'entry': item, 'original_owner': None} for item in removed_entries]
    return updated, actual_added, actual_removed


def _payload_semantic_sha256(payload: dict[str, object]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
        allow_nan=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _lifecycle_owner_id(transaction_id: str) -> str:
    return hashlib.sha256(
        f'vcstudio:lifecycle-ledger:{transaction_id}'.encode('ascii')).hexdigest()


def _prune_receipt_additions(payload: dict[str, object], entries: list[str]) -> None:
    """An unregister relinquishes rollback authority over that exact added entry."""
    receipts = payload.get(_RECEIPTS_KEY)
    if not isinstance(receipts, dict):
        return
    present = set(entries)
    for receipt in receipts.values():
        if isinstance(receipt, dict) and isinstance(receipt.get('actual_added'), list):
            receipt['actual_added'] = [
                item for item in receipt['actual_added']
                if isinstance(item, dict) and item.get('entry') in present
            ]


def render_projection(payload: dict[str, object], entries) -> bytes:
    """Render a journal projection while retaining only owners whose entries remain present."""
    if not isinstance(payload, dict):
        raise LedgerProjectionError('base ledger payload is invalid')
    projected = list(_entry_index(entries, field='projected ledger').values())
    # Reuse the strict decoder so malformed owner metadata can never be normalized away.
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
    current_payload, _dirs, owners = _projection_payload(encoded)
    current_payload['job_dirs'] = projected
    projected_set = set(projected)
    retained = {entry: owner for entry, owner in owners.items() if entry in projected_set}
    if retained:
        current_payload[_OWNERS_KEY] = retained
    else:
        current_payload.pop(_OWNERS_KEY, None)
    return (json.dumps(
        current_payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')


def _load_raw(path: Path) -> list:
    """Legacy display-only fallback. Never feed this result into a mutation."""
    try:
        return _snapshot_unlocked(path)['job_dirs']
    except LedgerProjectionError:
        return []


def _fsync_directory(path: Path) -> None:
    if os.name == 'nt':
        # MOVEFILE_WRITE_THROUGH below is the Windows directory durability boundary.
        return
    flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _replace_durable(source: Path, target: Path) -> None:
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        move = ctypes.WinDLL('kernel32', use_last_error=True).MoveFileExW
        move.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        move.restype = wintypes.BOOL
        # MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH
        if not move(str(source), str(target), 0x1 | 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(source, target)


def _save_payload(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        _replace_durable(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _edit_state(path: Path):
    """Read once while locked. Commit only changed state, never a fallback empty ledger."""
    with _mutation_lock(path):
        snapshot = _snapshot_unlocked(path)
        payload = snapshot['payload']
        dirs, owners = snapshot['job_dirs'], snapshot['owners']
        yield dirs, owners
        if dirs == payload['job_dirs'] and owners == payload.get(_OWNERS_KEY, {}):
            return
        payload['job_dirs'] = dirs
        if owners:
            payload[_OWNERS_KEY] = owners
        else:
            payload.pop(_OWNERS_KEY, None)
        _prune_receipt_additions(payload, dirs)
        _save_payload(path, payload)


def _save_raw(path: Path, dirs: list) -> None:
    """Legacy helper. Retain transaction owners for all surviving entries."""
    with _edit_state(path) as (entries, owners):
        entries[:] = [str(item) for item in dirs]
        for entry in owners.keys() - set(entries):
            owners.pop(entry)


def projection_snapshot(path: str | os.PathLike | None = None) -> dict[str, object]:
    """Return a strict byte/hash/payload snapshot under the shared ledger OS lock."""
    target = _ledger_path(path)
    with _mutation_lock(target):
        return _snapshot_unlocked(target)


def merge_projection(*, transaction_id: str, base_sha256: str,
                     base_entries, projected_entries,
                     path: str | os.PathLike | None = None) -> dict[str, object]:
    """CAS-or-merge a delta and atomically persist its actual undo receipt."""
    if not _HEX32.fullmatch(str(transaction_id)):
        raise LedgerProjectionError('lifecycle transaction id is invalid')
    if not _HEX64.fullmatch(str(base_sha256)):
        raise LedgerProjectionError('base ledger hash is invalid')
    target = _ledger_path(path)
    with _mutation_lock(target):
        base = _entry_index(base_entries, field='base projection')
        projected = _entry_index(projected_entries, field='projected ledger')
        current = _snapshot_unlocked(target)
        existing_receipts = current['payload'].get(_RECEIPTS_KEY, {})
        if transaction_id in existing_receipts:
            result = dict(current)
            result['cas_matched'] = current['sha256'] == str(base_sha256)
            result['undo_receipt'] = copy.deepcopy(existing_receipts[transaction_id])
            return result
        updated, actual_added, actual_removed = _merge_entry_delta(
            current, base, projected, transaction_id)
        receipt = {
            'schema': 1, 'transaction_id': transaction_id,
            'actual_added': actual_added, 'actual_removed': actual_removed,
            'result_sha256': _payload_semantic_sha256(updated), 'applied': True,
        }
        receipts = copy.deepcopy(updated.get(_RECEIPTS_KEY, {}))
        receipts[transaction_id] = receipt
        updated[_RECEIPTS_KEY] = receipts
        # Even a semantic no-op gets a durable applied marker.  Without it rollback has no
        # authority to infer that the planned projection reached the ledger.
        _save_payload(target, updated)
        result = _snapshot_unlocked(target)
        result['cas_matched'] = current['sha256'] == str(base_sha256)
        result['undo_receipt'] = copy.deepcopy(receipt)
        return result


def rollback_projection(*, transaction_id: str,
                        path: str | os.PathLike | None = None) -> dict[str, object]:
    """Undo only the durable actual receipt; absence of an applied receipt is a strict no-op."""
    if not _HEX32.fullmatch(str(transaction_id)):
        raise LedgerProjectionError('lifecycle transaction id is invalid')
    target = _ledger_path(path)
    with _mutation_lock(target):
        current = _snapshot_unlocked(target)
        payload = copy.deepcopy(current['payload'])
        receipts = copy.deepcopy(payload.get(_RECEIPTS_KEY, {}))
        receipt = receipts.get(transaction_id)
        if not isinstance(receipt, dict) or receipt.get('applied') is not True:
            result = dict(current)
            result['rolled_back'] = False
            return result

        owners = dict(current['owners'])
        removable = {
            item['entry'] for item in receipt['actual_added']
            if owners.get(item['entry']) == item['expected_owner']
        }
        dirs = [value for value in current['job_dirs'] if value not in removable]
        for entry in removable:
            owners.pop(entry, None)
        current_keys = {_entry_key(item) for item in dirs}
        for item in receipt['actual_removed']:
            entry = item['entry']
            key = _entry_key(entry)
            if key in current_keys:
                continue
            dirs.append(entry)
            current_keys.add(key)
            original_owner = item['original_owner']
            if original_owner is not None:
                owners[entry] = original_owner

        payload['job_dirs'] = dirs
        if owners:
            payload[_OWNERS_KEY] = owners
        else:
            payload.pop(_OWNERS_KEY, None)
        receipts.pop(transaction_id, None)
        if receipts:
            payload[_RECEIPTS_KEY] = receipts
        else:
            payload.pop(_RECEIPTS_KEY, None)
        _save_payload(target, payload)
        result = _snapshot_unlocked(target)
        result['rolled_back'] = True
        result['undo_receipt'] = copy.deepcopy(receipt)
        return result


def release_projection_receipt(*, transaction_id: str,
                               path: str | os.PathLike | None = None) -> bool:
    """Drop rollback authority after the lifecycle journal is durably committed."""
    if not _HEX32.fullmatch(str(transaction_id)):
        raise LedgerProjectionError('lifecycle transaction id is invalid')
    target = _ledger_path(path)
    with _mutation_lock(target):
        current = _snapshot_unlocked(target)
        payload = copy.deepcopy(current['payload'])
        receipts = copy.deepcopy(payload.get(_RECEIPTS_KEY, {}))
        receipt = receipts.get(transaction_id)
        if not isinstance(receipt, dict):
            return False
        owners = dict(current['owners'])
        for item in receipt['actual_added']:
            if owners.get(item['entry']) == item['expected_owner']:
                owners.pop(item['entry'], None)
        if owners:
            payload[_OWNERS_KEY] = owners
        else:
            payload.pop(_OWNERS_KEY, None)
        receipts.pop(transaction_id)
        if receipts:
            payload[_RECEIPTS_KEY] = receipts
        else:
            payload.pop(_RECEIPTS_KEY, None)
        _save_payload(target, payload)
        return True


def list_dirs(path: str | os.PathLike | None = None) -> list:
    return _load_raw(_ledger_path(path))


def register_many(directories, path: str | os.PathLike | None = None) -> list[str]:
    """Append a whole import once and return exactly the entries added by this call."""
    if not isinstance(directories, (list, tuple)):
        raise ValueError('Expected a list of job directories.')
    requested = {}
    for directory in directories:
        if not os.fspath(directory).strip():
            raise ValueError('Empty job directory.')
        entry = _canonical_entry(directory)
        requested.setdefault(os.path.normcase(entry), entry)
    with _edit_state(_ledger_path(path)) as (dirs, _owners):
        known = {os.path.normcase(os.path.normpath(item)) for item in dirs}
        added = [entry for key, entry in requested.items() if key not in known]
        dirs.extend(added)
        return added


def register(job_dir: str | os.PathLike, path: str | os.PathLike | None = None) -> bool:
    """登记一个作业目录（绝对化、去重）。返回是否新增。"""
    return bool(register_many([job_dir], path))


def unregister(job_dir: str | os.PathLike, path: str | os.PathLike | None = None) -> bool:
    """移出登记（不动作业文件）。返回是否确有移除。"""
    target = _ledger_path(path)
    entry = _canonical_entry(job_dir)
    with _edit_state(target) as (dirs, owners):
        if entry not in dirs:
            return False
        dirs[:] = [item for item in dirs if item != entry]
        owners.pop(entry, None)
        return True


def register_owned(job_dir: str | os.PathLike, transaction_id: str,
                   path: str | os.PathLike | None = None) -> dict[str, bool]:
    """Idempotently register and durably attribute a newly added entry to one transaction."""
    target = _ledger_path(path)
    entry = _canonical_entry(job_dir)
    owner_id = _registration_owner_id(transaction_id)
    with _edit_state(target) as (dirs, owners):
        if entry in dirs:
            current_owner = owners.get(entry)
            if current_owner not in {None, owner_id}:
                raise RuntimeError('ledger entry is owned by another registration transaction')
            owned = current_owner == owner_id
            return {'added': owned, 'preexisting': not owned, 'owned': owned}
        dirs.append(entry)
        owners[entry] = owner_id
        return {'added': True, 'preexisting': False, 'owned': True}


def registration_state(job_dir: str | os.PathLike, transaction_id: str,
                       path: str | os.PathLike | None = None) -> dict[str, bool]:
    """Read entry/owner state under the same lock used by every mutation."""
    target = _ledger_path(path)
    entry = _canonical_entry(job_dir)
    owner_id = _registration_owner_id(transaction_id)
    with _edit_state(target) as (dirs, owners):
        present = entry in dirs
        owned = present and owners.get(entry) == owner_id
        return {'present': present, 'owned': owned, 'preexisting': present and not owned}


def unregister_owned(job_dir: str | os.PathLike, transaction_id: str,
                     path: str | os.PathLike | None = None) -> bool:
    """Remove only an entry whose durable owner is exactly this transaction."""
    target = _ledger_path(path)
    entry = _canonical_entry(job_dir)
    owner_id = _registration_owner_id(transaction_id)
    with _edit_state(target) as (dirs, owners):
        if entry not in dirs or owners.get(entry) != owner_id:
            return False
        dirs[:] = [item for item in dirs if item != entry]
        owners.pop(entry, None)
        return True


def release_registration_owner(job_dir: str | os.PathLike, transaction_id: str,
                               path: str | os.PathLike | None = None) -> bool:
    """Keep the entry but remove transient rollback authority after final verification."""
    target = _ledger_path(path)
    entry = _canonical_entry(job_dir)
    owner_id = _registration_owner_id(transaction_id)
    with _edit_state(target) as (dirs, owners):
        if entry not in dirs or owners.get(entry) != owner_id:
            return False
        owners.pop(entry, None)
        return True


def ensure_registration_released(job_dir: str | os.PathLike, transaction_id: str,
                                 path: str | os.PathLike | None = None
                                 ) -> dict[str, bool]:
    """Atomically ensure one entry exists without another transaction's owner."""
    target = _ledger_path(path)
    entry = _canonical_entry(job_dir)
    owner_id = _registration_owner_id(transaction_id)
    with _edit_state(target) as (dirs, owners):
        current_owner = owners.get(entry)
        if current_owner not in {None, owner_id}:
            raise RuntimeError('ledger entry is owned by another registration transaction')
        was_present = entry in dirs
        was_owned = current_owner == owner_id
        if not was_present:
            dirs.append(entry)
        if was_owned:
            owners.pop(entry, None)
        return {
            'present': True,
            'owned': False,
            'added': not was_present,
            'preexisting': was_present and not was_owned,
            'released': was_owned,
        }


def manifest_missing(directory: str | os.PathLike) -> bool:
    """Only a confirmed absence may be passed to automatic stale-entry cleanup."""
    try:
        manifest_mod.manifest_path(directory).lstat()
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return False


def unregister_many(directories: list[str], *, missing_only: bool = False,
                    path: str | os.PathLike | None = None) -> int:
    """Remove reviewed ledger entries in one write. Never delete job files.

    A manual selection must still match in full. Cleanup can skip entries restored,
    unregistered or claimed by a transaction since the confirmation was displayed.
    Match the recorded strings directly so a changed link cannot redirect removal.
    """
    if (not isinstance(directories, (list, tuple)) or not directories
            or any(not isinstance(d, str) or not os.path.isabs(d) or '\0' in d
                   for d in directories) or len(set(directories)) != len(directories)):
        raise ValueError('Expected a non-empty selection of unique job directories.')
    requested = set(directories)
    with _edit_state(_ledger_path(path)) as (dirs, owners):
        eligible = requested.intersection(dirs).difference(owners)
        if missing_only:
            eligible = {d for d in eligible if manifest_missing(d)}
        elif eligible != requested:
            raise LedgerProjectionError('Job selection changed or is in use. Refresh the ledger.')
        if eligible:
            dirs[:] = [d for d in dirs if d not in eligible]
        return len(eligible)


def read_job_snapshot(path: str | os.PathLike | None = None) -> tuple[list, int]:
    """读取一次台账，分别返回有效/确实缺失的条目和不可读条目数。"""
    try:
        raw = _ledger_path(path).read_bytes()
    except FileNotFoundError:
        return [], 0
    except OSError as exc:
        raise LedgerProjectionError('jobs ledger could not be read') from exc
    data = _decode_ledger(raw)

    rows, unreadable = [], 0
    seen = set()
    for directory in data['job_dirs']:
        if (not isinstance(directory, str) or not directory.strip() or '\0' in directory
                or not os.path.isabs(directory)):
            unreadable += 1
            continue
        key = os.path.normcase(os.path.normpath(directory))
        if key in seen:
            unreadable += 1
            continue
        seen.add(key)
        try:
            loaded = manifest_mod.load_manifest(directory)
            if loaded is None and not manifest_missing(directory):
                unreadable += 1
                continue
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            unreadable += 1
            continue
        rows.append((directory, loaded))
    return rows, unreadable


def load_all(path: str | os.PathLike | None = None) -> list:
    """[(job_dir, manifest|None), …]；仅目录消失或无 job.yaml 时 manifest=None。"""
    return read_job_snapshot(path)[0]
