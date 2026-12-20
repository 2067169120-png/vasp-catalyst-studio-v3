# 工作台重构与验证指南

本轮以 `212ed84` 为基线，沿用 V4.0.0 的配置、台账和项目格式。现有 4.0 项目无需转换。[v4.0.0 发布页](https://github.com/2067169120-png/vasp-catalyst-studio-v3/releases/tag/v4.0.0) 提供安装包与校验值。界面与命令行的使用方法见[中文说明](../使用说明.md)和[英文说明](user-guide-en.md)。

## 维护入口

| 需求 | 首先查看 | 可执行检查 |
|---|---|---|
| 新增或修改 Web 接口 | `vcstudio/gui_web/api.py`、`gui_web/bridge/` 及 `composition.py` | `tests/test_web_bridge_contract.py` 检查公开签名、方法唯一归属和服务初始化 |
| 首页和工作区读取 | `bridge/jobs.py`、`bridge/workspace.py`、`bridge/identity.py` | `test_dashboard_snapshot.py`、`test_workspace_state.py` |
| 项目切换和作业范围 | `assets/project.js`、`workspace.js`、`jobs.js` | `test_project_overview.py`、`test_jobs_runtime_assets.py` |
| 结果导入和批量准备 | `project/result_import.py`、`cluster/quick_submit.py`、`bridge/runners.py` | `test_import_workflow.py`、`test_quick_batch_workflow.py` |
| 台账异常与操作确认 | `cluster/ledger.py`、`bridge/job_actions.py`、`assets/jobs.js` | `test_dashboard_registry.py`、`test_ledger_ui.py`、`test_confirmed_cancellation.py` |
| VASP 输入写入和来源记录 | `generate/job_builder.py`、`input_bundle.py`、`potcar.py` | `test_input_bundle.py` |
| 登记和并发更新 | `cluster/ledger.py`、`project/project_registry.py` | `test_ledger.py`、`test_registry_transactions.py` |
| 远端操作回执和恢复 | `cluster/job_journal.py`、`batch_results.py`、`bridge/job_actions.py` | `test_job_operation_boundaries.py`、`test_batch_orchestration.py`、`test_web_batch_outcomes.py` |
| 核时和预算 | `cluster/usage.py`、`bridge/jobs.py`、`assets/usage.js` | `test_usage.py`、`test_usage_presentation.py` |
| 研究检索、分析和报告 | `assets/research-explorer.js`、`analysis-workbench.js`、`report-workbench.js` | `test_research_explorer_assets.py`、`test_analysis_navigation.py`、`test_report_navigation.py` |

每个 Web 会话使用一个 `Api` 实例。各处理器共用该实例的依赖和锁。保留了原 264 个公开方法的名称、参数和默认值。修改接口时同时审查 `tests/fixtures/web_api_signatures.txt`。

| 新增接口 | 用途 |
|---|---|
| `dashboard_snapshot()` | 共用一次台账与登记表读取，返回计数、最近六条活动、项目管线和用量摘要。 |
| `proj_overview()` | 列表与进度来自同一份项目登记表和本次请求的成员清单缓存，后续操作仍重新校验。 |
| `clean_stale_jobs(dirs)` | 接收已确认的条目，在写锁内复查缺失状态，返回移出和跳过数量。旧入口 `clean_stale()` 仍可调用。 |

## 异常与恢复

- **台账不可读**　`ready` 表示当前列表可用。`degraded` 只显示可读记录并提供 `excluded_count`。`unavailable` 时项目页清除旧操作对象，作业页可保留上一批记录供查看。此时先检查登记文件和目录访问权限，再刷新。程序不会用空表覆盖损坏的登记文件。
- **导入与批量准备**　源文件夹改变会撤销旧扫描。确认成功后不再显示未完成草稿。登记失败时先核对目标目录和作业台账，避免重复生成。快速批量准备按新作业的 ID 和目录匹配，只勾选本批次。独立作业列在项目运行页，吸附能成员进度单独统计。

- **输入写入中断**　写入先在作业目录的 `.vcstudio-inputs.stage` 中暂存，随后逐文件替换。进程内异常会触发逆序回滚。文件系统只保证单个文件的原子替换。若发现遗留目录，先确认没有其他写入者，再核对 `previous/`、当前输入与作业记录。保留目录直到恢复核对结束。核对完成前不要启动计算。
- **远端回执不完整**　空回执、相互矛盾的证据或与目标作业号不符的取消回执会要求人工核对。请按原始作业号、调度器记录和本地操作日志确认，避免重复执行。不得通过换请求标识来绕过未决状态。
- **报告被阻止**　作业完成、ΔE 数值完整、报告文件生成和发布资格是不同事实。导入后必须获得服务端明确的最终报告许可。缺少证据时可以检查诊断结果，详见[报告合同](report-state-contract.md)。
- **共享参考与历史用量**　作业台账保留唯一作业行。复用同一分子参考时，项目页根据项目 ID 选择对应角色。核时按独立运行轮次计算，排除有记录的重新排队间隔。不能匹配运行轮次或核数时单列。

## 本地复核

在源码根目录使用 Python 3.10 或更高版本。安装 Node.js 才能执行前端行为回归。

```powershell
python -m pip install -e ".[dev,gui,charts,mol,docs,packaging]"
python -m pip check
python -m ruff check vcstudio tests packaging tools/check_workbench_ui.py tools/benchmark_dashboard.py
python -X utf8 -m pytest -q -p no:cacheprovider --cov=vcstudio --cov-fail-under=60 -rs
python -m pip wheel --no-deps --wheel-dir dist .
```

### 模拟首页与项目页刷新

```powershell
python tools/benchmark_dashboard.py --projects 20 --per-project 50 --repeats 15
python tools/benchmark_dashboard.py --view projects --projects 20 --per-project 50 --repeats 15
```

脚本以相同模拟数据运行旧版的三次读取或新版的首页汇总，逐轮核对作业状态、项目总数和成员完成数，再统计 JSON 字节数和中位耗时。比较时请在相同硬件、Python 环境和数据规模下，分别从新旧检出目录调用同一个脚本。旧版可从新版目录引用脚本的绝对路径。

基线与本轮的单次刷新读数如下。输入由内存提供，模拟了分析与报告验证。计数不包含实际科学解析、真实文件系统和集群访问。

| 指标 | 首页基线 | 首页重构后 | 项目页基线 | 项目页重构后 |
|---|---:|---:|---:|---:|
| 登记表读取 | 3 | 1 | 2 | 1 |
| 项目读取 | 60 | 20 | 40 | 20 |
| 作业清单读取 | 5,000 | 1,000 | 3,000 | 1,000 |
| 分析调用 | 20 | 20 | 20 | 20 |
| 返回数据大小（字节） | 421,010 | 12,960 | 14,860 | 14,896 |

### 离线浏览器检查

可选的 Playwright 检查使用真实本地桥接函数和合成数据。可指定已安装的 Chromium 内核浏览器，省略 `--browser` 时需已安装 Playwright 的 Chromium。

```powershell
python -m pip install playwright
python tools/check_workbench_ui.py --browser "C:\Program Files\Google\Chrome\Application\chrome.exe" --screenshots tmp/ui
```

脚本使用两个同名项目和十条合成作业，核对首页、快捷搜索、项目切换、检索范围、报告正文、助手首次打开和读取失败后的恢复。专家模式遍历 35 条路由、两种语言和五档窗口宽度。最后在隔离目录中导入合成四件套并准备另一个独立批次，检查源文件字节、作业选择和草稿状态。检查不调用提交、远程同步或模型发送接口。操作系统 WebView2、真实调度器和外部应用仍需按目标环境分别验收。

### Windows 单文件程序

```powershell
python packaging/build_exe.py --full
$exe = (Resolve-Path -LiteralPath 'dist\VASP Catalyst Studio.exe').Path
foreach ($profileName in 'full','journey') {
    $report = Join-Path (Resolve-Path dist) "health-$profileName.json"
    & $exe --healthcheck --healthcheck-profile $profileName --healthcheck-output $report | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "$profileName failed" }
    $health = Get-Content -Raw -Encoding utf8 -LiteralPath $report | ConvertFrom-Json
    if (!$health.ok -or !$health.frozen -or $health.profile -ne $profileName) {
        throw "Invalid $profileName report"
    }
}
```

`full` 检查资源、语言包、数值与文档能力，并生成中文 PDF 核对项目符号、吸附能公式中的两个减号和 Li₂S₈ 下标。`journey` 在隔离目录登记合成作业，生成诊断报告，重建服务后复核台账、项目与历史版本。预期发布条件仍为 `blocked`。真实 VASP 计算和实验基准见[科学验证协议](validation.md)。
