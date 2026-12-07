# OT4SC 开发者指南

本文档面向需要扩展 OT4SC（`scientific-computing-toolkit`）数据契约、新增语言/硬件/性能适配器或编写新 Skill 的开发者。

## 1. 核心设计约束

1. **统一未探测机制（Zero-Fabrication Rule）**：
   - 未探测、探测失败、未查证的数值指标或硬件项必须写入 `null`，严禁填 `0`、随机数或估计值。
   - AI 提出的假设（`ai_hypothesis`）与理论推导（`theoretical_calculation`）只能保存在假设/思路/理论字段，**严禁**写入 `quality: "measured"` 或 `hardware.probing`。
   - 所有校验规则集中在 `scripts/validate_analysis.py` 与 `schemas/analysis.schema.json`。
2. **统一根路径与路径安全护栏**：
   - 所有读写脚本必须先调用 `project_config.load_project_config(workspace)` 读取 `project.config.json`。
   - 任何写入或删除目录操作须经 `assert_safe_write_target` / `assert_safe_delete_target` 校验，防止覆盖 `source_root` 或不可变 `versions/native/`。
3. **原子写入与增量合并**：
   - 修改 `analysis.json` 必须通过 `merge_analysis.merge_analysis()` + `validate_analysis.validate()` + `analysis_io.atomic_write_json()` 完成。

## 2. 扩展硬件与语言适配器

- **硬件探测适配器**（`scripts/hardware_manager.py`）：
  - 在 `probe_hardware_environment()` 中按平台新增探测命令，必须使用 `_run_cmd()` 捕获退出码并将完整原始输出写入 `hardware/probing/probe-*.log`；命令缺失或无权限时必须写 `value: None`、`probe_status: "probe_failed"`。
- **静态代码与数据流适配器**（`scripts/analyze_code_and_dataflow.py`）：
  - Python 走标准库 `ast`；C/C++/CUDA/Fortran 可扩展接入 `compile_commands.json`、Clang AST 或外部解析器输出，统一产出 `sources[]`（带文件 SHA-256）、`code` 节点与 `possible_call` 边。
  - 静态扫描产出的调用边只能是 `possible_call`，禁止写为 `observed_call`。
- **性能剖析适配器**（`scripts/ingest_perf.py` & `scripts/perf_model.py`）：
  - 新 Profiler 输出可转换为标准 JSON（`{"tool": "...", "scope": "...", "metrics": [...]}`）通过 `ingest_perf.py --format json` 导入；不支持计数器务必传 `value: null, quality: "probe_failed"`。

## 3. 新增或修改 Skill 规范

每个 Skill 位于 `skills/<skill-name>/` 下，必须包含：
1. `SKILL.md`：YAML frontmatter 含 `name`（与目录名完全一致）和 `description`。
2. `agents/openai.yaml`：`interface.short_description` 长度 25–64 字符，`default_prompt` 必须包含 `$<skill-name>`。
3. `references/`：由 `scripts/sync_resources.py` 自动从根目录 `contracts/` 与 `schemas/` 同步，**不要手改** `skills/*/references/` 下的同步副本。

## 4. 变更提交流程

修改任何公共契约、Schema 或核心脚本后，必须按序执行：

```powershell
python scripts/sync_resources.py
python scripts/check_toolkit.py
python -m unittest discover -s tests -v
```
