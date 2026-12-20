"""Web 接口兼容性、服务生命周期与模块职责边界。"""
from __future__ import annotations

import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from vcstudio.gui_web.api import Api


def test_every_existing_web_method_keeps_its_call_signature():
    # 与 pywebview 一样用 dir/getattr 读取继承的方法。新增接口也要显式审查。
    expected = (Path(__file__).parent / "fixtures" / "web_api_signatures.txt")
    actual = [
        f"{name}{inspect.signature(function)}"
        for name, function in inspect.getmembers(Api, inspect.isroutine)
        if not name.startswith("_")
    ]
    assert actual == expected.read_text(encoding="utf-8").splitlines()


def test_one_owner_per_bridge_method():
    owners = {}
    for cls in Api.__mro__:
        for name, value in vars(cls).items():
            if name.startswith("__") or not (
                inspect.isfunction(value) or isinstance(value, (staticmethod, classmethod))
            ):
                continue
            assert name not in owners, (name, owners.get(name), cls)
            owners[name] = cls


def test_concurrent_first_report_access_uses_one_preview_registry(monkeypatch):
    from vcstudio.project import report_service

    constructing = threading.Event()
    second_started = threading.Event()
    other_constructor = threading.Event()
    calls = []

    def create(host):
        instance = object()
        calls.append((host, instance))
        if len(calls) == 1:
            constructing.set()
            assert second_started.wait(5)
            # 让另一个线程有机会在首个实例发布前到达初始化入口。
            other_constructor.wait(0.25)
        else:
            other_constructor.set()
        return instance

    api = Api()
    monkeypatch.setattr(report_service, "ReportService", create)

    def second_access():
        assert constructing.wait(5)
        second_started.set()
        return api._reports()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(api._reports)
        second = pool.submit(second_access)
        first_result = first.result(timeout=10)
        second_result = second.result(timeout=10)

    assert calls == [(api, first_result)]
    assert first_result is second_result is api._reports()
    assert Api()._reports() is not first_result


def test_failed_initialization_remains_retryable_and_injection_takes_priority(monkeypatch):
    from vcstudio.project import report_service

    calls = []

    def create(host):
        calls.append(host)
        if len(calls) == 1:
            raise RuntimeError("missing optional runtime")
        return object()

    monkeypatch.setattr(report_service, "ReportService", create)
    injected = object()
    assert Api(report_service=injected)._reports() is injected
    api = Api()
    with pytest.raises(RuntimeError, match="missing optional runtime"):
        api._reports()
    assert api._reports() is api._reports()
    assert calls == [api, api]
