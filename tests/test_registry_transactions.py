"""Ordinary project writes must cooperate with lifecycle transactions."""
from __future__ import annotations

import json
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from vcstudio.project import adsorption
from vcstudio.project.project_lifecycle import ProjectLifecycleError, ProjectLifecycleService


def _project(name="研究"):
    return {
        "schema": 1, "name": name, "members": {"configs": []},
        "project_uuid": "a" * 32, "preparation": {"project_uuid": "a" * 32},
        "extension": {"notes": ["保留"]},
    }


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    monkeypatch.setattr(adsorption, "default_registry_path", lambda: path)
    return path


@pytest.mark.parametrize("raw", [
    b"", b"\xff", b'{"projects": [', b'[]', b'{}', b'{"projects": {}}',
    b'{"projects": ["first", null]}', b'{"projects": [" "]}',
    b'{"projects": ["first"], "projects": []}',
    b'{"projects": [], "score": NaN}', b'{"projects": [], "score": 1e999}',
])
def test_invalid_registry_cannot_be_replaced_by_a_fallback_empty_list(registry, raw):
    registry.write_bytes(raw)
    assert adsorption.list_projects() == []
    for mutate in (adsorption.register_project, adsorption.unregister_project):
        with pytest.raises(ProjectLifecycleError) as error:
            mutate(registry.with_name("project.yaml"))
        assert error.value.code == "registry_invalid"
        assert registry.read_bytes() == raw


def test_path_aliases_metadata_and_rollback_ownership(tmp_path, registry):
    root = tmp_path / "研究"
    root.mkdir()
    first = adsorption.save_project(root, _project())
    second = adsorption.save_project(tmp_path, _project())  # same UUID, different locator
    extra = {"future": {"pinned": [str(root)], "label": "保留"}}
    original = json.dumps({**extra, "projects": [str(root)]}).encode()
    registry.write_bytes(original)

    assert not adsorption.register_project(first)  # legacy directory locator
    assert registry.read_bytes() == original
    assert adsorption.register_project(second)
    assert not adsorption.register_project(second)
    assert json.loads(registry.read_bytes()) == {**extra, "projects": [str(root), str(second)]}
    assert adsorption.unregister_project(second)
    assert not adsorption.unregister_project(second)
    assert json.loads(registry.read_bytes()) == {**extra, "projects": [str(root)]}
    assert adsorption.unregister_project(first)
    assert first.is_file() and second.is_file()
    assert json.loads(registry.read_bytes()) == {**extra, "projects": []}


def test_display_preserves_broken_ordinals_without_authorizing_partial_writes(registry):
    from vcstudio.project import project_registry

    target = str(registry.with_name("project.yaml"))
    original = json.dumps({"projects": [None, target, " ", {}, "bad\0loc"]}).encode()
    registry.write_bytes(original)
    assert project_registry.read_project_locators(registry) == [None, target, None, None, None]
    assert adsorption.list_projects() == []
    with pytest.raises(ProjectLifecycleError):
        adsorption.unregister_project(target)
    assert registry.read_bytes() == original


@pytest.mark.parametrize("raw", [
    b"\xff", b"members: [", b"name: orphan", b"members: [broken]",
    b"members: {configs: [old], configs: [new]}",
    b"project_uuid: first\nproject_uuid: second\nmembers: {configs: []}",
])
def test_unreadable_project_is_not_silently_reinitialized(tmp_path, registry, raw):
    target = tmp_path / "project.yaml"
    target.write_bytes(raw)
    assert adsorption.load_project(tmp_path) is None
    with pytest.raises(ProjectLifecycleError) as error:
        adsorption.save_project(tmp_path, _project())
    assert error.value.code == "project_invalid"
    assert target.read_bytes() == raw


def test_yaml_merge_overrides_do_not_count_as_duplicate_fields(tmp_path, registry):
    target = tmp_path / "project.yaml"
    target.write_bytes(b"defaults: &d {configs: [old]}\nmembers: {<<: *d, configs: [new]}")
    loaded = adsorption.load_project(target)
    assert loaded == {"defaults": {"configs": ["old"]}, "members": {"configs": ["new"]}}
    adsorption.save_project(tmp_path, loaded)
    assert adsorption.load_project(target) == loaded


def test_stale_save_after_move_does_not_recreate_project(tmp_path, registry):
    root = tmp_path / "source"
    root.mkdir()
    project = _project()
    source = adsorption.save_project(root, project)
    assert adsorption.register_project(source)
    destination = tmp_path / "moved"
    service = ProjectLifecycleService(registry)
    assert service.apply(service.preflight_move(source, destination))["ok"]
    with pytest.raises(FileNotFoundError):
        adsorption.save_project(root, project)
    assert not root.exists()
    assert adsorption.list_projects() == [str(destination / "project.yaml")]


def test_save_preserves_identity_and_allows_explicit_marker_removal(tmp_path, registry):
    target = adsorption.save_project(tmp_path, {**_project(), "autopilot_report_done": "old"})
    original = target.read_bytes()
    for stale in (
        {**_project(), "project_uuid": "b" * 32},
        {**_project(), "preparation": {"project_uuid": "b" * 32}, "project_uuid": "b" * 32},
        {"members": {"configs": []}},
    ):
        with pytest.raises(ProjectLifecycleError):
            adsorption.save_project(tmp_path, stale)
        assert target.read_bytes() == original

    current = adsorption.load_project(target)
    current.pop("autopilot_report_done")
    current["name"] = "更新"
    assert adsorption.save_project(tmp_path, current) == target
    assert yaml.safe_load(target.read_bytes()) == _project("更新")


