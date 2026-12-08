# DrivAer 求解器从启动到输出的执行流程

[回到物理与代码映射](physical_mapping.md) · [第二阶段的控制方程与计算单元](../02_physical_process/report.md)

这里追踪的是赛题中的 `simpleFoam -parallel`。分析以仓库提交 `95f0c8fd74bc477eb9910338ad26d96adb0b763f` 的入口与方程文件为基础，用 2026-11-12 的 `final/1-control` 归档核对实际行为。该运行是当时 SGS 实验的 `mode 0` 对照构建，额外编入了该实验的 `symGaussSeidelSmoother.C`。求解器入口、字段初始化、速度方程、压力方程和 `lduMatrixATmul.C` 这五份源码与前述提交及归档散列一致。〔1、2〕

![从赛题启动脚本和求解器初始化进入外层循环，循环体依次执行速度预测、压力和面通量校正、湍流更新、记录与输出，然后回到循环判断。达到终止条件后输出 End。](execution_overview.png)

*图 1　该次归档运行的主路径。循环中读取并更新的是所有计算单元及相关网格面上的场。车头、后窗和尾流在同一轮求解中一起受这些方程约束。*

## 1. 启动与初始化

| 阶段 ID | 入口与操作 | 该次运行的证据 |
| --- | --- | --- |
| `launch` 启动 | 历史实验的 `run_case` 选用 `bin-mode0/simpleFoam`，校验搜索路径后执行 `Allrun-solve`。后者读取 `nCores`，通过 `mpirun` 调用 `bind_hbm.sh simpleFoam -parallel`。基线的 `Make/files` 将 `simpleFoam.C` 和 `lduMatrixATmul.C` 编进求解目标。〔1、2、3〕 | 日志中 `Exec : simpleFoam -parallel` 与 `nProcs : 576` 匹配启动路径。它直接使用预分区模板，脚本中的重新分区、势流初始化和边界层初始化命令均为注释。 |
| `initialize` 读取算例和场 | `main()` 创建时间管理、网格和 SIMPLE 控制，再读入 `p`、`U`，初始化面通量 `phi`、输运模型、湍流模型与有限体积选项。〔1〕 | 日志从 `Create mesh for time = 0` 开始，随后读取 `p`、`U`，报告读取或计算 `phi`，选中牛顿流体和 `kOmegaSST`。 |
| `loop-control` 决定是否执行下一轮 | `while (simple.loop())` 控制外层迭代。归档 `controlDict` 使用 `latestTime` 和 `stopAt endTime`，结束值为 200。`fvSchemes` 将时间离散设为 `steadyState`。〔1、3〕 | 这次从 0 的初始场开始，日志报告未设置外层收敛提前退出条件，实际完成 `Time = 1` 到 `200`。这里的 `Time` 用作稳态迭代的编号。 |

主循环还会调用 `mesh.controlledUpdate()`，并在网格变化时更新 MRF 对象。历史模板标注使用静态网格，日志明确记录 `No MRF models present`。启动源码中还有 `postProcess.H` 的入口钩子，本次记录的启动参数为 `-parallel`。这些配置与源码条件限定了本次图中绘出的主路径。〔1、2、3〕

## 2. 一轮迭代实际做了什么

