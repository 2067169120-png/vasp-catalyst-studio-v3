"""Offline project launch races and recovery at the public browser boundary."""
from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from vcstudio.cluster import batch_ops, job_journal, submitter
from vcstudio.cluster.profiles import ClusterProfile
from vcstudio.gui_web.api import Api
from vcstudio.project import project_registry
from vcstudio.shared import manifest


class Project:
    def __init__(self, root, *names):
        self.path = str(root / "project.yaml")
        self.jobs = [str(root / name) for name in names]
        self.data = {
            "root": str(root), "project_uuid": "a" * 32,
            "members": {"clean_slab": self.jobs[0], "configs": self.jobs[1:]},
        }
        self.project_id = Api._workspace_project_id(self.path, self.data)
        self.saves = []
        self.settings = []
        for directory in self.jobs:
            job = Path(directory)
            job.mkdir()
            (job / "test.gjf").write_text("#P HF/STO-3G SP\n\njob\n\n0 1\nH 0 0 0\n\n", encoding="utf-8")
            manifest.save_manifest(job, manifest.new_manifest(
                job_id=job.name, system="test", task_type="quick", calc_type="",
                inputs={"engine": "gaussian", "files": ["test.gjf"]}))

    def list_projects(self):
        return [self.path]

    def load_project(self, path):
        assert path == self.path
        return copy.deepcopy(self.data)

    def save_project(self, root, data):
        assert Path(root) == Path(self.path).parent
        self.saves.append(copy.deepcopy(data))
        self.data = copy.deepcopy(data)

    def load_all(self):
        return [(d, manifest.load_manifest(d)) for d in self.jobs]

    def api(self, batch=batch_ops):
        profiles = {name: ClusterProfile(
            name=name, hostname=name, auth="key", scheduler="Slurm", remote_root="/test",
            queue="test", ppn=4, vasp_cmd="srun -n {cores} vasp_std",
            engine_commands={"gaussian": "g16 < {input}"}) for name in ("x", "y")}
        return Api(
            profiles_mod=SimpleNamespace(load_profiles=lambda: profiles), batch_ops_mod=batch,
            manifest_mod=manifest, ledger_mod=self, adsorption_mod=self,
            config_mod=SimpleNamespace(set_ui_state=lambda **kw: self.settings.append(kw)))

    def submit(self, api, name="x", key="project-submit-001"):
        return api.submit_project_with_resources(
            self.project_id, name, 4, "01:00:00", idempotency_key=key)


@pytest.fixture
def scheduler(monkeypatch):
    calls = []
    sftp = SimpleNamespace(put=lambda *_: None, file=lambda *_: StringIO(), close=lambda: None)
    client = SimpleNamespace(open_sftp=lambda: sftp, close=lambda: None)
    monkeypatch.setattr(batch_ops, "open_client", lambda *_a, **_kw: (client, None))

    def run(_client, command, **kwargs):
        if "sbatch" not in command:
            return "", ""
        calls.append(command)
        if "/lost--" in command:
            raise EOFError("lost scheduler reply")
        return f"Submitted batch job {100 + len(calls)}\n", ""

    monkeypatch.setattr(submitter, "run_cmd", run)
    return calls


@pytest.mark.parametrize("other_member", [False, True])
def test_unresolved_upload_survives_project_retry(tmp_path, scheduler, other_member):
    p = Project(tmp_path, "lost")
    first = p.submit(p.api())
    assert first["requires_manual_recovery"] and first["recovery_details"][0]["index"] == 0
    assert manifest.load_manifest(p.jobs[0])["state"] == "UPLOADED"
    if other_member:
        extra = Project(tmp_path, "later")
        p.jobs.extend(extra.jobs)
        p.data["members"]["configs"] = extra.jobs
    second = p.submit(p.api(), key="new-project-submit-002")
    assert second["ok"] is False and second["requires_manual_recovery"]
    assert second["recovery_details"] == first["recovery_details"]
    assert second["submitted"] == p.jobs[1:]
    assert len(scheduler) == len(p.jobs)
    assert job_journal._read_submission_recovery(p.jobs[0])["status"] == "unknown_remote_submission"
    assert not p.settings if not other_member else p.data["launch"]["submitted_job_dirs"] == p.jobs[1:]


