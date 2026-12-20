"""结构编辑、分子构建和外部编辑器往返。"""
from __future__ import annotations

import base64
import binascii
import os
import tempfile
import time


class Molecules:
    """结构编辑、分子构建和外部编辑器往返。"""
    # ── 结构查看/编辑器(结构建模页;api 只做 解析/写出/固定层 纯转换,注入可测) ─────
    def _state_to_poscar(self, state, *, sd=None):
        """编辑器 JS 状态 {elements,coords,lattice} → (POSCAR 文本, perm)。

        按物种(首见序)分块以满足 VASP 计数契约;perm 为 state 原子序 → 写出序的映射,供固定层
        标志回填。sd 给定(每 state 原子 bool,True=冻结)且有真值时写 Selective dynamics。
        """
        elements = list((state or {}).get('elements') or [])
        coords = [list(c) for c in ((state or {}).get('coords') or [])]
        lattice = [list(r) for r in ((state or {}).get('lattice') or [])]
        if not elements or len(elements) != len(coords):
            raise ValueError('结构状态无效(元素数与坐标数不一致)')
        if len(lattice) != 3 or any(len(r) < 3 for r in lattice):
            raise ValueError('晶格矢量须为 3×3')
        uniq = []
        for e in elements:
            if e not in uniq:
                uniq.append(e)
        perm = [i for sp in uniq for i, e in enumerate(elements) if e == sp]
        counts = [sum(1 for e in elements if e == sp) for sp in uniq]
        use_sd = isinstance(sd, list) and any(bool(x) for x in sd)
        lines = ['vcstudio structure editor', '1.0']
        for r in lattice:
            lines.append('  ' + ' '.join(f'{float(x):.10f}' for x in r[:3]))
        lines.append('  ' + ' '.join(str(s) for s in uniq))
        lines.append('  ' + ' '.join(str(c) for c in counts))
        if use_sd:
            lines.append('Selective dynamics')
        lines.append('Cartesian')
        for idx in perm:
            x, y, z = coords[idx][:3]
            row = f'  {float(x):.10f} {float(y):.10f} {float(z):.10f}'
            if use_sd:
                fixed = idx < len(sd) and bool(sd[idx])
                row += '  ' + ('F F F' if fixed else 'T T T')
            lines.append(row)
        return '\n'.join(lines) + '\n', perm

    @staticmethod
    def _parse_sd_fixed(poscar_text):
        """带 Selective dynamics 的 POSCAR → 每原子是否冻结(首标志 F)的 bool 列表(写出序)。"""
        lines = poscar_text.splitlines()
        if not (len(lines) > 7 and lines[7].strip()[:1].lower() == 's'):
            return []
        try:
            natoms = sum(int(x) for x in lines[6].split())
        except (ValueError, IndexError):
            natoms = 0
        out = []
        for k in range(natoms):
            idx = 9 + k
            parts = lines[idx].split() if idx < len(lines) else []
            out.append(len(parts) >= 6 and parts[3].strip().upper() == 'F')
        return out

    def struct_load(self, path):
        """加载 POSCAR/CONTCAR → {'ok','struct':{elements,coords,lattice,natoms,formula},'vacuum'}。

        纯解析(复用 structure_view.parse_positions);真空厚度经 slab_builder。缺文件/畸形 → error。
        """
        try:
            p = (path or '').strip()
            if not p or not os.path.isfile(p):
                return {'ok': False, 'struct': None, 'vacuum': None,
                        'error': '结构文件不存在'}
            with open(p, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
            parsed = self._sview.parse_positions(content)
            elements = parsed['elements']
            uniq = []
            for e in elements:
                if e not in uniq:
                    uniq.append(e)
            formula = ' '.join(f'{s}{sum(1 for e in elements if e == s)}' for s in uniq)
            vac = None
            try:
                vac = round(self._slab_builder.vacuum_thickness(content), 3)
            except Exception:                             # noqa: BLE001 真空计算失败不挡加载
                vac = None
            return {'ok': True, 'vacuum': vac,
                    'struct': {'elements': elements, 'coords': parsed['coords'],
                               'lattice': parsed['cell'], 'natoms': len(elements),
                               'formula': formula},
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'struct': None, 'vacuum': None, 'error': str(e)}

    def struct_save(self, state, path):
        """编辑器状态 → POSCAR 落盘(Cartesian;state.fixed 有真值则写 Selective dynamics)。"""
        try:
            p = (path or '').strip()
            if not p:
                return {'ok': False, 'path': None, 'error': '未指定保存路径'}
            sd = (state or {}).get('fixed')
            text, _ = self._state_to_poscar(
                state, sd=sd if isinstance(sd, list) else None)
            os.makedirs(os.path.dirname(os.path.abspath(p)) or '.', exist_ok=True)
            with open(p, 'w', encoding='utf-8') as f:
                f.write(text)
            return {'ok': True, 'path': p, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'path': None, 'error': str(e)}

    def struct_fix_layers(self, state, n_layers):
        """冻结最底 n 层(调 slab_builder.fix_bottom_layers)→ 每原子冻结 bool(state 序)+ 真空厚度。

        n_layers ≤0 或 ≥ 总层数 → slab_builder 抛 ValueError,此处兜成 error。返回
        {'ok','fixed':[bool...],'fixed_count','vacuum','error'}。
        """
        try:
            n = int(n_layers)
            text, perm = self._state_to_poscar(state)
            new_text = self._slab_builder.fix_bottom_layers(text, n)
            built = self._parse_sd_fixed(new_text)
            fixed = [False] * len(perm)
            for built_i, state_i in enumerate(perm):
                if built_i < len(built):
                    fixed[state_i] = built[built_i]
            vac = None
            try:
                vac = round(self._slab_builder.vacuum_thickness(new_text), 3)
            except Exception:                             # noqa: BLE001
                vac = None
            return {'ok': True, 'fixed': fixed,
                    'fixed_count': sum(1 for x in fixed if x),
                    'vacuum': vac, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'fixed': None, 'fixed_count': 0,
                    'vacuum': None, 'error': str(e)}

    def struct_vacuum(self, state):
        """当前编辑器状态的 c 向真空层厚度(Å)→ {'ok','vacuum','error'}(编辑后实时刷新)。"""
        try:
            text, _ = self._state_to_poscar(state)
            return {'ok': True,
                    'vacuum': round(self._slab_builder.vacuum_thickness(text), 3),
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'vacuum': None, 'error': str(e)}

    # ── ①结构建模页·分子建模区(图片识别 → SMILES → 3D 建模 → 外部编辑器往返) ─────
    _MOL_BOX = 15.0                                       # 分子装盒边长(Å;编辑器晶格 + 保存 POSCAR)

    @classmethod
    def _mol_struct(cls, elements, coords, formula):
        """elements/coords + 分子式 → 编辑器 struct dict(立方盒晶格,便于 3D 渲染/POSCAR 导出)。"""
        box = cls._MOL_BOX
        return {'elements': list(elements), 'coords': [list(c) for c in coords],
                'lattice': [[box, 0.0, 0.0], [0.0, box, 0.0], [0.0, 0.0, box]],
                'natoms': len(list(elements)), 'formula': formula}

    def mol_ocsr_probe(self):
        """探测 DECIMER(图片 OCSR)可用性 → {'ok','available','detail','error'}(卡顶提示条)。"""
        try:
            r = self._mb().ocsr.probe()
            return {'ok': True, 'available': bool(r.get('available')),
                    'detail': r.get('detail', ''), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'available': False, 'detail': '', 'error': str(e)}

    def mol_image_to_smiles(self, image_path):
        """分子结构图片 → SMILES(DECIMER)→ {'ok','smiles','elapsed_ms','error'}。"""
        try:
            p = (image_path or '').strip()
            if not p:
                return {'ok': False, 'smiles': '', 'elapsed_ms': 0.0, 'error': '未选择图片文件'}
            r = self._mb().ocsr.image_to_smiles(p)
            return {'ok': bool(r.get('ok')), 'smiles': r.get('smiles', ''),
                    'elapsed_ms': r.get('elapsed_ms', 0.0), 'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'smiles': '', 'elapsed_ms': 0.0, 'error': str(e)}

    def mol_image_b64_to_smiles(self, image_b64, suffix='.png'):
        """剪贴板图片(base64,可带 data:image/...;base64, 前缀)→ 临时 PNG → DECIMER OCSR。

        对齐 starpivot「粘贴图片」:前端 Ctrl+V 取剪贴板位图转 base64 直传,无需先存文件。
        返回 {'ok','smiles','elapsed_ms','image_path','error'};image_path 为落盘的临时
        图片(供复查/复用),识别失败原样透传引擎中文说明。
        """
        try:
            s = (image_b64 or '').strip()
            if not s:
                return {'ok': False, 'smiles': '', 'elapsed_ms': 0.0,
                        'image_path': None, 'error': '剪贴板里没有图片数据'}
            if s.lower().startswith('data:') and ',' in s:
                s = s.split(',', 1)[1]                    # 剥 dataURL 前缀
            try:
                blob = base64.b64decode(s, validate=True)
            except (binascii.Error, ValueError):
                return {'ok': False, 'smiles': '', 'elapsed_ms': 0.0, 'image_path': None,
                        'error': '图片数据不是合法 base64(请直接对分子结构截图后 Ctrl+V)'}
            if len(blob) < 64:
                return {'ok': False, 'smiles': '', 'elapsed_ms': 0.0, 'image_path': None,
                        'error': '图片数据过小,疑非图片(请粘贴分子结构截图)'}
            ext = str(suffix or '.png').lower()
            if ext not in ('.png', '.jpg', '.jpeg'):
                ext = '.png'
            tmpdir = os.path.join(tempfile.gettempdir(), 'vcstudio_paste')
            os.makedirs(tmpdir, exist_ok=True)
            path = os.path.join(tmpdir, f'paste_{int(time.time() * 1000)}{ext}')
            with open(path, 'wb') as f:
                f.write(blob)
            r = self._mb().ocsr.image_to_smiles(path)
            return {'ok': bool(r.get('ok')), 'smiles': r.get('smiles', ''),
                    'elapsed_ms': r.get('elapsed_ms', 0.0), 'image_path': path,
                    'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'smiles': '', 'elapsed_ms': 0.0,
                    'image_path': None, 'error': str(e)}

    def mol_smiles_svg(self, smiles, width=420, height=300):
        """SMILES → 2D 键线式 SVG(RDKit)→ {'ok','svg','error'}(结构图预览)。"""
        try:
            s = (smiles or '').strip()
            if not s:
                return {'ok': False, 'svg': '', 'error': 'SMILES 为空'}
            r = self._mb().ocsr.smiles_svg(s, width=int(width or 420), height=int(height or 300))
            return {'ok': bool(r.get('ok')), 'svg': r.get('svg', ''),
                    'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'svg': '', 'error': str(e)}

    def mol_smiles_to_3d(self, smiles, forcefield='auto'):
        """SMILES → 3D 结构(RDKit ETKDG + MMFF/UFF)→ 编辑器 struct + 电荷/多重度提示。

        返回 {'ok','struct','charge','multiplicity_hint','warnings','error'}。struct 载入现有编辑器。
        """
        try:
            s = (smiles or '').strip()
            if not s:
                return {'ok': False, 'struct': None, 'charge': 0,
                        'multiplicity_hint': None, 'warnings': [], 'error': 'SMILES 为空'}
            r = self._mb().smiles3d.smiles_to_3d(s, forcefield=(forcefield or 'auto'))
            if not r.get('ok'):
                return {'ok': False, 'struct': None, 'charge': 0, 'multiplicity_hint': None,
                        'warnings': list(r.get('warnings') or []), 'error': r.get('error')}
            return {'ok': True, 'error': None,
                    'struct': self._mol_struct(r['elements'], r['coords'], r['formula']),
                    'charge': r.get('charge', 0),
                    'multiplicity_hint': r.get('multiplicity_hint'),
                    'warnings': list(r.get('warnings') or [])}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'struct': None, 'charge': 0, 'multiplicity_hint': None,
                    'warnings': [], 'error': str(e)}

    def mol_info(self, elements, coords=None, charge=0):
        """分子属性(化学式/原子数/电子数/分子量/建议多重度)→ {'ok', …, 'error'}(属性面板)。"""
        try:
            els = list(elements or [])
            if not els:
                return {'ok': False, 'error': '无原子(先建模或载入结构)'}
            r = self._mb().molinfo.mol_summary(els, coords, int(charge or 0))
            out = {'ok': True, 'error': None}
            out.update(r)
            return out
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def mol_export_editor(self, elements, coords, fmt='xyz', workdir=None):
        """把当前结构写成外部编辑器临时文件(固定名)→ {'ok','path','mtime','error'}(GaussView/Avogadro)。"""
        try:
            els = list(elements or [])
            cds = [list(c) for c in (coords or [])]
            r = self._mb().external_editor.export_for_editor(
                els, cds, fmt=(fmt or 'xyz'), workdir=((workdir or '').strip() or None))
            return {'ok': bool(r.get('ok')), 'path': r.get('path'),
                    'mtime': r.get('mtime'), 'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'path': None, 'mtime': None, 'error': str(e)}

    def mol_open_with(self, path, editor_exe=None):
        """用外部编辑器(或平台默认)打开文件 → {'ok','error'}。editor_exe 空则走 xdg-open/startfile。"""
        try:
            p = (path or '').strip()
            if not p:
                return {'ok': False, 'error': '未指定文件路径'}
            exe = (editor_exe or '').strip() or None
            r = self._mb().external_editor.open_with(p, editor_exe=exe)
            return {'ok': bool(r.get('ok')), 'error': r.get('error') or None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def mol_check_reimport(self, path, last_mtime=None):
        """比对外部编辑文件 mtime 判是否改动过 → {'ok','changed','mtime','error'}(自动检测轮询)。"""
        try:
            p = (path or '').strip()
            if not p:
                return {'ok': False, 'changed': False, 'mtime': None, 'error': '未指定文件路径'}
            r = self._mb().external_editor.check_reimport(p, last_mtime)
            return {'ok': True, 'changed': bool(r.get('changed')),
                    'mtime': r.get('mtime'), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'changed': False, 'mtime': None, 'error': str(e)}

    def mol_reimport(self, path):
        """回读外部编辑结果(xyz/mol 纯手写解析)→ {'ok','struct','error'}(载入编辑器)。"""
        try:
            p = (path or '').strip()
            if not p or not os.path.isfile(p):
                return {'ok': False, 'struct': None, 'error': '编辑文件不存在'}
            r = self._mb().external_editor.reimport(p)
            if not r.get('ok'):
                return {'ok': False, 'struct': None, 'error': r.get('error')}
            els, cds = r['elements'], r['coords']
            formula = self._mb().molinfo.formula(els)
            return {'ok': True, 'error': None, 'struct': self._mol_struct(els, cds, formula)}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'struct': None, 'error': str(e)}
