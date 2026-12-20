"""作业互斥、恢复日志和运行计划均可独立加载。"""
from __future__ import annotations

import gc
import hashlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from vcstudio.cluster import job_journal, submitter
from vcstudio.shared import manifest


PROFILE = SimpleNamespace(name="test", scheduler="Slurm")
KEY = "operation-boundary-001"


@pytest.fixture
def job(tmp_path):
    (tmp_path / "INCAR").write_text("ENCUT = 400\n", encoding="utf-8")
    digest = manifest.sha256_file(tmp_path / "INCAR")
    data = manifest.new_manifest(
        job_id="local", system="test", task_type="relax", calc_type="",
        inputs={"sha256": {"INCAR": digest}})
    data.update(cluster=PROFILE.name, cluster_binding=submitter.profile_binding(PROFILE),
                remote_dir="/work/test", scheduler_job_id="42", state="RUNNING",
                attempts=[{"n": 1, "job_id": "42", "attempt_token": "original",
                           "incar_sha256": digest, "idempotency_key": "initial-submit-001"}])
    manifest.save_manifest(tmp_path, data)
    return tmp_path


def test_project_read_path_does_not_load_the_remote_submitter():
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; from vcstudio.cluster.execution_plan import current_attempt_token; "
         "assert len(current_attempt_token({})) == 64; "
         "assert 'vcstudio.cluster.submitter' not in sys.modules; "
         "assert 'paramiko' not in sys.modules"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_active_job_lock_is_shared_then_released_without_path_cache_growth(tmp_path):
    from vcstudio.cluster import job_operations

    def try_mutation(path):
        with submitter.job_operation(path, "test"):
            return True

    assert submitter.JobOperationBusy is job_operations.JobOperationBusy
    with ThreadPoolExecutor(max_workers=1) as pool:
        with job_operations.job_operation(tmp_path):
            with pytest.raises(submitter.JobOperationBusy):
                pool.submit(try_mutation, tmp_path / ".").result(timeout=10)
            assert pool.submit(try_mutation, tmp_path / "vcstudio_cfg").result(timeout=10)
        assert pool.submit(try_mutation, tmp_path).result(timeout=10)
    gc.collect()
    assert job_operations._canonical_job_dir(tmp_path) not in job_operations._JOB_LOCKS


def test_legacy_imports_share_the_same_journal_and_plan_functions():
    from vcstudio.cluster import execution_plan

    assert submitter.current_attempt_token is execution_plan.current_attempt_token
    assert submitter.assert_profile_binding is execution_plan.assert_profile_binding
    assert submitter.replay_repair_continuation_locked is job_journal.replay_repair_continuation_locked
    assert submitter.UnknownRemoteSubmission is job_journal.UnknownRemoteSubmission


def test_project_lock_is_nonblocking_across_processes_and_distinct_from_member_lock(tmp_path):
    from vcstudio.cluster.job_operations import JobOperationBusy, job_operation, project_submission_operation

    script = """
import sys
from vcstudio.cluster.job_operations import JobOperationBusy, project_submission_operation
try:
    with project_submission_operation(sys.argv[1]):
        print('acquired')
except JobOperationBusy:
    print('busy')
"""

    def in_child():
        result = subprocess.run(
            [sys.executable, "-B", "-c", script, str(tmp_path / "child" / "..")],
            timeout=15, capture_output=True, text=True, check=True)
        return result.stdout.strip()

    other = tmp_path / "other"
    other.mkdir()
    with project_submission_operation(tmp_path):
        with pytest.raises(JobOperationBusy):
            with project_submission_operation(tmp_path):
                pytest.fail("a nested project submission must fail promptly")
        with project_submission_operation(other), job_operation(tmp_path):
            assert in_child() == "busy"
    assert in_child() == "acquired"


def test_public_attempt_id_always_hashes_the_private_token_and_fails_closed(job, monkeypatch):
    from vcstudio.cluster import execution_plan

    data = manifest.load_manifest(job)
    assert execution_plan.public_attempt_id(data) == hashlib.sha256(b"original").hexdigest()
    assert execution_plan.public_attempt_id({}) == execution_plan.public_attempt_id(None) == ""
    del data["attempts"][0]["attempt_token"]
    token = execution_plan.current_attempt_token(data)
    assert execution_plan.public_attempt_id(data) == hashlib.sha256(token.encode("utf-8")).hexdigest()

    def broken(_manifest):
        raise ValueError("invalid attempt")

    monkeypatch.setattr(execution_plan, "current_attempt_token", broken)
    assert execution_plan.public_attempt_id(data) == ""


