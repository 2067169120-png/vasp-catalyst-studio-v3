"""研究浏览器的注册表、文件快照及版本证据。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat as stat_mod

_RESEARCH_SOURCE_PATH_COMPONENT_LIMIT = 1024


class ResearchSources:
    """研究浏览器的注册表、文件快照及版本证据。"""
    def _research_registry_snapshot(self):
        """Load registry/project authority from strict no-follow byte snapshots."""
        import yaml

        from vcstudio.project.research_explorer import (
            MAX_PROJECT_BYTES,
            MAX_REGISTRY_BYTES,
            MAX_REGISTRY_RECORDS,
            _bounded_payload_size,
            authority_budget_failures,
        )

        failures = []
        source_files = {}
        source_rows = []
        registry_state = 'adapter'
        registry_path_fn = getattr(self._adsorption, 'default_registry_path', None)
        if callable(registry_path_fn):
            registry_path = os.path.abspath(os.path.expanduser(str(registry_path_fn())))
            try:
                captured = self._research_source_file_snapshot(registry_path)
                source_files[self._workspace_path_key(registry_path)] = captured
                source_rows.append({
                    'project_id': 'registry', 'kind': 'projects.json',
                    **captured['version'], 'available': True,
                })
                if len(captured['bytes']) > MAX_REGISTRY_BYTES:
                    raise ValueError('registry byte limit exceeded')
                data = json.loads(captured['bytes'].decode('utf-8'))
                items = data.get('projects') if isinstance(data, dict) else None
                if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
                    raise ValueError('registry shape is invalid')
                locators = list(items)
                registry_state = 'empty' if not locators else 'ready'
            except FileNotFoundError:
                locators = []
                registry_state = 'missing'
                failures.append({
                    'project_ref': 'registry', 'code': 'registry_missing',
                    'message': 'Research project registry is missing.',
                })
            except Exception:                            # noqa: BLE001 corrupt authority
                locators = []
                registry_state = 'corrupt'
                failures.append({
                    'project_ref': 'registry', 'code': 'registry_corrupt',
                    'message': 'Research project registry is corrupt.',
                })
        else:
            locators = list(self._adsorption.list_projects())
        if len(locators) > MAX_REGISTRY_RECORDS:
            return {
                'registered_total': len(locators), 'records': [],
                'duplicate_ids': set(), 'registry_state': 'over_limit',
                '_source_files': source_files, '_source_rows': source_rows,
                'failures': [*failures, {
                    'project_ref': 'registry',
                    'code': 'registry_limit_exceeded',
                    'message': 'Research registry exceeds its hard resource budget.',
                }],
            }
        records = []
        registry_bytes = 2
        for index, raw_locator in enumerate(locators, start=1):
            try:
                locator = os.path.abspath(os.path.expanduser(str(raw_locator)))
                locator_stat = os.lstat(locator)
                attributes = int(getattr(locator_stat, 'st_file_attributes', 0))
                reparse_marker = int(getattr(
                    stat_mod, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
                if (stat_mod.S_ISLNK(locator_stat.st_mode)
                        or attributes & reparse_marker):
                    raise OSError('project locator is a symlink or reparse point')
                path = (os.path.join(locator, 'project.yaml')
                        if stat_mod.S_ISDIR(locator_stat.st_mode) else locator)
                captured = self._research_source_file_snapshot(path)
                source_files[self._workspace_path_key(path)] = captured
                source_row = {
                    'project_id': f'registered-project-{index}',
                    'kind': 'project.yaml',
                    **captured['version'], 'available': True,
                }
                source_rows.append(source_row)
                if len(captured['bytes']) > MAX_PROJECT_BYTES:
                    failures.append({
                        'project_ref': f'registered-project-{index}',
                        'code': 'project_limit_exceeded',
                        'message': 'Registered project exceeds its byte budget.',
                    })
                    continue
                project = (self._adsorption.load_project(raw_locator)
                           if registry_state == 'adapter' else
                           yaml.safe_load(captured['bytes'].decode('utf-8')))
                if not isinstance(project, dict) or not project.get('members'):
                    raise ValueError('registered project is unreadable')
                project_id = self._workspace_project_id(path, project)
                source_row['project_id'] = project_id
                record = {
                    'project_id': project_id,
                    'request_project_id': project_id,
                    'path': path,
                    'project': project,
                    'identity_fingerprint': self._project_identity_fingerprint(
                        path, project),
                }
                limit_failures = authority_budget_failures(
                    [record], registry_total=1)
                if limit_failures:
                    failures.extend(limit_failures)
                    continue
                registry_bytes += _bounded_payload_size(
                    record, label='registry record', maximum=MAX_REGISTRY_BYTES)
                if registry_bytes > MAX_REGISTRY_BYTES:
                    failures.append({
                        'project_ref': 'registry',
                        'code': 'registry_limit_exceeded',
                        'message': 'Research registry exceeds its byte budget.',
                    })
                    break
                records.append(record)
            except Exception:                             # noqa: BLE001 safe registry read
                failures.append({
                    'project_ref': f'registered-project-{index}',
                    'code': 'project_unreadable',
                    'message': 'Registered project could not be read.',
                })
        aggregate_failures = authority_budget_failures(
            records, registry_total=len(locators))
        known = {
            (str(item.get('project_ref') or ''), str(item.get('code') or ''))
            for item in failures
        }
        failures.extend(
            item for item in aggregate_failures
            if (item['project_ref'], item['code']) not in known)
        by_id = {}
        for record in records:
            by_id.setdefault(record['project_id'], []).append(record)
        return {
            'registered_total': len(locators), 'records': records,
            'registry_state': registry_state,
            '_source_files': source_files, '_source_rows': source_rows,
            'duplicate_ids': {
                project_id for project_id, matches in by_id.items()
                if len(matches) != 1
            },
            'failures': failures,
        }

    @staticmethod
    def _research_windows_guard_chain(path):
        """Hold Windows no-delete handles so directory names cannot A→B→A."""
        if os.name != 'nt':
            return []
        import ctypes
        from ctypes import wintypes

        file_read_attributes = 0x0080
        generic_read = 0x80000000
        share_read_write = 0x00000001 | 0x00000002
        open_existing = 3
        backup_semantics = 0x02000000
        open_reparse_point = 0x00200000
        directory_attribute = 0x10
        reparse_attribute = 0x400
        invalid_handle = ctypes.c_void_p(-1).value
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = (
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        create_file.restype = wintypes.HANDLE
        get_attributes = kernel32.GetFileAttributesW
        get_attributes.argtypes = (wintypes.LPCWSTR,)
        get_attributes.restype = wintypes.DWORD
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)

        absolute = os.path.abspath(os.path.expanduser(str(path)))
        drive, tail = os.path.splitdrive(absolute)
        current = drive + os.path.sep if drive else os.path.sep
        components = [item for item in tail.split(os.path.sep) if item]
        handles = []
        try:
            for index, component in enumerate(components):
                current = os.path.join(current, component)
                attributes = int(get_attributes(current))
                if attributes == 0xFFFFFFFF:
                    error = ctypes.get_last_error()
                    if error in {2, 3}:
                        raise FileNotFoundError('source entity is missing')
                    raise OSError('source entity attributes are unavailable')
                is_directory = bool(attributes & directory_attribute)
                if attributes & reparse_attribute:
                    raise OSError('source path contains a symlink or reparse point')
                final = index == len(components) - 1
                if final and is_directory:
                    raise OSError('source entity is not a regular file')
                if not final and not is_directory:
                    raise OSError('source parent entity is not a directory')
                handle = create_file(
                    current,
                    generic_read if final else file_read_attributes,
                    share_read_write,
                    None,
                    open_existing,
                    open_reparse_point | (backup_semantics if is_directory else 0),
                    None,
                )
                if handle == invalid_handle:
                    error = ctypes.get_last_error()
                    if error in {2, 3}:
                        raise FileNotFoundError('source entity is missing')
                    raise OSError('source entity handle is unavailable')
                handles.append(handle)
            return handles
        except Exception:
            for handle in reversed(handles):
                close_handle(handle)
            raise

    @staticmethod
    def _research_close_windows_guards(handles):
        if os.name != 'nt':
            return
        import ctypes
        from ctypes import wintypes

        close_handle = ctypes.WinDLL(
            'kernel32', use_last_error=True).CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        for handle in reversed(handles):
            close_handle(handle)

    @staticmethod
    def _research_stat_is_reparse(info):
        """Recognize symlinks and Windows-style reparse metadata uniformly."""
        attributes = int(getattr(info, 'st_file_attributes', 0))
        marker = int(getattr(
            stat_mod, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
        return stat_mod.S_ISLNK(info.st_mode) or bool(attributes & marker)

    @classmethod
    def _research_posix_path_preflight(cls, absolute):
        """Bound and classify the complete root-to-leaf chain before opening."""
        def lstat_entity(candidate):
            try:
                return os.lstat(candidate)
            except FileNotFoundError:
                raise FileNotFoundError('source entity is missing') from None
            except OSError:
                raise OSError('source entity metadata is unavailable') from None

        components = [item for item in absolute.split(os.path.sep) if item]
        if (not components
                or len(components) > _RESEARCH_SOURCE_PATH_COMPONENT_LIMIT):
            raise OSError('source path component limit exceeded')
        current = os.path.sep
        root_info = lstat_entity(current)
        if cls._research_stat_is_reparse(root_info):
            raise OSError('source path contains a symlink or reparse point')
        if not stat_mod.S_ISDIR(root_info.st_mode):
            raise OSError('source root entity is not a directory')
        entities = [root_info]
        for index, component in enumerate(components):
            current = os.path.join(current, component)
            info = lstat_entity(current)
            if cls._research_stat_is_reparse(info):
                raise OSError('source path contains a symlink or reparse point')
            final = index == len(components) - 1
            if final and not stat_mod.S_ISREG(info.st_mode):
                raise OSError('source entity is not a regular file')
            if not final and not stat_mod.S_ISDIR(info.st_mode):
                raise OSError('source parent entity is not a directory')
            entities.append(info)
        return components, entities

    @classmethod
    def _research_posix_file_snapshot(cls, path):
        """Open a file relative to trusted directory descriptors without following."""
        from vcstudio.project.research_explorer import MAX_SOURCE_FILE_BYTES

        absolute = os.path.abspath(os.path.expanduser(str(path)))
        components, preflight = cls._research_posix_path_preflight(absolute)

        def entity_signature(info):
            return (
                int(info.st_dev), int(info.st_ino),
                int(stat_mod.S_IFMT(info.st_mode)),
            )

        directory_flags = (
            os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
            | getattr(os, 'O_NOFOLLOW', 0))
        try:
            root_descriptor = os.open(os.path.sep, directory_flags)
        except OSError:
            raise OSError('source root entity changed before open') from None
        descriptors = [root_descriptor]
        try:
            if (entity_signature(os.fstat(descriptors[0]))
                    != entity_signature(preflight[0])):
                raise OSError('source root entity changed before open')
            for index, component in enumerate(components[:-1]):
                try:
                    descriptor = os.open(
                        component, directory_flags, dir_fd=descriptors[-1])
                except OSError:
                    raise OSError(
                        'source directory entity changed before open') from None
                info = os.fstat(descriptor)
                if (not stat_mod.S_ISDIR(info.st_mode)
                        or entity_signature(info)
                        != entity_signature(preflight[index + 1])):
                    os.close(descriptor)
                    raise OSError('source directory entity changed before open')
                descriptors.append(descriptor)
            try:
                file_descriptor = os.open(
                    components[-1],
                    os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0),
                    dir_fd=descriptors[-1])
            except OSError:
                raise OSError('source file entity changed before open') from None
            descriptors.append(file_descriptor)
            before = os.fstat(file_descriptor)
            if not stat_mod.S_ISREG(before.st_mode):
                raise OSError('source entity is not a regular file')
            if (entity_signature(before)
                    != entity_signature(preflight[-1])):
                raise OSError('source file entity changed before open')
            if int(before.st_size) > MAX_SOURCE_FILE_BYTES:
                raise ValueError('source_file_limit_exceeded')
            chunks = []
            digest = hashlib.sha256()
            total = 0
            while True:
                chunk = os.read(file_descriptor, 1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_SOURCE_FILE_BYTES:
                    raise ValueError('source_file_limit_exceeded')
                chunks.append(chunk)
                digest.update(chunk)
            after = os.fstat(file_descriptor)
            if (int(before.st_dev), int(before.st_ino), int(before.st_size),
                    int(before.st_mtime_ns)) != (
                    int(after.st_dev), int(after.st_ino), int(after.st_size),
                    int(after.st_mtime_ns)):
                raise OSError('source_changed_during_hash')
            data = b''.join(chunks)
            return {'bytes': data, 'version': {
                'device': int(after.st_dev), 'inode': int(after.st_ino),
                'size': len(data), 'mtime_ns': int(after.st_mtime_ns),
                'sha256': digest.hexdigest(),
            }}
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    @classmethod
    def _research_source_file_snapshot(cls, path):
        """Read immutable bytes from one no-follow file/directory entity chain."""
        if os.name != 'nt':
            return cls._research_posix_file_snapshot(path)
        guards = cls._research_windows_guard_chain(path)
        try:
            return cls._research_source_file_snapshot_impl(path)
        finally:
            cls._research_close_windows_guards(guards)

    @classmethod
    def _research_source_file_snapshot_impl(cls, path):
        from vcstudio.project.research_explorer import MAX_SOURCE_FILE_BYTES

        def entity_signature(stat):
            return (
                int(stat.st_dev), int(stat.st_ino),
                int(stat_mod.S_IFMT(stat.st_mode)),
            )

        absolute = os.path.abspath(os.path.expanduser(str(path)))
        drive, tail = os.path.splitdrive(absolute)
        current = drive + os.path.sep if drive else os.path.sep
        components = [item for item in tail.split(os.path.sep) if item]
        parents = []
        for component in components[:-1]:
            current = os.path.join(current, component)
            parent_stat = os.lstat(current)
            if cls._research_stat_is_reparse(parent_stat):
                raise OSError('source path contains a symlink or reparse point')
            if not stat_mod.S_ISDIR(parent_stat.st_mode):
                raise OSError('source parent entity is not a directory')
            parents.append((current, entity_signature(parent_stat)))

        before_path = os.lstat(absolute)
        if cls._research_stat_is_reparse(before_path):
            raise OSError('source file is a symlink or reparse point')
        if not stat_mod.S_ISREG(before_path.st_mode):
            raise OSError('source entity is not a regular file')
        if int(before_path.st_size) > MAX_SOURCE_FILE_BYTES:
            raise ValueError('source_file_limit_exceeded')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        descriptor = os.open(absolute, flags)
        digest = hashlib.sha256()
        chunks = []
        try:
            before_open = os.fstat(descriptor)
            if entity_signature(before_path) != entity_signature(before_open):
                raise OSError('source_changed_during_hash')
            total = 0
            while True:
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_SOURCE_FILE_BYTES:
                    raise ValueError('source_file_limit_exceeded')
                chunks.append(chunk)
                digest.update(chunk)
            after_open = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        after_path = os.lstat(absolute)
        if (entity_signature(before_open) != entity_signature(after_open)
                or entity_signature(after_open) != entity_signature(after_path)
                or int(before_open.st_size) != int(after_open.st_size)
                or int(after_open.st_size) != int(after_path.st_size)
                or int(before_open.st_mtime_ns) != int(after_open.st_mtime_ns)
                or int(after_open.st_mtime_ns) != int(after_path.st_mtime_ns)):
            raise OSError('source_changed_during_hash')
        for parent_path, expected in parents:
            parent_stat = os.lstat(parent_path)
            if (cls._research_stat_is_reparse(parent_stat)
                    or entity_signature(parent_stat) != expected):
                raise OSError('source directory entity changed during read')
        data = b''.join(chunks)
        return {
            'bytes': data,
            'version': {
                'device': int(after_open.st_dev),
                'inode': int(after_open.st_ino),
                'size': len(data),
                'mtime_ns': int(after_open.st_mtime_ns),
                'sha256': digest.hexdigest(),
            },
        }

    @classmethod
    def _research_source_file_version(cls, path):
        """Compatibility projection of a trusted byte snapshot."""
        return cls._research_source_file_snapshot(path)['version']

    def _research_source_version(self, records, registry_snapshot=None):
        """Capture every builder/evidence source into one immutable byte snapshot."""
        import yaml

        from vcstudio.project.research_explorer import (
            MAX_MANIFEST_BYTES,
            MAX_MANIFEST_ENTRIES,
            MAX_NESTING_DEPTH,
            MAX_SOURCE_FILES,
            MAX_SOURCE_TOTAL_BYTES,
            ResearchIndexLimitError,
            _bounded_payload_size,
            authority_budget_failures,
        )

        registry_snapshot = registry_snapshot or {}
        rows = copy.deepcopy(registry_snapshot.get('_source_rows') or [])
        failures = []
        authority = {
            'files': dict(registry_snapshot.get('_source_files') or {}),
            'manifests': {},
            'member_files': {},
            'actual_fetched': {},
            'report_entries': {},
            'adapter_mode': registry_snapshot.get('registry_state') == 'adapter',
        }
        if authority_budget_failures(records, registry_total=len(records)):
            return rows, [{
                'project_ref': 'registry', 'code': 'source_budget_unavailable',
            }], authority
        total_bytes = sum(
            len(item.get('bytes') or b'') for item in authority['files'].values())
        def capture(project_id, kind, path, *, required=False,
                    member_key=None, relative=None):
            nonlocal total_bytes
            identity = self._workspace_path_key(path)
            existing = authority['files'].get(identity)
            try:
                if len(rows) >= MAX_SOURCE_FILES:
                    raise ValueError('source_file_limit_exceeded')
                item = existing or self._research_source_file_snapshot(path)
                if existing is None:
                    if len(authority['files']) >= MAX_SOURCE_FILES:
                        raise ValueError('source_file_limit_exceeded')
                    total_bytes += len(item['bytes'])
                    if total_bytes > MAX_SOURCE_TOTAL_BYTES:
                        raise ValueError('source_byte_limit_exceeded')
                    authority['files'][identity] = item
                row = {
                    'project_id': project_id, 'kind': kind,
                    **item['version'], 'available': True,
                }
                rows.append(row)
                if member_key is not None and relative is not None:
                    authority['member_files'].setdefault(member_key, {})[
                        relative] = item['bytes']
                return item
            except FileNotFoundError:
                rows.append({
                    'project_id': project_id, 'kind': kind,
                    'device': None, 'inode': None, 'size': None,
                    'mtime_ns': None, 'sha256': None, 'available': False,
                })
                if required:
                    failures.append({
                        'project_ref': project_id, 'code': 'required_source_missing'})
            except ValueError as exc:
                failures.append({
                    'project_ref': project_id,
                    'code': ('source_byte_limit_exceeded'
                             if 'byte' in str(exc) else 'source_file_limit_exceeded'),
                })
            except OSError:
                rows.append({
                    'project_id': project_id, 'kind': kind,
                    'device': None, 'inode': None, 'size': None,
                    'mtime_ns': None, 'sha256': None, 'available': False,
                })
                failures.append({
                    'project_ref': project_id,
                    'code': 'source_changed_or_unavailable',
                })
            return None

        def safe_relative(value):
            text = str(value or '').replace('\\', '/')
            parts = text.split('/')
            if (not text or text.startswith('/') or re.match(r'^[A-Za-z]:', text)
                    or any(part in {'', '.', '..'} for part in parts)
                    or len(parts) > 32 or len(text.encode('utf-8')) > 4096):
                return None
            return parts

        for record in records:
            project_id = str(record.get('project_id') or '')
            project = record.get('project') or {}
            for member in self._project_member_dirs(project):
                member_path = os.path.abspath(os.path.expanduser(str(member)))
                member_key = self._workspace_path_key(member_path)
                authority['member_files'].setdefault(member_key, {})
                job_item = capture(
                    project_id, 'job.yaml', os.path.join(member_path, 'job.yaml'),
                    member_key=member_key, relative='job.yaml')
                manifest_value = {}
                if job_item is not None:
                    try:
                        if len(job_item['bytes']) > MAX_MANIFEST_BYTES:
                            raise ResearchIndexLimitError(
                                'manifest exceeds the byte limit')
                        loaded = yaml.safe_load(job_item['bytes'].decode('utf-8'))
                        if not isinstance(loaded, dict):
                            raise ValueError('manifest is not an object')
                        _bounded_payload_size(
                            loaded, label='manifest', maximum=MAX_MANIFEST_BYTES,
                            max_depth=MAX_NESTING_DEPTH,
                            max_entries=MAX_MANIFEST_ENTRIES)
                        manifest_value = loaded
                    except ResearchIndexLimitError:
                        failures.append({
                            'project_ref': project_id,
                            'code': 'manifest_limit_exceeded',
                        })
                    except Exception:                    # noqa: BLE001 corrupt manifest
                        failures.append({
                            'project_ref': project_id, 'code': 'manifest_corrupt'})
                elif authority['adapter_mode']:
                    try:
                        loaded = self._manifest.load_manifest(member_path)
                        if isinstance(loaded, dict):
                            _bounded_payload_size(
                                loaded, label='manifest', maximum=MAX_MANIFEST_BYTES,
                                max_depth=MAX_NESTING_DEPTH,
                                max_entries=MAX_MANIFEST_ENTRIES)
                            manifest_value = copy.deepcopy(loaded)
                            raw = yaml.safe_dump(
                                manifest_value, allow_unicode=True,
                                sort_keys=False).encode('utf-8')
                            if len(raw) > MAX_MANIFEST_BYTES:
                                raise ResearchIndexLimitError(
                                    'manifest exceeds the byte limit')
                            authority['member_files'][member_key]['job.yaml'] = raw
                            rows.append({
                                'project_id': project_id, 'kind': 'adapter_manifest',
                                'device': None, 'inode': None, 'size': len(raw),
                                'mtime_ns': None,
                                'sha256': hashlib.sha256(raw).hexdigest(),
                                'available': True,
                            })
                    except ResearchIndexLimitError:
                        manifest_value = {}
                        failures.append({
                            'project_ref': project_id,
                            'code': 'manifest_limit_exceeded',
                        })
                    except Exception:                    # noqa: BLE001 corrupt adapter
                        manifest_value = {}
                        failures.append({
                            'project_ref': project_id, 'code': 'manifest_corrupt'})
                authority['manifests'][member_key] = manifest_value
                for name in (
                        'INCAR', 'POSCAR', 'KPOINTS', 'POTCAR', 'CONTCAR',
                        'OSZICAR', 'OUTCAR', 'vasprun.xml', 'validation.json',
                        'validation.yaml'):
                    capture(
                        project_id, name, os.path.join(member_path, name),
                        member_key=member_key, relative=name)
                results = manifest_value.get('results') or {}
                fetched = results.get('fetched_sha256') or {}
                fetched = fetched if isinstance(fetched, dict) else {}
                actual = {}
                fetched_valid = bool(fetched)
                for raw_name, raw_digest in fetched.items():
                    parts = safe_relative(raw_name)
                    expected = str(raw_digest or '').strip().lower()
                    if parts is None or not re.fullmatch(r'[0-9a-f]{64}', expected):
                        fetched_valid = False
                        failures.append({
                            'project_ref': project_id,
                            'code': 'fetched_evidence_invalid',
                        })
                        continue
                    relative = '/'.join(parts)
                    item = capture(
                        project_id, 'fetched_output',
                        os.path.join(member_path, *parts), required=True,
                        member_key=member_key, relative=relative)
                    if item is None or item['version']['sha256'] != expected:
                        fetched_valid = False
                        failures.append({
                            'project_ref': project_id,
                            'code': 'fetched_evidence_mismatch',
                        })
                    else:
                        actual[relative] = expected
                job_id = str(
                    manifest_value.get('job_id') or manifest_value.get('job_uuid') or '')
                if job_id:
                    authority['actual_fetched'].setdefault(project_id, {})[job_id] = (
                        actual if fetched_valid else {})

            revision_id = self._research_report_revision_id(project)
            if revision_id:
                project_root = os.path.abspath(os.path.expanduser(str(
                    project.get('root') or os.path.dirname(
                        str(record.get('path') or '')))))
                history_path = os.path.join(
                    project_root, '.vcstudio', 'reports', 'history.json')
                history_item = capture(
                    project_id, 'report_history', history_path, required=True)
                if history_item is not None:
                    try:
                        history = json.loads(history_item['bytes'].decode('utf-8'))
                        from vcstudio.project.report_service import _validate_history

                        history = _validate_history(history, project_id)
                        selected = []
                        for lineage in (history.get('reports') or {}).values():
                            for entry in lineage.get('revisions') or []:
                                if str(entry.get('revision_id') or '') == revision_id:
                                    selected.append((entry, lineage))
                        if len(selected) != 1:
                            raise ValueError('revision identity is not unique')
                        entry, lineage = selected[0]
                        authority['report_entries'][project_id] = {
                            'entry': copy.deepcopy(entry),
                            'lineage': copy.deepcopy(lineage),
                            'history': history,
                        }
                        report_paths = [
                            ('report_manifest', entry.get('manifest')),
                            ('report_model', entry.get('model_file')),
                            *[(f'report_contract_{key}', value)
                              for key, value in (entry.get('contract_files') or {}).items()],
                            *[(f'report_artifact_{key}', value)
                              for key, value in (entry.get('files') or {}).items()],
                        ]
                        for kind, path in report_paths:
                            if not path or not os.path.isabs(str(path)):
                                raise ValueError('report source path is invalid')
                            capture(project_id, kind, str(path), required=True)
                        if self._research_frozen_snapshot_context(
                                {'project_id': project_id, 'project': project},
                                authority) is None:
                            raise ValueError('report revision validation failed')
                    except Exception:                    # noqa: BLE001 frozen report invalid
                        failures.append({
                            'project_ref': project_id,
                            'code': 'report_revision_unavailable',
                        })

        rows.sort(key=lambda item: (
            str(item.get('project_id') or ''), str(item.get('kind') or ''),
            str(item.get('sha256') or ''), int(item.get('inode') or 0)))
        counters = {}
        for row in rows:
            project_id = str(row.get('project_id') or '')
            counters[project_id] = counters.get(project_id, 0) + 1
            row['source_index'] = counters[project_id]
        return rows, failures, authority
