"""Exercise the installed vcs entry function through its module, in a private APPDATA."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from vcstudio.cli.main import main
from vcstudio.cluster import ledger
from vcstudio.project import adsorption
from vcstudio.shared import manifest


def _cli(root, *args, code=0):
    env = dict(os.environ, APPDATA=str(root), VCSTUDIO_CONFIG=str(root / 'unused.yaml'),
               PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONNOUSERSITE='1',
               PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run(
        [sys.executable, '-X', 'utf8', '-m', 'vcstudio.cli.main', *args],
        cwd=root, env=env, capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == code, (result.stdout, result.stderr)
    if code != 2:
        assert not result.stderr
    assert str(root) not in result.stdout + result.stderr
    assert 'PRIVATE' not in result.stdout + result.stderr
    return result.stdout


def _job(root, name, state='CREATED', **fields):
    directory = root / name
    data = manifest.new_manifest(
        job_id='PRIVATE-id', system='PRIVATE-system', task_type='static', calc_type='slab',
        inputs={'poscar': str(root / 'PRIVATE'), 'password': 'PRIVATE'})
    manifest.set_state(data, state, note='PRIVATE-note')
    data['state_history'][-1]['at'] = '2026-12-10T13:14:15'
    data.update(fields)
    manifest.save_manifest(directory, data)
    return directory


def _snapshot(root):
    return {file.relative_to(root): (file.stat().st_mtime_ns, file.read_bytes())
            for file in root.rglob('*') if file.is_file()}


def test_status_preserves_utc_offset_for_a_zulu_timestamp(tmp_path, capsys):
    directory = _job(tmp_path, 'utc', state_history=[{'at': '2026-12-10T13:14:15Z'}])
    assert main(['status', '--job-dir', str(directory), '--json']) == 0
    assert json.loads(capsys.readouterr().out)['jobs'][0]['updated'] == '2026-12-10T13:14:15+00:00'


def test_registered_jobs_are_read_only_with_project_members_and_lifecycle_counts(tmp_path):
    config = tmp_path / 'vcstudio'
    clean = _job(tmp_path, 'Au-111', 'DONE', results={'energy_e0_eV': -1234.5},
                 cluster='PRIVATE', remote_dir='PRIVATE', scheduler_job_id='PRIVATE')
    gas = _job(tmp_path, 'CO-ref', 'RUNNING', inputs={'engine': 'cp2k'})
    other = _job(tmp_path, 'CO-other', 'FAILED')
    for directory in (clean, gas, other):
        ledger.register(directory, path=config / 'jobs.json')
    project = adsorption.save_project(tmp_path, {
        'name': 'Au 吸附', 'members': {'clean_slab': str(clean), 'configs': []},
        'species_ref_jobs': {'CO': str(gas)}})
    adsorption.register_project(project, path=config / 'projects.json')
    before = _snapshot(tmp_path)

    report = json.loads(_cli(tmp_path, 'status', '--json'))
    assert report['total'] == report['matched'] == 3
    assert report['counts'] == {'DONE': 1, 'RUNNING': 1, 'FAILED': 1}
    assert report['unreadable'] == []
    assert report['scientific_validation'] == 'not_checked'
    assert report['jobs'][0] == {
        'index': 1, 'name': 'Au-111', 'projects': ['Au 吸附'], 'state': 'DONE',
        'task_type': 'static', 'engine': 'vasp', 'updated': '2026-12-10T13:14:15'}
    assert report['jobs'][1]['engine'] == 'cp2k'
    assert report['jobs'][2]['projects'] == []

    filtered = json.loads(_cli(tmp_path, 'status', '--state', 'done', '--state', 'RUNNING',
                               '--project', 'au', '--json'))
    assert filtered['counts'] == {'DONE': 1, 'RUNNING': 1}
    assert filtered['matched'] == 2 and filtered['total'] == 3
    output = _cli(tmp_path, 'status', '--project', '吸附', '--name', 'co')
    assert 'CO-ref' in output and 'Au 吸附' in output and 'RUNNING' in output
    assert 'Au-111' not in output and 'CO-other' not in output
    output = _cli(tmp_path, 'status')
    assert 'DONE' in output and '科学验证' in output and '-1234.5' not in output
    assert _snapshot(tmp_path) == before


def test_broken_entries_remain_visible_even_when_filtered(tmp_path):
    good = _job(tmp_path, 'ok', 'QUEUED')
    broken = tmp_path / 'PRIVATE-broken'
    broken.mkdir()
    (broken / 'job.yaml').write_text('token: [PRIVATE', encoding='utf-8')
    bad_state = _job(tmp_path, 'bad-state', 'DONE')
    manifest.save_manifest(bad_state, {'state': ['PRIVATE']})
    path = tmp_path / 'custom.json'
    entries = [str(good), str(broken), str(tmp_path / 'PRIVATE-missing'), str(bad_state), None]
    path.write_text(json.dumps({'job_dirs': entries}), encoding='utf-8')
    args = ('status', '--ledger', path, '--state', 'queued')
    before = _snapshot(tmp_path)

    report = json.loads(_cli(tmp_path, *args, '--json', code=1))
    assert report['total'] == 5 and report['matched'] == 1
    assert report['counts'] == {'QUEUED': 1}
    assert [row['index'] for row in report['unreadable']] == [2, 3, 4, 5]
    assert {row['source'] for row in report['unreadable']} == {'job'}
    assert report['unreadable'][2]['reason'] == 'invalid_state'
    text = _cli(tmp_path, *args, code=1)
    assert 'ok' in text and '未能读取' in text and '#3' in text
    assert _snapshot(tmp_path) == before


def test_empty_default_is_distinct_from_missing_explicit_or_invalid_ledger(tmp_path):
    report = json.loads(_cli(tmp_path, 'status', '--json'))
    assert report['total'] == 0 and report['jobs'] == [] and report['unreadable'] == []
    assert not (tmp_path / 'vcstudio').exists()
    path = tmp_path / 'PRIVATE.json'
    for content in (None, b'{invalid', b'{"job_dirs":"PRIVATE"}', b'\xff'):
        if content is not None:
            path.write_bytes(content)
        error = json.loads(_cli(tmp_path, 'status', '--ledger', path, '--json', code=1))
        assert error['total'] is None
        assert error['unreadable'][0]['source'] == 'ledger'


def test_explicit_local_directories_ignore_registries_and_hide_unsafe_labels(tmp_path):
    config = tmp_path / 'vcstudio'
    config.mkdir()
    (config / 'jobs.json').write_text('bad', encoding='utf-8')
    (config / 'projects.json').write_text('bad', encoding='utf-8')
    first = _job(tmp_path, 'token=PRIVATE', 'DONE', task_type='/PRIVATE',
                 inputs={'engine': 'password=PRIVATE'}, state_history=[], created_at='PRIVATE')
    second = _job(tmp_path, 'another', 'NEEDS_HUMAN')
    before = _snapshot(tmp_path)
    args = ('status', '--job-dir', first.name, '--job-dir', second, '--json')
    report = json.loads(_cli(tmp_path, *args))
    assert report['counts'] == {'DONE': 1, 'NEEDS_HUMAN': 1}
    assert report['jobs'][0]['engine'] is None
    assert report['jobs'][0]['updated'] is None
    assert json.loads(_cli(tmp_path, *args, '--name', 'absent'))['matched'] == 0
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize('directory_locator', [False, True])
def test_project_filter_includes_relative_and_standalone_jobs(tmp_path, directory_locator):
    root = tmp_path / 'moved'
    failed = _job(root, 'configs/Pt-OH', 'FAILED')
    manual = _job(root, 'standalone/Pt-CO', 'NEEDS_HUMAN')
    unrelated = _job(tmp_path, 'Pt-unrelated', 'FAILED')
    path = tmp_path / 'jobs.json'
    for directory in (failed, manual, unrelated):
        ledger.register(directory, path=path)
    project = adsorption.save_project(root, {
        'name': 'PtTrial', 'root': str(tmp_path / 'old-location'),
        'members': {'configs': ['configs/Pt-OH']},
        'standalone': [str(manual)], 'molecules_dir': str(unrelated),
        'reference_project': str(unrelated),
    })
    (tmp_path / 'projects.json').write_text(json.dumps({
        'projects': [str(root if directory_locator else project)],
    }), encoding='utf-8')
    before = _snapshot(tmp_path)
    report = json.loads(_cli(tmp_path, 'status', '--ledger', path, '--project', 'pttrial',
                             '--state', 'FAILED', '--state', 'NEEDS_HUMAN', '--json'))
    assert report['counts'] == {'FAILED': 1, 'NEEDS_HUMAN': 1}
    assert [row['projects'] for row in report['jobs']] == [['PtTrial'], ['PtTrial']]
    assert report['total'] == 3 and report['matched'] == 2
    assert _snapshot(tmp_path) == before


def test_registered_jobs_prioritize_declared_roles_without_probing_paths(tmp_path, monkeypatch):
    from vcstudio.project.job_membership import iter_registered_jobs

    root = tmp_path / 'actual'
    project = {
        'root': str(tmp_path / 'stale'),
        'members': {'clean_slab': 'slab', 'gas_ref': 'gas', 'configs': ['configs/OH'],
                    'molecules': {'CO': 'molecules/CO'}},
        'standalone': ['other', 'configs/../slab'],
        'species_ref_jobs': {'gas': './gas', 'OH': str(root / 'configs' / 'OH'),
                             'ref': 'other', 'N2': 'molecules/N2'},
        'molecules_dir': 'not-a-job', 'reference_project': 'not-a-project-job',
    }
    expected = [(str(root / name), role) for name, role in (
        ('slab', 'clean'), ('gas', 'gas'), ('configs/OH', 'config'),
        ('molecules/CO', 'molecule'), ('other', 'standalone'), ('molecules/N2', 'molecule'))]

    def forbidden(*_args, **_kwargs):
        pytest.fail('membership lookup must not stat or resolve project members')

    with monkeypatch.context() as isolated:
        isolated.setattr(Path, 'stat', forbidden)
        isolated.setattr(os.path, 'realpath', forbidden)
        result = list(iter_registered_jobs(project, root / 'project.yaml'))
    assert result == expected


def test_registered_jobs_skip_invalid_and_nonlocal_members(tmp_path):
    from vcstudio.project.job_membership import iter_registered_jobs

    bad = [None, 0, {}, ' ', 'bad\0value', '//example.invalid/share', r'\\example.invalid\share',
           'ssh://example.invalid/job', 'file://example.invalid/job', 'C:relative']
    project = {'members': {'configs': bad, 'molecules': ['valid']},
               'standalone': bad, 'species_ref_jobs': {'CO': None}}
    assert list(iter_registered_jobs(project, str(tmp_path / 'project.yaml'))) == [
        (str(tmp_path / 'valid'), 'molecule')]
    assert list(iter_registered_jobs(project, '//example.invalid/project.yaml')) == []


def test_duplicate_explicit_paths_are_one_job_without_registry_access(tmp_path):
    config = tmp_path / 'vcstudio'
    config.mkdir()
    for name in ('jobs.json', 'projects.json'):
        (config / name).write_text('{broken', encoding='utf-8')
    first = _job(tmp_path, 'first', 'FAILED')
    second = _job(tmp_path, 'second', 'RUNNING')
    before = _snapshot(tmp_path)
    report = json.loads(_cli(tmp_path, 'status', '--job-dir', first.name, '--job-dir', first,
                             '--job-dir', first / '..' / first.name, '--job-dir', second, '--json'))
    assert report['total'] == report['matched'] == 2
    assert report['counts'] == {'FAILED': 1, 'RUNNING': 1}
    assert report['unreadable'] == []
    assert all(not row['projects'] for row in report['jobs'])
    assert _snapshot(tmp_path) == before


def test_duplicate_ledger_entries_keep_original_indices_even_when_filtered(tmp_path):
    first = _job(tmp_path, 'first', 'FAILED')
    second = _job(tmp_path, 'second', 'RUNNING')
    duplicate = str(first).upper() if os.name == 'nt' else str(first)
    entries = [str(first), duplicate, str(first / '..' / first.name), str(second)]
    path = tmp_path / 'jobs.json'
    path.write_text(json.dumps({'job_dirs': entries}), encoding='utf-8')
    before = _snapshot(tmp_path)
    args = ('status', '--ledger', path)
    report = json.loads(_cli(tmp_path, *args, '--json', code=1))
    assert report['total'] == 4 and report['matched'] == 2
    assert report['counts'] == {'FAILED': 1, 'RUNNING': 1}
    assert [row['index'] for row in report['jobs']] == [1, 4]
    assert report['unreadable'] == [
        {'source': 'job', 'index': i, 'reason': 'duplicate_locator'} for i in (2, 3)]
    output = _cli(tmp_path, *args, '--state', 'running', code=1)
    assert 'first' not in output and 'second' in output
    assert '#2' in output and '#3' in output and '重复' in output
    assert _snapshot(tmp_path) == before


def test_corrupt_yaml_does_not_hide_later_jobs_or_fabricate_done(tmp_path):
    first = _job(tmp_path, 'first', 'RUNNING')
    duplicate = _job(tmp_path, 'PRIVATE-duplicate', 'FAILED')
    with (duplicate / 'job.yaml').open('a', encoding='utf-8') as handle:
        handle.write('state: DONE\n')
    tagged = _job(tmp_path, 'PRIVATE-tag', 'FAILED')
    (tagged / 'job.yaml').write_text('state: DONE\ncreated_at: !!timestamp 2026-12\n',
                                     encoding='utf-8')
    last = _job(tmp_path, 'last', 'FAILED')
    before = _snapshot(tmp_path)
    args = ('status', '--job-dir', first, '--job-dir', duplicate, '--job-dir', tagged,
            '--job-dir', last, '--json')
    report = json.loads(_cli(tmp_path, *args, code=1))
    assert report['counts'] == {'RUNNING': 1, 'FAILED': 1}
    assert report['unreadable'] == [
        {'source': 'job', 'index': i, 'reason': 'manifest_unreadable'} for i in (2, 3)]
    filtered = json.loads(_cli(tmp_path, *args, '--state', 'DONE', code=1))
    assert filtered['matched'] == 0 and filtered['unreadable'] == report['unreadable']
    assert _snapshot(tmp_path) == before


def test_bad_project_scalar_does_not_abort_batch(tmp_path):
    job = _job(tmp_path, 'working', 'RUNNING')
    path = tmp_path / 'jobs.json'
    ledger.register(job, path=path)
    project = tmp_path / 'PRIVATE.yaml'
    project.write_text('name: bad\nmembers: {configs: []}\ncreated_at: !!timestamp 2026-12\n',
                       encoding='utf-8')
    (tmp_path / 'projects.json').write_text(json.dumps({'projects': [str(project)]}),
                                            encoding='utf-8')
    report = json.loads(_cli(tmp_path, 'status', '--ledger', path, '--json', code=1))
    assert report['counts'] == {'RUNNING': 1}
    assert report['unreadable'] == [
        {'source': 'project', 'index': 1, 'reason': 'project_unreadable'}]


def test_conflicting_registry_keys_cannot_silently_hide_jobs(tmp_path):
    job = _job(tmp_path, 'failed', 'FAILED')
    path = tmp_path / 'jobs.json'
    path.write_text('{"job_dirs": ' + json.dumps([str(job)]) + ', "job_dirs": []}',
                    encoding='utf-8')
    report = json.loads(_cli(tmp_path, 'status', '--ledger', path, '--json', code=1))
    assert report['total'] is None and report['unreadable'][0]['source'] == 'ledger'
    path.write_text(json.dumps({'job_dirs': [str(job)]}), encoding='utf-8')
    (tmp_path / 'projects.json').write_text('{"projects":["PRIVATE"],"projects":[]}',
                                            encoding='utf-8')
    report = json.loads(_cli(tmp_path, 'status', '--ledger', path, '--json', code=1))
    assert report['counts'] == {'FAILED': 1}
    assert report['unreadable'] == [{'source': 'registry', 'reason': 'registry_unreadable'}]


def test_invalid_project_is_reported_and_unsafe_project_name_suppressed(tmp_path):
    path = tmp_path / 'jobs.json'
    job = _job(tmp_path, 'test')
    ledger.register(job, path=path)
    registry = tmp_path / 'projects.json'
    project = adsorption.save_project(tmp_path, {
        'name': 'C:\\PRIVATE\\project', 'members': {'configs': [str(job)]}})
    adsorption.register_project(project, path=registry)
    adsorption.register_project(tmp_path / 'PRIVATE-missing.yaml', path=registry)
    report = json.loads(_cli(tmp_path, 'status', '--ledger', path, '--json', code=1))
    assert report['jobs'][0]['state'] == 'CREATED'
    assert [row['source'] for row in report['unreadable']] == ['project']


@pytest.mark.parametrize('args', [
    ('--state', 'validated'), ('--job-dir', '.', '--ledger', 'jobs.json'),
    ('--job-dir', '.', '--project', 'Au')])
def test_invalid_options_exit_two(tmp_path, args):
    assert not _cli(tmp_path, 'status', *args, code=2)


def test_nonlocal_locators_never_reach_file_readers(tmp_path, monkeypatch, capsys):
    def forbidden(*_args, **_kwargs):
        pytest.fail('must reject nonlocal entries before any read')

    monkeypatch.setattr(manifest, 'load_manifest', forbidden)
    monkeypatch.setattr(adsorption, 'load_project', forbidden)
    for name, key in [('jobs', 'job_dirs'), ('projects', 'projects')]:
        (tmp_path / f'{name}.json').write_text(
            json.dumps({key: ['//example.invalid/PRIVATE', 'ssh://example.invalid/PRIVATE']}),
            encoding='utf-8')
    assert main(['status', '--ledger', str(tmp_path / 'jobs.json'), '--json']) == 1
    out = capsys.readouterr().out
    assert 'PRIVATE' not in out
    assert len(json.loads(out)['unreadable']) == 4


def test_redirected_default_ledger_rejected_before_stat(monkeypatch, capsys):
    locator = Path('//example.invalid/PRIVATE/jobs.json')
    monkeypatch.setattr(ledger, 'default_ledger_path', lambda: locator)
    original = Path.stat

    def local_stat(path, *args, **kwargs):
        if path == locator:
            pytest.fail('must reject a network share before stat')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', local_stat)
    assert main(['status', '--json']) == 1
    out = capsys.readouterr().out
    assert 'PRIVATE' not in out
    assert json.loads(out)['unreadable'][0]['source'] == 'ledger'


def test_gen_registers_a_job_visible_to_status(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'POSCAR').write_text(
        'test\n1\n10 0 0\n0 10 0\n0 0 10\nC\n1\nDirect\n0 0 0\n', encoding='utf-8')
    (tmp_path / 'INCAR').write_text('ISMEAR = 0\nNSW = 0\n', encoding='utf-8')
    lib = tmp_path / 'lib' / 'C'
    lib.mkdir(parents=True)
    (lib / 'POTCAR').write_text('TITEL = synthetic C\nENMAX = 300.00;\n', encoding='utf-8')
    assert main(['gen', '--poscar', 'POSCAR', '--incar', 'INCAR', '--lib-root', 'lib',
                 '--calc-type', 'molecule', '-o', 'C-test']) == 0
    capsys.readouterr()
    before = _snapshot(tmp_path)
    assert main(['status', '--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['counts'] == {'CREATED': 1}
    assert report['jobs'][0]['name'] == 'C-test'
    assert _snapshot(tmp_path) == before
