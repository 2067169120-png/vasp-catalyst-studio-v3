"""从本地状态和提交记录计算核时，不调用调度器。

每一轮按首次 RUNNING 到其后终态计时，扣除中途重新排队的时段。已结束的轮次
漏采 RUNNING 时使用 SUBMITTED 并标记可能包含排队。各轮独立匹配核数，跨轮等待不计入。
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone

TERMINAL_STATES = ('DONE', 'FAILED', 'UNCONVERGED', 'NEEDS_HUMAN')
_PENDING_STATES = ('UPLOADED', 'SUBMITTED', 'QUEUED')


def _parse_iso(value):
    # Python 3.10 的 fromisoformat 尚不接受 Z 后缀。
    raw = str(value or '').strip()
    try:
        return datetime.fromisoformat(raw[:-1] + '+00:00' if raw.endswith('Z') else raw)
    except (TypeError, ValueError, OverflowError):
        return None


def _same_clock(value, now):
    """旧的无时区记录依照本地时钟解释，有偏移的记录保留其实际时刻。"""
    if value is None or value.tzinfo is now.tzinfo:
        return value
    if now.tzinfo is not None:
        return value.astimezone(now.tzinfo)
    return value.astimezone().replace(tzinfo=None)


def _history_groups(manifest):
    history = manifest.get('state_history') or []
    if not isinstance(history, (list, tuple)) or any(not isinstance(h, dict) for h in history):
        raise ValueError('作业状态记录格式错误')
    current = []
    groups = []
    for item in history:
        state = item.get('state')
        if state in ('SUBMITTED', 'RUNNING'):
            if state == 'SUBMITTED' and current:
                raise ValueError('两次提交之间缺少终态，无法区分轮次')
            current.append(item)
        elif state == 'QUEUED' and current and current[-1]['state'] == 'RUNNING':
            # 只保留从运行回到队列的时点，忽略首次启动前和重复的排队观测。
            current.append(item)
        elif state in TERMINAL_STATES and current:
            groups.append([*current, item])
            current = []
    if current:
        # 保留未开始的续算轮次占位，避免把其提交核数错配给前一轮。
        groups.append(current)
    elif manifest.get('state') == 'RUNNING':
        raise ValueError('在跑作业缺少本轮运行记录，无法计时')
    return groups


def _window(group, manifest_state, now, *, cutoff=None, unconfirmed=False):
    running = next((h for h in group if h.get('state') == 'RUNNING'), None)
    last_state = group[-1]['state']
    active = last_state == 'RUNNING'
    if last_state not in TERMINAL_STATES:
        if running is None and manifest_state in _PENDING_STATES:
            return None, None, False, None
        if running is None or manifest_state != last_state:
            raise ValueError('当前状态与运行记录不一致，无法计时')
    end = now if active else _same_clock(_parse_iso(group[-1].get('at')), now)
    if end is None:
        raise ValueError('终态缺时间戳，无法计时')
    # 窗口外的旧轮次不需要起点和核数，但保留终点供后续轮次检查重叠。
    if cutoff is not None and end < cutoff:
        return None, end, False, None
    if running is None and unconfirmed:
        raise ValueError('作业已取消或未观测到续算启动，无法按提交时间计时')
    start = _same_clock(_parse_iso((running or group[0]).get('at')), now)
    if start is None:
        raise ValueError('提交/运行状态缺时间戳，无法计时')
    if end < start or end > now:
        raise ValueError('状态时间戳倒挂或位于未来，不计入')
    note = '起点按 SUBMITTED（未观测到 RUNNING，可能含排队）' if running is None else None
    return start, end, active, note


def _elapsed_hours(group, start, end):
    """同一提交重新排队后，到下一次运行或本轮结束前不累计核时。"""
    elapsed = end - start
    previous = start
    for index, item in enumerate(group):
        if item['state'] != 'QUEUED':
            continue
        paused = _same_clock(_parse_iso(item.get('at')), start)
        resumed = (_same_clock(_parse_iso(group[index + 1].get('at')), start)
                   if index + 1 < len(group) else end)
        if paused is None or resumed is None or not previous <= paused <= resumed <= end:
            raise ValueError('重新排队或恢复运行的时间戳异常，无法计时')
        elapsed -= resumed - paused
        previous = resumed
    return elapsed.total_seconds() / 3600


def runtime_window(manifest: dict, *, now: datetime | None = None):
    """供单次耗时预测使用。多轮作业不能被当成一个连续的训练样本。"""
    try:
        groups = _history_groups(manifest)
        if not groups:
            return None, None, False, None
        attempts, unconfirmed = _submission_attempts(manifest)
        if (len(groups) != 1 or len(attempts) > 1
                or any(item['state'] == 'QUEUED' for item in groups[0])):
            return None, None, False, '多次运行的作业没有唯一计时窗口'
        return _window(groups[0], manifest.get('state'), now or datetime.now(),
                       unconfirmed=0 in unconfirmed)
    except (ValueError, OSError, OverflowError) as exc:
        return None, None, False, str(exc)


def _submission_attempts(manifest):
    """按提交顺序返回记录，并标出不能凭 SUBMITTED 推断已运行的轮次。"""
    records = manifest.get('attempts') or []
    attempts, unconfirmed = [], set()
    if not isinstance(records, (list, tuple)):
        return attempts, unconfirmed
    for item in records:
        if not isinstance(item, dict):
            continue
        result = item.get('result')
        # 诊断和取消审计紧随对应的提交，不是新一轮，也不覆盖该轮核数。
        if (result in ('cancelled', 'canceled')
                or item.get('failure_class') == 'CONTINUE_RUN_NOT_OBSERVED'):
            unconfirmed.add(max(0, len(attempts) - 1))
        elif result != 'failed' and (item.get('job_id') or 'cores' in item or result == 'continued'):
            attempts.append(item)
    return attempts, unconfirmed


def _cores(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value.isascii() or not value.isdecimal() or len(value) > 16:
            return None
        value = int(value)
    # JSON 接口、聚合和显示都要求核数能逐位无损表示。
    if not isinstance(value, (int, float)) or not 0 < value <= 2**53 - 1 or int(value) != value:
        return None
    return int(value)


def _attempt_cores(attempt, profile_cores):
    recorded = attempt.get('cores')
    if recorded not in (None, ''):
        cores = _cores(recorded)
        return (cores, 'attempt') if cores else (None, '提交记录的核数无效')
    fallback = _cores(profile_cores)
    if fallback:
        return fallback, 'profile(按集群当前 nodes×ppn 配置,可能与提交时不同)'
    return None, '无核数记录且集群配置缺失，无法折算核时'


def job_cores(manifest: dict, profile_cores=None):
    """优先使用最近一轮提交核数，缺失时再尝试当前 profile。"""
    attempts, _ = _submission_attempts(manifest)
    return _attempt_cores(attempts[-1] if attempts else {}, profile_cores)


def _job_usage(manifest, cores_map, cutoff, now):
    groups = _history_groups(manifest)
    if not groups:
        return None
    attempts, unconfirmed = _submission_attempts(manifest)
    if len(groups) == 1 and not attempts:
        attempts = [{}]
    durations = []
    consumed = []
    sizes = set()
    notes = []
    profile_fallback = queued = active = False
    last_end = None
    for index, group in enumerate(groups):
        start, end, running, reason = _window(group, manifest.get('state'), now,
                                             cutoff=cutoff, unconfirmed=index in unconfirmed)
        if start is None:
            # 乱序的旧记录不能将重叠检查的终点向前移。
            if end is not None and (last_end is None or end > last_end):
                last_end = end
            continue
        if last_end is not None and start < last_end:
            raise ValueError('多轮运行的时间有重叠')
        last_end = end
        active = running
        if len(groups) != len(attempts):
            raise ValueError('运行记录与提交记录不能一一对应')
        attempt = attempts[index]
        cluster = str(attempt.get('cluster') or manifest.get('cluster') or '')
        cores, basis = _attempt_cores(attempt, cores_map.get(cluster))
        if cores is None:
            raise ValueError(basis)
        elapsed = _elapsed_hours(group, start, end)
        durations.append(elapsed)
        consumed.append(elapsed * cores)
        sizes.add(cores)
        if reason:
            notes.append(reason)
            queued = True
        if basis != 'attempt':
            profile_fallback = True
            notes.append(basis)
    if not durations:
        return None
    return {
        'hours': round(math.fsum(durations), 3),
        'cores': next(iter(sizes)) if len(sizes) == 1 else None,
        'core_hours': math.fsum(consumed), 'running': active,
        'attempt_count': len(durations), 'profile_fallback': profile_fallback,
        'includes_queue': queued, 'basis': '；'.join(dict.fromkeys(notes)) or '提交时点核数×实测窗口',
    }


def usage_stats(entries, *, days: int = 30, profile_cores_by_name: dict | None = None,
                now: datetime | None = None) -> dict:
    """按每轮结束时间选取近 N 天作业，按作业汇总且不对窗口边界做比例切分。"""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=int(days))
    cores_map = profile_cores_by_name or {}
    jobs, unknown, totals = [], [], []
    for directory, manifest in entries or ():
        if not isinstance(manifest, dict):
            continue
        cluster = str(manifest.get('cluster') or '')
        try:
            usage = _job_usage(manifest, cores_map, cutoff, now)
        except (ValueError, OverflowError, OSError, TypeError) as error:
            unknown.append({'dir': str(directory),
                            'name': os.path.basename(os.path.normpath(str(directory))),
                            'reason': str(error)})
            continue
        if usage is None:
            continue
        totals.append(usage['core_hours'])
        jobs.append({
            'dir': str(directory), 'name': os.path.basename(os.path.normpath(str(directory))),
            'cluster': cluster, 'state': manifest.get('state'), **usage,
            'core_hours': round(usage['core_hours'], 2),
        })
    jobs.sort(key=lambda job: -job['core_hours'])
    return {
        'days': int(days), 'core_hours': round(math.fsum(totals), 2), 'jobs': jobs,
        'jobs_counted': len(jobs), 'running_jobs': sum(job['running'] for job in jobs),
        'unknown': unknown,
        'note': ('按每轮结束时间选取完整运行时长，扣除重新排队时间，在跑作业累计到当前。'
                 '已结束的轮次缺少 RUNNING 时可从 SUBMITTED 起算，可能含排队。'
                 '缺核数、时间异常或无法确认运行轮次的作业不计入。'),
    }
