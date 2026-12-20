"""本机运行器的有界日志、目录互斥、发布失败和跨进程取消边界。"""
import io
import json
import os
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from vcstudio.cluster import local_runner as lr
from vcstudio.cluster.job_operations import JobOperationBusy, job_operation


def _job(root, script='print(1)'):
    return lr.LocalJob([sys.executable, '-c', script], str(root), str(root / 'run.log'))


@pytest.mark.parametrize('suffix', ['行末', '行末\n', '行末\r\n'])
def test_tail_counts_blank_lines_and_decodes_across_blocks(tmp_path, suffix):
    path = tmp_path / 'log'
    last = ['中文' * 1800, '', '倒数第二', '行末']
    path.write_bytes(('旧\n' + '\r\n'.join(last[:-1]) + '\r\n' + suffix).encode())
    assert lr._tail_file(str(path), 4) == '\n'.join(last)
    assert lr._tail_file(str(path), 0) == ''
    path.write_bytes(b'new\n\n\n')
    assert lr._tail_file(str(path), 3) == 'new\n\n'
    path.write_bytes(b'cut \xe4\xb8')
    assert lr._tail_file(str(path)) == 'cut \ufffd'


@pytest.mark.parametrize('many_lines', [True, False])
def test_tail_reads_only_bounded_suffix(tmp_path, monkeypatch, many_lines):
    path = tmp_path / 'huge.log'
    path.touch()
    data = (('中文\n' if many_lines else '中文') * 200_000).encode()
    reads = []

    class Reader(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 65536
            reads.append(size)
            return super().read(size)

        def readlines(self, *args):
            pytest.fail('must not load the entire log')

    monkeypatch.setattr(lr, 'open', lambda *a, **kw: Reader(data), raising=False)
    tail = lr._tail_file(str(path))
    assert 0 < sum(reads) <= (65536 if many_lines else 256 * 1024)
    if many_lines:
        assert tail.splitlines() == ['中文'] * 20
    else:
        assert tail.endswith('中文') and '\ufffd' not in tail


def test_tail_does_not_join_bytes_from_old_and_truncated_log(tmp_path, monkeypatch):
    log = tmp_path / 'log'
    log.touch()

    class RotatingLog(io.BytesIO):
        def read(self, size=-1):
            result = super().read(size)
            if self.tell() == 2 * lr._TAIL_BLOCK:
                self.seek(0)
                self.truncate()
                self.write('新日志\n'.encode())
            return result

    stream = RotatingLog(b'x' * (2 * lr._TAIL_BLOCK))
    monkeypatch.setattr(lr, 'open', lambda *a, **kw: stream, raising=False)
    assert lr._tail_file(str(log)) == '新日志'


@pytest.fixture
def no_spawn(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('a blocked start must not launch a process')

    monkeypatch.setattr(lr.subprocess, 'Popen', unexpected)


def test_busy_directory_rejects_another_thread(tmp_path, no_spawn):
    with job_operation(tmp_path), ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(lr.start, _job(tmp_path)).result(timeout=5)
    assert not result['ok'] and result['pid'] is None and result['error']
    assert not (tmp_path / 'run.log').exists()


@pytest.mark.parametrize('setup', ['bad_cwd', 'bad_log', 'empty_cmd'])
def test_setup_error_is_structured_before_spawn(tmp_path, setup, no_spawn):
    job = _job(tmp_path)
    if setup == 'bad_cwd':
        path = tmp_path / 'not-a-directory'
        path.touch()
        job.cwd = str(path)
    elif setup == 'bad_log':
        job.log_file = str(tmp_path)
    else:
        job.cmd = []
    failure = lr.start(job)
    assert not failure['ok'] and failure['pid'] is None and failure['error']
    blocked = lr.run_blocking(job)
    assert not blocked['ok'] and blocked['exit_code'] is None and blocked['error']
    assert not (tmp_path / lr.RUNINFO_NAME).exists()


def test_live_legacy_job_blocks_start(tmp_path, monkeypatch, no_spawn):
    lr._write_runinfo(str(tmp_path), {'pid': 4242})
    monkeypatch.setattr(lr, '_pid_alive', lambda pid: True)
    assert not lr.start(_job(tmp_path))['ok']
    assert lr._read_runinfo(str(tmp_path)) == {'pid': 4242}


@pytest.mark.parametrize('raw', [b'pid: []\n', b'pid: 4242\nrun_id: broken\n', b'\xff', b'{}'])
def test_corrupt_record_is_not_a_start_or_cancel_permit(tmp_path, monkeypatch, no_spawn, raw):
    record = tmp_path / lr.RUNINFO_NAME
    record.write_bytes(raw)
    monkeypatch.setattr(lr, '_pid_alive', lambda pid: True)
    assert not lr.cancel(str(tmp_path))['ok']
    assert not lr.start(_job(tmp_path))['ok']
    assert record.read_bytes() == raw


def test_failed_spawn_preserves_previous_result(tmp_path, monkeypatch):
    lr._write_runinfo(str(tmp_path), {'pid': 4242})
    (tmp_path / lr.EXITCODE_NAME).write_bytes(b'7\n')
    monkeypatch.setattr(lr, '_pid_alive', lambda pid: False)

    def fail(*args, **kwargs):
        raise OSError('synthetic spawn error')

    monkeypatch.setattr(lr.subprocess, 'Popen', fail)
    result = lr.start(_job(tmp_path))
    assert not result['ok'] and result['pid'] is None and 'spawn error' in result['error']
    assert lr.status(str(tmp_path))['exit_code'] == 7


def test_new_run_does_not_show_previous_log_or_exit_code(tmp_path):
    root = str(tmp_path)
    log = tmp_path / 'run.log'
    log.write_bytes(b'previous job with no final newline')
    lr._write_runinfo(root, {'pid': 4242, 'log_file': str(log)})
    (tmp_path / lr.EXITCODE_NAME).write_bytes(b'9\n')
    result = lr.start(_job(tmp_path, 'print("new")'))
    assert result['ok']
    _wait_for(lambda: lr.status(root)['state'] != 'RUNNING', timeout=60)
    assert lr.status(root) == {
        'pid': result['pid'], 'state': 'DONE', 'exit_code': 0, 'log_tail': 'new',
    }
    assert log.read_bytes().startswith(b'previous job')
    log.write_bytes(b'rotated\n')
    assert lr.status(root)['log_tail'] == 'rotated'


def test_unremovable_exit_code_does_not_replace_previous_record(tmp_path, monkeypatch):
    root = str(tmp_path)
    previous = {'pid': 4242, 'cmd': ['old']}
    lr._write_runinfo(root, previous)
    marker = tmp_path / lr.EXITCODE_NAME
    marker.write_bytes(b'0\n')
    proc = SimpleNamespace(pid=5252, stdin=io.BytesIO(), wait=lambda timeout: 0)
    monkeypatch.setattr(lr.subprocess, 'Popen', lambda *args, **kwargs: proc)
    monkeypatch.setattr(lr, '_prepare_run', lambda *args: 12345)
    unlink = Path.unlink

    def refuse_marker(path, *args, **kwargs):
        if path == marker:
            raise PermissionError('locked marker')
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', refuse_marker)
    result = lr.start(_job(tmp_path))
    assert not result['ok'] and result['pid'] is None
    assert lr._read_runinfo(root) == previous and marker.read_bytes() == b'0\n'
    assert proc.stdin.closed


def test_runinfo_replace_failure_leaves_no_temp(tmp_path, monkeypatch):
    lr._write_runinfo(str(tmp_path), {'pid': 4242})

    def fail(*args):
        raise PermissionError('synthetic replace failure')

    monkeypatch.setattr(lr.os, 'replace', fail)
    with pytest.raises(PermissionError):
        lr._write_runinfo(str(tmp_path), {'pid': 5252})
    assert lr._read_runinfo(str(tmp_path)) == {'pid': 4242}
    assert not list(tmp_path.glob('*.tmp'))


def test_failed_publication_does_not_release_target(tmp_path, monkeypatch):
    proc = SimpleNamespace(pid=4242, stdin=io.BytesIO(), wait=lambda timeout: 0)
    monkeypatch.setattr(lr.subprocess, 'Popen', lambda *args, **kwargs: proc)
    monkeypatch.setattr(lr, '_prepare_run', lambda *args: 12345)

    def fail(*args):
        raise PermissionError('synthetic publish failure')

    monkeypatch.setattr(lr, '_write_runinfo', fail)
    result = lr.start(_job(tmp_path))
    assert not result['ok'] and result['pid'] is None and 'publish failure' in result['error']
    assert proc.stdin.closed
    assert lr._read_runinfo(str(tmp_path)) is None


def test_broken_permit_pipe_restores_prior_result(tmp_path, monkeypatch):
    class BrokenPipe(io.BytesIO):
        def write(self, data):
            raise BrokenPipeError('waiting process exited')

    root = str(tmp_path)
    previous = _record(root)
    lr._write_runinfo(root, previous)
    (tmp_path / lr.EXITCODE_NAME).write_text('3 ' + previous['run_id'], encoding='utf-8')
    proc = SimpleNamespace(pid=5252, stdin=BrokenPipe(), wait=lambda timeout: 125)
    monkeypatch.setattr(lr.subprocess, 'Popen', lambda *a, **k: proc)
    monkeypatch.setattr(lr, '_prepare_run', lambda *args: 12345)
    result = lr.start(_job(tmp_path))
    assert not result['ok'] and result['pid'] is None and 'exited' in result['error']
    assert proc.stdin.closed and lr._read_runinfo(root) == previous
    assert lr.status(root)['exit_code'] == 3


def _other_interpreter(root, script):
    """短时独立客户端,与 GUI 重新打开本机运行记录相同。"""
    result = subprocess.run(
        [sys.executable, '-c', 'import sys, json\n'
         'from vcstudio.cluster import local_runner as lr\n'
         'cwd = sys.argv[1]\n' + script, str(root)],
        cwd=Path(lr.__file__).resolve().parents[2],
        capture_output=True, text=True, encoding='utf-8', timeout=15, check=True,
    )
    return json.loads(result.stdout)


def test_lock_excludes_another_interpreter(tmp_path):
    with job_operation(tmp_path):
        result = _other_interpreter(tmp_path, (
            'def unexpected(*args, **kwargs): raise AssertionError("Popen")\n'
            'lr.subprocess.Popen = unexpected\n'
            'job = lr.LocalJob([sys.executable, "-c", "pass"], cwd, cwd + "/run.log")\n'
            'print(json.dumps(lr.start(job)))'
        ))
    assert not result['ok'] and result['pid'] is None and result['error']
    assert not (tmp_path / 'run.log').exists()


def _wait_for(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    assert predicate()


def test_only_original_launch_can_be_cancelled_across_clients(tmp_path):
    # 客户端先退出,等待器和测试 Python 目标保留。目标即使未收到取消也会自行结束。
    root = str(tmp_path)
    target = (
        'import sys, time\n'
        'sys.path.insert(0, sys.argv[1])\n'
        'from vcstudio.cluster.job_operations import job_operation\n'
        'with job_operation("target-lock", create_dir=True):\n'
        '    print("fixture ready", flush=True)\n'
        '    time.sleep(8)\n'
    )
    result = _other_interpreter(tmp_path, (
        'import os\n'
        f'script = {target!r}\n'
        'cmd = [sys.executable, "-c", script, os.getcwd()]\n'
        'job = lr.LocalJob(cmd, cwd, cwd + "/run.log")\n'
        'print(json.dumps(lr.start(job)))'
    ))
    assert result['ok'], result
    info = lr._read_runinfo(root)
    assert info['pid'] == result['pid']
    _wait_for(lambda: 'fixture ready' in lr.status(root)['log_tail'], timeout=60)
    assert lr.status(root)['state'] == 'RUNNING'
    with pytest.raises(JobOperationBusy), job_operation(tmp_path / 'target-lock'):
        pytest.fail('fixture is not holding its lock')
    duplicate = lr.start(_job(tmp_path))
    assert not duplicate['ok'] and duplicate['pid'] is None
    assert lr._read_runinfo(root) == info

    wrong = info['process_identity'] + 1 if lr._is_windows() else '0:0'
    lr._write_runinfo(root, {**info, 'process_identity': wrong})
    assert not lr.cancel(root)['ok']
    lr._write_runinfo(root, info)
    assert lr.status(root)['state'] == 'RUNNING'
    assert lr.cancel(root) == {'ok': True, 'error': ''}
    _wait_for(lambda: lr.status(root)['state'] != 'RUNNING')
    assert lr.status(root)['state'] == 'FAILED'

    def target_exited():
        try:
            with job_operation(tmp_path / 'target-lock'):
                return True
        except JobOperationBusy:
            return False

    _wait_for(target_exited, timeout=3)
    assert not lr.cancel(root)['ok']


def test_real_waiter_exits_without_running_on_publication_failure(tmp_path, monkeypatch):
    started = []
    popen = lr.subprocess.Popen

    def track(*args, **kwargs):
        proc = popen(*args, **kwargs)
        started.append(proc)
        return proc

    def fail(*args, **kwargs):
        raise PermissionError('publish error')

    monkeypatch.setattr(lr.subprocess, 'Popen', track)
    monkeypatch.setattr(lr, '_write_runinfo', fail)
    job = _job(tmp_path, 'from pathlib import Path; Path("target-ran").touch()')
    result = lr.start(job)
    assert not result['ok'] and 'publish error' in result['error']
    assert started[0].wait(timeout=60) == 125
    assert not (tmp_path / 'target-ran').exists()
    assert not (tmp_path / lr.EXITCODE_NAME).exists()
    assert not list(tmp_path.glob('.local-run.*'))


def _record(root):
    return {'pid': 4242, 'run_id': 'b' * 32, 'process_identity': '7:9',
            'cwd': os.path.normcase(os.path.realpath(root))}


@pytest.mark.parametrize('invalid', [None, -1, 0, 1, True, 42.5, 'wrong', '9' * 500, [], {}])
def test_invalid_pid_cannot_be_used(tmp_path, invalid, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('invalid PID reached an OS probe')

    for name in ('_pid_alive', '_windows_run', '_posix_run'):
        monkeypatch.setattr(lr, name, unexpected)
    lr._write_runinfo(str(tmp_path), {'pid': invalid, 'log_file': [1]})
    assert lr.status(str(tmp_path))['state'] == 'FAILED'
    assert not lr.cancel(str(tmp_path))['ok']


def test_exit_code_must_belong_to_current_launch(tmp_path, monkeypatch, no_spawn):
    root = str(tmp_path)
    info = _record(root)
    lr._write_runinfo(root, info)
    monkeypatch.setattr(lr, '_run_active', lambda *a, **kw: True)
    marker = tmp_path / lr.EXITCODE_NAME
    for old in (b'0\n', b'7 ' + b'a' * 32, b'\xff', b''):
        marker.write_bytes(old)
        assert lr.status(root)['state'] == 'RUNNING'
        assert not lr.start(_job(tmp_path))['ok']
        assert marker.read_bytes() == old
    marker.write_text('0 ' + info['run_id'], encoding='utf-8')
    assert lr.status(root)['state'] == 'DONE'
    assert not lr.cancel(root)['ok']


def test_linux_waiter_checks_fixed_argv_position(monkeypatch):
    token = 'a' * 32
    argv = lr._wrap_cmd(['python', '-c', 'pass'], 'posix', token)
    monkeypatch.setattr(lr, 'sys', SimpleNamespace(platform='linux'))

    def fake_open(path, mode):
        assert path == '/proc/4242/cmdline' and mode == 'rb'
        return io.BytesIO(('\0'.join(argv) + '\0').encode())

    monkeypatch.setattr(lr, 'open', fake_open, raising=False)
    assert lr._posix_waiter_matches(4242, token)
    assert not lr._posix_waiter_matches(4242, 'b' * 32)
    argv.insert(3, 'unrelated')
    assert not lr._posix_waiter_matches(4242, token)


@pytest.mark.parametrize('problem', ['wrong_group', 'wrong_session', 'replaced', 'dead',
                                     'reused', 'completed', None])
def test_posix_only_writes_to_original_fifo(tmp_path, problem, monkeypatch):
    root = str(tmp_path)
    info = _record(root)
    lr._write_runinfo(root, info)
    writes = []
    fifo = SimpleNamespace(st_mode=stat.S_IFIFO, st_dev=7, st_ino=9)
    swapped = SimpleNamespace(st_mode=stat.S_IFREG, st_dev=7, st_ino=9)

    def group(pid):
        if problem == 'dead':
            raise ProcessLookupError()
        return pid + (problem == 'wrong_group')

    def write(fd, data):
        writes.append(data)
        return len(data)

    def check_fd(fd):
        if problem == 'completed':
            (tmp_path / lr.EXITCODE_NAME).write_text('0 ' + info['run_id'], encoding='utf-8')
        return swapped if problem == 'replaced' else fifo

    fake_os = SimpleNamespace(
        path=os.path, getpgid=group, getsid=lambda pid: pid + (problem == 'wrong_session'),
        O_WRONLY=1, O_NONBLOCK=2, O_NOFOLLOW=4, open=lambda *args: 42,
        fstat=check_fd, close=lambda fd: None,
        write=write,
    )
    monkeypatch.setattr(lr, '_is_windows', lambda: False)
    monkeypatch.setattr(lr, '_posix_waiter_matches', lambda *a: problem != 'reused')
    monkeypatch.setattr(lr, '_pipe_path', lambda *a: SimpleNamespace(lstat=lambda: fifo))
    monkeypatch.setattr(lr, 'os', fake_os)
    result = lr.cancel(root)
    assert result['ok'] is (problem is None)
    assert writes == ([] if problem else [b'b' * 32 + b':4242\n'])


@pytest.mark.parametrize('problem', ['other_job', 'reused', 'ended', 'denied', 'completed', None])
def test_windows_only_terminates_verified_job_handle(tmp_path, problem, monkeypatch):
    root = str(tmp_path)
    info = {**_record(root), 'process_identity': 1234}
    lr._write_runinfo(root, info)
    calls = []
    closed = []

    def membership(process, job, member):
        assert (process, job) == (101, 202)
        member._obj.value = problem != 'other_job'
        return True

    def created(api, process):
        if problem == 'denied':
            raise PermissionError('not accessible')
        if problem == 'completed':
            (tmp_path / lr.EXITCODE_NAME).write_text('0 ' + info['run_id'], encoding='utf-8')
        return 8888 if problem == 'reused' else 1234

    def terminate(job, code):
        calls.append(job)
        return True

    fake_api = SimpleNamespace(
        OpenJobObjectW=lambda *args: 202, IsProcessInJob=membership,
        TerminateJobObject=terminate,
    )
    fake_windows = SimpleNamespace(
        OpenProcess=lambda *args: 101, CloseHandle=closed.append, WAIT_TIMEOUT=258,
        WaitForSingleObject=lambda *args: 0 if problem == 'ended' else 258,
    )
    monkeypatch.setattr(lr, '_is_windows', lambda: True)
    monkeypatch.setattr(lr, '_windows_job_api', lambda: fake_api)
    monkeypatch.setattr(lr, '_creation_time', created)
    monkeypatch.setitem(sys.modules, '_winapi', fake_windows)
    result = lr.cancel(root)
    assert closed == [101, 202]
    assert calls == ([] if problem else [202])
    assert result['ok'] is (problem is None)
