"""Executable Node regressions for the Jobs page state machine.

The production asset remains a classic browser script.  A deliberately tiny fake DOM is enough to
exercise its bridge/state transitions without adding a Node package manager or a second UI stack.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest


ASSETS = Path(__file__).resolve().parents[1] / "vcstudio" / "gui_web" / "assets"
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is required for executable asset tests")
def test_jobs_last_good_selection_tray_and_operation_mutex_are_executable(tmp_path):
    harness = tmp_path / "jobs-runtime-test.js"
    harness.write_text(
        r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function fakeElement(id = '') {
  return {
    id, hidden: false, disabled: false, value: '', innerHTML: '', textContent: '',
    className: '', options: [], children: [], attributes: Object.create(null),
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) { return this.attributes[name] || null; },
    removeAttribute(name) { delete this.attributes[name]; },
    appendChild(child) { this.children.push(child); this.options.push(child); return child; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    addEventListener() {}, focus() {},
  };
}

const elements = Object.create(null);
function install(id, value = {}) {
  elements[id] = Object.assign(fakeElement(id), value);
  return elements[id];
}
const document = {
  readyState: 'loading', body: fakeElement('body'),
  querySelector(selector) { return selector.startsWith('#') ? (elements[selector.slice(1)] || null) : null; },
  querySelectorAll() { return []; },
  createElement(tag) { return fakeElement(tag); },
  createTextNode(value) { return { textContent: String(value) }; },
  addEventListener() {}, dispatchEvent() {},
};
const window = { __VCS_TEST__: true, getComputedStyle: () => ({ display: 'block', visibility: 'visible' }) };
const logs = []; const toasts = [];
let jobResponses = [];
const VCS = {
  i18n: { lang: 'en' }, workspace: { state: { project_id: '' } },
  call: async name => name === 'list_profiles' ? { profiles: [] } : jobResponses.shift(),
  t: (_key, params, fallback) => String(fallback || '').replace(/\{([A-Za-z0-9_]+)\}/g,
    (match, name) => Object.prototype.hasOwnProperty.call(params || {}, name) ? String(params[name]) : match),
  esc: value => String(value == null ? '' : value),
  pill: state => `<span>${String(state)}</span>`, elementBadge: () => '',
  log: (...args) => logs.push(args), toast: (...args) => toasts.push(args),
  operations: { records: [], publish(record) { this.records.push(Object.assign({}, record)); } },
};
Object.assign(globalThis, {
  document, window, VCS, localStorage: { getItem: () => null, setItem() {} },
  CustomEvent: class CustomEvent { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  Event: class Event { constructor(type) { this.type = type; } },
  setInterval: () => 1, clearInterval() {},
});
vm.runInThisContext(fs.readFileSync(process.env.JOBS_SOURCE, 'utf8'), { filename: process.env.JOBS_SOURCE });
const hooks = window.Jobs.__test;
assert.ok(hooks, 'test seam was not exposed');

(async () => {
  // A successful load followed by a backend error keeps the authoritative last-good rows.
  jobResponses = [{ jobs: [{ dir: '/a', name: 'A', state: 'DONE' }], stale: ['/old'] }];
  hooks.State.reloadGeneration = 1;
  await hooks.performReload(1);
  assert.equal(hooks.State.ledgerStatus, 'ready');
  assert.deepEqual(hooks.State.rows.map(row => row.dir), ['/a']);
  jobResponses = [{ error: 'disk temporarily unavailable', jobs: [], stale: [] }];
  hooks.State.reloadGeneration = 2;
  await hooks.performReload(2);
  assert.equal(hooks.State.ledgerStatus, 'stale');
  assert.deepEqual(hooks.State.rows.map(row => row.dir), ['/a']);
  assert.equal(hooks.State.stale[0], '/old');
  jobResponses = [Promise.reject(Error('transport'))];
  await hooks.performReload(2);
  assert.equal(hooks.State.ledgerStatus, 'stale');
  assert.deepEqual(hooks.State.rows.map(row => row.dir), ['/a']);
  jobResponses = [{ok:false, jobs:[], stale:[]}];
  await hooks.performReload(2);
  assert.equal(hooks.State.ledgerStatus, 'stale');
  assert.deepEqual(hooks.State.rows.map(row => row.dir), ['/a']);

  hooks.State.rows = []; hooks.State.stale = []; hooks.State.lastLoadedAt = '';
  jobResponses = [{ error: 'first load failed' }]; hooks.State.reloadGeneration = 3;
  await hooks.performReload(3);
  assert.equal(hooks.State.ledgerStatus, 'unavailable');

  // The Selection Tray enumerates the complete selection and calls out filter-hidden targets.
  hooks.State.ledgerStatus = 'ready';
  install('jobs-selection-tray'); install('jobs-selection-list');
  install('jobs-selection-summary'); install('jobs-selection-review');
  install('jf-cluster', { value: 'c1' }); install('jf-status', { value: '' });
  install('jf-sort', { value: 'time' });
  hooks.State.rows = [
    { dir: '/a', name: 'A', state: 'CREATED', cluster: 'c1', project: 'P' },
    { dir: '/b', name: 'B', state: 'DONE', cluster: 'c2', project: 'P' },
  ];
  hooks.State.selected = new Set(['/a', '/b']);
  hooks.renderSelectionTray();
  assert.match(elements['jobs-selection-summary'].textContent, /2 selected; 1 hidden/);
  assert.match(elements['jobs-selection-list'].innerHTML, />A</);
  assert.match(elements['jobs-selection-list'].innerHTML, />B</);
  const targets = hooks.operationTargetText(['/a', '/b']);
  assert.match(targets, /1\. A \| Project: P \| Status: CREATED \| Cluster: c1/);
  assert.match(targets, /2\. B \| Project: P \| Status: DONE \| Cluster: c2/);
  const search = install('jf-search', {value:'ALPHA 047'});
  Object.assign(hooks.State.rows[0], {name:'Alpha Fe', job_id:'0472', task:'static', engine:'vasp'});
  assert.deepEqual(hooks.visibleRows().map(r => r.dir), ['/a']);
  search.value = 'p VASP static';
  assert.deepEqual(hooks.visibleRows().map(r => r.dir), ['/a']);
  assert.equal(hooks.groupIsOpen('p:id:P'), true, 'search initially reveals results');
  hooks.toggleGroup('p:id:P');
  assert.equal(hooks.groupIsOpen('p:id:P'), false, 'allow collapsing results');
  search.value = 'A static';
  assert.equal(hooks.groupIsOpen('p:id:P'), true, 'new terms reveal matches again');
  search.value = '';
  assert.equal(hooks.groupIsOpen('p:id:P'), false, 'clearing search restores previous state');
  search.value = '/a';
  assert.equal(hooks.visibleRows().length, 0, 'search does not inspect private paths');
  hooks.renderSelectionTray();
  assert.match(elements['jobs-selection-summary'].textContent, /2 selected; 2 hidden/);
  assert.equal(hooks.State.selected.size, 2);
  search.value = 'B';
  assert.equal(hooks.visibleRows().length, 0, 'cluster/status constraints remain in force');
  search.value = '';
  hooks.State.rows[0].name = 'A';

  // Project runs use opaque IDs even for same-named projects. Text/status
  // filters may hide a selection inside a project, never extend its scope.
  install('jobs-stats'); install('jobs-project-scope'); install('jobs-project-label');
  hooks.State.rows[0].project_id = 'project-a';
  hooks.State.rows[1].project_id = 'project-b';
  hooks.State.rows.push({dir:'/other', name:'A', state:'DONE', project:'P', cluster:'c1'});
  elements['jf-cluster'].value = '';
  hooks.setJobScope('project-a');
  assert.deepEqual(hooks.visibleRows().map(row => row.dir), ['/a']);
  assert.deepEqual(hooks.selectedDirs(), ['/a']);
  assert.equal(hooks.groupIsOpen('p:id:project-a'), true);
  assert.match(elements['jobs-stats'].innerHTML, /^1 jobs/);
  assert.equal(elements['jobs-project-scope'].hidden, false);
  hooks.State.selected.add('/b');
  search.value = 'absent';
  assert.deepEqual(hooks.visibleRows(), []);
  assert.deepEqual(hooks.selectedDirs(), ['/a']);
  search.value = '';
  hooks.setJobScope('');
  assert.deepEqual(hooks.visibleRows(), []);
  assert.deepEqual(hooks.selectedDirs(), []);
  assert.equal(await window.Jobs.selectCreatedProject(''), 0);
  hooks.setJobScope(null);
  assert.equal(hooks.visibleRows().length, 3);
  assert.equal(elements['jobs-project-scope'].hidden, true);
  hooks.State.rows.pop();
  hooks.State.rows[0].memberships = [
    {project:'P', project_id:'project-a', role:'molecule'},
    {project:'Target', project_id:'project-b', role:'gas'},
  ];
  hooks.setJobScope('project-b');
  assert.equal(hooks.visibleRows().length, 2);
  const ref = hooks.visibleRows().find(row=>row.dir==='/a');
  assert.equal(ref.project_id,'project-b');
  assert.equal(ref.role, 'gas');
  assert.equal(hooks.State.rows[0].project_id, 'project-a', 'ledger owner is unchanged');
  hooks.setJobScope(null);
  assert.equal(hooks.visibleRows().length,2,'global ledger never double counts shared refs');
  delete hooks.State.rows[0].memberships;
  hooks.State.selected = new Set(['/a', '/b']);
  elements['jf-cluster'].value = 'c1';

  // The mutex is acquired before the async confirmation/work callback can settle.
  install('jobs-operation-queue'); install('jobs-operation-active'); install('jobs-operation-history');
  ['jb-submit', 'jb-fetch', 'jb-continue', 'jb-cancelchecked', 'jb-remove',
    'jb-tray-submit', 'jb-tray-fetch', 'jb-tray-continue', 'jb-tray-cancel', 'jb-tray-remove']
    .forEach(id => install(id));
  let release; const gate = new Promise(resolve => { release = resolve; }); let workCalls = 0;
  const first = hooks.withExclusiveOperation('submit', 'Submit', ['/a'], 'c1', async () => {
    workCalls += 1; await gate; return { status: 'succeeded', value: { ok: true } };
  });
  await Promise.resolve();
  assert.equal(elements['jb-submit'].disabled, true);
  const duplicate = await hooks.withExclusiveOperation('submit', 'Submit', ['/a'], 'c1', async () => {
    workCalls += 1; return { status: 'succeeded' };
  });
  assert.equal(duplicate, null); assert.equal(workCalls, 1);
  release(); await first;
  assert.equal(hooks.State.activeOperation, null);
  assert.equal(hooks.State.operationHistory[0].status, 'succeeded');
  assert.equal(elements['jb-submit'].disabled, false);
  assert.deepEqual(VCS.operations.records.map(record => record.status), ['confirming', 'succeeded']);

  // Programmatic selection expands the same canonical key used by table grouping.
  hooks.State.selected = new Set(['/other']); hooks.State.expanded = new Set();
  search.value = 'old-filter';
  jobResponses = [{ jobs: [{ dir: '/created', name: 'C', state: 'CREATED', cluster: '',
    project: 'P', project_id: 'project-alpha' }, {dir:'/other',name:'D',state:'CREATED',
    cluster:'',project_id:'project-beta'}], stale: [] }];
  await window.Jobs.selectCreatedProject('project-alpha');
  assert.equal(hooks.State.expanded.has('p:id:project-alpha'), true);
  assert.deepEqual([...hooks.State.selected], ['/created']);
  assert.equal(search.value, '');
  assert.equal(hooks.batchOutcome({results:[['/a',true,'ok']]},1).status,'succeeded');
  assert.equal(hooks.batchOutcome({ok:false,results:[]},1).status,'failed');
  assert.equal(hooks.batchOutcome({results:[['/a',true,'ok']]},2).status,'failed');
  assert.equal(hooks.batchOutcome({ok:true,cancelled:['1'],failed:[{job_id:'2'}]},2).status,'failed');
  const unclear = hooks.batchOutcome({requires_manual_recovery:true, recovery_count:1,
    busy:true, recovery_details:[{index:1,scheduler_job_id:'123'}],
    results:[['/a',true,'ok'],['/b',false,'unconfirmed']]},2);
  assert.equal(unclear.status,'failed');
  assert.match(unclear.error,/manual|verify|review/i);
  hooks.State.rows = [{id:'duplicate',dir:'/a'},{id:'duplicate',dir:'/b'}];
  assert.equal(await window.Jobs.selectById('duplicate'), false);
  assert.deepEqual([...hooks.State.selected], ['/created']);

  // A cancellation receipt contains an array, even when no job was cancelled.
  // It is distinct from the boolean cancellation of a password or trust dialog.
  install('jobs-profile',{value:'c1'});
  const active = { dir:'/a', name:'Ni', state:'RUNNING', cluster:'c1', job_id:'101',
    attempt_id:'a'.repeat(64), project:'Pt', project_id:'project-aaaaaaaa' };
  const other = { ...active, dir:'/b', name:'Cu', job_id:'202', attempt_id:'b'.repeat(64),
    project_id:'project-bbbbbbbb' };
  const setup = (rows=[{...active}, {...other}])=>{
    hooks.State.ledgerStatus='ready';
    hooks.State.profiles={c1:{name:'c1',auth:'key'}};
    hooks.State.rows=rows;
    hooks.State.selected=new Set(rows.map(row=>row.dir));
    elements['jobs-profile'].value='c1';
  };
  let answer, confirmation='', refreshes=0;
  const calls=[];
  VCS.call=async (name,...args)=>{
    if(name==='list_profiles')return {profiles:[{name:'c1'}]};
    if(name==='list_jobs'){refreshes++;return {jobs:[],stale:[]};}
    assert.equal(name,'jobs_cancel_batch');
    calls.push(args);
    return answer;
  };
  VCS.confirm=async message=>{
    confirmation=message;
    // Simulate a live refresh in the middle of confirmation.
    hooks.State.rows[1]={...other,job_id:'303',attempt_id:'c'.repeat(64)};
    return true;
  };
  setup();
  answer={ok:true,cancelled:['101','202'],failed:[]};
  await hooks.batchCancel();
  assert.equal(hooks.State.operationHistory[0].status,'succeeded');
  assert.equal(refreshes,1);
  assert.match(confirmation,/101/); assert.match(confirmation,/202/);
  assert.ok(!confirmation.includes(active.attempt_id));
  assert.deepEqual(calls[0][0], [active,other].map(({dir,job_id,attempt_id})=>({dir,job_id,attempt_id})));
  assert.ok(!JSON.stringify(VCS.operations.records).includes(active.attempt_id));
  for (const receipt of [
    {ok:true,cancelled:['101','101'],failed:[]},
    {ok:true,cancelled:['101','303'],failed:[]},
    {ok:true,cancelled:['101'],failed:[{job_id:'202',reason:'unknown'}]},
    {ok:false,cancelled:[],failed:[],requires_manual_recovery:true,recovery_count:2},
  ]) {
    setup();
    answer=receipt;
    await hooks.batchCancel();
    assert.equal(hooks.State.operationHistory[0].status,'failed',JSON.stringify(receipt));
  }
  assert.equal(refreshes,5);
  assert.match(hooks.State.operationHistory[0].error,/verify 2/i);
  for (const override of [{state:'DONE'},{state:'FAILED'},{state:'UPLOADED'},
                          {job_id:''},{attempt_id:''},{attempt_id:'invalid'}]) {
    setup([{...active,...override},other]);
    await hooks.batchCancel();
  }
  setup();
  hooks.State.ledgerStatus='stale';
  await hooks.batchCancel();
  assert.equal(calls.length,5,'stale, terminal, or incomplete selections cannot cancel');
  setup();
  VCS.confirm=async ()=>false;
  await hooks.batchCancel();
  assert.equal(calls.length,5);
  assert.equal(hooks.State.operationHistory[0].status,'cancelled');
  process.stdout.write('ok\n');
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
        encoding="utf-8",
    )
    env = dict(os.environ, JOBS_SOURCE=str(ASSETS / "jobs.js"))
    result = subprocess.run(
        [NODE, str(harness)], cwd=ASSETS, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "ok"
