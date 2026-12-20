"""pywebview 的稳定入口。公开方法按业务域定义，所有处理器共享同一会话和依赖。

pywebview 从实例枚举方法。各处理器没有自己的构造器和持久状态，后台线程和浏览器
使用同一组服务、锁与确认记录。可选依赖在首次调用时导入。
"""
from __future__ import annotations

import threading
import time

from vcstudio.shared.digests import sha256_file as _sha256_file

from .bridge.analysis import AnalysisWorkbench
from .bridge.assistant import Assistant
from .bridge.campaigns import Campaigns
from .bridge.comparison import Comparison
from .bridge.derived_tasks import DerivedTasks
from .bridge.desktop import Desktop
from .bridge.engines import Engines
from .bridge.exports import ReportExports
from .bridge.figures import Figures
from .bridge.generation import Generation
from .bridge.identity import ProjectIdentity
from .bridge.job_actions import JobActions
from .bridge.jobs import Jobs
from .bridge.kinetics import Kinetics
from .bridge.lis_preparation import LisPreparation
from .bridge.modeling import Modeling
from .bridge.molecules import Molecules
from .bridge.notebook import ResearchNotebook
from .bridge.pipeline import Pipeline
from .bridge.profiles import ClusterProfiles
from .bridge.project_submission import ProjectSubmission
from .bridge.projects import Projects
from .bridge.references import ExternalReferences
from .bridge.report_bundle import ReportBundle
from .bridge.report_evidence import ReportEvidence
from .bridge.report_history import ReportHistory
from .bridge.report_model import ReportModelBuilder
from .bridge.report_status import ReportStatus
from .bridge.report_workbench import ReportWorkbench
from .bridge.research_explorer import ResearchExplorer
from .bridge.research_sources import ResearchSources
from .bridge.reuse import CalculationReuse
from .bridge.runners import Runners
from .bridge.services import BridgeServices
from .bridge.settings import Settings
from .bridge.structure_recovery import StructureRecovery
from .bridge.structure_registration import StructureRegistration
from .bridge.structure_sources import StructureSources
from .bridge.task_results import TaskResults
from .bridge.trajectories import Trajectories
from .bridge.wavefunctions import Wavefunctions
from .bridge.workspace import Workspace

__all__ = ["Api", "_sha256_file"]