@pytest.mark.parametrize("status", [-1, 1])
def test_cancel_distinguishes_lost_exit_status_from_known_failure(job, status):
    calls = []
    stream = SimpleNamespace(read=lambda: b"", channel=SimpleNamespace(recv_exit_status=lambda: status))
    client = SimpleNamespace(exec_command=lambda cmd, **kw: calls.append(cmd) or (None, stream, stream))
    if status == -1:
        with pytest.raises(submitter.UnknownRemoteJobOperation) as lost:
            submitter.cancel_job(client, PROFILE, job, idempotency_key=KEY)
        assert lost.value.scheduler_job_id == "42"
        for key in (KEY, "different-key-002"):
            with pytest.raises(submitter.UnknownRemoteJobOperation):
                submitter.cancel_job(client, PROFILE, job, idempotency_key=key)
    else:
        with pytest.raises(RuntimeError, match="退出码 1"):
            submitter.cancel_job(client, PROFILE, job, idempotency_key=KEY)
        with pytest.raises(submitter.ReplayedJobOperationFailure):
            submitter.cancel_job(client, PROFILE, job, idempotency_key=KEY)
    assert len(calls) == 1
    assert manifest.load_manifest(job)["state"] == "RUNNING"


def test_cancel_reconciles_interrupted_final_write_only_for_original_generation(job, monkeypatch):
    calls = []
    update = submitter._update_job_action

    def interrupted(path, record, status, **kwargs):
        if status == "succeeded":
            raise OSError("interrupted after manifest replacement")
        update(path, record, status, **kwargs)

    monkeypatch.setattr(submitter, "_update_job_action", interrupted)
    monkeypatch.setattr(submitter, "run_cmd", lambda _, cmd, **kw: calls.append(cmd) or ("", ""))
    submitter.cancel_job(None, PROFILE, job, idempotency_key=KEY)
    assert job_journal._read_job_action_journal(job)["operations"][-1]["status"] == "remote_accepted"
    assert submitter.cancel_job(None, PROFILE, job, idempotency_key=KEY)["_cancel_replayed"]
    assert job_journal._read_job_action_journal(job)["operations"][-1]["status"] == "succeeded"

    data = manifest.load_manifest(job)
    data["attempts"].append({"n": 3, "job_id": "42", "attempt_token": "new-generation"})
    data["state"] = "RUNNING"
    manifest.save_manifest(job, data)
    with pytest.raises(submitter.UnknownRemoteJobOperation, match="代次"):
        submitter.cancel_job(None, PROFILE, job, idempotency_key=KEY)
    assert len(calls) == 1


def test_submit_key_cannot_be_reused_to_cancel_after_restart(job, monkeypatch):
    monkeypatch.setattr(submitter, "run_cmd", lambda *_a, **_kw: pytest.fail("cancel issued"))
    with pytest.raises(ValueError, match="不同的远端动作"):
        submitter.cancel_job(None, PROFILE, job, idempotency_key="initial-submit-001")


@pytest.mark.parametrize("retry_key", [None, "fresh-cancel-request"])
def test_cancel_after_interrupted_commit_never_repeats_for_a_new_key(job, monkeypatch, retry_key):
    commands = []
    update = submitter._update_job_action

    def interrupted(path, record, status, **kwargs):
        if status == "succeeded":
            raise OSError("interrupted after job.yaml was committed")
        update(path, record, status, **kwargs)

    monkeypatch.setattr(submitter, "run_cmd", lambda _, cmd, **kw: commands.append(cmd) or ("", ""))
    with monkeypatch.context() as interruption:
        interruption.setattr(submitter, "_update_job_action", interrupted)
        submitter.cancel_job(None, PROFILE, job, idempotency_key=KEY)
    assert job_journal._read_job_action_journal(job)["operations"][-1]["status"] == "remote_accepted"
    replay = submitter.cancel_job(None, PROFILE, job, idempotency_key=retry_key)
    assert len(commands) == 1 and replay["_cancel_replayed"]
    assert len(manifest.load_manifest(job)["attempts"]) == 2
    assert job_journal._read_job_action_journal(job)["operations"][-1]["status"] == "succeeded"

    # A restored manifest without the bounded journal still proves this cancellation.
    job_journal._write_job_action_journal(job, {"schema": 1, "operations": []})
    assert submitter.cancel_job(None, PROFILE, job)["_cancel_replayed"]
    assert len(commands) == 1
    # A subsequent launch is a distinct generation even if Slurm recycles the id.
    data = manifest.load_manifest(job)
    data.update(state="RUNNING")
    data["attempts"].append({"n": 3, "job_id": "42", "attempt_token": "new-launch"})
    manifest.save_manifest(job, data)
    submitter.cancel_job(None, PROFILE, job, idempotency_key="cancel-next-launch")
    assert len(commands) == 2


