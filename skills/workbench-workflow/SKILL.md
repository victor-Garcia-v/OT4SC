---
name: workbench-workflow
description: 统筹 SciSim-Opt 全链路分析与工程化闭环，负责 Schema v2.0 校验合并、内容哈希增量渲染 12 视图工作台与本地受控 HTTP 服务。
---

# SciSim-Opt 全链路工作台编排

先读[数据契约](references/data-contract.md)。本 Skill 作为总编排入口，把 SciSim-Opt 的叙事分析模块（01–06）与工程治理模块（项目接入、硬件平台、思路池、版本管理、统一可视化工作台）整合为一致的闭环。

## 推荐执行链路

1. **项目接入**：`$project-intake`（`init_project.py` + `generate_problem_rules.py` + 原生快照）。
2. **背景与物理**：`$background-research` → `$physical-process` → `$interactive-image`（叙事报告 + 概念图 + 多边形热区 `hotspots.json` + 可配置联网查找渠道）。
3. **硬件与代码**：`$hardware-platform`（官方规格 vs 目标机实测）+ `$code-analysis`（静态 AST/编译库 + 源码映射 + 动态执行/阶段插桩）。
4. **数据、并行与性能**：`$data-parallelism`（三口径流量 + MPI 多 Rank 负载均衡）→ `$performance-analysis`（纯净基线 + Tier 1/2/3 Profiling + 诚实 Roofline）。
5. **思路、优化与版本**：`$idea-pool` → `$optimization-advisor`（受控实验 + 正确性校验 + 用户接受闸门）→ `$version-management`（只读快照演化树与五维对比）。
6. **校验与工作台渲染**：
   - 校验与合并：`scripts/validate_analysis.py`、`scripts/merge_analysis.py`、`scripts/migrate_analysis.py`。
   - 离线增量渲染：`scripts/render_viewer.py analysis/analysis.json --output analysis/workbench.html --source-root <源码目录> --asset-root analysis --incremental`（基于磁盘实际文件内容哈希自动失效过期缓存）。
   - 本地受控服务：`scripts/workbench_server.py --workspace analysis --source-root <源码目录> --port 8765`（仅绑定 `127.0.0.1`，提供思路添加、联网渠道管理、版本对比与增量重渲染 API）。

## 交付

交付通过 Schema v2.0 与源码哈希校验的 `analysis/analysis.json`、各模块 Markdown 报告与图解、以及离线/联机可用的 12 视图统一工作台 `analysis/workbench.html`。
