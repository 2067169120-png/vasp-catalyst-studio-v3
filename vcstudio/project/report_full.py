"""完整项目报告组装:ΔE 表 + Origin/SVG 图表 + POV-Ray 结构图廊 + 自由能路径 + AI 分析。

编排逻辑(spec 2026-07-06 用户 7 决策落地):
- 图表:先试 Origin(出版级 PNG 落 report_figs/),失败/缺席逐图降级为内嵌 SVG
- 热图:显式 SVG(Origin2024b 真机验证不支持,数据仍在 opju)
- 自由能:优先用 project['molecules_dir'](导入项目自带分子库),不存在再回退
  config['lis_molecules_dir'];算不出(缺物种)记备注不阻塞
- AI:有 keyring key → 调用并持久化进报告;无 → 报告里放提示词包指引
- 结构图:嵌各作业目录 figs/ 里已渲染的 PNG(拉回结果时全自动渲,此处不现渲)
所有外部依赖注入可测;单段失败降级为文字说明,报告永远出得来。
中文注释允许,英文标识符。
"""
from __future__ import annotations

import html
import os
import shutil
import tempfile
import time
from pathlib import Path, PureWindowsPath

from vcstudio.shared.digests import sha256_file as _sha256_path
from vcstudio.generate.incar_builder import parse_incar
from vcstudio.project import (
    adsorption,
    ai_analysis,
    charts,
    freeenergy,
    report,
    report_documents,
)

_INCAR_KEYS = ('ENCUT', 'EDIFF', 'EDIFFG', 'ISMEAR', 'SIGMA', 'ISPIN', 'IVDW', 'GGA', 'NSW', 'IBRION')


def _esc(s):
    return html.escape(str(s if s is not None else ''))


def incar_summary_from_dir(job_dir) -> dict:
    """读作业目录真实 INCAR 的关键键(喂 AI 的真实参数;缺文件 → 空 dict)。"""
    try:
        with open(os.path.join(str(job_dir), 'INCAR'), 'r', encoding='utf-8',
                  errors='replace') as f:
            d = parse_incar(f.read())
    except OSError:
        return {}
    return {k: d[k] for k in _INCAR_KEYS if k in d}


def _energy_source_line(dirs) -> str:
    """Describe recorded per-member energy provenance without inventing one."""
    from vcstudio.shared import manifest as _mm

    sources: list[str] = []
    missing = 0
    for d in dirs:
        m = _mm.load_manifest(d)
        source = str(((m or {}).get('results') or {}).get('energy_source') or '').strip()
        if source:
            if source not in sources:
                sources.append(source)
        else:
            missing += 1
    if sources:
        suffix = f'；另有 {missing} 个成员未记录 energy_source' if missing else ''
        return ('电子总能来源按各成员 job.yaml 记录为：'
                + '、'.join(f'<code>{_esc(source)}</code>' for source in sources)
                + suffix + '。')
    return ('各成员 job.yaml 未完整记录 energy_source；请以成员原始输出复核，'
            '本报告不假定能量全部来自 OSZICAR E0。')


def _member_dirs(proj) -> list:
    """Return all managed members, including imported molecule references."""
    mem = proj.get('members') or {}
    dirs = [mem.get('clean_slab'), mem.get('gas_ref')]
    dirs.extend(mem.get('configs') or [])
    for refs in (mem.get('molecules'), proj.get('species_ref_jobs')):
        if isinstance(refs, dict):
            dirs.extend(refs.values())
        elif isinstance(refs, (list, tuple)):
            dirs.extend(refs)
    result, seen = [], set()
    for directory in dirs:
        if not directory:
            continue
        key = os.path.normcase(os.path.normpath(str(directory)))
        if key not in seen:
            seen.add(key)
            result.append(directory)
    return result


def _species_reference_evidence(delta: dict) -> list[dict]:
    """Use the exact manifest-backed evidence already resolved for ΔE.

    Re-reading ``project['species_refs']`` here would create a second truth
    source and could make the evidence table disagree with the formula.
    """
    rows = delta.get('species_reference_evidence') or []
    return [dict(item) for item in rows if isinstance(item, dict)]


