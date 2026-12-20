"""Quick preparation is local. Only a matching, registered batch can be preselected."""
from pathlib import Path

from tests.test_result_import import _make_quartet
from tests.test_workspace_runtime_assets import ASSETS, _run_node
from vcstudio.cluster import ledger
from vcstudio.gui_web.api import Api
from vcstudio.shared import manifest


def test_prepared_jobs_are_registered_once_with_an_identity_per_job(tmp_path, monkeypatch):
    source = tmp_path / "input"
    _make_quartet(source / "a")
    _make_quartet(source / "b")
    api = Api()
    writes = []
    save = ledger._save_payload

    def write(path, value):
        writes.append(list(value["job_dirs"]))
        save(path, value)

    monkeypatch.setattr(ledger, "_save_payload", write)
    out = api.quick_submit_build([str(source)], str(tmp_path / "out"))
    assert out["ok"] and len(out["jobs"]) == 2, out
    assert writes == [ledger.list_dirs()]
    assert len({row["id"] for row in out["jobs"]}) == 2
    assert all(row["registered"] for row in out["jobs"])
    assert {row["dir"]: row["id"] for row in out["jobs"]} == {
        row["dir"]: row["id"] for row in api.list_jobs()["jobs"]}


def test_unregistered_directories_are_retained_and_never_claimed_as_registered(tmp_path):
    source = _make_quartet(tmp_path / "input")
    ledger.default_ledger_path().write_bytes(b"{")
    result = Api().quick_submit_build([str(source)], str(tmp_path / "managed"))
    job, = result["jobs"]
    assert not result["ok"] and result["error"] and result["registration_failed"]
    assert not job["registered"]
    assert Path(job["dir"]).is_dir() and manifest.load_manifest(job["dir"])["state"] == "CREATED"
    assert ledger.default_ledger_path().read_bytes() == b"{"


def test_quick_batch_double_click_and_prior_selection_never_expand_submission_scope():
    _run_node(r"""
document.querySelector = selector => selector.startsWith('#') ? elements.get(selector.slice(1)) : null;
element('qs-out',{value:'/output'});
const button = element('qs-build');
const next = element('qs-next',{hidden:true,scrollIntoView(){}});
const submit = element('qs-go-submit');
const note = element('qs-next-note');
element('qs-next-title');
const builds = [];
const current = {dir:'/new',id:'new-id',state:'CREATED',name:'new',engine:'vasp'};
const old = {dir:'/old',id:'old-id',state:'CREATED'};
let jobs=[old,current];
VCS.call=async (method,...args)=>{
  if(method==='list_jobs')return {jobs, stale:[]};
  if(method==='list_profiles')return {profiles:[]};
  if(method==='quick_submit_scan')return {ok:true, items:[{can_build:true}]};
  assert.equal(method,'quick_submit_build');
  const wait=deferred();builds.push(wait);return wait.promise;
};
loadAsset(process.argv[1]);
const {State, QS, qsBuild, qsScan, renderQsNext} = Jobs.__test;
QS.files=['/input'];
State.rows=[old];State.selected.add(old.dir);
await qsScan();
const first=qsBuild();
await waitFor(()=>builds.length===1);
const duplicate=qsBuild();
assert.equal(builds.length,1);
assert.ok(button.disabled);
builds[0].resolve({ok:true, jobs:[{...current,registered:true}],skipped:[]});
await Promise.all([first,duplicate]);
assert.deepEqual([...State.selected],['/new']);
assert.equal(next.hidden,false);
assert.equal(submit.disabled,false);
assert.equal(button.disabled,true, 'repeat creation needs a fresh preflight');
State.selected.add('/old');
renderQsNext();
assert.equal(submit.disabled,true, 'a different selection cannot use submit-this-batch');
State.selected.clear();
await qsScan();
assert.equal(next.hidden,true);
const changed=qsBuild();
await waitFor(()=>builds.length===2);
jobs=[old,{...current,id:'other-id'}];
builds[1].resolve({ok:true,jobs:[{...current,registered:true}],skipped:[]});
await changed;
assert.equal(State.selected.size,0);
assert.equal(submit.disabled,true);
await qsScan();
const rejected=qsBuild();
await waitFor(()=>builds.length===3);
builds[2].reject(Error('bridge disconnected'));
await rejected;
assert.equal(next.hidden,true);
assert.equal(button.disabled,true);
assert.equal(QS.building,false);
assert.ok(trace.toasts.some(value=>/confirm|check/i.test(value)));
""", str(ASSETS / "jobs.js"))
