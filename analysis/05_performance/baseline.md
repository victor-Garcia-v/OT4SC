# DrivAer 纯净性能基线记录（诚实状态版）

[执行层次](../04_data_parallelism/execution_hierarchy.md) · [性能剖析](performance_analysis.md) · [统一工作台](../workbench.html)

## 1. 当前归档基线的可确认信息与未探测缺口

> **诚实声明**：当前本地示例包包含固定提交的 OpenFOAM 求解器源码、参考配置与归档运行摘录（[reference/README.md](../../example/openfoam/reference/README.md)），但**不含 2130 万单元网格文件与原始计时日志**，且当前验证环境并非目标 576 核 Linux/MPI 集群。因此所有尚未在目标平台实测的性能指标均严格标为 `not_probed` / `null`，绝不估造或补填时间数字。

| 基线核对项 | 当前记录状态 | 数值 / 内容 | 说明 |
| --- | --- | --- | --- |
| 源码版本 | `source_confirmed` | 提交 `95f0c8fd`（5 份核心源码 SHA-256 核对一致） | 固定于 `example/openfoam/simpleFoam-submission/` |
| 并行配置 | `source_confirmed` | `576` MPI Ranks（`mpirun` + `bind_hbm.sh`） | 来自 2026-11-12 归档对照摘录 |
| 外层迭代与正确性 | `source_confirmed` | 200 步完整结束（`End`），归档校验通过 | `Ux → Uy → Uz → p → omega → k` 序列完整 |
| 纯净基准壁钟时间 (`wall_time`) | `not_probed` | `null` | 需在目标机无插桩重复运行后由 `run_and_record.py` 写入 |
| 硬件实测算力 / HBM 带宽 | `not_probed` | `null` | 需在目标机实测 DGEMM / STREAM 后由 `hardware_manager.py` 写入 |
| Roofline 实测性能点 | `insufficient_data` | `null`（数据不足，不生成） | 缺少硬件实测上界与程序硬件 DRAM/FLOP 计数器 |

## 2. 目标平台补采纯净基线的标准命令

```sh
# 在目标 Linux/MPI 计算节点上（使用未插桩的原生基线二进制）：
python scripts/run_and_record.py \
  --workspace analysis \
  --run-id run-drivaer-base-576 \
  --version-role native \
  --run-track clean_benchmark \
  --repeats 3 \
  --cwd /path/to/drivaer-case \
  --check-cmd "/path/to/selftest_of_3.sh" \
  -- mpirun -np 576 bind_hbm.sh simpleFoam -parallel
```
