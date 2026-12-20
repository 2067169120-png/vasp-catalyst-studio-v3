"""Exercise real asynchronous ledger transitions and confirmations without any real jobs."""
from tests.test_workspace_runtime_assets import ASSETS, _run_node

JOBS = str(ASSETS / "jobs.js")
SETUP = r"""
document.querySelector = selector => selector.startsWith('#') ? elements.get(selector.slice(1)) : null;
VCS.elementBadge = () => '';
VCS.pill = value => String(value);
const banner = element('jobs-ledger-state');
const table = element('jobs-card');
const remove = element('jb-remove');
const submit = element('jb-submit');
const clean = element('jb-clean');
const stats = element('jobs-stats');
const rows = [
  {dir:'/a', id:'a', name:'Alpha', state:'DONE', project_id:'project-a', project:'Pt'},
  {dir:'/b', id:'b', name:'Beta', state:'CREATED', project_id:'project-b', project:'Ni'},
];
let data = {jobs:rows,stale:['/old']};
const writes = [];
let receipt;
VCS.call = async (method,...args) => {
  if(method==='list_jobs') return data;
  if(method==='list_profiles') return {profiles:[]};
  writes.push([method,...args]);
  return receipt;
};
loadAsset(process.argv[1]);
const hooks = Jobs.__test;
const state = hooks.State;
await Jobs.reload();
"""


def test_partial_rows_replace_cache_and_stale_rows_are_read_only():
    _run_node(SETUP + r"""
state.selected.add('/a');
data={jobs:[rows[1]],stale:['/old'],status:'degraded',excluded_count:2,error:'excluded'};
await Jobs.reload();
assert.equal(state.ledgerStatus,'degraded');
assert.match(table.innerHTML,/Beta/);
assert.doesNotMatch(table.innerHTML,/Alpha/);
assert.equal(state.selected.size,0);
assert.equal(banner.hidden,false);
assert.match(banner.textContent,/2/);
state.selected.add('/b');
data={jobs:[],stale:[],error:'offline',status:'unavailable'};
await Jobs.reload();
assert.equal(state.ledgerStatus,'stale');
assert.match(table.innerHTML,/Beta/);
assert.ok(submit.disabled && clean.disabled && remove.disabled);
await hooks.doClean();
await hooks.doRemove();
assert.deepEqual(writes,[]);
assert.equal(await Jobs.selectCreatedProject('project-b'),0);
data={jobs:[],stale:[],status:'degraded',excluded_count:2,error:'excluded'};
await Jobs.reload();
assert.equal(state.ledgerStatus,'degraded');
assert.doesNotMatch(table.innerHTML,/No managed jobs|No registered jobs/i);
assert.doesNotMatch(stats.innerHTML,/^0 jobs/);
data={jobs:rows,stale:[],status:'ready'};
await Jobs.reload();
assert.equal(state.ledgerStatus,'ready');
assert.equal(banner.hidden,true);
assert.ok(!remove.disabled && !submit.disabled);
assert.equal(clean.disabled,true);
""", JOBS)


def test_cleanup_submits_only_the_reviewed_directories_and_checks_the_receipt():
    _run_node(SETUP + r"""
let prompt;
VCS.confirm = async message => {
  prompt=message;
  data={jobs:rows,stale:['/new']};
  await Jobs.reload();
  return true;
};
receipt={ok:true,removed:0,skipped:1};
await hooks.doClean();
assert.match(prompt,/\/old/);
assert.deepEqual(writes,[['clean_stale_jobs',['/old']]]);
assert.match(trace.logs.at(-1),/skip|kept/i);
receipt={ok:true,removed:3,skipped:0};
await hooks.doClean();
assert.equal(state.operationHistory[0].status,'failed');
state.selected=new Set(['/a','/b']);
VCS.confirm=async message=>{prompt=message;return true;};
receipt={ok:false,removed:0};
await hooks.doRemove();
assert.match(prompt,/Alpha/);
assert.match(prompt,/Beta/);
assert.equal(state.operationHistory[0].status,'failed');
assert.doesNotMatch(trace.logs.at(-1),/^Removed /);
""", JOBS)


def test_refresh_drops_selection_when_a_directory_is_rebound_to_another_job():
    _run_node(SETUP + r"""
state.selected.add('/a');
data={jobs:[{...rows[0],id:'different'}],stale:[]};
await Jobs.reload();
assert.equal(state.selected.size,0);
assert.ok(trace.events.some(e=>e.type==='vcs:job-context' && e.detail.clear));
""", JOBS)


def test_renewed_attempt_cannot_inherit_confirmation_or_host_trust():
    _run_node(SETUP + r"""
const profile=element('jobs-profile',{value:'test'});
state.profiles.test={name:'test',auth:'key'};
state.rows=[{...rows[0],state:'UNCONVERGED',cluster:'test',job_id:'6',attempt_id:'first'}];
state.selected=new Set(['/a']);
VCS.confirm=async ()=>true;
VCS.confirmHostKey=async ()=>{
    state.rows[0].attempt_id='later';
    return {fingerprint:'test'};
};
receipt={needs_trust:true};
await hooks.doContinue();
assert.equal(writes.length,1);
assert.equal(writes[0][0],'continue_jobs');
assert.equal(writes[0][4],false);
assert.equal(state.operationHistory[0].status,'failed');
assert.match(state.operationHistory[0].error,/changed/i);
VCS.confirm=async ()=>{profile.value='other';return true;};
await hooks.doContinue();
assert.equal(writes.length,1);
assert.equal(state.operationHistory[0].status,'failed');
VCS.confirm=async ()=>{state.ledgerStatus='stale';return true;};
await hooks.doRemove();
assert.equal(writes.length,1);
assert.equal(state.operationHistory[0].status,'failed');
""", JOBS)
