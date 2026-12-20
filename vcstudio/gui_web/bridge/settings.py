"""本地偏好、实验室策略、语言及工作模式。"""
from __future__ import annotations

import uuid

from .services import service_initializer

# 主题/视觉密度白名单；二者都只影响 UI，不参与任何科学数据或计算参数。
_THEMES = ('classic', 'paper', 'deep')
_DENSITIES = ('comfortable', 'standard', 'compact')


class Settings:
    """本地偏好、实验室策略、语言及工作模式。"""
    def _lab_policy_backend(self):
        from vcstudio.project import lab_policies

        return lab_policies

    @service_initializer
    def _lab_policy_selection_store(self):
        if self._lab_policy_store is None:
            self._lab_policy_store = self._lab_policy_backend().LabPolicySelectionStore()
        return self._lab_policy_store

    @staticmethod
    def _lab_policy_request(request):
        if not isinstance(request, dict):
            raise ValueError('policy request must be an object')
        allowed = {'policy_id', 'overrides', 'applicability'}
        unknown = sorted(set(request) - allowed)
        if unknown:
            raise ValueError('policy request contains unknown fields')
        return {
            'policy_id': request.get('policy_id'),
            'overrides': request.get('overrides'),
            'applicability': request.get('applicability'),
        }

    def lab_policy_catalog(self):
        try:
            result = self._lab_policy_backend().catalog()
            return self._analysis_workbench_public_value({
                'schema': self._LAB_POLICY_API_SCHEMA,
                'ok': True, 'catalog': result,
                'recommendation_only': True,
                'authorizes_submission': False,
                'error': None,
            })
        except Exception as exc:                         # noqa: BLE001 public seam
            return {
                'schema': self._LAB_POLICY_API_SCHEMA,
                'ok': False, 'catalog': None,
                'recommendation_only': True,
                'authorizes_submission': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def lab_policy_read(self):
        try:
            snapshot = self._lab_policy_selection_store().read()
            return self._analysis_workbench_public_value({
                'schema': self._LAB_POLICY_API_SCHEMA,
                **snapshot,
                'recommendation_only': True,
                'authorizes_submission': False,
            })
        except Exception as exc:                         # noqa: BLE001 public seam
            return {
                'schema': self._LAB_POLICY_API_SCHEMA,
                'ok': False, 'conflict': False, 'revision': None,
                'selection': None, 'recommendation_only': True,
                'authorizes_submission': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def lab_policy_preview(self, request):
        try:
            prepared = self._lab_policy_request(request)
            resolved = self._lab_policy_backend().resolve(
                prepared['policy_id'], prepared['overrides'],
                applicability=prepared['applicability'])
            snapshot = self._lab_policy_selection_store().read()
            return self._analysis_workbench_public_value({
                'schema': self._LAB_POLICY_API_SCHEMA,
                'ok': True, 'preview': resolved,
                'revision': snapshot['revision'],
                'current_selection': snapshot['selection'],
                'recommendation_only': True,
                'requires_user_confirmation': True,
                'authorizes_submission': False,
                'error': None,
            })
        except Exception as exc:                         # noqa: BLE001 public seam
            return {
                'schema': self._LAB_POLICY_API_SCHEMA,
                'ok': False, 'preview': None, 'revision': None,
                'current_selection': None,
                'recommendation_only': True,
                'requires_user_confirmation': True,
                'authorizes_submission': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def lab_policy_confirm(self, request, expected_revision, confirmed=False):
        try:
            prepared = self._lab_policy_request(request)
            result = self._lab_policy_selection_store().confirm(
                prepared['policy_id'], prepared['overrides'],
                applicability=prepared['applicability'],
                actor=self._LAB_POLICY_SERVER_ACTOR,
                confirmed=confirmed, expected_revision=expected_revision)
            return self._analysis_workbench_public_value({
                'schema': self._LAB_POLICY_API_SCHEMA,
                **result,
                'recommendation_only': True,
                'requires_user_confirmation': True,
                'authorizes_submission': False,
                'actor_attribution_only': True,
            })
        except Exception as exc:                         # noqa: BLE001 public seam
            return {
                'schema': self._LAB_POLICY_API_SCHEMA,
                'ok': False, 'conflict': False, 'revision': None,
                'selection': None, 'recommendation_only': True,
                'requires_user_confirmation': True,
                'authorizes_submission': False,
                'actor_attribution_only': True,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    # ── 设置页(config 读写 + keyring 状态;全走注入的 config/ai_analysis,可测) ─────────
    @staticmethod
    def _parse_ideal_window(lo, hi):
        """两个数(可留空)→ [lo, hi] 或 None。都空 → None;非法数字 → ValueError。"""
        def _num(x):
            s = str(x if x is not None else '').strip()
            return None if s == '' else float(s)
        a, b = _num(lo), _num(hi)
        if a is None and b is None:
            return None
        if a is None or b is None:
            raise ValueError('ideal_window 需同时给两个数字,或都留空')
        return [a, b]

    def _ui_defaults(self, ui):
        """ui 小节 → 外观/自动化设置(带默认值)。"""
        return {
            'theme': ui.get('theme') if ui.get('theme') in _THEMES else 'classic',
            'density': (ui.get('density')
                        if ui.get('density') in _DENSITIES else 'standard'),
            'autopilot': bool(ui.get('autopilot', False)),
            'poll_interval': int(ui.get('poll_interval', 10) or 10),
            'autopilot_continue': bool(ui.get('autopilot_continue', True)),
            'autopilot_fetch': bool(ui.get('autopilot_fetch', True)),
            'autopilot_report': bool(ui.get('autopilot_report', True)),
            'autopilot_campaigns': bool(ui.get('autopilot_campaigns', False)),
            'scenario': str(ui.get('scenario') or ''),
            'active_engine': str(ui.get('active_engine') or ''),
            'active_calculation': str(ui.get('active_calculation') or ''),
        }

    def settings_get(self):
        """设置页汇总读:LLM(不含密钥明文,仅 key_saved)/提示词/数据路径/外观自动化。"""
        try:
            cfg = self._config.load_config()
            llm = dict(cfg.get('llm') or {})
            ui = self._config.get_ui_state(cfg)
            iw = cfg.get('ideal_window')
            key_saved = False
            try:
                key_saved = self._ai().load_api_key() is not None
            except Exception:                             # noqa: BLE001 keyring 不可用 → 视作未设置
                key_saved = False
            preset = llm.get('prompt_preset')
            is_default = not (isinstance(preset, str) and preset.strip())
            context_result = self.settings_context_get()
            context = (context_result.get('context')
                       if context_result.get('ok') else None)
            ui_view = self._ui_defaults(ui)
            if isinstance(context, dict):
                scenario = context.get('scenario') or {}
                ui_view.update({
                    'scenario': str(scenario.get('key') or ''),
                    'active_engine': str(context.get('engine') or ''),
                    'active_calculation': str(context.get('calculation') or ''),
                })
            return {
                'ok': True, 'error': None,
                'llm': {'base_url': llm.get('base_url', '') or '',
                        'model': llm.get('model', '') or '',
                        'allow_external': bool(llm.get('allow_external', False)),
                        'key_saved': bool(key_saved)},   # 绝不回显密钥,仅掩码状态
                'prompt': {'text': preset if not is_default else self._ai().DEFAULT_PROMPT_PRESET,
                           'is_default': is_default},
                'paths': {'potcar_lib_root': cfg.get('potcar_lib_root', '') or '',
                          'lis_molecules_dir': cfg.get('lis_molecules_dir', '') or '',
                          'ideal_window': list(iw) if isinstance(iw, (list, tuple)) else []},
                'ui': ui_view,
                'workspace_context': context,
                'figures': {  # 出图偏好(期刊风格 / 自动出图 / 多面板)
                    'journal_style': (str(ui.get('journal_style') or 'nature').lower()
                                      if str(ui.get('journal_style') or 'nature').lower()
                                      in self._JOURNAL_STYLES else 'nature'),
                    'auto_figures': bool(ui.get('auto_figures', True)),
                    'multi_panel': bool(ui.get('multi_panel', True))},
            }
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def llm_save(self, base_url, model, allow_external=None):
        """保存 LLM 端点/模型(可选联网开关)到 config.llm(密钥不走这里)。"""
        try:
            cfg = self._config.load_config()
            llm = dict(cfg.get('llm') or {})
            llm['base_url'] = (base_url or '').strip()
            llm['model'] = (model or '').strip()
            if allow_external is not None:
                llm['allow_external'] = bool(allow_external)
            cfg['llm'] = llm
            self._config.save_config(cfg)
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def llm_key_save(self, key):
        """密钥进 keyring(经 ai_analysis.save_api_key),绝不落 config/yaml。"""
        try:
            k = (key or '').strip()
            if not k:
                return {'ok': False, 'error': 'API 密钥不能为空'}
            self._ai().save_api_key(k)
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def llm_key_status(self):
        """密钥是否已存(仅掩码状态,绝不回显)。"""
        try:
            return {'saved': self._ai().load_api_key() is not None}
        except Exception:                                 # noqa: BLE001
            return {'saved': False}

    def llm_test(self, base_url='', model='', transport=None):
        """测试连接:用当前(未保存的表单)端点/模型 + keyring 密钥发一个极小请求。"""
        try:
            res = self._ai().probe(base_url=(base_url or '').strip(),
                                   model=(model or '').strip(), transport=transport)
            return {'ok': bool(res.get('ok')), 'error': res.get('error')}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def prompt_get(self):
        """取生效中的分析提示词预设(config llm.prompt_preset,缺 → 内置默认)。"""
        try:
            llm = dict(self._config.load_config().get('llm') or {})
            preset = llm.get('prompt_preset')
            is_default = not (isinstance(preset, str) and preset.strip())
            return {'ok': True, 'error': None, 'is_default': is_default,
                    'text': preset if not is_default else self._ai().DEFAULT_PROMPT_PRESET}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'text': '', 'error': str(e)}

    def prompt_save(self, text):
        """保存自定义分析提示词到 config.llm.prompt_preset。"""
        try:
            if not (text or '').strip():
                return {'ok': False, 'error': '提示词不能为空'}
            cfg = self._config.load_config()
            llm = dict(cfg.get('llm') or {})
            llm['prompt_preset'] = text
            cfg['llm'] = llm
            self._config.save_config(cfg)
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def prompt_reset(self):
        """恢复默认:删除 config.llm.prompt_preset,返回内置默认文本。"""
        try:
            cfg = self._config.load_config()
            llm = dict(cfg.get('llm') or {})
            llm.pop('prompt_preset', None)
            cfg['llm'] = llm
            self._config.save_config(cfg)
            return {'ok': True, 'error': None, 'text': self._ai().DEFAULT_PROMPT_PRESET}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def paths_save(self, potcar_lib_root='', lis_molecules_dir='',
                   ideal_window_lo=None, ideal_window_hi=None):
        """保存数据路径(赝势库 / Li-S 分子库 / 理想窗口)到 config 对应键。"""
        try:
            iw = self._parse_ideal_window(ideal_window_lo, ideal_window_hi)
            cfg = self._config.load_config()
            cfg['potcar_lib_root'] = (potcar_lib_root or '').strip()
            cfg['lis_molecules_dir'] = (lis_molecules_dir or '').strip()
            if iw is None:
                cfg.pop('ideal_window', None)
            else:
                cfg['ideal_window'] = iw
            self._config.save_config(cfg)
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def theme_set(self, name):
        """三选主题即时生效(写 config ui.theme;非法值回落 classic)。"""
        try:
            n = str(name or '').strip().lower()
            if n not in _THEMES:
                n = 'classic'
            self._config.set_ui_state(theme=n)
            return {'ok': True, 'theme': n, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def density_set(self, name):
        """保存三档视觉密度；非法值拒绝写入，避免污染跨会话 UI 状态。"""
        try:
            n = str(name or '').strip().lower()
            if n not in _DENSITIES:
                return {'ok': False, 'density': 'standard',
                        'error': '不支持的视觉密度'}
            self._config.set_ui_state(density=n)
            return {'ok': True, 'density': n, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def autopilot_save(self, autopilot=None, poll_interval=None,
                       autopilot_continue=None, autopilot_fetch=None,
                       autopilot_report=None, autopilot_campaigns=None):
        """保存自动驾驶开关/间隔/子开关到 config ui.*(None 的字段不改)。"""
        try:
            kv = {}
            if autopilot is not None:
                kv['autopilot'] = bool(autopilot)
            if poll_interval is not None:
                pi = int(poll_interval)
                kv['poll_interval'] = pi if pi in (5, 10, 15) else 10
            if autopilot_continue is not None:
                kv['autopilot_continue'] = bool(autopilot_continue)
            if autopilot_fetch is not None:
                kv['autopilot_fetch'] = bool(autopilot_fetch)
            if autopilot_report is not None:
                kv['autopilot_report'] = bool(autopilot_report)
            if autopilot_campaigns is not None:
                kv['autopilot_campaigns'] = bool(autopilot_campaigns)
            self._config.set_ui_state(**kv)
            if self._pipeline_supervisor is not None:
                self._pipeline_supervisor.reconfigure()
                if kv.get('autopilot') is True:
                    self._pipeline_supervisor.wake()
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    # ── 研究场景(界面裁剪:显隐页面/卡片/图型/引擎/反应预设) ────────────────────
    @staticmethod
    def _scenario_view(sc):
        """场景 dict → 前端消费视图(JSON-safe;含显隐判定所需全部键)。"""
        return {
            'key': sc.get('key'), 'name': sc.get('name'),
            'description': sc.get('description'),
            'name_en': sc.get('name_en') or '',
            'description_en': sc.get('description_en') or '',
            'pages': list(sc.get('pages') or []),
            'cards': sc.get('cards') or {},
            'figure_preset_order': list(sc.get('figure_preset_order') or []),
            'reaction_presets': list(sc.get('reaction_presets') or []),
            'engines': list(sc.get('engines') or []),
            'defaults': sc.get('defaults') or {},
            'ai_context': sc.get('ai_context') or '',
            'primary': bool(sc.get('primary', False)),
            'task_keys': list(sc.get('task_keys') or []),
            'home_actions': list(sc.get('home_actions') or []),
        }

    def scenario_list(self):
        """全部内置研究场景(展示序)→ {'ok','scenarios':[view...],'error'}(首启场景选择模态用)。"""
        try:
            out = [self._scenario_view(s) for s in self._scenarios.list_scenarios()]
            return {'ok': True, 'scenarios': out, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'scenarios': [], 'error': str(e)}

    def _workspace_context_projection(self, snapshot):
        """Validate one stored tuple and return its canonical public projection."""
        rows = list(self._scenarios.list_scenarios())
        registry = {str(row.get('key') or ''): row for row in rows if row.get('key')}
        if not registry:
            raise RuntimeError('没有可用的工作模式')
        default_scenario = 'full' if 'full' in registry else next(iter(registry))
        requested_scenario = str(snapshot.get('scenario') or '').strip()
        scenario_key = (requested_scenario if requested_scenario in registry
                        else default_scenario)
        scenario = registry[scenario_key]

        registered = [self._normalize_engine_key(value)
                      for value in self._eng().available_engines()]
        registered = [value for value in registered if value]
        visible = [self._normalize_engine_key(value)
                   for value in (scenario.get('engines') or [])]
        allowed_engines = [value for value in registered if value in visible]
        if not allowed_engines:
            raise RuntimeError(f'工作模式「{scenario.get("name", scenario_key)}」没有可用引擎')
        default_engine = self._normalize_engine_key(
            (scenario.get('defaults') or {}).get('engine'))
        if default_engine not in allowed_engines:
            default_engine = ('vasp' if 'vasp' in allowed_engines else allowed_engines[0])
        requested_engine = self._normalize_engine_key(snapshot.get('engine'))
        engine = requested_engine if requested_engine in allowed_engines else default_engine

        allowed = self._engine_task_keys(engine, scenario)
        if not allowed:
            raise RuntimeError(
                f'工作模式「{scenario.get("name", scenario_key)}」与引擎 '
                f'{self._ENGINE_DISPLAY.get(engine, engine)} 没有共同计算类型')
        default_calculation = str(
            (scenario.get('defaults') or {}).get('active_calculation') or '')
        if default_calculation not in allowed:
            default_calculation = allowed[0]
        requested_calculation = str(snapshot.get('calculation') or '').strip()
        calculation = (requested_calculation if requested_calculation in allowed
                       else default_calculation)
        try:
            task = self._tc().get_task(calculation)
        except (AttributeError, KeyError):
            task = {}
        configured = {
            'scenario': bool(requested_scenario and requested_scenario == scenario_key),
            'engine': bool(requested_engine and requested_engine == engine),
            'calculation': bool(
                requested_calculation and requested_calculation == calculation),
        }
        return {
            'revision': int(snapshot.get('revision') or 0),
            'intent_id': snapshot.get('last_intent_id') or None,
            'scenario': self._scenario_view(scenario),
            'engine': engine,
            'calculation': calculation,
            'task_label': {
                'zh': task.get('name_zh') or calculation,
                'en': task.get('name_en') or calculation,
            },
            'capability': self._engine_capability_view(engine, scenario),
            'allowed': list(allowed),
            'configured': configured,
        }

    def _workspace_context_envelope(self, store_result):
        snapshot = store_result.get('context') or {}
        context = self._workspace_context_projection(snapshot)
        return {
            'ok': bool(store_result.get('ok')),
            'conflict': bool(store_result.get('conflict')),
            'replayed': bool(store_result.get('replayed')),
            'revision': context['revision'],
            'context': context,
            'error': store_result.get('error'),
        }

    def settings_context_get(self):
        """Return the single authoritative workflow/engine/calculation snapshot."""
        try:
            snapshot = self._workspace_context().read()
            return self._workspace_context_envelope({
                'ok': True, 'conflict': False, 'replayed': False,
                'context': snapshot, 'error': None,
            })
        except Exception as e:                            # noqa: BLE001 JSON-safe bridge envelope
            return {'ok': False, 'conflict': False, 'replayed': False,
                    'revision': None, 'context': None, 'error': str(e)}

    def settings_context_update(self, patch, expected_revision, intent_id):
        """CAS-update any subset while committing one fully validated tuple."""
        try:
            if not isinstance(patch, dict) or not patch \
                    or not set(patch).issubset({'scenario', 'engine', 'calculation'}):
                raise ValueError(
                    'patch must contain scenario, engine, and/or calculation only')
            if (not isinstance(expected_revision, int)
                    or isinstance(expected_revision, bool) or expected_revision < 0):
                raise ValueError('expected_revision 必须是非负整数')
            current_snapshot = self._workspace_context().read()
            current = self._workspace_context_projection(current_snapshot)

            scenario_key = current['scenario']['key']
            requested_scenario = patch.get('scenario')
            if requested_scenario is not None:
                if not isinstance(requested_scenario, str):
                    raise ValueError('scenario 必须是字符串')
                scenario_key = requested_scenario.strip()
            registry = {
                str(row.get('key') or ''): row
                for row in self._scenarios.list_scenarios() if row.get('key')
            }
            if scenario_key not in registry:
                raise ValueError(
                    f'未知工作模式 {scenario_key!r}；可选：{", ".join(sorted(registry))}')
            scenario = registry[scenario_key]
            scenario_changed = scenario_key != current['scenario']['key']

            registered = [self._normalize_engine_key(value)
                          for value in self._eng().available_engines()]
            visible = [self._normalize_engine_key(value)
                       for value in (scenario.get('engines') or [])]
            allowed_engines = [value for value in registered if value and value in visible]
            if not allowed_engines:
                raise ValueError(f'工作模式「{scenario.get("name", scenario_key)}」没有可用引擎')
            if 'engine' in patch:
                if not isinstance(patch['engine'], str):
                    raise ValueError('engine 必须是字符串')
                engine = self._normalize_engine_key(patch['engine'])
            elif scenario_changed:
                engine = self._normalize_engine_key(
                    (scenario.get('defaults') or {}).get('engine'))
            else:
                engine = current['engine']
            if engine not in allowed_engines:
                if 'engine' in patch:
                    raise ValueError(
                        f'计算引擎 {engine!r} 未注册或不适用于工作模式'
                        f'「{scenario.get("name", scenario_key)}」')
                engine = ('vasp' if 'vasp' in allowed_engines else allowed_engines[0])

            allowed = self._engine_task_keys(engine, scenario)
            if not allowed:
                raise ValueError('当前工作模式与引擎没有共同计算类型')
            if 'calculation' in patch:
                if not isinstance(patch['calculation'], str):
                    raise ValueError('calculation 必须是字符串')
                calculation = patch['calculation'].strip()
            elif scenario_changed:
                calculation = str(
                    (scenario.get('defaults') or {}).get('active_calculation') or '')
            else:
                calculation = current['calculation']
            if calculation not in allowed:
                if 'calculation' in patch:
                    raise ValueError(
                        f'计算类型 {calculation!r} 不适用于「{scenario.get("name", "")} / '
                        f'{self._ENGINE_DISPLAY.get(engine, engine)}」')
                preferred = str(
                    (scenario.get('defaults') or {}).get('active_calculation') or '')
                calculation = preferred if preferred in allowed else allowed[0]

            stored = self._workspace_context().compare_and_swap(
                {'scenario': scenario_key, 'engine': engine,
                 'calculation': calculation},
                expected_revision=expected_revision, intent_id=intent_id)
            return self._workspace_context_envelope(stored)
        except Exception as e:                            # noqa: BLE001 JSON-safe bridge envelope
            authoritative = self.settings_context_get()
            return {
                'ok': False, 'conflict': False, 'replayed': False,
                'revision': authoritative.get('revision'),
                'context': authoritative.get('context'), 'error': str(e),
            }

    def _legacy_workspace_context_update(self, patch, expected_revision=None,
                                         intent_id=None):
        """Compatibility seam; production browser code uses context_update."""
        if expected_revision is None:
            current = self.settings_context_get()
            if not current.get('ok'):
                return current
            expected_revision = current['revision']
        token = intent_id or f'legacy:{uuid.uuid4().hex}'
        return self.settings_context_update(patch, expected_revision, token)

    def scenario_get(self):
        result = self.settings_context_get()
        context = result.get('context') or {}
        configured = context.get('configured') or {}
        return {
            **result,
            'configured': bool(configured.get('scenario')),
            'scenario': context.get('scenario'),
        }

    def scenario_set(self, key, expected_revision=None, intent_id=None):
        result = self._legacy_workspace_context_update(
            {'scenario': key}, expected_revision, intent_id)
        context = result.get('context') or {}
        scenario = context.get('scenario')
        return {**result, 'key': scenario.get('key') if scenario else None,
                'scenario': scenario}

    def calculation_get(self):
        result = self.settings_context_get()
        context = result.get('context') or {}
        configured = context.get('configured') or {}
        return {
            **result,
            'configured': bool(configured.get('calculation')),
            'engine': context.get('engine'),
            'active_calculation': context.get('calculation') or '',
            'allowed': list(context.get('allowed') or []),
        }

    def calculation_set(self, key, expected_revision=None, intent_id=None):
        result = self._legacy_workspace_context_update(
            {'calculation': key}, expected_revision, intent_id)
        context = result.get('context') or {}
        return {
            **result,
            'engine': context.get('engine'),
            'active_calculation': context.get('calculation'),
            'allowed': list(context.get('allowed') or []),
        }

    # ── 界面语言(i18n:zh 基准 + en 回落) ──────────────────────────────────────
    def lang_get(self):
        """当前界面语言 + 可选语言列表 → {'ok','lang','available','error'}。"""
        try:
            try:
                cfg = self._config.load_config()
            except Exception:                             # noqa: BLE001
                cfg = {}
            return {'ok': True, 'lang': self._i18n.current_lang(cfg),
                    'available': self._i18n.available_langs(), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'lang': 'zh', 'available': [], 'error': str(e)}

    def lang_set(self, lang):
        """切换界面语言(写 config ui.lang);前端据返回值重拉 i18n_dict 换文案。"""
        try:
            lg = (lang or '').strip() or 'zh'
            normalize = getattr(self._i18n, 'normalize_lang', None)
            if callable(normalize):
                lg = normalize(lg)
            self._i18n.set_lang(lg)
            return {'ok': True, 'lang': lg, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def i18n_dict(self, lang):
        """Return keyed target and zh-source dictionaries for one UI locale."""
        try:
            lg = (lang or '').strip() or 'zh'
            bundle = getattr(self._i18n, 'export_bundle_for_js', None)
            if callable(bundle):
                payload = dict(bundle(lg))
                lg = payload.get('lang') or lg
                target = payload.get('dict') or {}
                source = payload.get('source') or {}
            else:                                       # compatibility seam
                target = self._i18n.export_for_js(lg)
                source = self._i18n.export_for_js('zh')
            return {'ok': True, 'lang': lg, 'dict': target,
                    'source': source, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'lang': lang, 'dict': {}, 'source': {},
                    'error': str(e)}