def test_completed_cancel_journal_blocks_a_restored_pre_cancel_manifest(job, monkeypatch):
    before = manifest.load_manifest(job)
    commands = []
    monkeypatch.setattr(submitter, "run_cmd", lambda _, cmd, **kw: commands.append(cmd) or ("", ""))
    submitter.cancel_job(None, PROFILE, job, idempotency_key=KEY)
    manifest.save_manifest(job, before)
    with pytest.raises(submitter.UnknownRemoteJobOperation):
        submitter.cancel_job(None, PROFILE, job, idempotency_key="another-cancel-key")
    assert len(commands) == 1


def test_submission_replay_requires_the_original_action_generation_and_endpoint(job):
    def replay(profile, key):
        return submitter.submit_job(None, None, profile, job, idempotency_key=key)

    assert replay(PROFILE, "initial-submit-001")["_submission_replayed"]
    changed = SimpleNamespace(name=PROFILE.name, scheduler=PROFILE.scheduler, hostname="other")
    with pytest.raises(ValueError, match="端点"):
        replay(changed, "initial-submit-001")

    data = manifest.load_manifest(job)
    data["attempts"].append({"n": 2, "job_id": "42", "action": "contcar_restart",
                             "attempt_token": "next", "idempotency_key": KEY})
    manifest.save_manifest(job, data)
    with pytest.raises(ValueError, match="不同的远端动作"):
        replay(PROFILE, KEY)
    with pytest.raises(submitter.UnknownRemoteSubmission):
        replay(PROFILE, "initial-submit-001")


def test_submit_recovery_cannot_clear_a_different_transaction_with_same_id_and_incar(job):
    data = manifest.load_manifest(job)
    digest = data["attempts"][0]["incar_sha256"]
    data["execution_authority"] = {"transaction_id": "original", "scheduler_job_id": "42",
                                   "current_incar_sha256": digest}
    manifest.save_manifest(job, data)
    recovery = {"schema": 1, "transaction_id": "interrupted", "status": "remote_accepted",
                "scheduler_job_id": "42", "incar_sha256": digest, "manifest_job_id": "local",
                "cluster": PROFILE.name, "remote_dir": data["remote_dir"],
                "idempotency_key": "initial-submit-001"}
    job_journal._write_submission_recovery(job, recovery)
    with pytest.raises(submitter.UnknownRemoteSubmission):
        submitter.submit_job(None, None, PROFILE, job, idempotency_key="initial-submit-001")
    assert job_journal._read_submission_recovery(job) == recovery

    data["execution_authority"]["transaction_id"] = "interrupted"
    manifest.save_manifest(job, data)
    with pytest.raises(ValueError):
        submitter.submit_job(None, None, PROFILE, job, idempotency_key="different-key-002")
    replay = submitter.submit_job(None, None, PROFILE, job, idempotency_key="initial-submit-001")
    assert replay["_submission_replayed"] and job_journal._read_submission_recovery(job) is None


@pytest.mark.parametrize("field", ["attempts", "state_history"])
def test_malformed_local_history_cannot_trigger_cancellation(job, monkeypatch, field):
    data = manifest.load_manifest(job)
    data[field] = None
    manifest.save_manifest(job, data)
    monkeypatch.setattr(submitter, "run_cmd", lambda *_a, **_kw: pytest.fail("cancel issued"))
    with pytest.raises(ValueError, match=field):
        submitter.cancel_job(None, PROFILE, job, idempotency_key=KEY)
    assert not job_journal._read_job_action_journal(job)["operations"]


@pytest.mark.parametrize("damaged", ["status", "unreadable"])
def test_damaged_journals_always_require_manual_recovery(job, damaged):
    if damaged == "status":
        record = {"schema": 1, "transaction_id": "interrupted", "status": [],
                  "source_job_id": "42", "action": "cancel"}
        job_journal._write_job_action_journal(job, {"schema": 1, "operations": [record]})
        job_journal._write_submission_recovery(job, record)
    else:
        (job / ".vcstudio-job-actions.json").mkdir()
        (job / ".vcstudio-submit-recovery.json").mkdir()
    with pytest.raises(submitter.UnknownRemoteJobOperation):
        job_journal._read_job_action_journal(job)
    with pytest.raises(submitter.UnknownRemoteSubmission):
        job_journal._read_submission_recovery(job)


@pytest.mark.parametrize("restartable, rounds", [("false", 0), (True, -1), (True, True), (True, 1.5)])
def test_locked_continuation_rejects_invalid_restart_evidence_even_with_override(
        job, monkeypatch, restartable, rounds):
    data = manifest.load_manifest(job)
    data.update(state="FAILED", results={"diagnosis": {"restartable": restartable},
                                         "continue_rounds": rounds})
    manifest.save_manifest(job, data)
    monkeypatch.setattr(submitter, "run_cmd", lambda *_a, **_kw: pytest.fail("remote read"))
    with pytest.raises(ValueError):
        submitter.continue_from_contcar(None, PROFILE, job, max_rounds=None)
    assert not job_journal._read_job_action_journal(job)["operations"]
