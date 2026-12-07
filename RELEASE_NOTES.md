# OT4SC 发布记录（Next-Version v1.0 / Schema v2.0）

> **发布日期**：2026-12-06
> **诚实性声明**：本发布记录严格区分**已实测验收的能力**与**因缺少对应物理集群而尚未探测的能力**。本地单机验证通过**不等同于**大型多节点 HPC 集群项目已通过全平台验收。

---

## 一、已完成并验证的核心能力（Tasks 01–19 + P0/P1 审计补齐）

1. **P0 跨平台换行稳定性修复**：在仓库根目录新增 [.gitattributes](.gitattributes) 强制全部源码/配置/文档/元数据统一 LF，清除全部残留 CR/CRLF，并在干净检出上验证 SHA-256 源码映射与测试 100% 通过。
2. **仓库全面审计（Task 01）**：产出 `IMPLEMENTATION_AUDIT.md`。
3. **统一未探测机制与 Schema v2.0（Task 02）**：统一 7 态 `probeStatus` 与 6 类 `sourceOrigin`，未探测数值强制 `null`，禁止 AI 假设/理论推导冒充实测；新增 `scripts/migrate_analysis.py` 无损迁移 v1.0 → v2.0。
4. **项目接入与统一根路径配置（Task 03）**：`scripts/project_config.py` 持久化 `project.config.json` 与路径防覆盖/防误删安全护栏。
5. **科学背景研究、联网归档与可视化（Task 04）**：
   - `scripts/record_background.py`（多层次背景 + SVG 原理示意图 + `BACKGROUND_REPORT.md`）。
   - `scripts/web_research.py`（真实 HTTP/HTTPS 抓取与本地快照归档、SHA-256 存证、正文抽取、引用登记与可选思路提取）。
6. **硬件平台资料研究与实际探测（Tasks 05–06）**：`scripts/hardware_manager.py` 双线独立存储（官方架构图 + 本机真实 CPU/GPU/内存/工具链探测 + 基准导入）。
7. **物理算法、多语言编译数据库与数据流、阶段级插桩（Tasks 07–10）**：
   - `scripts/analyze_code_and_dataflow.py`：支持 `compile_commands.json` 编译数据库解析、Python AST + C/C++/CUDA/Fortran 源码与数据流扫描（AoS/SoA 结构体识别、`MPI_*` 通信边、`cudaMemcpy` 设备搬运、Fortran 多维数组）以及 Python `sys.setprofile` 动态追踪。
   - `scripts/stage_instrument.py`：提供 Python `StageTimer` SDK、可编译的 C/C++/OpenMP/MPI 单头文件探针生成器（`ot4sc_stage_probe.h`）以及阶段/并行事件 JSONL 导入与数据流量绑定。
8. **原生多 Profiler 解析、真实流量绑定与诚实 Roofline（Tasks 10.11 & 11）**：
   - `scripts/ingest_perf.py`：内置 `perf stat`、`perf report`、`LIKWID`、`nsys stats`、`ncu --csv`、`mpiP` 与 JSON 原生解析器，支持 `--bind-data-object` 将实测字节流量绑定回 `data_objects[].measured_traffic_bytes`。
   - `scripts/perf_model.py`：热点归因、诚实 Roofline（缺少实测数据时强制 `insufficient_data` 不画虚构点）与瓶颈→思路池联动。
9. **优化思路池（Task 12）**：`scripts/idea_pool.py` 支持手动/AI 写入、本地文档与联网归档提取、相似度去重合并、状态与用户决策流转、实验反馈及检索。
10. **版本管理、Git Worktree、内容去重与受控实验（Tasks 13–16）**：
    - `scripts/version_manager.py`：六类不可变快照、基于 SHA-256 的共享对象库去重（`versions/objects/` + 硬链接）、真实 `git worktree` 集成（`worktree-add/list/remove`）、非破坏性恢复、多分支分叉与五维对比。
    - `scripts/experiment_runner.py`：赛题红线门禁、编译/正确性/纯净基准验证、用户正式接受门禁、独立实验报告与一键复现。
11. **12 视图统一工作台、增量渲染缓存与浏览器端实测验收（Task 17 & 19.13）**：
    - `scripts/render_viewer.py`：支持模块级增量渲染缓存（`.render_cache.json` + `--incremental` / `--changed-module`）。
    - `scripts/workbench_server.py`：`127.0.0.1` 受控本地服务，**已在真实浏览器中访问 `http://127.0.0.1:8765/` 完成 12 视图遍历、0 JS 报错、源码高亮、全局版本/物理阶段切换、五维对比与表单持久化写入验收**。
12. **14 核心 Skill 与完整验证（Tasks 18–19）**：14 个独立 Skill、48 项同步资源校验通过、40 项自动化测试连续三次全部通过。

---

## 二、未探测能力与已知限制（诚实声明）

| 能力项 | 当前状态 | 说明 |
|---|---|---|
| 大型多节点 HPC 科研软件（OpenLB / SeisSol / WRF / LAMMPS 等）实测（19.15） | **未探测（`not_probed`）** | 已在本地完成 1D Poisson Jacobi 与 2D Heat Diffusion PDE 真实端到端优化验证，尚未在多节点集群上对大型 MPI+GPU 科研软件运行全流程。 |
| Linux PMU `perf` / Slurm / InfiniBand / AMD ROCm / 华为昇腾硬件实测（19.16） | **未探测（`not_probed`）** | 当前主机为 Windows 11（已实际探测 32 核 CPU 与 NVIDIA GeForce RTX 5060 Laptop GPU）；Linux/集群专用工具解析器已通过样本测试，真实 Linux 节点硬件采集需在目标集群执行。 |
| PDF 本地文档解析（`idea_pool.py extract-doc`） | **条件依赖** | 需环境安装 `pypdf`；未安装时如实写入 `gaps`。 |