def _stage_report_asset(source, report_dir) -> Path:
    """把外部图片复制到报告包内，返回与报告同卷的稳定路径。

    Windows 的 ``relpath(E:\\data, C:\\report)`` 会直接抛 ``ValueError``。
    报告也不应依赖源作业目录一直存在，因此跨目录图片统一按内容哈希暂存；
    复制临时文件创建在目标目录旁，最终 ``os.replace`` 永远是同卷原子替换。
    """
    source = Path(source)
    report_dir = Path(report_dir)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    try:
        source.resolve().relative_to(report_dir.resolve())
        return source
    except (OSError, ValueError):
        pass
    assets = report_dir / 'report_assets'
    assets.mkdir(parents=True, exist_ok=True)
    safe_stem = ''.join(ch if ch.isalnum() or ch in ('-', '_') else '_'
                        for ch in source.stem).strip('_') or 'figure'
    digest = _sha256_path(source)
    target = assets / f'{safe_stem}-{digest[:12]}{source.suffix.lower()}'
    if target.is_file() and _sha256_path(target) == digest:
        return target
    fd, temp_name = tempfile.mkstemp(
        dir=str(assets), prefix=f'.{safe_stem}-', suffix='.tmp')
    os.close(fd)
    try:
        shutil.copy2(source, temp_name)
        os.replace(temp_name, target)
    finally:
        try:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        except OSError:
            pass
    return target


def _fig_html(png_path, report_dir, caption='') -> str:
    staged = _stage_report_asset(png_path, report_dir)
    try:
        rel = os.path.relpath(str(staged), str(report_dir)).replace(os.sep, '/')
    except ValueError:
        # 理论上暂存后不会再跨盘；保留 file URI 作为只读 HTML 的最后防线，
        # 但 DOCX/PDF 仍只消费上面的包内 staged 路径。
        rel = staged.resolve().as_uri()
    cap = f"<div class='dim' style='text-align:center'>{_esc(caption)}</div>" if caption else ''
    return (f"<div style='margin:12px 0;text-align:center'>"
            f"<img src='{_esc(rel)}' style='max-width:100%;border:1px solid #e5e7eb;"
            f"border-radius:8px'/>{cap}</div>")


def report_bundle_paths(html_path) -> list[Path]:
    """返回已存在的 HTML/DOCX/PDF 同源报告文件，顺序固定。"""
    base = Path(html_path)
    candidates = (base, base.with_suffix('.docx'), base.with_suffix('.pdf'))
    return [path for path in candidates if path.is_file()]


def _native_document_figure(name, key, delta, fed, out_dir):
    """Origin 不可用时给 DOCX/PDF 生成真正可嵌入的 PNG；失败只降级文字。"""
    try:
        from vcstudio.external import native_charts

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        if key == 'ads_bar':
            contract = charts.bar_data_from_delta(name, delta.get('rows') or [])
            data = {
                'adsorbates': list(contract['cols']),
                'substrates': {name: list(contract['matrix'][0])},
            }
            files = native_charts.adsorption_bar(
                data, out_dir / 'adsorption_energy.png',
                negative_up=True, title=f'{name} adsorption energies',
                formats=('png',))
            return Path(files[0]) if files else None
        if key == 'fed' and fed:
            path = {
                'name': name,
                'G': [step['G'] for step in fed['steps']],
                'pds_index': fed.get('pds_index'),
                'u_l': fed.get('u_l'),
            }
            files = native_charts.free_energy_ladder(
                [path], out_dir / 'free_energy_ladder.png',
                step_labels=[step['label'] for step in fed['steps']],
                pds_index=fed.get('pds_index'), show_ul=True,
                title='Li-S free-energy pathway', formats=('png',))
            return Path(files[0]) if files else None
    except Exception:                                    # noqa: BLE001 图缺失不阻断数值报告
        return None
    return None


def _fmt_number(value, digits=6):
    return f'{value:.{digits}f}' if isinstance(value, (int, float)) else '—'


def _effective_report_status(report_status, delta):
    """Resolve the legacy label without granting this renderer gate authority.

    Historical callers may still pass ``auto`` or ``final``.  This low-level
    renderer has no bound validation result, so every value must fail closed to
    ``diagnostic``.  A caller with real gate evidence must use the canonical
    report bundle instead of turning this compatibility renderer into a second
    publication authority.
    """
    return 'diagnostic'


def _display_location(value) -> str:
    """Keep the job label in shared reports, never its machine-specific parent folders."""
    label = PureWindowsPath(str(value or '')).name
    return label if label not in {'', '.', '..'} else '—'


