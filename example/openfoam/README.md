# OpenFOAM DrivAer 开发示例

这是 SciSim-Opt 的固定开发与回归目标，覆盖 DrivAer 21M 三厢车外部绕流的背景、物理过程和代码分析。

## 来源

`simpleFoam-submission/` 取自 KunPengHPCGame S3 的 OpenFOAM 赛题基线，固定到提交 `95f0c8fd74bc477eb9910338ad26d96adb0b763f`。该基线使用 OpenFOAM v2606，将 `simpleFoam` 应用和 `lduMatrixATmul.C` 接入赛题的构建入口。示例中的 29 份源码和构建文件按该提交原样收录。原作者与许可证声明保留在源码头部，GPL 文本见 [COPYING](COPYING)。[赛题源码（原仓库权限）](https://github.com/ziyang22/KunPengHPCGame/tree/95f0c8fd74bc477eb9910338ad26d96adb0b763f/S3/Tasks/openfoam/simpleFoam-submission)

## 用于开发和调试

- `simpleFoam-submission/` 提供分析入口、速度与压力方程和矩阵实现。从 [Make/files](simpleFoam-submission/Make/files) 和 [simpleFoam.C](simpleFoam-submission/simpleFoam.C) 开始。
- `reference/system/` 收录通过归档校验和核对的配置，包括 `controlDict` 引用的函数对象和探针。历史执行信息见[归档对照记录](reference/README.md)。
- 调用 SciSim-Opt 时，从仓库根目录把 `example/openfoam` 指定为目标。已有产物依次见[背景报告](../../analysis/01_background/report.md)、[物理过程](../../analysis/02_physical_process/report.md)和[执行流程](../../analysis/03_code_analysis/execution_flow.md)。

示例包提供求解器源码和参考配置。编译需要 OpenFOAM v2606 的构建环境，完整运行还需要合法取得赛题提供的 DrivAer 网格和初始场，以及对应的 MPI 运行环境。取得算例后，将它作为独立运行目录使用，按目标环境启用构建和运行入口。[赛题 OpenFOAM 指南（原仓库权限）](https://github.com/ziyang22/KunPengHPCGame/blob/95f0c8fd74bc477eb9910338ad26d96adb0b763f/S3/Docs/1_OpenFOAM%E7%BC%96%E8%AF%91%E4%B8%8E%E6%8F%90%E4%BA%A4%E6%8C%87%E5%8D%97.md)
