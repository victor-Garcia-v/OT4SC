---
name: sci-workflow
description: 按用户目标编排科学计算程序的背景、数值算法、代码、数据流、运行与性能分析。用于完整或跨多个功能的分析任务；单项任务直接使用相应功能 Skill。
---

# 科学计算分析总流程

交付与用户范围一致、可追溯的分析闭环。先读 [数据契约](references/data-contract.md)。需要接入新语言、领域或硬件时读 [适配器约定](references/adapter-protocol.md)；开展性能测试时读 [性能测试工具分级指南](references/perf-profiling-guide.md)；面对 ASC / SCC / ISC 超算竞赛赛题时读 [三大超算竞赛指南](references/hpc-competition-guide.md)。

## 路由

| 用户目标 | 使用的独立 Skill |
|---|---|
| 项目接入、构建条件、复现基线 | sci-project-intake |
| 现实背景、文献、模型假设 | sci-background-research |
| 方程、离散、物理时间与迭代 | sci-numerical-method |
| 结构、静态引用、算法与源码映射 | sci-code-map |
| 实际执行次序、阶段事件、计时 | sci-execution-trace |
| 关键变量、读写、更新、所有权 | sci-dataflow |
| 图形、源码联动、报告展示 | sci-visualization |
| 热点、资源利用率、Roofline | sci-performance |
| 提出并验证优化 | sci-optimization |
| 版本、运行记录、实验归档 | sci-experiment-log |

这些 Skill 安装为同级目录时，按需读取 `../技能名/SKILL.md`。未安装的功能应报告缺失或用当前可用工具完成，不声称已调用不存在的工具。此路由不要求创建子代理。

## 执行

1. 本工具包按**项目内嵌式单赛题工作区**使用：确认当前赛题项目路径与用户目标，分析产物默认写入 `<项目目录>/analysis/`，原始源码留在原位不复制。从现有信息推进，只询问真正阻塞的输入。
2. 若无 `analysis.json`，使用本 Skill 自带的 `scripts/init_project.py --project-root <项目目录>`（或 `--output`）。已有项目读取并增量更新，不重新初始化覆盖。
3. 按依赖选择阶段：背景与静态结构可以在缺少运行环境时完成；运行测量先要求可复现纯净基线（Clean Benchmark Track 与 Profiling Track 分离）；优化比较先要求正确性标准和可比基线，且由用户主导选择方案与正式接受成果（`user_decision`）。
4. 每个阶段维护同一套实体、证据和 gaps。把静态结构、领域推断和实际执行分开；发现冲突时保留来源并明确待核对项。
5. 在达到用户要求的阶段后交付结果、限制及复跑方式。只有用户要求完整闭环时才展开全部阶段。

## 自带工具

- 初始化：`python scripts/init_project.py --project-root <项目目录> [--source-revision 版本]`（项目内嵌式初始化 `<项目目录>/analysis/`，同时建立只读 `versions/native/`、`versions/opt/`、`perf/` 与 `PROBLEM_RULES.md` 占位）。
- 赛题规则生成：`python scripts/generate_problem_rules.py --workspace 路径 --input 赛题文件`。收到赛题后立即生成 `PROBLEM_RULES.md` 并写入 `analysis.json` 证据。
- 通用执行与记录：`python scripts/run_and_record.py --workspace 路径 --run-id 运行ID --command "执行命令" --cwd 工作目录 [--version-role native|annotated|optimized] [--run-track clean_benchmark|profiling] [--repeats 3] [--check-cmd "正确性校验命令"]`。自动采集日志、中位数计时、正确性结论并写入 `analysis.json`。
- 增量合并：`python scripts/merge_analysis.py 路径/analysis.json --patch 增量.json [--source-root 源码目录] [--update-existing]`。按 ID 合并、自动补齐缺失的源码 SHA-256 并原子写入。
- 性能探测入库：`python scripts/ingest_perf.py --workspace 路径 --run-id 运行ID --input 探测文件 --tier tier1|tier2|tier3`。解析 `perf stat` 或结构化 JSON 探测数据，写入 `metrics`、`measurement` 证据与 `runs[].perf_artifacts`。
- Perf 与优化关联：`python scripts/link_perf_opt.py --workspace 路径 --experiment 实验ID --perf perf路径 --opt-file 优化文件路径 [--run-id 运行ID]`。记录 `perf` 剖析与优化文件的双向索引并生成溯源卡片。
- 校验：`python scripts/validate_analysis.py 路径/analysis.json [--source-root 源码目录]`。需要 Python 包 jsonschema。
- 查看：`python scripts/render_viewer.py 路径/analysis.json --output 路径/report.html [--source-root 源码目录] [--overwrite]`。仅嵌入显式指定根目录内被引用行号附近的源码片段；报告包含这些源码，分享前注意其内容。

脚本路径均相对于本 Skill 目录。校验不能替代领域判断或实际运行。不要将“文件结构有效”报告成“求解正确”或“优化有效”。
