"""Exercise the shipped report history UI with synthetic, path-free bridge records."""

import shutil
import subprocess
from pathlib import Path

import pytest


ASSET = Path(__file__).resolve().parents[1] / "vcstudio/gui_web/assets/report-workbench.js"
NODE = shutil.which("node")


def test_report_at_desktop_sidebar_width_keeps_format_status_in_document_flow():
    css = ASSET.with_suffix(".css").read_text(encoding="utf-8")
    footer_rules = [block.split("}", 1)[0].replace(" ", "")
                    for block in css.split(".rw-generation{")[1:]]
    assert footer_rules and all("position:sticky" not in rule and "position:fixed" not in rule
                                for rule in footer_rules)
    # The full 232px sidebar leaves only 1000px for the page at 1280px.
    compact = css.partition("@container report-workbench")[2].split("@media", 1)[0]
    assert "grid-template-columns:" in compact and "minmax(0,1fr)" in compact
    assert ".rw-evidence" in compact and "grid-column:1/-1" in compact


def run_history(scenario):
    if NODE is None:
        pytest.skip("Node is needed for the report workbench")
    script = r"""
const assert = require('node:assert/strict');
class Element extends EventTarget {
  constructor(tag, id = '') {
    super();
    this.tagName = tag.toUpperCase(); this.id = id; this.children = []; this.dataset = {};
    this.attributes = {}; this.value = ''; this.hidden = false; this.disabled = false;
  }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return this.attributes[key] ?? null; }
  removeAttribute(key) { delete this.attributes[key]; }
  append(...children) { for (const child of children) this.appendChild(child); }
  appendChild(child) { child.parentElement = this; this.children.push(child); return child; }
  before(child) {
    const parent = this.parentElement; child.parentElement = parent;
    parent.children.splice(parent.children.indexOf(this), 0, child);
  }
  set innerHTML(value) { assert.equal(value, ''); this.children = []; }
  get textContent() { return (this.text || '') + this.children.map(c => c.textContent).join(' '); }
  set textContent(value) { this.text = String(value); this.children = []; }
  focus() { document.activeElement = this; }
  scrollIntoView() { this.scrolled = true; }
  click() { if (!this.disabled) this.dispatchEvent(new Event('click')); }
  descendants() { return [this, ...this.children.flatMap(child => child.descendants())]; }
}
global.window = global;
global.document = Object.assign(new Element('document'), {
  readyState: 'complete', createElement: tag => new Element(tag),
  getElementById(id) { return this.descendants().find(child => child.id === id) || null; },
  querySelectorAll: () => [],
});
const $ = id => document.getElementById('rw-' + id);
for (const id of ['history-list', 'history-heading', 'diff-left', 'diff-right', 'archive-revision', 'insights',
                  'insights-state', 'insights-note', 'insights-heading', 'insights-results',
                  'diff-result', 'graph-result', 'load-graph', 'load-diff', 'compare-revision',
                  'export-capsule']) {
  document.append(new Element(['diff-left', 'diff-right', 'archive-revision'].includes(id)
    ? 'select' : 'div', 'rw-' + id));
}
$('insights-results').hidden = true;
$('insights-note').setAttribute('data-i18n', 'report.insights.empty');
let project = 'project-a';
const calls = [];
window.__VCS_TEST__ = true;
window.Project = { current: () => ({ project_id: project }) };
let respond = () => { throw Error('Unexpected bridge call'); };
window.VCS = {
  i18n: { lang: 'en' },
  t: (key, args, fallback) => (fallback || key).replace(/\{(\w+)\}/g, (_, k) => args[k]),
  call(...args) { calls.push(args); return respond(...args); },
};
require(process.argv[2]);
const seam = window.__VCS_REPORT_WORKBENCH_TEST__;
const state = seam.state;
const render = () => document.dispatchEvent(new Event('vcs:language'));
const tick = () => new Promise(resolve => setImmediate(resolve));
function change(control, value, event = 'change') {
  control.value = value; control.dispatchEvent(new Event(event));
}
function row(report, sequence, digest, extra = {}) {
  return {report_id: report, revision_id: report + '-r' + String(sequence).padStart(4, '0'),
    sequence, preset_id: 'preset-' + report, created_at_utc: '2026-10-14T14:25:00Z',
    artifact_status: 'ready', current: true, manifest_sha256: digest.repeat(64),
    scientific_status: 'diagnostic', scientific_qualification: 'incomplete', ...extra};
}
const stale = row('B', 2, 'f', {current: false, artifact_status: 'stale'});
const other = row('B', 1, 'c');
const target = row('A', 2, 'b');
const base = row('A', 1, 'a');
const unavailable = row('C', 3, 'd', {current: true, artifact_status: 'unavailable'});
const records = [stale, other, target, base, unavailable];
const cards = () => $('history-list').children.filter(el => el.tagName === 'ARTICLE');
const visible = () => cards().filter(card => !card.hidden);
const visibleIds = () => visible().map(card => card.dataset.revisionId);
const cardFor = record => cards().find(card => card.dataset.revisionId === record.revision_id);
const action = (record, name) => cardFor(record).descendants().find(
  el => el.dataset.historyAction === name);
const identity = ({report_id, revision_id, sequence, manifest_sha256}) =>
  ({project_id: project, report_id, revision_id, sequence, manifest_sha256});
const diff = () => ({
  schema: 'vcstudio.report-scientific-diff/v1', project_id: project, ok: true, status: 'ready',
  left: identity(base), right: identity(target), changed: true,
  hashes: [{key: 'manifest', left: base.manifest_sha256, right: target.manifest_sha256}],
});
Object.assign(state, {projectId: project, history: records, historyStatus: 'ready'});
(async () => {
""" + scenario + r"""
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(
        [NODE, "-", str(ASSET)], input=script, encoding="utf-8",
        capture_output=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_local_search_status_and_route_identity_do_not_rebind_any_selection():
    run_history(r"""
