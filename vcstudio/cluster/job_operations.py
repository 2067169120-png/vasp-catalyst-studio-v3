"""每个作业目录的线程互斥和跨进程文件锁。"""
from __future__ import annotations

import functools
import os
import threading
from contextlib import contextmanager
from weakref import WeakValueDictionary

# 调用者在整个临界区持有锁的强引用；完成的路径不常驻桌面进程。
_JOB_LOCKS = WeakValueDictionary()
_JOB_LOCKS_GUARD = threading.Lock()
_JOB_OPERATION_LOCK_FILE = '.vcstudio-job-operation.lock'
_PROJECT_SUBMISSION_LOCK_FILE = '.vcstudio-project-submit.lock'


class JobOperationBusy(RuntimeError):
    """A different process or thread currently owns a job mutation."""

    code = 'job_busy'
    busy = True
    requires_manual_recovery = False


def _canonical_job_dir(job_dir) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.normpath(str(job_dir)))))


@contextmanager
def _exclusive_job_file_lock(job_dir, action, *, create_dir=False,
                             lock_file=_JOB_OPERATION_LOCK_FILE):
    """Take a non-blocking OS lock on a stable per-job lock-file inode."""
    root = _canonical_job_dir(job_dir)
    if not os.path.isdir(root):
        if create_dir:
            os.makedirs(root, exist_ok=True)
        else:
            raise ValueError('作业目录不存在，无法执行远程操作')
    lock_path = os.path.join(root, lock_file)
    try:
        handle = open(lock_path, 'a+b')
    except OSError as exc:
        raise RuntimeError('作业操作锁不可用，未执行任何远程操作') from exc
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'\0')
            handle.flush()
            os.fsync(handle.fileno())
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except (BlockingIOError, OSError) as exc:
            raise JobOperationBusy(_busy_message(action, lock_file)) from exc
        yield
    finally:
        if locked:
            try:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                # Closing the descriptor also releases the kernel lock.
                pass
        handle.close()


def _busy_message(action, lock_file):
    if lock_file == _PROJECT_SUBMISSION_LOCK_FILE:
        return '该项目已有提交或托管写回正在执行，请等待完成后刷新'
    return f'{action}已跳过：该作业正在执行另一项提交/刷新/下载/续算操作'


@contextmanager
def _operation_lock(directory, action, lock_file, *, create_dir=False):
    root = _canonical_job_dir(directory)
    key = root if lock_file == _JOB_OPERATION_LOCK_FILE else (root, lock_file)
    with _JOB_LOCKS_GUARD:
        lock = _JOB_LOCKS.setdefault(key, threading.Lock())
    if not lock.acquire(blocking=False):
        raise JobOperationBusy(_busy_message(action, lock_file))
    try:
        with _exclusive_job_file_lock(root, action, create_dir=create_dir, lock_file=lock_file):
            yield
    finally:
        lock.release()


def job_operation(job_dir, action='远程操作', *, create_dir=False):
    """Serialize one job's read-check-remote-write operation across GUI processes."""
    return _operation_lock(job_dir, action, _JOB_OPERATION_LOCK_FILE, create_dir=create_dir)


def project_submission_operation(root):
    """Lock a real project directory before taking any individual job locks.

    Both levels are non-blocking. A member may itself be the project root,
    so its mutation lock must remain distinct from the project lock.
    """
    return _operation_lock(root, '项目提交', _PROJECT_SUBMISSION_LOCK_FILE)


def _serialized_job_argument(position: int, action: str, *, create_dir=False):
    def decorate(function):
        @functools.wraps(function)
        def wrapped(*args, **kwargs):
            job_dir = kwargs.get('job_dir')
            if job_dir is None and len(args) > position:
                job_dir = args[position]
            if job_dir is None:
                raise TypeError('缺少 job_dir')
            with job_operation(job_dir, action, create_dir=create_dir):
                return function(*args, **kwargs)
        return wrapped
    return decorate
