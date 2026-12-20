"""引擎能力、任务与输入预览。"""
from __future__ import annotations

import copy
import hashlib
import os
import tempfile
import time

from vcstudio.shared.digests import sha256_file as _sha256_file

from .science import _norm_calc_type


class Engines:
    """引擎能力、任务与输入预览。"""
    # ── 多引擎适配(生成页引擎选择器) ──────────────────────────────────────────
    _ENGINE_DISPLAY = {'vasp': 'VASP', 'cp2k': 'CP2K', 'gaussian': 'Gaussian',
                       'castep': 'CASTEP'}

    _ENGINE_ALIASES = {
        'g16': 'gaussian', 'g09': 'gaussian', 'gaussian16': 'gaussian',
        'materials_studio': 'castep', 'materials studio': 'castep',
        'ms': 'castep', 'castep/ms': 'castep',
    }

    # 这是 Web/API 能力合同，不替代引擎实现。界面只据此展示已经接通“生成→登记→
    # 提交→回收→能量/收敛解析”的任务和字段，避免把 VASP 专用选项套到其它软件。
    _ENGINE_CAPABILITIES = {
        'vasp': {
            'support_level': 'full',
            'support_label': '完整工作流',
            'summary': '主引擎；覆盖完整 VASP 任务目录、四件套、托管与结果工具。',
            'generic_tasks': None,       # None = 取当前工作模式的完整 task_keys
            'boundaries': ['periodic', 'molecule'],
            'fields': ['poscar', 'incar', 'potcar_library', 'calc_type'],
            'input_contract': 'POSCAR / INCAR / POTCAR / KPOINTS',
            'result_contract': '按 VASP 任务自动回收 OUTCAR、OSZICAR、vasprun.xml 等关键产物',
            'limitations': [],
        },
        'cp2k': {
            'support_level': 'file_workflow',
            'support_label': '文件级工作流',
            'summary': '生成 cp2k.inp、登记提交并解析 cp2k.out；软件与 GTH 数据文件需自备。',
            'generic_tasks': ['relax', 'static', 'freq'],
            'boundaries': ['periodic', 'molecule'],
            'fields': ['poscar', 'task', 'functional', 'dispersion', 'cutoff_ry',
                       'rel_cutoff_ry', 'kpoints', 'basis_set_file', 'potential_file',
                       'periodic', 'spin', 'charge', 'multiplicity'],
            'input_contract': 'POSCAR → cp2k.inp',
            'result_contract': 'cp2k.out（总能与收敛状态）',
            'limitations': [
                'CUTOFF 是 GTH 密度网格截断（Ry），不能从 VASP ENCUT 换算。',
                '当前通用适配只开放结构优化、单点能和频率；绝对能量不可跨引擎比较。',
            ],
        },
        'gaussian': {
            'support_level': 'file_workflow',
            'support_label': '分子文件级工作流',
            'summary': '孤立分子专用；生成 .gjf、登记提交并解析 .log。',
            # 设置页只保留三种通用意图；TD/IRC/扫描/NMR/TS 等在 Gaussian 专属面板
            # 的唯一任务下拉中选择，避免两个任务选择器互相覆盖。
            'generic_tasks': ['relax', 'static', 'freq'],
            'boundaries': ['molecule'],
            'fields': ['molecule', 'gaussian_task', 'functional', 'basis', 'dispersion',
                       'solvent', 'charge', 'multiplicity', 'resources'],
            'input_contract': '分子结构 → Gaussian .gjf',
            'result_contract': 'Gaussian .log（能量、收敛与频率证据）',
            'limitations': [
                '仅支持孤立分子/团簇；周期 slab 或 bulk 必须改用 VASP、CP2K 或 CASTEP。',
                'VASP 平面波/PAW 与 Gaussian 高斯基组的绝对能量不可直接比较。',
            ],
        },
        'castep': {
            'support_level': 'file_workflow',
            'support_label': '文件级工作流',
            'summary': '生成 .cell/.param、登记提交并解析 .castep；CASTEP 许可与赝势需自备。',
            'generic_tasks': ['relax', 'static', 'freq'],
            'boundaries': ['periodic'],
            'fields': ['poscar', 'task', 'functional', 'dispersion', 'cutoff_ev',
                       'kpoints', 'periodic', 'spin', 'charge', 'multiplicity'],
            'input_contract': 'POSCAR → CASTEP .cell + .param',
            'result_contract': '.castep（总能与收敛状态）',
            'limitations': [
                '当前通用适配只开放结构优化、单点能和频率。',
                'CASTEP 赝势与 VASP PAW 不同；截断能需独立收敛，绝对能量不可跨引擎比较。',
            ],
        },
    }

    _GENERIC_TASK_NAMES = {
        'relax': '结构优化', 'static': '单点能', 'freq': '频率分析',
    }

    @classmethod
    def _normalize_engine_key(cls, engine):
        key = str(engine or '').strip().lower()
        return cls._ENGINE_ALIASES.get(key, key)

    def _engine_task_keys(self, engine, scenario=None):
        """引擎在当前工作模式真正可走通的“本次计算”交集。"""
        key = self._normalize_engine_key(engine)
        cap = self._ENGINE_CAPABILITIES.get(key) or {}
        generic = cap.get('generic_tasks')
        if scenario is not None:
            allowed = list(scenario.get('task_keys') or [])
            if 'task_keys' not in scenario:
                try:
                    allowed = [str(t.get('key')) for t in self._tc().list_catalog()]
                except Exception:                     # noqa: BLE001 legacy scenario compatibility
                    allowed = []
        else:
            try:
                allowed = [str(t.get('key')) for t in self._tc().list_catalog()]
            except Exception:                         # noqa: BLE001 元数据降级不挡引擎清单
                allowed = []
        if generic is None:
            return allowed
        return [task for task in generic if not allowed or task in allowed]

    def _engine_capability_view(self, engine, scenario=None):
        key = self._normalize_engine_key(engine)
        cap = copy.deepcopy(self._ENGINE_CAPABILITIES.get(key) or {})
        task_keys = self._engine_task_keys(key, scenario)
        names = dict(self._GENERIC_TASK_NAMES)
        try:
            names.update({str(t.get('key')): str(t.get('name_zh') or t.get('key'))
                          for t in self._tc().list_catalog()})
        except Exception:                             # noqa: BLE001 显示名可安全回退 key
            pass
        cap['task_keys'] = task_keys
        cap['tasks'] = [{'key': task, 'name': names.get(task, task)} for task in task_keys]
        if key == 'gaussian':
            try:
                cap['native_tasks'] = [
                    {'key': task, 'name': row.get('name_zh', task),
                     'note': row.get('note', '')}
                    for task, row in self._gauss().GAUSSIAN_TASKS.items()
                ]
            except Exception:                         # noqa: BLE001 专属面板仍会自行加载任务
                cap['native_tasks'] = []
        return cap

    def _active_engine(self, scenario, ui, registered):
        visible = [e for e in (scenario.get('engines') or []) if e in registered]
        requested = self._normalize_engine_key((ui or {}).get('active_engine'))
        default = self._normalize_engine_key(
            (scenario.get('defaults') or {}).get('engine') or 'vasp')
        if requested in visible:
            return requested
        if default in visible:
            return default
        return visible[0] if visible else ('vasp' if 'vasp' in registered else '')

    def engine_list(self, scenario_key=None):
        """已注册引擎清单与 UI 能力合同（按工作模式严格标可见）。

        VASP 为主引擎;CP2K/Gaussian/CASTEP 为文件级适配(实验性)。
        给 scenario_key 时严格按工作模式 engines 白名单标 visible，默认引擎也取模式声明。
        """
        try:
            names = self._eng().available_engines()
            vis = None
            default = 'vasp'
            if scenario_key is not None:
                sc = self._scenarios.get_scenario(scenario_key)
                vis = set(sc.get('engines') or [])
                default = str((sc.get('defaults') or {}).get('engine') or 'vasp')
            engines = []
            for n in names:
                row = {'key': n, 'name': self._ENGINE_DISPLAY.get(n, n.upper()),
                       'experimental': n != 'vasp',
                       'visible': True if vis is None else (n in vis)}
                row.update(self._engine_capability_view(n, sc if scenario_key is not None else None))
                engines.append(row)
            if default not in names or (vis is not None and default not in vis):
                default = next((n for n in names if vis is None or n in vis), 'vasp')
            return {'ok': True, 'engines': engines, 'default': default, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'engines': [], 'default': 'vasp', 'error': str(e)}

    def engine_get(self):
        result = self.settings_context_get()
        context = result.get('context') or {}
        configured = context.get('configured') or {}
        return {
            **result,
            'engine': context.get('engine') or 'vasp',
            'configured': bool(configured.get('engine')),
            'capability': context.get('capability') or {},
        }

    def engine_set(self, engine, expected_revision=None, intent_id=None):
        result = self._legacy_workspace_context_update(
            {'engine': engine}, expected_revision, intent_id)
        context = result.get('context') or {}
        return {
            **result,
            'engine': context.get('engine'),
            'active_calculation': context.get('calculation'),
            'capability': context.get('capability') or {},
        }

    def _spec_from_params(self, mods, params):
        """params → (CalcSpec, err|None)。结构取 params['structure'](内联文本)或 poscar 路径;

        extras(Gaussian 分子面板透传:nproc/mem_gb/chk/basis/solvent/mixed_basis/gaussian_task/
        td_nstates/irc_maxpoints/modredundant …)原样并入 spec.extras(见 CalcSpec.extras 契约)。
        engine_generate/engine_preview 共用同一装配源。
        """
        params = dict(params or {})
        structure = params.get('structure')
        if not (isinstance(structure, str) and structure.strip()):
            poscar = (params.get('poscar') or '').strip()
            if not poscar or not os.path.isfile(poscar):
                return None, '结构文件(POSCAR)不存在'
            with open(poscar, 'r', encoding='utf-8', errors='replace') as f:
                structure = f.read()
        kpts = params.get('kpoints')
        if isinstance(kpts, (list, tuple)) and len(kpts) >= 3:
            try:
                kpts = tuple(int(x) for x in kpts[:3])
            except (TypeError, ValueError):
                kpts = None
        else:
            kpts = None
        cutoff = params.get('cutoff_ev')
        spec = mods.CalcSpec(
            structure=structure, task=(params.get('task') or 'relax'),
            functional=(params.get('functional') or 'PBE'),
            periodic=bool(params.get('periodic', True)),
            dispersion=(params.get('dispersion') or None),
            cutoff_ev=(float(cutoff) if cutoff not in (None, '') else None),
            kpoints=kpts, spin=bool(params.get('spin', False)),
            charge=int(params.get('charge') or 0),
            multiplicity=int(params.get('multiplicity') or 1),
            extras=dict(params.get('extras') or {}))
        return spec, None

    def engine_generate(self, engine, params, out_dir):
        """非 VASP 引擎输入生成(文件级适配):简化参数表单 → CalcSpec → backend.generate_inputs。

        params:{poscar(结构文件路径)|structure(内联文本),task,functional,cutoff_ev,
        kpoints([a,b,c]|None),spin,charge,periodic,dispersion,multiplicity,extras(引擎私有透传,
        Gaussian 分子面板参数走此)}。validate 的自洽问题并入 issues(不静默),生成失败兜 error。
        生成成功后同时写标准 ``job.yaml`` 并登记台账，因此可直接到作业页提交。
        返回 {'ok','files','warnings','issues','out_dir','registered','error'}。
        """
        try:
            params = dict(params or {})
            eng = (engine or '').strip()
            engine_key = self._normalize_engine_key(eng)
            out = (out_dir or '').strip()
            if not eng:
                return {'ok': False, 'files': [], 'warnings': [], 'issues': [],
                        'out_dir': None, 'registered': False, 'error': '未指定引擎'}
            if not out:
                return {'ok': False, 'files': [], 'warnings': [], 'issues': [],
                        'out_dir': None, 'registered': False, 'error': '未选输出目录'}
            mods = self._eng()
            registered_engines = [self._normalize_engine_key(e)
                                  for e in mods.available_engines()]
            if engine_key not in registered_engines or engine_key not in self._ENGINE_CAPABILITIES:
                return {'ok': False, 'files': [], 'warnings': [], 'issues': [],
                        'out_dir': None, 'registered': False,
                        'error': f'计算引擎 {engine_key!r} 未注册或无 Web 工作流能力合同'}
            if engine_key == 'vasp':
                return {
                    'ok': False, 'files': [], 'warnings': [], 'issues': [],
                    'out_dir': None, 'registered': False,
                    'error': ('VASP 请使用主工作流的四件套/专用任务生成器；'
                              '通用 engine_generate 仅服务 CP2K、Gaussian 和 CASTEP，'
                              '避免生成缺 POTCAR 且绕过 VASP 预检的重复入口。')}
            task = str(params.get('task') or 'relax').strip().lower()
            supported = self._engine_task_keys(engine_key)
            if task not in supported:
                names = '、'.join(self._GENERIC_TASK_NAMES.get(x, x) for x in supported)
                return {'ok': False, 'files': [], 'warnings': [], 'issues': [],
                        'out_dir': None, 'registered': False,
                        'error': (f'{self._ENGINE_DISPLAY.get(engine_key, engine_key)} 当前文件级工作流'
                                  f'不支持任务 {task!r}；可选：{names}')}
            params['task'] = task
            # CP2K 的 CUTOFF/REL_CUTOFF 单位为 Ry，属于引擎私有参数；绝不能继续
            # 借用通用 cutoff_ev（那会让用户误以为 VASP ENCUT 可直接换算）。
            if engine_key == 'cp2k':
                extras = dict(params.get('extras') or {})
                for key in ('cutoff_ry', 'rel_cutoff_ry', 'basis_set_file',
                            'potential_file'):
                    if params.get(key) not in (None, ''):
                        extras[key] = params[key]
                params['extras'] = extras
                params['cutoff_ev'] = None
            spec, serr = self._spec_from_params(mods, params)
            if serr:
                return {'ok': False, 'files': [], 'warnings': [], 'issues': [],
                        'out_dir': None, 'registered': False, 'error': serr}
            boundary = 'periodic' if bool(getattr(spec, 'periodic', True)) else 'molecule'
            boundaries = self._ENGINE_CAPABILITIES[engine_key].get('boundaries') or []
            if boundary not in boundaries:
                label = '周期体系' if boundary == 'periodic' else '孤立分子/团簇'
                allowed_labels = '、'.join('周期体系' if item == 'periodic' else '孤立分子/团簇'
                                          for item in boundaries)
                return {'ok': False, 'files': [], 'warnings': [], 'issues': [],
                        'out_dir': None, 'registered': False,
                        'error': (f'{self._ENGINE_DISPLAY.get(engine_key, engine_key)} 当前适配不支持'
                                  f'{label}；请选择：{allowed_labels}')}
            issues = list(mods.validate(spec))
            if engine_key == 'cp2k':
                # CalcSpec 的 cutoff_ev 门禁服务于 VASP/CASTEP 平面波截断；CP2K 已由
                # cutoff_ry 单独表达。保留真正的 CP2K 缺项提示，不输出错误单位建议。
                issues = [x for x in issues if 'cutoff_ev' not in str(x)]
                try:
                    if float((getattr(spec, 'extras', {}) or {}).get('cutoff_ry', 0)) <= 0:
                        issues.append('CP2K 周期计算应明确给出正数 CUTOFF（Ry），并独立做收敛测试。')
                except (TypeError, ValueError):
                    issues.append('CP2K CUTOFF（Ry）必须是正数。')
            if engine_key == 'castep' and bool(getattr(spec, 'periodic', True)) \
                    and getattr(spec, 'kpoints', None) is None:
                issues.append('CASTEP 周期计算未指定 k 点网格；将回退 1×1×1，仅适合已验证的超胞。')
            backend = mods.get_backend(engine_key)
            os.makedirs(out, exist_ok=True)
            res = backend.generate_inputs(spec, out)
            files = list(res.get('files') or [])
            warnings = list(res.get('warnings') or [])
            generated_names = []
            hashes = {}
            for item in files:
                name = os.path.basename(str(item or '').strip())
                if not name or name in generated_names:
                    continue
                generated_names.append(name)
                candidate = str(item)
                if not os.path.isfile(candidate):
                    candidate = os.path.join(out, name)
                if os.path.isfile(candidate):
                    hashes[name] = _sha256_file(candidate)

            engine_key = self._ta().normalize_engine(engine_key)
            output_files = self._ta().expected_engine_output_names(
                engine_key, generated_names)
            task_type = str(getattr(spec, 'task', None) or 'relax').strip().lower()
            gaussian_task = str((getattr(spec, 'extras', {}) or {}).get(
                'gaussian_task') or '').strip().lower()
            if engine_key == 'gaussian' and gaussian_task:
                task_type = {
                    'freq': 'freq', 'opt_freq': 'freq', 'opt_ts': 'freq',
                    'sp': 'static', 'td': 'static', 'nmr': 'static',
                    'opt': 'relax', 'scan': 'relax', 'irc': 'relax',
                }.get(gaussian_task, task_type)
            if task_type not in ('relax', 'static', 'freq'):
                warnings.append(
                    f'多引擎任务 {task_type!r} 无标准清单类型，已按 static '
                    '登记以便提交；原任务保留在 inputs.task。')
                task_type = 'static'

            structure = str(getattr(spec, 'structure', '') or '')
            first_line = next((line.strip() for line in structure.splitlines()
                               if line.strip()), '')
            inputs = {
                'engine': engine_key,
                'task': str(getattr(spec, 'task', None) or 'relax'),
                'functional': str(getattr(spec, 'functional', None) or ''),
                'periodic': bool(getattr(spec, 'periodic', True)),
                'spin': bool(getattr(spec, 'spin', False)),
                'charge': int(getattr(spec, 'charge', 0) or 0),
                'files': generated_names,
                'output_files': output_files,
                'sha256': hashes,
                'structure_sha256': hashlib.sha256(
                    structure.encode('utf-8')).hexdigest(),
                'generator': 'engine_generate',
            }
            if gaussian_task:
                inputs['gaussian_task'] = gaussian_task
            source_poscar = str(params.get('poscar') or '').strip()
            if source_poscar and os.path.isfile(source_poscar):
                inputs['source_poscar'] = os.path.abspath(source_poscar)
                inputs['source_poscar_sha256'] = _sha256_file(source_poscar)

            registered = False
            try:
                calc_type = _norm_calc_type(
                    params.get('calc_type')
                    or ('slab' if bool(getattr(spec, 'periodic', True)) else 'molecule'))
                m = self._manifest.new_manifest(
                    job_id=(f'{os.path.basename(os.path.normpath(out))}-{engine_key}-'
                            f'{time.strftime("%Y%m%d-%H%M%S")}'),
                    system=first_line or os.path.basename(os.path.normpath(out)),
                    task_type=task_type, calc_type=calc_type, inputs=inputs,
                    warnings=warnings + [f'生成阶段自洽检查：{x}' for x in issues])
                self._manifest.save_manifest(out, m)
                self._ledger.register(out)
                registered = True
            except Exception as ex:                       # noqa: BLE001
                warnings.append(f'job.yaml/台账写入失败（输入文件已保留）：{ex}')
            return {'ok': True, 'files': files, 'warnings': warnings,
                    'issues': issues, 'out_dir': out, 'registered': registered,
                    'task_type': task_type, 'engine': engine_key, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'files': [], 'warnings': [], 'issues': [],
                    'out_dir': None, 'registered': False, 'error': str(e)}

    def engine_preview(self, engine, params):
        """引擎输入实时预览(不落用户盘):CalcSpec → 输入全文文本 + 字符数(②预览区用)。

        Gaussian 走 gaussian.preview(spec)(分子面板主用);其余引擎经临时目录 generate_inputs
        回读首个产物文本。validate 自洽问题并入 issues。返回
        {'ok','text','chars','warnings','issues','error'}。
        """
        try:
            eng = self._normalize_engine_key(engine)
            if not eng:
                return {'ok': False, 'text': '', 'chars': 0, 'warnings': [],
                        'issues': [], 'error': '未指定引擎'}
            mods = self._eng()
            if eng not in [self._normalize_engine_key(e) for e in mods.available_engines()] \
                    or eng not in self._ENGINE_CAPABILITIES:
                return {'ok': False, 'text': '', 'chars': 0, 'warnings': [],
                        'issues': [], 'error': f'计算引擎 {eng!r} 未注册或无 Web 工作流能力合同'}
            if eng == 'vasp':
                return {'ok': False, 'text': '', 'chars': 0, 'warnings': [],
                        'issues': [],
                        'error': 'VASP 预览请使用主四件套预览，不走非 VASP 通用适配器。'}
            params = dict(params or {})
            task = str(params.get('task') or 'relax').strip().lower()
            if task not in self._engine_task_keys(eng):
                return {'ok': False, 'text': '', 'chars': 0, 'warnings': [],
                        'issues': [], 'error': f'{eng} 当前适配不支持任务 {task!r}'}
            params['task'] = task
            if eng == 'cp2k':
                extras = dict(params.get('extras') or {})
                for key in ('cutoff_ry', 'rel_cutoff_ry', 'basis_set_file',
                            'potential_file'):
                    if params.get(key) not in (None, ''):
                        extras[key] = params[key]
                params['extras'] = extras
                params['cutoff_ev'] = None
            spec, serr = self._spec_from_params(mods, params)
            if serr:
                return {'ok': False, 'text': '', 'chars': 0, 'warnings': [],
                        'issues': [], 'error': serr}
            boundary = 'periodic' if bool(getattr(spec, 'periodic', True)) else 'molecule'
            if boundary not in (self._ENGINE_CAPABILITIES[eng].get('boundaries') or []):
                return {'ok': False, 'text': '', 'chars': 0, 'warnings': [],
                        'issues': [], 'error': f'{eng} 当前适配不支持 {boundary} 边界'}
            issues = list(mods.validate(spec))
            if eng == 'cp2k':
                issues = [x for x in issues if 'cutoff_ev' not in str(x)]
            eng_norm = eng
            warnings: list = []
            if eng_norm == 'gaussian':
                text = self._gauss().preview(spec)
            else:
                tmp = tempfile.mkdtemp(prefix='vcs_engine_preview_')
                try:
                    res = mods.get_backend(eng).generate_inputs(spec, tmp)
                    warnings = list(res.get('warnings') or [])
                    files = list(res.get('files') or [])
                    text = ''
                    if files and os.path.isfile(files[0]):
                        with open(files[0], 'r', encoding='utf-8', errors='replace') as f:
                            text = f.read()
                finally:
                    import shutil
                    shutil.rmtree(tmp, ignore_errors=True)
            return {'ok': True, 'text': text, 'chars': len(text),
                    'warnings': warnings, 'issues': issues, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'text': '', 'chars': 0, 'warnings': [],
                    'issues': [], 'error': str(e)}

    def gauss_tasks(self):
        """Gaussian 任务种类全家桶(9 种)→ {'ok','tasks':[{key,name,note}],'error'}(②任务下拉)。"""
        try:
            tasks = self._gauss().GAUSSIAN_TASKS
            out = [{'key': k, 'name': v.get('name_zh', k), 'note': v.get('note', '')}
                   for k, v in tasks.items()]
            return {'ok': True, 'tasks': out, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'tasks': [], 'error': str(e)}

    def gauss_periodic_table(self):
        """Gaussian 混合基组周期表数据源(1-86 号 + 类别 + 每元素基组建议)→ {'ok','table','error'}。"""
        try:
            pt = self._gauss().PERIODIC_TABLE_GROUPS
            return {'ok': True, 'error': None, 'table': {
                'note': pt.get('note', ''),
                'categories': list(pt.get('categories') or []),
                'elements': list(pt.get('elements') or [])}}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'table': None, 'error': str(e)}

    def engine_nonequiv(self, src, dst):
        """跨引擎方法不等价清单(不静默翻译)→ {'ok','report':[中文逐条],'error'}(生成页告警条)。"""
        try:
            report = self._eng().nonequivalence_report(src, dst)
            return {'ok': True, 'report': list(report), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'report': [], 'error': str(e)}
