"""单项目报告兼容入口、格式能力和结果封装。"""
from __future__ import annotations

import os
import re

from .report_contract import (
    _REPORT_FORMATS,
    _REPORT_KINDS,
    _REPORT_QUALIFICATIONS,
    _ReportInputChanged,
)


class ReportBundle:
    """单项目报告兼容入口、格式能力和结果封装。"""
    def proj_report(self, project_id, save_to, final=False):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                file=None, files=[], kind=None, scientific_status=None,
                marker=None)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._proj_report_for_path(
                record['path'], save_to, final=final),
            failure={
                'file': None, 'files': [], 'kind': None,
                'scientific_status': None, 'marker': None,
            })
        return self._project_public_result(result)

    def _proj_report_for_path(self, path, save_to, final=False):
        """Compatibility adapter for the canonical one-snapshot report bundle.

        The historical API accepts one HTML filename and returns ``files`` as a
        list.  Generation, validation, and marker persistence must nevertheless
        use :meth:`proj_report_bundle`; keeping a second renderer here would let
        old callers bypass the canonical contract chain.
        """
        out = str(save_to or '').strip()
        if not out:
            return {'ok': False, 'file': None, 'files': [],
                    'kind': None, 'scientific_status': None, 'marker': None,
                    'error': '未指定报告路径'}
        try:
            requested_path = os.path.abspath(os.path.normpath(out))
            out_dir = os.path.dirname(requested_path) or os.getcwd()
            stem = os.path.splitext(os.path.basename(requested_path))[0]
            bundle = self._proj_report_bundle_for_path(
                path, out_dir, formats=('html',), final=bool(final), stem=stem)
            bundle_files = (bundle.get('files')
                            if isinstance(bundle.get('files'), dict) else {})
            primary = str(bundle_files.get('html') or '') or None
            ok = bool(bundle.get('ok')) and bool(primary)
            error = bundle.get('error')
            if bundle.get('ok') and not primary:
                ok = False
                error = error or '报告生成器未产出 HTML 主文件'
            return {
                'ok': ok,
                'file': primary if ok else None,
                'files': [primary] if primary else [],
                'kind': bundle.get('kind'),
                'scientific_status': bundle.get('scientific_status')
                or bundle.get('kind'),
                'scientific_qualification': bundle.get(
                    'scientific_qualification'),
                'artifact_status': bundle.get('artifact_status'),
                'gate_reason': bundle.get('gate_reason') or '',
                'marker': bundle.get('marker'),
                'error': None if ok else (error or '报告生成失败'),
            }
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'file': None, 'files': [],
                    'kind': None, 'scientific_status': None, 'marker': None,
                    'error': str(e)}

    @staticmethod
    def _safe_report_stem(value) -> str:
        """Filesystem-safe, readable report stem (also valid on Windows)."""
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '_', str(value or 'report')).strip(' ._')
        return (stem or 'report')[:96]

    @staticmethod
    def _normalize_report_formats(formats) -> tuple[str, ...]:
        """Normalize an explicit report-format request without treating [] as default."""
        values = _REPORT_FORMATS if formats is None else formats
        if isinstance(values, str):
            values = (values,)
        try:
            raw = tuple(values)
        except TypeError as exc:
            raise TypeError('报告 formats 必须为字符串序列') from exc
        if not raw:
            raise ValueError('至少选择一种报告格式')
        normalized = []
        for value in raw:
            fmt = str(value or '').strip().lower()
            if fmt not in _REPORT_FORMATS:
                raise ValueError(
                    f'不支持的报告格式 {value!r}；可选值为 html、docx、pdf')
            if fmt not in normalized:
                normalized.append(fmt)
        if not normalized:
            raise ValueError('至少选择一种报告格式')
        return tuple(normalized)

    @staticmethod
    def _report_failure_envelope(error, *, kind=None, qualification=None,
                                 gate_reason='', artifact_status='failed',
                                 preserve_artifact=False, files=None, **extra):
        """Stable artifact/science axes for every canonical bundle failure."""
        actual_kind = str(kind or '').strip().lower() or None
        if actual_kind not in _REPORT_KINDS:
            actual_kind = None
        has_unrecorded_artifact = bool(preserve_artifact and actual_kind)
        actual_qualification = str(qualification or '').strip().lower() or None
        if actual_qualification not in _REPORT_QUALIFICATIONS:
            actual_qualification = None
        result = {
            'ok': False,
            'kind': actual_kind if has_unrecorded_artifact else None,
            'artifact_status': str(artifact_status or 'failed'),
            'scientific_status': actual_kind if has_unrecorded_artifact else None,
            'scientific_qualification': (
                actual_qualification if has_unrecorded_artifact else None),
            'publication_gate_status': 'unknown',
            'desired_report_kind': None,
            'gate_reason': str(gate_reason or ''),
            'marker': None,
            'files': (dict(files or {}) if has_unrecorded_artifact else {}),
            'error': str(error or '报告生成失败'),
        }
        result.update(extra)
        return result

    @classmethod
    def _json_safe_report_result(cls, value):
        """Convert renderer ``Path`` objects to pywebview/JSON-safe strings."""
        if isinstance(value, os.PathLike):
            return os.fspath(value)
        if isinstance(value, dict):
            return {
                str(key): cls._json_safe_report_result(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [cls._json_safe_report_result(item) for item in value]
        return value

    def proj_report_capabilities(self):
        """Expose report-format dependencies before the user starts a long render."""
        def _fallback(reason):
            detail = str(reason or '报告格式能力探测不可用')
            return {
                'ok': True,
                'probe_ok': False,
                'degraded': True,
                'schema': 'vcstudio.paper-report.capabilities/v1',
                'formats': {
                    'html': {'available': True, 'reason': ''},
                    'docx': {'available': False, 'reason': detail},
                    'pdf': {'available': False, 'reason': detail},
                },
                'error': detail,
            }

        try:
            probe = getattr(self._paper(), 'report_capabilities', None)
            if not callable(probe):
                return _fallback('报告格式能力探测器缺失；仅启用核心 HTML')
            raw = self._json_safe_report_result(probe())
            if not isinstance(raw, dict):
                return _fallback('报告格式能力探测返回无效结果；仅启用核心 HTML')
            declared = raw.get('formats')
            if not isinstance(declared, dict):
                return _fallback('报告格式能力探测缺少 formats；仅启用核心 HTML')
            normalized = {}
            for fmt in _REPORT_FORMATS:
                record = declared.get(fmt)
                if not isinstance(record, dict):
                    normalized[fmt] = {
                        'available': fmt == 'html',
                        'reason': ('' if fmt == 'html' else
                                   f'能力探测未返回 {fmt} 状态'),
                    }
                    continue
                available = record.get('available') is True
                reason = str(record.get('reason') or '')
                if not available and not reason:
                    reason = f'{fmt} 报告依赖不可用或状态未知'
                normalized[fmt] = {'available': available, 'reason': reason}
            result = dict(raw)
            result.update({
                'ok': True,
                'probe_ok': True,
                'degraded': not all(
                    normalized[fmt]['available'] for fmt in _REPORT_FORMATS),
                'formats': normalized,
                'error': None,
            })
            return result
        except Exception as e:                            # noqa: BLE001
            return _fallback(f'报告格式能力探测失败：{e}；仅启用核心 HTML')

    def _available_report_formats(self) -> tuple[str, ...]:
        """Select every proven-available auto format; HTML is the hard baseline."""
        capabilities = self.proj_report_capabilities()
        declared = capabilities.get('formats') or {}
        html = declared.get('html') if isinstance(declared, dict) else None
        if not isinstance(html, dict) or html.get('available') is not True:
            reason = (str((html or {}).get('reason') or '')
                      if isinstance(html, dict) else '')
            raise RuntimeError(reason or 'HTML 报告能力不可用，无法生成自动报告')
        return tuple(
            fmt for fmt in _REPORT_FORMATS
            if isinstance(declared.get(fmt), dict)
            and declared[fmt].get('available') is True
        )

    def proj_report_status(self, project_id):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                schema='vcstudio.report-status/v1', project_id=None,
                artifact_status='missing', artifact_current=False,
                has_marker=False, scientific_status=None,
                scientific_qualification=None, scientific_stale=False,
                eligible_final=False, publication_gate_status='unknown',
                desired_report_kind=None, report_reason='', files={})
        result = self._call_with_project_bindings(
            [record],
            lambda: self._reports().status(record['path']),
            failure={
                'schema': 'vcstudio.report-status/v1', 'project_id': None,
                'artifact_status': 'missing', 'artifact_current': False,
                'has_marker': False, 'scientific_status': None,
                'scientific_qualification': None, 'scientific_stale': False,
                'eligible_final': False,
                'publication_gate_status': 'unknown',
                'desired_report_kind': None, 'report_reason': '', 'files': {},
            })
        result.pop('path', None)
        if result.get('error_code') != 'identity_mismatch':
            result['project_id'] = record['project_id']
        return self._project_public_result(result)

    def _proj_report_status_for_path(self, path):
        """Return canonical marker freshness; report-file mtime is never evidence."""
        project_path = str(path or '').strip()
        if not project_path:
            return {
                'schema': 'vcstudio.report-status/v1',
                'ok': False,
                'path': '',
                'artifact_status': 'missing',
                'artifact_current': False,
                'has_marker': False,
                'scientific_status': None,
                'scientific_qualification': None,
                'scientific_stale': False,
                'eligible_final': False,
                'publication_gate_status': 'unknown',
                'desired_report_kind': None,
                'report_reason': '',
                'files': {},
                'error': '未指定项目路径',
            }
        try:
            project = self._load_project_for_path(project_path)
            if project is None:
                raise FileNotFoundError('项目不存在或 project.yaml 已被移动')
            summary = self._adsorption.delta_e_rows(project)
            status = self._canonical_report_status(project, summary)
            status.update({'ok': True, 'path': project_path, 'error': None})
            return status
        except Exception as exc:                          # noqa: BLE001
            return {
                'schema': 'vcstudio.report-status/v1',
                'ok': False,
                'path': project_path,
                'artifact_status': 'missing',
                'artifact_current': False,
                'has_marker': False,
                'scientific_status': None,
                'scientific_qualification': None,
                'scientific_stale': False,
                'eligible_final': False,
                'publication_gate_status': 'unknown',
                'desired_report_kind': None,
                'report_reason': '',
                'files': {},
                'error': str(exc),
            }

    def proj_report_bundle(self, project_id, out_dir, formats=None, final=True, stem=None,
                           record_artifact=True, requested_kind=None):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(
                files={}, marker=None, kind=None, scientific_status=None,
                artifact_status='failed')
        result = self._call_with_project_bindings(
            [record],
            lambda: self._proj_report_bundle_for_path(
                record['path'], out_dir, formats=formats, final=final, stem=stem,
                record_artifact=record_artifact,
                requested_kind=requested_kind),
            failure={
                'files': {}, 'marker': None, 'kind': None,
                'scientific_status': None, 'artifact_status': 'failed',
            })
        return self._project_public_result(result)

    def _proj_report_bundle_for_path(
            self, path, out_dir, formats=None, final=True, stem=None,
            record_artifact=True, requested_kind=None):
        """Compatibility adapter into the unified Phase C report service."""
        if record_artifact is not True:
            return self._report_failure_envelope(
                '公开报告入口不允许绕过 revision、manifest 与 marker 登记',
                requested_kind=(str(requested_kind or '').strip().lower() or None),
                record_artifact_required=True,
            )
        return self._reports().legacy_publish(
            path,
            out_dir,
            formats=formats,
            final=final,
            stem=stem,
            record_artifact=record_artifact,
            requested_kind=requested_kind,
        )

    def _report_bundle_unrecorded(self, path, out_dir, formats=None, final=True,
                                  stem=None, requested_kind=None):
        """Private seam for a parent artifact that owns the final audit record.

        This method is intentionally not a public pywebview API contract.  Batch
        comparison may render child documents into its own bundle, while the
        browser-facing ``proj_report_bundle`` can never request an unrecorded
        formal artifact.
        """
        return self._reports().legacy_publish(
            path,
            out_dir,
            formats=formats,
            final=final,
            stem=stem,
            record_artifact=False,
            requested_kind=requested_kind,
        )

    def _proj_report_bundle_legacy_impl(
            self, path, out_dir, formats=None, final=True, stem=None,
            record_artifact=True, requested_kind=None):
        """Generate a thesis-style HTML + DOCX + PDF bundle from one data snapshot.

        A failed final-result gate produces an explicit diagnostic report instead
        of silently skipping the request or pretending the result is final.
        """
        report_kind = None
        qualification = None
        reason = ''
        eligible = None
        try:
            wanted = self._normalize_report_formats(formats)
            requested = (('final' if bool(final) else 'diagnostic')
                         if requested_kind is None else
                         str(requested_kind or '').strip().lower())
            if requested not in _REPORT_KINDS:
                raise ValueError(
                    'requested_kind 必须为 final、diagnostic 或 draft')
            proj = self._load_project_for_path((path or '').strip())
            if proj is None:
                return self._report_failure_envelope(
                    '项目不存在或 project.yaml 已被移动')
            target = os.path.abspath(os.path.normpath(str(out_dir or '').strip()))
            if not str(out_dir or '').strip():
                return self._report_failure_envelope('未指定报告目录')
            os.makedirs(target, exist_ok=True)
            summary = self._adsorption.delta_e_rows(proj)
            eligible, reason = self._final_report_gate(proj, summary)
            report_kind = ('final' if requested == 'final' and eligible else
                           'draft' if requested == 'draft' else 'diagnostic')
            qualification = ('adsorption_result_verified'
                             if report_kind == 'final' else 'diagnostic')
            fed, fed_reason = self._proj_fed(proj, summary)
            frozen_input_fingerprint = self._report_input_fingerprint(proj, summary)
            frozen_project_id = str(
                proj.get('project_uuid') or proj.get('name') or '')
            figure_dir = os.path.join(target, 'figures')
            figures, figure_files = self._project_report_figures(
                proj, summary, fed, figure_dir)
            model = self._project_report_model(
                proj, summary, fed, report_kind=report_kind, figures=figures)
            model.update({
                'scientific_qualification': (
                    'adsorption_result_verified' if report_kind == 'final'
                    else 'diagnostic'),
                'claim_ceiling': 'electronic_adsorption_screen',
            })
            if reason and report_kind == 'diagnostic':
                model['limitations'] = [f'最终报告门禁未通过：{reason}',
                                        *model.get('limitations', [])]
            if fed_reason:
                model['limitations'] = [f'自由能台阶未生成：{fed_reason}',
                                        *model.get('limitations', [])]
            content_hasher = getattr(self._paper(), 'report_content_sha256', None)
            if not callable(content_hasher):
                from vcstudio.project.paper_report import report_content_sha256

                content_hasher = report_content_sha256
            report_model_sha256 = str(content_hasher(model)).lower()
            contracts = self._project_report_contracts(
                proj, path, summary, fed,
                requested_kind=requested,
                report_kind=report_kind,
                formats=wanted,
                eligible_final=eligible,
                gate_reason=reason,
                report_model_sha256=report_model_sha256,
            )
            model.update(self._json_safe_report_result(contracts))
            frozen_scientific_fingerprint = contracts['input_fingerprint']
            safe_stem = self._safe_report_stem(
                stem or f'{proj.get("name") or "project"}_吸附能评估报告')
            rendered = self._json_safe_report_result(
                self._paper().render_report_bundle(
                    model, target, stem=safe_stem, formats=wanted))
            rendered.setdefault('ok', True)
            rendered_files = (dict(rendered.get('files') or {})
                              if isinstance(rendered.get('files'), dict) else {})
            sidecar_files = (rendered.get('sidecar_files')
                             if isinstance(rendered.get('sidecar_files'), dict)
                             else {})
            model_file = str(
                rendered.get('model_file') or sidecar_files.get('model')
                or rendered_files.get('model') or '')
            missing_formats = [
                fmt for fmt in wanted
                if not rendered_files.get(fmt)
                or not os.path.isfile(str(rendered_files.get(fmt)))
            ]
            renderer_kinds = {
                str(rendered.get(field) or '').strip().lower()
                for field in ('scientific_status', 'report_kind')
                if str(rendered.get(field) or '').strip()
            }
            renderer_fingerprint = str(
                rendered.get('input_fingerprint') or '').strip()
            renderer_report_model_sha256 = str(
                rendered.get('report_model_sha256') or '').strip().lower()
            renderer_qualification = str(
                rendered.get('scientific_qualification') or '').strip().lower()
            render_error = str(rendered.get('error') or '').strip()
            if rendered.get('ok') is False or render_error:
                rendered['ok'] = False
                rendered['artifact_status'] = 'failed'
                rendered['error'] = render_error or '报告渲染器返回失败状态'
            elif missing_formats:
                rendered['ok'] = False
                rendered['artifact_status'] = 'failed'
                rendered['error'] = ('报告渲染器未产出所请求格式：'
                                     + '、'.join(sorted(missing_formats)))
            elif not model_file or not os.path.isfile(model_file):
                rendered['ok'] = False
                rendered['artifact_status'] = 'failed'
                rendered['error'] = '报告渲染器未产出冻结 model sidecar'
            elif renderer_kinds and renderer_kinds != {report_kind}:
                rendered['ok'] = False
                rendered['artifact_status'] = 'failed'
                rendered['error'] = (
                    f'报告渲染器科学状态不一致：预期 {report_kind}，'
                    f'实际 {"、".join(sorted(renderer_kinds))}')
            elif (renderer_qualification
                  and renderer_qualification
                  != str(contracts['scientific_qualification']).lower()):
                rendered['ok'] = False
                rendered['artifact_status'] = 'failed'
                rendered['error'] = '报告渲染器科学资格与冻结验证不一致'
            elif (renderer_fingerprint
                  and renderer_fingerprint != frozen_scientific_fingerprint):
                rendered['ok'] = False
                rendered['artifact_status'] = 'failed'
                rendered['error'] = '报告渲染器输入指纹与冻结快照不一致'
            elif (renderer_report_model_sha256
                  and renderer_report_model_sha256 != report_model_sha256):
                rendered['ok'] = False
                rendered['artifact_status'] = 'failed'
                rendered['error'] = '报告渲染器正文指纹与冻结验证不一致'
            marker = None
            if record_artifact and rendered.get('ok') is not False:
                marker_files = dict(rendered_files)
                marker_files['model'] = model_file
                contract_files = rendered.get('contract_files') or {}
                if not isinstance(contract_files, dict):
                    raise TypeError('报告渲染器 contract_files 必须为对象')
                for key, value in contract_files.items():
                    marker_files[f'contract_{key}'] = value
                if rendered.get('manifest'):
                    marker_files.setdefault('manifest', rendered.get('manifest'))
                try:
                    marker = self._persist_report_marker(
                        proj, summary, marker_files,
                        kind=report_kind,
                        reason=reason,
                        figures_dir=figure_dir,
                        model_sha256=rendered.get('model_sha256'),
                        report_model_sha256=rendered.get('report_model_sha256'),
                        contracts=(rendered.get('contracts')
                                   or contracts.get('contract_refs') or {}),
                        scientific_qualification=(
                            contracts.get('scientific_qualification') or 'diagnostic'),
                        manifest=rendered.get('manifest'),
                        project_path=path,
                        expected_input_fingerprint=frozen_input_fingerprint,
                        expected_scientific_fingerprint=frozen_scientific_fingerprint,
                        expected_project_id=frozen_project_id,
                    )
                except _ReportInputChanged as marker_exc:
                    rendered['ok'] = False
                    rendered['marker_error'] = str(marker_exc)
                    rendered['artifact_status'] = 'generated_unrecorded'
                    rendered['stale_input'] = True
                    rendered['error'] = str(marker_exc)
                except Exception as marker_exc:          # noqa: BLE001
                    rendered['ok'] = False
                    rendered['marker_error'] = str(marker_exc)
                    rendered['artifact_status'] = 'generated_unrecorded'
                    rendered['error'] = str(marker_exc)
            rendered.update({
                'kind': report_kind,
                'scientific_status': report_kind,
                'scientific_qualification': contracts['scientific_qualification'],
                'requested_kind': requested,
                'eligible_final': eligible,
                'publication_gate_status': (
                    'eligible' if eligible else 'blocked'),
                'desired_report_kind': ('final' if eligible else 'diagnostic'),
                'gate_reason': reason,
                'figures': figure_files,
                'marker': marker,
                'error': rendered.get('error'),
            })
            if rendered.get('ok') is False:
                generated_unrecorded = (
                    rendered.get('artifact_status') == 'generated_unrecorded')
                return self._report_failure_envelope(
                    rendered.get('error'), kind=report_kind,
                    qualification=contracts['scientific_qualification'],
                    gate_reason=reason,
                    artifact_status=rendered.get('artifact_status') or 'failed',
                    preserve_artifact=generated_unrecorded,
                    files=rendered_files,
                    requested_kind=requested,
                    eligible_final=eligible,
                    publication_gate_status=(
                        'eligible' if eligible else 'blocked'),
                    desired_report_kind=('final' if eligible else 'diagnostic'),
                    stale_input=bool(rendered.get('stale_input')),
                    marker_error=rendered.get('marker_error'),
                    manifest=(rendered.get('manifest')
                              if generated_unrecorded else None),
                    model_file=(model_file if generated_unrecorded else None),
                    contract_files=(rendered.get('contract_files')
                                    if generated_unrecorded else {}),
                )
            rendered.setdefault('artifact_status', 'complete')
            return rendered
        except Exception as e:                            # noqa: BLE001
            gate_fields = ({
                'publication_gate_status': (
                    'eligible' if eligible else 'blocked'),
                'desired_report_kind': ('final' if eligible else 'diagnostic'),
            } if eligible is not None else {})
            return self._report_failure_envelope(
                e, kind=report_kind, qualification=qualification,
                gate_reason=reason,
                requested_kind=(str(requested_kind or '').strip().lower()
                                or None),
                **gate_fields)
