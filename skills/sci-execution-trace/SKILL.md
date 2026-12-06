---
name: sci-execution-trace
description: 在指定科学计算输入和环境下采集或分析实际执行阶段、事件、调用与计时。用于回答本次运行执行了什么，区分动态证据与静态可能路径。
---

# 实际执行记录

先读 [数据契约](references/data-contract.md)。选择工具时参考 [适配器约定](references/adapter-protocol.md) 与 [性能测试工具分级指南](references/perf-profiling-guide.md)。维护 runs、runtime/measurement evidence、stage 节点、observed_call 和 metrics。

## 采集与解释

- 先固定源码、输入、启动目录、命令、精度、线程/rank 与环境。复用已有运行记录时核对这些信息，缺失项如实记录。
- 根据问题选择显式阶段事件、计时器、调用跟踪或采样。采样能定位耗时热点，不能直接当作完整事件顺序或调用次数。
- 记录工具版本、时间基准、包含的区间、事件丢失、采样开销和插桩改动。必要时比较插桩前后的扰动。
- 显式区分嵌套计时的 inclusive/exclusive。GPU 记录异步操作与同步边界；MPI 保留 rank 与规约方法，不能简单相加代表端到端时间。
- 失败运行仍保存日志和已发生事件，状态标 failed。未采集到的步骤标未知，不能补全为确定轨迹。
- 对运行中观测的边记录 run_id，并通过 evidence_ids 关联该 run 的 runtime/measurement 证据。源码顺序推断不能替代该证据。

## 交付

交付指定 run 的阶段顺序、条件/分支、事件或采样覆盖范围、计时及未覆盖项。图中明确区分“本次观测”“静态可能”和“推断”。若没有运行条件，可提供采集方案但不能交付伪造的运行结果。
