# 世界三大超算竞赛（ASC / SCC / ISC）科学计算赛题特征与工具包使用指南

本指南总结 **ASC**（世界大学生超级计算机竞赛）、**SC SCC**（Supercomputing Student Cluster Competition）与 **ISC SCC**（ISC Student Cluster Competition）中科学计算赛题的共性技术特征与通用分析规范，聚焦程序理解、并行扩展、数值正确性与性能优化本身，不绑定特定现场赛硬件功耗规程。

---

## 一、三大竞赛科学计算赛题结构对比

| 维度 | ASC | SC SCC | ISC SCC |
|---|---|---|---|
| **基础基准** | HPL、HPCG 等 | HPL、HPL-MXP、MLPerf Inference 等 | HPL、HPCG 等 |
| **典型科学计算赛题** | 前沿 AI + 科学计算融合（如具身世界模型、引力波数值模拟、RNA m5C 测序）、现场神秘应用 / e-Prize | 真实领域应用（CFD、分子动力学、气候/地震模拟等）+ **神秘应用（Mystery App）** + **论文复现挑战（Reproducibility Challenge）** | 真实科研软件套件（OpenLB、SeisSol、Code_Saturne、OpenMX、Neko、Conquest、RegCM 等）+ **神秘应用** |
| **核心考察点** | 异构并行扩展、编译与数学库调优、热点重构与精度守恒 | 异构调优、快速排障、论文 Artifact 与结果复现 | 复杂科研软件构建、跨节点扩展与通信/访存瓶颈突破 |

---

## 二、科学计算赛题的四大共性特征

1. **多节点异构混合并行（MPI + OpenMP + GPU）**
   * 典型程序跨越多个节点、NUMA 域、CPU 核与 GPU 卡；性能瓶颈频繁出现在 **MPI 通信占比、负载均衡、H2D/D2H 数据搬运、NUMA 跨节点访存与绑核策略**。
   * 每次运行必须完整记录 `parallel_config`（节点数、MPI ranks、OpenMP 线程数、GPU 数与绑核方式），否则横向比较失去意义。
2. **严格的数值正确性与精度红线**
   * 赛题通常给定参考解、残差阈值、物理守恒量或哈希/统计误差范围；许多传统 PDE/量子化学/天体物理题明确**禁止擅自降精度（如 FP64 → FP32）或放宽收敛容差**。
   * 在 `PROBLEM_RULES.md` 中必须显式记录 `allow_source_modification`（是否允许改源码）与 `allow_mixed_precision`（是否允许混合精度）。
3. **领域多样且依赖栈复杂**
   * 涵盖 CFD（有限体积/格子玻尔兹曼/谱元）、地震波与地球物理（高阶 ADER-DG）、气候模式、DFT/量子化学、分子动力学、天体物理、生物信息学及 AI4Science。
   * 常见语言为 C/C++、Fortran 与 Python 混合，依赖 MPI、BLAS/LAPACK、FFTW、HDF5/NetCDF、CUDA/ROCm 等，构建期选项（编译器、向量化指令集、数学库）本身往往带来显著差异。
4. **两类特殊高时效任务**
   * **神秘应用（Mystery App）**：开赛现场公布，时间极紧。推荐执行**极速闭环**：`init_project` → `generate_problem_rules` → `versions/native/` 跑通基线（`run_and_record`）→ 一档（计算/搬运时间）快速定主矛盾 → 优先做编译选项/数学库/绑核/通信参数调优，再按规则做热点代码改造 → 每步复验正确性。
   * **论文复现挑战（SC Reproducibility Challenge）**：以对齐原论文 Artifact、软件版本、输入配置与核心图表结论为首要目标，所有版本偏差和复现障碍需如实写入 `claims` 与 `gaps`，产出可追溯复现报告。

---

## 三、在工具包中的落地规范

1. **接入赛题时**：在 `generate_problem_rules.py` 中传入 `--series ASC|SCC|ISC|custom` 与 `--task-type`，将赛题规则写入 `PROBLEM_RULES.md` 与 `analysis.json` 的 `project.competition_profile`。若具体赛制要求整机功耗限制，可按需显式启用可选参数 `--power-limit <W>`（默认不启用）。
2. **每次运行记录**：除时间与正确性外，记录 `runs[].parallel_config`（节点数、MPI ranks、OpenMP 线程、GPU 数、绑核）及三档 `perf` 探测产物；启用功耗约束时可按需补充 `runs[].power_measurement`。
3. **优化验收门槛**：只有同时满足 **① 数值正确性 `pass`**、**② 符合赛题修改与精度红线**、**③ 同口径实测指标可比提升且超波动**（以及在显式配置了 `power_limit_watts` 时满足功耗不超限）时，才允许在 `experiments[]` 中将结论标为 `improved`。
