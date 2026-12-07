---
name: sci-numerical-method
description: 解释科学计算模型的控制关系、离散方法、时间推进与求解迭代，并建立可核对的物理/算法流程。用于理解数值方法及其在当前配置中的含义。
---

# 数值方法与迭代过程

先读 [数据契约](references/data-contract.md)。输出 physical/algorithm 节点、依赖/顺序关系、claims、evidence 和 gaps。

## 分析重点

- 从方程、配置和关键代码共同确认模型、初边值条件、离散网格/基函数、变量布局及使用的求解策略。通用库支持某方法不代表当前运行选择了它。
- 依次解释连续关系如何形成离散算子或目标函数，求什么未知量，每步如何计算与更新。
- 明确物理时间步、非线性外循环、耦合修正、线性内迭代、优化迭代或随机采样层次。稳态或非物理任务允许不存在时间推进。
- 标记旧时间层、预测/修正值、收敛条件、容差、停止条件和适用的稳定性约束。不要把变量名相同当作状态相同。
- 流程可以有分支、嵌套循环和多对多代码实现；算法顺序图不冒充真实运行轨迹。
- 用一个小规模输入或人工可核对步骤检查解释与代码是否一致；缺少代码或参考结果时保留推断状态。

## 交付与脚本支撑

- 调用 `python scripts/analyze_code_and_dataflow.py record-numerical --workspace <analysis目录> --input <numerical.json>` 将控制方程、离散方法、求解器、迭代层次与稳定阶段 ID（`phys-*`/`algo-*`）持久化到 `analysis.json` (`numerical_model`) 及 `analysis/physical/physical.json`。
- 交付符号说明、主要离散关系、分层流程和证据索引。方程形式、符号和代码更新不一致时列出差异，不擅自“修正”用户程序。将关键稳定阶段 ID 交给 `sci-code-map` 与 `sci-dataflow` 继续关联。
