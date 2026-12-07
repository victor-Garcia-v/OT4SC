---
name: sci-hardware
description: 独立开展目标硬件平台官方资料研究与实际运行环境探测，记录架构、缓存、内存、互连、特殊功能与实测基准，并向思路池输出硬件优化线索。
---

# 硬件平台资料研究与实际探测

先读 [数据契约](references/data-contract.md) 与 [适配器约定](references/adapter-protocol.md)。维护 `hardware.target_platform`、`hardware.environment_identity`、`hardware.research[]`、`hardware.probing[]`、`hardware.architecture_diagram`、`evidence`、`gaps` 与 `analysis_status`。

> **铁律（双线独立存储）**：官方资料研究（Task 05）与实际硬件探测（Task 06）必须**独立存储、对照展示、互不填补**。开发机实测不可冒充目标节点实测，未查证资料标 `unverified` + `null`，未探测实测标 `not_probed` + `null`。

## 一、硬件资料研究（Research，无需访问目标机器）
1. 识别目标平台（CPU / GPU / NPU / 内存 / 互连 / 功耗与频率控制）。
2. 查找微架构、核心、缓存层次、向量/矩阵单元、DMA、异步计算、理论峰值算力与内存带宽、官方优化指南。
3. 所有记录保留型号、文档版本与适用条件；调用 `scripts/hardware_manager.py record-research --workspace <analysis目录> --input <research.json> --generate-diagram --extract-ideas` 生成架构示意图并提取硬件特性优化思路写入思路池。

## 二、硬件实际探测（Probing，必须在真实运行节点执行）
1. 明确记录 `environment_identity`（目标平台 vs 当前主机 vs 运行节点，`--is-target-env`）。
2. 调用 `scripts/hardware_manager.py probe --workspace <analysis目录>` 自动采集 CPU、GPU/NPU（`nvidia-smi`/`rocm-smi`/`npu-smi`）、内存与 NUMA（`free`/`numactl`）、互连（`ibstat`）、软件工具链与调度器资源限制，原始输出归档至 `hardware/probing/`。
3. 调用 `scripts/hardware_manager.py ingest-bench --workspace <analysis目录> --input <bench.json>` 导入真实算力基准（HPL/GEMM）、内存带宽基准（STREAM）与通信基准（OSU/NCCL），并核查特殊硬件功能在目标环境是否可用及程序是否真正使用。
4. 缺少权限、缺少工具或未执行的探测必须标为 `probe_failed` / `not_probed`，`value` 严格为 `null`。

## 交付
交付 `hardware/research/HARDWARE_RESEARCH.md`、架构示意图 SVG、`hardware/probing/probe-*.log` 与更新后的 `analysis.json`。
