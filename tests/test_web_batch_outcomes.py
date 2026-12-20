"""混合批次和不确定的远端结果，绝不把忙碌掩盖的修改当作无副作用。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from vcstudio.cluster.profiles import ClusterProfile
from vcstudio.gui_web.api import Api


def _detail():
    return {
        "index": 1, "code": "unknown_remote_job_operation", "action": "cancel",
        "recovery_status": "remote_accepted", "scheduler_job_id": "42",
    }


def test_mixed_busy_and_unknown_operation_cannot_be_automatically_replayed():
    calls = []

    def cancel(_profile, _targets, **kwargs):
        calls.append(True)
        return {
            "ok": False, "cancelled": ["41"], "failed": [{"job_id": "42", "reason": "unknown"}],
            "requires_manual_recovery": True, "recovery_count": 1, "busy": True, "busy_count": 1,
            "recovery_details": [{**_detail(), "dir": "private", "password": "redact-me"}],
        }

    api = Api(batch_ops_mod=SimpleNamespace(cancel_batch=cancel))
    api._resolve = lambda *args: (SimpleNamespace(name="test"), None, None)
    params = (["a", "b", "c"], "test", None, False, "mixed-cancel-001")
    first = api.jobs_cancel_batch(*params)
    replay = api.jobs_cancel_batch(*params)
    assert len(calls) == 1
    assert replay["replayed"] is True
    assert first["recovery_details"] == replay["recovery_details"] == [_detail()]
    assert replay["cancelled"] == ["41"]


def test_partial_success_never_reenters_mutation_even_when_other_target_busy():
    api = Api()
    calls = []

    def attempt():
        calls.append(True)
        return {"busy": True, "busy_count": 1, "results": [("a", True, "ok"), ("b", False, "busy")]}

    kwargs = dict(action="continue", profile="test", dirs=["a", "b"], invoke=attempt)
    api._run_job_operation_once("mixed-continue-001", **kwargs)
    replay = api._run_job_operation_once("mixed-continue-001", **kwargs)
    assert len(calls) == 1
    assert replay["replayed"] is True


def test_repair_recovery_projection_keeps_only_public_diagnostics():
    detail = {**_detail(), "action": "continue"}
    result = Api._public_repair_operation({
        "requires_manual_recovery": True, "recovery_count": 1,
        "recovery_details": [{**detail, "job_dir": "/private/job", "token": "secret"}],
    }, "job-1")
    assert result["recovery_count"] == 1
    assert result["recovery_details"] == [detail]


@pytest.mark.parametrize("response, expected", [
    ({"ok": False, "error": "adapter failed"}, "adapter failed"),
    ({"results": []}, "回执"),
    ({"results": [("wrong-target", True, "done")]}, "回执"),
    ({"results": [("job", False, "unknown")], "requires_manual_recovery": True,
      "recovery_count": 1, "recovery_details": [{**_detail(), "index": 0}]}, "人工"),
])
def test_project_submit_never_converts_missing_or_unknown_receipts_to_success(
        tmp_path, response, expected):
    project = {"root": str(tmp_path), "members": {"clean_slab": "job", "configs": []}}
    profile = ClusterProfile(name="hpc", remote_root="/work", queue="q", ppn=16, auth="key",
                             vasp_cmd="srun -n {cores} vasp_std")
    called = []
    api = Api(
        profiles_mod=SimpleNamespace(load_profiles=lambda: {"hpc": profile}),
        adsorption_mod=SimpleNamespace(load_project=lambda _: project),
        manifest_mod=SimpleNamespace(load_manifest=lambda _: {"state": "CREATED"}),
        batch_ops_mod=SimpleNamespace(submit_batch=lambda *args: called.append(1) or response),
    )
    api._bind_reuse_execution_environment = lambda *_: None
    api._reuse_submission_guard = lambda *_: None
    result = api._submit_project_with_resources_for_path(
        "/project.yaml", "hpc", 16, "10:00:00", idempotency_key="submit-proj-003")
    assert called == [1]
    assert not result["ok"] and not result["submitted"]
    assert expected in result["error"] and "可安全重试" not in result["error"]
    assert "launch" not in project
