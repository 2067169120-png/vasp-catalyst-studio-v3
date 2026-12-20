"""研究配方、反应预设及工作流模板。"""
from __future__ import annotations

import math
import os


class Campaigns:
    """研究配方、反应预设及工作流模板。"""
    # ── 通用反应预设(项目页 ΔG 台阶) ──────────────────────────────────────────
    def reaction_presets(self, scenario_key=None):
        """通用反应预设 → {'ok','presets':[{key,name,description}],'error'}(供 ΔG 台阶下拉)。"""
        try:
            presets = self._rx().list_presets()
            keys = list(presets)
            if scenario_key:
                sc = self._scenarios.get_scenario(str(scenario_key))
                keys = [key for key in (sc.get('reaction_presets') or []) if key in presets]
            out = [{'key': key, 'name': presets[key].get('name') or key,
                    'name_en': presets[key].get('name_en') or key,
                    'description': presets[key].get('description') or '',
                    'description_en': presets[key].get('description_en') or ''}
                   for key in keys]
            return {'ok': True, 'presets': out, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'presets': [], 'error': str(e)}

    # ── campaign 最小接线(仪表盘) ─────────────────────────────────────────────
    def campaign_list(self):
        """仪表盘批次(campaign)统计 → {'ok','available','campaigns':[...],'error'}。

        每个 campaign {name,dir,n_tasks,states:{completed,validated,accepted}(累计口径,
        completed⊇validated⊇accepted),budget:{estimated,cap}}。campaign 模块不可用/无批次
        → available=False 或空列表(前端据此隐藏区块)。全程 try/except 降级,绝不拖垮仪表盘。
        """
        try:
            try:
                cmp = self._cmp()
            except ImportError:
                return {'ok': True, 'available': False, 'campaigns': [], 'error': None}
            try:
                ui = self._config.get_ui_state()
            except Exception:                             # noqa: BLE001
                ui = {}
            dirs = list((ui or {}).get('campaign_dirs') or [])
            campaigns = []
            for cdir in dirs:
                try:
                    camp = cmp.load_campaign(cdir)
                    if camp is None:
                        continue
                    summary = cmp.progress_summary(camp)
                    acc = int(summary.get('accepted', 0) or 0)
                    val = int(summary.get('validated', 0) or 0) + acc
                    comp = int(summary.get('completed', 0) or 0) + val
                    meta = camp.get('meta') or {}
                    try:
                        bud = cmp.load_budget(cdir)
                        estimated = round(float(sum(
                            float(v or 0.0)
                            for v in (bud.get('estimates') or {}).values())), 2)
                        if not math.isfinite(estimated) or estimated < 0:
                            estimated = None
                    except Exception:                     # noqa: BLE001 预算未知不填零
                        estimated = None
                    campaigns.append({
                        'name': meta.get('title') or meta.get('id')
                        or os.path.basename(str(cdir)),
                        'dir': cdir,
                        'n_tasks': int(summary.get('total', 0) or 0),
                        'states': {'completed': comp, 'validated': val,
                                   'accepted': acc},
                        'budget': {'estimated': estimated,
                                   'cap': meta.get('budget_core_hours')},
                    })
                except Exception:                         # noqa: BLE001 单个坏 campaign 跳过
                    continue
            return {'ok': True, 'available': True, 'campaigns': campaigns,
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'available': False, 'campaigns': [], 'error': str(e)}

    # ══════════════════════════════════════════════════════════════════════════
    # 二、一键出图管线接线:活动模板 + 溶剂化复合物 + 出图偏好
    # ══════════════════════════════════════════════════════════════════════════
    @classmethod
    def _research_recipe_public_value(cls, value):
        """Recursively redact paths/secrets at the recipe browser boundary."""
        try:
            from vcstudio.project.catalysis_contracts import redact_sensitive
            projected = redact_sensitive(value)
            if isinstance(projected, str):
                return cls._workspace_public_text(projected, limit=4000)
            return projected
        except Exception:                                 # noqa: BLE001 fail closed
            return '[redacted-sensitive-value]'

    def research_recipe_catalog(self):
        """Return the built-in versioned recipe gallery without side effects."""
        try:
            result = self._rr().catalog()
            return self._research_recipe_public_value({
                'ok': True, **result, 'error_code': None, 'error': None,
            })
        except Exception:                                 # noqa: BLE001 public boundary
            return {
                'ok': False, 'schema': 'vcstudio.research-recipe-catalog/v1',
                'recipes': [], 'recipe_count': 0,
                'read_only': True, 'authorizes_execution': False,
                'error_code': 'research_recipe_catalog_unavailable',
                'error': 'Research recipe catalog is unavailable.',
            }

    def research_recipe_preview(self, recipe_id, recipe_version=None, request=None):
        """Return a path-free, read-only DAG; never create jobs or directories."""
        try:
            result = self._rr().preview(recipe_id, recipe_version, request)
            return self._research_recipe_public_value({
                'ok': True, 'preview': result, 'error_code': None, 'error': None,
            })
        except Exception:                                 # noqa: BLE001 do not echo untrusted input
            return {
                'ok': False, 'preview': None,
                'error_code': 'research_recipe_preview_invalid',
                'error': 'Research recipe preview request is invalid.',
                'read_only': True, 'authorizes_execution': False,
            }

    def campaign_templates(self):
        """计算活动模板清单 → {'ok','templates':[{key,name_zh,description,figures_scenario,
        n_stages,analyses}],'error'}(①结构建模 SAC 矩阵卡下拉)。"""
        try:
            tpl = self._ct().list_templates()
            out = [{'key': k, 'name_zh': v.get('name_zh', k),
                    'description': v.get('description', ''),
                    'figures_scenario': v.get('figures_scenario'),
                    'n_stages': v.get('n_stages', 0),
                    'analyses': list(v.get('analyses') or [])}
                   for k, v in tpl.items()]
            return {'ok': True, 'templates': out, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'templates': [], 'error': str(e)}

    def campaign_instantiate(self, template_key, matrix_spec, out_root, title=None):
        """据模板 + 体系矩阵生成全链 DAG(落 campaign)→ 入仪表盘发现表。

        返回 {'ok','campaign_dir','stages','n_jobs','estimate','figures_scenario','error'}。
        """
        try:
            root = (out_root or '').strip()
            if not root:
                return {'ok': False, 'campaign_dir': None, 'error': '未指定输出根目录'}
            spec = dict(matrix_spec or {})
            if not (spec.get('systems') or []):
                return {'ok': False, 'campaign_dir': None,
                        'error': '体系矩阵至少需要一个 system(体系/催化剂)'}
            res = self._ct().instantiate(str(template_key or ''), spec, root,
                                         title=(title or None))
            cdir = res.get('campaign_dir')
            if cdir:
                self._register_campaign_dir(cdir)
            return {'ok': True, 'campaign_dir': cdir, 'stages': res.get('stages') or {},
                    'n_jobs': res.get('n_jobs', 0), 'estimate': res.get('estimate') or {},
                    'figures_scenario': res.get('figures_scenario'), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'campaign_dir': None, 'error': str(e)}
