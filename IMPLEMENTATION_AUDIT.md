# OT4SC / scientific-computing-toolkit 现有仓库全面审计报告

> **审计基准**：`scientific-computing-toolkit` v1.0（本地 Git `main` 初始提交）
> **审计原则**：所有结论均基于对源码、Schema、脚本、Skill 指令的实际逐行核查与实际运行测试，不依据文件名或文档宣称判定功能完成。
> **状态分类定义**：
> - **已验证（Verified）**：代码实现完整且已通过本次实测或单元测试验证。
> - **部分实现（Partially Implemented）**：已有基础框架或部分逻辑，但缺少下一版本关键能力或存在明显缺口。
> - **明确缺失（Missing）**：仓库中不存在对应代码、字段或模块。
> - **未探测（Not Probed）**：受限于当前环境（如 Windows 本地无 Linux `perf`/GPU/MPI 集群），无法在本次审计中做真实硬件端到端探测。

---

## 01.01 Skill 审计（现有 11 个 Skill）

| Skill 名称 | 核心职责 | 输入 / 输出 | 依赖资源 | 实际执行能力与现状评级 |
|---|---|---|---|---|
| `sci-workflow` | 总流程编排、路由与合并 | 输入：用户目标、项目目录；输出：`analysis.json`、阶段产物 | 4 份契约文档、`analysis.schema.json`、9 个随包脚本 | **部分实现**：指令完整且自带 9 个脚本；但未接入统一 `project.config.json` 根路径配置、未接入硬件研究/探测与后台研究脚本。 |
| `sci-project-intake` | 项目接入、构建与复现基线、赛题规则 | 输入：项目目录、赛题文件；输出：`PROBLEM_RULES.md`、`versions/native/`、`project` 字段 | `data-contract.md`、`hpc-competition-guide.md` | **部分实现**：有 `init_project.py` 与 `generate_problem_rules.py` 支撑，但缺少 `project.config.json` 统一根路径配置、可自定义 `versions_root`/`optimization_root` 以及路径防覆盖/防误删安全检查。 |
| `sci-background-research` | 科学背景、现实问题、物理与数学模型研究 | 输入：赛题/README/论文/源码；输出：`document`/`user` 证据、`physical` 节点、`claims` | `data-contract.md` | **部分实现**：仅有纯提示词规范（20 行），**无专用数据存储结构（`background` 模块）**、**无配套脚本**、**无多层次图文可视化页面**、**无配图与来源归档机制**。 |
| `sci-numerical-method` | 方程、离散方法与迭代层次分析 | 输入：模型文档与源码；输出：`physical`/`algorithm` 节点与关系 | `data-contract.md` | **部分实现**：纯提示词规范，无专用结构化方程/迭代模板或脚本支撑。 |
| `sci-code-map` | 静态代码结构与算法↔源码映射 | 输入：源码目录；输出：`sources`、`code` 节点、`possible_call` | `data-contract.md`、`adapter-protocol.md` | **部分实现**：`analysis_io.py` 支持行范围与 SHA-256 核验，但无内建 AST/符号提取适配器（依赖人工或外部工具生成 patch）。 |
| `sci-execution-trace` | 实际执行阶段、事件与计时记录 | 输入：可执行命令、输入文件；输出：`runs`、`stage` 节点、`observed_call`、`metrics` | `data-contract.md`、`adapter-protocol.md`、`perf-profiling-guide.md` | **部分实现**：`run_and_record.py` 可采集端到端重复计时与退出码；但无自动阶段插桩或调用追踪采集器。 |
| `sci-dataflow` | 核心数组/场变量读写、时间层与并行所有权 | 输入：源码与执行上下文；输出：`data_objects`、`reads`/`writes`/`updates`/`communicates` 边 | `data-contract.md` | **部分实现**：Schema 与查看器支持 `data_objects` 与数据边，但无专用静态/动态数据流提取脚本。 |
| `sci-visualization` | 生成可追溯离线 HTML 分析报告 | 输入：`analysis.json`、源码根目录；输出：单文件离线 HTML | `data-contract.md` | **部分实现**：`render_viewer.py` 已实现节点图、源码高亮、热区画布、三档 Perf 看板；但**缺少科学背景可视化模块**、**缺少硬件/未探测状态统一面板**、**缺少优化思路池视图**。 |
| `sci-performance` | 热点、三档探测、资源约束与 Roofline | 输入：运行记录、性能工具输出；输出：`metrics`、`measurement` 证据、`claims` | `data-contract.md`、`adapter-protocol.md`、`perf-profiling-guide.md` | **部分实现**：`ingest_perf.py` 已支持 `perf stat` 文本/CSV 及 JSON 导入；但缺少 Roofline 实测/未探测状态门控与硬件实测基线模块。 |
| `sci-optimization` | 受控优化假设、实验对比与用户决策 | 输入：热点、基线运行、候选优化；输出：`experiments`、`PERF_OPT_LINK.md` | `data-contract.md`、`perf-profiling-guide.md`、`hpc-competition-guide.md` | **部分实现**：有 `link_perf_opt.py` 与双轨/功耗/正确性校验；但缺少独立的优化思路池（`optimization_ideas`）数据管理与受控版本目录管理。 |
| `sci-experiment-log` | 版本、运行日志与实验台账归档 | 输入：运行与实验产物；输出：结构化台账 | `data-contract.md` | **部分实现**：依赖 `runs`/`experiments` 数组，尚无独立顶层 `versions` 实体与版本快照/分支管理脚本。 |

