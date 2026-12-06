# 科学计算性能测试工具分级使用指南（Tier 1 / Tier 2 / Tier 3）

本指南按探测深度与运行开销将常见性能分析工具分为**三档**。分析时应遵循“先低开销定位主矛盾，再逐档深入微架构与全量剖析”的原则，所有原始输出统一归档至 `perf/<run-id>/`，并通过 `runs[].perf_artifacts` 与 `experiments[].perf_profile_refs` 建立与优化文件的可追溯联系。

> 铁律：权限不足或硬件不支持计数器时，必须如实记录 `gaps`，**严禁**将缺失指标填为 `0` 或把静态估算伪装为 `measured`。

---

## 一、三档探测总览

| 档次 | 探测目标 | 典型开销 | 适用阶段 | 归档命名前缀 |
|---|---|---|---|---|
| **一档（Tier 1）** | **计算时间 vs 数据搬运时间**（端到端、核心阶段、内存拷贝、H2D/D2H、MPI 通信、I/O） | 极低（<1%–3%） | 建立 `native` 基线、快速判断瓶颈在计算还是搬运/通信 | `perf/<run-id>/tier1-*` |
| **二档（Tier 2）** | **软件事件 + 硬件事件 + 缓存命中率**（IPC、分支预测、L1/L2/LLC 命中、TLB、缺页、上下文切换、带宽/Roofline 基础指标） | 低–中（1%–8%） | 判断计算受限还是访存受限，识别缓存抖动、NUMA 失衡与系统干扰 | `perf/<run-id>/tier2-*` |
| **三档（Tier 3）** | **全量探测**（调用栈火焰图、指令/源码行级热点、内存访问/伪共享 `c2c`、MPI 全量时间线、GPU 全量内核 Roofline/Stall） | 中–高（5%–50%+） | 精确定位到具体循环/指令/通信点，指导针对性代码重构与优化验证 | `perf/<run-id>/tier3-*` |

---

## 二、一档（Tier 1）：只测计算与数据搬运时间

目标：区分“真正在算的时间”和“搬数据/等通信/做 I/O 的时间”，避免在占比不到 5% 的模块上盲目优化。

### 1. CPU 通用计时与进程资源
* **端到端与基础耗时**：
  ```bash
  /usr/bin/time -v ./solver <args> 2> perf/<run-id>/tier1-time.txt
  ```
* **程序内显式分段计时**（推荐，开销最低、口径最准）：
  * C/C++：`std::chrono::steady_clock` / `clock_gettime(CLOCK_MONOTONIC)`，分别包裹计算内核、数组拷贝（`memcpy`/打包解包）、文件 I/O。
  * Fortran：`omp_get_wtime()` 或 `system_clock`。
  * MPI：`MPI_Wtime()`（配合 `MPI_Barrier` 仅用于阶段边界诊断，注意记录是否包含等待不均衡）。
  * Python：`time.perf_counter()`，结合 `cProfile -o perf/<run-id>/tier1-cprofile.prof` 快速区分算子与数据转换耗时。

### 2. MPI 通信 vs 计算时间分解
* **轻量通信占比统计**：`mpiP` / `IPM`（通过 `LD_PRELOAD` 挂载，无需改源码）：
  ```bash
  LD_PRELOAD=/path/to/libmpiP.so mpirun -np 16 ./solver <args>
  ```
* 关注指标：总墙钟时间（wall time）、纯计算时间、点对点通信（`Send`/`Recv`/`Isend`/`Waitall`）、集合通信（`Allreduce`/`Alltoall`）占比。

### 3. GPU（NVIDIA / AMD / 昇腾）计算与搬运时间
* **NVIDIA Nsight Systems（仅统计 Kernel 与 Memcpy 汇总）**：
  ```bash
  nsys profile --stats=true --trace=cuda,osrt -o perf/<run-id>/tier1-nsys ./solver <args>
  ```
  重点提取：`cuda_gpu_kern_sum`（计算核总耗时）与 `cuda_gpu_mem_time_sum`（H2D / D2H / D2D 数据搬运总耗时）。
* **AMD ROCm**：`rocprof --stats -o perf/<run-id>/tier1-rocprof.csv ./solver <args>`
* **华为昇腾**：`msprof --application="./solver <args>" --output=perf/<run-id>/tier1-msprof`

