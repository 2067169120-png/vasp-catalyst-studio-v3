"""Run the production analysis navigation against registry definitions in Node."""

from __future__ import annotations

import json
import re

from tests.test_workspace_runtime_assets import ASSETS, _run_node
from vcstudio.project.analysis_registry import get_analysis


def test_analysis_columns_respond_to_available_page_and_form_widths():
    """The shell expands at 1280px, reducing available width despite a wider window."""
    css = (ASSETS / "analysis-workbench.css").read_text(encoding="utf-8")
    for selector, container in (("analysis-workbench-page", "aw-page"), ("aw-main", "aw-main")):
        assert re.search(rf"\.{selector}\s*\{{[^}}]*container:\s*{container}\s*/\s*inline-size", css)
    assert re.search(r"@container aw-page [^{]+\{[^@]+\.aw-inspector\s*\{[^}]*grid-column", css)
    assert re.search(r"@container aw-main [^{]+\{[^@]+\.aw-controls\s*\{[^}]*grid-template", css)
    assert re.search(r"\.aw-controls\s*\{[^}]*min-width:\s*0", css)
    assert re.search(r"\.aw-field \.ipt\s*\{[^}]*min-width:\s*0", css)


_SETUP = r"""
const analyses = JSON.parse(process.argv[2]);
let project = {project_id: 'p1', name: 'First'};
window.Project = {current: () => project};
const page = element('page-analysis-workbench');
const nav = element('nav');
const registry = element('aw-registry', {tagName: 'UL', parentElement: nav});
nav.appendChild(registry);
const results = element('results');
const denominator = element('aw-denominator', {parentElement: results});
const table = element('aw-table-scroll', {parentElement: results});
results.append(denominator, table);
const alert = element('aw-alert');
const hash = element('aw-status-hash');
const favorite = element('aw-favorite');
const precision = element('aw-precision');
const templates = element('aw-template-list');
const refresh = element('aw-refresh');
// Make inserted controls discoverable and reflect removal of old list items.
function find(node, id) {
  if (node.id === id) return node;
  for (const child of node.children || []) {
    const hit = find(child, id);
    if (hit) return hit;
  }
}
const byId = document.getElementById = id =>
  elements.get(id) || find(nav, id) || find(results, id) || null;
Object.defineProperty(FakeElement.prototype, 'innerHTML', {
  set(value) { if (value === '') this.children.length = 0; },
});
FakeElement.prototype.closest = function(selector) {
  return selector === '[data-analysis-id]' && this.dataset.analysisId ? this : null;
};
function response(id, projectId = project.project_id) {
  return {
    ok: true, project_id: projectId, catalog: {analyses},
    default_spec: {analysis_id: id, project_id: projectId, precision: 4},
    view: {analysis_id: id, data_fingerprint: projectId + '-hash', rows: []},
    preferences: {favorites: ['electronic-structure'], templates: [
      {id: 'saved', analysis_id: 'adsorption-energy', name: 'Saved view'},
    ]}, preference_revision: 3,
  };
}
VCS.call = async (method, projectId, id) => {
  trace.calls.push([method, projectId, id]);
  if (method === 'analysis_workbench_bootstrap') return response(id, projectId);
  return {};
};
loadAsset(process.argv[1]);
document.dispatchEvent(new Event('DOMContentLoaded'));
const workbench = window.AnalysisWorkbench;
const seam = window.__VCS_ANALYSIS_TEST__;
assert.ok(await workbench.open('adsorption-energy'));
const search = byId('aw-registry-search');
const status = byId('aw-registry-status');
const clear = byId('aw-registry-clear');
const summary = byId('aw-registry-count');
function matches() {
  return registry.children.filter(item => !item.hidden).map(item => item.children[0]);
}
function ids() { return matches().map(button => button.dataset.analysisId); }
function input(text) { search.value = text; search.dispatchEvent(new Event('input')); }
function filter(value) { status.value = value; status.dispatchEvent(new Event('change')); }
function key(node, name, options = {}) {
  const event = new Event('keydown', {key: name, ...options});
  node.dispatchEvent(event);
  return event;
}
function activate(button) { registry.dispatchEvent(new Event('click', {target: button})); }
"""


