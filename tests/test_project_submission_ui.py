"""前端只按确认过的逐项回执呈现项目提交与托管进度。"""

from tests.test_workspace_runtime_assets import ASSETS, _run_node


def test_project_submission_distinguishes_new_skipped_and_uncertain_receipts():
    _run_node(
        r"""
const box = element('lis-submit-result');
element('lis-profile', {value:'cpu'});
VCS.pill = state => state;
loadAsset(process.argv[1]);
const hooks = window.Project.__test;
const project={project_id:'project-a', name:'Ni'};
const receipt={ok:true,results:[{dir:'private/job',ok:true,message:'42'}],
  submitted:['private/job'],skipped:[]};
const render = reply=>{
  hooks.renderLisSubmitResult(project,reply);
  return box.innerHTML;
};
assert.match(render({...receipt, automation_enabled:true}),/Autopilot is enabled/);
assert.doesNotMatch(render(receipt),/Autopilot is enabled/);
assert.doesNotMatch(render(receipt),/private\/job/);
const skipped={ok:true,results:[],submitted:[],skipped:[{dir:'a',reason:'DONE'}]};
assert.match(render(skipped),/No new jobs/i);
assert.doesNotMatch(render(skipped),/Autopilot is enabled|group was generated and submitted/i);
for(const response of [
  {...receipt, requires_manual_recovery:true, error:'unknown'},
  {...receipt, recovery_details:[{index:0}]},
  {...receipt, submitted:['other']},
  {...receipt, results:[{dir:'private/job',ok:true},{dir:'private/job',ok:true}]},
  {ok:true,results:[],submitted:[],skipped:[]},
  {ok:true,results:'bad', submitted:[]},
  {ok:true,results:[{}]},
  {},
]) {
  const html=render(response);
  assert.match(html,/verify.*scheduler/i,JSON.stringify(response));
  assert.ok(!html.includes('data-lis-fix="retry"'));
  assert.doesNotMatch(html,/Autopilot is enabled|group was generated and submitted/i);
  assert.ok(html.includes('data-lis-next="jobs"'));
}
const ordinaryFailure = {ok:false,results:[{dir:'a',ok:false,message:'preflight'}],
  skipped:[],submitted:[],error:'preflight'};
assert.match(render(ordinaryFailure),/data-lis-fix="retry"/);
assert.match(render(ordinaryFailure),/FAILED/);
VCS.call=async()=>null;
const gate={cores:8,walltime:'02:00:00'};
assert.match(render(await hooks.submitLiSProject('project-a',gate)),/verify.*scheduler/i);
VCS.call=async()=>{throw Error('do not disclose private transport details')};
const lost=render(await hooks.submitLiSProject('project-a',gate));
assert.match(lost,/verify.*scheduler/i);
assert.doesNotMatch(lost,/private transport/);
VCS.call=async()=>({cancelled:true});
assert.strictEqual(await hooks.submitLiSProject('project-a', gate),null);
""",
        str(ASSETS / 'project.js'),
    )
