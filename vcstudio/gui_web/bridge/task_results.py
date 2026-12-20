"""任务结果解析、物性计算与能量计算器。"""
from __future__ import annotations

import math
import os


class TaskResults:
    """任务结果解析、物性计算与能量计算器。"""
    # ── P0-2 形成能/结合能计算器 ───────────────────────────────────────────────
    # 位置或关键字参(非 keyword-only):前端经 pywebview 桥按位置传参,keyword-only 会断桥。
    def formation_binding_calc(self, sac_dir, substrate_dir=None,
                               atom_energies=None, chem_pots=None):
        return self._formation_binding_calc(
            sac_dir, substrate_dir, atom_energies, chem_pots,
            write_report=True)

    def _formation_binding_calc(self, sac_dir, substrate_dir=None,
                                atom_energies=None, chem_pots=None, *,
                                write_report=False):
        """形成能/结合能计算器:DONE/完整性/方法闸 → references 计算 + σ。

        - sac_dir:单原子催化剂(SAC)作业目录(读 OSZICAR 末 E0 作 E_sac,读 CONTCAR/POSCAR 组成)。
        - substrate_dir:含空位、未嵌金属的基底作业目录(E_substrate);Eb 与 Ef 都相对它。
        - atom_energies:{元素: 孤立原子能量 eV}(结合能用金属原子能;缺 → 无法算 Eb 的中文提示)。
        - chem_pots:{元素: 化学势 μ eV/atom}(形成能用;counts 取 SAC−基底 组成差)。
        返回 {'ok','e_sac','e_substrate','metal','counts','binding_energy','formation_energy',
        'sigma','stable','stability_note','hints','warnings','error'}。缺量只提示、绝不编造。
        """
        try:
            from vcstudio.project import energy_gate

            sd = (sac_dir or '').strip()
            if not sd or not os.path.isdir(sd):
                return {'ok': False, 'e_sac': None, 'e_substrate': None, 'metal': None,
                        'counts': {}, 'binding_energy': None, 'formation_energy': None,
                        'sigma': None, 'stable': None, 'stability_note': None,
                        'hints': [], 'warnings': [], 'method_check': None,
                        'error': 'SAC 作业目录不存在'}
            e_sac, sac_manifest, completion_notes = energy_gate.validate_done_energy(
                sd, 'SAC 作业', self._manifest)
            refs = self._refs()
            hints, warnings, completion_evidence = [], [], list(completion_notes)
            sac_counts = self._species_counts(self._read_struct_text(sd) or '')

            # 基底能量 + 组成
            e_sub, sub_counts, sub_manifest = None, {}, None
            sub = (substrate_dir or '').strip()
            if sub and os.path.isdir(sub):
                e_sub, sub_manifest, sub_notes = energy_gate.validate_done_energy(
                    sub, '基底作业', self._manifest)
                completion_evidence.extend(sub_notes)
                sub_counts = self._species_counts(self._read_struct_text(sub) or '')
            elif sub:
                raise ValueError('基底作业目录不存在')

            method_check = None
            if sub_manifest is not None:
                method_check = energy_gate.compare_methods([
                    energy_gate.method_record(sd, sac_manifest, 'SAC'),
                    energy_gate.method_record(sub, sub_manifest, '基底'),
                ], require_same_kpoints=True)
                warnings.extend(method_check['warnings'])
                if method_check['status'] == 'incompatible':
                    return {'ok': False, 'e_sac': e_sac, 'e_substrate': e_sub,
                            'metal': None, 'counts': {}, 'binding_energy': None,
                            'formation_energy': None, 'sigma': None, 'stable': None,
                            'stability_note': None, 'hints': [], 'warnings': warnings,
                            'method_check': method_check, 'evidence': completion_evidence,
                            'error': '方法不一致，能量不可直接相减：'
                                     + '；'.join(method_check['issues'])}

            # 组成差 counts(SAC − 基底);金属 = 差值为正且在 atom_energies 中的元素
            delta = {}
            if sac_counts and sub_counts:
                for el in set(sac_counts) | set(sub_counts):
                    d = sac_counts.get(el, 0) - sub_counts.get(el, 0)
                    if d != 0:
                        delta[el] = d
            ae = {}
            for k, v in (atom_energies or {}).items():
                try:
                    ae[str(k)] = float(v)
                except (TypeError, ValueError):
                    continue
            if ae:
                warnings.append('孤立原子能量为手工输入；请确认其泛函、赝势、ENCUT 和自旋口径与 SAC 一致')
            added = [el for el, d in delta.items() if d > 0 and el in ae]
            metal = None
            if len(added) == 1:
                metal = added[0]
            elif added:
                metal = added[0]
            elif len(ae) == 1:
                metal = next(iter(ae))

            # 结合能 Eb + σ 稳定性
            eb, sigma, stable, stab_note = None, None, None, None
            if e_sub is None and sub:
                pass                                       # 已在上面提示
            elif not sub:
                hints.append('结合能需基底作业(含空位、未嵌金属)的能量;请选「基底作业目录」。')
            elif not ae:
                hints.append('结合能需金属孤立原子能量;请填「金属原子能量」(元素→eV)。')
            elif metal is None:
                hints.append('无法判定嵌入的金属元素(SAC 与基底组成差不明确);'
                             '请确认所选作业,或让金属原子能量只含目标金属。')
            else:
                eb = refs.binding_energy(e_sac, e_sub, ae[metal])
                try:
                    ecoh = refs.cohesive_energy(metal)
                    verdict = refs.stability_verdict(eb, ecoh)
                    sigma, stable, stab_note = verdict['sigma'], verdict['stable'], verdict['note']
                except ValueError as ve:
                    hints.append(f'稳定性 σ 需金属内聚能:{ve}')

            # 形成能 Ef(以基底为参考,counts 取组成差,μ 取 chem_pots)
            ef = None
            cp = {}
            for k, v in (chem_pots or {}).items():
                try:
                    cp[str(k)] = float(v)
                except (TypeError, ValueError):
                    continue
            if cp:
                warnings.append('化学势为手工输入参考；请确认其参考态与本次 DFT 方法口径一致')
            if e_sub is None:
                if not sub:
                    hints.append('形成能需参考态(基底)作业能量;请选基底作业目录。')
            elif not delta:
                hints.append('形成能需 SAC 与基底的组成差(判掺入/移除的物种);'
                             '请确认两作业结构可解析组成。')
            elif not cp:
                hints.append('形成能需各变动物种的化学势 μ(eV/atom);请填「化学势」。')
            else:
                try:
                    ef = refs.formation_energy(e_sac, e_sub, cp, delta)
                except ValueError as ve:
                    hints.append(f'形成能:{ve}')

            result = {'ok': (eb is not None) or (ef is not None),
                      'e_sac': e_sac, 'e_substrate': e_sub, 'metal': metal,
                      'counts': delta, 'binding_energy': eb, 'formation_energy': ef,
                      'sigma': sigma, 'stable': stable, 'stability_note': stab_note,
                      'hints': hints, 'warnings': warnings, 'method_check': method_check,
                      'evidence': completion_evidence, 'error': None}
            if result['ok'] and write_report:
                try:
                    from vcstudio.project import special_report
                    evidence_dirs = [sd] + ([sub] if sub else [])
                    result['report_file'] = special_report.write(
                        '形成能 / 结合能报告', result, evidence_dirs,
                        os.path.join(sd, 'vcstudio-formation-binding-report.html'))
                except Exception as report_error:         # noqa: BLE001
                    result['report_file'] = None
                    warnings.append(f'报告生成失败：{report_error}')
            else:
                result['report_file'] = None
            return result
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'e_sac': None, 'e_substrate': None, 'metal': None,
                    'counts': {}, 'binding_energy': None, 'formation_energy': None,
                    'sigma': None, 'stable': None, 'stability_note': None,
                    'hints': [], 'warnings': [], 'method_check': None, 'error': str(e)}

    # ── P0-4 差分电荷合成(三作业 CHGCAR → CHGDIFF.vasp + 面平均) ──────────────────
    def compute_chgdiff(self, ab_dir, a_dir, b_dir, out_dir=None):
        """差分电荷合成:三作业 CHGCAR → chgdiff.compute_chgdiff 出 CHGDIFF.vasp + 面平均 Δρ̄(z)。

        返回 {'ok','out','max','min','n_grid','profile':{'z','rho','axis'},'error'}。
        任一 CHGCAR 缺失/网格或晶格不一致/原子数不守恒 → 中文 error(引擎硬校验冒泡),不静默错算。
        """
        try:
            from vcstudio.project import energy_gate

            paths = {}
            method_records = []
            warnings = []
            for tag, dd in (('AB', ab_dir), ('A', a_dir), ('B', b_dir)):
                d = (dd or '').strip()
                if not d or not os.path.isdir(d):
                    return {'ok': False, 'out': None, 'max': None, 'min': None,
                            'n_grid': 0, 'profile': {}, 'error': f'{tag} 作业目录不存在'}
                cp = os.path.join(d, 'CHGCAR')
                if not os.path.isfile(cp):
                    return {'ok': False, 'out': None, 'max': None, 'min': None,
                            'n_grid': 0, 'profile': {},
                            'error': f'{tag} 作业目录缺 CHGCAR;差分电荷需三体系各自自洽 CHGCAR,'
                                     '请先跑完三个静态作业。'}
                _energy, job_manifest, completion_notes = \
                    energy_gate.validate_done_energy(d, f'{tag} 作业', self._manifest)
                warnings.extend(completion_notes)
                method_records.append(
                    energy_gate.method_record(d, job_manifest, tag))
                paths[tag] = cp
            method_check = energy_gate.compare_methods(
                method_records, require_same_kpoints=True)
            warnings.extend(method_check['warnings'])
            if method_check['status'] == 'incompatible':
                return {'ok': False, 'out': None, 'max': None, 'min': None,
                        'n_grid': 0, 'profile': {}, 'warnings': warnings,
                        'method_check': method_check, 'report_file': None,
                        'error': 'AB/A/B 方法不一致，差分电荷不可相减：'
                                 + '；'.join(method_check['issues'])}
            out = (out_dir or '').strip() or os.path.dirname(paths['AB'])
            os.makedirs(out, exist_ok=True)
            out_path = os.path.join(out, 'CHGDIFF.vasp')
            chg = self._chg()
            res = chg.compute_chgdiff(paths['AB'], paths['A'], paths['B'], out_path)
            profile = {}
            try:
                profile = chg.plane_averaged(out_path, 'z')
            except Exception:                             # noqa: BLE001 面平均失败不挡主产物
                profile = {}
            result = {'ok': True, 'out': res['out'], 'max': res['max'],
                      'min': res['min'], 'n_grid': res['n_grid'], 'profile': profile,
                      'warnings': warnings, 'method_check': method_check, 'error': None}
            try:
                from vcstudio.project import special_report
                result['report_file'] = special_report.write(
                    '差分电荷报告', result,
                    [(ab_dir or '').strip(), (a_dir or '').strip(), (b_dir or '').strip()],
                    os.path.join(out, 'vcstudio-charge-difference-report.html'))
            except Exception as report_error:             # noqa: BLE001
                result['report_file'] = None
                warnings.append(f'报告生成失败：{report_error}')
            return result
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'out': None, 'max': None, 'min': None, 'n_grid': 0,
                    'profile': {}, 'warnings': [], 'method_check': None,
                    'report_file': None, 'error': str(e)}

    # ── P0-3 VASPsol 隐式溶剂化预览(将写入的键 + 补丁编译 warning) ─────────────────
    def vaspsol_preview(self, eb_k=78.4, enabled=True):
        """VASPsol 隐式溶剂化预览:incar_builder.vaspsol_keys → 将写入的 INCAR 键 + 补丁编译 warning。

        返回 {'ok','keys','incar_lines','warning','error'}。供②生成页「高级」区在勾选前后展示
        (标准 VASP 无 VASPsol 会**静默**给真空结果的陷阱一并提醒,绝不假装已溶剂化)。
        """
        try:
            ib = self._ib()
            keys = ib.vaspsol_keys(bool(enabled), eb_k=float(eb_k))
            return {'ok': True, 'keys': keys, 'incar_lines': self._incar_lines_from(keys),
                    'warning': getattr(ib, 'VASPSOL_ADVISORY', ''), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'keys': {}, 'incar_lines': [], 'warning': '', 'error': str(e)}

    def vaspsol_pair_calc(self, vacuum_dir, solvent_dir, out_path=None):
        """校验同几何真空/溶剂配对，计算 ΔE_solv 并原子写可追溯 HTML 报告。"""
        try:
            from vcstudio.project import vaspsol
            result = vaspsol.write_report(
                str(vacuum_dir or '').strip(), str(solvent_dir or '').strip(),
                str(out_path).strip() if out_path else None)
            result['error'] = None
            return result
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e), 'report_file': None}

    # ── ④结果分析页·任务解析(按 task_type 自动解析 + 出图) ──────────────────────
    @staticmethod
    def _osz_energy(job_dir):
        """OSZICAR 末态自洽能 E0 → float|None(未跑完/缺文件 → None)。"""
        try:
            p = os.path.join(job_dir, 'OSZICAR')
            if not os.path.isfile(p):
                return None
            e = None
            with open(p, encoding='utf-8', errors='replace') as f:
                for ln in f:
                    if 'E0=' in ln:
                        try:
                            e = float(ln.split('E0=')[1].split()[0])
                        except (IndexError, ValueError):
                            pass
            return e
        except Exception:                                 # noqa: BLE001
            return None

    @staticmethod
    def _poscar_volume(job_dir):
        """CONTCAR/POSCAR 晶胞体积(Å³)，复用完整 VASP 缩放语义解析。"""
        try:
            from vcstudio.generate.poscar import read_cell_vectors

            for name in ('CONTCAR', 'POSCAR'):
                p = os.path.join(job_dir, name)
                if not os.path.isfile(p):
                    continue
                with open(p, encoding='utf-8', errors='replace') as handle:
                    a = read_cell_vectors(handle.read())
                det = (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                       - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                       + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
                return abs(det)
            return None
        except Exception:                                 # noqa: BLE001
            return None

    @staticmethod
    def _outcar_efermi(job_dir):
        """OUTCAR 费米能 E-fermi → float|None。"""
        try:
            import re as _re
            p = os.path.join(job_dir, 'OUTCAR')
            if not os.path.isfile(p):
                return None
            ef = None
            with open(p, encoding='utf-8', errors='replace') as f:
                for ln in f:
                    if 'E-fermi' in ln:
                        m = _re.search(r'E-fermi\s*:\s*([-\d.]+)', ln)
                        if m:
                            ef = float(m.group(1))
            return ef
        except Exception:                                 # noqa: BLE001
            return None

    def _infer_task_kind(self, d):
        """从 manifest task_type 或目录内容推断 23 类任务；未知时不猜成 VASP。"""
        try:
            m = self._manifest.load_manifest(d)
            tt = str((m or {}).get('task_type') or '').lower()
            key = self._ta().normalize_task_key(tt)
            if self._ta().capability(key).get('known'):
                return key
        except Exception:                                 # noqa: BLE001
            pass
        try:
            subs = [x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x))]
        except OSError:
            subs = []
        if any(x.startswith('eos_') for x in subs):
            return 'eos'
        if any(x.split('_')[0] in ('encut', 'kmesh', 'vac', 'thick', 'slab') for x in subs):
            return 'conv_encut'
        if any(x.isdigit() and len(x) == 2 for x in subs):
            return 'neb'
        if os.path.isfile(os.path.join(d, 'LOCPOT')):
            return 'workfunction'
        if os.path.isfile(os.path.join(d, 'EIGENVAL')):
            return 'bands'
        if os.path.isfile(os.path.join(d, 'XDATCAR')):
            return 'aimd'
        if os.path.isfile(os.path.join(d, 'ACF.dat')):
            return 'bader'
        if os.path.isfile(os.path.join(d, 'ELFCAR')):
            return 'elf'
        if os.path.isfile(os.path.join(d, 'DOSCAR')):
            return 'dos_pdos'
        return ''

    def _analysis_envelope(self, result, key):
        """给旧解析器返回补统一 capability 字段，保持既有 result/figure 契约。"""
        cap = self._ta().capability(key)
        out = dict(result or {})
        out.setdefault('kind', cap.get('task_key') or key or None)
        out['supported'] = cap.get('analysis_status') not in ('unsupported', 'dedicated')
        out['analysis_status'] = cap.get('analysis_status', 'unsupported')
        out['report_supported'] = bool(cap.get('report_supported'))
        out['next_action'] = cap.get('next_action', '')
        return out

    def analyze_task(self, job_dir, kind=None):
        """统一任务解析：按 23 类能力矩阵分发；未接解析器时返回明确下一步，不编结果。"""
        try:
            d = (job_dir or '').strip()
            if not d or not os.path.isdir(d):
                return {'ok': False, 'kind': None, 'result': None, 'figure': None,
                        'summary': '', 'files': [], 'error': '作业目录不存在'}
            engine = self._ta().job_engine(d)
            if engine not in ('vasp', 'gaussian', 'cp2k', 'castep'):
                return {'ok': False, 'kind': None, 'result': None, 'figure': None,
                        'summary': '', 'files': [], 'supported': False,
                        'analysis_status': 'unsupported', 'report_supported': False,
                        'next_action': '请在 job.yaml inputs.engine 中选择已接入引擎。',
                        'error': f'未接入计算引擎：{engine}'}
            raw = (kind or '').strip().lower() or self._infer_task_kind(d)
            if not raw and engine != 'vasp':
                raw = self._ta().engine_task_key(d)
            k = self._ta().normalize_task_key(raw)
            cap = self._ta().capability(k)
            if not cap.get('known'):
                return {'ok': False, 'kind': k or None, 'result': None, 'figure': None,
                        'summary': '', 'files': [], 'supported': False,
                        'analysis_status': 'unsupported', 'report_supported': False,
                        'next_action': cap.get('next_action', ''),
                        'error': '无法识别任务类型；请在设置页选择本次计算类型。'}
            route = cap['route']
            # 非 VASP 作业统一走自己的主输出解析器；禁止因为用户选了
            # relax/static/freq 而去读取不存在的 OSZICAR/OUTCAR。
            if engine != 'vasp':
                out = self._ta().analyze_engine_outputs(d, engine=engine, task_key=k)
            elif route == 'conv':
                out = self._analyze_conv(d)
                out['kind'] = 'conv' if raw == 'conv' else k
            elif route == 'eos':
                out = self._analyze_eos(d)
            elif route == 'bands':
                out = self._analyze_bands(d)
            elif route == 'workfunction':
                out = self._analyze_workfunction(d)
            elif route == 'dos':
                out = self._ta().analyze_dos(d)
            elif route == 'bader':
                out = self._ta().analyze_bader(d)
            elif route == 'chgdiff':
                out = self._ta().analyze_chgdiff(d)
            elif route == 'elf':
                out = self._ta().analyze_elf(d)
            elif route == 'generic':
                out = self._ta().analyze_vasp_outputs(d, k)
            elif route == 'freq':
                out = self._ta().analyze_frequency(d)
            elif route == 'aimd':
                out = self._ta().analyze_aimd(d)
            elif route == 'neb':
                out = self._ta().analyze_neb(d)
            elif route == 'artifact':
                out = self._ta().inspect_artifacts(d, k)
            else:  # 专用多作业/参考态计算器，不能对单目录伪造结果
                out = {'ok': False, 'kind': k, 'result': None, 'figure': None,
                       'summary': '', 'files': [],
                       'error': f'{k} 需要专用多作业流程，不能从一个目录独立得出结论。'}
            return self._analysis_envelope(out, k)
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'kind': None, 'result': None, 'figure': None,
                    'summary': '', 'files': [], 'error': str(e)}

    def task_report(self, job_dir, save_to, kind=None):
        """为任意已登记任务生成带文件指纹的报告；解析失败会原样写入而非隐藏。"""
        try:
            d = (job_dir or '').strip()
            out = (save_to or '').strip()
            if not d or not os.path.isdir(d):
                return {'ok': False, 'file': None, 'analysis': None,
                        'error': '作业目录不存在'}
            if not out:
                return {'ok': False, 'file': None, 'analysis': None,
                        'error': '未指定报告路径'}
            analysis = self.analyze_task(d, kind=kind)
            key = self._ta().normalize_task_key(kind or analysis.get('kind'))
            saved = self._ta().write_trace_report(d, analysis, out, task_key=key)
            return {'ok': True, 'file': saved, 'analysis': analysis,
                    'analysis_ok': bool(analysis.get('ok')), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'file': None, 'analysis': None, 'error': str(e)}

    def _analyze_conv(self, d):
        subs = sorted(os.path.join(d, x) for x in os.listdir(d)
                      if os.path.isdir(os.path.join(d, x))
                      and x.split('_')[0] in ('encut', 'kmesh', 'vac', 'thick', 'slab'))
        dirs = subs or [d]
        cs = self._cs()
        res = cs.analyze_series(dirs)
        fig = None
        try:
            pts = [p for p in (res.get('points') or []) if p.get('energy') is not None]
            if pts:
                out_png = os.path.join(d, 'convergence.png')
                cs.conv_plot(pts, out_png, converged_at=res.get('converged_at'))
                fig = out_png
        except Exception:                                 # noqa: BLE001 出图失败不挡解析
            fig = None
        return {'ok': True, 'kind': 'conv', 'result': res, 'figure': fig,
                'summary': res.get('note', ''),
                'files': [fig] if fig else [], 'error': None}

    def _analyze_eos(self, d):
        subs = sorted(os.path.join(d, x) for x in os.listdir(d)
                      if os.path.isdir(os.path.join(d, x)) and x.startswith('eos_'))
        dirs = subs or [d]
        vols, ens = [], []
        for jd in dirs:
            v, e = self._poscar_volume(jd), self._osz_energy(jd)
            if v is not None and e is not None:
                vols.append(v)
                ens.append(e)
        if len(vols) < 3:
            return {'ok': False, 'kind': 'eos', 'result': None, 'figure': None,
                    'summary': '', 'files': [],
                    'error': f'EOS 拟合需 ≥3 个含体积/能量的作业(现有 {len(vols)} 个,尚未跑完?)'}
        eos = self._eos_()
        fit = eos.fit_birch_murnaghan(vols, ens)
        fig = None
        try:
            out_png = os.path.join(d, 'eos.png')
            eos.eos_plot([{'volume': v, 'energy': e} for v, e in zip(vols, ens)],
                         fit, out_png)
            fig = out_png
        except Exception:                                 # noqa: BLE001
            fig = None
        summary = (f"V0 = {fit.get('v0'):.3f} Å³,E0 = {fit.get('e0'):.4f} eV,"
                   f"B0 = {fit.get('b0_gpa'):.1f} GPa,B0' = {fit.get('b0_prime'):.2f},"
                   f"R² = {fit.get('r2'):.4f}") if fit else ''
        return {'ok': True, 'kind': 'eos', 'result': fit, 'figure': fig,
                'summary': summary, 'files': [fig] if fig else [], 'error': None}

    def _analyze_bands(self, d):
        src = None
        for name in ('EIGENVAL', 'vasprun.xml'):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                src = open(p, encoding='utf-8', errors='replace').read()
                break
        if src is None:
            return {'ok': False, 'kind': 'bands', 'result': None, 'figure': None,
                    'summary': '', 'files': [], 'error': '未找到 EIGENVAL / vasprun.xml'}
        bp = self._bp()
        ef = self._outcar_efermi(d)
        data = bp.parse_bands(src, efermi=ef)
        gap = data.get('gap') or {}
        fig = None
        try:
            out_png = os.path.join(d, 'band.png')
            bp.band_plot(data, out_png, efermi=ef)
            fig = out_png
        except Exception:                                 # noqa: BLE001
            fig = None
        if gap.get('metal'):
            summary = '金属性(无带隙)。'
        elif gap.get('value') is not None:
            summary = (f"带隙 = {gap['value']:.3f} eV"
                       f"({'直接' if gap.get('direct') else '间接'}带隙)。")
        else:
            summary = gap.get('note', '未能判定带隙。')
        return {'ok': True, 'kind': 'bands', 'result': {'gap': gap}, 'figure': fig,
                'summary': summary, 'files': [fig] if fig else [], 'error': None}

    def _analyze_workfunction(self, d):
        locpot = os.path.join(d, 'LOCPOT')
        if not os.path.isfile(locpot):
            return {'ok': False, 'kind': 'workfunction', 'result': None, 'figure': None,
                    'summary': '', 'files': [], 'error': '未找到 LOCPOT'}
        wf = self._wf()
        ef = self._outcar_efermi(d)
        if ef is None:
            return {'ok': False, 'kind': 'workfunction', 'result': None, 'figure': None,
                    'summary': '', 'files': [], 'error': '未能从 OUTCAR 读到费米能 E-fermi'}
        planar = wf.parse_locpot_planar(locpot)
        res = wf.work_function(planar['v_planar'], planar['z'], ef)
        fig = None
        try:
            out_png = os.path.join(d, 'work_function.png')
            wf.wf_plot(planar['v_planar'], planar['z'], ef, out_png,
                       vacuum_level=res.get('vacuum_level'), phi=res.get('phi'))
            fig = out_png
        except Exception:                                 # noqa: BLE001
            fig = None
        phi = res.get('phi')
        summary = (f"功函数 φ = {phi:.3f} eV(真空能级 {res.get('vacuum_level'):.3f} eV,"
                   f"E_F = {ef:.3f} eV)。") if phi is not None else res.get('note', '')
        return {'ok': True, 'kind': 'workfunction', 'result': res, 'figure': fig,
                'summary': summary, 'files': [fig] if fig else [], 'error': None}

    def surface_energy_calc(self, slab_dir, bulk_dir, e_bulk_per_atom=None, area=None):
        return self._surface_energy_calc(
            slab_dir, bulk_dir, e_bulk_per_atom, area, write_report=True)

    def _surface_energy_calc(self, slab_dir, bulk_dir, e_bulk_per_atom=None, area=None,
                             *, write_report=False):
        """表面能计算器:选 slab + bulk 作业 → γ (J/m²)。面积从 slab POSCAR 自动算。

        slab/bulk 都必须通过 DONE + 干净收尾闸，已知方法冲突拒绝大数相减。
        e_bulk_per_atom 缺省时由 bulk 作业能量与原子数现算;area 缺省时由 slab POSCAR
        的 a×b 叉积面积算。返回 {'ok','gamma_jm2','area_a2','e_slab','n_slab','e_bulk_per_atom',
        'note','error'}。
        """
        try:
            from vcstudio.project import energy_gate

            sd = (slab_dir or '').strip()
            if not sd or not os.path.isdir(sd):
                return {'ok': False, 'gamma_jm2': None, 'warnings': [],
                        'method_check': None, 'error': 'slab 作业目录不存在'}
            e_slab, slab_manifest, completion_notes = energy_gate.validate_done_energy(
                sd, 'slab 作业', self._manifest)
            warnings, completion_evidence = [], list(completion_notes)
            n_slab = self._poscar_natoms(self._read_poscar_text(sd))
            if not n_slab:
                return {'ok': False, 'gamma_jm2': None, 'warnings': warnings,
                        'method_check': None, 'error': '无法从 slab POSCAR 读原子数'}
            se = self._se()
            if area in (None, ''):
                area = se.area_from_poscar(self._read_poscar_text(sd))
            e_bpa = e_bulk_per_atom
            method_check = None
            if e_bpa in (None, ''):
                bd = (bulk_dir or '').strip()
                if not bd or not os.path.isdir(bd):
                    return {'ok': False, 'gamma_jm2': None, 'warnings': warnings,
                            'method_check': None,
                            'error': 'bulk 作业目录不存在(或直接填体相每原子能)'}
                e_bulk, bulk_manifest, bulk_notes = energy_gate.validate_done_energy(
                    bd, 'bulk 作业', self._manifest)
                completion_evidence.extend(bulk_notes)
                n_bulk = self._poscar_natoms(self._read_poscar_text(bd))
                if not n_bulk:
                    return {'ok': False, 'gamma_jm2': None, 'warnings': warnings,
                            'method_check': None,
                            'error': 'bulk 作业无可解析能量/原子数'}
                method_check = energy_gate.compare_methods([
                    energy_gate.method_record(sd, slab_manifest, 'slab'),
                    energy_gate.method_record(bd, bulk_manifest, 'bulk'),
                ], require_same_kpoints=False)
                warnings.extend(method_check['warnings'])
                if method_check['status'] == 'incompatible':
                    return {'ok': False, 'gamma_jm2': None, 'warnings': warnings,
                            'method_check': method_check,
                            'error': '方法不一致，表面能的大数相减不可比：'
                                     + '；'.join(method_check['issues'])}
                e_bpa = e_bulk / n_bulk
            else:
                try:
                    e_bpa = float(e_bpa)
                except (TypeError, ValueError):
                    return {'ok': False, 'gamma_jm2': None, 'warnings': warnings,
                            'method_check': None, 'error': '体相每原子能不是有效数字'}
                if not math.isfinite(e_bpa):
                    return {'ok': False, 'gamma_jm2': None, 'warnings': warnings,
                            'method_check': None, 'error': '体相每原子能非有限数'}
                method_check = {'status': 'unverified', 'issues': [],
                                'warnings': ['体相每原子能为手工输入，无 bulk job.yaml '
                                             '可核对 DONE/泛函/ENCUT/POTCAR/K 点口径'],
                                'checked_fields': 0, 'labels': ['slab', '手工体相能']}
                warnings.extend(method_check['warnings'])
            result = se.surface_energy(float(e_slab), int(n_slab), float(e_bpa), float(area))
            gamma = float(result['gamma_jm2'])
            warnings.extend(list(result.get('warnings') or []))
            response = {'ok': True, 'gamma_jm2': gamma,
                        'gamma_evA2': float(result['gamma_evA2']), 'area_a2': float(area),
                        'e_slab': float(e_slab), 'n_slab': int(n_slab),
                        'e_bulk_per_atom': float(e_bpa),
                        'warnings': warnings, 'method_check': method_check,
                        'evidence': completion_evidence,
                        'note': result.get('note') or
                        f'γ = (E_slab − N·E_bulk)/2A = {gamma:.4f} J/m²', 'error': None}
            response['report_file'] = None
            if write_report:
                try:
                    from vcstudio.project import special_report
                    evidence_dirs = [sd] + ([(bulk_dir or '').strip()]
                                            if (bulk_dir or '').strip() else [])
                    response['report_file'] = special_report.write(
                        '表面能报告', response, evidence_dirs,
                        os.path.join(sd, 'vcstudio-surface-energy-report.html'))
                except Exception as report_error:         # noqa: BLE001
                    warnings.append(f'报告生成失败：{report_error}')
            return response
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'gamma_jm2': None, 'warnings': [],
                    'method_check': None, 'error': str(e)}

    @staticmethod
    def _read_poscar_text(job_dir):
        for name in ('CONTCAR', 'POSCAR'):
            p = os.path.join(job_dir, name)
            if os.path.isfile(p):
                return open(p, encoding='utf-8', errors='replace').read()
        return ''
