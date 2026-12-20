"""实际核时统计测试(v3.3.0):运行窗口判定 + 核数来源优先级 + 汇总口径,全部手算对拍。"""
from datetime import datetime

from vcstudio.cluster import usage as ug

NOW = datetime(2026, 7, 18, 12, 0, 0)


def _mani(states, *, state=None, attempts=None, cluster='hpc'):
    return {'state': state or (states[-1][0] if states else 'CREATED'),
            'state_history': [{'state': s, 'at': t} for s, t in states],
            'attempts': attempts if attempts is not None else [],
            'cluster': cluster}


# ── runtime_window ───────────────────────────────────────────────────────────
def test_window_running_to_terminal():
    m = _mani([('CREATED', '2026-07-18T08:00:00'), ('SUBMITTED', '2026-07-18T08:10:00'),
               ('RUNNING', '2026-07-18T09:00:00'), ('DONE', '2026-07-18T11:00:00')])
    start, end, running, why = ug.runtime_window(m, now=NOW)
    assert (end - start).total_seconds() == 7200 and running is False and why is None


def test_window_submitted_fallback_notes_bias():
    # 轮询间隙内跑完,没观测到 RUNNING → 按 SUBMITTED 起算并注明口径偏大
    m = _mani([('SUBMITTED', '2026-07-18T08:00:00'), ('DONE', '2026-07-18T09:30:00')])
    start, end, running, why = ug.runtime_window(m, now=NOW)
    assert (end - start).total_seconds() == 5400 and 'SUBMITTED' in why


def test_window_still_running_counts_to_now():
    m = _mani([('SUBMITTED', '2026-07-18T08:00:00'), ('RUNNING', '2026-07-18T10:00:00')],
              state='RUNNING')
    start, end, running, why = ug.runtime_window(m, now=NOW)
    assert end == NOW and running is True and (end - start).total_seconds() == 7200


def test_window_never_submitted_is_silent():
    start, end, running, why = ug.runtime_window(_mani([('CREATED', '2026-07-18T08:00:00')]),
                                                 now=NOW)
    assert start is None and why is None                 # 未提交:不计也不报


def test_window_clock_skew_rejected():
    m = _mani([('RUNNING', '2026-07-18T10:00:00'), ('DONE', '2026-07-18T09:00:00')])
    start, _end, _r, why = ug.runtime_window(m, now=NOW)
    assert start is None and '倒挂' in why


# ── job_cores 优先级 ─────────────────────────────────────────────────────────
def test_cores_prefers_attempt_then_profile_then_honest_none():
    m = _mani([], attempts=[{'cores': 64}])
    assert ug.job_cores(m) == (64, 'attempt')
    c, basis = ug.job_cores(_mani([]), profile_cores=32)
    assert c == 32 and 'profile' in basis
    c2, basis2 = ug.job_cores(_mani([]))
    assert c2 is None and '无核数记录' in basis2


# ── usage_stats 汇总 ─────────────────────────────────────────────────────────
def test_usage_stats_totals_and_unknown():
    entries = [
        # 2h × 64 核 = 128 核时(attempt 记录)
        ('/j/a', _mani([('RUNNING', '2026-07-18T09:00:00'), ('DONE', '2026-07-18T11:00:00')],
                       attempts=[{'cores': 64}])),
        # 在跑:10:00 → now(12:00)= 2h × 32 核(profile 回退)= 64 核时
        ('/j/b', _mani([('RUNNING', '2026-07-18T10:00:00')], state='RUNNING')),
        # 窗口外历史作业(40 天前结束)→ 不计
        ('/j/old', _mani([('RUNNING', '2026-06-01T00:00:00'), ('DONE', '2026-06-02T00:00:00')],
                         attempts=[{'cores': 64}])),
        # 无核数可依 → unknown 列明,不进总数
        ('/j/nc', _mani([('RUNNING', '2026-07-18T09:00:00'), ('DONE', '2026-07-18T10:00:00')],
                        cluster='unknown-cluster')),
        # 未提交 → 静默跳过
        ('/j/new', _mani([('CREATED', '2026-07-18T08:00:00')])),
        ('/j/broken', None),
    ]
    out = ug.usage_stats(entries, days=30, profile_cores_by_name={'hpc': 32}, now=NOW)
    assert out['jobs_counted'] == 2 and out['running_jobs'] == 1
    assert abs(out['core_hours'] - 192.0) < 1e-9         # 128 + 64,手算对拍
    assert out['jobs'][0]['core_hours'] == 128.0         # 按核时降序
    assert len(out['unknown']) == 1 and '无核数记录' in out['unknown'][0]['reason']
    assert '不计入' in out['note'] or '缺核数' in out['note']


