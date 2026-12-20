"""项目提交与状态管线共享的作业状态。"""
from __future__ import annotations

# 活跃(在队/在跑)状态与可续算终态:pipeline_tick/status 复用
_ACTIVE_STATES = ('UPLOADED', 'SUBMITTED', 'QUEUED', 'RUNNING')
