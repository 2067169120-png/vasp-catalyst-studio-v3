"""用真实本地桥接接口和隔离数据，在无界面 Chromium 中核对工作台。

从源码根目录运行。可用 --browser 指定 Chrome/Edge 可执行文件，也可使用
Playwright 随附的 Chromium。所有配置、台账、研究视图和对话存入临时目录。
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timedelta
import inspect
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PROJECT = "project-" + "a" * 32
OTHER = "project-" + "b" * 32
WIDTHS = (390, 768, 960, 1280, 1560)

# 仅允许本地检查和隔离写入。导入有单独的目录限制，拒绝提交、远程同步、发送消息和打开目录。
ALLOWED = frozenset("""
    ping list_profiles dashboard_snapshot campaign_list pipeline_runtime_status settings_context_get
    workspace_context workspace_context_get workspace_preferences_update settings_get theme_get
    density_get scenario_get scenario_list calculation_get lang_get i18n_dict engine_get engine_list
    task_catalog list_jobs proj_list proj_overview proj_report_capabilities gen_state lab_policy_catalog lab_policy_read
    external_reference_catalog research_explorer_bootstrap research_views_read research_view_save
    research_view_delete research_explorer_query research_explorer_rebuild task_capabilities
    research_recipe_catalog method_recipe_catalog structure_source_capabilities metal_slab_catalog
    figure_presets figure_prefs_get tool_paths_get adopt_root_get campaign_templates reaction_presets
    analysis_workbench_catalog analysis_workbench_bootstrap analysis_preferences_read deps_status
    molecule_list proj_delta pipeline_status overview_stats usage_stats gauss_tasks gauss_periodic_table
    solvent_presets wavefn_analyses ai_chat_sessions ai_chat_new ai_chat_history mol_ocsr_probe
    wavefn_scenes proj_evaluate_candidate research_notebook_bootstrap catalysis_authoring_bootstrap
    report_workbench_bootstrap report_workbench_history report_workbench_preview
    local_run_status quick_submit_scan
