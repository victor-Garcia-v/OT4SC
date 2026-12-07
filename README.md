# OT4SC · 科学计算通用 Skill 工具包（v2.0）

面向科学计算程序理解、硬件研究、性能优化与科研复现的统一 AI Agent Skill 工具包与 12 视图离线/本地交互工作台。包含 **14 个独立可编排的核心 Skill**、**统一 v2.0 数据契约与未探测机制**、**统一根路径配置（`project.config.json`）**、**全套确定性 Python 工程脚本**以及**离线单文件 HTML / 本地受控工作台**。

## 14 个核心 Skill 功能目录

| Skill | 职责 | 配套确定性脚本 |
|---|---|---|
| `sci-workflow` | 总流程编排、依赖门禁与增量分析 | 随包同步全部核心脚本 |
| `sci-project-intake` | 项目接入、统一根路径配置、安全护栏与赛题规则 | `init_project.py`, `project_config.py`, `generate_problem_rules.py` |
| `sci-background-research` | 科学背景联网研究、多层次知识组织与配图/原理图 | `record_background.py` |
| `sci-hardware` | **独立双线**：硬件官方资料研究与实际运行环境探测 | `hardware_manager.py` |
| `sci-numerical-method` | 控制方程、离散方法、物理阶段划分与迭代层次 | `analyze_code_and_dataflow.py record-numerical` |
| `sci-code-map` | Python AST 与 C/C++/CUDA/Fortran 源码扫描与双线映射 | `analyze_code_and_dataflow.py scan-code` |
| `sci-execution-trace` | 实际程序动态调用追踪、迭代次数与时间线对照 | `analyze_code_and_dataflow.py trace-python` |
| `sci-dataflow` | 关键数据对象、布局、RAW/WAR/WAW 依赖与数据流 | `analyze_code_and_dataflow.py scan-dataflow` |
| `sci-performance` | Tier 1/2/3 剖析、热点归因、诚实 Roofline 与瓶颈诊断 | `ingest_perf.py`, `perf_model.py` |
| `sci-idea-pool` | 优化思路池（手动/AI/文档提取/去重/状态与实验反馈） | `idea_pool.py` |
| `sci-optimization` | 受控优化实施、赛题红线校验、正确性与加速比验收 | `experiment_runner.py`, `link_perf_opt.py` |
| `sci-version-management` | 六类不可变版本快照、演化树、非破坏性恢复、分叉与五维对比 | `version_manager.py` |
| `sci-experiment-log` | 实验台账、重复统计、失败留痕与一键复现入口 | `run_and_record.py`, `experiment_runner.py` |
| `sci-visualization` | 12 视图统一工作台（离线 HTML + `127.0.0.1` 受控服务） | `render_viewer.py`, `workbench_server.py` |

## 统一工作区与路径配置（`project.config.json`）

```text
<当前赛题项目>/
├── src/                           # 原始科学计算源代码（只读保护，禁止覆盖）
├── OT4SC/                         # 本工具包本体
├── references/                    # 赛题说明、论文、参考资料
├── project.config.json            # 全局统一根路径配置与安全策略
├── analysis/
│   ├── analysis.json              # v2.0 统一结构化事实源（兼容 v1.0 无损迁移）
│   ├── PROBLEM_RULES.md           # 赛题规则文档
│   ├── background/                # 科学背景报告、配图与原理示意图
│   ├── hardware/{research,probing}/ # 硬件官方资料与实际探测（严格独立）
│   ├── physical/ code/ dataflow/ performance/ ideas/ runs/ experiments/ reports/
├── versions/                      # 版本管理根目录（可独立自定义）
│   ├── index.json                 # 全局版本索引与回退日志
│   ├── native/                    # 不可变原始基线快照
│   ├── annotated/                 # 插桩/注解版本
│   ├── experimental/              # 实验版本（含失败与退化留痕）
│   └── optimized/                 # 已接受优化版本（默认优化根路径，可独立自定义）
└── build/                         # 编译产物
```

