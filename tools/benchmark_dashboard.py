"""Measure the local dashboard projection using deterministic in-memory providers.

Run this script from the root of the checkout being measured. The same script
also works with the older three-call dashboard, so comparisons use identical
fixtures. This is a software measurement with no scientific or scheduler work.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys
import time
from types import SimpleNamespace


def make_workspace(api_cls, project_count: int, per_project: int):
    calls = Counter()
    projects, entries = {}, {}
    root = Path.cwd().anchor + "vcs-virtual-data"
    for project in range(project_count):
        base = Path(root) / f"case-{project:04d}"
        members = []
        for index in range(per_project):
            directory = str(base / f"job-{index:04d}")
            members.append(directory)
            entries[directory] = {
                "job_uuid": f"calc-{project}-{index}",
                "state": ("RUNNING", "QUEUED", "CREATED", "DONE")[index % 4],
                "task_type": "static",
                "state_history": [{"at": f"2026-01-{1 + project % 28:02d}T01:{index % 60:02d}:00"}],
                "results": {"energy_e0_eV": -100.0 - index},
            }
        projects[str(base / "project.yaml")] = {
            "name": f"project {project}", "project_uuid": f"{project + 1:032x}",
            "members": {"configs": members},
        }

    def counted(name, provider):
        def read(*args):
            calls[name] += 1
            return provider(*args)
        return read

    load = counted("manifest", entries.__getitem__)
    api = api_cls(
        manifest_mod=SimpleNamespace(load_manifest=load),
        ledger_mod=SimpleNamespace(
            load_all=counted("ledger", lambda: [(path, load(path)) for path in entries])),
        adsorption_mod=SimpleNamespace(
            list_projects=counted("registry", lambda: list(projects)),
            load_project=counted("project", projects.__getitem__),
            delta_e_rows=counted("analysis", lambda _: {})),
    )
    # 控制外部服务和报告验证的成本，只比较读取和构造界面数据的开销。
    api.campaign_list = lambda: {"ok": True, "available": False, "campaigns": []}
    api._profile_cores = lambda: {}
    api._canonical_report_status = lambda *_: {
        "artifact_status": "missing", "scientific_status": "diagnostic",
    }
    api._blocked_report_marker_current = lambda *_: False
    expected = Counter(row["state"] for row in entries.values())
    return api, expected, calls


def benchmark(api_cls, projects: int, per_project: int, repeats: int, *, view="dashboard") -> dict:
    api, counts, calls = make_workspace(api_cls, projects, per_project)
    project_view = view == "projects"
    method = "proj_overview" if project_view else "dashboard_snapshot"
    compact = hasattr(api, method)
    size = projects * per_project

    def measure():
        calls.clear()
        start = time.perf_counter()
        if compact:
            data = getattr(api, method)()
        elif project_view:
            data = {"listing": api.proj_list(), "pipeline": api.pipeline_status()}
        else:
            data = {"jobs": api.list_jobs(), "projects": api.proj_list(),
                    "pipeline": api.pipeline_status()}
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                             allow_nan=False).encode()
        elapsed = 1000 * (time.perf_counter() - start)
        if project_view:
            rows = data["listing"]["projects"]
            assert len(rows) == projects
            assert all(row["n_members"] == per_project for row in rows)
            assert [row["project_id"] for row in rows] == [
                row["project_id"] for row in data["pipeline"]["projects"]]
        elif compact:
            assert data["jobs"]["counts"] == {
                "done": counts["DONE"], "running": counts["RUNNING"],
                "queued": counts["QUEUED"], "need": 0,
            }
            assert data["jobs"]["total"] == size
            assert len(data["jobs"]["recent"]) == min(size, 6)
            assert data["projects"]["total"] == projects
        else:
            assert Counter(job["state"] for job in data["jobs"]["jobs"]) == counts
            assert len(data["projects"]["projects"]) == projects
        assert data["pipeline"]["successful_count"] == projects
        assert all(row["total"] == per_project and row["done"] == per_project // 4
                   for row in data["pipeline"]["projects"])
        return len(payload), elapsed

    reference_bytes, _ = measure()
    reference_calls = dict(calls)
    times = []
    for _ in range(repeats):
        nbytes, duration = measure()
        assert nbytes == reference_bytes and dict(calls) == reference_calls
        times.append(duration)
    return {
        "mode": method if compact else ("two_calls" if project_view else "three_calls"),
        "projects": projects, "jobs": size, "repetitions": repeats,
        "reads_per_refresh": reference_calls, "payload_bytes": reference_bytes,
        "median_ms": round(median(times), 3),
        "scope": "In-memory providers and JSON serialization. No real job data or network.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projects", type=int, default=20)
    parser.add_argument("--per-project", type=int, default=50)
    parser.add_argument("--repeats", type=int, default=15)
    parser.add_argument("--view", choices=("dashboard", "projects"), default="dashboard")
    args = parser.parse_args()
    if min(args.projects, args.per_project, args.repeats) < 1:
        parser.error("counts must be positive")
    if not Path("vcstudio/gui_web/api.py").is_file():
        parser.error("run from the root of a VASP Catalyst Studio checkout")
    sys.path.insert(0, str(Path.cwd()))
    from vcstudio.gui_web.api import Api
    print(json.dumps(benchmark(Api, args.projects, args.per_project, args.repeats,
                               view=args.view), indent=2))


if __name__ == "__main__":
    main()
