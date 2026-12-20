"""结构来源选择、预览与表面候选方案。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
import uuid


class StructureSources:
    """结构来源选择、预览与表面候选方案。"""
    # ── Structure Source Hub + 通用 surface/site 向导 ───────────────────────
    @classmethod
    def _structure_sanitize(cls, value):
        """递归移除 locator/凭据键并净化任意深度的嵌入式敏感文本。"""
        if isinstance(value, dict):
            out = {}
            for raw_key, item in value.items():
                key = str(raw_key)
                normalized = re.sub(r'[^a-z0-9]+', '_', key.lower()).strip('_')
                if (normalized in {
                        'path', 'local_path', 'project_path', 'locator', 'root',
                        'password', 'passwd', 'secret', 'credential', 'credentials',
                        'authorization', 'cookie', 'api_key', 'apikey', 'access_token',
                        'refresh_token', 'private_key'}
                        or normalized.endswith(('_path', '_file'))):
                    continue
                out[key] = cls._structure_sanitize(item)
            return out
        if isinstance(value, (list, tuple)):
            return [cls._structure_sanitize(item) for item in value]
        if isinstance(value, str):
            text = cls._workspace_public_text(value, limit=max(len(value), 400))
            patterns = (
                r'(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^@\s/]+@',
                r'(?i)\bBearer\s+[^\s,;]+',
                r'(?i)\bBasic\s+[A-Za-z0-9+/=]{8,}',
                r'(?i)\b(?:password|passwd|pwd|secret|client[-_ ]?secret|credential|'
                r'api[-_ ]?key|token|access[-_ ]?token|refresh[-_ ]?token|'
                r'private[-_ ]?key)'
                r'\s*[:=]\s*[^\s,;&]+',
                r'(?i)\b(?:github_pat_|gh[opusr]_|sk-)[A-Za-z0-9_-]{12,}',
                r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b',
                r'-----BEGIN[^\r\n]{0,40}PRIVATE KEY-----',
            )
            for index, pattern in enumerate(patterns):
                replacement = (r'\1<credential-redacted>@'
                               if index == 0 else '<credential-redacted>')
                text = re.sub(pattern, replacement, text)
            return text
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return cls._structure_sanitize(str(value))

    @classmethod
    def _structure_result_public(cls, value):
        """投影声明身份与服务端内容证据；两类 hash 绝不互相冒充。"""
        raw = dict(value or {})
        token = str(raw.get('token') or raw.get('source_token') or '').strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}', token):
            raise ValueError('Structure source returned an invalid opaque token')
        provenance = raw.get('provenance') if isinstance(raw.get('provenance'), dict) else {}
        method = (raw.get('method') or raw.get('method_metadata')
                  or provenance.get('method') or {})
        declared_formula = str(
            raw.get('declared_formula') or raw.get('formula')
            or provenance.get('declared_formula') or '').strip()
        declared_raw_hash = str(
            raw.get('declared_raw_structure_sha256')
            or raw.get('raw_structure_sha256') or raw.get('structure_hash')
            or provenance.get('declared_raw_structure_sha256')
            or provenance.get('raw_structure_sha256') or '').strip().lower()
        if not declared_formula:
            raise ValueError('Structure source returned no declared formula')
        if not re.fullmatch(r'[a-f0-9]{64}', declared_raw_hash):
            raise ValueError('Structure source returned an invalid declared raw SHA-256')
        computed_formula_value = (
            raw.get('computed_formula')
            if raw.get('computed_formula') is not None
            else provenance.get('computed_formula'))
        computed_formula = (str(computed_formula_value).strip()
                            if computed_formula_value is not None else None)
        computed_hash_value = (
            raw.get('computed_structure_sha256') or raw.get('structure_sha256')
            or provenance.get('computed_structure_sha256'))
        computed_hash = (str(computed_hash_value).strip().lower()
                         if computed_hash_value is not None else None)
        if (computed_formula is None) != (computed_hash is None):
            raise ValueError('Computed structure formula and SHA-256 evidence must be paired')
        if computed_hash is not None and not re.fullmatch(r'[a-f0-9]{64}', computed_hash):
            raise ValueError('Structure source returned an invalid computed structure SHA-256')
        return cls._structure_sanitize({
            'token': token,
            'source_id': str(raw.get('source_id') or raw.get('database_id') or '').strip(),
            # Compatibility aliases retain their declared semantics.
            'formula': declared_formula,
            'raw_structure_sha256': declared_raw_hash,
            'declared_formula': declared_formula,
            'declared_raw_structure_sha256': declared_raw_hash,
            'computed_formula': computed_formula,
            'computed_structure_sha256': computed_hash,
            'license': copy.deepcopy(raw.get('license') or provenance.get('license')),
            'citation': copy.deepcopy(raw.get('citation') or provenance.get('citation')),
            'method': copy.deepcopy(method),
        })

    @classmethod
    def _structure_source_provenance(cls, source):
        """把 provider 各自命名归一为 job.yaml 的路径无关 provenance。"""
        raw = dict(source or {})
        nested = raw.get('source') if isinstance(raw.get('source'), dict) else {}
        result = {**nested, **raw}
        provenance = result.get('provenance')
        if isinstance(provenance, dict):
            result = {**result, **provenance}
        declared_formula = str(
            result.get('declared_formula') or result.get('formula') or '').strip()
        computed_formula = str(result.get('computed_formula') or '').strip()
        declared_raw_hash = str(
            result.get('declared_raw_structure_sha256')
            or result.get('raw_structure_hash') or result.get('raw_structure_sha256')
            or result.get('structure_hash') or '').strip().lower()
        computed_hash = str(
            result.get('computed_structure_sha256')
            or result.get('structure_sha256') or '').strip().lower()
        if not declared_formula or not computed_formula:
            raise ValueError('Confirmed structure is missing formula evidence')
        if not re.fullmatch(r'[a-f0-9]{64}', declared_raw_hash):
            raise ValueError('Confirmed structure is missing its raw SHA-256 identity')
        if not re.fullmatch(r'[a-f0-9]{64}', computed_hash):
            raise ValueError('Confirmed structure is missing its computed canonical SHA-256')
        return cls._structure_sanitize({
            'provider': str(result.get('provider') or '').strip(),
            'database_id': str(
                result.get('database_id') or result.get('source_id') or '').strip(),
            'query': copy.deepcopy(result.get('query')),
            'retrieved_at': str(
                result.get('retrieved_at') or result.get('retrieved_at_utc')
                or result.get('obtained_at') or '').strip(),
            'license': copy.deepcopy(result.get('license')),
            'citation': copy.deepcopy(result.get('citation')),
            'method': copy.deepcopy(
                result.get('method') or result.get('method_metadata') or {}),
            'declared_formula': declared_formula,
            'computed_formula': computed_formula,
            'declared_raw_structure_sha256': declared_raw_hash,
            'computed_structure_sha256': computed_hash,
            # Compatibility alias is explicitly the source's raw-byte identity.
            'raw_structure_hash': declared_raw_hash,
        })

    @staticmethod
    def _structure_verify_resolved(resolved):
        """独立重算 canonical POSCAR 组成/hash，并绑定 provider 声明。"""
        from vcstudio.generate.structure_sources import parse_structure_content

        value = dict(resolved or {})
        poscar = str(value.get('poscar') or value.get('raw_source') or '')
        if not poscar:
            raise ValueError('Confirmed source did not include structure content')
        parsed = parse_structure_content(poscar, 'poscar')
        combined = dict(value)
        provenance = value.get('provenance')
        if isinstance(provenance, dict):
            combined = {**provenance, **combined}
        declared_formula = str(
            combined.get('declared_formula') or combined.get('formula') or '').strip()
        computed_formula = str(combined.get('computed_formula') or '').strip()
        computed_hash = str(
            combined.get('computed_structure_sha256')
            or combined.get('structure_sha256') or '').strip().lower()
        if declared_formula != parsed.formula:
            raise ValueError(
                'Declared formula does not match the server-computed POSCAR composition')
        if computed_formula != parsed.formula:
            raise ValueError('Provider computed formula does not match server recomputation')
        if computed_hash != parsed.structure_sha256:
            raise ValueError('Provider canonical SHA-256 does not match server recomputation')
        value['poscar'] = parsed.canonical_poscar
        value['raw_source'] = parsed.canonical_poscar
        value['declared_formula'] = declared_formula
        value['computed_formula'] = parsed.formula
        value['computed_structure_sha256'] = parsed.structure_sha256
        value['structure_sha256'] = parsed.structure_sha256
        return value

    @staticmethod
    def _structure_request(value, *, allowed, label):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError(f'{label} request must be an object')
        unsupported = sorted(set(value) - set(allowed))
        if unsupported:
            raise ValueError(f'{label} request contains unsupported fields: '
                             + ', '.join(unsupported))
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
        if len(encoded.encode('utf-8')) > 64 * 1024:
            raise ValueError(f'{label} request is too large')
        # 数值/枚举参数可以过桥，但路径、URI 与凭据既不需要也不允许进入此 API。
        if (re.search(r'(?i)(?:[A-Z]:[\\/]|file:/{0,3}|\\\\|(?:^|[\s"\'])/[^/])',
                      encoded)
                or re.search(r'(?i)(?:api.?key|password|secret|credential|token)\s*["=:]',
                             encoded.replace('adsorbate_source_token', ''))):
            raise ValueError(f'{label} request must not contain paths or credentials')
        return copy.deepcopy(value)

    def _structure_top_view(self, poscar_text):
        parsed = self._sview.parse_positions(poscar_text)
        atoms = [
            {'index': index, 'element': element,
             'x': round(float(coord[0]), 8), 'y': round(float(coord[1]), 8),
             'z': round(float(coord[2]), 8)}
            for index, (element, coord) in enumerate(
                zip(parsed['elements'], parsed['coords']))
        ]
        if len(atoms) > 5000:
            atoms = atoms[:5000]
        return {
            'projection': 'xy', 'atoms': atoms,
            'truncated': len(parsed['elements']) > len(atoms),
            'cell': [[round(float(v), 8) for v in vector]
                     for vector in parsed['cell'][:2]],
        }

    def _structure_hub_prune(self):
        now = time.monotonic()
        for store in (self._structure_confirmed_sources,
                      self._structure_output_selections, self._structure_operations):
            expired = [key for key, item in store.items()
                       if now - float(item.get('created_at') or 0) > 900]
            for key in expired:
                store.pop(key, None)
            if len(store) > 64:
                oldest = sorted(
                    store, key=lambda key: float(store[key].get('created_at') or 0))
                for key in oldest[:len(store) - 64]:
                    store.pop(key, None)
        live = set(self._structure_confirmed_sources)
        self._structure_confirmation_aliases = {
            source_token: confirmed_token
            for source_token, confirmed_token in self._structure_confirmation_aliases.items()
            if confirmed_token in live
        }

    def structure_source_capabilities(self):
        try:
            providers = self._structure_sources().capabilities()
            if isinstance(providers, dict):
                providers = providers.get('providers') or []
            if not isinstance(providers, list):
                raise ValueError('Structure provider capabilities are invalid')
            public = []
            for raw in providers:
                item = dict(raw or {})
                public.append({
                    'provider': str(item.get('provider') or item.get('id') or '').strip(),
                    'label': copy.deepcopy(item.get('label') or {}),
                    'modes': list(item.get('modes') or []),
                    'formats': list(item.get('formats') or []),
                    'available': bool(item.get('available', item.get('enabled'))),
                    'network': bool(item.get('network')),
                    'reason': self._workspace_public_text(item.get('reason') or '') or None,
                })
            return {'ok': True, 'providers': self._structure_sanitize(public), 'error': None}
        except Exception as e:                            # noqa: BLE001 browser boundary
            return {'ok': False, 'providers': [],
                    'error': self._workspace_public_text(e)}

    def structure_source_select_local(self):
        """原生 picker → server-held source token；浏览器从不接收所选路径。"""
        try:
            if self._dialog_fn is not None:
                selected = self._dialog_fn('structure_source')
            else:
                import webview  # 延迟:测试永不 import
                chosen = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG)
                selected = chosen[0] if chosen else None
            if not selected:
                return {'ok': False, 'cancelled': True, 'results': [], 'error': None}
            results = self._structure_sources().select_local(str(selected))
            public = [self._structure_result_public(item) for item in (results or [])]
            if not public:
                raise ValueError('Selected file did not contain an importable CIF/POSCAR')
            return {'ok': True, 'cancelled': False, 'results': public, 'error': None}
        except Exception as e:                            # noqa: BLE001 browser boundary
            return {'ok': False, 'cancelled': False, 'results': [],
                    'error': self._workspace_public_text(e)}

    def structure_source_search(self, provider, query):
        """消费 External Reference Gateway；本方法不实现网络、registry 或缓存。"""
        try:
            provider_id = str(provider or '').strip()
            query_text = str(query or '').strip()
            if not provider_id or not query_text:
                raise ValueError('Provider and query are required')
            if len(provider_id) > 64 or len(query_text) > 512:
                raise ValueError('Provider or query is too long')
            results = self._structure_sources().search(provider_id, query_text)
            public = [self._structure_result_public(item) for item in (results or [])]
            return {'ok': True, 'results': public, 'error': None}
        except Exception as e:                            # noqa: BLE001 remote failure is local to this card
            return {'ok': False, 'results': [],
                    'error': self._workspace_public_text(e)}

    def structure_source_preview(self, source_token):
        try:
            preview = dict(self._structure_sources().preview(str(source_token or '')) or {})
            structure = preview.pop('structure', {})
            structure = structure if isinstance(structure, dict) else {}
            poscar = str(preview.pop('poscar', '') or preview.pop('raw_source', '')
                         or structure.pop('poscar', '') or '')
            public = self._structure_result_public(preview)
            view = preview.get('view')
            if not isinstance(view, dict):
                if not poscar:
                    raise ValueError('Structure preview did not include renderable structure data')
                view = self._sview.structure_view(poscar)
            top_view = preview.get('top_view')
            if not isinstance(top_view, dict):
                if not poscar:
                    raise ValueError('Structure preview did not include top-view data')
                top_view = self._structure_top_view(poscar)
            provenance = self._structure_source_provenance(preview)
            return self._structure_sanitize({
                'ok': True,
                'preview': {**public, 'natoms': int(preview.get('natoms') or
                                                   view.get('natoms') or 0),
                            'view': view, 'top_view': top_view,
                            'provenance': provenance},
                'error': None,
            })
        except Exception as e:                            # noqa: BLE001 browser boundary
            return {'ok': False, 'preview': None,
                    'error': self._workspace_public_text(e)}

    def structure_source_confirm(self, source_token):
        """预览后显式确认并导入冻结快照；返回可复用的短期 opaque token。"""
        self._structure_hub_lock.acquire()
        try:
            original_token = str(source_token or '')
            with self._structure_hub_lock:
                self._structure_hub_prune()
                imported_token = self._structure_confirmation_aliases.get(original_token)
                imported = (self._structure_confirmed_sources.get(imported_token)
                            if imported_token else None)
                if imported:
                    return {
                        'ok': True, 'confirmed': True, 'source_token': imported_token,
                        'source': copy.deepcopy(imported['public']), 'error': None,
                    }
            confirmed = dict(
                self._structure_sources().confirm(original_token) or {})
            confirmation_token = str(confirmed.get('confirmation_token') or '').strip()
            if not re.fullmatch(
                    r'[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}', confirmation_token):
                raise ValueError('Structure confirmation returned an invalid token')
            resolved = dict(
                self._structure_sources().resolve_confirmed(confirmation_token) or {})
            resolved = self._structure_verify_resolved(resolved)
            source = confirmed.get('source') or resolved
            public = self._structure_result_public(source)
            if (public['declared_formula'] != resolved['declared_formula']
                    or public['computed_formula'] != resolved['computed_formula']
                    or public['computed_structure_sha256']
                    != resolved['computed_structure_sha256']):
                raise ValueError(
                    'Confirmed source identity does not match its resolved structure evidence')
            imported_token = uuid.uuid4().hex
            with self._structure_hub_lock:
                self._structure_hub_prune()
                existing_token = self._structure_confirmation_aliases.get(original_token)
                if existing_token in self._structure_confirmed_sources:
                    imported_token = existing_token
                    public = copy.deepcopy(
                        self._structure_confirmed_sources[existing_token]['public'])
                else:
                    self._structure_confirmed_sources[imported_token] = {
                        'created_at': time.monotonic(), 'resolved': resolved,
                        'public': copy.deepcopy(public),
                    }
                    self._structure_confirmation_aliases[original_token] = imported_token
            return {'ok': True, 'confirmed': True, 'source_token': imported_token,
                    'source': public, 'error': None}
        except Exception as e:                            # noqa: BLE001 browser boundary
            return {'ok': False, 'confirmed': False, 'source_token': None,
                    'source': None, 'error': self._workspace_public_text(e)}
        finally:
            self._structure_hub_lock.release()

    def surface_dry_run(self, source_token, slab_request=None, site_request=None):
        """消费已确认源，生成路径无关 dry-run；不写磁盘、不建作业、不提交。"""
        operation_token = None
        try:
            slab_params = self._structure_request(
                slab_request, label='Slab',
                allowed={'miller', 'termination', 'layers', 'vacuum',
                         'fixed_layers', 'surface_sides', 'termination_id'})
            site_params = self._structure_request(
                site_request, label='Site',
                allowed={'adsorbate_source_token', 'sides', 'binding_atom',
                         'orientation', 'coverage', 'height', 'min_distance',
                         'rotations', 'site_ids', 'site_kinds'})
            with self._structure_hub_lock:
                self._structure_hub_prune()
                stored_source = self._structure_confirmed_sources.get(
                    str(source_token or '').strip().lower())
                source = copy.deepcopy(stored_source.get('resolved')) if stored_source else None
            if not isinstance(source, dict):
                raise ValueError('Confirmed structure source is missing or expired')
            bulk_poscar = str(source.get('poscar') or source.get('raw_source') or '')
            if not bulk_poscar:
                raise ValueError('Confirmed source did not include structure content')
            source_provenance = self._structure_source_provenance(source)
            adsorbate_poscar = None
            adsorbate_provenance = None
            adsorbate_token = site_params.pop('adsorbate_source_token', None)
            if adsorbate_token:
                with self._structure_hub_lock:
                    self._structure_hub_prune()
                    stored_adsorbate = self._structure_confirmed_sources.get(
                        str(adsorbate_token).strip().lower())
                    adsorbate = (copy.deepcopy(stored_adsorbate.get('resolved'))
                                 if stored_adsorbate else None)
                if not isinstance(adsorbate, dict):
                    raise ValueError('Confirmed adsorbate source is missing or expired')
                adsorbate_poscar = str(
                    adsorbate.get('poscar') or adsorbate.get('raw_source') or '')
                if not adsorbate_poscar:
                    raise ValueError('Confirmed adsorbate did not include structure content')
                adsorbate_provenance = self._structure_source_provenance(adsorbate)

            surface = self._surface_wb()
            slabs = list(surface.build_slabs(bulk_poscar, slab_params) or [])
            if not slabs:
                raise ValueError('The slab builder returned no geometric candidates')
            if len(slabs) > 24:
                raise ValueError('The slab builder returned too many candidates (maximum 24)')
            requested_sites = {str(item) for item in (site_params.get('site_ids') or [])}
            site_call = dict(site_params)
            private_candidates = []
            public_slabs = []
            all_rejections = []
            all_warnings = []
            for slab_index, slab in enumerate(slabs):
                slab = dict(slab or {})
                poscar = str(slab.pop('poscar', '') or '')
                if not poscar:
                    raise ValueError('Slab candidate is missing POSCAR content')
                structure_hash = str(slab.get('structure_hash') or '').lower()
                if not re.fullmatch(r'[a-f0-9]{64}', structure_hash):
                    raise ValueError('Slab candidate is missing a deterministic SHA-256')
                exploration = surface.explore_sites(
                    poscar, site_call, adsorbate_poscar=adsorbate_poscar)
                exploration = dict(exploration or {})
                sites = [dict(item or {}) for item in exploration.get('sites') or []]
                groups = [dict(item or {}) for item in
                          exploration.get('equivalence_groups') or []]
                rejections = [dict(item or {}) for item in
                              exploration.get('rejections') or []]
                if requested_sites:
                    sites = [item for item in sites
                             if str(item.get('site_id')) in requested_sites]
                    rejections = [item for item in rejections
                                  if str(item.get('site_id')) in requested_sites]
                all_rejections.extend(rejections)
                generated = [dict(item or {}) for item in exploration.get('generated') or []]
                if requested_sites:
                    generated = [
                        item for item in generated
                        if (str(item.get('site_id')) in requested_sites
                            or bool(requested_sites.intersection(
                                str(site_id) for site_id in item.get('site_ids') or [])))
                    ]
                if len(private_candidates) + len(generated) > 256:
                    raise ValueError('Dry-run exceeds the 256 candidate safety limit')
                if adsorbate_poscar is not None:
                    for generated_index, item in enumerate(generated):
                        generated_poscar = str(item.pop('poscar', '') or '')
                        if not generated_poscar:
                            continue
                        generated_hash = str(item.get('structure_hash') or '').lower()
                        if not re.fullmatch(r'[a-f0-9]{64}', generated_hash):
                            raise ValueError('Adsorption candidate is missing a deterministic SHA-256')
                        private_candidates.append({
                            'poscar': generated_poscar,
                            'poscar_sha256': hashlib.sha256(
                                generated_poscar.encode('utf-8')).hexdigest(),
                            'structure_hash': generated_hash,
                            'natoms': self._sview.structure_view(generated_poscar)['natoms'],
                            'termination': copy.deepcopy(slab.get('termination')),
                            'slab_parameters': copy.deepcopy(slab.get('parameters') or slab_params),
                            'builder': copy.deepcopy(slab.get('provenance') or {}),
                            'site': item,
                            'site_explorer': copy.deepcopy(exploration.get('provenance') or {}),
                            'source': source_provenance,
                            'adsorbate_source': adsorbate_provenance,
                            'limitations': copy.deepcopy(exploration.get('limitations') or []),
                            'ordinal': [slab_index, generated_index],
                        })
                else:
                    private_candidates.append({
                        'poscar': poscar, 'structure_hash': structure_hash,
                        'poscar_sha256': hashlib.sha256(
                            poscar.encode('utf-8')).hexdigest(),
                        'natoms': int(slab.get('natoms') or 0),
                        'termination': copy.deepcopy(slab.get('termination')),
                        'slab_parameters': copy.deepcopy(slab.get('parameters') or slab_params),
                        'builder': copy.deepcopy(slab.get('provenance') or {}),
                        'site': None,
                        'site_explorer': copy.deepcopy(exploration.get('provenance') or {}),
                        'source': source_provenance, 'adsorbate_source': None,
                        'limitations': copy.deepcopy(exploration.get('limitations') or []),
                        'ordinal': [slab_index, 0],
                    })
                view = self._sview.structure_view(poscar)
                public_slabs.append({
                    **slab, 'view': view, 'top_view': self._structure_top_view(poscar),
                    'sites': sites, 'equivalence_groups': groups,
                    'rejections': rejections,
                    'generated_count': len(generated),
                })
                all_warnings.extend(str(item) for item in
                                    exploration.get('limitations') or [])
                slab_provenance = slab.get('provenance')
                if isinstance(slab_provenance, dict):
                    all_warnings.extend(str(item) for item in
                                        slab_provenance.get('limitations') or [])

            ready = bool(private_candidates)
            if adsorbate_poscar is not None and not ready:
                message = ('All adsorption candidates were rejected by collision/minimum-distance '
                           'checks; no candidate operation was created')
                return self._structure_sanitize({
                    'ok': False, 'ready': False, 'operation_token': None,
                    'dry_run': {
                        'scientific_status': 'candidate', 'source': source_provenance,
                        'adsorbate_source': adsorbate_provenance, 'slabs': public_slabs,
                        'candidate_count': 0, 'rejections': all_rejections,
                        'warnings': list(dict.fromkeys(all_warnings)),
                    },
                    'error': message,
                })
            operation_token = uuid.uuid4().hex
            public_dry_run = self._structure_sanitize({
                'scientific_status': 'candidate', 'source': source_provenance,
                'adsorbate_source': adsorbate_provenance, 'slabs': public_slabs,
                'candidate_count': len(private_candidates),
                'rejections': all_rejections,
                'warnings': list(dict.fromkeys(all_warnings)),
                'submission': 'not_performed', 'promotion': 'not_performed',
            })
            with self._structure_hub_lock:
                self._structure_hub_prune()
                self._structure_operations[operation_token] = {
                    'created_at': time.monotonic(), 'status': 'prepared',
                    'candidates': private_candidates, 'public': public_dry_run,
                }
            return {'ok': True, 'ready': ready, 'operation_token': operation_token,
                    'dry_run': public_dry_run, 'error': None}
        except Exception as e:                            # noqa: BLE001 dry-run must stay structured
            return {'ok': False, 'ready': False, 'operation_token': operation_token,
                    'dry_run': None, 'error': self._workspace_public_text(e)}

    def structure_output_select(self):
        """选择候选批次根目录；只把 label 与 opaque token 返回浏览器。"""
        try:
            selected = self.pick_dir()
            path = str((selected or {}).get('path') or '').strip()
            if not path:
                return {'ok': False, 'cancelled': True, 'output_token': None,
                        'selection': None, 'error': None}
            canonical = os.path.abspath(os.path.expanduser(path))
            identity = self._structure_directory_identity(canonical)
            token = uuid.uuid4().hex
            label = os.path.basename(os.path.normpath(canonical)) or 'Selected folder'
            label = self._structure_sanitize(
                re.sub(r'[\x00-\x1f]+', '', label)[:80] or 'Selected folder')
            with self._structure_hub_lock:
                self._structure_hub_prune()
                self._structure_output_selections[token] = {
                    'created_at': time.monotonic(), 'path': canonical, 'label': label,
                    'identity': identity,
                }
                self._structure_scan_recovery_authorities(canonical, token)
            return {'ok': True, 'cancelled': False, 'output_token': token,
                    'selection': {'label': label}, 'error': None}
        except Exception as e:                            # noqa: BLE001 browser boundary
            return {'ok': False, 'cancelled': False, 'output_token': None,
                    'selection': None, 'error': self._workspace_public_text(e)}
