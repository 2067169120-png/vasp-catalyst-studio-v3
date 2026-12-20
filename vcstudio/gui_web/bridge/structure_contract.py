"""结构批次文件与事务绑定的版本约定。"""
from __future__ import annotations

_STRUCTURE_RECOVERY_NAME = '.vcstudio-structure-recovery.json'
_STRUCTURE_RECOVERY_LOCK_NAME = '.vcstudio-structure-recovery.lock'
_STRUCTURE_RECOVERY_SCHEMA = 'vcstudio.structure-recovery/v1'
_STRUCTURE_RECOVERY_BINDING_SCHEMA = 'vcstudio.structure-recovery-binding/v1'
_STRUCTURE_RECOVERY_MAX_BYTES = 64 * 1024 * 1024
_STRUCTURE_MANIFEST_REGISTRATION_FIELDS = frozenset({
    'registration_pending', 'registration', 'registration_recovery',
})
