# DrivAer 的物理过程怎样落到源码

[第二阶段物理报告](../02_physical_process/report.md) · [沿车身查看四个物理区域](../02_physical_process/interactive.html) · [从入口阅读实际执行流程](execution_flow.md)

第二阶段区分了空气域里的**网格体单元**、相邻单元的**共用面**和汇总风阻的**车身边界小面**。进入源码后，这三者分别对应体场、面通量场和边界面上的受力。车头、车身、后窗和尾流是这些场在不同位置呈现的现象。理解它们要追同一组速度、压力和湍流方程，再看各处的几何、边界和观测量。

**分析基准。** 赛题仓库提交 `95f0c8fd74bc477eb9910338ad26d96adb0b763f` 下的 `S3/Tasks/openfoam/simpleFoam-submission/`。核心求解文件和仓库里的矩阵文件与 2026-11-12 对照运行归档的 SHA-256 匹配。归档运行使用 OpenFOAM v2606，其构建来自当时的 SGS 实验对照模式。代码定位以固定提交为准，执行证据以该次对照日志为准。〔1、2〕

## 先认清数据在哪

| 物理或计算单元 | 对应的场和变量 | 读取或产生的位置 |
| --- | --- | --- |
| 一个空气网格体单元 | `U` 为单元中心的平均速度向量，单位 m/s。`p` 为单元中心的运动学压力标量，单位 m²/s² | `createFields.H` 读取两份体场。动量预测与压力校正更新它们。读取压力差的 Pa 值时，恒密度下用 $\Delta P=\rho\,\Delta p$。〔1〕 |
| 一个公共网格面 | `phi` 为该面的有向体积通量，单位 m³/s。用面速度在面法向上的分量乘以面积理解 | 初始化由 `createPhi.H` 入口负责。每轮 `pEqn.H` 在最后一次压力校正时写回 `phi`。两个相邻单元各按自己的外法向计入该公共面，符号相反。〔1、3〕 |
| 一个空气网格体单元中的湍流状态 | `k` 是单位质量的湍动能，单位 m²/s²。`omega` 是比耗散率，单位 s⁻¹。`nut` 是模型估计的湍流运动黏度，单位 m²/s | `createFields.H` 通过运行时选择创建湍流模型。所选 SST 模型在 `turbulence->correct()` 中更新这些量。〔1、2、4〕 |
| 一个车身边界小面 | 边界上的压力、剪切和面积向量 | `forceCoeffsAll` 选定车身边界面组，由库计算压力及黏性贡献，再沿设定的方向投影并归一化。〔5〕 |

对照日志显示，启用的全域速度阻尼选项选择了 **21,303,139 个单元**。这是日志中可以直接对应到「控制体」的计数。一个单元由多个面围成，边界面数与这个体单元数是不同的统计量。〔2〕

## 顺着第二阶段的四个区域找代码

[![DrivAer 白色三厢车绕流总览，标出车头分流、贴壁绕流、后窗分离和车后尾流。](../02_physical_process/overview.png)](../02_physical_process/interactive.html)

*沿图上的空气流向，在下表找到对应的场和源码。点击图可回到第二阶段的区域说明。*

| 第二阶段区域 | 从什么量看出变化 | 主要对应的代码与配置 |
| --- | --- | --- |
| `nose-stagnation` 车头减速与分流 | 迎风附近 `U` 变慢并转向，表面压力相对来流升高 | 来流和车身几何约束流动。`UEqn.H` 形成动量关系，`pEqn.H` 用压力和面通量使各单元满足连续性。`calc_cp` 将压力变成便于观察的压力系数。〔1、3、5〕 |
| `surface-flow` 贴壁绕流与边界层 | 靠壁速度梯度及车身壁面剪切 | `UEqn.H` 的 `turbulence->divDevReff(U)` 将黏性和模型化的湍流应力计入动量方程。`simpleFoam.C` 随后调用 SST 更新，`wallShearStress` 则在选定壁面上提供诊断量。〔1、4、5〕 |
| `rear-separation` 后窗分离与再贴附 | 后窗上方的近壁速度方向、相邻切面和沿壁剪切方向 | 使用相同的动量、压力通量和 SST 更新。结合归档日志中的 `NotchbackWindowrear` 等边界组定位后窗，再从场数据上识别流动离壁或回流。源码中这段车身现象由全域方程和局部边界共同形成。〔1、2、4、5〕 |
| `wake` 车后尾流与风阻 | 尾流切面上的沿来流速度分量，以及车尾表面压力和受力 | `U` 的下游切面可用于计算速度亏损和识别回流。`forceCoeffsAll` 对选定车身边界的压力与黏性力汇总，形成 `Cd` 等系数。整车系数可以和局部流动一起读，要归因到某片表面还需按该面组统计受力。〔1、5〕 |

