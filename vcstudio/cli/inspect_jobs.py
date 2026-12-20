"""Read-only local job summaries. Never query a scheduler or inspect scientific outputs."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import stat

from vcstudio.cluster import ledger
from vcstudio.engines import KNOWN_ENGINES
from vcstudio.project.job_membership import iter_registered_jobs
from vcstudio.shared import manifest
from vcstudio.shared.credential_classifier import classify_credential, contains_local_path


_READ_ERRORS = (OSError, *manifest.YAML_READ_ERRORS)
_REASONS = {
    'ledger_unreadable': '无法读取作业台账或格式错误',
    'registry_unreadable': '无法读取项目登记表或格式错误',
    'project_unreadable': '项目清单缺失或损坏',
    'manifest_unreadable': '作业目录或 job.yaml 缺失、损坏或不可读',
    'invalid_locator': '无效或非本地目录',
    'duplicate_locator': '作业目录在台账中重复登记',
    'invalid_state': 'job.yaml 中的状态缺失或无效',
}


def _local_path(value, *, registered=False) -> Path | None:
    """Reject malformed entries, URLs and UNC shares before any filesystem call."""
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        return None
    text = value.replace('\\', '/')
    if text.startswith('//') or '://' in text:
        return None
    path = Path(value)
    if registered and not path.is_absolute():
        return None  # Both registries persist absolute paths. Never guess relative to cwd.
    if not path.is_absolute():
        try:
            path = Path(os.path.abspath(path))
        except (ValueError, OSError):
            return None
    return None if path.as_posix().startswith('//') else path


def _unique_fields(pairs: list[tuple]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('Duplicate registry field')
    return data


def _read_list(path: Path | None, key: str, *, optional: bool) -> list | None:
    # list_dirs/list_projects silently fold corrupt JSON into an empty list, while
    # projection_snapshot creates a lock file. Read only the published locator array.
    if path is None:
        return None
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_fields)
    except FileNotFoundError:
        return [] if optional else None
    except _READ_ERRORS:
        return None
    items = data.get(key) if isinstance(data, dict) else None
    return items if isinstance(items, list) else None


def _label(text: str) -> str:
    """Only names may be free text, never POSCAR comments, IDs, notes or raw errors."""
    if (not text.isprintable() or contains_local_path(text) or '\\' in text or '//' in text
            or classify_credential(text, include_field_names=True)):
        return '[redacted]'
    return text.strip()


def _key(directory) -> str:
    return os.path.normcase(os.path.normpath(directory))


def _project_names(registry: Path, unreadable: list) -> dict[str, list[str]]:
    locators = _read_list(registry, 'projects', optional=True)
    if locators is None:
        unreadable.append({'source': 'registry', 'reason': 'registry_unreadable'})
        return {}
    if not locators:
        return {}

    from vcstudio.project.adsorption import load_project

    names = defaultdict(list)
    for index, locator in enumerate(locators, 1):
        path = _local_path(locator, registered=True)
        try:
            if path is not None and path.is_dir():  # Legacy directory registration.
                path = path / 'project.yaml'
            project = (load_project(path) if path else None) or {}
        except _READ_ERRORS:
            project = {}
        name, members = project.get('name'), project.get('members')
        if not isinstance(name, str) or not name.strip() or not isinstance(members, dict):
            unreadable.append({'source': 'project', 'index': index,
                               'reason': 'project_unreadable' if path else 'invalid_locator'})
            continue
        label = _label(name)
        for directory, _role in iter_registered_jobs(project, path):
            labels = names[_key(directory)]
            if label not in labels:
                labels.append(label)
    return names


def _updated(data: dict) -> str | None:
    history = data.get('state_history')
    last = history[-1] if isinstance(history, list) and history else None
    value = last.get('at') if isinstance(last, dict) else None
    value = value or data.get('created_at')
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        try:
            # Python 3.10 needs an explicit UTC offset for ISO 8601 Z timestamps.
            return datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value).isoformat()
        except ValueError:
            pass
    return None


def _job_row(index: int, directory: Path, data: dict, projects: list[str]) -> dict:
    inputs = data.get('inputs')
    engine = inputs.get('engine') if isinstance(inputs, dict) else None
    if isinstance(engine, str):
        engine = engine.strip().lower()
    if engine is None or engine == '':
        engine = 'vasp'  # Legacy manifests predate inputs.engine.
    task = data.get('task_type')
    return {
        'index': index, 'name': _label(directory.name), 'projects': projects,
        'state': data['state'], 'updated': _updated(data),
        'engine': engine if engine in KNOWN_ENGINES else None,
        'task_type': task if isinstance(task, str) and (
            task in manifest.KNOWN_TASK_TYPES or task in manifest.TASK_TYPE_ALIASES) else None,
    }


def _report(args: argparse.Namespace) -> dict:
    unreadable, jobs = [], []
    projects = {}
    if args.job_dir:
        directories = args.job_dir
    else:
        locator = args.ledger if args.ledger is not None else os.fspath(ledger.default_ledger_path())
        path = _local_path(locator)
        directories = _read_list(path, 'job_dirs', optional=args.ledger is None)
        if directories is None:
            unreadable.append({'source': 'ledger', 'reason': 'ledger_unreadable'})
        elif directories:
            projects = _project_names(path.parent / 'projects.json', unreadable)

    project_filter = (args.project or '').strip().casefold()
    name_filter = (args.name or '').strip().casefold()
    seen = set()
    index = 0
    for locator in directories or []:
        directory = _local_path(locator, registered=not args.job_dir)
        key = _key(directory) if directory is not None else None
        # Explicit directories form a selection. Ledger rows retain their original
        # positions, including duplicates and unreadable entries, before filtering.
        if args.job_dir and key in seen:
            continue
        index += 1
        if directory is None or key in seen:
            reason = 'invalid_locator' if directory is None else 'duplicate_locator'
            unreadable.append({'source': 'job', 'index': index, 'reason': reason})
            continue
        seen.add(key)
        try:
            data = manifest.load_manifest(directory)
        except _READ_ERRORS:
            data = None
        if data is None or data.get('state') not in manifest.VALID_STATES:
            reason = 'manifest_unreadable' if data is None else 'invalid_state'
            unreadable.append({'source': 'job', 'index': index, 'reason': reason})
            continue
        if args.state and data['state'] not in args.state:
            continue
        row = _job_row(index, directory, data, projects.get(key, []))
        if name_filter not in row['name'].casefold():
            continue
        if project_filter and not any(project_filter in p.casefold() for p in row['projects']):
            continue
        jobs.append(row)

    return {
        'total': index if directories is not None else None,
        'matched': len(jobs), 'counts': dict(Counter(row['state'] for row in jobs)),
        'jobs': jobs, 'unreadable': unreadable, 'scientific_validation': 'not_checked',
    }


def _print_text(report: dict) -> None:
    total = report['total'] if report['total'] is not None else '?'
    print(f"本地作业 {total} 条，匹配 {report['matched']} 条。DONE 仅为作业状态，未做科学验证。")
    if report['jobs']:
        print('  '.join(f'{state} {count}' for state, count in report['counts'].items()))
        print('序号  状态          最近状态时间         引擎 / 任务  作业名 [项目]')
    for row in report['jobs']:
        project = ' [' + ', '.join(row['projects']) + ']' if row['projects'] else ''
        print(f"#{row['index']:<4} {row['state']:<13} {row['updated'] or '-':<19}  "
              f"{row['engine'] or '-'}/{row['task_type'] or '-'}  {row['name']}{project}")
    if report['unreadable']:
        print(f"未能读取 {len(report['unreadable'])} 条")
        for item in report['unreadable']:
            number = f" #{item['index']}" if 'index' in item else ''
            print(f"  {item['source']}{number}  {_REASONS[item['reason']]}")


def show_status(args: argparse.Namespace) -> int:
    report = _report(args)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        _print_text(report)
    return 1 if report['unreadable'] else 0
