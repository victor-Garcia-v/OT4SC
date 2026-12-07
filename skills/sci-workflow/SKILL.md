---
name: sci-workflow
description: 按用户目标编排科学计算程序的项目接入、背景、硬件、数值算法、双线代码映射、执行追踪、数据流、性能建模、思路池、优化实验、版本管理与统一工作台。
---

# OT4SC 科学计算分析总流程（14 个核心 Skill）

交付与用户范围一致、证据完备、严格区分已探测与未探测的分析闭环。先读 [数据契约](references/data-contract.md)。接入新语言/硬件时读 [适配器约定](references/adapter-protocol.md)；开展性能测试时读 [性能测试工具分级指南](references/perf-profiling-guide.md)；面对超算竞赛赛题时读 [三大超算竞赛指南](references/hpc-competition-guide.md)。

## 路由（14 个独立 Skill）

| 用户目标 | 对应独立 Skill | 确定性脚本支撑 |
|---|---|---|
| 项目接入、统一根路径（`project.config.json`）、赛题规则 | `sci-project-intake` | `init_project.py`, `project_config.py`, `generate_problem_rules.py` |
| 科学背景联网研究、多层次解释与配图 | `sci-background-research` | `record_background.py` |
| 硬件平台官方资料研究与实际运行环境探测 | `sci-hardware` | `hardware_manager.py` |
| 控制方程、离散方法、物理阶段与迭代层次 | `sci-numerical-method` | `analyze_code_and_dataflow.py record-numerical` |
| 源码扫描、静态调用、并行结构与物理↔代码双线映射 | `sci-code-map` | `analyze_code_and_dataflow.py scan-code` |
| 实际程序执行流程、调用次数与时间线追踪 | `sci-execution-trace` | `analyze_code_and_dataflow.py trace-python` |
| 数据对象、内存布局、RAW/WAR/WAW 依赖与数据流 | `sci-dataflow` | `analyze_code_and_dataflow.py scan-dataflow` |
| 三档性能探测、热点归因、诚实 Roofline 与瓶颈诊断 | `sci-performance` | `ingest_perf.py`, `perf_model.py` |
| 优化思路池（手动/AI/文档提取/去重/状态与实验反馈） | `sci-idea-pool` | `idea_pool.py` |
| 受控优化实施、赛题红线门禁、正确性与加速比验证 | `sci-optimization` | `experiment_runner.py`, `link_perf_opt.py` |
| 六类不可变版本快照、演化树、非破坏性恢复、分叉与五维对比 | `sci-version-management` | `version_manager.py` |
| 实验台账、重复统计、失败留痕与科研可复现入口 | `sci-experiment-log` | `run_and_record.py`, `experiment_runner.py` |
| 12 视图统一交互工作台、离线报告与本地受控服务 | `sci-visualization` | `render_viewer.py`, `workbench_server.py` |

各 Skill 可单独调用，也可由本总控按需串联；未安装的子 Skill 如实报告缺失，不声称已调用。

## 执行原则与依赖门禁

1. **统一根路径与安全护栏**：先确认或初始化 `<项目目录>/project.config.json`（所有相对路径以解析后的 `project_root` 为基准）；原始源码与 `versions/native/` 永久受保护，禁止创建不受管理的优化目录。
2. **统一未探测机制**：所有脚本与 Skill 严格执行 `analysis.json` v2.0 契约；旧版 v1.0 先通过 `migrate_analysis.py` 无损迁移。缺失前置探测时保持 `null` 与 `not_probed`/`unverified`/`insufficient_data`，禁止用 `0` 或 AI 猜测填充实测结果。
3. **并行与增量推进**：`sci-background-research` 与 `sci-hardware`（资料研究）可并行开展；任意模块更新后可增量合并并重渲染工作台，无需全量重跑。
4. **思路池与版本联动**：硬件研究、性能瓶颈诊断发现的候选方向写入 `idea_pool.py`；每轮优化前后由 `version_manager.py` 生成不可变快照，所有运行与性能数据绑定 `version_id`。
5. **用户决策权**：优化方向选择、正式接受版本（`user_decision=accepted`）、版本回退与分支创建必须保留用户主导决策。

## 随包脚本清单（相对本 Skill 目录 `scripts/`）
- 基础与迁移：`init_project.py`, `project_config.py`, `analysis_io.py`, `merge_analysis.py`, `validate_analysis.py`, `migrate_analysis.py`, `generate_problem_rules.py`
- 科学、硬件与程序分析：`record_background.py`, `web_research.py`, `hardware_manager.py`, `analyze_code_and_dataflow.py`, `stage_instrument.py`
- 性能、思路、优化与版本：`run_and_record.py`, `ingest_perf.py`, `perf_model.py`, `idea_pool.py`, `link_perf_opt.py`, `version_manager.py`, `experiment_runner.py`
- 可视化工作台：`render_viewer.py`, `workbench_server.py`