### 4. 一档录入 `analysis.json` 规范
* `extensions.perf_tier`: `"tier1"`
* `extensions.perf_category`: `"compute"` / `"data_transfer"` / `"communication"` / `"io"` / `"wall_time"`

---

## 三、二档（Tier 2）：软件事件 + 硬件事件 + 缓存命中率

目标：在一档确认核心耗时阶段后，利用 PMU 硬件计数器与内核软件计数器判断微架构瓶颈（算力瓶颈 vs 缓存/内存带宽瓶颈 vs 系统调度干扰）。

### 1. Linux `perf stat`（首选通用工具）
* **基础软硬件 + 缓存命中率（人类可读与 CSV 归档）**：
  ```bash
  perf stat -e task-clock,context-switches,cpu-migrations,page-faults,cycles,instructions,branches,branch-misses,cache-references,cache-misses,L1-dcache-loads,L1-dcache-load-misses,LLC-loads,LLC-load-misses,dTLB-loads,dTLB-load-misses \
    -o perf/<run-id>/tier2-perf-stat.txt -- ./solver <args>
  ```
* **可直接导入的 CSV 格式（推荐用于脚本自动解析）**：
  ```bash
  perf stat -x , -e task-clock,context-switches,cpu-migrations,page-faults,cycles,instructions,branches,branch-misses,cache-references,cache-misses,L1-dcache-loads,L1-dcache-load-misses,LLC-loads,LLC-load-misses \
    -o perf/<run-id>/tier2-perf-stat.csv -- ./solver <args>
  ```
* **Top-Down 微架构初筛（Intel/AMD 支持的内核）**：
  ```bash
  perf stat --topdown -a -- ./solver <args>
  ```
* **关键派生指标**：
  * `IPC = instructions / cycles`（越低越可能受限于访存延迟或分支预测失败）
  * `Cache Hit Rate = 1 - cache-misses / cache-references`
  * `L1d Hit Rate = 1 - L1-dcache-load-misses / L1-dcache-loads`
  * `LLC Hit Rate = 1 - LLC-load-misses / LLC-loads`
  * 软件事件：`page-faults`（缺页）、`context-switches`（上下文切换）、`cpu-migrations`（跨核迁移，提示需绑核 `taskset`/`numactl`）。

### 2. 平台专用硬件计数器工具
* **LIKWID（x86/ARM 科学计算常用，支持直接测 FLOPs 与内存带宽）**：
  ```bash
  likwid-perfctr -C 0-15 -g MEM_DP -o perf/<run-id>/tier2-likwid-mem.txt ./solver <args>
  likwid-perfctr -C 0-15 -g FLOPS_DP -o perf/<run-id>/tier2-likwid-flops.txt ./solver <args>
  ```
* **Intel VTune（微架构与访存）**：
  ```bash
  vtune -collect uarch-exploration -result-dir perf/<run-id>/tier2-vtune-uarch -- ./solver <args>
  vtune -collect memory-access -result-dir perf/<run-id>/tier2-vtune-mem -- ./solver <args>
  ```
* **AMD uProf**：`AMDuProfCLI collect --config assess -o perf/<run-id>/tier2-uprof ./solver <args>`
* **鲲鹏 ARM 平台（DevKit / `perf list` ARM PMU）**：关注 `l1d_cache`、`l1d_cache_refill`、`l2d_cache_refill`、`ll_cache_miss_rd`、`ase_spec`（NEON/SVE 向量指令）。
* **带宽基线对照**：运行 `STREAM` 基准获取目标机器实测 Triad 带宽，避免用理论纸面带宽误判 Roofline。

### 3. GPU 二档（基础吞吐与缓存命中）
* **NVIDIA Nsight Compute（基础组）**：
  ```bash
  ncu --set basic --metrics sm__throughput.avg.pct_of_peak_sustained_elapsed,dram__throughput.avg.pct_of_peak_sustained_elapsed,l1tex__t_sector_hit_rate.pct,lts__t_sector_hit_rate.pct \
    -o perf/<run-id>/tier2-ncu-basic ./solver <args>
  ```

