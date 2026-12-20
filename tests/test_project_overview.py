"""Exercise project transitions with delayed local bridge responses."""
from tests.test_workspace_runtime_assets import ASSETS, _run_node


_PROJECT = str(ASSETS / "project.js")
_SETUP = r"""
const select = element('pj-select');
const table = element('pj-table');
const files = element('pj-report-files');
const summary = element('pj-project-summary');
const overview = element('pj-overview');
const name = element('pj-overview-name');
const progress = element('pj-progress');
const label = element('pj-progress-label');
const hint = element('pj-overview-next');
const first = {project_id: 'project-a', name: 'Pt <111>', n_done: 3, n_members: 4};
const second = {project_id: 'project-b', name: 'Ni', n_done: 0, n_members: 2,
                pipeline_stage: 'submit'};
const pending = [];
VCS.call = async (method, id) => {
  if (method === 'proj_evaluate_candidate') return null;
  assert.strictEqual(method, 'proj_delta');
  const wait = deferred();
  pending.push({id, ...wait});
  return wait.promise;
};
loadAsset(process.argv[1]);
const hooks = window.Project.__test;
const state = hooks.State;
state.projects = [first, second];
hooks.applyProjectSelection(first);
"""


def test_switch_clears_previous_results_and_rejects_late_delta_even_after_return():
    _run_node(
        _SETUP + r"""
const old = hooks.delta();
assert.equal(pending[0].id, first.project_id);
files.innerHTML = 'project-a-report';
table.innerHTML = 'old-result';
hooks.applyProjectSelection(second);
assert.equal(table.innerHTML, '');
assert.equal(files.innerHTML, '');
hooks.applyProjectSelection(first);
pending[0].resolve({ok: true, rows: [], note: 'stale-delta'});
assert.equal(await old, null);
assert.equal(state.deltaResult, null);
assert.equal(table.innerHTML, '');
assert.equal(state.workflowAnalysisReady, false);
""", _PROJECT)


def test_latest_delta_wins_and_a_failed_retry_cannot_resurrect_old_results():
    _run_node(
        _SETUP + r"""
const older = hooks.delta();
const newer = hooks.delta();
const fresh = {ok: true, rows: [], note: 'new-response'};
pending[1].resolve(fresh);
assert.equal(await newer, fresh);
pending[0].resolve({ok: true, rows: [], note: 'old-response'});
assert.equal(await older, null);
assert.equal(state.deltaResult, fresh);
assert.match(table.innerHTML, /new-response/);
const failed = hooks.delta();
pending[2].resolve({ok: false, error: 'unreadable'});
assert.equal(await failed, null);
document.dispatchEvent(new CustomEvent('vcs:language'));
assert.equal(state.deltaResult, null);
assert.equal(table.innerHTML, '');
""", _PROJECT)


def test_project_overview_separates_job_progress_from_scientific_release():
    _run_node(
        _SETUP + r"""
assert.equal(overview.hidden, false);
assert.equal(name.textContent, first.name);
assert.equal(progress.max, 4);
assert.equal(progress.value, 3);
assert.match(label.textContent, /3.*4/);
assert.ok(!summary.innerHTML.includes('Automatic execution'));
hooks.applyProjectSelection(second);
assert.match(hint.textContent, /submi/i);
assert.match(summary.innerHTML, /awaiting submission/);
Object.assign(second, {n_done:2, pipeline_stage:'report_done',
                      publication_gate_status:'blocked', scientific_status:'diagnostic'});
hooks.applyProjectSelection(second);
assert.match(hint.textContent, /diagnostic|blocked/i);
assert.doesNotMatch(hint.textContent, /ready for publication/i);
second.pipeline_needs_human = true;
hooks.applyProjectSelection(second);
assert.match(hint.textContent, /attention/i);
assert.ok(hint.classList.contains('warn'));
hooks.applyProjectSelection(null);
assert.equal(overview.hidden, true);
assert.equal(name.textContent, '');
""", _PROJECT)


