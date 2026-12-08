# DrivAer 证据约束型优化候选方案与验证计划

[性能剖析](../05_performance/performance_analysis.md) · [数据流分析](../04_data_parallelism/physical_dataflow.md) · [统一工作台](../workbench.html)

> **前置声明**：由于当前尚未获得目标 576 核集群上的实测热点占比与硬件计数器数据，以下所有候选方案均严格标注为**待验证假设（`ai_hypothesis` / `to_verify`）**。进入代码修改前，应先按模块 05 完成最小诊断以排定优先级，并在受控优化目录通过 `scripts/experiment_runner.py` 执行构建、正确性校验与纯净基准对比。

## 候选方案 1：优化 `lduMatrix::Amul` / `Tmul` 稀疏矩阵向量乘访存模式与循环结构

- **实施位置**：阶段 `spmv-ldu`，[`matrices/lduMatrix/lduMatrix/lduMatrixATmul.C:37-216`](../../example/openfoam/simpleFoam-submission/matrices/lduMatrix/lduMatrix/lduMatrixATmul.C#L37-L216)。
- **改变的工作**：核查运行时实际走的是单元聚集分支（`hasLowerCSR()`，第 76–120 行）还是面分散写加分支（第 122–137 行）；针对目标 CPU 架构（如鲲鹏 SVE / x86 AVX-512）评估 CSR 聚集路径、循环展开、软件预取及避免间接写冲突，同时保留 `initMatrixInterfaces`/`updateMatrixInterfaces` 的非阻塞通信重叠。
- **前提与预期收益（假设）**：仅当 `perf report` 证实 `Amul`/`Tmul` 占总时间显著比例且 `likwid`/PMU 显示访存带宽或缓存缺失受限时成立；**预期收益：待实测验证（假设）**。
- **风险与停止条件**：不得改变浮点累加顺序导致残差或 `Cd` 超出赛题容差；若目标平台测试显示 GAMG 耗时主要在 MPI 同步而非本地 SpMV，应停止该方向并转向通信/负载优化。

## 候选方案 2：核查并优化 576 进程下 GAMG 压力求解与多 Rank 负载不均衡

- **实施位置**：阶段 `pressure-flux`，[`pEqn.H:24-39`](../../example/openfoam/simpleFoam-submission/pEqn.H#L24-L39) 与 [`reference/system/fvSolution:19-27`](../../example/openfoam/reference/system/fvSolution#L19-L27)（`GAMG` + `symGaussSeidel`，第 1 步内部迭代 45 次）。
- **改变的工作**：先用 `OT4SC_PROBE_INIT_MPI` + `mpiP` 区分“各 Rank 到达归约前的计算负载不均”与“粗网格全局归约通信开销”。前者对应优化分区权重/处理器边界面数，后者对应评估 GAMG 粗化策略与光滑子（在赛题允许配置范围内）。
- **前提与预期收益（假设）**：依赖 576 Rank 实测 `imbalance_ratio` 与 `MPI%`；**预期收益：待实测验证（假设）**。
- **风险与停止条件**：修改求解器参数或预条件器会改变收敛轨迹，必须用赛题全部正确性判据（200 步完成、残差阈值、力系数一致性）逐项核验；若修改参数不在赛题允许范围内则直接放弃。

## 候选方案 3：动量与压力校正中的临时体场复用与缓存局部性核查

- **实施位置**：[`UEqn.H:5-23`](../../example/openfoam/simpleFoam-submission/UEqn.H#L5-L23)、[`pEqn.H:2-49`](../../example/openfoam/simpleFoam-submission/pEqn.H#L2-L49) 与 `fvSolution:65-68`（已启用 `cache { grad(U); }`）。
- **改变的工作**：评估 `rAU`、`rAtU`、`HbyA`、`phiHbyA` 在 2130 万单元规模下的瞬态 HBM 内存占用与分配开销，排查可复用缓冲或算子融合空间（如 `pEqn.H:12-16` SIMPLEC 修正项）。
- **前提与预期收益（假设）**：依赖二档硬件带宽及内存分配剖面证据；**预期收益：待实测验证（假设）**。
- **风险与停止条件**：保持与 `consistent yes` 的数学等价性，所有实验必须经 `experiment_runner.py run` 的纯净基准 3 次重复运行与 `decide` 闸门确认。
