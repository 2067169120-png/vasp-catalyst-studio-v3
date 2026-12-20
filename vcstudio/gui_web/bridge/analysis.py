"""分析偏好、能力、工作台快照及只读建议。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from collections.abc import Mapping

from .report_contract import _REACTION_REQUEST_SNAPSHOT_KEY


class AnalysisWorkbench:
    """分析偏好、能力、工作台快照及只读建议。"""
    # ── Phase D:分析配置工作台 API ───────────────────────────────────────
    _ANALYSIS_BOOTSTRAP_SCHEMA = 'vcstudio.analysis-workbench-bootstrap/v1'

    _ANALYSIS_PREVIEW_SCHEMA = 'vcstudio.analysis-workbench-preview/v1'

    _CATALYSIS_AUTHORING_BOOTSTRAP_API_SCHEMA = (
        'vcstudio.catalysis-authoring-bootstrap-api/v1')

    _CATALYSIS_ACTIVE_PREVIEW_API_SCHEMA = (
        'vcstudio.catalysis-active-network-preview-api/v1')

    _CATALYSIS_ACTIVE_CONFIRM_API_SCHEMA = (
        'vcstudio.catalysis-active-network-confirm-api/v1')

    _KINETICS_SPEC_PREVIEW_API_SCHEMA = (
        'vcstudio.kinetics-model-spec-preview-api/v1')

    _KINETICS_SPEC_CONFIRM_API_SCHEMA = (
        'vcstudio.kinetics-model-spec-confirm-api/v1')

    @classmethod
    def _analysis_workbench_public_value(cls, value):
        """Return a detached public projection without paths or credentials."""
        private_keys = {
            'path', 'project_path', 'root', 'dir', 'directory', 'locator',
            'source_job', 'secret', 'password', 'passwd', 'credential',
            'authorization', 'cookie', 'token', 'api_key', 'private_key',
        }
        if isinstance(value, os.PathLike):
            return '<local-path>'
        if isinstance(value, dict):
            result = {}
            for raw_key, item in value.items():
                key = str(raw_key)
                normalized = re.sub(r'[^a-z0-9]+', '_', key.lower()).strip('_')
                if (normalized in private_keys
                        or normalized.endswith(('_path', '_dir', '_directory',
                                                '_locator', '_secret', '_password',
                                                '_token', '_credential', '_cookie'))):
                    continue
                result[key] = cls._analysis_workbench_public_value(item)
            return result
        if isinstance(value, (list, tuple)):
            return [cls._analysis_workbench_public_value(item) for item in value]
        if isinstance(value, str):
            if re.search(
                    r'(?i)(?:\b(?:github_pat_|gh[opusr]_|sk-)[A-Za-z0-9_-]{12,}'
                    r'|\bBearer\s+\S+|-----BEGIN[^\r\n]{0,40}PRIVATE KEY-----'
                    r'|\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+)',
                    value):
                return '<redacted>'
            return cls._workspace_public_text(value, limit=4000)
        return cls._json_safe_report_result(value)

    @staticmethod
    def _analysis_workbench_path_key(path):
        return os.path.normcase(os.path.realpath(os.path.abspath(
            os.path.expanduser(str(path or '')))))

    def _analysis_workbench_project_index(self):
        """Resolve registry IDs to paths internally and return a path-free list."""
        snapshot = self._project_registry_snapshot()
        if snapshot['duplicate_ids']:
            raise RuntimeError('项目注册表存在重复 opaque project_id')
        return ({record['project_id']: record['path']
                 for record in snapshot['records']},
                copy.deepcopy(snapshot['public_rows']))

    @classmethod
    def _analysis_preferences_failure(cls, error, **extra):
        result = {
            'ok': False,
            'conflict': False,
            'revision': None,
            'preferences': None,
            'error': cls._analysis_workbench_public_value(str(error)),
        }
        result.update(extra)
        return result

    def analysis_preferences_read(self):
        try:
            return self._analysis_workbench_public_value(
                self._analysis_preferences().read())
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._analysis_preferences_failure(exc)

    def analysis_preferences_update(self, template, project_id,
                                    expected_revision, set_default=False):
        try:
            opaque_id = str(project_id or '').strip()
            index, _projects = self._analysis_workbench_project_index()
            if not opaque_id or opaque_id not in index:
                raise ValueError('project_id 不是服务端已知的 workspace opaque 身份')
            result = self._analysis_preferences().update(
                template, project_id=opaque_id,
                expected_revision=expected_revision,
                set_default=set_default)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._analysis_preferences_failure(exc, template=None)

    def analysis_preferences_delete(self, template_id, expected_revision):
        try:
            result = self._analysis_preferences().delete(
                template_id, expected_revision=expected_revision)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._analysis_preferences_failure(
                exc, deleted_template_id=None)

    def analysis_preferences_favorite(self, analysis_id, favorite,
                                      expected_revision):
        try:
            result = self._analysis_preferences().favorite(
                analysis_id, favorite=favorite,
                expected_revision=expected_revision)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._analysis_preferences_failure(exc)

    def analysis_preferences_set_default(self, analysis_id, template_id,
                                         expected_revision):
        try:
            result = self._analysis_preferences().set_default(
                analysis_id, template_id,
                expected_revision=expected_revision)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._analysis_preferences_failure(exc)

    def _analysis_workbench_current_project(self, context):
        project = context['project']
        members = self._project_member_dirs(project)
        return {
            'project_id': context['project_id'],
            'name': context['project_name'],
            'n_members': len(members),
            'n_done': sum(
                1 for member in members
                if ((self._manifest.load_manifest(member) or {}).get('state')
                    == 'DONE')),
        }

    @staticmethod
    def _analysis_workbench_reject_duplicate_ids(request):
        if not isinstance(request, dict):
            return
        raw = request.get('comparison_project_ids')
        if not isinstance(raw, (list, tuple)):
            return
        normalized = [str(item) for item in raw]
        if len(normalized) != len(set(normalized)):
            raise ValueError('comparison_project_ids 不得包含重复项目身份')

    @staticmethod
    def _analysis_workbench_unavailable_view(
            spec, reason, *, capability_status='unavailable', next_action=None):
        """Describe a registered capability without inventing parsed values."""
        message = str(reason or '该分析尚未接入实时解析器')
        payload = {
            'schema': 'vcstudio.analysis-view/v1',
            'analysis_id': spec.analysis_id,
            'spec': spec.to_dict(),
            'spec_sha256': spec.semantic_sha256,
            'scientific_status': 'unavailable',
            'capability_status': capability_status,
            'available': False,
            'rows': [],
            'missing': ([message] if capability_status == 'missing_prerequisite' else []),
            'blocking': [message],
            'warnings': [],
            'reason': message,
            'next_action': str(next_action or 'Complete the listed prerequisite and refresh.'),
            'denominator': {
                'available_results': 0,
                'visible_rows': 0,
            },
        }
        encoded = json.dumps(
            {'spec_sha256': spec.semantic_sha256,
             'scientific_status': 'unavailable', 'reason': message},
            ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8')
        payload['data_fingerprint'] = hashlib.sha256(encoded).hexdigest()
        return payload

    def _analysis_workbench_targets(self, context):
        """Resolve only server-ledger members and manifest-linked descendants."""
        from vcstudio.project.analysis_sources import resolve_project_targets

        try:
            ledger_entries = list(self._ledger.load_all())
        except Exception:                                 # noqa: BLE001 fail closed
            ledger_entries = []
        return resolve_project_targets(
            context['project'], ledger_entries,
            manifest_loader=self._manifest.load_manifest,
            opaque_id=lambda path, manifest: self._workspace_job_id(path, manifest),
        )

    @staticmethod
    def _analysis_workbench_parser_identities():
        from vcstudio import __version__
        from vcstudio.project import task_analysis

        routes = {
            'dos_pdos': ('vcstudio.project.task_analysis', 'analyze_dos'),
            'bands': ('vcstudio.project.bands', 'parse_bands'),
            'workfunction': ('vcstudio.project.workfunction', 'work_function'),
            'bader': ('vcstudio.project.task_analysis', 'analyze_bader'),
            'chgdiff': ('vcstudio.project.task_analysis', 'analyze_chgdiff'),
            'elf': ('vcstudio.project.elf', 'summarize_elfcar'),
        }
        route_callables = {
            'generic': 'analyze_vasp_outputs', 'freq': 'analyze_frequency',
            'aimd': 'analyze_aimd', 'neb': 'analyze_neb',
            'artifact': 'inspect_artifacts', 'dos': 'analyze_dos',
            'bader': 'analyze_bader', 'chgdiff': 'analyze_chgdiff',
            'elf': 'analyze_elf',
        }
        for task_key in task_analysis.capability_matrix():
            if task_key in routes:
                continue
            cap = task_analysis.capability(task_key)
            callable_name = route_callables.get(cap.get('route'))
            routes[task_key] = (
                'vcstudio.project.task_analysis' if callable_name else '',
                callable_name or '',
            )
        return {
            key: {'module': module, 'callable': callable_name,
                  'version': str(__version__) if module and callable_name else '',
                  'version_source': ('vcstudio.__version__'
                                     if module and callable_name else '')}
            for key, (module, callable_name) in routes.items()
        }

    @staticmethod
    def _analysis_workbench_method_evidence(target, source_snapshot=None):
        """Dispatch to a versioned adapter and retain strict method authority."""
        from vcstudio.project import energy_gate
        from vcstudio.project.calculation_reuse import build_scientific_fingerprint

        manifest = target.get('manifest') or {}
        inputs = manifest.get('inputs') or {}
        engine = str(inputs.get('engine') or 'unknown').strip().lower() or 'unknown'
        if engine != 'vasp':
            # inputs.method and inputs.method_fingerprint are user-editable
            # descriptions, not independently reconstructed evidence.  Until
            # an engine-specific adapter is registered, they cannot create a
            # verified scientific cohort.
            return {
                'status': 'unverified', 'engine': engine, 'schema': '',
                'fingerprint': {}, 'adapter': None,
                'missing': [
                    f'no versioned server method adapter is registered for {engine}'],
            }
        arguments = (
            target['path'], manifest, str(target.get('source_id') or 'job'))
        record = (energy_gate.method_record(*arguments, source_snapshot=source_snapshot)
                  if source_snapshot is not None else
                  energy_gate.method_record(*arguments))
        required = ('functional', 'dispersion', 'encut', 'spin',
                    'u_values', 'u_by_element', 'element_order',
                    'kpoints_scheme', 'potcar_ids')
        missing = [key for key in required if not record['known'].get(key)]
        warnings = list(record.get('evidence_warnings') or [])
        strict = build_scientific_fingerprint(target['path'])
        components = strict.get('components') or {}
        strict_missing = list(strict.get('missing') or [])
        strict_integrity = list(strict.get('integrity_issues') or [])
        closure_record = inputs.get('input_closure') or {}
        binding_issues = []
        if source_snapshot is None:
            binding_issues.append('analysis source snapshot binding is unavailable')
        else:
            manifest_file = source_snapshot.file('job.yaml') or {}
            if strict.get('manifest_sha256') != manifest_file.get('sha256'):
                binding_issues.append('strict fingerprint manifest binding differs from analysis snapshot')
            closure_files = (closure_record.get('files')
                             if isinstance(closure_record, dict) else {})
            if not isinstance(closure_files, dict) or not closure_files:
                binding_issues.append('recorded scientific input closure is unavailable')
            else:
                for name, expected in closure_files.items():
                    current = source_snapshot.file(str(name)) or {}
                    if current.get('sha256') != str(expected or '').strip().lower():
                        binding_issues.append(
                            'strict fingerprint closure binding differs from analysis snapshot')
                        break
        task_values = ((components.get('task') or {}).get('values') or {})
        recipe = task_values.get('method_recipe') or {}
        environment_component = components.get('environment') or {}
        environment = environment_component.get('values') or {}
        evidence = environment.get('evidence') or {}
        build_identity = str(environment.get('build_identity') or '')
        strict_status = (
            'complete' if strict.get('status') == 'complete'
            and not binding_issues else 'incomplete')
        strict_authority = {
            'schema': strict.get('schema'),
            'status': strict_status,
            'fingerprint_sha256': strict.get('digest'),
            'input_closure': {
                'schema': closure_record.get('schema'),
                'status': closure_record.get('status'),
                'component_sha256': (
                    (components.get('input_closure') or {}).get('sha256')),
            },
            'method_recipe': {
                key: recipe.get(key) for key in (
                    'schema', 'authority', 'semantic_sha256')
            },
            'execution_environment': {
                'schema': environment.get('schema'),
                'authority': environment.get('authority'),
                'engine': environment.get('engine'),
                'vasp_version': environment.get('vasp_version'),
                'build_identity_sha256': (
                    hashlib.sha256(build_identity.encode('utf-8')).hexdigest()
                    if build_identity else None),
                'evidence_kind': evidence.get('kind'),
                'evidence_sha256': evidence.get('sha256'),
                'component_sha256': environment_component.get('sha256'),
            },
            'missing': (
                ['strict fingerprint requirements are incomplete']
                if strict_missing else []),
            'integrity_issues': (
                ['strict fingerprint integrity validation failed']
                if strict_integrity else []),
            'binding_issues': binding_issues,
        }
        schema = 'vcstudio.method-fingerprint/vasp/v1'
        u_by_element = record.get('u_by_element')
        u_by_element = u_by_element if isinstance(u_by_element, dict) else {}
        identity = copy.deepcopy(record.get('fingerprint') or {})
        identity['element_order'] = [
            str(element) for element in record.get('element_order') or []]
        identity['u_by_element'] = copy.deepcopy(u_by_element)
        return {
            'status': 'verified' if not missing and not warnings else 'unverified',
            'engine': 'vasp', 'schema': schema,
            'fingerprint': {
                'schema': schema,
                'identity': identity,
            },
            'adapter': 'vcstudio.energy_gate.method_record/vasp/v1',
            'missing': missing, 'warnings': warnings,
            'strict_authority': strict_authority,
        }

    def _analysis_workbench_reaction_projection(self, context):
        """Read one immutable projection through the canonical-domain adapter."""
        source = self._reaction_domain_source
        if source is None:
            return None
        if isinstance(source, Mapping):
            projection = source
        else:
            supports_snapshot, validated = (
                self._analysis_workbench_validated_reaction(context))
            if supports_snapshot:
                if validated is None:
                    projection = None
                else:
                    detach = getattr(validated, 'detached_projection', None)
                    projection = (detach() if callable(detach)
                                  else getattr(validated, 'projection', None))
            elif hasattr(source, 'for_project'):
                projection = source.for_project(
                    self._analysis_workbench_private_context(context))
            elif hasattr(source, 'load_reaction_projection'):
                projection = source.load_reaction_projection(
                    project_id=context['project_id'], project=context['project'])
            elif callable(source):
                projection = source(
                    project_id=context['project_id'], project=context['project'])
            else:
                raise TypeError(
                    'reaction_domain_source must be a Mapping, callable, or '
                    'ReactionDomainSource')
        if projection is None:
            return None
        if not isinstance(projection, Mapping):
            raise TypeError('canonical reaction projection must be an object')
        return copy.deepcopy(dict(projection))

    @staticmethod
    def _analysis_workbench_private_context(context):
        """Detach only the private project fields accepted by server adapters."""
        return {
            key: copy.deepcopy(context[key])
            for key in (
                'project_id', 'project_path', 'project_root', 'project')
            if key in context
        }

    def _analysis_workbench_validated_reaction(self, context):
        """Freeze at most one validated reaction snapshot on this request context."""
        if _REACTION_REQUEST_SNAPSHOT_KEY in context:
            return True, context[_REACTION_REQUEST_SNAPSHOT_KEY]
        source = self._reaction_domain_source
        loader = getattr(source, 'validated_for_project', None)
        if not callable(loader):
            return False, None
        validated = loader(self._analysis_workbench_private_context(context))
        # ``None`` is deliberately cached: an unavailable authority must not be
        # retried later in the same response and observed at another generation.
        context[_REACTION_REQUEST_SNAPSHOT_KEY] = validated
        return True, validated

    def _analysis_workbench_property_results(self, kind, targets):
        """Run calculators from manifest-bound server operands only."""
        by_key = {target['path_key']: target for target in targets}
        by_id = {str(target['source_id']): target for target in targets}

        def resolve(value):
            if not value:
                return None
            return by_id.get(str(value)) or by_key.get(
                self._analysis_workbench_path_key(value))

        if kind == 'vaspsol':
            from vcstudio.project import vaspsol

            pairs = {}
            for target in targets:
                manifest = target.get('manifest') or {}
                meta = manifest.get('vaspsol') or (manifest.get('inputs') or {}).get('vaspsol') or {}
                pair_id = str(meta.get('pair_id') or '')
                role = str(meta.get('role') or '')
                if target.get('task_type') == 'vaspsol' and pair_id and role in {'vacuum', 'solvent'}:
                    pairs.setdefault(pair_id, {})[role] = target
            results = []
            for pair in pairs.values():
                if set(pair) != {'vacuum', 'solvent'}:
                    continue
                source_ids = [pair['vacuum']['source_id'], pair['solvent']['source_id']]
                try:
                    result = vaspsol.analyze_pair(
                        pair['vacuum']['path'], pair['solvent']['path'])
                    results.append({
                        'ok': True, 'source_ids': source_ids,
                        'solvation_energy_eV': result['solvation_energy_eV'],
                        'e_vacuum_eV': result['e_vacuum_eV'],
                        'e_solvent_eV': result['e_solvent_eV'],
                        'eb_k': result.get('eb_k'),
                        'patch_evidence': result.get('patch_evidence'),
                        'method_signature': result.get('method_signature'),
                        'hashes': result.get('hashes'),
                        'parser_module': 'vcstudio.project.vaspsol',
                        'parser_callable': 'analyze_pair',
                        'summary': 'VASPsol solvent minus vacuum energy.',
                    })
                except Exception as exc:                  # noqa: BLE001 fail closed
                    results.append({'ok': False, 'source_ids': source_ids,
                                    'error': str(exc)})
            return results

        results = []
        for owner in targets:
            if owner.get('task_type') != kind:
                continue
            manifest = owner.get('manifest') or {}
            inputs = manifest.get('inputs') or {}
            operands = inputs.get('analysis_operands') or inputs.get('operands') or {}
            if not isinstance(operands, dict):
                operands = {}
            if kind == 'surface_energy':
                slab = resolve(operands.get('slab_job'))
                bulk = resolve(operands.get('bulk_job'))
                if not slab or not bulk:
                    results.append({'ok': False, 'source_ids': [owner['source_id']],
                                    'error': 'surface-energy manifest lacks resolved slab_job/bulk_job operands'})
                    continue
                result = self._surface_energy_calc(
                    slab['path'], bulk['path'], write_report=False)
                results.append({
                    **dict(result or {}),
                    'source_ids': [owner['source_id'], slab['source_id'], bulk['source_id']],
                    'parser_module': 'vcstudio.project.surface_energy',
                    'parser_callable': 'surface_energy',
                    'summary': (result or {}).get('note') or (result or {}).get('error'),
                })
                continue

            sac = resolve(operands.get('sac_job'))
            substrate = resolve(operands.get('substrate_job'))
            atom_jobs = operands.get('atom_energy_jobs') or {}
            chemical_jobs = operands.get('chemical_potential_jobs') or {}
            if not sac or not substrate or not isinstance(atom_jobs, dict) or not isinstance(chemical_jobs, dict):
                results.append({'ok': False, 'source_ids': [owner['source_id']],
                                'error': 'formation/binding manifest lacks resolved SAC/reference operands'})
                continue
            atom_targets = {key: resolve(value) for key, value in atom_jobs.items()}
            chemical_targets = {key: resolve(value) for key, value in chemical_jobs.items()}
            referenced = [sac, substrate, *atom_targets.values(), *chemical_targets.values()]
            if any(target is None for target in referenced):
                results.append({'ok': False, 'source_ids': [owner['source_id']],
                                'error': 'formation/binding manifest references a job outside the project ledger chain'})
                continue
            try:
                from vcstudio.project import energy_gate

                records, energies = [], {}
                for target in referenced:
                    energy, source_manifest, _notes = energy_gate.validate_done_energy(
                        target['path'], target['source_id'], self._manifest)
                    records.append(energy_gate.method_record(
                        target['path'], source_manifest, target['source_id']))
                    energies[target['source_id']] = energy
                method = energy_gate.compare_methods(records, require_same_kpoints=False)
                if method['status'] != 'verified':
                    raise ValueError('formation/binding method evidence is not verified: ' +
                                     '; '.join(method['issues'] + method['warnings']))
                atom_energies = {
                    key: energies[target['source_id']]
                    for key, target in atom_targets.items()
                }
                chem_pots = {
                    key: energies[target['source_id']]
                    for key, target in chemical_targets.items()
                }
                result = self._formation_binding_calc(
                    sac['path'], substrate['path'], atom_energies, chem_pots,
                    write_report=False)
                results.append({
                    **dict(result or {}), 'method_check_all_operands': method,
                    'binding_energy_eV': (result or {}).get('binding_energy'),
                    'formation_energy_eV': (result or {}).get('formation_energy'),
                    'source_ids': [owner['source_id'], *energies],
                    'parser_module': 'vcstudio.project.references',
                    'parser_callable': 'binding_energy/formation_energy',
                    'summary': (result or {}).get('stability_note') or (result or {}).get('error'),
                })
            except Exception as exc:                      # noqa: BLE001 fail closed
                results.append({'ok': False, 'source_ids': [owner['source_id']],
                                'error': str(exc)})
        return results

    def _analysis_workbench_validation_result(self, context):
        """Load one current server-authored ValidationResult sidecar."""
        from vcstudio.project.report_contracts import ValidationResult

        project = context['project']
        marker = project.get('autopilot_report')
        if not isinstance(marker, dict):
            return None, 'No registered report ValidationResult is available.'
        try:
            summary = self._adsorption.delta_e_rows(project)
            if not self._report_marker_current(project, summary):
                return None, 'The registered report validation is stale for current project evidence.'
            files = marker.get('files') or {}
            if not isinstance(files, dict):
                return None, 'The registered report marker has no validated contract files.'
            path = str(files.get('contract_validation') or '')
            if not path or not os.path.isfile(path):
                return None, 'The registered ValidationResult sidecar is unavailable.'
            with open(path, 'r', encoding='utf-8') as handle:
                validation = ValidationResult.from_mapping(json.load(handle))
            refs = marker.get('contracts') or {}
            expected = str((refs.get('validation') or {}).get('sha256') or '')
            if not expected or expected != validation.semantic_sha256:
                return None, 'ValidationResult does not match the registered contract hash.'
            return validation, None
        except Exception as exc:                          # noqa: BLE001 fail closed
            return None, f'ValidationResult could not be revalidated: {exc}'

    def _analysis_workbench_next_calculation(self, context, view):
        from vcstudio.project.next_calculation import build_recommendations

        validation, reason = self._analysis_workbench_validation_result(context)
        return build_recommendations(
            view, validation, validation_error=reason)

    def _kinetics_projection(self, context):
        """Load one server-owned frozen projection; never use browser facts."""
        provider = self._kinetics_projection_provider
        if provider is None:
            return None
        private_context = self._analysis_workbench_private_context(context)
        supports_snapshot, validated = (
            self._analysis_workbench_validated_reaction(context))
        shared_resolver = getattr(provider, 'for_project_with_reaction', None)
        resolver = getattr(provider, 'for_project', None)
        if supports_snapshot and callable(shared_resolver):
            value = shared_resolver(
                private_context, validated_reaction=validated)
        else:
            value = (resolver(private_context) if callable(resolver)
                     else provider(private_context))
        if value is None:
            return None
        from vcstudio.project import kinetics

        # Materialize one deep-copied, evidence-resolved snapshot.  This is an
        # ephemeral Protocol value, never a second persistent reaction DTO.
        return kinetics.canonicalize_kinetics_input(value)

    def _kinetics_tool(self):
        from vcstudio.external import catmap_adapter

        paths = self._tool_paths()
        return catmap_adapter.inspect_tool_path(
            paths.get('catmap'), version=(paths.get('catmap_version') or None))

    @staticmethod
    def _kinetics_expected_adapter(manifest):
        tool = manifest.get('tool') or {}
        digest = tool.get('sha256')
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('confirmed CatMAP export has no frozen tool hash')
        adapter = manifest.get('adapter') or {}
        return {
            'id': adapter.get('id'), 'version': adapter.get('version'),
            'tool_version': tool.get('version'),
            'tool_sha256': digest,
        }

    @staticmethod
    def _kinetics_tool_matches(manifest, configured_tool):
        frozen = manifest.get('tool') or {}
        return bool(
            configured_tool.get('available') is True
            and frozen.get('available') is True
            and configured_tool.get('sha256') == frozen.get('sha256')
            and configured_tool.get('version') == frozen.get('version'))

    def _kinetics_view(self, context, spec, network):
        from vcstudio.external import catmap_adapter
        from vcstudio.project import kinetics, kinetics_store
        from vcstudio.project.analysis_views import build_kinetic_view

        audit = kinetics.audit_network(network)
        configured_tool = self._kinetics_tool()
        frozen_tool = configured_tool
        tool_identity_matches = None
        stored = None
        result_error = None
        if audit.get('input_sha256'):
            try:
                manifest = catmap_adapter.load_confirmed_manifest(
                    context['project_root'], audit['input_sha256'])
                frozen_tool = copy.deepcopy(manifest.get('tool') or {})
                tool_identity_matches = self._kinetics_tool_matches(
                    manifest, configured_tool)
                if not tool_identity_matches:
                    result_error = (
                        'Configured CatMAP identity does not match the confirmed '
                        'export; create and confirm a new preview.')
                else:
                    stored = kinetics_store.load_result(
                        context['project_root'], network,
                        expected_adapter=self._kinetics_expected_adapter(manifest),
                        confirmed_export_sha256=manifest[
                            'selected_export_sha256'])
            except catmap_adapter.CatmapAdapterError as exc:
                # A missing export is expected before the first confirmation;
                # a tampered export remains unavailable and visible as a warning.
                if 'unavailable' not in str(exc).lower():
                    result_error = str(exc)
            except Exception as exc:                    # noqa: BLE001 fail closed
                result_error = str(exc)
        normalized = stored.get('normalized') if isinstance(stored, dict) else None
        view = build_kinetic_view(
            network, audit, normalized, frozen_tool, spec,
            configured_tool=configured_tool,
            tool_identity_matches=tool_identity_matches)
        if result_error:
            view['warnings'] = list(view.get('warnings') or []) + [
                f'Imported kinetic result could not be revalidated: {result_error}']
            view['available'] = False
            view['reason_codes'] = list(dict.fromkeys([
                *(view.get('reason_codes') or []),
                *(['CONFIGURED_TOOL_CHANGED']
                  if tool_identity_matches is False else []),
                'RESULT_REVALIDATION_FAILED']))
        return view

    def _analysis_workbench_capability_cards(self, context, projects, selected_view):
        """Project-specific activation states for every registry card."""
        targets = self._analysis_workbench_targets(context)
        task_types = {str(target.get('task_type') or '') for target in targets}
        project = context['project']
        preparation = project.get('preparation')
        mode = str(project.get('work_mode') or
                   (preparation.get('work_mode') if isinstance(preparation, dict) else '')
                   or '').strip().lower()
        charge_status = 'missing_prerequisite'
        if task_types & {'bader', 'chgdiff'}:
            charge_status = 'available'
        elif 'elf' in task_types:
            elf_targets = [target for target in targets if target.get('task_type') == 'elf']
            elf_ready = [target for target in elf_targets
                         if target.get('state') == 'DONE'
                         and os.path.isfile(os.path.join(target['path'], 'ELFCAR'))]
            if elf_ready:
                charge_status = (
                    'available' if any(
                        self._analysis_workbench_method_evidence(target).get('status') ==
                        'verified' for target in elf_ready)
                    else 'unavailable')
        selected_id = str((selected_view or {}).get('analysis_id') or '')
        selected_status = str((selected_view or {}).get('capability_status') or '')
        if mode == 'lis':
            free_energy_status = 'available'
        elif selected_id == 'free-energy-path' and selected_status:
            # The selected view has already consumed and validated the provider.
            # Reuse that result so stateful/read-once adapters are not invoked twice.
            free_energy_status = selected_status
        elif self._reaction_domain_source is None:
            free_energy_status = 'mode_mismatch'
        else:
            try:
                free_energy_status = (
                    'available'
                    if self._analysis_workbench_reaction_projection(context) is not None
                    else 'missing_prerequisite')
            except Exception:                           # noqa: BLE001 capability is fail closed
                free_energy_status = 'unavailable'
        if selected_id == 'kinetic-dashboard' and selected_status:
            # The selected view already consumed and audited the provider.
            # Preserve read-once/stateful providers and avoid a second snapshot.
            kinetics_status = selected_status
        else:
            try:
                kinetics_status = (
                    'available' if self._kinetics_projection(context) is not None
                    else 'missing_prerequisite')
            except Exception:                           # noqa: BLE001 fail closed
                kinetics_status = 'unavailable'
        states = {
            'adsorption-energy': (
                'available' if self._project_member_dirs(project) else 'missing_prerequisite'),
            'free-energy-path': free_energy_status,
            'neb-path': (
                'available' if 'neb' in task_types else 'missing_prerequisite'),
            'convergence-scan': (
                'available' if task_types & {
                    'conv_scan', 'conv_encut', 'conv_kmesh',
                    'conv_vacuum', 'conv_thickness'} else 'missing_prerequisite'),
            'aimd-diagnostics': (
                'available' if 'aimd' in task_types else 'missing_prerequisite'),
            'kinetic-dashboard': kinetics_status,
            'task-results': ('available' if targets else 'missing_prerequisite'),
            'electronic-structure': (
                'available' if task_types & {'dos_pdos', 'bands', 'workfunction'}
                else 'missing_prerequisite'),
            'charge-wavefunction': charge_status,
            'multi-project-comparison': (
                'available' if len(projects) >= 2 else 'missing_prerequisite'),
            'property-calculators': (
                'available' if task_types & {'surface_energy', 'formation_binding', 'vaspsol'}
                else 'missing_prerequisite'),
        }
        if selected_id and selected_status:
            states[selected_id] = selected_status
        actions = {
            'available': 'Open this analysis and inspect its server-finalized evidence.',
            'missing_prerequisite': 'Create or complete the required registered job, then refresh.',
            'mode_mismatch': 'Switch to the required explicit project mode, then refresh.',
            'not_implemented': 'Use a registered quantitative parser; artifact presence alone is not a result.',
            'unavailable': 'Restore the parser/version dependency, then refresh.',
        }
        return {
            analysis_id: {'status': status, 'activatable': status == 'available',
                          'next_action': actions[status]}
            for analysis_id, status in states.items()
        }

    def _analysis_workbench_build(self, path, request=None, *,
                                  default_analysis_id='adsorption-energy'):
        from vcstudio.project.analysis_registry import normalize_analysis_request
        from vcstudio.project.analysis_sources import (
            build_property_view,
            build_task_analysis_view,
        )
        from vcstudio.project.analysis_views import (
            build_adsorption_view,
            build_aimd_analysis_view,
            build_comparison_view,
            build_convergence_analysis_view,
            build_free_energy_view,
            build_neb_analysis_view,
        )
        context = self._report_workbench_project_context(path)
        prepared = {} if request is None else copy.deepcopy(request)
        if not isinstance(prepared, dict):
            raise TypeError('analysis request 必须为对象')
        self._analysis_workbench_reject_duplicate_ids(prepared)
        spec = normalize_analysis_request(
            prepared,
            project_id=context['project_id'],
            default_analysis_id=default_analysis_id,
        )
        if spec.analysis_id == 'adsorption-energy':
            from vcstudio.project.report_contracts import ReportSpec

            identity_spec = ReportSpec(
                requested_kind='diagnostic', formats=('html',),
                scope={
                    'kind': 'project',
                    'project_ids': [context['project_id']],
                    'job_ids': [], 'species': [], 'configuration_ids': [],
                    'stable_only': False, 'include_failed': True,
                })
            summary = self._report_workbench_scope_summary(
                context, self._adsorption.delta_e_rows(context['project']),
                identity_spec)
            view = build_adsorption_view(summary, spec)
        elif spec.analysis_id == 'multi-project-comparison':
            comparison_ids = list(spec.comparison_project_ids)
            if len(comparison_ids) < 2:
                raise ValueError('多项目比较至少需要两个不同的项目身份')
            if len(comparison_ids) != len(set(comparison_ids)):
                raise ValueError('多项目比较不得包含重复项目身份')
            index, _safe_projects = self._analysis_workbench_project_index()
            unresolved = [item for item in comparison_ids if item not in index]
            if unresolved:
                raise ValueError(
                    '无法从项目注册表解析 comparison_project_ids：'
                    + '、'.join(unresolved))
            current_registry_path = index.get(context['project_id'])
            if (not current_registry_path
                    or self._analysis_workbench_path_key(current_registry_path)
                    != self._analysis_workbench_path_key(context['project_path'])):
                raise ValueError('当前项目与项目注册表 opaque 身份绑定不一致')
            paths = [index[item] for item in comparison_ids]
            items = self._comparison_items(paths)
            if len(items) != len(comparison_ids):
                raise RuntimeError('比较项目解析数量与冻结 spec 不一致')
            resolved_items = []
            for project_id, item in zip(comparison_ids, items):
                if not isinstance(item, dict) or item.get('project') is None:
                    raise ValueError(f'比较项目不可解析：{project_id}')
                resolved = copy.deepcopy(item)
                resolved['project_id'] = project_id
                resolved_items.append(resolved)
            view = build_comparison_view(resolved_items, spec)
        elif spec.analysis_id == 'free-energy-path':
            project = context['project']
            projection = self._analysis_workbench_reaction_projection(context)
            if projection is not None:
                from vcstudio.project.reaction_workbench import (
                    build_reaction_workbench_view,
                )

                view = build_reaction_workbench_view(
                    projection, project_id=context['project_id'],
                    conditions=dict(spec.conditions), precision=spec.precision)
                view['spec'] = spec.to_dict()
                view['spec_sha256'] = spec.semantic_sha256
                view['capability_status'] = 'available'
            else:
                preparation = project.get('preparation')
                declared_mode = str(
                    project.get('work_mode') or
                    (preparation.get('work_mode')
                     if isinstance(preparation, dict) else '') or '').strip().lower()
                if declared_mode != 'lis':
                    view = self._analysis_workbench_unavailable_view(
                        spec,
                        '没有 canonical reaction-domain projection；不会从目录名或旧预设推断反应网络',
                        capability_status='missing_prerequisite',
                        next_action='绑定 canonical Surface/State/ElementaryStep/evidence projection 后刷新。')
                else:
                    summary = self._adsorption.delta_e_rows(project)
                    fed, fed_reason = self._proj_fed(project, summary)
                    frozen = {
                        'result': copy.deepcopy(fed),
                        'missing': ([str(fed_reason)] if fed_reason else []),
                        'method_consistency': copy.deepcopy(
                            (summary or {}).get('method_consistency') or {}),
                    }
                    view = build_free_energy_view(frozen, spec)
        elif spec.analysis_id == 'kinetic-dashboard':
            network = self._kinetics_projection(context)
            if network is None:
                view = self._analysis_workbench_unavailable_view(
                    spec,
                    'No server-owned frozen reaction/thermochemistry projection is available.',
                    capability_status='missing_prerequisite',
                    next_action=(
                        'Freeze the canonical Reaction Map/Catalysis Model projection, '
                        'then refresh the dashboard.'))
            else:
                view = self._kinetics_view(context, spec, network)
        elif spec.analysis_id in {
                'electronic-structure', 'charge-wavefunction', 'task-results'}:
            targets = self._analysis_workbench_targets(context)
            view = build_task_analysis_view(
                spec, targets,
                runner=lambda target_path, kind: self.analyze_task(
                    target_path, kind=kind),
                parser_identities=self._analysis_workbench_parser_identities(),
                method_evidence=self._analysis_workbench_method_evidence,
            )
        elif spec.analysis_id in {
                'neb-path', 'convergence-scan', 'aimd-diagnostics'}:
            targets = self._analysis_workbench_targets(context)
            builders = {
                'neb-path': build_neb_analysis_view,
                'convergence-scan': build_convergence_analysis_view,
                'aimd-diagnostics': build_aimd_analysis_view,
            }
            view = builders[spec.analysis_id](
                spec, targets,
                method_evidence=self._analysis_workbench_method_evidence,
            )
        elif spec.analysis_id == 'property-calculators':
            from vcstudio import __version__

            targets = self._analysis_workbench_targets(context)
            view = build_property_view(
                spec, targets,
                runner=self._analysis_workbench_property_results,
                parser_version=str(__version__),
            )
        else:
            view = self._analysis_workbench_unavailable_view(
                spec, f'分析 {spec.analysis_id} 已注册，但实时解析器尚未接入')
        view = dict(view)
        view['next_calculation'] = self._analysis_workbench_next_calculation(
            context, view)
        return context, spec, view

    def analysis_workbench_catalog(self):
        try:
            from vcstudio.project.analysis_registry import analysis_catalog

            catalog = self._analysis_workbench_public_value(analysis_catalog())
            return {'ok': True, **catalog, 'error': None}
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False, 'schema': 'vcstudio.analysis-catalog/v1',
                'analyses': [], 'categories': [], 'task_capabilities': [],
                'view_templates': [],
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def _analysis_workbench_project_path(self, project_id):
        return self._analysis_workbench_project_record(project_id)['path']

    def _analysis_workbench_project_record(self, project_id):
        return self._resolve_project_id(project_id)

    @classmethod
    def _analysis_workbench_identity_failure(cls, *, field):
        """Return a stable, locator-free invalid-identity response."""
        return {
            'ok': False, 'schema': cls._ANALYSIS_PREVIEW_SCHEMA,
            'project_id': None, 'spec': None, 'view': None,
            'error_code': 'invalid_project_identity', 'error_field': field,
            'error': f'{field} must contain registered opaque project identities.',
        }

    def analysis_workbench_preview(self, project_id, request=None):
        try:
            record = self._analysis_workbench_project_record(project_id)
        except (LookupError, ValueError):
            return self._analysis_workbench_identity_failure(field='project_id')
        try:
            records = self._project_records_for_request(record, request)
        except (LookupError, ValueError):
            field = ('comparison_project_ids' if isinstance(request, dict)
                     and isinstance(request.get('comparison_project_ids'),
                                    (list, tuple)) else 'project_ids')
            return self._analysis_workbench_identity_failure(field=field)

        try:

            def build():
                context, spec, view = self._analysis_workbench_build(
                    record['path'], request)
                return self._analysis_workbench_public_value({
                    'ok': True, 'schema': self._ANALYSIS_PREVIEW_SCHEMA,
                    'project_id': context['project_id'], 'spec': spec.to_dict(),
                    'view': view, 'error': None,
                })

            return self._call_with_project_bindings(records, build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False, 'schema': self._ANALYSIS_PREVIEW_SCHEMA,
                'project_id': None, 'spec': None, 'view': None,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def analysis_workbench_next_intent(
            self, project_id, request, recommendation_id, confirmed=False):
        """Create a non-executable draft; this seam never calls submission APIs."""
        try:
            from vcstudio.project.next_calculation import draft_intent

            record = self._analysis_workbench_project_record(project_id)
            records = self._project_records_for_request(record, request)

            def build():
                context, _spec, view = self._analysis_workbench_build(
                    record['path'], request)
                recommendations = view.get('next_calculation') or {}
                draft = draft_intent(
                    recommendations, str(recommendation_id or ''),
                    confirmed=confirmed is True)
                return self._analysis_workbench_public_value({
                    'ok': True, 'project_id': context['project_id'],
                    'draft': draft, 'error': None,
                })

            return self._call_with_project_bindings(records, build)
        except Exception as exc:                          # noqa: BLE001 public bridge
            return {
                'ok': False, 'project_id': None, 'draft': None,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def analysis_workbench_bootstrap(self, project_id, analysis_id=None):
        try:
            from vcstudio.project.analysis_registry import get_analysis

            selected_analysis = str(analysis_id or 'adsorption-energy').strip()
            get_analysis(selected_analysis)
            anchor = self._analysis_workbench_project_record(project_id)
            records = self._project_records_for_request(
                anchor, include_registry=(
                    selected_analysis == 'multi-project-comparison'))

            def build():
                path = anchor['path']
                context = self._report_workbench_project_context(path)
                index, projects = self._analysis_workbench_project_index()
                request = {'analysis_id': selected_analysis}
                if selected_analysis == 'multi-project-comparison':
                    if context['project_id'] not in index:
                        raise ValueError(
                            '当前项目不在项目注册表中，不能建立多项目比较')
                    other_ids = [
                        item['project_id'] for item in projects
                        if item['project_id'] != context['project_id']]
                    if not other_ids:
                        raise ValueError('多项目比较至少需要两个可解析项目')
                    request['comparison_project_ids'] = [
                        context['project_id'], other_ids[0]]
                built_context, spec, view = self._analysis_workbench_build(
                    path, request, default_analysis_id=selected_analysis)
                catalog_result = self.analysis_workbench_catalog()
                if catalog_result.get('ok') is not True:
                    raise RuntimeError(
                        catalog_result.get('error') or '分析目录不可用')
                catalog = {
                    key: value for key, value in catalog_result.items()
                    if key not in {'ok', 'error'}
                }
                cards = self._analysis_workbench_capability_cards(
                    built_context, projects, view)
                for item in catalog.get('analyses') or []:
                    card = cards.get(str(item.get('id') or ''), {})
                    item['capability_status'] = card.get(
                        'status', 'unavailable')
                    item['activatable'] = card.get('activatable') is True
                    item['next_action'] = str(
                        card.get('next_action') or item.get('next_action') or '')
                preferences = self.analysis_preferences_read()
                return self._analysis_workbench_public_value({
                    'ok': True, 'schema': self._ANALYSIS_BOOTSTRAP_SCHEMA,
                    'project_id': built_context['project_id'],
                    'project': self._analysis_workbench_current_project(
                        built_context),
                    'catalog': catalog, 'default_spec': spec.to_dict(),
                    'projects': projects, 'view': view, 'error': None,
                    'preferences': preferences,
                    'preference_revision': preferences.get('revision'),
                })

            return self._call_with_project_bindings(records, build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False, 'schema': self._ANALYSIS_BOOTSTRAP_SCHEMA,
                'project_id': None, 'project': None, 'catalog': None,
                'default_spec': None, 'projects': [], 'view': None,
                'preferences': None, 'preference_revision': None,
                'error': self._analysis_workbench_public_value(str(exc)),
            }
