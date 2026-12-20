"""Serial batch contracts exercised entirely through fake connections and adapters."""
from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace

import pytest

from vcstudio.cluster import batch_ops as batch
from vcstudio.cluster import submitter
from vcstudio.cluster.connection import ConnectError


PROFILE = SimpleNamespace(name='cluster', scheduler='Slurm')
KEY = 'batch-operation:20261218'
PIN = {'host': 'cluster', 'fingerprint': 'SHA256:example', 'algorithm': 'ssh-ed25519'}


@pytest.fixture
def events(monkeypatch):
    calls = []
    sftp = SimpleNamespace(close=lambda: calls.append('close sftp'))

    def open_sftp():
        calls.append('open sftp')
        return sftp

    client = SimpleNamespace(open_sftp=open_sftp, close=lambda: calls.append('close client'))
    jump = SimpleNamespace(close=lambda: calls.append('close jump'))

    def connect(profile, password, *, trust_new):
        assert profile is PROFILE and password is None
        calls.append(('connect', trust_new))
        return client, jump

    monkeypatch.setattr(batch, 'open_client', connect)
    monkeypatch.setattr(submitter, 'planned_remote_dir', lambda _p, d: f'/jobs/{d}')
    monkeypatch.setattr(submitter, 'assert_profile_binding', lambda *_a, **_kw: {})
    return calls


def test_submission_keeps_order_partial_results_and_recovery_on_close_error(monkeypatch, events):
    def submit(_client, sftp, _profile, directory, *, idempotency_key):
        assert idempotency_key == KEY
        events.append(directory)

        def close():
            events.append('close sftp')
            raise OSError('already disconnected')

        sftp.close = close
        if directory == 'busy':
            raise submitter.JobOperationBusy('locked')
        if directory == 'unknown':
            raise submitter.UnknownRemoteSubmission('check queue', recovery_status='preparing')
        if directory == 'accepted':
            raise submitter.UnknownRemoteSubmission(
                'check journal', recovery_status='remote_accepted', scheduler_job_id='777')
        if directory == 'failed':
            raise ValueError('preflight')
        return {'scheduler_job_id': '888', '_submission_replayed': True}

    monkeypatch.setattr(submitter, 'submit_job', submit)
    dirs = ['busy', 'unknown', 'accepted', 'failed', 'replay']
    out = batch.submit_batch(PROFILE, None, iter(dirs), PIN, idempotency_key=KEY)
    assert events == [('connect', PIN), 'open sftp', *dirs, 'close sftp',
                      'close client', 'close jump']
    assert out['results'] == [
        ('busy', False, 'locked'), ('unknown', False, 'check queue'),
        ('accepted', False, 'check journal'), ('failed', False, 'preflight'),
        ('replay', True, '已确认提交,作业号 888')]
    assert out['ok'] is False and out['busy'] and out['busy_count'] == 1
    assert out['code'] == 'unknown_remote_submission' and out['requires_manual_recovery']
    assert out['recovery_count'] == 2 and out['scheduler_job_ids'] == ['777']
    assert [(item['index'], item['recovery_status'], item['scheduler_job_id'])
            for item in out['recovery_details']] == [
                (1, 'preparing', ''), (2, 'remote_accepted', '777')]


