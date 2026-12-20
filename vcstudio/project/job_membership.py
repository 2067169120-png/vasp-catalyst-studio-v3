"""Local ledger membership only. This does not select scientific or submission inputs."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
import os
from pathlib import Path


def _local_path(value: object) -> Path | None:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        return None
    text = value.replace('\\', '/')
    if text.startswith('//') or '://' in text:
        return None
    path = Path(value)
    if not path.is_absolute() and (path.anchor or ':' in text.partition('/')[0]):
        return None  # Drive-relative paths and URI schemes have no project-local base.
    return path


def _values(group: object) -> Iterable[object]:
    if isinstance(group, Mapping):
        return group.values()
    return group if isinstance(group, (list, tuple)) else ()


def iter_registered_jobs(project: Mapping, project_path: str | os.PathLike) -> Iterator[tuple[str, str]]:
    """Yield each local (absolute directory, role) once, in declaration priority order.

    Pass the actual project.yaml filename. Relative entries follow its parent,
    even after a move. No file probes, link traversal or reference-project reads.
    Explicit members and standalone jobs take precedence over species references.
    """
    document = _local_path(project_path)
    if document is None or not isinstance(project, Mapping):
        return
    root = document.absolute().parent
    members = project.get('members')
    members = members if isinstance(members, Mapping) else {}
    groups = (
        ('clean', (members.get('clean_slab'),)),
        ('gas', (members.get('gas_ref'),)),
        ('config', _values(members.get('configs'))),
        ('molecule', _values(members.get('molecules'))),
        ('standalone', _values(project.get('standalone'))),
        ('molecule', _values(project.get('species_ref_jobs'))),
    )
    seen = set()
    for role, entries in groups:
        for entry in entries:
            path = _local_path(entry)
            if path is None:
                continue
            directory = os.path.normpath(root / path)
            key = os.path.normcase(directory)
            if key not in seen:
                seen.add(key)
                yield directory, role
