"""examples/offline_analysis 冒烟:离线跑通 诊断→ΔE→出图→报告,产物齐全、数值合理。"""
import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO = os.path.join(ROOT, 'examples', 'offline_analysis', 'run_demo.py')


def _load_demo():
    spec = importlib.util.spec_from_file_location('offline_run_demo', DEMO)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_demo_runs_offline_and_emits_artifacts(tmp_path):
    demo = _load_demo()
    res = demo.main(str(tmp_path / 'out'))

    # 1) 诊断:4 CONVERGED/DONE + 1 ZBRENT/UNCONVERGED(可续算)
    diags = res['diagnoses']
    zb = diags['ads_Li2S8_zbrent']
    assert zb.failure_class == 'ZBRENT' and zb.state == 'UNCONVERGED' and zb.restartable
    n_done = sum(1 for d in diags.values() if d.state == 'DONE')
    assert n_done == 4

    # 2) ΔE 门控:两个 DONE 构型给数;未完成构型 ΔE 留空
    rows = {r['name']: r for r in res['summary']['rows']}
    assert rows['ads_Li2S4']['delta_e'] == pytest.approx(-2.5, abs=1e-6)
    assert rows['ads_Li2S6']['delta_e'] == pytest.approx(-1.7, abs=1e-6)
    assert rows['ads_Li2S8_zbrent']['delta_e'] is None  # 门控:未完成不给数

    # 3) 出图:至少一个图文件落盘(matplotlib PNG 或 SVG 兜底)
    assert res['charts'] and all(os.path.isfile(f) for f in res['charts'])

    # 4) HTML 报告:自包含且含关键章节
    assert os.path.isfile(res['report'])
    h = open(res['report'], encoding='utf-8').read()
    assert 'ΔE 汇总统计' in h
    assert '吸附能 ΔE' in h
    assert 'ZBRENT' in h                      # 问题作业带诊断证据
    assert '方法学约定' in h


def test_exported_demo_keeps_scientific_values_and_hides_reference_locations(tmp_path):
    docx = pytest.importorskip('docx')
    pypdf = pytest.importorskip('pypdf')
    pytest.importorskip('reportlab')
    _load_demo().main(str(tmp_path))
    word = docx.Document(tmp_path / 'report.docx')
    rows = [[cell.text for cell in row.cells] for row in word.tables[0].rows[1:]]
    assert {row[6] for row in rows} == {'ref_S8'}
    assert all(row[4] == '—' for row in rows if row[2] == 'UNCONVERGED')
    pdf = '\n'.join(page.extract_text() for page in pypdf.PdfReader(tmp_path / 'report.pdf').pages)
    assert 'offline_analysis' not in pdf and 'ref_S8' in pdf
    assert 'ΔE=E(slab+ads)−E(slab)−E(ref)' in ''.join(pdf.split())
    for text in ['-245.000000', '-2.500000', '-1.700000', 'UNCONVERGED', 'ads_Li2S8_zbrent']:
        assert text in pdf