def _document_model(*, proj, name, delta, rows, summary, fed, inc0,
                    kpts_repro, potcar_prov, ai_out, figures, report_status):
    """把 HTML 编排中的同一批真实数据压成 DOCX/PDF 共用结构模型。"""
    values = [row.get('delta_e') for row in delta.get('rows') or []
              if isinstance(row.get('delta_e'), (int, float))]
    status = _effective_report_status(report_status, delta)
    final = status == 'final'
    strongest = None
    if values:
        strongest = min(
            (row for row in delta.get('rows') or []
             if isinstance(row.get('delta_e'), (int, float))),
            key=lambda row: row['delta_e'])
    abstract = [
        (f'本报告汇总 {summary.get("total", 0)} 个受管作业，其中 '
         f'{summary.get("n_done", 0)} 个已完成、{summary.get("n_problem", 0)} 个需处理。'),
    ]
    if strongest:
        abstract.append(
            f'在 {len(values)} 个有效吸附构型中，{strongest.get("name")} 的吸附最强'
            f'（ΔE = {strongest.get("delta_e"):.4f} eV）。')
    if not final:
        abstract.append(
            '当前为诊断报告：尚未通过最终吸附能交付门禁的项目会明确保留缺项，'
            '不会被表述为定稿结论。')

    sections = []
    result_rows = []
    for item in delta.get('rows') or []:
        result_rows.append([
            item.get('name') or '—',
            item.get('species') or item.get('reference_species') or '—',
            item.get('state') or '—',
            _fmt_number(item.get('e_config'), 6),
            _fmt_number(item.get('delta_e'), 6),
            _fmt_number(item.get('dd_e'), 6),
            _display_location(item.get('reference_job')),
            item.get('note') or item.get('reference_note') or '—',
        ])
    result_blocks = [{
        'type': 'table',
        'caption': 'Adsorption-energy results',
        'columns': ['Configuration', 'Species', 'State', 'E(config)',
                    'ΔE', 'ΔΔE', 'Reference', 'Note'],
        'rows': result_rows,
        'column_widths': [81, 40, 84, 61, 51, 48, 56, 55],
        'note': ('Energies in eV. ΔE = E(slab+ads) − E(slab) − E(ref). '
                 'Negative values indicate favorable adsorption.'),
    }]
    if figures:
        for path, caption in figures:
            result_blocks.append({
                'type': 'figure', 'path': str(path), 'caption': caption,
                'compact': caption == 'Adsorption-energy comparison' and len(values) <= 3,
                'alt_text': caption,
            })
    sections.append({'title': '结果与图表 / Results', 'blocks': result_blocks})

    if fed:
        pds = fed.get('pds_index')
        fed_rows = []
        for index, step in enumerate(fed.get('steps') or []):
            fed_rows.append([
                index + 1, step.get('label') or f'Step {index + 1}',
                _fmt_number(step.get('G'), 4),
                'PDS 后态' if pds is not None and index == pds + 1 else '—',
            ])
        sections.append({
            'title': '自由能路径 / Free-energy pathway',
            'blocks': [
                {'type': 'paragraph',
                 'text': (f'极限电位 U_L = {_fmt_number(fed.get("u_l"), 3)} V；'
                          f'决速连接步序号 = {pds if pds is not None else "—"}。')},
                {'type': 'table', 'caption': 'Li-S pathway energies',
                 'columns': ['Step', 'Intermediate', 'G / eV', 'PDS marker'],
                 'rows': fed_rows, 'column_widths': [0.6, 1.8, 1, 1]},
            ],
        })

    method_rows = [[key, value] for key, value in inc0.items()]
    if kpts_repro:
        method_rows.append(['KPOINTS', ' × '.join(str(value) for value in kpts_repro)])
    method_blocks = [{
        'type': 'note',
        'text': ('参数表展示首个可读成员；各作业实际使用其自身目录内的 '
                 'POSCAR/INCAR/KPOINTS/POTCAR，跨成员差异以方法门禁为准。'),
    }]
    if method_rows:
        method_blocks.append({
            'type': 'table', 'caption': 'Representative calculation settings',
            'columns': ['Parameter', 'Value'], 'rows': method_rows,
            'column_widths': [1, 2],
        })
    if potcar_prov:
        method_blocks.append({
            'type': 'table', 'caption': 'Pseudopotential provenance',
            'columns': ['Element', 'Variant', 'TITEL', 'ENMAX / eV'],
            'rows': [[item.get('element') or '—', item.get('variant') or '—',
                      item.get('titel') or '—', item.get('enmax') or '—']
                     for item in potcar_prov],
            'column_widths': [0.8, 1, 2.5, 1],
        })
    sections.append({'title': '计算方法与可复现性 / Methods', 'blocks': method_blocks})

    job_rows = [[item.get('name') or '—', item.get('calc') or '—',
                 item.get('state') or '—', item.get('cluster') or '—',
                 item.get('job_id') or '—', _fmt_number(item.get('energy'), 6),
                 item.get('failure_class') or '—']
                for item in rows]
    sections.append({
        'title': '作业与溯源 / Provenance',
        'blocks': [{
            'type': 'table', 'caption': 'Managed calculation records',
            'columns': ['Job', 'Type', 'State', 'Cluster', 'Job ID', 'E0 / eV',
                        'Diagnosis'],
            'rows': job_rows,
            'column_widths': [87, 76, 88, 46, 44, 66, 61],
        }],
    })

    if ai_out.get('ok'):
        sections.append({
            'title': 'AI 辅助解读 / AI-assisted interpretation',
            'blocks': [
                {'type': 'paragraph', 'text': ai_out.get('analysis_zh') or ''},
                {'type': 'paragraph', 'text': ai_out.get('paragraph_en') or ''},
                {'type': 'bullets', 'items': ai_out.get('caveats') or []},
                {'type': 'note',
                 'text': ('AI 文字仅辅助组织结果，未进入数值链路；'
                          f'置信度：{ai_out.get("confidence") or "未给出"}。')},
            ],
        })

    method_status = (delta.get('method_consistency') or {}).get('status') or 'unverified'
    return {
        'title': f'{name} 催化计算报告',
        'subtitle': ('Adsorption energies, free-energy pathway and calculation records'
                     if fed else 'Adsorption energies and calculation records'),
        'report_label': 'SCIENTIFIC COMPUTATION REPORT',
        'running_title': f'{name} | VASP Catalyst Studio',
        'footer_label': 'Hash-bound calculation evidence | VASP Catalyst Studio',
        'base_dir': str(proj.get('root') or '.'),
        'metadata': {
            'Project': name,
            'Status': 'Final' if final else 'Diagnostic / not final',
            'Method evidence': method_status,
            'Generated': time.strftime('%Y-%m-%d %H:%M:%S'),
        },
        'abstract': abstract,
        'sections': sections,
    }