### 4. 二档录入 `analysis.json` 规范
* `extensions.perf_tier`: `"tier2"`
* `extensions.perf_category`: `"cache"` / `"hw_event"` / `"sw_event"` / `"bandwidth"`
* 可使用 `python scripts/ingest_perf.py --workspace <工作区> --run-id <run-id> --input perf/<run-id>/tier2-perf-stat.txt --tier tier2` 自动解析并入库。

---

## 四、三档（Tier 3）：全量探测与深度剖析

目标：在定位到核心瓶颈后，采集调用栈、源码行级热点、内存伪共享、跨节点通信轨迹或 GPU 全量微架构指标，直接指导代码级优化。**注意三档开销较大，测得的时间不可直接当作无扰动端到端基准时间。**

### 1. CPU 热点调用栈与源码行级剖析
* **`perf record` + 火焰图 / 源码注释**：
  ```bash
  perf record -F 999 -g --call-graph dwarf -o perf/<run-id>/tier3-perf.data -- ./solver <args>
  perf report -i perf/<run-id>/tier3-perf.data --stdio --no-children > perf/<run-id>/tier3-perf-report.txt
  perf annotate -i perf/<run-id>/tier3-perf.data --stdio > perf/<run-id>/tier3-perf-annotate.txt
  ```
* **内存访存延迟与伪共享（NUMA / False Sharing）**：
  ```bash
  perf c2c record -F 10000 -o perf/<run-id>/tier3-c2c.data -- ./solver <args>
  perf c2c report -i perf/<run-id>/tier3-c2c.data --stdio > perf/<run-id>/tier3-c2c-report.txt
  ```
* **精确缓存/指令仿真（极高开销，仅限极小算例）**：
  ```bash
  valgrind --tool=cachegrind --cachegrind-out-file=perf/<run-id>/tier3-cachegrind.out ./solver <small-args>
  ```

### 2. MPI / OpenMP 全量轨迹与负载不均
* **Score-P + Scalasca / Vampir**：编译期插桩或库拦截，生成 OTF2 全量通信轨迹，识别集体通信等待、负载倾斜与隐式同步。
* **Intel ITAC / TAU / Extrae+Paraver**：记录每个 rank 的计算/通信时间线与消息矩阵。

### 3. GPU 全量内核剖析与全栈时间线
* **NVIDIA Nsight Compute 全量 Roofline 与 Stall 原因**：
  ```bash
  ncu --set full --export perf/<run-id>/tier3-ncu-full ./solver <args>
  ```
  重点分析：Warp Stall 原因（`stall_long_scoreboard` / `stall_barrier` / `stall_short_scoreboard`）、Shared Memory Bank Conflict、寄存器溢出（Local Memory Spill）、Occupancy 限制因素与精确 Roofline 坐标。
* **NVIDIA Nsight Systems 全栈时间线**：
  ```bash
  nsys profile --trace=cuda,nvtx,osrt,mpi --cuda-memory-usage=true -o perf/<run-id>/tier3-nsys-full ./solver <args>
  ```

### 4. 内存峰值与 I/O 全量剖析
* 内存分配轨迹：`heaptrack ./solver <args>` 或 `valgrind --tool=massif`
* 并行 I/O（MPI-IO / HDF5 / POSIX）：`Darshan` 或 `strace -c`

---

## 五、权限、测量有效性检查清单

1. **Linux 权限检查**：查看 `/proc/sys/kernel/perf_event_paranoid`（`<= 1` 通常可采用户态硬件事件；`<= 0` 可采内核事件）与 `/proc/sys/kernel/kptr_restrict`。容器内受限时退回一档显式计时或用户态采样，并写入 `gaps`。
2. **计数器多路复用（Multiplexing）**：`perf stat` 输出若出现 `< 100%` 运行占比，需减少单次事件数或分批测量，并在 `metric.scope` 中注明。
3. **频率与绑核稳定**：正式比较前固定 CPU 绑定（`numactl` / `taskset` / `OMP_PROC_BIND=true`），重复运行至少 3 次取中位数并记录波动。
4. **与优化文件闭环**：完成任意档次采集后，使用 `scripts/ingest_perf.py` 入库指标，并用 `scripts/link_perf_opt.py` 将 `perf/<run-id>/...` 与 `versions/opt/<exp-id>/...` 绑定，最后运行 `scripts/render_viewer.py --overwrite` 在可视化页面中统一查看三档数据与优化对比。
