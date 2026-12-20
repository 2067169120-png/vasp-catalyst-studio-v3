"""项目和作业标识解析、绑定与公开投影。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from collections import Counter


class ProjectIdentity:
    """项目和作业标识解析、绑定与公开投影。"""
    @staticmethod
    def _workspace_path_key(path):
        return os.path.normcase(os.path.normpath(str(path or '')))

    @staticmethod
    def _workspace_project_id(path, project=None):
        """Return a stable opaque id without exposing the registry path."""
        project = project if isinstance(project, dict) else {}
        prepared = project.get('preparation') or {}
        raw_uuid = str(project.get('project_uuid') or
                       (prepared.get('project_uuid') if isinstance(prepared, dict) else '') or '')
        compact = raw_uuid.strip().lower().replace('-', '')
        if re.fullmatch(r'[a-f0-9]{32}', compact):
            return f'project-{compact}'
        canonical = os.path.normcase(os.path.realpath(os.path.abspath(
            os.path.expanduser(str(path or '')))))
        digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:24]
        return f'registry-{digest}'

    _PROJECT_ID_RE = re.compile(
        r'(?:project-[a-f0-9]{32}|registry-[a-f0-9]{24})')

    @staticmethod
    def _canonical_project_path(path):
        """Canonicalise one server-held registry locator for internal use."""
        locator = str(path or '').strip()
        if not locator:
            raise ValueError('registered project locator is empty')
        return os.path.realpath(os.path.abspath(os.path.expanduser(locator)))

    @classmethod
    def _project_identity_fingerprint(cls, path, project):
        """Fingerprint only stable identity fields, not mutable project facts."""
        project = project if isinstance(project, dict) else {}
        preparation = project.get('preparation') or {}
        payload = {
            'path': cls._workspace_path_key(cls._canonical_project_path(path)),
            'project_id': cls._workspace_project_id(path, project),
            'project_uuid': str(project.get('project_uuid') or ''),
            'prepared_project_uuid': str(
                preparation.get('project_uuid')
                if isinstance(preparation, dict) else ''),
        }
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8')
        return hashlib.sha256(encoded).hexdigest()

    def _projection_manifest(self, directory, manifests):
        """只在一次只读投影内共享成员清单，保留未找到的结果。"""
        if manifests is None:
            return self._manifest.load_manifest(directory)
        key = self._workspace_path_key(directory)
        if key not in manifests:
            manifests[key] = self._manifest.load_manifest(directory)
        return manifests[key]

    @staticmethod
    def _project_read_view(project, document, *, virtual_drive=''):
        """Resolve members for display only. Keep the document used for actions unchanged."""
        root = os.path.dirname(document)
        # The on-disk loader requires members. Summary-only adapters may omit it.
        members = project.get('members', {})
        if not isinstance(members, dict):
            raise ValueError('invalid project members')

        def directory(raw):
            value = os.fspath(raw)
            if (not isinstance(value, str) or not value.strip() or '\0' in value
                    or '://' in value or value.replace('\\', '/').startswith('//')):
                raise ValueError('invalid project directory')
            if value.startswith('/'):
                return virtual_drive + value
            if os.path.isabs(value):
                return value
            if os.path.splitdrive(value)[0] or ':' in value.replace('\\', '/').partition('/')[0]:
                raise ValueError('ambiguous project directory')
            return os.path.normpath(os.path.join(root, value))

        def collection(raw, *, mapping=True):
            if mapping and isinstance(raw, dict):
                return {key: directory(item) for key, item in raw.items()}
            if isinstance(raw, (tuple, list)):
                return [directory(item) for item in raw]
            raise ValueError('invalid project collection')

        resolved = dict(members)
        for key in ('clean_slab', 'gas_ref'):
            if members.get(key) not in (None, ''):
                resolved[key] = directory(members[key])
        if members.get('configs') is not None:
            resolved['configs'] = collection(members['configs'], mapping=False)
        if members.get('molecules') is not None:
            resolved['molecules'] = collection(members['molecules'])
        view = {**project, 'members': resolved}
        if project.get('species_ref_jobs') is not None:
            view['species_ref_jobs'] = collection(project['species_ref_jobs'])
        # Relative config_species keys also follow the actual document after a move.
        # The original root and member values remain on the operation record.
        if resolved != members or view.get('species_ref_jobs') != project.get('species_ref_jobs'):
            view['root'] = root
        if virtual_drive and isinstance(project.get('standalone'), (list, tuple, dict)):
            view['standalone'] = collection(project['standalone'])
        return view

    def _project_registry_snapshot(self, *, include_progress=True, manifests=None):
        """Build the single private project identity authority.

        Browser DTOs are projected from ``public_rows``.  Filesystem locators
        and loaded project dictionaries exist only in the private ``records``
        and ``by_id`` members.  Duplicate identities are deliberately retained
        in ``by_id`` so resolution can fail closed rather than selecting one.
        """
        # 生产注册表的普通列表兼容旧调用者，遇错返回空。只读界面须区分
        # 空库、单条失效和整个文件损坏；注入的旧适配器仍只需 list_projects。
        registry = getattr(self._adsorption, 'project_registry', None)
        if registry is not None and hasattr(registry, 'read_project_locators'):
            locators = registry.read_project_locators(self._adsorption.default_registry_path())
        else:
            locators = list(self._adsorption.list_projects())
        identities = Counter()
        records = []
        failures = []
        for index, raw_locator in enumerate(locators, start=1):
            try:
                if not isinstance(raw_locator, (str, os.PathLike)) or not str(raw_locator).strip():
                    raise ValueError('invalid registry locator')
                project = self._adsorption.load_project(raw_locator)
                if not isinstance(project, dict):
                    raise ValueError('registered project is unreadable')
                path = self._canonical_project_path(raw_locator)
                project_id = self._workspace_project_id(path, project)
                # A damaged member cannot turn another copy of the same UUID into
                # a unique, actionable identity.
                identities[project_id] += 1
                document = os.path.join(path, 'project.yaml') if os.path.isdir(path) else path
                view = self._project_read_view(project, document)
                member_dirs = self._project_member_dirs(view)
                references = project.get('species_ref_jobs') or {}
                # Old lists contain directories, not species labels.
                reference_species = sorted(
                    self._workspace_public_text(species) for species in references
                    if str(species).strip()) if isinstance(references, dict) else []
                public = {
                    'project_id': project_id,
                    'name': self._workspace_public_text(project.get('name')),
                    'n_members': len(member_dirs),
                    'reference_mode': (
                        'species' if references else
                        'single' if (project.get('members') or {}).get('gas_ref')
                        else 'none'),
                    'reference_species': reference_species,
                    'n_species_refs': len(reference_species),
                }
                # 角色映射和管线拥有自己的作业读数，省去额外的进度扫描。
                if include_progress:
                    # Standalone jobs are visible in project runs, never part of the
                    # adsorption denominator or a source of submission authority.
                    if project.get('standalone'):
                        standalone = sum(1 for _, role in self._registered_job_roles({
                            'project': project, 'document': document,
                            'posix_locator': os.name == 'nt' and str(raw_locator).startswith('/'),
                        }) if role == 'standalone')
                        if standalone:
                            public['n_standalone'] = standalone
                    public['n_done'] = sum(
                        1 for member_dir in member_dirs
                        if ((self._projection_manifest(member_dir, manifests) or {}).get('state')
                            == 'DONE'))
                records.append({
                    'registry_index': index,
                    'project_id': project_id,
                    'request_project_id': project_id,
                    'path': path,
                    'project': project,
                    'document': document,
                    'posix_locator': os.name == 'nt' and str(raw_locator).startswith('/'),
                    'read_view': view,
                    'identity_fingerprint': self._project_identity_fingerprint(
                        path, project),
                    'public': public,
                })
            except Exception:                             # noqa: BLE001 safe registry projection
                failures.append({
                    'project_ref': f'registered-project-{index}',
                    'code': 'project_unreadable',
                    'message': 'Registered project could not be read.',
                })

        by_id = {}
        for record in records:
            by_id.setdefault(record['project_id'], []).append(record)
        duplicate_ids = {key for key, count in identities.items() if count > 1}
        public_rows = [
            copy.deepcopy(record['public']) for record in records
            if record['project_id'] not in duplicate_ids
        ]
        return {
            'registered_total': len(locators),
            'records': records,
            'by_id': by_id,
            'duplicate_ids': duplicate_ids,
            'public_rows': public_rows,
            'failures': failures,
        }

    def _resolve_project_id(self, project_id, *, snapshot=None):
        """Resolve exactly one opaque ID; paths, unknown IDs and duplicates fail."""
        identifier = str(project_id or '').strip().lower()
        if not self._PROJECT_ID_RE.fullmatch(identifier):
            raise ValueError('project_id is not a registered opaque identity')
        authority = snapshot or self._project_registry_snapshot()
        matches = authority['by_id'].get(identifier) or []
        if len(matches) != 1 or identifier in authority.get('duplicate_ids', ()):
            raise LookupError('project identity is missing or ambiguous')
        record = dict(matches[0])
        record['request_project_id'] = identifier
        return record

    def _resolve_project_ids(self, project_ids, *, min_count=1, max_count=None):
        """Resolve an ordered, duplicate-free opaque project-ID sequence."""
        if isinstance(project_ids, (str, bytes)) or project_ids is None:
            raise TypeError('project_ids must be a sequence of opaque identities')
        identifiers = [str(item or '').strip().lower() for item in project_ids]
        if len(identifiers) < int(min_count):
            raise ValueError(f'at least {int(min_count)} project identities are required')
        if max_count is not None and len(identifiers) > int(max_count):
            raise ValueError(f'at most {int(max_count)} project identities are allowed')
        if len(identifiers) != len(set(identifiers)):
            raise ValueError('project_ids must not contain duplicate identities')
        snapshot = self._project_registry_snapshot()
        return [self._resolve_project_id(item, snapshot=snapshot)
                for item in identifiers]

    def _project_records_for_request(
            self, anchor, request=None, *, include_registry=False):
        """Collect every opaque project identity one public request may consume."""
        identifiers = [anchor['request_project_id']]
        if isinstance(request, dict):
            comparison = request.get('comparison_project_ids')
            if isinstance(comparison, (list, tuple)):
                identifiers.extend(str(item or '').strip() for item in comparison)
            spec = request.get('spec')
            scope = spec.get('scope') if isinstance(spec, dict) else None
            scoped = scope.get('project_ids') if isinstance(scope, dict) else None
            if isinstance(scoped, (list, tuple)):
                identifiers.extend(str(item or '').strip() for item in scoped)
        identifiers = list(dict.fromkeys(item for item in identifiers if item))
        if include_registry:
            snapshot = self._project_registry_snapshot()
            identifiers.extend(
                record['project_id'] for record in snapshot['records']
                if record['project_id'] not in snapshot['duplicate_ids'])
            identifiers = list(dict.fromkeys(identifiers))
        if identifiers == [anchor['request_project_id']]:
            return [anchor]
        return self._resolve_project_ids(identifiers, min_count=1)

    def _active_project_bindings(self):
        bindings = getattr(self._project_identity_local, 'bindings', None)
        return bindings if isinstance(bindings, dict) else {}

    @staticmethod
    def _identity_mismatch_message():
        return 'identity_mismatch'

    def _assert_project_binding(self, record, loaded):
        """Reject a reload whose identity differs from the resolved request."""
        if not isinstance(loaded, dict):
            raise RuntimeError(self._identity_mismatch_message())
        current_id = self._workspace_project_id(record['path'], loaded)
        current_fingerprint = self._project_identity_fingerprint(
            record['path'], loaded)
        if (current_id != record['request_project_id']
                or current_fingerprint != record['identity_fingerprint']):
            raise RuntimeError(self._identity_mismatch_message())
        return loaded

    def _rebind_project_record(self, record):
        """Reload and validate one record immediately before/after private use."""
        try:
            loaded = self._adsorption.load_project(record['path'])
        except Exception as exc:                          # noqa: BLE001 fail closed
            raise RuntimeError(self._identity_mismatch_message()) from exc
        return self._assert_project_binding(record, loaded)

    def _load_project_for_path(self, path):
        """Load a project and enforce the active browser-request binding, if any."""
        try:
            key = self._workspace_path_key(self._canonical_project_path(path))
        except Exception:                                 # noqa: BLE001 normal load semantics
            return self._adsorption.load_project(path)
        record = self._active_project_bindings().get(key)
        try:
            loaded = self._adsorption.load_project(path)
        except Exception as exc:                          # noqa: BLE001 fail closed when bound
            if record:
                raise RuntimeError(self._identity_mismatch_message()) from exc
            raise
        return self._assert_project_binding(record, loaded) if record else loaded

    def _call_with_project_bindings(self, records, invoke, *, failure=None):
        """Run one private operation under resolve/rebind identity authority."""
        records = list(records or [])
        try:
            with self._project_identity_lock:
                previous = getattr(self._project_identity_local, 'bindings', None)
                bindings = dict(previous) if isinstance(previous, dict) else {}
                for record in records:
                    key = self._workspace_path_key(
                        self._canonical_project_path(record['path']))
                    bindings[key] = record
                self._project_identity_local.bindings = bindings
                try:
                    for record in records:
                        self._rebind_project_record(record)
                    result = invoke()
                    for record in records:
                        self._rebind_project_record(record)
                    return result
                finally:
                    if previous is None:
                        try:
                            del self._project_identity_local.bindings
                        except AttributeError:
                            pass
                    else:
                        self._project_identity_local.bindings = previous
        except RuntimeError as exc:
            if str(exc) != self._identity_mismatch_message() or failure is None:
                raise
            return self._project_identity_mismatch(**failure)

    @classmethod
    def _project_identity_mismatch(cls, **extra):
        return {
            'ok': False,
            **extra,
            'error_code': 'identity_mismatch',
            'error': cls._identity_mismatch_message(),
        }

    @classmethod
    def _project_public_result(cls, value):
        """Redact diagnostic text while preserving legitimate output artifacts."""
        if isinstance(value, dict):
            projected = {}
            for key, item in value.items():
                if key in {'error', 'message', 'reason', 'gate_reason'} and item is not None:
                    projected[key] = cls._workspace_public_text(item) or None
                elif key in {'warnings', 'advisories'} and isinstance(item, (list, tuple)):
                    projected[key] = [cls._workspace_public_text(entry)
                                      for entry in item]
                else:
                    projected[key] = cls._project_public_result(item)
            return projected
        if isinstance(value, list):
            return [cls._project_public_result(item) for item in value]
        if isinstance(value, tuple):
            return [cls._project_public_result(item) for item in value]
        return value

    @classmethod
    def _project_identity_failure(cls, **extra):
        """Return a path-free public failure for any resolver rejection."""
        return {
            'ok': False,
            **extra,
            'error': 'The project identity is not registered or is ambiguous.',
        }

    def _project_locator_projection(self, value, records):
        """Replace registered-project locators in an otherwise public result."""
        by_path = {}
        by_uuid = {}
        for record in records:
            project_id = record['project_id']
            project_path = self._workspace_path_key(record['path'])
            project_root = self._workspace_path_key(
                os.path.dirname(record['path']))
            by_path[project_path] = project_id
            by_path[project_root] = project_id
            raw_uuid = str(record['project'].get('project_uuid') or '').strip()
            if raw_uuid:
                by_uuid[raw_uuid] = project_id

        def project(value):
            if isinstance(value, dict):
                current = dict(value)
                matched = None
                for key in ('path', 'project_path', 'root'):
                    raw = current.get(key)
                    if not isinstance(raw, str) or not raw.strip():
                        continue
                    try:
                        candidate = self._workspace_path_key(
                            self._canonical_project_path(raw))
                    except Exception:                     # noqa: BLE001 non-path public value
                        candidate = ''
                    if candidate in by_path:
                        matched = by_path[candidate]
                        current.pop(key, None)
                raw_uuid = str(current.get('project_uuid') or '').strip()
                if raw_uuid in by_uuid:
                    matched = matched or by_uuid[raw_uuid]
                    current.pop('project_uuid', None)
                if matched:
                    current['project_id'] = matched
                return {key: project(item) for key, item in current.items()}
            if isinstance(value, (list, tuple)):
                return [project(item) for item in value]
            return value

        return self._project_public_result(project(value))

    @staticmethod
    def _workspace_job_id(job_dir, manifest=None):
        manifest = manifest if isinstance(manifest, dict) else {}
        candidate = str(manifest.get('job_uuid') or manifest.get('job_id') or '').strip()
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', candidate):
            return candidate
        canonical = os.path.normcase(os.path.realpath(os.path.abspath(
            os.path.expanduser(str(job_dir or '')))))
        digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:24]
        return f'job-{digest}'

    def _resolve_workspace_job_id(self, job_id):
        """Resolve exactly one ledger-owned opaque job identity, never a path."""
        identifier = str(job_id or '').strip()
        if (not identifier or len(identifier) > 160
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:~-]{0,159}', identifier)):
            raise ValueError('job_id is not a registered opaque identity')
        matches = []
        for job_dir, manifest in self._ledger.load_all():
            if not isinstance(manifest, dict):
                continue
            if self._workspace_job_id(job_dir, manifest) == identifier:
                matches.append((job_dir, manifest))
        if len(matches) != 1:
            raise LookupError('job identity is missing or ambiguous')
        return {'job_id': identifier, 'job_dir': matches[0][0],
                'manifest': matches[0][1]}

    @staticmethod
    def _workspace_public_text(value, limit=400):
        """Redact local/UNC paths from context text that may reach an assistant."""
        text = str(value or '')
        remote_urls = []

        def preserve_remote_url(match):
            remote_urls.append(match.group(0))
            return f'<workspace-remote-url-{len(remote_urls) - 1}>'

        text = re.sub(r'(?i)\b(?:https?|s3)://[^\s,;，；]+',
                      preserve_remote_url, text)
        text = re.sub(r'(?i)\bfile:(?://+|\\+)[^\s,;，；]+',
                      '<local-path>', text)
        text = re.sub(r'(?i)\b[A-Z]:[\\/][^\s,;，；]+', '<local-path>', text)
        text = re.sub(r'(?<![:A-Za-z0-9])(?:\\\\|//)[^\\/\s,;，；]+'
                      r'[\\/][^\s,;，；]+', '<local-path>', text)
        # Preserve URLs and canonical ``#/`` routes while redacting general
        # POSIX absolute paths, including /mnt, /opt, /srv and custom roots.
        # A slash joining Chinese terms (气相/逐物种参考态) is not a path.
        text = re.sub(r'(?<![#/A-Za-z0-9_])'
                      r'(?!(?<=[\u3400-\u9fff])/[\u3400-\u9fff]+(?:[\s,;，；。]|$))'
                      r'/(?!/)[^\s,;，；]+',
                      '<local-path>', text)
        for index, url in enumerate(remote_urls):
            text = text.replace(f'<workspace-remote-url-{index}>', url)
        return text[:max(0, int(limit))]
