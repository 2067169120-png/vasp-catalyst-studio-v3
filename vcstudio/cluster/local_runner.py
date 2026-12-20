"""本机作业运行器:在本地跑分子引擎(Gaussian/ORCA 等)与后处理(Multiwfn/VMD)。

定位:VASP 平面波作业仍走远程集群(submitter.py / schedulers.py),本模块只负责**本机**
短/中任务的启动、状态查询、取消。对齐适配器口径:纯函数(命令包装)离线可测,subprocess
经 monkeypatch 替身,缺进程/坏记录一律结构化返回不抛。

作业锁保护启动/取消。等待器在收到发布许可后才启动目标,并原子写入带本次运行标识的退出码。
GUI 可另开进程读状态或取消。Windows 使用每次启动专属的 Job Object,POSIX 由独立会话的
等待器接收 FIFO 请求并终止自己的进程组。旧记录只用于查询,不作为终止进程的凭据。

中文注释允许,英文标识符。
"""
from __future__ import annotations

import base64
import errno
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

import yaml

from vcstudio.cluster.job_operations import job_operation

RUNINFO_NAME = 'local_run.yaml'   # 落 cwd:pid/cmd/started_at,供 status/cancel 读
EXITCODE_NAME = '.exit_code'      # 落 cwd:作业结束后由平台包装器写入的退出码
_TAIL_BLOCK = 8192
_TAIL_LIMIT = 256 * 1024


_WINDOWS_WRAPPER_TEMPLATE = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ([Console]::ReadLine() -cne '__RUN_ID__') { exit 125 }
$payloadJson = [System.Text.Encoding]::UTF8.GetString(
    [System.Convert]::FromBase64String('__PAYLOAD_BASE64__')
)
$payload = $payloadJson | ConvertFrom-Json
$exitCode = 127
$process = $null

try {
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = [string]$payload.file_name
    $startInfo.Arguments = [string]$payload.arguments
    $startInfo.WorkingDirectory = [Environment]::CurrentDirectory
    $startInfo.UseShellExecute = $false

    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    if (-not $process.Start()) {
        throw 'Process.Start returned false'
    }
    $process.WaitForExit()
    $exitCode = [int]$process.ExitCode
}
catch {
    [Console]::Error.WriteLine(
        ('local runner failed to start or wait for target: {0}' -f $_.Exception.Message)
    )
}
finally {
    if ($null -ne $process) {
        $process.Dispose()
    }

    $targetPath = Join-Path ([Environment]::CurrentDirectory) '__EXITCODE_NAME__'
    $tempPath = '{0}.__RUN_ID__.tmp' -f $targetPath
    [System.IO.File]::WriteAllText(
        $tempPath,
        ([string]$exitCode + ' __RUN_ID__' + [Environment]::NewLine),
        (New-Object System.Text.UTF8Encoding($false))
    )
    if ([System.IO.File]::Exists($targetPath)) {
        [System.IO.File]::Replace($tempPath, $targetPath, $null)
    }
    else {
        [System.IO.File]::Move($tempPath, $targetPath)
    }
}

exit $exitCode
"""


# 子 shell 在 fd 3 持有唯一的长驻写端,结束时由 EOF 唤醒等待器。目标不继承此 fd。
# 只有仍在本次独立会话中的等待器会向自身进程组发信号,调用者从不按外部 PID 杀组。
_POSIX_WRAPPER_TEMPLATE = r"""
IFS= read -r permit && [ "$permit" = '__RUN_ID__' ] || exit 125
pipe=".local-run.__RUN_ID__.$$"
trap 'rm -f "$pipe"' EXIT
(
    "$@" </dev/null 3>&-
    code=$?
    printf '%s __RUN_ID__\n' "$code" > '__EXITCODE_NAME__.__RUN_ID__.tmp' &&
        mv -f '__EXITCODE_NAME__.__RUN_ID__.tmp' '__EXITCODE_NAME__'
) 3>"$pipe" &
worker=$!
if IFS= read -r request <"$pipe" && [ "$request" = "__RUN_ID__:$$" ]; then
    trap '' TERM
    kill -TERM 0
