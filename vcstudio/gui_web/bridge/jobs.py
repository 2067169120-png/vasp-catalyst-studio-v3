"""作业清单、资源预测和用量统计。"""
from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from collections import Counter

from vcstudio.project.job_membership import iter_registered_jobs
from vcstudio.shared.manifest import VALID_STATES


class Jobs:
    """作业清单、资源预测和用量统计。"""
    # ── 任务:台账列表(取数逻辑照抄 jobs_tab.reload) ──────────────────────
    @staticmethod
    def _project_member_dirs(project):
        """Scientific members only. Never add standalone jobs or rebase action inputs."""
        members = (project or {}).get('members') or {}
        dirs = [members.get('clean_slab'), members.get('gas_ref')]
        dirs.extend(members.get('configs') or [])
        for refs in (members.get('molecules'),
                     (project or {}).get('species_ref_jobs')):
            if isinstance(refs, dict):
                dirs.extend(refs.values())
            elif isinstance(refs, (list, tuple)):
                dirs.extend(refs)
        result, seen = [], set()
        for directory in dirs:
            if not directory:
                continue
            key = os.path.normcase(os.path.normpath(str(directory)))
            if key not in seen:
                seen.add(key)
                result.append(directory)
        return result

    def _registered_job_roles(self, record):
        """All project-filter memberships, including read-only standalone jobs."""
        project = record['project']
        document = record['document']
        # Windows 上的旧内存适配器可以使用 POSIX 虚拟根。只给枚举器补盘符，
        # 读清单和查台账仍沿用适配器自己的键。
        virtual = record.get('posix_locator')
        if virtual:
            drive = os.path.splitdrive(document)[0]
            project = self._project_read_view(project, document, virtual_drive=drive)
        for directory, role in iter_registered_jobs(project, document):
            if virtual:
                directory = os.path.splitdrive(directory)[1].replace('\\', '/')
            yield directory, role

    def _project_role_map(self, snapshot=None):
        """Map managed directories to a path-stable project and scientific role.

        供 list_jobs 给作业行注入所属吸附能项目组;任何异常(注册表坏/单个
        project.yaml 畸形)兜成空映射或跳过该项目,绝不拖垮 list_jobs。
        """
        try:
            if snapshot is None:
                snapshot = self._project_registry_snapshot(include_progress=False)
        except Exception:                                 # noqa: BLE001 注册表坏 → 全部不分组
            return {}
        mapping, shared = {}, {}
        for record in snapshot['records']:
            project_id = record['project_id']
            if project_id in snapshot['duplicate_ids']:
                continue
            project = record['project']
            group = {'project': str(project.get('name') or ''), 'project_id': project_id}
            for directory, role in self._registered_job_roles(record):
                key = self._workspace_path_key(directory)
                entry = {**group, 'role': role}
                primary = mapping.get(key)
                if primary is None:
                    mapping[key] = entry
                else:
                    # 每个项目最多一个角色。保留显式主角色和所有按项目筛选的归属。
                    shared.setdefault(key, [primary]).append(entry)
                    if role != 'molecule' and (
                            role != 'standalone' or primary['role'] == 'molecule'):
                        mapping[key] = entry
        for key, memberships in shared.items():
            mapping[key] = {**mapping[key], 'memberships': memberships}
        return mapping

    def _job_listing_snapshot(self):
        """Legacy adapters expose load_all only. Production also reports damaged rows."""
        read = getattr(self._ledger, 'read_job_snapshot', None)
        if callable(read):
            source, unreadable = read()
        else:
            source, unreadable = self._ledger.load_all(), 0
        entries = []
        for row in source:
            if (not isinstance(row, (list, tuple)) or len(row) != 2
                    or not isinstance(row[0], (str, os.PathLike))
                    or not str(row[0]).strip() or '\0' in str(row[0])):
                unreadable += 1
                continue
            directory, manifest = row
            if manifest is not None and (
                    not isinstance(manifest, dict)
                    or manifest.get('state') not in VALID_STATES):
                unreadable += 1
                continue
            entries.append((os.fspath(directory), manifest))
        info = {'status': 'degraded' if unreadable else 'ready', 'excluded_count': unreadable}
        if unreadable:
            info['error'] = f'{unreadable} unreadable job ledger entries were excluded.'
        return entries, info

    @staticmethod
    def _job_update_time(manifest):
        history = manifest.get('state_history')
        if isinstance(history, list) and history and isinstance(history[-1], dict):
            return str(history[-1].get('at') or '')
        return str(manifest.get('created_at') or '')

    @classmethod
    def _dashboard_jobs(cls, entries, roles):
        """单遍计数；浏览器只接收最近六条的显示字段，不传作业目录和结果。"""
        states = Counter()
        identifiers = Counter()
        stale = 0

        def recent_rows():
            nonlocal stale
            for directory, manifest in entries:
                if not isinstance(manifest, dict):
                    stale += 1
                    continue
                state = str(manifest.get('state') or '?')
                states[state] += 1
                identifier = cls._workspace_job_id(directory, manifest)
                identifiers[identifier] += 1
                group = roles.get(cls._workspace_path_key(directory)) or {}
                yield {
                    'id': identifier,
                    'name': os.path.basename(os.path.normpath(directory)),
                    'project': cls._workspace_public_text(group.get('project')) or None,
                    'project_id': group.get('project_id'),
                    'state': state,
                    'updated': cls._job_update_time(manifest),
                }

        recent = heapq.nlargest(6, recent_rows(), key=lambda item: item['updated'])
        for row in recent:
            if identifiers[row['id']] != 1:
                row['id'] = None
            row['updated'] = cls._workspace_public_text(row['updated'])
            row['state'] = cls._workspace_public_text(row['state'])
        return {
            'total': sum(states.values()), 'stale': stale, 'recent': recent,
            'counts': {
                'running': states['RUNNING'],
                'queued': states['QUEUED'] + states['SUBMITTED'] + states['UPLOADED'],
                'done': states['DONE'],
                'need': states['FAILED'] + states['UNCONVERGED'] + states['NEEDS_HUMAN'],
            },
            'error': None,
        }

    def dashboard_snapshot(self):
        """首页同一次刷新共用一次注册表和台账读取，各来源失败时独立降级。"""
        try:
            registry = self._project_registry_snapshot(include_progress=False)
            listing = self._project_list_projection(registry)
            projects = {'total': len(listing['projects']), 'error': listing['error']}
        except Exception:
            registry = None
            projects = {'total': None, 'error': 'The registered project list is unavailable.'}

        try:
            result = self.campaign_list()
            campaigns = {
                'ok': result.get('ok') is True,
                'available': bool(result.get('available')),
                'campaigns': [{key: row.get(key) for key in ('name', 'n_tasks', 'states', 'budget')}
                              for row in result.get('campaigns') or []],
                'error': 'Campaigns are unavailable.' if result.get('error') else None,
            }
        except Exception:
            campaigns = {'ok': False, 'available': False, 'campaigns': [],
                         'error': 'Campaigns are unavailable.'}

        entries = manifests = None
        try:
            entries, listing = self._job_listing_snapshot()
            roles = self._project_role_map(registry) if registry is not None else {}
            jobs = self._dashboard_jobs(entries, roles)
            jobs['error'] = listing.get('error')
            manifests = {self._workspace_path_key(path): manifest for path, manifest in entries}
            overview = self._overview_projection(entries, campaigns, listing)
        except Exception:
            jobs = {'total': None, 'stale': None, 'counts': None, 'recent': [],
                    'error': 'The job ledger is unavailable.'}
            overview = {'ok': False, 'error': jobs['error']}

        return {
            'jobs': jobs, 'projects': projects, 'campaigns': campaigns,
            'overview': overview,
            'pipeline': self._pipeline_projection(registry, manifests=manifests),
        }

    def list_jobs(self):
        from vcstudio.cluster.execution_plan import public_attempt_id

        def scalar(value):
            if isinstance(value, str) or type(value) is int:
                return value
            if isinstance(value, float) and math.isfinite(value):
                return value
            return None

        try:
            jobs, stale = [], []
            pmap = self._project_role_map()
            entries, listing = self._job_listing_snapshot()
            for job_dir, m in entries:
                if m is None:
                    stale.append(job_dir)
                    continue
                state = m.get('state', '?')
                updated = self._job_update_time(m)
                res = m.get('results') if isinstance(m.get('results'), dict) else {}
                energy = scalar(res.get('energy_e0_eV', ''))
                dgn = res.get('diagnosis') if isinstance(res.get('diagnosis'), dict) else {}
                live = res.get('live') if isinstance(res.get('live'), dict) else {}
                diag = ''
                if dgn.get('failure_class') and state in ('FAILED', 'UNCONVERGED', 'NEEDS_HUMAN'):
                    diag = str(dgn['failure_class']) + ('♻可续算' if dgn.get('restartable') else '')
                elif state == 'RUNNING':
                    if live.get('warning'):
                        diag = '⚠' + str(live['warning'])[:24]
                    elif live.get('ionic_steps') is not None:
                        diag = f"{live['ionic_steps']}步" + (
                            f" |F|max={live['fmax']}" if live.get('fmax') else '')
                grp = pmap.get(os.path.normcase(os.path.normpath(job_dir)))
                inputs = m.get('inputs') if isinstance(m.get('inputs'), dict) else {}
                try:
                    attempt_id = public_attempt_id(m) if m.get('scheduler_job_id') else ''
                except Exception:                         # 损坏的代次信息不能隐藏其它作业
                    attempt_id = ''
                jobs.append({
                    'id': self._workspace_job_id(job_dir, m),
                    'job_uuid': scalar(m.get('job_uuid')) or '',
                    'dir': job_dir,
                    'name': os.path.basename(os.path.normpath(job_dir)),
                    'project': grp['project'] if grp else None,
                    'project_id': grp['project_id'] if grp else None,
                    'role': grp['role'] if grp else None,
                    **({'memberships': grp['memberships']} if grp and 'memberships' in grp else {}),
                    'state': state,
                    'task': f"{m.get('task_type', '')}/{m.get('calc_type', '')}",
                    'task_type': scalar(m.get('task_type')) or None,
                    'calc_type': scalar(m.get('calc_type')) or None,
                    'engine': str(inputs.get('engine') or 'vasp').strip().lower(),
                    'cluster': scalar(m.get('cluster')) or '',
                    'job_id': scalar(m.get('scheduler_job_id')) or '',
                    'attempt_id': attempt_id,
                    'energy': f'{energy:.4f}' if isinstance(energy, float) else energy,
                    'diag': diag,
                    'updated': updated,
                    'steps': scalar(live.get('ionic_steps')),
                    'fmax': scalar(live.get('fmax')),
                })
            return {'jobs': jobs, 'stale': stale, **listing}
        except Exception as e:                            # noqa: BLE001
            return {'jobs': [], 'stale': [], 'status': 'unavailable',
                    'error': self._workspace_public_text(e)}

    # ── Selection Tray: server-evidenced, advisory resource forecast ────────
    _RESOURCE_FORECAST_SCHEMA = 'vcstudio.resource-forecast-api/v1'

    _RESOURCE_ANALYSIS_TASKS = frozenset({
        'analysis', 'dos', 'dos_pdos', 'bands', 'band', 'bader', 'chgdiff',
        'charge_difference', 'elf', 'workfunction', 'work_function',
        'surface_energy', 'formation_energy', 'binding_energy',
        'formation_binding', 'vaspsol', 'solvation', 'eos', 'conv_encut',
        'conv_kpoints', 'conv_vacuum', 'conv_layers', 'conv_slab',
    })

    @classmethod
    def _resource_task_kind(cls, manifest):
        raw = str((manifest or {}).get('task_type') or '').strip().lower()
        if raw in {'static'}:
            return 'static'
        if raw in {'relax', 'cellopt', 'cell_opt', 'geometry_optimization'}:
            return 'relax'
        if raw in {'neb', 'dimer'}:
            return 'neb'
        if raw == 'aimd':
            return 'aimd'
        if raw in {'freq', 'frequency'}:
            return 'freq'
        if raw in cls._RESOURCE_ANALYSIS_TASKS:
            return 'analysis'
        return None

    @staticmethod
    def _resource_positive_int(value, *, maximum):
        if isinstance(value, bool):
            return None
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
        return number if 1 <= number <= maximum else None

    @classmethod
    def _resource_cores(cls, manifest):
        attempts = [item for item in ((manifest or {}).get('attempts') or [])
                    if isinstance(item, dict)]
        if not attempts:
            return None
        # Only the submission-time record is actual evidence.  Current
        # profile defaults may have changed and are deliberately not used.
        return cls._resource_positive_int(
            attempts[-1].get('cores'), maximum=65_536)

    @staticmethod
    def _resource_structure_text(job_dir, manifest):
        for name in ('CONTCAR', 'POSCAR'):
            candidate = os.path.join(job_dir, name)
            if os.path.isfile(candidate):
                with open(candidate, encoding='utf-8', errors='replace') as handle:
                    return handle.read()
        if str((manifest or {}).get('task_type') or '').strip().lower() == 'neb':
            try:
                image_dirs = sorted(
                    name for name in os.listdir(job_dir)
                    if name.isdigit() and os.path.isdir(os.path.join(job_dir, name)))
            except OSError:
                image_dirs = []
            for image in image_dirs:
                candidate = os.path.join(job_dir, image, 'POSCAR')
                if os.path.isfile(candidate):
                    with open(candidate, encoding='utf-8', errors='replace') as handle:
                        return handle.read()
        return ''

    @classmethod
    def _resource_natoms(cls, job_dir, manifest):
        text = cls._resource_structure_text(job_dir, manifest)
        lines = [line.strip() for line in text.splitlines()]
        if len(lines) < 7:
            return None
        # VASP 4 places counts on line 6; VASP 5/6 uses a symbol line then
        # counts on line 7.  Do not scan later coordinate rows, which could
        # otherwise be mistaken for counts in a malformed file.
        for index in (5, 6):
            parts = lines[index].split()
            if not parts or not all(re.fullmatch(r'\d+', part) for part in parts):
                continue
            counts = [int(part) for part in parts]
            total = sum(counts)
            return cls._resource_positive_int(total, maximum=100_000)
        return None

    @classmethod
    def _resource_nkpts(cls, job_dir, manifest):
        candidate = os.path.join(job_dir, 'KPOINTS')
        if os.path.isfile(candidate):
            try:
                with open(candidate, encoding='utf-8', errors='replace') as handle:
                    lines = [line.strip() for line in handle if line.strip()]
            except OSError:
                lines = []
            if len(lines) >= 2:
                count = cls._resource_positive_int(lines[1], maximum=10_000_000)
                mode = lines[2].lower() if len(lines) >= 3 else ''
                if count is not None and 'line' not in mode:
                    return count
                if lines[1] == '0' and len(lines) >= 4:
                    mesh = lines[3].split()
                    if len(mesh) >= 3:
                        axes = [cls._resource_positive_int(item, maximum=10_000_000)
                                for item in mesh[:3]]
                        if all(item is not None for item in axes):
                            product = axes[0] * axes[1] * axes[2]
                            return product if product <= 10_000_000 else None
            # An existing but malformed/unsupported (for example line-mode)
            # KPOINTS file is conflicting evidence.  Never mask it with a
            # possibly stale manifest summary.
            return None
        inputs = ((manifest or {}).get('inputs')
                  if isinstance((manifest or {}).get('inputs'), dict) else {})
        raw_mesh = inputs.get('kpoints')
        if isinstance(raw_mesh, (list, tuple)) and len(raw_mesh) == 3:
            axes = [cls._resource_positive_int(item, maximum=10_000_000)
                    for item in raw_mesh]
            if all(item is not None for item in axes):
                product = axes[0] * axes[1] * axes[2]
                return product if product <= 10_000_000 else None
        return None

    @staticmethod
    def _resource_budget_evidence(manifest):
        candidates = []
        for container, key in (
                (manifest, 'remaining_budget_core_hours'),
                (manifest.get('budget') if isinstance(manifest.get('budget'), dict) else {},
                 'remaining_core_hours'),
                (manifest.get('resources')
                 if isinstance(manifest.get('resources'), dict) else {},
                 'remaining_budget_core_hours')):
            if key in container:
                candidates.append(container.get(key))
        if not candidates:
            return 'missing', None
        if len(candidates) != 1 or isinstance(candidates[0], bool):
            return 'invalid', None
        try:
            number = float(candidates[0])
        except (TypeError, ValueError):
            return 'invalid', None
        if not math.isfinite(number) or number < 0:
            return 'invalid', None
        return 'available', number

    @classmethod
    def _resource_request(cls, job_dir, manifest, job_id):
        values = {
            'task_kind': cls._resource_task_kind(manifest),
            'natoms': cls._resource_natoms(job_dir, manifest),
            'nkpts': cls._resource_nkpts(job_dir, manifest),
            'cores': cls._resource_cores(manifest),
        }
        missing = sorted(key for key, value in values.items() if value is None)
        return ({'job_id': job_id, **values} if not missing else None), missing

    @staticmethod
    def _resource_history_state(manifest):
        state = str((manifest or {}).get('state') or '').strip().upper()
        if state in {'DONE', 'COMPLETED', 'FINISHED', 'SUCCESS'}:
            return 'DONE'
        if state in {'FAILED', 'ERROR', 'CANCELLED', 'TIMEOUT', 'LOST',
                     'UNCONVERGED', 'NEEDS_HUMAN'}:
            return 'FAILED'
        return None

    def _resource_history(self, entries):
        from vcstudio.cluster.usage import runtime_window

        usable, unknown_reasons = [], {}
        for job_dir, manifest in entries:
            if not isinstance(manifest, dict):
                unknown_reasons['manifest'] = unknown_reasons.get('manifest', 0) + 1
                continue
            job_id = self._workspace_job_id(job_dir, manifest)
            request, missing = self._resource_request(job_dir, manifest, job_id)
            state = self._resource_history_state(manifest)
            start, end, running, why = runtime_window(manifest)
            if state is None:
                missing.append('terminal_state')
            if start is None or end is None or running or why:
                missing.append('actual_walltime')
            if missing:
                for reason in sorted(set(missing)):
                    unknown_reasons[reason] = unknown_reasons.get(reason, 0) + 1
                continue
            seconds = (end - start).total_seconds()
            if not math.isfinite(seconds) or seconds < 0:
                unknown_reasons['actual_walltime'] = (
                    unknown_reasons.get('actual_walltime', 0) + 1)
                continue
            usable.append({
                'task_kind': request['task_kind'], 'natoms': request['natoms'],
                'nkpts': request['nkpts'], 'cores': request['cores'],
                'elapsed_seconds': seconds, 'state': state,
            })
        return usable, dict(sorted(unknown_reasons.items()))

    @staticmethod
    def _resource_history_basis_sha256(history):
        normalized = [{
            'task_kind': str(item['task_kind']),
            'natoms': int(item['natoms']),
            'nkpts': int(item['nkpts']),
            'cores': int(item['cores']),
            'elapsed_seconds': round(float(item['elapsed_seconds']), 6),
            'state': str(item['state']),
        } for item in history]
        normalized.sort(key=lambda item: json.dumps(
            item, sort_keys=True, separators=(',', ':'), allow_nan=False))
        payload = json.dumps(
            normalized, sort_keys=True, separators=(',', ':'),
            allow_nan=False).encode('utf-8')
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _resource_forecast_display(forecast):
        if not isinstance(forecast, dict):
            return None
        def fixed(value):
            return f'{float(value):.3f}'

        rows = []
        for item in forecast.get('jobs') or []:
            failure_rate = item.get('failure_rate')
            rows.append({
                'job_id': str(item.get('job_id') or ''),
                'estimate_core_hours': fixed(item.get('estimate_core_hours')),
                'range_core_hours': (
                    f'{fixed((item.get("range_core_hours") or {}).get("low"))}–'
                    f'{fixed((item.get("range_core_hours") or {}).get("high"))}'),
                'matching_successful_samples': str(
                    int(item.get('matching_successful_samples') or 0)),
                'matching_observed_samples': str(
                    int(item.get('matching_observed_samples') or 0)),
                'confidence': str(item.get('confidence') or 'low'),
                'failure_rate': ('unknown' if failure_rate is None
                                 else f'{float(failure_rate):.1%}'),
            })
        remaining = forecast.get('remaining_budget_core_hours')
        return {
            'estimate_core_hours': fixed(forecast.get('estimate_core_hours')),
            'range_core_hours': (
                f'{fixed((forecast.get("range_core_hours") or {}).get("low"))}–'
                f'{fixed((forecast.get("range_core_hours") or {}).get("high"))}'),
            'remaining_budget_core_hours': (
                'unknown' if remaining is None else fixed(remaining)),
            'confidence': str(forecast.get('confidence') or 'low'),
            'budget_status': str(forecast.get('budget_status') or 'unlimited_or_unknown'),
            'jobs': rows,
        }

    def jobs_resource_forecast(self, job_ids):
        """Forecast selected ledger jobs from server evidence only.

        Browser callers provide opaque job IDs only.  Scientific/resource
        values, historical measurements, and remaining budget are reconstructed
        from the current ledger and manifests on the server.
        """
        from vcstudio.project.resource_forecast import forecast_batch

        boundary = {
            'recommendation_only': True,
            'requires_user_confirmation': True,
            'authorizes_submission': False,
        }
        try:
            if (not isinstance(job_ids, list) or not 1 <= len(job_ids) <= 512
                    or any(not isinstance(item, str) or not item.strip()
                           for item in job_ids)):
                raise ValueError('job_ids must contain between 1 and 512 opaque IDs')
            requested = [item.strip() for item in job_ids]
            if len(set(requested)) != len(requested):
                raise ValueError('job_ids must be unique')
            entries = list(self._ledger.load_all())
            index = {}
            for job_dir, manifest in entries:
                if not isinstance(manifest, dict):
                    continue
                opaque_id = self._workspace_job_id(job_dir, manifest)
                if opaque_id in index:
                    raise ValueError('ledger contains duplicate opaque job IDs')
                index[opaque_id] = (job_dir, manifest)
            missing_ids = sorted(set(requested) - set(index))
            if missing_ids:
                raise ValueError('one or more job IDs are not present in the server ledger')

            requests, unknown_jobs, budget_rows = [], [], []
            for job_id in requested:
                job_dir, manifest = index[job_id]
                request, missing = self._resource_request(job_dir, manifest, job_id)
                if request is None:
                    unknown_jobs.append({'job_id': job_id, 'missing': missing})
                else:
                    requests.append(request)
                budget_rows.append(self._resource_budget_evidence(manifest))

            budget = None
            if all(status == 'available' for status, _value in budget_rows):
                values = {round(float(value), 9) for _status, value in budget_rows}
                if len(values) == 1:
                    budget_status = 'available'
                    budget = values.pop()
                else:
                    budget_status = 'conflicting'
            elif any(status == 'invalid' for status, _value in budget_rows):
                budget_status = 'invalid'
            else:
                budget_status = 'unknown'

            history, history_missing = self._resource_history(entries)
            history_basis_sha256 = self._resource_history_basis_sha256(history)
            forecast = (forecast_batch(
                requests, history, remaining_budget_core_hours=budget)
                if requests else None)
            status = 'unavailable'
            if forecast is not None:
                critical_risks = {'budget_at_risk', 'high_recent_failure_rate'}
                status = ('at_risk' if critical_risks.intersection(
                    forecast.get('risk_flags') or []) else 'ready')
            semantic = {
                'schema': self._RESOURCE_FORECAST_SCHEMA,
                'selected_job_ids': sorted(requested),
                'forecast_semantic_sha256': (
                    forecast.get('semantic_sha256') if forecast else None),
                'forecast_jobs': [{
                    'job_id': item.get('job_id'),
                    'request': item.get('request'),
                    'semantic_sha256': item.get('semantic_sha256'),
                } for item in ((forecast or {}).get('jobs') or [])],
                'unknown_jobs': sorted(unknown_jobs, key=lambda item: item['job_id']),
                'history_basis_sha256': history_basis_sha256,
                'budget_evidence_status': budget_status,
            }
            semantic_sha256 = hashlib.sha256(json.dumps(
                semantic, sort_keys=True, separators=(',', ':'),
                allow_nan=False).encode('utf-8')).hexdigest()
            result = {
                'schema': self._RESOURCE_FORECAST_SCHEMA,
                'ok': True,
                'status': status,
                'forecast': forecast,
                'display': self._resource_forecast_display(forecast),
                'unknown_jobs': sorted(unknown_jobs, key=lambda item: item['job_id']),
                'denominators': {
                    'selected_jobs': len(requested),
                    'forecastable_jobs': len(requests),
                    'unknown_jobs': len(unknown_jobs),
                    'ledger_entries': len(entries),
                    'usable_history_entries': len(history),
                    'unknown_history_entries': len(entries) - len(history),
                },
                'history_missing_reasons': history_missing,
                'history_basis_sha256': history_basis_sha256,
                'budget_evidence_status': budget_status,
                'semantic_sha256': semantic_sha256,
                **boundary,
                'error': None,
            }
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public seam
            return {
                'schema': self._RESOURCE_FORECAST_SCHEMA,
                'ok': False, 'status': 'unavailable', 'forecast': None,
                'display': None,
                'unknown_jobs': [], 'denominators': {},
                'history_missing_reasons': {},
                'history_basis_sha256': None, 'semantic_sha256': None,
                'budget_evidence_status': 'unknown', **boundary,
                'error': self._workspace_public_text(exc),
            }

    @staticmethod
    def _campaign_spending(campaigns):
        """按完成份额估算整个批次的支出，缺记录时不输出伪精确的余额。"""
        rows = campaigns.get('campaigns') or []
        if not rows or campaigns.get('error'):
            return None, None
        cap_total = spent = 0.0
        has_cap = True
        try:
            for campaign in rows:
                budget = campaign.get('budget') or {}
                tasks = int(campaign.get('n_tasks') or 0)
                completed = int((campaign.get('states') or {}).get('completed') or 0)
                estimate = float(budget['estimated'])
                if not math.isfinite(estimate) or estimate < 0 or not 0 <= completed <= tasks:
                    return None, None
                if tasks:
                    spent += estimate * (completed / tasks)
                if budget.get('cap') in (None, ''):
                    has_cap = False
                else:
                    limit = float(budget['cap'])
                    if not math.isfinite(limit) or limit < 0:
                        return None, None
                    cap_total += limit
        except (KeyError, ValueError, TypeError, OverflowError):
            return None, None
        if not math.isfinite(spent) or not math.isfinite(cap_total):
            return None, None
        return round(spent, 2), (round(cap_total, 2) if has_cap else None)

    def _overview_projection(self, entries, campaigns, listing):
        """统计本轮有效台账，不把缺失的创建时间、预算上限当成 0 或无限。"""
        ledger_error = listing.get('error')
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=30)
        recent = dated = running = queued = total = 0
        for _, manifest in entries:
            if not isinstance(manifest, dict):
                continue
            total += 1
            state = manifest.get('state')
            running += int(state == 'RUNNING')
            queued += int(state in ('QUEUED', 'SUBMITTED', 'UPLOADED'))
            try:
                raw = str(manifest.get('created_at') or '')
                created = datetime.fromisoformat(
                    raw[:-1] + '+00:00' if raw.endswith('Z') else raw).astimezone(timezone.utc)
            except (TypeError, ValueError, OSError, OverflowError):
                continue
            if created <= now:
                dated += 1
                recent += int(created >= cutoff)
        spent, cap = self._campaign_spending(campaigns)
        try:
            stats = self._usage().usage_stats(
                entries, days=30, profile_cores_by_name=self._profile_cores())
            used = stats.get('core_hours')
            missing = len(stats.get('unknown') or [])
        except Exception:
            used, missing = None, None
        return {
            'ok': True, 'error': ledger_error, 'jobs_total': total,
            'excluded_count': listing['excluded_count'],
            'jobs_30d': recent if dated or not total else None,
            'jobs_undated': total - dated,
            # 兼容已发布的旧键；界面只用带有真实统计范围的新键。
            'core_hours_30d': spent, 'campaign_estimated_spent': spent,
            'used_core_hours_30d': used, 'usage_unknown_n': missing,
            'remaining_core_hours': round(cap - spent, 2) if cap is not None else None,
            'budget_cap': cap,
            'monitor': {
                'running': running, 'queued': queued, 'active': running + queued,
                'status': ('运行中' if running else '排队中' if queued else
                           '未知' if ledger_error else '空闲'),
            },
        }

    def overview_stats(self):
        """兼容独立调用；默认首页使用 dashboard_snapshot 中的同一份统计。"""
        try:
            entries, listing = self._job_listing_snapshot()
            return self._overview_projection(entries, self.campaign_list(), listing)
        except Exception as exc:
            return {'ok': False, 'jobs_30d': None, 'jobs_total': None, 'core_hours_30d': None,
                    'remaining_core_hours': None, 'budget_cap': None,
                    'monitor': {}, 'error': self._workspace_public_text(exc)}

    def usage_stats(self, days=30):
        """近 N 天实耗核时明细(诚实口径:RUNNING→终态时间戳 × 提交核数)。

        返回 {'ok','days','core_hours','jobs':[逐作业含 core_hours/basis/running],
        'jobs_counted','running_jobs','unknown':[缺数据作业+原因],'note','error'}。
        缺核数/缺时间戳的作业不计入总数、单列原因,绝不编数。
        """
        period = None
        try:
            value = str(30 if days in (None, '') else days).strip()
            if not value.isdecimal() or not 1 <= int(value) <= 36500:
                raise ValueError('统计时段必须为 1 至 36500 的整数天数')
            period = int(value)
            entries, listing = self._job_listing_snapshot()
            result = self._usage().usage_stats(
                entries, days=period, profile_cores_by_name=self._profile_cores())
            return {'ok': True, **result, 'error': None, **listing}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'days': period, 'core_hours': 0.0, 'jobs': [],
                    'jobs_counted': 0, 'running_jobs': 0, 'unknown': [], 'note': '',
                    'error': self._workspace_public_text(e)}
