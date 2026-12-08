---
name: idea-pool
description: 管理多来源优化思路池（用户、AI、文献、硬件特性、性能瓶颈），支持文档抽取、相似度查重合并与实验结果自动回流。
---

# 优化思路池（Optimization Idea Pool）

先读[数据契约](references/data-contract.md)。负责维护 `analysis/06_optimization/` 下的优化思路清单与 `analysis.json` 中的 `optimization_ideas[]`。

## 工作流程

1. **多来源录入**：通过 `scripts/idea_pool.py add` 或工作台「优化思路池」页面表单录入思路，区分来源类型（`user`、`ai`、`literature`、`official_doc`、`local_doc`、`hardware`、`perf_bottleneck`、`experiment`）。所有未验证预期收益自动标注为“待验证假设”。
2. **文档与文献自动抽取**：运行 `scripts/idea_pool.py extract --doc <文档>` 或在 `web_research.py fetch --extract-ideas` 时自动提取候选优化思路并绑定溯源证据。
3. **相似度查重与合并**：运行 `scripts/idea_pool.py dedup` 与 `merge` 清理重复思路，保留全部原始来源引用。
4. **实验结果回流**：受控优化实验完成后由 `experiment_runner.py` 自动将实测加速比、正确性与失败原因回写对应思路，支持按状态、类别与适用版本检索。

## 交付

交付可追踪来源、去重合并且与实验实测闭环联动的 `optimization_ideas[]` 与工作台思路池视图。