---

## 01.02 Python 脚本审计（共 13 个脚本）

逐一审查 `scripts/` 下所有 Python 脚本的实现完整度，确认**不存在空函数或 pass 占位实现**，但部分脚本功能尚不覆盖下一版本需求：

| 脚本 | 行数 | 实际功能与完整度 | 存在的局限 / 缺口 | 状态 |
|---|---|---|---|---|
| `scripts/analysis_io.py` | 96 | 严格 JSON 加载（拒绝 NaN/Infinity 及重复键）、原子写入、POSIX 相对路径越界检查、多编码回退、源码 SHA-256 与行范围校验 | 不支持 `project.config.json` 读写与路径安全策略检查 | **已验证** |
| `scripts/init_project.py` | 125 | 创建 `analysis/` 及 `versions/native`, `versions/opt`, `perf`, `runs`, `experiments`, `reports`，写入 `MANIFEST.json`、`PROBLEM_RULES.md` 占位与初始 `analysis.json` | 1) 目录结构与 Task 03 目标布局不一致（`versions/` 和 `build/` 位于项目根下，且需细分 `background/`, `hardware/research/`, `hardware/probing/`, `physical/`, `code/`, `dataflow/`, `performance/`, `ideas/`）；2) 未生成 `project.config.json`；3) 不支持独立自定义 `versions_root`/`optimization_root` | **部分实现** |
| `scripts/validate_analysis.py` | 285 | Draft 2020-12 Schema 校验、全局 ID 唯一性、引用完整性、凭证/密钥泄露检测、observed 证据约束、双轨（clean vs profiling）校验、功耗上限校验、热区坐标校验 | 1) 仅支持 `schema_version == "1.0"`；2) 指标 `value` 仅允许有限数值，**不支持未探测指标为 `null`**；3) 缺少细粒度探测状态（`probed`/`not_probed`/`probe_failed`/`unverified`/`source_confirmed`）与信息来源分类校验 | **部分实现** |
| `scripts/merge_analysis.py` | 106 | 按 ID 增量合并 `project`、`extensions` 及 10 个核心数组，支持 `--update-existing` 与源码 SHA-256 自动回填 | 未覆盖新扩展顶层模块（`hardware`、`versions`、`optimization_ideas`、`analysis_status`、`background`）的增量合并 | **部分实现** |
| `scripts/generate_problem_rules.py` | 186 | 正则抽取赛题文本的修改范围、环境、正确性、评分、特殊赛制与提交条款，生成 `PROBLEM_RULES.md` 并更新 `analysis.json` | 未与 `project.config.json` 联动，未显式支持将 `allow_source_modification` / `allow_mixed_precision` 通过 CLI 写入 `competition_profile` | **已验证** |
| `scripts/run_and_record.py` | 257 | 执行命令、支持多轮重复取中位数与标准差、捕获 stdout/stderr/超时、执行正确性校验命令、写入 `runs`/`evidence`/`metrics` | 未读取 `project.config.json` 中的 `runs_root` 与安全目录限制；未记录 `parallel_config` 参数 | **已验证** |
| `scripts/ingest_perf.py` | 274 | 解析 Linux `perf stat` 文本/CSV（含混合核心 `cpu_core/cycles/`）及结构化 JSON，自动计算 IPC、缓存/TLB 命中率、分支失效率并归档至 `perf/<run-id>/` | 1) 未读取 `project.config.json` 的 `performance_root`；2) 跳过 `<not supported>`/`<not counted>` 时未将其显式记录为 `null` + `not_probed`/`probe_failed` 状态 | **部分实现** |
| `scripts/link_perf_opt.py` | 131 | 将 `perf_profile_refs` 与 `optimization_files` 双向绑定到 `experiments[]` 与 `runs[]`，生成 `PERF_OPT_LINK.md` 溯源卡片 | 路径校验固定基于 `workspace`，尚未接入 `project.config.json` 自定义 `optimization_root`/`performance_root` | **已验证** |
| `scripts/render_viewer.py` | 377 | 生成单文件离线 HTML 查看器：SVG 节点/关系图、窗口源码高亮、热区画布、三档 Perf 看板、双轨/功耗/加速比/用户决策展示 | 1) 写死 `schema_version == "1.0"`；2) 缺少统一的未探测/未查证状态徽章体系；3) 缺少科学背景多层次图文展示页；4) 缺少硬件/版本/优化思路池展示 | **部分实现** |
| `scripts/sync_resources.py` | 49 | 将 `contracts/`、`schemas/` 与 9 个核心脚本同步到各独立 Skill 目录 | 新增模块脚本（如 `project_config.py`、`migrate_analysis.py`、`record_background.py`）需纳入同步清单 | **已验证** |
| `scripts/check_toolkit.py` | 64 | 检查 11 个 Skill frontmatter、`agents/openai.yaml`、本地相对链接、同步一致性与最小示例校验 | 仅检查静态元数据与示例，未检查新增模块一致性 | **已验证** |
| `scripts/install_skills.py` | 73 | 预检冲突、原子暂存安装/升级 `skills/` 到目标目录，拒绝符号链接 | 功能完整 | **已验证** |
| `scripts/package_toolkit.py` | 52 | 校验资源同步后打包干净的发布 ZIP（排除缓存/临时目录） | 默认输出文件名仍硬编码为 `v0.2.zip` | **已验证** |