def test_project_lock_excludes_other_instance_before_remote_call(tmp_path, scheduler):
    p = Project(tmp_path, "a", "b")
    entered, release = threading.Event(), threading.Event()

    def hold_first(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=10)
        return batch_ops.submit_batch(*args, **kwargs)

    first = p.api(SimpleNamespace(submit_batch=hold_first))
    second = p.api()
    with ThreadPoolExecutor(max_workers=1) as pool:
        winner = pool.submit(p.submit, first)
        try:
            assert entered.wait(timeout=10)
            other = p.submit(second, "y", "project-submit-002")
            assert not scheduler and not other["ok"] and other["busy"]
        finally:
            release.set()
        result = winner.result(timeout=10)
    assert result["ok"] and len(scheduler) == 2
    assert p.data["launch"]["submitted_job_dirs"] == p.jobs
    assert p.data["launch"]["resources"]["profile"] == "x"
    rejected = p.submit(second, "y", "project-submit-003")
    assert not rejected["ok"] and not rejected.get("busy") and len(scheduler) == 2


@pytest.mark.parametrize("changed", ["identity", "members", "binding", "save"])
def test_persistence_conflict_keeps_confirmed_receipts(tmp_path, scheduler, changed):
    p = Project(tmp_path, "accepted")
    save = p.save_project

    def fail(*_args):
        raise OSError("disk unavailable")

    def change_after_accept(*args, **kwargs):
        result = batch_ops.submit_batch(*args, **kwargs)
        if changed == "identity":
            p.data["project_uuid"] = "b" * 32
        elif changed == "members":
            p.data["members"]["clean_slab"] = str(tmp_path / "replacement")
        elif changed == "binding":
            p.data["launch"] = {"resources": {"profile": "y"}, "submitted_job_dirs": p.jobs}
        else:
            p.save_project = fail
        return result

    out = p.submit(p.api(SimpleNamespace(submit_batch=change_after_accept)))
    assert not out["ok"] and out["submitted"] == p.jobs
    assert out["results"][0]["ok"] and "101" in out["results"][0]["message"]
    assert out["requires_manual_recovery"] and out["recovery_details"][0]["scheduler_job_id"] == "101"
    assert not p.saves and not p.settings and len(scheduler) == 1
    if changed == "save":
        p.save_project = save
        repaired = p.submit(p.api(), key="project-recover-002")
        assert repaired["ok"] and repaired["submitted"] == [] and len(scheduler) == 1
        assert p.data["launch"]["submitted_job_dirs"] == p.jobs


def test_save_preserves_unrelated_concurrent_project_edits(tmp_path, scheduler):
    p = Project(tmp_path, "a")

    def edit(*args, **kwargs):
        result = batch_ops.submit_batch(*args, **kwargs)
        p.data["name"] = "renamed during submission"
        return result

    result = p.submit(p.api(SimpleNamespace(submit_batch=edit)))
    assert result["ok"] and len(scheduler) == 1
    assert p.data["name"] == "renamed during submission"


def test_independent_projects_share_one_api_without_waiting_for_remote_io(tmp_path, scheduler):
    left_root = tmp_path / "left"
    right_root = tmp_path / "right"
    left_root.mkdir()
    right_root.mkdir()
    left, right = Project(left_root, "a"), Project(right_root, "b")
    right.data["project_uuid"] = "b" * 32
    right.project_id = Api._workspace_project_id(right.path, right.data)
    registry = tmp_path / "projects.json"

    def save(root, data):
        return project_registry.save_project(Path(root), data, registry=registry)

    for project in (left, right):
        save(project.data["root"], project.data)
    entered, release = threading.Event(), threading.Event()

    def hold_left(profile, pw, dirs, *args, **kwargs):
        if dirs == left.jobs:
            entered.set()
            assert release.wait(timeout=15)
        return batch_ops.submit_batch(profile, pw, dirs, *args, **kwargs)

    api = left.api(SimpleNamespace(submit_batch=hold_left))
    api._adsorption = SimpleNamespace(
        list_projects=lambda: [left.path, right.path],
        load_project=lambda path: project_registry.load_project(Path(path)), save_project=save)
    api._ledger = SimpleNamespace(load_all=lambda: left.load_all() + right.load_all())
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(left.submit, api)
        try:
            assert entered.wait(timeout=10)
            busy = pool.submit(left.submit, api, "y", "other-request-001").result(timeout=5)
            assert not busy["ok"] and busy["busy"]
            independent = pool.submit(right.submit, api, "y", "other-request-002").result(timeout=5)
            assert independent["ok"] and independent["automation_enabled"]
        finally:
            release.set()
        assert pending.result(timeout=10)["ok"]
    assert len(scheduler) == 2
    for project in (left, right):
        stored = project_registry.load_project(Path(project.path))
        assert stored["launch"]["submitted_job_dirs"] == project.jobs
        assert stored["autopilot_managed"] and not stored["launch"].get("automation_pending")


