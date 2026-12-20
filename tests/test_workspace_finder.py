"""执行产品 JS 的本地页面、项目搜索，只经工作区授权导航。"""
from pathlib import Path

from tests.test_workspace_runtime_assets import _run_node

ASSETS = Path(__file__).parents[1] / "vcstudio" / "gui_web" / "assets"


def test_jump_search_uses_available_routes_and_opaque_project_ids_without_io():
    _run_node(
        r"""
loadAsset(process.argv[1]);
loadAsset(process.argv[2]);
const ws = window.__VCS_WORKSPACE_TEST__;
ws.configure({ projectRows:[
  {id:'project-01',name:'Ni Fe slab',path:'private-root',n_members:3,n_done:2},
  {id:'project-02',name:'Ni Fe slab',path:'another-private-root',n_members:4,n_done:1},
] });
const finder = window.__VCS_FINDER_TEST__;
assert.ok(finder);
const entries = finder.entries();
assert.deepEqual(entries.filter(row => row.kind === 'route').map(row => row.id),
  Object.keys(VCS.workspace.routes));
assert.equal(Object.keys(VCS.workspace.routes).length, 35);
for (const [id, def] of Object.entries(VCS.workspace.routes)) {
  const hash = VCS.workspace.routeHash(id, {projectId:'project-01'});
  const result = VCS.workspace.parseRoute(hash);
  assert.equal(result && result.id, id, 'round trip: ' + id);
}
assert.equal(VCS.workspace.parseRoute('#/jobs?status=attention').query.status,'attention');
assert.equal(VCS.workspace.parseRoute('#/jobs?status=invalid'),null);
assert.equal(finder.match(entries, 'Ｎｉ  SLAB').length, 2, 'NFKC and token matching');
assert.equal(finder.match(entries, 'PRIVATE-root').length, 0);
assert.ok(!JSON.stringify(entries).includes('private-root'));
assert.ok(finder.match(entries,'输入').some(row => row.id === 'prepare-input'));
assert.ok(finder.match(entries,'dos').some(row => row.id.startsWith('analyze-')));
assert.equal(finder.match(entries,'run jobs')[0].id, 'run-jobs');
assert.equal(finder.match(entries, 'no-such-function').length,0);
VCS.canActivatePage = page => page !== 'generate';
assert.ok(!finder.entries().some(row=>row.id==='prepare-input'));
VCS.canActivatePage = page => page !== 'project';
const limited = finder.entries();
assert.ok(!limited.some(row => row.kind === 'project' || row.id === 'analyze-energy'));
assert.ok(limited.some(row => row.id === 'analyze-electronic'));
VCS.canActivatePage = () => true;
const routed = [];
VCS.workspace.navigateRoute = (id, options) => { routed.push([id, options]); return {ok:true}; };
await finder.activate(finder.match(entries,'Ni Fe')[1]);
assert.equal(routed.length,1);
assert.equal(routed[0][0],'project-overview');
assert.equal(routed[0][1].projectId,'project-02');
assert.ok(!routed[0][1].force);
assert.deepEqual(trace.calls, []);
""",
        str(ASSETS / "workspace.js"),
        str(ASSETS / "finder.js"),
    )


def test_finder_scopes_routes_to_registered_projects_and_rechecks_before_dispatch():
    _run_node(
        r"""
loadAsset(process.argv[1]);
loadAsset(process.argv[2]);
const ws = window.__VCS_WORKSPACE_TEST__;
const finder = window.__VCS_FINDER_TEST__;
const projectRows = [{id:'p1', name:'First'}, {id:'p2', name:'Second'}];
const routed = [];
VCS.workspace.navigateRoute = (id, options) => { routed.push([id, options]); return {ok:true}; };
ws.configure({projectRows, projectId:'p1'});
const rows = finder.entries();
const route = id => rows.find(row => row.kind === 'route' && row.id === id);
for (const id of ['project-members', 'analyze-energy', 'publish-report']) {
  await finder.activate(route(id));
  assert.deepStrictEqual(routed.pop(), [id, {source:'workspace-search', projectId:'p1'}]);
}
await finder.activate(route('run-jobs'));
assert.deepStrictEqual(routed.pop(), ['run-jobs', {source:'workspace-search'}]);
ws.configure({projectRows:[projectRows[1], {id:'current', name:'Second'}], projectId:'p1'});
assert.ok(!finder.entries().some(row => row.id === 'publish-report'));
assert.deepStrictEqual(finder.entries().filter(row => row.kind === 'project').map(row => row.id),
  ['p2']);
await finder.activate(rows.find(row => row.kind === 'project' && row.id === 'p1'));
ws.configure({projectRows, projectId:'p2'});
await finder.activate(route('analyze-energy'));
VCS.canActivatePage = page => page !== 'project' && page !== 'jobs';
await finder.activate(rows.find(row => row.kind === 'project' && row.id === 'p2'));
await finder.activate(route('run-jobs'));
assert.deepStrictEqual(routed, []);
assert.deepStrictEqual(trace.calls, []);
""",
        str(ASSETS / "workspace.js"),
        str(ASSETS / "finder.js"),
    )


