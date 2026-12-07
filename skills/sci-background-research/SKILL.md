---
name: sci-background-research
description: 识别科学计算研究对象，开展联网资料研究，按现实问题、物理模型、数学模型多层次组织并生成带配图与文献溯源的科学背景可视化模块。
---

# 科学背景联网研究与可视化

先读 [数据契约](references/data-contract.md)。维护 `background` 多层次结构、`document`/`user` 类型 `evidence`、`physical` 节点、`claims`、`analysis_status.background` 与 `gaps`。

> **验收目标**：即使用户此前不了解该科学领域，也能够通过本模块理解程序为什么需要进行这些计算。

## 九步研究与组织流程

1. **研究对象识别（04.01）**：按“赛题规则/原文 → README/文档 → 论文/参考资料 → 目录结构、文件名与最小必要源码片段”顺序确认程序研究的科学问题，不在此阶段展开详细代码执行分析。
2. **联网资料研究与可配置查找渠道（04.02）**：
   - 支持人为配置和展示联网查找渠道（通过 `scripts/web_research.py add-channel --workspace <analysis目录> --site "<网站名称或网址>"`、`list-channels`、`toggle-channel`、`remove-channel` 或工作台「科学背景」页表单），既可输入网站名称（如 `IEEE Xplore`、`LAMMPS`、`OpenLB`、`中国知网` 或任意自定义站点名），也可直接输入网址（如 `https://www.openlb.net`）。配置自动同步至 `project.config.json` 与 `analysis.json` (`background.search_channels`)。
   - 外部网络可用时通过 `scripts/web_research.py fetch --workspace <analysis目录> --url <URL>` 真实抓取并归档原始文件、HTTP 状态码、重定向最终地址、响应头与 SHA-256（`retrieval_mode = "live_http"`，`online_research_status = "probed"`）。
   - 若离线导入本地保存的快照（`--local-snapshot`），系统强制标记 `retrieval_mode = "local_snapshot"`、`http_status = null` 与 `online_research_status = "source_confirmed"`，绝不冒充实时联网抓取。联网失败时记录 `probe_failed` 与 `gaps`，绝不伪造来源。
3. **现实背景解释（04.03）**：面向计算机专业开发者，用通俗语言解释程序模拟的现实问题、应用场景以及**“为什么需要这些计算”**（`background.real_world_context.why_compute`）。
4. **物理知识解释（04.04）**：梳理涉及的物理现象（`phenomena`）、核心物理量表（`quantities`：符号/名称/单位/含义）与相互作用（`interactions`）。非物理系统可对应数学、统计或计算模型，不强加物理叙事。
5. **数学模型介绍（04.05）**：梳理控制方程（`governing_equations`：名称/表达式/含义）、模型假设（`assumptions`）、边界条件（`boundary_conditions`）和初始条件（`initial_conditions`）。
6. **科学背景配图（04.06）**：优先获取具有实际解释意义的权威科学图片并记录出处；或调用 `scripts/record_background.py --generate-schematic` 生成明确标注“原理示意图（非实验实拍图）”的矢量 SVG 图，归档至 `background_root`（默认 `analysis/background/`）。
7. **多层次知识组织（04.07）**：严格按 **现实问题 → 物理模型 → 数学模型 → 数值计算目标** 由浅入深组织，控制术语密度。
8. **背景可视化页面（04.08）**：通过 `scripts/record_background.py` 写入 `analysis.json` 与 `BACKGROUND_REPORT.md`，再由 `scripts/render_viewer.py --asset-root <analysis目录>` 渲染图文结合、可展开阅读的科学背景模块。
9. **文献与证据管理（04.09）**：在 `background.references[]` 与 `background.figures[]` 中完整记录资料来源、作者/机构、引用位置（URL/章节/页码）、图片来源标注（`source_attribution`）与适用范围（`scope`），全部关联至 `evidence_ids`。

## 交付

交付 `analysis.json` 中的完整 `background` 结构、`analysis/background/BACKGROUND_REPORT.md`、带明确标注的配图/原理图文件以及可展开浏览的离线 HTML 背景模块。将文献结论与本地实现事实分开记录，需要解释离散与迭代时交接给 `sci-numerical-method`。
