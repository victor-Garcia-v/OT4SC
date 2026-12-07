---
name: sci-dataflow
description: 梳理科学计算程序关键数组、场、矩阵或张量的来源、读写更新、时间层和所有权。用于解释算法阶段间数据流，或定位通信与存储关系。
---

# 关键数据流

先读 [数据契约](references/data-contract.md)。维护 data_objects、reads/writes/updates/communicates 关系、源码位置、证据与 gaps。

## 建模

- 按用户目标选择重要对象，优先求解未知量、通量/算子、矩阵系数、网格/索引、临时工作区。避免一次枚举整个仓库的所有变量。
- 每个对象记录科学意义、dtype、形状表达式、分配/释放、所有权、生产和消费阶段。未知字段明确写 unknown。
- 默认把关系方向写为“阶段/代码 → 数据对象”，relation 表示 reads/writes/updates；阶段之间的依赖另用 depends_on。
- 区分变量绑定、底层存储、别名、切片/视图和副本。原地更新、双缓冲、旧时间层与新时间层分别说明，必要时拆成多个逻辑对象。
- 静态分析不能消解的指针/别名记录推断与影响；运行观测只覆盖对应输入，不能宣称全部路径均已证明。
- **双视角建模（物理过程视角 + 执行实体层级视角）**：除按物理阶段梳理数据读写外，还应按程序实际并行架构动态展开执行实体层级（不固定模板：纯 MPI 用 `Node → Rank`，纯 OpenMP 用 `Node → Thread`，异构用 `Node → Rank → Thread / GPU`），明确 MPI 独立进程地址空间与 OpenMP 共享内存边界、绑核关系及实体与物理阶段的双向映射。
- MPI 保留 rank 所有权、halo/规约、消息载荷；GPU 保留主机/设备副本、传输与同步；多线程标记共享/私有和写冲突。不存在这些机制的项目不额外添加。

## 交付与脚本支撑

- 调用 `python scripts/analyze_code_and_dataflow.py scan-dataflow --workspace <analysis目录> [--source-root <源码目录>]` 自动提取数据对象、读写/更新边、AoS/SoA/一维连续布局与 RAW/WAR/WAW 依赖，输出 `analysis/dataflow/dataflow.json`；未实测数据流量严格保持 `measured_traffic_bytes: null`（`not_probed`）。
- 为每个选定对象回答“哪里产生、何时更新、谁读取、何时失效”，并支持在工作台中按物理阶段与性能指标双向联动。只有量级/形状证据时不据此推断实测内存流量。
