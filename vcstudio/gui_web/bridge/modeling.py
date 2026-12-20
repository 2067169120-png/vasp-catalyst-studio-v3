"""单原子矩阵、金属表面、自旋和溶剂建模。"""
from __future__ import annotations

import os
import tempfile
import time

# SAC 矩阵机时粗估系数(核时·原子⁻¹·作业⁻¹,数量级参考,可解释:Σ原子数 × 系数)
_SAC_EST_COEF = 0.8


class Modeling:
    """单原子矩阵、金属表面、自旋和溶剂建模。"""
    # ── Phase A 引擎:公共小工具 ────────────────────────────────────────────────
    @staticmethod
    def _rotations_tuple(n):
        """取向数 → 绕 z 采样角度(度)。1→(0,);2→(0,180);4→(0,90,180,270);其余均分。"""
        try:
            n = int(n or 1)
        except (TypeError, ValueError):
            n = 1
        n = max(1, n)
        if n == 1:
            return (0,)
        if n == 2:
            return (0, 180)
        if n == 4:
            return (0, 90, 180, 270)
        step = 360.0 / n
        return tuple(int(round(step * i)) for i in range(n))

    @staticmethod
    def _filter_sites(sites, sites_mode):
        """位点策略:'metal_top' 仅金属顶位;其余(全位点)返回全部。"""
        if str(sites_mode) == 'metal_top':
            return [s for s in sites if s.get('kind') == 'top_metal']
        return list(sites)

    @staticmethod
    def _poscar_natoms(text):
        """POSCAR 文本 → 原子数(取首个全整数行即计数行之和;解析不出 → 0)。"""
        for ln in (text or '').splitlines()[5:9]:
            parts = ln.split()
            if parts and all(p.isdigit() for p in parts):
                return sum(int(p) for p in parts)
        return 0

    def _job_from_text(self, poscar_text, incar_path, out_dir, lib):
        """把 POSCAR 文本经既有四件套链落 out_dir + 写 job.yaml + 入台账 →(job_dir, warnings)。

        build 失败向上抛(调用方记 skipped);job.yaml/台账写失败只并入 warnings,
        绝不撤销已生成的四件套(同 gen_run 口径)。
        """
        with tempfile.TemporaryDirectory() as td:
            ppath = os.path.join(td, 'POSCAR')
            with open(ppath, 'w', encoding='utf-8') as f:
                f.write(poscar_text)
            payload = self._job_builder.build_job_dir(
                ppath, incar_path, out_dir, calc_type='slab', lib_root=(lib or None))
        job_dir = payload['out_dir']
        warnings = list(payload.get('warnings') or [])
        try:
            self._manifest.create_from_build(
                job_dir, payload, poscar_path=os.path.join(job_dir, 'POSCAR'),
                validate=True)
            self._ledger.register(job_dir)
        except Exception as e:                            # noqa: BLE001
            warnings.append(f'job.yaml/台账写入失败(不影响四件套):{e}')
        return job_dir, warnings

    # ── 派生计算(作业页):频率(ZPE)/ 电子结构静态 ─────────────────────────────
    def derive_freq(self, job_dir, out_root=None):
        """派生频率作业(F14,ZPE):调 freq_builder 从 CONTCAR+INCAR 派生 → 入台账。

        out_root 缺省 → 与原作业同级;命名 {原名}_freq。
        返回 {'ok','job_dir','changes'(逐条改动 dict),'warnings','error'}。
        """
        try:
            d = (job_dir or '').strip()
            if not d or not os.path.isdir(d):
                return {'ok': False, 'job_dir': None, 'changes': [],
                        'warnings': [], 'error': '作业目录不存在'}
            base = os.path.basename(os.path.normpath(d))
            parent = (out_root or '').strip() or os.path.dirname(os.path.normpath(d))
            out_dir = os.path.join(parent, f'{base}_freq')
            res = self._fb().build_freq_job(d, out_dir)
            warnings = list(res.get('warnings') or [])
            try:
                self._ledger.register(res['out_dir'])
            except Exception as e:                        # noqa: BLE001
                warnings.append(f'台账登记失败(不影响已派生目录):{e}')
            return {'ok': True, 'job_dir': res['out_dir'],
                    'changes': list(res.get('changes') or []),
                    'warnings': warnings, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'job_dir': None, 'changes': [],
                    'warnings': [], 'error': str(e)}

    def derive_estatic(self, job_dir, kinds, out_root=None):
        """派生电子结构静态作业:kinds ⊂ {'pdos','bader','chgdiff'},每类一份 → 入台账。

        命名 {原名}_st_{kind}('_st' 为静态标记)。单类失败只记 skipped,不拖垮其他类。
        返回 {'ok','jobs':[{'kind','job_dir','changes','warnings'}],'skipped':[...],'error'}。
        """
        try:
            d = (job_dir or '').strip()
            if not d or not os.path.isdir(d):
                return {'ok': False, 'jobs': [], 'skipped': [],
                        'error': '作业目录不存在'}
            valid = ('pdos', 'bader', 'chgdiff')
            req = [str(k).strip().lower() for k in (kinds or []) if str(k).strip()]
            picks = [k for k in valid if k in req]        # 保序去重、只留合法
            skipped = [{'kind': k, 'reason': '不支持的静态类型(仅 pdos/bader/chgdiff)'}
                       for k in req if k not in valid]
            if not picks:
                return {'ok': False, 'jobs': [], 'skipped': skipped,
                        'error': '未选择有效的静态类型(pdos/bader/差分电荷)'}
            base = os.path.basename(os.path.normpath(d))
            parent = (out_root or '').strip() or os.path.dirname(os.path.normpath(d))
            es = self._es()
            jobs = []
            for kind in picks:
                out_dir = os.path.join(parent, f'{base}_st_{kind}')
                try:
                    res = es.build_static_job(d, out_dir, purpose=kind)
                except Exception as e:                    # noqa: BLE001 单类失败隔离
                    skipped.append({'kind': kind, 'reason': str(e)})
                    continue
                warnings = list(res.get('warnings') or [])
                try:
                    self._ledger.register(res['out_dir'])
                except Exception as e:                    # noqa: BLE001
                    warnings.append(f'台账登记失败:{e}')
                jobs.append({'kind': kind, 'job_dir': res['out_dir'],
                             'changes': list(res.get('changes') or []),
                             'warnings': warnings})
            return {'ok': bool(jobs), 'jobs': jobs, 'skipped': skipped, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'jobs': [], 'skipped': [], 'error': str(e)}

    # ── SAC 批量建模(生成页) ───────────────────────────────────────────────────
    def molecule_list(self):
        """内置分子库清单(SAC 吸附质 chips 取此)→
        {'ok','molecules':[{name,formula,spin_hint}],'error'}。"""
        try:
            mols = self._sac().molecules
            out = []
            for n in mols.list_molecules():
                try:
                    info = mols.molecule_info(n)
                except Exception:                         # noqa: BLE001
                    info = {}
                out.append({'name': n, 'formula': info.get('formula') or n,
                            'spin_hint': info.get('spin_hint')})
            return {'ok': True, 'molecules': out, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'molecules': [], 'error': str(e)}

    def sac_matrix_preview(self, metals, templates, adsorbates,
                           sites_mode='all', rotations=1):
        """SAC 候选矩阵预览 →
        {'ok','n_slabs','n_configs','n_total_jobs','estimate_note','names','error'}。

        金属 × 模板 × 吸附质 × 位点 × 取向。位点数按模板配位(与金属无关),故每模板建一
        样本 SAC 数位点。机时为粗估(Σ原子数 × 系数),文案注明"粗估"。
        """
        empty = {'ok': False, 'n_slabs': 0, 'n_configs': 0, 'n_total_jobs': 0,
                 'estimate_note': '', 'names': []}
        try:
            metals = [str(m).strip() for m in (metals or []) if str(m).strip()]
            templates = [str(t).strip() for t in (templates or []) if str(t).strip()]
            adsorbates = [str(a).strip() for a in (adsorbates or []) if str(a).strip()]
            if not metals or not templates:
                return {**empty, 'error': '请至少选择一个金属与一个模板'}
            sac = self._sac()
            rots = self._rotations_tuple(rotations)
            n_rot = len(rots)
            n_sites_by_t, natoms_by_t = {}, {}
            for t in templates:
                built = sac.sac_builder.build_sac(t, metals[0])
                sites = sac.sites.enumerate_sac_sites(
                    built['poscar'], built['site_indices'])
                n_sites_by_t[t] = len(self._filter_sites(sites, sites_mode))
                natoms_by_t[t] = self._poscar_natoms(built['poscar'])
            n_slabs = len(metals) * len(templates)
            n_ads = len(adsorbates)
            n_configs = sum(len(metals) * n_sites_by_t[t] * n_ads * n_rot
                            for t in templates)
            n_total = n_slabs + n_configs
            names = [f'{metal}@{t}_clean' for metal in metals for t in templates]
            names += [f'{metal}@{t}_ads_{ads}'
                      for metal in metals for t in templates for ads in adsorbates]
            names = names[:20]
            total_atoms = sum(
                len(metals) * natoms_by_t[t] * (1 + n_sites_by_t[t] * n_ads * n_rot)
                for t in templates)
            est = round(total_atoms * _SAC_EST_COEF)
            estimate_note = (
                f'粗估机时 ≈ {est} 核时(按 Σ原子数({total_atoms})× {_SAC_EST_COEF} '
                f'核时·原子⁻¹ 粗估:{n_slabs} 清洁面 + {n_configs} 吸附构型作业);'
                f'仅数量级参考,实际随体系/收敛差异大。')
            return {'ok': True, 'n_slabs': n_slabs, 'n_configs': n_configs,
                    'n_total_jobs': n_total, 'estimate_note': estimate_note,
                    'names': names, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {**empty, 'error': str(e)}

    def sac_matrix_generate(self, metals, templates, adsorbates, sites_mode='all',
                            rotations=1, incar_path='', out_root=''):
        """SAC 候选矩阵生成:逐个 build_sac → 清洁 slab 作业 + 每个吸附构型作业(用
        job_builder 四件套链,INCAR 用用户提供的)→ 入台账;按 slab 建吸附能项目(清洁面
        + 构型族);引擎可用则同步注册 campaign(记预估机时)。

        返回 {'ok','created','projects','skipped','campaign','error'}。
        """
        try:
            metals = [str(m).strip() for m in (metals or []) if str(m).strip()]
            templates = [str(t).strip() for t in (templates or []) if str(t).strip()]
            adsorbates = [str(a).strip() for a in (adsorbates or []) if str(a).strip()]
            incar = (incar_path or '').strip()
            root = (out_root or '').strip()
            errs = []
            if not metals or not templates:
                errs.append('请至少选择一个金属与一个模板')
            if not incar or not os.path.isfile(incar):
                errs.append('共享 INCAR 不存在')
            if not root:
                errs.append('未选输出根目录')
            if errs:
                return {'ok': False, 'created': 0, 'projects': [],
                        'skipped': [], 'campaign': None, 'error': ';'.join(errs)}
            lib = ''
            try:
                lib = self._config.load_config().get('potcar_lib_root', '') or ''
            except Exception:                             # noqa: BLE001
                pass
            sac = self._sac()
            rots = self._rotations_tuple(rotations)
            created, projects, skipped, tasks = 0, [], [], []
            for metal in metals:
                for template in templates:
                    label = f'{metal}@{template}'
                    try:
                        built = sac.sac_builder.build_sac(template, metal)
                    except Exception as e:                # noqa: BLE001 单体系建模失败隔离
                        skipped.append({'name': label, 'reason': f'建模失败:{e}'})
                        continue
                    base = f'{metal}_{template}'.replace('+', 'p')
                    proj_root = os.path.join(root, base)
                    try:
                        cdir, _cw = self._job_from_text(
                            built['poscar'], incar,
                            os.path.join(proj_root, f'{base}_clean'), lib)
                    except Exception as e:                # noqa: BLE001
                        skipped.append({'name': f'{label} 清洁面', 'reason': str(e)})
                        continue
                    created += 1
                    # 配方注记:标记 SAC 石墨烯来源(层厚收敛据此给「单层无层厚」针对性说明)
                    self._annotate_recipe(cdir, {'kind': 'sac', 'template': template,
                                                 'metal': metal})
                    tasks.append({'id': os.path.basename(cdir), 'dir': cdir,
                                  'natoms': self._poscar_natoms(built['poscar'])})
                    try:
                        sites = self._filter_sites(sac.sites.enumerate_sac_sites(
                            built['poscar'], built['site_indices']), sites_mode)
                    except Exception as e:                # noqa: BLE001
                        skipped.append({'name': f'{label} 位点', 'reason': str(e)})
                        sites = []
                    config_dirs = []
                    for ads in adsorbates:
                        for site in sites:
                            try:
                                texts = sac.sites.place_adsorbate(
                                    built['poscar'], ads, site, rotations=rots)
                            except Exception as e:        # noqa: BLE001 拒绝/失败隔离
                                skipped.append(
                                    {'name': f'{ads}@{site.get("name")}',
                                     'reason': str(e)})
                                continue
                            for i, text in enumerate(texts):
                                deg = rots[i] if i < len(rots) else i
                                cfg_dir = os.path.join(
                                    proj_root,
                                    f'{base}_ads_{ads}_{site.get("name")}_r{deg}')
                                try:
                                    jd, _w = self._job_from_text(text, incar,
                                                                 cfg_dir, lib)
                                except Exception as e:    # noqa: BLE001
                                    skipped.append(
                                        {'name': os.path.basename(cfg_dir),
                                         'reason': str(e)})
                                    continue
                                self._annotate_recipe(
                                    jd, {'kind': 'sac', 'template': template,
                                         'metal': metal, 'adsorbate': ads})
                                config_dirs.append(jd)
                                tasks.append({'id': os.path.basename(jd), 'dir': jd,
                                              'natoms': self._poscar_natoms(text)})
                                created += 1
                    if config_dirs:
                        record = self._save_sac_project(
                            base, proj_root, cdir, config_dirs)
                        if record:
                            projects.append({
                                'project_id': self._workspace_project_id(
                                    record['path'], record['project']),
                                'name': str(record['project'].get('name') or base),
                            })
            campaign = self._register_sac_campaign(root, tasks)
            return self._project_public_result({
                'ok': True, 'created': created, 'projects': projects,
                'skipped': skipped, 'campaign': campaign, 'error': None})
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'created': 0, 'projects': [],
                    'skipped': [], 'campaign': None,
                    'error': self._workspace_public_text(e)}

    def _save_sac_project(self, name, proj_root, clean_dir, config_dirs):
        """Persist one private SAC project record; never return it to the browser."""
        try:
            proj = {'name': name, 'root': proj_root, 'work_mode': 'lis',
                    'members': {'clean_slab': clean_dir, 'gas_ref': None,
                                'configs': list(config_dirs)}}
            self._adsorption.save_project(proj_root, proj)
            pp = os.path.join(proj_root, 'project.yaml')
            try:
                self._adsorption.register_project(pp)
            except Exception:                             # noqa: BLE001 注册失败不致命
                pass
            return {'path': pp, 'project': proj}
        except Exception:                                 # noqa: BLE001 建项目失败不拖垮生成
            return None

    def _register_sac_campaign(self, root, tasks):
        """引擎可用则为本批生成注册 campaign(每作业一任务节点 + 记预估机时)→ 目录|None。

        campaign 不可用/失败一律降级为 None,绝不拖垮生成。
        """
        if not tasks:
            return None
        try:
            cmp = self._cmp()
        except ImportError:
            return None
        try:
            cid = 'sac-' + time.strftime('%Y%m%d-%H%M%S')
            nodes = [cmp.new_task(t['id'], 'relax', job_dir=t['dir']) for t in tasks]
            camp = cmp.init_campaign(
                root, cid, tasks=nodes, title=f'SAC 批量建模 {len(tasks)} 作业',
                hypothesis='SAC 候选矩阵筛选')
            cdir = camp['dir']
            for t in tasks:
                try:
                    est = cmp.estimate_job(t.get('natoms', 1), 1, 'relax', 32)
                    cmp.record_estimate(cdir, t['id'], est)
                except Exception:                         # noqa: BLE001 单条预估失败跳过
                    continue
            self._register_campaign_dir(cdir)
            return cdir
        except Exception:                                 # noqa: BLE001 注册失败降级
            return None

    def _register_campaign_dir(self, cdir):
        """把 campaign 目录记入 config ui.campaign_dirs(供仪表盘 campaign_list 发现)。"""
        try:
            ui = self._config.get_ui_state()
            dirs = list((ui or {}).get('campaign_dirs') or [])
            if cdir not in dirs:
                dirs.append(cdir)
                self._config.set_ui_state(campaign_dirs=dirs)
        except Exception:                                 # noqa: BLE001 记不进注册表不致命
            pass

    # ── 金属 slab 建模(兼容入口;新向导不再向此处扩硬编码) ────────────────────────
    def metal_slab_catalog(self):
        """支持的(结构,晶面)组合 + 晶格常数初猜表 → {'ok','surfaces','guess','error'}。

        guess 为**实验值初猜**表(发表口径须同泛函 EOS/晶胞优化),前端用于自动回填。
        """
        try:
            ms = self._msl()
            return {'ok': True, 'surfaces': ms.supported_surfaces(),
                    'guess': ms.LATTICE_GUESS, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'surfaces': [], 'guess': {}, 'error': str(e)}

    def _annotate_recipe(self, job_dir, recipe):
        """把可再生配方并入 job.yaml 的 inputs.recipe → 是否成功(失败不抛,由调用方记 warning)。"""
        try:
            m = self._manifest.load_manifest(job_dir)
            if not m:
                return False
            inputs = dict(m.get('inputs') or {})
            inputs['recipe'] = dict(recipe or {})
            m['inputs'] = inputs
            self._manifest.save_manifest(job_dir, m)
            return True
        except Exception:                                 # noqa: BLE001
            return False

    def metal_slab_build(self, element, structure, miller, layers, a=None, c=None,
                         nx=3, ny=3, vacuum=15.0, fix_bottom=0, incar_path=None,
                         out_dir=None):
        """建金属 slab 作业(fcc/bcc/hcp 低指数面)——层厚收敛的**可再生入口**。

        - 给 INCAR → 四件套链 + job.yaml + 入台账(同 SAC 矩阵口径);不给 → 仅写
          POSCAR + job.yaml,提示到②生成输入页补全(不假装是完整作业)。
        - job.yaml inputs.recipe 记全部构造参数:之后从该作业派生 conv_thickness 时
          可由配方再生不同层数 slab(不再诚实报错,见 _thickness_builder_from_job)。
        返回 {'ok','job_dir','poscar','description','natoms','warnings','error'}。
        """
        try:
            d = (out_dir or '').strip()
            if not d:
                return {'ok': False, 'job_dir': None, 'poscar': '', 'description': '',
                        'natoms': 0, 'warnings': [], 'error': '未指定输出目录'}
            inc = (incar_path or '').strip()
            if inc and not os.path.isfile(inc):
                return {'ok': False, 'job_dir': None, 'poscar': '', 'description': '',
                        'natoms': 0, 'warnings': [], 'error': f'INCAR 不存在:{inc}'}
            ms = self._msl()
            built = ms.build_metal_slab(
                element, structure, miller, int(layers or 4),
                a=(float(a) if a not in (None, '') else None),
                c=(float(c) if c not in (None, '') else None),
                nx=int(nx or 3), ny=int(ny or 3), vacuum=float(vacuum or 15.0),
                fix_bottom=int(fix_bottom or 0))
            warnings = list(built['warnings'])
            if inc:
                lib = ''
                try:
                    lib = self._config.load_config().get('potcar_lib_root', '') or ''
                except Exception:                         # noqa: BLE001
                    pass
                job_dir, w2 = self._job_from_text(built['poscar'], inc, d, lib)
                warnings += list(w2 or [])
            else:
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'POSCAR'), 'w', encoding='utf-8') as f:
                    f.write(built['poscar'])
                m = self._manifest.new_manifest(
                    job_id=os.path.basename(os.path.normpath(d)),
                    system=built['poscar'].splitlines()[0].strip(),
                    task_type='relax', calc_type='slab',
                    inputs={'natoms': built['natoms']}, warnings=warnings)
                self._manifest.save_manifest(d, m)
                job_dir = d
                warnings.append('未给 INCAR:仅写出 POSCAR 与 job.yaml(含可再生配方);'
                                '请到「②生成输入」页补全 INCAR/KPOINTS/POTCAR。')
            if not self._annotate_recipe(job_dir, built['recipe']):
                warnings.append('配方写入 job.yaml 失败:层厚收敛派生将退回诚实报错路径。')
            return {'ok': True, 'job_dir': job_dir, 'poscar': built['poscar'],
                    'description': built['description'], 'natoms': built['natoms'],
                    'warnings': warnings, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'job_dir': None, 'poscar': '', 'description': '',
                    'natoms': 0, 'warnings': [], 'error': str(e)}

    def _thickness_builder_from_job(self, job_dir):
        """作业 job.yaml 的 inputs.recipe → (slab_builder_fn|None, 针对性中文说明|None)。

        metal_slab 配方 → 层数再生器(层厚收敛真跑);sac 配方 → 单层无层厚概念的针对性
        说明;无配方 → (None, None)(走 conv_scan 默认诚实 note);配方损坏 → 错误说明。
        """
        try:
            m = self._manifest.load_manifest(job_dir)
        except Exception:                                 # noqa: BLE001
            m = None
        inputs = (m or {}).get('inputs')
        recipe = inputs.get('recipe') if isinstance(inputs, dict) else None
        if not isinstance(recipe, dict) or not recipe:
            return None, None
        kind = recipe.get('kind')
        if kind == 'sac':
            return None, ('该作业来自石墨烯 SAC 建模:单层二维基底没有「层厚」概念,'
                          '层厚收敛不适用;可改做超胞尺寸(nx×ny)或真空层收敛。')
        if kind != 'metal_slab':
            return None, f'job.yaml 配方 kind={kind!r} 未知,无法再生不同层数 slab。'
        try:
            return self._msl().slab_builder_from_recipe(recipe), None
        except Exception as e:                            # noqa: BLE001
            return None, f'配方无法再生 slab:{e}'

    # ── 多自旋并跑(生成页 / 作业页) ────────────────────────────────────────────
    def spin_family_generate(self, poscar, incar, out_root):
        """多自旋并跑(F3):结构+INCAR → NM/LS/HS 家族作业组(spin_scan)→ 入台账。

        返回 {'ok','variants':[{name,job_dir,magmom,changes,warnings}],'error'}。
        """
        try:
            pos = (poscar or '').strip()
            inc = (incar or '').strip()
            root = (out_root or '').strip()
            errs = []
            if not pos or not os.path.isfile(pos):
                errs.append('POSCAR 文件不存在')
            if not inc or not os.path.isfile(inc):
                errs.append('INCAR 文件不存在')
            if not root:
                errs.append('未选输出根目录')
            if errs:
                return {'ok': False, 'variants': [], 'error': ';'.join(errs)}
            lib = ''
            try:
                lib = self._config.load_config().get('potcar_lib_root', '') or ''
            except Exception:                             # noqa: BLE001
                pass
            base_name = os.path.splitext(os.path.basename(pos))[0] or 'spin'
            with tempfile.TemporaryDirectory() as td:
                base_dir = os.path.join(td, base_name)
                payload = self._job_builder.build_job_dir(
                    pos, inc, base_dir, calc_type='slab', lib_root=(lib or None))
                try:
                    self._manifest.create_from_build(
                        payload['out_dir'], payload, poscar_path=pos, validate=True)
                except Exception:                         # noqa: BLE001 基座 manifest 失败不致命
                    pass
                variants = self._sp().build_spin_variants(base_dir, root)
            out = []
            for v in variants:
                warnings = list(v.get('warnings') or [])
                try:
                    self._ledger.register(v['out_dir'])
                except Exception as e:                    # noqa: BLE001
                    warnings.append(f'台账登记失败:{e}')
                out.append({'name': v.get('name'), 'job_dir': v.get('out_dir'),
                            'magmom': v.get('magmom'),
                            'changes': list(v.get('changes') or []),
                            'warnings': warnings})
            return {'ok': True, 'variants': out, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'variants': [], 'error': str(e)}

    def spin_family_compare(self, dirs):
        """同家族(_nm/_ls/_hs)全 DONE 后判自旋基态 + 磁矩审计(spin_scan)。

        返回 {'ok','ground'(pick_ground_state 结果),'audits':[{dir,name,...}],'error'}。
        """
        try:
            dirs = [str(d).strip() for d in (dirs or []) if str(d).strip()]
            if not dirs:
                return {'ok': False, 'ground': None, 'audits': [],
                        'error': '未提供作业目录'}
            sp = self._sp()
            ground = sp.pick_ground_state(dirs)
            audits = []
            for d in dirs:
                name = os.path.basename(os.path.normpath(d))
                outcar_path = os.path.join(d, 'OUTCAR')
                if not os.path.isfile(outcar_path):
                    audits.append({'dir': d, 'name': name, 'audited': False,
                                   'warning': '缺 OUTCAR,无法审计磁矩'})
                    continue
                with open(outcar_path, 'r', encoding='utf-8', errors='replace') as f:
                    outcar = f.read()
                m = self._manifest.load_manifest(d) or {}
                init = (m.get('inputs') or {}).get('spin_magmom')
                a = self._sp().audit_magmom(outcar, init)
                audits.append({'dir': d, 'name': name, **a})
            result = {'ok': True, 'ground': ground, 'audits': audits, 'error': None}
            try:
                from vcstudio.project import special_report
                parent = os.path.dirname(os.path.normpath(dirs[0]))
                result['report_file'] = special_report.write(
                    '多自旋态比较报告', result, dirs,
                    os.path.join(parent, 'vcstudio-spin-comparison-report.html'))
            except Exception as report_error:             # noqa: BLE001
                result['report_file'] = None
                result['report_error'] = str(report_error)
            return result
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'ground': None, 'audits': [], 'error': str(e)}

    def solvent_presets(self):
        """溶剂配比预设清单 → {'ok','presets':[{key,recipe,label}],'error'}(溶剂化小卡下拉)。"""
        try:
            sv = self._sv()
            presets = [{'key': k, 'recipe': [[nm, n] for nm, n in v],
                        'label': '、'.join(f'{n}×{nm}' for nm, n in v)}
                       for k, v in sv.SOLVENT_PRESETS.items()]
            return {'ok': True, 'presets': presets, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'presets': [], 'error': str(e)}

    def build_solvated(self, core='Li2S3', solvents='lis_electrolyte', box=18.0,
                       min_sep=2.5, seed=42, save_to=None):
        """组装显式溶剂化复合物(核 + 溶剂 → 立方盒 POSCAR)→ {'ok','poscar','n_atoms','note',
        'saved_to','error'}。solvents 可为预设 key 或 [[名,个数],...];save_to 给了则落盘。"""
        try:
            sv = self._sv()
            if isinstance(solvents, (list, tuple)) and not isinstance(solvents, str):
                recipe = [(str(nm), int(cnt)) for nm, cnt in solvents]
            else:
                recipe = str(solvents)
            res = sv.build_solvated_complex(
                core=str(core or 'Li2S3'), solvents=recipe,
                box=float(box), min_sep=float(min_sep), seed=int(seed))
            saved = None
            dest = (save_to or '').strip()
            if dest:
                with open(dest, 'w', encoding='utf-8') as f:
                    f.write(res['poscar'])
                saved = dest
            # 另写一份到临时 POSCAR,供前端「载入编辑器」经 struct_load 读取
            temp_path = None
            try:
                fd, temp_path = tempfile.mkstemp(prefix='vcs_solv_', suffix='_POSCAR')
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    f.write(res['poscar'])
            except Exception:                             # noqa: BLE001 临时文件失败不致命
                temp_path = None
            return {'ok': True, 'poscar': res['poscar'], 'n_atoms': res.get('n_atoms'),
                    'note': res.get('note', ''), 'saved_to': saved,
                    'temp_path': temp_path, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'poscar': None, 'n_atoms': 0, 'note': '',
                    'saved_to': None, 'error': str(e)}