# Only the static slots used by the finder and VCS.modal need a DOM here.
_FINDER_DIALOG = r"""
global.HTMLElement = global.Node = FakeElement;
const trigger = element('finder-toggle');
const slots = new Map();
let backdrop = false;
FakeElement.prototype.querySelector = function(selector) {
  if (selector.startsWith('[autofocus]')) {
    return slots.get('input') || slots.get('.m-actions').children[0];
  }
  if (!slots.has(selector)) slots.set(selector, new FakeElement(selector));
  return slots.get(selector);
};
FakeElement.prototype.replaceChildren = function(fragment) { this.children = fragment.children; };
FakeElement.prototype.scrollIntoView = function() {};
FakeElement.prototype.closest = function(selector) {
  return selector === '[data-index]' && this.dataset.index != null ? this : null;
};
document.createDocumentFragment = () => new FakeElement();
document.querySelector = selector => {
  if (backdrop && selector.includes('.shell-backdrop:not([hidden])')) return document.body;
  return selector.includes('.modal-mask') ? document.body.children[0] : null;
};
document.body.appendChild = function(mask) {
  mask.parentNode = this;
  this.children.push(mask);
};
document.body.removeChild = function(mask) {
  this.children.splice(this.children.indexOf(mask), 1);
  slots.forEach(node => { node.isConnected = false; });
  slots.clear();
};
function press(target, key, options = {}) {
  const event = new Event('keydown', {key, stopPropagation() {}, ...options});
  target.dispatchEvent(event);
  return !!event.defaultPrevented;
}
function search(text) {
  const input = slots.get('input');
  input.value = text;
  input.dispatchEvent(new Event('input'));
}
loadAsset(process.argv[1]);
VCS.canActivatePage = () => true;
VCS.toast = message => trace.toasts.push(message);
loadAsset(process.argv[2]);
loadAsset(process.argv[3]);
const ws = window.__VCS_WORKSPACE_TEST__;
"""


def _run_finder_dialog(script: str) -> None:
    _run_node(
        _FINDER_DIALOG + script,
        str(ASSETS / "app.js"),
        str(ASSETS / "workspace.js"),
        str(ASSETS / "finder.js"),
    )


def test_finder_keyboard_selection_and_modal_focus():
    _run_finder_dialog(
        r"""
const editor = element('editor');
editor.focus();
assert.ok(press(document, 'k', {ctrlKey:true}));
const input = slots.get('input');
const list = slots.get('#finder-list');
assert.strictEqual(document.activeElement, input);
assert.strictEqual(input.getAttribute('aria-activedescendant'), list.children[0].id);
assert.ok(press(input, 'ArrowUp'));
assert.strictEqual(list.children.at(-1).getAttribute('aria-selected'), 'true');
assert.strictEqual(list.children[0].getAttribute('aria-selected'), 'false');
assert.ok(press(input, 'ArrowDown'));
press(input, 'Enter', {repeat:true});
for (const flags of [{isComposing:true}, {shiftKey:true}, {altKey:true},
                     {ctrlKey:true}, {metaKey:true}, {defaultPrevented:true}]) {
  press(input, 'ArrowDown', flags);
  press(input, 'Enter', flags);
  assert.strictEqual(input.getAttribute('aria-activedescendant'), list.children[0].id);
  assert.strictEqual(document.activeElement, input);
}
search('no-such-function');
assert.ok(!input.hasAttribute('aria-activedescendant'));
press(input, 'Enter');
assert.strictEqual(document.activeElement, input);
assert.ok(press(document, 'Escape'));
assert.strictEqual(document.activeElement, editor);
for (const flags of [{isComposing:true}, {defaultPrevented:true}, {repeat:true}, {shiftKey:true}]) {
  press(document, 'k', {ctrlKey:true, ...flags});
  assert.strictEqual(document.activeElement, editor);
}
backdrop = true;
press(document, 'k', {metaKey:true});
assert.strictEqual(document.activeElement, editor);
"""
    )