---

## 01.03 数据契约与 Schema 审计

核查 `schemas/analysis.schema.json`（212 行）与 `contracts/data-contract.md`（35 行）：

1. **已验证能力**：
   - `additionalProperties: false` 严格约束顶层和各实体结构，通过 `extensions` 提供扩展口。
   - 已有 `observed` / `inferred` / `unconfirmed` 三态断言机制，且 `validate_analysis.py` 强制 `observed` 必须带 `evidence_ids`，`observed` 的 `stage` 与 `observed_call` 必须带已执行 `run` 的 `runtime`/`measurement` 证据。
   - 已有 `clean_benchmark` 与 `profiling` 双轨隔离规则、`native_baseline.immutable` 保护、`user_decision` 决策分离、密钥/Token 泄露拦截。
2. **明确缺失（对照 Task 02 要求）**：
   - **细粒度状态体系缺失**：缺少 `probed`、`measured`、`not_probed`、`probe_failed`、`unverified`、`source_confirmed` 统一枚举。
   - **未探测空值机制缺失**：`metric.value` 当前 Schema 强制为 `{"type": "number"}`，不支持 `null`，无法合法表达“指标已规划但未探测/探测失败”。
   - **信息来源分类缺失**：`evidence.kind` 仅有 `document`/`source`/`runtime`/`measurement`/`user`，未显式区分 `official_doc`、`user_input`、`source_analysis`、`actual_probe`、`theoretical_calculation`、`ai_hypothesis`。
   - **核心扩展实体缺失**：顶层缺少 `hardware`（硬件官方资料与实际探测）、`versions`（版本与快照管理）、`optimization_ideas`（优化思路池）、`analysis_status`（全局各模块分析状态）以及 `background`（科学背景多层次知识与配图）。
   - **历史数据迁移脚本缺失**：无 `migrate_analysis.py`，无法将 v1.0 数据安全无损迁移至 v2.0。

---

## 01.04 可视化审计