@pytest.mark.parametrize('busy', [False, True])
def test_tune_preserves_busy_and_unresolved_operation(monkeypatch, events, busy):
    def tune(_client, _sftp, profile, directory, changes, **kwargs):
        events.append(directory)
        assert profile is PROFILE and changes == {'NELM': 120}
        assert kwargs == {'max_rounds': None, 'restart_from_contcar': False,
                          'idempotency_key': KEY}
        if busy:
            raise submitter.JobOperationBusy('locked')
        raise submitter.UnknownRemoteJobOperation(
            'manual check', action='tune_continue', recovery_status='prepared',
            scheduler_job_id='77')

    monkeypatch.setattr(submitter, 'continue_with_incar_changes', tune)
    out = batch.tune_batch(PROFILE, None, 'job', {'NELM': 120}, PIN,
                           from_contcar=False, idempotency_key=KEY)
    assert events == [('connect', PIN), 'open sftp', 'job', 'close sftp',
                      'close client', 'close jump']
    assert out['ok'] is False
    if busy:
        assert out['busy'] and out['busy_count'] == 1 and out['code'] == 'job_busy'
        assert out['results'] == [('job', False, 'locked')]
    else:
        assert out['requires_manual_recovery'] and out['code'] == 'unknown_remote_job_operation'
        assert out['recovery_count'] == 1 and out['scheduler_job_ids'] == ['77']
        assert out['recovery_details'][0]['action'] == 'tune_continue'
        assert out['recovery_details'][0]['recovery_status'] == 'prepared'
        assert out['results'] == [('job', False, 'manual check')]


def test_guarded_continue_consumes_selection_once_and_keeps_preflight_bindings(monkeypatch, events):
    dirs = ['first', 'second']
    cas = {d: {'job': d} for d in dirs}
    links = {d: {'link': d} for d in dirs}
    expected = [(d, cas[d], links[d]) for d in dirs]
    monkeypatch.setattr(submitter, 'assert_repair_content_cas',
                        lambda d, item: events.append(('cas', d, item)))
    monkeypatch.setattr(submitter, 'assert_repair_correction_binding',
                        lambda item, key: events.append(('link', item, key)))

    def resume(_client, _profile, directory, **kwargs):
        events.append(('resume', directory, kwargs['expected_cas'], kwargs['correction_binding']))
        assert kwargs['idempotency_key'] == KEY
        assert kwargs['max_rounds'] == submitter.CONTINUE_MAX_ROUNDS
        if directory == 'first':
            cas.clear()
            links.clear()
            raise submitter.UnknownRemoteJobOperation(
                'check', action='continue', recovery_status='unknown_remote_outcome')
        return {'scheduler_job_id': '55'}

    monkeypatch.setattr(submitter, 'continue_from_contcar', resume)
    out = batch.continue_batch(PROFILE, None, iter(dirs), PIN, idempotency_key=KEY,
                               expected_cas_by_job=cas, expected_correction_by_job=links)
    assert events[:4] == [('cas', d, item) for d, item, _ in expected] + [
        ('link', link, KEY) for _, _, link in expected]
    assert events[4:] == [('connect', PIN), *(('resume', *row) for row in expected),
                          'close client', 'close jump']
    assert out['results'] == [('first', False, 'check'), ('second', True, '已续算重投,新作业号 55')]
    assert out['requires_manual_recovery'] and out['recovery_count'] == 1
    assert 'scheduler_job_ids' not in out


def test_missing_correction_for_generator_blocks_whole_continue_before_connect(monkeypatch, events):
    monkeypatch.setattr(submitter, 'assert_repair_content_cas', lambda *_: None)
    monkeypatch.setattr(submitter, 'continue_from_contcar', lambda *_a, **_kw: pytest.fail())
    out = batch.continue_batch(PROFILE, None, iter(['job']), PIN, idempotency_key=KEY,
                               expected_cas_by_job={'job': {'schema': 'test'}},
                               expected_correction_by_job={})
    assert events == []
    assert out['ok'] is False and out['results'][0][:2] == ('job', False)
    assert 'correction' in out['error']