## 三个代码落点

### 动量方程让几何绕流和近壁效应进入同一套计算

[`UEqn.H` 第 3–23 行](../../example/openfoam/simpleFoam-submission/UEqn.H#L3-L23) 接收当前的 `U`、`phi` 和湍流模型状态，第一轮的输入来自初始化。`fvm::div(phi, U)` 对应各面随气流携带的动量，`divDevReff(U)` 对应应力项的离散贡献，`-fvc::grad(p)` 提供已知压力梯度的作用。代码先建立并处理 `UEqn`，在动量预测开启时解出本轮的速度预测。下一步还要用压力和通量校正它。〔1、3〕

### 压力校正把「每个体单元进出平衡」落到面通量

[`pEqn.H` 第 2–49 行](../../example/openfoam/simpleFoam-submission/pEqn.H#L2-L49) 从动量方程得到 `rAU` 和 `HbyA`。前者是 `UEqn.A()` 的倒数，后者从动量方程其余贡献得到速度形式的预测量。`phiHbyA` 是经边界等条件处理的预测面通量。这个算例开启一致性选项，代码进一步构造 `rAtU` 并调整预测量。〔1、2、3〕

下列几行来自该文件，注释说明它们各自对应的物理关系。具体控制分支见执行流程。〔1〕

```cpp
fvm::laplacian(rAtU(), p) == fvc::div(phiHbyA)
// 压力方程的右侧来自预测面通量在各单元上的散度。

phi = phiHbyA - pEqn.flux();
// 用压力方程给出的面通量修正，更新本轮单元间的交换量。

U = HbyA - rAtU()*fvc::grad(p);
// 用更新后的压力梯度重建单元中心速度。
```

从第二阶段的控制体示意图看，`fvc::div(phiHbyA)` 对应「各面的有符号流量之和，再除以单元体积」。校正的目标是使这个净流量与不可压缩条件相容。后窗分离时的局部逆向流动来自求得的速度方向，与全域质量守恒条件可以同时成立。〔1、3〕

### 湍流闭合和受力汇总把场变成可以判断的结果

[`simpleFoam.C` 第 110–121 行](../../example/openfoam/simpleFoam-submission/simpleFoam.C#L110-L121) 显示，更新速度、压力与通量后，主程序调用 `turbulence->correct()`。日志确认运行时选中 `kOmegaSST`，并按 `omega → k` 的顺序执行两条输运方程的求解记录。模型再更新 `nut`，供后续动量方程计算有效应力。这个反馈作用于全场，既影响贴壁剪切，也影响分离和尾流的平均结构。〔1、2、4〕

车身受力由配置中的函数对象处理。`calc_cp` 读取压力并按来流与参考压力归一化，`wallShearStress` 对选定壁面计算剪切，`forceCoeffsAll` 通过 `forcesWallPatches` 选中受力面，按 `dragDir=(1 0 0)`、来流速度和参考面积形成阻力系数。归档日志确认这些对象初始化并列出后窗、车顶和行李厢等受力面组。各区的具体分离位置、压力分布和阻力份额仍需对应运行的场数据或分区受力积分。〔2、5〕

## 源码与证据

- 〔1〕固定提交的求解器主体和字段创建。[源码目录](../../example/openfoam/simpleFoam-submission) · [字段定义与压力参考](../../example/openfoam/simpleFoam-submission/createFields.H#L1-L46)
- 〔2〕2026-11-12 对照记录。[源码校验和摘录](../../example/openfoam/reference/README.md#源码一致性) · [求解日志摘录](../../example/openfoam/reference/README.md#归档对照运行)
- 〔3〕离散动量方程与压力、面通量的关系。[OpenFOAM 压力与速度耦合说明](https://doc.openfoam.com/2606/tools/processing/solvers/pressure-velocity/)
- 〔4〕SST 模型的湍流方程与湍流黏度更新。[OpenFOAM v2606 kOmegaSSTBase 接口](https://api.openfoam.com/2606/classFoam_1_1kOmegaSSTBase.html)
- 〔5〕本算例的观测配置与上游库的力汇总定义。[压力系数](../../example/openfoam/reference/system/calc_cp) · [壁面剪切](../../example/openfoam/reference/system/wallShearStress) · [力系数](../../example/openfoam/reference/system/forceCoeffsAll) · [OpenFOAM forces 接口](https://api.openfoam.com/2606/classFoam_1_1functionObjects_1_1forces.html)
