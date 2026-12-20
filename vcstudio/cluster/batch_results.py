"""批量作业结果映射。只消费适配器结果和异常，不执行或重试远程操作。"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from vcstudio.cluster import submitter


@dataclass
class BatchFailures:
    """保留每条未决操作的输入序号和恢复证据，不把本地路径复制到审计字段。"""

    busy_count: int = 0
    recoveries: list[dict] = field(default_factory=list)

    def record(self, index: int, error: Exception) -> str:
        if isinstance(error, submitter.JobOperationBusy):
            self.busy_count += 1
        elif isinstance(error, (submitter.UnknownRemoteSubmission,
                                submitter.UnknownRemoteJobOperation)):
            self.recoveries.append({
                'index': index,
                'code': error.code,
                'action': getattr(error, 'action', 'submit'),
                'recovery_status': error.recovery_status,
                'scheduler_job_id': error.scheduler_job_id,
            })
        return str(error) or type(error).__name__

    def apply(self, payload: dict) -> dict:
        """普通失败由各入口原样报告。未决结果优先于忙碌，同时保留两组计数。"""
        if self.busy_count:
            payload.update(ok=False, busy=True, code='job_busy', busy_count=self.busy_count)
        if self.recoveries:
            payload.update(
                ok=False, code=self.recoveries[0]['code'], requires_manual_recovery=True,
                recovery_count=len(self.recoveries), recovery_details=self.recoveries)
            ids = [r['scheduler_job_id'] for r in self.recoveries if r['scheduler_job_id']]
            if ids:
                payload['scheduler_job_ids'] = ids
        return payload


def mutation_note(action: str, manifest: dict) -> str:
    """只有适配器返回作业号才能报告成功。缺号时远端可能已经受理。"""
    job_id = manifest.get('scheduler_job_id') if isinstance(manifest, Mapping) else None
    if type(job_id) not in (str, int) or not submitter.valid_scheduler_job_id(job_id):
        status = ('invalid_scheduler_job_id' if str(job_id or '').strip()
                  else 'missing_scheduler_job_id')
        message = '未收到可核验的调度器作业号，远端结果未知，请人工核对后再操作'
        if action == 'submit':
            raise submitter.UnknownRemoteSubmission(message, recovery_status=status)
        raise submitter.UnknownRemoteJobOperation(
            message, action=action, recovery_status=status)
    if manifest.get('ok', True) is not True or manifest.get('error'):
        message = '回执同时包含作业号和异常信息，请先人工核对调度器状态'
        evidence = {'recovery_status': 'conflicting_receipt', 'scheduler_job_id': job_id}
        if action == 'submit':
            raise submitter.UnknownRemoteSubmission(message, **evidence)
        raise submitter.UnknownRemoteJobOperation(message, action=action, **evidence)
    if action == 'submit':
        verb = '已确认提交' if manifest.get('_submission_replayed') else '已提交'
        return f'{verb},作业号 {job_id}'
    if action == 'continue':
        verb = '已确认续算' if manifest.get('_continue_replayed') else '已续算重投'
    elif action == 'tune_continue':
        verb = '已确认改参续算' if manifest.get('_tune_continue_replayed') else '已改参重投'
    else:
        raise ValueError(f'未知作业操作 {action}')
    return f'{verb},新作业号 {job_id}'


def cancellation_result(result: dict, target_id: str, *, attempt_id=None) -> tuple[str, bool]:
    """取消成功必须绑定原目标，缺失或互相矛盾的回执交由人工核对。"""
    if (not isinstance(result, Mapping) or not result.get('_cancelled_job_id')
            or result.get('ok', True) is not True or result.get('error')):
        raise submitter.UnknownRemoteJobOperation(
            '未收到取消结果，调度器是否受理未知，请人工核对',
            action='cancel', recovery_status='missing_cancel_result', scheduler_job_id=target_id)
    if any(str(result[key]) != target_id for key in ('_cancelled_job_id', 'scheduler_job_id')
           if key in result):
        raise submitter.UnknownRemoteJobOperation(
            '取消回执与目标作业号不一致，请人工核对',
            action='cancel', recovery_status='cancel_target_mismatch', scheduler_job_id=target_id)
    if attempt_id is not None and submitter.public_attempt_id(result) != attempt_id:
        raise submitter.UnknownRemoteJobOperation(
            '取消回执不能证明已确认的作业代次，请人工核对',
            action='cancel', recovery_status='cancel_attempt_mismatch', scheduler_job_id=target_id)
    return target_id, bool(result.get('_cancel_replayed'))


def refresh_note(manifest: dict) -> str:
    state = manifest['state']
    note = state
    results = manifest.get('results') or {}
    if state in ('FAILED', 'UNCONVERGED', 'NEEDS_HUMAN'):
        diagnosis = results.get('diagnosis') or {}
        if diagnosis.get('failure_class'):
            tag = '·可续算' if diagnosis.get('restartable') is True else ''
            note += f" [{diagnosis['failure_class']}{tag}] {diagnosis.get('evidence', '')}"
    if state == 'RUNNING':
        live = results.get('live') or {}
        if live.get('warning'):
            note += f" ⚠{live['warning']}"
        elif live.get('ionic_steps') is not None:
            force = live.get('fmax')
            suffix = f',|F|max={force}' if force is not None and force != '' else ''
            note += f"({live['ionic_steps']} 离子步{suffix})"
    energy = results.get('energy_e0_eV')
    if energy is not None:
        note += f'(E0={energy:.4f} eV)'
    return note