def test_cancel_manifest_failure_is_local_and_replays_and_recovery_survive(monkeypatch, events):
    def load(directory):
        if directory == 'unreadable':
            raise OSError('cannot read job.yaml')
        return {'scheduler_job_id': directory}

    def cancel(_client, _profile, directory, *, expected_job_id, idempotency_key):
        assert expected_job_id == directory and idempotency_key == KEY
        events.append(directory)
        if directory == '22':
            raise submitter.UnknownRemoteJobOperation(
                'check', action='cancel', recovery_status='remote_accepted', scheduler_job_id='22')
        if directory == '33':
            raise submitter.JobOperationBusy('locked')
        return {'_cancelled_job_id': directory, '_cancel_replayed': directory == '11'}

    monkeypatch.setattr(batch.manifest_mod, 'load_manifest', load)
    monkeypatch.setattr(submitter, 'cancel_job', cancel)
    out = batch.cancel_batch(PROFILE, ['11', 'unreadable', '22', '33', '44'],
                             trust_new=PIN, idempotency_key=KEY)
    assert events == [('connect', PIN), '11', '22', '33', '44', 'close client', 'close jump']
    assert out['cancelled'] == ['11', '44'] and out['replayed'] == ['11']
    assert out['failed'] == [{'job_id': 'unreadable', 'reason': 'cannot read job.yaml'},
                             {'job_id': '22', 'reason': 'check'},
                             {'job_id': '33', 'reason': 'locked'}]
    assert out['ok'] is False and out['busy_count'] == 1 and out['requires_manual_recovery']
    assert out['code'] == 'unknown_remote_job_operation' and out['scheduler_job_ids'] == ['22']
    assert out['recovery_details'][0]['index'] == 2


def test_connection_error_keeps_distinct_cancellation_contract(monkeypatch):
    def failed(*_args, **_kwargs):
        raise ConnectError('unreachable')

    monkeypatch.setattr(batch, 'open_client', failed)
    with pytest.raises(RuntimeError, match='unreachable'):
        batch.continue_batch(PROFILE, None, ['job'], PIN)
    assert batch.cancel_batch(PROFILE, ['job'], trust_new=PIN) == {
        'ok': False, 'error': 'unreachable', 'cancelled': [], 'failed': [], 'needs_trust': False}

def test_fetch_finishes_transfers_before_optional_render_and_reuses_override(monkeypatch, events):
    from vcstudio.external import povray_render

    def fetch(_client, _sftp, directory, *, files, profile):
        assert profile is PROFILE
        events.append(('fetch', directory, list(files)))
        if directory == 'offline':
            raise EOFError('channel closed')
        return ['CONTCAR'], ['OUTCAR']

    def render(_source, _target, name):
        events.append(('render', name))
        if name == 'one':
            raise OSError('renderer unavailable')
        return {'ok': True}

    monkeypatch.setattr(submitter, 'fetch_results', fetch)
    monkeypatch.setattr(povray_render, 'render_poscar_views', render)
    dirs = ['one', 'offline', 'two']
    files = ['CONTCAR', 'OUTCAR']
    out = batch.fetch_batch(PROFILE, None, dirs, PIN, files=iter(files))
    assert events == [('connect', PIN), 'open sftp', *(('fetch', d, files) for d in dirs),
                      'close sftp', 'close client', 'close jump', ('render', 'one'), ('render', 'two')]
    first, offline, last = out['results']
    assert first[1] and '已拉回 CONTCAR' in first[2] and '远端缺 OUTCAR' in first[2]
    assert '结构图跳过' in first[2] and 'renderer unavailable' in first[2]
    assert offline == ('offline', False, 'channel closed')
    assert last[1] and '结构图 ✓' in last[2]


def test_refresh_isolates_malformed_results_and_keeps_scheduler_snapshot(monkeypatch, events):
    states, reasons = {'1': 'RUNNING'}, {'2': 'TIMEOUT'}

    def query(*_):
        events.append('query')
        return states, reasons

    def refresh(_client, _profile, directory, *, live_states, terminal_reasons):
        assert live_states is states and terminal_reasons is reasons
        events.append(directory)
        if directory == 'broken':
            return {'state': 'FAILED', 'results': {'diagnosis': 'invalid'}}
        return {'state': 'RUNNING', 'results': {'live': {'ionic_steps': 2, 'fmax': 0.0}}}

    monkeypatch.setattr(submitter, 'query_scheduler', query)
    monkeypatch.setattr(submitter, 'refresh_job', refresh)
    out = batch.refresh_batch(PROFILE, None, ['broken', 'valid'], PIN)
    assert events == [('connect', PIN), 'query', 'broken', 'valid', 'close client', 'close jump']
    assert out['results'][0][1].startswith('查询失败:')
    assert out['results'][1] == ('valid', 'RUNNING(2 离子步,|F|max=0.0)')


