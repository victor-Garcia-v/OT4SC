---
name: sci-idea-pool
description: 管理科学计算程序优化思路池，支持用户手动添加、AI 写入、文献与本地文档提取、相似思路去重合并、状态流转、实验结果反馈及按版本查询。
---

# 优化思路池（Optimization Idea Pool）

先读 [数据契约](references/data-contract.md)。维护 `optimization_ideas[]` 与 `<ideas_root>/ideas.json`，供用户与 AI 在多轮优化中协同使用。

> **核心原则**：思路收录、用户选择、正式实施是三个独立操作。思路池**不是**自动修改源码的触发器；所有预期收益必须显式标注为待验证假设（`source_origin` 区分 `user_input` / `ai_hypothesis` / `official_doc` / `actual_probe`）。

## 确定性工具操作（`scripts/idea_pool.py`）
- **手动或 AI 写入**：`python scripts/idea_pool.py add --workspace <analysis目录> --title <标题> --hypothesis <假设> --source-type user|ai|literature|hardware|perf_bottleneck --category compute|memory|communication|parallel|algorithm|compiler|hardware_feature`
- **本地文档提取**：`python scripts/idea_pool.py extract-doc --workspace <analysis目录> --doc <文档.md|.txt|.pdf>`（自动保留章节与行号引用；PDF 缺少解析库时如实写入 `gaps`）。
- **相似思路检测与合并**：`python scripts/idea_pool.py dedup --workspace <analysis目录>` 与 `merge --keep <ID1> --merge <ID2>`（保留双方全部来源与证据）。
- **状态与用户决策流转**：`python scripts/idea_pool.py update --workspace <analysis目录> --id <IDEA-ID> --status to_research|to_verify|in_experiment|validated|failed|deferred --decision pending|accepted|rejected|deferred|reopened`。
- **AI 读取与历史检索**：下一轮优化前运行 `python scripts/idea_pool.py query --workspace <analysis目录> [--version <ver-id>] [--status to_verify]` 读取既有思路与历史失败教训，避免重复试错。

## 联动与反馈
- 与 `sci-hardware`、`sci-performance` 联动接收硬件特性与瓶颈线索；与 `sci-optimization`、`sci-experiment-log` 联动回填真实加速比、正确性与失败原因；与 `sci-version-management` 联动保存 `ideas.snapshot.json`。
