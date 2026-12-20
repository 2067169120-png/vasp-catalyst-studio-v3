"""A reviewed import belongs to one source and one completed write."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_result_import import _make_result
from tests.test_workspace_runtime_assets import ASSETS, _run_node
from vcstudio.cluster import ledger
from vcstudio.gui_web.api import Api
from vcstudio.project import adsorption


def test_real_import_stages_project_metadata_and_registers_a_batch_once(tmp_path, monkeypatch):
    source = tmp_path / "source"
    for name in ("first", "second"):
        _make_result(source / name)
    original = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    saves = []
    writes = []
    save_project, publish = adsorption.save_project, ledger._save_payload

    def stage(path, project):
        saves.append((Path(path), project.get("work_mode")))
        return save_project(path, project)

    def publish_jobs(path, payload):
        writes.append(list(payload["job_dirs"]))
        return publish(path, payload)

    monkeypatch.setattr(adsorption, "save_project", stage)
    monkeypatch.setattr(ledger, "_save_payload", publish_jobs)
    api = Api()
    scan = api.proj_import_scan(str(source))
    selections = [{"path": c["path"], "source_fingerprint": c["source_fingerprint"],
                   "role": "standalone", "mapping_confirmed": True} for c in scan["candidates"]]
    reply = api.proj_import_commit(str(source), str(tmp_path / "managed"), "Pt", selections)
    assert reply["ok"] and reply["imported_count"] == 2, reply
    assert len(saves) == 1 and saves[0][1] == "lis"
    assert len(writes) == 1 and writes[0] == ledger.list_dirs()
    assert len(writes[0]) == 2 and all(Path(d, "job.yaml").is_file() for d in writes[0])
    assert api.proj_list()["projects"][0]["project_id"] == reply["project_id"]
    project = api.proj_overview()["listing"]["projects"][0]
    assert project["n_standalone"] == 2 and project["n_members"] == 0
    assert all(job["project_id"] == reply["project_id"] for job in api.list_jobs()["jobs"])
    assert {p: p.read_bytes() for p in source.rglob("*") if p.is_file()} == original


def test_project_registration_failure_rolls_back_only_the_current_batch(tmp_path, monkeypatch):
    source = tmp_path / "source"
    _make_result(source / "one")
    _make_result(source / "two")
    existing = str(tmp_path / "existing")
    other = str(tmp_path / "concurrent-addition")
    ledger.register(existing)
    api = Api()
    scan = api.proj_import_scan(str(source))

    def fail(_path):
        ledger.register(other)
        raise ValueError("registry rejected the project")

    monkeypatch.setattr(adsorption, "register_project", fail)
    items = [{"path": c["path"], "role": "standalone", "mapping_confirmed": True}
             for c in scan["candidates"]]
    reply = api.proj_import_commit(str(source), str(tmp_path / "managed"), "failed", items)
    assert not reply["ok"] and "registry rejected" in reply["error"]
    assert ledger.list_dirs() == [existing, other]
    assert not (tmp_path / "managed" / "failed").exists()
    assert (source / "one").is_dir() and (source / "two").is_dir()


def test_importing_different_jobs_with_the_same_folder_name_keeps_unique_ids(tmp_path):
    source = tmp_path / "source"
    for branch in ("a", "b"):
        _make_result(source / branch / "same")
    api = Api()
    items = [{"path": c["path"], "role": "standalone", "mapping_confirmed": True}
             for c in api.proj_import_scan(str(source))["candidates"]]
    result = api.proj_import_commit(str(source), str(tmp_path / "managed"), "Pt", items)
    assert result["ok"] and result["imported_count"] == 2
    jobs = api.list_jobs()["jobs"]
    assert len({job["id"] for job in jobs}) == 2
    assert all(api._resolve_workspace_job_id(row["id"])["job_dir"] == row["dir"] for row in jobs)


@pytest.mark.parametrize("reply", [None, {}, {"ok": False, "error": "no import"},
                                   {"ok": True, "error": "partial write"}])
def test_missing_or_negative_import_receipt_never_reports_success(reply):
    api = Api(result_import_mod=SimpleNamespace(commit_import=lambda *_args, **_kwargs: reply))
    result = api.proj_import_commit("/from", "/to", "Ni", [{"path": "/from/a", "role": "config"}])
    assert result["ok"] is False and result["error"]
    assert result["imported_count"] == 0 and result["project_id"] is None


SETUP = r"""
const source = element('pj-import-source',{value:'/A'});
const dest = element('pj-import-root');
const name = element('pj-import-name');
const review = element('pj-import-review');
const scan = element('pj-import-scan');
const commit = element('pj-import-commit');
const cancel = element('pj-import-cancel');
const problem = element('pj-import-problem');
element('pj-import-selection-note');
element('pj-import-done');
element('pj-select');
const records = new Map();
const requests = [];
const writes = [];
const response = deferred();
VCS.workspace = {state:{project_id:''}, drafts:{
  load:key=>records.get(key), save:(key,body)=>records.set(key,body), remove:key=>records.delete(key)
}};
const result = id => ({ok:true,source_root:'/'+id, suggested_name:id+'-results',
  suggested_out_root:'/managed',candidates:[{name:id,path:'/'+id+'/slab',state_suggestion:'DONE',
    task_type:'relax',role:'standalone',source_fingerprint:'a'.repeat(64)}]});
