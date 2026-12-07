---
name: sci-performance
description: 根据科学计算运行记录定位热点、分析计算/存储/通信约束并在证据充足时构建 Roofline。用于性能诊断与上界估计，不将缺失计数器数据伪装为实测值。
---

# 性能建模与诊断

先读 [数据契约](references/data-contract.md)；平台工具选择读 [适配器约定](references/adapter-protocol.md)；按三档开展探测时读 [性能测试工具分级指南](references/perf-profiling-guide.md)（一档计算与搬运时间、二档软硬件事件与缓存命中、三档全量探测）。维护 metrics、measurement evidence、claims 和 gaps。

## 分析顺序

- **强制双轨分离（Clean Benchmark Track vs Profiling Track）**：首次运行必须在无插桩状态下建立纯净基线（`run_track: "clean_benchmark"`），再单独运行剖析采样轨（`run_track: "profiling"`）；剖析轨测得的耗时**严禁**直接充当纯净基准时间用于优化收益对比。
- 先核对运行是否可比，再检查端到端、阶段耗时及运行波动。区分计算、通信、同步和 I/O，确认主要耗时后再深入计数器。
- 对指标保留 run、region、单位、工具/方法和 scope。区分 inclusive/exclusive、单核/节点/作业、精度、计时区间；数据不可混算。
- 检查采样丢失、计数器支持、复用、频率变化、绑定、NUMA、缓存状态和 profiler 扰动中与当前结论相关的因素，不机械列出无关项。
- 把“硬件上界”“实现可达性能”和“当前测量”分开。诊断结论说明支持证据与可能替代解释。

## Roofline

对同一范围：I = FLOP/Byte，P = FLOP/time，P_bound = min(P_peak, B × I)。明确 FLOP 中 FMA 的计数约定、浮点精度、频率和并行规模；B 与 Byte 必须属于同一内存层级。带宽优先使用目标机器测量并说明访问模式差异。

FLOP 可来自适用计数器或经过说明的静态估计；DRAM 流量不能以数组总大小替代。估计写 estimated 并保留假设/区间。没有可信输入时不画精确性能点，交付热点与缺失项即可。

MPI 需定义局部与全局汇总，异步 GPU 时间需正确同步。对同步和通信限制不以 Roofline 独自解释。

## 交付与脚本支撑

- 使用 `python scripts/ingest_perf.py --workspace <analysis目录> --run-id <run-id> --input <探测文件> --tier tier1|tier2|tier3 [--record-unprobed]` 将原始剖析归档至 `performance/<run-id>/` 并入库指标（未支持计数器严格记录 `null`）。
- 使用 `python scripts/perf_model.py --workspace <analysis目录> [--run-id <run-id>] [--push-to-ideas]` 计算阶段热点、诚实 Roofline（缺少实测算力/带宽/流量时严格标为 `insufficient_data`，不绘制虚构点）与证据化瓶颈诊断，并可将候选优化方向写入思路池。
- 性能分析只生成诊断与候选思路，不自行修改源码或启动大规模实验。
