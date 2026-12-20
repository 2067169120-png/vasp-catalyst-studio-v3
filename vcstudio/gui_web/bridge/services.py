"""可选模块的惰性加载和本会话的服务实例。"""
from __future__ import annotations

import os
import types
from functools import wraps


def service_initializer(factory):
    """串行执行惰性构造和发布，调用已构造的服务时不持锁。"""
    @wraps(factory)
    def resolve(self):
        with self._service_lock:
            return factory(self)
    return resolve


class BridgeServices:
    """可选模块的惰性加载和本会话的服务实例。"""

    # ── 内部:重模块延迟加载 ──
    def _bo(self):
        if self._batch_ops is None:
            from vcstudio.cluster import batch_ops
            self._batch_ops = batch_ops
        return self._batch_ops

    def _sub(self):
        if self._submitter is None:
            from vcstudio.cluster import submitter
            self._submitter = submitter
        return self._submitter

    def _ssh(self):
        if self._ssh_test is None:
            from vcstudio.cluster import ssh_test
            self._ssh_test = ssh_test
        return self._ssh_test

    def _rf(self):
        """report_full 延迟加载(牵扯 charts/matplotlib 相邻,重):测试注入假件即免真依赖。"""
        if self._report_full is None:
            from vcstudio.project import report_full
            self._report_full = report_full
        return self._report_full

    def _comparison_model(self):
        if self._comparison is None:
            from vcstudio.project import comparison
            self._comparison = comparison
        return self._comparison

    def _candidate_eval(self):
        if self._candidate_evaluation is None:
            from vcstudio.project import candidate_evaluation
            self._candidate_evaluation = candidate_evaluation
        return self._candidate_evaluation

    def _paper(self):
        if self._paper_report is None:
            from vcstudio.project import paper_report
            self._paper_report = paper_report
        return self._paper_report

    @service_initializer
    def _reports(self):
        """Return the single Phase C report-service instance for every adapter."""
        if self._report_service_instance is None:
            from vcstudio.project.report_service import ReportService

            self._report_service_instance = ReportService(self)
        return self._report_service_instance

    @service_initializer
    def _analysis_preferences(self):
        if self._analysis_preferences_store is None:
            from vcstudio.project.analysis_preferences import AnalysisPreferencesStore

            self._analysis_preferences_store = AnalysisPreferencesStore()
        return self._analysis_preferences_store

    def _ri(self):
        """本地结果文件夹扫描/导入引擎（纯本地 I/O）。"""
        if self._result_import is None:
            from vcstudio.project import result_import
            self._result_import = result_import
        return self._result_import

    def _nc(self):
        """原生出图引擎延迟加载(matplotlib/numpy 为可选依赖 charts)。"""
        if self._native_charts is None:
            from vcstudio.external import native_charts
            self._native_charts = native_charts
        return self._native_charts

    def _fe(self):
        if self._freeenergy is None:
            from vcstudio.project import freeenergy
            self._freeenergy = freeenergy
        return self._freeenergy

    def _ai(self):
        """LLM 分析层延迟加载(keyring/urllib 在其内部再延迟);测试注入假件即免真依赖。"""
        if self._ai_analysis is None:
            from vcstudio.project import ai_analysis
            self._ai_analysis = ai_analysis
        return self._ai_analysis

    @service_initializer
    def _chat(self):
        """Python 原生对话服务；会话/附件落用户配置目录，不进入项目源文件。"""
        service = self._assistant_chat
        if service is not None and hasattr(service, 'list_sessions'):
            return service
        if service is None:
            from vcstudio.project import assistant_chat as service
        root_fn = getattr(self._config, 'user_config_dir', None)
        root = (root_fn() if callable(root_fn)
                else os.path.join(os.path.expanduser('~'), '.config', 'vcstudio'))
        cls = getattr(service, 'AssistantChat')
        self._assistant_chat = cls(
            os.path.join(str(root), 'assistant'),
            config_loader=self._config.load_config,
            key_loader=self._ai().load_api_key,
        )
        return self._assistant_chat

    @service_initializer
    def _ws(self):
        """用户级工作区状态仓（原子/CAS；不写 project.yaml/config.yaml）。"""
        if self._workspace_state_store is None:
            from vcstudio.gui_web.workspace_state import WorkspaceStateStore
            self._workspace_state_store = WorkspaceStateStore()
        return self._workspace_state_store

    @service_initializer
    def _workspace_context(self):
        """Atomic/CAS authority for scenario, engine, and calculation."""
        if self._workspace_context_store is None:
            from vcstudio.gui_web.workspace_context import WorkspaceContextStore
            self._workspace_context_store = WorkspaceContextStore(self._config)
        return self._workspace_context_store

    def _fb(self):
        """频率作业生成端(F14)延迟加载。"""
        if self._freq_builder is None:
            from vcstudio.generate import freq_builder
            self._freq_builder = freq_builder
        return self._freq_builder

    def _es(self):
        """电子结构静态派生延迟加载。"""
        if self._estatic is None:
            from vcstudio.generate import estatic
            self._estatic = estatic
        return self._estatic

    def _sac(self):
        """SAC 建模束(sac_builder + molecules + sites)延迟加载(numpy 相邻,重)。"""
        if self._sac_mods is None:
            from vcstudio.generate import molecules, sac_builder, sites
            self._sac_mods = types.SimpleNamespace(
                sac_builder=sac_builder, molecules=molecules, sites=sites)
        return self._sac_mods

    def _sp(self):
        """多自旋并跑引擎(F3/F10)延迟加载。"""
        if self._spin is None:
            from vcstudio.project import spin_scan
            self._spin = spin_scan
        return self._spin

    def _rx(self):
        """通用反应预设库延迟加载。"""
        if self._reactions is None:
            from vcstudio.project import reactions
            self._reactions = reactions
        return self._reactions

    def _cmp(self):
        """campaign 文件式控制面延迟加载(不可用/未安装 → ImportError,调用方降级)。"""
        if self._campaign is None:
            import vcstudio.campaign as campaign
            self._campaign = campaign
        return self._campaign

    def _dp(self):
        """收尾流水线 Draft-Ready 延迟加载(牵扯 adsorption/methods_text/incar_builder)。"""
        if self._draftpack is None:
            from vcstudio.project import draftpack
            self._draftpack = draftpack
        return self._draftpack

    def _aip(self):
        """AI 论文智能体延迟加载(牵扯 campaign 全套 + ai_analysis)。"""
        if self._ai_paper is None:
            from vcstudio.project import ai_paper
            self._ai_paper = ai_paper
        return self._ai_paper

    def _eng(self):
        """多引擎适配层延迟加载(4 个 Backend + poscar/structure_view)。"""
        if self._engines is None:
            import vcstudio.engines as engines
            self._engines = engines
        return self._engines

    def _mb(self):
        """分子建模引擎束(ocsr/smiles3d/molinfo/external_editor)延迟加载(rdkit/decimer 可选)。"""
        if self._molbuild is None:
            from vcstudio.molbuild import external_editor, molinfo, ocsr, smiles3d
            self._molbuild = types.SimpleNamespace(
                ocsr=ocsr, smiles3d=smiles3d, molinfo=molinfo,
                external_editor=external_editor)
        return self._molbuild

    def _gauss(self):
        """engines.gaussian 子模块延迟加载(GAUSSIAN_TASKS/PERIODIC_TABLE_GROUPS/preview)。"""
        if self._gaussian is None:
            from vcstudio.engines import gaussian
            self._gaussian = gaussian
        return self._gaussian

    def _qs(self):
        """任意输入批量提交建作业延迟加载。"""
        if self._quick_submit is None:
            from vcstudio.cluster import quick_submit
            self._quick_submit = quick_submit
        return self._quick_submit

    def _lr(self):
        """本机作业运行器延迟加载。"""
        if self._local_runner is None:
            from vcstudio.cluster import local_runner
            self._local_runner = local_runner
        return self._local_runner

    def _conn(self):
        """可复用 SSH 连接延迟加载(paramiko 在其内部再延迟;文件管理/远程波函数用)。"""
        if self._connection is None:
            from vcstudio.cluster import connection
            self._connection = connection
        return self._connection

    def _mw(self):
        """Multiwfn 波函数分析驱动延迟加载。"""
        if self._multiwfn is None:
            from vcstudio.external import multiwfn_driver
            self._multiwfn = multiwfn_driver
        return self._multiwfn

    def _vmd_(self):
        """VMD 批渲染驱动延迟加载。"""
        if self._vmd is None:
            from vcstudio.external import vmd_driver
            self._vmd = vmd_driver
        return self._vmd

    def _aimd_(self):
        """AIMD 作业派生端延迟加载。"""
        if self._aimd is None:
            from vcstudio.generate import aimd_builder
            self._aimd = aimd_builder
        return self._aimd

    def _tc(self):
        """计算类型目录(task_catalog)延迟加载。"""
        if self._task_catalog is None:
            from vcstudio.generate import task_catalog
            self._task_catalog = task_catalog
        return self._task_catalog

    def _ta(self):
        """任务分析能力矩阵与可追溯报告（纯本地 I/O）。"""
        if self._task_analysis is None:
            from vcstudio.project import task_analysis
            self._task_analysis = task_analysis
        return self._task_analysis

    @service_initializer
    def _trj(self):
        """服务端轨迹索引/修复审阅；不向浏览器暴露路径。"""
        if self._trajectory_review_service is None:
            from vcstudio.project.trajectory_review import TrajectoryReviewService
            self._trajectory_review_service = TrajectoryReviewService(
                task_analysis_mod=self._ta(), manifest_mod=self._manifest)
        return self._trajectory_review_service

    def _ul(self):
        """DFT+U 建议库延迟加载。"""
        if self._u_library is None:
            from vcstudio.project import u_library
            self._u_library = u_library
        return self._u_library

    def _cs(self):
        """收敛扫描系列引擎延迟加载。"""
        if self._conv_scan is None:
            from vcstudio.generate import conv_scan
            self._conv_scan = conv_scan
        return self._conv_scan

    def _msl(self):
        """金属 slab 建模引擎(numpy 相邻,重)延迟加载。"""
        if self._metal_slab is None:
            from vcstudio.generate import metal_slab
            self._metal_slab = metal_slab
        return self._metal_slab

    def _structure_sources(self):
        """本地 provider + 外部 gateway 消费会话；本模块自身不发网络请求。"""
        if self._structure_source_session is None:
            with self._structure_hub_lock:
                if self._structure_source_session is None:
                    if self._structure_sources_mod is None:
                        from vcstudio.generate import structure_sources
                        self._structure_sources_mod = structure_sources
                    gateway = self._external_structure_gateway
                    if gateway is None:
                        try:
                            from vcstudio.project.external_references import (
                                StructureSourceGatewayAdapter,
                            )
                            gateway = StructureSourceGatewayAdapter(
                                self._external_references())
                        except Exception:                 # noqa: BLE001 local source stays available
                            gateway = None
                        self._external_structure_gateway = gateway
                    self._structure_source_session = (
                        self._structure_sources_mod.StructureSourceSession(
                            gateway=gateway))
        return self._structure_source_session

    def _surface_wb(self):
        """通用 surface/site 几何内核；与旧 metal_slab 兼容入口相互独立。"""
        if self._surface_workbench is None:
            from vcstudio.generate import surface_workbench
            self._surface_workbench = surface_workbench
        return self._surface_workbench

    def _usage(self):
        """实际核时统计引擎(纯函数)延迟加载。"""
        if self._usage_mod is None:
            from vcstudio.cluster import usage
            self._usage_mod = usage
        return self._usage_mod

    def _profile_cores(self):
        """集群名 → 当前配置核数(nodes×ppn;ppn 未配则不入表)——usage 的回退口径。"""
        out = {}
        try:
            for nm, prof in (self._profiles.load_profiles() or {}).items():
                ppn = int(getattr(prof, 'ppn', 0) or 0)
                nodes = int(getattr(prof, 'nodes', 1) or 1)
                if ppn:
                    out[nm] = nodes * ppn
        except Exception:                                 # noqa: BLE001 配置坏不挡统计
            pass
        return out

    def _bd(self):
        """能带派生端延迟加载。"""
        if self._bands is None:
            from vcstudio.generate import bands_builder
            self._bands = bands_builder
        return self._bands

    def _co(self):
        """变胞弛豫派生端延迟加载。"""
        if self._cell_opt is None:
            from vcstudio.generate import cell_opt
            self._cell_opt = cell_opt
        return self._cell_opt

    def _eos_(self):
        """EOS 系列 + BM 拟合引擎延迟加载(numpy 相邻,重)。"""
        if self._eos is None:
            from vcstudio.project import eos
            self._eos = eos
        return self._eos

    def _wf(self):
        """功函数派生/解析引擎延迟加载。"""
        if self._workfunction is None:
            from vcstudio.project import workfunction
            self._workfunction = workfunction
        return self._workfunction

    def _se(self):
        """表面能计算器延迟加载(纯函数)。"""
        if self._surface_energy is None:
            from vcstudio.project import surface_energy
            self._surface_energy = surface_energy
        return self._surface_energy

    def _dm(self):
        """Dimer 过渡态派生端延迟加载。"""
        if self._dimer is None:
            from vcstudio.generate import dimer_builder
            self._dimer = dimer_builder
        return self._dimer

    def _af(self):
        """场景感知一键出图引擎延迟加载(matplotlib 相邻,重)。"""
        if self._auto_figures is None:
            from vcstudio.project import auto_figures
            self._auto_figures = auto_figures
        return self._auto_figures

    def _ct(self):
        """计算活动模板引擎延迟加载。"""
        if self._campaign_tpl is None:
            from vcstudio.project import campaign_templates
            self._campaign_tpl = campaign_templates
        return self._campaign_tpl

    def _rr(self):
        """版本化研究配方目录与纯 dry-run 预览延迟加载。"""
        if self._research_recipes is None:
            from vcstudio.project import research_recipes
            self._research_recipes = research_recipes
        return self._research_recipes

    def _sv(self):
        """溶剂化复合物建模引擎延迟加载(numpy 相邻,重)。"""
        if self._solvation is None:
            from vcstudio.generate import solvation
            self._solvation = solvation
        return self._solvation

    def _pd(self):
        """文献数据表提取 / 对照引擎延迟加载。"""
        if self._paper_data is None:
            from vcstudio.project import paper_data
            self._paper_data = paper_data
        return self._paper_data

    def _va(self):
        """材料变体推荐引擎延迟加载。"""
        if self._variant_advisor is None:
            from vcstudio.project import variant_advisor
            self._variant_advisor = variant_advisor
        return self._variant_advisor

    def _md(self):
        """论文骨架生成引擎延迟加载(python-docx 可选)。"""
        if self._manuscript is None:
            from vcstudio.project import manuscript_draft
            self._manuscript = manuscript_draft
        return self._manuscript

    def _bp(self):
        """能带/带隙解析引擎延迟加载。"""
        if self._bands_parse is None:
            from vcstudio.project import bands as bands_parse
            self._bands_parse = bands_parse
        return self._bands_parse

    def _neb(self):
        """NEB 过渡态目录生成端延迟加载(纯 python)。"""
        if self._neb_builder is None:
            from vcstudio.generate import neb_builder
            self._neb_builder = neb_builder
        return self._neb_builder

    def _refs(self):
        """参考态/稳定性判据引擎(结合能/形成能/σ)延迟加载。"""
        if self._references is None:
            from vcstudio.project import references
            self._references = references
        return self._references

    def _chg(self):
        """差分电荷工作流引擎(三静态派生 + Δρ 网格代数)延迟加载。"""
        if self._chgdiff is None:
            from vcstudio.project import chgdiff
            self._chgdiff = chgdiff
        return self._chgdiff

    def _ib(self):
        """INCAR 顾问引擎(VASPsol 键等)延迟加载(纯 python)。"""
        if self._incar_builder is None:
            from vcstudio.generate import incar_builder
            self._incar_builder = incar_builder
        return self._incar_builder