def test_usage_stats_empty_entries():
    out = ug.usage_stats([], days=30, now=NOW)
    assert out['core_hours'] == 0.0 and out['jobs'] == [] and out['unknown'] == []


def test_bad_core_counts_do_not_cancel_valid_jobs_or_create_negative_usage():
    history = [('RUNNING', '2026-07-18T09:00:00'), ('DONE', '2026-07-18T11:00:00')]
    data = [(f'/jobs/{i}', _mani(history, attempts=[{'cores': cores}]))
            for i, cores in enumerate([8, True, -1, 'broken', 0.5, 0, 'nan', 1e300])]
    result = ug.usage_stats(data, now=NOW)
    assert result['core_hours'] == 16 and result['jobs_counted'] == 1
    assert len(result['unknown']) == 7


def test_trailing_failure_audit_does_not_erase_the_submission_core_count():
    manifest = _mani([('RUNNING', '2026-07-18T09:00:00'), ('FAILED', '2026-07-18T11:00:00')],
                     attempts=[{'job_id': '12', 'cores': 16}, {'result': 'failed'}])
    assert ug.job_cores(manifest, profile_cores=4) == (16, 'attempt')


def test_future_and_malformed_history_cannot_produce_hours():
    entries = [
        ('/future', _mani([('RUNNING', '2026-07-19T08:00:00')], attempts=[{'cores': 1}])),
        ('/future-end', _mani([('RUNNING', '2026-07-18T08:00:00'),
                               ('DONE', '2026-07-19T10:00:00')], attempts=[{'cores': 1}])),
        ('/bad', {'state': 'DONE', 'state_history': 3, 'attempts': 0}),
    ]
    result = ug.usage_stats(entries, now=NOW)
    assert result['core_hours'] == 0 and result['jobs_counted'] == 0
    assert len(result['unknown']) == 3


def test_offset_aware_timestamps_match_across_zones():
    from datetime import timezone

    manifest = _mani([('RUNNING', '2026-07-18T15:00:00+08:00'),
                      ('DONE', '2026-07-18T09:30:00Z')], attempts=[{'cores': 2}])
    now = NOW.replace(tzinfo=timezone.utc)
    result = ug.usage_stats([('/job', manifest)], now=now)
    assert result['core_hours'] == 5
    assert result['jobs_counted'] == 1


def test_retry_windows_are_summed_without_counting_time_in_between():
    manifest = _mani([
        ('SUBMITTED', '2026-07-18T06:00:00'), ('RUNNING', '2026-07-18T07:00:00'),
        ('FAILED', '2026-07-18T08:00:00'), ('SUBMITTED', '2026-07-18T09:00:00'),
        ('RUNNING', '2026-07-18T10:00:00'), ('RUNNING', '2026-07-18T10:15:00'),
        ('DONE', '2026-07-18T11:30:00'),
    ], attempts=[{'job_id': '1', 'cores': 8}, {'result': 'failed'},
                 {'job_id': '2', 'cores': 16, 'result': 'continued'}])
    result = ug.usage_stats([('/work/retry', manifest)], now=NOW)
    assert result['core_hours'] == 8 + 1.5 * 16
    assert result['jobs_counted'] == 1
    assert result['jobs'][0]['hours'] == 2.5
    assert result['jobs'][0]['cores'] is None
    assert result['jobs'][0]['attempt_count'] == 2
    assert result['jobs'][0]['name'] == 'retry'


def test_incomplete_resubmission_does_not_borrow_the_wrong_attempt_cores():
    manifest = _mani([
        ('RUNNING', '2026-07-18T07:00:00'), ('FAILED', '2026-07-18T08:00:00'),
        ('SUBMITTED', '2026-07-18T09:00:00'), ('RUNNING', '2026-07-18T10:00:00'),
    ], attempts=[{'job_id': 'first', 'cores': 8}])
    result = ug.usage_stats([('/work/retry', manifest)], now=NOW)
    assert result['core_hours'] == 0
    assert len(result['unknown']) == 1