def test_scheduler_failure_never_becomes_an_empty_snapshot(monkeypatch, events):
    def failed(*_):
        raise RuntimeError('no scheduler response')

    monkeypatch.setattr(submitter, 'query_scheduler', failed)
    monkeypatch.setattr(submitter, 'refresh_job', lambda *_a, **_kw: pytest.fail())
    with pytest.raises(RuntimeError, match='no scheduler response'):
        batch.refresh_batch(PROFILE, None, ['job'], PIN)
    assert events == [('connect', PIN), 'close client', 'close jump']


def test_adopt_lookup_failure_is_per_job(tmp_path, monkeypatch, events):
    jobs = [{'job_id': '1', 'name': 'first'}, {'job_id': '2', 'name': 'second'}]
    monkeypatch.setattr(submitter, 'query_queue_detail', lambda *_: jobs)

    def lookup(_client, _profile, jid):
        events.append(jid)
        if jid == '1':
            raise OSError('lookup failed')
        return '/jobs/second'

    monkeypatch.setattr(submitter, 'query_workdir', lookup)
    monkeypatch.setattr(submitter, 'adopt_external_job',
                        lambda *_a, **_kw: events.append('adopt'))
    out = batch.adopt_scan(PROFILE, None, PIN, set(), tmp_path)
    assert events == [('connect', PIN), '1', '2', 'adopt', 'close client', 'close jump']
    assert out['results'][0] == ['1', False, 'lookup failed']
    assert out['results'][1][:2] == ['2', True]


@pytest.mark.parametrize('override', [False, True])
def test_invalid_local_evidence_is_skipped_without_weakening_round_gate(monkeypatch, override):
    results = {
        'bad_rounds': {'continue_rounds': 'bad', 'diagnosis': {'restartable': True}},
        'invalid': {'diagnosis': 'invalid'},
        'negative': {'continue_rounds': -1, 'diagnosis': {'restartable': True}},
        'uncertain': {'diagnosis': {'restartable': 'false'}},
        'valid': {'diagnosis': {'restartable': True}},
    }
    monkeypatch.setattr(batch.manifest_mod, 'load_manifest', lambda d: {
        'results': results[d], 'scheduler_job_id': '111', 'state': 'FAILED'})
    assert batch.filter_continuable(results, allow_round_limit_override=override) == (['valid'], 4)


def test_duplicate_submission_feedback_does_not_repeat_entire_selection(monkeypatch, events):
    monkeypatch.setattr(submitter, 'planned_remote_dir', lambda *_: '/same')
    dirs = [f'job-{i:04d}' for i in range(400)]
    out = batch.submit_batch(PROFILE, None, dirs, PIN)
    assert events == []
    assert [row[0] for row in out['results']] == dirs
    assert all(not ok and '同一远程目录' in msg for _, ok, msg in out['results'])
    assert '/same' in json.dumps(out)
    assert len(json.dumps(out, ensure_ascii=False)) < 400 * len(dirs)


@pytest.mark.parametrize('operation', ['submit', 'continue', 'tune'])
@pytest.mark.parametrize('job_id', [None, True, '41 42'])
def test_invalid_returned_job_id_requires_recovery_never_a_retry(monkeypatch, events, operation, job_id):
    def mutate(*_args, **_kwargs):
        events.append('mutate')
        return {'scheduler_job_id': job_id}

    if operation == 'submit':
        monkeypatch.setattr(submitter, 'submit_job', mutate)
        out = batch.submit_batch(PROFILE, None, ['job'], PIN)
    elif operation == 'continue':
        monkeypatch.setattr(submitter, 'continue_from_contcar', mutate)
        out = batch.continue_batch(PROFILE, None, ['job'], PIN)
    else:
        monkeypatch.setattr(submitter, 'continue_with_incar_changes', mutate)
        out = batch.tune_batch(PROFILE, None, 'job', {}, PIN)
    assert events.count('mutate') == 1
    assert out['results'][0][:2] == ('job', False)
    assert out['requires_manual_recovery'] and out['recovery_count'] == 1
    status = 'missing_scheduler_job_id' if job_id is None else 'invalid_scheduler_job_id'
    assert out['recovery_details'][0]['recovery_status'] == status
    assert 'scheduler_job_ids' not in out