def generate_project_report(proj: dict, out_path, *, config: dict | None = None,
                            origin_render=None, ai_analyze=None, log=None,
                            report_status='diagnostic') -> Path:
    """组装旧版 HTML + DOCX + PDF 报告；默认仅允许诊断标签。

    这个兼容函数没有绑定验证结果，因此即使旧调用方传入 ``final`` 也只
    发布诊断标签。需要最终报告时必须改用统一报告 bundle 和科学门禁。
    """
    config = config or {}
    log = log or (lambda s: None)
    origin_render = origin_render or _default_origin
    ai_analyze = ai_analyze or ai_analysis.analyze
    out_path = Path(out_path)
    report_dir = out_path.parent
    figs_dir = report_dir / 'report_figs'
    report_dir.mkdir(parents=True, exist_ok=True)
    name = proj.get('name', 'project')

    delta = adsorption.delta_e_rows(proj)
    _annotate_continuations(delta, proj)   # ΔE 行按续算历史注"续算×N"(发刊级可复现)
    dirs = _member_dirs(proj)
    rows = report.collect_jobs(dirs)
    summary = report.summarize(rows)
    sections: list = []
    effective_status = _effective_report_status(report_status, delta)
    if effective_status != 'final':
        sections.append(
            '<section class="report-status diagnostic"><h2>诊断报告 · 非最终科学结论</h2>'
            '<p>当前报告默认按诊断产物发布；只有已经执行科学门禁的上层调用方'
            '才能显式请求最终状态。</p></section>')

    # 逐物种参考是 Li-S 公式的实际第三项，必须与ΔE同页可审计。
    ref_evidence = _species_reference_evidence(delta)
    if ref_evidence:
        ref_rows = []
        for item in ref_evidence:
            hashes = item['hashes'] if isinstance(item['hashes'], dict) else {}
            hash_text = '；'.join(f'{key}:{str(value)[:12]}…'
                                 for key, value in sorted(hashes.items())) or '—'
            conf = item['confirmation'] if isinstance(item['confirmation'], dict) else {}
            conf_text = ('人工确认：' + str(conf.get('reason') or '未填理由')
                         if conf.get('manual') else
                         ('多证据自动门控' if item.get('valid') else '未记录'))
            validation_text = ('可用于 ΔE' if item.get('valid') else
                               (item.get('note') or '参考未通过完整性校验'))
            ref_rows.append(
                f'<tr><td><b>{_esc(item["species"])}</b></td>'
                f'<td>{_esc(item["state"])}</td><td class="num">{_esc(item["energy"])}</td>'
                f'<td><code>{_esc(item["source"] or "未记录")}</code></td>'
                f'<td><code>{_esc(_display_location(item["job"]))}</code></td>'
                f'<td>{_esc(_display_location(item["imported_from"]))}</td>'
                f'<td><code>{_esc(hash_text)}</code></td><td>{_esc(conf_text)}</td>'
                f'<td>{_esc(validation_text)}</td></tr>')
        sections.append(
            '<h2>逐物种参考能与溯源</h2><table><thead><tr>'
            '<th>物种</th><th>状态</th><th>E(ref) / eV</th><th>能量来源</th>'
            '<th>参考作业</th><th>导入源</th><th>SHA256(前12位)</th><th>确认方式</th>'
            '<th>ΔE 门控</th>'
            '</tr></thead><tbody>' + ''.join(ref_rows) + '</tbody></table>')

    formula_rows = []
    for row in delta.get('rows') or []:
        if row.get('delta_e') is None or row.get('e_ref') is None:
            continue
        formula_rows.append(
            f'<tr><td>{_esc(row.get("name"))}</td><td>{_esc(row.get("reference_species") or row.get("species"))}</td>'
            f'<td>{_esc(row.get("reference_state") or "—")}</td>'
            f'<td class="num">{row.get("e_config"):.10f}</td>'
            f'<td class="num">{delta["slab"][1]:.10f}</td>'
            f'<td class="num">{row.get("e_ref"):.10f}</td>'
            f'<td class="num"><b>{row.get("delta_e"):.10f}</b></td></tr>')
    if formula_rows:
        sections.append(
            '<h2>吸附能逐项核算</h2><p><code>ΔE = E(slab+ads) − E(slab) − E(ref)</code></p>'
            '<table><thead><tr><th>构型</th><th>参考物种</th><th>参考状态</th><th>E(slab+ads)</th>'
            '<th>E(slab)</th><th>E(ref)</th><th>ΔE / eV</th></tr></thead><tbody>'
            + ''.join(formula_rows) + '</tbody></table>')

    # ── 0a. ΔE 汇总统计(原版 summary-stats 移植,零依赖) ──
    des = [r['delta_e'] for r in delta['rows'] if isinstance(r.get('delta_e'), (int, float))]
    if des:
        strongest = min(delta['rows'], key=lambda r: r['delta_e']
                        if isinstance(r.get('delta_e'), (int, float)) else 1e9)
        sections.append(
            '<h2>ΔE 汇总统计</h2><p>'
            f'有效构型 {len(des)} 个;最强吸附 <b>{_esc(strongest["name"])}</b>'
            f'(ΔE = {min(des):.4f} eV);最弱 ΔE = {max(des):.4f} eV;'
            f'平均 ΔE = {sum(des) / len(des):.4f} eV。</p>')

    # ── 0b. 计算参数表(INCAR 关键键 + KPOINTS 网格;发刊级可复现) ──
    inc0 = {}
    for d in dirs:
        inc0 = incar_summary_from_dir(d)
        if inc0:
            break
    kpts_repro, potcar_prov = _repro_fields_from_dirs(dirs)
    if inc0 or kpts_repro:
        prow = ''.join(f'<tr><td><code>{_esc(k)}</code></td><td class="num">{_esc(v)}</td></tr>'
                       for k, v in inc0.items())
        if kpts_repro:
            grid = ' × '.join(str(x) for x in kpts_repro)
            prow += (f'<tr><td><code>KPOINTS</code></td>'
                     f'<td class="num">{_esc(grid)}(倒格矢自动网格)</td></tr>')
        tail = (
            "<p class='dim'>本表展示首个可读成员的 INCAR 关键键与首份可用 K 点记录；"
            "不据此推断所有成员参数相同，逐成员值请查看各自输入文件与 job.yaml。</p>"
            + ('' if potcar_prov else
               "<p class='dim'>完整赝势身份(variant/TITEL/ENMAX)见各作业 job.yaml 的 inputs 小节。</p>"))
        sections.append(
            '<h2>计算参数(首个可读成员的 INCAR 关键键 + 可用 K 点网格)</h2>'
            f'<table><thead><tr><th>键</th><th>值</th></tr></thead><tbody>{prow}</tbody></table>'
            + tail)
    # ── 0c. POTCAR 身份小表(赝势溯源:结果永远可答"哪套赝势算的") ──
    if potcar_prov:
        prows = ''.join(
            f'<tr><td>{_esc(p.get("element"))}</td><td>{_esc(p.get("variant"))}</td>'
            f'<td><code>{_esc(p.get("titel"))}</code></td>'
            f'<td class="num">{_esc(p.get("enmax"))}</td></tr>'
            for p in potcar_prov)
        sections.append(
            '<h2>赝势身份(POTCAR provenance)</h2>'
            '<table><thead><tr><th>元素</th><th>variant</th><th>TITEL</th>'
            f'<th>ENMAX / eV</th></tr></thead><tbody>{prows}</tbody></table>'
            "<p class='dim'>赝势本体为版权材料,不随仓库分发;此表仅记身份供溯源与复算对齐。</p>")

    # ── 1. ΔE 图表(Origin 优先,SVG 兜底) ──
    band = config.get('ideal_window')            # 可配理想窗口 (lo, hi);默认不画
    band_label = config.get('ideal_window_label', '理想窗口')
    fed = _try_fed(delta, config, log, proj=proj)
    origin_specs, svg_parts = [], {}
    if not any(r.get('delta_e') is not None for r in (delta.get('rows') or [])):
        sections.append(
            "<p class='dim'>当前报告为诊断版：尚无可用 ΔE。请在软件中处理"
            "缺失的清洁表面/吸附构型，或确认 NEEDS_HUMAN 成员后重新生成。</p>")
    try:
        bar = charts.bar_data_from_delta(name, delta['rows'],
                                         band=band, band_label=band_label)
        origin_specs.append({'kind': 'bar', 'name': 'ads_bar', 'data': bar})
        svg_parts['ads_bar'] = charts.render_bar_svg(bar, title=f'{name} 吸附能')
    except ValueError as e:
        sections.append(f"<p class='dim'>ΔE 柱状图未生成:{_esc(e)}</p>")
    if fed:
        # pds_index 必须透传 freeenergy 的逐电子口径:Li-S 末步 8 e⁻,按原始 ΔG
        # 重算会高亮错步(图上决速步 ≠ U_L 对应步)
        ladder = charts.ladder_data(fed['steps'], u_l=fed['u_l'],
                                    pds_index=fed['pds_index'])
        origin_specs.append({'kind': 'ladder', 'name': 'fed', 'data': ladder})
        corr_note = ('含 ZPE−TS 振动校正(298.15 K)' if fed.get('thermo_corrected')
                     else '电子能未含 ZPE/熵')
        svg_parts['fed'] = charts.render_ladder_svg(
            ladder, title=f'Li-S 放电路径(μ_Li={fed["mu_li"]:.3f} eV,{corr_note})')
    elif (proj.get('molecules_dir') or (config or {}).get('lis_molecules_dir')):
        sections.append(
            "<p class='dim'>Li-S 自由能台阶未生成：分子参考态或吸附态不齐，"
            "或其中存在未确认收敛的结果。NEEDS_HUMAN 分子能量不会进入 μLi/ΔG。</p>")
    origin_images = {}
    document_figures = []
    if origin_specs:
        r = origin_render(origin_specs, str(figs_dir),
                          opju_path=str(figs_dir / f'{name}.opju'))
        origin_images = r.get('images') or {}
        if r.get('error'):
            log(f"Origin 出图部分降级:{r['error'][:200]}")
    if origin_specs:
        sections.append('<h2>图表</h2>')
        for spec in origin_specs:
            key = spec['name']
            if key in origin_images:
                sections.append(_fig_html(origin_images[key], report_dir,
                                          caption=f'{key}(Origin,600dpi 级,工程存 report_figs/{name}.opju)'))
                staged = _stage_report_asset(origin_images[key], report_dir)
                document_figures.append((
                    staged,
                    ('Adsorption-energy comparison' if key == 'ads_bar'
                     else 'Li-S free-energy pathway'),
                ))
            elif key in svg_parts:
                sections.append(svg_parts[key])          # SVG 内嵌兜底
                native = _native_document_figure(
                    name, key, delta, fed, figs_dir / 'native')
                if native is not None:
                    document_figures.append((
                        native,
                        ('Adsorption-energy comparison' if key == 'ads_bar'
                         else 'Li-S free-energy pathway'),
                    ))

    # ── 2. AI 分析(持久化进报告;无 key 给指引) ──
    inc = {}
    for d in dirs:                                       # 逐成员找第一份可读 INCAR(真实参数)
        inc = incar_summary_from_dir(d)
        if inc:
            break
    slab_dir = (proj.get('members') or {}).get('clean_slab')
    slab_els = []
    if slab_dir:
        from vcstudio.shared import manifest as _mm
        slab_els = ((_mm.load_manifest(slab_dir) or {}).get('inputs') or {}).get('elements') or []
    payload = ai_analysis.build_payload(
        project_name=name, delta_rows=delta['rows'],
        incar_summary=inc, path_result=fed, slab_elements=slab_els)
    ai_out = ai_analyze(payload)
    sections.append('<h2>AI 分析</h2>')
    if ai_out.get('ok'):
        cave = ''.join(f'<li>{_esc(c)}</li>' for c in ai_out.get('caveats', []))
        sections.append(
            f"<p>{_esc(ai_out['analysis_zh'])}</p>"
            f"<p style='font-style:italic'>{_esc(ai_out['paragraph_en'])}</p>"
            + (f"<ul class='dim'>{cave}</ul>" if cave else '')
            + f"<p class='dim'>置信度:{_esc(ai_out.get('confidence'))}(AI 生成,须人工核验)</p>")
    else:
        sections.append(f"<p class='dim'>AI 分析未运行:{_esc(ai_out.get('error'))}</p>")

    # ── 3. 结构图廊(嵌已渲染的 POV-Ray PNG) ──
    gallery = []
    for d in dirs:
        fdir = os.path.join(str(d), 'figs')
        if not os.path.isdir(fdir):
            continue
        for png in sorted(os.listdir(fdir)):
            if png.endswith(('_top.png', '_side.png')):
                figure_path = os.path.join(fdir, png)
                caption = f'{os.path.basename(d)} / {png}'
                gallery.append(_fig_html(figure_path, report_dir, caption=caption))
                document_figures.append((
                    _stage_report_asset(figure_path, report_dir), caption))
    if gallery:
        sections.append('<h2>结构图(POV-Ray)</h2>' + ''.join(gallery))

    # ── 4. 方法学约定(原版 methods 节的通用版;论文同款口径,项目专用内容不写死) ──
    if fed and fed.get('thermo_corrected'):
        meta = fed.get('thermo_meta') or {}
        corr_line = ('ΔG 已含吸附态振动热校正(谐振子 ZPE − T·S<sub>vib</sub>,298.15 K;'
                     '物种:' + '、'.join(
                         f'{sp} {v["g_corr"]:+.3f} eV' for sp, v in meta.items()) + ')。')
    else:
        corr_line = '吸附能与 Li-S 路径按 DFT 电子能口径计算，未含 ZPE/熵修正。'
    method_scope = (
        '本项目由外部已算结果导入，软件不默认其 INCAR/ENCUT/K 点一致；'
        '请以上方参数与赝势表为准，对缺失的复现信息做人工稽核。'
        if proj.get('import_source') else
        '各成员使用其受管作业目录内的真实 INCAR；运行控制参数可按成员设置，'
        'ΔE 只在 ENCUT、泛函、色散、DFT+U、自旋与赝势等方法门禁通过后给出。')
    method_check = delta.get('method_consistency') or {}
    if method_check.get('status') == 'verified':
        method_audit_line = '本次 ΔE 各直接能量项的方法指纹已通过一致性核验。'
    elif method_check.get('status') == 'incompatible':
        method_audit_line = ('方法一致性门控未通过：'
                             + '；'.join(method_check.get('issues') or []))
    else:
        method_audit_line = ('方法一致性证据尚不完整：'
                             + '；'.join(method_check.get('warnings') or ['请核对原始输入/输出']))
    conv = ['E<sub>ads</sub> = E(slab+ads) − E(slab) − E(ref),负值 = 有利吸附;'
            'ΔE 着色:&lt; −3 eV 强吸附(绿)、&gt; 0(红)。',
            _energy_source_line(dirs + [row['job'] for row in ref_evidence if row.get('job')]),
            method_audit_line,
            corr_line,
            '成员全部 DONE 才给 ΔE;能量经物理合理性闸(E≥0/|E|&gt;10⁴ 拒收)。',
            '平面波基组不存在基组重叠误差(BSSE),无需 counterpoise 校正;'
            '气相参考的真空盒尺寸见各作业输入文件(POSCAR/CONTCAR)。',
            method_scope]
    if fed:
        conv.insert(1, f'μ<sub>Li</sub> = (E(Li₂S) − E(S₈)/8) / 2 = {fed["mu_li"]:.4f} eV'
                       '(由分子库估算);ΔG 参照 S8* = 0,U<sub>L</sub> = −max(ΔG/Δn·e)(CHE);'
                       'U<sub>L</sub> 是相对 S8/Li₂S 整反应平衡电位的极限电位(整反应参照系),'
                       '非相对 Li/Li⁺ 电极。')
    sections.append('<h2>方法学约定</h2><ul>'
                    + ''.join(f'<li>{c}</li>' for c in conv) + '</ul>')

    document_model = _document_model(
        proj=proj, name=name, delta=delta, rows=rows, summary=summary, fed=fed,
        inc0=inc0, kpts_repro=kpts_repro, potcar_prov=potcar_prov,
        ai_out=ai_out, figures=document_figures, report_status=report_status)
    report_documents.generate_report_documents(
        document_model, out_path.with_suffix('.docx'), out_path.with_suffix('.pdf'))

    html_text = report.render_html(rows, summary, title=f'{name} 完整报告',
                                   delta_e=delta, extra_html=''.join(sections))
    fd, temp_name = tempfile.mkstemp(
        dir=str(report_dir), prefix=f'.{out_path.stem}-', suffix='.html.tmp')
    os.close(fd)
    try:
        with open(temp_name, 'w', encoding='utf-8') as f:
            f.write(html_text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_name, out_path)
    finally:
        try:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        except OSError:
            pass
    return out_path


