"""Local project documents and the path registry shared with project lifecycle."""
from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import yaml

from vcstudio.project import project_lifecycle as lifecycle
from vcstudio.project.project_lifecycle import ProjectLifecycleError, ProjectLifecycleService


@contextmanager
def _transaction(registry: Path) -> Iterator[ProjectLifecycleService]:
    """Wait for short competing writes, retrying only lock acquisition."""
    deadline = time.monotonic() + 5.0
    with ExitStack() as stack:
        while True:
            try:
                # Construction already takes and releases the OS lock for recovery.
                # Never construct a service inside another transaction.
                service = ProjectLifecycleService(registry)
                stack.enter_context(service._transaction_lock())
                break
            except ProjectLifecycleError as exc:
                if exc.code != "lifecycle_busy" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        # A different process could have left a journal between the two locks.
        service._recover_pending_locked()
        yield service


def _unique_keys(pairs: list[tuple]) -> dict:
    payload = dict(pairs)
    if len(payload) != len(pairs):
        raise ValueError("Duplicate key in project registry")
    return payload


def _finite_number(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("Non-finite number in project registry")
    return number


def _registry_payload(path: Path) -> dict:
    """Only a missing file represents an empty registry."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {"projects": []}
    try:
        payload = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_keys,
            parse_constant=_finite_number, parse_float=_finite_number,
        )
    except (ValueError, RecursionError) as exc:
        raise ProjectLifecycleError(
            "registry_invalid", "The project registry could not be read safely."
        ) from exc
    entries = payload.get("projects") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        raise ProjectLifecycleError("registry_invalid", "Invalid project registry entries.")
    return payload


def _valid_locator(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def read_project_locators(path: Path) -> list[str | None]:
    """For display only, retain invalid slots so failures use registry ordinals."""
    return [item if _valid_locator(item) else None
            for item in _registry_payload(path)["projects"]]


def _read_registry(path: Path) -> dict:
    """Mutations and automation must never operate on a partial registry."""
    payload = _registry_payload(path)
    if not all(_valid_locator(item) for item in payload["projects"]):
        raise ProjectLifecycleError("registry_invalid", "Invalid project registry entries.")
    return payload


def list_projects(path: Path) -> list[str]:
    """Read one atomic snapshot without creating a registry or a lock file."""
    try:
        return _read_registry(path)["projects"]
    except (OSError, ProjectLifecycleError):
        return []


def update_registry(registry: Path, locator: str | os.PathLike, *, add: bool) -> bool:
    """Return whether this caller changed the entry, including for import rollback."""
    if not os.fspath(locator).strip():
        raise ValueError("Empty project locator")
    with _transaction(registry) as service:
        payload = _read_registry(service.registry_path)
        entries = payload["projects"]
        # Lifecycle also recognizes legacy directory locators. Compare locations
        # only, so two copies with the same UUID remain visible as an ambiguity.
        entry = lifecycle._project_file(locator, must_exist=False)
        key = os.path.normcase(str(entry))
        remaining = [
            item for item in entries
            if os.path.normcase(str(lifecycle._project_file(item, must_exist=False))) != key
        ]
        present = len(remaining) != len(entries)
        if present == add:
            return False
        if add:
            remaining.append(str(entry))
        service._write_registry(payload, remaining)
        return True


class _ProjectLoader(yaml.SafeLoader):
    """Reject repeated fields before YAML merges expand inherited defaults."""

    def compose_mapping_node(self, anchor):
        node = super().compose_mapping_node(anchor)
        keys = [(key.tag, key.value) for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
        if len(set(keys)) != len(keys):
            raise yaml.YAMLError("Duplicate field in project.yaml")
        return node


def _validate_project(project: dict) -> None:
    if not isinstance(project, dict) or not isinstance(project.get("members"), dict):
        raise ProjectLifecycleError("project_invalid", "Invalid project document.")
    if lifecycle._identity_conflict(project):
        raise ProjectLifecycleError("identity_mismatch", "Conflicting project UUID fields.")


def _read_project(path: Path) -> dict:
    try:
        project = yaml.load(path.read_text(encoding="utf-8"), Loader=_ProjectLoader)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ProjectLifecycleError("project_invalid", "Invalid project.yaml content.") from exc
    _validate_project(project)
    return project


def load_project(path: Path) -> dict | None:
    try:
        if path.is_dir():
            path = path / lifecycle.PROJECT_FILE
        if not path.is_file():
            return None
        project = _read_project(path)
    except (OSError, ProjectLifecycleError):
        return None
    return project if project["members"] else None


def _identity(project: dict) -> tuple:
    prepared = project.get("preparation")
    return (project.get("project_uuid"),
            prepared.get("project_uuid") if isinstance(prepared, dict) else None)


def save_project(root: Path, project: dict, *, registry: Path) -> Path:
    """Replace a complete document. UUID changes belong to clone/adopt only."""
    target = root / lifecycle.PROJECT_FILE
    _validate_project(project)
    identity = _identity(project)
    encoded = lifecycle._yaml_bytes(project)
    with _transaction(registry):
        # A completed move must never cause a stale save to recreate its source.
        if not root.is_dir():
            raise FileNotFoundError(root)
        try:
            previous = _read_project(target)
        except FileNotFoundError:
            pass
        else:
            if _identity(previous) != identity:
                raise ProjectLifecycleError(
                    "identity_changed", "The project identity changed. Reload before saving."
                )
        lifecycle._atomic_write(target, encoded)
    return target