""".split())


def seed(root):
    from vcstudio.cluster import ledger
    from vcstudio.project import adsorption
    from vcstudio.shared import manifest

    jobs = []
    now = datetime.now().replace(microsecond=0)
    for index, (name, state) in enumerate([
        ("Pt(111) OH", "RUNNING"), ("FeN4 Li2S4", "DONE"), ("Ni CO", "QUEUED"),
        ("Cu H2O", "UNCONVERGED"), ("TiO2", "NEEDS_HUMAN"), ("FeN4 Li2S6", "FAILED"),
        ("Pt O", "DONE"), ("Pt H", "RUNNING"), ("Ni slab", "CREATED"),
        ("Stand-alone", "CREATED"),
    ]):
        path = root / "jobs" / name
        path.mkdir(parents=True)
        jobs.append(str(path))
        local = name == "Stand-alone"
        job = manifest.new_manifest(
            job_id=f"demo-{index}", system=name, task_type="quick" if local else "static",
            calc_type="molecule" if local else "slab", inputs={"engine": "gaussian"} if local else {})
        end = now - timedelta(minutes=10 + index * 25)
        start = end - timedelta(hours=2)
        history = [{"state": "CREATED", "at": start.isoformat()}]
        if state != "CREATED":
            job.update(scheduler_job_id=str(3500 + index),
                       attempts=[{"job_id": str(3500 + index), "cores": 8}])
            history.append({"state": "SUBMITTED", "at": start.isoformat()})
            if state != "QUEUED":
                history.append({"state": "RUNNING", "at": (start + timedelta(minutes=10)).isoformat()})
            if state != "RUNNING":
                history.append({"state": state, "at": end.isoformat()})
        job.update(state=state, state_history=history, created_at=start.isoformat())
        manifest.save_manifest(path, job)
        ledger.register(path)
    for key, members in (("a", jobs[:8]), ("b", jobs[8:9])):
        project = root / key
        project.mkdir()
        adsorption.register_project(adsorption.save_project(project, {
            "project_uuid": key * 32, "name": "Pt · 表面吸附",
            "members": {"clean_slab": members[0], "configs": members[1:]},
        }))


def exercise_recovery(page, capture):
    """Damage only the temporary indexes. Refresh uses real disk and bridge reads."""
    from vcstudio.cluster import ledger
    from vcstudio.project import adsorption

    jobs = ledger.default_ledger_path()
    original = jobs.read_bytes()
    data = json.loads(original)
    button = page.locator("#jb-reload")
    notice = page.locator("#jobs-ledger-state")
    try:
        data["job_dirs"][0] = None
        jobs.write_text(json.dumps(data), encoding="utf-8")
        button.click()
        notice.wait_for(state="visible")
        page.locator("#jb-reload:enabled").wait_for()
        if page.locator("#jobs-card tr[data-dir]").count() != 9 or "1" not in notice.inner_text():
            raise AssertionError("Partial ledger did not preserve the nine current rows")
        capture("jobs-partial")
        jobs.write_bytes(b"{")
        button.click()
        page.locator("#jb-reload:enabled").wait_for()
        if (not page.locator("#jb-submit").is_disabled() or
                not page.locator("#jb-remove").is_disabled() or
                page.locator("#jobs-card tr[data-dir]").count() != 9):
            raise AssertionError("Cached jobs must remain visible and read-only")
        capture("jobs-unavailable")
    finally:
        jobs.write_bytes(original)
    button.click()
    notice.wait_for(state="hidden")
    if page.locator("#jobs-card tr[data-dir]").count() != 10:
        raise AssertionError("Repaired ledger did not restore all jobs")
    page.locator("#jf-search").fill("Stand-alone")
    page.locator("#jobs-card .jrow-chk").check()
    page.locator("#jb-remove").click()
    prompt = page.locator(".confirm-message")
    prompt.wait_for()
    if "Stand-alone" not in prompt.inner_text():
        raise AssertionError("Remove dialog is missing the job name")
    page.keyboard.press("Escape")
    prompt.wait_for(state="detached")
    page.locator("#jf-search").fill("")
    if jobs.read_bytes() != original:
        raise AssertionError("Reading or dismissing confirmation changed the ledger")

    registry = adsorption.default_registry_path()
    original = registry.read_bytes()
    listing = json.loads(original)
    page.evaluate("id=>VCS.workspace.navigateRoute('project-overview',{projectId:id})", PROJECT)
    page.wait_for_function("document.querySelector('#pj-progress').max===8")
    warning = page.locator("#pj-list-warning")
    try:
        listing["projects"][1] = None
        registry.write_text(json.dumps(listing), encoding="utf-8")
        page.evaluate("()=>Project.reload()")
        warning.wait_for(state="visible")
        if (page.evaluate("()=>Project.list().length") != 1 or "1" not in warning.inner_text()
                or page.locator("#workspace-project option").count() != 2):
            raise AssertionError("Partial registry did not expose one usable project")
        capture("projects-partial")
        registry.write_bytes(b"{")
        page.locator("#pj-list-retry").click()
        page.wait_for_function("()=>Project.current()===null && !Project.list().length")
        page.locator("#pj-list-retry").wait_for(state="visible")
        if (not page.locator("#pj-report").is_disabled() or
                page.locator("#workspace-project").input_value() or
                not page.locator("#workspace-project").is_disabled()):
            raise AssertionError("Unavailable project retained report permissions")
        capture("projects-unavailable")
    finally:
        registry.write_bytes(original)
    page.locator("#pj-list-retry").click()
    warning.wait_for(state="hidden")
    page.wait_for_function("id=>Project.current()?.project_id===id && Project.list().length===2",
                           arg=PROJECT)
    if page.locator("#workspace-project").input_value() != PROJECT:
        raise AssertionError("Project recovery lost the original workspace identity")


def exercise_import(page, root, calls, capture):
    """Import a synthetic, unrun four-file set. Stop at the selected job, before submission."""
    from vcstudio.cluster import ledger
    from vcstudio.shared import manifest

    source = root / "source"
    folder = source / "carbon"
    folder.mkdir(parents=True)
    files = {
        "INCAR": "ENCUT=500\nNSW=0\nIBRION=-1\nISMEAR=0\n",
        "KPOINTS": "Automatic\n0\nGamma\n1 1 1\n0 0 0\n",
        "POSCAR": "C\n1.0\n10 0 0\n0 10 0\n0 0 10\nC\n1\nDirect\n0 0 0\n",
        "POTCAR": "TITEL = PAW_PBE C\n",  # Synthetic title only.
    }
    for name, contents in files.items():
        (folder / name).write_text(contents, encoding="utf-8")
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    original = ledger.list_dirs()
    page.evaluate("()=>VCS.workspace.navigateRoute('home')")
    page.locator("#db-import-results").click()
    page.locator("#pj-import-source").fill(str(source))
    page.locator("#pj-import-scan").click()
    page.locator("#pj-import-review").wait_for()
    page.locator("#pj-import-filter").select_option("all")
    row = page.locator("#pj-import-rows tr[data-import-index]")
    row.locator('[data-act="role"]').select_option("standalone")
    row.locator('[data-act="select"]').check()
    page.locator("#pj-import-name").fill("Offline-import")
    page.locator("#pj-import-root").fill(str(root / "managed"))
    commit = page.locator("#pj-import-commit")
    if not commit.is_enabled() or ledger.list_dirs() != original:
        raise AssertionError("Import review is incomplete or changed the ledger")
    page.locator("#pj-import-review").evaluate(
        "el=>el.scrollIntoView({block:'center',behavior:'instant'})")
    page.wait_for_function("document.querySelector('#pj-import-commit').getBoundingClientRect()"
                           ".bottom <= innerHeight + 1")
    if not page.locator(".pj-import-group-row td").evaluate(
            "el=>el.clientWidth > el.closest('table').clientWidth * 0.9"):
        raise AssertionError("The import group header collapsed into the checkbox column")
    capture("import-review")
    commit.click()
    page.locator(".modal .m-actions .primary").wait_for()
    if not commit.is_disabled() or page.evaluate("()=>!!VCS.workspace.drafts.load('project-import')"):
        raise AssertionError("A completed import is still actionable or left an unfinished draft")
    capture("import-receipt")
    page.locator(".modal .m-actions .primary").click()
    page.locator("#jobs-card .jrow-chk:checked").wait_for()
    jobs = ledger.list_dirs()
    if (len(jobs) != len(original) + 1 or jobs[:-1] != original or
            calls["proj_import_commit"] != 1 or calls["proj_import_scan"] != 1):
        raise AssertionError("Only one job should have been imported")
    selected = page.locator("#jobs-card tr:has(.jrow-chk:checked)")
    if selected.count() != 1 or selected.get_attribute("data-dir") != jobs[-1]:
        raise AssertionError("The Jobs page does not select exactly the imported job")
    if (page.locator("#jobs-card tr[data-dir]").count() != 1 or
            not page.evaluate("location.hash.endsWith('/runs')")):
        raise AssertionError("Import selection includes jobs outside the new project")
    record = manifest.load_manifest(jobs[-1])
    if record["state"] != "CREATED" or record.get("scheduler_job_id") or record.get("results"):
        raise AssertionError("An input-only job has invented run or result evidence")
    if before != {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}:
        raise AssertionError("Import changed the source")
    capture("import-selected")
    # A second, independent batch must not include the previously checked project job.
    page.evaluate("()=>VCS.workspace.navigateRoute('home')")
    page.locator('[data-action="submit_inputs"]').click()
    page.locator("#qs-add-dir").wait_for()
    page.wait_for_function("document.activeElement?.id==='qs-add-dir'")
    page.locator("#qs-add-dir").click()
    page.locator("#qs-build:enabled").wait_for()
    if ledger.list_dirs() != jobs:
        raise AssertionError("Quick preflight changed the job ledger")
    page.locator("#qs-out").fill(str(root / "quick"))
    page.locator("#qs-build").click()
    page.locator("#qs-go-submit:enabled").wait_for()
    after = ledger.list_dirs()
    if (len(after) != len(jobs) + 1 or calls["quick_submit_build"] != 1
            or calls["quick_submit_scan"] != 1
            or selected.count() != 1 or selected.get_attribute("data-dir") != after[-1]
            or manifest.load_manifest(after[-1])["state"] != "CREATED"
            or not page.locator("#qs-build").is_disabled()):
        raise AssertionError("Quick preparation changed the wrong selection or allowed a replay")
    if before != {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}:
        raise AssertionError("Quick build changed source inputs")
    capture("quick-selected")
    page.locator("#jobs-selection-clear").click()
    if not page.locator("#qs-go-submit").is_disabled():
        raise AssertionError("Cleared selection retained a quick-submit action")


def exercise(page, calls, screenshots, root):
    def capture(name):
        if screenshots:
            screenshots.mkdir(exist_ok=True, parents=True)
            page.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done())))")
            page.screenshot(path=str(screenshots / f"{name}.png"), animations="disabled")

    def navigate(route, project_id=PROJECT):
        result = page.evaluate(
            "([route,id])=>VCS.workspace.navigateRoute(route,"
            "{projectId:id,source:'offline-check',resetJobFilters:true})", [route, project_id])
        if not result["ok"]:
            raise AssertionError(f"Could not open {route}: {result}")

    def check_distinct(selector):
        labels = page.locator(selector).all_text_contents()
        for project in (PROJECT, OTHER):
            if sum(project[-8:] in label for label in labels) != 1:
                raise AssertionError(f"Ambiguous project names in {selector}: {labels}")

    def check_target(selector, *, focus=True):
        target = page.locator(selector)
        target.wait_for(state="visible")
        if not target.evaluate("el=>el.closest('main section[data-page]') && "
                               "el.getBoundingClientRect().width>0"):
            raise AssertionError(f"Hidden or misplaced target: {selector}")
        if focus and not target.evaluate("el=>el===document.activeElement"):
            raise AssertionError(f"Navigation skipped focus for {selector}")

    page.wait_for_function(
        "window.VCS && VCS.workspace && VCS.workspace.projects.length===2 && "
        "VCS.scenario && document.querySelector('#db-nums b')")
    if calls["dashboard_snapshot"] != 1 or any(calls[key] for key in (
            "research_explorer_bootstrap", "list_jobs", "ai_chat_sessions", "ai_chat_new",
            "wavefn_analyses", "wavefn_scenes")):
        raise AssertionError(f"Unexpected eager reads: {calls}")
    capture("home")
    check_distinct("#workspace-project option")
    check_distinct("#db-pipeline .nm")
    page.keyboard.press("Control+k")
    page.locator("#finder-query").fill("表面吸附")
    page.locator(".finder-entry").first.wait_for()
    check_distinct(".finder-entry[data-kind=project]")
    page.locator("#finder-query").fill("表面吸附 " + OTHER[-8:])
    if page.locator(".finder-entry").count() != 1:
        raise AssertionError("A project ID suffix should resolve exactly one project")
    capture("finder")
    page.keyboard.press("Escape")
    page.locator("#finder-query").wait_for(state="detached")
    page.locator('#db-nums [data-status="attention"]').click()
    page.wait_for_function("document.querySelector('#jf-status').value==='attention'")
    page.locator("#jf-search").fill("Fe")
    page.wait_for_function("document.querySelector('#jf-matches').textContent.includes('1 / 10')")
    navigate("project-overview")
    page.wait_for_function("document.querySelector('#pj-progress').max===8")
    check_distinct("#pj-select option")
    if page.locator("#workspace-project-label").get_attribute("data-project-tag") != PROJECT[-8:]:
        raise AssertionError("The selected project ID is clipped or missing in the context bar")
    check_distinct("#fig-projlist label span")
    capture("project")
    page.locator("#pj-overview-jobs").click()
    page.wait_for_function("location.hash.endsWith('/runs') && "
                           "document.querySelectorAll('#jobs-card tr[data-dir]').length===8")
    navigate("project-runs", OTHER)
    page.wait_for_function("document.querySelectorAll('#jobs-card tr[data-dir]').length===1 && "
                           "document.querySelector('#jobs-card').innerText.includes('Ni slab')")
    page.locator("#jobs-show-all").click()
    page.wait_for_function("document.querySelectorAll('#jobs-card tr[data-dir]').length===10")
    check_distinct("#jobs-card .grp-name")
    # 仅展开控件，不创建派生作业，不启动或取消任何进程。
    for query, button, selector in (
            ("Pt O", ".derive", "[data-dfreq]"),
            ("Stand-alone", ".localrun", "[data-lr-start]")):
        page.locator("#jf-search").fill(query)
        entry = page.locator("#jobs-card tr[data-dir]").filter(has_text=query).first
        entry.locator(button).click()
        check_target(selector, focus=False)
        entry.locator(button).click()
        page.locator(selector).wait_for(state="detached")
    page.locator("#jf-search").fill("")
    exercise_recovery(page, capture)
    if not calls["proj_overview"]:
        raise AssertionError("The project page did not use the consolidated overview")
    navigate("project-overview")
    page.locator("#pj-overview-explore").click()
    host = page.locator('[data-research-explorer-host="project"]')
    host.locator('[data-rex-action="current-project"]:enabled').wait_for()
    field = host.locator('[data-rex-field="formula"]')
    field.fill("Pt")
    host.locator('[data-rex-action="current-project"]').click()
    host.locator(".rex-scope").wait_for()
    host.locator('[data-rex-action="apply"]:enabled').click()
    host.locator('[data-rex-action="apply"]:enabled').wait_for()
    if field.input_value() != "Pt" or not host.locator(".rex-scope").count():
        raise AssertionError("The current project filter was lost")
    if PROJECT[-8:] not in host.locator(".rex-scope").inner_text():
        raise AssertionError("The scope label does not identify the selected project")
    page.locator("#assistant-toggle").click()
    page.wait_for_function("document.querySelector('#ai-chat-session').value.length>0")
    page.wait_for_function("document.querySelector('#ai-ms-project').options.length===3")
    check_distinct("#ai-ms-project option")
    check_distinct("#ai-cmp-project option")
    page.keyboard.press("Escape")
    page.locator("#page-ai").wait_for(state="hidden")

    navigate("analyze-comparison")
    page.wait_for_function("document.querySelector('#aw-baseline').options.length===3")
    check_distinct("#aw-baseline option")
    check_distinct("#aw-projects option")
    navigate("publish-figures")
    page.wait_for_function("document.querySelector('#fig-project').options.length===2")
    check_distinct("#fig-project option")
    page.locator("#workspace-project").select_option(OTHER)
    page.wait_for_function("id=>location.hash.endsWith(id) && "
                           "document.querySelector('#fig-project').value===id", arg=OTHER)
    navigate("publish-report")
    page.wait_for_function("id=>ReportWorkbench.state.project_id===id && "
                           "ReportWorkbench.state.preview_id", arg=PROJECT)
    report_body = page.frame_locator("#rw-preview-frame").locator("body")
    report_body.wait_for(state="visible")
    if len(report_body.inner_text().strip()) < 100:
        raise AssertionError("The sandboxed report frame has no readable document")
    capture("report-rendered")
    # 暂扣新项目的本地响应，确认旧快照已经撤下。注入读取失败，不碰真实项目或报告。
    page.evaluate("""id=>{
        const original=VCS.call;
        VCS.call=(method,...args)=>{
            if(method==='report_workbench_bootstrap' && args[0]===id) {
                return new Promise(resolve=>{window.releaseBootstrap=()=>{
                    VCS.call=original; resolve({ok:false,error:'offline-read-check'});
                }});
            }
            return original(method,...args);
        };
    }""", OTHER)
    page.locator("#workspace-project").select_option(OTHER)
    page.wait_for_function("id=>location.hash.endsWith(id) && window.releaseBootstrap && "
                           "ReportWorkbench.state.project_id===id", arg=OTHER)
    for phase in ("pending", "failed"):
        if phase == "failed":
            page.evaluate("()=>window.releaseBootstrap()")
            page.wait_for_function("document.querySelector('#rw-alert').textContent"
                                   ".includes('offline-read-check')")
        if not page.evaluate("""()=>!document.querySelector('#rw-preview-frame').hasAttribute('srcdoc')
                && document.querySelector('#rw-publish').disabled
                && document.querySelector('#rw-spec-form').hidden
                && !document.querySelector('#rw-meta-model').title"""):
            raise AssertionError(f"Report data leaked across projects during {phase} read")
    navigate("environment-local")
    page.wait_for_function("document.querySelector('#local-job').options.length===2")
    page.locator("#local-job").select_option("0")
    page.locator("#local-controls [data-lr-start]:enabled").wait_for()
    if page.locator("#local-controls [data-lr-stop]").is_enabled():
        raise AssertionError("A local job that never ran should not have a Stop action")
    capture("local-job")
    navigate("prepare-preflight")
    if page.locator("#qs-build").is_visible() or page.locator("#jb-submit").is_visible():
        raise AssertionError("File creation or submission is visible during preflight")
    page.locator("#qs-prepare").click()
    page.wait_for_function("location.hash.endsWith('/prepare/batch')")
    check_target("#qs-add-dir")
    if not page.locator("#qs-build").is_visible() or page.locator("#jb-submit").is_visible():
        raise AssertionError("The batch page should offer file generation before submission")

    routes = page.evaluate("Object.entries(VCS.workspace.routes)"
                           ".filter(([id,r])=>VCS.workspace.routeIsAvailable(r)).map(([id])=>id)")
    if len(routes) != 35:
        raise AssertionError(f"Expected 35 expert routes, found {len(routes)}")
    targets = {
        "environment-local": "#local-runner", "environment-dependencies": "#deps-overview",
        "environment-templates": "#cl-template", "environment-paths": "#set-potcar",
        "run-remote": "#fm-path", "prepare-preflight": "#qs-add",
        "prepare-batch": "#qs-add-dir", "prepare-templates": "#research-recipes-card",
        "project-members": "#pj-select",
    }
    errors = []
    for language in ("zh", "en"):
        if language == "en":
            page.evaluate("() => VCS.loadLang('en')")
        for route in routes:
            navigate(route)
            if page.evaluate("()=>VCS.workspace.current?.def?.page==='jobs'"):
                heading = page.locator("#page-jobs h1")
                if heading.count() != 1 or not heading.is_visible() or not heading.inner_text().strip():
                    raise AssertionError(f"Missing or duplicate job heading on {route}")
            if route in targets:
                check_target(targets[route])
            if route == "publish-report":
                page.frame_locator("#rw-preview-frame").locator("body").wait_for(state="visible")
            if route == "analyze-wavefunction":
                check_target("#wf-tabs", focus=False)
                for tab in ("analyze", "visual", "tools"):
                    page.locator(f'.wf-tab[data-wftab="{tab}"]').click()
                    check_target(f'.wf-pane[data-wfpane="{tab}"]', focus=False)
            for width in WIDTHS:
                page.set_viewport_size({"width": width, "height": 825})
                page.evaluate("() => new Promise(done => requestAnimationFrame(() => "
                              "requestAnimationFrame(() => done())))")
                actual = page.evaluate(
                    "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth)")
                if actual > width + 1:
                    errors.append((language, route, width, actual))
                    capture(f"overflow-{language}-{route}-{width}")
                if width == 390 and route in ("home", "environment-dependencies", "prepare-preflight"):
                    capture(f"{language}-{route}-narrow")
            if route in ("home", "project-overview", "project-runs", "analyze-energy",
                         "publish-report", "prepare-input", "environment-cluster",
                         "prepare-preflight", "analyze-wavefunction", "environment-dependencies"):
                capture(f"{language}-{route}")
    if errors:
        raise AssertionError(f"Horizontal page overflow: {errors}")
    page.set_viewport_size({"width": 1280, "height": 820})
    page.evaluate("()=>VCS.loadLang('zh')")
    exercise_import(page, root, calls, capture)
    return {"routes": len(routes), "languages": ["zh", "en"], "widths": WIDTHS,
            "layouts": len(routes) * 2 * len(WIDTHS), "navigation_targets": len(targets) * 2,
            "same_name_switch": True, "late_report_isolation": True, "local_job_controls": True,
            "report_rendered": True, "ledger_recovery": True, "registry_recovery": True,
            "dismissed_removal": True, "input_import": True, "source_unchanged": True,
            "quick_batch_isolation": True}


def run(browser_path=None, screenshots=None):
    from playwright.sync_api import sync_playwright

    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="vcstudio-ui-")))
        config = root / "config.yaml"
        config.write_text("ui:\n  scenario: full\n  lang: zh\n  active_engine: vasp\n"
                          "  active_calculation: adsorption_project\n  autopilot: false\n"
                          "llm:\n  allow_external: false\n", encoding="utf-8")
        stack.enter_context(patch.dict(os.environ, {
            "VCSTUDIO_CONFIG": str(config), "APPDATA": str(root / "profile"),
            "LOCALAPPDATA": str(root / "local"), "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        }))
        from vcstudio.gui_web.composition import create_api
        from vcstudio.gui_web.resources import index_html

        seed(root)
        api = create_api()
        methods = sorted(name for name, fn in inspect.getmembers(api, inspect.isroutine)
                         if not name.startswith("_"))
        calls = Counter()
        errors = []

        def invoke(name, args):
            if name == "pick_dir" and args == [] and calls["proj_import_commit"] == 1:
                return {"path": str(root / "source")}
            scoped_batch = name == "quick_submit_build" and args == [
                [str(root / "source")], str(root / "quick"), "", "", "", "slab"]
            scoped_import = (
                name == "proj_import_scan" and args == [str(root / "source")] or
                name == "proj_import_commit" and len(args) == 4 and args[:3] == [
                    str(root / "source"), str(root / "managed"), "Offline-import"]
                and len(args[3]) == 1 and args[3][0].get("path") == str(root / "source" / "carbon"))
            if (name not in ALLOWED and not scoped_import and not scoped_batch) or name not in methods:
                errors.append(f"Unexpected call: {name}")
                return {"ok": False, "error": "Offline check"}
            calls[name] += 1
            try:
                result = getattr(api, name)(*args)
                json.dumps(result, allow_nan=False)
                return result
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}")
                return {"ok": False, "error": "Bridge error"}

        def offline(route):
            if route.request.url.startswith(("file:", "data:", "blob:")):
                route.continue_()
            else:
                errors.append("Unexpected non-local resource")
                route.abort()

        playwright = stack.enter_context(sync_playwright())
        browser = playwright.chromium.launch(
            executable_path=browser_path, headless=True,
            args=["--disable-background-networking", "--disable-extensions", "--no-first-run"])
        stack.callback(browser.close)
        context = browser.new_context(locale="zh-CN", reduced_motion="reduce",
                                      viewport={"width": 1280, "height": 820})
        context.route("**/*", offline)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(30000)
        page.expose_function("studioCall", invoke)
        page.add_init_script("window.pywebview={api:Object.fromEntries(" + json.dumps(methods) +
                             ".map(m=>[m,(...args)=>window.studioCall(m,args)]))};")
        page.goto(Path(index_html()).as_uri(), timeout=60000)
        report = exercise(page, calls, screenshots, root)
        if errors:
            raise AssertionError(errors)
        return {**report, "ok": True, "bridge_calls": calls, "errors": errors}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", help="Path to an installed Chromium browser")
    parser.add_argument("--screenshots", type=Path, help="Optional directory for local screenshots")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    print(json.dumps(run(args.browser, args.screenshots), indent=2))
