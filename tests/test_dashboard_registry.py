"""Read-only project projections share membership without expanding scheduler authority."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from vcstudio.cluster import ledger
from vcstudio.gui_web.api import Api
from vcstudio.project import adsorption


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


def _job(directory, job_id, state="DONE", **extra):
    _write(directory / "job.yaml", {"job_id": job_id, "state": state, **extra})
    return str(directory)


def _project(folder, key, members, **extra):
    return _write(folder / "project.yaml", {
        "project_uuid": key * 32, "name": "Pt", "members": members, **extra,
    })


def _install(projects, jobs):
    _write(adsorption.default_registry_path(), {"projects": projects})
    _write(ledger.default_ledger_path(), {"job_dirs": jobs})


def _api(**kwargs):
    api = Api(
        config_mod=SimpleNamespace(get_ui_state=lambda: {}),
        profiles_mod=SimpleNamespace(load_profiles=lambda: {}),
        workspace_state_store=SimpleNamespace(read=lambda: {
            "preferences": {"current_project_id": "project-" + "b" * 32,
                            "selected_job_id": "slab-b"},
        }), **kwargs)
    api._workspace_intent = lambda _degraded: {}
    return api


@pytest.mark.parametrize("start_in_first", [False, True])
def test_local_members_follow_their_document_not_cwd_or_recorded_root(
        tmp_path, monkeypatch, start_in_first):
    a, b = tmp_path / "a", tmp_path / "b"
    slab_a = _job(a / "slab", "slab-a")
    slab_b = _job(b / "slab", "slab-b", "RUNNING", inputs={"engine": "cp2k"})
    gas = _job(a / "gas", "shared")
    extra = _job(b / "other", "extra", "FAILED", inputs={"engine": "other"})
    first = _project(a, "a", {"clean_slab": "slab", "gas_ref": "gas"})
    second = _project(b, "b", {"clean_slab": "slab", "molecules": [gas]},
                      species_ref_jobs={"H": gas}, standalone=["other"], root=str(a))
    document = json.loads(Path(second).read_text(encoding="utf-8"))
    # The registry also accepts a project folder as a legacy locator.
    _install([first, str(b)], [slab_a, slab_b, gas, extra])
    monkeypatch.chdir(a if start_in_first else tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.yaml")}
    api = _api()
    aid, bid = ("project-" + key * 32 for key in ("a", "b"))
    dashboard = api.dashboard_snapshot()
    jobs = {row["id"]: row for row in api.list_jobs()["jobs"]}
    assert jobs["slab-a"]["project_id"] == aid and jobs["slab-b"]["project_id"] == bid
    assert jobs["extra"]["role"] == "standalone" and jobs["extra"]["project_id"] == bid
    assert jobs["shared"]["project_id"] == aid
    assert jobs["shared"]["memberships"] == [
        {"project": "Pt", "project_id": aid, "role": "gas"},
        {"project": "Pt", "project_id": bid, "role": "molecule"},
    ]
    assert dashboard["jobs"]["total"] == 4
    assert {r["id"]: r["project_id"] for r in dashboard["jobs"]["recent"]} == {
        key: row["project_id"] for key, row in jobs.items()}
    assert [(p["n_done"], p["n_members"]) for p in api.proj_list()["projects"]] == [
        (2, 2), (1, 2)]
    assert dashboard["pipeline"] == api.pipeline_status()
    assert [(p["stage"], p["done"], p["total"]) for p in dashboard["pipeline"]["projects"]] == [
        ("analysis", 2, 2), ("monitor", 1, 2)]
    ctx = api.workspace_context()
    assert ctx["project"]["selected_job"]["state"] == "RUNNING"
    assert ctx["project"]["actual_engines"] == ["cp2k", "vasp"]
    assert ctx["project"]["member_count"] == 2 and ctx["project"]["done_count"] == 1
    assert ctx["pipeline"]["stage"] == "monitor"
    assert tmp_path.name not in json.dumps([dashboard, ctx])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*.yaml")}
    assert api._resolve_project_id(bid)["project"] == document


@pytest.mark.parametrize("bad", [[{"path": "bad"}], "config", [42]])
def test_broken_project_cannot_take_ownership_of_shared_reference(tmp_path, bad):
    shared = _job(tmp_path / "shared", "ref")
    first = _project(tmp_path / "a", "a", {"molecules": [shared]})
    second = _project(tmp_path / "b", "b", {"gas_ref": shared})
    broken = _project(tmp_path / "c", "c", {"gas_ref": shared, "configs": bad})
    _install([first, second, broken], [shared])
    api = _api()
    snapshot = api.dashboard_snapshot()
    assert snapshot["projects"]["total"] == len(api.proj_list()["projects"]) == 2
    assert snapshot["projects"]["error"] and snapshot["pipeline"]["failed_count"] == 1
    row = api.list_jobs()["jobs"][0]
    assert len(row["memberships"]) == 2
    assert row["project_id"] == snapshot["jobs"]["recent"][0]["project_id"] == "project-" + "b" * 32


def test_one_bad_registry_locator_and_duplicate_ids_have_correct_denominator(tmp_path):
    job = _job(tmp_path / "slab", "slab-b", "RUNNING")
    other = _job(tmp_path / "other", "other")
    valid = _project(tmp_path / "b", "b", {"clean_slab": job})
    copies = [_project(tmp_path / key, "a", {"gas_ref": other}) for key in ("a", "copy")]
    _install([None, valid, *copies], [job, other])
    api = _api()
    data = api.dashboard_snapshot()
    assert data["projects"]["total"] == 1 and data["projects"]["error"]
    assert api.workspace_context()["project"]["selected_job"]["id"] == "slab-b"
    assert {r["id"]: r["project_id"] for r in data["jobs"]["recent"]} == {
        "slab-b": "project-" + "b" * 32, "other": None}
    p = data["pipeline"]
    assert p["status"] == "degraded" and p["registered_total"] == 4
    assert p["successful_count"] == 1 and p["failed_count"] == 3
    assert len({f["project_ref"] for f in p["failures"]}) == 3
    assert tmp_path.name not in json.dumps(data)


def test_damaged_indexes_do_not_report_successful_empty_results(tmp_path):
    job = _job(tmp_path / "slab", "slab-b", "RUNNING")
    proj = _project(tmp_path / "b", "b", {"clean_slab": job})
    _install([proj], [job])
    api = _api()
    ledger.default_ledger_path().write_bytes(b"{")
    result = api.dashboard_snapshot()
    assert result["jobs"]["total"] is None and result["jobs"]["error"]
    assert not result["overview"]["ok"] and result["pipeline"]["projects"][0]["stage"] == "monitor"
    assert not api.overview_stats()["ok"] and api.list_jobs()["error"]
    _install([proj], [job])
    adsorption.default_registry_path().write_bytes(b"{")
    result = api.dashboard_snapshot()
    assert result["projects"]["total"] is None and result["projects"]["error"]
    assert result["pipeline"]["status"] == "unavailable"
    assert result["jobs"]["counts"]["running"] == 1
    assert result["jobs"]["recent"][0]["project_id"] is None
    assert tmp_path.name not in json.dumps(result)


def test_bad_ledger_rows_are_partial_and_never_cleaned_as_missing(tmp_path):
    ok = _job(tmp_path / "good", "good", "RUNNING")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "job.yaml").write_bytes(b"state: [")
    _install([], [ok, None, str(broken), {"bad": str(tmp_path)}, " "])
    api = _api()
    data = api.dashboard_snapshot()
    assert data["jobs"]["total"] == 1 and data["jobs"]["stale"] == 0
    assert data["jobs"]["error"] and data["overview"]["error"]
    assert data["overview"]["jobs_total"] == 1
    assert tmp_path.name not in json.dumps(data)
    listing = api.list_jobs()
    assert len(listing["jobs"]) == 1 and not listing["stale"] and listing["error"]
    assert listing["status"] == "degraded" and listing["excluded_count"] == 4
    original = ledger.default_ledger_path().read_bytes()
    api.clean_stale()
    assert ledger.default_ledger_path().read_bytes() == original


def test_partial_and_unavailable_are_explicit_even_if_no_valid_rows_remain(tmp_path):
    _install([None], [None])
    api = _api()
    for method, path, key in (
        (api.proj_list, adsorption.default_registry_path(), "projects"),
        (api.list_jobs, ledger.default_ledger_path(), "jobs"),
    ):
        partial = method()
        assert partial[key] == [] and partial["status"] == "degraded"
        assert partial["excluded_count"] == 1 and partial["error"]
        path.write_bytes(b"{")
        unavailable = method()
        assert unavailable[key] == [] and unavailable["status"] == "unavailable"
        assert unavailable["error"] and tmp_path.name not in json.dumps(unavailable)


def test_bridge_cleanup_is_limited_to_reviewed_rows_and_returns_actual_counts(tmp_path):
    a, b, c = [str(tmp_path / name) for name in ("a", "b", "c")]
    _install([], [a, b])
    api = _api()
    reviewed = api.list_jobs()["stale"]
    _job(Path(b), "restored")
    ledger.register(c)
    assert api.clean_stale_jobs(reviewed) == {"ok": True, "removed": 1, "skipped": 1}
    assert ledger.list_dirs() == [b, c]
    assert not api.clean_stale_jobs(None)["ok"]
    assert not api.remove_jobs([b, a])["ok"]
    assert ledger.list_dirs() == [b, c]
    assert api.remove_jobs([b]) == {"ok": True, "removed": 1}
    assert (Path(b) / "job.yaml").is_file() and ledger.list_dirs() == [c]


def test_stale_cleanup_preserves_existing_unreadable_manifests(tmp_path):
    valid = _job(tmp_path / "valid", "v")
    missing = str(tmp_path / "missing")
    invalid = []
    for name, contents in (("truncated", b"state: ["), ("binary", b"\xff"),
                           ("wrong-shape", b"[bad]"), ("date", b"created_at: 2026-99-99")):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "job.yaml").write_bytes(contents)
        invalid.append(str(directory))
    _install([], invalid + [missing, valid])
    api = _api()
    cleaned = api.clean_stale()
    assert cleaned["ok"] and cleaned["removed"] == 1
    assert ledger.list_dirs() == invalid + [valid]
    data = api.dashboard_snapshot()
    assert data["jobs"]["total"] == 1 and data["jobs"]["error"]
    assert [r["id"] for r in api.list_jobs()["jobs"]] == ["v"]


def test_read_only_members_cannot_expand_the_remote_allowlist(tmp_path, monkeypatch):
    root = tmp_path / "b"
    recorded = {"scheduler_job_id": "45", "cluster": "demo"}
    job = _job(root / "slab", "slab-b", "RUNNING", **recorded)
    extra = _job(root / "other", "extra", "RUNNING", **recorded)
    path = _project(root, "b", {"clean_slab": "slab"}, standalone=[extra],
                    autopilot_managed=True, launch={"resources": {"profile": "demo"},
                                                   "submitted_job_dirs": ["slab", job, extra]})
    _install([path], [job, extra])
    monkeypatch.chdir(root)
    attempts = []
    api = _api(batch_ops_mod=SimpleNamespace(
        refresh_batch=lambda *_args: attempts.append("refresh") or {"results": []}))
    assert api.dashboard_snapshot()["pipeline"]["projects"][0]["total"] == 1
    api._tick_cluster("demo", SimpleNamespace(name="demo"), None,
                      {"cont": False, "fetch": False}, [], [])
    assert attempts == []
    assert api._project_member_dirs(adsorption.load_project(path)) == ["slab"]


def test_bad_manifest_does_not_change_project_identity_or_break_selected_sibling(tmp_path):
    ok = _job(tmp_path / "b" / "slab", "slab-b", "RUNNING",
              state_history={"at": "not-a-list"}, created_at="2026-12-01")
    broken = tmp_path / "b" / "config"
    broken.mkdir()
    (broken / "job.yaml").write_bytes(b"created_at: 2026-99-99")
    project = _project(tmp_path / "b", "b", {"clean_slab": ok, "configs": [str(broken)]})
    _install([project], [str(broken), ok])
    api = _api()
    data = api.dashboard_snapshot()
    assert data["projects"]["total"] == len(api.proj_list()["projects"]) == 1
    assert data["jobs"]["error"] and data["jobs"]["stale"] == 0
    assert data["pipeline"]["status"] == "unavailable"
    ctx = api.workspace_context()
    assert ctx["ok"] and ctx["project"]["facts_completeness"] == "partial"
    assert ctx["project"]["selected_job"]["updated_at"] == "2026-12-01"
    assert ctx["project"]["actual_engine"] is None


def test_selected_standalone_is_a_job_but_not_a_scientific_member(tmp_path):
    slab = _job(tmp_path / "b" / "slab", "slab")
    extra = _job(tmp_path / "b" / "extra", "slab-b", "FAILED",
                 inputs={"engine": "cp2k"}, task_type="relax")
    project = _project(tmp_path / "b", "b", {"clean_slab": "slab"}, standalone=["extra"])
    _install([project], [slab, extra])
    ctx = _api().workspace_context()
    assert ctx["project"]["selected_job"]["state"] == "FAILED"
    assert ctx["project"]["actual_engines"] == ["vasp"]
    assert ctx["project"]["actual_task_types"] == []
    assert ctx["project"]["member_count"] == ctx["project"]["done_count"] == 1
    assert ctx["pipeline"]["stage"] == "analysis" and not ctx["pipeline"]["needs_human"]


def test_cleanup_does_not_rewrite_a_damaged_ledger(tmp_path):
    _install([], [str(tmp_path / "missing"), None, {"unrecognized": "metadata"}])
    before = ledger.default_ledger_path().read_bytes()
    assert not _api().clean_stale()["ok"]
    assert ledger.default_ledger_path().read_bytes() == before


def test_partial_job_information_cannot_report_idle(tmp_path):
    ok = _job(tmp_path / "good", "good")
    _install([], [ok, False])
    api = _api()
    data = api.dashboard_snapshot()
    assert data["jobs"]["total"] == 1 and data["jobs"]["error"]
    assert data["overview"]["monitor"]["status"] != "空闲"
    assert data["overview"] == api.overview_stats()
    assert data["overview"]["excluded_count"] == 1
    details = api.usage_stats(30)
    assert details["ok"] and details["excluded_count"] == 1
    assert details["status"] == "degraded" and details["error"]


def test_a_broken_copy_cannot_make_a_known_duplicate_uuid_resolvable(tmp_path):
    slab = _job(tmp_path / "slab", "slab-b", "RUNNING")
    valid = _project(tmp_path / "b", "b", {"clean_slab": slab})
    broken_copy = _project(tmp_path / "copy", "b", {"configs": [{"path": slab}]})
    _install([valid, broken_copy], [slab])
    api = _api()
    data = api.dashboard_snapshot()
    assert data["jobs"]["recent"][0]["project_id"] is None
    assert data["pipeline"]["failed_count"] == 2
    assert api.workspace_context()["selection"]["selection_status"] == "ambiguous"
    with pytest.raises(LookupError):
        api._resolve_project_id("project-" + "b" * 32)


def test_damaged_manifest_cannot_send_paths_or_non_scalar_states_to_recent(tmp_path):
    real = _job(tmp_path / "valid", "slab-b", "RUNNING")
    broken = _job(tmp_path / "invalid", "bad", {"text": str(tmp_path)})
    legacy = _job(tmp_path / "legacy", "old", created_at=str(tmp_path / "legacy"))
    project = _project(tmp_path / "b", "b", {"clean_slab": real},
                       launch={"resources": {"profile": str(tmp_path)}})
    _install([project], [real, broken, legacy])
    api = _api()
    data = api.dashboard_snapshot()
    assert data["jobs"]["error"] and data["jobs"]["counts"]["running"] == 1
    assert data["jobs"]["stale"] == 0
    assert tmp_path.name not in json.dumps(data, allow_nan=False)
    assert api.clean_stale()["removed"] == 0
    assert ledger.list_dirs() == [real, broken, legacy]


def test_job_list_survives_yaml_dates_and_non_finite_optional_fields(tmp_path):
    bad = _job(tmp_path / "invalid", "unknown", "WRONG")
    job = _job(tmp_path / "valid", "valid")
    Path(job, "job.yaml").write_text(
        "state: DONE\njob_id: valid\njob_uuid: []\ncluster: 2025-01-01\n"
        "results: {energy_e0_eV: .nan, live: {ionic_steps: [1], fmax: .inf}}\n",
        encoding="utf-8")
    _install([], [bad, job])
    api = _api()
    result = api.list_jobs()
    assert result["status"] == "degraded" and result["excluded_count"] == 1
    row, = result["jobs"]
    assert row["id"] == "valid" and row["cluster"] == ""
    assert row["energy"] is row["steps"] is row["fmax"] is None
    assert api.dashboard_snapshot()["jobs"]["total"] == 1
    json.dumps(result, allow_nan=False)


def test_moved_project_uses_the_actual_root_for_relative_species_mapping(tmp_path, monkeypatch):
    folder = tmp_path / "moved"
    config = _job(folder / "config", "config")
    slab = _job(folder / "slab", "slab")
    project = _project(folder, "a", {"clean_slab": "slab", "configs": ["config"]},
                       config_species={"config": "Li2S8"}, root=str(tmp_path / "old"))
    _install([project], [config, slab])
    seen = []
    original = adsorption.delta_e_rows

    def observe(view):
        summary = original(view)
        seen.append(summary["rows"][0]["species"])
        return summary

    monkeypatch.setattr(adsorption, "delta_e_rows", observe)
    api = _api()
    assert api.dashboard_snapshot()["pipeline"]["status"] == "ready"
    assert seen == ["Li2S8"]
    assert adsorption.load_project(project)["root"] == str(tmp_path / "old")


def test_only_absolute_project_members_can_trigger_automatic_report(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    slab = _job(first / "slab", "slab")
    other = _job(second / "slab", "other", "RUNNING")
    path = _project(second, "b", {"clean_slab": "slab"}, root=str(second),
                    autopilot_managed=True)
    _install([path], [slab, other])
    monkeypatch.chdir(first)
    api = _api()
    calls = []
    api._adsorption = SimpleNamespace(
        list_projects=lambda: [path], load_project=adsorption.load_project,
        delta_e_rows=lambda *_: calls.append("analysis") or {})
    api._report_marker_current = lambda *_: True
    api._report_marker_science_state = lambda *_: {"kind": "final"}
    errors = []
    api._tick_reports([], errors)
    assert calls == [] and len(errors) == 1
    assert tmp_path.name not in errors[0]
