"""同名项目的显示标识在各入口保持一致，选择值仍是服务端 ID。"""
from tests.test_workspace_runtime_assets import ASSETS, _run_node


def test_project_labels_are_stable_even_when_suffixes_collide():
    _run_node(
        r"""
loadAsset(process.argv[1]);
const ws = VCS.workspace;
const rows = [
  {id:'project-1aaaaaaa1', name:'Pt  OH', path:'private-directory'},
  {project_id:'project-2aaaaaaa1', name:' Pt OH '},
  {project_id:'project-3bbbbbbb2', name:'Ni <110>'},
  {id:'project-4ccccccc3', name:''},
  {id:'project-5ddddddd4', name:''},
  {id:'../private-directory', name:'wrong'},
];
const before = JSON.stringify(rows);
const labels = ws.projectLabels(rows);
assert.deepStrictEqual(labels, ws.projectLabels(rows.slice().reverse()));
assert.equal(labels.size, 5);
assert.equal(new Set(labels.values()).size, 5);
assert.equal(labels.get(rows[2].project_id), 'Ni <110>');
assert.ok(labels.get(rows[0].id).includes('1aaaaaaa1'));
assert.ok(labels.get(rows[1].project_id).includes('2aaaaaaa1'));
assert.ok(labels.get(rows[3].id).includes('ccccccc3'));
assert.ok(!JSON.stringify([...labels]).includes('private-directory'));
assert.equal(JSON.stringify(rows), before);
assert.deepEqual(trace.calls, []);
""", str(ASSETS / 'workspace.js'))


def test_same_named_choices_keep_opaque_ids_across_project_tools():
    _run_node(
        r"""
const ids = ['project-aaaaaaaa', 'project-bbbbbbbb'];
const name = 'Ni <110>';
const projects = ids.map(project_id => ({
  name, project_id, n_members:2, reference_species:['Li2S'], n_species_refs:1,
  path:'private-directory',
}));
const selectors = ['pj-select', 'lis-reference', 'fig-project', 'ai-cmp-project', 'ai-ms-project'];
for (const id of selectors) element(id,{tagName:'SELECT',value:ids[1]});
element('pj-overview'); element('pj-overview-next'); element('pj-overview-name');
element('pj-progress'); element('pj-progress-label'); element('fig-projlist');
VCS.call = async method => method === 'proj_list' ? {ok:true, projects} : {};
for (const asset of process.argv.slice(1)) loadAsset(asset);
window.__VCS_WORKSPACE_TEST__.configure({
  projectRows: projects.map(p=>({...p,id:p.project_id})), projectId:ids[1],
});
await Project.reload();
await Figures.__test.loadProjects();
await AIAssistant.__test.loadProjects();
for (const id of ['pj-select', 'fig-project']) {
  const select = elements.get(id);
  for (const projectId of ids) {
    const opt = select.children.find(o=>o.value===projectId);
    assert.ok(opt.textContent.includes(name+' · '+projectId.slice(-8)), id+' '+opt.textContent);
  }
  assert.equal(select.value, ids[1], id);
}
for (const id of ['lis-reference', 'ai-cmp-project', 'ai-ms-project']) {
  const select = elements.get(id);
  for (const projectId of ids) {
    assert.ok(select.innerHTML.includes('value="'+projectId+'"'), id);
    assert.ok(select.innerHTML.includes(' · '+projectId.slice(-8)), id);
    assert.ok(!select.innerHTML.includes('private-directory'), id);
  }
}
const checks=elements.get('fig-projlist').children;
assert.equal(checks.length,2);
checks.forEach((label,i)=>{
  assert.equal(label.children[0].dataset.projectId,ids[i]);
  assert.equal(label.children[1].textContent,name+' · '+ids[i].slice(-8));
});
assert.equal(elements.get('pj-overview-name').textContent,name+' · bbbbbbbb');
assert.equal(Project.current().name, name);
assert.equal(Project.current().project_id,ids[1]);
const finder=window.__VCS_FINDER_TEST__;
const matches=finder.match(finder.entries(),'Ni bbbbbbbb');
assert.deepStrictEqual(matches.map(row=>row.id), [ids[1]]);
assert.ok(!JSON.stringify(matches).includes('private-directory'));
""", *(str(ASSETS / filename) for filename in (
            'workspace.js', 'finder.js', 'project.js', 'figures.js', 'ai.js')))
