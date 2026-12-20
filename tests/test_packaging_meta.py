"""发刊要件结构校验:LICENSE / pyproject 元数据。"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def test_license_file_is_mit_plain_text():
    # JOSS 硬性要求:OSI 许可证纯文本文件(README 里提名字不算)
    text = _read('LICENSE')
    assert 'MIT License' in text
    assert 'Copyright' in text
    assert 'WITHOUT WARRANTY' in text.upper()


def test_pyproject_declares_license_and_metadata():
    text = _read('pyproject.toml')
    assert re.search(r'^license\s*=\s*"MIT"$', text, re.MULTILINE)
    assert re.search(r'^license-files\s*=\s*\["LICENSE"\]$', text, re.MULTILINE)
    assert 'classifiers' in text
    assert 'License :: OSI Approved ::' not in text


def test_docs_extra_declares_xlsx_backend_for_draftpack():
    """Full CI's docs extra must provide the optional Draft-Ready XLSX writer."""
    text = _read('pyproject.toml')
    match = re.search(r'^docs\s*=\s*\[(?P<requirements>.*?)^\]', text,
                      flags=re.MULTILINE | re.DOTALL)
    assert match, 'pyproject.toml must define the docs optional-dependency extra'
    requirements = match.group('requirements').lower()
    assert re.search(r'"openpyxl(?:[<>=!~ ].*)?"', requirements), (
        'the docs extra must declare openpyxl so Draft-Ready tables emit XLSX'
    )


def test_citation_cff_parses_with_required_keys():
    import yaml
    data = yaml.safe_load(_read('CITATION.cff'))
    assert data['cff-version']
    assert data['title'] == 'VASP Catalyst Studio'
    assert data['authors'] and data['version'] and data['message']


def test_version_single_source_of_truth():
    """版本号单一事实来源:pyproject 动态取包 __version__,CITATION 与之对齐。

    防回归:历史上 __init__(2.0.0)/pyproject(0.1.0)/CITATION(0.1.0) 三处打架,
    产出物署名(manifest created_by)与发布元数据自相矛盾。此后三者必须一致。
    """
    import yaml

    from vcstudio import __version__

    pyproject = _read('pyproject.toml')
    assert 'dynamic = ["version"]' in pyproject
    assert 'version = {attr = "vcstudio.__version__"}' in pyproject

    cff = yaml.safe_load(_read('CITATION.cff'))
    assert str(cff['version']) == __version__, (
        f"CITATION.cff version={cff['version']!r} 与 "
        f"vcstudio.__version__={__version__!r} 不一致")


def test_v4_release_identity_is_consistent():
    """核对已发布版本的包元数据、引用日期、变更记录、界面及安装说明。"""
    from datetime import date

    import yaml

    from vcstudio import __version__

    assert __version__ == '4.0.0'

    cff = yaml.safe_load(_read('CITATION.cff'))
    assert str(cff['version']) == __version__
    released = cff['date-released']
    assert isinstance(released, date)
    assert '"Development Status :: 5 - Production/Stable"' in _read('pyproject.toml')

    zh = json.loads(_read('vcstudio', 'shared', 'locales', 'zh.json'))
    en = json.loads(_read('vcstudio', 'shared', 'locales', 'en.json'))
    assert zh['app.subtitle'] == 'v4.0 · 证据驱动催化研究工作台'
    assert en['app.subtitle'] == 'v4.0 · Evidence-driven Catalysis Workbench'
    assert (
        'data-i18n="app.subtitle">v4.0 · 证据驱动催化研究工作台</span>'
        in _read('vcstudio', 'gui_web', 'assets', 'index.html')
    )

    changelog = _read('CHANGELOG.md')
    tag = f'v{__version__}'
    heading = f'## {tag} — {released.isoformat()}'
    assert changelog.count(heading) == 1
    assert changelog.index(heading) < changelog.index('## v3.3.0')
    assert f'[Unreleased] — {tag.upper()}' not in changelog
    notes = _read('docs', 'releases', f'{tag}.md')
    for name in (f'VASP-Catalyst-Studio-{tag}-windows.exe',
                 f'vcstudio-{__version__}-py3-none-any.whl'):
        assert name in notes
    for path in (('README.md',), ('使用说明.md',), ('docs', 'user-guide-en.md')):
        assert f'/releases/tag/{tag}' in _read(*path)


def test_contributing_covers_tests_and_issues():
    text = _read('CONTRIBUTING.md')
    assert 'pytest' in text
    assert 'issue' in text.lower()