def _navigation(body: str) -> None:
    states = {
        "adsorption-energy": "available",
        "neb-path": "available",
        "electronic-structure": "available",
        "charge-wavefunction": "missing_prerequisite",
        "free-energy-path": "mode_mismatch",
        "aimd-diagnostics": "unavailable",
        "convergence-scan": "not_implemented",
        "task-results": "available",
    }
    records = [
        {
            **get_analysis(key),
            "capability_status": status,
            "activatable": status == "available" and key != "task-results",
            "next_action": f"Inspect {key} evidence",
        }
        for key, status in states.items()
    ]
    _run_node(
        _SETUP + body,
        str(ASSETS / "analysis-workbench.js"),
        json.dumps(records, ensure_ascii=False),
    )


def test_search_is_local_bilingual_and_preserves_view_templates_and_selection():
    _navigation(
        r"""
assert.ok(search && status && clear && summary, 'registry controls are mounted');
assert.strictEqual(search.type, 'search');
assert.strictEqual(search.getAttribute('aria-controls'), registry.id);
assert.strictEqual(summary.getAttribute('aria-live'), 'polite');
const count = trace.calls.length;
const original = table.children[0];
const template = templates.children[0];
const snapshot = seam.snapshot().catalog;
precision.value = '7';
assert.strictEqual(ids()[0], 'electronic-structure');
input('  电子  DOS_pdos   FERMI  ');
assert.deepStrictEqual(ids(), ['electronic-structure']);
assert.ok(matches()[0].children.some(child => child.textContent.includes('fermi_energy')),
  'matched evidence keys should be visible even when absent from the English description');
assert.match(summary.textContent, /1\s*\/\s*8/);
const current = byId('aw-registry-current');
assert.ok(!current.hidden && current.textContent.includes('Adsorption'));
input('No such <script> analysis');
assert.deepStrictEqual(ids(), []);
assert.match(summary.textContent, /No match/i);
assert.strictEqual(clear.disabled, false);
current.click();
assert.strictEqual(search.value, '');
assert.strictEqual(document.activeElement.getAttribute('aria-current'), 'true');
assert.strictEqual(ids().length, 8);
assert.strictEqual(precision.value, '7');
assert.strictEqual(table.children[0], original);
assert.strictEqual(templates.children[0], template);
assert.strictEqual(seam.snapshot().analysis_id, 'adsorption-energy');
assert.deepStrictEqual(seam.snapshot().catalog, snapshot);
assert.strictEqual(trace.calls.length, count);
assert.deepStrictEqual(trace.storageSets, []);
"""
    )


def test_status_and_text_filters_keep_blocked_reasons_and_never_activate_them():
    _navigation(
        r"""
assert.ok(status, 'availability filter is mounted');
const count = trace.calls.length;
filter('available');
assert.deepStrictEqual(ids(), ['electronic-structure', 'adsorption-energy', 'neb-path']);
filter('blocked');
assert.strictEqual(ids().length, 5);
for (const button of matches()) {
  assert.strictEqual(button.disabled, true);
  assert.ok(button.children[3].textContent.includes('Inspect'));
  assert.ok(button.getAttribute('aria-describedby').split(' ').includes(button.children[3].id));
  activate(button);
}
input('Bader');
assert.deepStrictEqual(ids(), ['charge-wavefunction']);
key(search, 'Enter');
assert.strictEqual(document.activeElement, registry.children.find(item => !item.hidden));
assert.strictEqual(document.activeElement.tabIndex, -1);
filter('available');
assert.deepStrictEqual(ids(), []);
clear.click();
assert.strictEqual(ids().length, 8);
assert.strictEqual(document.activeElement, search);
assert.strictEqual(clear.disabled, true);
assert.strictEqual(trace.calls.length, count);
"""
    )


def test_keyboard_language_and_shared_routes_preserve_the_local_filter():
    _navigation(
        r"""
assert.ok(search, 'registry search is mounted');
const routes = [];
VCS.workspace = {navigateRoute: id => routes.push(id)};
input('BARRIER endpoint');
filter('available');
assert.deepStrictEqual(ids(), ['neb-path']);
VCS.i18n.lang = 'zh';
document.dispatchEvent(new Event('vcs:language'));
assert.strictEqual(byId('aw-registry-search'), search);
assert.strictEqual(search.value, 'BARRIER endpoint');
assert.strictEqual(status.value, 'available');
assert.match(clear.textContent, /清除/);
assert.strictEqual(key(search, 'Enter', {isComposing: true}).defaultPrevented, undefined);
assert.ok(key(search, 'ArrowDown').defaultPrevented);
assert.strictEqual(document.activeElement, matches()[0]);
activate(document.activeElement);
await waitFor(() => !seam.snapshot().busy);
assert.deepStrictEqual(routes, []);
assert.strictEqual(seam.snapshot().analysis_id, 'neb-path');
assert.deepStrictEqual(ids(), ['neb-path']);
assert.strictEqual(matches()[0].getAttribute('aria-current'), 'true');
assert.strictEqual(key(registry, 'Escape', {target: matches()[0]}).defaultPrevented, true);
assert.strictEqual(search.value, '');
assert.strictEqual(ids().length, 8);
assert.strictEqual(document.activeElement, search);
activate(matches()[0]);
assert.deepStrictEqual(routes, ['analyze-electronic']);
byId('aw-jump-results').click();
assert.strictEqual(document.activeElement, table);
byId('aw-back-search').click();
assert.strictEqual(document.activeElement, search);
"""
    )