def _try_fed(delta, config, log, proj=None):
    """有可用分子库时算放电路径;缺物种/失败 → None + 日志,不阻塞报告。

    目录优先级:``proj['molecules_dir']``(导入项目自带) →
    ``config['lis_molecules_dir']``(全局兼容配置)。项目中的路径已失效时也会
    回退全局目录，避免移动项目后整段自由能静默丢失。

    热校正(投稿级):config['freq_dirs'] = {物种: 频率作业目录} 时,自动解析各
    OUTCAR 频率(IBRION=5/6)做 ZPE−TS 校正并叠进 ΔG;有虚频的物种记日志提醒。
    未配置保持电子能口径(报告方法学节明示)。
    """
    project_dir = str((proj or {}).get('molecules_dir') or '').strip()
    config_dir = str((config or {}).get('lis_molecules_dir') or '').strip()
    if project_dir and os.path.isdir(project_dir):
        mol_dir = project_dir
    elif config_dir and os.path.isdir(config_dir):
        mol_dir = config_dir
        if project_dir:
            log(f'项目分子库目录不存在,已回退全局配置:{project_dir}')
    else:
        return None
    g_corr, corr_meta = None, {}
    freq_dirs = (config or {}).get('freq_dirs') or {}
    if freq_dirs:
        from vcstudio.project import thermo
        corr_meta = thermo.load_corrections(freq_dirs)
        if corr_meta:
            excluded = {
                sp: value for sp, value in corr_meta.items()
                if bool(value.get('excluded'))
            }
            corr_meta = {
                sp: value for sp, value in corr_meta.items()
                if sp not in excluded
            }
            g_corr = {
                sp: v['g_corr'] for sp, v in corr_meta.items()
            }
            for species in excluded:
                log(f'{species} thermochemistry excluded：虚频/质量门禁未通过，'
                    '该校正未进入自由能路径')
            for sp, v in corr_meta.items():
                if v['n_imag']:
                    log(f'⚠ {sp} 频率计算含 {v["n_imag"]} 个虚频'
                        f'({v["imag_cm1"]} cm⁻¹):校正已按实频计,请人工核查构型')
    try:
        slab_state, e_slab = delta['slab']
        fed = freeenergy.path_from_project_and_molecules(
            delta['rows'], e_slab=e_slab, molecules_dir=mol_dir, g_corr=g_corr,
            managed_dirs=((proj or {}).get('species_ref_jobs') or {}).values(),
            project=proj)
        for warning in (fed or {}).get('warnings') or []:
            log(f'自由能方法核验提示:{warning}')
        if corr_meta:
            fed['thermo_meta'] = corr_meta
        return fed
    except ValueError as e:
        log(f'自由能路径未生成:{e}')
        return None


