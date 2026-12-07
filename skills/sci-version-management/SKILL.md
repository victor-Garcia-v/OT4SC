---
name: sci-version-management
description: 管理科学计算程序的六类不可变历史快照、版本演化树、完整性校验、非破坏性恢复、任意历史版本分叉与五维对比。
---

# 版本管理、历史快照与分支演化

先读 [数据契约](references/data-contract.md)。读取 `project.config.json` 中配置的 `versions_root`，维护 `versions/index.json`、`versions[]` 与六类不可变快照（源码、环境/硬件、分析、性能、正确性、思路与决策）。

> **安全红线**：原始 `native` 版本永久只读；历史快照一经创建不得覆盖；**默认采用非破坏性恢复**（恢复到独立工作目录，绝不使用强制重置覆盖当前工作区，恢复前检查未提交修改）；保留所有失败、退化与未完成分支。

## 确定性工具操作（`scripts/version_manager.py`）
- **创建六类不可变快照**：`python scripts/version_manager.py snapshot --workspace <analysis目录> --version-id <ver-id> --role native|annotated|experimental|optimized --source-dir <源码目录> [--parent <父版本ID>]`。同时支持 Git 与非 Git 项目，自动生成 `changes.patch`、`file_hashes.json`、`ideas.snapshot.json` 与 `manifest.json`。
- **完整性校验**：`python scripts/version_manager.py verify --workspace <analysis目录> --version-id <ver-id>`，逐文件校验 SHA-256 与快照可恢复性。
- **非破坏性恢复**：`python scripts/version_manager.py restore --workspace <analysis目录> --version-id <ver-id> --target-dir <独立空目录> --reason <回退原因> [--check-dirty-dir <当前目录>]`。自动记录回退日志。
- **任意历史版本分叉**：`python scripts/version_manager.py fork --workspace <analysis目录> --parent <历史版本ID> --new-id <新分支ID> [--idea-id <IDEA-ID>]`，创建新独立优化路线并列出该历史节点当时尚未尝试的思路。
- **五维版本对比**：`python scripts/version_manager.py compare --workspace <analysis目录> --ver-a <版本A> --ver-b <版本B>`，输出源码差异、算法节点差异、数据流差异、带可比性检查的性能差异与正确性差异；条件不可比时拒绝直接计算加速比。

## 交付
交付通过完整性校验的不可变版本快照、版本演化树数据、五维对比报告以及非破坏性恢复/分叉工作区路径。
