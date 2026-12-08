# DrivAer 算例配置与历史运行摘录

`system/` 来自 KunPengHPCGame 的 2026-11-12 OpenFOAM 归档。收录文件与归档校验和逐一匹配。该目录用于核对说明和调试分析流程，完整运行所需的输入见[示例说明](../README.md)。

## 归档对照运行

下列信息摘自 `S3/Logs/openfoam-opt-20261112/evidence/final/1-control/` 的 `mode.json`、`launcher.log`、`solver.log` 和 `validation.json`。

| 核对项 | 留存证据摘要 |
| --- | --- |
| 环境与构建 | OpenFOAM v2606，SGS 实验对照 `mode 0`。该实验额外编入了 `symGaussSeidelSmoother.C`。 |
| 启动 | `run_case` 将相应构建放入程序搜索路径后调用 `Allrun-solve`。模板已预分区，脚本通过 `mpirun` 和绑定包装器启动 `simpleFoam -parallel`，日志记录 576 个进程。重新分区、势流和边界层初始化命令均为注释。 |
| 模型与网格 | 选用 `kOmegaSST`，日志为 `No MRF models present`。全域速度阻尼选项选择 21,303,139 个单元，第 1 步记录阻尼作用于 14 个单元，配置阈值为 300 m/s。 |
| 求解序列 | 200 个外层步均依次记录 `Ux → Uy → Uz → p → omega → k`，每步一条压力求解记录和连续性检查。第 1 步的压力求解报告 45 次内部迭代。 |
| 输出与结束 | 力系数、压力系数和壁面剪切对象初始化。力系数面组含三厢车后窗、车顶和行李厢。运行输出 `End`，归档校验为通过。该摘录用于核对执行行为。 |

## 源码一致性

归档 `source-before.sha256` 中五份核心文件的散列与仓库内基线文件匹配。

| 文件 | SHA-256 |
| --- | --- |
| `simpleFoam.C` | `8f04f0625e80ee1ba59d0bbabdddeaccd29a2fd278ec426c5cf31945d01f1398` |
| `createFields.H` | `3d85381eaa0030a4daa9d44e1f3f76233b8453bcd8c9fb8e0c56ad0718c96d48` |
| `UEqn.H` | `65c598a3b1761b8057dc7e55cd5da2ab3f45e8b43465eb0ef396e40fb3f75b9f` |
| `pEqn.H` | `5c4d209051724fa640b6d8f760425499722d20a395e9afdd29eb2089e9fc45b0` |
| `lduMatrixATmul.C` | `e2f1fb9de03bfbd7454ae5d98f1bdf91a105465d98aabfb10809ef13efbbfcae` |
