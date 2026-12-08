# DrivAer 576 进程并行执行层次与协作边界

[物理数据流](physical_dataflow.md) · [第三阶段执行流程](../03_code_analysis/execution_flow.md) · [统一工作台](../workbench.html)

## 1. 已确认的并行执行配置与证据边界

| 配置项 | 已确认事实 | 证据来源 | 待确认/未探测项 |
| --- | --- | --- | --- |
| 并行范式 | 纯分布式内存 MPI 区域分解（`simpleFoam -parallel`） | [归档对照运行](../../example/openfoam/reference/README.md#归档对照运行) | 是否启用混合 OpenMP 线程（源码中未见 `#pragma omp`） |
| 进程规模 | `nProcs : 576`（预分区算例模板，跳过重分区） | 归档 `solver.log` 与 `Allrun-solve` 摘录 | 节点数与每节点核数拓扑映射（待目标机核对） |
| 内存绑定 | 启动脚本经 `mpirun` 调用 `bind_hbm.sh simpleFoam -parallel` | 归档 `launcher.log` 摘录 | `bind_hbm.sh` 具体 NUMA/HBM 策略（原仓库受限未收录该脚本） |
| 单元分布 | 全域总计 21,303,139 单元，均摊约 36,985 单元/Rank | 归档 `solver.log` | 各 Rank 实际单元数、处理器边界面数与最大/平均负载不均衡度（未探测） |

## 2. 从执行实体追踪任务层次

```text
MPI Job (576 Ranks, mpirun + bind_hbm.sh simpleFoam -parallel)
 └── MPI Rank r ∈ [0, 575]（各自持有约 1/576 预分区子网格）
      ├── Outer SIMPLE Loop (Time = 1 .. 200, while (simple.loop()))
      │    ├── momentum (UEqn.H)        : 组装局部矩阵 -> smoothSolver(Ux, Uy, Uz) [halo + 全局残差归约]
      │    ├── pressure-flux (pEqn.H)   : 构造 HbyA/phiHbyA -> GAMG(p) [多层 halo + 粗网格全局归约] -> 校正 phi, U
      │    ├── turbulence               : smoothSolver(omega -> k) -> 更新 nut [halo + 全局归约]
      │    └── outputs (runTime.write)  : 每步汇总 forceCoeffsAll / solverInfo / probes_600
      └── 核心线性算子 (lduMatrixATmul.C::Amul / Tmul)
           ├── initMatrixInterfaces()   : 发起非阻塞邻居 MPI halo 发送/接收
           ├── 本地内部单元/面 SpMV 循环 : 与通信重叠计算本地贡献
           └── updateMatrixInterfaces() : 等待并累加邻居界面贡献
```

## 3. 待补采的多 Rank 诊断入口

在具备 OpenFOAM v2606 与 576 核 MPI 的目标环境中，可使用本工具链的阶段插桩头文件（不改动原生基线，仅在 `versions/annotated/` 构建）：

```sh
# 1. 生成支持 MPI 按 Rank 独立写日志的轻量探针头文件（避免 576 进程写冲突）
python scripts/stage_instrument.py emit-c-header --output versions/annotated/ot4sc_stage_probe.h
# 在注解版中调用 OT4SC_PROBE_INIT_MPI("runs/drivaer-mpi/stage-events") 与 OT4SC_PROBE_RECORD(...)

# 2. 运行后汇总 576 份 rank*.jsonl，自动计算每阶段 min/avg/max、不均衡度与最慢 Rank
python scripts/stage_instrument.py ingest \
  --workspace analysis \
  --run-id run-drivaer-mpi-576 \
  --input runs/drivaer-mpi/ \
  --command "mpirun -np 576 bind_hbm.sh simpleFoam -parallel"
```
