# SciSim-Opt 使用指南（融合统一工作台版）

SciSim-Opt 帮助接手陌生科学计算程序的开发者，从现实问题一路读到物理机理、源码映射、数据与并行、硬件平台、性能证据、优化思路与受控版本实验。本仓库沿用 `ziyang22/SciSim-Opt` 的简洁目录结构与叙事分析方法，并完整融合了 **Schema v2.0 强防错数据契约、21 个 Python 工程脚本、12 视图离线/联机统一可视化工作台（支持多边形热区与可配置联网渠道）、`0o444` 只读内容寻址版本库与自动化测试套件**。

OpenFOAM 的 DrivAer 2130 万网格示例不仅保留了原有的模块 01–03 叙事报告、科普插图与纯 CSS 多边形交互页，还补齐了基于真实 C++ 源码与 576 核归档日志的 **模块 04（数据与并行）、模块 05（诚实性能基线与待测缺口）、模块 06（证据约束优化建议与思路池）、模块 07（硬件调研/探测分离）、模块 08（只读不可变原生快照）**，以及统一结构化底座 [analysis/analysis.json](analysis/analysis.json) 和一体化工作台 [analysis/workbench.html](analysis/workbench.html)。

## 内置开发示例

- **真实工业算例**：[OpenFOAM DrivAer](example/openfoam/README.md)（`example/openfoam/`），收录 KunPengHPCGame S3 固定提交的 `simpleFoam` 求解器源码（含 `UEqn.H`、`pEqn.H`、`lduMatrixATmul.C`）与 576 进程归档运行摘录。打开 [analysis/workbench.html](analysis/workbench.html) 或启动本地受控服务即可在 12 个视图中联动浏览多边形绕流热区、C++ 源码高亮、数据流三口径与优化思路池。
- **轻量自测算例**：`example/minimal/`（1D Jacobi 最小示例），用于快速验证脚本与回归测试。

## 1. 初始化工作区

推荐在目标科学计算项目根目录下挂载 `SciSim-Opt/`，并通过统一配置脚本初始化 `project.config.json` 与 `analysis/analysis.json`：

```sh
# 方式 A：使用自动化脚本初始化统一根路径配置、防覆盖保护与 SciSim-Opt 编号目录
python scripts/init_project.py \
  --output /path/to/scientific-project/analysis \
  --name "My Scientific App" \
  --project-root /path/to/scientific-project \
  --source-root /path/to/scientific-project/src
```

也可直接沿用原始 Shell 方式复制 `README.md`、`skills/`、`contracts/`、`schemas/`、`scripts/` 到目标项目下的 `SciSim-Opt/` 目录。典型工作区结构如下：

```text
scientific-project/                     科学计算项目根目录
├── cases/                              算例和输入，沿用原项目结构
├── references/                         赛题说明、论文等原始资料
├── experiments/                        原始日志和采样文件
├── project.config.json                 统一根路径、安全写删保护与联网查找渠道配置
├── versions/                           四角色不可变版本管理（0o444 只读对象库 objects/）
│   ├── objects/                        内容寻址去重只读对象库
│   ├── native/                         原始未修改基线快照
│   ├── annotated/                      注解/插桩版本快照
│   ├── experimental/                   候选实验快照（完整保留成功与失败分支）
│   └── optimized/                      用户正式接受的优化版本快照
└── SciSim-Opt/                         工具根目录
    ├── README.md
    ├── contracts/                      数据契约、适配器协议、Profiling 与竞赛指南
    ├── schemas/                        analysis.schema.json (v2.0，含多边形热区)
    ├── scripts/                        全链路自动化分析、采集、校验、版本与工作台脚本
    ├── skills/                         12 个可独立分发的 kebab-case Skill
    ├── tests/                          完整自动化回归测试套件
    └── analysis/                       统一 analysis.json、编号模块报告与 12 视图工作台
        ├── analysis.json               单一权威结构化数据底座
        ├── workbench.html              12 视图统一交互工作台
        ├── 01_background/              科学背景、联网归档与概念分镜图
        ├── 02_physical_process/        物理机理、最小单元、总览图、hotspots.json 与交互页
        ├── 03_code_analysis/           物理-代码映射、AST 扫描、执行流程图与动态追踪
        ├── 04_data_parallelism/        物理数据流、三口径流量与多 Rank 执行层次
        ├── 05_performance/             纯净基线、Tier 1/2/3 Profiling 与诚实 Roofline
        ├── 06_optimization/            优化建议、多来源思路池与受控实验报告
        ├── 07_hardware/                硬件官方规格研究（research/）与实际探测（probing/）
        └── 08_versions/                版本演化与五维对比记录
```

## 2. 快速体验统一工作台与工程脚本

```sh
# 1. 重建 OpenFOAM DrivAer 统一 analysis.json、不可变基线快照并增量渲染工作台
python scripts/import_scisim_example.py

# 2. 启动本地受控工作台服务（仅绑定 127.0.0.1，支持在线增改思路、配置联网渠道、版本对比）
python scripts/workbench_server.py \
  --workspace analysis \
  --source-root example/openfoam/simpleFoam-submission \
  --port 8765

# 3. 人为配置联网资料查找渠道（支持网站名称或网址）并执行真实联网归档
python scripts/web_research.py add-channel --workspace analysis --site "IEEE Xplore"
python scripts/web_research.py add-channel --workspace analysis --site "https://doc.openfoam.com" --name "OpenFOAM Docs" --category code
python scripts/web_research.py list-channels --workspace analysis

# 4. 校验契约完整性与运行全部自动化测试
python scripts/check_toolkit.py
python -m unittest discover -s tests -v
```