@pytest.mark.parametrize('action', ['submit', 'continue', 'tune_continue'])
@pytest.mark.parametrize('flags', [{'ok': False}, {'error': 'unknown outcome'}])
def test_error_receipt_with_valid_job_number_requires_manual_reconciliation(action, flags):
    from vcstudio.cluster.batch_results import mutation_note

    expected = (submitter.UnknownRemoteSubmission if action == 'submit'
                else submitter.UnknownRemoteJobOperation)
    with pytest.raises(expected) as unknown:
        mutation_note(action, {'scheduler_job_id': '123', **flags})
    assert unknown.value.scheduler_job_id == '123'
    assert unknown.value.recovery_status == 'conflicting_receipt'


def test_unexpected_adapter_exception_releases_sftp_without_retry(monkeypatch, events):
    def broken(*_args):
        events.append('broken')
        raise AssertionError('bug in adapter')

    monkeypatch.setattr(submitter, 'submit_job', broken)
    with pytest.raises(AssertionError, match='bug in adapter'):
        batch.submit_batch(PROFILE, None, ['one', 'two'], PIN)
    assert events == [('connect', PIN), 'open sftp', 'broken', 'close sftp',
                      'close client', 'close jump']


def test_repair_guard_rejects_incompatible_keyword_signature_pre_connect(monkeypatch, events):
    def incompatible(client, profile, job, expected_cas=None, /, *, max_rounds=None,
                     idempotency_key=None, correction_binding=None):
        pytest.fail('invalid adapter reached')

    monkeypatch.setattr(submitter, 'continue_from_contcar', incompatible)
    monkeypatch.setattr(submitter, 'assert_repair_content_cas', lambda *_: None)
    out = batch.continue_batch(PROFILE, None, ['job'], PIN, idempotency_key=KEY,
                               expected_cas_by_job={'job': {'schema': 'test'}})
    assert events == []
    assert out['ok'] is False and '适配器不支持' in out['error']


def test_refresh_never_labels_false_text_as_restartable(monkeypatch, events):
    monkeypatch.setattr(submitter, 'query_scheduler', lambda *_: ({}, {}))
    monkeypatch.setattr(submitter, 'refresh_job', lambda *_a, **_kw: {
        'state': 'FAILED', 'results': {'diagnosis': {
            'failure_class': 'TIMEOUT', 'restartable': 'false', 'evidence': 'wall time'}}})
    out = batch.refresh_batch(PROFILE, None, ['job'], PIN)
    assert out['results'] == [('job', 'FAILED [TIMEOUT] wall time')]


def test_cancel_missing_reply_preserves_target_for_manual_check(monkeypatch, events):
    monkeypatch.setattr(batch.manifest_mod, 'load_manifest', lambda d: {'scheduler_job_id': d})

    def cancel(_client, _profile, directory, *, expected_job_id):
        assert expected_job_id == directory
        events.append(directory)
        if directory == '22':
            return None
        return {'_cancelled_job_id': directory}

    monkeypatch.setattr(submitter, 'cancel_job', cancel)
    out = batch.cancel_batch(PROFILE, ['11', '22', '33'], trust_new=PIN)
    assert events == [('connect', PIN), '11', '22', '33', 'close client', 'close jump']
    assert out['cancelled'] == ['11', '33'] and out['failed'][0]['job_id'] == '22'
    assert out['ok'] is False and out['requires_manual_recovery']
    assert out['scheduler_job_ids'] == ['22']
    assert out['recovery_details'][0]['action'] == 'cancel'


