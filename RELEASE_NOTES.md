# OT4SC 发布记录（Next-Version v1.0 / Schema v2.0）

> **发布日期**：2026-12-06
> **诚实性声明**：本发布记录严格区分**已在本地实测验收的功能**与**受限于当前本地环境而尚未探测的多节点 HPC / GPU 集群能力**。最小科学计算端到端案例通过**不等同于**大型真实 HPC 集群项目已通过全平台验收。

---

## 一、已完成并验证的核心能力（Tasks 01–19）

1. **仓库全面审计（Task 01）**：产出 `IMPLEMENTATION_AUDIT.md`，对原有 11 Skill、13 脚本、Schema 与查看器完成逐项核查。
2. **统一未探测机制与 Schema v2.0（Task 02）**：
   - 建立 `probed` / `measured` / `not_probed` / `probe_failed` / `unverified` / `source_confirmed` / `insufficient_data` 状态体系与 6 类信息来源分类。
   - 强制未探测数值为 `null`、禁止 AI 假设或理论计算冒充实测结果；新增 `scripts/migrate_analysis.py` 无损迁移 v1.0 → v2.0。
3. **项目接入与统一根路径配置（Task 03）**：
   - 新增 `scripts/project_config.py`（`project.config.json` 持久化、独立自定义 `versions_root`/`optimization_root`、源码与基线防覆盖/防误删安全护栏），并全面接入各核心脚本。
4. **科学背景研究与可视化（Task 04）**：
   - 新增 `scripts/record_background.py`（多层次结构入库、`BACKGROUND_REPORT.md`、自动生成带标注的 SVG 原理示意图）及图文可展开可视化页面。
5. **硬件平台资料研究与实际探测（Tasks 05–06）**：
   - 新增 `scripts/hardware_manager.py`，实现官方资料研究（架构 SVG 图 + 特性思路自动提取）与实际环境探测（主机/节点身份识别、CPU/GPU/NPU/内存/NUMA/互连/软件环境/资源分配探测与基准导入）严格双线独立存储。
6. **物理算法、双线映射、动态追踪与数据流（Tasks 07–10）**：
   - 新增 `scripts/analyze_code_and_dataflow.py`，提供 Python AST + C/C++/CUDA/Fortran 静态源码扫描、数据对象与 RAW/WAW 依赖扫描、物理↔代码多对多映射及 Python `sys.setprofile` 真实动态调用/时间线追踪与静动态路径对比。
7. **性能建模与诚实 Roofline（Task 11）**：
   - 新增 `scripts/perf_model.py`，实现阶段热点排序、诚实 Roofline（缺少实测数据时标 `insufficient_data` 绝不画虚构点）与瓶颈诊断自动写入思路池。
8. **优化思路池（Task 12）**：
   - 新增 `scripts/idea_pool.py`，支持手动/AI 写入、本地文档（MD/TXT/PDF）提取、相似思路去重合并、状态与用户决策流转、实验反馈回填及结构化检索。
9. **受控优化实验与科研可复现（Tasks 13 & 16）**：
   - 新增 `scripts/experiment_runner.py`，实现赛题规则门禁、隔离优化目录构建与正确性验证、可比性检查与加速比计算、用户正式接受门禁、独立 `EXPERIMENT_REPORT.md` 与一键复现。
10. **版本快照、演化树、非破坏性恢复与五维对比（Tasks 14–15）**：
    - 新增 `scripts/version_manager.py`，实现六类不可变快照、SHA-256 完整性校验、脏工作区检查与非破坏性恢复、任意历史版本分叉及五维对比（源码/算法/数据流/性能可比性/正确性）。
11. **12 视图统一工作台与本地受控服务（Task 17）**：
    - 升级 `scripts/render_viewer.py` 为 12 视图离线统一工作台（含全局版本选择器、全局物理阶段选择器、双线视图、诚实 Roofline 图、版本演化树与五维对比），新增 `scripts/workbench_server.py`（仅绑定 `127.0.0.1` 的受控本地交互接口）。
12. **14 核心 Skill 体系（Task 18）**：
    - 新增 `sci-hardware`、`sci-idea-pool`、`sci-version-management`，全面升级其余 11 个 Skill 并完成资源同步与打包更新。

---

## 二、未探测能力与已知限制（诚实声明）

| 能力项 | 当前状态 | 说明 |
|---|---|---|
| 真实大型 HPC 项目（OpenLB / SeisSol / WRF / LAMMPS 等）实测（19.15） | **未探测（`not_probed`）** | 当前本地环境仅完成 1D Poisson Jacobi 最小端到端科学计算案例验证，尚未在真实超算节点上对大型 MPI+GPU 科研软件运行全流程。 |
| 多平台硬件集群实测（Linux PMU `perf` / NVIDIA `nsys`/`ncu` / AMD ROCm / 华为昇腾 `npu-smi` / InfiniBand / Slurm）（19.16） | **未探测（`not_probed`）** | 当前运行环境为本地 Windows 主机；Linux/GPU/NPU/IB 探测分支均已实现并具备失败降级（返回 `null` + `probe_failed`），但需在对应物理集群上实际验证。 |
| PDF 本地文档解析（`idea_pool.py extract-doc`） | **条件依赖** | 需用户环境安装 `pypdf`；未安装时如实写入 `gaps` 而不报错崩溃。 |
| C/C++/Fortran 深度指针别名与宏展开静态分析 | **部分实现** | 当前静态扫描器提供基础正则/结构提取；复杂工程建议通过 `contracts/adapter-protocol.md` 接入 Clang `compile_commands.json` 等领域适配器。 |
