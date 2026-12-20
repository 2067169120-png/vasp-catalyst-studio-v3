"""Audit the frozen selector of the requested revision, independent of the latest report."""
from __future__ import annotations

import json

from tests.test_batch_report_service import _batch_api, _project_ids
from tests.test_report_workbench import _html_request, _publish


def _publish_single(api, path, pid, config, tmp_path):
    request = _html_request(pid, requested_kind="final")
    request["spec"]["scope"]["configuration_ids"] = [config]
    preview = api.report_workbench_preview(pid, request)
    assert preview["ok"], preview["error"]
    result = _publish(api, path, tmp_path / "single", preview)
    assert result["ok"], result["error"]
    return result["revision"]["revision_id"]


def _publish_comparison(api, ids, tmp_path):
    result = api.proj_batch_report(
        ids, str(tmp_path / "comparison"), formats=["html"], include_individual=False,
    )
    assert result["ok"], result["error"]
    return result["revision"]["revision_id"]


def _rows(api, pid):
    history = api.report_workbench_history(pid)
    assert history["ok"], history["error"]
    return {row["revision_id"]: row for row in history["revisions"]}


def test_single_revisions_keep_their_own_scope_after_comparison(tmp_path):
    api, paths, stores, summaries, _ = _batch_api(tmp_path)
    ids = _project_ids(api, paths, stores)
    pid = ids[0]
    left = _publish_single(api, paths[0], pid, "job-a-2", tmp_path)
    right = _publish_single(api, paths[0], pid, "job-a-3", tmp_path)
    assert api.report_revision_scientific_diff(pid, left, right)["ok"]
    comparison = _publish_comparison(api, ids, tmp_path)

    history = _rows(api, pid)
    assert set(history) == {left, right, comparison}
    assert all(row["current"] for row in history.values()), history
    diff = api.report_revision_scientific_diff(pid, left, right)
    assert diff["ok"] and diff["scope"]["changed"]
    assert diff["scope"]["left"]["configuration_ids"] == ["job-a-2"]
    assert diff["scope"]["right"]["configuration_ids"] == ["job-a-3"]
    numeric = {item["key"]: (item["left"], item["right"])
               for item in diff["numeric_values"]}
    assert numeric["configuration[job-a-2].delta_e"] == (-4.0, None)
    assert numeric["configuration[job-a-3].delta_e"] == (None, -3.0)
    assert "revision.sequence" not in numeric
    summaries[stores[paths[0]]["project_uuid"]]["rows"][1]["delta_e"] -= 0.5
    history = _rows(api, pid)
    assert history[left]["current"] and not history[right]["current"]
    assert not history[comparison]["current"]
    assert api.report_evidence_graph(pid, left)["ok"]
    assert not api.report_revision_scientific_diff(pid, left, right)["ok"]


def test_comparison_history_and_insights_replay_non_anchor_project(tmp_path):
    api, paths, stores, summaries, _ = _batch_api(tmp_path)
    ids = _project_ids(api, paths, stores)
    pid = ids[0]
    left = _publish_comparison(api, ids, tmp_path)
    right = _publish_comparison(api, ids, tmp_path)
    assert api.report_revision_scientific_diff(pid, left, right)["ok"]
    summaries[stores[paths[1]]["project_uuid"]]["rows"][0]["delta_e"] -= 0.5
    assert api.proj_report_status(pid)["artifact_status"] == "stale"
    history = _rows(api, pid)
    assert all(not row["current"] and row["artifact_status"] == "stale"
               for row in history.values()), history
    graph = api.report_evidence_graph(pid, right)
    diff = api.report_revision_scientific_diff(pid, left, right)
    assert not graph["ok"] and graph["status"] == "stale"
    assert not diff["ok"] and diff["status"] == "stale"
    assert str(tmp_path) not in json.dumps((history, graph, diff), ensure_ascii=False)


def test_foreign_lineage_cannot_be_relabelled_by_moving_its_history_entry(tmp_path):
    api, paths, stores, _, _ = _batch_api(tmp_path)
    ids = _project_ids(api, paths, stores)
    revision = _publish_single(api, paths[0], ids[0], "job-a-2", tmp_path)
    original = tmp_path / "a" / ".vcstudio" / "reports" / "history.json"
    wrong = tmp_path / "b" / ".vcstudio" / "reports" / "history.json"
    wrong.parent.mkdir(parents=True)
    copied = json.loads(original.read_text(encoding="utf-8"))
    copied["project_id"] = ids[1]
    wrong.write_text(json.dumps(copied), encoding="utf-8")
    assert not _rows(api, ids[1])[revision]["current"]
    assert not api.report_evidence_graph(ids[1], revision)["ok"]
    assert _rows(api, ids[0])[revision]["current"]


def test_comparison_rechecks_non_anchor_evidence_even_if_energy_rounds_the_same(tmp_path):
    api, paths, stores, _, _ = _batch_api(tmp_path)
    ids = _project_ids(api, paths, stores)
    revision = _publish_comparison(api, ids, tmp_path)
    assert _rows(api, ids[0])[revision]["current"]
    changed = stores[paths[1]]["members"]["configs"][0]
    original_load = api._manifest.load_manifest

    def changed_manifest(path):
        item = original_load(path)
        if str(path) == changed:
            item["results"]["fetched_sha256"]["OUTCAR"] = "f" * 64
        return item

    api._manifest.load_manifest = changed_manifest
    assert not api.proj_report_status(ids[0])["artifact_current"]
    assert not _rows(api, ids[0])[revision]["current"]
    assert api.report_evidence_graph(ids[0], revision)["status"] == "stale"


def test_legacy_comparison_replays_original_projection_only(tmp_path, monkeypatch):
    api, paths, stores, summaries, _ = _batch_api(tmp_path)
    ids = _project_ids(api, paths, stores)
    snapshot_for_paths = api._comparison_snapshot_for_paths

    def legacy_snapshot(paths, preset_key=None, **kwargs):
        return snapshot_for_paths(paths, preset_key, bind_inputs=False)

    with monkeypatch.context() as old:
        old.setattr(api, "_comparison_snapshot_for_paths", legacy_snapshot)
        legacy = _publish_comparison(api, ids, tmp_path)
    assert api.proj_report_status(ids[0])["artifact_current"]
    current = _publish_comparison(api, ids, tmp_path)
    assert api.report_revision_scientific_diff(ids[0], legacy, current)["ok"]
    summaries[stores[paths[1]]["project_uuid"]]["rows"][0]["delta_e"] -= 0.5
    history = _rows(api, ids[0])
    assert not history[legacy]["current"] and not history[current]["current"]