实际运行 `python scripts/render_viewer.py examples/minimal/analysis.json --source-root examples/minimal --output work/audit-demo.html --overwrite` 成功生成离线 HTML（退出码 0）。源码审查 `render_viewer.py` 模板确认：

- **已验证功能**：
  - 项目摘要头与徽章（`native_baseline`、`problem_rules_doc`、`competition_profile`）。
  - 可选 `visual_canvas` 物理/流程主体图 base64 内嵌与归一化坐标热区点击联动。
  - 按节点类型筛选（全部 / 科学背景 / 数值算法 / 代码结构 / 执行阶段 / 数据对象）与 SVG 节点/边图绘制（超过 60 节点自动降级为列表）。
  - 点击任意实体在右侧固定详情栏展示元信息、证据、窗口化源码高亮（含 stale/CRLF 提示与防 XSS 文本渲染）以及原始 JSON 折叠面板。
  - Tier 1/2/3 性能剖析看板（条形对比、百分比进度条、指标卡片）与实验溯源卡片（含加速比计算、`user_decision`、Perf/优化文件列表）。
- **明确缺失功能**：
  - 无多层次**科学背景专题可视化模块**（现实背景 → 物理模型 → 数学模型 → 带来源标注的配图/SVG 示意图 → 文献证据折叠阅读）。
  - 无**全局未探测 / 未查证状态统一展示规范**（如“未查证”“未探测”“数据不足，不生成”标准状态条与 Roofline 数据不足保护提示）。
  - 无**硬件配置/探测、版本管理、优化思路池、全局分析状态**展示面板。

---

## 01.05 测试审计

实际执行结果（2026-12-06 本地 Windows Python 环境）：

| 测试命令 | 结果 | 统计详情 |
|---|---|---|
| `python -m unittest discover -s tests -v` | **通过** | 共 23 项测试：通过 23，失败 0，跳过 0（耗时 1.867s） |
| `python scripts/check_toolkit.py` | **通过** | 11 个 Skill 元数据、本地链接、同步资源与 `examples/minimal` 校验全部通过 |
| `python scripts/validate_analysis.py examples/minimal/analysis.json --source-root examples/minimal` | **通过** | 结构、引用、SHA-256 全部通过 |
| `python scripts/render_viewer.py examples/minimal/analysis.json --source-root examples/minimal --output work/audit-demo.html --overwrite` | **通过** | 成功生成离线 HTML |

**未探测项**：未在真实 Linux 物理机/超算节点上测试真实 `perf stat`、`nsys`/`ncu`、`mpirun` 运行采集（当前测试使用模拟文本样本）。

---

## 01.06 实际功能清单与缺口汇总

| 能力域 | 已验证 | 部分实现 | 明确缺失 | 未探测 |
|---|---|---|---|---|
| **Skill 体系** | 11 个 Skill 格式/元数据/同步校验 | 全部 11 个 Skill 均有基础提示词，仅 `sci-workflow` 带脚本 | `sci-background-research`、`sci-project-intake` 深度脚本化与可视化闭环 | — |
| **未探测与数据契约 (Task 02)** | v1.0 Schema、引用/密钥/双轨校验 | 基础 `observed`/`inferred`/`unconfirmed` 状态 | 统一状态体系、指标 `null` 空值机制、6 类信息来源分类、`hardware`/`versions`/`optimization_ideas`/`analysis_status`/`background` 扩展、v1→v2 迁移脚本 | — |
| **项目接入与路径管理 (Task 03)** | 基础工作区初始化、赛题规则正则抽取 | 固定目录布局与 `native` 清单 | `project.config.json` 持久化、独立 `versions_root`/`optimization_root`、路径防覆盖/防误删安全护栏、所有脚本统一读取配置 | — |
| **科学背景研究与可视化 (Task 04)** | `physical` 节点与 `document` 证据存储 | 20 行提示词规范 | 研究对象/现实/物理/数学多层次结构化模型、配图/原理图生成与来源标注、可展开图文背景可视化模块 | — |
| **硬件探测与真实超算执行** | `perf stat` 文本/CSV 解析逻辑、`run_and_record` 计时逻辑 | 仅支持本地子进程与静态文件导入 | 硬件自动探测脚本、MPI/GPU 专用适配器 | 真实 Linux PMU / MPI / GPU 硬件探测 |