def test_queued_and_submitted_jobs_have_no_running_time_yet():
    entries = [
        ('/queued', _mani([('SUBMITTED', '2026-07-18T08:00:00'),
                           ('QUEUED', '2026-07-18T09:00:00')], attempts=[{'cores': 64}])),
        ('/submitted', _mani([('SUBMITTED', '2026-07-18T09:00:00')], attempts=[{'cores': 32}])),
    ]
    data = ug.usage_stats(entries, now=NOW)
    assert data['running_jobs'] == data['jobs_counted'] == 0
    assert data['core_hours'] == 0 and not data['unknown']


def test_queued_restart_cannot_change_the_previous_runs_cores():
    manifest = _mani([
        ('RUNNING', '2026-07-18T07:00:00'), ('UNCONVERGED', '2026-07-18T08:00:00'),
        ('SUBMITTED', '2026-07-18T09:00:00'), ('QUEUED', '2026-07-18T10:00:00'),
    ], attempts=[{'job_id': '1', 'cores': 8}, {'result': 'failed'},
                 {'job_id': '2', 'result': 'continued'}])
    result = ug.usage_stats([('/retry', manifest)], profile_cores_by_name={'hpc': 64}, now=NOW)
    assert result['core_hours'] == 8 and not result['unknown']
    row, = result['jobs']
    assert row['cores'] == 8 and row['attempt_count'] == 1
    assert not row['profile_fallback'] and not row['running'] and not row['includes_queue']
    assert ug.runtime_window(manifest, now=NOW)[0] is None


def test_pending_third_attempt_preserves_both_completed_runs():
    manifest = _mani([
        ('RUNNING', '2026-07-18T04:00:00'), ('FAILED', '2026-07-18T05:00:00'),
        ('RUNNING', '2026-07-18T07:00:00'), ('UNCONVERGED', '2026-07-18T08:00:00'),
        ('SUBMITTED', '2026-07-18T09:00:00'),
    ], attempts=[{'cores': 8}, {'cores': 16}, {'result': 'continued'}])
    result = ug.usage_stats([('/retry', manifest)], now=NOW)
    assert result['core_hours'] == 24 and not result['unknown']
    assert result['jobs'][0]['attempt_count'] == 2 and result['running_jobs'] == 0


def test_one_window_with_multiple_submissions_is_ambiguous_even_with_profile():
    manifest = _mani([
        ('RUNNING', '2026-07-18T07:00:00'), ('DONE', '2026-07-18T08:00:00'),
    ], attempts=[{'job_id': '1', 'cores': 8}, {'job_id': '2', 'cores': 16}])
    result = ug.usage_stats([('/ambiguous', manifest)], profile_cores_by_name={'hpc': 64}, now=NOW)
    assert len(result['unknown']) == 1 and not result['jobs']
    assert ug.runtime_window(manifest, now=NOW)[0] is None


def test_window_uses_each_end_inclusively_and_preserves_attempt_positions():
    manifest = _mani([
        ('RUNNING', 'invalid'), ('FAILED', '2026-07-11T08:00:00'),
        ('RUNNING', '2026-07-11T10:00:00'), ('UNCONVERGED', '2026-07-11T12:00:00'),
        ('SUBMITTED', '2026-07-18T08:00:00'), ('RUNNING', '2026-07-18T11:00:00'),
    ], attempts=[{'cores': None}, {'cores': 8}, {'cores': 32}])
    result = ug.usage_stats([('/retry', manifest)], days=7, now=NOW)
    assert result['core_hours'] == 2 * 8 + 32 and not result['unknown']
    row, = result['jobs']
    assert row['hours'] == 3 and row['running'] and row['attempt_count'] == 2
    assert row['cores'] is None and not row['includes_queue']
    wider = ug.usage_stats([('/retry', manifest)], days=30, now=NOW)
    assert len(wider['unknown']) == 1 and not wider['jobs']


