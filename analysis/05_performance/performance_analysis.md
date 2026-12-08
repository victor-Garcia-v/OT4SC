# DrivAer 性能剖析与热点诊断方案（待目标机实测补全）

[纯净基线](baseline.md) · [优化建议](../06_optimization/optimization_recommendations.md) · [统一工作台](../workbench.html)

## 1. 三档 Profiling 采集规划（对应 `scripts/ingest_perf.py`）

| 档位 | 目标问题 | 推荐采集工具 | 入库命令与流量口径 | 当前状态 |
| --- | --- | --- | --- | --- |
| **一档：计算 vs 通信/搬运** | 拆分 `UEqn`/`pEqn(GAMG)`/`turbulence` 阶段耗时、576 Rank 负载均衡与 MPI 通信占比 | `ot4sc_stage_probe.h` (`OT4SC_PROBE_INIT_MPI`) + `mpiP` | `stage_instrument.py ingest` + `ingest_perf.py --format mpip --tier tier1`（通信字节绑定 `instrumented_bytes`） | `not_probed` |
| **二档：缓存与硬件带宽** | 检验 `lduMatrixATmul.C` 稀疏访存的 IPC、L1/LLC 命中率与 HBM/DRAM 实测流量 | Linux `perf stat` / `likwid-perfctr -g MEM_DP` | `ingest_perf.py --format likwid --tier tier2 --bind-data-object data-lduMatrixATmul-ApsiPtr`（硬件流量绑定 `measured_traffic_bytes`） | `not_probed` |
| **三档：函数级全量热点** | 确认 `Amul`/`Tmul`/`symGaussSeidelSmoother`/GAMG 粗化与 MPI 函数各自采样占比 | `perf record` → `perf report --stdio --no-children` | `ingest_perf.py --format perf-report --tier tier3` | `not_probed` |

## 2. Roofline 建模前提

在完成目标节点硬件微基准（`hardware_manager.py ingest-benchmark`）以及上述二档硬件 FLOP 与 `dram_bytes` 采集后，执行：

```sh
python scripts/perf_model.py --workspace analysis --run-id run-drivaer-prof-576 --precision FP64 --memory-level HBM --push-to-ideas
```

在缺少上述任一实测输入前，工作台「性能分析」页严格显示 **`Roofline 实测性能点：数据不足，不生成`**，不绘制虚构性能点。
