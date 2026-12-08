# 数据契约 v2.0

## 工作方式

围绕一个 `analysis.json` 增量维护分析（兼容读取 v1.0，可通过 `scripts/migrate_analysis.py` 无损升级至 v2.0，迁移过程不得补造缺失信息）。所有数组允许为空，缺失项写入 `gaps` 并以统一未探测状态标注，不要用虚构内容凑齐阶段。保持未知的现有记录不变；新 ID 全文档唯一，既有 ID 不重编号。写入前读取当前文件，写临时文件后原子替换，避免中途截断；多人协作需先合并再写，不支持并发覆盖。

顶层字段：`schema_version` 为 `"2.0"`（兼容 `"1.0"`）；`project`；核心数组 `evidence`、`sources`、`nodes`、`edges`、`data_objects`、`claims`、`runs`、`metrics`、`experiments`、`gaps`；v2.0 扩展模块 `hardware`、`versions`、`optimization_ideas`、`analysis_status`、`background`；可选 `visual_canvas` 与 `extensions`。每个实体允许 `extensions` 保存特有字段，不改变核心字段含义。

## 统一未探测状态体系与信息来源分类

### 1. 统一状态体系（`probe_status`）与全局显示规范

所有页面、图表、报告必须使用一致的状态标注：

| 规范枚举值 | 全局统一显示文本 | 语义说明 |
|---|---|---|
| `probed` | `已探测` | 已通过命令或探测工具实际获取硬件/环境信息 |
| `measured` | `已测量` | 已在真实运行中采集到性能/数值实测数据 |
| `not_probed` | `未探测` | 尚未执行探测或测量，对应数值必须为 `null` |
| `probe_failed` | `探测失败` | 已尝试探测但失败/受限（如权限不足、计数器不支持），对应数值必须为 `null` |
| `unverified` | `未查证` | 尚未查证官方资料或权威来源，对应数值必须为 `null` |
| `source_confirmed` | `源码已确认` | 已在本地源码中核对并绑定行号与 SHA-256 |
| `insufficient_data` | `数据不足，不生成` | 前置实测数据不足，禁止生成图表/性能点（如 Roofline 实测性能点） |

### 2. 空值处理铁律

- **未探测、探测失败或未查证的指标与硬件数值必须使用 `null`**，严禁使用 `0`、随机数或静态估计值代替。
- 缺少足够实测数据时，Roofline 等派生视图必须标为 `insufficient_data`（显示为“数据不足，不生成”），不得强行绘制虚构性能点。

### 3. 信息来源分类（`source_origin`）

| 规范枚举值 | 全局统一显示文本 | 适用范围 |
|---|---|---|
| `official_doc` | `官方资料` | 硬件规格书、官方手册、赛题文档、已发表论文 |
| `user_input` | `用户输入` | 用户口述或提供的约束、说明与背景材料 |
| `source_analysis` | `源码分析` | 通过阅读/静态分析本地源码得出的结论 |
| `actual_probe` | `实际探测` | 通过真实运行命令、基准测试或硬件计数器采得的数据 |
| `theoretical_calculation` | `理论计算` | 基于明确公式与前提推导的理论值（如理论算术强度/理论峰值） |
| `ai_hypothesis` | `AI 假设` | AI 提出的尚未经实验验证的优化思路或诊断假设 |

> **核心红线**：AI 可以提出尚未验证的优化假设（`ai_hypothesis`），也可以根据明确依据进行理论计算（`theoretical_calculation`），但**严禁**将这些内容填写到实际探测结果（`quality: "measured"` 或 `hardware.probing` / `probe_status: "probed" | "measured"`）中。

## 实体字段

