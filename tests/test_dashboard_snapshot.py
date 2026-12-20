"""首页只传聚合和最近活动，一次请求内共用台账与项目身份。"""
from __future__ import annotations

import json
from collections import Counter
from types import SimpleNamespace

from vcstudio.gui_web.api import Api


def _workspace(tmp_path):
    calls = Counter()
    entries = [
        (str(tmp_path / f"job-{index:03d}"), {
            "state": state, "job_id": f"job-{index}",
            "state_history": [{"at": f"2026-09-{index + 1:02d}"}],
            "results": {"energy_e0_eV": -500},
        })
        for index, state in enumerate([
            "RUNNING", "QUEUED", "UPLOADED", "SUBMITTED", "DONE",
            "FAILED", "UNCONVERGED", "NEEDS_HUMAN", "CREATED",
        ])
    ]
    entries.append((str(tmp_path / "gone"), None))
    project = {
        "project_uuid": "9" * 32, "name": "test-project",
        "members": {"configs": [directory for directory, _ in entries[:-1]]},
    }

    def access(key, value):
        def read(*_args):
            calls[key] += 1
            return value
        return read

    api = Api(
        ledger_mod=SimpleNamespace(load_all=access("ledger", entries)),
        adsorption_mod=SimpleNamespace(
            list_projects=access("registry", [str(tmp_path / "project.yaml")]),
            load_project=access("project", project),
            delta_e_rows=access("analysis", {}),
        ),
        manifest_mod=SimpleNamespace(load_manifest=access("manifest", None)),
    )
    # 科学资格由独立合同验证。这里只验证读盘次数、管线状态和浏览器投影。
    api._canonical_report_status = lambda *_: {
        "artifact_status": "missing", "scientific_status": "diagnostic",
    }
    api._blocked_report_marker_current = lambda *_: False
    return api, calls, entries


def test_snapshot_reads_each_registry_once_and_never_reuses_it_across_requests(tmp_path):
    api, calls, entries = _workspace(tmp_path)
    data = api.dashboard_snapshot()
    assert data["projects"] == {"total": 1, "error": None}
    assert data["pipeline"]["status"] == "ready"
    assert data["pipeline"]["projects"][0]["done"] == 1
    assert data["pipeline"]["projects"][0]["total"] == 9
    assert calls == {"ledger": 1, "registry": 1, "project": 1, "analysis": 1}
    jobs = data["jobs"]
    assert jobs["counts"] == {"running": 1, "queued": 3, "done": 1, "need": 3}
    assert jobs["total"] == 9 and jobs["stale"] == 1
    assert [item["name"] for item in jobs["recent"]] == [
        f"job-{index:03d}" for index in range(8, 2, -1)
    ]
    assert all(item["project"] == "test-project" for item in jobs["recent"])
    assert all(set(item) == {"name", "state", "project", "project_id", "updated", "id"}
               for item in jobs["recent"])
    assert all(item["project_id"] == "project-" + "9" * 32 for item in jobs["recent"])
    assert jobs["recent"][0]["id"] == "job-8"
    assert tmp_path.name not in json.dumps(data)
    assert "energy_e0_eV" not in json.dumps(data)

    entries[0][1]["state"] = "DONE"
    assert api.dashboard_snapshot()["jobs"]["counts"]["done"] == 2
    assert calls["registry"] == calls["ledger"] == 2


def test_dashboard_no_click_target_for_duplicate_job_ids(tmp_path):
    api, _, entries = _workspace(tmp_path)
    # 冲突作业可以在最近六条之外；仍必须禁用精确定位。
    entries[0][1]['job_id'] = entries[-2][1]['job_id']
    recent = api.dashboard_snapshot()['jobs']['recent']
    assert recent[0]['id'] is None
    assert all(row['id'] for row in recent[1:])


def test_unavailable_registry_keeps_job_counts_without_leaking_details(tmp_path):
    api, calls, _ = _workspace(tmp_path)

    def broken():
        calls["registry"] += 1
        raise RuntimeError(str(tmp_path))

    api._adsorption.list_projects = broken
    data = api.dashboard_snapshot()
    assert calls["registry"] == 1
    assert data["projects"]["total"] is None
    assert data["projects"]["error"]
    assert data["pipeline"]["status"] == "unavailable"
    assert data["jobs"]["total"] == 9
    assert all(row["project"] is row["project_id"] is None for row in data["jobs"]["recent"])
    assert tmp_path.name not in json.dumps(data)


def test_failed_ledger_is_unknown_not_zero_and_projects_remain_readable(tmp_path):
    api, calls, _ = _workspace(tmp_path)

    def broken():
        raise OSError(str(tmp_path))

    api._ledger.load_all = broken
    data = api.dashboard_snapshot()
    assert data["jobs"]["error"] and data["jobs"]["counts"] is None
    assert data["jobs"]["total"] is None and data["jobs"]["stale"] is None
    assert data["projects"]["total"] == 1
    assert data["pipeline"]["status"] == "ready"
    assert calls["manifest"] == 9
    assert tmp_path.name not in json.dumps(data)