class Api(
    BridgeServices,
    ProjectIdentity,
    Workspace,
    Settings,
    Desktop,
    ClusterProfiles,
    Jobs,
    CalculationReuse,
    JobActions,
    Runners,
    Pipeline,
    Generation,
    Engines,
    Modeling,
    Molecules,
    StructureSources,
    StructureRecovery,
    StructureRegistration,
    DerivedTasks,
    Campaigns,
    Projects,
    LisPreparation,
    ProjectSubmission,
    ResearchSources,
    ResearchExplorer,
    ResearchNotebook,
    ExternalReferences,
    AnalysisWorkbench,
    Kinetics,
    TaskResults,
    Trajectories,
    Wavefunctions,
    Figures,
    Comparison,
    ReportModelBuilder,
    ReportWorkbench,
    ReportHistory,
    ReportBundle,
    ReportEvidence,
    ReportStatus,
    ReportExports,
    Assistant,
):
    """Web 工作台的唯一 js_api 对象；构造参数保留对测试和扩展的兼容。"""

    def __init__(self, *, profiles_mod=None, secrets_mod=None, ssh_test_mod=None,
                 batch_ops_mod=None, ledger_mod=None, manifest_mod=None,
                 submitter_mod=None, config_mod=None, job_builder_mod=None,
                 logic_mod=None, adsorption_mod=None, report_full_mod=None,
                 conv_mod=None, sview_mod=None, methods_mod=None, dialog_fn=None,
                 native_charts_mod=None, freeenergy_mod=None, ai_analysis_mod=None,
                 freq_builder_mod=None, estatic_mod=None, sac_mods=None,
                 spin_mod=None, reactions_mod=None, campaign_mods=None,
                 scenarios_mod=None, i18n_mod=None, figure_presets_mod=None,
                 draftpack_mod=None, ai_paper_mod=None, engines_mod=None,
                 slab_builder_mod=None, molbuild_mods=None, gaussian_mod=None,
                 quick_submit_mod=None, local_runner_mod=None, connection_mod=None,
                 multiwfn_mod=None, vmd_mod=None, aimd_mod=None,
                 task_catalog_mod=None, u_library_mod=None, conv_scan_mod=None,
                 bands_mod=None, cell_opt_mod=None, eos_mod=None,
                 workfunction_mod=None, surface_energy_mod=None, dimer_mod=None,
                 auto_figures_mod=None, campaign_templates_mod=None,
                 research_recipes_mod=None,
                 solvation_mod=None, paper_data_mod=None, variant_advisor_mod=None,
                 manuscript_draft_mod=None, bands_parse_mod=None, deps_runner=None,
                 neb_builder_mod=None, references_mod=None, chgdiff_mod=None,
                 incar_builder_mod=None, metal_slab_mod=None, usage_mod=None,
                 result_import_mod=None, task_analysis_mod=None,
                 pipeline_supervisor_cls=None, assistant_chat_mod=None,
                 comparison_mod=None, candidate_evaluation_mod=None,
                 paper_report_mod=None, workspace_state_store=None,
                 report_service=None, analysis_preferences_store=None,
                 research_index_service=None, research_view_store=None,
                 project_lifecycle_service=None, lab_policy_store=None,
                 workspace_context_store=None, method_recipe_service=None,
                 method_recipe_publisher=None, structure_sources_mod=None,
                 structure_source_session=None, external_structure_gateway=None,
                 surface_workbench_mod=None, external_reference_gateway=None,
                 reaction_domain_source=None, kinetics_projection_provider=None,
                 catalysis_authoring_service_factory=None,
                 kinetics_authoring_service_factory=None,
                 trajectory_review_service=None,
                 archive_attachment_providers=None, archive_clock=None):
        from vcstudio.cluster import convergence as _conv
        from vcstudio.cluster import ledger as _l
        from vcstudio.cluster import profiles as _p
        from vcstudio.generate import job_builder as _jb
        from vcstudio.generate import methods_text as _methods
        from vcstudio.generate import slab_builder as _slabb
        from vcstudio.generate import structure_view as _sview
        from vcstudio.gui import logic as _logic
        from vcstudio.project import adsorption as _ads
        from vcstudio.project import figure_presets as _figp
        from vcstudio.shared import config as _cfg
        from vcstudio.shared import i18n as _i18n_m
        from vcstudio.shared import manifest as _m
        from vcstudio.shared import scenarios as _scen
        from vcstudio.shared import secrets as _s
        self._service_lock = threading.RLock()
        self._profiles = profiles_mod or _p
        self._secrets = secrets_mod or _s
        self._ledger = ledger_mod or _l
        self._manifest = manifest_mod or _m
        # 生成页依赖(纯模块,无网络/keyring,故与 ledger/manifest 一样即时导入)
        self._config = config_mod or _cfg
        self._job_builder = job_builder_mod or _jb
        self._logic = logic_mod or _logic
        # 项目页:adsorption 纯模块(无 matplotlib)即时导入;report_full 牵扯 charts
        # (matplotlib 相邻)故延迟到用时 import(同 batch_ops),测试注入假件即免真依赖。
        self._adsorption = adsorption_mod or _ads
        # 收敛解析/结构预览:纯函数模块(零 IO),即时导入,测试注入假件。
        self._conv = conv_mod or _conv
        self._sview = sview_mod or _sview
        self._methods = methods_mod or _methods
        self._dialog_fn = dialog_fn        # 测试注入假 dialog;None → 真走 webview
        self._ssh_test = ssh_test_mod      # 重依赖延迟到用时 import
        self._batch_ops = batch_ops_mod
        self._submitter = submitter_mod
        self._report_full = report_full_mod
        # 原生出图引擎(matplotlib 可选依赖)与自由能:延迟导入,测试注入假件
        self._native_charts = native_charts_mod
        self._freeenergy = freeenergy_mod
        # LLM 分析层(设置页/自动报告用):纯 stdlib 模块,延迟导入,测试注入假件
        self._ai_analysis = ai_analysis_mod
        # Phase A 新引擎(派生计算/SAC 矩阵/多自旋/通用反应/campaign):一律延迟导入,
        # 测试注入假件即全离线可测。sac_mods/campaign_mods 为"模块束"(SimpleNamespace/包)。
        self._freq_builder = freq_builder_mod
        self._estatic = estatic_mod
        self._sac_mods = sac_mods
        self._spin = spin_mod
        self._reactions = reactions_mod
        self._campaign = campaign_mods
        # v3.1 GUI 总集成:研究场景 / i18n / 图表预设 / slab_builder 为纯或轻模块,即时导入
        # (测试注入假件);draftpack/ai_paper/engines 牵扯较重依赖,延迟到用时 import。
        self._scenarios = scenarios_mod or _scen
        self._i18n = i18n_mod or _i18n_m
        self._figpresets = figure_presets_mod or _figp
        self._slab_builder = slab_builder_mod or _slabb
        self._draftpack = draftpack_mod
        self._ai_paper = ai_paper_mod
        self._engines = engines_mod
        # 分子计算全流程总装(结构建模页分子建模区 / ②Gaussian 分子面板 / ③本机运行·文件管理 /
        # ⑤波函数分析 / ④AIMD 派生):全部重/可选依赖(rdkit/decimer/paramiko/Multiwfn/VMD)延迟
        # 导入,测试注入假件即全离线可测。
        self._molbuild = molbuild_mods            # {ocsr,smiles3d,molinfo,external_editor} 束
        self._gaussian = gaussian_mod             # engines.gaussian(任务表/周期表/preview)
        self._quick_submit = quick_submit_mod
        self._local_runner = local_runner_mod
        self._connection = connection_mod
        self._multiwfn = multiwfn_mod
        self._vmd = vmd_mod
        self._aimd = aimd_mod
        # v3.1 GUI 总装(全 DFT 任务目录 / 一键出图管线 / AI 三能力 / starpivot 对齐):
        # 全部只读引擎,一律延迟导入,测试注入假件即全离线可测(不碰 numpy/matplotlib/网络)。
        self._task_catalog = task_catalog_mod       # generate.task_catalog(计算类型目录)
        self._u_library = u_library_mod             # project.u_library(DFT+U 建议表)
        self._conv_scan = conv_scan_mod             # generate.conv_scan(收敛扫描系列)
        self._bands = bands_mod                     # generate.bands_builder(能带派生)
        self._cell_opt = cell_opt_mod               # generate.cell_opt(变胞弛豫派生)
        self._eos = eos_mod                         # project.eos(EOS 系列 + BM 拟合)
        self._workfunction = workfunction_mod       # project.workfunction(功函数派生/解析)
        self._surface_energy = surface_energy_mod   # project.surface_energy(表面能计算器)
        self._dimer = dimer_mod                     # generate.dimer_builder(Dimer 派生)
        self._auto_figures = auto_figures_mod       # project.auto_figures(场景感知一键出图)
        self._campaign_tpl = campaign_templates_mod  # project.campaign_templates(活动模板)
        # 版本化催化研究配方仅提供目录和 dry-run DAG；不复用会落盘的旧 campaign
        # instantiate 路径，也不授予任何提交/远程操作权限。
        self._research_recipes = research_recipes_mod
        self._solvation = solvation_mod             # generate.solvation(溶剂化复合物)
        self._paper_data = paper_data_mod           # project.paper_data(数据表提取/文献对照)
        self._variant_advisor = variant_advisor_mod  # project.variant_advisor(材料变体)
        self._manuscript = manuscript_draft_mod     # project.manuscript_draft(论文骨架)
        self._bands_parse = bands_parse_mod         # project.bands(EIGENVAL/带隙解析)
        self._deps_runner = deps_runner             # 依赖安装后台执行器(subprocess 注入)
        self._deps_job = None                       # deps_install 后台任务句柄(轮询用)
        # QA 接线修复(NEB/形成能·结合能/差分电荷/VASPsol):全只读引擎,延迟导入,注入式可测。
        self._neb_builder = neb_builder_mod         # generate.neb_builder(NEB 目录树)
        self._references = references_mod            # project.references(结合能/形成能/σ)
        self._chgdiff = chgdiff_mod                 # project.chgdiff(差分电荷三静态 + Δρ 合成)
        self._incar_builder = incar_builder_mod     # generate.incar_builder(VASPsol 键)
        self._metal_slab = metal_slab_mod           # generate.metal_slab(金属 slab + 层厚配方)
        self._usage_mod = usage_mod                 # cluster.usage(实际核时统计,纯函数)
        # 本地已算结果的递归预检/导入：延迟加载，便于 API 单测注入假件。
        self._result_import = result_import_mod
        # 23 类任务共用的能力矩阵/证据报告；未接解析器的任务必须显式标记。
        self._task_analysis = task_analysis_mod
        # MatClaw 式对话入口仅复用会话/附件/状态设计；Python 原生实现延迟加载，
        # 不把 Node、Docker 或任意 shell 执行面带进桌面程序。
        self._assistant_chat = assistant_chat_mod
        # 多项目比较、确定性候选评价与 DOCX/PDF 同源报告。三个模块均延迟加载，
        # 使基础提交/监控路径不会因可选文档或绘图库缺失而无法启动。
        self._comparison = comparison_mod
        self._candidate_evaluation = candidate_evaluation_mod
        self._paper_report = paper_report_mod
        # Phase C report workbench orchestration.  The service is lazy so the
        # normal submit/monitor path does not import report dependencies.
        self._report_service_instance = report_service
        # Report publication uses its own purpose-bound destination registry.
        # It is intentionally separate from SI capsule export tokens.
        self._report_workbench_destinations = None
        # Insight export destinations remain server-side behind opaque,
        # single-use tokens; browser callers never submit filesystem paths.
        self._report_insight_destinations = None
        # SI capsule publication is a preview/confirm transaction.  The
        # receipt store owns the same destination registry so a lost preview
        # response can be replayed without re-consuming a filesystem handle.
        self._report_capsule_receipts = None
        self._report_capsule_receipts_lock = threading.RLock()
        # Research Notebook attachment selections are server-held, opaque,
        # project-bound and single-use.  Note/review bodies never enter the
        # workspace/localStorage state axis.
        self._research_notebook_attachments = None
        # DOI-ready local archives use a separate dry-run confirmation and
        # purpose-bound destination registry.  Optional notebook/ledger exports
        # arrive only through the generic provider contract; this API never
        # imports a notebook implementation.
        self._report_archive_destinations = None
        self._report_archive_confirmations = None
        self._archive_attachment_providers = tuple(archive_attachment_providers or ())
        self._report_archive_transactions = None
        self._report_archive_transaction_lock = threading.RLock()
        self._report_archive_clock = archive_clock or time.monotonic
        # Phase B 可恢复工作区状态只保存 UI 偏好/草稿引用，与 project.yaml 科学事实分离。
        # 测试可注入内存/临时目录 store；生产首次调用时再创建用户级 JSON store。
        self._workspace_state_store = workspace_state_store
        # Workflow/engine/calculation form one revisioned server-owned
        # context.  The store remains lazy so unrelated API tests and startup
        # paths do not touch user configuration.
        self._workspace_context_store = workspace_context_store
        # Phase D reusable analysis templates/favourites are user-level state,
        # never project.yaml fields.  Keep the store lazy for normal job paths.
        self._analysis_preferences_store = analysis_preferences_store
        # Read-only adapter to the separately owned canonical catalysis DTOs.
        # This API never stores a second reaction-domain fact source.
        self._reaction_domain_source = reaction_domain_source
        # Kinetics consumes a server-owned frozen Reaction Map/Catalysis Model
        # projection.  Browser requests never carry reaction facts.
        self._kinetics_projection_provider = kinetics_projection_provider
        # Active-network and model-spec authoring are project-pinned server
        # transactions.  The browser receives DTOs and opaque CAS only.
        self._catalysis_authoring_service_factory = (
            catalysis_authoring_service_factory)
        self._kinetics_authoring_service_factory = (
            kinetics_authoring_service_factory)
        # Cross-project research discovery is a rebuildable in-memory read
        # model; saved filters live in their own authority_id + revision CAS
        # store.  Neither is a project/job/report fact source.
        self._research_index_service = research_index_service
        self._research_view_store = research_view_store
        self._research_index_lock = threading.RLock()
        # Confirmed laboratory recommendations are user-level state.  They do
        # not mutate job manifests or grant submission authority.
        self._lab_policy_store = lab_policy_store
        # Method Recipe previews are short-lived, server-owned capabilities.  The browser sees an
        # opaque token/target hash, never the authority-bearing resolved target or POTCAR path.
        self._method_recipe_service = method_recipe_service
        self._method_recipe_service_lock = threading.Lock()
        self._method_recipe_publisher = method_recipe_publisher
        self._method_recipe_publisher_lock = threading.Lock()
        self._method_recipe_recovery_state = {
            'finalized': 0, 'rolled_back': 0, 'blocked': 0,
        }
        # Phase 3 project location/identity mutations are isolated behind a
        # hash-bound lifecycle service. Browser callers receive opaque server
        # selections and plans, never an authority-bearing filesystem path.
        self._project_lifecycle_service = project_lifecycle_service
        # External providers are isolated behind a narrow read-only gateway.
        # Network access is disabled by the gateway unless this process receives
        # an explicit session confirmation; cache paths and credentials never
        # cross the pywebview bridge.
        self._external_reference_gateway_instance = external_reference_gateway
        self._external_reference_lock = threading.RLock()
        # The trajectory player receives only ledger-owned opaque job IDs;
        # paths, frame indexes and repair plans remain server-owned.
        self._trajectory_review_service = trajectory_review_service
        self._project_lifecycle_lock = threading.RLock()
        self._project_lifecycle_selections = {}
        self._project_lifecycle_plans = {}
        # 本地结构 provider 与 External Reference Gateway 的消费端保持惰性。
        # 远端 registry/网络/缓存不在本包实现；浏览器只持有短期 opaque token。
        self._structure_sources_mod = structure_sources_mod
        self._structure_source_session = structure_source_session
        self._external_structure_gateway = external_structure_gateway
        self._surface_workbench = surface_workbench_mod
        self._structure_hub_lock = threading.RLock()
        self._structure_confirmed_sources = {}
        self._structure_confirmation_aliases = {}
        self._structure_output_selections = {}
        self._structure_operations = {}
        # Every browser project-ID request is rebound under one process-local
        # transaction lock before any private path helper may use it.  The
        # thread-local map also makes every nested project reload verify the
        # originally resolved opaque identity before returning data.
        self._project_identity_lock = threading.RLock()
        self._project_identity_local = threading.local()
        # pywebview 可并发调用同一个 js_api；后端锁才是自动托管的正确性边界。
        # 前端的 running 标志只负责交互，不能阻止两条线程同时续算/出报告。
        self._pipeline_lock = threading.Lock()
        # 高风险批量动作的请求键在确认框之前由前端创建，并在密码/主机指纹重试中复用。
        # 这里才是真正的并发边界：相同请求不得再次进入 SSH 提交/续算/取消实现。
        self._job_operation_lock = threading.RLock()
        self._job_operations = {}
        # 报告渲染可持续数分钟；marker 提交必须串行重载当前项目并执行 CAS，
        # 不能把渲染前的旧 project dict 覆盖回 project.yaml。
        self._report_marker_lock = threading.RLock()
        self._pipeline_supervisor_cls = pipeline_supervisor_cls
        self._pipeline_supervisor = None
        self._pipeline_runtime_lock = threading.RLock()
        self._pipeline_runtime = {
            'running': False, 'paused': False, 'tick_running': False,
            'enabled': None, 'interval_seconds': None, 'last_started': None,
            'last_finished': None, 'next_check': None, 'outcome_seq': 0,
            'outcome_history': [],
            'last_outcome': None, 'last_error': None,
        }

    # ── 桥活性探测(前端用来确认 js_api 已就绪) ──
    def ping(self) -> str:
        return 'pong'