fi
wait "$worker"
"""


@dataclass
class LocalJob:
    """一个本机作业:cmd(命令 argv 列表)、cwd(工作目录)、log_file(日志落点)、env(可选环境变量)。"""
    cmd: list
    cwd: str
    log_file: str
    env: dict | None = None


def _is_windows() -> bool:
    """是否 Windows 平台。单独抽成函数是为可测:测试可 monkeypatch 本函数切平台分支,
    而不去改 os.name(改 os.name 会连累 pathlib 在非 Windows 上误判 WindowsPath 崩溃)。"""
    return os.name == 'nt'


# ── 命令包装(纯函数,跨平台) ────────────────────────────────────────────────────
def _windows_powershell_executable() -> str:
    """Windows PowerShell 系统绝对路径,避免作业目录/PATH 中的同名程序劫持。"""
    system_root = os.environ.get('SystemRoot') or os.environ.get('WINDIR') or r'C:\Windows'
    return str(PureWindowsPath(system_root) / 'System32' / 'WindowsPowerShell'
               / 'v1.0' / 'powershell.exe')


def _wrap_cmd_windows(tokens: list[str], run_id: str) -> list[str]:
    """Windows 包装器:用 PowerShell 等待目标,但不让用户 argv 进入 shell 语法。"""
    payload = {
        'file_name': tokens[0] if tokens else '',
        # list2cmdline 只在这里负责 Win32/CRT argv 编码;结果不再交给 cmd.exe。
        'arguments': subprocess.list2cmdline(tokens[1:]),
    }
    payload_b64 = base64.b64encode(
        json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    ).decode('ascii')
    script = _WINDOWS_WRAPPER_TEMPLATE.replace('__PAYLOAD_BASE64__', payload_b64)
    script = script.replace('__EXITCODE_NAME__', EXITCODE_NAME).replace('__RUN_ID__', run_id)
    encoded_script = base64.b64encode(script.encode('utf-16le')).decode('ascii')
    return [
        _windows_powershell_executable(),
        '-NoLogo',
        '-NoProfile',
        '-NonInteractive',
        '-OutputFormat',
        'Text',
        '-EncodedCommand',
        encoded_script,
    ]


def _wrap_cmd(cmd: list, platform: str, run_id: str = '') -> list:
    """把作业命令包一层平台等待器,使其结束后把退出码写入 cwd/.exit_code。

    platform:'nt'/'win32'/'windows'(或以 'win' 开头)视为 Windows,其余按 POSIX。
    - POSIX:sh 的 "$@" 原样转交参数,用户数据不参与脚本拼接。
    - Windows:固定 PowerShell supervisor 通过 .NET ProcessStartInfo 直接启动目标,
      等待后原子落退出码。用户 argv 仅作为 Base64 JSON 数据传入,不会被
      cmd.exe 或 PowerShell 当作括号/管道/环境变量语法再解析。
    """
    tokens = [str(c) for c in cmd]
    plat = str(platform).lower()
    is_win = plat in ('nt', 'win32', 'windows') or plat.startswith('win')
    if is_win:
        return _wrap_cmd_windows(tokens, run_id)
    script = _POSIX_WRAPPER_TEMPLATE.replace('__EXITCODE_NAME__', EXITCODE_NAME)
    return ['sh', '-c', script.replace('__RUN_ID__', run_id), f'local-run.{run_id}', *tokens]


# ── 运行信息读写(原子写 yaml) ──────────────────────────────────────────────────
def _write_runinfo(cwd: str, info: dict) -> Path:
    target = Path(cwd) / RUNINFO_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent,
                                    prefix=target.name + '.', suffix='.tmp', delete=False)
    try:
        with f:
            yaml.safe_dump(info, f, allow_unicode=True, sort_keys=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, target)
    finally:
        Path(f.name).unlink(missing_ok=True)
    return target


def _read_runinfo(cwd: str) -> dict | None:
    p = Path(cwd) / RUNINFO_NAME
    if not p.is_file():
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
    except (yaml.YAMLError, OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _read_exit_code(cwd: str, run_id: str | None = None):
    """旧格式只含退出码。新记录必须同时匹配运行标识。"""
    p = os.path.join(str(cwd), EXITCODE_NAME)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            fields = f.read(128).split()
        if run_id is not None and fields[1:] != [run_id]:
            return None
        return int(fields[0])
    except (OSError, ValueError, IndexError):
        return None


def _tail_file(path: str | None, n: int = 20, *, start_offset: int = 0) -> str:
    """倒读最后 n 行,最多 256 KiB。追加日志只显示本次输出,截短后从零开始。"""
    if not isinstance(path, (str, os.PathLike)) or not path or n <= 0:
        return ''
    try:
        if not os.path.isfile(path):
            return ''
        with open(path, 'rb') as f:
            pos = f.seek(0, os.SEEK_END)
            if type(start_offset) is not int or not 0 <= start_offset <= pos:
                start_offset = 0
            floor = max(start_offset, pos - _TAIL_LIMIT)
            blocks = []
            breaks = 0
            while pos > floor and breaks <= n:
                size = min(_TAIL_BLOCK, pos - floor)
                pos -= size
                f.seek(pos)
                block = f.read(size)
                if len(block) < size:  # 读取期间日志被截短,不拼接两个版本
                    blocks.clear()
                    breaks = 0
                blocks.append(block)
                breaks += block.count(b'\n')
    except (OSError, ValueError):
        return ''
    data = b''.join(reversed(blocks))
    if pos > start_offset:  # 字节预算恰好截断一个 UTF-8 字符时跳过开头的续字节
        offset = 0
        while offset < min(3, len(data)) and data[offset] & 0xC0 == 0x80:
            offset += 1
        data = data[offset:]
    data = data.replace(b'\r\n', b'\n').replace(b'\r', b'\n').removesuffix(b'\n')
    return b'\n'.join(data.rsplit(b'\n', n)[-n:]).decode('utf-8', errors='replace')


# ── 进程存活探测(不引入 psutil) ───────────────────────────────────────────────
def _valid_pid(value) -> int | None:
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,10}', value):
        value = int(value)
    if type(value) is int and 1 < value <= 0x7fffffff:
        return value
    return None


@contextmanager
def _windows_process(pid):
    """CPython 的 _winapi 保留完整的指针宽度,不向 PID 投递信号。"""
    import _winapi
    handle = _winapi.OpenProcess(0x1000 | 0x00100000, False, pid)  # QUERY_LIMITED | SYNCHRONIZE
    try:
        yield handle
    finally:
        _winapi.CloseHandle(handle)


def _pid_alive_windows(pid: int) -> bool:
    import _winapi
    try:
        with _windows_process(pid) as handle:
            return _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
    except OSError as exc:
        # ERROR_INVALID_PARAMETER 表示 PID 不存在。权限不足时不放行重复启动。
        return exc.winerror != 87


def _pid_alive(pid) -> bool:
    """进程存活探测。POSIX:os.kill(pid,0)(PermissionError=存在但无权限,仍算活);
    Windows:只读查询句柄,绝不使用会投递控制台事件的 os.kill。"""
    pid = _valid_pid(pid)
    if pid is None:
        return False
    if _is_windows():
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ── 本次启动的身份与取消通道 ──────────────────────────────────────────────────
def _windows_job_api():
    import ctypes as ct
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR

    api = ct.WinDLL('kernel32', use_last_error=True)
    api.CreateJobObjectW.argtypes = [ct.c_void_p, LPCWSTR]
    api.CreateJobObjectW.restype = HANDLE
    api.OpenJobObjectW.argtypes = [DWORD, BOOL, LPCWSTR]
    api.OpenJobObjectW.restype = HANDLE
    api.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
    api.IsProcessInJob.argtypes = [HANDLE, HANDLE, ct.POINTER(BOOL)]
    api.TerminateJobObject.argtypes = [HANDLE, DWORD]
    api.GetProcessTimes.argtypes = [HANDLE] + [ct.POINTER(ct.c_uint64)] * 4
    return api


def _creation_time(api, handle):
    import ctypes as ct
    times = [ct.c_uint64() for _ in range(4)]
    if not api.GetProcessTimes(handle, *map(ct.byref, times)):
        raise ct.WinError(ct.get_last_error())
    return times[0].value


def _job_name(pid, run_id):
    return f'Local\\vcstudio.local.{pid}.{run_id}'


def _attach_windows_job(proc, run_id):
    """等待器尚未启动目标。先把它加入全新的作业,并让它持有不可继承的查询句柄。"""
    import _winapi
    import ctypes as ct
    api = _windows_job_api()
    ct.set_last_error(0)
    job = api.CreateJobObjectW(None, _job_name(proc.pid, run_id))
    if not job:
        raise ct.WinError(ct.get_last_error())
    try:
        if ct.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise FileExistsError('本机作业标识已被占用')
        handle = int(proc._handle)  # Popen 保有本次 CreateProcess 返回的原始进程句柄
        if not api.AssignProcessToJobObject(job, handle):
            raise ct.WinError(ct.get_last_error())
        _winapi.DuplicateHandle(_winapi.GetCurrentProcess(), job, handle, 0x4, False, 0)
        return _creation_time(api, handle)
    finally:
        _winapi.CloseHandle(job)


def _windows_run(cwd, pid, run_id, identity, *, terminate=False):
    """打开后在同一对句柄上核验创建时间、成员关系与存活,不再按 PID 查找或杀树。"""
    import _winapi
    import ctypes as ct
    from ctypes.wintypes import BOOL
    api = _windows_job_api()
    access = 0x4 | (0x8 if terminate else 0)  # JOB_OBJECT_QUERY / JOB_OBJECT_TERMINATE
    job = api.OpenJobObjectW(access, False, _job_name(pid, run_id))
    if not job:
        if ct.get_last_error() == 2:  # ERROR_FILE_NOT_FOUND
            return False
        raise ct.WinError(ct.get_last_error())
    try:
        with _windows_process(pid) as handle:
            member = BOOL()
            if not api.IsProcessInJob(handle, job, ct.byref(member)):
                raise ct.WinError(ct.get_last_error())
            if (not member.value or _creation_time(api, handle) != identity
                    or _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_TIMEOUT):
                return False
            if terminate:
                if _read_exit_code(cwd, run_id) is not None:
                    return False
                if not api.TerminateJobObject(job, 1):
                    raise ct.WinError(ct.get_last_error())
            return True
    finally:
        _winapi.CloseHandle(job)


def _pipe_path(cwd, pid, run_id):
    return Path(cwd) / f'.local-run.{run_id}.{pid}'


def _pipe_identity(st):
    if stat.S_ISFIFO(st.st_mode):
        return f'{st.st_dev}:{st.st_ino}'
    return None


def _prepare_run(cwd, proc, run_id):
    if _is_windows():
        return _attach_windows_job(proc, run_id)
    pipe = _pipe_path(cwd, proc.pid, run_id)
    os.mkfifo(pipe, 0o600)
    identity = _pipe_identity(pipe.lstat())
    if not identity:
        raise OSError('无法确认本次启动的取消管道')
    return identity


def _posix_waiter_matches(pid, run_id):
    """Linux 额外校验 sh -c 的 $0,避免将残留 FIFO 与复用的会话号配对。"""
    if not sys.platform.startswith('linux'):
        return True  # 其他 POSIX 系统只经本次启动独有的 FIFO 请求等待器自行取消
    with open(f'/proc/{pid}/cmdline', 'rb') as f:
        argv = f.read(4096).split(b'\0', 4)
    return (len(argv) == 5 and argv[1] == b'-c'
            and argv[3] == f'local-run.{run_id}'.encode('ascii'))


def _posix_run(cwd, pid, run_id, identity, *, terminate=False):
    """确认独立会话、组长和本次 FIFO。即使 PID 随后复用,也只向原 FIFO 写入请求。"""
    pipe = _pipe_path(cwd, pid, run_id)
    deadline = time.monotonic() + 1
    try:
        if (not identity or _pipe_identity(pipe.lstat()) != identity
                or os.getpgid(pid) != pid or os.getsid(pid) != pid
                or not _posix_waiter_matches(pid, run_id)):
            return False
        if not terminate:
            return True
        while True:
            try:
                fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                break
            except OSError as exc:
                # 刚发布时等待器尚未执行到 read。绝不阻塞在已退出进程留下的管道。
                if exc.errno != errno.ENXIO or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        try:
            if _pipe_identity(os.fstat(fd)) != identity or _read_exit_code(cwd, run_id) is not None:
                return False
            request = f'{run_id}:{pid}\n'.encode('ascii')
            return os.write(fd, request) == len(request)
        finally:
            os.close(fd)
    except (FileNotFoundError, ProcessLookupError, BrokenPipeError):
        return False


def _run_active(cwd, info, *, terminate=False):
    pid = _valid_pid(info.get('pid'))
    if pid is None:
        raise ValueError('本机运行记录缺少有效 pid')
    if 'run_id' not in info:
        return not terminate and _pid_alive(pid)
    run_id = info['run_id']
    identity = info.get('process_identity')
    if (not isinstance(run_id, str) or not re.fullmatch('[0-9a-f]{32}', run_id)
            or not identity or info.get('cwd') != os.path.normcase(os.path.realpath(cwd))):
        raise ValueError('本机运行记录缺少有效身份或目录不匹配')
    if _is_windows():
        if type(identity) is not int or identity <= 0:
            raise ValueError('本机运行记录的进程创建时间无效')
        return _windows_run(cwd, pid, run_id, identity, terminate=terminate)
    if not isinstance(identity, str) or not re.fullmatch('[0-9]+:[0-9]+', identity):
        raise ValueError('本机运行记录的管道标识无效')
    return _posix_run(cwd, pid, run_id, identity, terminate=terminate)


# ── 启动 / 状态 / 取消 / 阻塞运行 ───────────────────────────────────────────────
def _validate_job(job):
    if not job.cwd:
        raise ValueError('本机作业目录为空')
    if not job.cmd or not str(job.cmd[0]):
        raise ValueError('本机命令为空')
    if not isinstance(job.log_file, (str, os.PathLike)) or not job.log_file:
        raise ValueError('本机日志路径无效')


def start(job: LocalJob) -> dict:
    """后台启动作业。目录互斥覆盖检查旧记录、准备等待器、发布记录和放行目标。"""
    cwd = str(job.cwd)
    try:
        _validate_job(job)
        with job_operation(cwd, '本机启动', create_dir=True):
            previous = _read_runinfo(cwd)
            if previous is None and (Path(cwd) / RUNINFO_NAME).exists():
                raise ValueError('无法读取已有的本机运行记录')
            if previous is not None and _read_exit_code(cwd, previous.get('run_id')) is None:
                if _run_active(cwd, previous):
                    raise RuntimeError('该目录已有本机作业正在运行')
            return _launch(job, cwd, previous)
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError,
            yaml.YAMLError) as exc:
        return {'ok': False, 'pid': None, 'error': f'启动失败:{exc}'}


def _publish(cwd, info, previous, stdin):
    """先发布新记录再移除旧退出码。放行前失败时恢复旧记录和已知的退出结果。"""
    marker = Path(cwd) / EXITCODE_NAME
    old_code = _read_exit_code(cwd, previous.get('run_id')) if previous else None
    _write_runinfo(cwd, info)
    try:
        marker.unlink(missing_ok=True)
        permit = (info['run_id'] + '\n').encode('ascii')
        if stdin.write(permit) != len(permit):
            raise OSError('等待器未收到完整的启动许可')
    except BaseException:
        if previous is None:
            (Path(cwd) / RUNINFO_NAME).unlink(missing_ok=True)
        else:
            if old_code is not None and not marker.exists():
                with marker.open('x', encoding='utf-8') as f:
                    f.write(f"{old_code} {previous.get('run_id', '')}".rstrip() + '\n')
            _write_runinfo(cwd, previous)
        raise


def _launch(job, cwd, previous):
    run_id = uuid.uuid4().hex
    wrapped = _wrap_cmd(job.cmd, os.name, run_id)
    popen_kw: dict = {}
    if _is_windows():
        popen_kw['creationflags'] = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                                     | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    else:
        popen_kw['start_new_session'] = True
        popen_kw['executable'] = '/bin/sh'
    env = {**os.environ, **job.env} if job.env else None
    with open(job.log_file, 'ab') as log:
        log_start = log.tell()
        proc = subprocess.Popen(wrapped, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.PIPE, bufsize=0, env=env, **popen_kw)
    identity = None
    try:
        identity = _prepare_run(cwd, proc, run_id)
        _publish(cwd, {
            'pid': proc.pid, 'run_id': run_id, 'process_identity': identity,
            'cwd': os.path.normcase(os.path.realpath(cwd)),
            'cmd': [str(c) for c in job.cmd],
            'wrapped': wrapped,
            'log_file': os.path.abspath(job.log_file),
            'log_start': log_start,
            'started_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        }, previous, proc.stdin)
    except BaseException:
        # 尚未放行目标。EOF 使等待器自行退出,不根据磁盘记录发送任何终止信号。
        with suppress(OSError):
            proc.stdin.close()
        with suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=2)
        if identity and not _is_windows():
            with suppress(OSError):
                _pipe_path(cwd, proc.pid, run_id).unlink(missing_ok=True)
        raise
    with suppress(OSError):
        proc.stdin.close()
    return {'ok': True, 'pid': proc.pid, 'error': ''}


def status(cwd: str) -> dict:
    """查询本机作业状态。返回 {'state','pid','exit_code','log_tail'}。

    state:NOT_STARTED(无 local_run.yaml)/ RUNNING(进程在且无退出码)/
    DONE(退出码 0)/ FAILED(退出码非 0,或进程已不在却没写退出码——被杀/崩溃/重启)。
    """
    info = _read_runinfo(cwd)
    if not info:
        return {'state': 'NOT_STARTED', 'pid': None, 'exit_code': None, 'log_tail': ''}
    pid = _valid_pid(info.get('pid'))
    log_tail = _tail_file(info.get('log_file'), 20, start_offset=info.get('log_start', 0))
    exit_code = _read_exit_code(cwd, info.get('run_id'))
    if exit_code is None:
        try:
            if _run_active(cwd, info):
                return {'state': 'RUNNING', 'pid': pid, 'exit_code': None, 'log_tail': log_tail}
        except (OSError, ValueError):
            pass
        # 等待器可能恰好在首次读文件与探活之间退出。
        exit_code = _read_exit_code(cwd, info.get('run_id'))
    if exit_code is not None:
        state = 'DONE' if exit_code == 0 else 'FAILED'
        return {'state': state, 'pid': pid, 'exit_code': exit_code, 'log_tail': log_tail}
    # 无退出码且进程已不在:异常终止(被 cancel 杀掉/崩溃/机器重启中断)
    return {'state': 'FAILED', 'pid': pid, 'exit_code': None, 'log_tail': log_tail}


def cancel(cwd: str) -> dict:
    """只取消本目录、本次启动且仍存活的等待器所管理的作业。"""
    try:
        with job_operation(cwd, '本机取消'):
            info = _read_runinfo(cwd)
            if not info or _valid_pid(info.get('pid')) is None:
                raise ValueError('无有效本地运行记录(local_run.yaml 缺失或 pid 无效)')
            if _read_exit_code(cwd, info.get('run_id')) is not None:
                raise ValueError('本机作业已结束')
            if not _run_active(cwd, info, terminate=True):
                raise ValueError('进程已退出或无法确认本次启动的进程身份')
    except (OSError, ValueError, RuntimeError) as exc:
        return {'ok': False, 'error': f'取消失败:{exc}'}
    return {'ok': True, 'error': ''}


def run_blocking(job: LocalJob, timeout: int = 600) -> dict:
    """阻塞跑一个短作业(Multiwfn/VMD 这类秒~分钟级)。返回 {'ok','exit_code','log_tail','elapsed_s'}。

    直接 subprocess.run 拿退出码(无需 shell 包装 / .exit_code 那套异步机制);超时/启动失败
    结构化返回不抛。stdout/stderr 覆盖写入 job.log_file。
    """
    cwd = str(job.cwd)
    t0 = time.time()
    try:
        _validate_job(job)
        os.makedirs(cwd, exist_ok=True)
        env = {**os.environ, **job.env} if job.env else None
        with open(job.log_file, 'wb') as log:
            proc = subprocess.run([str(c) for c in job.cmd], cwd=cwd,
                                  stdout=log, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, env=env, timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        return {'ok': False, 'exit_code': None, 'elapsed_s': round(time.time() - t0, 2),
                'log_tail': _tail_file(job.log_file, 20), 'error': f'超时({timeout}s)已放弃'}
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as e:
        return {'ok': False, 'exit_code': None, 'elapsed_s': round(time.time() - t0, 2),
                'log_tail': '', 'error': f'启动失败:{e}'}
    return {'ok': code == 0, 'exit_code': code, 'elapsed_s': round(time.time() - t0, 2),
            'log_tail': _tail_file(job.log_file, 20),
            'error': '' if code == 0 else f'退出码 {code}'}
