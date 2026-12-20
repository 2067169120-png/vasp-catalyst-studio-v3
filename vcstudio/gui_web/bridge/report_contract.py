"""Web 报告接口使用的格式、资格与投影约定。"""
from __future__ import annotations

_REPORT_KINDS = frozenset({'final', 'diagnostic', 'draft'})
_REPORT_FORMATS = ('html', 'docx', 'pdf')
_REPORT_QUALIFICATIONS = frozenset({
    'diagnostic',
    'adsorption_result_verified',
    'thermodynamic_path_verified',
    'kinetic_evidence_verified',
    'publication_package_verified',
    'human_scientific_reviewed',
})
_REACTION_PROJECTION_BINDING_SCHEMA = (
    'vcstudio.reaction-projection-binding/v1')
# One server-private slot on the per-build context.  The ``_token`` suffix is
# also denied by the generic public projector as defence in depth.  Contexts
# are newly constructed by ``_analysis_workbench_build`` and never reused
# across public requests.
_REACTION_REQUEST_SNAPSHOT_KEY = '_reaction_snapshot_token'


class _ReportInputChanged(RuntimeError):
    """Raised when report inputs change between snapshot and marker commit."""
