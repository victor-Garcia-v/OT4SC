# DrivAer 的物理数据流与三口径流量边界

[第三阶段代码映射](../03_code_analysis/physical_mapping.md) · [执行流程](../03_code_analysis/execution_flow.md) · [并行执行层次](execution_hierarchy.md) · [统一工作台](../workbench.html)

第三阶段已将 DrivAer 的 `simpleFoam` 外层循环固定到 `UEqn.H`、`pEqn.H`、`turbulence->correct()` 与线性代数算子 `lduMatrixATmul.C`。本报告顺着这些阶段 ID，核对 21,303,139 单元网格上关键场对象的数据布局、读写依赖、通信边界与三口径流量状态。

## 1. 关键物理场与稀疏矩阵数据对象

| 数据对象 | 对应物理/数学量 | 内存布局与索引 | 所有者与更新阶段 | 理论字节量 | 插桩访问量 | 硬件实测流量 |
| --- | --- | --- | --- | --- | --- | --- |
| `U` (`volVectorField`) | 单元中心平均速度向量 (m/s) | 连续 1D 向量数组（3×FP64/cell），按单元号 `cell` 索引 | `createFields.H` 创建；`UEqn.H` 预测、`pEqn.H:47` 校正 | 公式下界 ≈ 511 MB/全场副本（21.3M×24 B） | `null`（未探测） | `null`（未探测） |
| `p` (`volScalarField`) | 单元中心运动学压力 (m²/s²) | 连续 1D 标量数组（1×FP64/cell），按 `cell` 索引 | `createFields.H` 创建；`pEqn.H:33` GAMG 求解、`pEqn.H:44` 松弛 | 公式下界 ≈ 170 MB/全场副本（21.3M×8 B） | `null`（未探测） | `null`（未探测） |
| `phi` (`surfaceScalarField`) | 公共网格面有向体积通量 (m³/s) | 按内部面/边界面分段连续存储，按 `face` 索引 | `createPhi.H` 初始化；`pEqn.H:37` 回写 | 取决于内部面数（待查证） | `null`（未探测） | `null`（未探测） |
| `rAU` / `HbyA` / `rAtU` / `phiHbyA` | SIMPLEC 动量矩阵对角倒数与预测通量 | 迭代步内临时体场与面场，`pEqn.H:18` 释放 `tUEqn` | 每轮 `pEqn.H:2-16` 构造并消费 | 瞬态工作集多场并存 | `null`（未探测） | `null`（未探测） |
| `lduMatrix` (`diag`/`upper`/`lower`/`uPtr`/`lPtr`) | 离散线性方程组稀疏系数与邻接表 | OpenFOAM LDU 格式（可选 `lowerCSR` 单元压缩行） | `lduMatrixATmul.C:46-137` 在 `Amul`/`Tmul`/`residual` 中读取 | 取决于网格面数与 GAMG 迭代数 | `null`（未探测） | `null`（未探测） |
| `k` / `omega` / `nut` | `kOmegaSST` 湍流场与湍流黏度 | 单元中心标量体场 | `turbulence->correct()` 依次求解 `omega → k` 并更新 `nut` | 公式下界 ≈ 511 MB（三标量场合计） | `null`（未探测） | `null`（未探测） |

> **口径说明**：上表严格遵循三口径分离原则——仅写出基于归档 21,303,139 单元数推导的静态场体积参考，**未实测的插桩访问量与硬件 DRAM 计数器流量全部保持 `null`（未探测）**，不冒充实测数据。

## 2. 沿计算阶段的数据依赖与通信边界

| 阶段 ID | 本地持有与读写字段 | 依赖的其他实体 | 协作时机与源码/日志证据 |
| --- | --- | --- | --- |
| `momentum` (`UEqn.H`) | 读 `phi`、`p`、`U`、`nut`；组装并求解 `UEqn` 更新 `U` | 跨分区相邻 MPI Rank（处理器边界面 halo）与线性求解器全局归约 | [`UEqn.H:5-23`](../../example/openfoam/simpleFoam-submission/UEqn.H#L5-L23)；`fvSolution:34-41` 配置 `smoothSolver` + `symGaussSeidel` |
| `pressure-flux` (`pEqn.H`) | 读 `UEqn.A()`/`H()`/`H1()`；构造 `rAU`、`rAtU`、`HbyA`、`phiHbyA`；GAMG 求解 `p` 并更新 `phi` 与 `U` | 跨分区相邻 Rank 的多网格各层 halo 交换 + GAMG/残差收敛全局 `MPI_Allreduce` | [`pEqn.H:2-49`](../../example/openfoam/simpleFoam-submission/pEqn.H#L2-L49)；`fvSolution:19-27` 配置 `GAMG`（`nPostSweeps 2`）；归档日志第 1 步 `p` 迭代 45 次 |
| `spmv-ldu` (`lduMatrixATmul.C`) | 读 `diagPtr`、`upperPtr`/`lowerPtr`、`uPtr`/`lPtr`、`psiPtr`；写 `ApsiPtr` | 相邻分区的 `interfaces`（`lduInterfaceFieldPtrsList`） | [`lduMatrixATmul.C:61-149`](../../example/openfoam/simpleFoam-submission/matrices/lduMatrix/lduMatrix/lduMatrixATmul.C#L61-L149)：先 `initMatrixInterfaces` 发起非阻塞通信，中间执行内部单元/面 SpMV，最后 `updateMatrixInterfaces(startRequest)` 汇总边界贡献 |
| `turbulence` (`simpleFoam.C`) | 读最新 `U`、`phi`；按 `omega → k` 求解并写回 `nut` | 跨分区 halo 交换 + 线性求解器全局归约 | [`simpleFoam.C:116-117`](../../example/openfoam/simpleFoam-submission/simpleFoam.C#L116-L117)；归档对照日志确认 `kOmegaSST` |

## 3. 留给模块 05 验证的性能线索

1. **间接访存与带宽压力**：[`lduMatrixATmul.C:132-136`](../../example/openfoam/simpleFoam-submission/matrices/lduMatrix/lduMatrix/lduMatrixATmul.C#L132-L136) 的面循环分支对 `ApsiPtr[uPtr[face]]` 和 `ApsiPtr[lPtr[face]]` 做非规则分散写加（scatter-add），而 `hasLowerCSR()` 分支（第 76–120 行）按单元聚集（gather）。具体哪条分支在目标机实际激活及其 HBM 带宽利用率，需在模块 05 通过硬件计数器与符号采样确认。
2. **多 Rank 边界通信 vs 全局归约**：576 进程下，每个分区平均约 3.7 万单元；需要用 `mpiP` 或多 Rank 阶段插桩区分“点对点 halo 等待”与“GAMG 粗网格全局归约等待”。