def test_project_overview_shares_one_registry_and_member_read_per_refresh(tmp_path):
    api, calls, entries = _workspace(tmp_path)
    members = dict(entries)

    def load(directory):
        calls["manifest"] += 1
        return members[directory]

    api._manifest.load_manifest = load
    for done in (1, 2):
        snapshot = api.proj_overview()
        assert snapshot["listing"]["status"] == "ready"
        assert snapshot["listing"]["projects"][0]["n_done"] == done
        assert snapshot["pipeline"]["projects"][0]["done"] == done
        assert calls == {"registry": 1, "project": 1, "manifest": 9, "analysis": 1}
        assert tmp_path.name not in json.dumps(snapshot)
        calls.clear()
        entries[0][1]["state"] = "DONE"
    api._adsorption.list_projects = lambda: (_ for _ in ()).throw(OSError(str(tmp_path)))
    snapshot = api.proj_overview()
    assert snapshot["listing"]["status"] == snapshot["pipeline"]["status"] == "unavailable"
    assert tmp_path.name not in json.dumps(snapshot)


def test_job_role_projection_does_not_reopen_each_members_manifest(tmp_path):
    api, calls, _ = _workspace(tmp_path)
    assert len(api.list_jobs()["jobs"]) == 9
    assert calls["manifest"] == 0


def test_reused_reference_has_one_ledger_row_and_one_role_per_project(tmp_path):
    api, calls, entries = _workspace(tmp_path)
    shared = entries[0][0]
    records = {
        "library": {"project_uuid": "a" * 32, "name": "Pt",
                    "members": {"molecules": [shared]}},
        "slab": {"project_uuid": "b" * 32, "name": "Pt",
                 "members": {"gas_ref": shared}, "species_ref_jobs": {"H": shared}},
    }
    api._adsorption.list_projects = lambda: list(records)
    api._adsorption.load_project = records.__getitem__
    rows = api.list_jobs()["jobs"]
    assert len(rows) == 9 and calls["manifest"] == 0
    assert rows[0]["project_id"] == "project-" + "b" * 32
    assert rows[0]["memberships"] == [
        {"project_id": "project-" + "a" * 32, "project": "Pt", "role": "molecule"},
        {"project_id": "project-" + "b" * 32, "project": "Pt", "role": "gas"},
    ]
    assert "memberships" not in rows[1]
    assert api.dashboard_snapshot()["jobs"]["total"] == 9


def test_malformed_optional_job_fields_cannot_hide_siblings(tmp_path):
    api, _, entries = _workspace(tmp_path)
    entries[-2][1].update(state_history=["bad"], results={"diagnosis": "unknown", "live": []})
    rows = api.list_jobs()
    assert not rows.get("error")
    assert len(rows["jobs"]) == 9
    assert rows["jobs"][-1]["updated"] == ""
    assert api.dashboard_snapshot()["jobs"]["total"] == 9


def test_list_jobs_attempt_id_uses_only_current_ledger_row(tmp_path, monkeypatch):
    from vcstudio.cluster import execution_plan

    api, calls, entries = _workspace(tmp_path)
    first, second = (entries[i][1] for i in (0, 1))
    first.update(scheduler_job_id="123", attempts=[{
        "job_id": "123", "attempt_token": str(tmp_path / "private-token")}])
    second.update(scheduler_job_id="456")
    expected = execution_plan.public_attempt_id(first)
    assert expected and str(tmp_path) not in expected
    original = execution_plan.public_attempt_id
    seen = []

    def attempt(manifest):
        seen.append(manifest)
        if manifest is second:
            raise ValueError(str(tmp_path))
        return original(manifest)

    monkeypatch.setattr(execution_plan, "public_attempt_id", attempt)
    rows = api.list_jobs()["jobs"]
    assert [row["attempt_id"] for row in rows] == [expected] + [""] * 8
    assert seen == [first, second]
    assert calls["manifest"] == 0 and calls["ledger"] == 1
    first["attempts"][0]["attempt_token"] = "replacement"
    assert api.list_jobs()["jobs"][0]["attempt_id"] != expected


def test_dashboard_usage_and_campaigns_reuse_the_request_and_exclude_paths(tmp_path):
    api, calls, _ = _workspace(tmp_path)

    def campaigns():
        calls['campaigns'] += 1
        return {'ok': True, 'available': True, 'campaigns': [{
            'name': 'demo', 'dir': str(tmp_path), 'n_tasks': 2, 'states': {'completed': 1},
            'budget': {'estimated': 30, 'cap': 40},
        }]}

    api.campaign_list = campaigns
    snapshot = api.dashboard_snapshot()
    assert calls['ledger'] == calls['campaigns'] == 1
    assert snapshot['overview']['campaign_estimated_spent'] == 15
    assert snapshot['overview']['remaining_core_hours'] == 25
    assert snapshot['overview']['jobs_30d'] is None
    assert 'dir' not in snapshot['campaigns']['campaigns'][0]
    assert tmp_path.name not in json.dumps(snapshot)
    assert api.usage_stats('invalid')['ok'] is False
    assert api.usage_stats(-1)['ok'] is False


def test_legacy_rows_with_invalid_shape_are_not_stale_and_do_not_hide_valid_rows(tmp_path):
    api, _, entries = _workspace(tmp_path)
    entries.extend([None, (), (None, {}), (str(tmp_path / "bad"), ["broken"])])
    data = api.dashboard_snapshot()
    assert data["jobs"]["total"] == 9 and data["jobs"]["stale"] == 1
    assert data["jobs"]["error"] and data["overview"]["error"]
    assert len(api.list_jobs()["jobs"]) == 9
    assert tmp_path.name not in json.dumps(data)
