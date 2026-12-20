"""波函数工具配置、分析与渲染。"""
from __future__ import annotations

import os


class Wavefunctions:
    """波函数工具配置、分析与渲染。"""
    # ── ⑤波函数分析页(外部工具探测 / 分析 / 渲染 / 极值) ──────────────────────────
    _WAVEFN_TOOL_KEYS = ('multiwfn', 'vmd', 'gaussview', 'gaussian')

    _TOOL_WHICH = {'gaussview': ('gview', 'gview.exe', 'GaussView'),
                   'gaussian': ('g16', 'g09', 'g16.exe', 'g09.exe')}

    def _tool_paths(self):
        """config.tool_paths(外部工具路径记忆)→ dict(缺 → {})。"""
        try:
            tp = self._config.load_config().get('tool_paths')
            return dict(tp) if isinstance(tp, dict) else {}
        except Exception:                                 # noqa: BLE001
            return {}

    def _probe_which(self, key, exe):
        """gaussview/gaussian 简易探测(给定路径 isfile 直用,否则候选名 PATH 查)→ probe dict。"""
        import shutil
        if exe and os.path.isfile(exe):
            return {'available': True, 'path': exe, 'detail': f'使用指定路径:{exe}'}
        for cand in ((exe,) if exe else ()) + self._TOOL_WHICH.get(key, ()):
            found = shutil.which(cand)
            if found:
                return {'available': True, 'path': found, 'detail': f'在 PATH 找到:{found}'}
        label = 'GaussView' if key == 'gaussview' else '本地 Gaussian(g16/g09)'
        return {'available': False, 'path': None,
                'detail': f'未找到 {label}:请在上方填写可执行文件路径,或将其加入 PATH。'}

    def wavefn_probe(self, tools=None):
        """探测波函数分析外部工具(Multiwfn/VMD/GaussView/本地 Gaussian)→
        {'ok','tools':{key:{available,path,detail}},'error'}。"""
        try:
            paths = self._tool_paths()
            want = [str(t).lower() for t in tools] if tools else list(self._WAVEFN_TOOL_KEYS)
            out = {}
            for key in want:
                exe = (paths.get(key) or '').strip() or None
                if key == 'multiwfn':
                    out[key] = self._mw().probe(exe)
                elif key == 'vmd':
                    out[key] = self._vmd_().probe(exe)
                elif key in ('gaussview', 'gaussian'):
                    out[key] = self._probe_which(key, exe)
                else:
                    out[key] = {'available': False, 'path': None,
                                'detail': f'未知工具 {key!r}'}
            return {'ok': True, 'tools': out, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'tools': {}, 'error': str(e)}

    def wavefn_scenes(self):
        """波函数分析项(Multiwfn)+ 可视化场景(VMD)目录 → {'ok','analyses','scenes','error'}(chips)。"""
        try:
            analyses = [{'key': k, 'name': v.get('name', k), 'note': v.get('note', '')}
                        for k, v in self._mw().ANALYSES.items()]
            scenes = [{'key': k, 'name': v.get('name', k),
                       'files': list(v.get('files') or ()), 'note': v.get('note', '')}
                      for k, v in self._vmd_().SCENES.items()]
            return {'ok': True, 'analyses': analyses, 'scenes': scenes, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'analyses': [], 'scenes': [], 'error': str(e)}

    def wavefn_run(self, wavefn_file, analyses, params=None, exe=None, workdir=None):
        """本机逐项跑 Multiwfn 分析 → {'ok','results':[{analysis,ok,outputs,stdout_tail,elapsed_s,
        script,extrema?,error}],'error'}。Multiwfn 缺失 → 各项 error + 可复制 stdin 脚本(script)。"""
        try:
            wf = (wavefn_file or '').strip()
            keys = [str(a).strip() for a in (analyses or []) if str(a).strip()]
            if not wf:
                return {'ok': False, 'results': [], 'error': '未选择波函数文件'}
            if not keys:
                return {'ok': False, 'results': [], 'error': '未选择分析项'}
            paths = self._tool_paths()
            mw_exe = (exe or paths.get('multiwfn') or '').strip() or None
            wd = (workdir or '').strip() or None
            mw = self._mw()
            p = dict(params or {})
            results = []
            for k in keys:
                r = mw.run(wf, k, exe=mw_exe, workdir=wd, params=p)
                entry = {'analysis': k, 'ok': bool(r.get('ok')),
                         'outputs': list(r.get('outputs') or []),
                         'stdout_tail': r.get('stdout_tail', ''),
                         'elapsed_s': r.get('elapsed_s', 0.0),
                         'script': r.get('script', ''), 'error': r.get('error') or None}
                if k in ('esp_extrema', 'alie_extrema') and r.get('stdout_tail'):
                    try:
                        entry['extrema'] = mw.extrema_parse(r['stdout_tail'])
                    except Exception:                     # noqa: BLE001 解析失败不挡该项返回
                        pass
                results.append(entry)
            return {'ok': any(e['ok'] for e in results), 'results': results, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'results': [], 'error': str(e)}

    def wavefn_run_remote(self, wavefn_file, analyses, name, password, remote_dir,
                          remote_exe='Multiwfn', trust_new=False, params=None):
        """(实验性)远程集群跑 Multiwfn:上传波函数 → 远端逐项执行 → 取回 stdout。

        返回 {'ok','results':[{analysis,ok,stdout_tail,error}],'experimental':True,'needs_trust','error'}。
        任一步失败给中文说明。复杂路径(产物取回/大文件)后续版本完善。
        """
        try:
            import shlex
            wf = (wavefn_file or '').strip()
            keys = [str(a).strip() for a in (analyses or []) if str(a).strip()]
            rdir = (remote_dir or '').strip()
            if not wf or not os.path.isfile(wf):
                return {'ok': False, 'results': [], 'experimental': True,
                        'needs_trust': False, 'error': '波函数文件不存在'}
            if not keys:
                return {'ok': False, 'results': [], 'experimental': True,
                        'needs_trust': False, 'error': '未选择分析项'}
            if not rdir:
                return {'ok': False, 'results': [], 'experimental': True,
                        'needs_trust': False, 'error': '未指定远端工作目录'}
            prof, pw, err = self._resolve(name, password)
            if err:
                return err
            conn = self._conn()
            mw = self._mw()
            rexe = (remote_exe or 'Multiwfn').strip() or 'Multiwfn'
            try:
                client, jump = conn.open_client(prof, pw, trust_new=trust_new)
            except conn.ConnectError as e:
                return {'ok': False, 'results': [], 'experimental': True,
                        'needs_trust': bool(getattr(e, 'needs_trust', False)),
                        **self._host_key_evidence(e), 'error': str(e)}
            results = []
            try:
                sftp = client.open_sftp()
                base = os.path.basename(wf)
                remote_wf = rdir.rstrip('/') + '/' + base
                sftp.put(wf, remote_wf)
                for k in keys:
                    spec = mw.ANALYSES.get(k)
                    if spec is None:
                        results.append({'analysis': k, 'ok': False, 'stdout_tail': '',
                                        'error': f'未知分析项 {k!r}'})
                        continue
                    try:
                        script = spec['stdin_script'](dict(params or {}))
                    except ValueError as e:
                        results.append({'analysis': k, 'ok': False, 'stdout_tail': '',
                                        'error': str(e)})
                        continue
                    script_name = f'_wfn_{k}.txt'
                    with sftp.open(rdir.rstrip('/') + '/' + script_name, 'w') as f:
                        f.write(script)
                    cmd = (f'cd {shlex.quote(rdir)} && {rexe} '
                           f'{shlex.quote(base)} < {script_name}')
                    _in, out, _err = client.exec_command(cmd, timeout=1800)
                    text = out.read().decode('utf-8', errors='replace')
                    code = out.channel.recv_exit_status()
                    tail = '\n'.join(text.splitlines()[-40:])
                    results.append({'analysis': k, 'ok': code == 0, 'stdout_tail': tail,
                                    'error': None if code == 0 else f'远端退出码 {code}'})
                sftp.close()
            finally:
                conn.close_quiet(client, jump)
            return {'ok': any(r.get('ok') for r in results), 'results': results,
                    'experimental': True, 'needs_trust': False, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'results': [], 'experimental': True,
                    'needs_trust': False, 'error': str(e)}

    def wavefn_render(self, scene, files, out_png, params=None, exe=None):
        """VMD 批渲染一个可视化场景 → {'ok','png','tcl','stdout_tail','error'}。VMD 缺失 → 回传 tcl。"""
        try:
            sc = (scene or '').strip()
            if not sc:
                return {'ok': False, 'png': None, 'tcl': '', 'error': '未选择渲染场景'}
            outp = (out_png or '').strip()
            if not outp:
                return {'ok': False, 'png': None, 'tcl': '', 'error': '未指定输出 PNG 路径'}
            vmd_exe = (exe or self._tool_paths().get('vmd') or '').strip() or None
            r = self._vmd_().render(sc, dict(files or {}), outp,
                                    exe=vmd_exe, params=dict(params or {}))
            return {'ok': bool(r.get('ok')), 'png': r.get('png'), 'tcl': r.get('tcl', ''),
                    'stdout_tail': r.get('stdout_tail', ''), 'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'png': None, 'tcl': '', 'error': str(e)}

    def wavefn_extrema(self, wavefn_file, kind='esp_extrema', exe=None, workdir=None):
        """查询分子表面极值点(ESP/ALIE)→ {'ok','minima','maxima','script','error'}。

        跑 Multiwfn 定量分子表面分析并解析极小/极大点(反应位点);Multiwfn 缺失 → 回传 stdin 脚本。
        """
        try:
            wf = (wavefn_file or '').strip()
            if not wf:
                return {'ok': False, 'minima': [], 'maxima': [], 'script': '',
                        'error': '未选择波函数文件'}
            k = (kind or 'esp_extrema').strip()
            if k not in ('esp_extrema', 'alie_extrema'):
                return {'ok': False, 'minima': [], 'maxima': [], 'script': '',
                        'error': f'不支持的极值类型 {k!r}(仅 esp_extrema/alie_extrema)'}
            mw_exe = (exe or self._tool_paths().get('multiwfn') or '').strip() or None
            mw = self._mw()
            r = mw.run(wf, k, exe=mw_exe, workdir=((workdir or '').strip() or None))
            ex = mw.extrema_parse(r.get('stdout_tail', '')) if r.get('stdout_tail') \
                else {'minima': [], 'maxima': []}
            return {'ok': bool(r.get('ok')), 'minima': list(ex.get('minima') or []),
                    'maxima': list(ex.get('maxima') or []), 'script': r.get('script', ''),
                    'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'minima': [], 'maxima': [], 'script': '', 'error': str(e)}

    def wavefn_bcp(self, wavefn_file, exe=None, workdir=None):
        """AIM 临界点表:跑 aim_cp 并解析 CPprop.txt → 结构化 BCP 列表(编号/类型/ρ/键能)。

        返回 {'ok','cps':[{index,type,xyz_angst,rho,v,bond_energy_kcal}],'cpprop_path',
        'script','note','error'}。键能仅对 (3,-1) 给 **Espinosa 经验估算** E≈V(r)/2
        (kcal/mol,面向氢键等弱相互作用;共价键不适用,note 注明口径,绝不假精确)。
        Multiwfn 缺失 → 回传 stdin 脚本;产物缺失/解析为空 → 诚实报错。
        """
        try:
            wf = (wavefn_file or '').strip()
            if not wf:
                return {'ok': False, 'cps': [], 'cpprop_path': None, 'script': '',
                        'note': None, 'error': '未选择波函数文件'}
            mw = self._mw()
            parser = getattr(mw, 'cpprop_parse', None)
            if not callable(parser):
                return {'ok': False, 'cps': [], 'cpprop_path': None, 'script': '',
                        'note': None,
                        'error': '引擎待扩展:multiwfn_driver 无 cpprop_parse(请更新 vcstudio)'}
            mw_exe = (exe or self._tool_paths().get('multiwfn') or '').strip() or None
            r = mw.run(wf, 'aim_cp', exe=mw_exe, workdir=((workdir or '').strip() or None))
            if not r.get('ok'):
                return {'ok': False, 'cps': [], 'cpprop_path': None,
                        'script': r.get('script', ''), 'note': None,
                        'error': r.get('error') or 'AIM 拓扑分析失败'}
            cpp = next((p for p in (r.get('outputs') or [])
                        if str(p).lower().endswith('cpprop.txt')), None)
            if not cpp or not os.path.isfile(cpp):
                return {'ok': False, 'cps': [], 'cpprop_path': None, 'script': '',
                        'note': None,
                        'error': 'AIM 完成但未找到 CPprop.txt 产物(版本导出名差异?请查工作目录)'}
            with open(cpp, encoding='utf-8', errors='replace') as f:
                cps = parser(f.read())
            if not cps:
                return {'ok': False, 'cps': [], 'cpprop_path': cpp, 'script': '',
                        'note': None,
                        'error': 'CPprop.txt 未解析出临界点(版本格式差异,请把样例反馈给我们)'}
            return {'ok': True, 'cps': cps, 'cpprop_path': cpp, 'script': '',
                    'note': ('键能为 Espinosa 经验估算 E≈V(r)/2(换算 kcal/mol),面向氢键等'
                             '弱相互作用 BCP;共价键不适用,发表引用请注明口径。'),
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'cps': [], 'cpprop_path': None, 'script': '',
                    'note': None, 'error': str(e)}

    # ── 外部工具路径(设置页 / 波函数页 / 外部编辑器卡 共用记忆) ──────────────────
    def tool_paths_get(self):
        """读外部工具路径记忆 → {'ok','paths':{key:path},'error'}。"""
        try:
            return {'ok': True, 'paths': self._tool_paths(), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'paths': {}, 'error': str(e)}

    def tool_paths_set(self, paths):
        """合并更新外部工具路径记忆到 config.tool_paths → {'ok','paths','error'}(空串=清除该键值)。"""
        try:
            incoming = dict(paths or {})
            cfg = self._config.load_config()
            tp = dict(cfg.get('tool_paths') or {})
            for k, v in incoming.items():
                key = str(k).strip()
                if not key:
                    continue
                tp[key] = (str(v).strip() if v is not None else '')
            cfg['tool_paths'] = tp
            self._config.save_config(cfg)
            return {'ok': True, 'paths': tp, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'paths': {}, 'error': str(e)}

    # ── 波函数页:分析项分组菜单(单一事实源 = 引擎 multiwfn_driver.ANALYSES) ──
    # v3.2.2:ELF-LOL/ADCH/性质汇总/Fukui-CDFT 四项已自 api 层 _EXTRA_ANALYSES 迁入引擎
    # 注册表(菜单流字节不变);api 不再自带 stdin 脚本,菜单与执行均以引擎为准——
    # 远程分析(wavefn_run_remote 走 ANALYSES)也因此自动获得这四项。

    # 分析项分组(对齐 starpivot:常用 / 实空间与截面 / 弱相互作用 / 其它)
    _WAVEFN_GROUPS = (
        ('常用', ('esp_extrema', 'density_cube', 'esp_cube', 'homo_lumo_cube')),
        ('实空间与截面', ('elf_lol_section', 'alie', 'alie_extrema', 'adch_charge')),
        ('弱相互作用', ('nci_rdg', 'igmh', 'iri')),
        ('其它', ('aim_cp', 'property_summary', 'fukui_cdft')),
    )

    def wavefn_analyses(self):
        """波函数分析项分组菜单(单一事实源:引擎 ANALYSES)→ {'ok','groups':[{group,items:[{key,
        name,note,source,outputs}]}],'error'}。source 恒为 engine(四补充项 v3.2.2 已迁入引擎);
        引擎缺某项 → 菜单诚实少该项(不虚列点不动的卡)。其它组收未分组项。"""
        try:
            eng = dict(self._mw().ANALYSES)
            merged = {}
            for k, v in eng.items():
                merged[k] = {'key': k, 'name': v.get('name', k), 'note': v.get('note', ''),
                             'outputs': list(v.get('outputs') or ()), 'source': 'engine'}
            placed, groups = set(), []
            for gname, keys in self._WAVEFN_GROUPS:
                items = [merged[k] for k in keys if k in merged]
                for it in items:
                    placed.add(it['key'])
                if items:
                    groups.append({'group': gname, 'items': items})
            leftover = [merged[k] for k in merged if k not in placed]
            if leftover:
                other = next((g for g in groups if g['group'] == '其它'), None)
                if other:
                    other['items'].extend(leftover)
                else:
                    groups.append({'group': '其它', 'items': leftover})
            return {'ok': True, 'groups': groups, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'groups': [], 'error': str(e)}

    def wavefn_run_extra(self, wavefn_file, analyses, params=None, exe=None, workdir=None):
        """跑补充分析四项(elf_lol_section/adch_charge/property_summary/fukui_cdft)——兼容入口。

        v3.2.2 起四项在引擎 multiwfn_driver.ANALYSES 注册表,本方法直接按引擎 run() 执行
        (语义等价 wavefn_run;保留本方法兼容旧前端路由与 Fukui 面板直连)。注入的引擎若无
        该项(旧版引擎),按项返回「引擎待扩展」中文说明,绝不假成功。返回
        {'ok','results':[{analysis,ok,outputs,stdout_tail,elapsed_s,script,error}],'error'}。
        """
        try:
            wf = (wavefn_file or '').strip()
            keys = [str(a).strip() for a in (analyses or []) if str(a).strip()]
            if not wf:
                return {'ok': False, 'results': [], 'error': '未选择波函数文件'}
            if not keys:
                return {'ok': False, 'results': [], 'error': '未选择分析项'}
            mw = self._mw()
            registry = dict(getattr(mw, 'ANALYSES', None) or {})
            mw_exe = (exe or self._tool_paths().get('multiwfn') or '').strip() or None
            wd = (workdir or '').strip() or None
            p = dict(params or {})
            results = []
            for k in keys:
                if k not in registry:
                    results.append({'analysis': k, 'ok': False, 'outputs': [],
                                    'stdout_tail': '', 'script': '', 'elapsed_s': 0.0,
                                    'error': (f'引擎待扩展:multiwfn_driver.ANALYSES 无分析项 '
                                              f'{k!r}(引擎版本过旧,请更新 vcstudio)')})
                    continue
                try:
                    r = mw.run(wf, k, exe=mw_exe, workdir=wd, params=p)
                    results.append({'analysis': k, 'ok': bool(r.get('ok')),
                                    'outputs': list(r.get('outputs') or []),
                                    'stdout_tail': r.get('stdout_tail', ''),
                                    'elapsed_s': r.get('elapsed_s', 0.0),
                                    'script': r.get('script', ''),
                                    'error': r.get('error') or None})
                except Exception as e:                    # noqa: BLE001
                    results.append({'analysis': k, 'ok': False, 'outputs': [],
                                    'stdout_tail': '', 'script': '', 'elapsed_s': 0.0,
                                    'error': str(e)})
            return {'ok': any(r['ok'] for r in results), 'results': results, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'results': [], 'error': str(e)}

    @staticmethod
    def _parse_cube_values(path):
        """.cub/.cube → (n_atoms, (nx,ny,nz), 扁平体数据 float 列表)。解析失败 → (0,(0,0,0),[])。"""
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                lines = f.read().splitlines()
            if len(lines) < 6:
                return 0, (0, 0, 0), []
            natoms = int(float(lines[2].split()[0]))
            nx = int(float(lines[3].split()[0]))
            ny = int(float(lines[4].split()[0]))
            nz = int(float(lines[5].split()[0]))
            data_start = 6 + abs(natoms)
            vals = []
            for ln in lines[data_start:]:
                for tok in ln.split():
                    try:
                        vals.append(float(tok))
                    except ValueError:
                        pass
            return abs(natoms), (nx, ny, nz), vals
        except Exception:                                 # noqa: BLE001
            return 0, (0, 0, 0), []

    def wavefn_scatter(self, func1_cube, func2_cube, kind='nci', max_points=3000, out_png=None):
        """NCI/IRI 散点(RDG-sign(λ2)ρ):读两 cube 配对采样 → {'ok','kind','points':[{x,y}],
        'n','png','error'}。func1=sign(λ2)ρ(x)、func2=RDG(y);前端可 echarts 渲染,给 out_png 则
        经 native_charts 另出 PNG(缺 matplotlib 则跳过,points 仍返回)。"""
        try:
            f1 = (func1_cube or '').strip()
            f2 = (func2_cube or '').strip()
            if not f1 or not os.path.isfile(f1):
                return {'ok': False, 'kind': kind, 'points': [], 'n': 0, 'png': None,
                        'error': 'sign(λ2)ρ cube(func1)不存在'}
            if not f2 or not os.path.isfile(f2):
                return {'ok': False, 'kind': kind, 'points': [], 'n': 0, 'png': None,
                        'error': 'RDG cube(func2)不存在'}
            _n1, _d1, xs = self._parse_cube_values(f1)
            _n2, _d2, ys = self._parse_cube_values(f2)
            n = min(len(xs), len(ys))
            if n == 0:
                return {'ok': False, 'kind': kind, 'points': [], 'n': 0, 'png': None,
                        'error': '两 cube 无可解析体数据'}
            step = max(1, n // int(max_points or 3000))
            points = []
            for i in range(0, n, step):
                x, y = xs[i], ys[i]
                if abs(x) <= 0.05 and 0.0 <= y <= 2.0:   # NCI 典型窗口
                    points.append({'x': round(x, 5), 'y': round(y, 5)})
            png = None
            dest = (out_png or '').strip()
            if dest and points:
                try:
                    nc = self._nc()
                    xs2 = [p['x'] for p in points]
                    ys2 = [p['y'] for p in points]
                    got = nc.scaling_relation(
                        xs2, ys2, dest, xlabel=r'sign($\lambda_2$)$\rho$ (a.u.)',
                        ylabel='RDG', fit=False)
                    png = got[0] if isinstance(got, (list, tuple)) and got else dest
                except Exception:                         # noqa: BLE001 出图失败不挡数据
                    png = None
            return {'ok': True, 'kind': kind, 'points': points, 'n': len(points),
                    'png': png, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'kind': kind, 'points': [], 'n': 0, 'png': None,
                    'error': str(e)}

    def wavefn_render_remote(self, scene, files, name, password, remote_dir,
                             remote_exe='vmd', trust_new=False, params=None):
        """(实验性)远程集群渲染波函数场景:上传 cube/结构 → 远端 VMD Tachyon → 下载 PNG。

        返回 {'ok','png'(本地),'tcl','experimental':True,'needs_trust','error'}。任一步失败给
        中文说明;大文件/复杂路径后续完善。VMD 缺 tcl 时回传脚本供手动渲染。
        """
        try:
            import shlex
            sc = (scene or '').strip()
            rdir = (remote_dir or '').strip()
            fmap = dict(files or {})
            if not sc:
                return {'ok': False, 'png': None, 'tcl': '', 'experimental': True,
                        'needs_trust': False, 'error': '未选择渲染场景'}
            if not rdir:
                return {'ok': False, 'png': None, 'tcl': '', 'experimental': True,
                        'needs_trust': False, 'error': '未指定远端工作目录'}
            vmd = self._vmd_()
            spec = vmd.SCENES.get(sc)
            if spec is None:
                return {'ok': False, 'png': None, 'tcl': '', 'experimental': True,
                        'needs_trust': False, 'error': f'未知场景 {sc!r}'}
            for role in (spec.get('files') or ()):
                lp = (fmap.get(role) or '').strip()
                if not lp or not os.path.isfile(lp):
                    return {'ok': False, 'png': None, 'tcl': '', 'experimental': True,
                            'needs_trust': False, 'error': f'渲染文件「{role}」不存在'}
            prof, pw, err = self._resolve(name, password)
            if err:
                return err
            conn = self._conn()
            rexe = (remote_exe or 'vmd').strip() or 'vmd'
            remote_files = {}
            for role, lp in fmap.items():
                remote_files[role] = rdir.rstrip('/') + '/' + os.path.basename(lp)
            remote_out = rdir.rstrip('/') + '/' + sc + '.png'
            try:
                tcl = spec['build'](remote_files, remote_out, dict(params or {}))
            except Exception as e:                        # noqa: BLE001
                return {'ok': False, 'png': None, 'tcl': '', 'experimental': True,
                        'needs_trust': False, 'error': f'场景脚本生成失败:{e}'}
            try:
                client, jump = conn.open_client(prof, pw, trust_new=trust_new)
            except conn.ConnectError as e:
                return {'ok': False, 'png': None, 'tcl': tcl, 'experimental': True,
                        'needs_trust': bool(getattr(e, 'needs_trust', False)),
                        **self._host_key_evidence(e), 'error': str(e)}
            local_png = None
            try:
                sftp = client.open_sftp()
                for role, lp in fmap.items():
                    sftp.put(lp, remote_files[role])
                tcl_remote = rdir.rstrip('/') + '/_vcs_scene.tcl'
                with sftp.open(tcl_remote, 'w') as f:
                    f.write(tcl)
                cmd = (f'cd {shlex.quote(rdir)} && {rexe} -dispdev text -eofexit '
                       f'-e _vcs_scene.tcl')
                _in, out, _err = client.exec_command(cmd, timeout=1800)
                code = out.channel.recv_exit_status()
                tail = '\n'.join(out.read().decode('utf-8', errors='replace')
                                 .splitlines()[-40:])
                if code == 0:
                    first = next(iter(fmap.values()))
                    local_png = os.path.join(os.path.dirname(first), sc + '_remote.png')
                    try:
                        sftp.get(remote_out, local_png)
                    except Exception:                     # noqa: BLE001 下载失败仅记
                        local_png = None
                sftp.close()
            finally:
                conn.close_quiet(client, jump)
            ok = local_png is not None and os.path.isfile(local_png)
            return {'ok': ok, 'png': local_png, 'tcl': tcl, 'experimental': True,
                    'needs_trust': False,
                    'error': None if ok else ('远端渲染完成但未取回 PNG(退出码/网络问题):' + tail
                                              if code == 0 else f'远端 VMD 退出码 {code};{tail}')}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'png': None, 'tcl': '', 'experimental': True,
                    'needs_trust': False, 'error': str(e)}
