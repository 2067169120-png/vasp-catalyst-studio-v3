"""项目生命周期、本地结果导入及吸附能项目管理。"""
from __future__ import annotations

import copy
import os
import re
import time
import uuid

from .services import service_initializer


class Projects:
    """项目生命周期、本地结果导入及吸附能项目管理。"""
    def proj_import_scan(self, source_root):
        """递归预检本地已算 VASP 结果（纯只读，不落盘）。

        返回每个计算目录的能量来源、多证据收敛判定、建议角色和可执行下一步。
        不要在扫描阶段写 job.yaml，用户可先修正角色/任务类型再提交。
        """
        try:
            root = str(source_root or '').strip()
            if not root:
                return {'ok': False, 'source_root': '', 'candidates': [],
                        'summary': {}, 'suggested_name': '', 'error': '请先选择结果根目录'}
            result = dict(self._ri().scan_folder(root) or {})
            if (result.get('ok') is not True or result.get('error')
                    or not isinstance(result.get('candidates'), list)):
                raise ValueError(result.get('error') or '未获得有效的扫描结果，请重新检查文件夹。')
            result.setdefault('source_root', root)
            result.setdefault('candidates', [])
            result.setdefault('summary', {})
            result.setdefault('suggested_name', os.path.basename(os.path.normpath(root)))
            result['error'] = None
            return result
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'source_root': str(source_root or ''),
                    'candidates': [], 'summary': {}, 'suggested_name': '', 'error': str(e)}

    def proj_import_commit(self, source_root, out_root, project_name, selections):
        """把预检后选中的结果复制到受管项目，生成 manifest 并登记台账。

        后端会重新扫描并校验 ``path/role/task_type/manual_confirm``，不信任
        前端缓存的 DONE 结论；源目录始终只读。
        """
        try:
            source = str(source_root or '').strip()
            target = str(out_root or '').strip()
            name = str(project_name or '').strip()
            if not source:
                raise ValueError('未选择结果根目录')
            if not target:
                raise ValueError('未选择导入后的项目保存位置')
            if not name:
                raise ValueError('请填写项目名')
            if not isinstance(selections, (list, tuple)) or not all(
                    isinstance(x, dict) for x in selections):
                raise ValueError('导入清单格式不正确，请重新检查文件夹。')
            items = [dict(x) for x in selections]
            if not any(x.get('selected', True) and x.get('role') != 'ignore' for x in items):
                raise ValueError('至少选择一个可导入的结果')
            result = dict(self._ri().commit_import(
                source, target, name, items,
                adsorption_mod=self._adsorption, ledger_mod=self._ledger,
                manifest_mod=self._manifest) or {})
            if result.get('ok') is not True or result.get('error'):
                if result.get('ok') is False and result.get('error'):
                    raise ValueError(result['error'])
                return {'ok': False, 'project_id': None, 'name': None,
                        'imported_count': 0, 'summary': {}, 'unconfirmed': True,
                        'error': '未获得明确的导入结果，请先检查项目登记和目标文件夹。'}
            if isinstance(result.get('project'), dict):
                # The import service staged the complete document before publishing it.
                # Never rewrite a registered project from an earlier, in-memory copy.
                project_root = result['project'].get('root') or os.path.join(target, name)
                # 已算结果导入后不再要求用户额外点一次“生成报告”。只有全部成员
                # 已完成且本地证据可读时才立即出报告；最终门禁未过则出诊断版。
                try:
                    states = self._member_states(result['project'])
                    if states and self._project_all_done(states):
                        project_path = (result.get('project_path')
                                        or os.path.join(project_root, 'project.yaml'))
                        summary = self._adsorption.delta_e_rows(result['project'])
                        eligible, reason = self._final_report_gate(
                            result['project'], summary)
                        report_dir = os.path.join(project_root, 'report')
                        report_formats = self._available_report_formats()
                        generated = self._proj_report_bundle_for_path(
                            project_path, report_dir,
                            report_formats, final=True,
                            stem=f'{name}_吸附能评估报告')
                        result['auto_report'] = generated
                        actual_kind = str(
                            generated.get('scientific_status')
                            or generated.get('kind') or '').strip().lower()
                        actual_reason = str(
                            generated.get('gate_reason') or reason or '')
                        if actual_kind != 'final':
                            result['auto_report_reason'] = actual_reason
                            if generated.get('ok'):
                                # Compatibility response key; the canonical
                                # diagnostic record now lives at autopilot_report.
                                result['auto_report_blocked'] = generated.get('marker')
                except Exception as exc:                 # noqa: BLE001 导入成功不因报告降级而回滚
                    result['auto_report'] = self._report_failure_envelope(exc)
            result.setdefault('imported', [])
            result.setdefault('summary', {})
            project = result.get('project') if isinstance(
                result.get('project'), dict) else None
            locator = str(result.get('project_path') or '')
            project_id = (self._workspace_project_id(locator, project)
                          if project is not None and locator else None)
            public = {
                'ok': bool(result.get('ok')),
                'project_id': project_id,
                'name': str((project or {}).get('name') or name or '') or None,
                'imported_count': len(result.get('imported') or []),
                'summary': result.get('summary') or {},
                'warnings': list(result.get('warnings') or []),
                'blocking_reasons': list(result.get('blocking_reasons') or []),
                'auto_report': result.get('auto_report'),
                'auto_report_reason': result.get('auto_report_reason'),
                'auto_report_blocked': result.get('auto_report_blocked'),
                'error': None,
            }
            if project_id and project is not None:
                return self._project_locator_projection(public, [{
                    'project_id': project_id,
                    'path': self._canonical_project_path(locator),
                    'project': project,
                }])
            return self._project_public_result(public)
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'project_id': None, 'name': None,
                    'imported_count': 0, 'summary': {},
                    'error': self._workspace_public_text(e)}

    # -- Phase 3 project clone / move / copied-folder adoption -------------
    @service_initializer
    def _project_lifecycle_backend(self):
        if self._project_lifecycle_service is None:
            from vcstudio.project.project_lifecycle import ProjectLifecycleService
            registry_path = getattr(self._adsorption, 'default_registry_path', None)
            if not callable(registry_path):
                raise RuntimeError('Project registry location is unavailable')
            ledger_path = getattr(self._ledger, 'default_ledger_path', None)
            self._project_lifecycle_service = ProjectLifecycleService(
                registry_path(),
                ledger_path=(ledger_path() if callable(ledger_path) else None))
        return self._project_lifecycle_service

    def _project_lifecycle_prune(self):
        now = time.monotonic()
        for store in (self._project_lifecycle_selections,
                      self._project_lifecycle_plans):
            expired = [key for key, item in store.items()
                       if now - float(item.get('created_at') or 0) > 900]
            for key in expired:
                store.pop(key, None)
            overflow = max(0, len(store) - 64)
            if overflow:
                oldest = sorted(
                    store,
                    key=lambda key: float(store[key].get('created_at') or 0),
                )[:overflow]
                for key in oldest:
                    store.pop(key, None)

    @staticmethod
    def _project_lifecycle_leaf(value):
        name = str(value or '').strip()
        if (not name or name in {'.', '..'} or len(name) > 96
                or name.endswith((' ', '.'))
                or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)):
            raise ValueError('Destination folder name is invalid')
        reserved = {'CON', 'PRN', 'AUX', 'NUL',
                    *(f'COM{i}' for i in range(1, 10)),
                    *(f'LPT{i}' for i in range(1, 10))}
        if name.split('.', 1)[0].upper() in reserved:
            raise ValueError('Destination folder name is reserved by Windows')
        return name

    def _project_lifecycle_registered_source(self, project_id):
        record = self._resolve_project_id(project_id)
        return self._call_with_project_bindings(
            [record], lambda: record['path'])

    def proj_lifecycle_select(self, kind):
        """Create an opaque, short-lived server selection for lifecycle use.

        The browser never receives the selected absolute path.  In particular,
        copied-folder adoption can only inspect a folder returned by the native
        server-side picker; a browser-supplied identity or locator is ignored.
        """
        selection_kind = str(kind or '').strip().lower()
        allowed = {'adopt_source', 'clone_destination', 'move_destination'}
        if selection_kind not in allowed:
            return {'ok': False, 'selection_token': None, 'selection': None,
                    'error': 'Unsupported project lifecycle selection'}
        try:
            picked = self.pick_dir()
            path = str((picked or {}).get('path') or '').strip()
            if not path:
                return {'ok': False, 'cancelled': True, 'selection_token': None,
                        'selection': None, 'error': None}
            canonical = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
            if not os.path.isdir(canonical):
                raise ValueError('The selected folder is unavailable')
            contains_project = os.path.isfile(os.path.join(canonical, 'project.yaml'))
            if selection_kind == 'adopt_source' and not contains_project:
                raise ValueError('The selected folder does not contain project.yaml')
            token = uuid.uuid4().hex
            label = os.path.basename(os.path.normpath(canonical)) or 'Selected folder'
            label = re.sub(r'[\x00-\x1f]+', '', label)[:80] or 'Selected folder'
            with self._project_lifecycle_lock:
                self._project_lifecycle_prune()
                self._project_lifecycle_selections[token] = {
                    'kind': selection_kind, 'path': canonical, 'label': label,
                    'contains_project': contains_project,
                    'created_at': time.monotonic(),
                }
            return {
                'ok': True,
                'cancelled': False,
                'selection_token': token,
                'selection': {'label': label,
                              'contains_project': contains_project},
                'error': None,
            }
        except Exception as e:                            # noqa: BLE001 JSON-safe bridge
            return {'ok': False, 'cancelled': False, 'selection_token': None,
                    'selection': None,
                    'error': self._workspace_public_text(e) or
                             'Project folder selection failed'}

    def proj_lifecycle_preflight(self, action, project_id=None,
                                 selection_token=None, target_name=None,
                                 identity_mode='remint'):
        """Return a path-free dry-run and an opaque one-use operation token."""
        lifecycle_action = str(action or '').strip().lower()
        token = str(selection_token or '').strip().lower()
        if lifecycle_action not in {'clone', 'move', 'adopt'}:
            return {'ok': False, 'ready': False, 'operation_token': None,
                    'conflicts': [], 'warnings': [],
                    'error': 'Unsupported project lifecycle action'}
        if not re.fullmatch(r'[a-f0-9]{32}', token):
            return {'ok': False, 'ready': False, 'operation_token': None,
                    'conflicts': [], 'warnings': [],
                    'error': 'The server folder selection is missing or expired'}
        try:
            with self._project_lifecycle_lock:
                self._project_lifecycle_prune()
                selection = copy.deepcopy(
                    self._project_lifecycle_selections.get(token))
            expected_kind = ('adopt_source' if lifecycle_action == 'adopt'
                             else f'{lifecycle_action}_destination')
            if not selection or selection.get('kind') != expected_kind:
                raise ValueError('The server folder selection is missing or expired')
            backend = self._project_lifecycle_backend()
            if lifecycle_action == 'adopt':
                mode = str(identity_mode or 'remint').strip().lower()
                if mode not in {'remint', 'preserve'}:
                    raise ValueError('Identity mode must be remint or preserve')
                plan = backend.preflight_adopt(selection['path'], mode)
            else:
                record = self._resolve_project_id(project_id)
                leaf = self._project_lifecycle_leaf(target_name)
                destination = os.path.join(selection['path'], leaf)
                plan = self._call_with_project_bindings(
                    [record],
                    lambda: (
                        backend.preflight_clone(record['path'], destination)
                        if lifecycle_action == 'clone'
                        else backend.preflight_move(record['path'], destination)))
            public = plan.public_summary()
            public['selection'] = {'label': selection.get('label') or 'Selected folder'}
            public['operation_token'] = None
            if plan.ready:
                operation_token = uuid.uuid4().hex
                with self._project_lifecycle_lock:
                    self._project_lifecycle_prune()
                    self._project_lifecycle_plans[operation_token] = {
                        'plan': plan, 'created_at': time.monotonic(),
                    }
                public['operation_token'] = operation_token
            return public
        except Exception as e:                            # noqa: BLE001 dry-run never raises to JS
            return {
                'ok': False, 'ready': False, 'action': lifecycle_action,
                'operation_token': None, 'project': None, 'target': None,
                'identity_mode': (str(identity_mode or '').strip().lower() or None),
                'impact': None, 'conflicts': [], 'warnings': [],
                'error': self._workspace_public_text(e) or
                         'Project lifecycle preflight failed',
            }

    def proj_lifecycle_apply(self, operation_token):
        """Consume one server-held plan; no browser path or identity is accepted."""
        token = str(operation_token or '').strip().lower()
        if not re.fullmatch(r'[a-f0-9]{32}', token):
            return {'ok': False, 'action': None, 'project': None,
                    'error_code': 'operation_token_invalid',
                    'requires_manual_recovery': False,
                    'error': 'The lifecycle preflight is missing or expired'}
        with self._project_lifecycle_lock:
            self._project_lifecycle_prune()
            stored = self._project_lifecycle_plans.pop(token, None)
        if not stored:
            return {'ok': False, 'action': None, 'project': None,
                    'error_code': 'operation_token_expired',
                    'requires_manual_recovery': False,
                    'error': 'The lifecycle preflight is missing, expired, or already used'}
        plan = stored['plan']
        try:
            result = self._project_lifecycle_backend().apply(plan)
            project = result.get('project') if isinstance(result, dict) else None
            locator = str((result or {}).get('project_path') or '')
            if not isinstance(project, dict) or not locator:
                raise RuntimeError('Lifecycle service returned an invalid result')
            project_id = self._workspace_project_id(locator, project)
            return {
                'ok': True,
                'action': plan.action,
                'project': {
                    'id': project_id,
                    'project_id': project_id,
                    'name': str(project.get('name') or ''),
                },
                'identity_mode': plan.identity_mode,
                'registry_updated': True,
                'jobs_ledger_updated': True,
                'jobs_updated': int(result.get('jobs_updated') or 0),
                'error_code': None,
                'requires_manual_recovery': False,
                'error': None,
            }
        except Exception as e:                            # noqa: BLE001 one-use failure envelope
            code = str(getattr(e, 'code', '') or 'lifecycle_apply_failed')
            return {
                'ok': False, 'action': getattr(plan, 'action', None),
                'project': None, 'identity_mode': getattr(plan, 'identity_mode', None),
                'registry_updated': False, 'jobs_ledger_updated': False,
                'jobs_updated': 0, 'error_code': code,
                'requires_manual_recovery': code == 'partial_rollback',
                'error': self._workspace_public_text(e) or
                         'Project lifecycle operation failed',
            }

    def proj_list(self):
        """Return the path-free public projection of the private registry."""
        return self._project_list_projection(self._read_project_registry())

    def _read_project_registry(self, manifests=None):
        try:
            return self._project_registry_snapshot(manifests=manifests)
        except Exception:                                 # noqa: BLE001 public registry seam
            return None

    def proj_overview(self):
        """Use one registry read and one member cache for the picker and progress panel."""
        manifests = {}
        registry = self._read_project_registry(manifests)
        return {
            'listing': self._project_list_projection(registry),
            'pipeline': self._pipeline_projection(registry, manifests=manifests),
        }

    @staticmethod
    def _project_list_projection(snapshot):
        if snapshot is None:
            return {'projects': [], 'status': 'unavailable',
                    'error': 'The registered project list is unavailable.'}
        ambiguous = len(snapshot['duplicate_ids'])
        unreadable = len(snapshot['failures'])
        error = None
        if ambiguous or unreadable:
            error = (
                f'{ambiguous} ambiguous and {unreadable} unreadable registered '
                'project identities were excluded.')
        rows = snapshot['public_rows']
        return {'projects': rows, 'error': error,
                'status': 'degraded' if error else 'ready',
                'excluded_count': snapshot['registered_total'] - len(rows)}

    def proj_create(self, name, slab_path, config_paths, incar_path, gas_path,
                    out_root):
        """批量生成 清洁表面 + 构型族 +(可选)气相参考(镜像 project_tab._on_generate)。

        前置校验照抄 _on_generate;lib_root 从 config 读(失败静默)。坏构型隔离语义在
        adsorption 层已就位(create_project 的 errors 只记不拖垮全组)→ 此处把 build 警告
        与构型 errors 一并透传进 warnings,不整体失败;advisories 转成 "[级别] 文案" 列表
        (project_tab 展示口径)。gas_path 空 → ref_poscar=None(镜像可选气相参考)。
        """
        try:
            name = (name or '').strip()
            slab = (slab_path or '').strip()
            incar = (incar_path or '').strip()
            gas = (gas_path or '').strip()
            root = (out_root or '').strip()
            configs = [str(p).strip() for p in (config_paths or []) if str(p).strip()]
            errs = []
            if not name:
                errs.append('未填项目名')
            if not root:
                errs.append('未选输出根目录')
            if not slab or not os.path.isfile(slab):
                errs.append('清洁表面 POSCAR 不存在')
            if not incar or not os.path.isfile(incar):
                errs.append('共享 INCAR 不存在')
            if not configs:
                errs.append('至少添加一个吸附构型')
            if gas and not os.path.isfile(gas):
                errs.append('气相参考文件不存在')
            if errs:
                return {'ok': False, 'project_id': None, 'name': None,
                        'advisories': [], 'warnings': [],
                        'error': self._workspace_public_text(';'.join(errs))}
            lib = ''
            try:
                lib = self._config.load_config().get('potcar_lib_root', '') or ''
            except Exception:                             # noqa: BLE001
                pass
            res = self._adsorption.create_project(
                os.path.join(root, name), name,
                clean_poscar=slab, config_poscars=configs,
                incar_path=incar, ref_poscar=(gas or None),
                lib_root=(lib or None), work_mode='lis')
            advisories = [f'[{pri}·{aname}] {msg}'
                          for pri, aname, msg in (res.get('advisories') or [])]
            warnings = []
            for member, _d, wlist in (res.get('generated') or []):
                for w in (wlist or []):
                    warnings.append(f'{member}:{w}')
            for member, msg in (res.get('errors') or []):
                warnings.append(f'{member}:{msg}')
            project = res.get('project') if isinstance(res.get('project'), dict) else None
            locator = str(res.get('project_path') or '')
            project_id = (self._workspace_project_id(locator, project)
                          if project is not None and locator else None)
            return self._project_public_result({
                'ok': bool(res.get('ok')),
                'project_id': project_id,
                'name': str((project or {}).get('name') or name or '') or None,
                'advisories': advisories, 'warnings': warnings, 'error': None,
            })
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'project_id': None, 'name': None,
                    'advisories': [], 'warnings': [],
                    'error': self._workspace_public_text(e)}

    def proj_delta(self, project_id):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(rows=[], note='')
        result = self._call_with_project_bindings(
            [record], lambda: self._proj_delta_for_path(record['path']),
            failure={'rows': [], 'note': ''})
        return self._project_public_result(result)

    def _proj_delta_for_path(self, path):
        """项目 ΔE 汇总(镜像 project_tab._on_delta)。

        rows 忠实透传 delta_e_rows 的字段(name/state/e_config/delta_e/note);ΔE 门控语义
        原样——任一成员未 DONE 时对应行 delta_e=None 且 note 明说缺谁。note 顶层汇总清洁
        表面/气相参考状态(镜像 _on_delta 头部两行)。
        """
        try:
            proj = self._load_project_for_path((path or '').strip())
            if proj is None:
                return {'ok': False, 'rows': [], 'note': '',
                        'error': '项目不存在或 project.yaml 已被移动'}
            s = self._adsorption.delta_e_rows(proj)
            slab_state, e_slab = s['slab']
            ref_state, e_ref = s['ref']
            def public_reference_job(raw_job):
                if not isinstance(raw_job, str) or not raw_job.strip():
                    return None
                try:
                    manifest = self._manifest.load_manifest(raw_job) or {}
                except Exception:                       # noqa: BLE001 opaque fallback
                    manifest = {}
                return self._workspace_job_id(raw_job, manifest)

            rows = [{'name': r['name'], 'state': r['state'],
                     'e_config': r['e_config'], 'delta_e': r['delta_e'],
                     'note': r['note'], 'species': r.get('species'),
                     'reference_species': r.get('reference_species'),
                     'e_ref': r.get('e_ref'),
                     'reference_job': public_reference_job(
                         r.get('reference_job')),
                     'reference_source': r.get('reference_source'),
                     'reference_state': r.get('reference_state'),
                     'reference_valid': r.get('reference_valid'),
                     'reference_note': r.get('reference_note'),
                     'method_check': r.get('method_check'),
                     'method_warnings': r.get('method_warnings') or [],
                     'dd_e': r.get('dd_e'),
                     'is_most_stable': bool(r.get('is_most_stable'))}
                    for r in (s.get('rows') or [])]
            parts = [f'清洁表面:{slab_state}']
            if s.get('reference_mode') == 'species':
                parts.append(f'逐物种参考:{len(s.get("species_refs") or {})} 个')
            else:
                parts.append(f'气相参考:{ref_state}' if s.get('has_ref')
                             else '未设气相参考')
            final_eligible, final_reason = self._final_report_gate(proj, s)
            return {'ok': True, 'rows': rows, 'note': ';'.join(parts),
                    'reference_mode': s.get('reference_mode', 'none'),
                    'species_refs': s.get('species_refs') or {},
                    'dataset_groups': s.get('dataset_groups') or [],
                    'method_consistency': s.get('method_consistency') or {},
                    'slab': {'state': slab_state, 'energy': e_slab},
                    'ref': {'state': ref_state, 'energy': e_ref,
                            'has_ref': bool(s.get('has_ref'))},
                    'final_report_eligible': final_eligible,
                    'final_report_reason': final_reason,
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'rows': [], 'note': '', 'error': str(e)}

    def proj_export_csv(self, project_id, save_to):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(file=None)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._proj_export_csv_for_path(record['path'], save_to),
            failure={'file': None})
        return self._project_public_result(result)

    def _proj_export_csv_for_path(self, path, save_to):
        """ΔE 表导出 CSV(镜像 project_tab._on_export;utf-8-sig 语义在 adsorption 层)。"""
        try:
            proj = self._load_project_for_path((path or '').strip())
            if proj is None:
                return {'ok': False, 'file': None,
                        'error': '项目不存在或 project.yaml 已被移动'}
            out = (save_to or '').strip()
            if not out:
                return {'ok': False, 'file': None, 'error': '未指定导出路径'}
            s = self._adsorption.delta_e_rows(proj)
            result = self._adsorption.export_csv(proj, s, out)
            return {'ok': True, 'file': str(result), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'file': None, 'error': str(e)}