def test_automation_requires_a_confirmed_write_and_empty_project_fails(tmp_path, scheduler):
    p = Project(tmp_path, "one")
    first = p.submit(p.api())
    assert first["ok"] and first["automation_enabled"] and first["submitted"] == p.jobs
    assert p.data["autopilot_managed"] and p.settings
    retry = p.submit(p.api(), key="project-check-002")
    assert retry["ok"] and not retry.get("automation_enabled") and not retry["submitted"]
    p.data["members"] = {"configs": []}
    empty = p.submit(p.api(), key="project-check-003")
    assert not empty["ok"] and not empty.get("automation_enabled") and len(scheduler) == 1


@pytest.mark.parametrize("failure", ["switch", "password", "whitelist"])
def test_automation_failure_keeps_receipt_and_supports_local_repair(tmp_path, scheduler, failure):
    p = Project(tmp_path, "one")
    api = p.api()

    def fail(**_kwargs):
        raise OSError("setting failed")

    if failure == "switch":
        api._config.set_ui_state = fail
    elif failure == "password":
        api._profiles.load_profiles()["x"].auth = "password"
        api._secrets = SimpleNamespace(get_password=lambda _: "fake", set_password=lambda *_: False)
    else:
        api._adsorption.save_project = lambda *_: False
    result = p.submit(api)
    assert not result["ok"] and not result.get("automation_enabled")
    assert result.get("requires_manual_recovery") and result["submitted"] == p.jobs
    assert result["recovery_details"][0]["scheduler_job_id"] == "101"
    if failure == "whitelist":
        del p.save_project
    repaired = p.submit(p.api(), key="project-check-002")
    assert repaired["ok"] and repaired["automation_enabled"] and not repaired["submitted"]
    assert len(scheduler) == 1


def test_project_preserves_original_receipt_if_member_replaced_before_write(tmp_path, scheduler):
    p = Project(tmp_path, "accepted")

    def change_after_accept(*args, **kwargs):
        response = batch_ops.submit_batch(*args, **kwargs)
        directory = p.jobs[0]
        with submitter.job_operation(directory):
            current = manifest.load_manifest(directory)
            current["scheduler_job_id"] = "999"
            current["attempts"].append({"job_id": "999", "attempt_token": "replacement"})
            manifest.save_manifest(directory, current)
        return response

    result = p.submit(p.api(SimpleNamespace(submit_batch=change_after_accept)))
    assert not result["ok"] and result["requires_manual_recovery"]
    assert result["submitted"] == p.jobs and "101" in result["results"][0]["message"]
    assert result["recovery_details"][0]["scheduler_job_id"] == "101"
    assert not p.saves and not p.settings and len(scheduler) == 1


def test_project_partial_accept_and_lost_receipt_preserve_original_indices(tmp_path, scheduler):
    p = Project(tmp_path, "done", "accepted", "lost")
    done = manifest.load_manifest(p.jobs[0])
    done["state"] = "DONE"
    manifest.save_manifest(p.jobs[0], done)
    p.save_project = lambda *_: False
    result = p.submit(p.api())
    assert not result["ok"] and not result["automation_enabled"] and result["requires_manual_recovery"]
    assert result["submitted"] == p.jobs[1:2] and "101" in result["results"][0]["message"]
    assert [(entry["index"], entry["recovery_status"], entry["scheduler_job_id"])
            for entry in result["recovery_details"]] == [
        (1, "management_pending", "101"), (2, "unknown_remote_submission", "")]
    del p.save_project
    retry = p.submit(p.api(), key="project-retry-002")
    assert not retry["ok"] and not retry["automation_enabled"] and not retry["submitted"]
    assert retry["recovery_details"] == result["recovery_details"][1:] and len(scheduler) == 2
    assert p.data["launch"]["submitted_job_dirs"] == p.jobs[1:2]


def test_project_confirmed_replay_is_not_a_new_submission(tmp_path, scheduler):
    p = Project(tmp_path, "accepted")

    def committed_concurrently(*args, **kwargs):
        batch_ops.submit_batch(*args, **kwargs)
        return batch_ops.submit_batch(*args, **kwargs)

    result = p.submit(p.api(SimpleNamespace(submit_batch=committed_concurrently)))
    assert result["ok"] and result["submitted"] == [] and result["automation_enabled"]
    assert result["results"] == [] and result["skipped"][0]["replayed"]
    assert "101" in result["skipped"][0]["reason"] and len(scheduler) == 1
    assert p.data["launch"]["submitted_job_dirs"] == p.jobs