@pytest.mark.parametrize('when', ['connect', 'first_cancel'])
@pytest.mark.parametrize('new_id', ['22', '33'])
def test_cancel_batch_freezes_every_generation_before_connect(tmp_path, monkeypatch, when, new_id):
    jobs = [tmp_path / name for name in ('a', 'b')]
    for job, jid in zip(jobs, ('11', '22')):
        job.mkdir()
        data = batch.manifest_mod.new_manifest(
            job_id=job.name, system='test', task_type='relax', calc_type='', inputs={})
        data.update(cluster=PROFILE.name, cluster_binding=submitter.profile_binding(PROFILE),
                    scheduler_job_id=jid, remote_dir=f'/work/{job.name}', state='RUNNING',
                    attempts=[{'job_id': jid, 'attempt_token': 'original'}])
        batch.manifest_mod.save_manifest(job, data)

    def advance():
        with submitter.job_operation(jobs[1]):
            data = batch.manifest_mod.load_manifest(jobs[1])
            data['scheduler_job_id'] = new_id
            data['attempts'].append({'job_id': new_id, 'attempt_token': 'replacement'})
            batch.manifest_mod.save_manifest(jobs[1], data)

    def connect(*args, **kwargs):
        if when == 'connect':
            advance()
        return SimpleNamespace(close=lambda: None), None

    commands = []

    def run(client, cmd, **kwargs):
        commands.append(cmd)
        if when == 'first_cancel' and len(commands) == 1:
            advance()
        return '', ''

    monkeypatch.setattr(batch, 'open_client', connect)
    monkeypatch.setattr(submitter, 'run_cmd', run)
    out = batch.cancel_batch(PROFILE, iter(jobs), idempotency_key=KEY)
    assert len(commands) == 1 and out['cancelled'] == ['11']
    assert out['failed'][0]['job_id'] == '22' and '代次' in out['failed'][0]['reason']
    assert batch.manifest_mod.load_manifest(jobs[1])['state'] == 'RUNNING'


@pytest.mark.parametrize('action', ['continue', 'cancel'])
def test_web_replays_mixed_completion_and_busy_without_reentering_batch(monkeypatch, events, action):
    from vcstudio.gui_web.api import Api

    def mutate(_client, _profile, directory, **kwargs):
        assert kwargs['idempotency_key'] == KEY
        events.append(directory)
        if directory == '22':
            raise submitter.JobOperationBusy('locked')
        if action == 'cancel':
            return {'scheduler_job_id': directory, '_cancelled_job_id': directory}
        return {'scheduler_job_id': '41'}

    monkeypatch.setattr(batch.manifest_mod, 'load_manifest', lambda d: {'scheduler_job_id': d})
    monkeypatch.setattr(submitter, 'continue_from_contcar', mutate)
    monkeypatch.setattr(submitter, 'cancel_job', mutate)
    api = Api(batch_ops_mod=batch)
    api._resolve = lambda *_: (PROFILE, None, None)
    invoke = api.continue_jobs if action == 'continue' else api.jobs_cancel_batch
    args = (['11', '22'], PROFILE.name, None, PIN, KEY)
    first, replay = invoke(*args), invoke(*args)
    assert events == [('connect', PIN), '11', '22', 'close client', 'close jump']
    assert first['busy_count'] == replay['busy_count'] == 1
    assert not first['ok'] and replay['replayed'] is True
    if action == 'cancel':
        assert first['cancelled'] == replay['cancelled'] == ['11']
    else:
        assert first['results'] == replay['results']
        assert [row[1] for row in first['results']] == [True, False]


def test_cancel_mismatched_receipt_keeps_original_target_for_recovery(monkeypatch, events):
    monkeypatch.setattr(batch.manifest_mod, 'load_manifest', lambda d: {'scheduler_job_id': d})
    monkeypatch.setattr(submitter, 'cancel_job', lambda *_a, **_kw: {'_cancelled_job_id': '99'})
    out = batch.cancel_batch(PROFILE, ['11'], trust_new=PIN)
    assert out['cancelled'] == [] and out['failed'][0]['job_id'] == '11'
    assert out['requires_manual_recovery'] and out['scheduler_job_ids'] == ['11']