def test_finder_refreshes_stale_choices_without_changing_focus_or_switching_projects():
    _run_finder_dialog(
        r"""
const routed = [];
VCS.workspace.navigateRoute = async (id, options) => { routed.push([id, options]); };
const projects = [{id:'first', name:'Ni slab'}, {id:'second', name:'Ni slab'}];
ws.configure({projectRows:projects});
trigger.focus();
trigger.click();
const input = slots.get('input');
const list = slots.get('#finder-list');
search('dos');
VCS.canActivatePage = page => page !== 'wavefunction';
press(input, 'Enter');
assert.deepStrictEqual(routed, []);
assert.strictEqual(document.activeElement, input);
assert.ok(!input.hasAttribute('aria-activedescendant'));
search('Ni slab');
assert.strictEqual(list.children.length, 2);
const removed = list.children[0];
ws.configure({projectRows:[projects[1]]});
list.dispatchEvent(new Event('click', {target:removed}));
assert.deepStrictEqual(routed, []);
assert.strictEqual(list.children.length, 1);
assert.strictEqual(document.activeElement, input);
list.dispatchEvent(new Event('click', {target:removed}));
assert.deepStrictEqual(routed, [], 'an old option no longer owns its index');
press(input, 'Enter');
assert.deepStrictEqual(routed, [
  ['project-overview', {projectId:'second', source:'workspace-search'}],
]);
assert.strictEqual(document.activeElement, trigger);
"""
    )


def test_finder_ignores_detached_events_and_previous_navigation_failure_after_reopen():
    _run_finder_dialog(
        r"""
const pending = deferred();
const routed = [];
VCS.workspace.navigateRoute = id => { routed.push(id); return pending.promise; };
trigger.focus();
trigger.click();
const first = slots.get('input');
search('run jobs');
press(first, 'Enter');
assert.strictEqual(document.activeElement, trigger);
press(first, 'Enter');
assert.deepStrictEqual(routed, ['run-jobs']);
assert.ok(press(document, 'K', {metaKey:true}));
const second = slots.get('input');
assert.notStrictEqual(second, first);
search('input');
press(first, 'Enter');
assert.deepStrictEqual(routed, ['run-jobs']);
pending.reject(new Error('earlier navigation'));
await new Promise(resolve => setImmediate(resolve));
assert.deepStrictEqual(trace.toasts, []);
assert.strictEqual(document.activeElement, second);
VCS.workspace.navigateRoute = async () => { throw new Error('latest navigation'); };
press(second, 'Enter');
await waitFor(() => trace.toasts.length === 1);
assert.strictEqual(document.activeElement, trigger);
"""
    )


def test_cancelled_finder_project_switch_preserves_editor_focus_and_dirty_state():
    _run_finder_dialog(
        r"""
const editor = element('editor');
editor.focus();
ws.configure({projectId:'first', route:VCS.workspace.parseRoute('#/home'),
  projectRows:[{id:'first', name:'A'}, {id:'second', name:'Target project'}]});
VCS.unsaved.mark('editor');
press(document, 'k', {ctrlKey:true});
search('Target project');
press(slots.get('input'), 'Enter');
await waitFor(() => slots.has('.m-actions') && !slots.has('input'), 'missing unsaved prompt');
assert.strictEqual(document.activeElement, slots.get('.m-actions').children[0]);
press(document, 'Escape');
await new Promise(resolve => setImmediate(resolve));
assert.strictEqual(document.activeElement, editor);
assert.strictEqual(VCS.workspace.state.project_id, 'first');
assert.deepStrictEqual(VCS.unsaved.scopes(), ['editor']);
assert.deepStrictEqual(trace.history, []);
assert.deepStrictEqual(trace.toasts, []);
"""
    )