state.routeQuery = {spec: 'preset-A', revision: '1'};
state.history = [...records, row('D', 4, 'e', {artifact_status: 'generated_unrecorded'}),
  {sequence: 5, artifact_status: 'ready', current: true}];
render();
const query = $('history-search'), status = $('history-status');
assert.ok(query && status, 'history search and evidence filter');
assert.ok(query.getAttribute('aria-label') && status.getAttribute('aria-label'));
assert.equal(query.type, 'search');
assert.equal(cardFor(base).getAttribute('aria-current'), 'true');
assert.notEqual(cardFor(other).getAttribute('aria-current'), 'true');
assert.match(cardFor(target).textContent, /preset-A/);
assert.match(cardFor(target).textContent, /diagnostic/);
assert.match(cardFor(target).textContent, /incomplete/);
assert.match(cardFor(target).textContent, /bbbbbbbbbbbb/);
const selection = () => ['diff-left', 'diff-right', 'archive-revision'].map(id => $(id).value);
const initial = selection();
query.focus();
change(query, '#1', 'input');
assert.deepEqual(visibleIds(), [other.revision_id, base.revision_id]);
change(query, 'preset-A #0002', 'input');
assert.deepEqual(visibleIds(), [target.revision_id]);
change(query, ' PRESET-a   2026-10  BBBBBBBBBBBBBB ', 'input');
assert.deepEqual(visibleIds(), [target.revision_id]);
assert.match($('history-count').textContent, /1.*7/);
change(status, 'stale');
assert.equal(visible().length, 0);
assert.match($('history-list').textContent, /no matching/i);
assert.equal(document.activeElement, query);
change(query, '', 'input');
assert.deepEqual(visibleIds(), [stale.revision_id]);
change(status, 'current');
assert.deepEqual(visibleIds(), [other.revision_id, target.revision_id, base.revision_id]);
change(status, 'unavailable');
assert.equal(visible().length, 2);
change(status, 'unrecorded');
assert.match(visible()[0].textContent, /generated_unrecorded/);
change(query, 'PRESET-D', 'input');
VCS.i18n.lang = 'zh'; render();
assert.equal($('history-search').value, 'PRESET-D');
assert.equal($('history-status').value, 'unrecorded');
assert.match($('history-count').textContent, /[\u4e00-\u9fff]/);
$('history-reset').click();
assert.equal(visible().length, 7);
assert.equal(document.activeElement, $('history-search'));
assert.deepEqual(selection(), initial);
assert.deepEqual(calls, []);
change($('history-search'), 'preset-B', 'input');
state.projectId = project = 'project-b'; state.history = [base]; render();
assert.equal($('history-search').value, '');
assert.equal(visible().length, 1);
""")


def test_versions_route_reveals_only_an_unambiguous_target_and_can_skip_the_list():
    run_history(r"""
render();
$('history-inspect').click();
assert.equal(document.activeElement, $('insights-heading'));
change($('history-search'), 'preset-B', 'input');
Object.assign(state, {appliedMode: 'report', loadedSpecQuery: 'preset-A', spec: {preset_id: 'preset-A'}});
const enter = async () => {
  document.dispatchEvent(Object.assign(new Event('vcs:route'), {
    detail: {id: 'publish-versions', page: 'report-workbench', query: {spec: 'preset-A', revision: '1'}}
  }));
  await new Promise(done => setTimeout(done, 10));
};
await enter();
assert.equal(cardFor(base).hidden, false);
assert.equal(cardFor(base).scrolled, true);
assert.equal(document.activeElement, $('history-heading'));
state.history = [...records, row('X', 1, 'e', {preset_id: 'preset-A'})];
await enter();
assert.ok(cards().every(card => !card.scrolled && !card.getAttribute('aria-current')));
assert.deepEqual(calls, []);
""")


def test_card_actions_use_exact_ids_and_revalidate_only_after_explicit_comparison():
    run_history(r"""
