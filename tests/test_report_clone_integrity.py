"""A new project identity cannot own the source project's report history."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.test_batch_report_service import _batch_api, _project_ids
from tests.test_report_history_integrity import _publish_comparison
from tests.test_report_scope_integrity import _path_project
from tests.test_report_workbench import _html_request, _publish
from vcstudio.project import adsorption
from vcstudio.project.project_lifecycle import ProjectLifecycleError, ProjectLifecycleService


@pytest.mark.parametrize("action", ["clone", "adopt"])
def test_new_identity_starts_fresh_without_overwriting_source_history(tmp_path, action):
    api, path, pid, _ = _path_project(tmp_path)
    first = api.report_workbench_preview(pid, _html_request(pid, requested_kind="final"))
    assert _publish(api, path, tmp_path / "original-output", first)["ok"]
    source = Path(path).parent
    history = source / ".vcstudio" / "reports" / "history.json"
    original = history.read_bytes()
    project = adsorption.load_project(path)
    project["autopilot_report_blocked"] = {"reason": "prior project"}
    adsorption.save_project(source, project)
    lifecycle = ProjectLifecycleService(adsorption.default_registry_path())
    target = tmp_path / "copy"
    if action == "clone":
        plan = lifecycle.preflight_clone(source, target)
    else:
        shutil.copytree(source, target)
        plan = lifecycle.preflight_adopt(target)
    assert plan.ready
    result = lifecycle.apply(plan)
    other_path = result["project_path"]
    other = adsorption.load_project(other_path)
    other_id = api._workspace_project_id(other_path, other)
    assert other_id != pid
    assert {"autopilot_report", "autopilot_report_done",
            "autopilot_report_blocked"}.isdisjoint(other)
    empty = api.report_workbench_history(other_id)
    assert empty["ok"] and empty["revisions"] == []
    if action == "adopt":
        prior = list((target / ".vcstudio").glob("reports-prior-*/history.json"))
        assert len(prior) == 1 and prior[0].read_bytes() == original
    assert api.proj_report_status(other_id)["artifact_status"] == "missing"
    preview = api.report_workbench_preview(
        other_id, _html_request(other_id, requested_kind="final"))
    assert preview["ok"] and preview["base_revision"] == 0, preview.get("error")
    output = _publish(api, other_path, tmp_path / "new-output", preview)
    assert output["ok"] and output["revision"]["sequence"] == 1
    assert history.read_bytes() == original
    assert api.report_workbench_history(pid)["revisions"][0]["current"]
    assert api.report_workbench_history(other_id)["revisions"][0]["current"]


def test_foreign_comparison_marker_cannot_complete_a_different_project(tmp_path):
    api, paths, stores, _, _ = _batch_api(tmp_path)
    ids = _project_ids(api, paths, stores)
    _publish_comparison(api, ids, tmp_path)
    # A legacy clone may still have its source's marker before the first new publish.
    stores[paths[1]]["autopilot_report"] = stores[paths[0]]["autopilot_report"]
    rows = {row["project_id"]: row for row in api.pipeline_status()["projects"]}
    assert rows[ids[0]]["artifact_current"]
    assert not rows[ids[1]]["artifact_current"]
    assert rows[ids[1]]["stage"] != "report_done"
    assert api.proj_report_status(ids[1])["artifact_status"] == "stale"


def test_reminted_adoption_failure_restores_original_index_and_journals(tmp_path, monkeypatch):
    from tests.test_project_lifecycle import _project, _registry

    project = _project(tmp_path / "copy")
    store = project.parent / ".vcstudio" / "reports"
    (store / "transactions").mkdir(parents=True)
    index = store / "history.json"
    journal = store / "transactions" / "first.json"
    index.write_bytes(b"original index")
    journal.write_bytes(b"original transaction")
    original = project.read_bytes()
    service = ProjectLifecycleService(_registry(tmp_path / "projects.json", []))
    plan = service.preflight_adopt(project)

    def fail_registry(*args):
        assert not store.exists()
        raise OSError("write failed")

    monkeypatch.setattr(service, "_write_registry", fail_registry)
    with pytest.raises(ProjectLifecycleError, match="not adopted"):
        service.apply(plan)
    assert project.read_bytes() == original
    assert index.read_bytes() == b"original index"
    assert journal.read_bytes() == b"original transaction"
    assert not list(store.parent.glob("reports-prior-*"))


def test_pre_fix_clone_can_start_its_own_history_without_adopting_source_bytes(tmp_path):
    api, path, pid, _ = _path_project(tmp_path)
    preview = api.report_workbench_preview(pid, _html_request(pid, requested_kind="final"))
    assert _publish(api, path, tmp_path / "old-output", preview)["ok"]
    source = Path(path).parent
    target = tmp_path / "old-copy"
    lifecycle = ProjectLifecycleService(adsorption.default_registry_path())
    lifecycle.apply(lifecycle.preflight_clone(source, target))
    # Reproduce the on-disk shape created by older lifecycle versions.
    original = adsorption.load_project(source)
    copied = adsorption.load_project(target)
    copied["autopilot_report"] = original["autopilot_report"]
    copied["autopilot_report_done"] = original["autopilot_report_done"]
    other_path = str(adsorption.save_project(target, copied))
    other_id = api._workspace_project_id(other_path, copied)
    store = target / ".vcstudio" / "reports"
    shutil.copytree(source / ".vcstudio" / "reports", store)
    index = store / "history.json"
    previous = index.read_bytes()

    old_revision = original["autopilot_report"]["revision"]["revision_id"]
    assert not api.report_evidence_graph(other_id, old_revision)["ok"]
    assert not api.proj_report_status(other_id)["artifact_current"]
    history = api.report_workbench_history(other_id)
    assert history["ok"] and history["revisions"] == []
    trial = api.report_workbench_preview(other_id, _html_request(other_id, requested_kind="final"))
    assert trial["ok"] and trial["base_revision"] == 0
    assert index.read_bytes() == previous
    result = _publish(api, other_path, tmp_path / "new-output", trial)
    assert result["ok"] and result["revision"]["sequence"] == 1
    assert result["revision"]["revision_id"] != old_revision
    assert api.proj_report_status(other_id)["artifact_current"]
    assert api.report_evidence_graph(other_id, result["revision"]["revision_id"])["ok"]
    assert not api.report_evidence_graph(other_id, old_revision)["ok"]
    assert (source / ".vcstudio" / "reports" / "history.json").read_bytes() == previous
    assert any(item.read_bytes() == previous for item in store.glob("history-prior-*.json"))


def test_foreign_index_alone_is_not_proof_of_a_reminted_clone(tmp_path):
    api, paths, stores, _, _ = _batch_api(tmp_path)
    ids = _project_ids(api, paths, stores)
    _publish_comparison(api, ids, tmp_path)
    old = tmp_path / "a" / ".vcstudio" / "reports" / "history.json"
    wrong = tmp_path / "b" / ".vcstudio" / "reports" / "history.json"
    wrong.parent.mkdir(parents=True)
    wrong.write_bytes(old.read_bytes())
    assert not api.report_workbench_history(ids[1])["ok"]
    assert not api.report_workbench_preview(ids[1], _html_request(ids[1]))["ok"]
    assert wrong.read_bytes() == old.read_bytes()
