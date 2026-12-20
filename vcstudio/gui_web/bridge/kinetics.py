"""反应网络与动力学参数编制、结果选择和导出。"""
from __future__ import annotations

import copy
from collections.abc import Mapping


class Kinetics:
    """反应网络与动力学参数编制、结果选择和导出。"""
    @staticmethod
    def _authoring_to_dict(value):
        loader = getattr(value, 'to_dict', None)
        if callable(loader):
            return loader()
        return copy.deepcopy(dict(value)) if isinstance(value, Mapping) else None

    def _authoring_service(self, factory, context):
        if factory is None:
            return None
        private_context = self._analysis_workbench_private_context(context)
        loader = getattr(factory, 'for_project', None)
        return (loader(private_context) if callable(loader)
                else factory(private_context))

    @classmethod
    def _authoring_failure(
            cls, schema, payload_key, code, field=None, **extra):
        return {
            'ok': False,
            'schema': schema,
            'project_id': None,
            payload_key: None,
            **extra,
            'error_code': code,
            'error_field': field,
            'error': code,
        }

    @staticmethod
    def _kinetics_authoring_choice_catalog():
        return {
            'schema': 'vcstudio.kinetics-authoring-choice-catalog/v1',
            'rate_law_policy': {
                'activity': ['ideal'],
                'reversibility': ['explicit_reverse'],
                'detailed_balance': ['enforced'],
                'prefactor': ['explicit_per_step'],
                'electrochemical': ['none'],
                'reactor': ['mean_field_steady_state'],
            },
            'assumptions': {
                'mean_field': [True],
                'steady_state': [True],
                'site_uniformity': ['uniform'],
                'lateral_interactions': ['neglected', 'parameterized'],
                'mechanism_completeness': [
                    'claimed_complete', 'partial', 'unknown'],
            },
            'feed_reservoir_units': ['bar', 'mol/L', 'dimensionless'],
            'site_total_units': ['sites', 'dimensionless'],
            'site_total_bases': [
                'surface_unit_cell', 'normalized_site_population'],
            'prefactor_units': [
                's^-1', 'bar^-1 s^-1', 'mol^-1 L s^-1'],
        }

    @classmethod
    def _kinetics_authoring_public_bootstrap(cls, value):
        if not isinstance(value, Mapping):
            return {
                'status': 'unavailable',
                'reason': 'authoring_service_unavailable',
                'source': None,
                'model_store': {'status': 'unavailable'},
                'selector': {
                    'status': 'unavailable', 'migration_state': 'none',
                    'selected': None,
                },
                'choice_catalog': cls._kinetics_authoring_choice_catalog(),
            }
        source = value.get('source')
        source_record = cls._authoring_to_dict(source)
        if isinstance(source_record, Mapping):
            source_summary = {
                'status': 'available',
                'required_feed_reservoir_ids': list(
                    source_record.get('required_feed_reservoir_ids') or []),
                'allowed_target_product_ids': list(
                    source_record.get('allowed_target_product_ids') or []),
                'required_step_ids': list(
                    source_record.get('required_step_ids') or []),
                'required_site_type_ids': list(
                    source_record.get('required_site_type_ids') or []),
                'saddle_candidates_by_step': copy.deepcopy(
                    source_record.get('saddle_candidates_by_step') or {}),
                'evidence_catalog': [
                    {
                        'reference_id': item.get('reference_id'),
                        'kind': item.get('kind'),
                    }
                    for item in source_record.get('evidence_catalog') or []
                    if isinstance(item, Mapping)
                ],
                'solver_ready': source_record.get('solver_ready') is True,
                'solver_readiness_reasons': list(
                    source_record.get('solver_readiness_reasons') or []),
            }
        else:
            source_summary = None
        selector = cls._authoring_to_dict(value.get('selector')) or {}
        selection = selector.get('selection')
        selected = None
        if isinstance(selection, Mapping):
            selected = {
                key: selection.get(key)
                for key in ('project_id', 'spec_id', 'spec_revision')
            }
        selector_status = (
            'legacy_read_only'
            if selector.get('migration_state') == 'legacy_v1_read_only'
            else ('selected' if selected is not None else 'none'))
        return {
            'status': str(value.get('status') or 'unavailable'),
            'reason': value.get('reason'),
            'source': source_summary,
            'model_store': {
                'status': ('available' if value.get('model_store') is not None
                           else 'unavailable'),
            },
            'selector': {
                'status': selector_status,
                'migration_state': str(
                    selector.get('migration_state') or 'none'),
                'selected': selected,
            },
            'choice_catalog': cls._kinetics_authoring_choice_catalog(),
        }

    def catalysis_authoring_bootstrap(self, project_id):
        schema = self._CATALYSIS_AUTHORING_BOOTSTRAP_API_SCHEMA
        try:
            record = self._analysis_workbench_project_record(project_id)
        except (LookupError, ValueError):
            return self._authoring_failure(
                schema, 'active_network', 'invalid_project_identity',
                'project_id', kinetics_authoring=None,
                bootstrap_status='unavailable',
                reason='invalid_project_identity',
                shared_authority=None)

        def build():
            context = self._report_workbench_project_context(record['path'])
            private_context = self._analysis_workbench_private_context(context)
            catalysis_factory = self._catalysis_authoring_service_factory
            combined_loader = getattr(
                catalysis_factory, 'combined_bootstrap', None)
            combined = (
                combined_loader(private_context)
                if callable(combined_loader) else None)
            if not isinstance(combined, Mapping):
                return self._authoring_failure(
                    schema, 'active_network',
                    'authoring_service_unavailable',
                    kinetics_authoring=None,
                    bootstrap_status='unavailable', reason=(
                        'authoring_service_unavailable'),
                    shared_authority=None)
            active = self._authoring_to_dict(combined.get('active_network'))
            combined_status = str(combined.get('status') or 'unavailable')
            combined_reason = combined.get('reason')
            kinetics_factory = self._kinetics_authoring_service_factory
            loader = getattr(kinetics_factory, 'bootstrap_from_validated', None)
            kinetics = (
                loader(
                    private_context,
                    combined.get('validated_reaction'),
                    upstream_status=combined_status,
                    upstream_reason=combined_reason,
                )
                if callable(loader) else None)
            kinetics_public = self._kinetics_authoring_public_bootstrap(kinetics)
            bootstrap_status = combined_status
            bootstrap_reason = combined_reason
            if combined_status == 'available':
                kinetics_status = kinetics_public['status']
                if kinetics_status != 'available':
                    bootstrap_status = kinetics_status
                    bootstrap_reason = kinetics_public.get('reason')
            return self._analysis_workbench_public_value({
                'ok': True,
                'schema': schema,
                'project_id': context['project_id'],
                'bootstrap_status': bootstrap_status,
                'reason': bootstrap_reason,
                'shared_authority': combined.get('shared_authority'),
                'active_network': active,
                'kinetics_authoring': kinetics_public,
                'error_code': None,
                'error_field': None,
                'error': None,
            })

        try:
            return self._call_with_project_bindings(
                [record], build,
                failure={
                    'schema': schema,
                    'project_id': None,
                    'bootstrap_status': 'unavailable',
                    'reason': 'invalid_project_identity',
                    'shared_authority': None,
                    'active_network': None,
                    'kinetics_authoring': None,
                    'error_field': 'project_id',
                })
        except Exception:                                 # noqa: BLE001 public boundary
            return self._authoring_failure(
                schema, 'active_network',
                'authoring_bootstrap_unavailable',
                kinetics_authoring=None,
                bootstrap_status='unavailable',
                reason='authoring_bootstrap_unavailable',
                shared_authority=None)

    def catalysis_active_network_preview(self, project_id, request):
        schema = self._CATALYSIS_ACTIVE_PREVIEW_API_SCHEMA
        try:
            record = self._analysis_workbench_project_record(project_id)
        except (LookupError, ValueError):
            return self._authoring_failure(
                schema, 'preview', 'invalid_project_identity', 'project_id')
        try:
            from vcstudio.project.catalysis_authoring import (
                CatalysisActiveNetworkPreviewRequest,
            )

            parsed = CatalysisActiveNetworkPreviewRequest.from_dict(request)
        except Exception:                                 # noqa: BLE001 strict DTO boundary
            return self._authoring_failure(
                schema, 'preview', 'invalid_authoring_request', 'request')

        def build():
            context = self._report_workbench_project_context(record['path'])
            service = self._authoring_service(
                self._catalysis_authoring_service_factory, context)
            if service is None:
                return self._authoring_failure(
                    schema, 'preview', 'authoring_service_unavailable')
            return self._analysis_workbench_public_value({
                'ok': True,
                'schema': schema,
                'project_id': context['project_id'],
                'preview': self._authoring_to_dict(service.preview(parsed)),
                'error_code': None,
                'error_field': None,
                'error': None,
            })

        try:
            return self._call_with_project_bindings(
                [record], build,
                failure={
                    'schema': schema, 'project_id': None, 'preview': None,
                    'error_field': 'project_id',
                })
        except Exception:                                 # noqa: BLE001 public boundary
            return self._authoring_failure(
                schema, 'preview', 'authoring_preview_unavailable')

    def catalysis_active_network_confirm(self, project_id, request):
        schema = self._CATALYSIS_ACTIVE_CONFIRM_API_SCHEMA
        try:
            record = self._analysis_workbench_project_record(project_id)
        except (LookupError, ValueError):
            return self._authoring_failure(
                schema, 'result', 'invalid_project_identity', 'project_id')
        if not isinstance(request, Mapping) or set(request) != {
                'request', 'confirmation'}:
            return self._authoring_failure(
                schema, 'result', 'invalid_authoring_request', 'request')
        try:
            from vcstudio.project.catalysis_authoring import (
                CatalysisActiveNetworkPreviewRequest,
            )

            parsed_request = CatalysisActiveNetworkPreviewRequest.from_dict(
                request['request'])
        except Exception:                                 # noqa: BLE001 strict DTO boundary
            return self._authoring_failure(
                schema, 'result', 'invalid_authoring_request', 'request')
        try:
            from vcstudio.project.catalysis_authoring import (
                CatalysisActiveNetworkConfirmation,
            )

            confirmation = CatalysisActiveNetworkConfirmation.from_dict(
                request['confirmation'])
        except Exception:                                 # noqa: BLE001 strict DTO boundary
            return self._authoring_failure(
                schema, 'result', 'invalid_confirmation', 'confirmation')

        def build():
            context = self._report_workbench_project_context(record['path'])
            service = self._authoring_service(
                self._catalysis_authoring_service_factory, context)
            if service is None:
                return self._authoring_failure(
                    schema, 'result', 'authoring_service_unavailable')
            result = service.confirm(parsed_request, confirmation)
            return self._analysis_workbench_public_value({
                'ok': True,
                'schema': schema,
                'project_id': context['project_id'],
                'result': self._authoring_to_dict(result),
                'error_code': None,
                'error_field': None,
                'error': None,
            })

        try:
            return self._call_with_project_bindings(
                [record], build,
                failure={
                    'schema': schema, 'project_id': None, 'result': None,
                    'error_field': 'project_id',
                })
        except Exception:                                 # noqa: BLE001 public boundary
            return self._authoring_failure(
                schema, 'result', 'authoring_confirm_unavailable')

    def kinetics_model_spec_preview(self, project_id, request):
        schema = self._KINETICS_SPEC_PREVIEW_API_SCHEMA
        try:
            record = self._analysis_workbench_project_record(project_id)
        except (LookupError, ValueError):
            return self._authoring_failure(
                schema, 'preview', 'invalid_project_identity', 'project_id')
        if not isinstance(request, Mapping) or set(request) != {
                'draft', 'intent_id'}:
            return self._authoring_failure(
                schema, 'preview', 'invalid_authoring_request', 'request')
        try:
            from vcstudio.project.kinetics_authoring import KineticsModelSpecDraft

            draft = KineticsModelSpecDraft.from_dict(request['draft'])
        except Exception:                                 # noqa: BLE001 strict DTO boundary
            return self._authoring_failure(
                schema, 'preview', 'invalid_authoring_request', 'draft')
        intent_id = request['intent_id']
        if not isinstance(intent_id, str):
            return self._authoring_failure(
                schema, 'preview', 'invalid_authoring_request', 'intent_id')

        def build():
            context = self._report_workbench_project_context(record['path'])
            service = self._authoring_service(
                self._kinetics_authoring_service_factory, context)
            if service is None:
                return self._authoring_failure(
                    schema, 'preview', 'authoring_service_unavailable')
            preview = service.preview(draft, intent_id=intent_id)
            return self._analysis_workbench_public_value({
                'ok': True,
                'schema': schema,
                'project_id': context['project_id'],
                'preview': self._authoring_to_dict(preview),
                'error_code': None,
                'error_field': None,
                'error': None,
            })

        try:
            return self._call_with_project_bindings(
                [record], build,
                failure={
                    'schema': schema, 'project_id': None, 'preview': None,
                    'error_field': 'project_id',
                })
        except Exception:                                 # noqa: BLE001 public boundary
            return self._authoring_failure(
                schema, 'preview', 'authoring_preview_unavailable',
                'intent_id')

    def kinetics_model_spec_confirm(self, project_id, request):
        schema = self._KINETICS_SPEC_CONFIRM_API_SCHEMA
        try:
            record = self._analysis_workbench_project_record(project_id)
        except (LookupError, ValueError):
            return self._authoring_failure(
                schema, 'result', 'invalid_project_identity', 'project_id')
        if not isinstance(request, Mapping) or set(request) != {
                'draft', 'confirmation'}:
            return self._authoring_failure(
                schema, 'result', 'invalid_authoring_request', 'request')
        try:
            from vcstudio.project.kinetics_authoring import KineticsModelSpecDraft

            draft = KineticsModelSpecDraft.from_dict(request['draft'])
        except Exception:                                 # noqa: BLE001 strict DTO boundary
            return self._authoring_failure(
                schema, 'result', 'invalid_authoring_request', 'draft')
        try:
            from vcstudio.project.kinetics_authoring import (
                KineticsAuthoringConfirmation,
            )

            confirmation = KineticsAuthoringConfirmation.from_dict(
                request['confirmation'])
        except Exception:                                 # noqa: BLE001 strict DTO boundary
            return self._authoring_failure(
                schema, 'result', 'invalid_confirmation', 'confirmation')

        def build():
            context = self._report_workbench_project_context(record['path'])
            service = self._authoring_service(
                self._kinetics_authoring_service_factory, context)
            if service is None:
                return self._authoring_failure(
                    schema, 'result', 'authoring_service_unavailable')
            result = service.confirm(draft, confirmation)
            return self._analysis_workbench_public_value({
                'ok': True,
                'schema': schema,
                'project_id': context['project_id'],
                'result': self._authoring_to_dict(result),
                'error_code': None,
                'error_field': None,
                'error': None,
            })

        try:
            return self._call_with_project_bindings(
                [record], build,
                failure={
                    'schema': schema, 'project_id': None, 'result': None,
                    'error_field': 'project_id',
                })
        except Exception:                                 # noqa: BLE001 public boundary
            return self._authoring_failure(
                schema, 'result', 'authoring_confirm_unavailable')

    def kinetics_export_preview(self, project_id):
        """Preview a fixed project-local CatMAP bundle without writing it."""
        try:
            record = self._analysis_workbench_project_record(project_id)

            def build():
                from vcstudio.external import catmap_adapter

                context = self._report_workbench_project_context(record['path'])
                network = self._kinetics_projection(context)
                if network is None:
                    raise ValueError(
                        'No server-owned frozen kinetics projection is available.')
                paths = self._tool_paths()
                preview = catmap_adapter.preview_export(
                    network, tool_path=paths.get('catmap'),
                    tool_version=(paths.get('catmap_version') or None))
                preview_sha256 = preview.pop('preview_token')
                selection = catmap_adapter.export_selection_snapshot(
                    context['project_root'], preview['input_sha256'])
                return self._analysis_workbench_public_value({
                    'ok': True, **preview,
                    'preview_sha256': preview_sha256,
                    'selection_revision': selection['revision'],
                    'selected_export_sha256': selection[
                        'selected_export_sha256'],
                    'project_id': context['project_id'], 'error': None,
                })

            return self._call_with_project_bindings([record], build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False, 'schema': 'vcstudio.catmap-export-preview/v3',
                'project_id': None, 'preview_sha256': None,
                'scientific_status': 'unavailable', 'eligible_final': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def kinetics_export_confirm(
            self, project_id, preview_sha256, expected_selection_revision,
            expected_selected_export_sha256=None, confirmed=False):
        """Confirm one exact preview; output location is server-controlled."""
        try:
            record = self._analysis_workbench_project_record(project_id)

            def build():
                from vcstudio.external import catmap_adapter

                context = self._report_workbench_project_context(record['path'])
                network = self._kinetics_projection(context)
                if network is None:
                    raise ValueError(
                        'No server-owned frozen kinetics projection is available.')
                paths = self._tool_paths()
                result = catmap_adapter.confirm_export(
                    network, context['project_root'], preview_sha256,
                    expected_selection_revision=expected_selection_revision,
                    expected_selected_export_sha256=(
                        expected_selected_export_sha256 or None),
                    confirmed=confirmed is True,
                    tool_path=paths.get('catmap'),
                    tool_version=(paths.get('catmap_version') or None))
                return self._analysis_workbench_public_value({
                    **result, 'project_id': context['project_id'], 'error': None,
                })

            return self._call_with_project_bindings([record], build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False, 'schema': 'vcstudio.catmap-export-manifest/v3',
                'project_id': None, 'scientific_status': 'unavailable',
                'eligible_final': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def kinetics_audit_export_preview(self, project_id):
        """Preview an audit-only artifact under a schema distinct from models."""
        try:
            record = self._analysis_workbench_project_record(project_id)

            def build():
                from vcstudio.external import catmap_adapter

                context = self._report_workbench_project_context(record['path'])
                network = self._kinetics_projection(context)
                if network is None:
                    raise ValueError(
                        'No server-owned frozen kinetics projection is available.')
                paths = self._tool_paths()
                preview = catmap_adapter.preview_audit_export(
                    network, tool_path=paths.get('catmap'),
                    tool_version=(paths.get('catmap_version') or None))
                preview_sha256 = preview.pop('preview_token')
                return self._analysis_workbench_public_value({
                    'ok': True, **preview, 'preview_sha256': preview_sha256,
                    'project_id': context['project_id'], 'error': None,
                })

            return self._call_with_project_bindings([record], build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False,
                'schema': 'vcstudio.kinetics-audit-export-preview/v1',
                'project_id': None, 'preview_sha256': None,
                'model_published': False, 'scientific_status': 'unavailable',
                'eligible_final': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def kinetics_audit_export_confirm(
            self, project_id, preview_sha256, confirmed=False):
        """Publish only the audit report; never report a model publication."""
        try:
            record = self._analysis_workbench_project_record(project_id)

            def build():
                from vcstudio.external import catmap_adapter

                context = self._report_workbench_project_context(record['path'])
                network = self._kinetics_projection(context)
                if network is None:
                    raise ValueError(
                        'No server-owned frozen kinetics projection is available.')
                paths = self._tool_paths()
                result = catmap_adapter.confirm_audit_export(
                    network, context['project_root'], preview_sha256,
                    confirmed=confirmed is True,
                    tool_path=paths.get('catmap'),
                    tool_version=(paths.get('catmap_version') or None))
                return self._analysis_workbench_public_value({
                    **result, 'project_id': context['project_id'], 'error': None,
                })

            return self._call_with_project_bindings([record], build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False,
                'schema': 'vcstudio.kinetics-audit-export-manifest/v1',
                'project_id': None, 'model_published': False,
                'scientific_status': 'unavailable', 'eligible_final': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def kinetics_result_import(self, project_id, result):
        """Validate/upload a data object; uploading never selects it."""
        try:
            record = self._analysis_workbench_project_record(project_id)

            def build():
                from vcstudio.external import catmap_adapter
                from vcstudio.project import kinetics, kinetics_store

                context = self._report_workbench_project_context(record['path'])
                network = self._kinetics_projection(context)
                if network is None:
                    raise ValueError(
                        'No server-owned frozen kinetics projection is available.')
                audit = kinetics.audit_network(network)
                if audit.get('export_ready') is not True:
                    raise ValueError('Frozen kinetics projection failed its input audit.')
                manifest = catmap_adapter.load_confirmed_manifest(
                    context['project_root'], audit['input_sha256'])
                if not self._kinetics_tool_matches(manifest, self._kinetics_tool()):
                    raise ValueError(
                        'Configured CatMAP identity does not match the confirmed export.')
                stored = kinetics_store.store_result(
                    context['project_root'], result, network,
                    expected_adapter=self._kinetics_expected_adapter(manifest),
                    confirmed_export_sha256=manifest[
                        'selected_export_sha256'])
                selection = kinetics_store.selection_snapshot(
                    context['project_root'], network)
                normalized = stored['normalized']
                return self._analysis_workbench_public_value({
                    'ok': True,
                    'schema': stored['schema'],
                    'project_id': context['project_id'],
                    'input_sha256': stored['input_sha256'],
                    'result_sha256': stored['result_sha256'],
                    'confirmed_export_sha256': stored[
                        'confirmed_export_sha256'],
                    'selected': False,
                    'selection_revision': selection['revision'],
                    'latest_result_sha256': selection['latest_result_sha256'],
                    'scientific_status': 'diagnostic',
                    'eligible_final': False,
                    'available': normalized.get('available') is True,
                    'reason_codes': list(normalized.get('reason_codes') or []),
                    'denominator': copy.deepcopy(normalized.get('denominator') or {}),
                    'error': None,
                })

            return self._call_with_project_bindings([record], build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False, 'schema': 'vcstudio.kinetics-result-receipt/v2',
                'project_id': None, 'input_sha256': None, 'result_sha256': None,
                'scientific_status': 'unavailable', 'eligible_final': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }

    def kinetics_result_select(
            self, project_id, result_sha256, confirmed_export_sha256,
            expected_latest_sha256, expected_revision, confirmed=False):
        """Explicitly select one uploaded result using revision+hash CAS."""
        try:
            record = self._analysis_workbench_project_record(project_id)

            def build():
                from vcstudio.external import catmap_adapter
                from vcstudio.project import kinetics, kinetics_store

                context = self._report_workbench_project_context(record['path'])
                network = self._kinetics_projection(context)
                if network is None:
                    raise ValueError(
                        'No server-owned frozen kinetics projection is available.')
                audit = kinetics.audit_network(network)
                manifest = catmap_adapter.load_confirmed_manifest(
                    context['project_root'], audit['input_sha256'])
                if manifest['selected_export_sha256'] != confirmed_export_sha256:
                    raise ValueError('Confirmed export selection changed.')
                if not self._kinetics_tool_matches(manifest, self._kinetics_tool()):
                    raise ValueError(
                        'Configured CatMAP identity does not match the confirmed export.')
                selected = kinetics_store.select_result(
                    context['project_root'], result_sha256, network,
                    confirmed_export_sha256=confirmed_export_sha256,
                    expected_latest_sha256=(expected_latest_sha256 or None),
                    expected_revision=expected_revision,
                    confirmed=confirmed is True,
                    expected_adapter=self._kinetics_expected_adapter(manifest))
                return self._analysis_workbench_public_value({
                    'ok': True, 'schema': kinetics_store.SELECTION_SCHEMA,
                    'project_id': context['project_id'],
                    'input_sha256': selected['input_sha256'],
                    'result_sha256': selected['result_sha256'],
                    'confirmed_export_sha256': confirmed_export_sha256,
                    'selected': True,
                    'selection_revision': selected['selection_revision'],
                    'latest_result_sha256': selected['latest_result_sha256'],
                    'scientific_status': 'diagnostic', 'eligible_final': False,
                    'error': None,
                })

            return self._call_with_project_bindings([record], build)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return {
                'ok': False,
                'schema': 'vcstudio.kinetics-result-selection/v2',
                'project_id': None, 'selected': False,
                'scientific_status': 'unavailable', 'eligible_final': False,
                'error': self._analysis_workbench_public_value(str(exc)),
            }
