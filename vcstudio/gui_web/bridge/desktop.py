"""本机文件对话框和可选依赖管理。"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time


class Desktop:
    """本机文件对话框和可选依赖管理。"""
    # ── 文件/目录选择(web 无原生 input;pywebview 延迟 import,测试注入 dialog_fn) ──
    def pick_file(self, kind='poscar'):
        try:
            if self._dialog_fn is not None:
                path = self._dialog_fn(kind)
            else:
                import webview  # 延迟:测试永不 import
                res = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG)
                path = res[0] if res else None
            return {'path': path or None}
        except Exception as e:                            # noqa: BLE001
            return {'path': None, 'error': str(e)}

    def pick_files(self, kind='files'):
        try:
            if self._dialog_fn is not None:
                selected = self._dialog_fn(kind)
            else:
                import webview  # 延迟:测试永不 import
                selected = webview.windows[0].create_file_dialog(
                    webview.OPEN_DIALOG, allow_multiple=True)
            if not selected:
                paths = []
            elif isinstance(selected, (list, tuple)):
                paths = [str(path) for path in selected if path]
            else:
                paths = [str(selected)]
            return {'paths': paths, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'paths': [], 'error': str(e)}

    def pick_dir(self):
        try:
            if self._dialog_fn is not None:
                path = self._dialog_fn('dir')
            else:
                import webview  # 延迟:测试永不 import
                res = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
                path = res[0] if res else None
            return {'path': path or None}
        except Exception as e:                            # noqa: BLE001
            return {'path': None, 'error': str(e)}

    # ── 打开本地目录(传文件路径 → 打开其所在目录) ──
    def open_dir(self, path):
        try:
            p = path
            # 传入文件路径(如报告 html / CSV)→ 打开其所在目录(输出反馈统一口径)
            if p and os.path.isfile(p):
                p = os.path.dirname(p)
            if not p or not os.path.isdir(p):
                return {'ok': False, 'error': '目录不存在'}
            if sys.platform == 'win32':
                os.startfile(p)  # noqa: S606
            else:
                import subprocess
                subprocess.Popen(['xdg-open', p])
            return {'ok': True}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'error': str(e)}

    def save_text(self, path, text):
        """把文本写到指定路径(②预览区「保存预览到文件」等用)→ {'ok','path','error'}。"""
        try:
            p = (path or '').strip()
            if not p:
                return {'ok': False, 'path': None, 'error': '未指定保存路径'}
            with open(p, 'w', encoding='utf-8') as f:
                f.write(str(text if text is not None else ''))
            return {'ok': True, 'path': p, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'path': None, 'error': str(e)}

    # ── 设置页:实验室推荐策略(用户级原子/CAS store，不改任何作业) ──────────
    _LAB_POLICY_API_SCHEMA = 'vcstudio.lab-policy-api/v1'

    _LAB_POLICY_SERVER_ACTOR = 'manual-local-user'

    # ══════════════════════════════════════════════════════════════════════════
    # 四、starpivot 细节对齐:依赖状态/安装 + 概览核时 + 波函数分组/散点/远程渲染
    # ══════════════════════════════════════════════════════════════════════════
    # 可后台 pip 安装的组件白名单(避免任意包注入;pip 为真实包名序列)
    _DEPS_INSTALLABLE = {
        'rdkit': {'pip': ('rdkit',), 'note': '分子建模(SMILES↔3D、2D 键线式)'},
        'decimer': {'pip': ('decimer',),
                    'note': '图片识别 OCSR(含 TensorFlow 模型,约数百 MB)'},
        'matplotlib': {'pip': ('matplotlib', 'numpy'), 'note': '论文级出图引擎'},
        'python-docx': {'pip': ('python-docx',), 'note': '论文骨架导出 .docx'},
        'pypdf': {'pip': ('pypdf',), 'note': 'PDF 论文文本提取'},
    }

    _FROZEN_DEPS_INSTALL_ERROR = (
        '当前运行的是单文件 EXE，不能在运行时安装 Python 依赖。'
        '单文件 EXE 中 sys.executable 指向软件本身，用它执行 pip 会重新打开本软件；'
        '即使改用外部 Python 安装，新包也不会可靠地进入已冻结的 EXE。'
        '请使用已内置所需组件的完整版 EXE，或在源码 Python 环境安装依赖后重新打包。'
    )

    @staticmethod
    def _runtime_deps_install_supported():
        """运行时 pip 只对源码 Python 环境开放。

        PyInstaller/Nuitka 冻结态的 ``sys.executable`` 是应用程序而不是
        Python 解释器；且单文件包的 import 集合在构建时已确定。
        """
        return not bool(getattr(sys, 'frozen', False))

    @staticmethod
    def _pkg_present(name):
        try:
            import importlib.util
            return importlib.util.find_spec(name) is not None
        except Exception:                                 # noqa: BLE001
            return False

    @staticmethod
    def _dependency_command(pip_names, *, frozen=None):
        """Return a copyable pip command for PowerShell / the current terminal.

        In source mode the exact interpreter running VCStudio is used so users do not
        accidentally install into another Python.  A frozen executable has no usable
        Python interpreter of its own; ``py`` is therefore shown only as a clearly
        labelled *source-environment* command by :meth:`deps_status`.
        """
        frozen = bool(getattr(sys, 'frozen', False)) if frozen is None else bool(frozen)
        executable = 'py' if frozen else str(sys.executable)
        windows_path = bool(re.match(r'^[A-Za-z]:[\\/]', executable))
        if windows_path:
            # PowerShell parses a quoted executable path as a string unless the
            # call operator is present.  The dialog explicitly targets PowerShell,
            # so emit a command users can paste without editing.
            executable = f'& "{executable}"'
        elif any(ch.isspace() for ch in executable):
            executable = f'"{executable}"'
        return executable + ' -m pip install ' + ' '.join(str(x) for x in pip_names)

    def deps_status(self):
        """依赖状态汇总(侧栏依赖状态区)→ {'ok','deps':[{key,name,available,detail,installable,
        note}],'runtime_install_supported','runtime_install_note','error'}。RDKit/DECIMER/matplotlib
        按 import 探测;Multiwfn/VMD 走各自 probe。"""
        try:
            deps = []
            install_supported = self._runtime_deps_install_supported()
            py = [('rdkit', 'RDKit', 'rdkit'), ('decimer', 'DECIMER', 'decimer'),
                  ('matplotlib', 'matplotlib', 'matplotlib'),
                  ('python-docx', 'python-docx', 'docx'), ('pypdf', 'pypdf', 'pypdf')]
            for key, name, mod in py:
                ok = self._pkg_present(mod)
                note = self._DEPS_INSTALLABLE.get(key, {}).get('note', '')
                pip_names = list(self._DEPS_INSTALLABLE.get(key, {}).get('pip', ()))
                if not install_supported and not ok:
                    note += '；单文件 EXE 需在打包时内置此组件'
                deps.append({'key': key, 'name': name, 'available': ok,
                             'detail': '已安装' if ok else '未安装',
                             'installable': (install_supported and
                                             key in self._DEPS_INSTALLABLE),
                             'pip': pip_names,
                             'install_command': self._dependency_command(
                                 pip_names, frozen=not install_supported),
                             'command_applies_to_current_app': install_supported,
                             'note': note})
            paths = self._tool_paths()
            for key, name, probe in (('multiwfn', 'Multiwfn', self._mw),
                                     ('vmd', 'VMD', self._vmd_)):
                try:
                    pr = probe().probe((paths.get(key) or '').strip() or None)
                except Exception as e:                    # noqa: BLE001
                    pr = {'available': False, 'detail': str(e)}
                deps.append({'key': key, 'name': name,
                             'available': bool(pr.get('available')),
                             'detail': pr.get('detail', ''), 'installable': False,
                             'pip': [], 'install_command': '',
                             'command_applies_to_current_app': False,
                             'note': '外部程序,请在波函数页填路径或加入 PATH'})
            return {'ok': True, 'deps': deps,
                    'runtime_install_supported': install_supported,
                    'runtime_install_note': (None if install_supported
                                             else self._FROZEN_DEPS_INSTALL_ERROR),
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'deps': [], 'runtime_install_supported': False,
                    'runtime_install_note': None, 'error': str(e)}

    @classmethod
    def _default_deps_runner(cls, pip_names, log_path):
        """默认后台 pip 安装器:Popen 输出重定向到日志文件。"""
        if getattr(sys, 'frozen', False):
            # 双重防线:即使调用方绕过 deps_install，也绝不能把当前
            # EXE 当成 python.exe 再启动。
            raise RuntimeError(cls._FROZEN_DEPS_INSTALL_ERROR)
        import subprocess
        logf = open(log_path, 'w', encoding='utf-8')
        try:
            return subprocess.Popen([sys.executable, '-m', 'pip', 'install', *pip_names],
                                    stdout=logf, stderr=subprocess.STDOUT)
        finally:
            # Popen 已把文件句柄交给子进程；父进程不应在整个下载
            # 期间额外占用日志文件(也避免 Popen 启动失败时泄漏)。
            logf.close()

    def deps_install(self, pkgs):
        """后台安装依赖组件(白名单内)→ 启动 pip 子进程,进度经 deps_install_status 轮询。

        返回 {'ok','started','pkgs','pip','rejected','log_path','error'}。非白名单组件计入 rejected。
        """
        try:
            allow = self._DEPS_INSTALLABLE
            req = [str(p).strip() for p in (pkgs or []) if str(p).strip()]
            picks = [p for p in req if p in allow]
            rejected = [p for p in req if p not in allow]
            if not picks:
                return {'ok': False, 'started': False, 'pkgs': [], 'pip': [],
                        'rejected': rejected, 'log_path': None,
                        'error': '未选择可安装的组件(可选:' + '、'.join(sorted(allow)) + ')'}
            if not self._runtime_deps_install_supported():
                return {'ok': False, 'started': False, 'pkgs': [], 'pip': [],
                        'rejected': rejected, 'log_path': None,
                        'error': self._FROZEN_DEPS_INSTALL_ERROR}
            if self._deps_job is not None:
                proc = self._deps_job.get('proc')
                if proc is not None and proc.poll() is None:
                    return {'ok': False, 'started': False, 'pkgs': [], 'pip': [],
                            'rejected': rejected, 'log_path': self._deps_job.get('log_path'),
                            'error': '已有安装任务进行中,请等待完成或稍后再试'}
            pip_names = []
            for p in picks:
                pip_names += list(allow[p]['pip'])
            log_path = os.path.join(tempfile.gettempdir(),
                                    f'vcstudio_deps_{int(time.time())}.log')
            runner = self._deps_runner or self._default_deps_runner
            proc = runner(pip_names, log_path)
            self._deps_job = {'proc': proc, 'log_path': log_path, 'pkgs': picks,
                              'pip': pip_names, 'started_at': time.time()}
            return {'ok': True, 'started': True, 'pkgs': picks, 'pip': pip_names,
                    'rejected': rejected, 'log_path': log_path, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'started': False, 'pkgs': [], 'pip': [],
                    'rejected': [], 'log_path': None, 'error': str(e)}

    def deps_install_status(self):
        """轮询后台安装进度 → {'ok','active','running','done','returncode','log_tail','pkgs','error'}。

        无任务 → active=False;done 且 returncode==0 视为成功(前端据此刷新 deps_status)。
        """
        try:
            job = self._deps_job
            if not job:
                return {'ok': True, 'active': False, 'running': False, 'done': False,
                        'returncode': None, 'log_tail': '', 'pkgs': [], 'error': None}
            proc = job.get('proc')
            rc = proc.poll() if proc is not None else None
            running = rc is None
            tail = ''
            try:
                if os.path.isfile(job['log_path']):
                    txt = open(job['log_path'], encoding='utf-8', errors='replace').read()
                    tail = '\n'.join(txt.splitlines()[-40:])
            except Exception:                             # noqa: BLE001
                tail = ''
            return {'ok': True, 'active': True, 'running': running, 'done': not running,
                    'returncode': rc, 'log_tail': tail, 'pkgs': list(job.get('pkgs') or []),
                    'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'active': False, 'running': False, 'error': str(e)}
