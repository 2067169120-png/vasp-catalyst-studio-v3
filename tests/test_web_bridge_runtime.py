"""用真实 app.js 与可计数的 JS bridge 验证目录缓存和界面语言并发。"""
from pathlib import Path

from tests.test_workspace_runtime_assets import _run_node

ASSETS = Path(__file__).parents[1] / "vcstudio" / "gui_web" / "assets"


def test_read_only_catalog_coalesces_but_actions_and_mutable_reads_do_not():
    _run_node(
        r"""
loadAsset(process.argv[1]);
VCS.ready = Promise.resolve();
let catalogs = 0, actions = 0, ledgers = 0, failures = 0;
window.pywebview = {api: {
  task_catalog: async (mode, key, engine) => {
    catalogs++;
    return {ok:true, tasks:[{mode,key,engine}]};
  },
  submit_jobs: async () => ({id:++actions}),
  list_jobs: async () => ({version:++ledgers}),
  engine_list: async () => {
    failures++;
    if (failures === 1) throw Error('catalog unavailable');
    return {ok:true};
  },
}};
const results = await Promise.all(Array.from({length:12},
  () => VCS.call('task_catalog', 'vasp', 'static', 'vasp')));
assert.equal(catalogs, 1);
results[0].tasks[0].key = 'mutated';
assert.equal(results[1].tasks[0].key, 'static', 'responses are not shared mutable objects');
await VCS.call('task_catalog','vasp','relax','vasp');
await VCS.call('task_catalog','vasp','static','gaussian');
assert.equal(catalogs, 3);
await Promise.all([VCS.call('submit_jobs'),VCS.call('submit_jobs')]);
await Promise.all([VCS.call('list_jobs'),VCS.call('list_jobs')]);
assert.equal(actions,2);
assert.equal(ledgers,2);
await assert.rejects(VCS.call('engine_list'), /unavailable/);
assert.ok((await VCS.call('engine_list')).ok);
assert.equal(failures,2);
""", str(ASSETS / "app.js"),
    )


def test_language_switch_rejects_late_responses_and_keeps_user_dollar_sequences():
    _run_node(
        r"""
loadAsset(process.argv[1]);
const first = deferred();
window.VCS.call = async (_method, lang) => lang === 'en' ? first.promise :
  {ok:true, lang:'zh', dict:{}, source:{}};
const applied = [];
window.VCS.applyI18n = () => applied.push(window.VCS.i18n.lang);
const pending = window.VCS.loadLang('en');
await window.VCS.loadLang('zh');
first.resolve({ok:true, lang:'en',dict:{},source:{}});
await pending;
assert.deepEqual(applied,['zh']);
assert.equal(window.VCS.i18n.lang,'zh');
assert.equal(window.VCS.t('test',{value:'$& $1 $$'},'X {value} {value}'),'X $& $1 $$ $& $1 $$');
""", str(ASSETS / "app.js"),
    )


def test_usage_view_retains_zeros_partial_data_and_only_renders_display_fields():
    _run_node(
        r"""
const fields = ['ov-ch30','ov-used30','ov-remain','ov-jobs30','ov-monitor','ov-missing'];
fields.forEach(id=>element(id));
VCS.esc = value => String(value).replaceAll('&','&amp;').replaceAll('<','&lt;');
loadAsset(process.argv[1]);
Usage.renderOverview({ok:true,jobs_30d:null,used_core_hours_30d:0,campaign_estimated_spent:3.2,
  remaining_core_hours:0,budget_cap:3.2,usage_unknown_n:2,monitor:{}});
assert.equal(elements.get('ov-jobs30').textContent,'—');
assert.equal(elements.get('ov-used30').textContent,'0');
assert.equal(elements.get('ov-remain').textContent,'0');
assert.equal(elements.get('ov-ch30').textContent,'3.2');
assert.ok(elements.get('ov-missing').textContent.includes('2'));
const result={jobs:[{name:'<job>',dir:'private-source',hours:2,cores:32,core_hours:64}],
  unknown:[{name:'bad',reason:'bad record',dir:'secret-folder'}]};
const view=Usage.__test.usageRows(result,2);
assert.ok(view.includes('&lt;job>'));
assert.ok(!view.includes('private-source') && !view.includes('secret-folder'));
assert.ok(view.includes('bad'));
assert.ok(!Usage.__test.usageRows(result,1).includes('bad'));
Usage.renderOverview(null);
assert.equal(elements.get('ov-ch30').textContent,'—');
""", str(ASSETS / 'usage.js'),
    )


