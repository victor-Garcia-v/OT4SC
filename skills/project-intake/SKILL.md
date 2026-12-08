---
name: project-intake
description: 初始化 SciSim-Opt 统一根路径配置（project.config.json）、锁定不可变原始基线并解析赛题规则与正确性判据。
---

# 项目接入、路径治理与赛题规则

先读[数据契约](references/data-contract.md)与[超算竞赛约束指南](references/hpc-competition-guide.md)。负责在进入分析前建立统一且安全的工作区边界，防止任何后续优化或构建覆盖原源码或原生基线。

## 流程与脚本入口

1. **统一根路径配置与工作区初始化**：运行 `scripts/init_project.py --output analysis --name "<项目名>" --project-root <项目根目录>`，自动生成 `project.config.json`（含 `01_background` 至 `08_versions` 编号目录、可配置联网查找渠道、以及 `source_root` / `versions/native` / `versions/objects` 写删保护）与初始 `analysis/analysis.json`。
2. **赛题与约束解析**：提供赛题原文后运行 `scripts/generate_problem_rules.py`，生成 `PROBLEM_RULES.md` 并写入 `project.competition_profile`（是否允许改源码、是否允许混合精度、功耗上限、正确性红线）。
3. **固定原生基线**：在原源码未修改状态下调用 `scripts/version_manager.py snapshot --role native` 固化只读不可变基线快照，记录 Git 提交或源码目录 SHA-256。

## 交付

交付校验通过的 `project.config.json`、`analysis/analysis.json`、`PROBLEM_RULES.md`、不可变原生快照以及待核对的 `gaps`。
