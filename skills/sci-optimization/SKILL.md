---
name: sci-optimization
description: 针对科学计算热点提出可验证假设并开展受控优化比较，同时检查数值正确性、资源代价和测量波动。用于实施或评估明确范围的性能优化。
---

# 优化假设与验证

先读 [数据契约](references/data-contract.md)，结合 [性能测试工具分级指南](references/perf-profiling-guide.md) 与 [三大超算竞赛指南](references/hpc-competition-guide.md) 核对赛题修改范围、并行规模与精度红线。维护 experiments、runs、metrics、evidence、claims 和 gaps。

## 实验设计

- 从证据充分的热点提出具体假设：修改什么、为什么可能减少耗时、影响哪些数值/资源行为、什么结果会否定它。
- 复用项目的正确性标准。未定义容差、残差、参考场或其他适用标准时先补齐；构建成功或退出码为零不等于科学结果正确。
- 在用户授权范围内进行可回退修改，严格遵守 `PROBLEM_RULES.md` 的允许修改范围，保护 `versions/native/` 原始基线不被污染；所有候选修改或补丁归档至 `versions/opt/<experiment-id>/`。
- 明确建立 `perf` 与优化文件的联系：在 `experiments[]` 中通过 `perf_profile_refs`（指向触发假设与验证结果的 `perf/<run-id>/...`）和 `optimization_files`（指向 `versions/opt/<experiment-id>/...` 或修改文件）记录双向溯源，并可调用 `link_perf_opt.py` 生成 `PERF_OPT_LINK.md`。
- 一次比较尽量隔离一类变化，保持输入、精度、停止条件、并行度和环境可比。算法、精度或工作量变化时作为单独实验说明。
- 在成本允许范围内重复测量，保存原始结果、中位数、波动、端到端与局部阶段表现；检查内存、通信或其他资源代价。
- 对收益处于波动范围、正确性未知或比较不可比的结果标 inconclusive。正确性失败时不写 improved，即使更快也不能视为有效优化。
- **用户主导决策与成果接受分离**：Agent 仅提供证据化优化建议与实施，不擅自决定优化方向；在 `experiments[]` 中用 `outcome` 记录客观实验结论，用 `user_decision`（`pending`/`accepted`/`rejected`）区分“实验已完成”与“用户正式接受并合入当前工作版本”，未经用户确认不得覆盖正式工作版本。
- 多次尝试以证据决定下一步；达到用户范围、资源预算或验证条件受阻时停止该实验，交付已完成结果，不无止境调参。

## 交付与脚本支撑

- 使用 `python scripts/experiment_runner.py start --workspace <analysis目录> --exp-id <exp-id> --parent <父版本ID> --change <说明> [--idea-id <IDEA-ID>]` 自动校竞赛规则红线并在配置的 `optimization_root` 中创建独立工作区。
- 使用 `python scripts/experiment_runner.py run ...` 完成编译验证、数值正确性校验、纯净基准重复测试、真实加速比与波动计算、不可变实验快照归档、思路池结果反馈及独立实验报告生成；完成后调用 `experiment_runner.py decide --decision accepted|rejected` 执行显式用户接受门禁。
- 交付假设、代码补丁、复跑命令、数值检查、性能比较及结论；保留全部无收益与失败实验。
