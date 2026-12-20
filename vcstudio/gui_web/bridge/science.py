"""前端表单、结构及方法证据的规格化函数。"""
from __future__ import annotations

import math
import re

# 合法计算类型(决定 KPOINTS 网格);前端下拉与后端都以此为准
_CALC_TYPES = ('slab', 'bulk', 'molecule')


def _formula_composition(formula: str) -> dict[str, int] | None:
    value = str(formula or '').strip()
    parts = re.findall(r'([A-Z][a-z]?)(\d*)', value)
    if not parts or ''.join(element + count for element, count in parts) != value:
        return None
    result = {}
    for element, count in parts:
        result[element] = result.get(element, 0) + int(count or 1)
    return result


def _poscar_composition_cell(path):
    from vcstudio.generate.poscar import parse_poscar_species, read_cell_vectors, read_poscar
    text = read_poscar(path)
    elements, counts = parse_poscar_species(text)
    return dict(zip(elements, counts)), read_cell_vectors(text)


def _method_bool(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    token = str(value).strip().upper()
    if token in {'T', '.T.', 'TRUE', '.TRUE.'}:
        return True
    if token in {'F', '.F.', 'FALSE', '.FALSE.'}:
        return False
    return None


def _method_number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _method_integer(value):
    number = _method_number(value)
    return int(number) if number is not None and number == int(number) else None


def _method_choice(value, default='F'):
    raw = default if value is None else value
    logical = _method_bool(raw)
    if logical is not None:
        return 'T' if logical else 'F'
    return str(raw).strip().upper()


def _method_vector(value, *, integer=False):
    """Return a finite expanded VASP vector or ``None`` when it is ambiguous."""
    if isinstance(value, (list, tuple)):
        tokens = list(value)
    elif value is None or isinstance(value, bool):
        return None
    else:
        tokens = str(value).replace(',', ' ').split()
    result = []
    for token in tokens:
        repeated = re.fullmatch(r'(\d+)\*([^*]+)', str(token).strip())
        count, raw = (int(repeated.group(1)), repeated.group(2)) if repeated else (1, token)
        number = _method_number(raw)
        if number is None or (integer and number != int(number)):
            return None
        result.extend([int(number) if integer else number] * count)
    return result or None


def _titel_element(titel):
    """Extract the element from a normal VASP TITEL without guessing variants."""
    for token in str(titel or '').split()[1:]:
        base = token.split('_', 1)[0]
        if re.fullmatch(r'[A-Z][a-z]?', base):
            return base
    return None


def _method_u_by_element(plan):
    """Return effective Hubbard settings keyed by element when unambiguous.

    ``LDAU`` is a global switch, but its physical effect is element-local:
    ``LDAUL=-1`` disables the correction for one species.  Comparing only the
    global switch would therefore reject a perfectly valid molecule/slab pair
    when the catalyst alone uses +U.  Unknown vector order remains fail-closed
    for the later energy-comparability gate.
    """
    from vcstudio.project.method_policy import effective_u_by_element
    return effective_u_by_element(plan)


def _norm_calc_type(x) -> str:
    """归一化前端传入的计算类型:非法/缺省一律回落 'slab'(保守且向后兼容)。"""
    s = str(x or '').strip().lower()
    return s if s in _CALC_TYPES else 'slab'
