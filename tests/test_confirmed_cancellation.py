"""Confirmed Web cancellation selections must survive races without retargeting."""
from __future__ import annotations

import hashlib
from functools import wraps
from types import SimpleNamespace

import pytest

from vcstudio.cluster import batch_ops, submitter
from vcstudio.cluster.execution_plan import public_attempt_id
from vcstudio.gui_web.api import Api
from vcstudio.shared import manifest


PROFILE = SimpleNamespace(name="x", scheduler="Slurm", auth="key")
KEY = "confirmed-cancel-operation"


def _api(batch=batch_ops):
    return Api(batch_ops_mod=batch, profiles_mod=SimpleNamespace(load_profiles=lambda: {"x": PROFILE}))


def _launch(job, job_id, token="private-original-token", state="RUNNING"):
    with submitter.job_operation(job):
        data = manifest.load_manifest(job) or manifest.new_manifest(
            job_id="local", system="example", task_type="relax", calc_type="", inputs={})
        data.update(cluster="x", cluster_binding=submitter.profile_binding(PROFILE),
                    scheduler_job_id=job_id, state=state, remote_dir="/work/test")
        data["attempts"].append({"job_id": job_id, "attempt_token": token})
        manifest.save_manifest(job, data)
    return {"dir": str(job), "job_id": job_id, "attempt_id": public_attempt_id(data)}


@pytest.fixture
def commands(monkeypatch):
    calls = []

    def connect(*args, **kw):
        calls.append("connect")
        return SimpleNamespace(close=lambda: None), None

    monkeypatch.setattr(batch_ops, "open_client", connect)
    monkeypatch.setattr(submitter, "run_cmd", lambda _, cmd, **kw: calls.append(cmd) or ("", ""))
    return calls


def test_confirmed_cancel_accepts_only_public_id_and_invalidates_cached_older_generation(
        tmp_path, commands):
    api = _api()
    old = _launch(tmp_path, "41")
    assert old["attempt_id"] == hashlib.sha256(b"private-original-token").hexdigest()
    first = api.jobs_cancel_batch([old], "x", None, False, KEY)
    assert first["ok"] and first["cancelled"] == ["41"]
    assert "private-original-token" not in str(first)
    new = _launch(tmp_path, "41", "new-token")
    for target in (old, new):
        result = api.jobs_cancel_batch([target], "x", None, False, KEY)
        assert not result["ok"] and not result.get("cancelled")
    assert len(commands) == 2 and manifest.load_manifest(tmp_path)["state"] == "RUNNING"
    assert api.jobs_cancel_batch([new], "x", None, False, KEY + "-new")["cancelled"] == ["41"]


@pytest.mark.parametrize("state", ["FAILED", "DONE", "CREATED", "UNCONVERGED", "UPLOADED"])
def test_cancel_nonactive_generation_never_calls_scheduler(tmp_path, commands, state):
    target = _launch(tmp_path, "41", state=state)
    result = _api().jobs_cancel_batch([target], "x", None, False, KEY)
    assert not result["ok"] and not result.get("cancelled") and commands == []
    with pytest.raises((ValueError, RuntimeError)):
        submitter.cancel_job(None, PROFILE, tmp_path, idempotency_key=KEY)
    assert commands == []


def test_invalid_or_mixed_confirmations_are_rejected_as_a_whole(tmp_path, commands):
    target = _launch(tmp_path, "41")
    path = target["dir"]
    alias = str(tmp_path / "unused" / "..")
    invalid = [
        [path, target], [target, path], [path, alias], [target, dict(target, dir=alias)],
        [dict(target, job_id="42")], [dict(target, attempt_id="a" * 64)],
        [dict(target, job_id="")], [dict(target, attempt_id="private-original-token")],
        [dict(target, attempt_id=None)], [dict(target, dir=" ")], [dict(target, extra=True)],
    ]
    for field in target:
        invalid.append([{k: v for k, v in target.items() if k != field}])
    for selection in invalid:
        result = _api().jobs_cancel_batch(selection, "x", None)
        assert not result["ok"] and result.get("error") and not result.get("cancelled")
        assert commands == []


@pytest.mark.parametrize("level", ["batch", "job"])
def test_bound_cancel_does_not_downgrade_to_an_old_adapter(tmp_path, monkeypatch, commands, level):
    target = _launch(tmp_path, "41")

    def legacy(*args, **kwargs):
        pytest.fail("an adapter without explicit generation checks must not run")

    monkeypatch.setattr(batch_ops if level == "batch" else submitter,
                        "cancel_batch" if level == "batch" else "cancel_job", legacy)
    result = _api().jobs_cancel_batch([target], "x", None, False, KEY)
    assert not result["ok"] and result.get("error") and commands == []