VCS.call = async (method,...args) => {
  if (method==='proj_import_scan') {
    const pending=deferred();requests.push(pending);return pending.promise;
  }
  if (method==='proj_import_commit') {
    writes.push(args);return response.promise;
  }
  if (method==='proj_list') return {projects:[{name:'B-results',project_id:'project-b'}]};
  if (method==='pipeline_status') return {projects:[]};
  if (method==='proj_delta') return {ok:true,rows:[]};
  return {};
};
loadAsset(process.argv[1]);
const hooks = window.Project.__test;
const state = hooks.State;
"""


def test_discard_source_changes_and_failed_rescans_cannot_revive_candidates():
    _run_node(SETUP + r"""
const old=hooks.scanImport();
source.value='/B';
const latest=hooks.scanImport();
requests[1].resolve(result('B'));
await latest;
requests[0].resolve(result('A'));
await old;
assert.equal(state.importRows[0].name,'B');
assert.equal(name.value,'B-results');
assert.equal(commit.disabled,false);
dest.value='/chosen';name.value='keep me';
const retry=hooks.scanImport();
assert.equal(commit.disabled,true);
requests[2].resolve({ok:false,error:'read failed'});
await retry;
assert.equal(review.hidden,true);
assert.equal(state.importRows.length,0);
await hooks.commitImport();
assert.equal(writes.length,0);
const rescan=hooks.scanImport();
requests[3].resolve(result('B'));
await rescan;
assert.equal(name.value,'keep me');
assert.equal(dest.value,'/chosen');
source.value='/other';
await hooks.commitImport();
assert.equal(writes.length,0);
const cancelled=hooks.scanImport();
hooks.discardImportDraft();
requests[4].resolve(result('other'));
await cancelled;
assert.equal(records.size,0);
assert.equal(state.importRows.length,0);
assert.ok(review.hidden && commit.disabled && !scan.disabled);
""", str(ASSETS / 'project.js'))


def test_durable_import_cannot_reappear_as_a_draft_or_run_twice():
    _run_node(SETUP + r"""
source.value='/B';
const pending=hooks.scanImport();requests[0].resolve(result('B'));await pending;
assert.equal(records.size,1);
const first=hooks.commitImport();
const duplicate=hooks.commitImport();
assert.ok(commit.disabled && scan.disabled && cancel.disabled);
hooks.discardImportDraft();
assert.equal(source.value,'/B');
response.resolve({ok:true,project_id:'project-b',imported_count:1,name:'B-results',
  auto_report:{ok:true,kind:'diagnostic',files:{html:'report.html'}},summary:{}});
await Promise.all([first,duplicate]);
assert.equal(writes.length,1);
assert.equal(writes[0][3][0].source_fingerprint,'a'.repeat(64));
assert.equal(records.size,0);
assert.ok(commit.disabled && !scan.disabled);
assert.ok(trace.logs.some(log=>/Diagnostic report/.test(log)));
assert.ok(!trace.logs.some(log=>/Final report/.test(log)));
document.dispatchEvent(new CustomEvent('vcs:language'));
assert.equal(records.size,0);
await hooks.commitImport();
assert.equal(writes.length,1);
assert.equal(Project.current().project_id,'project-b');
""", str(ASSETS / 'project.js'))


@pytest.mark.parametrize("kind", ["rejected", "count", "empty"])
def test_unknown_commit_outcome_requires_a_fresh_scan(kind):
    _run_node(SETUP + "const kind=" + json.dumps(kind) + ";\n" + r"""
const pending=hooks.scanImport();requests[0].resolve(result('A'));await pending;
const saving=hooks.commitImport();
if(kind==='rejected') response.reject(Error('offline'));
else if(kind==='count') response.resolve({ok:true,project_id:'project-b',imported_count:8});
else response.resolve({});
await saving;
assert.ok(commit.disabled && !scan.disabled && !problem.hidden);
assert.equal(records.size,1);
await hooks.commitImport();
assert.equal(writes.length,1);
""", str(ASSETS / 'project.js'))
