# 科学计算通用 Skill 工具包

这是可安装、可独立调用的 Skill 框架，包含统一数据契约、初始化/校验/查看工具和无性能测量的演示项目。它不预置完整 AST 分析器、性能采样器或领域求解器；这些由具体项目的适配器接入。

## 功能目录

| Skill | 职责 | 主要交付 |
|---|---|---|
| `sci-workflow` | 按用户目标编排流程、识别缺失能力 | 任务范围、阶段状态、合并分析结果 |
| `sci-project-intake` | 接入项目、检查构建与复现条件 | 项目清单、环境与正确性约定 |
| `sci-background-research` | 解释科学背景并记录引用 | 带来源的模型假设和背景说明 |
| `sci-numerical-method` | 解释方程、离散与数值迭代 | 物理/算法节点与迭代层次 |
| `sci-code-map` | 建立算法与源码位置的对应关系 | 代码节点、源码定位和静态引用 |
| `sci-execution-trace` | 记录指定输入的实际执行阶段 | 运行记录、事件与计时 |
| `sci-dataflow` | 解释关键对象的来源、读写和生命周期 | 数据对象与读写/通信关系 |
| `sci-visualization` | 将已有分析转换为可追溯图形 | 交互页面、图与源码联动 |
| `sci-performance` | 分析热点、资源约束和 Roofline | 有单位与测量范围的性能证据 |
| `sci-optimization` | 提出并验证受控优化实验 | 数值正确性与性能比较 |
| `sci-experiment-log` | 维护版本、运行和实验记录 | 可复现台账和归档索引 |

各 Skill 保持独立，只有总流程 Skill 负责路由。用户只请求背景解释时，不自动运行程序或展开性能优化。功能划分不是多代理指令，也不要求并发调用。

## 部署形态与工作区组织（项目内嵌式 · 单赛题优先）

本工具包采用**项目内嵌式**部署：每次只针对**当前单个科学计算赛题项目**使用，将本工具包直接放入该项目目录内（或通过 `--project-root` 指向该项目），分析产物沉淀在项目内的 `analysis/` 目录中；原始源代码保留在项目原位，不复制到分析目录，通过相对路径与 Git 提交关联：

```text
<当前赛题项目>/
├── src/                           # 原始科学计算源代码（不复制到分析目录）
├── references/                    # 赛题说明、论文、参考资料（按需存在）
├── scientific-computing-toolkit/  # 本工具包本体（skills / scripts / contracts / schemas）
└── analysis/                      # 当前赛题的分析产物（由 init_project.py --project-root 初始化）
    ├── analysis.json              # 统一结构化事实源（含双轨运行、用户接受状态、可选主体图热区）
    ├── PROBLEM_RULES.md           # 赛题规则文档（提供赛题后自动生成）
    ├── versions/
    │   ├── native/MANIFEST.json   # 不可变原始基线清单（永不直接修改）
    │   └── opt/                   # 优化补丁与版本（按需写入）
    ├── perf/                      # 三档性能剖析原始产物（按 run_id 归档）
    ├── runs/                      # 运行日志、纯净基准与正确性结果
    ├── experiments/               # 实验对比与 Perf↔优化溯源卡片
    └── reports/                   # 离线交互报告与可视化产物
```

各阶段人类可读报告（如 `01_background/report.md`、`02_physical_process/report.md`）按需在 `analysis/` 下创建，不提前生成大量空目录。

## 快速开始

Python 3.10+。初始化、渲染和安装只依赖标准库；数据校验需要 `jsonschema`，Skill 格式校验需要 `PyYAML`。

```powershell
python -m pip install -r requirements-dev.txt
python scripts/init_project.py --project-root <当前赛题项目目录>
python scripts/generate_problem_rules.py --workspace <当前赛题项目目录>/analysis --input ./problem.md
python scripts/run_and_record.py --workspace <当前赛题项目目录>/analysis --run-id run-native-clean --version-role native --run-track clean_benchmark --cwd <当前赛题项目目录> --command "python solver.py" --repeats 3 --check-cmd "python verify.py"
python scripts/merge_analysis.py <当前赛题项目目录>/analysis/analysis.json --patch ./patch.json --source-root <当前赛题项目目录>
python scripts/ingest_perf.py --workspace <当前赛题项目目录>/analysis --run-id run-native-prof --input ./tier2-perf-stat.txt --tier tier2
python scripts/link_perf_opt.py --workspace <当前赛题项目目录>/analysis --experiment exp-001 --perf perf/run-native-prof/tier2-perf-stat.txt --opt-file versions/opt/exp-001/opt.patch
python scripts/validate_analysis.py <当前赛题项目目录>/analysis/analysis.json
python scripts/render_viewer.py examples/minimal/analysis.json --source-root examples/minimal --output ./work/demo.html --overwrite
python scripts/check_toolkit.py
python -m unittest discover -s tests -v
python scripts/install_skills.py
python scripts/package_toolkit.py
```

安装器默认将各目录复制到 `CODEX_HOME/skills`，未设置时使用用户目录下的 `.codex/skills`。已有内容完全一致时跳过；遇到不同的同名目录默认拒绝覆盖，升级时可显式传入 `--force`。使用 `--destination` 可改为其他技能目录。安装器不会修改 Codex 配置。

在能够发现已安装 Skill 的会话中，可使用：

```text
使用 $sci-workflow 分析这个科学计算项目，先完成接入与算法/代码映射。
使用 $sci-background-research 解释这个模型的现实背景，并标注来源。
使用 $sci-dataflow 梳理指定场变量在主循环中的更新和使用。
使用 $sci-performance 分析这些测量记录；缺少计数器时说明估计边界。
```

直接打开 [最小交互演示](examples/minimal/report.html) 可查看节点、关系、证据与源码高亮。示例中没有运行计时和优化收益。

如果只复制单个 Skill，该 Skill 的指令和数据契约仍完整；工具包根目录的脚本不会自动随单个 Skill 安装。`sci-workflow` 自带初始化、校验和查看脚本。

## 统一产物与扩展

所有功能围绕 `analysis.json` 增量工作，通过稳定 ID 引用证据、算法、代码、数据、运行和实验。详见 [数据契约](contracts/data-contract.md) 和 [适配器约定](contracts/adapter-protocol.md)。JSON Schema 位于 `schemas/analysis.schema.json`。

分析记录写入用户选定的输出目录。源码留在原项目中，通过提交标识、相对路径、行号和 SHA-256 建立映射。节点与源文件允许多对多关联。新增领域或编程语言时扩展适配器，保持核心关系和证据语义不变；专有字段写入 `extensions`。

框架区分静态结构、运行事实、领域解释和待确认结论。只有拿到对应证据后才能报告真实运行时间或优化收益。演示数据只表达可从代码核对的结构关系，没有真实性能结论。

开发修改公共契约或脚本后，运行 `python scripts/sync_resources.py` 更新独立 Skill 的随包资源，再运行检查。分发 ZIP 应包含本目录全部文件；安装只复制 `skills/` 中的独立 Skill。
