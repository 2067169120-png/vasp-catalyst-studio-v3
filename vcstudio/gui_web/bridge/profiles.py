"""集群配置、连接测试及脚本预览。"""
from __future__ import annotations

import re
from dataclasses import asdict
from dataclasses import fields as dc_fields


class ClusterProfiles:
    """集群配置、连接测试及脚本预览。"""
    def _resolve(self, name, password):
        """名字 → (profile, 密码, err_dict|None)。

        密码优先级:显式传入 > keyring;都没有且 auth=password → 让前端弹框
        (返回精确 token 'NEED_PASSWORD',前端据此匹配)。
        """
        prof = self._profiles.load_profiles().get(name)
        if prof is None:
            return None, None, {'error': f'集群「{name}」不存在,请先在集群页保存'}
        pw = password or (self._secrets.get_password(name) if prof.auth == 'password' else None)
        if prof.auth == 'password' and not pw:
            return None, None, {'error': 'NEED_PASSWORD'}
        return prof, pw, None

    def _save_password_verified(self, name, password):
        """写入 keyring 后立刻回读；setter 未报错不代表凭据真的可用。"""
        stored = self._secrets.set_password(name, password)
        if stored is False:
            raise RuntimeError('系统凭据库拒绝保存')
        if self._secrets.get_password(name) != password:
            raise RuntimeError('系统凭据库写入后回读不一致')

    # ── 集群 ─────────────────────────────────────────────────────────────────
    def list_profiles(self):
        try:
            return {'profiles': [asdict(p) for p in self._profiles.load_profiles().values()],
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'profiles': [], 'error': str(e)}

    def save_profile(self, data: dict):
        try:
            name = str((data or {}).get('name', '')).strip()
            if not name:
                return {'ok': False, 'error': '集群名称不能为空'}
            known = {f.name for f in dc_fields(self._profiles.ClusterProfile)}
            fields = {k: v for k, v in data.items() if k in known and k != 'name'}
            scheduler = str(fields.get('scheduler') or 'Slurm').strip()
            if scheduler not in ('Slurm', 'PBS'):
                return {'ok': False,
                        'error': f'当前只支持 Slurm / PBS 自动提交，不能保存 {scheduler} 为可提交调度器'}
            fields['scheduler'] = scheduler
            if 'engine_commands' in fields:
                raw_commands = fields['engine_commands']
                if not isinstance(raw_commands, dict):
                    return {'ok': False,
                            'error': 'engine_commands 必须是「引擎: 执行命令」对照表'}
                fields['engine_commands'] = {
                    str(key).strip().lower(): str(value or '').strip()
                    for key, value in raw_commands.items() if str(key).strip()
                }
            allp = self._profiles.load_profiles()
            environment_fields = (
                'vasp_version', 'vasp_build_identity',
                'vasp_build_evidence_sha256',
            )
            supplied_environment = {
                key: str(fields.get(key) or '').strip()
                for key in environment_fields if key in fields
            }
            # Older clients do not know these fields.  Preserve the complete
            # authority tuple in that case instead of silently erasing it.
            if not supplied_environment and name in allp:
                for key in environment_fields:
                    fields[key] = str(getattr(allp[name], key, '') or '')
            elif supplied_environment:
                for key in environment_fields:
                    fields[key] = str(fields.get(key) or '').strip()
                populated = [bool(fields[key]) for key in environment_fields]
                if any(populated) and not all(populated):
                    return {
                        'ok': False,
                        'error': ('VASP 版本、build identity 与证据 SHA-256 '
                                  '必须同时填写或同时清空'),
                    }
                if all(populated):
                    if not re.fullmatch(
                            r'[A-Za-z0-9][A-Za-z0-9._+:-]{0,127}',
                            fields['vasp_version']):
                        return {'ok': False, 'error': 'VASP 版本格式无效'}
                    if not re.fullmatch(
                            r'[A-Za-z0-9][A-Za-z0-9._+:@-]{0,255}',
                            fields['vasp_build_identity']):
                        return {
                            'ok': False,
                            'error': ('VASP build identity 必须是无路径、无空格的'
                                      '不透明标识'),
                        }
                    evidence = fields['vasp_build_evidence_sha256'].lower()
                    if not re.fullmatch(r'[a-f0-9]{64}', evidence):
                        return {'ok': False, 'error': 'VASP build 证据必须是 64 位 SHA-256'}
                    fields['vasp_build_evidence_sha256'] = evidence
            # 旧前端还不认识该字段时不会随表单回传；保存其它
            # 集群参数不应悄悄清空已配置的多引擎命令。
            if 'engine_commands' not in fields and name in allp:
                fields['engine_commands'] = dict(
                    getattr(allp[name], 'engine_commands', {}) or {})
            allp[name] = self._profiles.ClusterProfile(name=name, **fields)
            self._profiles.save_profiles(allp)
            return {'ok': True, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def delete_profile(self, name: str):
        try:
            allp = self._profiles.load_profiles()
            if name not in allp:
                return {'ok': False}
            del allp[name]
            self._profiles.save_profiles(allp)
            return {'ok': True}
        except Exception:                                 # noqa: BLE001
            return {'ok': False}

    def test_connection(self, name, password, trust_new=False):
        try:
            prof = self._profiles.load_profiles().get(name)
            if prof is None:
                return {'ok': False, 'message': f'集群「{name}」不存在,请先在集群页保存',
                        'scheduler': '', 'needs_trust': False}
            # 前端在 keyring 已存密码时故意传 null;回退取 keyring 密码,
            # 否则 password=None 恒认证失败(存过密码后 retest 永远挂)。
            if prof.auth == 'password' and not password:
                password = self._secrets.get_password(name)
            res = self._ssh().check_connection(prof, password, trust_new=trust_new)
            # 成功 + 显式给了密码 + 该 profile 走密码认证 → 顺手存 keyring
            if res.ok and password and prof.auth == 'password':
                try:
                    self._save_password_verified(name, password)
                except Exception as e:                    # noqa: BLE001
                    return {'ok': False, 'message': f'{res.message}；密码保存失败：{e}',
                            'scheduler': res.scheduler, 'needs_trust': False}
            return {'ok': bool(res.ok), 'message': res.message,
                    'scheduler': res.scheduler, 'needs_trust': bool(res.needs_trust),
                    **self._host_key_evidence(res)}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'message': str(e), 'scheduler': '', 'needs_trust': False}

    def has_saved_password(self, name):
        try:
            return {'saved': self._secrets.get_password(name) is not None}
        except Exception:                                 # noqa: BLE001
            return {'saved': False}

    def preview_script(self, name, job_dir):
        try:
            prof = self._profiles.load_profiles().get(name)
            if prof is None:
                return {'ok': False, 'error': f'集群「{name}」不存在,请先在集群页保存'}
            return {'ok': True, 'text': self._sub().build_script_text(prof, job_dir)}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}