def test_complete_numeric_rows_require_explicit_backend_eligibility():
    _run_node(
        _SETUP + r"""
const valid = {ok:true, rows:[{delta_e:0}], final_report_eligible:true};
assert.equal(hooks.finalDeltaReady(valid), true);
for (const override of [
  {ok:false}, {final_report_eligible:false}, {final_report_eligible:undefined},
  {final_report_eligible:'true'}, {error:'incomplete'}, {rows:[]},
  {rows:[{delta_e:null}]}, {rows:[{delta_e:NaN}]}, {rows:[{delta_e:'0'}]},
  {method_consistency:{status:'incompatible'}},
]) {
  assert.equal(hooks.finalDeltaReady({...valid, ...override}), false);
}
""", _PROJECT)


def test_cleared_project_cannot_be_reselected_by_an_older_reload():
    _run_node(
        _SETUP + r"""
const list = deferred();
VCS.workspace = {state:{project_id:''}};
VCS.call = async method => {
  if (method === 'proj_list') return list.promise;
  if (method === 'pipeline_status') return {projects:[
    {project_id:first.project_id, stage:'monitor', needs_human:true},
  ]};
  return {};
};
const pendingSelection = window.Project.selectById(first.project_id);
document.dispatchEvent(new CustomEvent('vcs:workspace-project', {
  detail:{project_id:'',cleared:true},
}));
list.resolve({ok:true,projects:[first,second]});
assert.equal(await pendingSelection, false);
assert.equal(window.Project.current(),null);
assert.equal(select.value,'');
assert.equal(overview.hidden,true);
""", _PROJECT)


def test_partial_refresh_supersedes_cached_rows_without_losing_saved_comparison():
    _run_node(
        _SETUP + r"""
const warning = element('pj-list-warning');
const retry = element('pj-list-retry');
const comparison = element('pj-cmpfigs');
const third = {...first, project_id:'project-c'};
state.projects.push(third);
state.compareSelectionRestored = true;
state.compareProjectIds = new Set(state.projects.map(p=>p.project_id));
VCS.workspace = {state:{project_id:first.project_id}};
let listed = {projects:[{...first,n_done:4},third], status:'degraded',
              excluded_count:2,error:'some excluded'};
const checks = [];
VCS.call = async (method, ids) => {
  if (method==='proj_list') return listed;
  if (method==='proj_compare_preview') checks.push(ids);
  if (method==='pipeline_status') return {projects:[]};
  return {};
};
await window.Project.reload();
assert.deepEqual(window.Project.list().map(p=>p.project_id),[first.project_id,third.project_id]);
assert.equal(window.Project.current().counts.done,4);
assert.equal(warning.hidden,false);
assert.match(warning.textContent,/2/);
assert.equal(retry.hidden,false);
assert.equal(state.compareProjectIds.size,3);
assert.equal(comparison.disabled,true,'do not silently shrink comparison to two projects');
await hooks.refreshComparePreview();
assert.deepEqual(checks,[]);
listed = {projects:[], status:'degraded',excluded_count:3,error:'all excluded'};
await window.Project.reload();
assert.equal(window.Project.current(),null);
assert.equal(state.compareProjectIds.size,3);
assert.doesNotMatch(summary.innerHTML,/start a new|import completed/i);
listed = {projects:[first,second,third],status:'ready'};
await window.Project.reload();
assert.equal(warning.hidden,true);
assert.equal(retry.hidden,true);
assert.equal(state.compareProjectIds.size,3);
assert.equal(comparison.disabled,false);
assert.equal(window.Project.current().project_id,first.project_id);
""", _PROJECT)


def test_unavailable_registry_never_selects_a_cached_target_or_holds_report_permission():
    _run_node(
        _SETUP + r"""
const warning = element('pj-list-warning');
const report = element('pj-report');
const compute = element('pj-delta');
VCS.workspace = {state:{project_id:first.project_id}};
VCS.call = async method => {
  if (method==='proj_list') throw new Error('offline');
  return {};
};
table.innerHTML='old-delta';
files.innerHTML='old-report';
assert.equal(await window.Project.selectById(second.project_id),false);
assert.equal(table.innerHTML,'');
assert.equal(files.innerHTML,'');
assert.equal(warning.hidden,false);
assert.equal(compute.disabled,true);
assert.equal(report.disabled,true);
assert.equal(await hooks.delta(),null);
assert.notEqual(window.Project.current()?.project_id,second.project_id);
""", _PROJECT)