- `project`：`id`、`name`、`source_revision`（未知可为 null）、`source_root_hint`（字符串或 null），可选 `config_path`（指向 `project.config.json`）、`commands`、`environment`、`correctness_criteria`、`problem_rules_doc`、`native_baseline`（不可变原始基线记录：`workspace_path`、`immutable`、可选 `source_revision`/`manifest_path`）、`competition_profile`（`series`、`task_type`、可选 `power_limit_watts`、`allow_source_modification`、`allow_mixed_precision`、`allowed_optimization_scope`、`runtime_limits`）。命令、环境不得包含密钥。
- `evidence`：`id`、`kind`（document/source/runtime/measurement/user）、`locator`、`scope`；可选 `source_origin`、`source_ref`、`run_id`、`version`、`command`（探测命令）、`url`（文献/官方链接）、`artifact_path`（原始日志路径）。
- `sources`：`id`、`path`（源码根目录内 POSIX 相对路径）、`start_line`、`end_line`、`sha256`（完整文件 SHA-256 或 null）；可选 `symbol`。代码变动导致 hash 不一致时该映射过期。
- `nodes`：`id`、`kind`（physical/algorithm/code/stage）、`label`、`status`（observed/inferred/unconfirmed）、`evidence_ids`、`source_refs`；可选 `description`、`probe_status`、`source_origin`。
- `edges`：`id`、`from`、`to`（node 或 data_object ID）、`relation`、`status`、`evidence_ids`；可选 `run_id`、`probe_status`、`source_origin`。静态引用使用 `possible_call`，实际调用只能使用有运行证据的 `observed_call`。
- `data_objects`：`id`、`label`、`meaning`、`dtype`、`shape`、`ownership`、`status`、`evidence_ids`、`source_refs`；可选 `time_level`、`lifetime`、`probe_status`、`source_origin`；三类流量字段必须严格分离：`theoretical_bytes`（公式估算理论字节量）、`instrumented_bytes` + `instrumented_bytes_status`（软件插桩/memcpy/MPI 消息量）、`measured_traffic_bytes` + `measured_traffic_status`（仅限 LIKWID/NCU/PMU 等硬件计数器实测 DRAM 流量）。未探测时数值必须为 `null`。
- `claims`：`id`、`text`、`status`、`evidence_ids`；可选 `probe_status`、`source_origin`。
- `runs`：`id`、`status`（planned/observed/failed）、`source_revision`、`command`、`working_directory`、`input_hash`、`environment`、`correctness`（pass/fail/unknown）；可选 `started_at`、`version_role`（native/annotated/optimized/experimental）、`version_id`、`run_track`（`clean_benchmark` / `profiling`）、`parallel_config`、`power_measurement`、`artifacts`、`perf_artifacts`。`profiling` 轨耗时不得冒充纯净基准时间。
- `metrics`：`id`、`run_id`、`region_id`、`name`、`value`（有限实数或 `null`）、`unit`、`scope`、`method`、`quality`（`measured` / `estimated` / `not_probed` / `probe_failed` / `unverified`）、`evidence_ids`；可选 `probe_status`、`source_origin`。`not_probed`/`probe_failed`/`unverified` 时 `value` 必须为 `null`；`measured` 时必须为有限实数、关联已执行 run 与 `measurement` 证据，且 `source_origin` 不得为 `ai_hypothesis`/`theoretical_calculation`。
- `experiments`：`id`、`change`、`baseline_run_ids`、`candidate_run_ids`、`correctness`、`outcome`、`evidence_ids`；可选 `user_decision`（`pending`/`accepted`/`rejected`）、`idea_id`、`perf_profile_refs`、`optimization_files`、`notes`。
- `gaps`：`id`、`stage`、`description`、`impact`、`next_action`；可选 `probe_status`。
- `hardware`（v2.0）：`research`（官方资料调研项数组）、`probing`（实际探测项数组）、`roofline_status`（未具备实测算力与带宽时为 `insufficient_data`）。未查证/未探测项 `value` 必须为 `null`。
- `versions`（v2.0）：受控版本记录数组，包含 `id`、`role`（native/annotated/experimental/optimized）、`path`、`source_revision`、`immutable`、`parent_version_id`、`description`、`created_at`、`evidence_ids`。
- `optimization_ideas`（v2.0）：优化思路池数组，包含 `id`、`title`、`hypothesis`、`target_region_ids`、`expected_effect`、`source_origin`、`status`（proposed/planned/testing/validated/rejected）、`experiment_ids`、`evidence_ids`、`notes`。
- `analysis_status`（v2.0）：各分析模块状态字典（如 `intake`、`background`、`hardware_research`、`hardware_probing`、`code_map`、`dataflow`、`performance`、`roofline`、`optimization`），每项含 `status`（`probeStatus`）、`summary`、`updated_at`。
- `background`（v2.0）：科学背景多层次结构，含 `subject`（研究对象）、`real_world_context`（现实背景与应用）、`physical_model`（物理现象/物理量/相互作用）、`mathematical_model`（控制方程/模型假设/边界与初始条件）、`figures`（配图/示意图及来源标注）、`references`（文献与资料索引）、`search_channels`（可人为配置的联网资料查找渠道列表，支持按网站名称或网址配置）、`online_research_status`（仅真实联网抓取 `live_http` 可标 `probed`，本地离线快照 `local_snapshot` 标 `source_confirmed` 且不伪造 HTTP 状态码）。

## 证据与比较

科学背景的文献证据不能独自证明本地程序行为；静态代码不能独自证明某次运行执行了该路径；采样未命中某函数也不能证明它未运行。文献解释、源码定位和运行结果分别记录，再用关系关联。

正确性标准按项目约定，涵盖适用的边界条件、收敛/残差、场误差、守恒等。精度、停止条件或输入变化应单独说明，不应伪装为同等工作量加速。

性能比较尽量重复运行并记录中位数与波动；区分端到端和局部阶段、热启动与冷启动、I/O 与计算。Roofline 的运算量、流量、耗时和带宽上界应使用一致范围与内存层级。没有数据时记录 `null` 与 `not_probed`/`insufficient_data`。

## 最低交付

每个功能交付：用户请求的解释或产物、更新的实体及证据、仍存在的 gaps、能够复跑的命令（若发生构建或运行）。校验脚本验证结构和引用规则，不替代领域判断或实际运行。