def test_old_record_cannot_hide_overlap_between_two_in_period_runs():
    manifest = _mani([
        ('RUNNING', '2026-07-18T08:00:00'), ('FAILED', '2026-07-18T10:00:00'),
        ('RUNNING', '2026-07-01T08:00:00'), ('FAILED', '2026-07-01T09:00:00'),
        ('RUNNING', '2026-07-18T09:00:00'), ('DONE', '2026-07-18T11:00:00'),
    ], attempts=[{'cores': 8}, {'cores': 16}, {'cores': 32}])
    result = ug.usage_stats([('/overlap', manifest)], days=7, now=NOW)
    assert len(result['unknown']) == 1 and not result['jobs']


def test_profile_fallback_uses_the_cluster_of_each_submission():
    manifest = _mani([
        ('RUNNING', '2026-07-18T07:00:00'), ('FAILED', '2026-07-18T08:00:00'),
        ('RUNNING', '2026-07-18T10:00:00'), ('DONE', '2026-07-18T11:00:00'),
    ], attempts=[{'job_id': '1', 'cluster': 'original'}, {'job_id': '2', 'cores': 16}])
    result = ug.usage_stats([('/retry', manifest)], now=NOW,
                            profile_cores_by_name={'original': 8, 'hpc': 64})
    assert result['core_hours'] == 24 and result['jobs'][0]['profile_fallback']
    missing = ug.usage_stats([('/retry', manifest)], now=NOW, profile_cores_by_name={'hpc': 64})
    assert not missing['jobs'] and len(missing['unknown']) == 1


def test_requeued_run_excludes_waiting_time_without_creating_a_new_submission():
    states = [
        ('SUBMITTED', '2026-07-18T06:00:00'), ('QUEUED', '2026-07-18T06:10:00'),
        ('RUNNING', '2026-07-18T07:00:00'), ('QUEUED', '2026-07-18T08:00:00'),
        ('QUEUED', '2026-07-18T09:00:00'), ('RUNNING', '2026-07-18T10:00:00'),
        ('DONE', '2026-07-18T11:00:00'),
    ]
    for length, hours, running in [(7, 2, False), (6, 3, True), (5, 1, False)]:
        manifest = _mani(states[:length], attempts=[{'job_id': '1', 'cores': 8}])
        result = ug.usage_stats([('/requeued', manifest)], now=NOW)
        assert result['core_hours'] == hours * 8 and not result['unknown']
        row, = result['jobs']
        assert row['attempt_count'] == 1 and row['running'] is running
        assert not row['includes_queue']
        assert ug.runtime_window(manifest, now=NOW)[0] is None


def test_active_job_without_running_timestamp_cannot_be_timed_from_submission():
    entries = [
        ('/missing', _mani([], state='RUNNING', attempts=[{'cores': 8}])),
        ('/submitted', _mani([('SUBMITTED', '2026-07-18T09:00:00')], state='RUNNING',
                             attempts=[{'cores': 8}])),
    ]
    result = ug.usage_stats(entries, now=NOW)
    assert len(result['unknown']) == 2 and not result['jobs']


def test_cancellation_and_unobserved_restart_do_not_turn_queue_time_into_cpu_time():
    submitted = [('SUBMITTED', '2026-07-18T08:00:00'), ('QUEUED', '2026-07-18T09:00:00')]
    cancelled = [{'job_id': '1', 'cores': 8}, {'result': 'cancelled', 'target_job_id': '1'}]
    unobserved = [{'job_id': '2', 'result': 'continued'},
                  {'result': 'failed', 'failure_class': 'CONTINUE_RUN_NOT_OBSERVED'}]
    entries = [
        ('/cancel', _mani([*submitted, ('FAILED', '2026-07-18T11:00:00')], attempts=cancelled)),
        ('/restart', _mani([*submitted, ('NEEDS_HUMAN', '2026-07-18T11:00:00')],
                           attempts=unobserved)),
        ('/ran', _mani([*submitted, ('RUNNING', '2026-07-18T10:00:00'),
                        ('FAILED', '2026-07-18T11:00:00')], attempts=cancelled)),
    ]
    result = ug.usage_stats(entries, now=NOW, profile_cores_by_name={'hpc': 32})
    assert result['core_hours'] == 8 and result['jobs_counted'] == 1
    assert {item['name'] for item in result['unknown']} == {'cancel', 'restart'}
    assert ug.runtime_window(entries[0][1], now=NOW)[0] is None
    assert ug.job_cores(entries[2][1]) == (8, 'attempt')
