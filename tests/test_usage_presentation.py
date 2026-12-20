"""Run the usage dashboard against synthetic bridge responses."""
from tests.test_workspace_runtime_assets import ASSETS, _run_node


def test_overview_distinguishes_missing_campaign_data_from_unset_and_exceeded_caps():
    _run_node(
        r"""
const card = new FakeElement();
card.classList.add('ok');
const balance = element('ov-remain', {parentElement: card});
const estimated = element('ov-ch30');
const recorded = element('ov-used30');
const monitor = element('ov-monitor');
const gaps = element('ov-missing');
VCS.t = key => key;
loadAsset(process.argv[1]);
const overview = {ok:true, used_core_hours_30d:7, core_hours_30d:99,
  campaign_estimated_spent:null, budget_cap:null, remaining_core_hours:null};
Usage.renderOverview(overview);
assert.equal(recorded.textContent, '7');
assert.equal(estimated.textContent, '—');
assert.equal(balance.textContent, '—');
assert.equal(monitor.textContent, '—');
assert.ok(!card.classList.contains('ok'));
overview.campaign_estimated_spent = 20;
overview.monitor = {running:0, queued:0};
Usage.renderOverview(overview);
assert.equal(balance.textContent, 'dashboard.data.no_budget');
assert.equal(monitor.textContent, 'dashboard.usage.idle');
Usage.renderOverview({...overview,used_core_hours_30d:0,excluded_count:1,error:'partial'});
assert.equal(monitor.textContent, '—');
assert.equal(recorded.textContent, '—');
assert.equal(gaps.textContent,'dashboard.usage.excluded');
assert.equal(gaps.hidden,false);
Usage.renderOverview({...overview, budget_cap:15, remaining_core_hours:-5});
assert.equal(estimated.textContent, '20');
assert.equal(balance.textContent, '-5');
assert.ok(card.classList.contains('fail') && !card.classList.contains('ok'));
Usage.renderOverview({...overview, budget_cap:20, remaining_core_hours:0});
assert.equal(balance.textContent, '0');
assert.ok(!card.classList.contains('fail'));
Usage.renderOverview({...overview, budget_cap:25, remaining_core_hours:5});
assert.equal(balance.textContent, '5');
assert.ok(card.classList.contains('ok'));
Usage.renderOverview(null);
assert.equal(balance.textContent, '—');
assert.ok(!card.classList.contains('ok') && !card.classList.contains('fail'));
""",
        str(ASSETS / "usage.js"),
    )


def test_details_distinguish_all_unknown_from_empty_and_measured_zero():
    _run_node(
        r"""
const button = element('db-usage-details');
const select = new FakeElement('', {value:'30'});
const status = new FakeElement();
const body = new FakeElement('', {replaceChildren() { this.innerHTML = ''; }});
const controls = {select, '#usage-total':status, tbody:body, button:new FakeElement()};
VCS.modal = ({body}) => {
  body.querySelector = name => controls[name];
  return {el:new FakeElement()};
};
VCS.t = (key, params) => key + JSON.stringify(params);
const base = {ok:true, jobs:[], jobs_counted:0, core_hours:0, unknown:[]};
const pending = deferred();
const replies = {
  30: {...base, unknown:[{name:'missing'}]},
  90: {...base, jobs_counted:1, jobs:[{name:'zero', hours:0, cores:8, core_hours:0}]},
  7: pending.promise,
};
VCS.call = async (method, days) => {
  assert.equal(method, 'usage_stats');
  return replies[days];
};
loadAsset(process.argv[1]);
button.click();
await waitFor(() => body.innerHTML.includes('missing'));
assert.match(status.textContent, /dashboard.usage.missing/);
assert.doesNotMatch(status.textContent, /dashboard.usage.(total|empty)/);
const change = days => { select.value = days; select.dispatchEvent(new Event('change')); };
change('7');
change('90');
await waitFor(() => body.innerHTML.includes('zero'));
pending.resolve(base);
await pending.promise;
await Promise.resolve();
assert.match(status.textContent, /dashboard.usage.total.*"hours":"0"/);
assert.match(body.innerHTML, /<td>0<\/td><td>8<\/td><td>0<\/td>/);
change('7');
await waitFor(() => status.textContent.includes('dashboard.usage.empty'));
assert.equal(body.innerHTML, '');
replies[7] = {...base, error:'partial', status:'degraded', excluded_count:3};
change('7');
await waitFor(() => status.textContent.includes('dashboard.usage.excluded'));
assert.doesNotMatch(status.textContent,/dashboard.usage.(total|empty)/);
""",
        str(ASSETS / "usage.js"),
    )
