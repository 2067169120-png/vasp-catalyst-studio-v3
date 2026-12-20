"""PAW_PBE 赝势变体映射 + 本地拼接 + ENMAX≤ENCUT 自洽校验。

复用自 E: layer2_science/potcar_variant.py;唯一改动:去掉硬编码 DEFAULT_LIB_ROOT,
lib_root 缺省时从 vcstudio.shared.config 读本地库根。新增 max_enmax(供 INCAR 校验补 ENCUT)。
按 elements 物种顺序拼接,保证 POTCAR 与 POSCAR/MAGMOM 一致;ENMAX>ENCUT 抛错绝不静默。
中文注释允许,英文标识符。
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field

from vcstudio.shared.config import get_potcar_lib_root

# 元素 → PAW_PBE 变体(经用户 potpaw54 库 ENMAX≤ENCUT 核对坐实)
POTCAR_VARIANT = {
    'C': 'C', 'N': 'N', 'Li': 'Li', 'S': 'S',
    'B': 'B', 'P': 'P',
    'V': 'V_sv', 'Nb': 'Nb_sv', 'Ta': 'Ta_pv',
    'Cr': 'Cr_pv', 'Mn': 'Mn_pv',
    'Fe': 'Fe', 'Co': 'Co', 'Ni': 'Ni', 'Zn': 'Zn',
    'Ti': 'Ti_pv', 'Cu': 'Cu', 'Mo': 'Mo_pv', 'Ru': 'Ru_pv',
    'Pd': 'Pd', 'W': 'W_pv', 'Pt': 'Pt',
    'Sc': 'Sc_sv', 'Y': 'Y_sv', 'Zr': 'Zr_sv', 'Hf': 'Hf_pv',
    'Tc': 'Tc_pv', 'Re': 'Re_pv', 'Os': 'Os_pv', 'Ir': 'Ir',
    'Rh': 'Rh_pv', 'Ag': 'Ag', 'Au': 'Au', 'Cd': 'Cd',
    # ── 2026-07-02 扩充:28 元素,逐一对用户 potpaw_PBE.54 全集核对 TITEL+ENMAX ──
    # 吸附/催化刚需(*H/*O/*OH/H2O、氧化物载体):
    'H': 'H',          # ENMAX 250.0
    'O': 'O',          # ENMAX 400.0(全表最大;补全规则 1.3×max 取整 → ENCUT 520)
    # 卤素:
    'F': 'F',          # 400.0
    'Cl': 'Cl',        # 262.5
    'Br': 'Br',        # 216.3
    'I': 'I',          # 175.6
    # 碱金属 / 碱土(锂硫/掺杂/载体常用):
    'Na': 'Na_pv',     # 259.6
    'K': 'K_sv',       # 259.3
    'Rb': 'Rb_sv',     # 220.1
    'Cs': 'Cs_sv',     # 220.3
    'Be': 'Be',        # 247.5
    'Mg': 'Mg',        # 126.1
    'Ca': 'Ca_sv',     # 266.6
    'Sr': 'Sr_sv',     # 229.4
    'Ba': 'Ba_sv',     # 187.2
    # 主族 p 区:
    'Al': 'Al',        # 240.3
    'Si': 'Si',        # 245.3
    'Ga': 'Ga_d',      # 282.7
    'Ge': 'Ge_d',      # 310.3
    'As': 'As',        # 208.7
    'Se': 'Se',        # 211.6
    'Sn': 'Sn_d',      # 241.1
    'Sb': 'Sb',        # 172.1
    'Te': 'Te',        # 175.0
    'Pb': 'Pb_d',      # 237.8
    'Bi': 'Bi_d',      # 242.8
    # 镧系(载体/助剂;Ce 做 CeO2 请自行在 INCAR 给 DFT+U,工具不代设):
    'La': 'La',        # 219.3
    'Ce': 'Ce',        # 273.0
}

_HEADER_SIZE = 4096
_ENMAX_RE = re.compile(r'(?:^|;)[ \t]*ENMAX[ \t]*=[ \t]*([^;\s]*)', re.MULTILINE)
_TITEL_RE = re.compile(r'^[ \t]*TITEL[ \t]*=[ \t]*([^;\r\n]*)', re.MULTILINE)
_NUMBER_RE = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[EeDd][+-]?[0-9]+)?')


class PotcarError(Exception):
    """赝势变体缺失、库文件缺失或 ENMAX 超 ENCUT 时抛出(绝不静默)。"""


def _resolve_root(lib_root: str | None) -> str:
    root = lib_root if lib_root is not None else get_potcar_lib_root()
    if not root:
        raise PotcarError(
            '未配置 PAW_PBE 赝势库路径(potcar_lib_root 为空)。'
            '请复制 config.example.yaml 为 config.yaml 填写,'
            '或在「生成」页设置赝势库目录,或传入 --lib-root。')
    return root


def variant(element: str) -> str:
    """元素符号 → PAW_PBE 变体目录名。未登记元素抛 PotcarError。"""
    try:
        return POTCAR_VARIANT[element]
    except KeyError:
        raise PotcarError(
            f'元素 {element!r} 未在 POTCAR_VARIANT 登记;'
            f'新增金属请先复核其 ENMAX≤ENCUT 再入表'
        ) from None


def _read_variant(root, variant_name, *, header_only):
    path = os.path.join(root, variant_name, 'POTCAR')
    try:
        # 文本流可能预读正文。预览只检查返回的文件头，完整拼接严格解码，绝不替换坏字节。
        errors = 'surrogateescape' if header_only else 'strict'
        with open(path, 'r', encoding='utf-8', errors=errors) as handle:
            text = handle.read(_HEADER_SIZE + 1) if header_only else handle.read()
    except FileNotFoundError as exc:
        raise PotcarError(f'POTCAR 不存在: {path}') from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise PotcarError(f'无法读取 UTF-8 POTCAR: {path}') from exc
    # 预览和拼接只解析头部完整行，避免把边界截断的数值前缀当成 ENMAX。
    header = text if len(text) <= _HEADER_SIZE else text[:_HEADER_SIZE].rpartition('\n')[0]
    if header_only and re.search(r'[\udc80-\udcff]', header):
        raise PotcarError(f'无法读取 UTF-8 POTCAR: {path}')
    header = header.removeprefix('\ufeff')
    match = _ENMAX_RE.search(re.sub(r'[#!][^\n]*', '', header))
    if not match:
        raise PotcarError(f'POTCAR 缺 ENMAX 行: {path}')
    try:
        token = match.group(1)
        if not _NUMBER_RE.fullmatch(token):
            raise ValueError
        enmax = float(token.replace('D', 'E').replace('d', 'e'))
        if not math.isfinite(enmax) or enmax <= 0:
            raise ValueError
    except ValueError as exc:
        raise PotcarError(f'POTCAR ENMAX 无效: {path}') from exc
    title = _TITEL_RE.search(header)
    return text, enmax, title.group(1).strip() if title else ''


def read_enmax(variant_name: str, lib_root: str | None = None) -> float:
    """从 PAW 变体文件头读取 ENMAX (eV)，不加载整份赝势。"""
    return _read_variant(_resolve_root(lib_root), variant_name, header_only=True)[1]


@dataclass(frozen=True)
class PotcarBundle:
    """一次构建的本地快照。正文不进入 repr、返回给界面的字典或 manifest。"""

    text: str = field(repr=False)
    provenance: list[dict]

    @property
    def max_enmax(self) -> float:
        return max(row['enmax'] for row in self.provenance)

    def checked_text(self, encut: float) -> str:
        if not math.isfinite(encut) or encut <= 0:
            raise PotcarError('ENCUT 必须是正有限数')
        for row in self.provenance:
            if row['enmax'] > encut:
                raise PotcarError(
                    f"{row['element']}({row['variant']}) ENMAX={row['enmax']} 超过 ENCUT={encut:g};"
                    '换低价电子变体或提高 ENCUT'
                )
        return self.text


def _load_bundle(elements, lib_root, overrides, *, header_only):
    root = _resolve_root(lib_root)
    loaded = {}
    chunks = []
    records = []
    for element in elements:
        name = (overrides or {}).get(element) or variant(element)
        if name not in loaded:
            loaded[name] = _read_variant(root, name, header_only=header_only)
        text, enmax, titel = loaded[name]
        if not header_only:
            chunks.append(text)
        records.append({'element': element, 'variant': name, 'titel': titel, 'enmax': enmax})
    return PotcarBundle(''.join(chunks), records)


def load_potcar_bundle(elements: list, lib_root: str | None = None) -> PotcarBundle:
    """每个变体只读一次，按 POSCAR 的顺序拼接，并从同一份文件提取溯源。"""
    return _load_bundle(elements, lib_root, None, header_only=False)


def potcar_provenance(elements: list, lib_root: str | None = None,
                      _force_variant: dict | None = None) -> list:
    """独立预览仅读文件头，返回有序的 element / variant / titel / enmax 记录。"""
    return _load_bundle(elements, lib_root, _force_variant, header_only=True).provenance


def build_potcar(elements: list, encut: int = 400,
                 lib_root: str | None = None,
                 _force_variant: dict | None = None) -> str:
    """按物种顺序拼接本地 PAW_PBE POTCAR，并校验每个变体的 ENMAX。"""
    bundle = _load_bundle(elements, lib_root, _force_variant, header_only=False)
    return bundle.checked_text(encut)


def max_enmax(elements: list, lib_root: str | None = None) -> float:
    """各元素 ENMAX 的最大值(供 INCAR 缺 ENCUT 时按 1.3×max 补全)。

    elements 为空 → ValueError(调用方须保证非空)。
    """
    root = _resolve_root(lib_root)
    if not elements:
        raise ValueError('max_enmax: elements 为空')
    return max(read_enmax(variant(el), root) for el in elements)