## 3. 路径与文件命名

- **路径相对谁。** 请求里的 Skill 和项目路径相对打开的工作目录。报告里的 Markdown 相对链接以报告所在目录为起点；`analysis.json` 中的 `sources[].path` 与 `artifact_path` 一律使用安全 POSIX 相对路径并拒绝路径穿越。
- **资料放哪里。** 源码、算例、原始资料和原始采样留在科学计算项目；`skills/` 存可复用工作说明；`analysis/` 存针对具体项目的报告、图像、`analysis.json` 与 `workbench.html`；不可变历史代码快照统一归档于 `versions/objects/`（`0o444` 只读）。
- **怎样命名。** Skill 统一使用小写英文与连字符（如 `data-parallelism/SKILL.md`、`hardware-platform/SKILL.md`）。分析目录沿用编号与下划线（`01_background` 至 `08_versions`）。
- **再次生成与增量渲染。** 叙事报告复跑可放入 `runs/YYYYMMDD-HHMMSS/` 避免覆盖；工作台渲染使用 `--incremental` 按磁盘实际文件内容 SHA-256 自动判断缓存是否过期，修改源码后自动标为 `stale` 绝不展示过期代码。
- **怎样找到结果。** 可先打开统一入口 [analysis/workbench.html](analysis/workbench.html) 浏览全部 12 视图，也可直接阅读 DrivAer 各模块报告：[01 背景](analysis/01_background/report.md)、[02 物理过程](analysis/02_physical_process/report.md)（[纯 CSS 交互图](analysis/02_physical_process/interactive.html)）、[03 代码分析](analysis/03_code_analysis/physical_mapping.md) / [执行流程](analysis/03_code_analysis/execution_flow.md)、[04 数据与并行](analysis/04_data_parallelism/physical_dataflow.md) / [执行层次](analysis/04_data_parallelism/execution_hierarchy.md)、[05 性能分析](analysis/05_performance/baseline.md) / [剖析报告](analysis/05_performance/performance_analysis.md)、[06 优化建议](analysis/06_optimization/optimization_recommendations.md)。

## 4. 模块入口、Skill 与配套脚本

| 模块 | Skill | 核心脚本 | 主要产物 |
| --- | --- | --- | --- |
| 00 项目接入与规则 | [project-intake](skills/project-intake/SKILL.md) | `init_project.py`, `project_config.py`, `generate_problem_rules.py` | `project.config.json`、`analysis/analysis.json`、`PROBLEM_RULES.md` |
| 01 科学背景研究 | [background-research](skills/background-research/SKILL.md) | `web_research.py`, `record_background.py` | `analysis/01_background/report.md`、`illustration.png`、联网快照与渠道配置 |
| 02 物理模拟过程 | [physical-process](skills/physical-process/SKILL.md) | `analyze_code_and_dataflow.py record-numerical` | `analysis/02_physical_process/report.md`、`overview.png`、`hotspots.json`、`interactive.html` |
| 03 代码分析 | [code-analysis](skills/code-analysis/SKILL.md) | `analyze_code_and_dataflow.py`, `stage_instrument.py` | `analysis/03_code_analysis/physical_mapping.md`、`execution_flow.md`、`code-map.json` |
| 04 数据与并行 | [data-parallelism](skills/data-parallelism/SKILL.md) | `analyze_code_and_dataflow.py scan-dataflow`, `stage_instrument.py` | `analysis/04_data_parallelism/physical_dataflow.md`、`execution_hierarchy.md`、三口径流量与多 Rank 统计 |
| 05 性能分析 | [performance-analysis](skills/performance-analysis/SKILL.md) | `run_and_record.py`, `ingest_perf.py`, `perf_model.py` | `analysis/05_performance/baseline.md`、`performance_analysis.md`、诚实 Roofline |
| 06 优化建议与思路池 | [optimization-advisor](skills/optimization-advisor/SKILL.md) / [idea-pool](skills/idea-pool/SKILL.md) | `idea_pool.py`, `experiment_runner.py`, `link_perf_opt.py` | `analysis/06_optimization/optimization_recommendations.md`、优化思路池与独立实验报告 |
| 07 硬件平台调研与实测 | [hardware-platform](skills/hardware-platform/SKILL.md) | `hardware_manager.py` | `analysis/07_hardware/research/` 与 `probing/`（理论规格 vs 目标机实测分离） |
| 08 版本管理与五维对比 | [version-management](skills/version-management/SKILL.md) | `version_manager.py` | `versions/objects/`（`0o444` 只读）、演化树、非破坏性恢复/分叉与五维对比 |
| 共享：多边形交互图像 | [interactive-image](skills/interactive-image/SKILL.md) | `render_viewer.py` (`visual_canvas`) | 支持 `polygon` + `marker` 与 `rect` 的交互热区画布 |
| 总编排与统一工作台 | [workbench-workflow](skills/workbench-workflow/SKILL.md) | `validate_analysis.py`, `merge_analysis.py`, `render_viewer.py`, `workbench_server.py` | 12 视图统一工作台 `analysis/workbench.html` 与本地受控 HTTP 服务 |
