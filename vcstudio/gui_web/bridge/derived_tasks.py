"""派生任务、收敛序列和 NEB 端点证据。"""
from __future__ import annotations

import math
import os
import re
import time

from vcstudio.shared.digests import sha256_file as _sha256_file


class DerivedTasks:
    """派生任务、收敛序列和 NEB 端点证据。"""
    # ── ④结果分析页·AIMD 派生(从完成弛豫作业一键派生 AIMD 作业) ────────────────────
    def derive_aimd(self, job_dir, ensemble='nvt', temp_k=300.0, temp_end_k=None,
                    steps=10000, potim_fs=1.0, encut=None, out_root=None):
        """从完成弛豫的作业目录派生 AIMD 作业(NVT/NVE)→ 入台账。命名 {原名}_aimd。

        返回 {'ok','job_dir','changes','warnings','error'}。系综非法/缺 INCAR → ok=False + 中文 error。
        """
        try:
            d = (job_dir or '').strip()
            if not d or not os.path.isdir(d):
                return {'ok': False, 'job_dir': None, 'changes': [],
                        'warnings': [], 'error': '作业目录不存在'}
            base = os.path.basename(os.path.normpath(d))
            parent = (out_root or '').strip() or os.path.dirname(os.path.normpath(d))
            out_dir = os.path.join(parent, f'{base}_aimd')
            kw = dict(ensemble=(ensemble or 'nvt'), temp_k=float(temp_k),
                      steps=int(steps), potim_fs=float(potim_fs))
            if temp_end_k not in (None, ''):
                kw['temp_end_k'] = float(temp_end_k)
            if encut not in (None, ''):
                kw['encut'] = float(encut)
            res = self._aimd_().build_aimd_job(d, out_dir, **kw)
            if not res.get('ok'):
                return {'ok': False, 'job_dir': None, 'changes': [],
                        'warnings': list(res.get('warnings') or []), 'error': res.get('error')}
            warnings = list(res.get('warnings') or [])
            try:
                self._ledger.register(res['job_dir'])
            except Exception as e:                        # noqa: BLE001
                warnings.append(f'台账登记失败(不影响已派生目录):{e}')
            return {'ok': True, 'job_dir': res['job_dir'],
                    'changes': list(res.get('changes') or []),
                    'warnings': warnings, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'job_dir': None, 'changes': [],
                    'warnings': [], 'error': str(e)}

    # ══════════════════════════════════════════════════════════════════════════
    # 一、全 DFT 任务目录(②生成输入页):计算类型目录 + U 建议 + 派生分发 + 任务解析
    # ══════════════════════════════════════════════════════════════════════════
    # 计算类型 key → estatic build_static_job 的 purpose(电子结构静态派生一族)。
    # 注意:'chgdiff' 不在此表——差分电荷不是单个静态,而是 AB/A/B 三冻结几何静态,
    # 单独走 chgdiff.build_chgdiff_jobs(见 derive_task 的 chgdiff 分支),名副其实。
    _DERIVE_ELECTRONIC = {'static': 'esp', 'dos_pdos': 'pdos', 'bader': 'bader',
                          'elf': 'elf'}

    @staticmethod
    def _task_badge(builder_ref):
        """按 builder_ref 分类任务性质徽标:作业生成 / 结果计算器 / INCAR 顾问(P2 卡片区分)。

        - INCAR 顾问:incar_builder 系(如 vaspsol_keys 只给键、不建作业);
        - 结果计算器:从已完成作业算标量的纯函数(surface_energy / binding_energy / formation_energy);
        - 作业生成:其余(建作业目录/系列的 builder,create_project 等)。
        """
        ref = str(builder_ref or '')
        mod, _, func = ref.partition(':')
        if 'incar_builder' in mod:
            return 'INCAR 顾问'
        if func in ('surface_energy', 'binding_energy', 'formation_energy'):
            return '结果计算器'
        return '作业生成'

    def task_catalog(self, scenario_key=None, active_calculation=None, engine=None):
        """计算类型目录(五分类 23 项)→ {'ok','categories','tasks':[{key,name_zh,category,
        description,requires,outputs,figure,builder_ref,kind_badge}],'error'}。前端据此渲染卡片
        网格与参数表单;kind_badge 按 builder_ref 分「作业生成/结果计算器/INCAR 顾问」区分。

        engine 缺省保持 VASP 完整目录的兼容行为；显式指定非 VASP 引擎时只返回该
        文件级适配真正接通的 relax/static/freq，且改写为对应引擎的输入/结果合同。
        """
        try:
            tc = self._tc()
            rows = tc.list_catalog()
            sc = None
            if scenario_key:
                sc = self._scenarios.get_scenario(str(scenario_key))
                allowed = set(sc.get('task_keys') or [])
                rows = [t for t in rows if t.get('key') in allowed]
            engine_key = self._normalize_engine_key(engine or 'vasp')
            if engine_key not in self._ENGINE_CAPABILITIES:
                return {'ok': False, 'categories': [], 'tasks': [],
                        'engine': engine_key,
                        'error': f'未知计算引擎 {engine_key!r}'}
            if engine is not None:
                supported = set(self._engine_task_keys(engine_key, sc))
                rows = [t for t in rows if t.get('key') in supported]
            if active_calculation:
                rows = [t for t in rows if t.get('key') == str(active_calculation)]
            tasks = []
            cap_view = self._engine_capability_view(engine_key, sc)
            engine_contracts_en = {
                'vasp': {
                    'requires': 'POSCAR / INCAR / POTCAR / KPOINTS',
                    'outputs': 'Task-specific VASP evidence such as OUTCAR, OSZICAR, and vasprun.xml',
                },
                'cp2k': {
                    'requires': 'POSCAR → cp2k.inp',
                    'outputs': 'cp2k.out (total energy and convergence status)',
                },
                'gaussian': {
                    'requires': 'Molecular structure → Gaussian .gjf',
                    'outputs': 'Gaussian .log (energy, convergence, and frequency evidence)',
                },
                'castep': {
                    'requires': 'POSCAR → CASTEP .cell + .param',
                    'outputs': '.castep (total energy and convergence status)',
                },
            }
            for t in rows:
                cap = self._ta().capability(t['key'])
                non_vasp = engine_key != 'vasp'
                engine_name = self._ENGINE_DISPLAY.get(engine_key, engine_key.upper())
                tasks.append({
                    'key': t['key'], 'name_zh': t.get('name_zh', t['key']),
                    'name_en': t.get('name_en', ''),
                    'category': t.get('category', ''),
                    'category_en': t.get('category_en', ''),
                    'description': t.get('description', ''),
                    'description_en': t.get('description_en', ''),
                    'requires': (cap_view.get('input_contract', '') if non_vasp
                                 else t.get('requires', '')),
                    'requires_en': (engine_contracts_en.get(engine_key, {}).get('requires', '')
                                    if non_vasp else t.get('requires_en', '')),
                    'outputs': (cap_view.get('result_contract', '') if non_vasp
                                else t.get('outputs', '')),
                    'outputs_en': (engine_contracts_en.get(engine_key, {}).get('outputs', '')
                                   if non_vasp else t.get('outputs_en', '')),
                    'figure': t.get('figure'),
                    'builder_ref': t.get('builder_ref', ''),
                    'kind_badge': ('引擎输入生成' if non_vasp
                                   else self._task_badge(t.get('builder_ref', ''))),
                    'kind_badge_en': ('Engine input generator' if non_vasp else {
                        'INCAR 顾问': 'INCAR advisor',
                        '结果计算器': 'Result calculator',
                        '作业生成': 'Job generator',
                    }.get(self._task_badge(t.get('builder_ref', '')), 'Job generator')),
                    'analysis_status': cap['analysis_status'],
                    'report_supported': cap['report_supported'],
                    'next_action': (f'在生成输入页填写 {engine_name} 专属字段，生成并纳管后到任务页提交。'
                                    if non_vasp else cap['next_action']),
                    'next_action_en': (
                        f'Complete the {engine_name} fields on Generate inputs, create and register '
                        'the job, then submit it from Jobs.' if non_vasp else
                        t.get('next_action_en') or
                        'Continue from the applicable task page to run the job, inspect its evidence, '
                        'and publish only supported outputs.'),
                    'engine': engine_key,
                })
            categories = [c for c in tc.CATEGORIES
                          if any(t.get('category') == c for t in rows)]
            categories_en = []
            for category in categories:
                translated = next((str(t.get('category_en') or '') for t in rows
                                   if t.get('category') == category and t.get('category_en')), '')
                categories_en.append(translated or category)
            return {'ok': True, 'categories': categories,
                    'categories_en': categories_en,
                    'tasks': tasks, 'engine': engine_key,
                    'capability': cap_view, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'categories': [], 'tasks': [],
                    'engine': self._normalize_engine_key(engine or 'vasp'),
                    'capability': {}, 'error': str(e)}

    def task_capabilities(self):
        """全部 23 类任务的分析/报告能力矩阵，供 UI 如实显示可用程度。"""
        try:
            matrix = self._ta().capability_matrix()
            return {'ok': True, 'capabilities': matrix, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'capabilities': {}, 'error': str(e)}

    def u_suggest(self, elements):
        """DFT+U 建议表:按元素查 U 库 → {'ok','suggestions':[{element,u,l,orbital,source,note}],
        'missing':[库内无经验 U 的元素],'incar_keys':LDAU 系列键(按输入序),'error'}。

        库内未登记的元素**不编造 U**(计入 missing);incar_keys 供「应用到 INCAR」直接写入。
        """
        try:
            els = [str(e).strip() for e in (elements or []) if str(e).strip()]
            ul = self._ul()
            sugg = list(ul.suggest_u(els))
            have = {s['element'] for s in sugg}
            keys = {}
            try:
                keys = ul.ldau_keys(sugg, els)
            except Exception:                             # noqa: BLE001 键组装失败不挡建议表
                keys = {}
            return {'ok': True, 'suggestions': sugg,
                    'missing': [e for e in els if e not in have],
                    'incar_keys': keys, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'suggestions': [], 'missing': [],
                    'incar_keys': {}, 'error': str(e)}

    def _derive_ret(self, key, dirs, changes, warnings, *, series=None, extra=None):
        """派生统一返回:逐目录入台账(失败并入 warnings,不撤销已生成目录)。"""
        warns = list(warnings or [])
        for d in dirs:
            try:
                self._ledger.register(d)
            except Exception as e:                        # noqa: BLE001
                warns.append(f'台账登记失败({os.path.basename(str(d))}):{e}')
        out = {'ok': True, 'key': key, 'job_dirs': [str(d) for d in dirs],
               'series': series, 'changes': list(changes or []),
               'warnings': warns, 'error': None}
        if extra:
            out.update(extra)
        return out

    @staticmethod
    def _series_dirs(res):
        """系列 build 返回 → (dirs 列表, series 视图)。"""
        series = list(res.get('series') or [])
        dirs = [s.get('dir') for s in series if s.get('dir')]
        return dirs, series

    def derive_task(self, key, src_dir, params=None):
        """按计算类型 key 从源作业目录派生下一步作业(分发到对应 builder)→ 入台账。

        支持:cellopt / static / dos_pdos / bader / chgdiff / elf / bands / eos /
        workfunction / dimer / freq / aimd / conv_encut / conv_kmesh / conv_vacuum /
        conv_thickness。返回 {'ok','key','job_dirs':[...],'series':[...]|None,'changes',
        'warnings','error'}。不可派生的 key(如吸附能项目/表面能计算器)→ ok=False + 中文说明。
        """
        try:
            k = str(key or '').strip()
            d = (src_dir or '').strip()
            if not d or not os.path.isdir(d):
                return {'ok': False, 'key': k, 'job_dirs': [], 'series': None,
                        'changes': [], 'warnings': [], 'error': '源作业目录不存在'}
            p = dict(params or {})
            base = os.path.basename(os.path.normpath(d))
            parent = (p.get('out_root') or '').strip() or os.path.dirname(
                os.path.normpath(d))

            if k == 'cellopt':
                out_dir = os.path.join(parent, f'{base}_cellopt')
                res = self._co().build_cellopt_job(
                    d, out_dir, bump_encut=bool(p.get('bump_encut', True)))
                return self._derive_ret(k, [res['out_dir']], res.get('changes'),
                                        res.get('warnings'))
            if k == 'vaspsol':
                from vcstudio.generate import vaspsol_pair
                res = vaspsol_pair.build_pair(
                    d, parent, eb_k=float(p.get('eb_k', 78.4) or 78.4))
                return self._derive_ret(
                    k, res['job_dirs'], res.get('changes'), res.get('warnings'),
                    extra={'pair_id': res['pair_id'],
                           'vacuum_dir': res['vacuum_dir'],
                           'solvent_dir': res['solvent_dir'],
                           'eb_k': res['eb_k']})
            if k in self._DERIVE_ELECTRONIC:
                out_dir = os.path.join(parent, f'{base}_{k}')
                res = self._es().build_static_job(
                    d, out_dir, purpose=self._DERIVE_ELECTRONIC[k])
                return self._derive_ret(k, [res['out_dir']], res.get('changes'),
                                        res.get('warnings'))
            if k == 'chgdiff':
                # 差分电荷:名副其实拆 AB/A/B 三冻结几何静态(此前误接单静态,拿不到 Δρ)。
                idx = p.get('adsorbate_indices') or p.get('indices')
                ads = [int(i) for i in idx] if idx else []
                if not ads:
                    return {'ok': False, 'key': k, 'job_dirs': [], 'series': None,
                            'changes': [], 'warnings': [],
                            'error': ('差分电荷需指定吸附质原子序号(1 起,对齐 POSCAR),'
                                      '据此拆 AB/仅表面 A/仅吸附质 B 三冻结几何静态;'
                                      '请在参数里填「吸附质原子序号」。')}
                out_root = os.path.join(parent, f'{base}_chgdiff')
                res = self._chg().build_chgdiff_jobs(d, out_root, ads)
                dirs = [str(v) for v in (res.get('dirs') or {}).values()]
                changes = [f'差分电荷三静态已拆:{", ".join(os.path.basename(x) for x in dirs)}'
                           f'(AB 全原子 / A 仅表面 / B 仅吸附质,同冻结几何)']
                warns = []
                for r in (res.get('results') or {}).values():
                    warns += list((r or {}).get('warnings') or [])
                return self._derive_ret(k, dirs, changes, warns,
                                        extra={'chgdiff_dirs': res.get('dirs')})
            if k == 'bands':
                out_dir = os.path.join(parent, f'{base}_bands')
                res = self._bd().build_bands_job(
                    d, out_dir, lattice=(p.get('lattice') or None),
                    npoints=int(p.get('npoints', 40) or 40))
                return self._derive_ret(k, [res['out_dir']], res.get('changes'),
                                        res.get('warnings'),
                                        extra={'lattice': res.get('lattice')})
            if k == 'workfunction':
                out_dir = os.path.join(parent, f'{base}_wf')
                res = self._wf().build_workfunction_job(
                    d, out_dir, add_dipole=str(p.get('add_dipole', 'auto')))
                return self._derive_ret(k, [res['out_dir']], res.get('changes'),
                                        res.get('warnings'),
                                        extra={'dipole': res.get('dipole')})
            if k == 'dimer':
                out_dir = os.path.join(parent, f'{base}_dimer')
                kw = {}
                if p.get('amplitude') not in (None, ''):
                    kw['amplitude'] = float(p['amplitude'])
                if p.get('displaced_poscar'):
                    kw['displaced_poscar'] = str(p['displaced_poscar'])
                res = self._dm().build_dimer_job(d, out_dir, **kw)
                return self._derive_ret(k, [res['out_dir']], res.get('changes'),
                                        res.get('warnings'),
                                        extra={'modecar_method': res.get('modecar_method')})
            if k == 'eos':
                out_root = os.path.join(parent, f'{base}_eos')
                kw = {}
                if p.get('scales'):
                    kw['scales'] = [float(x) for x in p['scales']]
                res = self._eos_().build_eos_series(d, out_root, **kw)
                dirs, series = self._series_dirs(res)
                return self._derive_ret(k, dirs, [], res.get('warnings'), series=series)
            if k in ('conv_encut', 'conv_kmesh', 'conv_vacuum', 'conv_thickness'):
                return self._derive_conv(k, d, parent, base, p)
            if k == 'freq':
                r = self.derive_freq(d, out_root=parent)
                return {'ok': r['ok'], 'key': k,
                        'job_dirs': [r['job_dir']] if r.get('job_dir') else [],
                        'series': None, 'changes': r.get('changes') or [],
                        'warnings': r.get('warnings') or [], 'error': r.get('error')}
            if k == 'aimd':
                r = self.derive_aimd(
                    d, ensemble=str(p.get('ensemble', 'nvt')),
                    temp_k=float(p.get('temp_k', 300.0) or 300.0),
                    temp_end_k=p.get('temp_end_k'), steps=int(p.get('steps', 10000) or 10000),
                    potim_fs=float(p.get('potim_fs', 1.0) or 1.0),
                    encut=p.get('encut'), out_root=parent)
                return {'ok': r['ok'], 'key': k,
                        'job_dirs': [r['job_dir']] if r.get('job_dir') else [],
                        'series': None, 'changes': r.get('changes') or [],
                        'warnings': r.get('warnings') or [], 'error': r.get('error')}
            return {'ok': False, 'key': k, 'job_dirs': [], 'series': None,
                    'changes': [], 'warnings': [],
                    'error': f'任务类型 {k!r} 不支持一键派生(如吸附能项目/表面能计算器请走专用流程)'}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'key': str(key), 'job_dirs': [], 'series': None,
                    'changes': [], 'warnings': [], 'error': str(e)}

    def _derive_conv(self, k, d, parent, base, p):
        """收敛扫描系列派生(encut/kmesh/vacuum/thickness):默认值兜底,系列各作业入台账。

        conv_thickness(v3.2.2 接通,Backlog #2):源作业 job.yaml 若带金属 slab 建模配方
        (inputs.recipe,来自 metal_slab_build),据其构造 slab_builder_fn 再生不同层数 →
        系列真生成;SAC 配方 → 「单层无层厚」针对性说明;无配方 → conv_scan 默认诚实
        note(裸 CONTCAR 无米勒面信息)。note 并入 warnings + extra 透传,0 作业绝不假成功。
        """
        cs = self._cs()
        out_root = os.path.join(parent, f'{base}_{k}')
        if k == 'conv_encut':
            vals = [int(x) for x in (p.get('values') or [])] or None
            res = (cs.build_encut_series(d, out_root, values=vals) if vals
                   else cs.build_encut_series(d, out_root))
        elif k == 'conv_kmesh':
            meshes = p.get('meshes') or [[3, 3, 1], [5, 5, 1], [7, 7, 1]]
            res = cs.build_kmesh_series(d, out_root, meshes)
        elif k == 'conv_vacuum':
            vacs = [float(x) for x in (p.get('vacuums') or [10, 12, 15, 18])]
            res = cs.build_vacuum_series(d, out_root, vacs)
        else:  # conv_thickness:job.yaml 有 metal_slab 配方 → 真再生;无/不适用 → 诚实说明
            layers = [int(x) for x in (p.get('layers') or [3, 4, 5])]
            builder_fn, why = self._thickness_builder_from_job(d)
            res = cs.build_slab_thickness_series(d, out_root, layers,
                                                 slab_builder_fn=builder_fn)
            if builder_fn is None and why:
                res = dict(res)
                res['note'] = why                         # 针对性说明盖过通用 note
        dirs, series = self._series_dirs(res)
        warns = list(res.get('warnings') or [])
        note = res.get('note')
        # note(层厚需从建 slab 流程发起)不吞掉:并入 warnings,并单列 extra 供前端判 warn。
        if note and note not in warns:
            warns.append(note)
        return self._derive_ret(k, dirs, [], warns, series=series,
                                extra={'note': note})

    # ── 输入读取小工具(NEB / 计算器共用;优先 CONTCAR) ─────────────────────────
    @staticmethod
    def _read_struct_text(job_dir):
        """作业目录结构文本:优先 CONTCAR(已弛豫),回落 POSCAR;都无 → None。"""
        for name in ('CONTCAR', 'POSCAR'):
            p = os.path.join(job_dir, name)
            if os.path.isfile(p):
                try:
                    with open(p, encoding='utf-8', errors='replace') as f:
                        return f.read()
                except OSError:
                    return None
        return None

    @staticmethod
    def _read_named_text(job_dir, name):
        """读作业目录下指定文件文本;缺文件/读失败 → None。"""
        p = os.path.join(job_dir, name)
        if os.path.isfile(p):
            try:
                with open(p, encoding='utf-8', errors='replace') as f:
                    return f.read()
            except OSError:
                return None
        return None

    @staticmethod
    def _fmt_incar_value(v):
        """INCAR 值格式化:bool→.TRUE./.FALSE.,float→紧凑,其余原样。"""
        if isinstance(v, bool):
            return '.TRUE.' if v else '.FALSE.'
        if isinstance(v, float):
            return f'{v:g}'
        return str(v)

    @classmethod
    def _incar_lines_from(cls, keys):
        """INCAR 键 dict → ['KEY = VALUE', ...](供预览/追加)。"""
        return [f'{k} = {cls._fmt_incar_value(v)}' for k, v in (keys or {}).items()]

    @staticmethod
    def _species_counts(text):
        """POSCAR/CONTCAR 文本 → {元素: 计数} dict;解析失败 → {}。"""
        try:
            from vcstudio.generate.poscar import parse_poscar_species
            syms, counts = parse_poscar_species(text)
            out = {}
            for s, c in zip(syms or [], counts or []):
                out[s] = out.get(s, 0) + int(c)
            return out
        except Exception:                                 # noqa: BLE001
            return {}

    @staticmethod
    def _neb_endpoint_energy(job_dir):
        """端点最终能量：OSZICAR E0 优先，退 OUTCAR sigma→0/vasprun.xml。"""
        oszicar = os.path.join(job_dir, 'OSZICAR')
        if os.path.isfile(oszicar):
            energy = None
            try:
                with open(oszicar, encoding='utf-8', errors='replace') as handle:
                    for line in handle:
                        match = re.search(r'\bE0=\s*([-+0-9.Ee]+)', line)
                        if match:
                            energy = float(match.group(1))
            except (OSError, ValueError):
                energy = None
            if energy is not None and math.isfinite(energy):
                return energy, 'OSZICAR:E0'
        outcar = os.path.join(job_dir, 'OUTCAR')
        if os.path.isfile(outcar):
            energy = None
            try:
                with open(outcar, encoding='utf-8', errors='replace') as handle:
                    for line in handle:
                        match = re.search(
                            r'energy\(sigma->0\)\s*=\s*([-+0-9.Ee]+)', line)
                        if match:
                            energy = float(match.group(1))
            except (OSError, ValueError):
                energy = None
            if energy is not None and math.isfinite(energy):
                return energy, 'OUTCAR:energy(sigma->0)'
        vasprun = os.path.join(job_dir, 'vasprun.xml')
        if os.path.isfile(vasprun):
            try:
                from pathlib import Path

                from vcstudio.project import result_import
                parsed = result_import._parse_vasprun(Path(vasprun))
                facts = parsed if isinstance(parsed, dict) else {}
                energy = facts.get('energy_e0_eV')
                if (isinstance(energy, (int, float)) and not isinstance(energy, bool)
                        and math.isfinite(float(energy))):
                    return float(energy), str(
                        facts.get('energy_source') or 'vasprun.xml:e_0_energy')
            except Exception:                             # noqa: BLE001
                pass
        return None, None

    def _attach_neb_endpoint_evidence(self, job_dir, start_dir, end_dir, n_images):
        """把已算端点的真实输出带入 00/N+1，并将哈希/能量来源写入 manifest。"""
        import shutil

        root = os.path.abspath(job_dir)
        pairs = (('start', os.path.abspath(start_dir), '00'),
                 ('end', os.path.abspath(end_dir), f'{int(n_images) + 1:02d}'))
        records, warnings = {}, []
        copied_total = 0
        for role, source, frame in pairs:
            destination = os.path.join(root, frame)
            record = {'role': role, 'source_dir': source, 'target_frame': frame,
                      'files': [], 'energy_e0_eV': None, 'energy_source': None,
                      'trusted': False, 'source_state': None}
            if not os.path.isdir(destination):
                warnings.append(f'NEB {frame} image 目录不存在，无法写入端点证据。')
                records[role] = record
                continue
            # build_neb_dir writes the selected source CONTCAR/POSCAR bytes to
            # frame/POSCAR. Bind that exact structure to the endpoint energy.
            source_structure = next((
                (name, os.path.join(source, name))
                for name in ('CONTCAR', 'POSCAR')
                if os.path.isfile(os.path.join(source, name))
                and os.path.getsize(os.path.join(source, name)) > 0
            ), None)
            frame_poscar = os.path.join(destination, 'POSCAR')
            if source_structure and os.path.isfile(frame_poscar):
                structure_name, structure_path = source_structure
                try:
                    structure_hash = _sha256_file(structure_path)
                    if structure_hash == _sha256_file(frame_poscar):
                        record['files'].append({
                            'name': structure_name, 'copied_name': 'POSCAR',
                            'sha256': structure_hash,
                            'size': os.path.getsize(frame_poscar),
                        })
                    else:
                        warnings.append(
                            f'{frame}/POSCAR 与端点源 {structure_name} 不一致；'
                            'Analysis Workbench 将拒绝端点能量。')
                except OSError:
                    warnings.append(
                        f'{frame}/POSCAR 结构哈希失败；Analysis Workbench 将拒绝端点能量。')
            for name in ('OSZICAR', 'OUTCAR', 'vasprun.xml'):
                src = os.path.join(source, name)
                dst = os.path.join(destination, name)
                if os.path.isfile(dst):
                    same = False
                    if os.path.isfile(src):
                        try:
                            same = _sha256_file(src) == _sha256_file(dst)
                        except OSError:
                            same = False
                    if not same:
                        backup = (f'{dst}.vcstudio-{time.time_ns()}.'
                                  'endpoint.bak')
                        os.replace(dst, backup)
                        warnings.append(
                            f'{frame}/{name} 旧证据已可恢复备份为 {os.path.basename(backup)}。')
                if not os.path.isfile(src):
                    continue
                if not os.path.isfile(dst):
                    shutil.copy2(src, dst)
                stat = os.stat(dst)
                record['files'].append({
                    'name': name, 'sha256': _sha256_file(dst), 'size': stat.st_size,
                    'source': src,
                })
                copied_total += 1

            energy, energy_source = self._neb_endpoint_energy(destination)
            try:
                source_manifest = self._manifest.load_manifest(source) or {}
            except Exception:                             # noqa: BLE001
                source_manifest = {}
            if not isinstance(source_manifest, dict):
                source_manifest = {}
            # Analysis Workbench resolves this opaque identity back through the
            # current ledger. It never treats source_dir or manifest trust hints
            # as authority.
            record['source_job_id'] = self._workspace_job_id(
                source, source_manifest)
            record['source_state'] = source_manifest.get('state')
            if energy is not None:
                record['energy_e0_eV'] = energy
                record['energy_source'] = f'copied:{energy_source}'
                evidence_name = energy_source.split(':', 1)[0]
                record['trusted'] = any(
                    item.get('name') == evidence_name and item.get('sha256')
                    for item in record['files'])
            else:
                results = source_manifest.get('results') or {}
                value = results.get('energy_e0_eV') if isinstance(results, dict) else None
                declared_source = (str(results.get('energy_source') or '').strip()
                                   if isinstance(results, dict) else '')
                if (source_manifest.get('state') == 'DONE' and declared_source
                        and isinstance(value, (int, float)) and not isinstance(value, bool)
                        and math.isfinite(float(value))):
                    record['energy_e0_eV'] = float(value)
                    record['energy_source'] = f'source_manifest:{declared_source}'
                    record['trusted'] = bool(record['source_job_id'])
            if record['energy_e0_eV'] is None:
                label = '始态' if role == 'start' else '末态'
                warnings.append(
                    f'{label} {frame} 未找到可复核能量：'
                    '请在源目录保留 OSZICAR/OUTCAR，或先将已收敛结果导入台账。')
            elif not record['trusted']:
                label = '始态' if role == 'start' else '末态'
                warnings.append(
                    f'{label} {frame} 能量缺少文件哈希或源 job_id，未标记为可信；'
                    '分析器不会用它补齐能垒。')
            records[role] = record

        # 真 neb_builder 会先落标准清单；外部构建器若无清单，则不伪造。
        try:
            manifest_value = self._manifest.load_manifest(root)
            if isinstance(manifest_value, dict):
                inputs = dict(manifest_value.get('inputs') or {})
                inputs['neb_endpoints'] = records
                manifest_value['inputs'] = inputs
                self._manifest.save_manifest(root, manifest_value)
        except Exception as ex:                           # noqa: BLE001
            warnings.append(f'NEB 端点证据写入 job.yaml 失败：{ex}')
        return records, copied_total, warnings

    # ── P0-1 NEB 过渡态接通(始/末态目录 → 标准 NEB 目录树) ──────────────────────
    # 注:nimages/out_root 为位置或关键字参(非 keyword-only)——前端经 pywebview 桥按位置
    # 传参,keyword-only 会断桥;与 gen_run/wavefn_run 等 JS 面向方法同口径。
    def derive_neb(self, start_dir, end_dir, nimages=5, out_root=None):
        """NEB 过渡态接通:始/末态目录 → neb_builder.build_neb_dir(插值 + 多 image 目录树)→ 入台账。

        - start_dir/end_dir:已弛豫的初/末态作业目录(读 CONTCAR 优先、否则 POSCAR)。
        - INCAR 取自 start_dir(否则 end_dir);两者皆缺 → 中文错误(NEB 须用户电子学设置)。
        - POTCAR:start_dir 有则透传其路径,否则 build 侧告警、提交前补齐。
        返回 {'ok','job_dir','n_images','changes','warnings','error'}。端点不一致/插值重叠等 →
        error(引擎 ValueError 冒泡),绝不假成功。
        """
        try:
            s = (start_dir or '').strip()
            e = (end_dir or '').strip()
            if not s or not os.path.isdir(s):
                return {'ok': False, 'job_dir': None, 'n_images': 0, 'changes': [],
                        'warnings': [], 'error': '始态作业目录不存在'}
            if not e or not os.path.isdir(e):
                return {'ok': False, 'job_dir': None, 'n_images': 0, 'changes': [],
                        'warnings': [], 'error': '末态作业目录不存在'}
            ini = self._read_struct_text(s)
            fin = self._read_struct_text(e)
            if not ini:
                return {'ok': False, 'job_dir': None, 'n_images': 0, 'changes': [],
                        'warnings': [], 'error': '始态目录缺 CONTCAR/POSCAR,无法作 NEB 初态'}
            if not fin:
                return {'ok': False, 'job_dir': None, 'n_images': 0, 'changes': [],
                        'warnings': [], 'error': '末态目录缺 CONTCAR/POSCAR,无法作 NEB 末态'}
            incar = self._read_named_text(s, 'INCAR') or self._read_named_text(e, 'INCAR')
            if not incar:
                return {'ok': False, 'job_dir': None, 'n_images': 0, 'changes': [],
                        'warnings': [],
                        'error': 'NEB 须用户 INCAR(始/末态目录均无 INCAR);请先在始态目录放置 INCAR'}
            try:
                n = int(nimages)
            except (TypeError, ValueError):
                n = 5
            base = os.path.basename(os.path.normpath(s))
            parent = (out_root or '').strip() or os.path.dirname(os.path.normpath(s))
            out_dir = os.path.join(parent, f'{base}_neb')
            potcar_path = os.path.join(s, 'POTCAR')
            potcar_fn = potcar_path if os.path.isfile(potcar_path) else None
            res = self._neb().build_neb_dir(
                out_dir, ini, fin, incar, n_images=n, potcar_fn=potcar_fn)
            warns = list(res.get('warnings') or [])
            endpoint_evidence, copied_count, endpoint_warnings = \
                self._attach_neb_endpoint_evidence(res['job_dir'], s, e, res['n_images'])
            warns.extend(endpoint_warnings)
            try:
                self._ledger.register(res['job_dir'])
            except Exception as ex:                       # noqa: BLE001
                warns.append(f'台账登记失败(不影响已生成 NEB 目录):{ex}')
            changes = [f'已生成标准 NEB 目录树:00 初态 + {res["n_images"]} 个中间 image + 末态,'
                       f'根目录共享 INCAR/POTCAR/KPOINTS(INCAR 只补不改补齐 IMAGES/SPRING 等)']
            if copied_count:
                changes.append(f'已带入 {copied_count} 份初/末态能量证据并记录 SHA256。')
            return {'ok': True, 'job_dir': res['job_dir'], 'n_images': res['n_images'],
                    'changes': changes, 'warnings': warns,
                    'endpoint_evidence': endpoint_evidence, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'job_dir': None, 'n_images': 0, 'changes': [],
                    'warnings': [], 'error': str(e)}
