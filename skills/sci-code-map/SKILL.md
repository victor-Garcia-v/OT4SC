---
name: sci-code-map
description: 分析科学计算源码的入口、结构和关键引用，将物理或算法步骤映射到版本明确的代码位置。用于源码理解、静态调用结构和可视化跳转数据准备。
---

# 算法与源码映射

先读 [数据契约](references/data-contract.md)。需要选择解析工具时读 [适配器约定](references/adapter-protocol.md)。维护 sources、source evidence、code 节点、映射与 possible_call 关系。

## 实现原则

- 从实际构建目标和配置追踪入口，缩小到用户关心的关键路径。优先使用语言解析器、符号表或编译信息；文本搜索适合定位候选，不能证明完整调用图。
- 区分源代码存在的分支、构建时纳入的实现、运行时选择的模型。宏、模板、动态分发、回调和跨语言扩展无法消解时写 gap。
- 每个源码位置记录 POSIX 相对路径、1 基起止行、符号和完整文件 SHA-256。记录源码版本及工作区修改状态。
- 允许一个算法节点对应多个函数，一个函数实现多个算法节点。通用矩阵/求解器与具体科学方程应通过关系关联，避免一对一误配。
- 静态引用使用 possible_call；没有指定运行的事件证据，不能生成 observed_call 或实际执行次数。
- 图的粒度以可解释为准：入口、主要循环、算子/矩阵构建、求解、更新、输出。无需把所有库内部函数都展开。
- **可选源码注解阶段（`native` → `annotated`）**：在用户授权下，可基于原始 `native` 版本创建只添加高密度物理/数学语义注释的 `annotated` 版本（不改计算逻辑、不复述显而易见语法、第三方依赖不修改）；完成后必须通过 `git diff` 与正确性验证确认零逻辑变更，再基于该版本推进优化。

## 交付与脚本支撑

- 调用 `python scripts/analyze_code_and_dataflow.py scan-code --workspace <analysis目录> [--source-root <源码目录>]` 自动完成 Python AST 及 C/C++/CUDA/Fortran 函数、循环、并行区域（OpenMP/MPI/CUDA/SIMD）、文件 SHA-256 与静态 `possible_call` 扫描，并输出 `analysis/code/code-map.json`。
- 交付关键代码结构、物理↔代码双线多对多映射、源码定位和未消解分支。核对所有选中位置能在同一源码快照中打开，行范围和 hash 正确。后续源码变化时重新核对受影响映射。