## 快速开始

Python 3.10+。核心初始化、扫描、版本管理、工作台渲染与服务仅依赖标准库；数据校验需 `jsonschema`，Skill 格式校验需 `PyYAML`。

```powershell
python -m pip install -r requirements-dev.txt

# 1. 项目接入、统一根路径与赛题规则
python scripts/init_project.py --project-root <项目目录>
python scripts/generate_problem_rules.py --workspace <项目目录>/analysis --input ./problem.md --series ASC --allow-source-mod true --allow-mixed-precision false

# 2. 科学背景与硬件双线研究（可并行）
python scripts/record_background.py --workspace <项目目录>/analysis --input ./background.json --generate-schematic
python scripts/hardware_manager.py record-research --workspace <项目目录>/analysis --input ./hw-research.json --generate-diagram --extract-ideas
python scripts/hardware_manager.py probe --workspace <项目目录>/analysis --target-platform "<平台名>"

# 3. 程序理解：源码扫描、数据流分析、动态执行追踪
python scripts/analyze_code_and_dataflow.py scan-code --workspace <项目目录>/analysis
python scripts/analyze_code_and_dataflow.py scan-dataflow --workspace <项目目录>/analysis
python scripts/analyze_code_and_dataflow.py trace-python --workspace <项目目录>/analysis --run-id run-trace-01 --script <入口脚本.py>

# 4. 不可变基线快照、纯净基线运行、性能建模与思路池
python scripts/version_manager.py snapshot --workspace <项目目录>/analysis --version-id V0-native --role native --source-dir <项目目录>/src
python scripts/run_and_record.py --workspace <项目目录>/analysis --run-id run-base-clean --version-role native --run-track clean_benchmark --cwd <项目目录>/src --command "python solver.py" --repeats 3 --check-cmd "python verify.py"
python scripts/ingest_perf.py --workspace <项目目录>/analysis --run-id run-base-prof --input ./tier2-perf-stat.txt --tier tier2 --record-unprobed
python scripts/perf_model.py --workspace <项目目录>/analysis --push-to-ideas
python scripts/idea_pool.py add --workspace <项目目录>/analysis --title "缓存分块" --hypothesis "提升 L1/L2 命中率" --category memory

# 5. 受控优化实验、用户接受、版本分叉与五维对比
python scripts/experiment_runner.py start --workspace <项目目录>/analysis --exp-id exp-001 --parent V0-native --change "循环分块" --idea-id IDEA-001
python scripts/experiment_runner.py run --workspace <项目目录>/analysis --exp-id exp-001 --baseline-run run-base-clean --candidate-run run-opt-001 --candidate-dir <优化目录> --command "python solver.py" --check-cmd "python verify.py" --repeats 3
python scripts/experiment_runner.py decide --workspace <项目目录>/analysis --exp-id exp-001 --decision accepted
python scripts/version_manager.py compare --workspace <项目目录>/analysis --ver-a V0-native --ver-b ver-exp-001

# 6. 12 视图统一工作台（离线 HTML 与本地受控服务）
python scripts/render_viewer.py <项目目录>/analysis/analysis.json --output <项目目录>/analysis/reports/workbench.html --overwrite
python scripts/workbench_server.py --workspace <项目目录>/analysis --port 8765

# 7. 旧版 v1.0 无损迁移、资源同步、测试与发布打包
python scripts/migrate_analysis.py <旧版v1.0/analysis.json>
python scripts/sync_resources.py
python scripts/check_toolkit.py
python -m unittest discover -s tests -v
python scripts/install_skills.py
python scripts/package_toolkit.py
```

更多架构与扩展规范见 [开发者指南](DEVELOPER_GUIDE.md)、[数据契约 v2.0](contracts/data-contract.md)、[仓库审计报告](IMPLEMENTATION_AUDIT.md) 与 [发布说明](RELEASE_NOTES.md)。