render();
assert.ok(cardFor(base), 'every history card carries its exact revision id');
assert.equal(action(stale, 'compare').disabled, true);
assert.equal(action(unavailable, 'baseline').disabled, true);
const archive = $('archive-revision').value;
action(base, 'baseline').click();
assert.equal($('diff-left').value, base.revision_id);
assert.ok($('diff-left').title.includes(base.manifest_sha256));
assert.equal(action(base, 'baseline').getAttribute('aria-pressed'), 'true');
assert.equal(action(base, 'compare').disabled, true);
assert.match($('history-baseline').textContent, /preset-A/);
change($('history-search'), target.revision_id, 'input');
assert.deepEqual(calls, []);
let resolve;
respond = () => new Promise(done => { resolve = done; });
action(target, 'compare').click();
assert.deepEqual(calls, [['report_revision_scientific_diff', project, base.revision_id, target.revision_id]]);
assert.equal(action(other, 'baseline').disabled, true);
assert.equal($('compare-revision').disabled, true);
assert.equal(document.activeElement, $('insights-heading'));
assert.equal($('insights').scrolled, true);
resolve(diff()); await tick();
assert.equal(state.insightStatus, 'ready');
assert.equal($('insights-results').hidden, false);
assert.match($('diff-result').textContent, /manifest/);
assert.equal($('archive-revision').value, archive);
change($('history-search'), '', 'input');
assert.equal(state.insightDiff.left.revision_id, base.revision_id);
change($('diff-left'), other.revision_id);
assert.equal($('insights-results').hidden, true);
assert.equal($('diff-result').textContent, '');
assert.equal(action(other, 'baseline').getAttribute('aria-pressed'), 'true');
change($('diff-right'), other.revision_id);
assert.equal($('load-diff').disabled, true);
assert.equal($('compare-revision').disabled, true);
assert.equal(calls.length, 1);
""")


def test_wrong_or_late_bindings_cannot_be_displayed_as_current_evidence():
    run_history(r"""
render();
change($('diff-left'), base.revision_id);
change($('diff-right'), target.revision_id);
for (const invalid of [
  {right: identity(other)}, {left: {...identity(base), manifest_sha256: '0'.repeat(64)}},
  {project_id: 'other-project'}, {changed: null},
]) {
  respond = async () => ({...diff(), ...invalid});
  $('load-diff').click(); await tick();
  assert.equal(state.insightDiff, null);
  assert.equal($('insights-results').hidden, true);
  assert.equal(state.insightStatus, 'unavailable');
}
respond = async () => ({ok: false, status: 'stale', error: 'stale bundle'});
$('load-diff').click(); await tick();
assert.equal(state.insightStatus, 'stale');
assert.equal($('insights-note').textContent, 'stale bundle');
assert.equal($('insights-note').getAttribute('data-i18n'), null);
render();
assert.equal($('insights-note').textContent, 'stale bundle');
let resolve;
respond = () => new Promise(done => { resolve = done; });
$('load-diff').click();
state.bootstrapGeneration += 1;
resolve(diff()); await tick();
assert.equal(state.insightDiff, null);
assert.equal($('insights-results').hidden, true);
state.insightBusy = false; render();
const graph = {schema: 'vcstudio.report-evidence-graph/v1', ok: true, project_id: project,
  revision: identity(target), status: 'ready', nodes: [{id: 'r', label: 'test node'}], edges: []};
respond = async () => ({...graph, revision: identity(base)});
$('load-graph').click(); await tick();
assert.equal(state.insightGraph, null);
respond = async () => graph;
$('load-graph').click(); await tick();
assert.match($('graph-result').textContent, /test node/);
change($('diff-left'), stale.revision_id);
$('load-graph').click(); await tick();
assert.equal(state.insightStatus, 'ready');
assert.match($('graph-result').textContent, /test node/);
change($('diff-right'), other.revision_id);
assert.equal(state.insightGraph, null);
assert.equal($('graph-result').textContent, '');
assert.equal($('insights-results').hidden, true);
""")


def test_unavailable_history_never_looks_empty_or_enables_comparison():
    run_history(r"""
for (const body of [{ok: true, project_id: 'other-project', revisions: records},
                    {ok: true, project_id: null, revisions: records},
                    {ok: true, project_id: project, revisions: [{...base, project_id: 'other-project'}]},
                    {ok: true, project_id: project, revisions: null},
                    {ok: true, project_id: project, revisions: [base, {...base}]}]) {
  respond = async () => body;
  const result = await seam.fetchHistory(project, state.bootstrapGeneration);
  assert.equal(result.status, 'unavailable');
  assert.deepEqual(result.revisions, []);
}
state.history = []; state.historyStatus = 'unavailable'; render();
assert.match($('history-list').textContent, /unavailable/i);
state.historyStatus = 'ready'; render();
assert.match($('history-list').textContent, /no registered/i);
state.history = [stale, unavailable, target]; render();
assert.equal($('compare-revision').disabled, true);
assert.equal($('load-diff').disabled, true);
assert.equal($('diff-right').value, target.revision_id);
assert.equal($('load-graph').disabled, false);
assert.equal($('export-capsule').disabled, false);
change($('diff-right'), unavailable.revision_id);
assert.equal($('load-graph').disabled, true);
assert.equal($('export-capsule').disabled, true);
assert.equal(state.insightStatus, 'unavailable');
""")