@pytest.mark.parametrize("typed", [True, False])
def test_cancel_rechecks_the_same_job_number_under_the_lock(tmp_path, monkeypatch, commands, typed):
    target = _launch(tmp_path, "41")
    original = submitter.cancel_job

    @wraps(original)
    def swap(*args, **kwargs):
        _launch(tmp_path, "41", "replacement")
        return original(*args, **kwargs)

    monkeypatch.setattr(submitter, "cancel_job", swap)
    result = _api().jobs_cancel_batch([target if typed else str(tmp_path)], "x", None, False, KEY)
    assert not result["cancelled"] and result["failed"][0]["job_id"] == "41"
    assert "代次" in result["failed"][0]["reason"] and commands == ["connect"]
    assert manifest.load_manifest(tmp_path)["state"] == "RUNNING"


@pytest.mark.parametrize("typed", [True, False])
def test_real_continuation_during_first_cancel_never_cancels_the_replacement(
        tmp_path, commands, monkeypatch, typed):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    targets = [_launch(first, "101"), _launch(second, "202")]
    (second / "INCAR").write_text("ENCUT = 400\n", encoding="utf-8")

    def run(_client, command, **kwargs):
        if command.startswith("cat "):
            return "C test\n1.0\n10 0 0\n0 10 0\n0 0 10\nC\n1\nCartesian\n0 0 0\n", ""
        if "stat -c" in command:
            return "OUTCAR 10 1000\nOSZICAR 10 1000\n", ""
        if "sbatch" in command:
            commands.append("submitted 303")
            return "Submitted batch job 303\n", ""
        commands.append(command)
        if "scancel 101" in command:
            with submitter.job_operation(second):
                data = manifest.load_manifest(second)
                data["inputs"]["sha256"] = {"INCAR": manifest.sha256_file(second / "INCAR")}
                manifest.set_state(data, "UNCONVERGED", note="simulated terminal state")
                data["results"] = {"diagnosis": {"restartable": True}}
                manifest.save_manifest(second, data)
            submitter.continue_from_contcar(None, PROFILE, second, idempotency_key="continuation-303")
        return "", ""

    monkeypatch.setattr(submitter, "run_cmd", run)
    selection = targets if typed else [item["dir"] for item in targets]
    result = _api().jobs_cancel_batch(selection, "x", None, False, KEY)
    assert result["cancelled"] == ["101"] and result["failed"][0]["job_id"] == "202"
    assert "submitted 303" in commands and not any("scancel 303" in cmd for cmd in commands)
    current = manifest.load_manifest(second)
    assert current["scheduler_job_id"] == "303" and current["state"] == "SUBMITTED"
    assert public_attempt_id(current) != targets[1]["attempt_id"]


def test_bound_cancel_does_not_accept_a_receipt_for_another_attempt(tmp_path, commands, monkeypatch):
    target = _launch(tmp_path, "41")

    def stale(_client, _profile, _path, *, expected_job_id, expected_attempt_id, **kwargs):
        assert expected_attempt_id == target["attempt_id"]
        return {"scheduler_job_id": expected_job_id, "_cancelled_job_id": expected_job_id,
                "attempts": [{"job_id": "41", "attempt_token": "unrelated-earlier-generation"}]}

    monkeypatch.setattr(submitter, "cancel_job", stale)
    result = _api().jobs_cancel_batch([target], "x", None, False, KEY)
    assert not result["ok"] and result["requires_manual_recovery"] and not result["cancelled"]
    assert result["recovery_details"][0]["scheduler_job_id"] == "41"
    assert commands == ["connect"]


def test_legacy_web_retry_cannot_replay_a_success_for_a_later_launch(tmp_path, commands):
    api = _api()
    _launch(tmp_path, "41")
    assert api.jobs_cancel_batch([str(tmp_path)], "x", None, False, KEY)["cancelled"] == ["41"]
    _launch(tmp_path, "41", "new-generation")
    result = api.jobs_cancel_batch([str(tmp_path)], "x", None, False, KEY)
    assert not result["ok"] and not result.get("cancelled") and len(commands) == 2


@pytest.mark.parametrize("typed", [True, False])
def test_same_scheduler_id_in_two_directories_cannot_cancel_twice(tmp_path, commands, typed):
    jobs = [tmp_path / name for name in ("a", "b")]
    for job in jobs:
        job.mkdir()
    targets = [_launch(job, "11", token=job.name) for job in jobs]
    selection = targets if typed else [t["dir"] for t in targets]
    result = _api().jobs_cancel_batch(selection, "x", None, False, KEY)
    assert not result["ok"] and not result["cancelled"] and not commands