@pytest.mark.parametrize("kind", ["project", "registry"])
def test_failed_replace_only_cleans_its_own_temporary(tmp_path, registry, monkeypatch, kind):
    project = adsorption.save_project(tmp_path, _project())
    assert adsorption.register_project(project)
    target = project if kind == "project" else registry
    previous = target.read_bytes()
    foreign = target.with_name(target.name + ".tmp")
    foreign.write_bytes(b"another writer")
    attempts = []
    replace = os.replace

    def intercept(source, destination):
        if Path(destination) == target:
            attempts.append(Path(source))
            if len(attempts) == 1:
                raise OSError("simulated storage failure")
        return replace(source, destination)

    def publish():
        if kind == "project":
            return adsorption.save_project(tmp_path, _project("重试"))
        return adsorption.register_project(tmp_path / "other" / "project.yaml")

    monkeypatch.setattr(os, "replace", intercept)
    with pytest.raises(OSError, match="storage failure"):
        publish()
    assert target.read_bytes() == previous
    assert foreign.read_bytes() == b"another writer"
    assert not attempts[0].exists()
    assert publish()
    assert len(set(attempts)) == 2
    assert all(path.parent == target.parent and not path.exists() for path in attempts)
    assert target.read_bytes() != previous


def test_simultaneous_add_remove_and_save_do_not_lose_registrations(tmp_path, registry):
    old = [tmp_path / f"old-{i}" / "project.yaml" for i in range(8)]
    new = [tmp_path / f"new-{i}" / "project.yaml" for i in range(8)]
    shared = tmp_path / "project.yaml"
    registry.write_text(json.dumps({"projects": list(map(str, old))}), encoding="utf-8")

    def change(i):
        assert adsorption.unregister_project(old[i])
        assert adsorption.register_project(new[i])
        adsorption.save_project(tmp_path, _project(str(i)))
        return adsorption.register_project(shared)

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(change, range(8))) == 1
    assert sorted(adsorption.list_projects()) == sorted(map(str, [*new, shared]))
    assert adsorption.load_project(shared) in [_project(str(i)) for i in range(8)]


def _write_in_child(registry, ready, finished, kind):
    # Spawned workers do not inherit the pytest config isolation fixture.
    adsorption.default_registry_path = lambda: registry
    ready.set()
    if kind == "registry":
        assert adsorption.register_project(registry.with_name("project.yaml"), path=registry)
    else:
        adsorption.save_project(registry.parent, _project("子进程"))
    finished.set()


@pytest.mark.parametrize("kind", ["registry", "project"])
def test_ordinary_process_waits_for_lifecycle_then_uses_current_state(registry, kind):
    service = ProjectLifecycleService(registry)
    ctx = multiprocessing.get_context("spawn")
    ready, finished = ctx.Event(), ctx.Event()
    writer = ctx.Process(target=_write_in_child, args=(registry, ready, finished, kind))
    project = registry.with_name("project.yaml")
    other = registry.with_name("other.yaml")
    try:
        with service._transaction_lock():
            writer.start()
            assert ready.wait(15)
            assert not finished.wait(0.25)
            assert not registry.exists() and not project.exists()
            service._write_registry({"extension": 1}, [str(other)])
        writer.join(15)
        assert writer.exitcode == 0 and finished.is_set()
    finally:
        if writer.is_alive():
            writer.terminate()
            writer.join(5)
    expected = [str(other), str(project)] if kind == "registry" else [str(other)]
    assert json.loads(registry.read_bytes()) == {"projects": expected, "extension": 1}
    if kind == "project":
        assert adsorption.load_project(project) == _project("子进程")


def test_registration_after_interrupted_move_recovers_before_read_modify_write(
        tmp_path, registry, monkeypatch):
    class Crash(BaseException):
        pass

    root, moved = tmp_path / "source", tmp_path / "moved"
    root.mkdir()
    source = adsorption.save_project(root, {**_project(), "root": str(root)})
    before = source.read_bytes()
    assert adsorption.register_project(source)
    service = ProjectLifecycleService(registry)
    plan = service.preflight_move(source, moved)
    assert plan.ready, plan.conflicts

    def interrupt(*args, **kwargs):
        raise Crash()

    monkeypatch.setattr(service, "_commit_ledger", interrupt)
    with pytest.raises(Crash):
        service.apply(plan)
    assert service.journal_path.exists() and moved.is_dir()
    other = tmp_path / "other" / "project.yaml"
    assert adsorption.register_project(other)
    assert not service.journal_path.exists() and not moved.exists()
    assert source.read_bytes() == before
    assert adsorption.list_projects() == [str(source), str(other)]


def test_invalid_journal_blocks_writes_and_is_retained_for_recovery(tmp_path, registry):
    service = ProjectLifecycleService(registry)
    service.journal_path.write_bytes(b'{"schema":')
    with pytest.raises(ProjectLifecycleError, match="journal"):
        adsorption.register_project(tmp_path / "project.yaml")
    with pytest.raises(ProjectLifecycleError, match="journal"):
        adsorption.save_project(tmp_path, _project())
    assert service.journal_path.read_bytes() == b'{"schema":'
    assert not registry.exists() and not (tmp_path / "project.yaml").exists()
