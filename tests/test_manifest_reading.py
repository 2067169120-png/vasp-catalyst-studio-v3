"""Read failures are isolated to one job, without changing YAML merge semantics."""
from __future__ import annotations

import pytest
import yaml

from vcstudio.shared import manifest


@pytest.mark.parametrize('text', [
    'state: FAILED\n"state": DONE\n',
    'state: RUNNING\ninputs: {engine: vasp, engine: cp2k}\n',
    '<<: {state: RUNNING, state: DONE}\n',
    'state: DONE\ncreated_at: !!timestamp 2026-12\n',
    'state: DONE\ncreated_at: 2026-13-45\n',
    'state: DONE\ninputs: {value: !!bool invalid}\n',
    'state: DONE\ninputs: {value: !!int ""}\n',
])
def test_corrupt_manifest_is_unreadable(tmp_path, text):
    path = tmp_path / 'job.yaml'
    path.write_text(text, encoding='utf-8')
    before = path.read_bytes()
    assert manifest.load_manifest(tmp_path) is None
    assert path.read_bytes() == before


def test_explicit_fields_can_override_merged_defaults_without_mutating_loader(tmp_path):
    text = """\
defaults: &defaults
  state: CREATED
  task_type: relax
  inputs: &inputs {engine: vasp, name: test}
fallback: &fallback {state: SUBMITTED, calc_type: slab}
<<: [*defaults, *fallback]
state: FAILED
inputs:
  <<: *inputs
  engine: cp2k
state_history:
  - {state: CREATED, at: 2026-12-18T00:00:00}
  - {state: FAILED, at: 2026-12-19T12:00:00}
"""
    (tmp_path / 'job.yaml').write_text(text, encoding='utf-8')
    result = manifest.load_manifest(tmp_path)
    assert result == yaml.safe_load(text)
    assert result['state'] == 'FAILED' and result['task_type'] == 'relax'
    assert result['inputs'] == {'engine': 'cp2k', 'name': 'test'}
    assert yaml.safe_load('state: FAILED\nstate: DONE\n')['state'] == 'DONE'
