"""Scientific inputs used by a scoped report must survive every replay."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_adsorption_project import _finish, _set_actual_method, _write_valid_quartet
from tests.test_report_workbench import (
    _Charts, _html_request, _project_id, _publish, _workbench_api,
)
from vcstudio.gui_web.api import Api
from vcstudio.project import adsorption, freeenergy
from vcstudio.shared import manifest


def _job(root, job_id, energy, calc_type="slab"):
    directory = root / job_id
    _write_valid_quartet(directory, marker=job_id)
    record = manifest.new_manifest(
        job_id=job_id, system=job_id, task_type="relax",
        calc_type=calc_type, inputs={"kpoints": [2, 2, 1]},
    )
    manifest.save_manifest(directory, record)
    _finish(directory, energy)
    _set_actual_method(directory, "PBE", kpoints=[2, 2, 1])
    return str(directory)


def _path_project(tmp_path):
    root = tmp_path / "study"
    library = tmp_path / "references"
    clean = _job(root, "clean", -100.0)
    gas = _job(root, "gas", -10.0, "molecule")
    configs = {
        _job(root, f"study_ads_{sp}", -115.0 + index / 2): sp
        for index, (sp, _, _) in enumerate(freeenergy.LIS_PRESET)
    }
    for sp, energy in {"Li2S": -12.0, "Li2S2": -14.0, "S8": -20.0}.items():
        _job(library, f"mol_{sp}", energy, "molecule")
    project = {
        "name": "study", "project_uuid": "1" * 32, "root": str(root),
        "members": {"clean_slab": clean, "gas_ref": gas, "configs": list(configs)},
        "config_species": configs, "molecules_dir": str(library),
    }
    path = str(adsorption.save_project(root, project))
    adsorption.register_project(path)
    # Missing frequencies yield a real electronic-only pathway with a limitation.
    config = {"freq_dirs": {"S8": str(tmp_path / "missing-frequency")}}
    api = Api(config_mod=SimpleNamespace(load_config=lambda: config),
              native_charts_mod=_Charts())
    return api, path, _project_id(api, path), library


def test_molecular_reference_change_invalidates_preview_and_report(tmp_path):
    api, path, pid, library = _path_project(tmp_path)
    request = {"preset_id": "scientific-review", "formats": ["html"]}
    first = api.report_workbench_preview(pid, request)
    assert first["ok"] and "U_L=-5.0000 V" in first["html"]
    assert _publish(api, path, tmp_path / "out", first)["ok"]
    pending = api.report_workbench_preview(pid, request)

    _finish(library / "mol_Li2S", -18.0)
    updated = api.report_workbench_preview(pid, request)
    assert updated["ok"] and "U_L=-8.0000 V" in updated["html"]
    result = _publish(api, path, tmp_path / "stale", pending)
    assert not result["ok"] and result["artifact_status"] == "stale_preview"
    assert result["publication_gate_status"] != "eligible"
    assert not list((tmp_path / "stale").iterdir())
    assert pending["public_snapshot"]["input_fingerprint"] != (
        updated["public_snapshot"]["input_fingerprint"])
    assert api.proj_report_status(pid)["artifact_current"] is False
    history = api.report_workbench_history(pid)
    assert [row["artifact_status"] for row in history["revisions"]] == ["stale"]
    assert str(tmp_path) not in json.dumps((updated, result, history), ensure_ascii=False)
    api._reports().close()


def _add_configuration(tmp_path, state, manifests, identifier):
    first = state["project"]["members"]["configs"][0]
    directory = str(tmp_path / "second")
    Path(directory).mkdir()
    state["project"]["members"]["configs"].append(directory)
    manifests[directory] = dict(copy.deepcopy(manifests[first]), job_uuid=identifier)
    row = dict(copy.deepcopy(state["summary"]["rows"][0]), job=directory, name="second",
               configuration_id=identifier, delta_e=-4.5, dd_e=0.5)
    state["summary"]["rows"].append(row)
    return row


@pytest.mark.parametrize("duplicate", ["job-config", "job-clean", "job-reference"])
def test_ambiguous_member_cannot_be_selected_or_published(tmp_path, duplicate):
    api, path, state, manifests = _workbench_api(tmp_path)
    pid = _project_id(api, path)
    request = _html_request(pid, requested_kind="final")
    _add_configuration(tmp_path, state, manifests, duplicate)
    request["spec"]["scope"]["configuration_ids"] = [duplicate]
    result = api.report_workbench_preview(pid, request)
    assert not result["ok"] and not result["preview_id"]
    assert str(tmp_path) not in result["error"]
    assert not state["saved"]


def test_selected_configuration_uses_only_its_own_minimum_and_evidence(tmp_path):
    api, path, state, manifests = _workbench_api(tmp_path)
    pid = _project_id(api, path)
    _add_configuration(tmp_path, state, manifests, "job-second")
    request = _html_request(pid, requested_kind="final")
    request["spec"]["scope"]["configuration_ids"] = ["job-second"]
    selected = api.report_workbench_preview(pid, request)
    assert selected["ok"]
    snapshot = selected["public_snapshot"]
    assert snapshot["resolved_scope"]["selected_configuration_ids"] == ["job-second"]
    assert snapshot["payload"]["adsorption_summary"]["rows"][0]["dd_e"] == 0.0
    state["summary"]["rows"][0]["delta_e"] -= 3
    state["summary"]["rows"][1]["dd_e"] += 3
    assert _publish(api, path, tmp_path / "out", selected)["ok"]
    assert api.proj_report_status(pid)["artifact_current"]
    state["summary"]["rows"][1]["delta_e"] -= 1
    assert not api.proj_report_status(pid)["artifact_current"]


def _path_api(tmp_path):
    api, path, state, manifests = _workbench_api(tmp_path)
    pid = _project_id(api, path)
    request = _html_request(
        pid, requested_kind="final", options={"include_thermochemistry": True})
    fed = {
        "steps": [{"label": "S8*", "G": 0.0}, {"label": "Li2S8*", "G": -1.0}],
        "u_l": 0.5, "pds_index": 0, "thermo_corrected": True,
        "thermo_correction_fingerprint": "a" * 64,
        "temperature_K": 298.15,
        "_comparison_reference_energies": {"Li2S": -10.0, "unused": -19.0},
        "warnings": ["Synthetic warning"],
    }
    api._proj_fed = lambda *_: (copy.deepcopy(fed), None)
    return api, path, pid, state, manifests, request, fed


def test_legacy_snapshot_replays_frozen_path_without_new_fields(tmp_path, monkeypatch):
    api, path, pid, _, _, request, fed = _path_api(tmp_path)
    # Create a byte-valid old bundle through the real renderer. Before the new
    # version, neither the scientific hash nor the marker covered pathway data.
    def old_inputs(project, summary, spec, frozen_snapshot):
        summary["_report_path_result"] = api._proj_fed(project, summary)

    with monkeypatch.context() as old:
        old.setattr(api, "_bind_report_scope_inputs", old_inputs)
        legacy = api.report_workbench_preview(pid, request)
        assert legacy["ok"], legacy["error"]
        old_snapshot = legacy["public_snapshot"]["payload"]["adsorption_summary"]
        assert "workbench_inputs" not in old_snapshot
        original = _publish(api, path, tmp_path / "reports", legacy)
        assert original["ok"], original["error"]

    assert api.proj_report_status(pid)["artifact_current"]
    assert api.report_workbench_history(pid)["revisions"][0]["current"]
    new = api.report_workbench_preview(pid, request)
    assert new["ok"] and new["base_revision"] == 1
    assert _publish(api, path, tmp_path / "reports", new)["ok"]
    fed["_comparison_reference_energies"]["unused"] -= 3
    assert all(r["current"] for r in api.report_workbench_history(pid)["revisions"])
    fed["thermo_correction_fingerprint"] = "b" * 64
    assert not api.proj_report_status(pid)["artifact_current"]
    history = api.report_workbench_history(pid)
    assert history["ok"] and len(history["revisions"]) == 2
    assert all(not r["current"] for r in history["revisions"])


def test_late_thermo_change_cannot_be_registered(tmp_path):
    api, path, pid, state, _, request, fed = _path_api(tmp_path)
    preview = api.report_workbench_preview(pid, request)
    assert preview["ok"], preview["error"]
    render = api._report_workbench_render_build

    def render_then_change(*args, **kwargs):
        result = render(*args, **kwargs)
        fed["thermo_correction_fingerprint"] = "c" * 64
        return result

    api._report_workbench_render_build = render_then_change
    result = _publish(api, path, tmp_path / "reports", preview)
    assert not result["ok"] and result["stale_input"]
    assert result["artifact_status"] == "generated_unrecorded"
    assert result["publication_gate_status"] != "eligible"
    assert "autopilot_report" not in state["project"]
    assert not api.report_workbench_history(pid)["revisions"][0]["current"]


def test_changed_identity_after_preview_is_not_eligible(tmp_path):
    api, path, state, manifests = _workbench_api(tmp_path)
    pid = _project_id(api, path)
    request = _html_request(pid, requested_kind="final")
    request["spec"]["scope"]["configuration_ids"] = ["job-config"]
    preview = api.report_workbench_preview(pid, request)
    assert preview["ok"] and preview["validation"]["final_allowed"]
    _add_configuration(tmp_path, state, manifests, "job-config")
    result = _publish(api, path, tmp_path / "reports", preview)
    assert not result["ok"] and result["artifact_status"] == "stale_preview"
    assert result["publication_gate_status"] != "eligible"
    assert not state["saved"]


def test_unrequested_path_and_excluded_inputs_do_not_invalidate_scope(tmp_path):
    api, path, pid, state, manifests, request, fed = _path_api(tmp_path)
    _add_configuration(tmp_path, state, manifests, "job-second")
    request["spec"]["scope"]["configuration_ids"] = ["job-config"]
    request["spec"]["options"]["include_thermochemistry"] = False
    preview = api.report_workbench_preview(pid, request)
    assert preview["ok"], preview["error"]
    fed["thermo_correction_fingerprint"] = "d" * 64
    manifests[str(tmp_path / "second")]["inputs"]["sha256"]["POSCAR"] = "e" * 64
    api._proj_fed = lambda *_: pytest.fail("unrequested thermochemistry was read")
    assert _publish(api, path, tmp_path / "reports", preview)["ok"]
    assert api.proj_report_status(pid)["artifact_current"]
    manifests[str(tmp_path / "config")]["inputs"]["sha256"]["POSCAR"] = "e" * 64
    assert not api.proj_report_status(pid)["artifact_current"]
    assert not api.report_workbench_history(pid)["revisions"][0]["current"]


def test_path_audits_only_selected_configurations_and_redacts_source(tmp_path):
    api, path, pid, state, manifests, request, fed = _path_api(tmp_path)
    _add_configuration(tmp_path, state, manifests, "job-second")
    request["spec"]["scope"]["configuration_ids"] = ["job-config"]
    private = str(tmp_path / "private" / "OUTCAR")
    fed["warnings"] = [f"Frequency file missing at {private}"]
    observed = []

    def compute(project, summary):
        observed.append(list(project["members"]["configs"]))
        return copy.deepcopy(fed), None

    api._proj_fed = compute
    preview = api.report_workbench_preview(pid, request)
    assert preview["ok"], preview["error"]
    assert _publish(api, path, tmp_path / "reports", preview)["ok"]
    assert api.proj_report_status(pid)["artifact_current"]
    assert api.report_workbench_history(pid)["revisions"][0]["current"]
    assert observed and all(configs == [str(tmp_path / "config")] for configs in observed)
    assert len(state["project"]["members"]["configs"]) == 2
    assert private not in preview["html"]
    assert private not in json.dumps(preview, ensure_ascii=False).replace("\\\\", "\\")
    files = state["project"]["autopilot_report"]["files"]
    snapshot = json.loads(Path(files["contract_snapshot"]).read_text(encoding="utf-8"))
    assert all("locator" not in source for source in snapshot["sources"])
    assert str(tmp_path) not in json.dumps(snapshot, ensure_ascii=False).replace("\\\\", "\\")
    assert snapshot["payload"]["free_energy_path"]["u_l"] == 0.5


def test_row_source_cannot_override_another_registered_configuration_id(tmp_path):
    api, path, state, manifests = _workbench_api(tmp_path)
    pid = _project_id(api, path)
    _add_configuration(tmp_path, state, manifests, "job-second")
    state["summary"]["rows"][0]["configuration_id"] = "job-second"
    request = _html_request(pid, requested_kind="final")
    request["spec"]["scope"]["configuration_ids"] = ["job-config"]
    preview = api.report_workbench_preview(pid, request)
    assert not preview["ok"] and not preview["preview_id"]
    assert str(tmp_path) not in preview["error"]


def test_explicit_incompatible_method_cannot_be_upgraded_by_empty_messages(tmp_path):
    api, path, state, _ = _workbench_api(tmp_path)
    pid = _project_id(api, path)
    state["summary"]["rows"][0]["method_check"] = {"status": "incompatible"}
    state["summary"]["method_consistency"]["status"] = "incompatible"
    result = api.report_workbench_preview(pid, _html_request(pid, requested_kind="final"))
    assert result["ok"] and result["scientific_status"] == "diagnostic"
    assert not result["validation"]["final_allowed"]


def test_marker_replays_its_own_path_when_given_another_preview_summary(tmp_path):
    api, path, pid, state, _, request, fed = _path_api(tmp_path)
    scoped = api.report_workbench_preview(pid, request)
    assert _publish(api, path, tmp_path / "reports", scoped)["ok"]
    request["spec"]["options"]["include_thermochemistry"] = False
    other = api.report_workbench_preview(pid, request)
    summary = api._reports()._previews[other["preview_id"]].build["summary"]
    assert api._report_marker_current(state["project"], summary)
    fed["temperature_K"] = 350.0
    assert not api._report_marker_current(state["project"], summary)
    api._reports().close()