def _repro_fields_from_dirs(dirs):
    """从首个可读成员 manifest 取(KPOINTS 网格, POTCAR 身份表)——发刊级可复现字段。

    KPOINTS 优先 manifest 顶层 ``kpoints``,退 ``inputs.kpoints``;POTCAR 身份取
    ``inputs.potcar_provenance``(逐元素 {element/variant/titel/enmax})。任一成员给全即用。
    缺失一律返回 (None, []),调用方按"不展示该表"降级。
    """
    from vcstudio.shared import manifest as _mm
    kpts, prov = None, []
    for d in dirs:
        m = _mm.load_manifest(d)
        if not m:
            continue
        inputs = m.get('inputs') or {}
        if kpts is None:
            kpts = m.get('kpoints') or inputs.get('kpoints')
        # 取元素最全的一份赝势身份(构型含吸附质,元素多于清洁表面)
        cand = inputs.get('potcar_provenance') or []
        if len(cand) > len(prov):
            prov = cand
    return (list(kpts) if kpts else None), list(prov)


def _annotate_continuations(delta, proj):
    """ΔE 表行按各构型 manifest 的续算历史追加"续算×N"备注(attempts 里 result=continued)。"""
    from vcstudio.shared import manifest as _mm
    configs = ((proj.get('members') or {}).get('configs')) or []
    by_name = {os.path.basename(os.path.normpath(str(d))): d for d in configs if d}
    for r in (delta.get('rows') or []):
        d = by_name.get(r.get('name'))
        if not d:
            continue
        m = _mm.load_manifest(d)
        if not m:
            continue
        n = sum(1 for a in (m.get('attempts') or []) if a.get('result') == 'continued')
        if n:
            tag = f'续算×{n}'
            r['note'] = (str(r['note']) + '；' + tag) if r.get('note') else tag


def _default_origin(specs, out_dir, opju_path=None):
    from vcstudio.external import origin_charts
    return origin_charts.render_charts(specs, out_dir, opju_path=opju_path)
