"""生成预览、方法配方确认及单作业输入。"""
from __future__ import annotations

import os

from .science import _norm_calc_type


class Generation:
    """生成预览、方法配方确认及单作业输入。"""
    # ── 生成页(镜像 gui/generate_tab 的调用面:预览/回填/一键生成/文件选择) ─────
    def _method_recipe_backend(self):
        from vcstudio.generate import method_recipes

        return method_recipes

    def _method_recipe_service_instance(self):
        if self._method_recipe_service is None:
            with self._method_recipe_service_lock:
                if self._method_recipe_service is None:
                    self._method_recipe_service = self._method_recipe_backend().MethodRecipeService()
        return self._method_recipe_service

    def _method_recipe_publisher_instance(self):
        if self._method_recipe_publisher is None:
            with self._method_recipe_publisher_lock:
                if self._method_recipe_publisher is None:
                    from vcstudio.generate.method_recipe_publish import MethodRecipePublisher

                    self._method_recipe_publisher = MethodRecipePublisher(
                        job_builder_mod=self._job_builder, manifest_mod=self._manifest,
                        ledger_mod=self._ledger)
        return self._method_recipe_publisher

    @staticmethod
    def _method_recipe_failure(exc):
        """Return a bounded failure without reflecting request paths or secret-like values."""
        from vcstudio.generate.method_recipes import MethodRecipeError

        if isinstance(exc, MethodRecipeError):
            message = str(exc)
        else:
            message = 'method recipe operation failed'
        return {
            'ok': False, 'error': message, 'authorizes_submission': False,
            'scientifically_validated': False,
        }

    def method_recipe_catalog(self):
        try:
            return {'ok': True, 'catalog': self._method_recipe_backend().catalog(),
                    'error': None, 'authorizes_submission': False,
                    'scientifically_validated': False}
        except Exception as exc:                          # noqa: BLE001
            return self._method_recipe_failure(exc)

    def method_recipe_suggest(self, system_type, task, policy_id=None):
        try:
            result = self._method_recipe_backend().suggested_draft(
                system_type, task, policy_id)
            return {'ok': True, **result, 'error': None}
        except Exception as exc:                          # noqa: BLE001
            return self._method_recipe_failure(exc)

    def method_recipe_preview(self, request):
        """Pure-read recipe preview: no config, input, manifest, or ledger writes."""
        try:
            return self._method_recipe_service_instance().preview(request)
        except Exception as exc:                          # noqa: BLE001
            return self._method_recipe_failure(exc)

    def _write_method_recipe(self, plan):
        """Write one confirmed input set through the existing build→manifest→ledger chain."""
        try:
            published = self._method_recipe_publisher_instance().publish(plan)
            payload = published['payload']
            written = published['manifest']
            record = published['record']
            return {
                'ok': True, 'error': None, 'target_id': plan['target_id'],
                'job_id': self._analysis_workbench_public_value(written.get('job_id')),
                'state': written.get('state', 'CREATED'),
                'recipe_semantic_sha256': record['recipe_semantic_sha256'],
                'sidecar_sha256': published['sidecar_sha256'],
                'input_hashes': dict(published['input_hashes']),
                'warnings': self._analysis_workbench_public_value(
                    list(payload.get('warnings') or [])),
                'authorizes_submission': False, 'scientifically_validated': False,
                'scientific_status': 'candidate', 'submitted': False,
                'retryable': False, 'recovery_required': False,
            }
        except Exception as exc:                          # noqa: BLE001
            # POTCAR/build exceptions commonly contain local absolute paths.  The recipe endpoint
            # intentionally does not reflect them across the browser bridge.
            recovery_required = bool(getattr(exc, 'recovery_required', False))
            return {
                'ok': False, 'error': 'confirmed input write failed',
                'target_id': plan['target_id'], 'authorizes_submission': False,
                'scientifically_validated': False, 'submitted': False,
                # A durable journal makes retries idempotent.  ``recovery_required`` means the
                # retry may need external interference removed first, not that the token is burnt.
                'retryable': True,
                'recovery_required': recovery_required,
            }

    def method_recipe_confirm(self, request):
        try:
            return self._method_recipe_service_instance().confirm(
                request, self._write_method_recipe)
        except Exception as exc:                          # noqa: BLE001
            return self._method_recipe_failure(exc)

    def gen_preview(self, poscar_path, incar_path, calc_type='slab'):
        """即时解析预览(镜像 generate_tab._refresh_preview):纯读、不写任何文件。

        summary = {'poscar','incar'} 两段中文摘要(logic.poscar_preview/incar_preview
        自身已把解析问题降级为友好文案);calc_type 由前端「计算类型」下拉传入
        (slab/bulk/molecule,非法值归 slab),影响 KPOINTS 预览;validate 取生成默认(开)。
        """
        try:
            poscar = (poscar_path or '').strip()
            incar = (incar_path or '').strip()
            calc = _norm_calc_type(calc_type)
            cfg = self._config.load_config()
            lib = cfg.get('potcar_lib_root', '') or ''
            pos_txt = self._logic.poscar_preview(poscar, calc)
            inc_txt = self._logic.incar_preview(incar, poscar, lib, True)
            return {'ok': True, 'summary': {'poscar': pos_txt, 'incar': inc_txt},
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'summary': None, 'error': str(e)}

    def gen_state(self):
        """启动回填(镜像 generate_tab._load_state):最近 POSCAR/INCAR/输出目录 + 赝势库。"""
        try:
            cfg = self._config.load_config()
            ui = self._config.get_ui_state(cfg)
            return {'poscar': ui.get('last_poscar', '') or '',
                    'incar': ui.get('last_incar', '') or '',
                    'out_dir': ui.get('last_out', '') or '',
                    'lib_root': cfg.get('potcar_lib_root', '') or ''}
        except Exception as e:                            # noqa: BLE001
            return {'poscar': '', 'incar': '', 'out_dir': '', 'lib_root': '',
                    'error': str(e)}

    def conv_series(self, job_dir):
        """收敛过程序列(C1):读本地 job_dir/OSZICAR(+OUTCAR 若在)→ 逐离子步
        E0/ΔE/|F|max。缺 OSZICAR → 结构化 error(提示先拉取);解析异常兜成 error。
        纯读、不写、不联网;OUTCAR 缺失时降级由 convergence_series 用 notes 说明。
        """
        try:
            d = (job_dir or '').strip()
            osz_path = os.path.join(d, 'OSZICAR')
            if not d or not os.path.isfile(osz_path):
                return {'ok': False, 'series': None,
                        'error': '该作业尚无本地 OSZICAR,请先拉取该作业结果'}
            with open(osz_path, 'r', encoding='utf-8', errors='replace') as f:
                osz_txt = f.read()
            out_path = os.path.join(d, 'OUTCAR')
            out_txt = None
            if os.path.isfile(out_path):
                with open(out_path, 'r', encoding='utf-8', errors='replace') as f:
                    out_txt = f.read()
            series = self._conv.convergence_series(osz_txt, out_txt)
            return {'ok': True, 'series': series, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'series': None, 'error': str(e)}

    def struct_view(self, path, filename=None):
        """结构 3D 预览(C2):读本地 POSCAR/CONTCAR → XYZ + 间隙分析。

        - filename=None:path 本身即结构文件(生成页传选中的 POSCAR 路径)。
        - filename='AUTO':path 为 job_dir,依次试 CONTCAR、POSCAR(拉回后看弛豫结果)。
        - 其他 filename:os.path.join(path, filename)——路径拼接留后端,JS 不碰 os.sep。
        返回 {'ok','view'|None,'used','error'};缺文件/解析失败结构化 error,绝不抛。
        """
        try:
            base = (path or '').strip()
            if not base:
                return {'ok': False, 'view': None, 'used': None,
                        'error': '未提供结构文件路径'}
            if filename == 'AUTO':
                # 依次试 CONTCAR、POSCAR:非空但解析失败(如截断的 CONTCAR)也回退下一个
                errs = []
                for cand in ('CONTCAR', 'POSCAR'):
                    p = os.path.join(base, cand)
                    if not (os.path.isfile(p) and os.path.getsize(p) > 0):
                        continue
                    try:
                        with open(p, 'r', encoding='utf-8', errors='replace') as f:
                            content = f.read()
                        view = self._sview.structure_view(content)
                        return {'ok': True, 'view': view, 'used': cand, 'error': None}
                    except Exception as e:                # noqa: BLE001
                        errs.append(f'{cand}: {e}')
                return {'ok': False, 'view': None, 'used': None,
                        'error': ';'.join(errs) or '该作业目录下没有 CONTCAR/POSCAR,无法预览'}
            elif filename:
                target, used = os.path.join(base, filename), filename
            else:
                target, used = base, os.path.basename(base) or base
            if not os.path.isfile(target):
                return {'ok': False, 'view': None, 'used': None,
                        'error': f'结构文件不存在:{target}'}
            with open(target, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
            view = self._sview.structure_view(content)
            return {'ok': True, 'view': view, 'used': used, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'view': None, 'used': None, 'error': str(e)}

    def dos_view(self, job_dir):
        """DOS 出图(C4):job_dir/vasprun.xml → 出版风格 SVG,同时落 job_dir/dos.svg。

        缺 vasprun.xml → error(拉回清单暂无它,需手动放置);解析失败 → error;
        dos.svg 写失败只 warnings 不挡显示。dosparse/charts 皆纯模块即时导入。
        """
        try:
            d = (job_dir or '').strip()
            xml_path = os.path.join(d, 'vasprun.xml')
            if not d or not os.path.isfile(xml_path):
                return {'ok': False, 'svg': None, 'saved': None, 'warnings': [],
                        'error': '该作业目录下没有 vasprun.xml(拉回清单暂不含它,'
                                 '请从集群手动下载后重试)'}
            from vcstudio.project import charts, dosparse
            with open(xml_path, 'r', encoding='utf-8', errors='replace') as f:
                dos = dosparse.parse_vasprun_dos(f)
            svg = charts.render_dos_svg(dos, title=os.path.basename(d) + ' DOS')
            warnings, saved = [], None
            try:
                out_path = os.path.join(d, 'dos.svg')
                with open(out_path, 'w', encoding='utf-8') as f:
                    f.write(svg)
                saved = out_path
            except Exception as e:                    # noqa: BLE001
                warnings.append(f'dos.svg 保存失败(仅影响落盘,不影响显示):{e}')
            return {'ok': True, 'svg': svg, 'saved': saved,
                    'warnings': warnings, 'error': None}
        except Exception as e:                        # noqa: BLE001
            return {'ok': False, 'svg': None, 'saved': None, 'warnings': [],
                    'error': str(e)}

    def methods_text(self, job_dir):
        """Methods 段生成(C3):读 job_dir 真实 INCAR/KPOINTS/POTCAR →
        {'ok','zh','en','bibtex','warnings'|'error'}。INCAR 缺 → error;
        KPOINTS/POTCAR 缺 → warnings 降级(extract_facts 内已明说)。纯读不写。
        """
        try:
            d = (job_dir or '').strip()
            inc_path = os.path.join(d, 'INCAR')
            if not d or not os.path.isfile(inc_path):
                return {'ok': False, 'zh': None, 'en': None, 'bibtex': None,
                        'warnings': [], 'error': '该作业目录下没有 INCAR,无法生成方法段'}

            def _read(name):
                p = os.path.join(d, name)
                if not os.path.isfile(p):
                    return None
                with open(p, 'r', encoding='utf-8', errors='replace') as f:
                    return f.read()

            r = self._methods.extract_facts(_read('INCAR'), _read('KPOINTS'),
                                            _read('POTCAR'))
            facts = r['facts']
            return {'ok': True,
                    'zh': self._methods.render_zh(facts),
                    'en': self._methods.render_en(facts),
                    'bibtex': self._methods.render_bibtex(facts),
                    'warnings': r['warnings'], 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'zh': None, 'en': None, 'bibtex': None,
                    'warnings': [], 'error': str(e)}

    def gen_run(self, poscar_path, incar_path, out_dir, lib_root, calc_type='slab',
                extra_keywords=None, solvation=None):
        """一键生成(镜像 generate_tab._on_run→build_job_dir→_write_manifest→ledger.register)。

        calc_type 由前端「计算类型」下拉传入(slab/bulk/molecule,非法值归 slab):决定
        KPOINTS 网格(slab 法向仅 1 个 k 点、molecule 为 Gamma 单点、bulk 三维网格)。
        此前 web 硬编码 slab,生成 bulk/molecule 会拿到错误 KPOINTS(缺口分析已指出)。
        校验开关取默认(开)、KPOINTS 仍自动推荐。extra_keywords(每行一条 ``KEY = VALUE``)
        生成后追加到 INCAR 末(自定义关键词,如 LREAL/NCORE);解析不出的行原样保留。
        solvation(可选,默认关,向后兼容):真值/{'enabled':True,'eb_k':78.4}→ 调
        incar_builder.vaspsol_keys 把 LSOL/EB_K 追加进 INCAR,并把「需 VASPsol 补丁编译、
        否则标准 VASP 静默给真空结果」的 advisory 一并进 warnings(绝不假装已溶剂化)。
        job.yaml 与台账写入失败只追加警告,绝不撤销已生成的四件套(同 _write_manifest 口径)。
        """
        try:
            poscar = (poscar_path or '').strip()
            incar = (incar_path or '').strip()
            out = (out_dir or '').strip()
            lib = (lib_root or '').strip()
            # 持久化赝势库(_persist_lib:失败只告警,不挡生成)
            if lib:
                try:
                    self._config.set_potcar_lib_root(lib)
                except Exception:                         # noqa: BLE001
                    pass
            errs = self._logic.validate_generate_inputs(poscar, incar, out, lib)
            if errs:
                return {'ok': False, 'job_dir': None, 'warnings': [],
                        'error': ';'.join(errs)}
            validate, calc_type, kpts = True, _norm_calc_type(calc_type), None
            # 路径记忆:下次启动自动回填(失败静默,同 _on_run)
            try:
                self._config.set_ui_state(last_poscar=poscar, last_incar=incar,
                                          last_out=out)
            except Exception:                             # noqa: BLE001
                pass
            payload = self._job_builder.build_job_dir(
                poscar, incar, out, calc_type=calc_type, kpoints=kpts,
                validate=validate, lib_root=lib)
            warnings = list(payload.get('warnings') or [])
            # 自定义关键词:追加到生成的 INCAR 末(失败只告警,不撤销四件套)
            extra_lines = [ln.strip() for ln in str(extra_keywords or '').splitlines()
                           if ln.strip()]
            if extra_lines:
                try:
                    incar_out = os.path.join(payload['out_dir'], 'INCAR')
                    with open(incar_out, 'a', encoding='utf-8') as f:
                        f.write('\n# === vcstudio 自定义关键词 ===\n')
                        f.write('\n'.join(extra_lines) + '\n')
                    warnings.append(f'已追加 {len(extra_lines)} 条自定义关键词到 INCAR')
                except Exception as e:                    # noqa: BLE001
                    warnings.append(f'自定义关键词追加失败(不影响四件套):{e}')
            # VASPsol 隐式溶剂化(默认关):勾选则把 LSOL/EB_K 追加进 INCAR + advisory 进 warnings
            sol = solvation if isinstance(solvation, dict) else (
                {'enabled': True} if solvation else {})
            if sol.get('enabled'):
                try:
                    ib = self._ib()
                    eb_k = float(sol.get('eb_k', 78.4) or 78.4)
                    keys = ib.vaspsol_keys(True, eb_k=eb_k)
                    incar_out = os.path.join(payload['out_dir'], 'INCAR')
                    with open(incar_out, 'a', encoding='utf-8') as f:
                        f.write('\n# === VASPsol 隐式溶剂化(需 VASPsol 补丁编译的 VASP)===\n')
                        f.write('\n'.join(self._incar_lines_from(keys)) + '\n')
                    warnings.append(f'已启用 VASPsol 隐式溶剂化(EB_K={eb_k:g}),追加 LSOL/EB_K 到 INCAR')
                    adv = getattr(ib, 'VASPSOL_ADVISORY', '')
                    if adv:
                        warnings.append(adv)
                except Exception as e:                    # noqa: BLE001
                    warnings.append(f'VASPsol 键追加失败(不影响四件套):{e}')
            # 落 job.yaml + 登记台账(_write_manifest:失败只告警)
            try:
                self._manifest.create_from_build(
                    payload['out_dir'], payload,
                    poscar_path=poscar, validate=validate)
                self._ledger.register(payload['out_dir'])
            except Exception as e:                        # noqa: BLE001
                warnings.append(f'job.yaml/台账写入失败(不影响四件套):{e}')
            return {'ok': True, 'job_dir': payload['out_dir'],
                    'warnings': warnings, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'job_dir': None, 'warnings': [], 'error': str(e)}
