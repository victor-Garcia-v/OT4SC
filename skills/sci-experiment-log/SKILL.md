---
name: sci-experiment-log
description: 整理科学计算项目的源码版本、配置、运行日志、测量与优化实验，建立可复现索引。用于保存分析进展、比较实验或交接工作区记录。
---

# 版本与实验台账

先读 [数据契约](references/data-contract.md)。维护 project、runs、experiments、evidence 与 gaps 的可追溯关联。

## 记录规则

- 从真实文件和日志建立索引，不根据聊天中的计划创建“已完成运行”。已有资料缺少版本、输入或环境时保留未知。
- 源码标识包含提交及未提交差异；输入、配置、补丁和必要产物采用内容 hash。区分工具版本、分析数据版本和被分析程序版本。
- 每次运行保留命令、工作目录、环境、状态、日志、正确性和指标；失败及无收益结果同样保留。敏感环境值不写入台账。
- 建议目录：`PROBLEM_RULES.md`（赛题规则文档）、`versions/native/`（不可变原始基线）、`versions/opt/<experiment-id>/`（优化补丁与版本）、`perf/<run-id>/`（性能采样与剖析报告）、`runs/<run-id>/`、`experiments/<experiment-id>/`（含 `PERF_OPT_LINK.md`）、`reports/`。大采样与二进制结果不强制进入 Git，用可访问位置和 hash 关联。
- 报告引用的文件必须存在或明确标记外部/缺失。源码位置失效、输入变化或配置漂移时更新受影响结论的状态。
- 先读取现有 analysis.json，按 ID 合并再原子写入；不重编号、不覆盖其他功能记录。归档整理不隐含删除原文件、提交或推送远程仓库。

## 交付与脚本支撑

- 配合 `scripts/run_and_record.py`、`scripts/experiment_runner.py` 与 `scripts/version_manager.py` 维护实验唯一 ID、命令与环境配置、原始日志、重复实验统计、失败原因、独立 `EXPERIMENT_REPORT.md` 以及 `experiment_runner.py reproduce` 一键复现入口。
- 版本管理保存程序与分析快照，实验管理保存运行与验证过程，两者通过 `parent_version_id`、`candidate_version_id`、`idea_id` 和 `run_id` 双向关联。
