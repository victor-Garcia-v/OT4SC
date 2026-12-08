---
name: hardware-platform
description: 区分目标硬件平台官方资料调研与真实节点实际探测、基准实测与 Roofline 上界建档，严禁混同开发机与目标机数据。
---

# 硬件平台资料研究与实际探测

先读[数据契约](references/data-contract.md)。负责维护模块 `07_hardware`（`07_hardware/research/` 与 `07_hardware/probing/`）以及 `analysis.json` 中的 `hardware` 结构。

## 核心纪律

1. **官方资料研究（`hardware.research`）**：依据芯片/平台官方文档查证理论峰值算力、内存/HBM 带宽、缓存层级、互连拓扑与特殊加速指令（AVX-512/AMX/SVE/Tensor Core），调用 `scripts/hardware_manager.py record-research` 写入并可自动生成架构示意图与硬件特性优化思路。未查证项值必须为 `null`（`unverified`）。
2. **实际环境探测（`hardware.probing`）**：调用 `scripts/hardware_manager.py probe-env` 实际执行系统命令采集主机信息并归档原始日志；明确标记 `environment_identity.is_target_environment`（开发机探测绝不冒充目标计算节点实测）。
3. **硬件基准实测导入**：运行 STREAM / DGEMM / HPL / GPU 带宽微基准后，使用 `scripts/hardware_manager.py ingest-benchmark` 写入实测峰值算力与实测带宽，作为 Roofline 实测上界；未实测项强制保持 `null`（`not_probed`）。

## 交付

交付 `analysis/07_hardware/` 下的调研报告、架构示意图、探测原始日志与更新后的 `analysis.json`。