[`simpleFoam.C` 第 98–126 行](../../example/openfoam/simpleFoam-submission/simpleFoam.C#L98-L126) 是阅读入口。速度与压力两段在循环中通过头文件展开，顺序是动量方程、压力和面通量修正、湍流状态更新，最后交给时间管理记录和写出。〔1〕

### 动量预测 `momentum`

在 [`UEqn.H` 第 3–23 行](../../example/openfoam/simpleFoam-submission/UEqn.H#L3-L23)，上一轮的流动和湍流状态提供本轮的输入，第一轮使用读入的初始场。代码组装有限体积动量方程 `UEqn`，处理松弛和 `fvOptions` 约束。在 `simple.momentumPredictor()` 为真时，以已有的 `-grad(p)` 为压力梯度作用解一次速度预测。归档的每一轮都记录了 `smoothSolver` 对 `Ux`、`Uy`、`Uz` 的求解。〔1、2〕

这份算例配置中的 `velocityDampingConstraint` 也作用在这一阶段。日志中第一轮在速度求解前报告了 14 个单元触发阻尼，配置阈值为 300 m/s。它通过动量方程的选项机制处理局部过高速度。〔2、3、4〕

### 压力与通量校正 `pressure-flux`

[`pEqn.H` 第 2–49 行](../../example/openfoam/simpleFoam-submission/pEqn.H#L2-L49) 把速度预测与质量守恒接在一起。这里有三次值得跟踪的变量变化。〔1、5〕

1. **从动量矩阵得到预测量。** `rAU` 是 `UEqn.A()` 的倒数。代码创建 `HbyA` 与 `phiHbyA`，分别作为速度形式的预测量和面通量预测。归档 `fvSolution` 设 `consistent yes`，进入 SIMPLEC 一致性分支。这个分支用 `UEqn.H1()` 构造 `rAtU`，同时调整两项预测量。〔1、3、5〕
2. **解压力方程并写回面通量。** 将预测通量的散度放到压力方程右侧，用 `GAMG` 解 `p`。`nNonOrthogonalCorrectors 0` 表示零轮额外的非正交校正，因此这次每个外层步有一条压力求解记录。最后一次校正将 `phiHbyA - pEqn.flux()` 写回 `phi`，然后报告连续性误差。〔1、2、3〕
3. **校正单元中心速度。** 源码调用 `p.relax()` 后，用 `U = HbyA - rAtU()*fvc::grad(p)` 更新 `U`，再修正速度边界条件并应用相关选项。此阶段交出的 `U`、`p` 和 `phi` 是相互关联的更新结果。〔1〕

### 湍流更新及反馈 `turbulence`

主程序在速度与压力校正之后调用 `laminarTransport.correct()` 和 `turbulence->correct()`。运行时已选定 SST 模型，归档每轮的求解记录也显示 `omega` 在前、`k` 在后。库模型还更新 `nut`，下一轮动量方程的有效应力由更新后的湍流状态参与计算。〔1、2、6〕

### 输出及终止 `outputs`、`exit`

循环尾部调用 `runTime.write()` 并打印本轮时间记录，随后回到 `simple.loop()`。完整场写出和函数对象输出分别由时间控制和各自的字典设定调度。归档 `controlDict` 的全场间隔是 100000 步，常规全场写出计划落在本次 200 步之外。`forceCoeffsAll` 和 `solverInfo` 则配置为每步写出。示例压力探针 `probes_600` 也配置为每步写出，`calc_cp` 与 `wallShearStress` 的写出选项为 `writeTime`。这些配置说明输出计划，留存样本确认对象初始化与终端日志，本轮没有逐个核对原始后处理文件。〔1、2、3、7〕

循环条件不再成立后，主程序打印 `End` 并返回 0。归档验证记录检查了 1–200 步完整、正常结束和残差阈值。此处的外层完成条件和每条线性方程求解的精度，是两个尺度上的检查。〔1、2〕

## 3. 怎样读懂一行求解日志

逐轮核对归档日志的 200 个 `Time` 区段，名称和顺序全部一致。

| 每轮顺序 | 线性求解器 | 日志对应的阶段 |
| --- | --- | --- |
| `Ux → Uy → Uz` | `smoothSolver` | 动量预测中的三个速度分量 |
| `p` | `GAMG` | 压力求解，下一行阶段检查是连续性误差 |
| `omega → k` | `smoothSolver` | SST 的两个输运量更新 |

例如第 1 轮的压力记录含 `No Iterations 45`。这是那一次 GAMG 压力求解内部报告的迭代数，本次最外层仍只走了一轮，压力只打印了一条求解记录。关系可以读成 **一次外层步 → 一次压力求解 → 若干内层迭代**。内层迭代数也无法直接给出矩阵函数的调用次数。〔2、3〕

仓库内的 [`lduMatrixATmul.C` 第 37 行](../../example/openfoam/simpleFoam-submission/matrices/lduMatrix/lduMatrix/lduMatrixATmul.C#L37) 定义了矩阵向量乘 `Amul`。同文件还有 `Tmul`、`residual` 和 `H1`。这些是线性代数层的操作入口。构建文件说明它们被纳入了目标，求解日志能定位到应用层的求解阶段；函数的实际进入次数及耗时需要符号或采样层的运行证据。〔1、2〕

## 源码与运行证据

- 〔1〕固定提交的构建入口、主程序和核心方程。[Make/files](../../example/openfoam/simpleFoam-submission/Make/files) · [simpleFoam.C](../../example/openfoam/simpleFoam-submission/simpleFoam.C#L75)
- 〔2〕SGS 实验的对照模式、构建差异、启动路径、求解和校验信息。[归档对照运行摘录](../../example/openfoam/reference/README.md#归档对照运行) · [五份核心源码的散列](../../example/openfoam/reference/README.md#源码一致性)
- 〔3〕自测脚本及归档配置。[自测入口](https://github.com/ziyang22/KunPengHPCGame/blob/95f0c8fd74bc477eb9910338ad26d96adb0b763f/S3/Logs/baseline-20261109/scripts/selftest_of_3.sh#L52) · [历史启动路径摘录](../../example/openfoam/reference/README.md#归档对照运行) · [controlDict](../../example/openfoam/reference/system/controlDict) · [fvSolution](../../example/openfoam/reference/system/fvSolution) · [fvSchemes](../../example/openfoam/reference/system/fvSchemes) · [fvOptions](../../example/openfoam/reference/system/fvOptions)
- 〔4〕速度阻尼选项的接口。[OpenFOAM v2606 velocityDampingConstraint](https://api.openfoam.com/2606/classFoam_1_1fv_1_1velocityDampingConstraint.html)
- 〔5〕压力与速度耦合及 SIMPLEC 选项。[OpenFOAM 压力与速度耦合](https://doc.openfoam.com/2606/tools/processing/solvers/pressure-velocity/) · [v2606 快速入门](https://doc.openfoam.com/2606/quickstart/)
- 〔6〕SST 模型的输运方程求解与湍流黏度更新。[OpenFOAM v2606 kOmegaSSTBase](https://api.openfoam.com/2606/classFoam_1_1kOmegaSSTBase.html)
- 〔7〕函数对象时间控制与该算例的输出配置。[OpenFOAM v2606 timeControl](https://api.openfoam.com/2606/classFoam_1_1functionObjects_1_1timeControl.html) · [力系数](../../example/openfoam/reference/system/forceCoeffsAll) · [求解信息](../../example/openfoam/reference/system/solverInfo) · [探针示例](../../example/openfoam/reference/system/probes/probes_600)
