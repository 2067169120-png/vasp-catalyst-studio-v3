"""All default locations touched by offline tests belong to the test profile."""
from pathlib import Path

from vcstudio.project import external_references, research_notebook


def test_local_evidence_uses_isolated_profile(tmp_path):
    for target in (
        research_notebook._default_anchor_root(),
        external_references._default_cache_root(),
    ):
        assert Path(target).is_relative_to(tmp_path)
        assert not target.exists()
