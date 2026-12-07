---
name: sci-project-intake
description: 接入科学计算源码或算例，配置统一根路径（project.config.json）、路径安全护栏、版本基线、运行条件与赛题规则标准。用于开始分析或补齐复现条件。
---

# 项目接入与统一根路径配置

先读 [数据契约](references/data-contract.md)，超算竞赛项目补充阅读 [三大超算竞赛指南](references/hpc-competition-guide.md)，增量更新 `project.config.json`、`project`、`versions`、`runs`、`evidence`、`gaps` 与 `analysis_status`。不要假设特定科学领域、语言或操作系统。

## 统一根路径配置（`project.config.json`）

项目接入时必须通过 `scripts/init_project.py --project-root <项目根目录>`（或 `scripts/project_config.py`）持久化生成 `project.config.json`，统一管理以下根路径：

1. **项目根路径**（`project_root`）：科学计算项目根目录。
2. **原始源码路径**（`source_root`）：待分析原始程序所在目录（默认 `<project_root>/src`）。
3. **版本管理根路径**（`versions_root`）：默认 `<project_root>/versions/`，含 `native/`、`annotated/`、`experimental/`、`optimized/`。
4. **优化根路径**（`optimization_root`）：默认 `<versions_root>/optimized/`，用户可独立指定自定义优化根目录。
5. **分析产物路径**（`analysis_root`）：默认 `<project_root>/analysis/`，含 `analysis.json`、`background/`、`hardware/research/`、`hardware/probing/`、`physical/`、`code/`、`dataflow/`、`ideas/`。
6. **性能产物路径**（`performance_root`）：默认 `<analysis_root>/performance/`，存放性能工具原始输出与处理结果。
7. **其他工程路径**：`build_root`（`<project_root>/build/`）、`references_root`（`<project_root>/references/`）、`runs_root`、`experiments_root`、`reports_root`。

> **路径安全护栏**：所有 Skill 与脚本必须读取 `project.config.json`，**严禁自行创建不受管理的优化目录**；系统自动阻止写入或覆盖受保护的 `source_root` 与不可变 `versions/native/`，并阻止误删除根路径或基线目录。

## 工作要点

- 从题面、仓库文档、构建文件和现有脚本识别真正的入口、版本、依赖、输入配置和运行目录。用户已提供的信息直接复用。
- **赛题规则管理**：一旦用户提供赛题文本或附件，立即运行 `generate_problem_rules.py` 生成/更新 `PROBLEM_RULES.md`，并将竞赛系列、任务类型、允许源码修改（`allow_source_modification`）、允许混合精度（`allow_mixed_precision`）、允许优化范围（`allowed_optimization_scope`）与运行限制（`runtime_limits`）写入 `project.competition_profile`。
- 记录源码提交并在 `versions/native/` 中只读保留原始基线（`project.native_baseline.immutable = true` 且 `versions[]` 登记 `ver-native`）；存在未提交修改时补充补丁或内容 hash。
- 与项目已有标准对齐：残差、场误差、守恒、统计量、边界条件或参考输出；未知时记录 `gap` 与 `unverified` 状态，不自行把“程序退出成功”当作数值正确。
- 记录编译器及选项、精度、线程/进程、绑定、硬件和依赖；运行命令注明工作目录。未运行的计划写 `planned`。

## 交付与退出条件

交付持久化且通过安全校验的 `project.config.json`、`PROBLEM_RULES.md`、初始化的 `analysis.json`（v2.0）、只读 `versions/native/MANIFEST.json` 以及可执行或待补齐的构建/运行说明与正确性标准。