def test_closed_assistant_and_figures_do_not_touch_sessions_or_read_project_lists():
    _run_node(
        r"""
const calls = [];
element('ai-chat-session');
const selected = element('fig-project');
VCS.workspace = {state:{project_id:'project-b'}};
VCS.call = async method => {
  calls.push(method);
  if (method === 'proj_list') return {ok:true, projects:[
    {project_id:'project-a', name:'Pt'}, {project_id:'project-b', name:'Pt'},
  ]};
  if (method === 'ai_chat_sessions') return {ok:true, sessions:[]};
  if (method === 'ai_chat_new') return {ok:true, session:{id:'local-1'}};
  return {ok:true};
};
loadAsset(process.argv[1]);
loadAsset(process.argv[2]);
document.dispatchEvent(new Event('DOMContentLoaded'));
document.dispatchEvent(new CustomEvent('vcs:language'));
document.dispatchEvent(new CustomEvent('vcs:page', {detail:{page:'dashboard'}}));
await Promise.resolve();
assert.deepEqual(calls, []);
document.dispatchEvent(new CustomEvent('vcs:page', {detail:{page:'ai',overlay:true}}));
document.dispatchEvent(new CustomEvent('vcs:page', {detail:{page:'ai',overlay:true}}));
await waitFor(() => calls.includes('ai_chat_history'));
assert.equal(calls.filter(method=>method==='ai_chat_new').length, 1);
assert.equal(calls.filter(method=>method==='ai_chat_sessions').length, 1);
assert.equal(calls.filter(method=>method==='proj_list').length, 2);
document.dispatchEvent(new CustomEvent('vcs:page', {detail:{page:'figures'}}));
await waitFor(() => selected.value==='project-b','figure source must follow current project');
assert.equal(calls.filter(method=>method==='proj_list').length, 3);
assert.notEqual(selected.children[0].textContent, selected.children[1].textContent);
""", str(ASSETS / 'ai.js'), str(ASSETS / 'figures.js'),
    )


def test_late_chat_history_cannot_cross_two_local_conversations():
    _run_node(
        r"""
const select = element('ai-chat-session');
const earlier = deferred();
const latest = deferred();
VCS.call = async (method, id) => {
  if (method === 'ai_chat_sessions') return {ok:true, sessions:[{id:'session-a'}, {id:'session-b'}]};
  if (method === 'ai_chat_history') return id === 'session-a' ? earlier.promise : latest.promise;
  return {ok:true};
};
loadAsset(process.argv[1]);
document.dispatchEvent(new CustomEvent('vcs:page', {detail:{page:'ai',overlay:true}}));
await waitFor(() => select.value === 'session-a');
const state = window.AIAssistant.__test.State;
select.value = 'session-b';
select.dispatchEvent(new Event('change'));
latest.resolve({ok:true, messages:[{content:'B'}], attachments:[{id:'b'}]});
await waitFor(() => state.chatSession === 'session-b');
earlier.resolve({ok:true, messages:[{content:'A'}], attachments:[{id:'a'}]});
await new Promise(resolve => setImmediate(resolve));
assert.equal(state.chatSession, 'session-b');
assert.deepEqual(state.chatAttachments, [{id:'b'}]);
assert.deepEqual(state.chatMessages, [{content:'B'}]);
""", str(ASSETS / 'ai.js'),
    )