def test_project_switch_and_clear_drop_old_results_even_on_failure_or_late_reply():
    _navigation(
        r"""
const late = deferred();
VCS.call = () => late.promise;
const pending = workbench.refresh();
project = {project_id: 'p2', name: 'Second'};
VCS.call = async () => ({ok: false, error: 'No evidence index for p2'});
const next = workbench.open('adsorption-energy');
assert.strictEqual(hash.textContent, '—', 'old evidence was rendered under another project');
assert.deepStrictEqual(ids(), []);
assert.strictEqual(await next, false);
assert.strictEqual(alert.textContent, 'No evidence index for p2');
assert.strictEqual(favorite.disabled, true);
late.reject(new Error('old failure'));
assert.strictEqual(await pending, false);
assert.strictEqual(alert.textContent, 'No evidence index for p2');
const load = deferred();
VCS.call = () => load.promise;
const retry = workbench.open('adsorption-energy');
project = null;
document.dispatchEvent(new CustomEvent('vcs:workspace-project', {
  detail: {project_id: '', cleared: true},
}));
assert.strictEqual(seam.snapshot().busy, false);
assert.strictEqual(seam.snapshot().project_id, '');
assert.strictEqual(refresh.disabled, true);
load.reject(new Error('orphaned bootstrap'));
assert.strictEqual(await retry, false);
assert.doesNotMatch(alert.textContent, /orphaned/);
assert.deepStrictEqual(ids(), []);
"""
    )


def test_late_preference_conflict_does_not_replace_new_catalog_order_or_alert():
    _navigation(
        r"""
const late = deferred();
const call = VCS.call;
VCS.call = (method, ...args) =>
  method === 'analysis_preferences_favorite' ? late.promise : call(method, ...args);
favorite.click();
assert.strictEqual(seam.snapshot().busy, true);
project = {project_id: 'p2', name: 'Second'};
assert.ok(await workbench.open('electronic-structure'));
late.resolve({ok: false, conflict: true, revision: 5, error: 'old preference conflict',
  preferences: {favorites: ['neb-path']}});
await late.promise;
assert.strictEqual(alert.hidden, true);
document.dispatchEvent(new Event('vcs:language'));
assert.strictEqual(ids()[0], 'electronic-structure');
assert.strictEqual(favorite.getAttribute('aria-pressed'), 'true');
"""
    )


def test_failed_load_can_retry_without_resetting_search_or_using_another_spec():
    _navigation(
        r"""
const route = () => document.dispatchEvent(new CustomEvent('vcs:route', {
  detail: {page: 'analysis-workbench', id: 'analyze-electronic'},
}));
const call = VCS.call;
const late = deferred();
let loads = 0;
VCS.call = () => { loads++; return late.promise; };
route();
route();
assert.strictEqual(loads, 1, 'duplicate route while loading');
assert.strictEqual(hash.textContent, '—');
input('PDOS');
late.resolve(response('adsorption-energy'));
await waitFor(() => !seam.snapshot().busy);
assert.strictEqual(alert.hidden, false);
assert.strictEqual(hash.textContent, '—');
assert.strictEqual(seam.snapshot().analysis_id, 'electronic-structure');
assert.strictEqual(refresh.disabled, false);
VCS.call = call;
refresh.click();
await waitFor(() => !seam.snapshot().busy);
assert.strictEqual(alert.hidden, true);
assert.strictEqual(search.value, 'PDOS');
assert.strictEqual(hash.textContent, 'p1-hash');
assert.deepStrictEqual(ids(), ['electronic-structure']);
VCS.call = async () => ({...response('electronic-structure'), view: {
  analysis_id: 'neb-path', data_fingerprint: 'wrong',
}});
assert.strictEqual(await workbench.refresh(), false);
assert.strictEqual(hash.textContent, 'p1-hash');
assert.strictEqual(alert.hidden, false);
clear.click();
assert.strictEqual(alert.hidden, false, 'filter reset must not erase a server error');
"""
    )
