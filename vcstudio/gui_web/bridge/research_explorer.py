"""研究浏览器的证据解析、索引、查询与保存视图。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile

from vcstudio.shared.digests import sha256_file as _sha256_file

from .services import service_initializer


class ResearchExplorer:
    """研究浏览器的证据解析、索引、查询与保存视图。"""
    @service_initializer
    def _research_index(self):
        if self._research_index_service is None:
            from vcstudio.project.research_explorer import ResearchIndexService

            self._research_index_service = ResearchIndexService()
        return self._research_index_service

    @service_initializer
    def _research_views(self):
        if self._research_view_store is None:
            from vcstudio.project.research_views import ResearchViewStore

            self._research_view_store = ResearchViewStore()
        return self._research_view_store

    def _research_authority(self):
        from vcstudio.project.research_explorer import MAX_PUBLIC_FAILURES

        snapshot = self._research_registry_snapshot()
        failures = copy.deepcopy(snapshot['failures'])
        failures.extend({
            'project_ref': f'ambiguous-project-{index}',
            'code': 'duplicate_project_id',
            'message': 'Registered project identity is ambiguous.',
        } for index, _project_id in enumerate(
            sorted(snapshot['duplicate_ids']), start=1))
        records = [
            record for record in snapshot['records']
            if record['project_id'] not in snapshot['duplicate_ids']
        ]
        source_rows, source_failures, authority_snapshot = (
            self._research_source_version(records, snapshot))
        failures.extend(source_failures)
        bounded = []
        seen = set()
        for item in failures:
            key = (str(item.get('project_ref') or 'registry'),
                   str(item.get('code') or 'unavailable'))
            if key in seen:
                continue
            seen.add(key)
            bounded.append(item)
            if len(bounded) >= MAX_PUBLIC_FAILURES:
                break
        source_version = {
            'registry_state': snapshot.get('registry_state') or 'unknown',
            'files': source_rows,
        }
        return snapshot, records, bounded, source_version, authority_snapshot

    @staticmethod
    def _research_report_revision_id(project):
        marker = project.get('autopilot_report') if isinstance(project, dict) else None
        if not isinstance(marker, dict):
            return ''
        revision = marker.get('revision')
        revision = revision if isinstance(revision, dict) else {}
        return str(marker.get('revision_id') or revision.get('revision_id') or '').strip()

    def _research_frozen_snapshot_context(self, target, authority):
        """Revalidate one frozen report exclusively from captured immutable bytes."""
        from vcstudio.project.report_contracts import (
            ReportSnapshot,
            ReportSpec,
            ValidationResult,
            validate_bindings,
        )
        from vcstudio.project.report_insights import FrozenRevision
        from vcstudio.project.report_service import _validated_history_bundle

        project_id = str(target.get('project_id') or '')
        frozen = authority.get('report_entries', {}).get(project_id)
        if not isinstance(frozen, dict):
            return None
        entry = copy.deepcopy(frozen.get('entry') or {})
        lineage = copy.deepcopy(frozen.get('lineage') or {})
        _validated_history_bundle(entry, lineage)
        marker = (target.get('project') or {}).get('autopilot_report') or {}
        marker_revision = marker.get('revision') or {}
        if (str(marker.get('revision_id') or marker_revision.get('revision_id') or '')
                != str(entry.get('revision_id') or '')):
            raise RuntimeError('frozen report marker revision mismatch')

        def captured(path):
            item = authority.get('files', {}).get(self._workspace_path_key(path))
            if not isinstance(item, dict):
                raise RuntimeError('frozen report source was not captured')
            return item['bytes']

        def json_payload(path):
            value = json.loads(captured(path).decode('utf-8'))
            if not isinstance(value, dict):
                raise RuntimeError('frozen report member must be an object')
            return value

        manifest_bytes = captured(entry['manifest'])
        if hashlib.sha256(manifest_bytes).hexdigest() != str(entry['manifest_sha256']):
            raise RuntimeError('frozen report manifest hash mismatch')
        manifest = json.loads(manifest_bytes.decode('utf-8'))
        if not isinstance(manifest, dict):
            raise RuntimeError('frozen report manifest is invalid')
        if (str(manifest.get('schema') or '') != 'vcstudio.paper-report.bundle/v2'
                or str(manifest.get('artifact_status') or '') != 'complete'):
            raise RuntimeError('frozen report manifest state is invalid')
        kind = str(manifest.get('report_kind') or '').strip().lower()
        qualification = str(
            manifest.get('scientific_qualification') or '').strip().lower()
        scientific_fingerprint = str(
            manifest.get('input_fingerprint') or '').strip().lower()
        report_model_sha256 = str(
            manifest.get('report_model_sha256') or '').strip().lower()
        if report_model_sha256 != str(entry.get('report_model_sha256') or '').lower():
            raise RuntimeError('frozen report model revision binding mismatch')
        revision_fields = (
            'schema', 'report_id', 'revision_id', 'sequence',
            'parent_manifest_sha256', 'spec_sha256', 'snapshot_sha256',
            'validation_sha256', 'report_model_sha256', 'created_at_utc',
        )
        expected_revision = {
            key: entry.get(key) for key in revision_fields}
        if (manifest.get('revision') != expected_revision
                or marker_revision != expected_revision):
            raise RuntimeError('frozen report revision projection mismatch')
        contracts = self._validated_report_contract_refs(
            manifest.get('contracts'), kind, require_sidecars=True)
        payloads = {}
        file_hashes = {'manifest': hashlib.sha256(manifest_bytes).hexdigest()}
        for key, record in contracts.items():
            path = (entry.get('contract_files') or {}).get(key)
            raw = captured(path)
            digest = hashlib.sha256(raw).hexdigest()
            if (os.path.basename(str(path)) != str(record.get('path') or '')
                    or digest != str(record.get('file_sha256') or '')
                    or len(raw) != record.get('size')):
                raise RuntimeError('frozen report contract byte binding mismatch')
            payload = json.loads(raw.decode('utf-8'))
            if not isinstance(payload, dict):
                raise RuntimeError('frozen report contract is invalid')
            payloads[key] = payload
            file_hashes[f'contract:{key}'] = digest
        spec = ReportSpec.from_mapping(payloads['spec'])
        snapshot = ReportSnapshot.from_mapping(payloads['snapshot'], spec=spec)
        validation = ValidationResult.from_mapping(
            payloads['validation'], spec=spec, snapshot=snapshot)
        validate_bindings(spec, snapshot, validation)
        semantics = {
            'spec': spec.semantic_sha256,
            'snapshot': snapshot.semantic_sha256,
            'validation': validation.semantic_sha256,
        }
        for key, digest in semantics.items():
            if (digest != contracts[key]['sha256']
                    or digest != str(entry.get(f'{key}_sha256') or '')):
                raise RuntimeError('frozen report semantic hash mismatch')
        if (snapshot.input_fingerprint != scientific_fingerprint
                or str(marker.get('scientific_fingerprint') or '').lower()
                != scientific_fingerprint
                or validation.effective_kind != kind
                or validation.scientific_qualification != qualification
                or validation.report_model_sha256 != report_model_sha256
                or str(entry.get('scientific_status') or '') != kind
                or str(entry.get('scientific_qualification') or '') != qualification):
            raise RuntimeError('frozen report semantic binding mismatch')

        model_bytes = captured(entry['model_file'])
        model_digest = hashlib.sha256(model_bytes).hexdigest()
        if (model_digest != str(manifest.get('model_sha256') or '').lower()
                or os.path.basename(str(entry['model_file']))
                != str((manifest.get('model_file') or {}).get('path') or '')
                or len(model_bytes) != (manifest.get('model_file') or {}).get('size')):
            raise RuntimeError('frozen report model binding mismatch')
        model = json.loads(model_bytes.decode('utf-8'))
        if not isinstance(model, dict):
            raise RuntimeError('frozen report model is invalid')
        canonical_model = json.dumps(
            model, ensure_ascii=False, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode('utf-8')
        if canonical_model != model_bytes:
            raise RuntimeError('frozen report model is not canonical')
        file_hashes['model'] = model_digest

        declared_files = manifest.get('files') or {}
        entry_files = entry.get('files') or {}
        if (set(declared_files) != set(entry_files)
                or set(map(str, manifest.get('formats') or [])) != set(entry_files)):
            raise RuntimeError('frozen report artifact set mismatch')
        for key, path in entry_files.items():
            raw = captured(path)
            digest = hashlib.sha256(raw).hexdigest()
            record = declared_files.get(key) or {}
            if (os.path.basename(str(path)) != str(record.get('path') or '')
                    or digest != str(record.get('sha256') or '').lower()
                    or len(raw) != record.get('size')):
                raise RuntimeError('frozen report artifact binding mismatch')
            file_hashes[f'artifact:{key}'] = digest

        bundle = FrozenRevision(
            project_id=project_id,
            revision_id=str(entry['revision_id']),
            entry=entry,
            manifest=manifest,
            spec=payloads['spec'],
            snapshot=payloads['snapshot'],
            validation=payloads['validation'],
            model=model,
            file_hashes=file_hashes,
        )
        adsorption = ((bundle.snapshot.get('payload') or {})
                      .get('adsorption_summary') or {})
        graph = {
            'ok': True,
            'nodes': [{
                'type': 'snapshot_record',
                'record': {'pointer': 'snapshot:payload/adsorption_summary'},
            }, *[{
                'type': 'job', 'record': {'job_id': str(item.get('member_id') or '')},
            } for item in adsorption.get('members') or [] if isinstance(item, dict)]],
        }
        return {'bundle': bundle, 'validation': validation, 'graph': graph}

    def _research_frozen_context(self, target, cache, authority=None):
        """Revalidate one current frozen revision and its separate evidence graph."""
        project = target.get('project') or {}
        record = target.get('record') or {}
        revision_id = self._research_report_revision_id(project)
        key = (str(record.get('path') or ''), revision_id)
        if key in cache:
            return cache[key]
        cache[key] = None
        if (not revision_id
                or (authority is None
                    and not self._report_marker_current(
                        project, target.get('summary')))):
            return None
        try:
            if authority is not None:
                context = self._research_frozen_snapshot_context(target, authority)
                if context is None:
                    return None
                validation = context['validation']
                if (validation.status not in {'passed', 'passed_with_warnings'}
                        or validation.scientific_qualification == 'diagnostic'):
                    return None
                cache[key] = context
                return context
            from vcstudio.project.report_contracts import (
                ReportSnapshot,
                ReportSpec,
                ValidationResult,
                validate_bindings,
            )
            from vcstudio.project.report_insights import (
                evidence_graph,
                load_frozen_revision,
            )

            reports = self._reports()
            bundle = load_frozen_revision(reports, record['path'], revision_id)
            spec = ReportSpec.from_mapping(bundle.spec)
            snapshot = ReportSnapshot.from_mapping(bundle.snapshot, spec=spec)
            validation = ValidationResult.from_mapping(
                bundle.validation, spec=spec, snapshot=snapshot)
            validate_bindings(spec, snapshot, validation)
            if (validation.status not in {'passed', 'passed_with_warnings'}
                    or validation.scientific_qualification == 'diagnostic'):
                return None
            graph = evidence_graph(reports, record['path'], revision_id)
            if not isinstance(graph, dict) or graph.get('ok') is not True:
                return None
            cache[key] = {
                'bundle': bundle,
                'validation': validation,
                'graph': graph,
            }
            return cache[key]
        except Exception:                               # noqa: BLE001 fail closed
            return None

    @staticmethod
    def _research_frozen_members(context):
        summary = ((context['bundle'].snapshot.get('payload') or {})
                   .get('adsorption_summary') or {})
        members = {}
        for item in summary.get('members') or []:
            if isinstance(item, dict) and item.get('member_id'):
                members[str(item['member_id'])] = item
        return summary, members

    @staticmethod
    def _research_graph_job_ids(context):
        return {
            str((node.get('record') or {}).get('job_id') or '')
            for node in context['graph'].get('nodes') or []
            if isinstance(node, dict) and node.get('type') == 'job'
        }

    def _research_current_member_hashes(self, target, authority=None):
        if authority is not None:
            return copy.deepcopy(
                (authority.get('actual_fetched') or {}).get(
                    str(target.get('project_id') or ''), {}))
        current = {}
        for path in self._project_member_dirs(target.get('project') or {}):
            manifest = self._manifest.load_manifest(path) or {}
            job_id = self._workspace_job_id(path, manifest)
            results = manifest.get('results') or {}
            hashes = results.get('fetched_sha256') or {}
            if not isinstance(hashes, dict) or not hashes:
                current[job_id] = {}
                continue
            root = os.path.realpath(os.path.abspath(str(path)))
            verified = {}
            for name, expected in hashes.items():
                filename = str(name or '').replace('\\', '/')
                parts = filename.split('/')
                digest = str(expected or '').lower()
                if (not filename or any(part in {'', '.', '..'} for part in parts)
                        or not re.fullmatch(r'[0-9a-f]{64}', digest)):
                    verified = {}
                    break
                output = os.path.realpath(os.path.join(root, *parts))
                try:
                    if (os.path.commonpath((root, output)) != root
                            or not os.path.isfile(output)
                            or _sha256_file(output) != digest):
                        verified = {}
                        break
                except (OSError, ValueError):
                    verified = {}
                    break
                verified[filename] = digest
            current[job_id] = verified
        return current

    def _research_validation_evidence(self, target, cache, authority=None):
        context = self._research_frozen_context(target, cache, authority)
        if context is None:
            return {}
        job_id = str(target.get('job_id') or '')
        summary, members = self._research_frozen_members(context)
        member = members.get(job_id) or {}
        current_members = self._research_current_member_hashes(target, authority)
        output_hash_bound = bool(members) and all(
            bool(current_members.get(member_id))
            and current_members[member_id] == (frozen.get('fetched_sha256') or {})
            for member_id, frozen in members.items()
        )
        if (job_id not in self._research_graph_job_ids(context)
                or not output_hash_bound):
            return {}
        current_row = target.get('summary_row') or {}
        verified_quantities = {}
        if current_row.get('delta_e') is not None:
            frozen_row = next((
                row for row in summary.get('rows') or []
                if isinstance(row, dict)
                and str(row.get('configuration_id') or row.get('job_id') or '')
                == job_id
            ), None)
            if (not frozen_row or frozen_row.get('reference_valid') is not True
                    or frozen_row.get('delta_e') != current_row.get('delta_e')):
                return {}
            verified_quantities['energy_eV'] = (
                (target.get('quantity_sha256') or {}).get('energy_eV'))
        else:
            current_energy = (target.get('energy') or {}).get('energy_eV')
            if (current_energy is not None
                    and member.get('energy_e0_eV') == current_energy):
                verified_quantities['energy_eV'] = (
                    (target.get('quantity_sha256') or {}).get('energy_eV'))
        if (target.get('barrier_eV') is not None
                and 'barrier_eV' in member
                and member.get('barrier_eV') == target.get('barrier_eV')):
            verified_quantities['barrier_eV'] = (
                (target.get('quantity_sha256') or {}).get('barrier_eV'))
        verified_quantities = {
            key: value for key, value in verified_quantities.items() if value
        }
        return {
            'authority': 'validation_result',
            'status': 'verified',
            'hash_bound': True,
            'current': True,
            'output_hash_bound': True,
            'job_id': job_id,
            'source_id': str(target.get('source_id') or ''),
            'reference_mode': summary.get('reference_mode'),
            'verified_quantities': verified_quantities,
        }

    def _research_report_binding(self, target, cache, authority=None):
        # Legacy report revisions freeze a report snapshot and a separate graph,
        # but do not publish the exact analysis-binding envelope required by the
        # live Research graph.  Do not infer ``reported_in`` from matching values,
        # job labels, or current output hashes.  A future authoritative producer
        # may supply vcstudio.frozen-analysis-binding/v1 through this resolver.
        return {}

    def _research_snapshot_loaders(self, records, authority, temp_root):
        """Materialize immutable captured bytes and expose path-free builder seams."""
        mirror_dirs = {}
        original_dirs = {}
        for index, member_key in enumerate(sorted(authority['member_files']), start=1):
            basename = os.path.basename(member_key.rstrip('\\/')) or f'member-{index}'
            safe_basename = re.sub(r'[^A-Za-z0-9_.-]+', '_', basename)[:64] or 'member'
            mirror = os.path.join(temp_root, f'member-{index:05d}', safe_basename)
            os.makedirs(mirror, exist_ok=True)
            for relative, payload in authority['member_files'][member_key].items():
                parts = str(relative).replace('\\', '/').split('/')
                target = os.path.join(mirror, *parts)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, 'wb') as handle:
                    handle.write(payload)
            mirror_dirs[member_key] = mirror
            original_dirs[self._workspace_path_key(mirror)] = member_key

        def mapped_path(value):
            if not value:
                return value
            return mirror_dirs.get(self._workspace_path_key(value), value)

        def mirror_project(project):
            value = copy.deepcopy(project)
            members = value.get('members')
            members = members if isinstance(members, dict) else {}
            for key in ('clean_slab', 'gas_ref'):
                members[key] = mapped_path(members.get(key))
            for key in ('configs',):
                members[key] = [mapped_path(item) for item in members.get(key) or []]
            molecules = members.get('molecules')
            if isinstance(molecules, dict):
                members['molecules'] = {
                    key: mapped_path(item) for key, item in molecules.items()}
            elif isinstance(molecules, list):
                members['molecules'] = [mapped_path(item) for item in molecules]
            value['members'] = members
            refs = value.get('species_ref_jobs')
            if isinstance(refs, dict):
                value['species_ref_jobs'] = {
                    key: mapped_path(item) for key, item in refs.items()}
            species = value.get('config_species')
            if isinstance(species, dict):
                value['config_species'] = {
                    str(mapped_path(path)): item for path, item in species.items()}
            launch = value.get('launch')
            if isinstance(launch, dict):
                launch['submitted_job_dirs'] = [
                    mapped_path(item) for item in launch.get('submitted_job_dirs') or []]
            value['root'] = temp_root
            return value

        project_by_identity = {id(record['project']): record for record in records}
        summary_cache = {}

        def manifest_loader(path):
            return copy.deepcopy(
                authority['manifests'].get(self._workspace_path_key(path)) or {})

        def summary_loader(project):
            record = project_by_identity.get(id(project))
            if record is None:
                raise RuntimeError('snapshot project identity is unavailable')
            project_id = record['project_id']
            if project_id in summary_cache:
                return copy.deepcopy(summary_cache[project_id])
            summary = self._adsorption.delta_e_rows(mirror_project(project))
            if not isinstance(summary, dict):
                raise RuntimeError('snapshot summary is unavailable')
            summary = copy.deepcopy(summary)
            for row in summary.get('rows') or []:
                if not isinstance(row, dict):
                    continue
                raw_job = row.get('job') or row.get('path') or row.get('source_job')
                original_key = None
                if raw_job:
                    raw_key = self._workspace_path_key(raw_job)
                    original_key = original_dirs.get(raw_key, raw_key)
                manifest_value = authority['manifests'].get(original_key or '') or {}
                expected_id = str(
                    manifest_value.get('job_id') or manifest_value.get('job_uuid') or '')
                declared_id = str(
                    row.get('configuration_id') or row.get('job_id') or '')
                if expected_id and declared_id and expected_id != declared_id:
                    raise RuntimeError('summary configuration identity mismatch')
                if expected_id:
                    row['configuration_id'] = expected_id
                    row['job_id'] = expected_id
                    row['job'] = next((
                        path for path in self._project_member_dirs(project)
                        if self._workspace_path_key(path) == original_key
                    ), None)
                reference_job = row.get('reference_job')
                if reference_job:
                    reference_key = self._workspace_path_key(reference_job)
                    original_reference = original_dirs.get(reference_key, reference_key)
                    row['reference_job'] = next((
                        path for path in self._project_member_dirs(project)
                        if self._workspace_path_key(path) == original_reference
                    ), None)
            summary_cache[project_id] = summary
            return copy.deepcopy(summary)

        def method_resolver(target):
            member_key = self._workspace_path_key(target.get('path'))
            mirror = mirror_dirs.get(member_key)
            if not mirror:
                return {
                    'status': 'unverified', 'engine': 'unknown', 'schema': '',
                    'missing': ['trusted snapshot member is unavailable'],
                }
            return self._analysis_workbench_method_evidence({
                **target, 'path': mirror,
                'manifest': copy.deepcopy(
                    authority['manifests'].get(member_key) or {}),
            })

        return manifest_loader, summary_loader, method_resolver

    def _research_prepare(self, *, force=False):
        with self._research_index_lock:
            service = self._research_index()
            last = None
            for attempt in range(3):
                snapshot, records, failures, source_version, authority = (
                    self._research_authority())
                fingerprint = service.source_fingerprint(
                    records, registry_total=snapshot['registered_total'],
                    registry_failures=failures, source_version=source_version)
                last = (snapshot, failures, fingerprint)
                current = service.index_status()
                needs_rebuild = (
                    force or attempt > 0
                    or current.get('status') in {'unavailable', 'stale'}
                    or current.get('source_fingerprint') != fingerprint)
                if not needs_rebuild:
                    return service
                frozen_cache = {}
                with tempfile.TemporaryDirectory(
                        prefix='vcstudio-research-snapshot-') as temp_root:
                    manifest_loader, summary_loader, method_resolver = (
                        self._research_snapshot_loaders(records, authority, temp_root))
                    service.rebuild(
                        records,
                        manifest_loader=manifest_loader,
                        summary_loader=summary_loader,
                        job_id_resolver=self._workspace_job_id,
                        method_resolver=method_resolver,
                        validation_resolver=lambda target: (
                            self._research_validation_evidence(
                                target, frozen_cache, authority)),
                        report_binding_resolver=lambda target: (
                            self._research_report_binding(
                                target, frozen_cache, authority)),
                        registry_total=snapshot['registered_total'],
                        registry_state=snapshot.get('registry_state') or 'unknown',
                        registry_failures=failures,
                        source_version=source_version,
                    )
                # Re-read registry + every current source after the build.  A
                # just-published snapshot is never returned through the API if
                # an equal-size/equal-mtime replacement or any TOCTOU occurred.
                after, after_records, after_failures, after_version, _after_authority = (
                    self._research_authority())
                after_fingerprint = service.source_fingerprint(
                    after_records, registry_total=after['registered_total'],
                    registry_failures=after_failures, source_version=after_version)
                last = (after, after_failures, after_fingerprint)
                if (fingerprint == after_fingerprint
                        and service.index_status().get('source_fingerprint') == fingerprint):
                    return service
                force = True
            snapshot, failures, fingerprint = last
            service.fail_closed(
                source_fingerprint=fingerprint,
                registry_total=snapshot['registered_total'],
                registry_state=snapshot.get('registry_state') or 'unknown',
                failures=[*failures, {
                    'project_ref': 'registry',
                    'code': 'source_changed_during_rebuild',
                }],
            )
            return service

    @classmethod
    def _research_failure(cls, exc, *, schema='vcstudio.research-query/v1'):
        return cls._analysis_workbench_public_value({
            'ok': False, 'schema': schema, 'status': 'unavailable',
            'error': str(exc),
        })

    def research_explorer_query(self, request=None):
        try:
            result = self._research_prepare().query(request)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_failure(exc)

    def research_explorer_rebuild(self, request=None):
        """Explicitly rebuild the derived index; never mutate scientific sources."""
        try:
            result = self._research_prepare(force=True).query(request)
            result['rebuild'] = {
                'performed': True, 'fact_source_changed': False,
                'remote_side_effects': False,
            }
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_failure(exc)

    def research_explorer_bootstrap(self):
        try:
            result = self._research_prepare().query()
            result['saved_views'] = self._research_views().read()
            result['contracts'] = {
                'index_is_authority': False,
                'scientific_values_server_finalized': True,
                'default_method_compatible': True,
                'live_graph_kind': 'live_derived',
                'frozen_report_graph_separate': True,
            }
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_failure(exc)

    def research_explorer_provenance(self, project_id, job_id=None, source_id=None):
        try:
            record = self._resolve_project_id(project_id)

            def build():
                return self._research_index().live_provenance(
                    record['request_project_id'], job_id=job_id, source_id=source_id)

            self._research_prepare()
            result = self._call_with_project_bindings([record], build)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_failure(
                exc, schema='vcstudio.live-provenance/v1')

    def research_views_read(self):
        try:
            return self._analysis_workbench_public_value(self._research_views().read())
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_failure(
                exc, schema='vcstudio.research-views/v1')

    def research_view_save(self, view, authority_id, expected_revision):
        try:
            result = self._research_views().save(
                view, authority_id=authority_id,
                expected_revision=expected_revision)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_failure(
                exc, schema='vcstudio.research-views/v1')

    def research_view_delete(self, view_id, authority_id, expected_revision):
        try:
            result = self._research_views().delete(
                view_id, authority_id=authority_id,
                expected_revision=expected_revision)
            return self._analysis_workbench_public_value(result)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_failure(
                exc, schema='vcstudio.research-views/v1')
