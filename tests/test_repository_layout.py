from pathlib import Path
import re


ROOT = Path(__file__).parents[1]


def test_current_guides_match_registered_routes_and_install_the_gui():
    assets = ROOT / 'vcstudio' / 'gui_web' / 'assets'
    source = (assets / 'workspace.js').read_text(encoding='utf-8')
    routes = source.split('const ROUTES = Object.freeze({', 1)[1].split(
        'const AREA_LABELS', 1)[0]
    destinations = re.findall(r"area: '[^']+', page: '([^']+)'", routes)
    assert len(destinations) == 35
    assert len(set(destinations)) == 12
    assert 'wavefunction' in destinations
    for filename in ('README.md', '使用说明.md', 'docs/user-guide-en.md', 'STRUCTURE.md'):
        guide = (ROOT / filename).read_text(encoding='utf-8')
        assert (f'{len(destinations)} 个语义路由' in guide
                or f'{len(destinations)} semantic routes' in guide)
        assert (f'{len(set(destinations))} 个工作台页面' in guide
                or f'{len(set(destinations))} workspace pages' in guide)
        if filename != 'STRUCTURE.md':
            assert '.[gui,charts,mol,docs]' in guide
            assert 'vcs status' in guide
    verification = (ROOT / 'docs' / 'workbench-refactor.md').read_text(encoding='utf-8')
    assert f'{len(destinations)} 条路由' in verification
    for method in ('dashboard_snapshot()', 'proj_overview()', 'clean_stale_jobs(dirs)'):
        assert method in verification


def test_platform_helpers_do_not_drift_back_to_repository_root():
    assert list(ROOT.glob('*.bat')) == []
    assert list(ROOT.glob('*.cmd')) == []
    assert not (ROOT / '_待处理归档').exists()

    assert (ROOT / 'packaging' / 'windows' / 'build-exe.cmd').is_file()
    assert (ROOT / 'tools' / 'windows' / 'clean-generated.cmd').is_file()
    assert (ROOT / 'docs' / 'archive' / 'README.md').is_file()
    assert (
        ROOT
        / 'docs'
        / 'archive'
        / 'legacy-process'
        / '2026-07-05-夜间优化完成报告.md'
    ).is_file()


def test_generated_cleanup_preserves_artifacts_and_research_results():
    cleanup = (
        ROOT / 'tools' / 'windows' / 'clean-generated.cmd'
    ).read_text(encoding='utf-8')
    build = (
        ROOT / 'packaging' / 'windows' / 'build-exe.cmd'
    ).read_text(encoding='utf-8')

    assert 'packaging\\build_exe.py --full' in build
    assert 'rmdir /s /q "dist"' not in cleanup
    assert 'rmdir /s /q "results"' not in cleanup
    assert 'Preserving dist\\ artifacts and results\\ research outputs.' in cleanup
