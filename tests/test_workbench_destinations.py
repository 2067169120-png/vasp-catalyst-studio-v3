"""Work area shortcuts must lead to their controls and survive a restart."""
import pytest

from tests.test_workspace_runtime_assets import ASSETS, _run_node
from vcstudio.gui_web.workspace_state import WorkspaceStateError, WorkspaceStateStore


def test_local_wavefunction_route_has_no_project_or_file_parameter(tmp_path):
    store = WorkspaceStateStore(tmp_path / 'workspace.json')
    initial = store.read()
    route = {'hash': '#/analyze/wavefunction', 'area': 'analyze', 'view': 'analyze-wavefunction'}
    store.update({'set': {'route': route}}, expected_revision=initial['revision'])
    assert store.read()['preferences']['route'] == route
    for extra in ('?project=a', '?path=file', '/data'):
        with pytest.raises(WorkspaceStateError):
            store.update({'set': {'route': {**route, 'hash': route['hash'] + extra}}},
                         expected_revision=store.read()['revision'])


def test_route_destinations_and_mode_constraints():
    _run_node(
        r"""
loadAsset(process.argv[1]);
loadAsset(process.argv[2]);
const ws=VCS.workspace;
const finder=window.__VCS_FINDER_TEST__;
const destinations={
  'prepare-batch':['jobs','#qs-add-dir'],
  'prepare-preflight':['jobs','#qs-add'],
  'environment-paths':['settings','#set-potcar'],
  'environment-templates':['cluster','#cl-template'],
  'environment-dependencies':['settings','#deps-overview'],
  'environment-local':['jobs','#local-runner'],
  'run-remote':['jobs','#fm-path'],
};
for (const [route,[page,focus]] of Object.entries(destinations)) {
  const def=ws.routes[route];
  assert.deepStrictEqual([def.page,def.focus],[page,focus],route);
  assert.equal(ws.parseRoute(ws.routeHash(route)).id,route);
}
const wave = ws.routes['analyze-wavefunction'];
assert.equal(wave.page,'wavefunction');
assert.equal(ws.routeHash('analyze-wavefunction',{projectId:'old'}),'#/analyze/wavefunction');
assert.equal(ws.parseRoute('#/analyze/wavefunction').id,'analyze-wavefunction');
assert.equal(ws.parseRoute('#/analyze/wavefunction?project=old'),null);
window.__VCS_WORKSPACE_TEST__.configure({projectId:'missing',projectRows:[]});
assert.ok(finder.match(finder.entries(),'VMD').some(e=>e.id==='analyze-wavefunction' && !e.projectId));
VCS.canActivatePage=page=>page!=='wavefunction';
assert.ok(!finder.entries().some(row=>row.id==='analyze-wavefunction'));
VCS.canActivatePage=page=>page!=='cluster';
assert.equal(ws.routeIsAvailable(ws.routes['run-remote']),false);
assert.equal(ws.routeIsAvailable(ws.routes['environment-templates']),false);
assert.equal(ws.routeIsAvailable(ws.routes['prepare-batch']),true);
""",
        str(ASSETS / 'workspace.js'), str(ASSETS / 'finder.js'),
    )


@pytest.mark.parametrize('route', ['publish-report', 'publish-figures', 'publish-versions'])
def test_switch_project_drops_old_report_and_figure_query_parameters(route):
    _run_node(
        r"""
loadAsset(process.argv[1]);
const workspace = VCS.workspace;
const seam = window.__VCS_WORKSPACE_TEST__;
const page = process.argv[2];
const query = page === 'publish-figures' ? {} : {spec:'report-old',revision:'4'};
const original = workspace.parseRoute(workspace.routeHash(page, {projectId:'a', query}));
seam.configure({projectRows:[{id:'a',name:'Pt'},{id:'b',name:'Pt'}],projectId:'a',route:original});
const apply = workspace.requestProjectSwitch('b', async () => true);
await waitFor(()=>trace.raf.length===1);
trace.raf.shift()();
assert.ok(await apply);
assert.equal(workspace.state.project_id,'b');
assert.equal(workspace.current.id,page);
assert.deepEqual(workspace.current.query,{project:'b'});
assert.deepEqual(workspace.parseRoute(window.location.hash).query,{project:'b'});
assert.equal(workspace.routeHash(page,{projectId:'b',query:original.query}),window.location.hash);
""", str(ASSETS / 'workspace.js'), route)


def test_switch_clears_old_html_and_disables_report_actions_before_reading_next_project():
    _run_node(
        r"""
const frame = element('rw-preview-frame');
element('rw-preview-empty',{hidden:true});
const form = element('rw-spec-form');
const publish = element('rw-publish');
const scope = element('rw-scope-project');
const picker = element('rw-pick-output');
const hash = element('rw-meta-model',{textContent:'old',title:'old'});
frame.setAttribute('srcdoc','Project A');
const pending = deferred();
let project = {project_id:'b',name:'second'};
window.Project={current:()=>project};
VCS.call = async method => method==='report_workbench_bootstrap'
  ? pending.promise : {ok:true,project_id:'b',revisions:[]};
loadAsset(process.argv[1]);
const hooks=window.__VCS_REPORT_WORKBENCH_TEST__;
Object.assign(hooks.state,{
  projectId:'a', spec:{preset_id:'old'}, capabilityReady:true,
  preview:{project_id:'a', html:'Project A'}, bootstrap:{scientific_status:'final'},
  outputDestinationToken:'old', publishedPreviewId:'old', dirty:false,
});
const loading = hooks.loadBootstrap();
assert.equal(frame.hasAttribute('srcdoc'),false);
assert.ok(frame.hidden && form.hidden && publish.disabled && picker.disabled);
assert.equal(hash.title,'');
assert.equal(scope.textContent,'second');
assert.equal(hooks.state.spec,null);
assert.equal(hooks.state.outputDestinationToken,'');
pending.resolve({ok:false,error:'cannot read'});
assert.equal(await loading,false);
assert.ok(frame.hidden && form.hidden && publish.disabled && picker.disabled);
assert.equal(hooks.state.bootstrap,null);
project=null;
assert.equal(await hooks.loadBootstrap(),false);
assert.equal(hooks.state.projectId,'');
assert.equal(frame.hasAttribute('srcdoc'),false);
""", str(ASSETS / 'report-workbench.js'))
