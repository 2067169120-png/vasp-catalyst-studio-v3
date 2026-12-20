"""吸附能、自由能、标度与多项目作图。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time

from .science import _method_number

# 图表预设 → 数据装配路线(render_figure_preset 据此从项目数据组装或降级 skipped):
#   _FIG_FROM_DELTA  能量学:柱状图/矩阵表/热图,取 delta_e_rows 的已完成 ΔE
#   _FIG_LADDER      电池/电化学:自由能台阶,取 freeenergy/reactions 路径
#   _FIG_MULTI       标度/火山:单项目无法出(需多催化剂对比),降级 skipped
#   _FIG_NEEDS_PARSE 电子结构/NEB/差分电荷/收敛测试:需对应解析产物,项目层无从组装 → skipped
_FIG_FROM_DELTA = ('adsorption_bar', 'energy_matrix_table', 'delta_e_heatmap')
_FIG_LADDER = ('free_energy_ladder', 'free_energy_ladder_multi')
_FIG_MULTI = ('scaling_relation', 'volcano')
_FIG_NEEDS_PARSE = {
    'pdos': 'PDOS 需电子结构静态计算的投影态密度解析产物;请在④页对 DONE 作业派生 PDOS 后单独出图。',
    'cohp': 'COHP 键强图需 LOBSTER 的 COHPCAR 解析产物;项目层暂无从组装。',
    'neb_profile': 'NEB 剖面需 CI-NEB 各像能量(过渡态搜索产物);项目层暂无从组装。',
    'charge_profile': '差分电荷面平均需 CHGDIFF 的面平均序列;请先派生差分电荷计算。',
    'convergence_curve': '收敛测试曲线需真实的截断能/K 点收敛历史值,该图型将在后续版本提供。',
}


class Figures:
    """吸附能、自由能、标度与多项目作图。"""
    # ── 论文级出图(原生 matplotlib 引擎,不依赖 Origin/POV-Ray) ────────────────
    @staticmethod
    def _ads_short(member_name, proj_name) -> str:
        """构型成员名 → 吸附质短名:剥掉 create_project 的 '{项目名}_ads_' 前缀。"""
        prefix = f'{proj_name}_ads_'
        n = str(member_name)
        return n[len(prefix):] if n.startswith(prefix) else n

    def _proj_delta_data(self, proj):
        """项目 → (吸附质短名列表, ΔE 列表(None=未完成), delta 汇总 dict)。"""
        s = self._adsorption.delta_e_rows(proj)
        name = str(proj.get('name') or '')
        rows = s.get('rows') or []
        shorts = [self._ads_short(r['name'], name) for r in rows]
        des = [r['delta_e'] for r in rows]
        return shorts, des, s

    def _proj_stable_delta_map(self, proj, summary):
        """多项目比较只取每个物种最低能的最稳构型；旧数据无 species 时兼容短名。"""
        rows = list((summary or {}).get('rows') or [])
        if not any(
                str(row.get('species') or row.get('reference_species') or '').strip()
                for row in rows):
            name = str(proj.get('name') or '')
            return {
                self._ads_short(row.get('name'), name): row.get('delta_e')
                for row in rows
            }
        grouped = {}
        for row in rows:
            species = str(row.get('species') or row.get('reference_species') or '').strip()
            if not species:
                continue
            grouped.setdefault(species, []).append(row)
        result = {}
        for species, candidates in grouped.items():
            marked = [row for row in candidates if row.get('is_most_stable')]
            marked_complete = [
                row for row in marked
                if isinstance(row.get('delta_e'), (int, float))
            ]
            complete = [
                row for row in candidates
                if isinstance(row.get('delta_e'), (int, float))
            ]
            pool = marked_complete or complete or marked or candidates
            chosen = (min(pool, key=lambda row: row['delta_e'])
                      if isinstance(pool[0].get('delta_e'), (int, float))
                      else pool[0])
            result[species] = chosen.get('delta_e')
        return result

    def _project_molecules_dir(self, proj) -> str:
        """项目自带分子库优先，失效时回退全局配置。

        整文件夹导入会把锂硫参考态复制到项目的 ``molecules_dir``。这里与
        report_full 使用同一优先级，确保“项目页出图”和“完整报告”读到同一批
        参考能量；老项目仍继续使用 config.lis_molecules_dir。
        """
        local = str((proj or {}).get('molecules_dir') or '').strip()
        if local and os.path.isdir(local):
            return local
        try:
            cfg = self._config.load_config()
        except Exception:                                 # noqa: BLE001
            cfg = {}
        configured = str((cfg or {}).get('lis_molecules_dir') or '').strip()
        return configured if configured and os.path.isdir(configured) else ''

    def _report_thermo_corrections(self):
        """Load the same filtered ZPE−TS corrections used by legacy reports."""
        try:
            cfg = self._config.load_config()
        except Exception:                                 # noqa: BLE001
            cfg = {}
        raw_freq_dirs = (cfg or {}).get('freq_dirs') or {}
        if not isinstance(raw_freq_dirs, dict):
            return (
                None,
                {},
                ['freq_dirs 配置不是“物种 → 频率目录”映射，本次报告未加入热校正'],
                None,
                298.15,
            )
        freq_dirs = dict(raw_freq_dirs)
        if not freq_dirs:
            return None, {}, [], None, 298.15
        from vcstudio.project import thermo
        temperature = _method_number(getattr(thermo, 'DEFAULT_T', 298.15)) or 298.15
        try:
            corrections = thermo.load_corrections(freq_dirs)
        except Exception as exc:                          # noqa: BLE001
            return (
                None,
                {},
                [f'频率热校正读取失败，本次报告保留电子能口径：{exc}'],
                None,
                temperature,
            )
        warnings = []
        missing = [str(species) for species in freq_dirs if species not in corrections]
        if missing:
            warnings.append(
                '以下频率目录没有可用振动证据，未加入热校正：' + '、'.join(missing))
        accepted = {}
        for species, value in corrections.items():
            if not isinstance(value, dict) or value.get('excluded'):
                detail = (value or {}).get('exclude_reason') if isinstance(value, dict) else ''
                warnings.append(
                    f'{species} 热校正未通过虚频/完整性门，已排除'
                    + (f'：{detail}' if detail else ''))
                continue
            number = _method_number(value.get('g_corr'))
            if number is None:
                warnings.append(f'{species} 的 g_corr 不是有限数，已排除')
                continue
            accepted[str(species)] = {**value, 'g_corr': number}
        if not accepted:
            return None, {}, warnings, None, temperature
        g_corr = {
            species: value['g_corr'] for species, value in accepted.items()
        }
        encoded = json.dumps(
            {'temperature_K': temperature, 'mode': 'zpe_ts', 'g_corr': g_corr},
            ensure_ascii=False, sort_keys=True, separators=(',', ':'),
            allow_nan=False).encode('utf-8')
        return (
            g_corr,
            accepted,
            warnings,
            hashlib.sha256(encoded).hexdigest(),
            temperature,
        )

    def _proj_fed(self, proj, summary):
        """项目 → Li-S 放电路径 fed;成功 (fed, None),失败 (None, 中文原因)。"""
        mol_dir = self._project_molecules_dir(proj)
        if not mol_dir:
            return None, ('项目未导入有效分子参考态，且未配置分子库目录 '
                          'lis_molecules_dir(config)，无法算 ΔG 台阶')
        _state, e_slab = summary['slab']
        if e_slab is None:
            return None, '清洁表面未完成,无法算 ΔG 台阶'
        try:
            (g_corr, thermo_meta, thermo_warnings, thermo_fingerprint,
             thermo_temperature) = (
                self._report_thermo_corrections())
            fed = self._fe().path_from_project_and_molecules(
                summary['rows'], e_slab=e_slab, molecules_dir=mol_dir,
                g_corr=g_corr,
                managed_dirs=(proj.get('species_ref_jobs') or {}).values(),
                project=proj)
            try:
                fed['_comparison_reference_energies'] = self._fe().load_molecule_energies(
                    mol_dir, managed_dirs=(proj.get('species_ref_jobs') or {}).values())
            except Exception:                             # noqa: BLE001 路径本身仍可画，跨项目仅降级
                fed['_comparison_reference_energies'] = None
            if thermo_meta:
                fed['thermo_meta'] = thermo_meta
                fed['temperature_K'] = thermo_temperature
                fed['thermo_correction_fingerprint'] = thermo_fingerprint
            fed.setdefault('warnings', []).extend(thermo_warnings)
            return fed, None
        except ValueError as e:
            return None, str(e)

    @staticmethod
    def _match_species_energy(species_bare, short_energies):
        """物种裸名 → 项目构型能量:短名精确匹配(或短名以物种名+分隔符起头)。

        取最稳(能量最低)的匹配。'OH' 不会误配 'OOH'(下一字符为字母);'O_top' 配 'O'。
        无匹配 → None。
        """
        low = str(species_bare).lower()
        if not low:
            return None
        best = None
        for short, e in short_energies.items():
            s = str(short).lower()
            hit = s == low or (s.startswith(low)
                               and (len(s) == len(low) or not s[len(low)].isalnum()))
            if hit and (best is None or e < best):
                best = e
        return best

    def _proj_fed_preset(self, proj, summary, preset_key):
        """通用反应预设台阶(F16):项目构型/分子能量 → free_energy_path。

        → (fed, None, 标题) 或 (None, 中文原因, 标题)。构型名映射为物种能量,
        缺失物种/分子能量集中报"缺 {物种} 的能量"。
        """
        try:
            spec = self._rx().get_preset(preset_key)
        except Exception as e:                            # noqa: BLE001 未知预设
            return None, f'未知反应预设「{preset_key}」:{e}', str(preset_key)
        ptitle = spec.get('description') or spec.get('name') or str(preset_key)
        # 分子/参考态能量:复用 Li-S 分子库扫描(mol_*/molecule_* 子目录 OSZICAR)
        mol_dir = self._project_molecules_dir(proj)
        mol_e = {}
        if mol_dir:
            try:
                mol_e = self._fe().load_molecule_energies(mol_dir)
            except Exception:                             # noqa: BLE001 分子库坏 → 视作空
                mol_e = {}
        _state, e_slab = summary['slab']
        # 项目构型短名 → 最稳能量(仅 DONE)
        pname = str(proj.get('name') or '')
        short_e = {}
        for r in (summary.get('rows') or []):
            if r.get('e_config') is None or r.get('state') != 'DONE':
                continue
            short = self._ads_short(r['name'], pname)
            e = r['e_config']
            if short not in short_e or e < short_e[short]:
                short_e[short] = e
        energies, missing = {}, []

        def _need(key, energy):
            if energy is None:
                if key not in missing:
                    missing.append(key)
            else:
                energies[key] = energy

        for st in spec.get('steps') or []:
            sp = st.get('species', '')
            if sp in energies or sp in missing:
                continue
            bare = str(sp).rstrip('*')
            if bare == '':                    # 干净基底 '*' → 清洁表面能量
                _need(sp, e_slab)
            else:
                _need(sp, self._match_species_energy(bare, short_e))
        for st in spec.get('steps') or []:
            for g in (st.get('coadsorbates_or_gas') or []):
                nm = g.get('name')
                if nm and nm not in energies and nm not in missing:
                    _need(nm, mol_e.get(nm))
        # 参比电对定标所需分子(Li/Li+ 需 Li2S/S8;RHE 需 H2)
        for nm in (('Li2S', 'S8') if spec.get('electrode') == 'Li/Li+'
                   else ('H2',) if spec.get('electrode') == 'RHE' else ()):
            if nm not in energies and nm not in missing:
                _need(nm, mol_e.get(nm))
        if missing:
            return None, '缺 ' + '、'.join(missing) + ' 的能量(对应构型/分子需 DONE)', ptitle
        try:
            (g_corr, thermo_meta, thermo_warnings, _thermo_fingerprint,
             thermo_temperature) = self._report_thermo_corrections()
            # 通用预设的能量键可能带 ``*``，而频率配置通常使用裸物种名。
            # 只把本条路径实际用到的校正交给 free_energy_path；否则一个完全
            # 不相关的 freq_dirs 条目也会把结果错误标成 thermo_corrected。
            path_corr, path_meta = {}, {}
            for key in energies:
                source_key = next(
                    (candidate for candidate in (str(key), str(key).rstrip('*'))
                     if candidate in (g_corr or {})),
                    None,
                )
                if source_key is None:
                    continue
                path_corr[key] = g_corr[source_key]
                meta = dict((thermo_meta or {}).get(source_key) or {})
                if source_key != key:
                    meta['source_species'] = source_key
                path_meta[key] = meta
            if g_corr and not path_corr:
                thermo_warnings.append(
                    '已读取频率热校正，但其物种键与当前反应预设不匹配；'
                    '本条台阶保留电子能口径')
            fed = self._fe().free_energy_path(
                spec, energies, g_corr=path_corr or None)
            if path_meta:
                encoded = json.dumps(
                    {
                        'temperature_K': thermo_temperature,
                        'mode': 'zpe_ts',
                        'g_corr': path_corr,
                    },
                    ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                    allow_nan=False,
                ).encode('utf-8')
                fed['thermo_meta'] = path_meta
                fed['temperature_K'] = thermo_temperature
                fed['thermo_correction_fingerprint'] = hashlib.sha256(
                    encoded).hexdigest()
            fed.setdefault('warnings', []).extend(thermo_warnings)
            return fed, None, ptitle
        except ValueError as e:
            return None, str(e), ptitle

    def proj_figures(self, project_id, kinds=None, save_to=None, preset_key=None):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                files=[], skipped=[], out_dir=None)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._proj_figures_for_path(
                record['path'], kinds=kinds, save_to=save_to,
                preset_key=preset_key),
            failure={'files': [], 'skipped': [], 'out_dir': None})
        return self._project_public_result(result)

    def _proj_figures_for_path(self, path, kinds=None, save_to=None, preset_key=None):
        """单项目论文级出图(原生引擎)。kinds ⊂ {'bar','table','ladder'},缺省全选。

        bar/table 只用已完成的 ΔE 行;ladder 需 config.lis_molecules_dir 分子库。
        preset_key 为空(默认)→ ladder 走既有 Li-S 放电路径(向后兼容,行为完全不变);
        给非空反应预设 key(见 reaction_presets)→ ladder 改走通用 free_energy_path 引擎,
        项目构型名映射为物种能量,映射不上的物种记 skipped 原因"缺 {物种} 的能量"。
        某类图缺数据只记 skipped(kind+中文原因),不拖垮其他图。
        返回 {'ok','files','skipped','out_dir','error'}。
        """
        try:
            proj = self._load_project_for_path((path or '').strip())
            if proj is None:
                return {'ok': False, 'files': [], 'skipped': [], 'out_dir': None,
                        'error': '项目不存在或 project.yaml 已被移动'}
            try:
                nc = self._nc()
            except ImportError:
                return {'ok': False, 'files': [], 'skipped': [], 'out_dir': None,
                        'error': '未安装 matplotlib/numpy(原生出图可选依赖):'
                                 'pip install matplotlib numpy 后重试'}
            kinds = [str(k) for k in (kinds or ['bar', 'table', 'ladder'])]
            shorts, des, summary = self._proj_delta_data(proj)
            pname = str(proj.get('name') or '') or '项目'
            out_dir = (save_to or '').strip() or os.path.join(
                str(proj.get('root') or os.path.dirname(str(path))), 'figures')
            os.makedirs(out_dir, exist_ok=True)

            files, skipped = [], []
            done = [(s, d) for s, d in zip(shorts, des) if d is not None]
            data = {'adsorbates': [s for s, _ in done],
                    'substrates': {pname: [d for _, d in done]}}
            for kind in kinds:
                if kind in ('bar', 'table') and not done:
                    skipped.append({'kind': kind,
                                    'reason': '无已完成的 ΔE(需构型+清洁表面+参考全 DONE)'})
                    continue
                if kind == 'bar':
                    files += nc.adsorption_bar(
                        data, os.path.join(out_dir, 'adsorption_bar.png'),
                        negative_up=True)
                elif kind == 'table':
                    files += nc.energy_matrix_table(
                        data, os.path.join(out_dir, 'delta_e_table.png'))
                elif kind == 'ladder':
                    if preset_key:
                        fed, reason, ptitle = self._proj_fed_preset(
                            proj, summary, preset_key)
                    else:
                        fed, reason = self._proj_fed(proj, summary)
                        ptitle = 'Li-S discharge path'
                    if fed is None:
                        skipped.append({'kind': 'ladder', 'reason': reason})
                        continue
                    title = (f'{ptitle} ($U_L$ = {fed["u_l"]:.2f} V)'
                             if fed.get('u_l') is not None else ptitle)
                    files += nc.free_energy_ladder(
                        [{
                            'name': pname,
                            'G': [st['G'] for st in fed['steps']],
                            'pds_index': fed.get('pds_index'),
                            'u_l': fed.get('u_l'),
                        }],
                        os.path.join(out_dir, 'free_energy_ladder.png'),
                        step_labels=[st['label'] for st in fed['steps']],
                        pds_index=fed.get('pds_index'), show_ul=True, title=title)
                else:
                    skipped.append({'kind': kind, 'reason': '未知图类型'})
            return {'ok': True, 'files': files, 'skipped': skipped,
                    'out_dir': out_dir, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'files': [], 'skipped': [], 'out_dir': None,
                    'error': str(e)}

    def proj_compare_figures(
            self, project_ids, kinds=None, save_to=None, preset_key=None):
        try:
            records = self._resolve_project_ids(project_ids, min_count=2)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                files=[], skipped=[], out_dir=None)
        result = self._call_with_project_bindings(
            records,
            lambda: self._proj_compare_figures_for_paths(
                [record['path'] for record in records], kinds=kinds,
                save_to=save_to, preset_key=preset_key),
            failure={'files': [], 'skipped': [], 'out_dir': None})
        return self._project_locator_projection(result, records)

    def _proj_compare_figures_for_paths(
            self, paths, kinds=None, save_to=None, preset_key=None):
        """多项目对比出图。

        ``kinds`` 可含 heatmap/scaling/volcano/ladder。吸附能矩阵和自由能
        台阶共用 :mod:`project.comparison` 的冻结快照，保证项目多选预览、
        出图和批次报告使用同一组最稳构型及同一方法门禁。自由能路径即使
        超过 5 组也保留在同一坐标轴；步骤或校正口径不一致时明确跳过，
        不把不同 Li-S 物种的电子吸附能相减冒充台阶。
        """
        try:
            try:
                nc = self._nc()
            except ImportError:
                return {'ok': False, 'files': [], 'skipped': [], 'out_dir': None,
                        'error': '未安装 matplotlib/numpy(原生出图可选依赖):'
                                 'pip install matplotlib numpy 后重试'}
            kinds = [str(k) for k in (kinds or ['heatmap'])]
            make_report = 'report' in kinds
            items = self._comparison_items(paths, preset_key)
            snapshot = self._comparison_model().build_comparison_snapshot(
                items, preset_key=preset_key)
            projs = []
            for item in items:
                proj = item.get('project')
                if proj is None:
                    continue
                _shorts, _des, summary = self._proj_delta_data(proj)
                projs.append({'name': str(proj.get('name') or '') or '项目',
                              'proj': proj, 'summary': summary,
                              'de': self._proj_stable_delta_map(proj, summary)})
            if len(projs) < 2:
                return {'ok': False, 'files': [], 'skipped': [], 'out_dir': None,
                        'error': '多项目对比至少需要选中 2 个有效项目'}
            matrix = snapshot.get('adsorption_matrix') or {}
            cols = list(matrix.get('cols') or [])
            out_dir = (save_to or '').strip() or os.path.join(
                str(projs[0]['proj'].get('root') or '.'), 'compare_figures')
            os.makedirs(out_dir, exist_ok=True)

            files, skipped = [], []
            ladder_cache = None
            for kind in kinds:
                if kind == 'report':
                    continue
                if kind == 'heatmap':
                    values = matrix.get('values') or []
                    if not any(v is not None for row in values for v in row):
                        skipped.append({'kind': 'heatmap',
                                        'reason': '所有项目均无已完成的 ΔE'})
                        continue
                    files += nc.heatmap_matrix(
                        {'rows': matrix.get('rows') or [], 'cols': cols,
                         'values': values},
                        os.path.join(out_dir, 'delta_e_heatmap.png'),
                        cmap='cividis_r')
                elif kind == 'scaling':
                    # 标度关系保留旧的任意吸附质支持；这里只做统计相关性，
                    # 不把它当作配平反应路径或催化优劣的决定性证据。
                    raw_cols = []
                    for pr in projs:
                        for species in pr['de']:
                            if species not in raw_cols:
                                raw_cols.append(species)
                    pair = self._best_scaling_pair(projs, raw_cols)
                    if pair is None:
                        skipped.append({'kind': 'scaling',
                                        'reason': '不足 3 个项目同时具备两个共同吸附质的 ΔE'})
                        continue
                    a, b, xs, ys, labels = pair
                    files += nc.scaling_relation(
                        xs, ys, os.path.join(out_dir, 'scaling_relation.png'),
                        xlabel=f'$\\Delta E$({a}) (eV)',
                        ylabel=f'$\\Delta E$({b}) (eV)', labels=labels)
                elif kind == 'volcano':
                    pts, reason = self._volcano_points(projs, cols)
                    if pts is None:
                        skipped.append({'kind': 'volcano', 'reason': reason})
                        continue
                    sp, points = pts
                    files += nc.volcano_plot(
                        points, os.path.join(out_dir, 'volcano.png'),
                        descriptor_label=(
                            r'$\Delta G_{\mathrm{ads}}(*\mathrm{LiS}_2)$ (eV)'
                            if sp == 'LiS2' else
                            f'$\\Delta G_{{\\mathrm{{ads}}}}({sp})$ (eV)'
                        ),
                        activity_label='$U_L$ (V)')
                elif kind == 'ladder':
                    ladder_cache = self._compare_ladder_paths(projs)
                    ladder_paths, step_labels, reason = ladder_cache
                    if ladder_paths is None:
                        skipped.append({'kind': 'ladder', 'reason': reason})
                        continue
                    files += nc.free_energy_ladder(
                        ladder_paths,
                        os.path.join(out_dir, 'multi_catalyst_free_energy.png'),
                        step_labels=step_labels, show_ul=True, mark_pds=False,
                        title='Multi-catalyst Li-S free-energy pathways')
                    if reason:
                        skipped.append({
                            'kind': 'ladder',
                            'reason': '对比说明：' + reason,
                            'partial': True,
                        })
                else:
                    skipped.append({'kind': kind, 'reason': '未知图类型'})
            if make_report:
                if ladder_cache is None:
                    ladder_cache = self._compare_ladder_paths(projs)
                try:
                    from vcstudio.project import report_documents
                    model = self._compare_report_model(
                        projs, cols, ladder_cache, files, out_dir)
                    docx, pdf = report_documents.generate_report_documents(
                        model,
                        os.path.join(out_dir, 'multi_catalyst_comparison.docx'),
                        os.path.join(out_dir, 'multi_catalyst_comparison.pdf'))
                    files.extend([str(docx), str(pdf)])
                except Exception as exc:                  # noqa: BLE001 其它图仍保留
                    skipped.append({'kind': 'report', 'reason': str(exc)})
            return {'ok': True, 'files': files, 'skipped': skipped,
                    'out_dir': out_dir, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'files': [], 'skipped': [], 'out_dir': None,
                    'error': str(e)}

    def _compare_ladder_paths(self, projs):
        """聚合各催化剂权威 ΔG/PDS/U_L；物种顺序不同的项目明确跳过。"""
        paths, labels, reasons = [], None, []
        baseline_method = None
        baseline_references = None
        baseline_explicit_fingerprint = None
        baseline_molecules_dir = None
        baseline_name = None
        for item in projs:
            method = (item.get('summary') or {}).get('method_consistency') or {}
            if method.get('status') == 'incompatible':
                reasons.append(
                    f'{item["name"]}: 方法不兼容（'
                    + '；'.join(method.get('issues') or ['未给出原因']) + '）')
                continue
            if method.get('status') == 'unverified':
                reasons.append(
                    f'{item["name"]}: 已纳入探索性同图，但方法证据尚未完整核验（'
                    + '；'.join(method.get('warnings') or ['未给出原因']) + '）')
            fed, reason = self._proj_fed(item['proj'], item['summary'])
            if fed is None:
                reasons.append(f'{item["name"]}: {reason}')
                continue
            current_labels = [step.get('label') for step in fed.get('steps') or []]
            if labels is None:
                labels = current_labels
            elif current_labels != labels:
                reasons.append(f'{item["name"]}: 反应中间体顺序与首个项目不同')
                continue
            candidate_method = self._comparison_method_record(item)
            candidate_references = fed.get('_comparison_reference_energies')
            candidate_explicit_fingerprint = str(
                (item.get('proj') or {}).get('comparison_method_fingerprint') or '')
            raw_molecules_dir = str(
                (item.get('proj') or {}).get('molecules_dir') or '')
            candidate_molecules_dir = (
                os.path.normcase(os.path.abspath(raw_molecules_dir))
                if raw_molecules_dir else None
            )
            if paths:
                if (baseline_explicit_fingerprint
                        and candidate_explicit_fingerprint
                        and baseline_explicit_fingerprint == candidate_explicit_fingerprint):
                    method_check = {'status': 'verified', 'issues': [], 'warnings': []}
                else:
                    method_check = self._comparison_method_pair(
                        baseline_method, candidate_method,
                        baseline_name or '首个项目', item['name'])
                if method_check['status'] == 'incompatible':
                    reasons.append(
                        f'{item["name"]}: 与 {baseline_name} 的跨项目方法不可比（'
                        + '；'.join(method_check['issues']) + '）')
                    continue
                if method_check['status'] == 'unverified':
                    reasons.append(
                        f'{item["name"]}: 已纳入探索性同图，但跨项目方法证据不完整（'
                        + '；'.join(method_check['warnings'][:3]) + '）')
                ref_issue = self._comparison_reference_issue(
                    baseline_references, candidate_references)
                if (ref_issue and not ref_issue['blocking']
                        and baseline_molecules_dir
                        and candidate_molecules_dir == baseline_molecules_dir):
                    ref_issue = None
                if ref_issue and ref_issue['blocking']:
                    reasons.append(
                        f'{item["name"]}: 与 {baseline_name} 的分子参考不可比（'
                        f'{ref_issue["message"]}）')
                    continue
                if ref_issue:
                    reasons.append(
                        f'{item["name"]}: 已纳入探索性同图，但分子参考证据不完整（'
                        f'{ref_issue["message"]}）')
            else:
                baseline_method = candidate_method
                baseline_references = candidate_references
                baseline_explicit_fingerprint = candidate_explicit_fingerprint
                baseline_molecules_dir = candidate_molecules_dir
                baseline_name = item['name']
                if candidate_method is None and not baseline_explicit_fingerprint:
                    reasons.append(
                        f'{item["name"]}: 已作为对比基线，但跨项目方法指纹不可读')
                if (not isinstance(candidate_references, dict)
                        and not baseline_molecules_dir):
                    reasons.append(
                        f'{item["name"]}: 已作为对比基线，但分子参考能量签名不可读')
            paths.append({
                'name': item['name'],
                'G': [step.get('G') for step in fed.get('steps') or []],
                'pds_index': fed.get('pds_index'),
                'u_l': fed.get('u_l'),
            })
        if len(paths) < 2:
            detail = '；'.join(reasons[:6]) or '具备完整自由能路径的项目不足 2 个'
            return None, labels or [], detail
        return paths, labels or [], '；'.join(reasons)

    def _comparison_method_record(self, item):
        """读取一个实际参与 ΔE 的构型方法指纹，供催化剂间配对核验。"""
        from vcstudio.project import energy_gate

        proj = item.get('proj') or {}
        summary = item.get('summary') or {}
        configs = list(((proj.get('members') or {}).get('configs') or []))
        complete_names = {
            os.path.normcase(str(row.get('name') or ''))
            for row in (summary.get('rows') or [])
            if isinstance(row.get('delta_e'), (int, float))
        }
        ordered = [
            path for path in configs
            if os.path.normcase(self._base(path)) in complete_names
        ]
        ordered.extend(path for path in configs if path not in ordered)
        for job_dir in ordered:
            if not os.path.isdir(str(job_dir)):
                continue
            manifest = self._manifest.load_manifest(job_dir)
            return energy_gate.method_record(
                job_dir, manifest, f'{item.get("name") or "项目"}代表构型')
        return None

    @staticmethod
    def _comparison_method_pair(left, right, left_name, right_name):
        """跨催化剂只硬比较能量方法；自旋与 K 点按各体系设置。"""
        if left is None or right is None:
            missing = left_name if left is None else right_name
            return {
                'status': 'unverified', 'issues': [],
                'warnings': [f'{missing} 缺少可读的代表构型方法指纹'],
            }
        from vcstudio.project import energy_gate

        check = energy_gate.compare_methods(
            [left, right], require_same_kpoints=False)
        # 不同催化剂可以有各自的磁性基态；不同晶胞也不要求 KPOINTS 文本相同。
        issues = [
            issue for issue in (check.get('issues') or [])
            if not issue.startswith('ISPIN 不一致')
            and not issue.startswith('各作业 POTCAR 没有可核对的共同元素身份')
        ]
        warnings = [
            warning for warning in (check.get('warnings') or [])
            if not warning.startswith('K 点方案不一致')
        ]
        status = 'incompatible' if issues else ('verified' if not warnings else 'unverified')
        return {'status': status, 'issues': issues, 'warnings': warnings}

    @staticmethod
    def _comparison_reference_issue(left, right, tolerance=1e-3):
        """比较实际分子参考能量；不同参考库不得被悄悄叠为定量结论。"""
        if not isinstance(left, dict) or not isinstance(right, dict):
            return {'blocking': False, 'message': '至少一个项目缺少参考能量签名'}
        left_keys, right_keys = set(left), set(right)
        if left_keys != right_keys:
            missing = sorted(left_keys ^ right_keys)
            return {
                'blocking': True,
                'message': '参考物种集合不同：' + '、'.join(missing[:8]),
            }
        differences = []
        for species in sorted(left_keys):
            try:
                delta = abs(float(left[species]) - float(right[species]))
            except (TypeError, ValueError):
                return {
                    'blocking': True,
                    'message': f'{species} 的参考能量不可解析',
                }
            if delta > tolerance:
                differences.append(f'{species} 差 {delta:.6g} eV')
        if differences:
            return {
                'blocking': True,
                'message': '；'.join(differences[:8]),
            }
        return None

    @staticmethod
    def _compare_report_model(projs, cols, ladder_cache, files, out_dir):
        ladder_paths, step_labels, ladder_reason = ladder_cache
        matrix_rows = [
            [item['name']] + [
                (f'{item["de"][species]:.4f}'
                 if isinstance(item['de'].get(species), (int, float)) else '—')
                for species in cols
            ]
            for item in projs
        ]
        summary_rows = []
        for path in ladder_paths or []:
            pds = path.get('pds_index')
            valid_pds = (isinstance(pds, int)
                         and 0 <= pds < max(len(step_labels) - 1, 0))
            pds_text = ('—' if not valid_pds else
                        f'{pds + 1}: {step_labels[pds]} → {step_labels[pds + 1]}')
            ul = path.get('u_l')
            summary_rows.append([
                path.get('name') or '—',
                f'{ul:.4f}' if isinstance(ul, (int, float)) else '—',
                pds_text,
            ])
        blocks = [{
            'type': 'table', 'caption': 'Most-stable adsorption energies by catalyst',
            'columns': ['Catalyst'] + list(cols), 'rows': matrix_rows,
        }]
        pngs = [str(path) for path in files
                if str(path).lower().endswith('.png') and os.path.isfile(str(path))]
        for path in pngs:
            blocks.append({
                'type': 'figure', 'path': path,
                'caption': os.path.splitext(os.path.basename(path))[0].replace('_', ' '),
            })
        pathway_blocks = []
        if summary_rows:
            pathway_blocks.append({
                'type': 'table', 'caption': 'Limiting potentials and PDS',
                'columns': ['Catalyst', 'U_L / V', 'Potential-determining step'],
                'rows': summary_rows, 'column_widths': [1.2, 0.8, 2.4],
            })
        if ladder_reason:
            pathway_blocks.append({
                'type': 'note',
                'text': '比较说明：' + ladder_reason,
            })
        return {
            'title': '多催化剂项目对比报告',
            'subtitle': 'Most-stable adsorption energies and overlaid Li-S pathways',
            'report_label': 'MULTI-CATALYST COMPARISON',
            'base_dir': out_dir,
            'metadata': {
                'Catalyst projects': len(projs),
                'Overlay policy': 'All comparable catalyst pathways in one stair plot',
                'Generated': time.strftime('%Y-%m-%d %H:%M:%S'),
            },
            'abstract': (
                '每个催化剂项目按物种选取最低吸附能的最稳构型。'
                '只在反应中间体顺序和方法证据可比较时叠加自由能路径；'
                '即使超过 5 组，也保留在同一台阶图并使用颜色、线型和标记联合区分。'
            ),
            'sections': [
                {'title': '吸附能比较 / Adsorption comparison', 'blocks': blocks},
                {'title': '自由能路径 / Free-energy pathways',
                 'blocks': pathway_blocks or [{
                     'type': 'note',
                     'text': '没有至少两个可比较的完整自由能路径。',
                 }]},
            ],
        }

    @staticmethod
    def _best_scaling_pair(projs, cols):
        """选覆盖最好的两个吸附质:≥3 个项目同时有 ΔE → (a,b,xs,ys,labels);否则 None。"""
        best = None
        for i in range(len(cols)):
            for j in range(i + 1, len(cols)):
                a, b = cols[i], cols[j]
                pts = [(pr['de'].get(a), pr['de'].get(b), pr['name']) for pr in projs]
                pts = [(x, y, n) for x, y, n in pts if x is not None and y is not None]
                if len(pts) >= 3 and (best is None or len(pts) > len(best[2])):
                    best = (a, b, pts)
        if best is None:
            return None
        a, b, pts = best
        return (a, b, [x for x, _, _ in pts], [y for _, y, _ in pts],
                [n for _, _, n in pts])

    def _volcano_points(self, projs, cols):
        """Return a path-specific ``ΔG_ads(*LiS2)`` volcano dataset.

        An arbitrary common ``ΔE_ads(Li2Sx)`` is *not* a valid substitute for
        the descriptor used by the thesis volcano relationship.  Projects
        therefore have to persist an explicit ``volcano_descriptor`` mapping
        with quantity, species, reaction path, sign convention and value.
        """
        del cols  # historical argument retained for API compatibility
        points, contexts, reasons = [], set(), []
        for pr in projs:
            fed, reason = self._proj_fed(pr['proj'], pr['summary'])
            descriptor = pr['proj'].get('volcano_descriptor') or {}
            quantity = str(descriptor.get('quantity') or '')
            species = self._comparison_model().canonical_species(
                descriptor.get('species') or descriptor.get('descriptor_species'))
            path_id = str(descriptor.get('reaction_path_id') or '')
            sign = str(descriptor.get('sign_convention') or '')
            value = descriptor.get('value_eV', descriptor.get('descriptor_value_eV'))
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = None
            u_l = fed.get('u_l') if isinstance(fed, dict) else None
            if (quantity != 'delta_G_ads' or species != 'LiS2' or
                    not path_id or sign != 'negative_is_stronger' or
                    value is None or not math.isfinite(value) or
                    not isinstance(u_l, (int, float)) or not math.isfinite(u_l)):
                detail = reason or (
                    '缺少路径专用 ΔG_ads(*LiS2) 描述符及其反应路径/符号口径')
                reasons.append(f"{pr['name']}: {detail}")
                continue
            contexts.add(path_id)
            points.append({'name': pr['name'], 'x': value, 'y': float(u_l)})
        if len(contexts) > 1:
            return None, '火山图项目使用了不同反应路径，不能套用同一个描述符关系'
        if len(points) < 3:
            why = '；'.join(reasons[:3])
            return None, (
                f'火山图需 ≥3 个项目同时具备同一路径的 ΔG_ads(*LiS2) 与 U_L'
                f'(当前 {len(points)} 个)。{why}')
        return ('LiS2', points), None

    # ── 论文出图:图表预设画廊 + 一键出图(数据后端装配) ───────────────────────
    def figure_presets(self):
        """图表预设清单(含缩略 SVG + 参数 schema)→ 论文出图页画廊按分类渲染。"""
        try:
            fp = self._figpresets
            presets = []
            for p in fp.list_presets():
                key = p.get('key')
                try:
                    thumb = fp.get_preset(key).get('thumbnail_svg', '')
                except Exception:                         # noqa: BLE001 缩略缺失不致命
                    thumb = ''
                presets.append({
                    'key': key, 'name': p.get('name'), 'category': p.get('category'),
                    'name_en': p.get('name_en') or '',
                    'category_en': p.get('category_en') or '',
                    'description': p.get('description', ''),
                    'description_en': p.get('description_en') or '',
                    'required_data': p.get('required_data', ''),
                    'required_data_en': p.get('required_data_en') or '',
                    'thumbnail_svg': thumb,
                    'params_schema': p.get('params_schema') or {},
                })
            categories = fp.categories()
            category_en = getattr(fp, 'CATEGORY_EN', {})
            return {'ok': True, 'presets': presets,
                    'categories': categories,
                    'categories_en': [category_en.get(value, value)
                                      for value in categories],
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'presets': [], 'categories': [], 'error': str(e)}

    def render_figure_preset(self, key, project_id, params=None):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                files=[], skipped=[], out_dir=None, provenance=None)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._render_figure_preset_for_path(
                key, record['path'], params=params),
            failure={
                'files': [], 'skipped': [], 'out_dir': None,
                'provenance': None,
            })
        return self._project_public_result(result)

    def _render_figure_preset_for_path(self, key, project_path, params=None):
        """按图表预设 + 当前项目出图:后端从项目数据装配 → figure_presets.render_preset 出图。

        能量学类(柱/表/热图)取 delta_e_rows 的已完成 ΔE;台阶图取 freeenergy/reactions 路径
        (params.reaction_preset 为空 → Li-S 放电,向后兼容);标度/火山需多催化剂对比、电子结构/
        NEB/差分电荷需专门解析产物 → 项目层无从组装,返回中文 skipped 原因(绝不假装出图)。
        返回 {'ok','files','skipped':[{kind,reason}],'out_dir','provenance','error'}。
        """
        empty = {'ok': True, 'files': [], 'skipped': [], 'out_dir': None,
                 'provenance': None, 'error': None}
        try:
            k = str(key or '').strip()
            params = dict(params or {})
            fp = self._figpresets
            try:
                fp.get_preset(k)                          # 校验预设 key 存在(未知即抛)
            except Exception:                             # noqa: BLE001 未知预设
                return {**empty, 'ok': False, 'error': f'未知图表预设:{k}'}
            # 需专门解析产物的图型(电子结构/NEB/差分电荷/收敛):项目层无从组装 → skipped
            if k in _FIG_NEEDS_PARSE:
                return {**empty, 'skipped': [{'kind': k, 'reason': _FIG_NEEDS_PARSE[k]}]}
            # 标度/火山:单项目无法出(需多催化剂横比)→ skipped 明说去④页多项目对比
            if k in _FIG_MULTI:
                return {**empty, 'skipped': [{'kind': k,
                        'reason': '标度关系/火山图需多催化剂横向对比(≥3 组);'
                                  '请在④结果分析页用「多项目对比」出图。'}]}
            proj = self._load_project_for_path((project_path or '').strip())
            if proj is None:
                return {**empty, 'ok': False,
                        'error': '项目不存在或 project.yaml 已被移动'}
            reaction_preset = params.pop('reaction_preset', None) or None
            save_to = (params.pop('save_to', None) or '').strip()
            shorts, des, summary = self._proj_delta_data(proj)
            pname = str(proj.get('name') or '') or '项目'
            out_dir = save_to or os.path.join(
                str(proj.get('root') or os.path.dirname(str(project_path))), 'figures')

            data, skipped = None, None
            if k in _FIG_FROM_DELTA:
                done = [(s, d) for s, d in zip(shorts, des) if d is not None]
                if not done:
                    skipped = '无已完成的 ΔE(需构型 + 清洁表面 + 参考全 DONE)'
                elif k == 'delta_e_heatmap':
                    data = {'rows': [pname], 'cols': [s for s, _ in done],
                            'values': [[d for _, d in done]]}
                else:
                    data = {'adsorbates': [s for s, _ in done],
                            'substrates': {pname: [d for _, d in done]}}
            elif k in _FIG_LADDER:
                if reaction_preset:
                    fed, reason, ptitle = self._proj_fed_preset(
                        proj, summary, reaction_preset)
                else:
                    fed, reason = self._proj_fed(proj, summary)
                    ptitle = 'Li-S discharge path'
                if fed is None:
                    skipped = reason
                else:
                    data = {'paths': [{'name': pname,
                                       'G': [st['G'] for st in fed['steps']]}],
                            'step_labels': [st['label'] for st in fed['steps']],
                            'pds_index': fed.get('pds_index')}
                    params.setdefault('title', ptitle)
            else:
                skipped = '该预设暂不支持从项目数据一键出图'

            if skipped is not None:
                return {**empty, 'skipped': [{'kind': k, 'reason': skipped}]}
            os.makedirs(out_dir, exist_ok=True)
            out_path = os.path.join(out_dir, k + '.png')
            files = fp.render_preset(k, data, out_path, **params)
            prov = None
            try:
                prov = fp.preset_provenance(
                    k, {'project': pname, 'source': 'delta_e_rows'}, params=params)
            except Exception:                             # noqa: BLE001 溯源失败不挡出图
                prov = None
            return {'ok': True, 'files': list(files), 'skipped': [],
                    'out_dir': out_dir, 'provenance': prov, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {**empty, 'ok': False, 'error': str(e)}

    # ── 一键成稿包(Draft-Ready 收尾流水线) ────────────────────────────────────
    def draft_ready(self, project_id, out):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                summary=None, issues=[], products=[], issues_total=0,
                summary_path=None, out_dir=None)
        result = self._call_with_project_bindings(
            [record], lambda: self._draft_ready_for_path(record['path'], out),
            failure={
                'summary': None, 'issues': [], 'products': [],
                'issues_total': 0, 'summary_path': None, 'out_dir': None,
            })
        return self._project_public_result(result)

    def _draft_ready_for_path(self, path, out):
        """一键成稿包:SI zip + 三线表 + 口径稽核 + Methods → {'ok','summary','issues','products'}。

        稽核不过/SI 缺关键输入仍产全套工件但 ok=False(DRAFT_READY.md 首行醒目);products 汇
        总全部落盘文件供前端列出 + open_dir。
        """
        try:
            proj = self._load_project_for_path((path or '').strip())
            if proj is None:
                return {'ok': False, 'summary': None, 'issues': [], 'products': [],
                        'issues_total': 0, 'summary_path': None, 'out_dir': None,
                        'error': '项目不存在或 project.yaml 已被移动'}
            o = (out or '').strip()
            if not o:
                return {'ok': False, 'summary': None, 'issues': [], 'products': [],
                        'issues_total': 0, 'summary_path': None, 'out_dir': None,
                        'error': '未指定成稿包输出目录'}
            res = self._dp().draft_ready(proj, o)
            report = res.get('report') or {}
            products = []
            si = report.get('si_package') or {}
            if si.get('zip_path'):
                products.append(si['zip_path'])
            products += list((report.get('tables') or {}).get('files') or [])
            products += list((report.get('methods') or {}).get('files') or [])
            if res.get('summary_path'):
                products.append(res['summary_path'])
            return {'ok': bool(res.get('ok')), 'summary': res.get('summary'),
                    'issues': list(res.get('issues') or []),
                    'issues_total': int(res.get('issues_total', 0) or 0),
                    'products': products, 'summary_path': res.get('summary_path'),
                    'out_dir': o, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'summary': None, 'issues': [], 'products': [],
                    'issues_total': 0, 'summary_path': None, 'out_dir': None,
                    'error': str(e)}

    _JOURNAL_STYLES = ('nature', 'acs', 'prb')

    def figure_prefs_get(self):
        """出图偏好读:期刊风格 / 自动出图开关 / 多面板开关(config ui.*,带默认)。"""
        try:
            ui = self._config.get_ui_state()
        except Exception:                                 # noqa: BLE001
            ui = {}
        js = str((ui or {}).get('journal_style') or 'nature').lower()
        return {'ok': True,
                'journal_style': js if js in self._JOURNAL_STYLES else 'nature',
                'auto_figures': bool((ui or {}).get('auto_figures', True)),
                'multi_panel': bool((ui or {}).get('multi_panel', True)),
                'error': None}

    def figure_prefs_save(self, journal_style=None, auto_figures=None, multi_panel=None):
        """保存出图偏好到 config ui.*(None 字段不改;非法期刊回落 nature)。"""
        try:
            kv = {}
            if journal_style is not None:
                js = str(journal_style).lower()
                kv['journal_style'] = js if js in self._JOURNAL_STYLES else 'nature'
            if auto_figures is not None:
                kv['auto_figures'] = bool(auto_figures)
            if multi_panel is not None:
                kv['multi_panel'] = bool(multi_panel)
            self._config.set_ui_state(**kv)
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}