@pytest.mark.parametrize('receipt', [
    {}, {'ok': False}, {'ok': True}, {'error': 'interrupted'},
    {'scheduler_job_id': '11', 'ok': False},
    {'_cancelled_job_id': '11', 'error': 'interrupted'},
])
def test_cancel_requires_positive_evidence_for_this_generation(monkeypatch, events, receipt):
    monkeypatch.setattr(batch.manifest_mod, 'load_manifest', lambda d: {'scheduler_job_id': d})
    monkeypatch.setattr(submitter, 'cancel_job', lambda *_a, **_kw: receipt)
    out = batch.cancel_batch(PROFILE, ['11'], trust_new=PIN)
    assert out['cancelled'] == [] and out['failed'][0]['job_id'] == '11'
    assert out['ok'] is False and out['requires_manual_recovery']
    assert out['scheduler_job_ids'] == ['11']


@pytest.mark.parametrize('legacy', [False, True])
def test_first_upload_interruption_and_restart_keep_same_batch_recovery(tmp_path, monkeypatch, legacy):
    profile = SimpleNamespace(name='test', scheduler='Slurm', remote_root='/jobs',
                              queue='q', ppn=1, engine_commands={'gaussian': 'g16 < {input}'})
    jobs = [tmp_path / name for name in ('complete', 'partial')]
    for job in jobs:
        job.mkdir()
        (job / 'test.gjf').write_text('#P HF/STO-3G SP\n\njob\n\n0 1\nH 0 0 0\n\n', encoding='utf-8')
        batch.manifest_mod.save_manifest(job, batch.manifest_mod.new_manifest(
            job_id=job.name, system='test', task_type='quick', calc_type='',
            inputs={'engine': 'gaussian', 'files': ['test.gjf']}))
    calls = []

    def put(local, remote):
        calls.append(remote)
        if 'partial--' in remote:
            raise OSError('channel closed during upload')

    def run(_client, command, **kwargs):
        calls.append(command)
        return ('Submitted batch job 77\n' if 'sbatch' in command else ''), ''

    def interrupted_cleanup(_job):
        raise OSError('manifest committed but recovery still present')

    sftp = SimpleNamespace(put=put, file=lambda *_: StringIO(), close=lambda: None)
    client = SimpleNamespace(open_sftp=lambda: sftp, close=lambda: None)
    monkeypatch.setattr(batch, 'open_client', lambda *_a, **_kw: (client, None))
    monkeypatch.setattr(submitter, 'run_cmd', run)
    monkeypatch.setattr(submitter, '_clear_submission_recovery', interrupted_cleanup)
    first = batch.submit_batch(profile, None, jobs, False, idempotency_key=KEY)
    assert [row[1] for row in first['results']] == [True, False]
    recovery = submitter._read_submission_recovery(jobs[0])
    assert recovery['status'] == 'remote_accepted'
    saved = batch.manifest_mod.load_manifest(jobs[0])
    assert saved['attempts'][0]['operation_transaction_id'] == recovery['transaction_id']
    if legacy:
        # Old non-VASP attempts persisted the operation key but no transaction id.
        saved['attempts'][0].pop('operation_transaction_id')
        batch.manifest_mod.save_manifest(jobs[0], saved)
    assert sum('sbatch' in call for call in calls) == 1
    calls.clear()
    second = batch.submit_batch(profile, None, jobs, False, idempotency_key=KEY)
    assert not calls and [row[1] for row in second['results']] == [True, False]
    assert '已确认提交' in second['results'][0][2]
    assert submitter._read_submission_recovery(jobs[0]) is None
    assert first['requires_manual_recovery'] and second['requires_manual_recovery']
    assert first['recovery_details'] == second['recovery_details'] == [{
        'index': 1, 'code': 'unknown_remote_submission', 'action': 'submit',
        'recovery_status': 'preparing', 'scheduler_job_id': ''}]
