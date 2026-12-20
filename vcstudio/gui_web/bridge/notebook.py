"""项目笔记、附件选择和人工审阅记录。"""
from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping

from vcstudio.shared.digests import sha256_file as _sha256_file

from .services import service_initializer


class ResearchNotebook:
    """项目笔记、附件选择和人工审阅记录。"""
    @service_initializer
    def _research_notebook_attachment_registry(self):
        if self._research_notebook_attachments is None:
            from vcstudio.project.research_notebook import AttachmentSelections

            self._research_notebook_attachments = AttachmentSelections()
        return self._research_notebook_attachments

    @staticmethod
    def _research_notebook_private_field(key):
        """Deny authority-bearing fields at the browser DTO boundary."""
        normalized = str(key or '').strip().lower().replace('-', '_')
        if normalized in {
                'attachment_selection_token', 'idempotency_key'}:
            return False
        if normalized in {
                'path', 'root', 'directory', 'dir', 'locator', 'destination',
                'cwd', 'workdir', 'remote_dir', 'local_dir', 'host',
                'hostname', 'username', 'user', 'uri', 'url', 'endpoint',
                'command', 'cmd', 'argv', 'script', 'shell', 'environment',
                'env', 'password', 'passphrase', 'secret', 'credential',
                'private_key', 'api_key', 'access_key', 'secret_key',
                'key_material', 'auth_token', 'access_token', 'refresh_token',
            }:
            return True
        return normalized.endswith((
            '_path', '_root', '_directory', '_dir', '_locator',
            '_destination', '_cwd', '_workdir', '_hostname', '_host',
            '_username', '_uri', '_url', '_endpoint', '_command', '_cmd',
            '_argv', '_script', '_shell', '_password', '_passphrase',
            '_secret', '_credential', '_private_key', '_api_key',
            '_access_token', '_refresh_token',
        ))

    @classmethod
    def _research_notebook_public_dto(cls, value):
        """Recursively project one JSON-safe, path/secret/command-free DTO."""
        from vcstudio.project.research_notebook import redact_public_text

        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if isinstance(value, str):
            return redact_public_text(value)
        if isinstance(value, Mapping):
            return {
                str(key): cls._research_notebook_public_dto(child)
                for key, child in value.items()
                if (isinstance(key, str)
                    and not cls._research_notebook_private_field(key))
            }
        if isinstance(value, (list, tuple)):
            return [cls._research_notebook_public_dto(child) for child in value]
        return None

    @staticmethod
    def _research_notebook_idempotency_key(value):
        """Require an explicit opaque operation key at the public API seam."""
        if (not isinstance(value, str) or not value
                or len(value) > 160
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}', value)):
            raise ValueError('notebook idempotency key is missing or invalid')
        return value

    @staticmethod
    def _research_notebook_operation_receipt(created, idempotency_key):
        """Verify the stable core receipt before it crosses into the browser."""
        receipt = created.get('operation_receipt') if isinstance(created, dict) else None
        required = {
            'idempotency_key', 'request_digest', 'revision', 'record_id',
            'record_digest', 'replayed',
        }
        if (not isinstance(receipt, dict) or set(receipt) != required
                or receipt.get('idempotency_key') != idempotency_key
                or not isinstance(receipt.get('request_digest'), str)
                or not re.fullmatch(r'[0-9a-f]{64}', receipt['request_digest'])
                or isinstance(receipt.get('revision'), bool)
                or not isinstance(receipt.get('revision'), int)
                or receipt['revision'] < 1
                or not isinstance(receipt.get('record_id'), str)
                or not re.fullmatch(r'rn-[0-9a-f]{32}', receipt['record_id'])
                or not isinstance(receipt.get('record_digest'), str)
                or not re.fullmatch(r'[0-9a-f]{64}', receipt['record_digest'])
                or not isinstance(receipt.get('replayed'), bool)
                or created.get('record_id') != receipt['record_id']
                or created.get('revision') != receipt['revision']
                or created.get('record_digest') != receipt['record_digest']):
            raise ValueError('notebook operation receipt is missing or invalid')
        return dict(receipt)

    @staticmethod
    def _research_notebook_error(exc):
        from vcstudio.project.research_notebook import NotebookError, redact_public_text

        if isinstance(exc, NotebookError):
            return redact_public_text(str(exc))[:500]
        return 'Research Notebook request failed.'

    @staticmethod
    def _research_notebook_manifest_summary(manifest):
        """Return the complete strict public projection used by job evidence."""
        from vcstudio.project.research_notebook import public_job_manifest_projection

        return public_job_manifest_projection(manifest)

    @staticmethod
    def _research_notebook_expected(value):
        if not isinstance(value, dict) or set(value) != {
                'revision', 'head_digest', 'project_identity_digest'}:
            raise ValueError('notebook expected guard fields are invalid')
        revision = value.get('revision')
        head = value.get('head_digest')
        identity = value.get('project_identity_digest')
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ValueError('notebook expected revision is invalid')
        if (head is not None and (
                not isinstance(head, str)
                or not re.fullmatch(r'[0-9a-f]{64}', head))):
            raise ValueError('notebook expected head digest is invalid')
        if (not isinstance(identity, str)
                or not re.fullmatch(r'[0-9a-f]{64}', identity)):
            raise ValueError('notebook expected project identity is invalid')
        return {
            'revision': revision, 'head_digest': head,
            'project_identity_digest': identity,
        }

    @staticmethod
    def _research_notebook_assert_view_guard(view, expected):
        from vcstudio.project.research_notebook import NotebookRevisionConflict

        if not isinstance(view, dict) or view.get('ok') is not True:
            raise ValueError('notebook integrity is not current')
        if (view.get('revision') != expected['revision']
                or view.get('head_digest') != expected['head_digest']
                or view.get('project_identity_digest')
                != expected['project_identity_digest']):
            raise NotebookRevisionConflict(
                int(view.get('revision') or 0), view.get('head_digest'))

    @staticmethod
    def _research_notebook_ledger(record):
        from vcstudio.project.research_notebook import ResearchNotebook

        return ResearchNotebook(
            record['path'], record['project_id'],
            project_identity_digest=record['identity_fingerprint'])

    def _research_notebook_evidence_resolver(self, record):
        """Return one request-scoped resolver for opaque notebook links.

        Every lookup reloads authoritative project/report state.  Results are
        deliberately not cached across link binding and post-append projection.
        """
        from vcstudio.project.research_notebook import (
            authoritative_job_manifest_evidence,
            digest_json,
        )

        def resolve(link):
            kind = str((link or {}).get('kind') or '')
            identifier = str((link or {}).get('id') or '')
            revision_id = str((link or {}).get('report_revision_id') or '')
            resolved = {'status': 'missing', 'digest': None, 'route': None}
            if kind == 'project' and identifier == record['project_id']:
                loaded = self._rebind_project_record(record)
                resolved = {
                    'status': 'current',
                    'digest': self._project_identity_fingerprint(record['path'], loaded),
                    'route': {'id': 'project-overview',
                              'project_id': record['project_id']},
                }
            elif kind == 'job':
                loaded = self._rebind_project_record(record)
                matches = []
                for member_dir in self._project_member_dirs(loaded):
                    try:
                        manifest, summary = authoritative_job_manifest_evidence(
                            record['path'], member_dir)
                    except Exception:                    # noqa: BLE001 corrupt = missing
                        continue
                    if self._workspace_job_id(member_dir, manifest) == identifier:
                        matches.append(summary)
                if len(matches) == 1:
                    resolved = {
                        'status': 'current', 'digest': digest_json(matches[0]),
                        'route': {'id': 'run-jobs', 'project_id': record['project_id'],
                                  'job_id': identifier},
                    }
            elif kind in {'report_revision', 'source'}:
                from vcstudio.project.report_insights import (
                    StaleRevisionError,
                    load_frozen_revision,
                )

                wanted_revision = identifier if kind == 'report_revision' else revision_id
                try:
                    bundle = load_frozen_revision(
                        self._reports(), record['path'], wanted_revision)
                except StaleRevisionError:
                    bundle = None
                    resolved = {'status': 'stale', 'digest': None, 'route': None}
                except Exception:                       # noqa: BLE001 stale/missing evidence
                    bundle = None
                if bundle is not None and kind == 'report_revision':
                    resolved = {
                        'status': 'current',
                        'digest': str(bundle.entry.get('manifest_sha256') or ''),
                        'route': {'id': 'publish-versions',
                                  'project_id': record['project_id'],
                                  'revision_id': identifier},
                    }
                elif bundle is not None:
                    matches = [
                        source for source in bundle.snapshot.get('sources') or []
                        if isinstance(source, dict)
                        and str(source.get('source_id') or '') == identifier
                    ]
                    if len(matches) == 1:
                        source = matches[0]
                        locator = str(source.get('locator') or '')
                        declared = str(source.get('sha256') or '')
                        source_digest = declared or digest_json({
                            key: value for key, value in source.items()
                            if key != 'locator' and not str(key).endswith('_locator')
                        })
                        status = 'current'
                        if locator and declared:
                            candidate = (locator if os.path.isabs(locator) else os.path.join(
                                os.path.dirname(record['path']), locator))
                            try:
                                current_digest = _sha256_file(candidate)
                            except OSError:
                                status = 'missing'
                            else:
                                source_digest = current_digest
                                if current_digest != declared:
                                    status = 'stale'
                        resolved = {
                            'status': status,
                            'digest': source_digest,
                            'route': {'id': 'publish-versions',
                                      'project_id': record['project_id'],
                                      'revision_id': revision_id,
                                      'source_id': identifier},
                        }
            return resolved

        return resolve

    def _research_notebook_view(self, record):
        from vcstudio.project.research_notebook import (
            LINK_KINDS,
            NOTE_CATEGORIES,
            REVIEW_DECISIONS,
        )

        ledger = self._research_notebook_ledger(record)
        view = ledger.read(resolver=self._research_notebook_evidence_resolver(record))
        view['catalog'] = {
            'record_types': ['note', 'decision', 'review'],
            'note_categories': list(NOTE_CATEGORIES),
            'review_decisions': list(REVIEW_DECISIONS),
            'link_kinds': list(LINK_KINDS),
        }
        return self._research_notebook_public_dto(view)

    @classmethod
    def _research_notebook_failure(cls, exc, *, conflict_revision=None,
                                   conflict_head_digest=None):
        from vcstudio.project.research_notebook import PUBLIC_SCHEMA

        return cls._research_notebook_public_dto({
            'schema': PUBLIC_SCHEMA,
            'ok': False,
            'project_id': None,
            'revision': conflict_revision,
            'head_digest': conflict_head_digest,
            'project_identity_digest': None,
            'integrity_status': 'unknown',
            'records': [], 'active_records': [], 'review_todo': [],
            'denominator': {'records': 0, 'active': 0, 'review_todo': 0},
            'error_code': ('revision_conflict' if conflict_revision is not None
                           else 'notebook_error'),
            'error': cls._research_notebook_error(exc),
            'created_record_id': None, 'operation_receipt': None,
        })

    def research_notebook_bootstrap(self, project_id):
        """Read the project notebook and revalidate every evidence link."""
        try:
            record = self._report_workbench_project_record(project_id)
            return self._call_with_project_bindings(
                [record], lambda: self._research_notebook_view(record))
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_notebook_failure(exc)

    def research_notebook_pick_attachments(self, project_id, expected):
        """Select local attachments and return only a project-bound token."""
        schema = 'vcstudio.research-notebook-attachment-selection/v1'
        try:
            record = self._report_workbench_project_record(project_id)
            expected_guard = self._research_notebook_expected(expected)

            def select():
                ledger = self._research_notebook_ledger(record)
                before = ledger.read(
                    resolver=self._research_notebook_evidence_resolver(record))
                self._research_notebook_assert_view_guard(before, expected_guard)
                if self._dialog_fn is not None:
                    selected = self._dialog_fn('files')
                else:
                    import webview

                    window = webview.windows[0] if webview.windows else None
                    selected = (window.create_file_dialog(
                        webview.OPEN_DIALOG, allow_multiple=True) if window else None)
                if not selected:
                    return self._research_notebook_public_dto({
                        'schema': schema, 'ok': True, 'cancelled': True,
                        'selection_token': None, 'files': [], 'error': None,
                        'project_id': record['project_id'], **expected_guard,
                    })
                paths = [selected] if isinstance(selected, str) else list(selected)
                after = ledger.read(
                    resolver=self._research_notebook_evidence_resolver(record))
                self._research_notebook_assert_view_guard(after, expected_guard)
                value = self._research_notebook_attachment_registry().register(
                    paths, project_id=record['project_id'],
                    project_identity_digest=expected_guard['project_identity_digest'])
                return self._research_notebook_public_dto({
                    'schema': schema, 'ok': True, 'cancelled': False,
                    'error': None, 'project_id': record['project_id'],
                    **expected_guard, **value,
                })

            return self._call_with_project_bindings([record], select)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_notebook_public_dto({
                'schema': schema, 'ok': False, 'cancelled': False,
                'selection_token': None, 'files': [],
                'project_id': None, 'revision': None, 'head_digest': None,
                'project_identity_digest': None,
                'error': self._research_notebook_error(exc),
            })

    def research_notebook_append(self, project_id, request, expected,
                                 idempotency_key=None):
        """Append under revision, head-digest, and project-identity CAS."""
        from vcstudio.project.research_notebook import (
            NotebookError,
            NotebookRevisionConflict,
            bind_links,
        )

        try:
            record = self._report_workbench_project_record(project_id)
            expected_guard = self._research_notebook_expected(expected)
            operation_key = self._research_notebook_idempotency_key(
                idempotency_key)

            def append():
                if not isinstance(request, dict):
                    raise TypeError('notebook request must be an object')
                allowed = {
                    'record_type', 'category', 'body', 'actor', 'links',
                    'supersedes', 'review', 'ai_proposal',
                    'attachment_selection_token',
                }
                unknown = sorted(set(request) - allowed)
                if unknown:
                    raise NotebookError(
                        'notebook request contains unsupported fields: '
                        + ', '.join(unknown))
                resolver = self._research_notebook_evidence_resolver(record)
                links = bind_links(request.get('links') or [], resolver)
                attachments = []
                selection_token = str(
                    request.get('attachment_selection_token') or '').strip()
                if selection_token:
                    if self._research_notebook_attachments is None:
                        raise ValueError('attachment selection is unavailable or expired')
                    attachments = self._research_notebook_attachments.consume(
                        selection_token, project_id=record['project_id'],
                        project_identity_digest=expected_guard[
                            'project_identity_digest'],
                        idempotency_key=operation_key)
                ledger = self._research_notebook_ledger(record)
                created = ledger.append(
                    record_type=str(request.get('record_type') or ''),
                    category=str(request.get('category') or ''),
                    body=request.get('body'),
                    actor=request.get('actor'),
                    expected_revision=expected_guard['revision'],
                    expected_head_digest=expected_guard['head_digest'],
                    expected_project_identity=expected_guard[
                        'project_identity_digest'],
                    links=links,
                    supersedes=request.get('supersedes'),
                    review=request.get('review'),
                    ai_proposal=request.get('ai_proposal') is True,
                    attachments=attachments,
                    idempotency_key=operation_key,
                )
                receipt = self._research_notebook_operation_receipt(
                    created, operation_key)
                view = ledger.read(
                    resolver=self._research_notebook_evidence_resolver(record))
                view['created_record_id'] = created['record_id']
                view['operation_receipt'] = receipt
                return self._research_notebook_public_dto(view)

            return self._call_with_project_bindings([record], append)
        except NotebookRevisionConflict as exc:
            return self._research_notebook_failure(
                exc, conflict_revision=exc.current_revision,
                conflict_head_digest=exc.current_head_digest)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_notebook_failure(exc)

    def research_notebook_tombstone(self, project_id, record_id, reason,
                                    actor, expected, idempotency_key=None):
        from vcstudio.project.research_notebook import (
            NotebookRevisionConflict,
        )

        try:
            record = self._report_workbench_project_record(project_id)
            expected_guard = self._research_notebook_expected(expected)
            operation_key = self._research_notebook_idempotency_key(
                idempotency_key)

            def tombstone():
                ledger = self._research_notebook_ledger(record)
                deleted = ledger.tombstone(
                    record_id=record_id, reason=reason, actor=actor,
                    expected_revision=expected_guard['revision'],
                    expected_head_digest=expected_guard['head_digest'],
                    expected_project_identity=expected_guard[
                        'project_identity_digest'],
                    idempotency_key=operation_key)
                receipt = self._research_notebook_operation_receipt(
                    deleted, operation_key)
                view = ledger.read(
                    resolver=self._research_notebook_evidence_resolver(record))
                view['created_record_id'] = deleted['record_id']
                view['operation_receipt'] = receipt
                return self._research_notebook_public_dto(view)

            return self._call_with_project_bindings([record], tombstone)
        except NotebookRevisionConflict as exc:
            return self._research_notebook_failure(
                exc, conflict_revision=exc.current_revision,
                conflict_head_digest=exc.current_head_digest)
        except Exception as exc:                         # noqa: BLE001 public bridge
            return self._research_notebook_failure(exc)

    def _research_notebook_archive_payload(self, path, project_id,
                                            report_revision_id=None):
        """Internal capsule seam; never grants report or review authority."""
        record = self._resolve_project_id(project_id)
        if self._workspace_path_key(record['path']) != self._workspace_path_key(path):
            raise ValueError('notebook archive project binding mismatch')
        return self._research_notebook_ledger(record).archive_payload(
            report_revision_id=report_revision_id,
            resolver=self._research_notebook_evidence_resolver(record),
        )
